import pytest
from pydantic import ValidationError

from classq.schemas import CriterionId, Evidence, QualityLabel, VideoJudgeOutput
from classq.scoring import label_for_score, score_assessment, weighted_score
from tests.conftest import JudgeFactory, make_visual


@pytest.mark.parametrize(
    ("score", "expected"),
    [
        (5, QualityLabel.EXCELLENT),  # 100
        (4, QualityLabel.EXCELLENT),  # 75
        (3, QualityLabel.AVERAGE),  # 50
        (2, QualityLabel.POOR),  # 25
        (1, QualityLabel.POOR),  # 0
    ],
)
def test_uniform_scores_map_to_expected_label(
    judge_output: JudgeFactory, score: int, expected: QualityLabel
) -> None:
    assert score_assessment(judge_output(score)).label == expected


def test_weighted_score_bounds() -> None:
    assert weighted_score(dict.fromkeys(CriterionId, 1)) == 0
    assert weighted_score(dict.fromkeys(CriterionId, 5)) == 100


def test_weighted_score_requires_all_criteria() -> None:
    with pytest.raises(ValueError, match="missing"):
        weighted_score({CriterionId.OPENING: 3})


def test_threshold_boundaries() -> None:
    assert label_for_score(65.0) == QualityLabel.EXCELLENT
    assert label_for_score(64.9) == QualityLabel.GOOD
    assert label_for_score(52.0) == QualityLabel.GOOD
    assert label_for_score(51.9) == QualityLabel.AVERAGE
    assert label_for_score(41.0) == QualityLabel.AVERAGE
    assert label_for_score(40.9) == QualityLabel.POOR


@pytest.mark.parametrize(
    "visual_override",
    [
        {"branded_background": "absent"},
        {"tutor_face_visible": "rarely"},
        {"camera_off_minutes": 8.0},
    ],
)
def test_setup_defects_cap_at_poor(
    judge_output: JudgeFactory, visual_override: dict[str, object]
) -> None:
    result = score_assessment(judge_output(5, make_visual(**visual_override)))
    assert result.uncapped_label == QualityLabel.EXCELLENT
    assert result.label == QualityLabel.POOR
    assert len(result.caps_applied) == 1


def test_every_triggered_cap_is_reported(judge_output: JudgeFactory) -> None:
    visual = make_visual(tutor_face_visible="rarely", camera_off_minutes=40.0)
    result = score_assessment(judge_output(5, visual))
    assert len(result.caps_applied) == 2


def test_severe_av_issues_cap_at_poor(judge_output: JudgeFactory) -> None:
    result = score_assessment(judge_output(5, make_visual(tutor_av_issues="severe")))
    assert result.label == QualityLabel.POOR


def test_student_av_issues_do_not_cap(judge_output: JudgeFactory) -> None:
    # Regression: a student's echoing second device capped a class at Poor.
    result = score_assessment(judge_output(5, make_visual(student_av_issues="severe")))
    assert result.label == QualityLabel.EXCELLENT
    assert result.caps_applied == []


def test_cap_never_raises_label(judge_output: JudgeFactory) -> None:
    result = score_assessment(judge_output(1, make_visual(branded_background="absent")))
    assert result.label == QualityLabel.POOR
    assert result.caps_applied == []


def test_judge_output_rejects_missing_or_duplicate_criteria(judge_output: JudgeFactory) -> None:
    data = judge_output().model_dump()
    data["criteria"] = data["criteria"][:-1]
    with pytest.raises(ValidationError, match="exactly once"):
        VideoJudgeOutput.model_validate(data)


def test_judge_output_rejects_out_of_range_score(judge_output: JudgeFactory) -> None:
    data = judge_output().model_dump()
    data["criteria"][0]["score"] = 7
    with pytest.raises(ValidationError, match="1-5"):
        VideoJudgeOutput.model_validate(data)


def test_evidence_timestamp_normalised() -> None:
    assert Evidence(timestamp="5:07", observation="x", quote=None).timestamp == "00:05:07"
    assert Evidence(timestamp="1:02:03", observation="x", quote=None).seconds == 3723
    with pytest.raises(ValidationError):
        Evidence(timestamp="about five minutes", observation="x", quote=None)
