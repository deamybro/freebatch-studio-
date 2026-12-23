"""Render an original animated stickman motion-graphic explainer video:
'Which Phone Actually Lasts Longest?'

Uses real Google Gemini TTS (Charon), our 30 fps Explainer Studio renderer
(app/explainer_studio.py), procedural SFX (app/sfx.py), and ducked lo-fi
explainer music bed (app/music.py).
"""

from __future__ import annotations

import asyncio
import math
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import httpx
from PIL import Image, ImageDraw, ImageFilter

from app.config import get_settings
from app.explainer_studio import (
    BrandTile,
    ExplainerScene,
    _darken,
    _horizontal_motion_blur,
    _lerp_color,
    _lighten,
    clamp01,
    draw_accent_lines,
    draw_brand_tile,
    draw_chrome,
    draw_hero_phone,
    draw_stickman,
    draw_stroked_text,
    draw_vector_icon,
    ease_in_out_cubic,
    ease_out_back,
    ease_out_cubic,
    load_font,
    render_explainer_video,
)
from app.google_ai import GoogleAIClient
from app.media_toolchain import _prefer_bundled, trim_wav_silence
from app.music import ensure_music_bed
from app.sfx import ensure_sfx_file

WIDTH, HEIGHT, FPS = 1280, 720, 30

TILES: dict[str, BrandTile] = {
    "apple": BrandTile("apple", "Apple", (107, 114, 128), (71, 85, 105), (99, 102, 241), (59, 130, 246)),
    "samsung": BrandTile("samsung", "Samsung", (37, 99, 235), (29, 78, 216), (30, 64, 175), (96, 165, 250)),
    "pixel": BrandTile("pixel", "Pixel", (14, 165, 233), (2, 132, 199), (14, 165, 233), (56, 189, 248)),
    "fairphone": BrandTile("fairphone", "Fairphone", (22, 163, 74), (21, 128, 61), (34, 197, 94), (74, 222, 128)),
    "oneplus": BrandTile("oneplus", "OnePlus", (220, 38, 38), (185, 28, 28), (239, 68, 68), (248, 113, 113)),
    "xiaomi": BrandTile("xiaomi", "Xiaomi", (245, 158, 11), (217, 119, 6), (249, 115, 22), (251, 191, 36)),
    "battery": BrandTile("battery", "Battery", (22, 163, 74), (16, 185, 129), (34, 197, 94), (16, 185, 129)),
    "which": BrandTile("which", "Which?", (22, 163, 74), (37, 99, 235), (34, 197, 94), (59, 130, 246)),
}
CAROUSEL_ORDER = ["apple", "samsung", "pixel", "fairphone", "oneplus", "xiaomi", "battery", "which"]


def _tile_symbol(key: str) -> str:
    return "battery" if key == "battery" else ("question" if key == "which" else "phone")


def _draw_carousel_strip(canvas: Image.Image, center_idx: float, blur_strength: float) -> None:
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    spacing = 278
    base_y = HEIGHT * 0.43
    for i, key in enumerate(CAROUSEL_ORDER):
        cx = WIDTH * 0.5 + (i - center_idx) * spacing
        if cx < -240 or cx > WIDTH + 240:
            continue
        dist = abs(i - center_idx)
        scale = 1.0 - 0.14 * min(1.0, dist)
        draw_brand_tile(
            layer, cx, base_y, round(192 * scale), TILES[key],
            show_caption=True, badge_symbol=_tile_symbol(key), shadow=True,
        )
    if blur_strength > 1.2:
        layer = _horizontal_motion_blur(layer, blur_strength)
    canvas.paste(layer, (0, 0), layer)


def make_carousel_scene(
    scene_id: str, start_key: str, end_key: str, narration: str,
) -> ExplainerScene:
    s_idx = CAROUSEL_ORDER.index(start_key)
    e_idx = CAROUSEL_ORDER.index(end_key)
    target = TILES[end_key]

    def render(frame: Image.Image, t: float, dur: float, prog: float) -> Image.Image:
        sweep_start = 0.25
        sweep_end = min(dur * 0.62, 1.60)
        u = ease_in_out_cubic((t - sweep_start) / max(0.28, sweep_end - sweep_start))
        center = s_idx + (e_idx - s_idx) * u
        vel = math.sin(math.pi * clamp01((t - sweep_start) / max(0.28, sweep_end - sweep_start)))
        blur = vel * min(16.0, abs(e_idx - s_idx) * 7.0)
        _draw_carousel_strip(frame, center, blur)
        draw_chrome(frame, progress=prog, accent=target.color, docked_tile=None)
        return frame

    return ExplainerScene(
        scene_id=scene_id, narration=narration, brand_key=end_key,
        renderer=render, sfx_events=[("whoosh", 0.42, 0.28)], min_duration=2.4,
    )


def make_hero_phone_scene(
    scene_id: str, brand_key: str, subtitle: str, narration: str,
) -> ExplainerScene:
    tile = TILES[brand_key]

    def render(frame: Image.Image, t: float, dur: float, prog: float) -> Image.Image:
        enter = ease_out_cubic(t / 0.42)
        y_off = (1.0 - enter) * 280.0
        blur_v = (1.0 - clamp01(t / 0.34)) * 14.0
        dock_pop = ease_out_back(t / 0.38)
        draw_hero_phone(
            frame, WIDTH * 0.5, HEIGHT * 0.40 + y_off, 208, tile,
            subtitle=subtitle if t > 0.16 else "", blur_v=blur_v,
        )
        draw_chrome(frame, progress=prog, accent=tile.color, docked_tile=tile, dock_symbol=_tile_symbol(brand_key), dock_pop=dock_pop)
        return frame

    return ExplainerScene(
        scene_id=scene_id, narration=narration, brand_key=brand_key,
        renderer=render, sfx_events=[("snap", 0.10, 0.22)], min_duration=3.2,
    )


def make_stickman_scene(
    scene_id: str, brand_key: str, pose: str, lines: list[str],
    accent_words: dict[str, tuple[int, int, int]], narration: str,
    *, badge_icon: str | None = None,
) -> ExplainerScene:
    tile = TILES[brand_key]
    font_main = load_font(46, bold=True)

    def render(frame: Image.Image, t: float, dur: float, prog: float) -> Image.Image:
        enter = ease_out_cubic(t / 0.42)
        sx = WIDTH * 0.22 - (1.0 - enter) * 140.0
        draw_stickman(frame, sx, HEIGHT * 0.94, 575, pose=pose, t=t, accent=tile.color)
        if badge_icon:
            ic_pop = ease_out_back((t - 0.14) / 0.38)
            if ic_pop > 0.05:
                draw_vector_icon(frame, WIDTH * 0.45, HEIGHT * 0.47, max(24, round(156 * ic_pop)), badge_icon, color=tile.color)
            tx = WIDTH * 0.74
        else:
            tx = WIDTH * 0.65
        text_alpha = clamp01((t - 0.12) / 0.30)
        text_y = HEIGHT * 0.46 - (len(lines) * 58) / 2.0
        draw_accent_lines(
            ImageDraw.Draw(frame), lines, tx, text_y, font_main,
            accent_words=accent_words, line_gap=1.28, align="center", alpha=text_alpha,
        )
        draw_chrome(frame, progress=prog, accent=tile.color, docked_tile=tile, dock_symbol=_tile_symbol(brand_key))
        return frame

    return ExplainerScene(
        scene_id=scene_id, narration=narration, brand_key=brand_key,
        renderer=render, sfx_events=[("snap", 0.18, 0.20)], min_duration=3.2,
    )


def make_bar_chart_scene(
    scene_id: str, brand_key: str, title: str,
    rows: list[tuple[str, float, str, tuple[int, int, int]]],
    footnote: str, narration: str,
) -> ExplainerScene:
    tile = TILES[brand_key]
    max_val = max(v for _, v, _, _ in rows)
    f_title = load_font(34, bold=True)
    f_label = load_font(26, bold=True)
    f_val = load_font(26, bold=True)
    f_foot = load_font(17, bold=False)

    def render(frame: Image.Image, t: float, dur: float, prog: float) -> Image.Image:
        d = ImageDraw.Draw(frame)
        d.text((WIDTH * 0.48, 72), title, font=f_title, fill=(20, 24, 32), anchor="mm")
        top_y = 148
        row_h = 74
        bar_h = 44
        bar_x0 = 335
        bar_max_w = 695
        for i, (label, val, disp, col) in enumerate(rows):
            stagger = 0.22 + i * 0.55
            p = ease_out_cubic((t - stagger) / 0.72)
            cy = top_y + i * row_h
            # Row label slides slightly on arrival
            lbl_alpha = clamp01((t - stagger + 0.12) / 0.22)
            lbl_col = _lerp_color((248, 248, 248), (24, 28, 36), lbl_alpha)
            d.text((bar_x0 - 22, cy + bar_h / 2), label, font=f_label, fill=lbl_col, anchor="rm")
            # Background track
            d.rounded_rectangle((bar_x0, cy, bar_x0 + bar_max_w, cy + bar_h), radius=10, fill=(228, 232, 238))
            if p > 0.02:
                bw = max(24, round(bar_max_w * (val / max_val) * p))
                d.rounded_rectangle(
                    (bar_x0, cy, bar_x0 + bw, cy + bar_h),
                    radius=10, fill=col, outline=(22, 24, 30), width=3,
                )
                # Subtle top gloss sheen strip inside bar
                d.rounded_rectangle(
                    (bar_x0 + 4, cy + 4, bar_x0 + bw - 4, cy + 14),
                    radius=5, fill=_lighten(col, 0.30),
                )
                if p > 0.65:
                    vp = clamp01((p - 0.65) / 0.35)
                    vcol = _lerp_color((252, 252, 252), (20, 24, 32), vp)
                    d.text((bar_x0 + bw + 18, cy + bar_h / 2), disp, font=f_val, fill=vcol, anchor="lm")
        d.text((WIDTH * 0.50, HEIGHT - 42), footnote, font=f_foot, fill=(108, 116, 130), anchor="mm")
        draw_chrome(frame, progress=prog, accent=tile.color, docked_tile=tile, dock_symbol=_tile_symbol(brand_key))
        return frame

    sfx = [("snap", 0.28 + i * 0.55, 0.16) for i in range(len(rows))]
    return ExplainerScene(
        scene_id=scene_id, narration=narration, brand_key=brand_key,
        renderer=render, sfx_events=sfx, min_duration=6.5,
    )


def make_teardown_scene(
    scene_id: str, brand_key: str, title: str,
    callouts: list[tuple[str, str, tuple[int, int, int]]], footnote: str, narration: str,
) -> ExplainerScene:
    tile = TILES[brand_key]
    f_title = load_font(33, bold=True)
    f_name = load_font(24, bold=True)
    f_pill = load_font(20, bold=True)
    f_foot = load_font(17, bold=False)

    def render(frame: Image.Image, t: float, dur: float, prog: float) -> Image.Image:
        d = ImageDraw.Draw(frame)
        d.text((WIDTH * 0.48, 72), title, font=f_title, fill=(20, 24, 32), anchor="mm")

        enter = ease_out_cubic(t / 0.48)
        px0 = 155 - round((1.0 - enter) * 140)
        py0, pw, ph = 148, 250, 445
        # Opened modular phone schematic
        d.rounded_rectangle((px0, py0, px0 + pw, py0 + ph), radius=28, fill=(52, 62, 74), outline=(20, 24, 32), width=5)
        d.rounded_rectangle((px0 + 18, py0 + 22, px0 + pw - 18, py0 + 135), radius=14, fill=(38, 46, 56), outline=(20, 24, 32), width=3)
        # Dual camera lenses
        d.ellipse((px0 + 36, py0 + 40, px0 + 84, py0 + 88), fill=(18, 22, 28), outline=(148, 163, 184), width=3)
        d.ellipse((px0 + 36, py0 + 96, px0 + 72, py0 + 128), fill=(18, 22, 28), outline=(148, 163, 184), width=3)
        # Large removable green battery block
        d.rounded_rectangle((px0 + 22, py0 + 152, px0 + pw - 22, py0 + 355), radius=12, fill=(34, 197, 94), outline=(20, 24, 32), width=4)
        d.text((px0 + pw / 2, py0 + 252), "BATTERY", font=load_font(22, bold=True), fill=(255, 255, 255), anchor="mm")
        # Modular bottom USB-C daughterboard
        d.rounded_rectangle((px0 + 22, py0 + 372, px0 + pw - 22, py0 + ph - 18), radius=10, fill=(20, 184, 166), outline=(20, 24, 32), width=3)
        d.text((px0 + pw / 2, py0 + 400), "USB-C", font=load_font(18, bold=True), fill=(255, 255, 255), anchor="mm")

        # Staggered callout cards on right
        card_x0 = 515
        card_w = 570
        card_h = 66
        anchors_y = (py0 + 252, py0 + 185, py0 + 402, py0 + 318)
        for i, (part, badge, col) in enumerate(callouts):
            cp = ease_out_back((t - (0.35 + i * 0.42)) / 0.36)
            if cp <= 0.05:
                continue
            cy = 175 + i * 96
            ay = anchors_y[i % len(anchors_y)]
            lx0 = px0 + pw + 6
            elbow_x = (lx0 + card_x0) // 2
            # Clean stepped dotted leader line pointing to actual internal module
            for lx in range(int(lx0), int(elbow_x), 12):
                d.line((lx, ay, min(lx + 6, elbow_x), ay), fill=(110, 120, 136), width=3)
            y_step = 12 if cy + card_h // 2 >= ay else -12
            for ly in range(int(ay), int(cy + card_h // 2), y_step):
                d.line((elbow_x, ly, elbow_x, ly + y_step // 2), fill=(110, 120, 136), width=3)
            for lx in range(int(elbow_x), card_x0 - 6, 12):
                d.line((lx, cy + card_h // 2, min(lx + 6, card_x0 - 6), cy + card_h // 2), fill=(110, 120, 136), width=3)
            d.ellipse((lx0 - 8, ay - 6, lx0 + 4, ay + 6), fill=col, outline=(24, 28, 36), width=2)
            # Callout pill card
            d.rounded_rectangle((card_x0, cy, card_x0 + card_w, cy + card_h), radius=14, fill=(255, 255, 255), outline=(24, 28, 36), width=3)
            d.text((card_x0 + 26, cy + card_h // 2), part, font=f_name, fill=(20, 24, 32), anchor="lm")
            bw = 170
            bx0 = card_x0 + card_w - bw - 16
            d.rounded_rectangle((bx0, cy + 13, bx0 + bw, cy + card_h - 13), radius=20, fill=col, outline=(24, 28, 36), width=2)
            d.text((bx0 + bw / 2, cy + card_h // 2), badge, font=f_pill, fill=(255, 255, 255), anchor="mm")

        d.text((WIDTH * 0.50, HEIGHT - 42), footnote, font=f_foot, fill=(108, 116, 130), anchor="mm")
        draw_chrome(frame, progress=prog, accent=tile.color, docked_tile=tile, dock_symbol=_tile_symbol(brand_key))
        return frame

    sfx = [("snap", 0.38 + i * 0.42, 0.14) for i in range(len(callouts))]
    return ExplainerScene(
        scene_id=scene_id, narration=narration, brand_key=brand_key,
        renderer=render, sfx_events=sfx, min_duration=4.5,
    )


def make_timeline_scene(
    scene_id: str, brand_key: str, title: str,
    bars: list[tuple[str, float, float, str, tuple[int, int, int], bool]],
    today_year: float, punch_lines: list[str], accent_words: dict[str, tuple[int, int, int]],
    narration: str,
) -> ExplainerScene:
    tile = TILES[brand_key]
    y_min, y_max = 2020, 2034
    x0, x1 = 365, 1110
    f_title = load_font(32, bold=True)
    f_lbl = load_font(23, bold=True)
    f_yr = load_font(18, bold=False)
    f_bar = load_font(21, bold=True)
    f_punch = load_font(36, bold=True)

    def year_x(yr: float) -> float:
        return x0 + (yr - y_min) / (y_max - y_min) * (x1 - x0)

    def render(frame: Image.Image, t: float, dur: float, prog: float) -> Image.Image:
        d = ImageDraw.Draw(frame)
        d.text((WIDTH * 0.48, 46), title, font=f_title, fill=(20, 24, 32), anchor="mm")

        top_y = 142
        row_h = 54
        bar_h = 36
        chart_bot = top_y + len(bars) * row_h + 6

        # Vertical year gridlines
        for yr in range(y_min, y_max + 1, 2):
            gx = year_x(yr)
            d.line((gx, top_y - 10, gx, chart_bot), fill=(224, 228, 236), width=2)
            d.text((gx, chart_bot + 16), str(yr), font=f_yr, fill=(100, 110, 126), anchor="mt")

        # Draw red dashed "today" line BEHIND the bars so bar text stays 100% readable!
        tp = ease_out_cubic((t - 0.9) / 0.55)
        if tp > 0.02:
            tx = year_x(today_year)
            y_end = top_y - 14 + (chart_bot - (top_y - 14)) * tp
            cur_y = top_y - 14
            while cur_y < y_end:
                d.line((tx, cur_y, tx, min(cur_y + 9, y_end)), fill=(220, 38, 38), width=3)
                cur_y += 15
            d.text((tx, top_y - 24), "today", font=load_font(20, bold=True), fill=(220, 38, 38), anchor="mb")

        for i, (label, start_yr, end_yr, tag, col, dotted) in enumerate(bars):
            bp = ease_out_cubic((t - (0.18 + i * 0.34)) / 0.65)
            cy = top_y + i * row_h
            d.text((x0 - 20, cy + bar_h / 2), label, font=f_lbl, fill=(24, 28, 36), anchor="rm")
            if bp > 0.02:
                bx0 = year_x(start_yr)
                bx1 = bx0 + (year_x(end_yr) - bx0) * bp
                d.rounded_rectangle(
                    (bx0, cy, max(bx0 + 18, bx1), cy + bar_h),
                    radius=8, fill=col, outline=(22, 24, 30), width=3,
                )
                if bp > 0.58:
                    draw_stroked_text(d, ((bx0 + bx1) / 2, cy + bar_h / 2), tag, f_bar, (255, 255, 255),
                                      stroke_fill=(20, 24, 32), stroke_width=3, anchor="mm")
                if dotted and bp > 0.90:
                    for dx in range(int(bx1) + 8, int(bx1) + 46, 12):
                        d.ellipse((dx, cy + bar_h / 2 - 3, dx + 6, cy + bar_h / 2 + 3), fill=col)

        p_alpha = clamp01((t - 1.45) / 0.35)
        draw_accent_lines(d, punch_lines, WIDTH * 0.50, 560, f_punch, accent_words=accent_words, line_gap=1.24, alpha=p_alpha)
        draw_chrome(frame, progress=prog, accent=tile.color, docked_tile=tile, dock_symbol=_tile_symbol(brand_key))
        return frame

    return ExplainerScene(
        scene_id=scene_id, narration=narration, brand_key=brand_key,
        renderer=render, sfx_events=[("snap", 0.25, 0.14), ("snap", 1.25, 0.16)], min_duration=5.8,
    )


def make_verdict_scene(
    scene_id: str, title: str,
    tiers: list[tuple[str, str, tuple[int, int, int]]], narration: str,
) -> ExplainerScene:
    tile = TILES["which"]
    f_title = load_font(30, bold=True)
    f_tier = load_font(22, bold=True)
    f_body = load_font(24, bold=True)

    def render(frame: Image.Image, t: float, dur: float, prog: float) -> Image.Image:
        d = ImageDraw.Draw(frame)
        d.text((WIDTH * 0.48, 86), title, font=f_title, fill=(35, 42, 54), anchor="mm")
        row_x0 = 138
        row_w = 975
        row_h = 84
        pill_w = 228
        for i, (pill, body, col) in enumerate(tiers):
            tp = ease_out_cubic((t - (0.20 + i * 0.48)) / 0.42)
            if tp <= 0.02:
                continue
            y = 158 + i * 112 + round((1.0 - tp) * 28)
            d.rounded_rectangle((row_x0, y, row_x0 + row_w, y + row_h), radius=14,
                                fill=(255, 255, 255), outline=_darken(col, 0.08), width=4)
            d.rounded_rectangle((row_x0, y, row_x0 + pill_w, y + row_h), radius=14, fill=col, outline=_darken(col, 0.08), width=3)
            d.rectangle((row_x0 + pill_w - 16, y + 3, row_x0 + pill_w, y + row_h - 3), fill=col)
            d.text((row_x0 + pill_w / 2, y + row_h / 2), pill, font=f_tier, fill=(255, 255, 255), anchor="mm")
            d.text((row_x0 + pill_w + 30, y + row_h / 2), body, font=f_body, fill=(24, 28, 36), anchor="lm")
        draw_chrome(frame, progress=prog, accent=tile.color, docked_tile=tile, dock_symbol="question")
        return frame

    sfx = [("snap", 0.25 + i * 0.48, 0.14) for i in range(len(tiers))]
    return ExplainerScene(
        scene_id=scene_id, narration=narration, brand_key="which",
        renderer=render, sfx_events=sfx, min_duration=6.5,
    )


def build_scenes() -> list[ExplainerScene]:
    return [
        make_carousel_scene(
            "01_intro_carousel", "pixel", "apple",
            "Apple. Every phone brand claims it's built to last. So which one actually survives the longest?",
        ),
        make_hero_phone_scene(
            "02_apple_hero", "apple", "no written promise - about 6 to 8 yrs in practice",
            "Apple doesn't print a fixed number of update years on paper. In practice, iPhones get roughly six to seven major iOS versions, and security patches often stretch to eight years.",
        ),
        make_stickman_scene(
            "03_stickman_question", "apple", "think",
            ["how long does the", "battery really last?"],
            {"battery": (22, 163, 74), "really": (245, 158, 11)},
            "Great software is only half the story. The real question is simple: how long does the battery actually hold up?",
        ),
        make_bar_chart_scene(
            "04_battery_cycles", "battery",
            "EU EPREL rated cycles to 80% health",
            [
                ("Galaxy S25", 2000, "2,000 cycles", (37, 99, 235)),
                ("Fairphone 5", 1300, "1,300 cycles", (22, 163, 74)),
                ("OnePlus 13", 1200, "1,200 cycles", (220, 38, 38)),
                ("iPhone 15 / 16", 1000, "1,000 cycles", (107, 114, 128)),
                ("Pixel 9", 1000, "1,000 cycles", (14, 165, 233)),
                ("Xiaomi 15", 1000, "1,000 cycles", (245, 158, 11)),
            ],
            "Source: EU EPREL energy registry (2025+) & Apple battery ratings | iPhone 14 was 500 cycles",
            "Europe's energy registry forces brands to declare real battery cycles. iPhone fifteen and sixteen hit one thousand — double the old iPhone fourteen. Pixel nine and Xiaomi fifteen also list one thousand. OnePlus thirteen reaches twelve hundred. Fairphone five hits thirteen hundred. And the Samsung Galaxy S25? Two thousand cycles.",
        ),
        make_stickman_scene(
            "05_samsung_twist", "samsung", "surprise",
            ["S25: rated for", "2,000 cycles"],
            {"2,000": (37, 99, 235)},
            "That's more than double the eight hundred cycle legal minimum before dipping below eighty percent health.",
            badge_icon="battery",
        ),
        make_carousel_scene(
            "06_to_fairphone", "samsung", "fairphone",
            "Next up, Fairphone — which plays a completely different game.",
        ),
        make_teardown_scene(
            "07_fairphone_teardown", "fairphone",
            "Fairphone 5, opened",
            [
                ("Battery", "swappable", (22, 163, 74)),
                ("Display", "10 min swap", (22, 163, 74)),
                ("USB-C port", "modular", (20, 184, 166)),
                ("Security updates", "8+ years", (37, 99, 235)),
            ],
            "Modular repairability | EU EPREL declared 1,300 cycles",
            "Instead of sealing the battery inside with glue, Fairphone five lets you swap the battery, screen, and USB-C port yourself — backed by at least eight years of support.",
        ),
        make_timeline_scene(
            "08_updates_timeline", "pixel",
            "years of software updates (from launch)",
            [
                ("Fairphone 5 (2023)", 2023, 2031, "8+ years", (22, 163, 74), True),
                ("Galaxy S25 (2025)", 2025, 2032, "7 years", (37, 99, 235), False),
                ("Pixel 9 (2024)", 2024, 2031, "7 years", (14, 165, 233), False),
                ("OnePlus 13 (2025)", 2025, 2031, "6 yrs sec", (220, 38, 38), False),
                ("Xiaomi 15 (2025)", 2025, 2031, "5–6 yrs", (245, 158, 11), False),
                ("iPhone 15 (2023)", 2023, 2030, "6–8 yrs?", (107, 114, 128), True),
            ],
            2026.9,
            ["the 7 years start at launch,", "not when you bought it"],
            {"launch": (220, 38, 38), "not": (220, 38, 38)},
            "One catch before buying a discounted older flagship: those update years count from launch day, not when you unbox it.",
        ),
        make_verdict_scene(
            "09_verdict",
            "our read of the data, not a measured lifespan",
            [
                ("Longest overall", "Galaxy S25, Pixel 9", (22, 163, 74)),
                ("If you repair it", "Fairphone 5", (14, 165, 233)),
                ("In the middle", "iPhone 15/16, OnePlus 13, Xiaomi 15", (245, 158, 11)),
                ("Shortest", "Entry-level budget Android (2 OS yrs)", (220, 38, 38)),
            ],
            "So here's our read of the data, not a lab guarantee. Galaxy S25 and Pixel nine lead overall. Fairphone five wins if you repair your own phone. iPhone fifteen, OnePlus thirteen, and Xiaomi fifteen land comfortably in the middle — while cheap budget phones often stop getting major upgrades after just two years.",
        ),
    ]


def _wav_duration(path: Path) -> float:
    with wave.open(str(path), "rb") as handle:
        return handle.getnframes() / handle.getframerate()


async def build_video(out_dir: Path, version_tag: str = "v1") -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    audio_dir = out_dir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    sfx_dir = out_dir / "sfx"
    ffmpeg = _prefer_bundled("ffmpeg", "ffmpeg.exe")
    settings = get_settings()
    scenes = build_scenes()

    # 1) Synthesize real studio voiceover (cached across iterations!)
    async with httpx.AsyncClient(timeout=httpx.Timeout(120)) as client:
        tts = GoogleAIClient(
            settings.google_api_key, settings.google_planning_model, settings.google_tts_model,
            voice="Charon", client=client,
            planning_fallback_model=settings.google_planning_fallback_model,
            tts_fallback_model=settings.google_tts_fallback_model,
        )
        scene_plan: list[tuple[ExplainerScene, float, Path]] = []
        for idx, sc in enumerate(scenes):
            wav_path = audio_dir / f"{sc.scene_id}.wav"
            if not wav_path.is_file() or wav_path.stat().st_size <= 1000:
                print(f"[TTS {idx+1}/{len(scenes)}] {sc.scene_id}...", flush=True)
                await tts.synthesize_narration(
                    sc.narration,
                    wav_path,
                    style="Calm, crisp, intelligent tech explainer narrator; steady natural pace with subtle intrigue",
                    voice="Charon",
                )
                trim_wav_silence(wav_path)
                await asyncio.sleep(0.55)
            dur = max(sc.min_duration, _wav_duration(wav_path) + 0.45)
            scene_plan.append((sc, dur, wav_path))

    # 2) Render 30 fps silent animated video track (reuse if already built for this tag)
    raw_video = out_dir / f"phone_explainer_{version_tag}_video.mp4"
    if not raw_video.is_file() or raw_video.stat().st_size < 10_000:
        print(f"[VIDEO] Rendering {len(scene_plan)} animated scenes ({sum(d for _, d, _ in scene_plan):.1f}s)...", flush=True)
        render_explainer_video([(sc, dur) for sc, dur, _ in scene_plan], raw_video, ffmpeg, width=WIDTH, height=HEIGHT, fps=FPS)
    else:
        print(f"[VIDEO] Reusing rendered track {raw_video.name}", flush=True)

    # 3) Build combined voice + timed SFX + ducked lo-fi music track via FFmpeg
    total_dur = sum(d for _, d, _ in scene_plan)
    inputs: list[str] = [ffmpeg, "-v", "error", "-y", "-i", str(raw_video)]
    filters: list[str] = []
    voice_labels: list[str] = []
    cursor = 0.0
    nxt = 1
    sfx_inputs: list[tuple[int, float, float]] = []

    for sc, dur, wav_path in scene_plan:
        v_idx = nxt
        inputs.extend(["-i", str(wav_path)])
        nxt += 1
        delay_ms = round((cursor + 0.12) * 1000)
        filters.append(
            f"[{v_idx}:a]aresample=48000,aformat=channel_layouts=stereo,"
            f"adelay={delay_ms}:all=1,apad,atrim=duration={total_dur:.3f}[vl{v_idx}]"
        )
        voice_labels.append(f"[vl{v_idx}]")
        for kind, off, vol in sc.sfx_events:
            sfx_wav = ensure_sfx_file(kind, sfx_dir)
            s_idx = nxt
            inputs.extend(["-i", str(sfx_wav)])
            nxt += 1
            sfx_inputs.append((s_idx, cursor + off, vol))
        cursor += dur

    # Mix voice tracks and normalize tightly to -14.2 LUFS (matches ref!)
    v_mix = "".join(voice_labels)
    filters.append(
        f"{v_mix}amix=inputs={len(voice_labels)}:duration=first:normalize=0,"
        f"highpass=f=75,loudnorm=I=-14.2:TP=-1.0:LRA=4,asplit=2[voice_sc][voice_mix]"
    )

    bed_wav = ensure_music_bed("explainer", sfx_dir)
    bed_idx = nxt
    inputs.extend(["-stream_loop", "-1", "-i", str(bed_wav)])
    nxt += 1
    filters.append(
        f"[{bed_idx}:a]aresample=48000,aformat=channel_layouts=stereo,volume=0.130,"
        f"atrim=duration={total_dur:.3f}[music_raw];"
        f"[music_raw][voice_sc]sidechaincompress=threshold=0.02:ratio=6:attack=20:release=420[music]"
    )

    mix_labels = ["[voice_mix]", "[music]"]
    for s_idx, abs_t, vol in sfx_inputs:
        ms = max(0, round(abs_t * 1000))
        filters.append(
            f"[{s_idx}:a]aresample=48000,aformat=channel_layouts=stereo,volume={vol:.3f},"
            f"adelay={ms}:all=1,apad,atrim=duration={total_dur:.3f}[sx{s_idx}]"
        )
        mix_labels.append(f"[sx{s_idx}]")

    filters.append(
        f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:normalize=0,"
        f"alimiter=limit=0.84:level=disabled[finala]"
    )

    final_mp4 = out_dir / f"phone_explainer_{version_tag}.mp4"
    print("[AUDIO] Mixing voice + SFX + ducked lo-fi bed...", flush=True)
    proc = await asyncio.create_subprocess_exec(
        *inputs,
        "-filter_complex", ";".join(filters),
        "-map", "0:v", "-map", "[finala]",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        "-t", f"{total_dur:.3f}", "-movflags", "+faststart",
        str(final_mp4),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(f"Audio mix failed: {stderr.decode('utf-8', 'replace')[-2000:]}")
    raw_video.unlink(missing_ok=True)
    print(f"DONE {final_mp4} ({final_mp4.stat().st_size} bytes, {total_dur:.1f}s)", flush=True)
    return final_mp4


if __name__ == "__main__":
    tag = sys.argv[1] if len(sys.argv) > 1 else "v1"
    target = ROOT / "data" / "explainers" / "which_phone_lasts_longest"
    asyncio.run(build_video(target, version_tag=tag))
