"""Typed, validated settings. The only place that reads the environment."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ProviderName = Literal["gemini", "groq"]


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
    groq_frames: int = Field(default=10, ge=2, le=30)
    groq_images_per_request: int = Field(default=5, ge=1, le=10)

    request_timeout_s: float = Field(default=600, gt=0)
    transcript_char_budget: int = Field(default=24_000, ge=2_000)

    # Silence detection: gaps this long with audio below the noise floor count as dead air.
    silence_min_sec: float = Field(default=20, gt=0)
    silence_noise_db: float = -35

    max_upload_mb: int = Field(default=1024, gt=0)
    # When set, the UI asks for this code before spending API quota.
    access_code: SecretStr | None = None

    def available_providers(self) -> list[ProviderName]:
        providers: list[ProviderName] = []
        if self.gemini_api_key:
            providers.append("gemini")
        if self.groq_api_key:
            providers.append("groq")
        return providers


def with_user_keys(
    settings: Settings, *, gemini_api_key: str, groq_api_key: str, allow_server_keys: bool
) -> Settings:
    """Overlay keys a visitor typed into the UI on top of the server configuration.

    A visitor's own key always wins for its provider. Server keys are kept only when
    `allow_server_keys` is true (no access code, or the code was entered), so a visitor
    who bypasses the access code with their own key can never spend the owner's quota.
    """

    def pick(user_key: str, server_key: SecretStr | None) -> SecretStr | None:
        if stripped := user_key.strip():
            return SecretStr(stripped)
        return server_key if allow_server_keys else None

    return settings.model_copy(
        update={
            "gemini_api_key": pick(gemini_api_key, settings.gemini_api_key),
            "groq_api_key": pick(groq_api_key, settings.groq_api_key),
        }
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
