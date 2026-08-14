from __future__ import annotations

import hashlib
import io
import os
import shutil
import sys
import tempfile
import unittest
import json
from pathlib import Path
from unittest.mock import patch

from videovault.codec import decode_video, encode_file
from videovault.constants import (
    CODEWORDS_PER_FRAME,
    ENCODED_FRAME_BYTES,
    HEADER_ROWS,
    LOGICAL_FRAME_BYTES,
    WIDTH,
)
from videovault.ecc import ECCError, decode_payload, encode_payload
from videovault.frame import decode_frame, decode_frame_payload, render_frame
from videovault.gui import benchmark_csv, parse_crfs
from videovault.protocol import FrameHeader, build_stream, crc32, recover_stream
from videovault.video import executable_path, require_ffmpeg
from videovault.youtube import download_youtube_video, require_ytdlp, validate_youtube_url
from videovault.ytdlp_update import YtDlpUpdateError, check_for_ytdlp_update, managed_ytdlp_path


class FormatTests(unittest.TestCase):
    @staticmethod
    def _update_opener(binary: bytes, *, advertised_digest: str | None = None):
        digest = advertised_digest or hashlib.sha256(binary).hexdigest()
        release_url = "https://api.github.com/repos/yt-dlp/yt-dlp-nightly-builds/releases/latest"
        sums_url = "https://downloads.example/SHA2-256SUMS"
        binary_url = "https://downloads.example/yt-dlp_macos"
        payloads = {
            release_url: json.dumps({
                "tag_name": "2026.08.13.123456",
                "assets": [
                    {"name": "SHA2-256SUMS", "browser_download_url": sums_url},
                    {"name": "yt-dlp_macos", "browser_download_url": binary_url},
                ],
            }).encode(),
            sums_url: f"{digest}  yt-dlp_macos\n".encode(),
            binary_url: binary,
        }

        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                self.close()

        def opener(request, *, timeout):
            return Response(payloads[request.full_url])

        return opener

    def test_ytdlp_managed_update_is_checksum_verified_and_rate_limited(self):
        binary = b"mock universal yt-dlp executable"
        with tempfile.TemporaryDirectory() as directory:
            support = Path(directory)
            result = check_for_ytdlp_update(
                force=True,
                support_directory=support,
                opener=self._update_opener(binary),
                now=lambda: 1_000_000.0,
                validator=lambda _path: "2026.08.13.123456",
            )
            self.assertEqual(result.status, "updated")
            self.assertEqual(result.path.read_bytes(), binary)
            self.assertEqual(managed_ytdlp_path(support), result.path)
            state = json.loads((support / "yt-dlp-update.json").read_text(encoding="utf-8"))
            self.assertEqual(state["sha256"], hashlib.sha256(binary).hexdigest())

            skipped = check_for_ytdlp_update(
                support_directory=support,
                opener=lambda *_args, **_kwargs: self.fail("rate-limited check used the network"),
                now=lambda: 1_000_001.0,
            )
            self.assertEqual(skipped.status, "skipped")
            self.assertEqual(skipped.path, result.path)

    def test_ytdlp_checksum_failure_preserves_previous_executable(self):
        with tempfile.TemporaryDirectory() as directory:
            support = Path(directory)
            previous = support / "tools" / "yt-dlp_macos"
            previous.parent.mkdir(parents=True)
            previous.write_bytes(b"known-good previous version")
            previous.chmod(0o755)
            with self.assertRaises(YtDlpUpdateError):
                check_for_ytdlp_update(
                    force=True,
                    support_directory=support,
                    opener=self._update_opener(b"tampered", advertised_digest="0" * 64),
                    validator=lambda _path: "should-not-run",
                )
            self.assertEqual(previous.read_bytes(), b"known-good previous version")

    def test_ytdlp_prefers_managed_runtime(self):
        with patch("videovault.youtube.managed_ytdlp_path", return_value=Path("/managed/yt-dlp_macos")):
            self.assertEqual(require_ytdlp(), "/managed/yt-dlp_macos")

    def test_youtube_url_validation_and_download_path(self):
        self.assertEqual(
            validate_youtube_url(" https://youtu.be/QfKcisDNqU4 "),
            "https://youtu.be/QfKcisDNqU4",
        )
        with self.assertRaises(ValueError):
            validate_youtube_url("https://example.com/watch?v=not-youtube")
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory)
            downloaded = destination / "VideoVault-test.f137.mp4"
            downloaded.write_bytes(b"test media")
            (destination / "downloaded-path.txt").write_text(str(downloaded) + "\n", encoding="utf-8")

            class FakeProcess:
                def __init__(self):
                    self.stdout = io.StringIO("[download] 100% of test media\n")

                @staticmethod
                def wait():
                    return 0

            messages: list[str] = []
            with (
                patch("videovault.youtube.require_ytdlp", return_value="/fake/yt-dlp"),
                patch("videovault.youtube.subprocess.Popen", return_value=FakeProcess()) as popen,
            ):
                result = download_youtube_video(
                    "https://www.youtube.com/watch?v=QfKcisDNqU4",
                    destination,
                    progress=messages.append,
                )
            self.assertEqual(result, downloaded)
            command = popen.call_args.args[0]
            self.assertIn("bv[width=1920][height=1080][vcodec^=avc1]", command)
            self.assertTrue(any("Downloaded YouTube rendition" in message for message in messages))

            with (
                patch("videovault.youtube.sys.frozen", True, create=True),
                patch(
                    "videovault.youtube.managed_ytdlp_path",
                    return_value=Path("/managed/yt-dlp_macos"),
                ),
                patch("videovault.youtube.subprocess.Popen", return_value=FakeProcess()) as managed_popen,
            ):
                download_youtube_video(
                    "https://www.youtube.com/watch?v=QfKcisDNqU4",
                    destination,
                )
            self.assertEqual(managed_popen.call_args.args[0][0], "/managed/yt-dlp_macos")

    def test_decode_can_save_embedded_filename_to_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            original, raster = self._single_frame_fixture(directory)
            output_directory = Path(directory) / "destination"
            with patch("videovault.codec.iter_raw_frames", return_value=iter([raster])):
                result = decode_video(
                    Path("temporary-youtube.mp4"),
                    None,
                    output_directory=output_directory,
                )
            expected = output_directory / "duplicate-source.bin"
            self.assertEqual(result.output, expected)
            self.assertEqual(expected.read_bytes(), original)

    def _single_frame_fixture(self, directory: str) -> tuple[bytes, bytes]:
        source = Path(directory) / "duplicate-source.bin"
        original = bytes(range(256)) * 8
        source.write_bytes(original)
        built = build_stream(source)
        header = FrameHeader(
            file_id=built.manifest.file_id,
            flags=15,
            frame_index=0,
            frame_count=1,
            payload_length=len(built.data),
            stream_offset=0,
            stream_length=len(built.data),
            payload_crc32=crc32(built.data),
            compression=built.manifest.compression,
        )
        return original, render_frame(header, built.data)

    def test_decoder_skips_duplicate_payload_work_after_header(self):
        with tempfile.TemporaryDirectory() as directory:
            original, raster = self._single_frame_fixture(directory)
            recovered = Path(directory) / "recovered.bin"
            with (
                patch("videovault.codec.iter_raw_frames", return_value=iter([raster] * 6)),
                patch("videovault.codec.decode_frame_payload", wraps=decode_frame_payload) as payload_decoder,
            ):
                result = decode_video(Path("unused.mp4"), recovered)
            self.assertEqual(recovered.read_bytes(), original)
            self.assertEqual(result.frames_seen, 6)
            self.assertEqual(result.unique_frames, 1)
            self.assertEqual(result.duplicate_frames, 5)
            self.assertEqual(result.payload_frames_decoded, 1)
            self.assertEqual(result.payload_frames_skipped, 5)
            self.assertEqual(payload_decoder.call_count, 1)

    def test_decoder_uses_later_duplicate_when_first_payload_is_uncorrectable(self):
        with tempfile.TemporaryDirectory() as directory:
            original, raster = self._single_frame_fixture(directory)
            damaged = bytearray(raster)
            row = 19
            for column in range(17):
                physical_index = column * CODEWORDS_PER_FRAME + row
                pixel_start = WIDTH * HEADER_ROWS + physical_index * 8
                for pixel in range(pixel_start, pixel_start + 8):
                    damaged[pixel] ^= 0xFF
            recovered = Path(directory) / "fallback.bin"
            with (
                patch("videovault.codec.iter_raw_frames", return_value=iter([bytes(damaged), raster])),
                patch("videovault.codec.decode_frame_payload", wraps=decode_frame_payload) as payload_decoder,
            ):
                result = decode_video(Path("unused.mp4"), recovered)
            self.assertEqual(recovered.read_bytes(), original)
            self.assertEqual(result.unique_frames, 1)
            self.assertEqual(result.invalid_frames, 1)
            self.assertEqual(payload_decoder.call_count, 2)

    @unittest.skipUnless(sys.platform == "darwin", "macOS executable discovery test")
    def test_macos_media_tools_resolve_without_homebrew_on_path(self):
        original_path = os.environ.get("PATH")
        original_ffmpeg = os.environ.pop("VIDEOVAULT_FFMPEG", None)
        original_ffprobe = os.environ.pop("VIDEOVAULT_FFPROBE", None)
        try:
            os.environ["PATH"] = "/usr/bin:/bin"
            ffmpeg, ffprobe = require_ffmpeg()
            self.assertTrue(Path(ffmpeg).is_file())
            self.assertTrue(Path(ffprobe).is_file())
            self.assertEqual(executable_path("ffmpeg"), ffmpeg)
        finally:
            if original_path is None:
                os.environ.pop("PATH", None)
            else:
                os.environ["PATH"] = original_path
            if original_ffmpeg is not None:
                os.environ["VIDEOVAULT_FFMPEG"] = original_ffmpeg
            if original_ffprobe is not None:
                os.environ["VIDEOVAULT_FFPROBE"] = original_ffprobe

    def test_gui_crf_parser_and_csv_report(self):
        self.assertEqual(parse_crfs("18, 23 23,42"), [18, 23, 42])
        with self.assertRaises(ValueError):
            parse_crfs("52")
        rendered = benchmark_csv({
            "results": [{
                "codec": "h264", "crf": 42, "output_bytes": 123,
                "success": True, "corrected_symbols": 7,
                "corrected_codewords": 2, "error": None,
            }]
        })
        self.assertIn("codec,crf,output_bytes", rendered)
        self.assertIn("h264,42,123,True,7,2", rendered)

    def test_exact_payload_geometry(self):
        self.assertEqual(CODEWORDS_PER_FRAME, 896)
        self.assertEqual(ENCODED_FRAME_BYTES, 228_480)
        self.assertEqual(LOGICAL_FRAME_BYTES, 199_808)

    def test_binary_stream_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "sample.txt"
            original = b"compressible VideoVault data\n" * 500
            source.write_bytes(original)
            built = build_stream(source)
            manifest, recovered = recover_stream(built.data)
            self.assertEqual(recovered, original)
            self.assertEqual(manifest.original_sha256, hashlib.sha256(original).digest())
            self.assertEqual(manifest.filename, "sample.txt")

    def test_interleaved_rs_corrects_sixteen_symbols_in_one_codeword(self):
        logical = bytes((index * 17 + 3) % 256 for index in range(2048))
        physical = bytearray(encode_payload(logical))
        row = 37
        for column in range(16):
            position = column * CODEWORDS_PER_FRAME + row
            physical[position] ^= 0xA5
        recovered, stats = decode_payload(bytes(physical), len(logical))
        self.assertEqual(recovered, logical)
        self.assertEqual(stats.corrected_symbols, 16)
        self.assertEqual(stats.corrected_codewords, 1)

    def test_interleaved_rs_rejects_seventeen_unknown_symbols(self):
        physical = bytearray(encode_payload(b"failure boundary"))
        row = 19
        for column in range(17):
            physical[column * CODEWORDS_PER_FRAME + row] ^= 0x5A
        with self.assertRaises(ECCError):
            decode_payload(bytes(physical), len(b"failure boundary"))

    def test_raw_frame_round_trip_with_luminance_shift(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "tiny.bin"
            original = bytes(range(256)) * 4
            source.write_bytes(original)
            built = build_stream(source)
            payload = built.data
            header = FrameHeader(
                file_id=built.manifest.file_id,
                flags=15,
                frame_index=0,
                frame_count=1,
                payload_length=len(payload),
                stream_offset=0,
                stream_length=len(payload),
                payload_crc32=crc32(payload),
                compression=built.manifest.compression,
            )
            raster = render_frame(header, payload)
            shifted = raster.translate(bytes(7 if value < 128 else 243 for value in range(256)))
            decoded = decode_frame(shifted)
            self.assertEqual(decoded.payload, payload)
            self.assertAlmostEqual(decoded.threshold, 125.0)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class VideoIntegrationTest(unittest.TestCase):
    def test_crf18_h264_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "random.bin"
            video = root / "random.vv.mp4"
            recovered = root / "recovered.bin"
            original = os.urandom(8192)
            source.write_bytes(original)
            encode_file(source, video, crf=18, preset="ultrafast")
            result = decode_video(video, recovered)
            self.assertEqual(recovered.read_bytes(), original)
            self.assertEqual(result.manifest.original_sha256, hashlib.sha256(original).digest())


if __name__ == "__main__":
    unittest.main()
