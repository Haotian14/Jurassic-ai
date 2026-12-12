"""Atomic command dispatcher (Python -> runtime/command.json -> JWE1 Lua Mod)."""

from __future__ import annotations

import time
import uuid
from pathlib import Path

from .models import CommandBatch, CommandItem


class CommandDispatcher:
    """Writes versioned CommandBatch JSON files atomically for Lua polling."""

    def __init__(self, command_path: Path) -> None:
        self.command_path = command_path

    def send(self, commands: list[CommandItem], ttl_ms: int = 5000) -> CommandBatch:
        now_ms = int(time.time() * 1000)
        batch = CommandBatch(
            batch_id=f"batch-{now_ms}-{uuid.uuid4().hex[:6]}",
            issued_at_ms=now_ms,
            ttl_ms=ttl_ms,
            commands=commands,
        )
        self.command_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.command_path.with_suffix(".json.tmp")
        tmp.write_text(batch.model_dump_json(indent=2), encoding="utf-8")
        tmp.replace(self.command_path)
        return batch
