"""Unified WorldModel fusing Protocol v0.2 Fast/Delta/Macro/Map streams + v0.1 fallback."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Literal, Optional

from .models import (
    BrokenFenceState,
    BuildingState,
    CampaignState,
    DeltaFrame,
    DinosaurState,
    FastFrame,
    GameStateSnapshot,
    GuestsState,
    MacroFrame,
    MapChunk,
    ParkState,
    PowerState,
    RatingsState,
    ReputationState,
    SabotageState,
    Vec3,
    WeatherState,
)
from .watcher import PollResult

DefconLevel = Literal["DEFCON_GREEN", "DEFCON_RED"]


@dataclass
class BuildableMap:
    """Reassembled buildable/occupancy grid from [JAI_MAP] chunks."""

    map_id: Optional[str] = None
    island_id: Optional[str] = None
    origin: Optional[Vec3] = None
    size: Optional[Vec3] = None
    step_m: Optional[float] = None
    cols: Optional[int] = None
    total_rows: Optional[int] = None
    total_chunks: int = 0
    chunks: dict[int, list[str]] = field(default_factory=dict)

    @property
    def is_complete(self) -> bool:
        return self.total_chunks > 0 and len(self.chunks) >= self.total_chunks

    @property
    def rows(self) -> list[str]:
        out: list[str] = []
        for idx in sorted(self.chunks.keys()):
            out.extend(self.chunks[idx])
        return out

    def cell_counts(self) -> dict[str, int]:
        counts = {"buildable": 0, "blocked": 0, "outside": 0}
        for row in self.rows:
            counts["buildable"] += row.count(".")
            counts["blocked"] += row.count("#")
            counts["outside"] += row.count("X")
        return counts


class WorldModel:
    """Digital Twin reconciling rate-split telemetry, reservations, and DEFCON state."""

    def __init__(self, defcon_cooldown_sec: float = 0.0) -> None:
        self.defcon_cooldown_sec = defcon_cooldown_sec
        self.reset()

    def reset(self) -> None:
        """Reset all island-local state (called on game restart or island switch)."""
        self.schema_version: Literal["0.1.0", "0.2.0"] = "0.2.0"
        self.last_fast_seq: Optional[int] = None
        self.last_delta_seq: Optional[int] = None
        self.last_macro_seq: Optional[int] = None
        self.timestamp_ms: int = 0
        self.game_time_sec: Optional[float] = None
        self.is_paused: Optional[bool] = None
        self.island_id: Optional[str] = None

        self.park: Optional[ParkState] = None
        self.weather: Optional[WeatherState] = None
        self.sabotage: Optional[SabotageState] = None
        self.dinosaurs: list[DinosaurState] = []
        self.buildings: list[BuildingState] = []
        self.broken_fences: list[BrokenFenceState] = []
        self.ratings: Optional[RatingsState] = None
        self.guests: Optional[GuestsState] = None
        self.power: Optional[PowerState] = None
        self.reputation: Optional[ReputationState] = None
        self.campaign: Optional[CampaignState] = None
        self.alerts: list[dict] = []
        self.buildable_map: BuildableMap = BuildableMap()
        # Grid probes miss some roads and network obstructions. Keep exhausted
        # sites per building type until this island session ends.
        self.exhausted_sites: dict[str, list[tuple[float, float]]] = {}

        # In-flight reservations
        self._reserved_cash: dict[str, float] = {}
        self._reserved_targets: dict[str, float] = {}

        # DEFCON state
        self._defcon: DefconLevel = "DEFCON_GREEN"
        self._last_red_ts: Optional[float] = None
        self.reset_count: int = getattr(self, "reset_count", 0) + 1

    # ------------------------------------------------------------------
    # Frame ingestion
    # ------------------------------------------------------------------

    def _check_session_reset(
        self, new_seq: int, new_island_id: Optional[str] = None
    ) -> bool:
        seq_reset = self.last_fast_seq is not None and new_seq < self.last_fast_seq
        island_changed = (
            self.island_id is not None
            and new_island_id is not None
            and new_island_id != self.island_id
        )
        if seq_reset or island_changed:
            self.reset()
            return True
        return False

    def apply_fast(self, frame: FastFrame, now: Optional[float] = None) -> None:
        self._check_session_reset(frame.seq, frame.island_id)
        self.schema_version = "0.2.0"
        self.last_fast_seq = frame.seq
        self.timestamp_ms = frame.timestamp_ms
        self.game_time_sec = frame.game_time_sec
        self.is_paused = frame.is_paused
        if frame.island_id is not None:
            self.island_id = frame.island_id
        self.park = frame.park
        self.weather = frame.weather
        self.sabotage = frame.sabotage
        self.dinosaurs = list(frame.dinosaurs)
        self._refresh_defcon(now)

    def apply_delta(self, frame: DeltaFrame, now: Optional[float] = None) -> None:
        if self.last_delta_seq is not None and frame.seq < self.last_delta_seq:
            # Delta sequence wrapped due to restart
            self.buildings = []
            self.broken_fences = []
        self.last_delta_seq = frame.seq
        if frame.timestamp_ms is not None:
            self.timestamp_ms = max(self.timestamp_ms, frame.timestamp_ms)
        self.buildings = list(frame.buildings)
        self.broken_fences = list(frame.broken_fences)
        self._refresh_defcon(now)

    def apply_macro(self, frame: MacroFrame, now: Optional[float] = None) -> None:
        if self.last_macro_seq is not None and frame.seq < self.last_macro_seq:
            self.ratings = None
            self.guests = None
            self.power = None
            self.reputation = None
            self.campaign = None
        self.last_macro_seq = frame.seq
        if frame.timestamp_ms is not None:
            self.timestamp_ms = max(self.timestamp_ms, frame.timestamp_ms)
        if frame.ratings is not None:
            self.ratings = frame.ratings
        if frame.guests is not None:
            self.guests = frame.guests
        if frame.power is not None:
            self.power = frame.power
        if frame.reputation is not None:
            self.reputation = frame.reputation
        if frame.campaign is not None:
            self.campaign = frame.campaign
        self._refresh_defcon(now)

    def apply_map_chunk(self, chunk: MapChunk) -> None:
        new_map = (
            chunk.chunk_index == 0
            or (
                chunk.map_id is not None
                and self.buildable_map.map_id is not None
                and chunk.map_id != self.buildable_map.map_id
            )
            or (
                chunk.island_id is not None
                and self.buildable_map.island_id is not None
                and chunk.island_id != self.buildable_map.island_id
            )
        )
        if new_map:
            self.buildable_map = BuildableMap(
                map_id=chunk.map_id,
                island_id=chunk.island_id or self.island_id,
                origin=chunk.origin,
                size=chunk.size,
                step_m=chunk.step_m,
                cols=chunk.cols,
                total_rows=chunk.rows,
                total_chunks=chunk.total_chunks,
            )
        else:
            if chunk.map_id is not None:
                self.buildable_map.map_id = chunk.map_id
            if chunk.origin is not None:
                self.buildable_map.origin = chunk.origin
            if chunk.size is not None:
                self.buildable_map.size = chunk.size
            if chunk.step_m is not None:
                self.buildable_map.step_m = chunk.step_m
            if chunk.cols is not None:
                self.buildable_map.cols = chunk.cols
            if chunk.rows is not None:
                self.buildable_map.total_rows = chunk.rows
            self.buildable_map.total_chunks = max(
                self.buildable_map.total_chunks, chunk.total_chunks
            )
        self.buildable_map.chunks[chunk.chunk_index] = list(chunk.row_data)

    def apply_legacy_snapshot(
        self, snap: GameStateSnapshot, now: Optional[float] = None
    ) -> None:
        self._check_session_reset(snap.seq, snap.island_id)
        self.schema_version = snap.schema_version
        self.last_fast_seq = snap.seq
        self.timestamp_ms = snap.timestamp_ms
        self.game_time_sec = snap.game_time_sec
        self.is_paused = snap.is_paused
        if snap.island_id is not None:
            self.island_id = snap.island_id
        self.park = snap.park
        self.weather = snap.weather
        self.sabotage = snap.sabotage
        self.dinosaurs = list(snap.dinosaurs)
        self.buildings = list(snap.buildings)
        self.broken_fences = list(snap.broken_fences)
        if snap.ratings is not None:
            self.ratings = snap.ratings
        if snap.guests is not None:
            self.guests = snap.guests
        if snap.power is not None:
            self.power = snap.power
        if snap.reputation is not None:
            self.reputation = snap.reputation
        if snap.campaign is not None:
            self.campaign = snap.campaign
        self.alerts = list(snap.alerts)
        self._refresh_defcon(now)

    def apply_poll_result(
        self, poll_result: PollResult, now: Optional[float] = None
    ) -> bool:
        """Ingest all frames from a LogStateWatcher.poll_frames() call."""
        changed = False
        for snap in poll_result.legacy_snapshots:
            self.apply_legacy_snapshot(snap, now=now)
            changed = True
        for f in poll_result.fast_frames:
            self.apply_fast(f, now=now)
            changed = True
        for d in poll_result.delta_frames:
            self.apply_delta(d, now=now)
            changed = True
        for m in poll_result.macro_frames:
            self.apply_macro(m, now=now)
            changed = True
        for c in poll_result.map_chunks:
            self.apply_map_chunk(c)
            changed = True
        return changed

    # ------------------------------------------------------------------
    # DEFCON & Cash / Target Reservations
    # ------------------------------------------------------------------

    def _is_red_condition(self) -> bool:
        if self.weather is not None:
            if self.weather.storm_warning or (self.weather.active_storm_count or 0) > 0:
                return True
        if self.sabotage is not None:
            if (
                self.sabotage.active
                or self.sabotage.all_gates_open
                or self.sabotage.dino_poisoning
                or self.sabotage.power_failure
            ):
                return True
        for d in self.dinosaurs:
            if d.is_escaped and not d.is_dead and not d.is_sedated:
                return True
        if self.power is not None and (self.power.surge_count or 0) > 0:
            return True
        if len(self.buildings) >= 4:
            unpowered = sum(1 for b in self.buildings if b.is_powered is False)
            if unpowered / len(self.buildings) > 0.25:
                return True
        return False

    def _refresh_defcon(self, now: Optional[float] = None) -> None:
        now = time.monotonic() if now is None else now
        if self._is_red_condition():
            self._defcon = "DEFCON_RED"
            self._last_red_ts = now
        elif (
            self.defcon_cooldown_sec > 0.0
            and self._last_red_ts is not None
            and (now - self._last_red_ts) < self.defcon_cooldown_sec
        ):
            self._defcon = "DEFCON_RED"
        else:
            self._defcon = "DEFCON_GREEN"

    @property
    def defcon(self) -> DefconLevel:
        return self._defcon

    @property
    def is_defcon_red(self) -> bool:
        return self._defcon == "DEFCON_RED"

    def reserve_cash(self, key: str, amount: float) -> None:
        if amount > 0:
            self._reserved_cash[key] = amount

    def release_cash(self, key: str) -> None:
        self._reserved_cash.pop(key, None)

    @property
    def total_reserved_cash(self) -> float:
        return sum(self._reserved_cash.values())

    def available_capex(self, emergency_cash_floor: float = 250_000.0) -> float:
        cash = self.park.cash if self.park is not None else 0.0
        return max(0.0, cash - emergency_cash_floor - self.total_reserved_cash)

    def reserve_target(
        self, key: str, ttl_sec: float, now: Optional[float] = None
    ) -> None:
        now = time.monotonic() if now is None else now
        self._reserved_targets[key] = now + ttl_sec

    def release_target(self, key: str) -> None:
        self._reserved_targets.pop(key, None)

    def is_target_reserved(self, key: str, now: Optional[float] = None) -> bool:
        now = time.monotonic() if now is None else now
        exp = self._reserved_targets.get(key)
        if exp is None:
            return False
        if now >= exp:
            self._reserved_targets.pop(key, None)
            return False
        return True

    def prune_expired_reservations(self, now: Optional[float] = None) -> None:
        now = time.monotonic() if now is None else now
        expired = [k for k, exp in self._reserved_targets.items() if now >= exp]
        for k in expired:
            self._reserved_targets.pop(k, None)

    # ------------------------------------------------------------------
    # Unified Snapshot View
    # ------------------------------------------------------------------

    @property
    def ready(self) -> bool:
        return self.park is not None and self.last_fast_seq is not None

    def to_snapshot(self) -> Optional[GameStateSnapshot]:
        """Return a coherent GameStateSnapshot fusing all received streams."""
        if not self.ready or self.park is None or self.last_fast_seq is None:
            return None

        park_merged = self.park.model_copy()
        if self.ratings is not None:
            if park_merged.star_rating is None:
                park_merged.star_rating = self.ratings.island_stars
            if park_merged.dinosaur_rating is None:
                park_merged.dinosaur_rating = self.ratings.dinosaur_stars
            if park_merged.facility_rating is None:
                park_merged.facility_rating = self.ratings.visitor_stars
        if self.guests is not None and park_merged.guest_count is None:
            park_merged.guest_count = self.guests.total

        return GameStateSnapshot(
            schema_version=self.schema_version,
            seq=self.last_fast_seq,
            timestamp_ms=self.timestamp_ms,
            game_time_sec=self.game_time_sec,
            is_paused=self.is_paused,
            island_id=self.island_id,
            park=park_merged,
            weather=self.weather,
            sabotage=self.sabotage,
            dinosaurs=list(self.dinosaurs),
            buildings=list(self.buildings),
            broken_fences=list(self.broken_fences),
            ratings=self.ratings,
            guests=self.guests,
            power=self.power,
            reputation=self.reputation,
            campaign=self.campaign,
            alerts=list(self.alerts),
        )
