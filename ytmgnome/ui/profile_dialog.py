"""Profile & Google/YouTube Brand Account Manager Dialog with Embedded WebKitGTK 6.0 Login."""

from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Callable
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("WebKit", "6.0")
from gi.repository import Adw, GLib, Gtk, WebKit

from ytmgnome.services.profiles import (
    DEFAULT_USER_AGENT,
    Profile,
    ProfileManager,
    discover_youtube_channels,
    parse_raw_headers,
)
from ytmgnome.ui.widgets import make_icon_tag


def _make_btn_label(icon_name: str, text: str) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, halign=Gtk.Align.CENTER)
    ico = Gtk.Image.new_from_icon_name(icon_name)
    ico.set_pixel_size(15)
    box.append(ico)
    box.append(Gtk.Label(label=text))
    return box


class WebKitLoginDialog(Adw.Dialog):
    """Embedded WebKitGTK 6.0 login window for YouTube Music + Brand Account channel switcher."""

    def __init__(
        self,
        on_captured: Callable[[Profile], None],
    ) -> None:
        super().__init__()
        self._on_captured = on_captured
        self.set_title("Inloggen bij YouTube Music")
        self.set_content_width(920)
        self.set_content_height(700)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        toolbar.add_top_bar(header)

        save_btn = Gtk.Button()
        save_btn.set_child(_make_btn_label("object-select-symbolic", "Gebruik dit profiel"))
        save_btn.add_css_class("suggested-action")
        save_btn.connect("clicked", self._on_capture_clicked)
        header.pack_end(save_btn)

        # Helpful guidance banner
        banner = Adw.Banner(
            title="Log in met Google en wissel rechtsboven op YouTube Music naar je gewenste Brand Account/kanaal. Klik daarna op 'Gebruik dit profiel'."
        )
        banner.set_revealed(True)
        toolbar.add_top_bar(banner)

        # Ephemeral network session so multiple accounts can be added cleanly
        self._net_session = WebKit.NetworkSession.new_ephemeral()
        self._webview = WebKit.WebView(network_session=self._net_session)
        settings = self._webview.get_settings()
        settings.set_user_agent(DEFAULT_USER_AGENT)
        settings.set_enable_javascript(True)
        self._webview.set_vexpand(True)
        self._webview.set_hexpand(True)
        self._webview.load_uri("https://music.youtube.com")

        self._status_lbl = Gtk.Label(label="Laden van music.youtube.com…")
        self._status_lbl.add_css_class("card-subtitle")
        self._status_lbl.set_margin_top(6)
        self._status_lbl.set_margin_bottom(6)
        toolbar.add_bottom_bar(self._status_lbl)

        self._webview.connect(
            "notify::uri",
            lambda w, *_: self._status_lbl.set_label(f"Huidige pagina: {w.get_uri() or ''}"),
        )

        toolbar.set_content(self._webview)
        self.set_child(toolbar)

    def _on_capture_clicked(self, btn: Gtk.Button) -> None:
        btn.set_sensitive(False)
        self._status_lbl.set_label("Sessie, cookies en Brand Account-ID uitlezen…")

        js = """
        (function() {
            try {
                var cfg = (window.ytcfg && window.ytcfg.data_) ? window.ytcfg.data_ : {};
                return JSON.stringify({
                    delegated: cfg.DELEGATED_SESSION_ID || "",
                    authuser: String(cfg.SESSION_INDEX !== undefined ? cfg.SESSION_INDEX : "0"),
                    logged_in: !!cfg.LOGGED_IN
                });
            } catch (e) {
                return JSON.stringify({delegated: "", authuser: "0", logged_in: false});
            }
        })();
        """
        self._webview.evaluate_javascript(js, -1, None, None, None, self._on_js_done, btn)

    def _on_js_done(self, webview: WebKit.WebView, result: Any, btn: Gtk.Button) -> None:
        meta = {"delegated": "", "authuser": "0", "logged_in": False}
        try:
            js_val = webview.evaluate_javascript_finish(result)
            if js_val and js_val.is_string():
                meta = json.loads(js_val.to_string())
        except Exception:
            pass

        cm = self._net_session.get_cookie_manager()
        cm.get_cookies("https://music.youtube.com", None, self._on_cookies_done, (meta, btn))

    def _on_cookies_done(self, cm: WebKit.CookieManager, result: Any, user_data: Any) -> None:
        meta, btn = user_data
        try:
            cookies = cm.get_cookies_finish(result)
        except Exception:
            cookies = []

        cookie_pairs = []
        for c in cookies:
            try:
                cookie_pairs.append(f"{c.get_name()}={c.get_value()}")
            except Exception:
                continue
        cookie_str = "; ".join(cookie_pairs)

        if "__Secure-3PAPISID" not in cookie_str and "SAPISID" not in cookie_str:
            self._status_lbl.set_label(
                "Nog niet ingelogd! Log eerst volledig in op music.youtube.com en probeer opnieuw."
            )
            btn.set_sensitive(True)
            return

        brand_id = str(meta.get("delegated") or "")
        auth_user = str(meta.get("authuser") or "0")

        headers = {
            "Cookie": cookie_str,
            "User-Agent": DEFAULT_USER_AGENT,
            "X-Goog-AuthUser": auth_user,
            "x-origin": "https://music.youtube.com",
            "origin": "https://music.youtube.com",
        }
        if brand_id:
            headers["X-Goog-PageId"] = brand_id

        self._status_lbl.set_label("Accountgegevens & beschikbare Brand Accounts ophalen…")

        def _worker() -> None:
            channels = discover_youtube_channels(cookie_str, auth_user, DEFAULT_USER_AGENT)
            name = "YouTube Music Profiel"
            handle = ""
            avatar = ""

            for ch in channels:
                if brand_id and ch.get("brand_account_id") == brand_id:
                    name = ch.get("name") or name
                    handle = ch.get("handle") or ""
                    avatar = ch.get("avatar_url") or ""
                    final_brand = brand_id
                    break
            else:
                if channels:
                    selected = next((c for c in channels if c.get("is_selected") == "1"), channels[0])
                    name = selected.get("name") or name
                    handle = selected.get("handle") or ""
                    avatar = selected.get("avatar_url") or ""
                    if not brand_id and selected.get("brand_account_id"):
                        brand_id_found = selected["brand_account_id"]
                        headers["X-Goog-PageId"] = brand_id_found
                        final_brand = brand_id_found
                    else:
                        final_brand = brand_id
                else:
                    final_brand = brand_id

            prof = Profile(
                id=f"prof_{uuid.uuid4().hex[:10]}",
                name=name,
                handle=handle,
                avatar_url=avatar,
                brand_account_id=final_brand,
                auth_user=auth_user,
                headers=headers,
                discovered_channels=channels,
            )

            def _finish() -> bool:
                self._on_captured(prof)
                self.close()
                return False

            GLib.idle_add(_finish)

        threading.Thread(target=_worker, daemon=True).start()


class ProfileManagerDialog(Adw.Dialog):
    """Manage multiple YouTube Music Profiles & Brand Accounts + set Default startup profile."""

    def __init__(
        self,
        parent_window: Gtk.Window,
        profile_manager: ProfileManager,
        active_profile_id: str,
        on_switch_profile: Callable[[Profile], None],
        on_profiles_updated: Callable[[], None],
        on_notify: Callable[[str], None],
    ) -> None:
        super().__init__()
        self._parent_window = parent_window
        self._pm = profile_manager
        self._active_id = active_profile_id
        self._on_switch = on_switch_profile
        self._on_updated = on_profiles_updated
        self._on_notify = on_notify

        self.set_title("Profielen & Brand Accounts")
        self.set_content_width(640)
        self.set_content_height(500)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()

        self._stack = Adw.ViewStack()
        switcher = Adw.ViewSwitcher(stack=self._stack, policy=Adw.ViewSwitcherPolicy.WIDE)
        header.set_title_widget(switcher)
        toolbar.add_top_bar(header)

        # Tab 1: Saved Profiles & Brand Account Discovery
        self._profiles_page = self._build_profiles_tab()
        self._stack.add_titled_with_icon(
            self._profiles_page, "profiles", "Mijn Profielen", "avatar-default-symbolic"
        )

        # Tab 2: Manual Import (DevTools Headers / Cookie + Brand Account ID)
        self._import_page = self._build_import_tab()
        self._stack.add_titled_with_icon(
            self._import_page, "import", "Handmatig importeren", "document-open-symbolic"
        )

        toolbar.set_content(self._stack)
        self.set_child(toolbar)

        self._refresh_profiles_list()

    def _clear_box(self, box: Gtk.Box) -> None:
        child = box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            box.remove(child)
            child = nxt

    def _build_profiles_tab(self) -> Gtk.Widget:
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        clamp = Adw.Clamp(maximum_size=600)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        box.set_margin_top(18)
        box.set_margin_bottom(22)
        box.set_margin_start(18)
        box.set_margin_end(18)

        # Quick WebKit Login Card
        add_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        add_card.add_css_class("surprise-banner")
        add_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        add_text.set_hexpand(True)
        ah = Gtk.Label(label="Nooit meer handmatig van profiel wisselen", xalign=0.0)
        ah.add_css_class("title-4")
        ad = Gtk.Label(
            label="Log in via YouTube Music, kies je Brand Account / kanaal, en stel hem in als standaard profiel bij opstarten.",
            xalign=0.0,
            wrap=True,
        )
        ad.add_css_class("card-subtitle")
        add_text.append(ah)
        add_text.append(ad)
        add_card.append(add_text)

        login_btn = Gtk.Button()
        login_btn.set_child(_make_btn_label("list-add-symbolic", "Inloggen"))
        login_btn.add_css_class("pill")
        login_btn.add_css_class("suggested-action")
        login_btn.set_valign(Gtk.Align.CENTER)
        login_btn.connect("clicked", self._open_webkit_login)
        add_card.append(login_btn)
        box.append(add_card)

        self._profiles_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.append(self._profiles_list_box)

        # Discovered Brand Accounts section (shown dynamically when scanning an account)
        self._channels_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.append(self._channels_box)

        # Compact Brand Account guide card (keeps dialog balanced & informative)
        self._guide_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self._guide_card.add_css_class("glass-card-subtle")
        gh = Gtk.Label(label="HOE BRAND ACCOUNTS WERKEN", xalign=0.0)
        gh.add_css_class("learn-heading")
        self._guide_card.append(gh)

        tips = [
            (
                "system-users-symbolic",
                "Automatische kanaaldetectie: na inloggen worden al je gekoppelde YouTube Brand Accounts direct gevonden.",
            ),
            (
                "starred-symbolic",
                "Vast opstartprofiel: markeer jouw muziek-kanaal als standaard zodat YTMGnome altijd op het juiste profiel opent.",
            ),
            (
                "document-open-symbolic",
                "Blokkeert Google de ingebouwde login? Gebruik het tabblad 'Handmatig importeren' met cookies uit Firefox of Chrome.",
            ),
        ]
        for icon_name, tip_text in tips:
            tip_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            ti = Gtk.Image.new_from_icon_name(icon_name)
            ti.set_pixel_size(16)
            ti.set_opacity(0.75)
            ti.set_valign(Gtk.Align.START)
            ti.set_margin_top(2)
            tl = Gtk.Label(label=tip_text, xalign=0.0, wrap=True)
            tl.add_css_class("card-subtitle")
            tl.set_hexpand(True)
            tip_row.append(ti)
            tip_row.append(tl)
            self._guide_card.append(tip_row)
        box.append(self._guide_card)

        clamp.set_child(box)
        scroll.set_child(clamp)
        return scroll

    def _refresh_profiles_list(self) -> None:
        self._clear_box(self._profiles_list_box)
        default_id = self._pm.get_default_profile_id()

        h = Gtk.Label(label="OPGESLAGEN PROFIELEN", xalign=0.0)
        h.add_css_class("learn-heading")
        self._profiles_list_box.append(h)

        for prof in self._pm.list_profiles():
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            row.add_css_class("glass-card-subtle")

            info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            info.set_hexpand(True)

            name_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            nl = Gtk.Label(label=prof.name, xalign=0.0)
            nl.add_css_class("card-title")
            name_row.append(nl)

            if prof.id == self._active_id:
                name_row.append(make_icon_tag("object-select-symbolic", "Actief"))
            if prof.id == default_id:
                name_row.append(make_icon_tag("starred-symbolic", "Standaard"))
            if prof.brand_account_id:
                name_row.append(make_icon_tag("system-users-symbolic", "Brand Account"))
            info.append(name_row)

            sub_bits = [prof.handle]
            if prof.brand_account_id:
                sub_bits.append(f"PageId: {prof.brand_account_id}")
            sub_txt = " • ".join(p for p in sub_bits if p) or ("Openbare modus" if prof.is_guest else "Google-account")
            sl = Gtk.Label(label=sub_txt, xalign=0.0)
            sl.add_css_class("card-subtitle")
            info.append(sl)
            row.append(info)

            # Action buttons
            btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, valign=Gtk.Align.CENTER)
            if prof.id != self._active_id:
                use_btn = Gtk.Button(label="Gebruik")
                use_btn.add_css_class("mini-pill-toggle")
                use_btn.connect("clicked", lambda _b, p=prof: self._activate_profile(p))
                btns.append(use_btn)

            if prof.id != default_id:
                def_btn = Gtk.Button.new_from_icon_name("starred-symbolic")
                def_btn.set_tooltip_text("Instellen als standaard profiel bij opstarten")
                def_btn.add_css_class("flat")
                def_btn.add_css_class("control-icon-btn")
                def_btn.connect("clicked", lambda _b, p=prof: self._set_default(p))
                btns.append(def_btn)

            if prof.is_authenticated:
                scan_btn = Gtk.Button.new_from_icon_name("system-users-symbolic")
                scan_btn.set_tooltip_text("Zoek alle gekoppelde Brand Accounts / kanalen op dit account")
                scan_btn.add_css_class("flat")
                scan_btn.add_css_class("control-icon-btn")
                scan_btn.connect("clicked", lambda _b, p=prof: self._scan_brand_accounts(p))
                btns.append(scan_btn)

            if not prof.is_guest:
                del_btn = Gtk.Button.new_from_icon_name("user-trash-symbolic")
                del_btn.set_tooltip_text("Profiel verwijderen")
                del_btn.add_css_class("flat")
                del_btn.add_css_class("control-icon-btn")
                del_btn.connect("clicked", lambda _b, p=prof: self._delete_profile(p))
                btns.append(del_btn)

            row.append(btns)
            self._profiles_list_box.append(row)

    def _activate_profile(self, prof: Profile) -> None:
        self._active_id = prof.id
        self._on_switch(prof)
        self._refresh_profiles_list()
        self._on_notify(f"Overgeschakeld naar profiel: {prof.name}")

    def _set_default(self, prof: Profile) -> None:
        self._pm.set_default_profile(prof.id)
        self._refresh_profiles_list()
        self._on_updated()
        self._on_notify(f"\"{prof.name}\" is nu je standaard opstartprofiel!")

    def _delete_profile(self, prof: Profile) -> None:
        was_active = prof.id == self._active_id
        self._pm.delete_profile(prof.id)
        if was_active:
            new_prof = self._pm.get_default_profile()
            self._active_id = new_prof.id
            self._on_switch(new_prof)
        self._refresh_profiles_list()
        self._on_updated()
        self._on_notify(f"Profiel \"{prof.name}\" verwijderd.")

    def _open_webkit_login(self, *_args: Any) -> None:
        dlg = WebKitLoginDialog(on_captured=self._on_webkit_profile_captured)
        dlg.present(self._parent_window)

    def _on_webkit_profile_captured(self, prof: Profile) -> None:
        saved = self._pm.save_profile(prof, make_default=True)
        self._active_id = saved.id
        self._on_switch(saved)
        self._on_updated()
        self._refresh_profiles_list()
        if saved.discovered_channels and len(saved.discovered_channels) > 1:
            self._render_discovered_channels(saved, saved.discovered_channels)
            self._on_notify(
                f"Ingelogd als {saved.name}! Kies eventueel een ander Brand Account hieronder."
            )
        else:
            self._on_notify(f"Profiel \"{saved.name}\" opgeslagen als standaard!")

    def _scan_brand_accounts(self, prof: Profile) -> None:
        self._clear_box(self._channels_box)
        sp = Gtk.Spinner()
        sp.start()
        row = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
        row.append(sp)
        row.append(Gtk.Label(label="Brand Accounts / YouTube-kanalen ophalen…"))
        self._channels_box.append(row)

        def _worker() -> None:
            channels = discover_youtube_channels(
                prof.get_cookie_string(),
                prof.auth_user,
                prof.headers.get("User-Agent", DEFAULT_USER_AGENT),
            )
            if channels:
                prof.discovered_channels = channels
                self._pm.save_profile(prof, make_default=False)
            GLib.idle_add(self._render_discovered_channels, prof, channels)

        threading.Thread(target=_worker, daemon=True).start()

    def _render_discovered_channels(
        self, base_prof: Profile, channels: list[dict[str, str]]
    ) -> bool:
        self._clear_box(self._channels_box)
        if not channels:
            lbl = Gtk.Label(
                label="Geen extra Brand Accounts gevonden voor dit account.",
                xalign=0.0,
            )
            lbl.add_css_class("card-subtitle")
            self._channels_box.append(lbl)
            return False

        h = Gtk.Label(label="GEVONDEN KANALEN / BRAND ACCOUNTS (KLIK OM ALS PROFIEL TOE TE VOEGEN)", xalign=0.0)
        h.add_css_class("learn-heading")
        self._channels_box.append(h)

        for ch in channels:
            r = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            r.add_css_class("glass-card-subtle")
            t = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            t.set_hexpand(True)
            nl = Gtk.Label(label=ch.get("name", "Kanaal"), xalign=0.0)
            nl.add_css_class("card-title")
            sub = " • ".join(
                p
                for p in [
                    ch.get("handle", ""),
                    f"Brand ID: {ch['brand_account_id']}" if ch.get("brand_account_id") else "Hoofdaccount",
                ]
                if p
            )
            sl = Gtk.Label(label=sub, xalign=0.0)
            sl.add_css_class("card-subtitle")
            t.append(nl)
            t.append(sl)
            r.append(t)

            add_b = Gtk.Button(label="Kies & maak standaard")
            add_b.add_css_class("mini-pill-toggle")
            add_b.set_valign(Gtk.Align.CENTER)
            add_b.connect("clicked", lambda _b, c=ch: self._pick_channel(base_prof, c))
            r.append(add_b)
            self._channels_box.append(r)
        return False

    def _pick_channel(self, base_prof: Profile, ch: dict[str, str]) -> None:
        new_prof = self._pm.create_profile_from_channel(base_prof, ch, make_default=True)
        self._active_id = new_prof.id
        self._on_switch(new_prof)
        self._on_updated()
        self._refresh_profiles_list()
        self._on_notify(f"Brand Account \"{new_prof.name}\" opgeslagen als standaard profiel!")

    # --- Tab 2: Manual Header / Cookie Import ---

    def _build_import_tab(self) -> Gtk.Widget:
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        clamp = Adw.Clamp(maximum_size=600)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_margin_top(20)
        box.set_margin_bottom(24)
        box.set_margin_start(18)
        box.set_margin_end(18)

        guide = Gtk.Label(
            label=(
                "Alternatieve methode (als Google-login in WebKit geblokkeerd wordt):\n"
                "1. Open music.youtube.com in Firefox/Chrome en schakel naar jouw Brand Account.\n"
                "2. Open DevTools (F12) → Netwerk → klik een /browse request → kopieer 'Request Headers' (of Copy as cURL).\n"
                "3. Plak ze hieronder — YTMGnome detecteert automatisch je cookies én je X-Goog-PageId (Brand Account)!"
            ),
            xalign=0.0,
            wrap=True,
        )
        guide.add_css_class("learn-body")
        box.append(guide)

        self._imp_name = Adw.EntryRow(title="Profielnaam (bijv. Mijn Muziek)")
        self._imp_brand = Adw.EntryRow(title="Brand Account ID / X-Goog-PageId (optioneel, automatisch uit headers)")
        self._imp_default = Adw.SwitchRow(title="Instellen als standaard profiel bij opstarten", active=True)

        grp = Adw.PreferencesGroup()
        grp.add(self._imp_name)
        grp.add(self._imp_brand)
        grp.add(self._imp_default)
        box.append(grp)

        lbl_h = Gtk.Label(label="REQUEST HEADERS, CURL OF COOKIE-STRING", xalign=0.0)
        lbl_h.add_css_class("learn-heading")
        box.append(lbl_h)

        tv_scroll = Gtk.ScrolledWindow()
        tv_scroll.set_size_request(-1, 150)
        tv_scroll.add_css_class("glass-card-subtle")
        self._imp_text = Gtk.TextView()
        self._imp_text.set_wrap_mode(Gtk.WrapMode.CHAR)
        tv_scroll.set_child(self._imp_text)
        box.append(tv_scroll)

        self._imp_status = Gtk.Label(label="", xalign=0.0, wrap=True)
        self._imp_status.add_css_class("card-subtitle")
        box.append(self._imp_status)

        save_btn = Gtk.Button(label="Profiel importeren & opslaan")
        save_btn.add_css_class("pill")
        save_btn.add_css_class("suggested-action")
        save_btn.set_halign(Gtk.Align.END)
        save_btn.connect("clicked", self._on_import_save)
        box.append(save_btn)

        clamp.set_child(box)
        scroll.set_child(clamp)
        return scroll

    def _on_import_save(self, btn: Gtk.Button) -> None:
        buf = self._imp_text.get_buffer()
        raw = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True)
        headers, auth_user, detected_brand = parse_raw_headers(raw)

        cookie = headers.get("Cookie", "")
        if "__Secure-3PAPISID" not in cookie and "SAPISID" not in cookie:
            self._imp_status.set_label(
                "Fout: geen geldige YouTube-cookies (__Secure-3PAPISID / SAPISID) gevonden in de geplakte tekst."
            )
            return

        manual_brand = self._imp_brand.get_text().strip()
        brand_id = manual_brand or detected_brand
        if brand_id:
            headers["X-Goog-PageId"] = brand_id

        name = self._imp_name.get_text().strip() or "Geïmporteerd Profiel"
        make_def = self._imp_default.get_active()
        btn.set_sensitive(False)
        self._imp_status.set_label("Profiel valideren & Brand Accounts scannen…")

        def _worker() -> None:
            channels = discover_youtube_channels(cookie, auth_user, headers.get("User-Agent", DEFAULT_USER_AGENT))
            handle = ""
            avatar = ""
            for ch in channels:
                if brand_id and ch.get("brand_account_id") == brand_id:
                    nonlocal_name = ch["name"] if name == "Geïmporteerd Profiel" and ch.get("name") else name
                    handle = ch.get("handle", "")
                    avatar = ch.get("avatar_url", "")
                    break
            else:
                nonlocal_name = name

            prof = Profile(
                id=f"prof_{uuid.uuid4().hex[:10]}",
                name=nonlocal_name,
                handle=handle,
                avatar_url=avatar,
                brand_account_id=brand_id,
                auth_user=auth_user,
                headers=headers,
                discovered_channels=channels,
            )

            def _done() -> bool:
                saved = self._pm.save_profile(prof, make_default=make_def)
                self._active_id = saved.id
                self._on_switch(saved)
                self._on_updated()
                self._refresh_profiles_list()
                btn.set_sensitive(True)
                self._imp_status.set_label(f"Opgeslagen als \"{saved.name}\"!")
                self._stack.set_visible_child_name("profiles")
                if len(channels) > 1:
                    self._render_discovered_channels(saved, channels)
                self._on_notify(f"Profiel \"{saved.name}\" succesvol geïmporteerd!")
                return False

            GLib.idle_add(_done)

        threading.Thread(target=_worker, daemon=True).start()
