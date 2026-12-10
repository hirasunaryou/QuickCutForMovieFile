"""Shared visual style for the desktop editor."""
import sys
import tkinter as tk
from tkinter import ttk
from tkinter import font as tkfont

INK = "#172a31"
MUTED = "#4d6269"
TEAL = "#08776c"
PAPER = "#f5f7f6"
STAGE = "#17292d"


def configure(root):
    style = ttk.Style(root)
    style.theme_use("clam")
    family = {"win32": "Yu Gothic UI", "darwin": "Hiragino Sans"}.get(sys.platform, "Noto Sans CJK JP")
    for named in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
        tkfont.nametofont(named).configure(family=family, size=10)
    style.configure(".", background=PAPER, foreground=INK, font="TkDefaultFont")
    style.configure("TButton", background="#ffffff", bordercolor="#c8d4d2", lightcolor="#ffffff",
                    darkcolor="#ffffff", padding=(8, 4))
    style.map("TButton", background=[("active", "#e0eeeb"), ("pressed", "#c9e6e1")])
    for name in ("Accent.TButton", "Big.TButton"):
        style.configure(name, background=TEAL, foreground="white", bordercolor=TEAL,
                        lightcolor=TEAL, darkcolor=TEAL, padding=(12, 6), font=(family, 10, "bold"))
        style.map(name, background=[("disabled", "#d4e0dd"), ("active", "#095f56")],
                  foreground=[("disabled", "#596b69")])
    style.configure("TNotebook", background=PAPER, borderwidth=0)
    style.configure("TNotebook.Tab", padding=(12, 6))
    style.map("TNotebook.Tab", background=[("selected", "#d5eeea")], foreground=[("selected", "#07584e")])
    style.configure("TLabelframe", bordercolor="#d2dcda")
    style.configure("TLabelframe.Label", foreground=TEAL, font=(family, 10, "bold"))
    style.configure("Section.TLabel", font=(family, 12, "bold"))
    style.configure("Hint.TLabel", foreground=MUTED)
    style.configure("Time.TLabel", font=("TkFixedFont", 11, "bold"), foreground=TEAL)
    style.configure("Horizontal.TProgressbar", background=TEAL, troughcolor="#dee8e5")
    root.configure(background=PAPER)
    return family


def header(parent, family, open_file, compare, sequence):
    bar = tk.Frame(parent, bg=INK, padx=14, pady=8)
    mark = tk.Canvas(bar, width=32, height=32, bg=INK, highlightthickness=0)
    mark.pack(side="left")
    mark.create_rectangle(1, 2, 31, 30, fill="#79dfc7", outline="")
    mark.create_polygon(11, 8, 24, 16, 11, 24, fill=INK)
    tk.Label(bar, text="QuickCut", font=(family, 19, "bold"), fg="white", bg=INK).pack(side="left", padx=(8, 24))
    ttk.Button(bar, text="動画を開く…", style="Accent.TButton", command=open_file).pack(side="left")
    for label, action in (("連結・キャプション", sequence), ("2画面比較", compare)):
        ttk.Button(bar, text=label, command=action).pack(side="right", padx=(8, 0))
    return bar
