"""Decode synthetic map exports to check timing, placement and GPS gaps."""
import io
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from App import gps_track as gps
from App import map_overlay as overlay
from App import quickcut_core as core


def line_track():
    return gps.Track([gps.Point(i/10, 0, i/100000, 0) for i in range(61)], 6)


class MapTests(unittest.TestCase):
    def test_clip_gaps_and_offline(self):
        tr = gps.Track([gps.Point(i, 0, i/1000, i//3) for i in range(6)], 6)
        with patch("App.map_tiles.get_tile") as tiles:
            video = overlay.MapVideo(overlay.MapOptions(tr), [(1.5, 3.5)], 720, .5, 24)
            renderer = overlay.MapRenderer(video)
            self.assertEqual(video.source_time(3), 3)
            for t in (0, 2.5, 5):
                self.assertIs(renderer.image(t), renderer.background)
            self.assertIsNot(renderer.image(1.5), renderer.background)
            self.assertIsNot(renderer.image(3.5), renderer.background)
            # The gap between GPS runs remains unconnected.
            self.assertGreater(renderer.background.getpixel((video.width//2, video.height//2))[0], 180)
            tiles.assert_not_called()
        with self.assertRaisesRegex(ValueError, "測位点"):
            overlay.MapVideo(overlay.MapOptions(tr), [(2.1, 2.9)], 720, 1, 24)

    def test_roads_are_composited_once_and_fail_explicitly(self):
        raw = io.BytesIO()
        Image.new("RGB", (256, 256), "#abbccd").save(raw, format="PNG")
        video = overlay.MapVideo(overlay.MapOptions(line_track(), roads=True), [(1, 2)], 720, 1, 30)
        with patch("App.map_tiles.get_tile", return_value=raw.getvalue()) as tiles:
            renderer = overlay.MapRenderer(video)
            calls = tiles.call_count
            self.assertGreater(calls, 0)
            self.assertEqual(len(list(video.frames(renderer))), 30)
            self.assertEqual(tiles.call_count, calls)
            self.assertEqual(renderer.background.getpixel((80, 40))[:3], (171, 188, 205))
        with patch("App.map_tiles.get_tile", side_effect=OSError):
            with self.assertRaisesRegex(RuntimeError, "道路地図"):
                overlay.MapRenderer(video)

    def test_compatible_export_and_reordered_timeline(self):
        ff = core.find_ffmpeg()
        def execute(*args):
            return subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-nostdin", *args],
                                  check=True, capture_output=True, timeout=60).stdout

        def marker(path, t):
            # Read just the upper left: only the moving dot can be red.
            data = execute("-ss", str(t), "-i", path, "-vframes", "1", "-vf", "crop=220:160:0:0",
                           "-pix_fmt", "rgb24", "-threads:v", "1", "-f", "rawvideo", "-")
            xs = [i//3 % 220 for i in range(0, len(data), 3)
                  if data[i] > 160 and data[i+1] < 115 and data[i+2] < 110]
            self.assertTrue(xs)
            return sum(xs) / len(xs)

        with tempfile.TemporaryDirectory() as folder:
            src = str(Path(folder, "source.mp4"))
            execute("-f", "lavfi", "-i", "color=c=gray:s=640x360:r=30",
                    "-f", "lavfi", "-i", "anullsrc", "-t", "6", "-c:v", "libx264",
                    "-c:a", "aac", "-threads:v", "2", src)
            info = core.probe(ff, src)
            options = overlay.MapOptions(line_track(), "左上", "大")
            settings = core.EditSettings(segments=[(4, 6), (0, 2)], speed=2, join=True)
            out = str(Path(folder, "mapped"))
            steps, _ = core.build_steps(ff, info, settings, out, map_options=options)
            merged = steps[0].output
            core.Runner().export_steps(steps, [merged], lambda *_: None)
            result = core.probe(ff, merged)
            self.assertEqual((result.vcodec, result.acodec), ("h264", "aac"))
            self.assertAlmostEqual(result.duration, 2, delta=.1)
            for t, source in ((.25, 4.5), (.75, 5.5), (1.25, .5), (1.75, 1.5)):
                self.assertAlmostEqual(marker(merged, t), 8+188*(.095+.81*source/6), delta=5)
            settings.join = False
            settings.mute = True
            settings.crop = (0, 0, 480, 320)
            steps, _ = core.build_steps(ff, info, settings, out, map_options=options)
            core.Runner().export_steps(steps, [s.output for s in steps], lambda *_: None)
            self.assertEqual(len(steps), 2)
            for step in steps:
                self.assertFalse(core.probe(ff, step.output).has_audio)
                self.assertGreater(marker(step.output, .8) - marker(step.output, .2), 65)
            settings.mode = "copy"
            with self.assertRaisesRegex(ValueError, "圧縮"):
                core.build_steps(ff, info, settings, out, map_options=options)
