"""Judge for providers without native video: speech-to-text + sampled frames + text judge.

The pipeline is decomposed: speech is transcribed (unless a Zoom VTT was supplied), a
handful of frames are inspected by a vision model and aggregated deterministically,
then a text model scores the rubric. The vendor-specific part is a `ChatBackend`
(OpenAI-compatible APIs, Anthropic), so every such provider shares this logic.
"""

from __future__ import annotations

import json
import logging
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol, TypeVar

from pydantic import BaseModel

from classq import media
from classq.providers.base import JudgeRequest, ProviderError
from classq.rubric import FRAME_PROMPT, SYSTEM_PROMPT, build_text_judge_prompt
from classq.schemas import (
    JudgeOutput,
    Severity,
    VideoJudgeOutput,
    VisualSetup,
    seconds_to_timestamp,
)
from classq.transcript import UNKNOWN_SPEAKER, Cue, render_transcript

logger = logging.getLogger(__name__)

# OpenAI and Groq reject transcription uploads above 25 MB (verify current limits).
MAX_AUDIO_BYTES = 25 * 1024 * 1024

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

T = TypeVar("T", bound=BaseModel)


class InvalidModelOutput(ProviderError):
    """The model kept returning output that fails schema validation."""


@dataclass(frozen=True, slots=True)
class TextPart:
    text: str


@dataclass(frozen=True, slots=True)
class ImagePart:
    jpeg: bytes


Part = TextPart | ImagePart


class AsrSegment(BaseModel):
    start: float
    end: float
    text: str


class ChatBackend(Protocol):
    """Vendor adapter. Implementations translate SDK errors into ProviderError."""

    label: str
    can_transcribe: bool

    def transcribe(self, audio: bytes, filename: str) -> list[AsrSegment]: ...

    def structured(
        self, *, model: str, system: str | None, parts: Sequence[Part], output: type[T]
    ) -> T: ...


class FrameReport(BaseModel):
    index: int
    tutor_tile_visible: bool
    tutor_camera_on: bool
    tutor_face_visible: bool
    branded_background: Literal["present", "absent", "unclear"]
    lighting: Literal["good", "dim", "poor"]
    note: str = ""


class FrameBatch(BaseModel):
    frames: list[FrameReport]


class FramesJudge:
    def __init__(
        self,
        *,
        name: str,
        backend: ChatBackend,
        judge_model: str,
        vision_model: str,
        frames: int,
        images_per_request: int,
        transcript_char_budget: int,
    ) -> None:
        self.name = name
        self.model = judge_model
        self._backend = backend
        self._vision_model = vision_model
        self._frames = frames
        self._images_per_request = images_per_request
        self._transcript_budget = transcript_char_budget

    def assess(self, request: JudgeRequest) -> VideoJudgeOutput:
        cues = list(request.cues) if request.cues else self._transcribe(request)
        request.progress("Inspecting sampled video frames…")
        visual = self._assess_visual(request, cues)
        request.progress("Scoring the class against the rubric…")
        judged = self._judge(request, cues, visual)
        return VideoJudgeOutput(**judged.model_dump(), visual_setup=visual)

    # --- speech -----------------------------------------------------------------------

    def _transcribe(self, request: JudgeRequest) -> list[Cue]:
        if not self._backend.can_transcribe:
            raise ProviderError(
                f"{self._backend.label} has no speech-to-text here; upload the Zoom .vtt "
                "transcript alongside the video, or pick a provider that transcribes."
            )
        request.progress("Extracting speech audio…")
        audio = media.extract_speech_audio(request.video_path, request.workdir / "speech.mp3")
        data = audio.read_bytes()
        if len(data) > MAX_AUDIO_BYTES:
            raise ProviderError(
                "Recording audio is too long for the transcription upload limit; "
                "upload the Zoom .vtt transcript alongside the video instead."
            )
        request.progress("Transcribing speech…")
        segments = self._backend.transcribe(data, "speech.mp3")
        # Whisper-style ASR has no diarisation, so speakers are unknown in this path.
        return [Cue(s.start, s.end, UNKNOWN_SPEAKER, s.text.strip()) for s in segments]

    # --- vision -----------------------------------------------------------------------

    def _assess_visual(self, request: JudgeRequest, cues: Sequence[Cue]) -> VisualSetup:
        # Sample only while the class is in session; pre-class waiting is not judged.
        start = request.facts.class_start_sec
        in_class_sec = max(0.0, request.facts.duration_sec - start)
        times = [start + t for t in media.evenly_spaced_times(in_class_sec, self._frames)]
        frames = [(t, media.extract_frame_jpeg(request.video_path, t)) for t in times]
        reports: list[FrameReport] = []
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
    ) -> list[FrameReport]:
        parts: list[Part] = [TextPart(FRAME_PROMPT)]
        for i, (at, jpeg) in enumerate(batch):
            parts.append(TextPart(f"Frame index {first_index + i} at {seconds_to_timestamp(at)}"))
            parts.append(ImagePart(jpeg))
        try:
            result = self._backend.structured(
                model=self._vision_model, system=None, parts=parts, output=FrameBatch
            )
        except InvalidModelOutput:
            logger.warning("Discarding unparseable frame batch at %d", first_index)
            # One bad batch should not sink the whole assessment; it just contributes
            # no visual evidence, which aggregate_visual reports as "unclear".
            return []
        return result.frames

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
        return self._backend.structured(
            model=self.model, system=SYSTEM_PROMPT, parts=[TextPart(prompt)], output=JudgeOutput
        )


def extract_json(raw: str) -> str:
    """Pull the JSON object out of a reply that may be wrapped in prose or code fences."""
    start, end = raw.find("{"), raw.rfind("}")
    return raw[start : end + 1] if 0 <= start < end else raw


def count_av_complaints(cues: Sequence[Cue]) -> int:
    return sum(len(_AV_COMPLAINT_RE.findall(c.text)) for c in cues)


def aggregate_visual(
    reports: Sequence[FrameReport], *, duration_sec: float, av_complaints: int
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
