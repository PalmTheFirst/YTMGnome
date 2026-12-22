"""Configuration and XDG directory helpers for YTMGnome."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any


def make_private(path: Path, mode: int = 0o600) -> None:
    """Drop group/other permission bits (files/dirs created by older versions were 0644/0755)."""
    with contextlib.suppress(OSError):
        if path.stat().st_mode & 0o077:
            path.chmod(mode)


def get_config_dir() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    d = base / "ytmgnome"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    make_private(d, 0o700)  # holds session cookies and OAuth secrets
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
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    make_private(d, 0o700)
    return d


def get_images_cache_dir() -> Path:
    d = get_cache_dir() / "images"
    d.mkdir(parents=True, exist_ok=True)
    return d


def write_private_atomic(path: Path, text: str) -> None:
    """Atomically write text to path with 0600 permissions from the very first byte.

    Used for files holding secrets (session cookies, OAuth tokens/client secrets), so they
    are never briefly world-readable and never left half-written after a crash.
    """
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        tmp_path.replace(path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise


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
            make_private(self._path)
            try:
                loaded = json.loads(self._path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self._data.update(loaded)
            except Exception:
                pass

    def save(self) -> None:
        # settings.json may contain the OAuth client secret -> keep it private
        with contextlib.suppress(Exception):
            write_private_atomic(
                self._path,
                json.dumps(self._data, indent=2, ensure_ascii=False),
            )

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, DEFAULT_SETTINGS.get(key, default))

    def set(self, key: str, value: Any) -> None:
        self._data[key] = value
        self.save()
