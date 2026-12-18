"""
Video Downloader - modern window (CustomTkinter).

Features: link preview (thumbnail + title), download queue with a progress bar
per video, download history, and a light / dark / system theme.
All the real work is done by core.py (which runs yt-dlp).
"""

import io
import os
import queue
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageFile, ImageOps

ImageFile.LOAD_TRUNCATED_IMAGES = True      # a GIF preview only needs its first frame

import core

# ---------------------------------------------------------------------------------------------
# Smooth theme switching.
# CustomTkinter makes every widget repaint the screen right after it recolours itself, so on a theme
# change the colours ripple through the window one widget after another. We let all widgets recolour
# first (screen repainting paused) and the screen is then repainted once, all at the same moment.
# ---------------------------------------------------------------------------------------------
try:
    from customtkinter.windows.widgets.appearance_mode.appearance_mode_tracker import AppearanceModeTracker as _Tracker

    _original_update_callbacks = _Tracker.update_callbacks.__func__

    def _atomic_update_callbacks(cls):
        real_update_idletasks = tk.Misc.update_idletasks
        tk.Misc.update_idletasks = lambda self: None
        try:
            _original_update_callbacks(cls)
        finally:
            tk.Misc.update_idletasks = real_update_idletasks

    _Tracker.update_callbacks = classmethod(_atomic_update_callbacks)
except Exception:          # a different CustomTkinter layout: fall back to the normal behaviour
    pass

NOTICE_TEXT = (
    "This app saves videos from sites like YouTube and X.\n\n"
    "Only download videos that you own, that are free to use, or that you have "
    "permission to save. Websites have their own rules and copyright law applies. "
    "You are responsible for how you use this app."
)

PREVIEW_W = 360               # starting width of the preview; it grows to fill the form (see _on_preview_width)
PREVIEW_MAX_H = 300           # tall (portrait) videos stop growing here and are centred instead
THUMB_SIZE = (128, 72)
M = 16                      # outer margin. The whole layout sits on an 8 px grid.

# ----------------------------------------------------------------------------------------------
# DESIGN SYSTEM  "neo-brutalism"
#   LOOK    thick 3 px ink outlines, no shadows, square corners, flat saturated colour.
#           One cream "paper", one ink. Colour is used as meaning AND as personality:
#             yellow = selected / highlight     orange = the main action      blue  = working / progress
#             mint   = success / ready          coral = failed / stop        lilac = waiting
#   TYPE    display = titles   mono = labels, data, status   body = sentences
#   MOTION  short (<= 200 ms), ease-out, always meaningful: buttons change colour on hover,
#           new cards slide in, progress eases and its stripes move while work is happening, the active status
#           pulses, the queue tab flashes when something is added. Nothing loops without a reason.
# Every colour is a (light, dark) pair, so light / dark / system themes need no extra code.
# ----------------------------------------------------------------------------------------------
PAPER = ("#FFF6E0", "#16131F")           # window
SURFACE = ("#FFFFFF", "#211D2E")         # panels
CARD = ("#FFFBF0", "#2B2640")            # cards on a panel
FIELD = ("#FFFFFF", "#16131F")           # text fields
INK = ("#111111", "#FFF6E0")             # text, outlines, shadows
MUTED = ("#6B6657", "#B2ABC4")           # secondary text
YELLOW = ("#FFD93D", "#FFD93D")
YELLOW_HOVER = ("#FFC800", "#FFE57A")
ACCENT = ("#FF9F1C", "#FF9F1C")                # the main-action colour (was pink)
ACCENT_HOVER = ("#F28A00", "#FFB84D")
BLUE = ("#6CB4FF", "#6CB4FF")
BLUE_DARK = ("#3F8EE6", "#3F8EE6")
MINT = ("#4DE3A0", "#4DE3A0")
CORAL = ("#FF6B5E", "#FF6B5E")
LILAC = ("#C8B6FF", "#C8B6FF")
BLACK = ("#111111", "#111111")           # text that sits on a colour block, in both themes
WHITE = ("#FFFFFF", "#FFFFFF")
TAPE = ("#FFFFFF", "#F4EEDD")            # unselected segment (readable with black text in both themes)
TAPE_HOVER = ("#FFF1B8", "#FFE9A0")
THUMB = ("#D9D0B8", "#4A4560")           # scrollbar thumb
MENU_HOVER = ("#FFD93D", "#3A3550")
RED, GREEN = CORAL, MINT

CHIP = {                                  # status -> (fill, text colour, bar fill, bar stripes)
    "Queued": (LILAC, BLACK, LILAC, LILAC),
    "Downloading": (BLUE, BLACK, BLUE, BLUE_DARK),
    "Done": (MINT, BLACK, MINT, MINT),
    "Failed": (CORAL, BLACK, CORAL, CORAL),
    "Cancelled": (TAPE, BLACK, TAPE, TAPE),
}
FINISHED = ("Done", "Failed", "Cancelled")

IS_WIN = sys.platform.startswith("win")
FONT_DISPLAY = "Segoe UI Black" if IS_WIN else "DejaVu Sans"
FONT_MONO = "Consolas" if IS_WIN else "DejaVu Sans Mono"
FONT_BODY = "Segoe UI" if IS_WIN else "DejaVu Sans"


def font(size=12, weight="normal", kind="body"):
    family = {"display": FONT_DISPLAY, "mono": FONT_MONO, "body": FONT_BODY}[kind]
    if kind == "display":
        weight = "normal" if IS_WIN else "bold"       # "Segoe UI Black" is already black
    return ctk.CTkFont(family=family, size=size, weight=weight)


def concrete(colour):
    """A (light, dark) pair -> the hex colour for the theme that is active right now (for plain tk widgets)."""
    return colour[1] if ctk.get_appearance_mode() == "Dark" else colour[0]


# ---- motion ---------------------------------------------------------------------------------------
def ease_out(t):
    return 1 - (1 - t) ** 3


def tween(widget, ms, step, done=None):
    """Call step(progress) from 0 to 1 over `ms` milliseconds (about 60 fps, ease-out). Safe if the widget dies."""
    t0 = time.time()

    def frame():
        try:
            if not widget.winfo_exists():
                return
            t = min(1.0, (time.time() - t0) * 1000.0 / max(ms, 1))
            step(ease_out(t))
            if t < 1.0:
                widget.after(16, frame)
            elif done:
                done()
        except tk.TclError:
            pass

    frame()


def slide_in(widget, start=40, ms=170, end_pad=0, pad_right=0):
    """Slide a gridded widget in from the left by animating its left padding."""
    try:
        tween(widget, ms, lambda e: widget.grid_configure(padx=(int(end_pad + start * (1 - e)), pad_right)))
    except tk.TclError:
        pass


def stripes(size, a, b, step=10):
    img = Image.new("RGB", size, a)
    px = img.load()
    for y in range(size[1]):
        for x in range(size[0]):
            if ((x + y) // step) % 2:
                px[x, y] = b
    return img


def fit_thumb(pil, size=THUMB_SIZE):
    """Centre-crop a picture to the small card thumbnail shape (2x for sharpness)."""
    return ImageOps.fit(pil.convert("RGB"), (size[0] * 2, size[1] * 2))


def autowrap(card, labels):
    """Wrap each label's text to the card's width minus the room its neighbours need: `labels` is a list of
    (label, room_taken). It listens to the CARD's width (which never depends on the text), so it cannot loop."""
    def on_size(e):
        try:
            scale = card._get_widget_scaling()
        except Exception:
            scale = 1.0
        full = int(e.width / scale)
        for lab, taken in labels:
            w = max(full - taken, 120)
            if abs(w - getattr(lab, "_wrap_now", 0)) >= 8:
                lab._wrap_now = w
                lab.configure(wraplength=w)
    card.bind("<Configure>", on_size, add="+")


def placeholder_ctk(size):
    """Hatched placeholder instead of a grey box (a different tone for light and dark)."""
    return ctk.CTkImage(light_image=stripes(size, (255, 236, 179), (255, 226, 140)),
                        dark_image=stripes(size, (43, 38, 64), (36, 32, 54)), size=size)


# ---- building blocks --------------------------------------------------------------------------------
def hard_box(parent, bg=PAPER, fg=SURFACE, shadow=6, border=3, **kw):
    """A panel with a 3 px ink outline and a hard (un-blurred) offset shadow. Returns (outer, panel)."""
    outer = ctk.CTkFrame(parent, fg_color=bg, corner_radius=0, border_width=0)
    outer.grid_columnconfigure(0, weight=1)
    outer.grid_rowconfigure(0, weight=1)
    panel = ctk.CTkFrame(outer, fg_color=fg, corner_radius=0, border_width=border, border_color=INK, **kw)
    panel.grid(row=0, column=0, sticky="nsew")             # flat: the old offset shadow is gone (`shadow` is ignored)
    return outer, panel


_BUTTON_LOOKS = {                         # kind -> (fill, hover, text)
    "ghost": (SURFACE, MENU_HOVER, INK),
    "primary": (ACCENT, ACCENT_HOVER, BLACK),
    "yellow": (YELLOW, YELLOW_HOVER, BLACK),
    "mint": (MINT, ("#37D08C", "#7CF0BE"), BLACK),
    "ink": (INK, MUTED, PAPER),
    "danger": (CORAL, ("#F2503F", "#FF9086"), BLACK),
}


def style_button(btn, kind):
    fill, hover, text = _BUTTON_LOOKS[kind]
    btn.configure(fg_color=fill, hover_color=hover, text_color=text)


def button(parent, text, command=None, kind="ghost", **kw):
    fill, hover, txt = _BUTTON_LOOKS[kind]
    opts = dict(text=text, command=command, fg_color=fill, hover_color=hover, text_color=txt,
                text_color_disabled=MUTED, corner_radius=0, border_width=3, border_color=INK,
                font=font(12, "bold", "mono"), height=36)
    opts.update(kw)
    return ctk.CTkButton(parent, **opts)


def hard_button(parent, text, command, bg=SURFACE, kind="primary", shadow=6, **kw):
    """
    A flat button (the name is kept from the shadow days). Returns (outer, button).
    Returns (outer, button).
    """
    outer = ctk.CTkFrame(parent, fg_color=bg, corner_radius=0, border_width=0)
    outer.grid_columnconfigure(0, weight=1)
    outer.grid_rowconfigure(0, weight=1)
    btn = button(parent=outer, text=text, command=command, kind=kind, **kw)
    btn.grid(row=0, column=0, sticky="nsew")
    return outer, btn                                       # flat button: colour change on hover, no shadow


def entry(parent, **kw):
    opts = dict(corner_radius=0, border_width=3, border_color=INK, fg_color=FIELD, text_color=INK, height=36,
                font=font(12, "normal", "mono"), placeholder_text_color=MUTED)
    opts.update(kw)
    return ctk.CTkEntry(parent, **opts)


def option_menu(parent, variable, values, command=None):
    """A drop-down with a square ink frame and a yellow arrow block. Returns (frame, menu)."""
    wrap = ctk.CTkFrame(parent, fg_color=INK, corner_radius=0, border_width=0)
    wrap.grid_columnconfigure(0, weight=1)
    menu = ctk.CTkOptionMenu(wrap, variable=variable, values=values, command=command, corner_radius=0, height=36,
                             fg_color=FIELD, button_color=YELLOW, button_hover_color=YELLOW_HOVER, text_color=INK,
                             dropdown_fg_color=SURFACE, dropdown_hover_color=MENU_HOVER, dropdown_text_color=INK,
                             font=font(12, "normal", "mono"), dropdown_font=font(12, "normal", "mono"),
                             dynamic_resizing=False, anchor="w")
    menu.grid(row=0, column=0, sticky="ew", padx=3, pady=3)
    return wrap, menu


def square_scrollbar(frame, width=7):
    """CustomTkinter draws a 16 px pill-shaped scrollbar and ignores later width changes on some versions.
    So swap it for a thin, square one made at the right size and wire it up to the same scrolling area."""
    try:
        old = frame._scrollbar
        cell = old.grid_info()
        new = ctk.CTkScrollbar(frame._parent_frame, orientation="vertical", width=width, corner_radius=0,
                               border_spacing=2, fg_color="transparent", button_color=THUMB,
                               button_hover_color=INK, command=frame._parent_canvas.yview)
        old.destroy()
        new.grid(row=cell["row"], column=cell["column"], sticky="nsew")
        frame._parent_canvas.configure(yscrollcommand=new.set)
        frame._scrollbar = new
    except Exception:
        try:
            frame._scrollbar.configure(corner_radius=0, width=width, border_spacing=2, button_color=THUMB,
                                       button_hover_color=INK)
        except Exception:
            pass
    return frame


def caption(parent, text, bg=SURFACE, **kw):
    opts = dict(text=text, anchor="w", font=font(11, "normal", "mono"), text_color=MUTED, fg_color=bg)
    opts.update(kw)
    return ctk.CTkLabel(parent, **opts)


class StripedBar(tk.Canvas):
    """
    Progress bar: ink outline, flat colour fill, and moving stripes while it is working.
    The fill eases toward its target instead of jumping. App._tick() animates it.
    """

    def __init__(self, parent, height=20, track=SURFACE):
        super().__init__(parent, width=10, height=height, highlightthickness=0, bd=0, bg=concrete(track))
        self.track, self.fill, self.stripe = track, BLUE, BLUE_DARK
        self.target = self.shown = 0.0
        self.active = False
        self.phase = 0
        self.bind("<Configure>", lambda e: self.redraw())

    def set(self, value):
        self.target = max(0.0, min(1.0, float(value)))

    def set_look(self, fill, stripe, active):
        self.fill, self.stripe, self.active = fill, stripe, active
        self.redraw()

    def tick(self):
        changed = False
        if abs(self.target - self.shown) > 0.002:
            self.shown += (self.target - self.shown) * 0.3
            changed = True
        elif self.shown != self.target:
            self.shown, changed = self.target, True
        if self.active:
            self.phase = (self.phase + 2) % 24
            changed = True
        if changed:
            self.redraw()

    def redraw(self):
        try:
            w, h = self.winfo_width(), self.winfo_height()
            if w < 8 or h < 8:
                return
            b = 3
            self.delete("all")
            self.configure(bg=concrete(self.track))
            fw = int((w - 2 * b) * self.shown)
            if fw > 0:
                self.create_rectangle(b, b, b + fw, h - b, fill=concrete(self.fill), width=0)
                if self.active:
                    self.create_line(b, h / 2, b + fw, h / 2, width=h - 2 * b, fill=concrete(self.stripe),
                                     dash=(10, 14), dashoffset=-self.phase)
            self.create_rectangle(b / 2, b / 2, w - b / 2 - 1, h - b / 2 - 1, outline=concrete(INK), width=b)
        except tk.TclError:
            pass


class BrutalTabs:
    """Blocky tabs: the active one is yellow. Switching slides the new view in; flash() draws the eye to a tab."""

    def __init__(self, parent, names, bg=SURFACE, command=None):
        self.command, self.views, self.buttons, self.current = command, {}, {}, names[0]
        self.bar = ctk.CTkFrame(parent, fg_color=bg, corner_radius=0, border_width=0)
        for i, name in enumerate(names):
            b = button(self.bar, name.upper(), lambda n=name: self._click(n), "ghost", width=150, height=40)
            b.grid(row=0, column=i)
            self.buttons[name] = b

    def add_view(self, name, view):
        self.views[name] = view

    def _style(self):
        for name, b in self.buttons.items():
            on = name == self.current
            b.configure(fg_color=YELLOW if on else SURFACE, hover_color=YELLOW_HOVER if on else MENU_HOVER,
                        text_color=BLACK if on else INK)

    def _click(self, name):
        changed = name != self.current
        self.set(name)
        if changed:
            slide_in(self.views[name], start=36, ms=170, end_pad=0)
        if self.command:
            self.command()

    def set(self, name):
        self.current = name
        for n, view in self.views.items():
            view.grid() if n == name else view.grid_remove()
        self._style()

    def get(self):
        return self.current

    def label(self, name, text):
        self.buttons[name].configure(text=text.upper())

    def flash(self, name, colour=ACCENT):
        b = self.buttons[name]
        b.configure(fg_color=colour)
        b.after(260, self._style)


def shorten(text, limit):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def reveal_file(path):
    """Show a file in Explorer / Finder (falls back to opening its folder)."""
    p = Path(path)
    try:
        if sys.platform.startswith("win"):
            if p.exists():
                subprocess.Popen(f'explorer /select,"{p}"')
            else:
                os.startfile(str(p.parent))
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(p)] if p.exists() else ["open", str(p.parent)])
        else:
            subprocess.Popen(["xdg-open", str(p.parent)])
    except OSError:
        pass


class Item:
    """One video in the queue."""
    _next_id = 1

    def __init__(self, url, title, meta, thumb, opts, platform):
        self.id = Item._next_id
        Item._next_id += 1
        self.url = url
        self.title = title
        self.meta = meta
        self.thumb = thumb            # PIL image or None
        self.opts = opts
        self.platform = platform
        self.status = "Queued"
        self.pct = 0.0
        self.wait_text = "Waiting in queue"
        self.text = self.wait_text
        self.job = None
        self.files = []
        self.history_label = ""       # what the History tab shows instead of the quality (used for GIFs)
        self.raw = ""                 # yt-dlp's own error text
        self.kind = ""
        self.log = []                 # last lines of yt-dlp output
        self.attempts = 0
        self.w = None                 # widgets, filled in when the card is built


class App(ctk.CTk):
    def __init__(self):
        settings = core.load_settings()
        theme = settings.get("theme", "System")
        if theme not in ("System", "Light", "Dark"):
            theme = "System"
        ctk.set_appearance_mode(theme)
        ctk.set_default_color_theme("blue")
        super().__init__()
        # CustomTkinter hides the whole window for a moment on every theme change (to repaint the title bar),
        # which shows whatever is behind the app. Switch that off and recolour the title bar ourselves.
        self._deactivate_windows_window_header_manipulation = True
        self._titlebar_ready = True

        self.title("Video Downloader")
        try:
            scale = float(self._get_window_scaling()) or 1.0
        except Exception:
            scale = 1.0
        avail = int(self.winfo_screenheight() / scale) - 110          # taskbar + title bar
        self.geometry(f"1260x{min(880, max(avail, 600))}")
        self.minsize(1120, 580)
        self.after(250, self._set_icon)

        self.msgs = queue.Queue()
        self.lock = threading.Lock()
        self.items = []
        self._card_row = 0                 # rows are never reused, so a new card can never hide behind an old one
        self.runner_active = False
        self.engine_ready = threading.Event()
        self.closing = False

        self.preview_url = ""
        self.preview_token = 0
        self.preview_info = None
        self.preview_thumb = None
        self._preview_ctk = None
        self._debounce = None

        self.quality_options = {}        # dropdown text -> {key, label, fmt, size}
        self.quality_menu = None
        self.plan_url = ""               # the link the size list was made for
        self.update_info = None
        self.update_busy = False

        self.url_var = ctk.StringVar()
        self.quality_var = ctk.StringVar()
        saved_quality = settings.get("quality") if settings.get("quality") in core.QUALITIES else core.QUALITIES[0]
        self._default_quality_options(saved_quality)
        self.platform_var = ctk.StringVar(value=core.PLATFORMS[0])
        self.folder_var = ctk.StringVar(value=settings.get("folder", str(Path.home() / "Downloads")))
        self.cookies_path = settings.get("cookies_path", "")
        self.engine_version = ""
        saved_browser = settings.get("browser") if settings.get("browser") in core.BROWSERS else core.BROWSERS[0]
        if saved_browser == core.COOKIES_FILE_LABEL and not (self.cookies_path and Path(self.cookies_path).exists()):
            saved_browser = core.BROWSERS[0]
        self.browser_var = ctk.StringVar(value=saved_browser)
        self.playlist_var = ctk.BooleanVar(value=False)

        # ---- GIF options
        ft = settings.get("file_type", "AUTO")
        self.filetype_var = ctk.StringVar(value=ft if ft in ("AUTO", "MP4", "MKV") else "AUTO")   # file type for videos
        self.mode_var = ctk.StringVar(value="VIDEO")          # "Video" or "GIF"
        self.gif_preset_var = ctk.StringVar()
        self.gif_from_var = ctk.StringVar()
        self.gif_to_var = ctk.StringVar()
        self.gif_menu = None
        self.gif_preset_options = {}                          # dropdown text -> "original" / "Small" / "Medium" / "Large"
        self.preview_seconds = None                           # length of the previewed video, if known
        self.preview_dims = (None, None)
        self.preview_gif_original = False                     # the site has a real .gif for this link
        self.preview_gif_bytes = None
        self._refresh_gif_presets(settings.get("gif_preset", "Medium"))
        self.theme_var = ctk.StringVar(value=theme.upper())
        self.status_var = ctk.StringVar(value="CHECKING FOR UPDATES...")
        self._tick_n = 0
        self._loading_preview = False
        self.engine_var = ctk.StringVar(value=f"App {core.APP_VERSION}")

        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self.on_close)

        if not self._first_run_notice():
            self.after(0, self.destroy)
            return

        if core.ytdlp_command() is None:
            messagebox.showerror(
                "Component missing",
                "The downloader engine (yt-dlp) was not found.\nPlease reinstall the app.")

        self.url_var.trace_add("write", self._on_url_change)
        threading.Thread(target=self._startup_update, daemon=True).start()
        threading.Thread(target=self._check_app_update, daemon=True).start()
        self._sync_empty()
        self.refresh_history()
        self._poll()
        self._tick()

    # ================================================================ UI building

    def _set_icon(self):
        try:
            icon = core.resource_path("icon.ico")
            if icon.exists() and sys.platform.startswith("win"):
                self.iconbitmap(str(icon))
        except Exception:
            pass

    def _build_ui(self):
        self.configure(fg_color=PAPER)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(2, weight=1)

        # ---- header: one slim row - logo, title, tagline, theme switch
        head = ctk.CTkFrame(self, fg_color=PAPER, corner_radius=0)
        head.grid(row=0, column=0, columnspan=2, sticky="ew", padx=M, pady=(10, 0))
        head.grid_columnconfigure(2, weight=1)
        logo_outer, logo = hard_box(head, bg=PAPER, fg=YELLOW)
        logo_outer.grid(row=0, column=0, padx=(0, 12))
        ctk.CTkLabel(logo, text="↓", width=34, height=34, fg_color=YELLOW, text_color=BLACK,
                     font=font(20, "bold", "display")).grid(padx=3, pady=2)
        ctk.CTkLabel(head, text="VIDEO DOWNLOADER", anchor="w", font=font(22, "bold", "display"),
                     text_color=INK, fg_color=PAPER).grid(row=0, column=1, sticky="w")
        ctk.CTkLabel(head, text="VIDEOS + GIFS FROM YOUTUBE, X AND MORE", anchor="w",
                     font=font(11, "normal", "mono"), text_color=MUTED, fg_color=PAPER).grid(
            row=0, column=2, sticky="w", padx=(16, 0), pady=(6, 0))
        ctk.CTkSegmentedButton(
            head, values=["SYSTEM", "LIGHT", "DARK"], variable=self.theme_var,
            command=lambda v: self.change_theme(v.title()), width=230, height=32, corner_radius=0, border_width=3,
            fg_color=INK, selected_color=YELLOW, selected_hover_color=YELLOW_HOVER, unselected_color=TAPE,
            unselected_hover_color=TAPE_HOVER, text_color=BLACK, font=font(11, "bold", "mono"),
        ).grid(row=0, column=3, sticky="e")

        # ---- update banner (hidden until a newer version is found): a mint slab
        self.banner, bcard = hard_box(self, bg=PAPER, fg=MINT)
        self.banner.grid(row=1, column=0, columnspan=2, sticky="ew", padx=M, pady=(10, 0))
        bcard.grid_columnconfigure(0, weight=1)
        self.banner_label = ctk.CTkLabel(bcard, text="", anchor="w", font=font(13, "bold", "mono"),
                                         text_color=BLACK, fg_color=MINT)
        self.banner_label.grid(row=0, column=0, sticky="w", padx=16, pady=(12, 0))
        self.banner_sub = ctk.CTkLabel(bcard, text="", anchor="w", font=font(12), text_color=BLACK, fg_color=MINT)
        self.banner_sub.grid(row=1, column=0, sticky="w", padx=16, pady=(0, 12))
        self.banner_bar = StripedBar(bcard, height=20)
        self.banner_bar.set_look(ACCENT, ("#D98200", "#D98200"), True)
        bb = ctk.CTkFrame(bcard, fg_color=MINT, corner_radius=0)
        bb.grid(row=0, column=1, rowspan=2, padx=14)
        self.banner_now = button(bb, "UPDATE NOW", self.start_update, "ink", width=130)
        self.banner_now.grid(row=0, column=0, padx=4)
        self.banner_notes = button(bb, "WHAT'S NEW", self.open_release_page, "ghost", width=120)
        self.banner_notes.grid(row=0, column=1, padx=4)
        self.banner_later = button(bb, "LATER", self.hide_banner, "ghost", width=90)
        self.banner_later.grid(row=0, column=2, padx=4)
        self.banner.grid_remove()

        # ---- left: the form. It scrolls if the window is short; ADD TO QUEUE stays pinned at the bottom.
        left_outer, left_card = hard_box(self, bg=PAPER, fg=SURFACE)
        left_outer.configure(width=468)
        left_outer.grid_propagate(False)
        left_outer.grid(row=2, column=0, sticky="ns", padx=(M, 10), pady=(10, 8))
        left_card.grid_columnconfigure(0, weight=1)
        left_card.grid_rowconfigure(0, weight=1)
        form = ctk.CTkScrollableFrame(left_card, fg_color=SURFACE, corner_radius=0,
                                      scrollbar_button_color=THUMB, scrollbar_button_hover_color=INK)
        square_scrollbar(form).grid(row=0, column=0, sticky="nsew", padx=2, pady=(2, 0))
        form.grid_columnconfigure(0, weight=1)
        rows = iter(range(1, 100))

        def section(num, title, colour, first=False):
            f = ctk.CTkFrame(form, fg_color=SURFACE, corner_radius=0)
            f.grid(row=next(rows), column=0, sticky="ew", padx=12, pady=(2 if first else 10, 6))
            f.grid_columnconfigure(2, weight=1)
            ctk.CTkLabel(f, text=num, width=34, height=22, corner_radius=0, fg_color=colour, text_color=BLACK,
                         font=font(11, "bold", "mono")).grid(row=0, column=0)
            ctk.CTkLabel(f, text=title, fg_color=SURFACE, text_color=INK, font=font(12, "bold", "mono")).grid(
                row=0, column=1, padx=(10, 0))
            ctk.CTkFrame(f, width=1, height=3, fg_color=INK, corner_radius=0).grid(
                row=0, column=2, sticky="ew", padx=(12, 0))

        # 01 SOURCE
        section("01", "SOURCE", YELLOW, first=True)
        ur = ctk.CTkFrame(form, fg_color=SURFACE, corner_radius=0)
        ur.grid(row=next(rows), column=0, sticky="ew", padx=12)
        ur.grid_columnconfigure(0, weight=1)
        self.url_entry = entry(ur, textvariable=self.url_var, height=38)
        self.url_entry.grid(row=0, column=0, sticky="ew")
        self.url_entry.bind("<Return>", lambda e: self.add_to_queue())
        button(ur, "PASTE", self.paste, "yellow", width=88, height=38).grid(row=0, column=1, padx=(8, 0))

        pf = ctk.CTkFrame(form, fg_color=INK, corner_radius=0)
        pf.grid(row=next(rows), column=0, padx=12, pady=(8, 4), sticky="ew")
        pf.grid_columnconfigure(0, weight=1)
        self.preview_w = PREVIEW_W
        self._preview_pil, self._preview_text = None, "PREVIEW"
        _ph = (PREVIEW_W, 84)
        self.preview_label = ctk.CTkLabel(pf, text="PREVIEW", compound="center", width=_ph[0],
                                          height=_ph[1], corner_radius=0, text_color=INK,
                                          font=font(12, "bold", "mono"), image=placeholder_ctk(_ph))
        self.preview_label.grid(padx=3, pady=3)
        pf.bind("<Configure>", self._on_preview_width)
        self.preview_title = ctk.CTkLabel(form, text="", wraplength=390, justify="left", anchor="w",
                                          font=font(14, "bold"), text_color=INK, fg_color=SURFACE, height=36)
        self.preview_title.grid(row=next(rows), column=0, sticky="ew", padx=12)
        self.preview_meta = ctk.CTkLabel(form, text="", anchor="w", font=font(11, "normal", "mono"),
                                         text_color=MUTED, fg_color=SURFACE)
        self.preview_meta.grid(row=next(rows), column=0, sticky="ew", padx=12)
        self.preview_title.grid_remove()
        self.preview_meta.grid_remove()

        # 02 FORMAT
        section("02", "FORMAT", ACCENT)
        mode_row = ctk.CTkFrame(form, fg_color=SURFACE, corner_radius=0)
        mode_row.grid(row=next(rows), column=0, sticky="ew", padx=12)
        mode_row.grid_columnconfigure(0, weight=1)
        caption(mode_row, "SAVE AS").grid(row=0, column=0, sticky="w")
        ctk.CTkSegmentedButton(
            mode_row, values=["VIDEO", "GIF"], variable=self.mode_var, width=190, height=38, corner_radius=0,
            border_width=3, fg_color=INK, selected_color=YELLOW, selected_hover_color=YELLOW_HOVER,
            unselected_color=TAPE, unselected_hover_color=TAPE_HOVER, text_color=BLACK,
            font=font(11, "bold", "mono"), command=self._on_mode_change).grid(row=0, column=1, sticky="e")

        slot = next(rows)
        self.video_opts = ctk.CTkFrame(form, fg_color=SURFACE, corner_radius=0)
        self.video_opts.grid(row=slot, column=0, sticky="ew", padx=12, pady=(10, 0))
        self.video_opts.grid_columnconfigure(0, weight=1)
        caption(self.video_opts, "QUALITY / SIZE").grid(row=0, column=0, sticky="w", pady=(0, 6))
        qwrap, self.quality_menu = option_menu(self.video_opts, self.quality_var, list(self.quality_options))
        qwrap.grid(row=1, column=0, sticky="ew")
        ftrow = ctk.CTkFrame(self.video_opts, fg_color=SURFACE, corner_radius=0)
        ftrow.grid(row=2, column=0, sticky="ew", pady=(12, 0))
        ftrow.grid_columnconfigure(0, weight=1)
        caption(ftrow, "FILE TYPE").grid(row=0, column=0, sticky="w")
        self.filetype_seg = ctk.CTkSegmentedButton(
            ftrow, values=["AUTO", "MP4", "MKV"], variable=self.filetype_var, width=214, height=34, corner_radius=0,
            border_width=3, fg_color=INK, selected_color=YELLOW, selected_hover_color=YELLOW_HOVER,
            unselected_color=TAPE, unselected_hover_color=TAPE_HOVER, text_color=BLACK,
            font=font(11, "bold", "mono"), command=self._on_filetype_change)
        self.filetype_seg.grid(row=0, column=1, sticky="e")
        self.filetype_hint = ctk.CTkLabel(self.video_opts, text="", anchor="w", justify="left", wraplength=380,
                                          font=font(12), text_color=MUTED, fg_color=SURFACE)
        self.filetype_hint.grid(row=3, column=0, sticky="w", pady=(8, 0))
        self.type_detail = ctk.CTkLabel(self.video_opts, text="", anchor="w", justify="left", wraplength=380,
                                        font=font(12, "bold"), text_color=INK, fg_color=SURFACE)
        self.type_detail.grid(row=4, column=0, sticky="w", pady=(6, 0))
        self.quality_var.trace_add("write", self._update_type_detail)
        self._update_filetype_hint()

        self.gif_opts = ctk.CTkFrame(form, fg_color=SURFACE, corner_radius=0)
        self.gif_opts.grid(row=slot, column=0, sticky="ew", padx=12, pady=(10, 0))
        self.gif_opts.grid_columnconfigure(0, weight=1)
        caption(self.gif_opts, "GIF SIZE").grid(row=0, column=0, sticky="w", pady=(0, 6))
        gwrap, self.gif_menu = option_menu(self.gif_opts, self.gif_preset_var, list(self.gif_preset_options),
                                           command=lambda v: self._update_gif_hint())
        gwrap.grid(row=1, column=0, sticky="ew")
        trow = ctk.CTkFrame(self.gif_opts, fg_color=SURFACE, corner_radius=0)
        trow.grid(row=2, column=0, sticky="ew", pady=(12, 0))
        caption(trow, "FROM").grid(row=0, column=0, padx=(0, 8))
        entry(trow, textvariable=self.gif_from_var, width=84, height=38).grid(row=0, column=1)
        caption(trow, "TO").grid(row=0, column=2, padx=(18, 8))
        entry(trow, textvariable=self.gif_to_var, width=84, height=38).grid(row=0, column=3)
        caption(trow, "M:SS").grid(row=0, column=4, padx=(12, 0))
        self.gif_hint = ctk.CTkLabel(self.gif_opts, text="", anchor="w", justify="left", wraplength=360,
                                     font=font(12), text_color=MUTED, fg_color=SURFACE)
        self.gif_hint.grid(row=3, column=0, sticky="w", pady=(10, 0))
        self.gif_opts.grid_remove()
        self.gif_from_var.trace_add("write", lambda *_: self._update_gif_hint())
        self.gif_to_var.trace_add("write", lambda *_: self._update_gif_hint())

        # 03 SAVE TO  (folder, optional file name, playlist: all visible, no hidden menus)
        section("03", "SAVE TO", MINT)
        frow = ctk.CTkFrame(form, fg_color=SURFACE, corner_radius=0)
        frow.grid(row=next(rows), column=0, sticky="ew", padx=12)
        frow.grid_columnconfigure(0, weight=1)
        entry(frow, textvariable=self.folder_var).grid(row=0, column=0, sticky="ew")
        button(frow, "BROWSE", self.browse, "mint", width=96, height=36).grid(row=0, column=1, padx=(8, 0))
        nrow = ctk.CTkFrame(form, fg_color=SURFACE, corner_radius=0)
        nrow.grid(row=next(rows), column=0, sticky="ew", padx=12, pady=(14, 0))
        nrow.grid_columnconfigure(0, weight=1)
        caption(nrow, "FILE NAME  (OPTIONAL)").grid(row=0, column=0, sticky="w", pady=(0, 6))
        ctk.CTkCheckBox(nrow, text="PLAYLIST", variable=self.playlist_var, corner_radius=0, border_width=3,
                        border_color=INK, fg_color=YELLOW, hover_color=YELLOW_HOVER, checkmark_color=BLACK,
                        text_color=INK, font=font(11, "bold", "mono"), checkbox_width=22, checkbox_height=22,
                        width=100).grid(row=0, column=1, sticky="e", pady=(0, 6))
        self.name_entry = entry(nrow, placeholder_text="USES THE VIDEO TITLE")
        self.name_entry.grid(row=1, column=0, columnspan=2, sticky="ew")

        # 04 ACCESS
        section("04", "ACCESS", BLUE)
        two = ctk.CTkFrame(form, fg_color=SURFACE, corner_radius=0)
        two.grid(row=next(rows), column=0, sticky="ew", padx=12, pady=(0, 14))
        two.grid_columnconfigure((0, 1), weight=1)
        caption(two, "PLATFORM").grid(row=0, column=0, sticky="w", pady=(0, 6))
        caption(two, "BROWSER LOGIN (IF ASKED)").grid(row=0, column=1, sticky="w", padx=(10, 0), pady=(0, 6))
        pwrap, _pm = option_menu(two, self.platform_var, core.PLATFORMS)
        pwrap.grid(row=1, column=0, sticky="ew")
        bwrap, _bm = option_menu(two, self.browser_var, core.BROWSERS, command=self._on_browser_change)
        bwrap.grid(row=1, column=1, sticky="ew", padx=(10, 0))

        add_outer, _add = hard_button(left_card, "ADD TO QUEUE  →", self.add_to_queue, bg=SURFACE, kind="primary",
                                      height=48, font=font(15, "bold", "display"))
        add_outer.grid(row=1, column=0, sticky="ew", padx=14, pady=(8, 8))

        # ---- right: queue + history
        right_outer, right_card = hard_box(self, bg=PAPER, fg=SURFACE)
        right_outer.grid(row=2, column=1, sticky="nsew", padx=(10, M), pady=(10, 8))
        right_card.grid_columnconfigure(0, weight=1)
        right_card.grid_rowconfigure(1, weight=1)
        self.tabs = BrutalTabs(right_card, ["Queue", "History"], bg=SURFACE, command=self._on_tab)
        self.tabs.bar.grid(row=0, column=0, sticky="w", padx=12, pady=(10, 0))
        body = ctk.CTkFrame(right_card, fg_color=SURFACE, corner_radius=0)
        body.grid(row=1, column=0, sticky="nsew", padx=4, pady=(0, 4))
        body.grid_columnconfigure(0, weight=1)
        body.grid_rowconfigure(0, weight=1)

        def view(bar_text, clear_text, clear_cmd):
            v = ctk.CTkFrame(body, fg_color=SURFACE, corner_radius=0)
            v.grid(row=0, column=0, sticky="nsew")
            v.grid_columnconfigure(0, weight=1)
            v.grid_rowconfigure(1, weight=1)
            bar = ctk.CTkFrame(v, fg_color=SURFACE, corner_radius=0)
            bar.grid(row=0, column=0, sticky="ew", padx=10, pady=(8, 6))
            bar.grid_columnconfigure(0, weight=1)
            caption(bar, bar_text).grid(row=0, column=0, sticky="w")
            button(bar, clear_text, clear_cmd, "ghost", width=170, height=30).grid(row=0, column=1)
            scroll = ctk.CTkScrollableFrame(v, fg_color=SURFACE, corner_radius=0, scrollbar_button_color=THUMB,
                                            scrollbar_button_hover_color=INK)
            square_scrollbar(scroll).grid(row=1, column=0, sticky="nsew", padx=2, pady=(0, 2))
            scroll.grid_columnconfigure(0, weight=1)
            return v, scroll

        qv, self.queue_frame = view("ONE AT A TIME, IN ORDER.", "CLEAR FINISHED", self.clear_finished)
        hv, self.hist_frame = view("EVERYTHING YOU HAVE SAVED.", "CLEAR HISTORY", self.clear_history)
        self.tabs.add_view("Queue", qv)
        self.tabs.add_view("History", hv)
        self.tabs.set("Queue")
        self.empty_label = None
        self._make_empty_label()

        # ---- footer: one slim row - status chip, the ownership notice, versions, engine update
        foot = ctk.CTkFrame(self, fg_color=PAPER, corner_radius=0)
        foot.grid(row=3, column=0, columnspan=2, sticky="ew", padx=M, pady=(0, 10))
        foot.grid_columnconfigure(1, weight=1)
        self.status_chip = ctk.CTkFrame(foot, fg_color=YELLOW, corner_radius=0, border_width=3, border_color=INK)
        self.status_chip.grid(row=0, column=0, sticky="w")
        self.status_label = ctk.CTkLabel(self.status_chip, textvariable=self.status_var, anchor="w",
                                         font=font(11, "bold", "mono"), text_color=BLACK, fg_color=YELLOW)
        self.status_label.grid(padx=12, pady=1)
        ctk.CTkLabel(foot, text="ONLY SAVE WHAT YOU OWN OR MAY SAVE", anchor="w", font=font(10, "normal", "mono"),
                     text_color=MUTED, fg_color=PAPER).grid(row=0, column=1, padx=16, sticky="w")
        ctk.CTkLabel(foot, textvariable=self.engine_var, font=font(10, "normal", "mono"), text_color=MUTED,
                     fg_color=PAPER).grid(row=0, column=2, padx=12, sticky="e")
        self.check_btn = button(foot, "CHECK FOR UPDATES", self.check_updates_now, "ghost", width=168, height=28)
        self.check_btn.grid(row=0, column=3, padx=(0, 8))
        self.update_btn = button(foot, "UPDATE DOWNLOADER", self.manual_update, "ghost", width=168, height=28)
        self.update_btn.grid(row=0, column=4)
        self.status_var.trace_add("write", self._recolor_status)
        self._recolor_status()

    def _recolor_status(self, *_):
        """The footer chip's colour tells you the state at a glance."""
        t = self.status_var.get().upper()
        if "FAIL" in t:
            fill = CORAL
        elif "DOWNLOADING" in t or "UPDATING" in t:
            fill = BLUE
        elif "READY" in t or "FINISHED" in t:
            fill = MINT
        else:
            fill = YELLOW
        try:
            self.status_chip.configure(fg_color=fill)
            self.status_label.configure(fg_color=fill)
        except Exception:
            pass

    def _make_empty_label(self):
        """(Re)create the 'queue is empty' text. Rebuilt on theme change so its background follows the theme."""
        if self.empty_label is not None:
            self.empty_label.destroy()
        self.empty_label = ctk.CTkLabel(
            self.queue_frame, text=self._empty_text(0), font=font(12, "bold", "mono"), text_color=MUTED,
            justify="center", fg_color=SURFACE)
        self._sync_empty()

    @staticmethod
    def _empty_text(bob):
        return "[ EMPTY ]\n\n" + (" " * bob) + "◀  PASTE A LINK ON THE LEFT,\nTHEN PRESS  ADD TO QUEUE."

    def _update_tab_labels(self):
        n = len(self.items)
        self.tabs.label("Queue", f"Queue  {n}" if n else "Queue")

    # ================================================================ motion (one 25 fps ticker for everything that moves)

    def _tick(self):
        if self.closing:
            return
        self._tick_n += 1
        n = self._tick_n
        for it in self.items:
            w = it.w
            if not w:
                continue
            try:
                w["bar"].tick()
                if it.status == "Downloading" and n % 12 == 0:            # the live status gently pulses
                    w["chip_label"].configure(text=("●  " if (n // 12) % 2 == 0 else "○  ") + "DOWNLOADING")
            except tk.TclError:
                pass
        try:
            if self.banner_bar.winfo_ismapped():
                self.banner_bar.tick()
            if self._loading_preview and n % 8 == 0:                     # "LOOKING UP . . ."
                self.preview_label.configure(text="LOOKING UP" + " ." * ((n // 8) % 4))
            if self.empty_label is not None and n % 14 == 0 and self.empty_label.winfo_ismapped():
                self.empty_label.configure(text=self._empty_text((n // 14) % 2 * 2))    # the arrow nudges left / right
        except tk.TclError:
            pass
        self.after(40, self._tick)

    def _recolor_canvases(self):
        """Plain tk canvases don't follow the theme by themselves: redraw them in the new colours."""
        for it in getattr(self, "items", []):
            if it.w:
                it.w["bar"].redraw()
        if getattr(self, "banner_bar", None) is not None:
            self.banner_bar.redraw()

    @staticmethod
    def _ctk_image(pil, size):
        return ctk.CTkImage(light_image=pil, dark_image=pil, size=size)

    # ================================================================ first-run notice

    def _first_run_notice(self) -> bool:
        settings = core.load_settings()
        if settings.get("accepted_notice"):
            return True

        dlg = ctk.CTkToplevel(self, fg_color=PAPER)
        dlg.title("Before you start")
        dlg.resizable(False, False)
        dlg.transient(self)
        accepted = {"ok": False}

        outer, card = hard_box(dlg, bg=PAPER, fg=SURFACE)
        outer.pack(padx=28, pady=28)
        plate = ctk.CTkFrame(card, fg_color=YELLOW, corner_radius=0)
        plate.pack(fill="x", padx=3, pady=(3, 0))
        ctk.CTkLabel(plate, text="BEFORE YOU START", font=font(22, "bold", "display"), text_color=BLACK,
                     fg_color=YELLOW).pack(anchor="w", padx=24, pady=(16, 14))
        ctk.CTkFrame(card, width=1, height=3, fg_color=INK, corner_radius=0).pack(fill="x", padx=3)
        inner = ctk.CTkFrame(card, fg_color=SURFACE, corner_radius=0)
        inner.pack(padx=24, pady=(18, 22))
        ctk.CTkLabel(inner, text=NOTICE_TEXT, wraplength=440, justify="left", font=font(13), text_color=INK,
                     fg_color=SURFACE).pack(anchor="w", pady=(0, 18))

        agree = ctk.BooleanVar(value=False)

        def accept():
            accepted["ok"] = True
            dlg.destroy()

        cont_outer, cont = hard_button(inner, "CONTINUE  →", accept, bg=SURFACE, kind="primary", height=48,
                                       width=200, state="disabled", fg_color=TAPE)

        def toggle():
            on = agree.get()
            cont.configure(state="normal" if on else "disabled", fg_color=ACCENT if on else TAPE)

        ctk.CTkCheckBox(inner, text="I UNDERSTAND AND AGREE", variable=agree, command=toggle, corner_radius=0,
                        border_width=3, border_color=INK, fg_color=YELLOW, hover_color=YELLOW_HOVER,
                        checkmark_color=BLACK, text_color=INK, font=font(12, "bold", "mono"),
                        checkbox_width=26, checkbox_height=26).pack(anchor="w")
        cont_outer.pack(anchor="e", pady=(18, 0))

        dlg.protocol("WM_DELETE_WINDOW", dlg.destroy)
        dlg.update_idletasks()
        w, h = dlg.winfo_reqwidth(), dlg.winfo_reqheight()
        dlg.geometry(f"+{max((dlg.winfo_screenwidth() - w) // 2, 0)}+{max((dlg.winfo_screenheight() - h) // 3, 0)}")
        dlg.after(120, dlg.lift)
        try:
            dlg.wait_visibility()
            dlg.grab_set()
        except Exception:
            pass
        self.wait_window(dlg)

        if accepted["ok"]:
            settings["accepted_notice"] = True
            core.save_settings(settings)
        return accepted["ok"]

    # ================================================================ small actions

    def paste(self):
        try:
            clip = self.clipboard_get().strip()
        except Exception:
            return
        self.url_var.set(clip)

    def browse(self):
        folder = filedialog.askdirectory(initialdir=self.folder_var.get() or str(Path.home()))
        if folder:
            self.folder_var.set(folder)

    def change_theme(self, mode):
        """Switch theme. All widgets recolour together and the screen repaints once (see top of file)."""
        ctk.set_appearance_mode(mode)
        self._make_empty_label()               # its "transparent" background must be rebuilt for the new theme
        if self.tabs.get() == "History":
            self.refresh_history()
        settings = core.load_settings()
        settings["theme"] = mode
        core.save_settings(settings)

    def _set_appearance_mode(self, mode_string):
        """Called by CustomTkinter whenever the theme changes (also when Windows itself switches)."""
        super()._set_appearance_mode(mode_string)
        if getattr(self, "_titlebar_ready", False):
            self._apply_titlebar(mode_string)
            self._recolor_canvases()

    def _apply_titlebar(self, mode_string):
        """Make the Windows title bar light or dark WITHOUT hiding the window."""
        if not sys.platform.startswith("win"):
            return
        try:
            import ctypes
            dark = 1 if str(mode_string).lower() == "dark" else 0
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
            value = ctypes.c_int(dark)
            # 20 = DWMWA_USE_IMMERSIVE_DARK_MODE (Windows 10 2004+ / 11), 19 = older Windows 10 builds
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(value), ctypes.sizeof(value)) != 0:
                ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(value), ctypes.sizeof(value))
            # ask Windows to repaint the title bar frame right away
            # SWP_NOSIZE | SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED
            ctypes.windll.user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020)
            # RDW_INVALIDATE | RDW_FRAME  (painted together with everything else, not separately)
            ctypes.windll.user32.RedrawWindow(hwnd, None, None, 0x0001 | 0x0400)
        except Exception:
            pass

    # ================================================================ GIF options

    def _gif_choice(self):
        """'original', 'Small', 'Medium' or 'Large'."""
        return self.gif_preset_options.get(self.gif_preset_var.get(), "Medium")

    def _refresh_gif_presets(self, select=None):
        """Rebuild the GIF size list. 'Original GIF' appears only when the site has a real .gif for this link."""
        previous = self.gif_preset_options.get(self.gif_preset_var.get())
        mapping = {}
        if self.preview_gif_original:
            size = f"  ·  {core.format_size(self.preview_gif_bytes).lstrip('~')}" if self.preview_gif_bytes else ""
            mapping[core.GIF_ORIGINAL_LABEL + size] = "original"
        for name in core.GIF_PRESETS:
            mapping[core.gif_preset_label(name)] = name
        self.gif_preset_options = mapping
        want = select or previous
        pick = next((t for t, v in mapping.items() if v == want), None) or \
            next(t for t, v in mapping.items() if v == "Medium")
        self.gif_preset_var.set(pick)
        if self.gif_menu is not None:
            self.gif_menu.configure(values=list(mapping))

    FILETYPE_HINTS = {
        "AUTO": "Auto keeps the video's own type (MP4 or MKV) at the best quality.",
        "MP4": "Choose MP4 for better sharing: it plays everywhere, including WhatsApp.",
        "MKV": "MKV is always saved as .mkv at the best quality. Some apps, like WhatsApp, can't play it properly.",
    }

    def _update_filetype_hint(self):
        self.filetype_hint.configure(text=self.FILETYPE_HINTS.get(self.filetype_var.get(), ""))
        self._update_type_detail()

    def _plans_for_type(self, info):
        """The quality list (with sizes) that matches the chosen file type."""
        if not info:
            return None
        return (info.get("plans") if self.filetype_var.get() == "MP4" else info.get("plans_best")) or info.get("plans")

    def _on_filetype_change(self, value):
        self._update_filetype_hint()
        settings = core.load_settings()
        settings["file_type"] = value
        core.save_settings(settings)
        info = self.preview_info if (self.preview_url and self.preview_info and "error" not in self.preview_info) else None
        plans = self._plans_for_type(info)
        if plans and self.plan_url == self.preview_url:     # the streams and sizes depend on the type: refresh them
            self._apply_quality_options(plans, self.current_quality()["key"], True)

    def _on_mode_change(self, mode):
        if mode == "GIF":
            self.video_opts.grid_remove()
            self.gif_opts.grid()
        else:
            self.gif_opts.grid_remove()
            self.video_opts.grid()
        self._update_gif_hint()

    def _read_gif_times(self):
        """(start, end, problem). start/end are seconds or None."""
        try:
            return core.parse_time(self.gif_from_var.get()), core.parse_time(self.gif_to_var.get()), ""
        except ValueError:
            return None, None, "Times look like 0:05, 1:30 or just seconds (12)."

    def _update_gif_hint(self):
        """The line under the GIF options: how long the clip is and a rough size, or what is wrong."""
        if not hasattr(self, "gif_hint"):
            return
        normal, bad = MUTED, RED
        start, end, problem = self._read_gif_times()
        choice = self._gif_choice()
        if problem:
            self.gif_hint.configure(text=problem, text_color=bad)
            return
        if choice == "original":
            if start is not None or end is not None:
                self.gif_hint.configure(text="The original GIF can't be cut. Pick Small, Medium or Large to use From and To.",
                                        text_color=bad)
            else:
                self.gif_hint.configure(text="Saved exactly as the site has it, with no quality loss.", text_color=normal)
            return
        width, fps = core.GIF_PRESETS[choice]
        if self.preview_seconds is None and start is None and end is None:
            self.gif_hint.configure(
                text=f"Short GIFs need no times. For a longer video, enter From and To "
                     f"(up to {core.GIF_MAX_SECONDS} seconds).", text_color=normal)
            return
        length, problem = core.gif_length(start, end, self.preview_seconds)
        if problem:
            self.gif_hint.configure(text=problem, text_color=bad)
            return
        w, h = self.preview_dims
        aspect = (h / w) if (w and h) else 0.5625
        eff_width = min(width, w) if w else width
        guess = core.estimate_gif_bytes(eff_width, fps, length, aspect)
        self.gif_hint.configure(
            text=f"{core.format_time(length)} clip  ·  roughly {core.format_size(guess).lstrip('~')} "
                 f"(a guess, GIFs vary a lot).", text_color=normal)

    # ================================================================ browser login / cookies file

    def _browser_value(self):
        """What core should use: '' (nothing), a browser name, or 'file:<path to cookies.txt>'."""
        v = self.browser_var.get()
        if v == core.COOKIES_FILE_LABEL:
            return ("file:" + self.cookies_path) if (self.cookies_path and Path(self.cookies_path).exists()) else ""
        return "" if v == "None" else v

    def _on_browser_change(self, value):
        if value == core.COOKIES_FILE_LABEL:
            path = filedialog.askopenfilename(title="Choose your cookies.txt file",
                                              filetypes=[("Cookies file", "*.txt"), ("All files", "*.*")])
            if path:
                self.cookies_path = path
            elif not self.cookies_path:
                self.browser_var.set("None")
        settings = core.load_settings()
        settings.update({"browser": self.browser_var.get(), "cookies_path": self.cookies_path})
        core.save_settings(settings)
        # a different login can change what the preview is allowed to see: look the link up again
        self.preview_url = ""
        if core.extract_urls(self.url_var.get()):
            self._on_url_change()

    # ================================================================ quality list (with sizes)

    def _apply_quality_options(self, options, select_key, show_sizes):
        """Rebuild the quality dropdown. options: [{key, label, fmt, size}]."""
        mapping = {}
        for o in options:
            tag = self._type_tag(o) if show_sizes else ""
            text = o["label"] + (("   ·   " + tag) if tag else "") + (("   ·   " + core.format_size(o.get("size"))) if show_sizes else "")
            mapping[text] = o
        self.quality_options = mapping
        labels = list(mapping)
        pick = next((t for t, o in mapping.items() if o["key"] == select_key), labels[0])
        self.quality_var.set(pick)
        if self.quality_menu is not None:
            self.quality_menu.configure(values=labels)

    def _type_tag(self, o) -> str:
        """The file type this quality will give, e.g. MP4, MKV, or 'MKV → MP4' when it will be converted."""
        if o.get("key") == "Audio only (MP3)":
            return "MP3"
        native = o.get("native")
        if not native:
            return ""
        ft = self.filetype_var.get()
        if ft == "MP4" and native == "MKV" and o.get("convertible"):
            return "MKV → MP4"
        if ft == "MKV" and o.get("merged"):
            return "MKV"                          # two streams are joined: the MKV choice joins them into .mkv
        return native

    def _update_type_detail(self, *_):
        """One plain sentence about what will happen to the file for the selected quality."""
        o = self.current_quality()
        native, ft = o.get("native"), self.filetype_var.get()
        if not native or o.get("key") == "Audio only (MP3)" or self.mode_var.get() == "GIF":
            text = ""
        else:
            tag, codec = self._type_tag(o), o.get("codec", "")
            if tag == "MKV → MP4":
                text = f"This video is MKV ({codec}). It will be converted to MP4 after downloading."
            elif ft == "MP4" and native == "MKV":
                text = f"This video is MKV ({codec}) and too big to convert, so it stays MKV."
            else:
                text = f"This will be saved as {tag} ({codec})."
        self.type_detail.configure(text=text)

    def current_quality(self):
        return self.quality_options.get(self.quality_var.get()) or \
            {"key": core.QUALITIES[0], "label": core.QUALITIES[0], "fmt": None, "size": None}

    def _default_quality_options(self, select_key=None):
        """The plain list (no sizes), used before a preview is available."""
        if select_key is None:
            select_key = self.current_quality()["key"]
        options = [{"key": k, "label": core.quality_label(k), "fmt": None, "size": None} for k in core.QUALITIES]
        self._apply_quality_options(options, select_key, False)
        self.plan_url = ""

    # ================================================================ link preview

    def _on_url_change(self, *_):
        if self._debounce:
            self.after_cancel(self._debounce)
            self._debounce = None
        urls = core.extract_urls(self.url_var.get())
        if not urls:
            self._clear_preview()
            return
        self._debounce = self.after(600, lambda u=urls[0]: self._start_preview(u))

    def _clear_preview(self):
        self.preview_token += 1
        self.preview_url, self.preview_info, self.preview_thumb = "", None, None
        self._loading_preview = False
        self._show_preview_image(None, "Preview appears here")
        self._set_preview_text()
        self._default_quality_options()
        self._forget_preview_gif_info()

    def _set_preview_text(self, title="", meta="", color=None):
        """Show / hide the title + meta lines under the preview (no empty gap when there is nothing to say)."""
        self.preview_title.configure(text=title, text_color=color or INK)
        self.preview_meta.configure(text=meta)
        for w, txt in ((self.preview_title, title), (self.preview_meta, meta)):
            w.grid() if txt else w.grid_remove()

    def _forget_preview_gif_info(self):
        self.preview_seconds, self.preview_dims = None, (None, None)
        self.preview_gif_original, self.preview_gif_bytes = False, None
        self._refresh_gif_presets()
        self._update_gif_hint()

    def _preview_size(self, pil):
        """Fill the width; the height follows the picture's own shape (tall pictures are capped and centred)."""
        w = self.preview_w
        if pil is None:
            return w, 84                      # compact "PREVIEW" strip until there is a real picture
        iw, ih = pil.size
        h = round(w * ih / iw)
        if h > PREVIEW_MAX_H:
            h = PREVIEW_MAX_H
            w = max(round(h * iw / ih), 1)
        return w, max(h, 1)

    def _show_preview_image(self, pil, text=""):
        self._preview_pil, self._preview_text = pil, text
        size = self._preview_size(pil)
        self._preview_ctk = self._ctk_image(pil, size) if pil is not None else placeholder_ctk(size)
        self.preview_label.configure(image=self._preview_ctk, width=size[0], height=size[1],
                                     text="" if pil is not None else (text or "PREVIEW").upper())

    def _on_preview_width(self, event):
        """The form's width is fixed, but screens scale differently: measure it once and fit the preview to it."""
        try:
            scale = self.preview_label._get_widget_scaling()
        except Exception:
            scale = 1.0
        w = int(event.width / scale) - 6
        if w >= 200 and abs(w - self.preview_w) >= 3:
            self.preview_w = w
            self._show_preview_image(self._preview_pil, self._preview_text)

    def _start_preview(self, url):
        self._debounce = None
        if url == self.preview_url:
            return
        self.preview_token += 1
        token = self.preview_token
        self.preview_url, self.preview_info, self.preview_thumb = url, None, None
        self._show_preview_image(None, "Looking up this link...")
        self._loading_preview = True
        self._set_preview_text()
        self._default_quality_options()
        self._forget_preview_gif_info()
        browser = self._browser_value()

        def work():
            info = core.fetch_info(url, browser)
            pil = None
            if "error" not in info:
                data = core.fetch_thumbnail(info.get("thumbnail", ""))
                if data:
                    try:
                        pil = Image.open(io.BytesIO(data)).convert("RGB")
                        pil.thumbnail((960, 960))          # keep the picture's own shape; the preview fits it
                    except Exception:
                        pil = None
            self.msgs.put(("preview", token, url, info, pil))

        threading.Thread(target=work, daemon=True).start()

    def _apply_preview(self, token, url, info, pil):
        if token != self.preview_token:
            return                     # an older lookup, ignore
        self._loading_preview = False
        self.preview_info, self.preview_thumb = info, pil
        if "error" in info:
            self._show_preview_image(None, "No preview")
            self._set_preview_text("Couldn't read this link", shorten(info["error"], 120), RED)
            return
        self._show_preview_image(pil, "" if pil else "No thumbnail")
        self._set_preview_text(shorten(info["title"], 90), "", INK)
        bits = []
        if info.get("is_playlist"):
            bits.append(f"Playlist · {info['count']} videos" if info.get("count") else "Playlist")
            self.playlist_var.set(True)
        if info.get("uploader"):
            bits.append(info["uploader"])
        if info.get("duration"):
            bits.append(info["duration"])
        if info.get("gif_site"):
            if info.get("gif_bytes"):
                bits.append("GIF " + core.format_size(info["gif_bytes"]).lstrip("~"))
            if info.get("video_bytes"):
                bits.append("MP4 " + core.format_size(info["video_bytes"]).lstrip("~"))
        self._set_preview_text(shorten(info["title"], 90), shorten("  /  ".join(bits).upper(), 60), INK)
        self.preview_seconds = info.get("seconds")
        self.preview_dims = (info.get("width"), info.get("height"))
        self.preview_gif_original = bool(info.get("gif_original"))
        self.preview_gif_bytes = info.get("gif_bytes")
        auto = info.get("gif_site") and self.mode_var.get() == "VIDEO"
        self._refresh_gif_presets("original" if info.get("gif_original") and info.get("gif_site") else None)
        if auto:                                   # a GIF link: the natural thing to save is a GIF
            self.mode_var.set("GIF")
            self._on_mode_change("GIF")
        self._update_gif_hint()
        plans = self._plans_for_type(info)
        if plans:                                   # real qualities + sizes for this video
            self._apply_quality_options(plans, self.current_quality()["key"], True)
            self.plan_url = url

    # ================================================================ queue

    def add_to_queue(self):
        if self.update_busy:
            messagebox.showinfo("Updating", "The app is updating. Please wait a moment.")
            return
        urls = core.extract_urls(self.url_var.get())
        if not urls:
            messagebox.showwarning("Link needed", "Please paste a link that starts with http:// or https://")
            return
        url = urls[0]

        folder = Path(self.folder_var.get().strip().strip('"') or Path.home() / "Downloads").expanduser()
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            messagebox.showerror("Folder problem", f"Can't use that folder:\n{e}")
            return

        chosen = self.platform_var.get()
        detected = core.detect_platform(url)
        platform = detected if chosen == "Auto-detect" else chosen

        name = self.name_entry.get().strip()
        playlist = bool(self.playlist_var.get())
        if name and playlist:
            name = ""                                   # a single name can't apply to a playlist

        q = self.current_quality()
        use_plan = (self.plan_url == url) and not playlist     # sizes/streams belong to this exact link
        opts = dict(folder=str(folder), name=name, quality=q["key"], playlist=playlist,
                    browser=self._browser_value(), fmt=q["fmt"] if use_plan else None)
        opts["mode"] = "video"
        opts["container"] = self.filetype_var.get().lower()   # auto (the video's own type), mp4 or mkv
        opts["mp4"] = opts["container"] == "mp4"              # only the MP4 choice converts a finished .mkv/.webm
        gif_label = history_label = ""
        gif_choice = None
        if self.mode_var.get() == "GIF":
            start, end, problem = self._read_gif_times()
            if problem:
                messagebox.showwarning("GIF times", problem)
                return
            gif_choice = self._gif_choice()
            if gif_choice == "original":
                if start is not None or end is not None:
                    messagebox.showwarning("GIF", "The original GIF can't be cut. Pick Small, Medium or Large to use "
                                                  "From and To.")
                    return
                opts.update(mode="gif", gif_original=True, quality="GIF", fmt=None, playlist=False)
                gif_label, history_label = "Original GIF", "GIF (original)"
            else:
                width, fps = core.GIF_PRESETS[gif_choice]
                known = self.preview_seconds if self.preview_url == url else None
                length, problem = core.gif_length(start, end, known)
                if problem:
                    messagebox.showwarning("GIF", problem)
                    return
                opts.update(mode="gif", gif_width=width, gif_fps=fps, gif_start=start, gif_end=end,
                            gif_original=False, quality="GIF", fmt=None, playlist=False)
                gif_label = f"GIF · {width} px · {fps} fps"
                if start is not None or end is not None:
                    gif_label += f" · {core.format_time(start or 0)}–{core.format_time((start or 0) + length)}"
                w, h = self.preview_dims if self.preview_url == url else (None, None)
                guess = core.estimate_gif_bytes(min(width, w) if w else width, fps, length, (h / w) if (w and h) else 0.5625)
                gif_label += f" · roughly {core.format_size(guess).lstrip('~')}"
                history_label = f"GIF {width} px"
        settings = core.load_settings()
        settings.update({"folder": str(folder), "quality": q["key"] if opts["mode"] == "video" else settings.get("quality", q["key"]),
                         "browser": self.browser_var.get(), "cookies_path": self.cookies_path,
                         "file_type": self.filetype_var.get()})
        if gif_choice and gif_choice != "original":
            settings["gif_preset"] = gif_choice
        core.save_settings(settings)

        info = self.preview_info if (self.preview_url == url and self.preview_info
                                     and "error" not in self.preview_info) else None
        title = info["title"] if info else url
        size_text = core.format_size(q["size"]) if (use_plan and q.get("size")) else ""
        meta = gif_label or " · ".join(b for b in (q["label"], size_text) if b)
        item = Item(url, title, meta, self.preview_thumb if info else None, opts, platform)
        item.history_label = history_label
        item.wait_text = "Waiting in queue · " + meta
        item.text = item.wait_text
        self.items.append(item)
        self._build_card(item)
        self._sync_empty()

        # reset the "new download" box for the next link
        self.url_var.set("")
        self.name_entry.delete(0, "end")
        self.name_entry.configure(placeholder_text="File name (optional)")
        self.playlist_var.set(False)
        self.gif_from_var.set("")
        self.gif_to_var.set("")
        self.tabs.set("Queue")
        self.tabs.flash("Queue")
        self._ensure_runner()
        self._update_summary()

    def _scroll_queue_to_end(self):
        try:
            canvas = self.queue_frame._parent_canvas
            canvas.update_idletasks()
            canvas.yview_moveto(1.0)
        except Exception:
            pass

    def _build_card(self, item):
        outer, card = hard_box(self.queue_frame, bg=SURFACE, fg=CARD, shadow=4, width=1, height=1)
        card.grid_columnconfigure(2, weight=1)
        accent = ctk.CTkFrame(card, fg_color=LILAC, corner_radius=0, width=10, height=1)   # (height=1: an empty frame defaults to 200 px tall)      # colour = state
        accent.grid(row=0, column=0, rowspan=3, sticky="ns", padx=(3, 0), pady=3)
        thumb = self._ctk_image(fit_thumb(item.thumb), THUMB_SIZE) if item.thumb else placeholder_ctk(THUMB_SIZE)
        frame = ctk.CTkFrame(card, fg_color=INK, corner_radius=0)
        frame.grid(row=0, column=1, rowspan=3, padx=10, pady=8, sticky="n")
        img = ctk.CTkLabel(frame, text="", image=thumb, width=THUMB_SIZE[0], height=THUMB_SIZE[1], corner_radius=0)
        img.grid(padx=3, pady=3)
        title = ctk.CTkLabel(card, text=shorten(item.title, 80), anchor="w", justify="left", wraplength=160,
                             font=font(13, "bold"), text_color=INK, fg_color=CARD)
        title.grid(row=0, column=2, sticky="ew", pady=(8, 0), padx=(0, 6))
        info = ctk.CTkFrame(card, fg_color=CARD, corner_radius=0)                  # chip and status share one line
        info.grid(row=1, column=2, sticky="ew", pady=(4, 0))
        info.grid_columnconfigure(1, weight=1)
        chip = ctk.CTkFrame(info, fg_color=LILAC, corner_radius=0, border_width=2, border_color=INK)
        chip.grid(row=0, column=0, sticky="w")
        chip_label = ctk.CTkLabel(chip, text="QUEUED", width=96, height=18, corner_radius=0,
                                  font=font(10, "bold", "mono"), text_color=BLACK, fg_color=LILAC)
        chip_label.grid(padx=2, pady=1)
        status = ctk.CTkLabel(info, text="", anchor="w", justify="left", wraplength=120,
                              font=font(11, "normal", "mono"), text_color=INK, fg_color=CARD)
        status.grid(row=0, column=1, sticky="ew", padx=(10, 0))
        bar = StripedBar(card, height=14)
        bar.grid(row=2, column=2, sticky="ew", pady=(6, 8))
        btns = ctk.CTkFrame(card, fg_color=CARD, corner_radius=0)
        btns.grid(row=0, column=3, rowspan=3, padx=10, pady=8, sticky="n")
        a = button(btns, "CANCEL", lambda i=item: self._action_a(i), "ghost", width=112, height=28)
        b = button(btns, "REMOVE", lambda i=item: self._remove(i), "ghost", width=112, height=28)
        c = button(btns, "COPY ERROR", lambda i=item: self._copy_error(i), "ghost", width=112, height=28)
        a.grid(row=0, column=0, pady=(0, 4))
        autowrap(card, [(title, 330), (status, 450)])       # room taken by accent + thumbnail + buttons (+ chip)
        item.w = dict(card=outer, img=img, thumb=thumb, title=title, status=status, chip=chip,
                      chip_label=chip_label, bar=bar, a=a, b=b, c=c, accent=accent)
        self._card_row += 1
        outer.grid(row=self._card_row, column=0, sticky="ew", padx=6, pady=(2, 5))
        slide_in(outer, start=56, ms=230, end_pad=6, pad_right=6)               # the new card slides in
        self.after(320, self._scroll_queue_to_end)                               # long lists: show the new card
        self._refresh_item(item)

    def _refresh_item(self, item):
        w = item.w
        if not w:
            return
        st = item.status
        w["title"].configure(text=shorten(item.title, 80))
        fill, ink, bar_fill, bar_stripe = CHIP.get(st, CHIP["Queued"])
        w["chip"].configure(fg_color=fill)
        w["chip_label"].configure(text=st.upper(), fg_color=fill, text_color=ink)
        w["accent"].configure(fg_color=fill)
        w["status"].configure(text=item.text)
        w["bar"].set(item.pct / 100)
        w["bar"].set_look(bar_fill, bar_stripe, st == "Downloading")
        if st in ("Queued", "Downloading"):
            w["a"].configure(text="CANCEL")
            style_button(w["a"], "ghost")
            w["b"].grid_remove()
            w["c"].grid_remove()
        elif st == "Done":
            w["a"].configure(text="SHOW FILE")
            style_button(w["a"], "mint")
            w["b"].grid(row=1, column=0, pady=(0, 4))
            w["c"].grid_remove()
        else:
            w["a"].configure(text="RETRY")
            style_button(w["a"], "primary")
            w["b"].grid(row=1, column=0, pady=(0, 4))
            if st == "Failed":
                w["c"].grid(row=2, column=0)
            else:
                w["c"].grid_remove()

    def _action_a(self, item):
        if item.status in ("Queued", "Downloading"):
            self._cancel(item)
        elif item.status == "Done":
            if item.files:
                reveal_file(item.files[-1])
            else:
                reveal_file(Path(item.opts["folder"]) / "x")
        else:                                              # Failed / Cancelled -> try again
            item.opts["browser"] = self._browser_value()   # pick up a login chosen after the failure
            with self.lock:
                item.status, item.pct, item.text = "Queued", 0.0, item.wait_text
            self._refresh_item(item)
            self._ensure_runner()
            self._update_summary()

    def _error_details(self, item):
        browser = item.opts.get("browser") or "none"
        if browser.startswith("file:"):
            browser = "cookies.txt file"
        lines = [
            f"Video Downloader {core.APP_VERSION}   yt-dlp {self.engine_version or '?'}   {sys.platform}",
            f"Link: {item.url}",
            f"Quality: {item.opts.get('quality')}   streams: {item.opts.get('fmt')}   login: {browser}",
            f"Tried {item.attempts} way(s).   Problem type: {item.kind}",
            f"Error: {item.raw}",
            "",
            "--- yt-dlp output (last lines) ---",
        ] + list(item.log)
        return "\n".join(lines)

    def _copy_error(self, item):
        self.clipboard_clear()
        self.clipboard_append(self._error_details(item))
        self.update()
        btn = item.w["c"] if item.w else None
        if btn is not None:
            btn.configure(text="COPIED ✓")

            def back():
                try:
                    btn.configure(text="COPY ERROR")
                except Exception:
                    pass
            self.after(1800, back)

    def _cancel(self, item):
        with self.lock:
            if item.status == "Queued":
                item.status, item.text, item.pct = "Cancelled", "Cancelled", 0.0
            elif item.status == "Downloading" and item.job:
                item.text = "Cancelling..."
                item.job.cancel()
        self._refresh_item(item)
        self._update_summary()

    def _remove(self, item):
        if item.status in ("Queued", "Downloading"):
            return
        if item in self.items:
            self.items.remove(item)
        if item.w:
            item.w["card"].destroy()
        self._sync_empty()
        self._update_summary()

    def clear_finished(self):
        for item in [i for i in self.items if i.status in FINISHED]:
            self._remove(item)

    def _sync_empty(self):
        if getattr(self, "tabs", None) is not None:
            self._update_tab_labels()
        if self.empty_label is None:
            return
        if self.items:
            self.empty_label.grid_forget()
        else:
            self.empty_label.grid(row=0, column=0, pady=60)

    def _update_summary(self):
        self._update_tab_labels()
        if not self.engine_ready.is_set():
            return
        active = [i for i in self.items if i.status == "Downloading"]
        waiting = [i for i in self.items if i.status == "Queued"]
        done = [i for i in self.items if i.status == "Done"]
        if active or waiting:
            bits = []
            if active:
                bits.append("1 DOWNLOADING")
            if waiting:
                bits.append(f"{len(waiting)} WAITING")
            if done:
                bits.append(f"{len(done)} DONE")
            self.status_var.set("   /   ".join(bits))
        elif self.items:
            self.status_var.set(f"ALL FINISHED   /   {len(done)} DONE")
        else:
            self.status_var.set("READY")

    # ---------------------------------------------------------------- queue worker

    def _ensure_runner(self):
        with self.lock:
            if self.runner_active:
                return
            self.runner_active = True
        threading.Thread(target=self._runner, daemon=True).start()

    def _runner(self):
        self.engine_ready.wait()                     # wait for the startup update check
        while not self.closing:
            with self.lock:
                item = next((i for i in self.items if i.status == "Queued"), None)
                if item is None:
                    self.runner_active = False
                    break
                item.status, item.text, item.pct = "Downloading", "Starting...", 0.0
                item.job = core.Job()
            self.msgs.put(("refresh", item.id))
            self._run_item(item)
        self.msgs.put(("summary",))

    def _run_item(self, item):
        job = item.job

        def on_progress(pct, speed, eta, part):
            item.pct = pct
            bits = [f"{pct:.0f}%"]
            if speed and "Unknown" not in speed:
                bits.append(speed)
            if eta and eta not in ("NA", "Unknown"):
                bits.append(f"{eta} left")
            prefix = f"Part {part} · " if part > 1 else ""
            item.text = "Downloading · " + prefix + " · ".join(bits)
            self.msgs.put(("refresh", item.id))

        def on_status(text, pct=None):
            item.pct = pct if pct is not None else (100.0 if text.startswith("Processing") else 0.0)
            item.text = f"{text} {item.pct:.0f}%" if (pct is not None and text.startswith("Making")) else text
            self.msgs.put(("refresh", item.id))

        res = job.run(item.url, item.opts, on_progress, on_status)

        with self.lock:
            item.job = None
            if res.cancelled:
                item.status, item.text, item.pct = "Cancelled", "Cancelled", 0.0
            elif res.ok:
                item.status, item.pct = "Done", 100.0
                item.files = list(res.files)
                name = Path(res.files[-1]).name if res.files else "saved"
                try:
                    size_text = core.format_size(Path(res.files[-1]).stat().st_size).lstrip("~") + " · "
                except OSError:
                    size_text = ""
                item.text = "Done · " + (res.resolution + " · " if res.resolution else "") + size_text + name
                if name.lower().endswith((".mkv", ".webm")):       # these often do not open in WhatsApp or on phones
                    item.text += "   (MKV/WEBM: may not play everywhere - pick 1080p or lower for an MP4)"
            else:
                item.status, item.pct = "Failed", 0.0
                item.text = res.error or "Download failed."
                if res.kind == "other":
                    item.text += "  (Press “Copy error” for details.)"
            item.raw, item.kind, item.log, item.attempts = res.raw, res.kind, list(res.log), res.attempts

        if item.status == "Done":
            if item.title == item.url and item.files:
                item.title = Path(item.files[-1]).stem
            now = datetime.now().strftime("%Y-%m-%d %H:%M")
            for f in (item.files or []):
                entry = {
                    "title": item.title if len(item.files) == 1 else Path(f).stem,
                    "file": f, "url": item.url, "quality": item.history_label or item.opts["quality"],
                    "platform": item.platform, "date": now,
                }
                if item.thumb is not None and len(item.files) == 1:
                    entry["thumb"] = self._save_history_thumb(item.thumb, f)
                core.add_history(entry)
            self.msgs.put(("history",))
        self.msgs.put(("refresh", item.id))
        self.msgs.put(("summary",))

    # ================================================================ history

    def _on_tab(self):
        if self.tabs.get() == "History":
            self.refresh_history()

    def refresh_history(self):
        for w in self.hist_frame.winfo_children():
            w.destroy()
        entries = core.load_history()
        if not entries:
            ctk.CTkLabel(self.hist_frame, text="[ NOTHING YET ]\n\nFINISHED DOWNLOADS APPEAR HERE.",
                         font=font(12, "bold", "mono"), text_color=MUTED, justify="center", fg_color=SURFACE).grid(
                row=0, column=0, pady=60)
            return
        self._hist_labels = {}
        missing = []
        for r, e in enumerate(entries[:100]):
            f = e.get("file", "")
            exists = bool(f) and Path(f).exists()
            outer, row = hard_box(self.hist_frame, bg=SURFACE, fg=CARD, shadow=4, width=1, height=1)
            outer.grid(row=r, column=0, sticky="ew", padx=6, pady=(2, 5))
            row.grid_columnconfigure(2, weight=1)
            ctk.CTkFrame(row, fg_color=MINT if exists else CORAL, corner_radius=0, width=10, height=1).grid(
                row=0, column=0, sticky="ns", padx=(3, 0), pady=3)
            tpath = e.get("thumb", "")
            timg = self._load_hist_thumb(tpath) if tpath else None
            tf = ctk.CTkFrame(row, fg_color=INK, corner_radius=0)
            tf.grid(row=0, column=1, padx=10, pady=8)
            tl = ctk.CTkLabel(tf, text="", image=timg or placeholder_ctk(THUMB_SIZE), width=THUMB_SIZE[0],
                              height=THUMB_SIZE[1], corner_radius=0)
            tl.grid(padx=3, pady=3)
            if not timg and exists:
                self._hist_labels[f] = tl
                missing.append(f)
            txt = ctk.CTkFrame(row, fg_color=CARD, corner_radius=0)
            txt.grid(row=0, column=2, sticky="ew")
            txt.grid_columnconfigure(0, weight=1)
            htitle = ctk.CTkLabel(txt, text=shorten(e.get("title", ""), 80), anchor="w", justify="left", wraplength=160,
                                  font=font(13, "bold"), text_color=INK, fg_color=CARD)
            htitle.grid(row=0, column=0, sticky="ew", padx=(0, 6))
            autowrap(row, [(htitle, 320)])
            meta = "  /  ".join(x for x in (e.get("date", ""), e.get("platform", ""), e.get("quality", "")) if x)
            if not exists:
                meta += "   [FILE MOVED OR DELETED]"
            ctk.CTkLabel(txt, text=meta.upper(), anchor="w", font=font(10, "normal", "mono"), text_color=MUTED,
                         fg_color=CARD).grid(row=1, column=0, sticky="ew", pady=(3, 0))
            show = button(row, "SHOW FILE", (lambda p=f: reveal_file(p)),
                          "mint" if exists else "ghost", width=112, height=30, state="normal" if exists else "disabled")
            show.grid(row=0, column=3, padx=12)
        if missing:
            self._make_missing_thumbs(missing)

    def _load_hist_thumb(self, path):
        """A saved history thumbnail as a CTkImage (None if the file is gone)."""
        cache = self.__dict__.setdefault("_hist_cache", {})
        if path in cache:
            return cache[path]
        try:
            with Image.open(path) as im:
                img = self._ctk_image(im.convert("RGB"), THUMB_SIZE)
        except Exception:
            return None
        cache[path] = img
        return img

    def _make_missing_thumbs(self, files):
        """Older history entries have no picture: cut one frame out of each saved video in the background."""
        if getattr(self, "_thumb_busy", False):
            return
        failed = self.__dict__.setdefault("_thumb_failed", set())
        todo = [f for f in files if f not in failed]
        if not todo:
            return
        self._thumb_busy = True

        def work():
            for f in todo:
                dest = core.make_video_thumb(f)
                if dest:
                    core.set_history_thumb(f, dest)
                    self.msgs.put(("histthumb", f, dest))
                else:
                    failed.add(f)
            self._thumb_busy = False

        threading.Thread(target=work, daemon=True).start()

    def _save_history_thumb(self, pil, file):
        """Keep a small picture of a finished download so History can show it."""
        try:
            dest = core.thumb_path_for(file)
            fit_thumb(pil, (256, 144)).resize((256, 144)).save(dest, "JPEG", quality=85)
            return str(dest)
        except Exception:
            return ""

    def clear_history(self):
        if core.load_history() and messagebox.askyesno(
                "Clear history", "Remove the list of past downloads?\n(Your video files are not deleted.)"):
            core.clear_history()
            self.refresh_history()

    # ================================================================ app updates (new version of this app)

    def _check_app_update(self):
        info = core.check_for_update()
        if info:
            self.msgs.put(("update_found", info))

    def _show_banner(self, info):
        self.update_info = info
        self.banner_label.configure(text=f"▲ VERSION {info['version']} IS AVAILABLE   (YOU HAVE {core.APP_VERSION})")
        self.banner_sub.configure(
            text="Press UPDATE NOW. The app downloads it, installs it and reopens by itself.",
            text_color=BLACK)
        self.banner_bar.grid_remove()
        self.banner_now.configure(state="normal")
        self.banner_later.configure(state="normal")
        was_hidden = not self.banner.winfo_ismapped()
        self.banner.grid()
        if was_hidden:
            slide_in(self.banner, start=90, ms=260, end_pad=M, pad_right=M)

    def hide_banner(self):
        if not self.update_busy:
            self.banner.grid_remove()

    def open_release_page(self):
        if self.update_info and self.update_info.get("page"):
            webbrowser.open(self.update_info["page"])

    def start_update(self):
        info = self.update_info
        if not info or self.update_busy:
            return
        if any(i.status in ("Queued", "Downloading") for i in self.items):
            messagebox.showinfo("Busy", "Please wait until the downloads finish, then update.")
            return
        self.update_busy = True
        self.banner_now.configure(state="disabled")
        self.banner_later.configure(state="disabled")
        self.banner_sub.configure(text="Downloading the update...", text_color=BLACK)
        self.banner_bar.set(0)
        self.banner_bar.grid(row=2, column=0, columnspan=2, sticky="ew", padx=14, pady=(0, 14))

        def work():
            try:
                path = core.download_update(
                    info, on_progress=lambda done, total: self.msgs.put(("update_progress", done, total)))
                self.msgs.put(("update_ready", path))
            except Exception as e:
                self.msgs.put(("update_error", str(e)))

        threading.Thread(target=work, daemon=True).start()

    def _update_failed(self, message):
        self.update_busy = False
        self.banner_now.configure(state="normal", text="TRY AGAIN")
        self.banner_later.configure(state="normal")
        self.banner_bar.grid_remove()
        self.banner_sub.configure(text="Update failed: " + shorten(message, 130), text_color=BLACK)

    def _install_update(self, path):
        self.banner_sub.configure(text="Installing... the app will close and reopen in a moment.")
        self.banner_bar.set(1)
        try:
            core.launch_installer(path)
        except Exception as e:
            self._update_failed(str(e))
            return
        self.closing = True
        self.after(700, self.destroy)

    # ================================================================ engine updates

    def _startup_update(self):
        note = core.update_ytdlp()
        version = core.get_version()
        self.engine_ready.set()
        self.msgs.put(("engine", version, note))

    def check_updates_now(self):
        """The CHECK FOR UPDATES button: ask GitHub whether a newer version of this app exists and say what we found."""
        if self.update_busy:
            messagebox.showinfo("Updating", "The app is already updating. Please wait a moment.")
            return
        self.check_btn.configure(state="disabled", text="CHECKING...")

        def work():
            info, problem = core.check_for_update_detail()
            self.msgs.put(("update_checked", info, problem))

        threading.Thread(target=work, daemon=True).start()

    def manual_update(self):
        if self.runner_active:
            messagebox.showinfo("Busy", "Please wait until the downloads finish, then update.")
            return
        self.engine_ready.clear()
        self.update_btn.configure(state="disabled")
        self.status_var.set("Updating downloader...")

        def work():
            note = core.update_ytdlp()
            version = core.get_version()
            self.engine_ready.set()
            self.msgs.put(("engine", version, note))

        threading.Thread(target=work, daemon=True).start()

    # ================================================================ messages from worker threads

    def _poll(self):
        if self.closing:
            return
        try:
            while True:
                kind, *rest = self.msgs.get_nowait()
                if kind == "refresh":
                    item = next((i for i in self.items if i.id == rest[0]), None)
                    if item:
                        self._refresh_item(item)
                elif kind == "summary":
                    self._update_summary()
                elif kind == "history":
                    if self.tabs.get() == "History":
                        self.refresh_history()
                elif kind == "histthumb":
                    lab = getattr(self, "_hist_labels", {}).get(rest[0])
                    img = self._load_hist_thumb(rest[1])
                    if lab is not None and img is not None:
                        try:
                            lab.configure(image=img)
                        except tk.TclError:
                            pass                      # the row was rebuilt in the meantime
                elif kind == "preview":
                    self._apply_preview(*rest)
                elif kind == "update_found":
                    self._show_banner(rest[0])
                elif kind == "update_checked":
                    info, problem = rest
                    self.check_btn.configure(state="normal", text="CHECK FOR UPDATES")
                    if info:
                        self._show_banner(info)
                        messagebox.showinfo("Update available",
                                            f"Version {info['version']} is available (you have {core.APP_VERSION}).\n\n"
                                            "Press UPDATE NOW in the bar at the top.")
                    elif problem:
                        messagebox.showwarning("Check for updates", problem)
                    else:
                        messagebox.showinfo(
                            "Check for updates",
                            f"You have the latest version (App {core.APP_VERSION}).\n\n"
                            "The downloader engine (yt-dlp) refreshes itself every time the app starts. "
                            "Press UPDATE DOWNLOADER to refresh it right now.")
                elif kind == "update_progress":
                    done, total = rest
                    pct = (done / total) if total else 0
                    self.banner_bar.set(min(pct, 1.0))
                    self.banner_sub.configure(text=f"Downloading the update...  {pct * 100:.0f}%")
                elif kind == "update_ready":
                    self._install_update(rest[0])
                elif kind == "update_error":
                    self._update_failed(rest[0])
                elif kind == "engine":
                    version, note = rest
                    self.engine_version = version
                    self.engine_var.set(f"App {core.APP_VERSION}   ·   yt-dlp {version}")
                    self.update_btn.configure(state="normal")
                    self._update_summary()
                    if "up to date" not in note.lower() and self.status_var.get() == "READY":
                        self.status_var.set(note)
        except queue.Empty:
            pass
        self.after(100, self._poll)

    def on_close(self):
        active = any(i.status == "Downloading" for i in self.items)
        if active and not messagebox.askyesno("Quit", "A download is running. Stop it and quit?"):
            return
        self.closing = True
        for i in self.items:
            if i.job:
                i.job.cancel()
        self.destroy()


def main():
    App().mainloop()


if __name__ == "__main__":
    main()