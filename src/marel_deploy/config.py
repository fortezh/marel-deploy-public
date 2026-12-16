from __future__ import annotations

import ipaddress
import os
import re
import socket
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_ROUTE_SRC_RE = re.compile(r"\bsrc\s+(\d{1,3}(?:\.\d{1,3}){3})\b")


def extract_ipv4_from_host(host_header: str | None) -> str | None:
    """Extract a non-loopback, non-unspecified IPv4 address from an HTTP Host header."""
    if not host_header:
        return None
    raw = host_header.strip()
    if not raw or raw.startswith("["):
        return None
    if ":" in raw:
        parts = raw.split(":")
        if len(parts) != 2:
            return None
        raw = parts[0].strip()
    try:
        addr = ipaddress.IPv4Address(raw)
    except ValueError:
        return None
    if addr.is_loopback or addr.is_unspecified:
        return None
    return str(addr)


def detect_primary_ip() -> str:
    """Detect the host's primary outbound IPv4 address without sending network traffic."""
    sock: socket.socket | None = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("1.1.1.1", 80))
        candidate = sock.getsockname()[0]
        addr = ipaddress.IPv4Address(candidate)
        if not addr.is_loopback and not addr.is_unspecified:
            return str(addr)
    except OSError:
        pass
    except ValueError:
        pass
    finally:
        if sock is not None:
            sock.close()

    try:
        proc = subprocess.run(
            ["ip", "-4", "route", "get", "1.1.1.1"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        match = _ROUTE_SRC_RE.search(proc.stdout or "")
        if match:
            addr = ipaddress.IPv4Address(match.group(1))
            if not addr.is_loopback and not addr.is_unspecified:
                return str(addr)
    except (OSError, subprocess.SubprocessError, ValueError):
        pass

    return "127.0.0.1"


def resolve_server_ip(request: Any | None = None, configured_ip: str = "") -> str:
    """Resolve server IP dynamically: MAREL_SERVER_IP -> HTTP Host IPv4 -> configured_ip -> primary NIC IP."""
    env_ip = os.environ.get("MAREL_SERVER_IP", "").strip()
    if env_ip:
        return env_ip

    if request is not None:
        headers = getattr(request, "headers", None)
        host_val = headers.get("host") if headers is not None else None
        host_ip = extract_ipv4_from_host(host_val)
        if host_ip:
            return host_ip

    clean_cfg = configured_ip.strip()
    if clean_cfg:
        return clean_cfg

    return detect_primary_ip()


def resolve_urls(cfg: "Settings", request: Any | None = None) -> tuple[str, str, str]:
    """Return (server_ip, api_base_url, files_url) dynamically for the given request."""
    ip = resolve_server_ip(request=request, configured_ip=cfg.server_ip)
    api_base = f"http://{ip}:{cfg.port}"
    env_override = os.environ.get("MAREL_SERVER_IP", "").strip()
    if not env_override and cfg.files_url and cfg.server_ip and ip == cfg.server_ip:
        files_url = cfg.files_url.rstrip("/")
    else:
        files_url = f"http://{ip}:{cfg.files_port}"
    return ip, api_base, files_url


@dataclass(frozen=True)
class Settings:
    host: str = "0.0.0.0"
    port: int = 8085
    server_ip: str = ""
    files_port: int = 8086
    files_url: str = ""
    data_dir: Path = Path("/srv/deploy")
    profiles_dir: Path = Path("/opt/marel-deploy/config/profiles")
    templates_dir: Path = Path("/opt/marel-deploy/templates")
    apps_catalog_path: Path = Path("/opt/marel-deploy/config/apps_catalog.yaml")
    os_catalog_path: Path = Path("/opt/marel-deploy/config/os_catalog.yaml")
    static_dir: Path = Path("/opt/marel-deploy/static")
    db_path: Path = Path("/var/lib/marel-deploy/state.db")
    menu_timeout_ms: int = 10000
    ha_url: str = ""
    ha_notify_service: str = ""
    ha_token: str = ""

    @property
    def api_base_url(self) -> str:
        return f"http://{resolve_server_ip(None, self.server_ip)}:{self.port}"

    @property
    def resolved_files_url(self) -> str:
        return resolve_urls(self, None)[2]


def load_settings() -> Settings:
    repo_root = Path(__file__).resolve().parents[2]
    default_profiles = repo_root / "config" / "profiles"
    default_templates = repo_root / "templates"
    default_catalog = repo_root / "config" / "apps_catalog.yaml"
    default_os_catalog = repo_root / "config" / "os_catalog.yaml"
    default_static = repo_root / "static"

    return Settings(
        host=os.environ.get("MAREL_DEPLOY_HOST", "0.0.0.0").strip(),
        port=int(os.environ.get("MAREL_DEPLOY_PORT", "8085")),
        server_ip=(os.environ.get("MAREL_SERVER_IP") or os.environ.get("MAREL_DEPLOY_SERVER_IP") or "").strip(),
        files_port=int(os.environ.get("MAREL_DEPLOY_FILES_PORT", "8086")),
        files_url=os.environ.get("MAREL_DEPLOY_FILES_URL", "").strip().rstrip("/"),
        data_dir=Path(os.environ.get("MAREL_DEPLOY_DATA_DIR", "/srv/deploy")),
        profiles_dir=Path(os.environ.get("MAREL_DEPLOY_PROFILES_DIR", str(default_profiles))),
        templates_dir=Path(os.environ.get("MAREL_DEPLOY_TEMPLATES_DIR", str(default_templates))),
        apps_catalog_path=Path(os.environ.get("MAREL_DEPLOY_APPS_CATALOG", str(default_catalog))),
        os_catalog_path=Path(os.environ.get("MAREL_DEPLOY_OS_CATALOG", str(default_os_catalog))),
        static_dir=Path(os.environ.get("MAREL_DEPLOY_STATIC_DIR", str(default_static))),
        db_path=Path(os.environ.get("MAREL_DEPLOY_DB_PATH", "/var/lib/marel-deploy/state.db")),
        menu_timeout_ms=int(os.environ.get("MAREL_DEPLOY_MENU_TIMEOUT_MS", "10000")),
        ha_url=os.environ.get("HA_URL", "").strip().rstrip("/"),
        ha_notify_service=os.environ.get("HA_NOTIFY_SERVICE", "").strip(),
        ha_token=os.environ.get("HA_TOKEN", "").strip(),
    )
