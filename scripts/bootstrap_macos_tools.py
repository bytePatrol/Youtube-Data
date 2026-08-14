#!/usr/bin/env python3
"""Download checksum-pinned macOS build tools into the local vendor directory."""

from __future__ import annotations

import hashlib
import io
import os
import platform
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DESTINATION = ROOT / "vendor" / "macos-arm64" / "bin"


@dataclass(frozen=True)
class ToolArchive:
    name: str
    url: str
    sha256: str
    member: str
    version_argument: str


ARCHIVES = (
    ToolArchive(
        name="ffmpeg",
        url="https://ffmpeg.martin-riedl.de/download/macos/arm64/1785863997_9.0/ffmpeg.zip",
        sha256="5267ef149ee0d208057a1b316aac079b661b0476574dee5da7d225769773c603",
        member="ffmpeg",
        version_argument="-version",
    ),
    ToolArchive(
        name="ffprobe",
        url="https://ffmpeg.martin-riedl.de/download/macos/arm64/1785863997_9.0/ffprobe.zip",
        sha256="7778fbb533fb60d3336cbd9a9e51eced71658f020b570c7203590c1c41d42f50",
        member="ffprobe",
        version_argument="-version",
    ),
    ToolArchive(
        name="deno",
        url="https://github.com/denoland/deno/releases/download/v2.9.3/deno-aarch64-apple-darwin.zip",
        sha256="1b2972f7ceb6df28d9600eab18d423bebb9aa18db02f01d7eb37a5b501482203",
        member="deno",
        version_argument="--version",
    ),
)


def download(archive: ToolArchive) -> bytes:
    request = urllib.request.Request(
        archive.url,
        headers={"User-Agent": "YouTube-Data-build-bootstrap/1"},
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        payload = response.read()
    actual = hashlib.sha256(payload).hexdigest()
    if actual != archive.sha256:
        raise RuntimeError(
            f"checksum mismatch for {archive.name}: expected {archive.sha256}, got {actual}"
        )
    return payload


def install(archive: ToolArchive, payload: bytes) -> Path:
    with zipfile.ZipFile(io.BytesIO(payload)) as bundle:
        candidates = [name for name in bundle.namelist() if Path(name).name == archive.member]
        if len(candidates) != 1:
            raise RuntimeError(f"could not identify {archive.member} in {archive.url}")
        executable = bundle.read(candidates[0])

    DESTINATION.mkdir(parents=True, exist_ok=True)
    target = DESTINATION / archive.name
    with tempfile.NamedTemporaryFile(dir=DESTINATION, delete=False) as temporary:
        temporary.write(executable)
        temporary_path = Path(temporary.name)
    temporary_path.chmod(temporary_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    os.replace(temporary_path, target)
    return target


def main() -> int:
    if sys.platform != "darwin" or platform.machine() != "arm64":
        raise SystemExit("This bootstrap targets Apple Silicon macOS.")
    if shutil.which("xattr") is None:
        raise SystemExit("Required macOS tool not found: xattr")

    for archive in ARCHIVES:
        print(f"Downloading {archive.name}...", flush=True)
        target = install(archive, download(archive))
        launch = subprocess.run(
            [target, archive.version_argument],
            check=False,
            capture_output=True,
            text=True,
        )
        if launch.returncode != 0:
            target.unlink(missing_ok=True)
            raise RuntimeError(f"{archive.name} failed its launch check")
        subprocess.run(
            ["xattr", "-d", "com.apple.quarantine", target],
            check=False,
            capture_output=True,
        )
        print(f"Installed {target.relative_to(ROOT)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
