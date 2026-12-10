"""Multi-source synced lyrics service (LRCLIB + YouTube Music timed lyrics + plain fallback)."""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from typing import Any

import requests

from ytmgnome.services.ytmusic_service import YTMusicService

LRC_LINE_RE = re.compile(r"\[(\d{1,2}):(\d{2})(?:\.(\d{1,3}))?\]")


@dataclass
class LyricLine:
    time_sec: float
    text: str


@dataclass
class LyricsResult:
    synced: bool = False
    lines: list[LyricLine] = field(default_factory=list)
    plain_text: str = ""
    source: str = ""
    instrumental: bool = False


def parse_lrc(lrc_text: str) -> list[LyricLine]:
    """Parse standard [mm:ss.xx] LRC lyrics into sorted LyricLine objects."""
    lines: list[LyricLine] = []
    for raw_line in lrc_text.splitlines():
        matches = list(LRC_LINE_RE.finditer(raw_line))
        if not matches:
            continue
        text = LRC_LINE_RE.sub("", raw_line).strip()
        for m in matches:
            mins = int(m.group(1))
            secs = int(m.group(2))
            frac = m.group(3) or "0"
            if len(frac) == 1:
                ms = int(frac) * 100
            elif len(frac) == 2:
                ms = int(frac) * 10
            else:
                ms = int(frac[:3])
            t = mins * 60.0 + secs + ms / 1000.0
            lines.append(LyricLine(time_sec=t, text=text or "♪"))
    lines.sort(key=lambda x: x.time_sec)
    return lines


def _clean_title(title: str) -> str:
    """Strip common YouTube suffixes like (Official Video), [Lyrics], feat. etc. for better LRCLIB hits."""
    cleaned = re.sub(
        r"\s*[\(\[]\s*(official\s*(music\s*)?video|official\s*audio|lyric\s*video|lyrics|hd|4k|audio|remaster(?:ed)?(?:\s*\d{4})?|visualizer)\s*[\)\]]",
        "",
        title,
        flags=re.IGNORECASE,
    )
    return cleaned.strip()


class LyricsService:
    """Fetches synced lyrics from LRCLIB first, falling back to YouTube Music timed/plain lyrics."""

    def __init__(self, ytm: YTMusicService) -> None:
        self._ytm = ytm
        self._lock = threading.Lock()
        self._cache: dict[str, LyricsResult] = {}

    def get_lyrics(
        self,
        video_id: str,
        title: str,
        artist: str,
        album: str = "",
        duration_sec: int = 0,
    ) -> LyricsResult:
        with self._lock:
            if video_id in self._cache:
                return self._cache[video_id]

        # 1. Try LRCLIB exact / search (best synced LRC coverage)
        result = self._fetch_lrclib(title, artist, album, duration_sec)

        # 2. Try YouTube Music built-in lyrics (timed or plain) if not synced yet
        if not result or not result.synced:
            ytm_res = self._fetch_ytmusic_lyrics(video_id)
            if ytm_res and (ytm_res.synced or not result):
                result = ytm_res

        if not result:
            result = LyricsResult(
                synced=False,
                plain_text="",
                source="",
            )

        with self._lock:
            self._cache[video_id] = result
        return result

    def _fetch_lrclib(
        self, title: str, artist: str, album: str, duration_sec: int
    ) -> LyricsResult | None:
        clean_title = _clean_title(title)
        primary_artist = artist.split(",")[0].strip() if artist else ""
        headers = {"User-Agent": "YTMGnome/1.0 (https://github.com/ytmgnome)"}

        # 1a. Exact match
        try:
            params: dict[str, Any] = {
                "track_name": clean_title,
                "artist_name": primary_artist,
            }
            if album:
                params["album_name"] = album
            if duration_sec > 0:
                params["duration"] = duration_sec
            resp = requests.get(
                "https://lrclib.net/api/get",
                params=params,
                headers=headers,
                timeout=6,
            )
            if resp.status_code == 200:
                parsed = self._parse_lrclib_entry(resp.json())
                if parsed:
                    return parsed
        except Exception:
            pass

        # 1b. Fuzzy search fallback
        try:
            q = f"{primary_artist} {clean_title}".strip()
            resp = requests.get(
                "https://lrclib.net/api/search",
                params={"q": q},
                headers=headers,
                timeout=6,
            )
            if resp.status_code == 200:
                items = resp.json()
                if isinstance(items, list) and items:
                    synced_items = [i for i in items if i.get("syncedLyrics")]
                    candidates = synced_items or items
                    if duration_sec > 0:
                        candidates.sort(
                            key=lambda i: abs((i.get("duration") or 0) - duration_sec)
                        )
                    parsed = self._parse_lrclib_entry(candidates[0])
                    if parsed:
                        return parsed
        except Exception:
            pass

        return None

    def _parse_lrclib_entry(self, data: dict[str, Any]) -> LyricsResult | None:
        if not isinstance(data, dict):
            return None
        if data.get("instrumental"):
            return LyricsResult(
                synced=False,
                instrumental=True,
                plain_text="Instrumentaal nummer",
                source="LRCLIB",
            )
        synced_raw = data.get("syncedLyrics") or ""
        plain_raw = data.get("plainLyrics") or ""
        if synced_raw:
            lines = parse_lrc(synced_raw)
            if lines:
                return LyricsResult(
                    synced=True,
                    lines=lines,
                    plain_text=plain_raw or "\n".join(line.text for line in lines),
                    source="LRCLIB (Gesynchroniseerd)",
                )
        if plain_raw:
            return LyricsResult(
                synced=False,
                plain_text=plain_raw,
                source="LRCLIB",
            )
        return None

    def _fetch_ytmusic_lyrics(self, video_id: str) -> LyricsResult | None:
        try:
            watch = self._ytm.get_watch_playlist(video_id=video_id, limit=1)
            lyrics_id = watch.get("lyrics")
            if not lyrics_id:
                return None
            data = self._ytm.get_lyrics_timed(lyrics_id)
            if not data:
                return None

            raw_lyrics = data.get("lyrics")
            source = data.get("source") or "YouTube Music"
            if data.get("hasTimestamps") and isinstance(raw_lyrics, list):
                lines: list[LyricLine] = []
                for entry in raw_lyrics:
                    start_ms = getattr(entry, "start_time", None)
                    text = getattr(entry, "text", None)
                    if start_ms is None and isinstance(entry, dict):
                        start_ms = entry.get("start_time", 0)
                        text = entry.get("text", "")
                    if text is not None:
                        lines.append(
                            LyricLine(
                                time_sec=float(start_ms or 0) / 1000.0,
                                text=str(text) or "♪",
                            )
                        )
                if lines:
                    return LyricsResult(
                        synced=True,
                        lines=lines,
                        plain_text="\n".join(line.text for line in lines),
                        source=f"{source} (Gesynchroniseerd)",
                    )
            elif isinstance(raw_lyrics, str) and raw_lyrics.strip():
                return LyricsResult(
                    synced=False,
                    plain_text=raw_lyrics.strip(),
                    source=source,
                )
        except Exception:
            pass
        return None
