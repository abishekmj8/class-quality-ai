"""Deterministic label computation from per-criterion scores.

The LLM never chooses the final label: it scores criteria, and this module turns scores
into a label with explicit, auditable business rules.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from classq.rubric import WEIGHTS
from classq.schemas import LABEL_ORDER, CriterionId, QualityLabel, VideoJudgeOutput

# Lower bounds on the 0-100 weighted score, calibrated on the 10 labelled sample classes
# (scripts/evaluate.py, 2026-11-29, gemini-3.5-flash). Deliberately evenly spaced rather
# than the grid-search optimum (41/43.5/60), which fit the samples equally well but left
# a 2.5-point-wide Average band. Leave-one-out: 5/10 exact, 10/10 within one tier; the
# Good/Average boundary is not separable on this data.
LABEL_THRESHOLDS: tuple[tuple[float, QualityLabel], ...] = (
    (65.0, QualityLabel.EXCELLENT),
    (52.0, QualityLabel.GOOD),
    (41.0, QualityLabel.AVERAGE),
)
# Reviewers flagged camera-off stretches as a defect; a few minutes is tolerated
# (reconnects, screen-share switches).
CAMERA_OFF_CAP_MINUTES = 5.0


@dataclass(frozen=True, slots=True)
class ScoreResult:
    label: QualityLabel
    uncapped_label: QualityLabel
    weighted_score: float
    caps_applied: list[str]


def weighted_score(scores: Mapping[CriterionId, int]) -> float:
    """Map 1-5 criterion scores onto 0-100 using rubric weights."""
    missing = set(WEIGHTS) - set(scores)
    if missing:
        raise ValueError(f"missing criterion scores: {sorted(missing)}")
    return round(sum(WEIGHTS[c] * (scores[c] - 1) / 4 for c in WEIGHTS), 1)


def label_for_score(score: float) -> QualityLabel:
    for threshold, label in LABEL_THRESHOLDS:
        if score >= threshold:
            return label
    return QualityLabel.POOR


def _min_label(a: QualityLabel, b: QualityLabel) -> QualityLabel:
    return LABEL_ORDER[min(a.rank, b.rank)]


def score_assessment(judge: VideoJudgeOutput) -> ScoreResult:
    scores = {c.criterion: c.score for c in judge.criteria}
    total = weighted_score(scores)
    uncapped = label_for_score(total)

    # Hard caps encode reviewer rules that a good weighted average must not hide. The
    # organiser's "known quality issue" tier is defined by these defects ("no background",
    # "can't see his face"), and a weak class was flagged for the tutor's camera being off;
    # all of those sit below Average, so each defect caps at Poor. With Average caps,
    # B392 and B482 were rated Average on the sample set.
    caps: list[tuple[QualityLabel, str]] = []
    visual = judge.visual_setup
    if visual.tutor_av_issues == "severe":
        caps.append((QualityLabel.POOR, "Severe audio/video problems on the tutor's side"))
    if visual.tutor_face_visible == "rarely":
        caps.append((QualityLabel.POOR, "Tutor's face rarely visible"))
    if visual.camera_off_minutes >= CAMERA_OFF_CAP_MINUTES:
        caps.append(
            (
                QualityLabel.POOR,
                f"Tutor camera off for ~{visual.camera_off_minutes:.0f} min",
            )
        )
    if visual.branded_background == "absent":
        caps.append((QualityLabel.POOR, "No 8x8 branded background"))

    label = uncapped
    applied: list[str] = []
    for cap_label, reason in caps:
        # Report every rule that constrains the score-based label, not just the first.
        if cap_label.rank < uncapped.rank:
            applied.append(f"{reason} → capped at {cap_label.value}")
        label = _min_label(label, cap_label)

    return ScoreResult(
        label=label, uncapped_label=uncapped, weighted_score=total, caps_applied=applied
    )
