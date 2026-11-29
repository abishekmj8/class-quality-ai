"""ChatBackend for Anthropic's Claude (native SDK, structured outputs).

Claude has no speech-to-text, so this provider needs the Zoom .vtt transcript.
"""

from __future__ import annotations

import base64
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any, Literal

import anthropic
from pydantic import ValidationError

from classq.providers.base import ProviderError, ProviderRateLimited
from classq.providers.frames_judge import (
    AsrSegment,
    ImagePart,
    InvalidModelOutput,
    Part,
    T,
)

MAX_ATTEMPTS = 2
# Non-streaming requests stay well under SDK HTTP timeouts at this size; the judge's
# JSON is a few thousand tokens, the rest is headroom for adaptive thinking.
MAX_TOKENS = 16_000
# Server-side fallback: if a safety classifier declines, the API re-runs the request
# on a suitable fallback model inside the same call.
FALLBACK_BETA = "server-side-fallback-2026-07-01"

Effort = Literal["low", "medium", "high", "xhigh", "max"]


class AnthropicBackend:
    label = "Anthropic"
    can_transcribe = False

    def __init__(
        self,
        *,
        api_key: str,
        timeout_s: float,
        effort: Effort,
        client: anthropic.Anthropic | None = None,
    ) -> None:
        self._effort = effort
        self._client = client or anthropic.Anthropic(
            api_key=api_key, timeout=timeout_s, max_retries=2
        )

    def transcribe(self, audio: bytes, filename: str) -> list[AsrSegment]:
        raise ProviderError("Claude has no speech-to-text; upload the Zoom .vtt transcript.")

    def structured(
        self, *, model: str, system: str | None, parts: Sequence[Part], output: type[T]
    ) -> T:
        messages: list[dict[str, Any]] = [{"role": "user", "content": _content(parts)}]
        options: dict[str, Any] = {"system": system} if system else {}

        last_error: ValidationError | None = None
        for _ in range(MAX_ATTEMPTS):
            try:
                with self._translate_errors():
                    response = self._client.beta.messages.parse(
                        model=model,
                        max_tokens=MAX_TOKENS,
                        messages=messages,  # type: ignore[arg-type]
                        output_format=output,
                        output_config={"effort": self._effort},
                        betas=[FALLBACK_BETA],
                        fallbacks="default",
                        **options,
                    )
            except ValidationError as exc:
                # The schema constrains structure; this catches our own validators
                # (e.g. every criterion exactly once). Retry with the errors spelled out.
                last_error = exc
                messages = [
                    {
                        "role": "user",
                        "content": [
                            *messages[0]["content"],
                            {
                                "type": "text",
                                "text": f"A previous answer was invalid: {_brief(exc)}. "
                                "Fix these problems.",
                            },
                        ],
                    }
                ]
                continue
            if response.stop_reason == "refusal":
                raise ProviderError("Claude declined to assess this recording.")
            if response.stop_reason == "max_tokens":
                raise ProviderError("Claude's answer was cut off (max_tokens); please retry.")
            if response.parsed_output is not None:
                return response.parsed_output
        raise InvalidModelOutput(
            f"Claude did not return a valid result "
            f"({last_error.error_count() if last_error else 0} validation errors)."
        )

    @contextmanager
    def _translate_errors(self) -> Iterator[None]:
        try:
            yield
        except anthropic.RateLimitError as exc:
            raise ProviderRateLimited(
                "Anthropic rate limit reached. Wait a minute and retry, or switch provider."
            ) from exc
        except anthropic.AuthenticationError as exc:
            raise ProviderError("Anthropic rejected the API key.") from exc
        except anthropic.PermissionDeniedError as exc:
            raise ProviderError("This Anthropic API key lacks access to the model.") from exc
        except anthropic.NotFoundError as exc:
            raise ProviderError("Anthropic: model not found.") from exc
        except anthropic.APIStatusError as exc:
            raise ProviderError(f"Anthropic error {exc.status_code}: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:  # includes timeouts
            raise ProviderError(f"Could not reach Anthropic ({type(exc).__name__}).") from exc


def _brief(exc: ValidationError) -> list[dict[str, object]]:
    return [{"loc": e["loc"], "msg": e["msg"]} for e in exc.errors()[:3]]


def _content(parts: Sequence[Part]) -> list[dict[str, Any]]:
    content: list[dict[str, Any]] = []
    for p in parts:
        if isinstance(p, ImagePart):
            content.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/jpeg",
                        "data": base64.standard_b64encode(p.jpeg).decode("ascii"),
                    },
                }
            )
        else:
            content.append({"type": "text", "text": p.text})
    return content
