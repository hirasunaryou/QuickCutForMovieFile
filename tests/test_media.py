"""End-to-end media checks. All images, audio and metadata are generated here."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from App import quickcut_core as core
from App import sequence_core as seq


class MediaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ff = core.find_ffmpeg()
        if not cls.ff:
            raise RuntimeError("FFmpeg is required for media tests.")
        cls.temp = tempfile.TemporaryDirectory(prefix="quickcut-test-")
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)
        cls.src = cls.root / "映像 01.MP4"
        cls.run_ff("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=60000/1001",
                   "-f", "lavfi", "-i", "sine=440", "-t", "1.6", "-filter_threads", "2",
                   "-c:v", "libx265", "-x265-params", "pools=none:frame-threads=1:log-level=error",
                   "-preset", "ultrafast", "-pix_fmt", "yuv420p10le", "-tag:v", "hvc1",
                   "-c:a", "aac", "-timecode", "00:00:00:00", "-metadata", "title=Synthetic", str(cls.src))
        cls.info, cls.frame = core.open_media(cls.ff, str(cls.src), 160, 100)

    @classmethod
    def run_ff(cls, *args):
        return subprocess.run([cls.ff, "-hide_banner", "-loglevel", "error", "-y", *args],
                              check=True, capture_output=True, timeout=90)

    def encode(self, settings, name, info=None):
        steps, temps = core.build_steps(self.ff, info or self.info, settings, str(self.root / name))
        outputs = [step.output for step in steps if step.output not in temps]
        try:
            core.Runner().export_steps(steps, outputs, lambda *_: None)
        finally:
            core.cleanup(temps)
        return outputs

    def test_probe_with_and_without_ffprobe(self):
        self.assertTrue(self.frame.startswith(b"\x89PNG"))
        self.assertEqual(self.info.vcodec, "hevc")
        with patch.object(core, "find_ffprobe", return_value=None):
            info, image = core.open_media(self.ff, str(self.src), 128, 72)
        self.assertEqual((info.width, info.height, info.video_index, info.audio_index), (320, 180, 0, 1))
        self.assertAlmostEqual(info.fps, 59.94, places=2)
        self.assertTrue(image.startswith(b"\x89PNG"))
        self.assertTrue(core.grab_frame_png(self.ff, info.path, info.duration, 128, 72, info))

    def test_compatible_export(self):
        st = core.EditSettings(segments=[(.2, .8)], fit_height=1080, fps_limit=30)
        out, = self.encode(st, "share")
        info = core.probe(self.ff, out)
        self.assertEqual((info.vcodec, info.acodec, info.width, info.height), ("h264", "aac", 320, 180))
        self.assertEqual(info.fps, 30)
        self.assertAlmostEqual(info.duration, .6, delta=.07)
        probe = core.find_ffprobe(self.ff)
        if probe:
            raw = subprocess.check_output([probe, "-v", "error", "-show_streams", "-show_format", "-of", "json", out])
            data = json.loads(raw)
            self.assertEqual([s["codec_type"] for s in data["streams"]], ["video", "audio"])
            self.assertEqual(data["streams"][0]["pix_fmt"], "yuv420p")
            self.assertEqual(data["streams"][1]["channels"], 2)
            self.assertNotIn("title", data["format"].get("tags", {}))
        content = Path(out).read_bytes()
        self.assertLess(content.index(b"moov"), content.index(b"mdat"))
        self.run_ff("-xerror", "-i", out, "-f", "null", "-")

    def test_proxy_and_lossless_cut(self):
        lrv = self.root / "preview.LRV"
        shutil.copy(self.src, lrv)
        info, _ = core.open_media(self.ff, str(lrv), 96, 64)
        out, = self.encode(core.EditSettings(mode="copy", mute=True), "copy", info)
        self.assertEqual(Path(out).suffix, ".mp4")
        result = core.probe(self.ff, out)
        self.assertEqual(result.vcodec, "hevc")
        self.assertFalse(result.has_audio)

    def test_decode_failure_retries_with_next_engine(self):
        probe, engine = core.probe, self.ff
        with patch.object(core, "ffmpeg_engines", return_value=(engine,)), \
             patch.object(core, "probe", side_effect=lambda ff, path: probe(engine, path)), \
             patch.object(core, "grab_frame_png", side_effect=[RuntimeError("decode failed"), self.frame]) as grab:
            _, frame = core.open_media("first-engine", str(self.src), 100, 100)
        self.assertEqual([c.args[0] for c in grab.call_args_list], ["first-engine", engine])
        self.assertEqual(frame, self.frame)

    def test_compare_sequence_and_discontinuous_trim(self):
        st = core.EditSettings(segments=[(.1, .4), (.8, 1.2)], fps=24)
        out, = self.encode(st, "joined")
        self.assertAlmostEqual(core.probe(self.ff, out).duration, .7, delta=.09)
        cs = core.CompareSettings(size=96, labels=("", ""))
        steps, temps = core.build_compare_steps(self.ff, self.info, self.info, cs, st, str(self.root / "split"), None)
        try:
            core.Runner().export_steps(steps, [steps[-1].output], lambda *_: None)
            self.assertEqual(core.probe(self.ff, steps[-1].output).height, 96)
        finally:
            core.cleanup(temps)
        dest = self.root / "sequence.mp4"
        seq.export(self.ff, [self.info, self.info], [], dest, 160, 96, 24, 25, True, None,
                   core.Runner(), lambda *_: None)
        self.assertAlmostEqual(core.probe(self.ff, str(dest)).duration, 3.2, delta=.1)

    def test_failed_export_keeps_existing_file(self):
        dest = self.root / "keep.mp4"
        dest.write_bytes(b"existing")
        step = core.Step([self.ff, "-invalid_option", str(dest)], 1, "test", str(dest))
        with self.assertRaises(RuntimeError):
            core.Runner().export_steps([step], [str(dest)], lambda *_: None)
        self.assertEqual(dest.read_bytes(), b"existing")

    def test_damage_and_thumbnail_messages(self):
        broken = self.root / "broken.mp4"
        broken.write_bytes(b"partial")
        with self.assertRaisesRegex(RuntimeError, "MP4"):
            core.open_media(self.ff, str(broken), 80, 50)
        thumb = self.root / "image.THM"
        with self.assertRaisesRegex(ValueError, "サムネイル"):
            core.probe(self.ff, str(thumb))


if __name__ == "__main__":
    unittest.main()
