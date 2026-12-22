"""Music Discovery ('Ontdekken') view: Surprise Mix, New Releases, Charts, and Moods & Genres."""

from __future__ import annotations

import random
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import GLib, Gtk

from ytmgnome.services.image_cache import ImageCache
from ytmgnome.services.player import PlayerEngine
from ytmgnome.services.ytmusic_service import YTMusicService, normalize_track
from ytmgnome.ui.widgets import (
    MediaCard,
    TrackRow,
    make_mood_gradient_tile,
    make_shelf_scroll_controls,
)

COUNTRIES = [
    ("NL", "Nederland"),
    ("BE", "België"),
    ("ZZ", "Wereldwijd"),
    ("US", "Verenigde Staten"),
    ("GB", "Verenigd Koninkrijk"),
    ("DE", "Duitsland"),
    ("FR", "Frankrijk"),
    ("JP", "Japan"),
]


def _chart_items(val: Any) -> list[dict[str, Any]]:
    if isinstance(val, list):
        return [x for x in val if isinstance(x, dict)]
    if isinstance(val, dict):
        items = val.get("items") or []
        return [x for x in items if isinstance(x, dict)]
    return []


class ExploreView(Gtk.ScrolledWindow):
    """Discovery hub to explore new music: Surprise Radio, New Releases, Charts, Moods & Genres."""

    def __init__(
        self,
        ytm: YTMusicService,
        player: PlayerEngine,
        image_cache: ImageCache,
        on_activate_item: Callable[[dict[str, Any]], None],
        on_open_mood: Callable[[str, str], None],
        on_notify: Callable[[str], None],
    ) -> None:
        super().__init__()
        self._ytm = ytm
        self._player = player
        self._image_cache = image_cache
        self._on_activate_item = on_activate_item
        self._on_open_mood = on_open_mood
        self._on_notify = on_notify

        codes = {c for c, _ in COUNTRIES}
        self._country = ytm.location if ytm.location in codes else "NL"
        self._loaded = False
        self._load_gen = 0
        self._moods_cache: dict[str, list[dict[str, str]]] = {}

        self.add_css_class("unified-content-pane")
        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.set_vexpand(True)
        self.set_hexpand(True)

        self._root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        self._root.set_margin_top(18)
        self._root.set_margin_bottom(32)
        self._root.set_margin_start(24)
        self._root.set_margin_end(24)
        self.set_child(self._root)

    def _queue_track(self, track: dict[str, Any]) -> None:
        self._player.add_to_queue(track)
        self._on_notify(f"\"{track['title']}\" toegevoegd aan wachtrij")

    def _clear_box(self, box: Gtk.Box) -> None:
        child = box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            box.remove(child)
            child = nxt

    def reset_for_profile(self) -> None:
        if self._loaded:
            self.reload()

    def ensure_loaded(self) -> None:
        if not self._loaded:
            self.reload()

    def reload(self) -> None:
        self._loaded = True
        self._load_gen += 1
        gen = self._load_gen
        self._clear_box(self._root)

        sp = Gtk.Spinner()
        sp.set_size_request(34, 34)
        sp.set_margin_top(60)
        sp.set_halign(Gtk.Align.CENTER)
        sp.start()
        self._root.append(sp)

        country = self._country

        def _worker() -> None:
            try:
                # Three independent requests: run them in parallel instead of back-to-back
                with ThreadPoolExecutor(max_workers=3, thread_name_prefix="explore") as pool:
                    f_explore = pool.submit(self._ytm.get_explore)
                    f_moods = pool.submit(self._ytm.get_mood_categories)
                    f_charts = pool.submit(self._ytm.get_charts, country)
                    explore = f_explore.result()
                    moods = f_moods.result()
                    charts = f_charts.result()

                def _apply() -> bool:
                    if gen != self._load_gen:
                        return False
                    self._moods_cache = moods
                    self._render(explore, moods, charts)
                    return False

                GLib.idle_add(_apply)
            except Exception as exc:
                err_msg = str(exc)

                def _fail() -> bool:
                    if gen != self._load_gen:
                        return False
                    self._render_error(err_msg)
                    return False

                GLib.idle_add(_fail)

        threading.Thread(target=_worker, daemon=True).start()

    def _render_error(self, msg: str) -> None:
        self._clear_box(self._root)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
        box.set_margin_top(60)
        lbl = Gtk.Label(label=f"Kon Ontdekken niet laden: {msg}", wrap=True)
        lbl.add_css_class("card-subtitle")
        retry = Gtk.Button(label="Opnieuw proberen")
        retry.add_css_class("pill")
        retry.set_halign(Gtk.Align.CENTER)
        retry.connect("clicked", lambda *_: self.reload())
        box.append(lbl)
        box.append(retry)
        self._root.append(box)

    def _render(
        self,
        explore: dict[str, Any],
        moods: dict[str, list[dict[str, str]]],
        charts: dict[str, Any],
    ) -> None:
        self._clear_box(self._root)

        # 1. "Verras mij" Discovery Banner
        banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        banner.add_css_class("surprise-banner")
        b_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        b_text.set_hexpand(True)
        bh = Gtk.Label(label="Ontdek iets compleet nieuws", xalign=0.0)
        bh.add_css_class("title-2")
        bs = Gtk.Label(
            label="Start een verrassingsmix uit willekeurige moods & genres om nieuwe artiesten te ontdekken.",
            xalign=0.0,
            wrap=True,
        )
        bs.add_css_class("card-subtitle")
        b_text.append(bh)
        b_text.append(bs)
        banner.append(b_text)

        surprise_btn = Gtk.Button()
        sb_inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        sb_inner.append(Gtk.Image.new_from_icon_name("media-playlist-shuffle-symbolic"))
        sb_inner.append(Gtk.Label(label="Verras mij"))
        surprise_btn.set_child(sb_inner)
        surprise_btn.add_css_class("pill")
        surprise_btn.add_css_class("play-pill-btn")
        surprise_btn.set_valign(Gtk.Align.CENTER)
        surprise_btn.connect("clicked", lambda *_: self._start_surprise_mix())
        banner.append(surprise_btn)
        self._root.append(banner)

        # 2. Moods & Genres aligned 4-column gradient grids
        for cat_idx, (cat_name, items) in enumerate(moods.items()):
            if not items:
                continue
            sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            h = Gtk.Label(label=cat_name, xalign=0.0)
            h.add_css_class("section-heading")
            sec.append(h)

            flow = Gtk.FlowBox()
            flow.set_selection_mode(Gtk.SelectionMode.NONE)
            flow.set_column_spacing(10)
            flow.set_row_spacing(10)
            flow.set_max_children_per_line(4)
            flow.set_min_children_per_line(3)
            flow.set_homogeneous(True)

            limit = 8 if cat_idx == 0 else 16
            for i, entry in enumerate(items[:limit]):
                t = entry.get("title", "")
                p = entry.get("params", "")
                if t and p:
                    tile = make_mood_gradient_tile(
                        t,
                        i + cat_idx * 3,
                        on_click=lambda title=t, params=p: self._on_open_mood(title, params),
                    )
                    flow.append(tile)
            sec.append(flow)
            self._root.append(sec)

        # 3. New Releases from Explore
        new_releases = explore.get("new_releases") or []
        if new_releases:
            self._root.append(self._build_horizontal_cards("Nieuwe albums & singles", new_releases))

        # 4. Hitlijsten (Charts) with Country Selector
        chart_sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        c_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        c_title = Gtk.Label(label="Hitlijsten", xalign=0.0)
        c_title.add_css_class("section-heading")
        c_title.set_hexpand(True)
        c_head.append(c_title)

        country_names = Gtk.StringList.new([name for _, name in COUNTRIES])
        dd = Gtk.DropDown(model=country_names)
        cur_idx = next((i for i, (code, _) in enumerate(COUNTRIES) if code == self._country), 0)
        dd.set_selected(cur_idx)
        dd.connect("notify::selected", self._on_country_changed)
        c_head.append(dd)
        chart_sec.append(c_head)

        chart_songs = (
            _chart_items(charts.get("songs"))
            or _chart_items(charts.get("videos"))
            or _chart_items(charts.get("trending"))
        )
        if chart_songs:
            norm_songs = [normalize_track(s) for s in chart_songs[:12] if s.get("videoId")]
            if norm_songs:
                list_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
                list_card.add_css_class("glass-card-subtle")
                for idx, tr in enumerate(norm_songs, start=1):
                    row = TrackRow(
                        tr,
                        self._image_cache,
                        on_play=lambda _t, tracks=norm_songs, i=idx - 1: self._player.play_queue(tracks, i),
                        on_queue=self._queue_track,
                        index_num=idx,
                    )
                    list_card.append(row)
                chart_sec.append(list_card)

        chart_artists = _chart_items(charts.get("artists"))
        if chart_artists:
            chart_sec.append(self._build_horizontal_cards("Topartiesten", chart_artists))

        self._root.append(chart_sec)

    def _build_horizontal_cards(self, title: str, items: list[dict[str, Any]]) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.EXTERNAL, Gtk.PolicyType.NEVER)
        sc.set_propagate_natural_height(True)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        h = Gtk.Label(label=title, xalign=0.0)
        h.add_css_class("section-heading")
        h.set_hexpand(True)
        header.append(h)
        header.append(make_shelf_scroll_controls(sc, step=380.0))
        box.append(header)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        row.set_margin_bottom(6)
        for item in items[:16]:
            row.append(MediaCard(item, self._image_cache, on_activate=self._on_activate_item))
        sc.set_child(row)
        box.append(sc)
        return box

    def _on_country_changed(self, dd: Gtk.DropDown, *_args: Any) -> None:
        idx = dd.get_selected()
        if 0 <= idx < len(COUNTRIES):
            new_code = COUNTRIES[idx][0]
            if new_code != self._country:
                self._country = new_code
                self.reload()

    def _start_surprise_mix(self) -> None:
        all_moods = [m for lst in self._moods_cache.values() for m in lst if m.get("params")]
        if not all_moods:
            self._on_notify("Even geduld, moods worden nog geladen…")
            return
        picked = random.choice(all_moods)
        self._on_notify(f"Verrassingsmix starten: {picked['title']}…")

        def _worker() -> None:
            try:
                playlists = self._ytm.get_mood_playlists(picked["params"])
                if playlists:
                    pl = random.choice(playlists[:8])
                    pl_id = pl.get("playlistId")
                    if pl_id:
                        GLib.idle_add(self._player.start_playlist_id, pl_id, True)
                        return
                GLib.idle_add(self._on_notify, "Kon geen afspeellijst vinden voor deze mood.")
            except Exception as e:
                GLib.idle_add(self._on_notify, f"Verrassingsmix mislukt: {e}")

        threading.Thread(target=_worker, daemon=True).start()
