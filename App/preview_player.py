"""Silent preview playback using the decoder selected while opening the clip."""
import subprocess
import threading
import time

from App import quickcut_core as core


class PreviewPlayer:
    def __init__(self, info, start, box, notify, rate=1.0):
        self.info = info
        self.start = start
        self.rate = rate
        self.box = box
        self.notify = notify
        self.stopped = threading.Event()
        self.lock = threading.Lock()
        self.frame = None
        self.proc = None

    def play(self):
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        self.stopped.set()
        with self.lock:
            if self.proc and self.proc.poll() is None:
                try:
                    self.proc.terminate()
                except OSError:
                    pass

    def take_frame(self):
        with self.lock:
            frame, self.frame = self.frame, None
        return frame

    def _run(self):
        info = self.info
        fps = min(30.0 / self.rate, info.fps)
        scale = min(1, self.box[0] / info.width, self.box[1] / info.height)
        width, height = max(1, round(info.width * scale)), max(1, round(info.height * scale))
        header = f"P6\n{width} {height}\n255\n".encode("ascii")
        cmd = [info.engine, "-nostdin", "-loglevel", "error", "-filter_threads", "2", "-threads:v", "4"]
        if self.start:
            cmd += ["-ss", f"{self.start:.6f}"]
        cmd += ["-i", info.path, "-map", info.video_spec(), "-an", "-sn", "-dn",
                "-vf", f"fps={fps:.6f},scale={width}:{height}", "-pix_fmt", "rgb24", "-threads:v", "1",
                "-f", "rawvideo", "pipe:1"]
        try:
            with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  creationflags=core.CREATE_NO_WINDOW) as proc:
                with self.lock:
                    self.proc = proc
                try:
                    clock = None
                    index = 0
                    while not self.stopped.is_set():
                        pixels = proc.stdout.read(width * height * 3)
                        if len(pixels) != width * height * 3:
                            if proc.wait() or index == 0:
                                raise RuntimeError("この位置から再生できません。タイムラインで別の位置を選んでください。")
                            break
                        if clock is None:
                            clock = time.monotonic()
                        elapsed = index / fps
                        if self.stopped.wait(max(0.0, clock + elapsed / self.rate - time.monotonic())):
                            break
                        with self.lock:
                            self.frame = (min(info.duration, self.start + elapsed), header + pixels)
                        index += 1
                finally:
                    if proc.poll() is None:
                        proc.terminate()
            self.notify(("play_end", self, ""))
        except (OSError, RuntimeError) as exc:
            self.notify(("play_end", self, str(exc)))
