"""Left-side Mini Player + Educational Artist/Album/Track Info, Synced Lyrics & Queue panel."""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Graphene", "1.0")
from gi.repository import Gdk, GLib, Graphene, Gtk, Pango

from ytmgnome.services.image_cache import ImageCache
from ytmgnome.services.knowledge_service import KnowledgeService, TrackKnowledge
from ytmgnome.services.lyrics_service import LyricsResult, LyricsService
from ytmgnome.services.player import PlayerEngine, RepeatMode
from ytmgnome.services.ytmusic_service import YTMusicService
from ytmgnome.ui.widgets import TrackRow, format_time, make_async_picture, make_icon_tag


class LeftMiniPlayerSidebar(Gtk.Box):
    """Unified left-side glassmorphic Mini Player + Educational Info, Lyrics & Queue panel."""

    def __init__(
        self,
        player: PlayerEngine,
        ytm: YTMusicService,
        image_cache: ImageCache,
        lyrics_service: LyricsService,
        knowledge_service: KnowledgeService,
        on_open_artist: Callable[[str, str], None],
        on_open_album: Callable[[str, str], None],
        on_open_stage: Callable[[str], None],
        on_notify: Callable[[str], None],
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self._player = player
        self._ytm = ytm
        self._image_cache = image_cache
        self._lyrics_service = lyrics_service
        self._knowledge_service = knowledge_service
        self._on_open_artist = on_open_artist
        self._on_open_album = on_open_album
        self._on_open_stage = on_open_stage
        self._on_notify = on_notify

        self._seeking = False
        self._seek_debounce_id = 0
        self._pending_seek_val: float | None = None
        self._current_video_id = ""
        self._current_knowledge: TrackKnowledge | None = None
        self._current_lyrics: LyricsResult | None = None
        self._lyric_widgets: list[tuple[float, Gtk.Button, Gtk.Label]] = []
        self._active_lyric_idx = -1

        self.add_css_class("left-sidebar-root")
        self.set_size_request(350, -1)
        self.set_hexpand(False)
        self.set_vexpand(True)

        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        inner.set_margin_top(14)
        inner.set_margin_bottom(14)
        inner.set_margin_start(14)
        inner.set_margin_end(14)
        inner.set_vexpand(True)
        self.append(inner)

        inner.append(self._build_player_card())
        inner.append(self._build_tabs_and_body())

        # Wire Player signals
        player.connect("track-changed", self._on_track_changed)
        player.connect("state-changed", self._on_state_changed)
        player.connect("position-updated", self._on_position_updated)
        player.connect("queue-changed", self._on_queue_changed)
        player.connect("video-mode-changed", self._on_video_mode_changed)
        player.connect("stream-info-changed", self._on_stream_info_changed)
        player.connect("buffering-changed", self._on_buffering_changed)
        player.connect("playback-options-changed", self._on_playback_options_changed)
        player.connect("volume-changed", self._on_volume_changed)

    # --- Top Mini Player Card ---

    def _build_player_card(self) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        card.add_css_class("glass-panel")

        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        inner.set_margin_top(12)
        inner.set_margin_bottom(12)
        inner.set_margin_start(12)
        inner.set_margin_end(12)
        card.append(inner)

        # Fixed 16:9 AspectFrame so artwork NEVER blows up vertically and crushes Info & Leer!
        aspect = Gtk.AspectFrame(xalign=0.5, yalign=0.5, ratio=16.0 / 9.0, obey_child=False)
        aspect.set_hexpand(True)
        aspect.set_vexpand(False)

        media_overlay = Gtk.Overlay()
        media_overlay.add_css_class("media-frame")
        media_overlay.set_overflow(Gtk.Overflow.HIDDEN)

        self._media_stack = Gtk.Stack()
        self._media_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self._media_stack.set_transition_duration(200)

        # Idle placeholder with verified Adwaita icon
        idle_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8,
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER,
        )
        idle_ico = Gtk.Image.new_from_icon_name("audio-x-generic-symbolic")
        idle_ico.set_pixel_size(40)
        idle_ico.set_opacity(0.42)
        idle_lbl = Gtk.Label(label="Kies een nummer om te spelen")
        idle_lbl.add_css_class("card-subtitle")
        idle_box.append(idle_ico)
        idle_box.append(idle_lbl)
        self._media_stack.add_named(idle_box, "idle")

        # Cover Art Picture
        self._art_pic = Gtk.Picture()
        self._art_pic.set_content_fit(Gtk.ContentFit.COVER)
        self._art_pic.set_can_shrink(True)
        self._media_stack.add_named(self._art_pic, "art")

        # Live Inline GStreamer Video Picture
        self._video_pic = Gtk.Picture()
        self._video_pic.set_content_fit(Gtk.ContentFit.CONTAIN)
        self._video_pic.set_can_shrink(True)
        if self._player.paintable is not None:
            self._video_pic.set_paintable(self._player.paintable)
        self._media_stack.add_named(self._video_pic, "video")
        self._media_stack.set_visible_child_name("idle")
        media_overlay.set_child(self._media_stack)

        # Top-left Stream Quality Badge
        self._stream_badge = Gtk.Label(label="")
        self._stream_badge.add_css_class("stream-badge")
        self._stream_badge.set_halign(Gtk.Align.START)
        self._stream_badge.set_valign(Gtk.Align.START)
        self._stream_badge.set_margin_top(8)
        self._stream_badge.set_margin_start(8)
        self._stream_badge.set_visible(False)
        media_overlay.add_overlay(self._stream_badge)

        # Top-right Expand to Stage Button
        expand_btn = Gtk.Button.new_from_icon_name("view-fullscreen-symbolic")
        expand_btn.set_tooltip_text("Open grote Stage (Video & Lyrics)")
        expand_btn.add_css_class("stream-badge")
        expand_btn.set_halign(Gtk.Align.END)
        expand_btn.set_valign(Gtk.Align.START)
        expand_btn.set_margin_top(8)
        expand_btn.set_margin_end(8)
        expand_btn.connect(
            "clicked",
            lambda *_: self._on_open_stage("video" if self._player.video_mode else "lyrics"),
        )
        media_overlay.add_overlay(expand_btn)

        # Center Buffering Spinner
        self._spinner = Gtk.Spinner()
        self._spinner.set_size_request(28, 28)
        self._spinner.set_halign(Gtk.Align.CENTER)
        self._spinner.set_valign(Gtk.Align.CENTER)
        self._spinner.set_visible(False)
        media_overlay.add_overlay(self._spinner)

        aspect.set_child(media_overlay)
        inner.append(aspect)

        # Title + Artist + Album + Star/Like row
        meta_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        meta_row.set_margin_top(2)
        meta_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        meta_text.set_hexpand(True)

        self._title_lbl = Gtk.Label(label="Geen nummer actief", xalign=0.0)
        self._title_lbl.add_css_class("title-4")
        self._title_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        meta_text.append(self._title_lbl)

        self._artist_lbl = Gtk.Label(label="Kies een mood of nummer rechts", xalign=0.0)
        self._artist_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        self._artist_btn = Gtk.Button()
        self._artist_btn.set_child(self._artist_lbl)
        self._artist_btn.add_css_class("link-subtle")
        self._artist_btn.set_halign(Gtk.Align.START)
        self._artist_btn.connect("clicked", self._on_artist_clicked)
        meta_text.append(self._artist_btn)

        self._album_lbl = Gtk.Label(label="", xalign=0.0)
        self._album_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        self._album_btn = Gtk.Button()
        self._album_btn.set_child(self._album_lbl)
        self._album_btn.add_css_class("link-subtle")
        self._album_btn.set_halign(Gtk.Align.START)
        self._album_btn.set_visible(False)
        self._album_btn.connect("clicked", self._on_album_clicked)
        meta_text.append(self._album_btn)

        meta_row.append(meta_text)

        # Verified Adwaita Star/Like Toggle
        self._like_btn = Gtk.ToggleButton()
        self._like_btn.set_icon_name("non-starred-symbolic")
        self._like_btn.set_tooltip_text("Leuk vinden (YouTube Music)")
        self._like_btn.add_css_class("flat")
        self._like_btn.add_css_class("control-icon-btn")
        self._like_btn.set_valign(Gtk.Align.CENTER)
        self._like_handler_id = self._like_btn.connect("toggled", self._on_like_toggled)
        meta_row.append(self._like_btn)

        inner.append(meta_row)

        # Seekbar + Timestamps (drag-safe, debounced seeking — never floods GStreamer!)
        seek_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        seek_box.add_css_class("mini-seek")
        self._seek_adj = Gtk.Adjustment(value=0, lower=0, upper=100, step_increment=1, page_increment=10)
        self._seek_scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=self._seek_adj)
        self._seek_scale.set_draw_value(False)
        self._seek_scale.set_hexpand(True)
        self._seek_scale.connect("change-value", self._on_seek_change_value)

        seek_drag = Gtk.GestureClick()
        seek_drag.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        seek_drag.connect("pressed", self._on_seek_pressed)
        seek_drag.connect("released", self._on_seek_released)
        seek_drag.connect("stopped", self._on_seek_released)
        self._seek_scale.add_controller(seek_drag)
        seek_box.append(self._seek_scale)

        time_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        time_row.set_margin_start(4)
        time_row.set_margin_end(4)
        self._elapsed_lbl = Gtk.Label(label="0:00", xalign=0.0)
        self._elapsed_lbl.add_css_class("card-subtitle")
        self._elapsed_lbl.set_hexpand(True)
        self._total_lbl = Gtk.Label(label="0:00", xalign=1.0)
        self._total_lbl.add_css_class("card-subtitle")
        time_row.append(self._elapsed_lbl)
        time_row.append(self._total_lbl)
        seek_box.append(time_row)
        inner.append(seek_box)

        # Transport Controls
        ctrl_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, halign=Gtk.Align.CENTER)

        self._shuffle_btn = Gtk.ToggleButton()
        self._shuffle_btn.set_icon_name("media-playlist-shuffle-symbolic")
        self._shuffle_btn.set_tooltip_text("Shuffle")
        self._shuffle_btn.add_css_class("flat")
        self._shuffle_btn.add_css_class("control-icon-btn")
        self._shuffle_handler_id = self._shuffle_btn.connect("toggled", self._on_shuffle_toggled)
        ctrl_row.append(self._shuffle_btn)

        prev_btn = Gtk.Button.new_from_icon_name("media-skip-backward-symbolic")
        prev_btn.set_tooltip_text("Vorige")
        prev_btn.add_css_class("flat")
        prev_btn.add_css_class("control-icon-btn")
        prev_btn.connect("clicked", lambda *_: self._player.previous_track())
        ctrl_row.append(prev_btn)

        self._play_btn = Gtk.Button.new_from_icon_name("media-playback-start-symbolic")
        self._play_btn.set_tooltip_text("Afspelen / Pauzeren (Spatie)")
        self._play_btn.add_css_class("play-pill-btn")
        self._play_btn.connect("clicked", lambda *_: self._player.toggle_play_pause())
        ctrl_row.append(self._play_btn)

        next_btn = Gtk.Button.new_from_icon_name("media-skip-forward-symbolic")
        next_btn.set_tooltip_text("Volgende")
        next_btn.add_css_class("flat")
        next_btn.add_css_class("control-icon-btn")
        next_btn.connect("clicked", lambda *_: self._player.next_track())
        ctrl_row.append(next_btn)

        self._repeat_btn = Gtk.Button.new_from_icon_name("media-playlist-repeat-symbolic")
        self._repeat_btn.set_tooltip_text("Herhalen: Uit")
        self._repeat_btn.add_css_class("flat")
        self._repeat_btn.add_css_class("control-icon-btn")
        self._repeat_btn.connect("clicked", self._on_repeat_clicked)
        ctrl_row.append(self._repeat_btn)

        inner.append(ctrl_row)

        # Utility Action Strip: Video Toggle, Stage, Volume Popover
        util_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, halign=Gtk.Align.FILL)

        self._video_toggle = Gtk.ToggleButton()
        v_box = Gtk.Box(spacing=5, halign=Gtk.Align.CENTER)
        v_box.append(Gtk.Image.new_from_icon_name("camera-video-symbolic"))
        v_box.append(Gtk.Label(label="Video"))
        self._video_toggle.set_child(v_box)
        self._video_toggle.add_css_class("mini-pill-toggle")
        self._video_toggle.set_tooltip_text("Schakel tussen Audio en Videoclip (Ctrl+V)")
        self._video_toggle.set_hexpand(True)
        self._video_toggle_handler = self._video_toggle.connect("toggled", self._on_video_toggled)
        util_row.append(self._video_toggle)

        stage_lyrics_btn = Gtk.Button()
        sl_box = Gtk.Box(spacing=5, halign=Gtk.Align.CENTER)
        sl_box.append(Gtk.Image.new_from_icon_name("audio-input-microphone-symbolic"))
        sl_box.append(Gtk.Label(label="Stage"))
        stage_lyrics_btn.set_child(sl_box)
        stage_lyrics_btn.add_css_class("mini-pill-toggle")
        stage_lyrics_btn.set_tooltip_text("Open grote gesynchroniseerde Lyrics & Video weergave (Ctrl+L)")
        stage_lyrics_btn.set_hexpand(True)
        stage_lyrics_btn.connect("clicked", lambda *_: self._on_open_stage("lyrics"))
        util_row.append(stage_lyrics_btn)

        self._vol_btn = Gtk.MenuButton()
        self._vol_btn.add_css_class("mini-pill-toggle")
        self._vol_btn.set_tooltip_text("Volume")
        vol_pop = Gtk.Popover()
        vol_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        vol_box.set_margin_top(6)
        vol_box.set_margin_bottom(6)
        vol_box.set_margin_start(10)
        vol_box.set_margin_end(10)
        self._vol_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.0, 1.0, 0.05)
        self._vol_scale.set_size_request(140, -1)
        self._vol_scale.set_draw_value(False)
        self._vol_scale.set_value(self._player.volume)
        self._vol_handler_id = self._vol_scale.connect(
            "value-changed", lambda s: self._player.set_volume(s.get_value())
        )
        self._update_volume_icon(self._player.volume)
        vol_box.append(Gtk.Image.new_from_icon_name("audio-volume-low-symbolic"))
        vol_box.append(self._vol_scale)
        vol_box.append(Gtk.Image.new_from_icon_name("audio-volume-high-symbolic"))
        vol_pop.set_child(vol_box)
        self._vol_btn.set_popover(vol_pop)
        util_row.append(self._vol_btn)

        inner.append(util_row)
        return card

    # --- Bottom Tabbed Section: Info & Leer | Lyrics | Wachtrij ---

    def _build_tabs_and_body(self) -> Gtk.Widget:
        wrapper = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        wrapper.set_vexpand(True)

        tab_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        tab_bar.add_css_class("sidebar-tab-bar")
        tab_bar.set_homogeneous(True)

        self._tab_info = Gtk.ToggleButton(label="Info & Leer")
        self._tab_info.add_css_class("sidebar-tab-btn")
        self._tab_info.set_active(True)

        self._tab_lyrics = Gtk.ToggleButton(label="Lyrics")
        self._tab_lyrics.add_css_class("sidebar-tab-btn")
        self._tab_lyrics.set_group(self._tab_info)

        self._tab_queue = Gtk.ToggleButton(label="Wachtrij")
        self._tab_queue.add_css_class("sidebar-tab-btn")
        self._tab_queue.set_group(self._tab_info)

        tab_bar.append(self._tab_info)
        tab_bar.append(self._tab_lyrics)
        tab_bar.append(self._tab_queue)
        wrapper.append(tab_bar)

        self._body_stack = Gtk.Stack()
        self._body_stack.set_vexpand(True)
        self._body_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self._body_stack.set_transition_duration(150)

        # Page 1: Educational Info & Learn
        info_scroll = Gtk.ScrolledWindow()
        info_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        info_scroll.set_vexpand(True)
        self._info_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self._info_box.set_margin_bottom(12)
        info_scroll.set_child(self._info_box)
        self._render_empty_info()
        self._body_stack.add_named(info_scroll, "info")

        # Page 2: Compact Synced Lyrics
        self._lyrics_scroll = Gtk.ScrolledWindow()
        self._lyrics_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._lyrics_scroll.set_vexpand(True)
        self._lyrics_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._lyrics_box.set_margin_top(6)
        self._lyrics_box.set_margin_bottom(24)
        self._lyrics_scroll.set_child(self._lyrics_box)
        self._render_empty_lyrics()
        self._body_stack.add_named(self._lyrics_scroll, "lyrics")

        # Page 3: Live Queue
        queue_scroll = Gtk.ScrolledWindow()
        queue_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        queue_scroll.set_vexpand(True)
        self._queue_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._queue_box.set_margin_bottom(12)
        queue_scroll.set_child(self._queue_box)
        self._refresh_queue()
        self._body_stack.add_named(queue_scroll, "queue")

        self._tab_info.connect("toggled", lambda b: b.get_active() and self._body_stack.set_visible_child_name("info"))
        self._tab_lyrics.connect("toggled", lambda b: b.get_active() and self._body_stack.set_visible_child_name("lyrics"))
        self._tab_queue.connect("toggled", lambda b: b.get_active() and self._body_stack.set_visible_child_name("queue"))

        wrapper.append(self._body_stack)
        return wrapper

    def switch_to_tab(self, name: str) -> None:
        if name == "lyrics":
            self._tab_lyrics.set_active(True)
            self._body_stack.set_visible_child_name("lyrics")
        elif name == "queue":
            self._tab_queue.set_active(True)
            self._body_stack.set_visible_child_name("queue")
        else:
            self._tab_info.set_active(True)
            self._body_stack.set_visible_child_name("info")

    # --- Player Signal Handlers ---

    def _set_like_state_silent(self, liked: bool) -> None:
        self._like_btn.handler_block(self._like_handler_id)
        self._like_btn.set_active(liked)
        self._like_btn.set_icon_name("starred-symbolic" if liked else "non-starred-symbolic")
        if liked:
            self._like_btn.add_css_class("like-btn-active")
        else:
            self._like_btn.remove_css_class("like-btn-active")
        self._like_btn.handler_unblock(self._like_handler_id)

    def _update_volume_icon(self, vol: float) -> None:
        if vol <= 0.01:
            ico = "audio-volume-muted-symbolic"
        elif vol < 0.35:
            ico = "audio-volume-low-symbolic"
        elif vol < 0.72:
            ico = "audio-volume-medium-symbolic"
        else:
            ico = "audio-volume-high-symbolic"
        self._vol_btn.set_icon_name(ico)

    def _on_volume_changed(self, _player: PlayerEngine, vol: float) -> None:
        self._vol_scale.handler_block(self._vol_handler_id)
        self._vol_scale.set_value(vol)
        self._vol_scale.handler_unblock(self._vol_handler_id)
        self._update_volume_icon(vol)

    def _on_playback_options_changed(self, *_args: Any) -> None:
        shuf = self._player.shuffle
        self._shuffle_btn.handler_block(self._shuffle_handler_id)
        self._shuffle_btn.set_active(shuf)
        self._shuffle_btn.handler_unblock(self._shuffle_handler_id)
        if shuf:
            self._shuffle_btn.add_css_class("active-toggle")
        else:
            self._shuffle_btn.remove_css_class("active-toggle")

        mode = self._player.repeat
        if mode == RepeatMode.OFF:
            self._repeat_btn.set_icon_name("media-playlist-repeat-symbolic")
            self._repeat_btn.set_tooltip_text("Herhalen: Uit")
            self._repeat_btn.remove_css_class("active-toggle")
        elif mode == RepeatMode.ALL:
            self._repeat_btn.set_icon_name("media-playlist-repeat-symbolic")
            self._repeat_btn.set_tooltip_text("Herhalen: Wachtrij")
            self._repeat_btn.add_css_class("active-toggle")
        else:
            self._repeat_btn.set_icon_name("media-playlist-repeat-song-symbolic")
            self._repeat_btn.set_tooltip_text("Herhalen: Dit nummer")
            self._repeat_btn.add_css_class("active-toggle")

    def _on_track_changed(self, *_args: Any) -> None:
        track = self._player.current_track
        if not track:
            return
        vid = track.get("videoId", "")
        self._current_video_id = vid
        self._current_knowledge = None

        self._title_lbl.set_label(track.get("title", "Onbekend nummer"))
        self._artist_lbl.set_label(track.get("artist_text", "Onbekende artiest"))
        alb = track.get("album_name", "")
        if alb:
            self._album_lbl.set_label(alb)
            self._album_btn.set_visible(True)
        else:
            self._album_btn.set_visible(False)

        self._set_like_state_silent(track.get("likeStatus") == "LIKE")

        art_url = track.get("thumbnail_hd") or track.get("thumbnail") or ""
        if art_url:

            def _set_art(tex: Gdk.Texture | None) -> None:
                if tex and vid == self._current_video_id:
                    self._art_pic.set_paintable(tex)
                    if not self._player.video_mode:
                        self._media_stack.set_visible_child_name("art")

            self._image_cache.load_async(art_url, _set_art)
        else:
            # Don't keep showing the previous track's cover
            self._art_pic.set_paintable(None)

        if self._player.video_mode:
            self._media_stack.set_visible_child_name("video")

        self._load_knowledge_async(track)
        self._load_lyrics_async(track)

    def _on_state_changed(self, _player: PlayerEngine, playing: bool) -> None:
        self._play_btn.set_icon_name(
            "media-playback-pause-symbolic" if playing else "media-playback-start-symbolic"
        )
        if self._player.current_stream is not None:
            self._spinner.set_visible(False)
            self._spinner.stop()

    def _on_buffering_changed(self, _player: PlayerEngine, buffering: bool) -> None:
        self._spinner.set_visible(buffering)
        if buffering:
            self._spinner.start()
        else:
            self._spinner.stop()

    def _on_video_mode_changed(self, _player: PlayerEngine, enabled: bool) -> None:
        self._video_toggle.handler_block(self._video_toggle_handler)
        self._video_toggle.set_active(enabled)
        self._video_toggle.handler_unblock(self._video_toggle_handler)
        if enabled:
            self._media_stack.set_visible_child_name("video")
        elif self._player.current_track:
            self._media_stack.set_visible_child_name("art")

    def _on_stream_info_changed(self, *_args: Any) -> None:
        st = self._player.current_stream
        if not st:
            self._stream_badge.set_visible(False)
            return
        parts = []
        if st.is_video and st.resolution:
            parts.append(f"VIDEO {st.resolution}")
        else:
            parts.append("AUDIO")
        if st.bitrate_kbps:
            parts.append(f"{st.bitrate_kbps} kbps")
        self._stream_badge.set_label(" • ".join(parts))
        self._stream_badge.set_visible(True)

    def _on_position_updated(self, _player: PlayerEngine, pos: float, dur: float) -> None:
        if not self._seeking:
            if dur > 0:
                self._seek_adj.set_upper(dur)
                self._seek_adj.set_value(min(pos, dur))
            self._elapsed_lbl.set_label(format_time(pos))
        self._total_lbl.set_label(format_time(dur))
        self._sync_lyrics_to_position(pos)

    def _on_queue_changed(self, *_args: Any) -> None:
        self._refresh_queue()

    # --- Control Callbacks ---

    def _on_seek_pressed(self, *_args: Any) -> None:
        self._seeking = True

    def _on_seek_released(self, *_args: Any) -> None:
        if not self._seeking:
            return
        self._seeking = False
        if self._seek_debounce_id:
            with contextlib.suppress(Exception):
                GLib.source_remove(self._seek_debounce_id)
            self._seek_debounce_id = 0
        target = self._pending_seek_val if self._pending_seek_val is not None else self._seek_adj.get_value()
        self._pending_seek_val = None
        self._player.seek(target)

    def _on_seek_change_value(self, _scale: Gtk.Scale, _scroll: Any, value: float) -> bool:
        clamped = max(0.0, min(value, self._seek_adj.get_upper()))
        self._elapsed_lbl.set_label(format_time(clamped))
        self._pending_seek_val = clamped
        if not self._seeking:
            # Keyboard arrow / scroll-wheel seek: debounce slightly so rapid key repeats stay smooth
            if self._seek_debounce_id:
                with contextlib.suppress(Exception):
                    GLib.source_remove(self._seek_debounce_id)
            self._seek_debounce_id = GLib.timeout_add(120, self._commit_debounced_seek, clamped)
        return False

    def _commit_debounced_seek(self, target: float) -> bool:
        self._seek_debounce_id = 0
        self._pending_seek_val = None
        self._player.seek(target)
        return False

    def _on_shuffle_toggled(self, btn: Gtk.ToggleButton) -> None:
        self._player.set_shuffle(btn.get_active())

    def _on_repeat_clicked(self, _btn: Gtk.Button) -> None:
        self._player.cycle_repeat()

    def _on_video_toggled(self, btn: Gtk.ToggleButton) -> None:
        self._player.set_video_mode(btn.get_active())

    def _on_like_toggled(self, btn: Gtk.ToggleButton) -> None:
        track = self._player.current_track
        if not track:
            self._set_like_state_silent(False)
            return
        if not self._ytm.is_authenticated:
            self._on_notify("Log in met je YouTube-profiel om nummers te liken.")
            self._set_like_state_silent(False)
            return
        liked = btn.get_active()
        self._set_like_state_silent(liked)
        rating = "LIKE" if liked else "INDIFFERENT"
        vid = track["videoId"]

        def _worker() -> None:
            ok = self._ytm.rate_song(vid, rating)

            def _finish() -> bool:
                if ok:
                    if vid == self._current_video_id:
                        self._player.set_current_like_status(rating)
                    self._on_notify("Toegevoegd aan Leuk gevonden!" if liked else "Like verwijderd.")
                else:
                    if vid == self._current_video_id:
                        self._set_like_state_silent(not liked)
                    self._on_notify("Kon like niet opslaan (mogelijk is je sessie verlopen).")
                return False

            GLib.idle_add(_finish)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_artist_clicked(self, *_args: Any) -> None:
        aid = ""
        aname = ""
        if self._current_knowledge and self._current_knowledge.artist_id:
            aid = self._current_knowledge.artist_id
            aname = self._current_knowledge.artist_name
        elif self._player.current_track and self._player.current_track.get("artists"):
            a0 = self._player.current_track["artists"][0]
            aid = a0.get("id", "")
            aname = a0.get("name", "")
        if aid:
            self._on_open_artist(aid, aname)

    def _on_album_clicked(self, *_args: Any) -> None:
        albid = ""
        albname = ""
        if self._current_knowledge and self._current_knowledge.album_id:
            albid = self._current_knowledge.album_id
            albname = self._current_knowledge.album_title
        elif self._player.current_track:
            albid = self._player.current_track.get("album_id", "")
            albname = self._player.current_track.get("album_name", "")
        if albid:
            self._on_open_album(albid, albname)

    # --- Educational Knowledge Cards ("Info & Leer") ---

    def _clear_box(self, box: Gtk.Box) -> None:
        child = box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            box.remove(child)
            child = nxt

    def _render_empty_info(self) -> None:
        self._clear_box(self._info_box)
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.add_css_class("glass-card-subtle")
        h = Gtk.Label(label="LEER OVER JE MUZIEK", xalign=0.0)
        h.add_css_class("learn-heading")
        body = Gtk.Label(
            label="Zodra je een nummer afspeelt, verschijnen hier automatisch achtergrondverhalen over het nummer, biografie & weetjes over de artiest, albumdetails en vergelijkbare artiesten.",
            xalign=0.0,
            wrap=True,
        )
        body.add_css_class("learn-body")
        card.append(h)
        card.append(body)
        self._info_box.append(card)

    def _load_knowledge_async(self, track: dict[str, Any]) -> None:
        vid = track.get("videoId", "")
        self._clear_box(self._info_box)
        loading = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, halign=Gtk.Align.CENTER)
        loading.set_margin_top(20)
        sp = Gtk.Spinner()
        sp.start()
        loading.append(sp)
        loading.append(Gtk.Label(label="Muziekinformatie laden…"))
        self._info_box.append(loading)

        def _worker() -> None:
            k = self._knowledge_service.get_knowledge(track)

            def _apply() -> bool:
                if vid != self._current_video_id:
                    return False
                self._current_knowledge = k
                if k.album_title and not self._album_btn.get_visible():
                    self._album_lbl.set_label(k.album_title)
                    self._album_btn.set_visible(True)
                self._render_knowledge(k)
                return False

            GLib.idle_add(_apply)

        threading.Thread(target=_worker, daemon=True).start()

    def _render_knowledge(self, k: TrackKnowledge) -> None:
        self._clear_box(self._info_box)

        # 1. Track Fact Card
        t_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        t_card.add_css_class("glass-card-subtle")
        t_head = Gtk.Label(label="OVER DIT NUMMER", xalign=0.0)
        t_head.add_css_class("learn-heading")
        t_card.append(t_head)

        tags_box = Gtk.FlowBox()
        tags_box.set_selection_mode(Gtk.SelectionMode.NONE)
        tags_box.set_column_spacing(6)
        tags_box.set_row_spacing(6)
        tag_items: list[tuple[str, str]] = []
        if k.track_year:
            tag_items.append(("x-office-calendar-symbolic", k.track_year))
        if k.track_views:
            tag_items.append(("media-playback-start-symbolic", k.track_views))
        if k.track_category:
            tag_items.append(("audio-x-generic-symbolic", k.track_category))
        st = self._player.current_stream
        if st and st.codec:
            tag_items.append(("audio-volume-high-symbolic", st.codec))
        for icon_name, text in tag_items:
            tags_box.append(make_icon_tag(icon_name, text))
        if tag_items:
            t_card.append(tags_box)

        if k.track_wiki_summary:
            tw = Gtk.Label(label=k.track_wiki_summary, xalign=0.0, wrap=True)
            tw.add_css_class("learn-body")
            tw.set_selectable(True)
            t_card.append(tw)

        self._info_box.append(t_card)

        # 2. Artist Bio & Discovery Card
        if k.artist_name:
            a_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            a_card.add_css_class("glass-card-subtle")

            a_top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            if k.artist_avatar:
                a_top.append(
                    make_async_picture(
                        self._image_cache, k.artist_avatar, 44, 44, css_class="rounded-avatar"
                    )
                )
            a_meta = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER)
            a_meta.set_hexpand(True)
            ah = Gtk.Label(label="ARTIEST", xalign=0.0)
            ah.add_css_class("learn-heading")
            an = Gtk.Label(label=k.artist_name, xalign=0.0)
            an.add_css_class("card-title")
            an.set_ellipsize(Pango.EllipsizeMode.END)
            a_meta.append(ah)
            a_meta.append(an)
            sub_info = " • ".join(
                p for p in [k.artist_wiki_desc, f"{k.artist_subscribers} abonnees" if k.artist_subscribers else ""] if p
            )
            if sub_info:
                asub = Gtk.Label(label=sub_info, xalign=0.0, wrap=True)
                asub.add_css_class("card-subtitle")
                a_meta.append(asub)
            a_top.append(a_meta)

            if k.artist_id:
                open_art_btn = Gtk.Button.new_from_icon_name("go-next-symbolic")
                open_art_btn.set_tooltip_text("Open artiestpagina")
                open_art_btn.add_css_class("flat")
                open_art_btn.add_css_class("control-icon-btn")
                open_art_btn.set_valign(Gtk.Align.CENTER)
                open_art_btn.connect("clicked", lambda *_: self._on_open_artist(k.artist_id, k.artist_name))
                a_top.append(open_art_btn)
            a_card.append(a_top)

            bio_text = k.artist_wiki_summary or k.artist_bio
            if bio_text:
                bio_lbl = Gtk.Label(label=bio_text, xalign=0.0, wrap=True)
                bio_lbl.add_css_class("learn-body")
                bio_lbl.set_selectable(True)
                a_card.append(bio_lbl)

            if k.related_artists:
                rel_h = Gtk.Label(label="VERGELIJKBARE ARTIESTEN", xalign=0.0)
                rel_h.add_css_class("learn-heading")
                rel_h.set_margin_top(4)
                a_card.append(rel_h)

                rel_flow = Gtk.FlowBox()
                rel_flow.set_selection_mode(Gtk.SelectionMode.NONE)
                rel_flow.set_column_spacing(6)
                rel_flow.set_row_spacing(6)
                for ra in k.related_artists[:6]:
                    rname = ra.get("title") or ra.get("artist") or ""
                    rid = ra.get("browseId") or ""
                    if rname and rid:
                        rb = Gtk.Button(label=rname)
                        rb.add_css_class("mini-pill-toggle")
                        rb.connect("clicked", lambda _b, i=rid, n=rname: self._on_open_artist(i, n))
                        rel_flow.append(rb)
                a_card.append(rel_flow)

            self._info_box.append(a_card)

        # 3. Album Insight & Mini-Tracklist Card
        if k.album_title:
            al_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            al_card.add_css_class("glass-card-subtle")

            al_top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            if k.album_cover:
                al_top.append(
                    make_async_picture(
                        self._image_cache, k.album_cover, 48, 48, css_class="rounded-art-sm"
                    )
                )
            al_meta = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER)
            al_meta.set_hexpand(True)
            al_h = Gtk.Label(label="ALBUM", xalign=0.0)
            al_h.add_css_class("learn-heading")
            al_t = Gtk.Label(label=k.album_title, xalign=0.0)
            al_t.add_css_class("card-title")
            al_t.set_ellipsize(Pango.EllipsizeMode.END)
            al_meta.append(al_h)
            al_meta.append(al_t)
            meta_bits = [
                p for p in [k.album_type, k.album_year, f"{k.album_track_count} nummers" if k.album_track_count else ""] if p
            ]
            if meta_bits:
                al_s = Gtk.Label(label=" • ".join(meta_bits), xalign=0.0)
                al_s.add_css_class("card-subtitle")
                al_meta.append(al_s)
            al_top.append(al_meta)

            if k.album_id:
                open_alb_btn = Gtk.Button.new_from_icon_name("go-next-symbolic")
                open_alb_btn.set_tooltip_text("Open album")
                open_alb_btn.add_css_class("flat")
                open_alb_btn.add_css_class("control-icon-btn")
                open_alb_btn.set_valign(Gtk.Align.CENTER)
                open_alb_btn.connect("clicked", lambda *_: self._on_open_album(k.album_id, k.album_title))
                al_top.append(open_alb_btn)
            al_card.append(al_top)

            alb_desc = k.album_wiki_summary or k.album_description
            if alb_desc:
                ad = Gtk.Label(label=alb_desc, xalign=0.0, wrap=True)
                ad.add_css_class("learn-body")
                al_card.append(ad)

            if k.album_tracks:
                tl_h = Gtk.Label(label="OP DIT ALBUM", xalign=0.0)
                tl_h.add_css_class("learn-heading")
                tl_h.set_margin_top(4)
                al_card.append(tl_h)
                for idx, tr in enumerate(k.album_tracks[:6], start=1):
                    is_cur = tr.get("videoId") == k.video_id
                    row = TrackRow(
                        tr,
                        self._image_cache,
                        on_play=lambda _t, tracks=k.album_tracks, i=idx - 1: self._player.play_queue(tracks, i),
                        index_num=idx,
                        show_art=False,
                        is_active=is_cur,
                    )
                    al_card.append(row)

            self._info_box.append(al_card)

    # --- Compact Synced Lyrics ---

    def _render_empty_lyrics(self) -> None:
        self._clear_box(self._lyrics_box)
        lbl = Gtk.Label(
            label="Speel een nummer af om gesynchroniseerde songteksten te zien.",
            wrap=True,
            xalign=0.5,
        )
        lbl.add_css_class("card-subtitle")
        lbl.set_margin_top(24)
        self._lyrics_box.append(lbl)

    def _load_lyrics_async(self, track: dict[str, Any]) -> None:
        vid = track.get("videoId", "")
        self._lyric_widgets = []
        self._active_lyric_idx = -1
        self._clear_box(self._lyrics_box)
        sp = Gtk.Spinner()
        sp.start()
        sp.set_margin_top(20)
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
                self._current_lyrics = res
                self._render_lyrics(res)
                return False

            GLib.idle_add(_apply)

        threading.Thread(target=_worker, daemon=True).start()

    def _render_lyrics(self, res: LyricsResult) -> None:
        self._clear_box(self._lyrics_box)
        self._lyric_widgets = []
        self._active_lyric_idx = -1

        if res.source:
            src_lbl = Gtk.Label(label=f"Bron: {res.source}", xalign=0.0)
            src_lbl.add_css_class("learn-heading")
            src_lbl.set_margin_bottom(6)
            self._lyrics_box.append(src_lbl)

        if res.synced and res.lines:
            for line in res.lines:
                btn = Gtk.Button()
                btn.add_css_class("lyric-btn")
                lbl = Gtk.Label(label=line.text, xalign=0.0, wrap=True)
                lbl.add_css_class("lyric-line-dim")
                btn.set_child(lbl)
                btn.connect("clicked", lambda _b, t=line.time_sec: self._player.seek(t))
                self._lyrics_box.append(btn)
                self._lyric_widgets.append((line.time_sec, btn, lbl))
            self._sync_lyrics_to_position(self._player.position)
        elif res.plain_text:
            lbl = Gtk.Label(label=res.plain_text, xalign=0.0, wrap=True)
            lbl.add_css_class("learn-body")
            lbl.set_selectable(True)
            self._lyrics_box.append(lbl)
        else:
            lbl = Gtk.Label(label="Geen songtekst gevonden voor dit nummer.", wrap=True, xalign=0.5)
            lbl.add_css_class("card-subtitle")
            lbl.set_margin_top(24)
            self._lyrics_box.append(lbl)

    def _sync_lyrics_to_position(self, pos: float) -> None:
        if not self._lyric_widgets:
            return
        idx = 0
        for i, (t, _btn, _lbl) in enumerate(self._lyric_widgets):
            if pos + 0.15 >= t:
                idx = i
            else:
                break
        if idx == self._active_lyric_idx:
            return
        if 0 <= self._active_lyric_idx < len(self._lyric_widgets):
            _, _, old_lbl = self._lyric_widgets[self._active_lyric_idx]
            old_lbl.remove_css_class("lyric-line-active")
            old_lbl.add_css_class("lyric-line-dim")
        self._active_lyric_idx = idx
        if 0 <= idx < len(self._lyric_widgets):
            _, btn, new_lbl = self._lyric_widgets[idx]
            new_lbl.remove_css_class("lyric-line-dim")
            new_lbl.add_css_class("lyric-line-active")
            if self._body_stack.get_visible_child_name() == "lyrics":
                vadj = self._lyrics_scroll.get_vadjustment()
                ok, pt = btn.compute_point(self._lyrics_box, Graphene.Point.zero())
                if ok and pt.y >= 0 and vadj.get_page_size() > 0:
                    target = max(0.0, pt.y - vadj.get_page_size() * 0.35)
                    vadj.set_value(min(target, max(0.0, vadj.get_upper() - vadj.get_page_size())))

    # --- Queue View ---

    def _refresh_queue(self) -> None:
        self._clear_box(self._queue_box)
        q = self._player.queue
        if not q:
            lbl = Gtk.Label(label="Je wachtrij is leeg.", xalign=0.5)
            lbl.add_css_class("card-subtitle")
            lbl.set_margin_top(24)
            self._queue_box.append(lbl)
            return
        cur_idx = self._player.current_index
        for i, tr in enumerate(q):
            is_cur = i == cur_idx
            row = TrackRow(
                tr,
                self._image_cache,
                on_play=lambda _t, idx=i: self._player.play_index(idx),
                on_remove=(lambda idx=i: self._player.remove_from_queue(idx)) if not is_cur else None,
                show_art=True,
                is_active=is_cur,
            )
            self._queue_box.append(row)
