"""GStreamer synchronized Audio + HD Video (gtk4paintablesink) playback & queue engine."""

from __future__ import annotations

import random
import threading
from typing import Any, ClassVar

import gi

gi.require_version("Gst", "1.0")
gi.require_version("Gdk", "4.0")
import contextlib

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
        "error-occurred": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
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
        self._shuffle: bool = False
        self._repeat: str = RepeatMode.OFF
        self._volume: float = max(0.0, min(1.0, initial_volume))
        self._position: float = 0.0
        self._duration: float = 0.0
        self._pending_seek: float | None = None
        self._play_generation: int = 0
        self._autoplay_radio: bool = True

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

        GLib.timeout_add(120, self._poll_position)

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

    # --- Pipeline Source Setup ---

    def _clear_sources(self) -> None:
        self._pipeline.set_state(Gst.State.NULL)
        for src in self._active_sources:
            with contextlib.suppress(Exception):
                self._pipeline.remove(src)
        self._active_sources.clear()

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

    def _attach_decodebin(self, uri: str, kind: str) -> None:
        src = _require_element("uridecodebin")
        src.set_property("uri", uri)
        src.connect("pad-added", self._on_decodebin_pad_added, kind)
        self._pipeline.add(src)
        self._active_sources.append(src)

    def _load_stream_into_pipeline(self, stream: StreamInfo) -> None:
        self._clear_sources()
        need_video = bool(stream.video_url and self._video_sink is not None)
        self._ensure_video_chain(need_video)

        if stream.video_url and stream.audio_url and need_video:
            # Dual synchronized DASH HD Video + Audio
            self._attach_decodebin(stream.video_url, "video")
            self._attach_decodebin(stream.audio_url, "audio")
        elif stream.video_url and need_video:
            # Single muxed progressive video+audio URL
            self._attach_decodebin(stream.video_url, "both")
        else:
            # Pure audio stream
            self._attach_decodebin(stream.audio_url or stream.video_url, "audio")

        self._pipeline.set_state(Gst.State.PLAYING)

    # --- Queue & Playback Controls ---

    def play_track(self, track: dict[str, Any], start_radio: bool = True) -> None:
        norm = normalize_track(track) if "artist_text" not in track else dict(track)
        if not norm.get("videoId"):
            return
        self._queue = [norm]
        self._current_index = 0
        self.emit("queue-changed")
        self._start_current(seek_to=0.0)

        if start_radio and self._autoplay_radio:
            vid = norm["videoId"]
            threading.Thread(
                target=self._populate_radio_bg, args=(vid,), daemon=True
            ).start()

    def play_queue(
        self,
        tracks: list[dict[str, Any]],
        start_index: int = 0,
        shuffle: bool = False,
    ) -> None:
        clean = [
            normalize_track(t) if "artist_text" not in t else dict(t)
            for t in tracks
            if t.get("videoId")
        ]
        if not clean:
            return
        if shuffle:
            self._shuffle = True
            picked = clean.pop(max(0, min(start_index, len(clean) - 1)))
            random.shuffle(clean)
            clean.insert(0, picked)
            start_index = 0
        self._queue = clean
        self._current_index = max(0, min(start_index, len(clean) - 1))
        self.emit("queue-changed")
        self._start_current(seek_to=0.0)

    def play_index(self, index: int) -> None:
        if 0 <= index < len(self._queue):
            self._current_index = index
            self.emit("queue-changed")
            self._start_current(seek_to=0.0)

    def add_to_queue(self, track: dict[str, Any], play_next: bool = False) -> None:
        norm = normalize_track(track) if "artist_text" not in track else dict(track)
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

    def _populate_radio_bg(self, seed_video_id: str) -> None:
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
                    if self._queue and self._queue[0].get("videoId") == seed_video_id:
                        existing_ids = {t.get("videoId") for t in self._queue}
                        for e in extras:
                            if e["videoId"] not in existing_ids:
                                self._queue.append(e)
                        self.emit("queue-changed")
                    return False

                GLib.idle_add(_append)
        except Exception:
            pass

    def _start_current(self, seek_to: float = 0.0, force_video_search: bool = False) -> None:
        if not (0 <= self._current_index < len(self._queue)):
            return
        track = self._queue[self._current_index]
        self._current_track = track
        self._position = seek_to
        self._duration = float(track.get("duration_seconds") or 0)
        self._pending_seek = seek_to if seek_to > 0.5 else None
        self._play_generation += 1
        gen = self._play_generation

        self._clear_sources()
        self._set_buffering(True)
        self.emit("track-changed")
        self.emit("position-updated", self._position, self._duration)

        want_video = self._video_mode
        vid = track["videoId"]
        title = track.get("title", "")
        artist = track.get("artist_text", "")
        vtype = track.get("videoType", "")

        def _worker() -> None:
            try:
                target_vid = vid
                if want_video and (force_video_search or vtype == "MUSIC_VIDEO_TYPE_ATV"):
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
                    self._load_stream_into_pipeline(stream)
                    self._is_playing = True
                    self._set_buffering(False)
                    self.emit("stream-info-changed")
                    self.emit("state-changed", True)
                    return False

                GLib.idle_add(_apply_stream)
            except Exception as exc:
                err_msg = str(exc)

                def _fail() -> bool:
                    if gen != self._play_generation:
                        return False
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
        self._pipeline.set_state(Gst.State.PLAYING)
        self._is_playing = True
        self.emit("state-changed", True)

    def pause(self) -> None:
        self._pipeline.set_state(Gst.State.PAUSED)
        self._is_playing = False
        self.emit("state-changed", False)

    def stop(self) -> None:
        self._clear_sources()
        self._is_playing = False
        self.emit("state-changed", False)

    def next_track(self) -> None:
        if not self._queue:
            return
        if self._repeat == RepeatMode.ONE:
            self.seek(0.0)
            self.play()
            return
        if self._shuffle and len(self._queue) > 1:
            choices = [i for i in range(len(self._queue)) if i != self._current_index]
            self._current_index = random.choice(choices)
            self.emit("queue-changed")
            self._start_current(0.0)
            return
        if self._current_index + 1 < len(self._queue):
            self._current_index += 1
            self.emit("queue-changed")
            self._start_current(0.0)
        elif self._repeat == RepeatMode.ALL:
            self._current_index = 0
            self.emit("queue-changed")
            self._start_current(0.0)
        else:
            self.pause()

    def previous_track(self) -> None:
        if not self._queue:
            return
        if self._position > 4.0:
            self.seek(0.0)
            return
        if self._current_index > 0:
            self._current_index -= 1
            self.emit("queue-changed")
            self._start_current(0.0)
        else:
            self.seek(0.0)

    def seek(self, seconds: float) -> None:
        if not self._current_track:
            return
        target = max(0.0, min(seconds, self._duration if self._duration > 0 else seconds))
        ns = int(target * Gst.SECOND)
        self._pipeline.seek_simple(
            Gst.Format.TIME,
            Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT,
            ns,
        )
        self._position = target
        self.emit("position-updated", self._position, self._duration)

    def set_volume(self, value: float) -> None:
        self._volume = max(0.0, min(1.0, float(value)))
        self._vol_elem.set_property("volume", self._volume)

    def toggle_shuffle(self) -> bool:
        self._shuffle = not self._shuffle
        return self._shuffle

    def cycle_repeat(self) -> str:
        order = [RepeatMode.OFF, RepeatMode.ALL, RepeatMode.ONE]
        idx = (order.index(self._repeat) + 1) % len(order)
        self._repeat = order[idx]
        return self._repeat

    def set_video_mode(self, enabled: bool) -> None:
        if self._video_mode == enabled:
            return
        self._video_mode = enabled
        self.emit("video-mode-changed", enabled)
        if self._current_track:
            pos = self._position
            self._start_current(seek_to=pos, force_video_search=enabled)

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
            self.next_track()
        elif t == Gst.MessageType.ERROR:
            err, _dbg = msg.parse_error()
            self._is_playing = False
            self._set_buffering(False)
            self.emit("state-changed", False)
            self.emit("error-occurred", f"GStreamer fout: {err.message}")
        elif t == Gst.MessageType.STATE_CHANGED and msg.src == self._pipeline:
            _old, new, _pending = msg.parse_state_changed()
            if new == Gst.State.PLAYING and self._pending_seek is not None:
                target = self._pending_seek
                self._pending_seek = None
                GLib.timeout_add(250, self._do_deferred_seek, target)
        elif t == Gst.MessageType.BUFFERING:
            percent = msg.parse_buffering()
            self._set_buffering(percent < 100)

    def _do_deferred_seek(self, seconds: float) -> bool:
        self.seek(seconds)
        return False

    def _poll_position(self) -> bool:
        if self._is_playing and self._current_track:
            ok_p, pos_ns = self._pipeline.query_position(Gst.Format.TIME)
            ok_d, dur_ns = self._pipeline.query_duration(Gst.Format.TIME)
            if ok_p and pos_ns >= 0:
                self._position = pos_ns / Gst.SECOND
            if ok_d and dur_ns > 0:
                self._duration = dur_ns / Gst.SECOND
            self.emit("position-updated", self._position, self._duration)
        return True
