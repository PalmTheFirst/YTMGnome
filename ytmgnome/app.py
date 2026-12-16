"""Adw.Application bootstrap for YTMGnome with dedicated startup Login Screen."""

from __future__ import annotations

import contextlib
import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, Gtk

from ytmgnome import APP_ID
from ytmgnome.config import SettingsManager
from ytmgnome.services.image_cache import ImageCache
from ytmgnome.services.knowledge_service import KnowledgeService
from ytmgnome.services.lyrics_service import LyricsService
from ytmgnome.services.player import PlayerEngine
from ytmgnome.services.profiles import Profile, ProfileManager, make_guest_profile
from ytmgnome.services.stream_resolver import StreamResolver
from ytmgnome.services.theme_engine import DynamicThemeEngine
from ytmgnome.services.ytmusic_service import YTMusicService
from ytmgnome.ui.login_window import LoginWindow
from ytmgnome.ui.window import MainWindow


class YTMGnomeApplication(Adw.Application):
    """Native GNOME YouTube Music application."""

    def __init__(self) -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.DEFAULT_FLAGS,
        )
        self._window: MainWindow | None = None
        self._login_win: LoginWindow | None = None
        self._mpris = None
        self._player: PlayerEngine | None = None
        self._resolver: StreamResolver | None = None
        self._image_cache: ImageCache | None = None
        self._settings: SettingsManager | None = None
        self._profile_manager: ProfileManager | None = None
        self._theme_engine: DynamicThemeEngine | None = None

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)

        # Rich GNOME dark aesthetic makes blur & gradient glass effects shine
        style_mgr = Adw.StyleManager.get_default()
        style_mgr.set_color_scheme(Adw.ColorScheme.FORCE_DARK)

        # Load base CSS
        css_path = Path(__file__).parent / "ui" / "styles.css"
        if css_path.exists():
            prov = Gtk.CssProvider()
            prov.load_from_path(str(css_path))
            display = Gdk.Display.get_default()
            if display:
                Gtk.StyleContext.add_provider_for_display(
                    display,
                    prov,
                    Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
                )

    def do_activate(self) -> None:
        if self._window is not None:
            self._window.present()
            return
        if self._login_win is not None:
            self._login_win.present()
            return

        self._settings = SettingsManager()
        self._profile_manager = ProfileManager(self._settings)
        self._image_cache = ImageCache()
        self._theme_engine = DynamicThemeEngine(self._image_cache)
        self._theme_engine.set_enabled(bool(self._settings.get("dynamic_theme", True)))
        self._theme_engine.register()

        default_profile = self._profile_manager.get_default_profile()
        should_show_login = (
            not self._profile_manager.has_authenticated_profiles()
            and not bool(self._settings.get("skip_startup_login", False))
        )

        if should_show_login:
            self._show_startup_login()
        else:
            self._launch_main_window(default_profile)

    def _show_startup_login(self) -> None:
        assert self._settings is not None
        assert self._profile_manager is not None
        assert self._image_cache is not None

        def _on_logged_in(profile: Profile) -> None:
            self._login_win = None
            self._launch_main_window(profile)

        def _on_guest() -> None:
            self._login_win = None
            assert self._settings is not None
            self._settings.set("skip_startup_login", True)
            self._launch_main_window(make_guest_profile())

        self._login_win = LoginWindow(
            settings=self._settings,
            profile_manager=self._profile_manager,
            image_cache=self._image_cache,
            on_logged_in=_on_logged_in,
            on_continue_guest=_on_guest,
            application=self,
            startup_mode=True,
        )
        self._login_win.present()

    def _launch_main_window(self, active_profile: Profile) -> None:
        assert self._settings is not None
        assert self._profile_manager is not None
        assert self._image_cache is not None
        assert self._theme_engine is not None

        ytm = YTMusicService(
            language=str(self._settings.get("language", "nl")),
            location=str(self._settings.get("location", "NL")),
        )
        auth_ok = ytm.set_profile(active_profile)

        self._resolver = StreamResolver()
        self._resolver.set_profile(active_profile if auth_ok else None)

        self._player = PlayerEngine(
            ytm=ytm,
            resolver=self._resolver,
            initial_volume=float(self._settings.get("volume", 0.85)),
            video_quality=str(self._settings.get("video_quality", "720")),
        )
        self._player.set_autoplay_radio(bool(self._settings.get("autoplay_radio", True)))

        lyrics_service = LyricsService(ytm)
        knowledge_service = KnowledgeService(ytm)

        self._window = MainWindow(
            app=self,
            settings=self._settings,
            profile_manager=self._profile_manager,
            ytm=ytm,
            resolver=self._resolver,
            player=self._player,
            image_cache=self._image_cache,
            lyrics_service=lyrics_service,
            knowledge_service=knowledge_service,
            theme_engine=self._theme_engine,
        )

        # Start native GNOME Shell MPRIS2 media integration
        try:
            from ytmgnome.services.mpris import MPRISService

            self._mpris = MPRISService(
                player=self._player,
                raise_cb=lambda: self._window and self._window.present(),
                quit_cb=self.quit,
            )
        except Exception:
            self._mpris = None

        self._window.present()

    def do_shutdown(self) -> None:
        if self._mpris is not None:
            with contextlib.suppress(Exception):
                self._mpris.shutdown()
            self._mpris = None
        if self._player is not None:
            with contextlib.suppress(Exception):
                self._player.shutdown()
            self._player = None
        if self._resolver is not None:
            with contextlib.suppress(Exception):
                self._resolver.shutdown()
            self._resolver = None
        if self._image_cache is not None:
            with contextlib.suppress(Exception):
                self._image_cache.shutdown()
            self._image_cache = None
        Adw.Application.do_shutdown(self)


def main(argv: list[str] | None = None) -> int:
    app = YTMGnomeApplication()
    return app.run(argv if argv is not None else sys.argv)
