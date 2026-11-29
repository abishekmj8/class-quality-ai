"""Groq fallback judge: Whisper ASR + sampled-frame vision + text judge.

Groq has no native video input, so the pipeline is decomposed: speech is transcribed
(unless a Zoom VTT was supplied), a handful of frames are inspected by a vision model and
aggregated deterministically, then a text model scores the rubric.
"""

from __future__ import annotations

import base64
import json
import logging
import re
from collections import Counter
from collections.abc import Sequence
from typing import Literal

import groq
from pydantic import BaseModel, ValidationError

from classq import media
from classq.providers.base import JudgeRequest, ProviderError, ProviderRateLimited
from classq.rubric import FRAME_PROMPT, SYSTEM_PROMPT, build_text_judge_prompt
from classq.schemas import (
    JudgeOutput,
    Severity,
    VideoJudgeOutput,
    VisualSetup,
    seconds_to_timestamp,
)
from classq.transcript import UNKNOWN_SPEAKER, Cue, render_transcript

# Groq free tier rejects audio uploads above 25 MB (verify current limit).
MAX_AUDIO_BYTES = 25 * 1024 * 1024
_MAX_JUDGE_ATTEMPTS = 2

logger = logging.getLogger(__name__)

# Aggregation thresholds for frame-level observations.
FACE_MOSTLY_SHARE = 0.7
FACE_PARTLY_SHARE = 0.3
BACKGROUND_PRESENT_SHARE = 0.6
BACKGROUND_PARTIAL_SHARE = 0.2
# Repeated "can't hear you" style complaints indicate tutor-side AV trouble.
AV_COMPLAINTS_MINOR = 2
AV_COMPLAINTS_SEVERE = 6
_AV_COMPLAINT_RE = re.compile(
    r"can'?t hear|cannot hear|not (?:clear|audible)|(?:be )?(?:a little )?louder|"
    r"voice is (?:breaking|cutting)|you(?:'re| are) on mute|lagging|screen (?:is )?not visible",
    re.IGNORECASE,
)


class _AsrSegment(BaseModel):
    start: float
    end: float
    text: str


class _FrameReport(BaseModel):
    index: int
    tutor_tile_visible: bool
    tutor_camera_on: bool
    tutor_face_visible: bool
    branded_background: Literal["present", "absent", "unclear"]
    lighting: Literal["good", "dim", "poor"]
    note: str = ""


class _FrameBatch(BaseModel):
    frames: list[_FrameReport]


class GroqJudge:
    name = "groq"

    def __init__(
        self,
        *,
        api_key: str,
        asr_model: str,
        vision_model: str,
        judge_model: str,
        frames: int,
        images_per_request: int,
        timeout_s: float,
        transcript_char_budget: int,
    ) -> None:
        self.model = judge_model
        self._asr_model = asr_model
        self._vision_model = vision_model
        self._frames = frames
        self._images_per_request = images_per_request
        self._transcript_budget = transcript_char_budget
        self._client = groq.Groq(api_key=api_key, timeout=timeout_s, max_retries=1)

    def assess(self, request: JudgeRequest) -> VideoJudgeOutput:
        try:
            cues = list(request.cues) if request.cues else self._transcribe(request)
            request.progress("Inspecting sampled video frames…")
            visual = self._assess_visual(request, cues)
            request.progress("Scoring the class against the rubric…")
            judged = self._judge(request, cues, visual)
        except groq.RateLimitError as exc:
            raise ProviderRateLimited(
                "Groq free-tier quota reached. Wait a minute and retry, or switch provider."
            ) from exc
        except groq.APIError as exc:
            raise ProviderError(f"Groq error: {exc.message}") from exc
        return VideoJudgeOutput(**judged.model_dump(), visual_setup=visual)

    # --- speech -----------------------------------------------------------------------

    def _transcribe(self, request: JudgeRequest) -> list[Cue]:
        request.progress("Extracting speech audio…")
        audio = media.extract_speech_audio(request.video_path, request.workdir / "speech.mp3")
        data = audio.read_bytes()
        if len(data) > MAX_AUDIO_BYTES:
            raise ProviderError(
                "Recording audio is too long for Groq's free-tier transcription limit; "
                "upload the Zoom .vtt transcript alongside the video instead."
            )
        request.progress("Transcribing speech with Whisper…")
        result = self._client.audio.transcriptions.create(
            file=("speech.mp3", data),
            model=self._asr_model,
            response_format="verbose_json",
            temperature=0,
        )
        raw_segments = result.model_dump().get("segments") or []
        try:
            segments = [_AsrSegment.model_validate(s) for s in raw_segments]
        except ValidationError as exc:
            raise ProviderError("Unexpected transcription format from Groq.") from exc
        # Whisper has no diarisation, so speakers are unknown in this path.
        return [Cue(s.start, s.end, UNKNOWN_SPEAKER, s.text.strip()) for s in segments]

    # --- vision -----------------------------------------------------------------------

    def _assess_visual(self, request: JudgeRequest, cues: Sequence[Cue]) -> VisualSetup:
        # Sample only while the class is in session; pre-class waiting is not judged.
        start = request.facts.class_start_sec
        in_class_sec = max(0.0, request.facts.duration_sec - start)
        times = [start + t for t in media.evenly_spaced_times(in_class_sec, self._frames)]
        frames = [(t, media.extract_frame_jpeg(request.video_path, t)) for t in times]
        reports: list[_FrameReport] = []
        for offset in range(0, len(frames), self._images_per_request):
            batch = frames[offset : offset + self._images_per_request]
            reports.extend(self._inspect_frames(batch, first_index=offset))
        return aggregate_visual(
            reports,
            duration_sec=in_class_sec,
            av_complaints=count_av_complaints(cues),
        )

    def _inspect_frames(
        self, batch: Sequence[tuple[float, bytes]], *, first_index: int
    ) -> list[_FrameReport]:
        content: list[dict[str, object]] = [{"type": "text", "text": FRAME_PROMPT}]
        for i, (at, jpeg) in enumerate(batch):
            encoded = base64.b64encode(jpeg).decode("ascii")
            content.append(
                {
                    "type": "text",
                    "text": f"Frame index {first_index + i} at {seconds_to_timestamp(at)}",
                }
            )
            content.append(
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{encoded}"}}
            )
        response = self._client.chat.completions.create(
            model=self._vision_model,
            messages=[{"role": "user", "content": content}],  # type: ignore[list-item]
            temperature=0,
            response_format={"type": "json_object"},
        )
        try:
            return _FrameBatch.model_validate_json(response.choices[0].message.content or "").frames
        except ValidationError as exc:
            logger.warning(
                "Discarding unparseable frame batch at %d: %d errors",
                first_index,
                exc.error_count(),
            )
            # One bad batch should not sink the whole assessment; it just contributes
            # no visual evidence, which aggregate_visual reports as "unclear".
            return []

    # --- judge ------------------------------------------------------------------------

    def _judge(
        self, request: JudgeRequest, cues: Sequence[Cue], visual: VisualSetup
    ) -> JudgeOutput:
        prompt = build_text_judge_prompt(
            request.facts,
            render_transcript(cues, self._transcript_budget),
            visual,
            json.dumps(JudgeOutput.model_json_schema()),
        )
        messages: list[dict[str, str]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ]
        last_error: ValidationError | None = None
        for _ in range(_MAX_JUDGE_ATTEMPTS):
            response = self._client.chat.completions.create(
                model=self.model,
                messages=messages,  # type: ignore[arg-type]
                temperature=0,
                response_format={"type": "json_object"},
            )
            raw = response.choices[0].message.content or ""
            try:
                return JudgeOutput.model_validate_json(raw)
            except ValidationError as exc:
                last_error = exc
                messages = [
                    *messages,
                    {"role": "assistant", "content": raw},
                    {
                        "role": "user",
                        "content": f"Invalid: {exc.errors()[:3]}. Return corrected JSON only.",
                    },
                ]
        raise ProviderError(f"Groq did not return a valid assessment: {last_error}")


def count_av_complaints(cues: Sequence[Cue]) -> int:
    return sum(len(_AV_COMPLAINT_RE.findall(c.text)) for c in cues)


def aggregate_visual(
    reports: Sequence[_FrameReport], *, duration_sec: float, av_complaints: int
) -> VisualSetup:
    """Deterministically fold per-frame observations into a class-level setup verdict.

    Transcript complaints ("can't hear you, sir") are almost always children reporting
    the tutor's audio, so they count as tutor-side; student-side issues can't be
    attributed from frames + text and are reported as "none".
    """
    tutor_av: Severity = (
        "severe"
        if av_complaints >= AV_COMPLAINTS_SEVERE
        else "minor"
        if av_complaints >= AV_COMPLAINTS_MINOR
        else "none"
    )
    tile_frames = [r for r in reports if r.tutor_tile_visible]
    if not tile_frames:
        return VisualSetup(
            branded_background="unclear",
            tutor_face_visible="rarely",
            camera_off_minutes=0,
            lighting="good",
            tutor_av_issues=tutor_av,
            student_av_issues="none",
            notes=f"Tutor tile not identifiable in {len(reports)} sampled frames; "
            f"{av_complaints} audio/visibility complaints in transcript.",
        )

    face_share = sum(r.tutor_face_visible for r in tile_frames) / len(tile_frames)
    off_share = sum(not r.tutor_camera_on for r in tile_frames) / len(tile_frames)
    on_frames = [r for r in tile_frames if r.tutor_camera_on]
    judged_bg = [r for r in on_frames if r.branded_background != "unclear"]
    bg_share = (
        sum(r.branded_background == "present" for r in judged_bg) / len(judged_bg)
        if judged_bg
        else None
    )
    lighting = Counter(r.lighting for r in on_frames).most_common(1)[0][0] if on_frames else "good"

    return VisualSetup(
        branded_background=(
            "unclear"
            if bg_share is None
            else "present"
            if bg_share >= BACKGROUND_PRESENT_SHARE
            else "partial"
            if bg_share >= BACKGROUND_PARTIAL_SHARE
            else "absent"
        ),
        tutor_face_visible=(
            "mostly"
            if face_share >= FACE_MOSTLY_SHARE
            else "partly"
            if face_share >= FACE_PARTLY_SHARE
            else "rarely"
        ),
        camera_off_minutes=round(off_share * duration_sec / 60, 1),
        lighting=lighting,
        tutor_av_issues=tutor_av,
        student_av_issues="none",
        notes=(
            f"From {len(reports)} sampled frames ({len(tile_frames)} showing the tutor tile): "
            f"face visible in {face_share:.0%}, camera off in {off_share:.0%}. "
            f"{av_complaints} audio/visibility complaints in transcript."
        ),
    )
