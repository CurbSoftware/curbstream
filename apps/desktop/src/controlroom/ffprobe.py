"""Probe media files with ffprobe, reusing run.sh's exact invocation
patterns. Never raises - failures become MediaInfo.error so a queue of
videos always renders.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from . import wsl


@dataclass
class MediaInfo:
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    codec: str | None = None
    duration_s: float | None = None
    has_audio: bool | None = None
    error: str | None = None


def _run(ffprobe: str, path: Path, args: list[str], timeout: float) -> str:
    """One ffprobe call; returns stdout, raises on any failure. On Windows
    the probe runs inside WSL (the GUI has no Windows ffmpeg dependency)."""
    target = wsl.to_wsl(str(path)) if wsl.IS_WINDOWS else str(path)
    cmd = [ffprobe, "-v", "error", *args, target]
    if wsl.IS_WINDOWS:
        cmd = wsl.wrap_argv(cmd, wsl.distro())
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"ffprobe exited {proc.returncode}")
    return proc.stdout


def _parse_fps(raw: str) -> float | None:
    raw = (raw or "").strip().rstrip(",")
    if not raw or raw in ("0/0", "N/A"):
        return None
    try:
        val = float(Fraction(raw)) if "/" in raw else float(raw)
    except (ValueError, ZeroDivisionError):
        return None
    return val if 0 < val <= 120 else None


def probe(path: str | Path, ffprobe: str = "ffprobe", timeout: float = 10.0) -> MediaInfo:
    """Probe one file. Video stream, audio presence and container duration
    are separate calls because that is how run.sh asks; each gets its own
    timeout so a hung probe cannot wedge the GUI."""
    path = Path(path)
    info = MediaInfo()
    fields: dict[str, str] = {}
    try:
        # key=value output: csv would reorder fields or append a trailing
        # comma when stream side_data is present.
        fields = dict(
            (k.strip(), v.strip().rstrip(","))
            for line in _run(
                ffprobe,
                path,
                [
                    "-select_streams", "v:0",
                    "-show_entries", "stream=width,height,codec_name,r_frame_rate,avg_frame_rate,nb_frames",
                    "-of", "default=noprint_wrappers=1",
                ],
                timeout,
            ).splitlines()
            if "=" in line
            for k, v in (line.split("=", 1),)
        )
        if fields.get("width", "").isdigit():
            info.width = int(fields["width"])
        if fields.get("height", "").isdigit():
            info.height = int(fields["height"])
        info.codec = fields.get("codec_name") or None
        info.fps = _parse_fps(fields.get("avg_frame_rate", "")) or _parse_fps(
            fields.get("r_frame_rate", ""))
    except (subprocess.TimeoutExpired, RuntimeError, OSError, IndexError, ValueError) as exc:
        info.error = str(exc) or exc.__class__.__name__
        return info

    try:
        # run.sh's audio check: a:0 index output is non-empty iff audio exists.
        info.has_audio = bool(
            _run(
                ffprobe,
                path,
                ["-select_streams", "a:0", "-show_entries", "stream=index",
                 "-of", "default=noprint_wrappers=1:nokey=1"],
                timeout,
            ).strip().rstrip(",")
        )
    except (subprocess.TimeoutExpired, RuntimeError, OSError):
        info.has_audio = False

    try:
        dur_raw = _run(
            ffprobe,
            path,
            ["-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1"],
            timeout,
        ).strip().rstrip(",")
        if dur_raw and dur_raw != "N/A":
            info.duration_s = float(dur_raw)
    except (subprocess.TimeoutExpired, RuntimeError, OSError, ValueError):
        pass

    if info.fps is None and info.duration_s and info.duration_s > 0:
        nb_raw = fields.get("nb_frames", "")
        if nb_raw.isdigit() and int(nb_raw) > 0:
            est = int(nb_raw) / info.duration_s
            if 0 < est <= 120:
                info.fps = round(est, 3)

    return info
