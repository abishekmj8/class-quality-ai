"""Zoom WebVTT parsing, engagement metrics and budgeted transcript rendering."""

from __future__ import annotations

import re
import statistics
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from classq.schemas import TranscriptMetrics, seconds_to_timestamp

_CUE_TIME_RE = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[.,](\d{3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[.,](\d{3})"
)
# Zoom prefixes screen-share audio with this; it is the same person as the sharer.
_SHARED_AUDIO_PREFIX = "audio shared by "
# Longest plausible display name; guards against splitting on colons inside speech.
_MAX_SPEAKER_LEN = 48
UNKNOWN_SPEAKER = "Unknown"

_PRAISE_RE = re.compile(
    r"\b(very good|very nice|excellent|well done|great job|good job|awesome|superb|"
    r"brilliant|perfect|fantastic|amazing|good answer|correct)\b",
    re.IGNORECASE,
)
# A student is flagged as possibly left out with at most this many turns, or with fewer
# than this share of the median student's turns (e.g. 9 turns when peers have ~110).
QUIET_STUDENT_MAX_TURNS = 2
QUIET_STUDENT_SHARE_OF_MEDIAN = 0.2
OPENING_WINDOW_SEC = 600


@dataclass(frozen=True, slots=True)
class Cue:
    start: float
    end: float
    speaker: str
    text: str


def _to_seconds(h: str, m: str, s: str, ms: str) -> float:
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000


def _normalise_speaker(raw: str) -> str:
    name = raw.strip()
    if name.lower().startswith(_SHARED_AUDIO_PREFIX):
        name = name[len(_SHARED_AUDIO_PREFIX) :].strip()
    return name or UNKNOWN_SPEAKER


def _split_speaker(body: str) -> tuple[str, str]:
    speaker, sep, text = body.partition(": ")
    if sep and 0 < len(speaker) <= _MAX_SPEAKER_LEN and not speaker.strip().isdigit():
        return _normalise_speaker(speaker), text.strip()
    return UNKNOWN_SPEAKER, body.strip()


def parse_vtt(content: str) -> list[Cue]:
    """Parse WebVTT into cues. Tolerates missing cue numbers, CRLF and multi-line text."""
    cues: list[Cue] = []
    for block in re.split(r"\r?\n\s*\r?\n", content.lstrip("﻿")):
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        for index, line in enumerate(lines):
            match = _CUE_TIME_RE.search(line)
            if not match:
                continue
            body = " ".join(lines[index + 1 :])
            if body:
                groups = match.groups()
                speaker, text = _split_speaker(body)
                cues.append(Cue(_to_seconds(*groups[:4]), _to_seconds(*groups[4:]), speaker, text))
            break
    return sorted(cues, key=lambda c: c.start)


def _quiet_students(student_turns: dict[str, int]) -> list[str]:
    if not student_turns:
        return []
    relative_floor = statistics.median(student_turns.values()) * QUIET_STUDENT_SHARE_OF_MEDIAN
    threshold = max(QUIET_STUDENT_MAX_TURNS, relative_floor)
    return sorted(name for name, turns in student_turns.items() if turns <= threshold)


def compute_metrics(cues: Sequence[Cue]) -> TranscriptMetrics | None:
    named = [c for c in cues if c.speaker != UNKNOWN_SPEAKER]
    if not named:
        return None

    words: Counter[str] = Counter()
    talk_time: Counter[str] = Counter()
    turns: Counter[str] = Counter()
    for cue in named:
        words[cue.speaker] += len(cue.text.split())
        talk_time[cue.speaker] += max(0.0, cue.end - cue.start)
        turns[cue.speaker] += 1

    # Assumption: the tutor speaks the most words. Holds for every sample class.
    tutor = words.most_common(1)[0][0]
    student_turns = {name: count for name, count in turns.items() if name != tutor}
    span_min = max((cues[-1].end - cues[0].start) / 60, 1 / 60)
    total_talk = sum(talk_time.values()) or 1.0
    opening_end = cues[0].start + OPENING_WINDOW_SEC
    tutor_text = [c.text for c in named if c.speaker == tutor]

    return TranscriptMetrics(
        tutor=tutor,
        student_count=len(student_turns),
        student_turns=dict(sorted(student_turns.items(), key=lambda kv: -kv[1])),
        quiet_students=_quiet_students(student_turns),
        tutor_talk_share=round(talk_time[tutor] / total_talk, 3),
        turns_per_minute=round(len(cues) / span_min, 2),
        tutor_questions=sum(1 for t in tutor_text if "?" in t),
        praise_phrases=sum(len(_PRAISE_RE.findall(t)) for t in tutor_text),
        student_turns_first_10_min=sum(
            1 for c in named if c.speaker != tutor and c.start <= opening_end
        ),
        first_cue_at=cues[0].start,
        last_cue_at=cues[-1].end,
    )


def _render(cue: Cue) -> str:
    return f"[{seconds_to_timestamp(cue.start)}] {cue.speaker}: {cue.text}"


def render_transcript(cues: Sequence[Cue], char_budget: int) -> str:
    """Render cues as text within a character budget.

    Opening and closing minutes are where rapport, intros, homework and wrap-up happen,
    so they are kept verbatim; the middle is sampled evenly so pacing stays visible.
    """
    lines = [_render(c) for c in cues]
    full = "\n".join(lines)
    if len(full) <= char_budget:
        return full

    head_budget, tail_budget = int(char_budget * 0.35), int(char_budget * 0.2)
    middle_budget = char_budget - head_budget - tail_budget

    head: list[str] = []
    used = 0
    for line in lines:
        if used + len(line) + 1 > head_budget:
            break
        head.append(line)
        used += len(line) + 1

    tail: list[str] = []
    used = 0
    for line in reversed(lines[len(head) :]):
        if used + len(line) + 1 > tail_budget:
            break
        tail.append(line)
        used += len(line) + 1
    tail.reverse()

    middle_pool = lines[len(head) : len(lines) - len(tail)]
    middle: list[str] = []
    if middle_pool:
        avg_len = max(1, sum(len(line) + 1 for line in middle_pool) // len(middle_pool))
        keep = max(1, middle_budget // avg_len)
        step = max(1, len(middle_pool) // keep)
        middle = middle_pool[::step][:keep]

    omitted = len(lines) - len(head) - len(middle) - len(tail)
    marker = f"... [{omitted} lines omitted; middle of class sampled evenly] ..."
    return "\n".join([*head, marker, *middle, "... [sampling ends] ...", *tail])
