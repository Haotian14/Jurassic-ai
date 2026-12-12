"""Deterministic, highest-priority Emergency Reflex State Machine (Phase 2)."""

from __future__ import annotations

import time
import uuid

from ..bridge.models import CommandAck, CommandItem, GameStateSnapshot


class EmergencyReflexFSM:
    """Evaluates each GameStateSnapshot and emits urgent reflex commands with cooldowns.

    Priority order:
      1. Storm warning -> open all visitor shelters; storm cleared -> close all shelters
      2. Escaped / rampaging dinosaur -> dispatch ACU helicopter to tranquilize
      3. Diseased dinosaur -> dispatch Ranger team to medicate
      4. Damaged building -> dispatch Ranger team to repair
      5. Low feeder (<= 25%) -> dispatch Ranger team to resupply
    """

    def __init__(
        self,
        shelter_cooldown_sec: float = 15.0,
        vehicle_target_cooldown_sec: float = 30.0,
        feeder_resupply_threshold: float = 0.25,
    ) -> None:
        self.shelter_cooldown_sec = shelter_cooldown_sec
        self.vehicle_target_cooldown_sec = vehicle_target_cooldown_sec
        self.feeder_resupply_threshold = feeder_resupply_threshold
        self._cooldowns: dict[str, float] = {}
        self._storm_opened_shelters: bool = False
        self._shelter_order: tuple[str, bool] | None = None

    def handle_ack(self, ack: CommandAck) -> None:
        if self._shelter_order is None:
            return
        cmd_id, opening = self._shelter_order
        for result in ack.results:
            if result.cmd_id == cmd_id:
                if result.status == "ok":
                    self._storm_opened_shelters = opening
                self._shelter_order = None
                return

    def _ready(self, key: str, cooldown_sec: float, now: float) -> bool:
        last = self._cooldowns.get(key)
        return last is None or (now - last) >= cooldown_sec

    def _mark(self, key: str, now: float) -> None:
        self._cooldowns[key] = now

    @staticmethod
    def _cmd_id(prefix: str) -> str:
        return f"{prefix}-{uuid.uuid4().hex[:6]}"

    def evaluate(
        self, snap: GameStateSnapshot, now: float | None = None
    ) -> list[CommandItem]:
        now = time.monotonic() if now is None else now
        commands: list[CommandItem] = []

        # 1. Storm Reflex (Shelters)
        if snap.weather is not None:
            storm_active = bool(snap.weather.storm_warning or (snap.weather.active_storm_count or 0) > 0)
            shelters_open = snap.park.shelters_open

            # A park without shelters reports neither open nor closed. Avoid
            # reissuing a successful blanket order every 15 s in that case.
            if storm_active and (shelters_open is False or
                                 (shelters_open is None and not self._storm_opened_shelters)):
                if self._ready("shelter:open", self.shelter_cooldown_sec, now):
                    commands.append(
                        CommandItem(
                            cmd_id=self._cmd_id("shelter-open"),
                            type="shelter_open_all",
                            priority="emergency",
                            params={},
                        )
                    )
                    self._mark("shelter:open", now)
                    self._shelter_order = (commands[-1].cmd_id, True)
            elif storm_active and shelters_open and self._shelter_order:
                self._storm_opened_shelters = True
            elif not storm_active and self._storm_opened_shelters:
                if shelters_open is False:
                    self._storm_opened_shelters = False
                    self._shelter_order = None
                elif self._ready("shelter:close", self.shelter_cooldown_sec, now):
                    commands.append(
                        CommandItem(
                            cmd_id=self._cmd_id("shelter-close"),
                            type="shelter_close_all",
                            priority="high",
                            params={},
                        )
                    )
                    self._mark("shelter:close", now)
                    self._shelter_order = (commands[-1].cmd_id, False)

        # 2. Escaped / Fence-Attacking Dinosaur Reflex (ACU Tranquilize)
        for d in snap.dinosaurs:
            if d.is_dead or d.is_sedated:
                continue
            if d.is_escaped:
                key = f"acu:{d.id}"
                if self._ready(key, self.vehicle_target_cooldown_sec, now):
                    commands.append(
                        CommandItem(
                            cmd_id=self._cmd_id("acu-tranq"),
                            type="acu_tranquilize",
                            priority="emergency",
                            params={"target_id": d.id, "species": d.species},
                        )
                    )
                    self._mark(key, now)

        # 3. Diseased Dinosaur Reflex (Ranger Medicate)
        for d in snap.dinosaurs:
            if d.is_dead:
                continue
            if d.is_diseased:
                key = f"medicate:{d.id}"
                if self._ready(key, self.vehicle_target_cooldown_sec, now):
                    commands.append(
                        CommandItem(
                            cmd_id=self._cmd_id("ranger-med"),
                            type="ranger_medicate",
                            priority="high",
                            params={"target_id": d.id, "disease_id": d.disease_id},
                        )
                    )
                    self._mark(key, now)

        # 4 & 5. Building Damage & Feeder Resupply Reflex (Ranger)
        for b in snap.buildings:
            if b.is_damaged and not b.is_under_repair:
                key = f"repair:{b.id}"
                if self._ready(key, self.vehicle_target_cooldown_sec, now):
                    commands.append(
                        CommandItem(
                            cmd_id=self._cmd_id("ranger-repair"),
                            type="ranger_repair",
                            priority="high",
                            params={"target_id": b.id},
                        )
                    )
                    self._mark(key, now)

            if (
                b.feeder_reserves is not None
                and b.feeder_reserves <= self.feeder_resupply_threshold
            ):
                key = f"feeder:{b.id}"
                if self._ready(key, self.vehicle_target_cooldown_sec, now):
                    commands.append(
                        CommandItem(
                            cmd_id=self._cmd_id("ranger-feeder"),
                            type="ranger_resupply_feeder",
                            priority="normal",
                            params={"target_id": b.id},
                        )
                    )
                    self._mark(key, now)

        # 6. Broken Fence / Power Network Element Reflex (Ranger Repair)
        for fence in snap.broken_fences:
            if not fence.is_under_repair:
                key = f"repair-fence:{fence.id}"
                if self._ready(key, self.vehicle_target_cooldown_sec, now):
                    commands.append(
                        CommandItem(
                            cmd_id=self._cmd_id("ranger-repair-fence"),
                            type="ranger_repair",
                            priority="high",
                            params={"target_id": fence.id},
                        )
                    )
                    self._mark(key, now)

        return commands
