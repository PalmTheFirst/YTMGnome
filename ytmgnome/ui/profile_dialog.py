"""Profile & Google/YouTube Brand Account Manager Dialog (delegates login to the separate native LoginWindow)."""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from ytmgnome.services.image_cache import ImageCache
from ytmgnome.services.profiles import (
    DEFAULT_USER_AGENT,
    Profile,
    ProfileManager,
    discover_youtube_channels,
)
from ytmgnome.ui.widgets import make_async_picture, make_icon_tag


def _make_btn_label(icon_name: str, text: str) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, halign=Gtk.Align.CENTER)
    ico = Gtk.Image.new_from_icon_name(icon_name)
    ico.set_pixel_size(15)
    box.append(ico)
    box.append(Gtk.Label(label=text))
    return box


class ProfileManagerDialog(Adw.Dialog):
    """Manage saved YouTube Music Profiles & Brand Accounts + launch the separate native Login Screen."""

    def __init__(
        self,
        profile_manager: ProfileManager,
        image_cache: ImageCache,
        active_profile_id: str,
        on_switch_profile: Callable[[Profile], None],
        on_profiles_updated: Callable[[], None],
        on_open_login: Callable[[], None],
        on_notify: Callable[[str], None],
    ) -> None:
        super().__init__()
        self._pm = profile_manager
        self._image_cache = image_cache
        self._active_id = active_profile_id
        self._on_switch = on_switch_profile
        self._on_updated = on_profiles_updated
        self._on_open_login = on_open_login
        self._on_notify = on_notify

        self.set_title("Profielen & Brand Accounts")
        # Size to the content instead of a fixed 500 px height, which left a large empty
        # dark area under the profile list (Adw.Dialog still caps it to the window size).
        self.set_content_width(620)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        toolbar.add_top_bar(header)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_propagate_natural_height(True)

        clamp = Adw.Clamp(maximum_size=580)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        box.set_margin_top(18)
        box.set_margin_bottom(22)
        box.set_margin_start(18)
        box.set_margin_end(18)

        # Open Separate Login Screen Card
        add_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        add_card.add_css_class("surprise-banner")
        add_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        add_text.set_hexpand(True)
        ah = Gtk.Label(label="Nieuw YouTube-profiel koppelen", xalign=0.0)
        ah.add_css_class("title-4")
        ad = Gtk.Label(
            label="Open het aparte inlogscherm om in te loggen via je browser, Google Apparaatcode (OAuth) of cookies en kies direct je Brand Account.",
            xalign=0.0,
            wrap=True,
        )
        ad.add_css_class("card-subtitle")
        add_text.append(ah)
        add_text.append(ad)
        add_card.append(add_text)

        login_btn = Gtk.Button()
        login_btn.set_child(_make_btn_label("list-add-symbolic", "Inlogscherm openen"))
        login_btn.add_css_class("pill")
        login_btn.add_css_class("suggested-action")
        login_btn.set_valign(Gtk.Align.CENTER)
        login_btn.connect("clicked", self._on_open_login_clicked)
        add_card.append(login_btn)
        box.append(add_card)

        self._profiles_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.append(self._profiles_list_box)

        # Discovered Brand Accounts section (shown dynamically when scanning an account)
        self._channels_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.append(self._channels_box)

        clamp.set_child(box)
        scroll.set_child(clamp)
        toolbar.set_content(scroll)
        self.set_child(toolbar)

        self._refresh_profiles_list()

    def _on_open_login_clicked(self, *_args: Any) -> None:
        self.close()
        self._on_open_login()

    def _clear_box(self, box: Gtk.Box) -> None:
        child = box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            box.remove(child)
            child = nxt

    def _refresh_profiles_list(self) -> None:
        self._clear_box(self._profiles_list_box)
        default_id = self._pm.get_default_profile_id()

        h = Gtk.Label(label="OPGESLAGEN PROFIELEN", xalign=0.0)
        h.add_css_class("learn-heading")
        self._profiles_list_box.append(h)

        for prof in self._pm.list_profiles():
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            row.add_css_class("glass-card-subtle")

            avatar = make_async_picture(
                self._image_cache,
                prof.avatar_url,
                40,
                40,
                css_class="rounded-avatar",
                fallback_icon="system-users-symbolic" if prof.is_guest else "avatar-default-symbolic",
            )
            row.append(avatar)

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
            elif prof.auth_type == "oauth" and not prof.is_guest:
                name_row.append(make_icon_tag("dialog-password-symbolic", "OAuth"))
            info.append(name_row)

            sub_bits = [prof.handle]
            if prof.brand_account_id:
                sub_bits.append(f"PageId: {prof.brand_account_id}")
            sub_txt = " • ".join(p for p in sub_bits if p) or (
                "Openbare modus" if prof.is_guest else "Google-account"
            )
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

            if prof.is_authenticated and prof.auth_type == "browser":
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

            def _apply() -> bool:
                # Mutate & persist the shared profile on the GTK main thread only
                if channels:
                    prof.discovered_channels = channels
                    with contextlib.suppress(Exception):
                        self._pm.save_profile(prof, make_default=False)
                return self._render_discovered_channels(prof, channels)

            GLib.idle_add(_apply)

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

        h = Gtk.Label(
            label="GEVONDEN KANALEN / BRAND ACCOUNTS (KLIK OM ALS PROFIEL TOE TE VOEGEN)",
            xalign=0.0,
        )
        h.add_css_class("learn-heading")
        self._channels_box.append(h)

        for ch in channels:
            r = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            r.add_css_class("glass-card-subtle")
            r.append(
                make_async_picture(
                    self._image_cache,
                    ch.get("avatar_url", ""),
                    36,
                    36,
                    css_class="rounded-avatar",
                    fallback_icon="avatar-default-symbolic",
                )
            )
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
