# macOS distribution

The release builder creates a self-contained Apple Silicon application and a
drag-to-Applications disk image. Recipients do not need Python, Homebrew,
FFmpeg, FFprobe, yt-dlp, or Deno installed.

## Build

Run from the repository root on Apple Silicon macOS:

```bash
python3 scripts/bootstrap_macos_tools.py
/usr/local/bin/python3 -m venv .venv-build
.venv-build/bin/pip install -e '.[distribution]'
.venv-build/bin/python scripts/build_macos_dmg.py
```

The finished artifacts are written to `dist/`, including SHA-256 checksums. The
DMG receives the YouTube Data logo as its Finder icon. A resource-preserving ZIP
is also generated; distribute that ZIP when hosting the installer on the web so
the DMG's custom icon metadata survives download and extraction.
The bootstrap downloads the pinned FFmpeg 9.0, FFprobe 9.0, and Deno 2.9.3
archives, verifies their SHA-256 checksums, and installs them into the ignored
local `vendor/macos-arm64/bin` directory. The binaries are intentionally not
stored in Git. The release build uses the icon source in `assets/macos`.

## Signing and notarization

Without environment variables, the builder applies ad-hoc signatures for
local testing. For public distribution, follow the preflight and release gates
in the [Apple signing and notarization policy](../../docs/APPLE_SIGNING_AND_NOTARIZATION.md).
Provide a Developer ID Application identity and a `notarytool` Keychain profile:

```bash
YOUTUBE_DATA_CODESIGN_IDENTITY='Developer ID Application: Example (ABCD123456)' \
YOUTUBE_DATA_NOTARY_PROFILE='YouTubeData-Notary' \
.venv-build/bin/python scripts/build_macos_dmg.py --distribution
```

Supplying signing settings opts in to distribution and requires both variables.
The builder signs the nested code inside-out, verifies the signatures, and
submits and staples the app before packaging it in the DMG. The signed DMG gets
its own notarization ticket. The builder exports the final DMG and ZIPs to
`dist/<version>-distribution/` after those steps succeed. Notary results, logs,
and the signing manifest are saved per attempt under `build/macos-release/`.
The Developer ID private key and notary credentials stay in Keychain.

Deno uses `com.apple.security.cs.allow-jit` for V8's JIT compilation. The builder
applies it only to the bundled Deno executable. The app launcher, bundled Python
and its native extensions, FFmpeg, and FFprobe require no runtime exceptions.

The current build targets Apple Silicon and macOS 12 or newer.

## yt-dlp updates

The signed application bundle is immutable. On launch, YouTube Data checks the
official yt-dlp nightly release at most once every 24 hours and stores a
checksum-verified standalone executable in the current user's Application
Support directory. The update is launch-tested and installed atomically, so an
offline check, interrupted download, invalid checksum, or invalid executable
leaves the existing runtime intact. A manual check is available in the
application menu, and the bundled Python yt-dlp package remains the fallback.
