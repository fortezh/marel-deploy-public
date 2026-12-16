#!/usr/bin/env python3
"""Provisioning & Mirror Sync for MAREL Deploy Multi-OS Catalog.

Populates /srv/deploy:
  - wim/   : Extracted single-copy Windows install.wim / install.esd + WIM XML edition map
  - linux/ : Extracted HTTP-bootable Linux artifacts (kernel, initrd, live.iso)
  - tools/ : Extracted HTTP-bootable IT Tools (wimboot PE, archiso, live fetch, kernel, EFI/BIOS)
  - os_catalog_manifest.json : Authoritative SHA-256 & availability manifest read by app.py

Source ISOs downloaded for Linux/Tools are removed or converted in-place after artifact extraction
to protect disk space.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import shutil
import struct
import subprocess
import tempfile
import time
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
LOG = logging.getLogger("sync_os_catalog")

USER_AGENT = "MAREL-Deploy-Sync/1.0 (+https://github.com/fortezh/marel-deploy-public)"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(4 * 1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def http_get_text(url: str, timeout: int = 30) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def http_get_json(url: str, timeout: int = 30) -> Any:
    return json.loads(http_get_text(url, timeout=timeout))


def curl_download(url: str, dest: Path, max_time: int = 300) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    if part.exists():
        part.unlink(missing_ok=True)
    LOG.info("Downloading %s -> %s (max_time=%ss)...", url, dest.name, max_time)
    cmd = [
        "curl",
        "-fL",
        "--retry",
        "2",
        "--connect-timeout",
        "15",
        "--max-time",
        str(max_time),
        "-A",
        USER_AGENT,
        "-o",
        str(part),
        url,
    ]
    try:
        subprocess.run(cmd, check=True)
        os.chmod(part, 0o644)
        part.replace(dest)
        LOG.info("Downloaded %s (%d bytes)", dest.name, dest.stat().st_size)
    except Exception:
        part.unlink(missing_ok=True)
        raise


def extract_iso_with_7z(
    iso_path: Path,
    copy_fn: Any,
    include_patterns: list[str] | None = None,
) -> None:
    """Extract ISO contents using 7z (works cleanly inside unprivileged LXC and VMs without mount -o loop)."""
    if not shutil.which("7z"):
        raise RuntimeError("7z binary not found; install p7zip-full")
    tmp_dir = Path(tempfile.mkdtemp(prefix="marel_iso_7z_"))
    try:
        cmd = ["7z", "x", "-y", f"-o{tmp_dir}", str(iso_path)]
        if include_patterns:
            cmd.extend(include_patterns)
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"7z extract failed for {iso_path.name}: {proc.stderr.strip() or proc.stdout.strip()}")
        copy_fn(tmp_dir)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def mount_iso_extract(iso_path: Path, copy_fn: Any, include_patterns: list[str] | None = None) -> None:
    """Backward-compatible wrapper delegating to 7z extraction (no loop mount required)."""
    extract_iso_with_7z(iso_path, copy_fn, include_patterns=include_patterns)


def copy_readable(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(dst.suffix + ".part")
    try:
        shutil.copyfile(src, tmp)
        os.chmod(tmp, 0o644)
        tmp.replace(dst)
    finally:
        tmp.unlink(missing_ok=True)


def find_ci(root: Path, rel_parts: list[str]) -> Path | None:
    cur = root
    for part in rel_parts:
        if not cur.is_dir():
            return None
        match = next((p for p in cur.iterdir() if p.name.lower() == part.lower()), None)
        if match is None:
            return None
        cur = match
    return cur


def extract_wim_editions(wim_path: Path) -> list[dict[str, Any]]:
    """Parse WIM/ESD XML header (and fallback to wimlib-imagex info if available)."""
    if shutil.which("wimlib-imagex"):
        res = subprocess.run(
            ["wimlib-imagex", "info", str(wim_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0 and res.stdout:
            editions: list[dict[str, Any]] = []
            cur_idx: int | None = None
            cur_name: str = ""
            cur_dname: str = ""
            for line in res.stdout.splitlines():
                s = line.strip()
                if s.startswith("Index:"):
                    if cur_idx is not None:
                        editions.append({"index": cur_idx, "name": cur_dname or cur_name, "build": ""})
                    cur_idx = int(s.split(":", 1)[1].strip())
                    cur_name = ""
                    cur_dname = ""
                elif s.startswith("Name:"):
                    cur_name = s.split(":", 1)[1].strip()
                elif s.startswith("Display Name:"):
                    cur_dname = s.split(":", 1)[1].strip()
            if cur_idx is not None:
                editions.append({"index": cur_idx, "name": cur_dname or cur_name, "build": ""})
            if editions:
                return editions

    with open(wim_path, "rb") as f:
        hdr = f.read(208)
        raw_sz_flags, offset, _ = struct.unpack("<QQQ", hdr[72:96])
        xml_size = raw_sz_flags & 0x00FFFFFFFFFFFFFF
        f.seek(offset)
        xml_raw = f.read(min(xml_size, 4_000_000))
    txt = xml_raw.decode("utf-16le", errors="replace")
    out: list[dict[str, Any]] = []
    for idx_str, body in re.findall(r'<IMAGE INDEX="(\d+)">(.*?)</IMAGE>', txt, re.S):
        name_m = re.search(r"<NAME>(.*?)</NAME>", body)
        dname_m = re.search(r"<DISPLAYNAME>(.*?)</DISPLAYNAME>", body)
        build_m = re.search(r"<BUILD>(\d+)</BUILD>", body)
        sp_m = re.search(r"<SPBUILD>(\d+)</SPBUILD>", body)
        label = (dname_m or name_m).group(1) if (dname_m or name_m) else f"Index {idx_str}"
        build = f"{build_m.group(1) if build_m else '0'}.{sp_m.group(1) if sp_m else '0'}"
        out.append({"index": int(idx_str), "name": label, "build": build})
    return out


def match_edition_index(editions: list[dict[str, Any]], needle: str, fallback: int) -> tuple[int, str]:
    low_needle = needle.lower()
    # Prefer exact match first, then substring match excluding N/Education/Workstations if looking for Home/Pro
    for ed in editions:
        if ed["name"].strip().lower() == low_needle:
            return int(ed["index"]), ed["name"]
    for ed in editions:
        ename = ed["name"].lower()
        if low_needle in ename:
            if low_needle.endswith("pro") and ("education" in ename or "workstation" in ename or " N" in ed["name"]):
                continue
            if low_needle.endswith("home") and (" N" in ed["name"] or "single" in ename):
                continue
            return int(ed["index"]), ed["name"]
    for ed in editions:
        if low_needle in ed["name"].lower():
            return int(ed["index"]), ed["name"]
    return fallback, ""


def _cached_sha(prev_items: dict[str, Any], key: str, file_path: Path) -> str:
    if not file_path.is_file():
        return ""
    sz = file_path.stat().st_size
    prev = prev_items.get(key) or {}
    if prev.get("size_bytes") == sz and prev.get("sha256"):
        return str(prev["sha256"])
    files_map = prev.get("files") or {}
    rel_guess = next((k for k, v in files_map.items() if isinstance(v, dict) and v.get("size_bytes") == sz and v.get("sha256")), None)
    if rel_guess:
        return str(files_map[rel_guess]["sha256"])
    return sha256_file(file_path)


def _record_file_meta(deploy_root: Path, rel_path: str, prev_files: dict[str, Any] | None = None) -> dict[str, Any]:
    p = deploy_root / rel_path
    if not p.is_file():
        return {"exists": False, "size_bytes": 0, "sha256": ""}
    sz = p.stat().st_size
    prev_entry = (prev_files or {}).get(rel_path) or {}
    if prev_entry.get("size_bytes") == sz and prev_entry.get("sha256"):
        digest = str(prev_entry["sha256"])
    else:
        LOG.info("Computing SHA-256 for %s (%d bytes)...", rel_path, sz)
        digest = sha256_file(p)
    return {"exists": True, "size_bytes": sz, "sha256": digest}


def sync_windows(
    deploy_root: Path,
    iso_dir: Path,
    prev_items: dict[str, Any],
    only: set[str] | None,
) -> dict[str, dict[str, Any]]:
    results: dict[str, dict[str, Any]] = {}

    def want(item_id: str) -> bool:
        return only is None or item_id in only

    # 1) Windows 11 24H2 SK (multi-edition single WIM/ESD under /srv/deploy/wim/win11-sk/)
    if want("win11-24h2-pro-sk") or want("win11-24h2-home-sk"):
        w11_dir = deploy_root / "wim" / "win11-sk"
        w11_iso = iso_dir / "Win11_Slovak_x64_2025_1.iso"
        existing = next((w11_dir / fn for fn in ("install.wim", "install.esd") if (w11_dir / fn).is_file()), None)
        try:
            if existing is None:
                if not w11_iso.is_file():
                    raise FileNotFoundError(f"Missing ISO: {w11_iso}")
                LOG.info("Extracting Win11 SK install image from %s ...", w11_iso.name)

                def _ex_w11(mnt: Path) -> None:
                    src_img = find_ci(mnt, ["sources", "install.wim"]) or find_ci(mnt, ["sources", "install.esd"])
                    if not src_img:
                        raise FileNotFoundError("sources/install.wim or install.esd not found inside Win11 ISO")
                    ext = src_img.suffix.lower()
                    copy_readable(src_img, w11_dir / f"install{ext}")

                mount_iso_extract(w11_iso, _ex_w11)
                existing = next((w11_dir / fn for fn in ("install.wim", "install.esd") if (w11_dir / fn).is_file()), None)

            if existing is None:
                raise FileNotFoundError("Win11 SK install image extraction failed")

            rel_wim = f"wim/win11-sk/{existing.name}"
            editions = extract_wim_editions(existing)
            LOG.info("Win11 SK (%s) editions: %s", existing.name, editions)
            prev_f = (prev_items.get("win11-24h2-pro-sk") or {}).get("files")
            fmeta = _record_file_meta(deploy_root, rel_wim, prev_f)

            pro_idx, pro_lbl = match_edition_index(editions, "Windows 11 Pro", 6)
            home_idx, home_lbl = match_edition_index(editions, "Windows 11 Home", 1)
            build_str = next((e["build"] for e in editions if e.get("build")), "")

            if want("win11-24h2-pro-sk"):
                results["win11-24h2-pro-sk"] = {
                    "id": "win11-24h2-pro-sk",
                    "available": True,
                    "wim_path": rel_wim,
                    "wim_index": pro_idx,
                    "edition_name": pro_lbl,
                    "build": build_str,
                    "size_bytes": fmeta["size_bytes"],
                    "sha256": fmeta["sha256"],
                    "files": {rel_wim: fmeta},
                    "source": f"Local ISO ({w11_iso.name})",
                }
            if want("win11-24h2-home-sk"):
                results["win11-24h2-home-sk"] = {
                    "id": "win11-24h2-home-sk",
                    "available": True,
                    "wim_path": rel_wim,
                    "wim_index": home_idx,
                    "edition_name": home_lbl,
                    "build": build_str,
                    "size_bytes": fmeta["size_bytes"],
                    "sha256": fmeta["sha256"],
                    "files": {rel_wim: fmeta},
                    "source": f"Local ISO ({w11_iso.name})",
                }
        except Exception as exc:
            LOG.warning("Win11 SK sync failed: %s", exc)
            for wid in ("win11-24h2-pro-sk", "win11-24h2-home-sk"):
                if want(wid):
                    results[wid] = {"id": wid, "available": False, "note": str(exc)}

    # 2) Windows 11 Enterprise LTSC 2024 SK (already present in /srv/deploy/wim/win11-ltsc-2024/)
    if want("win11-ltsc-2024"):
        rel_ltsc = "wim/win11-ltsc-2024/install.wim"
        ltsc_wim = deploy_root / rel_ltsc
        if ltsc_wim.is_file():
            editions = extract_wim_editions(ltsc_wim)
            prev_f = (prev_items.get("win11-ltsc-2024") or {}).get("files")
            fmeta = _record_file_meta(deploy_root, rel_ltsc, prev_f)
            idx, lbl = match_edition_index(editions, "LTSC", 1)
            results["win11-ltsc-2024"] = {
                "id": "win11-ltsc-2024",
                "available": True,
                "wim_path": rel_ltsc,
                "wim_index": idx,
                "edition_name": lbl,
                "build": editions[0].get("build", "") if editions else "",
                "size_bytes": fmeta["size_bytes"],
                "sha256": fmeta["sha256"],
                "files": {rel_ltsc: fmeta},
                "source": "Lokálny ZFS (wim/win11-ltsc-2024/install.wim)",
            }
        else:
            results["win11-ltsc-2024"] = {"id": "win11-ltsc-2024", "available": False, "note": "Missing wim/win11-ltsc-2024/install.wim"}

    # 3) Windows 10 22H2 SK (multi-edition single WIM/ESD under /srv/deploy/wim/win10-sk/)
    if want("win10-22h2-pro-sk") or want("win10-22h2-home-sk"):
        w10_dir = deploy_root / "wim" / "win10-sk"
        w10_iso = iso_dir / "sk-sk_windows_10_consumer_editions_version_22h2_updated_oct_2024_x64_dvd_d0cfb2e9.iso"
        existing = next((w10_dir / fn for fn in ("install.wim", "install.esd") if (w10_dir / fn).is_file()), None)
        try:
            if existing is None:
                if not w10_iso.is_file():
                    raise FileNotFoundError(f"Missing ISO: {w10_iso}")
                LOG.info("Extracting Win10 SK install image from %s ...", w10_iso.name)

                def _ex_w10(mnt: Path) -> None:
                    src_img = find_ci(mnt, ["sources", "install.wim"]) or find_ci(mnt, ["sources", "install.esd"])
                    if not src_img:
                        raise FileNotFoundError("sources/install.wim or install.esd not found inside Win10 ISO")
                    ext = src_img.suffix.lower()
                    copy_readable(src_img, w10_dir / f"install{ext}")

                mount_iso_extract(w10_iso, _ex_w10)
                existing = next((w10_dir / fn for fn in ("install.wim", "install.esd") if (w10_dir / fn).is_file()), None)

            if existing is None:
                raise FileNotFoundError("Win10 SK install image extraction failed")

            rel_wim = f"wim/win10-sk/{existing.name}"
            editions = extract_wim_editions(existing)
            LOG.info("Win10 SK (%s) editions: %s", existing.name, editions)
            prev_f = (prev_items.get("win10-22h2-pro-sk") or {}).get("files")
            fmeta = _record_file_meta(deploy_root, rel_wim, prev_f)

            pro_idx, pro_lbl = match_edition_index(editions, "Windows 10 Pro", 6)
            home_idx, home_lbl = match_edition_index(editions, "Windows 10 Home", 1)
            build_str = next((e["build"] for e in editions if e.get("build")), "")

            if want("win10-22h2-pro-sk"):
                results["win10-22h2-pro-sk"] = {
                    "id": "win10-22h2-pro-sk",
                    "available": True,
                    "wim_path": rel_wim,
                    "wim_index": pro_idx,
                    "edition_name": pro_lbl,
                    "build": build_str,
                    "size_bytes": fmeta["size_bytes"],
                    "sha256": fmeta["sha256"],
                    "files": {rel_wim: fmeta},
                    "source": f"Local ISO ({w10_iso.name})",
                }
            if want("win10-22h2-home-sk"):
                results["win10-22h2-home-sk"] = {
                    "id": "win10-22h2-home-sk",
                    "available": True,
                    "wim_path": rel_wim,
                    "wim_index": home_idx,
                    "edition_name": home_lbl,
                    "build": build_str,
                    "size_bytes": fmeta["size_bytes"],
                    "sha256": fmeta["sha256"],
                    "files": {rel_wim: fmeta},
                    "source": f"Local ISO ({w10_iso.name})",
                }
        except Exception as exc:
            LOG.warning("Win10 SK sync failed: %s", exc)
            for wid in ("win10-22h2-pro-sk", "win10-22h2-home-sk"):
                if want(wid):
                    results[wid] = {"id": wid, "available": False, "note": str(exc)}

    # 4) Windows 10 Enterprise LTSC 2021 (only if ISO already exists on Synology; never download from web)
    if want("win10-ltsc-2021"):
        w10_ltsc_dir = deploy_root / "wim" / "win10-ltsc-2021"
        existing = next((w10_ltsc_dir / fn for fn in ("install.wim", "install.esd") if (w10_ltsc_dir / fn).is_file()), None)
        if existing is None and iso_dir.is_dir():
            cand_iso = next(
                (p for p in sorted(iso_dir.iterdir()) if p.is_file() and "windows_10" in p.name.lower() and "ltsc" in p.name.lower() and p.suffix.lower() == ".iso"),
                None,
            )
            if cand_iso:
                def _ex_w10_ltsc(mnt: Path) -> None:
                    src_img = find_ci(mnt, ["sources", "install.wim"]) or find_ci(mnt, ["sources", "install.esd"])
                    if src_img:
                        copy_readable(src_img, w10_ltsc_dir / f"install{src_img.suffix.lower()}")
                mount_iso_extract(cand_iso, _ex_w10_ltsc)
                existing = next((w10_ltsc_dir / fn for fn in ("install.wim", "install.esd") if (w10_ltsc_dir / fn).is_file()), None)

        if existing is not None:
            rel_wim = f"wim/win10-ltsc-2021/{existing.name}"
            fmeta = _record_file_meta(deploy_root, rel_wim, (prev_items.get("win10-ltsc-2021") or {}).get("files"))
            editions = extract_wim_editions(existing)
            idx, lbl = match_edition_index(editions, "LTSC", 1)
            results["win10-ltsc-2021"] = {
                "id": "win10-ltsc-2021",
                "available": True,
                "wim_path": rel_wim,
                "wim_index": idx,
                "edition_name": lbl,
                "size_bytes": fmeta["size_bytes"],
                "sha256": fmeta["sha256"],
                "files": {rel_wim: fmeta},
                "source": "Local ISO",
            }
        else:
            results["win10-ltsc-2021"] = {
                "id": "win10-ltsc-2021",
                "available": False,
                "size_bytes": 0,
                "sha256": "",
                "source": "Local ISO (missing)",
                "note": "Place Windows 10 LTSC ISO into dropzone or import via Web Cockpit.",
            }

    return results


def sync_tools(
    deploy_root: Path,
    iso_dir: Path,
    tmp_root: Path,
    prev_items: dict[str, Any],
    only: set[str] | None,
    deadline_ts: float,
) -> dict[str, dict[str, Any]]:
    results: dict[str, dict[str, Any]] = {}

    def want(item_id: str) -> bool:
        return only is None or item_id in only

    def remaining() -> float:
        return deadline_ts - time.monotonic()

    # 1) Hiren's BootCD PE x64 (local Synology ISO)
    if want("hirens-bootcd-pe"):
        hbcd_dir = deploy_root / "tools" / "hirens-bootcd-pe"
        hbcd_iso = iso_dir / "HBCD_PE_x64 (1).iso"
        if not hbcd_iso.is_file():
            hbcd_iso = iso_dir / "HBCD_PE_x64.iso"
        try:
            if not ((hbcd_dir / "boot.wim").is_file() and (hbcd_dir / "bcd").is_file() and (hbcd_dir / "boot.sdi").is_file()):
                if not hbcd_iso.is_file():
                    raise FileNotFoundError(f"Missing ISO: {hbcd_iso}")
                LOG.info("Extracting Hiren's BootCD PE from %s ...", hbcd_iso.name)

                def _ex_hbcd(mnt: Path) -> None:
                    bwim = find_ci(mnt, ["sources", "boot.wim"])
                    bcd_efi = find_ci(mnt, ["efi", "microsoft", "boot", "bcd"])
                    bcd_bios = find_ci(mnt, ["boot", "bcd"])
                    sdi = find_ci(mnt, ["boot", "boot.sdi"])
                    if not bwim or not (bcd_efi or bcd_bios) or not sdi:
                        raise FileNotFoundError("Required boot.wim/BCD/boot.sdi missing in HBCD ISO")
                    copy_readable(bwim, hbcd_dir / "boot.wim")
                    copy_readable(bcd_efi or bcd_bios, hbcd_dir / "bcd")  # type: ignore[arg-type]
                    if bcd_bios:
                        copy_readable(bcd_bios, hbcd_dir / "bcd_bios")
                    copy_readable(sdi, hbcd_dir / "boot.sdi")

                mount_iso_extract(hbcd_iso, _ex_hbcd)

            prev_f = (prev_items.get("hirens-bootcd-pe") or {}).get("files")
            files_meta = {
                "tools/hirens-bootcd-pe/boot.wim": _record_file_meta(deploy_root, "tools/hirens-bootcd-pe/boot.wim", prev_f),
                "tools/hirens-bootcd-pe/bcd": _record_file_meta(deploy_root, "tools/hirens-bootcd-pe/bcd", prev_f),
                "tools/hirens-bootcd-pe/boot.sdi": _record_file_meta(deploy_root, "tools/hirens-bootcd-pe/boot.sdi", prev_f),
            }
            if (hbcd_dir / "bcd_bios").is_file():
                files_meta["tools/hirens-bootcd-pe/bcd_bios"] = _record_file_meta(deploy_root, "tools/hirens-bootcd-pe/bcd_bios", prev_f)
            total_sz = sum(v["size_bytes"] for v in files_meta.values())
            results["hirens-bootcd-pe"] = {
                "id": "hirens-bootcd-pe",
                "available": True,
                "size_bytes": total_sz,
                "sha256": files_meta["tools/hirens-bootcd-pe/boot.wim"]["sha256"],
                "files": files_meta,
                "source": f"Local ISO ({hbcd_iso.name})",
            }
        except Exception as exc:
            LOG.warning("Hiren's PE sync failed: %s", exc)
            results["hirens-bootcd-pe"] = {"id": "hirens-bootcd-pe", "available": False, "note": str(exc)}

    # 2) MemTest86+ (small ~300 KB zip from memtest.org)
    if want("memtest86plus"):
        mt_dir = deploy_root / "tools" / "memtest86plus"
        try:
            if not ((mt_dir / "memtest64.efi").is_file() and (mt_dir / "memtest64.bin").is_file()):
                dl_url = ""
                try:
                    page = http_get_text("https://www.memtest.org/", timeout=15)
                    m_bin = re.search(r'href="(/download/[^"]*mt86plus_[^"]*\.binaries\.zip)"', page)
                    if m_bin:
                        dl_url = "https://www.memtest.org" + m_bin.group(1)
                except Exception:
                    pass
                if not dl_url:
                    rel = http_get_json("https://api.github.com/repos/memtest86plus/memtest86plus/releases/latest")
                    bin_zip = next((a for a in rel.get("assets", []) if "binaries.zip" in str(a.get("name", ""))), None)
                    if bin_zip:
                        dl_url = bin_zip["browser_download_url"]
                if not dl_url:
                    raise RuntimeError("Could not locate memtest86plus binaries.zip")

                zpath = tmp_root / "mt_bin.zip"
                try:
                    curl_download(dl_url, zpath, max_time=120)
                    mt_dir.mkdir(parents=True, exist_ok=True)
                    with zipfile.ZipFile(zpath) as zf:
                        names = zf.namelist()
                        efi_name = next((n for n in names if n.endswith("64.efi")), None)
                        bin_name = next((n for n in names if n.endswith("64.bin")), None)
                        uni_name = next((n for n in names if n.endswith("_x86_64") and "unsigned" not in n), None)
                        if efi_name:
                            (mt_dir / "memtest64.efi").write_bytes(zf.read(efi_name))
                            os.chmod(mt_dir / "memtest64.efi", 0o644)
                        if bin_name:
                            (mt_dir / "memtest64.bin").write_bytes(zf.read(bin_name))
                            os.chmod(mt_dir / "memtest64.bin", 0o644)
                        if uni_name and not (mt_dir / "memtest64.efi").is_file():
                            raw_uni = zf.read(uni_name)
                            (mt_dir / "memtest64.efi").write_bytes(raw_uni)
                            os.chmod(mt_dir / "memtest64.efi", 0o644)
                            if not (mt_dir / "memtest64.bin").is_file():
                                (mt_dir / "memtest64.bin").write_bytes(raw_uni)
                                os.chmod(mt_dir / "memtest64.bin", 0o644)
                finally:
                    zpath.unlink(missing_ok=True)

            prev_f = (prev_items.get("memtest86plus") or {}).get("files")
            files_meta = {
                "tools/memtest86plus/memtest64.efi": _record_file_meta(deploy_root, "tools/memtest86plus/memtest64.efi", prev_f),
            }
            if (mt_dir / "memtest64.bin").is_file():
                files_meta["tools/memtest86plus/memtest64.bin"] = _record_file_meta(deploy_root, "tools/memtest86plus/memtest64.bin", prev_f)
            results["memtest86plus"] = {
                "id": "memtest86plus",
                "available": True,
                "size_bytes": sum(v["size_bytes"] for v in files_meta.values()),
                "sha256": files_meta["tools/memtest86plus/memtest64.efi"]["sha256"],
                "files": files_meta,
                "source": "Internet (memtest.org)",
            }
        except Exception as exc:
            LOG.warning("MemTest86+ sync failed: %s", exc)
            results["memtest86plus"] = {"id": "memtest86plus", "available": False, "note": str(exc)}

    # 3) ShredOS nwipe x64 (~40-60 MB ISO -> single kernel binary)
    if want("shredos-nwipe"):
        shred_dir = deploy_root / "tools" / "shredos-nwipe"
        try:
            if not (shred_dir / "shredos").is_file():
                if remaining() < 30:
                    raise TimeoutError("Time budget too low for ShredOS")
                rel = http_get_json("https://api.github.com/repos/PartialVolume/shredos.x86_64/releases/latest")
                iso_asset = next(
                    (a for a in rel.get("assets", []) if str(a.get("name", "")).endswith(".iso") and "x86-64" in str(a.get("name", ""))),
                    None,
                )
                if not iso_asset:
                    raise RuntimeError("No x86-64 ISO asset found in shredos release")
                tmp_shred = tmp_root / "shredos.iso"
                try:
                    curl_download(iso_asset["browser_download_url"], tmp_shred, max_time=min(180, int(remaining())))

                    def _ex_shred(mnt: Path) -> None:
                        kern = find_ci(mnt, ["boot", "shredos"]) or find_ci(mnt, ["boot", "bzImage"])
                        if not kern:
                            raise FileNotFoundError("ShredOS kernel not found inside ISO")
                        copy_readable(kern, shred_dir / "shredos")

                    mount_iso_extract(tmp_shred, _ex_shred)
                finally:
                    tmp_shred.unlink(missing_ok=True)

            prev_f = (prev_items.get("shredos-nwipe") or {}).get("files")
            fmeta = _record_file_meta(deploy_root, "tools/shredos-nwipe/shredos", prev_f)
            results["shredos-nwipe"] = {
                "id": "shredos-nwipe",
                "available": True,
                "size_bytes": fmeta["size_bytes"],
                "sha256": fmeta["sha256"],
                "files": {"tools/shredos-nwipe/shredos": fmeta},
                "source": "Internet (GitHub PartialVolume/shredos.x86_64)",
            }
        except Exception as exc:
            LOG.warning("ShredOS sync failed: %s", exc)
            results["shredos-nwipe"] = {"id": "shredos-nwipe", "available": False, "note": str(exc)}

    # 4) GParted Live & 5) Clonezilla Live (~400-500 MB ISOs -> vmlinuz, initrd.img, filesystem.squashfs)
    for item_id, mirror_dir, prefix, sf_proj in (
        ("gparted-live", "https://free.nchc.org.tw/gparted-live/stable/", "gparted-live-", "gparted/files/gparted-live-stable"),
        ("clonezilla-live", "https://free.nchc.org.tw/clonezilla-live/stable/", "clonezilla-live-", "clonezilla/files/clonezilla_live_stable"),
    ):
        if not want(item_id):
            continue
        t_dir = deploy_root / "tools" / item_id
        try:
            if not ((t_dir / "vmlinuz").is_file() and (t_dir / "initrd.img").is_file() and (t_dir / "filesystem.squashfs").is_file()):
                if remaining() < 45:
                    raise TimeoutError(f"Time budget too low for {item_id}")
                iso_url = f"https://sourceforge.net/projects/{sf_proj}/latest/download"
                try:
                    html = http_get_text(mirror_dir, timeout=15)
                    m_iso = re.search(rf'href="({re.escape(prefix)}[0-9a-z.\-]+-amd64\.iso)"', html)
                    if m_iso:
                        iso_url = mirror_dir + m_iso.group(1)
                except Exception:
                    pass
                tmp_iso = tmp_root / f"{item_id}.iso"
                try:
                    curl_download(iso_url, tmp_iso, max_time=min(240, int(remaining())))

                    def _ex_live(mnt: Path, out_d: Path = t_dir) -> None:
                        ld = mnt / "live"
                        copy_readable(ld / "vmlinuz", out_d / "vmlinuz")
                        copy_readable(ld / "initrd.img", out_d / "initrd.img")
                        copy_readable(ld / "filesystem.squashfs", out_d / "filesystem.squashfs")

                    mount_iso_extract(tmp_iso, _ex_live)
                finally:
                    tmp_iso.unlink(missing_ok=True)

            prev_f = (prev_items.get(item_id) or {}).get("files")
            files_meta = {
                f"tools/{item_id}/vmlinuz": _record_file_meta(deploy_root, f"tools/{item_id}/vmlinuz", prev_f),
                f"tools/{item_id}/initrd.img": _record_file_meta(deploy_root, f"tools/{item_id}/initrd.img", prev_f),
                f"tools/{item_id}/filesystem.squashfs": _record_file_meta(deploy_root, f"tools/{item_id}/filesystem.squashfs", prev_f),
            }
            results[item_id] = {
                "id": item_id,
                "available": True,
                "size_bytes": sum(v["size_bytes"] for v in files_meta.values()),
                "sha256": files_meta[f"tools/{item_id}/filesystem.squashfs"]["sha256"],
                "files": files_meta,
                "source": "Internet (SourceForge / NCHC Mirror)",
            }
        except Exception as exc:
            LOG.warning("%s sync failed: %s", item_id, exc)
            results[item_id] = {"id": item_id, "available": False, "note": str(exc)}

    # 6) SystemRescue (~900 MB ISO -> sysresccd/)
    if want("systemrescue"):
        sysr_dir = deploy_root / "tools" / "systemrescue"
        k_rel = "tools/systemrescue/sysresccd/boot/x86_64/vmlinuz"
        i_rel = "tools/systemrescue/sysresccd/boot/x86_64/sysresccd.img"
        s_rel = "tools/systemrescue/sysresccd/x86_64/airootfs.sfs"
        try:
            if not ((deploy_root / k_rel).is_file() and (deploy_root / i_rel).is_file() and (deploy_root / s_rel).is_file()):
                if remaining() < 45:
                    raise TimeoutError("Time budget too low for SystemRescue")
                sr_url = "https://sourceforge.net/projects/systemrescuecd/files/latest/download"
                try:
                    dl_page = http_get_text("https://www.system-rescue.org/Download/", timeout=15)
                    m_sr = re.search(r'(https://fastly-cdn\.system-rescue\.org/releases/[0-9.]+/systemrescue-[0-9.]+-amd64\.iso)', dl_page)
                    if m_sr:
                        sr_url = m_sr.group(1)
                except Exception:
                    pass
                tmp_sr = tmp_root / "systemrescue.iso"
                try:
                    curl_download(sr_url, tmp_sr, max_time=min(240, int(remaining())))

                    def _ex_sr(mnt: Path) -> None:
                        src_tree = mnt / "sysresccd"
                        dst_tree = sysr_dir / "sysresccd"
                        if dst_tree.exists():
                            shutil.rmtree(dst_tree)
                        shutil.copytree(src_tree, dst_tree)

                    mount_iso_extract(tmp_sr, _ex_sr)
                finally:
                    tmp_sr.unlink(missing_ok=True)

            prev_f = (prev_items.get("systemrescue") or {}).get("files")
            files_meta = {
                k_rel: _record_file_meta(deploy_root, k_rel, prev_f),
                i_rel: _record_file_meta(deploy_root, i_rel, prev_f),
                s_rel: _record_file_meta(deploy_root, s_rel, prev_f),
            }
            results["systemrescue"] = {
                "id": "systemrescue",
                "available": True,
                "size_bytes": sum(v["size_bytes"] for v in files_meta.values()),
                "sha256": files_meta[s_rel]["sha256"],
                "files": files_meta,
                "source": "Internet (system-rescue.org Fastly CDN)",
            }
        except Exception as exc:
            LOG.warning("SystemRescue sync failed: %s", exc)
            results["systemrescue"] = {"id": "systemrescue", "available": False, "note": str(exc)}

    return results


def sync_linux(
    deploy_root: Path,
    tmp_root: Path,
    prev_items: dict[str, Any],
    only: set[str] | None,
    deadline_ts: float,
) -> dict[str, dict[str, Any]]:
    results: dict[str, dict[str, Any]] = {}

    def want(item_id: str) -> bool:
        return only is None or item_id in only

    def remaining() -> float:
        return deadline_ts - time.monotonic()

    # 1) Debian 12 Netinst (Bookworm) — tiny (~60 MB total), reliable
    if want("debian-12-netinst"):
        deb_dir = deploy_root / "linux" / "debian-12-netinst"
        k_rel = "linux/debian-12-netinst/linux"
        i_rel = "linux/debian-12-netinst/initrd.gz"
        try:
            nb_base = "https://deb.debian.org/debian/dists/bookworm/main/installer-amd64/current/images/netboot/debian-installer/amd64/"
            if not (deb_dir / "linux").is_file():
                curl_download(nb_base + "linux", deb_dir / "linux", max_time=120)
            if not (deb_dir / "initrd.gz").is_file():
                curl_download(nb_base + "initrd.gz", deb_dir / "initrd.gz", max_time=120)

            prev_f = (prev_items.get("debian-12-netinst") or {}).get("files")
            files_meta = {
                k_rel: _record_file_meta(deploy_root, k_rel, prev_f),
                i_rel: _record_file_meta(deploy_root, i_rel, prev_f),
            }
            results["debian-12-netinst"] = {
                "id": "debian-12-netinst",
                "available": True,
                "size_bytes": sum(v["size_bytes"] for v in files_meta.values()),
                "sha256": files_meta[i_rel]["sha256"],
                "files": files_meta,
                "source": "Internet (deb.debian.org Bookworm Netboot)",
            }
        except Exception as exc:
            LOG.warning("Debian 12 Netinst sync failed: %s", exc)
            results["debian-12-netinst"] = {"id": "debian-12-netinst", "available": False, "note": str(exc)}

    # 2) Linux Mint 22.x Cinnamon (~2.9 GB ISO -> casper/vmlinuz, casper/initrd.lz, plus live.iso for casper_iso_url)
    if want("linux-mint-cinnamon"):
        mint_dir = deploy_root / "linux" / "linux-mint-cinnamon"
        k_rel = "linux/linux-mint-cinnamon/vmlinuz"
        i_rel = "linux/linux-mint-cinnamon/initrd.lz"
        iso_rel = "linux/linux-mint-cinnamon/live.iso"
        try:
            if not ((deploy_root / k_rel).is_file() and (deploy_root / i_rel).is_file() and (deploy_root / iso_rel).is_file()):
                if remaining() < 90:
                    raise TimeoutError("Time budget too low for Linux Mint (~2.9 GB download)")
                chosen_url = ""
                chosen_ver = "22"
                for mirror_root in (
                    "https://mirror.karneval.cz/pub/linux/linuxmint/iso/stable/",
                    "https://mirrors.kernel.org/linuxmint/stable/",
                ):
                    try:
                        idx_html = http_get_text(mirror_root, timeout=15)
                        vers = sorted(
                            set(re.findall(r'href="(22(?:\.[0-9]+)?)/"', idx_html)),
                            key=lambda s: [int(p) for p in s.split(".")],
                            reverse=True,
                        )
                        if not vers:
                            continue
                        chosen_ver = vers[0]
                        sub_url = f"{mirror_root}{chosen_ver}/"
                        sub_html = http_get_text(sub_url, timeout=15)
                        m_iso = re.search(r'href="(linuxmint-[0-9.]+-cinnamon-64bit\.iso)"', sub_html)
                        if m_iso:
                            chosen_url = sub_url + m_iso.group(1)
                            break
                    except Exception:
                        continue
                if not chosen_url:
                    raise RuntimeError("Could not locate Linux Mint 22.x Cinnamon ISO on mirrors")

                tmp_mint = tmp_root / "linuxmint.iso"
                try:
                    curl_download(chosen_url, tmp_mint, max_time=min(600, max(180, int(remaining() - 20))))

                    def _ex_mint(mnt: Path) -> None:
                        casp = find_ci(mnt, ["casper"])
                        if not casp:
                            raise FileNotFoundError("casper/ directory missing in Linux Mint ISO")
                        kern = find_ci(casp, ["vmlinuz"])
                        ini = find_ci(casp, ["initrd.lz"]) or find_ci(casp, ["initrd"])
                        if not kern or not ini:
                            raise FileNotFoundError("casper/vmlinuz or initrd.lz missing in Linux Mint ISO")
                        copy_readable(kern, deploy_root / k_rel)
                        copy_readable(ini, deploy_root / i_rel)

                    extract_iso_with_7z(tmp_mint, _ex_mint, include_patterns=["casper/vmlinuz*", "casper/initrd*"])
                    mint_dir.mkdir(parents=True, exist_ok=True)
                    os.chmod(tmp_mint, 0o644)
                    tmp_mint.replace(deploy_root / iso_rel)
                    (mint_dir / "version.txt").write_text(chosen_ver, encoding="utf-8")
                finally:
                    tmp_mint.unlink(missing_ok=True)

            ver_txt = (mint_dir / "version.txt").read_text(encoding="utf-8").strip() if (mint_dir / "version.txt").is_file() else "22"
            prev_f = (prev_items.get("linux-mint-cinnamon") or {}).get("files")
            files_meta = {
                k_rel: _record_file_meta(deploy_root, k_rel, prev_f),
                i_rel: _record_file_meta(deploy_root, i_rel, prev_f),
                iso_rel: _record_file_meta(deploy_root, iso_rel, prev_f),
            }
            results["linux-mint-cinnamon"] = {
                "id": "linux-mint-cinnamon",
                "available": True,
                "name": f"Linux Mint {ver_txt} Cinnamon (x64)",
                "version": ver_txt,
                "size_bytes": sum(v["size_bytes"] for v in files_meta.values()),
                "sha256": files_meta[iso_rel]["sha256"],
                "files": files_meta,
                "source": "Internet (Linux Mint Mirror)",
            }
        except Exception as exc:
            LOG.warning("Linux Mint sync warning: %s", exc)
            results["linux-mint-cinnamon"] = {"id": "linux-mint-cinnamon", "available": False, "note": str(exc)}

    # 3) Ubuntu 24.04 LTS Desktop (~5.9 GB ISO with multi-layer minimal.standard.live.squashfs)
    if want("ubuntu-2404-lts"):
        ub_dir = deploy_root / "linux" / "ubuntu-2404-lts"
        k_rel = "linux/ubuntu-2404-lts/vmlinuz"
        i_rel = "linux/ubuntu-2404-lts/initrd"
        s_rel = "linux/ubuntu-2404-lts/filesystem.squashfs"
        if (deploy_root / k_rel).is_file() and (deploy_root / i_rel).is_file() and (deploy_root / s_rel).is_file():
            prev_f = (prev_items.get("ubuntu-2404-lts") or {}).get("files")
            files_meta = {
                k_rel: _record_file_meta(deploy_root, k_rel, prev_f),
                i_rel: _record_file_meta(deploy_root, i_rel, prev_f),
                s_rel: _record_file_meta(deploy_root, s_rel, prev_f),
            }
            results["ubuntu-2404-lts"] = {
                "id": "ubuntu-2404-lts",
                "available": True,
                "size_bytes": sum(v["size_bytes"] for v in files_meta.values()),
                "sha256": files_meta[s_rel]["sha256"],
                "files": files_meta,
                "source": "Internet (releases.ubuntu.com)",
            }
        else:
            results["ubuntu-2404-lts"] = {
                "id": "ubuntu-2404-lts",
                "available": False,
                "size_bytes": 0,
                "sha256": "",
                "source": "Internet (releases.ubuntu.com)",
                "note": "Ubuntu 24.04 Desktop ISO (~5.9 GB) pouziva multi-layer squashfs (minimal.standard.live.squashfs) nekompatibilny s priamym HTTP fetch= bez celeho ISO; odlozene pre usporu miesta/casu.",
            }

    return results


FREE_TOOL_IDS = {
    "memtest86plus",
    "shredos-nwipe",
    "gparted-live",
    "clonezilla-live",
    "systemrescue",
    "debian-12-netinst",
}


def main() -> None:
    ap = argparse.ArgumentParser(description="Sync MAREL Deploy Multi-OS & Tools Catalog")
    ap.add_argument("--deploy-root", default="/srv/deploy", help="Path to MAREL data directory (default /srv/deploy)")
    ap.add_argument("--iso-dir", default="/srv/deploy/dropzone", help="Local ISO dropzone directory")
    ap.add_argument("--only", action="append", help="Sync only specified OS/Tool ID(s)")
    ap.add_argument("--free-only", action="store_true", help="Sync only free open-source IT Tools & Debian Netinst")
    ap.add_argument("--time-budget", type=int, default=600, help="Soft time budget in seconds for downloads")
    args = ap.parse_args()

    deploy_root = Path(args.deploy_root)
    iso_dir = Path(args.iso_dir)
    manifest_path = deploy_root / "os_catalog_manifest.json"
    only_set: set[str] | None = set(args.only) if args.only else None
    if args.free_only:
        only_set = (only_set & FREE_TOOL_IDS) if only_set is not None else set(FREE_TOOL_IDS)
    deadline_ts = time.monotonic() + max(60, args.time_budget)

    prev_manifest: dict[str, Any] = {}
    if manifest_path.is_file():
        try:
            prev_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            prev_manifest = {}
    prev_items = dict(prev_manifest.get("items") or {})

    tmp_root = deploy_root / ".tmp_sync"
    tmp_root.mkdir(parents=True, exist_ok=True)
    try:
        win_res = {} if args.free_only else sync_windows(deploy_root, iso_dir, prev_items, only_set)
        tools_res = sync_tools(deploy_root, iso_dir, tmp_root, prev_items, only_set, deadline_ts)
        linux_res = sync_linux(deploy_root, tmp_root, prev_items, only_set, deadline_ts)
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

    merged_items = dict(prev_items)
    merged_items.update(win_res)
    merged_items.update(linux_res)
    merged_items.update(tools_res)

    for sub in ("wim", "linux", "tools"):
        sub_dir = deploy_root / sub
        if sub_dir.is_dir():
            for root_d, _dirs, files in os.walk(sub_dir):
                os.chmod(root_d, 0o755)
                for fn in files:
                    p = os.path.join(root_d, fn)
                    if not os.path.islink(p):
                        os.chmod(p, 0o644)

    out_manifest = {
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "items": merged_items,
    }
    manifest_path.write_text(json.dumps(out_manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.chmod(manifest_path, 0o644)

    avail_count = sum(1 for v in merged_items.values() if v.get("available"))
    LOG.info("Phase 3C sync complete: %d/%d items available -> %s", avail_count, len(merged_items), manifest_path)


if __name__ == "__main__":
    main()
