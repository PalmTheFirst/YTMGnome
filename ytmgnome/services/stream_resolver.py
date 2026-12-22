"""Stream extraction via yt-dlp with HD separate DASH video+audio, cookie auth, and expiry-aware caching."""

from __future__ import annotations

import contextlib
import os
import tempfile
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import yt_dlp

from ytmgnome.services.profiles import Profile


def _parse_url_expiry(url: str) -> float | None:
    """Parse YouTube CDN `expire=<unix_ts>` query parameter if present."""
    if not url:
        return None
    try:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        exp = qs.get("expire")
        if exp and exp[0].isdigit():
            return float(int(exp[0]))
    except Exception:
        pass
    return None


@dataclass
class StreamInfo:
    video_id: str
    audio_url: str
    video_url: str = ""
    is_video: bool = False
    codec: str = ""
    bitrate_kbps: int = 0
    resolution: str = ""
    duration_seconds: int = 0
    expires_at: float = 0.0
    http_headers: dict[str, str] = field(default_factory=dict)

    @property
    def url(self) -> str:
        return self.video_url or self.audio_url


class StreamResolver:
    """Resolves direct playable audio & HD video+audio stream URLs for YouTube / YT Music."""

    CACHE_TTL = 2 * 3600  # 2 hours max (clamped to actual YouTube URL expiry)

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cache: dict[tuple[str, bool, str], StreamInfo] = {}
        self._inflight: dict[tuple[str, bool, str], threading.Event] = {}
        self._cookie_file: Path | None = None

    def set_profile(self, profile: Profile | None) -> None:
        """Update optional cookiefile for authenticated yt-dlp stream extraction."""
        with self._lock:
            self._remove_cookie_file_unlocked()
            self._cache.clear()
            if profile and profile.is_authenticated and profile.auth_type == "browser":
                netscape = profile.export_netscape_cookies()
                if netscape:
                    try:
                        fd, tmp_name = tempfile.mkstemp(prefix="ytmgnome_ck_", suffix=".txt")
                        os.chmod(tmp_name, 0o600)
                        with os.fdopen(fd, "w", encoding="utf-8") as fh:
                            fh.write(netscape)
                        self._cookie_file = Path(tmp_name)
                    except Exception:
                        self._cookie_file = None

    def _remove_cookie_file_unlocked(self) -> None:
        if self._cookie_file is not None:
            with contextlib.suppress(OSError):
                self._cookie_file.unlink()
            self._cookie_file = None

    def shutdown(self) -> None:
        with self._lock:
            self._remove_cookie_file_unlocked()
            self._cache.clear()

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()

    def invalidate(self, video_id: str) -> None:
        with self._lock:
            keys = [k for k in self._cache if k[0] == video_id]
            for k in keys:
                self._cache.pop(k, None)

    def prefetch(self, video_id: str, want_video: bool = False, max_height: str = "720") -> None:
        """Resolve in the background so the next track starts instantly."""
        if not video_id:
            return

        def _run() -> None:
            with contextlib.suppress(Exception):
                self.resolve(video_id, want_video=want_video, max_height=max_height)

        threading.Thread(target=_run, name="ytmg-prefetch", daemon=True).start()

    def resolve(
        self,
        video_id: str,
        want_video: bool = False,
        max_height: str = "720",
    ) -> StreamInfo:
        """Resolve direct playable stream URL(s) suitable for GStreamer.

        Concurrent requests for the same stream (e.g. a prefetch racing the actual play) share
        a single yt-dlp extraction.
        """
        cache_key = (video_id, want_video, max_height if want_video else "audio")
        with self._lock:
            cached = self._cache.get(cache_key)
            if cached and cached.expires_at > time.time():
                return cached
            event = self._inflight.get(cache_key)
            owner = event is None
            if event is None:
                event = threading.Event()
                self._inflight[cache_key] = event

        if not owner:
            event.wait(timeout=45)
            with self._lock:
                cached = self._cache.get(cache_key)
                if cached and cached.expires_at > time.time():
                    return cached
            # The other extraction failed: try ourselves.
            return self._resolve_uncached(video_id, want_video, max_height, cache_key)

        try:
            return self._resolve_uncached(video_id, want_video, max_height, cache_key)
        finally:
            with self._lock:
                self._inflight.pop(cache_key, None)
            event.set()

    def _resolve_uncached(
        self,
        video_id: str,
        want_video: bool,
        max_height: str,
        cache_key: tuple[str, bool, str],
    ) -> StreamInfo:
        now = time.time()
        with self._lock:
            cookie_path = str(self._cookie_file) if self._cookie_file and self._cookie_file.is_file() else None

        if want_video:
            fmt = (
                f"bestvideo[height<={max_height}][protocol=https]"
                f"+bestaudio[protocol=https]"
                f"/bestvideo[height<={max_height}][protocol^=http][protocol!=m3u8_native]"
                f"+bestaudio[protocol^=http][protocol!=m3u8_native]"
                f"/best[height<={max_height}][acodec!=none][vcodec!=none]"
                f"/best[acodec!=none]"
                f"/best"
            )
        else:
            fmt = (
                "bestaudio[protocol=https]"
                "/bestaudio[protocol^=http][protocol!=m3u8_native]"
                "/bestaudio/best"
            )

        base_opts: dict[str, Any] = {
            "format": fmt,
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "skip_download": True,
            "extract_flat": False,
            "socket_timeout": 15,
        }

        url_target = (
            f"https://www.youtube.com/watch?v={video_id}"
            if want_video
            else f"https://music.youtube.com/watch?v={video_id}"
        )

        # Anonymous extraction first: it is fast (~1 s) and works for virtually everything.
        # With a cookiefile yt-dlp switches to player clients that need a JavaScript runtime
        # for the signature challenge, which failed with "Requested format is not available"
        # on every track and added 2-3 s before playback. Cookies are only a fallback now
        # (age-restricted / account-only videos).
        info: dict[str, Any] = {}
        first_error: Exception | None = None
        try:
            with yt_dlp.YoutubeDL(cast(Any, base_opts)) as ydl:
                info = ydl.extract_info(url_target, download=False) or {}
        except Exception as exc:
            first_error = exc
            info = {}

        if not info and cookie_path:
            opts_auth = dict(base_opts)
            opts_auth["cookiefile"] = cookie_path
            try:
                with yt_dlp.YoutubeDL(cast(Any, opts_auth)) as ydl:
                    info = ydl.extract_info(url_target, download=False) or {}
            except Exception:
                info = {}

        if not info:
            if first_error is not None:
                raise first_error
            raise RuntimeError(f"Geen afspeelbare stream gevonden voor {video_id}")

        audio_url = ""
        video_url = ""
        acodec = ""
        vcodec = ""
        bitrate = 0
        height = 0
        http_headers: dict[str, str] = {}

        raw_fmts = info.get("requested_formats")
        req_fmts = list(raw_fmts) if raw_fmts is not None else []
        if len(req_fmts) >= 2:
            for f in req_fmts:
                vc = str(f.get("vcodec") or "none")
                ac = str(f.get("acodec") or "none")
                if not http_headers and isinstance(f.get("http_headers"), dict):
                    http_headers = {str(k): str(v) for k, v in f["http_headers"].items()}
                if vc != "none" and not video_url:
                    video_url = str(f.get("url") or "")
                    vcodec = vc
                    height = int(f.get("height") or 0)
                if ac != "none" and not audio_url:
                    audio_url = str(f.get("url") or "")
                    acodec = ac
                    bitrate = int(f.get("abr") or f.get("tbr") or 0)
        else:
            single_url = str(info.get("url") or "")
            vc = str(info.get("vcodec") or "none")
            ac = str(info.get("acodec") or "none")
            if isinstance(info.get("http_headers"), dict):
                http_headers = {str(k): str(v) for k, v in info["http_headers"].items()}
            if vc != "none" and ac != "none":
                video_url = single_url
                audio_url = ""
                vcodec = vc
                acodec = ac
                height = int(info.get("height") or 0)
                bitrate = int(info.get("abr") or info.get("tbr") or 0)
            elif vc != "none" and not want_video:
                audio_url = single_url
                acodec = ac
                bitrate = int(info.get("abr") or info.get("tbr") or 0)
            elif vc != "none":
                video_url = single_url
                vcodec = vc
                height = int(info.get("height") or 0)
            else:
                audio_url = single_url
                acodec = ac
                bitrate = int(info.get("abr") or info.get("tbr") or 0)

        if not audio_url and not video_url:
            raise RuntimeError(f"Geen afspeelbare stream gevonden voor {video_id}")

        has_video = bool(video_url)
        v_short = vcodec.split(".")[0] if vcodec and vcodec != "none" else ""
        a_short = acodec.split(".")[0] if acodec and acodec != "none" else ""
        codec_desc = (
            f"{v_short} + {a_short}".strip(" +")
            if has_video
            else str(a_short or info.get("ext") or "")
        )
        res = f"{height}p" if height and has_video else ("Audio" if not has_video else "")
        duration = int(info.get("duration") or 0)

        # Compute expiry clamped to actual YouTube CDN URL expiration
        expires_at = now + self.CACHE_TTL
        for u in (audio_url, video_url):
            exp = _parse_url_expiry(u)
            if exp is not None:
                expires_at = min(expires_at, max(now + 60.0, exp - 120.0))

        stream = StreamInfo(
            video_id=video_id,
            audio_url=audio_url,
            video_url=video_url,
            is_video=has_video,
            codec=codec_desc,
            bitrate_kbps=bitrate,
            resolution=res,
            duration_seconds=duration,
            expires_at=expires_at,
            http_headers=http_headers,
        )

        with self._lock:
            self._cache[cache_key] = stream
        return stream
