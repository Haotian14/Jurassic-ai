"""Layer 3 StrategicOptimizer: 0.2Hz bottleneck diagnosis & 5-star expansion planner."""

from __future__ import annotations

import time
import uuid
from typing import Optional

from ..bridge.models import CommandItem
from ..bridge.world_model import WorldModel
from ..layout.solver import Vec2, find_buildable_site

# JWE 1.12.4 components.buildinguicontext.lua:1508,1522,1554,2428,2501.
# These are building identifiers. "FossilCentre" is the UI mode name.
ESSENTIAL_OPS_BUILDINGS: tuple[str, ...] = (
    "ExpeditionCentre",
    "Laboratory",
    "ResearchCenter",
    "ACU",
    "RangerCentre",
)

# Normalized alias tokens to match existing JWE1 building types/names (UK/US spellings).
_OPS_MATCH_TOKENS: dict[str, tuple[str, ...]] = {
    "ExpeditionCentre": ("expeditioncentre", "expeditioncenter"),
    "Laboratory": ("laboratory", "fossilcentre", "fossilcenter"),
    "ResearchCenter": ("researchcenter", "researchcentre"),
    "ACU": ("acu", "acucenter", "acucentre"),
    "RangerCentre": ("rangercentre", "rangercenter", "rangerstation"),
}

GUEST_SERVICE_BUILDINGS: dict[str, str] = {
    "food": "FastFood",
    "drink": "FastFood",
    "fun": "Arcade",
    "shopping": "ClothesShop",
    "toilet": "Restroom",
    "safety": "VisitorShelter",
}


class StrategicOptimizer:
    """Layer 3 0.2Hz strategic optimizer diagnosing the #1 bottleneck to 5-star rating.

    Only emits CapEx/strategic commands when:
      - ``world.ready`` is True
      - ``world.defcon == "DEFCON_GREEN"`` (not ``DEFCON_RED``)
      - ``world.available_capex(emergency_cash_floor) > 0``

    Bottleneck priority order:
      1. Generation deficit (capacity or outage evidence)
         -> ``build_place("PowerStationSmall")`` at a live buildable site.
      2. Missing essential ops buildings in ESSENTIAL_OPS_BUILDINGS
         -> ``build_place(<building_type>)`` at a live buildable site.
      3. Guest service coverage deficit (``food``, ``drink``, ``fun``, ``shopping``,
         ``toilet``, ``safety`` < 0.75)
         -> ``build_place(<guest_building>)`` for the lowest deficit at a live buildable site.
      4. Hatchery readiness (``hatchery_ready_count > 0``)
         -> ``hatchery_release`` for the ready hatchery.
    """

    def __init__(
        self,
        eval_interval_sec: float = 5.0,
        emergency_cash_floor: float = 250_000.0,
        guest_service_threshold: float = 0.75,
        min_clearance_m: float = 20.0,
        build_cooldown_sec: float = 30.0,
        release_cooldown_sec: float = 15.0,
    ) -> None:
        self.eval_interval_sec = eval_interval_sec
        self.emergency_cash_floor = emergency_cash_floor
        self.guest_service_threshold = guest_service_threshold
        self.min_clearance_m = min_clearance_m
        self.build_cooldown_sec = build_cooldown_sec
        self.release_cooldown_sec = release_cooldown_sec

        self._last_eval_ts: Optional[float] = None
        self._cooldowns: dict[str, float] = {}
        self.last_diagnosis: Optional[str] = None

    @staticmethod
    def _cmd_id(prefix: str) -> str:
        return f"{prefix}-{uuid.uuid4().hex[:6]}"

    def _ready(self, key: str, cooldown_sec: float, now: float) -> bool:
        last = self._cooldowns.get(key)
        return last is None or (now - last) >= cooldown_sec

    def _mark(self, key: str, now: float) -> None:
        self._cooldowns[key] = now

    @staticmethod
    def _preferred_xz(world: WorldModel) -> Vec2:
        pts: list[tuple[float, float]] = []
        for b in world.buildings:
            if b.position is not None:
                pts.append((float(b.position.x), float(b.position.z)))
        if pts:
            cx = sum(p[0] for p in pts) / len(pts)
            cz = sum(p[1] for p in pts) / len(pts)
            substations = [
                b.position for b in world.buildings
                if b.type.startswith("PowerSubStation") and b.position is not None
                and b.is_operational and b.is_powered
            ]
            if substations:
                near = min(substations, key=lambda p: (p.x - cx) ** 2 + (p.z - cz) ** 2)
                return Vec2(near.x, near.z)
            return Vec2(cx, cz)
        if world.buildable_map.origin is not None:
            return Vec2(float(world.buildable_map.origin.x), float(world.buildable_map.origin.z))
        return Vec2(0.0, 0.0)

    @staticmethod
    def _has_ops_building(world: WorldModel, building_type: str) -> bool:
        tokens = _OPS_MATCH_TOKENS.get(building_type, (building_type.lower(),))
        for b in world.buildings:
            btype = (b.type or "").lower()
            bname = (b.name or "").lower()
            for tok in tokens:
                if tok == btype or f"_{tok} " in bname:
                    return True
        return False

    def _make_build_command(
        self,
        world: WorldModel,
        building_type: str,
        priority: str = "normal",
    ) -> Optional[CommandItem]:
        site = find_buildable_site(
            buildable_map=world.buildable_map,
            preferred_xz=self._preferred_xz(world),
            min_clearance_m=self.min_clearance_m,
            existing_buildings=[*world.buildings, *world.exhausted_sites.get(building_type, [])],
        )
        if site is None:
            return None
        return CommandItem(
            cmd_id=self._cmd_id("strat-build"),
            type="build_place",
            priority=priority,  # type: ignore[arg-type]
            params={
                "building_type": building_type,
                "position": {"x": site.x, "y": 0.0, "z": site.z},
                "rotation_deg": 0.0,
                "flatten": True,
            },
        )

    @staticmethod
    def _has_power_deficit(world: WorldModel) -> bool:
        # GetTotalActualUtilityProduction measures load (research/02 §2.2).
        # Matanceros reports 22 actual / 38 desired with every building powered.
        power = world.power
        if power and power.total_output is not None and power.desired_usage is not None:
            return power.desired_usage > power.total_output
        if power and power.outage_building_ids:
            return True
        if any(b.is_powered is False for b in world.buildings):
            return True
        if any(b.is_powered is True for b in world.buildings):
            return False
        return bool(power and power.actual_output is not None and power.desired_usage is not None
                    and power.desired_usage > power.actual_output)

    def evaluate(
        self,
        world: WorldModel,
        now: Optional[float] = None,
    ) -> list[CommandItem]:
        """Evaluate WorldModel at 0.2Hz and emit the #1 bottleneck action."""
        if not world.ready:
            return []

        now = time.monotonic() if now is None else now
        if self._last_eval_ts is not None and (now - self._last_eval_ts) < self.eval_interval_sec:
            return []
        self._last_eval_ts = now

        if world.is_defcon_red:
            self.last_diagnosis = "frozen:DEFCON_RED"
            return []

        if world.available_capex(self.emergency_cash_floor) <= 0.0:
            self.last_diagnosis = "frozen:NO_CAPEX"
            return []

        # 1. Power deficit -> PowerStationSmall
        if self._has_power_deficit(world):
            if any(b.type.startswith("PowerStation") and b.is_operational is False
                   for b in world.buildings):
                self.last_diagnosis = "waiting:power_station_offline"
                return []
            key = "build:PowerStationSmall"
            self.last_diagnosis = "bottleneck:power_deficit"
            if self._ready(key, self.build_cooldown_sec, now):
                cmd = self._make_build_command(world, "PowerStationSmall", priority="high")
                if cmd is not None:
                    self._mark(key, now)
                    return [cmd]
            return []

        # 2. Missing essential ops buildings
        for ops_type in ESSENTIAL_OPS_BUILDINGS:
            if any(b.type == ops_type and b.is_operational is False for b in world.buildings):
                self.last_diagnosis = f"waiting:offline:{ops_type}"
                return []
            if not self._has_ops_building(world, ops_type):
                key = f"build:{ops_type}"
                if self._ready(key, self.build_cooldown_sec, now):
                    cmd = self._make_build_command(world, ops_type, priority="normal")
                    if cmd is not None:
                        self.last_diagnosis = f"bottleneck:missing_ops:{ops_type}"
                        self._mark(key, now)
                        return [cmd]
                return []

        # 3. Guest service coverage deficit (< 0.75)
        if world.ratings is not None and (world.guests is None or world.guests.total != 0):
            deficits: list[tuple[float, str, str]] = []
            for metric, building_type in GUEST_SERVICE_BUILDINGS.items():
                val = getattr(world.ratings, metric, None)
                if val is not None and val < self.guest_service_threshold:
                    deficits.append((float(val), metric, building_type))
            deficits.sort(key=lambda t: t[0])
            for val, metric, building_type in deficits:
                key = f"build:{building_type}"
                if self._ready(key, self.build_cooldown_sec, now):
                    cmd = self._make_build_command(world, building_type, priority="normal")
                    if cmd is not None:
                        self.last_diagnosis = (
                            f"bottleneck:guest_service:{metric}={val:.2f}->{building_type}"
                        )
                        self._mark(key, now)
                        return [cmd]

        # 4. Hatchery readiness -> hatchery_release
        for b in world.buildings:
            if (b.hatchery_ready_count or 0) > 0:
                hid = b.hatchery_id or b.id
                key = f"release:{hid}"
                if self._ready(key, self.release_cooldown_sec, now):
                    self.last_diagnosis = f"bottleneck:hatchery_ready:{hid}"
                    self._mark(key, now)
                    return [
                        CommandItem(
                            cmd_id=self._cmd_id("strat-release"),
                            type="hatchery_release",
                            priority="normal",
                            params={"hatchery_id": hid},
                        )
                    ]

        self.last_diagnosis = "nominal"
        return []
