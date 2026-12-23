"""Multi-character dialogue parsing, deterministic voice casting, and WAV stitching.

Turns scripts containing ``SPEAKER: line`` turns into distinct voices across
both Google Gemini TTS (prebuilt studio voices) and local Kokoro ONNX voices,
without ever speaking speaker labels aloud.
"""

from __future__ import annotations

import array
import re
import wave
from pathlib import Path

GEMINI_DEFAULT_VOICE = "Kore"
GEMINI_CHARACTER_VOICES: tuple[str, ...] = (
    "Puck", "Charon", "Fenrir", "Aoede", "Orus", "Leda", "Zephyr",
)

KOKORO_CHARACTER_PREFERENCE: tuple[str, ...] = (
    "am_adam", "am_michael", "bm_george", "bf_emma",
    "af_sarah", "af_nicole", "bm_lewis", "af_sky", "af_bella",
)

# ASS BGR color palette (&H00BBGGRR&) for active-word highlights per speaker
SPEAKER_HIGHLIGHT_COLORS: tuple[str, ...] = (
    "&H0000D7FF&",  # 0: Narrator — crisp gold
    "&H00FFE066&",  # 1: Character A — soft cyan
    "&H008CA8FF&",  # 2: Character B — warm coral/peach
    "&H00A8FF99&",  # 3: Character C — soft mint
    "&H00FFB3D9&",  # 4: Character D — soft lavender
)

_IGNORED_LABELS = frozenset({
    "HTTP", "HTTPS", "NOTE", "NOTES", "SCENE", "SHOT", "IMAGE", "IMAGE PROMPT",
    "VISUAL", "VISUAL PROMPT", "PROMPT", "CAMERA", "SFX", "SOUND", "MUSIC",
    "AUDIO", "SETTING", "LOCATION", "TIME", "TITLE", "ACT", "CHAPTER", "PART",
    "STEP", "TIP", "EXAMPLE", "WARNING", "CUT", "TRANSITION", "STYLE", "FORMAT",
})

_SPEAKER_TAG = re.compile(
    r"(?:^|(?<=[\n.!?])\s+|(?<=[.!?][\"'\u201d\u2019])\s+)(?:\*\*)?([A-Za-z][A-Za-z0-9' .-]{0,22}?)(?:\*\*)?\s*:\s+"
)


def _normalize_speaker(raw: str) -> str | None:
    cleaned = " ".join(raw.strip().split())
    if not cleaned:
        return None
    upper = cleaned.upper()
    if upper in _IGNORED_LABELS:
        return None
    # Skip prose clauses starting with long lowercase phrases or digits like "Step 1"
    if re.search(r"\b\d+$", cleaned) or len(cleaned.split()) > 3:
        return None
    # Require either ALL CAPS (e.g., KAI, NARRATOR, DR. VANCE) or Title Case (e.g., Elena, Old Man)
    if not (upper == cleaned or all(part[:1].isupper() for part in cleaned.split() if part[:1].isalpha())):
        return None
    if upper == "NARRATOR":
        return "NARRATOR"
    return upper


def _clean_line(text: str) -> str:
    value = " ".join(text.strip().split())
    if len(value) >= 2 and value[0] in {'"', "\u201c"} and value[-1] in {'"', "\u201d"}:
        # Strip wrapping quotes around a single spoken turn
        inner = value[1:-1].strip()
        if inner:
            value = inner
    return value


def parse_dialogue_segments(text: str) -> list[tuple[str | None, str]]:
    """Split narration text into ``(speaker_or_None, spoken_line)`` tuples."""
    source = (text or "").strip()
    if not source:
        return []
    matches = []
    for match in _SPEAKER_TAG.finditer(source):
        label = _normalize_speaker(match.group(1))
        if label is not None:
            matches.append((match, label))
    if not matches:
        return [(None, source)]

    segments: list[tuple[str | None, str]] = []
    first_start = matches[0][0].start()
    if first_start > 0:
        lead = _clean_line(source[:first_start])
        if lead:
            segments.append((None, lead))
    for index, (match, label) in enumerate(matches):
        end = matches[index + 1][0].start() if index + 1 < len(matches) else len(source)
        spoken = _clean_line(source[match.end():end])
        if not spoken:
            continue
        speaker = None if label == "NARRATOR" else label
        if segments and segments[-1][0] == speaker:
            segments[-1] = (speaker, f"{segments[-1][1]} {spoken}")
        else:
            segments.append((speaker, spoken))
    return segments or [(None, source)]


def strip_speaker_labels(text: str) -> str:
    """Return spoken words only, with ``SPEAKER:`` prefixes stripped."""
    segments = parse_dialogue_segments(text)
    return " ".join(line for _, line in segments if line).strip()


def build_production_cast(
    scenes: list[dict],
    *,
    default_google_voice: str = GEMINI_DEFAULT_VOICE,
    selected_kokoro: str | None = None,
    available_kokoro: tuple[str, ...] = (),
) -> dict[str, dict[str, str | int]]:
    """Deterministically assign stable distinct voices and subtitle colors per speaker."""
    speakers: list[str] = []
    seen: set[str] = set()
    for scene in scenes:
        for speaker, _ in parse_dialogue_segments(str(scene.get("narration") or "")):
            if speaker and speaker not in seen:
                seen.add(speaker)
                speakers.append(speaker)

    narrator_google = (default_google_voice or GEMINI_DEFAULT_VOICE).strip()
    google_pool = [v for v in GEMINI_CHARACTER_VOICES if v.lower() != narrator_google.lower()] or list(GEMINI_CHARACTER_VOICES)

    narrator_kokoro = selected_kokoro or (
        "af_bella" if "af_bella" in available_kokoro else (available_kokoro[0] if available_kokoro else "")
    )
    preferred_kokoro = [v for v in KOKORO_CHARACTER_PREFERENCE if v in available_kokoro and v != narrator_kokoro]
    extra_kokoro = [v for v in available_kokoro if v != narrator_kokoro and v not in preferred_kokoro]
    kokoro_pool = preferred_kokoro + extra_kokoro

    cast: dict[str, dict[str, str | int]] = {}
    for idx, speaker in enumerate(speakers):
        color_idx = 1 + (idx % (len(SPEAKER_HIGHLIGHT_COLORS) - 1))
        entry: dict[str, str | int] = {
            "google_voice": google_pool[idx % len(google_pool)],
            "color_index": color_idx,
        }
        if kokoro_pool:
            entry["kokoro_voice"] = kokoro_pool[idx % len(kokoro_pool)]
        elif narrator_kokoro:
            entry["kokoro_voice"] = narrator_kokoro
        cast[speaker] = entry
    return cast


def _read_mono_pcm16(path: Path) -> tuple[list[int], int]:
    with wave.open(str(path), "rb") as handle:
        channels = handle.getnchannels()
        width = handle.getsampwidth()
        rate = handle.getframerate()
        frames = handle.getnframes()
        if width != 2 or rate <= 0 or frames <= 0:
            raise ValueError(f"Unsupported WAV format in {path.name}")
        raw = handle.readframes(frames)
    samples = array.array("h")
    samples.frombytes(raw[: len(raw) - (len(raw) % 2)])
    if channels == 1:
        return list(samples), rate
    mono: list[int] = []
    for i in range(0, len(samples), channels):
        frame = samples[i : i + channels]
        mono.append(int(sum(frame) / len(frame)))
    return mono, rate


def _resample_linear(samples: list[int], src_rate: int, dst_rate: int) -> list[int]:
    if src_rate == dst_rate or not samples:
        return samples
    out_len = max(1, round(len(samples) * dst_rate / src_rate))
    ratio = (len(samples) - 1) / max(1, out_len - 1)
    out: list[int] = []
    for i in range(out_len):
        pos = i * ratio
        idx = int(pos)
        frac = pos - idx
        s0 = samples[idx]
        s1 = samples[idx + 1] if idx + 1 < len(samples) else s0
        out.append(max(-32767, min(32767, round(s0 + (s1 - s0) * frac))))
    return out


def stitch_wav_segments(
    wav_paths: list[Path], destination: Path, *, pause_seconds: float = 0.11,
) -> Path:
    """Concatenate mono/stereo PCM16 WAV takes with a crisp inter-speaker pause."""
    if not wav_paths:
        raise ValueError("No narration segments to stitch")
    loaded = [_read_mono_pcm16(path) for path in wav_paths]
    target_rate = loaded[0][1]
    pause_samples = [0] * max(0, round(target_rate * pause_seconds))
    combined: list[int] = []
    for index, (samples, rate) in enumerate(loaded):
        if index > 0 and pause_samples:
            combined.extend(pause_samples)
        combined.extend(_resample_linear(samples, rate, target_rate))
    pcm = array.array("h", combined)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = destination.with_suffix(".part.wav")
    try:
        with wave.open(str(temp), "wb") as out:
            out.setparams((1, 2, target_rate, 0, "NONE", "not compressed"))
            out.writeframes(pcm.tobytes())
        temp.replace(destination)
    finally:
        temp.unlink(missing_ok=True)
    return destination
