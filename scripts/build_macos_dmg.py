#!/usr/bin/env python3
"""Build the standalone YouTube Data application and installer DMG."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from macos_signing import CodeObject, Signing, notarize, run, sign, sign_app, staple, verify


ROOT = Path(__file__).resolve().parents[1]
BUILD_ROOT = ROOT / "build" / "macos"
PYINSTALLER_DIST = BUILD_ROOT / "pyinstaller-dist"
PYINSTALLER_WORK = BUILD_ROOT / "pyinstaller-work"
STAGE = BUILD_ROOT / "dmg-stage"
MOUNT_ROOT = Path("/Volumes")
DIST = ROOT / "dist"
RELEASE_WORK = ROOT / "build" / "macos-release"
APP_NAME = "YouTube Data"
VOLUME_NAME = APP_NAME
BUNDLE_ID = "com.bytepatrol.youtubedata"
BACKGROUND_SIZE = (900, 560)


def project_version() -> str:
    with (ROOT / "pyproject.toml").open("rb") as handle:
        return str(tomllib.load(handle)["project"]["version"])


def font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    choices = [
        Path("/System/Library/Fonts/SFNS.ttf") if not bold else Path("/System/Library/Fonts/SFNS.ttf"),
        Path("/System/Library/Fonts/Helvetica.ttc"),
        Path("/Library/Fonts/Arial.ttf"),
    ]
    for choice in choices:
        if choice.exists():
            try:
                return ImageFont.truetype(str(choice), size=size, index=1 if bold else 0)
            except (OSError, ValueError):
                continue
    return ImageFont.load_default()


def centered_text(
    draw: ImageDraw.ImageDraw,
    y: int,
    text: str,
    text_font: ImageFont.ImageFont,
    fill: tuple[int, ...],
) -> None:
    box = draw.textbbox((0, 0), text, font=text_font)
    canvas_width = draw._image.width
    x = (canvas_width - (box[2] - box[0])) // 2
    draw.text((x, y), text, font=text_font, fill=fill)


def make_background(destination: Path) -> None:
    """Generate original drag-to-Applications Finder artwork."""
    scale = 2
    width, height = (value * scale for value in BACKGROUND_SIZE)
    image = Image.new("RGB", (width, height), "#f8fafc")
    pixels = image.load()
    for y in range(height):
        ratio = y / max(1, height - 1)
        for x in range(width):
            glow = max(0.0, 1.0 - (((x / width) - 0.5) ** 2 + ((y / height) - 0.47) ** 2) * 2.5)
            pixels[x, y] = (
                int(248 - 7 * ratio + 4 * glow),
                int(250 - 9 * ratio + 3 * glow),
                int(252 - 5 * ratio + 7 * glow),
            )

    panel = Image.new("RGBA", image.size, (0, 0, 0, 0))
    panel_draw = ImageDraw.Draw(panel)
    panel_box = tuple(value * scale for value in (68, 145, 832, 420))
    shadow_box = tuple(value + 14 * scale for value in panel_box)
    panel_draw.rounded_rectangle(shadow_box, radius=42 * scale, fill=(20, 28, 52, 55))
    panel = panel.filter(ImageFilter.GaussianBlur(18 * scale))
    image = Image.alpha_composite(image.convert("RGBA"), panel)

    gradient = Image.new("RGBA", image.size, (0, 0, 0, 0))
    gradient_pixels = gradient.load()
    left, top, right, bottom = panel_box
    for y in range(top, bottom + 1):
        vertical = (y - top) / max(1, bottom - top)
        for x in range(left, right + 1):
            horizontal = (x - left) / max(1, right - left)
            gradient_pixels[x, y] = (
                int(231 + 13 * horizontal),
                int(237 - 8 * vertical + 3 * horizontal),
                int(255 - 4 * horizontal),
                244,
            )
    mask = Image.new("L", image.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(panel_box, radius=42 * scale, fill=255)
    gradient.putalpha(mask)
    image = Image.alpha_composite(image, gradient)

    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle(panel_box, radius=42 * scale, outline=(207, 216, 240, 255), width=2 * scale)

    heading = "Drag YouTube Data into Applications to install"
    centered_text(draw, 64 * scale, heading, font(27 * scale, bold=True), (38, 42, 55, 255))

    arrow_color = (111, 105, 142, 205)
    draw.line(
        [(405 * scale, 277 * scale), (495 * scale, 277 * scale)],
        fill=arrow_color,
        width=5 * scale,
    )
    draw.line(
        [(474 * scale, 256 * scale), (495 * scale, 277 * scale), (474 * scale, 298 * scale)],
        fill=arrow_color,
        width=5 * scale,
        joint="curve",
    )

    centered_text(draw, 468 * scale, APP_NAME, font(38 * scale, bold=True), (23, 28, 42, 255))
    centered_text(
        draw,
        516 * scale,
        "Secure binary recovery through resilient video",
        font(16 * scale),
        (92, 99, 118, 255),
    )
    image.convert("RGB").resize(BACKGROUND_SIZE, Image.Resampling.LANCZOS).save(
        destination,
        format="PNG",
        optimize=True,
    )


def make_icon() -> Path:
    source = ROOT / "assets/macos/youtube-data-icon-1024.png"
    iconset = BUILD_ROOT / "YouTubeData.iconset"
    destination = ROOT / "assets/macos/YouTubeData.icns"
    if iconset.exists():
        shutil.rmtree(iconset)
    iconset.mkdir(parents=True)
    master = Image.open(source).convert("RGBA")
    entries = {
        "icon_16x16.png": 16,
        "icon_16x16@2x.png": 32,
        "icon_32x32.png": 32,
        "icon_32x32@2x.png": 64,
        "icon_128x128.png": 128,
        "icon_128x128@2x.png": 256,
        "icon_256x256.png": 256,
        "icon_256x256@2x.png": 512,
        "icon_512x512.png": 512,
        "icon_512x512@2x.png": 1024,
    }
    for filename, size in entries.items():
        master.resize((size, size), Image.Resampling.LANCZOS).save(iconset / filename)
    if destination.exists():
        destination.unlink()
    run("iconutil", "-c", "icns", "-o", destination, iconset)
    return destination


def validate_inputs() -> None:
    if sys.platform != "darwin" or platform.machine() != "arm64":
        raise SystemExit("This release builder requires Apple Silicon macOS.")
    required = [
        ROOT / "vendor/macos-arm64/bin/ffmpeg",
        ROOT / "vendor/macos-arm64/bin/ffprobe",
        ROOT / "vendor/macos-arm64/bin/deno",
        ROOT / "assets/macos/youtube-data-icon-1024.png",
        ROOT / "THIRD_PARTY_NOTICES.md",
    ]
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        raise SystemExit("Missing release inputs:\n" + "\n".join(missing))
    for helper in ("hdiutil", "iconutil", "codesign", "ditto", "osascript", "GetFileInfo", "SetFile", "xcrun"):
        if not shutil.which(helper):
            raise SystemExit(f"Required macOS build tool was not found: {helper}")


def build_app(version: str) -> Path:
    pyinstaller = Path(sys.executable).with_name("pyinstaller")
    if not pyinstaller.is_file():
        raise SystemExit(
            "PyInstaller is not installed in this Python environment. "
            "Install the distribution extra first."
        )
    run(
        "env",
        "YOUTUBE_DATA_DEFER_BUNDLE_SIGNING=1",
        pyinstaller,
        "--noconfirm",
        "--clean",
        "--distpath",
        PYINSTALLER_DIST,
        "--workpath",
        PYINSTALLER_WORK,
        ROOT / "packaging/macos/YouTubeData.spec",
    )
    app = PYINSTALLER_DIST / f"{APP_NAME}.app"
    plist_path = app / "Contents/Info.plist"
    with plist_path.open("rb") as handle:
        info = plistlib.load(handle)
    if info.get("CFBundleShortVersionString") != version or info.get("CFBundleIdentifier") != BUNDLE_ID:
        raise RuntimeError("The generated application metadata does not match the release configuration.")
    return app


def apply_custom_file_icon(target: Path, icon: Path) -> None:
    """Apply the product icon to a Finder file using native AppKit APIs."""
    icon_path = str(icon).replace("\\", "\\\\").replace('"', '\\"')
    target_path = str(target).replace("\\", "\\\\").replace('"', '\\"')
    script = f'''
use framework "AppKit"
set iconImage to current application's NSImage's alloc()'s initWithContentsOfFile:"{icon_path}"
if iconImage is missing value then error "Could not load the YouTube Data icon"
set didSet to current application's NSWorkspace's sharedWorkspace()'s setIcon:iconImage forFile:"{target_path}" options:0
if didSet is false then error "Could not apply the YouTube Data icon"
'''
    run("osascript", "-e", script)
    attributes = run("GetFileInfo", "-a", target, capture=True).stdout.strip()
    if "C" not in attributes:
        raise RuntimeError(f"Finder did not mark {target.name} as having a custom icon")


def configure_finder(mount_point: Path) -> None:
    escaped_name = VOLUME_NAME.replace('"', '\\"')
    script = f'''
tell application "Finder"
  tell disk "{escaped_name}"
    open
    set current view of container window to icon view
    set toolbar visible of container window to false
    set statusbar visible of container window to false
    set pathbar visible of container window to false
    set bounds of container window to {{100, 100, 1000, 660}}
    set theOptions to icon view options of container window
    set arrangement of theOptions to not arranged
    set icon size of theOptions to 128
    set text size of theOptions to 14
    set background picture of theOptions to file ".background:background.png"
    set position of item "{APP_NAME}.app" of container window to {{250, 285}}
    set position of item "Applications" of container window to {{650, 285}}
    update without registering applications
    delay 3
    close
  end tell
end tell
'''
    command = ["osascript", "-e", script]
    print("+", " ".join(command), flush=True)
    try:
        subprocess.run(command, check=True, text=True, timeout=20)
    except subprocess.TimeoutExpired:
        # On some Finder versions the Apple event does not acknowledge its
        # final window close even though the layout has already been saved.
        print("Finder layout command timed out after saving; continuing with .DS_Store validation.")
    run("sync")
    if not (mount_point / ".DS_Store").exists():
        raise RuntimeError("Finder did not save the disk image layout (.DS_Store is missing).")


def create_dmg(app: Path, icon: Path, final: Path) -> None:
    if STAGE.exists():
        shutil.rmtree(STAGE)
    STAGE.mkdir(parents=True)
    run("ditto", app, STAGE / app.name)
    (STAGE / ".background").mkdir()
    make_background(STAGE / ".background/background.png")
    shutil.copy2(icon, STAGE / ".VolumeIcon.icns")
    os.symlink("/Applications", STAGE / "Applications")

    read_write = BUILD_ROOT / "YouTube-Data-read-write.dmg"
    for path in (read_write, final):
        if path.exists():
            path.unlink()

    mount_conflict = MOUNT_ROOT / VOLUME_NAME
    if mount_conflict.exists():
        raise RuntimeError(f"Unmount the existing volume before building: {mount_conflict}")
    run(
        "hdiutil",
        "create",
        "-ov",
        "-format",
        "UDRW",
        "-fs",
        "HFS+",
        "-volname",
        VOLUME_NAME,
        "-srcfolder",
        STAGE,
        read_write,
    )
    attached = run(
        "hdiutil",
        "attach",
        "-readwrite",
        "-noverify",
        "-noautoopen",
        read_write,
        capture=True,
    )
    output = attached.stdout
    device_match = re.search(r"^(/dev/disk\d+)\b", output, re.MULTILINE)
    mount_match = re.search(r"(/Volumes/[^\n]+)$", output, re.MULTILINE)
    if not device_match or not mount_match:
        raise RuntimeError(f"Could not parse mounted disk image details:\n{output}")
    device = device_match.group(1)
    mount_point = Path(mount_match.group(1).strip())
    try:
        run("SetFile", "-a", "C", mount_point)
        configure_finder(mount_point)
    finally:
        run("hdiutil", "detach", device)

    run(
        "hdiutil",
        "convert",
        read_write,
        "-format",
        "UDZO",
        "-imagekey",
        "zlib-level=9",
        "-ov",
        "-o",
        final,
    )
    apply_custom_file_icon(final, icon)


def write_checksum(path: Path) -> Path:
    with path.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    checksum = path.with_suffix(path.suffix + ".sha256")
    checksum.write_text(f"{digest}  {path.name}\n", encoding="utf-8")
    return checksum


def create_resource_preserving_zip(dmg: Path) -> Path:
    """Wrap the DMG so its Finder custom-icon resource survives web transfer."""
    archive = dmg.with_suffix(".zip")
    if archive.exists():
        archive.unlink()
    command = [
        "ditto",
        "-c",
        "-k",
        "--sequesterRsrc",
        dmg.name,
        archive.name,
    ]
    print("+", " ".join(command), f"(in {dmg.parent})", flush=True)
    subprocess.run(command, check=True, cwd=dmg.parent)
    return archive


def create_app_archive(app: Path, archive: Path) -> Path:
    """Create a resource-preserving standalone application archive."""
    if archive.exists():
        archive.unlink()
    run(
        "ditto",
        "-c",
        "-k",
        "--sequesterRsrc",
        "--keepParent",
        app,
        archive,
    )
    return archive


def build_release(signing: Signing) -> None:
    validate_inputs()
    version = project_version()
    destination = DIST / f"{version}-distribution" if signing.team else DIST
    evidence = None
    output = destination
    if signing.team:
        if destination.exists():
            raise RuntimeError(f"Distribution output already exists: {destination}")
        RELEASE_WORK.mkdir(parents=True, exist_ok=True)
        evidence = Path(tempfile.mkdtemp(prefix=f"{version}-", dir=RELEASE_WORK))
        output = evidence / "staged-assets"
        print(f"Release evidence: {evidence}", flush=True)
    output.mkdir(parents=True, exist_ok=True)

    if BUILD_ROOT.exists():
        shutil.rmtree(BUILD_ROOT)
    BUILD_ROOT.mkdir(parents=True)
    DIST.mkdir(parents=True, exist_ok=True)

    print(f"Building {APP_NAME} {version} for Apple Silicon macOS", flush=True)
    icon = make_icon()
    app = build_app(version)
    sign_app(app, signing, evidence)
    if evidence is not None:
        submission_zip = create_app_archive(app, evidence / "app-submission.zip")
        notarize(submission_zip, "app", signing, evidence)
        staple(app)
        run("codesign", "--verify", "--deep", "--strict", "--verbose=2", app)
        run("spctl", "--assess", "--type", "execute", "--verbose=4", app)

    stem = f"YouTube-Data-{version}-arm64"
    dmg = output / f"{stem}.dmg"
    create_dmg(app, icon, dmg)
    sign(CodeObject(dmg), signing, runtime=False)
    if evidence is not None:
        verify(CodeObject(dmg), signing, runtime=False)
        notarize(dmg, "dmg", signing, evidence)
        staple(dmg)
        run("spctl", "--assess", "--type", "open", "--context", "context:primary-signature", "--verbose=4", dmg)
    verify(CodeObject(dmg), signing, runtime=False)
    run("hdiutil", "verify", dmg)

    archive = create_resource_preserving_zip(dmg)
    app_archive = create_app_archive(app, output / f"{stem}.app.zip")
    assets = [dmg, archive, app_archive]
    checksums = [write_checksum(asset) for asset in assets]
    if evidence is not None:
        output.rename(destination)
    print(f"\nApplication: {app}")
    for artifact in assets + checksums:
        print(destination / artifact.name)
    print(f"Signing: {signing.identity if signing.team else 'ad-hoc (development only)'}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--distribution", action="store_true", help="require Developer ID and notarization")
    args = parser.parse_args()
    signing = Signing.from_environment(distribution=args.distribution)
    lock_path = Path(tempfile.gettempdir()) / "youtube-data-macos-build.lock"
    with lock_path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise SystemExit("Another YouTube Data macOS build is already running on this host.") from exc
        build_release(signing)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
