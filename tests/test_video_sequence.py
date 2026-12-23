"""Video playlist helpers. No window, no display, no user config."""
from __future__ import annotations

import json
import random
import tempfile
import unittest
from pathlib import Path

from wallora.video_sequence import (
    DESKTOP_NET_WM_STATES,
    build_mpv_embed_args,
    collect_playlist_paths,
    gnome_desktop_output_args,
    mpv_ipc_request,
    order_paths,
    parse_mpv_ipc_response,
    write_playlist_m3u,
)


def _video(path: str) -> bool:
    return path.endswith(".mp4")


class PlaylistCollectTests(unittest.TestCase):
    def test_only_videos_play_when_switch_is_off(self):
        files = ["/a/dance.mp4", "/b/jump.mp4"]
        paths, message = collect_playlist_paths(
            files, include_animated=False, is_animated=_video,
        )
        self.assertEqual(paths, files)
        self.assertEqual(message, "")

    def test_mixed_list_keeps_images_when_switch_is_off(self):
        files = ["/a/dance.mp4", "/b/still.jpg"]
        paths, message = collect_playlist_paths(
            files, include_animated=False, is_animated=_video,
        )
        self.assertEqual(paths, ["/b/still.jpg"])
        self.assertEqual(message, "")

    def test_mixed_list_keeps_everything_when_switch_is_on(self):
        files = ["/a/dance.mp4", "/b/still.jpg"]
        paths, message = collect_playlist_paths(
            files, include_animated=True, is_animated=_video,
        )
        self.assertEqual(paths, files)
        self.assertEqual(message, "")

    def test_empty_playlist(self):
        paths, message = collect_playlist_paths(
            [], include_animated=False, is_animated=_video,
        )
        self.assertEqual(paths, [])
        self.assertIn("pusta", message)


class OrderAndPlaylistTests(unittest.TestCase):
    def test_random_order_is_a_permutation(self):
        paths = [f"/clip-{i}.mp4" for i in range(6)]
        ordered = order_paths(paths, random_order=True, rng=random.Random(1))
        self.assertEqual(sorted(ordered), sorted(paths))
        self.assertNotEqual(ordered, paths)

    def test_sequential_order_stays(self):
        paths = ["/a.mp4", "/b.mp4"]
        self.assertEqual(order_paths(paths, random_order=False), paths)

    def test_m3u_uses_absolute_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "sequence.m3u"
            write_playlist_m3u(["/home/gorian/Pulpit/dance.mp4", "/tmp/jump.mp4"], dest)
            text = dest.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("#EXTM3U\n"))
        self.assertIn("/home/gorian/Pulpit/dance.mp4\n", text)
        self.assertIn("/tmp/jump.mp4\n", text)


class DesktopLayerTests(unittest.TestCase):
    def test_below_state_would_cover_desktop_icons(self):
        self.assertNotIn("_NET_WM_STATE_BELOW", DESKTOP_NET_WM_STATES)
        self.assertIn("_NET_WM_STATE_SKIP_TASKBAR", DESKTOP_NET_WM_STATES)
        self.assertIn("_NET_WM_STATE_STICKY", DESKTOP_NET_WM_STATES)


class IpcAndArgsTests(unittest.TestCase):
    def test_ipc_skips_events_and_reads_the_reply(self):
        blob = "\n".join([
            json.dumps({"event": "property-change", "name": "pause"}),
            json.dumps({"error": "success", "data": 1}),
        ])
        reply = parse_mpv_ipc_response(blob)
        self.assertEqual(reply["error"], "success")
        self.assertEqual(reply["data"], 1)

    def test_ipc_request_is_one_json_line(self):
        raw = mpv_ipc_request(["playlist-next", "force"]).decode()
        self.assertTrue(raw.endswith("\n"))
        self.assertEqual(json.loads(raw), {"command": ["playlist-next", "force"]})

    def test_embed_args_play_each_file_once_in_one_window(self):
        cmd = build_mpv_embed_args(
            wid=42,
            playlist=Path("/tmp/sequence.m3u"),
            socket=Path("/tmp/mpv.sock"),
            mute=True,
            loop_file="no",
            loop_playlist="inf",
            gnome=True,
        )
        joined = " ".join(cmd)
        self.assertIn("--wid=42", cmd)
        self.assertIn("--loop-file=no", cmd)
        self.assertIn("--loop-playlist=inf", cmd)
        self.assertIn("--playlist=/tmp/sequence.m3u", cmd)
        self.assertIn("--input-ipc-server=/tmp/mpv.sock", cmd)
        self.assertIn("--vo=gpu", cmd)
        self.assertIn("--video-sync=display-desync", cmd)
        self.assertTrue(
            "--hwdec=nvdec" in cmd or "--hwdec=auto-copy" in cmd,
            cmd,
        )
        self.assertEqual(
            [flag for flag in cmd if flag.startswith("--vo=") or flag.startswith("--hwdec=") or flag.startswith("--video-sync=")],
            gnome_desktop_output_args(),
        )
        self.assertIn("--no-audio", cmd)
        self.assertIn("--keep-open=yes", cmd)
        self.assertNotIn("--force-window", joined)
        self.assertNotIn("keep-open=always", joined)

    def test_single_file_can_still_loop(self):
        cmd = build_mpv_embed_args(
            wid=7,
            playlist=Path("/tmp/one.m3u"),
            socket=Path("/tmp/mpv.sock"),
            mute=True,
            loop_file="inf",
            loop_playlist="no",
            gnome=False,
        )
        self.assertIn("--loop-file=inf", cmd)
        self.assertIn("--loop-playlist=no", cmd)
        self.assertIn("--vo=gpu", cmd)


if __name__ == "__main__":
    unittest.main()
