"""User settings remembered between sessions (<config dir>/settings.json)."""

from __future__ import annotations

import json
from pathlib import Path

from .vehicles import config_dir

DEFAULTS: dict = {
    "uri": "virtual://demo",
    "bitrate": 500_000,
    "listen_only": True,
    "vehicle": None,          # [make, model, year]
    "phone_port": 8000,
    "nmea_url": "",
    "hidden_panels": [],      # "left", "right", "bottom"
}


def settings_path() -> Path:
    return config_dir() / "settings.json"


def load_settings(path: Path | None = None) -> dict:
    path = path or settings_path()
    settings = dict(DEFAULTS)
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(stored, dict):
            settings.update({k: v for k, v in stored.items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
    return settings


def save_settings(settings: dict, path: Path | None = None) -> Path:
    path = path or settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({k: settings.get(k) for k in DEFAULTS}, indent=1), encoding="utf-8")
    tmp.replace(path)
    return path
