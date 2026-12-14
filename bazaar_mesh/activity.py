"""Best-effort, process-local runtime activity; never room coordination history."""
from __future__ import annotations

from collections import OrderedDict, deque
from datetime import UTC, datetime
from threading import Lock
from typing import Any
from uuid import uuid4


class ActivityBuffer:
    def __init__(self, room_limit: int = 256, per_room: int = 100) -> None:
        if room_limit < 1 or per_room < 1:
            raise ValueError("activity limits must be positive")
        self.room_limit = room_limit
        self.per_room = per_room
        self._rooms: OrderedDict[str, deque[dict[str, Any]]] = OrderedDict()
        self._lock = Lock()
        self.epoch = uuid4().hex
        self._sequence = 0

    def publish(self, room_id: str, actor: str, operation: str, phase: str) -> None:
        """Record an observed boundary, without arguments, outputs, or error text."""
        if phase not in {"started", "finished", "failed", "cancelled"}:
            raise ValueError("invalid activity phase")
        with self._lock:
            room = self._rooms.get(room_id)
            if room is None:
                if len(self._rooms) >= self.room_limit:
                    self._rooms.popitem(last=False)
                room = self._rooms[room_id] = deque(maxlen=self.per_room)
            self._rooms.move_to_end(room_id)
            self._sequence += 1
            room.append({"seq": self._sequence, "actor": actor, "operation": operation,
                         "phase": phase, "at": datetime.now(UTC).isoformat()})

    def read(self, room_id: str, after: int = 0) -> dict[str, Any]:
        with self._lock:
            room = self._rooms.get(room_id, ())
            return {"epoch": self.epoch, "activities": [dict(item) for item in room if item["seq"] > after]}


activity = ActivityBuffer()
