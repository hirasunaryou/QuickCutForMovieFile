"""Sequential MP4 export and burned-in captions for QuickCut."""
from dataclasses import dataclass
from pathlib import Path
import math
import os
import tempfile
import unicodedata

from App import quickcut_core as core

@dataclass(frozen=True)
class Caption:
    text: str
    start: float
    end: float | None = None
    position: str = "bottom"
    size: int = 36


def time_value(text):
    fields = text.strip().replace("：", ":").split(":")
    if not 1 <= len(fields) <= 3:
        raise ValueError("時刻は秒数、分:秒、または時:分:秒で入力してください。")
    nums = [float(s) for s in fields]
    if any(not math.isfinite(n) or n < 0 for n in nums) or any(n >= 60 for n in nums[1:]):
        raise ValueError("時刻が正しくありません。例: 5.5、1:05、00:01:05.5")
    if any(n != int(n) for n in nums[:-1]):
        raise ValueError("小数は秒だけに指定してください。")
    total = 0
    for n in nums:
        total = total * 60 + n
    if not math.isfinite(total):
        raise ValueError("時刻が大きすぎます。")
    return total


def is_same_output(out, paths):
    for p in paths:
        if os.path.normcase(os.path.realpath(out)) == os.path.normcase(os.path.realpath(p)):
            return True
        if os.path.exists(out) and os.path.samefile(out, p):
            return True
    return False


def validate(infos, caps, width, height, fps):
    if not 1 <= len(infos) <= 30:
        raise ValueError("動画を1〜30本追加してください。")
    if any(not math.isfinite(i.duration) or i.duration <= 0 or min(i.width, i.height) < 2 for i in infos):
        raise ValueError("長さやサイズが読み取れない動画が含まれています。")
    if len(caps) > 30:
        raise ValueError("キャプションは30件までです。")
    if not (64 <= width <= 4096 and 64 <= height <= 4096 and width % 2 == height % 2 == 0 and fps in (15, 24, 25, 30, 60)):
        raise ValueError("出力サイズまたはFPSが正しくありません。")
    frames = [max(1, round(i.duration * fps)) for i in infos]
    duration = sum(frames) / fps
    prev = 0
    for c in sorted(caps, key=lambda x:x.start):
        end = duration if c.end is None else c.end
        if not (math.isfinite(c.start) and math.isfinite(end) and prev <= c.start < end <= duration + 0.0005):
            raise ValueError("キャプションの時間が重なっているか、動画の範囲外です。終了は開始より後にしてください。")
        if not c.text.strip() or len(c.text) > 160 or c.position not in ('top','center','bottom') or not 16 <= c.size <= 72:
            raise ValueError("キャプションは1〜160文字、文字サイズは16〜72を指定してください。")
        prev = end
    return frames, duration


def caption_png(c, width, height, font_path, target):
    from PIL import Image, ImageDraw, ImageFont
    # Render pixels locally; FFmpeg does not need the optional drawtext filter.
    font_size = max(12, round(c.size * height / 720))
    maxw = int(width * .86)
    pad = max(5, font_size // 3)
    while True:
        font = ImageFont.truetype(font_path, font_size)
        lines = []
        for source in c.text.split('\n'):
            line = ''
            for char in source:
                if line and not unicodedata.combining(char) and font.getlength(line + char) > maxw - 2*pad:
                    lines.append(line)
                    line = ''
                line += char
            lines.append(line)
        text = '\n'.join(lines)
        img = Image.new('RGBA', (width,height))
        draw = ImageDraw.Draw(img)
        spacing=max(3,font_size//5)
        x0,y0,x1,y1=draw.multiline_textbbox((0,0),text,font=font,spacing=spacing,align='center')
        bw,bh=x1-x0+2*pad,y1-y0+2*pad
        if bw <= width and bh <= height*.76: break
        font_size -= 1
        if font_size < 8:
            raise ValueError('キャプションが画面に収まりません。文章を短くしてください。')
    margin = max(6, round(height*.06))
    left=(width-bw)//2
    top={'top':margin,'center':(height-bh)//2,'bottom':height-margin-bh}[c.position]
    draw.rounded_rectangle((left,top,left+bw-1,top+bh-1),radius=pad,fill=(0,0,0,185))
    draw.multiline_text((left+pad-x0,top+pad-y0),text,font=font,spacing=spacing,align='center',fill='white')
    # Store only the visible area, rather than a full-screen PNG per caption.
    img.crop((left,top,left+bw,top+bh)).save(target)
    return left, top


def export(ffmpeg, infos, caps, out, width, height, fps, crf, mute, font_path, runner, progress):
    out = Path(out).absolute()
    if is_same_output(out, [i.path for i in infos]):
        raise ValueError('元動画に上書きできません。別の名前を指定してください。')
    frames, duration = validate(infos,caps,width,height,fps)
    with tempfile.TemporaryDirectory(prefix='.quickcut_',dir=out.parent) as temp:
        t=Path(temp)
        steps=[]; names=[]
        prefix=core._common_head(ffmpeg)
        use_audio = not mute and any(i.has_audio for i in infos)
        assets=[]
        for j,c in enumerate(sorted(caps,key=lambda x:x.start)):
            png=t/f'text{j:02}.png'
            x,y=caption_png(c,width,height,font_path,png)
            assets.append((c,png,x,y))
        for j,(info,n) in enumerate(zip(infos,frames),1):
            name=f'clip{j:02}.mkv'; names.append(name)
            sec=n/fps
            # Normalize display aspect and timestamps without stretching or cropping.
            vf=("scale=w='min({w},trunc({h}*dar/2)*2)':h='min({h},trunc({w}/dar/2)*2)':flags=bicubic,"
                "setsar=1,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,"
                "fps={fps},tpad=stop_mode=clone:stop=-1,format=yuv420p").format(w=width,h=height,fps=fps)
            cmd=core._common_head(info.engine or ffmpeg)+['-threads:v','4','-i',info.path]
            if use_audio and not info.has_audio:
                cmd+=['-f','lavfi','-i','anullsrc=r=48000:cl=stereo']
            cmd+=['-map',info.video_spec(),'-vf',vf,'-t',f'{sec:.9f}',
                  '-c:v','libx264','-preset','veryfast','-crf',str(crf if not caps else min(crf,18)),'-threads:v','4']
            if use_audio:
                cmd+=['-map',info.audio_spec() if info.has_audio else '1:a:0','-af','aresample=48000:async=1:first_pts=0,apad',
                      '-c:a','pcm_s16le','-ac','2','-ar','48000']
            else: cmd+=['-an']
            cmd+=['-map_metadata','-1',str(t/name)]
            steps.append(core.Step(cmd,sec,f'動画 {j}/{len(infos)} を準備',str(t/name)))
        manifest=t/'clips.txt'
        manifest.write_text('ffconcat version 1.0\n'+''.join(f'file {name}\nduration {n/fps:.9f}\n' for name,n in zip(names,frames)),encoding='ascii')
        result=t/'result.mp4'
        cmd=prefix+['-f','concat','-safe','1','-i',str(manifest)]
        if assets:
            filters=[]; base='0:v:0'
            for j,(c,png,x,y) in enumerate(assets,1):
                cmd+=['-i',str(png)]
                end=duration if c.end is None else c.end
                filters.append(f"[{base}][{j}:v:0]overlay=x={x}:y={y}:enable='gte(t,{c.start:.9f})*lt(t,{end:.9f})'[v{j}]")
                base=f'v{j}'
            cmd+=['-filter_complex',';'.join(filters),'-map',f'[{base}]','-c:v','libx264','-crf',str(crf),'-preset','veryfast','-threads:v','4']
        else:
            cmd+=['-map','0:v:0','-c:v','copy']
        if use_audio: cmd+=['-map','0:a:0','-c:a','aac','-b:a','128k']
        else: cmd+=['-an']
        cmd+=['-t',f'{duration:.9f}','-map_metadata','-1','-map_chapters','-1','-write_tmcd','0','-movflags','+faststart',str(result)]
        steps.append(core.Step(cmd,duration,'MP4を書き出し',str(result)))
        runner.run_steps(steps,progress)
        if runner.cancelled: raise RuntimeError('中止しました')
        if not result.is_file() or result.stat().st_size == 0:
            raise RuntimeError('出力動画が作成されませんでした。')
        os.replace(result,out)
