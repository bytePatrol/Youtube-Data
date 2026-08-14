"""Authorized YouTube playback-rendition retrieval through yt-dlp."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlparse

from .video import VideoError, executable_path
from .ytdlp_update import managed_ytdlp_path


class YouTubeDownloadError(ValueError):
    """Raised when a URL or yt-dlp download cannot produce a VV1-sized video."""


_YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
}


def validate_youtube_url(value: str) -> str:
    url = value.strip()
    if not url:
        raise YouTubeDownloadError("paste a YouTube URL")
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or (parsed.hostname or "").lower() not in _YOUTUBE_HOSTS:
        raise YouTubeDownloadError("enter a valid youtube.com or youtu.be URL")
    if not parsed.path or parsed.path == "/":
        raise YouTubeDownloadError("the YouTube URL does not identify a video")
    return url


def _active_ytdlp_executable() -> Path | None:
    if os.environ.get("VIDEOVAULT_YT_DLP"):
        override = executable_path("yt-dlp")
        return Path(override) if override else None
    managed = managed_ytdlp_path()
    if managed is not None:
        return managed
    if not getattr(sys, "frozen", False):
        discovered = executable_path("yt-dlp")
        return Path(discovered) if discovered else None
    return None


def require_ytdlp() -> str:
    executable = _active_ytdlp_executable()
    if executable is not None:
        return str(executable)
    if getattr(sys, "frozen", False):
        try:
            import yt_dlp
        except ImportError as exc:  # pragma: no cover - packaged-app path
            raise VideoError("bundled yt-dlp package is unavailable") from exc
        return f"bundled yt-dlp {getattr(yt_dlp.version, '__version__', '')}".strip()
    raise VideoError(
        "required executable not found: yt-dlp. Install it with "
        "'brew install yt-dlp' and reopen YouTube Data"
    )


def _download_with_bundled_ytdlp(
    url: str,
    destination: Path,
    selector: str,
    progress: Callable[[str], None] | None,
) -> Path:
    """Use the bundled yt-dlp Python package inside a frozen application."""
    try:
        import yt_dlp
    except ImportError as exc:  # pragma: no cover - packaged-app path
        raise YouTubeDownloadError("the bundled yt-dlp runtime is unavailable") from exc

    class Logger:
        def debug(self, message):
            if progress and message and not str(message).startswith("[debug]"):
                progress(str(message))

        def info(self, message):
            if progress and message:
                progress(str(message))

        def warning(self, message):
            if progress and message:
                progress(f"yt-dlp warning: {message}")

        def error(self, message):
            if progress and message:
                progress(f"yt-dlp error: {message}")

    def hook(status: dict) -> None:
        if not progress:
            return
        if status.get("status") == "downloading":
            percent = str(status.get("_percent_str", "")).strip()
            total = str(status.get("_total_bytes_str", "")).strip()
            speed = str(status.get("_speed_str", "")).strip()
            eta = str(status.get("_eta_str", "")).strip()
            progress(f"[download] {percent} of {total} at {speed}, ETA {eta}".strip())
        elif status.get("status") == "finished":
            progress("YouTube rendition download finished")

    output_template = str(destination / "VideoVault-%(id)s.f%(format_id)s.%(ext)s")
    options = {
        "format": selector,
        "outtmpl": output_template,
        "noplaylist": True,
        "concurrent_fragment_downloads": 4,
        "progress_hooks": [hook],
        "logger": Logger(),
        "quiet": True,
        "no_warnings": False,
    }
    try:
        with yt_dlp.YoutubeDL(options) as downloader:
            downloader.extract_info(url, download=True)
    except Exception as exc:
        message = str(exc)
        if "Requested format is not available" in message:
            message = "YouTube has not made a 1920x1080 H.264 rendition available for this video"
        raise YouTubeDownloadError(message) from exc
    candidates = sorted(
        path for path in destination.glob("VideoVault-*.mp4")
        if path.is_file() and not path.name.endswith(".part")
    )
    if len(candidates) != 1:
        raise YouTubeDownloadError("yt-dlp did not produce exactly one MP4 playback rendition")
    return candidates[0]


def download_youtube_video(
    url: str,
    destination: Path,
    *,
    progress: Callable[[str], None] | None = None,
) -> Path:
    """Download the exact 1920x1080 AVC video-only playback rendition."""
    url = validate_youtube_url(url)
    external_ytdlp = _active_ytdlp_executable()
    yt_dlp = str(external_ytdlp) if external_ytdlp is not None else require_ytdlp()
    destination.mkdir(parents=True, exist_ok=True)
    result_file = destination / "downloaded-path.txt"
    output_template = destination / "VideoVault-%(id)s.f%(format_id)s.%(ext)s"
    selector = "bv[width=1920][height=1080][vcodec^=avc1]"
    if getattr(sys, "frozen", False) and external_ytdlp is None:
        if progress:
            progress("Fetching available YouTube renditions")
            progress("Selecting 1920x1080 H.264 video-only playback stream")
        downloaded = _download_with_bundled_ytdlp(url, destination, selector, progress)
        if progress:
            progress(f"Downloaded YouTube rendition: {downloaded.name} ({downloaded.stat().st_size:,} bytes)")
        return downloaded
    command = [
        yt_dlp,
        "--no-config",
        "--no-playlist",
        "--newline",
        "--concurrent-fragments", "4",
        "--format", selector,
        "--output", str(output_template),
        "--print-to-file", "after_move:filepath", str(result_file),
        url,
    ]
    if progress:
        progress("Fetching available YouTube renditions")
        progress("Selecting 1920x1080 H.264 video-only playback stream")
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    assert process.stdout is not None
    output_lines: list[str] = []
    for raw_line in process.stdout:
        line = raw_line.rstrip()
        if not line:
            continue
        output_lines.append(line)
        if progress:
            progress(line)
    process.stdout.close()
    return_code = process.wait()
    if return_code:
        detail = output_lines[-1] if output_lines else f"yt-dlp exited with status {return_code}"
        if "Requested format is not available" in "\n".join(output_lines):
            detail = "YouTube has not made a 1920x1080 H.264 rendition available for this video"
        raise YouTubeDownloadError(detail)
    if not result_file.is_file():
        raise YouTubeDownloadError("yt-dlp completed without reporting a downloaded file")
    lines = [line.strip() for line in result_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not lines:
        raise YouTubeDownloadError("yt-dlp did not report the final media path")
    downloaded = Path(lines[-1])
    if not downloaded.is_file():
        raise YouTubeDownloadError(f"downloaded media file was not found: {downloaded}")
    if progress:
        progress(f"Downloaded YouTube rendition: {downloaded.name} ({downloaded.stat().st_size:,} bytes)")
    return downloaded
