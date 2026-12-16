#!/usr/bin/env python3
"""
Deltamaxx 2.0 — LMU Live Coach (Obsidian & Cobalt Blue Cockpit)
Okno graficzne (Tkinter) na drugi monitor dla Le Mans Ultimate.
Czyta natywną pamięć LMU_Data (0 tokenów), pokazuje deltę na żywo, wykres straty
względem PB / średniej wyścigowej, analizę zakrętów, mapę opon i paliwa oraz
mówi po polsku po każdym kółku.

Flagi CLI:
  --no-voice    uruchamia z wyciszonym głosem
  --no-anim     wyłącza animacje (intro, przejścia, wykres)
  --rate N      prędkość mowy (-5..5)
  --smoke-test  test startu GUI
"""

from __future__ import annotations

import argparse
import ctypes
import math
import os
import pathlib
import queue
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

try:
    from PIL import Image, ImageOps, ImageTk
    HAS_PIL = True
except Exception:
    HAS_PIL = False

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from lmu_live_coach import (
    CornerDiff,
    LapGrid,
    LapSample,
    PB_DIR,
    PolishSpeaker,
    build_lap_grid,
    compare_laps,
    fmt_time,
    format_report_and_speech,
    is_lmu_running,
    read_tyre_temps_c,
    slugify,
)
from pb_importer import import_all_pbs
from pyLMUSharedMemory import lmu_data
from pyLMUSharedMemory.lmu_mmap import MMapControl
from session_summary import SUMMARIES_DIR, save_session_summary

# =====================================================================
#  Paleta: Obsidian Black & Cobalt Blue (Deltamaxx 2.0)
# =====================================================================
BG = "#06080d"
TOPBAR = "#0a0e17"
CARD = "#0d1320"
CARD_HI = "#131d31"
SURFACE = "#080c14"
BORDER = "#1a2842"
BORDER_HOVER = "#3561a8"
BTN_BG = "#121b2e"

TEXT = "#eef4ff"
MUTED = "#879bb8"
DIM = "#526585"

BLUE = "#3b82f6"        # Główny kobaltowy niebieski
BLUE_BRIGHT = "#60a5fa"
BLUE_ICE = "#38bdf8"    # Akcent lodowy niebieski
BLUE_DIM = "#0d2142"
BLUE_BORDER = "#1e4b8f"

GREEN = "#22c55e"       # Szybciej / OK / Połączono
GREEN_DIM = "#0d281c"
GREEN_BORDER = "#175438"

RED = "#f43f5e"         # Wolniej / Uwaga
RED_DIM = "#2b111b"
RED_BORDER = "#631e36"

AMBER = "#f59e0b"       # Tryb wyścigowy / Ostrzeżenie
AMBER_DIM = "#2b1e08"
AMBER_BORDER = "#634614"

# Czcionki (inicjalizowane po starcie Tk)
FONT_UI = "Segoe UI"
FONT_DISPLAY = "Segoe UI Semibold"
FONT_MONO = "Consolas"
FONT_ICON: Optional[str] = None

ICONS = {
    "speed": ("\uEC4A", "◔"),
    "flag": ("\uE7C1", "⚑"),
    "thermo": ("\uE9CA", "◉"),
    "history": ("\uE81C", "↺"),
    "folder": ("\uE8B7", "▣"),
    "save": ("\uE74E", "↓"),
    "refresh": ("\uE72C", "↻"),
    "bolt": ("\uE945", "ϟ"),
    "check": ("\uE73E", "✓"),
    "warn": ("\uE7BA", "⚠"),
    "info": ("\uE946", "i"),
    "volume": ("\uE767", "♪"),
    "mute": ("\uE74F", "×"),
    "play": ("\uE768", "▶"),
    "chart": ("\uE9D2", "∿"),
}


def icon(name: str) -> str:
    glyph, fallback = ICONS.get(name, ("", ""))
    return glyph if FONT_ICON else fallback


def icon_font(size: int) -> Tuple[str, int]:
    return (FONT_ICON or "Segoe UI Symbol", size)


def _init_fonts(root: tk.Misc) -> None:
    global FONT_UI, FONT_DISPLAY, FONT_ICON
    try:
        fams = set(tkfont.families(root))
    except tk.TclError:
        fams = set()
    if "Segoe UI" in fams:
        FONT_UI = "Segoe UI"
    for cand in ("Bahnschrift SemiBold", "Bahnschrift", "Segoe UI Semibold", "Segoe UI"):
        if cand in fams:
            FONT_DISPLAY = cand
            break
    for cand in ("Segoe Fluent Icons", "Segoe MDL2 Assets"):
        if cand in fams:
            FONT_ICON = cand
            break


def _init_windows_app_id() -> None:
    if os.name == "nt":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Deltamaxx.LMULiveCoach.2.0")
        except Exception:
            pass


def _hex_to_rgb(col: str) -> Tuple[int, int, int]:
    c = col.lstrip("#")
    if len(c) != 6:
        return (20, 30, 48)
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def _blend_hex(c1: str, c2: str, t: float) -> str:
    t = max(0.0, min(1.0, t))
    r1, g1, b1 = _hex_to_rgb(c1)
    r2, g2, b2 = _hex_to_rgb(c2)
    r = int(r1 + (r2 - r1) * t)
    g = int(g1 + (g2 - g1) * t)
    b = int(b1 + (b2 - b1) * t)
    return f"#{r:02x}{g:02x}{b:02x}"


def _draw_rounded_rect(canvas: tk.Canvas, x1: float, y1: float, x2: float, y2: float, r: float, **kwargs) -> int:
    if x2 <= x1 or y2 <= y1:
        return 0
    r = max(1.0, min(r, (x2 - x1) * 0.5, (y2 - y1) * 0.5))
    pts = [
        x1 + r, y1,
        x1 + r, y1,
        x2 - r, y1,
        x2 - r, y1,
        x2, y1,
        x2, y1 + r,
        x2, y1 + r,
        x2, y2 - r,
        x2, y2 - r,
        x2, y2,
        x2 - r, y2,
        x2 - r, y2,
        x1 + r, y2,
        x1 + r, y2,
        x1, y2,
        x1, y2 - r,
        x1, y2 - r,
        x1, y1 + r,
        x1, y1 + r,
        x1, y1,
    ]
    return canvas.create_polygon(pts, smooth=True, splinesteps=20, **kwargs)


def _shorten(text: str, n: int) -> str:
    s = str(text or "")
    return s if len(s) <= n else s[: max(1, n - 1)].rstrip() + "…"


class WallpaperManager:
    """Wspólne tło obrazkowe (cover-crop + ciemny filtr) wycinane płynnie pod kontenery i zaokrąglone karty."""

    def __init__(self, root: tk.Tk, img_path: pathlib.Path, darkness: float = 0.54, tint_hex: str = BG) -> None:
        self.root = root
        self.darkness = darkness
        self.tint_rgb = _hex_to_rgb(tint_hex)
        self._orig = None
        self._cached_size: Tuple[int, int] = (0, 0)
        self._cached_img = None
        self._frames: List[Tuple[tk.Widget, tk.Label]] = []
        self._canvases: List[tk.Canvas] = []
        self._resize_after: Optional[str] = None

        if HAS_PIL and img_path.is_file():
            try:
                self._orig = Image.open(img_path).convert("RGB")
            except Exception:
                self._orig = None

        if self._orig is not None:
            self.root.bind("<Configure>", self._on_root_cfg, add="+")

    @property
    def enabled(self) -> bool:
        return self._orig is not None

    def _ensure_full(self) -> Optional["Image.Image"]:
        if self._orig is None:
            return None
        rw = max(self.root.winfo_width(), 980)
        rh = max(self.root.winfo_height(), 680)
        if (rw, rh) != self._cached_size or self._cached_img is None:
            fitted = ImageOps.fit(self._orig, (rw, rh), method=Image.Resampling.BILINEAR)
            tint = Image.new("RGB", (rw, rh), self.tint_rgb)
            self._cached_img = Image.blend(fitted, tint, self.darkness)
            self._cached_size = (rw, rh)
        return self._cached_img

    def get_crop_photo(self, widget: tk.Widget, w: int, h: int, extra_dark: float = 0.0) -> Optional["ImageTk.PhotoImage"]:
        full = self._ensure_full()
        if full is None or w < 2 or h < 2:
            return None
        try:
            rx = widget.winfo_rootx() - self.root.winfo_rootx()
            ry = widget.winfo_rooty() - self.root.winfo_rooty()
        except tk.TclError:
            return None
        fw, fh = full.size
        x1 = max(0, min(fw - 1, rx))
        y1 = max(0, min(fh - 1, ry))
        x2 = max(x1 + 1, min(fw, rx + w))
        y2 = max(y1 + 1, min(fh, ry + h))
        crop = full.crop((x1, y1, x2, y2))
        if crop.size != (w, h):
            crop = crop.resize((w, h), Image.Resampling.NEAREST)
        if extra_dark > 0.0:
            crop = Image.blend(crop, Image.new("RGB", (w, h), self.tint_rgb), extra_dark)
        return ImageTk.PhotoImage(crop)

    def get_full_photo(self, w: int, h: int, darkness: Optional[float] = None) -> Optional["ImageTk.PhotoImage"]:
        if self._orig is None or w < 2 or h < 2:
            return None
        fitted = ImageOps.fit(self._orig, (w, h), method=Image.Resampling.BILINEAR)
        d = self.darkness if darkness is None else darkness
        blended = Image.blend(fitted, Image.new("RGB", (w, h), self.tint_rgb), d)
        return ImageTk.PhotoImage(blended)

    def attach_frame(self, frame: tk.Widget, extra_dark: float = 0.0) -> None:
        if not self.enabled:
            return
        lbl = tk.Label(frame, bd=0, highlightthickness=0, bg=BG)
        lbl.place(x=0, y=0, relwidth=1.0, relheight=1.0)
        lbl.lower()
        lbl._wp_extra_dark = extra_dark  # type: ignore[attr-defined]
        self._frames.append((frame, lbl))
        frame.bind("<Configure>", lambda _e, f=frame, l=lbl: self._schedule_frame(f, l), add="+")
        self.root.after(40, lambda f=frame, l=lbl: self._update_frame(f, l))

    def _schedule_frame(self, frame: tk.Widget, lbl: tk.Label) -> None:
        aid = getattr(lbl, "_wp_aid", None)
        if aid is not None:
            try:
                frame.after_cancel(aid)
            except tk.TclError:
                pass
        try:
            lbl._wp_aid = frame.after(20, lambda: self._update_frame(frame, lbl))  # type: ignore[attr-defined]
        except tk.TclError:
            pass

    def _update_frame(self, frame: tk.Widget, lbl: tk.Label) -> None:
        try:
            if not frame.winfo_exists() or not frame.winfo_ismapped():
                return
            w, h = frame.winfo_width(), frame.winfo_height()
        except tk.TclError:
            return
        photo = self.get_crop_photo(frame, w, h, extra_dark=getattr(lbl, "_wp_extra_dark", 0.0))
        if photo is not None:
            lbl._wp_photo = photo  # type: ignore[attr-defined]
            lbl.configure(image=photo)
            lbl.lower()

    def draw_on_canvas(self, cv: tk.Canvas, w: int, h: int, extra_dark: float = 0.0) -> None:
        if not self.enabled:
            return
        photo = self.get_crop_photo(cv, w, h, extra_dark=extra_dark)
        if photo is not None:
            cv._wp_photo = photo  # type: ignore[attr-defined]
            cv.delete("wp_bg")
            cv.create_image(0, 0, image=photo, anchor="nw", tags="wp_bg")
            cv.tag_lower("wp_bg")

    def register_canvas(self, cv: tk.Canvas) -> None:
        if self.enabled and cv not in self._canvases:
            self._canvases.append(cv)

    def refresh_all(self) -> None:
        if not self.enabled:
            return
        for frame, lbl in list(self._frames):
            self._update_frame(frame, lbl)
        for cv in list(self._canvases):
            try:
                if cv.winfo_exists() and cv.winfo_ismapped() and hasattr(cv, "_redraw_bg"):
                    cv._redraw_bg(cv.winfo_width(), cv.winfo_height())
            except tk.TclError:
                pass

    def _on_root_cfg(self, e) -> None:
        if e.widget is not self.root:
            return
        if self._resize_after is not None:
            try:
                self.root.after_cancel(self._resize_after)
            except tk.TclError:
                pass
        self._resize_after = self.root.after(45, self.refresh_all)


WP: Optional[WallpaperManager] = None


# =====================================================================
#  Silnik animacji
# =====================================================================
ANIM = {"on": True}


def ease_out_cubic(t: float) -> float:
    return 1.0 - (1.0 - t) ** 3


def ease_in_out(t: float) -> float:
    return t * t * (3.0 - 2.0 * t)


def ease_out_back(t: float) -> float:
    c1 = 1.35
    c3 = c1 + 1.0
    return 1.0 + c3 * (t - 1.0) ** 3 + c1 * (t - 1.0) ** 2


class Tween:
    """Płynna animacja czasowa (~60 FPS)."""

    def __init__(
        self,
        widget: tk.Misc,
        duration_ms: int,
        step: Callable[[float], None],
        done: Optional[Callable[[], None]] = None,
        ease: Callable[[float], float] = ease_out_cubic,
        delay_ms: int = 0,
    ) -> None:
        self.w = widget
        self.dur = max(1, int(duration_ms))
        self.step = step
        self.done = done
        self.ease = ease
        self._id: Optional[str] = None
        self._cancelled = False
        self._t0 = 0.0
        if not ANIM["on"] or duration_ms <= 0:
            self._finish_now()
            return
        try:
            if delay_ms > 0:
                self._id = widget.after(int(delay_ms), self._begin)
            else:
                self._begin()
        except tk.TclError:
            self._cancelled = True

    def _begin(self) -> None:
        self._t0 = time.perf_counter()
        self._tick()

    def _tick(self) -> None:
        if self._cancelled:
            return
        t = min(1.0, (time.perf_counter() - self._t0) * 1000.0 / self.dur)
        try:
            self.step(self.ease(t))
            if t < 1.0:
                self._id = self.w.after(15, self._tick)
            else:
                self._id = None
                if self.done:
                    self.done()
        except tk.TclError:
            self._cancelled = True

    def _finish_now(self) -> None:
        try:
            self.step(1.0)
            if self.done:
                self.done()
        except tk.TclError:
            pass

    def cancel(self) -> None:
        self._cancelled = True
        if self._id is not None:
            try:
                self.w.after_cancel(self._id)
            except tk.TclError:
                pass
        self._id = None


# =====================================================================
#  Komponenty UI (Obsidian & Cobalt Blue)
# =====================================================================
class BlueButton(tk.Canvas):
    """Zaokrąglony przycisk z ikoną, poświatą kobaltową przy hoverze i efektem kliknięcia."""

    def __init__(
        self,
        parent: tk.Widget,
        text: str,
        command: Optional[Callable[[], None]] = None,
        bg_fill: str = BTN_BG,
        fg: str = TEXT,
        border: str = BORDER,
        parent_bg: str = CARD,
        icon_name: Optional[str] = None,
        height: int = 34,
        padx: int = 13,
        radius: int = 9,
        bold: bool = True,
        min_width_texts: Sequence[str] = (),
    ) -> None:
        self._text = text
        self._command = command
        self._bg_fill = bg_fill
        self._fg = fg
        self._border = border
        self._hover_border = _blend_hex(border, BLUE_ICE if fg == TEXT else fg, 0.7)
        self._parent_bg = parent_bg
        self._radius = radius
        self._height = height
        self._padx = padx
        self._state = tk.NORMAL
        self._hover_t = 0.0
        self._pressed = False
        self._tween: Optional[Tween] = None
        self._font = tkfont.Font(family=FONT_UI, size=9, weight="bold" if bold else "normal")
        self._icon = icon(icon_name) if icon_name else ""
        self._icon_font = tkfont.Font(family=icon_font(10)[0], size=10) if self._icon else None
        self._icon_w = (self._icon_font.measure(self._icon) + 7) if self._icon_font else 0

        labels = (text, *min_width_texts)
        self._width = max(self._font.measure(lbl) for lbl in labels) + padx * 2 + 6 + self._icon_w
        super().__init__(parent, width=self._width, height=height, bg=parent_bg, highlightthickness=0, bd=0, cursor="hand2")
        self._draw()
        self.bind("<Enter>", lambda _e: self._anim_hover(1.0))
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)

    def _draw(self) -> None:
        self.delete("all")
        w, h = self._width, self._height
        if self._state == tk.DISABLED:
            fill = _blend_hex(self._bg_fill, BG, 0.5)
            outline = BORDER
            fg = DIM
        else:
            t = self._hover_t
            fill = _blend_hex(self._bg_fill, BLUE_BRIGHT, 0.10 * t)
            if self._pressed:
                fill = _blend_hex(self._bg_fill, "#000000", 0.22)
            outline = _blend_hex(self._border, self._hover_border, t)
            fg = self._fg
        _draw_rounded_rect(self, 1, 1, w - 1, h - 1, self._radius, fill=fill, outline=outline, width=1.2)
        tw = self._font.measure(self._text)
        x = (w - (tw + self._icon_w)) / 2.0
        dy = 1 if self._pressed else 0
        if self._icon:
            self.create_text(x, h / 2 + dy, text=self._icon, fill=fg, font=self._icon_font, anchor="w")
            x += self._icon_w
        self.create_text(x, h / 2 + dy, text=self._text, fill=fg, font=self._font, anchor="w")

    def _anim_hover(self, target: float) -> None:
        if self._state == tk.DISABLED:
            return
        if self._tween is not None:
            self._tween.cancel()
        start = self._hover_t

        def step(e: float) -> None:
            self._hover_t = start + (target - start) * e
            self._draw()

        self._tween = Tween(self, 140, step)

    def _on_leave(self, _e) -> None:
        self._pressed = False
        self._anim_hover(0.0)

    def _on_press(self, _e) -> None:
        if self._state == tk.DISABLED:
            return
        self._pressed = True
        self._draw()

    def _on_release(self, e) -> None:
        if self._state == tk.DISABLED:
            return
        was = self._pressed
        self._pressed = False
        self._draw()
        if was and 0 <= e.x <= self._width and 0 <= e.y <= self._height and callable(self._command):
            self._command()

    def set_style(
        self,
        text: Optional[str] = None,
        bg_fill: Optional[str] = None,
        fg: Optional[str] = None,
        border: Optional[str] = None,
        icon_name: Optional[str] = None,
        state: Optional[str] = None,
    ) -> None:
        if text is not None:
            self._text = text
        if bg_fill is not None:
            self._bg_fill = bg_fill
        if fg is not None:
            self._fg = fg
        if border is not None:
            self._border = border
            self._hover_border = _blend_hex(border, BLUE_ICE if self._fg == TEXT else self._fg, 0.7)
        if icon_name is not None:
            self._icon = icon(icon_name)
            self._icon_font = tkfont.Font(family=icon_font(10)[0], size=10) if self._icon else None
            self._icon_w = (self._icon_font.measure(self._icon) + 7) if self._icon_font else 0
        if state is not None:
            self._state = state
            self.configure(cursor="arrow" if state == tk.DISABLED else "hand2")
        self._draw()


class StatusPill(tk.Canvas):
    """Pigułka statusu połączenia z pulsującą kropką."""

    def __init__(self, parent: tk.Widget, parent_bg: str = TOPBAR) -> None:
        self._font = tkfont.Font(family=FONT_UI, size=8, weight="bold")
        self._text = "CZEKAM NA LMU"
        self._fg = MUTED
        self._bg_fill = BTN_BG
        self._border = BORDER
        self._dot_col = DIM
        self._pulse_phase = 0.0
        self._live = False
        self._width = 160
        self._height = 26
        super().__init__(parent, width=self._width, height=self._height, bg=parent_bg, highlightthickness=0, bd=0)
        self._draw()

    def set_status(self, text: str, live: bool) -> None:
        key = (text, live)
        if getattr(self, "_key", None) == key:
            return
        self._key = key
        self._text = text
        self._live = live
        if live:
            self._fg = GREEN
            self._bg_fill = GREEN_DIM
            self._border = GREEN_BORDER
            self._dot_col = GREEN
        else:
            self._fg = MUTED
            self._bg_fill = BTN_BG
            self._border = BORDER
            self._dot_col = BLUE_BRIGHT
        self._width = max(144, self._font.measure(text) + 38)
        self.configure(width=self._width)
        self._draw()

    def tick_pulse(self) -> None:
        self._pulse_phase = (self._pulse_phase + 0.22) % (math.pi * 2)
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        w, h = self._width, self._height
        _draw_rounded_rect(self, 1, 1, w - 1, h - 1, h / 2, fill=self._bg_fill, outline=self._border, width=1.1)
        p = 0.5 + 0.5 * math.sin(self._pulse_phase)
        dx, dy = 14, h / 2
        if self._live:
            r_halo = 4.5 + 2.5 * p
            self.create_oval(dx - r_halo, dy - r_halo, dx + r_halo, dy + r_halo, fill=_blend_hex(self._bg_fill, GREEN, 0.35), outline="")
            self.create_oval(dx - 3.5, dy - 3.5, dx + 3.5, dy + 3.5, fill=GREEN, outline="")
        else:
            col = _blend_hex(DIM, BLUE_BRIGHT, 0.4 + 0.6 * p)
            self.create_oval(dx - 3.5, dy - 3.5, dx + 3.5, dy + 3.5, fill=col, outline="")
        self.create_text(25, dy, text=self._text, anchor="w", fill=self._fg, font=self._font)


class TopTabBar(tk.Canvas):
    """Pozioma nawigacja zakładek z animowaną kobaltowo-niebieską pigułką i podświetleniem dolnym."""

    def __init__(
        self,
        parent: tk.Widget,
        items: Sequence[Tuple[str, str, str]],
        active: str,
        on_select: Callable[[str], None],
        parent_bg: str = TOPBAR,
        height: int = 40,
    ) -> None:
        self._font = tkfont.Font(family=FONT_UI, size=9, weight="bold")
        self._ifont = tkfont.Font(family=icon_font(11)[0], size=11)
        self._items = []
        x = 4
        for key, ic, label in items:
            iw = self._ifont.measure(icon(ic)) + 8
            tw = self._font.measure(label)
            seg_w = iw + tw + 26
            self._items.append({"key": key, "icon": icon(ic), "label": label, "x": x, "w": seg_w, "iw": iw})
            x += seg_w
        self._width = x + 4
        self._height = height
        super().__init__(parent, width=self._width, height=height, bg=parent_bg, highlightthickness=0, bd=0, cursor="hand2")
        self._on_select = on_select
        self._active = active
        cur = self._item(active)
        self._px = float(cur["x"])
        self._pw = float(cur["w"])
        self._hover: Optional[int] = None
        self._tween: Optional[Tween] = None
        self.bind("<Motion>", self._on_motion)
        self.bind("<Leave>", lambda _e: self._set_hover(None))
        self.bind("<Button-1>", self._on_click)
        self._draw()

    def _item(self, key: str) -> dict:
        for it in self._items:
            if it["key"] == key:
                return it
        return self._items[0]

    def select(self, key: str, animate: bool = True) -> None:
        self._active = key
        it = self._item(key)
        sx, sw = self._px, self._pw
        tx, tw = float(it["x"]), float(it["w"])
        if self._tween is not None:
            self._tween.cancel()

        def step(e: float) -> None:
            self._px = sx + (tx - sx) * e
            self._pw = sw + (tw - sw) * e
            self._draw()

        if animate:
            self._tween = Tween(self, 280, step, ease=ease_out_back)
        else:
            self._px, self._pw = tx, tw
            self._draw()

    def _draw(self) -> None:
        self.delete("all")
        w, h = self._width, self._height
        _draw_rounded_rect(self, 1, 1, w - 1, h - 1, 12, fill=SURFACE, outline=BORDER, width=1)
        _draw_rounded_rect(
            self, self._px + 1, 4, self._px + self._pw - 1, h - 4, 9,
            fill=BLUE_DIM, outline=BLUE_BORDER, width=1.1,
        )
        # subtelny świecący pasek na dole aktywnej zakładki
        self.create_line(
            self._px + 14, h - 5, self._px + self._pw - 14, h - 5,
            fill=BLUE_ICE, width=2, capstyle="round",
        )
        for i, it in enumerate(self._items):
            is_act = it["key"] == self._active
            col = TEXT if is_act else (BLUE_BRIGHT if self._hover == i else MUTED)
            ic_col = BLUE_ICE if is_act else col
            tw = self._font.measure(it["label"])
            cx = it["x"] + (it["w"] - (it["iw"] + tw)) / 2.0
            self.create_text(cx, h / 2 - 1, text=it["icon"], fill=ic_col, font=self._ifont, anchor="w")
            self.create_text(cx + it["iw"], h / 2 - 1, text=it["label"], fill=col, font=self._font, anchor="w")

    def _idx_at(self, x: float) -> Optional[int]:
        for i, it in enumerate(self._items):
            if it["x"] <= x <= it["x"] + it["w"]:
                return i
        return None

    def _set_hover(self, idx: Optional[int]) -> None:
        if idx != self._hover:
            self._hover = idx
            self._draw()

    def _on_motion(self, e) -> None:
        self._set_hover(self._idx_at(e.x))

    def _on_click(self, e) -> None:
        idx = self._idx_at(e.x)
        if idx is not None:
            self._on_select(self._items[idx]["key"])


class ModeSegmented(tk.Canvas):
    """Przełącznik trybu AUTO / Qual / Wyścig z animowaną pigułką."""

    def __init__(
        self,
        parent: tk.Widget,
        options: Sequence[Tuple[str, str, str, str]],
        value: str,
        command: Callable[[str], None],
        parent_bg: str = CARD,
        height: int = 34,
    ) -> None:
        self._font = tkfont.Font(family=FONT_UI, size=9, weight="bold")
        self._opts = []
        x = 4
        for val, lbl, acc, dim in options:
            sw = self._font.measure(lbl) + 26
            self._opts.append({"value": val, "label": lbl, "x": x, "w": sw, "accent": acc, "dim": dim})
            x += sw
        self._width = x + 4
        self._height = height
        super().__init__(parent, width=self._width, height=height, bg=parent_bg, highlightthickness=0, bd=0, cursor="hand2")
        self._command = command
        self._value = value
        o = self._opt(value)
        self._px, self._pw = float(o["x"]), float(o["w"])
        self._hover: Optional[int] = None
        self._tween: Optional[Tween] = None
        self.bind("<Motion>", self._on_motion)
        self.bind("<Leave>", lambda _e: self._set_hover(None))
        self.bind("<Button-1>", self._on_click)
        self._draw()

    def _opt(self, value: str) -> dict:
        for o in self._opts:
            if o["value"] == value:
                return o
        return self._opts[0]

    def set_value(self, value: str, animate: bool = True) -> None:
        self._value = value
        o = self._opt(value)
        sx, sw = self._px, self._pw
        tx, tw = float(o["x"]), float(o["w"])
        if self._tween is not None:
            self._tween.cancel()

        def step(e: float) -> None:
            self._px = sx + (tx - sx) * e
            self._pw = sw + (tw - sw) * e
            self._draw()

        if animate:
            self._tween = Tween(self, 240, step)
        else:
            self._px, self._pw = tx, tw
            self._draw()

    def _draw(self) -> None:
        self.delete("all")
        w, h = self._width, self._height
        _draw_rounded_rect(self, 1, 1, w - 1, h - 1, 10, fill=SURFACE, outline=BORDER, width=1)
        o_act = self._opt(self._value)
        _draw_rounded_rect(
            self, self._px + 1, 4, self._px + self._pw - 1, h - 4, 7,
            fill=o_act["dim"], outline=_blend_hex(o_act["dim"], o_act["accent"], 0.6), width=1,
        )
        for i, o in enumerate(self._opts):
            is_act = o["value"] == self._value
            col = o["accent"] if is_act else (TEXT if self._hover == i else MUTED)
            self.create_text(o["x"] + o["w"] / 2, h / 2, text=o["label"], fill=col, font=self._font)

    def _idx_at(self, x: float) -> Optional[int]:
        for i, o in enumerate(self._opts):
            if o["x"] <= x <= o["x"] + o["w"]:
                return i
        return None

    def _set_hover(self, idx: Optional[int]) -> None:
        if idx != self._hover:
            self._hover = idx
            self._draw()

    def _on_motion(self, e) -> None:
        self._set_hover(self._idx_at(e.x))

    def _on_click(self, e) -> None:
        idx = self._idx_at(e.x)
        if idx is not None:
            val = self._opts[idx]["value"]
            if val != self._value:
                self.set_value(val)
                self._command(val)


class Panel(tk.Canvas):
    """Zaokrąglony panel z opcjonalnym kobaltowym/kolorowym akcentem i płynnym hoverem."""

    def __init__(
        self,
        parent: tk.Widget,
        parent_bg: str = BG,
        fill: str = CARD,
        border: str = BORDER,
        radius: int = 14,
        pad: int = 14,
        auto_height: bool = True,
        accent: Optional[str] = None,
        accent_side: str = "top",
        hover: bool = False,
        height: Optional[int] = None,
    ) -> None:
        super().__init__(parent, bg=parent_bg, highlightthickness=0, bd=0, height=height or 20)
        self._fill = fill
        self._border = border
        self._radius = radius
        self._pad = pad
        self._auto_h = auto_height
        self._accent = accent
        self._accent_side = accent_side
        self._hover_on = hover
        self._hover_t = 0.0
        self._tween: Optional[Tween] = None
        self.inner = tk.Frame(self, bg=fill)
        self._win = self.create_window(pad, pad, window=self.inner, anchor="nw")
        self.bind("<Configure>", self._on_cfg)
        self.inner.bind("<Configure>", self._on_inner_cfg, add="+")
        if WP is not None and WP.enabled and parent_bg == BG:
            WP.register_canvas(self)
        if hover:
            self.bind("<Enter>", lambda _e: self._anim_hover(1.0))
            self.bind("<Leave>", lambda _e: self._anim_hover(0.0))

    def set_accent(self, color: Optional[str]) -> None:
        if self._accent == color:
            return
        self._accent = color
        self._redraw_bg(self.winfo_width(), self.winfo_height())

    def _anim_hover(self, target: float) -> None:
        if self._tween is not None:
            self._tween.cancel()
        start = self._hover_t

        def step(e: float) -> None:
            self._hover_t = start + (target - start) * e
            self._redraw_bg(self.winfo_width(), self.winfo_height())

        self._tween = Tween(self, 160, step)

    def _redraw_bg(self, w: int, h: int) -> None:
        self.delete("bg")
        if w < 4 or h < 4:
            return
        if WP is not None and WP.enabled and self.cget("bg") == BG:
            WP.draw_on_canvas(self, w, h)
        t = self._hover_t
        target_ol = self._accent if self._accent else BORDER_HOVER
        outline = _blend_hex(self._border, target_ol, 0.75 * t)
        _draw_rounded_rect(
            self, 1, 1, w - 1, h - 1, self._radius,
            fill=self._fill, outline=outline, width=1.0 + 0.5 * t, tags="bg",
        )
        if self._accent:
            if self._accent_side == "left":
                self.create_line(2.5, self._radius, 2.5, h - self._radius, fill=self._accent, width=3, capstyle="round", tags="bg")
            else:
                self.create_line(
                    self._radius + 2, 1.5, min(w - self._radius, self._radius + 70), 1.5,
                    fill=self._accent, width=2.2, capstyle="round", tags="bg",
                )
        self.tag_lower("bg")
        self.tag_lower("wp_bg")

    def _on_cfg(self, e) -> None:
        w, h = e.width, e.height
        self._redraw_bg(w, h)
        self.itemconfigure(self._win, width=max(1, w - 2 * self._pad))
        if not self._auto_h:
            self.itemconfigure(self._win, height=max(1, h - 2 * self._pad))

    def _on_inner_cfg(self, _e) -> None:
        if self._auto_h:
            need = self.inner.winfo_reqheight() + 2 * self._pad
            try:
                if int(float(self.cget("height"))) != need:
                    self.configure(height=need)
            except tk.TclError:
                pass


class Toast:
    """Wysuwane powiadomienie w prawym dolnym rogu (czarno-niebieskie)."""

    COLORS = {"ok": GREEN, "info": BLUE_ICE, "warn": AMBER, "err": RED}
    GLYPHS = {"ok": "check", "info": "info", "warn": "warn", "err": "warn"}

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.cv: Optional[tk.Canvas] = None
        self._hide_after: Optional[str] = None
        self._tween: Optional[Tween] = None

    def show(self, text: str, kind: str = "info", ms: int = 2600) -> None:
        self._destroy()
        color = self.COLORS.get(kind, BLUE_ICE)
        fnt = tkfont.Font(family=FONT_UI, size=9)
        w = min(540, fnt.measure(text) + 74)
        h = 48
        cv = tk.Canvas(self.root, width=w, height=h, bg=BG, highlightthickness=0, bd=0)
        _draw_rounded_rect(cv, 1, 1, w - 1, h - 1, 12, fill=CARD_HI, outline=_blend_hex(BORDER, color, 0.65), width=1.2)
        cv.create_oval(14, h / 2 - 12, 38, h / 2 + 12, fill=_blend_hex(CARD_HI, color, 0.22), outline="")
        cv.create_text(26, h / 2, text=icon(self.GLYPHS.get(kind, "info")), fill=color, font=icon_font(10))
        cv.create_text(48, h / 2, text=_shorten(text, 76), anchor="w", fill=TEXT, font=fnt)
        cv.bind("<Button-1>", lambda _e: self.hide())
        self.cv = cv
        start, end = 64, -36

        def step(e: float) -> None:
            if self.cv is cv:
                cv.place(relx=1.0, rely=1.0, x=-18, y=start + (end - start) * e, anchor="se")

        self._tween = Tween(cv, 320, step, ease=ease_out_back)
        try:
            self._hide_after = self.root.after(ms, self.hide)
        except tk.TclError:
            pass

    def hide(self) -> None:
        cv = self.cv
        if cv is None:
            return
        if self._hide_after is not None:
            try:
                self.root.after_cancel(self._hide_after)
            except tk.TclError:
                pass
            self._hide_after = None
        start, end = -36, 70

        def step(e: float) -> None:
            if self.cv is cv:
                cv.place(relx=1.0, rely=1.0, x=-18, y=start + (end - start) * e, anchor="se")

        self._tween = Tween(cv, 220, step, done=self._destroy, ease=ease_in_out)

    def _destroy(self) -> None:
        if self._tween is not None:
            self._tween.cancel()
            self._tween = None
        if self._hide_after is not None:
            try:
                self.root.after_cancel(self._hide_after)
            except tk.TclError:
                pass
            self._hide_after = None
        if self.cv is not None:
            try:
                self.cv.destroy()
            except tk.TclError:
                pass
            self.cv = None


class DeltaChartCanvas(tk.Canvas):
    """Wykres delty względem PB / średniej z animacją rysowania i interaktywnym kursorem."""

    def __init__(self, parent: tk.Widget, bg_col: str = SURFACE) -> None:
        super().__init__(parent, bg=bg_col, highlightthickness=0, bd=0)
        self._bg = bg_col
        self._ev: Optional[LapEvent] = None
        self._prog = 1.0
        self._tween: Optional[Tween] = None
        self._geom: Optional[dict] = None
        self.bind("<Configure>", lambda _e: self.redraw())
        self.bind("<Motion>", self._on_move)
        self.bind("<Leave>", lambda _e: self.delete("cross"))

    def set_event(self, ev: Optional[LapEvent], animate: bool = True) -> None:
        if self._tween is not None:
            self._tween.cancel()
            self._tween = None
        self._ev = ev
        if ev is not None and ev.ref_grid is not None and animate and ANIM["on"]:
            self._prog = 0.03

            def step(e: float) -> None:
                self._prog = max(0.03, e)
                self.redraw()

            self._tween = Tween(self, 680, step)
        else:
            self._prog = 1.0
            self.redraw()

    def redraw(self) -> None:
        self.delete("all")
        self._geom = None
        w = max(220, self.winfo_width())
        h = max(130, self.winfo_height())
        ev = self._ev
        if ev is None or ev.ref_grid is None:
            self.create_text(w / 2, h / 2 - 18, text=icon("chart"), fill=DIM, font=icon_font(26))
            self.create_text(
                w / 2, h / 2 + 18,
                text="Wykres delty pojawi się po pierwszym porównanym okrążeniu (lub po 'Test na sucho')",
                fill=MUTED, font=(FONT_UI, 9),
            )
            return

        ref = ev.ref_grid
        lap = ev.lap_grid
        d = ref.grid_dist
        lap_t = np.interp(d, lap.grid_dist, lap.grid_time)
        delta = lap_t - ref.grid_time
        lap_v = np.interp(d, lap.grid_dist, lap.grid_speed)
        ref_v = ref.grid_speed

        pad_l, pad_r, pad_t, pad_b = 52, 16, 22, 26
        plot_w = max(60, w - pad_l - pad_r)
        plot_h = max(40, h - pad_t - pad_b)

        max_abs = max(0.35, float(np.max(np.abs(delta))) * 1.18)
        y_zero = pad_t + plot_h / 2.0

        # Siatka
        for frac_y in (0.25, 0.75):
            yy = pad_t + plot_h * frac_y
            self.create_line(pad_l, yy, pad_l + plot_w, yy, fill="#111b2e", dash=(2, 4))
        for frac_x in (0.25, 0.5, 0.75):
            xx = pad_l + frac_x * plot_w
            self.create_line(xx, pad_t, xx, pad_t + plot_h, fill="#111b2e", dash=(2, 4))

        self.create_line(pad_l, y_zero, pad_l + plot_w, y_zero, fill=BORDER_HOVER, dash=(4, 4))
        self.create_text(pad_l - 8, pad_t + 6, text=f"+{max_abs:.2f}s", fill=RED, anchor="e", font=(FONT_MONO, 8))
        self.create_text(pad_l - 8, y_zero, text="0.00s", fill=MUTED, anchor="e", font=(FONT_MONO, 8))
        self.create_text(pad_l - 8, pad_t + plot_h - 6, text=f"-{max_abs:.2f}s", fill=GREEN, anchor="e", font=(FONT_MONO, 8))

        # Top 2 straty zakrętowe
        losses = sorted([x for x in ev.diffs if x.dt > 0.05], key=lambda x: x.dt, reverse=True)[:2]
        for idx_c, corner in enumerate(losses):
            cx = pad_l + (corner.apex_m / ref.track_len) * plot_w
            self.create_line(cx, pad_t, cx, pad_t + plot_h, fill=_blend_hex(self._bg, RED, 0.55), dash=(2, 4))
            lbl_y = pad_t + (8 if idx_c == 0 else 21)
            self.create_text(cx, lbl_y, text=corner.name, fill=AMBER, font=(FONT_UI, 8, "bold"))

        # Krzywa delty + wypełnienie
        n_total = len(d)
        n_lim = max(2, int(n_total * self._prog))
        step = max(1, n_total // 260)
        pts: List[Tuple[float, float, float]] = []
        for i in range(0, n_lim, step):
            x = pad_l + (d[i] / ref.track_len) * plot_w
            y = y_zero - (delta[i] / max_abs) * (plot_h / 2.0)
            y = max(pad_t, min(pad_t + plot_h, y))
            pts.append((x, y, float(delta[i])))

        if len(pts) >= 2:
            # Subtelne wypełnienie niebiesko-czerwone/zielone pod krzywą
            poly = [pts[0][0], y_zero]
            for px, py, _v in pts:
                poly.extend([px, py])
            poly.extend([pts[-1][0], y_zero])
            avg_v = float(np.mean([p[2] for p in pts]))
            fill_col = _blend_hex(self._bg, RED if avg_v > 0.03 else (GREEN if avg_v < -0.03 else BLUE), 0.14)
            self.create_polygon(poly, fill=fill_col, outline="")

            for i in range(len(pts) - 1):
                x1, y1, v1 = pts[i]
                x2, y2, v2 = pts[i + 1]
                col = RED if (v1 + v2) > 0.02 else (GREEN if (v1 + v2) < -0.02 else BLUE_ICE)
                self.create_line(x1, y1, x2, y2, fill=col, width=2.4)

            lx, ly, _lv = pts[-1]
            self.create_oval(lx - 4, ly - 4, lx + 4, ly + 4, fill=BLUE_ICE, outline=self._bg, width=1.5)

        for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
            x = pad_l + frac * plot_w
            anc = "w" if frac == 0.0 else ("e" if frac == 1.0 else "center")
            self.create_text(x, h - 10, text=f"{int(frac * ref.track_len)} m", fill=DIM, anchor=anc, font=(FONT_MONO, 8))

        self._geom = {
            "pad_l": pad_l, "plot_w": plot_w, "pad_t": pad_t, "plot_h": plot_h,
            "y_zero": y_zero, "max_abs": max_abs, "d": d, "delta": delta,
            "lap_v": lap_v, "ref_v": ref_v, "track_len": ref.track_len, "w": w, "h": h,
        }

    def _on_move(self, e) -> None:
        self.delete("cross")
        if self._geom is None or self._prog < 0.99:
            return
        g = self._geom
        mx = e.x
        if mx < g["pad_l"] or mx > g["pad_l"] + g["plot_w"]:
            return
        dist_m = ((mx - g["pad_l"]) / g["plot_w"]) * g["track_len"]
        idx = int(np.searchsorted(g["d"], dist_m))
        idx = max(0, min(len(g["d"]) - 1, idx))
        dv = float(g["delta"][idx])
        va = float(g["lap_v"][idx])
        vb = float(g["ref_v"][idx])
        yy = g["y_zero"] - (dv / g["max_abs"]) * (g["plot_h"] / 2.0)
        yy = max(g["pad_t"], min(g["pad_t"] + g["plot_h"], yy))

        col = RED if dv > 0.02 else (GREEN if dv < -0.02 else BLUE_ICE)
        self.create_line(mx, g["pad_t"], mx, g["pad_t"] + g["plot_h"], fill=BLUE_BRIGHT, dash=(3, 3), tags="cross")
        self.create_oval(mx - 6, yy - 6, mx + 6, yy + 6, fill=_blend_hex(self._bg, col, 0.3), outline="", tags="cross")
        self.create_oval(mx - 3.5, yy - 3.5, mx + 3.5, yy + 3.5, fill=col, outline=self._bg, width=1, tags="cross")

        tw, th = 190, 62
        tx = mx + 14 if mx + 14 + tw < g["w"] - 6 else mx - 14 - tw
        ty = max(g["pad_t"] + 4, min(e.y - th / 2, g["pad_t"] + g["plot_h"] - th - 4))
        _draw_rounded_rect(self, tx, ty, tx + tw, ty + th, 9, fill=CARD_HI, outline=BLUE_BORDER, width=1.2, tags="cross")
        sign = "+" if dv >= 0 else "-"
        self.create_text(tx + 10, ty + 15, text=f"{g['d'][idx]:.0f} m", anchor="w", fill=TEXT, font=(FONT_DISPLAY, 10), tags="cross")
        self.create_text(tx + tw - 10, ty + 15, text=f"Δ {sign}{abs(dv):.2f}s", anchor="e", fill=col, font=(FONT_DISPLAY, 10), tags="cross")
        self.create_line(tx + 10, ty + 28, tx + tw - 10, ty + 28, fill=BORDER, tags="cross")
        self.create_text(tx + 10, ty + 44, text=f"V: {va:.0f} km/h", anchor="w", fill=BLUE_ICE, font=(FONT_UI, 8, "bold"), tags="cross")
        self.create_text(tx + tw - 10, ty + 44, text=f"Ref: {vb:.0f} km/h", anchor="e", fill=MUTED, font=(FONT_UI, 8), tags="cross")


class LiveTyreMapCanvas(tk.Canvas):
    """Widok auta z góry (czarno-niebieski) z temperaturą, ciśnieniem i zużyciem 4 opon."""

    STOPS = [(45.0, BLUE), (68.0, BLUE_ICE), (82.0, GREEN), (96.0, AMBER), (110.0, RED)]

    def __init__(self, parent: tk.Widget, bg_col: str = CARD) -> None:
        super().__init__(parent, bg=bg_col, highlightthickness=0, bd=0)
        self._bg = bg_col
        self._press = [0.0, 0.0, 0.0, 0.0]
        self._temps = [0.0, 0.0, 0.0, 0.0]
        self._wear = [100.0, 100.0, 100.0, 100.0]
        self._has_data = False
        self.bind("<Configure>", lambda _e: self._draw())

    @classmethod
    def temp_color(cls, temp: float) -> str:
        if not math.isfinite(temp) or temp <= 0:
            return DIM
        st = cls.STOPS
        if temp <= st[0][0]:
            return st[0][1]
        for (t1, c1), (t2, c2) in zip(st, st[1:]):
            if temp <= t2:
                return _blend_hex(c1, c2, (temp - t1) / (t2 - t1))
        return st[-1][1]

    def update_values(self, pressures: List[float], temps: List[float], wear: List[float]) -> None:
        self._press = list(pressures)
        self._temps = list(temps)
        self._wear = list(wear)
        self._has_data = any(p > 50 for p in pressures)
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        w = max(360, self.winfo_width())
        h = max(320, self.winfo_height())
        self.create_text(6, 10, text="MAPA OPON NA ŻYWO", anchor="w", fill=BLUE_BRIGHT, font=(FONT_UI, 8, "bold"))
        self.create_text(6, 26, text="Kolor opony = temperatura  •  Kolor ciśnienia = ostrzeżenie (≥174 / ≥177 kPa)", anchor="w", fill=DIM, font=(FONT_UI, 8))

        cx = w / 2.0
        bh = min(280.0, h - 130.0)
        bw = 96.0
        cy = 50 + (h - 95) / 2.0
        top, bot = cy - bh / 2, cy + bh / 2

        self.create_text(cx, top - 16, text="▲  PRZÓD", fill=BLUE_BRIGHT, font=(FONT_UI, 8, "bold"))
        _draw_rounded_rect(self, cx - bw / 2, top, cx + bw / 2, bot, 40, fill="#111b2e", outline=BLUE_BORDER, width=1.4)
        _draw_rounded_rect(self, cx - 22, cy - bh * 0.18, cx + 22, cy + bh * 0.12, 14, fill="#192845", outline="")
        self.create_line(cx - bw / 2 + 12, top + 24, cx + bw / 2 - 12, top + 24, fill=BLUE_BORDER, width=3, capstyle="round")
        self.create_line(cx - bw / 2 + 10, bot - 18, cx + bw / 2 - 10, bot - 18, fill=BLUE_BORDER, width=4, capstyle="round")

        tw, th = 28.0, 62.0
        ys = (top + bh * 0.2, top + bh * 0.2, bot - bh * 0.2, bot - bh * 0.2)
        names = ("FL  Lewy przód", "FR  Prawy przód", "RL  Lewy tył", "RR  Prawy tył")

        for k in range(4):
            left = k in (0, 2)
            tx = cx - bw / 2 - tw + 5 if left else cx + bw / 2 - 5
            ty = ys[k] - th / 2
            temp = self._temps[k]
            pres = self._press[k]
            wear = self._wear[k]
            col = self.temp_color(temp) if self._has_data else "#1d2b45"
            if self._has_data:
                _draw_rounded_rect(self, tx - 5, ty - 5, tx + tw + 5, ty + th + 5, 12, fill=_blend_hex(self._bg, col, 0.16), outline="")
            _draw_rounded_rect(self, tx, ty, tx + tw, ty + th, 9, fill=col, outline=_blend_hex(col, "#ffffff", 0.25))
            for gy in (0.3, 0.5, 0.7):
                self.create_line(tx + 6, ty + th * gy, tx + tw - 6, ty + th * gy, fill=_blend_hex(col, "#000000", 0.28), width=1)

            lx = tx - 16 if left else tx + tw + 16
            anc = "e" if left else "w"
            ly = ys[k] - 32
            self.create_text(lx, ly, text=names[k], anchor=anc, fill=MUTED, font=(FONT_UI, 8, "bold"))
            if not self._has_data:
                self.create_text(lx, ly + 22, text="—", anchor=anc, fill=DIM, font=(FONT_DISPLAY, 16))
                continue
            p_col = RED if pres >= 177.0 else (AMBER if pres >= 174.0 else TEXT)
            self.create_text(lx, ly + 22, text=f"{pres:.1f} kPa", anchor=anc, fill=p_col, font=(FONT_DISPLAY, 16))
            self.create_text(lx, ly + 43, text=f"{temp:.0f} °C", anchor=anc, fill=col, font=(FONT_UI, 9, "bold"))
            self.create_text(lx, ly + 60, text=f"bieżnik: {wear:.1f}%", anchor=anc, fill=MUTED, font=(FONT_UI, 8))

        # Legenda temperatur
        lw = min(250.0, w - 40)
        lx0 = cx - lw / 2
        ly0 = h - 26
        steps = 36
        for i in range(steps):
            tt = 45 + (110 - 45) * i / (steps - 1)
            xa = lx0 + lw * i / steps
            self.create_rectangle(xa, ly0, xa + lw / steps + 1, ly0 + 6, fill=self.temp_color(tt), outline="")
        self.create_text(lx0, ly0 + 16, text="zimne", anchor="w", fill=DIM, font=(FONT_UI, 8))
        self.create_text(cx, ly0 + 16, text="optymalne", fill=DIM, font=(FONT_UI, 8))
        self.create_text(lx0 + lw, ly0 + 16, text="gorące", anchor="e", fill=DIM, font=(FONT_UI, 8))


# =====================================================================
#  Struktury danych (100% zgodne z oryginałem)
# =====================================================================
@dataclass
class LiveState:
    connected: bool = False
    track: str = ""
    car: str = ""
    track_len: float = 0.0
    lap_num: int = 0
    speed_kmh: float = 0.0
    gear: int = 0
    throttle: float = 0.0
    brake: float = 0.0
    dist: float = 0.0
    live_delta: Optional[float] = None
    in_pits: bool = False
    pressures: List[float] = field(default_factory=lambda: [0.0, 0.0, 0.0, 0.0])
    temps: List[float] = field(default_factory=lambda: [0.0, 0.0, 0.0, 0.0])
    wear: List[float] = field(default_factory=lambda: [100.0, 100.0, 100.0, 100.0])
    fuel_left: float = 0.0
    water_c: float = 0.0
    oil_c: float = 0.0
    pb_time: Optional[float] = None
    session_type: int = 0
    place: int = 0
    num_vehicles: int = 0
    gap_ahead: Optional[float] = None
    gap_behind: Optional[float] = None
    race_avg_count: int = 0
    race_avg_time: Optional[float] = None
    race_spread: Optional[float] = None
    avg_fuel_per_lap: Optional[float] = None


def build_average_lap_grid(grids: List[LapGrid]) -> Optional[LapGrid]:
    """Buduje uśredniony profil okrążenia z listy ostatnich (maks. 5) ukończonych okrążeń."""
    if not grids:
        return None
    base = grids[-1]
    d = base.grid_dist
    times = [np.interp(d, g.grid_dist, g.grid_time) for g in grids]
    speeds = [np.interp(d, g.grid_dist, g.grid_speed) for g in grids]
    throttles = [np.interp(d, g.grid_dist, g.grid_throttle) for g in grids]
    brakes = [np.interp(d, g.grid_dist, g.grid_brake) for g in grids]
    avg_lt = float(np.mean([g.lap_time for g in grids]))
    return LapGrid(
        track=base.track,
        car=base.car,
        lap_time=avg_lt,
        track_len=base.track_len,
        grid_dist=d.copy(),
        grid_time=np.mean(times, axis=0),
        grid_speed=np.mean(speeds, axis=0),
        grid_throttle=np.mean(throttles, axis=0),
        grid_brake=np.mean(brakes, axis=0),
    )


@dataclass
class LapEvent:
    lap_num: int
    lap_grid: LapGrid
    ref_grid: Optional[LapGrid]
    is_new_pb: bool
    diffs: List[CornerDiff]
    pressures: List[float]
    temps: List[float]
    wear: List[float]
    fuel_used: Optional[float]
    fuel_left: float
    water_c: float
    oil_c: float
    speech: str
    is_official: bool = True
    ref_label: str = "PB"
    race_mode: bool = False
    race_avg_count: int = 0
    race_avg_time: Optional[float] = None
    race_spread: Optional[float] = None


# =====================================================================
#  Główna aplikacja Deltamaxx 2.0
# =====================================================================
TABS = [
    ("cockpit", "speed", "Kokpit Live"),
    ("corners", "flag", "Zakręty"),
    ("tyres", "thermo", "Opony i paliwo"),
    ("session", "history", "Sesja i narzędzia"),
]


class LiveCoachGUI:
    def __init__(self, root: tk.Tk, voice_on: bool = True, rate: int = 1, show_intro: bool = True):
        _init_windows_app_id()
        _init_fonts(root)
        ANIM["on"] = bool(show_intro)

        self.root = root
        self.root.title("Deltamaxx 2.0 — LMU Live Coach")
        self.root.geometry("1180x800")
        self.root.minsize(980, 680)
        self.root.configure(bg=BG)

        res_dir = pathlib.Path(getattr(sys, "_MEIPASS", SCRIPT_DIR))
        ico_file = res_dir / "deltamaxx.ico"
        if not ico_file.exists():
            ico_file = SCRIPT_DIR / "deltamaxx.ico"
        if ico_file.exists():
            try:
                self.root.iconbitmap(str(ico_file))
            except Exception:
                pass

        self.voice_enabled = voice_on
        self.speaker = PolishSpeaker(enabled=voice_on, rate=rate)

        self._stop_event = threading.Event()
        self._reload_pb_flag = threading.Event()
        self._state_lock = threading.Lock()
        self._live = LiveState()
        self._lap_queue: queue.Queue[LapEvent] = queue.Queue()
        self._status_queue: queue.Queue[str] = queue.Queue()
        self._last_lap_event: Optional[LapEvent] = None
        self._lap_history: List[str] = []
        self._session_laps: List[LapEvent] = []
        self._unsaved_laps: bool = False
        self._smoke_mode: bool = False
        self._mode_setting: str = "auto"  # "auto" | "qual" | "race"
        self._detected_race: bool = False
        self._demo_race_overlay: Optional[Tuple[int, int, float, float]] = None

        self._intro_overlay: Optional[tk.Canvas] = None
        self._intro_tween: Optional[Tween] = None
        self._page: Optional[str] = None
        self._page_tween: Optional[Tween] = None
        self._closing = False

        global WP
        wp_file = res_dir / "bg_wallpaper.png"
        if not wp_file.exists():
            wp_file = SCRIPT_DIR / "bg_wallpaper.png"
        WP = WallpaperManager(self.root, wp_file, darkness=0.52, tint_hex=BG)
        self.wp = WP

        self.toast = Toast(self.root)
        self._build_ui()
        self._show_page("cockpit", animate=False)
        self._bind_shortcuts()

        self._worker_thread = threading.Thread(target=self._telemetry_loop, daemon=True)
        self._worker_thread.start()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(100, self._ui_tick)
        if show_intro:
            self._start_intro_overlay()

    def _bind_shortcuts(self) -> None:
        for i, (key, *_rest) in enumerate(TABS, start=1):
            self.root.bind_all(f"<Control-Key-{i}>", lambda _e, k=key: self._show_page(k))

    # ------------------------------------------------------------------
    #  Budowa interfejsu
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        # 1. Górny pasek dowodzenia (Obsidian & Cobalt Blue)
        topbar = tk.Frame(self.root, bg=TOPBAR)
        topbar.pack(fill=tk.X)
        tk.Frame(self.root, bg=BORDER, height=1).pack(fill=tk.X)

        tb_row1 = tk.Frame(topbar, bg=TOPBAR)
        tb_row1.pack(fill=tk.X, padx=18, pady=(12, 8))

        # Logo Δ DELTAMAXX
        logo = tk.Canvas(tb_row1, width=215, height=40, bg=TOPBAR, highlightthickness=0, bd=0)
        logo.pack(side=tk.LEFT)
        _draw_rounded_rect(logo, 1, 2, 37, 38, 10, fill=BLUE_DIM, outline=BLUE_BORDER, width=1.2)
        logo.create_text(19, 20, text="Δ", fill=BLUE_ICE, font=(FONT_DISPLAY, 18))
        logo.create_text(48, 13, text="DELTAMAXX", anchor="w", fill=TEXT, font=(FONT_DISPLAY, 14))
        logo.create_text(48, 30, text="LMU LIVE COACH  •  2.0", anchor="w", fill=BLUE_BRIGHT, font=(FONT_UI, 7, "bold"))

        # Zakładki poziome na środku
        self.tab_bar = TopTabBar(tb_row1, TABS, "cockpit", self._show_page, parent_bg=TOPBAR, height=40)
        self.tab_bar.pack(side=tk.LEFT, padx=(16, 12))

        # Prawa strona: status połączenia + głos + szybki test
        right_top = tk.Frame(tb_row1, bg=TOPBAR)
        right_top.pack(side=tk.RIGHT)

        self.btn_voice = BlueButton(
            right_top,
            text="Głos: WŁ" if self.voice_enabled else "Głos: WYŁ",
            command=self._toggle_voice,
            bg_fill=BLUE_DIM if self.voice_enabled else BTN_BG,
            fg=BLUE_ICE if self.voice_enabled else MUTED,
            border=BLUE_BORDER if self.voice_enabled else BORDER,
            parent_bg=TOPBAR,
            icon_name="volume" if self.voice_enabled else "mute",
            height=34,
            min_width_texts=("Głos: WŁ", "Głos: WYŁ"),
        )
        self.btn_voice.pack(side=tk.RIGHT, padx=(8, 0))

        self.btn_test = BlueButton(
            right_top,
            text="Test na sucho",
            command=self._run_demo_lap,
            bg_fill=BTN_BG,
            fg=BLUE_BRIGHT,
            border=BORDER,
            parent_bg=TOPBAR,
            icon_name="play",
            height=34,
        )
        self.btn_test.pack(side=tk.RIGHT, padx=(8, 0))

        self.lbl_conn = StatusPill(right_top, parent_bg=TOPBAR)
        self.lbl_conn.pack(side=tk.RIGHT, padx=(6, 0))

        # Drugi wiersz paska: aktywny tor / auto / PB + szybki przełącznik trybu
        tb_row2 = tk.Frame(topbar, bg=TOPBAR)
        tb_row2.pack(fill=tk.X, padx=18, pady=(0, 10))
        self.lbl_session = tk.Label(
            tb_row2, text="Tor: —   •   Auto: —   •   PB: —", fg=MUTED, bg=TOPBAR,
            font=(FONT_UI, 9, "bold"), anchor="w",
        )
        self.lbl_session.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.lbl_mode_hint = tk.Label(tb_row2, text="TRYB:", fg=DIM, bg=TOPBAR, font=(FONT_UI, 8, "bold"))
        self.lbl_mode_hint.pack(side=tk.LEFT, padx=(8, 6))
        self.seg_mode = ModeSegmented(
            tb_row2,
            [
                ("auto", "AUTO", BLUE_ICE, BLUE_DIM),
                ("qual", "Qual / PB", BLUE_BRIGHT, BLUE_DIM),
                ("race", "Wyścig", AMBER, AMBER_DIM),
            ],
            "auto",
            self._set_mode,
            parent_bg=TOPBAR,
            height=28,
        )
        self.seg_mode.pack(side=tk.RIGHT)

        # 2. Stopka na samym dole
        footer_bar = tk.Frame(self.root, bg=TOPBAR)
        footer_bar.pack(fill=tk.X, side=tk.BOTTOM)
        tk.Frame(footer_bar, bg=BORDER, height=1).pack(fill=tk.X, side=tk.TOP)
        ft_in = tk.Frame(footer_bar, bg=TOPBAR)
        ft_in.pack(fill=tk.X, padx=18, pady=6)
        self.lbl_footer = tk.Label(
            ft_in, text="Gotowy. Uruchom LMU i wyjedź na tor lub kliknij 'Test na sucho'.",
            fg=MUTED, bg=TOPBAR, font=(FONT_UI, 8), anchor="w",
        )
        self.lbl_footer.pack(side=tk.LEFT, fill=tk.X, expand=True)
        tk.Label(ft_in, text="Ctrl+1…4 zakładki  •  LMU Shared Memory", fg=DIM, bg=TOPBAR, font=(FONT_UI, 8)).pack(side=tk.RIGHT)

        # 3. Obszar zakładek
        if self.wp.enabled:
            self.wp.attach_frame(self.root)
        self.content = tk.Frame(self.root, bg=BG)
        self.content.pack(fill=tk.BOTH, expand=True, padx=16, pady=12)
        if self.wp.enabled:
            self.wp.attach_frame(self.content)

        self.pages: Dict[str, tk.Frame] = {}
        builders = {
            "cockpit": self._build_tab_cockpit,
            "corners": self._build_tab_corners,
            "tyres": self._build_tab_tyres,
            "session": self._build_tab_session,
        }
        for key, *_rest in TABS:
            f = tk.Frame(self.content, bg=BG)
            if self.wp.enabled:
                self.wp.attach_frame(f)
            self.pages[key] = f
            builders[key](f)

    # --- Zakładka 1: Kokpit Live ---
    def _build_tab_cockpit(self, p: tk.Frame) -> None:
        # Pasek telemetrii na żywo
        live_panel = Panel(p, accent=BLUE, pad=12)
        live_panel.pack(fill=tk.X, pady=(0, 10))
        lb = live_panel.inner

        self.lbl_live_delta = tk.Label(lb, text="DELTA: —", fg=BLUE_ICE, bg=CARD, font=(FONT_DISPLAY, 18), width=20, anchor="w")
        self.lbl_live_delta.pack(side=tk.LEFT, padx=(4, 12))

        self.lbl_live_spd = tk.Label(lb, text="0 km/h   •   N   •   Okr. 0   •   0 m", fg=TEXT, bg=CARD, font=(FONT_MONO, 11, "bold"))
        self.lbl_live_spd.pack(side=tk.LEFT, padx=6)

        self.lbl_race_gap = tk.Label(lb, text="", fg=AMBER, bg=CARD, font=(FONT_MONO, 10, "bold"))
        self.lbl_race_gap.pack(side=tk.LEFT, padx=12)

        self.canvas_pedals = tk.Canvas(lb, width=230, height=24, bg=CARD, highlightthickness=0)
        self.canvas_pedals.pack(side=tk.RIGHT, padx=(8, 2))
        self._draw_pedals(0.0, 0.0)

        # Środek: lewa kolumna (ostatnie okrążenie + wykres), prawa kolumna (top zakręty)
        mid = tk.Frame(p, bg=BG)
        mid.pack(fill=tk.BOTH, expand=True)
        mid.grid_columnconfigure(0, weight=13, uniform="ck")
        mid.grid_columnconfigure(1, weight=8, uniform="ck")
        mid.grid_rowconfigure(0, weight=1)
        if self.wp.enabled:
            self.wp.attach_frame(mid)

        left_col = tk.Frame(mid, bg=BG)
        left_col.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        if self.wp.enabled:
            self.wp.attach_frame(left_col)

        # Karta ostatniego okrążenia
        lap_panel = Panel(left_col, accent=BLUE_ICE, pad=14, hover=True)
        lap_panel.pack(fill=tk.X, pady=(0, 10))
        lc = lap_panel.inner
        self.lbl_lap_title = tk.Label(lc, text="OSTATNIE OKRĄŻENIE", fg=BLUE_BRIGHT, bg=CARD, font=(FONT_UI, 8, "bold"))
        self.lbl_lap_title.pack(anchor="w")

        row_lap = tk.Frame(lc, bg=CARD)
        row_lap.pack(fill=tk.X, pady=(4, 4))
        self.lbl_lap_time = tk.Label(row_lap, text="--:--.---", fg=TEXT, bg=CARD, font=(FONT_DISPLAY, 30))
        self.lbl_lap_time.pack(side=tk.LEFT)
        self.lbl_lap_delta = tk.Label(row_lap, text="", fg=MUTED, bg=CARD, font=(FONT_DISPLAY, 16))
        self.lbl_lap_delta.pack(side=tk.LEFT, padx=18)

        self.lbl_history = tk.Label(lc, text="Historia: brak ukończonych okrążeń", fg=MUTED, bg=CARD, font=(FONT_MONO, 9), anchor="w")
        self.lbl_history.pack(fill=tk.X)

        # Wykres delty
        chart_panel = Panel(left_col, auto_height=False, pad=12)
        chart_panel.pack(fill=tk.BOTH, expand=True)
        self.lbl_chart_title = tk.Label(
            chart_panel.inner,
            text="WYKRES STRATY / ZYSKU WZGLĘDEM PB  (zielone = szybciej, czerwone = wolniej)",
            fg=MUTED, bg=CARD, font=(FONT_UI, 8, "bold"), anchor="w",
        )
        self.lbl_chart_title.pack(fill=tk.X, pady=(0, 6))
        self.chart_cockpit = DeltaChartCanvas(chart_panel.inner, bg_col=SURFACE)
        self.chart_cockpit.pack(fill=tk.BOTH, expand=True)

        # Prawa kolumna: Top zakręty
        right_panel = Panel(mid, auto_height=False, pad=14)
        right_panel.grid(row=0, column=1, sticky="nsew")
        rc_hdr = tk.Frame(right_panel.inner, bg=CARD)
        rc_hdr.pack(fill=tk.X, pady=(0, 8))
        tk.Label(rc_hdr, text="GDZIE UCIEKŁ CZAS", fg=BLUE_BRIGHT, bg=CARD, font=(FONT_UI, 8, "bold")).pack(side=tk.LEFT)
        lnk = tk.Label(rc_hdr, text="Wszystkie zakręty ›", fg=BLUE_ICE, bg=CARD, font=(FONT_UI, 8, "bold"), cursor="hand2")
        lnk.pack(side=tk.RIGHT)
        lnk.bind("<Button-1>", lambda _e: self._show_page("corners"))

        self.corners_frame = tk.Frame(right_panel.inner, bg=CARD)
        self.corners_frame.pack(fill=tk.BOTH, expand=True)
        self._render_empty_corners()

        # Dolny kompaktowy pasek opon + paliwa (zawsze widoczny w kokpicie!)
        bot = tk.Frame(p, bg=BG)
        bot.pack(fill=tk.X, pady=(10, 0))
        if self.wp.enabled:
            self.wp.attach_frame(bot)
        self.tyre_labels: List[Tuple[tk.Label, tk.Label]] = []
        self.tyre_cards: List[Panel] = []
        for idx_t, name in enumerate(["FL  Lewy przód", "FR  Prawy przód", "RL  Lewy tył", "RR  Prawy tył"]):
            bot.grid_columnconfigure(idx_t, weight=1, uniform="tbot")
            card = Panel(bot, accent=BORDER, pad=10, hover=True)
            card.grid(row=0, column=idx_t, sticky="nsew", padx=(0 if idx_t == 0 else 8, 0))
            f = card.inner
            tk.Label(f, text=name, fg=MUTED, bg=CARD, font=(FONT_UI, 8, "bold")).pack(anchor="w")
            lbl_p = tk.Label(f, text="— kPa", fg=TEXT, bg=CARD, font=(FONT_DISPLAY, 14))
            lbl_p.pack(anchor="w", pady=(2, 0))
            lbl_tw = tk.Label(f, text="— °C  •  — %", fg=MUTED, bg=CARD, font=(FONT_MONO, 8))
            lbl_tw.pack(anchor="w")
            self.tyre_labels.append((lbl_p, lbl_tw))
            self.tyre_cards.append(card)

        bot.grid_columnconfigure(4, weight=2, uniform="tbot")
        self.fuel_card = Panel(bot, accent=BLUE, pad=10, hover=True)
        self.fuel_card.grid(row=0, column=4, sticky="nsew", padx=(8, 0))
        fb = self.fuel_card.inner
        tk.Label(fb, text="PALIWO I SILNIK", fg=BLUE_BRIGHT, bg=CARD, font=(FONT_UI, 8, "bold")).pack(anchor="w")
        self.lbl_fuel = tk.Label(fb, text="— L", fg=TEXT, bg=CARD, font=(FONT_DISPLAY, 13), anchor="w")
        self.lbl_fuel.pack(fill=tk.X, pady=(2, 0))
        self.lbl_engine = tk.Label(fb, text="Woda: — °C   •   Olej: — °C", fg=MUTED, bg=CARD, font=(FONT_MONO, 8), anchor="w")
        self.lbl_engine.pack(fill=tk.X)

    # --- Zakładka 2: Zakręty (rozszerzona analiza) ---
    def _build_tab_corners(self, p: tk.Frame) -> None:
        self.lbl_corners_tab_sub = tk.Label(
            p, text="Pełna analiza zakrętów z ostatniego porównanego okrążenia",
            fg=MUTED, bg=BG, font=(FONT_UI, 9), anchor="w",
        )
        self.lbl_corners_tab_sub.pack(fill=tk.X, pady=(0, 10))

        # Górny szeroki wykres
        cp = Panel(p, auto_height=False, height=230, pad=12, accent=BLUE)
        cp.pack(fill=tk.X, pady=(0, 12))
        self.chart_corners = DeltaChartCanvas(cp.inner, bg_col=SURFACE)
        self.chart_corners.pack(fill=tk.BOTH, expand=True)

        # Lista wszystkich kart zakrętów
        wrap = tk.Frame(p, bg=BG)
        wrap.pack(fill=tk.BOTH, expand=True)
        self.corners_full_canvas = tk.Canvas(wrap, bg=BG, highlightthickness=0, bd=0)
        self.corners_full_inner = tk.Frame(self.corners_full_canvas, bg=BG)
        self._cf_win = self.corners_full_canvas.create_window(0, 0, window=self.corners_full_inner, anchor="nw")
        self.corners_full_canvas.pack(fill=tk.BOTH, expand=True)
        self.corners_full_inner.bind("<Configure>", lambda _e: self.corners_full_canvas.configure(scrollregion=self.corners_full_canvas.bbox("all")))
        self.corners_full_canvas.bind("<Configure>", lambda e: self.corners_full_canvas.itemconfigure(self._cf_win, width=e.width))
        self.corners_full_canvas.bind("<Enter>", lambda _e: self.corners_full_canvas.bind_all("<MouseWheel>", self._on_corners_wheel))
        self.corners_full_canvas.bind("<Leave>", lambda _e: self.corners_full_canvas.unbind_all("<MouseWheel>"))

        self._render_full_corners([])

    def _on_corners_wheel(self, e) -> None:
        if self.corners_full_inner.winfo_reqheight() > self.corners_full_canvas.winfo_height():
            self.corners_full_canvas.yview_scroll(int(-e.delta / 120), "units")

    # --- Zakładka 3: Opony i paliwo ---
    def _build_tab_tyres(self, p: tk.Frame) -> None:
        p.grid_columnconfigure(0, weight=6, uniform="ty2")
        p.grid_columnconfigure(1, weight=5, uniform="ty2")
        p.grid_rowconfigure(0, weight=1)

        mp = Panel(p, auto_height=False, pad=18, accent=BLUE)
        mp.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        self.tyre_map = LiveTyreMapCanvas(mp.inner, bg_col=CARD)
        self.tyre_map.pack(fill=tk.BOTH, expand=True)

        right = tk.Frame(p, bg=BG)
        right.grid(row=0, column=1, sticky="nsew")
        if self.wp.enabled:
            self.wp.attach_frame(right)

        # Karta paliwa
        fp = Panel(right, pad=18, accent=BLUE_ICE, hover=True)
        fp.pack(fill=tk.X, pady=(0, 12))
        tk.Label(fp.inner, text="PALIWO I ZASIĘG", fg=BLUE_BRIGHT, bg=CARD, font=(FONT_UI, 8, "bold")).pack(anchor="w")
        self.lbl_tab_fuel_big = tk.Label(fp.inner, text="— L", fg=TEXT, bg=CARD, font=(FONT_DISPLAY, 28))
        self.lbl_tab_fuel_big.pack(anchor="w", pady=(6, 0))
        self.lbl_tab_fuel_sub = tk.Label(fp.inner, text="Spalanie na okrążenie pojawi się po przejechaniu okrążenia", fg=MUTED, bg=CARD, font=(FONT_UI, 9))
        self.lbl_tab_fuel_sub.pack(anchor="w", pady=(4, 0))

        # Karta silnika
        ep = Panel(right, pad=18, accent=BLUE, hover=True)
        ep.pack(fill=tk.X, pady=(0, 12))
        tk.Label(ep.inner, text="TEMPERATURY SILNIKA", fg=BLUE_BRIGHT, bg=CARD, font=(FONT_UI, 8, "bold")).pack(anchor="w")
        erow = tk.Frame(ep.inner, bg=CARD)
        erow.pack(fill=tk.X, pady=(8, 0))
        erow.grid_columnconfigure(0, weight=1, uniform="eng")
        erow.grid_columnconfigure(1, weight=1, uniform="eng")

        w_box = tk.Frame(erow, bg=SURFACE, padx=14, pady=12)
        w_box.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        tk.Label(w_box, text="WODA", fg=MUTED, bg=SURFACE, font=(FONT_UI, 8, "bold")).pack(anchor="w")
        self.lbl_tab_water = tk.Label(w_box, text="— °C", fg=BLUE_ICE, bg=SURFACE, font=(FONT_DISPLAY, 20))
        self.lbl_tab_water.pack(anchor="w", pady=(2, 0))

        o_box = tk.Frame(erow, bg=SURFACE, padx=14, pady=12)
        o_box.grid(row=0, column=1, sticky="ew", padx=(6, 0))
        tk.Label(o_box, text="OLEJ", fg=MUTED, bg=SURFACE, font=(FONT_UI, 8, "bold")).pack(anchor="w")
        self.lbl_tab_oil = tk.Label(o_box, text="— °C", fg=BLUE_BRIGHT, bg=SURFACE, font=(FONT_DISPLAY, 20))
        self.lbl_tab_oil.pack(anchor="w", pady=(2, 0))

        # Wskazówki progowe
        hp = Panel(right, pad=16, fill=SURFACE)
        hp.pack(fill=tk.X)
        tk.Label(hp.inner, text="PROGI ALERTOWE DELTAMAXX", fg=MUTED, bg=SURFACE, font=(FONT_UI, 8, "bold")).pack(anchor="w", pady=(0, 6))
        for txt, col in (
            ("Ciśnienie opon:  ≥ 174 kPa ostrzeżenie (amber),  ≥ 177 kPa przegrzane (red)", AMBER),
            ("Paliwo:  < 3.5 okr. ostrzeżenie,  < 1.8 okr. alarm pit-stopu", BLUE_ICE),
            ("Silnik:  Woda ≥ 102 °C lub Olej ≥ 110 °C = alarm przegrzania", RED),
        ):
            r = tk.Frame(hp.inner, bg=SURFACE)
            r.pack(fill=tk.X, pady=2)
            tk.Label(r, text="●", fg=col, bg=SURFACE, font=(FONT_UI, 8)).pack(side=tk.LEFT, padx=(0, 8))
            tk.Label(r, text=txt, fg=MUTED, bg=SURFACE, font=(FONT_UI, 8), anchor="w").pack(side=tk.LEFT)

    # --- Zakładka 4: Sesja i narzędzia ---
    def _build_tab_session(self, p: tk.Frame) -> None:
        # Pasek narzędzi
        tools = Panel(p, pad=18, accent=BLUE)
        tools.pack(fill=tk.X, pady=(0, 12))
        tk.Label(tools.inner, text="NARZĘDZIA SESJI I REKORDY PB", fg=BLUE_BRIGHT, bg=CARD, font=(FONT_UI, 8, "bold")).pack(anchor="w", pady=(0, 10))
        brow = tk.Frame(tools.inner, bg=CARD)
        brow.pack(fill=tk.X)

        self.btn_import = BlueButton(
            brow, "Importuj PB z LMU", self._run_import_async,
            bg_fill=BLUE_DIM, fg=BLUE_ICE, border=BLUE_BORDER, parent_bg=CARD, icon_name="refresh",
            min_width_texts=("Importuję...",),
        )
        self.btn_import.pack(side=tk.LEFT, padx=(0, 8))

        self.btn_save = BlueButton(
            brow, "Zapisz podsumowanie (.md)", self._save_summary_now,
            bg_fill=GREEN_DIM, fg=GREEN, border=GREEN_BORDER, parent_bg=CARD, icon_name="save",
        )
        self.btn_save.pack(side=tk.LEFT, padx=(0, 8))

        BlueButton(
            brow, "Otwórz folder podsumowań", self._open_summaries_dir,
            bg_fill=BTN_BG, fg=TEXT, border=BORDER, parent_bg=CARD, icon_name="folder",
        ).pack(side=tk.LEFT, padx=(0, 8))

        BlueButton(
            brow, "Uruchom okrążenie testowe", self._run_demo_lap,
            bg_fill=BTN_BG, fg=BLUE_BRIGHT, border=BORDER, parent_bg=CARD, icon_name="play",
        ).pack(side=tk.LEFT)

        # Historia ukończonych okrążeń w tej sesji
        hist_p = Panel(p, auto_height=False, pad=16)
        hist_p.pack(fill=tk.BOTH, expand=True)
        tk.Label(hist_p.inner, text="UKOŃCZONE OKRĄŻENIA W TEJ SESJI", fg=BLUE_BRIGHT, bg=CARD, font=(FONT_UI, 8, "bold")).pack(anchor="w", pady=(0, 8))
        self.txt_session_log = tk.Text(
            hist_p.inner, bg=SURFACE, fg=TEXT, font=(FONT_MONO, 10), relief="flat",
            highlightthickness=0, bd=0, padx=14, pady=12, state=tk.DISABLED,
        )
        self.txt_session_log.pack(fill=tk.BOTH, expand=True)
        self._refresh_session_log()

    def _open_summaries_dir(self) -> None:
        try:
            SUMMARIES_DIR.mkdir(parents=True, exist_ok=True)
            if os.name == "nt":
                os.startfile(str(SUMMARIES_DIR))  # type: ignore[attr-defined]
        except OSError as ex:
            self.toast.show(f"Nie udało się otworzyć folderu: {ex}", "err")

    def _refresh_session_log(self) -> None:
        self.txt_session_log.configure(state=tk.NORMAL)
        self.txt_session_log.delete("1.0", tk.END)
        if not self._session_laps:
            self.txt_session_log.insert(
                tk.END,
                "Brak ukończonych okrążeń w tej sesji.\n"
                "Wyjedź na tor w Le Mans Ultimate albo kliknij 'Test na sucho', aby zobaczyć zapis okrążenia.\n",
            )
        else:
            for ev in reversed(self._session_laps):
                if ev.ref_grid is not None:
                    d = ev.lap_grid.lap_time - ev.ref_grid.lap_time
                    d_str = f"{'+' if d >= 0 else '-'}{abs(d):.3f}s vs {ev.ref_label}"
                else:
                    d_str = "BAZA"
                pb_tag = "  ★ NOWY PB" if (ev.is_new_pb and not ev.race_mode) else ""
                tl_tag = "  [TRACK LIMITS]" if not ev.is_official else ""
                fuel_s = f" | Paliwo: {ev.fuel_used:.2f} L" if ev.fuel_used else ""
                line = f"Okr. {ev.lap_num:2d}  |  {fmt_time(ev.lap_grid.lap_time)}  ({d_str}){pb_tag}{tl_tag}{fuel_s}  —  {ev.lap_grid.track}\n"
                self.txt_session_log.insert(tk.END, line)
        self.txt_session_log.configure(state=tk.DISABLED)

    # ------------------------------------------------------------------
    #  Nawigacja zakładek
    # ------------------------------------------------------------------
    def _show_page(self, key: str, animate: bool = True) -> None:
        if key not in self.pages or key == self._page:
            return
        old = self.pages.get(self._page) if self._page else None
        new = self.pages[key]
        if old is not None:
            old.place_forget()
        self._page = key
        self.tab_bar.select(key, animate=animate)

        if self._page_tween is not None:
            self._page_tween.cancel()

        if animate and ANIM["on"]:
            def step(e: float) -> None:
                new.place(x=0, y=int(24 * (1.0 - e)), relwidth=1.0, relheight=1.0)

            self._page_tween = Tween(new, 240, step, done=lambda: self.wp.refresh_all() if self.wp.enabled else None)
        else:
            new.place(x=0, y=0, relwidth=1.0, relheight=1.0)
            if self.wp.enabled:
                self.root.after(20, self.wp.refresh_all)

        if key == "corners" and self._last_lap_event is not None:
            self.chart_corners.set_event(self._last_lap_event, animate=animate)

    # ------------------------------------------------------------------
    #  Intro (Czarno-niebieska fala + kurtyna)
    # ------------------------------------------------------------------
    def _start_intro_overlay(self) -> None:
        cv = tk.Canvas(self.root, bg=BG, highlightthickness=0, bd=0, cursor="hand2")
        cv.place(x=0, y=0, relwidth=1.0, relheight=1.0)
        self._intro_overlay = cv
        cv.bind("<Button-1>", lambda _e: self._dismiss_intro())

        wave_x = np.linspace(0.0, 1.0, 64)
        wave_y = (
            0.52
            - 0.24 * np.exp(-((wave_x - 0.28) / 0.08) ** 2)
            + 0.26 * np.exp(-((wave_x - 0.52) / 0.09) ** 2)
            - 0.18 * np.exp(-((wave_x - 0.74) / 0.10) ** 2)
        )

        def draw(p: float) -> None:
            if self._intro_overlay is None or self._closing:
                return
            cv.delete("all")
            w = max(600, cv.winfo_width())
            h = max(400, cv.winfo_height())
            cx, cy = w / 2.0, h / 2.0

            # Tło obrazkowe na splashu (lub ciemno-niebieska siatka)
            if self.wp.enabled:
                if getattr(cv, "_splash_sz", None) != (int(w), int(h)):
                    cv._splash_photo = self.wp.get_full_photo(int(w), int(h), darkness=0.45)  # type: ignore[attr-defined]
                    cv._splash_sz = (int(w), int(h))  # type: ignore[attr-defined]
                if getattr(cv, "_splash_photo", None) is not None:
                    cv.create_image(0, 0, image=cv._splash_photo, anchor="nw")  # type: ignore[attr-defined]
            else:
                for gx in range(0, int(w), 48):
                    cv.create_line(gx, 0, gx, h, fill="#0a101d")
                for gy in range(0, int(h), 48):
                    cv.create_line(0, gy, w, gy, fill="#0a101d")

            cv.create_text(cx, cy - 86, text="Δ  DELTAMAXX", fill=_blend_hex(BG, BLUE_ICE, min(1.0, p * 2.4)), font=(FONT_DISPLAY, 30))
            cv.create_text(cx, cy - 50, text="LE MANS ULTIMATE  •  LIVE TELEMETRY COACH 2.0", fill=_blend_hex(BG, MUTED, min(1.0, p * 2.0)), font=(FONT_UI, 9, "bold"))

            x0, y0, x1, y1 = cx - 230, cy - 22, cx + 230, cy + 56
            _draw_rounded_rect(cv, x0, y0, x1, y1, 14, fill=CARD, outline=BLUE_BORDER, width=1.2)
            y_mid = (y0 + y1) / 2.0
            cv.create_line(x0 + 12, y_mid, x1 - 12, y_mid, fill=BORDER, dash=(3, 4))

            n_draw = max(2, int(p * len(wave_x)))
            pts = [(x0 + 14 + wave_x[i] * (x1 - x0 - 28), y0 + 10 + wave_y[i] * (y1 - y0 - 20)) for i in range(n_draw)]
            for i in range(len(pts) - 1):
                col = BLUE_ICE if (pts[i][1] + pts[i + 1][1]) * 0.5 <= y_mid else BLUE
                cv.create_line(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], fill=col, width=2.8)
            lx, ly = pts[-1]
            cv.create_oval(lx - 8, ly - 8, lx + 8, ly + 8, fill=_blend_hex(CARD, BLUE_ICE, 0.3), outline="")
            cv.create_oval(lx - 4, ly - 4, lx + 4, ly + 4, fill=TEXT, outline="")

            bar_w = max(8.0, (x1 - x0) * p)
            _draw_rounded_rect(cv, x0, cy + 74, x1, cy + 79, 3, fill=BTN_BG, outline="")
            _draw_rounded_rect(cv, x0, cy + 74, x0 + bar_w, cy + 79, 3, fill=BLUE, outline="")
            cv.create_text(cx, cy + 100, text="Kliknij, aby pominąć", fill=DIM, font=(FONT_UI, 8))

        def lift() -> None:
            if self._intro_overlay is None or self._closing:
                return
            hh = max(400, cv.winfo_height())
            self._intro_tween = Tween(cv, 360, lambda e: cv.place_configure(y=-hh * e) if self._intro_overlay else None, done=self._dismiss_intro, ease=ease_in_out, delay_ms=90)

        self._intro_tween = Tween(cv, 850, draw, done=lift, ease=ease_in_out)

    def _dismiss_intro(self) -> None:
        if self._intro_tween is not None:
            self._intro_tween.cancel()
            self._intro_tween = None
        if self._intro_overlay is not None:
            try:
                self._intro_overlay.destroy()
            except Exception:
                pass
            self._intro_overlay = None

    # ------------------------------------------------------------------
    #  Renderowanie elementów
    # ------------------------------------------------------------------
    def _draw_pedals(self, throttle: float, brake: float) -> None:
        self.canvas_pedals.delete("all")
        tw = int(max(0.0, min(1.0, throttle)) * 106)
        bw = int(max(0.0, min(1.0, brake)) * 106)
        _draw_rounded_rect(self.canvas_pedals, 1, 2, 110, 22, 8, outline=BORDER, fill=SURFACE)
        if tw > 4:
            _draw_rounded_rect(self.canvas_pedals, 2, 3, 2 + tw, 21, 7, outline="", fill=BLUE_ICE)
        self.canvas_pedals.create_text(55, 12, text="GAZ", fill=TEXT, font=(FONT_UI, 7, "bold"))

        _draw_rounded_rect(self.canvas_pedals, 120, 2, 229, 22, 8, outline=BORDER, fill=SURFACE)
        if bw > 4:
            _draw_rounded_rect(self.canvas_pedals, 121, 3, 121 + bw, 21, 7, outline="", fill=RED)
        self.canvas_pedals.create_text(174, 12, text="HAMULEC", fill=TEXT, font=(FONT_UI, 7, "bold"))

    def _render_empty_corners(self) -> None:
        for w in self.corners_frame.winfo_children():
            w.destroy()
        tk.Label(
            self.corners_frame,
            text="Po ukończeniu pierwszego czystego okrążenia\n(lub po kliknięciu 'Test na sucho')\ntutaj pojawi się analiza zakrętów.",
            fg=MUTED, bg=CARD, font=(FONT_UI, 9), justify=tk.LEFT,
        ).pack(anchor="w", padx=4, pady=12)

    def _render_corners(self, diffs: List[CornerDiff]) -> None:
        for w in self.corners_frame.winfo_children():
            w.destroy()
        if not diffs:
            tk.Label(self.corners_frame, text="Zapisano jako pierwsze okrążenie wzorcowe (PB).", fg=BLUE_ICE, bg=CARD, font=(FONT_UI, 9)).pack(
                anchor="w", padx=4, pady=12
            )
            self._render_full_corners([])
            return

        losses = sorted([c for c in diffs if c.dt > 0.02], key=lambda c: c.dt, reverse=True)[:5]
        gains = sorted([c for c in diffs if c.dt < -0.03], key=lambda c: c.dt)[:2]
        rows = losses + gains
        if not rows:
            rows = sorted(diffs, key=lambda c: abs(c.dt), reverse=True)[:5]

        for c in rows:
            col = RED if c.dt > 0.04 else (GREEN if c.dt < -0.04 else BLUE_ICE)
            box = Panel(self.corners_frame, parent_bg=CARD, fill=SURFACE, radius=11, pad=8, accent=col, accent_side="left", hover=True)
            box.pack(fill=tk.X, pady=3)
            inner = box.inner
            top_r = tk.Frame(inner, bg=SURFACE)
            top_r.pack(fill=tk.X, padx=4)
            sign = "+" if c.dt >= 0 else "-"
            tk.Label(top_r, text=c.name, fg=TEXT, bg=SURFACE, font=(FONT_UI, 10, "bold")).pack(side=tk.LEFT)
            tk.Label(top_r, text=f"{sign}{abs(c.dt):.2f} s", fg=col, bg=SURFACE, font=(FONT_DISPLAY, 11)).pack(side=tk.RIGHT)
            detail = f"Szczyt: {c.apex_spd:.1f} vs {c.ref_apex_spd:.1f} km/h  •  {c.reason}"
            tk.Label(inner, text=detail, fg=MUTED, bg=SURFACE, font=(FONT_UI, 8), anchor="w").pack(fill=tk.X, padx=4, pady=(2, 0))

        self._render_full_corners(diffs)

    def _render_full_corners(self, diffs: List[CornerDiff]) -> None:
        inner = self.corners_full_inner
        for ch in inner.winfo_children():
            ch.destroy()
        if not diffs:
            tk.Label(
                inner,
                text="Brak danych zakrętów. Przejedź okrążenie lub kliknij 'Test na sucho' u góry.",
                fg=MUTED, bg=BG, font=(FONT_UI, 10),
            ).pack(pady=40)
            return

        ordered = sorted(diffs, key=lambda c: abs(c.dt), reverse=True)
        max_abs = max(abs(c.dt) for c in ordered) or 1.0
        for c in ordered:
            is_loss = c.dt > 0.02
            col = RED if is_loss else (GREEN if c.dt < -0.02 else BLUE_ICE)
            card = Panel(inner, parent_bg=BG, fill=CARD, radius=12, pad=14, accent=col, accent_side="left", hover=True)
            card.pack(fill=tk.X, pady=(0, 8))
            body = card.inner
            body.grid_columnconfigure(1, weight=1)

            tk.Label(body, text=c.name, fg=TEXT, bg=CARD, font=(FONT_DISPLAY, 14), width=18, anchor="w").grid(row=0, column=0, rowspan=2, sticky="w", padx=(6, 12))
            tk.Label(body, text=f"Szczyt: {c.apex_m:.0f} m   •   Prędkość min.: {c.apex_spd:.1f} km/h (ref: {c.ref_apex_spd:.1f} km/h)", fg=BLUE_BRIGHT, bg=CARD, font=(FONT_UI, 9), anchor="w").grid(row=0, column=1, sticky="w")
            tk.Label(body, text=c.reason, fg=MUTED, bg=CARD, font=(FONT_UI, 9), anchor="w").grid(row=1, column=1, sticky="w", pady=(2, 0))

            rbox = tk.Frame(body, bg=CARD)
            rbox.grid(row=0, column=2, rowspan=2, sticky="e", padx=(12, 4))
            sign = "+" if c.dt >= 0 else "-"
            tk.Label(rbox, text=f"{sign}{abs(c.dt):.2f} s", fg=col, bg=CARD, font=(FONT_DISPLAY, 16)).pack(anchor="e")
            bar = tk.Canvas(rbox, width=120, height=6, bg=CARD, highlightthickness=0, bd=0)
            bar.pack(anchor="e", pady=(4, 0))
            _draw_rounded_rect(bar, 0, 0, 120, 6, 3, fill=SURFACE, outline="")
            bw = max(6.0, 120 * min(1.0, abs(c.dt) / max_abs))
            _draw_rounded_rect(bar, 120 - bw, 0, 120, 6, 3, fill=col, outline="")

    # ------------------------------------------------------------------
    #  Tryby, głos, import, demo, zapis
    # ------------------------------------------------------------------
    def _is_race_mode(self) -> bool:
        if self._mode_setting == "race":
            return True
        if self._mode_setting == "qual":
            return False
        return self._detected_race

    def _set_mode(self, mode: str) -> None:
        self._mode_setting = mode
        if self._is_race_mode():
            self.lbl_chart_title.configure(text="WYKRES STRATY / ZYSKU WZGLĘDEM ŚR. 5 OKR.  (zielone = szybciej, czerwone = wolniej)")
            self.lbl_footer.configure(text="Tryb wyścigowy: delta liczona do średniej z ostatnich 5 okrążeń, nacisk na stabilność, opony i paliwo.")
            self.toast.show("Tryb: Wyścig (delta do śr. 5 okr.)", "warn", ms=2000)
        else:
            self.lbl_chart_title.configure(text="WYKRES STRATY / ZYSKU WZGLĘDEM PB  (zielone = szybciej, czerwone = wolniej)")
            self.lbl_footer.configure(text="Tryb Qual/PB: delta i zakręty porównywane z Twoim rekordem PB.")
            self.toast.show("Tryb: Qual / PB", "info", ms=2000)

    def _toggle_voice(self) -> None:
        self.voice_enabled = not self.voice_enabled
        if self.voice_enabled:
            if not self.speaker.enabled:
                self.speaker = PolishSpeaker(enabled=True, rate=1)
            self.btn_voice.set_style(text="Głos: WŁ", bg_fill=BLUE_DIM, fg=BLUE_ICE, border=BLUE_BORDER, icon_name="volume")
            self.lbl_footer.configure(text="Komunikaty głosowe włączone.")
            self.toast.show("Komunikaty głosowe włączone", "info", ms=1800)
        else:
            self.speaker.enabled = False
            self.btn_voice.set_style(text="Głos: WYŁ", bg_fill=BTN_BG, fg=MUTED, border=BORDER, icon_name="mute")
            self.lbl_footer.configure(text="Komunikaty głosowe wyciszone.")
            self.toast.show("Komunikaty głosowe wyciszone", "info", ms=1800)

    def _run_import_async(self) -> None:
        self.btn_import.set_style(text="Importuję...", state=tk.DISABLED)
        self.lbl_footer.configure(text="Skanuję folder UserData\\Telemetry w poszukiwaniu rekordów PB...")

        def worker() -> None:
            try:
                lines = import_all_pbs()
                self._reload_pb_flag.set()
                msg = f"Import zakończony: {len(lines)} pozycji w pb_refs/."
            except Exception as e:
                msg = f"Błąd importu PB: {e}"
            self._status_queue.put(msg)
            if not self._closing:
                try:
                    self.root.after(0, lambda: (
                        self.btn_import.set_style(text="Importuj PB z LMU", state=tk.NORMAL),
                        self.toast.show(msg, "ok" if "zakończony" in msg else "err"),
                    ))
                except (tk.TclError, RuntimeError):
                    pass

        threading.Thread(target=worker, daemon=True).start()

    def _run_demo_lap(self) -> None:
        """Pokazuje realistyczne okrążenie testowe dopasowane do aktywnego trybu (Qual/PB lub Wyścig)."""
        track_len = 6980.0
        d = np.arange(0.0, track_len, 10.0)
        base_v = np.full_like(d, 250.0)
        for m, v_min in [(280, 62), (980, 225), (2310, 118), (2950, 92), (3160, 128), (3720, 172), (4450, 118), (4850, 125), (6620, 62)]:
            base_v -= (250.0 - v_min) * np.exp(-0.5 * ((d - m) / 70.0) ** 2)
        ref_dt = 10.0 / (base_v / 3.6)
        ref_t = np.cumsum(ref_dt) - ref_dt[0]
        ref_b = (np.gradient(base_v) < -3.0).astype(float)

        if self._is_race_mode():
            stint_times = [138.85, 139.02, 138.94, 139.15, 139.04]
            recent_grids = []
            for idx_l, lt in enumerate(stint_times):
                v_i = base_v.copy() - (1.0 + 0.25 * idx_l) * np.exp(-0.5 * ((d - 3720) / 70.0) ** 2)
                dt_i = 10.0 / (v_i / 3.6)
                t_i = np.cumsum(dt_i) - dt_i[0]
                t_i = t_i * (lt / t_i[-1])
                recent_grids.append(LapGrid("Circuit de Spa-Francorchamps", "Lexus Custom Team 2026 #397", lt, track_len, d, t_i, v_i, np.ones_like(d), ref_b))

            avg_ref = build_average_lap_grid(recent_grids)
            spread = float(np.std(stint_times))

            lap_v = base_v.copy()
            lap_v -= 5.0 * np.exp(-0.5 * ((d - 2950) / 65.0) ** 2)
            lap_v -= 4.5 * np.exp(-0.5 * ((d - 3720) / 70.0) ** 2)
            lap_dt = 10.0 / (lap_v / 3.6)
            lap_t = np.cumsum(lap_dt) - lap_dt[0]
            lap_t = lap_t * (139.32 / lap_t[-1])
            lap = LapGrid("Circuit de Spa-Francorchamps", "Lexus Custom Team 2026 #397", 139.32, track_len, d, lap_t, lap_v, np.ones_like(d), ref_b)

            diffs = compare_laps(lap, avg_ref)
            press = [175.8, 168.4, 172.1, 168.9]
            temps = [88.0, 81.0, 84.0, 79.0]
            wear = [86.2, 87.8, 86.9, 88.1]
            speech = "Okrazenie wyscigowe, strata 0,32 do sredniej z 5 okrazen. Uwaga opony w Bruxelles. Paliwa na 5 okrazen."
            ev = LapEvent(
                6, lap, avg_ref, False, diffs, press, temps, wear, 3.88, 19.4, 86.0, 93.0, speech,
                is_official=True, ref_label="śr. 5 okr.", race_mode=True, race_avg_count=5, race_avg_time=avg_ref.lap_time, race_spread=spread
            )
            self._demo_race_overlay = (4, 22, 1.3, 2.4)
            self._apply_lap_event(ev)
            self.lbl_race_gap.configure(text="P4/22  •  Przód: -1.3s  •  Tył: +2.4s")
            self.lbl_live_delta.configure(text="DELTA: +0.32 s", fg=RED)
            self._draw_pedals(0.78, 0.0)
            self.lbl_footer.configure(text="Test na sucho (Tryb wyścigowy): Spa L6 vs śr. 5 okr. (2:19.000), P4/22, paliwo ~5.0 okr.")
            self.toast.show("Załadowano testowe okrążenie wyścigowe (Spa)", "info", ms=2200)
            return

        self._demo_race_overlay = None
        ref = LapGrid("Circuit de Spa-Francorchamps", "Lexus Custom Team 2026 #397", 138.027, track_len, d, ref_t * (138.027 / ref_t[-1]), base_v, np.ones_like(d), ref_b)

        lap_v = base_v.copy()
        lap_v -= 6.5 * np.exp(-0.5 * ((d - 2950) / 65.0) ** 2)
        lap_v -= 5.0 * np.exp(-0.5 * ((d - 3720) / 70.0) ** 2)
        lap_v += 3.0 * np.exp(-0.5 * ((d - 2310) / 65.0) ** 2)
        lap_dt = 10.0 / (lap_v / 3.6)
        lap_t = np.cumsum(lap_dt) - lap_dt[0]
        scale = 138.027 / ref_t[-1]
        lap_t = lap_t * scale
        lap = LapGrid("Circuit de Spa-Francorchamps", "Lexus Custom Team 2026 #397", float(lap_t[-1]), track_len, d, lap_t, lap_v, np.ones_like(d), ref_b)

        diffs = compare_laps(lap, ref)
        press = [177.5, 167.2, 171.8, 168.0]
        temps = [86.0, 78.0, 81.0, 75.0]
        wear = [91.5, 92.2, 91.8, 92.4]
        _, speech = format_report_and_speech(5, lap, ref, False, press, temps, wear, 3.90, 19.5, 84.0, 91.0)
        ev = LapEvent(5, lap, ref, False, diffs, press, temps, wear, 3.90, 19.5, 84.0, 91.0, speech, is_official=True, ref_label="PB", race_mode=False)
        self._apply_lap_event(ev)
        self.lbl_session.configure(text="Circuit de Spa-Francorchamps   •   Lexus Custom Team 2026 #397   •   PB: 2:18.027")
        self.lbl_live_delta.configure(text=f"DELTA (PB): +{(lap.lap_time - ref.lap_time):.2f} s", fg=RED)
        self.lbl_live_spd.configure(text="248 km/h   •   G5   •   Okr. 5   •   6980 m")
        self._draw_pedals(0.92, 0.0)
        self.lbl_footer.configure(text="Tryb testowy (Qual/PB): symulowane okrążenie Spa vs PB 2:18.027.")
        self.toast.show("Załadowano okrążenie testowe (Spa vs PB)", "info", ms=2200)

    def _save_summary_now(self, silent: bool = False) -> Optional[pathlib.Path]:
        if not self._session_laps:
            if not silent:
                self.lbl_footer.configure(text="Brak ukończonych okrążeń w tej sesji do zapisania.")
                self.toast.show("Brak ukończonych okrążeń do zapisania", "warn")
            return None
        try:
            out_path = save_session_summary(self._session_laps)
            self._unsaved_laps = False
            if out_path and not silent:
                self.lbl_footer.configure(text=f"Zapisano podsumowanie sesji: session_summaries\\{out_path.name}")
                self.toast.show(f"Zapisano: {out_path.name}", "ok", ms=3000)
            return out_path
        except Exception as e:
            if not silent:
                self.lbl_footer.configure(text=f"Błąd zapisu podsumowania: {e}")
                self.toast.show(f"Błąd zapisu: {e}", "err")
            return None

    # ------------------------------------------------------------------
    #  Pętla telemetrii LMU Shared Memory (bez zmian w logice)
    # ------------------------------------------------------------------
    def _telemetry_loop(self) -> None:
        mmap = MMapControl(lmu_data.LMUConstants.LMU_SHARED_MEMORY_FILE, lmu_data.LMUObjectOut)
        connected = False
        current_track = ""
        current_car = ""
        ref_grid: Optional[LapGrid] = None
        recent_race_grids: List[LapGrid] = []
        recent_fuels: List[float] = []
        last_lap_num: Optional[int] = None
        lap_samples: List[LapSample] = []
        lap_start_fuel: Optional[float] = None
        had_pit_this_lap = False

        while not self._stop_event.is_set():
            if not connected:
                if is_lmu_running():
                    try:
                        mmap.create(0)
                        connected = True
                        self._status_queue.put("Połączono z pamięcią LMU_Data.")
                    except Exception:
                        time.sleep(0.8)
                        continue
                else:
                    with self._state_lock:
                        self._live.connected = False
                    time.sleep(0.8)
                    continue

            try:
                mmap.update()
                d = mmap.data
            except Exception:
                connected = False
                mmap.close()
                with self._state_lock:
                    self._live.connected = False
                self._status_queue.put("Utracono połączenie z LMU, czekam na grę...")
                time.sleep(0.8)
                continue

            if not d.telemetry.playerHasVehicle or d.scoring.scoringInfo.mNumVehicles <= 0:
                with self._state_lock:
                    self._live.connected = True
                time.sleep(0.2)
                continue

            idx = int(d.telemetry.playerVehicleIdx)
            if idx < 0 or idx >= 104:
                time.sleep(0.2)
                continue

            tv = d.telemetry.telemInfo[idx]
            sv = d.scoring.vehScoringInfo[idx]
            si = d.scoring.scoringInfo

            track = si.mTrackName.decode("utf-8", errors="replace").strip("\x00 ").strip()
            car = tv.mVehicleName.decode("utf-8", errors="replace").strip("\x00 ").strip()
            track_len = float(si.mLapDist)

            if not track or track_len < 500:
                time.sleep(0.2)
                continue

            if track != current_track or car != current_car or self._reload_pb_flag.is_set():
                self._reload_pb_flag.clear()
                changed_session = (track != current_track) or (car != current_car)
                current_track = track
                current_car = car
                pb_file = PB_DIR / f"{slugify(track)}__{slugify(car)}.npz"
                ref_grid = LapGrid.load(pb_file)
                if changed_session:
                    last_lap_num = int(sv.mTotalLaps)
                    lap_samples = []
                    recent_race_grids = []
                    recent_fuels = []
                    lap_start_fuel = float(tv.mFuel)
                    had_pit_this_lap = bool(sv.mInPits)
                    if ref_grid:
                        self._status_queue.put(f"Wczytano PB dla {track}: {fmt_time(ref_grid.lap_time)}")
                    else:
                        self._status_queue.put(f"Brak zapisanego PB dla {track} — pierwsze czyste kółko będzie bazą.")

            session_type = int(si.mSession)
            self._detected_race = session_type >= 10
            race_mode_active = self._is_race_mode()

            num_veh = int(si.mNumVehicles)
            place = int(sv.mPlace)
            gap_ahead: Optional[float] = None
            gap_behind: Optional[float] = None
            if num_veh > 1 and place > 0:
                if place > 1:
                    ga = float(sv.mTimeBehindNext)
                    if 0.0 <= ga < 300.0:
                        gap_ahead = ga
                for vi in range(min(num_veh, 104)):
                    v_other = d.scoring.vehScoringInfo[vi]
                    if int(v_other.mPlace) == place + 1:
                        gb = float(v_other.mTimeBehindNext)
                        if 0.0 <= gb < 300.0:
                            gap_behind = gb
                        break

            race_avg_grid = build_average_lap_grid(recent_race_grids[-5:]) if recent_race_grids else None
            race_avg_count = min(5, len(recent_race_grids))
            race_spread = float(np.std([g.lap_time for g in recent_race_grids[-5:]])) if len(recent_race_grids) >= 2 else None
            avg_fuel_lap = float(np.mean(recent_fuels[-5:])) if recent_fuels else None

            lap_num = int(sv.mTotalLaps)
            in_pits = bool(sv.mInPits)
            if in_pits:
                had_pit_this_lap = True

            speed_ms = math.sqrt(tv.mLocalVel.x**2 + tv.mLocalVel.y**2 + tv.mLocalVel.z**2)
            speed_kmh = speed_ms * 3.6
            dist = float(sv.mLapDist)
            if dist < 0:
                dist += track_len
            et = float(tv.mElapsedTime - tv.mLapStartET)

            pressures = [float(tv.mWheels[i].mPressure) for i in range(4)]
            temps = read_tyre_temps_c(tv)
            wear = [float(tv.mWheels[i].mWear * 100.0) for i in range(4)]
            fuel_now = float(tv.mFuel)
            water_c = float(tv.mEngineWaterTemp)
            oil_c = float(tv.mEngineOilTemp)

            active_ref_for_live = race_avg_grid if race_mode_active else ref_grid
            live_delta: Optional[float] = None
            if active_ref_for_live is not None and not had_pit_this_lap and 50.0 <= dist <= track_len - 50.0 and et > 1.0:
                ref_t_here = float(np.interp(dist, active_ref_for_live.grid_dist, active_ref_for_live.grid_time))
                cand = et - ref_t_here
                if -15.0 <= cand <= 30.0:
                    live_delta = cand

            with self._state_lock:
                self._live.connected = True
                self._live.track = track
                self._live.car = car
                self._live.track_len = track_len
                self._live.lap_num = lap_num
                self._live.speed_kmh = speed_kmh
                self._live.gear = int(tv.mGear)
                self._live.throttle = float(tv.mUnfilteredThrottle)
                self._live.brake = float(tv.mUnfilteredBrake)
                self._live.dist = dist
                self._live.live_delta = live_delta
                self._live.in_pits = in_pits
                self._live.pressures = pressures
                self._live.temps = temps
                self._live.wear = wear
                self._live.fuel_left = fuel_now
                self._live.water_c = water_c
                self._live.oil_c = oil_c
                self._live.pb_time = ref_grid.lap_time if ref_grid else None
                self._live.session_type = session_type
                self._live.place = place
                self._live.num_vehicles = num_veh
                self._live.gap_ahead = gap_ahead
                self._live.gap_behind = gap_behind
                self._live.race_avg_count = race_avg_count
                self._live.race_avg_time = race_avg_grid.lap_time if race_avg_grid else None
                self._live.race_spread = race_spread
                self._live.avg_fuel_per_lap = avg_fuel_lap

            if last_lap_num is not None and lap_num > last_lap_num:
                completed_lap = last_lap_num
                official_lt = float(sv.mLastLapTime)
                measured_lt = (lap_samples[-1].et - lap_samples[0].et) if len(lap_samples) >= 40 else -1.0
                is_official = official_lt > 20.0
                lap_time_use = official_lt if is_official else measured_lt
                fuel_used = (lap_start_fuel - fuel_now) if lap_start_fuel is not None else None
                if fuel_used and 0.5 <= fuel_used <= 10.0:
                    recent_fuels.append(fuel_used)

                if not had_pit_this_lap and lap_time_use > 20.0:
                    grid = build_lap_grid(lap_samples, track, car, lap_time_use, track_len)
                    if grid is not None:
                        is_new_pb = is_official and ref_grid is not None and grid.lap_time < ref_grid.lap_time
                        if race_mode_active:
                            comp_ref = race_avg_grid
                            comp_label = f"śr. {race_avg_count} okr." if race_avg_count > 0 else "wyścig"
                        else:
                            comp_ref = ref_grid
                            comp_label = "PB"

                        diffs = compare_laps(grid, comp_ref) if comp_ref is not None else []
                        _, speech = format_report_and_speech(
                            completed_lap, grid, comp_ref, (is_new_pb and not race_mode_active), pressures, temps, wear, fuel_used, fuel_now, water_c, oil_c
                        )
                        if race_mode_active and comp_ref is not None:
                            delta_r = grid.lap_time - comp_ref.lap_time
                            s_dir = "wolniej" if delta_r > 0 else "szybciej"
                            speech = f"Wyscig, {abs(delta_r):.2f} sekundy {s_dir} od sredniej z {race_avg_count} okrazen."
                            if fuel_used and 0.5 <= fuel_used <= 10.0:
                                speech += f" Paliwa na {fuel_now / fuel_used:.1f} okrazenia."
                        elif not is_official:
                            speech = "Track limits. " + speech

                        recent_race_grids.append(grid)
                        if len(recent_race_grids) > 5:
                            recent_race_grids = recent_race_grids[-5:]
                        new_avg_cnt = len(recent_race_grids)
                        new_avg_t = float(np.mean([g.lap_time for g in recent_race_grids]))
                        new_spread = float(np.std([g.lap_time for g in recent_race_grids])) if new_avg_cnt >= 2 else None

                        self._lap_queue.put(
                            LapEvent(
                                completed_lap, grid, comp_ref, is_new_pb, diffs, pressures, temps, wear, fuel_used, fuel_now, water_c, oil_c, speech,
                                is_official=is_official, ref_label=comp_label, race_mode=race_mode_active,
                                race_avg_count=new_avg_cnt, race_avg_time=new_avg_t, race_spread=new_spread
                            )
                        )
                        if is_official and (ref_grid is None or is_new_pb):
                            ref_grid = grid
                            pb_file = PB_DIR / f"{slugify(track)}__{slugify(car)}.npz"
                            ref_grid.save(pb_file)
                        elif not is_official:
                            self._status_queue.put(f"Okrążenie {completed_lap} ({fmt_time(lap_time_use)}): track limits — pokazano analizę, nie nadpisano PB.")
                    else:
                        self._status_queue.put(f"Okrążenie {completed_lap} ({fmt_time(lap_time_use)}): niepełne próbkowanie.")
                else:
                    self._status_queue.put(f"Okrążenie {completed_lap}: wyjazdowe / pit — pominięto.")

                last_lap_num = lap_num
                lap_samples = []
                lap_start_fuel = fuel_now
                had_pit_this_lap = in_pits

            elif last_lap_num is not None and lap_num < last_lap_num:
                last_lap_num = lap_num
                lap_samples = []
                lap_start_fuel = fuel_now
                had_pit_this_lap = in_pits

            if 0.0 <= dist <= track_len and et >= 0.0 and not in_pits:
                if not (et < 5.0 and dist > track_len * 0.85):
                    lap_samples.append(LapSample(dist, et, speed_kmh, float(tv.mUnfilteredThrottle), float(tv.mUnfilteredBrake)))

            time.sleep(0.04)

        if connected:
            mmap.close()

    # ------------------------------------------------------------------
    #  Odświeżanie GUI (~10 Hz)
    # ------------------------------------------------------------------
    def _ui_tick(self) -> None:
        if self._closing:
            return
        while not self._status_queue.empty():
            try:
                self.lbl_footer.configure(text=self._status_queue.get_nowait())
            except queue.Empty:
                break

        while not self._lap_queue.empty():
            try:
                ev = self._lap_queue.get_nowait()
                self._apply_lap_event(ev)
            except queue.Empty:
                break

        with self._state_lock:
            st = LiveState(**self._live.__dict__)

        if st.connected:
            self.lbl_conn.set_status("POŁĄCZONO Z LMU", live=True)
            pb_txt = fmt_time(st.pb_time) if st.pb_time else "brak"
            track_short = st.track if st.track else "—"
            car_short = st.car if st.car else "—"
            if self._is_race_mode() and st.race_avg_time:
                self.lbl_session.configure(text=f"{track_short}   •   {car_short}   •   Śr. {st.race_avg_count} okr.: {fmt_time(st.race_avg_time)}")
            else:
                self.lbl_session.configure(text=f"{track_short}   •   {car_short}   •   PB: {pb_txt}")

            gear_txt = "R" if st.gear == -1 else ("N" if st.gear == 0 else f"G{st.gear}")
            pit_tag = " [PIT]" if st.in_pits else ""
            self.lbl_live_spd.configure(text=f"{st.speed_kmh:4.0f} km/h   •   {gear_txt}   •   Okr. {st.lap_num}   •   {st.dist:4.0f} m{pit_tag}")

            if st.num_vehicles > 1 and st.place > 0:
                gap_parts = [f"P{st.place}/{st.num_vehicles}"]
                if st.gap_ahead is not None:
                    gap_parts.append(f"Przód: -{st.gap_ahead:.1f}s")
                if st.gap_behind is not None:
                    gap_parts.append(f"Tył: +{st.gap_behind:.1f}s")
                self.lbl_race_gap.configure(text="  •  ".join(gap_parts))
            elif self._demo_race_overlay is None:
                self.lbl_race_gap.configure(text="")

            delta_prefix = f"DELTA (śr. {st.race_avg_count}):" if (self._is_race_mode() and st.race_avg_count > 0) else ("DELTA (wyścig):" if self._is_race_mode() else "DELTA (PB):")
            if st.live_delta is not None:
                sign = "+" if st.live_delta >= 0 else "-"
                col = RED if st.live_delta > 0.05 else (GREEN if st.live_delta < -0.05 else BLUE_ICE)
                self.lbl_live_delta.configure(text=f"{delta_prefix} {sign}{abs(st.live_delta):.2f} s", fg=col)
            elif self._demo_race_overlay is None:
                self.lbl_live_delta.configure(text=f"{delta_prefix} —", fg=MUTED)

            self._draw_pedals(st.throttle, st.brake)
            if any(p > 50 for p in st.pressures):
                self._update_tyres_and_fuel(st.pressures, st.temps, st.wear, st.fuel_left, st.avg_fuel_per_lap, st.water_c, st.oil_c)
        else:
            self.lbl_conn.set_status("CZEKAM NA LMU", live=False)

        if ANIM["on"]:
            self.lbl_conn.tick_pulse()

        if not self._stop_event.is_set() and not self._closing:
            self.root.after(100, self._ui_tick)

    def _update_tyres_and_fuel(
        self,
        pressures: List[float],
        temps: List[float],
        wear: List[float],
        fuel_left: float,
        fuel_used: Optional[float],
        water_c: float,
        oil_c: float,
    ) -> None:
        for i, (lbl_p, lbl_tw) in enumerate(self.tyre_labels):
            p, t, w = pressures[i], temps[i], wear[i]
            col = RED if p >= 177.0 else (AMBER if p >= 174.0 else TEXT)
            acc = RED if p >= 177.0 else (AMBER if p >= 174.0 else BLUE_BORDER)
            lbl_p.configure(text=f"{p:.1f} kPa", fg=col)
            lbl_tw.configure(text=f"{t:.0f} °C  •  {w:.1f}%")
            self.tyre_cards[i].set_accent(acc)

        self.tyre_map.update_values(pressures, temps, wear)

        if fuel_used and 0.5 <= fuel_used <= 10.0:
            laps_left = fuel_left / fuel_used
            f_col = RED if laps_left < 1.8 else (AMBER if laps_left < 3.5 else BLUE_ICE)
            self.lbl_fuel.configure(text=f"{fuel_left:.1f} L  •  {fuel_used:.2f} L/okr  (~{laps_left:.1f} okr.)", fg=f_col)
            self.fuel_card.set_accent(RED if laps_left < 1.8 else (AMBER if laps_left < 3.5 else BLUE))
            self.lbl_tab_fuel_big.configure(text=f"{fuel_left:.1f} L  (~{laps_left:.1f} okr.)", fg=f_col)
            self.lbl_tab_fuel_sub.configure(text=f"Średnie spalanie: {fuel_used:.2f} L / okrążenie")
        else:
            self.lbl_fuel.configure(text=f"{fuel_left:.1f} L", fg=TEXT)
            self.fuel_card.set_accent(BLUE)
            self.lbl_tab_fuel_big.configure(text=f"{fuel_left:.1f} L", fg=TEXT)
            self.lbl_tab_fuel_sub.configure(text="Brak jeszcze danych o spalaniu na okrążenie")

        eng_col = RED if (water_c >= 102.0 or oil_c >= 110.0) else MUTED
        self.lbl_engine.configure(text=f"Woda: {water_c:.0f} °C   •   Olej: {oil_c:.0f} °C", fg=eng_col)
        self.lbl_tab_water.configure(text=f"{water_c:.0f} °C", fg=RED if water_c >= 102.0 else BLUE_ICE)
        self.lbl_tab_oil.configure(text=f"{oil_c:.0f} °C", fg=RED if oil_c >= 110.0 else BLUE_BRIGHT)

    def _apply_lap_event(self, ev: LapEvent) -> None:
        if self._session_laps:
            prev = self._session_laps[-1]
            if (prev.lap_grid.track != ev.lap_grid.track) or (prev.lap_grid.car != ev.lap_grid.car):
                if self._unsaved_laps and not self._smoke_mode:
                    self._save_summary_now(silent=True)
                self._session_laps = []

        self._session_laps.append(ev)
        self._unsaved_laps = True
        self._last_lap_event = ev
        self.lbl_lap_title.configure(text=f"OKRĄŻENIE {ev.lap_num}   •   {ev.lap_grid.track.upper()}")
        self.lbl_lap_time.configure(text=fmt_time(ev.lap_grid.lap_time))

        if ev.ref_grid is None:
            self.lbl_lap_delta.configure(text="BAZA WYŚCIGU" if ev.race_mode else "BAZA / PB", fg=BLUE_ICE)
            hist_item = f"L{ev.lap_num}: {fmt_time(ev.lap_grid.lap_time)}"
        else:
            delta = ev.lap_grid.lap_time - ev.ref_grid.lap_time
            sign = "+" if delta >= 0 else "-"
            if ev.is_new_pb and not ev.race_mode:
                self.lbl_lap_delta.configure(text=f"★ NOWY REKORD! -{abs(delta):.3f} s", fg=GREEN)
                hist_item = f"L{ev.lap_num}: {fmt_time(ev.lap_grid.lap_time)} (PB!)"
            else:
                self.lbl_lap_delta.configure(text=f"{sign}{abs(delta):.3f} s vs {ev.ref_label}", fg=RED if delta > 0 else GREEN)
                hist_item = f"L{ev.lap_num}: {fmt_time(ev.lap_grid.lap_time)} ({sign}{abs(delta):.2f})"

        self._lap_history.append(hist_item)
        if ev.race_mode and ev.race_avg_time:
            stab = f"±{ev.race_spread:.2f} s" if ev.race_spread is not None else "—"
            self.lbl_chart_title.configure(text=f"WYKRES STRATY / ZYSKU WZGLĘDEM {ev.ref_label.upper()}  (zielone = szybciej, czerwone = wolniej)")
            self.lbl_history.configure(
                text=f"Tempo (śr. {ev.race_avg_count} okr.): {fmt_time(ev.race_avg_time)} • Stabilność: {stab}  |  " + " | ".join(self._lap_history[-3:])
            )
        else:
            self.lbl_chart_title.configure(text="WYKRES STRATY / ZYSKU WZGLĘDEM PB  (zielone = szybciej, czerwone = wolniej)")
            self.lbl_history.configure(text="Historia: " + "   •   ".join(self._lap_history[-4:]))

        self._update_tyres_and_fuel(ev.pressures, ev.temps, ev.wear, ev.fuel_left, ev.fuel_used, ev.water_c, ev.oil_c)
        self._render_corners(ev.diffs)
        self.chart_cockpit.set_event(ev, animate=True)
        if self._page == "corners":
            self.chart_corners.set_event(ev, animate=True)
        self._refresh_session_log()

        if self.voice_enabled and ev.speech:
            self.speaker.say(ev.speech)

    def _on_close(self) -> None:
        if self._closing:
            return
        self._closing = True
        ANIM["on"] = False
        self._dismiss_intro()
        if self._session_laps and self._unsaved_laps and not self._smoke_mode:
            self._save_summary_now(silent=True)
        self._stop_event.set()
        self.speaker.close()
        try:
            self.root.destroy()
        except tk.TclError:
            pass


def main() -> None:
    parser = argparse.ArgumentParser(description="Deltamaxx 2.0 — LMU Live Coach (GUI)")
    parser.add_argument("--no-voice", action="store_true", help="Uruchom z wyciszonym głosem")
    parser.add_argument("--no-anim", action="store_true", help="Pomiń animację startową")
    parser.add_argument("--rate", type=int, default=1, help="Prędkość mowy (-5..5)")
    parser.add_argument("--smoke-test", action="store_true", help="Test startu GUI (zamyka się automatycznie po 1.5s)")
    args = parser.parse_args()

    root = tk.Tk()
    app = LiveCoachGUI(root, voice_on=not args.no_voice and not args.smoke_test, rate=args.rate, show_intro=not args.no_anim)
    if args.smoke_test:
        app._smoke_mode = True
        root.after(1050, app._run_demo_lap)
        root.after(1550, app._on_close)
    root.mainloop()


if __name__ == "__main__":
    main()
