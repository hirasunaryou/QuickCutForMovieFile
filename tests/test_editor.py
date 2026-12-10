"""Exercise the regular desktop import, timeline and export controls."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from App import quickcut
from App import quickcut_core as core


@unittest.skipIf(sys.platform.startswith("linux") and not os.environ.get("DISPLAY"), "requires a desktop display")
class EditorTests(unittest.TestCase):
    def pump(self, ready):
        deadline = time.monotonic() + 35
        while not ready() and time.monotonic() < deadline:
            self.app.update()
            time.sleep(.02)
        self.assertTrue(ready(), "Timed out waiting for the editor")

    def test_open_play_trim_and_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "サンプル 02.MP4"
            ff = core.find_ffmpeg()
            subprocess.run([ff, "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=192x108:r=24",
                            "-t", "2", "-c:v", "libx264", str(path)], check=True)
            with patch.object(quickcut.messagebox, "showerror") as error:
                self.app = quickcut.App()
                try:
                    self.app.geometry("980x640")
                    self.app.update()
                    self.app.load_file(str(path))
                    self.pump(lambda: self.app.info is not None)
                    self.assertGreater(self.app._photo.width(), 0)
                    self.assertFalse(self.app.settings.winfo_ismapped())
                    self.app.adjust_rate(1)
                    self.assertEqual(self.app.play_rate.get(), "1.25×")
                    self.assertEqual(self.app._collect().speed, 1)
                    self.app.btn_preview.invoke()
                    self.assertEqual(self.app._player.rate, 1.25)
                    self.pump(lambda: self.app.cur_t > .1)
                    self.app.btn_preview.invoke()
                    self.app.seek(.25)
                    self.app.set_in()
                    self.app.step("f+")
                    self.assertAlmostEqual(self.app.cur_t, .25 + 1/24)
                    self.app.seek(.75)
                    self.app.set_out()
                    self.app.show_trim()
                    self.app.update()
                    self.assertTrue(self.app.settings.winfo_ismapped())
                    self.assertEqual(self.app._draft_range(), (.25, .75))
                    self.assertEqual(self.app.cur_t, .75)
                    self.assertFalse(self.app.var_crop_on.get())
                    self.assertIn("1区間", self.app.var_est.get())
                    self.app.btn_export.invoke()
                    self.pump(lambda: bool(self.app.last_outputs) or error.called)
                    error.assert_not_called()
                    out = core.probe(ff, self.app.last_outputs[0])
                    self.assertEqual(out.vcodec, "h264")
                    self.assertAlmostEqual(out.duration, .5, delta=.05)
                    self.assertEqual(out.fps, 24)
                    self.app.open_sequence()
                    self.assertEqual(self.app._sequence_win.infos[0].path, self.app.info.path)
                    self.app._sequence_win.close()
                    self.app.var_in.set("1.5")
                    self.assertIn("終了", self.app.var_est.get())
                    self.app.open_compare()
                    window = self.app._compare_win
                    self.pump(lambda: window.panels[0].info is not None)
                    self.assertIsNotNone(window.panels[0]._photo)
                    window._close()
                finally:
                    self.app._close_main()


if __name__ == "__main__":
    unittest.main()
