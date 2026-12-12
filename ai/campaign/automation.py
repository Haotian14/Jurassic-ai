"""CampaignAutomationController: automated carcasses, junk fossils, DNA extraction & expeditions."""

from __future__ import annotations

import time
import uuid
from typing import Optional

from ..bridge.models import CommandItem
from ..bridge.world_model import WorldModel


class CampaignAutomationController:
    """Schedules campaign loop actions from WorldModel while respecting DEFCON_RED CapEx freeze.

    Automated responsibilities:
      1. Carcass removal (`dino_remove_carcass`) — zero-CapEx hygiene/safety.
      2. Junk mineral fossil selling (`fossil_sell_junk`) — zero-CapEx cash generation.
      3. DNA fossil extraction (`fossil_extract`) — CapEx, paused during DEFCON_RED.
      4. Expedition dispatch (`expedition_start`) — CapEx, paused during DEFCON_RED & requires cash > emergency floor.
    """

    def __init__(
        self,
        emergency_cash_floor: float = 250_000.0,
        expedition_cost_estimate: float = 100_000.0,
        extraction_cost_estimate: float = 25_000.0,
        preferred_dig_sites: Optional[list[str]] = None,
        carcass_cooldown_sec: float = 30.0,
        sell_cooldown_sec: float = 15.0,
        extract_cooldown_sec: float = 20.0,
        expedition_cooldown_sec: float = 30.0,
    ) -> None:
        self.emergency_cash_floor = emergency_cash_floor
        self.expedition_cost_estimate = expedition_cost_estimate
        self.extraction_cost_estimate = extraction_cost_estimate
        self.preferred_dig_sites: list[str] = list(preferred_dig_sites or [])
        self.carcass_cooldown_sec = carcass_cooldown_sec
        self.sell_cooldown_sec = sell_cooldown_sec
        self.extract_cooldown_sec = extract_cooldown_sec
        self.expedition_cooldown_sec = expedition_cooldown_sec
        self._cooldowns: dict[str, float] = {}
        self._dig_site_cursor: int = 0

    def _ready(self, key: str, cooldown_sec: float, now: float) -> bool:
        last = self._cooldowns.get(key)
        return last is None or (now - last) >= cooldown_sec

    def _mark(self, key: str, now: float) -> None:
        self._cooldowns[key] = now

    @staticmethod
    def _cmd_id(prefix: str) -> str:
        return f"{prefix}-{uuid.uuid4().hex[:6]}"

    def _pick_dig_site(self, world: WorldModel) -> Optional[str]:
        candidates: list[str] = []
        if world.campaign is not None and world.campaign.available_dig_site_ids:
            candidates = list(world.campaign.available_dig_site_ids)
        elif self.preferred_dig_sites:
            candidates = list(self.preferred_dig_sites)

        if not candidates:
            return None

        idx = self._dig_site_cursor % len(candidates)
        self._dig_site_cursor += 1
        return candidates[idx]

    def evaluate(
        self, world: WorldModel, now: Optional[float] = None
    ) -> list[CommandItem]:
        """Evaluate WorldModel and emit campaign automation commands."""
        if not world.ready:
            return []

        now = time.monotonic() if now is None else now
        commands: list[CommandItem] = []

        # 1. Carcass removal (zero-CapEx, prevents disease & rating penalty)
        dead_ids: list[str] = []
        seen_dead: set[str] = set()
        if world.campaign is not None:
            for did in world.campaign.dead_dino_ids:
                if did not in seen_dead:
                    dead_ids.append(did)
                    seen_dead.add(did)
        for d in world.dinosaurs:
            if d.is_dead and d.id not in seen_dead:
                dead_ids.append(d.id)
                seen_dead.add(d.id)

        for did in dead_ids:
            key = f"carcass:{did}"
            if self._ready(key, self.carcass_cooldown_sec, now):
                commands.append(
                    CommandItem(
                        cmd_id=self._cmd_id("carcass"),
                        type="dino_remove_carcass",
                        priority="high",
                        params={"target_id": did},
                    )
                )
                self._mark(key, now)

        campaign = world.campaign
        if campaign is None:
            return commands

        # 2. Sell junk mineral fossils (zero-CapEx, generates cash)
        for item_id in campaign.junk_fossil_ids:
            key = f"sell_junk:{item_id}"
            if self._ready(key, self.sell_cooldown_sec, now):
                commands.append(
                    CommandItem(
                        cmd_id=self._cmd_id("sell-junk"),
                        type="fossil_sell_junk",
                        priority="normal",
                        params={"item_id": int(item_id)},
                    )
                )
                self._mark(key, now)

        # DEFCON_RED freezes all non-emergency CapEx (extractions & expeditions)
        if world.is_defcon_red:
            return commands

        avail_capex = world.available_capex(self.emergency_cash_floor)

        # 3. DNA fossil extraction when slots free & cash above emergency floor
        free_slots = campaign.free_extraction_slots or 0
        if free_slots > 0 and campaign.extractable_fossil_ids:
            dispatched_extractions = 0
            for item_id in campaign.extractable_fossil_ids:
                if dispatched_extractions >= free_slots:
                    break
                if avail_capex < self.extraction_cost_estimate:
                    break
                key = f"extract:{item_id}"
                if self._ready(key, self.extract_cooldown_sec, now):
                    commands.append(
                        CommandItem(
                            cmd_id=self._cmd_id("extract"),
                            type="fossil_extract",
                            priority="normal",
                            params={"item_id": int(item_id)},
                        )
                    )
                    self._mark(key, now)
                    avail_capex -= self.extraction_cost_estimate
                    dispatched_extractions += 1

        # 4. Expedition dispatch when teams free & cash above emergency floor
        free_teams = campaign.free_expedition_teams or 0
        if free_teams > 0 and avail_capex >= self.expedition_cost_estimate:
            for _ in range(free_teams):
                if avail_capex < self.expedition_cost_estimate:
                    break
                site_id = self._pick_dig_site(world)
                if not site_id:
                    break
                key = f"expedition:{site_id}"
                if self._ready(key, self.expedition_cooldown_sec, now):
                    commands.append(
                        CommandItem(
                            cmd_id=self._cmd_id("expedition"),
                            type="expedition_start",
                            priority="low",
                            params={"site_id": site_id},
                        )
                    )
                    self._mark(key, now)
                    avail_capex -= self.expedition_cost_estimate

        return commands
