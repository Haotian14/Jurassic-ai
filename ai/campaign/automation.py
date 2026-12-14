"""CampaignAutomationController: automated carcasses, fossils, DNA extraction, research & expeditions."""

from __future__ import annotations

import time
import uuid
from typing import Any, Optional

from ..bridge.models import CommandItem
from ..bridge.world_model import WorldModel

_TIER1_TECH_KEYWORDS: tuple[str, ...] = (
    "power",
    "output",
    "outage",
    "storm",
    "defence",
    "defense",
    "dig",
    "yield",
    "extract",
    "expedition",
    "team",
    "vaccine",
    "disease",
    "cure",
)
_TIER2_TECH_KEYWORDS: tuple[str, ...] = (
    "fence",
    "wall",
    "electric",
    "steel",
    "concrete",
    "hotel",
    "monorail",
    "transport",
    "incubat",
    "hatchery",
    "speed",
    "capacity",
    "upkeep",
)
_TIER3_TECH_KEYWORDS: tuple[str, ...] = (
    "gene",
    "genetic",
    "genome",
    "mod",
    "viability",
    "lifespan",
    "rating",
    "skin",
    "cosmetic",
    "trait",
    "fastfood",
    "restaurant",
    "arcade",
    "clothes",
    "viewing",
)


class CampaignAutomationController:
    """Schedules campaign loop actions from WorldModel while respecting DEFCON_RED CapEx freeze.

    Automated responsibilities:
      1. Carcass removal (`dino_remove_carcass`) — zero-CapEx hygiene/safety.
      2. Junk mineral & redundant DNA fossil selling (`fossil_sell_junk`, `fossil_sell_redundant`).
      3. DNA fossil extraction (`fossil_extract`) — CapEx, paused during DEFCON_RED.
      4. Expedition dispatch (`expedition_start`) — CapEx, paused during DEFCON_RED & requires cash > emergency floor.
      5. Tiered autonomous research (`research_start`) — CapEx, paused during DEFCON_RED.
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
        research_cooldown_sec: float = 30.0,
    ) -> None:
        self.emergency_cash_floor = emergency_cash_floor
        self.expedition_cost_estimate = expedition_cost_estimate
        self.extraction_cost_estimate = extraction_cost_estimate
        self.preferred_dig_sites: list[str] = list(preferred_dig_sites or [])
        self.carcass_cooldown_sec = carcass_cooldown_sec
        self.sell_cooldown_sec = sell_cooldown_sec
        self.extract_cooldown_sec = extract_cooldown_sec
        self.expedition_cooldown_sec = expedition_cooldown_sec
        self.research_cooldown_sec = research_cooldown_sec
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

        # 2. Sell junk mineral fossils & redundant DNA fossils (zero-CapEx, generates cash & frees space)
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

        redundant_ids = list(getattr(campaign, "redundant_fossil_ids", None) or [])
        inv_size = getattr(campaign, "fossil_inventory_size", None)
        inv_cap = getattr(campaign, "fossil_inventory_capacity", None)
        near_full = (
            inv_size is not None
            and inv_cap is not None
            and inv_cap > 0
            and inv_size >= max(0, inv_cap - 2)
        )
        if redundant_ids:
            for item_id in redundant_ids:
                key = f"sell_redundant:{item_id}"
                if self._ready(key, self.sell_cooldown_sec, now):
                    commands.append(
                        CommandItem(
                            cmd_id=self._cmd_id("sell-redundant"),
                            type="fossil_sell_redundant",
                            priority="normal",
                            params={"item_id": int(item_id)},
                        )
                    )
                    self._mark(key, now)
        elif near_full:
            key = "sell_redundant:sweep"
            if self._ready(key, self.sell_cooldown_sec, now):
                commands.append(
                    CommandItem(
                        cmd_id=self._cmd_id("sell-redundant"),
                        type="fossil_sell_redundant",
                        priority="normal",
                        params={},
                    )
                )
                self._mark(key, now)

        # DEFCON_RED freezes all non-emergency CapEx (extractions, expeditions & research)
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

        # 5. Tiered autonomous research when research teams free & avail_capex covers cost
        free_research = getattr(campaign, "free_research_teams", None) or 0
        available_techs = list(getattr(campaign, "available_techs", None) or [])
        if free_research > 0 and available_techs:
            ranked_techs: list[tuple[int, float, int]] = []
            for tech in available_techs:
                tid, name, cost, subcat = self._parse_tech_entry(tech)
                if tid is None:
                    continue
                tier = self._classify_tech_tier(name, subcat)
                if tier is not None:
                    ranked_techs.append((tier, cost, tid))
            ranked_techs.sort(key=lambda t: (t[0], t[1], t[2]))

            dispatched_research = 0
            for _, cost, tid in ranked_techs:
                if dispatched_research >= free_research:
                    break
                if avail_capex < cost:
                    continue
                key = f"research:{tid}"
                if self._ready(key, self.research_cooldown_sec, now):
                    commands.append(
                        CommandItem(
                            cmd_id=self._cmd_id("research"),
                            type="research_start",
                            priority="normal",
                            params={"tech_id": tid},
                        )
                    )
                    self._mark(key, now)
                    avail_capex -= cost
                    dispatched_research += 1

        return commands

    @staticmethod
    def _parse_tech_entry(tech: Any) -> tuple[Optional[int], str, float, str]:
        if isinstance(tech, dict):
            raw_id = tech.get("id")
            name = str(tech.get("name") or "")
            cost = float(tech.get("cost") or 0.0)
            subcat = str(tech.get("subcategory") or "")
        else:
            raw_id = getattr(tech, "id", None)
            name = str(getattr(tech, "name", None) or "")
            cost = float(getattr(tech, "cost", None) or 0.0)
            subcat = str(getattr(tech, "subcategory", None) or "")
        if raw_id is None:
            return None, name, cost, subcat
        return int(raw_id), name, max(0.0, cost), subcat

    @staticmethod
    def _classify_tech_tier(name: str, subcategory: str) -> Optional[int]:
        text = f"{name} {subcategory}".lower()
        if any(kw in text for kw in _TIER1_TECH_KEYWORDS):
            return 1
        if any(kw in text for kw in _TIER2_TECH_KEYWORDS):
            return 2
        if any(kw in text for kw in _TIER3_TECH_KEYWORDS):
            return 3
        return None
