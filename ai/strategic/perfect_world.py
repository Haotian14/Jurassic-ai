"""Layer 3 PerfectWorldArchitect: post-campaign 0.95+ coverage, organic biome enclosures & genetics."""

from __future__ import annotations

import math
import time
import uuid
from typing import Any, Optional

from ..bridge.models import CommandItem
from ..bridge.world_model import WorldModel
from ..campaign.island_profiles import IslandProfile
from ..layout.districts import DistrictPlanner, EnclosureSite, ParkDistricts
from ..layout.solver import Vec2, find_buildable_site
from ..optimizer.planner import IncubationDecision, plan_next_incubation
from ..optimizer.species_db import REAL_BUILDING_IDS, SPECIES_CATALOG, SpeciesSpec
from ..tactical.sagas import (
    SagaRunner,
    make_build_enclosure_saga,
    make_monorail_loop_saga,
)

PERFECT_COVERAGE_THRESHOLD: float = 0.95

_PERFECT_SERVICE_BUILDINGS: dict[str, str] = {
    "food": REAL_BUILDING_IDS.get("restaurant", "Restaurant"),
    "drink": REAL_BUILDING_IDS.get("restaurant", "Restaurant"),
    "fun": REAL_BUILDING_IDS.get("arcade", "Arcade"),
    "shopping": REAL_BUILDING_IDS.get("clothes_shop", "ClothesShop"),
    "toilet": REAL_BUILDING_IDS.get("restroom", "Restroom"),
    "safety": REAL_BUILDING_IDS.get("storm_defense", "StormDefenceStation"),
    "capacity": REAL_BUILDING_IDS.get("hotel", "Hotel"),
    "dino_visibility": REAL_BUILDING_IDS.get("viewing_platform", "ViewingPlatform"),
}

_PREFERRED_PERFECT_WALLS: tuple[str, ...] = (
    "HeavySteelElectricFence",
    "ConcreteElectricFence",
    "ElectricWireElement",
)


def _select_perfect_wall_element(world: WorldModel, profile: IslandProfile) -> str:
    catalog = getattr(world, "catalog", None) or {}
    elements = [str(e) for e in catalog.get("elements", [])]
    if elements:
        for preferred in _PREFERRED_PERFECT_WALLS:
            for elem in elements:
                if preferred.lower() in elem.lower():
                    return elem
    if profile.preferred_wall_element in _PREFERRED_PERFECT_WALLS:
        return profile.preferred_wall_element
    return "HeavySteelElectricFence"


def _build_biome_brushes(
    cx: float,
    cz: float,
    radius_m: float,
    spec: Optional[SpeciesSpec],
) -> list[dict[str, Any]]:
    """Generate themed terrain & foliage brushes (water, forest, shrub, paint_*, smooth)."""
    r_inner = max(8.0, radius_m * 0.35)
    forest_ratio = spec.forest_ratio if spec is not None else 0.25
    water_ratio = spec.water_ratio if spec is not None else 0.15
    theme = spec.biome_theme if spec is not None else "temperate_meadow"

    paint_brush = "paint_sand" if "savanna" in theme else "paint_rock"
    return [
        {
            "brush_type": "smooth",
            "position": {"x": round(cx, 2), "z": round(cz, 2)},
            "radius": round(min(45.0, radius_m * 0.75), 2),
            "strength": 0.45,
        },
        {
            "brush_type": "water",
            "position": {"x": round(cx - r_inner * 0.65, 2), "z": round(cz - r_inner * 0.45, 2)},
            "radius": round(max(8.0, min(22.0, radius_m * max(0.22, water_ratio * 1.4))), 2),
            "strength": 0.65,
        },
        {
            "brush_type": "forest",
            "position": {"x": round(cx + r_inner * 0.65, 2), "z": round(cz + r_inner * 0.45, 2)},
            "radius": round(max(10.0, min(28.0, radius_m * max(0.28, forest_ratio * 1.2))), 2),
            "strength": 0.70,
        },
        {
            "brush_type": "shrub",
            "position": {"x": round(cx - r_inner * 0.35, 2), "z": round(cz + r_inner * 0.60, 2)},
            "radius": round(max(10.0, min(25.0, radius_m * 0.45)), 2),
            "strength": 0.55,
        },
        {
            "brush_type": paint_brush,
            "position": {"x": round(cx + r_inner * 0.35, 2), "z": round(cz - r_inner * 0.60, 2)},
            "radius": round(max(8.0, min(20.0, radius_m * 0.35)), 2),
            "strength": 0.50,
        },
    ]


class PerfectWorldArchitect:
    """Post-campaign park perfection architect (0.95+ coverage, biome enclosures, genetics)."""

    def __init__(
        self,
        coverage_threshold: float = PERFECT_COVERAGE_THRESHOLD,
        build_cooldown_sec: float = 20.0,
        genetics_cooldown_sec: float = 25.0,
        incubate_cooldown_sec: float = 15.0,
    ) -> None:
        self.coverage_threshold = coverage_threshold
        self.build_cooldown_sec = build_cooldown_sec
        self.genetics_cooldown_sec = genetics_cooldown_sec
        self.incubate_cooldown_sec = incubate_cooldown_sec
        self._cooldowns: dict[str, float] = {}
        self._skin_seed: int = 1
        self._enclosure_seq: int = 1
        self.last_action: Optional[str] = None

    @staticmethod
    def _cmd_id(prefix: str) -> str:
        return f"{prefix}-{uuid.uuid4().hex[:6]}"

    def _ready(self, key: str, cooldown_sec: float, now: float) -> bool:
        last = self._cooldowns.get(key)
        return last is None or (now - last) >= cooldown_sec

    def _mark(self, key: str, now: float) -> None:
        self._cooldowns[key] = now

    @staticmethod
    def _existing_enclosure_centers(world: WorldModel) -> list[tuple[float, float, float]]:
        out: list[tuple[float, float, float]] = []
        enclosures = getattr(world, "enclosures", None) or {}
        if isinstance(enclosures, dict):
            for enc in enclosures.values():
                if isinstance(enc, dict) and enc.get("centroid"):
                    c = enc["centroid"]
                    out.append((float(c[0]), float(c[1]), float(enc.get("radius_m") or 35.0)))
        return out

    def _pick_unused_enclosure_site(
        self,
        world: WorldModel,
        districts: ParkDistricts,
        profile: IslandProfile,
    ) -> tuple[str, list[tuple[float, float]], float, tuple[float, float], str]:
        existing = self._existing_enclosure_centers(world)
        for site in districts.enclosure_sites:
            too_close = any(
                math.hypot(site.center.x - cx, site.center.z - cz) < max(site.radius_m, r) * 1.4
                for cx, cz, r in existing
            )
            if not too_close and len(site.vertices) >= 3:
                curve = site.organic_curve_m if site.organic_curve_m != 0.0 else 6.0
                return (
                    site.site_id,
                    list(site.vertices),
                    curve,
                    (site.center.x, site.center.z),
                    site.theme,
                )

        # Fallback: synthesize an organic 8-gon away from existing buildings & enclosures
        radius_m = max(24.0, min(45.0, float(profile.enclosure_radius_m)))
        anchor = districts.guest_hub_anchor
        site_pt = None
        if world.buildable_map.rows:
            blockers = [*world.buildings, *[(cx, cz) for cx, cz, _ in existing]]
            site_pt = find_buildable_site(
                buildable_map=world.buildable_map,
                preferred_xz=(anchor.x + radius_m * 1.5, anchor.z + radius_m * 1.5),
                min_clearance_m=max(20.0, radius_m * 0.6),
                network_nodes=world.network_nodes,
                existing_buildings=blockers,
            )
        cx = float(site_pt.x) if site_pt is not None else round(anchor.x + 85.0 + len(existing) * 75.0, 2)
        cz = float(site_pt.z) if site_pt is not None else round(anchor.z + 85.0, 2)
        n_sides = 8
        vertices: list[tuple[float, float]] = []
        for k in range(n_sides):
            ang = 2.0 * math.pi * k / n_sides
            r_mod = radius_m * (1.0 + 0.08 * math.sin(2.0 * ang))
            vertices.append((round(cx + r_mod * math.cos(ang), 2), round(cz + r_mod * math.sin(ang), 2)))
        idx = self._enclosure_seq
        self._enclosure_seq += 1
        return f"PW-ENC-{idx}", vertices, round(max(4.0, radius_m * 0.14), 2), (cx, cz), "temperate_meadow"

    @staticmethod
    def _fallback_monorail_ring(world: WorldModel, districts: ParkDistricts) -> list[tuple[float, float]]:
        if len(districts.monorail_ring) >= 2:
            return list(districts.monorail_ring)
        enclosures = getattr(world, "enclosures", None) or {}
        pts: list[tuple[float, float]] = [(districts.guest_hub_anchor.x, districts.guest_hub_anchor.z)]
        if isinstance(enclosures, dict):
            for enc in enclosures.values():
                if isinstance(enc, dict) and enc.get("centroid"):
                    c = enc["centroid"]
                    pts.append((float(c[0]), float(c[1])))
        if len(pts) < 2:
            ax, az = districts.guest_hub_anchor.x, districts.guest_hub_anchor.z
            pts = [(ax, az), (ax + 70.0, az), (ax + 35.0, az + 65.0)]
        return pts

    @staticmethod
    def _find_hatchery(world: WorldModel) -> Optional[str]:
        for b in world.buildings:
            btype = (b.type or "").lower()
            is_hatch = bool(b.is_hatchery) or "hammond" in btype or "hatchery" in btype
            if not is_hatch:
                continue
            if b.is_operational is False or b.is_powered is False:
                continue
            avail = getattr(b, "hatchery_available_space", None)
            if avail is not None and avail <= 0:
                continue
            return b.hatchery_id or b.id
        return None

    def _place_service_building(
        self,
        world: WorldModel,
        building_type: str,
        preferred_xz: tuple[float, float],
    ) -> Optional[CommandItem]:
        site = None
        if world.buildable_map.rows:
            site = find_buildable_site(
                buildable_map=world.buildable_map,
                preferred_xz=preferred_xz,
                min_clearance_m=20.0,
                network_nodes=world.network_nodes,
                existing_buildings=[*world.buildings, *world.exhausted_sites.get(building_type, [])],
            )
        pos = (float(site.x), float(site.z)) if site is not None else preferred_xz
        return CommandItem(
            cmd_id=self._cmd_id("pw-build"),
            type="build_place",
            priority="normal",
            params={
                "building_type": building_type,
                "position": {"x": round(pos[0], 2), "y": 0.0, "z": round(pos[1], 2)},
                "rotation_deg": 0.0,
                "flatten": True,
            },
        )

    def evaluate(
        self,
        world: WorldModel,
        saga_runner: SagaRunner,
        profile: IslandProfile,
        now: Optional[float] = None,
    ) -> list[CommandItem]:
        """Optimize park to 0.95+ coverages, organic biome enclosures, and high-rating genetics."""
        if not world.ready or world.is_defcon_red:
            return []

        now = time.monotonic() if now is None else now
        avail_capex = world.available_capex(profile.emergency_cash_floor)
        if avail_capex <= 0.0:
            return []

        commands: list[CommandItem] = []

        # Release any finished hatchlings immediately
        for b in world.buildings:
            if (b.hatchery_ready_count or 0) > 0:
                hid = b.hatchery_id or b.id
                key = f"pw_release:{hid}"
                if self._ready(key, 10.0, now):
                    commands.append(
                        CommandItem(
                            cmd_id=self._cmd_id("pw-rel"),
                            type="hatchery_release",
                            priority="normal",
                            params={"hatchery_id": hid},
                        )
                    )
                    self._mark(key, now)

        planner = DistrictPlanner(enclosure_radius_m=profile.enclosure_radius_m, max_enclosures=8)
        districts = planner.analyze(world.buildable_map, world.buildings)

        # 1. Coverage >= 0.95 across all guest, safety, capacity, transport & visibility metrics
        if world.ratings is not None:
            deficits: list[tuple[float, str]] = []
            for metric in (
                "food",
                "drink",
                "fun",
                "shopping",
                "toilet",
                "safety",
                "capacity",
                "transport",
                "dino_visibility",
            ):
                val = getattr(world.ratings, metric, None)
                if val is not None and float(val) < self.coverage_threshold:
                    deficits.append((float(val), metric))
            deficits.sort(key=lambda item: item[0])

            for val, metric in deficits:
                if metric == "transport":
                    if not saga_runner.has_active("monorail_loop") and self._ready(
                        "pw_monorail", self.build_cooldown_sec, now
                    ):
                        ring = self._fallback_monorail_ring(world, districts)
                        mono_saga = make_monorail_loop_saga(ring, world)
                        if mono_saga is not None and saga_runner.submit(mono_saga):
                            self._mark("pw_monorail", now)
                            self.last_action = f"monorail_loop:transport={val:.2f}"
                            break
                    continue

                btype = _PERFECT_SERVICE_BUILDINGS.get(metric)
                if btype is None:
                    continue
                key = f"pw_build:{btype}"
                if self._ready(key, self.build_cooldown_sec, now):
                    pref = (districts.guest_hub_anchor.x, districts.guest_hub_anchor.z)
                    if metric == "dino_visibility":
                        centers = self._existing_enclosure_centers(world)
                        if centers:
                            pref = (centers[0][0], centers[0][1])
                    cmd = self._place_service_building(world, btype, pref)
                    if cmd is not None:
                        self._mark(key, now)
                        self.last_action = f"coverage:{metric}={val:.2f}->{btype}"
                        commands.append(cmd)
                        break

        # 2. Organic curved biome enclosures for uncollected species + aging replenishment
        decision: Optional[IncubationDecision] = plan_next_incubation(
            world,
            budget=avail_capex,
            max_comfort_threshold=0.75,
            perfect_world=True,
        )
        if decision is not None:
            spec = SPECIES_CATALOG.get(decision.species_id)
            if decision.needs_new_enclosure and not saga_runner.has_active("build_enclosure"):
                if self._ready(f"pw_enc:{decision.species_id}", self.build_cooldown_sec, now):
                    enc_id, vertices, curve_m, center_xz, site_theme = self._pick_unused_enclosure_site(
                        world, districts, profile
                    )
                    wall_elem = _select_perfect_wall_element(world, profile)
                    feeder_type = (
                        REAL_BUILDING_IDS.get("carnivore_feeder", "CarnivoreFeeder")
                        if (spec is not None and spec.diet == "carnivore")
                        else REAL_BUILDING_IDS.get("herbivore_feeder", "HerbivoreFeeder_Ground")
                    )
                    brushes = _build_biome_brushes(
                        center_xz[0],
                        center_xz[1],
                        profile.enclosure_radius_m,
                        spec,
                    )
                    saga = make_build_enclosure_saga(
                        enclosure_id=f"{enc_id}-{decision.species_id}",
                        vertices=vertices,
                        world=world,
                        theme=decision.theme or site_theme,
                        wall_element=wall_elem,
                        curve_offset_m=curve_m,
                        feeder_type=feeder_type,
                        habitat_brushes=brushes,
                        build_gallery=True,
                        build_hatchery=True,
                    )
                    saga.metadata["species"] = [decision.species_id]
                    if saga_runner.submit(saga):
                        self._mark(f"pw_enc:{decision.species_id}", now)
                        self.last_action = f"organic_enclosure:{decision.species_id}"
            elif not decision.needs_new_enclosure:
                # 3. Genome modification (cosmetics + rating genes) + hatchery incubation
                g_key = f"pw_genome:{decision.species_id}"
                if self._ready(g_key, self.genetics_cooldown_sec, now):
                    commands.append(
                        CommandItem(
                            cmd_id=self._cmd_id("pw-gene"),
                            type="genome_modify",
                            priority="normal",
                            params={
                                "species_id": decision.species_id,
                                "apply_cosmetic": True,
                                "apply_rating_genes": True,
                                "seed": self._skin_seed,
                            },
                        )
                    )
                    self._skin_seed += 1
                    self._mark(g_key, now)

                hid = self._find_hatchery(world)
                i_key = f"pw_incubate:{decision.species_id}"
                if hid is not None and self._ready(i_key, self.incubate_cooldown_sec, now):
                    commands.append(
                        CommandItem(
                            cmd_id=self._cmd_id("pw-inc"),
                            type="hatchery_incubate",
                            priority="normal",
                            params={
                                "hatchery_id": hid,
                                "species_id": decision.species_id,
                                "count": decision.count,
                            },
                        )
                    )
                    self._mark(i_key, now)
                    self.last_action = f"incubate:{decision.species_id}({decision.reason})"

        commands.extend(saga_runner.tick(world, now=now))
        return commands
