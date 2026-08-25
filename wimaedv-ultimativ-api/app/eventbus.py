from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator


class EventBus:
    """Small in-process fanout bus with correctness-preserving backpressure.

    A dropped vehicle delta can desynchronise a map forever (e.g. a missed `removed`). If a
    subscriber cannot keep up, its pending deltas are discarded and replaced by a `resync`
    marker. The SSE layer answers that marker with a fresh full snapshot.
    """

    def __init__(self, queue_size: int = 8):
        self.queue_size = max(1, queue_size)
        self._subscribers: set[asyncio.Queue[dict[str, object]]] = set()

    @asynccontextmanager
    async def subscribe(self) -> AsyncIterator[asyncio.Queue[dict[str, object]]]:
        queue: asyncio.Queue[dict[str, object]] = asyncio.Queue(maxsize=self.queue_size)
        self._subscribers.add(queue)
        try:
            yield queue
        finally:
            self._subscribers.discard(queue)

    @staticmethod
    def _drain(queue: asyncio.Queue[dict[str, object]]) -> None:
        while True:
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                return

    def publish(self, event: dict[str, object]) -> None:
        for queue in tuple(self._subscribers):
            if queue.full():
                self._drain(queue)
                try:
                    queue.put_nowait({"type": "resync", "reason": "subscriber_backpressure"})
                except asyncio.QueueFull:
                    pass
                continue
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                self._drain(queue)
                try:
                    queue.put_nowait({"type": "resync", "reason": "subscriber_backpressure"})
                except asyncio.QueueFull:
                    pass

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)
