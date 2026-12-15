"""Set a still picture on the GDM login screen, separate from the desktop.

Preparing the JPEG runs as the user. Installing it into the greeter needs
root, and on this machine root is a FIDO tap (``sudo`` on a pseudo-terminal).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from wallora.utils import is_animated_media

_PACKAGE = Path(__file__).resolve().parent
_EXT_SRC = _PACKAGE / "data" / "login-extension"
_APPLY_SRC = _PACKAGE / "login_apply.py"
_STAGE = Path.home() / ".local" / "share" / "wallora" / "login-stage"


def _in_flatpak() -> bool:
    return Path("/.flatpak-info").exists() or bool(os.environ.get("FLATPAK_ID"))


def _host(argv: list[str]) -> list[str]:
    if _in_flatpak():
        return ["flatpak-spawn", "--host", *argv]
    return argv


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        _host(argv),
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def _render_with_pillow(src: Path, dest: Path) -> None:
    from PIL import Image, ImageOps

    with Image.open(src) as image:
        image = ImageOps.exif_transpose(image)
        if image.mode in {"RGBA", "LA"} or (image.mode == "P" and "transparency" in image.info):
            rgba = image.convert("RGBA")
            base = Image.new("RGB", rgba.size, (0, 0, 0))
            base.paste(rgba, mask=rgba.getchannel("A"))
            image = base
        else:
            image = image.convert("RGB")
        image.save(dest, "JPEG", quality=90, optimize=True)


def _render_with_ffmpeg(src: Path, dest: Path, *, seek: str | None) -> bool:
    cmd = ["ffmpeg", "-y"]
    if seek:
        cmd += ["-ss", seek]
    cmd += ["-i", str(src), "-frames:v", "1", "-q:v", "3", str(dest)]
    proc = _run(cmd)
    return proc.returncode == 0 and dest.is_file() and dest.stat().st_size > 0


def render_login_jpeg(src: Path, dest: Path) -> None:
    """Write one JPEG frame. Video and GIF contribute a single still."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    if is_animated_media(src):
        for seek in ("00:00:01.000", "00:00:00.100", None):
            if _render_with_ffmpeg(src, dest, seek=seek):
                return
        raise RuntimeError("ffmpeg nie wyciągnął klatki z filmu")
    try:
        _render_with_pillow(src, dest)
    except Exception:
        if dest.exists():
            dest.unlink()
        if not _render_with_ffmpeg(src, dest, seek=None):
            raise RuntimeError("nie umiem odczytać tego obrazu") from None
    if not dest.is_file() or dest.stat().st_size < 32:
        raise RuntimeError("pusty obraz")
    with dest.open("rb") as handle:
        if handle.read(3) != b"\xff\xd8\xff":
            raise RuntimeError("wynik nie jest JPEG")


def _stage_files() -> Path:
    ext = _STAGE / "extension"
    ext.mkdir(parents=True, exist_ok=True)
    for name in ("extension.js", "metadata.json", "gdm.css"):
        shutil.copyfile(_EXT_SRC / name, ext / name)
    shutil.copyfile(_APPLY_SRC, _STAGE / "login_apply.py")
    os.chmod(_STAGE / "login_apply.py", 0o644)
    return _STAGE


def _log(text: str) -> None:
    try:
        path = _STAGE.parent / "login-apply.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text[-8000:], encoding="utf-8")
    except OSError:
        pass


def _run_root(args: list[str]) -> tuple[bool, str]:
    stage = _stage_files()
    note = [
        "notify-send",
        "-a",
        "Wallora",
        "Ekran logowania",
        "Dotknij klucza FIDO, żeby zapisać tapetę.",
    ]
    subprocess.Popen(
        _host(note),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    inner = " ".join(
        _quote(part)
        for part in ("/usr/bin/sudo", "/usr/bin/python3", str(stage / "login_apply.py"), *args)
    )
    bash = f"export SHELL=/bin/bash; exec /usr/bin/script -qefc {_quote(inner)} /dev/null"
    proc = subprocess.run(
        _host(["bash", "-c", bash]),
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=180,
    )
    raw = f"{proc.stdout or ''}\n{proc.stderr or ''}".strip()
    _log(raw)
    ok = proc.returncode == 0 and (proc.stdout or "").strip().endswith("OK")
    return ok, raw


def _quote(part: str) -> str:
    import shlex

    return shlex.quote(part)


def _message(ok: bool, raw: str, *, cleared: bool) -> str:
    if ok and cleared:
        return "Ekran logowania wrócił do domyślnego koloru. Widać to po wylogowaniu."
    if ok:
        return "Ekran logowania ma nowy obraz. Pulpit został bez zmian. Widać to po wylogowaniu."
    tail = " ".join(raw.split())[-280:] if raw else "brak komunikatu"
    return f"Nie udało się zapisać ekranu logowania. {tail}"


def set_login_wallpaper(source: Path) -> tuple[bool, str]:
    """Copy ``source`` onto the login screen. Does not touch the desktop.

    On Windows this is the lock screen (Win+L), written per user.
    """
    source = Path(source).expanduser()
    if not source.is_file():
        return False, "Nie ma takiego pliku."
    if sys.platform == "win32":
        from wallora.win32desk import lock_screen_path, set_lock_screen

        dest = lock_screen_path()
        try:
            render_login_jpeg(source, dest)
        except Exception as exc:
            return False, f"Nie udało się przygotować obrazu: {exc}"
        return set_lock_screen(dest)

    stage = _stage_files()
    dest = stage / "login-background.jpg"
    try:
        render_login_jpeg(source, dest)
    except Exception as exc:
        return False, f"Nie udało się przygotować obrazu: {exc}"
    try:
        ok, raw = _run_root(
            ["--image", str(dest), "--extension-dir", str(stage / "extension")]
        )
    except subprocess.TimeoutExpired:
        return False, "Minął czas na dotknięcie klucza FIDO."
    return ok, _message(ok, raw, cleared=False)


def clear_login_wallpaper() -> tuple[bool, str]:
    """Remove the login picture. The desktop wallpaper stays."""
    if sys.platform == "win32":
        from wallora.win32desk import clear_lock_screen

        return clear_lock_screen()
    try:
        ok, raw = _run_root(["--clear"])
    except subprocess.TimeoutExpired:
        return False, "Minął czas na dotknięcie klucza FIDO."
    return ok, _message(ok, raw, cleared=True)
