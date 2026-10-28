#!/usr/bin/env python3
"""
K SOUTH CHAMPIONS LEAGUE - matchday hype video generator
=========================================================
Makes a vertical (1080x1920) video for the Champions League matches on a given day.
For every match: both club logos fly in, then their LEAGUE form is shown (position,
record, last-5 pips, streak) and finally the two teams are compared head to head.

Look: the website's Champions League page (midnight blue, cyan glow, ring of stars,
Big Shoulders Display headings).

USAGE (pick ONE data source)
  python ucl_matchday_video.py --site https://your-site.com          # reads /api/data live
  python ucl_matchday_video.py --data data.json                      # saved copy of /api/data
  python ucl_matchday_video.py --demo                                # built-in sample data

  Optional:
  --date 2026-10-25     matchday to cover (default: tomorrow, Nairobi time)
  --voice bm_george     Kokoro voice (needs `pip install kokoro soundfile`); skipped if missing
  --music track.mp3     your own background music (otherwise a synthesised ambient beat is used)
  --no-audio            silent video
  --out ucl_matchday.mp4
  --stills DIR          just save a few preview frames per scene (fast, to check the look)
  --pairs "Civo:Samba,Elland:Baraka" --times "09:00,10:00" --stage "Group A"
                        use this if the matches are not on the site yet

Needs: Python 3.9+, Pillow, numpy, scipy, requests, and ffmpeg on your PATH.
"""
import warnings
warnings.filterwarnings("ignore", category=DeprecationWarning)
import argparse, io, json, math, os, random, re, subprocess, sys, wave
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageChops

try:
    import requests
except ImportError:
    requests = None

HERE = os.path.dirname(os.path.abspath(__file__))
W, H = 1080, 1920
SR = 44100

# ---- site palette (from the Champions League page) ---------------------------------
NAVY_TOP, NAVY_BOT = (10, 22, 80), (4, 7, 32)
CYAN = (127, 212, 255)
ICE = (201, 214, 255)
WHITE = (255, 255, 255)
CARD = (14, 26, 88)
LINE = (38, 56, 154)
MUTED = (157, 176, 255)
GOLD = (255, 200, 87)
C_W, C_D, C_L = (53, 208, 127), (120, 134, 190), (255, 92, 92)


# =====================================================================================
# helpers: easing / drawing
# =====================================================================================
def clamp(x, a=0.0, b=1.0):
    return max(a, min(b, x))


def prog(t, t0, dur):
    return clamp((t - t0) / dur) if dur > 0 else 1.0


def ease_out(p):
    return 1 - (1 - p) ** 3


def ease_in_out(p):
    return 3 * p * p - 2 * p ** 3


def ease_out_back(p, s=1.70158):
    p -= 1
    return 1 + (s + 1) * p ** 3 + s * p ** 2


def lerp(a, b, p):
    return a + (b - a) * p


def ordinal(n):
    return "%d%s" % (n, "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th"))


SPOKEN_ORD = {1: "first", 2: "second", 3: "third", 4: "fourth", 5: "fifth", 6: "sixth", 7: "seventh", 8: "eighth"}


def spoken_name(n):  # make names friendlier for text-to-speech
    return n.replace("2nd", "Second").replace("FC", "").strip()


def spoken_time(hhmm):
    try:
        h, m = [int(x) for x in hhmm.split(":")[:2]]
    except Exception:
        return "kick-off time to be confirmed"
    part = "in the morning" if h < 12 else "in the afternoon" if h < 17 else "in the evening"
    h12 = h % 12 or 12
    return "%d %s" % (h12, part) if m == 0 else "%d %02d %s" % (h12, m, part)


# =====================================================================================
# fonts
# =====================================================================================
FONT_URLS = {
    "head": "https://raw.githubusercontent.com/google/fonts/main/ofl/bigshouldersdisplay/BigShouldersDisplay%5Bwght%5D.ttf",
    "body": "https://raw.githubusercontent.com/google/fonts/main/ofl/archivo/Archivo%5Bwdth%2Cwght%5D.ttf",
}
FALLBACKS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSansCondensed-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/impact.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf", "/Library/Fonts/Arial Bold.ttf",
]
_font_paths, _font_cache = {}, {}


def font_path(kind):
    if kind in _font_paths:
        return _font_paths[kind]
    fdir = os.path.join(HERE, "fonts")
    os.makedirs(fdir, exist_ok=True)
    p = os.path.join(fdir, "BigShouldersDisplay.ttf" if kind == "head" else "Archivo.ttf")
    if not os.path.exists(p) and requests:
        try:
            print("  downloading %s font ..." % kind)
            r = requests.get(FONT_URLS[kind], timeout=30)
            r.raise_for_status()
            open(p, "wb").write(r.content)
        except Exception as e:
            print("  (font download failed: %s) using a fallback font" % e)
    if not os.path.exists(p):
        p = next((f for f in FALLBACKS if os.path.exists(f)), None)
    _font_paths[kind] = p
    return p


def font(kind, size, weight="Black"):
    key = (kind, size, weight)
    if key in _font_cache:
        return _font_cache[key]
    p = font_path(kind)
    if p is None:
        f = ImageFont.load_default()
    else:
        f = ImageFont.truetype(p, size)
        try:
            f.set_variation_by_name(weight)
        except Exception:
            pass
    _font_cache[key] = f
    return f


# =====================================================================================
# text / shape sprites (cached - rendered once, blitted every frame)
# =====================================================================================
_sprite_cache = {}


def text_sprite(txt, kind="head", size=80, fill=WHITE, weight="Black", track=0, glow=None, grad=None, stroke=0):
    grad = tuple(grad) if grad else None
    key = (txt, kind, size, fill, weight, track, glow, grad, stroke)
    if key in _sprite_cache:
        return _sprite_cache[key]
    f = font(kind, size, weight)
    widths = [f.getlength(c) for c in txt]
    tw = int(sum(widths) + track * max(0, len(txt) - 1)) + 4
    asc, desc = f.getmetrics()
    th = asc + desc + 4
    pad = 60 if glow else 8
    mask = Image.new("L", (tw + pad * 2, th + pad * 2), 0)
    d = ImageDraw.Draw(mask)
    x = pad
    for c, w_ in zip(txt, widths):
        d.text((x, pad), c, font=f, fill=255, stroke_width=stroke)
        x += w_ + track
    layer = Image.new("RGBA", mask.size, (0, 0, 0, 0))
    if grad:  # vertical gradient from top colour to bottom colour (list of stops)
        g = np.zeros((mask.size[1], mask.size[0], 3), np.uint8)
        ys = np.linspace(0, 1, mask.size[1])
        for ch in range(3):
            g[:, :, ch] = np.interp(ys, np.linspace(0, 1, len(grad)), [c[ch] for c in grad])[:, None]
        col = Image.fromarray(g)
    else:
        col = Image.new("RGB", mask.size, fill)
    layer.paste(col, (0, 0), mask)
    if glow:
        gl = Image.new("RGBA", mask.size, glow + (0,))
        gl.putalpha(mask.filter(ImageFilter.GaussianBlur(18)).point(lambda v: min(255, int(v * 1.4))))
        out = Image.alpha_composite(gl, layer)
    else:
        out = layer
    _sprite_cache[key] = out
    return out


def star_points(cx, cy, r, rot=-math.pi / 2):
    pts = []
    for i in range(10):
        rr = r if i % 2 == 0 else r * 0.42
        a = rot + i * math.pi / 5
        pts.append((cx + rr * math.cos(a), cy + rr * math.sin(a)))
    return pts


def star_sprite(r, color=WHITE, glow=True):
    key = ("star", r, color, glow)
    if key in _sprite_cache:
        return _sprite_cache[key]
    pad = r if glow else 2
    sz = int(r * 2 + pad * 2)
    m = Image.new("L", (sz, sz), 0)
    ImageDraw.Draw(m).polygon(star_points(sz / 2, sz / 2, r), fill=255)
    out = Image.new("RGBA", (sz, sz), (0, 0, 0, 0))
    if glow:
        g = Image.new("RGBA", (sz, sz), CYAN + (0,))
        g.putalpha(m.filter(ImageFilter.GaussianBlur(r * 0.35)).point(lambda v: min(255, v * 2)))
        out = Image.alpha_composite(out, g)
    out.paste(Image.new("RGB", (sz, sz), color), (0, 0), m)
    _sprite_cache[key] = out
    return out


def rounded_rect_sprite(w, h, r, fill, outline=None, ow=2, alpha=255):
    key = ("rr", w, h, r, fill, outline, ow, alpha)
    if key in _sprite_cache:
        return _sprite_cache[key]
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(im).rounded_rectangle((0, 0, w - 1, h - 1), r, fill=fill + (alpha,), outline=(outline + (255,)) if outline else None, width=ow)
    _sprite_cache[key] = im
    return im


def blit(base, sprite, cx, cy, alpha=1.0, scale=1.0, angle=0.0):
    """Paste sprite centred on (cx, cy) with optional alpha / scale / rotation."""
    if alpha <= 0.003 or scale <= 0.01:
        return
    s = sprite
    if scale != 1.0:
        s = s.resize((max(1, int(s.width * scale)), max(1, int(s.height * scale))), Image.BILINEAR)
    if angle:
        s = s.rotate(angle, resample=Image.BILINEAR, expand=True)
    if alpha < 0.999:
        a = s.getchannel("A").point(lambda v: int(v * alpha))
        s = s.copy()
        s.putalpha(a)
    base.paste(s, (int(cx - s.width / 2), int(cy - s.height / 2)), s)


def add_glow_line(base, y, p=1.0, alpha=1.0):
    """The glowing cyan line the site puts under its banner."""
    key = ("glowline",)
    if key not in _sprite_cache:
        im = np.zeros((60, W, 4), np.uint8)
        xs = np.linspace(-1, 1, W)
        core = np.clip(1 - np.abs(xs), 0, 1) ** 0.6
        for yy in range(60):
            dy = abs(yy - 30) / 30.0
            a = core * np.clip(1 - dy, 0, 1) ** 2.2
            im[yy, :, 0] = 127 + (128 * core).astype(np.uint8)
            im[yy, :, 1] = 212 + (43 * core).astype(np.uint8)
            im[yy, :, 2] = 255
            im[yy, :, 3] = (a * 255).astype(np.uint8)
        _sprite_cache[key] = Image.fromarray(im)
    spr = _sprite_cache[key]
    if p < 1:
        w = max(2, int(W * p))
        spr = spr.resize((w, 60))
    blit(base, spr, W / 2, y, alpha=alpha)


# =====================================================================================
# background (rendered once) + animated twinkling stars
# =====================================================================================
def make_background():
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    t = (yy / H)[..., None]
    top, bot = np.array(NAVY_TOP, np.float32), np.array(NAVY_BOT, np.float32)
    img = top * (1 - t) + bot * t
    # electric glow from the right/centre, like the site banner
    for cx, cy, rx, ry, k in ((W * 0.82, H * 0.42, 620, 900, 0.30), (W * 0.15, H * 0.88, 700, 600, 0.12)):
        d = ((xx - cx) / rx) ** 2 + ((yy - cy) / ry) ** 2
        g = np.clip(1 - d, 0, 1) ** 2 * k
        img += g[..., None] * np.array([56, 189, 248], np.float32)
    # faint conic light rays
    ang = np.degrees(np.arctan2(yy - H * 0.5, xx - W * 0.5)) % 360
    rays = ((ang % 11) < 3).astype(np.float32) * 0.045
    img += rays[..., None] * np.array([127, 212, 255], np.float32)
    # vignette
    vx = (xx - W / 2) / (W / 2)
    vy = (yy - H / 2) / (H / 2)
    v = np.clip(1 - 0.28 * (vx ** 2 + vy ** 2), 0.55, 1)
    img *= v[..., None]
    return Image.fromarray(np.clip(img, 0, 255).astype(np.uint8))


class Stars:
    def __init__(self, n=90, seed=3):
        r = random.Random(seed)
        self.s = [(r.random() * W, r.random() * H, r.choice([1, 1, 2, 2, 3]), r.random() * 6.28, 0.6 + r.random() * 2.2,
                   r.choice([WHITE, ICE, CYAN])) for _ in range(n)]

    def draw(self, base, t):
        d = ImageDraw.Draw(base)
        for x, y, sz, ph, sp, col in self.s:
            a = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(t * sp + ph))
            c = tuple(int(base.getpixel((int(x), int(y)))[i] * (1 - a) + col[i] * a) for i in range(3))
            d.ellipse((x - sz, y - sz, x + sz, y + sz), fill=c)


def ring_of_stars(base, cx, cy, radius, t, p=1.0, size=16, alpha=1.0):
    """The 8-star ring from the site's Champions League banner, slowly rotating."""
    for i in range(8):
        a = math.radians(i * 45) + t * 0.5
        r = radius * ease_out(p)
        sp = star_sprite(size)
        blit(base, sp, cx + r * math.cos(a), cy + r * math.sin(a), alpha=alpha * clamp(p * 2), scale=0.6 + 0.4 * (0.5 + 0.5 * math.sin(t * 2 + i)))


# =====================================================================================
# team crests
# =====================================================================================
def hex_rgb(h, default=(138, 147, 184)):
    try:
        h = h.lstrip("#")
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    except Exception:
        return default


_raw_badges = {}
_net_down = {"flag": False}


def get_raw_badge(team, base_url, badge_dir):
    """Original badge image: --badges folder, then badges_cache/ on disk, then one quick download (cached)."""
    tid = team["id"]
    if tid in _raw_badges:
        return _raw_badges[tid]
    src = team.get("icon") or team.get("badge") or ""
    name = os.path.basename(src) if src else ""
    cache_dir = os.path.join(HERE, "badges_cache")
    cands = []
    if badge_dir and name:
        cands += [os.path.join(badge_dir, name), os.path.join(badge_dir, (team.get("theme") or "") + ".png")]
    if name:
        cands.append(os.path.join(cache_dir, tid + "_" + name))
    im = None
    for c in cands:
        if os.path.exists(c):
            try:
                im = Image.open(c).convert("RGBA")
                break
            except Exception:
                pass
    if im is None and src and requests and not _net_down["flag"]:
        try:
            url = src if src.startswith("http") else urljoin((base_url or "").rstrip("/") + "/", src.lstrip("/"))
            if url.startswith("http"):
                r = requests.get(url, timeout=8)
                r.raise_for_status()
                im = Image.open(io.BytesIO(r.content)).convert("RGBA")
                os.makedirs(cache_dir, exist_ok=True)
                im.save(os.path.join(cache_dir, tid + "_" + name))
        except Exception as e:
            print("  (couldn't load badge for %s: %s) using a placeholder. Tip: save the badges in a folder and use --badges" % (team.get("name"), type(e).__name__))
            if "Timeout" in type(e).__name__ or "Connection" in type(e).__name__:
                _net_down["flag"] = True  # don't wait on every other badge
    _raw_badges[tid] = im
    return im


def load_crest(team, base_url, badge_dir, size):
    """Team badge -> RGBA sprite of `size` px. Falls back to a coloured circle with the initial."""
    im = get_raw_badge(team, base_url, badge_dir)
    if im is not None:
        im = im.copy()
    if im is None:
        col = hex_rgb(team.get("c", "#8a93b8"))
        im = Image.new("RGBA", (400, 400), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        d.ellipse((6, 6, 394, 394), fill=col + (255,), outline=WHITE + (255,), width=10)
        f = font("head", 250)
        ch = (team.get("short") or team.get("name") or "?")[0].upper()
        lum = 0.3 * col[0] + 0.59 * col[1] + 0.11 * col[2]
        d.text((200, 205), ch, font=f, fill=(0, 0, 0) if lum > 140 else WHITE, anchor="mm")
    im.thumbnail((size, size), Image.LANCZOS)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(im, ((size - im.width) // 2, (size - im.height) // 2), im)
    # soft cyan halo behind the badge so it pops on the dark background
    halo = Image.new("RGBA", (size + 120, size + 120), CYAN + (0,))
    m = Image.new("L", halo.size, 0)
    ImageDraw.Draw(m).ellipse((60, 60, 60 + size, 60 + size), fill=120)
    halo.putalpha(m.filter(ImageFilter.GaussianBlur(34)))
    halo.alpha_composite(out, (60, 60))
    return halo


# =====================================================================================
# data: league form + comparison
# =====================================================================================
def played(m):
    return m.get("hg") is not None and m.get("ag") is not None and str(m.get("hg")) != "" and str(m.get("ag")) != ""


def team_stats(tid, D, before):
    fx = [f for f in D.get("fixtures", []) if played(f) and (f.get("date") or "") < before and tid in (f["home"], f["away"])]
    fx.sort(key=lambda f: (f.get("date") or "", f.get("time") or ""))
    st = dict(p=0, w=0, d=0, l=0, gf=0, ga=0, pts=0, form=[])
    for f in fx:
        mine, theirs = (int(f["hg"]), int(f["ag"])) if f["home"] == tid else (int(f["ag"]), int(f["hg"]))
        st["p"] += 1
        st["gf"] += mine
        st["ga"] += theirs
        r = "W" if mine > theirs else "L" if mine < theirs else "D"
        st[r.lower()] += 1
        st["pts"] += 3 if r == "W" else 1 if r == "D" else 0
        st["form"].append(r)
    st["gd"] = st["gf"] - st["ga"]
    return st


def league_table(D, before):
    rows = []
    for t in D["teams"]:
        s = team_stats(t["id"], D, before)
        s["id"], s["name"] = t["id"], t["name"]
        rows.append(s)
    rows.sort(key=lambda s: (-s["pts"], -s["gd"], -s["gf"], s["name"]))
    for i, r in enumerate(rows):
        r["pos"] = i + 1
    return {r["id"]: r for r in rows}, len(rows)


def streak(form):
    """-> (screen label, spoken phrase)"""
    if not form:
        return "NO GAMES YET", "haven't played a league game yet"
    n = len(form)
    run = lambda ok: next((i for i, r in enumerate(reversed(form)) if not ok(r)), n)
    wins, unb, los, wl = run(lambda r: r == "W"), run(lambda r: r != "L"), run(lambda r: r == "L"), run(lambda r: r != "W")
    if wins >= 2:
        return "WON LAST %d" % wins, "have won their last %d" % wins
    if unb >= 2:
        return "UNBEATEN IN %d" % unb, "are unbeaten in their last %d" % unb
    if los >= 2:
        return "LOST LAST %d" % los, "have lost their last %d" % los
    if wl >= 3:
        return "WINLESS IN %d" % wl, "are winless in their last %d" % wl
    r = form[-1]
    return {"W": ("WON LAST GAME", "won their last game"), "D": ("DREW LAST GAME", "drew their last game"),
            "L": ("LOST LAST GAME", "lost their last game")}[r]


def build_edges(a, b):
    """Head-to-head rows: (label, a_value, b_value, lower_is_better)"""
    return [("POINTS", a["pts"], b["pts"], False), ("WINS", a["w"], b["w"], False),
            ("GOALS SCORED", a["gf"], b["gf"], False), ("GOALS CONCEDED", a["ga"], b["ga"], True),
            ("GOAL DIFFERENCE", a["gd"], b["gd"], False)]


def edge_winner(av, bv, low):
    if av == bv:
        return 0
    return (1 if av < bv else -1) if low else (1 if av > bv else -1)


# =====================================================================================
# plan the video: scenes + narration + sound cues
# =====================================================================================
class Scene:
    def __init__(self, kind, texts, min_dur, **kw):
        self.kind, self.texts, self.min_dur, self.kw = kind, texts, min_dur, kw
        self.dur, self.cues, self.sfx, self.voice = min_dur, {}, [], []  # voice: [(start_in_scene, np.array)]
        self.t0 = 0.0


def est_len(text):
    return 0.42 * len(text.split()) + 0.4


def match_context(m, D, table, nteams, crests_cache, args):
    A, B = next(t for t in D["teams"] if t["id"] == m["home"]), next(t for t in D["teams"] if t["id"] == m["away"])
    sa, sb = table[A["id"]], table[B["id"]]
    return dict(m=m, A=A, B=B, sa=sa, sb=sb, n=nteams)


def form_sentence(team, st, nteams):
    nm = spoken_name(team["name"])
    if st["p"] == 0:
        return "%s haven't played a league game yet." % nm
    lab, ph = streak(st["form"])
    return "%s are %s in the league on %d point%s. They %s." % (nm, SPOKEN_ORD.get(st["pos"], ordinal(st["pos"])), st["pts"], "" if st["pts"] == 1 else "s", ph)


def edge_sentences(ctx):
    a, b, sa, sb = spoken_name(ctx["A"]["name"]), spoken_name(ctx["B"]["name"]), ctx["sa"], ctx["sb"]
    rows = build_edges(sa, sb)
    wa = sum(1 for _, x, y, low in rows if edge_winner(x, y, low) == 1)
    wb = sum(1 for _, x, y, low in rows if edge_winner(x, y, low) == -1)
    if sa["p"] == 0 and sb["p"] == 0:
        return "Neither side has a league game behind them. This one is wide open."
    if wa == wb:
        s1 = "On paper, it's too close to call."
    else:
        lead, n = (a, wa) if wa > wb else (b, wb)
        s1 = "On paper, %s edge it, winning %d of the 5 categories." % (lead, n)
    gfa, gfb, gaa, gab = sa["gf"], sb["gf"], sa["ga"], sb["ga"]
    if gfa != gfb:
        who, hi, lo = (a, gfa, gfb) if gfa > gfb else (b, gfb, gfa)
        s2 = "%s have the sharper attack, %d goals scored to %d." % (who, hi, lo)
    elif gaa != gab:
        who, v = (a, gaa) if gaa < gab else (b, gab)
        s2 = "%s have the tighter defence, conceding just %d." % (who, v)
    else:
        s2 = "Everything is level. It could go either way."
    return s1 + " " + s2


def plan(D, matches, date_label, args, when="tomorrow"):
    before = matches[0]["date"] if matches[0].get("date") else "9999"
    table, nteams = league_table(D, before)
    scenes = []
    n = len(matches)
    scenes.append(Scene("intro", ["It's Champions League matchday at K South. %s %s. Let's see who comes out on top."
                                  % ("Just one huge match" if n == 1 else "%d huge matches" % n, when if when in ("today", "tomorrow") else "on " + when)], 6.0, date_label=date_label, n=n))
    ctxs = []
    for i, m in enumerate(matches):
        ctx = match_context(m, D, table, nteams, None, args)
        ctx["idx"], ctx["total"] = i, n
        ctxs.append(ctx)
        H_, A_ = spoken_name(ctx["A"]["name"]), spoken_name(ctx["B"]["name"])
        stage = m.get("stage") or "Champions League"
        scenes.append(Scene("fly", ["%s. %s versus %s. Kick-off at %s." % (stage, H_, A_, spoken_time(m.get("time") or ""))], 5.4, ctx=ctx))
        fh = form_sentence(ctx["A"], ctx["sa"], nteams)
        fa = form_sentence(ctx["B"], ctx["sb"], nteams)
        scenes.append(Scene("form", [fh, fa], 7.0, ctx=ctx))
        scenes.append(Scene("compare", [edge_sentences(ctx)], 7.6, ctx=ctx))
    outro = "%d match%s. One trophy. %s, at Embakasi West. Be there." % (n, "" if n == 1 else "es", when.capitalize() if when in ("today", "tomorrow") else "On " + when)
    scenes.append(Scene("outro", [outro], 5.5, ctxs=ctxs, date_label=date_label, when=when))
    return scenes


# =====================================================================================
# scene drawing
# =====================================================================================
class Ctx:
    """Everything the draw functions need (assets, background, stars)."""
    pass


def header(base, t, S, title="K SOUTH CHAMPIONS LEAGUE"):
    a = clamp(t / 0.5)
    spr = text_sprite(title, "head", 40, CYAN, "Bold", track=7)
    blit(base, spr, W / 2, 112, alpha=a)
    if CTX.logo is not None:
        blit(base, CTX.logo_small, 118, 112, alpha=a)
        blit(base, CTX.logo_small, W - 118, 112, alpha=a)
    add_glow_line(base, 168, p=ease_out(prog(t, 0.05, 0.7)), alpha=0.9)


def footer(base, t, text):
    a = clamp(t / 0.6)
    blit(base, text_sprite(text, "body", 30, MUTED, "SemiBold", track=4), W / 2, H - 92, alpha=a)


def draw_intro(base, t, S):
    n = S.kw["n"]
    cx, cy = W / 2, 620
    p = ease_out(prog(t, 0.0, 1.2))
    ring_of_stars(base, cx, cy, 330 * (0.4 + 0.6 * p), t, p=prog(t, 0.0, 1.2), size=26)
    # league crest in the middle of the ring
    if CTX.logo is not None:
        blit(base, CTX.logo_big, cx, cy, alpha=clamp(t / 0.8), scale=0.7 + 0.3 * ease_out_back(prog(t, 0.0, 0.9)))
    # title lines slide up
    for i, (txt, sz, delay) in enumerate((("K SOUTH", 76, 0.7), ("CHAMPIONS", 170, 0.9), ("LEAGUE", 170, 1.1))):
        pp = ease_out(prog(t, delay, 0.7))
        y = [1030, 1160, 1330][i]
        if i == 0:
            spr = text_sprite(txt, "head", sz, CYAN, "Bold", track=22)
        else:
            spr = text_sprite(txt, "head", sz, WHITE, "Black", track=8, glow=(127, 212, 255), grad=[WHITE, ICE, CYAN])
        blit(base, spr, cx, y + (1 - pp) * 90, alpha=pp)
    # matchday chip
    pp = ease_out(prog(t, 2.0, 0.6))
    chip = rounded_rect_sprite(720, 96, 48, CARD, outline=LINE, ow=3)
    blit(base, chip, cx, 1560 + (1 - pp) * 40, alpha=pp)
    lab = "MATCHDAY  ·  %s  ·  %d MATCH%s" % (S.kw["date_label"], n, "" if n == 1 else "ES")
    blit(base, text_sprite(lab, "head", 40, WHITE, "Bold", track=4), cx, 1558 + (1 - pp) * 40, alpha=pp)
    add_glow_line(base, 1760, p=ease_out(prog(t, 0.2, 1.0)))


def stage_chip(base, t0, t, stage, y=262):
    pp = ease_out(prog(t, t0, 0.5))
    spr = text_sprite(stage.upper(), "head", 54, WHITE, "ExtraBold", track=8)
    chip = rounded_rect_sprite(spr.width + 70, 84, 42, CARD, outline=CYAN, ow=3)
    blit(base, chip, W / 2, y + (1 - pp) * -30, alpha=pp)
    blit(base, spr, W / 2, y - 2 + (1 - pp) * -30, alpha=pp)


def fly_pos(p, start, end, arc=0.0):
    e = ease_out_back(p, 1.1) if p < 1 else 1
    x = lerp(start[0], end[0], clamp(e, 0, 1.08))
    y = lerp(start[1], end[1], clamp(e, 0, 1.08)) - math.sin(clamp(p, 0, 1) * math.pi) * arc
    return x, y


def draw_crest_flying(base, spr, t, t0, dur, start, end, scale_end=1.0, arc=0.0, trail=True):
    p = prog(t, t0, dur)
    if t < t0:
        return
    x, y = fly_pos(p, start, end, arc)
    ang = (1 - ease_out(p)) * (-25 if start[0] < end[0] else 25)
    if trail and p < 0.98:
        for k in range(1, 5):
            pk = clamp(p - k * 0.035)
            xk, yk = fly_pos(pk, start, end, arc)
            blit(base, spr, xk, yk, alpha=0.20 / k * (1 - p), scale=scale_end * (1 - 0.04 * k))
    blit(base, spr, x, y, alpha=clamp(p * 6), scale=scale_end * (0.6 + 0.4 * ease_out(p)), angle=ang)


def draw_fly(base, t, S):
    ctx = S.kw["ctx"]
    header(base, t, S)
    m = ctx["m"]
    stage_chip(base, 0.1, t, m.get("stage") or "Champions League")
    ca, cb = CTX.crest(ctx["A"], 400), CTX.crest(ctx["B"], 400)
    ya = 800
    ex = 290
    draw_crest_flying(base, ca, t, 0.3, 0.95, (-260, ya), (W / 2 - ex, ya), 1.0, arc=60)
    draw_crest_flying(base, cb, t, 0.3, 0.95, (W + 260, ya), (W / 2 + ex, ya), 1.0, arc=60)
    # VS slam at the moment they land
    tv = 1.35
    if t >= tv:
        p = prog(t, tv, 0.45)
        sh = prog(t, tv, 0.9)
        if sh < 1:  # shockwave ring
            r = 40 + 420 * ease_out(sh)
            ring = Image.new("RGBA", (int(r * 2 + 20), int(r * 2 + 20)), (0, 0, 0, 0))
            ImageDraw.Draw(ring).ellipse((10, 10, r * 2 + 10, r * 2 + 10), outline=CYAN + (int(220 * (1 - sh)),), width=int(10 * (1 - sh)) + 2)
            blit(base, ring, W / 2, ya)
        blit(base, text_sprite("VS", "head", 150, WHITE, "Black", track=6, glow=(127, 212, 255), grad=[WHITE, CYAN]), W / 2, ya, alpha=clamp(p * 4),
             scale=lerp(2.4, 1.0, ease_out_back(p, 2.0)))
        if t < tv + 0.18:  # screen flash
            fl = Image.new("RGBA", (W, H), (200, 235, 255, int(90 * (1 - (t - tv) / 0.18))))
            base.paste(fl, (0, 0), fl)
    # names
    for i, (tm, sx) in enumerate(((ctx["A"], -1), (ctx["B"], 1))):
        pp = ease_out(prog(t, 1.5 + i * 0.1, 0.6))
        nm = tm["name"].upper()
        sz = 82 if len(nm) <= 12 else 66
        spr = text_sprite(nm, "head", sz, WHITE, "Black", track=3)
        blit(base, spr, W / 2 + sx * ex, 1075 + (1 - pp) * 50, alpha=pp)
    # kick-off panel
    pp = ease_out(prog(t, 2.2, 0.7))
    panel = rounded_rect_sprite(840, 340, 36, CARD, outline=LINE, ow=3, alpha=235)
    blit(base, panel, W / 2, 1430 + (1 - pp) * 80, alpha=pp)
    tm = m.get("time") or "TBC"
    blit(base, text_sprite("KICK-OFF", "head", 40, CYAN, "Bold", track=10), W / 2, 1320 + (1 - pp) * 80, alpha=pp)
    blit(base, text_sprite(tm, "head", 150, WHITE, "Black", track=4, glow=(127, 212, 255)), W / 2, 1430 + (1 - pp) * 80, alpha=pp)
    blit(base, text_sprite((m.get("venue") or "Embakasi West").upper(), "body", 28, MUTED, "SemiBold", track=5), W / 2, 1545 + (1 - pp) * 80, alpha=pp)
    footer(base, t, "MATCH %d OF %d" % (ctx["idx"] + 1, ctx["total"]))


def pips(base, t, t0, form, cx, y, size=62, gap=14):
    """Last-5 form circles pop in one by one."""
    last = form[-5:]
    slots = 5
    total = slots * size + (slots - 1) * gap
    x0 = cx - total / 2 + size / 2
    for i in range(slots):
        r = last[i] if i < len(last) else None
        pp = ease_out_back(prog(t, t0 + i * 0.28, 0.35), 2.2)
        key = ("pip", r, size)
        if key not in _sprite_cache:
            im = Image.new("RGBA", (size + 8, size + 8), (0, 0, 0, 0))
            d = ImageDraw.Draw(im)
            col = {"W": C_W, "D": C_D, "L": C_L}.get(r, LINE)
            if r:
                d.ellipse((4, 4, size + 4, size + 4), fill=col + (255,))
                d.text(((size + 8) / 2, (size + 8) / 2 + 2), r, font=font("head", int(size * .72)), fill=(8, 14, 50) if r != "L" else WHITE, anchor="mm")
            else:
                d.ellipse((4, 4, size + 4, size + 4), outline=LINE + (255,), width=4)
            _sprite_cache[key] = im
        blit(base, _sprite_cache[key], x0 + i * (size + gap), y, alpha=clamp(pp * 3), scale=max(0.01, pp))


def count_text(base, t, t0, value, cx, y, size, fill=WHITE, prefix="", suffix="", dur=0.8):
    v = int(round(value * ease_out(prog(t, t0, dur))))
    pp = ease_out(prog(t, t0, 0.3))
    blit(base, text_sprite("%s%d%s" % (prefix, v, suffix), "head", size, fill, "Black", track=2), cx, y, alpha=pp)


def draw_form(base, t, S):
    ctx = S.kw["ctx"]
    header(base, t, S)
    blit(base, text_sprite("LEAGUE FORM", "head", 96, WHITE, "Black", track=10, glow=(127, 212, 255), grad=[WHITE, ICE, CYAN]), W / 2, 285,
         alpha=ease_out(prog(t, 0.1, 0.5)))
    cues = S.cues
    for side, (tm, st, cx) in enumerate(((ctx["A"], ctx["sa"], 285), (ctx["B"], ctx["sb"], W - 285))):
        t0 = 0.3 if side == 0 else cues.get("away", 3.4)
        cr = CTX.crest(tm, 300)
        start = (-250 if side == 0 else W + 250, 520)
        draw_crest_flying(base, cr, t, t0, 0.9, start, (cx, 560), 0.78, arc=50)
        pp = ease_out(prog(t, t0 + 0.55, 0.5))
        card = rounded_rect_sprite(500, 1040, 40, CARD, outline=LINE, ow=3, alpha=215)
        blit(base, card, cx, 1215, alpha=pp * 0.9)
        nm = tm["name"].upper()
        blit(base, text_sprite(nm, "head", 62 if len(nm) <= 12 else 50, WHITE, "Black", track=2), cx, 800 + (1 - pp) * 30, alpha=pp)
        # position
        blit(base, text_sprite("LEAGUE POSITION", "body", 24, MUTED, "SemiBold", track=3), cx, 905, alpha=pp)
        if st["p"]:
            count_text(base, t, t0 + 0.8, st["pos"], cx - 18, 1010, 190, CYAN, suffix="")
            suf = ordinal(st["pos"])[-2:]
            blit(base, text_sprite(suf.upper(), "head", 60, CYAN, "Black"), cx + 64 + (len(str(st["pos"])) - 1) * 40, 965, alpha=ease_out(prog(t, t0 + 1.0, 0.4)))
        else:
            blit(base, text_sprite("—", "head", 190, MUTED, "Black"), cx, 1010, alpha=pp)
        # record
        rec = [("W", st["w"], C_W), ("D", st["d"], C_D), ("L", st["l"], C_L)]
        for j, (lab, v, col) in enumerate(rec):
            x = cx - 150 + j * 150
            pj = ease_out(prog(t, t0 + 1.2 + j * 0.12, 0.4))
            blit(base, text_sprite(str(v), "head", 96, WHITE, "Black"), x, 1150 + (1 - pj) * 30, alpha=pj)
            blit(base, text_sprite(lab, "head", 34, col, "Black", track=4), x, 1218, alpha=pj)
        # pips
        blit(base, text_sprite("LAST 5", "body", 24, MUTED, "SemiBold", track=4), cx, 1300, alpha=pp)
        pips(base, t, t0 + 1.4, st["form"], cx, 1370, size=62, gap=14)
        # streak + goals
        lab, _ = streak(st["form"])
        ps = ease_out(prog(t, t0 + 2.9, 0.5))
        sp = text_sprite(lab, "head", 44, GOLD, "ExtraBold", track=3)
        blit(base, rounded_rect_sprite(sp.width + 52, 74, 37, (40, 38, 20), outline=GOLD, ow=2), cx, 1490, alpha=ps * 0.9)
        blit(base, sp, cx, 1489, alpha=ps)
        blit(base, text_sprite("GOALS  %d - %d" % (st["gf"], st["ga"]), "body", 28, ICE, "SemiBold", track=3), cx, 1590, alpha=ps)
        blit(base, text_sprite("%d PTS" % st["pts"], "head", 56, WHITE, "Black", track=3), cx, 1675, alpha=ps)
    footer(base, t, "K SOUTH LEAGUE  ·  SEASON FORM")


def draw_compare(base, t, S):
    ctx = S.kw["ctx"]
    header(base, t, S)
    A, B, sa, sb = ctx["A"], ctx["B"], ctx["sa"], ctx["sb"]
    blit(base, text_sprite("HEAD TO HEAD", "head", 96, WHITE, "Black", track=10, glow=(127, 212, 255), grad=[WHITE, ICE, CYAN]), W / 2, 285, alpha=ease_out(prog(t, 0.1, 0.5)))
    # crests fly up to the two ends
    ya = 520
    xa, xb = 250, W - 250
    draw_crest_flying(base, CTX.crest(A, 300), t, 0.2, 0.8, (-250, ya + 120), (xa, ya), 0.8, arc=40)
    draw_crest_flying(base, CTX.crest(B, 300), t, 0.2, 0.8, (W + 250, ya + 120), (xb, ya), 0.8, arc=40)
    for tm, x in ((A, xa), (B, xb)):
        pp = ease_out(prog(t, 0.9, 0.5))
        nm = tm["name"].upper()
        blit(base, text_sprite(nm, "head", 52 if len(nm) <= 12 else 42, WHITE, "Black", track=2), x, 712, alpha=pp)
    blit(base, text_sprite("VS", "head", 90, CYAN, "Black", track=4, glow=(127, 212, 255)), W / 2, ya, alpha=ease_out(prog(t, 0.6, 0.4)))
    rows = build_edges(sa, sb)
    y0, gap = 840, 178
    cxm = W / 2
    half = 330  # max bar length either side
    score_a = score_b = 0
    for i, (lab, av, bv, low) in enumerate(rows):
        ti = 1.3 + i * 0.75
        pp = ease_out(prog(t, ti, 0.45))
        y = y0 + i * gap
        blit(base, text_sprite(lab, "head", 40, MUTED, "Bold", track=7), cxm, y - 52, alpha=pp)
        w = edge_winner(av, bv, low)
        mx = max(abs(av), abs(bv), 1)
        for side, v, tm in ((-1, av, A), (1, bv, B)):
            ln = half * (abs(v) / mx) * ease_out(prog(t, ti + 0.1, 0.8))
            win = (w == 1 and side == -1) or (w == -1 and side == 1)
            col = CYAN if win else (63, 84, 190)
            if ln > 2:
                bar = rounded_rect_sprite(max(8, int(ln)), 34, 17, col)
                blit(base, bar, cxm + side * (14 + ln / 2), y + 6, alpha=pp)
            vs = ("%+d" % v) if lab == "GOAL DIFFERENCE" else str(v)
            blit(base, text_sprite(vs, "head", 78 if win else 64, WHITE if win else ICE, "Black"), cxm + side * 450, y + 4, alpha=pp * (1 if win else 0.75))
        blit(base, text_sprite("|", "head", 50, LINE, "Black"), cxm, y + 6, alpha=pp * 0.6)
    # verdict banner
    for i, (lab, av, bv, low) in enumerate(rows):
        w = edge_winner(av, bv, low)
        score_a += w == 1
        score_b += w == -1
    tv = 1.3 + 5 * 0.75 + 0.4
    pv = ease_out_back(prog(t, tv, 0.6), 1.6)
    if score_a == score_b:
        verdict, vcol = "TOO CLOSE TO CALL", GOLD
    else:
        lead = A if score_a > score_b else B
        verdict, vcol = "EDGE: %s" % lead["name"].upper(), CYAN
    vs = text_sprite(verdict, "head", 70, WHITE, "Black", track=4, glow=vcol)
    banner = rounded_rect_sprite(min(1000, vs.width + 120), 130, 65, CARD, outline=vcol, ow=4)
    pulse = 1 + 0.025 * math.sin(max(0, t - tv) * 6)
    blit(base, banner, W / 2, 1780, alpha=clamp(pv), scale=max(0.01, pv) * pulse)
    blit(base, vs, W / 2, 1778, alpha=clamp(pv), scale=max(0.01, pv) * pulse)


def draw_outro(base, t, S):
    header(base, t, S)
    blit(base, text_sprite(S.kw["date_label"].upper(), "head", 60, CYAN, "Bold", track=12), W / 2, 290, alpha=ease_out(prog(t, 0.1, 0.5)))
    blit(base, text_sprite(S.kw["when"].upper(), "head", 200 if len(S.kw["when"]) < 9 else 170, WHITE, "Black", track=6, glow=(127, 212, 255), grad=[WHITE, ICE, CYAN]), W / 2, 450,
         alpha=ease_out(prog(t, 0.0, 0.6)), scale=lerp(1.25, 1, ease_out(prog(t, 0.0, 0.6))))
    ctxs = S.kw["ctxs"]
    n = len(ctxs)
    ytop, step = 660, min(300, 880 // max(1, n))
    for i, c in enumerate(ctxs):
        t0 = 0.7 + i * 0.45
        pp = ease_out(prog(t, t0, 0.6))
        y = ytop + i * step + step / 2 - 20
        blit(base, rounded_rect_sprite(980, step - 36, 40, CARD, outline=LINE, ow=3, alpha=225), W / 2 + (1 - pp) * (-700 if i % 2 == 0 else 700), y, alpha=pp)
        off = (1 - pp) * (-700 if i % 2 == 0 else 700)
        blit(base, CTX.crest(c["A"], 170), 175 + off, y, scale=0.62, alpha=pp)
        blit(base, CTX.crest(c["B"], 170), W - 175 + off, y, scale=0.62, alpha=pp)
        blit(base, text_sprite(c["m"].get("time") or "TBC", "head", 96, WHITE, "Black", track=3, glow=(127, 212, 255)), W / 2 + off, y - 30, alpha=pp)
        nm = "%s  v  %s" % (c["A"].get("short") or c["A"]["name"], c["B"].get("short") or c["B"]["name"])
        blit(base, text_sprite(nm.upper(), "head", 42, CYAN, "Bold", track=4), W / 2 + off, y + 62, alpha=pp)
    pp = ease_out(prog(t, 0.7 + n * 0.45 + 0.2, 0.6))
    blit(base, text_sprite("EMBAKASI WEST  ·  SEVEN A SIDE", "body", 32, MUTED, "SemiBold", track=5), W / 2, 1640, alpha=pp)
    blit(base, text_sprite("BE THERE", "head", 150, WHITE, "Black", track=10, glow=(127, 212, 255), grad=[WHITE, CYAN]), W / 2, 1760, alpha=pp,
         scale=1 + 0.03 * math.sin(t * 5))
    add_glow_line(base, 1850, alpha=pp)


DRAW = dict(intro=draw_intro, fly=draw_fly, form=draw_form, compare=draw_compare, outro=draw_outro)


# =====================================================================================
# sound: synthesised ambient bed + whooshes / hits, narration (Kokoro, optional)
# =====================================================================================
def lowpass(x, cutoff):
    from scipy.signal import butter, lfilter
    b, a = butter(2, cutoff / (SR / 2), "low")
    return lfilter(b, a, x)


def bandpass(x, lo, hi):
    from scipy.signal import butter, lfilter
    b, a = butter(2, [lo / (SR / 2), hi / (SR / 2)], "band")
    return lfilter(b, a, x)


def synth_whoosh(dur=0.9, rising=True):
    n = int(SR * dur)
    noise = np.random.default_rng(1).standard_normal(n)
    out = np.zeros(n)
    for k in range(6):  # sweep a band-pass by chunks
        s, e = k * n // 6, (k + 1) * n // 6
        f = 300 + (3200 * (k / 5.0) if rising else 3500 - 3200 * (k / 5.0))
        out[s:e] = bandpass(noise, f * 0.6, f * 1.4)[s:e]
    env = np.sin(np.linspace(0, np.pi, n)) ** 2
    return out * env * 0.5


def synth_hit(dur=1.1):
    n = int(SR * dur)
    t = np.arange(n) / SR
    boom = np.sin(2 * np.pi * (48 + 90 * np.exp(-t * 14)) * t) * np.exp(-t * 3.2)
    snap = bandpass(np.random.default_rng(2).standard_normal(n), 1200, 6000) * np.exp(-t * 22) * 0.5
    return (boom * 0.9 + snap) * 0.9


def synth_ping(freq=880, dur=0.25):
    n = int(SR * dur)
    t = np.arange(n) / SR
    return (np.sin(2 * np.pi * freq * t) + 0.4 * np.sin(2 * np.pi * freq * 2 * t)) * np.exp(-t * 14) * 0.25


def synth_bed(dur):
    """Ambient pad + soft four-on-the-floor pulse, ~100 bpm, a small stadium-anthem feel."""
    n = int(SR * dur)
    t = np.arange(n) / SR
    pad = np.zeros(n)
    for f in (110.0, 164.81, 220.0, 261.63, 329.63):  # A minor add9-ish
        for det in (-0.4, 0.0, 0.5):
            pad += np.sin(2 * np.pi * (f + det) * t + f) * 0.05
    pad *= 0.65 + 0.35 * np.sin(2 * np.pi * 0.08 * t)
    pad = lowpass(pad, 1400)
    bpm = 100
    beat = 60 / bpm
    kick = np.zeros(n)
    hat = np.zeros(n)
    kt = np.arange(int(SR * 0.35)) / SR
    k1 = np.sin(2 * np.pi * (46 + 85 * np.exp(-kt * 22)) * kt) * np.exp(-kt * 9)
    rng = np.random.default_rng(5)
    h1 = bandpass(rng.standard_normal(int(SR * 0.06)), 6000, 12000) * np.exp(-np.arange(int(SR * 0.06)) / SR * 70)
    b = 0
    while b * beat < dur - 0.4:
        s = int(b * beat * SR)
        kick[s:s + len(k1)] += k1[:max(0, n - s)][:len(k1)] if s + len(k1) <= n else k1[:n - s]
        so = int((b + 0.5) * beat * SR)
        if so + len(h1) <= n:
            hat[so:so + len(h1)] += h1 * 0.25
        b += 1
    fade = np.clip(np.minimum(t / 2.0, (dur - t) / 2.5), 0, 1)
    return (pad + kick * 0.30 + hat * 0.35) * fade


def to_stereo(x):
    return np.stack([x, x], 1)


def mix_in(buf, clip, start_s, gain=1.0):
    s = int(start_s * SR)
    if s >= len(buf):
        return
    e = min(len(buf), s + len(clip))
    buf[s:e] += clip[:e - s] * gain


def kokoro_voices(scenes, voice, speed):
    try:
        from kokoro import KPipeline
        import torch  # noqa
        from scipy.signal import resample_poly
    except Exception as e:
        print("  Kokoro not available (%s) - using estimated timings and no voice-over." % e)
        return False
    pipe = KPipeline(lang_code=("b" if voice.startswith("b") else "a"))
    for S in scenes:
        S.voice_clips = []
        for tx in S.texts:
            chunks = [np.asarray(a, dtype=np.float32) for _, _, a in pipe(tx, voice=voice, speed=speed)]
            au = np.concatenate(chunks) if chunks else np.zeros(1, np.float32)
            S.voice_clips.append(resample_poly(au, 147, 80).astype(np.float64))
    return True


def schedule(scenes, have_voice):
    """Work out each scene's duration + where its narration starts. Fills S.dur / S.cues / S.voice / S.sfx."""
    t = 0.0
    for S in scenes:
        clips = getattr(S, "voice_clips", None)
        lens = [len(c) / SR for c in clips] if (have_voice and clips) else [est_len(x) for x in S.texts]
        S.voice = []
        if S.kind == "form":
            s1 = 0.5
            away = max(3.4, s1 + lens[0] + 0.25)
            S.cues["away"] = away
            starts = [s1, away + 0.5]
            end = starts[1] + lens[1]
            S.sfx = [(0.3, "whoosh"), (0.3 + 1.4 + 0.0, "ping"), (1.7, "ping"), (2.0, "ping"), (2.3, "ping"), (2.6, "ping"),
                     (away, "whoosh"), (away + 1.4, "ping"), (away + 1.7, "ping"), (away + 2.0, "ping"), (away + 2.3, "ping"), (away + 2.6, "ping")]
            S.dur = max(S.min_dur, end + 0.9, away + 4.4)
        else:
            starts = [0.55] * len(lens)
            end = starts[0] + lens[0]
            S.dur = max(S.min_dur, end + 0.8)
            if S.kind == "fly":
                S.sfx = [(0.3, "whoosh"), (0.3, "whoosh"), (1.35, "hit")]
            elif S.kind == "compare":
                S.sfx = [(0.2, "whoosh"), (0.2, "whoosh")] + [(1.3 + i * 0.75, "ping") for i in range(5)] + [(1.3 + 5 * 0.75 + 0.4, "hit")]
            elif S.kind == "intro":
                S.sfx = [(0.1, "whoosh"), (0.9, "hit")]
            elif S.kind == "outro":
                S.sfx = [(0.0, "hit")] + [(0.7 + i * 0.45, "whoosh") for i in range(len(S.kw["ctxs"]))]
        if have_voice and clips:
            S.voice = [(s, c) for s, c in zip(starts, clips)]
        S.vstarts = starts
        S.t0 = t
        t += S.dur
    return t


def build_audio(scenes, total, args):
    n = int(SR * (total + 1.0))
    music = np.zeros(n)
    if args.music and os.path.exists(args.music):
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", args.music, "-t", str(total + 1), "-f", "f32le", "-ac", "1", "-ar", str(SR), "-"],
                             capture_output=True).stdout
        m = np.frombuffer(raw, dtype=np.float32).astype(np.float64)[:n]
        music[:len(m)] = m * 0.6
        t = np.arange(n) / SR
        music *= np.clip(np.minimum(t / 1.5, (total - t) / 2.0), 0, 1)
    else:
        music = synth_bed(total + 1.0)
    sfx_bank = {"whoosh": synth_whoosh(), "hit": synth_hit(), "ping": synth_ping()}
    sfx = np.zeros(n)
    for S in scenes:
        for ts, name in S.sfx:
            mix_in(sfx, sfx_bank[name], S.t0 + ts, 0.55 if name != "ping" else 0.8)
    voice = np.zeros(n)
    for S in scenes:
        for st, clip in S.voice:
            mix_in(voice, clip, S.t0 + st, 1.0)
    # duck the music while somebody is talking
    if np.any(voice):
        env = np.abs(voice)
        k = SR // 10
        env = np.convolve(env, np.ones(k) / k, "same")
        duck = 1 - 0.65 * np.clip(env / 0.05, 0, 1)
        duck = np.convolve(duck, np.ones(k * 3) / (k * 3), "same")
        music *= duck
    mix = music * 0.9 + sfx * 0.9 + voice * 1.15
    peak = np.max(np.abs(mix)) or 1
    mix = mix / peak * 0.92
    return (to_stereo(mix) * 32767).astype(np.int16)


# =====================================================================================
# main
# =====================================================================================
CTX = Ctx()


def load_data(args):
    if args.data:
        return json.load(open(args.data, encoding="utf-8")), args.site or ""
    if args.site:
        if not requests:
            sys.exit("Install requests:  pip install requests")
        r = requests.get(args.site.rstrip("/") + "/api/data", timeout=30)
        r.raise_for_status()
        return r.json(), args.site
    if args.demo:
        p = os.path.join(HERE, "demo_data.json")
        if not os.path.exists(p):
            sys.exit("demo_data.json not found next to the script.")
        return json.load(open(p, encoding="utf-8")), ""
    sys.exit("Tell me where the data is: --site URL, --data file.json or --demo (see --help).")


def find_team(D, key):
    k = key.strip().lower()
    for t in D["teams"]:
        if k in (t["id"].lower(), t["name"].lower(), (t.get("short") or "").lower()):
            return t
    for t in D["teams"]:
        if k in t["name"].lower():
            return t
    sys.exit("No team matches '%s'. Teams: %s" % (key, ", ".join(t["name"] for t in D["teams"])))


def pick_matches(D, args, date):
    if args.pairs:
        times = [x.strip() for x in (args.times or "").split(",")] if args.times else []
        out = []
        for i, pr in enumerate(args.pairs.split(",")):
            a, b = pr.split(":")
            out.append(dict(id="x%d" % i, stage=args.stage or "Champions League", home=find_team(D, a)["id"], away=find_team(D, b)["id"],
                            date=date, time=times[i] if i < len(times) else "", venue="Embakasi West", hg=None, ag=None))
        return out
    ms = [m for m in D.get("cl", []) if m.get("date") == date and m.get("home") and m.get("away")]
    ms.sort(key=lambda m: (m.get("time") or "", m.get("id")))
    if not ms:
        up = sorted({m.get("date") for m in D.get("cl", []) if m.get("date")})
        sys.exit("No Champions League matches found on %s.\nCL match dates on the site: %s\nUse --date, or --pairs to list the matches by hand." % (date, ", ".join(up) or "none"))
    return ms


def main():
    ap = argparse.ArgumentParser(description="K South Champions League matchday hype video")
    ap.add_argument("--site"), ap.add_argument("--data"), ap.add_argument("--demo", action="store_true")
    ap.add_argument("--date"), ap.add_argument("--out", default="ucl_matchday.mp4")
    ap.add_argument("--voice", default="bm_george"), ap.add_argument("--speed", type=float, default=1.0)
    ap.add_argument("--music"), ap.add_argument("--no-audio", action="store_true")
    ap.add_argument("--stills"), ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--badges", help="folder with the team badge PNGs (optional; otherwise downloaded from the site)")
    ap.add_argument("--logo", default=os.path.join(HERE, "ksl_logo.png"))
    ap.add_argument("--pairs"), ap.add_argument("--times"), ap.add_argument("--stage")
    ap.add_argument("--pick", help="only these matches, by their order on the day, e.g. 1,2")
    ap.add_argument("--only-stage", help='only matches of one stage, e.g. "Group A"')
    args = ap.parse_args()

    tz = timezone(timedelta(hours=3))  # Nairobi
    today = datetime.now(tz).strftime("%Y-%m-%d")
    tomorrow = (datetime.now(tz) + timedelta(days=1)).strftime("%Y-%m-%d")
    date = args.date or tomorrow
    D, base_url = load_data(args)
    if not args.date and not args.pairs:
        cl_dates = sorted({m.get("date") for m in D.get("cl", []) if m.get("date") and m.get("home") and m.get("away")})
        if date not in cl_dates:  # nothing tomorrow -> use the nearest matchday from today onwards
            nxt = [d for d in cl_dates if d >= today]
            if nxt:
                date = nxt[0]
                print("No Champions League matches tomorrow (%s) - using the next matchday: %s" % (tomorrow, date))
    matches = pick_matches(D, args, date)
    if args.only_stage:
        matches = [m for m in matches if (m.get("stage") or "").lower() == args.only_stage.lower()] or sys.exit("No matches in stage '%s' on %s." % (args.only_stage, date))
    if args.pick:
        idx = [int(x) for x in args.pick.split(",") if x.strip()]
        matches = [matches[i - 1] for i in idx if 1 <= i <= len(matches)] or sys.exit("--pick: numbers must be between 1 and %d." % len(matches))
    elif len(matches) > 3 and not args.stills:
        print("NOTE: %d matches = a very long video (~%d s). Use --pick 1,2 or --only-stage \"Group A\" for a shorter one." % (len(matches), 35 * len(matches) + 12))
    dobj = datetime.strptime(date, "%Y-%m-%d")
    date_label = dobj.strftime("%a %d %b").upper()
    print("Matchday %s: %d match(es)" % (date, len(matches)))

    # assets
    tmap = {t["id"]: t for t in D["teams"]}
    cache = {}
    CTX.crest = lambda team, size: cache.setdefault((team["id"], size), load_crest(team, base_url, args.badges, size))
    CTX.logo = None
    if os.path.exists(args.logo):
        lg = Image.open(args.logo).convert("RGBA")
        CTX.logo = lg
        CTX.logo_big = lg.resize((int(lg.width * 1.15), int(lg.height * 1.15)), Image.LANCZOS)
        CTX.logo_small = lg.resize((int(lg.width * 0.26), int(lg.height * 0.26)), Image.LANCZOS)
    font_path("head"), font_path("body")  # download fonts now, not mid-render
    for m in matches:
        for key in ("home", "away"):
            for sz in (400, 300, 170):
                CTX.crest(tmap[m[key]], sz)
    bg = make_background()
    stars = Stars()

    when = "today" if date == today else "tomorrow" if date == tomorrow else dobj.strftime("%A")
    scenes = plan(D, matches, date_label, args, when)
    have_voice = False
    if not args.no_audio and not args.stills:
        have_voice = kokoro_voices(scenes, args.voice, args.speed)
    total = schedule(scenes, have_voice)
    print("Video length: %.1fs, %d scenes" % (total, len(scenes)))
    with open(os.path.splitext(args.out)[0] + "_narration.txt", "w", encoding="utf-8") as f:
        for S in scenes:
            f.write("[%s @ %.1fs]\n%s\n\n" % (S.kind, S.t0, "\n".join(S.texts)))

    def frame_at(S, tl, gt):
        base = bg.copy()
        stars.draw(base, gt)
        DRAW[S.kind](base, tl, S)
        # light sweep transition at the start of every scene
        if tl < 0.4:
            p = tl / 0.4
            x = lerp(-300, W + 300, p)
            sw = Image.new("RGBA", (260, H), CYAN + (0,))
            gr = np.tile(np.clip(1 - np.abs(np.linspace(-1, 1, 260)), 0, 1) ** 1.5 * 140 * (1 - p), (H, 1)).astype(np.uint8)
            sw.putalpha(Image.fromarray(gr))
            base.paste(sw, (int(x - 130), 0), sw)
        return base

    if args.stills:
        os.makedirs(args.stills, exist_ok=True)
        for i, S in enumerate(scenes):
            for frac in (0.25, 0.55, 0.95):
                tl = S.dur * frac
                frame_at(S, tl, S.t0 + tl).save(os.path.join(args.stills, "%02d_%s_%d.png" % (i, S.kind, int(frac * 100))))
        print("Stills saved to", args.stills)
        return

    wav_path = os.path.splitext(args.out)[0] + "_audio.wav"
    if not args.no_audio:
        aud = build_audio(scenes, total, args)
        with wave.open(wav_path, "wb") as w_:
            w_.setnchannels(2), w_.setsampwidth(2), w_.setframerate(SR)
            w_.writeframes(aud.tobytes())
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "%dx%d" % (W, H), "-r", str(args.fps), "-i", "-"]
    if not args.no_audio:
        cmd += ["-i", wav_path]
    cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p"]
    if not args.no_audio:
        cmd += ["-c:a", "aac", "-b:a", "192k", "-shortest"]
    cmd += ["-movflags", "+faststart", args.out]
    pr = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    nframes = int(total * args.fps)
    si = 0
    for fi in range(nframes):
        gt = fi / args.fps
        while si < len(scenes) - 1 and gt >= scenes[si + 1].t0:
            si += 1
        S = scenes[si]
        pr.stdin.write(frame_at(S, gt - S.t0, gt).tobytes())
        if fi % args.fps == 0:
            print("\r  rendering %3d%%" % (100 * fi / nframes), end="", flush=True)
    pr.stdin.close()
    pr.wait()
    print("\nDone ->", args.out)
    if not args.no_audio and os.path.exists(wav_path):
        os.remove(wav_path)


if __name__ == "__main__":
    main()
