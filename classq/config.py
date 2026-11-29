"""Typed, validated settings. The only place that reads the environment."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ProviderName = Literal["gemini", "groq", "openai", "anthropic", "custom"]
PROVIDER_LABELS: dict[ProviderName, str] = {
    "gemini": "Gemini",
    "groq": "Groq",
    "openai": "OpenAI",
    "anthropic": "Anthropic Claude",
    "custom": "Custom (OpenAI-compatible)",
}
# Settings field holding each provider's API key.
KEY_FIELDS: dict[ProviderName, str] = {
    "gemini": "gemini_api_key",
    "groq": "groq_api_key",
    "openai": "openai_api_key",
    "anthropic": "anthropic_api_key",
    "custom": "custom_api_key",
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    default_provider: ProviderName = "gemini"

    gemini_api_key: SecretStr | None = None
    # Measured 2026-11-29 on a free key: 3.5-flash assesses a 36-min class in ~18s;
    # 3.8-flash did not answer even a one-word prompt within 5 min. 2.5-* is closed to
    # new API users. List ids with client.models.list().
    gemini_model: str = "gemini-3.5-flash"
    # Tried in order when the primary is overloaded (503), out of quota (429), retired
    # (404) or times out.
    gemini_fallback_models: list[str] = Field(
        default_factory=lambda: ["gemini-flash-latest", "gemini-3.8-flash"]
    )
    # Frames per second Gemini samples. 0.2 (1 frame / 5 s) halves input tokens vs 1 fps
    # (245k -> 116k for 36 min) while still catching background, face and camera-off.
    gemini_video_fps: float = Field(default=0.2, gt=0, le=1)
    gemini_thinking_level: Literal["minimal", "low", "medium", "high"] = "low"
    # Per-model call timeout; a model that hasn't answered by then is skipped.
    gemini_timeout_s: float = Field(default=180, gt=0)

    groq_api_key: SecretStr | None = None
    # Verify ids/limits at console.groq.com; free-tier TPM caps drive transcript_char_budget.
    groq_asr_model: str = "whisper-large-v3-turbo"
    groq_vision_model: str = "meta-llama/llama-4-scout-17b-16e-instruct"
    groq_judge_model: str = "meta-llama/llama-4-scout-17b-16e-instruct"

    openai_api_key: SecretStr | None = None
    # Verify current ids at platform.openai.com/docs/models. Reasoning models (gpt-5*)
    # reject a custom temperature, so none is sent.
    openai_model: str = "gpt-5-mini"
    openai_asr_model: str = "whisper-1"

    anthropic_api_key: SecretStr | None = None
    # Claude has no speech-to-text: this provider needs the Zoom .vtt.
    anthropic_model: str = "claude-opus-5-5"
    anthropic_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"

    # Any OpenAI-compatible endpoint (Together, Mistral, OpenRouter, local Ollama...).
    custom_base_url: str | None = None
    custom_api_key: SecretStr | None = None
    custom_model: str | None = None
    custom_asr_model: str | None = None
    custom_json_mode: bool = False
    # Off on a hosted deployment: a visitor-supplied base URL must not reach the host's
    # private network (cloud metadata, localhost). Enable locally for Ollama.
    allow_private_endpoints: bool = False

    # Frame sampling for providers without native video.
    frame_samples: int = Field(default=10, ge=2, le=30)
    frames_per_request: int = Field(default=5, ge=1, le=10)

    request_timeout_s: float = Field(default=600, gt=0)
    transcript_char_budget: int = Field(default=24_000, ge=2_000)

    # Silence detection: gaps this long with audio below the noise floor count as dead air.
    silence_min_sec: float = Field(default=20, gt=0)
    silence_noise_db: float = -35

    max_upload_mb: int = Field(default=1024, gt=0)
    # When set, the UI asks for this code before spending API quota.
    access_code: SecretStr | None = None

    def available_providers(self) -> list[ProviderName]:
        providers: list[ProviderName] = [
            name for name, field in KEY_FIELDS.items() if getattr(self, field) is not None
        ]
        if "custom" in providers and not (self.custom_base_url and self.custom_model):
            providers.remove("custom")
        return providers


class UserOverrides(BaseModel):
    """Provider settings a visitor typed into the UI (blank strings mean "not given")."""

    model_config = ConfigDict(frozen=True)

    api_keys: dict[ProviderName, str] = Field(default_factory=dict)
    custom_base_url: str = ""
    custom_model: str = ""

    def key_for(self, provider: ProviderName) -> str:
        return self.api_keys.get(provider, "").strip()

    @property
    def providers_with_keys(self) -> list[ProviderName]:
        return [name for name in KEY_FIELDS if self.key_for(name)]


def with_user_keys(
    settings: Settings, overrides: UserOverrides, *, allow_server_keys: bool
) -> Settings:
    """Overlay what a visitor typed into the UI on top of the server configuration.

    A visitor's own key always wins for its provider. Server keys are kept only when
    `allow_server_keys` is true (no access code, or the code was entered), so a visitor
    who bypasses the access code with their own key can never spend the owner's quota.
    A server key is also never paired with a visitor-supplied base URL, which would
    send the owner's key to an arbitrary host.
    """
    custom_url = overrides.custom_base_url.strip()
    update: dict[str, object] = {}
    for name, field in KEY_FIELDS.items():
        server_key: SecretStr | None = getattr(settings, field)
        keep_server = allow_server_keys and not (name == "custom" and custom_url)
        user_key = overrides.key_for(name)
        update[field] = SecretStr(user_key) if user_key else (server_key if keep_server else None)
    if custom_url:
        update["custom_base_url"] = custom_url
    if custom_model := overrides.custom_model.strip():
        update["custom_model"] = custom_model
    return settings.model_copy(update=update)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
