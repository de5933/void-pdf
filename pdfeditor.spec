# PyInstaller spec: one-folder, windowed build. Run via build.sh (or `pyinstaller pdfeditor.spec`).
# -*- mode: python ; coding: utf-8 -*-
import re
import sys

VERSION = re.search(r'__version__ = "([^"]+)"', open("pdfeditor/__init__.py").read()).group(1)

version_info = None
if sys.platform == "win32":  # versioninfo needs pefile, which PyInstaller only installs on Windows
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
    )

    nums = tuple(int(n) for n in (VERSION.split(".") + ["0"] * 4)[:4])
    # Shown in the exe's Properties > Details.
    version_info = VSVersionInfo(
        ffi=FixedFileInfo(filevers=nums, prodvers=nums),
        kids=[
            StringFileInfo([StringTable("040904B0", [
                StringStruct("FileDescription", "Void PDF"),
                StringStruct("FileVersion", VERSION),
                StringStruct("InternalName", "PDFEditor"),
                StringStruct("OriginalFilename", "PDFEditor.exe"),
                StringStruct("ProductName", "Void PDF"),
                StringStruct("ProductVersion", VERSION),
            ])]),
            VarFileInfo([VarStruct("Translation", [0x0409, 1200])]),
        ],
    )

a = Analysis(
    ["scripts/pyinstaller_entry.py"],
    pathex=["."],
    datas=[("pdfeditor/resources", "pdfeditor/resources")],  # icon + OCR language data
    excludes=["tkinter", "unittest", "pytest", "pytestqt", "PyInstaller"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PDFEditor",
    icon="pdfeditor/resources/icon.ico",
    version=version_info,
    console=False,  # GUI app; errors go to %APPDATA%\PDFEditor\crash.log
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="PDFEditor", upx=False)
