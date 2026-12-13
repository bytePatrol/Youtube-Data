<div align="center">
  <img src="assets/macos/youtube-data-icon-1024.png" alt="YouTube Data icon" width="144">
  <h1>YouTube Data</h1>
  <p><strong>Encode any file as resilient H.264 video. Recover it locally or from an authorized YouTube copy. Verify every byte.</strong></p>

  [![Latest release](https://img.shields.io/github/v/release/bytePatrol/Youtube-Data?display_name=tag&sort=semver)](https://github.com/bytePatrol/Youtube-Data/releases/latest)
  [![macOS](https://img.shields.io/badge/macOS-12%2B-111111?logo=apple)](#install)
  [![Python](https://img.shields.io/badge/Python-3.11%2B-3776ab?logo=python&logoColor=white)](#command-line-interface)
  [![License](https://img.shields.io/badge/license-MIT-4c1)](LICENSE)
</div>

YouTube Data is an experimental binary-over-video codec and native-feeling macOS application. It turns a file into a self-describing sequence of grayscale video frames, protects the data with Reed–Solomon error correction, packages the result as a standard H.264 MP4, and refuses to report recovery unless the reconstructed file matches its embedded SHA-256 hash.

It includes the complete workflow: encode, inspect, stress-test, download an authorized YouTube rendition, decode, and cryptographically verify the recovered file.

> [!IMPORTANT]
> YouTube Data is a codec experiment, not a backup service. Video platforms can change codecs, policies, playback formats, and retention behavior at any time. Keep independent backups of important data and download only videos you own or are authorized to retrieve.

## See it in action

### Encode with live progress and diagnostics

![YouTube Data Encode interface](docs/images/youtube-data-encode.png)

### Recover directly from a YouTube URL

Paste an authorized video URL, choose a destination, and the app selects the intended 1080p H.264 rendition, downloads it into temporary storage, decodes it, verifies the original SHA-256, and removes the temporary video.

![YouTube Data YouTube Decode interface](docs/images/youtube-data-decode.png)

### Familiar drag-to-Applications installation

![YouTube Data macOS installer](docs/images/youtube-data-installer.png)

## What it can do

| Capability | What you get |
|---|---|
| **Encode any file** | Converts arbitrary binary input into a self-describing 1920×1080 H.264 MP4. |
| **Decode and verify** | Reconstructs the original filename and bytes, then requires an exact SHA-256 match before success. |
| **Recover from YouTube** | Accepts a YouTube URL in the GUI and automates rendition selection, download, temporary-file cleanup, decode, and verification. |
| **Correct video errors** | Uses spatially interleaved RS(255,223) payload protection plus repeated Reed–Solomon-protected frame headers. |
| **Handle platform duplicates** | Filters repeated frames by robust header index before expensive payload demodulation and ECC work. |
| **Inspect containers** | Reads media properties and visual frame headers without performing a complete payload recovery. |
| **Verify without writing** | Fully decodes and hashes a container while leaving the filesystem unchanged. |
| **Benchmark resilience** | Locally re-encodes at multiple H.264 CRF levels and exports recovery results as JSON or CSV. |
| **Follow every operation** | Runs work off the UI thread with a live-scrolling timestamped log, progress indicator, elapsed time, and full tracebacks. |
| **Stay compatible with YouTube** | Checks the official yt-dlp release channel, verifies the published checksum, launch-tests the update, and installs it atomically. |

## How recovery works

```mermaid
flowchart LR
    A["Original file"] --> B["Manifest + packets"]
    B --> C["Reed–Solomon ECC + interleaving"]
    C --> D["Grayscale VV1 frames"]
    D --> E["H.264 MP4"]
    E --> F["Local file or authorized YouTube rendition"]
    F --> G["Header validation + duplicate filtering"]
    G --> H["ECC decode + stream reconstruction"]
    H --> I{"SHA-256 and size match?"}
    I -->|Yes| J["Verified original file"]
    I -->|No| K["Recovery rejected"]
```

Verification is layered rather than dependent on a single checksum:

1. Reed–Solomon decoding and CRC validation protect each visual frame header.
2. RS(255,223) codewords correct errors in the payload raster.
3. Frame payload, packet, manifest, and trailer CRCs detect structural corruption.
4. Stored-stream SHA-256 validates the reconstructed encoded payload.
5. Original size and SHA-256 validate the final decompressed file.

The decoder never treats MP4 metadata as authoritative. Critical recovery metadata is carried inside the visual signal.

## Install

The packaged release targets **Apple Silicon Macs running macOS 12 or newer**.

1. Download the latest installer from [GitHub Releases](https://github.com/bytePatrol/Youtube-Data/releases/latest).
2. Open the DMG and drag **YouTube Data** into **Applications**.
3. Open YouTube Data from Applications.

The app bundle contains Python, FFmpeg, FFprobe, yt-dlp, Deno, and all required libraries. Homebrew and a separate Python installation are not required for normal use.

The release page includes SHA-256 checksum files for independent verification.

## Using the macOS app

The five tabs cover the complete lifecycle:

- **Encode** — select any input file, output MP4, H.264 CRF, and x264 preset.
- **Decode** — recover from a local MP4 or paste a YouTube URL; the output is verified automatically.
- **Verify** — perform complete recovery and integrity checks without writing the recovered file.
- **Inspect** — view codec/container information and robust visual header metadata quickly.
- **Benchmark** — test a canonical encode against a configurable set of local H.264 re-encodes.

Every long operation runs on a background thread. The lower pane provides a live timestamped log that can be copied or saved, while the status bar reports the current phase, progress, and elapsed time.

### Managed yt-dlp updates

YouTube extraction behavior changes frequently, so the packaged app checks the official yt-dlp release channel at most once every 24 hours. An update is accepted only after its published SHA-256 checksum matches and the executable passes a launch test. Installation is atomic, and the bundled version remains available as the offline fallback.

Use **YouTube Data → Check for yt-dlp Updates…** to check immediately. Set `YOUTUBE_DATA_DISABLE_YTDLP_AUTO_UPDATE=1` to disable background checks while retaining the manual command.

## Command-line interface

Developers can run the codec directly on macOS, Linux, or another platform with Python 3.11+, FFmpeg, and FFprobe:

```bash
git clone https://github.com/bytePatrol/Youtube-Data.git
cd Youtube-Data
python3 -m venv .venv
.venv/bin/pip install -e .
```

Examples:

```bash
# Encode a file. The default output is archive.zip.vv.mp4.
.venv/bin/videovault encode archive.zip

# Decode and restore the embedded filename.
.venv/bin/videovault decode archive.zip.vv.mp4

# Verify a complete recovery without writing the output.
.venv/bin/videovault verify archive.zip.vv.mp4

# Inspect MP4 properties and visual frame headers.
.venv/bin/videovault inspect archive.zip.vv.mp4

# Test recovery after several local H.264 transcodes.
.venv/bin/videovault benchmark archive.zip --crf 18 28 36 40 42 44 --format csv
```

FFmpeg and FFprobe are discovered from `PATH`, common Homebrew/MacPorts locations, or the packaged app. Custom paths can be supplied with `VIDEOVAULT_FFMPEG` and `VIDEOVAULT_FFPROBE`.

## VV1-BALANCED profile

| Property | Value |
|---|---:|
| Raster | 1920×1080 progressive grayscale |
| Source cadence | 1 frame per second |
| Upload container | H.264 in MP4, default libx264 CRF 18 |
| Header | Three RS-protected copies with calibration and finder patterns |
| Payload modulation | 1 bit per pixel, black = 0 and white = 1 |
| Payload ECC | Shortened RS(255,223), 32 parity bytes per codeword |
| Spatial protection | 896 codewords interleaved across every frame |
| Logical capacity | 199,808 bytes per source frame |
| Compression | Deterministic gzip when it reduces input size |
| Final authority | Original file size and SHA-256 |

The complete byte layout, frame geometry, correction model, and validation rules are defined in [the versioned format specification](docs/FORMAT_V1.md).

## Measured results

An 11.4 MB ZIP test produced 58 source frames. YouTube’s downloaded H.264 rendition contained 348 frames: 58 unique indexes and 290 cadence duplicates. The optimized decoder validated headers first, decoded only the 58 needed payloads, skipped 290 duplicate payloads, and reconstructed a byte-identical ZIP.

| Decoder | Payloads decoded | Duplicates skipped | Decode time | Result |
|---|---:|---:|---:|---|
| Original duplicate handling | 348 | 0 | 334.0 s | SHA-256 match |
| Header-first filtering | 58 | 290 | 57.28 s | SHA-256 match |

That test measured a **5.83× recovery speedup** on the same downloaded video. These are experimental results, not a guarantee about future platform processing. See [the experiments log](docs/EXPERIMENTS.md) for the methodology and local CRF destruction sweep.

## Build the macOS release

The release builder runs on Apple Silicon macOS. Large third-party executables are intentionally excluded from Git and downloaded by a checksum-pinned bootstrap step.

```bash
python3 scripts/bootstrap_macos_tools.py
/usr/local/bin/python3 -m venv .venv-build
.venv-build/bin/pip install -e '.[distribution]'
.venv-build/bin/python scripts/build_macos_dmg.py
```

Finished app, DMG, resource-preserving installer ZIP, and SHA-256 files are written to `dist/`. The DMG includes the branded Finder layout and custom icon. See [macOS packaging](packaging/macos/README.md) for Developer ID signing and notarization options.

## Testing

Run local CI from the repository root before submitting or merging changes.

```bash
./scripts/ci_local.sh --require-clean
```

This mode requires a clean worktree at the start and end of validation and the same commit at both checks. Staged changes, unstaged changes, and untracked files that Git does not ignore cause it to fail. For local iteration, run `./scripts/ci_local.sh` to allow a dirty worktree.

Put `python3.11`, `python3.13`, `ffmpeg` (with `libx264`), and `ffprobe` on PATH. The script also checks Python 3.12 when `python3.12` is available. Package installation needs access to the configured Python package index or a populated cache.

For each Python version, the script creates a fresh virtual environment under the current worktree's `build/ci-local/` directory, installs the package in editable mode, byte-compiles `src/`, `scripts/`, and `tests/`, and runs the full unittest suite. The suite includes an FFmpeg-backed H.264 round trip. The script reports the Git revision and worktree status and exits nonzero if a required check fails.

Hosted CI is manual-only and reserved for explicitly authorized runs.

## Current boundaries

- VV1 requires an exact 1920×1080 decoded raster; it does not yet rectify cropping, rotation, rescaling, or perspective transforms.
- V1 supports one volume and does not provide encryption or cross-frame parity.
- Recovery depends on obtaining a compatible H.264 rendition that preserves the binary raster closely enough for ECC.
- Benchmark transcodes are channel simulations, not exact models of any video platform.
- URL recovery is for videos you own or have explicit permission to download and must be used in accordance with applicable terms and law.

## Documentation

- [VV1 on-video format specification](docs/FORMAT_V1.md)
- [Experiments and performance results](docs/EXPERIMENTS.md)
- [macOS distribution and signing](packaging/macos/README.md)
- [Third-party software notices](THIRD_PARTY_NOTICES.md)

## License

YouTube Data source code is available under the [MIT License](LICENSE). Bundled third-party components retain their own licenses; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
