"""State & Ack watchers for Jurassic-ai (ACSEDebug log-stream tail + JSON file fallback)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable, Optional

from pydantic import ValidationError

from .models import CommandAck, GameStateSnapshot

STATE_LOG_MARKER = "[JURASSIC_AI_STATE] "
ACK_LOG_MARKER = "[JURASSIC_AI_ACK] "
DEFAULT_JWE_LOG = Path(
    r"D:\SteamLibrary\steamapps\common\Jurassic World Evolution\Jurassic World Evolution.log"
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
    """Tails ACSEDebug's live-flushed JWE1 log for [JURASSIC_AI_STATE] and [JURASSIC_AI_ACK] frames."""

    def __init__(
        self,
        log_path: Path = DEFAULT_JWE_LOG,
        mirror_state_path: Optional[Path] = None,
        poll_interval_sec: float = 0.25,
    ) -> None:
        self.log_path = log_path
        self.mirror_state_path = mirror_state_path
        self.poll_interval_sec = poll_interval_sec
        self._offset: int = 0
        self._last_seq: Optional[int] = None

    def seek_to_end(self) -> None:
        if self.log_path.exists():
            self._offset = self.log_path.stat().st_size

    def _parse_state(self, line: str) -> Optional[GameStateSnapshot]:
        idx = line.find(STATE_LOG_MARKER)
        if idx == -1:
            return None
        payload = line[idx + len(STATE_LOG_MARKER) :].strip()
        if not payload:
            return None
        try:
            return GameStateSnapshot.model_validate(json.loads(payload))
        except (json.JSONDecodeError, ValidationError):
            return None

    def _parse_ack(self, line: str) -> Optional[CommandAck]:
        idx = line.find(ACK_LOG_MARKER)
        if idx == -1:
            return None
        payload = line[idx + len(ACK_LOG_MARKER) :].strip()
        if not payload:
            return None
        try:
            return CommandAck.model_validate(json.loads(payload))
        except (json.JSONDecodeError, ValidationError):
            return None

    def _mirror_snapshot(self, snap: GameStateSnapshot) -> None:
        if self.mirror_state_path is None:
            return
        try:
            self.mirror_state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.mirror_state_path.with_suffix(".json.tmp")
            tmp.write_text(snap.model_dump_json(indent=2), encoding="utf-8")
            tmp.replace(self.mirror_state_path)
        except OSError:
            pass

    def poll(self) -> tuple[Optional[GameStateSnapshot], list[CommandAck]]:
        """Read newly appended log bytes; return (latest_snapshot, new_acks)."""
        if not self.log_path.exists():
            return None, []

        try:
            size = self.log_path.stat().st_size
            if size < self._offset:
                self._offset = 0
                self._last_seq = None
            if size == self._offset:
                return None, []

            with self.log_path.open("r", encoding="utf-8", errors="replace") as f:
                f.seek(self._offset)
                chunk = f.read()
                self._offset = f.tell()
        except OSError:
            return None, []

        latest: Optional[GameStateSnapshot] = None
        acks: list[CommandAck] = []
        for line in chunk.splitlines():
            snap = self._parse_state(line)
            if snap is not None:
                latest = snap
                continue
            ack = self._parse_ack(line)
            if ack is not None:
                acks.append(ack)

        if latest is not None:
            self._last_seq = latest.seq
            self._mirror_snapshot(latest)
        return latest, acks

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
