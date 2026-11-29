"""Retry/fallback behaviour of the Gemini judge, using a fake client (no network)."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest
from google.genai import errors, types

from classq.providers import gemini_judge
from classq.providers.base import ProviderError, ProviderRateLimited
from classq.providers.gemini_judge import GeminiJudge
from classq.schemas import VideoJudgeOutput
from tests.conftest import JudgeFactory


def _api_error(cls: type[errors.APIError], code: int) -> errors.APIError:
    return cls(code, {"error": {"code": code, "message": "x", "status": "S"}})


@dataclass
class _Response:
    text: str


@dataclass
class _FakeModels:
    # Each entry is either an exception to raise or a response text to return.
    script: dict[str, list[Exception | str]]
    calls: list[str] = field(default_factory=list)

    def generate_content(self, *, model: str, contents: object, config: object) -> _Response:
        self.calls.append(model)
        outcome = self.script[model].pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return _Response(outcome)


@dataclass
class _FakeClient:
    models: _FakeModels


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gemini_judge.time, "sleep", lambda _: None)


def _judge(script: dict[str, list[Exception | str]]) -> tuple[GeminiJudge, _FakeModels]:
    fake = _FakeModels(script)
    judge = GeminiJudge(
        api_key="unused",
        models=list(script),
        timeout_s=1,
        transcript_char_budget=1000,
        video_fps=0.2,
        thinking_level="low",
        client=_FakeClient(fake),  # type: ignore[arg-type]
    )
    return judge, fake


def _generate(judge: GeminiJudge) -> VideoJudgeOutput:
    messages: list[str] = []
    uploaded = types.File(name="files/x", uri="https://example/files/x", mime_type="video/mp4")
    return judge._generate(uploaded, "prompt", messages.append)


def test_retries_server_error_then_succeeds(judge_output: JudgeFactory) -> None:
    ok = judge_output().model_dump_json()
    judge, fake = _judge({"primary": [_api_error(errors.ServerError, 503), ok]})
    assert _generate(judge).summary == "summary"
    assert fake.calls == ["primary", "primary"]
    assert judge.model == "primary"


def test_falls_back_after_persistent_503(judge_output: JudgeFactory) -> None:
    busy = [_api_error(errors.ServerError, 503) for _ in range(3)]
    ok = judge_output().model_dump_json()
    judge, fake = _judge({"primary": busy, "backup": [ok]})
    _generate(judge)
    assert fake.calls == ["primary"] * 3 + ["backup"]
    assert judge.model == "backup"


def test_retired_model_falls_over_immediately(judge_output: JudgeFactory) -> None:
    ok = judge_output().model_dump_json()
    judge, fake = _judge({"retired": [_api_error(errors.ClientError, 404)], "backup": [ok]})
    _generate(judge)
    assert fake.calls == ["retired", "backup"]


def test_all_rate_limited_raises_rate_limited() -> None:
    judge, _ = _judge(
        {
            "a": [_api_error(errors.ClientError, 429)],
            "b": [_api_error(errors.ClientError, 429)],
        }
    )
    with pytest.raises(ProviderRateLimited):
        _generate(judge)


def test_invalid_output_is_retried_with_feedback(judge_output: JudgeFactory) -> None:
    ok = judge_output().model_dump_json()
    judge, fake = _judge({"primary": ['{"summary": "incomplete"}', ok]})
    _generate(judge)
    assert fake.calls == ["primary", "primary"]


def test_bad_request_is_not_retried() -> None:
    judge, fake = _judge({"primary": [_api_error(errors.ClientError, 400)], "b": []})
    with pytest.raises(ProviderError, match="400"):
        _generate(judge)
    assert fake.calls == ["primary"]


def test_timeout_falls_over_to_next_model(judge_output: JudgeFactory) -> None:
    import httpx

    ok = judge_output().model_dump_json()
    judge, fake = _judge({"slow": [httpx.ReadTimeout("timed out")], "backup": [ok]})
    _generate(judge)
    assert fake.calls == ["slow", "backup"]
    assert judge.model == "backup"


def test_all_models_timing_out_raises_provider_error() -> None:
    import httpx

    judge, _ = _judge({"a": [httpx.ReadTimeout("t")], "b": [httpx.ReadTimeout("t")]})
    with pytest.raises(ProviderError, match="timed out"):
        _generate(judge)
