"""Reusable 30 fps Animated Stickman & Motion-Graphic Data Explainer Engine.

Adapts the visual grammar of top-tier minimalist YouTube data explainers:
  - Pure white matte-paper canvas with smooth radial vignette & fine grain
  - Top-edge chapter progress bar + top-right docked brand badge
  - Smooth horizontal brand carousel transitions with directional motion blur
  - 2x supersampled expressive stickman with idle breathing & blinking
  - Outlined animated horizontal bar charts, Gantt update timelines with red
    dashed "today" marker, modular teardown diagrams, and tiered verdict cards
  - Raw RGBA/RGB frame streaming straight into FFmpeg (no temp PNG bloat)
"""

from __future__ import annotations

import math
import random
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageFont

# ---------------------------------------------------------------------------
# Easing curves & helpers
# ---------------------------------------------------------------------------

def clamp01(x: float) -> float:
    return 0.0 if x < 0.0 else (1.0 if x > 1.0 else x)


def ease_out_cubic(t: float) -> float:
    u = clamp01(t)
    return 1.0 - (1.0 - u) ** 3


def ease_in_out_cubic(t: float) -> float:
    u = clamp01(t)
    return 4.0 * u * u * u if u < 0.5 else 1.0 - ((-2.0 * u + 2.0) ** 3) / 2.0


def ease_out_back(t: float, s: float = 1.45) -> float:
    u = clamp01(t) - 1.0
    return 1.0 + (s + 1.0) * (u ** 3) + s * (u ** 2)


def _lerp_color(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    u = clamp01(t)
    return (
        round(c1[0] + (c2[0] - c1[0]) * u),
        round(c1[1] + (c2[1] - c1[1]) * u),
        round(c1[2] + (c2[2] - c1[2]) * u),
    )


def _lighten(c: tuple[int, int, int], amt: float = 0.25) -> tuple[int, int, int]:
    return _lerp_color(c, (255, 255, 255), amt)


def _darken(c: tuple[int, int, int], amt: float = 0.2) -> tuple[int, int, int]:
    return _lerp_color(c, (15, 20, 28), amt)


# ---------------------------------------------------------------------------
# Fonts (rounded studio marker aesthetic)
# ---------------------------------------------------------------------------

_ROUNDED_FONTS = (
    r"C:\Windows\Fonts\ARLRDBD.TTF",
    r"C:\Windows\Fonts\comicbd.ttf",
    r"C:\Windows\Fonts\segoeuib.ttf",
    "/system/fonts/Roboto-Bold.ttf",
    "/system/fonts/DroidSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Rounded Bold.ttf",
)
_REGULAR_FONTS = (
    r"C:\Windows\Fonts\ARLRDBD.TTF",
    r"C:\Windows\Fonts\segoeui.ttf",
    r"C:\Windows\Fonts\arial.ttf",
    "/system/fonts/Roboto-Regular.ttf",
    "/system/fonts/DroidSans.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
)
_FONT_CACHE: dict[tuple[int, bool], ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}


def load_font(size: int, *, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    key = (size, bold)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    for path in (_ROUNDED_FONTS if bold else _REGULAR_FONTS):
        if Path(path).is_file():
            try:
                font = ImageFont.truetype(path, size=size)
                _FONT_CACHE[key] = font
                return font
            except OSError:
                continue
    font = ImageFont.load_default()
    _FONT_CACHE[key] = font
    return font


def draw_stroked_text(
    draw: ImageDraw.ImageDraw,
    xy: tuple[float, float],
    text: str,
    font: ImageFont.ImageFont,
    fill: tuple[int, int, int],
    *,
    stroke_fill: tuple[int, int, int] = (20, 24, 32),
    stroke_width: int = 3,
    anchor: str | None = None,
) -> None:
    kwargs: dict[str, Any] = {
        "font": font,
        "fill": fill,
        "stroke_width": stroke_width,
        "stroke_fill": stroke_fill,
    }
    if anchor:
        kwargs["anchor"] = anchor
    draw.text(xy, text, **kwargs)


def draw_accent_lines(
    draw: ImageDraw.ImageDraw,
    lines: list[str],
    center_x: float,
    top_y: float,
    font: ImageFont.ImageFont,
    *,
    accent_words: dict[str, tuple[int, int, int]] | None = None,
    default_color: tuple[int, int, int] = (20, 24, 32),
    line_gap: float = 1.28,
    align: str = "center",
    alpha: float = 1.0,
) -> None:
    """Draw multi-line rounded text with colored keyword emphasis."""
    if alpha <= 0.02:
        return
    bg_white = (252, 252, 252)
    accent_map = {k.lower(): v for k, v in (accent_words or {}).items()}
    size = font.size if hasattr(font, "size") else 36
    step = round(size * line_gap)
    space_w = draw.textbbox((0, 0), " ", font=font)[2]
    for row_idx, line in enumerate(lines):
        words = line.split()
        if not words:
            continue
        widths = [draw.textbbox((0, 0), w, font=font)[2] for w in words]
        total_w = sum(widths) + space_w * max(0, len(words) - 1)
        x = (center_x - total_w / 2.0) if align == "center" else center_x
        y = top_y + row_idx * step
        for w, ww in zip(words, widths, strict=True):
            clean = re.sub(r"[^a-z0-9%+]", "", w.lower())
            base_col = accent_map.get(clean, accent_map.get(w.lower().strip(".,?!:;"), default_color))
            col = _lerp_color(bg_white, base_col, alpha) if alpha < 0.99 else base_col
            draw.text((x, y), w, font=font, fill=col)
            x += ww + space_w


# ---------------------------------------------------------------------------
# Matte paper canvas (exact ref luminance vignette + subtle grain)
# ---------------------------------------------------------------------------

def make_paper_background(width: int, height: int, seed: int = 7) -> Image.Image:
    """Pure white center (#FFFFFF) -> #E2E2E2 edges -> #D8D8D8 corners + fine grain."""
    small_w, small_h = 320, 180
    vig = Image.new("L", (small_w, small_h), 255)
    px = vig.load()
    cx, cy = small_w * 0.5, small_h * 0.48
    for y in range(small_h):
        dy = (y - cy) / (small_h * 0.62)
        for x in range(small_w):
            dx = (x - cx) / (small_w * 0.60)
            dist = math.sqrt(dx * dx + dy * dy)
            # Smooth flat white core fading toward ~214 at far corners
            falloff = clamp01((dist - 0.38) / 0.92)
            lum = round(255 - 40 * (falloff ** 1.55))
            px[x, y] = max(210, min(255, lum))
    vig_full = vig.resize((width, height), Image.Resampling.BICUBIC)
    base = Image.merge("RGB", (vig_full, vig_full, vig_full))

    # Subtle tactile matte-paper grain (static per video so zero flicker)
    rng = random.Random(seed)
    gw, gh = width // 2, height // 2
    grain = Image.new("L", (gw, gh))
    grain.putdata([rng.randint(120, 136) for _ in range(gw * gh)])
    grain = grain.resize((width, height), Image.Resampling.BILINEAR).filter(ImageFilter.GaussianBlur(radius=0.5))
    # Blend gentle luminance modulation
    out = Image.new("RGB", (width, height))
    b_data = list(base.getdata())
    g_data = list(grain.getdata())
    out.putdata([
        (
            max(0, min(255, r + (g - 128) // 2)),
            max(0, min(255, gr + (g - 128) // 2)),
            max(0, min(255, b + (g - 128) // 2)),
        )
        for (r, gr, b), g in zip(b_data, g_data, strict=True)
    ])
    return out


# ---------------------------------------------------------------------------
# Brand badge & stylized devices
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class BrandTile:
    key: str
    label: str
    color: tuple[int, int, int]
    accent: tuple[int, int, int]
    screen_top: tuple[int, int, int]
    screen_bot: tuple[int, int, int]


_TILE_CACHE: dict[tuple[str, int, bool, str, bool], Image.Image] = {}
_ICON_CACHE: dict[tuple[str, int, tuple[int, int, int]], Image.Image] = {}


def draw_brand_tile(
    canvas: Image.Image,
    cx: float,
    cy: float,
    size: int,
    tile: BrandTile,
    *,
    show_caption: bool = True,
    badge_symbol: str = "phone",
    shadow: bool = True,
) -> None:
    """Draw a rounded thick-outlined brand tile (cached per size/symbol)."""
    s = max(24, int(size))
    cache_key = (tile.key, s, show_caption, badge_symbol, shadow)
    cached = _TILE_CACHE.get(cache_key)
    if cached is not None:
        canvas.paste(cached, (round(cx - cached.width / 2), round(cy - cached.height / 2)), cached)
        if show_caption:
            cd = ImageDraw.Draw(canvas)
            fc = load_font(max(15, round(s * 0.21)), bold=True)
            cd.text((cx, cy + s * 0.56 + 10), tile.label, font=fc, fill=(20, 24, 32), anchor="mt")
        return
    ss = 2
    ps = s * ss
    pad = 12 * ss
    im = Image.new("RGBA", (ps + pad * 2, ps + pad * 2), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    rad = round(ps * 0.22)
    outline_w = max(4, round(ps * 0.048))
    if shadow:
        sh = Image.new("RGBA", im.size, (0, 0, 0, 0))
        sd = ImageDraw.Draw(sh)
        sd.rounded_rectangle(
            (pad + 3 * ss, pad + 6 * ss, pad + ps + 3 * ss, pad + ps + 6 * ss),
            radius=rad, fill=(0, 0, 0, 62),
        )
        sh = sh.filter(ImageFilter.GaussianBlur(radius=4 * ss))
        im.alpha_composite(sh)

    d.rounded_rectangle(
        (pad, pad, pad + ps, pad + ps),
        radius=rad, fill=tile.color, outline=(22, 24, 30, 255), width=outline_w,
    )
    # Subtle top gloss sheen
    d.rounded_rectangle(
        (pad + outline_w, pad + outline_w, pad + ps - outline_w, pad + round(ps * 0.30)),
        radius=max(6, rad - outline_w), fill=(255, 255, 255, 36),
    )

    if badge_symbol == "battery":
        bx0, by0 = pad + round(ps * 0.28), pad + round(ps * 0.20)
        bx1, by1 = pad + round(ps * 0.72), pad + round(ps * 0.72)
        d.rounded_rectangle((pad + round(ps * 0.40), by0 - round(ps * 0.06), pad + round(ps * 0.60), by0 + 2),
                            radius=4, fill=(235, 240, 245, 255), outline=(22, 24, 30, 255), width=max(2, outline_w // 2))
        d.rounded_rectangle((bx0, by0, bx1, by1), radius=round(ps * 0.06),
                            fill=(245, 250, 245, 255), outline=(22, 24, 30, 255), width=max(3, round(outline_w * 0.7)))
        d.rounded_rectangle((bx0 + round(ps * 0.06), by0 + round(ps * 0.18), bx1 - round(ps * 0.06), by1 - round(ps * 0.06)),
                            radius=4, fill=_lighten(tile.color, 0.15))
    elif badge_symbol == "question":
        fq = load_font(round(ps * 0.56), bold=True)
        draw_stroked_text(d, (pad + ps / 2, pad + ps * 0.42), "?", fq, (255, 255, 255),
                          stroke_fill=(22, 24, 30), stroke_width=max(3, ss * 2), anchor="mm")
    elif badge_symbol == "trophy":
        # Minimalist medal/star circle
        d.ellipse((pad + round(ps * 0.25), pad + round(ps * 0.14), pad + round(ps * 0.75), pad + round(ps * 0.64)),
                  fill=(255, 255, 255, 245), outline=(22, 24, 30, 255), width=max(3, round(outline_w * 0.65)))
        fq = load_font(round(ps * 0.34), bold=True)
        draw_stroked_text(d, (pad + ps / 2, pad + ps * 0.39), "★", fq, (250, 204, 21),
                          stroke_fill=(22, 24, 30), stroke_width=max(2, ss), anchor="mm")
    else:
        # Clean stylized phone silhouette inside the tile
        pw = round(ps * 0.42)
        ph = round(ps * 0.64)
        px0 = pad + (ps - pw) // 2
        py0 = pad + round(ps * 0.10)
        d.rounded_rectangle(
            (px0, py0, px0 + pw, py0 + ph),
            radius=round(pw * 0.18),
            fill=(248, 250, 252, 255),
            outline=(22, 24, 30, 255),
            width=max(3, round(outline_w * 0.68)),
        )
        inset = max(4, round(pw * 0.10))
        d.rounded_rectangle(
            (px0 + inset, py0 + inset, px0 + pw - inset, py0 + ph - inset),
            radius=round(pw * 0.10),
            fill=tile.screen_top,
        )
        # Wave fill inside mini-screen
        d.chord(
            (px0 + inset - round(pw * 0.3), py0 + round(ph * 0.48), px0 + pw + round(pw * 0.25), py0 + ph + round(ph * 0.3)),
            start=180, end=360, fill=tile.screen_bot,
        )
        # Top pill cutout
        nw = round(pw * 0.28)
        d.rounded_rectangle(
            (pad + ps // 2 - nw // 2, py0 + inset + 3, pad + ps // 2 + nw // 2, py0 + inset + max(5, round(pw * 0.11))),
            radius=4, fill=(22, 24, 30, 255),
        )

    # White-stroked compact brand label anchored inside tile bottom
    f_in = load_font(max(12, round(ps * 0.175)), bold=True)
    draw_stroked_text(
        d, (pad + ps / 2, pad + ps * 0.85), tile.label, f_in,
        (255, 255, 255), stroke_fill=(18, 22, 30), stroke_width=max(2, round(ss * 2.1)), anchor="mm",
    )

    down = im.resize((s + 24, s + 24), Image.Resampling.LANCZOS)
    _TILE_CACHE[cache_key] = down
    canvas.paste(down, (round(cx - down.width / 2), round(cy - down.height / 2)), down)

    if show_caption:
        cd = ImageDraw.Draw(canvas)
        fc = load_font(max(15, round(s * 0.21)), bold=True)
        cd.text((cx, cy + s * 0.56 + 10), tile.label, font=fc, fill=(20, 24, 32), anchor="mt")


def draw_hero_phone(
    canvas: Image.Image, cx: float, cy: float, width_px: int, tile: BrandTile,
    *, subtitle: str = "", blur_v: float = 0.0,
) -> None:
    """Draw a bold thick-outlined stylized smartphone with gradient wave wallpaper."""
    ss = 2
    pw = round(width_px * ss)
    ph = round(pw * 1.92)
    pad = 24 * ss
    im = Image.new("RGBA", (pw + pad * 2, ph + pad * 2), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)

    # Drop shadow
    sh = Image.new("RGBA", im.size, (0, 0, 0, 0))
    sd = ImageDraw.Draw(sh)
    sd.rounded_rectangle(
        (pad + 6 * ss, pad + 12 * ss, pad + pw + 6 * ss, pad + ph + 12 * ss),
        radius=round(pw * 0.16), fill=(0, 0, 0, 52),
    )
    sh = sh.filter(ImageFilter.GaussianBlur(radius=9 * ss))
    im.alpha_composite(sh)

    # Titanium/dark outer body frame + subtle hardware side buttons
    rad = round(pw * 0.15)
    btn_col = (140, 148, 162, 255)
    d.rounded_rectangle((pad - 7 * ss, pad + round(ph * 0.22), pad + 4 * ss, pad + round(ph * 0.30)), radius=4 * ss, fill=btn_col)
    d.rounded_rectangle((pad - 7 * ss, pad + round(ph * 0.33), pad + 4 * ss, pad + round(ph * 0.41)), radius=4 * ss, fill=btn_col)
    d.rounded_rectangle((pad + pw - 4 * ss, pad + round(ph * 0.26), pad + pw + 7 * ss, pad + round(ph * 0.37)), radius=4 * ss, fill=btn_col)
    d.rounded_rectangle(
        (pad, pad, pad + pw, pad + ph),
        radius=rad, fill=(205, 212, 222, 255), outline=(22, 24, 30, 255), width=max(6, round(pw * 0.032)),
    )
    # Inner screen bezel
    bez = round(pw * 0.055)
    sx0, sy0, sx1, sy1 = pad + bez, pad + bez, pad + pw - bez, pad + ph - bez
    srad = round(pw * 0.115)
    sw, sh_px = sx1 - sx0, sy1 - sy0
    # Vertical gradient wallpaper
    grad = Image.new("RGBA", (sw, sh_px), (0, 0, 0, 255))
    gp = ImageDraw.Draw(grad)
    for y in range(sh_px):
        u = y / max(1, sh_px - 1)
        col = _lerp_color(tile.screen_top, tile.screen_bot, u)
        gp.line((0, y, sw, y), fill=(*col, 255))
    # Smooth decorative waves
    gp.ellipse((-sw * 0.35, sh_px * 0.28, sw * 1.15, sh_px * 0.92), fill=(*_lighten(tile.screen_top, 0.22), 75))
    gp.ellipse((sw * 0.05, sh_px * 0.56, sw * 1.55, sh_px * 1.25), fill=(*_lighten(tile.screen_bot, 0.20), 90))
    # Diagonal sheen
    gp.polygon([(0, 0), (sw * 0.65, 0), (0, sh_px * 0.55)], fill=(255, 255, 255, 32))

    mask = Image.new("L", (sw, sh_px), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, sw, sh_px), radius=srad, fill=255)
    im.paste(grad, (sx0, sy0), mask)
    d.rounded_rectangle((sx0, sy0, sx1, sy1), radius=srad, outline=(22, 24, 30, 255), width=max(4, round(pw * 0.018)))

    # Dynamic pill / camera cutout
    nw, nh = round(pw * 0.26), round(pw * 0.068)
    d.rounded_rectangle(
        (pad + pw // 2 - nw // 2, sy0 + round(pw * 0.045), pad + pw // 2 + nw // 2, sy0 + round(pw * 0.045) + nh),
        radius=nh // 2, fill=(18, 20, 26, 255),
    )
    # Home indicator pill
    hw = round(pw * 0.34)
    d.rounded_rectangle(
        (pad + pw // 2 - hw // 2, sy1 - round(pw * 0.065), pad + pw // 2 + hw // 2, sy1 - round(pw * 0.042)),
        radius=6, fill=(255, 255, 255, 195),
    )

    down = im.resize((width_px + 48, round(width_px * 1.92) + 48), Image.Resampling.LANCZOS)
    if blur_v > 0.6:
        down = _vertical_motion_blur(down, blur_v)
    canvas.paste(down, (round(cx - down.width / 2), round(cy - down.height / 2)), down)

    if subtitle is not None:
        cd = ImageDraw.Draw(canvas)
        f_brand = load_font(max(36, round(width_px * 0.25)), bold=True)
        brand_y = cy + (width_px * 1.92) / 2 + 24
        draw_stroked_text(cd, (cx, brand_y), tile.label, f_brand, _lighten(tile.color, 0.10),
                          stroke_fill=(20, 24, 32), stroke_width=4, anchor="mt")
        if subtitle:
            f_sub = load_font(max(18, round(width_px * 0.118)), bold=False)
            cd.text((cx, brand_y + round(width_px * 0.29) + 6), subtitle, font=f_sub, fill=(45, 52, 66), anchor="mt")


# ---------------------------------------------------------------------------
# Expressive 2x supersampled stickman character
# ---------------------------------------------------------------------------

def draw_stickman(
    canvas: Image.Image,
    cx: float,
    feet_y: float,
    height_px: int,
    *,
    pose: str = "think",
    t: float = 0.0,
    accent: tuple[int, int, int] = (37, 99, 235),
) -> None:
    """Clean expressive minimalist stickman (think / point / shrug / surprise / happy)."""
    ss = 2
    h = round(height_px * ss)
    w = round(h * 0.72)
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    ink = (26, 28, 34, 255)
    lw = max(4, round(h * 0.011))

    # Gentle alive breathing bob
    bob = math.sin(t * 2.6) * (h * 0.006)
    head_r = round(h * 0.095)
    mid_x = w * 0.48
    head_cy = round(h * 0.145 + bob)
    neck_y = head_cy + head_r
    hip_y = round(h * 0.56 + bob * 0.35)
    foot_y = round(h * 0.955)

    # Head + crisp white fill
    d.ellipse(
        (mid_x - head_r, head_cy - head_r, mid_x + head_r, head_cy + head_r),
        fill=(255, 255, 255, 255), outline=ink, width=lw,
    )
    # 3 expressive tiny hair tufts (just like ref!)
    for angle_deg, length in ((-110, 0.30), (-88, 0.38), (-64, 0.28)):
        ang = math.radians(angle_deg)
        sx = mid_x + math.cos(ang) * head_r * 0.92
        sy = head_cy + math.sin(ang) * head_r * 0.92
        ex = sx + math.cos(ang - 0.12) * head_r * length
        ey = sy + math.sin(ang - 0.12) * head_r * length
        d.line((sx, sy, ex, ey), fill=ink, width=max(3, lw - 1))

    # Natural blink every ~3.2s
    blink = (t % 3.2) > 3.06
    eye_y = head_cy - head_r * 0.08
    eye_dx = head_r * 0.32
    if blink:
        for side in (-1, 1):
            ex = mid_x + side * eye_dx
            d.line((ex - head_r * 0.12, eye_y, ex + head_r * 0.12, eye_y), fill=ink, width=max(3, lw - 1))
    else:
        er = max(3, round(head_r * 0.10))
        for side in (-1, 1):
            ex = mid_x + side * eye_dx
            d.ellipse((ex - er, eye_y - er, ex + er, eye_y + er), fill=ink)

    # Eyebrows & mouth matched to pose
    if pose == "think":
        # Curious slight upward-right gaze + relaxed arched eyebrow (matches ref charm!)
        d.arc((mid_x - eye_dx - 11, eye_y - head_r * 0.42, mid_x - eye_dx + 10, eye_y - head_r * 0.22), start=190, end=350, fill=ink, width=max(2, lw - 2))
        d.arc((mid_x + eye_dx - 10, eye_y - head_r * 0.48, mid_x + eye_dx + 11, eye_y - head_r * 0.24), start=190, end=350, fill=ink, width=max(2, lw - 2))
        d.arc((mid_x - head_r * 0.24, head_cy + head_r * 0.28, mid_x + head_r * 0.18, head_cy + head_r * 0.46), start=10, end=155, fill=ink, width=max(2, lw - 2))
    elif pose == "surprise":
        for side in (-1, 1):
            ex = mid_x + side * eye_dx
            d.arc((ex - 12, eye_y - head_r * 0.56, ex + 12, eye_y - head_r * 0.24), start=190, end=350, fill=ink, width=max(2, lw - 2))
        d.ellipse((mid_x - head_r * 0.18, head_cy + head_r * 0.22, mid_x + head_r * 0.18, head_cy + head_r * 0.52), outline=ink, width=max(3, lw - 1))
    elif pose == "happy":
        d.arc((mid_x - head_r * 0.34, head_cy + head_r * 0.08, mid_x + head_r * 0.34, head_cy + head_r * 0.52), start=15, end=165, fill=ink, width=max(3, lw - 1))
    else:  # point / shrug
        d.line((mid_x - head_r * 0.26, head_cy + head_r * 0.34, mid_x + head_r * 0.24, head_cy + head_r * 0.34), fill=ink, width=max(2, lw - 2))

    # Torso
    d.line((mid_x, neck_y, mid_x, hip_y), fill=ink, width=lw)
    sh_y = neck_y + (hip_y - neck_y) * 0.24

    # Arms by pose
    wave = math.sin(t * 4.0) * (head_r * 0.12)
    if pose == "think":
        # Left arm relaxed at hip, right hand tucked gently under chin
        d.line((mid_x, sh_y, mid_x - head_r * 0.56, sh_y + head_r * 0.95), fill=ink, width=lw)
        d.line((mid_x - head_r * 0.56, sh_y + head_r * 0.95, mid_x - head_r * 0.12, hip_y - head_r * 0.25), fill=ink, width=lw)
        elbow = (mid_x + head_r * 0.56, sh_y + head_r * 0.56)
        hand = (mid_x + head_r * 0.16, head_cy + head_r * 0.92 + bob * 0.2)
        d.line((mid_x, sh_y, *elbow), fill=ink, width=lw)
        d.line((*elbow, *hand), fill=ink, width=lw)
        d.ellipse((hand[0] - 9, hand[1] - 9, hand[0] + 9, hand[1] + 9), fill=(255, 255, 255, 255), outline=ink, width=max(3, lw - 1))
    elif pose == "point":
        d.line((mid_x, sh_y, mid_x - head_r * 0.55, sh_y + head_r * 1.25), fill=ink, width=lw)
        hand = (mid_x + head_r * 1.75, sh_y - head_r * 0.15 + wave * 0.5)
        d.line((mid_x, sh_y, mid_x + head_r * 0.85, sh_y + head_r * 0.15), fill=ink, width=lw)
        d.line((mid_x + head_r * 0.85, sh_y + head_r * 0.15, *hand), fill=ink, width=lw)
        # Subtle accent pointer sparkle
        d.ellipse((hand[0] - 9, hand[1] - 9, hand[0] + 9, hand[1] + 9), fill=(*accent, 255), outline=ink, width=max(2, lw - 2))
    elif pose == "shrug":
        for side in (-1, 1):
            elbow = (mid_x + side * head_r * 0.82, sh_y + head_r * 0.55)
            hand = (mid_x + side * head_r * 1.25, sh_y - head_r * 0.10 + wave * 0.4)
            d.line((mid_x, sh_y, *elbow), fill=ink, width=lw)
            d.line((*elbow, *hand), fill=ink, width=lw)
    elif pose == "surprise":
        for side in (-1, 1):
            elbow = (mid_x + side * head_r * 0.88, sh_y + head_r * 0.10)
            hand = (mid_x + side * head_r * 1.25, sh_y - head_r * 1.05 + wave)
            d.line((mid_x, sh_y, *elbow), fill=ink, width=lw)
            d.line((*elbow, *hand), fill=ink, width=lw)
    else:  # happy
        d.line((mid_x, sh_y, mid_x - head_r * 0.72, sh_y + head_r * 0.70), fill=ink, width=lw)
        hand = (mid_x + head_r * 1.15, sh_y - head_r * 0.82 + wave)
        d.line((mid_x, sh_y, mid_x + head_r * 0.82, sh_y - head_r * 0.10), fill=ink, width=lw)
        d.line((mid_x + head_r * 0.82, sh_y - head_r * 0.10, *hand), fill=ink, width=lw)

    # Legs + small rounded shoes
    for side in (-1, 1):
        fx = mid_x + side * head_r * 0.62
        d.line((mid_x, hip_y, fx, foot_y), fill=ink, width=lw)
        shoe_x0 = fx - (10 if side > 0 else 28) * (ss * 0.7)
        shoe_x1 = fx + (28 if side > 0 else 10) * (ss * 0.7)
        d.rounded_rectangle((shoe_x0, foot_y - 4 * ss, shoe_x1, foot_y + 10 * ss), radius=8 * ss,
                            fill=(255, 255, 255, 255), outline=ink, width=max(3, lw - 1))

    down = im.resize((round(height_px * 0.72), height_px), Image.Resampling.LANCZOS)
    canvas.paste(down, (round(cx - down.width / 2), round(feet_y - height_px)), down)


# ---------------------------------------------------------------------------
# Minimalist crisp vector icons (split statement scenes)
# ---------------------------------------------------------------------------

def draw_vector_icon(
    canvas: Image.Image, cx: float, cy: float, size: int, kind: str,
    color: tuple[int, int, int] = (34, 197, 94),
) -> None:
    s_key = max(16, int(size))
    cache_key = (kind, s_key, color)
    cached = _ICON_CACHE.get(cache_key)
    if cached is not None:
        canvas.paste(cached, (round(cx - cached.width / 2), round(cy - cached.height / 2)), cached)
        return
    ss = 2
    ps = s_key * ss
    pad = 22 * ss
    im = Image.new("RGBA", (ps + pad * 2, ps + pad * 2), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)

    # Soft shadow behind icon
    sh_im = Image.new("RGBA", im.size, (0, 0, 0, 0))
    sd = ImageDraw.Draw(sh_im)
    ow = max(5, round(ps * 0.036))

    if kind == "battery":
        bx0, by0 = pad + round(ps * 0.22), pad + round(ps * 0.14)
        bx1, by1 = pad + round(ps * 0.78), pad + round(ps * 0.92)
        sd.rounded_rectangle((bx0 + 6, by0 + 12, bx1 + 6, by1 + 12), radius=round(ps * 0.07), fill=(0, 0, 0, 48))
        sh_im = sh_im.filter(ImageFilter.GaussianBlur(radius=8 * ss))
        im.alpha_composite(sh_im)
        # Terminal cap
        d.rounded_rectangle((pad + round(ps * 0.36), pad + round(ps * 0.06), pad + round(ps * 0.64), by0 + 8),
                            radius=8, fill=(148, 155, 166, 255))
        d.rounded_rectangle((bx0, by0, bx1, by1), radius=round(ps * 0.07), fill=color)
        # Top + bottom bands
        d.rounded_rectangle((bx0, by0, bx1, by0 + round(ps * 0.10)), radius=round(ps * 0.05), fill=(148, 155, 166, 255))
        d.rounded_rectangle((bx0, by1 - round(ps * 0.08), bx1, by1), radius=round(ps * 0.05), fill=(148, 155, 166, 255))
        # Crisp white plus / minus
        mx = pad + ps // 2
        d.rounded_rectangle((mx - round(ps * 0.10), by0 + round(ps * 0.26), mx + round(ps * 0.10), by0 + round(ps * 0.32)), radius=6, fill=(255, 255, 255, 255))
        d.rounded_rectangle((mx - round(ps * 0.03), by0 + round(ps * 0.19), mx + round(ps * 0.03), by0 + round(ps * 0.39)), radius=6, fill=(255, 255, 255, 255))
        d.rounded_rectangle((mx - round(ps * 0.10), by1 - round(ps * 0.26), mx + round(ps * 0.10), by1 - round(ps * 0.20)), radius=6, fill=(255, 255, 255, 255))
    elif kind == "warning":
        pts = [(pad + ps * 0.50, pad + ps * 0.10), (pad + ps * 0.92, pad + ps * 0.88), (pad + ps * 0.08, pad + ps * 0.88)]
        sd.polygon([(x + 6, y + 12) for x, y in pts], fill=(0, 0, 0, 48))
        sh_im = sh_im.filter(ImageFilter.GaussianBlur(radius=8 * ss))
        im.alpha_composite(sh_im)
        d.polygon(pts, fill=color, outline=(22, 24, 30, 255), width=ow)
        mx = pad + ps // 2
        d.rounded_rectangle((mx - round(ps * 0.045), pad + round(ps * 0.34), mx + round(ps * 0.045), pad + round(ps * 0.64)),
                            radius=8, fill=(22, 24, 30, 255))
        er = round(ps * 0.05)
        d.ellipse((mx - er, pad + round(ps * 0.71), mx + er, pad + round(ps * 0.71) + er * 2), fill=(22, 24, 30, 255))
    elif kind == "shield":
        pts = [
            (pad + ps * 0.50, pad + ps * 0.08),
            (pad + ps * 0.86, pad + ps * 0.22),
            (pad + ps * 0.82, pad + ps * 0.58),
            (pad + ps * 0.50, pad + ps * 0.92),
            (pad + ps * 0.18, pad + ps * 0.58),
            (pad + ps * 0.14, pad + ps * 0.22),
        ]
        sd.polygon([(x + 6, y + 12) for x, y in pts], fill=(0, 0, 0, 48))
        sh_im = sh_im.filter(ImageFilter.GaussianBlur(radius=8 * ss))
        im.alpha_composite(sh_im)
        d.polygon(pts, fill=color, outline=(22, 24, 30, 255), width=ow)
        d.line([(pad + ps * 0.33, pad + ps * 0.50), (pad + ps * 0.45, pad + ps * 0.63), (pad + ps * 0.68, pad + ps * 0.37)],
               fill=(255, 255, 255, 255), width=max(10, round(ps * 0.08)), joint="curve")
    else:  # clock / cycle badge
        d.ellipse((pad + ps * 0.12, pad + ps * 0.12, pad + ps * 0.88, pad + ps * 0.88),
                  fill=color, outline=(22, 24, 30, 255), width=ow)
        d.ellipse((pad + ps * 0.22, pad + ps * 0.22, pad + ps * 0.78, pad + ps * 0.78),
                  fill=(255, 255, 255, 255))
        cx_i, cy_i = pad + ps * 0.50, pad + ps * 0.50
        d.line((cx_i, cy_i, cx_i, pad + ps * 0.30), fill=(22, 24, 30, 255), width=max(7, round(ps * 0.05)))
        d.line((cx_i, cy_i, pad + ps * 0.66, pad + ps * 0.56), fill=color, width=max(7, round(ps * 0.05)))

    down = im.resize((s_key + 44, s_key + 44), Image.Resampling.LANCZOS)
    _ICON_CACHE[cache_key] = down
    canvas.paste(down, (round(cx - down.width / 2), round(cy - down.height / 2)), down)


# ---------------------------------------------------------------------------
# Fast directional motion blur helpers
# ---------------------------------------------------------------------------

def _horizontal_motion_blur(im: Image.Image, strength: float) -> Image.Image:
    """Silky ghost-free horizontal smear via asymmetric directional downsample/upsample."""
    s = max(0.0, min(28.0, float(strength)))
    if s < 1.5:
        return im
    w, h = im.size
    factor = 1.0 + s * 0.55
    sw = max(8, round(w / factor))
    smear = im.resize((sw, h), Image.Resampling.BILINEAR).resize((w, h), Image.Resampling.BILINEAR)
    # Mix a touch of sharp center weight so edges stay readable at mid speed
    sharp_mix = max(0.08, 1.0 - s / 24.0)
    return Image.blend(smear, im, sharp_mix * 0.45)


def _vertical_motion_blur(im: Image.Image, strength: float) -> Image.Image:
    s = max(0.0, min(24.0, float(strength)))
    if s < 1.5:
        return im
    w, h = im.size
    factor = 1.0 + s * 0.55
    sh = max(8, round(h / factor))
    smear = im.resize((w, sh), Image.Resampling.BILINEAR).resize((w, h), Image.Resampling.BILINEAR)
    sharp_mix = max(0.08, 1.0 - s / 22.0)
    return Image.blend(smear, im, sharp_mix * 0.45)


# ---------------------------------------------------------------------------
# Persistent Chrome: top-edge progress bar + docked top-right brand stamp
# ---------------------------------------------------------------------------

def draw_chrome(
    canvas: Image.Image,
    *,
    progress: float,
    accent: tuple[int, int, int],
    docked_tile: BrandTile | None = None,
    dock_symbol: str = "phone",
    dock_pop: float = 1.0,
) -> None:
    w, _ = canvas.size
    d = ImageDraw.Draw(canvas)
    # Razor-thin brand-colored top progress bar (matches ref!)
    bar_w = max(0, round(w * clamp01(progress)))
    if bar_w > 0:
        d.rectangle((0, 0, bar_w, 7), fill=accent)
    if docked_tile is not None and dock_pop > 0.05:
        sz = max(20, round(78 * dock_pop))
        draw_brand_tile(canvas, w - 64, 58, sz, docked_tile, show_caption=True, badge_symbol=dock_symbol, shadow=True)


# ---------------------------------------------------------------------------
# Scene Renderers (return callable frame_fn(t, duration) -> Image.Image)
# ---------------------------------------------------------------------------

@dataclass
class ExplainerScene:
    scene_id: str
    narration: str
    brand_key: str
    renderer: Callable[[Image.Image, float, float, float], Image.Image]
    sfx_events: list[tuple[str, float, float]] = field(default_factory=list)  # (kind, offset_s, vol)
    min_duration: float = 2.6


def render_explainer_video(
    scenes: list[tuple[ExplainerScene, float]],
    output_path: Path,
    ffmpeg_path: str,
    *,
    width: int = 1280,
    height: int = 720,
    fps: int = 30,
) -> Path:
    """Stream animated 30 fps frames straight into FFmpeg H.264 MP4."""
    bg = make_paper_background(width, height)
    total_dur = max(0.1, sum(d for _, d in scenes))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg_path, "-v", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{width}x{height}", "-r", str(fps),
        "-i", "-",
        "-c:v", "libx264", "-preset", "medium", "-crf", "18",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        str(output_path),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None
    elapsed = 0.0
    try:
        for scene, dur in scenes:
            n_frames = max(1, round(dur * fps))
            for f_idx in range(n_frames):
                local_t = f_idx / fps
                global_prog = (elapsed + local_t) / total_dur
                frame = bg.copy()
                frame = scene.renderer(frame, local_t, dur, global_prog)
                proc.stdin.write(frame.convert("RGB").tobytes())
            elapsed += dur
    finally:
        proc.stdin.close()
    stderr = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
    code = proc.wait()
    if code != 0:
        raise RuntimeError(f"FFmpeg explainer encode failed ({code}): {stderr[-2000:]}")
    return output_path


# ---------------------------------------------------------------------------
# Data-driven JSON scene builders (used by automated Studio productions)
# ---------------------------------------------------------------------------

_NAMED_COLORS: dict[str, tuple[int, int, int]] = {
    "blue": (37, 99, 235),
    "sky": (14, 165, 233),
    "teal": (20, 184, 166),
    "green": (22, 163, 74),
    "amber": (245, 158, 11),
    "orange": (234, 88, 12),
    "red": (220, 38, 38),
    "purple": (124, 58, 237),
    "pink": (219, 39, 119),
    "slate": (100, 116, 139),
    "gray": (107, 114, 128),
    "dark": (30, 41, 59),
}
_PALETTE_CYCLE = (
    (37, 99, 235), (22, 163, 74), (14, 165, 233), (245, 158, 11),
    (220, 38, 38), (124, 58, 237), (20, 184, 166), (107, 114, 128),
)


def parse_color(value: Any, fallback: tuple[int, int, int] = (37, 99, 235)) -> tuple[int, int, int]:
    """Parse hex strings, named hues, or RGB tuples safely."""
    if isinstance(value, (list, tuple)) and len(value) == 3:
        try:
            return tuple(max(0, min(255, int(c))) for c in value)  # type: ignore[return-value]
        except (TypeError, ValueError):
            return fallback
    if isinstance(value, str):
        raw = value.strip().lower()
        if raw in _NAMED_COLORS:
            return _NAMED_COLORS[raw]
        if raw.startswith("#") and len(raw) == 7:
            try:
                return (int(raw[1:3], 16), int(raw[3:5], 16), int(raw[5:7], 16))
            except ValueError:
                return fallback
    return fallback


def build_brand_tiles(
    raw_brands: list[dict[str, Any]] | None,
) -> tuple[dict[str, BrandTile], list[str], dict[str, str]]:
    """Convert raw brand dicts into normalized BrandTiles + carousel order + symbols."""
    tiles: dict[str, BrandTile] = {}
    order: list[str] = []
    symbols: dict[str, str] = {}
    for idx, item in enumerate(raw_brands or []):
        if not isinstance(item, dict):
            continue
        raw_key = str(item.get("key") or item.get("label") or f"item_{idx + 1}")
        key = re.sub(r"[^a-z0-9_]+", "_", raw_key.strip().lower()).strip("_") or f"item_{idx + 1}"
        if key in tiles:
            continue
        label = str(item.get("label") or key.replace("_", " ").title()).strip()[:16]
        color = parse_color(item.get("color"), _PALETTE_CYCLE[idx % len(_PALETTE_CYCLE)])
        tiles[key] = BrandTile(
            key=key,
            label=label,
            color=color,
            accent=_darken(color, 0.14),
            screen_top=_darken(color, 0.12),
            screen_bot=_lighten(color, 0.25),
        )
        order.append(key)
        sym = str(item.get("symbol") or "phone").strip().lower()
        symbols[key] = sym if sym in {"phone", "battery", "question", "trophy"} else "phone"
    if not tiles:
        fallback = BrandTile("topic", "Topic", (37, 99, 235), (29, 78, 216), (30, 64, 175), (96, 165, 250))
        tiles["topic"] = fallback
        order.append("topic")
        symbols["topic"] = "trophy"
    return tiles, order, symbols


def _sanitize_ascii_punctuation(text: str) -> str:
    """Replace glyphs missing in rounded Windows marker fonts (e.g. U+00B7 middle dot)."""
    return (
        str(text or "")
        .replace("\u00b7", "|")
        .replace("\u2014", "-")
        .replace("\u2013", "-")
        .replace("\u2022", "-")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2019", "'")
        .replace("\u2018", "'")
    )


def _wrap_simple(text: str, max_chars: int = 24, max_lines: int = 3) -> list[str]:
    words = _sanitize_ascii_punctuation(text).split()
    if not words:
        return []
    lines: list[str] = []
    cur = words[0]
    for word in words[1:]:
        if len(cur) + 1 + len(word) <= max_chars:
            cur += " " + word
        else:
            lines.append(cur)
            cur = word
            if len(lines) >= max_lines - 1:
                break
    lines.append(cur)
    return lines[:max_lines]


def _pick_tile(
    tiles: dict[str, BrandTile], order: list[str], key: str | None,
) -> BrandTile:
    if key:
        norm = re.sub(r"[^a-z0-9_]+", "_", key.strip().lower()).strip("_")
        if norm in tiles:
            return tiles[norm]
    return tiles[order[0]]


def build_scene_from_spec(
    scene_id: str,
    spec: dict[str, Any],
    narration: str,
    tiles: dict[str, BrandTile],
    order: list[str],
    symbols: dict[str, str],
) -> ExplainerScene:
    """Build one animated 1280x720 ExplainerScene from a validated JSON spec."""
    w, h = 1280, 720
    kind = str(spec.get("kind") or "stickman").strip().lower()
    brand_tile = _pick_tile(tiles, order, spec.get("brand_key"))
    sym = symbols.get(brand_tile.key, "phone")

    if kind == "carousel" and len(order) >= 2:
        start_tile = _pick_tile(tiles, order, spec.get("start_key"))
        end_tile = _pick_tile(tiles, order, spec.get("end_key") or spec.get("brand_key"))
        if start_tile.key == end_tile.key:
            s_idx = 0
            e_idx = min(len(order) - 1, 1)
        else:
            s_idx = order.index(start_tile.key)
            e_idx = order.index(end_tile.key)

        def render_carousel(frame: Image.Image, t: float, dur: float, prog: float) -> Image.Image:
            sweep_start = 0.25
            sweep_end = min(dur * 0.65, 1.65)
            u = ease_in_out_cubic((t - sweep_start) / max(0.28, sweep_end - sweep_start))
            center = s_idx + (e_idx - s_idx) * u
            vel = math.sin(math.pi * clamp01((t - sweep_start) / max(0.28, sweep_end - sweep_start)))
            blur = vel * min(16.0, max(1, abs(e_idx - s_idx)) * 7.0)
            layer = Image.new("RGBA", frame.size, (0, 0, 0, 0))
            spacing = 278
            base_y = h * 0.43
            for i, key in enumerate(order):
                cx = w * 0.5 + (i - center) * spacing
                if cx < -240 or cx > w + 240:
                    continue
                scale = 1.0 - 0.14 * min(1.0, abs(i - center))
                draw_brand_tile(
                    layer, cx, base_y, round(192 * scale), tiles[key],
                    show_caption=True, badge_symbol=symbols.get(key, "phone"), shadow=True,
                )
            if blur > 1.2:
                layer = _horizontal_motion_blur(layer, blur)
            frame.paste(layer, (0, 0), layer)
            draw_chrome(frame, progress=prog, accent=end_tile.color, docked_tile=None)
            return frame

        return ExplainerScene(
            scene_id=scene_id, narration=narration, brand_key=end_tile.key,
            renderer=render_carousel, sfx_events=[("whoosh", 0.40, 0.26)], min_duration=2.4,
        )

    if kind == "hero_phone":
        subtitle = _sanitize_ascii_punctuation(str(spec.get("subtitle") or ""))[:64]

        def render_hero(frame: Image.Image, t: float, dur: float, prog: float) -> Image.Image:
            enter = ease_out_cubic(t / 0.42)
            y_off = (1.0 - enter) * 280.0
            blur_v = (1.0 - clamp01(t / 0.34)) * 14.0
            dock_pop = ease_out_back(t / 0.38)
            draw_hero_phone(
                frame, w * 0.5, h * 0.40 + y_off, 208, brand_tile,
                subtitle=subtitle if t > 0.16 else "", blur_v=blur_v,
            )
            draw_chrome(frame, progress=prog, accent=brand_tile.color, docked_tile=brand_tile, dock_symbol=sym, dock_pop=dock_pop)
            return frame

        return ExplainerScene(
            scene_id=scene_id, narration=narration, brand_key=brand_tile.key,
            renderer=render_hero, sfx_events=[("snap", 0.10, 0.22)], min_duration=3.2,
        )

    if kind == "bar_chart" and isinstance(spec.get("rows"), list) and spec["rows"]:
        title = _sanitize_ascii_punctuation(str(spec.get("title") or brand_tile.label))[:56]
        footnote = _sanitize_ascii_punctuation(str(spec.get("footnote") or "Approximate comparison"))[:92]
        parsed_rows: list[tuple[str, float, str, tuple[int, int, int]]] = []
        for idx, row in enumerate(spec["rows"][:6]):
            if not isinstance(row, dict):
                continue
            try:
                val = max(0.01, float(row.get("value") or 1.0))
            except (TypeError, ValueError):
                val = 1.0
            parsed_rows.append((
                _sanitize_ascii_punctuation(str(row.get("label") or f"Item {idx + 1}"))[:18],
                val,
                _sanitize_ascii_punctuation(str(row.get("display") or f"{val:g}"))[:16],
                parse_color(row.get("color"), _PALETTE_CYCLE[idx % len(_PALETTE_CYCLE)]),
            ))
        if parsed_rows:
            max_val = max(v for _, v, _, _ in parsed_rows)
            f_title = load_font(34, bold=True)
            f_label = load_font(25, bold=True)
            f_val = load_font(25, bold=True)
            f_foot = load_font(17, bold=False)

            def render_bars(frame: Image.Image, t: float, dur: float, prog: float) -> Image.Image:
                d = ImageDraw.Draw(frame)
                d.text((w * 0.48, 68), title, font=f_title, fill=(20, 24, 32), anchor="mm")
                top_y = 148 if len(parsed_rows) >= 5 else 190
                row_h = 74 if len(parsed_rows) >= 5 else 88
                bar_h = 44
                bar_x0 = 335
                bar_max_w = 695
                for i, (label, val, disp, col) in enumerate(parsed_rows):
                    stagger = 0.22 + i * 0.45
                    p = ease_out_cubic((t - stagger) / 0.70)
                    cy = top_y + i * row_h
                    lbl_alpha = clamp01((t - stagger + 0.12) / 0.22)
                    lbl_col = _lerp_color((248, 248, 248), (24, 28, 36), lbl_alpha)
                    d.text((bar_x0 - 22, cy + bar_h / 2), label, font=f_label, fill=lbl_col, anchor="rm")
                    d.rounded_rectangle((bar_x0, cy, bar_x0 + bar_max_w, cy + bar_h), radius=10, fill=(228, 232, 238))
                    if p > 0.02:
                        bw = max(24, round(bar_max_w * (val / max_val) * p))
                        d.rounded_rectangle((bar_x0, cy, bar_x0 + bw, cy + bar_h), radius=10, fill=col, outline=(22, 24, 30), width=3)
                        d.rounded_rectangle((bar_x0 + 4, cy + 4, bar_x0 + bw - 4, cy + 14), radius=5, fill=_lighten(col, 0.30))
                        if p > 0.65:
                            vp = clamp01((p - 0.65) / 0.35)
                            vcol = _lerp_color((252, 252, 252), (20, 24, 32), vp)
                            d.text((bar_x0 + bw + 18, cy + bar_h / 2), disp, font=f_val, fill=vcol, anchor="lm")
                d.text((w * 0.50, h - 42), footnote, font=f_foot, fill=(108, 116, 130), anchor="mm")
                draw_chrome(frame, progress=prog, accent=brand_tile.color, docked_tile=brand_tile, dock_symbol=sym)
                return frame

            return ExplainerScene(
                scene_id=scene_id, narration=narration, brand_key=brand_tile.key,
                renderer=render_bars,
                sfx_events=[("snap", 0.28 + i * 0.45, 0.14) for i in range(len(parsed_rows))],
                min_duration=5.0,
            )

    if kind == "teardown" and isinstance(spec.get("callouts"), list) and spec["callouts"]:
        title = _sanitize_ascii_punctuation(str(spec.get("title") or f"{brand_tile.label}, inside"))[:56]
        footnote = _sanitize_ascii_punctuation(str(spec.get("footnote") or ""))[:88]
        callouts = [
            (
                _sanitize_ascii_punctuation(str(c.get("part") or "Part"))[:22],
                _sanitize_ascii_punctuation(str(c.get("badge") or "checked"))[:14],
                parse_color(c.get("color"), (22, 163, 74)),
            )
            for c in spec["callouts"][:4] if isinstance(c, dict)
        ]
        if callouts:
            f_title = load_font(33, bold=True)
            f_name = load_font(24, bold=True)
            f_pill = load_font(20, bold=True)
            f_foot = load_font(17, bold=False)

            def render_teardown(frame: Image.Image, t: float, dur: float, prog: float) -> Image.Image:
                d = ImageDraw.Draw(frame)
                d.text((w * 0.48, 68), title, font=f_title, fill=(20, 24, 32), anchor="mm")
                enter = ease_out_cubic(t / 0.48)
                px0 = 155 - round((1.0 - enter) * 140)
                py0, pw, ph = 148, 250, 445
                d.rounded_rectangle((px0, py0, px0 + pw, py0 + ph), radius=28, fill=(52, 62, 74), outline=(20, 24, 32), width=5)
                d.rounded_rectangle((px0 + 18, py0 + 22, px0 + pw - 18, py0 + 135), radius=14, fill=(38, 46, 56), outline=(20, 24, 32), width=3)
                d.ellipse((px0 + 36, py0 + 40, px0 + 84, py0 + 88), fill=(18, 22, 28), outline=(148, 163, 184), width=3)
                d.ellipse((px0 + 36, py0 + 96, px0 + 72, py0 + 128), fill=(18, 22, 28), outline=(148, 163, 184), width=3)
                d.rounded_rectangle((px0 + 22, py0 + 152, px0 + pw - 22, py0 + 355), radius=12, fill=brand_tile.color, outline=(20, 24, 32), width=4)
                d.text((px0 + pw / 2, py0 + 252), "CORE", font=load_font(22, bold=True), fill=(255, 255, 255), anchor="mm")
                d.rounded_rectangle((px0 + 22, py0 + 372, px0 + pw - 22, py0 + ph - 18), radius=10, fill=(20, 184, 166), outline=(20, 24, 32), width=3)
                d.text((px0 + pw / 2, py0 + 400), "I/O", font=load_font(18, bold=True), fill=(255, 255, 255), anchor="mm")
                card_x0, card_w, card_h = 515, 570, 66
                anchors_y = (py0 + 252, py0 + 185, py0 + 402, py0 + 318)
                for i, (part, badge, col) in enumerate(callouts):
                    if ease_out_back((t - (0.35 + i * 0.40)) / 0.36) <= 0.05:
                        continue
                    cy = 175 + i * 96
                    ay = anchors_y[i % len(anchors_y)]
                    lx0 = px0 + pw + 6
                    elbow_x = (lx0 + card_x0) // 2
                    for lx in range(int(lx0), int(elbow_x), 12):
                        d.line((lx, ay, min(lx + 6, elbow_x), ay), fill=(110, 120, 136), width=3)
                    y_step = 12 if cy + card_h // 2 >= ay else -12
                    for ly in range(int(ay), int(cy + card_h // 2), y_step):
                        d.line((elbow_x, ly, elbow_x, ly + y_step // 2), fill=(110, 120, 136), width=3)
                    for lx in range(int(elbow_x), card_x0 - 6, 12):
                        d.line((lx, cy + card_h // 2, min(lx + 6, card_x0 - 6), cy + card_h // 2), fill=(110, 120, 136), width=3)
                    d.ellipse((lx0 - 8, ay - 6, lx0 + 4, ay + 6), fill=col, outline=(24, 28, 36), width=2)
                    d.rounded_rectangle((card_x0, cy, card_x0 + card_w, cy + card_h), radius=14, fill=(255, 255, 255), outline=(24, 28, 36), width=3)
                    d.text((card_x0 + 26, cy + card_h // 2), part, font=f_name, fill=(20, 24, 32), anchor="lm")
                    bw = 170
                    bx0 = card_x0 + card_w - bw - 16
                    d.rounded_rectangle((bx0, cy + 13, bx0 + bw, cy + card_h - 13), radius=20, fill=col, outline=(24, 28, 36), width=2)
                    d.text((bx0 + bw / 2, cy + card_h // 2), badge, font=f_pill, fill=(255, 255, 255), anchor="mm")
                if footnote:
                    d.text((w * 0.50, h - 42), footnote, font=f_foot, fill=(108, 116, 130), anchor="mm")
                draw_chrome(frame, progress=prog, accent=brand_tile.color, docked_tile=brand_tile, dock_symbol=sym)
                return frame

            return ExplainerScene(
                scene_id=scene_id, narration=narration, brand_key=brand_tile.key,
                renderer=render_teardown,
                sfx_events=[("snap", 0.36 + i * 0.40, 0.14) for i in range(len(callouts))],
                min_duration=4.2,
            )

    if kind == "timeline" and isinstance(spec.get("bars"), list) and spec["bars"]:
        title = _sanitize_ascii_punctuation(str(spec.get("title") or "timeline"))[:56]
        raw_bars = [b for b in spec["bars"][:6] if isinstance(b, dict)]
        parsed_bars: list[tuple[str, float, float, str, tuple[int, int, int], bool]] = []
        for idx, b in enumerate(raw_bars):
            try:
                sy = float(b.get("start") or 2022)
                ey = max(sy + 0.5, float(b.get("end") or (sy + 5)))
            except (TypeError, ValueError):
                sy, ey = 2022.0, 2027.0
            parsed_bars.append((
                _sanitize_ascii_punctuation(str(b.get("label") or f"Item {idx + 1}"))[:22],
                sy, ey,
                _sanitize_ascii_punctuation(str(b.get("tag") or f"{round(ey - sy)} yrs"))[:14],
                parse_color(b.get("color"), _PALETTE_CYCLE[idx % len(_PALETTE_CYCLE)]),
                bool(b.get("dotted", False)),
            ))
        if parsed_bars:
            y_min = int(min(sy for _, sy, _, _, _, _ in parsed_bars)) - 1
            y_max = int(max(ey for _, _, ey, _, _, _ in parsed_bars)) + 2
            y_min -= y_min % 2
            y_max += y_max % 2
            span = max(4, y_max - y_min)
            today_yr = float(spec.get("today") or (y_min + span * 0.48))
            punch = _wrap_simple(str(spec.get("punchline") or ""), max_chars=30, max_lines=2)
            accent_raw = spec.get("accent_word") or ""
            acc_map = {str(accent_raw).lower(): (220, 38, 38)} if accent_raw else {}
            x0, x1 = 365, 1110
            f_title = load_font(32, bold=True)
            f_lbl = load_font(23, bold=True)
            f_yr = load_font(18, bold=False)
            f_bar = load_font(21, bold=True)
            f_punch = load_font(34, bold=True)

            def year_x(yr: float) -> float:
                return x0 + (yr - y_min) / span * (x1 - x0)

            def render_timeline(frame: Image.Image, t: float, dur: float, prog: float) -> Image.Image:
                d = ImageDraw.Draw(frame)
                d.text((w * 0.48, 46), title, font=f_title, fill=(20, 24, 32), anchor="mm")
                top_y, row_h, bar_h = 142, 54, 36
                chart_bot = top_y + len(parsed_bars) * row_h + 6
                step_yr = 2 if span <= 16 else 4
                for yr in range(y_min, y_max + 1, step_yr):
                    gx = year_x(yr)
                    d.line((gx, top_y - 10, gx, chart_bot), fill=(224, 228, 236), width=2)
                    d.text((gx, chart_bot + 16), str(yr), font=f_yr, fill=(100, 110, 126), anchor="mt")
                if y_min <= today_yr <= y_max:
                    tp = ease_out_cubic((t - 0.85) / 0.55)
                    if tp > 0.02:
                        tx = year_x(today_yr)
                        y_end = top_y - 14 + (chart_bot - (top_y - 14)) * tp
                        cur_y = top_y - 14
                        while cur_y < y_end:
                            d.line((tx, cur_y, tx, min(cur_y + 9, y_end)), fill=(220, 38, 38), width=3)
                            cur_y += 15
                        d.text((tx, top_y - 24), "today", font=load_font(20, bold=True), fill=(220, 38, 38), anchor="mb")
                for i, (label, sy, ey, tag, col, dotted) in enumerate(parsed_bars):
                    bp = ease_out_cubic((t - (0.18 + i * 0.34)) / 0.65)
                    cy = top_y + i * row_h
                    d.text((x0 - 20, cy + bar_h / 2), label, font=f_lbl, fill=(24, 28, 36), anchor="rm")
                    if bp > 0.02:
                        bx0 = year_x(sy)
                        bx1 = bx0 + (year_x(ey) - bx0) * bp
                        d.rounded_rectangle((bx0, cy, max(bx0 + 18, bx1), cy + bar_h), radius=8, fill=col, outline=(22, 24, 30), width=3)
                        if bp > 0.58:
                            draw_stroked_text(d, ((bx0 + bx1) / 2, cy + bar_h / 2), tag, f_bar, (255, 255, 255),
                                              stroke_fill=(20, 24, 32), stroke_width=3, anchor="mm")
                        if dotted and bp > 0.90:
                            for dx in range(int(bx1) + 8, min(x1 + 20, int(bx1) + 46), 12):
                                d.ellipse((dx, cy + bar_h / 2 - 3, dx + 6, cy + bar_h / 2 + 3), fill=col)
                if punch:
                    draw_accent_lines(d, punch, w * 0.50, 562, f_punch, accent_words=acc_map, line_gap=1.24, alpha=clamp01((t - 1.3) / 0.35))
                draw_chrome(frame, progress=prog, accent=brand_tile.color, docked_tile=brand_tile, dock_symbol=sym)
                return frame

            return ExplainerScene(
                scene_id=scene_id, narration=narration, brand_key=brand_tile.key,
                renderer=render_timeline, sfx_events=[("snap", 0.25, 0.14), ("snap", 1.15, 0.16)], min_duration=5.0,
            )

    if kind == "verdict" and isinstance(spec.get("tiers"), list) and spec["tiers"]:
        title = _sanitize_ascii_punctuation(str(spec.get("title") or "our read of the data"))[:60]
        tiers = [
            (
                _sanitize_ascii_punctuation(str(tr.get("pill") or "Tier"))[:20],
                _sanitize_ascii_punctuation(str(tr.get("body") or ""))[:48],
                parse_color(tr.get("color"), _PALETTE_CYCLE[idx % len(_PALETTE_CYCLE)]),
            )
            for idx, tr in enumerate(spec["tiers"][:4]) if isinstance(tr, dict)
        ]
        if tiers:
            f_title = load_font(30, bold=True)
            f_tier = load_font(22, bold=True)
            f_body = load_font(24, bold=True)

            def render_verdict(frame: Image.Image, t: float, dur: float, prog: float) -> Image.Image:
                d = ImageDraw.Draw(frame)
                d.text((w * 0.48, 86), title, font=f_title, fill=(35, 42, 54), anchor="mm")
                row_x0, row_w, row_h, pill_w = 138, 975, 84, 228
                for i, (pill, body, col) in enumerate(tiers):
                    tp = ease_out_cubic((t - (0.20 + i * 0.45)) / 0.42)
                    if tp <= 0.02:
                        continue
                    y = 158 + i * 112 + round((1.0 - tp) * 28)
                    d.rounded_rectangle((row_x0, y, row_x0 + row_w, y + row_h), radius=14, fill=(255, 255, 255), outline=_darken(col, 0.08), width=4)
                    d.rounded_rectangle((row_x0, y, row_x0 + pill_w, y + row_h), radius=14, fill=col, outline=_darken(col, 0.08), width=3)
                    d.rectangle((row_x0 + pill_w - 16, y + 3, row_x0 + pill_w, y + row_h - 3), fill=col)
                    d.text((row_x0 + pill_w / 2, y + row_h / 2), pill, font=f_tier, fill=(255, 255, 255), anchor="mm")
                    d.text((row_x0 + pill_w + 30, y + row_h / 2), body, font=f_body, fill=(24, 28, 36), anchor="lm")
                draw_chrome(frame, progress=prog, accent=brand_tile.color, docked_tile=brand_tile, dock_symbol="question")
                return frame

            return ExplainerScene(
                scene_id=scene_id, narration=narration, brand_key=brand_tile.key,
                renderer=render_verdict,
                sfx_events=[("snap", 0.25 + i * 0.45, 0.14) for i in range(len(tiers))],
                min_duration=5.5,
            )

    # Default / fallback: expressive animated stickman + keyword statement
    pose = str(spec.get("pose") or "think").strip().lower()
    if pose not in {"think", "point", "shrug", "surprise", "happy"}:
        pose = "think"
    raw_lines = spec.get("lines")
    if isinstance(raw_lines, list) and raw_lines:
        lines = [_sanitize_ascii_punctuation(str(line))[:32] for line in raw_lines[:3]]
    else:
        headline = _sanitize_ascii_punctuation(str(spec.get("headline") or spec.get("title") or narration[:56]))
        lines = _wrap_simple(headline, max_chars=22, max_lines=3)
    accent_map: dict[str, tuple[int, int, int]] = {}
    if isinstance(spec.get("accent_words"), dict):
        for k, v in spec["accent_words"].items():
            accent_map[str(k).lower()] = parse_color(v, brand_tile.color)
    elif spec.get("accent_word"):
        accent_map[str(spec["accent_word"]).lower()] = brand_tile.color
    badge_icon = str(spec.get("icon") or "").strip().lower() or None
    if badge_icon not in {"battery", "warning", "shield", "clock"}:
        badge_icon = None
    font_main = load_font(44, bold=True)

    def render_stickman(frame: Image.Image, t: float, dur: float, prog: float) -> Image.Image:
        enter = ease_out_cubic(t / 0.42)
        sx = w * 0.22 - (1.0 - enter) * 140.0
        draw_stickman(frame, sx, h * 0.94, 575, pose=pose, t=t, accent=brand_tile.color)
        if badge_icon:
            ic_pop = ease_out_back((t - 0.14) / 0.38)
            if ic_pop > 0.05:
                draw_vector_icon(frame, w * 0.45, h * 0.47, max(24, round(156 * ic_pop)), badge_icon, color=brand_tile.color)
            tx = w * 0.74
        else:
            tx = w * 0.65
        text_y = h * 0.46 - (len(lines) * 56) / 2.0
        draw_accent_lines(
            ImageDraw.Draw(frame), lines, tx, text_y, font_main,
            accent_words=accent_map, line_gap=1.28, align="center", alpha=clamp01((t - 0.12) / 0.30),
        )
        draw_chrome(frame, progress=prog, accent=brand_tile.color, docked_tile=brand_tile, dock_symbol=sym)
        return frame

    return ExplainerScene(
        scene_id=scene_id, narration=narration, brand_key=brand_tile.key,
        renderer=render_stickman, sfx_events=[("snap", 0.18, 0.18)], min_duration=3.0,
    )


async def render_explainer_production(
    scene_items: list[tuple[dict[str, Any], float, Path | None]],
    explainer_spec: dict[str, Any] | None,
    output_path: Path,
    ffmpeg_path: str,
    work_dir: Path,
    *,
    target_width: int = 1280,
    target_height: int = 720,
    fps: int = 30,
    sfx_enabled: bool = True,
    music_path: Path | None = None,
    music_volume: float = 0.13,
) -> Path:
    """Render a full animated explainer production (30 fps + SFX + -14.2 LUFS)."""
    import json

    from app.sfx import ensure_sfx_file

    tiles, order, symbols = build_brand_tiles(
        (explainer_spec or {}).get("brands") if isinstance(explainer_spec, dict) else None
    )
    rendered_scenes: list[tuple[ExplainerScene, float, Path | None]] = []
    for idx, (row, dur, wav_path) in enumerate(scene_items):
        raw_prompt = str(row.get("visual_prompt") or "").strip()
        try:
            spec = json.loads(raw_prompt) if raw_prompt.startswith("{") else {}
            if not isinstance(spec, dict):
                spec = {}
        except ValueError:
            spec = {}
        if not spec.get("title") and row.get("title"):
            spec["title"] = row["title"]
        sc = build_scene_from_spec(
            f"scene_{idx:04d}", spec, str(row.get("narration") or ""), tiles, order, symbols,
        )
        rendered_scenes.append((sc, max(sc.min_duration, dur), wav_path))

    work_dir.mkdir(parents=True, exist_ok=True)
    raw_video = work_dir / "explainer_video_only.mp4"
    render_explainer_video([(sc, d) for sc, d, _ in rendered_scenes], raw_video, ffmpeg_path, width=1280, height=720, fps=fps)

    total_dur = max(0.1, sum(d for _, d, _ in rendered_scenes))
    inputs: list[str] = [ffmpeg_path, "-v", "error", "-y", "-i", str(raw_video)]
    filters: list[str] = []
    nxt = 1
    voice_labels: list[str] = []
    sfx_inputs: list[tuple[int, float, float]] = []
    sfx_dir = work_dir / "sfx"
    cursor = 0.0
    for sc, dur, wav_path in rendered_scenes:
        if wav_path and wav_path.is_file():
            v_idx = nxt
            inputs.extend(["-i", str(wav_path)])
            nxt += 1
            delay_ms = round((cursor + 0.12) * 1000)
            filters.append(
                f"[{v_idx}:a]aresample=48000,aformat=channel_layouts=stereo,"
                f"adelay={delay_ms}:all=1,apad,atrim=duration={total_dur:.3f}[vl{v_idx}]"
            )
            voice_labels.append(f"[vl{v_idx}]")
        if sfx_enabled:
            for kind, off, vol in sc.sfx_events:
                sfx_wav = ensure_sfx_file(kind, sfx_dir)
                s_idx = nxt
                inputs.extend(["-i", str(sfx_wav)])
                nxt += 1
                sfx_inputs.append((s_idx, cursor + off, vol))
        cursor += dur

    mix_labels: list[str] = []
    if voice_labels:
        filters.append(
            f"{''.join(voice_labels)}amix=inputs={len(voice_labels)}:duration=first:normalize=0,"
            "highpass=f=75,loudnorm=I=-14.2:TP=-1.0:LRA=4,asplit=2[voice_sc][voice_mix]"
        )
        mix_labels.append("[voice_mix]")
    else:
        b_idx = nxt
        inputs.extend(["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"])
        nxt += 1
        filters.append(f"[{b_idx}:a]atrim=duration={total_dur:.3f}[sil]")
        mix_labels.append("[sil]")

    if music_path and music_path.is_file():
        m_idx = nxt
        inputs.extend(["-stream_loop", "-1", "-i", str(music_path)])
        nxt += 1
        if voice_labels:
            filters.append(
                f"[{m_idx}:a]aresample=48000,aformat=channel_layouts=stereo,volume={music_volume:.3f},"
                f"atrim=duration={total_dur:.3f}[music_raw];"
                "[music_raw][voice_sc]sidechaincompress=threshold=0.02:ratio=6:attack=20:release=420[music]"
            )
        else:
            filters.append(
                f"[{m_idx}:a]aresample=48000,aformat=channel_layouts=stereo,volume={music_volume:.3f},"
                f"atrim=duration={total_dur:.3f}[music]"
            )
        mix_labels.append("[music]")

    for s_idx, abs_t, vol in sfx_inputs:
        ms = max(0, round(abs_t * 1000))
        filters.append(
            f"[{s_idx}:a]aresample=48000,aformat=channel_layouts=stereo,volume={vol:.3f},"
            f"adelay={ms}:all=1,apad,atrim=duration={total_dur:.3f}[sx{s_idx}]"
        )
        mix_labels.append(f"[sx{s_idx}]")

    filters.append(
        f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:normalize=0,"
        "alimiter=limit=0.84:level=disabled[finala]"
    )

    video_args = (
        ["-c:v", "copy"]
        if (target_width == 1280 and target_height == 720)
        else ["-vf", f"scale={target_width}:{target_height}:flags=lanczos", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p"]
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        *inputs,
        "-filter_complex", ";".join(filters),
        "-map", "0:v", "-map", "[finala]",
        *video_args,
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        "-t", f"{total_dur:.3f}", "-movflags", "+faststart",
        str(output_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"Explainer audio/video mux failed: {proc.stderr[-2000:]}")
    raw_video.unlink(missing_ok=True)
    return output_path
