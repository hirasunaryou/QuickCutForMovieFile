"""Read only visible OpenStreetMap tiles, retaining the server's cache lifetime."""
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from urllib.request import Request, urlopen

from App import __version__


def get_tile(z, x, y):
    if os.name == "nt":
        cache = Path(os.environ.get("LOCALAPPDATA", Path.home()))
    elif sys.platform == "darwin":
        cache = Path.home() / "Library" / "Caches"
    else:
        cache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    path = cache / "QuickCut" / "tiles" / str(z) / str(x) / f"{y}.png"
    try:
        if path.stat().st_mtime > time.time():
            return path.read_bytes()
    except FileNotFoundError:
        pass
    request = Request(f"https://tile.openstreetmap.org/{z}/{x}/{y}.png",
                      headers={"User-Agent": f"QuickCut/{__version__} (desktop GPS map)"})
    try:
        response = urlopen(request, timeout=15)
    except OSError:
        if path.is_file():
            return path.read_bytes()
        raise
    with response:
        data = response.read(1024 * 1024)
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("Invalid map tile")
        policy = response.headers.get("Cache-Control", "")
    if "no-store" not in policy.lower():
        age = re.search(r"max-age=(\d+)", policy)
        expires = time.time() + (int(age[1]) if age else 7*86400)
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            tmp.write(data)
        try:
            os.utime(tmp.name, (time.time(), expires))
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    return data
