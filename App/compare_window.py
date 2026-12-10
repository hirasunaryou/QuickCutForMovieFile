"""QuickCut - 2画面比較ウィンドウ（2本の動画を横/縦に並べて1本に書き出す）"""
from __future__ import annotations

import base64
import os
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from App import APP_NAME
from App import quickcut_core as core
from App.sequence_core import is_same_output

PANEL_W, PANEL_H = 420, 236
class VideoPanel(ttk.LabelFrame):
    """1本分の動画: 読み込み・シーク・開始位置・ラベル・トリミング"""

    def __init__(self, master, win: "CompareWindow", idx: int, title: str):
        super().__init__(master, text=title, padding=6)
        self.win, self.idx = win, idx
        self.info: core.MediaInfo | None = None
        self.cur_t = 0.0
        self._gen = 0
        self._load_id = 0
        self.loading = False
        self._load_tasks = core.LatestTask()
        self._frame_tasks = core.LatestTask()
        self._preview_error = None
        self._after = None
        self._photo = None
        self._disp = (1.0, 0, 0, 0, 0)
        self._drag = None
        self.crop = None  # (x,y,w,h)

        r = ttk.Frame(self)
        r.pack(fill="x")
        ttk.Button(r, text="開く", command=self.ask_open).pack(side="left")
        self.var_info = tk.StringVar(value="動画を選択してください")
        ttk.Label(r, textvariable=self.var_info).pack(side="left", padx=6)

        self.canvas = tk.Canvas(self, width=PANEL_W, height=PANEL_H, bg="#202020", highlightthickness=0,
                                cursor="crosshair")
        self.canvas.pack(pady=(4, 0))
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._motion)
        self.canvas.bind("<ButtonRelease-1>", self._release)

        self.var_pos = tk.DoubleVar(value=0)
        self.scale = ttk.Scale(self, from_=0, to=1, variable=self.var_pos, command=self._on_scale)
        self.scale.pack(fill="x", pady=(4, 0))

        n = ttk.Frame(self)
        n.pack(fill="x", pady=2)
        for txt, d in (("-1s", -1), ("-1コマ", "f-"), ("+1コマ", "f+"), ("+1s", 1)):
            ttk.Button(n, text=txt, width=6, command=lambda d=d: self.step(d)).pack(side="left", padx=1)
        self.var_time = tk.StringVar(value="00:00:00.00")
        ttk.Label(n, textvariable=self.var_time, font=("Consolas", 10)).pack(side="right")

        s = ttk.Frame(self)
        s.pack(fill="x", pady=2)
        ttk.Button(s, text="現在位置を開始に", command=self.set_start).pack(side="left")
        ttk.Label(s, text="開始").pack(side="left", padx=(6, 2))
        self.var_start = tk.StringVar(value="00:00:00.00")
        e = ttk.Entry(s, textvariable=self.var_start, width=12)
        e.pack(side="left")
        e.bind("<Return>", lambda ev: self.win.update_estimate())
        ttk.Button(s, text="開始へ移動", command=self.goto_start).pack(side="left", padx=4)

        lb = ttk.Frame(self)
        lb.pack(fill="x", pady=2)
        ttk.Label(lb, text="ラベル").pack(side="left")
        self.var_label = tk.StringVar(value=("A" if idx == 0 else "B"))
        ttk.Entry(lb, textvariable=self.var_label, width=22).pack(side="left", padx=4)
        self.var_crop_txt = tk.StringVar(value="切り抜き: なし（映像上をドラッグで指定）")
        ttk.Label(lb, textvariable=self.var_crop_txt, foreground="#666").pack(side="left", padx=4)
        ttk.Button(lb, text="解除", width=5, command=self.clear_crop).pack(side="left")

        if win.has_dnd:
            from tkinterdnd2 import DND_FILES  # type: ignore
            self.canvas.drop_target_register(DND_FILES)
            self.canvas.dnd_bind("<<Drop>>", lambda ev: self.load(self.tk.splitlist(ev.data)[0]))

    # --- 読み込み
    def ask_open(self):
        p = filedialog.askopenfilename(parent=self.win, title="動画を開く", filetypes=core.VIDEO_TYPES)
        if p:
            self.load(p)

    def load(self, path):
        if self.win.runner:
            return
        self._load_id += 1
        ticket = self._load_id
        self.loading = True
        self._gen += 1
        self.var_info.set("映像を読み込み中…")
        def work():
            try:
                info, frame = core.open_media(self.win.ffmpeg, path, PANEL_W, PANEL_H)
                self.win.q.put(("opened", self.idx, ticket, info, frame))
            except Exception as exc:
                self.win.q.put(("open_error", self.idx, ticket, str(exc)))
        self._load_tasks.submit(work)

    def accept(self, info, frame):
        path = info.path
        self.info = info
        self._gen += 1
        self._preview_error = None
        self.crop = None
        self._update_crop_txt()
        self.var_info.set(os.path.basename(path)[:28] + "  " + info.short())
        self.var_label.set(os.path.splitext(os.path.basename(path))[0][:30])
        self.scale.configure(to=max(info.duration, 0.01))
        self.var_start.set(core.fmt_time(0))
        self.cur_t = 0.0
        self.var_pos.set(0)
        self.var_time.set(core.fmt_time(0))
        self.show(self._gen, frame)
        self.win.on_loaded(self)

    # --- シーク
    def _on_scale(self, _v):
        if self.info:
            old = self.cur_t
            self.cur_t = float(self.var_pos.get())
            self._after_seek(self.cur_t - old)

    def seek(self, t, propagate=True):
        if not self.info:
            return
        old = self.cur_t
        self.cur_t = max(0.0, min(t, self.info.duration))
        self.var_pos.set(self.cur_t)
        self._after_seek(self.cur_t - old if propagate else 0)

    def _after_seek(self, delta):
        self.var_time.set(core.fmt_time(self.cur_t))
        self._request()
        if delta and self.win.var_link.get():
            other = self.win.panels[1 - self.idx]
            other.seek(other.cur_t + delta, propagate=False)

    def step(self, d):
        if not self.info:
            return
        if d in ("f-", "f+"):
            d = (-1 if d == "f-" else 1) / self.info.fps
        self.seek(self.cur_t + d)

    def set_start(self):
        if self.info:
            self.var_start.set(core.fmt_time(self.cur_t))
            self.win.update_estimate()

    def get_start(self) -> float:
        return core.parse_time(self.var_start.get() or "0")

    def goto_start(self):
        try:
            self.seek(self.get_start(), propagate=False)
        except ValueError:
            pass

    # --- プレビュー
    def _request(self):
        self._gen += 1
        if self._after:
            self.after_cancel(self._after)
        self._after = self.after(120, self._fetch)

    def _fetch(self):
        self._after = None
        if not self.info or self.loading:
            return
        gen, t, info = self._gen, self.cur_t, self.info

        def work():
            try:
                data = core.grab_frame_png(info.engine, info.path, t, PANEL_W, PANEL_H, info)
                self.win.q.put(("frame", self.idx, gen, data))
            except Exception as e:
                self.win.q.put(("frame_error", self.idx, gen, str(e)))

        self._frame_tasks.submit(work)

    def show(self, gen, data):
        if gen != self._gen or not data or not self.info:
            return
        try:
            img = tk.PhotoImage(data=base64.b64encode(data).decode("ascii"))
        except tk.TclError:
            return
        self._photo = img
        iw, ih = img.width(), img.height()
        ox, oy = (PANEL_W - iw) // 2, (PANEL_H - ih) // 2
        self._disp = (iw / max(self.info.width, 1), ox, oy, iw, ih)
        self.canvas.delete("all")
        self.canvas.create_image(ox, oy, anchor="nw", image=img)
        self._draw_crop()

    # --- 切り抜き
    def _to_src(self, cx, cy):
        s, ox, oy, iw, ih = self._disp
        return ((min(max(cx, ox), ox + iw) - ox) / s, (min(max(cy, oy), oy + ih) - oy) / s)

    def _press(self, ev):
        if self.info:
            self._drag = self._to_src(ev.x, ev.y)

    def _motion(self, ev):
        if not self._drag or not self.info:
            return
        (x0, y0), (x1, y1) = self._drag, self._to_src(ev.x, ev.y)
        x, y, w, h = min(x0, x1), min(y0, y1), abs(x1 - x0), abs(y1 - y0)
        self.crop = (int(x) // 2 * 2, int(y) // 2 * 2, max(2, int(w) // 2 * 2), max(2, int(h) // 2 * 2))
        self._draw_crop()

    def _release(self, ev):
        if self._drag:
            self._drag = None
            if self.crop and (self.crop[2] < 16 or self.crop[3] < 16):
                self.crop = None
                self._draw_crop()
            self._update_crop_txt()

    def clear_crop(self):
        self.crop = None
        self._draw_crop()
        self._update_crop_txt()

    def _update_crop_txt(self):
        self.var_crop_txt.set(f"切り抜き: {self.crop[2]}x{self.crop[3]}" if self.crop
                              else "切り抜き: なし（映像上をドラッグで指定）")

    def _draw_crop(self):
        self.canvas.delete("crop")
        if not self.crop:
            return
        s, ox, oy = self._disp[:3]
        x, y, w, h = self.crop
        self.canvas.create_rectangle(ox + x * s, oy + y * s, ox + (x + w) * s, oy + (y + h) * s,
                                     outline="#ffcc00", width=2, tags="crop")


class CompareWindow(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.ffmpeg = app.ffmpeg
        self.has_dnd = getattr(app, "has_dnd", False)
        self.title(f"{APP_NAME}  ·  2画面比較")
        self.q: queue.Queue = queue.Queue()
        self.runner: core.Runner | None = None
        self.last_out: str | None = None
        self.font = core.find_font()
        self.can_text = bool(self.ffmpeg and core.has_filter(self.ffmpeg, "drawtext") and self.font)
        self._pv_win = None
        self._pv_photo = None

        root = ttk.Frame(self, padding=8)
        root.pack(fill="both", expand=True)

        pf = ttk.Frame(root)
        pf.pack(fill="x")
        self.panels = [VideoPanel(pf, self, 0, "動画 A（左 / 上）"), VideoPanel(pf, self, 1, "動画 B（右 / 下）")]
        self.panels[0].pack(side="left", fill="both", expand=True)
        self.panels[1].pack(side="left", fill="both", expand=True, padx=(8, 0))

        lk = ttk.Frame(root)
        lk.pack(fill="x", pady=(4, 0))
        self.var_link = tk.BooleanVar(value=False)
        ttk.Checkbutton(lk, text="連動シーク（片方を動かすと、もう片方も同じだけ動く）",
                        variable=self.var_link).pack(side="left")
        ttk.Button(lk, text="両方を開始位置へ", command=self.both_to_start).pack(side="left", padx=8)
        ttk.Label(lk, text="使い方: 両方の動画で「同じ瞬間」（スタート合図など）を表示 →「現在位置を開始に」→ 連動ONで確認",
                  foreground="#666").pack(side="left", padx=4)

        bottom = ttk.Frame(root)
        bottom.pack(fill="x", pady=(6, 0))

        # レイアウト設定
        sf = ttk.LabelFrame(bottom, text="並べ方・表示", padding=6)
        sf.pack(side="left", fill="both", expand=True)
        self.var_layout = tk.StringVar(value="h")
        ttk.Radiobutton(sf, text="横並び（左右）", variable=self.var_layout, value="h",
                        command=self._layout_changed).grid(row=0, column=0, sticky="w")
        ttk.Radiobutton(sf, text="縦並び（上下）", variable=self.var_layout, value="v",
                        command=self._layout_changed).grid(row=0, column=1, sticky="w")
        self.lbl_size = ttk.Label(sf, text="各映像の高さ")
        self.lbl_size.grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.var_size = tk.StringVar(value="720")
        ttk.Combobox(sf, textvariable=self.var_size, width=8,
                     values=["360", "480", "540", "720", "1080"]).grid(row=1, column=1, sticky="w", pady=(4, 0))
        ttk.Label(sf, text="境界線").grid(row=2, column=0, sticky="w", pady=(4, 0))
        gf = ttk.Frame(sf)
        gf.grid(row=2, column=1, sticky="w", pady=(4, 0))
        self.var_gap = tk.StringVar(value="8")
        ttk.Spinbox(gf, from_=0, to=100, increment=2, textvariable=self.var_gap, width=5).pack(side="left")
        ttk.Label(gf, text="px").pack(side="left")
        self.var_gapcolor = tk.StringVar(value="白")
        ttk.Combobox(gf, textvariable=self.var_gapcolor, state="readonly", width=5,
                     values=["白", "黒", "灰"]).pack(side="left", padx=4)
        ttk.Label(sf, text="ラベル位置").grid(row=3, column=0, sticky="w", pady=(4, 0))
        self.var_lpos = tk.StringVar(value="左上")
        ttk.Combobox(sf, textvariable=self.var_lpos, state="readonly", width=8,
                     values=["左上", "左下", "上中央", "表示しない"]).grid(row=3, column=1, sticky="w", pady=(4, 0))
        self.var_timer = tk.BooleanVar(value=False)
        ttk.Checkbutton(sf, text="経過時間を表示（右下）", variable=self.var_timer).grid(row=4, column=0, columnspan=2,
                                                                                 sticky="w", pady=(4, 0))
        if not self.can_text:
            ttk.Label(sf, text="※この ffmpeg / フォントでは文字描画が使えないため\n  ラベル・経過時間は描画されません",
                      foreground="#c60").grid(row=5, column=0, columnspan=2, sticky="w")

        # 長さ・音声
        lf = ttk.LabelFrame(bottom, text="長さ・音声", padding=6)
        lf.pack(side="left", fill="both", expand=True, padx=(8, 0))
        self.var_fit = tk.StringVar(value="shortest")
        ttk.Radiobutton(lf, text="短い方に合わせて終了", variable=self.var_fit, value="shortest",
                        command=self.update_estimate).grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Radiobutton(lf, text="長い方まで（先に終わった方は最後のコマで静止）", variable=self.var_fit,
                        value="longest", command=self.update_estimate).grid(row=1, column=0, columnspan=2, sticky="w")
        ttk.Label(lf, text="比較する長さ（秒）").grid(row=2, column=0, sticky="w", pady=(4, 0))
        self.var_len = tk.StringVar(value="")
        e = ttk.Entry(lf, textvariable=self.var_len, width=10)
        e.grid(row=2, column=1, sticky="w", pady=(4, 0))
        ttk.Label(lf, text="空欄＝最後まで / 1:30 形式も可", foreground="#666").grid(row=3, column=0, columnspan=2,
                                                                         sticky="w")
        ttk.Label(lf, text="音声").grid(row=4, column=0, sticky="w", pady=(4, 0))
        self.var_audio = tk.StringVar(value="なし")
        ttk.Combobox(lf, textvariable=self.var_audio, state="readonly", width=12,
                     values=["なし", "Aの音声", "Bの音声", "AとBをミックス"]).grid(row=4, column=1, sticky="w",
                                                                         pady=(4, 0))
        for v in (self.var_len, self.var_size, self.var_gap):
            v.trace_add("write", lambda *a: self.update_estimate())

        # 書き出し
        of = ttk.LabelFrame(bottom, text="書き出し", padding=6)
        of.pack(side="left", fill="both", expand=True, padx=(8, 0))
        of.columnconfigure(1, weight=1)
        ttk.Label(of, text="保存先").grid(row=0, column=0, sticky="w")
        self.var_outdir = tk.StringVar()
        ttk.Entry(of, textvariable=self.var_outdir, width=24).grid(row=0, column=1, sticky="ew", padx=4)
        ttk.Button(of, text="…", width=3, command=self.ask_outdir).grid(row=0, column=2)
        ttk.Label(of, text="ファイル名").grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.var_outname = tk.StringVar(value="compare")
        ttk.Entry(of, textvariable=self.var_outname, width=24).grid(row=1, column=1, sticky="ew", padx=4,
                                                                   pady=(4, 0))
        ttk.Label(of, text="画質・容量・FPS・速度はメイン画面の設定を使用", foreground="#666").grid(
            row=2, column=0, columnspan=3, sticky="w", pady=(4, 0))
        self.var_est = tk.StringVar()
        ttk.Label(of, textvariable=self.var_est, foreground="#0a5").grid(row=3, column=0, columnspan=3, sticky="w")
        bf = ttk.Frame(of)
        bf.grid(row=4, column=0, columnspan=3, sticky="w", pady=(4, 0))
        ttk.Button(bf, text="合成プレビュー", command=self.preview).pack(side="left")
        self.btn_export = ttk.Button(bf, text="書き出し", style="Big.TButton", command=self.export)
        self.btn_export.pack(side="left", padx=4)
        self.btn_cancel = ttk.Button(bf, text="中止", command=self.cancel, state="disabled")
        self.btn_cancel.pack(side="left")
        ttk.Button(bf, text="再生", command=self.play_out).pack(side="left", padx=4)
        self.prog = ttk.Progressbar(of, maximum=1000)
        self.prog.grid(row=5, column=0, columnspan=3, sticky="ew", pady=(4, 0))
        self.var_status = tk.StringVar(value="待機中")
        ttk.Label(of, textvariable=self.var_status, wraplength=320).grid(row=6, column=0, columnspan=3, sticky="w")

        self.protocol("WM_DELETE_WINDOW", self._close)
        self._poll_id = self.after(100, self._poll)

    # ------------------------------------------------------------------
    def on_loaded(self, panel):
        if not self.var_outdir.get():
            self.var_outdir.set(os.path.dirname(panel.info.path))
        a, b = self.panels
        if a.info and b.info:
            na = os.path.splitext(os.path.basename(a.info.path))[0][:20]
            nb = os.path.splitext(os.path.basename(b.info.path))[0][:20]
            self.var_outname.set(f"compare_{na}_vs_{nb}")
        self.update_estimate()

    def _layout_changed(self):
        self.lbl_size.configure(text="各映像の高さ" if self.var_layout.get() == "h" else "各映像の幅")
        self.update_estimate()

    def both_to_start(self):
        for p in self.panels:
            p.goto_start()

    def ask_outdir(self):
        d = filedialog.askdirectory(parent=self, initialdir=self.var_outdir.get() or None)
        if d:
            self.var_outdir.set(d)

    def play_out(self):
        if self.last_out and os.path.exists(self.last_out):
            core.open_with_os(self.last_out)

    def _collect(self) -> core.CompareSettings:
        a, b = self.panels
        if a.loading or b.loading:
            raise ValueError("映像を読み込み中です。")
        if not (a.info and b.info):
            raise ValueError("動画 A と 動画 B の両方を開いてください。")
        try:
            starts = (a.get_start(), b.get_start())
        except ValueError:
            raise ValueError("開始位置の時刻形式が正しくありません。")
        ln = self.var_len.get().strip()
        try:
            length = core.parse_time(ln) if ln else None
        except ValueError:
            raise ValueError("比較する長さは 秒 または 1:30 形式で入力してください。")
        try:
            size = int(float(self.var_size.get()))
            gap = int(float(self.var_gap.get() or 0))
        except ValueError:
            raise ValueError("サイズ・境界線には数値を入力してください。")
        if not 64 <= size <= 4096:
            raise ValueError("サイズは 64〜4096 の範囲で指定してください。")
        lpos = {"左上": "top-left", "左下": "bottom-left", "上中央": "top-center"}.get(self.var_lpos.get())
        labels = (a.var_label.get(), b.var_label.get()) if lpos else ("", "")
        return core.CompareSettings(
            starts=starts, length=length if length and length > 0 else None, fit=self.var_fit.get(),
            layout=self.var_layout.get(), size=size, gap=max(0, min(gap, 100)),
            gap_color={"白": "white", "黒": "black", "灰": "gray"}[self.var_gapcolor.get()],
            labels=labels, label_pos=lpos or "top-left", timer=self.var_timer.get(),
            audio={"なし": "none", "Aの音声": "a", "Bの音声": "b", "AとBをミックス": "mix"}[self.var_audio.get()],
            crops=(a.crop, b.crop))

    def _encode_settings(self) -> core.EditSettings:
        st = self.app._collect(include_trim=False)
        if st.mode == "copy":
            st.mode = "crf"
        st.crop, st.height, st.segments = None, None, []
        return st

    def update_estimate(self):
        try:
            cs = self._collect()
            st = self.app._collect(include_trim=False)
            a, b = self.panels
            da, db, total = core.compare_durations(a.info, b.info, cs)
        except Exception:
            self.var_est.set("")
            return
        self.var_est.set(f"A {da:.1f}秒 / B {db:.1f}秒 → 出力 {core.fmt_time(total / st.speed)}")

    # ------------------------------------------------------------------ 合成プレビュー
    def preview(self):
        try:
            cs = self._collect()
        except (ValueError, OSError) as e:
            messagebox.showwarning("2画面比較", str(e), parent=self)
            return
        a, b = self.panels
        offset = max(0.0, a.cur_t - cs.starts[0])
        self.var_status.set(f"合成プレビュー作成中…（開始から {offset:.2f}秒 の位置）")

        def work():
            data, err = core.compare_preview_png(self.ffmpeg, a.info, b.info, cs, offset, self.font, 1000, 560)
            self.q.put(("preview", data, err, offset))

        threading.Thread(target=work, daemon=True).start()

    def _show_preview(self, data, err, offset):
        if not data:
            self.var_status.set("プレビューを作れませんでした")
            messagebox.showerror("2画面比較", err[-2000:] or "不明なエラー", parent=self)
            return
        self.var_status.set(f"合成プレビュー: 開始から {offset:.2f}秒（動画Aの現在位置基準）")
        img = tk.PhotoImage(data=base64.b64encode(data).decode("ascii"))
        if not (self._pv_win and self._pv_win.winfo_exists()):
            self._pv_win = tk.Toplevel(self)
            self._pv_win.title("合成プレビュー")
            self._pv_lbl = ttk.Label(self._pv_win)
            self._pv_lbl.pack()
        self._pv_photo = img
        self._pv_lbl.configure(image=img)
        self._pv_win.lift()

    # ------------------------------------------------------------------ 書き出し
    def export(self):
        if self.runner:
            return
        try:
            cs = self._collect()
            st = self._encode_settings()
        except (ValueError, OSError) as e:
            messagebox.showwarning("2画面比較", str(e), parent=self)
            return
        a, b = self.panels
        outdir = self.var_outdir.get().strip() or os.path.dirname(a.info.path)
        name = self.var_outname.get().strip() or "compare"
        for ch in '\\/:*?"<>|':
            name = name.replace(ch, "_")
        try:
            os.makedirs(outdir, exist_ok=True)
            steps, temps = core.build_compare_steps(self.ffmpeg, a.info, b.info, cs, st,
                                                    os.path.join(outdir, name), self.font)
        except (ValueError, OSError) as e:
            messagebox.showwarning("2画面比較", str(e), parent=self)
            return
        out = steps[0].output
        if is_same_output(out, [p.info.path for p in self.panels]):
            core.cleanup(temps)
            messagebox.showerror("2画面比較", "出力先が元の動画と同じです。", parent=self)
            return
        if os.path.exists(out) and not messagebox.askyesno("2画面比較", f"{os.path.basename(out)} を上書きしますか？",
                                                           parent=self):
            core.cleanup(temps)
            return
        self.runner = core.Runner()
        self.btn_export.state(["disabled"])
        self.btn_cancel.state(["!disabled"])
        self.prog["value"] = 0

        def work():
            try:
                self.runner.export_steps(steps, [out], lambda i, n, r, lab: self.q.put(("prog", r)))
                self.q.put(("done", out))
            except Exception as e:
                self.q.put(("error", str(e)))
            finally:
                core.cleanup(temps)

        threading.Thread(target=work, daemon=True).start()

    def cancel(self):
        if self.runner:
            self.runner.cancel()

    def _finish(self):
        self.runner = None
        self.btn_export.state(["!disabled"])
        self.btn_cancel.state(["disabled"])

    def _poll(self):
        if not self.winfo_exists():
            return
        try:
            while True:
                m = self.q.get_nowait()
                if m[0] in ("opened", "open_error"):
                    panel = self.panels[m[1]]
                    if panel._load_id != m[2]:
                        continue
                    panel.loading = False
                    if m[0] == "opened":
                        panel.accept(m[3], m[4])
                    else:
                        panel.var_info.set(os.path.basename(panel.info.path) if panel.info else "動画を選択してください")
                        messagebox.showerror("動画を開けませんでした", m[3], parent=self)
                elif m[0] == "frame":
                    self.panels[m[1]].show(m[2], m[3])
                elif m[0] == "frame_error":
                    _, idx, gen, detail = m
                    panel = self.panels[idx]
                    if gen == panel._gen:
                        panel.canvas.delete("all")
                        panel._disp = (1.0, 0, 0, 0, 0)
                        panel.canvas.create_text(PANEL_W // 2, PANEL_H // 2,
                                                 text="プレビューを表示できません", fill="white")
                        if panel._preview_error != panel.info.path:
                            panel._preview_error = panel.info.path
                            messagebox.showwarning("2画面比較", detail, parent=self)
                elif m[0] == "preview":
                    self._show_preview(m[1], m[2], m[3])
                elif m[0] == "prog":
                    self.prog["value"] = int(m[1] * 1000)
                    self.var_status.set(f"書き出し中… {int(m[1] * 100)}%")
                elif m[0] == "done":
                    self.last_out = m[1]
                    self._finish()
                    self.prog["value"] = 1000
                    mb = os.path.getsize(m[1]) / 1024 / 1024 if os.path.exists(m[1]) else 0
                    self.var_status.set(f"完了: {os.path.basename(m[1])}（{mb:.1f}MB）")
                elif m[0] == "error":
                    self._finish()
                    self.prog["value"] = 0
                    if "中止" in m[1]:
                        self.var_status.set("中止しました")
                    else:
                        self.var_status.set("エラーが発生しました")
                        messagebox.showerror("2画面比較", m[1][-3000:], parent=self)
        except queue.Empty:
            pass
        if self.winfo_exists():
            self._poll_id = self.after(100, self._poll)

    def _close(self):
        if self.runner and not messagebox.askyesno("2画面比較", "書き出し中です。中止して閉じますか？", parent=self):
            return
        self.after_cancel(self._poll_id)
        self.cancel()
        self.app._compare_win = None
        self.destroy()
