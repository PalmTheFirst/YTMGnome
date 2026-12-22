"""Dedicated native GNOME Login Screen for YouTube Music (zero embedded webpages / zero WebKit).

Provides a multi-step native Libadwaita login window supporting:
1. 1-click automatic browser session import (Chrome, Firefox, Chromium, Brave, Edge, Vivaldi, etc.)
2. Native Google OAuth 2.0 Device Code flow (opens google.com/device in user's own browser)
3. Smart file & clipboard import (cookies.txt, browser.json, oauth.json, cURL, fetch, Request Headers)
4. Interactive YouTube Profile & Brand Account channel selector with live verification
"""

from __future__ import annotations

import contextlib
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from ytmgnome.config import SettingsManager
from ytmgnome.services.image_cache import ImageCache
from ytmgnome.services.profiles import (
    DEFAULT_USER_AGENT,
    BrowserSource,
    Profile,
    ProfileManager,
    _extract_sapisid,
    detect_installed_browsers,
    extract_cookies_from_browser_source,
    is_running_in_flatpak,
    parse_oauth_json,
    parse_raw_headers,
    poll_oauth_device_token,
    start_oauth_device_flow,
    verify_browser_session,
)
from ytmgnome.ui.widgets import make_async_picture, make_icon_tag


def _make_btn_content(icon_name: str, label: str) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, halign=Gtk.Align.CENTER)
    ico = Gtk.Image.new_from_icon_name(icon_name)
    ico.set_pixel_size(15)
    box.append(ico)
    box.append(Gtk.Label(label=label))
    return box


class LoginWindow(Adw.Window):
    """Separate native GNOME login window — no embedded WebKit webpage."""

    def __init__(
        self,
        settings: SettingsManager,
        profile_manager: ProfileManager,
        image_cache: ImageCache,
        on_logged_in: Callable[[Profile], None],
        on_continue_guest: Callable[[], None] | None = None,
        application: Adw.Application | None = None,
        transient_for: Gtk.Window | None = None,
        startup_mode: bool = False,
    ) -> None:
        super().__init__()
        if application is not None:
            self.set_application(application)
        if transient_for is not None:
            self.set_transient_for(transient_for)
            self.set_modal(True)

        self._settings = settings
        self._pm = profile_manager
        self._image_cache = image_cache
        self._on_logged_in = on_logged_in
        self._on_continue_guest = on_continue_guest
        self._startup_mode = startup_mode
        self._completed = False

        # OAuth polling cancellation event
        self._oauth_cancel = threading.Event()
        self._oauth_active_code = ""
        self._oauth_verify_url = "https://www.google.com/device"

        # Pending verified browser session for Step 2 (Channel / Brand Account Picker)
        self._pending_headers: dict[str, str] = {}
        self._pending_auth_user: str = "0"
        self._pending_channels: list[dict[str, str]] = []
        self._selected_channel_idx: int = 0

        self.set_title("Inloggen — YTMGnome")
        self.set_default_size(580, 680)
        self.add_css_class("main-window")
        self.add_css_class("login-window")

        self._toast_overlay = Adw.ToastOverlay()
        self.set_content(self._toast_overlay)

        bg_overlay = Gtk.Overlay()
        self._toast_overlay.set_child(bg_overlay)

        ambient = Gtk.Box()
        ambient.add_css_class("window-ambient-veil")
        ambient.set_hexpand(True)
        ambient.set_vexpand(True)
        bg_overlay.set_child(ambient)

        self._nav = Adw.NavigationView()
        self._nav.add_css_class("unified-nav-view")
        bg_overlay.add_overlay(self._nav)

        self._nav.add(self._build_methods_page())
        self.connect("close-request", self._on_close_request)

    def _make_app_icon(self, size: int) -> Gtk.Image:
        display = Gdk.Display.get_default()
        if display is not None:
            theme = Gtk.IconTheme.get_for_display(display)
            if theme.has_icon("nl.ytmgnome.App"):
                ico = Gtk.Image.new_from_icon_name("nl.ytmgnome.App")
                ico.set_pixel_size(size)
                return ico
        local_svg = Path(__file__).resolve().parents[2] / "assets" / "icons" / "nl.ytmgnome.App.svg"
        if local_svg.is_file():
            ico = Gtk.Image.new_from_file(str(local_svg))
            ico.set_pixel_size(size)
            return ico
        ico = Gtk.Image.new_from_icon_name("audio-x-generic-symbolic")
        ico.set_pixel_size(size)
        return ico

    def _toast(self, message: str) -> None:
        toast = Adw.Toast.new(message)
        toast.set_timeout(3)
        self._toast_overlay.add_toast(toast)

    def _on_close_request(self, *_args: Any) -> bool:
        self._oauth_cancel.set()
        if self._startup_mode and not self._completed and self._on_continue_guest is not None:
            # If user closes startup login window with X, exit gracefully rather than hanging
            return False
        return False

    def _complete_login(self, profile: Profile) -> None:
        self._completed = True
        self._oauth_cancel.set()
        self._settings.set("skip_startup_login", False)
        cb = self._on_logged_in
        # Invoke callback BEFORE closing so the app stays alive when transitioning to MainWindow
        cb(profile)
        self.close()

    def _continue_as_guest(self) -> None:
        self._completed = True
        self._oauth_cancel.set()
        if self._on_continue_guest is not None:
            cb = self._on_continue_guest
            cb()
            self.close()
        else:
            self.close()

    # =========================================================================
    # PAGE 1: Method Selection (1-Click Browser, Google OAuth Device Code, Import)
    # =========================================================================

    def _build_methods_page(self) -> Adw.NavigationPage:
        page = Adw.NavigationPage(title="Inloggen", tag="methods")
        page.add_css_class("unified-content-pane")

        toolbar = Adw.ToolbarView()
        toolbar.add_css_class("unified-toolbar")

        header = Adw.HeaderBar()
        header.add_css_class("unified-header")
        header.set_show_title(False)
        toolbar.add_top_bar(header)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_vexpand(True)

        clamp = Adw.Clamp(maximum_size=520)
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        root.set_margin_top(20)
        root.set_margin_bottom(24)
        root.set_margin_start(20)
        root.set_margin_end(20)

        # Native GNOME Hero Card
        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, halign=Gtk.Align.CENTER)
        hero.add_css_class("login-hero-box")

        icon_badge = Gtk.Box(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        icon_badge.add_css_class("login-icon-badge")
        ico = self._make_app_icon(52)
        icon_badge.append(ico)
        hero.append(icon_badge)

        title = Gtk.Label(label="Inloggen bij YouTube Music")
        title.add_css_class("title-1")
        hero.append(title)

        sub = Gtk.Label(
            label="Koppel je YouTube-profiel of Brand Account om je afspeellijsten, gelikete nummers en persoonlijke startpagina te laden.",
            wrap=True,
            justify=Gtk.Justification.CENTER,
        )
        sub.add_css_class("card-subtitle")
        hero.append(sub)
        root.append(hero)

        # Inline status / error area for browser import
        self._browser_status_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self._browser_status_box.add_css_class("glass-card-subtle")
        self._browser_status_box.set_visible(False)
        self._browser_spinner = Gtk.Spinner()
        self._browser_status_lbl = Gtk.Label(label="", xalign=0.0, wrap=True)
        self._browser_status_lbl.add_css_class("learn-body")
        self._browser_status_lbl.set_hexpand(True)
        self._browser_status_box.append(self._browser_spinner)
        self._browser_status_box.append(self._browser_status_lbl)
        root.append(self._browser_status_box)

        # Section 1: 1-Click Automatic Browser Cookie Import
        self._browser_group = Adw.PreferencesGroup(
            title="Snel inloggen via je eigen browser",
            description="Leest veilig je bestaande YouTube Music-sessie uit zonder ingebouwde webpagina.",
        )
        rescan_btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        rescan_btn.add_css_class("flat")
        rescan_btn.set_tooltip_text("Browsers opnieuw zoeken")
        rescan_btn.connect("clicked", lambda *_: self._populate_browsers())
        self._browser_group.set_header_suffix(rescan_btn)
        self._browser_rows: list[Gtk.Widget] = []
        self._populate_browsers()
        root.append(self._browser_group)

        # Section 2: Native Alternative Auth Methods
        alt_group = Adw.PreferencesGroup(title="Andere inlogmethoden")

        oauth_row = Adw.ActionRow(
            title="Google Apparaatcode (OAuth)",
            subtitle="Krijg een korte code en bevestig veilig in je eigen browser — vernieuwt automatisch",
            activatable=True,
        )
        oauth_row.add_prefix(Gtk.Image.new_from_icon_name("dialog-password-symbolic"))
        oauth_row.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))
        oauth_row.connect("activated", lambda *_: self._nav.push(self._build_oauth_page()))
        alt_group.add(oauth_row)

        import_row = Adw.ActionRow(
            title="Cookies.txt of Headers importeren",
            subtitle="Open een cookies.txt / browser.json bestand of plak DevTools headers / cURL",
            activatable=True,
        )
        import_row.add_prefix(Gtk.Image.new_from_icon_name("document-open-symbolic"))
        import_row.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))
        import_row.connect("activated", lambda *_: self._nav.push(self._build_import_page()))
        alt_group.add(import_row)

        root.append(alt_group)

        # Section 3: Saved profiles shortcut (useful when returning to Login screen)
        saved_users = [p for p in self._pm.list_profiles() if not p.is_guest and p.is_authenticated]
        if saved_users and self._startup_mode:
            saved_grp = Adw.PreferencesGroup(title="Bestaande profielen")
            for prof in saved_users:
                r = Adw.ActionRow(
                    title=prof.name,
                    subtitle=prof.handle or ("Brand Account" if prof.brand_account_id else "YouTube Profiel"),
                    activatable=True,
                    use_markup=False,
                )
                r.add_prefix(Gtk.Image.new_from_icon_name("avatar-default-symbolic"))
                r.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))
                r.connect("activated", lambda _row, p=prof: self._complete_login(p))
                saved_grp.add(r)
            root.append(saved_grp)

        clamp.set_child(root)
        scroll.set_child(clamp)
        toolbar.set_content(scroll)

        # Bottom action bar (Guest option on startup, Cancel when opened from MainWindow)
        bottom_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, halign=Gtk.Align.CENTER)
        bottom_bar.set_margin_top(10)
        bottom_bar.set_margin_bottom(14)
        bottom_bar.set_margin_start(16)
        bottom_bar.set_margin_end(16)

        if self._startup_mode or self._on_continue_guest is not None:
            guest_btn = Gtk.Button(label="Doorgaan zonder account (Gast)")
            guest_btn.add_css_class("flat")
            guest_btn.connect("clicked", lambda *_: self._continue_as_guest())
            bottom_bar.append(guest_btn)
        else:
            cancel_btn = Gtk.Button(label="Sluiten")
            cancel_btn.add_css_class("flat")
            cancel_btn.connect("clicked", lambda *_: self.close())
            bottom_bar.append(cancel_btn)

        toolbar.add_bottom_bar(bottom_bar)
        page.set_child(toolbar)
        return page

    def _populate_browsers(self) -> None:
        for w in self._browser_rows:
            self._browser_group.remove(w)
        self._browser_rows.clear()

        sources = detect_installed_browsers()
        if not sources:
            hint = (
                "Flatpak-sandbox blokkeert directe toegang tot browsercookies. "
                "Gebruik 'Google Apparaatcode (OAuth)' of 'Cookies.txt / Headers importeren' hieronder."
                if is_running_in_flatpak()
                else "Geen lokale browserprofielen met cookies gevonden. Gebruik een van de methoden hieronder."
            )
            empty_row = Adw.ActionRow(
                title="Geen direct leesbare browser gevonden",
                subtitle=hint,
            )
            empty_row.add_prefix(Gtk.Image.new_from_icon_name("dialog-information-symbolic"))
            self._browser_group.add(empty_row)
            self._browser_rows.append(empty_row)
            return

        for src in sources:
            row = Adw.ActionRow(
                title=src.display_name,
                subtitle=f"Profiel: {src.profile_name}",
                use_markup=False,
            )
            row.add_prefix(Gtk.Image.new_from_icon_name("web-browser-symbolic"))
            btn = Gtk.Button(label="Koppelen")
            btn.add_css_class("pill")
            btn.add_css_class("suggested-action")
            btn.set_valign(Gtk.Align.CENTER)
            btn.connect("clicked", lambda b, s=src: self._on_browser_connect(s, b))
            row.add_suffix(btn)
            row.set_activatable_widget(btn)
            self._browser_group.add(row)
            self._browser_rows.append(row)

    def _set_browser_status(self, text: str, loading: bool = False, is_error: bool = False) -> None:
        self._browser_status_box.set_visible(bool(text))
        self._browser_status_lbl.set_label(text)
        self._browser_spinner.set_visible(loading)
        if loading:
            self._browser_spinner.start()
        else:
            self._browser_spinner.stop()
        if is_error:
            self._browser_status_box.add_css_class("login-error-card")
        else:
            self._browser_status_box.remove_css_class("login-error-card")

    def _on_browser_connect(self, source: BrowserSource, btn: Gtk.Button) -> None:
        btn.set_sensitive(False)
        self._set_browser_status(
            f"YouTube-sessie uitlezen uit {source.display_name} ({source.profile_name})…",
            loading=True,
        )

        def _worker() -> None:
            try:
                cookie_str = extract_cookies_from_browser_source(source)
                headers, auth_user, brand_id = parse_raw_headers(cookie_str)
                GLib.idle_add(
                    self._set_browser_status,
                    "Sessie verifiëren & YouTube-profielen / Brand Accounts ophalen…",
                    True,
                    False,
                )
                ok, channels, _info, err = verify_browser_session(
                    headers, auth_user=auth_user, brand_account_id=brand_id
                )
                if not ok:
                    raise RuntimeError(err)

                def _success() -> bool:
                    btn.set_sensitive(True)
                    self._set_browser_status("", loading=False)
                    self._open_channel_picker(headers, auth_user, channels, brand_id)
                    return False

                GLib.idle_add(_success)
            except Exception as exc:
                msg = str(exc)

                def _fail() -> bool:
                    btn.set_sensitive(True)
                    self._set_browser_status(msg, loading=False, is_error=True)
                    return False

                GLib.idle_add(_fail)

        threading.Thread(target=_worker, daemon=True).start()

    # =========================================================================
    # PAGE 2: Native Google OAuth 2.0 Device Code Flow (Zero WebView)
    # =========================================================================

    def _build_oauth_page(self) -> Adw.NavigationPage:
        page = Adw.NavigationPage(title="Google Apparaatcode", tag="oauth")
        page.add_css_class("unified-content-pane")

        toolbar = Adw.ToolbarView()
        toolbar.add_css_class("unified-toolbar")
        header = Adw.HeaderBar()
        header.add_css_class("unified-header")
        toolbar.add_top_bar(header)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_vexpand(True)

        clamp = Adw.Clamp(maximum_size=500)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        box.set_margin_top(18)
        box.set_margin_bottom(24)
        box.set_margin_start(20)
        box.set_margin_end(20)

        intro = Gtk.Label(
            label="Log in via Google's officiële apparaatcode-methode. Je keurt de aanmelding goed in je eigen vertrouwde browser (met ondersteuning voor 2FA en Passkeys).",
            xalign=0.0,
            wrap=True,
        )
        intro.add_css_class("learn-body")
        box.append(intro)

        grp = Adw.PreferencesGroup(title="Google Cloud OAuth (TV-apparaat)")

        self._oauth_cid = Adw.EntryRow(title="Client ID")
        self._oauth_cid.set_text(str(self._settings.get("oauth_client_id", "")))
        grp.add(self._oauth_cid)

        self._oauth_csec = Adw.PasswordEntryRow(title="Client Secret")
        self._oauth_csec.set_text(str(self._settings.get("oauth_client_secret", "")))
        grp.add(self._oauth_csec)

        guide_exp = Adw.ExpanderRow(
            title="Hoe kom ik aan een gratis Client ID?",
            subtitle="Eenmalige instelling in Google Cloud Console (2 minuten)",
        )
        steps_text = (
            "1. Ga naar console.cloud.google.com en maak een nieuw project aan.\n"
            "2. Schakel onder 'APIs & Services → Library' de 'YouTube Data API v3' in.\n"
            "3. Configureer het 'OAuth consent screen' (External) en voeg je eigen e-mail toe als Test User.\n"
            "4. Maak bij 'Credentials → Create Credentials → OAuth client ID' een sleutel aan met type "
            "'TVs and Limited Input devices' en plak Client ID + Secret hierboven."
        )
        guide_lbl = Gtk.Label(label=steps_text, xalign=0.0, wrap=True)
        guide_lbl.add_css_class("card-subtitle")
        guide_lbl.set_margin_top(10)
        guide_lbl.set_margin_bottom(10)
        guide_lbl.set_margin_start(14)
        guide_lbl.set_margin_end(14)
        guide_exp.add_row(guide_lbl)
        grp.add(guide_exp)

        box.append(grp)

        self._oauth_gen_btn = Gtk.Button()
        self._oauth_gen_btn.set_child(_make_btn_content("dialog-password-symbolic", "Genereer inlogcode"))
        self._oauth_gen_btn.add_css_class("pill")
        self._oauth_gen_btn.add_css_class("suggested-action")
        self._oauth_gen_btn.set_halign(Gtk.Align.CENTER)
        self._oauth_gen_btn.connect("clicked", self._on_oauth_start)
        box.append(self._oauth_gen_btn)

        # Device Code Card (revealed once Google returns user_code)
        self._oauth_code_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self._oauth_code_card.add_css_class("glass-panel")
        self._oauth_code_card.set_margin_top(6)
        self._oauth_code_card.set_visible(False)

        card_in = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        card_in.set_margin_top(18)
        card_in.set_margin_bottom(18)
        card_in.set_margin_start(18)
        card_in.set_margin_end(18)

        c_head = Gtk.Label(label="VOER DEZE CODE IN OP GOOGLE.COM/DEVICE", xalign=0.5)
        c_head.add_css_class("learn-heading")
        card_in.append(c_head)

        self._oauth_code_lbl = Gtk.Label(label="")
        self._oauth_code_lbl.add_css_class("oauth-code-display")
        self._oauth_code_lbl.set_selectable(True)
        card_in.append(self._oauth_code_lbl)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10, halign=Gtk.Align.CENTER)
        copy_btn = Gtk.Button()
        copy_btn.set_child(_make_btn_content("edit-copy-symbolic", "Kopieer code"))
        copy_btn.add_css_class("pill")
        copy_btn.add_css_class("mini-pill-toggle")
        copy_btn.connect("clicked", self._on_copy_oauth_code)
        btn_row.append(copy_btn)

        open_btn = Gtk.Button()
        open_btn.set_child(_make_btn_content("external-link-symbolic", "Open google.com/device"))
        open_btn.add_css_class("pill")
        open_btn.add_css_class("suggested-action")
        open_btn.connect("clicked", self._on_open_oauth_url)
        btn_row.append(open_btn)
        card_in.append(btn_row)

        poll_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, halign=Gtk.Align.CENTER)
        self._oauth_poll_spinner = Gtk.Spinner()
        self._oauth_poll_lbl = Gtk.Label(label="Wachten op goedkeuring in je browser…")
        self._oauth_poll_lbl.add_css_class("card-subtitle")
        poll_row.append(self._oauth_poll_spinner)
        poll_row.append(self._oauth_poll_lbl)
        card_in.append(poll_row)

        self._oauth_code_card.append(card_in)
        box.append(self._oauth_code_card)

        self._oauth_err_lbl = Gtk.Label(label="", xalign=0.0, wrap=True)
        self._oauth_err_lbl.add_css_class("card-subtitle")
        self._oauth_err_lbl.set_visible(False)
        box.append(self._oauth_err_lbl)

        clamp.set_child(box)
        scroll.set_child(clamp)
        toolbar.set_content(scroll)
        page.set_child(toolbar)
        page.connect("hidden", lambda *_: self._oauth_cancel.set())
        return page

    def _on_copy_oauth_code(self, *_args: Any) -> None:
        if not self._oauth_active_code:
            return
        display = Gdk.Display.get_default()
        if display:
            display.get_clipboard().set(self._oauth_active_code)
            self._toast("Inlogcode gekopieerd naar klembord!")

    def _on_open_oauth_url(self, *_args: Any) -> None:
        url = self._oauth_verify_url
        if self._oauth_active_code and "user_code=" not in url:
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}user_code={self._oauth_active_code}"
        try:
            launcher = Gtk.UriLauncher.new(url)
            launcher.launch(self, None, lambda *_a: None)
        except Exception as exc:
            self._toast(f"Kon browser niet openen: {exc}")

    def _on_oauth_start(self, btn: Gtk.Button) -> None:
        cid = self._oauth_cid.get_text().strip()
        csec = self._oauth_csec.get_text().strip()
        if not cid or not csec:
            self._oauth_err_lbl.set_label("Vul zowel Client ID als Client Secret in.")
            self._oauth_err_lbl.set_visible(True)
            return

        self._settings.set("oauth_client_id", cid)
        self._settings.set("oauth_client_secret", csec)
        self._oauth_err_lbl.set_visible(False)
        btn.set_sensitive(False)
        self._oauth_cancel.set()
        self._oauth_cancel = threading.Event()
        cancel_ev = self._oauth_cancel

        def _worker() -> None:
            try:
                code_data = start_oauth_device_flow(cid)
                user_code = str(code_data.get("user_code") or "")
                device_code = str(code_data.get("device_code") or "")
                verify_url = str(code_data.get("verification_url") or "https://www.google.com/device")
                interval = max(3, int(code_data.get("interval") or 5))
                expires_in = int(code_data.get("expires_in") or 900)
                deadline = time.time() + expires_in

                def _show_code() -> bool:
                    self._oauth_active_code = user_code
                    self._oauth_verify_url = verify_url
                    self._oauth_code_lbl.set_label(user_code)
                    self._oauth_code_card.set_visible(True)
                    self._oauth_poll_spinner.start()
                    self._oauth_poll_lbl.set_label("Wachten op goedkeuring in je browser…")
                    btn.set_sensitive(True)
                    return False

                GLib.idle_add(_show_code)

                # Poll Google until approved, cancelled, or expired
                while not cancel_ev.is_set() and time.time() < deadline:
                    if cancel_ev.wait(interval):
                        return
                    status, payload = poll_oauth_device_token(cid, csec, device_code)
                    if status == "pending":
                        continue
                    if status == "slow_down":
                        interval += 3
                        continue
                    if status == "error":
                        raise RuntimeError(str(payload))
                    if status == "ok" and isinstance(payload, dict):
                        GLib.idle_add(
                            self._oauth_poll_lbl.set_label,
                            "Goedgekeurd! Accountgegevens ophalen…",
                        )
                        prof = self._build_oauth_profile(payload, cid, csec)

                        def _done() -> bool:
                            self._oauth_poll_spinner.stop()
                            saved = self._pm.save_profile(prof, make_default=True)
                            self._complete_login(saved)
                            return False

                        GLib.idle_add(_done)
                        return

                if not cancel_ev.is_set():
                    raise RuntimeError("De inlogcode is verlopen. Probeer opnieuw.")
            except Exception as exc:
                msg = str(exc)

                def _fail() -> bool:
                    btn.set_sensitive(True)
                    self._oauth_poll_spinner.stop()
                    self._oauth_code_card.set_visible(False)
                    self._oauth_err_lbl.set_label(msg)
                    self._oauth_err_lbl.set_visible(True)
                    return False

                GLib.idle_add(_fail)

        threading.Thread(target=_worker, daemon=True).start()

    def _build_oauth_profile(
        self, token: dict[str, Any], client_id: str, client_secret: str
    ) -> Profile:
        name = "YouTube Music (OAuth)"
        handle = ""
        avatar = ""
        with contextlib.suppress(Exception):
            from ytmusicapi import OAuthCredentials, YTMusic

            yt = YTMusic(
                auth=dict(token),
                oauth_credentials=OAuthCredentials(client_id=client_id, client_secret=client_secret),
                language="nl",
            )
            info = yt.get_account_info()
            if isinstance(info, dict):
                name = str(info.get("accountName") or name)
                handle = str(info.get("channelHandle") or "")
                avatar = str(info.get("accountPhotoUrl") or "")

        return Profile(
            id="",
            name=name,
            handle=handle,
            avatar_url=avatar,
            auth_type="oauth",
            oauth_token=token,
            oauth_client_id=client_id,
            oauth_client_secret=client_secret,
        )

    # =========================================================================
    # PAGE 3: Smart File / Clipboard / Headers / cURL / cookies.txt Import
    # =========================================================================

    def _build_import_page(self) -> Adw.NavigationPage:
        page = Adw.NavigationPage(title="Cookies & Headers importeren", tag="import")
        page.add_css_class("unified-content-pane")

        toolbar = Adw.ToolbarView()
        toolbar.add_css_class("unified-toolbar")
        header = Adw.HeaderBar()
        header.add_css_class("unified-header")
        toolbar.add_top_bar(header)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_vexpand(True)

        clamp = Adw.Clamp(maximum_size=520)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        box.set_margin_top(18)
        box.set_margin_bottom(24)
        box.set_margin_start(20)
        box.set_margin_end(20)

        # File chooser option (works seamlessly in Flatpak via Portal!)
        file_grp = Adw.PreferencesGroup(title="Bestand importeren")
        file_row = Adw.ActionRow(
            title="cookies.txt, browser.json of oauth.json",
            subtitle="Bijv. geëxporteerd met een browserextensie of ytmusicapi",
        )
        file_row.add_prefix(Gtk.Image.new_from_icon_name("document-open-symbolic"))
        open_file_btn = Gtk.Button(label="Bestand kiezen…")
        open_file_btn.add_css_class("pill")
        open_file_btn.set_valign(Gtk.Align.CENTER)
        open_file_btn.connect("clicked", self._on_pick_auth_file)
        file_row.add_suffix(open_file_btn)
        file_grp.add(file_row)
        box.append(file_grp)

        # Paste section
        paste_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl_h = Gtk.Label(label="OF PLAK HEADERS / CURL / FETCH / COOKIES", xalign=0.0)
        lbl_h.add_css_class("learn-heading")
        lbl_h.set_hexpand(True)
        paste_head.append(lbl_h)

        paste_btn = Gtk.Button()
        paste_btn.set_child(_make_btn_content("edit-paste-symbolic", "Plak uit klembord"))
        paste_btn.add_css_class("mini-pill-toggle")
        paste_btn.connect("clicked", self._on_paste_clipboard)
        paste_head.append(paste_btn)
        box.append(paste_head)

        tv_scroll = Gtk.ScrolledWindow()
        tv_scroll.set_size_request(-1, 145)
        tv_scroll.add_css_class("glass-card-subtle")
        self._imp_text = Gtk.TextView()
        self._imp_text.set_wrap_mode(Gtk.WrapMode.CHAR)
        self._imp_text.get_buffer().connect("changed", self._on_import_text_changed)
        tv_scroll.set_child(self._imp_text)
        box.append(tv_scroll)

        self._imp_live_badge = Gtk.Label(
            label="Plak Request Headers, cURL, fetch(), browser.json of cookies.txt.",
            xalign=0.0,
            wrap=True,
        )
        self._imp_live_badge.add_css_class("card-subtitle")
        box.append(self._imp_live_badge)

        # Optional Brand Account override & guide
        opt_grp = Adw.PreferencesGroup()
        self._imp_brand = Adw.EntryRow(
            title="Brand Account ID / X-Goog-PageId (optioneel — wordt automatisch gedetecteerd)"
        )
        opt_grp.add(self._imp_brand)

        help_exp = Adw.ExpanderRow(
            title="Hoe kopieer ik headers uit Chrome of Firefox?",
            subtitle="3 korte stappen",
        )
        help_txt = (
            "1. Open music.youtube.com in je eigen browser (Chrome/Firefox) en log in.\n"
            "2. Druk op F12 → Netwerk (Network) → filter op 'browse' → klik op een POST request.\n"
            "3. Rechtsklik → 'Copy as cURL' (of kopieer de Request Headers) en klik op 'Plak uit klembord'."
        )
        hl = Gtk.Label(label=help_txt, xalign=0.0, wrap=True)
        hl.add_css_class("card-subtitle")
        hl.set_margin_top(10)
        hl.set_margin_bottom(10)
        hl.set_margin_start(14)
        hl.set_margin_end(14)
        help_exp.add_row(hl)
        opt_grp.add(help_exp)
        box.append(opt_grp)

        # Verify action button + spinner
        act_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10, halign=Gtk.Align.END)
        self._imp_spinner = Gtk.Spinner()
        self._imp_spinner.set_visible(False)
        act_row.append(self._imp_spinner)

        self._imp_verify_btn = Gtk.Button()
        self._imp_verify_btn.set_child(
            _make_btn_content("object-select-symbolic", "Verifiëren & profielen ophalen")
        )
        self._imp_verify_btn.add_css_class("pill")
        self._imp_verify_btn.add_css_class("suggested-action")
        self._imp_verify_btn.connect("clicked", self._on_verify_import)
        act_row.append(self._imp_verify_btn)
        box.append(act_row)

        clamp.set_child(box)
        scroll.set_child(clamp)
        toolbar.set_content(scroll)
        page.set_child(toolbar)
        return page

    def _on_pick_auth_file(self, *_args: Any) -> None:
        dialog = Gtk.FileDialog(title="Kies cookies.txt, browser.json of oauth.json")
        f_filter = Gtk.FileFilter()
        f_filter.set_name("Cookies & Auth bestanden (*.txt, *.json)")
        f_filter.add_pattern("*.txt")
        f_filter.add_pattern("*.json")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(f_filter)
        dialog.set_filters(filters)

        def _on_chosen(dlg: Gtk.FileDialog, res: Any) -> None:
            try:
                gfile = dlg.open_finish(res)
                if gfile is None:
                    return
                path = gfile.get_path()
                if not path:
                    return
                content = Path(path).read_text(encoding="utf-8", errors="ignore")
                self._imp_text.get_buffer().set_text(content)
                self._toast(f"Bestand geladen: {Path(path).name}")
            except Exception:
                pass

        dialog.open(self, None, _on_chosen)

    def _on_paste_clipboard(self, *_args: Any) -> None:
        display = Gdk.Display.get_default()
        if not display:
            return
        cb = display.get_clipboard()

        def _on_text(clipboard: Gdk.Clipboard, res: Any) -> None:
            try:
                text = clipboard.read_text_finish(res)
                if text:
                    self._imp_text.get_buffer().set_text(text)
            except Exception:
                self._toast("Kon klembord niet lezen.")

        cb.read_text_async(None, _on_text)

    def _on_import_text_changed(self, buf: Gtk.TextBuffer) -> None:
        raw = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True).strip()
        if not raw:
            self._imp_live_badge.set_label(
                "Plak Request Headers, cURL, fetch(), browser.json of cookies.txt."
            )
            return

        if parse_oauth_json(raw) is not None:
            self._imp_live_badge.set_label(
                "OAuth token-bestand herkend (oauth.json). Klik op 'Verifiëren' om te koppelen."
            )
            return

        headers, auth_user, brand_id = parse_raw_headers(raw)
        if _extract_sapisid(headers.get("Cookie", "")):
            extra = f" • Brand Account ID gedetecteerd ({brand_id})" if brand_id else ""
            self._imp_live_badge.set_label(
                f"Geldige YouTube-cookies herkend (AuthUser: {auth_user}{extra}). Klaar om te verifiëren!"
            )
        else:
            self._imp_live_badge.set_label(
                "Nog geen geldige YouTube-sessiecookies (__Secure-3PAPISID / SAPISID) gevonden in deze tekst."
            )

    def _on_verify_import(self, btn: Gtk.Button) -> None:
        buf = self._imp_text.get_buffer()
        raw = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True).strip()
        if not raw:
            self._imp_live_badge.set_label("Plak eerst je headers/cookies of kies een bestand.")
            return

        # Support direct oauth.json file import!
        oauth_tok = parse_oauth_json(raw)
        if oauth_tok is not None:
            cid = str(self._settings.get("oauth_client_id", "")).strip()
            csec = str(self._settings.get("oauth_client_secret", "")).strip()
            if not cid or not csec:
                self._imp_live_badge.set_label(
                    "Dit is een oauth.json bestand. Vul eerst Client ID & Secret in onder 'Google Apparaatcode (OAuth)'."
                )
                return
            btn.set_sensitive(False)
            self._imp_spinner.set_visible(True)
            self._imp_spinner.start()

            def _oauth_worker() -> None:
                try:
                    prof = self._build_oauth_profile(oauth_tok, cid, csec)

                    def _ok() -> bool:
                        btn.set_sensitive(True)
                        self._imp_spinner.stop()
                        self._imp_spinner.set_visible(False)
                        saved = self._pm.save_profile(prof, make_default=True)
                        self._complete_login(saved)
                        return False

                    GLib.idle_add(_ok)
                except Exception as exc:
                    err = str(exc)

                    def _err() -> bool:
                        btn.set_sensitive(True)
                        self._imp_spinner.stop()
                        self._imp_spinner.set_visible(False)
                        self._imp_live_badge.set_label(f"OAuth import mislukt: {err}")
                        return False

                    GLib.idle_add(_err)

            threading.Thread(target=_oauth_worker, daemon=True).start()
            return

        headers, auth_user, detected_brand = parse_raw_headers(raw)
        if not _extract_sapisid(headers.get("Cookie", "")):
            self._imp_live_badge.set_label(
                "Fout: geen geldige YouTube-cookies (__Secure-3PAPISID / SAPISID) gevonden."
            )
            return

        manual_brand = self._imp_brand.get_text().strip()
        brand_id = manual_brand or detected_brand
        if brand_id:
            headers["X-Goog-PageId"] = brand_id

        btn.set_sensitive(False)
        self._imp_spinner.set_visible(True)
        self._imp_spinner.start()
        self._imp_live_badge.set_label("Verbinding met YouTube Music testen & profielen ophalen…")

        def _worker() -> None:
            ok, channels, _info, err = verify_browser_session(
                headers, auth_user=auth_user, brand_account_id=brand_id
            )

            def _done() -> bool:
                btn.set_sensitive(True)
                self._imp_spinner.stop()
                self._imp_spinner.set_visible(False)
                if not ok:
                    self._imp_live_badge.set_label(err)
                    return False
                self._imp_live_badge.set_label("Verificatie geslaagd!")
                self._open_channel_picker(headers, auth_user, channels, brand_id)
                return False

            GLib.idle_add(_done)

        threading.Thread(target=_worker, daemon=True).start()

    # =========================================================================
    # PAGE 4: Native YouTube Profile / Brand Account Picker (Step 2)
    # =========================================================================

    def _open_channel_picker(
        self,
        headers: dict[str, str],
        auth_user: str,
        channels: list[dict[str, str]],
        preferred_brand_id: str = "",
    ) -> None:
        self._pending_headers = dict(headers)
        self._pending_auth_user = auth_user
        self._pending_channels = list(channels)

        # Pick best default index: matching preferred_brand_id, else is_selected, else 0
        self._selected_channel_idx = 0
        for idx, ch in enumerate(channels):
            if preferred_brand_id and ch.get("brand_account_id") == preferred_brand_id:
                self._selected_channel_idx = idx
                break
        else:
            for idx, ch in enumerate(channels):
                if ch.get("is_selected") == "1":
                    self._selected_channel_idx = idx
                    break

        self._nav.push(self._build_channels_page())

    def _build_channels_page(self) -> Adw.NavigationPage:
        page = Adw.NavigationPage(title="Kies YouTube-profiel", tag="channels")
        page.add_css_class("unified-content-pane")

        toolbar = Adw.ToolbarView()
        toolbar.add_css_class("unified-toolbar")
        header = Adw.HeaderBar()
        header.add_css_class("unified-header")
        toolbar.add_top_bar(header)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_vexpand(True)

        clamp = Adw.Clamp(maximum_size=500)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        box.set_margin_top(18)
        box.set_margin_bottom(24)
        box.set_margin_start(20)
        box.set_margin_end(20)

        head = Gtk.Label(label="Kies jouw YouTube-profiel", xalign=0.0)
        head.add_css_class("title-2")
        box.append(head)

        sub = Gtk.Label(
            label="Verbinding met YouTube Music is gelukt! Selecteer met welk profiel of Brand Account je wilt inloggen.",
            xalign=0.0,
            wrap=True,
        )
        sub.add_css_class("card-subtitle")
        box.append(sub)

        # Radio cards for each discovered channel / Brand Account
        list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        first_check: Gtk.CheckButton | None = None

        for idx, ch in enumerate(self._pending_channels):
            card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            card.add_css_class("glass-card-subtle")

            chk = Gtk.CheckButton()
            chk.set_valign(Gtk.Align.CENTER)
            if first_check is None:
                first_check = chk
            else:
                chk.set_group(first_check)
            if idx == self._selected_channel_idx:
                chk.set_active(True)
            chk.connect("toggled", lambda b, i=idx: self._on_channel_radio_toggled(b, i))
            card.append(chk)

            avatar = make_async_picture(
                self._image_cache,
                ch.get("avatar_url", ""),
                44,
                44,
                css_class="rounded-avatar",
                fallback_icon="avatar-default-symbolic",
            )
            card.append(avatar)

            meta = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, valign=Gtk.Align.CENTER)
            meta.set_hexpand(True)

            name_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            nl = Gtk.Label(label=ch.get("name", "YouTube Profiel"), xalign=0.0)
            nl.add_css_class("card-title")
            name_row.append(nl)
            if ch.get("brand_account_id"):
                name_row.append(make_icon_tag("system-users-symbolic", "Brand Account"))
            else:
                name_row.append(make_icon_tag("avatar-default-symbolic", "Hoofdaccount"))
            meta.append(name_row)

            sub_bits = [ch.get("handle", "")]
            if ch.get("brand_account_id"):
                sub_bits.append(f"ID: {ch['brand_account_id']}")
            sl = Gtk.Label(label=" • ".join(p for p in sub_bits if p) or "Google-account", xalign=0.0)
            sl.add_css_class("card-subtitle")
            meta.append(sl)
            card.append(meta)

            # Clicking anywhere on the card selects the radio button
            click = Gtk.GestureClick()
            click.connect("released", lambda _g, _n, _x, _y, c=chk: c.set_active(True))
            card.add_controller(click)
            card.set_cursor_from_name("pointer")

            list_box.append(card)

        box.append(list_box)

        opt_grp = Adw.PreferencesGroup()
        self._ch_default_sw = Adw.SwitchRow(
            title="Instellen als standaard opstartprofiel",
            subtitle="YTMGnome start voortaan automatisch met dit profiel",
            active=True,
        )
        opt_grp.add(self._ch_default_sw)

        self._ch_save_all_sw = Adw.SwitchRow(
            title="Ook overige kanalen opslaan",
            subtitle="Zo kun je later met één klik wisselen tussen je kanalen",
            active=len(self._pending_channels) > 1,
        )
        self._ch_save_all_sw.set_visible(len(self._pending_channels) > 1)
        opt_grp.add(self._ch_save_all_sw)
        box.append(opt_grp)

        confirm_btn = Gtk.Button()
        confirm_btn.set_child(
            _make_btn_content("object-select-symbolic", "Inloggen met dit profiel")
        )
        confirm_btn.add_css_class("pill")
        confirm_btn.add_css_class("play-pill-btn")
        confirm_btn.set_halign(Gtk.Align.CENTER)
        confirm_btn.connect("clicked", lambda *_: self._on_confirm_channel())
        box.append(confirm_btn)

        clamp.set_child(box)
        scroll.set_child(clamp)
        toolbar.set_content(scroll)
        page.set_child(toolbar)
        return page

    def _on_channel_radio_toggled(self, btn: Gtk.CheckButton, idx: int) -> None:
        if btn.get_active():
            self._selected_channel_idx = idx

    def _on_confirm_channel(self) -> None:
        if not self._pending_channels:
            return
        chosen = self._pending_channels[self._selected_channel_idx]
        make_def = self._ch_default_sw.get_active()
        save_all = self._ch_save_all_sw.get_visible() and self._ch_save_all_sw.get_active()

        base = Profile(
            id=f"tmp_{uuid.uuid4().hex[:6]}",
            name=chosen.get("name", "YouTube Music Profiel"),
            auth_user=self._pending_auth_user,
            auth_type="browser",
            headers=dict(self._pending_headers),
            discovered_channels=list(self._pending_channels),
        )
        base.headers.setdefault("User-Agent", DEFAULT_USER_AGENT)

        saved_chosen: Profile | None = None
        if save_all:
            for idx, ch in enumerate(self._pending_channels):
                is_chosen = idx == self._selected_channel_idx
                p = self._pm.create_profile_from_channel(
                    base, ch, make_default=(make_def and is_chosen)
                )
                if is_chosen:
                    saved_chosen = p
        else:
            saved_chosen = self._pm.create_profile_from_channel(base, chosen, make_default=make_def)

        if saved_chosen is not None:
            self._complete_login(saved_chosen)
