"""Profile and Google/YouTube Brand Account management.

Solves the common YouTube Music multi-channel / Brand Account issue:
users can log in once, discover or select their Brand Account (X-Goog-PageId /
DELEGATED_SESSION_ID), save multiple profiles, and set any Brand Account
profile as their automatic default on startup.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import requests

from ytmgnome.config import SettingsManager, get_profiles_dir

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64; rv:132.0) Gecko/20100101 Firefox/132.0"
)


@dataclass
class Profile:
    """Represents a saved YouTube Music profile (Guest, Primary Google, or Brand Account)."""

    id: str
    name: str
    is_guest: bool = False
    handle: str = ""
    avatar_url: str = ""
    # Brand account ID (X-Goog-PageId / onBehalfOfUser / DELEGATED_SESSION_ID)
    brand_account_id: str = ""
    auth_user: str = "0"
    # Raw browser headers dict compatible with ytmusicapi browser auth
    headers: dict[str, str] = field(default_factory=dict)
    # Optional list of discovered sibling channels/brand accounts for instant switching
    discovered_channels: list[dict[str, str]] = field(default_factory=list)

    @property
    def is_authenticated(self) -> bool:
        if self.is_guest:
            return False
        cookie = self.headers.get("cookie") or self.headers.get("Cookie") or ""
        return "__Secure-3PAPISID" in cookie or "SAPISID" in cookie

    def get_ytmusic_headers(self) -> dict[str, str]:
        """Return normalized headers ready for ytmusicapi browser auth."""
        if not self.is_authenticated:
            return {}
        cookie = self.headers.get("cookie") or self.headers.get("Cookie") or ""
        out = {
            "User-Agent": self.headers.get("User-Agent")
            or self.headers.get("user-agent")
            or DEFAULT_USER_AGENT,
            "Accept": "*/*",
            "Accept-Language": "nl,en-US;q=0.7,en;q=0.3",
            "Content-Type": "application/json",
            "X-Goog-AuthUser": str(self.auth_user or "0"),
            "x-origin": "https://music.youtube.com",
            "origin": "https://music.youtube.com",
            "Cookie": cookie,
        }
        if self.brand_account_id:
            out["X-Goog-PageId"] = self.brand_account_id
        return out

    def get_cookie_string(self) -> str:
        return self.headers.get("cookie") or self.headers.get("Cookie") or ""


def make_guest_profile() -> Profile:
    return Profile(
        id="guest",
        name="Gast (Niet ingelogd)",
        is_guest=True,
        handle="Openbare YouTube Music feed",
    )


def parse_raw_headers(raw_text: str) -> tuple[dict[str, str], str, str]:
    """Parse browser Request Headers (DevTools copy, curl, or JSON) into (headers, auth_user, brand_id)."""
    text = raw_text.strip()
    if not text:
        return {}, "0", ""

    # 1. JSON format (e.g. ytmusicapi browser.json)
    if text.startswith("{"):
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                lower = {k.lower(): str(v) for k, v in data.items()}
                cookie = lower.get("cookie", "")
                auth_user = lower.get("x-goog-authuser", "0")
                brand_id = lower.get("x-goog-pageid", "")
                headers = {
                    "Cookie": cookie,
                    "User-Agent": lower.get("user-agent", DEFAULT_USER_AGENT),
                    "X-Goog-AuthUser": auth_user,
                    "x-origin": "https://music.youtube.com",
                    "origin": "https://music.youtube.com",
                }
                if brand_id:
                    headers["X-Goog-PageId"] = brand_id
                return headers, auth_user, brand_id
        except Exception:
            pass

    # 2. Raw HTTP headers or cURL (-H 'Key: Value' / -b 'cookie')
    headers_map: dict[str, str] = {}

    if text.lstrip().startswith("curl "):
        for m in re.finditer(r"""(?:-H|--header)\s+['"]([^'"]+)['"]""", text):
            line = m.group(1)
            if ":" in line:
                k, v = line.split(":", 1)
                headers_map[k.strip().lower()] = v.strip()
        for m in re.finditer(r"""(?:-b|--cookie)\s+['"]([^'"]+)['"]""", text):
            headers_map["cookie"] = m.group(1).strip()
    else:
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith((":", "GET ", "POST ", "OPTIONS ")):
                continue
            if ":" in line:
                k, v = line.split(":", 1)
                headers_map[k.strip().lower()] = v.strip()

    # Fallback: user pasted just the raw cookie string
    if "cookie" not in headers_map and ("__Secure-3PAPISID=" in text or "SAPISID=" in text):
        headers_map["cookie"] = text

    cookie = headers_map.get("cookie", "")
    auth_user = headers_map.get("x-goog-authuser", "0")
    brand_id = headers_map.get("x-goog-pageid", "")
    user_agent = headers_map.get("user-agent", DEFAULT_USER_AGENT)

    result = {
        "Cookie": cookie,
        "User-Agent": user_agent,
        "X-Goog-AuthUser": auth_user,
        "x-origin": "https://music.youtube.com",
        "origin": "https://music.youtube.com",
    }
    if brand_id:
        result["X-Goog-PageId"] = brand_id
    return result, auth_user, brand_id


def _extract_sapisid(cookie: str) -> str | None:
    for key in ("__Secure-3PAPISID", "SAPISID"):
        m = re.search(rf"(?:^|;\s*){re.escape(key)}=([^;]+)", cookie)
        if m:
            return m.group(1)
    return None


def _build_sapisidhash(sapisid: str, origin: str = "https://music.youtube.com") -> str:
    ts = str(int(time.time()))
    digest = hashlib.sha1(f"{ts} {sapisid} {origin}".encode()).hexdigest()
    return f"SAPISIDHASH {ts}_{digest}"


def discover_youtube_channels(
    cookie: str,
    auth_user: str = "0",
    user_agent: str = DEFAULT_USER_AGENT,
) -> list[dict[str, str]]:
    """Query YouTube Music's account switcher endpoint to discover all Brand Accounts / Channels.

    Returns a list of dicts:
      {name, handle, avatar_url, brand_account_id, auth_user, is_selected}
    """
    sapisid = _extract_sapisid(cookie)
    if not sapisid:
        return []

    origin = "https://music.youtube.com"
    headers = {
        "User-Agent": user_agent,
        "Accept": "*/*",
        "Content-Type": "application/json",
        "Origin": origin,
        "X-Origin": origin,
        "X-Goog-AuthUser": str(auth_user or "0"),
        "Authorization": _build_sapisidhash(sapisid, origin),
        "Cookie": cookie,
    }
    body = {
        "context": {
            "client": {
                "clientName": "WEB_REMIX",
                "clientVersion": "1.20250101.01.00",
                "hl": "nl",
            }
        }
    }

    channels: list[dict[str, str]] = []
    seen_ids: set[tuple[str, str]] = set()

    def _walk(obj: Any) -> None:
        if isinstance(obj, dict):
            if "accountItem" in obj:
                item = obj["accountItem"]
                name = "".join(
                    r.get("text", "")
                    for r in item.get("accountName", {}).get("runs", [])
                ) or item.get("accountName", {}).get("simpleText", "")
                byline = "".join(
                    r.get("text", "")
                    for r in item.get("accountByline", {}).get("runs", [])
                ) or item.get("accountByline", {}).get("simpleText", "")
                thumbs = item.get("accountPhoto", {}).get("thumbnails", [])
                avatar = thumbs[-1].get("url", "") if thumbs else ""
                is_selected = bool(item.get("isSelected", False))

                tokens = (
                    item.get("serviceEndpoint", {})
                    .get("selectActiveIdentityEndpoint", {})
                    .get("supportedTokens", [])
                )
                brand_id = ""
                session_idx = str(auth_user or "0")
                for tok in tokens:
                    if "pageIdToken" in tok:
                        brand_id = str(tok["pageIdToken"].get("pageId", ""))
                sig = (brand_id, name)
                if name and sig not in seen_ids:
                    seen_ids.add(sig)
                    channels.append(
                        {
                            "name": name,
                            "handle": byline,
                            "avatar_url": avatar,
                            "brand_account_id": brand_id,
                            "auth_user": session_idx,
                            "is_selected": "1" if is_selected else "0",
                        }
                    )
            for v in obj.values():
                _walk(v)
        elif isinstance(obj, list):
            for el in obj:
                _walk(el)

    for endpoint in (
        "https://music.youtube.com/youtubei/v1/account/accounts_list?prettyPrint=false",
        "https://music.youtube.com/youtubei/v1/account/account_menu?prettyPrint=false",
    ):
        try:
            resp = requests.post(endpoint, headers=headers, json=body, timeout=10)
            if resp.ok:
                _walk(resp.json())
        except Exception:
            continue

    return channels


class ProfileManager:
    """Manages persistent profiles in ~/.config/ytmgnome/profiles/."""

    def __init__(self, settings: SettingsManager) -> None:
        self._settings = settings
        self._dir: Path = get_profiles_dir()
        self._profiles: dict[str, Profile] = {}
        self.reload()

    def reload(self) -> None:
        self._profiles = {"guest": make_guest_profile()}
        for path in sorted(self._dir.glob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                prof = Profile(
                    id=raw.get("id", path.stem),
                    name=raw.get("name", "Profiel"),
                    is_guest=bool(raw.get("is_guest", False)),
                    handle=raw.get("handle", ""),
                    avatar_url=raw.get("avatar_url", ""),
                    brand_account_id=raw.get("brand_account_id", ""),
                    auth_user=str(raw.get("auth_user", "0")),
                    headers=raw.get("headers", {}),
                    discovered_channels=raw.get("discovered_channels", []),
                )
                self._profiles[prof.id] = prof
            except Exception:
                continue

    def list_profiles(self) -> list[Profile]:
        users = [p for p in self._profiles.values() if not p.is_guest]
        users.sort(key=lambda p: p.name.lower())
        return [*users, self._profiles["guest"]]

    def get_profile(self, profile_id: str) -> Profile | None:
        return self._profiles.get(profile_id)

    def get_default_profile_id(self) -> str:
        default_id = str(self._settings.get("default_profile_id", "guest"))
        if default_id in self._profiles:
            return default_id
        for p in self.list_profiles():
            if not p.is_guest:
                return p.id
        return "guest"

    def get_default_profile(self) -> Profile:
        return self._profiles[self.get_default_profile_id()]

    def set_default_profile(self, profile_id: str) -> None:
        if profile_id in self._profiles:
            self._settings.set("default_profile_id", profile_id)

    def save_profile(self, profile: Profile, make_default: bool = False) -> Profile:
        if not profile.id or profile.id == "guest":
            profile.id = f"prof_{uuid.uuid4().hex[:10]}"
        profile.is_guest = False
        self._profiles[profile.id] = profile
        path = self._dir / f"{profile.id}.json"
        path.write_text(
            json.dumps(asdict(profile), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        if make_default:
            self.set_default_profile(profile.id)
        return profile

    def delete_profile(self, profile_id: str) -> None:
        if profile_id == "guest":
            return
        self._profiles.pop(profile_id, None)
        path = self._dir / f"{profile_id}.json"
        if path.exists():
            path.unlink()
        if self._settings.get("default_profile_id") == profile_id:
            remaining = [p.id for p in self.list_profiles() if not p.is_guest]
            self.set_default_profile(remaining[0] if remaining else "guest")

    def create_profile_from_channel(
        self,
        base_profile: Profile,
        channel: dict[str, str],
        make_default: bool = True,
    ) -> Profile:
        """Clone cookies from a base profile to create a dedicated Brand Account profile."""
        new_headers = dict(base_profile.headers)
        brand_id = channel.get("brand_account_id", "")
        if brand_id:
            new_headers["X-Goog-PageId"] = brand_id
        else:
            new_headers.pop("X-Goog-PageId", None)

        prof = Profile(
            id=f"prof_{uuid.uuid4().hex[:10]}",
            name=channel.get("name") or f"{base_profile.name} (Kanaal)",
            handle=channel.get("handle", ""),
            avatar_url=channel.get("avatar_url", ""),
            brand_account_id=brand_id,
            auth_user=channel.get("auth_user", base_profile.auth_user),
            headers=new_headers,
            discovered_channels=list(base_profile.discovered_channels),
        )
        return self.save_profile(prof, make_default=make_default)
