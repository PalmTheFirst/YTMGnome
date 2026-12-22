"""Reusable GNOME GTK4 widgets for YTMGnome (Quick Picks, Media Cards, Track Rows, Scroll Controls)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gdk, Gtk, Pango

from ytmgnome.services.image_cache import ImageCache
from ytmgnome.services.ytmusic_service import best_thumbnail, normalize_track


def format_time(seconds: float) -> str:
    sec = max(0, int(seconds))
    m, s = divmod(sec, 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def _point_inside(widget: Gtk.Widget, x: float, y: float) -> bool:
    return 0.0 <= x <= float(widget.get_width()) and 0.0 <= y <= float(widget.get_height())


def make_icon_tag(icon_name: str, text: str) -> Gtk.Box:
    """Create a sleek GNOME pill tag with a verified symbolic icon."""
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
    box.add_css_class("tag-chip")
    ico = Gtk.Image.new_from_icon_name(icon_name)
    ico.set_pixel_size(12)
    lbl = Gtk.Label(label=text)
    box.append(ico)
    box.append(lbl)
    return box


def make_shelf_scroll_controls(hscroll: Gtk.ScrolledWindow, step: float = 420.0) -> Gtk.Box:
    """Create sleek GNOME < and > horizontal scroll buttons for a horizontal shelf."""
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4, valign=Gtk.Align.CENTER)

    def _scroll(delta: float) -> None:
        hadj = hscroll.get_hadjustment()
        upper = max(0.0, hadj.get_upper() - hadj.get_page_size())
        hadj.set_value(max(0.0, min(upper, hadj.get_value() + delta)))

    prev_b = Gtk.Button.new_from_icon_name("go-previous-symbolic")
    prev_b.add_css_class("shelf-scroll-btn")
    prev_b.set_tooltip_text("Naar links scrollen")
    prev_b.connect("clicked", lambda *_: _scroll(-step))

    next_b = Gtk.Button.new_from_icon_name("go-next-symbolic")
    next_b.add_css_class("shelf-scroll-btn")
    next_b.set_tooltip_text("Naar rechts scrollen")
    next_b.connect("clicked", lambda *_: _scroll(step))

    box.append(prev_b)
    box.append(next_b)
    return box


def make_async_picture(
    image_cache: ImageCache,
    url: str,
    width: int,
    height: int,
    css_class: str = "rounded-art",
    fallback_icon: str = "audio-x-generic-symbolic",
) -> Gtk.Widget:
    """Create an exact fixed-size rounded image container that never stretches for wide thumbnails."""
    overlay = Gtk.Overlay()
    overlay.set_size_request(width, height)
    overlay.set_halign(Gtk.Align.CENTER)
    overlay.set_valign(Gtk.Align.CENTER)
    overlay.set_hexpand(False)
    overlay.set_vexpand(False)
    overlay.set_overflow(Gtk.Overflow.HIDDEN)
    overlay.add_css_class(css_class)

    # Base child dictates exact width x height (overlays do not affect size measurement!)
    placeholder = Gtk.Box(halign=Gtk.Align.FILL, valign=Gtk.Align.FILL)
    placeholder.set_size_request(width, height)
    placeholder.add_css_class("glass-card-subtle")
    icon = Gtk.Image.new_from_icon_name(fallback_icon)
    icon.set_pixel_size(min(44, max(18, width // 3)))
    icon.set_halign(Gtk.Align.CENTER)
    icon.set_valign(Gtk.Align.CENTER)
    icon.set_hexpand(True)
    icon.set_vexpand(True)
    icon.set_opacity(0.42)
    placeholder.append(icon)
    overlay.set_child(placeholder)

    pic = Gtk.Picture()
    pic.set_content_fit(Gtk.ContentFit.COVER)
    pic.set_can_shrink(True)
    pic.set_visible(False)
    overlay.add_overlay(pic)
    overlay.set_measure_overlay(pic, False)

    if url:
        # Hold a strong reference: a weakref to a plain PyGObject child wrapper dies as soon as
        # this function returns (the wrapper has no instance dict), so the texture never arrived.
        # The closure is released by the cache right after delivery, so nothing leaks.
        def _on_tex(tex: Gdk.Texture | None) -> None:
            if tex is not None:
                pic.set_paintable(tex)
                pic.set_visible(True)

        image_cache.load_async(url, _on_tex)

    return overlay


class QuickPickTile(Gtk.Box):
    """YouTube Music style compact Quick Pick ('Snelle keuzes') song tile."""

    def __init__(
        self,
        item: dict[str, Any],
        image_cache: ImageCache,
        on_play: Callable[[dict[str, Any]], None],
        on_queue: Callable[[dict[str, Any]], None],
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.track = normalize_track(item)
        self.add_css_class("quick-pick-tile")
        self.set_size_request(300, 62)
        self.set_cursor_from_name("pointer")

        art = make_async_picture(
            image_cache, self.track["thumbnail"], 50, 50, css_class="rounded-art-sm"
        )
        self.append(art)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER)
        text_box.set_hexpand(True)

        title_lbl = Gtk.Label(label=self.track["title"], xalign=0.0)
        title_lbl.add_css_class("card-title")
        title_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        title_lbl.set_max_width_chars(24)
        text_box.append(title_lbl)

        sub_parts = [self.track["artist_text"]]
        if self.track.get("album_name"):
            sub_parts.append(self.track["album_name"])
        elif self.track.get("views"):
            sub_parts.append(self.track["views"])
        sub_lbl = Gtk.Label(label=" • ".join(p for p in sub_parts if p), xalign=0.0)
        sub_lbl.add_css_class("card-subtitle")
        sub_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        sub_lbl.set_max_width_chars(28)
        text_box.append(sub_lbl)

        self.append(text_box)

        q_btn = Gtk.Button.new_from_icon_name("list-add-symbolic")
        q_btn.set_tooltip_text("Toevoegen aan wachtrij")
        q_btn.add_css_class("flat")
        q_btn.add_css_class("control-icon-btn")
        q_btn.set_valign(Gtk.Align.CENTER)
        q_btn.connect("clicked", lambda *_: on_queue(self.track))
        self.append(q_btn)

        click = Gtk.GestureClick()
        click.set_button(1)
        click.connect(
            "released",
            lambda _g, _n, x, y: on_play(self.track) if _point_inside(self, x, y) else None,
        )
        self.add_controller(click)


class MediaCard(Gtk.Box):
    """Glassmorphic GNOME card for Playlists, Albums, Artists, Videos, and Songs."""

    def __init__(
        self,
        item: dict[str, Any],
        image_cache: ImageCache,
        on_activate: Callable[[dict[str, Any]], None],
        wide: bool = False,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.item = item
        self.add_css_class("media-card")
        self.set_cursor_from_name("pointer")
        # FILL: every card in a shelf row gets the same height (tallest card) instead of a
        # ragged row of 1-line / 2-line / description cards.
        self.set_valign(Gtk.Align.FILL)
        # In FlowBox grids the child cell is wider than the card: center it instead of
        # stretching (stretched cards had text misaligned with the centered artwork).
        self.set_halign(Gtk.Align.CENTER)
        self.set_hexpand(False)

        width = 228 if wide else 160
        height = 128 if wide else 160
        self.set_size_request(width + 20, -1)

        bid = str(item.get("browseId") or "")
        is_artist = (
            item.get("resultType") == "artist"
            or bid.startswith(("UC", "MPLA"))
        ) and not item.get("videoId") and not item.get("playlistId")

        thumbs = item.get("thumbnails") or []
        thumb_url = best_thumbnail(thumbs, 300) if thumbs else item.get("thumbnail", "")

        art = make_async_picture(
            image_cache,
            thumb_url,
            width,
            height,
            css_class="rounded-avatar" if is_artist else "rounded-art",
            fallback_icon="avatar-default-symbolic" if is_artist else "audio-x-generic-symbolic",
        )
        self.append(art)

        # The text column is pinned to the artwork width. A wrapping Gtk.Label answers GTK's
        # width-for-height query with its single-line width, which stretched cards with long
        # titles (e.g. 255 px instead of 180 px). Gtk.Inscription sizes by lines/chars instead,
        # so every card keeps the artwork width and reserves exactly two title lines.
        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        text_box.set_size_request(width, -1)
        title = _single_line(item.get("title") or item.get("artist") or "Onbekend")
        t_lbl = Gtk.Inscription(text=title, xalign=0.5 if is_artist else 0.0, yalign=0.0)
        t_lbl.add_css_class("card-title")
        t_lbl.set_min_chars(1)
        t_lbl.set_nat_chars(1)
        t_lbl.set_min_lines(2)
        t_lbl.set_nat_lines(2)
        t_lbl.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        t_lbl.set_text_overflow(Gtk.InscriptionOverflow.ELLIPSIZE_END)
        t_lbl.set_tooltip_text(title)
        text_box.append(t_lbl)

        subtitle = _single_line(_extract_card_subtitle(item))
        if subtitle:
            s_lbl = Gtk.Label(label=subtitle, xalign=0.5 if is_artist else 0.0)
            s_lbl.add_css_class("card-subtitle")
            s_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            s_lbl.set_single_line_mode(True)
            s_lbl.set_max_width_chars(1)
            text_box.append(s_lbl)

        self.append(text_box)

        click = Gtk.GestureClick()
        click.set_button(1)
        click.connect(
            "released",
            lambda _g, _n, x, y: on_activate(self.item) if _point_inside(self, x, y) else None,
        )
        self.add_controller(click)


def _single_line(text: Any) -> str:
    """Collapse newlines/runs of whitespace: ellipsizing works per line, so a multi-line
    podcast description used to turn a card into a giant block of text."""
    return " ".join(str(text or "").split())


def _extract_card_subtitle(item: dict[str, Any]) -> str:
    if item.get("description"):
        return str(item["description"])
    rtype = item.get("resultType")
    subs = str(item.get("subscribers") or "")
    has_subs = any(ch.isdigit() for ch in subs)
    if rtype == "artist":
        return f"Artiest • {subs} abonnees" if has_subs else "Artiest"
    if has_subs:
        return f"{subs} abonnees"
    if rtype == "playlist":
        author = item.get("author")
        if isinstance(author, list):
            author = ", ".join(a.get("name", "") for a in author if isinstance(a, dict) and a.get("name"))
        elif isinstance(author, dict):
            author = author.get("name", "")
        return f"Afspeellijst • {author}" if author else "Afspeellijst"
    artists = item.get("artists")
    if isinstance(artists, list) and artists:
        names = ", ".join(a.get("name", "") for a in artists if isinstance(a, dict) and a.get("name"))
        if item.get("year"):
            return f"{item['year']} • {names}" if names else str(item["year"])
        if names:
            return names
    if item.get("year"):
        return str(item["year"])
    if item.get("views"):
        return str(item["views"])
    if item.get("playlistId"):
        return "Afspeellijst"
    return ""


class TrackRow(Gtk.Box):
    """Clean GNOME row for tracklists (Albums, Playlists, Search, Liked, Queue)."""

    def __init__(
        self,
        track: dict[str, Any],
        image_cache: ImageCache,
        on_play: Callable[[dict[str, Any]], None],
        on_queue: Callable[[dict[str, Any]], None] | None = None,
        on_remove: Callable[[], None] | None = None,
        index_num: int | None = None,
        show_art: bool = True,
        is_active: bool = False,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.track = normalize_track(track)
        self.add_css_class("track-row")
        if is_active:
            self.add_css_class("track-row-active")
        self.set_cursor_from_name("pointer")

        if index_num is not None:
            idx_lbl = Gtk.Label(label=str(index_num), xalign=1.0)
            idx_lbl.set_width_chars(3)
            idx_lbl.add_css_class("card-subtitle")
            self.append(idx_lbl)

        if show_art:
            art = make_async_picture(
                image_cache, self.track.get("thumbnail", ""), 42, 42, css_class="rounded-art-sm"
            )
            self.append(art)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER)
        text_box.set_hexpand(True)

        title_lbl = Gtk.Label(label=self.track["title"], xalign=0.0)
        title_lbl.add_css_class("card-title")
        title_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        text_box.append(title_lbl)

        sub_parts = [self.track["artist_text"]]
        if self.track.get("album_name"):
            sub_parts.append(self.track["album_name"])
        sub_lbl = Gtk.Label(label=" • ".join(p for p in sub_parts if p), xalign=0.0)
        sub_lbl.add_css_class("card-subtitle")
        sub_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        text_box.append(sub_lbl)
        self.append(text_box)

        dur = self.track.get("duration") or (
            format_time(self.track["duration_seconds"]) if self.track.get("duration_seconds") else ""
        )
        if dur:
            dur_lbl = Gtk.Label(label=dur)
            dur_lbl.add_css_class("card-subtitle")
            self.append(dur_lbl)

        if on_queue is not None:
            q_btn = Gtk.Button.new_from_icon_name("list-add-symbolic")
            q_btn.set_tooltip_text("Toevoegen aan wachtrij")
            q_btn.add_css_class("flat")
            q_btn.add_css_class("control-icon-btn")
            q_btn.set_valign(Gtk.Align.CENTER)
            q_btn.connect("clicked", lambda *_: on_queue(self.track))
            self.append(q_btn)

        if on_remove is not None:
            rem_btn = Gtk.Button.new_from_icon_name("window-close-symbolic")
            rem_btn.set_tooltip_text("Verwijderen uit wachtrij")
            rem_btn.add_css_class("flat")
            rem_btn.add_css_class("control-icon-btn")
            rem_btn.set_valign(Gtk.Align.CENTER)
            rem_btn.connect("clicked", lambda *_: on_remove())
            self.append(rem_btn)

        click = Gtk.GestureClick()
        click.set_button(1)
        click.connect(
            "released",
            lambda _g, _n, x, y: on_play(self.track) if _point_inside(self, x, y) else None,
        )
        self.add_controller(click)


def make_mood_gradient_tile(
    title: str,
    color_index: int,
    on_click: Callable[[], None],
) -> Gtk.Button:
    """Create a uniform-width GNOME gradient button tile for a Mood or Genre category."""
    btn = Gtk.Button()
    btn.add_css_class("mood-tile")
    btn.add_css_class(f"mood-tile-{color_index % 8}")
    btn.set_size_request(150, 56)
    btn.set_cursor_from_name("pointer")

    lbl = Gtk.Label(label=title, xalign=0.0, valign=Gtk.Align.CENTER)
    lbl.set_ellipsize(Pango.EllipsizeMode.END)
    lbl.set_max_width_chars(22)
    btn.set_child(lbl)

    btn.connect("clicked", lambda *_: on_click())
    return btn
