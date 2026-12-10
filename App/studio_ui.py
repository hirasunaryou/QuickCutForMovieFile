"""Shared visual style for the desktop editor."""
import sys
import tkinter as tk
from tkinter import ttk
from tkinter import font as tkfont

from PIL import Image, ImageDraw, ImageTk

from App import APP_NAME

INK = "#122735"
MUTED = "#4d6269"
TEAL = "#08776c"
PAPER = "#f1f5f6"
STAGE = "#0b1722"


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
    style.configure("Bar.TButton", padding=(6, 6), background=INK, foreground="#d3e4ed",
                    bordercolor=INK, darkcolor=INK, lightcolor=INK, font=(family, 10, "bold"))
    style.map("Bar.TButton", background=[("active", "#234253")], foreground=[("active", "white")])
    style.configure("Mode.TButton", padding=(11, 6), background="#233f4f", foreground="#e4eef3",
                    bordercolor="#233f4f", darkcolor="#233f4f", lightcolor="#233f4f", font=(family, 10, "bold"))
    for attr in ("background", "bordercolor", "lightcolor", "darkcolor"):
        style.map("Mode.TButton", **{attr: [("selected", "#75e6c7"), ("active", "#305063")]})
    style.map("Mode.TButton", foreground=[("selected", "#0b3336")])
    style.configure("Step.TButton", padding=(6, 5), background="#ffffff")
    style.configure("Transport.TButton", padding=(10, 6), background=TEAL, foreground="white",
                    bordercolor=TEAL, lightcolor=TEAL, darkcolor=TEAL, font=(family, 10, "bold"))
    style.map("Transport.TButton", background=[("disabled", "#d6e1e2"), ("active", "#05554e")],
              foreground=[("disabled", "#62757c")])
    root.configure(background=PAPER)
    return family


def mark(root, size):
    """Draw the Q, play and trim mark at the display's icon size."""
    logo = Image.new("RGBA", (256, 256))
    pen = ImageDraw.Draw(logo)
    pen.rounded_rectangle((0, 0, 255, 255), radius=60, fill="#173b47")
    pen.ellipse((29, 27, 219, 217), outline="#75e6c7", width=25)
    pen.polygon([(101, 71), (180, 122), (101, 173)], fill="white")
    pen.polygon([(146, 166), (187, 166), (233, 225), (191, 225)], fill="#ffb859")
    return ImageTk.PhotoImage(logo.resize((size, size), Image.Resampling.LANCZOS), master=root)


def header(parent, app):
    bar = tk.Frame(parent, bg=INK, padx=14, pady=8)
    app.icons = [mark(parent, size) for size in (128, 64, 40, 32, 16)]
    app.iconphoto(True, *app.icons)
    tk.Label(bar, image=app.icons[2], bg=INK, bd=0).pack(side="left")
    tk.Label(bar, text=APP_NAME, font=(app.family, 15, "bold"), fg="white", bg=INK).pack(side="left", padx=(7, 14))
    ttk.Button(bar, text="動画を開く…", style="Accent.TButton", command=app.ask_open).pack(side="left", padx=(0, 12))
    app.mode_buttons = []
    for editing, name in ((False, "プレーヤー"), (True, "編集・書き出し")):
        button = ttk.Button(bar, text=name, style="Mode.TButton", command=lambda e=editing: app.set_editing(e))
        button.pack(side="left", padx=(0, 2))
        app.mode_buttons.append(button)
    for label, action in (("連結・キャプション", app.open_sequence), ("2画面比較", app.open_compare), ("GPS地図", app.show_gps)):
        ttk.Button(bar, text=label, width=-1, style="Bar.TButton", command=action).pack(side="right", padx=(3, 0))
    return bar
