"""Exercise the desktop editor on local camera samples; retain no exported video."""
import argparse
from contextlib import ExitStack
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from App import quickcut
from App import quickcut_core as core


def check_sample(app, source, output_dir, dialogs):
    def wait_for(condition, timeout=180):
        deadline = time.monotonic() + timeout
        while not condition():
            if dialogs:
                raise RuntimeError(dialogs[-1])
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Editor timed out: {app.var_status.get()}")
            app.update()
            time.sleep(0.02)
        if dialogs:
            raise RuntimeError(dialogs[-1])

    # Also exercise the normal installation without a separate ffprobe binary.
    with patch.object(core, "find_ffprobe", return_value=None):
        app.load_file(str(source))
        wait_for(lambda: not app._loading)
    if Path(app.info.path) != source or app._photo is None:
        raise RuntimeError("The requested video did not open")

    if source.name == "max-360mode.mp4":
        app.show_gps()
        wait_for(lambda: app.gps_map.track is not None)
        if not app.gps_map.track.points:
            raise RuntimeError("Expected GPS points in the official MAX sample")

    for position in (app.info.duration / 2, app.info.duration):
        previous = app._photo
        app.seek(position)
        wait_for(lambda: app._photo is not previous)
    app.seek(0)
    app.btn_preview.invoke()
    wait_for(lambda: app._player is not None and app.cur_t > 0.15)
    app.btn_preview.invoke()

    app.preset_share()
    length = min(3, app.info.duration / 2)
    start = (app.info.duration - length) / 2
    app.var_in.set(f"{start:.4f}")
    app.var_out.set(f"{start + length:.4f}")
    if source.name == "max-360mode.mp4":
        app.gps_map.inset_toggle.invoke()
        wait_for(lambda: bool(app.canvas.find_withtag("gps-inset")))
        if app.gps_map.online.get():
            raise RuntimeError("Expected a local map by default")
    app.var_outdir.set(str(output_dir))
    app.var_outname.set("share")
    app.btn_export.invoke()
    wait_for(lambda: bool(app.last_outputs))
    out = app.last_outputs[0]
    info = core.probe(app.ffmpeg, out)
    if info.vcodec != "h264" or (app.info.has_audio and info.acodec != "aac"):
        raise RuntimeError("Unexpected output codec")
    if abs(info.duration - length) > 0.16 or info.fps > 30.01:
        raise RuntimeError(f"Unexpected output timing: {info.duration:.3f}s / {info.fps:.3f}fps")
    subprocess.run([app.ffmpeg, "-v", "error", "-xerror", "-nostdin", "-threads:v", "4", "-i", out,
                    "-map", "0:v:0", "-map", "0:a:0?", "-f", "null", "-"], check=True, timeout=180)
    print(f"{source.name}: OK ({app.info.width}x{app.info.height}, {app.info.vcodec}, {app.info.fps:.2f}fps)", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("samples", nargs="+", type=Path)
    args = parser.parse_args()
    app = quickcut.App()
    app.geometry("980x640")
    app.update()
    dialogs = []
    def capture(title, message, **kwargs):
        dialogs.append(f"{title}: {message}")

    try:
        with ExitStack() as stack:
            for fn in ("showerror", "showwarning", "showinfo"):
                stack.enter_context(patch.object(quickcut.messagebox, fn, side_effect=capture))
            for path in args.samples:
                with tempfile.TemporaryDirectory() as out:
                    check_sample(app, path.resolve(), Path(out), dialogs)
    finally:
        app._close_main()


if __name__ == "__main__":
    main()
