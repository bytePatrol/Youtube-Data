# Third-Party Notices

YouTube Data 0.4.0 includes the following third-party software in its macOS
distribution. The complete license texts are included in the application at
`Contents/Frameworks/licenses`.

## FFmpeg and FFprobe 9.0

The bundled Apple Silicon static executables are provided by
<https://ffmpeg.martin-riedl.de/> and were built with GPL components, including
libx264. They are distributed under GNU GPL version 3 or later. FFmpeg source
for the bundled release is available from
<https://ffmpeg.org/releases/ffmpeg-9.0.tar.xz>. The build configuration is
reported by running `ffmpeg -version` on the bundled executable.

Copyright (c) 2000-2026 the FFmpeg developers.

## yt-dlp 2026.07.04 and managed updates

The Python yt-dlp package bundled as the offline fallback is distributed under
The Unlicense. The application can subsequently download the official
`yt-dlp_macos` executable into the current user's Application Support folder.
That combined standalone executable includes GPLv3+ components and retains its
embedded third-party license notices. Source and matching release artifacts are
available from <https://github.com/yt-dlp/yt-dlp> and
<https://github.com/yt-dlp/yt-dlp-nightly-builds>.

## Deno 2.9.3

Deno is distributed under the MIT License. Source is available from
<https://github.com/denoland/deno>.

## Other Python dependencies

The application also contains its Python runtime, Tcl/Tk, Reed-Solomon support,
and transitive Python packages installed by the build environment. Their
package metadata and license files are retained inside the application bundle.
