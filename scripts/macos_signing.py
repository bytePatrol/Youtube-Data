"""Sign and notarize the staged macOS bundle and disk image."""

from __future__ import annotations

import json
import os
import plistlib
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID


MACH_O_MAGIC = {
    b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe",  # Mach-O 32-bit
    b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe",  # Mach-O 64-bit
    b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca",  # Universal
    b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca",  # Universal 64-bit
}
CODE_BUNDLES = {".app", ".appex", ".bundle", ".plugin", ".xpc"}
DENO_PATH = Path("Contents/Frameworks/bin/deno")
DENO_ENTITLEMENTS = {"com.apple.security.cs.allow-jit": True}


@dataclass(frozen=True)
class Signing:
    identity: str = "-"
    team: str = ""
    profile: str = ""

    @classmethod
    def from_environment(cls, *, distribution: bool) -> Signing:
        identity = os.environ.get("YOUTUBE_DATA_CODESIGN_IDENTITY", "").strip()
        profile = os.environ.get("YOUTUBE_DATA_NOTARY_PROFILE", "").strip()
        if not distribution and identity in {"", "-"} and not profile:
            return cls()
        match = re.fullmatch(r"Developer ID Application: .+ \(([A-Z0-9]{10})\)", identity)
        if not match or not profile:
            raise SystemExit(
                "Distribution requires a Developer ID Application identity in "
                "YOUTUBE_DATA_CODESIGN_IDENTITY and a keychain profile in "
                "YOUTUBE_DATA_NOTARY_PROFILE."
            )
        return cls(identity, match[1], profile)


@dataclass(frozen=True)
class CodeObject:
    path: Path
    version: str | None = None

    def arguments(self) -> tuple[str | Path, ...]:
        if self.version is not None:
            return "--bundle-version", self.version, self.path
        return (self.path,)


def run(*args: str | Path, capture: bool = False) -> subprocess.CompletedProcess[str]:
    command = [str(arg) for arg in args]
    print("+", " ".join(command), flush=True)
    return subprocess.run(command, check=True, text=True, capture_output=capture)


def is_mach_o(path: Path) -> bool:
    with path.open("rb") as handle:
        magic = handle.read(4)
    if magic not in MACH_O_MAGIC:
        return False
    # Java class files share the big-endian universal Mach-O magic.
    if magic == b"\xca\xfe\xba\xbe":
        return "Mach-O" in run("file", "-b", path, capture=True).stdout
    return True


def app_code(app: Path) -> list[CodeObject]:
    """Find real code paths without chasing PyInstaller's cross-links."""
    app = app.resolve(strict=True)
    contents = app / "Contents"
    code = [CodeObject(app)]
    for parent, directories, files in os.walk(contents, followlinks=False):
        for name in directories + files:
            path = Path(parent) / name
            if path.is_symlink():
                if not path.resolve(strict=True).is_relative_to(app):
                    raise RuntimeError(f"Symlink escapes the application bundle: {path}")
            elif path.is_dir() and path.suffix == ".framework":
                versions = path / "Versions"
                if not versions.exists():
                    code.append(CodeObject(path))
                    continue
                real_versions = sorted(p.name for p in versions.iterdir() if not p.is_symlink() and p.is_dir())
                if not real_versions:
                    raise RuntimeError(f"No framework version found in {path}")
                code.extend(CodeObject(path, version) for version in real_versions)
            elif path.is_dir() and path.suffix in CODE_BUNDLES:
                code.append(CodeObject(path))
            elif path.is_file() and is_mach_o(path):
                code.append(CodeObject(path))

    # Children must be signed before the containing bundle seals them.
    return sorted(code, key=lambda target: (-len(target.path.parts), target.path, target.version or ""))


def sign(target: CodeObject, signing: Signing, *, runtime: bool, entitlements: Path | None = None) -> None:
    command: list[str | Path] = ["codesign", "--force", "--sign", signing.identity]
    command += ["--timestamp" if signing.team else "--timestamp=none"]
    if runtime and signing.team:
        command += ["--options", "runtime"]
    if entitlements is not None:
        command += ["--entitlements", entitlements]
    run(*command, *target.arguments())


def verify(
    target: CodeObject,
    signing: Signing,
    *,
    runtime: bool,
    entitlements: dict[str, bool] | None = None,
) -> None:
    run("codesign", "--verify", "--strict", "--verbose=2", *target.arguments())
    if not signing.team:
        return
    details = run("codesign", "--display", "--verbose=4", *target.arguments(), capture=True).stderr
    lines = details.splitlines()
    print(details, end="", flush=True)
    if (
        f"Authority={signing.identity}" not in lines
        or f"TeamIdentifier={signing.team}" not in lines
        or not any(line.startswith("Timestamp=") for line in lines)
    ):
        raise RuntimeError(f"Expected Developer ID authority, team and timestamp on {target.path}")
    if runtime and not re.search(r"\bflags=0x[0-9a-f]+\([^)]*\bruntime\b", details):
        raise RuntimeError(f"Hardened Runtime missing from {target.path}")
    raw = run("codesign", "--display", "--entitlements", "-", "--xml", *target.arguments(), capture=True).stdout
    print(raw or "(no entitlements)", flush=True)
    actual = plistlib.loads(raw.encode()) if raw.strip() else {}
    if actual != (entitlements or {}):
        raise RuntimeError(f"Unexpected entitlements on {target.path}: {actual}")


def sign_app(app: Path, signing: Signing, evidence: Path | None) -> None:
    app = app.resolve(strict=True)
    code = app_code(app)
    deno = app / DENO_PATH
    deno_entitlements = None
    if evidence is not None:
        if CodeObject(deno) not in code:
            raise RuntimeError(f"Expected the bundled Deno executable at {DENO_PATH}")
        deno_entitlements = evidence / "deno-entitlements.plist"
        deno_entitlements.write_bytes(plistlib.dumps(DENO_ENTITLEMENTS))
        manifest = [
            {"path": str(target.path.relative_to(app)), "frameworkVersion": target.version}
            for target in code
        ]
        (evidence / "app-signing-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")

    for target in code:
        sign(target, signing, runtime=True, entitlements=deno_entitlements if target.path == deno else None)
    run("codesign", "--verify", "--deep", "--strict", "--verbose=2", app)
    for target in code:
        verify(target, signing, runtime=True, entitlements=DENO_ENTITLEMENTS if target.path == deno else None)


def notary_command(evidence: Path, name: str, *args: str | Path) -> Path:
    result = evidence / f"{name}.json"
    stderr = evidence / f"{name}.stderr.log"
    command = ["xcrun", "notarytool", *(str(arg) for arg in args)]
    print("+", " ".join(command), flush=True)
    with result.open("w") as output, stderr.open("w") as errors:
        completed = subprocess.run(command, stdout=output, stderr=errors, check=False)
    if completed.returncode:
        raise RuntimeError(f"notarytool {args[0]} exited {completed.returncode}. See {result} and {stderr}.")
    return result


def notarize(path: Path, label: str, signing: Signing, evidence: Path) -> None:
    profile = ("--keychain-profile", signing.profile)
    submitted = notary_command(evidence, f"{label}-submission", "submit", path, *profile, "--output-format", "json")
    # Capture the ID before waiting, so a timeout leaves a recoverable submission.
    submission = str(UUID(json.loads(submitted.read_text())["id"]))
    print(f"Apple notarization submission for {label}: {submission}", flush=True)
    result = notary_command(
        evidence, f"{label}-notary-result", "wait", submission, *profile, "--timeout", "30m", "--output-format", "json",
    )
    log = notary_command(evidence, f"{label}-notary-log", "log", submission, *profile)
    response = json.loads(result.read_text())
    report = json.loads(log.read_text())
    if response["id"] != submission or report["jobId"] != submission:
        raise RuntimeError(f"Notarization evidence does not match submission {submission}. See {result} and {log}.")
    if response["status"] != "Accepted" or report["status"] != "Accepted":
        raise RuntimeError(f"Notarization status for {submission}: {response['status']}. See {log}.")
    if report["issues"]:
        raise RuntimeError(f"Notarization log for {submission} contains issues. Review {log} before proceeding.")


def staple(path: Path) -> None:
    run("xcrun", "stapler", "staple", path)
    run("xcrun", "stapler", "validate", path)
