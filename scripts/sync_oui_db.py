#!/usr/bin/env python3
"""Build or refresh local IEEE OUI vendor lookup cache (/srv/deploy/cache/oui.json).

Designed to run once when online (or with --offline for built-in curated fallback)
so MAREL Deploy runtime remains 100% self-contained with zero external API calls.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_OUTPUT = Path("/srv/deploy/cache/oui.json")

IEEE_OUI_CSV_URL = "https://standards-oui.ieee.org/oui/oui.csv"
WIRESHARK_MANUF_URLS = (
    "https://www.wireshark.org/download/automated/data/manuf",
    "https://raw.githubusercontent.com/wireshark/wireshark/master/manuf",
)

# Curated local overrides and offline fallback for common PC/server/VM/network hardware
CURATED_OUI_VENDORS: dict[str, str] = {
    # Virtualization / Hypervisors
    "BC:24:11": "Proxmox / QEMU",
    "52:54:00": "QEMU / KVM",
    "00:50:56": "VMware",
    "00:0C:29": "VMware",
    "00:05:69": "VMware",
    "00:15:5D": "Microsoft Hyper-V",
    "08:00:27": "Oracle VirtualBox",
    # NAS / Network / Infrastructure
    "02:11:32": "Synology",
    "00:11:32": "Synology",
    "78:45:58": "Ubiquiti",
    "F4:92:BF": "Ubiquiti",
    "E4:38:83": "Ubiquiti",
    "D0:21:F9": "Ubiquiti",
    "74:83:C2": "Ubiquiti",
    "24:5A:4C": "Ubiquiti",
    "AC:8B:A9": "Ubiquiti",
    # Dell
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
    # Lenovo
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
    # HP / HPE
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
    # ASUS
    "04:D4:C4": "ASUSTek",
    "10:C3:7B": "ASUSTek",
    "1C:87:2C": "ASUSTek",
    "2C:56:DC": "ASUSTek",
    "38:D5:47": "ASUSTek",
    "50:46:5D": "ASUSTek",
    "AC:22:0B": "ASUSTek",
    "D8:50:E6": "ASUSTek",
    # MSI
    "00:D8:61": "Micro-Star (MSI)",
    "2C:F0:5D": "Micro-Star (MSI)",
    "4C:CC:6A": "Micro-Star (MSI)",
    "D8:CB:8A": "Micro-Star (MSI)",
    # Gigabyte
    "1C:1B:0D": "Giga-Byte Technology",
    "40:8D:5C": "Giga-Byte Technology",
    "74:D4:35": "Giga-Byte Technology",
    "B4:2E:99": "Giga-Byte Technology",
    "D8:43:AE": "Giga-Byte Technology",
    # Acer
    "00:1E:68": "Acer",
    "08:9E:01": "Acer",
    "20:6A:8A": "Acer",
    "C0:18:85": "Acer",
    # Intel
    "00:1B:21": "Intel",
    "00:1E:67": "Intel",
    "3C:97:0E": "Intel",
    "68:05:CA": "Intel",
    "80:86:F2": "Intel",
    "A0:36:9F": "Intel",
    "B4:96:91": "Intel",
    "D8:5E:D3": "Intel",
    # Realtek
    "00:E0:4C": "Realtek",
    "1C:86:0B": "Realtek",
    "48:4D:7E": "Realtek",
    "52:54:99": "Realtek",
    "70:85:C2": "ASRock / Realtek",
    "00:23:24": "G-PRO / Realtek",
    # Apple
    "00:1C:B3": "Apple",
    "3C:15:C2": "Apple",
    "8C:85:90": "Apple",
    "A4:83:E7": "Apple",
    "F0:18:98": "Apple",
    # Raspberry Pi
    "B8:27:EB": "Raspberry Pi",
    "DC:A6:32": "Raspberry Pi",
    "E4:5F:01": "Raspberry Pi",
    "28:CD:C1": "Raspberry Pi",
    "D8:3A:DD": "Raspberry Pi",
}

_HEX6_RE = re.compile(r"^[0-9A-F]{6}$")
_MANUF_PREFIX_RE = re.compile(r"^([0-9A-Fa-f]{2})[:-]([0-9A-Fa-f]{2})[:-]([0-9A-Fa-f]{2})(?:/\d+)?$")


def _fetch_text(url: str, timeout: int = 30) -> str:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "marel-deploy-oui-sync/1.0 (+https://github.com/fortezh/marel-deploy-public)"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    return raw.decode("utf-8", errors="replace")


def parse_ieee_oui_csv(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    reader = csv.DictReader(io.StringIO(text))
    for row in reader:
        assignment = (row.get("Assignment") or "").strip().upper()
        org = (row.get("Organization Name") or "").strip()
        if not _HEX6_RE.match(assignment) or not org:
            continue
        prefix = f"{assignment[0:2]}:{assignment[2:4]}:{assignment[4:6]}"
        out[prefix] = " ".join(org.split())
    return out


def parse_wireshark_manuf(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = re.split(r"\s+", stripped, maxsplit=2)
        if len(parts) < 2:
            continue
        pfx_token = parts[0]
        if "/" in pfx_token and not pfx_token.endswith("/24"):
            continue
        m = _MANUF_PREFIX_RE.match(pfx_token)
        if not m:
            continue
        prefix = f"{m.group(1)}:{m.group(2)}:{m.group(3)}".upper()
        vendor = parts[2].strip() if len(parts) >= 3 and parts[2].strip() else parts[1].strip()
        if vendor:
            out[prefix] = " ".join(vendor.split())
    return out


def build_oui_map(offline: bool = False, timeout: int = 30) -> tuple[dict[str, str], str]:
    merged: dict[str, str] = {}
    source = "curated_offline"
    if not offline:
        try:
            csv_text = _fetch_text(IEEE_OUI_CSV_URL, timeout=timeout)
            parsed = parse_ieee_oui_csv(csv_text)
            if len(parsed) > 1000:
                merged.update(parsed)
                source = "ieee_oui_csv"
        except (OSError, urllib.error.URLError, TimeoutError, ValueError):
            pass

        if not merged:
            for url in WIRESHARK_MANUF_URLS:
                try:
                    manuf_text = _fetch_text(url, timeout=timeout)
                    parsed = parse_wireshark_manuf(manuf_text)
                    if len(parsed) > 1000:
                        merged.update(parsed)
                        source = f"wireshark_manuf ({url})"
                        break
                except (OSError, urllib.error.URLError, TimeoutError, ValueError):
                    continue

    merged.update(CURATED_OUI_VENDORS)
    return dict(sorted(merged.items())), source


def write_oui_json(output_path: Path, oui_map: dict[str, str]) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(oui_map, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp_path, output_path)
    os.chmod(output_path, 0o644)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build local IEEE OUI JSON cache for marel-deploy")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="Target oui.json path")
    parser.add_argument("--offline", action="store_true", help="Do not query internet; write curated OUI fallback")
    parser.add_argument("--timeout", type=int, default=30, help="HTTP timeout seconds")
    args = parser.parse_args()

    oui_map, source = build_oui_map(offline=args.offline, timeout=args.timeout)
    write_oui_json(args.output, oui_map)
    print(f"Wrote {len(oui_map)} OUI prefixes to {args.output} (source={source})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
