"""Current annotation tool and per-tool style, shared by all tabs and remembered."""

from __future__ import annotations

import json

from PySide6.QtCore import QObject, Signal

from pdfeditor.core.annotations import AnnotStyle

from . import settings

# (id, label, shortcut)
TOOLS = [
    ("select", "Select", "V"),
    ("edit", "Edit Content", "D"),
    ("highlight", "Highlight", "H"),
    ("underline", "Underline", "U"),
    ("strikeout", "Strikethrough", "K"),
    ("ink", "Pen", "P"),
    ("rect", "Rectangle", "R"),
    ("ellipse", "Ellipse", "E"),
    ("line", "Line", "L"),
    ("arrow", "Arrow", "A"),
    ("textbox", "Text Box", "T"),
    ("note", "Sticky Note", "N"),
    ("redact", "Redact", "X"),
]

_DEFAULTS = {
    "highlight": AnnotStyle((1.0, 0.85, 0.0)),
    "underline": AnnotStyle((0.0, 0.55, 0.0)),
    "strikeout": AnnotStyle((0.85, 0.0, 0.0)),
    "ink": AnnotStyle((0.0, 0.2, 0.8), width=2),
    "rect": AnnotStyle((0.85, 0.0, 0.0), width=2),
    "ellipse": AnnotStyle((0.85, 0.0, 0.0), width=2),
    "line": AnnotStyle((0.85, 0.0, 0.0), width=2),
    "arrow": AnnotStyle((0.85, 0.0, 0.0), width=2),
    "textbox": AnnotStyle((0.0, 0.0, 0.0), fontsize=12),
    "note": AnnotStyle((1.0, 0.8, 0.0)),
    "redact": AnnotStyle((0.85, 0.0, 0.0), width=1.5),
}
# Tools without colour or width settings.
UNSTYLED_TOOLS = {"select", "edit", "redact"}
# Tools whose width setting means something.
WIDTH_TOOLS = {"ink", "rect", "ellipse", "line", "arrow"}


class ToolSettings(QObject):
    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.tool = "select"
        # The "place" tool puts a picture on the page: a signature, or an inserted image.
        self.place_image: bytes | None = None
        self.place_kind = "signature"  # annotation kind: "signature" or "image"
        self.place_width = 160.0  # default width (points) when placed with a click
        self.styles = {k: AnnotStyle(v.color, v.width, v.opacity, v.fontsize) for k, v in _DEFAULTS.items()}
        self._load()

    def style(self, tool: str | None = None) -> AnnotStyle:
        tool = tool or self.tool
        return self.styles.get(tool, AnnotStyle())

    def set_tool(self, tool: str) -> None:
        if tool != self.tool:
            self.tool = tool
            self.changed.emit()

    def start_placing(self, image: bytes, kind: str = "signature", width: float = 160.0) -> None:
        self.place_image, self.place_kind, self.place_width = image, kind, width
        self.tool = "place"
        self.changed.emit()

    def start_signature(self, image: bytes) -> None:
        self.start_placing(image, "signature")

    def set_color(self, color: tuple[float, float, float], tool: str | None = None) -> None:
        tool = tool or self.tool
        if tool in self.styles:
            self.styles[tool].color = tuple(color)
            self._save()
        self.changed.emit()

    def set_width(self, width: float, tool: str | None = None) -> None:
        tool = tool or self.tool
        if tool in self.styles:
            self.styles[tool].width = width
            self._save()
        self.changed.emit()

    def _save(self) -> None:
        data = {k: {"color": list(s.color), "width": s.width} for k, s in self.styles.items()}
        settings.set_value("tool_styles", json.dumps(data))

    def _load(self) -> None:
        try:
            data = json.loads(settings.get_value("tool_styles", "") or "{}")
            for k, v in data.items():
                if k in self.styles:
                    self.styles[k].color = tuple(float(c) for c in v["color"])[:3]
                    self.styles[k].width = float(v["width"])
        except (ValueError, TypeError, KeyError):
            pass  # corrupt settings: keep defaults
