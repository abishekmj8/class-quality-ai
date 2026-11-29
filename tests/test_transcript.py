from classq.transcript import UNKNOWN_SPEAKER, compute_metrics, parse_vtt, render_transcript

SAMPLE_VTT = """WEBVTT

1
00:00:05.000 --> 00:00:07.000
Tutor Name: Hello everyone, how are you?

2
00:00:08.000 --> 00:00:09.500
Meera: Good evening, ma'am.

3
00:00:10.000 --> 00:00:14.000
Audio shared by Tutor Name: Very good! Ravi, what is the best move here?

4
00:00:15.000 --> 00:00:16.000
Ravi: Knight to f3?

5
00:00:17.000 --> 00:00:20.000
Tutor Name: Excellent, well done. Time is 10:30 now.

00:00:21.000 --> 00:00:22.000
no speaker prefix here
"""


def test_parse_vtt_extracts_cues_and_speakers() -> None:
    cues = parse_vtt(SAMPLE_VTT)
    assert len(cues) == 6
    assert cues[0].start == 5.0 and cues[0].end == 7.0
    assert cues[1].speaker == "Meera"
    assert cues[-1].speaker == UNKNOWN_SPEAKER


def test_shared_audio_label_merges_into_tutor() -> None:
    cues = parse_vtt(SAMPLE_VTT)
    assert {c.speaker for c in cues} == {"Tutor Name", "Meera", "Ravi", UNKNOWN_SPEAKER}


def test_colon_inside_speech_is_not_a_speaker() -> None:
    cue = parse_vtt(SAMPLE_VTT)[4]
    assert cue.speaker == "Tutor Name"
    assert cue.text.endswith("10:30 now.")


def test_parse_handles_crlf_and_bom() -> None:
    cues = parse_vtt("﻿" + SAMPLE_VTT.replace("\n", "\r\n"))
    assert len(cues) == 6


def test_metrics_identify_tutor_and_quiet_students() -> None:
    metrics = compute_metrics(parse_vtt(SAMPLE_VTT))
    assert metrics is not None
    assert metrics.tutor == "Tutor Name"
    assert metrics.student_count == 2
    assert metrics.quiet_students == ["Meera", "Ravi"]
    assert metrics.tutor_questions == 2
    assert metrics.praise_phrases >= 3


def test_metrics_none_without_named_speakers() -> None:
    assert compute_metrics(parse_vtt("WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nhi\n")) is None


def test_render_respects_budget_and_keeps_opening_and_closing() -> None:
    lines = [
        f"{i}\n00:{i // 60:02d}:{i % 60:02d}.000 --> 00:{i // 60:02d}:{i % 60:02d}.500\n"
        f"Tutor: line number {i} with some padding text"
        for i in range(600)
    ]
    cues = parse_vtt("WEBVTT\n\n" + "\n\n".join(lines))
    text = render_transcript(cues, 4_000)
    assert len(text) <= 4_000 + 200  # markers are small and unbudgeted
    assert "line number 0 " in text
    assert "line number 599 " in text
    assert "omitted" in text


def test_render_returns_full_text_when_it_fits() -> None:
    cues = parse_vtt(SAMPLE_VTT)
    assert "omitted" not in render_transcript(cues, 100_000)
