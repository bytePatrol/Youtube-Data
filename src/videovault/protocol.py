"""Binary stream and per-frame structures for VideoVault Format V1."""

from __future__ import annotations

import gzip
import hashlib
import math
import mimetypes
import os
import struct
import time
import zlib
from dataclasses import dataclass
from pathlib import Path

from . import __version__
from .constants import (
    COMPRESSION_GZIP,
    COMPRESSION_NONE,
    ENCRYPTION_NONE,
    FPS_DEN,
    FPS_NUM,
    HASH_SHA256,
    HEADER_DATA_BYTES,
    HEADER_ROWS,
    HEIGHT,
    INTERLEAVER_ID,
    LOGICAL_FRAME_BYTES,
    PACKET_PAYLOAD_BYTES,
    PROFILE_ID,
    RS_K,
    RS_N,
    WIDTH,
)


class ProtocolError(ValueError):
    """Raised when a VideoVault structure fails validation."""


MANIFEST_PREFIX = struct.Struct(">4sBBHII16sQQQIIBBBBHH32s32sHHHHQI")
PACKET_PREFIX = struct.Struct(">4sBBH16sIIQII12s")
TRAILER_PREFIX = struct.Struct(">4sBBHIIIII")
FRAME_PREFIX = struct.Struct(">4sBBHHH16sHHIIIIQQIIIHHHHHBBBB18s")

MANIFEST_FIXED_LENGTH = MANIFEST_PREFIX.size
PACKET_HEADER_LENGTH = PACKET_PREFIX.size + 4
TRAILER_LENGTH = TRAILER_PREFIX.size + 4

assert MANIFEST_FIXED_LENGTH == 156
assert PACKET_HEADER_LENGTH == 64
assert TRAILER_LENGTH == 32
assert FRAME_PREFIX.size + 4 == HEADER_DATA_BYTES


def crc32(data: bytes) -> int:
    return zlib.crc32(data) & 0xFFFFFFFF


@dataclass(frozen=True)
class Manifest:
    file_id: bytes
    created_ns: int
    original_size: int
    stored_size: int
    packet_count: int
    compression: int
    original_sha256: bytes
    stored_sha256: bytes
    filename: str
    mime_type: str
    encoder: str
    stream_length: int

    def pack(self) -> bytes:
        filename = self.filename.encode("utf-8")
        mime_type = self.mime_type.encode("utf-8")
        encoder = self.encoder.encode("utf-8")
        if any(len(value) > 0xFFFF for value in (filename, mime_type, encoder)):
            raise ValueError("manifest string exceeds 65,535 bytes")
        total_length = MANIFEST_FIXED_LENGTH + len(filename) + len(mime_type) + len(encoder) + 4
        prefix = MANIFEST_PREFIX.pack(
            b"VVM1", 1, 0, MANIFEST_FIXED_LENGTH, total_length, 0,
            self.file_id, self.created_ns, self.original_size, self.stored_size,
            PACKET_PAYLOAD_BYTES, self.packet_count, self.compression,
            ENCRYPTION_NONE, HASH_SHA256, 0, 1, PROFILE_ID,
            self.original_sha256, self.stored_sha256, len(filename),
            len(mime_type), len(encoder), 0, self.stream_length, 0,
        )
        body = prefix + filename + mime_type + encoder
        return body + struct.pack(">I", crc32(body))

    @classmethod
    def unpack_from(cls, data: bytes, offset: int = 0) -> tuple["Manifest", int]:
        if len(data) - offset < MANIFEST_FIXED_LENGTH + 4:
            raise ProtocolError("truncated manifest")
        fields = MANIFEST_PREFIX.unpack_from(data, offset)
        (
            magic, major, minor, fixed_length, total_length, flags, file_id,
            created_ns, original_size, stored_size, packet_payload_size,
            packet_count, compression, encryption, hash_id, _reserved_byte,
            volume_count, profile_id, original_sha, stored_sha, filename_len,
            mime_len, encoder_len, _reserved_short, stream_length, _reserved_int,
        ) = fields
        if (magic, major, minor) != (b"VVM1", 1, 0):
            raise ProtocolError("unsupported manifest magic or version")
        if fixed_length != MANIFEST_FIXED_LENGTH or flags != 0:
            raise ProtocolError("invalid V1 manifest header")
        if packet_payload_size != PACKET_PAYLOAD_BYTES:
            raise ProtocolError("unsupported packet payload size")
        if encryption != ENCRYPTION_NONE or hash_id != HASH_SHA256:
            raise ProtocolError("unsupported encryption or hash algorithm")
        if volume_count != 1 or profile_id != PROFILE_ID:
            raise ProtocolError("unsupported volume or encoding profile")
        expected_length = MANIFEST_FIXED_LENGTH + filename_len + mime_len + encoder_len + 4
        if total_length != expected_length or offset + total_length > len(data):
            raise ProtocolError("invalid manifest length")
        raw = data[offset : offset + total_length]
        expected_crc = struct.unpack_from(">I", raw, total_length - 4)[0]
        if crc32(raw[:-4]) != expected_crc:
            raise ProtocolError("manifest CRC mismatch")
        cursor = MANIFEST_FIXED_LENGTH
        try:
            filename = raw[cursor : cursor + filename_len].decode("utf-8")
            cursor += filename_len
            mime_type = raw[cursor : cursor + mime_len].decode("utf-8")
            cursor += mime_len
            encoder = raw[cursor : cursor + encoder_len].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ProtocolError("manifest contains invalid UTF-8") from exc
        manifest = cls(
            file_id=file_id,
            created_ns=created_ns,
            original_size=original_size,
            stored_size=stored_size,
            packet_count=packet_count,
            compression=compression,
            original_sha256=original_sha,
            stored_sha256=stored_sha,
            filename=filename,
            mime_type=mime_type,
            encoder=encoder,
            stream_length=stream_length,
        )
        return manifest, total_length


@dataclass(frozen=True)
class FrameHeader:
    file_id: bytes
    flags: int
    frame_index: int
    frame_count: int
    payload_length: int
    stream_offset: int
    stream_length: int
    payload_crc32: int
    compression: int
    first_packet: int = 0xFFFFFFFF
    last_packet: int = 0xFFFFFFFF

    def pack(self) -> bytes:
        prefix = FRAME_PREFIX.pack(
            b"VVF1", 1, 0, HEADER_DATA_BYTES, PROFILE_ID, self.flags,
            self.file_id, 0, 1, self.frame_index, self.frame_count,
            self.payload_length, LOGICAL_FRAME_BYTES, self.stream_offset,
            self.stream_length, self.first_packet, self.last_packet,
            self.payload_crc32, WIDTH, HEIGHT, HEADER_ROWS, FPS_NUM, FPS_DEN,
            RS_N, RS_K, INTERLEAVER_ID, self.compression, bytes(18),
        )
        return prefix + struct.pack(">I", crc32(prefix))

    @classmethod
    def unpack(cls, data: bytes) -> "FrameHeader":
        if len(data) != HEADER_DATA_BYTES:
            raise ProtocolError("invalid frame header length")
        if crc32(data[:-4]) != struct.unpack_from(">I", data, len(data) - 4)[0]:
            raise ProtocolError("frame header CRC mismatch")
        fields = FRAME_PREFIX.unpack(data[:-4])
        (
            magic, major, minor, header_length, profile_id, flags, file_id,
            volume_index, volume_count, frame_index, frame_count, payload_length,
            capacity, stream_offset, stream_length, first_packet, last_packet,
            payload_crc, width, height, header_rows, fps_num, fps_den, rs_n,
            rs_k, interleaver, compression, _reserved,
        ) = fields
        if (magic, major, minor) != (b"VVF1", 1, 0):
            raise ProtocolError("unsupported frame magic or version")
        expected = (
            header_length == HEADER_DATA_BYTES and profile_id == PROFILE_ID
            and volume_index == 0 and volume_count == 1
            and capacity == LOGICAL_FRAME_BYTES and width == WIDTH
            and height == HEIGHT and header_rows == HEADER_ROWS
            and fps_num == FPS_NUM and fps_den == FPS_DEN
            and rs_n == RS_N and rs_k == RS_K and interleaver == INTERLEAVER_ID
        )
        if not expected:
            raise ProtocolError("frame parameters do not match VV1-BALANCED")
        if payload_length > LOGICAL_FRAME_BYTES or frame_index >= frame_count:
            raise ProtocolError("invalid frame sequence or payload length")
        if stream_offset + payload_length > stream_length:
            raise ProtocolError("frame payload exceeds logical stream")
        return cls(
            file_id=file_id, flags=flags, frame_index=frame_index,
            frame_count=frame_count, payload_length=payload_length,
            stream_offset=stream_offset, stream_length=stream_length,
            payload_crc32=payload_crc, compression=compression,
            first_packet=first_packet, last_packet=last_packet,
        )


@dataclass(frozen=True)
class BuiltStream:
    data: bytes
    manifest: Manifest


def _pack_packet(file_id: bytes, index: int, count: int, offset: int, payload: bytes) -> bytes:
    flags = int(index == count - 1)
    prefix = PACKET_PREFIX.pack(
        b"VVP1", 1, flags, PACKET_HEADER_LENGTH, file_id, index, count,
        offset, len(payload), crc32(payload), bytes(12),
    )
    return prefix + struct.pack(">I", crc32(prefix)) + payload


def _unpack_packet(data: bytes, offset: int, manifest: Manifest) -> tuple[int, int, bytes, int]:
    if len(data) - offset < PACKET_HEADER_LENGTH:
        raise ProtocolError("truncated packet header")
    prefix = data[offset : offset + PACKET_HEADER_LENGTH - 4]
    expected_header_crc = struct.unpack_from(">I", data, offset + PACKET_HEADER_LENGTH - 4)[0]
    if crc32(prefix) != expected_header_crc:
        raise ProtocolError("packet header CRC mismatch")
    fields = PACKET_PREFIX.unpack(prefix)
    magic, version, flags, header_len, file_id, index, count, stored_offset, payload_len, payload_crc, _ = fields
    if magic != b"VVP1" or version != 1 or header_len != PACKET_HEADER_LENGTH:
        raise ProtocolError("unsupported packet header")
    if file_id != manifest.file_id or count != manifest.packet_count:
        raise ProtocolError("packet identity mismatch")
    if bool(flags & 1) != (index == count - 1):
        raise ProtocolError("packet final flag mismatch")
    payload_start = offset + PACKET_HEADER_LENGTH
    payload_end = payload_start + payload_len
    if payload_len > PACKET_PAYLOAD_BYTES or payload_end > len(data):
        raise ProtocolError("invalid packet payload length")
    payload = data[payload_start:payload_end]
    if crc32(payload) != payload_crc:
        raise ProtocolError(f"packet {index} payload CRC mismatch")
    return index, stored_offset, payload, payload_end


def build_stream(path: Path) -> BuiltStream:
    original = path.read_bytes()
    compressed = gzip.compress(original, compresslevel=6, mtime=0)
    if len(compressed) < len(original):
        stored = compressed
        compression = COMPRESSION_GZIP
    else:
        stored = original
        compression = COMPRESSION_NONE

    file_id = os.urandom(16)
    packet_count = max(1, math.ceil(len(stored) / PACKET_PAYLOAD_BYTES))
    packet_blobs = []
    for index in range(packet_count):
        start = index * PACKET_PAYLOAD_BYTES
        packet_blobs.append(_pack_packet(
            file_id, index, packet_count, start,
            stored[start : start + PACKET_PAYLOAD_BYTES],
        ))
    packets = b"".join(packet_blobs)
    mime_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    base = Manifest(
        file_id=file_id,
        created_ns=time.time_ns(),
        original_size=len(original),
        stored_size=len(stored),
        packet_count=packet_count,
        compression=compression,
        original_sha256=hashlib.sha256(original).digest(),
        stored_sha256=hashlib.sha256(stored).digest(),
        filename=path.name,
        mime_type=mime_type,
        encoder=f"videovault/{__version__}",
        stream_length=0,
    )
    provisional = base.pack()
    stream_length = len(provisional) * 2 + len(packets) + TRAILER_LENGTH
    manifest = Manifest(**{**base.__dict__, "stream_length": stream_length})
    manifest_bytes = manifest.pack()
    preceding = manifest_bytes + packets + manifest_bytes
    trailer_prefix = TRAILER_PREFIX.pack(
        b"VVE1", 1, 0, TRAILER_LENGTH, len(manifest_bytes), crc32(preceding),
        packet_count, struct.unpack(">I", manifest_bytes[-4:])[0], 0,
    )
    trailer = trailer_prefix + struct.pack(">I", crc32(trailer_prefix))
    stream = preceding + trailer
    if len(stream) != stream_length:
        raise AssertionError("logical stream length changed while packing")
    return BuiltStream(stream, manifest)


def recover_stream(stream: bytes) -> tuple[Manifest, bytes]:
    manifest, manifest_len = Manifest.unpack_from(stream, 0)
    if len(stream) != manifest.stream_length:
        raise ProtocolError("logical stream length mismatch")
    cursor = manifest_len
    pieces: dict[int, bytes] = {}
    for expected_index in range(manifest.packet_count):
        packet_index, stored_offset, payload, cursor = _unpack_packet(stream, cursor, manifest)
        if packet_index != expected_index:
            raise ProtocolError("packet index or order mismatch")
        if stored_offset in pieces:
            raise ProtocolError("duplicate packet offset")
        if stored_offset != expected_index * PACKET_PAYLOAD_BYTES:
            raise ProtocolError("packet offset or order mismatch")
        pieces[stored_offset] = payload

    second_raw = stream[cursor : cursor + manifest_len]
    second, second_len = Manifest.unpack_from(stream, cursor)
    if second_len != manifest_len or second_raw != stream[:manifest_len] or second != manifest:
        raise ProtocolError("manifest copies disagree")
    cursor += manifest_len
    if len(stream) - cursor != TRAILER_LENGTH:
        raise ProtocolError("invalid trailer position")
    trailer_prefix = stream[cursor : cursor + TRAILER_PREFIX.size]
    trailer_crc = struct.unpack_from(">I", stream, cursor + TRAILER_PREFIX.size)[0]
    if crc32(trailer_prefix) != trailer_crc:
        raise ProtocolError("trailer CRC mismatch")
    magic, version, flags, length, trailer_manifest_len, stream_crc, packet_count, manifest_crc, reserved = TRAILER_PREFIX.unpack(trailer_prefix)
    if (magic, version, flags, length, reserved) != (b"VVE1", 1, 0, TRAILER_LENGTH, 0):
        raise ProtocolError("invalid trailer")
    if trailer_manifest_len != manifest_len or packet_count != manifest.packet_count:
        raise ProtocolError("trailer metadata mismatch")
    if manifest_crc != struct.unpack(">I", stream[manifest_len - 4 : manifest_len])[0]:
        raise ProtocolError("trailer manifest CRC mismatch")
    if stream_crc != crc32(stream[:cursor]):
        raise ProtocolError("logical stream CRC mismatch")

    stored = b"".join(pieces[offset] for offset in sorted(pieces))
    if len(stored) != manifest.stored_size:
        raise ProtocolError("stored payload size mismatch")
    if hashlib.sha256(stored).digest() != manifest.stored_sha256:
        raise ProtocolError("stored payload SHA-256 mismatch")
    if manifest.compression == COMPRESSION_GZIP:
        try:
            original = gzip.decompress(stored)
        except (gzip.BadGzipFile, EOFError, zlib.error) as exc:
            raise ProtocolError("gzip decompression failed") from exc
    elif manifest.compression == COMPRESSION_NONE:
        original = stored
    else:
        raise ProtocolError("unsupported compression algorithm")
    if len(original) != manifest.original_size:
        raise ProtocolError("recovered file size mismatch")
    if hashlib.sha256(original).digest() != manifest.original_sha256:
        raise ProtocolError("recovered file SHA-256 mismatch")
    return manifest, original
