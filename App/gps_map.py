"""A video-synchronized map and route-based trim controls."""
import math
from pathlib import Path
import queue
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import webbrowser

from App import gps_track as gps
from App import map_tiles
from App import quickcut_core as core


def project(lat, lon):
    lat = math.radians(max(-85.05113, min(85.05113, lat)))
    return (lon+180)/360, (1-math.asinh(math.tan(lat))/math.pi)/2


class GPSMap(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=5)
        self.app = app
        self.source = self.info = self.track = None
        self.projected = []
        self.center = (0.5, 0.5)
        self.zoom = 14
        self.started = False
        self.ticket = self.tile_ticket = 0
        self.loaded = core.LatestTask()
        self.tiles = core.LatestTask()
        self.events = queue.Queue()
        self.images = {}
        self.scheduled = None
        self.press = None
        self.online = tk.BooleanVar(value=False)
        self.status = tk.StringVar(value="動画を開くと撮影経路を確認できます。")
        self.fix_status = tk.StringVar()
        self.bounds_text = tk.StringVar()
        top = ttk.Frame(self)
        top.pack(fill="x")
        ttk.Button(top, text="GPSを読み込む…", command=self.choose).pack(side="left")
        self.save_button = ttk.Button(top, text="GPSを保存…", command=self.save, state="disabled")
        self.save_button.pack(side="left", padx=2)
        ttk.Checkbutton(top, text="道路地図", variable=self.online, command=self.toggle_tiles).pack(side="right")
        ttk.Label(self, textvariable=self.status, wraplength=350).pack(fill="x", pady=3)
        self.canvas = tk.Canvas(self, width=270, height=175, background="#e9efec", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _: self.draw())
        self.canvas.bind("<ButtonPress-1>", self.down)
        self.canvas.bind("<B1-Motion>", self.drag)
        self.canvas.bind("<ButtonRelease-1>", self.up)
        self.canvas.bind("<MouseWheel>", lambda e: self.zoom_at(1 if e.delta > 0 else -1, e.x, e.y))
        for event, step in (("<Button-4>", 1), ("<Button-5>", -1)):
            self.canvas.bind(event, lambda e, d=step: self.zoom_at(d, e.x, e.y))
        self.canvas.bind("<Unmap>", lambda _: self.invalidate_tiles())
        self.canvas.bind("<Map>", lambda _: self.draw())
        view = ttk.Frame(self)
        view.pack(fill="x", pady=2)
        for label, fn in (("−", lambda: self.zoom_at(-1)), ("＋", lambda: self.zoom_at(1)), ("全経路", self.fit)):
            ttk.Button(view, text=label, width=6, command=fn).pack(side="left")
        self.credit = ttk.Label(view, text="© OpenStreetMap contributors", cursor="hand2", foreground="#286155")
        self.credit.bind("<Button-1>", lambda _: webbrowser.open("https://www.openstreetmap.org/copyright"))
        ttk.Label(self, textvariable=self.fix_status).pack(anchor="w")
        trim = ttk.Frame(self)
        trim.pack(fill="x", pady=(3, 0))
        ttk.Button(trim, text="開始をここに", command=app.set_in).pack(side="left")
        ttk.Button(trim, text="終了をここに", command=app.set_out).pack(side="left", padx=3)
        ttk.Label(self, textvariable=self.bounds_text).pack(anchor="w")
        self.poll_id = self.after(100, self.poll)

    def destroy(self):
        self.ticket += 1
        self.invalidate_tiles()
        self.after_cancel(self.poll_id)
        super().destroy()

    def set_video(self, info, original=None):
        self.info = info
        companion = Path(info.path).with_suffix(gps.SUFFIX)
        self.source = companion if companion.is_file() else original or info.path
        self.ticket += 1
        self.track = None
        self.projected.clear()
        self.images.clear()
        self.online.set(False)
        self.credit.pack_forget()
        self.started = False
        self.save_button.state(["disabled"])
        self.status.set("GPSを確認します。")
        self.fix_status.set("")
        self.draw()
        if self.winfo_ismapped():
            self.activate()

    def activate(self):
        if self.info and not self.started:
            self.start(self.source)
        elif self.track:
            self.draw()

    def choose(self):
        if not self.info:
            self.status.set("先に編集する動画を開いてください。")
            return
        path = filedialog.askopenfilename(parent=self, title="同じ撮影区間の元動画またはQuickCut GPSを選ぶ",
                                         filetypes=[("GPSファイル・元動画", "*.json *.mp4 *.MP4 *.mov *.MOV"),
                                                    ("すべて", "*")])
        if path:
            self.start(path)

    def start(self, path):
        self.started = True
        self.ticket += 1
        ticket, info = self.ticket, self.info
        self.track = None
        self.projected.clear()
        self.online.set(False)
        self.credit.pack_forget()
        self.save_button.state(["disabled"])
        self.draw()
        self.status.set("GPSを読み込み中…")

        def read():
            try:
                track = gps.read_track(path, info.engine or self.app.ffmpeg, info.duration, info.fps,
                                       external=Path(path) != Path(info.path))
                self.events.put(("track", ticket, track))
            except Exception as exc:
                self.events.put(("fail", ticket, str(exc)))
        self.loaded.submit(read)

    def save(self):
        if not self.track:
            return
        file = Path(self.info.path)
        path = filedialog.asksaveasfilename(parent=self, title="位置情報を含むGPSファイルの保存先",
                                            initialdir=file.parent, initialfile=file.with_suffix(gps.SUFFIX).name,
                                            defaultextension=".json", filetypes=[("QuickCut GPS", "*.json")])
        if path:
            try:
                self.track.save(path)
            except (ValueError, OSError) as exc:
                messagebox.showerror("GPSを保存できません", str(exc), parent=self)

    def poll(self):
        try:
            while True:
                kind, ticket, value = self.events.get_nowait()
                if kind in ("tile", "tile_error"):
                    if self.tile_ticket == ticket and self.online.get():
                        if kind == "tile":
                            key, data = value
                            try:
                                self.images[key] = tk.PhotoImage(master=self.canvas, data=data)
                                self.place_tile(key)
                            except tk.TclError:
                                self.status.set("道路地図を表示できません。経路から地点を選べます。")
                        else:
                            self.status.set("道路地図を取得できません。経路から地点を選べます。")
                    continue
                if ticket != self.ticket:
                    continue
                if kind == "fail":
                    self.status.set(value)
                elif not value.points:
                    self.status.set("有効なGPS測位点がありません。同じ撮影の元動画またはGPSファイルを選べます。")
                else:
                    self.track = value
                    self.projected = []
                    for p in value.points:
                        x, y = project(p.lat, p.lon)
                        if self.projected:
                            x += round(self.projected[-1][0]-x)
                        self.projected.append((x, y))
                    self.status.set(f"{len(value.points):,} 測位点　経路をクリックして動画を移動")
                    self.save_button.state(["!disabled"])
                    self.fit()
        except queue.Empty:
            pass
        self.poll_id = self.after(100, self.poll)

    def fit(self):
        if not self.projected:
            return
        xs, ys = zip(*self.projected)
        self.center = ((min(xs)+max(xs))/2, (min(ys)+max(ys))/2)
        width = max(100, self.canvas.winfo_width()-40)
        height = max(100, self.canvas.winfo_height()-40)
        ratio = min(width/max(1e-10, max(xs)-min(xs)), height/max(1e-10, max(ys)-min(ys)))
        self.zoom = max(1, min(19, math.floor(math.log2(ratio/256))))
        self.draw()

    def screen(self, x, y):
        scale = 256*2**self.zoom
        return ((x-self.center[0])*scale+self.canvas.winfo_width()/2,
                (y-self.center[1])*scale+self.canvas.winfo_height()/2)

    def zoom_at(self, delta, x=None, y=None):
        z = max(1, min(19, self.zoom+delta))
        if x is not None:
            factor = (2**-self.zoom - 2**-z)/256
            self.center = (self.center[0]+(x-self.canvas.winfo_width()/2)*factor,
                           self.center[1]+(y-self.canvas.winfo_height()/2)*factor)
        self.zoom = z
        self.draw()

    def down(self, event):
        self.press = event.x, event.y, self.center

    def drag(self, event):
        if self.press:
            x, y, center = self.press
            scale = 256*2**self.zoom
            if abs(event.x-x)+abs(event.y-y) > 4:
                self.center = center[0]-(event.x-x)/scale, center[1]-(event.y-y)/scale
                self.draw()

    def up(self, event):
        press, self.press = self.press, None
        if not press or not self.track or abs(event.x-press[0])+abs(event.y-press[1]) > 5:
            return
        # Keep separate visits to the same place, especially on return trips.
        candidates = []
        for p, xy in zip(self.track.points, self.projected):
            x, y = self.screen(*xy)
            distance = (x-event.x)**2+(y-event.y)**2
            if distance <= 12**2:
                if not candidates or p.time-candidates[-1][0] > 2 or p.segment != candidates[-1][3]:
                    candidates.append([p.time, distance, p.time, p.segment])
                else:
                    candidates[-1][0] = p.time
                    if distance < candidates[-1][1]:
                        candidates[-1][1:3] = distance, p.time
        if len(candidates) == 1:
            self.app.seek(candidates[0][2])
        elif candidates:
            menu = tk.Menu(self, tearoff=False)
            for _, _, t, _ in candidates:
                menu.add_command(label=f"{core.fmt_time(t)} に移動", command=lambda t=t: self.app.seek(t))
            try:
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()
        else:
            self.fix_status.set("経路の線をクリックしてください。")

    def draw(self):
        self.invalidate_tiles()
        c = self.canvas
        c.delete("all")
        if not self.projected:
            return
        if self.online.get() and c.winfo_ismapped():
            for key in self.images:
                if key[0] == self.zoom:
                    self.place_tile(key)
            self.scheduled = self.after(180, self.show_tiles)
        line = []
        prev = None
        for xy, p in zip(self.projected, self.track.points):
            if prev != p.segment:
                self.route_line(line)
                line = []
            x, y = self.screen(*xy)
            if not line or abs(x-line[-2]) + abs(y-line[-1]) >= 1:
                line.extend([x, y])
            prev = p.segment
        self.route_line(line)
        self.update_selection()
        self.update_position()

    def route_line(self, coords):
        if len(coords) >= 4:
            self.canvas.create_line(coords, fill="#ffffff", width=6)
            self.canvas.create_line(coords, fill="#08776c", width=3)
        elif coords:
            x, y = coords
            self.canvas.create_oval(x-2, y-2, x+2, y+2, fill="#08776c")

    def marker(self, p, color, tag, label=""):
        if p is None:
            return
        x, y = project(p.lat, p.lon)
        x, y = self.screen(x+round(self.center[0]-x), y)
        self.canvas.create_oval(x-5, y-5, x+5, y+5, fill=color, outline="white", width=2, tags=tag)
        if label:
            self.canvas.create_text(x+8, y-9, text=label, fill=color, anchor="w", tags=tag)

    def update_position(self):
        self.canvas.delete("cursor")
        if self.track:
            t = self.app.cur_t
            point = self.track.position(t)
            self.marker(point, "#c83d27", "cursor")
            self.fix_status.set(core.fmt_time(t) + ("　● 撮影位置" if point else "　この時刻は未測位"))

    def update_selection(self):
        self.canvas.delete("bound")
        a, b = self.app.var_in.get(), self.app.var_out.get()
        self.bounds_text.set(f"開始 {a or '—'}　　 終了 {b or '—'}")
        if self.track:
            try:
                interval = self.app._draft_range()
            except ValueError:
                interval = None
            if interval and a and b:
                coords = []
                segment = None
                for p, xy in zip(self.track.points, self.projected):
                    if interval[0] <= p.time <= interval[1]:
                        if segment != p.segment:
                            if len(coords) >= 4:
                                self.canvas.create_line(coords, fill="#d78428", width=4, tags="bound")
                            coords = []
                        coords.extend(self.screen(*xy))
                        segment = p.segment
                if len(coords) >= 4:
                    self.canvas.create_line(coords, fill="#d78428", width=4, tags="bound")
            for value, label, color in ((a, "開始", "#006652"), (b, "終了", "#8742a5")):
                try:
                    self.marker(self.track.position(core.parse_time(value)), color, "bound", label)
                except ValueError:
                    pass
            self.canvas.tag_raise("cursor")

    def toggle_tiles(self):
        if self.online.get():
            if not self.track or not messagebox.askyesno("道路地図を表示",
                    "表示範囲の地図をOpenStreetMapから取得します。地図の範囲が配信元に伝わります。表示しますか？",
                    parent=self):
                self.online.set(False)
        if self.online.get():
            self.credit.pack(side="right")
        else:
            self.credit.pack_forget()
        self.draw()

    def invalidate_tiles(self):
        self.tile_ticket += 1
        if self.scheduled is not None:
            self.after_cancel(self.scheduled)
            self.scheduled = None

    def place_tile(self, key):
        z, x, y = key
        n = 2**z
        sx, sy = self.screen(x/n, y/n)
        tile = self.canvas.create_image(sx, sy, anchor="nw", image=self.images[key], tags="tile")
        self.canvas.tag_lower(tile)

    def show_tiles(self):
        self.scheduled = None
        if not self.canvas.winfo_ismapped() or not self.online.get():
            return
        n = 2**self.zoom
        w, h = self.canvas.winfo_width()/512, self.canvas.winfo_height()/512
        cx, cy = self.center[0]*n, self.center[1]*n
        keys = [(self.zoom, x, y) for y in range(max(0, math.floor(cy-h)), min(n, math.ceil(cy+h)))
                for x in range(math.floor(cx-w), math.ceil(cx+w))]
        self.images = {k: self.images[k] for k in keys if k in self.images}
        keys.sort(key=lambda k: (k[1]+0.5-cx)**2 + (k[2]+0.5-cy)**2)
        missing = [k for k in keys if k not in self.images]
        ticket = self.tile_ticket

        def load():
            for key in missing:
                if self.tile_ticket != ticket:
                    return
                z, x, y = key
                try:
                    data = map_tiles.get_tile(z, x % n, y)
                except (OSError, ValueError):
                    self.events.put(("tile_error", ticket, None))
                    return
                self.events.put(("tile", ticket, (key, data)))
        self.tiles.submit(load)
