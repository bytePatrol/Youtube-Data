"""Small FFmpeg streaming adapter; frames never touch disk as PNGs."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path

from .constants import FPS_NUM, HEIGHT, WIDTH


class VideoError(RuntimeError):
    """Raised when FFmpeg or FFprobe fails."""


_COMMON_BINARY_DIRS = (
    Path("/opt/homebrew/bin"),  # Apple Silicon Homebrew
    Path("/usr/local/bin"),    # Intel Homebrew and common manual installs
    Path("/opt/local/bin"),    # MacPorts
    Path("/usr/bin"),
)


def _bundled_binary(name: str) -> str | None:
    roots: list[Path] = []
    bundle_root = getattr(sys, "_MEIPASS", None)
    if bundle_root:
        roots.append(Path(bundle_root))
    executable = Path(sys.executable).resolve()
    roots.extend(
        [
            executable.parent,
            executable.parent / "bin",
            executable.parent.parent / "Resources" / "bin",
            executable.parent.parent / "Frameworks" / "bin",
        ]
    )
    for root in roots:
        candidates = [root / name]
        if root.name != "bin":
            candidates.insert(0, root / "bin" / name)
        for candidate in candidates:
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
    return None


def configure_bundled_tools() -> None:
    """Make packaged helpers, including Deno for yt-dlp, discoverable."""
    paths = [_bundled_binary(name) for name in ("ffmpeg", "ffprobe", "deno")]
    directories = [str(Path(path).parent) for path in paths if path]
    if directories:
        current = os.environ.get("PATH", "")
        os.environ["PATH"] = os.pathsep.join(dict.fromkeys(directories + [current]))


def executable_path(name: str) -> str | None:
    """Resolve a media tool even when a Finder-launched app has a minimal PATH."""
    environment_name = f"VIDEOVAULT_{name.upper().replace('-', '_')}"
    override = os.environ.get(environment_name)
    if override:
        candidate = Path(override).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
        raise VideoError(
            f"{environment_name} points to a missing or non-executable file: {candidate}"
        )

    bundled = _bundled_binary(name)
    if bundled:
        return bundled

    discovered = shutil.which(name)
    if discovered:
        return discovered
    for directory in _COMMON_BINARY_DIRS:
        candidate = directory / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def require_ffmpeg() -> tuple[str, str]:
    paths = {name: executable_path(name) for name in ("ffmpeg", "ffprobe")}
    missing = [name for name, path in paths.items() if path is None]
    if missing:
        searched = ", ".join(str(path) for path in _COMMON_BINARY_DIRS)
        raise VideoError(
            f"required executable not found: {', '.join(missing)}. "
            f"Searched PATH and: {searched}"
        )
    return paths["ffmpeg"], paths["ffprobe"]  # type: ignore[return-value]


def encode_mp4(frames: Iterable[bytes], output: Path, *, crf: int = 18, preset: str = "medium") -> None:
    ffmpeg, _ffprobe = require_ffmpeg()
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pixel_format", "gray",
        "-video_size", f"{WIDTH}x{HEIGHT}", "-framerate", str(FPS_NUM),
        "-i", "pipe:0", "-an", "-c:v", "libx264", "-preset", preset,
        "-crf", str(crf), "-tune", "grain",
        "-x264-params", "keyint=1:min-keyint=1:scenecut=0:no-deblock=1",
        "-pix_fmt", "yuv420p", "-color_primaries", "bt709",
        "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv",
        "-movflags", "+faststart", str(output),
    ]
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert process.stdin is not None
    assert process.stderr is not None
    try:
        for frame in frames:
            if len(frame) != WIDTH * HEIGHT:
                raise ValueError("encoder received an invalid raw frame")
            process.stdin.write(frame)
        process.stdin.close()
        stderr = process.stderr.read()
        return_code = process.wait()
    except BrokenPipeError as exc:
        stderr = process.stderr.read()
        process.wait()
        process.stderr.close()
        raise VideoError(stderr.decode("utf-8", "replace").strip() or "FFmpeg pipe closed") from exc
    process.stderr.close()
    if return_code:
        raise VideoError(stderr.decode("utf-8", "replace").strip() or "FFmpeg encoding failed")


def _read_exact(stream, length: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < length:
        part = stream.read(length - len(chunks))
        if not part:
            break
        chunks.extend(part)
    return bytes(chunks)


def iter_raw_frames(path: Path) -> Iterator[bytes]:
    ffmpeg, _ffprobe = require_ffmpeg()
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(path),
        "-map", "0:v:0", "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1",
    ]
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert process.stdout is not None
    assert process.stderr is not None
    frame_size = WIDTH * HEIGHT
    try:
        while True:
            frame = _read_exact(process.stdout, frame_size)
            if not frame:
                break
            if len(frame) != frame_size:
                process.kill()
                raise VideoError("FFmpeg returned a truncated raw frame")
            yield frame
    finally:
        process.stdout.close()
        stderr = process.stderr.read()
        return_code = process.wait()
        process.stderr.close()
        if return_code:
            raise VideoError(stderr.decode("utf-8", "replace").strip() or "FFmpeg decoding failed")


def probe(path: Path) -> dict:
    _ffmpeg, ffprobe = require_ffmpeg()
    command = [
        ffprobe, "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=codec_name,width,height,pix_fmt,avg_frame_rate,nb_frames,duration",
        "-of", "json", str(path),
    ]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        raise VideoError(result.stderr.strip() or "FFprobe failed")
    return json.loads(result.stdout)
