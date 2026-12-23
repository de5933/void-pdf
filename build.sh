#!/usr/bin/env bash
# Build a one-folder PDFEditor bundle with PyInstaller.
#
#   ./build.sh            Windows .exe  (from Git Bash/MSYS on Windows, or from WSL)
#   ./build.sh --linux    native Linux bundle (default on plain Linux)
#   ./build.sh --clean    remove build output first
#
# PyInstaller can't cross-compile: a Windows .exe has to be built by Windows Python.
# From WSL the sources are copied to a Windows temp folder, built there with the
# Windows Python, and the result is copied back to dist/windows/PDFEditor/.
set -euo pipefail

PY_VERSION="3.12"
# Windows staging folder under %LOCALAPPDATA% (override to build alongside a copy that's in use).
STAGE="${PDFEDITOR_BUILD_DIR:-PDFEditor-build}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

TARGET=""
CLEAN=0
for arg in "$@"; do
    case "$arg" in
        --linux) TARGET="linux" ;;
        --windows) TARGET="windows" ;;
        --clean) CLEAN=1 ;;
        -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
        *) echo "Unknown option: $arg" >&2; exit 2 ;;
    esac
done

detect_host() {
    case "$(uname -s)" in
        MINGW*|MSYS*|CYGWIN*) echo "windows" ;;
        Linux)
            if grep -qiE "microsoft|wsl" /proc/version 2>/dev/null; then echo "wsl"; else echo "linux"; fi ;;
        *) echo "unsupported" ;;
    esac
}

HOST="$(detect_host)"
if [[ -z "$TARGET" ]]; then
    case "$HOST" in
        windows|wsl) TARGET="windows" ;;
        linux) TARGET="linux" ;;
        *) echo "Unsupported host: $(uname -s)" >&2; exit 1 ;;
    esac
fi
echo "Host: $HOST    Target: $TARGET"

if [[ $CLEAN -eq 1 ]]; then
    rm -rf build "dist/$TARGET"
fi

missing_python() {
    cat >&2 <<MSG
Windows Python $PY_VERSION was not found (the py launcher lists: $1).
Install it on Windows, e.g. in PowerShell:
    winget install Python.Python.$PY_VERSION
then run ./build.sh again.
MSG
    exit 1
}

# Windows locks a running exe's DLLs, so PyInstaller can't replace a bundle that's in use.
check_not_running() {
    local ps="powershell.exe"
    command -v "$ps" >/dev/null || return 0
    local running
    running="$("$ps" -NoProfile -Command "(Get-Process PDFEditor -ErrorAction SilentlyContinue | Where-Object { \$_.Path -like '*\\$STAGE\\dist\\*' }).Path" 2>/dev/null | tr -d '\r')"
    if [[ -n "$running" ]]; then
        echo "PDFEditor is running from the build output; close it and run ./build.sh again" >&2
        echo "(or build elsewhere: PDFEDITOR_BUILD_DIR=PDFEditor-build2 ./build.sh):" >&2
        echo "  $running" >&2
        exit 1
    fi
}

# ---- native Linux build -------------------------------------------------------------
build_linux() {
    local venv=".venv"
    if [[ ! -x "$venv/bin/python" ]]; then
        "python$PY_VERSION" -m venv "$venv"
    fi
    "$venv/bin/python" -m pip install -q --upgrade pip
    "$venv/bin/python" -m pip install -q -e ".[dev]"
    "$venv/bin/python" -m PyInstaller --noconfirm --clean \
        --distpath dist/linux --workpath build/linux pdfeditor.spec
    echo "Built: $ROOT/dist/linux/PDFEditor/PDFEditor"
}

# Copy sources (not venvs or build output) into a folder; keeps its venv/cache between runs.
copy_sources() {
    mkdir -p "$1"
    tar -C "$ROOT" --exclude='./.venv' --exclude='./.venv-win' --exclude='./build' --exclude='./dist' \
        --exclude='*.egg-info' --exclude='__pycache__' --exclude='.pytest_cache' --exclude='./sample*.pdf' \
        -cf - . | tar -C "$1" -xf -
}

# ---- Windows build, run on Windows (Git Bash / MSYS) ---------------------------------
build_windows_native() {
    local py="py -$PY_VERSION"
    $py --version >/dev/null 2>&1 || missing_python "$(py -0 2>&1 | tr '\n' ' ')"
    check_not_running
    local workdir="$ROOT"
    # Project on a \\wsl.localhost share (or any UNC path)? Windows Python is extremely slow
    # there, so build on the local disk and copy the result back.
    if [[ "$(pwd -W 2>/dev/null || pwd)" == //* ]]; then
        workdir="$(cygpath -u "$LOCALAPPDATA")/$STAGE"
        echo "Project is on a network/WSL path; staging sources in $workdir"
        copy_sources "$workdir"
    fi
    (
        cd "$workdir"
        local venv=".venv-win"
        [[ -x "$venv/Scripts/python.exe" ]] || $py -m venv "$venv"
        echo "Installing dependencies (first run downloads ~250 MB)..."
        "$venv/Scripts/python.exe" -m pip install --upgrade pip
        "$venv/Scripts/python.exe" -m pip install -e ".[dev]"
        # Windows (or its virus scanner) sometimes keeps a DLL of the previous build locked
        # for a while, so PyInstaller can't delete it; move the old bundle aside instead.
        rm -rf dist/windows/PDFEditor.old-* 2>/dev/null || true
        if [[ -d dist/windows/PDFEditor ]] && ! rm -rf dist/windows/PDFEditor 2>/dev/null; then
            mv dist/windows/PDFEditor "dist/windows/PDFEditor.old-$RANDOM"
        fi
        echo "Running PyInstaller..."
        "$venv/Scripts/python.exe" -m PyInstaller --noconfirm --clean \
            --distpath dist/windows --workpath build/windows pdfeditor.spec
    )
    if [[ "$workdir" != "$ROOT" ]]; then
        # Relative paths: we're still cd'd into $ROOT, and MSYS mkdir -p can't walk up a
        # UNC path (it tries to create //wsl.localhost itself).
        echo "Copying the bundle back to dist/windows/PDFEditor..."
        # robocopy, not rm/cp: MSYS rm fails on \\wsl.localhost folders ("fts_read failed").
        local rc=0
        MSYS_NO_PATHCONV=1 robocopy "$(cygpath -w "$workdir/dist/windows/PDFEditor")" \
            "$(cygpath -w "$(pwd -W)/dist/windows/PDFEditor")" /MIR /R:2 /W:1 /NFL /NDL /NJH /NJS /NP || rc=$?
        if (( rc >= 8 )); then  # robocopy: 0-7 mean success
            echo "Copying back failed (robocopy exit $rc); the build itself is fine:" >&2
            echo "  $(cygpath -w "$workdir")\\dist\\windows\\PDFEditor\\PDFEditor.exe" >&2
            exit 1
        fi
        echo "Built: $(cygpath -w "$workdir")\\dist\\windows\\PDFEditor\\PDFEditor.exe"
        echo "  (copy in the project: dist/windows/PDFEditor/PDFEditor.exe)"
        return
    fi
    echo "Built: $ROOT/dist/windows/PDFEditor/PDFEditor.exe"
}

# ---- Windows build, driven from WSL --------------------------------------------------
build_windows_from_wsl() {
    command -v cmd.exe >/dev/null || { echo "Windows interop is not available in this WSL session." >&2; exit 1; }
    local py_exe
    py_exe="$(command -v py.exe || true)"
    [[ -n "$py_exe" ]] || missing_python "py launcher not installed"
    "$py_exe" "-$PY_VERSION" --version >/dev/null 2>&1 || missing_python "$("$py_exe" -0 2>&1 | tr -d '\r' | tr '\n' ' ')"
    check_not_running

    # Building on a Windows drive: Windows Python on \\wsl$ paths is slow and unreliable.
    local win_tmp work win_work
    win_tmp="$(cmd.exe /c 'echo %LOCALAPPDATA%' 2>/dev/null | tr -d '\r')"
    work="$(wslpath "$win_tmp")/$STAGE"
    win_work="$win_tmp\\$STAGE"
    echo "Staging sources in $win_work"
    copy_sources "$work"

    # One cmd.exe session runs the whole Windows-side build.
    local bat="$work/build_win.bat"
    cat > "$bat" <<BAT
@echo off
setlocal
cd /d "$win_work"
if not exist .venv-win\\Scripts\\python.exe py -$PY_VERSION -m venv .venv-win || exit /b 1
echo Installing dependencies (first run downloads ~250 MB)...
.venv-win\\Scripts\\python.exe -m pip install --upgrade pip || exit /b 1
.venv-win\\Scripts\\python.exe -m pip install -e .[dev] || exit /b 1
rem Windows (or its virus scanner) sometimes keeps a DLL of the previous build locked for a
rem while, so PyInstaller can't delete it; move the old bundle aside instead.
for /d %%d in (dist\\windows\\PDFEditor.old-*) do rmdir /s /q "%%d" 2>nul
if exist dist\\windows\\PDFEditor rmdir /s /q dist\\windows\\PDFEditor 2>nul
if exist dist\\windows\\PDFEditor move dist\\windows\\PDFEditor dist\\windows\\PDFEditor.old-%RANDOM% >nul
echo Running PyInstaller...
.venv-win\\Scripts\\python.exe -m PyInstaller --noconfirm --clean --distpath dist\\windows --workpath build\\windows pdfeditor.spec || exit /b 1
BAT
    (cd "$work" && cmd.exe /c build_win.bat)

    rm -rf "dist/windows/PDFEditor"
    mkdir -p dist/windows
    cp -r "$work/dist/windows/PDFEditor" dist/windows/
    echo "Built: $ROOT/dist/windows/PDFEditor/PDFEditor.exe"
    echo "(Windows path: $win_work\\dist\\windows\\PDFEditor\\PDFEditor.exe)"
}

case "$TARGET:$HOST" in
    linux:*) build_linux ;;
    windows:windows) build_windows_native ;;
    windows:wsl) build_windows_from_wsl ;;
    windows:*) echo "A Windows build needs Windows (Git Bash) or WSL." >&2; exit 1 ;;
esac
