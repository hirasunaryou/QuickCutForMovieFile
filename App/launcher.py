"""Prepare the private environment, then start QuickCut with the supplied files."""
from pathlib import Path
import os
import subprocess
import sys


def main():
    if sys.version_info < (3, 10):
        print("QuickCut requires Python 3.10 or later.", file=sys.stderr)
        return 1
    try:
        import tkinter
    except ImportError:
        print("Install Python with Tk support, then start QuickCut again.", file=sys.stderr)
        return 1

    app = Path(__file__).resolve().parent
    env = app / ".venv"
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    requirements = app / "requirements.txt"
    installed = env / "quickcut-requirements.txt"

    if not python.is_file():
        print("Preparing the QuickCut environment...", flush=True)
        subprocess.run([sys.executable, "-m", "venv", str(env)], check=True)
    wanted = requirements.read_bytes()
    if not installed.is_file() or installed.read_bytes() != wanted:
        print("Installing the QuickCut dependencies...", flush=True)
        subprocess.run([str(python), "-m", "pip", "install", "-r", str(requirements)], check=True)
        installed.write_bytes(wanted)
    return subprocess.call([str(python), "-m", "App.quickcut", *sys.argv[1:]], cwd=app.parent)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        sys.exit(1)
