"""Judge factory: maps a provider name to a configured VideoJudge."""

from __future__ import annotations

from classq.config import ProviderName, Settings
from classq.providers.base import ProviderError, VideoJudge


def build_judge(name: ProviderName, settings: Settings) -> VideoJudge:
    # Imports are local so a missing optional SDK only breaks the provider that needs it.
    if name == "gemini":
        if settings.gemini_api_key is None:
            raise ProviderError("GEMINI_API_KEY is not configured.")
        from classq.providers.gemini_judge import GeminiJudge

        return GeminiJudge(
            api_key=settings.gemini_api_key.get_secret_value(),
            models=[settings.gemini_model, *settings.gemini_fallback_models],
            timeout_s=settings.gemini_timeout_s,
            video_fps=settings.gemini_video_fps,
            thinking_level=settings.gemini_thinking_level,
            # Gemini's context is large; give it far more transcript than Groq's TPM allows.
            transcript_char_budget=settings.transcript_char_budget * 4,
        )
    if name == "groq":
        if settings.groq_api_key is None:
            raise ProviderError("GROQ_API_KEY is not configured.")
        from classq.providers.groq_judge import GroqJudge

        return GroqJudge(
            api_key=settings.groq_api_key.get_secret_value(),
            asr_model=settings.groq_asr_model,
            vision_model=settings.groq_vision_model,
            judge_model=settings.groq_judge_model,
            frames=settings.groq_frames,
            images_per_request=settings.groq_images_per_request,
            timeout_s=settings.request_timeout_s,
            transcript_char_budget=settings.transcript_char_budget,
        )
    raise ProviderError(f"Unknown provider: {name}")
