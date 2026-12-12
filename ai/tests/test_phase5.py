"""Comprehensive Phase 5 unit tests: Protocol, Spiral Jitter, BuildableMap Solver, StrategicOptimizer, CLI."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from ai.bridge.commands import CommandDispatcher
from ai.bridge.models import (
    BuildingState,
    CommandAck,
    CommandBatch,
    CommandItem,
    CommandResult,
    DeltaFrame,
    FastFrame,
    MacroFrame,
    MapChunk,
    Vec3,
)
from ai.bridge.world_model import BuildableMap, WorldModel
from ai.layout.solver import Vec2, find_buildable_site
from ai.main import build_arg_parser, parse_xz
from ai.strategic.optimizer import (
    ESSENTIAL_OPS_BUILDINGS,
    StrategicOptimizer,
)
from ai.tactical.executor import (
    SPATIAL_RETRY_ERRORS,
    SPIRAL_JITTER_CANDIDATES,
    TacticalExecutor,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _make_world_with_map(
    cash: float = 1_500_000.0,
    storm_warning: bool = False,
    buildings: list[dict] | None = None,
    actual_output: float = 60.0,
    desired_usage: float = 40.0,
    outage_ids: list[str] | None = None,
    ratings: dict | None = None,
    rows: list[str] | None = None,
) -> WorldModel:
    wm = WorldModel()
    wm.apply_fast(
        FastFrame.model_validate(
            {
                "schema_version": "0.2.0",
                "seq": 10,
                "timestamp_ms": 110000,
                "game_time_sec": 10.0,
                "island_id": "Matanceros",
                "park": {"cash": cash, "shelters_open": False},
                "weather": {
                    "state": "storm" if storm_warning else "clear",
                    "storm_warning": storm_warning,
                    "active_storm_count": 1 if storm_warning else 0,
                },
                "dinosaurs": [],
            }
        ),
        now=10.0,
    )
    wm.apply_delta(
        DeltaFrame.model_validate(
            {
                "schema_version": "0.2.0",
                "seq": 5,
                "buildings": buildings if buildings is not None else [],
                "broken_fences": [],
            }
        ),
        now=10.0,
    )
    default_ratings = {
        "island_stars": 3.0,
        "dinosaur_stars": 3.0,
        "visitor_stars": 3.0,
        "food": 0.9,
        "drink": 0.9,
        "fun": 0.9,
        "shopping": 0.9,
        "toilet": 0.9,
        "safety": 0.9,
    }
    if ratings:
        default_ratings.update(ratings)
    wm.apply_macro(
        MacroFrame.model_validate(
            {
                "schema_version": "0.2.0",
                "seq": 2,
                "ratings": default_ratings,
                "power": {
                    "actual_output": actual_output,
                    "desired_usage": desired_usage,
                    "outage_building_ids": outage_ids or [],
                },
            }
        ),
        now=10.0,
    )
    grid_rows = rows if rows is not None else [
        "XXXXXX",
        "X....X",
        "X....X",
        "X....X",
        "X....X",
        "XXXXXX",
    ]
    wm.apply_map_chunk(
        MapChunk.model_validate(
            {
                "schema_version": "0.2.0",
                "map_id": "m-1",
                "island_id": "Matanceros",
                "origin": {"x": 0.0, "y": 0.0, "z": 0.0},
                "size": {"x": 120.0, "y": 0.0, "z": 120.0},
                "step_m": 20.0,
                "cols": len(grid_rows[0]),
                "rows": len(grid_rows),
                "chunk_index": 0,
                "total_chunks": 1,
                "row_start": 0,
                "row_data": grid_rows,
            }
        )
    )
    return wm


def _all_ops_buildings() -> list[dict]:
    return [
        {
            "id": f"ops-{i}",
            "type": btype,
            "is_powered": True,
            "position": {"x": -40.0 + i * 5.0, "y": 0.0, "z": -40.0},
        }
        for i, btype in enumerate(ESSENTIAL_OPS_BUILDINGS)
    ]


class TestProtocolPhase5(unittest.TestCase):
    def test_command_schema_and_models_support_phase5_commands(self) -> None:
        cmd_schema = json.loads(
            (REPO_ROOT / "protocol" / "command.schema.json").read_text(encoding="utf-8")
        )
        enum_types = set(cmd_schema["$defs"]["command_item"]["properties"]["type"]["enum"])
        self.assertIn("network_place", enum_types)
        self.assertIn("terrain_brush", enum_types)
        self.assertIn("build_place", enum_types)
        self.assertIn("fence_place", enum_types)

        items = [
            CommandItem(
                cmd_id="b-1",
                type="build_place",
                priority="normal",
                params={
                    "building_type": "PowerStationSmall",
                    "position": {"x": 10.0, "y": 0.0, "z": 20.0},
                    "rotation_deg": 45.0,
                    "flatten": True,
                },
            ),
            CommandItem(
                cmd_id="n-1",
                type="network_place",
                priority="normal",
                params={
                    "network": "Path",
                    "element_type": "WidePath",
                    "start": {"x": 0.0, "z": 0.0},
                    "end": {"x": 30.0, "z": 0.0},
                },
            ),
            CommandItem(
                cmd_id="t-1",
                type="terrain_brush",
                priority="low",
                params={
                    "brush_type": "flatten",
                    "position": {"x": 15.0, "z": 25.0},
                    "radius": 12.0,
                    "strength": 0.8,
                },
            ),
        ]
        batch = CommandBatch(batch_id="batch-p5", issued_at_ms=1000, commands=items)
        self.assertEqual(len(batch.commands), 3)


class TestTacticalExecutorSpiralJitter(unittest.TestCase):
    def test_12_candidate_spiral_jitter_exhausts_on_spatial_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            dispatcher = CommandDispatcher(Path(tmpdir) / "command.json")
            executor = TacticalExecutor(dispatcher=dispatcher, jitter_delay_sec=0.5)

            base_item = CommandItem(
                cmd_id="build-1",
                type="build_place",
                priority="normal",
                params={
                    "building_type": "PowerStationSmall",
                    "position": {"x": 100.0, "y": 0.0, "z": 200.0},
                    "rotation_deg": 10.0,
                    "flatten": True,
                },
            )
            self.assertTrue(executor.enqueue(base_item, now=0.0))

            spatial_errors = sorted(SPATIAL_RETRY_ERRORS)
            seen_coords: list[tuple[float, float, float]] = []
            t = 0.0

            # Initial attempt + 12 jitter retries = 13 total dispatches
            for attempt in range(len(SPIRAL_JITTER_CANDIDATES) + 1):
                batch = executor.tick(now=t)
                self.assertIsNotNone(batch, f"Expected batch on attempt {attempt}")
                cmd = batch.commands[0]
                pos = cmd.params["position"]
                rot = cmd.params["rotation_deg"]
                seen_coords.append((pos["x"], pos["z"], rot))

                err_code = spatial_errors[attempt % len(spatial_errors)]
                executor.handle_ack(
                    CommandAck(
                        batch_id=batch.batch_id,
                        processed_at_ms=int(t * 1000),
                        results=[
                            CommandResult(
                                cmd_id=cmd.cmd_id,
                                status="rejected",
                                error_code=err_code,
                            )
                        ],
                    ),
                    now=t,
                )
                t += 0.6

            # After 12 jitter attempts fail, queue must be empty (exhausted)
            self.assertIsNone(executor.tick(now=t + 10.0))
            self.assertEqual(executor.jitter_retry_count, 12)
            self.assertEqual(executor.jitter_exhausted_count, 1)
            self.assertEqual(seen_coords[0], (100.0, 200.0, 10.0))

            # Verify every single jitter candidate offset relative to base (100, 200, 10)
            for idx, (dx, dz, drot) in enumerate(SPIRAL_JITTER_CANDIDATES, start=1):
                expected = (round(100.0 + dx, 2), round(200.0 + dz, 2), round((10.0 + drot) % 360.0, 2))
                self.assertEqual(seen_coords[idx], expected)

    def test_spiral_jitter_clears_state_on_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            dispatcher = CommandDispatcher(Path(tmpdir) / "command.json")
            executor = TacticalExecutor(dispatcher=dispatcher, jitter_delay_sec=0.5)

            item = CommandItem(
                cmd_id="build-ok",
                type="build_place",
                priority="normal",
                params={
                    "building_type": "FastFood",
                    "position": {"x": 50.0, "y": 0.0, "z": 50.0},
                    "rotation_deg": 0.0,
                    "flatten": True,
                },
            )
            executor.enqueue(item, now=0.0)
            b0 = executor.tick(now=0.0)
            executor.handle_ack(
                CommandAck(
                    batch_id=b0.batch_id,
                    processed_at_ms=100,
                    results=[
                        CommandResult(
                            cmd_id=b0.commands[0].cmd_id,
                            status="rejected",
                            error_code="OBSTRUCTED",
                        )
                    ],
                ),
                now=0.1,
            )
            b1 = executor.tick(now=1.0)
            self.assertIsNotNone(b1)
            self.assertEqual(b1.commands[0].params["rotation_deg"], 90.0)
            executor.handle_ack(
                CommandAck(
                    batch_id=b1.batch_id,
                    processed_at_ms=1100,
                    results=[CommandResult(cmd_id=b1.commands[0].cmd_id, status="ok")],
                ),
                now=1.1,
            )
            self.assertEqual(executor.pending_count, 0)
            self.assertEqual(executor.jitter_exhausted_count, 0)

    def test_no_jitter_on_too_expensive_instead_backs_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            dispatcher = CommandDispatcher(Path(tmpdir) / "command.json")
            executor = TacticalExecutor(
                dispatcher=dispatcher,
                backoff_schedule=(3.0, 6.0, 12.0),
                jitter_delay_sec=0.5,
            )

            item = CommandItem(
                cmd_id="build-cost",
                type="build_place",
                priority="normal",
                params={
                    "building_type": "ResearchCenter",
                    "position": {"x": 20.0, "y": 0.0, "z": 30.0},
                    "rotation_deg": 45.0,
                    "flatten": True,
                },
            )
            executor.enqueue(item, now=0.0)
            b0 = executor.tick(now=0.0)
            executor.handle_ack(
                CommandAck(
                    batch_id=b0.batch_id,
                    processed_at_ms=100,
                    results=[
                        CommandResult(
                            cmd_id=b0.commands[0].cmd_id,
                            status="rejected",
                            error_code="TOO_EXPENSIVE",
                        )
                    ],
                ),
                now=0.1,
            )

            # Should NOT be ready at +1.0s (backoff is 3.0s, not 0.5s jitter)
            self.assertIsNone(executor.tick(now=1.5))
            self.assertEqual(executor.jitter_retry_count, 0)

            # Ready at +3.1s with EXACT original position and rotation (no jitter)
            b1 = executor.tick(now=3.2)
            self.assertIsNotNone(b1)
            self.assertEqual(b1.commands[0].params["position"], {"x": 20.0, "y": 0.0, "z": 30.0})
            self.assertEqual(b1.commands[0].params["rotation_deg"], 45.0)

    def test_unsupported_trips_circuit_breaker_for_build_place(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            dispatcher = CommandDispatcher(Path(tmpdir) / "command.json")
            executor = TacticalExecutor(dispatcher=dispatcher)

            item = CommandItem(
                cmd_id="build-unsup",
                type="build_place",
                priority="normal",
                params={
                    "building_type": "FastFood",
                    "position": {"x": 0.0, "y": 0.0, "z": 0.0},
                    "rotation_deg": 0.0,
                    "flatten": True,
                },
            )
            executor.enqueue(item, now=0.0)
            b0 = executor.tick(now=0.0)
            executor.handle_ack(
                CommandAck(
                    batch_id=b0.batch_id,
                    processed_at_ms=100,
                    results=[
                        CommandResult(
                            cmd_id=b0.commands[0].cmd_id,
                            status="unsupported",
                            error_code="NO_BUILDER_API",
                        )
                    ],
                ),
                now=0.1,
            )
            self.assertTrue(executor.is_circuit_broken("build_place"))
            self.assertFalse(executor.enqueue(item, now=1.0))


class TestBuildableMapSiteSolver(unittest.TestCase):
    def test_finds_nearest_clear_dot_cell_avoiding_blocked_and_existing_buildings(self) -> None:
        # 6x6 grid, origin=(0,0), size=(120,120), step=20 -> min=(-60,-60)
        # Cell centers: c/r in 0..5 -> -50, -30, -10, +10, +30, +50
        bmap = BuildableMap(
            map_id="m-test",
            island_id="Matanceros",
            origin=Vec3(x=0.0, y=0.0, z=0.0),
            size=Vec3(x=120.0, y=0.0, z=120.0),
            step_m=20.0,
            cols=6,
            total_rows=6,
            total_chunks=1,
            chunks={
                0: [
                    "XXXXXX",  # z = -50
                    "X#...X",  # z = -30 (c=1 is # at (-30,-30))
                    "X....X",  # z = -10
                    "X....X",  # z = +10
                    "X....X",  # z = +30
                    "XXXXXX",  # z = +50
                ]
            },
        )
        # Place an existing building right at (-10, -10)
        existing = [
            BuildingState(
                id="b-1",
                type="PowerStationSmall",
                position=Vec3(x=-10.0, y=0.0, z=-10.0),
            )
        ]

        # Ask for preferred site near (-25, -25) with 20m clearance:
        # (-30,-30) is '#', (-10,-10) has existing building,
        # nearest valid '.' cell with >= 20m clearance from both '#' and existing is (-10, -30) or (-30, -10)!
        site = find_buildable_site(
            buildable_map=bmap,
            preferred_xz=(-25.0, -25.0),
            min_clearance_m=20.0,
            existing_buildings=existing,
        )
        self.assertIsNotNone(site)
        x, z = site  # verify Vec2 tuple unpacking works too
        self.assertEqual(Vec2(x, z), site)
        # Must not be (-30, -30) (blocked '#') or (-10, -10) (existing building)
        self.assertNotEqual((x, z), (-30.0, -30.0))
        self.assertNotEqual((x, z), (-10.0, -10.0))
        self.assertIn((x, z), {(-10.0, -30.0), (-30.0, -10.0)})

    def test_returns_none_when_no_cell_satisfies_clearance(self) -> None:
        bmap = BuildableMap(
            map_id="m-tight",
            origin=Vec3(x=0.0, y=0.0, z=0.0),
            size=Vec3(x=60.0, y=0.0, z=60.0),
            step_m=20.0,
            cols=3,
            total_rows=3,
            total_chunks=1,
            chunks={0: ["###", "#.#", "###"]},
        )
        # Neighbor '#' cells are 20m away, so 25m clearance cannot be satisfied
        self.assertIsNone(
            find_buildable_site(bmap, preferred_xz=(0.0, 0.0), min_clearance_m=25.0)
        )
        # Empty map also returns None
        self.assertIsNone(find_buildable_site(BuildableMap(), preferred_xz=(0.0, 0.0)))


class TestStrategicOptimizer(unittest.TestCase):
    def test_respects_cadence_defcon_red_and_capex_guard(self) -> None:
        opt = StrategicOptimizer(eval_interval_sec=5.0, emergency_cash_floor=250_000.0)

        # DEFCON_RED -> frozen
        wm_red = _make_world_with_map(cash=2_000_000.0, storm_warning=True, desired_usage=80.0)
        self.assertEqual(opt.evaluate(wm_red, now=100.0), [])
        self.assertEqual(opt.last_diagnosis, "frozen:DEFCON_RED")

        # Cadence guard: 2s later (< 5s) -> skipped
        wm_green = _make_world_with_map(cash=2_000_000.0, desired_usage=80.0, actual_output=40.0)
        self.assertEqual(opt.evaluate(wm_green, now=102.0), [])

        # Cash <= emergency floor -> AvailableCapex == 0 -> frozen
        wm_poor = _make_world_with_map(cash=200_000.0, desired_usage=80.0, actual_output=40.0)
        self.assertEqual(opt.evaluate(wm_poor, now=106.0), [])
        self.assertEqual(opt.last_diagnosis, "frozen:NO_CAPEX")

    def test_priority_1_power_deficit_builds_power_station_small(self) -> None:
        opt = StrategicOptimizer(eval_interval_sec=5.0)
        wm = _make_world_with_map(actual_output=40.0, desired_usage=65.0)
        cmds = opt.evaluate(wm, now=10.0)
        self.assertEqual(len(cmds), 1)
        self.assertEqual(cmds[0].type, "build_place")
        self.assertEqual(cmds[0].params["building_type"], "PowerStationSmall")
        self.assertTrue(cmds[0].params["flatten"])
        self.assertIn("x", cmds[0].params["position"])
        self.assertIn("z", cmds[0].params["position"])

    def test_priority_2_missing_essential_ops_buildings(self) -> None:
        opt = StrategicOptimizer(eval_interval_sec=5.0)
        # Provide ExpeditionCentre and FossilCentre; next missing should be ResearchCenter
        existing = [
            {"id": "b1", "type": "ExpeditionCentre", "is_powered": True, "position": {"x": -30.0, "y": 0.0, "z": -30.0}},
            {"id": "b2", "type": "FossilCentre", "is_powered": True, "position": {"x": -10.0, "y": 0.0, "z": -30.0}},
        ]
        wm = _make_world_with_map(buildings=existing, actual_output=80.0, desired_usage=40.0)
        cmds = opt.evaluate(wm, now=10.0)
        self.assertEqual(len(cmds), 1)
        self.assertEqual(cmds[0].type, "build_place")
        self.assertEqual(cmds[0].params["building_type"], "ResearchCenter")

    def test_priority_3_guest_service_deficit_picks_lowest_metric(self) -> None:
        opt = StrategicOptimizer(eval_interval_sec=5.0)
        wm = _make_world_with_map(
            buildings=_all_ops_buildings(),
            actual_output=100.0,
            desired_usage=50.0,
            ratings={
                "food": 0.70,
                "drink": 0.80,
                "fun": 0.42,  # Lowest -> Arcade
                "shopping": 0.60,
                "toilet": 0.85,
                "safety": 0.90,
            },
        )
        cmds = opt.evaluate(wm, now=10.0)
        self.assertEqual(len(cmds), 1)
        self.assertEqual(cmds[0].type, "build_place")
        self.assertEqual(cmds[0].params["building_type"], "Arcade")

    def test_priority_4_hatchery_release_when_ready(self) -> None:
        opt = StrategicOptimizer(eval_interval_sec=5.0)
        buildings = _all_ops_buildings() + [
            {
                "id": "bldg-7",
                "type": "HammondCreationLab",
                "is_powered": True,
                "is_hatchery": True,
                "hatchery_id": 7001,
                "hatchery_ready_count": 2,
                "position": {"x": 10.0, "y": 0.0, "z": 10.0},
            }
        ]
        wm = _make_world_with_map(
            buildings=buildings,
            actual_output=100.0,
            desired_usage=50.0,
        )
        cmds = opt.evaluate(wm, now=10.0)
        self.assertEqual(len(cmds), 1)
        self.assertEqual(cmds[0].type, "hatchery_release")
        self.assertEqual(cmds[0].params["hatchery_id"], "7001")


class TestPhase5CLI(unittest.TestCase):
    def test_parse_xz_and_cli_flags(self) -> None:
        self.assertEqual(parse_xz("12.5, -34.25"), (12.5, -34.25))
        with self.assertRaises(ValueError):
            parse_xz("12.5")

        parser = build_arg_parser()

        args_build = parser.parse_args(
            ["--build", "PowerStationSmall", "--pos", "10.5,20.5", "--rot", "90"]
        )
        self.assertEqual(args_build.build, "PowerStationSmall")
        self.assertEqual(args_build.pos, "10.5,20.5")
        self.assertEqual(args_build.rot, 90.0)

        args_fence = parser.parse_args(
            ["--fence", "HeavySteelFence", "--from", "0,0", "--to", "40,0"]
        )
        self.assertEqual(args_fence.fence, "HeavySteelFence")
        self.assertEqual(args_fence.fence_from, "0,0")
        self.assertEqual(args_fence.fence_to, "40,0")

        args_auto = parser.parse_args(["--autonomous", "--step-m", "16"])
        self.assertTrue(args_auto.autonomous)
        self.assertEqual(args_auto.step_m, 16.0)


if __name__ == "__main__":
    unittest.main()
