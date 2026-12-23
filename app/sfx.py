"""Procedural royalty-free sound effects (48 kHz mono PCM16 WAV).

Generates subtle motion-comic audio cues locally with zero external downloads
and zero copyright risk:
  - impact: low-end cinematic boom / thump for cold-open hooks & twists
  - whoosh: swept filtered noise swoosh for slide transitions & reveals
  - riser: rising air + harmonic tension swell into black/chapter breaks
  - snap: crisp, soft tactile cut accent for kinetic visual beats
"""

from __future__ import annotations

import array
import math
import random
import re
import wave
from dataclasses import dataclass
from pathlib import Path

SAMPLE_RATE = 48_000
VALID_SFX = frozenset({"impact", "whoosh", "riser", "snap"})

_DRAMA_RE = re.compile(
    r"(?:!|\b(?:suddenly|stopped|shattered|screamed|trapped|betrayed|blood|dead|"
    r"exploded|never|vanished|revealed|silence|frozen|struck|slammed|too late)\b)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class SfxCue:
    kind: str
    volume: float
    offset_seconds: float = 0.0


def _write_wav(path: Path, samples: list[float]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    peak = max((abs(s) for s in samples), default=0.0)
    scale = (0.78 / peak) if peak > 1e-6 else 0.0  # -2.1 dBFS headroom
    pcm = array.array(
        "h",
        (max(-32767, min(32767, round(s * scale * 32767))) for s in samples),
    )
    temp = path.with_suffix(".part.wav")
    try:
        with wave.open(str(temp), "wb") as handle:
            handle.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
            handle.writeframes(pcm.tobytes())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    return path


def _synth_impact(seed: int = 11) -> list[float]:
    rng = random.Random(seed)
    total = int(SAMPLE_RATE * 0.65)
    phase = 0.0
    low = 0.0
    out: list[float] = []
    for i in range(total):
        t = i / SAMPLE_RATE
        freq = 38.0 + 98.0 * math.exp(-t * 14.0)
        phase += 2.0 * math.pi * freq / SAMPLE_RATE
        body = math.sin(phase) * math.exp(-t * 5.2)
        sub = math.sin(phase * 0.5) * math.exp(-t * 4.0) * 0.35
        # Short low-passed noise transient for cinematic punch
        noise = rng.uniform(-1.0, 1.0)
        low += 0.14 * (noise - low)
        hit = low * math.exp(-t * 28.0) * 0.9
        attack = min(1.0, t / 0.004)
        out.append((body + sub + hit) * attack)
    return out


def _synth_whoosh(seed: int = 23) -> list[float]:
    rng = random.Random(seed)
    total = int(SAMPLE_RATE * 0.38)
    lp1 = 0.0
    lp2 = 0.0
    out: list[float] = []
    for i in range(total):
        u = i / max(1, total - 1)
        env = math.sin(math.pi * u) ** 1.65
        # Sweep filter openness up then down across the transition
        alpha = 0.04 + 0.36 * math.sin(math.pi * u)
        raw = rng.uniform(-1.0, 1.0)
        lp1 += alpha * (raw - lp1)
        lp2 += (alpha * 0.6) * (lp1 - lp2)
        hp_air = raw - lp2
        sample = (0.65 * lp1 + 0.35 * hp_air) * env
        out.append(sample)
    return out


def _synth_riser(seed: int = 37) -> list[float]:
    rng = random.Random(seed)
    total = int(SAMPLE_RATE * 0.85)
    phase1 = 0.0
    phase2 = 0.0
    lp = 0.0
    out: list[float] = []
    for i in range(total):
        u = i / max(1, total - 1)
        # Accelerating swell that snaps cleanly off right at the cut
        env = (u ** 2.1) * (1.0 if u < 0.94 else max(0.0, (1.0 - u) / 0.06))
        f1 = 110.0 + 340.0 * (u ** 1.8)
        f2 = 165.0 + 510.0 * (u ** 1.8)
        phase1 += 2.0 * math.pi * f1 / SAMPLE_RATE
        phase2 += 2.0 * math.pi * f2 / SAMPLE_RATE
        tone = 0.45 * math.sin(phase1) + 0.25 * math.sin(phase2)
        raw = rng.uniform(-1.0, 1.0)
        alpha = 0.03 + 0.32 * u
        lp += alpha * (raw - lp)
        out.append((tone + 0.55 * (raw - lp * 0.4)) * env)
    return out


def _synth_snap(seed: int = 53) -> list[float]:
    rng = random.Random(seed)
    total = int(SAMPLE_RATE * 0.09)
    lp = 0.0
    out: list[float] = []
    for i in range(total):
        t = i / SAMPLE_RATE
        raw = rng.uniform(-1.0, 1.0)
        lp += 0.35 * (raw - lp)
        click = (raw - lp * 0.5) * math.exp(-t * 95.0)
        body = math.sin(2.0 * math.pi * 420.0 * t) * math.exp(-t * 68.0) * 0.4
        out.append(click + body)
    return out


_SYNTHS = {
    "impact": _synth_impact,
    "whoosh": _synth_whoosh,
    "riser": _synth_riser,
    "snap": _synth_snap,
}


def ensure_sfx_file(kind: str, cache_dir: Path) -> Path:
    """Return a cached procedural WAV file for ``kind``."""
    if kind not in VALID_SFX:
        raise ValueError(f"Unsupported SFX kind: {kind}")
    target = cache_dir / f"sfx_{kind}.wav"
    if not target.is_file() or target.stat().st_size <= 44:
        _write_wav(target, _SYNTHS[kind]())
    return target


def select_scene_sfx(
    scene_index: int,
    *,
    transition: str = "cut",
    narration: str = "",
    duration: float = 3.0,
    previous_sfx: str | None = None,
    style_preset: str = "auto",
    is_still: bool = True,
) -> SfxCue | None:
    """Pick a tasteful, non-spammy SFX cue for a scene beat."""
    if scene_index == 0:
        if style_preset in {"cartoon_explainer", "editorial_doc"}:
            return SfxCue("snap", volume=0.16, offset_seconds=0.0)
        if style_preset == "atmospheric_doc":
            return SfxCue("impact", volume=0.20, offset_seconds=0.0)
        return SfxCue("impact", volume=0.26, offset_seconds=0.0)
    if transition in {"slide_left", "slide_right"}:
        return SfxCue("whoosh", volume=0.24, offset_seconds=0.0)
    if transition == "dip_to_black":
        if duration >= 1.8:
            return SfxCue("riser", volume=0.20, offset_seconds=max(0.0, duration - 0.85))
        return SfxCue("impact", volume=0.22, offset_seconds=0.0)
    if style_preset == "atmospheric_doc":
        # Restrained cinematic atmosphere: only low swells on major chapter/reveal beats
        if previous_sfx != "impact" and narration and _DRAMA_RE.search(narration):
            return SfxCue("impact", volume=0.14, offset_seconds=0.0)
        return None
    if previous_sfx != "impact" and narration and _DRAMA_RE.search(narration):
        if style_preset in {"anime_story", "panel_scroll", "shorts_viral", "auto"}:
            return SfxCue("impact", volume=0.17, offset_seconds=0.0)
        return SfxCue("snap", volume=0.15, offset_seconds=0.0)
    if style_preset in {"panel_scroll", "shorts_viral"} and is_still and previous_sfx is None and scene_index % 4 == 2:
        return SfxCue("whoosh", volume=0.13, offset_seconds=0.0)
    if is_still and previous_sfx is None and scene_index % 3 == 1:
        return SfxCue("snap", volume=0.11, offset_seconds=0.0)
    return None
