"""Recover the contiguous start of a GoPro GP-framed HEVC/AAC recording."""
from pathlib import Path
import os
import re
import subprocess
import struct
import tempfile

from App import quickcut_core as core


START_CODE = b"\x00\x00\x00\x01"
MAX_PACKET = 32 * 1024 * 1024


def _first_packet(file):
    """Find a supported mdat preamble without scanning compressed picture data."""
    file.seek(0)
    end = os.fstat(file.fileno()).st_size
    for index in range(32):
        head = file.read(8)
        if len(head) != 8:
            return None
        size, name = struct.unpack(">I4s", head)
        if index == 0 and name != b"ftyp":
            return None
        if name == b"mdat":
            base = file.tell()
            header = file.read(8)
            if len(header) != 8 or header[:4] != b"GPRO":
                return None
            length = int.from_bytes(header[4:], "little")
            if not 8 <= length <= 65536:
                return None
            file.seek(base + length)
            if file.read(4) == b"GP\x0f\x01":
                return base + length
            return None
        if name not in (b"ftyp", b"free", b"wide", b"skip") or not 8 <= size <= end - file.tell() + 8:
            return None
        file.seek(size - 8, 1)
    return None


def supported(path):
    try:
        with open(path, "rb") as file:
            return _first_packet(file) is not None
    except OSError:
        return False


def _parameter_sets(src):
    result = bytearray()
    for expected in (32, 33, 34):  # VPS, SPS and PPS in fixed-width slots
        slot = src.read(68)
        length = int.from_bytes(slot[:4], "big")
        if len(slot) != 68 or not 2 <= length <= 64 or ((slot[4] >> 1) & 63) != expected:
            raise ValueError("映像の設定情報が不足しているため復旧できません。")
        result.extend(START_CODE + slot[4:4 + length])
    return result


def _picture(data):
    # The first NAL is the access-unit delimiter. Long zero runs inside a HEVC
    # slice cannot be valid escaped payload and can indicate a zero-filled hole.
    if not data.startswith(b"\x00\x00\x00\x03\x46\x01") or bytes(128) in data:
        return None
    pos = 0
    packet = bytearray()
    have_slice = False
    while pos + 4 <= len(data):
        size = int.from_bytes(data[pos:pos + 4], "big")
        pos += 4
        if not 2 <= size <= len(data) - pos:
            return None
        nal = data[pos:pos + size]
        if nal[0] & 128 or not nal[1] & 7:
            return None
        have_slice |= ((nal[0] >> 1) & 63) < 32
        packet.extend(START_CODE + nal)
        pos += size
    return packet if pos == len(data) and have_slice else None


def _extract(src, video, audio, runner, progress):
    start = _first_packet(src)
    if start is None:
        raise ValueError("このファイルの記録形式は復旧に対応していません。")
    src.seek(start)
    frames = samples = 0
    total = os.fstat(src.fileno()).st_size
    while True:
        if runner.cancelled:
            raise RuntimeError("中止しました")
        header = src.read(16)
        if len(header) != 16 or header[:2] != b"GP":
            break
        kind, flags, length, ticks, reserved = struct.unpack(">BBIII", header[2:])
        if not 0 < length <= MAX_PACKET or reserved:
            break
        if kind == 15:
            if frames or flags != 1:
                break
            video.write(_parameter_sets(src))
        data = src.read(length)
        if len(data) != length:
            break
        if kind in (0, 15):
            if ticks != 1001 or flags not in (1, 3):
                raise ValueError("この撮影設定の映像タイミングには対応していません。")
            picture = _picture(data)
            if not picture:
                break
            video.write(picture)
            frames += 1
            if frames % 30 == 0:
                progress(0, 3, src.tell() / total, "連続して読める映像と音声を検出中")
        elif kind == 4:
            size = length + 7
            if flags or ticks != 1024 or size > 8191 or (not samples and data[0] >> 5 != 1):
                raise ValueError("この録音設定には対応していません。")
            # AAC-LC, 48 kHz, stereo; retain the original AAC access unit.
            audio.write(bytes((255, 241, 76, 128 | (size >> 11), (size >> 3) & 255,
                               ((size & 7) << 5) | 31, 252)))
            audio.write(data)
            samples += 1
        elif kind not in (5, 6):  # timecode and telemetry
            break
    return frames, samples


def _timing(ffmpeg, video, frames, samples):
    # For raw HEVC, FFmpeg reports the VPS timing as tbr; the demuxer's
    # default "25 fps" is unrelated to the camera clock.
    result = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-f", "hevc", "-i", video],
                            capture_output=True, timeout=30, creationflags=core.CREATE_NO_WINDOW)
    match = re.search(rb"Video: hevc[^\r\n]*?([\d.]+) tbr", result.stderr)
    if not match:
        raise ValueError("映像から撮影フレームレートを確認できませんでした。")
    reported = float(match[1])
    numerator = min((24000, 30000, 60000, 120000, 240000), key=lambda n: abs(n / 1001 - reported))
    duration = frames * 1001 / numerator
    if (abs(numerator / 1001 - reported) > 0.025 or duration < 1 or not samples
            or abs(duration - samples * 1024 / 48000) > 0.15):
        raise ValueError("映像と音声の時間が一致する連続区間を確認できませんでした。")
    return f"{numerator}/1001", duration


def recover(ffmpeg, source, destination, runner, progress):
    """Publish only a new, completely decoded file. Temporary files stay local."""
    dest = Path(destination)
    if dest.suffix.lower() != ".mp4" or dest.exists():
        raise ValueError("保存先には未使用のMP4ファイル名を指定してください。")
    with tempfile.TemporaryDirectory(prefix=".quickcut_", dir=dest.parent) as tmp:
        folder = Path(tmp)
        video, audio, output = [str(folder / name) for name in ("video.hevc", "audio.aac", "verified.mp4")]
        with open(source, "rb") as src, open(video, "wb") as v, open(audio, "wb") as a:
            frames, samples = _extract(src, v, a, runner, progress)
        rate, duration = _timing(ffmpeg, video, frames, samples)
        common = [ffmpeg, "-hide_banner", "-v", "error", "-xerror", "-progress", "pipe:1"]
        mux = common + ["-r", rate, "-f", "hevc", "-i", video, "-f", "aac", "-i", audio,
                        "-map", "0:v:0", "-map", "1:a:0", "-c", "copy", "-tag:v", "hvc1",
                        "-bsf:a", "aac_adtstoasc", "-map_metadata", "-1", "-movflags", "+faststart", output]
        verify = common + ["-err_detect", "explode", "-threads", "4", "-i", output, "-map", "0:v:0",
                           "-map", "0:a:0", "-f", "null", "-"]
        steps = [core.Step(mux, duration, "復旧コピーを作成中", output),
                 core.Step(verify, duration, "映像と音声を最後まで確認中", "-")]
        runner.run_steps(steps, lambda i, n, r, label: progress(i + 1, 3, r, label))
        if runner.cancelled:
            raise RuntimeError("中止しました")
        # Reserve the new name only after verification, including on FAT volumes.
        with dest.open("xb"):
            pass
        try:
            os.replace(output, dest)
        except OSError:
            dest.unlink(missing_ok=True)
            raise
    return duration
