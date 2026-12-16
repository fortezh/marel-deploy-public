from __future__ import annotations

import ipaddress
import json
import re
import socket
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .db import StateStore, normalize_mac

# 100% offline curated OUI fallback/override map (also merged over oui.json for clean VM/infra names)
FALLBACK_OUI_VENDORS: dict[str, str] = {
    "BC:24:11": "Proxmox / QEMU",
    "52:54:00": "QEMU / KVM",
    "00:50:56": "VMware",
    "00:0C:29": "VMware",
    "00:05:69": "VMware",
    "00:15:5D": "Microsoft Hyper-V",
    "08:00:27": "Oracle VirtualBox",
    "02:11:32": "Synology",
    "00:11:32": "Synology",
    "78:45:58": "Ubiquiti",
    "F4:92:BF": "Ubiquiti",
    "E4:38:83": "Ubiquiti",
    "D0:21:F9": "Ubiquiti",
    "74:83:C2": "Ubiquiti",
    "24:5A:4C": "Ubiquiti",
    "AC:8B:A9": "Ubiquiti",
    "00:14:22": "Dell",
    "14:FE:B5": "Dell",
    "18:03:73": "Dell",
    "18:66:DA": "Dell",
    "24:6E:96": "Dell",
    "34:17:EB": "Dell",
    "54:9F:35": "Dell",
    "84:7B:EB": "Dell",
    "B0:83:FE": "Dell",
    "D4:BE:D9": "Dell",
    "F8:BC:12": "Dell",
    "00:21:CC": "Lenovo",
    "28:D2:44": "Lenovo",
    "48:2A:E3": "Lenovo",
    "50:7B:9D": "Lenovo",
    "54:EE:75": "Lenovo",
    "68:F7:28": "Lenovo",
    "8C:16:45": "Lenovo",
    "98:FA:9B": "Lenovo",
    "C8:5B:76": "Lenovo",
    "E8:6A:64": "Lenovo",
    "00:17:A4": "Hewlett Packard",
    "00:21:5A": "Hewlett Packard",
    "10:60:4B": "Hewlett Packard",
    "14:58:D0": "Hewlett Packard Enterprise",
    "3C:D9:2B": "Hewlett Packard",
    "40:A8:F0": "Hewlett Packard",
    "6C:3B:E5": "Hewlett Packard",
    "94:57:A5": "Hewlett Packard Enterprise",
    "D4:C9:EF": "Hewlett Packard",
    "EC:B1:D7": "Hewlett Packard",
    "04:D4:C4": "ASUSTek",
    "10:C3:7B": "ASUSTek",
    "1C:87:2C": "ASUSTek",
    "2C:56:DC": "ASUSTek",
    "38:D5:47": "ASUSTek",
    "50:46:5D": "ASUSTek",
    "AC:22:0B": "ASUSTek",
    "D8:50:E6": "ASUSTek",
    "00:D8:61": "Micro-Star (MSI)",
    "2C:F0:5D": "Micro-Star (MSI)",
    "4C:CC:6A": "Micro-Star (MSI)",
    "D8:CB:8A": "Micro-Star (MSI)",
    "1C:1B:0D": "Giga-Byte Technology",
    "40:8D:5C": "Giga-Byte Technology",
    "74:D4:35": "Giga-Byte Technology",
    "B4:2E:99": "Giga-Byte Technology",
    "D8:43:AE": "Giga-Byte Technology",
    "00:1E:68": "Acer",
    "08:9E:01": "Acer",
    "20:6A:8A": "Acer",
    "C0:18:85": "Acer",
    "00:1B:21": "Intel",
    "00:1E:67": "Intel",
    "3C:97:0E": "Intel",
    "68:05:CA": "Intel",
    "80:86:F2": "Intel",
    "A0:36:9F": "Intel",
    "B4:96:91": "Intel",
    "D8:5E:D3": "Intel",
    "00:E0:4C": "Realtek",
    "1C:86:0B": "Realtek",
    "48:4D:7E": "Realtek",
    "52:54:99": "Realtek",
    "70:85:C2": "ASRock / Realtek",
    "00:23:24": "G-PRO / Realtek",
    "00:1C:B3": "Apple",
    "3C:15:C2": "Apple",
    "8C:85:90": "Apple",
    "A4:83:E7": "Apple",
    "F0:18:98": "Apple",
    "B8:27:EB": "Raspberry Pi",
    "DC:A6:32": "Raspberry Pi",
    "E4:5F:01": "Raspberry Pi",
    "28:CD:C1": "Raspberry Pi",
    "D8:3A:DD": "Raspberry Pi",
}

_MAC_UPPER_RE = re.compile(r"([0-9A-Fa-f]{2}(?:[:-][0-9A-Fa-f]{2}){5})")
_DNSMASQ_LINE_RE = re.compile(r"^(\S+)\s+\S+\s+dnsmasq-dhcp\[\d+\]:\s+(\d+)\s+(.*)$")
_PXE_RE = re.compile(r"^PXE\([^)]+\)\s+([0-9a-fA-F:]{17})")
_DHCP_REQ_RE = re.compile(r"^DHCP(?:REQUEST|ACK)\([^)]+\)\s+(\d+\.\d+\.\d+\.\d+)\s+([0-9a-fA-F:]{17})(?:\s+(\S+))?")
_DHCP_DISC_RE = re.compile(r"^DHCPDISCOVER\([^)]+\)\s+([0-9a-fA-F:]{17})")
_DEFAULT_GW_RE = re.compile(r"\bdefault\s+via\s+(\d{1,3}(?:\.\d{1,3}){3})\b")

_ONLINE_ARP_STATES = {"REACHABLE", "DELAY", "PROBE", "PERMANENT"}
_VALID_ARP_STATES = _ONLINE_ARP_STATES | {"STALE"}


def _upper_mac(raw: str) -> str | None:
    try:
        return normalize_mac(raw).upper()
    except ValueError:
        return None


def _is_valid_ipv4(raw: str) -> bool:
    try:
        addr = ipaddress.IPv4Address(raw.strip())
        return not addr.is_loopback and not addr.is_unspecified
    except ValueError:
        return False


def _is_generic_hostname(name: str, mac_upper: str) -> bool:
    clean = (name or "").strip()
    if not clean:
        return True
    suffix = mac_upper.replace(":", "")[-6:]
    return clean.upper() == f"PC-{suffix}"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_iso_ts(raw_ts: str) -> str:
    txt = (raw_ts or "").strip()
    if not txt:
        return ""
    try:
        dt = datetime.fromisoformat(txt.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat(timespec="seconds")
    except ValueError:
        return txt


def lookup_oui_vendor(mac: str, oui_map: dict[str, str]) -> str:
    upper = _upper_mac(mac)
    if not upper:
        return "Neznámy výrobca"
    prefix = upper[:8]
    return oui_map.get(prefix) or FALLBACK_OUI_VENDORS.get(prefix) or "Neznámy výrobca"


def detect_local_infrastructure() -> dict[str, Any]:
    """Detect local default gateway IP, server IPs, and server MACs without external calls."""
    gateway_ip = ""
    server_ips: set[str] = set()
    server_macs: set[str] = set()

    try:
        proc = subprocess.run(
            ["ip", "-j", "route", "show", "default"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            routes = json.loads(proc.stdout)
            for rt in routes:
                gw = str(rt.get("gateway") or "").strip()
                if _is_valid_ipv4(gw):
                    gateway_ip = gw
                    break
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        pass

    if not gateway_ip:
        try:
            proc = subprocess.run(
                ["ip", "route", "show", "default"],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
            m = _DEFAULT_GW_RE.search(proc.stdout or "")
            if m and _is_valid_ipv4(m.group(1)):
                gateway_ip = m.group(1)
        except (OSError, subprocess.SubprocessError):
            pass

    try:
        proc = subprocess.run(
            ["ip", "-j", "addr", "show"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            ifaces = json.loads(proc.stdout)
            for iface in ifaces:
                if iface.get("ifname") == "lo":
                    continue
                lladdr = _upper_mac(str(iface.get("address") or ""))
                if lladdr and lladdr != "00:00:00:00:00:00":
                    server_macs.add(lladdr)
                for addr_info in iface.get("addr_info") or []:
                    if addr_info.get("family") == "inet":
                        local_ip = str(addr_info.get("local") or "").strip()
                        if _is_valid_ipv4(local_ip):
                            server_ips.add(local_ip)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        pass

    return {
        "gateway_ip": gateway_ip,
        "server_ips": server_ips,
        "server_macs": server_macs,
    }


def read_arp_neighbors() -> dict[str, dict[str, Any]]:
    """Read local IPv4 ARP/Neighbor table via `ip -j neigh show` (fallback `/proc/net/arp`)."""
    out: dict[str, dict[str, Any]] = {}

    def _record(ip_str: str, mac_str: str, online: bool, arp_state: str) -> None:
        if not _is_valid_ipv4(ip_str):
            return
        mac_upper = _upper_mac(mac_str)
        if not mac_upper or mac_upper == "00:00:00:00:00:00":
            return
        existing = out.get(mac_upper)
        if existing is None or (online and not existing["online"]):
            out[mac_upper] = {
                "mac": mac_upper,
                "ip": ip_str,
                "online": online,
                "arp_state": arp_state,
            }

    parsed_json = False
    try:
        proc = subprocess.run(
            ["ip", "-j", "neigh", "show"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            rows = json.loads(proc.stdout)
            if isinstance(rows, list):
                parsed_json = True
                for row in rows:
                    ip_str = str(row.get("dst") or "").strip()
                    mac_str = str(row.get("lladdr") or "").strip()
                    states = [str(s).upper() for s in (row.get("state") or [])]
                    if not any(s in _VALID_ARP_STATES for s in states):
                        continue
                    online = any(s in _ONLINE_ARP_STATES for s in states)
                    _record(ip_str, mac_str, online, ",".join(states))
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        pass

    if not parsed_json:
        arp_path = Path("/proc/net/arp")
        if arp_path.is_file():
            try:
                for line in arp_path.read_text(encoding="utf-8", errors="replace").splitlines()[1:]:
                    parts = line.split()
                    if len(parts) < 6:
                        continue
                    ip_str, _hw, flags, mac_str = parts[0], parts[1], parts[2], parts[3]
                    if flags == "0x0":
                        continue
                    _record(ip_str, mac_str, flags == "0x2", flags)
            except OSError:
                pass

    return out


def read_dnsmasq_pxe_records(
    journal_lines_limit: int = 300,
    leases_path: Path = Path("/var/lib/misc/dnsmasq.leases"),
) -> dict[str, dict[str, Any]]:
    """Parse passive PXE/DHCP observations from dnsmasq journal and leases file."""
    out: dict[str, dict[str, Any]] = {}
    tx_data: dict[str, dict[str, str]] = {}

    try:
        proc = subprocess.run(
            ["journalctl", "-u", "dnsmasq", "-n", str(journal_lines_limit), "--no-pager", "-o", "short-iso"],
            capture_output=True,
            text=True,
            timeout=2.5,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout:
            for line in proc.stdout.splitlines():
                m = _DNSMASQ_LINE_RE.match(line.strip())
                if not m:
                    continue
                ts = _parse_iso_ts(m.group(1))
                txid = m.group(2)
                msg = m.group(3).strip()
                tx = tx_data.setdefault(txid, {})
                if ts:
                    tx["ts"] = ts

                pxe_m = _PXE_RE.match(msg)
                if pxe_m:
                    mac_u = _upper_mac(pxe_m.group(1))
                    if mac_u:
                        tx["mac"] = mac_u
                    continue

                disc_m = _DHCP_DISC_RE.match(msg)
                if disc_m:
                    mac_u = _upper_mac(disc_m.group(1))
                    if mac_u:
                        tx["mac"] = mac_u
                    continue

                req_m = _DHCP_REQ_RE.match(msg)
                if req_m:
                    ip_s, mac_s, host_s = req_m.group(1), req_m.group(2), req_m.group(3) or ""
                    mac_u = _upper_mac(mac_s)
                    if mac_u:
                        tx["mac"] = mac_u
                    if _is_valid_ipv4(ip_s):
                        tx["ip"] = ip_s
                    if host_s and host_s != "*":
                        tx["hostname"] = host_s
                    continue

                if msg.startswith("tags:"):
                    low = msg.lower()
                    if "efi" in low:
                        tx["platform"] = "efi"
                    elif "bios" in low:
                        tx["platform"] = "pcbios"
                    continue

                if msg.startswith("client provides name:"):
                    cname = msg.split(":", 1)[1].strip()
                    if cname:
                        tx["hostname"] = cname

            for tx in tx_data.values():
                mac_u = tx.get("mac")
                if not mac_u:
                    continue
                rec = out.setdefault(
                    mac_u,
                    {"mac": mac_u, "ip": "", "hostname": "", "platform": "", "last_seen": ""},
                )
                if tx.get("ip"):
                    rec["ip"] = tx["ip"]
                if tx.get("hostname"):
                    rec["hostname"] = tx["hostname"]
                if tx.get("platform"):
                    rec["platform"] = tx["platform"]
                if tx.get("ts") and tx["ts"] >= rec["last_seen"]:
                    rec["last_seen"] = tx["ts"]
    except (OSError, subprocess.SubprocessError):
        pass

    if leases_path.is_file():
        try:
            for line in leases_path.read_text(encoding="utf-8", errors="replace").splitlines():
                parts = line.split()
                if len(parts) < 4:
                    continue
                mac_u = _upper_mac(parts[1])
                ip_s = parts[2]
                host_s = parts[3] if parts[3] != "*" else ""
                if not mac_u:
                    continue
                rec = out.setdefault(
                    mac_u,
                    {"mac": mac_u, "ip": "", "hostname": "", "platform": "", "last_seen": ""},
                )
                if _is_valid_ipv4(ip_s) and not rec["ip"]:
                    rec["ip"] = ip_s
                if host_s and not rec["hostname"]:
                    rec["hostname"] = host_s
        except OSError:
            pass

    return out


def resolve_ptr_hostnames(ips: list[str], total_timeout: float = 0.6) -> dict[str, str]:
    """Perform fast best-effort reverse DNS lookups in parallel with a bounded wall timeout."""
    clean_ips = [ip for ip in dict.fromkeys(ips) if _is_valid_ipv4(ip)]
    if not clean_ips:
        return {}

    def _lookup(ip: str) -> tuple[str, str]:
        try:
            host, _aliases, _addrs = socket.gethostbyaddr(ip)
            short = host.split(".", 1)[0].strip()
            return ip, short
        except (OSError, socket.herror, socket.gaierror):
            return ip, ""

    results: dict[str, str] = {}
    pool = ThreadPoolExecutor(max_workers=min(8, len(clean_ips)))
    try:
        futures = [pool.submit(_lookup, ip) for ip in clean_ips]
        done, _not_done = wait(futures, timeout=total_timeout)
        for fut in done:
            try:
                ip, name = fut.result()
                if name:
                    results[ip] = name
            except Exception:
                continue
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return results


class NetworkDiscoveryService:
    """100% local LAN discovery combining OUI DB, ARP, dnsmasq PXE/DHCP, SQLite history, and PTR."""

    def __init__(
        self,
        store: StateStore,
        data_dir: Path,
        cache_ttl_seconds: float = 12.0,
        oui_path: Path | None = None,
        infra_reader: Callable[[], dict[str, Any]] = detect_local_infrastructure,
        arp_reader: Callable[[], dict[str, dict[str, Any]]] = read_arp_neighbors,
        pxe_reader: Callable[[], dict[str, dict[str, Any]]] = read_dnsmasq_pxe_records,
        ptr_resolver: Callable[[list[str]], dict[str, str]] = resolve_ptr_hostnames,
    ) -> None:
        self.store = store
        self.data_dir = data_dir
        self.cache_ttl_seconds = cache_ttl_seconds
        self.oui_path = oui_path or (data_dir / "cache" / "oui.json")
        self._infra_reader = infra_reader
        self._arp_reader = arp_reader
        self._pxe_reader = pxe_reader
        self._ptr_resolver = ptr_resolver

        self._oui_cache: dict[str, str] = dict(FALLBACK_OUI_VENDORS)
        self._oui_mtime: float = -1.0
        self._last_result: dict[str, Any] | None = None
        self._last_ts: float = 0.0

    def _get_oui_map(self) -> tuple[dict[str, str], int]:
        if self.oui_path.is_file():
            try:
                mtime = self.oui_path.stat().st_mtime
                if mtime != self._oui_mtime:
                    raw = json.loads(self.oui_path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        merged = {str(k).upper(): str(v) for k, v in raw.items()}
                        merged.update(FALLBACK_OUI_VENDORS)
                        self._oui_cache = merged
                        self._oui_mtime = mtime
            except (OSError, json.JSONDecodeError):
                pass
        return self._oui_cache, len(self._oui_cache)

    def discover(self, refresh: bool = False, server_ip_override: str = "") -> dict[str, Any]:
        now = time.monotonic()
        if not refresh and self._last_result is not None and (now - self._last_ts) < self.cache_ttl_seconds:
            cached_copy = dict(self._last_result)
            cached_copy["cached"] = True
            return cached_copy

        oui_map, oui_count = self._get_oui_map()
        infra = self._infra_reader()
        gateway_ip = str(infra.get("gateway_ip") or "").strip()
        server_ips: set[str] = {str(x).strip() for x in (infra.get("server_ips") or set()) if _is_valid_ipv4(str(x))}
        if _is_valid_ipv4(server_ip_override):
            server_ips.add(server_ip_override.strip())
        server_macs: set[str] = {
            m for m in (_upper_mac(str(x)) for x in (infra.get("server_macs") or set())) if m
        }

        arp_map = self._arp_reader()
        pxe_map = self._pxe_reader()
        clients = self.store.list_clients()
        recent_events = self.store.list_events(limit=200)

        last_event_by_mac: dict[str, dict[str, Any]] = {}
        for ev in recent_events:
            mac_u = _upper_mac(str(ev.get("mac") or ""))
            if mac_u and mac_u not in last_event_by_mac:
                last_event_by_mac[mac_u] = ev

        devices: dict[str, dict[str, Any]] = {}

        def _ensure_dev(mac_u: str) -> dict[str, Any]:
            if mac_u not in devices:
                devices[mac_u] = {
                    "mac": mac_u,
                    "ip": "",
                    "hostname": "",
                    "vendor": lookup_oui_vendor(mac_u, oui_map),
                    "source": "history",
                    "sources": [],
                    "online": False,
                    "platform": "",
                    "last_seen": "",
                    "last_os_id": "",
                    "queue_status": "",
                    "queue_mode": "",
                    "is_infrastructure": False,
                    "infra_reason": "",
                    "label": "",
                }
            return devices[mac_u]

        # 1. ARP neighbors
        for mac_u, arp in arp_map.items():
            dev = _ensure_dev(mac_u)
            dev["ip"] = str(arp.get("ip") or "")
            dev["online"] = bool(arp.get("online", False))
            dev["sources"].append("arp")

        # 2. Passive PXE / DHCP records from dnsmasq
        for mac_u, pxe in pxe_map.items():
            dev = _ensure_dev(mac_u)
            if not dev["ip"] and pxe.get("ip"):
                dev["ip"] = str(pxe["ip"])
            if pxe.get("hostname") and not dev["hostname"]:
                dev["hostname"] = str(pxe["hostname"])
            if pxe.get("platform") and not dev["platform"]:
                dev["platform"] = str(pxe["platform"])
            if pxe.get("last_seen"):
                dev["last_seen"] = str(pxe["last_seen"])
            dev["sources"].append("pxe")

        # 3. Queue & history from SQLite
        for client in clients:
            mac_u = _upper_mac(str(client.get("mac") or ""))
            if not mac_u:
                continue
            dev = _ensure_dev(mac_u)
            if not dev["ip"] and client.get("last_ip"):
                dev["ip"] = str(client["last_ip"])
            c_host = str(client.get("hostname") or "").strip()
            if c_host and (not dev["hostname"] or not _is_generic_hostname(c_host, mac_u)):
                dev["hostname"] = c_host
            if not dev["platform"] and client.get("platform"):
                dev["platform"] = str(client["platform"])
            job_cfg = client.get("job_config") or {}
            dev["last_os_id"] = str(job_cfg.get("boot_item_id") or job_cfg.get("os_id") or client.get("profile") or "")
            dev["queue_status"] = str(client.get("status") or "")
            dev["queue_mode"] = str(client.get("mode") or "")
            updated_at = str(client.get("updated_at") or "")
            if updated_at and (not dev["last_seen"] or updated_at > dev["last_seen"]):
                dev["last_seen"] = updated_at
            dev["sources"].append("history")

        for mac_u, ev in last_event_by_mac.items():
            dev = _ensure_dev(mac_u)
            if not dev["ip"] and ev.get("ip"):
                dev["ip"] = str(ev["ip"])
            ev_ts = str(ev.get("created_at") or "")
            if ev_ts and (not dev["last_seen"] or ev_ts > dev["last_seen"]):
                dev["last_seen"] = ev_ts
            det = ev.get("details") or {}
            if not dev["platform"] and det.get("platform"):
                dev["platform"] = str(det["platform"])
            if not dev["last_os_id"] and det.get("boot_item_id"):
                dev["last_os_id"] = str(det["boot_item_id"])
            if "history" not in dev["sources"]:
                dev["sources"].append("history")

        # 4. Ensure local deploy server NIC(s) appear and are protected
        primary_srv_ip = server_ip_override.strip() or (sorted(server_ips)[0] if server_ips else "")
        for srv_mac in sorted(server_macs):
            dev = _ensure_dev(srv_mac)
            if not dev["ip"] and primary_srv_ip:
                dev["ip"] = primary_srv_ip
            if not dev["hostname"]:
                dev["hostname"] = socket.gethostname().split(".", 1)[0] or "marel-deploy"
            dev["online"] = True
            if not dev["last_seen"]:
                dev["last_seen"] = _utc_now_iso()
            if "arp" not in dev["sources"]:
                dev["sources"].append("arp")

        # 5. Fast reverse DNS for missing/generic hostnames
        ptr_targets = [
            dev["ip"]
            for dev in devices.values()
            if dev["ip"] and _is_generic_hostname(dev["hostname"], dev["mac"])
        ]
        ptr_map = self._ptr_resolver(ptr_targets) if ptr_targets else {}

        source_prio = {"pxe": 0, "arp": 1, "history": 2}
        out_list: list[dict[str, Any]] = []
        for dev in devices.values():
            if _is_generic_hostname(dev["hostname"], dev["mac"]) and dev["ip"] in ptr_map:
                dev["hostname"] = ptr_map[dev["ip"]]

            if gateway_ip and dev["ip"] == gateway_ip:
                dev["is_infrastructure"] = True
                dev["infra_reason"] = "Default Gateway"
                if not dev["hostname"]:
                    dev["hostname"] = "Default Gateway"
            elif dev["ip"] in server_ips or dev["mac"] in server_macs:
                dev["is_infrastructure"] = True
                dev["infra_reason"] = "MAREL Deploy Server"
                if not dev["hostname"]:
                    dev["hostname"] = "marel-deploy"

            srcs = sorted(set(dev["sources"]), key=lambda s: source_prio.get(s, 9))
            dev["source"] = srcs[0] if srcs else "history"
            dev["sources"] = srcs
            if not dev["last_seen"]:
                dev["last_seen"] = _utc_now_iso() if dev["online"] else ""

            host_label = dev["hostname"] or dev["ip"] or dev["mac"]
            ip_label = dev["ip"] or "bez IP"
            dev["label"] = f"{host_label} | {ip_label} | {dev['vendor']} | {dev['mac']}"
            out_list.append(dev)

        out_list.sort(
            key=lambda d: (
                1 if d["is_infrastructure"] else 0,
                0 if d["online"] else 1,
                source_prio.get(d["source"], 9),
                d["ip"] or "999.999.999.999",
                d["mac"],
            )
        )

        result = {
            "count": len(out_list),
            "cached": False,
            "server_ip": primary_srv_ip,
            "gateway_ip": gateway_ip,
            "oui_loaded": oui_count,
            "devices": out_list,
        }
        self._last_result = result
        self._last_ts = now
        return dict(result)
