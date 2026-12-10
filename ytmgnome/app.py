"""Adw.Application bootstrap for YTMGnome."""

from __future__ import annotations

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
from ytmgnome.services.profiles import ProfileManager
from ytmgnome.services.stream_resolver import StreamResolver
from ytmgnome.services.theme_engine import DynamicThemeEngine
from ytmgnome.services.ytmusic_service import YTMusicService
from ytmgnome.ui.window import MainWindow


class YTMGnomeApplication(Adw.Application):
    """Native GNOME YouTube Music application."""

    def __init__(self) -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.DEFAULT_FLAGS,
        )
        self._window: MainWindow | None = None
        self._mpris = None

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

        settings = SettingsManager()
        profile_manager = ProfileManager(settings)
        default_profile = profile_manager.get_default_profile()

        ytm = YTMusicService(
            language=str(settings.get("language", "nl")),
            location=str(settings.get("location", "NL")),
        )
        ytm.set_profile(default_profile)

        resolver = StreamResolver()
        player = PlayerEngine(
            ytm=ytm,
            resolver=resolver,
            initial_volume=float(settings.get("volume", 0.85)),
            video_quality=str(settings.get("video_quality", "720")),
        )
        player.set_autoplay_radio(bool(settings.get("autoplay_radio", True)))

        image_cache = ImageCache()
        lyrics_service = LyricsService(ytm)
        knowledge_service = KnowledgeService(ytm)
        theme_engine = DynamicThemeEngine(image_cache)
        theme_engine.set_enabled(bool(settings.get("dynamic_theme", True)))
        theme_engine.register()

        self._window = MainWindow(
            app=self,
            settings=settings,
            profile_manager=profile_manager,
            ytm=ytm,
            player=player,
            image_cache=image_cache,
            lyrics_service=lyrics_service,
            knowledge_service=knowledge_service,
            theme_engine=theme_engine,
        )

        # Start native GNOME Shell MPRIS2 media integration
        try:
            from ytmgnome.services.mpris import MPRISService

            self._mpris = MPRISService(
                player=player,
                raise_cb=lambda: self._window and self._window.present(),
                quit_cb=self.quit,
            )
        except Exception:
            self._mpris = None

        self._window.present()


def main(argv: list[str] | None = None) -> int:
    app = YTMGnomeApplication()
    return app.run(argv if argv is not None else sys.argv)
