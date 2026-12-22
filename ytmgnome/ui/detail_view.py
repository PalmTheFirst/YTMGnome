"""Pushable GNOME detail pages for Artists, Albums, Playlists, and Mood/Genre categories."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk, Pango

from ytmgnome.services.image_cache import ImageCache
from ytmgnome.services.player import PlayerEngine
from ytmgnome.services.ytmusic_service import (
    YTMusicService,
    best_thumbnail,
    normalize_track,
)
from ytmgnome.ui.widgets import (
    MediaCard,
    TrackRow,
    make_async_picture,
    make_shelf_scroll_controls,
)


class _BackdropPicture(Gtk.Picture):
    """Picture that fills whatever space it gets but never requests any.

    A plain Gtk.Picture reports the (square) blurred texture's aspect-ratio height as its
    natural size, which made hero cards ~100 px taller than their content once it loaded.
    """

    def do_measure(self, orientation: Gtk.Orientation, for_size: int) -> tuple[int, int, int, int]:
        return 0, 0, -1, -1


def _make_btn_content(icon_name: str, label: str) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, halign=Gtk.Align.CENTER)
    ico = Gtk.Image.new_from_icon_name(icon_name)
    ico.set_pixel_size(15)
    box.append(ico)
    box.append(Gtk.Label(label=label))
    return box


class DetailPage(Adw.NavigationPage):
    """Blurred-hero GNOME detail page pushed onto the unified Adw.NavigationView (no duplicate headerbar)."""

    def __init__(
        self,
        title: str,
        ytm: YTMusicService,
        player: PlayerEngine,
        image_cache: ImageCache,
        on_activate_item: Callable[[dict[str, Any]], None],
        on_notify: Callable[[str], None],
        blur_enabled: bool = True,
    ) -> None:
        super().__init__(title=title)
        self._ytm = ytm
        self._player = player
        self._image_cache = image_cache
        self._on_activate_item = on_activate_item
        self._on_notify = on_notify
        self._blur_enabled = blur_enabled
        self._closed = False

        self.add_css_class("unified-content-pane")
        self.connect("destroy", lambda *_: setattr(self, "_closed", True))

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_hexpand(True)
        scroll.set_vexpand(True)

        self._root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=22)
        self._root.add_css_class("unified-content-pane")
        self._root.set_margin_top(20)
        self._root.set_margin_bottom(32)
        self._root.set_margin_start(24)
        self._root.set_margin_end(24)
        scroll.set_child(self._root)
        self.set_child(scroll)

        self._show_loading()

    def _queue_track(self, track: dict[str, Any]) -> None:
        self._player.add_to_queue(track)
        self._on_notify(f"\"{track['title']}\" toegevoegd aan wachtrij")

    def _clear(self) -> None:
        child = self._root.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self._root.remove(child)
            child = nxt

    def _show_loading(self) -> None:
        self._clear()
        sp = Gtk.Spinner()
        sp.set_size_request(36, 36)
        sp.set_margin_top(70)
        sp.set_halign(Gtk.Align.CENTER)
        sp.start()
        self._root.append(sp)

    def _build_hero(
        self,
        title: str,
        subtitle: str,
        description: str,
        cover_url: str,
        is_artist: bool = False,
        on_play_all: Callable[[], None] | None = None,
        on_shuffle: Callable[[], None] | None = None,
    ) -> Gtk.Widget:
        overlay = Gtk.Overlay()
        overlay.add_css_class("hero-card")
        overlay.set_overflow(Gtk.Overflow.HIDDEN)

        bg_pic = _BackdropPicture()
        bg_pic.set_content_fit(Gtk.ContentFit.COVER)
        bg_pic.set_can_shrink(True)
        overlay.set_child(bg_pic)

        if cover_url and self._blur_enabled:
            # Strong reference on purpose (see make_async_picture): a weakref to the wrapper dies
            # immediately, so the blurred backdrop never appeared.
            def _on_backdrop(tex: Any) -> None:
                if tex is not None:
                    bg_pic.set_paintable(tex)

            self._image_cache.load_blurred_backdrop_async(
                cover_url, _on_backdrop, radius=26, brightness=0.50
            )

        veil = Gtk.Box()
        veil.add_css_class("hero-banner-gradient")
        veil.set_hexpand(True)
        veil.set_vexpand(True)
        overlay.add_overlay(veil)
        overlay.set_measure_overlay(veil, False)

        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=20)
        content.set_margin_top(22)
        content.set_margin_bottom(22)
        content.set_margin_start(22)
        content.set_margin_end(22)

        art = make_async_picture(
            self._image_cache,
            cover_url,
            152,
            152,
            css_class="rounded-avatar" if is_artist else "rounded-art",
            fallback_icon="avatar-default-symbolic" if is_artist else "audio-x-generic-symbolic",
        )
        content.append(art)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, valign=Gtk.Align.CENTER)
        right.set_hexpand(True)

        if subtitle:
            sub = Gtk.Label(label=subtitle, xalign=0.0)
            sub.add_css_class("section-sub")
            right.append(sub)

        tl = Gtk.Label(label=title, xalign=0.0, wrap=True)
        tl.add_css_class("title-1")
        right.append(tl)

        if description:
            # One paragraph: Pango applies set_lines() per paragraph, so multi-paragraph
            # (Wikipedia) descriptions grew far taller than 3 lines and pushed the
            # Afspelen/Shuffle buttons out of the clipped hero card.
            flat = " ".join(description.split())
            dl = Gtk.Label(label=flat, xalign=0.0, wrap=True)
            dl.add_css_class("learn-body")
            dl.set_lines(3)
            dl.set_ellipsize(Pango.EllipsizeMode.END)
            dl.set_tooltip_text(description[:1200])
            right.append(dl)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        btn_row.set_margin_top(6)
        if on_play_all:
            pb = Gtk.Button()
            pb.set_child(_make_btn_content("media-playback-start-symbolic", "Afspelen"))
            pb.add_css_class("pill")
            pb.add_css_class("play-pill-btn")
            pb.connect("clicked", lambda *_: on_play_all())
            btn_row.append(pb)
        if on_shuffle:
            sb = Gtk.Button()
            sb.set_child(_make_btn_content("media-playlist-shuffle-symbolic", "Shuffle"))
            sb.add_css_class("pill")
            sb.add_css_class("mini-pill-toggle")
            sb.connect("clicked", lambda *_: on_shuffle())
            btn_row.append(sb)
        if on_play_all or on_shuffle:
            right.append(btn_row)

        content.append(right)
        overlay.add_overlay(content)
        overlay.set_measure_overlay(content, True)
        return overlay

    def _build_shelf(self, title: str, items: list[dict[str, Any]], wide: bool = False) -> Gtk.Widget:
        sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)

        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.EXTERNAL, Gtk.PolicyType.NEVER)
        sc.set_propagate_natural_height(True)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        h = Gtk.Label(label=title, xalign=0.0)
        h.add_css_class("section-heading")
        h.set_hexpand(True)
        header.append(h)
        header.append(make_shelf_scroll_controls(sc))
        sec.append(header)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        row.set_margin_bottom(6)
        for it in items[:16]:
            row.append(MediaCard(it, self._image_cache, on_activate=self._on_activate_item, wide=wide))
        sc.set_child(row)
        sec.append(sc)
        return sec

    # --- Loaders ---

    def load_artist(self, channel_id: str) -> None:
        def _worker() -> None:
            try:
                art = self._ytm.get_artist(channel_id)
                GLib.idle_add(self._render_artist, art)
            except Exception as e:
                GLib.idle_add(self._render_error, f"Kon artiest niet laden: {e}")

        threading.Thread(target=_worker, daemon=True).start()

    def _render_artist(self, art: dict[str, Any]) -> bool:
        if self._closed:
            return False
        self._clear()
        name = art.get("name") or self.get_title()
        self.set_title(name)
        subs = f"ARTIEST • {art['subscribers']} ABONNEES" if art.get("subscribers") else "ARTIEST"
        cover = best_thumbnail(art.get("thumbnails"), 500)
        desc = (art.get("description") or "").strip()

        raw_songs = (art.get("songs") or {}).get("results") or []
        songs = [normalize_track(s) for s in raw_songs if s.get("videoId")]
        for s in songs:
            if not s["thumbnail"]:
                s["thumbnail"] = cover
                s["thumbnail_hd"] = cover

        self._root.append(
            self._build_hero(
                name,
                subs,
                desc,
                cover,
                is_artist=True,
                on_play_all=(lambda: self._player.play_queue(songs, 0)) if songs else None,
                on_shuffle=(lambda: self._player.play_queue(songs, 0, shuffle=True)) if songs else None,
            )
        )

        if songs:
            h = Gtk.Label(label="Populaire nummers", xalign=0.0)
            h.add_css_class("section-heading")
            self._root.append(h)
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            card.add_css_class("glass-card-subtle")
            for idx, tr in enumerate(songs[:10], start=1):
                card.append(
                    TrackRow(
                        tr,
                        self._image_cache,
                        on_play=lambda _t, i=idx - 1, q=songs: self._player.play_queue(q, i),
                        on_queue=self._queue_track,
                        index_num=idx,
                    )
                )
            self._root.append(card)

        for key, label, is_wide in [
            ("albums", "Albums", False),
            ("singles", "Singles & EP's", False),
            ("videos", "Videoclips", True),
            ("related", "Fans vinden dit ook leuk", False),
        ]:
            results = (art.get(key) or {}).get("results") or []
            if results:
                self._root.append(self._build_shelf(label, results, wide=is_wide))
        return False

    def load_album(self, browse_id: str) -> None:
        def _worker() -> None:
            try:
                alb = self._ytm.get_album(browse_id)
                GLib.idle_add(self._render_album, alb, browse_id)
            except Exception as e:
                GLib.idle_add(self._render_error, f"Kon album niet laden: {e}")

        threading.Thread(target=_worker, daemon=True).start()

    def _render_album(self, alb: dict[str, Any], browse_id: str) -> bool:
        if self._closed:
            return False
        self._clear()
        title = alb.get("title") or self.get_title()
        self.set_title(title)
        artists = ", ".join(a.get("name", "") for a in (alb.get("artists") or []) if a.get("name"))
        sub_parts = [alb.get("type") or "ALBUM", artists, str(alb.get("year") or ""), alb.get("duration") or ""]
        subtitle = " • ".join(p for p in sub_parts if p)
        cover = best_thumbnail(alb.get("thumbnails"), 500)
        desc = (alb.get("description") or "").strip()

        tracks: list[dict[str, Any]] = []
        for t in alb.get("tracks") or []:
            nt = normalize_track(t)
            if not nt["thumbnail"]:
                nt["thumbnail"] = cover
            if not nt["thumbnail_hd"]:
                nt["thumbnail_hd"] = cover
            if not nt["album_name"]:
                nt["album_name"] = title
            if not nt["album_id"]:
                nt["album_id"] = browse_id
            if nt["videoId"]:
                tracks.append(nt)

        self._root.append(
            self._build_hero(
                title,
                subtitle,
                desc,
                cover,
                on_play_all=(lambda: self._player.play_queue(tracks, 0)) if tracks else None,
                on_shuffle=(lambda: self._player.play_queue(tracks, 0, shuffle=True)) if tracks else None,
            )
        )

        if tracks:
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            card.add_css_class("glass-card-subtle")
            for idx, tr in enumerate(tracks, start=1):
                card.append(
                    TrackRow(
                        tr,
                        self._image_cache,
                        on_play=lambda _t, i=idx - 1, q=tracks: self._player.play_queue(q, i),
                        on_queue=self._queue_track,
                        index_num=idx,
                        show_art=False,
                    )
                )
            self._root.append(card)
        else:
            empty = Gtk.Label(label="Geen afspeelbare nummers gevonden op dit album.")
            empty.add_css_class("card-subtitle")
            self._root.append(empty)
        return False

    def load_playlist(self, playlist_id: str) -> None:
        def _worker() -> None:
            try:
                pl = self._ytm.get_playlist(playlist_id, limit=80)
                GLib.idle_add(self._render_playlist, pl)
            except Exception as e:
                GLib.idle_add(self._render_error, f"Kon afspeellijst niet laden: {e}")

        threading.Thread(target=_worker, daemon=True).start()

    def _render_playlist(self, pl: dict[str, Any]) -> bool:
        if self._closed:
            return False
        self._clear()
        title = pl.get("title") or self.get_title()
        self.set_title(title)
        author = (pl.get("author") or {}).get("name") if isinstance(pl.get("author"), dict) else ""
        cnt = pl.get("trackCount") or len(pl.get("tracks") or [])
        subtitle = " • ".join(p for p in ["AFSPEELLIJST", author, f"{cnt} nummers" if cnt else ""] if p)
        cover = best_thumbnail(pl.get("thumbnails"), 500)
        desc = (pl.get("description") or "").strip()

        tracks = [normalize_track(t) for t in (pl.get("tracks") or []) if t.get("videoId")]

        self._root.append(
            self._build_hero(
                title,
                subtitle,
                desc,
                cover,
                on_play_all=(lambda: self._player.play_queue(tracks, 0)) if tracks else None,
                on_shuffle=(lambda: self._player.play_queue(tracks, 0, shuffle=True)) if tracks else None,
            )
        )

        if tracks:
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            card.add_css_class("glass-card-subtle")
            for idx, tr in enumerate(tracks, start=1):
                card.append(
                    TrackRow(
                        tr,
                        self._image_cache,
                        on_play=lambda _t, i=idx - 1, q=tracks: self._player.play_queue(q, i),
                        on_queue=self._queue_track,
                        index_num=idx,
                    )
                )
            self._root.append(card)
        else:
            empty = Gtk.Label(label="Geen afspeelbare nummers gevonden in deze afspeellijst.")
            empty.add_css_class("card-subtitle")
            self._root.append(empty)
        return False

    def load_mood(self, title: str, params: str) -> None:
        self.set_title(title)

        def _worker() -> None:
            try:
                playlists = self._ytm.get_mood_playlists(params)
                GLib.idle_add(self._render_mood, title, playlists)
            except Exception as e:
                GLib.idle_add(self._render_error, f"Kon categorie niet laden: {e}")

        threading.Thread(target=_worker, daemon=True).start()

    def _render_mood(self, title: str, playlists: list[dict[str, Any]]) -> bool:
        if self._closed:
            return False
        self._clear()
        h = Gtk.Label(label=title, xalign=0.0)
        h.add_css_class("title-1")
        self._root.append(h)

        if not playlists:
            empty = Gtk.Label(label="Geen afspeellijsten gevonden in deze categorie.")
            empty.add_css_class("card-subtitle")
            self._root.append(empty)
            return False

        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_column_spacing(14)
        flow.set_row_spacing(14)
        flow.set_max_children_per_line(6)
        flow.set_min_children_per_line(2)
        for item in playlists:
            flow.append(MediaCard(item, self._image_cache, on_activate=self._on_activate_item))
        self._root.append(flow)
        return False

    def _render_error(self, msg: str) -> bool:
        if self._closed:
            return False
        self._clear()
        # ytmusicapi parse errors embed the whole JSON response: keep only the gist
        msg = msg.split(" on {", 1)[0].strip()
        if len(msg) > 220:
            msg = msg[:219] + "…"
        lbl = Gtk.Label(label=msg, wrap=True)
        lbl.add_css_class("card-subtitle")
        lbl.set_margin_top(40)
        self._root.append(lbl)
        return False
