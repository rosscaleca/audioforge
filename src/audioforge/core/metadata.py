"""Audio metadata: duration probing, cover extraction, and chapter file generation."""

import json
import logging
import os
import re
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from audioforge.core.ffmpeg import find_ffmpeg, find_ffprobe

logger = logging.getLogger(__name__)

# Embedded image codecs that can be copied into M4B/M4A as cover art
_COVER_EXTENSIONS = {"mjpeg": ".jpg", "png": ".png"}


def get_duration(file_path: Path) -> float:
    """Get the duration of an audio file in milliseconds using ffprobe.

    Returns 0.0 if the duration cannot be determined.
    """
    ffprobe = find_ffprobe()
    if ffprobe is None:
        logger.warning("ffprobe not found, cannot determine duration for %s", file_path)
        return 0.0

    try:
        cmd = [
            str(ffprobe),
            "-v", "quiet",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(file_path),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        return float(result.stdout.strip()) * 1000  # Convert to milliseconds
    except (ValueError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        logger.warning("Failed to get duration for %s: %s", file_path, e)
        return 0.0


def get_durations(files: list[Path], max_workers: int = 4) -> list[float]:
    """Get durations for multiple files concurrently.

    Returns a list of durations in milliseconds, one per file.
    """
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        return list(executor.map(get_duration, files))


def _find_embedded_cover(file_path: Path) -> tuple[int, str] | None:
    """Return (stream index, file extension) of a file's embedded cover, if any."""
    ffprobe = find_ffprobe()
    if ffprobe is None:
        return None

    cmd = [
        str(ffprobe),
        "-v", "quiet",
        "-select_streams", "v",
        "-show_entries", "stream=index,codec_name:stream_disposition=attached_pic",
        "-of", "json",
        str(file_path),
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        streams = json.loads(result.stdout).get("streams", [])
    except (ValueError, OSError, subprocess.TimeoutExpired) as e:
        logger.warning("Failed to check %s for cover art: %s", file_path, e)
        return None

    for stream in streams:
        if not stream.get("disposition", {}).get("attached_pic"):
            continue
        extension = _COVER_EXTENSIONS.get(stream.get("codec_name"))
        if extension:
            return stream["index"], extension
        logger.info(
            "Ignoring unsupported %s cover art in %s", stream.get("codec_name"), file_path
        )
    return None


def extract_embedded_cover(files: list[Path]) -> Path | None:
    """Extract the first usable cover image embedded in the given files.

    Returns the path to a temporary JPG/PNG file, or None if no file has one.
    Cover art is optional, so failures are logged rather than raised.
    """
    ffmpeg = find_ffmpeg()
    if ffmpeg is None:
        return None

    for file_path in files:
        cover = _find_embedded_cover(file_path)
        if cover is None:
            continue
        stream_index, extension = cover

        with tempfile.NamedTemporaryFile(suffix=extension, delete=False) as f:
            cover_path = Path(f.name)

        cmd = [
            str(ffmpeg), "-nostdin", "-v", "error", "-y",
            "-i", str(file_path),
            "-map", f"0:{stream_index}",
            "-c", "copy",
            "-frames:v", "1",
            "-f", "image2", "-update", "1",
            str(cover_path),
        ]
        try:
            subprocess.run(cmd, capture_output=True, check=True, timeout=30)
            logger.info("Using cover art embedded in %s", file_path)
            return cover_path
        except (OSError, subprocess.SubprocessError) as e:
            logger.warning("Failed to extract cover art from %s: %s", file_path, e)
            cover_path.unlink(missing_ok=True)

    return None


def _get_embedded_chapters(file_path: Path) -> list[tuple[float, float, str]]:
    """Return (start ms, end ms, title) for each chapter embedded in a file.

    Titles may be empty. Returns an empty list if the file has no chapters.
    """
    ffprobe = find_ffprobe()
    if ffprobe is None:
        return []

    cmd = [str(ffprobe), "-v", "quiet", "-show_chapters", "-of", "json", str(file_path)]
    try:
        result = subprocess.run(cmd, capture_output=True, encoding="utf-8", timeout=30)
        return [
            (
                float(chapter["start_time"]) * 1000,
                float(chapter["end_time"]) * 1000,
                chapter.get("tags", {}).get("title", "").strip(),
            )
            for chapter in json.loads(result.stdout).get("chapters", [])
        ]
    except (KeyError, ValueError, OSError, subprocess.TimeoutExpired) as e:
        logger.warning("Failed to read chapters from %s: %s", file_path, e)
        return []


def _escape_ffmetadata(value: str) -> str:
    """Escape the characters that are special in FFMETADATA1 files."""
    return re.sub(r"([=;#\\\n])", r"\\\1", value)


def create_chapters_file(files: list[Path], durations: list[float]) -> Path:
    """Create an FFMETADATA1 file with chapter markers.

    Chapters embedded in a file are kept. A file without any becomes a single
    chapter titled after its filename.
    Returns the path to the temporary metadata file.
    """
    with ThreadPoolExecutor(max_workers=4) as executor:
        embedded_chapters = list(executor.map(_get_embedded_chapters, files))

    content = ";FFMETADATA1\n"
    current_time = 0.0

    for file_path, duration, embedded in zip(files, durations, embedded_chapters):
        if duration <= 0:
            continue

        chapters = embedded or [(0.0, duration, file_path.stem)]
        for number, (start, end, title) in enumerate(chapters, start=1):
            content += "\n[CHAPTER]\n"
            content += "TIMEBASE=1/1000\n"
            content += f"START={round(current_time + start)}\n"
            content += f"END={round(current_time + min(end, duration))}\n"
            content += f"title={_escape_ffmetadata(title or f'Chapter {number}')}\n"

        current_time += duration

    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".txt", delete=False, encoding="utf-8"
    ) as f:
        f.write(content)
        return Path(f.name)


def create_concat_file(files: list[Path]) -> Path:
    """Create an FFmpeg concat demuxer file.

    Returns the path to the temporary concat file.
    """
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".txt", delete=False, encoding="utf-8"
    ) as f:
        for file_path in files:
            # Escape single quotes for FFmpeg concat format
            escaped = str(file_path).replace("'", "'\\''")
            f.write(f"file '{escaped}'\n")
        return Path(f.name)
