"""Async HTTP image cache with thread-safe sessions, atomic disk persistence, and Gaussian blur backdrops."""

from __future__ import annotations

import contextlib
import hashlib
import io
import os
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gi
import requests
from PIL import Image, ImageEnhance, ImageFilter

gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib

from ytmgnome.config import get_images_cache_dir


class ImageCache:
    """Downloads, caches, and decodes images into Gdk.Texture on background threads."""

    MAX_MEM_ITEMS = 220
    DISK_MAX_AGE = 30 * 24 * 3600

    def __init__(self) -> None:
        self._dir: Path = get_images_cache_dir()
        self._pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="img")
        self._mem: OrderedDict[str, Gdk.Texture] = OrderedDict()
        self._blur_mem: OrderedDict[str, Gdk.Texture] = OrderedDict()
        # url -> callbacks waiting for an in-flight download (main thread only), so the same
        # cover shown in several places is fetched and decoded once.
        self._waiters: dict[str, list[Callable[[Gdk.Texture | None], None]]] = {}
        self._tls = threading.local()
        self._closed = False
        with contextlib.suppress(RuntimeError):
            self._pool.submit(self._prune_disk_cache)

    def _prune_disk_cache(self) -> None:
        """Drop cached images older than 30 days so the cache does not grow forever."""
        cutoff = time.time() - self.DISK_MAX_AGE
        with contextlib.suppress(OSError):
            for entry in os.scandir(self._dir):
                with contextlib.suppress(OSError):
                    if entry.is_file() and entry.stat().st_mtime < cutoff:
                        os.unlink(entry.path)

    def shutdown(self) -> None:
        self._closed = True
        with contextlib.suppress(Exception):
            self._pool.shutdown(wait=False, cancel_futures=True)

    def _get_session(self) -> requests.Session:
        sess: requests.Session | None = getattr(self._tls, "session", None)
        if sess is None:
            sess = requests.Session()
            sess.headers.update(
                {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"}
            )
            self._tls.session = sess
        return sess

    def _path_for(self, url: str) -> Path:
        h = hashlib.sha256(url.encode("utf-8")).hexdigest()[:32]
        return self._dir / f"{h}.img"

    def _write_atomic(self, target: Path, data: bytes) -> None:
        tmp_path: Path | None = None
        try:
            fd, tmp_name = tempfile.mkstemp(dir=self._dir, prefix=".tmp_", suffix=".img")
            tmp_path = Path(tmp_name)
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            tmp_path.replace(target)
        except Exception:
            if tmp_path is not None:
                with contextlib.suppress(OSError):
                    tmp_path.unlink()

    def fetch_bytes(self, url: str) -> bytes | None:
        if not url:
            return None
        p = self._path_for(url)
        if p.exists():
            try:
                data = p.read_bytes()
                if data:
                    return data
            except Exception:
                pass
        try:
            resp = self._get_session().get(url, timeout=10)
            if resp.ok and resp.content:
                self._write_atomic(p, resp.content)
                return resp.content
        except Exception:
            pass
        return None

    def invalidate_disk(self, url: str) -> None:
        p = self._path_for(url)
        if p.exists():
            with contextlib.suppress(OSError):
                p.unlink()

    def get_local_path(self, url: str) -> Path | None:
        if not url:
            return None
        p = self._path_for(url)
        return p if p.exists() else None

    def _bytes_to_texture(self, raw: bytes) -> Gdk.Texture | None:
        try:
            gbytes = GLib.Bytes.new(raw)
            return Gdk.Texture.new_from_bytes(gbytes)
        except Exception:
            # Re-encode via Pillow as PNG if WebP/odd format fails
            try:
                img = Image.open(io.BytesIO(raw)).convert("RGBA")
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                return Gdk.Texture.new_from_bytes(GLib.Bytes.new(buf.getvalue()))
            except Exception:
                return None

    def load_async(
        self,
        url: str,
        callback: Callable[[Gdk.Texture | None], None],
    ) -> None:
        """Load image URL asynchronously and invoke callback(texture) on GTK main thread."""
        if not url or self._closed:
            GLib.idle_add(callback, None)
            return

        if url in self._mem:
            tex = self._mem[url]
            self._mem.move_to_end(url)
            GLib.idle_add(callback, tex)
            return

        waiting = self._waiters.get(url)
        if waiting is not None:
            waiting.append(callback)
            return
        self._waiters[url] = [callback]

        def _worker() -> None:
            raw = self.fetch_bytes(url)
            tex = self._bytes_to_texture(raw) if raw else None
            if raw and tex is None:
                # Corrupt disk cache file — remove so future loads can recover
                self.invalidate_disk(url)

            def _deliver() -> bool:
                if tex is not None:
                    self._mem[url] = tex
                    if len(self._mem) > self.MAX_MEM_ITEMS:
                        self._mem.popitem(last=False)
                for cb in self._waiters.pop(url, []):
                    try:
                        cb(tex)
                    except Exception:
                        import traceback

                        traceback.print_exc()
                return False

            GLib.idle_add(_deliver)

        try:
            self._pool.submit(_worker)
        except RuntimeError:
            self._waiters.pop(url, None)

    def load_blurred_backdrop_async(
        self,
        url: str,
        callback: Callable[[Gdk.Texture | None], None],
        radius: int = 28,
        brightness: float = 0.42,
    ) -> None:
        """Create a silky, richly saturated Gaussian-blurred backdrop texture for GNOME glass panels."""
        if not url or self._closed:
            GLib.idle_add(callback, None)
            return

        cache_key = f"{url}|{radius}|{brightness:.2f}"
        if cache_key in self._blur_mem:
            tex = self._blur_mem[cache_key]
            self._blur_mem.move_to_end(cache_key)
            GLib.idle_add(callback, tex)
            return

        def _worker() -> None:
            raw = self.fetch_bytes(url)
            tex: Gdk.Texture | None = None
            if raw:
                try:
                    img = Image.open(io.BytesIO(raw)).convert("RGB")
                    # Resize small before heavy GaussianBlur for ultra-fast smooth ambient glow
                    img = img.resize((220, 220), Image.Resampling.LANCZOS)
                    img = ImageEnhance.Color(img).enhance(1.45)
                    img = ImageEnhance.Brightness(img).enhance(brightness)
                    img = img.filter(ImageFilter.GaussianBlur(radius=radius))
                    buf = io.BytesIO()
                    img.save(buf, format="PNG")
                    tex = Gdk.Texture.new_from_bytes(GLib.Bytes.new(buf.getvalue()))
                except Exception:
                    self.invalidate_disk(url)
                    tex = None

            def _deliver() -> bool:
                if tex is not None:
                    self._blur_mem[cache_key] = tex
                    if len(self._blur_mem) > 40:
                        self._blur_mem.popitem(last=False)
                callback(tex)
                return False

            GLib.idle_add(_deliver)

        with contextlib.suppress(RuntimeError):
            self._pool.submit(_worker)
