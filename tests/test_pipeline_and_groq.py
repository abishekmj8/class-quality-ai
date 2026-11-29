from pathlib import Path

from classq.media import AudioFacts
from classq.pipeline import assess_recording
from classq.providers.base import JudgeRequest
from classq.providers.groq_judge import _FrameReport, aggregate_visual, count_av_complaints
from classq.schemas import QualityLabel, Silence, VideoJudgeOutput
from classq.transcript import Cue
from tests.conftest import JudgeFactory, make_visual
from tests.test_transcript import SAMPLE_VTT


class FakeJudge:
    name = "fake"
    model = "fake-1"

    def __init__(self, output: VideoJudgeOutput) -> None:
        self._output = output
        self.requests: list[JudgeRequest] = []

    def assess(self, request: JudgeRequest) -> VideoJudgeOutput:
        self.requests.append(request)
        return self._output


def test_pipeline_combines_facts_judge_and_scoring(
    tmp_path: Path, judge_output: JudgeFactory
) -> None:
    judge = FakeJudge(judge_output(5, make_visual(branded_background="absent")))
    messages: list[str] = []

    result = assess_recording(
        video_path=tmp_path / "class.mp4",
        vtt_text=SAMPLE_VTT,
        judge=judge,
        workdir=tmp_path,
        analyse_audio=lambda _: AudioFacts(1800.0, [Silence(start=10, end=50)]),
        progress=messages.append,
    )

    assert result.label == QualityLabel.POOR  # no branded background caps at Poor
    assert result.uncapped_label == QualityLabel.EXCELLENT
    assert result.provider == "fake"
    assert result.facts.transcript is not None
    assert result.facts.transcript.tutor == "Tutor Name"
    assert judge.requests[0].cues is not None
    assert messages


def test_pipeline_without_vtt_passes_no_cues(tmp_path: Path, judge_output: JudgeFactory) -> None:
    judge = FakeJudge(judge_output(3))
    result = assess_recording(
        video_path=tmp_path / "class.mp4",
        vtt_text=None,
        judge=judge,
        workdir=tmp_path,
        analyse_audio=lambda _: AudioFacts(600.0, []),
    )
    assert judge.requests[0].cues is None
    assert result.facts.transcript is None


def _frame(index: int, **overrides: object) -> _FrameReport:
    base: dict[str, object] = {
        "index": index,
        "tutor_tile_visible": True,
        "tutor_camera_on": True,
        "tutor_face_visible": True,
        "branded_background": "present",
        "lighting": "good",
    }
    return _FrameReport.model_validate(base | overrides)


def test_aggregate_visual_good_setup() -> None:
    visual = aggregate_visual([_frame(i) for i in range(10)], duration_sec=3000, av_complaints=0)
    assert visual.branded_background == "present"
    assert visual.tutor_face_visible == "mostly"
    assert visual.camera_off_minutes == 0
    assert visual.tutor_av_issues == "none"


def test_aggregate_visual_camera_off_and_no_background() -> None:
    frames = [_frame(i, branded_background="absent") for i in range(6)] + [
        _frame(i, tutor_camera_on=False, tutor_face_visible=False) for i in range(6, 10)
    ]
    visual = aggregate_visual(frames, duration_sec=3000, av_complaints=7)
    assert visual.branded_background == "absent"
    assert visual.tutor_face_visible == "partly"
    assert visual.camera_off_minutes == 20.0
    assert visual.tutor_av_issues == "severe"
    assert visual.student_av_issues == "none"


def test_aggregate_visual_no_tutor_tile_is_unclear() -> None:
    frames = [_frame(i, tutor_tile_visible=False) for i in range(4)]
    visual = aggregate_visual(frames, duration_sec=600, av_complaints=0)
    assert visual.branded_background == "unclear"


def test_count_av_complaints() -> None:
    cues = [
        Cue(0, 1, "A", "Sir, can you be a little louder?"),
        Cue(1, 2, "B", "I can't hear you"),
        Cue(2, 3, "C", "Nice move"),
    ]
    assert count_av_complaints(cues) == 2
