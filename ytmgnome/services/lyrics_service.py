"""Multi-source synced lyrics service (LRCLIB + YouTube Music timed lyrics + deduplicated in-flight lookups)."""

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


def _norm_words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]{2,}", text.lower()))


class LyricsService:
    """Fetches synced lyrics from LRCLIB first, falling back to YouTube Music timed/plain lyrics."""

    def __init__(self, ytm: YTMusicService) -> None:
        self._ytm = ytm
        self._lock = threading.Lock()
        self._cache: dict[str, LyricsResult] = {}
        self._inflight: dict[str, threading.Event] = {}

    def get_lyrics(
        self,
        video_id: str,
        title: str,
        artist: str,
        album: str = "",
        duration_sec: int = 0,
    ) -> LyricsResult:
        # Deduplicate concurrent requests for the same track (Sidebar + StageView)
        wait_event: threading.Event | None = None
        with self._lock:
            if video_id in self._cache:
                return self._cache[video_id]
            if video_id in self._inflight:
                wait_event = self._inflight[video_id]
            else:
                self._inflight[video_id] = threading.Event()

        if wait_event is not None:
            wait_event.wait(timeout=15.0)
            with self._lock:
                if video_id in self._cache:
                    return self._cache[video_id]
            return LyricsResult()

        try:
            # 1. Try LRCLIB exact / search (best synced LRC coverage)
            result = self._fetch_lrclib(title, artist, album, duration_sec)

            # 2. Try YouTube Music built-in lyrics (timed or plain) if not synced yet
            if not result or not result.synced:
                ytm_res = self._fetch_ytmusic_lyrics(video_id)
                if ytm_res and (ytm_res.synced or not result):
                    result = ytm_res

            if not result:
                result = LyricsResult(synced=False, plain_text="", source="")

            # Only cache positive results (or instrumental) so transient network failures can retry
            if result.synced or result.plain_text or result.instrumental:
                with self._lock:
                    self._cache[video_id] = result
            return result
        finally:
            with self._lock:
                ev = self._inflight.pop(video_id, None)
                if ev is not None:
                    ev.set()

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

        # 1b. Fuzzy search fallback with artist/title/duration verification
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
                    want_title_words = _norm_words(clean_title)
                    want_artist_words = _norm_words(primary_artist)
                    filtered: list[dict[str, Any]] = []
                    for it in items:
                        if not isinstance(it, dict):
                            continue
                        if duration_sec > 0 and it.get("duration"):
                            if abs(float(it["duration"]) - duration_sec) > 20.0:
                                continue
                        cand_t = _norm_words(str(it.get("trackName") or ""))
                        cand_a = _norm_words(str(it.get("artistName") or ""))
                        if want_title_words and not (want_title_words & cand_t):
                            continue
                        if want_artist_words and cand_a and not (want_artist_words & cand_a):
                            continue
                        filtered.append(it)

                    if filtered:
                        synced_items = [i for i in filtered if i.get("syncedLyrics")]
                        candidates = synced_items or filtered
                        if duration_sec > 0:
                            candidates.sort(
                                key=lambda i: abs(float(i.get("duration") or 0) - duration_sec)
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
