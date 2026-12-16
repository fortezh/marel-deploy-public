from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


def load_profiles(profiles_dir: Path) -> dict[str, dict[str, Any]]:
    profiles: dict[str, dict[str, Any]] = {}
    if not profiles_dir.exists():
        return profiles
    for path in sorted(profiles_dir.glob("*.yaml")):
        with path.open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        slug = str(data.get("id") or path.stem).strip()
        if not slug:
            continue
        data["id"] = slug
        profiles[slug] = data
    return profiles
