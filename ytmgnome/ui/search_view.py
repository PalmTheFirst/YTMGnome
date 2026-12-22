"""Live Search view with category filters (Alles, Nummers, Video's, Albums, Artiesten, Afspeellijsten)."""

from __future__ import annotations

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
from ytmgnome.ui.widgets import MediaCard, TrackRow

SEARCH_FILTERS = [
    (None, "Alles"),
    ("songs", "Nummers"),
    ("videos", "Video's"),
    ("albums", "Albums"),
    ("artists", "Artiesten"),
    ("playlists", "Afspeellijsten"),
]


def repair_search_results(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Patch gaps in ytmusicapi's parsing of the (Dutch) unfiltered search page.

    * The top-result artist card only carries ``artists`` (no title/browseId), so it rendered
      as "Onbekend" and could not be opened; its "subscribers" is a word ("Maandelijks").
    * The songs inside that card come without any artist ("Onbekende artiest").
    """
    out = [dict(r) for r in results if isinstance(r, dict)]
    if not out:
        return out
    top = out[0]
    top_artist: dict[str, str] | None = None
    if top.get("resultType") == "artist":
        arts = top.get("artists") or []
        if arts and isinstance(arts[0], dict) and arts[0].get("name"):
            top_artist = {"name": str(arts[0]["name"]), "id": str(arts[0].get("id") or "")}
            top.setdefault("artist", top_artist["name"])
            top["title"] = top.get("title") or top_artist["name"]
            if not top.get("browseId") and top_artist["id"]:
                top["browseId"] = top_artist["id"]
    subs = top.get("subscribers")
    if subs and not any(ch.isdigit() for ch in str(subs)):
        top.pop("subscribers", None)
    if top_artist:
        for r in out[1:]:
            if r.get("artists"):
                break
            if r.get("videoId"):
                r["artists"] = [dict(top_artist)]
    return out


def merge_song_results(
    mixed: list[dict[str, Any]], songs: list[dict[str, Any]], limit: int = 16
) -> list[dict[str, Any]]:
    """Songs + videos for the "Alles" tab.

    The mixed page lacks album and duration for its song shelf, so prefer the dedicated
    songs search (fetched in parallel) and append the videos from the mixed page.
    """
    picked: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _add(r: dict[str, Any]) -> None:
        vid = str(r.get("videoId") or "")
        if vid and vid not in seen:
            seen.add(vid)
            picked.append(r)

    mixed_tracks = [
        r for r in mixed if r.get("videoId") and r.get("resultType") in ("song", "video", None)
    ]
    # A song/video top result stays first
    if mixed and mixed[0].get("videoId") and mixed[0].get("resultType") in ("song", "video"):
        _add(mixed[0])
    if songs:
        for r in songs[:10]:
            _add(r)
        for r in mixed_tracks:
            if r.get("resultType") == "video":
                _add(r)
    else:
        for r in mixed_tracks:
            _add(r)
    return picked[:limit]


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
                songs: list[dict[str, Any]] = []
                if flt is None:
                    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="search") as pool:
                        f_mixed = pool.submit(self._ytm.search, q, None, 25)
                        f_songs = pool.submit(self._ytm.search, q, "songs", 20)
                        results = f_mixed.result()
                        try:
                            songs = f_songs.result()
                        except Exception:
                            songs = []
                else:
                    results = self._ytm.search(q, filter_type=flt, limit=25)
                results = repair_search_results(results)

                def _apply() -> bool:
                    if gen != self._search_gen:
                        return False
                    self._render_results(results, songs)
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

    def _render_results(
        self, results: list[dict[str, Any]], songs: list[dict[str, Any]] | None = None
    ) -> None:
        self._clear_box(self._results_box)
        if not results and not songs:
            lbl = Gtk.Label(label=f"Geen resultaten gevonden voor \"{self._query}\".")
            lbl.add_css_class("card-subtitle")
            lbl.set_margin_top(40)
            self._results_box.append(lbl)
            return

        all_tracks = [
            r for r in results if r.get("videoId") and r.get("resultType") in ("song", "video", None)
        ]
        track_ids = {id(r) for r in all_tracks}
        other_cards = [r for r in results if id(r) not in track_ids]
        songs_and_videos = merge_song_results(results, songs or []) if songs else all_tracks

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
