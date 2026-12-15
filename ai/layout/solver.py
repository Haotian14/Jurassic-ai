"""Grid-based modular industrial layout solver for JWE1 parks (Phase 3)."""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

from ..bridge.models import CommandItem, NetworkNodeState
from ..bridge.world_model import BuildableMap
from ..optimizer.planner import EnclosurePlan
from .districts import (
    DistrictPlanner,
    EnclosureSite,
    ParkDistricts,
    Vec2,
    _extract_xz,
    route_network_segments,
)

# Live-captured JWE1 network element IDs ([JAI_BUILD_PROBE])
DEFAULT_WALL_ELEMENT = "WireElement"
DEFAULT_POWER_ELEMENT = "PylonElement"
DEFAULT_PATH_ELEMENT = "FlatFancyPathElement"
DEFAULT_NETWORK_ELEMENTS: dict[str, str] = {
    "Wall": DEFAULT_WALL_ELEMENT,
    "Power": DEFAULT_POWER_ELEMENT,
    "Path": DEFAULT_PATH_ELEMENT,
}


@dataclass
class PlacedBuilding:
    building_type: str
    label: str
    position: Vec2
    rotation_deg: float = 0.0


@dataclass
class PlacedFenceSegment:
    fence_type: str
    start: Vec2
    end: Vec2


@dataclass
class IndustrialParkBlueprint:
    origin: Vec2
    width_m: float
    depth_m: float
    buildings: list[PlacedBuilding] = field(default_factory=list)
    fences: list[PlacedFenceSegment] = field(default_factory=list)
    enclosures: list[EnclosurePlan] = field(default_factory=list)

    def to_commands(self) -> list[CommandItem]:
        """Compile blueprint into structured Phase 3 protocol CommandItems."""
        cmds: list[CommandItem] = []
        for seg in self.fences:
            cmds.append(
                CommandItem(
                    cmd_id=f"fence-{uuid.uuid4().hex[:6]}",
                    type="fence_place",
                    priority="low",
                    params={
                        "network": "Wall",
                        "fence_type": seg.fence_type,
                        "element_type": seg.fence_type,
                        "start": {"x": seg.start.x, "y": 0.0, "z": seg.start.z},
                        "end": {"x": seg.end.x, "y": 0.0, "z": seg.end.z},
                    },
                )
            )
        for b in self.buildings:
            cmds.append(
                CommandItem(
                    cmd_id=f"build-{uuid.uuid4().hex[:6]}",
                    type="build_place",
                    priority="low",
                    params={
                        "building_type": b.building_type,
                        "label": b.label,
                        "position": {"x": b.position.x, "y": 0.0, "z": b.position.z},
                        "rotation_deg": b.rotation_deg,
                        "flatten": True,
                    },
                )
            )
        return cmds

    def render_ascii(self, cols: int = 56, rows: int = 24) -> str:
        """Render a compact ASCII top-down map of the planned industrial park."""
        grid = [["." for _ in range(cols)] for _ in range(rows)]

        def to_cell(v: Vec2) -> tuple[int, int]:
            c = int(((v.x - self.origin.x) / max(1.0, self.width_m)) * (cols - 1))
            r = int(((v.z - self.origin.z) / max(1.0, self.depth_m)) * (rows - 1))
            return max(0, min(cols - 1, c)), max(0, min(rows - 1, r))

        # Draw fences
        for seg in self.fences:
            c0, r0 = to_cell(seg.start)
            c1, r1 = to_cell(seg.end)
            steps = max(abs(c1 - c0), abs(r1 - r0), 1)
            for i in range(steps + 1):
                c = round(c0 + (c1 - c0) * i / steps)
                r = round(r0 + (r1 - r0) * i / steps)
                grid[r][c] = "#"

        # Draw buildings with legend characters
        legend = {
            "Hatchery": "H",
            "ViewingGallery": "V",
            "PowerStation": "P",
            "Substation": "p",
            "ACUCenter": "A",
            "RangerStation": "R",
            "EmergencyShelter": "S",
            "Restaurant": "F",
            "ClothesShop": "C",
            "Arcade": "G",
            "Restroom": "T",
            "Feeder": "f",
        }
        for b in self.buildings:
            c, r = to_cell(b.position)
            grid[r][c] = legend.get(b.building_type, "B")

        header = "Legend: #=Fence H=Hatchery V=Gallery f=Feeder P=Power A=ACU R=Ranger S=Shelter F/C/G/T=GuestHub"
        return header + "\n" + "\n".join("".join(row) for row in grid)


class IndustrialLayoutSolver:
    """Places standardized modular enclosures along a central high-coverage guest/ops spine."""

    def __init__(
        self,
        origin: Vec2 = Vec2(0.0, 0.0),
        enclosure_w: float = 110.0,
        enclosure_d: float = 95.0,
        spine_w: float = 50.0,
    ) -> None:
        self.origin = origin
        self.enclosure_w = enclosure_w
        self.enclosure_d = enclosure_d
        self.spine_w = spine_w

    def solve(self, enclosures: list[EnclosurePlan]) -> IndustrialParkBlueprint:
        n_rows = max(1, (len(enclosures) + 1) // 2)
        total_w = self.enclosure_w * 2 + self.spine_w + 20.0
        total_d = n_rows * (self.enclosure_d + 15.0) + 60.0
        bp = IndustrialParkBlueprint(
            origin=self.origin,
            width_m=total_w,
            depth_m=total_d,
            enclosures=enclosures,
        )

        spine_cx = self.origin.x + self.enclosure_w + self.spine_w / 2.0 + 10.0

        # 1. Central Operations & Power Block at the head of the spine (fast ACU/Ranger dispatch)
        ops_z = self.origin.z + 20.0
        bp.buildings.extend(
            [
                PlacedBuilding("PowerStation", "OPS-Power-1", Vec2(spine_cx - 25.0, ops_z), 0.0),
                PlacedBuilding("ACUCenter", "OPS-ACU-1", Vec2(spine_cx, ops_z), 0.0),
                PlacedBuilding("RangerStation", "OPS-Ranger-1", Vec2(spine_cx + 25.0, ops_z), 0.0),
            ]
        )

        # 2. Modular Enclosures (left & right of the central guest spine)
        for idx, enc in enumerate(enclosures):
            row = idx // 2
            is_right = (idx % 2) == 1
            x0 = (
                (spine_cx + self.spine_w / 2.0)
                if is_right
                else (self.origin.x + 10.0)
            )
            z0 = self.origin.z + 55.0 + row * (self.enclosure_d + 15.0)
            x1 = x0 + self.enclosure_w
            z1 = z0 + self.enclosure_d

            fence_type = DEFAULT_WALL_ELEMENT
            # 4 perimeter fence segments
            bp.fences.extend(
                [
                    PlacedFenceSegment(fence_type, Vec2(x0, z0), Vec2(x1, z0)),
                    PlacedFenceSegment(fence_type, Vec2(x1, z0), Vec2(x1, z1)),
                    PlacedFenceSegment(fence_type, Vec2(x1, z1), Vec2(x0, z1)),
                    PlacedFenceSegment(fence_type, Vec2(x0, z1), Vec2(x0, z0)),
                ]
            )

            # Viewing Gallery facing the central guest spine + Hatchery + Feeder
            gallery_x = x0 if is_right else x1
            gallery_rot = 270.0 if is_right else 90.0
            bp.buildings.extend(
                [
                    PlacedBuilding("ViewingGallery", f"{enc.enclosure_id}-Gallery", Vec2(gallery_x, (z0 + z1) / 2.0), gallery_rot),
                    PlacedBuilding("Hatchery", f"{enc.enclosure_id}-Hatchery", Vec2((x0 + x1) / 2.0, z0), 180.0),
                    PlacedBuilding("Feeder", f"{enc.enclosure_id}-Feeder", Vec2((x0 + x1) / 2.0, (z0 + z1) / 2.0), 0.0),
                ]
            )

            # High-coverage Guest Hub + Emergency Shelter along the spine for each row
            if not is_right:
                hub_z = (z0 + z1) / 2.0
                bp.buildings.extend(
                    [
                        PlacedBuilding("EmergencyShelter", f"HUB-{row + 1}-Shelter", Vec2(spine_cx, hub_z - 22.0)),
                        PlacedBuilding("Restaurant", f"HUB-{row + 1}-Food", Vec2(spine_cx - 10.0, hub_z - 5.0)),
                        PlacedBuilding("ClothesShop", f"HUB-{row + 1}-Shop", Vec2(spine_cx + 10.0, hub_z - 5.0)),
                        PlacedBuilding("Arcade", f"HUB-{row + 1}-Fun", Vec2(spine_cx - 10.0, hub_z + 12.0)),
                        PlacedBuilding("Restroom", f"HUB-{row + 1}-Restroom", Vec2(spine_cx + 10.0, hub_z + 12.0)),
                        PlacedBuilding("Substation", f"HUB-{row + 1}-Substation", Vec2(spine_cx, hub_z + 28.0)),
                    ]
                )

        return bp


def find_buildable_site(
    buildable_map: BuildableMap,
    preferred_xz: tuple[float, float] | Vec2 = (0.0, 0.0),
    min_clearance_m: float = 20.0,
    existing_buildings: Optional[Sequence[Any]] = None,
    network_nodes: Sequence[NetworkNodeState] = (),
    network_clearance_m: float = 18.0,
) -> Optional[Vec2]:
    """Query a live BuildableMap to find the nearest valid (x, z) buildable site.

    Selects a '.' (buildable) cell inside the playable island boundary that maintains
    at least ``min_clearance_m`` distance from '#' blocked cells, 'X' outside cells,
    and all ``existing_buildings``, minimizing Euclidean distance to ``preferred_xz``.
    """
    rows = buildable_map.rows
    if not rows:
        return None

    step = float(buildable_map.step_m or 20.0)
    if step <= 0.0:
        step = 20.0

    origin_x = float(buildable_map.origin.x) if buildable_map.origin is not None else 0.0
    origin_z = float(buildable_map.origin.z) if buildable_map.origin is not None else 0.0
    if (
        buildable_map.size is not None
        and buildable_map.size.x > 0.0
        and buildable_map.size.z > 0.0
    ):
        min_x = origin_x - (float(buildable_map.size.x) * 0.5)
        min_z = origin_z - (float(buildable_map.size.z) * 0.5)
    else:
        min_x = origin_x
        min_z = origin_z

    pref = _extract_xz(preferred_xz) or (0.0, 0.0)
    pref_x, pref_z = pref

    existing_pts: list[tuple[float, float]] = []
    if existing_buildings:
        for b in existing_buildings:
            pt = _extract_xz(b)
            if pt is not None:
                existing_pts.append(pt)

    # Only connect endpoints reported by Cobra. Adjacent entries can be unrelated.
    nodes = {n.id: n for n in network_nodes if n.position and n.network in ("Wall", "Power", "Path")}
    segments = []
    for node in nodes.values():
        a = node.position
        segments.append((a.x, a.z, 0.0, 0.0, 1.0))
        for link in node.links:
            other = nodes.get(link)
            if other and other.network == node.network:
                dx, dz = other.position.x - a.x, other.position.z - a.z
                segments.append((a.x, a.z, dx, dz, dx*dx + dz*dz or 1.0))

    def near_network(x: float, z: float) -> bool:
        for ax, az, dx, dz, length_sq in segments:
            t = max(0.0, min(1.0, ((x - ax)*dx + (z - az)*dz) / length_sq))
            if math.hypot(x - ax - t*dx, z - az - t*dz) < network_clearance_m:
                return True
        return False

    clearance = max(0.0, float(min_clearance_m))
    cell_radius = int(math.ceil(clearance / step)) if clearance > 0.0 else 0
    num_rows = len(rows)

    best_site: Optional[Vec2] = None
    best_dist_sq: float = float("inf")

    for r in range(num_rows):
        row_str = rows[r]
        num_cols = len(row_str)
        wz = min_z + (r + 0.5) * step
        for c in range(num_cols):
            if row_str[c] != ".":
                continue

            wx = min_x + (c + 0.5) * step

            # Early prune if already farther than best found so far
            dx_pref = wx - pref_x
            dz_pref = wz - pref_z
            dist_sq = dx_pref * dx_pref + dz_pref * dz_pref
            if dist_sq >= best_dist_sq:
                continue

            # Check clearance against nearby '#' blocked or 'X' outside cells
            if cell_radius > 0:
                r_lo = max(0, r - cell_radius)
                r_hi = min(num_rows - 1, r + cell_radius)
                blocked_nearby = False
                for nr in range(r_lo, r_hi + 1):
                    nrow = rows[nr]
                    c_lo = max(0, c - cell_radius)
                    c_hi = min(len(nrow) - 1, c + cell_radius)
                    dz_cell = (nr - r) * step
                    for nc in range(c_lo, c_hi + 1):
                        if nrow[nc] == ".":
                            continue
                        dx_cell = (nc - c) * step
                        if math.hypot(dx_cell, dz_cell) < clearance:
                            blocked_nearby = True
                            break
                    if blocked_nearby:
                        break
                if blocked_nearby:
                    continue

            # Check clearance against existing buildings
            if clearance > 0.0 and existing_pts:
                too_close = False
                for ex, ez in existing_pts:
                    if math.hypot(wx - ex, wz - ez) < clearance:
                        too_close = True
                        break
                if too_close:
                    continue

            if near_network(wx, wz):
                continue

            best_dist_sq = dist_sq
            best_site = Vec2(round(wx, 2), round(wz, 2))

    return best_site
