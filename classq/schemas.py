"""Typed contracts shared by providers, scoring and the UI.

The `*Output` models double as the structured-output schema sent to the LLM, so they
deliberately avoid field defaults and JSON-schema constraints (Gemini's response_schema
rejects defaults); range/format checks live in validators instead.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator


class QualityLabel(StrEnum):
    POOR = "Poor"
    AVERAGE = "Average"
    GOOD = "Good"
    EXCELLENT = "Excellent"

    @property
    def rank(self) -> int:
        return LABEL_ORDER.index(self)


LABEL_ORDER: tuple[QualityLabel, ...] = (
    QualityLabel.POOR,
    QualityLabel.AVERAGE,
    QualityLabel.GOOD,
    QualityLabel.EXCELLENT,
)


class CriterionId(StrEnum):
    OPENING = "opening_rapport"
    ENGAGEMENT = "individual_engagement"
    ENERGY = "energy_warmth"
    CLARITY = "teaching_clarity"
    CLOSURE = "closure_homework"
    SETUP = "visual_av_setup"


_TIMESTAMP_RE = re.compile(r"^(?:(\d{1,2}):)?(\d{1,3}):(\d{2})$")


def timestamp_to_seconds(value: str) -> int:
    match = _TIMESTAMP_RE.match(value.strip())
    if not match:
        raise ValueError(f"timestamp must be MM:SS or HH:MM:SS, got {value!r}")
    hours, minutes, seconds = match.groups()
    return int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds)


def seconds_to_timestamp(total: float) -> str:
    whole = max(0, int(total))
    hours, rem = divmod(whole, 3600)
    minutes, seconds = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


class Evidence(BaseModel):
    timestamp: str
    observation: str
    quote: str | None

    @field_validator("timestamp")
    @classmethod
    def _valid_timestamp(cls, value: str) -> str:
        return seconds_to_timestamp(timestamp_to_seconds(value))

    @property
    def seconds(self) -> int:
        return timestamp_to_seconds(self.timestamp)


class CriterionOutput(BaseModel):
    criterion: CriterionId
    score: int
    rationale: str
    evidence: list[Evidence]
    improvement: str

    @field_validator("score")
    @classmethod
    def _score_in_range(cls, value: int) -> int:
        if not 1 <= value <= 5:
            raise ValueError(f"score must be 1-5, got {value}")
        return value

    @field_validator("evidence")
    @classmethod
    def _has_evidence(cls, value: list[Evidence]) -> list[Evidence]:
        if not value:
            raise ValueError("each criterion needs at least one timestamped evidence item")
        return value


Severity = Literal["none", "minor", "severe"]


class VisualSetup(BaseModel):
    """Setup observed while the class is in session (pre-class waiting excluded).

    A/V problems are split by source: only the tutor's own setup counts against the tutor
    (a student's echoing second device must not cap the label), but student-side issues
    are still recorded so the judge has somewhere to put them.
    """

    branded_background: Literal["present", "partial", "absent", "unclear"]
    tutor_face_visible: Literal["mostly", "partly", "rarely"]
    camera_off_minutes: float
    lighting: Literal["good", "dim", "poor"]
    tutor_av_issues: Severity
    student_av_issues: Severity
    notes: str

    @field_validator("camera_off_minutes")
    @classmethod
    def _non_negative(cls, value: float) -> float:
        if value < 0:
            raise ValueError("camera_off_minutes cannot be negative")
        return value


class JudgeOutput(BaseModel):
    """What a text-only judge returns (visual setup is assessed separately)."""

    summary: str
    criteria: list[CriterionOutput]
    strengths: list[str]
    improvements: list[str]

    @field_validator("criteria")
    @classmethod
    def _all_criteria_once(cls, value: list[CriterionOutput]) -> list[CriterionOutput]:
        seen = [c.criterion for c in value]
        missing = set(CriterionId) - set(seen)
        if missing or len(seen) != len(set(seen)):
            raise ValueError(
                f"criteria must contain each criterion exactly once; missing={sorted(missing)}"
            )
        return value


class VideoJudgeOutput(JudgeOutput):
    """What a native-video judge (Gemini) returns."""

    visual_setup: VisualSetup


class Silence(BaseModel):
    model_config = ConfigDict(frozen=True)

    start: float
    end: float

    @property
    def duration(self) -> float:
        return self.end - self.start


class TranscriptMetrics(BaseModel):
    model_config = ConfigDict(frozen=True)

    tutor: str
    student_count: int
    student_turns: dict[str, int]
    quiet_students: list[str]
    tutor_talk_share: float
    turns_per_minute: float
    tutor_questions: int
    praise_phrases: int
    student_turns_first_10_min: int
    first_cue_at: float
    last_cue_at: float


class LocalFacts(BaseModel):
    """Signals computed without any LLM; passed to the judge and shown in the report."""

    model_config = ConfigDict(frozen=True)

    duration_sec: float
    # When teaching starts (first speech); earlier silence/camera-off is pre-class waiting.
    class_start_sec: float
    # Dead air within the class only.
    silences: list[Silence]
    transcript: TranscriptMetrics | None

    @property
    def long_silences(self) -> list[Silence]:
        return sorted(self.silences, key=lambda s: s.duration, reverse=True)


class Assessment(BaseModel):
    label: QualityLabel
    weighted_score: float
    uncapped_label: QualityLabel
    caps_applied: list[str]
    provider: str
    model: str
    judge: VideoJudgeOutput
    facts: LocalFacts
