"""Open the shipped archive twice, including a dragged movie on the offline launch."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile


# Observe the real Tk window from the test process. The shipped code is unmodified.
WINDOW_OBSERVER = """
import os
from pathlib import Path
import sys

if sys.orig_argv[1:3] == ["-m", "pip"] and os.getenv("CHECK_OFFLINE"):
    os._exit(91)

if sys.orig_argv[1:3] == ["-m", "App.quickcut"]:
    import tkinter
    original = tkinter.Misc.mainloop

    def observe(window, *args):
        def check():
            source = os.getenv("CHECK_MOVIE")
            if source and not (window.info and window._photo and Path(window.info.path) == Path(source)):
                window.after(100, check)
                return
            if window.ffmpeg and window.winfo_viewable():
                Path(os.environ["CHECK_WINDOW"]).write_text(window.title(), encoding="utf-8")
                window._close_main()
            else:
                window.after(100, check)
        window.after(100, check)
        return original(window, *args)

    tkinter.Misc.mainloop = observe
"""


def check_archive(archive, temp):
    windows = os.name == "nt"
    start = "Start.bat" if windows else "Start.command"
    folder = temp / "動画 編集"
    with zipfile.ZipFile(archive) as z:
        if {p.split("/")[0] for p in z.namelist()} != {start, "App"}:
            raise ValueError("Unexpected files at the top level of the archive")
        if not windows and not (z.getinfo(start).external_attr >> 16) & 0o111:
            raise ValueError("Start.command is missing its executable bit")
        z.extractall(folder)

    if windows:
        command = ["cmd.exe", "/d", "/c", start]
    else:
        (folder / start).chmod(0o755)
        command = [str(folder / start)]
    (temp / "sitecustomize.py").write_text(WINDOW_OBSERVER, encoding="utf-8")
    observed = temp / "window.txt"
    env = dict(os.environ, PYTHONPATH=str(temp), CHECK_WINDOW=str(observed))

    def launch(args):
        subprocess.run(command + args, cwd=folder, env=env, stdin=subprocess.DEVNULL,
                       check=True, timeout=300)
        if not observed.read_text(encoding="utf-8").startswith("QuickCut "):
            raise RuntimeError("The editor window did not open")
        observed.unlink()

    launch([])
    venv = folder / "App" / ".venv"
    python = venv / ("Scripts/python.exe" if windows else "bin/python")
    movie = temp / "テスト 動画.mp4"
    create_sample = (
        "import imageio_ffmpeg, subprocess, sys; "
        "subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), '-v', 'error', "
        "'-f', 'lavfi', '-i', 'color=s=160x90:d=1', '-c:v', 'libx264', sys.argv[1]], check=True)"
    )
    subprocess.run([str(python), "-c", create_sample, str(movie)], check=True)
    env.update(CHECK_OFFLINE="1", PIP_NO_INDEX="1", CHECK_MOVIE=str(movie))
    launch([str(movie)])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        check_archive(Path(sys.argv[1]), Path(work))
