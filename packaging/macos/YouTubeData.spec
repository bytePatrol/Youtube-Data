# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path

from PyInstaller.utils.hooks import collect_all


project_root = Path(SPECPATH).parents[1]

datas = [
    (str(project_root / "THIRD_PARTY_NOTICES.md"), "."),
    (str(project_root / "vendor/macos-arm64/licenses"), "licenses"),
]
binaries = [
    (str(project_root / "vendor/macos-arm64/bin/ffmpeg"), "bin"),
    (str(project_root / "vendor/macos-arm64/bin/ffprobe"), "bin"),
    (str(project_root / "vendor/macos-arm64/bin/deno"), "bin"),
]
hiddenimports = []

for package in ("yt_dlp", "yt_dlp_ejs"):
    package_datas, package_binaries, package_hiddenimports = collect_all(package)
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_hiddenimports

analysis = Analysis(
    [str(project_root / "packaging/macos/launcher.py")],
    pathex=[str(project_root / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=1,
)

pyz = PYZ(analysis.pure)

exe = EXE(
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="YouTube Data",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    argv_emulation=False,
    target_arch="arm64",
)

collection = COLLECT(
    exe,
    analysis.binaries,
    analysis.datas,
    strip=False,
    upx=False,
    name="YouTube Data",
)

app = BUNDLE(
    collection,
    name="YouTube Data.app",
    icon=str(project_root / "assets/macos/YouTubeData.icns"),
    bundle_identifier="com.bytepatrol.youtubedata",
    info_plist={
        "CFBundleDisplayName": "YouTube Data",
        "CFBundleName": "YouTube Data",
        "CFBundleShortVersionString": "0.4.0",
        "CFBundleVersion": "4",
        "LSApplicationCategoryType": "public.app-category.utilities",
        "LSMinimumSystemVersion": "12.0",
        "NSHighResolutionCapable": True,
        "NSPrincipalClass": "NSApplication",
    },
)
