"""Per-call verdict fan-out for the demo frontend."""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from typing import Any


class EventHub:
    def __init__(self) -> None:
        self._subs: dict[str, set[asyncio.Queue[str]]] = defaultdict(set)
        self._lock = asyncio.Lock()

    async def subscribe(self, call_id: str) -> asyncio.Queue[str]:
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=64)
        async with self._lock:
            self._subs[call_id].add(queue)
        hello = json.dumps({"type": "hello", "call_id": call_id})
        await queue.put(hello)
        return queue

    async def unsubscribe(self, call_id: str, queue: asyncio.Queue[str]) -> None:
        async with self._lock:
            subs = self._subs.get(call_id)
            if not subs:
                return
            subs.discard(queue)
            if not subs:
                self._subs.pop(call_id, None)

    async def publish(self, call_id: str, payload: dict[str, Any]) -> None:
        text = json.dumps(payload)
        async with self._lock:
            queues = list(self._subs.get(call_id, ()))
        for queue in queues:
            try:
                queue.put_nowait(text)
            except asyncio.QueueFull:
                try:
                    _ = queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
                try:
                    queue.put_nowait(text)
                except asyncio.QueueFull:
                    pass


event_hub = EventHub()
