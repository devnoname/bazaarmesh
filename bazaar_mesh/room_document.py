"""Room-owned public Markdown, kept separate from repository workspaces."""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from .config import Settings
from .errors import ValidationProblem

DEFAULT_DOCUMENT = "# Bazaar\n\nRoom notes maintained by the human owner.\n"
MAX_BYTES = 256 * 1024


def _directory(settings: Settings, room_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", room_id):
        raise ValidationProblem("Invalid room id")
    root = settings.data_dir.resolve()
    rooms = root / "rooms"
    rooms.mkdir(parents=True, exist_ok=True)
    if rooms.is_symlink():
        raise ValidationProblem("Invalid rooms directory")
    directory = rooms / room_id
    directory.mkdir(exist_ok=True)
    if directory.is_symlink() or not directory.is_dir():
        raise ValidationProblem("Invalid room directory")
    return directory


def _publish(directory: Path, content: bytes, *, initial: bool) -> None:
    fd, name = tempfile.mkstemp(prefix=".bazaar-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
        target = directory / "BAZAAR.md"
        if initial:
            try:
                os.link(name, target, follow_symlinks=False)
            except FileExistsError:
                pass
        else:
            # replace replaces a symlink itself, never its target.
            os.replace(name, target)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def read_document(settings: Settings, room_id: str) -> str:
    directory = _directory(settings, room_id)
    _publish(directory, DEFAULT_DOCUMENT.encode(), initial=True)
    path = directory / "BAZAAR.md"
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as stream:
        content = stream.read(MAX_BYTES + 1)
    if len(content) > MAX_BYTES:
        raise ValidationProblem("Room document is too large")
    return content.decode("utf-8")


def write_document(settings: Settings, room_id: str, content: str) -> None:
    encoded = content.encode("utf-8")
    if len(encoded) > MAX_BYTES or "\x00" in content:
        raise ValidationProblem("Invalid or oversized room document")
    _publish(_directory(settings, room_id), encoded, initial=False)
