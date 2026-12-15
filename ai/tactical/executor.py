"""Layer 1 TacticalExecutor: single-writer queue, P0 preemption, Ack tracking, backoff & circuit breaker."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Callable, Optional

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
SPATIAL_RETRY_ERRORS = frozenset(
    {
        "OBSTRUCTED",
        "CANT_FLATTEN_TERRAIN",
        "IN_WATER",
        "OUTSIDE_PLAYABLE_AREA",
        "AREA_UNSAFE",
    }
)
COST_BACKOFF_ERRORS = frozenset({"TOO_EXPENSIVE", "INSUFFICIENT_FUNDS"})
TRANSIENT_BUSY_ERRORS = frozenset({"PREVIEW_TIMEOUT", "UNDO_BUSY"})
BACKOFF_ONLY_ERRORS = VEHICLE_BUSY_ERRORS | COST_BACKOFF_ERRORS | TRANSIENT_BUSY_ERRORS

DEFAULT_BACKOFF_SCHEDULE: tuple[float, ...] = (3.0, 6.0, 12.0)

ASYNC_BUILDER_COMMANDS: frozenset[str] = frozenset(
    {
        "build_place",
        "fence_place",
        "network_place",
        "terrain_brush",
        "demolish",
        "gate_place",
    }
)

DEFCON_RED_FROZEN_COMMANDS: frozenset[str] = frozenset(
    {
        "build_place",
        "network_place",
        "fence_place",
        "terrain_brush",
        "demolish",
        "gate_place",
        "island_switch",
        "contract_request",
        "contract_accept",
        "fossil_extract",
        "expedition_start",
        "hatchery_release",
    }
)

# 12 deterministic spiral (dx, dz, drot_deg) candidates:
# rotation tweaks at r=0 first, then expanding spiral rings (r=4m, 8m, 14m).
SPIRAL_JITTER_CANDIDATES: tuple[tuple[float, float, float], ...] = (
    (0.0, 0.0, 90.0),
    (0.0, 0.0, 180.0),
    (4.0, 0.0, 0.0),
    (0.0, 4.0, 0.0),
    (-4.0, 0.0, 0.0),
    (0.0, -4.0, 0.0),
    (5.66, 5.66, 45.0),
    (-5.66, 5.66, 135.0),
    (-5.66, -5.66, 225.0),
    (5.66, -5.66, 315.0),
    (14.0, 0.0, 0.0),
    (0.0, 14.0, 90.0),
)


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
        async_ack_timeout_sec: float = 15.0,
        preempt_after_sec: float = 0.0,
        backoff_schedule: tuple[float, ...] = DEFAULT_BACKOFF_SCHEDULE,
        max_vehicle_retries: int = 5,
        jitter_delay_sec: float = 0.5,
        spiral_jitter_candidates: tuple[tuple[float, float, float], ...] = SPIRAL_JITTER_CANDIDATES,
    ) -> None:
        self.dispatcher = dispatcher
        self.world_model = world_model
        self.max_batch_size = max_batch_size
        self.ack_timeout_sec = ack_timeout_sec
        self.async_ack_timeout_sec = async_ack_timeout_sec
        self.preempt_after_sec = preempt_after_sec
        self.backoff_schedule = backoff_schedule
        self.max_vehicle_retries = max_vehicle_retries
        self.jitter_delay_sec = jitter_delay_sec
        self.spiral_jitter_candidates = spiral_jitter_candidates

        self._queue: list[QueuedCommand] = []
        self._in_flight: Optional[InFlightBatch] = None
        self._circuit_broken: set[str] = set()
        self._retry_counts: dict[str, int] = {}
        self._jitter_counts: dict[str, int] = {}
        self._jitter_bases: dict[str, tuple[float, float, float, float]] = {}
        self._ack_listeners: list[Callable[[CommandAck], None]] = []

        # Diagnostics counters
        self.dispatched_batches: int = 0
        self.preemption_count: int = 0
        self.timeout_count: int = 0
        self.jitter_retry_count: int = 0
        self.jitter_exhausted_count: int = 0

    @staticmethod
    def _default_dedup_key(item: CommandItem) -> str:
        target = (
            item.params.get("target_id")
            or item.params.get("hatchery_id")
            or item.params.get("mission_id")
            or item.params.get("division")
            or item.params.get("island_id")
            or item.params.get("item_id")
            or item.params.get("site_id")
            or item.params.get("tech_id")
            or item.params.get("building_type")
            or item.params.get("element_type")
            or item.params.get("fence_type")
            or item.params.get("brush_type")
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

    def register_ack_listener(self, callback: Callable[[CommandAck], None]) -> None:
        """Register a callback invoked whenever an in-flight batch receives its CommandAck."""
        if callback not in self._ack_listeners:
            self._ack_listeners.append(callback)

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
        self.dispatcher.retire(ack.batch_id)
        self._in_flight = None

        for res in ack.results:
            entry = entries.get(res.cmd_id)
            if entry is None:
                continue

            item = entry.item
            dkey = entry.dedup_key or self._default_dedup_key(item)

            if res.status == "ok":
                self._retry_counts.pop(dkey, None)
                self._jitter_counts.pop(dkey, None)
                self._jitter_bases.pop(dkey, None)
                if self.world_model is not None and entry.cash_reservation_key:
                    self.world_model.release_cash(entry.cash_reservation_key)
                continue

            # Release cash reservation on any non-ok outcome
            if self.world_model is not None and entry.cash_reservation_key:
                self.world_model.release_cash(entry.cash_reservation_key)

            if res.status == "unsupported":
                self._circuit_broken.add(item.type)
                self._retry_counts.pop(dkey, None)
                self._jitter_counts.pop(dkey, None)
                self._jitter_bases.pop(dkey, None)
                # Purge any queued commands of this unsupported type
                self._queue = [q for q in self._queue if q.item.type != item.type]
                continue

            # Spiral terrain jitter solver for build_place spatial placement rejections
            if (
                item.type == "build_place"
                and res.status == "rejected"
                and res.error_code in SPATIAL_RETRY_ERRORS
            ):
                jitter_idx = self._jitter_counts.get(dkey, 0)
                if dkey not in self._jitter_bases:
                    pos = item.params.get("position") or {}
                    self._jitter_bases[dkey] = (
                        float(pos.get("x", 0.0)),
                        float(pos.get("y", 0.0)),
                        float(pos.get("z", 0.0)),
                        float(item.params.get("rotation_deg", 0.0)),
                    )

                fixed = item.params.get("require_wall") or item.params.get("building_type") == "HerbivoreFeeder_Ground"
                limit = len(self.spiral_jitter_candidates)
                if item.params.get("building_type") in ("FastFood", "ClothesShop", "ACU", "RangerCentre", "ExpeditionCentre", "Laboratory", "ResearchCenter"):
                    limit = min(limit, 2)
                if not fixed and jitter_idx < limit:
                    x0, y0, z0, rot0 = self._jitter_bases[dkey]
                    dx, dz, drot = self.spiral_jitter_candidates[jitter_idx]
                    new_params = dict(item.params)
                    new_params["position"] = {
                        "x": round(x0 + dx, 2),
                        "y": y0,
                        "z": round(z0 + dz, 2),
                    }
                    new_params["rotation_deg"] = round((rot0 + drot) % 360.0, 2)
                    self._jitter_counts[dkey] = jitter_idx + 1
                    self.jitter_retry_count += 1
                    jitter_item = item.model_copy(
                        update={
                            "cmd_id": f"{item.cmd_id}-j{jitter_idx + 1}-{uuid.uuid4().hex[:4]}",
                            "params": new_params,
                        }
                    )
                    self._queue.append(
                        QueuedCommand(
                            item=jitter_item,
                            enqueued_at=now,
                            ready_at=now + max(0.0, self.jitter_delay_sec),
                            attempts=entry.attempts + 1,
                            dedup_key=dkey,
                            cash_reservation_key=entry.cash_reservation_key,
                        )
                    )
                else:
                    self._jitter_counts.pop(dkey, None)
                    x0, _, z0, _ = self._jitter_bases.pop(dkey)
                    building_type = item.params.get("building_type")
                    if self.world_model is not None and building_type:
                        self.world_model.exhausted_sites.setdefault(building_type, []).append((x0, z0))
                    self.jitter_exhausted_count += 1
                continue

            if (
                res.status == "rejected"
                and res.error_code in BACKOFF_ONLY_ERRORS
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

        for listener in list(self._ack_listeners):
            listener(ack)

    def tick(self, now: Optional[float] = None, *, allow_dispatch: bool = True) -> Optional[CommandBatch]:
        """Advance the executor: handle timeouts, P0 preemption, and dispatch next batch."""
        now = time.monotonic() if now is None else now

        # 1. Check in-flight batch for timeout or P0 emergency preemption
        if self._in_flight is not None:
            elapsed = now - self._in_flight.sent_at
            timeout_sec = (
                self.async_ack_timeout_sec
                if any(c.type in ASYNC_BUILDER_COMMANDS for c in self._in_flight.batch.commands)
                else self.ack_timeout_sec
            )
            if elapsed >= timeout_sec:
                self.timeout_count += 1
                self.dispatcher.retire(self._in_flight.batch.batch_id)
                # Release any cash reservations on timed-out batch
                if self.world_model is not None:
                    for entry in self._in_flight.entries_by_cmd_id.values():
                        if entry.cash_reservation_key:
                            self.world_model.release_cash(entry.cash_reservation_key)
                self._in_flight = None
            elif (
                allow_dispatch and not self._in_flight.has_emergency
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

        if not allow_dispatch:
            return None
        # 2. Select ready commands sorted by (priority_rank, enqueued_at)
        frozen = self.world_model is not None and self.world_model.is_defcon_red
        ready = [
            q for q in self._queue
            if q.ready_at <= now and q.item.type not in self._circuit_broken
            and not (frozen and q.item.type in DEFCON_RED_FROZEN_COMMANDS)
        ]
        if not ready:
            return None

        ready.sort(key=lambda q: (PRIORITY_RANK[q.item.priority], q.enqueued_at))
        # One undo preview per batch. Independent non-builder commands may share it.
        selected = []
        building = False
        for entry in ready:
            if entry.item.type in ASYNC_BUILDER_COMMANDS:
                if building:
                    continue
                building = True
            selected.append(entry)
            if len(selected) >= self.max_batch_size:
                break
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
