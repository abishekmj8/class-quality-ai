"""ChatBackend for OpenAI-compatible APIs: OpenAI itself, Groq, and custom endpoints."""

from __future__ import annotations

import base64
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import openai
from pydantic import ValidationError

from classq.providers.base import ProviderError, ProviderRateLimited
from classq.providers.frames_judge import (
    AsrSegment,
    ImagePart,
    InvalidModelOutput,
    Part,
    T,
    extract_json,
)

MAX_ATTEMPTS = 2


class OpenAICompatBackend:
    def __init__(
        self,
        *,
        label: str,
        api_key: str,
        base_url: str | None,
        timeout_s: float,
        asr_model: str | None,
        json_mode: bool,
        temperature: float | None,
        client: openai.OpenAI | None = None,
    ) -> None:
        self.label = label
        self.can_transcribe = bool(asr_model)
        self._asr_model = asr_model
        # JSON mode and temperature are opt-in: some endpoints reject response_format,
        # and OpenAI's reasoning models reject any non-default temperature.
        self._json_mode = json_mode
        self._temperature = temperature
        self._client = client or openai.OpenAI(
            api_key=api_key, base_url=base_url, timeout=timeout_s, max_retries=1
        )

    def transcribe(self, audio: bytes, filename: str) -> list[AsrSegment]:
        if not self._asr_model:
            raise ProviderError(f"{self.label} has no speech-to-text model configured.")
        with self._translate_errors():
            result = self._client.audio.transcriptions.create(
                file=(filename, audio),
                model=self._asr_model,
                response_format="verbose_json",
                temperature=0,
            )
        raw_segments = result.model_dump().get("segments") or []
        try:
            return [AsrSegment.model_validate(s) for s in raw_segments]
        except ValidationError as exc:
            raise ProviderError(f"Unexpected transcription format from {self.label}.") from exc

    def structured(
        self, *, model: str, system: str | None, parts: Sequence[Part], output: type[T]
    ) -> T:
        messages: list[dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": _user_content(parts)})
        options: dict[str, Any] = {}
        if self._json_mode:
            options["response_format"] = {"type": "json_object"}
        if self._temperature is not None:
            options["temperature"] = self._temperature

        last_error: ValidationError | None = None
        for _ in range(MAX_ATTEMPTS):
            with self._translate_errors():
                response = self._client.chat.completions.create(
                    model=model, messages=messages, **options
                )
            raw = response.choices[0].message.content or ""
            try:
                return output.model_validate_json(extract_json(raw))
            except ValidationError as exc:
                last_error = exc
                messages = [
                    *messages,
                    {"role": "assistant", "content": raw},
                    {
                        "role": "user",
                        "content": f"Invalid: {_brief(exc)}. Return corrected JSON only.",
                    },
                ]
        raise InvalidModelOutput(
            f"{self.label} did not return a valid result "
            f"({last_error.error_count() if last_error else 0} validation errors)."
        )

    @contextmanager
    def _translate_errors(self) -> Iterator[None]:
        try:
            yield
        except openai.RateLimitError as exc:
            raise ProviderRateLimited(
                f"{self.label} rate limit or quota reached. Wait a minute and retry, "
                "or switch provider."
            ) from exc
        except openai.AuthenticationError as exc:
            raise ProviderError(f"{self.label} rejected the API key.") from exc
        except openai.NotFoundError as exc:
            raise ProviderError(f"{self.label}: model or endpoint not found.") from exc
        except openai.APIStatusError as exc:
            raise ProviderError(f"{self.label} error {exc.status_code}: {exc.message}") from exc
        except openai.APIConnectionError as exc:  # includes timeouts
            raise ProviderError(f"Could not reach {self.label} ({type(exc).__name__}).") from exc


def _user_content(parts: Sequence[Part]) -> str | list[dict[str, Any]]:
    # Text-only prompts go as a plain string: many text models behind compatible
    # endpoints reject the multi-part content form.
    if not any(isinstance(p, ImagePart) for p in parts):
        return "\n\n".join(p.text for p in parts if not isinstance(p, ImagePart))
    content: list[dict[str, Any]] = []
    for p in parts:
        if isinstance(p, ImagePart):
            encoded = base64.b64encode(p.jpeg).decode("ascii")
            content.append(
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{encoded}"}}
            )
        else:
            content.append({"type": "text", "text": p.text})
    return content


def _brief(exc: ValidationError) -> list[dict[str, object]]:
    return [{"loc": e["loc"], "msg": e["msg"]} for e in exc.errors()[:3]]
