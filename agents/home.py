"""Persistent agent-owned memory, separate from the project workspace.

All paths below the configured data directory are opened without following symlinks.
AGENT.md is provisioned once and is never writable through the agent API. Memory
and notes are untrusted data, not instructions. Compaction archives the exact old
memory before atomically replacing it with a caller-supplied summary.
"""
from __future__ import annotations

import fcntl
import os
import re
import uuid
from contextlib import contextmanager
from pathlib import Path

_NAME = re.compile(r"^[A-Za-z0-9_-]+$")
_NOTE = re.compile(r"^[A-Za-z0-9_-]+\.md$")
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _component(value: str, pattern: re.Pattern[str] = _NAME) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError("invalid path component")
    return value


def _directory(parent: int, name: str) -> int:
    try:
        os.mkdir(name, 0o700, dir_fd=parent)
    except FileExistsError:
        pass
    return os.open(name, _DIR_FLAGS, dir_fd=parent)


def _read(parent: int, name: str) -> str:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    try:
        import stat
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("not a regular file")
        with os.fdopen(fd, encoding="utf-8") as file:
            fd = -1
            return file.read()
    finally:
        if fd >= 0:
            os.close(fd)


def _create(parent: int, name: str, content: str) -> None:
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            fd = -1
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
    finally:
        if fd >= 0:
            os.close(fd)


def _replace(parent: int, name: str, content: str) -> None:
    temporary = f".tmp-{uuid.uuid4().hex}"
    try:
        _create(parent, temporary, content)
        os.replace(temporary, name, src_dir_fd=parent, dst_dir_fd=parent)
        os.fsync(parent)
    finally:
        try:
            os.unlink(temporary, dir_fd=parent)
        except FileNotFoundError:
            pass


class AgentHome:
    """One home per stable room and participant ID; data_dir is operator-controlled."""

    def __init__(self, data_dir: str | Path, room: str, participant: str, instructions: str):
        self.data_dir = Path(data_dir)
        self.room = _component(str(room))
        self.participant = _component(str(participant))
        self.data_dir.mkdir(parents=True, exist_ok=True)
        with self._home() as home:
            for name, initial in (("AGENT.md", instructions), ("MEMORY.md", "")):
                try:
                    _create(home, name, initial)
                except FileExistsError:
                    # Reject symlinks and special files, including on subsequent starts.
                    _read(home, name)
            os.fsync(home)

    @contextmanager
    def _home(self):
        fds = []
        try:
            fds.append(os.open(self.data_dir, _DIR_FLAGS))
            for part in ("rooms", self.room, self.participant):
                fds.append(_directory(fds[-1], part))
            yield fds[-1]
        finally:
            for fd in reversed(fds):
                os.close(fd)

    @contextmanager
    def _locked(self, home: int):
        fd = os.open(".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600, dir_fd=home)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def instructions(self) -> str:
        with self._home() as home:
            return _read(home, "AGENT.md")

    def memory(self) -> str:
        with self._home() as home:
            return _read(home, "MEMORY.md")

    def write_memory(self, content: str) -> None:
        with self._home() as home, self._locked(home):
            _replace(home, "MEMORY.md", content)

    def read_note(self, name: str) -> str:
        _component(name, _NOTE)
        with self._home() as home:
            notes = _directory(home, "notes")
            try:
                return _read(notes, name)
            finally:
                os.close(notes)

    def write_note(self, name: str, content: str) -> None:
        _component(name, _NOTE)
        with self._home() as home, self._locked(home):
            notes = _directory(home, "notes")
            try:
                _replace(notes, name, content)
            finally:
                os.close(notes)

    def compact(self, expected_memory: str, summary: str) -> str:
        """Archive and replace memory, unless it changed since summarization.

        A crash can leave an extra archive, but cannot discard the previous memory.
        The caller supplies the summary; this module never invokes a model.
        """
        with self._home() as home, self._locked(home):
            old = _read(home, "MEMORY.md")
            if old != expected_memory:
                raise ValueError("memory changed during compaction")
            archive = _directory(home, "archive")
            name = f"memory-{uuid.uuid4().hex}.md"
            try:
                _create(archive, name, old)
                os.fsync(archive)
                os.fsync(home)
            finally:
                os.close(archive)
            _replace(home, "MEMORY.md", summary)
            return name
