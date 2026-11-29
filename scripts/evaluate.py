"""Run the assessor over the labelled sample set and report agreement.

Usage:
    python -m scripts.evaluate "D:/class recordings" --provider gemini [--no-vtt] [--delay 30]

Results are cached per recording in --out (gitignored: they contain quotes/names).
"""

from __future__ import annotations

import argparse
import logging
import sys
import tempfile
import time
from pathlib import Path
from typing import get_args

from classq.config import ProviderName, get_settings
from classq.dataset import Sample, discover_samples
from classq.pipeline import assess_recording, default_audio_analyser
from classq.providers import build_judge
from classq.providers.base import ProviderError, ProviderRateLimited
from classq.schemas import LABEL_ORDER, Assessment

logger = logging.getLogger("evaluate")


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="dataset root with label subfolders")
    parser.add_argument("--provider", choices=list(get_args(ProviderName)), default=None)
    parser.add_argument(
        "--no-vtt", action="store_true", help="ignore transcripts (test-like input)"
    )
    parser.add_argument("--out", type=Path, default=Path("eval_results"))
    parser.add_argument("--only", default="", help="substring filter on video file name")
    parser.add_argument("--delay", type=float, default=20, help="seconds between calls (free tier)")
    parser.add_argument("--force", action="store_true", help="ignore cached results")
    parser.add_argument(
        "--rescore", action="store_true", help="re-apply scoring to cached judge output only"
    )
    return parser.parse_args(argv)


def _cache_path(out: Path, sample: Sample, provider: str, no_vtt: bool) -> Path:
    suffix = "novtt" if no_vtt else "vtt"
    return out / provider / suffix / f"{sample.folder}__{sample.video.stem}.json"


def _assess(sample: Sample, provider: str, no_vtt: bool) -> Assessment:
    settings = get_settings()
    judge = build_judge(provider, settings)  # type: ignore[arg-type]
    vtt = (
        None
        if no_vtt or sample.transcript is None
        else sample.transcript.read_text(encoding="utf-8", errors="replace")
    )
    with tempfile.TemporaryDirectory(prefix="classq-eval-") as tmp:
        return assess_recording(
            video_path=sample.video,
            vtt_text=vtt,
            judge=judge,
            workdir=Path(tmp),
            analyse_audio=default_audio_analyser(settings),
            progress=lambda msg: logger.info("  %s", msg),
        )


def _rescored(cached: Assessment) -> Assessment:
    """Apply the current scoring rules to a cached judge output (cheap threshold tuning)."""
    from classq.scoring import score_assessment

    result = score_assessment(cached.judge)
    return cached.model_copy(
        update={
            "label": result.label,
            "uncapped_label": result.uncapped_label,
            "weighted_score": result.weighted_score,
            "caps_applied": result.caps_applied,
        }
    )


def _print_report(rows: list[tuple[Sample, Assessment]]) -> None:
    print(f"\n{'folder':<14} {'video':<40} {'expected':<10} {'got':<10} {'score':>6}  caps")
    for sample, a in rows:
        print(
            f"{sample.folder:<14} {sample.video.name[:40]:<40} "
            f"{(sample.expected or '-'):<10} {a.label:<10} {a.weighted_score:>6.1f}  "
            f"{'; '.join(a.caps_applied) or '-'}"
        )

    labelled = [(s.expected, a.label) for s, a in rows if s.expected is not None]
    if not labelled:
        return
    exact = sum(e == g for e, g in labelled)
    within_one = sum(abs(e.rank - g.rank) <= 1 for e, g in labelled)
    print(f"\nExact: {exact}/{len(labelled)}   Within one tier: {within_one}/{len(labelled)}")

    header = "".join(f"{lbl.value[:9]:>10}" for lbl in LABEL_ORDER)
    print(f"\nConfusion (rows=expected, cols=predicted)\n{'':<10}{header}")
    for expected in LABEL_ORDER:
        counts = "".join(
            f"{sum(e == expected and g == predicted for e, g in labelled):>10}"
            for predicted in LABEL_ORDER
        )
        print(f"{expected.value:<10}{counts}")


def main(argv: list[str]) -> int:
    # Windows consoles default to cp1252; progress messages contain "…".
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    # httpx logs full request URLs (incl. upload session ids) at INFO.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    args = _parse_args(argv)
    provider: str = args.provider or get_settings().default_provider
    samples = [s for s in discover_samples(args.root) if args.only.lower() in s.video.name.lower()]
    if not samples:
        logger.error("No recordings found under %s", args.root)
        return 1

    rows: list[tuple[Sample, Assessment]] = []
    for index, sample in enumerate(samples):
        cache = _cache_path(args.out, sample, provider, args.no_vtt)
        if cache.exists() and not args.force:
            cached = Assessment.model_validate_json(cache.read_text(encoding="utf-8"))
            rows.append((sample, _rescored(cached) if args.rescore else cached))
            continue
        if args.rescore:
            continue
        logger.info("[%d/%d] %s/%s", index + 1, len(samples), sample.folder, sample.video.name)
        try:
            assessment = _assess(sample, provider, args.no_vtt)
        except ProviderRateLimited as exc:
            logger.error("Rate limited, stopping (rerun to resume from cache): %s", exc)
            break
        except ProviderError as exc:
            logger.error("Failed: %s", exc)
            continue
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(assessment.model_dump_json(indent=2), encoding="utf-8")
        rows.append((sample, assessment))
        if index < len(samples) - 1:
            time.sleep(args.delay)

    _print_report(rows)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
