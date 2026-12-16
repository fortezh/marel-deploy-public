from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader
from pydantic import BaseModel, Field, field_validator

from . import __version__
from .catalog import (
    build_full_catalog_from_store,
    collect_os_item_artifact_paths,
    load_apps_catalog,
    normalize_boot_type,
    resolve_os_item_from_store,
    seed_catalog_if_empty,
    sync_apps_manifest_file,
)
from .config import Settings, load_settings, resolve_server_ip, resolve_urls
from .db import StateStore, VALID_LIVE_BUNDLE_STATUSES, VALID_MODES, VALID_STATES, normalize_mac
from .ha_notify import HANotifier
from .iso_manager import (
    InsufficientStorageError,
    complete_upload,
    delete_dropzone_file,
    init_upload,
    inspect_iso,
    list_dropzone,
    run_iso_import_task,
    safe_resolve_under,
    save_chunk_stream,
    slugify,
    validate_app_filename,
    validate_hex_id,
    validate_iso_filename,
    validate_slug,
    validate_toolbox_filename,
)
from .network import NetworkDiscoveryService
from .profiles import load_profiles
from .winpe_builder import get_winpe_status

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("marel_deploy.app")

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
HOSTNAME_RE = re.compile(r"^[A-Za-z0-9-]{1,15}$")
USERNAME_RE = re.compile(r"^[A-Za-z0-9._ -]{1,20}$")
RESERVED_WINDOWS_USERS = {"administrator", "guest", "defaultaccount", "wdagutilityaccount"}
TV_ID_RE = re.compile(r"^[A-Za-z0-9._:=+/-]{1,256}$")
TV_ALIAS_RE = re.compile(r"^[A-Za-z0-9._% -]{1,64}$")
TV_CONFIG_FILENAME = "teamviewer-host.json"
TV_MSI_FILENAME = "TeamViewer_Host.msi"
LIVE_PIN_RE = re.compile(r"^\d{4}$")


def _mask_secret_id(value: str) -> str:
    clean = str(value or "").strip()
    if not clean:
        return ""
    if len(clean) <= 6:
        return "***"
    return f"{clean[:3]}***{clean[-3:]}"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def _load_teamviewer_host_config(data_dir: Path) -> dict[str, Any]:
    cfg_file = data_dir / "cache" / "apps" / TV_CONFIG_FILENAME
    if not cfg_file.is_file():
        return {}
    try:
        data = json.loads(cfg_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _build_teamviewer_host_status(data_dir: Path) -> dict[str, Any]:
    apps_dir = data_dir / "cache" / "apps"
    cfg = _load_teamviewer_host_config(data_dir)
    custom_id = str(cfg.get("custom_config_id") or "").strip()
    assign_id = str(cfg.get("assignment_id") or "").strip()
    alias_template = str(cfg.get("device_alias_template") or "%COMPUTERNAME%").strip() or "%COMPUTERNAME%"

    msi_path = apps_dir / TV_MSI_FILENAME
    msi_present = msi_path.is_file() and msi_path.stat().st_size > 0
    msi_size_bytes = msi_path.stat().st_size if msi_present else 0
    msi_sha256 = ""
    if msi_present:
        stored_sha = str(cfg.get("msi_sha256") or "").strip()
        stored_size = int(cfg.get("msi_size_bytes") or 0)
        if stored_sha and stored_size == msi_size_bytes:
            msi_sha256 = stored_sha
        else:
            msi_sha256 = _sha256_file(msi_path)

    return {
        "configured": bool(custom_id and assign_id),
        "msi_present": msi_present,
        "msi_filename": TV_MSI_FILENAME,
        "msi_sha256": msi_sha256,
        "msi_size_bytes": msi_size_bytes,
        "custom_config_id_masked": _mask_secret_id(custom_id),
        "assignment_id_masked": _mask_secret_id(assign_id),
        "device_alias_template": alias_template,
    }

NOTIFY_STATES = {"deploy_started", "install_complete", "post_install_done", "failed"}
DEPLOY_MODES = {"deploy", "full_install"}
QUEUE_DEPLOYABLE_STATES = {"queued", "pxe_served", "winpe_booted"}


def _ps_quote(value: Any) -> str:
    """Escape value for PowerShell single-quoted literal (inside '...')."""
    text = "" if value is None else str(value)
    return text.replace("'", "''")


class AccountSpec(BaseModel):
    username: str
    role: Literal["admin", "standard"] = "admin"
    password: str = ""
    require_password_change: bool = False

    @field_validator("username")
    @classmethod
    def validate_username(cls, v: str) -> str:
        cleaned = v.strip()
        if not USERNAME_RE.match(cleaned):
            raise ValueError("Invalid Windows username (1-20 chars: letters, digits, ., _, -, space)")
        if cleaned.lower() in RESERVED_WINDOWS_USERS:
            raise ValueError(f"Reserved Windows username is not allowed: {cleaned}")
        return cleaned


class QueueRequest(BaseModel):
    mac: str
    profile: str = "win11-ltsc-2024"
    hostname: str = ""
    mode: str = Field(default="winpe_test", description="winpe_test, deploy, or full_install")
    auto_boot: bool = True
    notes: str = ""

    @field_validator("hostname")
    @classmethod
    def validate_hostname(cls, v: str) -> str:
        cleaned = v.strip()
        if cleaned and not HOSTNAME_RE.match(cleaned):
            raise ValueError("Hostname must be 1-15 ASCII chars (letters, digits, hyphen)")
        return cleaned


class JobRequest(BaseModel):
    mac: str | None = None
    os_id: str = "win11-ltsc-2024"
    boot_item_id: str | None = None
    profile: str | None = None
    tpm_bypass: bool = False
    hostname: str = ""
    accounts: list[AccountSpec] = Field(default_factory=list)
    selected_apps: list[str] = Field(default_factory=list)
    allow_online_winget: bool = False
    create_toolbox_shortcut: bool = False
    mode: str = Field(default="winpe_test", description="winpe_test, winpe_gui, winpe_gui_smoke, deploy, full_install, or boot_item")
    auto_boot: bool = True
    notes: str = ""

    @field_validator("hostname")
    @classmethod
    def validate_hostname(cls, v: str) -> str:
        cleaned = v.strip()
        if cleaned and not HOSTNAME_RE.match(cleaned):
            raise ValueError("Hostname must be 1-15 ASCII chars (letters, digits, hyphen)")
        return cleaned

    @field_validator("accounts")
    @classmethod
    def validate_accounts(cls, accounts: list[AccountSpec]) -> list[AccountSpec]:
        if not accounts:
            return accounts
        seen: set[str] = set()
        has_admin = False
        for acc in accounts:
            low = acc.username.lower()
            if low in seen:
                raise ValueError(f"Duplicate username in accounts: {acc.username}")
            seen.add(low)
            if acc.role == "admin":
                has_admin = True
        if not has_admin:
            raise ValueError("At least one account must have role='admin'")
        return accounts


class WebhookStatusRequest(BaseModel):
    mac: str
    state: str
    ip: str = ""
    message: str = ""
    profile: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class ClientEventRequest(BaseModel):
    state: str
    message: str = ""
    details: dict[str, Any] = Field(default_factory=dict)


class OsUpdateRequest(BaseModel):
    name: str | None = None
    notes: str | None = None
    sort_order: int | None = None
    enabled: bool | None = None
    wim_index: int | None = None
    boot_args: str | None = None
    category: Literal["windows", "linux", "tools"] | None = None


class OsReorderItem(BaseModel):
    id: str
    sort_order: int


class OsReorderRequest(BaseModel):
    items: list[OsReorderItem] = Field(default_factory=list)
    ids: list[str] = Field(default_factory=list)


class AppUpdateRequest(BaseModel):
    name: str | None = None
    category: str | None = None
    sort_order: int | None = None
    silent_args: str | None = None
    winget_id: str | None = None
    enabled: bool | None = None
    install_source: Literal["local_cache", "odt", "winget"] | None = None


class PresetCreateRequest(BaseModel):
    id: str = ""
    name: str
    description: str = ""
    sort_order: int = 100
    apps: list[str] = Field(default_factory=list)


class PresetUpdateRequest(BaseModel):
    name: str | None = None
    description: str | None = None
    sort_order: int | None = None
    apps: list[str] | None = None


class IsoUploadInitRequest(BaseModel):
    filename: str
    total_size: int
    total_chunks: int


class IsoInspectRequest(BaseModel):
    filename: str


class IsoImportEdition(BaseModel):
    wim_index: int
    id: str = ""
    name: str = ""
    profile_id: str = ""
    supports_tpm_bypass: bool = True


class IsoImportRequest(BaseModel):
    filename: str
    group_slug: str = ""
    slug: str = ""
    name: str = ""
    category: str = ""
    cmdline: str | None = None
    editions: list[IsoImportEdition] = Field(default_factory=list)
    delete_source_iso: bool = True


class LiveBundleCreateRequest(BaseModel):
    app_ids: list[str] = Field(default_factory=list)
    create_toolbox_shortcut: bool = False
    label: str = ""


class LiveBundleStatusRequest(BaseModel):
    status: str
    hostname: str = ""
    message: str = ""
    details: dict[str, Any] = Field(default_factory=dict)


def _sanitize_event_details(obj: Any) -> Any:
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            low = str(k).lower()
            if "password" in low or "secret" in low or "token" in low:
                continue
            cleaned[str(k)] = _sanitize_event_details(v)
        return cleaned
    if isinstance(obj, list):
        return [_sanitize_event_details(x) for x in obj]
    return obj


def _format_duration(seconds: int | None) -> str:
    if seconds is None:
        return "n/a"
    mins, secs = divmod(max(0, seconds), 60)
    if mins:
        return f"{mins}m {secs}s"
    return f"{secs}s"


def _render_wimboot_script(
    files_url: str,
    api_base: str,
    mac: str,
    profile_id: str,
    mode: str,
    platform: str = "",
) -> str:
    plat_clean = platform.strip().lower()
    plat_qs = f"?platform={plat_clean}" if plat_clean in ("efi", "pcbios") else ""
    return "\n".join(
        [
            "#!ipxe",
            f"echo [marel-deploy] Booting Gold WinPE for MAC={mac} profile={profile_id} mode={mode}",
            f"kernel {files_url}/winpe/wimboot gui",
            f"initrd -n bcd          {files_url}/winpe/bcd          bcd",
            f"initrd -n boot.sdi     {files_url}/winpe/boot.sdi     boot.sdi",
            f"initrd -n startnet.cmd {api_base}/api/winpe/stage/{mac}.cmd{plat_qs} startnet.cmd",
            f"initrd -n boot.wim     {files_url}/winpe/boot.wim     boot.wim",
            "boot || goto fail",
            ":fail",
            "echo [marel-deploy] WinPE boot failed — falling back to local disk in 5s...",
            "sleep 5",
            "exit 1",
            "",
        ]
    )


def _render_linux_boot_section(
    files_url: str,
    item: dict[str, Any],
    fail_target: str = "menu_linux",
    include_label: bool = True,
) -> list[str]:
    item_id = str(item["id"])
    boot_type = normalize_boot_type(str(item.get("boot_type") or ""))
    label = f":boot_linux_{item_id}"
    lines = [label, "imgfree"] if include_label else ["imgfree"]
    if boot_type == "casper_iso_url":
        kern = str(item["kernel"]).lstrip("/")
        ini = str(item["initrd"]).lstrip("/")
        iso = str(item["iso"]).lstrip("/")
        ini_name = Path(ini).name
        cmdline = str(item.get("cmdline") or "boot=casper ip=dhcp ignore_uuid quiet splash").strip()
        tokens = cmdline.split()
        if "ignore_uuid" not in tokens:
            tokens.append("ignore_uuid")
        cmdline = " ".join(tokens)
        lines.extend(
            [
                f"echo [marel-deploy] Booting {item['name']} via HTTP ISO ...",
                f"kernel {files_url}/{kern} initrd={ini_name} {cmdline} url={files_url}/{iso} ---",
                f"initrd {files_url}/{ini}",
                f"boot || goto {fail_target}",
                "",
            ]
        )
    elif boot_type in ("casper_fetch", "debian_live_fetch"):
        kern = str(item["kernel"]).lstrip("/")
        ini = str(item["initrd"]).lstrip("/")
        sq = str(item["squashfs"]).lstrip("/")
        ini_name = Path(ini).name
        cmdline = str(item.get("cmdline") or "boot=casper ip=dhcp quiet splash").strip()
        extra_end = " ---" if boot_type == "casper_fetch" else ""
        lines.extend(
            [
                f"echo [marel-deploy] Booting {item['name']} ...",
                f"kernel {files_url}/{kern} initrd={ini_name} {cmdline} fetch={files_url}/{sq}{extra_end}",
                f"initrd {files_url}/{ini}",
                f"boot || goto {fail_target}",
                "",
            ]
        )
    elif boot_type == "netboot_kernel_initrd":
        kern = str(item["kernel"]).lstrip("/")
        ini = str(item["initrd"]).lstrip("/")
        ini_name = Path(ini).name
        cmdline = str(item.get("cmdline") or "vga=788 --- quiet").strip()
        lines.extend(
            [
                f"echo [marel-deploy] Booting {item['name']} ...",
                f"kernel {files_url}/{kern} initrd={ini_name} {cmdline}",
                f"initrd {files_url}/{ini}",
                f"boot || goto {fail_target}",
                "",
            ]
        )
    else:
        lines.extend(["echo Unsupported Linux boot type", f"goto {fail_target}", ""])
    return lines


def _render_tool_boot_section(
    files_url: str,
    item: dict[str, Any],
    fail_target: str = "menu_tools",
    include_label: bool = True,
) -> list[str]:
    item_id = str(item["id"])
    boot_type = normalize_boot_type(str(item.get("boot_type") or ""))
    label = f":boot_tool_{item_id}"
    lines = [label, "imgfree"] if include_label else ["imgfree"]
    if boot_type == "wimboot_pe":
        wim = str(item["wim"]).lstrip("/")
        bcd = str(item["bcd"]).lstrip("/")
        bcd_bios = str(item.get("bcd_bios") or bcd).lstrip("/")
        sdi = str(item["sdi"]).lstrip("/")
        lines.extend(
            [
                f"echo [marel-deploy] Booting {item['name']} via wimboot ...",
                f"kernel {files_url}/winpe/wimboot gui",
                f"iseq ${{platform}} efi && initrd -n bcd {files_url}/{bcd} bcd || initrd -n bcd {files_url}/{bcd_bios} bcd",
                f"initrd -n boot.sdi {files_url}/{sdi} boot.sdi",
                f"initrd -n boot.wim {files_url}/{wim} boot.wim",
                f"boot || goto {fail_target}",
                "",
            ]
        )
    elif boot_type == "archiso_http":
        kern = str(item["kernel"]).lstrip("/")
        ini = str(item["initrd"]).lstrip("/")
        base_dir = str(item.get("base_dir") or "tools/systemrescue").strip("/")
        ini_name = Path(ini).name
        lines.extend(
            [
                f"echo [marel-deploy] Booting {item['name']} via HTTP archiso ...",
                f"kernel {files_url}/{kern} initrd={ini_name} archisobasedir=sysresccd archiso_http_srv={files_url}/{base_dir}/ checksum copytoram ip=dhcp",
                f"initrd {files_url}/{ini}",
                f"boot || goto {fail_target}",
                "",
            ]
        )
    elif boot_type == "debian_live_fetch":
        kern = str(item["kernel"]).lstrip("/")
        ini = str(item["initrd"]).lstrip("/")
        sq = str(item["squashfs"]).lstrip("/")
        ini_name = Path(ini).name
        cmdline = str(item.get("cmdline") or "boot=live components union=overlay").strip()
        tokens = [tok for tok in cmdline.split() if tok != "ip=dhcp"]
        if "dhcp" not in tokens:
            tokens.append("dhcp")
        cmdline = " ".join(tokens)
        lines.extend(
            [
                f"echo [marel-deploy] Booting {item['name']} via HTTP squashfs ...",
                f"kernel {files_url}/{kern} initrd={ini_name} {cmdline} fetch={files_url}/{sq}",
                f"initrd {files_url}/{ini}",
                f"boot || goto {fail_target}",
                "",
            ]
        )
    elif boot_type == "direct_kernel":
        kern = str(item["kernel"]).lstrip("/")
        cmdline = str(item.get("cmdline") or "console=tty3 loglevel=3").strip()
        lines.extend(
            [
                f"echo [marel-deploy] Booting {item['name']} ...",
                f"kernel {files_url}/{kern} {cmdline}",
                f"boot || goto {fail_target}",
                "",
            ]
        )
    elif boot_type == "memtest_chain":
        efi = str(item["efi"]).lstrip("/")
        bios = str(item.get("bios") or "").lstrip("/")
        lines.append(f"echo [marel-deploy] Chainloading {item['name']} ...")
        if bios:
            lines.append(f"iseq ${{platform}} efi && chain {files_url}/{efi} || chain {files_url}/{bios}")
        else:
            lines.append(f"chain {files_url}/{efi}")
        lines.extend([f"goto {fail_target}", ""])
    else:
        lines.extend(["echo Unsupported tool boot type", f"goto {fail_target}", ""])
    return lines


def _render_direct_boot_item_script(files_url: str, mac: str, item: dict[str, Any]) -> str:
    """Render a one-shot iPXE script for a linux or tools catalog item without interactive menu."""
    item_id = str(item["id"])
    family = str(item.get("family") or "")
    if family == "linux":
        body_lines = _render_linux_boot_section(files_url, item, fail_target="fail", include_label=False)
    else:
        body_lines = _render_tool_boot_section(files_url, item, fail_target="fail", include_label=False)
    lines = [
        "#!ipxe",
        f"echo [marel-deploy] One-shot boot_item for MAC={mac} id={item_id} ({family})",
        *body_lines,
        ":fail",
        f"echo [marel-deploy] Direct boot_item failed for {item_id} - exiting PXE in 5s...",
        "sleep 5",
        "exit 1",
        "",
    ]
    return "\n".join(lines)


def _render_safe_menu(
    files_url: str,
    api_base: str,
    mac: str,
    profiles: dict[str, dict[str, Any]],
    os_catalog: dict[str, list[dict[str, Any]]],
    timeout_ms: int,
    platform: str = "unknown",
) -> str:
    plat_clean = platform.strip().lower()
    plat_qs = f"&platform={plat_clean}" if plat_clean in ("efi", "pcbios") else ""
    lines = [
        "#!ipxe",
        ":start",
        f"menu MAREL Deploy (Default LAN Safe Mode) - MAC: {mac}",
        "item --gap -- === Bezpecny predvoleny rezim (Default LAN ochrana) ===",
        "item localboot      [DEFAULT] Boot z lokalneho disku (bezpecny navrat)",
        "item --gap -- === Interaktivny graficky sprievodca ===",
        "item winpe_gui      0. Interaktivny MAREL Wizard (WinPE GUI)",
        "item --gap -- === Kategorie OS & Nastrojov ===",
        "item menu_windows   1. Windows (od najnovsich)",
        "item menu_linux     2. Linux (od najnovsich)",
        "item menu_tools     3. IT Tools (servisne nastroje)",
        "item --gap -- === Diagnostika ===",
        "item winpe_diag     4. Diagnostika / WinPE Shell (bez zapisu na disk)",
        "item shell          iPXE Shell",
        f"choose --timeout {timeout_ms} --default localboot selected || goto localboot",
        "goto ${selected}",
        "",
        ":localboot",
        "echo [marel-deploy] Localboot selected (Default LAN protection). Exiting PXE...",
        "exit 1",
        "",
        ":menu_windows",
        f"menu MAREL Deploy > 1. Windows (od najnovsich) - MAC: {mac}",
        "item winpe_gui      0. Interaktivny MAREL Wizard (vyber edicie, uctov a aplikacii)",
        "item --gap -- === Dostupne Windows edicie (vyzaduju potvrdenie) ===",
    ]

    win_items = list(os_catalog.get("windows", []))
    avail_win = [w for w in win_items if w.get("available")]
    for w in win_items:
        wid = str(w["id"])
        wname = str(w.get("name") or wid).replace("\n", " ").strip()
        if w.get("available"):
            lines.append(f"item confirm_{wid}   {wname}")
        else:
            lines.append(f"item --gap -- [Nedostupne] {wname}")

    lines.extend(
        [
            "item --gap -- === Navigacia ===",
            "item start          Spat do hlavneho menu",
            "item localboot      [DEFAULT] Boot z lokalneho disku",
            "choose --timeout 30000 --default localboot win_sel || goto start",
            "goto ${win_sel}",
            "",
            ":menu_linux",
            f"menu MAREL Deploy > 2. Linux (od najnovsich) - MAC: {mac}",
            "item --gap -- === Linux distribucie (HTTP Boot) ===",
        ]
    )
    linux_items = list(os_catalog.get("linux", []))
    avail_linux = [x for x in linux_items if x.get("available")]
    for lx in linux_items:
        lid = str(lx["id"])
        lname = str(lx.get("name") or lid).replace("\n", " ").strip()
        if lx.get("available"):
            lines.append(f"item boot_linux_{lid}   {lname}")
        else:
            lines.append(f"item --gap -- [Nedostupne] {lname}")
    lines.extend(
        [
            "item --gap -- === Navigacia ===",
            "item start          Spat do hlavneho menu",
            "item localboot      Boot z lokalneho disku",
            "choose --timeout 20000 --default start linux_sel || goto start",
            "goto ${linux_sel}",
            "",
            ":menu_tools",
            f"menu MAREL Deploy > 3. IT Tools - MAC: {mac}",
            "item --gap -- === Servisne a zachranne nastroje ===",
            "item winpe_diag     MAREL Gold WinPE 11 Diagnostika (bez zapisu na disk)",
        ]
    )
    tools_items = list(os_catalog.get("tools", []))
    avail_tools = [t for t in tools_items if t.get("available") and t.get("id") != "marel-gold-winpe"]
    for tool in tools_items:
        if tool.get("id") == "marel-gold-winpe":
            continue
        tid = str(tool["id"])
        tname = str(tool.get("name") or tid).replace("\n", " ").strip()
        if tool.get("available"):
            lines.append(f"item boot_tool_{tid}   {tname}")
        else:
            lines.append(f"item --gap -- [Nedostupne] {tname}")
    lines.extend(
        [
            "item --gap -- === Navigacia ===",
            "item start          Spat do hlavneho menu",
            "item localboot      Boot z lokalneho disku",
            "choose --timeout 20000 --default start tools_sel || goto start",
            "goto ${tools_sel}",
            "",
            ":winpe_gui",
            f"kernel {files_url}/winpe/wimboot gui",
            f"initrd -n bcd          {files_url}/winpe/bcd          bcd",
            f"initrd -n boot.sdi     {files_url}/winpe/boot.sdi     boot.sdi",
            f"initrd -n startnet.cmd {api_base}/api/winpe/stage/{mac}.cmd?mode=winpe_gui{plat_qs} startnet.cmd",
            f"initrd -n boot.wim     {files_url}/winpe/boot.wim     boot.wim",
            "boot || goto localboot",
            "",
            ":winpe_diag",
            f"kernel {files_url}/winpe/wimboot gui",
            f"initrd -n bcd          {files_url}/winpe/bcd          bcd",
            f"initrd -n boot.sdi     {files_url}/winpe/boot.sdi     boot.sdi",
            f"initrd -n startnet.cmd {api_base}/api/winpe/stage/{mac}.cmd?mode=winpe_test startnet.cmd",
            f"initrd -n boot.wim     {files_url}/winpe/boot.wim     boot.wim",
            "boot || goto localboot",
            "",
            ":shell",
            "shell",
            "goto start",
            "",
        ]
    )

    for w in avail_win:
        wid = str(w["id"])
        if not SLUG_RE.match(wid):
            continue
        prof_id = str(w.get("profile_id") or "win11-ltsc-2024")
        if prof_id not in profiles:
            prof_id = "win11-ltsc-2024"
        label = str(w.get("name") or wid).replace("\n", " ").strip()
        lines.extend(
            [
                f":confirm_{wid}",
                f"menu POZOR! Potvrdit nasadenie OS: {label} na {mac}?",
                "item localboot   [DEFAULT] ZRUSIT a bootovat z lokalneho disku",
                f"item deploy_{wid}   POTVRDIT spustenie WinPE a prepis disku ({wid})",
                "item menu_windows    Spat do menu Windows",
                "choose --timeout 15000 --default localboot confirm_sel || goto localboot",
                "goto ${confirm_sel}",
                "",
                f":deploy_{wid}",
                f"kernel {files_url}/winpe/wimboot gui",
                f"initrd -n bcd          {files_url}/winpe/bcd          bcd",
                f"initrd -n boot.sdi     {files_url}/winpe/boot.sdi     boot.sdi",
                f"initrd -n startnet.cmd {api_base}/api/winpe/stage/{mac}.cmd?os_id={wid}&profile={prof_id}&mode=deploy&confirmed=1{plat_qs} startnet.cmd",
                f"initrd -n boot.wim     {files_url}/winpe/boot.wim     boot.wim",
                "boot || goto localboot",
                "",
            ]
        )

    for lx in avail_linux:
        if SLUG_RE.match(str(lx["id"])):
            lines.extend(_render_linux_boot_section(files_url, lx))

    for tool in avail_tools:
        if SLUG_RE.match(str(tool["id"])):
            lines.extend(_render_tool_boot_section(files_url, tool))

    return "\n".join(lines)


def _render_deploy_stage_cmd(
    jinja_env: Environment,
    api_base: str,
    files_url: str,
    norm_mac: str,
    eff_profile: str,
    prof: dict[str, Any],
    ipxe_platform: str = "",
    wim_path: str | None = None,
    wim_index: int | None = None,
    tpm_bypass: bool = False,
) -> list[str]:
    wim_rel = str(wim_path or prof.get("wim_path") or "wim/win11-ltsc-2024/install.wim").lstrip("/")
    eff_wim_index = int(wim_index or prof.get("wim_index") or 1)
    image_filename = "install.esd" if wim_rel.lower().endswith(".esd") else "install.wim"
    wim_url = f"{files_url}/{wim_rel}"
    drivers_url = f"{files_url}/drivers/offline-drivers.tar"
    unattend_url = f"{api_base}/api/unattend/{norm_mac}.xml?profile={eff_profile}"
    webhook_url = f"{api_base}/api/webhook/status"
    clean_plat = ipxe_platform.strip().lower() if ipxe_platform.strip().lower() in ("efi", "pcbios") else ""

    tmpl = jinja_env.get_template("deploy.cmd.j2")
    rendered = tmpl.render(
        norm_mac=norm_mac,
        eff_profile=eff_profile,
        wim_url=wim_url,
        image_filename=image_filename,
        wim_index=eff_wim_index,
        drivers_url=drivers_url,
        unattend_url=unattend_url,
        webhook_url=webhook_url,
        clean_plat=clean_plat,
        tpm_bypass=bool(tpm_bypass),
    )
    return rendered.splitlines()


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or load_settings()
    store = StateStore(cfg.db_path)
    notifier = HANotifier(cfg.ha_url, cfg.ha_notify_service, cfg.ha_token)
    discovery = NetworkDiscoveryService(store=store, data_dir=cfg.data_dir)
    jinja_env = Environment(
        loader=FileSystemLoader(str(cfg.templates_dir)),
        autoescape=lambda name: bool(name and name.endswith(".xml.j2")),
        keep_trailing_newline=True,
    )
    jinja_env.filters["ps_quote"] = _ps_quote

    app = FastAPI(title="marel-deploy", version=__version__)
    app.state.settings = cfg
    app.state.store = store
    app.state.notifier = notifier
    app.state.discovery = discovery

    seed_catalog_if_empty(store, cfg, load_profiles(cfg.profiles_dir))

    if cfg.static_dir.is_dir():
        app.mount("/static", StaticFiles(directory=str(cfg.static_dir)), name="static")

    @app.get("/", response_class=HTMLResponse)
    def web_cockpit() -> Response:
        index_file = cfg.static_dir / "index.html"
        if not index_file.is_file():
            return HTMLResponse("<h1>MAREL Deploy</h1><p>Web Cockpit assets not found.</p>", status_code=200)
        return FileResponse(index_file, media_type="text/html; charset=utf-8")

    @app.get("/health")
    def health(request: Request) -> dict[str, Any]:
        server_ip, api_base, files_url = resolve_urls(cfg, request)
        profiles = load_profiles(cfg.profiles_dir)
        winpe_st = get_winpe_status(cfg.data_dir)
        winpe_boot = cfg.data_dir / "winpe" / "boot.wim"
        wimboot_bin = cfg.data_dir / "winpe" / "wimboot"
        marel_gui_bin = cfg.data_dir / "winpe" / "tools" / "marel-gui.exe"
        ltsc_wim = cfg.data_dir / "wim" / "win11-ltsc-2024" / "install.wim"
        queue = store.list_queue()
        return {
            "status": "ok",
            "version": __version__,
            "server_ip": server_ip,
            "api_base_url": api_base,
            "files_url": files_url,
            "default_lan_safe_mode": True,
            "menu_timeout_ms": cfg.menu_timeout_ms,
            "profiles": sorted(profiles.keys()),
            "queue_count": len(queue),
            "winpe_status": winpe_st,
            "artifacts": {
                "winpe_boot_wim": winpe_boot.is_file(),
                "winpe_boot_wim_bytes": winpe_boot.stat().st_size if winpe_boot.is_file() else 0,
                "winpe_tier": winpe_st["tier"],
                "wimboot": wimboot_bin.is_file(),
                "marel_gui_exe": marel_gui_bin.is_file(),
                "marel_gui_exe_bytes": marel_gui_bin.stat().st_size if marel_gui_bin.is_file() else 0,
                "win11_ltsc_install_wim": ltsc_wim.is_file(),
                "win11_ltsc_install_wim_bytes": ltsc_wim.stat().st_size if ltsc_wim.is_file() else 0,
            },
        }

    @app.get("/api/catalog")
    def api_catalog(
        request: Request,
        include_disabled: bool = Query(default=False),
    ) -> dict[str, Any]:
        server_ip, api_base, files_url = resolve_urls(cfg, request)
        profiles = load_profiles(cfg.profiles_dir)
        catalog = build_full_catalog_from_store(store, cfg, profiles, include_disabled=include_disabled)
        catalog["winpe"] = get_winpe_status(cfg.data_dir)
        catalog["server"] = {
            "ip": server_ip,
            "api_base_url": api_base,
            "files_url": files_url,
        }
        return catalog

    @app.get("/boot.ipxe", response_class=PlainTextResponse)
    def boot_ipxe(
        request: Request,
        mac: str | None = Query(default=None),
        platform: str = Query(default="unknown"),
        arch: str = Query(default="unknown"),
    ) -> PlainTextResponse:
        _, api_base, files_url = resolve_urls(cfg, request)
        client_ip = request.client.host if request.client else ""
        if not mac:
            bootstrap = "\n".join(
                [
                    "#!ipxe",
                    "dhcp || true",
                    f"chain --autofree {api_base}/boot.ipxe?mac=${{net0/mac}}&platform=${{platform}}&arch=${{buildarch}} || exit 1",
                    "",
                ]
            )
            return PlainTextResponse(bootstrap, media_type="text/plain")

        try:
            norm_mac = normalize_mac(mac)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        entry = store.get_queue_entry(norm_mac, include_secrets=False)
        if entry and entry["auto_boot"] and entry["status"] in ("queued", "pxe_served"):
            if entry["mode"] == "boot_item":
                job_cfg = entry.get("job_config") or {}
                item_id = str(job_cfg.get("boot_item_id") or job_cfg.get("os_id") or "").strip()
                profiles = load_profiles(cfg.profiles_dir)
                os_item = (
                    resolve_os_item_from_store(store, cfg, profiles, item_id, include_disabled=False)
                    if item_id
                    else None
                )
                if os_item and os_item.get("family") in ("linux", "tools") and os_item.get("available"):
                    store.record_status(
                        mac=norm_mac,
                        state="pxe_served",
                        ip=client_ip,
                        message=f"One-shot boot_item served (id={item_id}, family={os_item['family']})",
                        details={
                            "platform": platform,
                            "arch": arch,
                            "mode": "boot_item",
                            "boot_item_id": item_id,
                            "family": os_item["family"],
                        },
                    )
                    logger.info("Served one-shot boot_item %s for %s (ip=%s)", item_id, norm_mac, client_ip)
                    script = _render_direct_boot_item_script(files_url, norm_mac, os_item)
                    return PlainTextResponse(script, media_type="text/plain")

                logger.warning(
                    "Invalid or unavailable boot_item '%s' for %s; disabling auto_boot and falling back to safe menu",
                    item_id,
                    norm_mac,
                )
                store.record_status(
                    mac=norm_mac,
                    state="failed",
                    ip=client_ip,
                    message=f"boot_item unavailable or invalid: {item_id}",
                    details={
                        "platform": platform,
                        "arch": arch,
                        "mode": "boot_item",
                        "boot_item_id": item_id,
                    },
                )
            else:
                store.record_status(
                    mac=norm_mac,
                    state="pxe_served",
                    ip=client_ip,
                    message=f"Auto-boot WinPE served (profile={entry['profile']}, mode={entry['mode']})",
                    details={"platform": platform, "arch": arch, "profile": entry["profile"], "mode": entry["mode"]},
                )
                logger.info("Served queued WinPE boot for %s (ip=%s, profile=%s)", norm_mac, client_ip, entry["profile"])
                script = _render_wimboot_script(
                    files_url=files_url,
                    api_base=api_base,
                    mac=norm_mac,
                    profile_id=entry["profile"],
                    mode=entry["mode"],
                    platform=platform,
                )
                return PlainTextResponse(script, media_type="text/plain")

        profiles = load_profiles(cfg.profiles_dir)
        os_catalog = build_full_catalog_from_store(store, cfg, profiles, include_disabled=False)["os"]
        menu = _render_safe_menu(
            files_url=files_url,
            api_base=api_base,
            mac=norm_mac,
            profiles=profiles,
            os_catalog=os_catalog,
            timeout_ms=cfg.menu_timeout_ms,
            platform=platform,
        )
        return PlainTextResponse(menu, media_type="text/plain")

    @app.get("/api/profiles")
    def api_profiles() -> dict[str, Any]:
        profiles = load_profiles(cfg.profiles_dir)
        return {"count": len(profiles), "profiles": list(profiles.values())}

    @app.get("/api/clients")
    def api_clients() -> dict[str, Any]:
        clients = store.list_clients()
        return {"count": len(clients), "clients": clients}

    @app.get("/api/network-devices")
    def api_network_devices(
        request: Request,
        refresh: bool = Query(default=False),
    ) -> dict[str, Any]:
        server_ip = resolve_server_ip(request=request, configured_ip=cfg.server_ip)
        return app.state.discovery.discover(refresh=refresh, server_ip_override=server_ip)

    @app.get("/api/queue")
    def api_list_queue() -> dict[str, Any]:
        entries = store.list_queue()
        return {
            "count": len(entries),
            "macs": [e["mac"] for e in entries],
            "entries": entries,
        }

    def _save_job(target_mac: str, req: JobRequest) -> dict[str, Any]:
        profiles = load_profiles(cfg.profiles_dir)
        if req.mode not in VALID_MODES:
            raise HTTPException(status_code=400, detail=f"Invalid mode: {req.mode}")

        if req.mode == "boot_item":
            target_item_id = (req.boot_item_id or req.os_id or "").strip()
            os_item = resolve_os_item_from_store(store, cfg, profiles, target_item_id, include_disabled=False)
            if os_item is None:
                raise HTTPException(status_code=400, detail=f"Unknown boot_item ID: {target_item_id}")
            if os_item.get("family") not in ("linux", "tools"):
                raise HTTPException(status_code=400, detail="mode='boot_item' supports only linux or tools items")
            if not os_item.get("available"):
                raise HTTPException(
                    status_code=400,
                    detail=f"Selected boot_item is not available on server: {target_item_id}",
                )
            eff_profile = req.profile if (req.profile and req.profile in profiles) else "win11-ltsc-2024"
            job_config = {
                "os_id": target_item_id,
                "boot_item_id": target_item_id,
                "boot_item_family": os_item["family"],
                "boot_type": os_item.get("boot_type", ""),
                "accounts": [],
                "selected_apps": [],
                "allow_online_winget": False,
            }
            try:
                entry = store.upsert_queue_entry(
                    mac=target_mac,
                    profile=eff_profile,
                    hostname=req.hostname,
                    mode="boot_item",
                    auto_boot=req.auto_boot,
                    notes=req.notes,
                    job_config=job_config,
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {"ok": True, "entry": entry}

        os_item = resolve_os_item_from_store(store, cfg, profiles, req.os_id, include_disabled=False)
        if os_item is not None:
            if os_item.get("family") != "windows":
                raise HTTPException(
                    status_code=400,
                    detail="Only Windows OS images are supported in Windows deploy jobs; boot Linux/IT Tools directly via iPXE menu.",
                )
            if not os_item.get("available"):
                raise HTTPException(
                    status_code=400,
                    detail=f"Selected OS image is not available on server: {req.os_id}",
                )
        eff_profile = req.profile
        if not eff_profile:
            if os_item and os_item.get("profile_id") in profiles:
                eff_profile = str(os_item["profile_id"])
            elif req.os_id in profiles:
                eff_profile = req.os_id
            else:
                eff_profile = "win11-ltsc-2024"

        if eff_profile not in profiles:
            raise HTTPException(status_code=404, detail=f"Unknown profile: {eff_profile}")

        if os_item is None and req.os_id not in profiles:
            raise HTTPException(status_code=404, detail=f"Unknown OS ID: {req.os_id}")

        prof = profiles[eff_profile]
        db_apps = store.list_app_catalog_items(include_disabled=True)
        valid_app_ids = {str(a["id"]) for a in db_apps}
        unknown_apps = [aid for aid in req.selected_apps if aid not in valid_app_ids]
        if unknown_apps:
            raise HTTPException(status_code=400, detail=f"Unknown app IDs: {', '.join(unknown_apps)}")

        accounts_payload = [
            {
                "username": acc.username,
                "role": acc.role,
                "password": acc.password,
                "require_password_change": bool(acc.require_password_change),
            }
            for acc in req.accounts
        ]

        supports_tpm = bool(os_item.get("supports_tpm_bypass", True)) if os_item else True
        job_config = {
            "os_id": req.os_id,
            "wim_path": (os_item.get("wim_path") if os_item else None) or prof.get("wim_path") or "wim/win11-ltsc-2024/install.wim",
            "wim_index": int((os_item.get("wim_index") if os_item else None) or prof.get("wim_index") or 1),
            "tpm_bypass": bool(req.tpm_bypass) and supports_tpm,
            "accounts": accounts_payload,
            "selected_apps": list(dict.fromkeys(req.selected_apps)),
            "allow_online_winget": bool(req.allow_online_winget),
            "create_toolbox_shortcut": bool(req.create_toolbox_shortcut),
        }

        try:
            entry = store.upsert_queue_entry(
                mac=target_mac,
                profile=eff_profile,
                hostname=req.hostname,
                mode=req.mode,
                auto_boot=req.auto_boot,
                notes=req.notes,
                job_config=job_config,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "entry": entry}

    @app.post("/api/queue")
    def api_add_queue(req: QueueRequest) -> dict[str, Any]:
        profiles = load_profiles(cfg.profiles_dir)
        if req.profile not in profiles:
            raise HTTPException(status_code=404, detail=f"Unknown profile: {req.profile}")
        if req.mode not in VALID_MODES:
            raise HTTPException(status_code=400, detail=f"Invalid mode: {req.mode}")
        if req.mode == "boot_item":
            raise HTTPException(
                status_code=400,
                detail="Use POST /api/jobs or PUT /api/queue/{mac} with os_id/boot_item_id for mode='boot_item'",
            )
        try:
            entry = store.upsert_queue_entry(
                mac=req.mac,
                profile=req.profile,
                hostname=req.hostname,
                mode=req.mode,
                auto_boot=req.auto_boot,
                notes=req.notes,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "entry": entry}

    @app.post("/api/jobs")
    def api_create_job(req: JobRequest) -> dict[str, Any]:
        if not req.mac or not req.mac.strip():
            raise HTTPException(status_code=400, detail="MAC address is required")
        return _save_job(req.mac, req)

    @app.put("/api/queue/{mac}")
    def api_put_queue(mac: str, req: JobRequest) -> dict[str, Any]:
        return _save_job(mac, req)

    @app.post("/api/jobs/{mac}/cancel")
    def api_cancel_job(mac: str) -> dict[str, Any]:
        try:
            entry = store.cancel_job(mac)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not entry:
            raise HTTPException(status_code=404, detail="MAC not found in queue")
        return {"ok": True, "entry": entry}

    @app.delete("/api/queue/{mac}")
    def api_delete_queue(mac: str) -> dict[str, Any]:
        try:
            deleted = store.delete_queue_entry(mac)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not deleted:
            raise HTTPException(status_code=404, detail="MAC not found in queue")
        return {"ok": True, "mac": normalize_mac(mac)}

    def _resolve_stage(
        mac: str,
        mode: str | None,
        profile: str | None,
        confirmed: int,
    ) -> tuple[str, str, str, dict[str, Any], bool, dict[str, Any] | None]:
        norm_mac = normalize_mac(mac)
        entry = store.get_queue_entry(norm_mac, include_secrets=False)
        profiles = load_profiles(cfg.profiles_dir)

        eff_profile = profile or (entry["profile"] if entry else "win11-ltsc-2024")
        if eff_profile not in profiles:
            eff_profile = "win11-ltsc-2024"
        prof = profiles.get(eff_profile) or {}

        requested_mode = mode or (entry["mode"] if entry else "winpe_test")
        if requested_mode not in VALID_MODES:
            requested_mode = "winpe_test"

        queued_deploy = (
            entry is not None
            and entry["mode"] in DEPLOY_MODES
            and entry["status"] in QUEUE_DEPLOYABLE_STATES
        )
        manual_confirm = confirmed == 1 and eff_profile in profiles
        allow_destructive = requested_mode in DEPLOY_MODES and (queued_deploy or manual_confirm)
        if allow_destructive:
            eff_mode = requested_mode
        elif requested_mode in ("winpe_gui", "winpe_gui_smoke"):
            eff_mode = requested_mode
        else:
            eff_mode = "winpe_test"
        return norm_mac, eff_mode, eff_profile, prof, allow_destructive, entry

    @app.get("/api/winpe/stage/{mac}.cmd", response_class=PlainTextResponse)
    def api_winpe_stage(
        mac: str,
        request: Request,
        mode: str | None = Query(default=None),
        profile: str | None = Query(default=None),
        os_id: str | None = Query(default=None),
        confirmed: int = Query(default=0),
        platform: str | None = Query(default=None),
    ) -> PlainTextResponse:
        _, api_base, files_url = resolve_urls(cfg, request)
        try:
            norm_mac, eff_mode, eff_profile, prof, allow_destructive, _entry = _resolve_stage(
                mac=mac, mode=mode, profile=profile, confirmed=confirmed
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        plat_clean = (platform or "").strip().lower()
        plat_qs = f"&platform={plat_clean}" if plat_clean in ("efi", "pcbios") else ""

        # CRLF line endings are required by Windows cmd.exe inside WinPE!
        lines = [
            "@echo off",
            "echo =====================================================",
            f"echo   MAREL Deploy Gold WinPE  (MAC: {norm_mac})",
            f"echo   Profile: {eff_profile}   Mode: {eff_mode}",
            "echo =====================================================",
            "wpeinit",
            "echo [marel-deploy] Waiting for DHCP network interface...",
            "set NET_OK=0",
            "for /L %%i in (1,1,30) do (",
            f"  curl.exe -sS --max-time 3 {api_base}/health >NUL 2>&1 && (",
            "    set NET_OK=1",
            "    goto :net_ready",
            "  )",
            "  ping -n 2 127.0.0.1 >NUL",
            ")",
            ":net_ready",
            "echo [marel-deploy] Network ready (NET_OK=%NET_OK%). Reporting winpe_booted...",
            f'curl.exe -sS -X POST "{api_base}/api/webhook/status" -H "Content-Type: application/json" -d "{{\\"mac\\":\\"{norm_mac}\\",\\"state\\":\\"winpe_booted\\",\\"profile\\":\\"{eff_profile}\\",\\"message\\":\\"Gold WinPE booted via iPXE+wimboot\\",\\"details\\":{{\\"mode\\":\\"{eff_mode}\\"}}}}"',
            "echo.",
        ]
        if eff_mode in ("winpe_gui", "winpe_gui_smoke"):
            gui_url = f"{files_url}/winpe/tools/marel-gui.exe"
            sha_url = f"{files_url}/winpe/tools/marel-gui.exe.sha256"
            smoke_flag = " --auto-smoke" if eff_mode == "winpe_gui_smoke" else ""
            if plat_clean == "efi":
                gui_plat_init = [
                    "set \"GUI_PLAT=efi\"",
                    "set \"DEPLOY_PLAT=efi\"",
                ]
            elif plat_clean == "pcbios":
                gui_plat_init = [
                    "set \"GUI_PLAT=bios\"",
                    "set \"DEPLOY_PLAT=pcbios\"",
                ]
            else:
                gui_plat_init = [
                    "wpeutil UpdateBootInfo >NUL 2>&1",
                    "reg query HKLM\\System\\CurrentControlSet\\Control /v PEFirmwareType > X:\\fw.txt 2>&1",
                    "findstr /I \"0x2\" X:\\fw.txt >NUL",
                    "if errorlevel 1 (",
                    "  set \"GUI_PLAT=bios\"",
                    "  set \"DEPLOY_PLAT=pcbios\"",
                    ") else (",
                    "  set \"GUI_PLAT=efi\"",
                    "  set \"DEPLOY_PLAT=efi\"",
                    ")",
                ]
            lines.extend(gui_plat_init)
            lines.extend(
                [
                    f"echo [marel-deploy] Downloading WinPE GUI binary from {gui_url} ...",
                    f'curl.exe -fsSL --retry 3 --connect-timeout 15 -o X:\\marel-gui.exe "{gui_url}"',
                    "if errorlevel 1 (",
                    "  echo [marel-deploy] ERROR: Failed to download X:\\marel-gui.exe",
                    "  cmd /k",
                    "  goto :eof",
                    ")",
                    f'curl.exe -fsSL --retry 3 --connect-timeout 15 -o X:\\marel-gui.exe.sha256 "{sha_url}"',
                    "if errorlevel 1 (",
                    "  echo [marel-deploy] ERROR: Failed to download X:\\marel-gui.exe.sha256",
                    "  cmd /k",
                    "  goto :eof",
                    ")",
                    "set \"EXPECTED_SHA=\"",
                    "for /f \"tokens=1\" %%h in (X:\\marel-gui.exe.sha256) do if not defined EXPECTED_SHA set \"EXPECTED_SHA=%%h\"",
                    "if not defined EXPECTED_SHA (",
                    "  echo [marel-deploy] ERROR: Empty SHA-256 manifest for X:\\marel-gui.exe",
                    "  cmd /k",
                    "  goto :eof",
                    ")",
                    "where certutil.exe >NUL 2>&1 || goto :gui_skip_certutil",
                    "set \"ACTUAL_SHA=\"",
                    "for /f \"skip=1 delims=\" %%a in ('certutil.exe -hashfile X:\\marel-gui.exe SHA256') do (",
                    "  if not defined ACTUAL_SHA set \"ACTUAL_SHA=%%a\"",
                    ")",
                    "set \"ACTUAL_SHA=%ACTUAL_SHA: =%\"",
                    "if /I not \"%ACTUAL_SHA%\"==\"%EXPECTED_SHA%\" (",
                    "  echo [marel-deploy] ERROR: SHA-256 mismatch for X:\\marel-gui.exe! Expected %EXPECTED_SHA%, got %ACTUAL_SHA%",
                    "  cmd /k",
                    "  goto :eof",
                    ")",
                    "echo [marel-deploy] SHA-256 verified via certutil (%EXPECTED_SHA%).",
                    ":gui_skip_certutil",
                    f'echo [marel-deploy] Launching MAREL Deploy GUI (platform=%GUI_PLAT%, mode={eff_mode})...',
                    f'start "" /WAIT X:\\marel-gui.exe --server "{api_base}" --mac "{norm_mac}" --platform "%GUI_PLAT%" --verify-self-sha256 "%EXPECTED_SHA%"{smoke_flag}',
                    "set \"GUI_RC=%ERRORLEVEL%\"",
                    "echo [marel-deploy] GUI exited with code %GUI_RC%.",
                    "if \"%GUI_RC%\"==\"0\" goto :gui_run_deploy",
                    "if \"%GUI_RC%\"==\"10\" goto :gui_cmd_console",
                    "if \"%GUI_RC%\"==\"20\" goto :gui_reboot",
                    "echo [marel-deploy] ERROR: Unexpected GUI exit code %GUI_RC%. Dropping to WinPE CMD.",
                    "cmd /k",
                    "goto :eof",
                    ":gui_run_deploy",
                    f'echo [marel-deploy] Fetching deploy pipeline from {api_base}/api/stage/{norm_mac}/deploy.cmd ...',
                    f'curl.exe -fsSL "{api_base}/api/stage/{norm_mac}/deploy.cmd?platform=%DEPLOY_PLAT%" -o X:\\deploy.cmd',
                    "if errorlevel 1 (",
                    "  echo [marel-deploy] ERROR: Failed to download X:\\deploy.cmd after GUI submission",
                    "  cmd /k",
                    "  goto :eof",
                    ")",
                    "call X:\\deploy.cmd",
                    "goto :eof",
                    ":gui_cmd_console",
                    "echo [marel-deploy] Dropping to interactive WinPE CMD console.",
                    "cmd /k",
                    "goto :eof",
                    ":gui_reboot",
                    "echo [marel-deploy] Rebooting PC...",
                    "wpeutil reboot",
                    "goto :eof",
                ]
            )
        elif not allow_destructive:
            lines.extend(
                [
                    "echo [marel-deploy] Safe winpe_test mode: non-destructive check complete.",
                    "echo [marel-deploy] Disks detected (read-only):",
                    "echo list disk | diskpart",
                    "echo [marel-deploy] Dropping to WinPE shell (disk untouched).",
                    "cmd /k",
                ]
            )
        else:
            os_qs = f"&os_id={os_id.strip()}" if os_id and SLUG_RE.match(os_id.strip()) else ""
            if confirmed == 1:
                deploy_url = (
                    f"{api_base}/api/winpe/deploy/{norm_mac}.cmd"
                    f"?profile={eff_profile}&mode={eff_mode}&confirmed=1{os_qs}{plat_qs}"
                )
            elif plat_clean in ("efi", "pcbios"):
                deploy_url = f"{api_base}/api/winpe/deploy/{norm_mac}.cmd?platform={plat_clean}"
            else:
                deploy_url = f"{api_base}/api/winpe/deploy/{norm_mac}.cmd"
            lines.extend(
                [
                    f"echo [marel-deploy] Downloading deploy script from {deploy_url} ...",
                    f'curl.exe -fsSL "{deploy_url}" -o X:\\deploy.cmd',
                    "if errorlevel 1 (",
                    "  echo [marel-deploy] ERROR: Failed to download X:\\deploy.cmd",
                    f'  curl.exe -sS -X POST "{api_base}/api/webhook/status" -H "Content-Type: application/json" -d "{{\\"mac\\":\\"{norm_mac}\\",\\"state\\":\\"failed\\",\\"profile\\":\\"{eff_profile}\\",\\"message\\":\\"Failed to download /api/winpe/deploy script\\"}}"',
                    "  cmd /k",
                    "  goto :eof",
                    ")",
                    "call X:\\deploy.cmd",
                ]
            )

        body = "\r\n".join(lines) + "\r\n"
        return PlainTextResponse(body, media_type="text/plain")

    @app.get("/api/winpe/deploy/{mac}.cmd", response_class=PlainTextResponse)
    @app.get("/api/stage/{mac}/deploy.cmd", response_class=PlainTextResponse)
    def api_winpe_deploy_cmd(
        mac: str,
        request: Request,
        mode: str | None = Query(default=None),
        profile: str | None = Query(default=None),
        os_id: str | None = Query(default=None),
        confirmed: int = Query(default=0),
        platform: str | None = Query(default=None),
    ) -> PlainTextResponse:
        _, api_base, files_url = resolve_urls(cfg, request)
        try:
            norm_mac, _eff_mode, eff_profile, prof, allow_destructive, entry = _resolve_stage(
                mac=mac, mode=mode, profile=profile, confirmed=confirmed
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if not allow_destructive:
            raise HTTPException(status_code=403, detail="Destructive deploy not authorized for this MAC")

        eff_platform = (platform or "").strip().lower()
        if eff_platform not in ("efi", "pcbios"):
            eff_platform = store.get_last_known_platform(norm_mac)

        profiles = load_profiles(cfg.profiles_dir)
        job_cfg = (entry or {}).get("job_config") or {}
        eff_os_id = (os_id or "").strip() or str(job_cfg.get("os_id") or "")
        os_item = resolve_os_item_from_store(store, cfg, profiles, eff_os_id, include_disabled=True) if eff_os_id else None

        if os_id and os_item and os_item.get("family") == "windows":
            wim_path = os_item.get("wim_path") or prof.get("wim_path")
            wim_index = os_item.get("wim_index") or prof.get("wim_index")
            tpm_bypass = bool(job_cfg.get("tpm_bypass", os_item.get("default_tpm_bypass", False)))
        else:
            wim_path = job_cfg.get("wim_path") or (os_item.get("wim_path") if os_item else None) or prof.get("wim_path")
            wim_index = job_cfg.get("wim_index") or (os_item.get("wim_index") if os_item else None) or prof.get("wim_index")
            tpm_bypass = bool(job_cfg.get("tpm_bypass", False))

        lines = [
            "@echo off",
            *_render_deploy_stage_cmd(
                jinja_env,
                api_base,
                files_url,
                norm_mac,
                eff_profile,
                prof,
                ipxe_platform=eff_platform,
                wim_path=wim_path,
                wim_index=wim_index,
                tpm_bypass=tpm_bypass,
            ),
        ]
        body = "\r\n".join(lines) + "\r\n"
        return PlainTextResponse(body, media_type="text/plain")

    @app.get("/api/winpe/stage/{mac}")
    def api_winpe_stage_json(
        mac: str,
        request: Request,
        mode: str | None = Query(default=None),
        profile: str | None = Query(default=None),
        os_id: str | None = Query(default=None),
        confirmed: int = Query(default=0),
    ) -> dict[str, Any]:
        _, api_base, files_url = resolve_urls(cfg, request)
        try:
            norm_mac, eff_mode, eff_profile, prof, allow_destructive, entry = _resolve_stage(
                mac=mac, mode=mode, profile=profile, confirmed=confirmed
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        client_ip = request.client.host if request.client else ""
        if entry:
            store.record_status(
                mac=norm_mac,
                state="winpe_booted",
                ip=client_ip,
                message="WinPE stage queried via JSON API",
                details={"mode": eff_mode, "profile": eff_profile},
            )

        profiles = load_profiles(cfg.profiles_dir)
        job_cfg = (entry or {}).get("job_config") or {}
        eff_os_id = (os_id or "").strip() or str(job_cfg.get("os_id") or "")
        os_item = resolve_os_item_from_store(store, cfg, profiles, eff_os_id, include_disabled=True) if eff_os_id else None
        wim_rel = str(
            (os_item.get("wim_path") if (os_id and os_item) else None)
            or job_cfg.get("wim_path")
            or prof.get("wim_path")
            or "wim/win11-ltsc-2024/install.wim"
        ).lstrip("/")
        wim_idx = int(
            (os_item.get("wim_index") if (os_id and os_item) else None)
            or job_cfg.get("wim_index")
            or prof.get("wim_index")
            or 1
        )
        hostname = entry["hostname"] if entry else f"PC-{norm_mac.replace(':', '')[-6:].upper()}"
        return {
            "mac": norm_mac,
            "mode": eff_mode,
            "profile": eff_profile,
            "os_id": eff_os_id or eff_profile,
            "tpm_bypass": bool(job_cfg.get("tpm_bypass", False)),
            "hostname": hostname,
            "status": entry["status"] if entry else "unregistered",
            "auto_boot": entry["auto_boot"] if entry else False,
            "allow_destructive": allow_destructive,
            "wim_url": f"{files_url}/{wim_rel}",
            "wim_index": wim_idx,
            "drivers_url": f"{files_url}/drivers/offline-drivers.tar",
            "unattend_url": f"{api_base}/api/unattend/{norm_mac}.xml?profile={eff_profile}",
            "bootstrap_url": f"{api_base}/api/bootstrap/{norm_mac}.ps1?profile={eff_profile}",
        }

    def _build_app_catalog_map() -> dict[str, dict[str, Any]]:
        app_catalog_map: dict[str, dict[str, Any]] = {}
        for a in store.list_app_catalog_items(include_disabled=True):
            ex = dict(a.get("extra") or {})
            app_catalog_map[str(a["id"])] = {
                "id": a["id"],
                "name": a["name"],
                "install_source": a["install_source"],
                "installer_type": ex.get("installer_type", "exe"),
                "silent_args": a["silent_args"],
                "winget_id": a["winget_id"],
                "extract_dir": ex.get("extract_dir", ""),
                "post_extract_cmd": ex.get("post_extract_cmd", ""),
            }
        return app_catalog_map

    def _resolve_teamviewer_host_ctx(selected_apps: list[str]) -> dict[str, Any] | None:
        if "teamviewer-host" not in selected_apps:
            return None
        tv_cfg = _load_teamviewer_host_config(cfg.data_dir)
        tv_custom_id = str(tv_cfg.get("custom_config_id") or "").strip()
        tv_assign_id = str(tv_cfg.get("assignment_id") or "").strip()
        tv_alias = str(tv_cfg.get("device_alias_template") or "%COMPUTERNAME%").strip() or "%COMPUTERNAME%"
        tv_msi_path = cfg.data_dir / "cache" / "apps" / TV_MSI_FILENAME
        if tv_custom_id and tv_assign_id and tv_msi_path.is_file() and tv_msi_path.stat().st_size > 0:
            tv_size = tv_msi_path.stat().st_size
            tv_sha = str(tv_cfg.get("msi_sha256") or "").strip()
            if not tv_sha or int(tv_cfg.get("msi_size_bytes") or 0) != tv_size:
                tv_sha = _sha256_file(tv_msi_path)
            return {
                "msi_filename": TV_MSI_FILENAME,
                "msi_sha256": tv_sha,
                "custom_config_id": tv_custom_id,
                "assignment_id": tv_assign_id,
                "device_alias_template": tv_alias,
            }
        return None

    def _build_template_context(
        norm_mac: str,
        prof: dict[str, Any],
        entry: dict[str, Any] | None,
        api_base: str,
        files_url: str,
    ) -> dict[str, Any]:
        hostname = entry["hostname"] if entry else f"PC-{norm_mac.replace(':', '')[-6:].upper()}"
        job_cfg = (entry or {}).get("job_config") or {}
        raw_accounts = list(job_cfg.get("accounts") or [])

        if raw_accounts:
            job_accounts = [
                {
                    "username": str(a.get("username") or "marel-admin"),
                    "role": str(a.get("role") or "standard"),
                    "password": "" if a.get("password") in (None, "[REDACTED]") else str(a.get("password")),
                    "require_password_change": bool(a.get("require_password_change", False)),
                }
                for a in raw_accounts
            ]
            primary_admin = next((a for a in job_accounts if a["role"] == "admin"), job_accounts[0])
        else:
            default_user = str(prof.get("local_admin_user") or "marel-admin")
            primary_admin = {
                "username": default_user,
                "role": "admin",
                "password": "",
                "require_password_change": False,
            }
            job_accounts = [primary_admin]

        if "selected_apps" in job_cfg:
            selected_apps = [str(a) for a in (job_cfg.get("selected_apps") or [])]
        else:
            selected_apps = list(prof.get("offline_apps") or [])
            if prof.get("install_qemu_guest_agent") and "qemu-guest-agent" not in selected_apps:
                selected_apps.insert(0, "qemu-guest-agent")

        if "allow_online_winget" in job_cfg:
            allow_online_winget = bool(job_cfg.get("allow_online_winget"))
        else:
            allow_online_winget = bool(prof.get("allow_online_winget", False))

        return {
            "mac": norm_mac,
            "hostname": hostname,
            "profile": prof,
            "primary_admin": primary_admin,
            "job_accounts": job_accounts,
            "selected_apps": selected_apps,
            "allow_online_winget": allow_online_winget,
            "create_toolbox_shortcut": bool(job_cfg.get("create_toolbox_shortcut", False)),
            "toolbox_url": f"{files_url}/toolbox/",
            "live_ninite": False,
            "live_pin": "",
            "app_catalog_map": _build_app_catalog_map(),
            "teamviewer_host": _resolve_teamviewer_host_ctx(selected_apps),
            "api_base_url": api_base,
            "files_url": files_url,
        }

    @app.get("/api/unattend/{mac}.xml")
    def api_unattend_xml(
        mac: str,
        request: Request,
        profile: str | None = Query(default=None),
    ) -> Response:
        _, api_base, files_url = resolve_urls(cfg, request)
        try:
            norm_mac = normalize_mac(mac)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        entry = store.get_queue_entry(norm_mac, include_secrets=True)
        profiles = load_profiles(cfg.profiles_dir)
        prof_id = profile or (entry["profile"] if entry else "win11-ltsc-2024")
        prof = profiles.get(prof_id)
        if not prof:
            raise HTTPException(status_code=404, detail=f"Profile not found: {prof_id}")

        ctx = _build_template_context(norm_mac, prof, entry, api_base=api_base, files_url=files_url)
        tmpl = jinja_env.get_template("unattend.xml.j2")
        xml_content = tmpl.render(**ctx)
        return Response(content=xml_content, media_type="application/xml; charset=utf-8")

    @app.get("/api/bootstrap/{mac}.ps1", response_class=PlainTextResponse)
    def api_bootstrap_ps1(
        mac: str,
        request: Request,
        profile: str | None = Query(default=None),
    ) -> PlainTextResponse:
        _, api_base, files_url = resolve_urls(cfg, request)
        try:
            norm_mac = normalize_mac(mac)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        entry = store.get_queue_entry(norm_mac, include_secrets=True)
        profiles = load_profiles(cfg.profiles_dir)
        prof_id = profile or (entry["profile"] if entry else "win11-ltsc-2024")
        prof = profiles.get(prof_id)
        if not prof:
            raise HTTPException(status_code=404, detail=f"Profile not found: {prof_id}")

        ctx = _build_template_context(norm_mac, prof, entry, api_base=api_base, files_url=files_url)
        tmpl = jinja_env.get_template("bootstrap.ps1.j2")
        ps1_content = tmpl.render(**ctx)
        return PlainTextResponse(ps1_content, media_type="text/plain; charset=utf-8")

    @app.post("/api/webhook/status")
    def api_webhook_status(req: WebhookStatusRequest, request: Request) -> dict[str, Any]:
        if req.state not in VALID_STATES:
            raise HTTPException(status_code=400, detail=f"Invalid state: {req.state}")
        client_ip = req.ip or (request.client.host if request.client else "")
        details = dict(req.details)

        try:
            norm_mac = normalize_mac(req.mac)
            if req.state == "install_complete" and "total_duration_seconds" not in details:
                elapsed = store.get_deploy_elapsed_seconds(norm_mac)
                if elapsed is not None:
                    details["total_duration_seconds"] = elapsed
            entry = store.record_status(
                mac=norm_mac,
                state=req.state,
                ip=client_ip,
                message=req.message,
                details=details,
                profile=req.profile,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        notified = False
        if req.state in NOTIFY_STATES:
            title = f"MAREL Deploy: {entry['hostname']} ({req.state})"
            msg = (
                f"Profil: {entry['profile']} | MAC: {entry['mac']} | "
                f"IP: {client_ip or 'n/a'}"
            )
            if req.state == "install_complete":
                dur_str = _format_duration(details.get("total_duration_seconds"))
                msg = f"Inštalácia dokončená ({dur_str}) | " + msg
            elif req.state == "deploy_started":
                msg = "Spustená čistá inštalácia OS | " + msg
            elif req.message:
                msg += f" | {req.message}"
            notified = notifier.notify(title=title, message=msg)

        return {"ok": True, "entry": entry, "ha_notified": notified}

    @app.post("/api/events/{mac}")
    def api_client_event(mac: str, req: ClientEventRequest, request: Request) -> dict[str, Any]:
        if req.state not in VALID_STATES:
            raise HTTPException(status_code=400, detail=f"Invalid state: {req.state}")
        client_ip = request.client.host if request.client else ""
        clean_details = _sanitize_event_details(req.details)
        try:
            norm_mac = normalize_mac(mac)
            entry = store.record_status(
                mac=norm_mac,
                state=req.state,
                ip=client_ip,
                message=req.message,
                details=clean_details,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "mac": norm_mac, "state": req.state, "entry": entry}

    @app.get("/api/events")
    def api_events(mac: str | None = Query(default=None), limit: int = Query(default=50)) -> dict[str, Any]:
        try:
            events = store.list_events(mac=mac, limit=limit)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"count": len(events), "events": events}

    # ------------------------------------------------------------------
    # Phase 4B: OS, Apps, RustDesk Config & Presets CRUD API
    # ------------------------------------------------------------------

    @app.patch("/api/catalog/os/{os_id}")
    def api_patch_catalog_os(os_id: str, req: OsUpdateRequest) -> dict[str, Any]:
        updates: dict[str, Any] = {}
        if req.name is not None:
            clean_name = req.name.strip()
            if not clean_name:
                raise HTTPException(status_code=400, detail="OS name cannot be empty")
            updates["name"] = clean_name
        if req.notes is not None:
            updates["notes"] = req.notes.strip()
        if req.sort_order is not None:
            updates["sort_order"] = int(req.sort_order)
        if req.enabled is not None:
            updates["enabled"] = bool(req.enabled)
        if req.wim_index is not None:
            if req.wim_index < 1:
                raise HTTPException(status_code=400, detail="wim_index must be >= 1")
            updates["wim_index"] = int(req.wim_index)
        if req.boot_args is not None:
            updates["boot_args"] = req.boot_args.strip()
        if req.category is not None:
            updates["category"] = req.category

        updated = store.update_os_catalog_item(os_id, updates)
        if not updated:
            raise HTTPException(status_code=404, detail=f"OS item not found: {os_id}")
        return {"ok": True, "item": updated}

    @app.post("/api/catalog/os/reorder")
    def api_reorder_catalog_os(req: OsReorderRequest) -> dict[str, Any]:
        orders: list[tuple[str, int]] = []
        if req.items:
            orders = [(it.id, int(it.sort_order)) for it in req.items]
        elif req.ids:
            orders = [(oid, (idx + 1) * 10) for idx, oid in enumerate(req.ids)]
        else:
            raise HTTPException(status_code=400, detail="Provide items or ids for reorder")
        count = store.reorder_os_catalog_items(orders)
        return {"ok": True, "updated": count}

    @app.delete("/api/catalog/os/{os_id}")
    def api_delete_catalog_os(
        os_id: str,
        delete_files: bool = Query(default=False),
    ) -> dict[str, Any]:
        existing = store.get_os_catalog_item(os_id)
        if not existing:
            raise HTTPException(status_code=404, detail=f"OS item not found: {os_id}")

        target_paths = collect_os_item_artifact_paths(existing)
        store.delete_os_catalog_item(os_id)

        deleted_files: list[str] = []
        skipped_shared_files: list[str] = []
        if delete_files and target_paths:
            remaining_rows = store.list_os_catalog_items(include_disabled=True)
            in_use: set[str] = set()
            for r in remaining_rows:
                in_use.update(collect_os_item_artifact_paths(r))

            allowed_roots = [(cfg.data_dir / sub).resolve() for sub in ("wim", "linux", "tools")]
            for rel in target_paths:
                if rel in in_use:
                    skipped_shared_files.append(rel)
                    continue
                if not any(rel.startswith(prefix) for prefix in ("wim/", "linux/", "tools/")):
                    continue
                try:
                    full_path = safe_resolve_under(cfg.data_dir, rel)
                except ValueError:
                    continue
                if not any(full_path.is_relative_to(root) for root in allowed_roots):
                    continue
                if full_path.is_file():
                    full_path.unlink(missing_ok=True)
                    deleted_files.append(rel)
                # Remove empty parent directories up to (but not including) wim/linux/tools root
                parent = full_path.parent
                while parent not in allowed_roots and any(parent.is_relative_to(root) for root in allowed_roots):
                    try:
                        if parent.is_dir() and not any(parent.iterdir()):
                            parent.rmdir()
                            parent = parent.parent
                        else:
                            break
                    except OSError:
                        break

        return {
            "ok": True,
            "id": os_id,
            "deleted_files": deleted_files,
            "skipped_shared_files": skipped_shared_files,
        }

    @app.post("/api/catalog/apps")
    async def api_create_catalog_app(request: Request) -> dict[str, Any]:
        content_type = (request.headers.get("content-type") or "").lower()
        app_id = ""
        name = ""
        category = "service_runtime"
        install_source = "local_cache"
        silent_args = ""
        winget_id = ""
        installer_type = ""
        enabled = True
        filename = ""
        sha256_hex = ""
        size_bytes = 0

        if "multipart/form-data" in content_type:
            form = await request.form()
            raw_id = str(form.get("id") or "").strip()
            name = str(form.get("name") or "").strip()
            category = str(form.get("category") or "service_runtime").strip() or "service_runtime"
            install_source = str(form.get("install_source") or "local_cache").strip() or "local_cache"
            silent_args = str(form.get("silent_args") or "").strip()
            winget_id = str(form.get("winget_id") or "").strip()
            installer_type = str(form.get("installer_type") or "").strip().lower()
            enabled = str(form.get("enabled") or "true").strip().lower() not in ("0", "false", "no")
            upload_file = form.get("file")

            if upload_file is not None and hasattr(upload_file, "filename") and getattr(upload_file, "filename", ""):
                try:
                    safe_fname = validate_app_filename(str(upload_file.filename))
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                apps_dir = cfg.data_dir / "cache" / "apps"
                apps_dir.mkdir(parents=True, exist_ok=True)
                dest_path = safe_resolve_under(apps_dir, safe_fname)
                tmp_path = apps_dir / f".{safe_fname}.tmp"
                hasher = hashlib.sha256()
                written = 0
                try:
                    with tmp_path.open("wb") as fh:
                        while True:
                            chunk = await upload_file.read(1024 * 1024)
                            if not chunk:
                                break
                            fh.write(chunk)
                            hasher.update(chunk)
                            written += len(chunk)
                    if written == 0:
                        tmp_path.unlink(missing_ok=True)
                        raise HTTPException(status_code=400, detail="Uploaded installer file is empty")
                    os.chmod(tmp_path, 0o644)
                    os.replace(tmp_path, dest_path)
                except HTTPException:
                    raise
                except Exception as exc:
                    tmp_path.unlink(missing_ok=True)
                    raise HTTPException(status_code=500, detail=f"Failed to save installer: {exc}") from exc
                filename = safe_fname
                sha256_hex = hasher.hexdigest()
                size_bytes = written
                install_source = "local_cache"
                if not installer_type:
                    ext = Path(safe_fname).suffix.lower().lstrip(".")
                    installer_type = ext if ext in ("msi", "exe", "zip") else "exe"
                if not name:
                    name = Path(safe_fname).stem
            app_id = raw_id or slugify(name or filename, fallback="custom-app")
        else:
            try:
                body = await request.json()
            except Exception as exc:
                raise HTTPException(status_code=400, detail="Invalid JSON or multipart payload") from exc
            if not isinstance(body, dict):
                raise HTTPException(status_code=400, detail="Payload must be a JSON object")
            name = str(body.get("name") or "").strip()
            app_id = str(body.get("id") or "").strip() or slugify(name, fallback="custom-app")
            category = str(body.get("category") or "service_runtime").strip() or "service_runtime"
            install_source = str(body.get("install_source") or ("winget" if body.get("winget_id") else "local_cache")).strip()
            silent_args = str(body.get("silent_args") or "").strip()
            winget_id = str(body.get("winget_id") or "").strip()
            installer_type = str(body.get("installer_type") or "exe").strip().lower()
            enabled = bool(body.get("enabled", True))
            if body.get("filename"):
                try:
                    filename = validate_app_filename(str(body.get("filename")))
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc

        try:
            app_id = validate_slug(app_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not name:
            raise HTTPException(status_code=400, detail="App name is required")
        if install_source == "winget" and not winget_id and not filename:
            raise HTTPException(status_code=400, detail="winget_id is required when install_source='winget'")
        if not installer_type:
            installer_type = "exe"

        existing_apps = store.list_app_catalog_items(include_disabled=True)
        next_order = max((int(a.get("sort_order", 0)) for a in existing_apps), default=0) + 10
        item = store.upsert_app_catalog_item(
            {
                "id": app_id,
                "name": name,
                "category": category,
                "sort_order": next_order,
                "install_source": install_source,
                "filename": filename,
                "sha256": sha256_hex,
                "size_bytes": size_bytes,
                "silent_args": silent_args,
                "winget_id": winget_id,
                "enabled": enabled,
                "extra": {
                    "installer_type": installer_type,
                    "default_presets": [],
                    "vm_only": False,
                    "supports_custom_config": False,
                    "core": False,
                },
                "is_builtin": False,
            }
        )
        sync_apps_manifest_file(store, cfg.data_dir)
        return {"ok": True, "app": item}

    @app.patch("/api/catalog/apps/{app_id}")
    def api_patch_catalog_app(app_id: str, req: AppUpdateRequest) -> dict[str, Any]:
        updates: dict[str, Any] = {}
        if req.name is not None:
            clean = req.name.strip()
            if not clean:
                raise HTTPException(status_code=400, detail="App name cannot be empty")
            updates["name"] = clean
        if req.category is not None:
            updates["category"] = req.category.strip()
        if req.sort_order is not None:
            updates["sort_order"] = int(req.sort_order)
        if req.silent_args is not None:
            updates["silent_args"] = req.silent_args.strip()
        if req.winget_id is not None:
            updates["winget_id"] = req.winget_id.strip()
        if req.enabled is not None:
            updates["enabled"] = bool(req.enabled)
        if req.install_source is not None:
            updates["install_source"] = req.install_source

        updated = store.update_app_catalog_item(app_id, updates)
        if not updated:
            raise HTTPException(status_code=404, detail=f"App not found: {app_id}")
        sync_apps_manifest_file(store, cfg.data_dir)
        return {"ok": True, "app": updated}

    @app.delete("/api/catalog/apps/{app_id}")
    def api_delete_catalog_app(
        app_id: str,
        delete_file: bool = Query(default=False),
    ) -> dict[str, Any]:
        existing = store.get_app_catalog_item(app_id)
        if not existing:
            raise HTTPException(status_code=404, detail=f"App not found: {app_id}")

        fname = str(existing.get("filename") or "").strip()
        store.delete_app_catalog_item(app_id)

        deleted_filename = ""
        if delete_file and fname:
            remaining = store.list_app_catalog_items(include_disabled=True)
            still_used = any(str(a.get("filename") or "").strip() == fname for a in remaining)
            if not still_used:
                apps_dir = cfg.data_dir / "cache" / "apps"
                try:
                    target = safe_resolve_under(apps_dir, fname)
                    if target.is_file():
                        target.unlink()
                        deleted_filename = fname
                except ValueError:
                    pass

        sync_apps_manifest_file(store, cfg.data_dir)
        return {"ok": True, "id": app_id, "deleted_file": deleted_filename}

    @app.get("/api/catalog/rustdesk-config")
    def api_get_rustdesk_config() -> dict[str, Any]:
        cfg_file = cfg.data_dir / "cache" / "apps" / "rustdesk-config.toml"
        if not cfg_file.is_file():
            return {"exists": False, "filename": "rustdesk-config.toml", "size_bytes": 0, "sha256": "", "preview": ""}
        raw = cfg_file.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        preview = raw[:2048].decode("utf-8", errors="replace")
        return {
            "exists": True,
            "filename": "rustdesk-config.toml",
            "size_bytes": len(raw),
            "sha256": sha,
            "preview": preview,
        }

    @app.post("/api/catalog/rustdesk-config")
    async def api_upload_rustdesk_config(request: Request) -> dict[str, Any]:
        content_type = (request.headers.get("content-type") or "").lower()
        raw_bytes = b""
        if "multipart/form-data" in content_type:
            form = await request.form()
            up = form.get("file")
            if up is None or not hasattr(up, "read"):
                raise HTTPException(status_code=400, detail="Missing 'file' in multipart upload")
            raw_bytes = await up.read(1024 * 1024 + 1)
        else:
            body = await request.json()
            if not isinstance(body, dict) or "content" not in body:
                raise HTTPException(status_code=400, detail="Provide multipart file or JSON {'content': ...}")
            raw_bytes = str(body["content"]).encode("utf-8")

        if not raw_bytes:
            raise HTTPException(status_code=400, detail="rustdesk-config.toml cannot be empty")
        if len(raw_bytes) > 1024 * 1024:
            raise HTTPException(status_code=400, detail="rustdesk-config.toml exceeds 1 MB limit")

        apps_dir = cfg.data_dir / "cache" / "apps"
        apps_dir.mkdir(parents=True, exist_ok=True)
        dest = apps_dir / "rustdesk-config.toml"
        tmp = apps_dir / ".rustdesk-config.toml.tmp"
        tmp.write_bytes(raw_bytes)
        os.chmod(tmp, 0o644)
        os.replace(tmp, dest)
        sha = hashlib.sha256(raw_bytes).hexdigest()
        return {"ok": True, "filename": "rustdesk-config.toml", "size_bytes": len(raw_bytes), "sha256": sha}

    @app.delete("/api/catalog/rustdesk-config")
    def api_delete_rustdesk_config() -> dict[str, Any]:
        cfg_file = cfg.data_dir / "cache" / "apps" / "rustdesk-config.toml"
        existed = cfg_file.is_file()
        cfg_file.unlink(missing_ok=True)
        return {"ok": True, "deleted": existed}

    @app.get("/api/catalog/teamviewer-host")
    def api_get_teamviewer_host() -> dict[str, Any]:
        return _build_teamviewer_host_status(cfg.data_dir)

    @app.post("/api/catalog/teamviewer-host")
    async def api_save_teamviewer_host(request: Request) -> dict[str, Any]:
        content_type = (request.headers.get("content-type") or "").lower()
        existing_cfg = _load_teamviewer_host_config(cfg.data_dir)
        apps_dir = cfg.data_dir / "cache" / "apps"
        apps_dir.mkdir(parents=True, exist_ok=True)

        custom_config_id = ""
        assignment_id = ""
        device_alias_template = ""
        upload_file = None

        if "multipart/form-data" in content_type:
            form = await request.form()
            custom_config_id = str(form.get("custom_config_id") or "").strip()
            assignment_id = str(form.get("assignment_id") or "").strip()
            device_alias_template = str(form.get("device_alias_template") or "").strip()
            upload_file = form.get("file")
        else:
            try:
                body = await request.json()
            except Exception as exc:
                raise HTTPException(status_code=400, detail="Invalid JSON or multipart payload") from exc
            if not isinstance(body, dict):
                raise HTTPException(status_code=400, detail="Payload must be a JSON object")
            custom_config_id = str(body.get("custom_config_id") or "").strip()
            assignment_id = str(body.get("assignment_id") or "").strip()
            device_alias_template = str(body.get("device_alias_template") or "").strip()

        if not custom_config_id:
            custom_config_id = str(existing_cfg.get("custom_config_id") or "").strip()
        if not assignment_id:
            assignment_id = str(existing_cfg.get("assignment_id") or "").strip()
        if not device_alias_template:
            device_alias_template = str(existing_cfg.get("device_alias_template") or "%COMPUTERNAME%").strip() or "%COMPUTERNAME%"

        if not custom_config_id or not assignment_id:
            raise HTTPException(status_code=400, detail="custom_config_id and assignment_id are required")
        if not TV_ID_RE.match(custom_config_id):
            raise HTTPException(status_code=400, detail="Invalid custom_config_id format")
        if not TV_ID_RE.match(assignment_id):
            raise HTTPException(status_code=400, detail="Invalid assignment_id format")
        if not TV_ALIAS_RE.match(device_alias_template):
            raise HTTPException(status_code=400, detail="Invalid device_alias_template format")

        msi_path = apps_dir / TV_MSI_FILENAME
        msi_sha256 = ""
        msi_size_bytes = 0

        if upload_file is not None and hasattr(upload_file, "filename") and getattr(upload_file, "filename", ""):
            orig_name = Path(str(upload_file.filename)).name
            if Path(orig_name).suffix.lower() != ".msi":
                raise HTTPException(status_code=400, detail="TeamViewer Host installer must be an .msi file")
            tmp_msi = apps_dir / f".{TV_MSI_FILENAME}.tmp"
            hasher = hashlib.sha256()
            written = 0
            try:
                with tmp_msi.open("wb") as fh:
                    while True:
                        chunk = await upload_file.read(1024 * 1024)
                        if not chunk:
                            break
                        fh.write(chunk)
                        hasher.update(chunk)
                        written += len(chunk)
                if written == 0:
                    tmp_msi.unlink(missing_ok=True)
                    raise HTTPException(status_code=400, detail="Uploaded TeamViewer_Host.msi is empty")
                os.chmod(tmp_msi, 0o644)
                os.replace(tmp_msi, msi_path)
            except HTTPException:
                raise
            except Exception as exc:
                tmp_msi.unlink(missing_ok=True)
                raise HTTPException(status_code=500, detail=f"Failed to save TeamViewer_Host.msi: {exc}") from exc
            msi_sha256 = hasher.hexdigest()
            msi_size_bytes = written
        elif msi_path.is_file() and msi_path.stat().st_size > 0:
            msi_size_bytes = msi_path.stat().st_size
            stored_sha = str(existing_cfg.get("msi_sha256") or "").strip()
            if stored_sha and int(existing_cfg.get("msi_size_bytes") or 0) == msi_size_bytes:
                msi_sha256 = stored_sha
            else:
                msi_sha256 = _sha256_file(msi_path)

        cfg_payload = {
            "custom_config_id": custom_config_id,
            "assignment_id": assignment_id,
            "device_alias_template": device_alias_template,
            "msi_filename": TV_MSI_FILENAME,
            "msi_sha256": msi_sha256,
            "msi_size_bytes": msi_size_bytes,
        }
        cfg_file = apps_dir / TV_CONFIG_FILENAME
        tmp_cfg = apps_dir / f".{TV_CONFIG_FILENAME}.tmp"
        tmp_cfg.write_text(json.dumps(cfg_payload, indent=2, ensure_ascii=False), encoding="utf-8")
        os.chmod(tmp_cfg, 0o600)
        os.replace(tmp_cfg, cfg_file)
        os.chmod(cfg_file, 0o600)

        existing_apps = store.list_app_catalog_items(include_disabled=True)
        existing_tv = store.get_app_catalog_item("teamviewer-host")
        sort_order = int(existing_tv["sort_order"]) if existing_tv else max((int(a.get("sort_order", 0)) for a in existing_apps), default=0) + 10
        store.upsert_app_catalog_item(
            {
                "id": "teamviewer-host",
                "name": "TeamViewer Host (Platený / Spravovaný)",
                "category": "remote",
                "sort_order": sort_order,
                "install_source": "local_cache",
                "filename": TV_MSI_FILENAME,
                "sha256": msi_sha256,
                "size_bytes": msi_size_bytes,
                "silent_args": "/qn /norestart",
                "winget_id": "",
                "enabled": True,
                "extra": {
                    "installer_type": "msi",
                    "default_presets": [],
                    "vm_only": False,
                    "supports_custom_config": True,
                    "core": False,
                },
                "is_builtin": False,
            }
        )
        sync_apps_manifest_file(store, cfg.data_dir)
        return {"ok": True, **_build_teamviewer_host_status(cfg.data_dir)}

    @app.delete("/api/catalog/teamviewer-host")
    def api_delete_teamviewer_host(delete_msi: bool = Query(default=False)) -> dict[str, Any]:
        apps_dir = cfg.data_dir / "cache" / "apps"
        cfg_file = apps_dir / TV_CONFIG_FILENAME
        msi_path = apps_dir / TV_MSI_FILENAME
        existed_cfg = cfg_file.is_file()
        cfg_file.unlink(missing_ok=True)

        deleted_msi = False
        if delete_msi and msi_path.is_file():
            msi_path.unlink(missing_ok=True)
            deleted_msi = True

        store.delete_app_catalog_item("teamviewer-host")
        sync_apps_manifest_file(store, cfg.data_dir)
        return {"ok": True, "deleted_config": existed_cfg, "deleted_msi": deleted_msi}

    @app.post("/api/catalog/presets")
    def api_create_catalog_preset(req: PresetCreateRequest) -> dict[str, Any]:
        clean_name = req.name.strip()
        if not clean_name:
            raise HTTPException(status_code=400, detail="Preset name cannot be empty")
        pid = (req.id or "").strip() or slugify(clean_name, fallback="custom-preset")
        try:
            pid = validate_slug(pid)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        valid_ids = {a["id"] for a in store.list_app_catalog_items(include_disabled=True)}
        unknown = [aid for aid in req.apps if aid not in valid_ids]
        if unknown:
            raise HTTPException(status_code=400, detail=f"Unknown app IDs: {', '.join(unknown)}")
        preset = store.upsert_app_preset(
            {
                "id": pid,
                "name": clean_name,
                "description": req.description.strip(),
                "sort_order": int(req.sort_order),
                "apps": list(dict.fromkeys(req.apps)),
                "is_builtin": False,
            }
        )
        return {"ok": True, "preset": preset}

    @app.patch("/api/catalog/presets/{preset_id}")
    def api_patch_catalog_preset(preset_id: str, req: PresetUpdateRequest) -> dict[str, Any]:
        updates: dict[str, Any] = {}
        if req.name is not None:
            clean = req.name.strip()
            if not clean:
                raise HTTPException(status_code=400, detail="Preset name cannot be empty")
            updates["name"] = clean
        if req.description is not None:
            updates["description"] = req.description.strip()
        if req.sort_order is not None:
            updates["sort_order"] = int(req.sort_order)
        if req.apps is not None:
            valid_ids = {a["id"] for a in store.list_app_catalog_items(include_disabled=True)}
            unknown = [aid for aid in req.apps if aid not in valid_ids]
            if unknown:
                raise HTTPException(status_code=400, detail=f"Unknown app IDs: {', '.join(unknown)}")
            updates["apps"] = list(dict.fromkeys(req.apps))

        updated = store.update_app_preset(preset_id, updates)
        if not updated:
            raise HTTPException(status_code=404, detail=f"Preset not found: {preset_id}")
        return {"ok": True, "preset": updated}

    @app.delete("/api/catalog/presets/{preset_id}")
    def api_delete_catalog_preset(preset_id: str) -> dict[str, Any]:
        deleted = store.delete_app_preset(preset_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Preset not found: {preset_id}")
        return {"ok": True, "id": preset_id}

    # ------------------------------------------------------------------
    # Phase 4B: Chunked ISO Upload, Dropzone, ISO Inspector & Async Import
    # ------------------------------------------------------------------

    @app.post("/api/iso/upload/init")
    def api_iso_upload_init(req: IsoUploadInitRequest) -> dict[str, Any]:
        try:
            meta = init_upload(cfg.data_dir, req.filename, req.total_size, req.total_chunks)
        except InsufficientStorageError as exc:
            raise HTTPException(status_code=507, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, **meta}

    @app.post("/api/iso/upload/{upload_id}/chunk")
    async def api_iso_upload_chunk(
        upload_id: str,
        request: Request,
        index: int = Query(..., ge=0),
    ) -> dict[str, Any]:
        try:
            return await save_chunk_stream(cfg.data_dir, upload_id, index, request.stream())
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/iso/upload/{upload_id}/complete")
    def api_iso_upload_complete(upload_id: str) -> dict[str, Any]:
        try:
            return complete_upload(cfg.data_dir, upload_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/iso/dropzone")
    def api_iso_dropzone() -> dict[str, Any]:
        return list_dropzone(cfg.data_dir)

    @app.delete("/api/iso/dropzone/{filename}")
    def api_iso_dropzone_delete(filename: str) -> dict[str, Any]:
        try:
            deleted = delete_dropzone_file(cfg.data_dir, filename)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not deleted:
            raise HTTPException(status_code=404, detail=f"ISO not found in dropzone: {filename}")
        return {"ok": True, "filename": filename}

    @app.post("/api/iso/inspect")
    def api_iso_inspect(req: IsoInspectRequest) -> dict[str, Any]:
        try:
            return inspect_iso(cfg.data_dir, req.filename)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.post("/api/iso/import")
    def api_iso_import(req: IsoImportRequest) -> dict[str, Any]:
        try:
            safe_name = validate_iso_filename(req.filename)
            dropzone_dir = cfg.data_dir / "dropzone"
            iso_path = safe_resolve_under(dropzone_dir, safe_name)
            if not iso_path.is_file():
                raise HTTPException(status_code=404, detail=f"ISO not found in dropzone: {safe_name}")
            if req.group_slug:
                validate_slug(req.group_slug)
            if req.slug:
                validate_slug(req.slug)
            for ed in req.editions:
                if ed.id:
                    validate_slug(ed.id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        task_id = uuid.uuid4().hex[:16]
        task = store.create_iso_task(task_id, safe_name, f"Úloha importu {safe_name} zaradená...")
        payload = req.model_dump()
        payload["filename"] = safe_name
        t = threading.Thread(
            target=run_iso_import_task,
            args=(store, cfg.data_dir, task_id, payload),
            daemon=True,
        )
        t.start()
        return {"ok": True, "task_id": task_id, "task": task}

    @app.get("/api/iso/tasks")
    def api_iso_tasks(limit: int = Query(default=20)) -> dict[str, Any]:
        tasks = store.list_iso_tasks(limit=limit)
        return {"count": len(tasks), "tasks": tasks}

    @app.get("/api/iso/tasks/{task_id}")
    def api_iso_task_detail(task_id: str) -> dict[str, Any]:
        try:
            clean_id = validate_hex_id(task_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        task = store.get_iso_task(clean_id)
        if not task:
            raise HTTPException(status_code=404, detail=f"ISO task not found: {task_id}")
        return task

    # ------------------------------------------------------------------
    # Phase 4D: MAREL Servisný disk (/srv/deploy/toolbox/ -> :8086/toolbox/)
    # ------------------------------------------------------------------

    @app.get("/api/toolbox")
    def api_list_toolbox(request: Request) -> dict[str, Any]:
        _, _, files_url = resolve_urls(cfg, request)
        toolbox_dir = cfg.data_dir / "toolbox"
        toolbox_dir.mkdir(parents=True, exist_ok=True)
        toolbox_url = f"{files_url}/toolbox/"
        files: list[dict[str, Any]] = []
        for entry_path in sorted(toolbox_dir.iterdir(), key=lambda p: p.name.lower()):
            if entry_path.name.startswith(".") or not entry_path.is_file():
                continue
            st = entry_path.stat()
            files.append(
                {
                    "name": entry_path.name,
                    "size_bytes": st.st_size,
                    "modified_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(timespec="seconds"),
                    "url": f"{toolbox_url}{quote(entry_path.name)}",
                }
            )
        return {
            "toolbox_url": toolbox_url,
            "url": toolbox_url,
            "count": len(files),
            "files": files,
        }

    @app.post("/api/toolbox/upload")
    async def api_upload_toolbox(request: Request) -> dict[str, Any]:
        _, _, files_url = resolve_urls(cfg, request)
        content_type = (request.headers.get("content-type") or "").lower()
        if "multipart/form-data" not in content_type:
            raise HTTPException(status_code=400, detail="Expected multipart/form-data upload")
        form = await request.form()
        upload_file = form.get("file")
        if upload_file is None or not hasattr(upload_file, "filename") or not getattr(upload_file, "filename", ""):
            raise HTTPException(status_code=400, detail="Missing 'file' in multipart upload")

        try:
            safe_name = validate_toolbox_filename(str(upload_file.filename))
            toolbox_dir = cfg.data_dir / "toolbox"
            toolbox_dir.mkdir(parents=True, exist_ok=True)
            dest_path = safe_resolve_under(toolbox_dir, safe_name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        tmp_path = toolbox_dir / f".{safe_name}.{uuid.uuid4().hex[:8]}.tmp"
        hasher = hashlib.sha256()
        written = 0
        try:
            with tmp_path.open("wb") as fh:
                while True:
                    chunk = await upload_file.read(1024 * 1024)
                    if not chunk:
                        break
                    fh.write(chunk)
                    hasher.update(chunk)
                    written += len(chunk)
            if written == 0:
                tmp_path.unlink(missing_ok=True)
                raise HTTPException(status_code=400, detail="Uploaded file is empty")
            os.chmod(tmp_path, 0o644)
            os.replace(tmp_path, dest_path)
        except HTTPException:
            raise
        except Exception as exc:
            tmp_path.unlink(missing_ok=True)
            raise HTTPException(status_code=500, detail=f"Failed to save toolbox file: {exc}") from exc

        st = dest_path.stat()
        toolbox_url = f"{files_url}/toolbox/"
        return {
            "ok": True,
            "name": safe_name,
            "size_bytes": written,
            "sha256": hasher.hexdigest(),
            "modified_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(timespec="seconds"),
            "url": f"{toolbox_url}{quote(safe_name)}",
            "toolbox_url": toolbox_url,
        }

    @app.delete("/api/toolbox/{filename:path}")
    def api_delete_toolbox_file(filename: str) -> dict[str, Any]:
        try:
            safe_name = validate_toolbox_filename(filename)
            toolbox_dir = cfg.data_dir / "toolbox"
            target = safe_resolve_under(toolbox_dir, safe_name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if not target.is_file():
            raise HTTPException(status_code=404, detail=f"Toolbox file not found: {safe_name}")
        target.unlink()
        return {"ok": True, "name": safe_name, "deleted": True}

    # ------------------------------------------------------------------
    # Phase 4D: MAREL Live / Ninite režim (4-miestny PIN & .cmd)
    # ------------------------------------------------------------------

    def _format_live_bundle(bundle: dict[str, Any], api_base: str) -> dict[str, Any]:
        pin = str(bundle["pin"])
        out = dict(bundle)
        out["run_command"] = f'powershell -c "irm {api_base}/r/{pin}|iex"'
        out["cmd_download_url"] = f"/r/{pin}/install.cmd"
        return out

    def _require_active_live_bundle(pin: str) -> tuple[dict[str, Any] | None, int, str]:
        clean_pin = str(pin or "").strip()
        if not LIVE_PIN_RE.match(clean_pin):
            return None, 404, f"Neplatný PIN kód: {clean_pin}"
        bundle = store.get_live_bundle_by_pin(clean_pin)
        if bundle is None:
            return None, 404, f"PIN kód {clean_pin} neexistuje."
        if bundle.get("is_expired"):
            return None, 410, f"Platnosť PIN kódu {clean_pin} vypršala ({bundle.get('expires_at')}). Vygeneruj nový balík."
        return bundle, 200, ""

    @app.post("/api/live-bundles")
    def api_create_live_bundle(req: LiveBundleCreateRequest, request: Request) -> dict[str, Any]:
        _, api_base, _ = resolve_urls(cfg, request)
        clean_ids = list(dict.fromkeys(str(aid).strip() for aid in req.app_ids if str(aid).strip()))
        if not clean_ids:
            raise HTTPException(status_code=400, detail="Vyber aspoň jednu aplikáciu (app_ids nesmie byť prázdne).")

        valid_app_ids = {str(a["id"]) for a in store.list_app_catalog_items(include_disabled=True)}
        unknown = [aid for aid in clean_ids if aid not in valid_app_ids]
        if unknown:
            raise HTTPException(status_code=400, detail=f"Unknown app IDs: {', '.join(unknown)}")

        bundle = store.create_live_bundle(
            app_ids=clean_ids,
            create_toolbox_shortcut=bool(req.create_toolbox_shortcut),
            label=req.label,
        )
        return {"ok": True, **_format_live_bundle(bundle, api_base)}

    @app.get("/api/live-bundles")
    def api_list_live_bundles(request: Request, limit: int = Query(default=30)) -> dict[str, Any]:
        _, api_base, _ = resolve_urls(cfg, request)
        bundles = [_format_live_bundle(b, api_base) for b in store.list_live_bundles(limit=limit)]
        return {"count": len(bundles), "bundles": bundles}

    @app.get("/r/{pin}", response_class=PlainTextResponse)
    def api_live_pin_entry(pin: str, request: Request) -> PlainTextResponse:
        _, api_base, _ = resolve_urls(cfg, request)
        bundle, code, err_msg = _require_active_live_bundle(pin)
        if bundle is None:
            return PlainTextResponse(
                f"Write-Error '{_ps_quote(err_msg)}'\r\nexit 1\r\n",
                status_code=code,
                media_type="text/plain; charset=utf-8",
            )

        clean_pin = str(bundle["pin"])
        lines = [
            "$ErrorActionPreference = 'Stop'",
            f"$pinUrl = '{_ps_quote(api_base)}/r/{clean_pin}'",
            "$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())",
            "if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {",
            "    Write-Host '[MAREL Live] Vyžadujem práva správcu (UAC)...'",
            "    Start-Process powershell.exe -Verb RunAs -ArgumentList \"-NoProfile -ExecutionPolicy Bypass -Command `\"irm $pinUrl|iex`\"\"",
            "    exit 0",
            "}",
            "try {",
            "    $statusBody = @{ status = 'running'; hostname = $env:COMPUTERNAME; message = 'MAREL Live/Ninite spusteny' } | ConvertTo-Json -Compress",
            f"    Invoke-RestMethod -UseBasicParsing -Method Post -Uri '{_ps_quote(api_base)}/r/{clean_pin}/status' -ContentType 'application/json' -Body $statusBody -TimeoutSec 10 | Out-Null",
            "} catch {",
            "    Write-Warning \"Status report warning: $_\"",
            "}",
            f"irm '{_ps_quote(api_base)}/r/{clean_pin}/bootstrap.ps1' | iex",
            "",
        ]
        return PlainTextResponse("\r\n".join(lines), media_type="text/plain; charset=utf-8")

    @app.get("/r/{pin}/bootstrap.ps1", response_class=PlainTextResponse)
    def api_live_pin_bootstrap(pin: str, request: Request) -> PlainTextResponse:
        _, api_base, files_url = resolve_urls(cfg, request)
        bundle, code, err_msg = _require_active_live_bundle(pin)
        if bundle is None:
            return PlainTextResponse(
                f"Write-Error '{_ps_quote(err_msg)}'\r\nexit 1\r\n",
                status_code=code,
                media_type="text/plain; charset=utf-8",
            )

        clean_pin = str(bundle["pin"])
        selected_apps = list(bundle.get("app_ids") or [])
        ctx = {
            "mac": "live-ninite",
            "hostname": bundle.get("label") or f"LIVE-{clean_pin}",
            "profile": {"id": "live-ninite"},
            "primary_admin": {"username": "", "role": "admin", "password": "", "require_password_change": False},
            "job_accounts": [],
            "selected_apps": selected_apps,
            "allow_online_winget": True,
            "create_toolbox_shortcut": bool(bundle.get("create_toolbox_shortcut", False)),
            "toolbox_url": f"{files_url}/toolbox/",
            "live_ninite": True,
            "live_pin": clean_pin,
            "app_catalog_map": _build_app_catalog_map(),
            "teamviewer_host": _resolve_teamviewer_host_ctx(selected_apps),
            "api_base_url": api_base,
            "files_url": files_url,
        }
        tmpl = jinja_env.get_template("bootstrap.ps1.j2")
        ps1_content = tmpl.render(**ctx)
        return PlainTextResponse(ps1_content, media_type="text/plain; charset=utf-8")

    @app.get("/r/{pin}/install.cmd")
    def api_live_pin_cmd(pin: str, request: Request) -> Response:
        _, api_base, _ = resolve_urls(cfg, request)
        bundle, code, err_msg = _require_active_live_bundle(pin)
        if bundle is None:
            return PlainTextResponse(
                f"@echo off\r\necho [CHYBA] {err_msg}\r\npause\r\nexit /b 1\r\n",
                status_code=code,
                media_type="text/plain; charset=utf-8",
            )

        clean_pin = str(bundle["pin"])
        cmd_lines = [
            "@echo off",
            f"title MAREL Live / Ninite Installer (PIN {clean_pin})",
            f"echo [MAREL Live] Spustam instalator pre PIN {clean_pin} (vyziadam prava spravcu UAC)...",
            (
                'powershell.exe -NoProfile -ExecutionPolicy Bypass -Command '
                f'"Start-Process powershell.exe -Verb RunAs -ArgumentList \'-NoProfile -ExecutionPolicy Bypass -Command \\"irm {api_base}/r/{clean_pin}|iex\\"\'"'
            ),
            "",
        ]
        return Response(
            content="\r\n".join(cmd_lines).encode("utf-8"),
            media_type="application/octet-stream",
            headers={"Content-Disposition": f'attachment; filename="MAREL-Ninite-{clean_pin}.cmd"'},
        )

    @app.post("/r/{pin}/status")
    def api_live_pin_status(pin: str, req: LiveBundleStatusRequest, request: Request) -> dict[str, Any]:
        _, api_base, _ = resolve_urls(cfg, request)
        clean_pin = str(pin or "").strip()
        if not LIVE_PIN_RE.match(clean_pin):
            raise HTTPException(status_code=404, detail=f"Neplatný PIN kód: {clean_pin}")

        client_ip = request.client.host if request.client else ""
        try:
            updated = store.update_live_bundle_status(
                pin=clean_pin,
                status=req.status,
                hostname=req.hostname,
                client_ip=client_ip,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if updated is None:
            raise HTTPException(status_code=404, detail=f"PIN kód {clean_pin} neexistuje.")

        notified = False
        if updated["last_status"] in ("completed", "failed"):
            host_label = updated.get("last_hostname") or client_ip or "neznáme PC"
            title = f"MAREL Live/Ninite: {host_label} ({updated['last_status']})"
            msg = (
                f"PIN: {clean_pin} | Aplikácií: {len(updated.get('app_ids') or [])} | "
                f"IP: {client_ip or 'n/a'}"
            )
            if req.message:
                msg += f" | {req.message}"
            notified = notifier.notify(title=title, message=msg)

        return {"ok": True, "bundle": _format_live_bundle(updated, api_base), "ha_notified": notified}

    return app
