#!/usr/bin/env python3
"""Idempotent SHA-256 local application cache & ODT sync for MAREL Deploy."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
LOG = logging.getLogger("sync_app_cache")

USER_AGENT = "MAREL-Deploy-CacheSync/1.0 (+https://github.com/fortezh/marel-deploy-public)"

ODT_DOWNLOAD_PAGE = "https://www.microsoft.com/en-us/download/details.aspx?id=49117"

ODT_CONFIGURATION_SK_XML = """<Configuration>
  <Add OfficeClientEdition="64" Channel="Current">
    <Product ID="O365ProPlusRetail">
      <Language ID="sk-sk" />
      <ExcludeApp ID="Access" />
      <ExcludeApp ID="Bing" />
      <ExcludeApp ID="Groove" />
      <ExcludeApp ID="Lync" />
      <ExcludeApp ID="OneDrive" />
      <ExcludeApp ID="OneNote" />
      <ExcludeApp ID="Publisher" />
      <ExcludeApp ID="Teams" />
    </Product>
  </Add>
  <Property Name="SharedComputerLicensing" Value="0" />
  <Property Name="FORCEAPPSHUTDOWN" Value="TRUE" />
  <Property Name="DeviceBasedLicensing" Value="0" />
  <Property Name="SCLCacheOverride" Value="0" />
  <Updates Enabled="TRUE" />
  <RemoveMSI />
  <Display Level="None" AcceptEULA="TRUE" />
</Configuration>
"""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest().lower()


def http_get_text(url: str, timeout: int = 20) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def http_get_json(url: str, timeout: int = 20) -> Any:
    return json.loads(http_get_text(url, timeout=timeout))


def download_file(url: str, dest: Path, timeout: int = 45) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    if part.exists():
        part.unlink()
    cmd = [
        "curl",
        "-fsSL",
        "--retry",
        "2",
        "--connect-timeout",
        "15",
        "--max-time",
        str(timeout),
        "-A",
        USER_AGENT,
        "-o",
        str(part),
        url,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0 or not part.is_file() or part.stat().st_size < 1024:
        err = (proc.stderr or proc.stdout or "").strip()
        if part.exists():
            part.unlink()
        raise RuntimeError(f"curl failed (rc={proc.returncode}): {err[:200]}")
    os.chmod(part, 0o644)
    part.replace(dest)


def resolve_github_asset(repo: str, pattern: str, timeout: int = 20) -> tuple[str, str]:
    api_url = f"https://api.github.com/repos/{repo}/releases/latest"
    rel = http_get_json(api_url, timeout=timeout)
    rx = re.compile(pattern, re.IGNORECASE)
    for asset in rel.get("assets", []):
        name = str(asset.get("name") or "")
        if rx.search(name):
            return str(asset["browser_download_url"]), name
    raise RuntimeError(f"No GitHub release asset matching {pattern!r} in {repo}")


def resolve_special_url(resolver: str, timeout: int = 20) -> tuple[str, str]:
    if resolver == "libreoffice_latest":
        base = "https://download.documentfoundation.org/libreoffice/stable/"
        html = http_get_text(base, timeout=timeout)
        vers = sorted(
            set(re.findall(r'href="([0-9]+\.[0-9]+\.[0-9]+)/"', html)),
            key=lambda s: [int(x) for x in s.split(".")],
            reverse=True,
        )
        if not vers:
            raise RuntimeError("No LibreOffice stable versions found")
        ver = vers[0]
        fname = f"LibreOffice_{ver}_Win_x86-64.msi"
        return f"{base}{ver}/win/x86_64/{fname}", fname

    if resolver == "vlc_latest":
        base = "https://get.videolan.org/vlc/last/win64/"
        html = http_get_text(base, timeout=timeout)
        m = re.search(r'href="(vlc-[0-9.]+-win64\.exe)"', html)
        if not m:
            raise RuntimeError("No VLC win64 installer link found")
        fname = m.group(1)
        return base + fname, fname

    if resolver == "everything_latest":
        html = http_get_text("https://www.voidtools.com/downloads/", timeout=timeout)
        m = re.search(r'href="(/Everything-[0-9.]+(?:[a-z0-9]+)?\.x64-Setup\.exe)"', html)
        if not m:
            raise RuntimeError("No Everything x64 Setup link found")
        rel_path = m.group(1)
        return "https://www.voidtools.com" + rel_path, Path(rel_path).name

    if resolver == "pdf24_latest":
        try:
            html_versions = http_get_text("https://creator.pdf24.org/listVersions.php", timeout=timeout)
            vers = sorted(
                set(re.findall(r"pdf24-creator-([0-9]+\.[0-9]+\.[0-9]+)-x64\.msi", html_versions)),
                key=lambda s: [int(x) for x in s.split(".")],
                reverse=True,
            )
            if vers:
                ver = vers[0]
                fname = f"pdf24-creator-{ver}-x64.msi"
                return f"https://download.pdf24.org/{fname}", fname
        except Exception as exc:
            LOG.warning("PDF24 listVersions lookup failed, trying fallback page: %s", exc)
        html = http_get_text("https://tools.pdf24.org/en/creator", timeout=timeout)
        m = re.search(r'(https://[^"\']+pdf24-creator-[0-9.]+-x64\.msi)', html)
        if not m:
            raise RuntimeError("No PDF24 Creator x64 MSI link found")
        url = m.group(1)
        return url, Path(url).name

    if resolver == "crystaldiskinfo_latest":
        proc = subprocess.run(
            [
                "curl",
                "-fsSI",
                "--max-time",
                str(timeout),
                "-A",
                USER_AGENT,
                "https://crystalmark.info/redirect.php?product=CrystalDiskInfoInstaller",
            ],
            capture_output=True,
            text=True,
        )
        loc = ""
        for line in proc.stdout.splitlines():
            if line.lower().startswith("location:"):
                loc = line.split(":", 1)[1].strip()
                break
        if not loc:
            raise RuntimeError(f"CrystalDiskInfo redirect Location not found (rc={proc.returncode})")
        parsed = urllib.parse.urlparse(loc)
        qs = urllib.parse.parse_qs(parsed.query)
        target_urls = qs.get("url") or []
        if not target_urls:
            raise RuntimeError(f"CrystalDiskInfo redirect missing url param: {loc}")
        sf_url = target_urls[0]
        sf_path = urllib.parse.urlparse(sf_url).path.rstrip("/")
        parts = [p for p in sf_path.split("/") if p]
        fname = parts[-2] if len(parts) >= 2 and parts[-1] == "download" else (parts[-1] if parts else "CrystalDiskInfo.exe")
        if not fname.lower().endswith(".exe"):
            fname = "CrystalDiskInfo.exe"
        return sf_url, fname

    raise RuntimeError(f"Unknown resolver: {resolver}")


def sync_odt(odt_dir: Path, timeout: int = 45, force: bool = False) -> dict[str, Any]:
    odt_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(odt_dir, 0o755)

    config_xml = odt_dir / "configuration-sk.xml"
    config_xml.write_text(ODT_CONFIGURATION_SK_XML, encoding="utf-8")
    os.chmod(config_xml, 0o644)

    setup_exe = odt_dir / "setup.exe"
    odt_bundle = odt_dir / "officedeploymenttool.exe"

    odt_status = "ready" if setup_exe.is_file() else "config_only"
    reason = ""

    if (not setup_exe.is_file() and not odt_bundle.is_file()) or force:
        try:
            page_html = http_get_text(ODT_DOWNLOAD_PAGE, timeout=20)
            m = re.search(
                r'(https://download\.microsoft\.com/download/[^"\'\s<>]*officedeploymenttool[^"\'\s<>]*\.exe)',
                page_html,
                re.IGNORECASE,
            )
            if not m:
                raise RuntimeError("Could not locate ODT exe URL on Microsoft download page")
            download_file(m.group(1), odt_bundle, timeout=timeout)

            # Try extracting setup.exe locally if 7z or cabextract is installed
            for tool, cmd_fn in (
                ("7z", lambda src, dst: ["7z", "e", "-y", f"-o{dst}", str(src), "setup.exe"]),
                ("cabextract", lambda src, dst: ["cabextract", "-d", str(dst), "-F", "setup.exe", str(src)]),
            ):
                if shutil.which(tool):
                    proc = subprocess.run(cmd_fn(odt_bundle, odt_dir), capture_output=True, text=True)
                    if proc.returncode == 0 and setup_exe.is_file():
                        os.chmod(setup_exe, 0o644)
                        break
        except Exception as exc:
            reason = str(exc)
            LOG.warning("ODT setup.exe download failed (keeping configuration-sk.xml): %s", exc)

    if setup_exe.is_file():
        odt_status = "ready"
        installer_file = "setup.exe"
        installer_sha = sha256_file(setup_exe)
        installer_size = setup_exe.stat().st_size
    elif odt_bundle.is_file():
        odt_status = "ready_sfx"
        installer_file = "officedeploymenttool.exe"
        installer_sha = sha256_file(odt_bundle)
        installer_size = odt_bundle.stat().st_size
    else:
        odt_status = "config_only"
        installer_file = ""
        installer_sha = ""
        installer_size = 0

    return {
        "status": odt_status,
        "config_file": "configuration-sk.xml",
        "config_sha256": sha256_file(config_xml),
        "installer_file": installer_file,
        "installer_sha256": installer_sha,
        "installer_size_bytes": installer_size,
        "reason": reason,
    }


def _find_cached_file(
    cache_dir: Path, app: dict[str, Any], prev_entry: dict[str, Any] | None = None
) -> Path | None:
    if prev_entry and prev_entry.get("cached"):
        prev_fname = str(prev_entry.get("filename") or "").strip()
        if prev_fname and (cache_dir / prev_fname).is_file() and (cache_dir / prev_fname).stat().st_size > 1024:
            return cache_dir / prev_fname
    fname = str(app.get("filename") or "").strip()
    if fname and (cache_dir / fname).is_file() and (cache_dir / fname).stat().st_size > 1024:
        return cache_dir / fname
    fb_fname = str(app.get("fallback_filename") or "").strip()
    if fb_fname and (cache_dir / fb_fname).is_file() and (cache_dir / fb_fname).stat().st_size > 1024:
        return cache_dir / fb_fname
    return None


def sync_apps(
    catalog_path: Path,
    data_dir: Path,
    cache_dir: Path,
    odt_dir: Path,
    core_only: bool = False,
    force: bool = False,
    timeout: int = 45,
) -> dict[str, Any]:
    raw_catalog = yaml.safe_load(catalog_path.read_text(encoding="utf-8")) or {}
    apps_list: list[dict[str, Any]] = raw_catalog.get("apps", [])

    cache_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(cache_dir, 0o755)

    existing_manifest: dict[str, Any] = {}
    manifest_path = cache_dir / "manifest.json"
    if manifest_path.is_file():
        try:
            existing_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            existing_manifest = {}

    odt_info = sync_odt(odt_dir=odt_dir, timeout=timeout, force=force)
    manifest_apps: dict[str, Any] = {}

    for app in apps_list:
        app_id = str(app["id"]).strip()
        install_source = str(app.get("install_source") or "local_cache")
        installer_type = str(app.get("installer_type") or "exe")
        silent_args = str(app.get("silent_args") or "")
        winget_id = str(app.get("winget_id") or "")
        is_core = bool(app.get("core", False))

        if install_source == "odt":
            manifest_apps[app_id] = {
                "filename": odt_info["installer_file"] or "configuration-sk.xml",
                "sha256": odt_info["installer_sha256"],
                "size_bytes": odt_info["installer_size_bytes"],
                "installer_type": "odt",
                "silent_args": silent_args,
                "winget_id": winget_id,
                "cached": odt_info["status"] in ("ready", "ready_sfx"),
                "status": "odt_ready" if odt_info["status"] in ("ready", "ready_sfx") else "odt_config_only",
                "reason": odt_info.get("reason", ""),
            }
            continue

        if install_source == "winget":
            manifest_apps[app_id] = {
                "filename": "",
                "sha256": "",
                "size_bytes": 0,
                "installer_type": installer_type,
                "silent_args": silent_args,
                "winget_id": winget_id,
                "cached": False,
                "status": "winget_only",
                "reason": "Configured as WinGet-only package",
            }
            continue

        # Local existing asset inside /srv/deploy (e.g. qemu-ga-x86_64.msi)
        local_rel = str(app.get("local_existing_path") or "").strip()
        if local_rel:
            src_local = data_dir / local_rel
            fname = str(app.get("filename") or src_local.name)
            dst_local = cache_dir / fname
            if src_local.is_file():
                if not dst_local.is_file() or force:
                    shutil.copyfile(src_local, dst_local)
                    os.chmod(dst_local, 0o644)
                manifest_apps[app_id] = {
                    "filename": fname,
                    "sha256": sha256_file(dst_local),
                    "size_bytes": dst_local.stat().st_size,
                    "installer_type": installer_type,
                    "silent_args": silent_args,
                    "winget_id": winget_id,
                    "cached": True,
                    "status": "cached",
                }
                continue

        # Check if already present on disk
        prev_entry = (existing_manifest.get("apps") or {}).get(app_id)
        cached_path = None if force else _find_cached_file(cache_dir, app, prev_entry)
        eff_installer_type = installer_type
        eff_silent_args = silent_args
        if cached_path is not None:
            if cached_path.name == app.get("fallback_filename"):
                eff_installer_type = str(app.get("fallback_installer_type") or installer_type)
                eff_silent_args = str(app.get("fallback_silent_args") or silent_args)
            LOG.info("Cache hit for %s: %s", app_id, cached_path.name)
            manifest_apps[app_id] = {
                "filename": cached_path.name,
                "sha256": sha256_file(cached_path),
                "size_bytes": cached_path.stat().st_size,
                "installer_type": eff_installer_type,
                "silent_args": eff_silent_args,
                "winget_id": winget_id,
                "extract_dir": app.get("extract_dir", ""),
                "post_extract_cmd": app.get("post_extract_cmd", ""),
                "cached": True,
                "status": "cached",
            }
            continue

        if core_only and not is_core:
            prev = (existing_manifest.get("apps") or {}).get(app_id)
            if prev and prev.get("cached") and (cache_dir / str(prev.get("filename", ""))).is_file():
                manifest_apps[app_id] = prev
            else:
                manifest_apps[app_id] = {
                    "filename": "",
                    "sha256": "",
                    "size_bytes": 0,
                    "installer_type": installer_type,
                    "silent_args": silent_args,
                    "winget_id": winget_id,
                    "cached": False,
                    "status": "winget_only",
                    "reason": "Deferred in --core-only mode",
                }
            continue

        # Attempt automated download
        target_url = str(app.get("download_url") or "").strip()
        target_fname = str(app.get("filename") or f"{app_id}.{installer_type}").strip()
        reason = ""

        try:
            if app.get("github_repo") and app.get("asset_regex"):
                target_url, resolved_name = resolve_github_asset(
                    str(app["github_repo"]), str(app["asset_regex"]), timeout=20
                )
                target_fname = resolved_name
                if resolved_name.lower().endswith(".msi"):
                    eff_installer_type = "msi"
                    if app_id == "rustdesk":
                        eff_silent_args = "/qn /norestart"
                elif resolved_name.lower().endswith(".exe"):
                    eff_installer_type = "exe"
            elif app.get("resolver"):
                target_url, target_fname = resolve_special_url(str(app["resolver"]), timeout=20)

            if not target_url:
                raise RuntimeError("No download URL resolved")

            dst_file = cache_dir / target_fname
            LOG.info("Downloading %s -> %s", app_id, dst_file.name)
            download_file(target_url, dst_file, timeout=timeout)
            manifest_apps[app_id] = {
                "filename": dst_file.name,
                "sha256": sha256_file(dst_file),
                "size_bytes": dst_file.stat().st_size,
                "installer_type": eff_installer_type,
                "silent_args": eff_silent_args,
                "winget_id": winget_id,
                "extract_dir": app.get("extract_dir", ""),
                "post_extract_cmd": app.get("post_extract_cmd", ""),
                "cached": True,
                "status": "cached",
            }
            continue
        except Exception as exc:
            reason = str(exc)
            LOG.warning("Primary download failed for %s: %s", app_id, reason)

        # Fallback URL (e.g. official vc_redist.x64.exe if GitHub AIO fails)
        fb_url = str(app.get("fallback_url") or "").strip()
        fb_fname = str(app.get("fallback_filename") or "").strip()
        if fb_url and fb_fname:
            try:
                dst_fb = cache_dir / fb_fname
                LOG.info("Trying fallback download for %s -> %s", app_id, fb_fname)
                download_file(fb_url, dst_fb, timeout=timeout)
                manifest_apps[app_id] = {
                    "filename": dst_fb.name,
                    "sha256": sha256_file(dst_fb),
                    "size_bytes": dst_fb.stat().st_size,
                    "installer_type": str(app.get("fallback_installer_type") or eff_installer_type),
                    "silent_args": str(app.get("fallback_silent_args") or eff_silent_args),
                    "winget_id": winget_id,
                    "cached": True,
                    "status": "cached",
                    "fallback_used": True,
                }
                continue
            except Exception as fb_exc:
                reason = f"{reason}; fallback failed: {fb_exc}"
                LOG.warning("Fallback download failed for %s: %s", app_id, fb_exc)

        manifest_apps[app_id] = {
            "filename": "",
            "sha256": "",
            "size_bytes": 0,
            "installer_type": installer_type,
            "silent_args": silent_args,
            "winget_id": winget_id,
            "cached": False,
            "status": "winget_only",
            "reason": reason[:240],
        }

    manifest = {
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "apps": manifest_apps,
        "odt": odt_info,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.chmod(manifest_path, 0o644)
    return manifest


def main() -> None:
    ap = argparse.ArgumentParser(description="Idempotent SHA-256 App Cache & ODT Sync")
    ap.add_argument("--catalog", default="/opt/marel-deploy/config/apps_catalog.yaml")
    ap.add_argument("--data-dir", default="/srv/deploy")
    ap.add_argument("--cache-dir", default="/srv/deploy/cache/apps")
    ap.add_argument("--odt-dir", default="/srv/deploy/cache/odt")
    ap.add_argument("--core-only", action="store_true", help="Only download core apps + ODT")
    ap.add_argument("--force", action="store_true", help="Re-download existing files")
    ap.add_argument("--timeout", type=int, default=45, help="Per-file curl timeout in seconds")
    args = ap.parse_args()

    manifest = sync_apps(
        catalog_path=Path(args.catalog),
        data_dir=Path(args.data_dir),
        cache_dir=Path(args.cache_dir),
        odt_dir=Path(args.odt_dir),
        core_only=args.core_only,
        force=args.force,
        timeout=args.timeout,
    )
    cached_cnt = sum(1 for v in manifest["apps"].values() if v.get("cached"))
    winget_cnt = sum(1 for v in manifest["apps"].values() if v.get("status") == "winget_only")
    LOG.info(
        "App cache sync complete: %d cached/ready, %d winget_only, ODT=%s",
        cached_cnt,
        winget_cnt,
        manifest["odt"]["status"],
    )


if __name__ == "__main__":
    main()
