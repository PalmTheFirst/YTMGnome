"""Educational Track / Artist / Album knowledge service for the Left Mini Player.

Combines YouTube Music metadata (artist bio, subscribers, related artists, album
release year, album tracklist, song details) with Wikipedia summaries (Dutch/English)
fetched concurrently for fast UI loading.
"""

from __future__ import annotations

import re
import threading
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

import requests

from ytmgnome.services.ytmusic_service import YTMusicService, best_thumbnail, normalize_track


@dataclass
class TrackKnowledge:
    video_id: str
    # Track insights
    track_title: str = ""
    track_year: str = ""
    track_views: str = ""
    track_category: str = ""
    track_wiki_summary: str = ""
    track_wiki_url: str = ""
    # Artist insights
    artist_id: str = ""
    artist_name: str = ""
    artist_avatar: str = ""
    artist_subscribers: str = ""
    artist_bio: str = ""
    artist_wiki_summary: str = ""
    artist_wiki_desc: str = ""
    artist_wiki_url: str = ""
    related_artists: list[dict[str, Any]] = field(default_factory=list)
    artist_top_songs: list[dict[str, Any]] = field(default_factory=list)
    # Album insights
    album_id: str = ""
    album_title: str = ""
    album_cover: str = ""
    album_year: str = ""
    album_type: str = ""
    album_track_count: int = 0
    album_description: str = ""
    album_wiki_summary: str = ""
    album_tracks: list[dict[str, Any]] = field(default_factory=list)


def _clean_song_title(title: str) -> str:
    s = re.sub(r"\s*[\(\[].*?[\)\]]", "", title or "")
    return s.strip() or (title or "").strip()


def _significant_words(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]{3,}", text.lower())
    stop = {"the", "and", "for", "van", "het", "een", "feat", "with", "song", "album", "music", "single"}
    return {w for w in words if w not in stop}


def _wiki_summary(
    search_query: str,
    must_match_title: str,
    langs: tuple[str, ...] = ("nl", "en"),
    qualifier: str = "",
) -> tuple[str, str, str]:
    """Fetch (extract, short_description, page_url) from Wikipedia with strict title matching."""
    if not search_query or len(search_query.strip()) < 2:
        return "", "", ""

    headers = {"User-Agent": "YTMGnome/1.0 (GNOME Desktop YouTube Music Client)"}
    target_words = _significant_words(must_match_title)
    target_lower = must_match_title.strip().lower()

    for lang in langs:
        try:
            q = f"{search_query} {qualifier}".strip() if qualifier else search_query.strip()
            r = requests.get(
                f"https://{lang}.wikipedia.org/w/api.php",
                params={
                    "action": "query",
                    "list": "search",
                    "srsearch": q,
                    "srlimit": 4,
                    "format": "json",
                },
                headers=headers,
                timeout=5,
            )
            if not r.ok:
                continue
            hits = r.json().get("query", {}).get("search", [])
            if not hits:
                continue

            best_title = ""
            for h in hits:
                cand = h.get("title", "")
                cand_l = cand.lower()
                # Strip disambiguation parens like "(song)" or "(band)"
                cand_base = re.sub(r"\s*\([^)]*\)\s*", "", cand_l).strip()
                if cand_base == target_lower or target_lower in cand_base:
                    best_title = cand
                    break
                if target_words:
                    cand_words = _significant_words(cand_base)
                    overlap = len(target_words & cand_words) / max(1, len(target_words))
                    if overlap >= 0.7:
                        best_title = cand
                        break

            if not best_title:
                continue

            encoded = urllib.parse.quote(best_title.replace(" ", "_"), safe="")
            sr = requests.get(
                f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/{encoded}",
                headers=headers,
                timeout=5,
            )
            if sr.ok:
                data = sr.json()
                if data.get("type") == "disambiguation":
                    continue
                extract = (data.get("extract") or "").strip()
                desc = (data.get("description") or "").strip()
                url = data.get("content_urls", {}).get("desktop", {}).get("page", "")
                if extract and len(extract) > 40:
                    return extract, desc, url
        except Exception:
            continue

    return "", "", ""


def _format_views(views_raw: Any) -> str:
    try:
        n = int(str(views_raw).replace(",", "").replace(".", ""))
        if n >= 1_000_000_000:
            return f"{n / 1_000_000_000:.1f} mld weergaven"
        if n >= 1_000_000:
            return f"{n / 1_000_000:.1f} mln weergaven"
        if n >= 1_000:
            return f"{n / 1_000:.1f}K weergaven"
        return f"{n} weergaven"
    except Exception:
        return str(views_raw) if views_raw else ""


class KnowledgeService:
    """Fetches rich educational context for the currently playing track, artist, and album."""

    def __init__(self, ytm: YTMusicService) -> None:
        self._ytm = ytm
        self._lock = threading.Lock()
        self._cache: dict[str, TrackKnowledge] = {}

    def get_knowledge(self, track: dict[str, Any]) -> TrackKnowledge:
        video_id = track.get("videoId") or ""
        with self._lock:
            if video_id and video_id in self._cache:
                return self._cache[video_id]

        k = TrackKnowledge(
            video_id=video_id,
            track_title=track.get("title") or "",
            album_id=track.get("album_id") or "",
            album_title=track.get("album_name") or "",
        )

        artists = track.get("artists") or []
        if artists:
            k.artist_name = artists[0].get("name", "")
            k.artist_id = artists[0].get("id", "")
        elif track.get("artist_text"):
            k.artist_name = str(track["artist_text"]).split(",")[0].strip()

        # Phase 1: Fetch song details and watch-playlist metadata in parallel
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="know") as pool:
            f_song = pool.submit(self._ytm.get_song, video_id) if video_id else None
            f_wp = (
                pool.submit(self._ytm.get_watch_playlist, video_id, None, 1)
                if video_id and (not k.artist_id or not k.album_id)
                else None
            )

            if f_song is not None:
                try:
                    song = f_song.result()
                    vd = song.get("videoDetails") or {}
                    mf = song.get("microformat", {}).get("microformatDataRenderer", {})
                    if vd.get("viewCount"):
                        k.track_views = _format_views(vd["viewCount"])
                    if not k.artist_name and vd.get("author"):
                        k.artist_name = vd["author"]
                    if not k.artist_id and vd.get("channelId"):
                        k.artist_id = vd["channelId"]
                    pub = mf.get("publishDate") or mf.get("uploadDate") or ""
                    if pub:
                        k.track_year = str(pub)[:4]
                    k.track_category = mf.get("category") or ""
                except Exception:
                    pass

            if f_wp is not None:
                try:
                    wp = f_wp.result()
                    wp_tracks = wp.get("tracks") or []
                    if wp_tracks:
                        t0 = normalize_track(wp_tracks[0])
                        if not k.artist_id and t0["artists"]:
                            k.artist_id = t0["artists"][0].get("id", "")
                        if not k.album_id and t0["album_id"]:
                            k.album_id = t0["album_id"]
                            k.album_title = k.album_title or t0["album_name"]
                except Exception:
                    pass

            # Phase 2: Fetch Artist, Album, and Wikipedia summaries concurrently
            f_art = pool.submit(self._ytm.get_artist, k.artist_id) if k.artist_id else None
            f_alb = pool.submit(self._ytm.get_album, k.album_id) if k.album_id else None

            def _fetch_artist_wiki(name: str) -> tuple[str, str, str]:
                s, d, u = _wiki_summary(name, must_match_title=name, langs=("nl", "en"), qualifier="muziek")
                if not s:
                    s, d, u = _wiki_summary(name, must_match_title=name, langs=("nl", "en"))
                return s, d, u

            f_art_wiki = pool.submit(_fetch_artist_wiki, k.artist_name) if k.artist_name else None
            clean_title = _clean_song_title(k.track_title)
            f_trk_wiki = (
                pool.submit(
                    _wiki_summary,
                    f"{clean_title} {k.artist_name}",
                    clean_title,
                    ("nl", "en"),
                    "song",
                )
                if clean_title and k.artist_name
                else None
            )
            f_alb_wiki = (
                pool.submit(
                    _wiki_summary,
                    f"{k.album_title} {k.artist_name}",
                    k.album_title,
                    ("nl", "en"),
                    "album",
                )
                if k.album_title and k.album_title.lower() != clean_title.lower()
                else None
            )

            if f_art is not None:
                try:
                    art = f_art.result()
                    k.artist_name = art.get("name") or k.artist_name
                    k.artist_bio = (art.get("description") or "").strip()
                    k.artist_subscribers = art.get("subscribers") or ""
                    k.artist_avatar = best_thumbnail(art.get("thumbnails"), 240)
                    k.related_artists = (art.get("related") or {}).get("results", [])[:8]
                    raw_songs = (art.get("songs") or {}).get("results", [])[:5]
                    k.artist_top_songs = [normalize_track(s) for s in raw_songs if s.get("videoId")]
                except Exception:
                    pass

            if f_alb is not None:
                try:
                    alb = f_alb.result()
                    k.album_title = alb.get("title") or k.album_title
                    k.album_year = str(alb.get("year") or k.track_year or "")
                    k.album_type = alb.get("type") or "Album"
                    k.album_cover = best_thumbnail(alb.get("thumbnails"), 240)
                    k.album_description = (alb.get("description") or "").strip()
                    raw_tracks = alb.get("tracks") or []
                    k.album_track_count = int(alb.get("trackCount") or len(raw_tracks))
                    k.album_tracks = []
                    for tr in raw_tracks:
                        nt = normalize_track(tr)
                        if not nt["thumbnail"]:
                            nt["thumbnail"] = k.album_cover
                        if not nt["thumbnail_hd"]:
                            nt["thumbnail_hd"] = k.album_cover
                        if not nt["album_name"]:
                            nt["album_name"] = k.album_title
                        if not nt["album_id"]:
                            nt["album_id"] = k.album_id
                        k.album_tracks.append(nt)
                    if k.album_year and not k.track_year:
                        k.track_year = k.album_year
                except Exception:
                    pass

            if f_art_wiki is not None:
                try:
                    k.artist_wiki_summary, k.artist_wiki_desc, k.artist_wiki_url = f_art_wiki.result()
                except Exception:
                    pass

            if f_trk_wiki is not None:
                try:
                    tsum, _, turl = f_trk_wiki.result()
                    if tsum and tsum[:60] != k.artist_wiki_summary[:60]:
                        k.track_wiki_summary = tsum
                        k.track_wiki_url = turl
                except Exception:
                    pass

            if f_alb_wiki is not None:
                try:
                    asum, _, _ = f_alb_wiki.result()
                    if (
                        asum
                        and asum[:60] != k.artist_wiki_summary[:60]
                        and asum[:60] != k.track_wiki_summary[:60]
                    ):
                        k.album_wiki_summary = asum
                except Exception:
                    pass

        # Only cache if we got meaningful metadata
        has_data = bool(
            k.artist_bio
            or k.artist_wiki_summary
            or k.track_wiki_summary
            or k.album_tracks
            or k.track_views
        )
        if video_id and has_data:
            with self._lock:
                self._cache[video_id] = k
        return k
