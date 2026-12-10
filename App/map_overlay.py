"""Render a local GPS inset on the output timeline using a single static basemap."""
from __future__ import annotations

import bisect
from dataclasses import dataclass
import io
import math
from typing import TYPE_CHECKING

from PIL import Image, ImageDraw, ImageFont

from App import map_tiles

if TYPE_CHECKING:
    from App.gps_track import Track


CORNERS = ("右下", "左下", "右上", "左上")
SIZES = {"小": 0.30, "標準": 0.40, "大": 0.52}


def project(lat, lon):
    lat = math.radians(max(-85.05113, min(85.05113, lat)))
    return (lon+180)/360, (1-math.asinh(math.tan(lat))/math.pi)/2


@dataclass(frozen=True)
class MapOptions:
    track: Track
    corner: str = "右下"
    size: str = "標準"
    roads: bool = False


def short_side(info, settings):
    w, h = settings.crop[2:] if settings.crop else (info.width, info.height)
    if settings.fit_height:
        factor = min(1, settings.fit_height / min(w, h), settings.fit_height * 16 / (9 * max(w, h)))
    elif settings.height:
        factor = settings.height / h
    else:
        factor = 1
    return max(2, round(min(w, h) * factor))


def _runs(track, segments):
    """Clip each path separately, interpolating only within continuous GPS fixes."""
    for a, b in segments:
        start = bisect.bisect_right(track.times, a)
        end = bisect.bisect_left(track.times, b)
        points = [track.position(a), *track.points[start:end], track.position(b)]
        run = []
        for point in points:
            if point is None:
                continue
            if run and point.segment != run[-1].segment:
                yield run
                run = []
            run.append(point)
        if run:
            yield run


class MapVideo:
    def __init__(self, options, segments, side, speed, fps):
        self.options = options
        self.segments = tuple(segments)
        self.speed = speed
        self.fps = min(30, fps)
        self.ends = []
        total = 0
        for a, b in segments:
            total += b-a
            self.ends.append(total)
        self.width = max(8, min(768, round(side * SIZES[options.size] / 2)*2))
        self.height = max(6, round(self.width * 0.72 / 2)*2)
        self.margin = round(side * 0.024)
        if options.roads and self.width < 156:
            raise ValueError("道路地図を読みやすく表示するには、地図サイズか出力解像度を上げてください。")
        if not any(True for _ in _runs(options.track, segments)):
            raise ValueError("選択区間にGPSの測位点がありません。区間を変えるか、地図の重ね表示をオフにしてください。")

    def source_time(self, elapsed):
        offset = elapsed * self.speed
        index = bisect.bisect_right(self.ends, offset + 1e-9)
        if index == len(self.ends):
            return self.segments[-1][1]
        start = self.segments[index][0]
        return start + max(0, offset - (self.ends[index-1] if index else 0))

    def input_args(self):
        return ["-f", "rawvideo", "-pix_fmt", "rgba", "-video_size", f"{self.width}x{self.height}",
                "-framerate", f"{self.fps:g}", "-i", "pipe:0"]

    def filter(self):
        x = f"W-w-{self.margin}" if "右" in self.options.corner else str(self.margin)
        y = f"H-h-{self.margin}" if "下" in self.options.corner else str(self.margin)
        return f"[mapbase][1:v]overlay=x={x}:y={y}:eof_action=repeat:format=yuv420[vout]"

    def frames(self, renderer):
        count = math.ceil(self.ends[-1] / self.speed * self.fps)
        for i in range(count):
            yield renderer.image(self.source_time(i / self.fps)).tobytes()


class MapRenderer:
    """Cache the route and tiles. Only the current-position marker moves."""
    def __init__(self, video, cancelled=lambda: False):
        self.video = video
        self.track = video.options.track
        runs = list(_runs(self.track, video.segments))
        self.w, self.h = video.width, video.height
        self.footer = max(13, round(self.w*0.062)) if video.options.roads else 0
        self.map_h = self.h - self.footer
        self.ref = project(runs[0][0].lat, runs[0][0].lon)[0]
        projected = [[self.world(p) for p in run] for run in runs]
        xs, ys = zip(*(xy for run in projected for xy in run))
        self.cx = (min(xs)+max(xs))/2
        self.cy = (min(ys)+max(ys))/2
        padding = self.w*0.095
        fit = min((self.w-2*padding)/max(1e-10, max(xs)-min(xs)),
                  (self.map_h-2*padding)/max(1e-10, max(ys)-min(ys)))
        self.scale = min(256 * 2**(19 if video.options.roads else 21), fit)
        self.background = self._background(projected, cancelled)
        radius = max(2, round(self.w * 0.024))
        self.pin = Image.new("RGBA", (radius*8, radius*8))
        draw = ImageDraw.Draw(self.pin)
        for size, color in ((1, "#942e20"), (0.92, "white"), (0.68, "#eb3d28")):
            d = radius*4
            r = d*size
            draw.ellipse((d-r, d-r, d+r-1, d+r-1), fill=color)
        self.pin = self.pin.resize((radius*2, radius*2), Image.Resampling.LANCZOS)

    def world(self, point):
        x, y = project(point.lat, point.lon)
        return x+round(self.ref-x), y

    def pixel(self, x, y):
        return (self.w/2 + (x-self.cx)*self.scale, self.map_h/2 + (y-self.cy)*self.scale)

    def _roads(self, image, cancelled):
        zoom = max(0, min(19, round(math.log2(self.scale/256))))
        n = 2**zoom
        tile = self.scale/n
        left, top = self.cx*n - self.w/(2*tile), self.cy*n - self.map_h/(2*tile)
        for y in range(max(0, math.floor(top)), min(n, math.ceil(top+self.map_h/tile))):
            for x in range(math.floor(left), math.ceil(left+self.w/tile)):
                if cancelled():
                    raise RuntimeError("中止しました")
                try:
                    data = map_tiles.get_tile(zoom, x % n, y)
                    with Image.open(io.BytesIO(data)) as src:
                        block = src.convert("RGB").resize((math.ceil(2*tile),)*2, Image.Resampling.LANCZOS)
                except (OSError, ValueError) as exc:
                    raise RuntimeError("道路地図を取得できません。通信を確認するか、「道路地図」をオフにして再度書き出してください。") from exc
                image.paste(block, (round((x-left)*tile*2), round((y-top)*tile*2)))

    def _background(self, paths, cancelled):
        w, h = self.w*2, self.h*2
        panel = Image.new("RGBA", (w, h), "#eef4f2")
        draw = ImageDraw.Draw(panel)
        if self.video.options.roads:
            self._roads(panel, cancelled)
            credit = "© OpenStreetMap contributors"
            font = ImageFont.load_default(size=max(12, min(self.footer*1.5, w/16)))
            draw.rectangle((0, self.map_h*2, w, h), fill="white")
            draw.text((w/2, h-self.footer), credit, fill="#203f44", font=font, anchor="mm")
        else:
            grid = max(10, w//8)
            for i in range(grid, w, grid):
                draw.line((i, 0, i, h), fill="#dbe6e3", width=2)
                draw.line((0, i, w, i), fill="#dbe6e3", width=2)
        weight = max(2, round(w*0.013))
        for run in paths:
            line = [(round(x*2), round(y*2)) for x, y in (self.pixel(*p) for p in run)]
            if len(line) > 1:
                draw.line(line, fill="white", width=2*weight, joint="curve")
                draw.line(line, fill="#00756e", width=weight, joint="curve")
            for x, y in (line[0], line[-1]):
                draw.ellipse((x-weight, y-weight, x+weight, y+weight), fill="#004f50",
                             outline="white", width=max(1, weight//3))
        if self.w >= 128:
            self._legend(draw, w)
        radius = round(w*0.045)
        mask = Image.new("L", (w, h))
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, w-1, h-1), radius=radius, fill=255)
        draw.rounded_rectangle((0, 0, w-1, h-1), radius=radius, outline="white", width=max(2, w//130))
        panel.putalpha(mask)
        return panel.resize((self.w, self.h), Image.Resampling.LANCZOS)

    def _legend(self, draw, w):
        unit = w/100
        font = ImageFont.load_default(size=round(max(18, unit*4)))
        x = round(7*unit)
        draw.ellipse((2*unit, 2*unit, 12*unit, 12*unit), fill="#153b42")
        draw.text((x, x), "N", font=font, fill="white", anchor="mm")
        metres_per_px = 40075016.69 / math.cosh((0.5-self.cy)*2*math.pi) / self.scale
        limit = self.w*0.20 * metres_per_px
        base = 10**math.floor(math.log10(limit))
        distance = max(d*base for d in (1, 2, 5) if d*base <= limit)
        length = 2*distance/metres_per_px
        label = f"{distance:g} m" if distance < 1000 else f"{distance/1000:g} km"
        y = self.map_h*2 - unit*4
        x = 4*unit
        draw.line((x, y, x+length, y), fill="white", width=7)
        draw.line((x, y, x+length, y), fill="#173a40", width=3)
        draw.text((x+length+unit*2, y), label, font=font, fill="#173a40",
                  stroke_width=2, stroke_fill="white", anchor="lm")

    def image(self, source_time):
        point = self.track.position(source_time)
        if point is None or not any(a <= source_time <= b for a, b in self.video.segments):
            return self.background
        x, y = self.pixel(*self.world(point))
        result = self.background.copy()
        r = self.pin.width//2
        result.alpha_composite(self.pin, (round(x)-r, round(y)-r))
        return result
