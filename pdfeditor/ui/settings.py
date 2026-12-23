"""Persistent user settings (registry on Windows via QSettings) and app data paths."""

from __future__ import annotations

import json
import os
from pathlib import Path

from PySide6.QtCore import QSettings, QStandardPaths

from pdfeditor import APP_NAME

MAX_RECENT = 10

# Tests point this at a temp .ini file so they never touch real user settings.
ini_override: str | None = None


def _settings() -> QSettings:
    if ini_override:
        return QSettings(ini_override, QSettings.Format.IniFormat)
    return QSettings(APP_NAME, APP_NAME)


def recent_files() -> list[str]:
    value = _settings().value("recent_files", [])
    if isinstance(value, str):  # QSettings collapses one-item lists on some backends
        value = [value]
    return [p for p in value or [] if p]


def add_recent_file(path: str | os.PathLike) -> list[str]:
    path = str(Path(path).resolve())
    files = [p for p in recent_files() if os.path.normcase(p) != os.path.normcase(path)]
    files.insert(0, path)
    files = files[:MAX_RECENT]
    _settings().setValue("recent_files", files)
    return files


def remove_recent_file(path: str) -> None:
    _settings().setValue("recent_files", [p for p in recent_files() if p != path])


def clear_recent_files() -> None:
    _settings().setValue("recent_files", [])


MAX_VIEW_STATES = 100


def _view_key(path: str | os.PathLike) -> str:
    return os.path.normcase(str(Path(path).resolve()))


def view_state(path: str | os.PathLike) -> dict | None:
    """Last page/zoom for a file (see PageView.view_state), if remembered."""
    try:
        states = json.loads(_settings().value("view_states", "") or "{}")
    except ValueError:
        return None
    state = states.get(_view_key(path)) if isinstance(states, dict) else None
    return state if isinstance(state, dict) else None


def save_view_state(path: str | os.PathLike, state: dict) -> None:
    try:
        states = json.loads(_settings().value("view_states", "") or "{}")
        if not isinstance(states, dict):
            states = {}
    except ValueError:
        states = {}
    key = _view_key(path)
    states.pop(key, None)
    states[key] = state  # dicts keep insertion order: most recent last
    while len(states) > MAX_VIEW_STATES:
        states.pop(next(iter(states)))
    _settings().setValue("view_states", json.dumps(states))


def get_value(key: str, default=None):
    return _settings().value(key, default)


def set_value(key: str, value) -> None:
    _settings().setValue(key, value)


def app_data_dir() -> Path:
    """%APPDATA%\\PDFEditor on Windows; the platform equivalent elsewhere."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        path = Path(appdata) / APP_NAME
    else:
        path = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation)) / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path
