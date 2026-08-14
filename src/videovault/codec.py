"""High-level VideoVault encode, decode, verify, and inspect operations."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .constants import LOGICAL_FRAME_BYTES, PROFILE_NAME
from .ecc import DecodeStats
from .frame import DecodedFrame, FrameError, decode_frame_payload, extract_header, render_frame
from .protocol import BuiltStream, FrameHeader, Manifest, ProtocolError, build_stream, crc32, recover_stream
from .video import encode_mp4, iter_raw_frames, probe


Progress = Callable[[str], None]


@dataclass(frozen=True)
class EncodeResult:
    output: Path
    manifest: Manifest
    frames: int
    stream_bytes: int


@dataclass(frozen=True)
class DecodeResult:
    manifest: Manifest
    output: Path | None
    frames_seen: int
    unique_frames: int
    duplicate_frames: int
    payload_frames_decoded: int
    payload_frames_skipped: int
    invalid_frames: int
    corrected_symbols: int
    corrected_codewords: int


def _frame_flags(index: int, count: int, offset: int, length: int, stream_len: int) -> int:
    flags = 0
    if index == 0:
        flags |= 1 | 4
    if index == count - 1:
        flags |= 2 | 8
    return flags


def encode_file(
    source: Path,
    output: Path,
    *,
    crf: int = 18,
    preset: str = "medium",
    progress: Progress | None = None,
) -> EncodeResult:
    if not source.is_file():
        raise FileNotFoundError(source)
    built: BuiltStream = build_stream(source)
    frame_count = math.ceil(len(built.data) / LOGICAL_FRAME_BYTES)

    def frames():
        for index in range(frame_count):
            offset = index * LOGICAL_FRAME_BYTES
            payload = built.data[offset : offset + LOGICAL_FRAME_BYTES]
            header = FrameHeader(
                file_id=built.manifest.file_id,
                flags=_frame_flags(index, frame_count, offset, len(payload), len(built.data)),
                frame_index=index,
                frame_count=frame_count,
                payload_length=len(payload),
                stream_offset=offset,
                stream_length=len(built.data),
                payload_crc32=crc32(payload),
                compression=built.manifest.compression,
            )
            if progress:
                progress(f"Rendering frame {index + 1}/{frame_count}")
            yield render_frame(header, payload)

    encode_mp4(frames(), output, crf=crf, preset=preset)
    return EncodeResult(output, built.manifest, frame_count, len(built.data))


def _sum_stats(frames: list[DecodedFrame]) -> DecodeStats:
    return DecodeStats(
        corrected_symbols=sum(f.header_stats.corrected_symbols + f.payload_stats.corrected_symbols for f in frames),
        corrected_codewords=sum(f.header_stats.corrected_codewords + f.payload_stats.corrected_codewords for f in frames),
    )


def decode_video(
    source: Path,
    output: Path | None,
    *,
    use_manifest_name: bool = False,
    output_directory: Path | None = None,
    force: bool = False,
    progress: Progress | None = None,
) -> DecodeResult:
    if output is not None and output_directory is not None:
        raise ValueError("choose either an output file or output directory, not both")
    if use_manifest_name and output_directory is not None:
        raise ValueError("embedded-name output location is ambiguous")
    discovered: dict[int, DecodedFrame] = {}
    file_id: bytes | None = None
    expected_count: int | None = None
    frames_seen = 0
    duplicates = 0
    payload_frames_decoded = 0
    payload_frames_skipped = 0
    invalid: list[str] = []
    for video_index, raster in enumerate(iter_raw_frames(source)):
        frames_seen += 1
        try:
            header, threshold, header_stats = extract_header(raster)
        except FrameError as exc:
            invalid.append(f"video frame {video_index}: {exc}")
            if progress:
                progress(f"Video frame {video_index + 1}: invalid header, skipped")
            continue
        if file_id is None:
            file_id = header.file_id
            expected_count = header.frame_count
        if header.file_id != file_id or header.frame_count != expected_count:
            if progress:
                progress(f"Video frame {video_index + 1}: unrelated frame, skipped")
            continue
        existing = discovered.get(header.frame_index)
        if existing is not None:
            duplicates += 1
            payload_frames_skipped += 1
            if existing.header != header:
                raise ProtocolError(f"conflicting headers for frame {header.frame_index}")
            if progress:
                progress(
                    f"Video frame {video_index + 1}: duplicate data frame "
                    f"{header.frame_index + 1}/{header.frame_count}, payload skipped"
                )
            continue
        if progress:
            progress(
                f"Video frame {video_index + 1}: decoding data frame "
                f"{header.frame_index + 1}/{header.frame_count}"
            )
        try:
            decoded = decode_frame_payload(raster, header, threshold, header_stats)
        except FrameError as exc:
            invalid.append(f"video frame {video_index}: {exc}")
            continue
        payload_frames_decoded += 1
        discovered[header.frame_index] = decoded

    if expected_count is None:
        detail = f" ({invalid[0]})" if invalid else ""
        raise ProtocolError(f"no valid VideoVault frames found{detail}")
    missing = [index for index in range(expected_count) if index not in discovered]
    if missing:
        preview = ", ".join(map(str, missing[:10]))
        raise ProtocolError(f"missing {len(missing)} frame(s): {preview}")

    ordered = [discovered[index] for index in range(expected_count)]
    expected_offset = 0
    parts: list[bytes] = []
    declared_stream_length = ordered[0].header.stream_length
    declared_compression = ordered[0].header.compression
    for decoded in ordered:
        if (
            decoded.header.stream_length != declared_stream_length
            or decoded.header.compression != declared_compression
        ):
            raise ProtocolError("inconsistent frame metadata")
        if decoded.header.stream_offset != expected_offset:
            raise ProtocolError("non-contiguous logical frame offsets")
        parts.append(decoded.payload)
        expected_offset += len(decoded.payload)
    stream = b"".join(parts)
    if len(stream) != ordered[0].header.stream_length:
        raise ProtocolError("reassembled stream has the wrong length")
    manifest, original = recover_stream(stream)
    if manifest.file_id != file_id or manifest.compression != declared_compression:
        raise ProtocolError("frame and manifest identity mismatch")

    written: Path | None = output
    if output_directory is not None:
        written = output_directory / Path(manifest.filename).name
    elif written is None and use_manifest_name:
        written = source.with_name(Path(manifest.filename).name)
    if written is not None:
        if written.exists() and not force:
            raise FileExistsError(f"output exists (use --force): {written}")
        written.parent.mkdir(parents=True, exist_ok=True)
        written.write_bytes(original)
    stats = _sum_stats(ordered)
    return DecodeResult(
        manifest=manifest,
        output=written,
        frames_seen=frames_seen,
        unique_frames=len(ordered),
        duplicate_frames=duplicates,
        payload_frames_decoded=payload_frames_decoded,
        payload_frames_skipped=payload_frames_skipped,
        invalid_frames=len(invalid),
        corrected_symbols=stats.corrected_symbols,
        corrected_codewords=stats.corrected_codewords,
    )


def inspect_video(source: Path) -> dict:
    metadata = probe(source)
    headers: dict[int, FrameHeader] = {}
    invalid = 0
    for raster in iter_raw_frames(source):
        try:
            header, _threshold, _stats = extract_header(raster)
        except FrameError:
            invalid += 1
            continue
        headers.setdefault(header.frame_index, header)
    return {
        "profile": PROFILE_NAME if headers else None,
        "video": metadata,
        "valid_header_frames": len(headers),
        "invalid_header_frames": invalid,
        "frame_indexes": sorted(headers),
        "file_id": next(iter(headers.values())).file_id.hex() if headers else None,
        "declared_frame_count": next(iter(headers.values())).frame_count if headers else None,
        "declared_stream_bytes": next(iter(headers.values())).stream_length if headers else None,
    }
