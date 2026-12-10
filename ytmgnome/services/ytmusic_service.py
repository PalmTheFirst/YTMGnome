"""Thread-safe YouTube Music API service with Home Mood Chips, Quick Picks, Discovery & Brand Account support."""

from __future__ import annotations

import threading
from typing import Any, cast

from ytmusicapi import YTMusic
from ytmusicapi.navigation import SINGLE_COLUMN_TAB, nav
from ytmusicapi.parsers.browsing import parse_mixed_content

from ytmgnome.services.profiles import Profile, make_guest_profile


def best_thumbnail(thumbnails: Any, min_width: int = 200) -> str:
    """Pick a crisp thumbnail URL from a ytmusicapi thumbnails list or existing URL string."""
    if not thumbnails:
        return ""
    if isinstance(thumbnails, str):
        return thumbnails
    if isinstance(thumbnails, dict):
        thumbnails = thumbnails.get("thumbnails") or []
    if not isinstance(thumbnails, list):
        return ""
    valid = [t for t in thumbnails if isinstance(t, dict) and t.get("url")]
    if not valid:
        return ""
    sorted_t = sorted(valid, key=lambda t: t.get("width", 0))
    for t in sorted_t:
        if t.get("width", 0) >= min_width:
            return t["url"]
    return sorted_t[-1]["url"]


def normalize_track(item: dict[str, Any]) -> dict[str, Any]:
    """Idempotently normalize any song/video/watch-item dict into a consistent track dict."""
    if item.get("_normalized"):
        return dict(item)

    artists_raw = item.get("artists") or []
    artists: list[dict[str, str]] = []
    for a in artists_raw:
        if isinstance(a, dict) and a.get("name"):
            artists.append({"name": a["name"], "id": a.get("id") or ""})
        elif isinstance(a, str) and a:
            artists.append({"name": a, "id": ""})

    if not artists and item.get("author"):
        artists = [{"name": str(item["author"]), "id": ""}]

    artist_text = item.get("artist_text") or ", ".join(a["name"] for a in artists) or "Onbekende artiest"

    album_raw = item.get("album")
    album_name = item.get("album_name") or ""
    album_id = item.get("album_id") or ""
    if isinstance(album_raw, dict):
        album_name = album_raw.get("name") or album_name
        album_id = album_raw.get("id") or album_id
    elif isinstance(album_raw, str) and not album_name:
        album_name = album_raw

    thumbs = item.get("thumbnails") or item.get("thumbnail") or []
    thumb_std = best_thumbnail(thumbs, 220)
    thumb_hd = item.get("thumbnail_hd") or best_thumbnail(thumbs, 500) or thumb_std

    duration = item.get("duration") or item.get("length") or ""
    duration_sec = item.get("duration_seconds") or _parse_duration(duration)

    return {
        "_normalized": True,
        "videoId": item.get("videoId") or "",
        "title": item.get("title") or "Onbekend nummer",
        "artists": artists,
        "artist_text": artist_text,
        "album_name": album_name,
        "album_id": album_id,
        "thumbnail": thumb_std,
        "thumbnail_hd": thumb_hd,
        "duration": duration,
        "duration_seconds": duration_sec,
        "videoType": item.get("videoType") or "",
        "resultType": item.get("resultType") or "song",
        "likeStatus": item.get("likeStatus") or "INDIFFERENT",
        "views": item.get("views") or "",
        "isExplicit": bool(item.get("isExplicit", False)),
    }


def _parse_duration(dur: str) -> int:
    if not dur or ":" not in str(dur):
        return 0
    try:
        parts = [int(p) for p in str(dur).split(":")]
        if len(parts) == 2:
            return parts[0] * 60 + parts[1]
        if len(parts) == 3:
            return parts[0] * 3600 + parts[1] * 60 + parts[2]
    except Exception:
        pass
    return 0


class YTMusicService:
    """Wraps ytmusicapi.YTMusic with lock-free concurrent I/O and Brand Account profile switching."""

    def __init__(self, language: str = "nl", location: str = "NL") -> None:
        self._lock = threading.RLock()
        self._language = language
        self._location = location
        self._profile: Profile = make_guest_profile()
        self._yt: YTMusic = self._build_client(self._profile)

    def _client(self) -> YTMusic:
        with self._lock:
            return self._yt

    @property
    def profile(self) -> Profile:
        return self._profile

    @property
    def is_authenticated(self) -> bool:
        return self._profile.is_authenticated

    def _build_client(self, profile: Profile) -> YTMusic:
        if profile.is_authenticated:
            headers = profile.get_ytmusic_headers()
            user_id = profile.brand_account_id.strip() or None
            try:
                return YTMusic(
                    auth=headers,
                    user=user_id,
                    language=self._language,
                    location=self._location,
                )
            except Exception:
                return YTMusic(
                    auth=headers,
                    user=user_id,
                    language=self._language,
                )
        try:
            return YTMusic(language=self._language, location=self._location)
        except Exception:
            return YTMusic(language=self._language)

    def set_profile(self, profile: Profile) -> None:
        new_yt = self._build_client(profile)
        with self._lock:
            self._profile = profile
            self._yt = new_yt

    def set_language_location(self, language: str, location: str) -> None:
        with self._lock:
            self._language = language
            self._location = location
            self._yt = self._build_client(self._profile)

    def get_account_info(self) -> dict[str, Any] | None:
        if not self.is_authenticated:
            return None
        try:
            return self._client().get_account_info()
        except Exception:
            return None

    def get_home_with_chips(
        self, chip_params: str | None = None, limit: int = 3
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Fetch YouTube Music Home page with real Mood filter chips + parsed shelves."""
        yt = self._client()
        body: dict[str, Any] = {"browseId": "FEmusic_home"}
        if chip_params:
            body["params"] = chip_params

        resp = yt._send_request("browse", body)

        # Extract Mood filter chips from chipCloudRenderer
        chips: list[dict[str, Any]] = []
        try:
            header = (
                resp.get("contents", {})
                .get("singleColumnBrowseResultsRenderer", {})
                .get("tabs", [{}])[0]
                .get("tabRenderer", {})
                .get("content", {})
                .get("sectionListRenderer", {})
                .get("header", {})
            )
            raw_chips = header.get("chipCloudRenderer", {}).get("chips", [])
            for c in raw_chips:
                cr = c.get("chipCloudChipRenderer", {})
                title = "".join(
                    r.get("text", "") for r in cr.get("text", {}).get("runs", [])
                )
                params = (
                    cr.get("navigationEndpoint", {})
                    .get("browseEndpoint", {})
                    .get("params", "")
                )
                is_selected = bool(cr.get("isSelected", False))
                if title and params:
                    chips.append(
                        {
                            "title": title,
                            "params": params,
                            "is_selected": is_selected,
                        }
                    )
        except Exception:
            pass

        # Parse home sections + follow continuations
        sections: list[dict[str, Any]] = []
        try:
            section_list = nav(resp, [*SINGLE_COLUMN_TAB, "sectionListRenderer"])
            results = section_list.get("contents", [])
            sections.extend(parse_mixed_content(results))

            continuations = section_list.get("continuations", [])
            fetched = 1
            while continuations and fetched < limit:
                try:
                    token = continuations[0]["nextContinuationData"]["continuation"]
                    c_resp = yt._send_request(
                        "browse",
                        {},
                        additionalParams=f"&ctoken={token}&continuation={token}&type=next",
                    )
                    c_sec = c_resp.get("continuationContents", {}).get(
                        "sectionListContinuation", {}
                    )
                    c_items = c_sec.get("contents", [])
                    if c_items:
                        sections.extend(parse_mixed_content(c_items))
                    continuations = c_sec.get("continuations", [])
                    fetched += 1
                except Exception:
                    break
        except Exception:
            if not chip_params:
                sections = yt.get_home(limit=limit)

        return chips, sections

    def get_mood_categories(self) -> dict[str, list[dict[str, str]]]:
        return self._client().get_mood_categories()

    def get_mood_playlists(self, params: str) -> list[dict[str, Any]]:
        return self._client().get_mood_playlists(params)

    def get_explore(self) -> dict[str, Any]:
        try:
            return self._client().get_explore()
        except Exception:
            return {}

    def get_charts(self, country: str = "NL") -> dict[str, Any]:
        yt = self._client()
        try:
            return yt.get_charts(country=country)
        except Exception:
            try:
                return yt.get_charts(country="ZZ")
            except Exception:
                return {}

    def search(self, query: str, filter_type: str | None = None, limit: int = 25) -> list[dict[str, Any]]:
        try:
            return self._client().search(query, filter=cast(Any, filter_type), limit=limit)
        except Exception:
            return []

    def get_search_suggestions(self, query: str) -> list[str]:
        try:
            suggestions = self._client().get_search_suggestions(query)
            return [s for s in suggestions if isinstance(s, str)]
        except Exception:
            return []

    def get_artist(self, channel_id: str) -> dict[str, Any]:
        return self._client().get_artist(channel_id)

    def get_album(self, browse_id: str) -> dict[str, Any]:
        return self._client().get_album(browse_id)

    def get_playlist(self, playlist_id: str, limit: int = 80) -> dict[str, Any]:
        return self._client().get_playlist(playlist_id, limit=limit)

    def get_song(self, video_id: str) -> dict[str, Any]:
        try:
            return self._client().get_song(video_id)
        except Exception:
            return {}

    def get_watch_playlist(
        self,
        video_id: str | None = None,
        playlist_id: str | None = None,
        limit: int = 25,
        radio: bool = False,
        shuffle: bool = False,
    ) -> dict[str, Any]:
        try:
            return self._client().get_watch_playlist(
                videoId=video_id,
                playlistId=playlist_id,
                limit=limit,
                radio=radio,
                shuffle=shuffle,
            )
        except Exception:
            return {}

    def get_lyrics_timed(self, browse_id: str) -> dict[str, Any] | None:
        yt = self._client()
        try:
            res = yt.get_lyrics(browse_id, timestamps=True)
            return dict(res) if res else None
        except Exception:
            try:
                res = yt.get_lyrics(browse_id, timestamps=False)
                return dict(res) if res else None
            except Exception:
                return None

    def rate_song(self, video_id: str, rating: str) -> bool:
        """rating: 'LIKE', 'DISLIKE', or 'INDIFFERENT'."""
        if not self.is_authenticated:
            return False
        try:
            self._client().rate_song(video_id, cast(Any, rating))
            return True
        except Exception:
            return False

    def find_music_video(self, title: str, artist: str, fallback_video_id: str) -> str:
        """Try to find the Official Music Video (OMV) matching a song for Video mode."""
        try:
            results = self._client().search(f"{artist} {title}", filter="videos", limit=5)
            for r in results:
                vid = r.get("videoId")
                if vid:
                    return vid
        except Exception:
            pass
        return fallback_video_id

    # --- Authenticated Library methods ---

    def get_liked_songs(self, limit: int = 60) -> dict[str, Any]:
        return self._client().get_liked_songs(limit=limit)

    def get_library_playlists(self, limit: int = 40) -> list[dict[str, Any]]:
        return self._client().get_library_playlists(limit=limit)

    def get_library_albums(self, limit: int = 40) -> list[dict[str, Any]]:
        return self._client().get_library_albums(limit=limit)

    def get_library_subscriptions(self, limit: int = 40) -> list[dict[str, Any]]:
        return self._client().get_library_subscriptions(limit=limit)

    def get_history(self) -> list[dict[str, Any]]:
        return self._client().get_history()
