"""Main window for Wallora — advanced wallpaper manager."""
from __future__ import annotations

import sys
import threading

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")

from pathlib import Path
from typing import Optional

from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Gtk

from wallora.adjustments import coerce
from wallora.animated import AnimatedWallpaperManager
from wallora.config import Config
from wallora.correction import CorrectionWindow
from wallora.favorites_vault import FavoritesVault
from wallora.library import Library
from wallora.login_background import clear_login_wallpaper, set_login_wallpaper
from wallora.models import WallpaperItem
from wallora.playlist import normalize_name
from wallora.processor import ImageProcessor
from wallora.slideshow import Slideshow
from wallora.utils import SUPPORTED_EXTENSIONS, format_duration
from wallora.video_sequence import collect_playlist_paths
from wallora.wallpaper_setter import WallpaperSetter


def _tapety(count: int) -> str:
    if count == 1:
        return "1 tapeta"
    if count % 10 in (2, 3, 4) and count % 100 not in (12, 13, 14):
        return f"{count} tapety"
    return f"{count} tapet"


def _short_name(name: str, limit: int = 16) -> str:
    if len(name) <= limit:
        return name
    return name[: limit - 1] + "…"


class WalloraWindow(Adw.ApplicationWindow):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.set_title("Wallora 3 — animowane tapety")
        self.set_default_size(1280, 820)

        self.connect("destroy", self._on_destroy)

        self.config = Config()
        self._login_busy = False
        self.library = Library(self.config)
        self.processor = ImageProcessor()
        self.setter = WallpaperSetter()
        self.slideshow = Slideshow(self.config)
        self.animated = AnimatedWallpaperManager()
        self.vault = FavoritesVault(self.config)
        self._prefs_win: Optional[Adw.PreferencesWindow] = None
        self._vault_folder_row: Optional[Adw.ActionRow] = None

        self._current_item: Optional[WallpaperItem] = None
        self._current_adjustments = coerce(self.config.get("adjustments", {}))
        self._current_scaling = self.config.get("default_scaling", "fit")
        self._corr: Optional[CorrectionWindow] = None
        self._corr_preview_src = 0
        self._preview_video: Optional[Gtk.Video] = None
        self._preview_media = None

        self._thumbnails: dict[str, Gtk.Picture] = {}
        self._list_rows: dict[str, Gtk.ListBoxRow] = {}
        self._ss_ui_lock = False
        self._slideshow_held = False
        self._slideshow_after_scan = False
        self._seq_poll_id = 0
        self._playlist_missing: set[str] = set()

        # Default scaling options (populated in _build_ui)
        self._scaling_options = [
            ("Wypełnij (fill)", "fill"),
            ("Dopasuj (fit)", "fit"),
            ("Dopasuj + rozmyte tło", "fit_blur"),
            ("Rozciągnij (stretch)", "stretch"),
            ("Wyśrodkuj", "center"),
            ("Wyśrodkuj + rozmyte tło", "center_blur"),
            ("Kafelkuj (tile)", "tile"),
            ("Rozciągnij na wszystkie (span)", "span"),
        ]

        self._build_ui()
        self._connect_signals()
        self._restore_state()
        self._initial_scan()

        # Start slideshow if it was enabled
        if self.config.get("slideshow.enabled"):
            GLib.idle_add(self._start_slideshow_from_config)

        # Auto-import Steam profile wallpaper currently equipped in Steam
        if self.config.get("steam.auto_import_equipped", True):
            GLib.timeout_add_seconds(2, self._schedule_auto_steam_equipped)

    def _build_ui(self):
        self.set_content(Adw.ToastOverlay())

        # Main layout using AdwToolbarView + header
        toolbar = Adw.ToolbarView()
        self.get_content().set_child(toolbar)

        # Header bar
        header = Adw.HeaderBar()
        toolbar.add_top_bar(header)

        # Left: menu + add folder
        menu_btn = Gtk.MenuButton(icon_name="open-menu-symbolic")
        menu = Gio.Menu()
        menu.append("Preferencje", "app.preferences")
        menu.append("O programie", "app.about")
        menu.append("Wyjdź", "app.quit")
        menu_btn.set_menu_model(menu)
        header.pack_end(menu_btn)

        corr_header = Gtk.Button(icon_name="color-select-symbolic")
        corr_header.set_tooltip_text("Korekcja obrazu")
        corr_header.connect("clicked", self._open_correction)
        header.pack_end(corr_header)

        add_btn = Gtk.Button(label="Dodaj folder", icon_name="folder-new-symbolic")
        add_btn.connect("clicked", self._on_add_folder)
        header.pack_start(add_btn)

        # Search
        self.search_entry = Gtk.SearchEntry(placeholder_text="Szukaj tapet...")
        self.search_entry.set_hexpand(True)
        self.search_entry.connect("search-changed", self._on_search_changed)
        header.set_title_widget(self.search_entry)

        # Split view: sidebar + main content
        self.split = Adw.OverlaySplitView()
        self.split.set_sidebar_width_fraction(0.26)
        toolbar.set_content(self.split)

        # === SIDEBAR ===
        sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        sidebar.set_margin_top(12)
        sidebar.set_margin_start(12)
        sidebar.set_margin_end(8)

        # Library header
        lib_label = Gtk.Label(label="Biblioteka", xalign=0)
        lib_label.add_css_class("heading")
        sidebar.append(lib_label)

        # Folders list
        self.folders_list = Gtk.ListBox()
        self.folders_list.set_selection_mode(Gtk.SelectionMode.NONE)
        self.folders_list.add_css_class("boxed-list")
        sidebar.append(self.folders_list)

        # Add folder quick button again
        add2 = Gtk.Button(label="Dodaj folder biblioteki", icon_name="list-add-symbolic")
        add2.connect("clicked", self._on_add_folder)
        sidebar.append(add2)

        steam_btn = Gtk.Button(
            label="Import tapet ze Steam",
            icon_name="folder-download-symbolic",
        )
        steam_btn.set_tooltip_text(
            "Ekwipunek Steam + ustawione tło profilu + cache sklepu. "
            "Animowane (webm/mp4) i statyczne tła profilu."
        )
        steam_btn.connect("clicked", self._on_import_steam)
        steam_btn.set_margin_top(4)
        self._steam_import_btn = steam_btn
        sidebar.append(steam_btn)

        Gtk.Separator().set_margin_top(12)
        sidebar.append(Gtk.Separator())

        # Filters
        filter_label = Gtk.Label(label="Filtry", xalign=0, margin_top=8)
        filter_label.add_css_class("heading")
        sidebar.append(filter_label)

        self.filter_all = Gtk.ToggleButton(label="Wszystkie", active=True)
        self.filter_fav = Gtk.ToggleButton(label="Ulubione ⭐")
        self.filter_recent = Gtk.ToggleButton(label="Ostatnie")
        self.filter_animated = Gtk.ToggleButton(label="Animowane 🎬")
        self.filter_playlist = Gtk.ToggleButton(label="Playlist")
        self.filter_playlist.set_tooltip_text(
            "Otwarta playlista. Nazwę, zapis i wczytanie masz poniżej."
        )

        self.filter_all.connect("toggled", lambda b: self._refresh_grid() if b.get_active() else None)
        self.filter_fav.connect("toggled", lambda b: self._refresh_grid() if b.get_active() else None)
        self.filter_recent.connect("toggled", lambda b: self._refresh_grid() if b.get_active() else None)
        self.filter_animated.connect("toggled", lambda b: self._refresh_grid() if b.get_active() else None)
        self.filter_playlist.connect("toggled", lambda b: self._refresh_grid() if b.get_active() else None)

        # Make them radio-like
        self.filter_all.set_group(self.filter_fav)
        self.filter_recent.set_group(self.filter_fav)
        self.filter_animated.set_group(self.filter_fav)
        self.filter_playlist.set_group(self.filter_fav)

        fb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        fb.append(self.filter_all)
        fb.append(self.filter_fav)
        fb.append(self.filter_recent)
        fb.append(self.filter_animated)
        fb.append(self.filter_playlist)
        sidebar.append(fb)

        self._build_playlist_library(sidebar)

        sidebar.append(Gtk.Separator())

        corr_open = Gtk.Button(label="Korekcja obrazu", icon_name="color-select-symbolic")
        corr_open.set_tooltip_text(
            "Jasność, kolor, ostrość i rozmyte boki w osobnym oknie z podglądem"
        )
        corr_open.set_margin_top(8)
        corr_open.connect("clicked", self._open_correction)
        sidebar.append(corr_open)

        # Backend info
        info = Gtk.Label(
            label=f"Statyczne: {self.setter.get_backend_name()}\nAnimowane: {self.animated.get_backend_label()}",
            xalign=0,
        )
        info.add_css_class("dim-label")
        info.set_margin_top(16)
        info.set_wrap(True)
        sidebar.append(info)

        # Stop animated wallpaper
        stop_anim_btn = Gtk.Button(label="Zatrzymaj animację", icon_name="media-playback-stop-symbolic")
        stop_anim_btn.set_tooltip_text("Wyłącza aktualną animowaną tapetę pulpitu")
        stop_anim_btn.connect("clicked", self._on_stop_animated)
        stop_anim_btn.set_margin_top(8)
        sidebar.append(stop_anim_btn)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_vexpand(True)
        scroll.set_child(sidebar)
        self.split.set_sidebar(scroll)

        # === MAIN CONTENT ===
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.split.set_content(main_box)

        # Top controls bar
        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        controls.set_margin_start(12)
        controls.set_margin_end(12)
        controls.set_margin_top(6)

        # Scaling
        scale_label = Gtk.Label(label="Skalowanie:")

        # Display names + internal mode keys
        self._scaling_options = [
            ("Wypełnij (fill)", "fill"),
            ("Dopasuj (fit)", "fit"),
            ("Dopasuj + rozmyte tło", "fit_blur"),          # great for ultrawide
            ("Rozciągnij (stretch)", "stretch"),
            ("Wyśrodkuj", "center"),
            ("Wyśrodkuj + rozmyte tło", "center_blur"),    # great for ultrawide
            ("Kafelkuj (tile)", "tile"),
            ("Rozciągnij na wszystkie (span)", "span"),
        ]

        display_names = [name for name, _ in self._scaling_options]
        self.scale_combo = Gtk.DropDown.new_from_strings(display_names)
        self.scale_combo.set_selected(1)  # default: Dopasuj (fit)
        self.scale_combo.connect("notify::selected", self._on_scaling_changed)

        controls.append(scale_label)
        controls.append(self.scale_combo)

        # Direct interval time change - grouped with scaling for easy access
        int_label = Gtk.Label(label="  |  co")
        self.ss_interval_spin = Gtk.SpinButton.new_with_range(0.1, 480, 0.5)
        self.ss_interval_spin.set_value(self.config.get("slideshow.interval_seconds", 300) / 60.0)
        self.ss_interval_spin.set_digits(1)
        self.ss_interval_spin.set_width_chars(4)
        self.ss_interval_spin.set_tooltip_text("Czas po jakim tapeta ma się zmienić automatycznie")
        self.ss_interval_spin.connect("value-changed", self._on_quick_interval_changed)
        min_l = Gtk.Label(label="min")
        gear = Gtk.Button(icon_name="preferences-system-symbolic")
        gear.set_tooltip_text("Interwał, presety i unikanie powtórek")
        gear.connect("clicked", self._show_interval_popover)

        controls.append(int_label)
        controls.append(self.ss_interval_spin)
        controls.append(min_l)
        controls.append(gear)

        hint = Gtk.Label(label="Korekcja obrazu jest w osobnym oknie")
        hint.add_css_class("dim-label")
        hint.set_margin_start(16)
        controls.append(hint)

        # Spacer
        controls.append(Gtk.Box(hexpand=True))

        # === SLIDESHOW CONTROLS (much richer) ===
        self._ss_source_ids = ("all", "favorites", "recent", "playlist")
        self._ss_source_labels = ("Wszystkie", "Ulubione", "Ostatnie", "Playlista")
        self.ss_source = Gtk.DropDown.new_from_strings(list(self._ss_source_labels))
        self.ss_source.set_tooltip_text(
            "Skąd brać tapety. Playlista to otwarta lista — "
            "nazwę i zapis masz w sekcji Playlisty."
        )
        self.ss_mode = Gtk.DropDown.new_from_strings(["Po kolei", "Losowo"])
        self.ss_mode.set_tooltip_text(
            "Po kolei trzyma kolejność playlisty albo biblioteki. "
            "Losowo przechodzi całą listę bez powtórki, potem tasuje od nowa."
        )
        self._ss_ui_lock = True
        self._sync_slideshow_controls()
        self._ss_ui_lock = False
        self.ss_source.connect("notify::selected", self._on_ss_source_changed)
        self.ss_mode.connect("notify::selected", self._on_ss_mode_changed)
        controls.append(self.ss_source)
        controls.append(self.ss_mode)

        self.slideshow_toggle = Gtk.ToggleButton(label="Automatyczna zmiana", icon_name="media-playlist-repeat-symbolic")
        self.slideshow_toggle.connect("toggled", self._on_slideshow_toggled)
        controls.append(self.slideshow_toggle)

        # Playback buttons
        self.ss_prev_btn = Gtk.Button(icon_name="media-skip-backward-symbolic")
        self.ss_prev_btn.set_tooltip_text("Poprzednia tapeta")
        self.ss_prev_btn.connect("clicked", self._on_slideshow_prev)
        self.ss_prev_btn.set_sensitive(False)

        self.ss_play_btn = Gtk.Button(icon_name="media-playback-start-symbolic")
        self.ss_play_btn.set_tooltip_text("Wznów / Wstrzymaj")
        self.ss_play_btn.connect("clicked", self._on_slideshow_playpause)

        self.ss_next_btn = Gtk.Button(icon_name="media-skip-forward-symbolic")
        self.ss_next_btn.set_tooltip_text("Następna tapeta")
        self.ss_next_btn.connect("clicked", self._on_slideshow_next)
        self.ss_next_btn.set_sensitive(False)

        ss_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        ss_box.add_css_class("linked")
        ss_box.append(self.ss_prev_btn)
        ss_box.append(self.ss_play_btn)
        ss_box.append(self.ss_next_btn)
        controls.append(ss_box)

        # Small status for slideshow
        self.ss_status_label = Gtk.Label()
        self.ss_status_label.add_css_class("dim-label")
        self.ss_status_label.set_margin_start(8)
        controls.append(self.ss_status_label)

        main_box.append(controls)

        # Content area: vertical list (left) + inspector/preview (right) (paned)
        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        paned.set_position(780)   # Give more space to the bigger inspector + preview
        main_box.append(paned)

        # Vertical list of image previews (one under another on the left, as requested)
        list_scroll = Gtk.ScrolledWindow()
        list_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        list_scroll.set_size_request(260, -1)  # narrower for list
        list_scroll.set_hexpand(False)
        list_scroll.set_vexpand(True)

        self.thumbnail_list = Gtk.ListBox()
        self.thumbnail_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.thumbnail_list.set_activate_on_single_click(True)
        self.thumbnail_list.connect("row-selected", self._on_thumbnail_row_selected)

        list_scroll.set_child(self.thumbnail_list)
        paned.set_start_child(list_scroll)

        # === PREVIEW AREA (right) ===
        preview_area = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        preview_area.set_margin_start(12)
        preview_area.set_margin_end(12)
        preview_area.set_margin_top(6)
        preview_area.set_hexpand(True)
        preview_area.set_vexpand(True)

        # Preview header
        prev_label = Gtk.Label(label="Podgląd edytowanej tapety", xalign=0)
        prev_label.add_css_class("heading")
        preview_area.append(prev_label)

        # BIG PREVIEW (static image or video stack)
        self.preview_frame = Gtk.Frame()
        self.preview_frame.set_size_request(600, 380)
        self.preview_frame.set_hexpand(True)
        self.preview_frame.set_vexpand(True)

        self.preview_stack = Gtk.Stack()
        self.preview_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)

        self.preview_picture = Gtk.Picture()
        self.preview_picture.set_can_shrink(True)
        self.preview_picture.set_keep_aspect_ratio(True)
        self.preview_stack.add_named(self.preview_picture, "image")

        self.preview_video = Gtk.Video()
        self.preview_video.set_autoplay(True)
        try:
            self.preview_video.set_property("controls", True)
        except Exception:
            pass
        self.preview_stack.add_named(self.preview_video, "video")

        self.preview_frame.set_child(self.preview_stack)
        preview_area.append(self.preview_frame)

        self.file_label = Gtk.Label(label="Wybierz tapetę z biblioteki", wrap=True, xalign=0)
        self.file_label.add_css_class("dim-label")
        preview_area.append(self.file_label)

        # === PROMINENT ACTION BUTTONS ===
        actions_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, margin_top=4)
        actions_box.set_homogeneous(True)

        # Main "Set wallpaper" button
        self.apply_btn = Gtk.Button(label="Ustaw jako tapetę")
        self.apply_btn.add_css_class("suggested-action")
        self.apply_btn.add_css_class("pill")
        self.apply_btn.set_tooltip_text(
            "Przetwórz i ustaw jako tapetę (obrazy) lub uruchom animację (wideo/GIF)"
        )
        self.apply_btn.connect("clicked", self._on_apply_clicked)
        self.apply_btn.set_sensitive(False)

        self.fav_btn = Gtk.Button(label="★ Do ulubionych")
        self.fav_btn.add_css_class("pill")
        self.fav_btn.set_tooltip_text(
            "Oznacz jako ulubioną. Jeśli masz folder kopii w Preferencjach, "
            "plik zapisze się tam (przeżyje reinstalację)."
        )
        self.fav_btn.connect("clicked", self._on_toggle_favorite)
        self.fav_btn.set_sensitive(False)

        # Save button (new)
        self.save_btn = Gtk.Button(label="Zapisz jako...")
        self.save_btn.set_tooltip_text("Zapisz przetworzoną wersję na dysk")
        self.save_btn.connect("clicked", self._on_save_clicked)
        self.save_btn.set_sensitive(False)

        actions_box.append(self.apply_btn)
        actions_box.append(self.fav_btn)
        actions_box.append(self.save_btn)
        preview_area.append(actions_box)

        # Small secondary
        secondary_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, margin_top=2)
        apply_raw_btn = Gtk.Button(label="Ustaw oryginał")
        apply_raw_btn.set_tooltip_text("Ustaw oryginalny plik bez żadnych zmian")
        apply_raw_btn.connect("clicked", self._on_apply_raw_clicked)
        secondary_box.append(apply_raw_btn)

        self.login_btn = Gtk.Button(
            label="Na ekran blokady" if sys.platform == "win32" else "Na ekran logowania"
        )
        if sys.platform == "win32":
            self.login_btn.set_tooltip_text(
                "Statyczny obraz ekranu blokady (Win+L), inny niż pulpit. "
                "Film zostaje jedną klatką. Nie prosi o hasło administratora."
            )
        else:
            self.login_btn.set_tooltip_text(
                "Statyczny obraz na ekranie GDM, inny niż pulpit. "
                "Film zostaje jedną klatką. Zapis prosi o klucz FIDO. "
                "Widać go po wylogowaniu."
            )
        self.login_btn.connect("clicked", self._on_set_login_clicked)
        self.login_btn.set_sensitive(False)
        secondary_box.append(self.login_btn)

        self.playlist_btn = Gtk.Button(label="Do playlisty")
        self.playlist_btn.set_tooltip_text(
            "Dodaje tapetę do otwartej playlisty. "
            "Nazwę i zapis ustawisz w sekcji Playlisty."
        )
        self.playlist_btn.connect("clicked", self._on_playlist_button)
        self.playlist_btn.set_sensitive(False)
        secondary_box.append(self.playlist_btn)

        self.save_fav_btn = Gtk.Button(label="Zapisz kopię ulubionej…")
        self.save_fav_btn.set_tooltip_text(
            "Kopiuje wybraną tapetę do folderu poza systemem "
            "(przeżyje reinstalację). Folder ustawiasz w Preferencjach."
        )
        self.save_fav_btn.connect("clicked", self._on_save_favorite_copy)
        self.save_fav_btn.set_sensitive(False)
        secondary_box.append(self.save_fav_btn)
        preview_area.append(secondary_box)

        # Status
        self.status_label = Gtk.Label(label="", wrap=True)
        self.status_label.add_css_class("dim-label")
        preview_area.append(self.status_label)

        paned.set_end_child(preview_area)

        # Bottom bar
        bottom = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        bottom.set_margin_start(12)
        bottom.set_margin_bottom(8)
        self.count_label = Gtk.Label(label="0 tapet")
        self.count_label.add_css_class("dim-label")
        bottom.append(self.count_label)

        # Clear cache
        clear_btn = Gtk.Button(label="Wyczyść cache miniatur", icon_name="user-trash-symbolic")
        clear_btn.connect("clicked", self._on_clear_cache)
        bottom.append(clear_btn)

        main_box.append(bottom)

    def _connect_signals(self):
        self.connect("close-request", self._on_close)

    def _restore_state(self):
        w = self.config.get("window_width", 1280)
        h = self.config.get("window_height", 820)
        self.set_default_size(w, h)
        # Default to full screen as requested
        self.fullscreen()

        # Restore scaling
        scaling = self.config.get("default_scaling", "fit")
        # Find index by internal key
        idx = 1
        for i, (_, key) in enumerate(self._scaling_options):
            if key == scaling:
                idx = i
                break
        self.scale_combo.set_selected(idx)
        self._current_scaling = scaling

        self._current_adjustments = coerce(self.config.get("adjustments", {}))

        # Initial interval widgets
        self._refresh_interval_controls()
        if hasattr(self, "pl_name"):
            self.pl_name.set_text(self.config.open_playlist_name())
            self._refresh_playlist_library_ui(select=self.config.open_playlist_name() or None)
        else:
            self._refresh_playlist_filter_label()

    def save_state(self):
        if self._corr_preview_src:
            GLib.source_remove(self._corr_preview_src)
            self._corr_preview_src = 0
        w, h = self.get_default_size()
        self.config.set("window_width", w)
        self.config.set("window_height", h)
        self.config.set("default_scaling", self._current_scaling)
        self.config.set("adjustments", self._current_adjustments)

    def _on_close(self, *args):
        self.save_state()
        if (
            not self.slideshow.is_running
            and not self._slideshow_held
            and not self.animated.sequence_running()
        ):
            return False

        # Ask user whether to keep automatic changing running in background
        dialog = Adw.MessageDialog(
            transient_for=self,
            heading="Automatyczna zmiana tapet jest aktywna",
            body="Czy chcesz, aby automatyczna zmiana tapet nadal działała w tle po zamknięciu okna?",
        )
        dialog.add_response("stop", "Zatrzymaj")
        dialog.add_response("keep", "Zostaw w tle")
        dialog.set_response_appearance("keep", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("keep")
        dialog.set_close_response("stop")

        dialog.connect("response", self._on_close_dialog_response)
        dialog.present()
        return True  # prevent immediate close while dialog is shown

    def _on_close_dialog_response(self, dialog, response):
        dialog.close()
        if response == "keep":
            # Hide window but keep slideshow running in background
            self.hide()
        else:
            # Stop slideshow and actually close the window
            self.slideshow.stop()
            self._disarm_sequence_poll()
            self.animated.stop_sequence()
            self._release_slideshow()
            GLib.idle_add(self.close)

    def _on_destroy(self, *args):
        """Clean up app reference when window is really destroyed."""
        if self._corr is not None:
            self._corr.destroy()
            self._corr = None
        app = self.get_application()
        if app:
            app.window = None

    # === Library ===

    def _initial_scan(self):
        folders = self.config.get("library_folders", [])
        if not folders:
            # Seed with common locations
            defaults = [
                str(Path.home() / "Obrazy"),
                str(Path.home() / "Pulpit"),
                str(Path.home() / "Pobrane"),
            ]
            for d in defaults:
                if Path(d).is_dir():
                    self.config.add_library_folder(d)
                    folders.append(d)

        try:
            healed = self.vault.heal_missing_favorites()
            if healed:
                print(f"Favorites vault: odzyskano {healed} ścieżek")
        except Exception as e:
            print("Favorites vault heal failed:", e)

        self._refresh_folders_list()
        self.library.scan(on_finished=self._on_scan_finished)

    def _refresh_folders_list(self):
        # Clear
        while (child := self.folders_list.get_first_child()):
            self.folders_list.remove(child)

        for f in self.library.get_folders():
            row = Adw.ActionRow(title=Path(f).name, subtitle=f)
            rm = Gtk.Button(icon_name="list-remove-symbolic", valign=Gtk.Align.CENTER)
            rm.add_css_class("flat")
            rm.connect("clicked", lambda _b, path=f: self._remove_folder(path))
            row.add_suffix(rm)
            self.folders_list.append(row)

    def _on_add_folder(self, *_):
        dialog = Gtk.FileDialog(title="Wybierz folder z tapetami")
        dialog.select_folder(self, None, self._on_folder_selected)

    def _on_folder_selected(self, dialog, result):
        try:
            folder = dialog.select_folder_finish(result)
            if folder:
                path = folder.get_path()
                if self.library.add_folder(path):
                    self._refresh_folders_list()
                    self.library.scan(on_finished=self._on_scan_finished)
        except Exception as e:
            print("Folder selection error:", e)

    def _remove_folder(self, path: str):
        self.library.remove_folder(path)
        self._refresh_folders_list()
        self.library.scan(on_finished=self._on_scan_finished)

    def _schedule_auto_steam_equipped(self):
        """Kick off quiet equipped-import; reschedule poll if configured."""
        self._auto_import_steam_equipped(quiet=True)
        interval = int(self.config.get("steam.poll_interval_seconds", 600) or 0)
        if interval > 0 and self.config.get("steam.auto_import_equipped", True):
            GLib.timeout_add_seconds(max(60, interval), self._poll_steam_equipped)
        return False  # one-shot from initial timeout

    def _poll_steam_equipped(self):
        if not self.config.get("steam.auto_import_equipped", True):
            return False
        self._auto_import_steam_equipped(quiet=True)
        return True  # keep polling

    def _auto_import_steam_equipped(self, *, quiet: bool = True):
        """Background: download currently equipped Steam profile wallpaper."""
        if getattr(self, "_steam_import_busy", False):
            return
        if getattr(self, "_steam_auto_busy", False):
            return
        self._steam_auto_busy = True

        def worker():
            try:
                from wallora.steam_import import auto_import_equipped_quiet

                result = auto_import_equipped_quiet(self.config)

                def done():
                    self._steam_auto_busy = False
                    if result.imported > 0:
                        self._refresh_folders_list()
                        self.library.scan(on_finished=self._on_scan_finished)
                        if not quiet:
                            self._show_toast(
                                f"Steam: pobrano tło profilu (+{result.imported})"
                            )
                        else:
                            self._show_toast(
                                f"Steam: nowe tło profilu w bibliotece (+{result.imported})"
                            )
                    return False

                GLib.idle_add(done)
            except Exception as e:
                def fail():
                    self._steam_auto_busy = False
                    if not quiet:
                        self._show_toast(f"Steam auto-import: {e}")
                    return False

                GLib.idle_add(fail)

        threading.Thread(target=worker, daemon=True).start()

    def _on_import_steam(self, *_):
        """Import animated Steam profile backgrounds into the library."""
        if getattr(self, "_steam_import_busy", False):
            self._show_toast("Import ze Steam już trwa…")
            return

        self._steam_import_busy = True
        if hasattr(self, "_steam_import_btn"):
            self._steam_import_btn.set_sensitive(False)
        self._show_toast("Import tapet ze Steam…")

        def worker():
            try:
                from wallora.steam_import import import_and_register

                def progress(msg: str):
                    GLib.idle_add(self.status_label.set_text, msg[:160])

                result = import_and_register(
                    self.config,
                    quality="high",
                    force=False,
                    progress=progress,
                )

                def done():
                    self._steam_import_busy = False
                    if hasattr(self, "_steam_import_btn"):
                        self._steam_import_btn.set_sensitive(True)
                    self._refresh_folders_list()
                    self.library.scan(on_finished=self._on_scan_finished)
                    if result.imported or result.skipped or result.equipped_found:
                        msg = (
                            f"Steam: +{result.imported} "
                            f"(profil {result.equipped_found}, "
                            f"pomiń {result.skipped}, podglądy −{result.filtered_low_quality})"
                        )
                        self._show_toast(msg)
                        if result.imported and hasattr(self, "filter_all"):
                            self.filter_all.set_active(True)
                    elif result.filtered_low_quality and not result.imported:
                        self._show_toast(
                            "Steam: tylko podglądy 300×168 w cache. "
                            "Ustaw tło w profilu Steam — Wallora ściągnie je sama."
                        )
                    elif result.errors:
                        self._show_toast(result.errors[0][:120])
                    else:
                        self._show_toast("Steam: nic do zaimportowania")
                    return False

                GLib.idle_add(done)
            except Exception as e:
                def fail():
                    self._steam_import_busy = False
                    if hasattr(self, "_steam_import_btn"):
                        self._steam_import_btn.set_sensitive(True)
                    self._show_toast(f"Import Steam: błąd — {e}")
                    return False

                GLib.idle_add(fail)

        threading.Thread(target=worker, daemon=True).start()

    def _on_scan_finished(self, items):
        self._refresh_grid()
        pending = self._slideshow_after_scan and self.config.get("slideshow.enabled")
        self._slideshow_after_scan = False
        if pending:
            GLib.idle_add(self._start_slideshow_from_config)

    def _refresh_grid(self):
        # Remove all rows from vertical list
        while row := self.thumbnail_list.get_row_at_index(0):
            self.thumbnail_list.remove(row)

        self._list_rows = {}
        self._thumbnails.clear()  # reuse for list rows too

        search = self.search_entry.get_text().strip()
        only_fav = self.filter_fav.get_active()
        only_recent = self.filter_recent.get_active()
        only_animated = self.filter_animated.get_active()
        only_playlist = self.filter_playlist.get_active()

        if only_playlist:
            items = self._playlist_entries(search)
        else:
            self._playlist_missing = set()
            items = self.library.get_filtered(search, only_favorites=only_fav, only_recent=only_recent)
            if only_animated:
                items = [i for i in items if i.is_animated]

        for index, item in enumerate(items):
            row = self._create_list_row(
                item,
                playlist_pos=index if only_playlist else None,
                playlist_len=len(items) if only_playlist else 0,
            )
            self.thumbnail_list.append(row)
            self._list_rows[str(item.path)] = row

        n_anim = sum(1 for i in items if i.is_animated)
        if only_playlist:
            name = self.config.open_playlist_name()
            label = f"{name}: {len(items)}" if name else f"{len(items)} na playliście"
        elif n_anim:
            label = f"{len(items)} tapet ({n_anim} animowanych)"
        else:
            label = f"{len(items)} tapet"
        self.count_label.set_text(label)
        self._refresh_playlist_filter_label()

        # Re-select current item if still in list (after filter/search change)
        # or select first one so that apply button is enabled
        if self._current_item:
            current_path = str(self._current_item.path)
            if current_path in self._list_rows:
                self.thumbnail_list.select_row(self._list_rows[current_path])
                return
        # Auto-select first to enable buttons and show preview
        if items:
            first_row = self.thumbnail_list.get_row_at_index(0)
            if first_row:
                self.thumbnail_list.select_row(first_row)

    def _playlist_entries(self, search: str) -> list[WallpaperItem]:
        """Playlist order. Files missing from disk stay visible so they can be removed."""
        by_path = {str(i.path): i for i in self.library.items}
        needle = search.lower()
        self._playlist_missing = set()
        out: list[WallpaperItem] = []
        for raw in self.config.playlist_items():
            item = by_path.get(raw)
            path = Path(raw)
            if item is None:
                item = WallpaperItem(
                    path=path,
                    is_favorite=self.config.is_favorite(raw),
                )
                if not path.is_file():
                    self._playlist_missing.add(raw)
            if needle and needle not in item.name.lower() and needle not in raw.lower():
                continue
            out.append(item)
        return out

    def _refresh_playlist_filter_label(self):
        if not hasattr(self, "filter_playlist"):
            return
        count = len(self.config.playlist_items())
        name = self.config.open_playlist_name()
        if name:
            short = _short_name(name)
            self.filter_playlist.set_label(f"{short} ({count})" if count else short)
            self.filter_playlist.set_tooltip_text(
                f"Otwarta playlista „{name}”. "
                "Nazwę, zapis i wczytanie masz poniżej, w sekcji Playlisty."
            )
        else:
            self.filter_playlist.set_label(f"Playlist ({count})" if count else "Playlist")
            self.filter_playlist.set_tooltip_text(
                "Otwarta playlista. Nazwę, zapis i wczytanie masz poniżej."
            )
        self._refresh_playlist_status()

    def _create_list_row(
        self,
        item: WallpaperItem,
        playlist_pos: Optional[int] = None,
        playlist_len: int = 0,
    ) -> Gtk.ListBoxRow:
        row_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        row_box.set_margin_top(6)
        row_box.set_margin_bottom(6)
        row_box.set_margin_start(8)
        row_box.set_margin_end(8)
        row_box.set_halign(Gtk.Align.CENTER)

        # Small thumbnail on left (no filename, as requested)
        pic = Gtk.Picture()
        pic.set_can_shrink(True)
        pic.set_keep_aspect_ratio(True)
        pic.set_size_request(180, 100)  # larger for vertical list

        size = self.config.thumbnail_size
        pixbuf = self.library.get_thumbnail(item, size, self._on_thumbnail_ready)
        if pixbuf:
            tex = Gdk.Texture.new_for_pixbuf(pixbuf)
            pic.set_paintable(tex)

        self._thumbnails[str(item.path)] = pic

        badge_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        badge_box.set_halign(Gtk.Align.CENTER)

        if item.is_animated:
            badge = Gtk.Label(label="🎬")
            badge.set_tooltip_text("Animowana tapeta (wideo/GIF)")
            badge_box.append(badge)

        path = str(item.path)
        if playlist_pos is not None:
            up = Gtk.Button(icon_name="go-up-symbolic")
            up.add_css_class("flat")
            up.add_css_class("circular")
            up.set_tooltip_text("Wyżej na playliście")
            up.set_sensitive(playlist_pos > 0)
            up.connect("clicked", self._on_playlist_move, item, -1)
            badge_box.append(up)

            pos_lbl = Gtk.Label(label=str(playlist_pos + 1))
            pos_lbl.set_width_chars(2)
            badge_box.append(pos_lbl)

            down = Gtk.Button(icon_name="go-down-symbolic")
            down.add_css_class("flat")
            down.add_css_class("circular")
            down.set_tooltip_text("Niżej na playliście")
            down.set_sensitive(playlist_pos < playlist_len - 1)
            down.connect("clicked", self._on_playlist_move, item, 1)
            badge_box.append(down)

        in_list = self.config.in_playlist(path)
        list_btn = Gtk.Button(label="♪" if in_list else "+")
        list_btn.add_css_class("flat")
        list_btn.add_css_class("circular")
        if in_list:
            list_btn.add_css_class("accent")
        list_btn.set_tooltip_text("Usuń z playlisty" if in_list else "Dodaj do playlisty")
        list_btn.connect("clicked", self._on_row_playlist_clicked, item)
        badge_box.append(list_btn)

        if path in self._playlist_missing:
            missing = Gtk.Label(label="brak pliku")
            missing.add_css_class("dim-label")
            badge_box.append(missing)

        is_fav = self.config.is_favorite(path)
        star_btn = Gtk.Button(label="★" if is_fav else "☆")
        star_btn.add_css_class("flat")
        star_btn.add_css_class("circular")
        if is_fav:
            star_btn.add_css_class("accent")
        star_btn.set_tooltip_text(
            "Usuń z ulubionych" if is_fav else "Dodaj do ulubionych"
        )
        star_btn.connect("clicked", self._on_row_star_clicked, item)
        badge_box.append(star_btn)

        row_box.append(badge_box)

        row_box.append(pic)

        row = Gtk.ListBoxRow()
        row.set_child(row_box)
        row.item = item  # attach for selection
        return row

    def _on_thumbnail_ready(self, item: WallpaperItem, pixbuf):
        pic = self._thumbnails.get(str(item.path))
        if pic:
            tex = Gdk.Texture.new_for_pixbuf(pixbuf)
            pic.set_paintable(tex)

    # === Selection & Preview ===

    def _on_thumbnail_row_selected(self, listbox, row):
        try:
            if row and hasattr(row, "item"):
                self._select_item(row.item)
        except Exception as e:
            print("Selection error:", e)
            self._show_toast("Nie udało się załadować obrazu")

    def _select_item(self, item: WallpaperItem):
        self._current_item = item
        kind = "🎬 animacja" if item.is_animated else "🖼️ obraz"
        self.file_label.set_text(f"{kind}  ·  {item.path}")
        self._update_fav_button()
        self._update_playlist_button()

        # Enable action buttons
        self.apply_btn.set_sensitive(True)
        self.fav_btn.set_sensitive(True)
        self.save_fav_btn.set_sensitive(True)
        self.save_btn.set_sensitive(not item.is_animated)
        self.login_btn.set_sensitive(True)

        if item.is_animated:
            self._show_video_preview(item)
            self.status_label.set_text(
                "Animowana tapeta — korekcja obrazu nie dotyczy wideo. Kliknij „Ustaw jako tapetę”."
            )
            self._notify_corr_item(item)
            return

        self._clear_video_preview()
        self.preview_stack.set_visible_child_name("image")

        # Load into processor
        try:
            if self.processor.load(item.path):
                self._notify_corr_item(item)
                self._update_preview()
        except Exception as e:
            print("Load error:", e)

        self.status_label.set_text(
            "Korekcja jest w osobnym oknie. Potem kliknij „Ustaw jako tapetę”."
        )
        GLib.timeout_add_seconds(5, lambda: (self.status_label.set_text("") or False))

    def _show_video_preview(self, item: WallpaperItem):
        """Show Gtk.Video preview for animated media."""
        try:
            self._clear_video_preview()
            media = Gtk.MediaFile.new_for_filename(str(item.path))
            try:
                media.set_loop(True)
            except Exception:
                pass
            try:
                media.set_muted(True)
            except Exception:
                pass
            self.preview_video.set_media_stream(media)
            self._preview_media = media
            self.preview_stack.set_visible_child_name("video")
            try:
                media.play()
            except Exception:
                pass
        except Exception as e:
            print("Video preview error:", e)
            # Fallback: show thumbnail in picture widget
            self.preview_stack.set_visible_child_name("image")
            pixbuf = self.library.get_thumbnail(item, 640, None)
            if pixbuf:
                tex = Gdk.Texture.new_for_pixbuf(pixbuf)
                self.preview_picture.set_paintable(tex)
            self.status_label.set_text(f"Podgląd wideo niedostępny ({e}); miniatura OK")

    def _clear_video_preview(self):
        try:
            if self._preview_media is not None:
                try:
                    self._preview_media.pause()
                except Exception:
                    pass
                self._preview_media = None
            self.preview_video.set_media_stream(None)
        except Exception:
            pass

    def _preview_target(self) -> tuple[int, int]:
        width = self.preview_frame.get_allocated_width() or 900
        height = self.preview_frame.get_allocated_height() or 560
        if self._corr is not None and self._corr.get_visible():
            extra_w, extra_h = self._corr.preview_allocation()
            width = max(width, extra_w)
            height = max(height, extra_h)
        # Cap the live render. The wallpaper itself is still full resolution.
        return max(480, min(int(width), 1400)), max(270, min(int(height), 800))

    def _render_preview_image(self, adjustments: dict):
        width, height = self._preview_target()
        if self._current_scaling in ("fit_blur", "center_blur"):
            return self.processor.process_for_wallpaper(
                adjustments,
                scaling=self._current_scaling,
                target_size=(width, height),
                multi_monitor=False,
            )
        return self.processor.get_preview(
            adjustments,
            (int(width * 1.2), int(height * 1.2)),
            scaling=self._current_scaling,
        )

    def _texture_from_pil(self, img):
        import os
        import tempfile
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            img.save(tmp.name, "PNG")
            path = tmp.name
        try:
            return Gdk.Texture.new_from_file(Gio.File.new_for_path(path))
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    def _update_preview(self):
        if not self._current_item:
            return
        if self._current_item.is_animated:
            return
        if not self.processor.has_image:
            return

        try:
            preview_img = self._render_preview_image(self._current_adjustments)
            if preview_img is None:
                return
            texture = self._texture_from_pil(preview_img)
            self.preview_picture.set_paintable(texture)
            if self._corr is not None and self._corr.get_visible():
                if self._corr.showing_original():
                    original = self._render_preview_image(coerce({}))
                    if original is not None:
                        self._corr.show_texture(self._texture_from_pil(original))
                else:
                    self._corr.show_texture(texture)
        except Exception:
            self.status_label.set_text("Błąd generowania podglądu")

    def _pil_to_bytes(self, img) -> bytes:
        import io
        b = io.BytesIO()
        img.save(b, format="PNG")
        return b.getvalue()

    def _open_correction(self, *_args):
        if self._corr is None:
            self._corr = CorrectionWindow(self)
        self._corr.sync(self._current_adjustments, self._current_item, self._current_scaling)
        self._corr.present()
        self._update_preview()
        # The frame has no size until the window is mapped. Render again then.
        GLib.idle_add(self._update_preview)

    def _notify_corr_item(self, item: WallpaperItem):
        if self._corr is not None and self._corr.get_visible():
            self._corr.sync_item(item)

    def note_adjustment(self, key: str, value: float) -> None:
        self._current_adjustments[key] = float(value)
        self._schedule_correction_preview()

    def replace_adjustments(self, values: dict) -> None:
        self._current_adjustments = coerce(values)
        self._schedule_correction_preview()

    def request_preview(self) -> None:
        self._schedule_correction_preview()

    def apply_current_wallpaper(self) -> None:
        self._apply_current()

    def _schedule_correction_preview(self) -> None:
        if self._corr_preview_src:
            GLib.source_remove(self._corr_preview_src)
        self._corr_preview_src = GLib.timeout_add(80, self._flush_correction_preview)

    def _flush_correction_preview(self) -> bool:
        self._corr_preview_src = 0
        self.config.set("adjustments", self._current_adjustments)
        self._update_preview()
        return False

    def _on_scaling_changed(self, combo, _pspec):
        idx = combo.get_selected()
        if 0 <= idx < len(self._scaling_options):
            _, internal = self._scaling_options[idx]
            self._current_scaling = internal
        else:
            self._current_scaling = "fit"
        if self._corr is not None and self._corr.get_visible():
            self._corr.note_scaling(self._current_scaling)
        GLib.idle_add(self._update_preview)

    def _on_row_star_clicked(self, _btn, item: WallpaperItem):
        self._current_item = item
        self._on_toggle_favorite()

    def _on_toggle_favorite(self, *_):
        if not self._current_item:
            self._show_toast("Najpierw wybierz tapetę z listy")
            return
        p = str(self._current_item.path)
        if self.config.is_favorite(p):
            self.config.remove_favorite(p)
            if self.vault.is_ready():
                self._show_toast("Usunięto z ulubionych (kopia w folderze zostaje)")
            else:
                self._show_toast("Usunięto z ulubionych")
        else:
            self.config.add_favorite(p)
            if self.vault.auto_copy_enabled() and self.vault.is_ready():
                self._copy_to_vault_async([self._current_item.path], after_star=True)
            elif self.vault.auto_copy_enabled() and not self.vault.is_ready():
                self._show_toast("W ulubionych. Wybierz folder kopii w Preferencjach, żeby nie stracić pliku.")
            else:
                self._show_toast("Dodano do ulubionych")

        self._update_fav_button()
        self._refresh_grid()
        if self._current_item:
            kind = "🎬 animacja" if self._current_item.is_animated else "🖼️ obraz"
            self.file_label.set_text(f"{kind}  ·  {self._current_item.path}")

    def _update_fav_button(self):
        if not hasattr(self, "fav_btn"):
            return
        has_item = self._current_item is not None
        self.fav_btn.set_sensitive(has_item)
        if hasattr(self, "save_fav_btn"):
            self.save_fav_btn.set_sensitive(has_item)
        if has_item and self.config.is_favorite(str(self._current_item.path)):
            self.fav_btn.set_label("★ W ulubionych")
        else:
            self.fav_btn.set_label("★ Do ulubionych")

    def _build_playlist_library(self, sidebar: Gtk.Box):
        label = Gtk.Label(label="Playlisty", xalign=0, margin_top=8)
        label.add_css_class("heading")
        sidebar.append(label)

        hint = Gtk.Label(
            label="Nazwij bieżącą listę, zapisz ją i wczytaj później.",
            xalign=0,
        )
        hint.add_css_class("dim-label")
        hint.set_wrap(True)
        sidebar.append(hint)

        self.pl_name = Gtk.Entry()
        self.pl_name.set_placeholder_text("Nazwa playlisty")
        self.pl_name.set_hexpand(True)
        self.pl_name.set_max_length(80)
        self.pl_name.set_tooltip_text("Nazwa zapisu. Enter zapisuje otwartą listę.")
        self.pl_name.connect("activate", self._on_playlist_save)
        sidebar.append(self.pl_name)

        save_btn = Gtk.Button(label="Zapisz")
        save_btn.set_tooltip_text("Zapisuje otwartą listę tapet pod tą nazwą")
        save_btn.connect("clicked", self._on_playlist_save)
        new_btn = Gtk.Button(label="Nowa")
        new_btn.set_tooltip_text("Czyści otwartą listę. Zapisane playlisty zostają.")
        new_btn.connect("clicked", self._on_playlist_new)
        row = Gtk.Box(spacing=4)
        row.set_homogeneous(True)
        row.append(save_btn)
        row.append(new_btn)
        sidebar.append(row)

        self.pl_saved = Gtk.DropDown.new_from_strings([])
        self.pl_saved.set_hexpand(True)
        self.pl_saved.set_tooltip_text("Zapisane playlisty")
        sidebar.append(self.pl_saved)

        self.pl_load_btn = Gtk.Button(label="Wczytaj")
        self.pl_load_btn.set_tooltip_text("Wczytuje zaznaczoną playlistę jako otwartą")
        self.pl_load_btn.connect("clicked", self._on_playlist_load)
        self.pl_rename_btn = Gtk.Button(label="Zmień")
        self.pl_rename_btn.set_tooltip_text("Zmienia nazwę zaznaczonej playlisty na tekst z pola")
        self.pl_rename_btn.connect("clicked", self._on_playlist_rename)
        self.pl_delete_btn = Gtk.Button(label="Usuń")
        self.pl_delete_btn.set_tooltip_text("Usuwa zapis playlisty. Pliki tapet zostają.")
        self.pl_delete_btn.connect("clicked", self._on_playlist_delete)
        actions = Gtk.Box(spacing=4)
        actions.set_homogeneous(True)
        actions.append(self.pl_load_btn)
        actions.append(self.pl_rename_btn)
        actions.append(self.pl_delete_btn)
        sidebar.append(actions)

        self.pl_status = Gtk.Label(xalign=0)
        self.pl_status.add_css_class("dim-label")
        self.pl_status.set_wrap(True)
        sidebar.append(self.pl_status)

    def _selected_saved_playlist(self) -> str:
        model = self.pl_saved.get_model()
        if model is None or model.get_n_items() == 0:
            return ""
        index = self.pl_saved.get_selected()
        if index >= model.get_n_items():
            return ""
        return model.get_string(index) or ""

    def _refresh_playlist_status(self):
        if not hasattr(self, "pl_status"):
            return
        name = self.config.open_playlist_name()
        count = _tapety(len(self.config.playlist_items()))
        if name and self.config.open_playlist_dirty():
            text = f"Otwarta: {name} · {count} · niezapisane zmiany"
        elif name:
            text = f"Otwarta: {name} · {count}"
        elif self.config.playlist_items():
            text = f"Bez nazwy · {count} · niezapisana"
        else:
            text = "Wpisz nazwę i naciśnij Zapisz. Wczytasz ją z listy."
        self.pl_status.set_text(text)

    def _refresh_playlist_library_ui(self, select: str | None = None):
        if not hasattr(self, "pl_saved"):
            return
        names = self.config.playlist_names()
        previous = self._selected_saved_playlist()
        model = Gtk.StringList()
        for saved_name in names:
            model.append(saved_name)
        self.pl_saved.set_model(model)
        want = select if select in names else previous if previous in names else ""
        if want:
            self.pl_saved.set_selected(names.index(want))
        has_saved = bool(names)
        self.pl_load_btn.set_sensitive(has_saved)
        self.pl_rename_btn.set_sensitive(has_saved)
        self.pl_delete_btn.set_sensitive(has_saved)
        self._refresh_playlist_filter_label()

    def _confirm(self, heading: str, body: str, confirm: str, on_yes, *, destructive: bool = False):
        dialog = Adw.MessageDialog(transient_for=self, heading=heading, body=body)
        dialog.add_response("cancel", "Anuluj")
        dialog.add_response("ok", confirm)
        appearance = (
            Adw.ResponseAppearance.DESTRUCTIVE
            if destructive
            else Adw.ResponseAppearance.SUGGESTED
        )
        dialog.set_response_appearance("ok", appearance)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def on_response(_dialog, response):
            dialog.close()
            if response == "ok":
                on_yes()

        dialog.connect("response", on_response)
        dialog.present()

    def _on_playlist_save(self, *_):
        name = normalize_name(self.pl_name.get_text())
        if not name:
            self._show_toast("Wpisz nazwę playlisty")
            self.pl_name.grab_focus()
            return
        self.pl_name.set_text(name)
        existing = self.config.saved_playlist_items(name)
        if existing is not None and name != self.config.open_playlist_name():
            self._confirm(
                f"Nadpisać „{name}”?",
                "Ta nazwa jest już zapisana. Bieżąca lista tapet zastąpi tamten zapis.",
                "Nadpisz",
                lambda: self._commit_playlist_save(name),
                destructive=True,
            )
            return
        self._commit_playlist_save(name)

    def _commit_playlist_save(self, name: str):
        saved = self.config.save_named_playlist(name)
        if not saved:
            self._show_toast("Wpisz nazwę playlisty")
            return
        self.pl_name.set_text(saved)
        self._refresh_playlist_library_ui(select=saved)
        if self.filter_playlist.get_active():
            self._refresh_grid()
        self._show_toast(f"Zapisano „{saved}”")

    def _on_playlist_new(self, *_):
        if self.config.playlist_items() or self.config.open_playlist_name():
            if self.config.open_playlist_dirty():
                body = "Niezapisane zmiany przepadną. Zapisane playlisty zostają."
            else:
                body = "Otwarta lista zniknie z ekranu. Zapis zostaje i można go wczytać."
            self._confirm(
                "Wyczyścić otwartą playlistę?",
                body,
                "Wyczyść",
                self._commit_playlist_new,
                destructive=True,
            )
            return
        self._commit_playlist_new()

    def _commit_playlist_new(self):
        self.config.clear_open_playlist()
        self.pl_name.set_text("")
        self._show_open_playlist(switch_source=False)
        self._show_toast("Nowa playlista. Dodaj tapety i zapisz ją pod nazwą.")

    def _on_playlist_load(self, *_):
        name = self._selected_saved_playlist()
        if not name:
            self._show_toast("Wybierz playlistę z listy")
            return
        if self.config.open_playlist_dirty():
            self._confirm(
                f"Wczytać „{name}”?",
                "Niezapisane zmiany w otwartej playliście przepadną.",
                "Wczytaj",
                lambda n=name: self._commit_playlist_load(n),
            )
            return
        self._commit_playlist_load(name)

    def _commit_playlist_load(self, name: str):
        if not self.config.load_named_playlist(name):
            self._show_toast("Nie ma takiej playlisty")
            self._refresh_playlist_library_ui()
            return
        self.pl_name.set_text(self.config.open_playlist_name())
        self._show_open_playlist(switch_source=True)
        self._show_toast(f"Wczytano „{name}”")

    def _on_playlist_rename(self, *_):
        old = self._selected_saved_playlist()
        new = normalize_name(self.pl_name.get_text())
        if not old:
            self._show_toast("Wybierz playlistę z listy")
            return
        if not new:
            self._show_toast("Wpisz nową nazwę w polu powyżej")
            self.pl_name.grab_focus()
            return
        status = self.config.rename_saved_playlist(old, new)
        if status == "same":
            self._show_toast("Ta playlista już tak się nazywa")
            return
        if status == "exists":
            self._show_toast("Taka nazwa już jest")
            return
        if status != "ok":
            self._show_toast("Nie ma takiej playlisty")
            self._refresh_playlist_library_ui()
            return
        self.pl_name.set_text(new)
        self._refresh_playlist_library_ui(select=new)
        if self.filter_playlist.get_active():
            self._refresh_grid()
        self._show_toast(f"Zmieniono nazwę na „{new}”")

    def _on_playlist_delete(self, *_):
        name = self._selected_saved_playlist()
        if not name:
            self._show_toast("Wybierz playlistę z listy")
            return
        if name == self.config.open_playlist_name():
            body = "Otwarta lista zostaje na ekranie, ale bez nazwy. Pliki tapet zostają."
        else:
            body = "Pliki tapet zostają na dysku. Znika tylko zapis playlisty."
        self._confirm(
            f"Usunąć zapis „{name}”?",
            body,
            "Usuń",
            lambda n=name: self._commit_playlist_delete(n),
            destructive=True,
        )

    def _commit_playlist_delete(self, name: str):
        if not self.config.delete_named_playlist(name):
            self._show_toast("Nie ma takiej playlisty")
        else:
            if normalize_name(self.pl_name.get_text()) == name and not self.config.open_playlist_name():
                self.pl_name.set_text("")
            self._show_toast(f"Usunięto zapis „{name}”")
        self._refresh_playlist_library_ui()
        if self.filter_playlist.get_active():
            self._refresh_grid()

    def _show_open_playlist(self, *, switch_source: bool):
        if switch_source and self.config.slideshow_source() != "playlist":
            self.config.set_slideshow_source("playlist")
            self._sync_slideshow_controls()
        if not self.filter_playlist.get_active():
            self.filter_playlist.set_active(True)
        else:
            self._refresh_grid()
        self._sync_running_playlist()
        open_name = self.config.open_playlist_name()
        self._refresh_playlist_library_ui(select=open_name or None)
        self._update_playlist_button()

    def _on_row_playlist_clicked(self, _btn, item: WallpaperItem):
        self._toggle_playlist_item(item)

    def _on_playlist_button(self, *_):
        if not self._current_item:
            self._show_toast("Najpierw wybierz tapetę z listy")
            return
        self._toggle_playlist_item(self._current_item)

    def _on_playlist_move(self, _btn, item: WallpaperItem, delta: int):
        self.config.move_in_playlist(str(item.path), delta)
        self._current_item = item
        self._sync_running_playlist()
        self._refresh_grid()

    def _toggle_playlist_item(self, item: WallpaperItem):
        path = str(item.path)
        if self.config.in_playlist(path):
            self.config.remove_from_playlist(path)
            self._show_toast("Usunięto z playlisty")
        else:
            if not Path(path).is_file():
                self._show_toast("Tego pliku nie ma na dysku")
                return
            self.config.add_to_playlist(path)
            self._show_toast("Dodano do playlisty")
        self._current_item = item
        self._update_playlist_button()
        self._sync_running_playlist()
        self._refresh_grid()

    def _update_playlist_button(self):
        if not hasattr(self, "playlist_btn"):
            return
        has_item = self._current_item is not None
        self.playlist_btn.set_sensitive(has_item)
        if has_item and self.config.in_playlist(str(self._current_item.path)):
            self.playlist_btn.set_label("Na playliście")
        else:
            self.playlist_btn.set_label("Do playlisty")
        self._refresh_playlist_filter_label()

    def _sync_running_playlist(self):
        if self.config.slideshow_source() != "playlist":
            return
        if self.animated.sequence_running():
            paths, message = self._collect_slideshow_paths()
            if paths and self._all_animated(paths):
                if not self.animated.replace_sequence(
                    paths,
                    random_order=bool(self.config.get("slideshow.random", True)),
                ):
                    self._start_slideshow(announce=False)
                else:
                    self._update_slideshow_status()
                return
            self._disarm_sequence_poll()
            self.animated.stop_sequence()
            if not paths:
                self._fail_slideshow(message or "Playlist jest pusta — odtwarzanie zatrzymane")
                return
            self._start_slideshow(announce=False)
            return
        if not self.slideshow.has_session:
            return
        paths, message = self._collect_slideshow_paths()
        if not paths:
            self._fail_slideshow(message or "Playlist jest pusta — odtwarzanie zatrzymane")
            return
        self.slideshow.replace_order(paths)

    def _on_save_favorite_copy(self, *_):
        if not self._current_item:
            self._show_toast("Wybierz tapetę")
            return
        self.config.add_favorite(str(self._current_item.path))
        self._update_fav_button()
        if not self.vault.is_ready():
            self._pick_vault_folder(then_copy=[self._current_item.path])
            return
        self._copy_to_vault_async([self._current_item.path])

    def _copy_to_vault_async(self, paths: list[Path], *, after_star: bool = False):
        if getattr(self, "_vault_copy_busy", False):
            self._show_toast("Kopiowanie ulubionych już trwa…")
            return
        if not paths:
            self._show_toast("Brak tapet do skopiowania")
            return
        self._vault_copy_busy = True

        def worker():
            try:
                result = self.vault.copy_paths(paths)

                def done():
                    self._vault_copy_busy = False
                    copied = result["copied"]
                    skipped = result["skipped"]
                    failed = result["failed"]
                    if after_star and copied == 0 and skipped and not failed:
                        self._show_toast("W ulubionych (kopia już była w folderze)")
                    elif copied and not failed:
                        extra = f", {skipped} już było" if skipped else ""
                        self._show_toast(f"Zapisano {copied} kopii ulubionych{extra}")
                    elif copied or skipped:
                        self._show_toast(
                            f"Kopia: +{copied}, już było {skipped}, błędów {failed}"
                        )
                    elif failed:
                        err = (result["errors"] or ["nie udało się skopiować"])[0]
                        self._show_toast(err[:140])
                    else:
                        self._show_toast("Nic do skopiowania")
                    self._refresh_vault_folder_row()
                    return False

                GLib.idle_add(done)
            except Exception as e:
                def fail():
                    self._vault_copy_busy = False
                    self._show_toast(f"Kopia ulubionych: {e}")
                    return False

                GLib.idle_add(fail)

        threading.Thread(target=worker, daemon=True).start()

    def _vault_folder_subtitle(self) -> str:
        folder = self.vault.folder()
        if folder and folder.is_dir():
            return str(folder)
        if folder:
            return f"Folder nie istnieje: {folder}"
        return "Nie wybrano — po reinstalacji tapety z cache znikną"

    def _refresh_vault_folder_row(self):
        if self._vault_folder_row is not None:
            self._vault_folder_row.set_subtitle(self._vault_folder_subtitle())

    def _pick_vault_folder(self, then_copy: Optional[list[Path]] = None, on_set=None):
        dialog = Gtk.FileDialog(title="Folder na kopie ulubionych (poza systemem)")
        parent = self._prefs_win if self._prefs_win is not None else self

        def finish(dlg, result):
            try:
                folder = dlg.select_folder_finish(result)
                if not folder:
                    return
                path = folder.get_path()
                if not path:
                    return
                dest = self.vault.set_folder(path)
                self._refresh_vault_folder_row()
                self._refresh_folders_list()
                self._show_toast(f"Folder kopii: {dest}")
                if then_copy:
                    self._copy_to_vault_async(then_copy)
                if on_set:
                    on_set(dest)
            except Exception as e:
                print("Vault folder selection error:", e)

        dialog.select_folder(parent, None, finish)

    def _use_suggested_vault_folder(self, then_copy: Optional[list[Path]] = None):
        dest = self.vault.set_folder(self.vault.suggested_folder())
        self._refresh_vault_folder_row()
        self._refresh_folders_list()
        self._show_toast(f"Folder kopii: {dest}")
        if then_copy:
            self._copy_to_vault_async(then_copy)

    def _export_all_favorites(self, *_):
        favs = [Path(p) for p in (self.config.get("favorites") or [])]
        existing = [p for p in favs if p.is_file()]
        if not existing:
            self._show_toast("Nie masz jeszcze ulubionych do skopiowania")
            return
        if not self.vault.is_ready():
            self._pick_vault_folder(then_copy=existing)
            return
        self._copy_to_vault_async(existing)

    def _restore_favorites_from_vault(self, *_):
        if not self.vault.is_ready():
            self._pick_vault_folder(on_set=lambda _d: self._do_restore_favorites())
            return
        self._do_restore_favorites()

    def _do_restore_favorites(self):
        try:
            result = self.vault.restore()
        except Exception as e:
            self._show_toast(f"Przywracanie: {e}")
            return
        self._refresh_folders_list()
        self.library.scan(on_finished=self._on_scan_finished)
        self._show_toast(result.get("msg") or "Przywrócono ulubione")

    # === Apply ===

    def _login_screen_subtitle(self) -> str:
        source = str(self.config.get("login_screen.source", "") or "")
        if self.config.get("login_screen.installed") and source:
            return source
        if self.config.get("login_screen.installed"):
            return "Ustawiony. Ścieżka źródła nie jest zapisana."
        if sys.platform == "win32":
            return "Obraz Windowsa. Pulpit ma własną tapetę."
        return "Domyślny kolor GNOME. Pulpit ma własną tapetę."

    def _refresh_login_status(self):
        row = getattr(self, "_login_status_row", None)
        if row is not None:
            row.set_subtitle(self._login_screen_subtitle())

    def _on_set_login_clicked(self, *_):
        if not self._current_item:
            self._show_toast("Wybierz tapetę")
            return
        self._start_login_wallpaper(self._current_item.path)

    def _on_pick_login_file(self, *_):
        dialog = Gtk.FileDialog(
            title="Obraz ekranu blokady" if sys.platform == "win32" else "Obraz ekranu logowania"
        )
        filters = Gio.ListStore.new(Gtk.FileFilter)
        kind = Gtk.FileFilter()
        kind.set_name("Obrazy i wideo")
        kind.add_mime_type("image/jpeg")
        kind.add_mime_type("image/png")
        kind.add_mime_type("image/webp")
        kind.add_mime_type("image/gif")
        kind.add_mime_type("video/webm")
        kind.add_mime_type("video/mp4")
        kind.add_mime_type("video/x-matroska")
        filters.append(kind)
        dialog.set_filters(filters)
        dialog.open(self, None, self._on_login_file_chosen)

    def _on_login_file_chosen(self, dialog, result):
        try:
            chosen = dialog.open_finish(result)
        except Exception:
            return
        if not chosen:
            return
        path = chosen.get_path()
        if not path:
            self._show_toast("Ten plik nie ma lokalnej ścieżki")
            return
        self._start_login_wallpaper(Path(path))

    def _on_clear_login_clicked(self, *_):
        if self._login_busy:
            self._show_toast("Poczekaj na klucz FIDO")
            return
        self._login_busy = True
        self._show_toast("Dotknij klucza FIDO — przywracam domyślny ekran logowania")

        def worker():
            try:
                ok, msg = clear_login_wallpaper()
            except Exception as exc:
                ok, msg = False, str(exc)

            def finish():
                self._login_busy = False
                if ok:
                    self.config.set("login_screen.installed", False)
                    self.config.set("login_screen.source", "")
                    self._refresh_login_status()
                self._show_toast(msg)
                return False

            GLib.idle_add(finish)

        threading.Thread(target=worker, daemon=True).start()

    def _start_login_wallpaper(self, path: Path):
        if self._login_busy:
            self._show_toast("Poczekaj na klucz FIDO")
            return
        self._login_busy = True
        self._show_toast("Dotknij klucza FIDO — zapisuję ekran logowania. Pulpit zostaje.")

        def worker():
            try:
                ok, msg = set_login_wallpaper(path)
            except Exception as exc:
                ok, msg = False, str(exc)

            def finish():
                self._login_busy = False
                if ok:
                    self.config.set("login_screen.source", str(path))
                    self.config.set("login_screen.installed", True)
                    self._refresh_login_status()
                self._show_toast(msg)
                return False

            GLib.idle_add(finish)

        threading.Thread(target=worker, daemon=True).start()

    def _on_apply_clicked(self, *_):
        if not self._current_item:
            self._show_toast("Wybierz tapetę")
            return

        self._apply_current()

    def _on_apply_raw_clicked(self, *_):
        """Apply original image without any processing (or video as-is)."""
        if not self._current_item:
            self._show_toast("Wybierz tapetę")
            return

        if self._current_item.is_animated:
            self._apply_animated()
            return

        try:
            ok = self.setter.set_wallpaper(self._current_item.path, scaling=self._current_scaling)
            if ok:
                self.config.add_recent(str(self._current_item.path))
                self._show_toast(f"Ustawiono oryginał: {self._current_item.name}")
            else:
                self._show_toast("Nie udało się ustawić tapety")
        except Exception as e:
            self._show_toast(f"Błąd: {e}")

    def _on_save_clicked(self, *_):
        """Save the currently edited (processed) wallpaper to a file chosen by user."""
        if not self._current_item or not self.processor.has_image:
            self._show_toast("Najpierw wybierz tapetę")
            return

        dialog = Gtk.FileDialog(
            title="Zapisz przetworzoną tapetę",
            initial_name=f"{self._current_item.path.stem}_edytowana.jpg"
        )

        # Suggest jpg by default
        filters = Gio.ListStore.new(Gtk.FileFilter)
        f = Gtk.FileFilter()
        f.set_name("Obrazy JPEG")
        f.add_mime_type("image/jpeg")
        filters.append(f)
        f2 = Gtk.FileFilter()
        f2.set_name("Obrazy PNG")
        f2.add_mime_type("image/png")
        filters.append(f2)
        dialog.set_filters(filters)

        dialog.save(self, None, self._on_save_dialog_finish)

    def _on_save_dialog_finish(self, dialog, result):
        try:
            file = dialog.save_finish(result)
            if not file:
                return

            save_path = file.get_path()
            if not save_path:
                return

            # Process at high quality using current monitor size or good default
            processed = self.processor.process_for_wallpaper(
                self._current_adjustments,
                scaling=self._current_scaling,
                multi_monitor=(self._current_scaling == "span")
            )

            if processed is None:
                self._show_toast("Nie udało się przetworzyć obrazu")
                return

            # Choose format based on extension
            ext = Path(save_path).suffix.lower()
            if ext == ".png":
                processed.save(save_path, "PNG", optimize=True)
            else:
                processed.save(save_path, "JPEG", quality=95)

            self._show_toast(f"Zapisano: {Path(save_path).name}")
        except Exception as e:
            print("Save error:", e)
            self._show_toast(f"Błąd zapisu: {e}")

    def _apply_current(self, show_toast=True):
        if not self._current_item:
            self._show_toast("Wybierz tapetę")
            return False

        if self._current_item.is_animated:
            return self._apply_animated(show_toast=show_toast)

        if not self.processor.has_image:
            self._show_toast("Wybierz tapetę")
            return False

        scaling = self._current_scaling

        # Process full resolution
        processed = self.processor.process_for_wallpaper(
            self._current_adjustments,
            scaling=scaling,
            multi_monitor=(scaling == "span"),
        )
        if processed is None:
            self._show_toast("Błąd przetwarzania obrazu")
            return False

        # Save processed to cache
        out_path = self.processor.save_processed(processed)

        # Set it as wallpaper (also stops any running animation)
        ok = self.setter.set_wallpaper(out_path, scaling=scaling)

        if ok:
            self.config.add_recent(str(self._current_item.path))
            if show_toast:
                backend = self.setter.get_backend_name()
                self._show_toast(f"Ustawiono jako tapetę ({backend})")
            return True
        else:
            self._show_toast("Nie udało się ustawić tapety")
            return False

    def _apply_animated(self, show_toast=True) -> bool:
        if not self._current_item:
            return False

        anim_cfg = self.config.get("animated", {}) or {}
        mute = bool(anim_cfg.get("mute", True))
        loop = bool(anim_cfg.get("loop", True))
        set_poster = bool(anim_cfg.get("set_poster", True))
        backend = anim_cfg.get("backend", "auto")
        if backend == "auto":
            backend = None

        ok, msg = self.animated.set_animated(
            self._current_item.path,
            mute=mute,
            loop=loop,
            set_poster=set_poster,
            backend=backend,
        )
        if ok:
            self.config.add_recent(str(self._current_item.path))
            if show_toast:
                self._show_toast(msg)
            return True
        if show_toast:
            self._show_toast(msg)
        return False

    def _on_stop_animated(self, *_):
        if self.animated.stop():
            self._show_toast("Zatrzymano animowaną tapetę")
        else:
            self._show_toast("Brak aktywnej animowanej tapety")

    # === Slideshow ===

    def _on_slideshow_toggled(self, btn):
        if self._ss_ui_lock:
            return
        enabled = btn.get_active()
        self.config.set("slideshow.enabled", enabled)

        if enabled:
            if self.filter_playlist.get_active():
                self.config.set_slideshow_source("playlist")
                self._sync_slideshow_controls()
            self._start_slideshow()
        else:
            self._slideshow_after_scan = False
            self.slideshow.stop()
            self._disarm_sequence_poll()
            self.animated.stop_sequence()
            self._release_slideshow()
            self.ss_prev_btn.set_sensitive(False)
            self.ss_next_btn.set_sensitive(False)
            self.ss_play_btn.set_icon_name("media-playback-start-symbolic")
            self.ss_status_label.set_text("")
            self._refresh_interval_controls()
            self._show_toast("Automatyczna zmiana wyłączona")

    def _hold_slideshow(self):
        if self._slideshow_held:
            return
        app = self.get_application()
        if app is None:
            return
        app.hold()
        self._slideshow_held = True

    def _release_slideshow(self):
        if not self._slideshow_held:
            return
        app = self.get_application()
        if app is not None:
            app.release()
        self._slideshow_held = False

    def _fail_slideshow(self, message: str):
        self._disarm_sequence_poll()
        self.slideshow.stop()
        self.animated.stop_sequence()
        self._release_slideshow()
        self._ss_ui_lock = True
        if self.slideshow_toggle.get_active():
            self.slideshow_toggle.set_active(False)
        self._ss_ui_lock = False
        self.config.set("slideshow.enabled", False)
        self.ss_prev_btn.set_sensitive(False)
        self.ss_next_btn.set_sensitive(False)
        self.ss_play_btn.set_icon_name("media-playback-start-symbolic")
        self.ss_status_label.set_text("")
        if message:
            self._show_toast(message, timeout=4)

    def _path_is_animated(self, path: str) -> bool:
        for item in self.library.items:
            if str(item.path) == path:
                return bool(item.is_animated)
        return WallpaperItem(path=Path(path)).is_animated

    def _item_for_path(self, path: str) -> Optional[WallpaperItem]:
        for item in self.library.items:
            if str(item.path) == path:
                return item
        file_path = Path(path)
        if not file_path.is_file():
            return None
        return WallpaperItem(path=file_path, is_favorite=self.config.is_favorite(path))

    def _collect_slideshow_paths(self) -> tuple[list[str], str]:
        """Paths in play order, plus an error message when there is nothing to play."""
        source = self.config.slideshow_source()
        include_anim = bool(self.config.get("animated.include_in_slideshow", False))

        if source == "playlist":
            files = [p for p in self.config.playlist_items() if Path(p).is_file()]
            return collect_playlist_paths(
                files,
                include_animated=include_anim,
                is_animated=self._path_is_animated,
            )

        if source == "recent":
            by_path = {str(i.path): i for i in self.library.items}
            items = [by_path[p] for p in self.config.get("recent", []) if p in by_path]
        elif source == "favorites":
            items = self.library.get_filtered(only_favorites=True)
        else:
            items = list(self.library.items)

        still = items if include_anim else [i for i in items if not i.is_animated]
        paths = [str(i.path) for i in still if i.path.is_file()]
        if paths:
            return paths, ""
        if items and not include_anim:
            return [], "Brak statycznych tapet. Filmy są wyłączone w Preferencjach."
        where = {"favorites": "ulubionych", "recent": "ostatnich"}.get(source, "bibliotece")
        return [], f"Brak tapet w {where}."

    def _play_path(self, path: str):
        item = self._item_for_path(path)
        if item is None or not Path(path).is_file():
            return
        self._current_item = item
        self._update_fav_button()
        self._update_playlist_button()
        kind = "🎬 animacja" if item.is_animated else "🖼️ obraz"
        self.file_label.set_text(f"{kind}  ·  {item.path}")
        row = self._list_rows.get(str(item.path))
        if row is not None and self.thumbnail_list.get_selected_row() is not row:
            self.thumbnail_list.select_row(row)
        if item.is_animated:
            self._apply_animated(show_toast=False)
            GLib.idle_add(lambda it=item: self._show_video_preview(it) or False)
        elif self.processor.load(item.path):
            self._apply_current(show_toast=False)
            GLib.idle_add(self._update_preview)
        GLib.idle_add(self._update_slideshow_status)

    def _all_animated(self, paths: list[str]) -> bool:
        return bool(paths) and all(self._path_is_animated(p) for p in paths)

    def _disarm_sequence_poll(self):
        if self._seq_poll_id:
            GLib.source_remove(self._seq_poll_id)
            self._seq_poll_id = 0

    def _arm_sequence_poll(self):
        if self._seq_poll_id:
            return
        self._seq_poll_id = GLib.timeout_add_seconds(1, self._on_sequence_poll)

    def _on_sequence_poll(self) -> bool:
        if not self.animated.sequence_running():
            self._seq_poll_id = 0
            return False
        self._update_slideshow_status()
        self._reflect_sequence_item()
        return True

    def _reflect_sequence_item(self):
        status = self.animated.sequence_status() or {}
        path = str(status.get("path") or "")
        if not path:
            return
        item = self._item_for_path(path)
        if item is None:
            return
        if self._current_item is not None and str(self._current_item.path) == str(item.path):
            return
        self._current_item = item
        self._update_fav_button()
        self._update_playlist_button()
        self.file_label.set_text(f"🎬 animacja  ·  {item.path}")
        row = self._list_rows.get(str(item.path))
        if row is not None and self.thumbnail_list.get_selected_row() is not row:
            self.thumbnail_list.select_row(row)

    def _start_video_sequence(self, paths: list[str], *, announce: bool) -> bool:
        self.slideshow.stop()
        anim_cfg = self.config.get("animated", {}) or {}
        mute = bool(anim_cfg.get("mute", True))
        random_order = bool(self.config.get("slideshow.random", True))
        ok, msg = self.animated.start_sequence(
            paths, mute=mute, random_order=random_order,
        )
        if not ok:
            self._fail_slideshow(msg or "Nie udało się uruchomić filmów")
            return False
        self.ss_prev_btn.set_sensitive(True)
        self.ss_next_btn.set_sensitive(True)
        self.ss_play_btn.set_icon_name("media-playback-pause-symbolic")
        self._hold_slideshow()
        self._arm_sequence_poll()
        self._update_slideshow_status()
        self._reflect_sequence_item()
        if announce:
            mode = "losowo" if random_order else "po kolei"
            src = dict(zip(self._ss_source_ids, self._ss_source_labels)).get(
                self.config.slideshow_source(), "Wszystkie"
            )
            self._show_toast(
                f"Odtwarzanie: {src}, {mode}. Każdy film raz, bez efektu zmiany tapety.",
                timeout=4,
            )
        return True

    def _start_slideshow(self, *, announce: bool = True) -> bool:
        paths, message = self._collect_slideshow_paths()
        if not paths:
            self._fail_slideshow(message or "Brak tapet do odtwarzania")
            return False
        if self._all_animated(paths) and self.animated.can_smooth_sequence():
            return self._start_video_sequence(paths, announce=announce)

        self._disarm_sequence_poll()
        self.animated.stop_sequence()

        interval = int(self.config.get("slideshow.interval_seconds", 300) or 300)
        self.slideshow.start(paths, self._play_path, interval)

        self.ss_prev_btn.set_sensitive(True)
        self.ss_next_btn.set_sensitive(True)
        self.ss_play_btn.set_icon_name("media-playback-pause-symbolic")
        self._hold_slideshow()
        self._refresh_interval_controls()
        self._update_slideshow_status()
        if announce:
            mode = "losowo" if self.config.get("slideshow.random", True) else "po kolei"
            src = dict(zip(self._ss_source_ids, self._ss_source_labels)).get(
                self.config.slideshow_source(), "Wszystkie"
            )
            self._show_toast(
                f"Odtwarzanie: {src}, {mode}, co {format_duration(interval)}. "
                "Zamknięcie okna nie przerywa zmiany.",
                timeout=4,
            )
        return True

    def _on_slideshow_prev(self, *_):
        if self.animated.sequence_running():
            if not self.animated.sequence_prev():
                self._show_toast("Nie udało się cofnąć filmu")
            self._update_slideshow_status()
            self._reflect_sequence_item()
            return
        if self.slideshow.has_session:
            self.slideshow.advance_prev()
            self._update_slideshow_status()

    def _on_slideshow_next(self, *_):
        if self.animated.sequence_running():
            if not self.animated.sequence_next():
                self._show_toast("Nie udało się przejść do następnego filmu")
            self._update_slideshow_status()
            self._reflect_sequence_item()
            return
        if self.slideshow.has_session:
            self.slideshow.advance_next()
            self._update_slideshow_status()

    def _on_slideshow_playpause(self, *_):
        if self.animated.sequence_running():
            if self.animated.sequence_toggle_pause() is None:
                self._show_toast("Nie udało się wstrzymać filmu")
            self._update_slideshow_status()
            return
        if self.slideshow.is_running:
            self.slideshow.pause()
            self.ss_play_btn.set_icon_name("media-playback-start-symbolic")
            self._update_slideshow_status()
            return
        if self.slideshow.has_session:
            interval = int(self.config.get("slideshow.interval_seconds", 300) or 300)
            self.slideshow.resume(interval)
            self.ss_play_btn.set_icon_name("media-playback-pause-symbolic")
            self._update_slideshow_status()
            return
        if not self.slideshow_toggle.get_active():
            self.slideshow_toggle.set_active(True)
            return
        self._start_slideshow(announce=False)

    def _update_slideshow_status(self):
        if not hasattr(self, "ss_status_label"):
            return
        if self.animated.sequence_running():
            status = self.animated.sequence_status() or {}
            pos = int(status.get("pos") or 0)
            length = int(status.get("length") or 0)
            if length:
                mode = "losowo" if self.config.get("slideshow.random", True) else "po kolei"
                text = f"{pos}/{length} · {mode} · każdy film raz"
            else:
                text = "każdy film raz"
            if self.config.slideshow_source() == "playlist":
                text = (self.config.open_playlist_name() or "Playlista") + " · " + text
            if status.get("paused"):
                text += " · wstrzymano"
                self.ss_play_btn.set_icon_name("media-playback-start-symbolic")
            else:
                self.ss_play_btn.set_icon_name("media-playback-pause-symbolic")
            self.ss_status_label.set_text(text)
            return
        if not self.slideshow.has_session:
            self.ss_status_label.set_text("")
            return
        pos, length = self.slideshow.progress()
        interval = self.config.get("slideshow.interval_seconds", 300)
        if self.config.get("slideshow.random", True):
            text = f"losowo · {length} tapet · co {format_duration(interval)}"
        else:
            text = f"{pos}/{length} · po kolei · co {format_duration(interval)}"
        if self.config.slideshow_source() == "playlist":
            text = (self.config.open_playlist_name() or "Playlista") + " · " + text
        if not self.slideshow.is_running:
            text += " · wstrzymano"
        self.ss_status_label.set_text(text)

    def _sync_slideshow_controls(self):
        self._ss_ui_lock = True
        try:
            if hasattr(self, "ss_source"):
                src = self.config.slideshow_source()
                try:
                    idx = self._ss_source_ids.index(src)
                except ValueError:
                    idx = 0
                self.ss_source.set_selected(idx)
            if hasattr(self, "ss_mode"):
                self.ss_mode.set_selected(1 if self.config.get("slideshow.random", True) else 0)
            self._refresh_interval_controls()
        finally:
            self._ss_ui_lock = False

    def _on_ss_source_changed(self, dropdown, _pspec):
        if self._ss_ui_lock:
            return
        idx = dropdown.get_selected()
        if not (0 <= idx < len(self._ss_source_ids)):
            return
        self.config.set_slideshow_source(self._ss_source_ids[idx])
        if self._ss_source_ids[idx] == "playlist" and not self.filter_playlist.get_active():
            self.filter_playlist.set_active(True)
        if self.slideshow.has_session or self.animated.sequence_running():
            self.slideshow.stop()
            self._start_slideshow(announce=False)

    def _on_ss_mode_changed(self, dropdown, _pspec):
        if self._ss_ui_lock:
            return
        self.config.set("slideshow.random", dropdown.get_selected() == 1)
        if self.animated.sequence_running():
            paths, _message = self._collect_slideshow_paths()
            if not (
                paths
                and self._all_animated(paths)
                and self.animated.replace_sequence(
                    paths,
                    random_order=bool(self.config.get("slideshow.random", True)),
                )
            ):
                self._start_slideshow(announce=False)
            else:
                self._update_slideshow_status()
            return
        if self.slideshow.has_session:
            self.slideshow.note_mode_changed()
            self._update_slideshow_status()

    def _on_quick_interval_changed(self, spin):
        """Directly change the slideshow interval from the toolbar spinbutton."""
        mins = spin.get_value()
        secs = max(5, int(mins * 60))

        self.config.set("slideshow.interval_seconds", secs)

        if self.slideshow.is_running:
            self.slideshow.update_interval(secs)

        self._update_slideshow_status()

    def _refresh_interval_controls(self):
        """Sync the spin and any other interval displays with current config."""
        secs = self.config.get("slideshow.interval_seconds", 300)
        if hasattr(self, "ss_interval_spin"):
            self.ss_interval_spin.set_value(secs / 60.0)

    def _start_slideshow_from_config(self):
        source = self.config.slideshow_source()
        if source != "playlist" and not self.library.items:
            self._slideshow_after_scan = True
            return False
        self._slideshow_after_scan = False
        if not self.slideshow_toggle.get_active():
            self._ss_ui_lock = True
            self.slideshow_toggle.set_active(True)
            self._ss_ui_lock = False
        self._start_slideshow()
        return False

    def _show_interval_popover(self, btn):
        pop = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(10)
        box.set_margin_bottom(10)
        box.set_margin_start(14)
        box.set_margin_end(14)

        title = Gtk.Label(label="Automatyczna zmiana tapet", xalign=0)
        title.add_css_class("heading")
        box.append(title)

        # Interval
        int_label = Gtk.Label(label="Interwał", xalign=0)
        box.append(int_label)

        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 10, 3600, 10)
        scale.set_value(self.config.get("slideshow.interval_seconds", 300))
        scale.set_draw_value(True)
        scale.set_value_pos(Gtk.PositionType.BOTTOM)
        scale.set_size_request(260, -1)

        def format_cb(scale, val):
            return format_duration(int(val))
        scale.set_format_value_func(format_cb)
        box.append(scale)

        # Quick presets
        presets_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        for secs, lbl in [(30, "30s"), (60, "1 min"), (300, "5 min"), (900, "15 min"), (1800, "30 min")]:
            b = Gtk.Button(label=lbl)
            b.connect("clicked", lambda _b, s=secs: (scale.set_value(s), None))
            presets_box.append(b)
        box.append(presets_box)

        # Source
        source_label = Gtk.Label(label="Źródło tapet", xalign=0, margin_top=6)
        box.append(source_label)

        source_row = Gtk.DropDown.new_from_strings(list(self._ss_source_labels))
        try:
            current_src = self._ss_source_ids.index(self.config.slideshow_source())
        except ValueError:
            current_src = 0
        source_row.set_selected(current_src)
        box.append(source_row)

        # Options
        random_chk = Gtk.CheckButton(label="Losowo (zamiast po kolei)")
        random_chk.set_active(self.config.get("slideshow.random", True))
        box.append(random_chk)

        avoid_repeat = Gtk.CheckButton(label="Unikaj powtarzania niedawno użytych")
        avoid_repeat.set_active(self.config.get("slideshow.avoid_recent", True))
        box.append(avoid_repeat)

        apply_btn = Gtk.Button(label="Zastosuj zmiany")
        apply_btn.add_css_class("suggested-action")
        apply_btn.set_margin_top(6)

        def apply():
            secs = int(scale.get_value())
            old_source = self.config.slideshow_source()
            old_random = bool(self.config.get("slideshow.random", True))
            self.config.set("slideshow.interval_seconds", secs)

            src_idx = source_row.get_selected()
            source = self._ss_source_ids[src_idx] if 0 <= src_idx < len(self._ss_source_ids) else "all"
            self.config.set_slideshow_source(source)
            self.config.set("slideshow.random", random_chk.get_active())
            self.config.set("slideshow.avoid_recent", avoid_repeat.get_active())

            self._sync_slideshow_controls()

            if self.slideshow_toggle.get_active():
                source_changed = source != old_source
                mode_changed = random_chk.get_active() != old_random
                if source_changed or not (
                    self.slideshow.has_session or self.animated.sequence_running()
                ):
                    self.slideshow.stop()
                    self._start_slideshow(announce=False)
                elif self.animated.sequence_running():
                    if mode_changed:
                        self._on_ss_mode_changed(self.ss_mode, None)
                    else:
                        self._update_slideshow_status()
                elif mode_changed:
                    self.slideshow.note_mode_changed()
                    self.slideshow.update_interval(secs)
                    self._update_slideshow_status()
                else:
                    self.slideshow.update_interval(secs)
                    self.slideshow.clear_deck()
                    self._update_slideshow_status()

            pop.popdown()

        apply_btn.connect("clicked", lambda *_: apply())
        box.append(apply_btn)

        pop.set_child(box)
        pop.set_parent(btn)
        pop.popup()

    # === Misc ===

    def _on_search_changed(self, *_):
        self._refresh_grid()

    def _on_clear_cache(self, *_):
        self.library.clear_cache()
        self._show_toast("Cache miniatur wyczyszczony")
        # Rebuild grid to regenerate thumbs
        self._refresh_grid()

    def _show_toast(self, text: str, timeout: int = 2):
        toast = Adw.Toast(title=text)
        toast.set_timeout(timeout)
        overlay = self.get_content()
        if isinstance(overlay, Adw.ToastOverlay):
            overlay.add_toast(toast)

    def show_preferences(self):
        win = Adw.PreferencesWindow(transient_for=self)
        win.set_title("Preferencje Wallora 3")
        self._prefs_win = win
        win.connect("close-request", lambda *_: setattr(self, "_prefs_win", None) or False)

        page = Adw.PreferencesPage(title="Ogólne")

        # Scaling default
        group = Adw.PreferencesGroup(title="Domyślne ustawienia")

        scaling_row = Adw.ComboRow(title="Skalowanie", subtitle="Używane przy szybkim zastosowaniu")
        # Use the same nice names as main combo
        display_names = [name for name, _ in self._scaling_options]
        scaling_row.set_model(Gtk.StringList.new(display_names))

        # Find current index
        current = self.config.get("default_scaling", "fit")
        sel_idx = 1
        for i, (_, k) in enumerate(self._scaling_options):
            if k == current:
                sel_idx = i
                break
        scaling_row.set_selected(sel_idx)

        def on_scaling_change(row, _pspec):
            idx = row.get_selected()
            if 0 <= idx < len(self._scaling_options):
                _, key = self._scaling_options[idx]
                self.config.set("default_scaling", key)
            else:
                self.config.set("default_scaling", "fit")

        scaling_row.connect("notify::selected", on_scaling_change)
        group.add(scaling_row)

        page.add(group)

        # === Favorites vault (survive OS reinstall) ===
        vault_group = Adw.PreferencesGroup(
            title="Ulubione poza systemem",
            description="Kopie ulubionych tapet w wybranym folderze "
            "(drugi dysk, Nextcloud, pendrive, Dokumenty). "
            "Po reinstalacji wskaż ten sam folder i kliknij Przywróć.",
        )

        self._vault_folder_row = Adw.ActionRow(
            title="Folder kopii ulubionych",
            subtitle=self._vault_folder_subtitle(),
        )
        pick_vault_btn = Gtk.Button(label="Wybierz…")
        pick_vault_btn.set_valign(Gtk.Align.CENTER)
        pick_vault_btn.add_css_class("flat")
        pick_vault_btn.connect("clicked", lambda *_: self._pick_vault_folder())
        self._vault_folder_row.add_suffix(pick_vault_btn)
        vault_group.add(self._vault_folder_row)

        suggest_btn = Gtk.Button(label="Utwórz folder w Dokumentach")
        suggest_btn.set_tooltip_text(str(self.vault.suggested_folder()))
        suggest_btn.connect("clicked", lambda *_: self._use_suggested_vault_folder())
        vault_group.add(suggest_btn)

        auto_copy_row = Adw.SwitchRow(
            title="Kopiuj automatycznie przy ★",
            subtitle="Każda nowa ulubiona ląduje od razu w folderze kopii",
        )
        auto_copy_row.set_active(self.vault.auto_copy_enabled())

        def on_auto_copy(row, _p):
            self.config.set("favorites_vault.auto_copy", row.get_active())

        auto_copy_row.connect("notify::active", on_auto_copy)
        vault_group.add(auto_copy_row)

        export_btn = Gtk.Button(label="Skopiuj obecne ulubione do folderu")
        export_btn.set_tooltip_text("Zapisuje wszystkie już oznaczone gwiazdką")
        export_btn.connect("clicked", self._export_all_favorites)
        vault_group.add(export_btn)

        restore_btn = Gtk.Button(label="Przywróć ulubione z folderu")
        restore_btn.set_tooltip_text(
            "Po reinstalacji: dodaje folder do biblioteki i oznacza pliki jako ulubione"
        )
        restore_btn.add_css_class("suggested-action")
        restore_btn.connect("clicked", self._restore_favorites_from_vault)
        vault_group.add(restore_btn)

        page.add(vault_group)

        # === On login ===
        login_group = Adw.PreferencesGroup(
            title="Przy logowaniu",
            description="Animowana tapeta jest wznawiana automatycznie po restarcie "
            "(gdy jest aktywna). „Zatrzymaj animację” wyłącza to przywracanie.",
        )

        anim_restore_row = Adw.ActionRow(
            title="Przywracanie animowanej tapety",
            subtitle=(
                "Włączone — ostatnia animacja wróci po restarcie"
                if self.config.is_animated_restore_on_login_enabled()
                else "Wyłączone — ustaw animowaną tapetę, żeby włączyć"
            ),
        )
        anim_status = Gtk.Label(
            label="aktywne" if self.config.is_animated_restore_on_login_enabled() else "nieaktywne"
        )
        anim_status.add_css_class("dim-label")
        anim_restore_row.add_suffix(anim_status)
        login_group.add(anim_restore_row)

        random_login_row = Adw.SwitchRow(
            title="Zmień tapetę losowo przy logowaniu",
            subtitle="Losowa tapeta statyczna przy starcie sesji "
            "(animowana ma priorytet, jeśli jest zapisana)"
        )
        random_login_row.set_active(self.config.is_random_on_login_enabled())

        def on_random_login_changed(row, _pspec):
            enabled = row.get_active()
            if enabled:
                if self.config.enable_random_on_login():
                    self._show_toast("Autostart dla losowej tapety włączony")
                else:
                    self._show_toast("Nie udało się utworzyć autostartu")
                    row.set_active(False)
            else:
                self.config.disable_random_on_login()
                self._show_toast("Autostart wyłączony")

        random_login_row.connect("notify::active", on_random_login_changed)
        login_group.add(random_login_row)

        # Quick test button
        test_btn = Gtk.Button(label="Ustaw losową tapetę teraz")
        test_btn.connect("clicked", lambda *_: self._test_random_now())
        login_group.add(test_btn)

        restore_test_btn = Gtk.Button(label="Przywróć animowaną tapetę teraz")
        restore_test_btn.set_tooltip_text("Test: wallora --restore-animated")
        restore_test_btn.connect("clicked", self._on_test_restore_animated)
        login_group.add(restore_test_btn)

        page.add(login_group)

        if sys.platform == "win32":
            greeter_title = "Ekran blokady"
            greeter_desc = (
                "Osobny statyczny obraz na ekranie blokady (Win+L). "
                "Nie podmienia tapety pulpitu. Film jest jedną klatką."
            )
            clear_login_label = "Przywróć ekran blokady Windowsa"
        else:
            greeter_title = "Ekran logowania"
            greeter_desc = (
                "Osobny statyczny obraz na ekranie GDM, zanim wejdziesz na pulpit. "
                "Nie podmienia tapety pulpitu. Film jest jedną klatką. "
                "Zapis prosi o klucz FIDO i widać go po wylogowaniu."
            )
            clear_login_label = "Przywróć domyślny ekran logowania"
        greeter_group = Adw.PreferencesGroup(
            title=greeter_title,
            description=greeter_desc,
        )
        self._login_status_row = Adw.ActionRow(
            title="Obraz ekranu blokady" if sys.platform == "win32" else "Obraz ekranu logowania",
            subtitle=self._login_screen_subtitle(),
        )
        greeter_group.add(self._login_status_row)

        pick_login_btn = Gtk.Button(label="Wybierz inny obraz…")
        pick_login_btn.set_tooltip_text("Plik spoza bieżącego podglądu. Pulpit zostaje.")
        pick_login_btn.connect("clicked", self._on_pick_login_file)
        greeter_group.add(pick_login_btn)

        clear_login_btn = Gtk.Button(label=clear_login_label)
        clear_login_btn.connect("clicked", self._on_clear_login_clicked)
        greeter_group.add(clear_login_btn)
        page.add(greeter_group)

        # Library
        lib_group = Adw.PreferencesGroup(title="Biblioteka")
        clear_btn = Gtk.Button(label="Wyczyść cache miniatur")
        clear_btn.connect("clicked", self._on_clear_cache)
        lib_group.add(clear_btn)

        steam_auto_row = Adw.SwitchRow(
            title="Auto-import tła z profilu Steam",
            subtitle="Przy starcie i co kilka minut: ściąga aktualnie ustawione "
            "tło profilu (localconfig/API + CDN). Każde kolejne ustawione tło "
            "zostaje w historii biblioteki.",
        )
        steam_auto_row.set_active(bool(self.config.get("steam.auto_import_equipped", True)))

        def on_steam_auto(row, _p):
            self.config.set("steam.auto_import_equipped", row.get_active())

        steam_auto_row.connect("notify::active", on_steam_auto)
        lib_group.add(steam_auto_row)

        steam_import_btn = Gtk.Button(label="Import tapet ze Steam")
        steam_import_btn.set_tooltip_text(
            "Ekwipunek + ustawione tło + cache Steam → "
            "~/.cache/wallora/steam-profiles/"
        )
        steam_import_btn.connect("clicked", self._on_import_steam)
        lib_group.add(steam_import_btn)
        page.add(lib_group)

        # === Animated wallpapers ===
        anim_group = Adw.PreferencesGroup(
            title="Animowane tapety",
            description=f"Aktywny backend: {self.animated.get_backend_label()}. "
            f"Dostępne: {', '.join(self.animated.available_backends())}",
        )

        mute_row = Adw.SwitchRow(
            title="Wycisz dźwięk",
            subtitle="Polecane — wideo bez audio na pulpicie",
        )
        mute_row.set_active(bool(self.config.get("animated.mute", True)))

        def on_mute(row, _p):
            self.config.set("animated.mute", row.get_active())

        mute_row.connect("notify::active", on_mute)
        anim_group.add(mute_row)

        loop_row = Adw.SwitchRow(
            title="Zapętlaj wideo",
            subtitle="Odtwarzaj w pętli od początku",
        )
        loop_row.set_active(bool(self.config.get("animated.loop", True)))

        def on_loop(row, _p):
            self.config.set("animated.loop", row.get_active())

        loop_row.connect("notify::active", on_loop)
        anim_group.add(loop_row)

        poster_row = Adw.SwitchRow(
            title="Ustaw klatkę jako statyczną tapetę",
            subtitle=(
                "Klatka zostaje pod filmem, gdy odtwarzacz jeszcze nie wstał"
                if sys.platform == "win32"
                else "Na GNOME poprawia wygląd Overview / ekranu blokady (ffmpeg)"
            ),
        )
        poster_row.set_active(bool(self.config.get("animated.set_poster", True)))

        def on_poster(row, _p):
            self.config.set("animated.set_poster", row.get_active())

        poster_row.connect("notify::active", on_poster)
        anim_group.add(poster_row)

        ss_anim_row = Adw.SwitchRow(
            title="Uwzględniaj wideo w automatycznej zmianie",
            subtitle=(
                "Domyślnie po kolei i losowo idą same obrazy. "
                "Playlista z samych filmów i tak gra każdy film raz."
            ),
        )
        ss_anim_row.set_active(bool(self.config.get("animated.include_in_slideshow", False)))

        def on_ss_anim(row, _p):
            self.config.set("animated.include_in_slideshow", row.get_active())
            if self.slideshow.has_session or self.animated.sequence_running():
                self.slideshow.stop()
                self._start_slideshow(announce=False)

        ss_anim_row.connect("notify::active", on_ss_anim)
        anim_group.add(ss_anim_row)

        backend_row = Adw.ComboRow(
            title="Backend animacji",
            subtitle="auto wybiera najlepszy dla Twojego pulpitu",
        )
        if sys.platform == "win32":
            backend_ids = ["auto", "win-desktop"]
            backend_labels = [
                "Automatyczny (zalecane)",
                "Pulpit Windows (mpv za ikonami)",
            ]
        else:
            backend_ids = ["auto", "mpv-desktop", "gtk-player", "mpvpaper", "mpv-window", "xwinwrap+mpv"]
            backend_labels = [
                "Automatyczny (zalecane)",
                "mpv tapeta Desktop + pętla (GNOME)",
                "GTK tapeta Desktop",
                "mpvpaper (Hyprland/Sway)",
                "mpv fullscreen (niezalecane)",
                "xwinwrap + mpv (X11)",
            ]
        backend_row.set_model(Gtk.StringList.new(backend_labels))
        cur_backend = self.config.get("animated.backend", "auto")
        try:
            backend_row.set_selected(backend_ids.index(cur_backend))
        except ValueError:
            backend_row.set_selected(0)

        def on_backend(row, _p):
            idx = row.get_selected()
            if 0 <= idx < len(backend_ids):
                self.config.set("animated.backend", backend_ids[idx])

        backend_row.connect("notify::selected", on_backend)
        anim_group.add(backend_row)

        page.add(anim_group)

        win.add(page)
        win.present()

    def _update_count(self):
        # Called externally if needed
        pass

    def _test_random_now(self):
        try:
            from wallora.main import apply_random_wallpaper
            apply_random_wallpaper(silent=False)
            self._show_toast("Ustawiono losową tapetę")
        except Exception as e:
            self._show_toast(f"Błąd: {e}")

    def _on_test_restore_animated(self, *_):
        ok, msg = self.animated.restore()
        self._show_toast(msg)
