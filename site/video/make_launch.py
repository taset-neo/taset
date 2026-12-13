#!/usr/bin/env python3
"""Taset Neo launch film: 30.5 seconds, 1920x1080 or 1080x1920, 30 fps, cut to a 120 bpm score made here.

Everything is drawn in code: stylised Mac windows (not screen recordings), a field of characters made from the
words of a workday, crisp type, and a synthesised score (kick, hats, sub, pad, riser, soft keys). No stock
material, nothing to licence.

    python make_launch.py --out taset-launch.mp4
    python make_launch.py --vertical --out taset-launch-9x16.mp4
    python make_launch.py --frame 12.5 --png still.png
    python make_launch.py --sheet sheet.png            # a contact sheet of stills

Needs numpy, pillow, imageio-ffmpeg.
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
SR = 48000
BEAT = 0.5  # 120 bpm
CELL = 16

BG = (10, 10, 12)
INK = (244, 241, 234)
MUTED = (150, 148, 156)
DIM = (92, 92, 100)
MINT = (142, 240, 180)
AMBER = (255, 196, 107)
WIN = (24, 24, 28)
WIN_BAR = (32, 32, 37)
EDGE = (58, 58, 66)
RED = (255, 122, 110)

FONTS = "/System/Library/Fonts/"
SERIF = FONTS + "NewYork.ttf"
SANS = FONTS + "SFNS.ttf"
MONO = FONTS + "SFNSMono.ttf"

REPO = "github.com/taset-neo/taset"

DAY = """Re: Globex export timeout. Batch rows in 500s and ship Friday. Thanks, Maya.
standup moved to 11. billing migration blocked on review. I'll take the retry logic.
def export(rows): for chunk in batched(rows, 500): write(chunk)
Q3 renewal Contoso 48k annual, legal wants net-60, Priya to confirm by Thursday.
ERR_EXPORT_TIMEOUT at 14:32 on job 8812. Retrying with smaller batches.
Coffee chat Tuesday 4pm, bring the onboarding numbers. Design review moved to 11.
git commit -m "Batch export rows" pytest -q 1 failed 211 passed
Invoice 2291 paid. Ticket 4821 escalated: customer cannot download CSV.
Decision: weekly digests, not daily, starting next sprint.
Draft reply to Sam: the launch moves from March to April because of the audit.
"""

# (name, seconds). Every boundary is on the beat.
SCENES = [("hook", 3.0), ("montage", 3.0), ("keep", 2.5), ("reveal", 2.5), ("ask", 5.0), ("agents", 5.0),
          ("trust", 3.0), ("end", 4.5)]
TOTAL = sum(d for _, d in SCENES)


def start_of(name):
    acc = 0.0
    for n, d in SCENES:
        if n == name:
            return acc
        acc += d
    raise KeyError(name)


def scene_at(t):
    acc = 0.0
    for n, d in SCENES:
        if t < acc + d:
            return n, t - acc
        acc += d
    return SCENES[-1][0], SCENES[-1][1] - 1e-3


# ---------- easing ----------

def clamp(x, a=0.0, b=1.0):
    return max(a, min(b, x))


def ease(x):
    x = clamp(x)
    return x * x * (3 - 2 * x)


def expo_out(x):
    x = clamp(x)
    return 1 - 2 ** (-10 * x) if x < 1 else 1.0


def back_out(x, s=1.4):
    x = clamp(x)
    return 1 + (s + 1) * (x - 1) ** 3 + s * (x - 1) ** 2


_fonts = {}


def font(path, size):
    key = (path, int(size))
    if key not in _fonts:
        _fonts[key] = ImageFont.truetype(path, int(size))
    return _fonts[key]


def perspective(img, tilt, scale=1.0):
    """Turn an RGBA card around its vertical axis by `tilt` (-1..1)."""
    w, h = img.size
    out = img
    if abs(tilt) > 1e-3:
        k = 0.16 * tilt
        dst = [(0, h * max(0, k)), (w, h * max(0, -k)), (w, h * (1 - max(0, -k))), (0, h * (1 - max(0, k)))]
        src = [(0, 0), (w, 0), (w, h), (0, h)]
        A, B = [], []
        for (x, y), (u, v) in zip(dst, src):
            A.append([x, y, 1, 0, 0, 0, -u * x, -u * y])
            A.append([0, 0, 0, x, y, 1, -v * x, -v * y])
            B += [u, v]
        coeffs = np.linalg.solve(np.array(A, float), np.array(B, float))
        out = img.transform((w, h), Image.PERSPECTIVE, tuple(coeffs), Image.BICUBIC)
    if abs(scale - 1) > 1e-3:
        out = out.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.BICUBIC)
    return out


# ---------- the film ----------

class Film:
    def __init__(self, vertical=False):
        self.vertical = vertical
        self.W, self.H = (1080, 1920) if vertical else (1920, 1080)
        self.u = 1.0  # type unit: pixels at 1920 wide; the phone cut uses the same sizes and breaks lines instead
        self.gw, self.gh = self.W // CELL, self.H // CELL
        gy, gx = np.mgrid[0:self.gh, 0:self.gw].astype(np.float32)
        self.gx, self.gy = gx / self.gw, gy / self.gh
        self.rng = np.random.default_rng(5)
        self._atlas()
        self._stream()
        self._masks = {}
        self._cards = {}
        self._light = None

    # ----- character field -----
    def _atlas(self):
        self.charset = sorted(set(DAY.replace("\n", " ")))
        f = font(MONO, 14)
        tiles = []
        for c in self.charset:
            im = Image.new("L", (CELL, CELL), 0)
            ImageDraw.Draw(im).text((CELL / 2, CELL / 2), c, font=f, fill=255, anchor="mm")
            tiles.append(np.asarray(im, np.float32) / 255)
        self.atlas = np.stack(tiles)

    def _stream(self):
        lines = [l.strip() for l in DAY.strip().splitlines()]
        idx = {c: i for i, c in enumerate(self.charset)}
        rng = np.random.default_rng(11)
        n = self.gw * self.gh
        parts = []
        while sum(len(p) + 1 for p in parts) < n * 3:
            parts += rng.permutation(lines).tolist()
        self.text = " ".join(parts) + " "
        self.codes = np.array([idx[c] for c in self.text], np.int32)
        self.key = np.zeros(len(self.codes), bool)
        for word in ("Globex", "500s", "ship Friday"):
            s = 0
            while (i := self.text.find(word, s)) >= 0:
                if rng.random() < 0.3:
                    self.key[i:i + len(word)] = True
                s = i + len(word)

    def offset(self, scroll):
        return int(scroll) % (len(self.codes) - self.gw * self.gh)

    def window_cells(self, scroll):
        n = self.gw * self.gh
        off = self.offset(scroll)
        return (self.codes[off:off + n].reshape(self.gh, self.gw),
                self.key[off:off + n].reshape(self.gh, self.gw))

    def word_at(self, scroll, row, col, length):
        i = self.offset(scroll) + row * self.gw + col
        return self.text[i:i + length]

    def flow(self, t, speed=1.0):
        x = self.gx * 6.0
        y = self.gy * 6.0 * self.gh / self.gw
        a = np.sin(x * 1.3 + t * 0.5 * speed) + np.sin(y * 2.1 - t * 0.37 * speed)
        b = np.sin((x + y) * 0.9 + t * 0.29 * speed + 1.3) + np.sin((x - y) * 2.3 - t * 0.6 * speed)
        return (a + b) * 0.125 + 0.5

    def field(self, inten, color, scroll):
        idx, _ = self.window_cells(scroll)
        inten = np.broadcast_to(np.clip(inten, 0, 2), (self.gh, self.gw))
        tiles = self.atlas[idx] * inten[..., None, None]
        img = tiles.transpose(0, 2, 1, 3).reshape(self.gh * CELL, self.gw * CELL)
        if isinstance(color, tuple):
            rgb = img[..., None] * (np.array(color, np.float32) / 255)
        else:
            rgb = img[..., None] * np.repeat(np.repeat(color, CELL, 0), CELL, 1)
        return self.fit(rgb)

    def fit(self, a):
        """Pad a grid-sized image (a whole number of cells) to the frame, centred."""
        py, px = self.H - a.shape[0], self.W - a.shape[1]
        if not py and not px:
            return a
        return np.pad(a, ((py // 2, py - py // 2), (px // 2, px - px // 2), (0, 0)))

    def mask(self, text, size, y=0.5, path=SERIF, blur=0.4):
        key = (text, size, y, path)
        if key not in self._masks:
            im = Image.new("L", (self.gw * 4, self.gh * 4), 0)
            ImageDraw.Draw(im).text((im.width / 2, im.height * y), text, font=font(path, size), fill=255,
                                    anchor="mm")
            im = im.resize((self.gw, self.gh), Image.LANCZOS).filter(ImageFilter.GaussianBlur(blur))
            self._masks[key] = np.asarray(im, np.float32) / 255
        return self._masks[key]

    # ----- drawing helpers -----
    def type(self, d, xy, s, size, path=SANS, fill=INK, alpha=1.0, anchor="mm"):
        if alpha <= 0.01 or not s:
            return
        rows = s.split("\n")
        lh = size * self.u * 1.18
        y0 = xy[1] * self.H - lh * (len(rows) - 1) / 2
        for k, row in enumerate(rows):
            d.text((xy[0] * self.W, y0 + k * lh), row, font=font(path, size * self.u),
                   fill=fill + (int(255 * clamp(alpha)),), anchor=anchor)

    def pill(self, d, cx, cy, label, alpha, color=MINT, size=30):
        if alpha <= 0.01:
            return
        f = font(SANS, size * self.u)
        w = d.textlength(label, font=f) + 2.2 * size * self.u
        h = 2.0 * size * self.u
        x, y = cx * self.W, cy * self.H
        a = int(255 * clamp(alpha))
        d.rounded_rectangle((x - w / 2, y - h / 2, x + w / 2, y + h / 2), radius=h / 2,
                            fill=(color[0] // 7, color[1] // 7, color[2] // 7, a), outline=color + (a,), width=2)
        d.text((x, y), label, font=f, fill=color + (a,), anchor="mm")

    def card(self, kind):
        """A stylised Mac window, drawn once. Each app gets its own silhouette."""
        if kind in self._cards:
            return self._cards[kind]
        u = self.u
        W, H = int(1100 * u), int(600 * u)
        if kind == "terminal":
            W, H = (int(1560 * u), int(560 * u)) if not self.vertical else (1000, 860)
        im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        r = int(22 * u)
        body = (14, 14, 16) if kind in ("term", "terminal") else WIN
        d.rounded_rectangle((0, 0, W - 1, H - 1), radius=r, fill=body + (255,), outline=EDGE + (255,), width=2)
        d.rounded_rectangle((1, 1, W - 2, int(64 * u)), radius=r, fill=WIN_BAR + (255,))
        d.rectangle((1, int(40 * u), W - 2, int(64 * u)), fill=WIN_BAR + (255,))
        # Lit top edge: a thin highlight that fades towards the sides.
        hl = np.clip(1 - np.abs(np.linspace(-1, 1, W)) ** 2, 0, 1)
        edge = Image.fromarray((np.tile(hl, (2, 1)) * 150).astype(np.uint8), "L")
        im.paste(Image.new("RGBA", (W, 2), (255, 255, 255, 255)), (0, 1), edge)
        for i, c in enumerate(((255, 95, 87), (254, 188, 46), (40, 200, 64))):
            cx = (34 + i * 30) * u
            d.ellipse((cx - 9 * u, 23 * u, cx + 9 * u, 41 * u), fill=c + (255,))
        title, lines = CARDS[kind]
        d.text((W / 2, 32 * u), title, font=font(SANS, 24 * u), fill=MUTED + (255,), anchor="mm")
        x0 = 56 * u
        if kind == "chat":  # channel rail
            d.rectangle((2, 66 * u, 250 * u, H - 3), fill=(19, 19, 23, 255))
            for k, ch in enumerate(("# general", "# billing", "# design", "# launch")):
                yy = 120 * u + k * 56 * u
                if ch == "# billing":
                    d.rounded_rectangle((14 * u, yy - 22 * u, 236 * u, yy + 22 * u), radius=10 * u,
                                        fill=(40, 48, 44, 255))
                d.text((34 * u, yy), ch, font=font(SANS, 26 * u), fill=(INK if ch == "# billing" else DIM) + (255,),
                       anchor="lm")
            x0 = 300 * u
        if kind == "mail":  # message list
            d.rectangle((2, 66 * u, 300 * u, H - 3), fill=(19, 19, 23, 255))
            for k in range(5):
                yy = 110 * u + k * 92 * u
                if k == 0:
                    d.rounded_rectangle((12 * u, yy - 34 * u, 288 * u, yy + 44 * u), radius=12 * u,
                                        fill=(52, 44, 30, 255))
                d.rounded_rectangle((30 * u, yy - 14 * u, (200 - 25 * (k % 3)) * u, yy - 2 * u), radius=5 * u,
                                    fill=((AMBER if k == 0 else DIM) + (255,)))
                d.rounded_rectangle((30 * u, yy + 12 * u, (250 - 30 * (k % 2)) * u, yy + 22 * u), radius=5 * u,
                                    fill=(60, 60, 68, 255))
            x0 = 350 * u
        y = 116 * u
        for style, text in lines:
            path, size, col = {"h": (SANS, 44, INK), "b": (SANS, 34, INK), "m": (SANS, 28, MUTED),
                               "c": (MONO, 30, INK), "e": (MONO, 30, RED), "g": (MONO, 30, MINT),
                               "a": (SANS, 34, AMBER), "s": (SERIF, 50, INK)}[style]
            xx = x0
            if kind == "chat" and style in ("b", "a"):
                d.ellipse((x0, y - 20 * u, x0 + 40 * u, y + 20 * u),
                          fill=((AMBER if style == "a" else (110, 140, 220)) + (255,)))
                xx = x0 + 60 * u
            if kind == "pr" and text.startswith("+"):
                d.rectangle((x0 - 20 * u, y - 24 * u, W - 40 * u, y + 24 * u), fill=(22, 48, 34, 255))
                d.rectangle((x0 - 20 * u, y - 24 * u, x0 - 14 * u, y + 24 * u), fill=(60, 200, 110, 255))
            if kind == "pr" and style == "e":
                d.ellipse((x0, y - 12 * u, x0 + 24 * u, y + 12 * u), fill=RED + (255,))
                xx = x0 + 40 * u
            if kind == "cal" and style == "b":
                tint = {0: MINT, 1: AMBER, 2: (130, 160, 255)}[len([1 for s2, _ in lines[:lines.index((style, text))]
                                                                     if s2 == "b"]) % 3]
                d.rounded_rectangle((x0 - 16 * u, y - 30 * u, W - 60 * u, y + 30 * u), radius=12 * u,
                                    fill=(tint[0] // 6, tint[1] // 6, tint[2] // 6, 255))
                d.rectangle((x0 - 16 * u, y - 30 * u, x0 - 10 * u, y + 30 * u), fill=tint + (255,))
                xx = x0 + 10 * u
            d.text((xx, y), text, font=font(path, size * u), fill=col + (255,), anchor="lm")
            y += size * u * (2.0 if kind == "cal" else 1.8)
        self._cards[kind] = im
        return im

    def glow(self, ov, cx, cy, rx, ry, color, alpha):
        """A soft coloured light behind something."""
        if alpha <= 0.01:
            return
        key = ("glow", int(rx), int(ry), color)
        if key not in self._cards:
            w, h = int(rx * 2), int(ry * 2)
            yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
            g = np.exp(-(((xx - w / 2) / (w / 4)) ** 2 + ((yy - h / 2) / (h / 4)) ** 2))
            a = Image.fromarray((g * 255).astype(np.uint8), "L")
            sprite = Image.new("RGBA", (w, h), color + (0,))
            sprite.putalpha(a)
            self._cards[key] = sprite
        sp = self._cards[key].copy()
        sp.putalpha(sp.getchannel("A").point(lambda v: int(v * alpha)))
        self.paste(ov, sp, int(cx * self.W - sp.width / 2), int(cy * self.H - sp.height / 2))

    def typed(self, d, x, y, segments, t, start, cps, size):
        """Type coloured segments as one line."""
        n = int(clamp((t - start) * cps, 0, 10_000))
        f = font(MONO, size)
        for text, col in segments:
            if n <= 0:
                break
            part = text[:n]
            d.text((x, y), part, font=f, fill=col + (255,), anchor="lm")
            x += d.textlength(part, font=f)
            n -= len(text)

    def place(self, ov, img, cx, cy, alpha=1.0, tilt=0.0, scale=1.0, shadow=True):
        if alpha <= 0.01:
            return
        im = perspective(img, tilt, scale)
        if alpha < 0.999:
            im = im.copy()
            im.putalpha(im.getchannel("A").point(lambda v: int(v * alpha)))
        x, y = int(cx * self.W - im.width / 2), int(cy * self.H - im.height / 2)
        if shadow:
            pad = 90
            sh = Image.new("RGBA", (im.width + 2 * pad, im.height + 2 * pad), (0, 0, 0, 0))
            ImageDraw.Draw(sh).rounded_rectangle((pad, pad + 30, pad + im.width, pad + 30 + im.height), radius=30,
                                                 fill=(0, 0, 0, int(190 * alpha)))
            sh = sh.filter(ImageFilter.GaussianBlur(40))
            self.paste(ov, sh, x - pad, y - pad)
        self.paste(ov, im, x, y)

    def paste(self, ov, im, x, y):
        # alpha_composite needs a non-negative destination; crop what falls off the frame.
        cx0, cy0 = max(0, -x), max(0, -y)
        if cx0 or cy0:
            im = im.crop((cx0, cy0, im.width, im.height))
        ov.alpha_composite(im, (max(0, x), max(0, y)))

    # ----- frame -----
    def frame(self, t):
        name, lt = scene_at(t)
        fld = np.zeros((self.H, self.W, 3), np.float32)
        ov = Image.new("RGBA", (self.W, self.H), (0, 0, 0, 0))
        d = ImageDraw.Draw(ov)
        cam = getattr(self, "s_" + name)(lt, fld, d, ov) or {}
        z = cam.get("zoom", 1.0)
        fim = Image.fromarray((np.clip(fld, 0, 1) * 255).astype(np.uint8))
        if abs(z - 1) > 1e-3:
            cw, ch = int(self.W / z), int(self.H / z)
            fim = fim.crop(((self.W - cw) // 2, (self.H - ch) // 2, (self.W + cw) // 2,
                            (self.H + ch) // 2)).resize((self.W, self.H), Image.BILINEAR)
        f = np.asarray(fim, np.float32) / 255
        glow = np.asarray(fim.resize((self.W // 4, self.H // 4), Image.BILINEAR)
                          .filter(ImageFilter.GaussianBlur(7)).resize((self.W, self.H), Image.BILINEAR),
                          np.float32) / 255
        rgb = np.array(BG, np.float32) / 255 + self.light() + f + glow * 0.8
        base = Image.fromarray((np.clip(rgb, 0, 1) * 255).astype(np.uint8)).convert("RGBA")
        halo = ov.filter(ImageFilter.GaussianBlur(18))
        halo.putalpha(halo.getchannel("A").point(lambda v: v // 4))
        base = Image.alpha_composite(base, halo)
        base = Image.alpha_composite(base, ov)
        push = cam.get("push", 1.0)
        if push > 1.001:  # a slow dolly in on the whole frame, so nothing ever sits frozen
            cw, ch = int(self.W / push), int(self.H / push)
            base = base.crop(((self.W - cw) // 2, (self.H - ch) // 2, (self.W - cw) // 2 + cw,
                              (self.H - ch) // 2 + ch)).resize((self.W, self.H), Image.BICUBIC)
        out = np.asarray(base.convert("RGB"), np.float32)
        out = out + cam.get("flash", 0.0) * 60
        out = out + self.rng.normal(0, 1.6, (self.H, self.W, 1)).astype(np.float32)
        out = out * (1 - ease((t - TOTAL + 0.6) / 0.6))
        return np.clip(out, 0, 255).astype(np.uint8)

    def light(self):
        if self._light is None:
            y, x = np.mgrid[0:self.H, 0:self.W].astype(np.float32)
            g = np.exp(-(((x - self.W * 0.5) / (self.W * 0.55)) ** 2 + ((y - self.H * 0.42) / (self.H * 0.6)) ** 2))
            self._light = g[..., None] * np.array([0.035, 0.035, 0.045], np.float32)
        return self._light

    def v(self, landscape, portrait):
        return portrait if self.vertical else landscape

    # ----- scenes -----
    # Every scene returns a camera: "push" scales the whole frame (a slow dolly in), "zoom" only the field.
    def s_hook(self, t, fld, d, ov):
        fld += self.field(0.05 + 0.05 * self.flow(t), DIM, scroll=t * 8)
        tilt = -0.25 * (1 - expo_out(t / 1.2))
        self.place(ov, self.hook_card(t), 0.5, self.v(0.57, 0.53), tilt=tilt, scale=self.v(1.0, 0.94))
        self.type(d, (0.5, self.v(0.16, 0.19)), self.v("Every morning, your AI starts from zero.",
                                                     "Every morning,\nyour AI starts\nfrom zero."), self.v(64, 88), SERIF)
        return {"zoom": 1.0 + 0.02 * t, "push": 1.0 + 0.012 * t}

    def terminal(self, t, rows, size, top, step):
        """A terminal card with typed rows. rows: (segments, start, cps); start None = right after the row above."""
        img = self.card("terminal").copy()
        dd = ImageDraw.Draw(img)
        prev_end = 0.0
        for k, (segs, start, cps) in enumerate(rows):
            start = prev_end if start is None else start
            n = sum(len(x) for x, _ in segs)
            prev_end = start + n / cps
            self.typed(dd, 48 * self.u, top + k * step, segs, t, start, cps, size)
        return img

    def hook_card(self, t):
        if self.vertical:
            return self.terminal(t, [
                ([("you › what did we decide", INK)], -99, 1), ([("      about Globex export?", INK)], -99, 1),
                ([("claude › I don't have", RED)], 0.2, 64), ([("         any context", RED)], None, 64),
                ([("         on that. Could", RED)], None, 64), ([("         you paste it again?", RED)], None, 64)],
                44, 150, 92)
        u = self.u
        base = self.card("terminal").copy()
        d = ImageDraw.Draw(base)
        lines = [("you  ›  what did we decide about the Globex export?", INK, -1, 70),
                 ("claude  ›  I don't have any context on that.", RED, 0.25, 60),
                 ("           Could you paste the thread again?", RED, 1.05, 60)]
        y = 140 * u
        for s, col, start, cps in lines:
            n = len(s) if start < 0 else int(clamp((t - start) * cps, 0, len(s)))
            d.text((56 * u, y), s[:n], font=font(MONO, 38 * u), fill=col + (255,), anchor="lm")
            y += 80 * u
        return base

    MONTAGE = [("mail", -0.18, 0.45), ("chat", 0.16, -0.32), ("pr", -0.1, 0.22), ("term", 0.12, -0.42),
               ("doc", -0.06, 0.3), ("cal", 0.0, -0.15)]

    def s_montage(self, t, fld, d, ov):
        i = min(5, int(t / BEAT))
        lt = t - i * BEAT
        f = self.flow(t + 3)
        fld += self.field((0.06 + 0.25 * f ** 2) * (0.4 + 0.6 * i / 5), INK, scroll=50 + t * 30)
        wide = 1.0 if not self.vertical else 0.25
        for j in range(max(0, i - 2), i):
            k = i - j
            kind, x, tl = self.MONTAGE[j]
            self.place(ov, self.card(kind), 0.5 + x * wide * 1.6, self.v(0.53, 0.5) - self.v(0.05, 0.035) * k,
                       alpha=0.5 / k, tilt=tl * 1.3, scale=self.v(0.8, 0.84) - 0.05 * k, shadow=False)
        kind, x, tl = self.MONTAGE[i]
        p = back_out(lt / 0.3)
        self.place(ov, self.card(kind), 0.5 + x * wide * 0.5 * (1 - p) + x * 0.15 * wide,
                   self.v(0.56, 0.54) + 0.05 * (1 - p), tilt=tl * (1 - 0.6 * p), scale=self.v(0.9, 0.86) + 0.1 * p)
        self.type(d, (0.5, self.v(0.1, 0.2)), self.v("Your day is full of answers.", "Your day is\nfull of answers."),
                  self.v(64, 88), SERIF)
        return {"zoom": 1.02, "flash": 0.22 * max(0.0, 1 - lt / 0.1), "push": 1.0 + 0.01 * t}

    def s_keep(self, t, fld, d, ov):
        # The window's chrome falls away; the words stay and pour into the field.
        p = ease(t / 0.45)
        if p < 1:
            self.place(ov, self.card("cal"), 0.5, self.v(0.56, 0.52), alpha=1 - p, tilt=-0.15 * (1 - p),
                       scale=self.v(1.0, 0.96) + 0.12 * p, shadow=False)
        self.type(d, (0.5, self.v(0.1, 0.2)), self.v("Your day is full of answers.", "Your day is\nfull of answers."),
                  self.v(64, 88), SERIF, alpha=1 - ease(t / 0.35))
        f = self.flow(t + 6)
        rise = 0.35 + 0.65 * ease(t / 0.5)
        sweep = np.clip(1.5 - np.abs(self.gy - 1.2 + t * 0.8) * 3, 0, 1)
        # Keep the band behind the words quiet so they read on a phone.
        quiet = 1 - 0.88 * np.clip(1 - np.abs(self.gy - 0.5) / 0.14, 0, 1) * ease((t - 0.3) / 0.4)
        inten = (0.15 + 0.85 * f ** 1.6 + 0.6 * sweep) * rise * quiet
        _, key = self.window_cells(200 + t * 20)
        col = np.ones((self.gh, self.gw, 3), np.float32) * (np.array(INK) / 255)
        col[key] = np.array(MINT) / 255
        fld += self.field(inten, col, scroll=200 + t * 20)
        a = ease((t - 0.5) / 0.3)
        self.type(d, (0.5, self.v(0.455, 0.45)), self.v("Taset keeps the words.", "Taset keeps\nthe words."),
                  self.v(96, 110), SERIF, alpha=a)
        self.type(d, (0.5, self.v(0.55, 0.56)), self.v("Not screenshots. Not video. Just text, on your Mac.",
                                                       "No screenshots.\nJust text, on your Mac."), self.v(44, 54), SANS,
                  alpha=ease((t - 0.9) / 0.35))
        return {"zoom": 1.0 + 0.05 * t, "push": 1.0 + 0.01 * t}

    def s_reveal(self, t, fld, d, ov):
        m = self.mask("Taset Neo", self.v(50, 40), 0.43, blur=0.6)
        form = expo_out(t / 0.8)
        f = self.flow(t + 9)
        inten = (0.1 + 0.4 * f ** 2) * (1 - 0.75 * form) + m * form * (1.5 + 0.5 * f)
        col = np.ones((self.gh, self.gw, 3), np.float32) * (np.array(DIM) / 255)
        col = col * (1 - m[..., None]) + (np.array(MINT) / 255) * m[..., None]
        fld += self.field(inten, col, scroll=300 + t * 4)
        solid = self.fit(np.repeat(np.repeat(m * form, CELL, 0), CELL, 1)[..., None])
        fld += solid * (np.array(MINT, np.float32) / 255) * 0.12
        self.type(d, (0.5, 0.43), "Taset Neo", self.v(190, 168), SERIF, INK, alpha=ease((t - 0.4) / 0.4))
        self.type(d, (0.5, self.v(0.7, 0.62)), self.v("Your agents finally know what you did yesterday.",
                                                     "Your agents finally know\nwhat you did yesterday."), self.v(56, 62), SANS,
                  alpha=ease((t - 0.7) / 0.35))
        return {"zoom": 1.06 - 0.06 * expo_out(t / 1.2), "flash": 0.55 * max(0.0, 1 - t / 0.25),
                "push": 1.0 + 0.018 * t}

    TOKENS = [("Globex", 0.2, 0.42), ("500s", 0.8, 0.36), ("ship Friday", 0.27, 0.8), ("Tue 14:32", 0.76, 0.84)]

    def s_ask(self, t, fld, d, ov):
        f = self.flow(t + 12, 0.8)
        scroll = 420 + t * 3
        _, key = self.window_cells(scroll)
        found = ease((t - 1.9) / 0.4)
        inten = (0.05 + 0.2 * f ** 2) * (1 - 0.5 * found)
        fld += self.field(inten, DIM, scroll=scroll)
        top = self.v(0.2, 0.22)
        qa = ease(t / 0.2)
        x0, x1 = self.v((0.14, 0.86), (0.04, 0.96))
        h = self.v(0.065, 0.038)
        a = int(255 * qa)
        d.rounded_rectangle((x0 * self.W, (top - h) * self.H, x1 * self.W, (top + h) * self.H), radius=60 * self.u,
                            fill=WIN + (a,), outline=EDGE + (a,), width=2)
        q = self.v("What did we decide about the Globex export?", "What did we decide on Globex?")
        n = int(clamp((t - 0.2) * 32, 0, len(q)))
        caret = "|" if t < 2.0 and (n < len(q) or int(t * 3) % 2 == 0) else ""
        self.type(d, (x0 + self.v(0.03, 0.05), top), q[:n] + caret, self.v(46, 54), SANS, alpha=qa, anchor="lm")
        cy = self.v(0.6, 0.52)
        # Sources light up around the frame, then pull into the answer.
        for k, (word, wx, wy) in enumerate(self.TOKENS):
            if self.vertical:
                wx = 0.5 + (wx - 0.5) * 0.9
            appear = ease((t - 1.9 - k * 0.08) / 0.2)
            pull = clamp((t - 2.6 - k * 0.04) / 0.35) ** 3  # ease-in: snaps into the card
            if appear <= 0 or pull >= 0.98:
                continue
            bx = wx + (0.5 - wx) * pull
            by = wy + (cy - wy) * pull
            self.glow(ov, bx, by, 90 * self.u, 36 * self.u, AMBER, 0.18 * appear * (1 - pull))
            self.type(d, (bx, by), word, self.v(40, 50) * (1 - 0.4 * pull), MONO, AMBER, alpha=appear * (1 - pull))
        if t > 2.95:
            p = back_out((t - 2.95) / 0.45)
            w, hh = self.v((0.62, 0.13), (0.92, 0.1))
            s = 0.92 + 0.08 * p
            a = int(255 * clamp((t - 2.95) / 0.15))
            self.glow(ov, 0.5, cy, w * self.W * 0.75, hh * self.H * 3.0, AMBER, 0.22 * a / 255)
            d.rounded_rectangle(((0.5 - w / 2 * s) * self.W, (cy - hh * s) * self.H, (0.5 + w / 2 * s) * self.W,
                                 (cy + hh * s) * self.H), radius=28 * self.u, fill=WIN + (a,),
                                outline=AMBER + (int(a * 0.7),), width=2)
            self.type(d, (0.5, cy - self.v(0.035, 0.03)), self.v("Batch rows in 500s, ship Friday.",
                                                                "Batch rows in 500s,\nship Friday."), self.v(66, 72), SERIF,
                      alpha=a / 255)
            ca = ease((t - 3.35) / 0.3)
            dx = self.v(0.13, 0.22)
            self.pill(d, 0.5 - dx, cy + self.v(0.06, 0.055), "Tue 14:32 · Mail", ca, AMBER, self.v(30, 32))
            self.pill(d, 0.5 + dx, cy + self.v(0.06, 0.055), "Wed 10:05 · Standup", ca, AMBER, self.v(30, 32))
        self.type(d, (0.5, self.v(0.88, 0.76)), self.v("Ask in plain words. Every answer shows its source.",
                                                       "Ask in plain words.\nEvery answer shows\nits source."),
                  self.v(46, 60), SANS,
                  alpha=ease((t - 3.6) / 0.35))
        return {"zoom": 1.0 + 0.015 * t, "push": 1.0 + 0.012 * t}

    def s_agents(self, t, fld, d, ov):
        f = self.flow(t + 20, 0.8)
        fld += self.field(0.04 + 0.14 * f ** 2, DIM, scroll=600 + t * 3)
        self.type(d, (0.5, self.v(0.13, 0.17)), self.v("Now your AI agents remember too.",
                                                      "Now your AI agents\nremember too."),
                  self.v(66, 88), SERIF, alpha=ease(t / 0.25))
        u = self.u
        if self.vertical:
            img = self.terminal(t, [
                ([("you › why did the export", INK)], 0.2, 48), ([("      test fail yesterday?", INK)], None, 48),
                ([("claude › ", MUTED), ("● taset", MINT), (".context_search", MINT)], 1.3, 90),
                ([('         ("export test failed")', MUTED)], None, 90),
                ([("         ", INK), ("ERR_EXPORT_TIMEOUT", RED)], 1.85, 80),
                ([("         job 8812, ", INK), ("Tue 14:32", AMBER)], None, 80),
                ([("         You batched rows", INK)], 2.35, 80),
                ([("         in ", INK), ("500s", MINT), (". Retry open.", INK)], None, 80)], 40, 130, 86)
            p = expo_out(t / 0.7)
            self.place(ov, img, 0.5, 0.5, tilt=0.3 * (1 - p) - 0.04, scale=0.88 + 0.06 * p)
            pa = ease((t - 3.2) / 0.3)
            self.glow(ov, 0.5, 0.8, 480, 90, MINT, 0.3 * pa)
            self.pill(d, 0.5, 0.8, "Claude Code · Codex · any MCP agent", pa, MINT, 34)
            return {"zoom": 1.0 + 0.01 * t, "push": 1.0 + 0.016 * t}
        img = self.card("terminal").copy()
        dd = ImageDraw.Draw(img)
        sz = 36 * u
        x = 56 * u
        ind = "           "
        self.typed(dd, x, 130 * u, [("you  ›  why did the export test fail yesterday?", INK)], t, 0.2, 48, sz)
        self.typed(dd, x, 218 * u, [("claude  ›  ", MUTED), ("● taset", MINT), (".context_search", MINT),
                                    ('("export test failed")', MUTED), ("  2 sources", DIM)], t, 1.3, 90, sz)
        self.typed(dd, x, 306 * u, [(ind, INK), ("ERR_EXPORT_TIMEOUT", RED), (" on job 8812, ", INK),
                                    ("Tue 14:32", AMBER), (".", INK)], t, 1.85, 80, sz)
        self.typed(dd, x, 394 * u, [(ind, INK), ("You batched rows in ", INK), ("500s", MINT),
                                    (". The retry is still open.", INK)], t, 2.35, 80, sz)
        p = expo_out(t / 0.7)
        self.place(ov, img, 0.5, self.v(0.52, 0.5), tilt=0.3 * (1 - p) - 0.04, scale=self.v(0.94, 0.66) + 0.06 * p)
        pa = ease((t - 3.2) / 0.3)
        self.glow(ov, 0.5, self.v(0.87, 0.72), 520 * u, 90 * u, MINT, 0.3 * pa)
        self.pill(d, 0.5, self.v(0.87, 0.72), "Claude Code  ·  Codex  ·  any MCP agent", pa, MINT, self.v(36, 34))
        return {"zoom": 1.0 + 0.01 * t, "push": 1.0 + 0.016 * t}

    def s_trust(self, t, fld, d, ov):
        words = ["Text only.", "Stays on your Mac.", "Open source. Free."] if not self.vertical else \
            ["Text only.", "Stays on\nyour Mac.", "Open source.\nFree."]
        i = min(2, int(t / 1.0))
        lt = t - i
        f = self.flow(t + 30)
        r = np.hypot((self.gx - 0.5) * self.gw / self.gh, self.gy - 0.5)
        # One motif across the three beats: a ring of words that gathers in, then opens out.
        radius = (0.2, 0.3, 0.42)[i] + 0.025 * lt
        ring = np.clip(1 - np.abs(r - radius) / 0.05, 0, 1)
        inten = 0.04 + (0.25 + 0.85 * f ** 1.5) * ring
        fld += self.field(inten, MINT, scroll=700 + t * 10)
        p = back_out(lt / 0.3)
        self.type(d, (0.5, 0.5), words[i], self.v(136, 112) * (0.94 + 0.06 * p), SERIF)
        return {"flash": 0.2 * max(0.0, 1 - lt / 0.1), "push": 1.0 + 0.02 * lt}

    def s_end(self, t, fld, d, ov):
        f = self.flow(t + 40, 0.5)
        fld += self.field((0.03 + 0.1 * f ** 2) * ease(t / 0.6), DIM, scroll=800 + t * 2)
        p = back_out(t / 0.5)
        self.type(d, (0.5, 0.4), "Taset Neo", self.v(150, 160) * (0.95 + 0.05 * p), SERIF, alpha=ease(t / 0.2))
        w = 0.08 * expo_out((t - 0.3) / 0.6)
        y = self.v(0.5, 0.46) * self.H
        d.line((self.W * (0.5 - w), y, self.W * (0.5 + w), y), fill=MINT + (255,), width=4)
        self.type(d, (0.5, self.v(0.58, 0.53)), self.v("Your agents finally know what you did yesterday.",
                                                      "Your agents finally know\nwhat you did yesterday."), self.v(50, 58), SANS,
                  alpha=ease((t - 0.5) / 0.4))
        self.type(d, (0.5, self.v(0.71, 0.63)), REPO, self.v(48, 42), MONO, MINT, alpha=ease((t - 0.8) / 0.4))
        self.type(d, (0.5, self.v(0.79, 0.68)), self.v("Free download for Mac  ·  Open source",
                                                      "Free download for Mac\nOpen source"), self.v(36, 44), SANS,
                  (212, 212, 216),
                  alpha=ease((t - 1.3) / 0.4))
        return {"push": 1.0 + 0.008 * t}


CARDS = {
    "mail": ("Mail — Re: Globex export timeout", [
        ("h", "Re: Globex export timeout"), ("m", "Maya Chen · Tue 14:32"),
        ("b", "Batch rows in 500s and ship Friday."), ("b", "I'll watch the retries overnight.")]),
    "chat": ("#billing", [
        ("b", "Priya: standup moved to 11"), ("b", "Sam: migration blocked on review"),
        ("a", "You: I'll take the retry logic"), ("m", "3 replies")]),
    "pr": ("Pull request #412 · Batch export rows", [
        ("h", "Batch export rows"), ("c", "+ for chunk in batched(rows, 500):"), ("c", "+     write(chunk)"),
        ("e", "1 check failed · test_export_timeout")]),
    "term": ("Terminal — billing", [
        ("c", "$ pytest -q tests/test_export.py"), ("e", "ERR_EXPORT_TIMEOUT at 14:32 (job 8812)"),
        ("c", "1 failed, 211 passed in 9.8s"), ("g", "$ git commit -m \"Batch export rows\"")]),
    "doc": ("Notes — Product sync", [
        ("h", "Product sync"), ("b", "Customers want weekly digests."),
        ("a", "Decision: weekly, starting next sprint."), ("m", "Owner: you")]),
    "cal": ("Calendar — Wednesday", [
        ("h", "Wednesday"), ("b", "10:05  Standup"), ("b", "11:00  Design review (moved)"),
        ("b", "16:00  Coffee chat")]),
    "terminal": ("claude — ~/billing", []),
}


# ---------- score ----------

def lowpass(x, fc, order=2):
    """Gentle low-pass in the frequency domain (whole-signal, so no filter state to manage)."""
    X = np.fft.rfft(x, axis=0)
    f = np.fft.rfftfreq(x.shape[0], 1 / SR)
    g = 1 / np.sqrt(1 + (f / fc) ** (2 * order))
    return np.fft.irfft(X * (g[:, None] if x.ndim == 2 else g), n=x.shape[0], axis=0).astype(np.float32)


def bandnoise(rng, m, lo, hi):
    x = rng.normal(0, 1, m)
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(m, 1 / SR)
    X[(f < lo) | (f > hi)] = 0
    y = np.fft.irfft(X, n=m)
    return (y / (np.abs(y).max() + 1e-9)).astype(np.float32)


def score():
    n = int(TOTAL * SR)
    t = np.arange(n) / SR
    drums = np.zeros((n, 2), np.float32)
    music = np.zeros((n, 2), np.float32)
    fx = np.zeros((n, 2), np.float32)
    rng = np.random.default_rng(3)
    kicks = []

    def add(bus, sig, at, gain=1.0, pan=0.0):
        a = int(at * SR)
        if a >= n or a < 0:
            return
        sig = sig[: n - a] * gain
        bus[a:a + len(sig), 0] += sig * (1 - pan) * 0.7
        bus[a:a + len(sig), 1] += sig * (1 + pan) * 0.7

    def kick(at, gain=1.0):
        kicks.append((at, gain))
        d = np.arange(int(0.5 * SR)) / SR
        f = 48 + 120 * np.exp(-d * 30)
        body = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-d * 6.5)
        click = rng.normal(0, 1, len(d)) * np.exp(-d * 400) * 0.25
        add(drums, (np.tanh((body + click) * 1.6)).astype(np.float32), at, gain)

    def hat(at, gain=1.0, length=0.05, pan=0.0):
        m = int(length * SR)
        x = bandnoise(rng, m, 6000, 14000)
        add(drums, x * np.exp(-np.arange(m) / (0.01 * SR)), at, gain, pan)

    def shaker(at, gain=1.0, pan=0.0):
        m = int(0.09 * SR)
        x = bandnoise(rng, m, 3500, 9000)
        env = np.sin(np.linspace(0, np.pi, m)) ** 2
        add(drums, x * env, at, gain, pan)

    def pad(freq, at, dur, gain, attack=0.3, release=0.8, bright=0.25):
        m = int((dur + release) * SR)
        d = np.arange(m) / SR
        env = np.clip(d / attack, 0, 1) * np.where(d < dur, 1.0, np.exp(-(d - dur) / (release / 4)))
        w = np.zeros(m)
        for det, g in ((-0.006, 0.5), (0.0, 1.0), (0.007, 0.5)):  # detuned voices = width and warmth
            ff = freq * (1 + det)
            w += g * (np.sin(2 * np.pi * ff * d) + bright * np.sin(4 * np.pi * ff * d)
                      + bright * 0.4 * np.sin(6 * np.pi * ff * d))
        sig = (w * env / 2).astype(np.float32)
        a = int(at * SR)
        if a >= n:
            return
        sig = sig[: n - a] * gain
        music[a:a + len(sig), 0] += sig * (0.6 + 0.4 * np.sin(d[: len(sig)] * 0.7))
        music[a:a + len(sig), 1] += sig * (0.6 + 0.4 * np.cos(d[: len(sig)] * 0.7))

    def bell(freq, at, gain, pan=0.0, decay=1.2):
        m = int(decay * SR)
        d = np.arange(m) / SR
        w = np.sin(2 * np.pi * freq * d) + 0.35 * np.sin(2 * np.pi * freq * 2.76 * d) * np.exp(-d * 6)
        add(music, (w * np.exp(-d * 4 / decay) * np.clip(d / 0.003, 0, 1)).astype(np.float32), at, gain, pan)

    def sub(freq, at, dur, gain):
        m = int(dur * SR)
        d = np.arange(m) / SR
        add(music, (np.sin(2 * np.pi * freq * d) * np.exp(-d * 2.2 / dur) * np.clip(d / 0.01, 0, 1))
            .astype(np.float32), at, gain)

    def whoosh(at, gain=1.0, length=0.22, pan=0.0):
        m = int(length * SR)
        x = bandnoise(rng, m, 400, 5000)
        env = np.clip(np.arange(m) / (m * 0.75), 0, 1) ** 2 * np.clip((m - np.arange(m)) / (m * 0.25), 0, 1)
        add(fx, x * env, at - length * 0.75, gain, pan)

    def key(at, gain):
        m = int(0.035 * SR)
        x = rng.normal(0, 1, m)
        k = int(rng.integers(14, 34))
        x = np.convolve(x, np.ones(k) / k, "same") * 3
        body = np.sin(2 * np.pi * rng.uniform(120, 260) * np.arange(m) / SR) * rng.uniform(0.2, 0.6)
        env = np.exp(-np.arange(m) / (rng.uniform(0.003, 0.007) * SR))
        add(fx, ((x + body) * env).astype(np.float32), at, gain, rng.uniform(-0.25, 0.25))

    def hz(m):
        return 440 * 2 ** ((m - 69) / 12)

    s = start_of
    # Hook: one low hit, a quiet pad, then a muted "no" thud when Claude admits it has nothing.
    kick(0.0, 0.9)
    for m in (50, 57, 62, 64):
        pad(hz(m), 0.0, s("montage") - 0.2, 0.05, attack=0.6)
    sub(hz(31), 1.0, 0.5, 0.35)
    bell(hz(63), 1.0, 0.035, decay=0.6)
    # Montage: four on the floor, shaker on the offbeat, a whoosh into every window.
    for b in range(int(s("montage") / BEAT), int(s("reveal") / BEAT)):
        kick(b * BEAT, 0.85)
        shaker(b * BEAT + BEAT / 2, 0.16, 0.25)
        hat(b * BEAT + BEAT * 0.75, 0.05, pan=-0.3)
    for b in range(6):
        whoosh(s("montage") + b * BEAT, 0.08, pan=(-0.4 if b % 2 == 0 else 0.4))
        bell(hz(74 + (0, 2, 4, 7, 9, 7)[b]), s("montage") + b * BEAT, 0.035, -0.2, 0.5)
    for m in (47, 54, 62, 66):
        pad(hz(m), s("montage"), s("keep") - s("montage"), 0.04, attack=0.05)
    # Riser into the reveal.
    m = int((s("reveal") - s("keep")) * SR)
    ramp = np.linspace(0, 1, m) ** 2.5
    rise = bandnoise(rng, m, 1500, 12000) * ramp * 0.28
    add(fx, rise, s("keep"))
    for i, mm in enumerate((62, 66, 69, 73, 74, 78, 81, 85)):
        bell(hz(mm), s("keep") + 0.5 + i * BEAT / 2.5, 0.025 + 0.004 * i, decay=0.4)
    # Drop: a deep hit, an air burst and a wide open chord.
    kick(s("reveal"), 1.5)
    sub(hz(26), s("reveal"), 1.6, 0.65)
    air = bandnoise(rng, int(0.6 * SR), 3000, 16000)
    add(fx, air * np.exp(-np.arange(len(air)) / (0.12 * SR)), s("reveal"), 0.25)
    for mm in (38, 50, 57, 62, 66, 69, 73):
        pad(hz(mm), s("reveal"), s("ask") - s("reveal"), 0.055, attack=0.02, release=1.0, bright=0.3)
    for mm, dt in ((81, 0.0), (86, 0.25), (90, 0.5)):
        bell(hz(mm), s("reveal") + dt, 0.05, 0.15)
    # Groove under ask and agents.
    g0, g1 = s("ask"), s("trust")
    for b in range(int(g0 / BEAT), int(g1 / BEAT)):
        if b % 2 == 0:
            kick(b * BEAT, 0.75)
        shaker(b * BEAT + BEAT / 2 + 0.012, 0.1, -0.25)
        hat(b * BEAT, 0.03, 0.03, 0.3)
    progression = [(g0, (47, 54, 62, 66)), (g0 + 2.0, (43, 50, 59, 62)), (s("agents"), (50, 57, 62, 66)),
                   (s("agents") + 2.5, (45, 52, 61, 64))]
    for k, (start, chord) in enumerate(progression):
        end = progression[k + 1][0] if k + 1 < len(progression) else g1
        for mm in chord:
            pad(hz(mm), start, end - start, 0.045, attack=0.25, release=0.5)
        sub(hz(chord[0] - 12), start, end - start, 0.18)
    # Bassline: a soft eighth-note pulse on the chord roots, ducked by the kick.
    def bass(freq, at, gain):
        m = int(0.24 * SR)
        d = np.arange(m) / SR
        w = np.sin(2 * np.pi * freq * d) + 0.3 * np.sin(4 * np.pi * freq * d)
        add(music, (w * np.exp(-d * 9) * np.clip(d / 0.006, 0, 1)).astype(np.float32), at, gain)
    roots = [(s("montage"), s("keep"), 35)] + [(st, (progression[k + 1][0] if k + 1 < len(progression) else g1),
                                                 ch[0] - 12) for k, (st, ch) in enumerate(progression)]
    for st, en, root in roots:
        b0 = st
        i = 0
        while b0 < en - 1e-6:
            bass(hz(root + (12 if i % 4 == 3 else 0)), b0 + BEAT / 2 * 0 , 0.16 if i % 2 else 0.1)
            b0 += BEAT / 2
            i += 1
    # Answers: bells.
    for at, mm in ((s("ask") + 2.95, 81), (s("ask") + 3.1, 88), (s("agents") + 1.85, 83), (s("agents") + 2.0, 90)):
        bell(hz(mm), at, 0.06, 0.2)
    for k in range(4):
        whoosh(s("ask") + 2.6 + k * 0.04 + 0.4, 0.03, 0.4)
    # Soft keys, uneven like a person.
    for start, count, cps in ((s("ask") + 0.2, 43, 32), (s("agents") + 0.2, 47, 48)):
        tt = start
        for i in range(count):
            key(tt, 0.06 * rng.uniform(0.5, 1.0))
            tt += (1 / cps) * rng.uniform(0.6, 1.5)
    # Trust: three hits.
    for i in range(3):
        kick(s("trust") + i, 1.0)
        whoosh(s("trust") + i, 0.06)
        bell(hz((62, 66, 69)[i]), s("trust") + i, 0.05, decay=0.8)
        sub(hz((38, 42, 45)[i]), s("trust") + i, 0.9, 0.3)
    # End: open chord and a last bell.
    kick(s("end"), 1.1)
    for mm in (43, 50, 57, 62, 66, 71):
        pad(hz(mm), s("end"), 3.0, 0.055, attack=0.05, release=1.6)
    bell(hz(86), s("end") + 0.3, 0.05, decay=2.0)
    # Side-chain: the music ducks under every kick, so the track breathes.
    duck = np.ones(n, np.float32)
    for at, g in kicks:
        a = int(at * SR)
        m2 = min(n - a, int(0.4 * SR))
        if m2 > 0:
            duck[a:a + m2] = np.minimum(duck[a:a + m2], 1 - 0.55 * min(1, g) * np.exp(-np.arange(m2) / (0.09 * SR)))
    music = lowpass(music, 5500) * duck[:, None]
    fx = lowpass(fx, 9000)
    out = drums * 0.95 + music + fx
    room = np.zeros_like(out)
    for delay, g in ((0.031, 0.25), (0.067, 0.18), (0.113, 0.12), (0.19, 0.08), (0.29, 0.05)):
        dsm = int(delay * SR)
        room[dsm:] += out[:-dsm][:, ::-1] * g
    out = out + lowpass(room, 3500)
    out = np.tanh(out * 1.5)
    out *= np.clip((TOTAL - t) / 0.8, 0, 1)[:, None]
    return out / max(1e-6, np.abs(out).max()) * 0.89


def write_wav(path, audio):
    data = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(data.tobytes())


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--out", default="taset-launch.mp4")
    p.add_argument("--frame", type=float)
    p.add_argument("--png")
    p.add_argument("--sheet")
    p.add_argument("--vertical", action="store_true")
    args = p.parse_args()
    film = Film(args.vertical)
    if args.frame is not None:
        Image.fromarray(film.frame(args.frame)).save(args.png or "still.png")
        return
    if args.sheet:
        times = [2.6, 3.7, 4.8, 6.4, 9.2, 13.6, 14.9, 16.5, 19.8, 23.0, 24.6, 27.5]
        cols = 3
        tw, th = film.W // 3, film.H // 3
        sheet = Image.new("RGB", (tw * cols, th * math.ceil(len(times) / cols)))
        for i, tt in enumerate(times):
            sheet.paste(Image.fromarray(film.frame(tt)).resize((tw, th)), ((i % cols) * tw, (i // cols) * th))
        sheet.save(args.sheet)
        return
    import imageio_ffmpeg
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    out = Path(args.out)
    wav = out.with_suffix(".wav")
    write_wav(wav, score())
    cmd = [ff, "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{film.W}x{film.H}", "-r",
           str(FPS), "-i", "-", "-i", str(wav), "-c:v", "libx264", "-preset", "slow", "-crf", "20",
           "-tune", "film", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-shortest",
           "-movflags", "+faststart", str(out)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    frames = int(TOTAL * FPS)
    for i in range(frames):
        proc.stdin.write(film.frame(i / FPS).tobytes())
        if i % 60 == 0:
            print(f"{i}/{frames}", file=sys.stderr, flush=True)
    proc.stdin.close()
    proc.wait()
    wav.unlink()
    print(out)


if __name__ == "__main__":
    main()
