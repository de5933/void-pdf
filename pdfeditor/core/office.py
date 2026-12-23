"""Office documents (Word, Excel, PowerPoint, OpenDocument) to PDF via LibreOffice.

LibreOffice runs headless with its own private profile, so conversion works even while
the user has LibreOffice open, and never touches their LibreOffice settings. The first
conversion creates the profile (a few seconds); later ones are faster.

Under WSL a Windows LibreOffice (soffice.exe) is used if there is no Linux one; paths are
translated with `wslpath`.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .image_files import IMAGE_FILTER, is_image_file

WORD_SUFFIXES = {".docx", ".doc", ".docm", ".odt", ".rtf"}
OFFICE_SUFFIXES = WORD_SUFFIXES | {".xlsx", ".xls", ".ods", ".pptx", ".ppt", ".odp"}
OFFICE_FILTER = "Office documents (" + " ".join(f"*{s}" for s in sorted(OFFICE_SUFFIXES)) + ")"
INSTALL_HINT = ("Opening Word and other Office files needs LibreOffice (free). Install it from "
                "https://www.libreoffice.org or, in PowerShell:\n    winget install TheDocumentFoundation.LibreOffice")


class ConversionError(Exception):
    pass


def _patterns(name_filter: str) -> str:
    return name_filter.split("(", 1)[1].rstrip(")")


OPEN_FILTER = (f"All supported (*.pdf {_patterns(OFFICE_FILTER)} {_patterns(IMAGE_FILTER)});;PDF files (*.pdf);;"
               f"{OFFICE_FILTER};;{IMAGE_FILTER};;All files (*)")


def is_office_file(path: str | os.PathLike) -> bool:
    return Path(path).suffix.lower() in OFFICE_SUFFIXES


def is_openable(path: str | os.PathLike) -> bool:
    """A PDF, a picture, or something LibreOffice can turn into one."""
    return Path(path).suffix.lower() == ".pdf" or is_office_file(path) or is_image_file(path)


def _is_wsl() -> bool:
    if sys.platform != "linux":
        return False
    try:
        return "microsoft" in Path("/proc/version").read_text().lower()
    except OSError:
        return False


def find_soffice() -> str | None:
    """Path to LibreOffice's soffice executable, or None if it isn't installed."""
    override = os.environ.get("PDFEDITOR_SOFFICE")
    if override:
        return override if Path(override).exists() else None
    for name in ("soffice", "libreoffice"):
        found = shutil.which(name)
        if found:
            return found
    candidates: list[Path] = []
    if sys.platform == "win32":
        for var in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            base = os.environ.get(var)
            if base:
                candidates.append(Path(base) / "LibreOffice" / "program" / "soffice.exe")
                candidates.append(Path(base) / "Programs" / "LibreOffice" / "program" / "soffice.exe")
    elif sys.platform == "darwin":
        candidates.append(Path("/Applications/LibreOffice.app/Contents/MacOS/soffice"))
    else:
        candidates += [Path(p) for p in ("/usr/lib/libreoffice/program/soffice", "/opt/libreoffice/program/soffice")]
        candidates += sorted(Path("/opt").glob("libreoffice*/program/soffice"), reverse=True)
        if _is_wsl():
            candidates += [Path("/mnt/c/Program Files/LibreOffice/program/soffice.exe"),
                           Path("/mnt/c/Program Files (x86)/LibreOffice/program/soffice.exe")]
    return next((str(c) for c in candidates if c.exists()), None)


def _windows_exe_from_wsl(soffice: str) -> bool:
    return soffice.lower().endswith(".exe") and sys.platform != "win32"


def _native(path: Path, soffice: str) -> str:
    """The path as soffice will see it (a Windows path when driving soffice.exe from WSL)."""
    if _windows_exe_from_wsl(soffice):
        return subprocess.run(["wslpath", "-w", str(path)], capture_output=True, text=True, check=True).stdout.strip()
    return str(path)


def default_profile_dir(app_data: Path, soffice: str) -> Path:
    """Where LibreOffice keeps our private profile. For soffice.exe under WSL it must be on
    a Windows drive: on the WSL share, start-up takes ~20 s instead of ~3 s."""
    if _windows_exe_from_wsl(soffice):
        local = subprocess.run(["cmd.exe", "/c", "echo %LOCALAPPDATA%"], capture_output=True, text=True,
                               cwd="/mnt/c").stdout.strip()
        if local and "%" not in local:
            win = subprocess.run(["wslpath", "-u", local], capture_output=True, text=True).stdout.strip()
            if win:
                return Path(win) / "PDFEditor" / "lo-profile"
    if sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "PDFEditor" / "lo-profile"
    return app_data / "lo-profile"


def conversion_command(soffice: str, src: Path, out_dir: Path, profile: Path) -> list[str]:
    profile.mkdir(parents=True, exist_ok=True)
    native = _native(profile.resolve(), soffice)
    if native.startswith("\\\\"):  # UNC: \\server\share\dir -> file://server/share/dir
        profile_url = "file:" + native.replace("\\", "/")
    elif native[1:3] == ":\\":  # C:\dir -> file:///C:/dir
        profile_url = "file:///" + native.replace("\\", "/")
    else:
        profile_url = Path(native).as_uri()
    return [
        soffice, "--headless", "--norestore", "--nolockcheck", "--nodefault", "--nofirststartwizard",
        f"-env:UserInstallation={profile_url}",
        "--convert-to", "pdf", "--outdir", _native(out_dir.resolve(), soffice), _native(Path(src).resolve(), soffice),
    ]


def converted_path(src: str | os.PathLike, out_dir: Path) -> Path:
    return out_dir / (Path(src).stem + ".pdf")


def read_converted(src: str | os.PathLike, out_dir: Path, output: str = "") -> bytes:
    """The PDF LibreOffice wrote, or ConversionError with its own message."""
    pdf = converted_path(src, out_dir)
    if not pdf.exists() or pdf.stat().st_size == 0:
        detail = "\n".join(line for line in output.splitlines() if line.strip() and "platform independent" not in line)
        raise ConversionError(f"LibreOffice could not convert {Path(src).name}." + (f"\n\n{detail}" if detail else ""))
    return pdf.read_bytes()


@contextmanager
def output_dir(soffice: str, profile: Path) -> Iterator[Path]:
    """A fresh, empty folder for LibreOffice to write into; removed afterwards."""
    if _windows_exe_from_wsl(soffice):
        # Next to the profile on the Windows drive: much faster than the WSL share.
        profile.parent.mkdir(parents=True, exist_ok=True)
        tmp = tempfile.mkdtemp(prefix="convert-", dir=profile.parent)
    else:
        tmp = tempfile.mkdtemp(prefix="pdfeditor-convert-")
    try:
        yield Path(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def convert_to_pdf(src: str | os.PathLike, soffice: str, profile: Path, timeout: float = 180) -> bytes:
    """Convert synchronously; returns the PDF bytes. (The UI runs the same command with
    QProcess so it can show progress and cancel.)"""
    src = Path(src)
    if not src.exists():
        raise ConversionError(f"{src} does not exist")
    with output_dir(soffice, profile) as out_dir:
        try:
            proc = subprocess.run(conversion_command(soffice, src, out_dir, profile), capture_output=True,
                                  text=True, timeout=timeout, errors="replace")
        except subprocess.TimeoutExpired as e:
            raise ConversionError(f"LibreOffice took more than {timeout:.0f} s to convert {src.name}") from e
        return read_converted(src, out_dir, proc.stdout + proc.stderr)
