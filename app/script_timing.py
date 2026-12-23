"""Keep the spoken text intact when planning a video around a script."""

import math
import re
from dataclasses import dataclass

from app.constants import MAX_PRODUCTION_SCENES


_CUE = re.compile(
    r"^\s*\*{0,2}(NARRATOR|NARRATION|DIALOGUE[^:]*|(?:(?:VISUAL|ART) )?STYLE|"
    r"(?:IMAGE|VISUAL) PROMPT|VISUALS?|ON[ -]SCREEN(?: TEXT)?|SFX|MUSIC|TRANSITION)"
    r"\*{0,2}:\*{0,2}\s*(.*)$", re.IGNORECASE,
)
_SPOKEN = {"narrator", "narration", "dialogue"}
_BOUNDARY = re.compile(r"^(?:#{1,6}\s+.+|(?:\*\*)?(?:SCENE\s+\d+.*|CUT TO BLACK\.?|END OF EPISODE.*)(?:\*\*)?|---+)$", re.IGNORECASE)
_WORDS_PER_MINUTE = 135
_MAX_WORDS_PER_SHOT = 24


@dataclass(frozen=True)
class ScriptShot:
    narration: str
    duration_seconds: int
    direction: str
    image_prompt: str = ""


def fitted_script_issue(shots: list[ScriptShot]) -> str | None:
    if not shots:
        return "Studio found no spoken lines. Put the words you want read aloud under NARRATOR: or DIALOGUE:."
    if len(shots) > MAX_PRODUCTION_SCENES:
        return (
            f"Studio estimates {len(shots):,} shots. "
            f"One production supports up to {MAX_PRODUCTION_SCENES:,} shots. "
            "Split the script at a scene break to keep every line."
        )
    return None


def script_visual_style(script: str) -> str:
    for line in script.splitlines():
        cue = _CUE.fullmatch(line)
        if cue and cue[1].casefold().endswith("style") and cue[2].strip():
            return cue[2].strip()[:500]
    return ""


def styled_visual(prompt: str, style: str) -> str:
    if not style:
        return prompt
    direction = f"\nVisual style: {style}"
    return prompt[:5000 - len(direction)].rstrip() + direction


def script_shots(script: str, *, snappy: bool = False) -> list[ScriptShot]:
    wpm = 150 if snappy else _WORDS_PER_MINUTE
    max_words = 11 if snappy else _MAX_WORDS_PER_SHOT
    min_break = 5 if snappy else 13
    min_seconds = 2 if snappy else 4
    shots: list[ScriptShot] = []
    spoken: list[str] = []
    directions: list[str] = []
    image_prompt: list[str] = []
    heading = ""
    is_spoken = True
    is_image_prompt = False

    def finish_beat() -> None:
        words = re.findall(r"\S+", " ".join(spoken))
        direction = "\n".join(filter(None, (heading, *directions)))[:1600]
        prompt = "\n".join(image_prompt)[:5000]
        start = 0
        while start < len(words):
            end = min(len(words), start + max_words)
            if end < len(words):
                end = next((index + 1 for index in range(end - 1, start + min_break, -1)
                            if words[index].rstrip("\"'”’").endswith((".", "!", "?"))), end)
            count = end - start
            duration = max(min_seconds, math.ceil(count * 60 / wpm + (0.15 if snappy else 0.4)))
            shots.append(ScriptShot(" ".join(words[start:end]), duration, direction, prompt))
            start = end
        spoken.clear()

    for raw in script.splitlines():
        line = raw.strip()
        if not line:
            continue
        if _BOUNDARY.fullmatch(line):
            finish_beat()
            directions.clear()
            image_prompt.clear()
            heading = line.strip("#* ")
            # A Markdown heading may also introduce plain narration.
            is_spoken = True
            is_image_prompt = False
            continue
        if cue := _CUE.fullmatch(line):
            label, line = cue.groups()
            if label.casefold().endswith("style"):
                continue
            next_is_spoken = label.split(maxsplit=1)[0].rstrip("*").casefold() in _SPOKEN
            if is_spoken and not next_is_spoken:
                if spoken:
                    finish_beat()
                    directions.clear()
                    image_prompt.clear()
            is_spoken = next_is_spoken
            is_image_prompt = label.casefold() in {"image prompt", "visual prompt"}
            if not is_spoken and not is_image_prompt:
                directions.append(label)
        if line:
            if is_spoken:
                spoken.append(line)
            elif is_image_prompt:
                image_prompt.append(line)
            else:
                directions.append(line)
    finish_beat()
    return shots
