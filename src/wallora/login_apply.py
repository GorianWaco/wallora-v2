#!/usr/bin/env python3
"""Install or remove the GDM login wallpaper. Root only.

The greeter is a dynamic user with a throwaway home, so the picture has
to live on the system: a JPEG any user can read, a shell extension that
paints it, and a dconf system-db the greeter actually loads.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

EXT_UUID = "wallora-login@gorian"
IMAGE_PATH = Path("/usr/local/share/wallora/login-background.jpg")
EXT_DIR = Path("/usr/share/gnome-shell/extensions") / EXT_UUID
PROFILE_PATH = Path("/etc/dconf/profile/gdm")
UPSTREAM_PROFILE = Path("/usr/share/dconf/profile/gdm")
KEY_DIR = Path("/etc/dconf/db/gdm.d")
KEYFILE_NAME = "90-wallora-login"
KEYFILE_PATH = KEY_DIR / KEYFILE_NAME
MAX_BYTES = 80 * 1024 * 1024
_STRV = re.compile(r"enabled-extensions\s*=\s*\[(.*?)\]", re.DOTALL)
_QUOTED = re.compile(r"""['"]([^'"]+)['"]""")


def merge_profile(existing: str | None, upstream: str) -> str:
    """Keep the shipped greeter profile and make sure system-db:gdm is present."""
    if existing and existing.strip():
        lines = existing.splitlines()
    else:
        lines = [ln for ln in upstream.splitlines() if ln.strip()]

    def _body() -> list[str]:
        return [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")]

    if "user-db:user" not in _body():
        lines.insert(0, "user-db:user")

    if "system-db:gdm" not in _body():
        inserted = False
        rebuilt: list[str] = []
        for ln in lines:
            rebuilt.append(ln)
            if ln.strip() == "user-db:user":
                rebuilt.append("system-db:gdm")
                inserted = True
        if not inserted:
            rebuilt.append("system-db:gdm")
        lines = rebuilt

    if not any(ln.strip().startswith("file-db:") for ln in lines):
        lines.append("file-db:/usr/share/gdm/greeter-dconf-defaults")

    return "\n".join(lines).rstrip() + "\n"


def parse_enabled(text: str) -> list[str]:
    match = _STRV.search(text)
    if not match:
        return []
    found = _QUOTED.findall(match.group(1))
    out: list[str] = []
    for uuid in found:
        if uuid and uuid not in out:
            out.append(uuid)
    return out


def render_keyfile(uuids: list[str]) -> str:
    quoted = ", ".join(f"'{uuid}'" for uuid in uuids)
    return (
        "# Wallora 3: statyczna tapeta ekranu logowania.\n"
        "[org/gnome/shell]\n"
        f"enabled-extensions=[{quoted}]\n"
    )


def collect_other_extensions(key_dir: Path) -> list[str]:
    if not key_dir.is_dir():
        return []
    found: list[str] = []
    for path in sorted(key_dir.iterdir()):
        if not path.is_file() or path.name == KEYFILE_NAME:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        if "\x00" in text:
            continue
        for uuid in parse_enabled(text):
            if uuid not in found:
                found.append(uuid)
    return found


def _under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def assert_safe_jpeg(path: Path) -> Path:
    if path.is_symlink():
        raise ValueError(f"odmowa: {path} jest dowiązaniem")
    resolved = path.resolve(strict=True)
    if not (_under(resolved, Path("/home")) or _under(resolved, Path("/tmp"))):
        raise ValueError(f"odmowa: obraz musi leżeć w /home albo /tmp ({resolved})")
    size = resolved.stat().st_size
    if size <= 0 or size > MAX_BYTES:
        raise ValueError(f"odmowa: rozmiar obrazu {size} B")
    with resolved.open("rb") as handle:
        if handle.read(3) != b"\xff\xd8\xff":
            raise ValueError("odmowa: to nie jest plik JPEG")
    return resolved


def assert_safe_extension(path: Path) -> Path:
    if path.is_symlink():
        raise ValueError(f"odmowa: {path} jest dowiązaniem")
    resolved = path.resolve(strict=True)
    if not (_under(resolved, Path("/home")) or _under(resolved, Path("/tmp"))):
        raise ValueError(f"odmowa: rozszerzenie musi leżeć w /home albo /tmp ({resolved})")
    meta_path = resolved / "metadata.json"
    script_path = resolved / "extension.js"
    if not meta_path.is_file() or not script_path.is_file():
        raise ValueError("odmowa: w katalogu rozszerzenia brakuje metadata.json albo extension.js")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if meta.get("uuid") != EXT_UUID:
        raise ValueError("odmowa: zły uuid rozszerzenia")
    if meta.get("session-modes") != ["gdm"]:
        raise ValueError("odmowa: rozszerzenie wolno włączyć tylko w trybie gdm")
    return resolved


def _write(path: Path, text: str, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def install_extension(source: Path) -> None:
    EXT_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(EXT_DIR, 0o755)
    for name in ("extension.js", "metadata.json", "gdm.css"):
        src = source / name
        if name == "gdm.css" and not src.is_file():
            continue
        dest = EXT_DIR / name
        shutil.copyfile(src, dest)
        os.chmod(dest, 0o644)


def install_image(source: Path) -> None:
    IMAGE_PATH.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(IMAGE_PATH.parent, 0o755)
    tmp = IMAGE_PATH.with_suffix(".jpg.tmp")
    shutil.copyfile(source, tmp)
    os.chmod(tmp, 0o644)
    os.replace(tmp, IMAGE_PATH)


def ensure_profile() -> None:
    existing = PROFILE_PATH.read_text(encoding="utf-8") if PROFILE_PATH.exists() else None
    upstream = ""
    if UPSTREAM_PROFILE.exists():
        upstream = UPSTREAM_PROFILE.read_text(encoding="utf-8")
    _write(PROFILE_PATH, merge_profile(existing, upstream), 0o644)


def write_enabled(include_self: bool) -> None:
    KEY_DIR.mkdir(parents=True, exist_ok=True)
    uuids = [u for u in collect_other_extensions(KEY_DIR) if u != EXT_UUID]
    if include_self:
        uuids.append(EXT_UUID)
    if not uuids:
        if KEYFILE_PATH.exists():
            KEYFILE_PATH.unlink()
        return
    _write(KEYFILE_PATH, render_keyfile(uuids), 0o644)


def dconf_update() -> None:
    subprocess.run(["dconf", "update"], check=True)


def apply_login(image: Path, extension_dir: Path) -> None:
    image = assert_safe_jpeg(image)
    extension_dir = assert_safe_extension(extension_dir)
    install_image(image)
    install_extension(extension_dir)
    ensure_profile()
    write_enabled(True)
    dconf_update()
    print("OK")


def clear_login() -> None:
    if IMAGE_PATH.exists() or IMAGE_PATH.is_symlink():
        IMAGE_PATH.unlink()
    ensure_profile()
    write_enabled(False)
    dconf_update()
    print("OK")


def main(argv: list[str] | None = None) -> int:
    if os.geteuid() != 0:
        print("Wallora: zapis ekranu logowania wymaga sudo.", file=sys.stderr)
        return 1
    parser = argparse.ArgumentParser(description="Tapeta ekranu logowania GDM")
    parser.add_argument("--image", type=Path)
    parser.add_argument("--extension-dir", type=Path)
    parser.add_argument("--clear", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.clear:
            clear_login()
            return 0
        if args.image is None or args.extension_dir is None:
            print("Podaj --image i --extension-dir albo --clear.", file=sys.stderr)
            return 1
        apply_login(args.image, args.extension_dir)
        return 0
    except subprocess.CalledProcessError as exc:
        print(f"dconf update nie powiódł się ({exc.returncode})", file=sys.stderr)
        return 1
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
