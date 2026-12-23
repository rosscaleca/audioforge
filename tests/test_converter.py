"""Integration tests for the conversion pipeline. Requires ffmpeg."""

import json
import re
import struct
import subprocess
import tempfile
import wave
from pathlib import Path

import pytest
from PIL import Image

from audioforge.core.ffmpeg import check_ffmpeg


def _create_wav(path: Path, duration_seconds: float = 1.0, sample_rate: int = 44100):
    """Create a minimal WAV file with silence."""
    num_frames = int(sample_rate * duration_seconds)
    with wave.open(str(path), "w") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(b"\x00\x00" * num_frames)


def _create_image(path: Path, size: tuple[int, int] = (64, 64)) -> Path:
    """Create a solid-color image; the format follows the file extension."""
    Image.new("RGB", size, "red").save(path)
    return path


def _create_mp3(path: Path, cover: Path | None = None) -> Path:
    """Create a short MP3, optionally with an embedded cover image."""
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=duration=0.5"]
    if cover is not None:
        cmd += ["-i", str(cover), "-map", "0:a", "-map", "1:v", "-c:v", "copy"]
        cmd += ["-disposition:v", "attached_pic"]
    subprocess.run([*cmd, str(path)], check=True)
    return path


def _create_chaptered_audio(path: Path, chapters: list[tuple[float, float, str | None]]) -> Path:
    """Create an audio file with embedded (start, end, title) chapters, in seconds."""
    metadata = ";FFMETADATA1\n"
    for start, end, title in chapters:
        metadata += f"[CHAPTER]\nTIMEBASE=1/1000\nSTART={start * 1000:.0f}\nEND={end * 1000:.0f}\n"
        if title is not None:
            metadata += "title=" + re.sub(r"([=;#\\\n])", r"\\\1", title) + "\n"
    metadata_file = path.with_suffix(".ffmeta")
    metadata_file.write_text(metadata, encoding="utf-8")
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"sine=duration={chapters[-1][1]}",
            "-i", str(metadata_file), "-map_chapters", "1", str(path),
        ],
        check=True,
    )
    return path


def _chapters(path: Path) -> list[tuple[float, str | None]]:
    """Return (start in seconds, title) for each chapter in a file."""
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_chapters", "-of", "json", str(path)],
        capture_output=True, encoding="utf-8", check=True,
    )
    return [
        (round(float(c["start_time"]), 1), c.get("tags", {}).get("title"))
        for c in json.loads(result.stdout)["chapters"]
    ]


def _video_streams(path: Path) -> list[tuple[str, bool]]:
    """Return (codec, is_cover_art) for each video stream in a file."""
    result = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", "v",
            "-show_entries", "stream=codec_name:stream_disposition=attached_pic",
            "-of", "json", str(path),
        ],
        capture_output=True, text=True, check=True,
    )
    return [
        (s["codec_name"], bool(s["disposition"]["attached_pic"]))
        for s in json.loads(result.stdout)["streams"]
    ]


@pytest.fixture
def wav_files(tmp_dir):
    """Create a few short WAV files for testing."""
    files = []
    for i in range(3):
        path = tmp_dir / f"chapter_{i + 1}.wav"
        _create_wav(path, duration_seconds=0.5)
        files.append(path)
    return files


@pytest.mark.integration
class TestConversion:
    @pytest.fixture(autouse=True)
    def _require_ffmpeg(self):
        if not check_ffmpeg():
            pytest.skip("ffmpeg not available")

    def test_convert_to_m4b(self, wav_files, tmp_dir):
        from audioforge.core.converter import convert

        output = tmp_dir / "test_output.m4b"
        progress_values = []

        convert(
            files=wav_files,
            output_path=output,
            output_format="m4b",
            quality_preset="Standard (128 kbps)",
            on_progress=progress_values.append,
        )

        assert output.exists()
        assert output.stat().st_size > 0
        assert len(progress_values) > 0

    def test_convert_to_mp3(self, wav_files, tmp_dir):
        from audioforge.core.converter import convert

        output = tmp_dir / "test_output.mp3"

        convert(
            files=wav_files,
            output_path=output,
            output_format="mp3",
            quality_preset="Standard (128 kbps)",
        )

        assert output.exists()
        assert output.stat().st_size > 0

    def test_convert_to_m4a(self, wav_files, tmp_dir):
        from audioforge.core.converter import convert

        output = tmp_dir / "test_output.m4a"

        convert(
            files=wav_files,
            output_path=output,
            output_format="m4a",
            quality_preset="Low (64 kbps)",
        )

        assert output.exists()
        assert output.stat().st_size > 0

    def test_convert_with_metadata(self, wav_files, tmp_dir):
        from audioforge.core.converter import convert

        output = tmp_dir / "test_metadata.m4b"

        convert(
            files=wav_files,
            output_path=output,
            output_format="m4b",
            quality_preset="Standard (128 kbps)",
            metadata={"title": "Test Book", "author": "Test Author"},
        )

        assert output.exists()
        assert output.stat().st_size > 0

    def test_convert_invalid_files_raises(self, tmp_dir):
        from audioforge.core.converter import convert

        with pytest.raises(ValueError, match="validation failed"):
            convert(
                files=[tmp_dir / "nonexistent.mp3"],
                output_path=tmp_dir / "out.m4b",
                output_format="m4b",
                quality_preset="Standard (128 kbps)",
            )


@pytest.mark.integration
class TestEmbeddedCoverArt:
    """Covers embedded in the input files (as opposed to a user-selected image)."""

    @pytest.fixture(autouse=True)
    def _require_ffmpeg(self):
        if not check_ffmpeg():
            pytest.skip("ffmpeg not available")

    def _convert(self, files, output, cover_art=None):
        from audioforge.core.converter import convert

        convert(
            files=files,
            output_path=output,
            output_format=output.suffix.lstrip("."),
            quality_preset="Low (64 kbps)",
            cover_art=cover_art,
        )

    @pytest.mark.parametrize("ext", ["m4b", "m4a"])
    def test_embedded_cover_becomes_cover_art(self, tmp_dir, ext):
        cover = _create_image(tmp_dir / "cover.jpg")
        files = [_create_mp3(tmp_dir / f"{i}.mp3", cover) for i in range(2)]
        output = tmp_dir / f"out.{ext}"

        self._convert(files, output)

        assert _video_streams(output) == [("mjpeg", True)]

    def test_odd_sized_embedded_cover(self, tmp_dir):
        """Odd dimensions can't be encoded as H.264, so the image must be copied."""
        cover = _create_image(tmp_dir / "cover.jpg", size=(65, 49))
        output = tmp_dir / "out.m4b"

        self._convert([_create_mp3(tmp_dir / "1.mp3", cover)], output)

        assert _video_streams(output) == [("mjpeg", True)]

    def test_cover_found_when_first_file_has_none(self, tmp_dir):
        cover = _create_image(tmp_dir / "cover.png")
        files = [
            _create_mp3(tmp_dir / "intro.mp3"),
            _create_mp3(tmp_dir / "chapter.mp3", cover),
        ]
        output = tmp_dir / "out.m4b"

        self._convert(files, output)

        assert _video_streams(output) == [("png", True)]

    def test_selected_cover_overrides_embedded(self, tmp_dir):
        embedded = _create_image(tmp_dir / "embedded.jpg")
        selected = _create_image(tmp_dir / "selected.png")
        output = tmp_dir / "out.m4b"

        self._convert(
            [_create_mp3(tmp_dir / "1.mp3", embedded)], output, cover_art=selected
        )

        assert _video_streams(output) == [("png", True)]

    def test_unsupported_embedded_image_is_dropped(self, tmp_dir):
        """M4B can't hold a GIF cover; it must not end up as a video track."""
        cover = _create_image(tmp_dir / "cover.gif")
        output = tmp_dir / "out.m4b"

        self._convert([_create_mp3(tmp_dir / "1.mp3", cover)], output)

        assert _video_streams(output) == []

    def test_extracted_cover_is_cleaned_up(self, tmp_dir, monkeypatch):
        cover = _create_image(tmp_dir / "cover.jpg")
        source = _create_mp3(tmp_dir / "1.mp3", cover)
        temp = tmp_dir / "temp"
        temp.mkdir()
        monkeypatch.setattr(tempfile, "tempdir", str(temp))

        self._convert([source], tmp_dir / "out.m4b")

        assert list(temp.iterdir()) == []


@pytest.mark.integration
class TestChapters:
    @pytest.fixture(autouse=True)
    def _require_ffmpeg(self):
        if not check_ffmpeg():
            pytest.skip("ffmpeg not available")

    def _convert(self, files, tmp_dir):
        from audioforge.core.converter import convert

        output = tmp_dir / "out.m4b"
        convert(
            files=files,
            output_path=output,
            output_format="m4b",
            quality_preset="Low (64 kbps)",
        )
        return output

    def test_files_without_chapters_become_one_chapter_each(self, wav_files, tmp_dir):
        output = self._convert(wav_files, tmp_dir)

        assert _chapters(output) == [
            (0.0, "chapter_1"), (0.5, "chapter_2"), (1.0, "chapter_3"),
        ]

    def test_embedded_chapters_are_kept(self, tmp_dir):
        book = _create_chaptered_audio(
            tmp_dir / "book.mp3", [(0, 1, "Opening"), (1, 3, "The Storm")]
        )

        output = self._convert([book], tmp_dir)

        assert _chapters(output) == [(0.0, "Opening"), (1.0, "The Storm")]

    def test_embedded_chapters_are_offset_when_merging(self, tmp_dir):
        files = [
            _create_mp3(tmp_dir / "intro.mp3"),
            _create_chaptered_audio(tmp_dir / "a.mp3", [(0, 1, "One"), (1, 2, "Two")]),
            _create_mp3(tmp_dir / "credits.mp3"),
        ]

        output = self._convert(files, tmp_dir)

        titles = [title for _, title in _chapters(output)]
        starts = [start for start, _ in _chapters(output)]
        assert titles == ["intro", "One", "Two", "credits"]
        assert starts == pytest.approx([0.0, 0.5, 1.5, 2.5], abs=0.15)

    def test_untitled_embedded_chapters_are_numbered(self, tmp_dir):
        book = _create_chaptered_audio(tmp_dir / "book.m4a", [(0, 1, None), (1, 2, None)])

        assert not any(title for _, title in _chapters(book))

        output = self._convert([book], tmp_dir)

        assert _chapters(output) == [(0.0, "Chapter 1"), (1.0, "Chapter 2")]

    @pytest.mark.parametrize("title", ["Part #1; a=b", "C:\\new", "Café – 日本"])
    def test_special_characters_in_titles(self, tmp_dir, title):
        book = _create_chaptered_audio(tmp_dir / "book.mp3", [(0, 1, title), (1, 2, "End")])

        output = self._convert([book], tmp_dir)

        assert _chapters(output) == [(0.0, title), (1.0, "End")]

    def test_special_characters_in_filename(self, tmp_dir):
        output = self._convert([_create_mp3(tmp_dir / "Part #1; a=b.mp3")], tmp_dir)

        assert _chapters(output) == [(0.0, "Part #1; a=b")]
