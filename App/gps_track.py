"""Local GoPro GPMF tracks in video time. No online services are used here."""
import bisect
from fractions import Fraction
import json
import math
import os
from pathlib import Path
import re
import struct
import subprocess
import tempfile
from typing import NamedTuple

from App import gopro_recovery
from App import quickcut_core as core


SUFFIX = ".quickcut-gps.json"
MAX_GPMF = 8 * 1024 * 1024
TYPES = {"l": "i", "L": "I", "s": "h", "S": "H", "b": "b", "B": "B", "J": "Q",
         "f": "f", "d": "d"}


class Point(NamedTuple):
    time: float
    lat: float
    lon: float
    segment: int


class Track:
    def __init__(self, points, duration):
        self.points = points
        self.duration = duration
        self.times = [p.time for p in points]

    def position(self, t):
        i = bisect.bisect_left(self.times, t)
        if i < len(self.points) and self.times[i] == t:
            return self.points[i]
        if i == 0 or i == len(self.points):
            return None
        a, b = self.points[i-1:i+1]
        if a.segment != b.segment:
            return None
        f = (t-a.time)/(b.time-a.time)
        lon = a.lon + ((b.lon-a.lon+180) % 360-180)*f
        return Point(t, a.lat + (b.lat-a.lat)*f, (lon+180) % 360-180, a.segment)

    def save(self, path):
        data = {"format": "QuickCut GPS 1", "video_seconds": self.duration, "points": self.points}
        path = Path(path)
        if path.suffix.lower() != ".json":
            raise ValueError("GPSファイルの拡張子は .json を指定してください。")
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            name = Path(tmp.name)
        try:
            with name.open("w", encoding="utf-8") as out:
                json.dump(data, out, allow_nan=False, separators=(",", ":"))
            os.replace(name, path)
        finally:
            name.unlink(missing_ok=True)


def _coordinates(lat, lon):
    return math.isfinite(lat) and math.isfinite(lon) and abs(lat) <= 90 and abs(lon) <= 180


def _check_duration(actual, expected):
    if not math.isfinite(actual) or abs(actual-expected) > 0.25:
        raise ValueError("GPSの元動画と再生中の動画の長さが一致しません。同じ撮影区間を選んでください。")


def _read_sidecar(path, duration):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data["format"] != "QuickCut GPS 1":
            raise ValueError
        original_duration = float(data["video_seconds"])
        points = []
        for t, lat, lon, segment in data["points"]:
            p = Point(float(t), float(lat), float(lon), int(segment))
            if not (_coordinates(p.lat, p.lon) and 0 <= p.time <= original_duration + 0.05 and
                    (not points or p.time > points[-1].time)):
                raise ValueError
            points.append(p)
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError("QuickCutのGPSファイルを読み取れませんでした。") from exc
    _check_duration(original_duration, duration)
    return Track(points, duration)


def _entries(data):
    offset = 0
    while offset + 8 <= len(data):
        key, fmt, size, count = struct.unpack_from(">4scBH", data, offset)
        length = size * count
        offset += 8
        if length > len(data)-offset:
            return
        yield key, (fmt, size, count, data[offset:offset+length])
        offset += (length+3) & ~3


def _numbers(entry):
    fmt, _, _, blob = entry
    code = TYPES.get(fmt.decode("ascii", errors="replace"))
    if not code or len(blob) % struct.calcsize(">"+code):
        return ()
    return tuple(x[0] for x in struct.iter_unpack(">"+code, blob))


def _packet(data, start, span, fps):
    """Align sensor clocks to the shutter, or use the MP4 sample timeline."""
    streams = [dict(_entries(stream[3])) for k, dev in _entries(data) if k == b"DEVC"
               for name, stream in _entries(dev[3]) if name == b"STRM"]
    shutter = next((s for s in streams if b"SHUT" in s), {})
    if start is None:
        if b"TSMP" not in shutter or not _numbers(shutter[b"TSMP"]):
            return ()
        start = (_numbers(shutter[b"TSMP"])[0] - shutter[b"SHUT"][2]) / fps
        span = shutter[b"SHUT"][2] / fps
    stream = next((s for s in streams if b"GPS9" in s), None)
    if stream is None:
        stream = next((s for s in streams if b"GPS5" in s), None)
    if not stream or b"SCAL" not in stream:
        return ()
    if b"STMP" in shutter and b"STMP" in stream:
        clocks = [_numbers(s[b"STMP"]) for s in (stream, shutter)]
        if all(clocks):
            offset = (clocks[0][0]-clocks[1][0])/1e6
            if abs(offset) < span:
                start += offset
    if b"TIMO" in stream:
        delay = _numbers(stream[b"TIMO"])
        if delay and math.isfinite(delay[0]):
            start -= delay[0]
    modern = b"GPS9" in stream
    fmt, width, count, blob = stream[b"GPS9" if modern else b"GPS5"]
    layout = stream.get(b"TYPE", (None, None, None, b""))[3].rstrip(b"\0") if modern else fmt*5
    try:
        row = struct.Struct(">"+"".join(TYPES[c] for c in layout.decode("ascii")))
    except (KeyError, UnicodeError):
        return ()
    scales = _numbers(stream[b"SCAL"])
    if len(scales) != (9 if modern else 5) or not all(scales) or row.size != width:
        return ()
    fix_values = _numbers(stream[b"GPSF"]) if b"GPSF" in stream else ()
    fixes = []
    epoch = None
    for i, raw in enumerate(row.iter_unpack(blob)):
        if len(raw) != len(scales):
            return ()
        values = [v/s for v, s in zip(raw, scales)]
        t = start + i * span / count
        if modern:
            utc = values[5]*86400 + values[6]
            if epoch is None:
                epoch = utc
            if 0 <= utc-epoch < span + 0.15:
                t = start + utc-epoch
        fix = values[-1] if modern else (fix_values[0] if fix_values else 0)
        fixes.append((t, values[0], values[1], fix in (2, 3)))
    return fixes


def _shutter_clock(data):
    for key, dev in _entries(data):
        if key == b"DEVC":
            for tag, stream in _entries(dev[3]):
                if tag == b"STRM":
                    fields = dict(_entries(stream[3]))
                    if all(k in fields for k in (b"SHUT", b"STMP", b"TSMP")):
                        clock, count = _numbers(fields[b"STMP"]), _numbers(fields[b"TSMP"])
                        if clock and count:
                            return clock[0], count[0]-fields[b"SHUT"][2]
    return None


def _raw_packets(path, fps, duration):
    # The recovery format stores complete GPMF blocks between video frames.
    with path.open("rb") as f:
        start = gopro_recovery._first_packet(f)
        if start is None:
            return
        f.seek(start)
        frames = 0
        first_clock = pending = None
        while len(head := f.read(16)) == 16 and head.startswith(b"GP"):
            kind, _, length, _, reserved = struct.unpack(">BBIII", head[2:])
            if reserved or not 0 < length <= gopro_recovery.MAX_PACKET or kind not in (0, 4, 5, 6, 15):
                break
            if kind == 15:
                f.seek(204, 1)
            if kind in (0, 15):
                frames += 1
            if kind == 6 and length <= MAX_GPMF:
                data = f.read(length)
                if len(data) != length:
                    break
                # A shared copy can have a different frame rate. Estimate the
                # camera clock from shutter counts before mapping samples to it.
                if first_clock is None or pending is not None:
                    clock = _shutter_clock(data)
                    if pending is None and clock:
                        first_clock, pending = clock, data
                        continue
                    if pending is not None:
                        if clock and clock[0] > first_clock[0]:
                            measured = (clock[1]-first_clock[1])*1e6/(clock[0]-first_clock[0])
                            if measured > 0:
                                rate = min((24000, 30000, 60000, 120000, 240000),
                                           key=lambda n: abs(n/1001-measured)) / 1001
                                if abs(rate-measured) < rate*0.01:
                                    fps = rate
                        yield None, 0, pending, fps
                        pending = None
                yield None, 0, data, fps
            else:
                f.seek(length, 1)
        if pending is not None:
            yield None, 0, pending, fps
        _check_duration(frames / fps, duration)


def _indexed_packets(ffmpeg, path, stream):
    with tempfile.TemporaryDirectory(prefix="quickcut-gps-") as tmp:
        binary = Path(tmp, "samples.bin")
        index = Path(tmp, "timing.txt")
        mapping = ["-map", f"0:{stream}", "-c", "copy"]
        cmd = [ffmpeg, "-v", "error", "-nostdin", "-i", str(path), *mapping, "-f", "data", str(binary),
               *mapping, "-f", "framecrc", str(index)]
        result = subprocess.run(cmd, capture_output=True, creationflags=core.CREATE_NO_WINDOW)
        if result.returncode:
            raise ValueError("センサートラックの読み取りに失敗しました。")
        with binary.open("rb") as packets, index.open(encoding="ascii") as timing:
            clock = None
            for line in timing:
                if line.startswith("#tb "):
                    clock = Fraction(line.split(":", 1)[1].strip())
                if not line.strip() or line.startswith("#"):
                    continue
                fields = line.split(",")
                pts, ticks, length = map(int, fields[2:5])
                if not clock or length < 0:
                    raise ValueError("センサートラックの時刻が不正です。")
                if length > MAX_GPMF:
                    packets.seek(length, 1)
                    continue
                data = packets.read(length)
                if len(data) != length:
                    break
                yield float(pts*clock), float(ticks*clock), data, None


def read_track(path, ffmpeg, duration, fps, *, external=False):
    path = Path(path)
    if path.name.lower().endswith(".json"):
        return _read_sidecar(path, duration)
    banner = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-i", str(path)], capture_output=True,
                            creationflags=core.CREATE_NO_WINDOW, timeout=30).stderr
    match = re.search(rb"Stream #0:(\d+)[^\r\n]*?Data:[^\r\n]*?\(gpmd\s*/", banner)
    if match:
        if external:
            _check_duration(core.probe(ffmpeg, str(path)).duration, duration)
        packets = _indexed_packets(ffmpeg, path, int(match[1]))
    elif b"moov atom not found" in banner and gopro_recovery.supported(path):
        packets = _raw_packets(path, fps, duration)
    else:
        return Track([], duration)
    points = []
    segment = 0
    for start, span, data, camera_fps in packets:
        for t, lat, lon, valid in _packet(data, start, span, camera_fps or fps):
            if not valid or not _coordinates(lat, lon):
                segment += 1
                continue
            if not 0 <= t <= duration or (points and t <= points[-1].time):
                continue
            if points and t - points[-1].time > 2:
                segment += 1
            points.append(Point(round(t, 6), lat, lon, segment))
    return Track(points, duration)
