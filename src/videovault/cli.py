"""Command-line interface for the VideoVault proof of concept."""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from pathlib import Path

from .benchmark import benchmark_file
from .codec import decode_video, encode_file, inspect_video
from .constants import PROFILE_NAME


def _positive_crf(value: str) -> int:
    parsed = int(value)
    if not 0 <= parsed <= 51:
        raise argparse.ArgumentTypeError("CRF must be between 0 and 51")
    return parsed


def _ensure_output(path: Path, force: bool) -> None:
    if path.exists() and not force:
        raise FileExistsError(f"output exists (use --force): {path}")
    path.parent.mkdir(parents=True, exist_ok=True)


def _progress(message: str) -> None:
    print(message, file=sys.stderr)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="videovault", description="Resilient binary-over-video codec")
    sub = parser.add_subparsers(dest="command", required=True)

    encode = sub.add_parser("encode", help="encode a file as a VideoVault MP4")
    encode.add_argument("input", type=Path)
    encode.add_argument("-o", "--output", type=Path)
    encode.add_argument("--crf", type=_positive_crf, default=18)
    encode.add_argument("--preset", default="medium")
    encode.add_argument("--force", action="store_true")

    decode = sub.add_parser("decode", help="decode and verify a VideoVault MP4")
    decode.add_argument("input", type=Path)
    decode.add_argument("-o", "--output", type=Path)
    decode.add_argument("--force", action="store_true")

    verify = sub.add_parser("verify", help="fully decode and verify without writing a file")
    verify.add_argument("input", type=Path)

    inspect = sub.add_parser("inspect", help="inspect video and visual frame headers")
    inspect.add_argument("input", type=Path)

    benchmark = sub.add_parser("benchmark", help="run local H.264 transcode recovery tests")
    benchmark.add_argument("input", type=Path, help="arbitrary source file to encode")
    benchmark.add_argument("--crf", nargs="+", type=_positive_crf, default=[18, 23, 28, 32, 36, 40, 42, 44])
    benchmark.add_argument("--format", choices=("json", "csv"), default="json")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "encode":
            output = args.output or args.input.with_name(args.input.name + ".vv.mp4")
            _ensure_output(output, args.force)
            result = encode_file(args.input, output, crf=args.crf, preset=args.preset, progress=_progress)
            print(f"Encoded: {result.output}")
            print(f"Profile: {PROFILE_NAME}")
            print(f"Frames: {result.frames}")
            print(f"Logical stream: {result.stream_bytes:,} bytes")
            print(f"Original SHA-256: {result.manifest.original_sha256.hex()}")
            return 0

        if args.command == "inspect":
            print(json.dumps(inspect_video(args.input), indent=2, sort_keys=True))
            return 0

        if args.command == "benchmark":
            report = benchmark_file(args.input, args.crf, progress=_progress)
            if args.format == "json":
                print(json.dumps(report, indent=2, sort_keys=True))
            else:
                buffer = io.StringIO()
                fields = ("codec", "crf", "output_bytes", "success", "corrected_symbols", "corrected_codewords", "error")
                writer = csv.DictWriter(buffer, fieldnames=fields)
                writer.writeheader()
                writer.writerows(report["results"])
                print(buffer.getvalue(), end="")
            return 0

        if args.command == "decode":
            result = decode_video(
                args.input,
                args.output,
                use_manifest_name=args.output is None,
                force=args.force,
                progress=_progress,
            )
            print(f"Recovered: {result.output}")
        else:
            result = decode_video(args.input, None, progress=_progress)
            print("Recovery verification successful")
        print(f"Original SHA-256: {result.manifest.original_sha256.hex()}")
        print(f"Unique frames: {result.unique_frames}")
        print(f"Duplicate frames: {result.duplicate_frames}")
        print(f"Payload frames decoded: {result.payload_frames_decoded}")
        print(f"Duplicate payloads skipped: {result.payload_frames_skipped}")
        print(f"Invalid frames: {result.invalid_frames}")
        print(f"ECC corrected symbols: {result.corrected_symbols}")
        print("SHA-256 MATCH")
        return 0
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"videovault: error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
