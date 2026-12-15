"""Layer 3 StrategicOptimizer: 0.2Hz bottleneck diagnosis, 5-star expansion & Saga orchestration."""

from __future__ import annotations

import math
import time
import uuid
from typing import Any, Optional

from ..bridge.models import CommandItem
from ..bridge.world_model import WorldModel
from ..campaign.island_profiles import IslandProfile, get_island_profile
from ..campaign.phase_fsm import CampaignPhaseFSM
from ..layout.districts import DistrictPlanner, ParkDistricts, route_network_segments
from ..layout.solver import Vec2, find_buildable_site
from ..optimizer.planner import IncubationDecision, plan_next_incubation
from ..optimizer.species_db import REAL_BUILDING_IDS, SPECIES_CATALOG
from ..tactical.sagas import (
    SagaRunner,
    make_build_enclosure_saga,
    make_connect_building_saga,
    make_monorail_loop_saga,
)
from .perfect_world import PerfectWorldArchitect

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
    "food": REAL_BUILDING_IDS.get("fast_food", "FastFood"),
    "drink": REAL_BUILDING_IDS.get("fast_food", "FastFood"),
    "fun": REAL_BUILDING_IDS.get("arcade", "Arcade"),
    "shopping": REAL_BUILDING_IDS.get("clothes_shop", "ClothesShop"),
    "toilet": REAL_BUILDING_IDS.get("restroom", "Restroom"),
    "safety": REAL_BUILDING_IDS.get("shelter", "VisitorShelter"),
}


class StrategicOptimizer:
    """Layer 3 0.2Hz strategic optimizer diagnosing the #1 bottleneck to 5-star rating.

    Only emits CapEx/strategic commands when:
      - ``world.ready`` is True
      - ``world.defcon == "DEFCON_GREEN"`` (not ``DEFCON_RED``)
      - ``world.available_capex(emergency_cash_floor) > 0``

    Bottleneck priority order:
      0. ``PERFECT_WORLD`` phase delegation to ``PerfectWorldArchitect``.
      1. Unconnected / unpowered / offline buildings -> ``make_connect_building_saga``.
      2. Generation deficit -> ``build_place("PowerStationSmall")``.
      3. Missing essential ops buildings -> ``build_place(<building_type>)``.
      4. Storm defense (when ``profile.storm_defense_required``) -> ``StormDefenceStation``.
      5. 5-star guest/capacity/visibility/transport deficits -> guest services, ``Hotel``,
         ``ViewingGallery``/``ViewingPlatform``, or ``Monorail`` loop saga.
      6. Hatchery readiness (``hatchery_ready_count > 0``) -> ``hatchery_release``.
      7. Enclosure & incubation expansion -> ``make_build_enclosure_saga`` / ``hatchery_incubate``.
    """

    def __init__(
        self,
        eval_interval_sec: float = 5.0,
        emergency_cash_floor: float = 250_000.0,
        guest_service_threshold: float = 0.75,
        min_clearance_m: float = 20.0,
        build_cooldown_sec: float = 30.0,
        release_cooldown_sec: float = 15.0,
        max_connection_attempts: int = 3,
        saga_runner: Optional[SagaRunner] = None,
        phase_fsm: Optional[CampaignPhaseFSM] = None,
        perfect_architect: Optional[PerfectWorldArchitect] = None,
    ) -> None:
        self.eval_interval_sec = eval_interval_sec
        self.emergency_cash_floor = emergency_cash_floor
        self.guest_service_threshold = guest_service_threshold
        self.min_clearance_m = min_clearance_m
        self.build_cooldown_sec = build_cooldown_sec
        self.release_cooldown_sec = release_cooldown_sec
        self.max_connection_attempts = max(1, int(max_connection_attempts))

        self.saga_runner: SagaRunner = saga_runner if saga_runner is not None else SagaRunner()
        self.phase_fsm: CampaignPhaseFSM = phase_fsm if phase_fsm is not None else CampaignPhaseFSM()
        self.perfect_architect: PerfectWorldArchitect = (
            perfect_architect if perfect_architect is not None else PerfectWorldArchitect()
        )

        self._last_eval_ts: Optional[float] = None
        self._cooldowns: dict[str, float] = {}
        self._connect_attempts: dict[str, int] = {}
        self._tutorial_build_attempts: int = 0
        self._gallery_attempts = 0
        self.last_diagnosis: Optional[str] = None
        self._enclosure_seq: int = 1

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
                b.position
                for b in world.buildings
                if b.type.startswith("PowerSubStation")
                and b.position is not None
                and b.is_operational
                and b.is_powered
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
        preferred_xz: Optional[Vec2 | tuple[float, float]] = None,
    ) -> Optional[CommandItem]:
        ops = building_type in ESSENTIAL_OPS_BUILDINGS
        exhausted = [
            pt for kind in (ESSENTIAL_OPS_BUILDINGS if ops else (building_type,))
            for pt in world.exhausted_sites.get(kind, [])
        ]
        if world.island_id == "Matanceros":
            preferred_xz = {"ExpeditionCentre": (-520, -40), "ClothesShop": (-554, -94),
                            "FastFood": (-210, 50)}.get(building_type, preferred_xz)
        site = find_buildable_site(
            buildable_map=world.buildable_map,
            preferred_xz=preferred_xz if preferred_xz is not None else self._preferred_xz(world),
            min_clearance_m=self.min_clearance_m,
            network_nodes=world.network_nodes,
            network_clearance_m=24 if ops else 14,
            existing_buildings=[*world.buildings, *exhausted],
        )
        if site is None:
            return None
        rotation = 0.0
        if world.island_id == "Matanceros" and building_type == "ClothesShop" and site == Vec2(-554, -94):
            rotation = 90.0
        if building_type == "ExpeditionCentre" and world.island_id == "Matanceros" and site == Vec2(-514, -34):
            # Successful offset from the original 20 m map cell in the baseline career.
            site, rotation = Vec2(-519.66, -39.66), 225.0
        return CommandItem(
            cmd_id=self._cmd_id("strat-build"),
            type="build_place",
            priority=priority,  # type: ignore[arg-type]
            params={
                "building_type": building_type,
                "position": {"x": site.x, "y": 0.0, "z": site.z},
                "rotation_deg": rotation,
                "flatten": True,
            },
        )

    @staticmethod
    def _is_excluded_from_connection(b: Any) -> bool:
        """Buildings under construction, damaged/surging/sabotaged, under repair, or switched off."""
        return bool(
            b.is_feeder
            or getattr(b, "is_complete", None) is False
            or getattr(b, "is_damaged", None) is True
            or getattr(b, "is_surging", None) is True
            or getattr(b, "is_sabotaged", None) is True
            or getattr(b, "is_under_repair", None) is True
            or getattr(b, "is_turned_off", None) is True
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
        if any(
            b.is_powered is False
            and getattr(b, "is_complete", None) is not False
            and getattr(b, "is_turned_off", None) is not True
            for b in world.buildings
        ):
            return True
        if any(b.is_powered is True for b in world.buildings):
            return False
        return bool(
            power
            and power.actual_output is not None
            and power.desired_usage is not None
            and power.desired_usage > power.actual_output
        )

    def _try_connect_offline_buildings(
        self,
        world: WorldModel,
        now: float,
    ) -> Optional[list[CommandItem]]:
        """Fix the offline-building deadlock by routing paths & substations/pylons via SagaRunner."""
        if self.saga_runner.has_active("connect_building"):
            cmds = self.saga_runner.tick(world, now=now)
            if cmds:
                self.last_diagnosis = "saga:connect_building"
            return cmds

        # Reset retry counters for buildings that have recovered
        for b in world.buildings:
            if (
                b.is_operational is not False
                and getattr(b, "is_supplied", None) is not False
                and b.is_powered is not False
            ):
                self._connect_attempts.pop(b.id, None)

        unconnected_fn = getattr(world, "unconnected_buildings", None)
        unpowered_fn = getattr(world, "unpowered_buildings", None)
        unconnected = list(unconnected_fn()) if callable(unconnected_fn) else [
            b for b in world.buildings if getattr(b, "is_supplied", None) is False
        ]
        unpowered = list(unpowered_fn()) if callable(unpowered_fn) else [
            b for b in world.buildings if b.is_powered is False
        ]

        # Also catch buildings explicitly marked non-operational with a known position,
        # excluding buildings under construction, damaged/surging/under-repair, or switched off.
        by_id: dict[str, tuple[Any, bool, bool]] = {}
        for b in unconnected:
            if not self._is_excluded_from_connection(b):
                by_id[b.id] = (b, True, b.is_powered is False)
        for b in unpowered:
            if not self._is_excluded_from_connection(b):
                prev = by_id.get(b.id)
                by_id[b.id] = (b, prev[1] if prev else (getattr(b, "is_supplied", None) is False), True)
        for b in world.buildings:
            if b.is_operational is False and b.id not in by_id and not self._is_excluded_from_connection(b):
                by_id[b.id] = (
                    b,
                    getattr(b, "is_supplied", None) is not True,
                    b.is_powered is False,
                )

        if not by_id:
            return None

        # Only skip power connection if total generation capacity itself is insufficient
        power = world.power
        gen_deficit = bool(
            power and power.total_output is not None and power.desired_usage is not None
            and power.desired_usage > power.total_output
        )

        for bid, (b, need_path, need_power) in by_id.items():
            if b.position is None:
                continue
            if gen_deficit and b.type.startswith("PowerStation"):
                continue
            if self._connect_attempts.get(bid, 0) >= self.max_connection_attempts:
                continue
            key = f"connect:{bid}"
            if not self._ready(key, self.build_cooldown_sec, now):
                continue
            saga = make_connect_building_saga(
                building_id=bid,
                building_xz=(float(b.position.x), float(b.position.z)),
                world=world,
                need_path=need_path,
                need_power=need_power,
            )
            if saga is not None and self.saga_runner.submit(saga):
                self._connect_attempts[bid] = self._connect_attempts.get(bid, 0) + 1
                self._mark(key, now)
                self.last_diagnosis = f"bottleneck:connect_building:{bid}"
                return self.saga_runner.tick(world, now=now)

        return None

    @staticmethod
    def _has_building_type(world: WorldModel, *tokens: str) -> bool:
        low_tokens = tuple(t.lower() for t in tokens)
        for b in world.buildings:
            btype = (b.type or "").lower()
            bname = (b.name or "").lower()
            if any(t in btype or t in bname for t in low_tokens):
                return True
        return False

    @staticmethod
    def _enclosure_centers(world: WorldModel) -> list[tuple[float, float, float]]:
        out: list[tuple[float, float, float]] = []
        enclosures = getattr(world, "enclosures", None) or {}
        if isinstance(enclosures, dict):
            for enc in enclosures.values():
                if isinstance(enc, dict) and enc.get("centroid"):
                    c = enc["centroid"]
                    out.append((float(c[0]), float(c[1]), float(enc.get("radius_m") or 35.0)))
        return out

    def _pick_enclosure_site(
        self,
        world: WorldModel,
        districts: ParkDistricts,
        profile: IslandProfile,
    ) -> Optional[tuple[str, list[tuple[float, float]], float, str]]:
        existing = self._enclosure_centers(world)
        for site in districts.enclosure_sites:
            too_close = any(
                math.hypot(site.center.x - cx, site.center.z - cz) < max(site.radius_m, r) * 1.4
                for cx, cz, r in existing
            )
            if not too_close and len(site.vertices) >= 3:
                return site.site_id, list(site.vertices), site.organic_curve_m, site.theme

        site_pt = find_buildable_site(
            buildable_map=world.buildable_map,
            preferred_xz=self._preferred_xz(world),
            min_clearance_m=max(self.min_clearance_m, 25.0),
            network_nodes=world.network_nodes,
            existing_buildings=[*world.buildings, *[(cx, cz) for cx, cz, _ in existing]],
        )
        if site_pt is None:
            return None
        r = max(20.0, min(42.0, float(profile.enclosure_radius_m)))
        n_sides = 6
        verts = [
            (
                round(site_pt.x + r * math.cos(2.0 * math.pi * k / n_sides), 2),
                round(site_pt.z + r * math.sin(2.0 * math.pi * k / n_sides), 2),
            )
            for k in range(n_sides)
        ]
        idx = self._enclosure_seq
        self._enclosure_seq += 1
        return f"ENC-{idx}", verts, 0.0, "general"

    def _try_monorail_loop(
        self,
        world: WorldModel,
        profile: IslandProfile,
        now: float,
    ) -> Optional[list[CommandItem]]:
        if self.saga_runner.has_active("monorail_loop"):
            return self.saga_runner.tick(world, now=now)
        key = "build:MonorailLoop"
        if not self._ready(key, self.build_cooldown_sec, now):
            return None

        districts = DistrictPlanner(enclosure_radius_m=profile.enclosure_radius_m).analyze(
            world.buildable_map, world.buildings
        )
        ring = list(districts.monorail_ring)
        if len(ring) < 2:
            # Synthesize ring from guest hub + enclosure centroids + route segments
            pts = [(districts.guest_hub_anchor.x, districts.guest_hub_anchor.z)]
            for cx, cz, _ in self._enclosure_centers(world):
                if math.hypot(cx - pts[-1][0], cz - pts[-1][1]) >= 42.0:
                    pts.append((cx, cz))
            if len(pts) >= 2:
                routed: list[tuple[float, float]] = [pts[0]]
                for nxt in pts[1:]:
                    segs = route_network_segments(routed[-1], nxt, max_segment_len=95.0, buildable_map=world.buildable_map)
                    for _s0, s1 in segs:
                        if math.hypot(s1[0] - routed[-1][0], s1[1] - routed[-1][1]) >= 42.0:
                            routed.append(s1)
                ring = routed

        saga = make_monorail_loop_saga(ring, world)
        if saga is not None and self.saga_runner.submit(saga):
            self._mark(key, now)
            self.last_diagnosis = "bottleneck:transport->MonorailLoop"
            return self.saga_runner.tick(world, now=now)
        return None

    @staticmethod
    def _find_ready_hatchery(
        world: WorldModel,
        target_enclosure_id: Optional[str] = None,
    ) -> Optional[str]:
        ready: list[Any] = []
        for b in world.buildings:
            btype = (b.type or "").lower()
            is_hatch = bool(b.is_hatchery) or "hammond" in btype or "hatchery" in btype
            if (
                not is_hatch
                or b.is_operational is False
                or b.is_powered is False
                or getattr(b, "is_complete", None) is False
                or getattr(b, "is_turned_off", None) is True
            ):
                continue
            avail = getattr(b, "hatchery_available_space", None)
            if avail is not None and avail <= 0:
                continue
            ready.append(b)

        if not ready:
            return None

        enclosures = getattr(world, "enclosures", None) or {}
        if target_enclosure_id and isinstance(enclosures, dict) and target_enclosure_id in enclosures:
            enc = enclosures[target_enclosure_id]
            if isinstance(enc, dict):
                enc_hid = enc.get("hatchery_id")
                if enc_hid is not None:
                    for b in ready:
                        if str(b.hatchery_id or b.id) == str(enc_hid) or str(b.id) == str(enc_hid):
                            return b.hatchery_id or b.id
                centroid = enc.get("centroid")
                if centroid is not None and len(centroid) >= 2:
                    cx, cz = float(centroid[0]), float(centroid[1])
                    max_dist = max(float(enc.get("radius_m") or 40.0) + 75.0, 120.0)
                    positioned = [b for b in ready if b.position is not None]
                    if positioned:
                        nearest = min(
                            positioned,
                            key=lambda b: math.hypot(float(b.position.x) - cx, float(b.position.z) - cz),
                        )
                        dist = math.hypot(float(nearest.position.x) - cx, float(nearest.position.z) - cz)
                        if dist <= max_dist:
                            return nearest.hatchery_id or nearest.id
                        if len(enclosures) > 1:
                            return None

        return ready[0].hatchery_id or ready[0].id

    def _starter_expansion(self, world: WorldModel, now: float, budget: float) -> Optional[CommandItem]:
        # The first gallery faces local +Z. Its path junction is at local Z=-14.86.
        # Place on the same straight wall as the hatchery, west of both release posts.
        key = "starter:gallery"
        if (budget > 200_000 and not self._has_building_type(world, "viewinggallery")
                and self._ready(key, 45, now)):
            self._mark(key, now)
            self.last_diagnosis = key
            self._gallery_attempts += 1
            x = (-488, -498, -480)[(self._gallery_attempts - 1) % 3]
            return CommandItem(cmd_id=self._cmd_id("gallery"), type="build_place", priority="high",
                               params={"building_type": "ViewingGallery", "require_wall": True,
                                       "position": {"x": x, "y": -53.92, "z": 58.1 + (x + 488) * 0.217},
                                       "rotation_deg": 347.76, "flatten": True})

        hatch = next((b for b in world.buildings if b.is_hatchery and b.is_operational), None)
        if not hatch or not world.campaign or not world.dinosaurs:
            return None
        hid = hatch.hatchery_id or hatch.id
        key = f"release:{hid}"
        if hatch.hatchery_ready_count and self._ready(key, self.release_cooldown_sec, now):
            self._mark(key, now)
            self.last_diagnosis = key
            return CommandItem(cmd_id=self._cmd_id("release"), type="hatchery_release", priority="high",
                               params={"hatchery_id": hid})
        if hatch.hatchery_ready_count or hatch.hatchery_incubating or not hatch.hatchery_available_space:
            return None
        key = "starter:incubate"
        if not self._ready(key, 30, now) or len(world.dinosaurs) >= 8:
            return None
        genomes = {g.species_id for g in world.campaign.viable_genomes if g.percentage >= 50}
        for species, target in (("Triceratops", 3), ("Edmontosaurus", 2), ("Struthiomimus", 3)):
            count = sum(species in (d.name or "") or d.species == species for d in world.dinosaurs)
            if species in genomes and count < target and budget >= SPECIES_CATALOG[species].base_cost:
                self._mark(key, now)
                self.last_diagnosis = f"{key}:{species}"
                return CommandItem(cmd_id=self._cmd_id("starter-inc"), type="hatchery_incubate",
                                   priority="normal", params={"hatchery_id": hid, "species_id": species})
        return None

    def _handle_tutorial(
        self,
        world: WorldModel,
        now: float,
    ) -> Optional[list[CommandItem]]:
        """Complete Matanceros opening tutorial (TutorialMission1) before normal expansion."""
        camp = world.campaign
        if camp is None:
            return None
        in_tut = bool(getattr(camp, "in_tutorial", False))
        tut_id = getattr(camp, "tutorial_mission_id", None)
        if not in_tut and tut_id != "TutorialMission1":
            return None

        hatcheries = [
            b
            for b in world.buildings
            if bool(b.is_hatchery)
            or "hammond" in (b.type or "").lower()
            or "hatchery" in (b.type or "").lower()
        ]

        # Step A: Place HammondCreationLab inside the mission's tutorial placement box
        if not hatcheries:
            boxes = list(getattr(camp, "tutorial_placement_boxes", None) or [])
            if not boxes:
                self.last_diagnosis = "tutorial:waiting_placement_box"
                return []
            key = "tutorial:build_hatchery"
            if not self._ready(key, min(self.build_cooldown_sec, 10.0), now):
                self.last_diagnosis = "tutorial:build_hatchery_cooldown"
                return []
            box = boxes[0]
            # Search candidate positions inside the tutorial placement box (e.g., 100m x 80m)
            # starting at center and stepping across the box footprint so fence edges are avoided.
            span_x = max(20.0, min(float(getattr(box, "sx", 0.0) or 0.0) * 0.35, 35.0))
            span_z = max(20.0, min(float(getattr(box, "sy", 0.0) or getattr(box, "sz", 0.0) or 0.0) * 0.35, 35.0))
            candidates = (
                (0.0, -span_z, 0.0),
                (0.0, 0.0, 0.0),
                (0.0, -span_z, 180.0),
                (span_x, -span_z, 0.0),
                (-span_x, -span_z, 0.0),
                (0.0, span_z, 0.0),
                (span_x, 0.0, 90.0),
                (-span_x, 0.0, 270.0),
            )
            wall = world.island_id == "Matanceros" and math.hypot(box.x + 447, box.z - 43) < 1
            if wall and not any(n.network == "Wall" for n in world.network_nodes):
                self.last_diagnosis = "tutorial:waiting_wall_nodes"
                return []
            if wall:
                # Tutorial box yaw points local +X (release) into the north paddock.
                # Live BuildFoundation.Confirm and CommitPreview, Matanceros TutorialMission1.
                candidates = ((13.76, 4.176, 257.76),)
            dx, dz, rot_deg = candidates[self._tutorial_build_attempts % len(candidates)]
            self._tutorial_build_attempts += 1
            self._mark(key, now)
            self.last_diagnosis = "tutorial:build_hatchery"
            return [
                CommandItem(
                    cmd_id=self._cmd_id("tut-hatch"),
                    type="build_place",
                    priority="high",
                    params={
                        "building_type": REAL_BUILDING_IDS.get("hatchery", "Hatchery"),
                        "position": {"x": float(box.x) + dx, "y": -53.922 if wall else float(box.y), "z": float(box.z) + dz},
                        "rotation_deg": float(rot_deg),
                        "require_wall": wall,
                        **({"wall_cursor": {"x": -438.276, "y": -53.922, "z": 66.288, "yaw": 260}} if wall else {}),
                        "flatten": True,
                    },
                )
            ]

        hatch = hatcheries[0]
        # Step B: Wait for construction or connection (Step 1 handles path/power routing)
        if getattr(hatch, "is_complete", None) is False:
            self.last_diagnosis = "tutorial:waiting_hatchery_construction"
            return []
        if (
            hatch.is_operational is False
            or getattr(hatch, "is_supplied", None) is False
            or hatch.is_powered is False
        ):
            self.last_diagnosis = "tutorial:waiting_hatchery_online"
            return []

        hid = hatch.hatchery_id or hatch.id
        # Step C: Release hatched tutorial dinosaur
        if (hatch.hatchery_ready_count or 0) > 0:
            key = f"tutorial:release:{hid}"
            if self._ready(key, min(self.release_cooldown_sec, 5.0), now):
                self._mark(key, now)
                self.last_diagnosis = "tutorial:release_dinosaur"
                return [
                    CommandItem(
                        cmd_id=self._cmd_id("tut-release"),
                        type="hatchery_release",
                        priority="high",
                        params={"hatchery_id": hid},
                    )
                ]
            return []

        # Step D: Wait if incubation is already in progress
        if (hatch.hatchery_incubating or 0) > 0:
            self.last_diagnosis = "tutorial:waiting_incubation"
            return []

        # Step E: Incubate Struthiomimus to complete TutorialMission1
        key = f"tutorial:incubate:{hid}"
        if self._ready(key, min(self.release_cooldown_sec, 8.0), now):
            self._mark(key, now)
            self.last_diagnosis = "tutorial:incubate_struthiomimus"
            return [
                CommandItem(
                    cmd_id=self._cmd_id("tut-inc"),
                    type="hatchery_incubate",
                    priority="high",
                    params={
                        "hatchery_id": hid,
                        "species_id": "Struthiomimus",
                        "count": 1,
                    },
                )
            ]
        return []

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

        profile: IslandProfile = get_island_profile(world.island_id)
        cash_floor = (
            max(self.emergency_cash_floor, profile.emergency_cash_floor)
            if profile.island_id in ("Muerta", "Tacano", "Pena", "Sorna")
            else self.emergency_cash_floor
        )
        avail_capex = world.available_capex(cash_floor)
        if avail_capex <= 0.0:
            self.last_diagnosis = "frozen:NO_CAPEX"
            return []

        # 0. Perfect World endgame architect delegation
        if self.phase_fsm.phase == "PERFECT_WORLD":
            self.last_diagnosis = "phase:PERFECT_WORLD"
            return self.perfect_architect.evaluate(world, self.saga_runner, profile, now=now)

        # Keep the first Matanceros feeder in the dry southern part of the starter pen.
        if world.island_id == "Matanceros" and any(b.is_hatchery for b in world.buildings) and any(
            n.network == "Wall" and n.position and -550 < n.position.x < -400 and 30 < n.position.z < 90
            for n in world.network_nodes
        ):
            feeder = REAL_BUILDING_IDS["herbivore_feeder"]
            if not any(b.type == feeder and b.position
                       and -570 < b.position.x < -370 and 80 < b.position.z < 220 for b in world.buildings):
                key = "starter:feeder"
                if self._ready(key, 8, now):
                    sites = [(-480, 104), (-510, 96), (-450, 108), (-530, 120), (-420, 112)]
                    x, z = sites[len(world.exhausted_sites.get(feeder, [])) % len(sites)]
                    self._mark(key, now)
                    self.last_diagnosis = key
                    return [CommandItem(cmd_id=self._cmd_id("feed"), type="build_place", priority="high",
                                        params={"building_type": feeder, "position": {"x": x, "y": 0, "z": z},
                                                "flatten": True})]
                return []

        # 1. Connect unconnected / unpowered / offline buildings via SagaRunner (eliminates deadlock)
        connect_cmds = self._try_connect_offline_buildings(world, now)
        if connect_cmds:
            return connect_cmds

        # 1b. Complete active opening tutorial (e.g., Matanceros TutorialMission1) before normal expansion
        tutorial_cmds = self._handle_tutorial(world, now)
        if tutorial_cmds is not None:
            return tutorial_cmds

        # 2. Power generation deficit -> PowerStationSmall
        if self._has_power_deficit(world):
            if any(
                b.type.startswith("PowerStation") and b.is_operational is False
                for b in world.buildings
            ):
                self.last_diagnosis = "waiting:power_station_offline"
                return []
            key = "build:PowerStationSmall"
            self.last_diagnosis = "bottleneck:power_deficit"
            if self._ready(key, self.build_cooldown_sec, now):
                cmd = self._make_build_command(
                    world, REAL_BUILDING_IDS.get("power_small", "PowerStationSmall"), priority="high"
                )
                if cmd is not None:
                    self._mark(key, now)
                    return [cmd]
            return []

        starter = world.island_id == "Matanceros" and any(
            b.type == REAL_BUILDING_IDS["herbivore_feeder"] and b.position
            and -570 < b.position.x < -370 and 80 < b.position.z < 220 for b in world.buildings
        )
        if starter:
            cmd = self._starter_expansion(world, now, avail_capex)
            if cmd:
                return [cmd]

        # 3. Missing essential ops buildings
        for ops_type in ESSENTIAL_OPS_BUILDINGS:
            if starter and ops_type in ("ACU", "RangerCentre") and (
                avail_capex < 650_000 or (ops_type == "ACU" and avail_capex < 1_000_000)
            ):
                continue
            if not self._has_ops_building(world, ops_type):
                key = f"build:{ops_type}"
                failures = len(world.exhausted_sites.get(ops_type, []))
                delay = self.build_cooldown_sec * (2 ** min(failures, 3))
                if self._ready(key, delay, now):
                    cmd = self._make_build_command(world, ops_type, priority="normal")
                    if cmd is not None:
                        self.last_diagnosis = f"bottleneck:missing_ops:{ops_type}"
                        self._mark(key, now)
                        return [cmd]
                # A cooling or landlocked facility must not monopolize this tick.
                continue

        # 4. Storm defense coverage on storm-prone islands (Muerta, Pena, Sorna, Nublar)
        storm_bldg = REAL_BUILDING_IDS.get("storm_defense", "StormDefenceStation")
        if profile.storm_defense_required and not self._has_building_type(
            world, "stormdefencestation", "stormdefensestation"
        ):
            key = f"build:{storm_bldg}"
            if self._ready(key, self.build_cooldown_sec, now):
                cmd = self._make_build_command(world, storm_bldg, priority="high")
                if cmd is not None:
                    self.last_diagnosis = f"bottleneck:storm_defense:{storm_bldg}"
                    self._mark(key, now)
                    return [cmd]

        # 5. Guest service & 5-star rating bottleneck deficits
        if world.ratings is not None and (world.guests is None or world.guests.total != 0):
            deficits: list[tuple[float, str, str]] = []
            for metric, building_type in GUEST_SERVICE_BUILDINGS.items():
                val = getattr(world.ratings, metric, None)
                if val is not None and val < self.guest_service_threshold:
                    deficits.append((float(val), metric, building_type))

            cap_val = getattr(world.ratings, "capacity", None)
            if cap_val is not None and float(cap_val) < 0.75:
                deficits.append((float(cap_val), "capacity", REAL_BUILDING_IDS.get("hotel", "Hotel")))

            vis_val = getattr(world.ratings, "dino_visibility", None)
            if vis_val is not None and float(vis_val) < 0.75:
                vis_btype = (
                    REAL_BUILDING_IDS.get("viewing_platform", "ViewingPlatform")
                    if self._has_building_type(world, "viewinggallery")
                    else REAL_BUILDING_IDS.get("viewing_gallery", "ViewingGallery")
                )
                deficits.append((float(vis_val), "dino_visibility", vis_btype))

            trans_val = getattr(world.ratings, "transport", None)
            if trans_val is not None and float(trans_val) < 0.70:
                deficits.append((float(trans_val), "transport", "MonorailLoop"))

            deficits.sort(key=lambda t: t[0])
            for val, metric, building_type in deficits:
                if starter and (
                    building_type not in ("FastFood", "ClothesShop") or avail_capex < 200_000
                ):
                    continue
                if starter and self._has_building_type(world, building_type.lower()):
                    continue
                if metric == "transport":
                    mono_cmds = self._try_monorail_loop(world, profile, now)
                    if mono_cmds:
                        return mono_cmds
                    continue

                key = f"build:{building_type}"
                if self._ready(key, self.build_cooldown_sec, now):
                    pref_xz: Optional[Vec2 | tuple[float, float]] = None
                    if metric == "dino_visibility":
                        centers = self._enclosure_centers(world)
                        if centers:
                            pref_xz = (centers[0][0], centers[0][1])
                    cmd = self._make_build_command(
                        world, building_type, priority="normal", preferred_xz=pref_xz
                    )
                    if cmd is not None:
                        self.last_diagnosis = (
                            f"bottleneck:guest_service:{metric}={val:.2f}->{building_type}"
                        )
                        self._mark(key, now)
                        return [cmd]

        # 6. Hatchery readiness -> hatchery_release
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

        if starter and (self.phase_fsm.phase in ("BOOTSTRAP", "POSITIVE_CASHFLOW") or len(world.dinosaurs) < 8):
            # Reserve the starter paddock for compatible herbivores.
            return []

        # 7. Active build_enclosure saga progression or new enclosure / incubation planning
        if self.saga_runner.has_active("build_enclosure"):
            saga_cmds = self.saga_runner.tick(world, now=now)
            if saga_cmds:
                self.last_diagnosis = "saga:build_enclosure"
                return saga_cmds

        if not getattr(world, "enclosures", None):
            infer_fn = getattr(world, "infer_existing_enclosures", None)
            if callable(infer_fn):
                infer_fn()

        decision: Optional[IncubationDecision] = plan_next_incubation(
            world,
            budget=avail_capex,
            max_comfort_threshold=0.65,
            perfect_world=False,
        )
        if decision is not None:
            spec = SPECIES_CATALOG.get(decision.species_id)
            if decision.needs_new_enclosure:
                key = f"build:enclosure:{decision.species_id}"
                if self._ready(key, self.build_cooldown_sec, now):
                    districts = DistrictPlanner(
                        enclosure_radius_m=profile.enclosure_radius_m
                    ).analyze(world.buildable_map, world.buildings)
                    picked = self._pick_enclosure_site(world, districts, profile)
                    if picked is not None:
                        enc_id, vertices, curve_m, site_theme = picked
                        feeder_type = (
                            REAL_BUILDING_IDS.get("carnivore_feeder", "CarnivoreFeeder")
                            if (spec is not None and spec.diet == "carnivore")
                            else REAL_BUILDING_IDS.get("herbivore_feeder", "HerbivoreFeeder_Ground")
                        )
                        saga = make_build_enclosure_saga(
                            enclosure_id=f"{enc_id}-{decision.species_id}",
                            vertices=vertices,
                            world=world,
                            theme=decision.theme or site_theme,
                            wall_element=profile.preferred_wall_element,
                            curve_offset_m=curve_m,
                            feeder_type=feeder_type,
                            build_gallery=True,
                            build_hatchery=True,
                        )
                        saga.metadata["species"] = [decision.species_id]
                        if self.saga_runner.submit(saga):
                            self._mark(key, now)
                            self.last_diagnosis = f"bottleneck:new_enclosure:{decision.species_id}"
                            return self.saga_runner.tick(world, now=now)
            else:
                hid = self._find_ready_hatchery(world, target_enclosure_id=decision.target_enclosure_id)
                key = f"incubate:{decision.species_id}"
                if hid is not None and self._ready(key, self.release_cooldown_sec, now):
                    self._mark(key, now)
                    self.last_diagnosis = f"bottleneck:incubate:{decision.species_id}"
                    out_cmds: list[CommandItem] = []
                    if decision.apply_genetics:
                        out_cmds.append(
                            CommandItem(
                                cmd_id=self._cmd_id("strat-gene"),
                                type="genome_modify",
                                priority="normal",
                                params={
                                    "species_id": decision.species_id,
                                    "apply_cosmetic": True,
                                    "apply_rating_genes": True,
                                },
                            )
                        )
                    out_cmds.append(
                        CommandItem(
                            cmd_id=self._cmd_id("strat-inc"),
                            type="hatchery_incubate",
                            priority="normal",
                            params={
                                "hatchery_id": hid,
                                "species_id": decision.species_id,
                                "count": decision.count,
                            },
                        )
                    )
                    return out_cmds

        # 8. Advance any remaining active sagas
        if self.saga_runner.has_active():
            saga_cmds = self.saga_runner.tick(world, now=now)
            if saga_cmds:
                self.last_diagnosis = "saga:active"
                return saga_cmds

        self.last_diagnosis = "nominal"
        return []
