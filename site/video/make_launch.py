#!/usr/bin/env python3
"""Taset Neo launch film: about 50 seconds, 1920x1080 (or 1080x1920), 30 fps, with a generated score.

Everything is drawn in code. The picture is a field of characters made of the words of a workday (the same idea as
the product page's scene): it wakes, fades away, re-forms into the name, answers a question, and closes. Crisp type
sits on top. The sound is synthesised here too (a slow pad, soft key ticks, two swells and a bell), so there is no
stock material and nothing to licence.

    python make_launch.py --out taset-launch.mp4            # full film with sound
    python make_launch.py --frame 26 --png still.png         # one still
    python make_launch.py --vertical --out taset-launch-9x16.mp4

Needs: numpy, pillow, imageio-ffmpeg.
"""
import argparse
import math
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

FPS = 30
CELL = 15
SR = 48000

CANVAS = (26, 24, 20)
INK = (239, 231, 216)
MUTED = (173, 163, 147)
SAGE = (154, 194, 163)
AMBER = (224, 182, 108)
SURFACE = (34, 31, 26)
LINE = (67, 61, 51)

FONTS = "/System/Library/Fonts/"
SERIF = FONTS + "NewYork.ttf"
SANS = FONTS + "SFNS.ttf"
MONO = FONTS + "SFNSMono.ttf"

DAY = """Re: Globex export timeout. Batch rows in 500s and ship Friday. Thanks, Maya.
standup 09:30 billing migration blocked on review. I'll take the retry logic.
def export(rows): for chunk in batched(rows, 500): write(chunk)
Q3 renewal Contoso 48k annual, legal wants net-60, Priya to confirm by Thursday.
ERR_EXPORT_TIMEOUT at 14:32 on job 8812. Retrying with smaller batches.
Coffee chat Tuesday 4pm, bring the onboarding numbers. Calendar: design review moved to 11.
git commit -m "Batch export rows" pytest -q 1 failed 211 passed
Invoice 2291 paid. Ticket 4821 escalated: customer cannot download CSV.
Notes: customers want weekly digests, not daily. Decision: weekly, starting next sprint.
Draft reply to Sam: the launch moves from March to April because of the audit.
"""

# Scene times (seconds). Each scene draws itself from its local time.
SCENES = [
    ("open", 5.0),
    ("wake", 7.0),
    ("fade", 5.5),
    ("name", 6.5),
    ("ask", 10.0),
    ("agents", 6.0),
    ("trust", 5.5),
    ("end", 5.5),
]
TOTAL = sum(d for _, d in SCENES)


# ---------- helpers ----------

def clamp(x, a=0.0, b=1.0):
    return max(a, min(b, x))


def ease(x):
    x = clamp(x)
    return x * x * (3 - 2 * x)


def ease_out(x):
    x = clamp(x)
    return 1 - (1 - x) ** 3


def window(t, a, b, fade=0.5):
    """1 between a and b, easing in and out over `fade` seconds."""
    return ease((t - a) / fade) * (1 - ease((t - b + fade) / fade))


_font_cache = {}


def font(path, size):
    key = (path, size)
    if key not in _font_cache:
        _font_cache[key] = ImageFont.truetype(path, size)
    return _font_cache[key]


class Film:
    def __init__(self, vertical=False):
        self.W, self.H = (1080, 1920) if vertical else (1920, 1080)
        self.vertical = vertical
        self.gw, self.gh = self.W // CELL, self.H // CELL
        self.s = self.W / 1920 if not vertical else 1080 / 1300  # type scale
        self._atlas()
        self._stream()
        gy, gx = np.mgrid[0:self.gh, 0:self.gw].astype(np.float32)
        self.gx, self.gy = gx / self.gw, gy / self.gh
        self.rng = np.random.default_rng(7)
        self.seed = self.rng.random((self.gh, self.gw)).astype(np.float32)
        self.masks = {}

    # ----- character field -----
    def _atlas(self):
        chars = sorted(set(DAY.replace("\n", " ")))
        self.charset = chars
        f = font(MONO, 13)
        tiles = []
        for c in chars:
            im = Image.new("L", (CELL, CELL), 0)
            ImageDraw.Draw(im).text((CELL / 2, CELL / 2), c, font=f, fill=255, anchor="mm")
            tiles.append(np.asarray(im, np.float32) / 255)
        self.atlas = np.stack(tiles)

    def _stream(self):
        lines = [l.strip() for l in DAY.strip().splitlines()]
        index = {c: i for i, c in enumerate(self.charset)}
        n = self.gw * self.gh
        rng = np.random.default_rng(11)
        parts = []
        while sum(len(x) + 1 for x in parts) < n * 3:
            parts.extend(rng.permutation(lines).tolist())
        text = " ".join(parts) + " "
        self.codes = np.array([index[c] for c in text], np.int32)
        # Cells that belong to words the answer will point at: only some occurrences, so they read as finds.
        self.key = np.zeros(len(self.codes), bool)
        for word in ("Globex", "500s", "ship Friday"):
            start = 0
            while (i := text.find(word, start)) >= 0:
                if rng.random() < 0.22:
                    self.key[i:i + len(word)] = True
                start = i + len(word)

    def cells(self, scroll):
        n = self.gw * self.gh
        off = int(scroll) % len(self.text_len_guard())
        idx = self.codes[off:off + n].reshape(self.gh, self.gw)
        key = self.key[off:off + n].reshape(self.gh, self.gw)
        return idx, key

    def text_len_guard(self):
        return self.codes[: len(self.codes) - self.gw * self.gh]

    def mask(self, text, size, y=0.5, path=SERIF, blur=0.6):
        key = (text, size, y, path)
        if key not in self.masks:
            im = Image.new("L", (self.gw * 4, self.gh * 4), 0)
            ImageDraw.Draw(im).text((im.width / 2, im.height * y), text, font=font(path, size), fill=255,
                                    anchor="mm")
            im = im.resize((self.gw, self.gh), Image.LANCZOS).filter(ImageFilter.GaussianBlur(blur))
            self.masks[key] = np.asarray(im, np.float32) / 255
        return self.masks[key]

    def flow(self, t, speed=1.0):
        x, y = self.gx * 6.0, self.gy * 6.0 * self.gh / self.gw * (self.gw / self.gh)
        a = np.sin(x * 1.3 + t * 0.35 * speed) + np.sin(y * 1.7 - t * 0.27 * speed)
        b = np.sin((x + y) * 0.9 + t * 0.21 * speed + 1.3) + np.sin((x - y) * 2.1 - t * 0.4 * speed)
        return (a + b) * 0.25 * 0.5 + 0.5  # 0..1

    def render_field(self, intensity, color, scroll=0.0):
        """intensity: (gh, gw) 0..1; color: (gh, gw, 3) 0..1 floats or a 3-tuple."""
        idx, _ = self.cells(scroll)
        tiles = self.atlas[idx] * intensity[..., None, None]
        img = tiles.transpose(0, 2, 1, 3).reshape(self.gh * CELL, self.gw * CELL)
        if isinstance(color, tuple):
            col = np.array(color, np.float32)[None, None, :] / 255
            rgb = img[..., None] * col
        else:
            col = np.repeat(np.repeat(color, CELL, 0), CELL, 1)
            rgb = img[..., None] * col
        return rgb

    # ----- frame -----
    def frame(self, t):
        name, local = scene_at(t)
        field = np.zeros((self.H, self.W, 3), np.float32)
        overlay = Image.new("RGBA", (self.W, self.H), (0, 0, 0, 0))
        d = ImageDraw.Draw(overlay)
        getattr(self, "s_" + name)(local, field, d, overlay)
        dur = dict(SCENES)[name]
        # Depth: a soft, larger copy of the field drifting behind it, and a slow push-in on the field itself.
        fim = Image.fromarray((np.clip(field, 0, 1) * 255).astype(np.uint8))
        z = 1.0 + 0.045 * ease(local / dur)
        if name not in ("ask", "agents"):
            cw, ch = int(self.W / z), int(self.H / z)
            fim = fim.crop(((self.W - cw) // 2, (self.H - ch) // 2, (self.W + cw) // 2, (self.H + ch) // 2)) \
                .resize((self.W, self.H), Image.BILINEAR)
        back = fim.resize((self.W // 3, self.H // 3), Image.BILINEAR).filter(ImageFilter.GaussianBlur(2.5))
        back = back.resize((int(self.W * 1.8 / 3 * 3), int(self.H * 1.8 / 3 * 3)), Image.BILINEAR)
        bx = (back.width - self.W) // 2 + int(40 * math.sin(t * 0.13))
        by = (back.height - self.H) // 2 + int(25 * math.cos(t * 0.11))
        back = back.crop((bx, by, bx + self.W, by + self.H))
        field = np.asarray(fim, np.float32) / 255 + np.asarray(back, np.float32) / 255 * 0.18
        bg = np.array(CANVAS, np.float32) / 255
        # A warm light from the upper left that breathes.
        if self._light is None:
            y, x = np.mgrid[0:self.H, 0:self.W].astype(np.float32)
            self._light = np.exp(-(((x - self.W * 0.3) / (self.W * 0.6)) ** 2 + ((y + self.H * 0.1) /
                                                                                  (self.H * 0.7)) ** 2))[..., None]
        bg = bg + self._light * np.array([0.05, 0.04, 0.025], np.float32) * (0.8 + 0.2 * math.sin(t * 0.4))
        rgb = bg * self.vignette() + field
        # Bloom on the field only.
        small = Image.fromarray((np.clip(field, 0, 1) * 255).astype(np.uint8)).resize(
            (self.W // 4, self.H // 4), Image.BILINEAR).filter(ImageFilter.GaussianBlur(6))
        glow = np.asarray(small.resize((self.W, self.H), Image.BILINEAR), np.float32) / 255
        rgb = rgb + glow * 0.7
        base = Image.fromarray((np.clip(rgb, 0, 1) * 255).astype(np.uint8)).convert("RGBA")
        # Soft glow under crisp type.
        halo = overlay.filter(ImageFilter.GaussianBlur(14))
        halo.putalpha(halo.getchannel("A").point(lambda v: v * 2 // 5))
        base = Image.alpha_composite(base, halo)
        base = Image.alpha_composite(base, overlay)
        out = np.asarray(base.convert("RGB"), np.float32)
        # Film grain, fades from and to black.
        grain = self.rng.normal(0, 2.2, (self.H, self.W, 1)).astype(np.float32)
        fade = ease(t / 0.6) * (1 - ease((t - TOTAL + 0.8) / 0.8))
        out = np.clip((out + grain) * fade, 0, 255).astype(np.uint8)
        return out

    _vig = None
    _light = None

    def vignette(self):
        if self._vig is None:
            y, x = np.mgrid[0:self.H, 0:self.W].astype(np.float32)
            r = np.hypot((x - self.W / 2) / (self.W / 2), (y - self.H / 2) / (self.H / 2))
            self._vig = (1 - 0.55 * np.clip(r - 0.35, 0, 1) ** 1.5)[..., None]
        return self._vig

    # ----- type -----
    def text(self, d, xy, s, size, path=SERIF, fill=INK, alpha=1.0, anchor="mm", spacing=None):
        if alpha <= 0.01:
            return
        f = font(path, max(8, int(size * self.s)))
        x, y = xy
        d.text((x * self.W, y * self.H), s, font=f, fill=fill + (int(255 * clamp(alpha)),), anchor=anchor)

    def scrim(self, d, y, alpha):
        if alpha <= 0.01:
            return
        h = 0.11 * self.H
        for i in range(24):
            k = 1 - abs(i - 11.5) / 12
            yy = y * self.H - h / 2 + i * h / 24
            d.rectangle((0, yy, self.W, yy + h / 24 + 1), fill=CANVAS + (int(200 * alpha * k),))

    def typed(self, s, t, start, cps=22):
        n = int(clamp((t - start) * cps, 0, len(s)))
        return s[:n], n < len(s) and t >= start

    def chip(self, d, cx, cy, label, alpha, color=SAGE):
        if alpha <= 0.01:
            return
        f = font(SANS, int(22 * self.s))
        w = d.textlength(label, font=f) + 34 * self.s
        h = 40 * self.s
        x, y = cx * self.W, cy * self.H
        a = int(255 * alpha)
        d.rounded_rectangle((x - w / 2, y - h / 2, x + w / 2, y + h / 2), radius=h / 2,
                            fill=(36, 48, 41, int(a * 0.9)), outline=color + (a,), width=2)
        d.text((x, y), label, font=f, fill=color + (a,), anchor="mm")

    def card(self, d, box, alpha, radius=22):
        if alpha <= 0.01:
            return
        x0, y0, x1, y1 = (box[0] * self.W, box[1] * self.H, box[2] * self.W, box[3] * self.H)
        a = int(255 * alpha)
        d.rounded_rectangle((x0, y0, x1, y1), radius=radius * self.s, fill=SURFACE + (int(a * 0.98),),
                            outline=LINE + (a,), width=2)

    # ----- scenes -----
    def s_open(self, t, field, d, ov):
        flick = 0.035 + 0.02 * self.flow(t * 3)
        field += self.render_field(flick * (self.seed > 0.4), MUTED, scroll=t * 4)
        a = window(t, 0.5, 4.7, 0.7)
        self.text(d, (0.5, 0.45), "You've explained this before.", 76, alpha=a)
        b = window(t, 2.0, 4.7, 0.7)
        self.text(d, (0.5, 0.56), "To your team. To your AI. To yourself, next week.", 32, SANS, MUTED, alpha=b)

    def s_wake(self, t, field, d, ov):
        f = self.flow(t + 5, 1.2)
        rise = ease(t / 2.2)
        sweep = np.clip(1.4 - np.abs(self.gx - (t / 7.0) * 1.6 + 0.3) * 2.2, 0, 1)
        inten = (0.12 + 0.75 * f ** 1.8 + 0.6 * sweep * f) * rise
        _, key = self.cells(t * 6 + 40)
        col = np.ones((self.gh, self.gw, 3), np.float32) * (np.array(INK) / 255)
        col[key] = np.array(AMBER) / 255
        inten = np.where(key, np.maximum(inten, 0.95 * rise), inten)
        field += self.render_field(inten, col, scroll=t * 6 + 40)
        self.scrim(d, 0.88, window(t, 1.2, 6.9, 0.6))
        self.text(d, (0.5, 0.88), "Thousands of words cross your screen every day.", 34, SANS, INK,
                  alpha=window(t, 1.2, 6.9, 0.6))

    def s_fade(self, t, field, d, ov):
        f = self.flow(t + 12, 1.2)
        thresh = ease(t / 3.6)
        alive = np.clip((self.seed * 0.7 + f * 0.3 - thresh) * 6, 0, 1)
        inten = (0.12 + 0.75 * f ** 1.8) * alive
        # The dying cells fall a little.
        shift = int(ease(t / 3.6) * 3)
        inten = np.roll(inten, shift, axis=0)
        field += self.render_field(inten, INK, scroll=12 * 6 + 40 + t * 6)
        self.text(d, (0.5, 0.47), "By tomorrow, most of it is gone.", 58, alpha=window(t, 0.4, 3.0, 0.5))
        self.text(d, (0.5, 0.47), "And your AI starts from zero.", 58, alpha=window(t, 3.0, 5.5, 0.5))

    def s_name(self, t, field, d, ov):
        m = self.mask("Taset", 170 if not self.vertical else 150, 0.42, blur=0.35)
        f = self.flow(t + 30, 0.8)
        form = ease_out((t - 0.4) / 2.4)
        noise = (0.05 + 0.18 * f ** 2) * (1 - form * 0.7)
        inten = noise + m * form * (1.6 + 0.4 * f)
        col = np.ones((self.gh, self.gw, 3), np.float32) * (np.array(INK) / 255)
        col = col * (1 - m[..., None] * form) + (np.array(SAGE) / 255) * (m[..., None] * form)
        field += self.render_field(inten * ease(t / 0.8), col, scroll=200 + t * 3)
        solid = np.repeat(np.repeat(m * form * ease(t / 0.8), CELL, 0), CELL, 1)[..., None]
        field += solid * (np.array(SAGE, np.float32) / 255) * 0.13
        self.text(d, (0.5, 0.70), "remembers your workday.", 54, alpha=window(t, 2.6, 6.5, 0.7))
        self.text(d, (0.5, 0.78), "So you, and your AI agents, never start from zero.", 30, SANS, MUTED,
                  alpha=window(t, 3.6, 6.5, 0.7))

    def s_ask(self, t, field, d, ov):
        f = self.flow(t + 40, 0.7)
        scroll = 400 + t * 2
        _, key = self.cells(scroll)
        found = ease((t - 3.2) / 1.0)
        inten = 0.05 + 0.22 * f ** 2
        inten = np.where(key, inten + found * 0.85, inten * (1 - 0.4 * found))
        col = np.ones((self.gh, self.gw, 3), np.float32) * (np.array(MUTED) / 255)
        col[key] = (np.array(MUTED) / 255) * (1 - found) + (np.array(SAGE) / 255) * found
        field += self.render_field(inten * ease(t / 0.6), col, scroll=scroll)
        # Threads from found words to the answer card.
        thread = ease((t - 3.6) / 1.2) * (1 - ease((t - 9.0) / 0.8))
        if thread > 0.01:
            ys, xs = np.nonzero(key)
            pick = np.linspace(0, len(xs) - 1, min(14, len(xs))).astype(int) if len(xs) else []
            tx, ty = self.W / 2, self.H * (0.60 if not self.vertical else 0.56)
            for i in pick:
                x0, y0 = xs[i] * CELL + CELL / 2, ys[i] * CELL + CELL / 2
                k = ease_out((t - 3.6 - (i % 5) * 0.08) / 1.0)
                x1, y1 = x0 + (tx - x0) * k, y0 + (ty - y0) * k
                d.line((x0, y0, x1, y1), fill=SAGE + (int(150 * thread),), width=2)
                d.ellipse((x1 - 4, y1 - 4, x1 + 4, y1 + 4), fill=SAGE + (int(230 * thread),))
        # Question bar.
        qa = window(t, 0.3, 9.6, 0.5)
        top = 0.30 if not self.vertical else 0.34
        self.card(d, (0.18 if not self.vertical else 0.06, top - 0.05, 0.82 if not self.vertical else 0.94,
                      top + 0.05), qa, radius=40)
        q = "What did we decide about the Globex export?"
        shown, typing = self.typed(q, t, 0.8, cps=26)
        caret = "|" if typing or (int(t * 2) % 2 == 0 and t < 3.0) else ""
        self.text(d, (0.5, top), shown + caret, 36, SANS, INK, alpha=qa)
        # Answer card.
        aa = window(t, 4.6, 9.6, 0.6)
        cy = 0.60 if not self.vertical else 0.56
        self.card(d, (0.24 if not self.vertical else 0.08, cy - 0.11, 0.76 if not self.vertical else 0.92,
                      cy + 0.11), aa)
        self.text(d, (0.5, cy - 0.035), "Batch rows in 500s, ship Friday.", 48, SERIF, INK, alpha=aa)
        ca = window(t, 5.6, 9.6, 0.5)
        dx = 0.12 if not self.vertical else 0.2
        self.chip(d, 0.5 - dx, cy + 0.055, "Tue 14:32 · Gmail", ca)
        self.chip(d, 0.5 + dx, cy + 0.055, "Wed 10:05 · Standup", ca)
        self.text(d, (0.5, 0.88), "Ask in plain words. Every answer shows where it came from.", 30, SANS, MUTED,
                  alpha=window(t, 6.0, 9.6, 0.6))

    def s_agents(self, t, field, d, ov):
        f = self.flow(t + 52, 0.7)
        field += self.render_field((0.04 + 0.16 * f ** 2) * ease(t / 0.6), MUTED, scroll=600 + t * 2)
        self.text(d, (0.5, 0.2), "Your AI agents can ask it too.", 56, alpha=window(t, 0.2, 5.9, 0.6))
        a = window(t, 0.7, 5.9, 0.5)
        x0, x1 = (0.2, 0.8) if not self.vertical else (0.06, 0.94)
        self.card(d, (x0, 0.33, x1, 0.74), a, radius=18)
        m = 0.03 if not self.vertical else 0.04
        lines = [
            (1.0, "you  ›  why did the export test fail yesterday?", INK),
            (2.4, "claude  ›  checking Taset memory …", MUTED),
            (3.1, "ERR_EXPORT_TIMEOUT on job 8812, Tue 14:32.", INK),
            (3.6, "You batched rows in 500s; the retry is still open.", INK),
        ]
        for i, (start, s, col) in enumerate(lines):
            shown, _ = self.typed(s, t, start, cps=48 if i else 30)
            self.text(d, (x0 + m, 0.40 + i * 0.075), shown, 28, MONO, col, alpha=a * (t > start), anchor="lm")
        self.chip(d, 0.5, 0.80, "Claude Code  ·  Codex  ·  any MCP agent", window(t, 4.2, 5.9, 0.5))

    def s_trust(self, t, field, d, ov):
        f = self.flow(t + 60, 0.6)
        r = np.hypot((self.gx - 0.5) * self.gw / self.gh, self.gy - 0.5)
        shrink = 0.9 - 0.75 * ease(t / 2.0)
        inten = (0.2 + 0.7 * f ** 1.5) * np.clip((shrink - r) * 8, 0, 1) * ease(t / 0.4)
        field += self.render_field(inten, SAGE, scroll=700 + t * 2)
        rows = ["Text only. No screenshots, no video.", "Stays on your Mac. No account.", "Open source. Free."]
        for i, s in enumerate(rows):
            self.text(d, (0.5, 0.36 + i * 0.12), s, 50, alpha=window(t, 1.2 + i * 0.9, 5.4, 0.5))

    def s_end(self, t, field, d, ov):
        f = self.flow(t + 70, 0.5)
        field += self.render_field((0.03 + 0.1 * f ** 2) * ease(t / 1.0), MUTED, scroll=800 + t)
        a = ease((t - 0.3) / 1.0)
        self.text(d, (0.5, 0.42), "Taset Neo", 120, alpha=a)
        w = 0.07 * ease((t - 0.8) / 0.8)
        y = 0.51 * self.H
        d.line((self.W * (0.5 - w), y, self.W * (0.5 + w), y), fill=SAGE + (int(255 * a),), width=3)
        self.text(d, (0.5, 0.58), "Your workday, remembered.", 40, SANS, MUTED, alpha=ease((t - 1.2) / 0.8))
        self.text(d, (0.5, 0.70), "taset.up.railway.app", 34, MONO, SAGE, alpha=ease((t - 1.9) / 0.8))
        self.text(d, (0.5, 0.76), "Free for Mac  ·  open source on GitHub", 26, SANS, MUTED,
                  alpha=ease((t - 2.3) / 0.8))


def scene_at(t):
    acc = 0.0
    for name, dur in SCENES:
        if t < acc + dur:
            return name, t - acc
        acc += dur
    return SCENES[-1][0], SCENES[-1][1] - 1e-3


def scene_start(name):
    acc = 0.0
    for n, dur in SCENES:
        if n == name:
            return acc
        acc += dur
    raise KeyError(name)


# ---------- sound ----------

def score():
    n = int(TOTAL * SR)
    t = np.arange(n) / SR
    out = np.zeros((n, 2), np.float32)

    def env(start, attack, hold, release):
        e = np.clip((t - start) / attack, 0, 1)
        e *= 1 - np.clip((t - start - attack - hold) / release, 0, 1)
        return e ** 2

    def note(freq, start, dur, amp, pan=0.0, attack=1.5, bright=0.25):
        e = env(start, attack, max(0.0, dur - attack), 2.5)
        w = np.sin(2 * np.pi * freq * t) + bright * np.sin(2 * np.pi * freq * 2.003 * t) \
            + 0.5 * bright * np.sin(2 * np.pi * freq * 3.01 * t)
        w *= 1 + 0.08 * np.sin(2 * np.pi * 0.2 * t + freq)
        out[:, 0] += (w * e * amp * (1 - pan) * 0.5).astype(np.float32)
        out[:, 1] += (w * e * amp * (1 + pan) * 0.5).astype(np.float32)

    def hz(m):
        return 440 * 2 ** ((m - 69) / 12)

    s = scene_start
    # Pad: quiet and open at first, warmer when the name forms.
    chords = [
        (0.0, 12.0, [50, 57, 64, 69], 0.035),         # D sus
        (s("fade"), 5.5, [46, 53, 62, 65], 0.03),     # Bb add9 (the fade)
        (s("name"), 16.0, [50, 57, 62, 66, 73], 0.045),  # D maj9
        (s("ask") + 9.0, 8.0, [47, 54, 62, 66, 71], 0.04),  # Bm9
        (s("trust"), 12.0, [43, 50, 59, 62, 66], 0.045),  # G maj7 to the end
    ]
    for start, dur, notes, amp in chords:
        for i, m in enumerate(notes):
            note(hz(m), start, dur, amp, pan=(i / max(1, len(notes) - 1) - 0.5) * 0.6, attack=2.0)
    # Sub swell into the name, and a lift at the end.
    for start, dur, base in ((s("name") - 1.5, 4.0, 38), (s("end") - 0.8, 5.0, 31)):
        note(hz(base), start, dur, 0.09, attack=1.8, bright=0.05)
    # Bells: name, answer, chips, end.
    for when, m in ((s("name") + 1.2, 81), (s("name") + 1.6, 86), (s("ask") + 4.6, 78), (s("ask") + 5.6, 85),
                    (s("ask") + 5.75, 90), (s("end") + 0.4, 74), (s("end") + 0.9, 81)):
        e = np.where(t >= when, np.exp(-(t - when) * 2.2), 0)
        b = (np.sin(2 * np.pi * hz(m) * t) + 0.3 * np.sin(2 * np.pi * hz(m) * 2.76 * t)) * e * 0.06
        out += np.stack([b * 0.9, b * 1.1], 1).astype(np.float32)
    # Air: filtered noise swells at the fade and the name.
    rng = np.random.default_rng(3)
    noise = rng.normal(0, 1, n).astype(np.float32)
    k = 400
    noise = np.convolve(noise, np.ones(k) / k, mode="same") * 6
    for start, dur in ((s("fade") + 0.3, 3.5), (s("name") - 1.0, 2.0)):
        e = np.clip((t - start) / dur, 0, 1) ** 2 * (1 - np.clip((t - start - dur) / 0.6, 0, 1))
        out += np.stack([noise * e * 0.05] * 2, 1)
    # Key ticks while text is typed.
    def ticks(start, count, cps):
        for i in range(count):
            when = start + i / cps + rng.uniform(-0.01, 0.01)
            a = int(when * SR)
            L = int(0.025 * SR)
            if a + L >= n:
                continue
            click = rng.normal(0, 1, L) * np.exp(-np.arange(L) / (0.004 * SR))
            click = np.convolve(click, np.ones(6) / 6, mode="same") * 0.05
            out[a:a + L, 0] += click
            out[a:a + L, 1] += click * 0.8
    ticks(s("ask") + 0.8, len("What did we decide about the Globex export?"), 26)
    ticks(s("agents") + 1.0, len("why did the export test fail yesterday?"), 30)
    # Simple room: two delays.
    for delay, g in ((0.11, 0.25), (0.23, 0.15)):
        dsm = int(delay * SR)
        out[dsm:] += out[:-dsm][:, ::-1] * g
    fade = np.clip(t / 0.5, 0, 1) * np.clip((TOTAL - t) / 1.5, 0, 1)
    out *= fade[:, None]
    out /= max(1e-6, np.abs(out).max()) / 0.8
    return out


def write_wav(path, audio):
    data = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(data.tobytes())


# ---------- main ----------

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--out", default="taset-launch.mp4")
    p.add_argument("--frame", type=float)
    p.add_argument("--png")
    p.add_argument("--vertical", action="store_true")
    p.add_argument("--start", type=float, default=0.0)
    p.add_argument("--end", type=float, default=TOTAL)
    args = p.parse_args()
    film = Film(args.vertical)
    if args.frame is not None:
        Image.fromarray(film.frame(args.frame)).save(args.png or "still.png")
        return
    import imageio_ffmpeg
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    out = Path(args.out)
    wav = out.with_suffix(".wav")
    audio = score()
    a0, a1 = int(args.start * SR), int(args.end * SR)
    write_wav(wav, audio[a0:a1])
    cmd = [ff, "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{film.W}x{film.H}",
           "-r", str(FPS), "-i", "-", "-i", str(wav), "-c:v", "libx264", "-preset", "slow", "-crf", "17",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", str(out)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    frames = int((args.end - args.start) * FPS)
    for i in range(frames):
        proc.stdin.write(film.frame(args.start + i / FPS).tobytes())
        if i % 60 == 0:
            print(f"{i}/{frames}", file=sys.stderr, flush=True)
    proc.stdin.close()
    proc.wait()
    wav.unlink()
    print(out)


if __name__ == "__main__":
    main()
