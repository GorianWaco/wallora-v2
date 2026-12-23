"""One mpv playlist for animated wallpapers.

Each file plays once, then the next starts in the same X11 window. The
window is marked _NET_WM_WINDOW_TYPE_DESKTOP before it is mapped, so GNOME
never shows it as a normal application window. No poster is written, so
Mutter does not fade the wallpaper between clips.
"""
from __future__ import annotations

import json
import os
import random
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

HOLD_MARKER = "--hold-desktop"
PLAYLIST_NAME = "sequence.m3u"
SOCKET_NAME = "mpv-sequence.sock"
WINDOW_TITLE = "wallora-desktop-wallpaper"


def nvidia_decode_available() -> bool:
    """True when the NVIDIA decoder can be opened from this process."""
    return Path("/dev/nvidia0").exists() or Path("/proc/driver/nvidia/version").exists()


def gnome_desktop_output_args() -> list[str]:
    """GPU output for the GNOME XWayland desktop window.

    Default vo=gpu waits on a vsync that this desktop layer often never
    delivers, so the picture crawls. ``display-desync`` keeps presenting.
    ``hwdec=auto`` picks Vulkan for H.264 and then freezes on the first
    frame, so NVIDIA uses NVDEC and other GPUs copy decoded frames.
    """
    args = ["--vo=gpu", "--video-sync=display-desync"]
    if nvidia_decode_available():
        args.append("--hwdec=nvdec")
    else:
        args.append("--hwdec=auto-copy")
    return args

# Mutter checks _NET_WM_STATE_BELOW before the window type. BELOW lifts the
# window into the bottom layer, which is above the desktop layer where
# Desktop Icons NG draws folders and files. The video then covers them.
# Type DESKTOP alone stays in the desktop layer, under those icons.
DESKTOP_NET_WM_STATES = (
    "_NET_WM_STATE_STICKY",
    "_NET_WM_STATE_SKIP_TASKBAR",
    "_NET_WM_STATE_SKIP_PAGER",
)

EMPTY_PLAYLIST = (
    "Otwarta playlista jest pusta. Dodaj tapety "
    "albo wczytaj zapis w sekcji Playlisty."
)


def collect_playlist_paths(
    files: list[str],
    *,
    include_animated: bool,
    is_animated,
) -> tuple[list[str], str]:
    """Paths to play from an open playlist.

    A list of only videos plays even when animated slideshow is off.
    Mixed lists still follow that switch.
    """
    existing = [p for p in files if p]
    if not existing:
        return [], EMPTY_PLAYLIST
    animated = [p for p in existing if is_animated(p)]
    if animated and len(animated) == len(existing):
        return list(existing), ""
    if include_animated:
        return list(existing), ""
    still = [p for p in existing if not is_animated(p)]
    if not still:
        return [], (
            "Na playliście są same filmy. Dodaj obrazy albo włącz wideo "
            "w Preferencjach."
        )
    return still, ""


def order_paths(
    paths: list[str],
    *,
    random_order: bool,
    rng: random.Random | None = None,
) -> list[str]:
    ordered = [p for p in paths if p]
    if random_order and len(ordered) > 1:
        (rng or random).shuffle(ordered)
    return ordered


def write_playlist_m3u(paths: list[str], dest: Path) -> Path:
    """Absolute paths, one per line. mpv reads this as a native playlist."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    lines = ["#EXTM3U"]
    for raw in paths:
        path = str(Path(raw).expanduser())
        if not path or "\n" in path or "\r" in path:
            continue
        lines.append(path)
    dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return dest


def mpv_ipc_request(command: list) -> bytes:
    return (json.dumps({"command": command}, separators=(",", ":")) + "\n").encode()


def parse_mpv_ipc_response(blob: str) -> dict | None:
    """First command reply. Event lines have no ``error`` key."""
    for line in blob.splitlines():
        text = line.strip()
        if not text:
            continue
        try:
            obj = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and "error" in obj:
            return obj
    return None


def mpv_ipc_call(sock: Path, command: list, timeout: float = 0.4) -> dict | None:
    import socket

    if not sock.exists():
        return None
    payload = mpv_ipc_request(command)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(timeout)
            conn.connect(str(sock))
            conn.sendall(payload)
            chunks: list[bytes] = []
            deadline = time.time() + timeout
            while time.time() < deadline:
                try:
                    buf = conn.recv(65536)
                except socket.timeout:
                    break
                if not buf:
                    break
                chunks.append(buf)
                parsed = parse_mpv_ipc_response(b"".join(chunks).decode("utf-8", "replace"))
                if parsed is not None:
                    return parsed
    except OSError:
        return None
    return None


def build_mpv_embed_args(
    *,
    wid: int,
    playlist: Path,
    socket: Path,
    mute: bool,
    loop_file: str,
    loop_playlist: str,
    gnome: bool,
) -> list[str]:
    """mpv renders into an existing window. It must not open its own."""
    cmd = [
        "mpv",
        f"--wid={int(wid)}",
        f"--title={WINDOW_TITLE}",
        "--really-quiet",
        "--no-terminal",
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
        "--panscan=1.0",
        "--x11-name=wallora-desktop",
        "--stop-screensaver=no",
        "--prefetch-playlist=yes",
        "--cache=yes",
        "--keep-open=yes",
        f"--input-ipc-server={socket}",
        f"--loop-file={loop_file}",
        f"--loop-playlist={loop_playlist}",
    ]
    if gnome:
        cmd.extend(gnome_desktop_output_args())
    else:
        cmd.extend(["--hwdec=auto", "--vo=gpu"])
    if mute:
        cmd.append("--no-audio")
    cmd.append(f"--playlist={playlist}")
    return cmd


def _gnome_session() -> bool:
    desk = (os.environ.get("XDG_CURRENT_DESKTOP") or "").lower()
    return "gnome" in desk


def hold_desktop(
    playlist: str,
    socket_path: str,
    mute: str,
    loop_file: str,
    loop_playlist: str,
) -> int:
    """Own the X window for the lifetime of mpv. Exit when mpv exits."""
    opened = _open_desktop_window(WINDOW_TITLE)
    if opened is None:
        print("hold-desktop: nie udało się utworzyć okna X11", file=sys.stderr)
        return 1
    display, x11, wid = opened
    sock = Path(socket_path)
    try:
        if sock.exists():
            sock.unlink()
    except OSError:
        pass

    from wallora.animated import _mpv_argv_supported

    cmd = _mpv_argv_supported(build_mpv_embed_args(
        wid=wid,
        playlist=Path(playlist),
        socket=sock,
        mute=mute == "1",
        loop_file=loop_file if loop_file in ("inf", "no") else "no",
        loop_playlist=loop_playlist if loop_playlist in ("inf", "no") else "no",
        gnome=_gnome_session(),
    ))
    if not shutil.which("mpv"):
        _close_desktop_window(display, x11, wid)
        print("hold-desktop: brak mpv", file=sys.stderr)
        return 1

    env = os.environ.copy()
    env.pop("WAYLAND_DISPLAY", None)
    env["GDK_BACKEND"] = "x11"
    log_path = sock.parent / "mpv.log"
    try:
        log_f = open(log_path, "w", encoding="utf-8")
        log_f.write(" ".join(cmd) + "\n")
        log_f.flush()
    except OSError:
        log_f = subprocess.DEVNULL

    try:
        proc = subprocess.Popen(
            cmd,
            stdout=log_f,
            stderr=log_f,
            env=env,
        )
    except OSError as exc:
        _close_desktop_window(display, x11, wid)
        print(f"hold-desktop: {exc}", file=sys.stderr)
        return 1

    def _stop(_signum, _frame):
        if proc.poll() is None:
            proc.terminate()
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    print(f"hold-desktop: wid={wid} mpv={proc.pid}", file=sys.stderr)

    # mpv can reset window flags after the first frame. Re-pin fast at start.
    started = time.time()
    while proc.poll() is None:
        _pin_desktop_window(display, x11, wid)
        time.sleep(0.1 if time.time() - started < 4.0 else 1.5)

    _close_desktop_window(display, x11, wid)
    return 0 if proc.returncode in (0, None, -15) else int(proc.returncode or 1)


def _x11():
    import ctypes
    import ctypes.util
    from ctypes import (
        CFUNCTYPE,
        Structure,
        byref,
        c_char_p,
        c_int,
        c_long,
        c_uint,
        c_ulong,
        c_void_p,
    )

    lib = ctypes.util.find_library("X11")
    ext = ctypes.util.find_library("Xext")
    if not lib:
        return None
    x11 = ctypes.cdll.LoadLibrary(lib)
    xext = ctypes.cdll.LoadLibrary(ext) if ext else None

    x11.XOpenDisplay.restype = c_void_p
    x11.XOpenDisplay.argtypes = [c_char_p]
    x11.XDefaultScreen.restype = c_int
    x11.XDefaultScreen.argtypes = [c_void_p]
    x11.XDisplayWidth.restype = c_int
    x11.XDisplayWidth.argtypes = [c_void_p, c_int]
    x11.XDisplayHeight.restype = c_int
    x11.XDisplayHeight.argtypes = [c_void_p, c_int]
    x11.XRootWindow.restype = c_ulong
    x11.XRootWindow.argtypes = [c_void_p, c_int]
    x11.XBlackPixel.restype = c_ulong
    x11.XBlackPixel.argtypes = [c_void_p, c_int]
    x11.XCreateSimpleWindow.restype = c_ulong
    x11.XCreateSimpleWindow.argtypes = [
        c_void_p, c_ulong, c_int, c_int, c_uint, c_uint, c_uint, c_ulong, c_ulong,
    ]
    x11.XInternAtom.restype = c_ulong
    x11.XInternAtom.argtypes = [c_void_p, c_char_p, c_int]
    x11.XChangeProperty.argtypes = [
        c_void_p, c_ulong, c_ulong, c_ulong, c_int, c_int, c_void_p, c_int,
    ]
    x11.XStoreName.argtypes = [c_void_p, c_ulong, c_char_p]
    x11.XMapWindow.argtypes = [c_void_p, c_ulong]
    x11.XLowerWindow.argtypes = [c_void_p, c_ulong]
    x11.XDestroyWindow.argtypes = [c_void_p, c_ulong]
    x11.XFlush.argtypes = [c_void_p]
    x11.XSync.argtypes = [c_void_p, c_int]
    x11.XSendEvent.argtypes = [c_void_p, c_ulong, c_int, c_long, c_void_p]
    x11.XCloseDisplay.argtypes = [c_void_p]
    x11.XSetErrorHandler.restype = c_void_p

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

    class XClassHint(Structure):
        _fields_ = [("res_name", c_char_p), ("res_class", c_char_p)]

    class XWMHints(Structure):
        _fields_ = [
            ("flags", c_long),
            ("input", c_int),
            ("initial_state", c_int),
            ("icon_pixmap", c_ulong),
            ("icon_window", c_ulong),
            ("icon_x", c_int),
            ("icon_y", c_int),
            ("icon_mask", c_ulong),
            ("window_group", c_ulong),
        ]

    ignore = CFUNCTYPE(c_int, c_void_p, c_void_p)(lambda _d, _e: 0)
    # Keep the callback alive for the process lifetime.
    x11._wallora_error_handler = ignore
    x11.XSetErrorHandler(ignore)

    x11._XClientMessageEvent = XClientMessageEvent
    x11._XClassHint = XClassHint
    x11._XWMHints = XWMHints
    x11._xext = xext
    return x11


def _open_desktop_window(title: str):
    """Create a fullscreen desktop window and map it only after the type is set."""
    if not os.environ.get("DISPLAY"):
        return None
    x11 = _x11()
    if x11 is None:
        return None
    from ctypes import byref, c_ulong, c_void_p

    display = x11.XOpenDisplay(None)
    if not display:
        return None
    screen = x11.XDefaultScreen(display)
    width = max(1, int(x11.XDisplayWidth(display, screen)))
    height = max(1, int(x11.XDisplayHeight(display, screen)))
    root = x11.XRootWindow(display, screen)
    black = x11.XBlackPixel(display, screen)
    win = x11.XCreateSimpleWindow(
        display, root, 0, 0, width, height, 0, black, black,
    )
    if not win:
        x11.XCloseDisplay(display)
        return None

    def atom(name: str) -> int:
        return x11.XInternAtom(display, name.encode(), 0)

    XA_ATOM = 4
    XA_CARDINAL = 6
    PropModeReplace = 0
    type_desktop = atom("_NET_WM_WINDOW_TYPE_DESKTOP")
    arr = (c_ulong * 1)(type_desktop)
    x11.XChangeProperty(
        display, win, atom("_NET_WM_WINDOW_TYPE"), XA_ATOM, 32, PropModeReplace,
        c_void_p.from_buffer(arr) if False else __import__("ctypes").cast(arr, c_void_p),
        1,
    )
    state_names = DESKTOP_NET_WM_STATES
    states = (c_ulong * len(state_names))(*(atom(name) for name in state_names))
    x11.XChangeProperty(
        display, win, atom("_NET_WM_STATE"), XA_ATOM, 32, PropModeReplace,
        __import__("ctypes").cast(states, c_void_p), len(state_names),
    )
    desk = (c_ulong * 1)(0xFFFFFFFF)
    x11.XChangeProperty(
        display, win, atom("_NET_WM_DESKTOP"), XA_CARDINAL, 32, PropModeReplace,
        __import__("ctypes").cast(desk, c_void_p), 1,
    )
    raw_title = title.encode()
    x11.XStoreName(display, win, raw_title)
    utf8 = atom("UTF8_STRING")
    x11.XChangeProperty(
        display, win, atom("_NET_WM_NAME"), utf8, 8, PropModeReplace,
        __import__("ctypes").cast(
            __import__("ctypes").create_string_buffer(raw_title), c_void_p
        ),
        len(raw_title),
    )
    hint = x11._XClassHint(b"wallora-desktop", b"wallora-desktop")
    try:
        x11.XSetClassHint.argtypes = [c_void_p, c_ulong, c_void_p]
        x11.XSetClassHint(display, win, byref(hint))
    except Exception:
        pass
    wm = x11._XWMHints()
    wm.flags = 1  # InputHint
    wm.input = 0
    try:
        x11.XSetWMHints.argtypes = [c_void_p, c_ulong, c_void_p]
        x11.XSetWMHints(display, win, byref(wm))
    except Exception:
        pass
    # Type and state are set. Only now may the compositor see the window.
    x11.XMapWindow(display, win)
    _pin_desktop_window(display, x11, win)
    x11.XFlush(display)
    x11._kept = (arr, states, desk, hint, wm, raw_title)
    return display, x11, int(win)


def _pin_desktop_window(display, x11, win: int) -> None:
    from ctypes import byref, c_long, c_ulong, c_void_p

    def atom(name: str) -> int:
        return x11.XInternAtom(display, name.encode(), 0)

    root = x11.XRootWindow(display, x11.XDefaultScreen(display))
    ClientMessage = 33
    mask = (1 << 19) | (1 << 20)
    net_state = atom("_NET_WM_STATE")

    def send(action: int, a: int, b: int = 0) -> None:
        ev = x11._XClientMessageEvent()
        ev.type = ClientMessage
        ev.window = win
        ev.message_type = net_state
        ev.format = 32
        ev.data[0] = action
        ev.data[1] = a
        ev.data[2] = b
        ev.data[3] = 1
        ev.data[4] = 0
        x11.XSendEvent(display, root, 0, mask, byref(ev))

    send(1, atom("_NET_WM_STATE_SKIP_TASKBAR"), atom("_NET_WM_STATE_SKIP_PAGER"))
    send(1, atom("_NET_WM_STATE_STICKY"), 0)
    # Drop BELOW if an older player set it. That flag paints over desktop icons.
    send(0, atom("_NET_WM_STATE_BELOW"), atom("_NET_WM_STATE_DEMANDS_ATTENTION"))
    x11.XLowerWindow(display, win)
    xext = getattr(x11, "_xext", None)
    if xext is not None:
        try:
            # ShapeInput = 2, ShapeSet = 0: empty input region, clicks pass through.
            xext.XShapeCombineRectangles.argtypes = [
                c_void_p, c_ulong, c_long, c_long, c_long, c_void_p, c_long, c_long, c_long,
            ]
            xext.XShapeCombineRectangles(display, win, 2, 0, 0, None, 0, 0, 0)
        except Exception:
            pass
    x11.XSync(display, 0)


def _close_desktop_window(display, x11, win: int) -> None:
    try:
        x11.XDestroyWindow(display, win)
        x11.XCloseDisplay(display)
    except Exception:
        pass


def probe_mapped_desktop_window() -> tuple[bool, str]:
    """Map a desktop window, ask xprop, then destroy it. For a manual check."""
    opened = _open_desktop_window(WINDOW_TITLE)
    if opened is None:
        return False, "brak okna"
    display, x11, wid = opened
    try:
        x11.XSync(display, 0)
        time.sleep(0.05)
        if not shutil.which("xprop"):
            return False, f"wid={wid} brak xprop"
        info = subprocess.check_output(
            ["xprop", "-id", hex(wid), "_NET_WM_WINDOW_TYPE", "_NET_WM_STATE"],
            text=True,
            stderr=subprocess.STDOUT,
            timeout=2,
        )
        desktop = "_NET_WM_WINDOW_TYPE_DESKTOP" in info
        skipped = "_NET_WM_STATE_SKIP_TASKBAR" in info
        return desktop and skipped, info.strip()
    except Exception as exc:
        return False, str(exc)
    finally:
        _close_desktop_window(display, x11, wid)
