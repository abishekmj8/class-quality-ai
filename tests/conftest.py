from __future__ import annotations

from collections.abc import Callable

import pytest

from classq.schemas import (
    CriterionId,
    CriterionOutput,
    Evidence,
    VideoJudgeOutput,
    VisualSetup,
)

JudgeFactory = Callable[..., VideoJudgeOutput]


def make_visual(**overrides: object) -> VisualSetup:
    base: dict[str, object] = {
        "branded_background": "present",
        "tutor_face_visible": "mostly",
        "camera_off_minutes": 0.0,
        "lighting": "good",
        "tutor_av_issues": "none",
        "student_av_issues": "none",
        "notes": "",
    }
    return VisualSetup.model_validate(base | overrides)


@pytest.fixture
def judge_output() -> JudgeFactory:
    def build(score: int = 4, visual: VisualSetup | None = None) -> VideoJudgeOutput:
        return VideoJudgeOutput(
            summary="summary",
            criteria=[
                CriterionOutput(
                    criterion=cid,
                    score=score,
                    rationale="why",
                    evidence=[Evidence(timestamp="01:05", observation="seen", quote=None)],
                    improvement="do this",
                )
                for cid in CriterionId
            ],
            strengths=["a"],
            improvements=["b"],
            visual_setup=visual or make_visual(),
        )

    return build
