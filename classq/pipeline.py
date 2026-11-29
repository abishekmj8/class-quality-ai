"""End-to-end orchestration: local facts → provider judge → deterministic scoring."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from classq import media
from classq.config import Settings
from classq.providers.base import JudgeRequest, ProgressFn, VideoJudge
from classq.schemas import Assessment, LocalFacts
from classq.scoring import score_assessment
from classq.transcript import compute_metrics, parse_vtt

AudioAnalyser = Callable[[Path], media.AudioFacts]

MIN_REPORTED_SILENCE_SEC = 10.0


def default_audio_analyser(settings: Settings) -> AudioAnalyser:
    def analyse(path: Path) -> media.AudioFacts:
        return media.analyse_audio(
            path, min_silence_sec=settings.silence_min_sec, noise_db=settings.silence_noise_db
        )

    return analyse


def _noop(_: str) -> None:
    return None


def assess_recording(
    *,
    video_path: Path,
    vtt_text: str | None,
    judge: VideoJudge,
    workdir: Path,
    analyse_audio: AudioAnalyser,
    progress: ProgressFn = _noop,
) -> Assessment:
    """Assess one recording. `workdir` must be a private temp dir owned by the caller."""
    progress("Measuring duration and dead air…")
    audio = analyse_audio(video_path)

    cues = parse_vtt(vtt_text) if vtt_text else None
    start, end = media.class_window(
        audio.silences,
        audio.duration_sec,
        speech_start=cues[0].start if cues else None,
        speech_end=cues[-1].end if cues else None,
    )
    facts = LocalFacts(
        duration_sec=audio.duration_sec,
        class_start_sec=start,
        # Clipping to the window can leave short slivers that aren't real dead air.
        silences=[
            s
            for s in media.in_class_silences(audio.silences, start, end)
            if s.duration >= MIN_REPORTED_SILENCE_SEC
        ],
        transcript=compute_metrics(cues) if cues else None,
    )

    judged = judge.assess(
        JudgeRequest(
            video_path=video_path,
            facts=facts,
            cues=cues or None,
            workdir=workdir,
            progress=progress,
        )
    )
    result = score_assessment(judged)
    return Assessment(
        label=result.label,
        uncapped_label=result.uncapped_label,
        weighted_score=result.weighted_score,
        caps_applied=result.caps_applied,
        provider=judge.name,
        model=judge.model,
        judge=judged,
        facts=facts,
    )
