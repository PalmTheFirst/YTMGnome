"""Authentic YouTube Music Home view: Mood filter chips, 4-row Quick Picks ('Snelle keuzes'), and Discovery shelves."""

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
from ytmgnome.ui.widgets import MediaCard, QuickPickTile, make_shelf_scroll_controls


def _chart_items(val: Any) -> list[dict[str, Any]]:
    if isinstance(val, list):
        return [x for x in val if isinstance(x, dict)]
    if isinstance(val, dict):
        items = val.get("items") or []
        return [x for x in items if isinstance(x, dict)]
    return []


class HomeView(Gtk.ScrolledWindow):
    """YouTube Music Home page with Mood chips, Quick Picks 4-row grid, and Discovery shelves."""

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

        self._selected_chip_params: str | None = None
        self._chips_cache: list[dict[str, Any]] = []
        self._load_gen = 0

        self.add_css_class("unified-content-pane")
        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.set_vexpand(True)
        self.set_hexpand(True)

        self._root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        self._root.set_margin_top(16)
        self._root.set_margin_bottom(32)
        self._root.set_margin_start(24)
        self._root.set_margin_end(24)
        self.set_child(self._root)

        # Mood Filter Chips Bar + subtle scroll chevrons
        chips_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        chip_scroll = Gtk.ScrolledWindow()
        chip_scroll.set_policy(Gtk.PolicyType.EXTERNAL, Gtk.PolicyType.NEVER)
        chip_scroll.set_propagate_natural_height(True)
        chip_scroll.set_hexpand(True)
        self._chips_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._chips_box.set_margin_top(2)
        self._chips_box.set_margin_bottom(2)
        chip_scroll.set_child(self._chips_box)
        chips_bar.append(chip_scroll)
        chips_bar.append(make_shelf_scroll_controls(chip_scroll, step=260.0))
        self._root.append(chips_bar)

        # Content container (Quick Picks + Home Shelves)
        self._content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=28)
        self._root.append(self._content_box)

    def _clear_box(self, box: Gtk.Box) -> None:
        child = box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            box.remove(child)
            child = nxt

    def reload(self, chip_params: str | None = None, reset_chips: bool = False) -> None:
        """Load or filter the YouTube Music Home page."""
        if reset_chips:
            self._chips_cache = []
        self._selected_chip_params = chip_params
        self._load_gen += 1
        gen = self._load_gen

        self._clear_box(self._content_box)
        spinner_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=10,
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER,
        )
        spinner_box.set_margin_top(60)
        sp = Gtk.Spinner()
        sp.set_size_request(34, 34)
        sp.start()
        lbl = Gtk.Label(label="YouTube Music startpagina laden…")
        lbl.add_css_class("card-subtitle")
        spinner_box.append(sp)
        spinner_box.append(lbl)
        self._content_box.append(spinner_box)

        def _deliver(
            chips: list[dict[str, Any]],
            sections: list[dict[str, Any]],
            fallback_picks: list[dict[str, Any]],
        ) -> bool:
            if gen != self._load_gen:
                return False
            if chips:
                self._chips_cache = chips
            self._render_chips(self._chips_cache)
            self._render_sections(sections, fallback_picks)
            return False

        def _append(sections: list[dict[str, Any]]) -> bool:
            if gen == self._load_gen:
                self._append_sections(sections)
            return False

        def _fallback_picks() -> list[dict[str, Any]]:
            try:
                charts = self._ytm.get_charts(country=self._ytm.location)
                songs = (
                    _chart_items(charts.get("songs"))
                    or _chart_items(charts.get("videos"))
                    or _chart_items(charts.get("trending"))
                )
                return songs[:20]
            except Exception:
                return []

        def _worker() -> None:
            try:
                # Show the first page as soon as it arrives (~0.4 s) and stream the remaining
                # shelves in afterwards, instead of waiting ~1.1 s for three sequential requests.
                chips, sections, token = self._ytm.get_home_page(chip_params)
                has_song_shelf = any(self._is_song_shelf(s) for s in sections)
                delivered = any(s.get("contents") for s in sections) and (
                    has_song_shelf or bool(chip_params)
                )
                if delivered:
                    GLib.idle_add(_deliver, chips, sections, [])

                pending = [] if delivered else list(sections)
                pages_left = 2
                while token and pages_left > 0 and gen == self._load_gen:
                    try:
                        more, token = self._ytm.get_home_continuation(token)
                    except Exception:
                        break
                    pages_left -= 1
                    if not more:
                        continue
                    has_song_shelf = has_song_shelf or any(self._is_song_shelf(s) for s in more)
                    if delivered:
                        GLib.idle_add(_append, more)
                    else:
                        pending.extend(more)

                if not delivered:
                    fallback = [] if (has_song_shelf or chip_params) else _fallback_picks()
                    GLib.idle_add(_deliver, chips, pending, fallback)
            except Exception as e:
                err_msg = str(e)

                def _fail() -> bool:
                    if gen != self._load_gen:
                        return False
                    self._clear_box(self._content_box)
                    err = Gtk.Label(label=f"Kon startpagina niet laden: {err_msg}", wrap=True)
                    err.add_css_class("card-subtitle")
                    retry = Gtk.Button(label="Opnieuw proberen")
                    retry.add_css_class("pill")
                    retry.set_halign(Gtk.Align.CENTER)
                    retry.connect("clicked", lambda *_: self.reload(chip_params))
                    self._content_box.append(err)
                    self._content_box.append(retry)
                    return False

                GLib.idle_add(_fail)

        threading.Thread(target=_worker, daemon=True).start()

    def _render_chips(self, chips: list[dict[str, Any]]) -> None:
        self._clear_box(self._chips_box)

        all_btn = Gtk.Button(label="Alles")
        all_btn.add_css_class("mood-chip")
        if self._selected_chip_params is None:
            all_btn.add_css_class("mood-chip-active")
        all_btn.connect("clicked", lambda *_: self.reload(None))
        self._chips_box.append(all_btn)

        for chip in chips:
            title = chip.get("title", "")
            params = chip.get("params", "")
            if not title or not params:
                continue
            btn = Gtk.Button(label=title)
            btn.add_css_class("mood-chip")
            if params == self._selected_chip_params:
                btn.add_css_class("mood-chip-active")
            btn.connect(
                "clicked",
                lambda _b, p=params: self.reload(None if p == self._selected_chip_params else p),
            )
            self._chips_box.append(btn)

    def _is_song_shelf(self, section: dict[str, Any]) -> bool:
        title = (section.get("title") or "").lower()
        items = section.get("contents") or []
        if not items:
            return False
        if any(
            k in title
            for k in (
                "snelle keuzes",
                "quick picks",
                "mixen voor nummer",
                "opnieuw luisteren",
                "listen again",
                "trending",
            )
        ):
            vid_count = sum(1 for it in items if isinstance(it, dict) and it.get("videoId"))
            if vid_count >= max(3, len(items) // 2):
                return True
        song_items = [
            it for it in items if isinstance(it, dict) and it.get("videoId") and not it.get("playlistId")
        ]
        return len(song_items) >= 8

    def _is_video_shelf(self, section: dict[str, Any]) -> bool:
        title = (section.get("title") or "").lower()
        return any(k in title for k in ("video", "clip", "live"))

    def _render_sections(
        self,
        sections: list[dict[str, Any]],
        fallback_picks: list[dict[str, Any]],
    ) -> None:
        self._clear_box(self._content_box)

        quick_picks_section: dict[str, Any] | None = None
        other_sections: list[dict[str, Any]] = []

        for sec in sections:
            if not sec.get("contents"):
                continue
            if quick_picks_section is None and self._is_song_shelf(sec):
                quick_picks_section = sec
            else:
                other_sections.append(sec)

        rendered = 0
        if quick_picks_section is not None:
            shelf = self._build_quick_picks_shelf(
                quick_picks_section.get("title") or "Snelle keuzes",
                quick_picks_section.get("contents") or [],
                subtitle="START EEN RADIO OP BASIS VAN EEN NUMMER",
            )
            if shelf is not None:
                self._content_box.append(shelf)
                rendered += 1
        elif fallback_picks:
            shelf = self._build_quick_picks_shelf(
                "Snelle keuzes",
                fallback_picks,
                subtitle="POPULAIRE NUMMERS OM DIRECT TE STARTEN",
            )
            if shelf is not None:
                self._content_box.append(shelf)
                rendered += 1

        for sec in other_sections:
            title = sec.get("title") or "Aanbevolen"
            items = [i for i in (sec.get("contents") or []) if isinstance(i, dict)]
            if not items:
                continue
            if self._is_song_shelf(sec):
                shelf = self._build_quick_picks_shelf(title, items)
                if shelf is not None:
                    self._content_box.append(shelf)
                    rendered += 1
            else:
                wide = self._is_video_shelf(sec)
                self._content_box.append(self._build_card_shelf(title, items, wide=wide))
                rendered += 1

        if rendered == 0:
            empty_box = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=12,
                halign=Gtk.Align.CENTER,
            )
            empty_box.set_margin_top(60)
            lbl = Gtk.Label(label="Geen aanbevelingen gevonden voor deze weergave.")
            lbl.add_css_class("card-subtitle")
            retry = Gtk.Button(label="Opnieuw laden")
            retry.add_css_class("pill")
            retry.set_halign(Gtk.Align.CENTER)
            retry.connect("clicked", lambda *_: self.reload(None))
            empty_box.append(lbl)
            empty_box.append(retry)
            self._content_box.append(empty_box)

    def _append_sections(self, sections: list[dict[str, Any]]) -> None:
        """Append continuation shelves below the already rendered Home content."""
        for sec in sections:
            title = sec.get("title") or "Aanbevolen"
            items = [i for i in (sec.get("contents") or []) if isinstance(i, dict)]
            if not items:
                continue
            if self._is_song_shelf(sec):
                shelf = self._build_quick_picks_shelf(title, items)
                if shelf is not None:
                    self._content_box.append(shelf)
            else:
                self._content_box.append(
                    self._build_card_shelf(title, items, wide=self._is_video_shelf(sec))
                )

    def _build_quick_picks_shelf(
        self,
        title: str,
        items: list[dict[str, Any]],
        subtitle: str = "",
    ) -> Gtk.Widget | None:
        """Build the signature YouTube Music 4-row horizontal Quick Picks grid with scroll arrows."""
        playable = [normalize_track(i) for i in items if isinstance(i, dict) and i.get("videoId")]
        if not playable:
            return None

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)

        hscroll = Gtk.ScrolledWindow()
        hscroll.set_policy(Gtk.PolicyType.EXTERNAL, Gtk.PolicyType.NEVER)
        hscroll.set_propagate_natural_height(True)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        h_left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        h_left.set_hexpand(True)
        if subtitle:
            sub_lbl = Gtk.Label(label=subtitle, xalign=0.0)
            sub_lbl.add_css_class("section-sub")
            h_left.append(sub_lbl)
        t_lbl = Gtk.Label(label=title, xalign=0.0)
        t_lbl.add_css_class("section-heading")
        h_left.append(t_lbl)
        header.append(h_left)

        play_all = Gtk.Button(label="Alles afspelen")
        play_all.add_css_class("mini-pill-toggle")
        play_all.set_valign(Gtk.Align.CENTER)
        play_all.connect("clicked", lambda *_: self._player.play_queue(playable, 0))
        header.append(play_all)

        header.append(make_shelf_scroll_controls(hscroll, step=320.0))
        box.append(header)

        cols_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        cols_box.set_margin_bottom(4)

        rows_per_col = 4
        for start in range(0, len(playable), rows_per_col):
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            for track in playable[start : start + rows_per_col]:
                tile = QuickPickTile(
                    track,
                    self._image_cache,
                    on_play=lambda t: self._player.play_track(t, start_radio=True),
                    on_queue=self._queue_track,
                )
                col.append(tile)
            cols_box.append(col)

        hscroll.set_child(cols_box)
        box.append(hscroll)
        return box

    def _build_card_shelf(
        self, title: str, items: list[dict[str, Any]], wide: bool = False
    ) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)

        hscroll = Gtk.ScrolledWindow()
        hscroll.set_policy(Gtk.PolicyType.EXTERNAL, Gtk.PolicyType.NEVER)
        hscroll.set_propagate_natural_height(True)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        t_lbl = Gtk.Label(label=title, xalign=0.0)
        t_lbl.add_css_class("section-heading")
        t_lbl.set_hexpand(True)
        header.append(t_lbl)
        header.append(make_shelf_scroll_controls(hscroll, step=380.0))
        box.append(header)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        row.set_margin_bottom(6)

        for item in items[:16]:
            card = MediaCard(
                item,
                self._image_cache,
                on_activate=self._on_activate_item,
                wide=wide,
            )
            row.append(card)

        hscroll.set_child(row)
        box.append(hscroll)
        return box

    def _queue_track(self, track: dict[str, Any]) -> None:
        self._player.add_to_queue(track)
        self._on_notify(f"\"{track['title']}\" toegevoegd aan wachtrij")
