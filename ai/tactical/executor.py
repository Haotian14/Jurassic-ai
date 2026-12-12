"""Layer 1 TacticalExecutor: single-writer queue, P0 preemption, Ack tracking, backoff & circuit breaker."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Optional

from ..bridge.commands import CommandDispatcher
from ..bridge.models import CommandAck, CommandBatch, CommandItem, CommandPriority
from ..bridge.world_model import WorldModel

PRIORITY_RANK: dict[CommandPriority, int] = {
    "emergency": 0,
    "high": 1,
    "normal": 2,
    "low": 3,
}

VEHICLE_BUSY_ERRORS = frozenset({"NO_ACU_AVAILABLE", "NO_RANGER_AVAILABLE"})
DEFAULT_BACKOFF_SCHEDULE: tuple[float, ...] = (3.0, 6.0, 12.0)


@dataclass
class QueuedCommand:
    item: CommandItem
    enqueued_at: float
    ready_at: float
    attempts: int = 0
    dedup_key: Optional[str] = None
    cash_reservation_key: Optional[str] = None


@dataclass
class InFlightBatch:
    batch: CommandBatch
    sent_at: float
    entries_by_cmd_id: dict[str, QueuedCommand] = field(default_factory=dict)

    @property
    def has_emergency(self) -> bool:
        return any(c.priority == "emergency" for c in self.batch.commands)


class TacticalExecutor:
    """Single-writer command queue bridging Layer 0/2/3 intents to runtime/command.json."""

    def __init__(
        self,
        dispatcher: CommandDispatcher,
        world_model: Optional[WorldModel] = None,
        max_batch_size: int = 8,
        ack_timeout_sec: float = 3.0,
        preempt_after_sec: float = 0.0,
        backoff_schedule: tuple[float, ...] = DEFAULT_BACKOFF_SCHEDULE,
        max_vehicle_retries: int = 5,
    ) -> None:
        self.dispatcher = dispatcher
        self.world_model = world_model
        self.max_batch_size = max_batch_size
        self.ack_timeout_sec = ack_timeout_sec
        self.preempt_after_sec = preempt_after_sec
        self.backoff_schedule = backoff_schedule
        self.max_vehicle_retries = max_vehicle_retries

        self._queue: list[QueuedCommand] = []
        self._in_flight: Optional[InFlightBatch] = None
        self._circuit_broken: set[str] = set()
        self._retry_counts: dict[str, int] = {}

        # Diagnostics counters
        self.dispatched_batches: int = 0
        self.preemption_count: int = 0
        self.timeout_count: int = 0

    @staticmethod
    def _default_dedup_key(item: CommandItem) -> str:
        target = (
            item.params.get("target_id")
            or item.params.get("item_id")
            or item.params.get("site_id")
            or item.params.get("tech_id")
            or ""
        )
        return f"{item.type}:{target}"

    @property
    def circuit_broken_commands(self) -> frozenset[str]:
        return frozenset(self._circuit_broken)

    @property
    def in_flight_batch(self) -> Optional[CommandBatch]:
        return self._in_flight.batch if self._in_flight is not None else None

    @property
    def pending_count(self) -> int:
        return len(self._queue)

    def is_circuit_broken(self, cmd_type: str) -> bool:
        return cmd_type in self._circuit_broken

    def _has_active_dedup_key(self, key: str) -> bool:
        if any(q.dedup_key == key for q in self._queue):
            return True
        if self._in_flight is not None:
            if any(q.dedup_key == key for q in self._in_flight.entries_by_cmd_id.values()):
                return True
        return False

    def enqueue(
        self,
        item: CommandItem,
        now: Optional[float] = None,
        delay_sec: float = 0.0,
        dedup_key: Optional[str] = None,
        cash_reservation_key: Optional[str] = None,
    ) -> bool:
        """Add a command to the single-writer queue. Returns False if circuit-broken or duplicate."""
        if item.type in self._circuit_broken:
            return False

        now = time.monotonic() if now is None else now
        dkey = dedup_key if dedup_key is not None else self._default_dedup_key(item)
        if dkey and self._has_active_dedup_key(dkey):
            return False

        self._queue.append(
            QueuedCommand(
                item=item,
                enqueued_at=now,
                ready_at=now + max(0.0, delay_sec),
                attempts=0,
                dedup_key=dkey,
                cash_reservation_key=cash_reservation_key,
            )
        )
        return True

    def enqueue_many(
        self,
        items: list[CommandItem],
        now: Optional[float] = None,
    ) -> int:
        added = 0
        for item in items:
            if self.enqueue(item, now=now):
                added += 1
        return added

    def _has_ready_emergency(self, now: float) -> bool:
        return any(
            q.item.priority == "emergency" and q.ready_at <= now for q in self._queue
        )

    def _next_backoff_delay(self, retry_index: int) -> float:
        idx = min(max(0, retry_index), len(self.backoff_schedule) - 1)
        return self.backoff_schedule[idx]

    def handle_ack(self, ack: CommandAck, now: Optional[float] = None) -> None:
        """Process a CommandAck from Lua, driving backoff retries and circuit breakers."""
        now = time.monotonic() if now is None else now
        if self._in_flight is None or ack.batch_id != self._in_flight.batch.batch_id:
            return

        entries = self._in_flight.entries_by_cmd_id
        self._in_flight = None

        for res in ack.results:
            entry = entries.get(res.cmd_id)
            if entry is None:
                continue

            item = entry.item
            dkey = entry.dedup_key or self._default_dedup_key(item)

            if res.status == "ok":
                self._retry_counts.pop(dkey, None)
                if self.world_model is not None and entry.cash_reservation_key:
                    self.world_model.release_cash(entry.cash_reservation_key)
                continue

            # Release cash reservation on any non-ok outcome
            if self.world_model is not None and entry.cash_reservation_key:
                self.world_model.release_cash(entry.cash_reservation_key)

            if res.status == "unsupported":
                self._circuit_broken.add(item.type)
                # Purge any queued commands of this unsupported type
                self._queue = [q for q in self._queue if q.item.type != item.type]
                continue

            if (
                res.status == "rejected"
                and res.error_code in VEHICLE_BUSY_ERRORS
            ):
                retry_idx = self._retry_counts.get(dkey, 0)
                if retry_idx < self.max_vehicle_retries:
                    delay = self._next_backoff_delay(retry_idx)
                    self._retry_counts[dkey] = retry_idx + 1
                    retry_item = item.model_copy(
                        update={"cmd_id": f"{item.cmd_id}-r{retry_idx + 1}-{uuid.uuid4().hex[:4]}"}
                    )
                    self._queue.append(
                        QueuedCommand(
                            item=retry_item,
                            enqueued_at=now,
                            ready_at=now + delay,
                            attempts=entry.attempts + 1,
                            dedup_key=dkey,
                            cash_reservation_key=entry.cash_reservation_key,
                        )
                    )
                else:
                    self._retry_counts.pop(dkey, None)

    def tick(self, now: Optional[float] = None) -> Optional[CommandBatch]:
        """Advance the executor: handle timeouts, P0 preemption, and dispatch next batch."""
        now = time.monotonic() if now is None else now

        # 1. Check in-flight batch for timeout or P0 emergency preemption
        if self._in_flight is not None:
            elapsed = now - self._in_flight.sent_at
            if elapsed >= self.ack_timeout_sec:
                self.timeout_count += 1
                # Release any cash reservations on timed-out batch
                if self.world_model is not None:
                    for entry in self._in_flight.entries_by_cmd_id.values():
                        if entry.cash_reservation_key:
                            self.world_model.release_cash(entry.cash_reservation_key)
                self._in_flight = None
            elif (
                not self._in_flight.has_emergency
                and self._has_ready_emergency(now)
                and elapsed >= self.preempt_after_sec
            ):
                # P0 emergency preempts non-emergency in-flight batch; re-queue unacked entries
                self.preemption_count += 1
                for entry in self._in_flight.entries_by_cmd_id.values():
                    requeued_item = entry.item.model_copy(
                        update={"cmd_id": f"{entry.item.cmd_id}-pq-{uuid.uuid4().hex[:4]}"}
                    )
                    self._queue.append(
                        QueuedCommand(
                            item=requeued_item,
                            enqueued_at=entry.enqueued_at,
                            ready_at=now,
                            attempts=entry.attempts,
                            dedup_key=entry.dedup_key,
                            cash_reservation_key=entry.cash_reservation_key,
                        )
                    )
                self._in_flight = None
            else:
                return None

        # 2. Select ready commands sorted by (priority_rank, enqueued_at)
        ready = [q for q in self._queue if q.ready_at <= now and q.item.type not in self._circuit_broken]
        if not ready:
            return None

        ready.sort(key=lambda q: (PRIORITY_RANK[q.item.priority], q.enqueued_at))
        selected = ready[: self.max_batch_size]
        selected_ids = {id(q) for q in selected}
        self._queue = [q for q in self._queue if id(q) not in selected_ids]

        ref_seq = self.world_model.last_fast_seq if self.world_model is not None else None
        batch = self.dispatcher.send(
            [q.item for q in selected],
            ref_fast_seq=ref_seq,
            max_seq_lag=10 if ref_seq is not None else None,
        )
        self._in_flight = InFlightBatch(
            batch=batch,
            sent_at=now,
            entries_by_cmd_id={q.item.cmd_id: q for q in selected},
        )
        self.dispatched_batches += 1
        return batch
