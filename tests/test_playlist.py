"""Playlist order and slideshow stepping. No window, no user config."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from wallora.playlist import (
    add_path,
    contains,
    move_path,
    named_delete,
    named_dirty,
    named_items,
    named_names,
    named_rename,
    named_upsert,
    normalize,
    normalize_name,
    normalize_store,
    remove_path,
)
from wallora.slideshow import Slideshow, resolve_slideshow_source


class _Cfg:
    def __init__(self, *, random: bool = False, avoid: bool = True, interval: int = 30):
        self.random = random
        self.avoid = avoid
        self.interval = interval

    def get(self, key, default=None):
        if key == "slideshow.random":
            return self.random
        if key == "slideshow.avoid_recent":
            return self.avoid
        if key == "slideshow.interval_seconds":
            return self.interval
        return default


class PlaylistListTests(unittest.TestCase):
    def test_normalize_drops_blanks_and_duplicates(self):
        self.assertEqual(normalize([" a ", "", "a", "b", "b"]), ["a", "b"])

    def test_add_appends_once(self):
        self.assertEqual(add_path(["a"], "b"), ["a", "b"])
        self.assertEqual(add_path(["a", "b"], "a"), ["a", "b"])

    def test_remove(self):
        self.assertEqual(remove_path(["a", "b", "c"], "b"), ["a", "c"])

    def test_move_swaps_and_stops_at_ends(self):
        self.assertEqual(move_path(["a", "b", "c"], "b", -1), ["b", "a", "c"])
        self.assertEqual(move_path(["a", "b", "c"], "b", 1), ["a", "c", "b"])
        self.assertEqual(move_path(["a", "b"], "a", -1), ["a", "b"])
        self.assertEqual(move_path(["a", "b"], "b", 1), ["a", "b"])

    def test_contains(self):
        self.assertTrue(contains(["a", "b"], "b"))
        self.assertFalse(contains(["a"], "b"))


class NamedPlaylistTests(unittest.TestCase):
    def test_name_collapses_space_and_caps_length(self):
        self.assertEqual(normalize_name("  Wieczór   dom  "), "Wieczór dom")
        self.assertEqual(normalize_name("   "), "")
        self.assertEqual(len(normalize_name("a" * 100)), 80)

    def test_store_keeps_order_and_drops_bad_rows(self):
        store = normalize_store(
            [
                {"name": " A ", "items": ["x", "x", ""]},
                {"name": "A", "items": ["z"]},
                "nope",
                {"name": "", "items": ["y"]},
                {"name": "B", "items": ["y"]},
            ]
        )
        self.assertEqual(named_names(store), ["A", "B"])
        self.assertEqual(named_items(store, "A"), ["x"])

    def test_upsert_inserts_then_replaces_in_place(self):
        store = named_upsert([], "Noc", ["a"])
        store = named_upsert(store, "Dzień", ["b"])
        store = named_upsert(store, "Noc", ["a", "c"])
        self.assertEqual(named_names(store), ["Noc", "Dzień"])
        self.assertEqual(named_items(store, "Noc"), ["a", "c"])

    def test_empty_name_does_not_write(self):
        store = named_upsert([{"name": "Noc", "items": ["a"]}], "  ", ["b"])
        self.assertEqual(named_names(store), ["Noc"])

    def test_rename_and_delete(self):
        store = named_upsert(named_upsert([], "Noc", ["a"]), "Dzień", ["b"])
        renamed, status = named_rename(store, "Noc", "Wieczór")
        self.assertEqual(status, "ok")
        self.assertEqual(named_names(renamed), ["Wieczór", "Dzień"])
        self.assertEqual(named_rename(renamed, "Wieczór", "Wieczór")[1], "same")
        self.assertEqual(named_rename(renamed, "Wieczór", "Dzień")[1], "exists")
        self.assertEqual(named_rename(renamed, "Brak", "X")[1], "missing")
        self.assertEqual(named_rename(renamed, "Wieczór", "  ")[1], "empty")
        self.assertEqual(named_names(named_delete(renamed, "Dzień")), ["Wieczór"])

    def test_dirty_tracks_unsaved_open_list(self):
        store = named_upsert([], "Noc", ["a", "b"])
        self.assertFalse(named_dirty(store, "Noc", ["a", "b"]))
        self.assertTrue(named_dirty(store, "Noc", ["a"]))
        self.assertTrue(named_dirty(store, "", ["a"]))
        self.assertFalse(named_dirty(store, "", []))
        self.assertTrue(named_dirty(store, "Inna", ["a", "b"]))


class ConfigPlaylistTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        cfg_dir = root / "config"
        cache = root / "cache"
        for patch in (
            mock.patch("wallora.config.CONFIG_DIR", cfg_dir),
            mock.patch("wallora.config.CONFIG_FILE", cfg_dir / "config.json"),
            mock.patch("wallora.config.CACHE_DIR", cache),
            mock.patch("wallora.config.THUMB_DIR", cache / "thumbs"),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def test_save_load_rename_delete_roundtrip(self):
        from wallora.config import Config

        cfg = Config()
        cfg.set("playlist", ["/a", "/b"])
        self.assertEqual(cfg.save_named_playlist("  Noc  "), "Noc")
        cfg.add_to_playlist("/c")
        self.assertTrue(cfg.open_playlist_dirty())
        cfg.save_named_playlist("Noc")
        self.assertFalse(cfg.open_playlist_dirty())
        cfg.clear_open_playlist()
        self.assertEqual(cfg.playlist_items(), [])
        self.assertTrue(cfg.load_named_playlist("Noc"))
        self.assertEqual(cfg.playlist_items(), ["/a", "/b", "/c"])
        self.assertEqual(cfg.rename_saved_playlist("Noc", "Wieczór"), "ok")
        self.assertEqual(cfg.open_playlist_name(), "Wieczór")

        again = Config()
        self.assertEqual(again.playlist_names(), ["Wieczór"])
        self.assertEqual(again.open_playlist_name(), "Wieczór")
        self.assertEqual(again.playlist_items(), ["/a", "/b", "/c"])
        self.assertTrue(again.delete_named_playlist("Wieczór"))
        self.assertEqual(again.playlist_names(), [])
        self.assertEqual(again.open_playlist_name(), "")
        self.assertEqual(again.playlist_items(), ["/a", "/b", "/c"])
        self.assertTrue(again.open_playlist_dirty())


class SourceTests(unittest.TestCase):
    def test_explicit_source_wins(self):
        self.assertEqual(
            resolve_slideshow_source({"source": "playlist", "only_favorites": True}),
            "playlist",
        )

    def test_old_checkboxes(self):
        self.assertEqual(resolve_slideshow_source({"only_recent": True}), "recent")
        self.assertEqual(resolve_slideshow_source({"only_favorites": True}), "favorites")
        self.assertEqual(resolve_slideshow_source({}), "all")
        self.assertEqual(
            resolve_slideshow_source({"only_favorites": True, "only_recent": True}),
            "recent",
        )


class OrderPlaybackTests(unittest.TestCase):
    def test_starts_on_first_then_wraps(self):
        show = Slideshow(_Cfg(random=False))
        got: list[str] = []
        show.start(["a", "b", "c"], got.append, interval_seconds=30)
        self.addCleanup(show.stop)
        self.assertEqual(got, ["a"])
        show.advance_next()
        show.advance_next()
        show.advance_next()
        self.assertEqual(got, ["a", "b", "c", "a"])
        show.advance_prev()
        self.assertEqual(got[-1], "c")

    def test_prev_from_first_wraps_to_last(self):
        show = Slideshow(_Cfg(random=False))
        got: list[str] = []
        show.start(["a", "b"], got.append, interval_seconds=30)
        self.addCleanup(show.stop)
        show.advance_prev()
        self.assertEqual(got, ["a", "b"])

    def test_pause_keeps_place(self):
        show = Slideshow(_Cfg(random=False))
        got: list[str] = []
        show.start(["a", "b", "c"], got.append, interval_seconds=30)
        self.addCleanup(show.stop)
        show.pause()
        self.assertFalse(show.is_running)
        self.assertTrue(show.has_session)
        show.advance_next()
        self.assertEqual(got, ["a", "b"])
        show.resume(30)
        self.assertTrue(show.is_running)


class RandomPlaybackTests(unittest.TestCase):
    def test_cycle_is_a_permutation_without_immediate_repeat(self):
        cfg = _Cfg(random=True, avoid=True)
        show = Slideshow(cfg)
        show._order = ["a", "b", "c", "d"]
        seen = [show._step(True) for _ in range(4)]
        self.assertEqual(sorted(seen), ["a", "b", "c", "d"])
        nxt = show._step(True)
        self.assertIn(nxt, show._order)
        self.assertNotEqual(nxt, seen[-1])

    def test_prev_walks_back_through_what_played(self):
        cfg = _Cfg(random=True, avoid=True)
        show = Slideshow(cfg)
        got: list[str] = []
        show.start(["a", "b", "c"], got.append, interval_seconds=30)
        self.addCleanup(show.stop)
        show.advance_next()
        show.advance_next()
        last_three = list(got)
        show.advance_prev()
        show.advance_prev()
        self.assertEqual(got[-2:], [last_three[1], last_three[0]])

    def test_mode_switch_does_not_repeat_the_current_file(self):
        cfg = _Cfg(random=False)
        show = Slideshow(cfg)
        got: list[str] = []
        show.start(["a", "b", "c"], got.append, interval_seconds=30)
        self.addCleanup(show.stop)
        self.assertEqual(got, ["a"])
        cfg.random = True
        show.note_mode_changed()
        show.advance_next()
        self.assertNotEqual(got[-1], "a")
        self.assertIn(got[-1], ["b", "c"])


if __name__ == "__main__":
    unittest.main()
