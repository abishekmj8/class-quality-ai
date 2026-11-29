"""Locating labelled sample recordings on disk (used by the evaluation script)."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from classq.schemas import QualityLabel

VIDEO_SUFFIXES = frozenset({".mp4", ".mkv", ".mov", ".webm"})

# Dataset folder → expected app label. "weak" and "quality issue" are both below Average.
FOLDER_LABELS: dict[str, QualityLabel] = {
    "excellent": QualityLabel.EXCELLENT,
    "good": QualityLabel.GOOD,
    "average": QualityLabel.AVERAGE,
    "weak": QualityLabel.POOR,
    "quality issue": QualityLabel.POOR,
}

# Tokens that appear in most file names and carry no identity.
_GENERIC_TOKENS = frozenset({"part", "transcript", "mp4", "vtt", "1"})
_TOKEN_RE = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True, slots=True)
class Sample:
    video: Path
    transcript: Path | None
    folder: str
    expected: QualityLabel | None


def _tokens(name: str) -> set[str]:
    return set(_TOKEN_RE.findall(name.lower())) - _GENERIC_TOKENS


def match_transcript(video: Path, candidates: Iterable[Path]) -> Path | None:
    """Pick the VTT sharing the most name tokens (batch code, level, language)."""
    video_tokens = _tokens(video.stem)
    best: tuple[int, Path] | None = None
    for candidate in candidates:
        overlap = len(video_tokens & _tokens(candidate.stem))
        if overlap and (best is None or overlap > best[0]):
            best = (overlap, candidate)
    return best[1] if best else None


def discover_samples(root: Path) -> list[Sample]:
    samples: list[Sample] = []
    for folder in sorted(p for p in root.iterdir() if p.is_dir()):
        vtts = sorted(folder.glob("*.vtt"))
        for video in sorted(p for p in folder.iterdir() if p.suffix.lower() in VIDEO_SUFFIXES):
            samples.append(
                Sample(
                    video=video,
                    transcript=match_transcript(video, vtts),
                    folder=folder.name,
                    expected=FOLDER_LABELS.get(folder.name.lower()),
                )
            )
    return samples
