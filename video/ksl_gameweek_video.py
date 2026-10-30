#!/usr/bin/env python3
"""
K SOUTH LEAGUE - Gameweek motion-graphics video generator (no voice-over)
=========================================================================
Makes a 1080x1920 (9:16) fixture-reveal video in the K South League look, built around a
library of broadcast-style transitions:

    doors     stadium doors slide apart                 crest     portal zoom THROUGH the club crest
    skyline   Embakasi skyline rises and sweeps the frame   slats    tri-colour diagonal shutters
    whip      whip-pan with motion blur + RGB split     tiles     mosaic of squares flipping in
    iris      circular iris (ball-wipe)                 flash     floodlight flash with anamorphic streak
    glitch    scoreboard-glitch cut

SETUP        pip install numpy scipy pillow       (ffmpeg on PATH; fonts download automatically)
RUN          python ksl_gameweek_video.py                     -> gameweek-2.mp4
             python ksl_gameweek_video.py --music track.mp3   use your own music instead of the built-in bed
             python ksl_gameweek_video.py --no-audio
             python ksl_gameweek_video.py --stills 2,8,14     save PNGs at those seconds (fast look check)
             python ksl_gameweek_video.py --range 9,18        render only that slice (fast transition check)
             python ksl_gameweek_video.py --demo              reel that shows every transition back to back

NEXT GAMEWEEK  edit the CONFIG block only: GAMEWEEK, DATE_SHORT, FIXTURES, TEAMS (pos/pts/gd/last).
"""
import argparse
import math
import random
import subprocess
import sys
import urllib.request
import wave
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageFilter
from scipy import signal

ROOT = Path(__file__).resolve().parent
W, H, FPS = 1080, 1920, 30
SR = 48000

# ============================================================================
# CONFIG - edit this block each gameweek
# ============================================================================
GAMEWEEK = 3
DATE_SHORT = "SUN 1 NOV 2026"
SITE = "K-SOUTH-LEAGUE.VERCEL.APP"

# ko = kick-off text such as "3:00 PM" (or None to leave it out)
FIXTURES = [dict(home="civo", away="second", ko=None),
            dict(home="sharp", away="mandem", ko=None),
            dict(home="elland", away="baraka", ko=None)]

# table position / points / goal difference / last result after the previous gameweek
TEAMS = {
    "mandem": dict(name="MANDEM FC", short="MDM", logo="mandem", tint=(255, 205, 70), pos=1, pts=6, gd=+6, last=("W", "4-1", "BARAKA")),
    "baraka": dict(name="BARAKA", short="BRK", logo="baraka", tint=(255, 140, 40), pos=6, pts=0, gd=-6, last=("L", "4-1", "MANDEM FC")),
    "elland": dict(name="ELLAND", short="ELD", logo="elland", tint=(235, 40, 50), pos=3, pts=3, gd=0, last=("L", "0-1", "CIVO FC")),
    "civo": dict(name="CIVO FC", short="CVO", logo="civo", tint=(255, 200, 60), pos=2, pts=6, gd=+4, last=("W", "0-1", "ELLAND")),
    "sharp": dict(name="SHARP BOYS", short="SBS", logo="sharpboys", tint=(165, 175, 255), pos=5, pts=0, gd=-2, last=("L", "1-2", "2ND AVENUE")),
    "second": dict(name="2ND AVENUE", short="2NA", logo="second_ave", tint=(126, 209, 252), pos=4, pts=3, gd=-2, last=("W", "1-2", "SHARP BOYS")),
}

# Which transition plays AFTER each scene, and for how long (seconds)
PLAN = [  # (scene, scene duration, transition out, transition duration)
    ("open", 3.8, "doors", 0.95),
    ("title", 4.2, "crest", 1.15),
    ("fixture0", 5.6, "skyline", 1.05),
    ("fixture1", 5.6, "whip", 0.80),
    ("fixture2", 5.6, "slats", 0.95),
    ("summary", 4.8, "tiles", 0.95),
    ("outro", 4.2, None, 0.0),
]

# Brand colours (sampled from the website / Gameweek 1 video)
NAVY_TOP, NAVY_MID, NAVY_BOT = (24, 41, 104), (17, 29, 80), (9, 16, 53)
ORANGE, SKY, GOLD = (254, 88, 31), (126, 209, 252), (255, 200, 40)
WHITE, MUTED, INK = (255, 255, 255), (160, 172, 214), (10, 18, 58)

# ============================================================================
# Assets
# ============================================================================
FONT_DIR, LOGO_DIR, WORK = ROOT / "assets/fonts", ROOT / "assets/logos", ROOT / "work"
FACES = {"bebas": "BebasNeue-Regular.ttf", "anton": "Anton-Regular.ttf"}
DOWNLOADS = {
    FONT_DIR / "BebasNeue-Regular.ttf": "https://raw.githubusercontent.com/google/fonts/main/ofl/bebasneue/BebasNeue-Regular.ttf",
    FONT_DIR / "Anton-Regular.ttf": "https://raw.githubusercontent.com/google/fonts/main/ofl/anton/Anton-Regular.ttf",
}


def ensure_assets():
    for p in (FONT_DIR, LOGO_DIR, WORK):
        p.mkdir(parents=True, exist_ok=True)
    for path, url in DOWNLOADS.items():
        if not path.exists():
            print(f"downloading {path.name} ...")
            urllib.request.urlretrieve(url, path)
    missing = [t["logo"] for t in TEAMS.values() if not (LOGO_DIR / f"{t['logo']}.png").exists()]
    if missing or not (LOGO_DIR / "crest.png").exists():
        sys.exit(f"Missing logo PNGs in {LOGO_DIR}: {missing or ['crest']}")


# ============================================================================
# Easing + sprite helpers
# ============================================================================
def clamp(x, a=0.0, b=1.0):
    return max(a, min(b, x))


def lerp(a, b, t):
    return a + (b - a) * t


def prog(t, t0, dur):
    return clamp((t - t0) / dur)


def ease_out(t):
    t = clamp(t)
    return 1 - (1 - t) ** 3


def ease_in(t):
    t = clamp(t)
    return t ** 3


def ease_back(t, s=1.9):
    t = clamp(t)
    return 1 + (s + 1) * (t - 1) ** 3 + s * (t - 1) ** 2


def ease_inout(t):
    t = clamp(t)
    return t * t * (3 - 2 * t)


def kf(t, pts):
    """Piecewise-linear keyframes [(t, v), ...]."""
    if t <= pts[0][0]:
        return pts[0][1]
    for (t0, v0), (t1, v1) in zip(pts, pts[1:]):
        if t <= t1:
            return lerp(v0, v1, (t - t0) / (t1 - t0))
    return pts[-1][1]


@lru_cache(None)
def font(face, size):
    return ImageFont.truetype(str(FONT_DIR / FACES[face]), size)


@lru_cache(maxsize=4096)
def txt(s, size, fill=WHITE, face="bebas", sp=0, stroke=0, stroke_fill=None, shadow=0):
    """Text sprite cropped to its ink box, so 'mm' anchoring centres what you see."""
    f = font(face, size)
    widths = [f.getlength(c) for c in s]
    tw = int(sum(widths) + sp * (len(s) - 1)) if sp else int(f.getlength(s))
    asc, desc = f.getmetrics()
    pad = stroke + shadow * 2 + 10
    w, h = tw + pad * 2, asc + desc + pad * 2

    def paint(d, dx, dy, col, sw=0, sc=None):
        if sp:
            x = pad + dx
            for c, cw in zip(s, widths):
                d.text((x, pad + dy), c, font=f, fill=col, stroke_width=sw, stroke_fill=sc)
                x += cw + sp
        else:
            d.text((pad + dx, pad + dy), s, font=f, fill=col, stroke_width=sw, stroke_fill=sc)

    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    if shadow:
        layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        paint(ImageDraw.Draw(layer), 0, shadow, (0, 0, 0, 170), stroke, (0, 0, 0, 170))
        im.alpha_composite(layer.filter(ImageFilter.GaussianBlur(shadow * 0.8)))
    paint(ImageDraw.Draw(im), 0, 0, tuple(fill) + (255,), stroke, (tuple(stroke_fill) + (255,)) if stroke_fill else None)
    return im.crop(im.getbbox())


def fit(s, max_w, size, **kw):
    while size > 20:
        spr = txt(s, size, **kw)
        if spr.width <= max_w:
            return spr
        size -= 4
    return txt(s, 20, **kw)


@lru_cache(maxsize=256)
def rrect(w, h, r, fill, border=None, bw=0):
    k = 3
    im = Image.new("RGBA", (w * k, h * k), (0, 0, 0, 0))
    ImageDraw.Draw(im).rounded_rectangle((0, 0, w * k - 1, h * k - 1), radius=r * k, fill=fill, outline=border, width=bw * k)
    return im.resize((w, h), Image.LANCZOS)


@lru_cache(maxsize=64)
def pill(label, size=56, fill=ORANGE, ink=INK, padx=46, pady=20, sp=2):
    t = txt(label, size, ink, sp=sp)
    p = rrect(t.width + padx * 2, t.height + pady * 2, (t.height + pady * 2) // 2, fill).copy()
    p.alpha_composite(t, (padx, pady))
    return p


@lru_cache(maxsize=64)
def skew_badge(label, w=250, h=150, skew=34, fill=ORANGE, ink=INK, size=112):
    k = 3
    im = Image.new("RGBA", (w * k, h * k), (0, 0, 0, 0))
    ImageDraw.Draw(im).polygon([(skew * k, 0), (w * k, 0), ((w - skew) * k, h * k), (0, h * k)], fill=tuple(fill) + (255,))
    im = im.resize((w, h), Image.LANCZOS)
    t = txt(label, size, ink, face="anton")
    im.alpha_composite(t, ((w - t.width) // 2, (h - t.height) // 2))
    return im


@lru_cache(maxsize=64)
def logo(name, size):
    im = Image.open(LOGO_DIR / f"{name}.png").convert("RGBA")
    s = size / max(im.size)
    return im.resize((max(1, int(im.width * s)), max(1, int(im.height * s))), Image.LANCZOS)


@lru_cache(maxsize=32)
def glow(color, size):
    yy, xx = np.mgrid[0:size, 0:size]
    r = np.hypot(xx - size / 2, yy - size / 2) / (size / 2)
    a = (np.clip(1 - r, 0, 1) ** 2.2 * 255).astype(np.uint8)
    im = Image.new("RGBA", (size, size), tuple(color) + (255,))
    im.putalpha(Image.fromarray(a))
    return im


@lru_cache(maxsize=16)
def ring(size, color=WHITE, width=10):
    k = 2
    im = Image.new("RGBA", (size * k, size * k), (0, 0, 0, 0))
    ImageDraw.Draw(im).ellipse((width, width, size * k - width, size * k - width), outline=tuple(color) + (255,), width=width)
    return im.resize((size, size), Image.LANCZOS)


def put(base, spr, x, y, anchor="mm", scale=1.0, alpha=1.0):
    if alpha <= 0.004 or scale <= 0.01:
        return
    w, h = spr.size
    if abs(scale - 1) > 1e-3:
        spr = spr.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.BILINEAR)
        w, h = spr.size
    px = int(x - w * {"l": 0, "m": .5, "r": 1}[anchor[0]])
    py = int(y - h * {"t": 0, "m": .5, "b": 1}[anchor[1]])
    mask = spr.getchannel("A")
    if alpha < 0.999:
        mask = mask.point(lambda v: int(v * alpha))
    base.paste(spr, (px, py), mask)


def reveal(base, spr, x, y, p, anchor="lm"):
    """Wipe a sprite in left-to-right."""
    if p <= 0.001:
        return
    put(base, spr.crop((0, 0, max(1, int(spr.width * clamp(p))), spr.height)), x, y, anchor)


def line_reveal(base, spr, x, y, p, anchor="mm", alpha=1.0):
    """Broadcast-style: text slides up out of an invisible mask line."""
    if p <= 0.001:
        return
    off = int((1 - ease_out(p)) * spr.height * 1.15)
    tmp = Image.new("RGBA", spr.size, (0, 0, 0, 0))
    tmp.paste(spr, (0, off))
    put(base, tmp, x, y, anchor, alpha=alpha)


def zoomed(img, s, dx=0.0, dy=0.0, cx=W / 2, cy=H / 2):
    """Scale about (cx, cy) and translate; output stays W x H."""
    return img.transform((W, H), Image.AFFINE,
                         (1 / s, 0, cx - (cx + dx) / s, 0, 1 / s, cy - (cy + dy) / s), Image.BILINEAR)


# ============================================================================
# Identity: the Embakasi skyline (towers, flyover, power pole, houses - straight from the crest)
# ============================================================================
SK_H = 560
FAR_COL, NEAR_COL = (20, 34, 90), (6, 11, 38)
WINDOWS = []   # (x, y) of lit windows in the near layer, flickered in bg_frame


def make_skyline():
    rnd = random.Random(21)
    far = Image.new("RGBA", (W, SK_H), (0, 0, 0, 0))
    near = Image.new("RGBA", (W, SK_H), (0, 0, 0, 0))
    df, dn = ImageDraw.Draw(far), ImageDraw.Draw(near)
    base = SK_H
    x = -20
    while x < W:                                     # far layer: dense mid-rise
        w, h = rnd.randint(50, 110), rnd.randint(130, 330)
        df.rectangle((x, base - h, x + w, base), fill=FAR_COL + (255,))
        x += w + rnd.randint(-8, 6)
    for (x, w, h) in [(30, 96, 330), (140, 84, 270), (236, 118, 430), (368, 82, 300)]:   # towers
        dn.rectangle((x, base - h, x + w, base), fill=NEAR_COL + (255,))
        dn.rectangle((x + 12, base - h - 26, x + w - 12, base - h), fill=NEAR_COL + (255,))
        dn.line((x + w // 2, base - h - 26, x + w // 2, base - h - 90), fill=NEAR_COL + (255,), width=4)
        for wy in range(base - h + 24, base - 30, 46):
            for wx in range(x + 14, x + w - 20, 28):
                if rnd.random() < 0.30:
                    WINDOWS.append((wx, wy + (H - SK_H)))
    dn.rectangle((440, base - 150, 820, base - 126), fill=NEAR_COL + (255,))             # flyover deck
    dn.rectangle((440, base - 172, 820, base - 164), fill=NEAR_COL + (255,))
    for px in range(462, 820, 76):
        dn.rectangle((px, base - 126, px + 18, base), fill=NEAR_COL + (255,))
    for hx in range(430, 830, 14):
        dn.line((hx, base - 164, hx, base - 150), fill=NEAR_COL + (255,), width=2)
    x = 800
    while x < W:                                                                          # houses
        w, h = rnd.randint(70, 110), rnd.randint(70, 120)
        dn.rectangle((x, base - h, x + w, base), fill=NEAR_COL + (255,))
        dn.polygon([(x - 6, base - h), (x + w + 6, base - h), (x + w // 2, base - h - 38)], fill=NEAR_COL + (255,))
        x += w + rnd.randint(4, 16)
    px = 905                                                                              # power pole + cables
    dn.rectangle((px, base - 400, px + 9, base), fill=NEAR_COL + (255,))
    dn.rectangle((px - 52, base - 382, px + 61, base - 370), fill=NEAR_COL + (255,))
    for y0, sag in ((base - 376, 40), (base - 346, 54)):
        for side, xe in ((-1, -10), (1, W + 10)):
            pts = [(px + 4 + (xe - px - 4) * i / 40, y0 + sag * math.sin(math.pi * i / 40)) for i in range(41)]
            dn.line(pts, fill=NEAR_COL + (255,), width=3)
    return far, near


@lru_cache(None)
def skyline_layers():
    return make_skyline()


def build_bg():
    y = np.linspace(0, 1, H)[:, None, None]
    top, mid, bot = (np.array(c, float)[None, None, :] for c in (NAVY_TOP, NAVY_MID, NAVY_BOT))
    col = np.where(y < .5, top + (mid - top) * (y / .5), mid + (bot - mid) * ((y - .5) / .5))
    col = np.repeat(col, W, axis=1)
    yy, xx = np.mgrid[0:H, 0:W]
    r = np.hypot((xx - W / 2) / (W / 2), (yy - H * .42) / (H * .6))
    col = col * (1.12 - 0.42 * np.clip(r, 0, 1.3) ** 2)[..., None]
    bg = Image.fromarray(np.clip(col, 0, 255).astype(np.uint8)).convert("RGBA")

    stripes = Image.new("RGBA", (W, H), (0, 0, 0, 0))                       # mown-grass bands
    ds = ImageDraw.Draw(stripes)
    for i, y0 in enumerate(range(0, H, 140)):
        if i % 2 == 0:
            ds.rectangle((0, y0, W, y0 + 140), fill=(255, 255, 255, 7))
    bg.alpha_composite(stripes)

    lines = Image.new("RGBA", (W, H), (0, 0, 0, 0))                          # pitch markings
    d = ImageDraw.Draw(lines)
    lc = (255, 255, 255, 30)
    d.rectangle((200, -12, 881, 250), outline=lc, width=6)
    d.rectangle((200, 1670, 881, H + 12), outline=lc, width=6)
    d.line((0, 960, W, 960), fill=lc, width=6)
    d.ellipse((540 - 280, 960 - 280, 540 + 280, 960 + 280), outline=lc, width=6)
    d.ellipse((530, 950, 550, 970), fill=lc)
    bg.alpha_composite(lines)

    bg.alpha_composite(glow(ORANGE, 1500), (W // 2 - 750, H - 600))          # dusk glow behind the skyline
    far, near = skyline_layers()
    bg.alpha_composite(far, (0, H - SK_H))
    bg.alpha_composite(near, (0, H - SK_H))
    bg = bg.convert("RGB")
    for (wx, wy) in WINDOWS:                                                 # lit windows
        ImageDraw.Draw(bg).rectangle((wx, wy, wx + 8, wy + 13), fill=(255, 196, 110))
    put(bg, txt("EMBAKASI WEST  ·  EST. 2024", 38, MUTED, sp=2), 540, 1858, alpha=.9)
    return bg


@lru_cache(None)
def beam(angle):
    length, spread = 1500, 330
    yy, xx = np.mgrid[0:length, 0:2 * spread + 1]
    half = lerp(16, spread, 1) * (yy / length) + 16
    a = np.clip(1 - np.abs(xx - spread) / half, 0, 1) ** 1.5 * (1 - yy / length) ** 1.1
    wedge = Image.fromarray((a * 255).astype(np.uint8))
    can = Image.new("L", (2 * length, 2 * length), 0)
    can.paste(wedge, (length - spread, length))
    rot = can.rotate(angle, resample=Image.BILINEAR)
    bb = rot.getbbox()
    crop = rot.crop(bb)
    rgba = Image.new("RGBA", crop.size, (255, 240, 212, 255))
    rgba.putalpha(crop.point(lambda v: int(v * 0.42)))
    return rgba, (length - bb[0], length - bb[1])


random.seed(7)
PARTS = [dict(x=random.uniform(0, W), y=random.uniform(0, H + 200), v=random.uniform(28, 100),
              a=random.uniform(15, 60), f=random.uniform(.3, 1.2), ph=random.uniform(0, 6.28),
              s=random.choice([8, 12, 18]), c=random.choice([ORANGE, ORANGE, SKY, WHITE])) for _ in range(40)]

BG = None


def bg_frame(T, lights=1.0):
    base = BG.copy()
    flick = lambda i: 0.55 + 0.45 * math.sin(T * (1.7 + i * .6) + i * 2.1)
    for i, (wx, wy) in enumerate(WINDOWS):                                   # a few windows breathe
        if i % 5 == 0:
            ImageDraw.Draw(base).rectangle((wx, wy, wx + 8, wy + 13), fill=(int(40 + 215 * flick(i) * lights), int(30 + 166 * flick(i) * lights), int(30 + 80 * flick(i) * lights)))
    for ang, (px, py) in ((24, (70, -30)), (-24, (1010, -30))):              # floodlight beams
        spr, piv = beam(ang)
        sway = 1 + .08 * math.sin(T * .8 + ang)
        put(base, spr, px - piv[0], py - piv[1], "lt", alpha=.55 * lights * sway)
    for p in PARTS:                                                           # embers / dust in the light
        y = (p["y"] - p["v"] * T) % (H + 200) - 100
        x = p["x"] + math.sin(T * p["f"] + p["ph"]) * p["a"]
        tw = .5 + .5 * math.sin(T * 2.2 + p["ph"])
        put(base, glow(p["c"], p["s"]), x, y, alpha=(.15 + .5 * tw) * lights)
    if lights < 0.999:
        base = Image.blend(Image.new("RGB", base.size, (2, 4, 14)), base, 0.12 + 0.88 * lights)
    return base


# ============================================================================
# Scenes
# ============================================================================
def header(base, t, t0=0.1):
    a = ease_out(prog(t, t0, 0.4))
    put(base, logo("crest", 150), 125, 135, alpha=a)
    line_reveal(base, txt("K SOUTH LEAGUE", 112), 235, 112, prog(t, t0, .5), "lm")
    line_reveal(base, txt(f"GAMEWEEK {GAMEWEEK}", 74, SKY, sp=2), 235, 190, prog(t, t0 + .1, .5), "lm")


def shock(base, t, t0, x, y, color=WHITE, maxscale=3.2):
    p = prog(t, t0, 0.8)
    if 0 < p < 1:
        put(base, ring(420, color, 12), x, y, scale=lerp(.4, maxscale, ease_out(p)), alpha=(1 - p) * .8)


def shake_xy(t, hits):
    dx = dy = 0.0
    for h, amp in hits:
        if t > h:
            e = amp * math.exp(-(t - h) * 9)
            dx += e * math.sin((t - h) * 58)
            dy += e * .7 * math.sin((t - h) * 71 + 1)
    return dx, dy


# ---- scene: open ----------------------------------------------------------
def lights_open(t):
    return kf(t, [(0, 0), (.30, 0), (.34, .75), (.42, .08), (.58, .9), (.66, .15), (.78, .1), (.9, 1.0)])


def draw_open(base, t, S, T):
    ig = 0.9
    fl = math.exp(-(t - ig) * 7) * .5 if t > ig else 0
    p = ease_out(prog(t, ig, 1.1))
    put(base, glow(ORANGE, 1100), 540, 800, scale=1 + .05 * math.sin(T * 3), alpha=.35 * p)
    put(base, logo("crest", 640), 540, lerp(1020, 800, p), scale=lerp(.82, 1, p), alpha=clamp(p * 2))
    shock(base, t, ig, 540, 800, ORANGE, 3.6)
    line_reveal(base, txt("K SOUTH LEAGUE", 168, WHITE, shadow=10), 540, 1260, prog(t, 1.55, .6))
    bw = int(640 * ease_out(prog(t, 1.9, .5)))
    if bw > 2:
        base.paste(ORANGE, (540 - bw // 2, 1352, 540 + bw // 2, 1360))
    line_reveal(base, txt("EMBAKASI WEST  ·  EST. 2024", 56, SKY, sp=8), 540, 1420, prog(t, 2.0, .6))
    line_reveal(base, txt("MATCHDAY", 60, MUTED, sp=22), 540, 1530, prog(t, 2.5, .6))
    if fl > 0.01:
        base.paste(Image.blend(base, Image.new("RGB", base.size, WHITE), fl))


# ---- scene: title ---------------------------------------------------------
def draw_title(base, t, S, T):
    line_reveal(base, txt("K SOUTH LEAGUE  ·  EMBAKASI WEST", 54, SKY, sp=1), 540, 100, prog(t, .1, .5))
    pb = ease_out(prog(t, .15, .7))                                           # orange diagonal band
    if pb > .01:
        xr = lerp(-200, W + 200, pb)
        ImageDraw.Draw(base).polygon([(-200, 1010), (xr, 940), (xr, 1500), (-200, 1570)], fill=ORANGE)
    line_reveal(base, txt("GAMEWEEK", 250, WHITE, sp=6, shadow=12), 540, 600, prog(t, .3, .7))
    num = txt(str(GAMEWEEK), 1000, WHITE, face="anton", shadow=26)            # sliced number slams in
    sh = txt(str(GAMEWEEK), 1000, INK, face="anton")
    n = 7
    sh_h = num.height / n
    for i in range(n):
        pi = ease_out(prog(t, .65 + .06 * i, .55))
        strip = num.crop((0, int(i * sh_h), num.width, int((i + 1) * sh_h) + 1))
        sx = (-1 if i % 2 == 0 else 1) * (1 - pi) * 900
        put(base, strip, 540 + sx, 1250 - num.height / 2 + sh_h * (i + .5), alpha=clamp(pi * 3))
    shock(base, t, 1.25, 540, 1250, WHITE, 3.8)
    spd = int(lerp(46, 8, ease_out(prog(t, 1.6, 1.0))))
    line_reveal(base, txt(DATE_SHORT, 104, SKY, sp=spd), 540, 1700, prog(t, 1.6, .6))
    for i, lab in enumerate((f"{len(FIXTURES):02d} FIXTURES", f"{len(FIXTURES) * 2:02d} TEAMS")):
        q = prog(t, 2.2 + .2 * i, .45)
        put(base, pill(lab, 50, ORANGE if i == 0 else SKY), 330 + i * 420, 1790, scale=ease_back(q), alpha=clamp(q * 3))


# ---- scene: fixture -------------------------------------------------------
T_SLAM, T_VS = 0.55, 0.9


@lru_cache(maxsize=16)
def tint_sprite(color, side):
    m = Image.new("L", (W, H), 0)
    poly = [(0, 0), (690, 0), (390, H), (0, H)] if side == "L" else [(690, 0), (W, 0), (W, H), (390, H)]
    ImageDraw.Draw(m).polygon(poly, fill=255)
    a = (np.asarray(m) * np.linspace(0.34, 0.07, H)[:, None]).astype(np.uint8)
    im = Image.new("RGBA", (W, H), tuple(color) + (255,))
    im.putalpha(Image.fromarray(a))
    return im


@lru_cache(None)
def divider():
    k = 2
    im = Image.new("RGBA", (W * k, H * k), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    for off, w, col in ((0, 18, ORANGE), (22, 6, WHITE), (-12, 4, SKY)):
        d.line([((690 + off) * k, -20 * k), ((390 + off) * k, (H + 20) * k)], fill=col + (255,), width=w * k)
    return im.resize((W, H), Image.LANCZOS)


def fixture_row_times():
    return [1.65 + 0.33 * i for i in range(4)]


def ordinal(n):
    return {1: "1ST", 2: "2ND", 3: "3RD"}.get(n, f"{n}TH")


@lru_cache(maxsize=32)
def result_sprite(res, score):
    chip = rrect(76, 76, 18, SKY if res == "W" else ORANGE).copy()
    letter = txt(res, 60, INK)
    chip.alpha_composite(letter, ((76 - letter.width) // 2, (76 - letter.height) // 2))
    s = txt(score, 84)
    im = Image.new("RGBA", (76 + 22 + s.width, 80), (0, 0, 0, 0))
    im.alpha_composite(chip, (0, 2))
    im.alpha_composite(s, (98, (80 - s.height) // 2))
    return im


def draw_fixture(base, t, S, T):
    fx = S["fixture"]
    ht, at = TEAMS[fx["home"]], TEAMS[fx["away"]]
    d = ImageDraw.Draw(base)
    pt = ease_out(prog(t, .05, .8))                                           # colour halves slide in
    put(base, tint_sprite(ht["tint"], "L"), 540 - (1 - pt) * W, 960, alpha=1)
    put(base, tint_sprite(at["tint"], "R"), 540 + (1 - pt) * W, 960, alpha=1)
    dv = ease_out(prog(t, .2, .6))
    if dv > .01:
        put(base, divider().crop((0, 0, W, int(H * dv))), 540, 960 - H / 2 + int(H * dv) / 2, "mm")
    gp = ease_out(prog(t, .2, .9))                                            # ghost short-codes
    put(base, txt(ht["short"], 430, WHITE, face="anton"), 30 - (1 - gp) * 300, 800, "lm", alpha=.07)
    put(base, txt(at["short"], 430, WHITE, face="anton"), 1050 + (1 - gp) * 300, 800, "rm", alpha=.07)

    header(base, t)
    pl = prog(t, .15, .5)
    put(base, pill(f"MATCH {S['idx'] + 1} OF {len(FIXTURES)}"), 540, 335, scale=ease_back(pl), alpha=clamp(pl * 4))

    cp = ease_out(prog(t, .1, T_SLAM + .1))                                   # crests slam in, scale-punch
    for team, tx, sx in ((ht, 255, -400), (at, 825, W + 400)):
        x = lerp(sx, tx, cp)
        sc = lerp(2.1, 1.0, ease_out(prog(t, .1, T_SLAM + .1)))
        put(base, glow(team["tint"], 640), x, 790, scale=1 + .05 * math.sin(T * 3), alpha=.5 * cp)
        put(base, logo(team["logo"], 400), x, 790, scale=sc, alpha=clamp(cp * 2))
        put(base, fit(team["name"], 440, 118, shadow=8), tx, 1065, alpha=0)         # (measure only)
        line_reveal(base, fit(team["name"], 440, 118, shadow=8), tx, 1065, prog(t, T_SLAM + .1, .55))
        bw = int(170 * ease_out(prog(t, T_SLAM + .3, .5)))
        if bw > 2:
            d.rectangle((tx - bw // 2, 1128, tx + bw // 2, 1136), fill=team["tint"])

    pv = prog(t, T_VS, .5)
    shock(base, t, T_VS, 540, 790, WHITE, 3.4)
    put(base, skew_badge("VS"), 540, 790, scale=lerp(2.6, 1, ease_out(pv)), alpha=clamp(pv * 3))
    info = DATE_SHORT + (f"  ·  KO {fx['ko']}" if fx.get("ko") else "  ·  EMBAKASI WEST")
    line_reveal(base, txt(info, 52, SKY, sp=5), 540, 1195, prog(t, 1.1, .5))

    # form guide
    tp = 1.4
    pp = ease_out(prog(t, tp, .5))
    py = 1245 + 50 * (1 - pp)
    put(base, rrect(980, 560, 36, (8, 14, 46, 165), (255, 255, 255, 45), 2), 540, py, "mt", alpha=pp)
    put(base, txt("FORM GUIDE", 56, SKY, sp=8), 540, py + 46, alpha=pp)

    def hi(a, b, lower_better=False):
        if a == b:
            return WHITE, WHITE
        left = (a < b) if lower_better else (a > b)
        return (ORANGE, WHITE) if left else (WHITE, ORANGE)

    sign = lambda v: f"+{v}" if v > 0 else str(v)
    rows = [
        ("POSITION", ordinal(ht["pos"]), ordinal(at["pos"]), *hi(ht["pos"], at["pos"], True), (7 - ht["pos"]) / 6, (7 - at["pos"]) / 6),
        ("POINTS", str(ht["pts"]), str(at["pts"]), *hi(ht["pts"], at["pts"]), ht["pts"] / 3, at["pts"] / 3),
        ("GOAL DIFF", sign(ht["gd"]), sign(at["gd"]), *hi(ht["gd"], at["gd"]), (ht["gd"] + 4) / 8, (at["gd"] + 4) / 8),
        ("LAST RESULT", None, None, WHITE, WHITE, 0, 0),
    ]
    for i, (label, lv, rv, lc, rc, lb, rb) in enumerate(rows):
        t0 = fixture_row_times()[i]
        rp = ease_out(prog(t, t0, .45))
        cy = py + 135 + i * 108
        put(base, rrect(880, 3, 1, (255, 255, 255, 30)), 540, cy - 56, alpha=rp)
        put(base, txt(label, 42, MUTED, sp=4), 540, cy, alpha=rp)
        if lv is not None:
            put(base, txt(lv, 84, lc), 215 - 90 * (1 - rp), cy - 4, alpha=rp)
            put(base, txt(rv, 84, rc), 865 + 90 * (1 - rp), cy - 4, alpha=rp)
            bp = ease_out(prog(t, t0 + .12, .7))
            for frac, col, left in ((lb, lc, True), (rb, rc, False)):
                ln = int(300 * frac * bp)
                if ln > 2:
                    c = col if col == ORANGE else (120, 130, 175)
                    if left:
                        d.rectangle((70, cy + 40, 70 + ln, cy + 49), fill=c)
                    else:
                        d.rectangle((1010 - ln, cy + 40, 1010, cy + 49), fill=c)
        else:
            for team, cx, dd in ((ht, 215, -1), (at, 865, 1)):
                res, score, opp = team["last"]
                put(base, result_sprite(res, score), cx + dd * 90 * (1 - rp), cy - 10, scale=.86, alpha=rp)
                put(base, txt("VS " + opp, 30, MUTED, sp=1), cx + dd * 90 * (1 - rp), cy + 40, alpha=rp * .9)


# ---- scene: summary -------------------------------------------------------
def draw_summary(base, t, S, T):
    header(base, t)
    line_reveal(base, txt("FIXTURES", 230, WHITE, shadow=14), 540, 430, prog(t, .15, .6))
    for i, fx in enumerate(FIXTURES):
        ht, at = TEAMS[fx["home"]], TEAMS[fx["away"]]
        p = ease_out(prog(t, .5 + .28 * i, .6))
        pb = ease_back(prog(t, .5 + .28 * i, .7))
        cy = 735 + i * 290
        dx = (1 - p) * (-1100 if i % 2 == 0 else 1100)
        put(base, rrect(1000, 250, 34, (8, 14, 46, 175), (255, 255, 255, 50), 2), 540 + dx, cy)
        put(base, glow(ht["tint"], 360), 150 + dx, cy, alpha=.45)
        put(base, glow(at["tint"], 360), 930 + dx, cy, alpha=.45)
        put(base, logo(ht["logo"], 170), 150 + dx, cy, scale=lerp(.6, 1, clamp(pb)))
        put(base, logo(at["logo"], 170), 930 + dx, cy, scale=lerp(.6, 1, clamp(pb)))
        put(base, txt(ht["short"], 104, WHITE, face="anton"), 262 + dx, cy - 22, "lm")
        put(base, txt(at["short"], 104, WHITE, face="anton"), 818 + dx, cy - 22, "rm")
        put(base, fit(ht["name"], 250, 46, fill=MUTED, sp=2), 262 + dx, cy + 52, "lm")
        put(base, fit(at["name"], 250, 46, fill=MUTED, sp=2), 818 + dx, cy + 52, "rm")
        put(base, skew_badge("VS", 128, 78, 18, size=58), 540 + dx, cy)
    bp = ease_out(prog(t, 1.7, .55))
    banner = rrect(900, 190, 26, ORANGE).copy()
    ds = txt(DATE_SHORT, 140, INK, sp=8)
    banner.alpha_composite(ds, ((900 - ds.width) // 2, (190 - ds.height) // 2))
    reveal(base, banner, 90, 1620, bp)
    line_reveal(base, txt(SITE, 44, SKY, sp=4), 540, 1745, prog(t, 2.1, .5))


# ---- scene: outro ---------------------------------------------------------
def draw_outro(base, t, S, T):
    p = ease_out(prog(t, .1, .9))
    put(base, glow(ORANGE, 1200), 540, 760, scale=1 + .06 * math.sin(T * 3), alpha=.4 * p)
    put(base, logo("crest", 560), 540, 760, scale=lerp(.7, 1, ease_back(prog(t, .1, .8))), alpha=clamp(p * 2))
    shock(base, t, .15, 540, 760, ORANGE, 4)
    line_reveal(base, txt("BE THERE", 330, WHITE, shadow=14), 540, 1230, prog(t, .6, .7))
    bw = int(820 * ease_out(prog(t, 1.1, .5)))
    if bw > 2:
        base.paste(ORANGE, (540 - bw // 2, 1385, 540 + bw // 2, 1395))
    line_reveal(base, txt(DATE_SHORT, 120, SKY, sp=10), 540, 1500, prog(t, 1.3, .6))
    line_reveal(base, txt(f"GAMEWEEK {GAMEWEEK}  ·  K SOUTH LEAGUE", 52, WHITE, sp=4), 540, 1620, prog(t, 1.6, .6))
    line_reveal(base, txt(SITE, 44, MUTED, sp=4), 540, 1710, prog(t, 1.9, .6))


SCENE_FX = {
    "open": dict(draw=draw_open, lights=lights_open, hits=[(.9, 14)]),
    "title": dict(draw=draw_title, hits=[(1.25, 16)]),
    "fixture": dict(draw=draw_fixture, hits=[(T_SLAM + .1, 18), (T_VS, 10)]),
    "summary": dict(draw=draw_summary, hits=[]),
    "outro": dict(draw=draw_outro, hits=[(.15, 14)]),
}


def tricolour(img):
    d = ImageDraw.Draw(img)
    d.rectangle((0, 1896, 360, H), fill=ORANGE)
    d.rectangle((360, 1896, 720, H), fill=WHITE)
    d.rectangle((720, 1896, W, H), fill=SKY)


def scene_frame(S, t, T):
    fx = SCENE_FX[S["kind"]]
    base = bg_frame(T, fx["lights"](t) if "lights" in fx else 1.0)
    fx["draw"](base, t, S, T)
    dx, dy = shake_xy(t, fx["hits"])
    z = 1.02 + 0.045 * clamp(t / S["dur"])
    img = zoomed(base, z, dx, dy)
    tricolour(img)
    return img


# ============================================================================
# Transitions
# ============================================================================
Xg = np.arange(W, dtype=np.float32)[None, :]
Yg = np.arange(H, dtype=np.float32)[:, None]
CHEB = None


def col3(c):
    return np.array(c, np.uint8)


def tr_doors(A, B, p):
    q = ease_inout(p)
    hw = W // 2
    sh = int(q * hw)
    out = np.array(zoomed(B, lerp(1.2, 1.0, ease_out(p))))
    a = np.asarray(A)
    if sh < hw:
        out[:, :hw - sh] = a[:, sh:hw]
        out[:, hw + sh:] = a[:, hw:W - sh]
        e1, e2 = hw - sh, hw + sh
        out[:, e1:min(W, e1 + 18)] = col3(ORANGE)
        out[:, e1 + 18:min(W, e1 + 28)] = col3(WHITE)
        out[:, max(0, e2 - 18):e2] = col3(ORANGE)
        out[:, max(0, e2 - 28):max(0, e2 - 18)] = col3(WHITE)
    return Image.fromarray(out)


def tr_iris(A, B, p, center=(540, 960)):
    q = ease_inout(p)
    r = q * 1250
    d = np.hypot(Xg - center[0], Yg - center[1])
    a = np.asarray(zoomed(A, 1 + .10 * q))
    b = np.asarray(zoomed(B, lerp(1.35, 1.0, q)))
    out = np.where((d < r)[..., None], b, a)
    out = np.where(((d >= r) & (d < r + 34))[..., None], col3(ORANGE), out)
    out = np.where(((d >= r + 34) & (d < r + 46))[..., None], col3(WHITE), out)
    return Image.fromarray(out.astype(np.uint8))


@lru_cache(None)
def crest_mask():
    al = Image.open(LOGO_DIR / "crest.png").convert("RGBA").getchannel("A")
    return al.point(lambda v: 255 if v > 40 else 0).filter(ImageFilter.MaxFilter(5))


def tr_crest(A, B, p, c=(540, 900)):
    cm = crest_mask()
    cw, ch = cm.size
    s = 0.10 * (150 ** ease_inout(p))
    sx, sy = cw / 2, ch * .58

    def mask(k):
        return np.asarray(cm.transform((W, H), Image.AFFINE, (1 / k, 0, sx - c[0] / k, 0, 1 / k, sy - c[1] / k), Image.BILINEAR)) > 127

    a = np.asarray(zoomed(A, 1 + .12 * p))
    out = a.copy()
    out[mask(s * 1.09)] = col3(SKY)
    out[mask(s * 1.05)] = col3(WHITE)
    out[mask(s * 1.02)] = col3(ORANGE)
    out[mask(s * .985)] = np.asarray(B)[mask(s * .985)]
    return Image.fromarray(out)


def tr_slats(A, B, p, nbars=10):
    a, b = np.asarray(A), np.asarray(B)
    bh = H / nbars
    ys = np.arange(H)
    k = (ys // bh).astype(int)
    st = .55
    pk = np.array([ease_inout(clamp(p * (1 + st) - (kk / nbars) * st)) for kk in k], np.float32)
    E = 54.0
    xs = Xg + 0.6 * (ys % bh)[:, None]
    e = (pk * (W + 0.6 * bh + 2 * E) - E)[:, None]
    out = np.where((xs < e - E)[..., None], b, a)
    out = np.where(((xs >= e - E) & (xs < e - E * 2 / 3))[..., None], col3(ORANGE), out)
    out = np.where(((xs >= e - E * 2 / 3) & (xs < e - E / 3))[..., None], col3(WHITE), out)
    out = np.where(((xs >= e - E / 3) & (xs < e))[..., None], col3(SKY), out)
    return Image.fromarray(out.astype(np.uint8))


def tr_whip(A, B, p):
    a, b = np.asarray(A), np.asarray(B)
    strip = np.concatenate([a, b], axis=1)
    q = ease_inout(p)
    off = q * W
    speed = 6 * p * (1 - p)                       # derivative of smoothstep
    L = speed * W * 0.55
    n = 9
    acc = np.zeros((H, W, 3), np.float32)
    ch = int(L * 0.10)
    for j in range(n):
        o = int(clamp(off + (j / (n - 1) - .5) * L, 0, W))
        seg = strip[:, o:o + W].astype(np.float32)
        if ch > 0:                                 # chromatic split
            seg[..., 0] = np.roll(seg[..., 0], ch, axis=1)
            seg[..., 2] = np.roll(seg[..., 2], -ch, axis=1)
        acc += seg
    out = Image.fromarray((acc / n).astype(np.uint8))
    d = ImageDraw.Draw(out)
    rnd = random.Random(5)
    for i in range(22):                           # brand speed streaks
        y = rnd.randint(0, H)
        ln = rnd.randint(260, 900) * speed * 1.6
        x0 = (rnd.random() * W * 1.4 - W * .2) - q * W * rnd.uniform(.8, 1.8) + W * .5
        d.rectangle((x0, y, x0 + ln, y + rnd.choice([4, 6, 10])), fill=rnd.choice([ORANGE, WHITE, SKY]))
    return out


@lru_cache(maxsize=8)
def sky_profile(seed, amp):
    rnd = random.Random(seed)
    h = np.zeros(W, np.float32)
    x = 0
    while x < W:
        w = rnd.randint(40, 120)
        hh = rnd.uniform(.25, 1.0) * amp
        h[x:x + w] = hh
        if rnd.random() < .25:
            h[x + w // 4:x + w // 2] += amp * .25
        x += w
    return h


def tr_skyline(A, B, p):
    """Three tri-colour skyline bands sweep up; B is revealed behind them."""
    q = ease_inout(p)
    amp, lag = 420, 70
    y0 = lerp(H + amp + 3 * lag + 20, -3 * lag - 20, q)
    a, b = np.asarray(A), np.asarray(B)
    layers = [(SKY, sky_profile(1, amp), 0), (WHITE, sky_profile(2, 330), 1), (ORANGE, sky_profile(3, 260), 2)]
    yb = (y0 + 3 * lag - sky_profile(4, 200))[None, :]
    out = np.where((Yg > yb)[..., None], b, a)
    top = yb
    for col, prof, k in layers[::-1]:               # bottom band first: ORANGE, then WHITE, then SKY
        yk = (y0 + k * lag - prof)[None, :]
        out = np.where(((Yg > yk) & (Yg <= top))[..., None], col3(col), out)
        top = yk
    return Image.fromarray(out.astype(np.uint8))


def tr_tiles(A, B, p, cell=120):
    global CHEB
    rows, cols = H // cell, W // cell
    if CHEB is None:
        dx = np.abs((Xg % cell) - cell / 2)
        dy = np.abs((Yg % cell) - cell / 2)
        CHEB = np.maximum(dx, dy)
    rnd = np.random.default_rng(3)
    jit = rnd.random((rows, cols)) * .22
    rr, cc = np.mgrid[0:rows, 0:cols]
    delay = (rr / rows * .55 + cc / cols * .35 + jit) * .55
    cp = np.clip((p - delay) / .42, 0, 1)
    cpx = np.kron(cp, np.ones((cell, cell)))
    so = np.clip(cpx / .7, 0, 1) * cell
    sb = np.clip((cpx - .3) / .7, 0, 1) * cell
    a, b = np.asarray(A), np.asarray(B)
    out = np.where((CHEB < so / 2 + 1)[..., None] & (so > 0)[..., None], col3(ORANGE), a)
    out = np.where((CHEB < sb / 2 + 1)[..., None] & (sb > 0)[..., None], b, out)
    return Image.fromarray(out.astype(np.uint8))


def tr_flash(A, B, p):
    base = zoomed(A, 1 + .2 * ease_in(p / .5)) if p < .5 else zoomed(B, 1.2 - .2 * ease_out((p - .5) / .5))
    f = (1 - abs(2 * p - 1)) ** 1.6
    arr = np.asarray(base).astype(np.float32)
    arr = arr * (1 - f) + 255 * f
    streak = np.exp(-((Yg - H / 2) / (16 + 40 * f)) ** 2) * f * 255 * 0.9
    streak = streak * np.exp(-np.abs(Xg - W / 2) / (W * .9))
    arr = arr + streak[..., None] * np.array([1, .86, .7], np.float32)
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))


def tr_glitch(A, B, p, frame_seed=0):
    src = np.asarray(A if p < .5 else B).copy()
    amt = 1 - abs(2 * p - 1)
    rnd = random.Random(frame_seed)
    for _ in range(int(6 + 14 * amt)):
        y = rnd.randint(0, H - 40)
        hh = rnd.randint(14, 150)
        src[y:y + hh] = np.roll(src[y:y + hh], int(rnd.uniform(-1, 1) * 160 * amt), axis=1)
    sp = int(22 * amt)
    if sp:
        src[..., 0] = np.roll(src[..., 0], sp, axis=1)
        src[..., 2] = np.roll(src[..., 2], -sp, axis=1)
    out = Image.fromarray(src)
    d = ImageDraw.Draw(out)
    for _ in range(int(4 * amt) + 1):
        y = rnd.randint(0, H)
        d.rectangle((0, y, W, y + rnd.choice([6, 12, 24])), fill=rnd.choice([ORANGE, SKY, WHITE]))
    return out


TRANS = {"doors": tr_doors, "iris": tr_iris, "crest": tr_crest, "slats": tr_slats, "whip": tr_whip,
         "skyline": tr_skyline, "tiles": tr_tiles, "flash": tr_flash, "glitch": tr_glitch}


# ============================================================================
# Timeline
# ============================================================================
def build_timeline(plan=None):
    plan = plan or PLAN
    scenes, t = [], 0.0
    for name, dur, trans, tdur in plan:
        kind = "fixture" if name.startswith("fixture") else name
        S = dict(name=name, kind=kind, start=t, dur=dur, end=t + dur, trans=trans, tdur=tdur)
        if kind == "fixture":
            S["idx"] = int(name[-1])
            S["fixture"] = FIXTURES[S["idx"]]
        scenes.append(S)
        t = S["end"] - tdur
    return scenes, scenes[-1]["end"]


def render_frame(scenes, total, T):
    i = max(k for k, s in enumerate(scenes) if s["start"] <= T + 1e-9)
    if i > 0 and T < scenes[i - 1]["end"]:
        SA, SB = scenes[i - 1], scenes[i]
        p = (T - SB["start"]) / (SA["end"] - SB["start"])
        A = scene_frame(SA, T - SA["start"], T)
        B = scene_frame(SB, T - SB["start"], T)
        fn = TRANS[SA["trans"]]
        out = fn(A, B, p, frame_seed=int(T * FPS)) if SA["trans"] == "glitch" else fn(A, B, p)
    else:
        S = scenes[i]
        out = scene_frame(S, T - S["start"], T)
    fo = prog(T, total - .8, .8)                    # iris closes to black at the very end
    if fo > 0:
        r = (1 - ease_inout(fo)) * 1250
        d = np.hypot(Xg - W / 2, Yg - H / 2)
        arr = np.asarray(out)
        arr = np.where((d < r)[..., None], arr, 0)
        arr = np.where(((d >= r) & (d < r + 14) & (fo < .98))[..., None], col3(ORANGE), arr)
        out = Image.fromarray(arr.astype(np.uint8))
    return out


_GRAIN = None


def add_grain(img, T):
    global _GRAIN
    if _GRAIN is None:
        rng = np.random.default_rng(1)
        _GRAIN = [rng.integers(-7, 8, (H, W), dtype=np.int16) for _ in range(3)]
    arr = np.asarray(img).astype(np.int16) + _GRAIN[int(T * FPS) % 3][..., None]
    return np.clip(arr, 0, 255).astype(np.uint8)


# ============================================================================
# Audio: built-in bed + transition-synced sfx (or bring your own music)
# ============================================================================
def add(buf, x, t0, gain=1.0):
    i = int(t0 * SR)
    if i < 0:
        x, i = x[-i:], 0
    n = min(len(x), len(buf) - i)
    if n > 0:
        buf[i:i + n] += x[:n] * gain


def bp(lo, hi):
    return signal.butter(2, [lo / (SR / 2), hi / (SR / 2)], "band", output="sos")


def sfx_impact(rng):
    t = np.arange(int(1.6 * SR)) / SR
    f = 40 + 70 * np.exp(-t * 16)
    boom = np.sin(2 * math.pi * np.cumsum(f) / SR) * np.exp(-t * 2.8)
    burst = signal.sosfilt(bp(200, 6000), rng.standard_normal(len(t))) * np.exp(-t * 11) * 0.6
    return np.tanh((boom + burst) * 1.4) * 0.9


def sfx_riser(rng, dur):
    n = int(dur * SR)
    env = np.linspace(0, 1, n) ** 2.3
    noise = signal.sosfilt(bp(700, 9000), rng.standard_normal(n))
    tone = np.sin(2 * math.pi * np.cumsum(np.linspace(180, 1800, n)) / SR) * 0.25
    return (noise * 0.45 + tone) * env * 0.8


def sfx_whoosh(rng, dur=0.8):
    n = int(dur * SR)
    env = np.sin(np.linspace(0, math.pi, n)) ** 2
    return signal.sosfilt(bp(500, 7500), rng.standard_normal(n)) * env * 0.55


def sfx_tick():
    t = np.arange(int(0.09 * SR)) / SR
    return (np.sin(2 * math.pi * 1850 * t) + .5 * np.sin(2 * math.pi * 2775 * t)) * np.exp(-t * 55) * 0.35


def sfx_kick():
    t = np.arange(int(0.32 * SR)) / SR
    f = 46 + 110 * np.exp(-t * 30)
    return np.sin(2 * math.pi * np.cumsum(f) / SR) * np.exp(-t * 9) * 0.95


def make_music(total, rng, pulse_on, pulse_off):
    n = int(total * SR)
    beat = 60 / 100
    chords = [[110, 130.81, 164.81, 220], [87.31, 110, 130.81, 174.61], [130.81, 164.81, 196, 261.63], [98, 123.47, 146.83, 196]]
    pad, bar, k = np.zeros(n), beat * 4, 0
    while k * bar < total + bar:
        dur = bar + 0.6
        t = np.arange(int(dur * SR)) / SR
        seg = np.zeros_like(t)
        for fr in chords[k % 4]:
            for det in (-0.003, 0.003):
                for h in range(1, 6):
                    seg += np.sin(2 * math.pi * fr * (1 + det) * h * t) / h
        add(pad, seg * np.clip(t / 0.5, 0, 1) * np.clip((dur - t) / 0.6, 0, 1) * 0.05, k * bar)
        k += 1
    pad = signal.sosfilt(signal.butter(2, 1700 / (SR / 2), "low", output="sos"), pad)
    pl, order, step, i = np.zeros(n), [0, 2, 1, 3, 2, 1, 3, 2], beat / 2, 0
    while i * step < total:
        tt = i * step
        if pulse_on <= tt <= pulse_off:
            fr = chords[int(tt // bar) % 4][order[i % 8]] * 2
            t = np.arange(int(0.35 * SR)) / SR
            add(pl, (np.sin(2 * math.pi * fr * t) + .4 * np.sin(2 * math.pi * fr * 2 * t)) * np.exp(-t * 11) * 0.05, tt)
        i += 1
    drums, kick, pump, b = np.zeros(n), sfx_kick(), np.ones(n), 0
    while b * beat < total:
        tt = b * beat
        if pulse_on <= tt <= pulse_off:
            add(drums, kick, tt, 0.55)
            idx = int(tt * SR)
            m = min(int(0.3 * SR), n - idx)
            if m > 0:
                pump[idx:idx + m] *= 1 - 0.45 * np.exp(-np.arange(m) / SR / 0.1)
        b += 1
    t_all = np.arange(n) / SR
    fade = np.clip((t_all - pulse_on) / 1.2, 0, 1) * np.clip((pulse_off + 1.0 - t_all) / 1.0, 0, 1)
    return (pad + pl) * pump + drums * fade * 0.8


def sound_cues(scenes):
    cues = []
    for S in scenes:
        a = S["start"]
        if S["kind"] == "open":
            cues += [(a + .9, "riser", 0.85), (a + .9, "impact")]
        elif S["kind"] == "title":
            cues += [(a + 1.25, "impact")] + [(a + .65 + .06 * i, "tick") for i in range(7)]
        elif S["kind"] == "fixture":
            cues += [(a + T_SLAM + .1, "impact")] + [(a + t0, "tick") for t0 in fixture_row_times()]
        elif S["kind"] == "summary":
            cues += [(a + .5 + .28 * i, "tick") for i in range(3)] + [(a + 1.7, "impact")]
        elif S["kind"] == "outro":
            cues += [(a + .15, "impact")]
        if S["trans"]:
            mid = (S["end"] - S["tdur"]) + S["tdur"] / 2
            if S["trans"] in ("crest", "skyline"):
                cues += [(mid, "riser", S["tdur"] * .9), (S["end"], "impact")]
            elif S["trans"] == "tiles":
                cues += [(mid + (i - 4) * .06, "tick") for i in range(9)] + [(mid, "whoosh")]
            else:
                cues += [(mid, "whoosh")]
                if S["trans"] == "doors":
                    cues += [(mid, "impact")]
    return cues


def build_audio(scenes, total, out_wav, bed=True):
    rng = np.random.default_rng(11)
    n = int((total + 0.5) * SR)
    fx = np.zeros(n)
    impact, tick = sfx_impact(rng), sfx_tick()
    for ct, kind, *rest in sound_cues(scenes):
        if kind == "impact":
            add(fx, impact, ct, 0.9)
        elif kind == "whoosh":
            add(fx, sfx_whoosh(rng), ct - 0.4, 0.8)
        elif kind == "riser":
            add(fx, sfx_riser(rng, rest[0]), ct - rest[0], 0.8)
        elif kind == "tick":
            add(fx, tick, ct, 0.8)
    music = make_music(total + 0.5, rng, 3.0, total - 1.2) if bed else np.zeros(n)
    mix = music * 0.9 + fx * 0.7
    mix = np.tanh(mix * 0.9) / np.tanh(0.9)
    mix = mix / (np.max(np.abs(mix)) + 1e-9) * 0.93
    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes((np.clip(mix, -1, 1) * 32767).astype(np.int16).tobytes())


# ============================================================================
# Main
# ============================================================================
def init():
    global BG
    ensure_assets()
    BG = build_bg()


def demo_plan():
    names = list(TRANS)
    plan = []
    for i, nm in enumerate(names):
        plan.append(("fixture0" if i % 2 == 0 else "summary", 2.2, nm, 0.95))
    plan.append(("outro", 2.5, None, 0))
    return plan


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=f"gameweek-{GAMEWEEK}.mp4")
    ap.add_argument("--stills", default="")
    ap.add_argument("--range", default="")
    ap.add_argument("--music", default="")
    ap.add_argument("--no-audio", action="store_true")
    ap.add_argument("--demo", action="store_true", help="reel of every transition")
    args = ap.parse_args()

    init()
    scenes, total = build_timeline(demo_plan() if args.demo else None)
    for S in scenes:
        print(f"  {S['name']:9s} {S['start']:6.2f}s -> {S['end']:6.2f}s   out: {S['trans']}")
    print(f"total {total:.1f}s")

    if args.stills:
        for s in args.stills.split(","):
            T = float(s)
            Image.fromarray(add_grain(render_frame(scenes, total, min(T, total - 1e-3)), T)).save(WORK / f"still_{T:06.2f}.png")
            print("saved still", s)
        return

    t0, t1 = (0.0, total)
    if args.range:
        t0, t1 = (float(x) for x in args.range.split(","))
    wav = WORK / "mix.wav"
    use_audio = not args.no_audio
    if use_audio:
        build_audio(scenes, total, wav, bed=not args.music)

    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-"]
    dur = t1 - t0
    if use_audio:
        cmd += ["-ss", f"{t0}", "-t", f"{dur}", "-i", str(wav)]
        if args.music:
            cmd += ["-i", args.music]
            cmd += ["-filter_complex",
                    f"[2:a]atrim=0:{dur},afade=t=out:st={max(0, dur - 1.5)}:d=1.5,volume=0.8[m];"
                    f"[1:a][m]amix=inputs=2:duration=first:normalize=0,loudnorm=I=-14:TP=-1.5:LRA=11[a]", "-map", "0:v", "-map", "[a]"]
        else:
            cmd += ["-map", "0:v", "-map", "1:a", "-af", "loudnorm=I=-14:TP=-1.5:LRA=11"]
        cmd += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
    cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", "17", "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-shortest", args.out]
    pr = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    f0, f1 = int(t0 * FPS), int(math.ceil(t1 * FPS))
    for i in range(f0, f1):
        T = i / FPS
        pr.stdin.write(add_grain(render_frame(scenes, total, min(T, total - 1e-3)), T).tobytes())
        if (i - f0) % 60 == 0:
            print(f"frame {i - f0}/{f1 - f0}", flush=True)
    pr.stdin.close()
    pr.wait()
    print("done ->", args.out)


if __name__ == "__main__":
    main()
