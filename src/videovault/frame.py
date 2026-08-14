"""Render and extract the visual VideoVault V1 frame raster."""

from __future__ import annotations

import struct
from dataclasses import dataclass

from .constants import (
    CALIBRATION,
    ENCODED_FRAME_BYTES,
    HEADER_CODEWORD_BYTES,
    HEADER_COPIES,
    HEADER_ROWS,
    HEIGHT,
    MODULE_SIZE,
    WIDTH,
)
from .ecc import DecodeStats, ECCError, decode_header, decode_payload, encode_header, encode_payload
from .protocol import FrameHeader, ProtocolError, crc32


class FrameError(ValueError):
    """Raised when a raster is not a valid or recoverable VV1 frame."""


PIXEL_LOOKUP = tuple(
    bytes(255 if value & (1 << shift) else 0 for shift in range(7, -1, -1))
    for value in range(256)
)


@dataclass(frozen=True)
class DecodedFrame:
    header: FrameHeader
    payload: bytes
    threshold: float
    header_stats: DecodeStats
    payload_stats: DecodeStats


def _set_module(frame: bytearray, module_x: int, module_y: int, white: bool) -> None:
    value = 255 if white else 0
    row_bytes = bytes([value]) * MODULE_SIZE
    x = module_x * MODULE_SIZE
    y = module_y * MODULE_SIZE
    for dy in range(MODULE_SIZE):
        start = (y + dy) * WIDTH + x
        frame[start : start + MODULE_SIZE] = row_bytes


def _finder_is_white(row: int, column: int, right: bool) -> bool:
    if row in (0, 15) or column in (0, 15):
        value = False
    elif row in (1, 2, 3, 12, 13, 14) or column in (1, 2, 3, 12, 13, 14):
        value = True
    else:
        value = False
    if right and (row, column) == (14, 14):
        value = not value
    return value


def _render_finders(frame: bytearray) -> None:
    for row in range(16):
        for column in range(16):
            _set_module(frame, column, row, _finder_is_white(row, column, False))
            _set_module(frame, 224 + column, row, _finder_is_white(row, column, True))


def _bits(data: bytes):
    for value in data:
        for shift in range(7, -1, -1):
            yield bool(value & (1 << shift))


def render_frame(header: FrameHeader, payload: bytes) -> bytes:
    if len(payload) != header.payload_length:
        raise ValueError("payload length does not match frame header")
    if crc32(payload) != header.payload_crc32:
        raise ValueError("payload CRC does not match frame header")

    frame = bytearray(WIDTH * HEIGHT)
    _render_finders(frame)
    codeword = encode_header(header.pack())
    robust_data = CALIBRATION + codeword * HEADER_COPIES
    if len(robust_data) != 416:
        raise AssertionError("robust header region must be exactly 416 bytes")
    for index, white in enumerate(_bits(robust_data)):
        module_x = 16 + (index % 208)
        module_y = index // 208
        _set_module(frame, module_x, module_y, white)

    physical = encode_payload(payload)
    payload_pixels = b"".join(PIXEL_LOOKUP[value] for value in physical)
    if len(payload_pixels) != WIDTH * (HEIGHT - HEADER_ROWS):
        raise AssertionError("payload raster length mismatch")
    frame[WIDTH * HEADER_ROWS :] = payload_pixels
    return bytes(frame)


def _module_means(frame: bytes) -> list[float]:
    means: list[float] = []
    for module_y in range(16):
        for center_column in range(208):
            module_x = 16 + center_column
            x = module_x * MODULE_SIZE
            y = module_y * MODULE_SIZE
            total = 0
            for dy in range(MODULE_SIZE):
                start = (y + dy) * WIDTH + x
                total += sum(frame[start : start + MODULE_SIZE])
            means.append(total / (MODULE_SIZE * MODULE_SIZE))
    return means


def _bytes_from_levels(levels: list[float], threshold: float) -> bytes:
    if len(levels) % 8:
        raise ValueError("level count is not byte aligned")
    output = bytearray(len(levels) // 8)
    for index in range(len(output)):
        value = 0
        base = index * 8
        for bit in range(8):
            value |= int(levels[base + bit] >= threshold) << (7 - bit)
        output[index] = value
    return bytes(output)


def extract_header(frame: bytes) -> tuple[FrameHeader, float, DecodeStats]:
    if len(frame) != WIDTH * HEIGHT:
        raise FrameError(f"expected a {WIDTH}x{HEIGHT} grayscale frame")
    means = _module_means(frame)
    calibration_levels = means[: len(CALIBRATION) * 8]
    expected = list(_bits(CALIBRATION))
    black = [level for level, white in zip(calibration_levels, expected) if not white]
    white = [level for level, white in zip(calibration_levels, expected) if white]
    black_mean = sum(black) / len(black)
    white_mean = sum(white) / len(white)
    if white_mean - black_mean < 32:
        raise FrameError("header calibration contrast is too low")
    threshold = (black_mean + white_mean) / 2
    encoded_region = _bytes_from_levels(means[len(CALIBRATION) * 8 :], threshold)

    valid: list[tuple[FrameHeader, bytes, DecodeStats]] = []
    for copy_index in range(HEADER_COPIES):
        start = copy_index * HEADER_CODEWORD_BYTES
        codeword = encoded_region[start : start + HEADER_CODEWORD_BYTES]
        try:
            data, stats = decode_header(codeword)
            header = FrameHeader.unpack(data)
        except (ECCError, ProtocolError, ValueError):
            continue
        valid.append((header, data, stats))
    if not valid:
        raise FrameError("all three frame-header copies are invalid")
    if any(data != valid[0][1] for _header, data, _stats in valid[1:]):
        raise FrameError("valid frame-header copies disagree")
    total_stats = DecodeStats(
        corrected_symbols=sum(item[2].corrected_symbols for item in valid),
        corrected_codewords=sum(item[2].corrected_codewords for item in valid),
    )
    return valid[0][0], threshold, total_stats


def _extract_physical_payload(frame: bytes, threshold: float) -> bytes:
    pixels = memoryview(frame)[WIDTH * HEADER_ROWS :]
    if len(pixels) != ENCODED_FRAME_BYTES * 8:
        raise FrameError("invalid payload raster size")
    physical = bytearray(ENCODED_FRAME_BYTES)
    for index in range(ENCODED_FRAME_BYTES):
        base = index * 8
        value = 0
        value |= int(pixels[base] >= threshold) << 7
        value |= int(pixels[base + 1] >= threshold) << 6
        value |= int(pixels[base + 2] >= threshold) << 5
        value |= int(pixels[base + 3] >= threshold) << 4
        value |= int(pixels[base + 4] >= threshold) << 3
        value |= int(pixels[base + 5] >= threshold) << 2
        value |= int(pixels[base + 6] >= threshold) << 1
        value |= int(pixels[base + 7] >= threshold)
        physical[index] = value
    return bytes(physical)


def decode_frame_payload(
    frame: bytes,
    header: FrameHeader,
    threshold: float,
    header_stats: DecodeStats,
) -> DecodedFrame:
    """Decode payload pixels using an already validated robust frame header."""
    physical = _extract_physical_payload(frame, threshold)
    try:
        payload, payload_stats = decode_payload(physical, header.payload_length)
    except ECCError as exc:
        raise FrameError(str(exc)) from exc
    if crc32(payload) != header.payload_crc32:
        raise FrameError("frame payload CRC mismatch after ECC")
    return DecodedFrame(header, payload, threshold, header_stats, payload_stats)


def decode_frame(frame: bytes) -> DecodedFrame:
    """Decode a complete frame; useful when duplicate filtering is not needed."""
    header, threshold, header_stats = extract_header(frame)
    return decode_frame_payload(frame, header, threshold, header_stats)
