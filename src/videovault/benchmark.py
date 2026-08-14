"""Repeatable local H.264 destruction benchmark for VV1 videos."""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path
from typing import Callable

from .codec import decode_video, encode_file
from .video import VideoError, executable_path, require_ffmpeg


def _transcode_h264(source: Path, output: Path, crf: int) -> None:
    ffmpeg = executable_path("ffmpeg")
    if ffmpeg is None:
        raise VideoError("required executable not found: ffmpeg")
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
        "-map", "0:v:0", "-an", "-c:v", "libx264", "-preset", "medium",
        "-crf", str(crf), "-pix_fmt", "yuv420p", "-color_primaries", "bt709",
        "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv",
        str(output),
    ]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        raise VideoError(result.stderr.strip() or f"H.264 CRF {crf} transcode failed")


def benchmark_file(
    source_file: Path,
    crfs: list[int],
    *,
    progress: Callable[[str], None] | None = None,
) -> dict:
    """Encode one file, re-encode at each CRF, and attempt verified recovery."""
    require_ffmpeg()
    if not source_file.is_file():
        raise FileNotFoundError(source_file)
    if not crfs or any(not 0 <= crf <= 51 for crf in crfs):
        raise ValueError("benchmark CRFs must be between 0 and 51")

    with tempfile.TemporaryDirectory(prefix="videovault-benchmark-") as directory:
        root = Path(directory)
        source_video = root / "source.vv.mp4"
        encoded = encode_file(source_file, source_video, progress=progress)
        results = []
        for crf in crfs:
            if progress:
                progress(f"Transcoding and verifying CRF {crf}")
            rendition = root / f"h264-crf-{crf}.mp4"
            _transcode_h264(source_video, rendition, crf)
            row = {
                "codec": "h264",
                "crf": crf,
                "output_bytes": rendition.stat().st_size,
                "success": False,
                "corrected_symbols": None,
                "corrected_codewords": None,
                "error": None,
            }
            try:
                decoded = decode_video(rendition, None)
                row.update(
                    success=True,
                    corrected_symbols=decoded.corrected_symbols,
                    corrected_codewords=decoded.corrected_codewords,
                )
            except (OSError, RuntimeError, ValueError) as exc:
                row["error"] = str(exc)
            results.append(row)
        return {
            "input": str(source_file),
            "input_bytes": source_file.stat().st_size,
            "source_video_bytes": source_video.stat().st_size,
            "frames": encoded.frames,
            "original_sha256": encoded.manifest.original_sha256.hex(),
            "results": results,
        }
