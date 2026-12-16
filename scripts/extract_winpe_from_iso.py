#!/usr/bin/env python3
"""CLI wrapper to extract a Linux-native Base WinPE from a Windows 10/11 ISO (0 EUR, no ADK)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from marel_deploy.winpe_builder import extract_base_winpe_from_iso


def main() -> None:
    ap = argparse.ArgumentParser(description="Extract Base WinPE (boot.wim + bcd + boot.sdi + curl/tar) from Windows ISO")
    ap.add_argument("--iso", required=True, help="Path to official Windows 10/11 ISO")
    ap.add_argument("--data-dir", default="/srv/deploy", help="MAREL data directory (default /srv/deploy)")
    ap.add_argument("--install-wim", default="", help="Optional pre-extracted install.wim/install.esd path")
    ap.add_argument("--force", action="store_true", help="Overwrite existing boot.wim")
    args = ap.parse_args()

    result = extract_base_winpe_from_iso(
        iso_path=Path(args.iso),
        data_dir=Path(args.data_dir),
        force=args.force,
        install_wim_path=Path(args.install_wim) if args.install_wim else None,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
