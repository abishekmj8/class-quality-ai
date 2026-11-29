"""ffmpeg-backed media operations. Uses the bundled imageio-ffmpeg binary so no system
ffmpeg is required locally or on the host."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import imageio_ffmpeg

from classq.schemas import Silence

# Full decode of a long class can take minutes on a small CPU host.
FFMPEG_TIMEOUT_S = 1800
FRAME_TIMEOUT_S = 60
_STDERR_TAIL_CHARS = 800

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)")
_SILENCE_START_RE = re.compile(r"silence_start:\s*(-?\d+(?:\.\d+)?)")
_SILENCE_END_RE = re.compile(r"silence_end:\s*(\d+(?:\.\d+)?)")


class MediaError(RuntimeError):
    """ffmpeg failed or produced unusable output."""


@dataclass(frozen=True, slots=True)
class AudioFacts:
    duration_sec: float
    silences: list[Silence]


def _run(args: Sequence[str], timeout: float, *, binary_stdout: bool = False) -> tuple[bytes, str]:
    cmd = [imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-nostdin", *args]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise MediaError(f"ffmpeg timed out after {timeout:.0f}s") from exc
    stderr = proc.stderr.decode("utf-8", errors="replace")
    if proc.returncode != 0:
        raise MediaError(f"ffmpeg exited {proc.returncode}: {stderr[-_STDERR_TAIL_CHARS:]}")
    return (proc.stdout if binary_stdout else b""), stderr


def parse_duration(ffmpeg_stderr: str) -> float:
    match = _DURATION_RE.search(ffmpeg_stderr)
    if not match:
        raise MediaError("could not determine media duration; is this a valid recording?")
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def parse_silences(ffmpeg_stderr: str, duration_sec: float) -> list[Silence]:
    """Pair silencedetect start/end lines. A trailing start without an end runs to EOF."""
    silences: list[Silence] = []
    pending_start: float | None = None
    for line in ffmpeg_stderr.splitlines():
        if start := _SILENCE_START_RE.search(line):
            pending_start = max(0.0, float(start.group(1)))
        elif (end := _SILENCE_END_RE.search(line)) and pending_start is not None:
            silences.append(Silence(start=pending_start, end=float(end.group(1))))
            pending_start = None
    if pending_start is not None and duration_sec > pending_start:
        silences.append(Silence(start=pending_start, end=duration_sec))
    return silences


# A silence starting this close to the edge of the recording is pre/post-class waiting.
_EDGE_TOLERANCE_SEC = 1.0


def class_window(
    silences: Sequence[Silence],
    duration_sec: float,
    *,
    speech_start: float | None = None,
    speech_end: float | None = None,
) -> tuple[float, float]:
    """Estimate when the class is actually in session.

    Recordings often start minutes before anyone speaks (tutor waiting for students) and
    may run on after the goodbye. Prefer transcript speech bounds; otherwise trim a
    leading/trailing silence that touches the recording edge.
    """
    start = speech_start
    if start is None:
        leading = [s for s in silences if s.start <= _EDGE_TOLERANCE_SEC]
        start = leading[0].end if leading else 0.0
    end = speech_end
    if end is None:
        trailing = [s for s in silences if s.end >= duration_sec - _EDGE_TOLERANCE_SEC]
        end = trailing[-1].start if trailing else duration_sec
    return start, max(start, end)


def in_class_silences(silences: Sequence[Silence], start: float, end: float) -> list[Silence]:
    """Silences that fall within the class window, clipped to it."""
    clipped = [
        Silence(start=max(s.start, start), end=min(s.end, end))
        for s in silences
        if s.end > start and s.start < end
    ]
    return [s for s in clipped if s.duration > 0]


def analyse_audio(path: Path, *, min_silence_sec: float, noise_db: float) -> AudioFacts:
    """Duration plus dead-air stretches. Audio-only decode keeps this fast."""
    _, stderr = _run(
        [
            "-i",
            str(path),
            "-vn",
            "-sn",
            "-dn",
            "-af",
            f"silencedetect=noise={noise_db}dB:d={min_silence_sec}",
            "-f",
            "null",
            "-",
        ],
        FFMPEG_TIMEOUT_S,
    )
    duration = parse_duration(stderr)
    return AudioFacts(duration_sec=duration, silences=parse_silences(stderr, duration))


def transcode_for_upload(src: Path, dst: Path) -> Path:
    """Shrink to 360p @ 1 fps + mono 16 kHz speech audio.

    Gemini samples video at ~1 fps anyway, so this loses nothing the model would see
    while cutting a 300 MB upload to tens of MB.
    """
    _run(
        [
            "-y",
            "-i",
            str(src),
            "-vf",
            "fps=1,scale=-2:360",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "32",
            "-c:a",
            "aac",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-b:a",
            "32k",
            "-movflags",
            "+faststart",
            str(dst),
        ],
        FFMPEG_TIMEOUT_S,
    )
    return dst


def extract_speech_audio(src: Path, dst: Path) -> Path:
    """Mono 16 kHz low-bitrate mp3: ~11 MB/hour, under Groq's free-tier file limit."""
    _run(
        ["-y", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-b:a", "24k", str(dst)],
        FFMPEG_TIMEOUT_S,
    )
    return dst


def extract_frame_jpeg(src: Path, at_seconds: float, *, width: int = 640) -> bytes:
    stdout, _ = _run(
        [
            "-ss",
            f"{max(0.0, at_seconds):.2f}",
            "-i",
            str(src),
            "-frames:v",
            "1",
            "-vf",
            f"scale={width}:-2",
            "-f",
            "image2pipe",
            "-vcodec",
            "mjpeg",
            "-q:v",
            "4",
            "-",
        ],
        FRAME_TIMEOUT_S,
        binary_stdout=True,
    )
    if not stdout:
        raise MediaError(f"no frame at {at_seconds:.0f}s")
    return stdout


def evenly_spaced_times(duration_sec: float, count: int) -> list[float]:
    """Frame times at segment midpoints, avoiding the black first/last frames."""
    if duration_sec <= 0 or count <= 0:
        return []
    step = duration_sec / count
    return [step * (i + 0.5) for i in range(count)]
