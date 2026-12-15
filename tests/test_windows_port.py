"""Windows port: style map, launch line, and branches that must not touch GNOME."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from wallora.animated import AnimatedWallpaperManager
from wallora.wallpaper_setter import WallpaperSetter
from wallora.win32desk import command_line, launch_command, wallpaper_style_values


class StyleTests(unittest.TestCase):
    def test_known_modes(self):
        self.assertEqual(wallpaper_style_values("fill"), ("10", "0"))
        self.assertEqual(wallpaper_style_values("fit"), ("6", "0"))
        self.assertEqual(wallpaper_style_values("stretch"), ("2", "0"))
        self.assertEqual(wallpaper_style_values("center"), ("0", "0"))
        self.assertEqual(wallpaper_style_values("tile"), ("0", "1"))
        self.assertEqual(wallpaper_style_values("span"), ("22", "0"))

    def test_blur_is_stretched_canvas(self):
        self.assertEqual(wallpaper_style_values("fit_blur"), ("2", "0"))

    def test_unknown_is_fill(self):
        self.assertEqual(wallpaper_style_values("nope"), ("10", "0"))


class CommandTests(unittest.TestCase):
    def test_spaces_are_quoted(self):
        line = command_line([r"C:\Program Files\mpv\mpv.exe", "--wid=10"])
        self.assertIn(r'"C:\Program Files\mpv\mpv.exe"', line)
        self.assertIn("--wid=10", line)

    def test_launch_uses_hidden_script(self):
        line = launch_command("--restore-animated")
        self.assertIn("wallora-silent.vbs", line)
        self.assertIn("--restore-animated", line)
        self.assertIn("wscript.exe", line.lower())


class BranchTests(unittest.TestCase):
    def test_linux_backend_is_not_windows(self):
        self.assertNotEqual(WallpaperSetter().get_backend_name(), "Windows")
        self.assertNotEqual(AnimatedWallpaperManager().preferred_backend(), "win-desktop")

    def test_windows_names(self):
        with patch.object(sys, "platform", "win32"):
            self.assertEqual(WallpaperSetter().get_backend_name(), "Windows")
            mgr = AnimatedWallpaperManager()
            self.assertEqual(mgr.preferred_backend(), "win-desktop")
            self.assertEqual(mgr.available_backends(), ["win-desktop"])
            self.assertIn("Windows", mgr.get_backend_label())

    def test_setter_stops_video_and_skips_gnome(self):
        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder) / "a.png"
            Image.new("RGB", (4, 4), (8, 8, 8)).save(src)
            setter = WallpaperSetter()
            with patch.object(sys, "platform", "win32"), patch(
                "wallora.win32desk.set_desktop_wallpaper", return_value=True
            ) as desk, patch.object(setter, "_stop_animated_if_running") as stop, patch.object(
                setter, "_set_gnome"
            ) as gnome:
                ok = setter.set_wallpaper(src, scaling="fit")
        self.assertTrue(ok)
        desk.assert_called_once()
        self.assertEqual(desk.call_args.args[1], "fit")
        stop.assert_called_once()
        gnome.assert_not_called()

    def test_login_uses_lock_screen(self):
        from wallora.login_background import clear_login_wallpaper, set_login_wallpaper

        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder) / "in.png"
            dest = Path(folder) / "lock.jpg"
            Image.new("RGB", (6, 4), (20, 30, 40)).save(src)
            with patch.object(sys, "platform", "win32"), patch(
                "wallora.win32desk.lock_screen_path", return_value=dest
            ), patch(
                "wallora.win32desk.set_lock_screen", return_value=(True, "zapisane")
            ) as locked:
                ok, msg = set_login_wallpaper(src)
            self.assertTrue(ok)
            self.assertEqual(msg, "zapisane")
            self.assertTrue(dest.is_file())
            locked.assert_called_once()
            with patch.object(sys, "platform", "win32"), patch(
                "wallora.win32desk.clear_lock_screen", return_value=(True, "czysto")
            ) as cleared:
                ok, msg = clear_login_wallpaper()
            self.assertTrue(ok)
            self.assertEqual(msg, "czysto")
            cleared.assert_called_once()


if __name__ == "__main__":
    unittest.main()
