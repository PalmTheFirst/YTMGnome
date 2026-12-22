"""Full-stage immersive Cinema Video & Giant Synced Lyrics view on the unified ambient canvas."""

from __future__ import annotations

import threading
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Graphene", "1.0")
from gi.repository import Gdk, GLib, Graphene, Gtk

from ytmgnome.services.image_cache import ImageCache
from ytmgnome.services.lyrics_service import LyricsResult, LyricsService
from ytmgnome.services.player import PlayerEngine


def _make_icon_label(icon_name: str, text: str) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, halign=Gtk.Align.CENTER)
    ico = Gtk.Image.new_from_icon_name(icon_name)
    ico.set_pixel_size(15)
    box.append(ico)
    box.append(Gtk.Label(label=text))
    return box


class StageView(Gtk.Box):
    """Immersive right-stage view sitting directly over the unified blurred album backdrop."""

    def __init__(
        self,
        player: PlayerEngine,
        image_cache: ImageCache,
        lyrics_service: LyricsService,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self._player = player
        self._image_cache = image_cache
        self._lyrics_service = lyrics_service

        self._current_video_id = ""
        self._lyric_widgets: list[tuple[float, Gtk.Button, Gtk.Label]] = []
        self._active_idx = -1

        self.add_css_class("unified-content-pane")
        self.set_vexpand(True)
        self.set_hexpand(True)
        self.set_margin_top(18)
        self.set_margin_bottom(24)
        self.set_margin_start(28)
        self.set_margin_end(28)

        # Top mode switcher bar with verified GNOME symbolic icons
        top_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, halign=Gtk.Align.CENTER)
        top_bar.add_css_class("sidebar-tab-bar")

        self._btn_lyrics = Gtk.ToggleButton()
        self._btn_lyrics.set_child(_make_icon_label("audio-input-microphone-symbolic", "Lyrics"))
        self._btn_lyrics.add_css_class("sidebar-tab-btn")
        self._btn_lyrics.set_active(True)

        self._btn_video = Gtk.ToggleButton()
        self._btn_video.set_child(_make_icon_label("camera-video-symbolic", "Video"))
        self._btn_video.add_css_class("sidebar-tab-btn")
        self._btn_video.set_group(self._btn_lyrics)

        self._btn_split = Gtk.ToggleButton()
        self._btn_split.set_child(_make_icon_label("view-dual-symbolic", "Video + Lyrics"))
        self._btn_split.add_css_class("sidebar-tab-btn")
        self._btn_split.set_group(self._btn_lyrics)

        self._btn_lyrics.connect("toggled", lambda b: b.get_active() and self._apply_mode("lyrics"))
        self._btn_video.connect("toggled", lambda b: b.get_active() and self._apply_mode("video"))
        self._btn_split.connect("toggled", lambda b: b.get_active() and self._apply_mode("split"))

        top_bar.append(self._btn_lyrics)
        top_bar.append(self._btn_video)
        top_bar.append(self._btn_split)
        self.append(top_bar)

        # Stage body: Split container holding Video pane + Lyrics pane
        self._body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=24)
        self._body.set_vexpand(True)
        self._body.set_hexpand(True)
        # Equal columns in split mode: otherwise the cover's large natural width squeezed the
        # lyrics into a ~120 px strip (only visible children count, so single modes still fill).
        self._body.set_homogeneous(True)
        self.append(self._body)

        # Video / Cover Pane
        self._video_pane = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, valign=Gtk.Align.CENTER)
        self._video_pane.set_hexpand(True)
        self._video_pane.set_vexpand(True)

        video_aspect = Gtk.AspectFrame(xalign=0.5, yalign=0.5, ratio=16.0 / 9.0, obey_child=False)
        video_aspect.set_hexpand(True)
        video_aspect.set_vexpand(True)

        video_frame = Gtk.Box()
        video_frame.add_css_class("media-frame")
        video_frame.set_overflow(Gtk.Overflow.HIDDEN)
        video_frame.set_vexpand(True)
        video_frame.set_hexpand(True)

        self._stage_media_stack = Gtk.Stack()
        self._stage_media_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        # Fill the 16:9 frame so CONTAIN centers the cover/video instead of hugging the left edge
        self._stage_media_stack.set_hexpand(True)
        self._stage_media_stack.set_vexpand(True)

        self._cover_pic = Gtk.Picture()
        self._cover_pic.set_content_fit(Gtk.ContentFit.CONTAIN)
        self._cover_pic.set_can_shrink(True)
        self._stage_media_stack.add_named(self._cover_pic, "art")

        self._video_pic = Gtk.Picture()
        self._video_pic.set_content_fit(Gtk.ContentFit.CONTAIN)
        self._video_pic.set_can_shrink(True)
        if player.paintable is not None:
            self._video_pic.set_paintable(player.paintable)
        self._stage_media_stack.add_named(self._video_pic, "video")
        self._stage_media_stack.set_visible_child_name("art")
        video_frame.append(self._stage_media_stack)
        video_aspect.set_child(video_frame)
        self._video_pane.append(video_aspect)

        # Quick enable video prompt when in audio mode
        self._enable_vid_btn = Gtk.Button()
        self._enable_vid_btn.set_child(
            _make_icon_label("camera-video-symbolic", "Schakel videoclip in voor dit nummer")
        )
        self._enable_vid_btn.add_css_class("pill")
        self._enable_vid_btn.add_css_class("mini-pill-toggle")
        self._enable_vid_btn.set_halign(Gtk.Align.CENTER)
        self._enable_vid_btn.connect("clicked", lambda *_: self._player.set_video_mode(True))
        self._video_pane.append(self._enable_vid_btn)

        self._body.append(self._video_pane)

        # Giant Synced Lyrics Pane
        self._lyrics_scroll = Gtk.ScrolledWindow()
        self._lyrics_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._lyrics_scroll.set_hexpand(True)
        self._lyrics_scroll.set_vexpand(True)

        self._lyrics_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self._lyrics_box.set_margin_top(28)
        self._lyrics_box.set_margin_bottom(140)
        self._lyrics_box.set_margin_start(16)
        self._lyrics_box.set_margin_end(16)
        self._lyrics_scroll.set_child(self._lyrics_box)
        self._body.append(self._lyrics_scroll)

        self._render_empty_lyrics()
        self._apply_mode("lyrics")

        # Signals
        player.connect("track-changed", self._on_track_changed)
        player.connect("position-updated", self._on_position_updated)
        player.connect("video-mode-changed", self._on_video_mode_changed)

        if player.current_track is not None:
            self._on_track_changed()

    def set_mode(self, mode: str) -> None:
        target_btn = (
            self._btn_video
            if mode == "video"
            else (self._btn_split if mode == "split" else self._btn_lyrics)
        )
        if not target_btn.get_active():
            # Activating triggers the toggled handler -> _apply_mode(mode)
            target_btn.set_active(True)
        else:
            self._apply_mode(mode)

    def _apply_mode(self, mode: str) -> None:
        if mode == "video":
            self._video_pane.set_visible(True)
            self._lyrics_scroll.set_visible(False)
            if not self._player.video_mode and self._player.current_track:
                self._player.set_video_mode(True)
        elif mode == "split":
            self._video_pane.set_visible(True)
            self._lyrics_scroll.set_visible(True)
        else:
            self._video_pane.set_visible(False)
            self._lyrics_scroll.set_visible(True)
        self._update_media_child()

    def _update_media_child(self) -> None:
        if self._player.video_mode:
            self._stage_media_stack.set_visible_child_name("video")
            self._enable_vid_btn.set_visible(False)
        else:
            self._stage_media_stack.set_visible_child_name("art")
            self._enable_vid_btn.set_visible(self._player.current_track is not None)

    def _clear_lyrics(self) -> None:
        child = self._lyrics_box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self._lyrics_box.remove(child)
            child = nxt

    def _render_empty_lyrics(self) -> None:
        self._clear_lyrics()
        empty = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=12,
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER,
        )
        empty.set_margin_top(60)
        ico = Gtk.Image.new_from_icon_name("audio-input-microphone-symbolic")
        ico.set_pixel_size(48)
        ico.set_opacity(0.45)
        empty.append(ico)
        lbl = Gtk.Label(
            label="Speel een nummer af om de gesynchroniseerde Lyrics & Bioscoop-stage te openen.",
            wrap=True,
            xalign=0.5,
        )
        lbl.add_css_class("title-3")
        lbl.set_opacity(0.65)
        empty.append(lbl)
        self._lyrics_box.append(empty)

    def _on_track_changed(self, *_args: Any) -> None:
        track = self._player.current_track
        if not track:
            return
        vid = track.get("videoId", "")
        self._current_video_id = vid
        art = track.get("thumbnail_hd") or track.get("thumbnail") or ""
        if art:

            def _set_cover(tex: Gdk.Texture | None) -> None:
                if tex and vid == self._current_video_id:
                    self._cover_pic.set_paintable(tex)

            self._image_cache.load_async(art, _set_cover)
        else:
            self._cover_pic.set_paintable(None)
        self._update_media_child()
        self._load_lyrics(track)

    def _on_video_mode_changed(self, *_args: Any) -> None:
        self._update_media_child()

    def _load_lyrics(self, track: dict[str, Any]) -> None:
        vid = track.get("videoId", "")
        self._lyric_widgets = []
        self._active_idx = -1
        self._clear_lyrics()
        sp = Gtk.Spinner()
        sp.set_size_request(36, 36)
        sp.set_halign(Gtk.Align.CENTER)
        sp.start()
        self._lyrics_box.append(sp)

        def _worker() -> None:
            res = self._lyrics_service.get_lyrics(
                vid,
                track.get("title", ""),
                track.get("artist_text", ""),
                track.get("album_name", ""),
                int(track.get("duration_seconds") or 0),
            )

            def _apply() -> bool:
                if vid != self._current_video_id:
                    return False
                self._render_lyrics(res)
                return False

            GLib.idle_add(_apply)

        threading.Thread(target=_worker, daemon=True).start()

    def _render_lyrics(self, res: LyricsResult) -> None:
        self._clear_lyrics()
        self._lyric_widgets = []
        self._active_idx = -1

        track = self._player.current_track
        if track:
            head = Gtk.Label(
                label=f"{track.get('title', '')} — {track.get('artist_text', '')}",
                xalign=0.0,
                wrap=True,
            )
            head.add_css_class("section-sub")
            head.set_margin_bottom(10)
            self._lyrics_box.append(head)

        if res.synced and res.lines:
            for line in res.lines:
                btn = Gtk.Button()
                btn.add_css_class("lyric-btn")
                lbl = Gtk.Label(label=line.text, xalign=0.0, wrap=True)
                lbl.add_css_class("stage-lyric-dim")
                btn.set_child(lbl)
                btn.connect("clicked", lambda _b, t=line.time_sec: self._player.seek(t))
                self._lyrics_box.append(btn)
                self._lyric_widgets.append((line.time_sec, btn, lbl))
            self._sync_to_position(self._player.position, auto_scroll=False)
        elif res.plain_text:
            lbl = Gtk.Label(label=res.plain_text, xalign=0.0, wrap=True)
            lbl.add_css_class("title-3")
            lbl.set_selectable(True)
            self._lyrics_box.append(lbl)
        else:
            lbl = Gtk.Label(label="Geen songtekst beschikbaar voor dit nummer.", xalign=0.5)
            lbl.add_css_class("title-3")
            lbl.set_opacity(0.6)
            self._lyrics_box.append(lbl)

    def _sync_to_position(self, pos: float, auto_scroll: bool = True) -> None:
        if not self._lyric_widgets:
            return
        idx = 0
        for i, (t, _btn, _lbl) in enumerate(self._lyric_widgets):
            if pos + 0.15 >= t:
                idx = i
            else:
                break
        if idx == self._active_idx:
            return
        if 0 <= self._active_idx < len(self._lyric_widgets):
            _, _, old_lbl = self._lyric_widgets[self._active_idx]
            old_lbl.remove_css_class("stage-lyric-active")
            old_lbl.add_css_class("stage-lyric-dim")
        self._active_idx = idx
        if 0 <= idx < len(self._lyric_widgets):
            _, btn, new_lbl = self._lyric_widgets[idx]
            new_lbl.remove_css_class("stage-lyric-dim")
            new_lbl.add_css_class("stage-lyric-active")
            if auto_scroll and self._lyrics_scroll.get_visible():
                vadj = self._lyrics_scroll.get_vadjustment()
                ok, pt = btn.compute_point(self._lyrics_box, Graphene.Point.zero())
                if ok and pt.y >= 0 and vadj.get_page_size() > 0:
                    target = max(0.0, pt.y - vadj.get_page_size() * 0.35)
                    vadj.set_value(min(target, max(0.0, vadj.get_upper() - vadj.get_page_size())))

    def _on_position_updated(self, _player: PlayerEngine, pos: float, _dur: float) -> None:
        self._sync_to_position(pos, auto_scroll=True)
