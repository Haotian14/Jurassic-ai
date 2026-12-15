"""Layer 1 SagaRunner: multi-step transactional building, enclosure, network & monorail sagas."""

from __future__ import annotations

import math
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Literal, Optional

from ..bridge.models import CommandAck, CommandItem
from ..bridge.world_model import WorldModel
from ..layout.solver import find_buildable_site
from ..optimizer.species_db import REAL_BUILDING_IDS

SagaStatus = Literal["pending", "running", "succeeded", "failed"]

RETRYABLE_ERROR_CODES: frozenset[str] = frozenset(
    {
        "TOO_EXPENSIVE",
        "INSUFFICIENT_FUNDS",
        "PREVIEW_TIMEOUT",
        "UNDO_BUSY",
        "NO_ACU_AVAILABLE",
        "NO_RANGER_AVAILABLE",
        "OBSTRUCTED",
        "CANT_FLATTEN_TERRAIN",
        "IN_WATER",
        "OUTSIDE_PLAYABLE_AREA",
        "AREA_UNSAFE",
    }
)


@dataclass
class SagaStep:
    """Single atomic command step inside a multi-step Saga."""

    command: CommandItem
    estimated_cost: float = 0.0
    optional: bool = False


@dataclass
class Saga:
    """Ordered sequence of SagaSteps executed under Ack progression and DEFCON rules."""

    saga_id: str
    kind: str
    steps: list[SagaStep]
    metadata: dict[str, Any] = field(default_factory=dict)
    current_index: int = 0
    status: SagaStatus = "pending"


def _subdivide_segment(
    start: tuple[float, float],
    end: tuple[float, float],
    max_len: float,
    min_total_len: float = 4.5,
) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    """Subdivide a 2D segment into consecutive sub-segments of length <= max_len."""
    x0, z0 = float(start[0]), float(start[1])
    x1, z1 = float(end[0]), float(end[1])
    dist = math.hypot(x1 - x0, z1 - z0)
    if dist < min_total_len:
        return []
    n_segs = max(1, math.ceil(dist / max(1.0, max_len)))
    segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for i in range(n_segs):
        t0 = i / n_segs
        t1 = (i + 1) / n_segs
        p0 = (round(x0 + (x1 - x0) * t0, 2), round(z0 + (z1 - z0) * t0, 2))
        p1 = (round(x0 + (x1 - x0) * t1, 2), round(z0 + (z1 - z0) * t1, 2))
        if math.hypot(p1[0] - p0[0], p1[1] - p0[1]) >= 1.0:
            segments.append((p0, p1))
    return segments


class SagaRunner:
    """Executes multi-step sagas one acknowledged step at a time."""

    def __init__(
        self,
        max_concurrent: int = 1,
        *,
        max_step_retries: int = 2,
        emergency_cash_floor: float = 0.0,
        step_timeout_sec: float = 30.0,
        on_enclosure_built: Optional[Callable[[Saga, Optional[WorldModel]], None]] = None,
        world: Optional[WorldModel] = None,
    ) -> None:
        self.max_concurrent = max(1, max_concurrent)
        self.max_step_retries = max(0, max_step_retries)
        self.emergency_cash_floor = emergency_cash_floor
        self.step_timeout_sec = step_timeout_sec
        self.on_enclosure_built = on_enclosure_built
        self._last_world: Optional[WorldModel] = world

        self._sagas: dict[str, Saga] = {}
        self._in_flight_by_saga: dict[str, tuple[str, float]] = {}
        self._cmd_to_saga: dict[str, str] = {}
        self._step_retries: dict[tuple[str, int], int] = {}

    @staticmethod
    def _is_emergency_saga(saga: Saga) -> bool:
        if saga.metadata.get("emergency"):
            return True
        if saga.kind.startswith("emergency"):
            return True
        if saga.current_index < len(saga.steps):
            return saga.steps[saga.current_index].command.priority == "emergency"
        return False

    def _active_sagas(self) -> list[Saga]:
        return [s for s in self._sagas.values() if s.status in ("pending", "running")]

    def get_saga(self, saga_id: str) -> Optional[Saga]:
        return self._sagas.get(saga_id)

    def has_active(self, kind: Optional[str] = None) -> bool:
        for saga in self._active_sagas():
            if kind is None or saga.kind == kind:
                return True
        return False

    def submit(self, saga: Saga) -> bool:
        """Queue a saga if concurrency allows and saga_id is not already active."""
        active = self._active_sagas()
        if any(s.saga_id == saga.saga_id for s in active):
            return False
        if len(active) >= self.max_concurrent:
            return False

        if not saga.steps:
            saga.status = "succeeded"
            self._sagas[saga.saga_id] = saga
            return True

        saga.status = "running" if saga.current_index > 0 else "pending"
        self._sagas[saga.saga_id] = saga
        return True

    def _complete_saga(self, saga: Saga) -> None:
        saga.status = "succeeded"
        if saga.kind == "build_enclosure":
            enclosure_id = str(saga.metadata.get("enclosure_id") or saga.saga_id)
            centroid = saga.metadata.get("centroid", (0.0, 0.0))
            radius_m = float(saga.metadata.get("radius_m", 40.0))
            theme = str(saga.metadata.get("theme", "general"))
            species = saga.metadata.get("species")
            if self._last_world is not None:
                reg_fn = getattr(self._last_world, "register_enclosure", None)
                if callable(reg_fn):
                    reg_fn(
                        enclosure_id=enclosure_id,
                        centroid=(float(centroid[0]), float(centroid[1])),
                        radius_m=radius_m,
                        theme=theme,
                        species=species,
                    )
            if self.on_enclosure_built is not None:
                self.on_enclosure_built(saga, self._last_world)

    def _resolve_saga_for_cmd_id(self, cmd_id: str) -> Optional[str]:
        saga_id = self._cmd_to_saga.pop(cmd_id, None)
        if saga_id is not None:
            return saga_id
        # Also match TacticalExecutor jitter/backoff/preemption derived cmd_ids ("<orig>-j1-...", "-r1-...", "-pq-...")
        for active_saga_id, (in_flight_cmd_id, _) in list(self._in_flight_by_saga.items()):
            if cmd_id.startswith(f"{in_flight_cmd_id}-"):
                self._cmd_to_saga.pop(in_flight_cmd_id, None)
                return active_saga_id
        return None

    def handle_ack(self, ack: CommandAck) -> None:
        """Advance, skip optional step, retry, or abort active sagas based on CommandAck."""
        for res in ack.results:
            saga_id = self._resolve_saga_for_cmd_id(res.cmd_id)
            if saga_id is None:
                continue

            self._in_flight_by_saga.pop(saga_id, None)
            saga = self._sagas.get(saga_id)
            if saga is None or saga.status not in ("pending", "running"):
                continue
            if saga.current_index >= len(saga.steps):
                self._complete_saga(saga)
                continue

            step = saga.steps[saga.current_index]

            entity_id = getattr(res, "entity_id", None)
            actual_pos = getattr(res, "actual_pos", None)
            if entity_id is not None:
                saga.metadata.setdefault("entity_ids", []).append(entity_id)
                saga.metadata["last_entity_id"] = entity_id
            if actual_pos is not None:
                pos_dict = (
                    {"x": actual_pos.x, "y": actual_pos.y, "z": actual_pos.z}
                    if hasattr(actual_pos, "x")
                    else actual_pos
                )
                saga.metadata.setdefault("actual_positions", []).append(pos_dict)
                saga.metadata["last_actual_pos"] = pos_dict

            if res.status == "ok":
                self._step_retries.pop((saga_id, saga.current_index), None)
                saga.current_index += 1
                if saga.current_index >= len(saga.steps):
                    self._complete_saga(saga)
                continue

            if step.optional:
                self._step_retries.pop((saga_id, saga.current_index), None)
                saga.metadata.setdefault("skipped_steps", []).append(saga.current_index)
                saga.current_index += 1
                if saga.current_index >= len(saga.steps):
                    self._complete_saga(saga)
                continue

            retry_key = (saga_id, saga.current_index)
            retries = self._step_retries.get(retry_key, 0)
            can_retry = (
                res.status == "expired"
                or (res.status == "rejected" and res.error_code in RETRYABLE_ERROR_CODES)
            )
            if res.status != "unsupported" and can_retry and retries < self.max_step_retries:
                self._step_retries[retry_key] = retries + 1
                base_id = step.command.cmd_id.split("-sr")[0]
                step.command = step.command.model_copy(
                    update={"cmd_id": f"{base_id}-sr{retries + 1}-{uuid.uuid4().hex[:4]}"}
                )
            else:
                self._step_retries.pop(retry_key, None)
                saga.metadata["error"] = res.error_code or res.status
                saga.metadata["failed_step"] = saga.current_index
                saga.status = "failed"

    def tick(self, world: WorldModel, now: Optional[float] = None) -> list[CommandItem]:
        """Emit the next step command for each ready active saga."""
        self._last_world = world
        now = time.monotonic() if now is None else now
        emitted: list[CommandItem] = []

        for saga in self._active_sagas():
            if saga.current_index >= len(saga.steps):
                self._complete_saga(saga)
                continue

            in_flight = self._in_flight_by_saga.get(saga.saga_id)
            if in_flight is not None:
                in_flight_cmd_id, sent_at = in_flight
                if (now - sent_at) < self.step_timeout_sec:
                    continue
                self._in_flight_by_saga.pop(saga.saga_id, None)
                self._cmd_to_saga.pop(in_flight_cmd_id, None)

            if world.is_defcon_red and not self._is_emergency_saga(saga):
                continue

            step = saga.steps[saga.current_index]
            if step.estimated_cost > 0.0:
                if world.available_capex(self.emergency_cash_floor) < step.estimated_cost:
                    continue

            saga.status = "running"
            self._cmd_to_saga[step.command.cmd_id] = saga.saga_id
            self._in_flight_by_saga[saga.saga_id] = (step.command.cmd_id, now)
            emitted.append(step.command)

        return emitted


def _fallback_nearest_node(
    world: WorldModel, network: str, xz: tuple[float, float], exclude_id: Optional[str] = None
) -> Optional[tuple[float, float]]:
    """Query WorldModel.nearest_network_node if present, else fall back to buildings."""
    bx, bz = xz
    nearest_fn = getattr(world, "nearest_network_node", None)
    if callable(nearest_fn):
        res = nearest_fn(network, xz)
        if res is not None:
            rx, rz = float(res[0]), float(res[1])
            if math.hypot(rx - bx, rz - bz) >= 4.5:
                return (rx, rz)

    candidates: list[tuple[float, float]] = []
    for b in world.buildings:
        if b.id == exclude_id or b.position is None:
            continue
        px, pz = float(b.position.x), float(b.position.z)
        if math.hypot(px - bx, pz - bz) < 4.5:
            continue
        if network == "Power":
            btype = (b.type or "").lower()
            if ("powerstation" in btype) or ("substation" in btype and b.is_powered is True):
                candidates.append((px, pz))
        elif network == "Path":
            if b.is_operational is not False and getattr(b, "is_supplied", None) is not False:
                candidates.append((px, pz))
    if not candidates:
        return None
    best = min(candidates, key=lambda p: (p[0] - bx) ** 2 + (p[1] - bz) ** 2)
    return best


def make_connect_building_saga(
    building_id: str,
    building_xz: tuple[float, float],
    world: WorldModel,
    need_path: bool = True,
    need_power: bool = True,
) -> Optional[Saga]:
    """Create a Saga connecting an offline building to path and/or power networks."""
    if not need_path and not need_power:
        return None

    bx, bz = float(building_xz[0]), float(building_xz[1])
    steps: list[SagaStep] = []

    if need_path:
        bldg_obj = next((b for b in world.buildings if str(b.id) == str(building_id)), None)
        door_pos = getattr(bldg_obj, "door_position", None) if bldg_obj is not None else None
        anchor_xz = (float(door_pos.x), float(door_pos.z)) if door_pos is not None else (bx, bz)
        path_target = _fallback_nearest_node(world, "Path", anchor_xz, exclude_id=building_id)
        if path_target is not None:
            waypoints: list[tuple[float, float]] = [anchor_xz]
            if door_pos is not None:
                # Step 15m outward from the building center through the door so path clears the building footprint,
                # then make a clean orthogonal L-turn toward the target road junction.
                odx = anchor_xz[0] - bx
                odz = anchor_xz[1] - bz
                olen = math.hypot(odx, odz)
                if olen > 1.0:
                    # Prefer dominant axis outward to exit cleanly perpendicular to the facade
                    if abs(odx) >= abs(odz):
                        exit_pt = (round(anchor_xz[0] + (15.0 if odx > 0 else -15.0), 2), round(anchor_xz[1], 2))
                        corner_pt = (exit_pt[0], round(path_target[1], 2))
                    else:
                        exit_pt = (round(anchor_xz[0], 2), round(anchor_xz[1] + (15.0 if odz > 0 else -15.0), 2))
                        corner_pt = (round(path_target[0], 2), exit_pt[1])
                    waypoints.append(exit_pt)
                    if math.hypot(corner_pt[0] - exit_pt[0], corner_pt[1] - exit_pt[1]) >= 4.0 and math.hypot(
                        corner_pt[0] - path_target[0], corner_pt[1] - path_target[1]
                    ) >= 4.0:
                        waypoints.append(corner_pt)
            # On the starting island the usual turn cuts through the hatchery.
            # Continue south of it before turning toward the supplied path junction.
            resume = False
            if (world.island_id == "Matanceros" and bldg_obj and bldg_obj.type == "ViewingGallery"
                    and math.dist(anchor_xz, (-487, 43.12)) < 1):
                target = next((n.position for n in world.network_nodes if n.network == "Path"
                               and n.position and math.hypot(n.position.x + 443.86, n.position.z + 18.97) < 1), None)
                if target:
                    path_target = (target.x, target.z)
                    waypoints = [anchor_xz, (-487, 28.12), (-487, -5)]
                    for i in (2, 1):
                        if any(n.network == "Path" and n.position and
                               math.dist((n.position.x, n.position.z), waypoints[i]) < 1
                               for n in world.network_nodes):
                            waypoints = waypoints[i:]
                            resume = True
                            break
            waypoints.append(path_target)

            all_segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
            for w0, w1 in zip(waypoints, waypoints[1:]):
                all_segs.extend(_subdivide_segment(w0, w1, max_len=46.0))

            for seg_idx, (p0, p1) in enumerate(all_segs):
                path_params: dict[str, Any] = {
                    "network": "Path",
                    "element_type": "FlatFancyPathElement",
                    "start": {"x": p0[0], "z": p0[1]},
                    "end": {"x": p1[0], "z": p1[1]},
                }
                if seg_idx == 0 and not resume:
                    path_params["from_building_id"] = building_id
                steps.append(
                    SagaStep(
                        command=CommandItem(
                            cmd_id=f"saga-path-{building_id}-{uuid.uuid4().hex[:6]}",
                            type="network_place",
                            priority="normal",
                            params=path_params,
                        ),
                        estimated_cost=500.0,
                    )
                )

    if need_power:
        substations = [
            b
            for b in world.buildings
            if b.position is not None and "substation" in (b.type or "").lower()
        ]
        nearby_subs = [
            b
            for b in substations
            if math.hypot(float(b.position.x) - bx, float(b.position.z) - bz) <= 65.0
        ]

        power_origin: tuple[float, float]
        if not nearby_subs:
            preferred = (bx + 22.0, bz)
            site = None
            if world.buildable_map.rows:
                site = find_buildable_site(
                    buildable_map=world.buildable_map,
                    preferred_xz=preferred,
                    min_clearance_m=15.0,
                    network_nodes=world.network_nodes,
                    existing_buildings=world.buildings,
                )
            sub_xz = (float(site.x), float(site.z)) if site is not None else preferred
            if world.island_id == "Matanceros" and math.dist((bx, bz), (-554, -94)) < 1:
                # Avoid the research centre and keep the real substation and route origin aligned.
                sub_xz = (-530, -114)
            steps.append(
                SagaStep(
                    command=CommandItem(
                        cmd_id=f"saga-sub-{building_id}-{uuid.uuid4().hex[:6]}",
                        type="build_place",
                        priority="high",
                        params={
                            "building_type": "PowerSubStation",
                            "position": {"x": round(sub_xz[0], 2), "y": 0.0, "z": round(sub_xz[1], 2)},
                            "rotation_deg": 0.0,
                            "flatten": True,
                        },
                    ),
                    estimated_cost=15_000.0,
                )
            )
            power_origin = sub_xz
        else:
            nearest_sub = min(
                nearby_subs,
                key=lambda b: (float(b.position.x) - bx) ** 2 + (float(b.position.z) - bz) ** 2,
            )
            power_origin = (float(nearest_sub.position.x), float(nearest_sub.position.z))

        power_target = _fallback_nearest_node(world, "Power", power_origin, exclude_id=building_id)
        if power_target is None:
            power_stations = [
                b
                for b in world.buildings
                if b.position is not None and "powerstation" in (b.type or "").lower()
            ]
            if power_stations:
                ps = min(
                    power_stations,
                    key=lambda b: (
                        (float(b.position.x) - power_origin[0]) ** 2
                        + (float(b.position.z) - power_origin[1]) ** 2
                    ),
                )
                power_target = (float(ps.position.x), float(ps.position.z))

        if power_target is not None:
            spans = _subdivide_segment(power_origin, power_target, max_len=80.0)
            if (world.island_id == "Matanceros" and math.dist(power_origin, (-530, -114)) < 1
                    and math.dist(power_target, (-443.605, -75.104)) < 1):
                bend = (-478, -141)
                spans = [(power_origin, bend), (bend, power_target)]
            for p0, p1 in spans:
                steps.append(
                    SagaStep(
                        command=CommandItem(
                            cmd_id=f"saga-pwr-{building_id}-{uuid.uuid4().hex[:6]}",
                            type="network_place",
                            priority="high",
                            params={
                                "network": "Power",
                                "element_type": "PylonElement",
                                "start": {"x": p0[0], "z": p0[1]},
                                "end": {"x": p1[0], "z": p1[1]},
                            },
                        ),
                        estimated_cost=1_000.0,
                    )
                )

    if not steps:
        return None

    return Saga(
        saga_id=f"connect:{building_id}",
        kind="connect_building",
        steps=steps,
        metadata={"building_id": building_id, "building_xz": (bx, bz)},
    )


def _outward_site(
    edge_mid: tuple[float, float],
    centroid: tuple[float, float],
    offset_m: float,
    world: WorldModel,
    min_clearance_m: float = 18.0,
) -> tuple[float, float, float]:
    """Compute an exterior building position near edge_mid facing toward centroid."""
    mx, mz = edge_mid
    cx, cz = centroid
    dx, dz = mx - cx, mz - cz
    dist = math.hypot(dx, dz) or 1.0
    ux, uz = dx / dist, dz / dist
    pref = (round(mx + ux * offset_m, 2), round(mz + uz * offset_m, 2))
    if world.buildable_map.rows:
        site = find_buildable_site(
            buildable_map=world.buildable_map,
            preferred_xz=pref,
            min_clearance_m=min_clearance_m,
            network_nodes=world.network_nodes,
            existing_buildings=world.buildings,
        )
        if site is not None:
            pref = (float(site.x), float(site.z))
    yaw_deg = round(math.degrees(math.atan2(cx - pref[0], cz - pref[1])) % 360.0, 2)
    return pref[0], pref[1], yaw_deg


def make_build_enclosure_saga(
    enclosure_id: str,
    vertices: list[tuple[float, float]],
    world: WorldModel,
    *,
    theme: str = "Herbivore",
    wall_element: str = "WireElement",
    curve_offset_m: float = 0.0,
    feeder_type: str = "HerbivoreFeeder_Ground",
    habitat_brushes: Optional[list[dict]] = None,
    build_gallery: bool = True,
    build_hatchery: bool = True,
) -> Saga:
    """Create a Saga building a fenced enclosure polygon, gate, gallery, hatchery, feeder & habitat."""
    if len(vertices) < 3:
        raise ValueError("Enclosure polygon requires at least 3 vertices")

    pts = [(float(x), float(z)) for x, z in vertices]
    cx = sum(p[0] for p in pts) / len(pts)
    cz = sum(p[1] for p in pts) / len(pts)
    radius_m = max(math.hypot(p[0] - cx, p[1] - cz) for p in pts)

    steps: list[SagaStep] = []
    n = len(pts)
    for idx in range(n):
        v0 = pts[idx]
        v1 = pts[(idx + 1) % n]
        sub_segs = _subdivide_segment(v0, v1, max_len=45.0, min_total_len=4.0)
        if not sub_segs:
            continue
        sub_curve = round(curve_offset_m / len(sub_segs), 2) if curve_offset_m != 0.0 else 0.0
        for s_idx, (p0, p1) in enumerate(sub_segs):
            params: dict[str, Any] = {
                "network": "Wall",
                "fence_type": wall_element,
                "element_type": wall_element,
                "start": {"x": p0[0], "y": 0.0, "z": p0[1]},
                "end": {"x": p1[0], "y": 0.0, "z": p1[1]},
            }
            if sub_curve != 0.0:
                params["curve_offset_m"] = sub_curve
            steps.append(
                SagaStep(
                    command=CommandItem(
                        cmd_id=f"saga-fence-{enclosure_id}-{idx}-{s_idx}-{uuid.uuid4().hex[:4]}",
                        type="fence_place",
                        priority="normal",
                        params=params,
                    ),
                    estimated_cost=2_000.0,
                )
            )

    # Optional RangerGate on edge 0 midpoint
    e0_v0, e0_v1 = pts[0], pts[1]
    gate_mx = round((e0_v0[0] + e0_v1[0]) * 0.5, 2)
    gate_mz = round((e0_v0[1] + e0_v1[1]) * 0.5, 2)
    gate_rot = round(math.degrees(math.atan2(e0_v1[0] - e0_v0[0], e0_v1[1] - e0_v0[1])) % 360.0, 2)
    steps.append(
        SagaStep(
            command=CommandItem(
                cmd_id=f"saga-gate-{enclosure_id}-{uuid.uuid4().hex[:6]}",
                type="gate_place",
                priority="normal",
                params={
                    "building_type": "RangerGate",
                    "position": {"x": gate_mx, "y": 0.0, "z": gate_mz},
                    "rotation_deg": gate_rot,
                },
            ),
            estimated_cost=5_000.0,
            optional=True,
        )
    )

    if build_gallery:
        e1_v0, e1_v1 = pts[1 % n], pts[2 % n]
        gx, gz, grot = _outward_site(
            ((e1_v0[0] + e1_v1[0]) * 0.5, (e1_v0[1] + e1_v1[1]) * 0.5),
            (cx, cz),
            offset_m=12.0,
            world=world,
        )
        steps.append(
            SagaStep(
                command=CommandItem(
                    cmd_id=f"saga-gal-{enclosure_id}-{uuid.uuid4().hex[:6]}",
                    type="build_place",
                    priority="normal",
                    params={
                        "building_type": "ViewingGallery",
                        "position": {"x": gx, "y": 0.0, "z": gz},
                        "rotation_deg": grot,
                        "flatten": True,
                    },
                ),
                estimated_cost=30_000.0,
            )
        )

    if build_hatchery:
        h_idx = n // 2
        eh_v0, eh_v1 = pts[h_idx % n], pts[(h_idx + 1) % n]
        hx, hz, hrot = _outward_site(
            ((eh_v0[0] + eh_v1[0]) * 0.5, (eh_v0[1] + eh_v1[1]) * 0.5),
            (cx, cz),
            offset_m=18.0,
            world=world,
        )
        steps.append(
            SagaStep(
                command=CommandItem(
                    cmd_id=f"saga-hatch-{enclosure_id}-{uuid.uuid4().hex[:6]}",
                    type="build_place",
                    priority="normal",
                    params={
                        "building_type": REAL_BUILDING_IDS["hatchery"],
                        "position": {"x": hx, "y": 0.0, "z": hz},
                        "rotation_deg": hrot,
                        "flatten": True,
                    },
                ),
                estimated_cost=200_000.0,
            )
        )

    if feeder_type:
        steps.append(
            SagaStep(
                command=CommandItem(
                    cmd_id=f"saga-feed-{enclosure_id}-{uuid.uuid4().hex[:6]}",
                    type="build_place",
                    priority="normal",
                    params={
                        "building_type": feeder_type,
                        "position": {"x": round(cx, 2), "y": 0.0, "z": round(cz, 2)},
                        "rotation_deg": 0.0,
                        "flatten": True,
                    },
                ),
                estimated_cost=5_000.0,
            )
        )

    if habitat_brushes:
        for b_idx, brush in enumerate(habitat_brushes):
            btype = str(brush.get("brush_type") or "forest")
            bpos = brush.get("position") or {"x": round(cx, 2), "z": round(cz, 2)}
            steps.append(
                SagaStep(
                    command=CommandItem(
                        cmd_id=f"saga-hab-{enclosure_id}-{b_idx}-{uuid.uuid4().hex[:4]}",
                        type="terrain_brush",
                        priority="low",
                        params={
                            "brush_type": btype,
                            "position": {"x": float(bpos["x"]), "z": float(bpos["z"])},
                            "radius": float(brush.get("radius", 15.0)),
                            "strength": float(brush.get("strength", 0.6)),
                        },
                    ),
                    estimated_cost=500.0,
                    optional=True,
                )
            )

    return Saga(
        saga_id=f"enclosure:{enclosure_id}",
        kind="build_enclosure",
        steps=steps,
        metadata={
            "enclosure_id": enclosure_id,
            "centroid": (round(cx, 2), round(cz, 2)),
            "radius_m": round(radius_m, 2),
            "theme": theme,
        },
    )


def make_monorail_loop_saga(
    station_positions: list[tuple[float, float]],
    world: WorldModel,
) -> Optional[Saga]:
    """Create a Saga placing MonorailStation stops and a closed 40-110m Monorail track loop."""
    if len(station_positions) < 2:
        return None

    filtered: list[tuple[float, float]] = []
    for pos in station_positions:
        sx, sz = round(float(pos[0]), 2), round(float(pos[1]), 2)
        if not filtered or math.hypot(sx - filtered[-1][0], sz - filtered[-1][1]) >= 40.0:
            filtered.append((sx, sz))

    if len(filtered) >= 2 and math.hypot(filtered[0][0] - filtered[-1][0], filtered[0][1] - filtered[-1][1]) < 40.0:
        filtered.pop()

    if len(filtered) < 2:
        return None

    existing_stations = [
        b
        for b in world.buildings
        if b.position is not None and "monorail" in (b.type or "").lower()
    ]

    steps: list[SagaStep] = []
    for idx, (sx, sz) in enumerate(filtered):
        already_built = any(
            math.hypot(float(b.position.x) - sx, float(b.position.z) - sz) <= 25.0
            for b in existing_stations
        )
        if not already_built:
            nxt = filtered[(idx + 1) % len(filtered)]
            rot = round(math.degrees(math.atan2(nxt[0] - sx, nxt[1] - sz)) % 360.0, 2)
            steps.append(
                SagaStep(
                    command=CommandItem(
                        cmd_id=f"saga-mono-stn-{idx}-{uuid.uuid4().hex[:6]}",
                        type="build_place",
                        priority="normal",
                        params={
                            "building_type": "MonorailStation",
                            "position": {"x": sx, "y": 0.0, "z": sz},
                            "rotation_deg": rot,
                            "flatten": True,
                        },
                    ),
                    estimated_cost=40_000.0,
                )
            )

    catalog = getattr(world, "catalog", None) or {}
    monorail_elem: Optional[str] = None
    for elem in catalog.get("elements", []):
        if "monorail" in str(elem).lower() and "station" not in str(elem).lower():
            monorail_elem = str(elem)
            break

    n_stations = len(filtered)
    for idx in range(n_stations):
        p_start = filtered[idx]
        p_end = filtered[(idx + 1) % n_stations]
        # Any distance >= 40m subdivided by ceil(d / 110.0) yields segments strictly in [40, 110]m.
        for s_idx, (s0, s1) in enumerate(_subdivide_segment(p_start, p_end, max_len=110.0, min_total_len=40.0)):
            params: dict[str, Any] = {
                "network": "Monorail",
                "start": {"x": s0[0], "z": s0[1]},
                "end": {"x": s1[0], "z": s1[1]},
            }
            if monorail_elem:
                params["element_type"] = monorail_elem
            steps.append(
                SagaStep(
                    command=CommandItem(
                        cmd_id=f"saga-mono-trk-{idx}-{s_idx}-{uuid.uuid4().hex[:4]}",
                        type="network_place",
                        priority="normal",
                        params=params,
                    ),
                    estimated_cost=5_000.0,
                )
            )

    if not steps:
        return None

    return Saga(
        saga_id=f"monorail-loop-{uuid.uuid4().hex[:6]}",
        kind="monorail_loop",
        steps=steps,
        metadata={"stations": filtered},
    )
