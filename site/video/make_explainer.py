#!/usr/bin/env python3
"""Taset Neo install explainer: a silent, captioned 1080p video drawn entirely in code.

    python make_explainer.py --out taset-explainer.mp4      # the whole video
    python make_explainer.py --preview 6                    # only scene 6 (1-based), quickly
    python make_explainer.py --list                         # scene numbers, ids and start times
    python make_explainer.py --frame 31.5 --png still.png   # one still frame, no ffmpeg needed

Needs: pillow, imageio-ffmpeg (bundles the ffmpeg binary). See README.md.

To change wording or timing, edit SCENES at the bottom. Every scene is a dict of data
(text, captions, duration) plus the name of a small draw function. Times inside a scene
are seconds from that scene's start.
"""
import argparse
import math
import os
import subprocess
import sys
from functools import lru_cache

from PIL import Image, ImageChops, ImageDraw, ImageFont

W, H, FPS = 1920, 1080, 30

# Dark palette of apps/neo-site/index.html (:root inside prefers-color-scheme:dark), used exactly.
CANVAS = (0x1A, 0x18, 0x14)
SURFACE = (0x22, 0x1F, 0x1A)
FIELD = (0x1E, 0x1B, 0x17)
INK = (0xEF, 0xE7, 0xD8)
SOFT = (0xD6, 0xCD, 0xBD)
MUTED = (0xAD, 0xA3, 0x93)
LINE = (0x2F, 0x2B, 0x24)
LINE_STRONG = (0x43, 0x3D, 0x33)
GREEN = (0x9A, 0xC2, 0xA3)       # --accent: done / on
GREEN_SOFT = (0x24, 0x30, 0x29)  # --accent-soft
AMBER = (0xE0, 0xB6, 0x6C)       # --warn: the pointer colour (ring, progress, emphasis)
SHADOW = (0x0E, 0x0D, 0x0B)


def mix(a, b, t):
    t = max(0.0, min(1.0, t))
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


AMBER_SOFT = mix(SURFACE, AMBER, 0.20)

# ---------------------------------------------------------------- motion

def clamp(x, lo=0.0, hi=1.0):
    return lo if x < lo else hi if x > hi else x


def ease(x):
    """Ease in and out (cubic)."""
    x = clamp(x)
    return 4 * x * x * x if x < 0.5 else 1 - (-2 * x + 2) ** 3 / 2


def seg(t, a, b):
    """0 before a, 1 after b, eased in between."""
    return ease((t - a) / (b - a)) if b > a else float(t >= b)


def along(keys, t):
    """Position on a path of (time, x, y) keyframes, eased between each pair."""
    if t <= keys[0][0]:
        return keys[0][1], keys[0][2]
    for (t0, x0, y0), (t1, x1, y1) in zip(keys, keys[1:]):
        if t <= t1:
            p = seg(t, t0, t1)
            return x0 + (x1 - x0) * p, y0 + (y1 - y0) * p
    return keys[-1][1], keys[-1][2]


# ---------------------------------------------------------------- fonts

FONT_FILES = {
    "sans": ["/System/Library/Fonts/SFNS.ttf", "/System/Library/Fonts/Helvetica.ttc",
             "/System/Library/Fonts/Supplemental/Arial.ttf"],
    "serif": ["/System/Library/Fonts/Supplemental/Iowan Old Style.ttc", "/System/Library/Fonts/Supplemental/Charter.ttc",
              "/System/Library/Fonts/Supplemental/Georgia.ttf", "/System/Library/Fonts/SFNS.ttf"],
    "mono": ["/System/Library/Fonts/SFNSMono.ttf", "/System/Library/Fonts/Menlo.ttc",
             "/System/Library/Fonts/Supplemental/Courier New.ttf"],
}
STYLES = {"sans": ("sans", "Regular"), "semi": ("sans", "Semibold"), "bold": ("sans", "Bold"),
          "serif": ("serif", None), "mono": ("mono", "Regular"), "monob": ("mono", "Semibold")}


@lru_cache(maxsize=None)
def font(style, size):
    family, weight = STYLES[style]
    for path in FONT_FILES[family]:
        if not os.path.exists(path):
            continue
        try:
            f = ImageFont.truetype(path, size)
        except OSError:
            continue
        if weight:
            try:  # variable system fonts carry their weights by name; fixed fonts just stay regular
                f.set_variation_by_name(weight)
            except Exception:
                pass
        return f
    return ImageFont.load_default(size)


def wrap(text, f, width):
    lines = []
    for para in text.split("\n"):
        line = ""
        for word in para.split(" "):
            trial = f"{line} {word}".strip()
            if line and f.getlength(trial) > width:
                lines.append(line)
                line = word
            else:
                line = trial
        lines.append(line)
    return lines


# ---------------------------------------------------------------- drawing primitives

SS = 4  # supersampling for smooth edges on shapes


@lru_cache(maxsize=2048)
def rr_mask(w, h, r):
    big = Image.new("L", (w * SS, h * SS), 0)
    ImageDraw.Draw(big).rounded_rectangle((0, 0, w * SS - 1, h * SS - 1), radius=r * SS, fill=255)
    return big.resize((w, h), Image.LANCZOS)


@lru_cache(maxsize=2048)
def ring_mask(w, h, r, width):
    inner = Image.new("L", (w, h), 0)
    if w > 2 * width and h > 2 * width:
        inner.paste(rr_mask(w - 2 * width, h - 2 * width, max(r - width, 0)), (width, width))
    return ImageChops.subtract(rr_mask(w, h, r), inner)


def _dim(mask, alpha):
    return mask if alpha >= 0.999 else mask.point(lambda v: int(v * alpha))


class Frame:
    def __init__(self):
        self.img = Image.new("RGB", (W, H), CANVAS)
        self.d = ImageDraw.Draw(self.img)

    def fade(self, p, fn, box=None):
        """Draw fn() at opacity p (anything it draws inside box)."""
        if p <= 0.004:
            return
        if p >= 0.996:
            fn()
            return
        box = box or (0, 0, W, H)
        before = self.img.crop(box)
        fn()
        self.img.paste(Image.blend(before, self.img.crop(box), p), box[:2])

    def rect(self, box, r, fill, alpha=1.0):
        x0, y0, x1, y1 = (int(round(v)) for v in box)
        if x1 > x0 and y1 > y0 and alpha > 0.004:
            r = min(r, (x1 - x0) // 2, (y1 - y0) // 2)
            self.img.paste(fill, (x0, y0), _dim(rr_mask(x1 - x0, y1 - y0, r), alpha))

    def stroke(self, box, r, colour, width=2, alpha=1.0):
        x0, y0, x1, y1 = (int(round(v)) for v in box)
        if x1 > x0 and y1 > y0 and alpha > 0.004:
            r = min(r, (x1 - x0) // 2, (y1 - y0) // 2)
            self.img.paste(colour, (x0, y0), _dim(ring_mask(x1 - x0, y1 - y0, r, width), alpha))

    def dot(self, cx, cy, radius, fill, alpha=1.0):
        self.rect((cx - radius, cy - radius, cx + radius, cy + radius), radius, fill, alpha)

    def poly(self, pts, fill):
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        x0, y0 = int(math.floor(min(xs))) - 1, int(math.floor(min(ys))) - 1
        w, h = int(math.ceil(max(xs))) - x0 + 2, int(math.ceil(max(ys))) - y0 + 2
        big = Image.new("L", (w * SS, h * SS), 0)
        ImageDraw.Draw(big).polygon([((x - x0) * SS, (y - y0) * SS) for x, y in pts], fill=255)
        self.img.paste(fill, (x0, y0), big.resize((w, h), Image.LANCZOS))

    def text(self, xy, s, style, size, fill=INK, anchor="lm"):
        self.d.text(xy, s, font=font(style, size), fill=fill, anchor=anchor)

    def spans(self, x, y, parts, style, size, limit=None):
        """Pieces of (text, colour) on one line; limit shows only the first N characters. Returns the end x."""
        f = font(style, size)
        for s, colour in parts:
            if limit is not None:
                s = s[:max(limit, 0)]
                limit -= len(s)
            if s:
                self.d.text((x, y), s, font=f, fill=colour, anchor="lm")
                x += f.getlength(s)
        return x

    def lines(self, cx, cy, lines, style, size, fill=INK, gap=1.34):
        """Centred lines, the block centred on cy."""
        step = size * gap
        top = cy - step * (len(lines) - 1) / 2
        for i, line in enumerate(lines):
            self.text((cx, top + i * step), line, style, size, fill, "mm")


# ---------------------------------------------------------------- shared furniture

CAPTION_BOX = (0, 806, W, 1050)
STAGE = (210, 120, 1710, 780)  # where mock windows live


def chrome(fr, progress, bare=False):
    """Brand and the progress bar: always on top, never faded."""
    if not bare:
        fr.text((64, 56), "Taset Neo", "serif", 34, SOFT)
    fr.d.rectangle((0, H - 8, W, H), fill=LINE)
    fr.d.rectangle((0, H - 8, int(W * clamp(progress)), H), fill=AMBER)


def step_pill(fr, label):
    f = font("semi", 28)
    w = int(f.getlength(label)) + 52
    box = (W - 64 - w, 30, W - 64, 82)
    fr.rect(box, 26, SURFACE)
    fr.stroke(box, 26, LINE_STRONG, 2)
    fr.text(((box[0] + box[2]) // 2, 56), label, "semi", 28, AMBER, "mm")


def captions(fr, t, items, size=46):
    """items: [(start_second, text)]. Each fades in, and out just before the next one."""
    f = font("semi", size)
    for i, (start, text) in enumerate(items):
        p = seg(t, start, start + 0.45)
        if i + 1 < len(items):
            p *= 1 - seg(t, items[i + 1][0] - 0.35, items[i + 1][0])
        if p <= 0.004:
            continue
        lines = wrap(text, f, 1640)
        rise = (1 - seg(t, start, start + 0.45)) * 14
        fr.fade(p, lambda: fr.lines(W // 2, 928 + rise, lines, "semi", size), CAPTION_BOX)


def window(fr, box, title, fill=SURFACE):
    x0, y0, x1, y1 = box
    fr.rect((x0 - 4, y0 + 8, x1 + 4, y1 + 22), 26, SHADOW, 0.55)
    fr.rect(box, 18, fill)
    fr.stroke(box, 18, LINE_STRONG, 2)
    for i in range(3):
        fr.dot(x0 + 34 + i * 30, y0 + 29, 9, LINE_STRONG)
    fr.text(((x0 + x1) // 2, y0 + 29), title, "semi", 26, MUTED, "mm")
    fr.d.line((x0 + 2, y0 + 58, x1 - 2, y0 + 58), fill=LINE, width=2)


def button(fr, box, label, pressed=0.0, strong=False, dim=0.0):
    fill = mix(LINE_STRONG, AMBER, 0.55 * pressed) if not strong else mix(INK, AMBER, pressed)
    fr.rect(box, 14, mix(fill, SURFACE, 0.45 * dim))
    colour = CANVAS if strong else mix(INK, MUTED, dim)
    fr.text(((box[0] + box[2]) // 2, (box[1] + box[3]) // 2), label, "semi", 30, colour, "mm")


def toggle(fr, x, y, p, dim=False):
    """A switch 84 x 48 with its top-left at (x, y); p runs 0 (off) to 1 (on, green)."""
    fr.rect((x, y, x + 84, y + 48), 24, mix(LINE_STRONG, GREEN, p))
    fr.dot(x + 24 + 36 * p, y + 24, 19, MUTED if dim else INK)


def ring(fr, box, t, on, off=None, pad=12, radius=20):
    """The moving highlight: an amber ring around the control being described."""
    p = seg(t, on, on + 0.4) * (1 - (seg(t, off, off + 0.3) if off is not None else 0))
    if p <= 0.004:
        return
    grow = (1 - seg(t, on, on + 0.4)) * 16
    pulse = 0.5 + 0.5 * math.sin((t - on) * 2 * math.pi / 1.6)
    b = (box[0] - pad - grow, box[1] - pad - grow, box[2] + pad + grow, box[3] + pad + grow)
    halo = 7 + 5 * pulse
    fr.stroke((b[0] - halo, b[1] - halo, b[2] + halo, b[3] + halo), radius + int(halo), AMBER, 3, 0.28 * p * (1 - 0.5 * pulse))
    fr.stroke(b, radius, AMBER, 5, p)


@lru_cache(maxsize=1)
def pointer_sprite():
    """A plain arrow pointer drawn here (no system artwork)."""
    scale, pad = 2.5, 4
    shape = [(0, 0), (0, 17.5), (4.6, 13.4), (7.6, 20.4), (10.4, 19.2), (7.4, 12.4), (13, 12.4)]
    w, h = int(13 * scale) + 2 * pad, int(20.4 * scale) + 2 * pad
    big = Image.new("RGBA", (w * SS, h * SS), (0, 0, 0, 0))
    pts = [((x * scale + pad) * SS, (y * scale + pad) * SS) for x, y in shape]
    ImageDraw.Draw(big).polygon(pts, fill=INK + (255,), outline=SHADOW + (255,), width=SS * 2)
    return big.resize((w, h), Image.LANCZOS), pad


def pointer(fr, pos, t, clicks=(), show=0.0, hide=None):
    """The cursor, with a ripple at each click time."""
    p = seg(t, show, show + 0.3) * (1 - (seg(t, hide, hide + 0.3) if hide is not None else 0))
    if p <= 0.004:
        return
    x, y = pos
    for c in clicks:
        k = (t - c) / 0.5
        if 0 <= k <= 1:
            rad = int(10 + 34 * ease(k))
            fr.stroke((x - rad, y - rad, x + rad, y + rad), rad, AMBER, 4, (1 - k) * 0.9)
    sprite, pad = pointer_sprite()
    fr.img.paste(sprite, (int(x) - pad, int(y) - pad), _dim(sprite.getchannel("A"), p))


def check(fr, cx, cy, radius, p):
    """A circle that turns from an empty outline to green with a tick."""
    fr.dot(cx, cy, radius, mix(SURFACE, GREEN, p))
    if p < 0.6:
        fr.stroke((cx - radius, cy - radius, cx + radius, cy + radius), radius, LINE_STRONG, 2, 1 - p / 0.6)
    if p > 0.4:
        fr.text((cx, cy + 1), "✓", "bold", int(radius * 1.25), mix(GREEN, CANVAS, (p - 0.4) / 0.6), "mm")


# ---------------------------------------------------------------- text scenes

def draw_title(fr, t, sc):
    for i, (key, style, size, colour, y) in enumerate((
            ("title", "serif", 156, INK, 392), ("subtitle", "sans", 56, SOFT, 560), ("small", "sans", 38, MUTED, 668))):
        start = 0.25 + i * 0.55
        p, rise = seg(t, start, start + 0.6), (1 - seg(t, start, start + 0.6)) * 22
        colour = AMBER if (key == "subtitle" and sc.get("subtitle_mono")) else colour
        style = "mono" if (key == "subtitle" and sc.get("subtitle_mono")) else style
        fr.fade(p, lambda: fr.text((W // 2, y + rise), sc[key], style, size, colour, "mm"), (0, y - 130, W, y + 130))
    p = seg(t, 0.25, 0.9)
    fr.d.rectangle((W // 2 - 60 * p, 484, W // 2 + 60 * p, 487), fill=AMBER)


def draw_header(fr, t, sc):
    p, rise = seg(t, 0.15, 0.7), (1 - seg(t, 0.15, 0.7)) * 22
    fr.fade(p, lambda: fr.text((W // 2, 500 + rise), sc["text"], "serif", 104, INK, "mm"), (0, 380, W, 640))
    fr.d.rectangle((W // 2 - 70 * p, 598, W // 2 + 70 * p, 601), fill=AMBER)


def draw_points(fr, t, sc):
    """A heading and short lines that arrive one by one. A point may be a list of (text, style, colour) pieces."""
    head = wrap(sc["heading"], font("serif", 76), 1500)
    p = seg(t, 0.2, 0.8)
    fr.fade(p, lambda: fr.lines(W // 2, 250 + (1 - p) * 18, head, "serif", 76, gap=1.22), (0, 120, W, 400))
    size, f = 46, font("sans", 46)
    points = [pt if isinstance(pt, list) else [(pt, "sans", INK)] for pt in sc["points"]]
    widths = [sum(font(st, size).getlength(s) for s, st, _ in pt) for pt in points]
    left = (W - (max(widths) + 84)) // 2
    for i, pt in enumerate(points):
        start = sc["first"] + i * sc["every"]
        y = 500 + i * 112
        q = seg(t, start, start + 0.55)

        def row(y=y, pt=pt, q=q, start=start):
            x = left + 84 - (1 - q) * 30
            check(fr, left + 26 - (1 - q) * 30, y, 26, seg(t, start + 0.35, start + 0.85))
            for s, st, colour in pt:
                fr.text((x, y), s, st, size, colour)
                x += font(st, size).getlength(s)
        fr.fade(q, row, (0, y - 50, W, y + 50))


# ---------------------------------------------------------------- Option A: the Mac app

def draw_dmg(fr, t, sc):
    """A disk-image window with two items; the pointer double-clicks the first."""
    step_pill(fr, sc["step"])
    box = (430, 170, 1490, 740)
    window(fr, box, sc["window_title"])
    centres = [(760, 420), (1160, 420)]
    opened = seg(t, 3.5, 3.8)
    # item 1: the installer
    cx, cy = centres[0]
    sel = (cx - 200, cy - 130, cx + 200, cy + 190)
    fr.rect(sel, 22, AMBER_SOFT, opened)
    icon = (cx - 82, cy - 96, cx + 82, cy + 68)
    fr.rect(icon, 34, mix(SURFACE, AMBER, 0.16))
    fr.stroke(icon, 34, AMBER, 4)
    fr.rect((cx - 9, cy - 62, cx + 9, cy - 6), 4, AMBER)
    fr.poly([(cx - 36, cy - 12), (cx + 36, cy - 12), (cx, cy + 30)], AMBER)
    fr.rect((cx - 44, cy + 38, cx + 44, cy + 46), 4, AMBER)
    fr.text((cx, cy + 136), sc["items"][0], "semi", 34, INK, "mm")
    # item 2: the zip
    cx, cy = centres[1]
    doc = (cx - 62, cy - 96, cx + 62, cy + 68)
    fr.rect(doc, 14, FIELD)
    fr.stroke(doc, 14, LINE_STRONG, 3)
    for k in range(5):
        fr.rect((cx - 7, cy - 84 + k * 22, cx + 7, cy - 72 + k * 22), 3, LINE_STRONG)
    fr.text((cx, cy + 40), "ZIP", "monob", 26, MUTED, "mm")
    fr.text((cx, cy + 136), sc["items"][1], "sans", 34, SOFT, "mm")
    ring(fr, sel, t, 1.0, 5.6, pad=4, radius=26)
    pos = along([(0, 1380, 700), (1.4, 1380, 700), (2.7, 790, 452)], t)
    pointer(fr, pos, t, clicks=(3.1, 3.4), show=1.2)
    captions(fr, t, sc["captions"])


def draw_alert(fr, t, sc):
    """macOS could not check the app: two buttons, and Done is the one to choose."""
    step_pill(fr, sc["step"])
    box = (590, 150, 1330, 770)
    cx = (box[0] + box[2]) // 2
    trash, done = (640, 660, 940, 732), (980, 660, 1280, 732)
    pop = seg(t, 0.2, 0.7)

    def panel():
        dy = (1 - pop) * 20
        b = (box[0], box[1] + dy, box[2], box[3] + dy)
        fr.rect((b[0] - 4, b[1] + 8, b[2] + 4, b[3] + 22), 30, SHADOW, 0.55)
        fr.rect(b, 28, SURFACE)
        fr.stroke(b, 28, LINE_STRONG, 2)
        fr.poly([(cx, 206 + dy), (cx + 70, 326 + dy), (cx - 70, 326 + dy)], AMBER)
        fr.text((cx, 280 + dy), "!", "bold", 70, CANVAS, "mm")
        fr.lines(cx, 410 + dy, wrap(sc["alert_title"], font("semi", 38), 680), "semi", 38)
        fr.lines(cx, 500 + dy, wrap(sc["alert_body"], font("sans", 32), 640), "sans", 32, MUTED)
        chosen = seg(t, sc["choose_at"], sc["choose_at"] + 0.5)
        press = seg(t, 8.0, 8.12) * (1 - seg(t, 8.25, 8.6))
        button(fr, (trash[0], trash[1] + dy, trash[2], trash[3] + dy), sc["buttons"][0], dim=chosen)
        button(fr, (done[0], done[1] + dy, done[2], done[3] + dy), sc["buttons"][1], pressed=press)
    fr.fade(pop, panel, (540, 120, 1380, 800))
    ring(fr, done, t, sc["choose_at"] - 1.6, radius=24)
    pos = along([(0, 1500, 760), (6.4, 1500, 760), (7.5, 1130, 702)], t)
    pointer(fr, pos, t, clicks=(8.0,), show=6.2)
    captions(fr, t, sc["captions"])


SIDEBAR = ["Wi-Fi", "Network", "General", "Appearance", "Notifications", "Sound", "Focus", "Privacy & Security", "Lock Screen"]
PANE = (610, 250, 1670, 764)  # the scrolling part of the settings pane


def settings_shell(fr, selected="Privacy & Security"):
    """A generic settings window: a list on the left, a pane on the right. Returns the selected row's box."""
    x0, y0, x1, y1 = STAGE
    window(fr, STAGE, "System Settings")
    fr.rect((x0 + 2, y0 + 60, x0 + 360, y1 - 2), 0, FIELD)
    fr.rect((x0 + 2, y1 - 40, x0 + 360, y1 - 2), 16, FIELD)
    fr.d.line((x0 + 360, y0 + 60, x0 + 360, y1 - 3), fill=LINE, width=2)
    fr.rect((x0 + 20, y0 + 76, x0 + 340, y0 + 120), 12, SURFACE)
    fr.text((x0 + 40, y0 + 98), "Search", "sans", 26, MUTED)
    chosen = None
    for i, name in enumerate(SIDEBAR):
        y = y0 + 138 + i * 54
        on = name == selected
        if on:
            chosen = (x0 + 14, y + 3, x0 + 346, y + 51)
            fr.rect(chosen, 12, AMBER_SOFT)
        fr.rect((x0 + 30, y + 12, x0 + 60, y + 42), 8, AMBER if on else LINE_STRONG)
        fr.text((x0 + 76, y + 27), name, "semi" if on else "sans", 29, INK if on else SOFT)
    return chosen


@lru_cache(maxsize=4)
def security_page(blocked, label, pressed):
    """The long Privacy & Security page, drawn once and scrolled inside the pane."""
    w, h = PANE[2] - PANE[0], 860
    page = Frame.__new__(Frame)
    page.img = Image.new("RGB", (w, h), SURFACE)
    page.d = ImageDraw.Draw(page.img)
    page.text((6, 18), "Privacy", "semi", 26, MUTED)
    rows = ["Location Services", "Calendars", "Contacts", "Files & Folders", "Camera", "Microphone"]
    card = (0, 44, w, 44 + 66 * len(rows))
    page.rect(card, 16, FIELD)
    page.stroke(card, 16, LINE, 2)
    for i, name in enumerate(rows):
        y = 44 + i * 66
        if i:
            page.d.line((24, y, w - 24, y), fill=LINE, width=2)
        page.rect((24, y + 18, 54, y + 48), 8, LINE_STRONG)
        page.text((76, y + 33), name, "sans", 30, SOFT)
        page.text((w - 30, y + 33), "›", "sans", 30, MUTED, "rm")
    page.text((6, 488), "Security", "semi", 34, INK)
    card = (0, 524, w, 734)
    page.rect(card, 16, FIELD)
    page.stroke(card, 16, LINE, 2)
    page.text((28, 580), blocked, "sans", 33, INK)
    button(page, security_button(0, local=True), label, pressed=1.0 if pressed else 0.0)
    card = (0, 758, w, 834)
    page.rect(card, 16, FIELD)
    page.stroke(card, 16, LINE, 2)
    page.text((28, 796), "More security settings", "sans", 28, MUTED)
    page.text((w - 30, 796), "›", "sans", 30, MUTED, "rm")
    return page.img


def security_button(scroll, local=False):
    w = PANE[2] - PANE[0]
    box = (w - 28 - 260, 636, w - 28, 704)
    if local:
        return box
    return (PANE[0] + box[0], PANE[1] + box[1] - scroll, PANE[0] + box[2], PANE[1] + box[3] - scroll)


def draw_open_anyway(fr, t, sc):
    """Privacy & Security scrolls down to Security; the pointer clicks Open Anyway; then macOS asks who you are."""
    step_pill(fr, sc["step"])
    chosen = settings_shell(fr)
    fr.text((PANE[0], 213), "Privacy & Security", "semi", 38, INK)
    click = sc["click_at"]
    scroll = int(round(346 * seg(t, 2.6, 4.6)))
    page = security_page(sc["blocked"], sc["button"], click <= t < click + 0.3)
    height = PANE[3] - PANE[1]
    fr.img.paste(page.crop((0, scroll, page.width, scroll + height)), PANE[:2])
    # scroll thumb
    track = height - 16
    fr.rect((PANE[2] + 14, PANE[1] + 8 + track * scroll / 860, PANE[2] + 22, PANE[1] + 8 + track * (scroll + height) / 860), 4, LINE_STRONG)
    ring(fr, chosen, t, 0.7, 2.4, pad=4, radius=16)
    target = security_button(346)
    ring(fr, target, t, 4.7, sc["confirm_at"] - 0.3, radius=24)
    tx, ty = (target[0] + target[2]) // 2 + 30, (target[1] + target[3]) // 2 + 8
    pos = along([(0, 1240, 720), (4.9, 1240, 720), (5.9, tx, ty)], t)
    pointer(fr, pos, t, clicks=(click,), show=4.7, hide=sc["confirm_at"] - 0.2)

    sheet = seg(t, sc["confirm_at"], sc["confirm_at"] + 0.5)

    def confirm():
        fr.rect((STAGE[0] + 2, STAGE[1] + 60, STAGE[2] - 2, STAGE[3] - 2), 16, CANVAS, 0.62)
        dy = (1 - sheet) * 18
        b = (630, 270 + dy, 1290, 650 + dy)
        fr.rect((b[0] - 4, b[1] + 8, b[2] + 4, b[3] + 22), 30, SHADOW, 0.6)
        fr.rect(b, 26, SURFACE)
        fr.stroke(b, 26, LINE_STRONG, 2)
        fr.text((960, 338 + dy), sc["confirm_title"], "semi", 40, INK, "mm")
        fr.text((960, 398 + dy), sc["confirm_body"], "sans", 31, MUTED, "mm")
        for i in range(3):
            at = sc["confirm_at"] + 1.1 + i * 1.0
            cx = 960 + (i - 1) * 130
            if i:
                fr.d.line((cx - 130 + 44, 510 + dy, cx - 44, 510 + dy), fill=LINE_STRONG, width=3)
            check(fr, cx, 510 + dy, 34, seg(t, at, at + 0.45))
        fr.text((960, 592 + dy), sc["confirm_note"], "sans", 28, MUTED, "mm")
    fr.fade(sheet, confirm, (STAGE[0], STAGE[1], STAGE[2], STAGE[3] + 30))
    captions(fr, t, sc["captions"])


def draw_permission(fr, t, sc):
    """The Accessibility list: one row, one switch, off to on."""
    step_pill(fr, sc["step"])
    settings_shell(fr)
    fr.text((PANE[0], 213), "‹", "semi", 44, AMBER)
    fr.text((PANE[0] + 34, 213), sc["pane"], "semi", 38, INK)
    fr.text((PANE[0], 266), sc["pane_note"], "sans", 30, MUTED)
    card = (PANE[0], 312, PANE[2], 312 + 86 * 3)
    fr.rect(card, 16, FIELD)
    fr.stroke(card, 16, LINE, 2)
    flip = sc["flip_at"]
    on = seg(t, flip, flip + 0.55)
    switch = (PANE[2] - 30 - 84, 312 + 19, PANE[2] - 30, 312 + 67)
    for i in range(3):
        y = 312 + i * 86
        if i:
            fr.d.line((card[0] + 24, y, card[2] - 24, y), fill=LINE, width=2)
        icon = (card[0] + 24, y + 18, card[0] + 74, y + 68)
        if i == 0:
            if sc["app_icon"] == "terminal":
                fr.rect(icon, 12, CANVAS)
                fr.stroke(icon, 12, LINE_STRONG, 2)
                fr.text((icon[0] + 25, y + 42), ">_", "monob", 22, INK, "mm")
            else:
                fr.rect(icon, 12, AMBER)
                fr.text((icon[0] + 25, y + 42), "T", "serif", 34, CANVAS, "mm")
            fr.text((card[0] + 96, y + 43), sc["app"], "semi", 33, INK)
            toggle(fr, switch[0], switch[1], on)
        else:  # other apps, left as blanks: this is not a copy of anyone's list
            fr.rect(icon, 12, LINE)
            fr.rect((card[0] + 96, y + 34, card[0] + 96 + (300, 220)[i - 1], y + 52), 9, LINE)
            toggle(fr, switch[0], y + 19, 0, dim=True)
            fr.rect((switch[0], y + 19, switch[2], y + 67), 24, FIELD, 0.5)
    ring(fr, switch, t, 1.4, sc["after_at"] + 1.2, radius=36)
    pos = along([(0, 1300, 700), (1.8, 1300, 700), (2.9, switch[0] + 46, switch[1] + 30)], t)
    pointer(fr, pos, t, clicks=(flip,), show=1.6, hide=sc["after_at"] + 0.6)

    if sc.get("card"):
        p = seg(t, sc["after_at"], sc["after_at"] + 0.5)
        green = seg(t, sc["after_at"] + 0.8, sc["after_at"] + 1.4)

        def started():
            b = (PANE[0], 610 + (1 - p) * 16, PANE[2], 742 + (1 - p) * 16)
            fr.rect(b, 18, mix(FIELD, GREEN_SOFT, green))
            fr.stroke(b, 18, mix(LINE_STRONG, GREEN, green), 3)
            check(fr, b[0] + 66, (b[1] + b[3]) / 2, 30, green)
            fr.text((b[0] + 124, (b[1] + b[3]) / 2 - 20), sc["card"][0], "semi", 33, INK)
            fr.text((b[0] + 124, (b[1] + b[3]) / 2 + 24), sc["card"][1], "sans", 27, MUTED)
        fr.fade(p, started, (PANE[0] - 4, 600, PANE[2] + 4, 770))
    captions(fr, t, sc["captions"])


# ---------------------------------------------------------------- Option B: the Terminal

def draw_terminal(fr, t, sc):
    """A terminal window. Each line: dict(at=, text=[(piece, colour-name)], typed=(from, to) or None)."""
    step_pill(fr, sc["step"])
    window(fr, STAGE, sc["window_title"], fill=FIELD)
    colours = {"ink": INK, "soft": SOFT, "muted": MUTED, "amber": AMBER, "green": GREEN}
    x, size = STAGE[0] + 54, 38
    caret = None
    for i, line in enumerate(sc["lines"]):
        if t < line["at"]:
            continue
        y = STAGE[1] + 124 + i * 66
        parts = [(s, colours[c]) for s, c in line["text"]]
        total = sum(len(s) for s, _ in parts)
        shown = total
        if line.get("typed"):
            a, b = line["typed"]
            fixed = line.get("fixed", 0)  # characters already there before typing starts (the prompt)
            shown = fixed + int((total - fixed) * clamp((t - a) / (b - a)))
            end = fr.spans(x, y, parts, "mono", size, shown)
            caret = (end, y)
        else:
            p = seg(t, line["at"], line["at"] + 0.3)
            fr.fade(p, lambda: fr.spans(x, y, parts, "mono", size), (STAGE[0] + 4, y - 32, STAGE[2] - 4, y + 32))
    if caret and (t * 1.6) % 1 < 0.6:
        fr.d.rectangle((caret[0] + 3, caret[1] - 23, caret[0] + 24, caret[1] + 23), fill=AMBER)
    captions(fr, t, sc["captions"])


# ---------------------------------------------------------------- the scenes (edit wording and timing here)

SCENES = [
    dict(id="title", draw=draw_title, dur=5.0, bare=True,
         title="Taset Neo",
         subtitle="Installing it: the two things macOS will ask you",
         small="About two minutes. Nothing is recorded until you say yes."),

    dict(id="what", draw=draw_points, dur=7.5, first=1.5, every=1.3,
         heading="It remembers the words on your screen, on your Mac.",
         points=["No video or screenshots kept",
                 "No account, nothing uploaded",
                 "You and your AI agents can ask about it later"]),

    dict(id="part-a", draw=draw_header, dur=2.5, text="Option A — the Mac app"),

    dict(id="a1", draw=draw_dmg, dur=7.0, step="Option A · Step 1 of 4",
         window_title="Taset Neo", items=["Install Taset Neo", "Taset Neo.zip"],
         captions=[(0.0, "1. Download and open the disk image, then double-click Install Taset Neo.")]),

    dict(id="a2", draw=draw_alert, dur=10.0, step="Option A · Step 2 of 4",
         alert_title="“Install Taset Neo” was not opened",
         alert_body="macOS could not check this app.",
         buttons=["Move to Trash", "Done"], choose_at=6.0,
         captions=[(0.0, "2. macOS says it cannot check the app. That is expected: this beta is signed by its developer, not yet through Apple."),
                   (6.0, "Choose Done — not Move to Trash.")]),

    dict(id="a3", draw=draw_open_anyway, dur=12.0, step="Option A · Step 3 of 4",
         blocked="“Install Taset Neo” was blocked to protect your Mac.", button="Open Anyway",
         click_at=6.3, confirm_at=7.2,
         confirm_title="Confirm it’s you", confirm_body="Touch ID or your password",
         confirm_note="macOS may ask up to three times",
         captions=[(0.0, "3. Open System Settings → Privacy & Security, scroll down to Security, and choose Open Anyway."),
                   (7.2, "Confirm with Touch ID or your password. macOS may ask up to three times.")]),

    dict(id="a4", draw=draw_permission, dur=9.5, step="Option A · Step 4 of 4",
         pane="Accessibility", pane_note="(called Device Control and Data Access on macOS 27)",
         app="Taset Neo", app_icon="taset", flip_at=3.3, after_at=4.8,
         card=("Get started", "Taset Neo"),
         captions=[(0.0, "4. Let Taset read the words on screen."),
                   (4.8, "One switch. The app’s Get started card turns green by itself.")]),

    dict(id="part-b", draw=draw_header, dur=2.5, text="Option B — the Terminal"),

    dict(id="b1", draw=draw_terminal, dur=11.0, step="Option B · Step 1 of 3", window_title="Terminal",
         lines=[
             dict(at=0.0, typed=(0.7, 3.1), fixed=2,
                  text=[("$ ", "muted"), ("curl -fsSL ", "ink"), ("<install command from the GitHub page>", "amber"), (" | sh", "ink")]),
             dict(at=3.5, typed=(3.9, 4.4), fixed=2, text=[("$ ", "muted"), ("taset", "ink")]),
             dict(at=99, text=[("", "ink")]),
             dict(at=5.6, text=[("Taset remembers your workday, on this Mac.", "ink")]),
             dict(at=6.5, typed=(8.0, 8.1), fixed=25, text=[("Turn recording on? [y/N] ", "soft"), ("y", "green")]),
         ],
         captions=[(0.0, "Paste the install command from the GitHub page, then run taset."),
                   (5.4, "It explains what is recorded and asks before recording anything.")]),

    dict(id="b2", draw=draw_permission, dur=9.5, step="Option B · Step 2 of 3",
         pane="Accessibility", pane_note="(called Device Control and Data Access on macOS 27)",
         app="Terminal", app_icon="terminal", flip_at=3.3, after_at=4.6, card=None,
         captions=[(0.0, "macOS gives the permission to your terminal app."),
                   (4.6, "That switch covers everything you run from that terminal. You can turn it off again any time.")]),

    dict(id="b3", draw=draw_terminal, dur=7.0, step="Option B · Step 3 of 3", window_title="Terminal — taset",
         lines=[
             dict(at=0.0, text=[("● Recording", "green"), (" · 12 saved since this window opened", "soft")]),
             dict(at=99, text=[("", "ink")]),
             dict(at=0.0, typed=(0.9, 2.7), fixed=2, text=[("› ", "amber"), ("what did the client say about pricing?", "ink")]),
             dict(at=99, text=[("", "ink")]),
             # Two example answers. They only stand for "it finds it"; the exact layout in the app may differ.
             dict(at=3.3, text=[("  Tue 14:02 · Mail   ", "muted"), ("“…the yearly price works for us.”", "soft")]),
             dict(at=3.8, text=[("  Tue 14:20 · Notes  ", "muted"), ("“Client asked for per-seat pricing.”", "soft")]),
         ],
         captions=[(0.0, "Keep the window open to keep recording. Ctrl+C stops it.")]),

    dict(id="control", draw=draw_points, dur=6.5, first=1.2, every=1.2,
         heading="You stay in control.",
         points=["Pause or exclude any app or site",
                 "Agents see only what you share",
                 [("Erase everything with one command:  ", "sans", INK), ("taset reset", "mono", AMBER)]]),

    dict(id="end", draw=draw_title, dur=5.0, bare=True, subtitle_mono=True,
         title="Taset Neo", subtitle="taset.up.railway.app", small="Free beta · open source (MIT)"),
]

FADE_IN, FADE_OUT = 0.4, 0.35


def total_seconds(scenes=SCENES):
    return sum(sc["dur"] for sc in scenes)


def render(t, scenes=SCENES, clock=None, whole=None):
    """The frame at second t of the given scenes. clock/whole place the progress bar when previewing one scene."""
    start = 0.0
    for i, sc in enumerate(scenes):
        if t < start + sc["dur"] or i == len(scenes) - 1:
            break
        start += sc["dur"]
    local = min(t - start, sc["dur"])
    fr = Frame()
    opacity = seg(local, 0, FADE_IN) * (1 - seg(local, sc["dur"] - FADE_OUT, sc["dur"]))
    if sc is SCENES[-1]:
        opacity = seg(local, 0, FADE_IN) * (1 - seg(local, sc["dur"] - 0.6, sc["dur"] - 0.1))
    fr.fade(opacity, lambda: sc["draw"](fr, local, sc))
    chrome(fr, (clock if clock is not None else t) / (whole or total_seconds(scenes)), bare=sc.get("bare", False))
    return fr.img


def encode(out, scenes, offset=0.0):
    import imageio_ffmpeg
    whole, length = total_seconds(), total_seconds(scenes)
    frames = int(round(length * FPS))
    cmd = [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-an", "-c:v", "libx264", "-preset", "medium", "-crf", "18",
           "-pix_fmt", "yuv420p", "-movflags", "+faststart", out]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    try:
        for n in range(frames):
            t = n / FPS
            proc.stdin.write(render(t, scenes, clock=offset + t, whole=whole).tobytes())
            if n % 150 == 0:
                print(f"  {t:5.1f}s / {length:.1f}s", file=sys.stderr, flush=True)
    finally:
        proc.stdin.close()
        code = proc.wait()
    if code:
        sys.exit(f"ffmpeg failed with exit code {code}")
    print(f"wrote {out}: {length:.1f}s, {frames} frames, {os.path.getsize(out) / 1e6:.1f} MB")


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", help="where to write the MP4 (default: taset-explainer.mp4 beside this script)")
    ap.add_argument("--preview", type=int, metavar="N", help="render only scene N (1-based; see --list)")
    ap.add_argument("--list", action="store_true", help="list the scenes and stop")
    ap.add_argument("--frame", type=float, metavar="SECONDS", help="write one still frame instead of a video (needs --png)")
    ap.add_argument("--png", help="path of the still frame for --frame")
    args = ap.parse_args()

    if args.list:
        start = 0.0
        for i, sc in enumerate(SCENES, 1):
            print(f"{i:2d}  {sc['id']:8s} starts {start:5.1f}s  lasts {sc['dur']:4.1f}s")
            start += sc["dur"]
        print(f"total {start:.1f}s")
        return
    if args.frame is not None:
        if not args.png:
            ap.error("--frame needs --png PATH")
        render(args.frame).save(args.png)
        print(f"wrote {args.png}")
        return
    if args.preview is not None:
        if not 1 <= args.preview <= len(SCENES):
            ap.error(f"--preview takes 1 to {len(SCENES)}")
        scenes = [SCENES[args.preview - 1]]
        offset = total_seconds(SCENES[:args.preview - 1])
        encode(args.out or os.path.join(here, f"preview-scene-{args.preview}.mp4"), scenes, offset)
        return
    encode(args.out or os.path.join(here, "taset-explainer.mp4"), SCENES)


if __name__ == "__main__":
    main()
