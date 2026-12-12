"""Atomic command dispatcher (Python -> runtime/command.json -> JWE1 Lua Mod)."""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Optional

from .models import CommandBatch, CommandItem


class CommandDispatcher:
    """Writes versioned CommandBatch JSON files atomically for Lua polling."""

    def __init__(self, command_path: Path) -> None:
        self.command_path = command_path

    def retire(self, batch_id: str) -> None:
        """Remove our single-writer mailbox entry so reload cannot replay it."""
        try:
            payload = json.loads(self.command_path.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and payload.get("batch_id") == batch_id:
                self.command_path.unlink(missing_ok=True)
        except (OSError, ValueError):
            # A missing, locked or malformed mailbox is not ours to replace.
            return

    def send(
        self,
        commands: list[CommandItem],
        ttl_ms: int = 5000,
        ref_fast_seq: Optional[int] = None,
        max_seq_lag: Optional[int] = None,
    ) -> CommandBatch:
        now_ms = int(time.time() * 1000)
        batch = CommandBatch(
            schema_version="0.2.0",
            batch_id=f"batch-{now_ms}-{uuid.uuid4().hex[:6]}",
            issued_at_ms=now_ms,
            ttl_ms=ttl_ms,
            ref_fast_seq=ref_fast_seq,
            max_seq_lag=max_seq_lag,
            commands=commands,
        )
        self.command_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.command_path.with_suffix(".json.tmp")
        tmp.write_text(batch.model_dump_json(indent=2), encoding="utf-8")
        tmp.replace(self.command_path)
        return batch
