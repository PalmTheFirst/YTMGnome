"""Live Search view with category filters (Alles, Nummers, Video's, Albums, Artiesten, Afspeellijsten)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import GLib, Gtk

from ytmgnome.services.image_cache import ImageCache
from ytmgnome.services.player import PlayerEngine
from ytmgnome.services.ytmusic_service import YTMusicService, normalize_track
from ytmgnome.ui.widgets import MediaCard, TrackRow

SEARCH_FILTERS = [
    (None, "Alles"),
    ("songs", "Nummers"),
    ("videos", "Video's"),
    ("albums", "Albums"),
    ("artists", "Artiesten"),
    ("playlists", "Afspeellijsten"),
]


class SearchView(Gtk.ScrolledWindow):
    """YouTube Music Search results view."""

    def __init__(
        self,
        ytm: YTMusicService,
        player: PlayerEngine,
        image_cache: ImageCache,
        on_activate_item: Callable[[dict[str, Any]], None],
        on_notify: Callable[[str], None],
    ) -> None:
        super().__init__()
        self._ytm = ytm
        self._player = player
        self._image_cache = image_cache
        self._on_activate_item = on_activate_item
        self._on_notify = on_notify

        self._query = ""
        self._filter: str | None = None
        self._search_gen = 0

        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.set_vexpand(True)
        self.set_hexpand(True)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        root.add_css_class("unified-content-pane")
        root.set_margin_top(18)
        root.set_margin_bottom(32)
        root.set_margin_start(24)
        root.set_margin_end(24)
        self.set_child(root)

        # Horizontally scrollable filter chips
        chip_scroll = Gtk.ScrolledWindow()
        chip_scroll.set_policy(Gtk.PolicyType.EXTERNAL, Gtk.PolicyType.NEVER)
        chip_scroll.set_propagate_natural_height(True)
        chip_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._filter_btns: dict[str | None, Gtk.Button] = {}
        for fval, label in SEARCH_FILTERS:
            btn = Gtk.Button(label=label)
            btn.add_css_class("mood-chip")
            if fval is None:
                btn.add_css_class("mood-chip-active")
            btn.connect("clicked", lambda _b, fv=fval: self._set_filter(fv))
            chip_row.append(btn)
            self._filter_btns[fval] = btn
        chip_scroll.set_child(chip_row)
        root.append(chip_scroll)

        self._results_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        root.append(self._results_box)
        self._show_placeholder()

    @property
    def current_query(self) -> str:
        return self._query

    def _queue_track(self, track: dict[str, Any]) -> None:
        self._player.add_to_queue(track)
        self._on_notify(f"\"{track['title']}\" toegevoegd aan wachtrij")

    def _clear_box(self, box: Gtk.Box) -> None:
        child = box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            box.remove(child)
            child = nxt

    def _show_placeholder(self) -> None:
        self._clear_box(self._results_box)
        lbl = Gtk.Label(
            label="Zoek op artiest, nummer, album, videoclip of sfeer (Ctrl+F)",
            xalign=0.5,
        )
        lbl.add_css_class("card-subtitle")
        lbl.set_margin_top(48)
        self._results_box.append(lbl)

    def _set_filter(self, fval: str | None) -> None:
        self._filter = fval
        for k, b in self._filter_btns.items():
            if k == fval:
                b.add_css_class("mood-chip-active")
            else:
                b.remove_css_class("mood-chip-active")
        if self._query:
            self.run_search(self._query)

    def run_search(self, query: str) -> None:
        q = query.strip()
        self._query = q
        if not q:
            self._show_placeholder()
            return

        self._search_gen += 1
        gen = self._search_gen

        self._clear_box(self._results_box)
        sp = Gtk.Spinner()
        sp.set_size_request(32, 32)
        sp.set_margin_top(48)
        sp.set_halign(Gtk.Align.CENTER)
        sp.start()
        self._results_box.append(sp)

        flt = self._filter

        def _worker() -> None:
            try:
                results = self._ytm.search(q, filter_type=flt, limit=25)

                def _apply() -> bool:
                    if gen != self._search_gen:
                        return False
                    self._render_results(results)
                    return False

                GLib.idle_add(_apply)
            except Exception as exc:
                err_msg = str(exc)

                def _fail() -> bool:
                    if gen != self._search_gen:
                        return False
                    self._render_error(err_msg)
                    return False

                GLib.idle_add(_fail)

        threading.Thread(target=_worker, daemon=True).start()

    def _render_error(self, msg: str) -> None:
        self._clear_box(self._results_box)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
        box.set_margin_top(48)
        lbl = Gtk.Label(label=f"Zoeken mislukt: {msg}", wrap=True)
        lbl.add_css_class("card-subtitle")
        retry = Gtk.Button(label="Opnieuw proberen")
        retry.add_css_class("pill")
        retry.set_halign(Gtk.Align.CENTER)
        retry.connect("clicked", lambda *_: self.run_search(self._query))
        box.append(lbl)
        box.append(retry)
        self._results_box.append(box)

    def _render_results(self, results: list[dict[str, Any]]) -> None:
        self._clear_box(self._results_box)
        if not results:
            lbl = Gtk.Label(label=f"Geen resultaten gevonden voor \"{self._query}\".")
            lbl.add_css_class("card-subtitle")
            lbl.set_margin_top(40)
            self._results_box.append(lbl)
            return

        songs_and_videos = [
            r for r in results if r.get("videoId") and r.get("resultType") in ("song", "video", None)
        ]
        song_ids = {id(r) for r in songs_and_videos}
        other_cards = [r for r in results if id(r) not in song_ids]

        if songs_and_videos:
            sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            h = Gtk.Label(label="Nummers & Video's", xalign=0.0)
            h.add_css_class("section-heading")
            sec.append(h)

            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            card.add_css_class("glass-card-subtle")
            for item in songs_and_videos[:16]:
                tr = normalize_track(item)
                is_vid = item.get("resultType") == "video"
                row = TrackRow(
                    tr,
                    self._image_cache,
                    on_play=lambda t, v=is_vid: self._play_result(t, v),
                    on_queue=self._queue_track,
                )
                card.append(row)
            sec.append(card)
            self._results_box.append(sec)

        if other_cards:
            sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            h = Gtk.Label(label="Artiesten, Albums & Afspeellijsten", xalign=0.0)
            h.add_css_class("section-heading")
            sec.append(h)

            flow = Gtk.FlowBox()
            flow.set_selection_mode(Gtk.SelectionMode.NONE)
            flow.set_column_spacing(14)
            flow.set_row_spacing(14)
            flow.set_max_children_per_line(6)
            flow.set_min_children_per_line(2)
            for item in other_cards[:18]:
                flow.append(MediaCard(item, self._image_cache, on_activate=self._on_activate_item))
            sec.append(flow)
            self._results_box.append(sec)

    def _play_result(self, track: dict[str, Any], is_video: bool) -> None:
        self._player.play_track(
            track,
            start_radio=True,
            force_video_mode=True if is_video else None,
        )
