from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator

from .db import StateStore
from .winpe_builder import extract_base_winpe_from_iso

ISO_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ ()-]{0,180}\.iso$", re.IGNORECASE)
SAFE_APP_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ ()-]{0,180}\.(msi|exe|zip|msix|appx)$", re.IGNORECASE)
HEX_ID_RE = re.compile(r"^[a-f0-9]{16,64}$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class InsufficientStorageError(RuntimeError):
    """Raised when target ZFS/filesystem lacks free space for upload."""


def validate_iso_filename(name: str) -> str:
    clean = (name or "").strip()
    if not clean or "/" in clean or "\\" in clean or ".." in clean or "\x00" in clean:
        raise ValueError(f"Invalid ISO filename (path traversal rejected): {name!r}")
    if not ISO_FILENAME_RE.match(clean):
        raise ValueError(f"Invalid ISO filename (must end with .iso and contain safe ASCII chars): {name!r}")
    return clean


def validate_app_filename(name: str) -> str:
    clean = (name or "").strip()
    if not clean or "/" in clean or "\\" in clean or ".." in clean or "\x00" in clean:
        raise ValueError(f"Invalid installer filename: {name!r}")
    if not SAFE_APP_FILENAME_RE.match(clean):
        raise ValueError(f"Invalid installer filename (allowed: .msi, .exe, .zip): {name!r}")
    return clean


def validate_toolbox_filename(name: str) -> str:
    """Validate a filename for MAREL Servisný disk (/srv/deploy/toolbox/) against path traversal."""
    clean = (name or "").strip()
    if (
        not clean
        or clean in (".", "..")
        or clean.startswith(".")
        or "/" in clean
        or "\\" in clean
        or ".." in clean
        or "\x00" in clean
        or Path(clean).name != clean
        or len(clean) > 200
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in clean)
    ):
        raise ValueError(f"Invalid toolbox filename (path traversal rejected): {name!r}")
    return clean


def validate_hex_id(val: str) -> str:
    clean = (val or "").strip().lower()
    if not HEX_ID_RE.match(clean):
        raise ValueError(f"Invalid identifier: {val!r}")
    return clean


def validate_slug(slug: str) -> str:
    clean = (slug or "").strip().lower()
    if not SLUG_RE.match(clean):
        raise ValueError(f"Invalid slug: {slug!r}")
    return clean


def slugify(text: str, fallback: str = "custom-item") -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-_")
    s = re.sub(r"-{2,}", "-", s)[:60].strip("-_")
    if not s or not SLUG_RE.match(s):
        return fallback
    return s


def safe_resolve_under(base_dir: Path, rel_or_name: str) -> Path:
    base_resolved = base_dir.resolve()
    clean = (rel_or_name or "").strip().lstrip("/")
    if not clean or ".." in Path(clean).parts or "\x00" in clean:
        raise ValueError(f"Unsafe path rejected: {rel_or_name!r}")
    target = (base_resolved / clean).resolve()
    if target == base_resolved or not target.is_relative_to(base_resolved):
        raise ValueError(f"Path escapes base directory: {rel_or_name!r}")
    return target


def ensure_iso_dirs(data_dir: Path) -> tuple[Path, Path]:
    dropzone_dir = data_dir / "dropzone"
    incoming_dir = data_dir / ".incoming"
    dropzone_dir.mkdir(parents=True, exist_ok=True)
    incoming_dir.mkdir(parents=True, exist_ok=True)
    for d in (dropzone_dir, incoming_dir):
        try:
            os.chmod(d, 0o755)
        except OSError:
            pass
    return dropzone_dir, incoming_dir


def compute_sha256_file(path: Path, chunk_size: int = 4 * 1024 * 1024) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            buf = fh.read(chunk_size)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def _chmod_tree_readable(path: Path) -> None:
    if path.is_file():
        try:
            os.chmod(path, 0o644)
        except OSError:
            pass
        return
    if path.is_dir():
        try:
            os.chmod(path, 0o755)
        except OSError:
            pass
        for child in path.rglob("*"):
            try:
                os.chmod(child, 0o755 if child.is_dir() else 0o644)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Chunked ISO Upload & Dropzone
# ---------------------------------------------------------------------------


def init_upload(data_dir: Path, filename: str, total_size: int, total_chunks: int) -> dict[str, Any]:
    safe_name = validate_iso_filename(filename)
    if total_size <= 0:
        raise ValueError("total_size must be > 0")
    if total_chunks <= 0 or total_chunks > 10000:
        raise ValueError("total_chunks must be between 1 and 10000")

    dropzone_dir, incoming_dir = ensure_iso_dirs(data_dir)
    usage = shutil.disk_usage(data_dir)
    required_free = total_size + (64 * 1024 * 1024 if total_size > 16 * 1024 * 1024 else 0)
    if usage.free < required_free:
        raise InsufficientStorageError(
            f"Nedostatok miesta na {data_dir}: voľných {usage.free} B, potrebných {required_free} B"
        )

    upload_id = uuid.uuid4().hex
    up_dir = incoming_dir / upload_id
    up_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "upload_id": upload_id,
        "filename": safe_name,
        "total_size": int(total_size),
        "total_chunks": int(total_chunks),
        "dropzone_target": str(dropzone_dir / safe_name),
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    (up_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return meta


def _load_upload_meta(incoming_dir: Path, upload_id: str) -> tuple[Path, dict[str, Any]]:
    uid = validate_hex_id(upload_id)
    up_dir = safe_resolve_under(incoming_dir, uid)
    meta_path = up_dir / "meta.json"
    if not meta_path.is_file():
        raise FileNotFoundError(f"Upload session not found: {uid}")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    return up_dir, meta


async def save_chunk_stream(
    data_dir: Path,
    upload_id: str,
    index: int,
    stream: AsyncIterator[bytes],
) -> dict[str, Any]:
    _, incoming_dir = ensure_iso_dirs(data_dir)
    up_dir, meta = _load_upload_meta(incoming_dir, upload_id)
    total_chunks = int(meta["total_chunks"])
    if index < 0 or index >= total_chunks:
        raise ValueError(f"Chunk index {index} out of range (0..{total_chunks - 1})")

    part_path = up_dir / f"chunk_{index:06d}.part"
    tmp_path = up_dir / f"chunk_{index:06d}.part.tmp"
    written = 0
    with tmp_path.open("wb") as fh:
        async for chunk in stream:
            if not chunk:
                continue
            fh.write(chunk)
            written += len(chunk)
    os.replace(tmp_path, part_path)
    return {"ok": True, "upload_id": meta["upload_id"], "index": index, "bytes": written}


def complete_upload(data_dir: Path, upload_id: str) -> dict[str, Any]:
    dropzone_dir, incoming_dir = ensure_iso_dirs(data_dir)
    up_dir, meta = _load_upload_meta(incoming_dir, upload_id)
    total_chunks = int(meta["total_chunks"])
    expected_size = int(meta["total_size"])
    safe_name = validate_iso_filename(str(meta["filename"]))

    chunk_paths: list[Path] = []
    for idx in range(total_chunks):
        cp = up_dir / f"chunk_{idx:06d}.part"
        if not cp.is_file():
            raise ValueError(f"Missing chunk {idx} of {total_chunks}")
        chunk_paths.append(cp)

    assembled = up_dir / "assembled.iso"
    actual_size = 0
    buf_size = 1024 * 1024
    with assembled.open("wb") as out_fh:
        for cp in chunk_paths:
            with cp.open("rb") as in_fh:
                while True:
                    block = in_fh.read(buf_size)
                    if not block:
                        break
                    out_fh.write(block)
                    actual_size += len(block)

    if actual_size != expected_size:
        assembled.unlink(missing_ok=True)
        raise ValueError(f"Size mismatch after assembly: expected {expected_size}, got {actual_size}")

    dest = safe_resolve_under(dropzone_dir, safe_name)
    os.chmod(assembled, 0o644)
    os.replace(assembled, dest)
    shutil.rmtree(up_dir, ignore_errors=True)
    return {
        "ok": True,
        "filename": safe_name,
        "size_bytes": actual_size,
        "path": str(dest),
    }


def list_dropzone(data_dir: Path) -> dict[str, Any]:
    dropzone_dir, _ = ensure_iso_dirs(data_dir)
    items: list[dict[str, Any]] = []
    for p in sorted(dropzone_dir.iterdir(), key=lambda x: x.name.lower()):
        if not p.is_file() or p.suffix.lower() != ".iso":
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        items.append(
            {
                "filename": p.name,
                "size_bytes": st.st_size,
                "modified_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(timespec="seconds"),
            }
        )
    usage = shutil.disk_usage(data_dir)
    return {
        "files": items,
        "count": len(items),
        "disk_total_bytes": usage.total,
        "disk_used_bytes": usage.used,
        "disk_free_bytes": usage.free,
    }


def delete_dropzone_file(data_dir: Path, filename: str) -> bool:
    dropzone_dir, _ = ensure_iso_dirs(data_dir)
    safe_name = validate_iso_filename(filename)
    target = safe_resolve_under(dropzone_dir, safe_name)
    if not target.is_file():
        return False
    target.unlink()
    return True


# ---------------------------------------------------------------------------
# ISO Inspector (7z + wimlib-imagex, zero mount -o loop)
# ---------------------------------------------------------------------------


def _parse_7z_slt_entries(stdout: str) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    cur: dict[str, str] = {}
    in_listing = False
    for line in stdout.splitlines():
        s = line.strip()
        if s == "----------":
            in_listing = True
            if cur:
                entries.append(cur)
                cur = {}
            continue
        if not in_listing:
            continue
        if not s:
            if cur:
                entries.append(cur)
                cur = {}
            continue
        if " = " in s:
            k, v = s.split(" = ", 1)
            cur[k.strip()] = v.strip()
    if cur:
        entries.append(cur)
    return entries


def _parse_wimlib_info(stdout: str) -> list[dict[str, Any]]:
    editions: list[dict[str, Any]] = []
    cur: dict[str, Any] = {}
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            if "index" in cur:
                editions.append(cur)
                cur = {}
            continue
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        k = key.strip().lower()
        v = val.strip()
        if k == "index":
            if "index" in cur:
                editions.append(cur)
            cur = {"index": int(re.sub(r"[^0-9]", "", v) or "1")}
        elif k == "name" and "index" in cur:
            cur["name"] = v
        elif k == "description" and "index" in cur and not cur.get("name"):
            cur["name"] = v
        elif k == "architecture" and "index" in cur:
            cur["arch"] = v
        elif k in ("total bytes", "size") and "index" in cur:
            num = re.sub(r"[^0-9]", "", v)
            if num:
                cur["size_bytes"] = int(num)
    if "index" in cur:
        editions.append(cur)
    return editions


def _inspect_cache_dir_for_iso(data_dir: Path, iso_path: Path) -> Path:
    _, incoming_dir = ensure_iso_dirs(data_dir)
    st = iso_path.stat()
    sig = f"{iso_path.name}:{st.st_size}:{int(st.st_mtime)}"
    key = hashlib.sha256(sig.encode("utf-8")).hexdigest()[:24]
    cache_dir = incoming_dir / "inspect_cache" / key
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir


def _run_7z_extract_file(iso_path: Path, archive_member: str, out_dir: Path, timeout: int = 600) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        ["7z", "e", "-y", f"-o{out_dir}", str(iso_path), archive_member],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"7z extract failed for {archive_member}: {proc.stderr.strip() or proc.stdout.strip()}")
    extracted = out_dir / Path(archive_member).name
    if not extracted.is_file():
        # Case-insensitive fallback lookup inside out_dir
        target_low = Path(archive_member).name.lower()
        for child in out_dir.iterdir():
            if child.is_file() and child.name.lower() == target_low:
                return child
        raise RuntimeError(f"Extracted file not found in {out_dir}: {archive_member}")
    return extracted


def inspect_iso(data_dir: Path, filename: str) -> dict[str, Any]:
    dropzone_dir, _ = ensure_iso_dirs(data_dir)
    safe_name = validate_iso_filename(filename)
    iso_path = safe_resolve_under(dropzone_dir, safe_name)
    if not iso_path.is_file():
        raise FileNotFoundError(f"ISO not found in dropzone: {safe_name}")

    proc = subprocess.run(
        ["7z", "l", "-slt", str(iso_path)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"7z inspect failed: {proc.stderr.strip() or proc.stdout.strip()}")

    raw_entries = _parse_7z_slt_entries(proc.stdout)
    path_map: dict[str, str] = {}
    for entry in raw_entries:
        p = str(entry.get("Path") or "").replace("\\", "/").lstrip("./")
        if not p:
            continue
        attrs = str(entry.get("Attributes") or "")
        if attrs.startswith("D"):
            continue
        path_map[p.lower()] = p

    base_stem = Path(safe_name).stem
    base_slug = slugify(base_stem, fallback="custom-os")

    # 1. Check Windows ISO (sources/install.wim or sources/install.esd)
    win_archive_key = None
    win_format = ""
    for candidate in ("sources/install.wim", "sources/install.esd"):
        if candidate in path_map:
            win_archive_key = candidate
            win_format = "esd" if candidate.endswith(".esd") else "wim"
            break

    if win_archive_key is not None:
        archive_member = path_map[win_archive_key]
        cache_dir = _inspect_cache_dir_for_iso(data_dir, iso_path)
        expected_wim = cache_dir / f"install.{win_format}"
        if not expected_wim.is_file():
            extracted = _run_7z_extract_file(iso_path, archive_member, cache_dir, timeout=900)
            if extracted.name.lower() != expected_wim.name.lower():
                os.replace(extracted, expected_wim)

        wim_proc = subprocess.run(
            ["wimlib-imagex", "info", str(expected_wim)],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if wim_proc.returncode != 0:
            raise RuntimeError(f"wimlib-imagex info failed: {wim_proc.stderr.strip() or wim_proc.stdout.strip()}")

        editions_raw = _parse_wimlib_info(wim_proc.stdout)
        editions: list[dict[str, Any]] = []
        used_slugs: set[str] = set()
        for ed in editions_raw:
            ed_name = str(ed.get("name") or f"Windows Edition {ed['index']}")
            ed_slug = slugify(ed_name)
            if ed_slug in used_slugs:
                ed_slug = f"{ed_slug}-{ed['index']}"
            used_slugs.add(ed_slug)
            low = ed_name.lower()
            is_win11 = "11" in low or "win11" in base_slug
            is_ltsc = "ltsc" in low
            editions.append(
                {
                    "index": int(ed["index"]),
                    "name": ed_name,
                    "arch": str(ed.get("arch") or "x86_64"),
                    "size_bytes": int(ed.get("size_bytes") or 0),
                    "suggested_slug": ed_slug,
                    "suggested_name": ed_name,
                    "supports_tpm_bypass": is_win11,
                    "profile_id": "win11-ltsc-2024" if is_ltsc else "cisty-zaklad",
                }
            )

        return {
            "filename": safe_name,
            "detected_type": "windows_iso",
            "format": win_format,
            "archive_member": archive_member,
            "suggested_group_slug": base_slug,
            "wim_size_bytes": expected_wim.stat().st_size if expected_wim.is_file() else 0,
            "editions": editions,
        }

    # 2. Check Linux / IT Tool ISO structures
    def _find_prefix(prefix: str) -> list[str]:
        return sorted([orig for low, orig in path_map.items() if low.startswith(prefix)])

    def _find_first(candidates: list[str]) -> str:
        for c in candidates:
            if c.lower() in path_map:
                return path_map[c.lower()]
        return ""

    low_name = safe_name.lower()
    is_tool_hint = any(
        tok in low_name
        for tok in ("clonezilla", "gparted", "rescue", "hiren", "hbcd", "shred", "nwipe", "memtest", "diag", "tool")
    )

    # 2a. Casper (Ubuntu / Linux Mint)
    casper_vmlinuz = next((orig for low, orig in sorted(path_map.items()) if re.match(r"^casper/vmlinuz", low)), "")
    casper_initrd = next((orig for low, orig in sorted(path_map.items()) if re.match(r"^casper/initrd", low)), "")
    casper_sq = _find_first(["casper/filesystem.squashfs"])
    if casper_vmlinuz and (casper_initrd or casper_sq):
        return {
            "filename": safe_name,
            "detected_type": "linux_tool_iso",
            "category": "linux",
            "boot_type": "casper_iso_url",
            "suggested_slug": base_slug,
            "suggested_name": base_stem.replace("_", " ").replace("-", " "),
            "cmdline": "boot=casper ip=dhcp ignore_uuid quiet splash",
            "artifacts": {
                "kernel": casper_vmlinuz,
                "initrd": casper_initrd,
                "squashfs": casper_sq,
            },
        }

    # 2b. Debian Live (live/filesystem.squashfs + live/vmlinuz*)
    live_sq = _find_first(["live/filesystem.squashfs"])
    live_kern = next((orig for low, orig in sorted(path_map.items()) if re.match(r"^live/vmlinuz", low)), "")
    live_initrd = next((orig for low, orig in sorted(path_map.items()) if re.match(r"^live/initrd", low)), "")
    if live_sq and live_kern and live_initrd:
        cat = "tools" if is_tool_hint else "linux"
        return {
            "filename": safe_name,
            "detected_type": "linux_tool_iso",
            "category": cat,
            "boot_type": "debian_live_fetch",
            "suggested_slug": base_slug,
            "suggested_name": base_stem.replace("_", " ").replace("-", " "),
            "cmdline": "boot=live components union=overlay dhcp",
            "artifacts": {
                "kernel": live_kern,
                "initrd": live_initrd,
                "squashfs": live_sq,
            },
        }

    # 2c. Archiso / SystemRescue (sysresccd/boot or arch/boot)
    sysresccd_files = _find_prefix("sysresccd/")
    arch_files = _find_prefix("arch/boot/")
    if sysresccd_files or arch_files:
        if sysresccd_files:
            kern = _find_first(["sysresccd/boot/x86_64/vmlinuz"])
            ini = _find_first(["sysresccd/boot/x86_64/sysresccd.img"])
            sq = _find_first(["sysresccd/x86_64/airootfs.sfs"])
            base_sub = "sysresccd"
        else:
            kern = next((orig for low, orig in sorted(path_map.items()) if re.match(r"^arch/boot/x86_64/vmlinuz", low)), "")
            ini = next((orig for low, orig in sorted(path_map.items()) if re.match(r"^arch/boot/x86_64/initramfs", low)), "")
            sq = _find_first(["arch/x86_64/airootfs.sfs"])
            base_sub = "arch"
        return {
            "filename": safe_name,
            "detected_type": "linux_tool_iso",
            "category": "tools" if (sysresccd_files or is_tool_hint) else "linux",
            "boot_type": "archiso_http",
            "suggested_slug": base_slug,
            "suggested_name": base_stem.replace("_", " ").replace("-", " "),
            "cmdline": "",
            "artifacts": {
                "base_sub": base_sub,
                "kernel": kern,
                "initrd": ini,
                "squashfs": sq,
            },
        }

    # 2d. WinPE / HBCD PE (sources/boot.wim without install.wim)
    boot_wim = _find_first(["sources/boot.wim"])
    if boot_wim:
        bcd_efi = _find_first(["efi/microsoft/boot/bcd", "boot/bcd"])
        bcd_bios = _find_first(["boot/bcd", "efi/microsoft/boot/bcd"])
        boot_sdi = _find_first(["boot/boot.sdi"])
        return {
            "filename": safe_name,
            "detected_type": "linux_tool_iso",
            "category": "tools",
            "boot_type": "wimboot_pe",
            "suggested_slug": base_slug,
            "suggested_name": base_stem.replace("_", " ").replace("-", " "),
            "cmdline": "",
            "artifacts": {
                "wim": boot_wim,
                "bcd": bcd_efi,
                "bcd_bios": bcd_bios,
                "sdi": boot_sdi,
            },
        }

    # 2e. Debian Netinst / Installer
    net_kern = _find_first(["install.amd/vmlinuz", "install.amd/gtk/vmlinuz", "debian-installer/amd64/linux"])
    net_ini = _find_first(["install.amd/initrd.gz", "install.amd/gtk/initrd.gz", "debian-installer/amd64/initrd.gz"])
    if net_kern and net_ini:
        return {
            "filename": safe_name,
            "detected_type": "linux_tool_iso",
            "category": "linux",
            "boot_type": "netboot_kernel_initrd",
            "suggested_slug": base_slug,
            "suggested_name": base_stem.replace("_", " ").replace("-", " "),
            "cmdline": "vga=788 --- quiet",
            "artifacts": {
                "kernel": net_kern,
                "initrd": net_ini,
            },
        }

    raise ValueError(f"Neznáma štruktúra ISO obrazu '{safe_name}': nenašiel sa install.wim/esd, casper, live, archiso, boot.wim ani netinst.")


# ---------------------------------------------------------------------------
# Background ISO Import
# ---------------------------------------------------------------------------


def run_iso_import_task(
    store: StateStore,
    data_dir: Path,
    task_id: str,
    payload: dict[str, Any],
) -> None:
    try:
        dropzone_dir, _ = ensure_iso_dirs(data_dir)
        safe_name = validate_iso_filename(str(payload["filename"]))
        iso_path = safe_resolve_under(dropzone_dir, safe_name)
        if not iso_path.is_file():
            raise FileNotFoundError(f"Zdrojové ISO neexistuje v dropzone: {safe_name}")

        delete_source_iso = bool(payload.get("delete_source_iso", True))
        store.update_iso_task(task_id, "running", 10, f"Analyzujem {safe_name}...")
        inspected = inspect_iso(data_dir, safe_name)

        if inspected["detected_type"] == "windows_iso":
            fmt = str(inspected["format"])
            group_slug = validate_slug(str(payload.get("group_slug") or inspected["suggested_group_slug"]))
            target_dir = safe_resolve_under(data_dir / "wim", group_slug)
            target_dir.mkdir(parents=True, exist_ok=True)
            target_wim = target_dir / f"install.{fmt}"
            wim_rel = f"wim/{group_slug}/install.{fmt}"

            store.update_iso_task(task_id, "running", 35, f"Extrahujem install.{fmt} na ZFS...")
            cache_dir = _inspect_cache_dir_for_iso(data_dir, iso_path)
            cached_wim = cache_dir / f"install.{fmt}"
            if cached_wim.is_file():
                os.replace(cached_wim, target_wim)
                shutil.rmtree(cache_dir, ignore_errors=True)
            else:
                extracted = _run_7z_extract_file(iso_path, str(inspected["archive_member"]), target_dir, timeout=900)
                if extracted.resolve() != target_wim.resolve():
                    os.replace(extracted, target_wim)

            _chmod_tree_readable(target_dir)
            store.update_iso_task(task_id, "running", 70, f"Počítam SHA-256 pre {wim_rel}...")
            sha256 = compute_sha256_file(target_wim)
            size_bytes = target_wim.stat().st_size

            editions_req = list(payload.get("editions") or [])
            if not editions_req:
                editions_req = [
                    {
                        "wim_index": ed["index"],
                        "id": ed["suggested_slug"],
                        "name": ed["suggested_name"],
                        "profile_id": ed["profile_id"],
                        "supports_tpm_bypass": ed["supports_tpm_bypass"],
                    }
                    for ed in inspected.get("editions", [])
                ]

            created_ids: list[str] = []
            existing_os = store.list_os_catalog_items(include_disabled=True)
            next_order = max((int(x.get("sort_order", 0)) for x in existing_os if x["category"] == "windows"), default=0) + 10
            for ed in editions_req:
                ed_id = validate_slug(str(ed.get("id") or slugify(str(ed.get("name") or f"{group_slug}-{ed['wim_index']}"))))
                ed_name = str(ed.get("name") or ed_id).strip()
                wim_index = int(ed.get("wim_index") or 1)
                profile_id = str(ed.get("profile_id") or ("win11-ltsc-2024" if "ltsc" in ed_name.lower() else "cisty-zaklad"))
                supports_tpm = bool(ed.get("supports_tpm_bypass", "11" in ed_name.lower()))
                store.upsert_os_catalog_item(
                    {
                        "id": ed_id,
                        "name": ed_name,
                        "category": "windows",
                        "sort_order": next_order,
                        "available": True,
                        "enabled": True,
                        "boot_type": "winpe_wim",
                        "wim_path": wim_rel,
                        "wim_index": wim_index,
                        "kernel_url": "",
                        "initrd_url": "",
                        "boot_args": "",
                        "sha256": sha256,
                        "size_bytes": size_bytes,
                        "notes": f"Importované z {safe_name}",
                        "extra": {
                            "profile_id": profile_id,
                            "locale": "sk-SK",
                            "supports_tpm_bypass": supports_tpm,
                            "default_tpm_bypass": False,
                            "source": f"ISO Upload ({safe_name})",
                            "wim_group": group_slug,
                            "user_modified": True,
                        },
                        "is_builtin": False,
                    }
                )
                created_ids.append(ed_id)
                next_order += 10

            winpe_extracted = False
            winpe_boot_wim = data_dir / "winpe" / "boot.wim"
            if not winpe_boot_wim.is_file():
                store.update_iso_task(task_id, "running", 84, "Extrahujem Base WinPE (Linux-native) z Windows ISO...")
                extract_base_winpe_from_iso(
                    iso_path=iso_path,
                    data_dir=data_dir,
                    force=False,
                    install_wim_path=target_wim,
                )
                winpe_extracted = True

            deleted_iso = False
            if delete_source_iso and iso_path.is_file():
                store.update_iso_task(task_id, "running", 95, f"Odstraňujem zdrojové ISO {safe_name}...")
                iso_path.unlink(missing_ok=True)
                deleted_iso = True

            store.update_iso_task(
                task_id,
                "done",
                100,
                f"Importované {len(created_ids)} edícií Windows ({wim_rel})."
                + (" Base WinPE extrahovaný automaticky." if winpe_extracted else ""),
                result={
                    "created_ids": created_ids,
                    "wim_path": wim_rel,
                    "sha256": sha256,
                    "deleted_source_iso": deleted_iso,
                    "winpe_extracted": winpe_extracted,
                },
            )
            return

        # Linux / IT Tool ISO
        category = str(payload.get("category") or inspected["category"]).strip().lower()
        if category not in ("linux", "tools"):
            raise ValueError(f"Invalid category for Linux/Tool ISO: {category!r}")
        slug = validate_slug(str(payload.get("slug") or inspected["suggested_slug"]))
        name = str(payload.get("name") or inspected["suggested_name"] or slug).strip()
        boot_type = str(inspected["boot_type"])
        cmdline = str(payload.get("cmdline") if payload.get("cmdline") is not None else inspected.get("cmdline") or "").strip()
        artifacts = dict(inspected.get("artifacts") or {})

        target_dir = safe_resolve_under(data_dir / category, slug)
        target_dir.mkdir(parents=True, exist_ok=True)
        store.update_iso_task(task_id, "running", 40, f"Extrahujem boot artefakty do {category}/{slug}/...")

        extra: dict[str, Any] = {"source": f"ISO Upload ({safe_name})"}
        kernel_rel = ""
        initrd_rel = ""
        main_artifact: Path | None = None
        deleted_iso = False

        if boot_type == "casper_iso_url":
            k_ext = _run_7z_extract_file(iso_path, artifacts["kernel"], target_dir, timeout=300)
            k_dst = target_dir / "vmlinuz"
            if k_ext != k_dst:
                os.replace(k_ext, k_dst)
            kernel_rel = f"{category}/{slug}/vmlinuz"

            if artifacts.get("initrd"):
                i_ext = _run_7z_extract_file(iso_path, artifacts["initrd"], target_dir, timeout=300)
                initrd_name = i_ext.name
                initrd_rel = f"{category}/{slug}/{initrd_name}"
            else:
                raise RuntimeError("Casper ISO neobsahuje initrd")

            live_iso_dst = target_dir / "live.iso"
            store.update_iso_task(task_id, "running", 75, f"Ukladám live.iso do {category}/{slug}/...")
            if delete_source_iso:
                os.replace(iso_path, live_iso_dst)
                deleted_iso = True
            else:
                shutil.copy2(iso_path, live_iso_dst)
            extra["iso"] = f"{category}/{slug}/live.iso"
            main_artifact = live_iso_dst

        elif boot_type == "debian_live_fetch":
            k_ext = _run_7z_extract_file(iso_path, artifacts["kernel"], target_dir, timeout=300)
            os.replace(k_ext, target_dir / "vmlinuz")
            i_ext = _run_7z_extract_file(iso_path, artifacts["initrd"], target_dir, timeout=300)
            os.replace(i_ext, target_dir / "initrd.img")
            sq_ext = _run_7z_extract_file(iso_path, artifacts["squashfs"], target_dir, timeout=600)
            sq_dst = target_dir / "filesystem.squashfs"
            if sq_ext != sq_dst:
                os.replace(sq_ext, sq_dst)
            kernel_rel = f"{category}/{slug}/vmlinuz"
            initrd_rel = f"{category}/{slug}/initrd.img"
            extra["squashfs"] = f"{category}/{slug}/filesystem.squashfs"
            main_artifact = sq_dst

        elif boot_type == "archiso_http":
            base_sub = str(artifacts.get("base_sub") or "sysresccd")
            proc = subprocess.run(
                ["7z", "x", "-y", f"-o{target_dir}", str(iso_path), f"{base_sub}/*"],
                capture_output=True,
                text=True,
                timeout=600,
                check=False,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"7z extract archiso failed: {proc.stderr.strip() or proc.stdout.strip()}")
            kernel_rel = f"{category}/{slug}/{artifacts['kernel'].lstrip('/')}"
            initrd_rel = f"{category}/{slug}/{artifacts['initrd'].lstrip('/')}"
            extra["base_dir"] = f"{category}/{slug}"
            extra["squashfs"] = f"{category}/{slug}/{artifacts['squashfs'].lstrip('/')}"
            main_artifact = data_dir / extra["squashfs"]

        elif boot_type == "wimboot_pe":
            wim_ext = _run_7z_extract_file(iso_path, artifacts["wim"], target_dir, timeout=600)
            wim_dst = target_dir / "boot.wim"
            if wim_ext != wim_dst:
                os.replace(wim_ext, wim_dst)
            sdi_ext = _run_7z_extract_file(iso_path, artifacts["sdi"], target_dir, timeout=120)
            sdi_dst = target_dir / "boot.sdi"
            if sdi_ext != sdi_dst:
                os.replace(sdi_ext, sdi_dst)
            bcd_ext = _run_7z_extract_file(iso_path, artifacts["bcd"], target_dir, timeout=120)
            bcd_dst = target_dir / "bcd"
            if bcd_ext != bcd_dst:
                os.replace(bcd_ext, bcd_dst)
            extra["wim"] = f"{category}/{slug}/boot.wim"
            extra["sdi"] = f"{category}/{slug}/boot.sdi"
            extra["bcd"] = f"{category}/{slug}/bcd"
            extra["bcd_bios"] = f"{category}/{slug}/bcd"
            main_artifact = wim_dst

        elif boot_type == "netboot_kernel_initrd":
            k_ext = _run_7z_extract_file(iso_path, artifacts["kernel"], target_dir, timeout=300)
            k_dst = target_dir / k_ext.name
            i_ext = _run_7z_extract_file(iso_path, artifacts["initrd"], target_dir, timeout=300)
            i_dst = target_dir / i_ext.name
            kernel_rel = f"{category}/{slug}/{k_dst.name}"
            initrd_rel = f"{category}/{slug}/{i_dst.name}"
            main_artifact = i_dst

        else:
            raise ValueError(f"Unsupported boot_type for import: {boot_type}")

        _chmod_tree_readable(target_dir)
        store.update_iso_task(task_id, "running", 88, "Počítam SHA-256 a zapisujem do SQLite katalógu...")
        sha256 = compute_sha256_file(main_artifact) if (main_artifact and main_artifact.is_file()) else ""
        size_bytes = main_artifact.stat().st_size if (main_artifact and main_artifact.is_file()) else 0

        existing_os = store.list_os_catalog_items(include_disabled=True)
        next_order = max((int(x.get("sort_order", 0)) for x in existing_os if x["category"] == category), default=0) + 10

        store.upsert_os_catalog_item(
            {
                "id": slug,
                "name": name,
                "category": category,
                "sort_order": next_order,
                "available": True,
                "enabled": True,
                "boot_type": boot_type,
                "wim_path": "",
                "wim_index": 0,
                "kernel_url": kernel_rel,
                "initrd_url": initrd_rel,
                "boot_args": cmdline,
                "sha256": sha256,
                "size_bytes": size_bytes,
                "notes": f"Importované z {safe_name}",
                "extra": {**extra, "user_modified": True},
                "is_builtin": False,
            }
        )

        if delete_source_iso and not deleted_iso and iso_path.is_file():
            iso_path.unlink(missing_ok=True)
            deleted_iso = True

        store.update_iso_task(
            task_id,
            "done",
            100,
            f"Importované {name} ({category}/{slug}).",
            result={"created_ids": [slug], "category": category, "sha256": sha256, "deleted_source_iso": deleted_iso},
        )
    except Exception as exc:
        store.update_iso_task(task_id, "error", 100, f"Chyba importu: {exc}", result={"error": str(exc)})
