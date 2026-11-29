from pathlib import Path

from classq.dataset import discover_samples, match_transcript
from classq.schemas import QualityLabel


def test_match_transcript_prefers_most_specific() -> None:
    vtts = [Path("demo english transcript.vtt"), Path("demo malayalam transcript-1.1.vtt")]
    assert match_transcript(Path("Demo english.mp4"), vtts) == vtts[0]
    assert match_transcript(Path("Demo  malayalam.mp4"), vtts) == vtts[1]


def test_match_transcript_by_batch_code() -> None:
    vtts = [
        Path("B552 Beginner -transcript-1.1.vtt"),
        Path("B435 intermediate Part  -transcript-1.1.vtt"),
    ]
    assert match_transcript(Path("B435 intermediate Part  - 2026-07-25.mp4"), vtts) == vtts[1]


def test_discover_samples_maps_folders(tmp_path: Path) -> None:
    for folder in ("weak", "quality issue", "demo"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "B1 class.mp4").write_bytes(b"")
        (tmp_path / folder / "B1 transcript.vtt").write_text("WEBVTT")
    samples = {s.folder: s for s in discover_samples(tmp_path)}
    assert samples["weak"].expected == QualityLabel.POOR
    assert samples["quality issue"].expected == QualityLabel.POOR
    assert samples["demo"].expected is None
    assert samples["weak"].transcript is not None
