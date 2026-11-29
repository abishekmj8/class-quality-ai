"""Gemini judge: watches and listens to the (downscaled) recording natively."""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from pathlib import Path

import httpx
from google import genai
from google.genai import errors, types
from pydantic import ValidationError

from classq import media
from classq.providers.base import (
    JudgeRequest,
    ProgressFn,
    ProviderError,
    ProviderRateLimited,
)
from classq.rubric import SYSTEM_PROMPT, build_video_prompt
from classq.schemas import VideoJudgeOutput
from classq.transcript import render_transcript

_POLL_INTERVAL_S = 5
_MAX_PROCESSING_WAIT_S = 600
# Free-tier models frequently return 503 "high demand"; back off before retrying.
_SERVER_ERROR_BACKOFF_S: tuple[int, ...] = (10, 30)
# Attempts per model: covers schema-invalid answers as well as server errors.
_MAX_ATTEMPTS_PER_MODEL = 3
_HTTP_NOT_FOUND = 404
_HTTP_TOO_MANY_REQUESTS = 429
# Free-tier quota is per model and models get retired, so these move on to the next model.
_FALLOVER_CODES = frozenset({_HTTP_NOT_FOUND, _HTTP_TOO_MANY_REQUESTS})

logger = logging.getLogger(__name__)


class _ModelUnavailable(Exception):
    """This model can't serve the request right now; try the next one."""

    def __init__(self, reason: str, *, rate_limited: bool = False) -> None:
        super().__init__(reason)
        self.rate_limited = rate_limited


class GeminiJudge:
    """One instance per assessment: `model` is updated to the model that answered."""

    name = "gemini"

    def __init__(
        self,
        *,
        api_key: str,
        models: Sequence[str],
        timeout_s: float,
        transcript_char_budget: int,
        video_fps: float,
        thinking_level: str,
        client: genai.Client | None = None,
    ) -> None:
        if not models:
            raise ValueError("at least one Gemini model is required")
        self._models = tuple(dict.fromkeys(models))
        self.model = self._models[0]
        self._transcript_budget = transcript_char_budget
        self._video_fps = video_fps
        self._thinking_level = types.ThinkingLevel(thinking_level.upper())
        self._client = client or genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                timeout=int(timeout_s * 1000),
                # Retries are handled here (backoff + model fallback); SDK retries would
                # multiply the per-model timeout.
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )

    def assess(self, request: JudgeRequest) -> VideoJudgeOutput:
        request.progress("Compressing video for upload (360p, 1 fps)…")
        upload_path = media.transcode_for_upload(request.video_path, request.workdir / "upload.mp4")
        transcript = (
            render_transcript(request.cues, self._transcript_budget) if request.cues else None
        )
        prompt = build_video_prompt(request.facts, transcript)

        request.progress("Uploading to Gemini…")
        uploaded = self._upload(upload_path)
        try:
            request.progress("Gemini is watching the class…")
            return self._generate(uploaded, prompt, request.progress)
        finally:
            self._delete_quietly(uploaded)

    def _upload(self, path: Path) -> types.File:
        try:
            uploaded = self._client.files.upload(
                file=str(path), config=types.UploadFileConfig(mime_type="video/mp4")
            )
            deadline = time.monotonic() + _MAX_PROCESSING_WAIT_S
            while uploaded.state == types.FileState.PROCESSING:
                if time.monotonic() > deadline:
                    raise ProviderError("Gemini took too long to process the video upload.")
                time.sleep(_POLL_INTERVAL_S)
                uploaded = self._client.files.get(name=uploaded.name or "")
        except errors.APIError as exc:
            raise self._translate(exc, "uploading the video") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"Network error uploading to Gemini: {type(exc).__name__}") from exc
        if uploaded.state != types.FileState.ACTIVE:
            raise ProviderError(f"Gemini could not process the video (state={uploaded.state}).")
        return uploaded

    def _generate(
        self, uploaded: types.File, prompt: str, progress: ProgressFn
    ) -> VideoJudgeOutput:
        failures: list[_ModelUnavailable] = []
        for model in self._models:
            if failures:
                progress(f"Falling back to {model}…")
            try:
                result = self._generate_with(model, uploaded, prompt, progress)
            except _ModelUnavailable as exc:
                logger.warning("Gemini model %s unavailable: %s", model, exc)
                failures.append(exc)
                continue
            self.model = model
            return result

        summary = "; ".join(f"{m}: {e}" for m, e in zip(self._models, failures, strict=True))
        if all(f.rate_limited for f in failures):
            raise ProviderRateLimited(
                "Gemini free-tier quota reached on every configured model. "
                "Wait a minute and retry, or switch to Groq."
            )
        raise ProviderError(f"No Gemini model could assess the class ({summary}).")

    def _generate_with(
        self, model: str, uploaded: types.File, prompt: str, progress: ProgressFn
    ) -> VideoJudgeOutput:
        config = types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            temperature=0,
            response_mime_type="application/json",
            response_schema=VideoJudgeOutput,
            media_resolution=types.MediaResolution.MEDIA_RESOLUTION_LOW,
            thinking_config=types.ThinkingConfig(thinking_level=self._thinking_level),
        )
        video = types.Part(
            file_data=types.FileData(file_uri=uploaded.uri, mime_type=uploaded.mime_type),
            video_metadata=types.VideoMetadata(fps=self._video_fps),
        )
        contents: list[types.Part | str] = [video, prompt]
        backoff = iter(_SERVER_ERROR_BACKOFF_S)
        last_error = "no attempt made"
        for _ in range(_MAX_ATTEMPTS_PER_MODEL):
            try:
                response = self._client.models.generate_content(
                    model=model, contents=contents, config=config
                )
                return VideoJudgeOutput.model_validate_json(response.text or "")
            except ValidationError as exc:
                last_error = f"invalid output ({exc.error_count()} errors)"
                contents = [
                    video,
                    prompt + f"\n\nYour previous answer was invalid: {exc.errors()[:3]}. Fix it.",
                ]
            except errors.ServerError as exc:
                last_error = f"{exc.code} {exc.status}"
                delay = next(backoff, None)
                if delay is None:
                    break
                progress(f"{model} is busy ({exc.code}); retrying in {delay}s…")
                time.sleep(delay)
            except httpx.TimeoutException as exc:
                # A slow model is effectively unavailable; retrying it would double the wait.
                raise _ModelUnavailable("timed out") from exc
            except httpx.HTTPError as exc:
                last_error = f"network error ({type(exc).__name__})"
                delay = next(backoff, None)
                if delay is None:
                    break
                progress(f"Network error talking to {model}; retrying in {delay}s…")
                time.sleep(delay)
            except errors.APIError as exc:
                if exc.code in _FALLOVER_CODES:
                    raise _ModelUnavailable(
                        f"{exc.code} {exc.status}",
                        rate_limited=exc.code == _HTTP_TOO_MANY_REQUESTS,
                    ) from exc
                raise self._translate(exc, "assessing the class") from exc
        raise _ModelUnavailable(last_error)

    def _delete_quietly(self, uploaded: types.File) -> None:
        # Files auto-expire after ~48h, but we delete immediately: recordings of children
        # should not linger on third-party storage. A failed delete must not mask the result.
        if not uploaded.name:
            return
        try:
            self._client.files.delete(name=uploaded.name)
        except errors.APIError as exc:
            logger.warning("Failed to delete Gemini file %s: %s", uploaded.name, exc.code)

    @staticmethod
    def _translate(exc: errors.APIError, action: str) -> ProviderError:
        if exc.code == _HTTP_TOO_MANY_REQUESTS:
            return ProviderRateLimited(
                "Gemini free-tier quota reached. Wait a minute and retry, or switch to Groq."
            )
        return ProviderError(f"Gemini error while {action}: {exc.code} {exc.message}")
