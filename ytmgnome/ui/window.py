"""Main GNOME Libadwaita Window combining a Unified HeaderBar, Ambient Blur Canvas, Left Mini-Player Sidebar, and Right Views."""

from __future__ import annotations

from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from ytmgnome import APP_NAME
from ytmgnome.config import SettingsManager
from ytmgnome.services.image_cache import ImageCache
from ytmgnome.services.knowledge_service import KnowledgeService
from ytmgnome.services.lyrics_service import LyricsService
from ytmgnome.services.player import PlayerEngine
from ytmgnome.services.profiles import Profile, ProfileManager
from ytmgnome.services.stream_resolver import StreamResolver
from ytmgnome.services.theme_engine import DynamicThemeEngine
from ytmgnome.services.ytmusic_service import YTMusicService, normalize_track
from ytmgnome.ui.detail_view import DetailPage
from ytmgnome.ui.explore_view import ExploreView
from ytmgnome.ui.home_view import HomeView
from ytmgnome.ui.left_sidebar import LeftMiniPlayerSidebar
from ytmgnome.ui.library_view import LibraryView
from ytmgnome.ui.login_window import LoginWindow
from ytmgnome.ui.profile_dialog import ProfileManagerDialog
from ytmgnome.ui.search_view import SearchView
from ytmgnome.ui.stage_view import StageView


class MainWindow(Adw.ApplicationWindow):
    """Primary YTMGnome window with one unified GNOME shell, shared ambient blur/glow, Left Mini-Player, and Right views."""

    def __init__(
        self,
        app: Adw.Application,
        settings: SettingsManager,
        profile_manager: ProfileManager,
        ytm: YTMusicService,
        resolver: StreamResolver,
        player: PlayerEngine,
        image_cache: ImageCache,
        lyrics_service: LyricsService,
        knowledge_service: KnowledgeService,
        theme_engine: DynamicThemeEngine,
    ) -> None:
        super().__init__(application=app, title=APP_NAME)
        self._app = app
        self._settings = settings
        self._pm = profile_manager
        self._ytm = ytm
        self._resolver = resolver
        self._player = player
        self._image_cache = image_cache
        self._lyrics_service = lyrics_service
        self._knowledge_service = knowledge_service
        self._theme_engine = theme_engine
        self._blur_enabled = bool(settings.get("enable_blur_effects", True))
        self._last_backdrop_url = ""
        self._login_window: LoginWindow | None = None

        self.add_css_class("main-window")
        self.set_default_size(
            int(settings.get("window_width", 1340)),
            int(settings.get("window_height", 840)),
        )

        # Toast overlay wraps the entire window
        self._toast_overlay = Adw.ToastOverlay()
        self.set_content(self._toast_overlay)

        # Single full-window ambient canvas (Layer 0: blurred album art, Layer 1: unified radial/linear glow, Layer 2: full app shell)
        self._bg_overlay = Gtk.Overlay()
        self._toast_overlay.set_child(self._bg_overlay)

        self._window_backdrop = Gtk.Picture()
        self._window_backdrop.set_content_fit(Gtk.ContentFit.COVER)
        self._window_backdrop.set_can_shrink(True)
        self._window_backdrop.set_visible(self._blur_enabled)
        self._bg_overlay.set_child(self._window_backdrop)

        ambient_veil = Gtk.Box()
        ambient_veil.add_css_class("window-ambient-veil")
        ambient_veil.set_hexpand(True)
        ambient_veil.set_vexpand(True)
        self._bg_overlay.add_overlay(ambient_veil)

        # ONE unified ToolbarView spanning the ENTIRE window (both sidebar and main view!)
        toolbar = Adw.ToolbarView()
        toolbar.add_css_class("unified-toolbar")
        toolbar.set_hexpand(True)
        toolbar.set_vexpand(True)
        self._bg_overlay.add_overlay(toolbar)

        # Unified Top HeaderBar
        header = Adw.HeaderBar()
        header.add_css_class("unified-header")

        # Back button (automatically shown whenever a DetailPage is pushed onto NavigationView)
        self._back_btn = Gtk.Button.new_from_icon_name("go-previous-symbolic")
        self._back_btn.set_tooltip_text("Terug (Alt+Links)")
        self._back_btn.set_visible(False)
        self._back_btn.connect("clicked", lambda *_: self._nav_view.pop())
        header.pack_start(self._back_btn)

        # Toggle Left Sidebar button
        self._sidebar_btn = Gtk.ToggleButton()
        self._sidebar_btn.set_icon_name("sidebar-show-symbolic")
        self._sidebar_btn.set_tooltip_text("Toon/verberg linker Mini-Player")
        self._sidebar_btn.set_active(True)
        self._sidebar_btn.connect("toggled", lambda b: self._sidebar.set_visible(b.get_active()))
        header.pack_start(self._sidebar_btn)

        # Search toggle button
        self._search_btn = Gtk.ToggleButton()
        self._search_btn.set_icon_name("system-search-symbolic")
        self._search_btn.set_tooltip_text("Zoeken (Ctrl+F)")
        self._search_btn.connect("toggled", self._on_search_toggled)
        header.pack_start(self._search_btn)

        # Main ViewStack & ViewSwitcher centered across the entire window width
        self._view_stack = Adw.ViewStack()
        self._view_switcher = Adw.ViewSwitcher(
            stack=self._view_stack, policy=Adw.ViewSwitcherPolicy.WIDE
        )
        header.set_title_widget(self._view_switcher)

        # App menu (Refresh, Preferences, Login, Profiles)
        menu = Gio.Menu()
        menu.append("Vernieuwen", "win.refresh")
        menu.append("Voorkeuren", "win.preferences")
        menu.append("Inlogscherm openen…", "win.login")
        menu.append("Profielen & Brand Accounts", "win.profiles")
        menu_btn = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu)
        header.pack_end(menu_btn)

        # Profile Switcher Pill in HeaderBar
        self._profile_btn = Gtk.MenuButton()
        self._profile_btn.add_css_class("profile-pill")
        self._profile_btn.set_tooltip_text("Wissel van profiel / Brand Account")
        self._profile_popover = Gtk.Popover()
        self._profile_btn.set_popover(self._profile_popover)
        header.pack_end(self._profile_btn)

        toolbar.add_top_bar(header)

        # Collapsible Search Bar spanning cleanly below the unified HeaderBar
        self._search_bar = Gtk.SearchBar()
        self._search_entry = Gtk.SearchEntry()
        self._search_entry.set_placeholder_text("Zoek nummers, artiesten, albums, videoclips…")
        self._search_entry.set_size_request(460, -1)
        self._search_entry.connect("activate", self._on_search_submitted)
        self._search_bar.set_child(self._search_entry)
        self._search_bar.connect_entry(self._search_entry)
        self._search_bar.connect("notify::search-mode-enabled", self._on_search_bar_mode)
        toolbar.add_top_bar(self._search_bar)

        # Unified Horizontal Split inside the shared window shell: Left Mini-Player | Right Views
        self._paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        self._paned.set_shrink_start_child(False)
        self._paned.set_shrink_end_child(False)
        self._paned.set_resize_start_child(False)
        self._paned.set_resize_end_child(True)
        self._paned.set_position(int(settings.get("sidebar_width", 365)))
        toolbar.set_content(self._paned)

        # LEFT SIDE: Mini Player + Educational Info/Learn + Lyrics + Queue
        self._sidebar = LeftMiniPlayerSidebar(
            player=player,
            ytm=ytm,
            image_cache=image_cache,
            lyrics_service=lyrics_service,
            knowledge_service=knowledge_service,
            on_open_artist=self.open_artist,
            on_open_album=self.open_album,
            on_open_stage=self.open_stage,
            on_notify=self.show_toast,
        )
        self._paned.set_start_child(self._sidebar)

        # RIGHT SIDE: Adw.NavigationView (Home/Explore/Library/Stage/Search + Pushable Detail Pages)
        self._nav_view = Adw.NavigationView()
        self._nav_view.add_css_class("unified-nav-view")
        self._nav_view.connect("notify::visible-page", self._on_nav_page_changed)
        self._paned.set_end_child(self._nav_view)

        # Build the 4 primary tabs + Search view
        self._home_view = HomeView(
            ytm=ytm,
            player=player,
            image_cache=image_cache,
            on_activate_item=self.activate_item,
            on_notify=self.show_toast,
        )
        self._explore_view = ExploreView(
            ytm=ytm,
            player=player,
            image_cache=image_cache,
            on_activate_item=self.activate_item,
            on_open_mood=self.open_mood,
            on_notify=self.show_toast,
        )
        self._library_view = LibraryView(
            ytm=ytm,
            player=player,
            image_cache=image_cache,
            on_activate_item=self.activate_item,
            on_open_login=self.open_login_window,
            on_notify=self.show_toast,
        )
        self._stage_view = StageView(
            player=player,
            image_cache=image_cache,
            lyrics_service=lyrics_service,
        )
        self._search_view = SearchView(
            ytm=ytm,
            player=player,
            image_cache=image_cache,
            on_activate_item=self.activate_item,
            on_notify=self.show_toast,
        )

        self._view_stack.add_titled_with_icon(self._home_view, "home", "Home", "go-home-symbolic")
        self._view_stack.add_titled_with_icon(self._explore_view, "explore", "Ontdekken", "find-location-symbolic")
        self._view_stack.add_titled_with_icon(self._library_view, "library", "Bibliotheek", "folder-music-symbolic")
        self._view_stack.add_titled_with_icon(self._stage_view, "stage", "Stage", "video-display-symbolic")
        self._view_stack.add_named(self._search_view, "search")

        self._view_stack.connect("notify::visible-child-name", self._on_tab_changed)

        root_page = Adw.NavigationPage(title=APP_NAME, tag="root")
        root_page.add_css_class("unified-content-pane")
        root_page.set_child(self._view_stack)
        self._nav_view.add(root_page)

        # Window actions & shortcuts
        self._register_actions()
        self._setup_keyboard_shortcuts()

        # Connect player signals for unified blur backdrop, dynamic theme & error toasts
        player.connect("track-changed", self._on_track_changed)
        player.connect("error-occurred", lambda _p, msg: self.show_toast(msg))

        # Save window geometry on close
        self.connect("close-request", self._on_close_request)

        # Sign-in happens lazily on a worker thread; surface failures once they are known
        self._ytm.add_auth_error_listener(
            lambda msg: GLib.idle_add(self._on_background_auth_error, msg)
        )

        # Initialize active profile UI & initial Home load
        self._rebuild_profile_menu()
        self._home_view.reload()

        if self._ytm.last_auth_error:
            self.show_toast(f"Profielsessie aandacht vereist: {self._ytm.last_auth_error}")

    # --- Actions & Shortcuts ---

    def _register_actions(self) -> None:
        for name, cb in [
            ("refresh", lambda *_: self.refresh_current_view()),
            ("preferences", lambda *_: self.open_preferences()),
            ("login", lambda *_: self.open_login_window()),
            ("profiles", lambda *_: self.open_profile_manager()),
        ]:
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", cb)
            self.add_action(act)

    def _setup_keyboard_shortcuts(self) -> None:
        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key_ctrl)

    def _on_key_pressed(
        self,
        _ctrl: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        state: Gdk.ModifierType,
    ) -> bool:
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        alt = bool(state & Gdk.ModifierType.ALT_MASK)
        focus = self.get_focus()
        in_text = isinstance(focus, (Gtk.Editable, Gtk.Text, Gtk.TextView))

        if alt and keyval == Gdk.KEY_Left:
            vis = self._nav_view.get_visible_page()
            if vis is not None and vis.get_tag() != "root":
                self._nav_view.pop()
                return True
        if keyval == Gdk.KEY_Escape and not in_text and not self._search_bar.get_search_mode():
            vis = self._nav_view.get_visible_page()
            if vis is not None and vis.get_tag() != "root":
                self._nav_view.pop()
                return True
        if ctrl and keyval in (Gdk.KEY_f, Gdk.KEY_F):
            self._search_btn.set_active(True)
            self._search_entry.grab_focus()
            return True
        if ctrl and keyval in (Gdk.KEY_l, Gdk.KEY_L):
            self.open_stage("lyrics")
            return True
        if ctrl and keyval in (Gdk.KEY_v, Gdk.KEY_V) and not in_text:
            self._player.toggle_video_mode()
            return True
        if not in_text and keyval == Gdk.KEY_space:
            self._player.toggle_play_pause()
            return True
        if ctrl and keyval == Gdk.KEY_Right:
            self._player.next_track()
            return True
        if ctrl and keyval == Gdk.KEY_Left:
            self._player.previous_track()
            return True
        return False

    # --- Notifications, Unified Blur Backdrop & Dynamic Theme ---

    def show_toast(self, message: str) -> None:
        # (Named show_toast, not notify: that shadowed GObject.Object.notify().)
        toast = Adw.Toast.new(message)
        toast.set_timeout(3)
        self._toast_overlay.add_toast(toast)

    def _on_background_auth_error(self, message: str) -> bool:
        self.show_toast(f"Profiel kon niet aanmelden: {message}")
        if self._view_stack.get_visible_child_name() == "library":
            self._library_view.refresh(force=True)
        return False

    def _set_blur_enabled(self, enabled: bool) -> None:
        self._blur_enabled = enabled
        self._window_backdrop.set_visible(enabled)
        if enabled and self._last_backdrop_url and self._window_backdrop.get_paintable() is None:
            self._load_window_backdrop(self._last_backdrop_url)

    def _load_window_backdrop(self, url: str) -> None:
        if not url:
            return
        self._last_backdrop_url = url
        if self._blur_enabled:

            def _apply(tex: Gdk.Texture | None) -> None:
                if tex and url == self._last_backdrop_url:
                    self._window_backdrop.set_paintable(tex)

            self._image_cache.load_blurred_backdrop_async(
                url,
                _apply,
                radius=34,
                brightness=0.46,
            )

    def _on_track_changed(self, *_args: Any) -> None:
        track = self._player.current_track
        if not track:
            return
        art = track.get("thumbnail_hd") or track.get("thumbnail") or ""
        if art:
            self._theme_engine.update_from_url(art)
            self._load_window_backdrop(art)

    # --- Navigation & Item Activation ---

    def _on_nav_page_changed(self, nav: Adw.NavigationView, *_args: Any) -> None:
        page = nav.get_visible_page()
        is_detail = page is not None and page.get_tag() != "root"
        self._back_btn.set_visible(is_detail)

    def _on_tab_changed(self, stack: Adw.ViewStack, *_args: Any) -> None:
        vis = self._nav_view.get_visible_page()
        if vis is not None and vis.get_tag() != "root":
            self._nav_view.pop_to_tag("root")

        name = stack.get_visible_child_name()
        if name != "search" and self._search_bar.get_search_mode():
            self._search_bar.set_search_mode(False)
        if name == "explore":
            self._explore_view.ensure_loaded()
        elif name == "library":
            self._library_view.refresh()

    def _on_search_toggled(self, btn: Gtk.ToggleButton) -> None:
        active = btn.get_active()
        self._search_bar.set_search_mode(active)
        if active:
            self._search_entry.grab_focus()

    def _on_search_bar_mode(self, bar: Gtk.SearchBar, *_args: Any) -> None:
        mode = bar.get_search_mode()
        if self._search_btn.get_active() != mode:
            self._search_btn.set_active(mode)
        if not mode and self._view_stack.get_visible_child_name() == "search":
            self._view_stack.set_visible_child_name("home")

    def _on_search_submitted(self, entry: Gtk.SearchEntry) -> None:
        q = entry.get_text().strip()
        if not q:
            return
        self._nav_view.pop_to_tag("root")
        self._view_stack.set_visible_child_name("search")
        self._search_view.run_search(q)

    def open_stage(self, mode: str = "lyrics") -> None:
        self._nav_view.pop_to_tag("root")
        self._view_stack.set_visible_child_name("stage")
        self._stage_view.set_mode(mode)

    def activate_item(self, item: dict[str, Any]) -> None:
        """Smartly route any clicked Home/Explore/Search/Library item."""
        if item.get("videoId"):
            tr = normalize_track(item)
            is_vid = item.get("resultType") == "video"
            self._player.play_track(
                tr,
                start_radio=True,
                force_video_mode=True if is_vid else None,
            )
            return

        browse_id = str(item.get("browseId") or "")
        playlist_id = str(item.get("playlistId") or "")
        title = str(item.get("title") or item.get("artist") or "Details")

        if playlist_id:
            self.open_playlist(playlist_id, title)
        elif browse_id.startswith("MPRE") or item.get("resultType") == "album":
            self.open_album(browse_id, title)
        elif browse_id.startswith("VL"):
            self.open_playlist(browse_id[2:], title)
        elif browse_id.startswith("MPLA"):
            self.open_artist(browse_id[4:], title)
        elif browse_id:
            self.open_artist(browse_id, title)

    def open_artist(self, channel_id: str, name: str = "Artiest") -> None:
        page = DetailPage(
            title=name,
            ytm=self._ytm,
            player=self._player,
            image_cache=self._image_cache,
            on_activate_item=self.activate_item,
            on_notify=self.show_toast,
            blur_enabled=self._blur_enabled,
        )
        self._nav_view.push(page)
        page.load_artist(channel_id)

    def open_album(self, browse_id: str, title: str = "Album") -> None:
        page = DetailPage(
            title=title,
            ytm=self._ytm,
            player=self._player,
            image_cache=self._image_cache,
            on_activate_item=self.activate_item,
            on_notify=self.show_toast,
            blur_enabled=self._blur_enabled,
        )
        self._nav_view.push(page)
        page.load_album(browse_id)

    def open_playlist(self, playlist_id: str, title: str = "Afspeellijst") -> None:
        page = DetailPage(
            title=title,
            ytm=self._ytm,
            player=self._player,
            image_cache=self._image_cache,
            on_activate_item=self.activate_item,
            on_notify=self.show_toast,
            blur_enabled=self._blur_enabled,
        )
        self._nav_view.push(page)
        page.load_playlist(playlist_id)

    def open_mood(self, title: str, params: str) -> None:
        page = DetailPage(
            title=title,
            ytm=self._ytm,
            player=self._player,
            image_cache=self._image_cache,
            on_activate_item=self.activate_item,
            on_notify=self.show_toast,
            blur_enabled=self._blur_enabled,
        )
        self._nav_view.push(page)
        page.load_mood(title, params)

    def refresh_current_view(self) -> None:
        name = self._view_stack.get_visible_child_name()
        if name == "home":
            self._home_view.reload()
            self.show_toast("Startpagina vernieuwd")
        elif name == "explore":
            self._explore_view.reload()
            self.show_toast("Ontdekken vernieuwd")
        elif name == "library":
            self._library_view.refresh(force=True)
            self.show_toast("Bibliotheek vernieuwd")
        elif name == "search" and self._search_view.current_query:
            self._search_view.run_search(self._search_view.current_query)
            self.show_toast("Zoekresultaten vernieuwd")

    # --- Profile Switcher, Brand Accounts & Separate Native Login Window ---

    def _rebuild_profile_menu(self) -> None:
        active = self._ytm.profile

        # Update HeaderBar pill button label
        pill_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        ico = Gtk.Image.new_from_icon_name(
            "avatar-default-symbolic" if not active.is_guest else "system-users-symbolic"
        )
        if active.is_guest:
            pill_label = "Gast"
        else:
            pill_label = active.name if len(active.name) <= 16 else active.name[:15] + "…"
        lbl = Gtk.Label(label=pill_label)
        lbl.add_css_class("caption-heading")
        pill_box.append(ico)
        pill_box.append(lbl)
        self._profile_btn.set_child(pill_box)

        # Build quick-switch popover
        pop_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        pop_box.set_size_request(280, -1)
        pop_box.set_margin_top(8)
        pop_box.set_margin_bottom(8)
        pop_box.set_margin_start(8)
        pop_box.set_margin_end(8)

        head = Gtk.Label(label="PROFIEL WISSELEN", xalign=0.0)
        head.add_css_class("learn-heading")
        head.set_margin_start(6)
        pop_box.append(head)

        default_id = self._pm.get_default_profile_id()
        for prof in self._pm.list_profiles():
            b = Gtk.Button()
            b.add_css_class("flat")
            r = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            col.set_hexpand(True)
            title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
            nl = Gtk.Label(label=prof.name, xalign=0.0)
            nl.add_css_class("card-title")
            title_row.append(nl)
            if prof.id == default_id:
                star = Gtk.Image.new_from_icon_name("starred-symbolic")
                star.set_pixel_size(12)
                star.set_opacity(0.75)
                title_row.append(star)
            col.append(title_row)
            sub_txt = (
                "Brand Account"
                if prof.brand_account_id
                else (
                    "Gastmodus"
                    if prof.is_guest
                    else ("Google OAuth" if prof.auth_type == "oauth" else "YouTube Profiel")
                )
            )
            sl = Gtk.Label(label=sub_txt, xalign=0.0)
            sl.add_css_class("card-subtitle")
            col.append(sl)
            r.append(col)
            if prof.id == active.id:
                r.append(Gtk.Image.new_from_icon_name("object-select-symbolic"))
            b.set_child(r)
            b.connect(
                "clicked",
                lambda _btn, p=prof: (self._profile_popover.popdown(), self.switch_profile(p)),
            )
            pop_box.append(b)

        pop_box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))

        login_btn = Gtk.Button(label="Inloggen / Nieuw profiel toevoegen…")
        login_btn.add_css_class("flat")
        login_btn.connect(
            "clicked",
            lambda *_: (self._profile_popover.popdown(), self.open_login_window()),
        )
        pop_box.append(login_btn)

        manage_btn = Gtk.Button(label="Profielen & Brand Accounts beheren…")
        manage_btn.add_css_class("flat")
        manage_btn.connect(
            "clicked",
            lambda *_: (self._profile_popover.popdown(), self.open_profile_manager()),
        )
        pop_box.append(manage_btn)

        self._profile_popover.set_child(pop_box)

    def switch_profile(self, profile: Profile) -> None:
        ok = self._ytm.set_profile(profile)
        self._resolver.set_profile(profile if ok else None)
        self._rebuild_profile_menu()
        self._nav_view.pop_to_tag("root")
        self._home_view.reload(reset_chips=True)
        self._library_view.refresh(force=True)
        self._explore_view.reset_for_profile()
        if not ok and self._ytm.last_auth_error:
            self.show_toast(f"Profiel kon niet aanmelden: {self._ytm.last_auth_error}")

    def open_login_window(self) -> None:
        if self._login_window is not None:
            self._login_window.present()
            return

        def _on_logged_in(prof: Profile) -> None:
            self._login_window = None
            self.switch_profile(prof)
            self.show_toast(f"Ingelogd als \"{prof.name}\"!")

        win = LoginWindow(
            settings=self._settings,
            profile_manager=self._pm,
            image_cache=self._image_cache,
            on_logged_in=_on_logged_in,
            transient_for=self,
            startup_mode=False,
        )
        win.connect("close-request", lambda *_: setattr(self, "_login_window", None) or False)
        self._login_window = win
        win.present()

    def open_profile_manager(self) -> None:
        dlg = ProfileManagerDialog(
            profile_manager=self._pm,
            image_cache=self._image_cache,
            active_profile_id=self._ytm.profile.id,
            on_switch_profile=self.switch_profile,
            on_profiles_updated=self._rebuild_profile_menu,
            on_open_login=self.open_login_window,
            on_notify=self.show_toast,
        )
        dlg.present(self)

    # --- Preferences Dialog ---

    def open_preferences(self) -> None:
        dlg = Adw.PreferencesDialog(title="Voorkeuren")
        # The default height (416 px) cut the last row off and forced a scrollbar
        dlg.set_content_height(470)
        page = Adw.PreferencesPage(title="Algemeen", icon_name="preferences-system-symbolic")

        # Appearance & Blur group
        vis_grp = Adw.PreferencesGroup(title="Uiterlijk &amp; effecten")

        blur_row = Adw.SwitchRow(
            title="Blur- en glasachtergronden",
            use_markup=False,
            subtitle="Zachte Gaussian-blur van albumhoezen achter het hele venster",
            active=bool(self._settings.get("enable_blur_effects", True)),
        )
        blur_row.connect(
            "notify::active",
            lambda r, *_: (
                self._settings.set("enable_blur_effects", r.get_active()),
                self._set_blur_enabled(r.get_active()),
            ),
        )
        vis_grp.add(blur_row)

        theme_row = Adw.SwitchRow(
            title="Dynamische albumkleuren en gradiënten",
            use_markup=False,
            subtitle="Past accentkleur en achtergrondgradiënten automatisch aan op het huidige nummer",
            active=bool(self._settings.get("dynamic_theme", True)),
        )
        theme_row.connect(
            "notify::active",
            lambda r, *_: (
                self._settings.set("dynamic_theme", r.get_active()),
                self._theme_engine.set_enabled(r.get_active()),
            ),
        )
        vis_grp.add(theme_row)
        page.add(vis_grp)

        # Playback group
        play_grp = Adw.PreferencesGroup(title="Afspelen &amp; video")

        qual_opts = ["480", "720", "1080"]
        qual_row = Adw.ComboRow(
            title="Maximale videokwaliteit",
            model=Gtk.StringList.new([f"{q}p" for q in qual_opts]),
        )
        cur_q = str(self._settings.get("video_quality", "720"))
        qual_row.set_selected(qual_opts.index(cur_q) if cur_q in qual_opts else 1)
        qual_row.connect(
            "notify::selected",
            lambda r, *_: (
                self._settings.set("video_quality", qual_opts[r.get_selected()]),
                self._player.set_video_quality(qual_opts[r.get_selected()]),
            ),
        )
        play_grp.add(qual_row)

        radio_row = Adw.SwitchRow(
            title="Automatische ontdekkingsradio",
            subtitle="Vult de wachtrij automatisch aan met bijpassende muziek na een enkel nummer",
            active=bool(self._settings.get("autoplay_radio", True)),
        )
        radio_row.connect(
            "notify::active",
            lambda r, *_: (
                self._settings.set("autoplay_radio", r.get_active()),
                self._player.set_autoplay_radio(r.get_active()),
            ),
        )
        play_grp.add(radio_row)
        page.add(play_grp)

        dlg.add(page)
        dlg.present(self)

    def _on_close_request(self, *_args: Any) -> bool:
        self._settings.set("sidebar_width", self._paned.get_position())
        self._settings.set("volume", self._player.volume)
        w = self.get_width()
        h = self.get_height()
        if w > 600 and h > 400:
            self._settings.set("window_width", w)
            self._settings.set("window_height", h)
        self._player.stop()
        return False
