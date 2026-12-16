from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import yaml

from .config import Settings
from .db import StateStore, utc_now_iso

BOOT_TYPE_ALIASES = {
    "debian_live": "debian_live_fetch",
    "debian_live_fetch": "debian_live_fetch",
    "archiso": "archiso_http",
    "archiso_http": "archiso_http",
    "wimboot": "wimboot_pe",
    "wimboot_pe": "wimboot_pe",
    "efi_chain": "memtest_chain",
    "memtest_chain": "memtest_chain",
    "netinst": "netboot_kernel_initrd",
    "netboot_kernel_initrd": "netboot_kernel_initrd",
    "casper_iso_url": "casper_iso_url",
    "casper_fetch": "casper_fetch",
    "direct_kernel": "direct_kernel",
    "winpe_wim": "winpe_wim",
}


def normalize_boot_type(boot_type: str) -> str:
    clean = str(boot_type or "").strip().lower()
    return BOOT_TYPE_ALIASES.get(clean, clean)


def load_apps_catalog(catalog_path: Path) -> dict[str, Any]:
    if not catalog_path.is_file():
        return {"categories": [], "presets": [], "apps": []}
    with catalog_path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    return {
        "categories": list(data.get("categories") or []),
        "presets": list(data.get("presets") or []),
        "apps": list(data.get("apps") or []),
    }


def load_os_catalog_config(os_catalog_path: Path | None = None) -> dict[str, Any]:
    repo_fallback = Path(__file__).resolve().parents[2] / "config" / "os_catalog.yaml"
    if os_catalog_path is not None and os_catalog_path.is_file():
        target = os_catalog_path
    else:
        target = repo_fallback
    if not target.is_file():
        return {"categories": [], "windows": [], "linux": [], "tools": []}
    with target.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    return {
        "categories": list(data.get("categories") or []),
        "windows": list(data.get("windows") or []),
        "linux": list(data.get("linux") or []),
        "tools": list(data.get("tools") or []),
    }


def load_cache_manifest(data_dir: Path) -> dict[str, Any]:
    manifest_path = data_dir / "cache" / "apps" / "manifest.json"
    if not manifest_path.is_file():
        return {"updated_at": None, "apps": {}, "odt": {"status": "unavailable"}}
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"updated_at": None, "apps": {}, "odt": {"status": "unavailable"}}
        return data
    except (OSError, json.JSONDecodeError):
        return {"updated_at": None, "apps": {}, "odt": {"status": "unavailable"}}


def load_os_manifest(data_dir: Path) -> dict[str, Any]:
    for rel in ("os_catalog_manifest.json", "os/catalog.json"):
        manifest_path = data_dir / rel
        if manifest_path.is_file():
            try:
                data = json.loads(manifest_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except (OSError, json.JSONDecodeError):
                continue
    return {"updated_at": None, "items": {}}


def _file_exists_any(data_dir: Path, rel_paths: list[str]) -> str | None:
    for rel in rel_paths:
        clean = rel.lstrip("/")
        if clean and (data_dir / clean).is_file():
            return clean
    return None


def _required_artifact_fields(boot_type: str) -> list[str]:
    norm = normalize_boot_type(boot_type)
    if norm == "casper_iso_url":
        return ["kernel", "initrd", "iso"]
    if norm in ("casper_fetch", "debian_live_fetch", "archiso_http"):
        return ["kernel", "initrd", "squashfs"]
    if norm == "netboot_kernel_initrd":
        return ["kernel", "initrd"]
    if norm == "wimboot_pe":
        return ["wim", "bcd", "sdi"]
    if norm == "direct_kernel":
        return ["kernel"]
    if norm == "memtest_chain":
        return ["efi"]
    return []


def _check_artifacts_on_disk(data_dir: Path, item: dict[str, Any]) -> tuple[bool, int]:
    boot_type = str(item.get("boot_type") or "")
    req_fields = _required_artifact_fields(boot_type)
    if not req_fields:
        return False, 0

    total_bytes = 0
    seen_paths: set[str] = set()
    for field in req_fields:
        rel = str(item.get(field) or "").lstrip("/")
        if not rel:
            return False, 0
        p = data_dir / rel
        if not p.is_file() or p.stat().st_size == 0:
            return False, 0
        if rel not in seen_paths:
            seen_paths.add(rel)
            total_bytes += p.stat().st_size

    for opt_field in ("bios", "bcd_bios"):
        rel = str(item.get(opt_field) or "").lstrip("/")
        if rel:
            p = data_dir / rel
            if p.is_file() and rel not in seen_paths:
                seen_paths.add(rel)
                total_bytes += p.stat().st_size
            elif not p.is_file():
                item[opt_field] = ""

    return True, total_bytes


def build_os_catalog(
    data_dir: Path,
    profiles: dict[str, dict[str, Any]],
    os_catalog_path: Path | None = None,
) -> dict[str, list[dict[str, Any]]]:
    cfg_data = load_os_catalog_config(os_catalog_path)
    manifest = load_os_manifest(data_dir)
    manifest_items: dict[str, dict[str, Any]] = dict(manifest.get("items") or {})

    windows_items: list[dict[str, Any]] = []
    for raw in cfg_data.get("windows", []):
        item_id = str(raw["id"])
        m = manifest_items.get(item_id) or {}
        candidates = list(raw.get("candidate_wims") or [])
        m_wim = str(m.get("wim_path") or "").lstrip("/")
        if m_wim and m_wim not in candidates:
            candidates.insert(0, m_wim)

        found_wim = _file_exists_any(data_dir, candidates)
        wim_path = found_wim or (candidates[0] if candidates else "")
        wim_index = int(m.get("wim_index") or raw.get("wim_index") or 1)
        size_bytes = int(m.get("size_bytes") or 0)
        if found_wim and size_bytes == 0:
            try:
                size_bytes = (data_dir / found_wim).stat().st_size
            except OSError:
                size_bytes = 0

        profile_id = str(raw.get("profile_id") or "win11-ltsc-2024")
        if profile_id not in profiles:
            profile_id = "win11-ltsc-2024"

        windows_items.append(
            {
                "id": item_id,
                "order": int(raw.get("order", 999)),
                "name": str(m.get("name") or raw.get("name") or item_id),
                "family": "windows",
                "profile_id": profile_id,
                "wim_path": wim_path,
                "wim_index": wim_index,
                "locale": str(raw.get("locale") or "sk-SK"),
                "supports_tpm_bypass": bool(raw.get("supports_tpm_bypass", False)),
                "default_tpm_bypass": bool(raw.get("default_tpm_bypass", False)),
                "source": str(m.get("source") or raw.get("source") or ""),
                "build": str(m.get("build") or raw.get("build") or ""),
                "sha256": str(m.get("sha256") or ""),
                "size_bytes": size_bytes,
                "note": str(m.get("note") or raw.get("note") or ""),
                "available": found_wim is not None,
                "candidate_wims": candidates,
                "wim_group": str(raw.get("wim_group") or ""),
            }
        )

    linux_items: list[dict[str, Any]] = []
    for raw in cfg_data.get("linux", []):
        item_id = str(raw["id"])
        m = manifest_items.get(item_id) or {}
        entry: dict[str, Any] = {
            "id": item_id,
            "order": int(raw.get("order", 999)),
            "name": str(m.get("name") or raw.get("name") or item_id),
            "family": "linux",
            "profile_id": "",
            "wim_path": "",
            "wim_index": 0,
            "locale": str(raw.get("locale") or ""),
            "supports_tpm_bypass": False,
            "default_tpm_bypass": False,
            "boot_type": str(m.get("boot_type") or raw.get("boot_type") or ""),
            "kernel": str(m.get("kernel") or raw.get("kernel") or "").lstrip("/"),
            "initrd": str(m.get("initrd") or raw.get("initrd") or "").lstrip("/"),
            "squashfs": str(m.get("squashfs") or raw.get("squashfs") or "").lstrip("/"),
            "iso": str(m.get("iso") or raw.get("iso") or "").lstrip("/"),
            "cmdline": str(m.get("cmdline") or raw.get("cmdline") or ""),
            "source": str(m.get("source") or raw.get("source") or ""),
            "version": str(m.get("version") or ""),
            "sha256": str(m.get("sha256") or ""),
            "note": str(m.get("note") or raw.get("note") or ""),
        }
        on_disk, disk_bytes = _check_artifacts_on_disk(data_dir, entry)
        entry["size_bytes"] = int(m.get("size_bytes") or disk_bytes)
        entry["available"] = on_disk
        linux_items.append(entry)

    tools_items: list[dict[str, Any]] = []
    for raw in cfg_data.get("tools", []):
        item_id = str(raw["id"])
        m = manifest_items.get(item_id) or {}
        entry = {
            "id": item_id,
            "order": int(raw.get("order", 999)),
            "name": str(m.get("name") or raw.get("name") or item_id),
            "family": "tools",
            "profile_id": "",
            "wim_path": "",
            "wim_index": 0,
            "locale": "",
            "supports_tpm_bypass": False,
            "default_tpm_bypass": False,
            "boot_type": str(m.get("boot_type") or raw.get("boot_type") or ""),
            "base_dir": str(m.get("base_dir") or raw.get("base_dir") or "").strip("/"),
            "kernel": str(m.get("kernel") or raw.get("kernel") or "").lstrip("/"),
            "initrd": str(m.get("initrd") or raw.get("initrd") or "").lstrip("/"),
            "squashfs": str(m.get("squashfs") or raw.get("squashfs") or "").lstrip("/"),
            "iso": str(m.get("iso") or raw.get("iso") or "").lstrip("/"),
            "wim": str(m.get("wim") or raw.get("wim") or "").lstrip("/"),
            "bcd": str(m.get("bcd") or raw.get("bcd") or "").lstrip("/"),
            "bcd_bios": str(m.get("bcd_bios") or raw.get("bcd_bios") or "").lstrip("/"),
            "sdi": str(m.get("sdi") or raw.get("sdi") or "").lstrip("/"),
            "efi": str(m.get("efi") or raw.get("efi") or "").lstrip("/"),
            "bios": str(m.get("bios") or raw.get("bios") or "").lstrip("/"),
            "cmdline": str(m.get("cmdline") or raw.get("cmdline") or ""),
            "source": str(m.get("source") or raw.get("source") or ""),
            "version": str(m.get("version") or ""),
            "sha256": str(m.get("sha256") or ""),
            "note": str(m.get("note") or raw.get("note") or ""),
        }
        on_disk, disk_bytes = _check_artifacts_on_disk(data_dir, entry)
        entry["size_bytes"] = int(m.get("size_bytes") or disk_bytes)
        entry["available"] = on_disk
        tools_items.append(entry)

    for lst in (windows_items, linux_items, tools_items):
        lst.sort(key=lambda x: int(x.get("order", 999)))

    return {"windows": windows_items, "linux": linux_items, "tools": tools_items}


def seed_catalog_if_empty(
    store: StateStore,
    cfg: Settings,
    profiles: dict[str, dict[str, Any]],
) -> dict[str, int]:
    """Idempotent one-time migration from YAML/manifests into SQLite tables."""
    seeded = {"os": 0, "apps": 0, "presets": 0}

    if store.count_os_catalog_items() == 0:
        os_cat = build_os_catalog(cfg.data_dir, profiles, os_catalog_path=cfg.os_catalog_path)
        for fam in ("windows", "linux", "tools"):
            for item in os_cat.get(fam, []):
                if fam == "windows":
                    extra = {
                        "profile_id": item.get("profile_id", "win11-ltsc-2024"),
                        "locale": item.get("locale", "sk-SK"),
                        "supports_tpm_bypass": bool(item.get("supports_tpm_bypass", False)),
                        "default_tpm_bypass": bool(item.get("default_tpm_bypass", False)),
                        "source": item.get("source", ""),
                        "build": item.get("build", ""),
                        "candidate_wims": list(item.get("candidate_wims") or []),
                        "wim_group": item.get("wim_group", ""),
                    }
                    bt = "winpe_wim"
                else:
                    extra = {
                        "locale": item.get("locale", ""),
                        "source": item.get("source", ""),
                        "version": item.get("version", ""),
                        "squashfs": item.get("squashfs", ""),
                        "iso": item.get("iso", ""),
                        "wim": item.get("wim", ""),
                        "bcd": item.get("bcd", ""),
                        "bcd_bios": item.get("bcd_bios", ""),
                        "sdi": item.get("sdi", ""),
                        "efi": item.get("efi", ""),
                        "bios": item.get("bios", ""),
                        "base_dir": item.get("base_dir", ""),
                    }
                    bt = str(item.get("boot_type") or "")

                store.upsert_os_catalog_item(
                    {
                        "id": item["id"],
                        "name": item["name"],
                        "category": fam,
                        "sort_order": int(item.get("order", 999)),
                        "available": bool(item.get("available", False)),
                        "enabled": True,
                        "boot_type": bt,
                        "wim_path": item.get("wim_path", ""),
                        "wim_index": int(item.get("wim_index") or 1),
                        "kernel_url": item.get("kernel", ""),
                        "initrd_url": item.get("initrd", ""),
                        "boot_args": item.get("cmdline", ""),
                        "sha256": item.get("sha256", ""),
                        "size_bytes": int(item.get("size_bytes") or 0),
                        "notes": item.get("note", ""),
                        "extra": extra,
                        "is_builtin": True,
                    }
                )
                seeded["os"] += 1

    apps_yaml = load_apps_catalog(cfg.apps_catalog_path)
    manifest = load_cache_manifest(cfg.data_dir)
    manifest_apps = manifest.get("apps") or {}

    if store.count_app_catalog_items() == 0:
        for idx, app in enumerate(apps_yaml.get("apps") or []):
            app_id = str(app["id"])
            m_info = manifest_apps.get(app_id) or {}
            extra = {
                "installer_type": m_info.get("installer_type") or app.get("installer_type", "exe"),
                "default_presets": list(app.get("default_presets") or []),
                "vm_only": bool(app.get("vm_only", False)),
                "supports_custom_config": bool(app.get("supports_custom_config", False)),
                "core": bool(app.get("core", False)),
                "extract_dir": m_info.get("extract_dir") or app.get("extract_dir", ""),
                "post_extract_cmd": m_info.get("post_extract_cmd") or app.get("post_extract_cmd", ""),
                "local_existing_path": app.get("local_existing_path", ""),
            }
            filename = str(m_info.get("filename") or app.get("filename") or "")
            if app.get("install_source") == "winget":
                filename = ""
            silent_args = m_info.get("silent_args") if m_info.get("silent_args") is not None else app.get("silent_args", "")
            store.upsert_app_catalog_item(
                {
                    "id": app_id,
                    "name": str(app.get("name") or app_id),
                    "category": str(app.get("category") or "service_runtime"),
                    "sort_order": (idx + 1) * 10,
                    "install_source": str(app.get("install_source") or "local_cache"),
                    "filename": filename,
                    "sha256": str(m_info.get("sha256") or ""),
                    "size_bytes": int(m_info.get("size_bytes") or 0),
                    "silent_args": str(silent_args or ""),
                    "winget_id": str(app.get("winget_id") or ""),
                    "enabled": True,
                    "extra": extra,
                    "is_builtin": True,
                }
            )
            seeded["apps"] += 1
        store.mark_migration_applied("phase4c_winget_14")
    else:
        added_phase4c = store.seed_phase4c_winget_apps()
        if added_phase4c > 0:
            seeded["apps"] += added_phase4c
            sync_apps_manifest_file(store, cfg.data_dir)

    if store.count_app_presets() == 0:
        for idx, preset in enumerate(apps_yaml.get("presets") or []):
            store.upsert_app_preset(
                {
                    "id": str(preset["id"]),
                    "name": str(preset.get("name") or preset["id"]),
                    "description": str(preset.get("description") or ""),
                    "sort_order": (idx + 1) * 10,
                    "apps": [str(a) for a in (preset.get("apps") or [])],
                    "is_builtin": True,
                }
            )
            seeded["presets"] += 1

    return seeded


def _db_os_row_to_catalog_entry(
    row: dict[str, Any],
    data_dir: Path,
    profiles: dict[str, dict[str, Any]],
    manifest_items: dict[str, dict[str, Any]],
    raw_cfg_map: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    fam = str(row.get("category") or "windows")
    item_id = str(row["id"])
    extra = dict(row.get("extra") or {})
    user_modified = bool(extra.get("user_modified", False))
    m = manifest_items.get(item_id) or {}
    raw = raw_cfg_map.get(item_id) or {}

    if fam == "windows":
        candidates = list(extra.get("candidate_wims") or raw.get("candidate_wims") or [])
        cur_wim = str(row.get("wim_path") or "").lstrip("/")
        if cur_wim and cur_wim not in candidates:
            candidates.insert(0, cur_wim)

        if row.get("is_builtin") and not user_modified:
            m_wim = str(m.get("wim_path") or "").lstrip("/")
            if m_wim and m_wim not in candidates:
                candidates.insert(0, m_wim)
            found_wim = _file_exists_any(data_dir, candidates)
            wim_path = found_wim or cur_wim or (candidates[0] if candidates else "")
            wim_index = int(m.get("wim_index") or row.get("wim_index") or 1)
            size_bytes = int(m.get("size_bytes") or row.get("size_bytes") or 0)
            sha256 = str(m.get("sha256") or row.get("sha256") or "")
        else:
            found_wim = _file_exists_any(data_dir, [cur_wim]) if cur_wim else None
            if not found_wim and not user_modified and candidates:
                found_wim = _file_exists_any(data_dir, candidates)
            wim_path = found_wim or cur_wim
            wim_index = int(row.get("wim_index") or 1)
            size_bytes = int(row.get("size_bytes") or 0)
            sha256 = str(row.get("sha256") or "")

        if found_wim and size_bytes == 0:
            try:
                size_bytes = (data_dir / found_wim).stat().st_size
            except OSError:
                size_bytes = 0

        profile_id = str(extra.get("profile_id") or raw.get("profile_id") or "win11-ltsc-2024")
        if profile_id not in profiles:
            profile_id = "win11-ltsc-2024"

        return {
            "id": item_id,
            "order": int(row.get("sort_order", 999)),
            "sort_order": int(row.get("sort_order", 999)),
            "name": str(row.get("name") or item_id),
            "family": "windows",
            "category": "windows",
            "profile_id": profile_id,
            "wim_path": wim_path,
            "wim_index": wim_index,
            "locale": str(extra.get("locale") or raw.get("locale") or "sk-SK"),
            "supports_tpm_bypass": bool(extra.get("supports_tpm_bypass", raw.get("supports_tpm_bypass", False))),
            "default_tpm_bypass": bool(extra.get("default_tpm_bypass", raw.get("default_tpm_bypass", False))),
            "boot_type": str(row.get("boot_type") or "winpe_wim"),
            "source": str(extra.get("source") or m.get("source") or raw.get("source") or ""),
            "build": str(extra.get("build") or m.get("build") or raw.get("build") or ""),
            "sha256": sha256,
            "size_bytes": size_bytes,
            "note": str(row.get("notes") or ""),
            "notes": str(row.get("notes") or ""),
            "available": found_wim is not None,
            "enabled": bool(row.get("enabled", True)),
            "is_builtin": bool(row.get("is_builtin", False)),
            "wim_group": str(extra.get("wim_group") or raw.get("wim_group") or ""),
        }

    entry: dict[str, Any] = {
        "id": item_id,
        "order": int(row.get("sort_order", 999)),
        "sort_order": int(row.get("sort_order", 999)),
        "name": str(row.get("name") or item_id),
        "family": fam,
        "category": fam,
        "profile_id": "",
        "wim_path": "",
        "wim_index": 0,
        "locale": str(extra.get("locale") or ""),
        "supports_tpm_bypass": False,
        "default_tpm_bypass": False,
        "boot_type": str(row.get("boot_type") or raw.get("boot_type") or ""),
        "base_dir": str(extra.get("base_dir") or raw.get("base_dir") or "").strip("/"),
        "kernel": str(row.get("kernel_url") or raw.get("kernel") or "").lstrip("/"),
        "initrd": str(row.get("initrd_url") or raw.get("initrd") or "").lstrip("/"),
        "squashfs": str(extra.get("squashfs") or raw.get("squashfs") or "").lstrip("/"),
        "iso": str(extra.get("iso") or raw.get("iso") or "").lstrip("/"),
        "wim": str(extra.get("wim") or raw.get("wim") or "").lstrip("/"),
        "bcd": str(extra.get("bcd") or raw.get("bcd") or "").lstrip("/"),
        "bcd_bios": str(extra.get("bcd_bios") or raw.get("bcd_bios") or "").lstrip("/"),
        "sdi": str(extra.get("sdi") or raw.get("sdi") or "").lstrip("/"),
        "efi": str(extra.get("efi") or raw.get("efi") or "").lstrip("/"),
        "bios": str(extra.get("bios") or raw.get("bios") or "").lstrip("/"),
        "cmdline": str(row.get("boot_args") or ""),
        "boot_args": str(row.get("boot_args") or ""),
        "source": str(extra.get("source") or m.get("source") or raw.get("source") or ""),
        "version": str(extra.get("version") or m.get("version") or ""),
        "sha256": str(row.get("sha256") or m.get("sha256") or ""),
        "note": str(row.get("notes") or ""),
        "notes": str(row.get("notes") or ""),
        "enabled": bool(row.get("enabled", True)),
        "is_builtin": bool(row.get("is_builtin", False)),
    }
    on_disk, disk_bytes = _check_artifacts_on_disk(data_dir, entry)
    entry["size_bytes"] = int(row.get("size_bytes") or m.get("size_bytes") or disk_bytes)
    entry["available"] = on_disk
    return entry


def build_os_catalog_from_store(
    store: StateStore,
    cfg: Settings,
    profiles: dict[str, dict[str, Any]],
    include_disabled: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    manifest = load_os_manifest(cfg.data_dir)
    manifest_items: dict[str, dict[str, Any]] = dict(manifest.get("items") or {})
    raw_cfg = load_os_catalog_config(cfg.os_catalog_path)
    raw_cfg_map: dict[str, dict[str, Any]] = {}
    for fam in ("windows", "linux", "tools"):
        for r in raw_cfg.get(fam, []):
            raw_cfg_map[str(r["id"])] = r

    grouped: dict[str, list[dict[str, Any]]] = {"windows": [], "linux": [], "tools": []}
    for row in store.list_os_catalog_items(include_disabled=include_disabled):
        entry = _db_os_row_to_catalog_entry(row, cfg.data_dir, profiles, manifest_items, raw_cfg_map)
        fam = entry["family"]
        if fam in grouped:
            grouped[fam].append(entry)

    for lst in grouped.values():
        lst.sort(key=lambda x: (int(x.get("sort_order", 999)), str(x.get("id", ""))))
    return grouped


def resolve_os_item_from_store(
    store: StateStore,
    cfg: Settings,
    profiles: dict[str, dict[str, Any]],
    os_id: str,
    include_disabled: bool = True,
) -> dict[str, Any] | None:
    os_cat = build_os_catalog_from_store(store, cfg, profiles, include_disabled=include_disabled)
    for fam in ("windows", "linux", "tools"):
        for item in os_cat[fam]:
            if item["id"] == os_id:
                return item
    return None


def resolve_os_item(
    data_dir: Path,
    profiles: dict[str, dict[str, Any]],
    os_id: str,
    os_catalog_path: Path | None = None,
) -> dict[str, Any] | None:
    os_cat = build_os_catalog(data_dir, profiles, os_catalog_path=os_catalog_path)
    for fam in ("windows", "linux", "tools"):
        for item in os_cat[fam]:
            if item["id"] == os_id:
                return item
    return None


def build_full_catalog_from_store(
    store: StateStore,
    cfg: Settings,
    profiles: dict[str, dict[str, Any]],
    include_disabled: bool = False,
) -> dict[str, Any]:
    apps_yaml = load_apps_catalog(cfg.apps_catalog_path)
    manifest = load_cache_manifest(cfg.data_dir)
    manifest_apps = manifest.get("apps") or {}
    os_catalog = build_os_catalog_from_store(store, cfg, profiles, include_disabled=include_disabled)

    db_apps = store.list_app_catalog_items(include_disabled=include_disabled)
    presets = store.list_app_presets()

    preset_map_for_app: dict[str, list[str]] = {}
    for p in presets:
        for aid in p.get("apps") or []:
            preset_map_for_app.setdefault(str(aid), []).append(str(p["id"]))

    enriched_apps: list[dict[str, Any]] = []
    for app in db_apps:
        app_id = str(app["id"])
        extra = dict(app.get("extra") or {})
        m_info = manifest_apps.get(app_id) or {}
        install_source = str(app.get("install_source") or "local_cache")
        filename = str(app.get("filename") or m_info.get("filename") or "")
        disk_file = (cfg.data_dir / "cache" / "apps" / filename) if filename else None
        on_disk = bool(disk_file and disk_file.is_file() and disk_file.stat().st_size > 0)
        cached = on_disk or bool(m_info.get("cached", False))

        if install_source == "odt":
            odt_ready = (manifest.get("odt") or {}).get("status") in ("ready", "ready_sfx")
            cache_status = "odt_ready" if odt_ready else str(m_info.get("status") or "odt_config_only")
            cached = bool(odt_ready)
        elif cached:
            cache_status = "cached"
        else:
            cache_status = str(m_info.get("status") or ("winget_only" if app.get("winget_id") else "unavailable"))

        size_bytes = int(app.get("size_bytes") or m_info.get("size_bytes") or 0)
        if on_disk and disk_file is not None and size_bytes == 0:
            try:
                size_bytes = disk_file.stat().st_size
            except OSError:
                size_bytes = 0

        enriched_apps.append(
            {
                "id": app_id,
                "name": str(app.get("name") or app_id),
                "category": str(app.get("category") or "service_runtime"),
                "sort_order": int(app.get("sort_order", 100)),
                "default_presets": preset_map_for_app.get(app_id, list(extra.get("default_presets") or [])),
                "install_source": install_source,
                "installer_type": str(extra.get("installer_type") or m_info.get("installer_type") or "exe"),
                "silent_args": str(app.get("silent_args") or ""),
                "winget_id": str(app.get("winget_id") or ""),
                "vm_only": bool(extra.get("vm_only", False)),
                "supports_custom_config": bool(extra.get("supports_custom_config", False)),
                "core": bool(extra.get("core", False)),
                "cached": cached,
                "cache_status": cache_status,
                "filename": filename,
                "sha256": str(app.get("sha256") or m_info.get("sha256") or ""),
                "size_bytes": size_bytes,
                "extract_dir": str(extra.get("extract_dir") or m_info.get("extract_dir") or ""),
                "post_extract_cmd": str(extra.get("post_extract_cmd") or m_info.get("post_extract_cmd") or ""),
                "enabled": bool(app.get("enabled", True)),
                "is_builtin": bool(app.get("is_builtin", False)),
            }
        )

    return {
        "os": os_catalog,
        "categories": apps_yaml["categories"],
        "presets": presets,
        "apps": enriched_apps,
        "cache": {
            "updated_at": manifest.get("updated_at"),
            "cached_count": sum(1 for a in enriched_apps if a["cached"]),
            "total_apps": len(enriched_apps),
            "odt": manifest.get("odt") or {"status": "unavailable"},
        },
        "profiles": list(profiles.values()),
    }


def build_full_catalog(cfg: Settings, profiles: dict[str, dict[str, Any]]) -> dict[str, Any]:
    apps_yaml = load_apps_catalog(cfg.apps_catalog_path)
    manifest = load_cache_manifest(cfg.data_dir)
    manifest_apps = manifest.get("apps") or {}
    os_catalog = build_os_catalog(cfg.data_dir, profiles, os_catalog_path=cfg.os_catalog_path)

    enriched_apps: list[dict[str, Any]] = []
    for app in apps_yaml["apps"]:
        app_id = str(app["id"])
        m_info = manifest_apps.get(app_id) or {}
        install_source = str(app.get("install_source") or "local_cache")
        cached = bool(m_info.get("cached", False))
        if install_source == "odt":
            odt_ready = (manifest.get("odt") or {}).get("status") in ("ready", "ready_sfx")
            cache_status = "odt_ready" if odt_ready else str(m_info.get("status") or "odt_config_only")
        elif cached:
            cache_status = "cached"
        else:
            cache_status = str(m_info.get("status") or ("winget_only" if app.get("winget_id") else "unavailable"))

        enriched_apps.append(
            {
                "id": app_id,
                "name": app.get("name", app_id),
                "category": app.get("category", "service_runtime"),
                "default_presets": list(app.get("default_presets") or []),
                "install_source": install_source,
                "installer_type": m_info.get("installer_type") or app.get("installer_type", "exe"),
                "silent_args": m_info.get("silent_args") if m_info.get("silent_args") is not None else app.get("silent_args", ""),
                "winget_id": app.get("winget_id", ""),
                "vm_only": bool(app.get("vm_only", False)),
                "supports_custom_config": bool(app.get("supports_custom_config", False)),
                "core": bool(app.get("core", False)),
                "cached": cached,
                "cache_status": cache_status,
                "filename": m_info.get("filename") or "",
                "sha256": m_info.get("sha256") or "",
                "size_bytes": int(m_info.get("size_bytes") or 0),
                "extract_dir": m_info.get("extract_dir") or app.get("extract_dir", ""),
                "post_extract_cmd": m_info.get("post_extract_cmd") or app.get("post_extract_cmd", ""),
            }
        )

    return {
        "os": os_catalog,
        "categories": apps_yaml["categories"],
        "presets": apps_yaml["presets"],
        "apps": enriched_apps,
        "cache": {
            "updated_at": manifest.get("updated_at"),
            "cached_count": sum(1 for a in enriched_apps if a["cached"]),
            "total_apps": len(enriched_apps),
            "odt": manifest.get("odt") or {"status": "unavailable"},
        },
        "profiles": list(profiles.values()),
    }


def sync_apps_manifest_file(store: StateStore, data_dir: Path) -> None:
    """Keep /srv/deploy/cache/apps/manifest.json synchronized with SQLite app_catalog_items."""
    apps_dir = data_dir / "cache" / "apps"
    apps_dir.mkdir(parents=True, exist_ok=True)
    existing = load_cache_manifest(data_dir)
    existing_apps = dict(existing.get("apps") or {})
    new_apps: dict[str, Any] = {}

    for app in store.list_app_catalog_items(include_disabled=True):
        app_id = str(app["id"])
        extra = dict(app.get("extra") or {})
        prev = existing_apps.get(app_id) or {}
        filename = str(app.get("filename") or "")
        install_source = str(app.get("install_source") or "local_cache")
        fpath = (apps_dir / filename) if filename else None
        on_disk = bool(fpath and fpath.is_file() and fpath.stat().st_size > 0)
        cached = on_disk or (bool(prev.get("cached", False)) and install_source == "local_cache" and bool(filename))

        if install_source == "odt":
            odt_ready = (existing.get("odt") or {}).get("status") in ("ready", "ready_sfx")
            status = "odt_ready" if odt_ready else "odt_config_only"
        elif cached:
            status = "cached"
        elif app.get("winget_id"):
            status = "winget_only"
        else:
            status = "unavailable"

        size_bytes = int(app.get("size_bytes") or prev.get("size_bytes") or 0)
        if on_disk and fpath is not None and size_bytes == 0:
            try:
                size_bytes = fpath.stat().st_size
            except OSError:
                pass

        new_apps[app_id] = {
            "filename": filename,
            "sha256": str(app.get("sha256") or prev.get("sha256") or ""),
            "size_bytes": size_bytes,
            "installer_type": str(extra.get("installer_type") or prev.get("installer_type") or "exe"),
            "silent_args": str(app.get("silent_args") or ""),
            "winget_id": str(app.get("winget_id") or ""),
            "extract_dir": str(extra.get("extract_dir") or prev.get("extract_dir") or ""),
            "post_extract_cmd": str(extra.get("post_extract_cmd") or prev.get("post_extract_cmd") or ""),
            "cached": cached,
            "status": status,
        }

    payload = {
        "updated_at": utc_now_iso(),
        "apps": new_apps,
        "odt": existing.get("odt") or {"status": "unavailable"},
    }
    manifest_path = apps_dir / "manifest.json"
    tmp_path = apps_dir / "manifest.json.tmp"
    tmp_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    os.chmod(tmp_path, 0o644)
    os.replace(tmp_path, manifest_path)


def collect_os_item_artifact_paths(row: dict[str, Any]) -> list[str]:
    """Return all relative file paths under data_dir referenced by an OS catalog row."""
    extra = dict(row.get("extra") or {})
    candidates = [
        row.get("wim_path"),
        row.get("kernel_url"),
        row.get("initrd_url"),
        extra.get("squashfs"),
        extra.get("iso"),
        extra.get("wim"),
        extra.get("bcd"),
        extra.get("bcd_bios"),
        extra.get("sdi"),
        extra.get("efi"),
        extra.get("bios"),
    ]
    out: list[str] = []
    seen: set[str] = set()
    for c in candidates:
        rel = str(c or "").strip().lstrip("/")
        if rel and rel not in seen:
            seen.add(rel)
            out.append(rel)
    return out
