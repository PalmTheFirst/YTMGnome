"""Native GNOME Shell MPRIS2 integration using GLib/Gio GDBus (Flatpak-safe, zero external deps)."""

from __future__ import annotations

import contextlib
import re
from typing import Any, cast

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

from ytmgnome.services.player import PlayerEngine, RepeatMode

MPRIS_OBJECT_PATH = "/org/mpris/MediaPlayer2"
MPRIS_IFACE = "org.mpris.MediaPlayer2"
MPRIS_PLAYER_IFACE = "org.mpris.MediaPlayer2.Player"
MPRIS_BUS_NAME = "org.mpris.MediaPlayer2.ytmgnome"

MPRIS_INTROSPECTION_XML = """
<node>
  <interface name="org.mpris.MediaPlayer2">
    <method name="Raise"/>
    <method name="Quit"/>
    <property name="CanQuit" type="b" access="read"/>
    <property name="CanRaise" type="b" access="read"/>
    <property name="HasTrackList" type="b" access="read"/>
    <property name="Identity" type="s" access="read"/>
    <property name="DesktopEntry" type="s" access="read"/>
    <property name="SupportedUriSchemes" type="as" access="read"/>
    <property name="SupportedMimeTypes" type="as" access="read"/>
  </interface>
  <interface name="org.mpris.MediaPlayer2.Player">
    <method name="Next"/>
    <method name="Previous"/>
    <method name="Pause"/>
    <method name="PlayPause"/>
    <method name="Stop"/>
    <method name="Play"/>
    <method name="Seek">
      <arg direction="in" name="Offset" type="x"/>
    </method>
    <method name="SetPosition">
      <arg direction="in" name="TrackId" type="o"/>
      <arg direction="in" name="Position" type="x"/>
    </method>
    <signal name="Seeked">
      <arg name="Position" type="x"/>
    </signal>
    <property name="PlaybackStatus" type="s" access="read"/>
    <property name="LoopStatus" type="s" access="readwrite"/>
    <property name="Rate" type="d" access="readwrite"/>
    <property name="Shuffle" type="b" access="readwrite"/>
    <property name="Metadata" type="a{sv}" access="read"/>
    <property name="Volume" type="d" access="readwrite"/>
    <property name="Position" type="x" access="read"/>
    <property name="MinimumRate" type="d" access="read"/>
    <property name="MaximumRate" type="d" access="read"/>
    <property name="CanGoNext" type="b" access="read"/>
    <property name="CanGoPrevious" type="b" access="read"/>
    <property name="CanPlay" type="b" access="read"/>
    <property name="CanPause" type="b" access="read"/>
    <property name="CanSeek" type="b" access="read"/>
    <property name="CanControl" type="b" access="read"/>
  </interface>
</node>
"""


def _repeat_to_loop_status(repeat: str) -> str:
    if repeat == RepeatMode.ONE:
        return "Track"
    if repeat == RepeatMode.ALL:
        return "Playlist"
    return "None"


def _loop_status_to_repeat(status: str) -> str:
    if status == "Track":
        return RepeatMode.ONE
    if status == "Playlist":
        return RepeatMode.ALL
    return RepeatMode.OFF


class MPRISService:
    """Exposes YTMGnome controls & metadata to GNOME Shell via pure Gio.DBus."""

    def __init__(self, player: PlayerEngine, raise_cb: Any = None, quit_cb: Any = None) -> None:
        self._player = player
        self._raise_cb = raise_cb
        self._quit_cb = quit_cb
        self._conn: Gio.DBusConnection | None = None
        self._reg_ids: list[int] = []
        self._node_info = Gio.DBusNodeInfo.new_for_xml(MPRIS_INTROSPECTION_XML)

        self._owner_id = Gio.bus_own_name(
            Gio.BusType.SESSION,
            MPRIS_BUS_NAME,
            Gio.BusNameOwnerFlags.NONE,
            self._on_bus_acquired,
            None,
            None,
        )

        player.connect("track-changed", lambda *_: self._emit_changed(["Metadata", "PlaybackStatus"]))
        player.connect("stream-info-changed", lambda *_: self._emit_changed(["Metadata"]))
        player.connect("state-changed", lambda *_: self._emit_changed(["PlaybackStatus"]))
        player.connect("playback-options-changed", lambda *_: self._emit_changed(["Shuffle", "LoopStatus"]))
        player.connect("volume-changed", lambda *_: self._emit_changed(["Volume"]))
        player.connect("seeked", self._on_player_seeked)

    def shutdown(self) -> None:
        if self._conn is not None:
            for rid in self._reg_ids:
                with contextlib.suppress(Exception):
                    self._conn.unregister_object(rid)
            self._reg_ids.clear()
        if self._owner_id:
            with contextlib.suppress(Exception):
                Gio.bus_unown_name(self._owner_id)
            self._owner_id = 0

    def _on_bus_acquired(self, conn: Gio.DBusConnection, _name: str) -> None:
        self._conn = conn
        for iface in self._node_info.interfaces:
            rid = conn.register_object(
                MPRIS_OBJECT_PATH,
                iface,
                self._on_method_call,
                cast(Any, self._on_get_property),
                self._on_set_property,
            )
            self._reg_ids.append(rid)

    def _playback_status(self) -> str:
        if not self._player.current_track:
            return "Stopped"
        return "Playing" if self._player.is_playing else "Paused"

    def _current_track_id(self) -> str:
        track = self._player.current_track or {}
        raw_vid = str(track.get("videoId") or "none")
        vid = re.sub(r"[^A-Za-z0-9_]", "_", raw_vid) or "none"
        return f"/nl/ytmgnome/track/{vid}"

    def _on_player_seeked(self, _player: PlayerEngine, position: float) -> None:
        """Emit MPRIS Seeked so GNOME Shell's position slider stays in sync after seeks."""
        if self._conn is None:
            return
        with contextlib.suppress(Exception):
            self._conn.emit_signal(
                None,
                MPRIS_OBJECT_PATH,
                MPRIS_PLAYER_IFACE,
                "Seeked",
                GLib.Variant("(x)", (int(position * 1_000_000),)),
            )

    def _metadata_variant(self) -> GLib.Variant:
        track = self._player.current_track
        if not track:
            return GLib.Variant("a{sv}", {})
        artists = [
            str(a["name"])
            for a in (track.get("artists") or [{"name": track.get("artist_text", "")}])
            if isinstance(a, dict) and a.get("name")
        ]
        dur_sec = max(float(self._player.duration or 0.0), float(track.get("duration_seconds") or 0.0))
        meta: dict[str, GLib.Variant] = {
            "mpris:trackid": GLib.Variant("o", self._current_track_id()),
            "xesam:title": GLib.Variant("s", str(track.get("title") or "Onbekend")),
            "xesam:artist": GLib.Variant("as", artists or ["Onbekende artiest"]),
            "xesam:album": GLib.Variant("s", str(track.get("album_name") or "")),
            "mpris:length": GLib.Variant("x", int(dur_sec * 1_000_000)),
        }
        art = track.get("thumbnail_hd") or track.get("thumbnail")
        if art:
            meta["mpris:artUrl"] = GLib.Variant("s", str(art))
        return GLib.Variant("a{sv}", meta)

    def _emit_changed(self, keys: list[str]) -> None:
        if self._conn is None:
            return
        changed: dict[str, GLib.Variant] = {}
        for k in keys:
            v = self._get_player_prop(k)
            if v is not None:
                changed[k] = v
        with contextlib.suppress(Exception):
            self._conn.emit_signal(
                None,
                MPRIS_OBJECT_PATH,
                "org.freedesktop.DBus.Properties",
                "PropertiesChanged",
                GLib.Variant("(sa{sv}as)", (MPRIS_PLAYER_IFACE, changed, [])),
            )

    def _on_method_call(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        _path: str,
        iface: str,
        method: str,
        params: GLib.Variant,
        invocation: Gio.DBusMethodInvocation,
    ) -> None:
        if iface == MPRIS_IFACE:
            if method == "Raise" and self._raise_cb:
                self._raise_cb()
            elif method == "Quit" and self._quit_cb:
                self._quit_cb()
        elif iface == MPRIS_PLAYER_IFACE:
            if method == "Next":
                self._player.next_track()
            elif method == "Previous":
                self._player.previous_track()
            elif method == "Pause":
                self._player.pause()
            elif method == "PlayPause":
                self._player.toggle_play_pause()
            elif method == "Stop":
                self._player.stop()
            elif method == "Play":
                self._player.play()
            elif method == "Seek":
                offset_us = params.unpack()[0]
                self._player.seek(self._player.position + offset_us / 1_000_000.0)
            elif method == "SetPosition":
                tid, pos_us = params.unpack()
                # Per MPRIS spec: ignore requests for a track that is no longer current
                if tid == self._current_track_id() and pos_us >= 0:
                    self._player.seek(pos_us / 1_000_000.0)
        invocation.return_value(None)

    def _get_player_prop(self, prop: str) -> GLib.Variant | None:
        mapping: dict[str, GLib.Variant] = {
            "PlaybackStatus": GLib.Variant("s", self._playback_status()),
            "LoopStatus": GLib.Variant("s", _repeat_to_loop_status(self._player.repeat)),
            "Rate": GLib.Variant("d", 1.0),
            "Shuffle": GLib.Variant("b", self._player.shuffle),
            "Metadata": self._metadata_variant(),
            "Volume": GLib.Variant("d", self._player.volume),
            "Position": GLib.Variant("x", int(self._player.position * 1_000_000)),
            "MinimumRate": GLib.Variant("d", 1.0),
            "MaximumRate": GLib.Variant("d", 1.0),
            "CanGoNext": GLib.Variant("b", True),
            "CanGoPrevious": GLib.Variant("b", True),
            "CanPlay": GLib.Variant("b", True),
            "CanPause": GLib.Variant("b", True),
            "CanSeek": GLib.Variant("b", True),
            "CanControl": GLib.Variant("b", True),
        }
        return mapping.get(prop)

    def _on_get_property(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        _path: str,
        iface: str,
        prop: str,
    ) -> GLib.Variant | None:
        if iface == MPRIS_IFACE:
            root_map: dict[str, GLib.Variant] = {
                "CanQuit": GLib.Variant("b", True),
                "CanRaise": GLib.Variant("b", True),
                "HasTrackList": GLib.Variant("b", False),
                "Identity": GLib.Variant("s", "YTMGnome"),
                "DesktopEntry": GLib.Variant("s", "nl.ytmgnome.App"),
                "SupportedUriSchemes": GLib.Variant("as", []),
                "SupportedMimeTypes": GLib.Variant("as", []),
            }
            return root_map.get(prop)
        return self._get_player_prop(prop)

    def _on_set_property(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        _path: str,
        iface: str,
        prop: str,
        value: GLib.Variant,
    ) -> bool:
        if iface != MPRIS_PLAYER_IFACE:
            return False
        if prop == "Volume":
            self._player.set_volume(float(value.unpack()))
            return True
        if prop == "Shuffle":
            self._player.set_shuffle(bool(value.unpack()))
            return True
        if prop == "LoopStatus":
            self._player.set_repeat(_loop_status_to_repeat(str(value.unpack())))
            return True
        return False
