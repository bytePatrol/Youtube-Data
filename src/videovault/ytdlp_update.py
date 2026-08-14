"""Managed yt-dlp updates for the signed macOS application bundle."""

from __future__ import annotations

import hashlib
import json
import os
import ssl
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.request import Request, urlopen


APP_SUPPORT_NAME = "YouTube Data"
ASSET_NAME = "yt-dlp_macos"
DEFAULT_CHANNEL = "nightly"
CHECK_INTERVAL_SECONDS = 24 * 60 * 60
REPOSITORIES = {
    "stable": "yt-dlp/yt-dlp",
    "nightly": "yt-dlp/yt-dlp-nightly-builds",
}
_UPDATE_LOCK = threading.Lock()


class YtDlpUpdateError(RuntimeError):
    """Raised when a managed yt-dlp update cannot be safely installed."""


@dataclass(frozen=True)
class YtDlpUpdateResult:
    status: str
    version: str | None
    path: Path | None
    message: str


def default_support_directory() -> Path:
    override = os.environ.get("YOUTUBE_DATA_SUPPORT_DIR")
    if override:
        return Path(override).expanduser()
    return Path.home() / "Library" / "Application Support" / APP_SUPPORT_NAME


def managed_ytdlp_path(support_directory: Path | None = None) -> Path | None:
    path = (support_directory or default_support_directory()) / "tools" / "yt-dlp_macos"
    if path.is_file() and os.access(path, os.X_OK):
        return path
    return None


def _state_path(support_directory: Path) -> Path:
    return support_directory / "yt-dlp-update.json"


def _read_state(support_directory: Path) -> dict:
    try:
        value = json.loads(_state_path(support_directory).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def _write_state(support_directory: Path, state: dict) -> None:
    support_directory.mkdir(parents=True, exist_ok=True)
    destination = _state_path(support_directory)
    temporary = destination.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, destination)


def _default_opener(request: Request, *, timeout: int):
    try:
        import certifi
    except ImportError:
        context = ssl.create_default_context()
    else:
        context = ssl.create_default_context(cafile=certifi.where())
    return urlopen(request, timeout=timeout, context=context)


def _request_bytes(url: str, *, timeout: int = 30, opener=None) -> bytes:
    request = Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "YouTube-Data-yt-dlp-updater",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    open_request = opener or _default_opener
    with open_request(request, timeout=timeout) as response:
        return response.read()


def _release_assets(channel: str, *, opener=None) -> tuple[str, dict[str, str]]:
    repository = REPOSITORIES.get(channel)
    if repository is None:
        raise YtDlpUpdateError(f"unsupported yt-dlp update channel: {channel}")
    endpoint = f"https://api.github.com/repos/{repository}/releases/latest"
    try:
        release = json.loads(_request_bytes(endpoint, opener=opener))
        version = str(release["tag_name"])
        assets = {
            str(asset["name"]): str(asset["browser_download_url"])
            for asset in release["assets"]
            if isinstance(asset, dict) and asset.get("name") and asset.get("browser_download_url")
        }
    except (KeyError, TypeError, ValueError, OSError) as exc:
        raise YtDlpUpdateError(f"could not read the latest {channel} yt-dlp release") from exc
    for required in (ASSET_NAME, "SHA2-256SUMS"):
        if required not in assets:
            raise YtDlpUpdateError(f"the yt-dlp release is missing {required}")
    return version, assets


def _expected_checksum(payload: bytes, filename: str) -> str:
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise YtDlpUpdateError("the yt-dlp checksum manifest is not valid UTF-8") from exc
    for line in text.splitlines():
        fields = line.strip().split(maxsplit=1)
        if len(fields) == 2 and fields[1].lstrip("*") == filename:
            digest = fields[0].lower()
            if len(digest) == 64 and all(character in "0123456789abcdef" for character in digest):
                return digest
    raise YtDlpUpdateError(f"the checksum manifest does not contain {filename}")


def _file_checksum(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _validate_binary(path: Path) -> str:
    try:
        completed = subprocess.run(
            [str(path), "--version"],
            check=True,
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise YtDlpUpdateError("the downloaded yt-dlp executable failed its launch check") from exc
    version = completed.stdout.strip().splitlines()[0] if completed.stdout.strip() else ""
    if not version:
        raise YtDlpUpdateError("the downloaded yt-dlp executable did not report a version")
    return version


def _install_binary(downloaded: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    backup = destination.with_name(destination.name + ".previous")
    if backup.exists():
        backup.unlink()
    moved_previous = False
    try:
        if destination.exists():
            os.replace(destination, backup)
            moved_previous = True
        os.replace(downloaded, destination)
    except Exception:
        if moved_previous and backup.exists() and not destination.exists():
            os.replace(backup, destination)
        raise


def check_for_ytdlp_update(
    *,
    force: bool = False,
    channel: str = DEFAULT_CHANNEL,
    support_directory: Path | None = None,
    opener=None,
    now: Callable[[], float] = time.time,
    validator: Callable[[Path], str] = _validate_binary,
) -> YtDlpUpdateResult:
    """Install the latest checksum-verified macOS release outside the app bundle."""
    if os.environ.get("YOUTUBE_DATA_DISABLE_YTDLP_AUTO_UPDATE") == "1" and not force:
        return YtDlpUpdateResult("disabled", None, managed_ytdlp_path(support_directory), "Automatic yt-dlp updates are disabled")

    root = support_directory or default_support_directory()
    with _UPDATE_LOCK:
        state = _read_state(root)
        checked_at = float(state.get("last_checked", 0) or 0)
        current_path = managed_ytdlp_path(root)
        if not force and now() - checked_at < CHECK_INTERVAL_SECONDS:
            version = str(state.get("version")) if state.get("version") else None
            return YtDlpUpdateResult("skipped", version, current_path, "yt-dlp update check is not due yet")

        state["last_checked"] = now()
        state["channel"] = channel
        _write_state(root, state)
        try:
            latest_version, assets = _release_assets(channel, opener=opener)
            checksums = _request_bytes(assets["SHA2-256SUMS"], opener=opener)
            expected = _expected_checksum(checksums, ASSET_NAME)
        except Exception as exc:
            if isinstance(exc, YtDlpUpdateError):
                raise
            raise YtDlpUpdateError(f"yt-dlp update check failed: {exc}") from exc

        if (
            current_path is not None
            and state.get("version") == latest_version
            and state.get("sha256") == expected
            and _file_checksum(current_path) == expected
        ):
            state.update({"version": latest_version, "sha256": expected})
            _write_state(root, state)
            return YtDlpUpdateResult(
                "current",
                latest_version,
                current_path,
                f"yt-dlp {latest_version} is current ({channel})",
            )

        tools_directory = root / "tools"
        tools_directory.mkdir(parents=True, exist_ok=True)
        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                prefix="yt-dlp-",
                suffix=".download",
                dir=tools_directory,
                delete=False,
            ) as handle:
                temporary_path = Path(handle.name)
                handle.write(_request_bytes(assets[ASSET_NAME], timeout=120, opener=opener))
            actual = _file_checksum(temporary_path)
            if actual != expected:
                raise YtDlpUpdateError(
                    f"yt-dlp checksum mismatch: expected {expected}, downloaded {actual}"
                )
            temporary_path.chmod(0o755)
            reported_version = validator(temporary_path)
            destination = tools_directory / ASSET_NAME
            _install_binary(temporary_path, destination)
            temporary_path = None
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

        state.update(
            {
                "version": latest_version,
                "reported_version": reported_version,
                "sha256": expected,
                "installed_at": now(),
            }
        )
        _write_state(root, state)
        return YtDlpUpdateResult(
            "updated",
            latest_version,
            destination,
            f"Updated yt-dlp to {latest_version} ({channel})",
        )
