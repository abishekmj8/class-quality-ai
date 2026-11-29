import pytest

from classq.media import MediaError, evenly_spaced_times, parse_duration, parse_silences

STDERR = """\
Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'x.mp4':
  Duration: 00:43:12.50, start: 0.000000, bitrate: 512 kb/s
[silencedetect @ 0x1] silence_start: 120.5
[silencedetect @ 0x1] silence_end: 150.25 | silence_duration: 29.75
[silencedetect @ 0x1] silence_start: 2580
"""


def test_parse_duration() -> None:
    assert parse_duration(STDERR) == pytest.approx(2592.5)


def test_parse_duration_missing_raises() -> None:
    with pytest.raises(MediaError):
        parse_duration("garbage")


def test_parse_silences_pairs_and_closes_trailing() -> None:
    silences = parse_silences(STDERR, 2592.5)
    assert [(s.start, s.end) for s in silences] == [(120.5, 150.25), (2580.0, 2592.5)]
    assert silences[0].duration == pytest.approx(29.75)


def test_evenly_spaced_times_avoid_edges() -> None:
    times = evenly_spaced_times(100, 4)
    assert times == [12.5, 37.5, 62.5, 87.5]
    assert evenly_spaced_times(0, 4) == []
