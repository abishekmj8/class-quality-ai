from pathlib import Path

from classq.media import AudioFacts, class_window, in_class_silences
from classq.pipeline import assess_recording
from classq.schemas import Silence
from classq.transcript import Cue, compute_metrics
from tests.conftest import JudgeFactory
from tests.test_pipeline_and_frames import FakeJudge
from tests.test_transcript import SAMPLE_VTT

PRE_CLASS = Silence(start=0.0, end=139.5)
MID_CLASS = Silence(start=600.0, end=660.0)
POST_CLASS = Silence(start=2700.0, end=2770.0)


def test_window_from_speech_bounds() -> None:
    assert class_window([PRE_CLASS], 2770, speech_start=139.3, speech_end=2769) == (139.3, 2769)


def test_window_trims_edge_silences_without_transcript() -> None:
    assert class_window([PRE_CLASS, MID_CLASS, POST_CLASS], 2770) == (139.5, 2700.0)


def test_window_without_edge_silence_is_whole_recording() -> None:
    assert class_window([MID_CLASS], 2770) == (0.0, 2770)


def test_in_class_silences_drop_waiting_and_clip() -> None:
    kept = in_class_silences([PRE_CLASS, MID_CLASS, POST_CLASS], 100.0, 2700.0)
    assert kept == [Silence(start=100.0, end=139.5), MID_CLASS]


def test_pipeline_keeps_only_in_class_silence(tmp_path: Path, judge_output: JudgeFactory) -> None:
    in_class = Silence(start=7.0, end=20.0)
    result = assess_recording(
        video_path=tmp_path / "c.mp4",
        vtt_text=SAMPLE_VTT,  # speech from 5s to 22s
        judge=FakeJudge(judge_output()),
        workdir=tmp_path,
        analyse_audio=lambda _: AudioFacts(
            3000.0, [Silence(start=0, end=4), in_class, Silence(start=30, end=3000)]
        ),
    )
    assert result.facts.class_start_sec == 5.0
    assert result.facts.silences == [in_class]


def test_quiet_student_relative_to_peers() -> None:
    # Two active students and one with 9 turns.
    turns = {"Student A": 110, "Student B": 148, "Student C": 9}
    cues = [Cue(i, i + 1, "Tutor", "a long tutor sentence " * 5) for i in range(300)]
    for name, count in turns.items():
        cues += [Cue(0, 1, name, "ok") for _ in range(count)]
    metrics = compute_metrics(cues)
    assert metrics is not None
    assert metrics.quiet_students == ["Student C"]
