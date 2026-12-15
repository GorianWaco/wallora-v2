"""Animated (video/GIF) wallpaper backends for Wallora 3.

Backends (tried in order of suitability for the current session):
  1. mpvpaper  — Wayland wlroots (Hyprland, Sway, …)
  2. xwinwrap + mpv — classic X11
  3. built-in Gtk player window — GNOME/others (best-effort, keep-below window)
  4. mpv fullscreen fallback

Also extracts a poster frame via ffmpeg and sets it as the static DE wallpaper
so Overview / lock screen look good on GNOME.
"""
from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

from gi.repository import GLib

from wallora.utils import is_video_file, VIDEO_EXTENSIONS
from wallora.video_sequence import HOLD_MARKER

MPV_DESKTOP_TITLE = "wallora-desktop-wallpaper"
MPV_X11_CLASS = "wallora-desktop"
PIN_MARKER = "--pin-desktop"


PID_FILE = Path(GLib.get_user_cache_dir()) / "wallora" / "animated.pid"
STATE_FILE = Path(GLib.get_user_cache_dir()) / "wallora" / "animated_state.json"
POSTER_PATH = Path(GLib.get_user_cache_dir()) / "wallora" / "animated_poster.jpg"
PIN_LOG = Path(GLib.get_user_cache_dir()) / "wallora" / "desktop_pin.log"
RESTORE_LOG = Path(GLib.get_user_cache_dir()) / "wallora" / "restore.log"
RESTORE_LOCK = Path(GLib.get_user_cache_dir()) / "wallora" / "restore.lock"


def _run(cmd: list[str], **kwargs) -> bool:
    try:
        subprocess.run(
            cmd,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **kwargs,
        )
        return True
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):
        return False


def _in_flatpak() -> bool:
    return Path("/.flatpak-info").exists() or bool(os.environ.get("FLATPAK_ID"))


def _line_is_wallpaper_proc(line: str) -> bool:
    """True for Wallora live-wallpaper helpers — never the GTK GUI."""
    if MPV_DESKTOP_TITLE in line or "wallora-animated-wallpaper" in line:
        return True
    if "wallora.animated_player" in line or "animated_player.py" in line:
        return True
    if PIN_MARKER in line and "wallora.animated" in line:
        return True
    if HOLD_MARKER in line and "wallora.animated" in line:
        return True
    if "mpvpaper" in line:
        return True
    return False


_MPV_OPTIONS: Optional[set[str]] = None


def _mpv_option_names() -> set[str]:
    """Options supported by the mpv binary we will exec (cached)."""
    global _MPV_OPTIONS
    if _MPV_OPTIONS is not None:
        return _MPV_OPTIONS
    names: set[str] = set()
    mpv = shutil.which("mpv")
    if not mpv:
        _MPV_OPTIONS = names
        return names
    try:
        out = subprocess.check_output(
            [mpv, "--list-options"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=8,
        )
    except Exception:
        _MPV_OPTIONS = names
        return names
    for line in out.splitlines():
        stripped = line.strip()
        if not stripped.startswith("--"):
            continue
        name = stripped[2:].split()[0]
        names.add(name)
        if name.startswith("no-"):
            names.add(name[3:])
        else:
            names.add("no-" + name)
    _MPV_OPTIONS = names
    return names


def _mpv_argv_supported(args: list[str]) -> list[str]:
    """Drop flags this mpv build does not know — unknown options are fatal.

    Flatpak mpv is built with ``-Dlua=disabled``, so ``--no-osc`` is not a
    valid option and mpv exits immediately. Wallora used to treat Popen
    success as a working wallpaper.
    """
    known = _mpv_option_names()
    if not known:
        return args
    kept: list[str] = []
    for arg in args:
        if arg.startswith("--"):
            opt = arg[2:].split("=", 1)[0]
            if opt not in known:
                print(f"mpv: dropping unsupported option --{opt}", file=sys.stderr)
                continue
        kept.append(arg)
    return kept


def extract_poster_frame(video_path: Path, dest: Path | None = None) -> Optional[Path]:
    """Grab a mid/early frame from video for static wallpaper / thumbnail."""
    if dest is None:
        dest = POSTER_PATH
    dest.parent.mkdir(parents=True, exist_ok=True)

    if not shutil.which("ffmpeg"):
        return None

    # Prefer a frame ~1s in (avoids black intro); fall back to first frame
    for seek in ("00:00:01.000", "00:00:00.100", "00:00:00.000"):
        cmd = [
            "ffmpeg", "-y",
            "-ss", seek,
            "-i", str(video_path),
            "-frames:v", "1",
            "-q:v", "2",
            str(dest),
        ]
        if _run(cmd) and dest.exists() and dest.stat().st_size > 0:
            return dest
    return None


class AnimatedWallpaperManager:
    """Start/stop animated wallpapers and track the active backend process."""

    def __init__(self):
        self.desktop = (
            os.environ.get("XDG_CURRENT_DESKTOP")
            or os.environ.get("DESKTOP_SESSION")
            or ""
        ).lower()
        self.session_type = os.environ.get("XDG_SESSION_TYPE", "").lower()
        self._proc: Optional[subprocess.Popen] = None
        self._backend: Optional[str] = None
        self._current_path: Optional[Path] = None
        self._sequence_order: list[str] = []
        atexit.register(self._atexit_cleanup)

    # --- public API ---

    def _is_kde(self) -> bool:
        from wallora.plasma import is_kde

        return is_kde() or "kde" in self.desktop or "plasma" in self.desktop

    def available_backends(self) -> list[str]:
        if sys.platform == "win32":
            return ["win-desktop"]
        backends = []
        if self._is_kde():
            backends.append("plasma-video")
        if shutil.which("mpvpaper"):
            backends.append("mpvpaper")
        if shutil.which("xwinwrap") and shutil.which("mpv"):
            backends.append("xwinwrap+mpv")
        if shutil.which("mpv") and os.environ.get("DISPLAY"):
            backends.append("mpv-desktop")  # DESKTOP window + reliable loop
        backends.append("gtk-player")  # always available (GTK4 MediaFile)
        if shutil.which("mpv"):
            backends.append("mpv-window")
        return backends

    def preferred_backend(self) -> str:
        if sys.platform == "win32":
            return "win-desktop"
        # Plasma: native wallpaper plugin (mpv DESKTOP sits behind plasmashell)
        if self._is_kde():
            return "plasma-video"
        # wlroots family → mpvpaper is ideal (true wallpaper layer)
        if any(x in self.desktop for x in ("hyprland", "hypr", "sway", "river", "wayfire")):
            if shutil.which("mpvpaper"):
                return "mpvpaper"
        if self.session_type == "x11" and shutil.which("xwinwrap") and shutil.which("mpv"):
            return "xwinwrap+mpv"
        # GNOME Wayland: mpv as X11 DESKTOP window — solid looping
        if shutil.which("mpv") and os.environ.get("DISPLAY"):
            return "mpv-desktop"
        return "gtk-player"

    def get_backend_label(self) -> str:
        b = self._backend or self.preferred_backend()
        labels = {
            "plasma-video": "Plasma (wtyczka wideo)",
            "mpvpaper": "mpvpaper (warstwa Wayland)",
            "xwinwrap+mpv": "xwinwrap + mpv (X11)",
            "mpv-desktop": "mpv tapeta (Desktop + pętla)",
            "gtk-player": "GTK tapeta (Desktop)",
            "mpv-window": "mpv (pełny ekran — niezalecane)",
            "win-desktop": "Pulpit Windows (mpv za ikonami)",
        }
        return labels.get(b, b)

    def is_active(self) -> bool:
        if self._is_kde():
            try:
                from wallora.plasma import is_video_wallpaper_active

                if is_video_wallpaper_active(self._current_path or (self._read_state() or {}).get("path")):
                    return True
                if is_video_wallpaper_active():
                    return True
            except Exception:
                pass
        if self._proc is not None and self._proc.poll() is None:
            if self._pid_belongs_to_current_session(self._proc.pid):
                return True
        pid = self._read_pid()
        if pid and self._pid_alive(pid) and self._pid_belongs_to_current_session(pid):
            return True
        return False

    def current_path(self) -> Optional[Path]:
        if self._current_path and self.is_active():
            return self._current_path
        state = self._read_state()
        if state and state.get("path"):
            return Path(state["path"])
        return None

    def set_animated(
        self,
        path: Path | str,
        *,
        mute: bool = True,
        loop: bool = True,
        set_poster: bool = True,
        backend: Optional[str] = None,
    ) -> tuple[bool, str]:
        """
        Set video/GIF as animated wallpaper.
        Returns (success, human message).
        """
        path = Path(path).expanduser().resolve()
        if not path.exists():
            return False, f"Plik nie istnieje: {path}"
        if not is_video_file(path) and path.suffix.lower() not in VIDEO_EXTENSIONS:
            # Allow GIF which is in both sets depending on config
            if path.suffix.lower() != ".gif":
                return False, "To nie jest plik wideo/animowany"

        # Do not cancel restore-on-login here. Full stop() runs
        # `systemctl --user disable --now` and would SIGTERM the
        # restore service that called us after login.
        self.stop(cancel_restore=False)

        poster: Optional[Path] = None
        if set_poster:
            poster = extract_poster_frame(path)
            if poster:
                self._set_static_poster(poster)

        backend = backend or self.preferred_backend()
        if sys.platform == "win32":
            backend = "win-desktop"
        ok = False
        msg = ""

        if backend == "win-desktop":
            ok, msg = self._start_win_desktop(path, mute=mute, loop=loop)
        elif backend == "mpvpaper":
            ok, msg = self._start_mpvpaper(path, mute=mute, loop=loop)
        elif backend == "xwinwrap+mpv":
            ok, msg = self._start_xwinwrap(path, mute=mute, loop=loop)
        elif backend == "mpv-desktop":
            ok, msg = self._start_mpv_desktop(path, mute=mute, loop=loop)
        elif backend == "mpv-window":
            ok, msg = self._start_mpv_window(path, mute=mute, loop=loop)
        else:
            ok, msg = self._start_gtk_player(path, mute=mute, loop=loop)

        if not ok and sys.platform != "win32":
            for fb in ("mpv-desktop", "gtk-player", "mpv-window", "mpvpaper"):
                if fb == backend:
                    continue
                if fb == "mpvpaper" and not shutil.which("mpvpaper"):
                    continue
                if fb in ("mpv-window", "mpv-desktop") and not shutil.which("mpv"):
                    continue
                if fb == "mpv-desktop" and not os.environ.get("DISPLAY"):
                    continue
                if fb == "mpvpaper":
                    ok, msg = self._start_mpvpaper(path, mute=mute, loop=loop)
                elif fb == "mpv-desktop":
                    ok, msg = self._start_mpv_desktop(path, mute=mute, loop=loop)
                elif fb == "mpv-window":
                    ok, msg = self._start_mpv_window(path, mute=mute, loop=loop)
                else:
                    ok, msg = self._start_gtk_player(path, mute=mute, loop=loop)
                if ok:
                    backend = fb
                    break

        if ok:
            self._current_path = path
            self._backend = backend
            self._write_state({
                "path": str(path),
                "backend": backend,
                "mute": mute,
                "loop": loop,
                "set_poster": set_poster,
            })
            self._enable_restore_autostart()
            label = {
                "mpvpaper": "mpvpaper",
                "xwinwrap+mpv": "xwinwrap+mpv",
                "mpv-desktop": "mpv Desktop (pętla)",
                "gtk-player": "GTK Desktop",
                "mpv-window": "mpv fullscreen",
                "win-desktop": "pulpit Windows",
            }.get(backend, backend)
            return True, f"Animowana tapeta ustawiona ({label})"
        return False, msg or "Nie udało się uruchomić animowanej tapety"

    def restore(self) -> tuple[bool, str]:
        """
        Resume the last animated wallpaper after reboot / crash.
        Uses animated_state.json written by set_animated().
        """
        state = self._read_state()
        if not state or not state.get("path"):
            state = self._fallback_state()
        if not state or not state.get("path"):
            return False, "Brak zapisanej animowanej tapety do przywrócenia"

        if state.get("mode") == "sequence":
            return self._restore_sequence(state)

        backend = state.get("backend")
        if backend in (None, "auto"):
            backend = None

        # Leftover mpv from the previous login stays under user systemd
        # (start_new_session) but its XWayland is dead. A live PID is not
        # enough — the window must exist on THIS display.
        visible = self._player_visible_on_display()
        if visible:
            self._enable_restore_autostart()
            self._spawn_desktop_pin(MPV_DESKTOP_TITLE, duration=0)
            self._wait_until_desktop_window(MPV_DESKTOP_TITLE, timeout=20.0)
            return True, "Animowana tapeta już działa (ponownie przypięta do pulpitu)"

        if backend == "mpvpaper" and self.is_active():
            self._enable_restore_autostart()
            return True, "Animowana tapeta już działa (mpvpaper)"

        leftover = self._read_pid() or self._find_player_pids()
        if not leftover and _in_flatpak():
            leftover = self._find_player_pids(host=True)
        if leftover:
            log_restore("killing leftover player from previous session")
            self.stop(cancel_restore=False)

        path = Path(state["path"]).expanduser()
        if not path.exists():
            return False, f"Plik nie istnieje (może został usunięty): {path}"

        ok, msg = self.set_animated(
            path,
            mute=bool(state.get("mute", True)),
            loop=bool(state.get("loop", True)),
            set_poster=bool(state.get("set_poster", True)),
            backend=backend,
        )
        if ok and (self._backend or backend) == "mpv-desktop":
            if not self._wait_until_desktop_window(MPV_DESKTOP_TITLE, timeout=8.0):
                still = self._proc is not None and self._proc.poll() is None
                if still:
                    log_restore("xprop did not confirm DESKTOP; player is alive, pin helper continues")
                else:
                    log_restore("window missing after start, retrying once")
                    self.stop(cancel_restore=False)
                    ok, msg = self.set_animated(
                        path,
                        mute=bool(state.get("mute", True)),
                        loop=bool(state.get("loop", True)),
                        set_poster=bool(state.get("set_poster", True)),
                        backend=backend,
                    )
                    self._wait_until_desktop_window(MPV_DESKTOP_TITLE, timeout=8.0)
        return ok, msg

    def stop(self, *, cancel_restore: bool = True) -> bool:
        """Stop any running animated wallpaper.

        cancel_restore=True (UI / --stop-animated / static wallpaper):
        also clears saved state and removes login autostart.
        cancel_restore=False: only kill the player so a new one can start.
        """
        stopped = False
        had_persist = STATE_FILE.exists() or PID_FILE.exists()

        def _term_then_kill(pid: int, *, via_host: bool = False) -> bool:
            """SIGTERM first (player hard-exits cleanly); SIGKILL if stuck.

            Other Flatpak instances live in another PID namespace, so
            os.kill() cannot reach them — use flatpak-spawn --host kill.
            """

            def send(sig: int) -> bool:
                try:
                    if via_host:
                        rc = subprocess.run(
                            [
                                "flatpak-spawn", "--host",
                                "kill", f"-{int(sig)}", str(pid),
                            ],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=3,
                        )
                        return rc.returncode == 0
                    os.kill(pid, sig)
                    return True
                except ProcessLookupError:
                    return True
                except (PermissionError, FileNotFoundError, OSError, subprocess.TimeoutExpired):
                    return False

            def alive() -> bool:
                if via_host:
                    try:
                        rc = subprocess.run(
                            ["flatpak-spawn", "--host", "kill", "-0", str(pid)],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=3,
                        )
                        return rc.returncode == 0
                    except Exception:
                        return False
                return self._pid_alive(pid)

            if not send(signal.SIGTERM) and not via_host:
                return False
            for _ in range(20):  # ~1s
                if not alive():
                    return True
                time.sleep(0.05)
            send(signal.SIGKILL)
            return True

        if self._proc is not None:
            try:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    try:
                        self._proc.wait(timeout=1)
                    except Exception:
                        pass
            except Exception:
                pass
            self._proc = None
            stopped = True

        pid = self._read_pid()
        if pid and self._pid_alive(pid):
            if _term_then_kill(pid):
                stopped = True

        # Kill leftover helpers we own (by unique title/args only).
        # Must also go through the host: a previous Flatpak instance of
        # Wallora keeps mpv in another PID namespace, and the new GUI's
        # os.kill() never sees it — leaving a second "window" wallpaper.
        try:
            subprocess.run(
                ["killall", "-q", "mpvpaper"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass
        me = os.getpid()
        for pid in self._find_player_pids(host=False):
            if pid != me and _term_then_kill(pid, via_host=False):
                stopped = True
        if _in_flatpak():
            for pid in self._find_player_pids(host=True):
                if _term_then_kill(pid, via_host=True):
                    stopped = True

        self._clear_pid()
        if cancel_restore:
            self._clear_state()
            self._disable_restore_autostart()
        self._backend = None
        self._current_path = None
        self._sequence_order = []
        try:
            sock = self._sequence_socket()
            if sock.exists():
                sock.unlink()
        except OSError:
            pass
        # True if we killed a process or cleared saved restore state
        return stopped or (had_persist if cancel_restore else stopped)

    def can_smooth_sequence(self) -> bool:
        """One mpv window can advance a video list without a wallpaper fade."""
        if sys.platform == "win32" or self._is_kde():
            return False
        if self.preferred_backend() in (
            "mpvpaper", "xwinwrap+mpv", "plasma-video", "win-desktop",
        ):
            return False
        return bool(shutil.which("mpv") and os.environ.get("DISPLAY"))

    def start_sequence(
        self,
        paths: list[str],
        *,
        mute: bool = True,
        random_order: bool = False,
    ) -> tuple[bool, str]:
        """Play each video once, then the next, in one desktop window.

        Does not write a poster, so GNOME does not fade between clips.
        """
        from wallora.video_sequence import order_paths

        files: list[str] = []
        for raw in paths:
            path = Path(raw).expanduser()
            if path.is_file():
                files.append(str(path.resolve()))
        files = order_paths(files, random_order=random_order)
        if not files:
            return False, "Brak filmów do odtworzenia"

        self.stop(cancel_restore=False)
        ok, msg = self._start_embedded(
            files, mute=mute, loop_file=False, loop_playlist=True,
        )
        if not ok:
            return False, msg or "Nie udało się uruchomić playlisty wideo"
        if not self._embedded_window_ok():
            self.stop(cancel_restore=False)
            return False, "Okno tapety nie weszło na warstwę pulpitu"

        self._sequence_order = files
        self._current_path = Path(files[0])
        self._backend = "mpv-desktop"
        self._write_state({
            "path": files[0],
            "paths": files,
            "mode": "sequence",
            "backend": "mpv-desktop",
            "mute": mute,
            "loop": False,
            "set_poster": False,
        })
        self._enable_restore_autostart()
        return True, f"Playlista wideo: {len(files)}, każdy film raz"

    def _restore_sequence(self, state: dict) -> tuple[bool, str]:
        paths = [
            p for p in (state.get("paths") or [])
            if Path(str(p)).expanduser().exists()
        ]
        if not paths:
            return False, "Brak filmów playlisty do przywrócenia"
        if self._player_visible_on_display() and self.is_active():
            self._sequence_order = [str(Path(p).expanduser().resolve()) for p in paths]
            self._enable_restore_autostart()
            return True, "Playlista wideo już działa"
        return self.start_sequence(
            paths,
            mute=bool(state.get("mute", True)),
            random_order=False,
        )

    def sequence_running(self) -> bool:
        state = self._read_state() or {}
        if state.get("mode") != "sequence":
            return False
        return self.is_active()

    def stop_sequence(self) -> bool:
        """Stop a video playlist. A single looping wallpaper is left alone."""
        state = self._read_state() or {}
        if state.get("mode") != "sequence" and not self._sequence_order:
            return False
        return self.stop(cancel_restore=True)

    def _sequence_socket(self) -> Path:
        return Path(GLib.get_user_cache_dir()) / "wallora" / "mpv-sequence.sock"

    def _sequence_order_now(self) -> list[str]:
        if self._sequence_order:
            return list(self._sequence_order)
        state = self._read_state() or {}
        return [str(p) for p in (state.get("paths") or []) if p]

    def _ipc(self, command: list) -> Optional[dict]:
        from wallora.video_sequence import mpv_ipc_call

        return mpv_ipc_call(self._sequence_socket(), command)

    def sequence_status(self) -> Optional[dict]:
        if not self.sequence_running():
            return None
        pos = self._ipc(["get_property", "playlist-pos"])
        count = self._ipc(["get_property", "playlist-count"])
        pause = self._ipc(["get_property", "pause"])
        path = self._ipc(["get_property", "path"])

        def data(reply):
            if not reply or reply.get("error") != "success":
                return None
            return reply.get("data")

        try:
            index = int(data(pos))
        except (TypeError, ValueError):
            index = 0
        try:
            length = int(data(count))
        except (TypeError, ValueError):
            length = len(self._sequence_order_now())
        shown = (index + 1) if length else 0
        if length:
            shown = min(max(shown, 1), length)
        return {
            "pos": shown,
            "length": length,
            "paused": bool(data(pause)),
            "path": data(path) or "",
        }

    def sequence_set_paused(self, paused: bool) -> bool:
        reply = self._ipc(["set_property", "pause", bool(paused)])
        return bool(reply and reply.get("error") == "success")

    def sequence_toggle_pause(self) -> Optional[bool]:
        status = self.sequence_status()
        if not status:
            return None
        nxt = not bool(status.get("paused"))
        if not self.sequence_set_paused(nxt):
            return None
        return nxt

    def sequence_next(self) -> bool:
        reply = self._ipc(["playlist-next", "force"])
        return bool(reply and reply.get("error") == "success")

    def sequence_prev(self) -> bool:
        reply = self._ipc(["playlist-prev", "force"])
        return bool(reply and reply.get("error") == "success")

    def replace_sequence(self, paths: list[str], *, random_order: bool) -> bool:
        """Swap the list inside the running player. The window stays."""
        if not self.sequence_running():
            return False
        from wallora.video_sequence import order_paths, write_playlist_m3u

        files: list[str] = []
        for raw in paths:
            path = Path(raw).expanduser()
            if path.is_file():
                files.append(str(path.resolve()))
        files = order_paths(files, random_order=random_order)
        if not files:
            return False
        if files == self._sequence_order_now():
            return True
        m3u = Path(GLib.get_user_cache_dir()) / "wallora" / "sequence.m3u"
        write_playlist_m3u(files, m3u)
        reply = self._ipc(["loadlist", str(m3u), "replace"])
        if not reply or reply.get("error") != "success":
            return False
        self._sequence_order = files
        state = dict(self._read_state() or {})
        state["paths"] = files
        state["path"] = files[0]
        state["mode"] = "sequence"
        self._write_state(state)
        return True

    # --- autostart (survive reboot) ---

    @staticmethod
    def _enable_restore_autostart():
        try:
            from wallora.config import Config
            Config().enable_animated_restore_on_login()
        except Exception as e:
            print("Animated autostart enable failed:", e)

    @staticmethod
    def _disable_restore_autostart():
        try:
            from wallora.config import Config
            Config().disable_animated_restore_on_login()
        except Exception as e:
            print("Animated autostart disable failed:", e)

    # --- backends ---

    def _mpv_opts(self, mute: bool, loop: bool) -> str:
        parts = [
            "no-input-default-bindings",
            "no-input-builtin-bindings",
            "no-input-builtin-dragging",
            "input-cursor=no",
            "input-cursor-passthrough=yes",
            "input-vo-keyboard=no",
            "cursor-autohide=no",
            "focus-on=never",
            "really-quiet",
            "hwdec=auto",
            "vo=gpu",
        ]
        known = _mpv_option_names()
        if "osc" in known or "no-osc" in known:
            parts.insert(0, "no-osc")
        if mute:
            parts.append("no-audio")
        if loop:
            parts.append("loop-file=inf")
        if known:
            filtered: list[str] = []
            for part in parts:
                name = part.split("=", 1)[0]
                if name in known or name.removeprefix("no-") in known:
                    filtered.append(part)
            parts = filtered
        return " ".join(parts)

    def _popen_and_check(
        self,
        cmd: list[str],
        *,
        env: Optional[dict] = None,
        log_name: str = "mpv.log",
        backend: str,
    ) -> tuple[bool, str]:
        """Start player, log stdout/stderr, fail if it dies during option parse."""
        log_path = Path(GLib.get_user_cache_dir()) / "wallora" / log_name
        log_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            log_f = open(log_path, "w", encoding="utf-8")
        except OSError as exc:
            return False, f"{backend}: {exc}"
        try:
            log_f.write(" ".join(cmd) + "\n")
            log_f.flush()
        except OSError:
            pass
        try:
            popen_kwargs: dict = {
                "stdout": log_f,
                "stderr": log_f,
                "env": env,
            }
            if sys.platform == "win32":
                # start_new_session calls setsid(), which Windows rejects.
                # CREATE_NO_WINDOW keeps mpv off the taskbar console.
                popen_kwargs["creationflags"] = (
                    subprocess.CREATE_NEW_PROCESS_GROUP | 0x08000000
                )
            else:
                popen_kwargs["start_new_session"] = True
            self._proc = subprocess.Popen(cmd, **popen_kwargs)
        except Exception as exc:
            return False, f"{backend}: {exc}"
        self._write_pid(self._proc.pid)
        deadline = time.time() + 1.5
        while time.time() < deadline:
            if self._proc.poll() is not None:
                break
            time.sleep(0.05)
        if self._proc.poll() is not None:
            try:
                log_f.flush()
                err = log_path.read_text(encoding="utf-8", errors="replace")
            except Exception:
                err = ""
            code = self._proc.returncode
            try:
                self._proc.wait(timeout=0.2)
            except Exception:
                pass
            self._proc = None
            self._clear_pid()
            lines = [ln for ln in err.strip().splitlines() if ln][-10:]
            snippet = "\n".join(lines) if lines else f"exit {code}"
            return False, f"{backend} zakończył się od razu:\n{snippet}"
        self._backend = backend
        return True, backend

    def _start_win_desktop(self, path: Path, mute: bool, loop: bool) -> tuple[bool, str]:
        """Draw the video into the WorkerW window behind the desktop icons."""
        from wallora.win32desk import find_mpv, find_wallpaper_window

        mpv = find_mpv()
        if not mpv:
            return False, (
                "Brak mpv. W PowerShellu uruchom windows\\zainstaluj.ps1 "
                "i ustaw animację jeszcze raz."
            )
        hwnd = find_wallpaper_window()
        if not hwnd:
            return False, "Windows nie udostępnił okna pulpitu."
        cmd = [
            mpv,
            f"--wid={int(hwnd)}",
            f"--title={MPV_DESKTOP_TITLE}",
            "--no-border",
            "--panscan=1.0",
            "--loop-file=inf" if loop else "--loop-file=no",
            "--hwdec=auto",
            "--vo=gpu",
            "--gpu-context=d3d11",
            "--force-window=yes",
            "--no-osc",
            "--no-input-default-bindings",
            "--cursor-autohide=no",
            "--really-quiet",
        ]
        if mute:
            cmd.append("--no-audio")
        cmd.append(str(path))
        return self._popen_and_check(cmd, log_name="mpv.log", backend="win-desktop")

    @staticmethod
    def _x11_window_ids_by_title(title: str) -> list[str]:
        return AnimatedWallpaperManager._x11_window_ids_matching(
            title, MPV_X11_CLASS, MPV_DESKTOP_TITLE
        )

    @staticmethod
    def _x11_window_ids_matching(*needles: str) -> list[str]:
        if not shutil.which("xprop"):
            return []
        wanted = [n for n in needles if n]
        if not wanted:
            return []
        try:
            listing = subprocess.check_output(
                ["xprop", "-root", "_NET_CLIENT_LIST"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=2,
            )
        except (subprocess.CalledProcessError, OSError, subprocess.TimeoutExpired):
            return []
        hits: list[str] = []
        for wid in re.findall(r"0x[0-9a-fA-F]+", listing):
            try:
                info = subprocess.check_output(
                    ["xprop", "-id", wid, "WM_NAME", "_NET_WM_NAME", "WM_CLASS"],
                    text=True,
                    stderr=subprocess.DEVNULL,
                    timeout=2,
                )
            except (subprocess.CalledProcessError, OSError, subprocess.TimeoutExpired):
                continue
            if any(needle in info for needle in wanted):
                hits.append(wid)
        return hits

    @staticmethod
    def _x11_shape_input_empty(xid: int) -> bool:
        """Best-effort click-through. Isolated: a bad Xlib bind must not crash us."""
        try:
            rc = subprocess.run(
                [
                    sys.executable, "-c",
                    (
                        "import ctypes,sys\n"
                        "xid=int(sys.argv[1])\n"
                        "x11=ctypes.cdll.LoadLibrary('libX11.so.6')\n"
                        "xext=ctypes.cdll.LoadLibrary('libXext.so.6')\n"
                        "x11.XOpenDisplay.restype=ctypes.c_void_p\n"
                        "dpy=x11.XOpenDisplay(None)\n"
                        "sys.exit(1 if not dpy else 0) if False else None\n"
                        "if not dpy: raise SystemExit(1)\n"
                        "xext.XShapeCombineRectangles(dpy,xid,2,0,0,None,0,0,0)\n"
                        "x11.XSync(dpy,False)\n"
                        "x11.XCloseDisplay(dpy)\n"
                    ),
                    str(xid),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2,
            )
            return rc.returncode == 0
        except Exception:
            return False

    @staticmethod
    def _is_gnome_session() -> bool:
        desk = (os.environ.get("XDG_CURRENT_DESKTOP") or "").lower()
        return "gnome" in desk

    @staticmethod
    def _x11_ewmh_pin(xid: int) -> bool:
        """Ask Mutter to treat the window as wallpaper (ClientMessage + type).

        xprop -set writes the atoms, but GNOME only honors skip-taskbar /
        below after a _NET_WM_STATE ClientMessage. Without that, Super
        still shows wallora-desktop-wallpaper as a normal overview window.
        """
        try:
            import ctypes
            import ctypes.util
            from ctypes import c_char_p, c_int, c_long, c_ulong, c_void_p, Structure
        except Exception:
            return False
        lib = ctypes.util.find_library("X11")
        if not lib:
            return False
        try:
            x11 = ctypes.cdll.LoadLibrary(lib)
            x11.XOpenDisplay.restype = c_void_p
            x11.XOpenDisplay.argtypes = [c_char_p]
            x11.XDefaultRootWindow.restype = c_ulong
            x11.XDefaultRootWindow.argtypes = [c_void_p]
            x11.XInternAtom.restype = c_ulong
            x11.XInternAtom.argtypes = [c_void_p, c_char_p, c_int]
            x11.XSendEvent.argtypes = [c_void_p, c_ulong, c_int, c_long, c_void_p]
            x11.XChangeProperty.argtypes = [
                c_void_p, c_ulong, c_ulong, c_ulong, c_int, c_int, c_void_p, c_int,
            ]
            x11.XLowerWindow.argtypes = [c_void_p, c_ulong]
            x11.XSync.argtypes = [c_void_p, c_int]
            x11.XCloseDisplay.argtypes = [c_void_p]

            class XClientMessageEvent(Structure):
                _fields_ = [
                    ("type", c_int),
                    ("serial", c_ulong),
                    ("send_event", c_int),
                    ("display", c_void_p),
                    ("window", c_ulong),
                    ("message_type", c_ulong),
                    ("format", c_int),
                    ("data", c_long * 5),
                ]

            dpy = x11.XOpenDisplay(None)
            if not dpy:
                return False
            root = x11.XDefaultRootWindow(dpy)

            def atom(name: str) -> int:
                return x11.XInternAtom(dpy, name.encode(), 0)

            XA_ATOM = 4
            XA_CARDINAL = 6
            PropModeReplace = 0
            ClientMessage = 33
            SubstructureNotifyMask = 1 << 19
            SubstructureRedirectMask = 1 << 20
            net_state = atom("_NET_WM_STATE")
            type_atom = atom("_NET_WM_WINDOW_TYPE")
            type_desktop = atom("_NET_WM_WINDOW_TYPE_DESKTOP")
            desktop_atom = atom("_NET_WM_DESKTOP")

            arr = (c_ulong * 1)(type_desktop)
            x11.XChangeProperty(
                dpy, xid, type_atom, XA_ATOM, 32, PropModeReplace,
                ctypes.cast(arr, c_void_p), 1,
            )
            desk = (c_ulong * 1)(0xFFFFFFFF)
            x11.XChangeProperty(
                dpy, xid, desktop_atom, XA_CARDINAL, 32, PropModeReplace,
                ctypes.cast(desk, c_void_p), 1,
            )

            def send_state(a: int, b: int = 0) -> None:
                ev = XClientMessageEvent()
                ev.type = ClientMessage
                ev.window = xid
                ev.message_type = net_state
                ev.format = 32
                ev.data[0] = 1  # _NET_WM_STATE_ADD
                ev.data[1] = a
                ev.data[2] = b
                ev.data[3] = 1  # source: application
                ev.data[4] = 0
                x11.XSendEvent(
                    dpy, root, 0,
                    SubstructureNotifyMask | SubstructureRedirectMask,
                    ctypes.byref(ev),
                )

            send_state(atom("_NET_WM_STATE_SKIP_TASKBAR"), atom("_NET_WM_STATE_SKIP_PAGER"))
            send_state(atom("_NET_WM_STATE_STICKY"))
            # mpv maps as a normal app first; clear urgency so GNOME
            # does not treat the wallpaper as "needs attention".
            # Also drop BELOW: Mutter ranks it above TYPE_DESKTOP, which
            # covers the desktop-icon window.
            ev = XClientMessageEvent()
            ev.type = ClientMessage
            ev.window = xid
            ev.message_type = net_state
            ev.format = 32
            ev.data[0] = 0  # _NET_WM_STATE_REMOVE
            ev.data[1] = atom("_NET_WM_STATE_BELOW")
            ev.data[2] = atom("_NET_WM_STATE_DEMANDS_ATTENTION")
            ev.data[3] = 1
            ev.data[4] = 0
            x11.XSendEvent(
                dpy, root, 0,
                SubstructureNotifyMask | SubstructureRedirectMask,
                ctypes.byref(ev),
            )
            x11.XLowerWindow(dpy, xid)
            x11.XSync(dpy, 0)
            x11.XCloseDisplay(dpy)
            return True
        except Exception:
            return False

    @classmethod
    def _x11_apply_desktop_hints(cls, wid: str) -> bool:
        if not shutil.which("xprop"):
            return False
        # TYPE_DESKTOP keeps the player on the desktop layer, under icons
        # and over the still wallpaper. BELOW would lift it above the icons.
        # A NORMAL+maximized window (tried in 0.2.16) made mpv a zombie.
        from wallora.video_sequence import DESKTOP_NET_WM_STATES

        wtype = "_NET_WM_WINDOW_TYPE_DESKTOP"
        state = ", ".join(DESKTOP_NET_WM_STATES)
        cmds = [
            [
                "xprop", "-id", wid,
                "-f", "_NET_WM_WINDOW_TYPE", "32a",
                "-set", "_NET_WM_WINDOW_TYPE", wtype,
            ],
            [
                "xprop", "-id", wid,
                "-f", "_NET_WM_STATE", "32a",
                "-set", "_NET_WM_STATE",
                state,
            ],
            [
                "xprop", "-id", wid,
                "-f", "_NET_WM_DESKTOP", "32c",
                "-set", "_NET_WM_DESKTOP", "4294967295",
            ],
        ]
        ok = all(_run(cmd) for cmd in cmds)
        try:
            xid = int(wid, 16)
        except ValueError:
            xid = 0
        if xid:
            cls._x11_ewmh_pin(xid)
            cls._x11_shape_input_empty(xid)
        return ok

    @classmethod
    def _x11_mark_desktop_by_title(cls, title: str, timeout: float = 5.0) -> bool:
        """Pin *every* matching X11 window as a click-through desktop layer.

        Returning on the first success left a second mpv (new wallpaper)
        as a normal GNOME window while an older leftover already had
        TYPE_DESKTOP.
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            wids = cls._x11_window_ids_by_title(title)
            if wids:
                ok = True
                for wid in wids:
                    if not cls._x11_apply_desktop_hints(wid):
                        ok = False
                if ok and cls.x11_window_is_desktop(title):
                    return True
            time.sleep(0.15)
        return cls.x11_window_is_desktop(title)

    @classmethod
    def x11_window_is_desktop(cls, title: str) -> bool:
        wids = cls._x11_window_ids_by_title(title)
        if not wids:
            return False
        for wid in wids:
            try:
                info = subprocess.check_output(
                    ["xprop", "-id", wid, "_NET_WM_WINDOW_TYPE", "_NET_WM_STATE"],
                    text=True,
                    stderr=subprocess.DEVNULL,
                    timeout=2,
                )
            except (subprocess.CalledProcessError, OSError, subprocess.TimeoutExpired):
                return False
            if "_NET_WM_WINDOW_TYPE_DESKTOP" not in info:
                return False
            if "_NET_WM_STATE_SKIP_TASKBAR" not in info:
                return False
        return True

    @classmethod
    def _wait_until_desktop_window(cls, title: str, timeout: float = 20.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if cls.x11_window_is_desktop(title):
                return True
            time.sleep(0.25)
        return False

    def _spawn_desktop_pin(self, title: str, duration: float = 90.0) -> None:
        """Detached helper: keeps DESKTOP hints after this process exits.

        Autostart ``--restore-animated`` used to start a daemon thread and
        exit immediately — GNOME then left mpv as a normal window.
        """
        src_root = str(Path(__file__).resolve().parent.parent)
        env = os.environ.copy()
        env["PYTHONPATH"] = src_root + os.pathsep + env.get("PYTHONPATH", "")
        PIN_LOG.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            sys.executable, "-m", "wallora.animated",
            PIN_MARKER, title, str(duration),
        ]
        try:
            log_f = open(PIN_LOG, "a", encoding="utf-8")
            subprocess.Popen(
                cmd,
                stdout=log_f,
                stderr=log_f,
                start_new_session=True,
                env=env,
            )
        except Exception as e:
            print("desktop pin helper failed:", e)

    def _start_mpvpaper(self, path: Path, mute: bool, loop: bool) -> tuple[bool, str]:
        if not shutil.which("mpvpaper"):
            return False, "mpvpaper nie jest zainstalowany (pacman -S mpvpaper)"
        opts = self._mpv_opts(mute, loop)
        # '*' = all outputs
        cmd = ["mpvpaper", "-o", opts, "*", str(path)]
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self._write_pid(self._proc.pid)
            self._backend = "mpvpaper"
            return True, "mpvpaper"
        except Exception as e:
            return False, f"mpvpaper: {e}"

    def _start_xwinwrap(self, path: Path, mute: bool, loop: bool) -> tuple[bool, str]:
        if not shutil.which("xwinwrap") or not shutil.which("mpv"):
            return False, "Wymagane: xwinwrap i mpv"
        mpv_args = [
            "mpv", "-wid", "WID",
            "--really-quiet",
            "--no-osc",
            "--no-input-default-bindings",
            "--hwdec=auto",
        ]
        if mute:
            mpv_args.append("--no-audio")
        if loop:
            mpv_args.append("--loop-file=inf")
        mpv_args.append(str(path))
        mpv_args = _mpv_argv_supported(mpv_args)
        # xwinwrap -fs -fdt -ni -b -nf -- mpv ...
        cmd = ["xwinwrap", "-fs", "-fdt", "-ni", "-b", "-nf", "--"] + mpv_args
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self._write_pid(self._proc.pid)
            self._backend = "xwinwrap+mpv"
            return True, "xwinwrap+mpv"
        except Exception as e:
            return False, f"xwinwrap: {e}"

    def _start_embedded(
        self,
        paths: list[str],
        *,
        mute: bool,
        loop_file: bool,
        loop_playlist: bool,
    ) -> tuple[bool, str]:
        """mpv --wid into a window that is already a desktop window."""
        from wallora.video_sequence import HOLD_MARKER, write_playlist_m3u

        if not shutil.which("mpv"):
            return False, "mpv nie jest zainstalowany (pacman -S mpv)"
        if not os.environ.get("DISPLAY"):
            return False, "Brak DISPLAY (X11/XWayland)"
        cache = Path(GLib.get_user_cache_dir()) / "wallora"
        cache.mkdir(parents=True, exist_ok=True)
        sock = self._sequence_socket()
        try:
            if sock.exists():
                sock.unlink()
        except OSError:
            pass
        write_playlist_m3u(paths, cache / "sequence.m3u")
        src_root = str(Path(__file__).resolve().parent.parent)
        env = os.environ.copy()
        env["PYTHONPATH"] = src_root + os.pathsep + env.get("PYTHONPATH", "")
        env.pop("WAYLAND_DISPLAY", None)
        env["GDK_BACKEND"] = "x11"
        cmd = [
            sys.executable, "-m", "wallora.animated",
            HOLD_MARKER,
            str(cache / "sequence.m3u"),
            str(sock),
            "1" if mute else "0",
            "inf" if loop_file else "no",
            "inf" if loop_playlist else "no",
        ]
        return self._popen_and_check(
            cmd, env=env, log_name="desktop_hold.log", backend="mpv-desktop",
        )

    def _embedded_window_ok(self) -> bool:
        if self._wait_until_desktop_window(MPV_DESKTOP_TITLE, timeout=2.5):
            return True
        return bool(self._x11_window_ids_by_title(MPV_DESKTOP_TITLE))

    def _start_mpv_desktop(self, path: Path, mute: bool, loop: bool) -> tuple[bool, str]:
        """mpv as X11/XWayland DESKTOP window with reliable infinite loop."""
        if not shutil.which("mpv"):
            return False, "mpv nie jest zainstalowany (pacman -S mpv)"
        if not os.environ.get("DISPLAY"):
            return False, "Brak DISPLAY (X11/XWayland)"

        embedded_ok, embedded_msg = self._start_embedded(
            [str(path)], mute=mute, loop_file=loop, loop_playlist=False,
        )
        if embedded_ok and self._embedded_window_ok():
            return True, embedded_msg
        if embedded_ok or self._proc is not None or self._read_pid():
            self.stop(cancel_restore=False)

        title = MPV_DESKTOP_TITLE
        cmd = [
            "mpv",
            f"--title={title}",
            "--force-window=yes",
            "--really-quiet",
            "--no-osc",
            "--no-input-default-bindings",
            "--no-input-builtin-bindings",
            "--no-input-builtin-dragging",
            "--input-cursor=no",
            "--input-cursor-passthrough",
            "--input-vo-keyboard=no",
            "--cursor-autohide=no",
            "--focus-on=never",
            "--no-border",
            "--geometry=100%x100%+0+0",
            "--panscan=1.0",
            "--x11-name=wallora-desktop",
            "--stop-screensaver=no",
            "--keep-open=yes",
        ]
        # NVIDIA + Vulkan/gpu + XWayland DESKTOP often paints one frozen
        # frame for H.264 MP4 (WebM/VP9 still moved). Plain X11 output
        # actually updates on the desktop layer.
        if self._is_gnome_session():
            cmd.extend(["--vo=x11", "--hwdec=no"])
        else:
            cmd.extend(["--hwdec=auto", "--vo=gpu"])
        if mute:
            cmd.append("--no-audio")
        # Critical: infinite file loop (Gtk MediaFile loop is broken for WebM)
        cmd.append("--loop-file=inf" if loop else "--loop-file=no")
        cmd.append(str(path))
        cmd = _mpv_argv_supported(cmd)

        env = os.environ.copy()
        # Native Wayland mpv is a normal GNOME app window (steals hover/cursor).
        # Force XWayland so we can mark it DESKTOP + click-through.
        env.pop("WAYLAND_DISPLAY", None)
        env["GDK_BACKEND"] = "x11"
        ok, msg = self._popen_and_check(
            cmd, env=env, log_name="mpv.log", backend="mpv-desktop"
        )
        if ok:
            # Must outlive this process: login restore exits right after start.
            # 0 = keep pinning until mpv disappears (GNOME restacks otherwise)
            self._spawn_desktop_pin(title, duration=0)
            self._wait_until_desktop_window(title, timeout=8.0)
            if self._proc is not None and self._proc.poll() is not None:
                return False, "mpv zakończył się tuż po starcie (okno pulpitu)"
        return ok, msg

    def _start_mpv_window(self, path: Path, mute: bool, loop: bool) -> tuple[bool, str]:
        if not shutil.which("mpv"):
            return False, "mpv nie jest zainstalowany (pacman -S mpv)"
        cmd = [
            "mpv",
            "--title=wallora-animated-wallpaper",
            "--force-window=yes",
            "--really-quiet",
            "--no-osc",
            "--no-input-default-bindings",
            "--input-cursor=no",
            "--cursor-autohide=always",
            "--no-border",
            "--geometry=100%x100%+0+0",
            "--fs",
            "--hwdec=auto",
            "--x11-name=wallora-animated",
        ]
        if mute:
            cmd.append("--no-audio")
        if loop:
            cmd.append("--loop-file=inf")
        cmd.append(str(path))
        cmd = _mpv_argv_supported(cmd)
        return self._popen_and_check(cmd, log_name="mpv.log", backend="mpv-window")

    def _start_gtk_player(self, path: Path, mute: bool, loop: bool) -> tuple[bool, str]:
        """
        Detached helper: fullscreen video as X11 _NET_WM_WINDOW_TYPE_DESKTOP
        (via XWayland on GNOME Wayland) so it behaves like wallpaper, not an app.
        """
        helper = Path(__file__).resolve().parent / "animated_player.py"
        if not helper.exists():
            return False, "Brak animated_player.py"

        cmd = [
            sys.executable,
            str(helper),
            "--video", str(path),
            "--backend", "x11-desktop",
            "--mute" if mute else "--no-mute",
            "--loop" if loop else "--no-loop",
        ]

        try:
            env = os.environ.copy()
            src_root = str(Path(__file__).resolve().parent.parent)
            env["PYTHONPATH"] = src_root + os.pathsep + env.get("PYTHONPATH", "")
            # Force XWayland for DESKTOP window type (critical on GNOME Wayland)
            if env.get("DISPLAY"):
                env.pop("WAYLAND_DISPLAY", None)
                env["GDK_BACKEND"] = "x11"

            # Log to file for debugging player issues
            log_path = Path(GLib.get_user_cache_dir()) / "wallora" / "animated_player.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_f = open(log_path, "w", encoding="utf-8")

            self._proc = subprocess.Popen(
                cmd,
                stdout=log_f,
                stderr=log_f,
                start_new_session=True,
                env=env,
            )
            self._write_pid(self._proc.pid)
            self._backend = "gtk-player"
            return True, "gtk-player"
        except Exception as e:
            return False, f"gtk-player: {e}"

    def _set_static_poster(self, poster: Path):
        """Set poster frame as DE static wallpaper (GNOME overview etc.)."""
        try:
            from wallora.wallpaper_setter import WallpaperSetter
            setter = WallpaperSetter()
            # Poster is part of starting an animation — do not treat it as
            # "user chose a static wallpaper" (that would disable autostart).
            setter.set_wallpaper(poster, scaling="fill", stop_animated=False)
        except Exception as e:
            print("Poster set failed:", e)

    # --- pid / state ---

    def _write_pid(self, pid: int):
        PID_FILE.parent.mkdir(parents=True, exist_ok=True)
        PID_FILE.write_text(str(pid), encoding="utf-8")

    def _read_pid(self) -> Optional[int]:
        try:
            if PID_FILE.exists():
                return int(PID_FILE.read_text(encoding="utf-8").strip())
        except Exception:
            pass
        return None

    def _clear_pid(self):
        try:
            if PID_FILE.exists():
                PID_FILE.unlink()
        except Exception:
            pass

    def _pid_alive(self, pid: int) -> bool:
        if sys.platform == "win32":
            # os.kill(pid, 0) on Windows calls TerminateProcess.
            from wallora.win32desk import pid_is_mpv

            return pid_is_mpv(pid)
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return self._pid_is_ours(pid)

    @staticmethod
    def _pid_environ(pid: int) -> dict[str, str]:
        env: dict[str, str] = {}
        try:
            raw = Path(f"/proc/{pid}/environ").read_bytes()
        except OSError:
            return env
        for item in raw.split(b"\0"):
            if b"=" not in item:
                continue
            key_b, _, val_b = item.partition(b"=")
            try:
                env[key_b.decode()] = val_b.decode()
            except UnicodeDecodeError:
                continue
        return env

    @classmethod
    def _pid_belongs_to_current_session(cls, pid: int) -> bool:
        """False for leftover players still running after logout.

        mpv is started in a new session so user systemd keeps it across
        GNOME login. After re-login XAUTHORITY points at a new Mutter
        file and the old window is gone.
        """
        env = cls._pid_environ(pid)
        xauth = env.get("XAUTHORITY")
        if xauth and not Path(xauth).exists():
            return False
        their_d = env.get("DISPLAY")
        our_d = os.environ.get("DISPLAY")
        if their_d and our_d and their_d != our_d:
            return False
        return True

    def _player_visible_on_display(self) -> bool:
        if not os.environ.get("DISPLAY"):
            return False
        return bool(self._x11_window_ids_by_title(MPV_DESKTOP_TITLE))

    def _find_player_pids(self, *, host: bool = False) -> list[int]:
        pids: list[int] = []
        cmd = ["ps", "-eo", "pid,args"]
        if host:
            if not shutil.which("flatpak-spawn"):
                return pids
            cmd = ["flatpak-spawn", "--host", *cmd]
        try:
            out = subprocess.check_output(cmd, text=True, errors="ignore", timeout=8)
        except Exception:
            return pids
        for line in out.splitlines():
            if not _line_is_wallpaper_proc(line):
                continue
            try:
                pid = int(line.split(None, 1)[0])
            except ValueError:
                continue
            if pid != os.getpid():
                pids.append(pid)
        return pids

    @staticmethod
    def _pid_is_ours(pid: int) -> bool:
        """Stale PIDs get reused; only treat living wallora/mpv wallpaper as active."""
        try:
            raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            return False
        cmd = raw.replace(b"\0", b" ").decode("utf-8", "ignore")
        markers = (
            MPV_DESKTOP_TITLE,
            "wallora-animated-wallpaper",
            "wallora.animated_player",
            "animated_player.py",
            "mpvpaper",
            "xwinwrap",
            HOLD_MARKER,
        )
        return any(marker in cmd for marker in markers)

    def _write_state(self, data: dict):
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
        try:
            from wallora.config import Config

            cfg = Config()
            anim = dict(cfg.get("animated", {}) or {})
            anim["last_path"] = data.get("path")
            cfg.set("animated", anim)
        except Exception:
            pass

    def _read_state(self) -> Optional[dict]:
        try:
            if STATE_FILE.exists():
                return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
        return None

    def _fallback_state(self) -> Optional[dict]:
        """Config last_path survives a wiped cache / failed restore."""
        try:
            from wallora.config import Config

            cfg = Config()
            anim = cfg.get("animated", {}) or {}
            path = anim.get("last_path")
            if not path:
                return None
            return {
                "path": path,
                "backend": anim.get("backend") or None,
                "mute": bool(anim.get("mute", True)),
                "loop": bool(anim.get("loop", True)),
                "set_poster": bool(anim.get("set_poster", True)),
            }
        except Exception:
            return None

    def _clear_state(self):
        try:
            if STATE_FILE.exists():
                STATE_FILE.unlink()
        except Exception:
            pass
        try:
            from wallora.config import Config

            cfg = Config()
            anim = dict(cfg.get("animated", {}) or {})
            if "last_path" in anim:
                anim.pop("last_path", None)
                cfg.set("animated", anim)
        except Exception:
            pass

    def _atexit_cleanup(self):
        # Do NOT stop on exit — animated wallpaper should keep running after UI close.
        # Only clear in-memory handle.
        self._proc = None


def log_restore(msg: str) -> None:
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    line = f"{stamp} {msg}\n"
    try:
        RESTORE_LOG.parent.mkdir(parents=True, exist_ok=True)
        with RESTORE_LOG.open("a", encoding="utf-8") as fh:
            fh.write(line)
    except Exception:
        pass
    print(line, end="")


def acquire_restore_lock():
    """Non-blocking lock so two autostart paths do not start two players."""
    RESTORE_LOCK.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        import msvcrt

        fh = open(RESTORE_LOCK, "a+b")
        fh.seek(0)
        if fh.read(1) != b"1":
            fh.seek(0)
            fh.write(b"1")
            fh.flush()
        fh.seek(0)
        try:
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            fh.close()
            return None
        return fh

    import fcntl

    fh = open(RESTORE_LOCK, "a+", encoding="utf-8")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def maintain_x11_desktop_window(title: str, duration: float = 90.0) -> bool:
    """Keep applying desktop / below / click-through hints.

    duration <= 0 means until the player window disappears (GNOME restacks
    XWayland windows if we stop pinning).
    """
    PIN_LOG.parent.mkdir(parents=True, exist_ok=True)
    deadline = None if duration <= 0 else time.time() + max(1.0, duration)
    saw = False
    missing = 0
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        with PIN_LOG.open("a", encoding="utf-8") as fh:
            fh.write(f"{stamp} pin start title={title!r} duration={duration}\n")
    except Exception:
        pass

    while deadline is None or time.time() < deadline:
        if AnimatedWallpaperManager._x11_mark_desktop_by_title(title, timeout=1.2):
            missing = 0
            if not saw:
                saw = True
                try:
                    with PIN_LOG.open("a", encoding="utf-8") as fh:
                        fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} first pin ok\n")
                except Exception:
                    pass
            time.sleep(1.5)
        else:
            missing += 1
            if deadline is None and missing >= 12:
                break
            time.sleep(0.3)

    try:
        with PIN_LOG.open("a", encoding="utf-8") as fh:
            fh.write(
                f"{time.strftime('%Y-%m-%d %H:%M:%S')} pin end saw={saw}\n"
            )
    except Exception:
        pass
    return saw


def _cli(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == HOLD_MARKER:
        from wallora.video_sequence import hold_desktop

        if len(argv) < 6:
            print(
                "Usage: python -m wallora.animated --hold-desktop "
                "PLAYLIST SOCKET MUTE LOOP_FILE LOOP_PLAYLIST",
                file=sys.stderr,
            )
            return 2
        return hold_desktop(*argv[1:6])
    if argv and argv[0] == PIN_MARKER:
        title = argv[1] if len(argv) > 1 else MPV_DESKTOP_TITLE
        try:
            duration = float(argv[2]) if len(argv) > 2 else 90.0
        except ValueError:
            duration = 90.0
        return 0 if maintain_x11_desktop_window(title, duration) else 1
    print(
        "Usage: python -m wallora.animated --pin-desktop [TITLE] [SECONDS]",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(_cli())
