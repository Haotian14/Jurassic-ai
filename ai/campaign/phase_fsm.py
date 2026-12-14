"""Layer 2 CampaignPhaseFSM: island lifecycle phases, anti-sabotage division balancer, island switch & checkpointing."""

from __future__ import annotations

import json
import math
import os
import time
import uuid
from pathlib import Path
from typing import Literal, Optional

from ..bridge.models import CommandItem, ContractEntry
from ..bridge.world_model import WorldModel
from .island_profiles import IslandProfile, get_island_profile

CampaignPhase = Literal[
    "BOOTSTRAP",
    "POSITIVE_CASHFLOW",
    "FIVE_STAR_EXPANSION",
    "ISLAND_SWITCH_READY",
    "PERFECT_WORLD",
]

CAMPAIGN_ISLAND_ORDER: tuple[str, ...] = (
    "Matanceros",
    "Muerta",
    "Tacano",
    "Pena",
    "Sorna",
)

_DIVISION_ALIASES: dict[str, str] = {
    "ent": "ent",
    "entertainment": "ent",
    "sci": "sci",
    "science": "sci",
    "sec": "sec",
    "security": "sec",
}

_HAZARDOUS_CONTRACT_TOKENS: tuple[str, ...] = (
    "kill",
    "combat",
    "fight",
    "sabotage",
    "close_shelter",
    "no_shelter",
    "no_power",
    "impossible",
)

_ESSENTIAL_BUILDING_TOKENS: tuple[str, ...] = (
    "powerstation",
    "powersubstation",
    "substation",
    "expedition",
    "laboratory",
    "fossilcent",
    "research",
    "acu",
    "ranger",
    "hammond",
    "hatchery",
    "feeder",
    "gate",
)


def _normalize_division(div: Optional[str]) -> Optional[str]:
    if not div:
        return None
    key = div.strip().lower()
    if key in _DIVISION_ALIASES:
        return _DIVISION_ALIASES[key]
    for alias, norm in _DIVISION_ALIASES.items():
        if alias in key:
            return norm
    return None


def _match_campaign_island(island_id: Optional[str]) -> Optional[str]:
    """Map an island ID (e.g. 'IslaMatanceros' or 'Matanceros') to canonical campaign name."""
    if not island_id:
        return None
    low = island_id.strip().lower().replace("ñ", "n")
    for canonical in CAMPAIGN_ISLAND_ORDER:
        if canonical.lower() in low:
            return canonical
    return None


def _is_essential_building(btype: Optional[str], bname: Optional[str]) -> bool:
    blob = f"{btype or ''} {bname or ''}".lower()
    return any(tok in blob for tok in _ESSENTIAL_BUILDING_TOKENS)


class CampaignPhaseFSM:
    """Layer 2 Macro Campaign Phase Machine with Anti-Sabotage Balancer & Checkpointing.

    Responsibilities:
      1. Island lifecycle phase transitions:
         ``BOOTSTRAP -> POSITIVE_CASHFLOW -> FIVE_STAR_EXPANSION -> ISLAND_SWITCH_READY -> PERFECT_WORLD``
         (with austerity fallback ``FIVE_STAR_EXPANSION -> POSITIVE_CASHFLOW``).
      2. Island-specific openers:
         - Tacano debt recovery (demolish non-essential starter buildings + liquidate fossils).
         - Sorna wild dinosaur capture (``acu_tranquilize`` on roaming wild dinos).
      3. Anti-Sabotage Division Balancer:
         - Auto-collects completed contracts (``contract_collect``).
         - Declines/cancels hazardous contracts when reputation allows (``>= 0.45``).
         - When ``min(rep) < 0.25`` or ``max(rep) - min(rep) > 0.30``, requests a contract
           for the lowest-reputation division (``contract_request``) or accepts a safe
           offered contract for that division (``contract_accept``).
      4. Multi-Island Progression & Perfect World:
         - Tracks campaign order ``["Matanceros", "Muerta", "Tacano", "Pena", "Sorna"]``.
         - Emits ``island_switch`` when current island reaches ``target_stars``,
           next island is unlocked, and park is in ``DEFCON_GREEN``.
         - Transitions to ``PERFECT_WORLD`` when all 5 campaign islands are completed
           (or ``perfect_world_always=True`` with ``stars >= target_stars`` and no next island).
      5. Crash/Restart Checkpointing:
         - Persists and restores ``runtime/checkpoint.json`` (current phase, island star
           high-water marks, completed islands).
    """

    def __init__(
        self,
        target_stars: float = 5.0,
        checkpoint_path: Optional[Path] = None,
        sabotage_min_rep: float = 0.25,
        sabotage_max_spread: float = 0.30,
        contract_cooldown_sec: float = 15.0,
        switch_cooldown_sec: float = 60.0,
        request_contracts: bool = True,
        perfect_world_enabled: bool = True,
        perfect_world_always: bool = False,
        demolish_cooldown_sec: float = 10.0,
        wild_capture_cooldown_sec: float = 20.0,
    ) -> None:
        self.target_stars = target_stars
        self.checkpoint_path = checkpoint_path
        self.sabotage_min_rep = sabotage_min_rep
        self.sabotage_max_spread = sabotage_max_spread
        self.contract_cooldown_sec = contract_cooldown_sec
        self.switch_cooldown_sec = switch_cooldown_sec
        self.request_contracts = request_contracts
        self.perfect_world_enabled = perfect_world_enabled
        self.perfect_world_always = perfect_world_always
        self.demolish_cooldown_sec = demolish_cooldown_sec
        self.wild_capture_cooldown_sec = wild_capture_cooldown_sec

        self.phase: CampaignPhase = "BOOTSTRAP"
        self.current_island: Optional[str] = None
        self.island_star_high_water: dict[str, float] = {}
        self.completed_islands: list[str] = []
        self.enclosures_by_island: dict[str, dict[str, dict]] = {}

        self._cooldowns: dict[str, float] = {}

        if self.checkpoint_path is not None:
            self.load_checkpoint()

    # ------------------------------------------------------------------
    # Checkpointing
    # ------------------------------------------------------------------

    def load_checkpoint(self) -> bool:
        """Load persisted campaign checkpoint if present. Returns True if loaded."""
        if self.checkpoint_path is None or not self.checkpoint_path.exists():
            return False
        try:
            data = json.loads(self.checkpoint_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False

        phase = data.get("current_phase")
        if phase in (
            "BOOTSTRAP",
            "POSITIVE_CASHFLOW",
            "FIVE_STAR_EXPANSION",
            "ISLAND_SWITCH_READY",
            "PERFECT_WORLD",
        ):
            self.phase = phase
        if isinstance(data.get("current_island"), str):
            self.current_island = data["current_island"]
        hwm = data.get("island_star_high_water")
        if isinstance(hwm, dict):
            self.island_star_high_water = {
                str(k): float(v) for k, v in hwm.items() if isinstance(v, (int, float))
            }
        completed = data.get("completed_islands")
        if isinstance(completed, list):
            self.completed_islands = [str(x) for x in completed]
        enc_map = data.get("enclosures_by_island")
        if isinstance(enc_map, dict):
            restored: dict[str, dict[str, dict]] = {}
            for isl, encs in enc_map.items():
                if not isinstance(encs, dict):
                    continue
                isl_encs: dict[str, dict] = {}
                for eid, edata in encs.items():
                    if not isinstance(edata, dict):
                        continue
                    item = dict(edata)
                    c = item.get("centroid")
                    if isinstance(c, (list, tuple)) and len(c) >= 2:
                        item["centroid"] = (float(c[0]), float(c[1]))
                    isl_encs[str(eid)] = item
                restored[str(isl)] = isl_encs
            self.enclosures_by_island = restored
        return True

    def save_checkpoint(self) -> None:
        """Atomically persist campaign phase, star high-water marks, completed islands, and enclosures."""
        if self.checkpoint_path is None:
            return
        self.checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        serializable_enclosures: dict[str, dict[str, dict]] = {}
        for isl, encs in self.enclosures_by_island.items():
            isl_out: dict[str, dict] = {}
            for eid, edata in encs.items():
                if not isinstance(edata, dict):
                    continue
                item = dict(edata)
                c = item.get("centroid")
                if isinstance(c, (list, tuple)) and len(c) >= 2:
                    item["centroid"] = [float(c[0]), float(c[1])]
                isl_out[str(eid)] = item
            serializable_enclosures[str(isl)] = isl_out
        payload = {
            "schema_version": "0.2.0",
            "current_island": self.current_island,
            "current_phase": self.phase,
            "island_star_high_water": dict(self.island_star_high_water),
            "completed_islands": list(self.completed_islands),
            "enclosures_by_island": serializable_enclosures,
        }
        tmp_path = self.checkpoint_path.with_suffix(self.checkpoint_path.suffix + ".tmp")
        tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp_path, self.checkpoint_path)

    # ------------------------------------------------------------------
    # Internal Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _cmd_id(prefix: str) -> str:
        return f"{prefix}-{uuid.uuid4().hex[:6]}"

    def _ready(self, key: str, cooldown_sec: float, now: float) -> bool:
        last = self._cooldowns.get(key)
        return last is None or (now - last) >= cooldown_sec

    def _mark(self, key: str, now: float) -> None:
        self._cooldowns[key] = now

    @staticmethod
    def _current_stars(world: WorldModel) -> float:
        if world.ratings is not None and world.ratings.island_stars is not None:
            return float(world.ratings.island_stars)
        if world.park is not None and world.park.star_rating is not None:
            return float(world.park.star_rating)
        return 0.0

    @staticmethod
    def _is_safe_contract(entry: ContractEntry) -> bool:
        text_parts = [entry.id or "", entry.state or ""]
        extras = getattr(entry, "model_extra", None) or {}
        for k in ("name", "title", "description", "type"):
            val = extras.get(k)
            if isinstance(val, str):
                text_parts.append(val)
        blob = " ".join(text_parts).lower()
        return not any(tok in blob for tok in _HAZARDOUS_CONTRACT_TOKENS)

    def _all_campaign_islands_completed(self) -> bool:
        completed_canon = {
            canon
            for item in self.completed_islands
            if (canon := _match_campaign_island(item)) is not None
        }
        return all(island in completed_canon for island in CAMPAIGN_ISLAND_ORDER)

    def _record_island_completed(self, island: Optional[str]) -> bool:
        if not island:
            return False
        if island not in self.completed_islands:
            self.completed_islands.append(island)
            return True
        return False

    def _update_phase(self, world: WorldModel) -> bool:
        """Advance or regress campaign phase based on WorldModel. Returns True if checkpoint state changed."""
        changed = False
        island = world.island_id or self.current_island
        if island is not None and island != self.current_island:
            self.current_island = island
            # Reset to BOOTSTRAP on a newly entered island
            self.phase = "BOOTSTRAP"
            changed = True

        stars = self._current_stars(world)
        if island is not None:
            prev_hwm = self.island_star_high_water.get(island, 0.0)
            if round(stars, 3) > prev_hwm:
                self.island_star_high_water[island] = round(stars, 3)
                changed = True

        cash = float(world.park.cash) if world.park is not None else 0.0
        income = world.park.income_per_min if world.park is not None else None
        dino_count = len(world.dinosaurs)
        bldg_count = len(world.buildings)

        old_phase = self.phase

        if self.phase == "BOOTSTRAP":
            positive_flow = (income > 0.0) if income is not None else (cash >= 500_000.0 or stars >= 1.0)
            if dino_count >= 3 and bldg_count >= 3 and positive_flow:
                self.phase = "POSITIVE_CASHFLOW"

        if self.phase == "POSITIVE_CASHFLOW":
            strong_flow = (income >= 35_000.0) if income is not None else True
            if cash >= 1_200_000.0 and strong_flow and stars >= 2.0:
                self.phase = "FIVE_STAR_EXPANSION"

        if self.phase == "FIVE_STAR_EXPANSION":
            if cash < 300_000.0 and income is not None and income < 0.0:
                self.phase = "POSITIVE_CASHFLOW"
            elif stars >= self.target_stars and not world.is_defcon_red:
                self.phase = "ISLAND_SWITCH_READY"

        if self.phase == "ISLAND_SWITCH_READY":
            if stars < self.target_stars or world.is_defcon_red:
                self.phase = "FIVE_STAR_EXPANSION"
            else:
                next_island = self._find_next_unlocked_island(world)
                if next_island is None and _match_campaign_island(island) is not None:
                    if self._record_island_completed(island):
                        changed = True
                if self.perfect_world_enabled and (
                    self._all_campaign_islands_completed()
                    or (self.perfect_world_always and next_island is None)
                ):
                    self.phase = "PERFECT_WORLD"

        # Allow direct transition into PERFECT_WORLD on Nublar/Sandbox once campaign is complete
        if (
            self.perfect_world_enabled
            and self.phase != "PERFECT_WORLD"
            and not world.is_defcon_red
            and island is not None
            and ("nublar" in island.lower() or "sandbox" in island.lower())
            and (self._all_campaign_islands_completed() or self.perfect_world_always)
        ):
            self.phase = "PERFECT_WORLD"

        if self.phase != old_phase:
            changed = True
        return changed

    def _find_next_unlocked_island(self, world: WorldModel) -> Optional[str]:
        if world.campaign is None or not world.campaign.unlocked_islands:
            return None
        canonical_cur = _match_campaign_island(world.island_id or self.current_island)
        if canonical_cur is None:
            return None
        idx = CAMPAIGN_ISLAND_ORDER.index(canonical_cur)
        if idx + 1 >= len(CAMPAIGN_ISLAND_ORDER):
            return None
        next_canonical = CAMPAIGN_ISLAND_ORDER[idx + 1]
        for unlocked in world.campaign.unlocked_islands:
            if next_canonical.lower() in unlocked.lower().replace("ñ", "n"):
                return unlocked
        return None

    def _evaluate_tacano_debt_recovery(
        self,
        world: WorldModel,
        profile: IslandProfile,
        now: float,
    ) -> list[CommandItem]:
        """Emit demolish on non-essential buildings and liquidate fossils when in starting debt."""
        if not profile.debt_recovery_mode or world.park is None or world.park.cash >= 0.0:
            return []

        cmds: list[CommandItem] = []
        demolished = 0
        for b in world.buildings:
            if demolished >= 2:
                break
            if _is_essential_building(b.type, b.name):
                continue
            key = f"debt_demolish:{b.id}"
            if self._ready(key, self.demolish_cooldown_sec, now):
                cmds.append(
                    CommandItem(
                        cmd_id=self._cmd_id("debt-demolish"),
                        type="demolish",
                        priority="high",
                        params={"target_id": b.id},
                    )
                )
                self._mark(key, now)
                demolished += 1

        if world.campaign is not None:
            for item_id in getattr(world.campaign, "junk_fossil_ids", []):
                key = f"debt_sell_junk:{item_id}"
                if self._ready(key, self.contract_cooldown_sec, now):
                    cmds.append(
                        CommandItem(
                            cmd_id=self._cmd_id("debt-junk"),
                            type="fossil_sell_junk",
                            priority="high",
                            params={"item_id": int(item_id)},
                        )
                    )
                    self._mark(key, now)
            for item_id in getattr(world.campaign, "redundant_fossil_ids", []):
                key = f"debt_sell_redundant:{item_id}"
                if self._ready(key, self.contract_cooldown_sec, now):
                    cmds.append(
                        CommandItem(
                            cmd_id=self._cmd_id("debt-redundant"),
                            type="fossil_sell_redundant",
                            priority="high",
                            params={"item_id": int(item_id)},
                        )
                    )
                    self._mark(key, now)
        return cmds

    def _evaluate_wild_dino_capture(
        self,
        world: WorldModel,
        profile: IslandProfile,
        now: float,
    ) -> list[CommandItem]:
        """Emit acu_tranquilize on wild uncontained dinosaurs on Sorna during early phase."""
        if not profile.wild_dino_capture:
            return []
        if self.phase not in ("BOOTSTRAP", "POSITIVE_CASHFLOW"):
            return []

        enclosures = getattr(world, "enclosures", None) or {}
        cmds: list[CommandItem] = []
        for d in world.dinosaurs:
            if d.is_dead or d.is_sedated:
                continue
            uncontained = bool(d.is_escaped) or not enclosures
            if not uncontained and d.position is not None and isinstance(enclosures, dict):
                inside_any = False
                for enc in enclosures.values():
                    if not isinstance(enc, dict):
                        continue
                    centroid = enc.get("centroid")
                    radius_m = float(enc.get("radius_m") or 40.0)
                    if centroid is not None and len(centroid) >= 2:
                        dist = math.hypot(
                            float(d.position.x) - float(centroid[0]),
                            float(d.position.z) - float(centroid[1]),
                        )
                        if dist <= radius_m + 10.0:
                            inside_any = True
                            break
                uncontained = not inside_any

            if uncontained:
                key = f"wild_capture:{d.id}"
                if self._ready(key, self.wild_capture_cooldown_sec, now):
                    cmds.append(
                        CommandItem(
                            cmd_id=self._cmd_id("wild-tranq"),
                            type="acu_tranquilize",
                            priority="high",
                            params={"target_id": d.id},
                        )
                    )
                    self._mark(key, now)
        return cmds

    # ------------------------------------------------------------------
    # Public Evaluation
    # ------------------------------------------------------------------

    def evaluate(
        self,
        world: WorldModel,
        now: Optional[float] = None,
    ) -> list[CommandItem]:
        """Evaluate WorldModel for phase transitions, island openers, anti-sabotage contracts, and island switch."""
        if not world.ready:
            return []

        now = time.monotonic() if now is None else now
        commands: list[CommandItem] = []

        state_changed = self._update_phase(world)
        island_key = world.island_id or self.current_island
        if island_key:
            saved_encs = self.enclosures_by_island.get(island_key)
            if not world.enclosures and saved_encs:
                for eid, edata in saved_encs.items():
                    world.enclosures[eid] = dict(edata)
            elif world.enclosures:
                normalized = {str(eid): dict(edata) for eid, edata in world.enclosures.items() if isinstance(edata, dict)}
                if normalized != saved_encs:
                    self.enclosures_by_island[island_key] = normalized
                    state_changed = True
        profile = get_island_profile(island_key)

        # Island-specific early openers (Tacano debt recovery & Sorna wild dino capture)
        commands.extend(self._evaluate_tacano_debt_recovery(world, profile, now))
        commands.extend(self._evaluate_wild_dino_capture(world, profile, now))

        campaign = world.campaign
        if campaign is not None:
            # 1. Always auto-collect completed contracts (zero-CapEx cash + reputation reward)
            for entry in campaign.completed_contracts:
                key = f"contract_collect:{entry.id}"
                if self._ready(key, self.contract_cooldown_sec, now):
                    commands.append(
                        CommandItem(
                            cmd_id=self._cmd_id("collect"),
                            type="contract_collect",
                            priority="high",
                            params={"mission_id": entry.id},
                        )
                    )
                    self._mark(key, now)

            # 2. Hazardous contract pruning & Anti-Sabotage Division Balancer (when DEFCON_GREEN)
            if not world.is_defcon_red and world.reputation is not None:
                reps: dict[str, float] = {}
                if world.reputation.ent is not None:
                    reps["ent"] = float(world.reputation.ent)
                if world.reputation.sci is not None:
                    reps["sci"] = float(world.reputation.sci)
                if world.reputation.sec is not None:
                    reps["sec"] = float(world.reputation.sec)

                def _rep_for(entry: ContractEntry) -> float:
                    div = _normalize_division(entry.division)
                    if div is not None and div in reps:
                        return reps[div]
                    return min(reps.values()) if reps else 0.0

                for offered in campaign.offered_contracts:
                    if not self._is_safe_contract(offered) and _rep_for(offered) >= 0.45:
                        key = f"contract_decline:{offered.id}"
                        if self._ready(key, self.contract_cooldown_sec, now):
                            commands.append(
                                CommandItem(
                                    cmd_id=self._cmd_id("decline"),
                                    type="contract_decline",
                                    priority="low",
                                    params={"mission_id": offered.id},
                                )
                            )
                            self._mark(key, now)

                for active in campaign.active_contracts:
                    if not self._is_safe_contract(active) and _rep_for(active) >= 0.45:
                        key = f"contract_cancel:{active.id}"
                        if self._ready(key, self.contract_cooldown_sec, now):
                            commands.append(
                                CommandItem(
                                    cmd_id=self._cmd_id("cancel"),
                                    type="contract_cancel",
                                    priority="low",
                                    params={"mission_id": active.id},
                                )
                            )
                            self._mark(key, now)

                if reps:
                    lowest_div, min_rep = min(reps.items(), key=lambda kv: kv[1])
                    max_rep = max(reps.values())
                    spread = max_rep - min_rep
                    needs_balance = (
                        min_rep < self.sabotage_min_rep
                        or spread > self.sabotage_max_spread
                    )

                    if needs_balance:
                        has_active_for_div = any(
                            _normalize_division(c.division) == lowest_div
                            for c in campaign.active_contracts
                        )
                        offered_for_div = [
                            c
                            for c in campaign.offered_contracts
                            if _normalize_division(c.division) == lowest_div
                            and self._is_safe_contract(c)
                        ]
                        any_offered_for_div = any(
                            _normalize_division(c.division) == lowest_div
                            for c in campaign.offered_contracts
                        )

                        if offered_for_div and not has_active_for_div:
                            chosen = offered_for_div[0]
                            key = f"contract_accept:{chosen.id}"
                            if self._ready(key, self.contract_cooldown_sec, now):
                                commands.append(
                                    CommandItem(
                                        cmd_id=self._cmd_id("accept"),
                                        type="contract_accept",
                                        priority="normal",
                                        params={"mission_id": chosen.id},
                                    )
                                )
                                self._mark(key, now)
                        elif self.request_contracts and not has_active_for_div and not any_offered_for_div:
                            key = f"contract_request:{lowest_div}"
                            if self._ready(key, self.contract_cooldown_sec, now):
                                commands.append(
                                    CommandItem(
                                        cmd_id=self._cmd_id("req-contract"),
                                        type="contract_request",
                                        priority="normal",
                                        params={"division": lowest_div},
                                    )
                                )
                                self._mark(key, now)

            # 3. Island Switch when ISLAND_SWITCH_READY + next island unlocked + DEFCON_GREEN
            if self.phase == "ISLAND_SWITCH_READY" and not world.is_defcon_red:
                next_island = self._find_next_unlocked_island(world)
                if next_island is not None:
                    cur = world.island_id or self.current_island
                    if self._record_island_completed(cur):
                        state_changed = True
                    key = f"island_switch:{next_island}"
                    if self._ready(key, self.switch_cooldown_sec, now):
                        commands.append(
                            CommandItem(
                                cmd_id=self._cmd_id("switch"),
                                type="island_switch",
                                priority="low",
                                params={"island_id": next_island},
                            )
                        )
                        self._mark(key, now)

        if state_changed:
            self.save_checkpoint()

        return commands
