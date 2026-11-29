"""Backends and the frames judge, driven by fake SDK clients (no network)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx
import openai
import pytest
from pydantic import BaseModel

from classq.providers import validate_custom_base_url
from classq.providers.anthropic_backend import AnthropicBackend
from classq.providers.base import JudgeRequest, ProviderError, ProviderRateLimited
from classq.providers.frames_judge import (
    FramesJudge,
    ImagePart,
    InvalidModelOutput,
    TextPart,
    extract_json,
)
from classq.providers.openai_compat import OpenAICompatBackend
from classq.schemas import LocalFacts


class Answer(BaseModel):
    value: int


# --- OpenAI-compatible -------------------------------------------------------------------


class FakeCompletions:
    def __init__(self, replies: list[str | Exception]) -> None:
        self.replies = replies
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply))])


def _openai(
    replies: list[str | Exception], **options: Any
) -> tuple[OpenAICompatBackend, FakeCompletions]:
    completions = FakeCompletions(replies)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    backend = OpenAICompatBackend(
        label="Test",
        api_key="k",
        base_url=None,
        timeout_s=1,
        asr_model=options.get("asr_model"),
        json_mode=options.get("json_mode", True),
        temperature=options.get("temperature"),
        client=client,  # type: ignore[arg-type]
    )
    return backend, completions


def _status_error(cls: type[openai.APIStatusError], status: int) -> openai.APIStatusError:
    response = httpx.Response(status, request=httpx.Request("POST", "https://x"))
    return cls("boom", response=response, body=None)


def test_openai_parses_fenced_json_and_omits_temperature() -> None:
    backend, completions = _openai(['```json\n{"value": 3}\n```'])
    assert (
        backend.structured(model="m", system="s", parts=[TextPart("q")], output=Answer).value == 3
    )
    call = completions.calls[0]
    assert "temperature" not in call
    assert call["response_format"] == {"type": "json_object"}
    assert call["messages"][1]["content"] == "q"  # text-only prompt sent as a plain string


def test_openai_sends_images_as_data_urls() -> None:
    backend, completions = _openai(['{"value": 1}'], json_mode=False, temperature=0)
    backend.structured(
        model="m", system=None, parts=[TextPart("look"), ImagePart(b"jpeg")], output=Answer
    )
    call = completions.calls[0]
    assert "response_format" not in call and call["temperature"] == 0
    content = call["messages"][0]["content"]
    assert content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_openai_retries_invalid_output_with_feedback() -> None:
    backend, completions = _openai(['{"value": "x"}', '{"value": 2}'])
    assert (
        backend.structured(model="m", system=None, parts=[TextPart("q")], output=Answer).value == 2
    )
    assert "Invalid" in completions.calls[1]["messages"][-1]["content"]


def test_openai_gives_up_after_repeated_invalid_output() -> None:
    backend, _ = _openai(["nope", "still nope"])
    with pytest.raises(InvalidModelOutput):
        backend.structured(model="m", system=None, parts=[TextPart("q")], output=Answer)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (_status_error(openai.RateLimitError, 429), ProviderRateLimited),
        (_status_error(openai.AuthenticationError, 401), ProviderError),
        (openai.APIConnectionError(request=httpx.Request("POST", "https://x")), ProviderError),
    ],
)
def test_openai_errors_are_translated(error: Exception, expected: type[Exception]) -> None:
    backend, _ = _openai([error])
    with pytest.raises(expected):
        backend.structured(model="m", system=None, parts=[TextPart("q")], output=Answer)


def test_extract_json_handles_prose() -> None:
    assert extract_json('Sure! {"value": 1} Hope that helps.') == '{"value": 1}'


# --- Anthropic ---------------------------------------------------------------------------


class FakeAnthropicMessages:
    def __init__(self, replies: list[Any]) -> None:
        self.replies = replies
        self.calls: list[dict[str, Any]] = []

    def parse(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def _claude(replies: list[Any]) -> tuple[AnthropicBackend, FakeAnthropicMessages]:
    messages = FakeAnthropicMessages(replies)
    client = SimpleNamespace(beta=SimpleNamespace(messages=messages))
    backend = AnthropicBackend(api_key="k", timeout_s=1, effort="medium", client=client)  # type: ignore[arg-type]
    return backend, messages


def _parsed(value: BaseModel | None, stop_reason: str = "end_turn") -> Any:
    return SimpleNamespace(parsed_output=value, stop_reason=stop_reason)


def test_claude_uses_structured_output_without_sampling_params() -> None:
    backend, messages = _claude([_parsed(Answer(value=7))])
    result = backend.structured(
        model="claude-opus-5-5", system="sys", parts=[TextPart("q"), ImagePart(b"j")], output=Answer
    )
    assert result.value == 7
    call = messages.calls[0]
    assert call["output_format"] is Answer
    assert call["system"] == "sys"
    assert call["output_config"] == {"effort": "medium"}
    assert "temperature" not in call
    assert call["messages"][0]["content"][1]["source"]["media_type"] == "image/jpeg"


def test_claude_retries_when_our_validators_reject() -> None:
    try:
        Answer.model_validate({"value": "x"})
    except Exception as exc:
        validation_error = exc
    backend, messages = _claude([validation_error, _parsed(Answer(value=1))])
    assert (
        backend.structured(model="m", system=None, parts=[TextPart("q")], output=Answer).value == 1
    )
    assert "invalid" in messages.calls[1]["messages"][0]["content"][-1]["text"]


def test_claude_refusal_is_a_provider_error() -> None:
    backend, _ = _claude([_parsed(None, stop_reason="refusal")])
    with pytest.raises(ProviderError, match="declined"):
        backend.structured(model="m", system=None, parts=[TextPart("q")], output=Answer)


def test_claude_rate_limit_is_translated() -> None:
    response = httpx.Response(429, request=httpx.Request("POST", "https://x"))
    backend, _ = _claude([anthropic.RateLimitError("slow down", response=response, body=None)])
    with pytest.raises(ProviderRateLimited):
        backend.structured(model="m", system=None, parts=[TextPart("q")], output=Answer)


# --- frames judge + custom endpoint guard ------------------------------------------------


def test_frames_judge_without_asr_requires_vtt(tmp_path: Path) -> None:
    backend, _ = _claude([])
    judge = FramesJudge(
        name="anthropic",
        backend=backend,
        judge_model="m",
        vision_model="m",
        frames=2,
        images_per_request=2,
        transcript_char_budget=1000,
    )
    request = JudgeRequest(
        video_path=tmp_path / "c.mp4",
        facts=LocalFacts(duration_sec=60, class_start_sec=0, silences=[], transcript=None),
        cues=None,
        workdir=tmp_path,
        progress=lambda _: None,
    )
    with pytest.raises(ProviderError, match=r"\.vtt"):
        judge.assess(request)


@pytest.mark.parametrize(
    "url", ["http://api.example.com/v1", "https://127.0.0.1/v1", "https://localhost/v1", ""]
)
def test_custom_endpoint_rejects_insecure_or_private(url: str) -> None:
    with pytest.raises(ProviderError):
        validate_custom_base_url(url, allow_private=False)


def test_custom_endpoint_private_allowed_when_enabled() -> None:
    assert validate_custom_base_url("http://localhost:11434/v1", allow_private=True)
