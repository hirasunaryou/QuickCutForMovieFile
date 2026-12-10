"""QuickCut - 動画プレーヤー・編集アプリ (tkinter + ffmpeg)

機能: 区間切り出し（複数区間の結合/個別）・画面トリミング（ドラッグ指定）・
      解像度変更・FPS変更・早送り/スロー・音声削除・容量圧縮（画質指定/目標サイズ/無劣化カット）・
      2画面比較（2本を横/縦に並べて1本に）
"""
from __future__ import annotations

import base64
import math
import os
import queue
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from App import APP_NAME, __version__ as VERSION
from App import gopro_recovery
from App import quickcut_core as core
from App import studio_ui as ui
from App.gps_map import GPSMap
from App.preview_player import PreviewPlayer
from App.sequence_core import is_same_output

RATES = ("0.25×", "0.5×", "0.75×", "1×", "1.25×", "1.5×", "2×", "4×", "8×")

# ドラッグ&ドロップ（tkinterdnd2 が入っていれば有効）
try:
    from tkinterdnd2 import DND_FILES, TkinterDnD  # type: ignore
    _TkBase = TkinterDnD.Tk
    HAS_DND = True
except Exception:
    _TkBase = tk.Tk
    HAS_DND = False


def open_with_os(path: str):
    try:
        core.open_with_os(path)
    except Exception as e:
        messagebox.showerror(APP_NAME, f"開けませんでした:\n{e}")


class App(_TkBase):
    def __init__(self, initial_file: str | None = None):
        super().__init__()
        self.title(f"{APP_NAME} {VERSION}")
        width = min(1280, self.winfo_screenwidth() - 34)
        height = min(832, self.winfo_screenheight() - 85)
        self.geometry(f"{width}x{height}")
        self.minsize(min(width, 940), min(height, 600))
        self.family = ui.configure(self)
        self._player = None
        self.editing = False
        self.fullscreen = False
        self._resume_after = None
        self._play_after_drag = False
        self._load_id = 0
        self._loading = False
        self._frame_tasks = core.LatestTask()
        self._load_tasks = core.LatestTask()
        self.has_dnd = HAS_DND
        self.ffmpeg = core.find_ffmpeg()
        self.info: core.MediaInfo | None = None
        self.segments: list[tuple[float, float]] = []
        self.cur_t = 0.0
        self._frame_gen = 0
        self._preview_error = None
        self._frame_after = None
        self._photo = None
        self._disp = (1.0, 0, 0, 0, 0)  # scale, offset_x, offset_y, img_w, img_h
        self._drag_start = None
        self._q: queue.Queue = queue.Queue()
        self.runner: core.Runner | None = None
        self.last_outputs: list[str] = []
        self._compare_win = None
        self._sequence_win = None

        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._close_main)
        self._bind_keys()
        self._poll_id = self.after(100, self._poll_queue)

        if not self.ffmpeg:
            messagebox.showwarning(
                APP_NAME,
                "ffmpeg が見つかりません。\n\n次のいずれかを行ってください:\n"
                "  1) pip install imageio-ffmpeg\n"
                "  2) ffmpeg.exe をこのアプリの ffmpeg フォルダに置く\n"
                "  3) ffmpeg を PATH に通す")
        if initial_file:
            self.after(200, lambda: self.load_file(initial_file))

    # ================================================================ UI 構築
    def _build_ui(self):
        root = ttk.Frame(self)
        root.pack(fill="both", expand=True)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(1, weight=1)
        self.header = ui.header(root, self)
        self.header.grid(row=0, column=0, columnspan=2, sticky="ew")
        left = self.viewer = ttk.Frame(root, padding=(14, 8, 14, 8))
        left.grid(row=1, column=0, sticky="nsew")
        left.columnconfigure(0, weight=1)
        left.rowconfigure(1, weight=1)
        caption = self.caption = ttk.Frame(left)
        caption.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        caption.columnconfigure(0, weight=1)
        self.var_source = tk.StringVar(value="動画プレーヤー")
        ttk.Label(caption, textvariable=self.var_source, style="Section.TLabel", width=1).grid(row=0, column=0, sticky="ew")
        self.btn_play_source = ttk.Button(caption, text="外部プレーヤーで開く", command=self.play_source, state="disabled")
        self.btn_play_source.grid(row=0, column=1)
        self.btn_expand = ttk.Button(caption, text="全画面  F", command=self.toggle_fullscreen)
        self.btn_expand.grid(row=0, column=2, padx=(5, 0))
        self.canvas = tk.Canvas(left, width=200, height=140, bg=ui.STAGE, highlightthickness=0)
        self.canvas.grid(row=1, column=0, sticky="nsew")
        self.canvas.bind("<Configure>", self._resize_preview)
        self.canvas.bind("<ButtonPress-1>", self._preview_press)
        self.canvas.bind("<Double-Button-1>", self._double_click)
        self.canvas.bind("<B1-Motion>", self._crop_drag)
        self.canvas.bind("<ButtonRelease-1>", self._crop_release)
        self.var_info = tk.StringVar(value="MP4・MOV・GoProのLRVなど")
        times = ttk.Frame(left)
        times.grid(row=2, column=0, sticky="ew", pady=(5, 0))
        ttk.Label(times, textvariable=self.var_info, style="Hint.TLabel", width=1).pack(side="left", fill="x", expand=True)
        self.var_time = tk.StringVar(value="00:00:00.00 / 00:00:00.00")
        ttk.Label(times, textvariable=self.var_time, style="Time.TLabel").pack(side="right")
        self.timeline = tk.Canvas(left, height=28, bg=ui.PAPER, highlightthickness=0, takefocus=True)
        self.timeline.grid(row=4, column=0, sticky="ew")
        self.timeline.bind("<Configure>", lambda _: self._draw_timeline())
        self.timeline.bind("<Button-1>", self._timeline_press)
        self.timeline.bind("<B1-Motion>", self._timeline_seek)
        self.timeline.bind("<ButtonRelease-1>", self._timeline_release)
        nav = ttk.Frame(left)
        nav.grid(row=5, column=0, sticky="ew")
        self.btn_preview = ttk.Button(nav, text="▶ 無音再生", width=9, style="Transport.TButton",
                                      state="disabled", command=self.toggle_play)
        self.btn_preview.pack(side="left", padx=(0, 6))
        for txt, d in (("−1秒", -1), ("−1コマ", "f-"), ("+1コマ", "f+"), ("+1秒", 1)):
            ttk.Button(nav, text=txt, width=6, style="Step.TButton",
                       command=lambda d=d: self.step(d)).pack(side="left", padx=(0, 2))
        ttk.Label(nav, text="再生速度", style="Hint.TLabel").pack(side="left", padx=(8, 4))
        self.play_rate = tk.StringVar(value="1×")
        self.rate_box = ttk.Combobox(nav, textvariable=self.play_rate, values=RATES, state="readonly", width=6)
        self.rate_box.pack(side="left")
        self.rate_box.bind("<<ComboboxSelected>>", self.change_rate)
        self.var_jump = tk.StringVar()
        jump = self.jump = ttk.Frame(nav)
        jump.pack(side="right")
        ttk.Button(jump, text="時刻へ移動", command=self.jump_to).pack(side="right")
        e = ttk.Entry(jump, textvariable=self.var_jump, width=10)
        e.pack(side="right", padx=3)
        e.bind("<Return>", lambda _: self.jump_to())
        self.btn_exit = ttk.Button(nav, text="全画面を終了  Esc", command=self.toggle_fullscreen)
        self.player_actions = ttk.Frame(left)
        self.player_actions.grid(row=6, column=0, sticky="ew", pady=(6, 0))
        self.var_player_hint = tk.StringVar()
        ttk.Label(self.player_actions, textvariable=self.var_player_hint, style="Hint.TLabel",
                  width=1).pack(side="left", expand=True, fill="x")
        ttk.Button(self.player_actions, text="開始をここに  I", command=self.set_in).pack(side="left")
        ttk.Button(self.player_actions, text="終了をここに  O", command=self.set_out).pack(side="left", padx=4)
        ttk.Button(self.player_actions, text="切り出しへ  →", style="Accent.TButton",
                   command=self.show_trim).pack(side="left")

        right = self.settings = ttk.Frame(root, padding=(0, 8, 14, 4))
        right.grid(row=1, column=1, sticky="nsew")
        ttk.Label(right, text="書き出す範囲と形式", style="Section.TLabel").pack(anchor="w", pady=(2, 5))
        tabs = self.tabs = ttk.Notebook(right)
        tabs.pack(fill="both", expand=True)
        trim, quality, picture = (ttk.Frame(tabs, padding=8) for _ in range(3))
        for label, frame in (("切り出し", trim), ("圧縮", quality), ("画面・速度", picture)):
            tabs.add(frame, text=label)
        self.trim_tab, self.picture_tab = trim, picture
        tabs.select(trim)
        seg = ttk.Frame(trim)
        seg.pack(fill="both", expand=True)
        seg.columnconfigure(0, weight=1)
        seg.rowconfigure(3, weight=1)
        self.var_in, self.var_out = tk.StringVar(), tk.StringVar()
        for row, (label, var, action) in enumerate((("開始をここに  (I)", self.var_in, self.set_in),
                                                    ("終了をここに  (O)", self.var_out, self.set_out))):
            line = ttk.Frame(seg)
            line.grid(row=row, column=0, sticky="ew", pady=2)
            ttk.Button(line, text=label, width=17, command=action).pack(side="left")
            ttk.Entry(line, textvariable=var, width=15).pack(side="left", padx=8)
        ttk.Button(seg, text="＋ 区間リストに追加  (A)", command=self.add_segment).grid(row=2, column=0, sticky="ew", pady=5)
        lf = ttk.Frame(seg)
        lf.grid(row=3, column=0, sticky="nsew")
        self.lst = tk.Listbox(lf, height=2, font="TkFixedFont", activestyle="none", relief="flat",
                              selectbackground=ui.TEAL, highlightthickness=1, highlightbackground="#c8d4d2")
        self.lst.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(lf, orient="vertical", command=self.lst.yview)
        sb.pack(side="left", fill="y")
        self.lst.config(yscrollcommand=sb.set)
        self.lst.bind("<Double-Button-1>", lambda _: self._seek_segment())
        bf = ttk.Frame(seg)
        bf.grid(row=4, column=0, sticky="ew", pady=3)
        for txt, cmd in (("↑ 上へ", lambda: self.move_segment(-1)), ("↓ 下へ", lambda: self.move_segment(1)),
                         ("削除", self.del_segment), ("全解除", self.clear_segments)):
            ttk.Button(bf, text=txt, width=6, command=cmd).pack(side="left", padx=(0, 3))
        r2 = ttk.Frame(seg)
        r2.grid(row=5, column=0, sticky="ew")
        self.var_join = tk.BooleanVar(value=True)
        ttk.Radiobutton(r2, text="1本に結合", variable=self.var_join, value=True,
                        command=self.update_estimate).pack(side="left")
        ttk.Radiobutton(r2, text="区間ごとに保存", variable=self.var_join, value=False,
                        command=self.update_estimate).pack(side="left", padx=8)
        ttk.Label(seg, text="開始・終了だけでもその範囲を書き出せます。", style="Hint.TLabel").grid(row=6, column=0, sticky="w")
        pf = ttk.LabelFrame(quality, text="用途から選ぶ", padding=5)
        pf.pack(fill="x")
        for i, (txt, fn) in enumerate((("共有用  ·  最大720p", self.preset_share),
                                       ("添付用  ·  10 MB", self.preset_mail),
                                       ("早送り  ·  8倍速", self.preset_timelapse),
                                       ("設定を戻す", self.preset_reset))):
            ttk.Button(pf, text=txt, command=fn).grid(row=i//2, column=i%2, sticky="ew", padx=2, pady=2)
        pf.columnconfigure((0, 1), weight=1)
        # トリミング
        cf = ttk.LabelFrame(picture, text="画面の切り抜き", padding=6)
        cf.pack(fill="x", pady=(6, 0))
        self.var_crop_on = tk.BooleanVar(value=False)
        ttk.Checkbutton(cf, text="映像をドラッグして切り抜く", variable=self.var_crop_on,
                        command=self._crop_changed).grid(row=0, column=0, columnspan=8, sticky="w")
        self.var_cx, self.var_cy, self.var_cw, self.var_ch = (tk.IntVar(value=0) for _ in range(4))
        for i, (lab, var) in enumerate((("X", self.var_cx), ("Y", self.var_cy), ("幅", self.var_cw),
                                        ("高さ", self.var_ch))):
            ttk.Label(cf, text=lab).grid(row=1, column=i * 2, sticky="e", padx=(4, 1))
            sp = ttk.Spinbox(cf, from_=0, to=10000, increment=2, textvariable=var, width=6,
                             command=self._crop_changed)
            sp.grid(row=1, column=i * 2 + 1, sticky="w")
            sp.bind("<Return>", lambda e: self._crop_changed())
            sp.bind("<FocusOut>", lambda e: self._crop_changed())
        ttk.Label(cf, text="比率固定").grid(row=2, column=0, columnspan=2, sticky="e", pady=(4, 0))
        self.var_aspect = tk.StringVar(value="自由")
        ttk.Combobox(cf, textvariable=self.var_aspect, state="readonly", width=8,
                     values=["自由", "16:9", "9:16", "4:3", "1:1"]).grid(row=2, column=2, columnspan=2,
                                                                         sticky="w", pady=(4, 0))
        ttk.Button(cf, text="切り抜きを解除", command=self.crop_reset).grid(row=2, column=4, columnspan=4,
                                                                    sticky="w", pady=(4, 0))

        # サイズ・FPS・速度
        vf = ttk.LabelFrame(picture, text="書き出す映像の設定", padding=6)
        vf.pack(fill="x", pady=(6, 0))
        ttk.Label(vf, text="解像度（高さ）").grid(row=0, column=0, sticky="w")
        self.var_height = tk.StringVar(value="最大1080p")
        ttk.Combobox(vf, textvariable=self.var_height, width=10,
                     values=["最大1080p", "最大720p", "元のまま", "2160", "1440", "1080", "720", "540", "480", "360"]
                     ).grid(row=0, column=1, sticky="w", padx=4)
        ttk.Label(vf, text="FPS").grid(row=0, column=2, sticky="w", padx=(10, 0))
        self.var_fps = tk.StringVar(value="最大30")
        ttk.Combobox(vf, textvariable=self.var_fps, width=9,
                     values=["最大30", "元のまま", "60", "30", "29.97", "25", "24", "15", "10", "5"]
                     ).grid(row=0, column=3, sticky="w", padx=4)
        ttk.Label(vf, text="出力速度（倍）").grid(row=1, column=0, sticky="w", pady=(6, 0))
        self.var_speed = tk.StringVar(value="1")
        sc = ttk.Combobox(vf, textvariable=self.var_speed, width=10,
                          values=["0.25", "0.5", "0.75", "1", "1.25", "1.5", "2", "4", "8", "16", "32"])
        sc.grid(row=1, column=1, sticky="w", padx=4, pady=(6, 0))
        sc.bind("<<ComboboxSelected>>", lambda e: self.update_estimate())
        sc.bind("<KeyRelease>", lambda e: self.update_estimate())
        self.var_mute = tk.BooleanVar(value=False)
        ttk.Checkbutton(vf, text="音声を消す", variable=self.var_mute).grid(row=1, column=2, columnspan=2,
                                                                         sticky="w", padx=(10, 0),
                                                                         pady=(6, 0))
        ttk.Label(vf, text="2 は2倍速、0.5 はスロー。音程を保って変換します。",
                  style="Hint.TLabel").grid(row=2, column=0, columnspan=4, sticky="w", pady=(2, 0))

        # 圧縮
        qf = ttk.LabelFrame(quality, text="圧縮方法", padding=6)
        qf.pack(fill="x", pady=(6, 0))
        self.var_mode = tk.StringVar(value="crf")
        ttk.Radiobutton(qf, text="画質で指定", variable=self.var_mode, value="crf",
                        command=self._mode_changed).grid(row=0, column=0, sticky="w")
        ttk.Radiobutton(qf, text="目標サイズで指定", variable=self.var_mode, value="size",
                        command=self._mode_changed).grid(row=0, column=1, sticky="w")
        ttk.Radiobutton(qf, text="無劣化カット", variable=self.var_mode, value="copy",
                        command=self._mode_changed).grid(row=0, column=2, sticky="w")

        self.var_crf = tk.IntVar(value=26)
        crf_row = ttk.Frame(qf)
        crf_row.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(6, 0))
        ttk.Label(crf_row, text="高画質").pack(side="left")
        self.crf_scale = ttk.Scale(crf_row, from_=18, to=36, variable=self.var_crf, length=115,
                                   command=lambda v: self._crf_label())
        self.crf_scale.pack(side="left", padx=4)
        ttk.Label(crf_row, text="小容量").pack(side="left")
        self.var_crf_lbl = tk.StringVar()
        ttk.Label(crf_row, textvariable=self.var_crf_lbl, width=17).pack(side="left", padx=3)
        self._crf_label()

        size_row = ttk.Frame(qf)
        size_row.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(6, 0))
        ttk.Label(size_row, text="目標サイズ").pack(side="left")
        self.var_target = tk.StringVar(value="10")
        self.ent_target = ttk.Entry(size_row, textvariable=self.var_target, width=7)
        self.ent_target.pack(side="left", padx=4)
        ttk.Label(size_row, text="MB（映像によって前後します）").pack(side="left")

        enc_row = ttk.Frame(qf)
        enc_row.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(6, 0))
        ttk.Label(enc_row, text="形式").pack(side="left")
        self.var_codec = tk.StringVar(value="H.264（互換性重視）")
        self.cmb_codec = ttk.Combobox(enc_row, textvariable=self.var_codec, state="readonly", width=20,
                                      values=["H.264（互換性重視）", "H.265（さらに小さく）"])
        self.cmb_codec.pack(side="left", padx=4)
        ttk.Label(enc_row, text="処理速度").pack(side="left", padx=(8, 0))
        self.var_preset = tk.StringVar(value="medium")
        self.cmb_preset = ttk.Combobox(enc_row, textvariable=self.var_preset, state="readonly", width=9,
                                       values=["ultrafast", "veryfast", "fast", "medium", "slow"])
        self.cmb_preset.pack(side="left", padx=4)
        self.lbl_mode_hint = ttk.Label(qf, text="", style="Hint.TLabel", wraplength=380, justify="left")
        self.lbl_mode_hint.grid(row=4, column=0, columnspan=3, sticky="w", pady=(4, 0))

        self.gps_map = GPSMap(tabs, self)
        tabs.add(self.gps_map, text="GPS地図")
        tabs.bind("<<NotebookTabChanged>>", self._tab_changed)

        # 出力
        of = self.output = ttk.LabelFrame(root, text="書き出し", padding=(10, 4))
        of.grid(row=2, column=0, columnspan=2, sticky="ew", padx=14, pady=(2, 8))
        of.columnconfigure(1, weight=2)
        of.columnconfigure(3, weight=1)
        self.var_outdir, self.var_outname = tk.StringVar(), tk.StringVar()
        ttk.Button(of, text="保存先…", command=self.ask_outdir).grid(row=0, column=0, sticky="w")
        ttk.Entry(of, textvariable=self.var_outdir, width=10).grid(row=0, column=1, sticky="ew", padx=(4, 10))
        ttk.Label(of, text="ファイル名").grid(row=0, column=2)
        ttk.Entry(of, textvariable=self.var_outname, width=10).grid(row=0, column=3, sticky="ew", padx=4)
        self.btn_export = ttk.Button(of, text="書き出す", style="Big.TButton", command=self.export, state="disabled")
        self.btn_export.grid(row=0, column=4, padx=(6, 2))
        self.btn_cancel = ttk.Button(of, text="中止", command=self.cancel, state="disabled")
        self.btn_cancel.grid(row=0, column=5)
        self.var_est = tk.StringVar()
        ttk.Label(of, textvariable=self.var_est, foreground=ui.TEAL, width=1).grid(
            row=1, column=0, columnspan=4, sticky="ew", pady=2)
        actions = ttk.Frame(of)
        actions.grid(row=1, column=4, columnspan=2, rowspan=2, sticky="e")
        self.btn_result = ttk.Button(actions, text="結果を再生", command=self.play_output, state="disabled")
        self.btn_result.pack(side="left")
        ttk.Button(actions, text="フォルダ", command=self.open_outdir).pack(side="left", padx=(4, 0))
        self.prog = ttk.Progressbar(of, maximum=1000, length=72)
        self.prog.grid(row=2, column=0, sticky="ew")
        self.var_status = tk.StringVar(value="動画を開いてください")
        ttk.Label(of, textvariable=self.var_status, width=1).grid(row=2, column=1, columnspan=3, sticky="ew", padx=6)

        self._mode_changed()
        self.set_editing(False)
        for v in (self.var_height, self.var_fps, self.var_target, self.var_mute, self.var_in, self.var_out):
            v.trace_add("write", lambda *a: self.update_estimate())

        for var in (self.var_in, self.var_out):
            var.trace_add("write", lambda *_: self.gps_map.update_selection())

        if HAS_DND:
            self.drop_target_register(DND_FILES)
            self.dnd_bind("<<Drop>>", self._on_drop)

    def set_editing(self, editing):
        if self.fullscreen:
            self.toggle_fullscreen()
        self.editing = editing
        for i, button in enumerate(self.mode_buttons):
            button.state(["selected" if i == int(editing) else "!selected"])
        if editing:
            self.player_actions.grid_remove()
            self.settings.grid()
            self.output.grid()
            self.jump.pack_forget()
        else:
            self.settings.grid_remove()
            self.output.grid_remove()
            self.player_actions.grid()
            self.jump.pack(side="right")
        self.canvas.focus_set()
        self._update_cursor()
        self._draw_crop()

    def show_trim(self):
        self.tabs.select(self.trim_tab)
        self.set_editing(True)

    def show_gps(self):
        self.tabs.select(self.gps_map)
        self.set_editing(True)
        self.gps_map.activate()

    def toggle_fullscreen(self):
        self.fullscreen = not self.fullscreen
        self.attributes("-fullscreen", self.fullscreen)
        if self.fullscreen:
            for frame in (self.header, self.caption, self.settings, self.output, self.player_actions):
                frame.grid_remove()
            self.viewer.configure(padding=(0, 0, 0, 6))
            self.btn_exit.pack(side="right", padx=6)
        else:
            self.viewer.configure(padding=(14, 8, 14, 8))
            self.btn_exit.pack_forget()
            self.header.grid()
            self.caption.grid()
            self.set_editing(self.editing)
        self._update_cursor()
        self._draw_crop()
        self.canvas.focus_set()

    def cropping(self):
        return self.editing and not self.fullscreen and self.tabs.select() == str(self.picture_tab)

    def _update_cursor(self):
        self.canvas.configure(cursor="crosshair" if self.cropping() else "hand2")

    def _tab_changed(self, _event):
        self._update_cursor()
        if self.tabs.select() == str(self.gps_map):
            if not self.editing:
                self.set_editing(True)
            self.gps_map.activate()

    def _bind_keys(self):
        def guard(fn):
            def h(ev):
                if ev.widget.winfo_toplevel() is not self:  # 比較ウィンドウ等では無効
                    return
                if isinstance(ev.widget, (tk.Entry, ttk.Entry, ttk.Spinbox, ttk.Combobox, ttk.Scale)):
                    return
                fn()
                return "break"
            return h
        self.bind_all("<space>", guard(self.toggle_play))
        self.bind_all("<KeyPress-f>", guard(self.toggle_fullscreen))
        self.bind("<Escape>", lambda _: self.fullscreen and self.toggle_fullscreen())
        self.bind("<Control-o>", lambda _: self.ask_open())
        if sys.platform == "darwin":
            self.bind("<Command-o>", lambda _: self.ask_open())
        self.bind_all("<bracketleft>", guard(lambda: self.adjust_rate(-1)))
        self.bind_all("<bracketright>", guard(lambda: self.adjust_rate(1)))
        self.bind_all("<KeyPress-1>", guard(lambda: self.adjust_rate(0)))
        self.bind_all("<KeyPress-i>", guard(self.set_in))
        self.bind_all("<KeyPress-o>", guard(self.set_out))
        self.bind_all("<KeyPress-a>", guard(self.add_segment))
        self.bind_all("<Left>", guard(lambda: self.step(-1)))
        self.bind_all("<Right>", guard(lambda: self.step(1)))
        self.bind_all("<Shift-Left>", guard(lambda: self.step(-10)))
        self.bind_all("<Shift-Right>", guard(lambda: self.step(10)))
        self.bind_all("<comma>", guard(lambda: self.step("f-")))
        self.bind_all("<period>", guard(lambda: self.step("f+")))

    def _close_main(self):
        for window in (self, self._compare_win, self._sequence_win):
            if window and window.runner:
                window.lift()
                messagebox.showinfo(APP_NAME, "書き出し中です。完了を待つか「中止」を押してから閉じてください。", parent=window)
                return
        self.after_cancel(self._poll_id)
        if self._frame_after is not None:
            self.after_cancel(self._frame_after)
        self._stop_player()
        self.destroy()

    def open_sequence(self):
        if not self.ffmpeg:
            messagebox.showerror(APP_NAME, "ffmpeg が見つかりません。")
            return
        if self._sequence_win and self._sequence_win.winfo_exists():
            self._sequence_win.lift()
            return
        from App.sequence_window import SequenceWindow
        self._sequence_win = SequenceWindow(self)
        if self.info:
            self._sequence_win.add_info(self.info)

    # ================================================================ 2画面比較
    def open_compare(self):
        if not self.ffmpeg:
            messagebox.showerror(APP_NAME, "ffmpeg が見つからないため使えません。")
            return
        if self._compare_win and self._compare_win.winfo_exists():
            self._compare_win.lift()
            return
        from App.compare_window import CompareWindow
        self._compare_win = CompareWindow(self)
        if self.info:  # 今開いている動画を A にセット
            self._compare_win.panels[0].load(self.info.path)

    # ================================================================ ファイル
    def ask_open(self):
        p = filedialog.askopenfilename(title="動画を開く", filetypes=core.VIDEO_TYPES)
        if p:
            self.load_file(p)

    def _on_drop(self, ev):
        files = self.tk.splitlist(ev.data)
        if files:
            self.load_file(files[0])

    def load_file(self, path: str, *, gps_source=None):
        if not self.ffmpeg:
            messagebox.showerror(APP_NAME, "ffmpeg が見つからないため開けません。")
            return
        if self.runner:
            messagebox.showinfo(APP_NAME, "書き出しが完了してから次の動画を開いてください。", parent=self)
            return
        self._stop_player()
        self._load_id += 1
        ticket = self._load_id
        self._loading = True
        self._frame_gen += 1
        self.btn_export.state(["disabled"])
        self.var_status.set(f"映像を読み込み中…  {os.path.basename(path)}")
        self._placeholder("映像を読み込み中…")
        width, height = self._preview_size()

        def work():
            try:
                info, frame = core.open_media(self.ffmpeg, path, width, height)
                self._q.put(("opened", ticket, info, frame, (width, height), gps_source))
            except Exception as exc:
                detail = str(exc)
                repairable = "moov atom not found" in detail.lower() and gopro_recovery.supported(path)
                self._q.put(("open_error", ticket, detail, path if repairable else None))

        self._load_tasks.submit(work)

    def _offer_recovery(self, source):
        if not messagebox.askyesno("動画の復旧", "MP4の管理情報が失われています。記録された映像と音声から、"
                                   "連続して読める範囲を別のMP4に復旧しますか？", parent=self):
            return
        path = filedialog.asksaveasfilename(parent=self, title="復旧コピーの保存先（新しいファイル名）",
                                            initialdir=os.path.dirname(source), defaultextension=".mp4",
                                            initialfile=os.path.splitext(os.path.basename(source))[0] + "_recovered.mp4",
                                            filetypes=[("MP4", "*.mp4")])
        if not path:
            return
        self.set_editing(True)
        runner = self.runner = core.Runner()
        self.btn_export.state(["disabled"])
        self.btn_cancel.state(["!disabled"])
        self.var_status.set("復旧を始めています…")
        self.prog["value"] = 0

        def work():
            try:
                duration = gopro_recovery.recover(self.ffmpeg, source, path, runner,
                    lambda i, n, r, label: self._q.put(("prog", i, n, r, label)))
                self._q.put(("recovered", path, duration, source))
            except Exception as exc:
                self._q.put(("error", str(exc)))

        threading.Thread(target=work, daemon=True).start()

    def _accept_file(self, info, frame):
        self.info = info
        self._preview_error = None
        self.play_rate.set("1×")
        self.var_jump.set("")
        self.segments.clear()
        self._refresh_list()
        self.var_in.set("")
        self.var_out.set("")
        self.var_crop_on.set(False)
        self.crop_reset()
        name = os.path.basename(info.path)
        self.var_source.set(name)
        self.title(f"{APP_NAME} {VERSION}  ·  {name}")
        self.var_info.set(info.summary())
        self.var_outdir.set(os.path.dirname(info.path))
        self.var_outname.set(os.path.splitext(name)[0] + "_edit")
        self.cur_t = 0.0
        self.last_outputs = []
        self.btn_result.state(["disabled"])
        self.btn_play_source.state(["!disabled"])
        self.btn_preview.state(["!disabled"])
        self.btn_export.state(["!disabled"])
        self.prog["value"] = 0
        self.var_status.set("低解像度のLRVを開きました" if name.lower().endswith(".lrv") else "再生・編集できます")
        self._update_time_label()
        self._show_frame(frame)
        self.update_estimate()

    def change_rate(self, _event=None):
        self.canvas.focus_set()
        if self._player:
            self._stop_player()
            self.toggle_play()

    def adjust_rate(self, direction):
        i = RATES.index(self.play_rate.get())
        self.play_rate.set(RATES[max(0, min(len(RATES)-1, i+direction))] if direction else "1×")
        self.change_rate()

    def _stop_player(self):
        if self._resume_after:
            self.after_cancel(self._resume_after)
            self._resume_after = None
        if self._player:
            self._player.stop()
            self._player = None
        self.btn_preview.configure(text="▶ 無音再生")

    def toggle_play(self):
        if not self.info or self._loading:
            return
        self.canvas.focus_set()
        if self._player or self._resume_after:
            self._stop_player()
            self._request_frame()
            return
        if self.cur_t >= self.info.duration - 1 / self.info.fps:
            self.cur_t = 0.0
        self._frame_gen += 1
        if self._frame_after:
            self.after_cancel(self._frame_after)
            self._frame_after = None
        self._player = PreviewPlayer(self.info, self.cur_t, self._preview_size(), self._q.put,
                                     rate=float(self.play_rate.get()[:-1]))
        self.btn_preview.configure(text="一時停止")
        self._player.play()

    def play_source(self):
        if self.info:
            open_with_os(self.info.path)

    def play_output(self):
        if self.last_outputs and os.path.exists(self.last_outputs[0]):
            open_with_os(self.last_outputs[0])
        else:
            messagebox.showinfo(APP_NAME, "まだ書き出したファイルがありません。")

    def ask_outdir(self):
        d = filedialog.askdirectory(initialdir=self.var_outdir.get() or None)
        if d:
            self.var_outdir.set(d)

    def open_outdir(self):
        d = self.var_outdir.get()
        if d and os.path.isdir(d):
            open_with_os(d)

    # ================================================================ シーク・プレビュー
    def _preview_size(self):
        return max(16, self.canvas.winfo_width()), max(16, self.canvas.winfo_height())

    def _placeholder(self, text=None):
        w, h = self._preview_size()
        self.canvas.delete("all")
        self._disp = (1.0, 0, 0, 0, 0)
        cx, cy = w // 2, h // 2
        self.canvas.create_image(cx, cy-36, image=self.icons[1])
        self.canvas.create_text(cx, cy+14, text=text or "クリックして動画を開く", fill="white",
                                font=(self.family, 13, "bold"))
        if text is None and self.has_dnd:
            self.canvas.create_text(cx, cy+44, text="ここにドラッグ＆ドロップもできます", fill="#b2c9c7")

    def _resize_preview(self, _event):
        if self._loading or not self.info:
            self._placeholder("映像を読み込み中…" if self._loading else None)
        elif self._player or self._resume_after:
            self._stop_player()
            self.btn_preview.configure(text="一時停止")
            def resume():
                self._resume_after = None
                self.toggle_play()
            self._resume_after = self.after(140, resume)
        else:
            self._request_frame()

    def _preview_press(self, event):
        if self._loading:
            return
        if not self.info:
            self.ask_open()
        elif self.cropping():
            self._stop_player()
            self._crop_press(event)
        else:
            self.toggle_play()

    def _double_click(self, event):
        if self.info and not self.cropping():
            self.toggle_play()  # Undo the first click's playback toggle.
            self.toggle_fullscreen()

    def _timeline_press(self, event):
        self._play_after_drag = not self.editing and bool(self._player or self._resume_after)
        self._timeline_seek(event)

    def _timeline_release(self, _event):
        if self._play_after_drag and self.info and self.cur_t < self.info.duration - 1/self.info.fps:
            self.toggle_play()
        self._play_after_drag = False

    def _timeline_seek(self, event):
        if self.info and not self._loading:
            self.timeline.focus_set()
            self.seek((event.x - 8) * self.info.duration / max(1, self.timeline.winfo_width() - 16))

    def _draw_timeline(self):
        c = self.timeline
        c.delete("all")
        x0, x1 = 8, max(9, c.winfo_width() - 8)
        c.create_line(x0, 14, x1, 14, fill="#c7d5da", width=7, capstyle="round")
        if not self.info or self.info.duration <= 0:
            return
        def pixel(t):
            return x0 + (x1-x0) * min(1, max(0, t / self.info.duration))
        x = pixel(self.cur_t)
        c.create_line(x0, 14, x, 14, fill=ui.TEAL, width=7, capstyle="round")
        for a, b in self.segments:
            c.create_rectangle(pixel(a), 7, pixel(b), 21, fill="#33ab9a", outline="")
        try:
            draft = self._draft_range()
        except ValueError:
            draft = None
        if draft:
            start, end = map(pixel, draft)
            c.create_rectangle(start, 7, end, 21, fill="#75dfc3", outline="")
            for boundary in (start, end):
                c.create_line(boundary, 4, boundary, 24, fill=ui.TEAL, width=3)
        c.create_oval(x-7, 7, x+7, 21, fill=ui.INK, outline="white", width=2)

    def seek(self, t: float):
        if not self.info or self._loading:
            return
        self._stop_player()
        self.cur_t = max(0.0, min(t, self.info.duration))
        self._update_time_label()
        self._request_frame()

    def step(self, d):
        if not self.info:
            return
        if d == "f-":
            d = -1.0 / self.info.fps
        elif d == "f+":
            d = 1.0 / self.info.fps
        self.seek(self.cur_t + d)

    def jump_to(self):
        try:
            self.seek(core.parse_time(self.var_jump.get()))
        except ValueError:
            messagebox.showwarning(APP_NAME, "時刻は 90 / 1:30 / 00:01:30.5 のように入力してください。")

    def _update_time_label(self):
        if self.gps_map.winfo_ismapped():
            self.gps_map.update_position()
        self._draw_timeline()
        dur = self.info.duration if self.info else 0
        self.var_time.set(f"{core.fmt_time(self.cur_t)} / {core.fmt_time(dur)}")

    def _request_frame(self):
        self._frame_gen += 1
        if self._frame_after:
            self.after_cancel(self._frame_after)
        self._frame_after = self.after(120, self._fetch_frame)

    def _fetch_frame(self):
        self._frame_after = None
        if not self.info or self._loading:
            return
        width, height = self._preview_size()
        gen, t, info = self._frame_gen, self.cur_t, self.info

        def work():
            try:
                data = core.grab_frame_png(info.engine, info.path, t, width, height, info)
                self._q.put(("frame", gen, data))
            except Exception as e:
                self._q.put(("frame_error", gen, str(e)))

        self._frame_tasks.submit(work)

    def _show_frame(self, data: bytes, raw=False):
        if not data or not self.info:
            return
        try:
            img = tk.PhotoImage(data=data, format="PPM") if raw else tk.PhotoImage(data=base64.b64encode(data).decode("ascii"))
        except tk.TclError:
            return
        self._photo = img
        iw, ih = img.width(), img.height()
        w, h = self._preview_size()
        ox, oy = (w - iw) // 2, (h - ih) // 2
        self._disp = (iw / max(self.info.width, 1), ox, oy, iw, ih)
        self.canvas.delete("all")
        self.canvas.create_image(ox, oy, anchor="nw", image=img, tags="img")
        self._draw_crop()
        self.gps_map.draw_inset()

    # ================================================================ トリミング（クロップ）
    def crop_reset(self):
        if self.info:
            self.var_cx.set(0)
            self.var_cy.set(0)
            self.var_cw.set(self.info.width)
            self.var_ch.set(self.info.height)
        self._draw_crop()
        self.update_estimate()

    def _crop_changed(self):
        self._draw_crop()
        self.update_estimate()

    def _get_crop(self):
        if not self.info or not self.var_crop_on.get():
            return None
        try:
            x, y, w, h = (int(v.get()) for v in (self.var_cx, self.var_cy, self.var_cw, self.var_ch))
        except (tk.TclError, ValueError):
            return None
        W, H = self.info.width, self.info.height
        w = max(2, min(w, W))
        h = max(2, min(h, H))
        x = max(0, min(x, W - w))
        y = max(0, min(y, H - h))
        if (x, y, w, h) == (0, 0, W, H):
            return None
        return (x, y, w, h)

    def _draw_crop(self):
        self.canvas.delete("crop")
        if not self.info or not self.var_crop_on.get():
            return
        try:
            x, y, w, h = (int(v.get()) for v in (self.var_cx, self.var_cy, self.var_cw, self.var_ch))
        except (tk.TclError, ValueError):
            return
        s, ox, oy, iw, ih = self._disp
        x1, y1, x2, y2 = ox + x * s, oy + y * s, ox + (x + w) * s, oy + (y + h) * s
        for rect in ((ox, oy, ox + iw, y1), (ox, y2, ox + iw, oy + ih), (ox, y1, x1, y2), (x2, y1, ox + iw, y2)):
            if rect[2] > rect[0] and rect[3] > rect[1]:
                self.canvas.create_rectangle(*rect, fill="black", stipple="gray50", outline="", tags="crop")
        self.canvas.create_rectangle(x1, y1, x2, y2, outline="#ffcc00", width=2, tags="crop")
        self.canvas.create_text(x1 + 4, y1 + 4, anchor="nw", fill="#ffcc00", tags="crop",
                                text=f"{w}x{h}")

    def _canvas_to_src(self, cx, cy):
        s, ox, oy, iw, ih = self._disp
        x = (min(max(cx, ox), ox + iw) - ox) / s
        y = (min(max(cy, oy), oy + ih) - oy) / s
        return x, y

    def _crop_press(self, ev):
        if not self.info:
            return
        self.var_crop_on.set(True)
        self._drag_start = self._canvas_to_src(ev.x, ev.y)

    def _crop_drag(self, ev):
        if not self.info or not self._drag_start:
            return
        x0, y0 = self._drag_start
        x1, y1 = self._canvas_to_src(ev.x, ev.y)
        w, h = abs(x1 - x0), abs(y1 - y0)
        asp = self.var_aspect.get()
        if asp != "自由":
            a, b = (float(v) for v in asp.split(":"))
            ratio = a / b
            if w / max(h, 1e-6) > ratio:
                w = h * ratio
            else:
                h = w / ratio
        x = x0 if x1 >= x0 else x0 - w
        y = y0 if y1 >= y0 else y0 - h
        W, H = self.info.width, self.info.height
        x, y = max(0, x), max(0, y)
        w, h = min(w, W - x), min(h, H - y)
        self.var_cx.set(int(x) // 2 * 2)
        self.var_cy.set(int(y) // 2 * 2)
        self.var_cw.set(max(2, int(w) // 2 * 2))
        self.var_ch.set(max(2, int(h) // 2 * 2))
        self._draw_crop()

    def _crop_release(self, ev):
        if self._drag_start:
            self._drag_start = None
            if self.var_cw.get() < 16 or self.var_ch.get() < 16:  # クリックだけなら全画面に戻す
                self.crop_reset()
            self.update_estimate()

    # ================================================================ 区間
    def set_in(self):
        if self.info:
            self.var_in.set(core.fmt_time(self.cur_t))

    def set_out(self):
        if self.info:
            self.var_out.set(core.fmt_time(self.cur_t))

    def _draft_range(self):
        if not self.info or not (self.var_in.get().strip() or self.var_out.get().strip()):
            return None
        try:
            a = core.parse_time(self.var_in.get() or "0")
            b = core.parse_time(self.var_out.get()) if self.var_out.get().strip() else self.info.duration
        except ValueError as e:
            raise ValueError("時刻は秒数または 分:秒 で入力してください。") from e
        # fmt_time rounds the end marker to hundredths of a second.
        if b > self.info.duration + 0.0051 or a >= min(b, self.info.duration):
            raise ValueError("動画の範囲内で、終了を開始より後にしてください。")
        return a, min(b, self.info.duration)

    def add_segment(self):
        if not self.info:
            return
        try:
            interval = self._draft_range() or (0, self.info.duration)
        except ValueError as exc:
            messagebox.showwarning(APP_NAME, str(exc), parent=self)
            return
        self.segments.append(interval)
        self._refresh_list()
        self.var_in.set("")
        self.var_out.set("")
        self.update_estimate()

    def _refresh_list(self):
        self.lst.delete(0, "end")
        for i, (a, b) in enumerate(self.segments, 1):
            self.lst.insert("end", f"{i:2d}.  {core.fmt_time(a)}  →  {core.fmt_time(b)}   ({b - a:.2f}秒)")

    def _sel(self):
        s = self.lst.curselection()
        return s[0] if s else None

    def _seek_segment(self):
        i = self._sel()
        if i is not None:
            self.seek(self.segments[i][0])

    def move_segment(self, d):
        i = self._sel()
        if i is None or not (0 <= i + d < len(self.segments)):
            return
        self.segments[i], self.segments[i + d] = self.segments[i + d], self.segments[i]
        self._refresh_list()
        self.lst.selection_set(i + d)
        self.update_estimate()

    def del_segment(self):
        i = self._sel()
        if i is not None:
            del self.segments[i]
            self._refresh_list()
            self.update_estimate()

    def clear_segments(self):
        self.var_in.set("")
        self.var_out.set("")
        self.segments.clear()
        self._refresh_list()
        self.update_estimate()

    # ================================================================ 圧縮設定・プリセット
    def _crf_label(self):
        v = int(round(float(self.var_crf.get())))
        self.var_crf.set(v)
        desc = "ほぼ劣化なし" if v <= 20 else "高画質" if v <= 23 else "標準" if v <= 27 else \
            "軽量" if v <= 31 else "かなり軽量（粗い）"
        self.var_crf_lbl.set(f"CRF {v}：{desc}")

    def _mode_changed(self):
        m = self.var_mode.get()
        self.crf_scale.state(["!disabled"] if m == "crf" else ["disabled"])
        self.ent_target.state(["!disabled"] if m == "size" else ["disabled"])
        for w in (self.cmb_codec, self.cmb_preset):
            w.state(["!disabled", "readonly"] if m != "copy" else ["disabled"])
        hint = {
            "crf": "画質を一定に保って圧縮します。数値を大きくするほど小さく・粗くなります（26前後が目安）。",
            "size": "目標容量と出力の長さからビットレートを計算します。",
            "copy": "再エンコードせず区間を切るだけ。一瞬で終わり画質劣化なし。ただし切れ目はキーフレーム単位で"
                    "数秒ずれることがあり、トリミング/解像度/FPS/速度は適用されません。",
        }[m]
        self.lbl_mode_hint.configure(text=hint)
        self.update_estimate()

    def _set_common(self, height="最大1080p", fps="最大30", speed="1", mute=False, mode="crf", crf=26,
                    target="10"):
        self.var_height.set(height)
        self.var_fps.set(fps)
        self.var_speed.set(speed)
        self.var_mute.set(mute)
        self.var_mode.set(mode)
        self.var_crf.set(crf)
        self._crf_label()
        self.var_target.set(target)
        self._mode_changed()

    def preset_share(self):
        self.var_codec.set("H.264（互換性重視）")
        self._set_common(height="最大720p", fps="最大30", crf=27)

    def preset_mail(self):
        self.var_codec.set("H.264（互換性重視）")
        self._set_common(height="最大720p", fps="最大30", mode="size", target="10")

    def preset_timelapse(self):
        self._set_common(speed="8", mute=True, fps="30", crf=26)

    def preset_reset(self):
        self._set_common()
        self.var_codec.set("H.264（互換性重視）")
        self.var_preset.set("medium")
        self.var_crop_on.set(False)
        self.crop_reset()

    # ================================================================ 書き出し
    def _collect(self, include_trim=True) -> core.EditSettings:
        def opt_num(s, cast):
            s = s.strip()
            if s in ("", "元のまま"):
                return None
            v = cast(s)
            if not math.isfinite(v) or v <= 0:
                raise ValueError(s)
            return v

        try:
            fit_height = {"最大1080p": 1080, "最大720p": 720}.get(self.var_height.get())
            height = None if fit_height else opt_num(self.var_height.get(), int)
            fps_limit = 30 if self.var_fps.get() == "最大30" else None
            fps = None if fps_limit else opt_num(self.var_fps.get(), float)
            speed = float(self.var_speed.get().strip() or "1")
            target = float(self.var_target.get().strip() or "0")
        except ValueError:
            raise ValueError("解像度・FPS・速度・目標サイズには正の数値を入力してください。")
        if not (0.05 <= speed <= 100):
            raise ValueError("再生速度は 0.05〜100 倍の範囲で指定してください。")
        if self.var_mode.get() == "size" and not (math.isfinite(target) and target > 0):
            raise ValueError("目標サイズ（MB）を入力してください。")
        if fps is not None and fps > 240:
            raise ValueError("FPS は 240 以下にしてください。")
        ranges = list(self.segments) if include_trim else []
        draft = self._draft_range() if include_trim else None
        if draft:
            ranges.append(draft)
        return core.EditSettings(
            segments=ranges, join=self.var_join.get(), crop=self._get_crop(),
            height=height, fps=fps, fit_height=fit_height, fps_limit=fps_limit, speed=speed, mute=self.var_mute.get(), mode=self.var_mode.get(),
            crf=int(self.var_crf.get()), target_mb=target,
            codec="libx265" if self.var_codec.get().startswith("H.265") else "libx264",
            preset=self.var_preset.get())

    def update_estimate(self):
        self._draw_timeline()
        if self._compare_win and self._compare_win.winfo_exists():
            self._compare_win.update_estimate()
        if not self.info:
            self.var_player_hint.set("動画を開くと、映像をクリックして再生できます。")
            return
        self.var_player_hint.set("Space  再生・一時停止      ,  .  コマ送り      [  ]  速度変更      1  等速")
        if self.var_in.get() or self.var_out.get() or self.segments:
            self.var_player_hint.set(f"開始  {self.var_in.get() or '先頭'}    →    終了  {self.var_out.get() or '末尾'}"
                                     + (f"    登録済み {len(self.segments)} 区間" if self.segments else ""))
        try:
            st = self._collect()
            segs = core.norm_segments(self.info, st)
            d = core.output_duration(self.info, st, segs)
        except ValueError as exc:
            self.gps_map.clear_inset()
            self.var_est.set(str(exc))
            self.var_player_hint.set(str(exc))
            return
        self.gps_map.preview_inset(st, segs)
        n = len(segs)
        files = 1 if (st.join or n == 1) else n
        scope = f"{n}区間" if st.segments else "動画全体"
        txt = f"{scope}  ·  {core.fmt_time(d)}  →  {files}ファイル"
        if st.mode == "size":
            txt += f" / 約 {st.target_mb:g}MB 目標"
        fmt = "元の形式" if st.mode == "copy" else ("H.264" if st.codec == "libx264" else "H.265") + " MP4"
        if self.gps_map.export_options():
            fmt += "（地図付き）" if st.mode != "copy" else "（無劣化カットでは地図を合成できません）"
        self.var_est.set(f"{fmt}  ·  {txt}")

    def export(self):
        if not self.info:
            messagebox.showinfo(APP_NAME, "先に動画を開いてください。")
            return
        if self.runner or self._loading:
            return
        try:
            st = self._collect()
        except (ValueError, OSError) as e:
            messagebox.showwarning(APP_NAME, str(e))
            return
        if st.mode == "copy":
            if self.gps_map.export_options():
                messagebox.showwarning(APP_NAME, "地図を重ねるには「圧縮」で「画質で指定」か「目標サイズで指定」を選んでください。")
                return
            if not messagebox.askyesno(APP_NAME, "無劣化カットでは元の映像形式を保持します。HEVC動画はHEVCのままです。\n"
                                                 "画面の切り抜き・解像度・FPS・速度も元のまま書き出しますか？"):
                return
        outdir = self.var_outdir.get().strip() or os.path.dirname(self.info.path)
        name = self.var_outname.get().strip() or "output"
        for ch in '\\/:*?"<>|':
            name = name.replace(ch, "_")
        base = os.path.join(outdir, name)
        try:
            os.makedirs(outdir, exist_ok=True)
            steps, temps = core.build_steps(self.ffmpeg, self.info, st, base, map_options=self.gps_map.export_options())
        except (ValueError, OSError) as e:
            messagebox.showwarning(APP_NAME, str(e))
            return
        outs = [s.output for s in steps if s.output not in temps]
        if any(is_same_output(o, [self.info.path]) for o in outs):
            core.cleanup(temps)
            messagebox.showerror(APP_NAME, "出力先が元の動画と同じです。ファイル名を変えてください。")
            return
        exist = [o for o in outs if os.path.exists(o)]
        if exist and not messagebox.askyesno(APP_NAME, "次のファイルを上書きします。よろしいですか？\n\n" +
                                             "\n".join(os.path.basename(o) for o in exist)):
            core.cleanup(temps)
            return

        self.runner = core.Runner()
        self.btn_export.state(["disabled"])
        self.btn_cancel.state(["!disabled"])
        self.prog["value"] = 0
        self.var_status.set("書き出し中…")

        def work():
            try:
                self.runner.export_steps(steps, outs, lambda i, n, r, lab: self._q.put(("prog", i, n, r, lab)))
                self._q.put(("done", outs))
            except Exception as e:
                self._q.put(("error", str(e)))
            finally:
                core.cleanup(temps)

        threading.Thread(target=work, daemon=True).start()

    def cancel(self):
        if self.runner:
            self.runner.cancel()
            self.var_status.set("中止しています…")

    def _finish(self):
        self.runner = None
        self.btn_export.state(["!disabled"] if self.info else ["disabled"])
        self.btn_cancel.state(["disabled"])

    # ================================================================ スレッドからの通知
    def _poll_queue(self):
        if self._player:
            frame = self._player.take_frame()
            if frame:
                self.cur_t, pixels = frame
                self._update_time_label()
                self._show_frame(pixels, raw=True)
        try:
            while True:
                msg = self._q.get_nowait()
                kind = msg[0]
                if kind in ("opened", "open_error"):
                    if msg[1] != self._load_id:
                        continue
                    self._loading = False
                    if kind == "opened":
                        self.gps_map.set_video(msg[2], msg[5])
                        self._accept_file(msg[2], msg[3])
                        if msg[4] != self._preview_size():
                            self._request_frame()
                    else:
                        self.var_status.set("読み込みに失敗しました")
                        if self.info:
                            self.btn_export.state(["!disabled"])
                            self._request_frame()
                        else:
                            self._placeholder()
                        if msg[3]:
                            self._offer_recovery(msg[3])
                        else:
                            messagebox.showerror("動画を開けませんでした", msg[2], parent=self)
                elif kind == "recovered":
                    self._finish()
                    self.load_file(msg[1], gps_source=msg[3])
                    messagebox.showinfo("復旧コピーを保存しました",
                                        f"映像と音声を確認した区間は先頭から {core.fmt_time(msg[2])} です。"
                                        "\n復旧コピーを開きます。共有用MP4は通常の「書き出す」で保存できます。",
                                        parent=self)
                elif kind == "play_end":
                    if self._player is msg[1]:
                        self._stop_player()
                        if msg[2]:
                            self.var_status.set(msg[2])
                            self.var_player_hint.set(msg[2])
                        else:
                            self.seek(self.info.duration)
                elif kind == "frame":
                    _, gen, data = msg
                    if gen == self._frame_gen:
                        self._show_frame(data)
                elif kind == "frame_error":
                    _, gen, detail = msg
                    if gen == self._frame_gen:
                        self._placeholder("この位置のフレームを表示できません")
                        self.var_status.set(detail.splitlines()[1] if len(detail.splitlines()) > 1 else detail)
                        if self._preview_error != self.info.path:
                            self._preview_error = self.info.path
                            messagebox.showwarning(APP_NAME, detail, parent=self)
                elif kind == "prog":
                    _, i, n, r, lab = msg
                    self.prog["value"] = int((i + r) / n * 1000)
                    self.var_status.set(f"{lab}… {int(r * 100)}%" + (f"（{i + 1}/{n}）" if n > 1 else ""))
                elif kind == "done":
                    self._finish()
                    outs = [o for o in msg[1] if os.path.exists(o)]
                    self.prog["value"] = 1000
                    if outs:
                        self.last_outputs = outs
                        self.btn_result.state(["!disabled"])
                        lines = [f"{os.path.basename(o)}  ({os.path.getsize(o) / 1024 / 1024:.1f}MB)" for o in outs]
                        src_mb = self.info.size_bytes / 1024 / 1024 if self.info else 0
                        tot = sum(os.path.getsize(o) for o in outs) / 1024 / 1024
                        ratio = f" / 元 {src_mb:.1f}MB → {tot:.1f}MB（{tot / src_mb * 100:.0f}%）" if src_mb else ""
                        self.var_status.set("完了: " + ", ".join(lines) + ratio)
                    else:
                        self.var_status.set("完了")
                elif kind == "error":
                    self._finish()
                    self.prog["value"] = 0
                    if "中止" in msg[1]:
                        self.var_status.set("中止しました")
                    else:
                        self.var_status.set("エラーが発生しました")
                        messagebox.showerror(APP_NAME, msg[1][-3000:])
        except queue.Empty:
            pass
        self._poll_id = self.after(16 if self._player else 70, self._poll_queue)


def main():
    if os.name == "nt":  # 高DPI画面でぼやけないように
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    initial = sys.argv[1] if len(sys.argv) > 1 and os.path.isfile(sys.argv[1]) else None
    App(initial).mainloop()


if __name__ == "__main__":
    main()
