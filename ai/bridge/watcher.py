"""State & Ack watchers for Jurassic-ai (Protocol v0.2 multi-stream + v0.1 fallback)."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional, TypeVar

from pydantic import BaseModel, ValidationError

from .models import (
    CatalogChunk,
    CommandAck,
    DeltaFrame,
    FastFrame,
    GameStateSnapshot,
    MacroFrame,
    MapChunk,
)

FAST_LOG_MARKER = "[JAI_FAST] "
DELTA_LOG_MARKER = "[JAI_DELTA] "
MACRO_LOG_MARKER = "[JAI_MACRO] "
MAP_LOG_MARKER = "[JAI_MAP] "
CATALOG_LOG_MARKER = "[JAI_CATALOG] "
STATE_LOG_MARKER = "[JURASSIC_AI_STATE] "
ACK_LOG_MARKER = "[JURASSIC_AI_ACK] "

DEFAULT_JWE_LOG = Path(
    r"D:\SteamLibrary\steamapps\common\Jurassic World Evolution\Jurassic World Evolution.log"
)

_T = TypeVar("_T", bound=BaseModel)


@dataclass
class PollResult:
    """All frames parsed from a single incremental read of the JWE1 log."""

    fast_frames: list[FastFrame] = field(default_factory=list)
    delta_frames: list[DeltaFrame] = field(default_factory=list)
    macro_frames: list[MacroFrame] = field(default_factory=list)
    map_chunks: list[MapChunk] = field(default_factory=list)
    catalog_chunks: list[CatalogChunk] = field(default_factory=list)
    legacy_snapshots: list[GameStateSnapshot] = field(default_factory=list)
    acks: list[CommandAck] = field(default_factory=list)

    @property
    def has_telemetry(self) -> bool:
        return bool(
            self.fast_frames
            or self.delta_frames
            or self.macro_frames
            or self.map_chunks
            or self.catalog_chunks
            or self.legacy_snapshots
        )


class StateWatcher:
    """Polls a standalone JSON file (runtime/state.json) for GameStateSnapshot updates."""

    def __init__(self, state_path: Path, poll_interval_sec: float = 0.25) -> None:
        self.state_path = state_path
        self.poll_interval_sec = poll_interval_sec
        self._last_seq: Optional[int] = None
        self._last_mtime_ns: Optional[int] = None

    def read_once(self) -> Optional[GameStateSnapshot]:
        if not self.state_path.exists():
            return None
        try:
            stat = self.state_path.stat()
            if self._last_mtime_ns == stat.st_mtime_ns:
                return None
            raw = self.state_path.read_text(encoding="utf-8")
            if not raw.strip():
                return None
            snapshot = GameStateSnapshot.model_validate(json.loads(raw))
        except (OSError, json.JSONDecodeError, ValidationError):
            return None

        if self._last_seq is not None and snapshot.seq == self._last_seq:
            self._last_mtime_ns = stat.st_mtime_ns
            return None

        self._last_seq = snapshot.seq
        self._last_mtime_ns = stat.st_mtime_ns
        return snapshot

    def watch(self, on_snapshot: Callable[[GameStateSnapshot], None]) -> None:
        while True:
            snap = self.read_once()
            if snap is not None:
                on_snapshot(snap)
            time.sleep(self.poll_interval_sec)


class LogStateWatcher:
    """Tails ACSEDebug's live-flushed JWE1 log for v0.2 streams, v0.1 snapshots, and Acks."""

    def __init__(
        self,
        log_path: Path = DEFAULT_JWE_LOG,
        mirror_state_path: Optional[Path] = None,
        poll_interval_sec: float = 0.25,
        mirror_interval_sec: float = 5.0,
    ) -> None:
        self.log_path = log_path
        self.mirror_state_path = mirror_state_path
        self.poll_interval_sec = poll_interval_sec
        self.mirror_interval_sec = mirror_interval_sec
        self._offset: int = 0
        self._last_seq: Optional[int] = None
        self._last_mirror_ts: float = 0.0

    def seek_to_end(self) -> None:
        if self.log_path.exists():
            self._offset = self.log_path.stat().st_size

    @staticmethod
    def _parse_marked(line: str, marker: str, model_cls: type[_T]) -> Optional[_T]:
        idx = line.find(marker)
        if idx == -1:
            return None
        payload = line[idx + len(marker) :].strip()
        if not payload:
            return None
        try:
            return model_cls.model_validate(json.loads(payload))
        except (json.JSONDecodeError, ValidationError):
            return None

    def _parse_fast(self, line: str) -> Optional[FastFrame]:
        return self._parse_marked(line, FAST_LOG_MARKER, FastFrame)

    def _parse_delta(self, line: str) -> Optional[DeltaFrame]:
        return self._parse_marked(line, DELTA_LOG_MARKER, DeltaFrame)

    def _parse_macro(self, line: str) -> Optional[MacroFrame]:
        return self._parse_marked(line, MACRO_LOG_MARKER, MacroFrame)

    def _parse_map(self, line: str) -> Optional[MapChunk]:
        return self._parse_marked(line, MAP_LOG_MARKER, MapChunk)

    def _parse_catalog(self, line: str) -> Optional[CatalogChunk]:
        return self._parse_marked(line, CATALOG_LOG_MARKER, CatalogChunk)

    def _parse_state(self, line: str) -> Optional[GameStateSnapshot]:
        return self._parse_marked(line, STATE_LOG_MARKER, GameStateSnapshot)

    def _parse_ack(self, line: str) -> Optional[CommandAck]:
        return self._parse_marked(line, ACK_LOG_MARKER, CommandAck)

    def mirror_snapshot(self, snap: GameStateSnapshot, force: bool = False) -> None:
        if self.mirror_state_path is None:
            return
        now = time.monotonic()
        if not force and (now - self._last_mirror_ts) < self.mirror_interval_sec:
            return
        try:
            self.mirror_state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.mirror_state_path.with_suffix(".json.tmp")
            tmp.write_text(snap.model_dump_json(indent=2), encoding="utf-8")
            tmp.replace(self.mirror_state_path)
            self._last_mirror_ts = now
        except OSError:
            pass

    def _read_new_chunk(self) -> str:
        if not self.log_path.exists():
            return ""
        try:
            size = self.log_path.stat().st_size
            if size < self._offset:
                self._offset = 0
                self._last_seq = None
            if size == self._offset:
                return ""

            with self.log_path.open("r", encoding="utf-8", errors="replace") as f:
                f.seek(self._offset)
                chunk = f.read()
                self._offset = f.tell()
            return chunk
        except OSError:
            return ""

    def poll_frames(self) -> PollResult:
        """Read newly appended log bytes and parse all v0.2 & v0.1 frames + Acks."""
        result = PollResult()
        chunk = self._read_new_chunk()
        if not chunk:
            return result

        for line in chunk.splitlines():
            if FAST_LOG_MARKER in line:
                frame = self._parse_fast(line)
                if frame is not None:
                    result.fast_frames.append(frame)
                continue
            if DELTA_LOG_MARKER in line:
                frame = self._parse_delta(line)
                if frame is not None:
                    result.delta_frames.append(frame)
                continue
            if MACRO_LOG_MARKER in line:
                frame = self._parse_macro(line)
                if frame is not None:
                    result.macro_frames.append(frame)
                continue
            if MAP_LOG_MARKER in line:
                frame = self._parse_map(line)
                if frame is not None:
                    result.map_chunks.append(frame)
                continue
            if CATALOG_LOG_MARKER in line:
                frame = self._parse_catalog(line)
                if frame is not None:
                    result.catalog_chunks.append(frame)
                continue
            if ACK_LOG_MARKER in line:
                ack = self._parse_ack(line)
                if ack is not None:
                    result.acks.append(ack)
                continue
            if STATE_LOG_MARKER in line:
                snap = self._parse_state(line)
                if snap is not None:
                    result.legacy_snapshots.append(snap)

        return result

    def poll(self) -> tuple[Optional[GameStateSnapshot], list[CommandAck]]:
        """Backward-compatible poll returning (latest_snapshot, new_acks)."""
        res = self.poll_frames()
        latest: Optional[GameStateSnapshot] = None

        if res.legacy_snapshots:
            latest = res.legacy_snapshots[-1]
        elif res.fast_frames:
            f = res.fast_frames[-1]
            latest = GameStateSnapshot(
                schema_version="0.2.0",
                seq=f.seq,
                timestamp_ms=f.timestamp_ms,
                game_time_sec=f.game_time_sec,
                is_paused=f.is_paused,
                island_id=f.island_id,
                park=f.park,
                weather=f.weather,
                sabotage=f.sabotage,
                dinosaurs=f.dinosaurs,
            )

        if latest is not None:
            self._last_seq = latest.seq
            self.mirror_snapshot(latest)
        return latest, res.acks

    def read_latest(self) -> Optional[GameStateSnapshot]:
        latest, _ = self.poll()
        return latest

    def watch(
        self,
        on_snapshot: Callable[[GameStateSnapshot], None],
        on_ack: Optional[Callable[[CommandAck], None]] = None,
    ) -> None:
        while True:
            snap, acks = self.poll()
            if on_ack is not None:
                for ack in acks:
                    on_ack(ack)
            if snap is not None:
                on_snapshot(snap)
            time.sleep(self.poll_interval_sec)
