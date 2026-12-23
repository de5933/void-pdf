"""Command pattern and undo stack. Every edit to a Document goes through here."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from .document import Document


class Command(ABC):
    """A reversible edit. Subclasses must leave the document exactly as before after undo()."""

    label: str = "Edit"

    @abstractmethod
    def do(self, doc: Document) -> None: ...

    @abstractmethod
    def undo(self, doc: Document) -> None: ...

    def redo(self, doc: Document) -> None:
        self.do(doc)


class MacroCommand(Command):
    """Several commands that undo/redo as one step."""

    def __init__(self, label: str, commands: list[Command]) -> None:
        self.label = label
        self.commands = commands
        self._done = 0

    def do(self, doc: Document) -> None:
        self._done = 0
        try:
            for cmd in self.commands:
                cmd.do(doc)
                self._done += 1
        except BaseException:
            # Roll back the part that succeeded so the stack stays consistent.
            for cmd in reversed(self.commands[: self._done]):
                cmd.undo(doc)
            raise

    def undo(self, doc: Document) -> None:
        for cmd in reversed(self.commands):
            cmd.undo(doc)

    def redo(self, doc: Document) -> None:
        for cmd in self.commands:
            cmd.redo(doc)


class UndoStack:
    """Linear undo history with a 'clean' marker for unsaved-changes tracking."""

    def __init__(self, limit: int = 500) -> None:
        self._commands: list[Command] = []
        self._index = 0  # number of applied commands
        self._clean_index: int | None = 0
        self._limit = limit
        self.on_change: Callable[[], None] | None = None

    def push(self, cmd: Command, doc: Document) -> None:
        cmd.do(doc)
        del self._commands[self._index :]
        if self._clean_index is not None and self._clean_index > self._index:
            self._clean_index = None  # clean state is no longer reachable
        self._commands.append(cmd)
        self._index += 1
        if len(self._commands) > self._limit:
            drop = len(self._commands) - self._limit
            del self._commands[:drop]
            self._index -= drop
            if self._clean_index is not None:
                self._clean_index -= drop
                if self._clean_index < 0:
                    self._clean_index = None
        self._changed()

    def undo(self, doc: Document) -> bool:
        if not self.can_undo:
            return False
        self._index -= 1
        self._commands[self._index].undo(doc)
        self._changed()
        return True

    def redo(self, doc: Document) -> bool:
        if not self.can_redo:
            return False
        self._commands[self._index].redo(doc)
        self._index += 1
        self._changed()
        return True

    @property
    def can_undo(self) -> bool:
        return self._index > 0

    @property
    def can_redo(self) -> bool:
        return self._index < len(self._commands)

    @property
    def undo_label(self) -> str:
        return self._commands[self._index - 1].label if self.can_undo else ""

    @property
    def redo_label(self) -> str:
        return self._commands[self._index].label if self.can_redo else ""

    @property
    def is_clean(self) -> bool:
        return self._clean_index == self._index

    def set_unclean(self) -> None:
        """Mark as modified with no reachable clean state (e.g. a never-saved merge result)."""
        self._clean_index = None
        self._changed()

    def set_clean(self) -> None:
        self._clean_index = self._index
        self._changed()

    def _changed(self) -> None:
        if self.on_change:
            self.on_change()
