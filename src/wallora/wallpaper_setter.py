"""Set wallpaper using the best available method for the current desktop environment."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from gi.repository import GLib

from wallora.utils import get_primary_monitor_geometry


def _in_flatpak() -> bool:
    return Path("/.flatpak-info").exists() or bool(os.environ.get("FLATPAK_ID"))


def _host_cmd(cmd: list[str]) -> list[str]:
    """Run *cmd* in the user session, not the Flatpak sandbox.

    GNOME Platform 50 defaults GSettings to GKeyfileSettingsBackend, so
    `gsettings set org.gnome.desktop.background ...` only writes
    ~/.var/app/.../glib-2.0/settings/keyfile. The real desktop never
    changes, but the command still exits 0 — Wallora used to toast success.
    """
    if _in_flatpak():
        spawn = shutil.which("flatpak-spawn")
        if spawn:
            return [spawn, "--host", *cmd]
    return cmd


def _run(cmd: list[str]) -> bool:
    """Run command, return success."""
    try:
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
        return True
    except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return False


def _run_get_output(cmd: list[str]) -> Optional[str]:
    try:
        out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, text=True, timeout=20)
        return out.strip()
    except Exception:
        return None


def _unquote_gsettings(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1]
    return value


def _wallpaper_log(msg: str) -> None:
    try:
        path = Path(GLib.get_user_cache_dir()) / "wallora" / "wallpaper.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except Exception:
        pass


class WallpaperSetter:
    def __init__(self):
        self.desktop = (os.environ.get("XDG_CURRENT_DESKTOP") or os.environ.get("DESKTOP_SESSION") or "").lower()
        self.session_type = os.environ.get("XDG_SESSION_TYPE", "").lower()
        self._last_set_path: Optional[Path] = None

    def get_backend_name(self) -> str:
        if sys.platform == "win32":
            return "Windows"
        if "gnome" in self.desktop or "unity" in self.desktop:
            return "GNOME"
        elif "kde" in self.desktop or "plasma" in self.desktop:
            return "KDE Plasma"
        elif "xfce" in self.desktop:
            return "XFCE"
        elif "cinnamon" in self.desktop:
            return "Cinnamon"
        elif "mate" in self.desktop:
            return "MATE"
        elif "sway" in self.desktop:
            return "Sway"
        elif "hyprland" in self.desktop or "hypr" in self.desktop:
            return "Hyprland"
        elif self.session_type == "wayland":
            return "Wayland (generic)"
        else:
            return "Generic (feh/nitrogen)"

    def supports_live_set(self) -> bool:
        return True

    def set_wallpaper(
        self,
        image_path: Path | str,
        scaling: str = "fill",
        use_processed: bool = True,
        stop_animated: bool = True,
    ) -> bool:
        """
        Set the wallpaper. image_path should be the already processed file.

        stop_animated=False: used when setting the poster frame of a live
        wallpaper — must not cancel restore-on-login.
        """
        image_path = Path(image_path).expanduser().resolve()
        if not image_path.exists():
            print(f"Wallpaper file does not exist: {image_path}")
            return False

        if sys.platform == "win32":
            from wallora.win32desk import set_desktop_wallpaper

            if stop_animated:
                self._stop_animated_if_running()
            ok = set_desktop_wallpaper(image_path, scaling)
            _wallpaper_log(f"set windows ok={ok} src={image_path} scaling={scaling}")
            return ok

        success = False
        backend = self.get_backend_name()

        # Copy to a host-visible cache path. GNOME keys off the URI, so the
        # filename must change on every apply or Mutter keeps the old pixels.
        stable_path = self._get_stable_path(image_path)
        self._last_set_path = stable_path
        _wallpaper_log(f"set start backend={backend} src={image_path} dest={stable_path} flatpak={_in_flatpak()}")

        # Static wallpaper must win over live video/GIF (and clear restore-on-login).
        # Stop *before* DE keys so the new image is visible immediately on GNOME.
        if stop_animated:
            self._stop_animated_if_running()

        # GNOME / Cinnamon / Unity
        if "gnome" in self.desktop or "unity" in self.desktop or "cinnamon" in self.desktop:
            success = self._set_gnome(stable_path, scaling)

        # KDE Plasma
        elif "kde" in self.desktop or "plasma" in self.desktop:
            success = self._set_kde(stable_path, scaling)

        # XFCE
        elif "xfce" in self.desktop:
            success = self._set_xfce(stable_path, scaling)

        # MATE
        elif "mate" in self.desktop:
            success = self._set_mate(stable_path, scaling)

        # Sway / Hyprland / other Wayland
        elif "sway" in self.desktop:
            success = self._set_sway(stable_path)
        elif "hypr" in self.desktop:
            success = self._set_hyprland(stable_path)
        elif self.session_type == "wayland":
            success = self._set_wayland_generic(stable_path)

        # Fallbacks (X11 mostly)
        if not success:
            success = self._set_generic(stable_path, scaling)

        # Also try gsettings as last fallback for many modern DEs
        if not success:
            success = self._set_gsettings_fallback(stable_path, scaling)

        if success and "kde" not in self.desktop and "plasma" not in self.desktop:
            # Some GNOME-like tools watch this key. Do not touch it on Plasma.
            self._notify_gnome_compatible(stable_path)

        _wallpaper_log(f"set done ok={success} dest={stable_path}")
        return success

    def _stop_animated_if_running(self):
        """Always stop player + clear restore state (even if process already dead)."""
        try:
            from wallora.animated import AnimatedWallpaperManager
            AnimatedWallpaperManager().stop()
        except Exception:
            pass

    def _get_stable_path(self, src: Path) -> Path:
        """Host-readable copy plus a unique URI so GNOME reloads the image."""
        cache = Path(GLib.get_user_cache_dir()) / "wallora"
        cache.mkdir(parents=True, exist_ok=True)
        suffix = src.suffix.lower()
        if suffix not in {".jpg", ".jpeg", ".png", ".webp", ".jxl", ".bmp"}:
            suffix = ".jpg"
        if suffix == ".jpeg":
            suffix = ".jpg"
        stable = cache / f"active_wallpaper{suffix}"
        try:
            if src.resolve() != stable.resolve():
                shutil.copy2(src, stable)
        except Exception:
            stable = src
            suffix = src.suffix.lower() or ".jpg"

        unique = cache / f"applied_{time.time_ns()}{suffix}"
        try:
            shutil.copy2(stable if stable.exists() else src, unique)
        except Exception:
            return stable
        self._prune_applied(cache, keep=4)
        return unique

    @staticmethod
    def _prune_applied(cache: Path, keep: int = 4) -> None:
        old = sorted(cache.glob("applied_*"), key=lambda p: p.stat().st_mtime)
        for path in old[:-keep]:
            try:
                path.unlink()
            except OSError:
                pass

    # --- Backend implementations ---

    def _gsettings_set(self, schema: str, key: str, value: str) -> bool:
        return _run(_host_cmd(["gsettings", "set", schema, key, value]))

    def _gsettings_get(self, schema: str, key: str) -> Optional[str]:
        return _unquote_gsettings(
            _run_get_output(_host_cmd(["gsettings", "get", schema, key]))
        )

    def _gnome_uri_is_ours(self, path: Path) -> bool:
        want = path.as_uri()
        got = self._gsettings_get("org.gnome.desktop.background", "picture-uri")
        dark = self._gsettings_get("org.gnome.desktop.background", "picture-uri-dark")
        return got == want or dark == want

    def _set_gnome(self, path: Path, scaling: str) -> bool:
        uri = path.as_uri()
        options = self._gnome_picture_options(scaling)

        ok = all(
            [
                self._gsettings_set("org.gnome.desktop.background", "picture-uri", uri),
                self._gsettings_set("org.gnome.desktop.background", "picture-uri-dark", uri),
                self._gsettings_set("org.gnome.desktop.background", "picture-options", options),
            ]
        )
        if "cinnamon" in self.desktop:
            self._gsettings_set("org.cinnamon.desktop.background", "picture-options", options)

        if ok and self._gnome_uri_is_ours(path):
            _wallpaper_log(f"gnome gsettings ok uri={uri}")
            return True

        if self._set_via_wallpaper_portal(path):
            _wallpaper_log(f"gnome portal ok path={path}")
            return True

        if ok:
            # Host gsettings claimed success but the session key does not match.
            _wallpaper_log(f"gnome gsettings mismatch want={uri} got={self._gsettings_get('org.gnome.desktop.background', 'picture-uri')}")
            return False
        _wallpaper_log("gnome gsettings+portal failed")
        return False

    def _set_via_wallpaper_portal(self, path: Path) -> bool:
        """xdg-desktop-portal Wallpaper (SetWallpaperFile). Fallback for Flatpak."""
        try:
            from gi.repository import Gio
        except Exception as exc:
            _wallpaper_log(f"portal import failed: {exc}")
            return False
        if not path.exists():
            return False
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            fd_list = Gio.UnixFDList.new()
            with path.open("rb") as fh:
                fd_list.append(fh.fileno())
                options = {
                    "show-preview": GLib.Variant("b", False),
                    "set-on": GLib.Variant("s", "background"),
                }
                result = bus.call_with_unix_fd_list_sync(
                    "org.freedesktop.portal.Desktop",
                    "/org/freedesktop/portal/desktop",
                    "org.freedesktop.portal.Wallpaper",
                    "SetWallpaperFile",
                    GLib.Variant("(sha{sv})", ("", 0, options)),
                    GLib.VariantType.new("(o)"),
                    Gio.DBusCallFlags.NONE,
                    25000,
                    fd_list,
                    None,
                )
            variant = result[0] if isinstance(result, tuple) else result
            handle = variant.unpack()[0]
        except Exception as exc:
            _wallpaper_log(f"portal call failed: {exc}")
            return False

        status = {"code": None}

        def on_response(connection, sender, object_path, interface, signal, params):
            status["code"] = int(params[0])
            return

        try:
            sub = bus.signal_subscribe(
                None,
                "org.freedesktop.portal.Request",
                "Response",
                handle,
                None,
                Gio.DBusSignalFlags.NONE,
                on_response,
            )
        except Exception as exc:
            _wallpaper_log(f"portal subscribe failed: {exc}")
            return False

        ctx = GLib.MainContext.default()
        deadline = time.time() + 25
        try:
            while status["code"] is None and time.time() < deadline:
                if not ctx.iteration(False):
                    time.sleep(0.05)
        finally:
            try:
                bus.signal_unsubscribe(sub)
            except Exception:
                pass

        ok = status["code"] == 0
        _wallpaper_log(f"portal response={status['code']}")
        return ok

    def _set_kde(self, path: Path, scaling: str = "fill") -> bool:
        from wallora.plasma import set_image, set_lock_screen_image, unique_image_copy

        cache = Path(GLib.get_user_cache_dir()) / "wallora"
        try:
            kde_path = unique_image_copy(path, cache)
        except Exception:
            kde_path = path
        ok = set_image(kde_path, scaling=scaling)
        if ok:
            set_lock_screen_image(kde_path)
        return ok

    def _set_xfce(self, path: Path, scaling: str) -> bool:
        # xfconf-query
        prop = "/backdrop/screen0/monitor0/workspace0/last-image"
        ok = _run(["xfconf-query", "-c", "xfce4-desktop", "-p", prop, "-s", str(path)])
        # Try to set style too
        style = {"fill": "5", "fit": "4", "stretch": "3", "center": "2", "tile": "1"}.get(scaling, "5")
        _run(["xfconf-query", "-c", "xfce4-desktop", "-p", "/backdrop/screen0/monitor0/workspace0/image-style", "-s", style])
        return ok

    def _set_mate(self, path: Path, scaling: str) -> bool:
        uri = path.as_uri()
        options = self._gnome_picture_options(scaling)
        return all([
            _run(["gsettings", "set", "org.mate.desktop.background", "picture-filename", str(path)]),
            _run(["gsettings", "set", "org.mate.desktop.background", "picture-options", options]),
        ])

    def _set_sway(self, path: Path) -> bool:
        if shutil.which("swaybg"):
            # kill previous swaybg if possible
            subprocess.run(["pkill", "-x", "swaybg"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            # Launch in background
            subprocess.Popen(["swaybg", "-i", str(path), "-m", "fill"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        return False

    def _set_hyprland(self, path: Path) -> bool:
        if shutil.which("swww"):
            # swww is excellent
            return _run(["swww", "img", str(path)])
        if shutil.which("hyprpaper"):
            # hyprpaper needs config reload — we write a temp config
            cfg = Path(GLib.get_user_cache_dir()) / "wallora" / "hyprpaper.conf"
            cfg.parent.mkdir(parents=True, exist_ok=True)
            cfg.write_text(f'preload = {path}\nwallpaper = ,{path}\n')
            return _run(["hyprctl", "hyprpaper", "reload", str(path)])
        # fallback to swaybg
        return self._set_sway(path)

    def _set_wayland_generic(self, path: Path) -> bool:
        if shutil.which("swww"):
            return _run(["swww", "img", str(path)])
        if shutil.which("swaybg"):
            subprocess.run(["pkill", "-x", "swaybg"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.Popen(["swaybg", "-i", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        return False

    def _set_generic(self, path: Path, scaling: str) -> bool:
        """feh or nitrogen"""
        if shutil.which("feh"):
            mode = {
                "fill": "--bg-fill",
                "fit": "--bg-max",
                "stretch": "--bg-scale",
                "center": "--bg-center",
                "tile": "--bg-tile",
            }.get(scaling, "--bg-fill")
            return _run(["feh", mode, str(path)])
        if shutil.which("nitrogen"):
            return _run(["nitrogen", "--set-zoom-fill", "--save", str(path)])
        return False

    def _set_gsettings_fallback(self, path: Path, scaling: str) -> bool:
        """Works for many GNOME-like environments."""
        uri = path.as_uri()
        options = self._gnome_picture_options(scaling)
        ok1 = self._gsettings_set("org.gnome.desktop.background", "picture-uri", uri)
        self._gsettings_set("org.gnome.desktop.background", "picture-uri-dark", uri)
        ok2 = self._gsettings_set("org.gnome.desktop.background", "picture-options", options)
        if ok1 or ok2:
            if self._gnome_uri_is_ours(path):
                return True
            return self._set_via_wallpaper_portal(path)
        return self._set_via_wallpaper_portal(path)

    def _notify_gnome_compatible(self, path: Path):
        """Some tools watch this key."""
        if "gnome" in self.desktop or "unity" in self.desktop or "cinnamon" in self.desktop:
            return
        uri = path.as_uri()
        self._gsettings_set("org.gnome.desktop.background", "picture-uri", uri)

    def _gnome_picture_options(self, scaling: str) -> str:
        scaling = scaling.lower()
        # Because for *_blur modes we pre-render the entire canvas at exact resolution,
        # we want the desktop environment to use the image without further letterboxing.
        if scaling.endswith("_blur"):
            return "stretched"
        mapping = {
            "fill": "zoom",
            "fit": "scaled",
            "stretch": "stretched",
            "center": "centered",
            "tile": "wallpaper",
            "span": "spanned",
        }
        return mapping.get(scaling, "zoom")

    def get_current_wallpaper_path(self) -> Optional[Path]:
        """Best effort detection of current wallpaper."""
        if sys.platform == "win32":
            from wallora.win32desk import current_wallpaper_path

            return current_wallpaper_path()

        # GNOME
        if "gnome" in self.desktop or "cinnamon" in self.desktop:
            uri = self._gsettings_get("org.gnome.desktop.background", "picture-uri")
            if not uri and "cinnamon" in self.desktop:
                uri = self._gsettings_get("org.cinnamon.desktop.background", "picture-uri")
            if uri:
                if uri.startswith("file://"):
                    return Path(uri[7:])
                return Path(uri)

        if "kde" in self.desktop or "plasma" in self.desktop:
            try:
                from wallora.plasma import wallpaper_config

                cfg = wallpaper_config(0)
                uri = str(cfg.get("Image") or "")
                if uri.startswith("file://"):
                    return Path(uri[7:])
            except Exception:
                pass

        # Try our stable cache
        stable = Path(GLib.get_user_cache_dir()) / "wallora" / "active_wallpaper.jpg"
        if stable.exists():
            return stable
        return None
