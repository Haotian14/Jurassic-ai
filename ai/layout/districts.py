"""Spatial district analysis and obstacle-aware network routing for JWE1 parks."""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass
from typing import Any, Iterator, Optional, Sequence

from ..bridge.world_model import BuildableMap

DEFAULT_BIOME_THEMES: tuple[str, ...] = (
    "temperate_meadow",
    "lush_forest",
    "river_floodplain",
    "open_savanna",
    "fern_woodland",
    "redwood_canopy",
    "jungle_thicket",
    "ancient_forest",
)


@dataclass(frozen=True)
class Vec2:
    x: float
    z: float

    def __iter__(self) -> Iterator[float]:
        yield self.x
        yield self.z


def _extract_xz(obj: Any) -> Optional[tuple[float, float]]:
    """Extract (x, z) coordinates from a BuildingState, PlacedBuilding, Vec2, Vec3, dict, or tuple."""
    if obj is None:
        return None
    if isinstance(obj, Vec2):
        return (float(obj.x), float(obj.z))
    if isinstance(obj, (tuple, list)) and len(obj) >= 2:
        return (float(obj[0]), float(obj[1]))
    if isinstance(obj, dict):
        pos = obj.get("position")
        if isinstance(pos, dict) and "x" in pos and "z" in pos:
            return (float(pos["x"]), float(pos["z"]))
        if "x" in obj and "z" in obj:
            return (float(obj["x"]), float(obj["z"]))
        return None
    pos = getattr(obj, "position", None)
    if pos is not None and hasattr(pos, "x") and hasattr(pos, "z"):
        return (float(pos.x), float(pos.z))
    if hasattr(obj, "x") and hasattr(obj, "z"):
        return (float(obj.x), float(obj.z))
    return None


@dataclass
class EnclosureSite:
    site_id: str
    center: Vec2
    radius_m: float
    vertices: list[tuple[float, float]]
    organic_curve_m: float
    theme: str = "general"


@dataclass
class ParkDistricts:
    ops_zone_anchor: Vec2
    guest_hub_anchor: Vec2
    enclosure_sites: list[EnclosureSite]
    monorail_ring: list[tuple[float, float]]


class _BuildableGrid:
    """Coordinate-mapped wrapper around a BuildableMap."""

    def __init__(self, buildable_map: BuildableMap) -> None:
        self.rows = buildable_map.rows
        self.num_rows = len(self.rows)
        self.num_cols = max((len(r) for r in self.rows), default=0)
        step = float(buildable_map.step_m or 20.0)
        self.step = step if step > 0.0 else 20.0

        origin_x = float(buildable_map.origin.x) if buildable_map.origin is not None else 0.0
        origin_z = float(buildable_map.origin.z) if buildable_map.origin is not None else 0.0
        if (
            buildable_map.size is not None
            and buildable_map.size.x > 0.0
            and buildable_map.size.z > 0.0
        ):
            self.min_x = origin_x - float(buildable_map.size.x) * 0.5
            self.min_z = origin_z - float(buildable_map.size.z) * 0.5
        else:
            self.min_x = origin_x
            self.min_z = origin_z

    def in_bounds(self, r: int, c: int) -> bool:
        return 0 <= r < self.num_rows and 0 <= c < len(self.rows[r])

    def cell(self, r: int, c: int) -> str:
        if not self.in_bounds(r, c):
            return "X"
        return self.rows[r][c]

    def cell_to_world(self, r: int, c: int) -> tuple[float, float]:
        return (
            round(self.min_x + (c + 0.5) * self.step, 2),
            round(self.min_z + (r + 0.5) * self.step, 2),
        )

    def world_to_cell(self, x: float, z: float) -> tuple[int, int]:
        c = int(math.floor((x - self.min_x) / self.step))
        r = int(math.floor((z - self.min_z) / self.step))
        return (r, c)

    def cell_at_world(self, x: float, z: float) -> str:
        r, c = self.world_to_cell(x, z)
        return self.cell(r, c)

    def dot_neighbors(self, r: int, c: int, radius: int = 1) -> int:
        count = 0
        for nr in range(r - radius, r + radius + 1):
            for nc in range(c - radius, c + radius + 1):
                if self.cell(nr, nc) == ".":
                    count += 1
        return count

    def outside_neighbors(self, r: int, c: int, radius: int = 1) -> int:
        count = 0
        for nr in range(r - radius, r + radius + 1):
            for nc in range(c - radius, c + radius + 1):
                if self.cell(nr, nc) == "X":
                    count += 1
        return count


class _DualMethod:
    """Allows DistrictPlanner.analyze(...) to be called on the class or an instance."""

    def __init__(self, func: Any) -> None:
        self.func = func

    def __get__(self, instance: Any, owner: Any) -> Any:
        target = instance if instance is not None else owner()
        return lambda *args, **kwargs: self.func(target, *args, **kwargs)


def _line_clear_of_outside(
    grid: _BuildableGrid,
    p0: tuple[float, float],
    p1: tuple[float, float],
) -> bool:
    dist = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
    sample_step = max(1.0, min(grid.step * 0.4, 5.0))
    steps = max(4, int(math.ceil(dist / sample_step)))
    for i in range(steps + 1):
        t = i / steps
        x = p0[0] + (p1[0] - p0[0]) * t
        z = p0[1] + (p1[1] - p0[1]) * t
        r, c = grid.world_to_cell(x, z)
        if grid.in_bounds(r, c) and grid.cell(r, c) == "X":
            return False
    return True


def _subdivide_segment(
    p0: tuple[float, float],
    p1: tuple[float, float],
    max_segment_len: float,
) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    dx = p1[0] - p0[0]
    dz = p1[1] - p0[1]
    dist = math.hypot(dx, dz)
    if dist < 4.5:
        return []
    n = max(1, int(math.ceil(dist / max_segment_len)))
    while n > 1 and (dist / n) < 4.5:
        n -= 1
    out: list[tuple[tuple[float, float], tuple[float, float]]] = []
    prev = (round(p0[0], 2), round(p0[1], 2))
    for i in range(1, n + 1):
        if i == n:
            nxt = (round(p1[0], 2), round(p1[1], 2))
        else:
            t = i / n
            nxt = (round(p0[0] + dx * t, 2), round(p0[1] + dz * t, 2))
        out.append((prev, nxt))
        prev = nxt
    return out


def _nearest_passable_cell(
    grid: _BuildableGrid,
    x: float,
    z: float,
) -> Optional[tuple[int, int]]:
    r0, c0 = grid.world_to_cell(x, z)
    r0 = max(0, min(grid.num_rows - 1, r0))
    c0 = max(0, min(grid.num_cols - 1, c0))
    if grid.in_bounds(r0, c0) and grid.cell(r0, c0) != "X":
        return (r0, c0)
    best: Optional[tuple[int, int]] = None
    best_d2 = float("inf")
    for r in range(grid.num_rows):
        for c in range(len(grid.rows[r])):
            if grid.rows[r][c] == "X":
                continue
            wx, wz = grid.cell_to_world(r, c)
            d2 = (wx - x) ** 2 + (wz - z) ** 2
            if d2 < best_d2:
                best_d2 = d2
                best = (r, c)
    return best


def _astar_around_outside(
    grid: _BuildableGrid,
    start_rc: tuple[int, int],
    goal_rc: tuple[int, int],
) -> Optional[list[tuple[int, int]]]:
    if start_rc == goal_rc:
        return [start_rc]
    gr, gc = goal_rc
    g_score: dict[tuple[int, int], float] = {start_rc: 0.0}
    came_from: dict[tuple[int, int], tuple[int, int]] = {}
    heap: list[tuple[float, int, int]] = [(math.hypot(gr - start_rc[0], gc - start_rc[1]), start_rc[0], start_rc[1])]
    closed: set[tuple[int, int]] = set()
    neighbors = (
        (-1, 0, 1.0), (1, 0, 1.0), (0, -1, 1.0), (0, 1, 1.0),
        (-1, -1, 1.4142), (-1, 1, 1.4142), (1, -1, 1.4142), (1, 1, 1.4142),
    )

    while heap:
        _, r, c = heapq.heappop(heap)
        cur = (r, c)
        if cur in closed:
            continue
        if cur == goal_rc:
            path = [cur]
            while cur in came_from:
                cur = came_from[cur]
                path.append(cur)
            path.reverse()
            return path
        closed.add(cur)
        cur_g = g_score[cur]
        for dr, dc, step_mult in neighbors:
            nr, nc = r + dr, c + dc
            if not grid.in_bounds(nr, nc):
                continue
            cell_val = grid.cell(nr, nc)
            if cell_val == "X":
                continue
            if dr != 0 and dc != 0:
                if grid.cell(r + dr, c) == "X" or grid.cell(r, c + dc) == "X":
                    continue
            terrain_pen = 1.0 if cell_val == "." else 1.5
            tentative_g = cur_g + step_mult * terrain_pen
            nxt = (nr, nc)
            if tentative_g < g_score.get(nxt, float("inf")):
                g_score[nxt] = tentative_g
                came_from[nxt] = cur
                h = math.hypot(gr - nr, gc - nc)
                heapq.heappush(heap, (tentative_g + h, nr, nc))
    return None


def _string_pull(
    grid: _BuildableGrid,
    pts: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    if len(pts) <= 2:
        return pts
    pulled = [pts[0]]
    idx = 0
    last = len(pts) - 1
    while idx < last:
        next_idx = last
        while next_idx > idx + 1:
            if _line_clear_of_outside(grid, pts[idx], pts[next_idx]):
                break
            next_idx -= 1
        pulled.append(pts[next_idx])
        idx = next_idx
    return pulled


def _collapse_short_hops(
    grid: _BuildableGrid,
    pts: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    if len(pts) <= 2:
        return pts
    cleaned = [pts[0]]
    for i, pt in enumerate(pts[1:-1], start=1):
        if math.hypot(pt[0] - cleaned[-1][0], pt[1] - cleaned[-1][1]) >= 4.5:
            cleaned.append(pt)
        elif not _line_clear_of_outside(grid, cleaned[-1], pts[i + 1]):
            cleaned.append(pt)
    if (
        math.hypot(pts[-1][0] - cleaned[-1][0], pts[-1][1] - cleaned[-1][1]) < 4.5
        and len(cleaned) > 1
        and _line_clear_of_outside(grid, cleaned[-2], pts[-1])
    ):
        cleaned[-1] = pts[-1]
    else:
        cleaned.append(pts[-1])
    return cleaned


def route_network_segments(
    start: tuple[float, float],
    end: tuple[float, float],
    max_segment_len: float = 45.0,
    buildable_map: Optional[BuildableMap] = None,
) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    """Subdivide a network link into JWE1-valid segments (4.5m..max_segment_len).

    When ``buildable_map`` is supplied, routes around ``'X'`` outside-park cells
    using 8-connected A* + line-of-sight string-pulling before subdividing.
    """
    sx, sz = float(start[0]), float(start[1])
    ex, ez = float(end[0]), float(end[1])
    eff_max = max(4.5, float(max_segment_len))

    if math.hypot(ex - sx, ez - sz) < 4.5:
        return []

    if buildable_map is None or not buildable_map.rows:
        return _subdivide_segment((sx, sz), (ex, ez), eff_max)

    grid = _BuildableGrid(buildable_map)
    if _line_clear_of_outside(grid, (sx, sz), (ex, ez)):
        return _subdivide_segment((sx, sz), (ex, ez), eff_max)

    start_rc = _nearest_passable_cell(grid, sx, sz)
    goal_rc = _nearest_passable_cell(grid, ex, ez)
    if start_rc is None or goal_rc is None:
        return []

    cell_path = _astar_around_outside(grid, start_rc, goal_rc)
    if not cell_path:
        return []

    world_pts: list[tuple[float, float]] = [(sx, sz)]
    for rc in cell_path:
        world_pts.append(grid.cell_to_world(rc[0], rc[1]))
    world_pts.append((ex, ez))

    # Avoid starting/ending outside if start or end itself was in 'X'
    if grid.in_bounds(*grid.world_to_cell(sx, sz)) and grid.cell_at_world(sx, sz) == "X":
        world_pts = world_pts[1:]
    if grid.in_bounds(*grid.world_to_cell(ex, ez)) and grid.cell_at_world(ex, ez) == "X":
        world_pts = world_pts[:-1]

    if len(world_pts) < 2:
        return []

    simplified = _collapse_short_hops(grid, _string_pull(grid, world_pts))
    segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for a, b in zip(simplified, simplified[1:]):
        segments.extend(_subdivide_segment(a, b, eff_max))
    return segments


class DistrictPlanner:
    """Analyzes live BuildableMap telemetry to lay out ops, guest hub, enclosures & monorail."""

    def __init__(
        self,
        enclosure_radius_m: float = 42.0,
        max_enclosures: int = 8,
    ) -> None:
        self.enclosure_radius_m = float(enclosure_radius_m)
        self.max_enclosures = max(1, int(max_enclosures))

    def _analyze_impl(
        self,
        buildable_map: BuildableMap,
        existing_buildings: Sequence[Any] = (),
    ) -> ParkDistricts:
        existing_pts = [pt for b in existing_buildings if (pt := _extract_xz(b)) is not None]

        if not buildable_map.rows:
            ox = float(buildable_map.origin.x) if buildable_map.origin is not None else 0.0
            oz = float(buildable_map.origin.z) if buildable_map.origin is not None else 0.0
            if existing_pts:
                gx = sum(p[0] for p in existing_pts) / len(existing_pts)
                gz = sum(p[1] for p in existing_pts) / len(existing_pts)
            else:
                gx, gz = ox, oz
            return ParkDistricts(
                ops_zone_anchor=Vec2(round(gx - 80.0, 2), round(gz - 80.0, 2)),
                guest_hub_anchor=Vec2(round(gx, 2), round(gz, 2)),
                enclosure_sites=[],
                monorail_ring=[],
            )

        grid = _BuildableGrid(buildable_map)
        dots: list[tuple[int, int, float, float]] = []
        for r in range(grid.num_rows):
            for c in range(len(grid.rows[r])):
                if grid.rows[r][c] == ".":
                    wx, wz = grid.cell_to_world(r, c)
                    dots.append((r, c, wx, wz))

        if not dots:
            ox = float(buildable_map.origin.x) if buildable_map.origin is not None else 0.0
            oz = float(buildable_map.origin.z) if buildable_map.origin is not None else 0.0
            return ParkDistricts(
                ops_zone_anchor=Vec2(round(ox, 2), round(oz, 2)),
                guest_hub_anchor=Vec2(round(ox, 2), round(oz, 2)),
                enclosure_sites=[],
                monorail_ring=[],
            )

        # 1. Guest Hub Anchor: central high-connectivity cell near existing buildings (or centroid)
        if existing_pts:
            ref_x = sum(p[0] for p in existing_pts) / len(existing_pts)
            ref_z = sum(p[1] for p in existing_pts) / len(existing_pts)
        else:
            ref_x = sum(d[2] for d in dots) / len(dots)
            ref_z = sum(d[3] for d in dots) / len(dots)

        hub_cell = max(
            dots,
            key=lambda d: (
                1 if grid.outside_neighbors(d[0], d[1], 1) == 0 else 0,
                grid.dot_neighbors(d[0], d[1], 2),
                grid.dot_neighbors(d[0], d[1], 1),
                -math.hypot(d[2] - ref_x, d[3] - ref_z),
            ),
        )
        guest_hub = Vec2(hub_cell[2], hub_cell[3])

        # 2. Ops Zone Anchor: peripheral/edge buildable cell away from guest hub
        ops_candidates = [
            d for d in dots
            if (d[0], d[1]) != (hub_cell[0], hub_cell[1])
            and all(math.hypot(d[2] - ex, d[3] - ez) >= grid.step * 0.75 for ex, ez in existing_pts)
        ]
        if not ops_candidates:
            ops_candidates = [d for d in dots if (d[0], d[1]) != (hub_cell[0], hub_cell[1])] or dots

        max_n3 = max(grid.dot_neighbors(d[0], d[1], 1) for d in ops_candidates)
        open_ops = [
            d for d in ops_candidates
            if grid.dot_neighbors(d[0], d[1], 1) >= min(4, max_n3)
            and grid.outside_neighbors(d[0], d[1], 1) == 0
        ]
        if not open_ops:
            open_ops = [d for d in ops_candidates if grid.dot_neighbors(d[0], d[1], 1) >= max(2, max_n3 // 2)]
        if not open_ops:
            open_ops = ops_candidates

        ops_cell = max(
            open_ops,
            key=lambda d: (
                math.hypot(d[2] - guest_hub.x, d[3] - guest_hub.z),
                grid.dot_neighbors(d[0], d[1], 1),
            ),
        )
        ops_zone = Vec2(ops_cell[2], ops_cell[3])

        # 3. Clear Enclosure Sites (up to 6-8 sites with organic curve offsets)
        buildable_area = len(dots) * grid.step * grid.step
        max_fit_r = max(14.0, math.sqrt(buildable_area / 10.0) * 0.45)
        site_radius = round(min(self.enclosure_radius_m, max_fit_r, 48.0), 2)
        site_radius = max(site_radius, min(16.0, grid.step * 0.85))

        min_site_sep = max(grid.step * 1.4, site_radius * 2.0 + 10.0)
        min_anchor_sep = max(grid.step, site_radius + 10.0)
        if buildable_area < (min_site_sep ** 2) * 1.5:
            min_site_sep = max(grid.step * 1.2, site_radius * 1.5)
            min_anchor_sep = max(grid.step * 0.8, site_radius * 0.85)

        anchors = [(guest_hub.x, guest_hub.z), (ops_zone.x, ops_zone.z), *existing_pts]
        # Score dots by local openness and absence of nearby 'X'
        scored_dots = sorted(
            dots,
            key=lambda d: (
                grid.outside_neighbors(d[0], d[1], 1),
                -grid.dot_neighbors(d[0], d[1], 2),
                -math.hypot(d[2] - guest_hub.x, d[3] - guest_hub.z),
            ),
        )

        selected: list[tuple[float, float]] = []
        for pass_scale in (1.0, 0.72):
            cur_site_sep = min_site_sep * pass_scale
            cur_anchor_sep = min_anchor_sep * pass_scale
            for _r, _c, wx, wz in scored_dots:
                if len(selected) >= self.max_enclosures:
                    break
                if any(math.hypot(wx - ax, wz - az) < cur_anchor_sep for ax, az in anchors):
                    continue
                if any(math.hypot(wx - sx, wz - sz) < cur_site_sep for sx, sz in selected):
                    continue
                selected.append((wx, wz))
            if selected:
                break

        enclosure_sites: list[EnclosureSite] = []
        n_sides = 8 if site_radius >= 24.0 else 6
        organic_curve = round(max(2.0, min(9.0, site_radius * 0.14)), 2)

        for idx, (cx, cz) in enumerate(selected):
            vertices = self._build_organic_polygon(
                grid=grid,
                cx=cx,
                cz=cz,
                radius_m=site_radius,
                n_sides=n_sides,
                phase=idx * 0.45,
            )
            theme = DEFAULT_BIOME_THEMES[idx % len(DEFAULT_BIOME_THEMES)]
            enclosure_sites.append(
                EnclosureSite(
                    site_id=f"SITE-{idx + 1}",
                    center=Vec2(cx, cz),
                    radius_m=site_radius,
                    vertices=vertices,
                    organic_curve_m=organic_curve,
                    theme=theme,
                )
            )

        # 4. Monorail Ring connecting guest hub & enclosure clusters (>= 40m station spacing)
        monorail_ring = self._build_monorail_ring(grid, buildable_map, guest_hub, enclosure_sites)

        return ParkDistricts(
            ops_zone_anchor=ops_zone,
            guest_hub_anchor=guest_hub,
            enclosure_sites=enclosure_sites,
            monorail_ring=monorail_ring,
        )

    analyze = _DualMethod(_analyze_impl)

    @staticmethod
    def _build_organic_polygon(
        grid: _BuildableGrid,
        cx: float,
        cz: float,
        radius_m: float,
        n_sides: int,
        phase: float,
    ) -> list[tuple[float, float]]:
        vertices: list[tuple[float, float]] = []
        for k in range(n_sides):
            angle = (2.0 * math.pi * k / n_sides) + phase
            r_mod = radius_m * (1.0 + 0.08 * math.sin(2.0 * angle + phase))
            r_mod = min(r_mod, 48.0)
            vx, vz = cx + r_mod * math.cos(angle), cz + r_mod * math.sin(angle)
            # Pull inward if vertex lands on 'X' outside-park cell
            for shrink in (1.0, 0.85, 0.70, 0.55, 0.40):
                tx = cx + (vx - cx) * shrink
                tz = cz + (vz - cz) * shrink
                gr, gc = grid.world_to_cell(tx, tz)
                if not grid.in_bounds(gr, gc) or grid.cell(gr, gc) != "X":
                    vx, vz = tx, tz
                    break
            vertices.append((round(vx, 2), round(vz, 2)))
        return vertices

    @staticmethod
    def _build_monorail_ring(
        grid: _BuildableGrid,
        buildable_map: BuildableMap,
        guest_hub: Vec2,
        sites: list[EnclosureSite],
    ) -> list[tuple[float, float]]:
        if not sites:
            return []

        hub_pt = (guest_hub.x, guest_hub.z)
        ordered_sites = sorted(
            sites,
            key=lambda s: math.atan2(s.center.z - guest_hub.z, s.center.x - guest_hub.x),
        )

        raw_waypoints: list[tuple[float, float]] = [hub_pt]
        for site in ordered_sites:
            dx = guest_hub.x - site.center.x
            dz = guest_hub.z - site.center.z
            d = math.hypot(dx, dz)
            if d > 1e-3:
                offset = min(d * 0.4, site.radius_m + 12.0)
                wx = site.center.x + (dx / d) * offset
                wz = site.center.z + (dz / d) * offset
            else:
                wx, wz = site.center.x, site.center.z
            if grid.cell_at_world(wx, wz) == "X":
                wx, wz = site.center.x, site.center.z
            raw_waypoints.append((round(wx, 2), round(wz, 2)))

        # Filter consecutive waypoints to respect Monorail MinLength >= 40m
        ring: list[tuple[float, float]] = [raw_waypoints[0]]
        for pt in raw_waypoints[1:]:
            if math.hypot(pt[0] - ring[-1][0], pt[1] - ring[-1][1]) >= 42.0:
                ring.append(pt)

        while len(ring) > 1 and math.hypot(ring[0][0] - ring[-1][0], ring[0][1] - ring[-1][1]) < 42.0:
            ring.pop()

        if len(ring) < 2:
            return []

        # Insert intermediate stations if any loop leg exceeds Monorail MaxLength (120m)
        expanded: list[tuple[float, float]] = []
        n = len(ring)
        for i in range(n):
            a = ring[i]
            b = ring[(i + 1) % n]
            expanded.append(a)
            leg_len = math.hypot(b[0] - a[0], b[1] - a[1])
            if leg_len > 110.0:
                segs = route_network_segments(a, b, max_segment_len=100.0, buildable_map=buildable_map)
                for seg in segs[:-1]:
                    mid = seg[1]
                    if (
                        grid.cell_at_world(mid[0], mid[1]) != "X"
                        and math.hypot(mid[0] - expanded[-1][0], mid[1] - expanded[-1][1]) >= 42.0
                        and math.hypot(b[0] - mid[0], b[1] - mid[1]) >= 42.0
                    ):
                        expanded.append(mid)

        return expanded if len(expanded) >= 2 else []
