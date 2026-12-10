"""Authenticated User Library view (Liked songs, Playlists, Albums, Subscriptions, History)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from ytmgnome.services.image_cache import ImageCache
from ytmgnome.services.player import PlayerEngine
from ytmgnome.services.ytmusic_service import YTMusicService, normalize_track
from ytmgnome.ui.widgets import MediaCard, TrackRow


class LibraryView(Gtk.Box):
    """User's YouTube Music library, automatically scoped to the active Profile / Brand Account."""

    def __init__(
        self,
        ytm: YTMusicService,
        player: PlayerEngine,
        image_cache: ImageCache,
        on_activate_item: Callable[[dict[str, Any]], None],
        on_open_profiles: Callable[[], None],
        on_notify: Callable[[str], None],
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._ytm = ytm
        self._player = player
        self._image_cache = image_cache
        self._on_activate_item = on_activate_item
        self._on_open_profiles = on_open_profiles
        self._on_notify = on_notify

        self._active_section = "liked"
        self._loaded_profile_id = ""
        self.add_css_class("unified-content-pane")

        self._stack = Gtk.Stack()
        self._stack.set_vexpand(True)
        self._stack.set_hexpand(True)
        self.append(self._stack)

        # Guest prompt page
        guest_page = Adw.StatusPage()
        guest_page.set_icon_name("avatar-default-symbolic")
        guest_page.set_title("Log in op jouw YouTube Music profiel")
        guest_page.set_description(
            "Koppel je Google-account of Brand Account om al je gelikete nummers, afspeellijsten, albums en luistergeschiedenis te laden — zonder telkens handmatig van profiel te wisselen."
        )
        login_btn = Gtk.Button(label="Profiel koppelen / kiezen")
        login_btn.add_css_class("pill")
        login_btn.add_css_class("suggested-action")
        login_btn.set_halign(Gtk.Align.CENTER)
        login_btn.connect("clicked", lambda *_: self._on_open_profiles())
        guest_page.set_child(login_btn)
        self._stack.add_named(guest_page, "guest")

        # Authenticated Library container
        auth_scroll = Gtk.ScrolledWindow()
        auth_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        auth_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        auth_box.add_css_class("unified-content-pane")
        auth_box.set_margin_top(20)
        auth_box.set_margin_bottom(32)
        auth_box.set_margin_start(24)
        auth_box.set_margin_end(24)

        # Category filter chips
        chip_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._chip_buttons: dict[str, Gtk.Button] = {}
        for key, label in [
            ("liked", "Leuk gevonden"),
            ("playlists", "Afspeellijsten"),
            ("albums", "Albums"),
            ("subscriptions", "Artiesten"),
            ("history", "Geschiedenis"),
        ]:
            b = Gtk.Button(label=label)
            b.add_css_class("mood-chip")
            b.connect("clicked", lambda _btn, k=key: self._select_section(k))
            chip_row.append(b)
            self._chip_buttons[key] = b
        auth_box.append(chip_row)

        self._content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        auth_box.append(self._content_box)
        auth_scroll.set_child(auth_box)
        self._stack.add_named(auth_scroll, "auth")

    def _queue_track(self, track: dict[str, Any]) -> None:
        self._player.add_to_queue(track)
        self._on_notify(f"\"{track['title']}\" toegevoegd aan wachtrij")

    def _clear_box(self, box: Gtk.Box) -> None:
        child = box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            box.remove(child)
            child = nxt

    def refresh(self, force: bool = False) -> None:
        if not self._ytm.is_authenticated:
            self._stack.set_visible_child_name("guest")
            self._loaded_profile_id = ""
            return
        self._stack.set_visible_child_name("auth")
        if force or self._loaded_profile_id != self._ytm.profile.id:
            self._loaded_profile_id = self._ytm.profile.id
            self._select_section(self._active_section)

    def _select_section(self, key: str) -> None:
        self._active_section = key
        for k, b in self._chip_buttons.items():
            if k == key:
                b.add_css_class("mood-chip-active")
            else:
                b.remove_css_class("mood-chip-active")

        self._clear_box(self._content_box)
        sp = Gtk.Spinner()
        sp.set_size_request(32, 32)
        sp.set_margin_top(48)
        sp.set_halign(Gtk.Align.CENTER)
        sp.start()
        self._content_box.append(sp)

        def _worker() -> None:
            try:
                if key == "liked":
                    data = self._ytm.get_liked_songs(limit=60)
                    tracks = [normalize_track(t) for t in (data.get("tracks") or []) if t.get("videoId")]
                    GLib.idle_add(self._render_tracks, "Leuk gevonden nummers", tracks)
                elif key == "history":
                    raw = self._ytm.get_history()
                    tracks = [normalize_track(t) for t in raw if t.get("videoId")]
                    GLib.idle_add(self._render_tracks, "Recent afgespeeld", tracks)
                elif key == "playlists":
                    pls = self._ytm.get_library_playlists(limit=50)
                    GLib.idle_add(self._render_grid, "Jouw afspeellijsten", pls)
                elif key == "albums":
                    albs = self._ytm.get_library_albums(limit=50)
                    GLib.idle_add(self._render_grid, "Opgeslagen albums", albs)
                elif key == "subscriptions":
                    subs = self._ytm.get_library_subscriptions(limit=50)
                    GLib.idle_add(self._render_grid, "Gevolgde artiesten", subs)
            except Exception as e:
                GLib.idle_add(self._render_error, str(e))

        threading.Thread(target=_worker, daemon=True).start()

    def _render_tracks(self, title: str, tracks: list[dict[str, Any]]) -> bool:
        self._clear_box(self._content_box)
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        lbl = Gtk.Label(label=f"{title} ({len(tracks)})", xalign=0.0)
        lbl.add_css_class("section-heading")
        lbl.set_hexpand(True)
        head.append(lbl)
        if tracks:
            play_btn = Gtk.Button()
            pb_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            pb_box.append(Gtk.Image.new_from_icon_name("media-playback-start-symbolic"))
            pb_box.append(Gtk.Label(label="Alles afspelen"))
            play_btn.set_child(pb_box)
            play_btn.add_css_class("mini-pill-toggle")
            play_btn.connect("clicked", lambda *_: self._player.play_queue(tracks, 0))
            head.append(play_btn)

            shuf_btn = Gtk.Button()
            sb_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            sb_box.append(Gtk.Image.new_from_icon_name("media-playlist-shuffle-symbolic"))
            sb_box.append(Gtk.Label(label="Shuffle"))
            shuf_btn.set_child(sb_box)
            shuf_btn.add_css_class("mini-pill-toggle")
            shuf_btn.connect("clicked", lambda *_: self._player.play_queue(tracks, 0, shuffle=True))
            head.append(shuf_btn)
        self._content_box.append(head)

        if not tracks:
            e = Gtk.Label(label="Nog geen nummers gevonden op dit profiel.")
            e.add_css_class("card-subtitle")
            self._content_box.append(e)
            return False

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        card.add_css_class("glass-card-subtle")
        for i, tr in enumerate(tracks, start=1):
            row = TrackRow(
                tr,
                self._image_cache,
                on_play=lambda _t, idx=i - 1, q=tracks: self._player.play_queue(q, idx),
                on_queue=self._queue_track,
                index_num=i,
            )
            card.append(row)
        self._content_box.append(card)
        return False

    def _render_grid(self, title: str, items: list[dict[str, Any]]) -> bool:
        self._clear_box(self._content_box)
        lbl = Gtk.Label(label=f"{title} ({len(items)})", xalign=0.0)
        lbl.add_css_class("section-heading")
        self._content_box.append(lbl)

        if not items:
            e = Gtk.Label(label="Geen items gevonden op dit profiel.")
            e.add_css_class("card-subtitle")
            self._content_box.append(e)
            return False

        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_column_spacing(14)
        flow.set_row_spacing(14)
        flow.set_max_children_per_line(6)
        flow.set_min_children_per_line(2)
        for item in items:
            flow.append(MediaCard(item, self._image_cache, on_activate=self._on_activate_item))
        self._content_box.append(flow)
        return False

    def _render_error(self, msg: str) -> bool:
        self._clear_box(self._content_box)
        lbl = Gtk.Label(
            label=f"Kon bibliotheek niet laden (mogelijk is je sessie verlopen — koppel je profiel opnieuw): {msg}",
            wrap=True,
        )
        lbl.add_css_class("card-subtitle")
        self._content_box.append(lbl)
        return False
