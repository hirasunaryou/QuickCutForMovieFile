"""QuickCut core: ffmpeg の検出・動画情報取得・コマンド組み立て・実行。

GUI に依存しないので、単体テストやスクリプトからも利用できる。
"""
from __future__ import annotations

import os
import json
import math
from functools import lru_cache
from fractions import Fraction
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from collections import deque
from dataclasses import dataclass, field, replace
from contextlib import ExitStack
from typing import Callable, Optional

from App import map_overlay

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


# ---------------------------------------------------------------- ffmpeg 検出
def app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


VIDEO_PATTERNS = "*.mp4 *.mov *.m4v *.avi *.mkv *.wmv *.webm *.mts *.m2ts *.3gp *.flv *.lrv"
VIDEO_TYPES = [("動画", VIDEO_PATTERNS + " " + VIDEO_PATTERNS.upper()), ("すべて", "*")]


@lru_cache(maxsize=1)
def ffmpeg_engines() -> tuple[str, ...]:
    """Discover local tools, prioritizing builds with a native HEVC decoder."""
    exe = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    root = app_dir()
    candidates = [os.path.join(root, "ffmpeg", exe), os.path.join(root, "ffmpeg", "bin", exe),
                  os.path.join(root, exe)]
    try:
        import imageio_ffmpeg
        candidates.append(imageio_ffmpeg.get_ffmpeg_exe())
    except (ImportError, RuntimeError, OSError):
        pass
    candidates.append(shutil.which("ffmpeg"))
    supported, others = [], []
    for path in dict.fromkeys(os.path.realpath(p) for p in candidates if p and os.path.isfile(p)):
        try:
            result = _run([path, "-hide_banner", "-decoders"], timeout=6)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0:
            has_hevc = re.search(rb"^\s*V\S*\s+hevc\s", result.stdout, re.M)
            (supported if has_hevc else others).append(path)
    return tuple(supported + others)


def find_ffmpeg() -> Optional[str]:
    return next(iter(ffmpeg_engines()), None)


def open_with_os(path: str):
    """既定のアプリでファイル/フォルダを開く。"""
    if os.name == "nt":
        os.startfile(path)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


def _run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, creationflags=CREATE_NO_WINDOW, **kw)


_filter_cache: dict = {}


def has_filter(ffmpeg: str, name: str) -> bool:
    if ffmpeg not in _filter_cache:
        r = _run([ffmpeg, "-hide_banner", "-filters"])
        _filter_cache[ffmpeg] = r.stdout.decode("utf-8", errors="replace")
    return re.search(rf"\s{re.escape(name)}\s", _filter_cache[ffmpeg]) is not None


def find_font() -> Optional[str]:
    """ラベル描画用の日本語フォントを探す。"""
    cands = []
    if os.name == "nt":
        fd = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
        cands = [os.path.join(fd, n) for n in ("meiryo.ttc", "YuGothM.ttc", "YuGothR.ttc", "msgothic.ttc",
                                               "arial.ttf")]
    elif sys.platform == "darwin":
        cands = ["/System/Library/Fonts/ヒラギノ角ゴシック W3.ttc", "/System/Library/Fonts/Helvetica.ttc"]
    else:
        try:
            r = _run(["fc-match", "-f", "%{file}", "sans:lang=ja"])
            if r.stdout:
                cands.append(r.stdout.decode().strip())
        except Exception:
            pass
    return next((c for c in cands if os.path.isfile(c)), None)


# ---------------------------------------------------------------- 時刻ユーティリティ
def fmt_time(t: float, ms: bool = True) -> str:
    t = max(0.0, float(t))
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t - h * 3600 - m * 60
    return f"{h:02d}:{m:02d}:{s:05.2f}" if ms else f"{h:02d}:{m:02d}:{int(s):02d}"


def parse_time(text: str) -> float:
    """'90' / '1:30' / '00:01:30.5' を秒に変換。不正なら ValueError。"""
    text = text.strip().replace("：", ":")
    if not text:
        raise ValueError("空の時刻")
    parts = text.split(":")
    if len(parts) > 3:
        raise ValueError(text)
    sec = 0.0
    for p in parts:
        sec = sec * 60 + float(p)
    if not math.isfinite(sec) or sec < 0:
        raise ValueError(text)
    return sec


# ---------------------------------------------------------------- 動画情報
@dataclass
class MediaInfo:
    path: str
    duration: float = 0.0
    width: int = 0
    height: int = 0
    fps: float = 30.0
    has_audio: bool = False
    vcodec: str = "?"
    acodec: str = ""
    size_bytes: int = 0
    bitrate_kbps: int = 0
    rotation: int = 0
    video_index: Optional[int] = None
    audio_index: Optional[int] = None
    engine: str = ""

    def video_spec(self, input_index=0):
        return f"{input_index}:{self.video_index}" if self.video_index is not None else f"{input_index}:V:0"

    def audio_spec(self, input_index=0):
        return f"{input_index}:{self.audio_index}" if self.audio_index is not None else f"{input_index}:a:0"

    def summary(self) -> str:
        mb = self.size_bytes / 1024 / 1024
        a = f"音声 {self.acodec}" if self.has_audio else "音声なし"
        return (f"{self.width}x{self.height}  {self.fps:.2f}fps  {fmt_time(self.duration)}  "
                f"{self.vcodec} / {a}  {mb:.1f}MB  ({self.bitrate_kbps}kbps)")

    def short(self) -> str:
        return f"{self.width}x{self.height} {self.fps:.0f}fps {fmt_time(self.duration)}"


@lru_cache(maxsize=8)
def find_ffprobe(ffmpeg):
    exe = 'ffprobe.exe' if os.name == 'nt' else 'ffprobe'
    for path in dict.fromkeys((os.path.join(os.path.dirname(ffmpeg), exe), shutil.which('ffprobe'))):
        if path and os.path.isfile(path):
            try:
                if _run([path, '-version'], timeout=5).returncode == 0:
                    return path
            except (OSError, subprocess.TimeoutExpired):
                pass
    return None


def _number(value):
    try:
        n = float(Fraction(str(value)))
        return n if math.isfinite(n) else 0.0
    except (ValueError, ZeroDivisionError, OverflowError):
        return 0.0


def _info_from_json(path, data):
    streams = data.get('streams', [])
    videos = [s for s in streams if s.get('codec_type') == 'video'
              and not any(s.get('disposition', {}).get(flag) for flag in ('attached_pic', 'timed_thumbnails', 'still_image'))
              and _number(s.get('width')) >= 2 and _number(s.get('height')) >= 2]
    if not videos:
        return None
    video = max(videos, key=lambda s: (s['width'] * s['height'], s.get('disposition', {}).get('default', 0)))
    audio = next((s for s in streams if s.get('codec_type') == 'audio'), None)
    fmt = data.get('format', {})
    rotation = next((s['rotation'] for s in video.get('side_data_list', []) if 'rotation' in s),
                    video.get('tags', {}).get('rotate', 0))
    return MediaInfo(path=path, width=video['width'], height=video['height'],
                     duration=_number(video.get('duration')) or _number(fmt.get('duration')),
                     fps=_number(video.get('avg_frame_rate')) or _number(video.get('r_frame_rate')) or 30.0,
                     rotation=round(_number(rotation)) % 360, vcodec=video.get('codec_name', '?'),
                     video_index=video['index'], has_audio=audio is not None,
                     audio_index=audio['index'] if audio else None, acodec=audio.get('codec_name', '?') if audio else '',
                     bitrate_kbps=int(_number(fmt.get('bit_rate')) / 1000))


_STREAM = re.compile(r'^\s*Stream #0:(\d+)(?:\[[^\]]*\])?(?:\([^)]*\))?\s*:\s*(Video|Audio|Data|Subtitle|Attachment|Unknown):', re.M)


def _info_from_banner(path, text):
    entries = list(_STREAM.finditer(text))
    videos = []
    info = MediaInfo(path=path)
    m = re.search(r'Duration:\s*(\d+):(\d+):([\d.]+)', text)
    if m:
        info.duration = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])
    m = re.search(r'bitrate:\s*(\d+)\s*kb/s', text)
    if m:
        info.bitrate_kbps = int(m[1])
    for i, match in enumerate(entries):
        block = text[match.end():entries[i+1].start() if i+1 < len(entries) else len(text)]
        line = block.split('\n', 1)[0]
        codec = re.match(r'\s*([\w-]+)', line)
        codec = codec[1] if codec else '?'
        if match[2] == 'Audio' and not info.has_audio:
            info.has_audio, info.audio_index, info.acodec = True, int(match[1]), codec
        if match[2] != 'Video' or any(flag in line.lower() for flag in ('attached pic', 'timed thumbnails', 'still image')):
            continue
        # Ignore codec tags such as 0x31637668 and SAR/DAR values.
        size = re.search(r'(?:^|[ ,])([1-9]\d{0,4})x([1-9]\d{0,4})(?=$|[\s,\[\(])', line)
        if not size:
            continue
        width, height = int(size[1]), int(size[2])
        fps = re.search(r'([\d.]+)\s*fps\b', line) or re.search(r'([\d.]+)\s*tbr\b', line)
        rot = re.search(r'rotation of\s*([-+\d.]+)\s*degrees', block) or re.search(r'rotate\s*:\s*([-+\d.]+)', block)
        videos.append(((width*height, int('(default)' in line)), int(match[1]), codec, width, height,
                       (_number(fps[1]) if fps else 0) or 30.0, round(_number(rot[1])) % 360 if rot else 0))
    if not videos:
        return None
    _, info.video_index, info.vcodec, info.width, info.height, info.fps, info.rotation = max(videos, key=lambda v: v[0])
    return info


def _media_error(path, detail):
    lower = detail.lower()
    if 'moov atom not found' in lower or 'partial file' in lower:
        hint = 'MP4の管理情報を読めません。元のカードを保管し、別の場所にコピーしたMP4でもお試しください。元のコピーや同じ撮影のLRVがあれば、映像が残っている場合があります。'
    elif 'decoder' in lower or 'not implemented' in lower:
        hint = '映像をデコードできません。HEVC対応のFFmpegを使用してください。READMEの「GoPro動画」を参照してください。'
    else:
        hint = '映像を読み取れません。撮影した元のMP4をPCにコピーしてから開いてください。'
    return RuntimeError(f'{os.path.basename(path)}\n{hint}\n\nFFmpeg詳細:\n{detail.strip()[-900:]}')


def probe(ffmpeg: str, path: str) -> MediaInfo:
    path = os.path.abspath(path)
    ext = os.path.splitext(path)[1].lower()
    if ext in ('.thm', '.360'):
        hint = 'THMはサムネイルです。同じ撮影のMP4を開いてください。' if ext == '.thm' else '360度動画は先に通常のMP4に変換してください。'
        raise ValueError(hint)
    if not os.path.isfile(path):
        raise RuntimeError('ファイルが見つかりません。SDカードからPCにコピーしてから開いてください。')
    info = None
    try:
        ffprobe = find_ffprobe(ffmpeg)
        if ffprobe:
            try:
                r = _run([ffprobe, '-v', 'error', '-show_streams', '-show_format', '-of', 'json', path], timeout=20)
            except (OSError, subprocess.TimeoutExpired):
                r = None
            if r is not None and r.returncode == 0:
                try:
                    info = _info_from_json(path, json.loads(r.stdout))
                except (ValueError, KeyError, TypeError):
                    pass
        if info is None or info.duration <= 0:
            r = _run([ffmpeg, '-hide_banner', '-nostdin', '-i', path], timeout=20)
            text = r.stderr.decode('utf-8', errors='replace')
            info = _info_from_banner(path, text)
            if info is None or info.duration <= 0:
                raise _media_error(path, text)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError('動画情報の読み取りがタイムアウトしました。PCのローカルフォルダにコピーして再度開いてください。') from e
    if info.rotation in (90, 270):
        info.width, info.height = info.height, info.width
    info.engine = ffmpeg
    info.size_bytes = os.path.getsize(path)
    return info


def grab_frame_png(ffmpeg: str, path: str, t: float, max_w: int, max_h: int, info=None) -> bytes:
    """Decode only the selected video, using bounded CPU threads and retries."""
    vf = (f"scale='min({max_w},iw)':'min({max_h},ih)':force_original_aspect_ratio=decrease,format=rgb24")
    pos = max(0, t)
    if info and info.duration:
        pos = min(pos, max(0, info.duration - 1 / max(1, info.fps)))
    last = ''
    # Starting without a seek also handles MP4 files with an incomplete seek index.
    seeks = [[ '-ss', f'{at:.6f}' ] if at else [] for at in dict.fromkeys((pos, max(0, pos - .25)))]
    for seek in seeks:
        cmd = [ffmpeg, '-hide_banner', '-nostdin', '-loglevel', 'error', '-filter_threads', '2',
               '-threads', '4', *seek, '-i', path, '-map', info.video_spec() if info else '0:V:0',
               '-an', '-sn', '-dn', '-frames:v', '1', '-vf', vf, '-c:v', 'png', '-threads:v', '1',
               '-f', 'image2pipe', 'pipe:1']
        try:
            r = _run(cmd, timeout=20)
        except subprocess.TimeoutExpired as e:
            raise RuntimeError('プレビューの読み取りがタイムアウトしました。動画をPCにコピーして再度お試しください。') from e
        if r.returncode == 0 and r.stdout.startswith(b'\x89PNG\r\n\x1a\n'):
            return r.stdout
        last = r.stderr.decode('utf-8', errors='replace') or last
    raise _media_error(path, last or '指定位置に表示できるフレームがありません。')


def open_media(preferred: str, path: str, width: int, height: int):
    """Probe and decode with the same engine before accepting the file."""
    errors = []
    for engine in dict.fromkeys((preferred, *ffmpeg_engines())):
        try:
            info = probe(engine, path)
            frame = grab_frame_png(engine, info.path, 0, width, height, info)
            return info, frame
        except (RuntimeError, OSError) as exc:
            errors.append(f"{os.path.basename(engine)}\n{exc}")
    raise RuntimeError("\n\n".join(errors))


def compare_engine(preferred: str, a: MediaInfo, b: MediaInfo) -> str:
    if a.engine == b.engine:
        return a.engine or preferred
    for engine in dict.fromkeys((a.engine or preferred, b.engine or preferred, *ffmpeg_engines())):
        try:
            for info in (a, b):
                if info.engine != engine:
                    grab_frame_png(engine, info.path, 0, 64, 64, info)
            return engine
        except (RuntimeError, OSError):
            continue
    raise ValueError("両方の映像を読めるFFmpegがありません。先に片方をH.264で書き出してください。")


# ---------------------------------------------------------------- 編集設定
@dataclass
class EditSettings:
    segments: list = field(default_factory=list)  # [(start, end), ...] 空なら全体
    join: bool = True                  # True: 区間を結合して1ファイル / False: 区間ごとに別ファイル
    crop: Optional[tuple] = None       # (x, y, w, h) 元動画（回転後）の座標
    height: Optional[int] = None       # 出力の高さ（縦横比維持）。None=元のまま
    fps: Optional[float] = None        # None=元のまま
    speed: float = 1.0                 # 2.0=2倍速, 0.5=スロー
    mute: bool = False
    mode: str = "crf"                  # "crf" | "size" | "copy"
    crf: int = 26
    target_mb: float = 10.0
    codec: str = "libx264"             # "libx264" | "libx265"
    preset: str = "medium"
    audio_kbps: int = 128
    fit_height: Optional[int] = None    # Landscape bounding box; swap the bounds for portrait.
    fps_limit: Optional[float] = None


@dataclass
class Step:
    cmd: list
    out_duration: float
    label: str
    output: str
    inset: map_overlay.MapVideo | None = None


def atempo_chain(speed: float) -> str:
    parts = []
    s = speed
    while s > 2.0:
        parts.append(2.0)
        s /= 2.0
    while s < 0.5:
        parts.append(0.5)
        s /= 0.5
    parts.append(s)
    return ",".join(f"atempo={p:.6f}" for p in parts)


def _even(v: float) -> int:
    return max(2, int(v) // 2 * 2)


def video_filters(info: MediaInfo, st: EditSettings) -> list:
    f = []
    if st.crop:
        x, y, w, h = st.crop
        w, h = _even(w), _even(h)
        x = max(0, min(int(x), info.width - w))
        y = max(0, min(int(y), info.height - h))
        f.append(f"crop={w}:{h}:{x}:{y}")
    if st.fit_height:
        short = _even(st.fit_height)
        long = _even(round(short * 16 / 9))
        f.append(f"scale=w='min(iw,if(gte(iw,ih),{long},{short}))':"
                 f"h='min(ih,if(gte(iw,ih),{short},{long}))':"
                 "force_original_aspect_ratio=decrease:force_divisible_by=2:out_range=tv")
    elif st.height:
        f.append(f"scale=-2:{_even(st.height)}:flags=lanczos:out_range=tv")
    else:
        f.append("scale=out_range=tv")
    if abs(st.speed - 1.0) > 1e-6:
        f.append(f"setpts=PTS/{st.speed:.6f}")
    out_fps = st.fps or (info.fps if abs(st.speed - 1.0) > 1e-6 else None)
    if st.fps_limit is not None:
        out_fps = min(info.fps, st.fps_limit)
    if out_fps:
        f.append(f"fps={out_fps:g}")
    f.extend(["pad=ceil(iw/2)*2:ceil(ih/2)*2", "format=yuv420p"])
    return f


def audio_filters(st: EditSettings) -> list:
    return [atempo_chain(st.speed)] if abs(st.speed - 1.0) > 1e-6 else []


def use_audio(info: MediaInfo, st: EditSettings) -> bool:
    return info.has_audio and not st.mute and st.speed <= 100


def norm_segments(info: MediaInfo, st: EditSettings) -> list:
    segs = st.segments or [(0.0, info.duration)]
    out = []
    for a, b in segs:
        a = max(0.0, min(a, info.duration))
        b = max(0.0, min(b, info.duration)) if info.duration else b
        if b > a:
            out.append((a, b))
    if not out:
        raise ValueError("有効な区間がありません（終了 > 開始 にしてください）。")
    return out


def output_duration(info: MediaInfo, st: EditSettings, segs=None) -> float:
    segs = segs if segs is not None else norm_segments(info, st)
    total = sum(b - a for a, b in segs)
    return total if st.mode == "copy" else total / st.speed


def _encode_args(st: EditSettings, out_dur: float, audio: bool) -> list:
    args = ["-map_metadata", "-1", "-map_chapters", "-1", "-c:v", st.codec, "-preset", st.preset, "-threads:v", "4"]
    if st.mode == "size":
        total_kbps = st.target_mb * 8 * 1024 / max(out_dur, 0.1)
        v_kbps = max(50, int((total_kbps - (st.audio_kbps if audio else 0)) * 0.95))
        args += ["-b:v", f"{v_kbps}k", "-maxrate", f"{int(v_kbps * 1.5)}k", "-bufsize", f"{v_kbps * 2}k"]
    else:
        args += ["-crf", str(st.crf)]
    if st.codec == "libx265":
        args += ["-tag:v", "hvc1"]
    else:
        args += ["-profile:v", "main", "-tag:v", "avc1"]
    if audio:
        args += ["-c:a", "aac", "-profile:a", "aac_low", "-ac", "2", "-ar", "48000", "-b:a", f"{st.audio_kbps}k"]
    else:
        args += ["-an"]
    return args + ["-write_tmcd", "0", "-movflags", "+faststart"]


def _common_head(ffmpeg):
    return [ffmpeg, "-hide_banner", "-y", "-nostats", "-filter_threads", "2", "-filter_complex_threads", "2", "-progress", "pipe:1", "-loglevel", "error"]


def build_steps(ffmpeg: str, info: MediaInfo, st: EditSettings, out_base: str, *, map_options=None):
    """書き出し手順を返す。 -> (steps, temp_files)

    out_base: 拡張子なしの出力パス（例 C:/x/video_edit）。
    """
    ffmpeg = info.engine or ffmpeg
    segs = norm_segments(info, st)
    steps: list[Step] = []
    temps: list[str] = []
    src_ext = os.path.splitext(info.path)[1] or ".mp4"
    if src_ext.lower() == ".lrv":
        src_ext = ".mp4"

    # ---------- 無劣化コピー（カットのみ・キーフレーム単位）
    if st.mode == "copy":
        if map_options:
            raise ValueError("地図を重ねるには「圧縮」で「画質で指定」か「目標サイズで指定」を選んでください。")

        def copy_cmd(a, b, out):
            c = _common_head(ffmpeg) + ["-ss", f"{a:.3f}", "-threads:v", "4", "-i", info.path, "-t", f"{b - a:.3f}",
                                        "-map", info.video_spec()]
            if info.has_audio and not st.mute:
                c += ["-map", info.audio_spec() + "?"]
            c += ["-map_metadata", "-1", "-map_chapters", "-1", "-c", "copy", "-avoid_negative_ts", "make_zero"]
            if st.mute:
                c += ["-an"]
            return c + [out]

        if not st.join or len(segs) == 1:
            for i, (a, b) in enumerate(segs, 1):
                out = out_base + (f"_part{i:02d}" if len(segs) > 1 else "") + src_ext
                steps.append(Step(copy_cmd(a, b, out), b - a, f"区間{i} をコピー", out))
        else:
            tmpdir = tempfile.mkdtemp(prefix="quickcut_")
            parts = []
            for i, (a, b) in enumerate(segs, 1):
                p = os.path.join(tmpdir, f"part{i:02d}{src_ext}")
                parts.append(p)
                temps.append(p)
                steps.append(Step(copy_cmd(a, b, p), b - a, f"区間{i}/{len(segs)} をコピー", p))
            lst = os.path.join(tmpdir, "list.txt")
            with open(lst, "w", encoding="utf-8") as fp:
                for p in parts:
                    fp.write("file '" + p.replace("\\", "/").replace("'", "'\\''") + "'\n")
            temps += [lst, tmpdir]
            out = out_base + src_ext
            cmd = _common_head(ffmpeg) + ["-f", "concat", "-safe", "0", "-i", lst, "-c", "copy",
                                          out]
            steps.append(Step(cmd, sum(b - a for a, b in segs), "結合", out))
        return steps, temps

    # ---------- 再エンコード
    audio = use_audio(info, st)
    vf = video_filters(info, st)
    af = audio_filters(st)

    def make_inset(intervals):
        if not map_options:
            return None
        fps = min(info.fps, st.fps_limit) if st.fps_limit else st.fps or info.fps
        return map_overlay.MapVideo(map_options, intervals, map_overlay.short_side(info, st), st.speed, fps)

    if not st.join or len(segs) == 1:
        for i, (a, b) in enumerate(segs, 1):
            out = out_base + (f"_part{i:02d}" if len(segs) > 1 else "") + ".mp4"
            od = (b - a) / st.speed
            # -t は入力側に付ける（速度変更後の出力時間ではなく元動画の区間長で切るため）
            cmd = _common_head(ffmpeg) + ["-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-threads:v", "4", "-i", info.path]
            inset = make_inset([(a, b)])
            if inset:
                graph = f"[{info.video_spec()}]" + ",".join(vf) + "[mapbase];" + inset.filter()
                cmd += inset.input_args() + ["-filter_complex", graph, "-map", "[vout]"]
            else:
                cmd += ["-map", info.video_spec(), "-vf", ",".join(vf)]
            if audio:
                cmd += ["-map", info.audio_spec()]
                if af:
                    cmd += ["-af", ",".join(af)]
            cmd += _encode_args(st, od, audio) + [out]
            label = f"区間{i}/{len(segs)} を書き出し" if len(segs) > 1 else "書き出し"
            steps.append(Step(cmd, od, label, out, inset))
        return steps, temps

    # 複数区間を結合（filter_complex の trim + concat）
    fc = []
    pads = []
    for i, (a, b) in enumerate(segs):
        fc.append(f"[{info.video_spec()}]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS[v{i}]")
        pads.append(f"[v{i}]")
        if audio:
            fc.append(f"[{info.audio_spec()}]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS[a{i}]")
            pads.append(f"[a{i}]")
    n = len(segs)
    if audio:
        fc.append("".join(pads) + f"concat=n={n}:v=1:a=1[vc][ac]")
    else:
        fc.append("".join(pads) + f"concat=n={n}:v=1:a=0[vc]")
    inset = make_inset(segs)
    if inset and not any(f.startswith("fps=") for f in vf):
        vf.append(f"fps={info.fps:g}")
    fc.append("[vc]" + ",".join(vf) + ("[mapbase]" if inset else "[vout]"))
    if inset:
        fc.append(inset.filter())
    maps = ["-map", "[vout]"]
    if audio:
        fc.append("[ac]" + (",".join(af) if af else "anull") + "[aout]")
        maps += ["-map", "[aout]"]
    od = output_duration(info, st, segs)
    out = out_base + ".mp4"
    cmd = _common_head(ffmpeg) + ["-threads:v", "4", "-i", info.path]
    if inset:
        cmd += inset.input_args()
    cmd += ["-filter_complex", ";".join(fc)] + maps
    cmd += _encode_args(st, od, audio) + [out]
    steps.append(Step(cmd, od, f"{n}区間を結合して書き出し", out, inset))
    return steps, temps


# ---------------------------------------------------------------- 2画面比較
@dataclass
class CompareSettings:
    starts: tuple = (0.0, 0.0)          # 各動画の開始位置（秒）＝ここを揃えて同期
    length: Optional[float] = None      # 比較する長さ（秒・元動画の時間）。None=自動
    fit: str = "shortest"               # "shortest" 短い方で終了 | "longest" 長い方まで（短い方は最終コマ静止）
    layout: str = "h"                   # "h" 横並び | "v" 縦並び
    size: int = 720                     # 横並び: 各映像の高さ / 縦並び: 各映像の幅
    gap: int = 8                        # 境界線の太さ(px)
    gap_color: str = "white"
    labels: tuple = ("", "")            # 左(上)/右(下) のラベル。空なら描かない
    label_pos: str = "top-left"         # "top-left" | "bottom-left" | "top-center"
    timer: bool = False                 # 経過時間を表示
    audio: str = "none"                 # "none" | "a" | "b" | "mix"
    crops: tuple = (None, None)         # 各動画の (x,y,w,h)


def _esc_filter_path(p: str) -> str:
    """filtergraph の option 値として使えるようにパスをエスケープ（Windows の C: 対策）。"""
    p = p.replace("\\", "/")
    p = p.replace(":", "\\:")
    return p


def compare_durations(a: MediaInfo, b: MediaInfo, cs: CompareSettings) -> tuple:
    """-> (dur_a, dur_b, out_src_dur)  ※速度変更前の秒数"""
    ra = max(0.0, a.duration - cs.starts[0])
    rb = max(0.0, b.duration - cs.starts[1])
    if cs.length:
        ra, rb = min(ra, cs.length), min(rb, cs.length)
    if min(ra, rb) < 0.05:
        raise ValueError("開始位置が動画の長さを超えています。")
    total = min(ra, rb) if cs.fit == "shortest" else max(ra, rb)
    return min(ra, total), min(rb, total), total


def build_compare_filter(a: MediaInfo, b: MediaInfo, cs: CompareSettings, st: EditSettings,
                         font: Optional[str], tmpdir: Optional[str], use_text: bool,
                         preview: bool = False):
    """-> (filter_complex, has_audio_out, out_duration, label_files)"""
    da, db, total = compare_durations(a, b, cs)
    size = _even(cs.size)
    out_fps = st.fps or min(st.fps_limit or 60.0, max(a.fps, b.fps))
    spd = 1.0 if preview else st.speed
    fs = max(14, size // 20)
    fc, files = [], []
    for i, (info, d) in enumerate(((a, da), (b, db))):
        f = [f"trim=duration={d:.3f}", "setpts=PTS-STARTPTS"]
        crop = cs.crops[i]
        if crop:
            x, y, w, h = crop
            w, h = _even(w), _even(h)
            f.append(f"crop={w}:{h}:{max(0, int(x))}:{max(0, int(y))}")
        f.append(f"scale=-2:{size}:flags=lanczos" if cs.layout == "h" else f"scale={size}:-2:flags=lanczos")
        f += ["setsar=1", f"fps={out_fps:g}", "format=yuv420p"]
        if not preview and total - d > 0.04:
            f.append(f"tpad=stop_mode=clone:stop_duration={total - d + 0.1:.3f}")
        if use_text and font and cs.labels[i].strip() and tmpdir:
            lf = os.path.join(tmpdir, f"label{i}.txt")
            with open(lf, "w", encoding="utf-8") as fp:
                fp.write(cs.labels[i].strip())
            files.append(lf)
            pos = {"top-left": ("20", "20"), "bottom-left": ("20", f"h-th-20"),
                   "top-center": ("(w-tw)/2", "20")}[cs.label_pos]
            f.append(f"drawtext=fontfile='{_esc_filter_path(font)}':textfile='{_esc_filter_path(lf)}'"
                     f":fontsize={fs}:fontcolor=white:box=1:boxcolor=black@0.55:boxborderw={fs // 3}"
                     f":x={pos[0]}:y={pos[1]}")
        if cs.gap > 0 and i == 0:
            g = _even(cs.gap)
            f.append(f"pad=iw+{g}:ih:0:0:color={cs.gap_color}" if cs.layout == "h"
                     else f"pad=iw:ih+{g}:0:0:color={cs.gap_color}")
        fc.append(f"[{info.video_spec(i)}]" + ",".join(f) + f"[s{i}]")
    if cs.layout == "h":
        # 高さは揃っている。幅が奇数にならないよう最後に整える
        fc.append("[s0][s1]hstack=inputs=2[st]")
    else:
        fc.append("[s0][s1]vstack=inputs=2[st]")
    post = ["pad=ceil(iw/2)*2:ceil(ih/2)*2"]
    if use_text and font and cs.timer and not preview:
        post.append(f"drawtext=fontfile='{_esc_filter_path(font)}':text='%{{pts\\:hms}}'"
                    f":fontsize={fs}:fontcolor=white:box=1:boxcolor=black@0.55:boxborderw={fs // 3}"
                    f":x=w-tw-20:y=h-th-20")
    if abs(spd - 1.0) > 1e-6:
        post.append(f"setpts=PTS/{spd:.6f}")
        post.append(f"fps={out_fps:g}")
    post.append("format=yuv420p")
    fc.append("[st]" + ",".join(post) + "[vout]")

    # 音声
    has_a = False
    if not preview and abs(spd) <= 100:
        srcs = {"a": [0] if a.has_audio else [], "b": [1] if b.has_audio else [],
                "mix": [i for i, inf in ((0, a), (1, b)) if inf.has_audio]}.get(cs.audio, [])
        if srcs:
            has_a = True
            for i in srcs:
                fc.append(f"[{(a, b)[i].audio_spec(i)}]atrim=duration={(da, db)[i]:.3f},asetpts=PTS-STARTPTS,"
                          f"aresample=48000,apad[a{i}]")
            if len(srcs) == 2:
                fc.append("[a0][a1]amix=inputs=2:duration=longest:normalize=0[am]")
                src = "[am]"
            else:
                src = f"[a{srcs[0]}]"
            af = [f"atrim=duration={total:.3f}"]
            if abs(spd - 1.0) > 1e-6:
                af.append(atempo_chain(spd))
            fc.append(src + ",".join(af) + "[aout]")
    return ";".join(fc), has_a, total / spd, files


def _compare_inputs(a, b, cs, total):
    args = []
    for info, s in ((a, cs.starts[0]), (b, cs.starts[1])):
        args += ["-ss", f"{s:.3f}", "-t", f"{total + 0.5:.3f}", "-threads:v", "4", "-i", info.path]
    return args


def build_compare_steps(ffmpeg: str, a: MediaInfo, b: MediaInfo, cs: CompareSettings, st: EditSettings,
                        out_base: str, font: Optional[str]):
    ffmpeg = compare_engine(ffmpeg, a, b)
    tmpdir = tempfile.mkdtemp(prefix="quickcut_cmp_")
    use_text = has_filter(ffmpeg, "drawtext")
    fc, has_a, od, files = build_compare_filter(a, b, cs, st, font, tmpdir, use_text)
    _, _, total = compare_durations(a, b, cs)
    out = out_base + ".mp4"
    cmd = _common_head(ffmpeg) + _compare_inputs(a, b, cs, total) + ["-filter_complex", fc,
                                                                       "-map", "[vout]"]
    if has_a:
        cmd += ["-map", "[aout]"]
    cmd += ["-t", f"{od:.3f}"] + _encode_args(st, od, has_a) + [out]
    return [Step(cmd, od, "比較動画を書き出し", out)], files + [tmpdir]


def compare_preview_png(ffmpeg: str, a: MediaInfo, b: MediaInfo, cs: CompareSettings, offset: float,
                        font: Optional[str], max_w: int, max_h: int) -> tuple:
    """合成結果の1コマを PNG で返す。offset は開始位置からの経過秒。-> (png_bytes, error_text)"""
    tmpdir = tempfile.mkdtemp(prefix="quickcut_pv_")
    try:
        ffmpeg = compare_engine(ffmpeg, a, b)
        cs2 = CompareSettings(**{**cs.__dict__})
        cs2.starts = (cs.starts[0] + offset, cs.starts[1] + offset)
        cs2.length = 1.0
        cs2.fit = "longest"
        st = EditSettings()
        use_text = has_filter(ffmpeg, "drawtext")
        fc, _, _, files = build_compare_filter(a, b, cs2, st, font, tmpdir, use_text, preview=True)
        fc += (f";[vout]scale='min({max_w},iw)':'min({max_h},ih)'"
               f":force_original_aspect_ratio=decrease[pv]")
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-filter_complex_threads", "2"] + _compare_inputs(a, b, cs2, 1.0) + [
            "-filter_complex", fc, "-map", "[pv]", "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-threads:v", "1",
            "pipe:1"]
        r = _run(cmd)
        for f in files:
            try:
                os.remove(f)
            except OSError:
                pass
        return r.stdout, r.stderr.decode("utf-8", errors="replace")
    except ValueError as e:
        return b"", str(e)
    finally:
        try:
            os.rmdir(tmpdir)
        except OSError:
            pass


# ---------------------------------------------------------------- 実行
class LatestTask:
    """One active worker and at most one pending request (the newest)."""
    def __init__(self):
        self.lock = threading.Lock()
        self.active = False
        self.pending = None

    def submit(self, callback):
        with self.lock:
            self.pending = callback
            if self.active:
                return
            self.active = True
        threading.Thread(target=self._work, daemon=True).start()

    def _work(self):
        while True:
            with self.lock:
                callback = self.pending
                self.pending = None
                if callback is None:
                    self.active = False
                    return
            callback()


class Runner:
    """ffmpeg を順に実行し、進捗をコールバックで通知する。"""

    def __init__(self):
        self.proc: Optional[subprocess.Popen] = None
        self.cancelled = False
        self.streaming = False

    def cancel(self):
        self.cancelled = True
        if self.proc and self.proc.poll() is None:
            if not self.streaming:
                try:
                    self.proc.stdin.write(b"q")
                    self.proc.stdin.flush()
                except OSError:
                    pass
            try:
                self.proc.terminate()
            except Exception:
                pass

    def export_steps(self, steps, outputs, on_progress):
        """Publish completed files only after every encoding step succeeds."""
        with ExitStack() as stack:
            staged = {}
            for path in outputs:
                folder = stack.enter_context(tempfile.TemporaryDirectory(prefix=".quickcut_", dir=os.path.dirname(os.path.abspath(path))))
                staged[path] = os.path.join(folder, os.path.basename(path))
            work = [replace(step, cmd=[*step.cmd[:-1], staged[step.output]], output=staged[step.output])
                    if step.output in staged else step for step in steps]
            self.run_steps(work, on_progress)
            if self.cancelled:
                raise RuntimeError("中止しました")
            for path, ready in staged.items():
                os.replace(ready, path)

    def run_steps(self, steps, on_progress: Callable[[int, int, float, str], None]):
        """on_progress(step_index, step_count, ratio_0_1, label)。失敗時は RuntimeError。"""
        for idx, step in enumerate(steps):
            if self.cancelled:
                raise RuntimeError("中止しました")
            renderer = None
            self.streaming = step.inset is not None
            if step.inset:
                on_progress(idx, len(steps), 0.0, "地図を準備中")
                renderer = map_overlay.MapRenderer(step.inset, lambda: self.cancelled)
                if self.cancelled:
                    raise RuntimeError("中止しました")
            on_progress(idx, len(steps), 0.0, step.label)
            err = deque(maxlen=40)
            self.proc = subprocess.Popen(step.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, creationflags=CREATE_NO_WINDOW)

            def drain(pipe=self.proc.stderr):
                for ln in iter(pipe.readline, b""):
                    err.append(ln.decode("utf-8", errors="replace").rstrip())

            th = threading.Thread(target=drain, daemon=True)
            th.start()
            feed_errors = []
            feeder = None
            if step.inset:
                # stdout carries FFmpeg progress while stdin carries only RGBA frames.
                def feed():
                    try:
                        with self.proc.stdin as pipe:
                            for data in step.inset.frames(renderer):
                                if self.cancelled:
                                    break
                                pipe.write(data)
                    except BrokenPipeError:
                        pass  # FFmpeg may finish a fractional frame early.
                    except Exception as exc:
                        feed_errors.append(exc)

                feeder = threading.Thread(target=feed, daemon=True)
                feeder.start()
            for raw in iter(self.proc.stdout.readline, b""):
                line = raw.decode("utf-8", errors="replace").strip()
                if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                    try:
                        us = int(line.split("=", 1)[1])
                        ratio = min(1.0, us / 1e6 / max(step.out_duration, 0.01))
                        on_progress(idx, len(steps), ratio, step.label)
                    except ValueError:
                        pass
            rc = self.proc.wait()
            if feeder:
                feeder.join()
            th.join()
            self.proc.stdin.close()
            self.proc.stdout.close()
            self.proc.stderr.close()
            if self.cancelled:
                raise RuntimeError("中止しました")
            if rc != 0:
                raise RuntimeError(f"ffmpeg がエラー終了しました (code {rc})\n\n" + "\n".join(err))
            if feed_errors:
                raise RuntimeError(f"地図の合成に失敗しました。{feed_errors[0]}")
            on_progress(idx, len(steps), 1.0, step.label)


def cleanup(temps):
    for p in temps:
        try:
            if os.path.isdir(p):
                os.rmdir(p)
            elif os.path.exists(p):
                os.remove(p)
        except OSError:
            pass
