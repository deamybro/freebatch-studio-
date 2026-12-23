"""Procedural royalty-free ambient music beds (48 kHz stereo PCM16 WAV).

Generates seamless, loopable background beds locally with zero external files
and zero copyright risk, intended to be sidechain-ducked underneath narration:
  - drama: warm minor suspended piano/pad pulse for Original Illustrated Dramas
  - explainer: crisp, upbeat minimalist lo-fi major bed for Data Explainers
  - tension: low pulsing minor suspense bed for thriller cold-opens
  - mystery: obsidian analog-synth investigative bed (LEMMiNO-style doc pulse)
"""

from __future__ import annotations

import array
import math
import wave
from pathlib import Path

SAMPLE_RATE = 48_000
VALID_MUSIC_STYLES = frozenset({"auto", "drama", "explainer", "tension", "mystery", "none"})


def resolve_music_style(music_style: str | None, style_preset: str | None) -> str | None:
    """Resolve ``auto`` to a matching built-in bed, or return ``None`` if disabled."""
    raw = (music_style or "auto").strip().lower()
    if raw in {"none", "off", ""}:
        return None
    if raw in {"drama", "explainer", "tension", "mystery"}:
        return raw
    preset = (style_preset or "auto").strip().lower()
    if preset in {"cartoon_explainer", "editorial_doc"}:
        return "explainer"
    if preset == "atmospheric_doc":
        return "mystery"
    if preset == "shorts_viral":
        return "tension"
    return "drama"


def _midi_to_hz(note: float) -> float:
    return 440.0 * (2.0 ** ((note - 69.0) / 12.0))


def _write_stereo_wav(path: Path, left: list[float], right: list[float]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    peak = max(
        max((abs(s) for s in left), default=0.0),
        max((abs(s) for s in right), default=0.0),
    )
    scale = (0.72 / peak) if peak > 1e-6 else 0.0  # -2.8 dBFS clean headroom
    interleaved = array.array("h")
    for s_l, s_r in zip(left, right, strict=True):
        interleaved.append(max(-32767, min(32767, round(s_l * scale * 32767))))
        interleaved.append(max(-32767, min(32767, round(s_r * scale * 32767))))
    temp = path.with_suffix(".part.wav")
    try:
        with wave.open(str(temp), "wb") as handle:
            handle.setparams((2, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
            handle.writeframes(interleaved.tobytes())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    return path


def _crossfade_loop(
    left: list[float], right: list[float], fade_seconds: float = 1.2,
) -> tuple[list[float], list[float]]:
    """Overlap tail into head so ``ffmpeg -stream_loop -1`` stays click-free."""
    fade = min(int(SAMPLE_RATE * fade_seconds), len(left) // 6)
    if fade <= 0:
        return left, right
    out_l = left[:-fade]
    out_r = right[:-fade]
    tail_l = left[-fade:]
    tail_r = right[-fade:]
    for i in range(fade):
        u = i / fade
        # Equal-power crossfade
        g_head = math.sin(u * math.pi * 0.5)
        g_tail = math.cos(u * math.pi * 0.5)
        out_l[i] = out_l[i] * g_head + tail_l[i] * g_tail
        out_r[i] = out_r[i] * g_head + tail_r[i] * g_tail
    return out_l, out_r


def _synth_drama() -> tuple[list[float], list[float]]:
    # Am9 -> Fmaj7 -> Cmaj7 -> Em7 (4 bars x 4.0s = 16s raw + 1.2s loop tail)
    chords = (
        (45, 52, 55, 60, 64),
        (41, 48, 52, 55, 60),
        (48, 55, 59, 62, 64),
        (40, 47, 50, 55, 59),
    )
    bar_sec = 4.0
    total_sec = len(chords) * bar_sec + 1.2
    total = int(SAMPLE_RATE * total_sec)
    freqs_list = [[_midi_to_hz(n) for n in ch] for ch in chords]
    left = [0.0] * total
    right = [0.0] * total
    lp_l = 0.0
    lp_r = 0.0
    two_pi = 2.0 * math.pi

    for i in range(total):
        t = i / SAMPLE_RATE
        bar_idx = int(t / bar_sec) % len(chords)
        local = t % bar_sec
        freqs = freqs_list[bar_idx]
        # Gentle swelling pad envelope + sparse soft piano-like attack at each bar start
        pad_env = math.sin(min(1.0, local / bar_sec) * math.pi) ** 0.7
        key_env = math.exp(-local * 1.45) * min(1.0, local / 0.025)
        s_l = 0.0
        s_r = 0.0
        for idx, f in enumerate(freqs):
            detune = 1.0 + (0.0022 if idx % 2 else -0.0022)
            base_l = math.sin(two_pi * f * t)
            base_r = math.sin(two_pi * f * detune * t + 0.35)
            overtone = 0.22 * math.sin(two_pi * (f * 2.0) * t) * key_env
            weight = 0.38 if idx == 0 else (0.20 if idx < 3 else 0.14)
            pan_l = 0.78 if idx % 2 == 0 else 0.45
            pan_r = 0.45 if idx % 2 == 0 else 0.78
            v = weight * (0.65 * pad_env + 0.55 * key_env)
            s_l += (base_l + overtone) * v * pan_l
            s_r += (base_r + overtone) * v * pan_r
        # Soft gentle two-pole low-pass warmth
        lp_l += 0.065 * (s_l - lp_l)
        lp_r += 0.065 * (s_r - lp_r)
        left[i] = lp_l
        right[i] = lp_r
    return _crossfade_loop(left, right)


def _synth_explainer() -> tuple[list[float], list[float]]:
    # Warm minimalist lo-fi bed: Fmaj7 -> G6 -> Em7 -> Am7 with soft plucked eighth notes
    chords = (
        (53, 57, 60, 64),
        (55, 59, 62, 64),
        (52, 55, 59, 62),
        (57, 60, 64, 67),
    )
    bar_sec = 3.2
    step_sec = 0.4
    total_sec = len(chords) * bar_sec + 1.2
    total = int(SAMPLE_RATE * total_sec)
    freqs_list = [[_midi_to_hz(n) for n in ch] for ch in chords]
    left = [0.0] * total
    right = [0.0] * total
    lp_l = 0.0
    lp_r = 0.0
    two_pi = 2.0 * math.pi

    for i in range(total):
        t = i / SAMPLE_RATE
        bar_idx = int(t / bar_sec) % len(chords)
        local = t % bar_sec
        step_idx = int(local / step_sec)
        step_t = local % step_sec
        freqs = freqs_list[bar_idx]

        # Subtle warm electric-piano chord cushion
        pad_env = 0.42 + 0.35 * math.exp(-local * 1.1)
        s_l = 0.0
        s_r = 0.0
        for idx, f in enumerate(freqs):
            w = 0.22 if idx == 0 else 0.14
            s_l += math.sin(two_pi * (f * 0.5 if idx == 0 else f) * t) * w * pad_env
            s_r += math.sin(two_pi * (f * 0.5 if idx == 0 else f * 1.0015) * t + 0.2) * w * pad_env

        # Soft Rhodes/marimba arpeggio tick every 0.4s (alternating stereo slightly)
        arp_note = freqs[(step_idx * 2 + bar_idx) % len(freqs)] * 2.0
        pluck = math.exp(-step_t * 10.5) * min(1.0, step_t / 0.008)
        tone = 0.20 * math.sin(two_pi * arp_note * t) * pluck
        if step_idx % 2 == 0:
            s_l += tone * 0.85
            s_r += tone * 0.55
        else:
            s_l += tone * 0.55
            s_r += tone * 0.85

        lp_l += 0.11 * (s_l - lp_l)
        lp_r += 0.11 * (s_r - lp_r)
        left[i] = lp_l
        right[i] = lp_r
    return _crossfade_loop(left, right)


def _synth_tension() -> tuple[list[float], list[float]]:
    # Dark pulsing suspense drone: Dm -> Bb -> Gm -> A7sus4
    roots = (38, 34, 31, 33)
    bar_sec = 4.0
    total_sec = len(roots) * bar_sec + 1.2
    total = int(SAMPLE_RATE * total_sec)
    left = [0.0] * total
    right = [0.0] * total
    lp_l = 0.0
    lp_r = 0.0
    two_pi = 2.0 * math.pi

    for i in range(total):
        t = i / SAMPLE_RATE
        bar_idx = int(t / bar_sec) % len(roots)
        root = _midi_to_hz(roots[bar_idx])
        fifth = _midi_to_hz(roots[bar_idx] + 7)
        # Slow ominous heartbeat pulse (~1.0 Hz)
        pulse = 0.55 + 0.45 * (math.sin(two_pi * 0.5 * t) ** 2)
        sub_l = 0.45 * math.sin(two_pi * root * t) + 0.25 * math.sin(two_pi * fifth * t)
        sub_r = 0.45 * math.sin(two_pi * root * 1.003 * t + 0.4) + 0.25 * math.sin(two_pi * fifth * 0.997 * t)
        # Gentle filtered shimmer fifth an octave up
        shimmer = 0.10 * math.sin(two_pi * fifth * 2.0 * t) * (0.5 + 0.5 * math.sin(two_pi * 0.25 * t))
        lp_l += 0.045 * ((sub_l * pulse + shimmer) - lp_l)
        lp_r += 0.045 * ((sub_r * pulse + shimmer) - lp_r)
        left[i] = lp_l
        right[i] = lp_r
    return _crossfade_loop(left, right)


def _synth_mystery() -> tuple[list[float], list[float]]:
    # Hypnotic obsidian mystery bed: Dm(add9) -> C(add9) -> Bbmaj7 -> A7sus4
    chords = (
        (38, 50, 52, 57, 62),
        (36, 48, 50, 55, 60),
        (34, 46, 50, 53, 57),
        (33, 45, 50, 52, 57),
    )
    bar_sec = 4.0
    step_sec = 0.5
    total_sec = len(chords) * bar_sec + 1.2
    total = int(SAMPLE_RATE * total_sec)
    freqs_list = [[_midi_to_hz(n) for n in ch] for ch in chords]
    left = [0.0] * total
    right = [0.0] * total
    lp_l = 0.0
    lp_r = 0.0
    two_pi = 2.0 * math.pi

    for i in range(total):
        t = i / SAMPLE_RATE
        bar_idx = int(t / bar_sec) % len(chords)
        local = t % bar_sec
        step_idx = int(local / step_sec)
        step_t = local % step_sec
        freqs = freqs_list[bar_idx]

        # Slow breathing sub-bass foundation
        pad_env = 0.50 + 0.35 * math.sin(two_pi * 0.125 * t)
        s_l = 0.44 * math.sin(two_pi * freqs[0] * t) * pad_env
        s_r = 0.44 * math.sin(two_pi * freqs[0] * 1.002 * t + 0.3) * pad_env

        # Delicate echoing investigative synth note every 0.5s
        note = freqs[1 + (step_idx % (len(freqs) - 1))]
        env = math.exp(-step_t * 3.8) * min(1.0, step_t / 0.015)
        arp = 0.24 * math.sin(two_pi * note * t) * env
        arp_over = 0.09 * math.sin(two_pi * note * 2.0 * t) * math.exp(-step_t * 6.0)
        if step_idx % 2 == 0:
            s_l += arp * 0.85 + arp_over * 0.6
            s_r += arp * 0.45 + arp_over * 0.85
        else:
            s_l += arp * 0.45 + arp_over * 0.85
            s_r += arp * 0.85 + arp_over * 0.6

        lp_l += 0.055 * (s_l - lp_l)
        lp_r += 0.055 * (s_r - lp_r)
        left[i] = lp_l
        right[i] = lp_r
    return _crossfade_loop(left, right)


_SYNTHS = {
    "drama": _synth_drama,
    "explainer": _synth_explainer,
    "tension": _synth_tension,
    "mystery": _synth_mystery,
}


def ensure_music_bed(style: str, cache_dir: Path) -> Path:
    """Return a cached stereo loopable WAV music bed for ``style``."""
    key = style.strip().lower()
    if key not in _SYNTHS:
        raise ValueError(f"Unsupported music style: {style}")
    target = cache_dir / f"bed_{key}.wav"
    if not target.is_file() or target.stat().st_size <= 44:
        left, right = _SYNTHS[key]()
        _write_stereo_wav(target, left, right)
    return target
