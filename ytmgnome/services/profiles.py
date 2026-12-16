"""Profile, Google/YouTube Brand Account, Browser Cookie & OAuth management.

Supports:
- Direct browser cookie import (Firefox, Chrome, Chromium, Brave, Edge, Vivaldi, Opera,
  LibreWolf, Zen — both native and Flatpak profiles) via yt-dlp's cookie extractor
- Google OAuth 2.0 TV/Limited-Input Device Code flow (native, no embedded webpage)
- Smart import of DevTools Request Headers, cURL, fetch(), browser.json, oauth.json,
  and Netscape cookies.txt files
- Automatic discovery & live verification of YouTube profiles and Brand Accounts
  (X-Goog-PageId / onBehalfOfUser)
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import requests

from ytmgnome.config import SettingsManager, get_profiles_dir

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

GOOGLE_DEVICE_CODE_URL = "https://oauth2.googleapis.com/device/code"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
YOUTUBE_OAUTH_SCOPE = "https://www.googleapis.com/auth/youtube"


def is_running_in_flatpak() -> bool:
    return Path("/.flatpak-info").exists()


def _chmod_private(path: Path) -> None:
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)


def _extract_cookie_value(cookie: str, name: str) -> str | None:
    m = re.search(rf"(?:^|;\s*){re.escape(name)}=([^;]+)", cookie)
    return m.group(1).strip() if m else None


def _extract_sapisid(cookie: str) -> str | None:
    for key in ("__Secure-3PAPISID", "SAPISID", "__Secure-1PAPISID"):
        val = _extract_cookie_value(cookie, key)
        if val:
            return val
    return None


def _ensure_ytmusic_cookie(cookie: str) -> str:
    """Ensure cookie contains __Secure-3PAPISID required by ytmusicapi.sapisid_from_cookie."""
    cleaned = cookie.strip()
    if not cleaned:
        return ""
    if _extract_cookie_value(cleaned, "__Secure-3PAPISID"):
        return cleaned
    sapisid = _extract_sapisid(cleaned)
    if sapisid:
        sep = "; " if not cleaned.endswith(";") else " "
        return f"{cleaned}{sep}__Secure-3PAPISID={sapisid}"
    return cleaned


def _build_sapisidhash(
    cookie_or_sapisid: str,
    origin: str = "https://music.youtube.com",
) -> str:
    """Build YouTube InnerTube Authorization header (SAPISIDHASH + 1P/3P variants when available)."""
    ts = str(int(time.time()))
    if "=" in cookie_or_sapisid:
        sapisid = _extract_sapisid(cookie_or_sapisid)
        p1 = _extract_cookie_value(cookie_or_sapisid, "__Secure-1PAPISID")
        p3 = _extract_cookie_value(cookie_or_sapisid, "__Secure-3PAPISID")
    else:
        sapisid = cookie_or_sapisid
        p1 = None
        p3 = None

    if not sapisid:
        return ""

    parts: list[str] = []
    digest = hashlib.sha1(f"{ts} {sapisid} {origin}".encode()).hexdigest()
    parts.append(f"SAPISIDHASH {ts}_{digest}")
    if p1:
        d1 = hashlib.sha1(f"{ts} {p1} {origin}".encode()).hexdigest()
        parts.append(f"SAPISID1PHASH {ts}_{d1}")
    if p3:
        d3 = hashlib.sha1(f"{ts} {p3} {origin}".encode()).hexdigest()
        parts.append(f"SAPISID3PHASH {ts}_{d3}")
    return " ".join(parts)


@dataclass
class BrowserSource:
    """A locally detected browser profile that may contain YouTube cookies."""

    browser: str
    display_name: str
    profile_name: str
    profile_path: str
    is_flatpak: bool = False


@dataclass
class Profile:
    """Represents a saved YouTube Music profile (Guest, Primary Google, Brand Account, or OAuth)."""

    id: str
    name: str
    is_guest: bool = False
    handle: str = ""
    avatar_url: str = ""
    # Brand account ID (X-Goog-PageId / onBehalfOfUser / DELEGATED_SESSION_ID)
    brand_account_id: str = ""
    auth_user: str = "0"
    auth_type: str = "browser"  # "browser" | "oauth"
    # Raw browser headers dict compatible with ytmusicapi browser auth
    headers: dict[str, str] = field(default_factory=dict)
    # OAuth token + client credentials for ytmusicapi OAuth auth
    oauth_token: dict[str, Any] = field(default_factory=dict)
    oauth_client_id: str = ""
    oauth_client_secret: str = ""
    # Optional list of discovered sibling channels/brand accounts for instant switching
    discovered_channels: list[dict[str, str]] = field(default_factory=list)

    @property
    def is_authenticated(self) -> bool:
        if self.is_guest:
            return False
        if self.auth_type == "oauth":
            return bool(
                self.oauth_token.get("access_token")
                or self.oauth_token.get("refresh_token")
            )
        cookie = self.get_cookie_string()
        return _extract_sapisid(cookie) is not None

    def get_cookie_string(self) -> str:
        return self.headers.get("Cookie") or self.headers.get("cookie") or ""

    def get_ytmusic_headers(self) -> dict[str, str]:
        """Return normalized headers ready for ytmusicapi browser auth (including Authorization!)."""
        if not self.is_authenticated or self.auth_type != "browser":
            return {}
        cookie = _ensure_ytmusic_cookie(self.get_cookie_string())
        auth_header = _build_sapisidhash(cookie, origin="https://music.youtube.com")
        if not auth_header:
            return {}

        out: dict[str, str] = {
            "User-Agent": (
                self.headers.get("User-Agent")
                or self.headers.get("user-agent")
                or DEFAULT_USER_AGENT
            ),
            "Accept": "*/*",
            "Accept-Language": "nl,en-US;q=0.7,en;q=0.3",
            "Content-Type": "application/json",
            "Authorization": auth_header,
            "X-Goog-AuthUser": str(self.auth_user or "0"),
            "x-origin": "https://music.youtube.com",
            "origin": "https://music.youtube.com",
            "Cookie": cookie,
        }
        visitor_id = (
            self.headers.get("X-Goog-Visitor-Id")
            or self.headers.get("x-goog-visitor-id")
            or ""
        )
        if visitor_id:
            out["X-Goog-Visitor-Id"] = visitor_id
        if self.brand_account_id:
            out["X-Goog-PageId"] = self.brand_account_id
        return out

    def export_netscape_cookies(self) -> str:
        """Convert stored browser Cookie header into a Netscape cookies.txt string for yt-dlp."""
        cookie = self.get_cookie_string()
        if not cookie:
            return ""
        lines = ["# Netscape HTTP Cookie File", ""]
        expiry = str(int(time.time()) + 30 * 86400)
        for part in cookie.split(";"):
            part = part.strip()
            if "=" not in part:
                continue
            name, value = part.split("=", 1)
            name = name.strip()
            value = value.strip()
            if not name:
                continue
            secure = "TRUE" if name.startswith("__Secure-") or "APISID" in name else "FALSE"
            lines.append(f".youtube.com\tTRUE\t/\t{secure}\t{expiry}\t{name}\t{value}")
        return "\n".join(lines) + "\n"


def make_guest_profile() -> Profile:
    return Profile(
        id="guest",
        name="Gast (Niet ingelogd)",
        is_guest=True,
        handle="Openbare YouTube Music feed",
    )


def _parse_netscape_cookies_text(text: str) -> str:
    """Parse a Netscape cookies.txt file into a YouTube Cookie header string."""
    yt_cookies: dict[str, str] = {}
    google_cookies: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_") :]
        elif line.startswith("#"):
            continue
        cols = line.split("\t")
        if len(cols) < 7:
            continue
        domain = cols[0].lower().lstrip(".")
        name = cols[5].strip()
        value = cols[6].strip()
        if not name:
            continue
        if domain == "music.youtube.com" or domain.endswith("youtube.com"):
            yt_cookies[name] = value
        elif domain == "google.com" or domain.endswith(".google.com"):
            google_cookies[name] = value

    merged = {**google_cookies, **yt_cookies}
    return "; ".join(f"{k}={v}" for k, v in merged.items())


def _parse_fetch_headers(text: str) -> tuple[dict[str, str], str]:
    """Parse DevTools 'Copy as fetch' JS snippet for headers dict & optional onBehalfOfUser."""
    headers_map: dict[str, str] = {}
    brand_from_body = ""
    m_headers = re.search(r'"headers"\s*:\s*(\{[^}]+\})', text, re.DOTALL)
    if m_headers:
        with contextlib.suppress(Exception):
            parsed = json.loads(m_headers.group(1))
            if isinstance(parsed, dict):
                headers_map = {k.strip().lower(): str(v).strip() for k, v in parsed.items()}
    m_behalf = re.search(r'"onBehalfOfUser"\s*:\s*"(\d+)"', text)
    if m_behalf:
        brand_from_body = m_behalf.group(1)
    return headers_map, brand_from_body


def parse_oauth_json(raw_text: str) -> dict[str, Any] | None:
    """If raw_text is a ytmusicapi oauth.json payload, return the normalized token dict."""
    text = raw_text.strip()
    if not text.startswith("{"):
        return None
    try:
        data = json.loads(text)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    if "access_token" in data and "refresh_token" in data:
        token = dict(data)
        token.setdefault("token_type", "Bearer")
        token.setdefault("scope", YOUTUBE_OAUTH_SCOPE)
        if "expires_at" not in token:
            token["expires_at"] = int(time.time()) + int(token.get("expires_in", 3500))
        return token
    return None


def parse_raw_headers(raw_text: str) -> tuple[dict[str, str], str, str]:
    """Parse Request Headers (DevTools copy, cURL, fetch, JSON, cookies.txt, or Cookie string).

    Returns (headers_dict, auth_user, brand_account_id).
    """
    text = raw_text.strip()
    if not text:
        return {}, "0", ""

    headers_map: dict[str, str] = {}
    brand_from_body = ""

    # 1. JSON format (e.g. ytmusicapi browser.json / headers.json)
    if text.startswith("{"):
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                headers_map = {k.strip().lower(): str(v).strip() for k, v in data.items()}
        except Exception:
            pass

    # 2. Netscape cookies.txt format
    if not headers_map and (
        "# Netscape HTTP Cookie File" in text
        or "# HTTP Cookie File" in text
        or ("\tyoutube.com\t" in text)
        or (".youtube.com\t" in text)
    ):
        cookie_str = _parse_netscape_cookies_text(text)
        if cookie_str:
            headers_map["cookie"] = cookie_str

    # 3. DevTools "Copy as fetch"
    if not headers_map and text.lstrip().startswith("fetch("):
        headers_map, brand_from_body = _parse_fetch_headers(text)

    # 4. DevTools "Copy as cURL" (quote-aware for ', ", and $'...')
    if not headers_map and re.match(r"^\s*curl\s+", text):
        # Unwrap bash line continuations `\\\n`
        unwrapped = re.sub(r"\\\r?\n\s*", " ", text)
        hdr_pattern = re.compile(
            r"""(?:-H|--header)\s+(?:\$'((?:\\.|[^'\\])*)'|'([^']*)'|"((?:\\.|[^"\\])*)")"""
        )
        for m in hdr_pattern.finditer(unwrapped):
            line = m.group(1) if m.group(1) is not None else (
                m.group(2) if m.group(2) is not None else (m.group(3) or "")
            )
            if ":" in line:
                k, v = line.split(":", 1)
                headers_map[k.strip().lower()] = v.strip()

        cookie_pattern = re.compile(
            r"""(?:-b|--cookie)\s+(?:\$'((?:\\.|[^'\\])*)'|'([^']*)'|"((?:\\.|[^"\\])*)")"""
        )
        for m in cookie_pattern.finditer(unwrapped):
            val = m.group(1) if m.group(1) is not None else (
                m.group(2) if m.group(2) is not None else (m.group(3) or "")
            )
            if val:
                headers_map["cookie"] = val.strip()

        m_behalf = re.search(r'"onBehalfOfUser"\s*:\s*"(\d+)"', unwrapped)
        if m_behalf:
            brand_from_body = m_behalf.group(1)

    # 5. Raw HTTP Request Headers (Chrome/Firefox DevTools copy)
    if not headers_map:
        lines = text.splitlines()
        i = 0
        while i < len(lines):
            line = lines[i].strip()
            i += 1
            if not line or line.startswith((":", "GET ", "POST ", "OPTIONS ", "HTTP/")):
                continue
            if ":" in line:
                k, v = line.split(":", 1)
                k_l = k.strip().lower()
                v_s = v.strip()
                # Firefox DevTools sometimes splits "Cookie:\n<value>" across two lines
                if not v_s and i < len(lines) and ":" not in lines[i]:
                    v_s = lines[i].strip()
                    i += 1
                if k_l and v_s:
                    headers_map[k_l] = v_s

    # 6. Fallback: raw cookie string pasted directly
    if "cookie" not in headers_map and _extract_sapisid(text):
        # Strip optional leading "cookie:" prefix if present
        cleaned = re.sub(r"^cookie\s*:\s*", "", text, flags=re.IGNORECASE).strip()
        headers_map["cookie"] = cleaned

    cookie = _ensure_ytmusic_cookie(headers_map.get("cookie", ""))
    auth_user = headers_map.get("x-goog-authuser", "0").strip() or "0"
    brand_id = (headers_map.get("x-goog-pageid", "") or brand_from_body).strip()
    user_agent = headers_map.get("user-agent", DEFAULT_USER_AGENT) or DEFAULT_USER_AGENT
    visitor_id = headers_map.get("x-goog-visitor-id", "").strip()

    result: dict[str, str] = {
        "Cookie": cookie,
        "User-Agent": user_agent,
        "X-Goog-AuthUser": auth_user,
        "x-origin": "https://music.youtube.com",
        "origin": "https://music.youtube.com",
    }
    auth_hash = _build_sapisidhash(cookie, origin="https://music.youtube.com")
    if auth_hash:
        result["Authorization"] = auth_hash
    elif headers_map.get("authorization"):
        result["Authorization"] = headers_map["authorization"]
    if visitor_id:
        result["X-Goog-Visitor-Id"] = visitor_id
    if brand_id:
        result["X-Goog-PageId"] = brand_id
    return result, auth_user, brand_id


# --- Browser Detection & Direct Cookie Extraction (via yt-dlp) ---


def detect_installed_browsers() -> list[BrowserSource]:
    """Discover readable local & Flatpak browser profiles on Linux."""
    home = Path.home()
    sources: list[BrowserSource] = []
    seen_paths: set[str] = set()

    chromium_roots: list[tuple[str, str, Path, bool]] = [
        ("chrome", "Google Chrome", home / ".config" / "google-chrome", False),
        (
            "chrome",
            "Google Chrome (Flatpak)",
            home / ".var" / "app" / "com.google.Chrome" / "config" / "google-chrome",
            True,
        ),
        ("chromium", "Chromium", home / ".config" / "chromium", False),
        (
            "chromium",
            "Chromium (Flatpak)",
            home / ".var" / "app" / "org.chromium.Chromium" / "config" / "chromium",
            True,
        ),
        ("brave", "Brave", home / ".config" / "BraveSoftware" / "Brave-Browser", False),
        (
            "brave",
            "Brave (Flatpak)",
            home / ".var" / "app" / "com.brave.Browser" / "config" / "BraveSoftware" / "Brave-Browser",
            True,
        ),
        ("edge", "Microsoft Edge", home / ".config" / "microsoft-edge", False),
        (
            "edge",
            "Microsoft Edge (Flatpak)",
            home / ".var" / "app" / "com.microsoft.Edge" / "config" / "microsoft-edge",
            True,
        ),
        ("vivaldi", "Vivaldi", home / ".config" / "vivaldi", False),
        ("opera", "Opera", home / ".config" / "opera", False),
    ]

    for browser_key, label, root, is_fp in chromium_roots:
        if not root.is_dir() or not os.access(root, os.R_OK):
            continue
        candidates = [root / "Default"]
        with contextlib.suppress(OSError):
            for child in sorted(root.iterdir()):
                if child.is_dir() and child.name.startswith("Profile "):
                    candidates.append(child)
        for prof_dir in candidates:
            cookie_db = prof_dir / "Cookies"
            net_cookie_db = prof_dir / "Network" / "Cookies"
            if not (cookie_db.is_file() or net_cookie_db.is_file()):
                continue
            p_str = str(prof_dir)
            if p_str in seen_paths:
                continue
            seen_paths.add(p_str)
            # Try reading profile display name from Preferences
            prof_label = prof_dir.name
            pref_file = prof_dir / "Preferences"
            if pref_file.is_file():
                with contextlib.suppress(Exception):
                    pref = json.loads(pref_file.read_text(encoding="utf-8", errors="ignore"))
                    pname = pref.get("profile", {}).get("name")
                    if isinstance(pname, str) and pname.strip():
                        prof_label = pname.strip()
            sources.append(
                BrowserSource(
                    browser=browser_key,
                    display_name=label,
                    profile_name=prof_label,
                    profile_path=p_str,
                    is_flatpak=is_fp,
                )
            )

    firefox_roots: list[tuple[str, str, Path, bool]] = [
        ("firefox", "Mozilla Firefox", home / ".mozilla" / "firefox", False),
        (
            "firefox",
            "Mozilla Firefox (Flatpak)",
            home / ".var" / "app" / "org.mozilla.firefox" / ".mozilla" / "firefox",
            True,
        ),
        ("firefox", "LibreWolf", home / ".librewolf", False),
        ("firefox", "Zen Browser", home / ".zen", False),
        (
            "firefox",
            "Zen Browser (Flatpak)",
            home / ".var" / "app" / "io.github.zen_browser.zen" / ".zen",
            True,
        ),
    ]

    for browser_key, label, root, is_fp in firefox_roots:
        if not root.is_dir() or not os.access(root, os.R_OK):
            continue
        with contextlib.suppress(OSError):
            for prof_dir in sorted(root.iterdir()):
                if not prof_dir.is_dir():
                    continue
                if not (prof_dir / "cookies.sqlite").is_file():
                    continue
                p_str = str(prof_dir)
                if p_str in seen_paths:
                    continue
                seen_paths.add(p_str)
                sources.append(
                    BrowserSource(
                        browser=browser_key,
                        display_name=label,
                        profile_name=prof_dir.name,
                        profile_path=p_str,
                        is_flatpak=is_fp,
                    )
                )

    return sources


def extract_cookies_from_browser_source(source: BrowserSource) -> str:
    """Extract YouTube Music session cookies from a local browser using yt-dlp's cookie reader."""
    try:
        from yt_dlp.cookies import extract_cookies_from_browser
    except Exception as exc:
        raise RuntimeError(f"yt-dlp cookie-lezer is niet beschikbaar: {exc}") from exc

    class _SilentLogger:
        def debug(self, _msg: str) -> None:
            pass

        def info(self, _msg: str) -> None:
            pass

        def warning(self, _msg: str) -> None:
            pass

        def error(self, _msg: str) -> None:
            pass

    logger = _SilentLogger()
    keyrings: list[str | None] = (
        [None]
        if source.browser == "firefox"
        else [None, "gnomekeyring", "kwallet", "basictext"]
    )

    jar = None
    last_err: Exception | None = None
    for kr in keyrings:
        try:
            jar = extract_cookies_from_browser(
                source.browser,
                profile=source.profile_path,
                logger=logger,
                keyring=kr,
            )
            if jar is not None:
                # Check if we actually decrypted a SAPISID cookie
                test_cookie = _jar_to_yt_cookie_string(jar)
                if _extract_sapisid(test_cookie):
                    return _ensure_ytmusic_cookie(test_cookie)
        except Exception as exc:
            last_err = exc
            continue

    if jar is not None:
        cookie_str = _jar_to_yt_cookie_string(jar)
        if _extract_sapisid(cookie_str):
            return _ensure_ytmusic_cookie(cookie_str)
        raise RuntimeError(
            f"Geen actieve YouTube Music-sessie gevonden in {source.display_name} ({source.profile_name}). "
            "Open eerst music.youtube.com in die browser, log in en probeer opnieuw."
        )

    hint = f" ({last_err})" if last_err else ""
    raise RuntimeError(
        f"Kon cookies niet uitlezen uit {source.display_name}. "
        f"Sluit de browser tijdelijk of gebruik 'Cookies / Headers importeren'.{hint}"
    )


def _jar_to_yt_cookie_string(jar: Any) -> str:
    """Convert an http.cookiejar.CookieJar to a music.youtube.com Cookie header string."""
    yt_map: dict[str, str] = {}
    music_map: dict[str, str] = {}
    google_map: dict[str, str] = {}

    for c in jar:
        dom = (getattr(c, "domain", "") or "").lower().lstrip(".")
        name = getattr(c, "name", "") or ""
        val = getattr(c, "value", "") or ""
        if not name or not val:
            continue
        if dom == "music.youtube.com":
            music_map[name] = val
        elif dom == "youtube.com" or dom.endswith(".youtube.com"):
            yt_map[name] = val
        elif dom == "google.com" or dom.endswith(".google.com"):
            google_map[name] = val

    # music.youtube.com takes precedence over .youtube.com over .google.com
    merged = {**google_map, **yt_map, **music_map}
    return "; ".join(f"{k}={v}" for k, v in merged.items())


# --- YouTube Channel / Brand Account Discovery & Live Verification ---


def discover_youtube_channels(
    cookie: str,
    auth_user: str = "0",
    user_agent: str = DEFAULT_USER_AGENT,
) -> list[dict[str, str]]:
    """Query YouTube Music's account endpoints to discover all YouTube Profiles & Brand Accounts.

    Returns a list of dicts:
      {name, handle, avatar_url, brand_account_id, auth_user, is_selected}
    """
    cookie = _ensure_ytmusic_cookie(cookie)
    auth_header = _build_sapisidhash(cookie, origin="https://music.youtube.com")
    if not auth_header:
        return []

    origin = "https://music.youtube.com"
    headers = {
        "User-Agent": user_agent or DEFAULT_USER_AGENT,
        "Accept": "*/*",
        "Accept-Language": "nl,en-US;q=0.7,en;q=0.3",
        "Content-Type": "application/json",
        "Origin": origin,
        "X-Origin": origin,
        "Referer": f"{origin}/",
        "X-Goog-AuthUser": str(auth_user or "0"),
        "Authorization": auth_header,
        "Cookie": cookie,
    }
    body = {
        "context": {
            "client": {
                "clientName": "WEB_REMIX",
                "clientVersion": time.strftime("1.%Y%m%d.01.00"),
                "hl": "nl",
            }
        }
    }

    channels: list[dict[str, str]] = []
    seen_ids: set[tuple[str, str]] = set()
    active_fallback: dict[str, str] | None = None

    def _runs_text(obj: Any) -> str:
        if not isinstance(obj, dict):
            return ""
        if "runs" in obj and isinstance(obj["runs"], list):
            return "".join(str(r.get("text", "")) for r in obj["runs"] if isinstance(r, dict))
        return str(obj.get("simpleText", ""))

    def _walk(obj: Any) -> None:
        nonlocal active_fallback
        if isinstance(obj, dict):
            if "activeAccountHeaderRenderer" in obj:
                hdr = obj["activeAccountHeaderRenderer"]
                aname = _runs_text(hdr.get("accountName"))
                ahandle = _runs_text(hdr.get("channelHandle")) or _runs_text(hdr.get("email"))
                thumbs = hdr.get("accountPhoto", {}).get("thumbnails", [])
                avatar = thumbs[-1].get("url", "") if thumbs else ""
                if aname:
                    active_fallback = {
                        "name": aname,
                        "handle": ahandle,
                        "avatar_url": avatar,
                        "brand_account_id": "",
                        "auth_user": str(auth_user or "0"),
                        "is_selected": "1",
                    }

            if "accountItem" in obj and isinstance(obj["accountItem"], dict):
                item = obj["accountItem"]
                name = _runs_text(item.get("accountName"))
                byline = _runs_text(item.get("channelHandle")) or _runs_text(item.get("accountByline"))
                thumbs = item.get("accountPhoto", {}).get("thumbnails", [])
                avatar = thumbs[-1].get("url", "") if thumbs else ""
                is_selected = bool(item.get("isSelected", False))

                ep = item.get("serviceEndpoint", {})
                sel_ep = ep.get("selectActiveIdentityEndpoint", {}) if isinstance(ep, dict) else {}
                tokens = sel_ep.get("supportedTokens", []) if isinstance(sel_ep, dict) else []

                brand_id = ""
                session_idx = str(auth_user or "0")
                for tok in tokens:
                    if not isinstance(tok, dict):
                        continue
                    if "pageIdToken" in tok:
                        brand_id = str(tok["pageIdToken"].get("pageId", ""))
                    if "accountSigninToken" in tok:
                        url = str(tok["accountSigninToken"].get("signinUrl", ""))
                        m_au = re.search(r"[?&]authuser=(\d+)", url)
                        if m_au:
                            session_idx = m_au.group(1)
                    if not brand_id and "datasyncIdToken" in tok:
                        ds = str(tok["datasyncIdToken"].get("datasyncIdToken", ""))
                        if "||" in ds:
                            left, right = ds.split("||", 1)
                            # Brand accounts have a different numeric page ID prefix than the base gaia ID
                            if left.isdigit() and right and left != right:
                                brand_id = left

                sig = (brand_id, name.lower())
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
            resp = requests.post(endpoint, headers=headers, json=body, timeout=12)
            if resp.ok:
                _walk(resp.json())
        except Exception:
            continue

    if not channels and active_fallback is not None:
        channels.append(active_fallback)

    return channels


def verify_browser_session(
    headers: dict[str, str],
    auth_user: str = "0",
    brand_account_id: str = "",
) -> tuple[bool, list[dict[str, str]], dict[str, Any] | None, str]:
    """Verify browser cookies live against YouTube Music and discover all Brand Accounts.

    Returns (ok, channels, account_info, error_message).
    """
    cookie = _ensure_ytmusic_cookie(headers.get("Cookie") or headers.get("cookie") or "")
    if not _extract_sapisid(cookie):
        return (
            False,
            [],
            None,
            "Geen geldige YouTube-sessiecookies (__Secure-3PAPISID / SAPISID) gevonden.",
        )

    ua = headers.get("User-Agent") or headers.get("user-agent") or DEFAULT_USER_AGENT
    channels = discover_youtube_channels(cookie, auth_user=auth_user, user_agent=ua)

    # Also validate directly via ytmusicapi so we know YTMusic(auth=...) will succeed
    account_info: dict[str, Any] | None = None
    try:
        from ytmusicapi import YTMusic

        test_prof = Profile(
            id="verify_tmp",
            name="Verify",
            auth_type="browser",
            auth_user=auth_user,
            brand_account_id=brand_account_id,
            headers=headers,
        )
        yt = YTMusic(
            auth=test_prof.get_ytmusic_headers(),
            user=brand_account_id.strip() or None,
            language="nl",
        )
        info = yt.get_account_info()
        if isinstance(info, dict) and info.get("accountName"):
            account_info = info
    except Exception as exc:
        if not channels:
            return (
                False,
                [],
                None,
                f"Inloggen bij YouTube Music mislukt (sessie mogelijk verlopen of ongeldig): {exc}",
            )

    if not channels and account_info:
        channels = [
            {
                "name": str(account_info.get("accountName") or "YouTube Music Profiel"),
                "handle": str(account_info.get("channelHandle") or ""),
                "avatar_url": str(account_info.get("accountPhotoUrl") or ""),
                "brand_account_id": brand_account_id,
                "auth_user": auth_user,
                "is_selected": "1",
            }
        ]

    if not channels and not account_info:
        return (
            False,
            [],
            None,
            "Kon geen actief YouTube-profiel verifiëren. Zorg dat je ingelogd bent op music.youtube.com en dat je cookies niet verlopen zijn.",
        )

    return True, channels, account_info, ""


# --- Google OAuth 2.0 Device Code Flow (Native, Zero WebView) ---


def start_oauth_device_flow(client_id: str) -> dict[str, Any]:
    """Request a Google OAuth 2.0 Device Code for TV / Limited-Input clients."""
    cid = client_id.strip()
    if not cid:
        raise RuntimeError("Vul eerst een Google OAuth Client ID in.")
    resp = requests.post(
        GOOGLE_DEVICE_CODE_URL,
        data={"client_id": cid, "scope": YOUTUBE_OAUTH_SCOPE},
        timeout=12,
    )
    data = resp.json() if resp.content else {}
    if not resp.ok or "device_code" not in data:
        err_desc = data.get("error_description") or data.get("error") or f"HTTP {resp.status_code}"
        raise RuntimeError(
            f"Kon geen Google apparaatcode opvragen ({err_desc}). "
            "Controleer of je Client ID van het type 'TVs and Limited Input devices' is."
        )
    return data


def poll_oauth_device_token(
    client_id: str,
    client_secret: str,
    device_code: str,
) -> tuple[str, dict[str, Any] | str]:
    """Poll Google's OAuth token endpoint once.

    Returns:
      ("ok", token_dict)
      ("pending", "")
      ("slow_down", "")
      ("error", error_message)
    """
    try:
        resp = requests.post(
            GOOGLE_TOKEN_URL,
            data={
                "client_id": client_id.strip(),
                "client_secret": client_secret.strip(),
                "device_code": device_code,
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            },
            timeout=12,
        )
        data = resp.json() if resp.content else {}
    except Exception as exc:
        return "pending", str(exc)

    if resp.ok and data.get("access_token"):
        token = {
            "access_token": data["access_token"],
            "refresh_token": data.get("refresh_token", ""),
            "token_type": data.get("token_type", "Bearer"),
            "scope": data.get("scope", YOUTUBE_OAUTH_SCOPE),
            "expires_in": int(data.get("expires_in", 3599)),
            "expires_at": int(time.time()) + int(data.get("expires_in", 3599)),
        }
        return "ok", token

    err = str(data.get("error") or "")
    if err == "authorization_pending":
        return "pending", ""
    if err == "slow_down":
        return "slow_down", ""
    if err == "access_denied":
        return "error", "Toegang geweigerd door gebruiker."
    if err == "expired_token":
        return "error", "De inlogcode is verlopen. Genereer een nieuwe code."
    desc = data.get("error_description") or err or f"HTTP {resp.status_code}"
    return "error", f"OAuth-fout: {desc}"


# --- Persistent Profile Manager ---


class ProfileManager:
    """Manages persistent profiles in ~/.config/ytmgnome/profiles/."""

    def __init__(self, settings: SettingsManager) -> None:
        self._settings = settings
        self._dir: Path = get_profiles_dir()
        self._profiles: dict[str, Profile] = {}
        self.reload()

    def get_oauth_file_path(self, profile_id: str) -> Path:
        return self._dir / f"{profile_id}.oauth.json"

    def reload(self) -> None:
        self._profiles = {"guest": make_guest_profile()}
        for path in sorted(self._dir.glob("*.json")):
            if path.name.endswith(".oauth.json"):
                continue
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                prof_id = raw.get("id", path.stem)
                auth_type = str(raw.get("auth_type") or "browser")
                oauth_token = raw.get("oauth_token") or {}
                # If ytmusicapi refreshed the token on disk in .oauth.json, load the freshest copy
                oauth_file = self.get_oauth_file_path(prof_id)
                if auth_type == "oauth" and oauth_file.is_file():
                    with contextlib.suppress(Exception):
                        disk_tok = json.loads(oauth_file.read_text(encoding="utf-8"))
                        if isinstance(disk_tok, dict) and disk_tok.get("access_token"):
                            oauth_token = disk_tok

                prof = Profile(
                    id=prof_id,
                    name=raw.get("name", "Profiel"),
                    is_guest=bool(raw.get("is_guest", False)),
                    handle=raw.get("handle", ""),
                    avatar_url=raw.get("avatar_url", ""),
                    brand_account_id=raw.get("brand_account_id", ""),
                    auth_user=str(raw.get("auth_user", "0")),
                    auth_type=auth_type,
                    headers=raw.get("headers", {}),
                    oauth_token=oauth_token,
                    oauth_client_id=str(raw.get("oauth_client_id", "")),
                    oauth_client_secret=str(raw.get("oauth_client_secret", "")),
                    discovered_channels=raw.get("discovered_channels", []),
                )
                self._profiles[prof.id] = prof
            except Exception:
                continue

    def has_authenticated_profiles(self) -> bool:
        return any(p.is_authenticated for p in self._profiles.values() if not p.is_guest)

    def list_profiles(self) -> list[Profile]:
        users = [p for p in self._profiles.values() if not p.is_guest]
        users.sort(key=lambda p: p.name.lower())
        return [*users, self._profiles["guest"]]

    def get_profile(self, profile_id: str) -> Profile | None:
        return self._profiles.get(profile_id)

    def find_matching_profile(self, name: str, brand_account_id: str = "", auth_type: str = "browser") -> Profile | None:
        for p in self._profiles.values():
            if p.is_guest:
                continue
            if brand_account_id and p.brand_account_id == brand_account_id and p.auth_type == auth_type:
                return p
            if not brand_account_id and not p.brand_account_id and p.name.lower() == name.lower() and p.auth_type == auth_type:
                return p
        return None

    def get_default_profile_id(self) -> str:
        default_id = str(self._settings.get("default_profile_id", "guest"))
        if default_id in self._profiles:
            return default_id
        for p in self.list_profiles():
            if not p.is_guest and p.is_authenticated:
                return p.id
        return "guest"

    def get_default_profile(self) -> Profile:
        return self._profiles[self.get_default_profile_id()]

    def set_default_profile(self, profile_id: str) -> None:
        if profile_id in self._profiles:
            self._settings.set("default_profile_id", profile_id)

    def save_profile(self, profile: Profile, make_default: bool = False) -> Profile:
        if not profile.id or profile.id == "guest":
            existing = self.find_matching_profile(
                profile.name, profile.brand_account_id, profile.auth_type
            )
            profile.id = existing.id if existing else f"prof_{uuid.uuid4().hex[:10]}"
        profile.is_guest = False
        self._profiles[profile.id] = profile

        path = self._dir / f"{profile.id}.json"
        path.write_text(
            json.dumps(asdict(profile), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        _chmod_private(path)

        if profile.auth_type == "oauth" and profile.oauth_token:
            oauth_path = self.get_oauth_file_path(profile.id)
            oauth_path.write_text(
                json.dumps(profile.oauth_token, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            _chmod_private(oauth_path)

        if make_default:
            self.set_default_profile(profile.id)
        return profile

    def delete_profile(self, profile_id: str) -> None:
        if profile_id == "guest":
            return
        self._profiles.pop(profile_id, None)
        for path in (self._dir / f"{profile_id}.json", self.get_oauth_file_path(profile_id)):
            if path.exists():
                with contextlib.suppress(OSError):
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
        """Create or update a dedicated YouTube Channel / Brand Account profile from a base session."""
        new_headers = dict(base_profile.headers)
        brand_id = str(channel.get("brand_account_id") or "").strip()
        auth_user = str(channel.get("auth_user") or base_profile.auth_user or "0")
        new_headers["X-Goog-AuthUser"] = auth_user
        if brand_id:
            new_headers["X-Goog-PageId"] = brand_id
        else:
            new_headers.pop("X-Goog-PageId", None)

        name = str(channel.get("name") or f"{base_profile.name} (Kanaal)")
        existing = self.find_matching_profile(name, brand_id, base_profile.auth_type)
        prof = Profile(
            id=existing.id if existing else f"prof_{uuid.uuid4().hex[:10]}",
            name=name,
            handle=str(channel.get("handle") or ""),
            avatar_url=str(channel.get("avatar_url") or ""),
            brand_account_id=brand_id,
            auth_user=auth_user,
            auth_type=base_profile.auth_type,
            headers=new_headers,
            oauth_token=dict(base_profile.oauth_token),
            oauth_client_id=base_profile.oauth_client_id,
            oauth_client_secret=base_profile.oauth_client_secret,
            discovered_channels=list(base_profile.discovered_channels),
        )
        return self.save_profile(prof, make_default=make_default)
