"""Windows desktop: static wallpaper, lock screen, autostart, mpv host window.

Imported on Linux too. Win32 calls stay inside functions so a missing
``windll`` does not break the Linux process.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

# HKCU\...\Run value names
RUN_RANDOM = "Wallora3Random"
RUN_ANIMATED = "Wallora3Animated"
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_CSP_KEY = r"Software\Microsoft\Windows\CurrentVersion\PersonalizationCSP"
_DESKTOP_KEY = r"Control Panel\Desktop"

# (WallpaperStyle, TileWallpaper) as REG_SZ. Microsoft's desktop control panel.
_STYLES: dict[str, tuple[str, str]] = {
    "center": ("0", "0"),
    "tile": ("0", "1"),
    "stretch": ("2", "0"),
    "fit": ("6", "0"),
    "fill": ("10", "0"),
    "span": ("22", "0"),
}


def is_windows() -> bool:
    return sys.platform == "win32"


def wallpaper_style_values(scaling: str) -> tuple[str, str]:
    """Return ``(WallpaperStyle, TileWallpaper)`` for a Wallora scaling name."""
    scaling = (scaling or "fill").lower()
    if scaling.endswith("_blur"):
        return _STYLES["stretch"]
    return _STYLES.get(scaling, _STYLES["fill"])


def command_line(argv: list[str]) -> str:
    return subprocess.list2cmdline(argv)


def _repo_windows_dir() -> Path:
    # src/wallora/win32desk.py → repo/windows
    return Path(__file__).resolve().parent.parent.parent / "windows"


def launch_command(*args: str) -> str:
    """Command line for the Run key. Hidden, with MSYS2's GTK and mpv on PATH."""
    vbs = _repo_windows_dir() / "wallora-silent.vbs"
    if vbs.is_file():
        windir = os.environ.get("SystemRoot", r"C:\Windows")
        wscript = str(Path(windir) / "System32" / "wscript.exe")
        return command_line([wscript, "//B", "//Nologo", str(vbs), *args])

    exe = Path(sys.executable)
    if exe.name.lower() in {"python.exe", "python3.exe"}:
        pythonw = exe.with_name("pythonw.exe")
        if pythonw.is_file():
            exe = pythonw
    if getattr(sys, "frozen", False):
        argv = [str(exe), *args]
    else:
        argv = [str(exe), "-m", "wallora.main", *args]
    return command_line(argv)


def data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    path = Path(base) / "wallora" if base else Path.home() / "AppData" / "Local" / "wallora"
    path.mkdir(parents=True, exist_ok=True)
    return path


def lock_screen_path() -> Path:
    return data_dir() / "lock-screen.jpg"


def _user32():
    import ctypes

    return ctypes.windll.user32


def _winreg():
    import winreg

    return winreg


def set_run_value(name: str, command: str | None) -> bool:
    winreg = _winreg()
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            if command is None:
                try:
                    winreg.DeleteValue(key, name)
                except FileNotFoundError:
                    pass
            else:
                winreg.SetValueEx(key, name, 0, winreg.REG_SZ, command)
        return True
    except OSError as exc:
        print(f"Wallora: autostart Windows: {exc}")
        return False


def get_run_value(name: str) -> str | None:
    winreg = _winreg()
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            value, _typ = winreg.QueryValueEx(key, name)
    except OSError:
        return None
    text = str(value or "").strip()
    return text or None


def _write_desktop_style(style: str, tile: str) -> None:
    winreg = _winreg()
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _DESKTOP_KEY) as key:
        winreg.SetValueEx(key, "WallpaperStyle", 0, winreg.REG_SZ, style)
        winreg.SetValueEx(key, "TileWallpaper", 0, winreg.REG_SZ, tile)


def _prepare_jpeg(src: Path) -> Path:
    """Windows reloads a wallpaper when the path changes. Keep a few copies."""
    from PIL import Image, ImageOps

    folder = data_dir()
    with Image.open(src) as image:
        image = ImageOps.exif_transpose(image)
        if image.mode in {"RGBA", "LA"} or (image.mode == "P" and "transparency" in image.info):
            rgba = image.convert("RGBA")
            base = Image.new("RGB", rgba.size, (0, 0, 0))
            base.paste(rgba, mask=rgba.getchannel("A"))
            image = base
        else:
            image = image.convert("RGB")
        import time

        dest = folder / f"desktop_{time.time_ns()}.jpg"
        image.save(dest, "JPEG", quality=92, optimize=True)
    old = sorted(folder.glob("desktop_*.jpg"), key=lambda p: p.stat().st_mtime)
    for path in old[:-4]:
        try:
            path.unlink()
        except OSError:
            pass
    return dest


def set_desktop_wallpaper(image_path: Path | str, scaling: str = "fill") -> bool:
    """Set the desktop background. Windows copies the file into its theme cache."""
    import ctypes
    from ctypes import wintypes

    src = Path(image_path)
    if not src.is_file():
        return False
    try:
        prepared = _prepare_jpeg(src)
    except Exception as exc:
        print(f"Wallora: nie umiem przygotować tapety: {exc}")
        return False
    style, tile = wallpaper_style_values(scaling)
    try:
        _write_desktop_style(style, tile)
    except OSError as exc:
        print(f"Wallora: styl tapety: {exc}")
        return False

    user32 = _user32()
    user32.SystemParametersInfoW.argtypes = [
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.c_wchar_p,
        ctypes.c_uint,
    ]
    user32.SystemParametersInfoW.restype = wintypes.BOOL
    spi_setdeskwallpaper = 20
    spif_update = 0x01
    spif_sendchange = 0x02
    ok = user32.SystemParametersInfoW(
        spi_setdeskwallpaper, 0, str(prepared), spif_update | spif_sendchange
    )
    return bool(ok)


def current_wallpaper_path() -> Path | None:
    winreg = _winreg()
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _DESKTOP_KEY) as key:
            value, _typ = winreg.QueryValueEx(key, "Wallpaper")
    except OSError:
        return None
    if not value:
        return None
    path = Path(str(value))
    return path if path.is_file() else None


def set_lock_screen(jpeg: Path) -> tuple[bool, str]:
    """Per-user lock screen image. No administrator password.

    Windows 11 sometimes ignores this key. The success text says how to check.
    """
    winreg = _winreg()
    path = str(Path(jpeg).resolve())
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _CSP_KEY) as key:
            winreg.SetValueEx(key, "LockScreenImagePath", 0, winreg.REG_SZ, path)
            winreg.SetValueEx(key, "LockScreenImageUrl", 0, winreg.REG_SZ, path)
            winreg.SetValueEx(key, "LockScreenImageStatus", 0, winreg.REG_DWORD, 1)
    except OSError as exc:
        return False, f"Nie udało się zapisać ekranu blokady: {exc}"
    return True, (
        "Ekran blokady ma nowy obraz. Pulpit został bez zmian. "
        "Sprawdź skrótem Win+L. Jeśli został stary obraz, ta kopia Windowsa "
        "przyjmuje ekran blokady tylko od administratora."
    )


def clear_lock_screen() -> tuple[bool, str]:
    winreg = _winreg()
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _CSP_KEY) as key:
            for name in ("LockScreenImagePath", "LockScreenImageUrl", "LockScreenImageStatus"):
                try:
                    winreg.DeleteValue(key, name)
                except FileNotFoundError:
                    pass
    except OSError as exc:
        return False, f"Nie udało się wyczyścić ekranu blokady: {exc}"
    return True, "Ekran blokady wrócił do obrazu Windowsa. Pulpit został bez zmian."


def primary_monitor_size() -> tuple[int, int]:
    user32 = _user32()
    width = int(user32.GetSystemMetrics(0) or 0)
    height = int(user32.GetSystemMetrics(1) or 0)
    if width < 1 or height < 1:
        return 1920, 1080
    return width, height


def all_monitors() -> list[tuple[int, int, int, int]]:
    """``(x, y, w, h)`` for every monitor, in pixels."""
    import ctypes
    from ctypes import wintypes

    class RECT(ctypes.Structure):
        _fields_ = [
            ("left", ctypes.c_long),
            ("top", ctypes.c_long),
            ("right", ctypes.c_long),
            ("bottom", ctypes.c_long),
        ]

    user32 = _user32()
    found: list[tuple[int, int, int, int]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(RECT), ctypes.c_void_p)
    def _each(_monitor, _hdc, rect, _data):
        box = rect.contents
        found.append((int(box.left), int(box.top), int(box.right - box.left), int(box.bottom - box.top)))
        return True

    user32.EnumDisplayMonitors(None, None, _each, 0)
    if found:
        return found
    width, height = primary_monitor_size()
    return [(0, 0, width, height)]


def find_mpv() -> str | None:
    import shutil

    for name in ("mpv", "mpv.exe", "mpv.com"):
        found = shutil.which(name)
        if found:
            return found
    for candidate in (
        Path(os.environ.get("MSYSTEM_PREFIX", "")) / "bin" / "mpv.exe",
        Path(r"C:\msys64\ucrt64\bin\mpv.exe"),
        Path(r"C:\Program Files\mpv\mpv.exe"),
    ):
        if candidate.is_file():
            return str(candidate)
    return None


def find_wallpaper_window() -> int | None:
    """HWND that lives behind the desktop icons (WorkerW), else Progman.

    mpv's ``--wid`` draws into that window, so the video is a wallpaper
    and icons stay on top. Windows 11 24H2 sometimes skips WorkerW;
    Progman is the fallback and still sits under the icons on most builds.
    """
    import ctypes
    from ctypes import wintypes

    user32 = _user32()
    user32.FindWindowW.restype = ctypes.c_void_p
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowExW.restype = ctypes.c_void_p
    user32.FindWindowExW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
    ]
    user32.SendMessageTimeoutW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_size_t,
        ctypes.c_ssize_t,
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.POINTER(ctypes.c_size_t),
    ]

    progman = user32.FindWindowW("Progman", None)
    if not progman:
        return None
    result = ctypes.c_size_t()
    user32.SendMessageTimeoutW(progman, 0x052C, 0, 0, 0, 1000, ctypes.byref(result))

    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, ctypes.c_void_p, ctypes.c_void_p)
    def _enum(hwnd, _lparam):
        shell = user32.FindWindowExW(hwnd, None, "SHELLDLL_DefView", None)
        if shell:
            nxt = user32.FindWindowExW(None, hwnd, "WorkerW", None)
            if nxt:
                found.append(int(nxt))
        return True

    user32.EnumWindows(_enum, 0)
    if found:
        return found[0]
    return int(progman)


def pid_is_mpv(pid: int) -> bool:
    """True when ``pid`` is still an mpv process. ``os.kill(pid, 0)`` kills on Windows."""
    import ctypes
    from ctypes import wintypes

    if pid <= 0:
        return False
    kernel32 = ctypes.windll.kernel32
    query = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION
    handle = kernel32.OpenProcess(query, False, pid)
    if not handle:
        return False
    try:
        size = wintypes.DWORD(32768)
        buf = ctypes.create_unicode_buffer(size.value)
        kernel32.QueryFullProcessImageNameW.argtypes = [
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.c_wchar_p,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return False
        name = Path(buf.value).name.lower()
    finally:
        kernel32.CloseHandle(handle)
    return name.startswith("mpv") or "wallora" in name


def steam_install_dirs() -> list[Path]:
    if not is_windows():
        return []
    winreg = _winreg()
    found: list[Path] = []
    for hive, subkey in (
        (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Valve\Steam"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Valve\Steam"),
    ):
        try:
            with winreg.OpenKey(hive, subkey) as key:
                value, _typ = winreg.QueryValueEx(key, "SteamPath")
        except OSError:
            continue
        if value:
            found.append(Path(str(value)))
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    found.append(Path(pf86) / "Steam")
    found.append(Path(pf) / "Steam")
    return found
