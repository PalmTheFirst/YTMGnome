"""Thread-safe YouTube Music API service with Home Mood Chips, Quick Picks, Discovery, OAuth & Brand Account support."""

from __future__ import annotations

import contextlib
import threading
from pathlib import Path
from typing import Any, cast

from ytmusicapi import OAuthCredentials, YTMusic
from ytmusicapi.navigation import SINGLE_COLUMN_TAB, nav
from ytmusicapi.parsers.browsing import parse_mixed_content

from ytmgnome.config import get_profiles_dir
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
    sorted_t = sorted(valid, key=lambda t: int(t.get("width") or 0))
    for t in sorted_t:
        if int(t.get("width") or 0) >= min_width:
            return str(t["url"])
    return str(sorted_t[-1]["url"])


def _parse_duration(dur: Any) -> int:
    if isinstance(dur, (int, float)):
        return max(0, int(dur))
    text = str(dur or "").strip()
    if not text:
        return 0
    if text.isdigit():
        return int(text)
    if ":" not in text:
        return 0
    try:
        parts = [int(p) for p in text.split(":")]
        if len(parts) == 2:
            return parts[0] * 60 + parts[1]
        if len(parts) == 3:
            return parts[0] * 3600 + parts[1] * 60 + parts[2]
    except Exception:
        pass
    return 0


def normalize_track(item: dict[str, Any]) -> dict[str, Any]:
    """Idempotently normalize any song/video/watch-item dict into a consistent track dict."""
    if item.get("_normalized"):
        out = dict(item)
        out["duration_seconds"] = _parse_duration(out.get("duration_seconds"))
        return out

    artists_raw = item.get("artists") or []
    artists: list[dict[str, str]] = []
    if isinstance(artists_raw, list):
        for a in artists_raw:
            if isinstance(a, dict) and a.get("name"):
                artists.append({"name": str(a["name"]), "id": str(a.get("id") or "")})
            elif isinstance(a, str) and a:
                artists.append({"name": a, "id": ""})

    if not artists and item.get("author"):
        author = item["author"]
        if isinstance(author, dict) and author.get("name"):
            artists = [{"name": str(author["name"]), "id": str(author.get("id") or "")}]
        elif isinstance(author, str) and author:
            artists = [{"name": author, "id": ""}]

    artist_text = (
        str(item.get("artist_text") or "")
        or ", ".join(a["name"] for a in artists)
        or "Onbekende artiest"
    )

    album_raw = item.get("album")
    album_name = str(item.get("album_name") or "")
    album_id = str(item.get("album_id") or "")
    if isinstance(album_raw, dict):
        album_name = str(album_raw.get("name") or album_name)
        album_id = str(album_raw.get("id") or album_id)
    elif isinstance(album_raw, str) and not album_name:
        album_name = album_raw

    thumbs = item.get("thumbnails") or item.get("thumbnail") or []
    thumb_std = best_thumbnail(thumbs, 220)
    thumb_hd = str(item.get("thumbnail_hd") or "") or best_thumbnail(thumbs, 500) or thumb_std

    duration = str(item.get("duration") or item.get("length") or "")
    raw_dur_sec = item.get("duration_seconds")
    duration_sec = _parse_duration(raw_dur_sec) if raw_dur_sec is not None else _parse_duration(duration)

    return {
        "_normalized": True,
        "videoId": str(item.get("videoId") or ""),
        "title": str(item.get("title") or "Onbekend nummer"),
        "artists": artists,
        "artist_text": artist_text,
        "album_name": album_name,
        "album_id": album_id,
        "thumbnail": thumb_std,
        "thumbnail_hd": thumb_hd,
        "duration": duration,
        "duration_seconds": duration_sec,
        "videoType": str(item.get("videoType") or ""),
        "resultType": str(item.get("resultType") or "song"),
        "likeStatus": str(item.get("likeStatus") or "INDIFFERENT"),
        "views": str(item.get("views") or ""),
        "isExplicit": bool(item.get("isExplicit", False)),
    }


def _extract_continuation_token(container: dict[str, Any]) -> str:
    """Extract next continuation token from either legacy continuations or continuationItemRenderer."""
    continuations = container.get("continuations")
    if isinstance(continuations, list) and continuations:
        first = continuations[0]
        if isinstance(first, dict):
            tok = first.get("nextContinuationData", {}).get("continuation")
            if tok:
                return str(tok)
    contents = container.get("contents")
    if isinstance(contents, list):
        for el in reversed(contents):
            if isinstance(el, dict) and "continuationItemRenderer" in el:
                tok = (
                    el["continuationItemRenderer"]
                    .get("continuationEndpoint", {})
                    .get("continuationCommand", {})
                    .get("token")
                )
                if tok:
                    return str(tok)
    return ""


class YTMusicService:
    """Wraps ytmusicapi.YTMusic with thread-safe profile switching (Browser + OAuth + Brand Accounts)."""

    def __init__(self, language: str = "nl", location: str = "NL") -> None:
        self._lock = threading.RLock()
        self._language = language
        self._location = location
        self._profile: Profile = make_guest_profile()
        self._auth_active: bool = False
        self._last_auth_error: str = ""
        self._yt: YTMusic = self._build_guest_client()

    def _client(self) -> YTMusic:
        with self._lock:
            return self._yt

    @property
    def language(self) -> str:
        with self._lock:
            return self._language

    @property
    def location(self) -> str:
        with self._lock:
            return self._location

    @property
    def profile(self) -> Profile:
        with self._lock:
            return self._profile

    @property
    def is_authenticated(self) -> bool:
        with self._lock:
            return self._auth_active and self._profile.is_authenticated

    @property
    def last_auth_error(self) -> str:
        with self._lock:
            return self._last_auth_error

    def _build_guest_client(self) -> YTMusic:
        try:
            return YTMusic(language=self._language, location=self._location)
        except Exception:
            try:
                return YTMusic(language=self._language)
            except Exception:
                return YTMusic()

    def _build_client(self, profile: Profile) -> tuple[YTMusic, bool, str]:
        """Build a YTMusic instance for profile. Never raises on broken/expired credentials."""
        if not profile.is_authenticated:
            return self._build_guest_client(), False, ""

        user_id = profile.brand_account_id.strip() or None

        if profile.auth_type == "oauth":
            if not profile.oauth_client_id or not profile.oauth_client_secret:
                return (
                    self._build_guest_client(),
                    False,
                    "OAuth Client ID of Client Secret ontbreekt voor dit profiel.",
                )
            oauth_path: Path = get_profiles_dir() / f"{profile.id}.oauth.json"
            auth_arg: Any = str(oauth_path) if oauth_path.is_file() else dict(profile.oauth_token)
            creds = OAuthCredentials(
                client_id=profile.oauth_client_id,
                client_secret=profile.oauth_client_secret,
            )
            for kwargs in (
                {"language": self._language, "location": self._location},
                {"language": self._language},
            ):
                try:
                    yt = YTMusic(auth=auth_arg, oauth_credentials=creds, user=user_id, **kwargs)
                    return yt, True, ""
                except Exception as exc:
                    last_err = str(exc)
            return self._build_guest_client(), False, last_err

        # Browser cookie auth (includes freshly generated Authorization: SAPISIDHASH)
        headers = profile.get_ytmusic_headers()
        if not headers:
            return (
                self._build_guest_client(),
                False,
                "Profiel bevat geen geldige YouTube-cookies meer.",
            )
        last_err = ""
        for kwargs in (
            {"language": self._language, "location": self._location},
            {"language": self._language},
        ):
            try:
                yt = YTMusic(auth=headers, user=user_id, **kwargs)
                return yt, True, ""
            except Exception as exc:
                last_err = str(exc)
        return self._build_guest_client(), False, last_err

    def set_profile(self, profile: Profile) -> bool:
        new_yt, auth_ok, err = self._build_client(profile)
        with self._lock:
            self._profile = profile
            self._yt = new_yt
            self._auth_active = auth_ok
            self._last_auth_error = err
        return auth_ok or profile.is_guest

    def set_language_location(self, language: str, location: str) -> None:
        with self._lock:
            self._language = language
            self._location = location
            prof = self._profile
        self.set_profile(prof)

    def get_account_info(self) -> dict[str, Any] | None:
        if not self.is_authenticated:
            return None
        try:
            info = self._client().get_account_info()
            return dict(info) if isinstance(info, dict) else None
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

        chips: list[dict[str, Any]] = []
        sections: list[dict[str, Any]] = []

        try:
            resp = yt._send_request("browse", body)
        except Exception:
            if not chip_params:
                return [], yt.get_home(limit=limit) or []
            raise

        # Extract Mood filter chips from chipCloudRenderer
        with contextlib.suppress(Exception):
            tabs = (
                resp.get("contents", {})
                .get("singleColumnBrowseResultsRenderer", {})
                .get("tabs", [])
            )
            if tabs and isinstance(tabs[0], dict):
                header = (
                    tabs[0]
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

        # Parse home sections + follow continuations
        try:
            section_list = nav(resp, [*SINGLE_COLUMN_TAB, "sectionListRenderer"])
            results = section_list.get("contents", [])
            parsed = parse_mixed_content(results)
            sections.extend(s for s in parsed if isinstance(s, dict))

            token = _extract_continuation_token(section_list)
            fetched = 1
            while token and fetched < limit:
                try:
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
                        sections.extend(s for s in parse_mixed_content(c_items) if isinstance(s, dict))
                    token = _extract_continuation_token(c_sec)
                    fetched += 1
                except Exception:
                    break
        except Exception:
            if not chip_params:
                with contextlib.suppress(Exception):
                    sections = yt.get_home(limit=limit) or []

        return chips, sections

    def get_mood_categories(self) -> dict[str, list[dict[str, str]]]:
        try:
            res = self._client().get_mood_categories()
            return res if isinstance(res, dict) else {}
        except Exception:
            return {}

    def get_mood_playlists(self, params: str) -> list[dict[str, Any]]:
        res = self._client().get_mood_playlists(params)
        return res if isinstance(res, list) else []

    def get_explore(self) -> dict[str, Any]:
        try:
            res = self._client().get_explore()
            return res if isinstance(res, dict) else {}
        except Exception:
            return {}

    def get_charts(self, country: str | None = None) -> dict[str, Any]:
        yt = self._client()
        target_country = country or self.location or "NL"
        try:
            res = yt.get_charts(country=target_country)
            return res if isinstance(res, dict) else {}
        except Exception:
            try:
                res = yt.get_charts(country="ZZ")
                return res if isinstance(res, dict) else {}
            except Exception:
                return {}

    def search(
        self, query: str, filter_type: str | None = None, limit: int = 25
    ) -> list[dict[str, Any]]:
        res = self._client().search(query, filter=cast(Any, filter_type), limit=limit)
        return res if isinstance(res, list) else []

    def get_search_suggestions(self, query: str) -> list[str]:
        try:
            suggestions = self._client().get_search_suggestions(query)
            return [s for s in suggestions if isinstance(s, str)]
        except Exception:
            return []

    def get_artist(self, channel_id: str) -> dict[str, Any]:
        cid = channel_id.strip()
        if cid.startswith("MPLA"):
            cid = cid[4:]
        res = self._client().get_artist(cid)
        return res if isinstance(res, dict) else {}

    def get_album(self, browse_id: str) -> dict[str, Any]:
        res = self._client().get_album(browse_id)
        return res if isinstance(res, dict) else {}

    def get_playlist(self, playlist_id: str, limit: int = 80) -> dict[str, Any]:
        pid = playlist_id.strip()
        if pid.startswith("VL"):
            pid = pid[2:]
        res = self._client().get_playlist(pid, limit=limit)
        return res if isinstance(res, dict) else {}

    def get_song(self, video_id: str) -> dict[str, Any]:
        try:
            res = self._client().get_song(video_id)
            return res if isinstance(res, dict) else {}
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
        pid = playlist_id[2:] if playlist_id and playlist_id.startswith("VL") else playlist_id
        try:
            res = self._client().get_watch_playlist(
                videoId=video_id,
                playlistId=pid,
                limit=limit,
                radio=radio,
                shuffle=shuffle,
            )
            return res if isinstance(res, dict) else {}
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
                    return str(vid)
        except Exception:
            pass
        return fallback_video_id

    # --- Authenticated Library methods ---

    def get_liked_songs(self, limit: int = 60) -> dict[str, Any]:
        res = self._client().get_liked_songs(limit=limit)
        return res if isinstance(res, dict) else {}

    def get_library_playlists(self, limit: int = 40) -> list[dict[str, Any]]:
        res = self._client().get_library_playlists(limit=limit)
        return res if isinstance(res, list) else []

    def get_library_albums(self, limit: int = 40) -> list[dict[str, Any]]:
        res = self._client().get_library_albums(limit=limit)
        return res if isinstance(res, list) else []

    def get_library_subscriptions(self, limit: int = 40) -> list[dict[str, Any]]:
        res = self._client().get_library_subscriptions(limit=limit)
        return res if isinstance(res, list) else []

    def get_history(self) -> list[dict[str, Any]]:
        res = self._client().get_history()
        return res if isinstance(res, list) else []
