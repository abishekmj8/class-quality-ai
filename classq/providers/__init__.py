"""Judge factory: maps a provider name to a configured VideoJudge."""

from __future__ import annotations

from urllib.parse import urlparse

from pydantic import SecretStr

from classq.config import KEY_FIELDS, PROVIDER_LABELS, ProviderName, Settings
from classq.fetch import FetchError, assert_public_host
from classq.providers.base import ProviderError, VideoJudge

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
# Providers with large context windows get far more transcript than Groq's TPM allows.
LARGE_CONTEXT_TRANSCRIPT_FACTOR = 4


def build_judge(name: ProviderName, settings: Settings) -> VideoJudge:
    key = _api_key(name, settings)
    # Imports are local so a missing optional SDK only breaks the provider that needs it.
    if name == "gemini":
        from classq.providers.gemini_judge import GeminiJudge

        return GeminiJudge(
            api_key=key,
            models=[settings.gemini_model, *settings.gemini_fallback_models],
            timeout_s=settings.gemini_timeout_s,
            video_fps=settings.gemini_video_fps,
            thinking_level=settings.gemini_thinking_level,
            transcript_char_budget=settings.transcript_char_budget
            * LARGE_CONTEXT_TRANSCRIPT_FACTOR,
        )

    from classq.providers.frames_judge import FramesJudge

    if name == "anthropic":
        from classq.providers.anthropic_backend import AnthropicBackend

        return FramesJudge(
            name=name,
            backend=AnthropicBackend(
                api_key=key, timeout_s=settings.request_timeout_s, effort=settings.anthropic_effort
            ),
            judge_model=settings.anthropic_model,
            vision_model=settings.anthropic_model,
            frames=settings.frame_samples,
            images_per_request=settings.frames_per_request,
            transcript_char_budget=settings.transcript_char_budget
            * LARGE_CONTEXT_TRANSCRIPT_FACTOR,
        )

    from classq.providers.openai_compat import OpenAICompatBackend

    if name == "groq":
        backend = OpenAICompatBackend(
            label="Groq",
            api_key=key,
            base_url=GROQ_BASE_URL,
            timeout_s=settings.request_timeout_s,
            asr_model=settings.groq_asr_model,
            json_mode=True,
            temperature=0,
        )
        return FramesJudge(
            name=name,
            backend=backend,
            judge_model=settings.groq_judge_model,
            vision_model=settings.groq_vision_model,
            frames=settings.frame_samples,
            images_per_request=settings.frames_per_request,
            transcript_char_budget=settings.transcript_char_budget,
        )
    if name == "openai":
        backend = OpenAICompatBackend(
            label="OpenAI",
            api_key=key,
            base_url=None,
            timeout_s=settings.request_timeout_s,
            asr_model=settings.openai_asr_model,
            json_mode=True,
            temperature=None,
        )
        return FramesJudge(
            name=name,
            backend=backend,
            judge_model=settings.openai_model,
            vision_model=settings.openai_model,
            frames=settings.frame_samples,
            images_per_request=settings.frames_per_request,
            transcript_char_budget=settings.transcript_char_budget
            * LARGE_CONTEXT_TRANSCRIPT_FACTOR,
        )
    if name == "custom":
        base_url = validate_custom_base_url(
            settings.custom_base_url, allow_private=settings.allow_private_endpoints
        )
        if not settings.custom_model:
            raise ProviderError("Set a model name for the custom endpoint.")
        backend = OpenAICompatBackend(
            label="Custom endpoint",
            api_key=key,
            base_url=base_url,
            timeout_s=settings.request_timeout_s,
            asr_model=settings.custom_asr_model,
            json_mode=settings.custom_json_mode,
            temperature=None,
        )
        return FramesJudge(
            name=name,
            backend=backend,
            judge_model=settings.custom_model,
            vision_model=settings.custom_model,
            frames=settings.frame_samples,
            images_per_request=settings.frames_per_request,
            # Unknown context window: stay conservative.
            transcript_char_budget=settings.transcript_char_budget,
        )
    raise ProviderError(f"Unknown provider: {name}")


def validate_custom_base_url(url: str | None, *, allow_private: bool) -> str:
    """Reject endpoints that would leak the key in clear text or reach the host's LAN."""
    if not url:
        raise ProviderError("Set a base URL for the custom endpoint.")
    if allow_private:
        return url
    if urlparse(url).scheme != "https":
        raise ProviderError("The custom endpoint must use https://.")
    try:
        assert_public_host(url)
    except FetchError as exc:
        raise ProviderError(f"Custom endpoint rejected: {exc}") from exc
    return url


def _api_key(name: ProviderName, settings: Settings) -> str:
    field = KEY_FIELDS.get(name)
    if field is None:
        raise ProviderError(f"Unknown provider: {name}")
    key: SecretStr | None = getattr(settings, field)
    if key is None:
        raise ProviderError(f"No API key configured for {PROVIDER_LABELS[name]}.")
    return key.get_secret_value()
