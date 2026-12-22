"""Native Win32 layered-window screen notch with supersampled anti-aliasing.

Uses UpdateLayeredWindow with a 32-bit premultiplied BGRA DIB and Pillow
3x supersampling for true per-pixel alpha, smooth concave top-bezel ears,
soft drop shadow, 60 fps damped spring transitions, and zero focus theft.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import math
import threading
import time
from typing import Callable, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

# --- Palette & state geometry (logical pixels at 96 DPI) ---

BODY_TOP = (16, 17, 22)        # deep obsidian top
BODY_BOT = (8, 8, 11)          # richer near-black bottom
BORDER_RGBA = (255, 255, 255, 30)
IDLE_DOT = (113, 113, 122)     # cool zinc
HOVER_DOT = (212, 212, 216)    # soft silver
ACCENT_LO = (110, 168, 254)    # refined sky blue
ACCENT_HI = (196, 224, 255)    # pearl ice
PROC_LO = (148, 163, 184)      # slate
PROC_HI = (226, 232, 240)      # bright pearl
DONE_COLOR = (74, 222, 128)    # crisp emerald
ERR_COLOR = (248, 113, 113)    # soft coral
PAUSED_COLOR = (251, 191, 36)  # muted amber
TEXT_COLOR = (244, 244, 246, 245)

# Logical notch body dimensions (width, height, bottom_radius, ear_radius)
STATES = {
    "idle":       {"size": (92, 16),  "radius": 9,  "ear": 9,  "text": ""},
    "hover":      {"size": (120, 26), "radius": 12, "ear": 10, "text": ""},
    "listening":  {"size": (204, 38), "radius": 16, "ear": 12, "text": ""},
    "processing": {"size": (166, 34), "radius": 15, "ear": 11, "text": ""},
    "done":       {"size": (118, 30), "radius": 14, "ear": 10, "text": "✓"},
    "error":      {"size": (152, 32), "radius": 14, "ear": 10, "text": ""},
    "paused":     {"size": (104, 18), "radius": 9,  "ear": 9,  "text": ""},
}

_STATE_DEADLINE = {"done": 0.80, "error": 1.85}

# Fixed transparent canvas margin for shadow, glow, and concave ears
SHADOW_PAD_X = 24
SHADOW_PAD_B = 22
MAX_NOTCH_W = 240
MAX_NOTCH_H = 44
FRAME_INTERVAL_MS = 16  # ~60 fps while animating
SUPERSAMPLE = 2         # crisp anti-aliasing at fast frame cost

# --- Pure math / animation helpers (no Win32 required) ---


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def lerp_rgb(a: Tuple[int, int, int], b: Tuple[int, int, int], t: float) -> Tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        round(a[0] + (b[0] - a[0]) * t),
        round(a[1] + (b[1] - a[1]) * t),
        round(a[2] + (b[2] - a[2]) * t),
    )


def lerp_color(a: str, b: str, t: float) -> str:
    def _parse(h: str) -> Tuple[int, int, int]:
        s = h.lstrip("#")
        return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
    r, g, b_ = lerp_rgb(_parse(a), _parse(b), t)
    return f"#{r:02x}{g:02x}{b_:02x}"


def approach(cur: float, target: float, dt: float, speed: float = 16.0) -> float:
    """Critically smooth exponential ease with exact snap near target."""
    if abs(target - cur) < 0.15:
        return target
    factor = 1.0 - math.exp(-speed * max(0.0, min(0.1, dt)))
    return cur + (target - cur) * factor


def approach_size(
    cur: Tuple[float, float], target: Tuple[float, float], dt: float = 0.016
) -> Tuple[float, float]:
    return (
        approach(cur[0], target[0], dt, speed=17.0),
        approach(cur[1], target[1], dt, speed=18.0),
    )


def breath_factor(t: float, phase: float = 0.0) -> float:
    return 0.5 + 0.5 * math.sin(t * 2.6 + phase)


def wave_heights(level: float, t: float, n: int = 9) -> list[float]:
    """Smooth symmetric envelope waveform driven by real mic level."""
    lvl = max(0.0, min(1.0, level))
    # Gentle nonlinear boost so normal speech feels lively without clipping.
    shaped = math.pow(lvl, 0.72) if lvl > 0 else 0.0
    mid = (n - 1) / 2.0
    out: list[float] = []
    for i in range(n):
        dist = abs(i - mid) / max(1.0, mid)
        envelope = 1.0 - 0.52 * (dist * dist)  # taller in center, tapered at edges
        motion = 0.58 + 0.42 * math.sin(t * 9.5 + i * 0.85)
        shimmer = 0.5 + 0.5 * math.sin(t * 3.8 + i * 1.15)
        half_h = 2.0 + shaped * 11.5 * envelope * motion + (1.0 - shaped) * 1.3 * shimmer * envelope
        out.append(max(1.8, min(14.0, half_h)))
    return out


def click_or_drag(start: Tuple[float, float], end: Tuple[float, float], dt_s: float) -> str:
    dist = math.hypot(end[0] - start[0], end[1] - start[1])
    return "click" if dist <= 6 and dt_s <= 0.45 else "drag"


def notch_polygon(
    cx: float,
    y_top: float,
    w: float,
    h: float,
    bottom_r: float,
    ear_r: float,
    steps: int = 12,
) -> list[Tuple[float, float]]:
    """Build a MacBook-style top-attached notch silhouette with concave ears.

    Top edge runs flat along y_top from left ear tip to right ear tip.
    Left/right ears curve smoothly inward (concave quarter-circles), then down
    into rounded bottom corners (convex quarter-circles).
    """
    half_w = w / 2.0
    x_left = cx - half_w
    x_right = cx + half_w
    y_bot = y_top + h

    br = max(0.0, min(bottom_r, half_w * 0.9, h * 0.95))
    er = max(0.0, min(ear_r, h * 0.85))
    # Prevent ear + bottom radius overlap on very thin idle shapes.
    if er + br > h:
        scale = h / (er + br)
        er *= scale
        br *= scale

    pts: list[Tuple[float, float]] = []

    # Start at outer left ear tip on top bezel
    pts.append((x_left - er, y_top))

    # Left concave ear: center at (x_left - er, y_top + er), angle -90° -> 0°
    for i in range(steps + 1):
        ang = math.radians(-90.0 + 90.0 * (i / steps))
        pts.append((x_left - er + er * math.cos(ang), y_top + er + er * math.sin(ang)))

    # Left bottom convex corner: center at (x_left + br, y_bot - br), angle 180° -> 90°
    for i in range(steps + 1):
        ang = math.radians(180.0 - 90.0 * (i / steps))
        pts.append((x_left + br + br * math.cos(ang), y_bot - br + br * math.sin(ang)))

    # Right bottom convex corner: center at (x_right - br, y_bot - br), angle 90° -> 0°
    for i in range(steps + 1):
        ang = math.radians(90.0 - 90.0 * (i / steps))
        pts.append((x_right - br + br * math.cos(ang), y_bot - br + br * math.sin(ang)))

    # Right concave ear: center at (x_right + er, y_top + er), angle 180° -> 270°
    for i in range(steps + 1):
        ang = math.radians(180.0 + 90.0 * (i / steps))
        pts.append((x_right + er + er * math.cos(ang), y_top + er + er * math.sin(ang)))

    pts.append((x_right + er, y_top))
    return pts


def _load_font(px_size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        ["C:/Windows/Fonts/segoeuib.ttf", "C:/Windows/Fonts/seguisb.ttf"]
        if bold
        else ["C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/seguisb.ttf"]
    )
    for path in candidates:
        try:
            return ImageFont.truetype(path, px_size)
        except OSError:
            continue
    return ImageFont.load_default()


def render_notch_image(
    win_w: int,
    win_h: int,
    body_w: float,
    body_h: float,
    bottom_r: float,
    ear_r: float,
    state: str,
    t: float,
    level: float,
    hover_amt: float,
    scale: float,
    error_text: str = "",
) -> Image.Image:
    """Render a crisp, supersampled RGBA image of the notch with real shadow & glow."""
    ss = SUPERSAMPLE
    cw = max(1, int(win_w * ss))
    ch = max(1, int(win_h * ss))
    cx = cw / 2.0
    bw = body_w * scale * ss
    bh = body_h * scale * ss
    br = bottom_r * scale * ss
    er = ear_r * scale * ss
    y0 = 0.0

    canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    poly = notch_polygon(cx, y0, bw, bh, br, er, steps=14)

    # 1. Soft multi-layer ambient drop shadow
    shadow_layer = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow_layer)
    shadow_poly = notch_polygon(cx, y0 + 2 * scale * ss, bw + 2 * scale * ss, bh + 3 * scale * ss, br + 2, er, steps=10)
    shadow_alpha = int(lerp(95, 145, max(hover_amt, 1.0 if state in ("listening", "processing") else 0.0)))
    sd.polygon(shadow_poly, fill=(0, 0, 0, shadow_alpha))
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=6.0 * scale * ss))
    canvas.alpha_composite(shadow_layer)

    # 2. Subtle state aura glow behind the notch edge
    glow_color: Optional[Tuple[int, int, int]] = None
    glow_alpha = 0
    if state == "listening":
        b = breath_factor(t)
        pulse = min(1.0, b * 0.55 + level * 0.65)
        glow_color = lerp_rgb(ACCENT_LO, ACCENT_HI, pulse)
        glow_alpha = int(lerp(55, 130, pulse))
    elif state == "processing":
        b = breath_factor(t * 0.8)
        glow_color = lerp_rgb(PROC_LO, PROC_HI, b)
        glow_alpha = int(lerp(32, 72, b))
    elif state == "done":
        glow_color = DONE_COLOR
        glow_alpha = 95
    elif state == "error":
        glow_color = ERR_COLOR
        glow_alpha = 90

    if glow_color is not None and glow_alpha > 0:
        glow_layer = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow_layer)
        pad = 2.0 * scale * ss
        gp = notch_polygon(cx, y0, bw + pad * 2, bh + pad, br + pad * 0.6, er, steps=10)
        gd.polygon(gp, fill=(glow_color[0], glow_color[1], glow_color[2], glow_alpha))
        glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(radius=4.5 * scale * ss))
        # Fade glow cleanly toward the top bezel so nothing clips awkwardly at y=0.
        glow_arr = np.array(glow_layer, dtype=np.uint8)
        fade_h = min(ch, max(1, int(round(7.0 * scale * ss))))
        fade = np.linspace(0.0, 1.0, fade_h, dtype=np.float32)[:, None]
        glow_arr[:fade_h, :, 3] = (glow_arr[:fade_h, :, 3].astype(np.float32) * fade).astype(np.uint8)
        canvas.alpha_composite(Image.fromarray(glow_arr, mode="RGBA"))

    # 3. Notch body with vertical obsidian gradient clipped to smooth mask
    mask = Image.new("L", (cw, ch), 0)
    md = ImageDraw.Draw(mask)
    md.polygon(poly, fill=255)

    grad_h = max(1, int(math.ceil(bh)) + 2)
    y_idx = np.linspace(0.0, 1.0, grad_h, dtype=np.float32)[:, None]
    r_col = np.clip(BODY_TOP[0] + (BODY_BOT[0] - BODY_TOP[0]) * y_idx, 0, 255).astype(np.uint8)
    g_col = np.clip(BODY_TOP[1] + (BODY_BOT[1] - BODY_TOP[1]) * y_idx, 0, 255).astype(np.uint8)
    b_col = np.clip(BODY_TOP[2] + (BODY_BOT[2] - BODY_TOP[2]) * y_idx, 0, 255).astype(np.uint8)
    a_col = np.full_like(r_col, 246)
    grad_arr = np.concatenate([r_col, g_col, b_col, a_col], axis=1)
    grad_arr = np.repeat(grad_arr[:, None, :], cw, axis=1)
    body = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    body.paste(Image.fromarray(grad_arr, mode="RGBA"), (0, 0))

    # Very subtle top-to-bottom specular sheen inside the pill
    canvas.paste(body, (0, 0), mask)

    # 4. Crisp hairline rim along the notch curve (skipping top bezel edge)
    rim_layer = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    rd = ImageDraw.Draw(rim_layer)
    if state == "listening":
        rc = lerp_rgb(ACCENT_LO, ACCENT_HI, breath_factor(t) * 0.5 + level * 0.5)
        rim_rgba = (rc[0], rc[1], rc[2], 145)
    elif state == "processing":
        rc = lerp_rgb(PROC_LO, PROC_HI, breath_factor(t * 0.9))
        rim_rgba = (rc[0], rc[1], rc[2], 95)
    elif state == "done":
        rim_rgba = (DONE_COLOR[0], DONE_COLOR[1], DONE_COLOR[2], 145)
    elif state == "error":
        rim_rgba = (ERR_COLOR[0], ERR_COLOR[1], ERR_COLOR[2], 145)
    else:
        a = int(lerp(28, 62, hover_amt))
        rim_rgba = (255, 255, 255, a)
    curve_pts = poly[1:-1]  # exclude outer top-edge tips
    rd.line(curve_pts, fill=rim_rgba, width=max(1, int(round(1.1 * scale * ss))), joint="curve")
    # Dissolve the rim softly into the top bezel over the first few pixels.
    rim_arr = np.array(rim_layer, dtype=np.uint8)
    rim_fade_h = min(ch, max(1, int(round(8.0 * scale * ss))))
    rim_fade = np.linspace(0.0, 1.0, rim_fade_h, dtype=np.float32)[:, None] ** 1.4
    rim_arr[:rim_fade_h, :, 3] = (rim_arr[:rim_fade_h, :, 3].astype(np.float32) * rim_fade).astype(np.uint8)
    canvas.alpha_composite(Image.fromarray(rim_arr, mode="RGBA"))

    # 5. State content
    d = ImageDraw.Draw(canvas)
    cy = bh * 0.50

    if state == "idle":
        # Ultra-clean recessed pill handle + subtle status dot
        bar_w = lerp(28.0, 38.0, hover_amt) * scale * ss
        bar_h = lerp(3.0, 3.6, hover_amt) * scale * ss
        dot_col = lerp_rgb(IDLE_DOT, HOVER_DOT, hover_amt)
        if hover_amt > 0.35:
            # Show whisper-clean Settings hint when hovered
            font = _load_font(max(9, int(round(10.5 * scale * ss))), bold=False)
            label = "NotchVoice"
            bbox = d.textbbox((0, 0), label, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            alpha = int(min(220, (hover_amt - 0.35) / 0.65 * 220))
            tx = cx - tw / 2.0 + 4.5 * scale * ss
            ty = cy - th / 2.0 - bbox[1]
            d.text((tx, ty), label, font=font, fill=(228, 228, 234, alpha))
            dr = 2.6 * scale * ss
            dx = tx - 8.5 * scale * ss
            d.ellipse((dx - dr, cy - dr, dx + dr, cy + dr), fill=(ACCENT_LO[0], ACCENT_LO[1], ACCENT_LO[2], alpha))
        else:
            x1, x2 = cx - bar_w / 2.0, cx + bar_w / 2.0
            y1, y2 = cy - bar_h / 2.0, cy + bar_h / 2.0
            d.rounded_rectangle((x1, y1, x2, y2), radius=bar_h / 2.0, fill=(dot_col[0], dot_col[1], dot_col[2], 140))

    elif state == "paused":
        dr = 2.8 * scale * ss
        bar_w = 24.0 * scale * ss
        bar_h = 3.0 * scale * ss
        d.rounded_rectangle(
            (cx - bar_w / 2.0, cy - bar_h / 2.0, cx + bar_w / 2.0, cy + bar_h / 2.0),
            radius=bar_h / 2.0,
            fill=(PAUSED_COLOR[0], PAUSED_COLOR[1], PAUSED_COLOR[2], 185),
        )
        # tiny indicator dot left
        dx = cx - bar_w / 2.0 - 7.5 * scale * ss
        d.ellipse((dx - dr, cy - dr, dx + dr, cy + dr), fill=(PAUSED_COLOR[0], PAUSED_COLOR[1], PAUSED_COLOR[2], 220))

    elif state == "listening":
        # Live pulsing dot on left
        b = breath_factor(t * 1.4)
        dot_r = (2.8 + 0.7 * b) * scale * ss
        dot_x = cx - bw * 0.34
        dot_col = lerp_rgb(ACCENT_LO, ACCENT_HI, b)
        hr = dot_r * 2.1
        d.ellipse((dot_x - hr, cy - hr, dot_x + hr, cy + hr), fill=(dot_col[0], dot_col[1], dot_col[2], 48))
        d.ellipse((dot_x - dot_r, cy - dot_r, dot_x + dot_r, cy + dot_r), fill=(dot_col[0], dot_col[1], dot_col[2], 245))

        # 9-bar voice-reactive fluid waveform, optically balanced in the notch
        heights = wave_heights(level, t, n=9)
        max_bh = max(3.0, bh * 0.33)
        bar_w = 3.0 * scale * ss
        gap = 8.4 * scale * ss
        total_span = gap * (len(heights) - 1)
        start_x = cx + 8.0 * scale * ss - total_span / 2.0
        for i, h_val in enumerate(heights):
            half_px = min(h_val * scale * ss, max_bh)
            bx = start_x + i * gap
            c_mix = min(1.0, 0.25 + 0.55 * (1.0 - abs(i - 4) / 4.0) + level * 0.35)
            bc = lerp_rgb(ACCENT_LO, ACCENT_HI, c_mix)
            d.rounded_rectangle(
                (bx - bar_w / 2.0, cy - half_px, bx + bar_w / 2.0, cy + half_px),
                radius=bar_w / 2.0,
                fill=(bc[0], bc[1], bc[2], 245),
            )

    elif state == "processing":
        # Sleek traveling 5-dot shimmer wave + subtle micro label
        font = _load_font(max(9, int(round(10.5 * scale * ss))), bold=False)
        label = "Refining"
        bbox = d.textbbox((0, 0), label, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        tx = cx + 10.0 * scale * ss - tw / 2.0
        ty = cy - th / 2.0 - bbox[1]
        d.text((tx, ty), label, font=font, fill=(220, 224, 232, 225))

        # 3 orbiting/pulsing dots on the left of the label
        dots_cx = tx - 22.0 * scale * ss
        for i in range(3):
            phase = (t * 4.4 - i * 0.75)
            amt = 0.5 + 0.5 * math.sin(phase)
            dr = (2.1 + 1.3 * amt) * scale * ss
            dc = lerp_rgb(PROC_LO, PROC_HI, amt)
            dx = dots_cx + (i - 1) * 7.5 * scale * ss
            dy = cy - amt * 1.8 * scale * ss
            d.ellipse((dx - dr, dy - dr, dx + dr, dy + dr), fill=(dc[0], dc[1], dc[2], int(lerp(130, 250, amt))))

    elif state == "done":
        # Crisp vector checkmark + "Done"
        font = _load_font(max(9, int(round(11.0 * scale * ss))), bold=True)
        label = "Pasted"
        bbox = d.textbbox((0, 0), label, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        tx = cx + 7.5 * scale * ss - tw / 2.0
        ty = cy - th / 2.0 - bbox[1]
        d.text((tx, ty), label, font=font, fill=TEXT_COLOR)

        check_cx = tx - 12.0 * scale * ss
        s = 4.6 * scale * ss
        pts = [
            (check_cx - s * 1.0, cy + s * 0.05),
            (check_cx - s * 0.25, cy + s * 0.8),
            (check_cx + s * 1.05, cy - s * 0.75),
        ]
        d.line(pts, fill=(DONE_COLOR[0], DONE_COLOR[1], DONE_COLOR[2], 255), width=max(2, int(round(2.0 * scale * ss))), joint="curve")

    elif state == "error":
        label = (error_text or "Failed")[:16]
        font = _load_font(max(9, int(round(10.5 * scale * ss))), bold=True)
        bbox = d.textbbox((0, 0), label, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        tx = cx + 6.0 * scale * ss - tw / 2.0
        ty = cy - th / 2.0 - bbox[1]
        d.text((tx, ty), label, font=font, fill=(252, 224, 224, 245))
        dr = 3.2 * scale * ss
        dx = tx - 10.0 * scale * ss
        d.ellipse((dx - dr, cy - dr, dx + dr, cy + dr), fill=(ERR_COLOR[0], ERR_COLOR[1], ERR_COLOR[2], 255))

    return canvas.resize((win_w, win_h), Image.Resampling.LANCZOS)


# --- Win32 layered window plumbing ---

# Use private WinDLL instances so our argtypes never collide with pynput/pystray.
user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t

WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, WPARAM, LPARAM)

WS_POPUP = 0x80000000
WS_EX_LAYERED = 0x00080000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_TIMER = 0x0113
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_MOUSELEAVE = 0x02A3
WM_MOUSEACTIVATE = 0x0021
WM_COMMAND = 0x0111
WM_APP_QUIT = 0x8001

MA_NOACTIVATE = 3
SW_SHOWNOACTIVATE = 4
ULW_ALPHA = 0x02
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
BI_RGB = 0
DIB_RGB_COLORS = 0
SM_CXSCREEN = 0
IDC_HAND = 32649
TME_LEAVE = 0x00000002
MF_STRING = 0x0000
MF_GRAYED = 0x0001
MF_CHECKED = 0x0008
MF_POPUP = 0x0010
MF_SEPARATOR = 0x0800
TPM_RETURNCMD = 0x0100
TPM_NONOTIFY = 0x0080
TPM_RIGHTBUTTON = 0x0002

_MENU_SETTINGS = 1001
_MENU_CENTER = 1002
_MENU_EXIT = 1003
_MENU_STYLE_BASE = 2000
_MENU_HIST_BASE = 3000
_STYLE_ITEMS = (("natural", "Natural"), ("concise", "Concise"), ("formal", "Formal"), ("raw", "Raw"))


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.UINT),
        ("style", wt.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE),
        ("hIcon", wt.HICON),
        ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
        ("hIconSm", wt.HICON),
    ]


class _POINT(ctypes.Structure):
    _fields_ = [("x", wt.LONG), ("y", wt.LONG)]


class _SIZE(ctypes.Structure):
    _fields_ = [("cx", wt.LONG), ("cy", wt.LONG)]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD),
        ("biWidth", wt.LONG),
        ("biHeight", wt.LONG),
        ("biPlanes", wt.WORD),
        ("biBitCount", wt.WORD),
        ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD),
        ("biXPelsPerMeter", wt.LONG),
        ("biYPelsPerMeter", wt.LONG),
        ("biClrUsed", wt.DWORD),
        ("biClrImportant", wt.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wt.HWND),
        ("message", wt.UINT),
        ("wParam", WPARAM),
        ("lParam", LPARAM),
        ("time", wt.DWORD),
        ("pt", _POINT),
    ]


class _TRACKMOUSEEVENT(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("hwndTrack", wt.HWND),
        ("dwHoverTime", wt.DWORD),
    ]


# Configure 64-bit safe ctypes signatures
user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, WPARAM, LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
user32.RegisterClassExW.restype = wt.ATOM
user32.CreateWindowExW.argtypes = [
    wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
]
user32.CreateWindowExW.restype = wt.HWND
user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
user32.ShowWindow.restype = wt.BOOL
user32.DestroyWindow.argtypes = [wt.HWND]
user32.DestroyWindow.restype = wt.BOOL
user32.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, ctypes.c_void_p]
user32.SetTimer.restype = ctypes.c_size_t
user32.KillTimer.argtypes = [wt.HWND, ctypes.c_size_t]
user32.KillTimer.restype = wt.BOOL
user32.GetMessageW.argtypes = [ctypes.POINTER(_MSG), wt.HWND, wt.UINT, wt.UINT]
user32.GetMessageW.restype = wt.BOOL
user32.TranslateMessage.argtypes = [ctypes.POINTER(_MSG)]
user32.TranslateMessage.restype = wt.BOOL
user32.DispatchMessageW.argtypes = [ctypes.POINTER(_MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, WPARAM, LPARAM]
user32.PostMessageW.restype = wt.BOOL
user32.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
user32.GetCursorPos.restype = wt.BOOL
user32.SetCapture.argtypes = [wt.HWND]
user32.SetCapture.restype = wt.HWND
user32.ReleaseCapture.argtypes = []
user32.ReleaseCapture.restype = wt.BOOL
user32.TrackMouseEvent.argtypes = [ctypes.POINTER(_TRACKMOUSEEVENT)]
user32.TrackMouseEvent.restype = wt.BOOL
user32.LoadCursorW.argtypes = [wt.HINSTANCE, wt.LPCWSTR]
user32.LoadCursorW.restype = wt.HANDLE
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int
user32.GetDC.argtypes = [wt.HWND]
user32.GetDC.restype = wt.HDC
user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
user32.ReleaseDC.restype = ctypes.c_int
user32.UpdateLayeredWindow.argtypes = [
    wt.HWND, wt.HDC, ctypes.POINTER(_POINT), ctypes.POINTER(_SIZE),
    wt.HDC, ctypes.POINTER(_POINT), wt.COLORREF,
    ctypes.POINTER(_BLENDFUNCTION), wt.DWORD,
]
user32.UpdateLayeredWindow.restype = wt.BOOL
user32.CreatePopupMenu.argtypes = []
user32.CreatePopupMenu.restype = wt.HMENU
user32.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
user32.AppendMenuW.restype = wt.BOOL
user32.TrackPopupMenu.argtypes = [wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, wt.LPVOID]
user32.TrackPopupMenu.restype = wt.BOOL
user32.DestroyMenu.argtypes = [wt.HMENU]
user32.DestroyMenu.restype = wt.BOOL
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.SetForegroundWindow.restype = wt.BOOL

gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
gdi32.CreateCompatibleDC.restype = wt.HDC
gdi32.DeleteDC.argtypes = [wt.HDC]
gdi32.DeleteDC.restype = wt.BOOL
gdi32.CreateDIBSection.argtypes = [
    wt.HDC, ctypes.POINTER(_BITMAPINFO), wt.UINT,
    ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD,
]
gdi32.CreateDIBSection.restype = wt.HBITMAP
gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
gdi32.SelectObject.restype = wt.HGDIOBJ
gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
gdi32.DeleteObject.restype = wt.BOOL

kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
kernel32.GetModuleHandleW.restype = wt.HINSTANCE


def _get_dpi_scale(hwnd: int = 0) -> float:
    try:
        if hasattr(user32, "GetDpiForWindow") and hwnd:
            user32.GetDpiForWindow.argtypes = [wt.HWND]
            user32.GetDpiForWindow.restype = wt.UINT
            dpi = user32.GetDpiForWindow(hwnd)
            if dpi > 0:
                return max(1.0, min(2.5, dpi / 96.0))
        if hasattr(user32, "GetDpiForSystem"):
            user32.GetDpiForSystem.argtypes = []
            user32.GetDpiForSystem.restype = wt.UINT
            dpi = user32.GetDpiForSystem()
            if dpi > 0:
                return max(1.0, min(2.5, dpi / 96.0))
    except Exception:
        pass
    return 1.0


def _to_premultiplied_bgra(img: Image.Image) -> bytes:
    """Convert straight RGBA Pillow image to premultiplied 32-bit BGRA bytes."""
    arr = np.asarray(img, dtype=np.uint16)
    alpha = arr[..., 3:4]
    rgb_pre = (arr[..., :3] * alpha + 127) // 255
    bgra = np.empty_like(arr, dtype=np.uint8)
    bgra[..., 0] = rgb_pre[..., 2].astype(np.uint8)  # B
    bgra[..., 1] = rgb_pre[..., 1].astype(np.uint8)  # G
    bgra[..., 2] = rgb_pre[..., 0].astype(np.uint8)  # R
    bgra[..., 3] = arr[..., 3].astype(np.uint8)      # A
    return bgra.tobytes()


class StatusNotch:
    """Persistent MacBook-style top-attached notch using native Win32 rendering."""

    def __init__(
        self,
        level_provider: Optional[Callable[[], float]] = None,
        on_click: Optional[Callable[[], None]] = None,
        on_exit: Optional[Callable[[], None]] = None,
        get_history: Optional[Callable[[], list[str]]] = None,
        on_copy_history: Optional[Callable[[str], None]] = None,
        get_style: Optional[Callable[[], str]] = None,
        on_set_style: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._level_provider = level_provider
        self._on_click = on_click
        self._on_exit = on_exit
        self._get_history = get_history
        self._on_copy_history = on_copy_history
        self._get_style = get_style
        self._on_set_style = on_set_style

        self._lock = threading.Lock()
        self._state = "idle"
        self._error_text = ""
        self._deadline: Optional[float] = None
        self._closed = False
        self._thread: Optional[threading.Thread] = None
        self._hwnd: int = 0
        self._wndproc_ref = None

        # Animation state (Win32 thread)
        self._size = (float(STATES["idle"]["size"][0]), float(STATES["idle"]["size"][1]))
        self._br = float(STATES["idle"]["radius"])
        self._er = float(STATES["idle"]["ear"])
        self._hover = False
        self._hover_amt = 0.0
        self._tracking_leave = False
        self._t0 = time.monotonic()
        self._last_tick = self._t0
        self._last_sig = None

        # Positioning & drag state
        self._cx = 0.0
        self._scale = 1.0
        self._win_w = 0
        self._win_h = 0
        self._press_pt: Optional[Tuple[int, int]] = None
        self._press_t = 0.0
        self._drag_cx0 = 0.0

        # Reusable GDI surface
        self._mem_dc = 0
        self._dib = 0
        self._dib_bits = ctypes.c_void_p()
        self._old_bmp = 0

    # --- Public API (thread-safe) ---

    def start(self) -> None:
        if self._thread is not None or self._closed:
            return
        self._thread = threading.Thread(target=self._run_window, daemon=True, name="notch-ui")
        self._thread.start()

    def set_state(self, state: str, message: str = "") -> None:
        if state not in STATES:
            state = "idle"
        with self._lock:
            self._state = state
            self._error_text = message if state == "error" else ""
            delay = _STATE_DEADLINE.get(state)
            self._deadline = time.monotonic() + delay if delay else None

    def center(self) -> None:
        try:
            screen_w = user32.GetSystemMetrics(SM_CXSCREEN)
            if screen_w > 0:
                self._cx = screen_w / 2.0
                self._last_sig = None
        except Exception:
            pass

    def close(self) -> None:
        self._closed = True
        hwnd = self._hwnd
        if hwnd:
            try:
                user32.PostMessageW(hwnd, WM_APP_QUIT, 0, 0)
            except Exception:
                pass

    # --- Internal helpers ---

    def _level(self) -> float:
        try:
            v = float(self._level_provider()) if self._level_provider else 0.0
        except Exception:
            v = 0.0
        return max(0.0, min(1.0, v))

    def _init_surface(self) -> None:
        screen_dc = user32.GetDC(None)
        self._mem_dc = gdi32.CreateCompatibleDC(screen_dc)
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = self._win_w
        bmi.bmiHeader.biHeight = -self._win_h  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB
        self._dib = gdi32.CreateDIBSection(
            screen_dc, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(self._dib_bits), None, 0
        )
        self._old_bmp = gdi32.SelectObject(self._mem_dc, self._dib)
        user32.ReleaseDC(None, screen_dc)

    def _free_surface(self) -> None:
        if self._mem_dc and self._old_bmp:
            gdi32.SelectObject(self._mem_dc, self._old_bmp)
            self._old_bmp = 0
        if self._dib:
            gdi32.DeleteObject(self._dib)
            self._dib = 0
        if self._mem_dc:
            gdi32.DeleteDC(self._mem_dc)
            self._mem_dc = 0

    def _push_frame(self, img: Image.Image) -> None:
        if not self._hwnd or not self._mem_dc or not self._dib_bits.value:
            return
        bgra = _to_premultiplied_bgra(img)
        ctypes.memmove(self._dib_bits.value, bgra, len(bgra))

        win_x = int(round(self._cx - self._win_w / 2.0))
        pt_dst = _POINT(win_x, 0)
        sz = _SIZE(self._win_w, self._win_h)
        pt_src = _POINT(0, 0)
        blend = _BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)

        screen_dc = user32.GetDC(None)
        user32.UpdateLayeredWindow(
            self._hwnd,
            screen_dc,
            ctypes.byref(pt_dst),
            ctypes.byref(sz),
            self._mem_dc,
            ctypes.byref(pt_src),
            0,
            ctypes.byref(blend),
            ULW_ALPHA,
        )
        user32.ReleaseDC(None, screen_dc)

    def _tick(self) -> None:
        if self._closed or not self._hwnd:
            return
        now = time.monotonic()
        dt = max(0.001, min(0.1, now - self._last_tick))
        self._last_tick = now

        with self._lock:
            if self._deadline is not None and now >= self._deadline and self._state in _STATE_DEADLINE:
                self._state = "idle"
                self._error_text = ""
                self._deadline = None
            state = self._state
            err_text = self._error_text

        visual_state = "hover" if (state == "idle" and self._hover) else state
        spec = STATES[visual_state]
        target_w, target_h = float(spec["size"][0]), float(spec["size"][1])
        target_br, target_er = float(spec["radius"]), float(spec["ear"])

        # Adapt width if error message is slightly longer
        if state == "error" and err_text:
            target_w = max(target_w, min(220.0, 68.0 + len(err_text) * 7.2))

        self._size = approach_size(self._size, (target_w, target_h), dt)
        self._br = approach(self._br, target_br, dt, speed=18.0)
        self._er = approach(self._er, target_er, dt, speed=18.0)
        self._hover_amt = approach(self._hover_amt, 1.0 if self._hover else 0.0, dt, speed=14.0)

        lvl = self._level() if state == "listening" else 0.0
        animating = (
            state in ("listening", "processing")
            or abs(self._size[0] - target_w) > 0.2
            or abs(self._size[1] - target_h) > 0.2
            or abs(self._hover_amt - (1.0 if self._hover else 0.0)) > 0.01
        )
        sig = (
            state,
            err_text,
            round(self._size[0], 1),
            round(self._size[1], 1),
            round(self._hover_amt, 2),
            round(self._cx, 1),
            round(lvl, 2),
        )
        if not animating and sig == self._last_sig:
            return
        self._last_sig = sig

        img = render_notch_image(
            self._win_w,
            self._win_h,
            self._size[0],
            self._size[1],
            self._br,
            self._er,
            state,
            now - self._t0,
            lvl,
            self._hover_amt,
            self._scale,
            error_text=err_text,
        )
        self._push_frame(img)

    def _show_context_menu(self) -> None:
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        style_menu = None
        hist_menu = None
        history_items: list[str] = []
        try:
            user32.AppendMenuW(menu, MF_STRING, _MENU_SETTINGS, "Settings…")

            # Style preset submenu
            if self._on_set_style is not None:
                style_menu = user32.CreatePopupMenu()
                current_style = self._get_style() if self._get_style else "natural"
                for idx, (key, label) in enumerate(_STYLE_ITEMS):
                    flags = MF_STRING | (MF_CHECKED if key == current_style else 0)
                    user32.AppendMenuW(style_menu, flags, _MENU_STYLE_BASE + idx, label)
                user32.AppendMenuW(menu, MF_POPUP, ctypes.cast(style_menu, ctypes.c_void_p).value or 0, "Style")

            # Recent dictations submenu (last 3 entries)
            if self._get_history is not None:
                hist_menu = user32.CreatePopupMenu()
                try:
                    history_items = list(self._get_history())[:3]
                except Exception:
                    history_items = []
                if history_items:
                    for idx, item in enumerate(history_items):
                        preview = " ".join(item.split())
                        if len(preview) > 40:
                            preview = preview[:39] + "…"
                        user32.AppendMenuW(hist_menu, MF_STRING, _MENU_HIST_BASE + idx, preview)
                else:
                    user32.AppendMenuW(hist_menu, MF_STRING | MF_GRAYED, 0, "(No recent dictations)")
                user32.AppendMenuW(menu, MF_POPUP, ctypes.cast(hist_menu, ctypes.c_void_p).value or 0, "Recent (Copy)")

            user32.AppendMenuW(menu, MF_STRING, _MENU_CENTER, "Center Notch")
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, MF_STRING, _MENU_EXIT, "Exit")

            pt = _POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(self._hwnd)
            cmd = user32.TrackPopupMenu(
                menu, TPM_RETURNCMD | TPM_NONOTIFY | TPM_RIGHTBUTTON, pt.x, pt.y, 0, self._hwnd, None
            )
            if cmd == _MENU_SETTINGS and self._on_click:
                self._on_click()
            elif cmd == _MENU_CENTER:
                self.center()
            elif cmd == _MENU_EXIT and self._on_exit:
                self._on_exit()
            elif _MENU_STYLE_BASE <= cmd < _MENU_STYLE_BASE + len(_STYLE_ITEMS) and self._on_set_style:
                style_key = _STYLE_ITEMS[cmd - _MENU_STYLE_BASE][0]
                self._on_set_style(style_key)
            elif _MENU_HIST_BASE <= cmd < _MENU_HIST_BASE + len(history_items) and self._on_copy_history:
                self._on_copy_history(history_items[cmd - _MENU_HIST_BASE])
        finally:
            user32.DestroyMenu(menu)

    def _hit_body(self) -> bool:
        """Check if pointer is inside the visible notch body (not empty shadow padding)."""
        pt = _POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        half_w = (self._size[0] * 0.5 + 10.0) * self._scale
        max_y = (self._size[1] + 6.0) * self._scale
        return abs(pt.x - self._cx) <= half_w and 0 <= pt.y <= max_y

    def _run_window(self) -> None:
        hinst = kernel32.GetModuleHandleW(None)
        class_name = f"NotchVoice_{id(self)}"

        def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == WM_MOUSEACTIVATE:
                return MA_NOACTIVATE
            if msg == WM_TIMER:
                self._tick()
                return 0
            if msg == WM_MOUSEMOVE:
                if not self._tracking_leave:
                    tme = _TRACKMOUSEEVENT(
                        cbSize=ctypes.sizeof(_TRACKMOUSEEVENT),
                        dwFlags=TME_LEAVE,
                        hwndTrack=hwnd,
                        dwHoverTime=0,
                    )
                    user32.TrackMouseEvent(ctypes.byref(tme))
                    self._tracking_leave = True
                if self._press_pt is not None:
                    pt = _POINT()
                    user32.GetCursorPos(ctypes.byref(pt))
                    screen_w = user32.GetSystemMetrics(SM_CXSCREEN)
                    pad = (self._size[0] * 0.5 + 16.0) * self._scale
                    self._cx = max(pad, min(screen_w - pad, self._drag_cx0 + (pt.x - self._press_pt[0])))
                    self._last_sig = None
                else:
                    self._hover = self._hit_body()
                return 0
            if msg == WM_MOUSELEAVE:
                self._tracking_leave = False
                self._hover = False
                return 0
            if msg == WM_LBUTTONDOWN:
                if not self._hit_body():
                    return 0
                pt = _POINT()
                user32.GetCursorPos(ctypes.byref(pt))
                self._press_pt = (pt.x, pt.y)
                self._press_t = time.monotonic()
                self._drag_cx0 = self._cx
                user32.SetCapture(hwnd)
                return 0
            if msg == WM_LBUTTONUP:
                if self._press_pt is not None:
                    user32.ReleaseCapture()
                    pt = _POINT()
                    user32.GetCursorPos(ctypes.byref(pt))
                    kind = click_or_drag(self._press_pt, (pt.x, pt.y), time.monotonic() - self._press_t)
                    self._press_pt = None
                    if kind == "click" and self._on_click:
                        try:
                            self._on_click()
                        except Exception:
                            pass
                return 0
            if msg == WM_RBUTTONUP:
                if self._hit_body():
                    self._show_context_menu()
                return 0
            if msg == WM_APP_QUIT or msg == WM_CLOSE:
                user32.KillTimer(hwnd, 1)
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                self._free_surface()
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._wndproc_ref = WNDPROC(_wnd_proc)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.style = 0
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.hCursor = user32.LoadCursorW(None, ctypes.cast(IDC_HAND, wt.LPCWSTR))
        wc.lpszClassName = class_name
        user32.RegisterClassExW(ctypes.byref(wc))

        self._scale = _get_dpi_scale()
        self._win_w = int(round((MAX_NOTCH_W + SHADOW_PAD_X * 2) * self._scale))
        self._win_h = int(round((MAX_NOTCH_H + SHADOW_PAD_B) * self._scale))
        screen_w = user32.GetSystemMetrics(SM_CXSCREEN)
        self._cx = screen_w / 2.0

        ex_style = WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        hwnd = user32.CreateWindowExW(
            ex_style,
            class_name,
            "NotchVoice",
            WS_POPUP,
            int(round(self._cx - self._win_w / 2.0)),
            0,
            self._win_w,
            self._win_h,
            None,
            None,
            hinst,
            None,
        )
        if not hwnd:
            return
        self._hwnd = hwnd
        self._scale = _get_dpi_scale(hwnd)
        self._init_surface()
        self._tick()
        user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
        user32.SetTimer(hwnd, 1, FRAME_INTERVAL_MS, None)

        msg = _MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        self._hwnd = 0
