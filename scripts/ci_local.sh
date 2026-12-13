#!/bin/bash
set -euo pipefail

require_clean=no
if [[ $# -ne 0 ]]; then
    if [[ $# -ne 1 || "$1" != --require-clean ]]; then
        printf 'Usage: %s [--require-clean]\n' "$0" >&2
        exit 2
    fi
    require_clean=yes
fi

cd "$(dirname "$0")/.."
worktree=$(pwd -P)
commit=$(git rev-parse HEAD)
status=$(git status --porcelain --untracked-files=normal --ignore-submodules=none)
dirty=no
if [[ -n "$status" ]]; then
    dirty=yes
fi
printf 'Local CI: commit %s (dirty: %s)\n' "$commit" "$dirty"
if [[ "$require_clean" == yes && "$dirty" == yes ]]; then
    printf 'Local CI requires a clean worktree with --require-clean.\n%s\n' "$status" >&2
    exit 1
fi

for tool in ffmpeg ffprobe; do
    if ! command -v "$tool" >/dev/null || ! "$tool" -version >/dev/null; then
        printf 'Local CI requires a working %s on PATH.\n' "$tool" >&2
        exit 1
    fi
done

build_dir="$worktree/build/ci-local"
lock_dir="$build_dir/lock"
mkdir -p "$build_dir"
if ! mkdir "$lock_dir"; then
    printf 'Could not acquire the local CI lock at %s. Check for another run before removing a stale lock.\n' "$lock_dir" >&2
    exit 1
fi

run_dir=
cleanup() {
    if [[ -n "$run_dir" ]]; then
        rm -rf "$run_dir"
    fi
    rmdir "$lock_dir"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
run_dir=$(mktemp -d "$build_dir/run.XXXXXXXX")

unset PYTHONHOME PYTHONPATH

run_step() {
    local label=$1
    shift
    printf '\n%s\n' "$label"
    if ! "$@"; then
        printf 'Failed: %s\n' "$label" >&2
        return 1
    fi
}

validate_python() {
    local version=$1 interpreter=$2 installed_version
    local venv="$run_dir/venv-$version"
    local python="$venv/bin/python"

    installed_version=$("$interpreter" -c 'import sys; print(sys.version.split()[0])') || return 1
    if [[ "$installed_version" != "$version".* ]]; then
        printf 'Expected Python %s, but %s reports %s.\n' "$version" "$interpreter" "$installed_version" >&2
        return 1
    fi
    printf '\nPython %s (%s)\n' "$installed_version" "$interpreter"
    export PYTHONPYCACHEPREFIX="$run_dir/pycache-$version"

    run_step 'Create virtual environment' "$interpreter" -m venv "$venv" &&
        run_step 'Upgrade pip' "$python" -m pip --cache-dir "$build_dir/pip-cache" install --upgrade pip &&
        run_step 'Install editable package' "$python" -m pip --cache-dir "$build_dir/pip-cache" install -e . &&
        run_step 'Byte-compile source, scripts, and tests' "$python" -m compileall -q src scripts tests &&
        run_step 'Run unit and integration tests' "$python" -m unittest discover -s tests -v
}

results=()
exit_status=0
for version in 3.11 3.12 3.13; do
    if ! interpreter=$(command -v "python$version"); then
        if [[ "$version" == 3.12 ]]; then
            results+=("Python $version: SKIP (optional interpreter missing from PATH)")
        else
            results+=("Python $version: FAIL (required interpreter missing from PATH)")
            exit_status=1
        fi
    elif validate_python "$version" "$interpreter"; then
        results+=("Python $version: PASS")
    else
        results+=("Python $version: FAIL")
        exit_status=1
    fi
done

printf '\nLocal CI summary for %s (dirty: %s)\n' "$commit" "$dirty"
printf '  %s\n' "${results[@]}"
if [[ "$require_clean" == yes ]]; then
    final_commit=$(git rev-parse HEAD)
    final_status=$(git status --porcelain --untracked-files=normal --ignore-submodules=none)
    if [[ "$final_commit" != "$commit" || -n "$final_status" ]]; then
        printf 'Local CI failed because HEAD or the worktree changed during validation.\n' >&2
        exit_status=1
    fi
fi
exit "$exit_status"
