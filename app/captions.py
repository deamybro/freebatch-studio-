"""Word-highlighted ASS subtitle generation for narrated video scenes."""

from __future__ import annotations

import array
import re
import wave
from pathlib import Path

from app.cards import strip_hud_tags
from app.voices import SPEAKER_HIGHLIGHT_COLORS, parse_dialogue_segments


def ass_timestamp(seconds: float) -> str:
    """Format seconds as ASS h:mm:ss.cc (centiseconds)."""
    centis = max(0, round(seconds * 100))
    hours, centis = divmod(centis, 360_000)
    minutes, centis = divmod(centis, 6_000)
    whole, centis = divmod(centis, 100)
    return f"{hours}:{minutes:02d}:{whole:02d}.{centis:02d}"


def _escape_ass(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")


def speech_bounds(wav_path: Path | None, fallback_duration: float) -> tuple[float, float]:
    """Detect active speech [start, end] inside a WAV without failing on mock inputs."""
    end_fallback = max(0.2, fallback_duration)
    if wav_path is None or not wav_path.is_file():
        return 0.0, end_fallback
    try:
        with wave.open(str(wav_path), "rb") as handle:
            channels = handle.getnchannels()
            width = handle.getsampwidth()
            rate = handle.getframerate()
            frames = handle.getnframes()
            if width != 2 or rate <= 0 or frames <= 0:
                return 0.0, end_fallback
            pcm = handle.readframes(frames)
    except (OSError, EOFError, wave.Error):
        return 0.0, end_fallback

    duration = frames / rate
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
    if channels > 1:
        samples = samples[::channels]
    step = max(1, rate // 50)  # 20ms windows
    peaks = [max((abs(s) for s in samples[i : i + step]), default=0) for i in range(0, len(samples), step)]
    if not peaks:
        return 0.0, max(0.1, duration)
    peak_max = max(peaks)
    if peak_max < 200:
        return 0.0, max(0.1, duration)
    threshold = max(180, int(peak_max * 0.04))
    active = [idx for idx, val in enumerate(peaks) if val >= threshold]
    if not active:
        return 0.0, max(0.1, duration)
    start_sec = max(0.0, active[0] * (step / rate) - 0.02)
    end_sec = min(duration, (active[-1] + 1) * (step / rate) + 0.04)
    return start_sec, max(start_sec + 0.1, end_sec)


def _word_weight(word: str) -> float:
    alnum = sum(1 for ch in word if ch.isalnum())
    weight = max(1.5, float(alnum) + 1.2)
    stripped = word.rstrip("\"\'\u201d\u2019)")
    if stripped.endswith((".", "!", "?")):
        weight += 3.2
    elif stripped.endswith((",", ";", ":", "—", "-")):
        weight += 1.6
    return weight


def _chunk_words(words: list[str], max_words: int = 5, max_chars: int = 28) -> list[list[str]]:
    chunks: list[list[str]] = []
    current: list[str] = []
    char_len = 0
    for word in words:
        next_len = char_len + (1 if current else 0) + len(word)
        if current and (len(current) >= max_words or next_len > max_chars):
            chunks.append(current)
            current = [word]
            char_len = len(word)
            continue
        current.append(word)
        char_len = next_len
        if len(current) >= 3 and word.rstrip("\"\'\u201d\u2019").endswith((".", "!", "?")):
            chunks.append(current)
            current = []
            char_len = 0
    if current:
        chunks.append(current)
    return chunks


def _ass_header(width: int, height: int, *, caption_style: str = "bold_karaoke") -> str:
    short_edge = min(width, height)
    is_vertical = height > width
    # Vertical 9:16 safe zone (~70% from top, 27% margin from bottom) learned from
    # Cleo Abram + Zack D. Films Shorts so platform UI never covers captions.
    safe_margin_v = round(height * 0.27) if is_vertical else 0
    if caption_style == "cinematic":
        font_size = max(24, round(short_edge * 0.042))
        margin_v = max(safe_margin_v, round(height * 0.055))
        margin_h = max(48, round(width * 0.08))
        outline = round(max(1.6, font_size * 0.055), 1)
        shadow = 1.6
        bold = 0
        spacing = 0.2
    elif caption_style == "anime_accent":
        font_size = max(25, round(short_edge * 0.045))
        margin_v = max(safe_margin_v, round(height * 0.052))
        margin_h = max(44, round(width * 0.07))
        outline = round(max(2.0, font_size * 0.072), 1)
        shadow = 1.8
        bold = -1
        spacing = 0.35
    elif caption_style == "shorts_clean":
        font_size = max(28, round(short_edge * 0.054))
        margin_v = max(safe_margin_v, round(height * 0.075))
        margin_h = max(40, round(width * 0.07))
        outline = round(max(2.2, font_size * 0.076), 1)
        shadow = 2.0
        bold = -1
        spacing = 0.3
    else:
        font_size = max(32, round(short_edge * 0.068))
        margin_v = max(safe_margin_v, round(height * 0.075))
        margin_h = max(36, round(width * 0.05))
        outline = round(max(2.6, font_size * 0.08), 1)
        shadow = 2
        bold = -1
        spacing = 0.4
    return (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {width}\n"
        f"PlayResY: {height}\n"
        "WrapStyle: 2\n"
        "ScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,Arial,{font_size},&H00FFFFFF,&H0000D7FF,&H00000000,&H96000000,"
        f"{bold},0,0,0,100,100,{spacing},0,1,{outline},{shadow},2,{margin_h},{margin_h},{margin_v},1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )


def scene_ass_events(
    text: str, start_offset: float, speech_start: float, speech_end: float,
    *, uppercase: bool = True, highlight_color: str = "&H0000D7FF&",
    word_colors: list[str] | None = None, caption_style: str = "bold_karaoke",
) -> list[str]:
    """Generate ASS Dialogue lines (cinematic sentence-case or bold word-highlight)."""
    words = re.findall(r"\S+", text.strip())
    if not words or speech_end <= speech_start:
        return []
    is_cinematic = caption_style == "cinematic"
    is_anime_accent = caption_style == "anime_accent"
    is_shorts_clean = caption_style == "shorts_clean"
    use_upper = False if is_cinematic else uppercase
    weights = [_word_weight(word) for word in words]
    total_weight = sum(weights) or 1.0
    span = max(0.15, speech_end - speech_start)
    timings: list[tuple[float, float, str, str]] = []
    cursor = start_offset + speech_start
    for word_idx, (word, weight) in enumerate(zip(words, weights, strict=True)):
        dur = span * (weight / total_weight)
        display = word.upper() if use_upper else word
        color = (
            word_colors[word_idx]
            if word_colors and word_idx < len(word_colors)
            else highlight_color
        )
        timings.append((cursor, cursor + dur, display, color))
        cursor += dur

    events: list[str] = []
    if is_cinematic:
        max_words, max_chars = 7, 42
    elif is_anime_accent:
        max_words, max_chars = 5, 32
    elif is_shorts_clean:
        max_words, max_chars = 4, 24
    else:
        max_words, max_chars = 5, 28
    chunks = _chunk_words([w for _, _, w, _ in timings], max_words=max_words, max_chars=max_chars)
    idx = 0
    for chunk in chunks:
        chunk_timings = timings[idx : idx + len(chunk)]
        idx += len(chunk)
        if is_cinematic or is_shorts_clean:
            c_start = chunk_timings[0][0]
            c_end = chunk_timings[-1][1]
            if c_end - c_start < 0.08:
                continue
            line_color = chunk_timings[0][3]
            body = _escape_ass(" ".join(word_text for _, _, word_text, _ in chunk_timings))
            if line_color != "&H0000D7FF&":
                body = rf"{{\c{line_color}}}" + body + r"{\c&H00FFFFFF&}"
            events.append(
                f"Dialogue: 0,{ass_timestamp(c_start)},{ass_timestamp(c_end)},Default,,0,0,0,,{body}"
            )
            continue
        for active_pos, (w_start, w_end, _, _) in enumerate(chunk_timings):
            if w_end - w_start < 0.02:
                continue
            rendered_parts = []
            for pos, (_, _, word_text, color) in enumerate(chunk_timings):
                escaped = _escape_ass(word_text)
                if pos == active_pos:
                    rendered_parts.append(rf"{{\c{color}}}" + escaped + r"{\c&H00FFFFFF&}")
                else:
                    rendered_parts.append(escaped)
            line = " ".join(rendered_parts)
            events.append(
                f"Dialogue: 0,{ass_timestamp(w_start)},{ass_timestamp(w_end)},Default,,0,0,0,,{line}"
            )
    return events


def write_scene_ass(
    text: str, destination: Path, duration: float, width: int, height: int,
    *, wav_path: Path | None = None, lead_in: float = 0.0, tempo: float = 1.0,
    speaker_colors: dict[str, int] | None = None, caption_style: str = "bold_karaoke",
) -> Path | None:
    """Write a single-scene ASS subtitle file with speaker color awareness."""
    raw = strip_hud_tags(text or "")
    if not raw:
        return None
    segments = parse_dialogue_segments(raw)
    spoken_words: list[str] = []
    word_colors: list[str] = []
    for speaker, line in segments:
        color_idx = 0
        if speaker and speaker_colors and speaker in speaker_colors:
            color_idx = int(speaker_colors[speaker]) % len(SPEAKER_HIGHLIGHT_COLORS)
        color = SPEAKER_HIGHLIGHT_COLORS[color_idx]
        for word in re.findall(r"\S+", line):
            spoken_words.append(word)
            word_colors.append(color)
    clean = " ".join(spoken_words)
    if not clean:
        return None
    s_start, s_end = speech_bounds(wav_path, max(0.2, duration - lead_in - 0.05))
    if tempo > 1.0:
        s_start /= tempo
        s_end /= tempo
    s_end = min(max(0.15, duration - lead_in), s_end)
    events = scene_ass_events(
        clean, lead_in, s_start, s_end,
        word_colors=word_colors, caption_style=caption_style,
    )
    if not events:
        return None
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        _ass_header(width, height, caption_style=caption_style) + "\n".join(events) + "\n",
        encoding="utf-8",
    )
    return destination
