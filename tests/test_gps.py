"""Synthetic GPMF and local map tests. No camera locations or network access."""
import os
import sys
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from App import gps_track as gps
from App import quickcut
from App import quickcut_core as core
from App.gps_map import project, tk


def klv(key, kind, width, count, data):
    return struct.pack(">4scBH", key, kind, width, count) + data + bytes(-len(data) % 4)


def nested(key, data):
    return klv(key, b"\0", 1, len(data), data)


def packet(modern=True, fix=3):
    stamp = klv(b"STMP", b"J", 8, 1, struct.pack(">Q", 1050000))
    if modern:
        fmt = ">7i2H"
        rows = b"".join(struct.pack(fmt, 10+i, 20+i, 0, 0, 0, 1, 2000+100*i, 100, f)
                        for i, f in enumerate((3, 0, 2)))
        data = (klv(b"TYPE", b"c", 9, 1, b"lllllllSS") +
                klv(b"SCAL", b"l", 4, 9, struct.pack(">9i", 10, 10, 1, 1, 1, 1, 1000, 100, 1)) +
                klv(b"GPS9", b"?", 32, 3, rows))
    else:
        data = (klv(b"GPSF", b"L", 4, 1, struct.pack(">I", fix)) +
                klv(b"SCAL", b"l", 4, 5, struct.pack(">5i", 10, 10, 1, 1, 1)) +
                klv(b"GPS5", b"l", 20, 1, struct.pack(">5i", 10, 20, 0, 0, 0)))
    shutter = (klv(b"STMP", b"J", 8, 1, struct.pack(">Q", 1000000)) +
               klv(b"TSMP", b"L", 4, 1, struct.pack(">I", 90)) +
               klv(b"SHUT", b"f", 4, 30, bytes(120)))
    return nested(b"DEVC", nested(b"STRM", shutter)+nested(b"STRM", stamp+data))


class GPSTests(unittest.TestCase):
    def test_index_and_shutter_clocks_fix_and_scale(self):
        raw = gps._packet(packet(), None, 0, 30)
        indexed = gps._packet(packet(), 2.0, 1.0, 30)
        self.assertEqual(raw, indexed)
        self.assertEqual([p[-1] for p in raw], [True, False, True])
        self.assertAlmostEqual(raw[0][0], 2.05)
        self.assertAlmostEqual(raw[2][0], 2.25)
        self.assertEqual(raw[2][1:3], (1.2, 2.2))
        self.assertFalse(gps._packet(packet(False, 0), 2, 1, 30)[0][-1])
        self.assertTrue(gps._packet(packet(False, 3), 2, 1, 30)[0][-1])
        self.assertFalse(gps._packet(packet()[:23], 2, 1, 30))

    def test_sidecar_timeline_and_gaps(self):
        track = gps.Track([gps.Point(1, 0, 179, 0), gps.Point(2, 0, -179, 0),
                           gps.Point(3, 0, -178, 1)], 4)
        self.assertIsNone(track.position(0))
        self.assertIsNone(track.position(2.5))
        self.assertEqual(abs(track.position(1.5).lon), 180)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "sample"+gps.SUFFIX)
            track.save(path)
            self.assertEqual(gps.read_track(path, "", 4, 30).points, track.points)
            with self.assertRaisesRegex(ValueError, "長さ"):
                gps.read_track(path, "", 1.5, 30)
            with self.assertRaises(ValueError):
                track.save(path.with_suffix(".mp4"))

    @unittest.skipIf(sys.platform.startswith("linux") and not os.environ.get("DISPLAY"), "requires Tk")
    def test_route_selection_and_repeated_visits(self):
        app = quickcut.App()
        try:
            app.tabs.select(app.gps_map)
            app.update()
            m = app.gps_map
            app.info = core.MediaInfo(path="example", duration=10, fps=30)
            m.info = app.info
            points = [gps.Point(t, 0, lon, 0) for t, lon in ((1, 0), (2, .001), (4, .004),
                                                               (7, .001), (8, 0))]
            m.track = gps.Track(points, 10)
            m.projected = [project(p.lat, p.lon) for p in points]
            m.fit()
            x, y = m.screen(*m.projected[1])
            event = SimpleNamespace(x=x, y=y, x_root=0, y_root=0)
            def select_return(menu, *_):
                self.assertEqual(menu.index("end"), 1)
                menu.invoke(1)
            with patch.object(app, "_request_frame"), patch.object(tk.Menu, "tk_popup", select_return):
                m.down(event)
                m.up(event)
                self.assertEqual(app.cur_t, 7)
                app.set_in()
                app.seek(8)
                app.set_out()
            self.assertEqual(app._draft_range(), (7, 8))
            self.assertTrue(m.canvas.find_withtag("cursor"))
            self.assertTrue(m.canvas.find_withtag("bound"))
            self.assertFalse(m.online.get())
        finally:
            app._close_main()
