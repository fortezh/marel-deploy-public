from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

WINPE_META_FILENAME = "winpe_meta.json"
REQUIRED_WINPE_TOOLS = ("curl.exe", "tar.exe", "archiveint.dll")


def _parse_7z_slt_map(stdout: str) -> dict[str, str]:
    path_map: dict[str, str] = {}
    cur: dict[str, str] = {}
    in_listing = False

    def _flush() -> None:
        if not cur:
            return
        raw_p = str(cur.get("Path") or "").replace("\\", "/").lstrip("./")
        attrs = str(cur.get("Attributes") or "")
        if raw_p and not attrs.startswith("D"):
            path_map[raw_p.lower()] = raw_p

    for line in stdout.splitlines():
        s = line.strip()
        if s == "----------":
            in_listing = True
            _flush()
            cur = {}
            continue
        if not in_listing:
            continue
        if not s:
            _flush()
            cur = {}
            continue
        if " = " in s:
            k, v = s.split(" = ", 1)
            cur[k.strip()] = v.strip()
    _flush()
    return path_map


def _extract_member_7z(iso_path: Path, member: str, out_dir: Path, timeout: int = 300) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        ["7z", "e", "-y", f"-o{out_dir}", str(iso_path), member],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"7z extract failed for {member}: {proc.stderr.strip() or proc.stdout.strip()}")
    target_name = Path(member).name.lower()
    for child in out_dir.iterdir():
        if child.is_file() and child.name.lower() == target_name:
            return child
    raise FileNotFoundError(f"Extracted file not found for {member} in {out_dir}")


def get_winpe_status(data_dir: Path) -> dict[str, Any]:
    """Return structured status of the WinPE bootloader set (missing / base / gold)."""
    winpe_dir = data_dir / "winpe"
    boot_wim = winpe_dir / "boot.wim"
    bcd = winpe_dir / "bcd"
    boot_sdi = winpe_dir / "boot.sdi"
    wimboot = winpe_dir / "wimboot"
    marel_gui = winpe_dir / "tools" / "marel-gui.exe"
    meta_path = winpe_dir / WINPE_META_FILENAME

    meta: dict[str, Any] = {}
    if meta_path.is_file():
        try:
            loaded = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                meta = loaded
        except (OSError, json.JSONDecodeError):
            meta = {}

    has_boot_wim = boot_wim.is_file()
    if not has_boot_wim:
        tier = "missing"
    else:
        raw_tier = str(meta.get("tier") or "").strip().lower()
        tier = raw_tier if raw_tier in ("base", "gold") else "gold"

    return {
        "tier": tier,
        "ready": bool(has_boot_wim and bcd.is_file() and boot_sdi.is_file() and wimboot.is_file()),
        "has_boot_wim": has_boot_wim,
        "boot_wim_bytes": boot_wim.stat().st_size if has_boot_wim else 0,
        "has_bcd": bcd.is_file(),
        "has_bcd_bios": (winpe_dir / "bcd_bios").is_file(),
        "has_boot_sdi": boot_sdi.is_file(),
        "has_wimboot": wimboot.is_file(),
        "has_marel_gui": marel_gui.is_file(),
        "source_iso": str(meta.get("source_iso") or ""),
        "created_at": str(meta.get("created_at") or ""),
        "injected_tools": list(meta.get("injected_tools") or []),
    }


def extract_base_winpe_from_iso(
    iso_path: Path,
    data_dir: Path,
    force: bool = False,
    install_wim_path: Path | None = None,
) -> dict[str, Any]:
    """Build a Linux-native Base WinPE (boot.wim Index 1 + curl/tar/archiveint) from a Windows 10/11 ISO.

    Requires zero Windows PC and zero ADK: uses 7z + wimlib-imagex.
    """
    if not iso_path.is_file():
        raise FileNotFoundError(f"Windows ISO not found: {iso_path}")

    winpe_dir = data_dir / "winpe"
    winpe_dir.mkdir(parents=True, exist_ok=True)
    target_boot_wim = winpe_dir / "boot.wim"

    if target_boot_wim.is_file() and not force:
        return {"ok": True, "skipped": True, **get_winpe_status(data_dir)}

    for tool in ("7z", "wimlib-imagex"):
        if not shutil.which(tool):
            raise RuntimeError(f"Required binary missing in PATH: {tool}")

    list_proc = subprocess.run(
        ["7z", "l", "-slt", str(iso_path)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if list_proc.returncode != 0:
        raise RuntimeError(f"7z list failed for {iso_path.name}: {list_proc.stderr.strip() or list_proc.stdout.strip()}")

    path_map = _parse_7z_slt_map(list_proc.stdout)
    boot_wim_member = path_map.get("sources/boot.wim")
    bcd_efi_member = path_map.get("efi/microsoft/boot/bcd") or path_map.get("boot/bcd")
    bcd_bios_member = path_map.get("boot/bcd") or path_map.get("efi/microsoft/boot/bcd")
    boot_sdi_member = path_map.get("boot/boot.sdi")

    if not boot_wim_member or not bcd_efi_member or not boot_sdi_member:
        raise ValueError(
            f"ISO {iso_path.name} neobsahuje kompletnú Windows WinPE štruktúru (sources/boot.wim, BCD, boot/boot.sdi)."
        )

    install_member = path_map.get("sources/install.wim") or path_map.get("sources/install.esd")
    if install_wim_path is None and not install_member:
        raise ValueError(
            f"ISO {iso_path.name} neobsahuje sources/install.wim ani sources/install.esd pre extrakciu curl.exe/tar.exe."
        )

    with tempfile.TemporaryDirectory(prefix="marel_winpe_build_") as tmp_str:
        tmp_dir = Path(tmp_str)
        stock_dir = tmp_dir / "stock"
        bcd_dir = tmp_dir / "bcd"
        bcd_bios_dir = tmp_dir / "bcd_bios"
        sdi_dir = tmp_dir / "sdi"
        tools_dir = tmp_dir / "tools"
        install_dir = tmp_dir / "install"

        stock_boot = _extract_member_7z(iso_path, boot_wim_member, stock_dir, timeout=300)
        ext_bcd = _extract_member_7z(iso_path, bcd_efi_member, bcd_dir, timeout=120)
        ext_sdi = _extract_member_7z(iso_path, boot_sdi_member, sdi_dir, timeout=120)
        ext_bcd_bios = (
            _extract_member_7z(iso_path, bcd_bios_member, bcd_bios_dir, timeout=120)
            if bcd_bios_member
            else ext_bcd
        )

        exported_wim = tmp_dir / "boot.wim"
        export_proc = subprocess.run(
            [
                "wimlib-imagex",
                "export",
                str(stock_boot),
                "1",
                str(exported_wim),
                "--boot",
                "--compress=LZX",
            ],
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
        if export_proc.returncode != 0:
            raise RuntimeError(
                f"wimlib-imagex export failed: {export_proc.stderr.strip() or export_proc.stdout.strip()}"
            )

        # Free space early before touching install.wim/esd
        stock_boot.unlink(missing_ok=True)

        src_install = install_wim_path
        if src_install is None:
            assert install_member is not None
            src_install = _extract_member_7z(iso_path, install_member, install_dir, timeout=900)

        tools_dir.mkdir(parents=True, exist_ok=True)
        extract_proc = subprocess.run(
            [
                "wimlib-imagex",
                "extract",
                str(src_install),
                "1",
                "/Windows/System32/curl.exe",
                "/Windows/System32/tar.exe",
                "/Windows/System32/archiveint.dll",
                f"--dest-dir={tools_dir}",
                "--no-acls",
            ],
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        if extract_proc.returncode != 0:
            raise RuntimeError(
                f"wimlib-imagex extract curl/tar failed: {extract_proc.stderr.strip() or extract_proc.stdout.strip()}"
            )

        update_lines: list[str] = []
        injected: list[str] = []
        for tool_name in REQUIRED_WINPE_TOOLS:
            candidate = tools_dir / tool_name
            if not candidate.is_file():
                raise FileNotFoundError(f"Expected tool missing after install image extraction: {tool_name}")
            update_lines.append(f"add {candidate} /Windows/System32/{tool_name}")
            injected.append(tool_name)
        update_lines.append("delete --force /Windows/System32/winpeshl.ini")

        update_proc = subprocess.run(
            ["wimlib-imagex", "update", str(exported_wim), "1"],
            input="\n".join(update_lines) + "\n",
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        if update_proc.returncode != 0:
            raise RuntimeError(
                f"wimlib-imagex update failed: {update_proc.stderr.strip() or update_proc.stdout.strip()}"
            )

        def _install_file(src: Path, dst: Path) -> None:
            tmp_dst = dst.with_name(f".{dst.name}.tmp")
            shutil.copy2(src, tmp_dst)
            os.chmod(tmp_dst, 0o644)
            os.replace(tmp_dst, dst)

        _install_file(exported_wim, target_boot_wim)
        _install_file(ext_bcd, winpe_dir / "bcd")
        _install_file(ext_bcd_bios, winpe_dir / "bcd_bios")
        _install_file(ext_sdi, winpe_dir / "boot.sdi")

        meta_payload = {
            "tier": "base",
            "source_iso": iso_path.name,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "injected_tools": injected,
        }
        meta_tmp = winpe_dir / f".{WINPE_META_FILENAME}.tmp"
        meta_tmp.write_text(json.dumps(meta_payload, indent=2) + "\n", encoding="utf-8")
        os.chmod(meta_tmp, 0o644)
        os.replace(meta_tmp, winpe_dir / WINPE_META_FILENAME)

    return {"ok": True, "skipped": False, **get_winpe_status(data_dir)}
