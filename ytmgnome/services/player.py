"""GStreamer synchronized Audio + HD Video (gtk4paintablesink) playback & queue engine."""

from __future__ import annotations

import contextlib
import random
import threading
from typing import Any, ClassVar

import gi

gi.require_version("Gst", "1.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib, GObject, Gst

from ytmgnome.services.stream_resolver import StreamInfo, StreamResolver
from ytmgnome.services.ytmusic_service import YTMusicService, normalize_track

Gst.init(None)


def _require_element(factory: str, name: str | None = None) -> Gst.Element:
    elem = Gst.ElementFactory.make(factory, name)
    if elem is None:
        raise RuntimeError(f"GStreamer plugin '{factory}' is niet beschikbaar.")
    return elem


class RepeatMode:
    OFF = "off"
    ALL = "all"
    ONE = "one"


class PlayerEngine(GObject.GObject):
    """Native GStreamer playback engine supporting both Audio-only and synchronized HD DASH Video+Audio."""

    __gsignals__: ClassVar[dict[str, Any]] = {
        "track-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "state-changed": (GObject.SignalFlags.RUN_FIRST, None, (bool,)),
        "position-updated": (GObject.SignalFlags.RUN_FIRST, None, (float, float)),
        "queue-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "video-mode-changed": (GObject.SignalFlags.RUN_FIRST, None, (bool,)),
        "stream-info-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "buffering-changed": (GObject.SignalFlags.RUN_FIRST, None, (bool,)),
        "playback-options-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "volume-changed": (GObject.SignalFlags.RUN_FIRST, None, (float,)),
        "error-occurred": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "seeked": (GObject.SignalFlags.RUN_FIRST, None, (float,)),
    }

    def __init__(
        self,
        ytm: YTMusicService,
        resolver: StreamResolver,
        initial_volume: float = 0.85,
        video_quality: str = "720",
    ) -> None:
        super().__init__()
        self._ytm = ytm
        self._resolver = resolver
        self._video_quality = video_quality

        self._queue: list[dict[str, Any]] = []
        self._current_index: int = -1
        self._current_track: dict[str, Any] | None = None
        self._current_stream: StreamInfo | None = None
        self._active_video_id: str = ""
        self._video_mode: bool = False
        self._is_playing: bool = False
        self._is_buffering: bool = False
        self._at_eos: bool = False
        self._shuffle: bool = False
        self._repeat: str = RepeatMode.OFF
        self._volume: float = max(0.0, min(1.0, initial_volume))
        self._position: float = 0.0
        self._duration: float = 0.0
        self._pending_seek: float | None = None
        self._deferred_seek_id: int = 0
        self._play_generation: int = 0
        # Bumped only when the queue is replaced, so background radio results are not
        # discarded by unrelated restarts (video toggle, stream retry) of the same track.
        self._queue_generation: int = 0
        # True while a stream URL is being resolved in the background (no sources yet).
        self._loading: bool = False
        # User intent: should playback start once the stream has been resolved?
        self._want_play: bool = True
        self._retry_count: int = 0
        self._autoplay_radio: bool = True
        # Pre-picked random successor so the shuffled "next" track can be prefetched too.
        self._shuffle_next: int | None = None
        self._prefetch_id: int = 0

        # Build ONE persistent GStreamer pipeline with permanent audio & video sink chains
        self._pipeline = Gst.Pipeline.new("ytmgnome-pipeline")
        self._active_sources: list[Gst.Element] = []

        # Permanent Audio Chain: queue -> audioconvert -> audioresample -> volume -> autoaudiosink
        self._audio_queue = _require_element("queue", "audio-queue")
        self._audio_conv = _require_element("audioconvert", "audio-conv")
        self._audio_res = _require_element("audioresample", "audio-res")
        self._vol_elem = _require_element("volume", "audio-vol")
        self._audio_sink = _require_element("autoaudiosink", "audio-sink")

        for el in (self._audio_queue, self._audio_conv, self._audio_res, self._vol_elem, self._audio_sink):
            self._pipeline.add(el)
        self._audio_queue.link(self._audio_conv)
        self._audio_conv.link(self._audio_res)
        self._audio_res.link(self._vol_elem)
        self._vol_elem.link(self._audio_sink)
        self._vol_elem.set_property("volume", self._volume)

        # Permanent Video Sink (gtk4paintablesink -> persistent Gdk.Paintable)
        self._video_sink: Gst.Element | None = Gst.ElementFactory.make("gtk4paintablesink", "gtk4-video-sink")
        self._paintable: Gdk.Paintable | None = None
        self._video_queue: Gst.Element | None = Gst.ElementFactory.make("queue", "video-queue")
        self._video_conv: Gst.Element | None = Gst.ElementFactory.make("videoconvert", "video-conv")
        self._video_chain_attached = False
        if self._video_sink is not None:
            self._paintable = self._video_sink.get_property("paintable")

        bus = self._pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect("message", self._on_bus_message)

        self._poll_id: int = GLib.timeout_add(120, self._poll_position)

    # --- Properties ---

    @property
    def paintable(self) -> Gdk.Paintable | None:
        return self._paintable

    @property
    def current_track(self) -> dict[str, Any] | None:
        return self._current_track

    @property
    def current_stream(self) -> StreamInfo | None:
        return self._current_stream

    @property
    def queue(self) -> list[dict[str, Any]]:
        return self._queue

    @property
    def current_index(self) -> int:
        return self._current_index

    @property
    def is_playing(self) -> bool:
        return self._is_playing

    @property
    def video_mode(self) -> bool:
        return self._video_mode

    @property
    def shuffle(self) -> bool:
        return self._shuffle

    @property
    def repeat(self) -> str:
        return self._repeat

    @property
    def volume(self) -> float:
        return self._volume

    @property
    def position(self) -> float:
        return self._position

    @property
    def duration(self) -> float:
        return self._duration

    def set_video_quality(self, height: str) -> None:
        self._video_quality = height

    def set_autoplay_radio(self, enabled: bool) -> None:
        self._autoplay_radio = enabled

    def set_current_like_status(self, status: str) -> None:
        if self._current_track is not None:
            self._current_track["likeStatus"] = status

    def shutdown(self) -> None:
        if self._poll_id:
            GLib.source_remove(self._poll_id)
            self._poll_id = 0
        if self._prefetch_id:
            GLib.source_remove(self._prefetch_id)
            self._prefetch_id = 0
        self._cancel_deferred_seek()
        self._clear_sources()
        with contextlib.suppress(Exception):
            bus = self._pipeline.get_bus()
            bus.remove_signal_watch()

    # --- Pipeline Source Setup ---

    def _cancel_deferred_seek(self) -> None:
        if self._deferred_seek_id:
            with contextlib.suppress(Exception):
                GLib.source_remove(self._deferred_seek_id)
            self._deferred_seek_id = 0

    def _clear_sources(self) -> None:
        self._cancel_deferred_seek()
        self._pipeline.set_state(Gst.State.NULL)
        for src in self._active_sources:
            with contextlib.suppress(Exception):
                self._pipeline.remove(src)
        self._active_sources.clear()
        self._at_eos = False

    def _ensure_video_chain(self, needed: bool) -> None:
        if self._video_sink is None or self._video_queue is None or self._video_conv is None:
            return
        if needed and not self._video_chain_attached:
            for el in (self._video_queue, self._video_conv, self._video_sink):
                self._pipeline.add(el)
            self._video_queue.link(self._video_conv)
            self._video_conv.link(self._video_sink)
            self._video_chain_attached = True
        elif not needed and self._video_chain_attached:
            for el in (self._video_queue, self._video_conv, self._video_sink):
                with contextlib.suppress(Exception):
                    self._pipeline.remove(el)
            self._video_chain_attached = False

    def _on_source_setup(self, _decodebin: Gst.Element, source: Gst.Element, headers: dict[str, str]) -> None:
        """Apply User-Agent and HTTP timeouts on souphttpsrc so YouTube CDN doesn't return 403."""
        if not headers:
            return
        ua = headers.get("User-Agent") or headers.get("user-agent")
        if ua and source.find_property("user-agent") is not None:
            with contextlib.suppress(Exception):
                source.set_property("user-agent", ua)
        if source.find_property("timeout") is not None:
            with contextlib.suppress(Exception):
                source.set_property("timeout", 20)

    def _on_decodebin_pad_added(
        self, _src: Gst.Element, pad: Gst.Pad, target_kind: str
    ) -> None:
        caps = pad.get_current_caps() or pad.query_caps(None)
        if not caps or caps.get_size() == 0:
            return
        struct = caps.get_structure(0)
        if struct is None:
            return
        name = struct.get_name()
        if name.startswith("audio/") and target_kind in ("audio", "both"):
            sink_pad = self._audio_queue.get_static_pad("sink")
            if sink_pad and not sink_pad.is_linked():
                pad.link(sink_pad)
        elif (
            name.startswith("video/")
            and target_kind in ("video", "both")
            and self._video_chain_attached
            and self._video_queue is not None
        ):
            sink_pad = self._video_queue.get_static_pad("sink")
            if sink_pad and not sink_pad.is_linked():
                pad.link(sink_pad)

    def _attach_decodebin(self, uri: str, kind: str, headers: dict[str, str]) -> None:
        src = _require_element("uridecodebin")
        src.set_property("uri", uri)
        src.connect("source-setup", self._on_source_setup, headers)
        src.connect("pad-added", self._on_decodebin_pad_added, kind)
        self._pipeline.add(src)
        self._active_sources.append(src)

    def _load_stream_into_pipeline(self, stream: StreamInfo, play: bool = True) -> None:
        self._clear_sources()
        need_video = bool(stream.video_url and self._video_sink is not None)
        self._ensure_video_chain(need_video)
        headers = stream.http_headers or {}

        if stream.video_url and stream.audio_url and need_video:
            # Dual synchronized DASH HD Video + Audio
            self._attach_decodebin(stream.video_url, "video", headers)
            self._attach_decodebin(stream.audio_url, "audio", headers)
        elif stream.video_url and need_video:
            # Single muxed progressive video+audio URL
            self._attach_decodebin(stream.video_url, "both", headers)
        else:
            # Pure audio stream
            self._attach_decodebin(stream.audio_url or stream.video_url, "audio", headers)

        self._pipeline.set_state(Gst.State.PLAYING if play else Gst.State.PAUSED)

    # --- Queue & Playback Controls ---

    def play_track(
        self,
        track: dict[str, Any],
        start_radio: bool = True,
        force_video_mode: bool | None = None,
    ) -> None:
        norm = normalize_track(track)
        if not norm.get("videoId"):
            return
        if force_video_mode is not None and self._video_mode != force_video_mode:
            self._video_mode = force_video_mode
            self.emit("video-mode-changed", force_video_mode)

        self._queue = [norm]
        self._queue_generation += 1
        self._current_index = 0
        self._retry_count = 0
        self.emit("queue-changed")
        self._start_current(seek_to=0.0)

        if start_radio and self._autoplay_radio:
            vid = norm["videoId"]
            gen = self._queue_generation
            threading.Thread(
                target=self._populate_radio_bg, args=(vid, gen), daemon=True
            ).start()

    def play_queue(
        self,
        tracks: list[dict[str, Any]],
        start_index: int = 0,
        shuffle: bool = False,
    ) -> None:
        clean = [normalize_track(t) for t in tracks if t.get("videoId")]
        if not clean:
            return
        if shuffle:
            if not self._shuffle:
                self._shuffle = True
                self.emit("playback-options-changed")
            picked = clean.pop(max(0, min(start_index, len(clean) - 1)))
            random.shuffle(clean)
            clean.insert(0, picked)
            start_index = 0
        self._queue = clean
        self._queue_generation += 1
        self._current_index = max(0, min(start_index, len(clean) - 1))
        self._retry_count = 0
        self.emit("queue-changed")
        self._start_current(seek_to=0.0)

    def play_index(self, index: int) -> None:
        if 0 <= index < len(self._queue):
            self._current_index = index
            self._retry_count = 0
            self.emit("queue-changed")
            self._start_current(seek_to=0.0)

    def add_to_queue(self, track: dict[str, Any], play_next: bool = False) -> None:
        norm = normalize_track(track)
        if not norm.get("videoId"):
            return
        if not self._queue:
            self.play_track(norm, start_radio=True)
            return
        if play_next:
            self._queue.insert(self._current_index + 1, norm)
        else:
            self._queue.append(norm)
        self.emit("queue-changed")

    def remove_from_queue(self, index: int) -> None:
        if not (0 <= index < len(self._queue)):
            return
        if index == self._current_index:
            return
        self._queue.pop(index)
        if index < self._current_index:
            self._current_index -= 1
        self.emit("queue-changed")

    def start_playlist_id(self, playlist_id: str, shuffle: bool = False) -> None:
        self._set_buffering(True)

        def _worker() -> None:
            try:
                wp = self._ytm.get_watch_playlist(
                    playlist_id=playlist_id, limit=30, shuffle=shuffle
                )
                tracks = wp.get("tracks") or []
                if not tracks:
                    pl = self._ytm.get_playlist(playlist_id, limit=40)
                    tracks = pl.get("tracks") or []
                if tracks:
                    GLib.idle_add(self.play_queue, tracks, 0, shuffle)
                else:
                    GLib.idle_add(self._set_buffering, False)
                    GLib.idle_add(self.emit, "error-occurred", "Geen nummers gevonden in afspeellijst.")
            except Exception as e:
                err_msg = str(e)
                GLib.idle_add(self._set_buffering, False)
                GLib.idle_add(self.emit, "error-occurred", f"Kon afspeellijst niet laden: {err_msg}")

        threading.Thread(target=_worker, daemon=True).start()

    def _populate_radio_bg(self, seed_video_id: str, gen: int) -> None:
        try:
            wp = self._ytm.get_watch_playlist(video_id=seed_video_id, limit=25, radio=True)
            raw_tracks = wp.get("tracks") or []
            extras: list[dict[str, Any]] = []
            seen = {seed_video_id}
            for t in raw_tracks:
                nt = normalize_track(t)
                vid = nt.get("videoId")
                if vid and vid not in seen:
                    seen.add(vid)
                    extras.append(nt)
            if extras:

                def _append() -> bool:
                    if (
                        gen == self._queue_generation
                        and self._queue
                        and self._queue[0].get("videoId") == seed_video_id
                    ):
                        was_last = self._current_index >= len(self._queue) - 1
                        existing_ids = {t.get("videoId") for t in self._queue}
                        for e in extras:
                            if e["videoId"] not in existing_ids:
                                self._queue.append(e)
                        self.emit("queue-changed")
                        if was_last and not self._loading:
                            self._schedule_prefetch(1500)
                    return False

                GLib.idle_add(_append)
        except Exception:
            pass

    @staticmethod
    def _needs_music_video_search(track: dict[str, Any], want_video: bool, force: bool) -> bool:
        # Only search for an Official Music Video when the track is audio-only (ATV / song),
        # never overwrite a track that is already a real music video!
        vtype = track.get("videoType", "")
        is_already_video = track.get("resultType", "") == "video" or vtype in (
            "MUSIC_VIDEO_TYPE_OMV",
            "MUSIC_VIDEO_TYPE_UGC",
            "MUSIC_VIDEO_TYPE_OFFICIAL_SOURCE_MUSIC",
        )
        return want_video and not is_already_video and (force or vtype == "MUSIC_VIDEO_TYPE_ATV")

    def _peek_next_index(self) -> int | None:
        n = len(self._queue)
        if n == 0 or self._repeat == RepeatMode.ONE:
            return None
        if self._shuffle and n > 1:
            nxt = self._shuffle_next
            if nxt is None or not (0 <= nxt < n) or nxt == self._current_index:
                nxt = random.choice([i for i in range(n) if i != self._current_index])
                self._shuffle_next = nxt
            return nxt
        if self._current_index + 1 < n:
            return self._current_index + 1
        if self._repeat == RepeatMode.ALL:
            return 0
        return None

    def _schedule_prefetch(self, delay_ms: int = 4000) -> None:
        """Resolve the upcoming track's stream a few seconds into playback."""
        if self._prefetch_id:
            GLib.source_remove(self._prefetch_id)
            self._prefetch_id = 0
        gen = self._play_generation

        def _run() -> bool:
            self._prefetch_id = 0
            if gen == self._play_generation:
                self._prefetch_next()
            return False

        self._prefetch_id = GLib.timeout_add(delay_ms, _run)

    def _prefetch_next(self) -> None:
        idx = self._peek_next_index()
        if idx is None or idx == self._current_index:
            return
        track = self._queue[idx]
        vid = str(track.get("videoId") or "")
        if not vid or self._needs_music_video_search(track, self._video_mode, False):
            return
        self._resolver.prefetch(vid, want_video=self._video_mode, max_height=self._video_quality)

    def _start_current(
        self,
        seek_to: float = 0.0,
        force_video_search: bool = False,
        autoplay: bool = True,
    ) -> None:
        if not (0 <= self._current_index < len(self._queue)):
            return
        track = self._queue[self._current_index]
        self._current_track = track
        self._current_stream = None
        self._position = seek_to
        self._duration = float(track.get("duration_seconds") or 0)
        self._pending_seek = seek_to if seek_to > 0.5 else None
        self._play_generation += 1
        gen = self._play_generation

        self._clear_sources()
        self._loading = True
        self._want_play = autoplay
        self._is_playing = autoplay
        self._set_buffering(True)
        self.emit("track-changed")
        self.emit("state-changed", autoplay)
        self.emit("position-updated", self._position, self._duration)

        want_video = self._video_mode
        vid = track["videoId"]
        title = track.get("title", "")
        artist = track.get("artist_text", "")
        should_find_mv = self._needs_music_video_search(track, want_video, force_video_search)

        def _worker() -> None:
            try:
                target_vid = vid
                if should_find_mv:
                    mv = self._ytm.find_music_video(title, artist, vid)
                    if mv:
                        target_vid = mv

                stream = self._resolver.resolve(
                    target_vid,
                    want_video=want_video,
                    max_height=self._video_quality,
                )

                def _apply_stream() -> bool:
                    if gen != self._play_generation:
                        return False
                    self._current_stream = stream
                    self._active_video_id = target_vid
                    if stream.duration_seconds > 0:
                        self._duration = float(stream.duration_seconds)
                    self._loading = False
                    # Respect a pause/play the user issued while the stream was resolving
                    self._load_stream_into_pipeline(stream, play=self._want_play)
                    self._is_playing = self._want_play
                    self._set_buffering(False)
                    self.emit("stream-info-changed")
                    self.emit("state-changed", self._is_playing)
                    self._schedule_prefetch()
                    return False

                GLib.idle_add(_apply_stream)
            except Exception as exc:
                err_msg = str(exc)

                def _fail() -> bool:
                    if gen != self._play_generation:
                        return False
                    self._loading = False
                    self._set_buffering(False)
                    self._is_playing = False
                    self.emit("state-changed", False)
                    self.emit("error-occurred", f"Afspelen mislukt: {err_msg}")
                    return False

                GLib.idle_add(_fail)

        threading.Thread(target=_worker, daemon=True).start()

    def toggle_play_pause(self) -> None:
        if not self._current_track:
            return
        if self._is_playing:
            self.pause()
        else:
            self.play()

    def play(self) -> None:
        if not self._current_track:
            return
        if self._loading:
            # Stream is still resolving: just record the intent instead of restarting it
            self._want_play = True
            self._is_playing = True
            self.emit("state-changed", True)
            return
        if not self._active_sources:
            self._start_current(seek_to=self._position if not self._at_eos else 0.0)
            return
        if self._at_eos:
            self._at_eos = False
            self.seek(0.0)
        self._want_play = True
        self._pipeline.set_state(Gst.State.PLAYING)
        self._is_playing = True
        self.emit("state-changed", True)

    def pause(self) -> None:
        self._want_play = False
        if self._active_sources:
            self._pipeline.set_state(Gst.State.PAUSED)
        self._is_playing = False
        self.emit("state-changed", False)

    def stop(self) -> None:
        # Invalidate any in-flight stream resolution so it cannot start playback afterwards
        self._play_generation += 1
        self._loading = False
        self._want_play = False
        self._pending_seek = None
        self._clear_sources()
        self._set_buffering(False)
        self._is_playing = False
        self._position = 0.0
        self.emit("state-changed", False)
        self.emit("position-updated", 0.0, self._duration)

    def next_track(self, from_eos: bool = False) -> None:
        if not self._queue:
            return
        if from_eos and self._repeat == RepeatMode.ONE:
            self._at_eos = False
            self.seek(0.0)
            self.play()
            return
        if self._shuffle and len(self._queue) > 1:
            nxt = self._peek_next_index()
            self._shuffle_next = None
            self._current_index = (
                nxt
                if nxt is not None
                else random.choice([i for i in range(len(self._queue)) if i != self._current_index])
            )
            self._retry_count = 0
            self.emit("queue-changed")
            self._start_current(0.0)
            return
        if self._current_index + 1 < len(self._queue):
            self._current_index += 1
            self._retry_count = 0
            self.emit("queue-changed")
            self._start_current(0.0)
        elif self._repeat == RepeatMode.ALL:
            self._current_index = 0
            self._retry_count = 0
            self.emit("queue-changed")
            self._start_current(0.0)
        else:
            self._at_eos = True
            self.pause()

    def previous_track(self) -> None:
        if not self._queue:
            return
        if self._position > 4.0:
            self.seek(0.0)
            return
        if self._current_index > 0:
            self._current_index -= 1
            self._retry_count = 0
            self.emit("queue-changed")
            self._start_current(0.0)
        else:
            self.seek(0.0)

    def seek(self, seconds: float) -> None:
        if not self._current_track or not self._active_sources:
            return
        target = max(0.0, min(seconds, self._duration if self._duration > 0 else seconds))
        ns = int(target * Gst.SECOND)
        ok = self._pipeline.seek_simple(
            Gst.Format.TIME,
            Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT,
            ns,
        )
        if ok:
            self._at_eos = False
            self._pending_seek = None
            self._position = target
            self.emit("position-updated", self._position, self._duration)
            self.emit("seeked", self._position)

    def set_volume(self, value: float) -> None:
        clamped = max(0.0, min(1.0, float(value)))
        if abs(clamped - self._volume) < 0.001:
            return
        self._volume = clamped
        self._vol_elem.set_property("volume", self._volume)
        self.emit("volume-changed", self._volume)

    def set_shuffle(self, enabled: bool) -> None:
        if self._shuffle != enabled:
            self._shuffle = enabled
            self.emit("playback-options-changed")

    def toggle_shuffle(self) -> bool:
        self.set_shuffle(not self._shuffle)
        return self._shuffle

    def set_repeat(self, mode: str) -> None:
        if mode in (RepeatMode.OFF, RepeatMode.ALL, RepeatMode.ONE) and self._repeat != mode:
            self._repeat = mode
            self.emit("playback-options-changed")

    def cycle_repeat(self) -> str:
        order = [RepeatMode.OFF, RepeatMode.ALL, RepeatMode.ONE]
        idx = (order.index(self._repeat) + 1) % len(order)
        self.set_repeat(order[idx])
        return self._repeat

    def set_video_mode(self, enabled: bool) -> None:
        if self._video_mode == enabled:
            return
        self._video_mode = enabled
        self.emit("video-mode-changed", enabled)
        if self._current_track:
            pos = self._position
            self._retry_count = 0
            # Keep the current paused/playing state when switching between audio and video
            self._start_current(
                seek_to=pos, force_video_search=enabled, autoplay=self._is_playing
            )

    def toggle_video_mode(self) -> bool:
        self.set_video_mode(not self._video_mode)
        return self._video_mode

    def _set_buffering(self, val: bool) -> None:
        if self._is_buffering != val:
            self._is_buffering = val
            self.emit("buffering-changed", val)

    # --- GStreamer Bus & Polling ---

    def _on_bus_message(self, _bus: Gst.Bus, msg: Gst.Message) -> None:
        t = msg.type
        if t == Gst.MessageType.EOS:
            self.next_track(from_eos=True)
        elif t == Gst.MessageType.ERROR:
            err, _dbg = msg.parse_error()
            # Auto-evict stale/expired CDN URL and retry once before alerting user
            if self._current_track and self._retry_count < 1:
                self._retry_count += 1
                if self._active_video_id:
                    self._resolver.invalidate(self._active_video_id)
                vid = self._current_track.get("videoId")
                if vid:
                    self._resolver.invalidate(vid)
                self._start_current(seek_to=self._position, autoplay=self._is_playing)
                return

            self._is_playing = False
            self._set_buffering(False)
            self.emit("state-changed", False)
            self.emit("error-occurred", f"GStreamer fout: {err.message}")
        elif t == Gst.MessageType.STATE_CHANGED and msg.src == self._pipeline:
            _old, new, _pending = msg.parse_state_changed()
            # Apply the pending resume-seek as soon as the pipeline has prerolled
            # (PAUSED when the stream was loaded paused, PLAYING otherwise).
            if new in (Gst.State.PAUSED, Gst.State.PLAYING) and self._pending_seek is not None:
                target = self._pending_seek
                self._pending_seek = None
                gen = self._play_generation
                self._cancel_deferred_seek()
                self._deferred_seek_id = GLib.timeout_add(
                    250, self._do_deferred_seek, target, gen
                )
        elif t == Gst.MessageType.BUFFERING:
            percent = msg.parse_buffering()
            self._set_buffering(percent < 100)

    def _do_deferred_seek(self, seconds: float, gen: int) -> bool:
        self._deferred_seek_id = 0
        if gen == self._play_generation:
            self.seek(seconds)
        return False

    def _poll_position(self) -> bool:
        if self._is_playing and self._current_track and not self._loading:
            ok_p, pos_ns = self._pipeline.query_position(Gst.Format.TIME)
            ok_d, dur_ns = self._pipeline.query_duration(Gst.Format.TIME)
            if ok_p and pos_ns >= 0:
                self._position = pos_ns / Gst.SECOND
            if ok_d and dur_ns > 0:
                self._duration = dur_ns / Gst.SECOND
            self.emit("position-updated", self._position, self._duration)
        return True
