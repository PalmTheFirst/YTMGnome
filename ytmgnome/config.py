"""Configuration and XDG directory helpers for YTMGnome."""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
from typing import Any


def get_config_dir() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    d = base / "ytmgnome"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_cache_dir() -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    d = base / "ytmgnome"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_data_dir() -> Path:
    base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    d = base / "ytmgnome"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_profiles_dir() -> Path:
    d = get_config_dir() / "profiles"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_images_cache_dir() -> Path:
    d = get_cache_dir() / "images"
    d.mkdir(parents=True, exist_ok=True)
    return d


DEFAULT_SETTINGS: dict[str, Any] = {
    "default_profile_id": "guest",
    "skip_startup_login": False,
    "oauth_client_id": "",
    "oauth_client_secret": "",
    "language": "nl",
    "location": "NL",
    "volume": 0.85,
    "video_quality": "720",
    "prefer_video": False,
    "enable_blur_effects": True,
    "dynamic_theme": True,
    "autoplay_radio": True,
    "sidebar_width": 370,
    "window_width": 1340,
    "window_height": 840,
}


class SettingsManager:
    """Simple JSON-backed settings store in XDG_CONFIG_HOME."""

    def __init__(self) -> None:
        self._path = get_config_dir() / "settings.json"
        self._data: dict[str, Any] = dict(DEFAULT_SETTINGS)
        self.load()

    def load(self) -> None:
        if self._path.exists():
            try:
                loaded = json.loads(self._path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self._data.update(loaded)
            except Exception:
                pass

    def save(self) -> None:
        with contextlib.suppress(Exception):
            self._path.write_text(
                json.dumps(self._data, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, DEFAULT_SETTINGS.get(key, default))

    def set(self, key: str, value: Any) -> None:
        self._data[key] = value
        self.save()
