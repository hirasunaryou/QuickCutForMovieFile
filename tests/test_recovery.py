"""Build a small GP-framed recording from synthetic HEVC and AAC."""
from pathlib import Path
import re
import struct
import subprocess
import tempfile
import unittest

from App import gopro_recovery as recovery
from App import quickcut_core as core


def packet(kind, flags, ticks, data, config=b""):
    return struct.pack(">2sBBIII", b"GP", kind, flags, len(data), ticks, 0) + config + data


def synthetic_recording(ffmpeg, folder):
    raw_video = folder / "test.hevc"
    raw_audio = folder / "test.aac"
    base = [ffmpeg, "-v", "error", "-f", "lavfi", "-i"]
    subprocess.run(base + ["testsrc2=s=128x96:r=30000/1001", "-frames:v", "60", "-c:v", "libx265",
                   "-preset", "ultrafast", "-x265-params",
                   "aud=1:bframes=0:pools=none:frame-threads=1:log-level=error", str(raw_video)], check=True)
    subprocess.run(base + ["sine=frequency=1000:sample_rate=48000", "-t", "2.1", "-ac", "2",
                   "-c:a", "aac", "-f", "adts", str(raw_audio)], check=True)
    pictures, config = [], bytearray()
    for nal in re.split(b"\x00\x00(?:\x00)?\x01", raw_video.read_bytes())[1:]:
        kind = (nal[0] >> 1) & 63
        unit = len(nal).to_bytes(4, "big") + nal
        if kind in (32, 33, 34):
            config.extend(unit.ljust(68, b"\x00"))
        elif kind == 35:
            pictures.append(bytearray(unit))
        elif kind < 32:
            pictures[-1].extend(unit)
    sound, position = [], 0
    adts = raw_audio.read_bytes()
    while position < len(adts):
        head = adts[position:position + 7]
        size = ((head[3] & 3) << 11) | (head[4] << 3) | (head[5] >> 5)
        block = adts[position + 7:position + size]
        if block[0] >> 5 == 1:  # select a stereo CPE rather than the encoder-info tag
            sound.append(block)
        position += size
    payload = bytearray(b"GPRO\x08\0\0\0")
    audio_index = 0
    for i, pic in enumerate(pictures):
        payload.extend(packet(0 if i else 15, 3 if i else 1, 1001, pic, b"" if i else config))
        while audio_index * 1024 / 48000 < (i + 1) * 1001 / 30000:
            payload.extend(packet(4, 0, 1024, sound[audio_index]))
            audio_index += 1
    payload.extend(packet(0, 3, 1001, pictures[-1][:11] + bytes(200)))
    src = folder / "incomplete.mp4"
    src.write_bytes(struct.pack(">I4s4sI4s", 20, b"ftyp", b"mp41", 0, b"mp41")
                    + struct.pack(">I4s", len(payload) + 8, b"mdat") + payload)
    return src


class RecoveryTests(unittest.TestCase):
    def test_missing_index_and_damaged_tail(self):
        ffmpeg = core.find_ffmpeg()
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = synthetic_recording(ffmpeg, folder)
            before = source.read_bytes()
            self.assertTrue(recovery.supported(source))
            with self.assertRaisesRegex(RuntimeError, "MP4"):
                core.probe(ffmpeg, str(source))
            target = folder / "output.mp4"
            runner = core.Runner()
            duration = recovery.recover(ffmpeg, source, target, runner, lambda *_: None)
            self.assertAlmostEqual(duration, 2.002, places=3)
            info, frame = core.open_media(ffmpeg, str(target), 96, 64)
            self.assertTrue(frame.startswith(b"\x89PNG"))
            self.assertEqual((info.vcodec, info.acodec), ("hevc", "aac"))
            self.assertAlmostEqual(info.duration, duration, delta=0.04)
            with self.assertRaises(ValueError):
                recovery.recover(ffmpeg, source, source, runner, lambda *_: None)
            runner.cancel()
            other = folder / "cancelled.mp4"
            with self.assertRaisesRegex(RuntimeError, "中止"):
                recovery.recover(ffmpeg, source, other, runner, lambda *_: None)
            self.assertFalse(other.exists())
            self.assertEqual(source.read_bytes(), before)
            self.assertFalse(recovery.supported(target))
