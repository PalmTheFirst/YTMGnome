"""Stream extraction via yt-dlp with HD separate DASH video+audio and audio-only support."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any, cast

import yt_dlp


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

    @property
    def url(self) -> str:
        return self.video_url or self.audio_url


class StreamResolver:
    """Resolves direct playable audio & HD video+audio stream URLs for YouTube / YT Music."""

    CACHE_TTL = 3 * 3600  # 3 hours

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cache: dict[tuple[str, bool, str], StreamInfo] = {}

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()

    def resolve(
        self,
        video_id: str,
        want_video: bool = False,
        max_height: str = "720",
    ) -> StreamInfo:
        """Resolve direct playable stream URL(s) suitable for GStreamer."""
        cache_key = (video_id, want_video, max_height if want_video else "audio")
        now = time.time()
        with self._lock:
            cached = self._cache.get(cache_key)
            if cached and cached.expires_at > now:
                return cached

        if want_video:
            fmt = (
                f"bestvideo[height<={max_height}][protocol^=http][protocol!=m3u8_native]"
                f"+bestaudio[protocol^=http][protocol!=m3u8_native]"
                f"/bestvideo[height<={max_height}]+bestaudio"
                f"/best[height<={max_height}]"
                f"/best"
            )
        else:
            fmt = (
                "bestaudio[protocol^=http][protocol!=m3u8_native]"
                "/bestaudio/best"
            )

        ydl_opts: dict[str, Any] = {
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

        with yt_dlp.YoutubeDL(cast(Any, ydl_opts)) as ydl:
            info = ydl.extract_info(url_target, download=False) or {}

        audio_url = ""
        video_url = ""
        acodec = ""
        vcodec = ""
        bitrate = 0
        height = 0

        raw_fmts = info.get("requested_formats")
        req_fmts = list(raw_fmts) if raw_fmts is not None else []
        if len(req_fmts) >= 2:
            for f in req_fmts:
                vc = str(f.get("vcodec") or "none")
                ac = str(f.get("acodec") or "none")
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
            if vc != "none" and ac != "none":
                video_url = single_url
                audio_url = ""
                vcodec = vc
                acodec = ac
                height = int(info.get("height") or 0)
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

        stream = StreamInfo(
            video_id=video_id,
            audio_url=audio_url,
            video_url=video_url,
            is_video=has_video,
            codec=codec_desc,
            bitrate_kbps=bitrate,
            resolution=res,
            duration_seconds=duration,
            expires_at=now + self.CACHE_TTL,
        )

        with self._lock:
            self._cache[cache_key] = stream
        return stream
