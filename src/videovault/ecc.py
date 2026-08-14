"""Reed-Solomon coding and the VV1 payload interleaver."""

from __future__ import annotations

from dataclasses import dataclass

from reedsolo import RSCodec, ReedSolomonError

from .constants import (
    CODEWORDS_PER_FRAME,
    ENCODED_FRAME_BYTES,
    HEADER_DATA_BYTES,
    HEADER_PARITY_BYTES,
    LOGICAL_FRAME_BYTES,
    RS_K,
    RS_N,
    RS_PARITY,
)


class ECCError(ValueError):
    """Raised when Reed-Solomon cannot recover a codeword."""


@dataclass(frozen=True)
class DecodeStats:
    corrected_symbols: int = 0
    corrected_codewords: int = 0


_payload_codec = RSCodec(RS_PARITY, nsize=RS_N)
_header_codec = RSCodec(HEADER_PARITY_BYTES)


def encode_header(data: bytes) -> bytes:
    if len(data) != HEADER_DATA_BYTES:
        raise ValueError(f"header data must be {HEADER_DATA_BYTES} bytes")
    encoded = bytes(_header_codec.encode(data))
    if len(encoded) != HEADER_DATA_BYTES + HEADER_PARITY_BYTES:
        raise AssertionError("unexpected header codeword length")
    return encoded


def decode_header(codeword: bytes) -> tuple[bytes, DecodeStats]:
    try:
        decoded, _corrected, positions = _header_codec.decode(codeword)
    except ReedSolomonError as exc:
        raise ECCError("uncorrectable frame header") from exc
    count = len(positions)
    return bytes(decoded), DecodeStats(count, int(count > 0))


def encode_payload(data: bytes) -> bytes:
    """Pad, RS-encode, and column-interleave one frame's logical payload."""
    if len(data) > LOGICAL_FRAME_BYTES:
        raise ValueError("frame payload exceeds logical capacity")
    padded = data + bytes(LOGICAL_FRAME_BYTES - len(data))
    physical = bytearray(ENCODED_FRAME_BYTES)
    for row in range(CODEWORDS_PER_FRAME):
        start = row * RS_K
        codeword = _payload_codec.encode(padded[start : start + RS_K])
        for column, value in enumerate(codeword):
            physical[column * CODEWORDS_PER_FRAME + row] = value
    return bytes(physical)


def decode_payload(physical: bytes, valid_length: int) -> tuple[bytes, DecodeStats]:
    """Reverse the interleaver and correct all 896 RS codewords."""
    if len(physical) != ENCODED_FRAME_BYTES:
        raise ValueError("invalid encoded payload length")
    if not 0 <= valid_length <= LOGICAL_FRAME_BYTES:
        raise ValueError("invalid logical payload length")

    logical = bytearray(LOGICAL_FRAME_BYTES)
    corrected_symbols = 0
    corrected_codewords = 0
    for row in range(CODEWORDS_PER_FRAME):
        codeword = bytes(
            physical[column * CODEWORDS_PER_FRAME + row]
            for column in range(RS_N)
        )
        try:
            decoded, _corrected, positions = _payload_codec.decode(codeword)
        except ReedSolomonError as exc:
            raise ECCError(f"uncorrectable payload codeword {row}") from exc
        count = len(positions)
        corrected_symbols += count
        corrected_codewords += int(count > 0)
        start = row * RS_K
        logical[start : start + RS_K] = decoded

    return bytes(logical[:valid_length]), DecodeStats(
        corrected_symbols, corrected_codewords
    )
