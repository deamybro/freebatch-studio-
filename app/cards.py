"""Deterministic Pillow card & HUD renderers (zero blurry AI text).

Provides two crisp programmatic overlays inspired by high-effort YouTube
Visual Dramas and Motion-Graphic Data Explainers:
  1. Diegetic HUD overlay (``[SYSTEM: TRUTH | 2%]``, ``[CHAPTER: Day 30]``)
     composited cleanly onto illustrated scenes without obscuring faces.
  2. Clean light-canvas Data / Bar-Chart Explainer slide with top-right
     chapter pill, single-keyword accent color, rounded vector bars, and
     optional source footnote.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

_HUD_TAG_RE = re.compile(
    r"\[(SYSTEM|TRUTH|STATUS|ALERT|QUEST|SKILL|CHAPTER|DAY|TITLE|CALLOUT|LABEL|BADGE|STAT|LOWER|EVIDENCE|SOURCE)\s*:\s*([^\]]+)\]",
    re.IGNORECASE,
)

_ROUNDED_BOLD_CANDIDATES = (
    r"C:\Windows\Fonts\ARLRDBD.TTF",
    r"C:\Windows\Fonts\segoeuib.ttf",
    r"C:\Windows\Fonts\arialbd.ttf",
    "/system/fonts/Roboto-Bold.ttf",
    "/system/fonts/DroidSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Rounded Bold.ttf",
)

_FONT_CANDIDATES_BOLD = (
    r"C:\Windows\Fonts\segoeuib.ttf",
    r"C:\Windows\Fonts\arialbd.ttf",
    r"C:\Windows\Fonts\calibrib.ttf",
    "/system/fonts/Roboto-Bold.ttf",
    "/system/fonts/DroidSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
)
_FONT_CANDIDATES_REG = (
    r"C:\Windows\Fonts\segoeui.ttf",
    r"C:\Windows\Fonts\arial.ttf",
    r"C:\Windows\Fonts\calibri.ttf",
    "/system/fonts/Roboto-Regular.ttf",
    "/system/fonts/DroidSans.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
)


@dataclass(frozen=True)
class HudSpec:
    badge: str
    headline: str
    highlight: str = ""
    accent: str = "blue"  # "blue" | "red" | "gold"


@dataclass(frozen=True)
class ChartBar:
    label: str
    value: float
    display_value: str
    color: tuple[int, int, int]


def _load_font(size: int, *, bold: bool = False, rounded: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = _ROUNDED_BOLD_CANDIDATES if rounded else (_FONT_CANDIDATES_BOLD if bold else _FONT_CANDIDATES_REG)
    for path in candidates:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def extract_hud_spec(*texts: str | None) -> HudSpec | None:
    """Extract an optional ``[SYSTEM: ...]`` / ``[CALLOUT: ...]`` / ``[CHAPTER: ...]`` directive."""
    for raw in texts:
        if not raw:
            continue
        match = _HUD_TAG_RE.search(raw)
        if not match:
            continue
        badge = match.group(1).strip().upper()
        body = match.group(2).strip()
        if "|" in body:
            headline, highlight = (part.strip() for part in body.split("|", 1))
        else:
            headline, highlight = body, ""
        if badge in {"CALLOUT", "LABEL", "BADGE"}:
            return HudSpec(badge=badge, headline=headline[:40], highlight=highlight[:20], accent="callout")
        if badge == "STAT":
            return HudSpec(badge=badge, headline=headline[:56], highlight=highlight[:24], accent="stat")
        if badge == "LOWER":
            return HudSpec(badge=badge, headline=headline[:44], highlight=highlight[:56], accent="lower")
        if badge == "EVIDENCE":
            return HudSpec(badge=badge, headline=headline[:32], highlight=highlight[:120], accent="evidence")
        if badge == "SOURCE":
            return HudSpec(badge=badge, headline=headline[:48], highlight=highlight[:140], accent="source")
        accent = "red" if badge in {"ALERT", "TRUTH"} and ("%" in highlight or "lie" in body.lower()) else (
            "gold" if badge in {"CHAPTER", "DAY", "TITLE"} else "blue"
        )
        return HudSpec(badge=badge, headline=headline[:64], highlight=highlight[:24], accent=accent)
    return None


def strip_hud_tags(text: str) -> str:
    """Remove ``[SYSTEM: ...]`` directives from spoken/subtitle text."""
    return " ".join(_HUD_TAG_RE.sub("", text or "").split()).strip()


def _wrap_text(
    draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_width: int,
) -> list[str]:
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        bbox = draw.textbbox((0, 0), candidate, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines[:3]


_HUD_PALETTES = {
    "blue": ((16, 40, 82, 212), (96, 165, 250, 235), (56, 189, 248, 255), (224, 242, 254, 255)),
    "red": ((64, 18, 30, 216), (248, 113, 113, 235), (239, 68, 68, 255), (254, 226, 226, 255)),
    "gold": ((42, 30, 14, 214), (251, 191, 36, 235), (245, 158, 11, 255), (254, 243, 199, 255)),
}


def _render_callout_pill(
    destination: Path, width: int, height: int, spec: HudSpec,
) -> Path:
    """Render a crisp white rounded-pill callout label with single red accent word."""
    short = min(width, height)
    text = re.sub(r"[\u00b7\u2022]", "-", spec.headline).upper().strip()
    accent_tok = re.sub(r"[^A-Z0-9]", "", spec.highlight.upper())
    tokens = text.split() or ["NOTE"]
    font_size = max(20, round(short * 0.040))
    font = _load_font(font_size, bold=True, rounded=True)
    pad_x = max(18, round(font_size * 0.72))
    pad_y = max(10, round(font_size * 0.42))

    # 2x supersampled pill for razor-sharp anti-aliased curves
    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    probe = ImageDraw.Draw(layer)
    space_w = max(6, probe.textbbox((0, 0), " ", font=font)[2])
    widths = [probe.textbbox((0, 0), tok, font=font) for tok in tokens]
    total_tw = sum(b[2] - b[0] for b in widths) + space_w * max(0, len(tokens) - 1)
    max_th = max((b[3] - b[1] for b in widths), default=font_size)
    min_top = min((b[1] for b in widths), default=0)

    pill_w = total_tw + pad_x * 2
    pill_h = max_th + pad_y * 2
    margin_x = max(28, round(width * 0.042))
    margin_y = max(26, round(height * 0.052))

    shadow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    s_draw = ImageDraw.Draw(shadow)
    s_draw.rounded_rectangle(
        (margin_x + 2, margin_y + 4, margin_x + pill_w + 2, margin_y + pill_h + 4),
        radius=pill_h // 2,
        fill=(15, 23, 42, 72),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=max(5, round(short * 0.008))))
    layer.alpha_composite(shadow)

    p_draw = ImageDraw.Draw(layer)
    p_draw.rounded_rectangle(
        (margin_x, margin_y, margin_x + pill_w, margin_y + pill_h),
        radius=pill_h // 2,
        fill=(255, 255, 255, 248),
        outline=(203, 213, 225, 220),
        width=max(2, round(short * 0.0025)),
    )
    cursor_x = margin_x + pad_x
    text_y = margin_y + pad_y - min_top
    for tok, box in zip(tokens, widths, strict=True):
        clean_tok = re.sub(r"[^A-Z0-9]", "", tok)
        is_accent = bool(accent_tok) and clean_tok == accent_tok
        color = (220, 38, 38, 255) if is_accent else (30, 41, 59, 255)
        p_draw.text((cursor_x, text_y), tok, font=font, fill=color)
        cursor_x += (box[2] - box[0]) + space_w

    destination.parent.mkdir(parents=True, exist_ok=True)
    layer.save(destination, format="PNG")
    return destination


def _render_stat_strip(destination: Path, width: int, height: int, spec: HudSpec) -> Path:
    """Render a Vox-style high-contrast yellow stat strip centered cleanly above captions."""
    short = min(width, height)
    text = re.sub(r"[\u00b7\u2022]", "-", spec.headline).upper().strip()
    font_size = max(22, round(short * 0.044))
    font = _load_font(font_size, bold=True)
    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    pad_x = max(20, round(font_size * 0.65))
    pad_y = max(10, round(font_size * 0.34))
    bw, bh = min(round(width * 0.9), tw + pad_x * 2), th + pad_y * 2
    x0 = (width - bw) // 2
    y0 = round(height * (0.58 if height > width else 0.72))
    draw.rectangle((x0 + 4, y0 + 5, x0 + bw + 4, y0 + bh + 5), fill=(0, 0, 0, 95))
    draw.rectangle((x0, y0, x0 + bw, y0 + bh), fill=(250, 204, 21, 252))
    draw.text((x0 + (bw - tw) // 2 - bbox[0], y0 + (bh - th) // 2 - bbox[1]), text, font=font, fill=(15, 20, 28, 255))
    destination.parent.mkdir(parents=True, exist_ok=True)
    layer.save(destination, format="PNG")
    return destination


def _render_lower_third(destination: Path, width: int, height: int, spec: HudSpec) -> Path:
    """Render an editorial Vox-style lower-third with vertical yellow accent bar."""
    short = min(width, height)
    f_name = _load_font(max(20, round(short * 0.036)), bold=True)
    f_role = _load_font(max(14, round(short * 0.023)), bold=False)
    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    nb = draw.textbbox((0, 0), spec.headline, font=f_name)
    rb = draw.textbbox((0, 0), spec.highlight or "", font=f_role) if spec.highlight else (0, 0, 0, 0)
    text_w = max(nb[2] - nb[0], rb[2] - rb[0])
    nh, rh = nb[3] - nb[1], (rb[3] - rb[1] + 6) if spec.highlight else 0
    x0 = max(28, round(width * 0.05))
    y0 = round(height * (0.56 if height > width else 0.72))
    bar_w = max(5, round(short * 0.008))
    pad_x, pad_y = 16, 10
    draw.rounded_rectangle(
        (x0, y0, x0 + bar_w + pad_x + text_w + pad_x, y0 + pad_y * 2 + nh + rh),
        radius=4, fill=(10, 12, 18, 198),
    )
    draw.rectangle((x0, y0, x0 + bar_w, y0 + pad_y * 2 + nh + rh), fill=(250, 204, 21, 255))
    draw.text((x0 + bar_w + pad_x, y0 + pad_y - nb[1]), spec.headline, font=f_name, fill=(250, 250, 250, 255))
    if spec.highlight:
        draw.text((x0 + bar_w + pad_x, y0 + pad_y + nh + 6 - rb[1]), spec.highlight, font=f_role, fill=(212, 212, 216, 255))
    destination.parent.mkdir(parents=True, exist_ok=True)
    layer.save(destination, format="PNG")
    return destination


def _render_evidence_card(destination: Path, width: int, height: int, spec: HudSpec) -> Path:
    """Render a LEMMiNO-style obsidian evidence card with date stamp & red underline."""
    short = min(width, height)
    f_stamp = _load_font(max(14, round(short * 0.023)), bold=True)
    f_body = _load_font(max(18, round(short * 0.030)), bold=False)
    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    probe = ImageDraw.Draw(layer)
    max_w = round(width * (0.78 if height > width else 0.44))
    pad = max(18, round(short * 0.028))
    lines = _wrap_text(probe, spec.highlight or spec.headline, f_body, max_w - pad * 2)
    line_h = round((f_body.size if hasattr(f_body, "size") else 24) * 1.38)
    cw = max_w
    ch = pad + 28 + 10 + max(1, len(lines)) * line_h + 10 + pad
    x0 = max(28, round(width * 0.055))
    y0 = max(28, round(height * 0.075))
    shadow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rectangle((x0 + 6, y0 + 8, x0 + cw + 6, y0 + ch + 8), fill=(0, 0, 0, 150))
    layer.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(radius=10)))
    draw = ImageDraw.Draw(layer)
    draw.rectangle((x0, y0, x0 + cw, y0 + ch), fill=(9, 11, 15, 236), outline=(244, 244, 245, 235), width=max(2, round(short * 0.003)))
    stamp = spec.headline.upper() if spec.highlight else "ARCHIVE"
    draw.text((x0 + pad, y0 + pad), stamp, font=f_stamp, fill=(74, 222, 128, 255))
    cy = y0 + pad + 32
    for idx, line in enumerate(lines):
        draw.text((x0 + pad, cy), line, font=f_body, fill=(244, 244, 245, 255))
        if idx == len(lines) - 1:
            lw = draw.textbbox((0, 0), line, font=f_body)[2]
            uy = cy + round((f_body.size if hasattr(f_body, "size") else 24) * 1.15)
            draw.line((x0 + pad, uy, x0 + pad + min(lw, cw - pad * 2), uy), fill=(239, 68, 68, 245), width=max(2, round(short * 0.0035)))
        cy += line_h
    destination.parent.mkdir(parents=True, exist_ok=True)
    layer.save(destination, format="PNG")
    return destination


def _render_source_card(destination: Path, width: int, height: int, spec: HudSpec) -> Path:
    """Render an archival paper source-citation excerpt with subtle yellow highlight."""
    short = min(width, height)
    f_hdr = _load_font(max(13, round(short * 0.020)), bold=True)
    f_body = _load_font(max(16, round(short * 0.027)), bold=False)
    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    probe = ImageDraw.Draw(layer)
    cw = round(width * (0.80 if height > width else 0.44))
    pad = max(16, round(short * 0.026))
    lines = _wrap_text(probe, spec.highlight or spec.headline, f_body, cw - pad * 2)
    line_h = round((f_body.size if hasattr(f_body, "size") else 22) * 1.36)
    ch = pad + 24 + 8 + max(1, len(lines)) * line_h + pad
    x0 = width - cw - max(28, round(width * 0.045))
    y0 = max(26, round(height * 0.055))
    shadow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle((x0 + 4, y0 + 6, x0 + cw + 4, y0 + ch + 6), radius=6, fill=(0, 0, 0, 120))
    layer.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(radius=8)))
    draw = ImageDraw.Draw(layer)
    draw.rounded_rectangle((x0, y0, x0 + cw, y0 + ch), radius=6, fill=(246, 241, 230, 248), outline=(180, 170, 152, 220), width=2)
    draw.text((x0 + pad, y0 + pad), f"SOURCE: {spec.headline.upper()}", font=f_hdr, fill=(100, 86, 68, 255))
    cy = y0 + pad + 28
    for idx, line in enumerate(lines):
        if idx == 0:
            lw = draw.textbbox((0, 0), line, font=f_body)[2]
            draw.rectangle((x0 + pad - 3, cy + 2, x0 + pad + lw + 4, cy + line_h - 4), fill=(253, 224, 71, 145))
        draw.text((x0 + pad, cy), line, font=f_body, fill=(28, 25, 23, 255))
        cy += line_h
    destination.parent.mkdir(parents=True, exist_ok=True)
    layer.save(destination, format="PNG")
    return destination


def render_hud_layer(
    destination: Path, width: int, height: int, spec: HudSpec,
) -> Path:
    """Render a transparent RGBA layer containing a sharp HUD card or overlay badge."""
    if spec.accent == "callout" or spec.badge in {"CALLOUT", "LABEL", "BADGE"}:
        return _render_callout_pill(destination, width, height, spec)
    if spec.accent == "stat" or spec.badge == "STAT":
        return _render_stat_strip(destination, width, height, spec)
    if spec.accent == "lower" or spec.badge == "LOWER":
        return _render_lower_third(destination, width, height, spec)
    if spec.accent == "evidence" or spec.badge == "EVIDENCE":
        return _render_evidence_card(destination, width, height, spec)
    if spec.accent == "source" or spec.badge == "SOURCE":
        return _render_source_card(destination, width, height, spec)
    short = min(width, height)
    bg_rgba, border_rgba, badge_rgba, text_rgba = _HUD_PALETTES.get(spec.accent, _HUD_PALETTES["blue"])

    margin_x = max(28, round(width * 0.045))
    margin_y = max(28, round(height * 0.055))
    panel_w = min(round(width * 0.42), max(280, round(short * 0.65)))
    pad = max(14, round(panel_w * 0.055))
    radius = max(10, round(short * 0.018))

    font_badge = _load_font(max(13, round(short * 0.021)), bold=True)
    font_main = _load_font(max(17, round(short * 0.031)), bold=True)
    font_hl = _load_font(max(24, round(short * 0.052)), bold=True)

    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    probe = ImageDraw.Draw(layer)
    lines = _wrap_text(probe, spec.headline, font_main, panel_w - pad * 2)
    line_h = round((font_main.size if hasattr(font_main, "size") else 22) * 1.28)
    badge_h = max(22, round((font_badge.size if hasattr(font_badge, "size") else 14) * 1.55))
    hl_h = round((font_hl.size if hasattr(font_hl, "size") else 32) * 1.25) if spec.highlight else 0
    panel_h = pad + badge_h + 10 + max(1, len(lines)) * line_h + (8 + hl_h if hl_h else 0) + pad

    glow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    g_draw = ImageDraw.Draw(glow)
    g_draw.rounded_rectangle(
        (margin_x - 3, margin_y - 3, margin_x + panel_w + 3, margin_y + panel_h + 3),
        radius=radius + 3,
        outline=(border_rgba[0], border_rgba[1], border_rgba[2], 145),
        width=max(3, round(short * 0.005)),
    )
    glow = glow.filter(ImageFilter.GaussianBlur(radius=max(6, round(short * 0.014))))
    layer.alpha_composite(glow)

    panel = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    p_draw = ImageDraw.Draw(panel)
    p_draw.rounded_rectangle(
        (margin_x, margin_y, margin_x + panel_w, margin_y + panel_h),
        radius=radius,
        fill=bg_rgba,
        outline=border_rgba,
        width=max(2, round(short * 0.003)),
    )

    b_box = p_draw.textbbox((0, 0), spec.badge, font=font_badge)
    b_w = (b_box[2] - b_box[0]) + 18
    p_draw.rounded_rectangle(
        (margin_x + pad, margin_y + pad, margin_x + pad + b_w, margin_y + pad + badge_h),
        radius=max(5, badge_h // 4),
        fill=badge_rgba,
    )
    p_draw.text(
        (margin_x + pad + 9, margin_y + pad + (badge_h - (b_box[3] - b_box[1])) // 2 - b_box[1]),
        spec.badge,
        font=font_badge,
        fill=(10, 14, 24, 255),
    )

    y = margin_y + pad + badge_h + 10
    for line in lines:
        p_draw.text((margin_x + pad, y), line, font=font_main, fill=text_rgba)
        y += line_h

    if spec.highlight:
        y += 6
        p_draw.text((margin_x + pad, y), spec.highlight, font=font_hl, fill=border_rgba)

    layer.alpha_composite(panel)
    destination.parent.mkdir(parents=True, exist_ok=True)
    layer.save(destination, format="PNG")
    return destination


def render_hud_overlay(
    image_path: Path, destination: Path, spec: HudSpec,
) -> Path:
    """Composite a sharp translucent HUD window onto the top-left of an image."""
    with Image.open(image_path) as raw:
        base = raw.convert("RGBA")
    width, height = base.size
    layer_path = destination.with_suffix(".layer.png")
    try:
        render_hud_layer(layer_path, width, height, spec)
        with Image.open(layer_path) as layer:
            base.alpha_composite(layer.convert("RGBA"))
    finally:
        layer_path.unlink(missing_ok=True)
    destination.parent.mkdir(parents=True, exist_ok=True)
    base.convert("RGB").save(destination, format="PNG")
    return destination


def render_explainer_card(
    destination: Path,
    width: int,
    height: int,
    *,
    title: str,
    accent_word: str = "",
    chapter: str = "",
    bars: list[ChartBar] | None = None,
    footnote: str = "",
    accent_rgb: tuple[int, int, int] = (37, 99, 235),
) -> Path:
    """Render a crisp off-white motion-graphic data/explainer slide."""
    canvas = Image.new("RGB", (width, height), (244, 246, 249))
    draw = ImageDraw.Draw(canvas)
    # Soft subtle corner vignette
    vignette = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    v_draw = ImageDraw.Draw(vignette)
    v_draw.rectangle((0, 0, width, height), outline=(210, 216, 226, 120), width=max(12, min(width, height) // 36))
    vignette = vignette.filter(ImageFilter.GaussianBlur(radius=max(16, min(width, height) // 20)))
    canvas = Image.alpha_composite(canvas.convert("RGBA"), vignette).convert("RGB")
    draw = ImageDraw.Draw(canvas)

    short = min(width, height)
    pad_x = round(width * 0.08)
    pad_y = round(height * 0.09)

    # Top-right chapter badge
    if chapter:
        f_chap = _load_font(max(16, round(short * 0.032)), bold=True)
        bbox = draw.textbbox((0, 0), chapter, font=f_chap)
        bw = (bbox[2] - bbox[0]) + 32
        bh = (bbox[3] - bbox[1]) + 18
        bx = width - pad_x - bw
        by = round(height * 0.055)
        draw.rounded_rectangle((bx, by, bx + bw, by + bh), radius=bh // 2, fill=accent_rgb)
        draw.text((bx + 16, by + 9 - bbox[1]), chapter, font=f_chap, fill=(255, 255, 255))

    # Crisp headline with single keyword accent highlight
    f_title = _load_font(max(26, round(short * (0.058 if bars else 0.088))), bold=True)
    headline_y = pad_y + (12 if chapter else 36)
    lines = _wrap_text(draw, title, f_title, width - pad_x * 2)
    accent_lower = accent_word.strip().lower()
    line_step = round((f_title.size if hasattr(f_title, "size") else 44) * 1.25)
    for line in lines:
        cursor_x = pad_x
        if not bars:
            lw = draw.textbbox((0, 0), line, font=f_title)[2]
            cursor_x = (width - lw) // 2
            headline_y = max(headline_y, height // 2 - (len(lines) * line_step) // 2)
        for token in line.split():
            clean_tok = re.sub(r"[^a-z0-9]", "", token.lower())
            color = accent_rgb if accent_lower and clean_tok == accent_lower else (22, 26, 36)
            word_txt = token + " "
            draw.text((cursor_x, headline_y), word_txt, font=f_title, fill=color)
            tb = draw.textbbox((0, 0), word_txt, font=f_title)
            cursor_x += tb[2] - tb[0]
        headline_y += line_step

    # Optional horizontal vector bar chart
    if bars:
        max_val = max((max(0.01, b.value) for b in bars), default=1.0)
        f_lbl = _load_font(max(18, round(short * 0.036)), bold=True)
        f_val = _load_font(max(18, round(short * 0.036)), bold=True)
        chart_top = headline_y + round(short * 0.06)
        chart_bottom = height - pad_y - (42 if footnote else 16)
        row_h = max(36, (chart_bottom - chart_top) // max(1, len(bars)))
        bar_h = min(46, max(24, round(row_h * 0.62)))
        lbl_col_w = round(width * 0.22)
        val_col_w = round(width * 0.14)
        bar_x0 = pad_x + lbl_col_w
        bar_max_w = max(120, width - pad_x * 2 - lbl_col_w - val_col_w)

        for idx, item in enumerate(bars):
            cy = chart_top + idx * row_h + (row_h - bar_h) // 2
            lb = draw.textbbox((0, 0), item.label, font=f_lbl)
            draw.text(
                (bar_x0 - 18 - (lb[2] - lb[0]), cy + (bar_h - (lb[3] - lb[1])) // 2 - lb[1]),
                item.label,
                font=f_lbl,
                fill=(36, 42, 54),
            )
            bw = max(16, round(bar_max_w * (max(0.0, item.value) / max_val)))
            draw.rounded_rectangle((bar_x0, cy, bar_x0 + bar_max_w, cy + bar_h), radius=bar_h // 4, fill=(228, 232, 240))
            draw.rounded_rectangle((bar_x0, cy, bar_x0 + bw, cy + bar_h), radius=bar_h // 4, fill=item.color)
            vb = draw.textbbox((0, 0), item.display_value, font=f_val)
            draw.text(
                (bar_x0 + bw + 14, cy + (bar_h - (vb[3] - vb[1])) // 2 - vb[1]),
                item.display_value,
                font=f_val,
                fill=(22, 26, 36),
            )

    if footnote:
        f_foot = _load_font(max(13, round(short * 0.023)), bold=False)
        fb = draw.textbbox((0, 0), footnote, font=f_foot)
        draw.text(((width - (fb[2] - fb[0])) // 2, height - pad_y + 6), footnote, font=f_foot, fill=(100, 110, 128))

    destination.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(destination, format="PNG")
    return destination
