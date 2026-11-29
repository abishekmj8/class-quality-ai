"""Provider contract: anything that turns a recording + local facts into criterion scores."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from classq.schemas import LocalFacts, VideoJudgeOutput
from classq.transcript import Cue

ProgressFn = Callable[[str], None]


class ProviderError(RuntimeError):
    """An AI provider call failed; message is safe to show to the user."""


class ProviderRateLimited(ProviderError):
    """Free-tier quota hit; the user should retry later or switch provider."""


@dataclass(frozen=True, slots=True)
class JudgeRequest:
    video_path: Path
    facts: LocalFacts
    # Speaker-labelled cues from an uploaded VTT, if any.
    cues: Sequence[Cue] | None
    workdir: Path
    progress: ProgressFn


class VideoJudge(Protocol):
    name: str
    model: str

    def assess(self, request: JudgeRequest) -> VideoJudgeOutput: ...
