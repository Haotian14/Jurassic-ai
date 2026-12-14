"""Comprehensive Phase 7-10 unit & integration tests + Lua static audit."""

from __future__ import annotations

import json
import math
import re
import tempfile
import unittest
from pathlib import Path

from ai.bridge.commands import CommandDispatcher
from ai.bridge.models import (
    CatalogChunk,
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
from ai.bridge.watcher import CATALOG_LOG_MARKER, LogStateWatcher
from ai.bridge.world_model import BuildableMap, WorldModel
from ai.campaign.automation import CampaignAutomationController
from ai.campaign.island_profiles import IslandProfile, get_island_profile
from ai.campaign.phase_fsm import CAMPAIGN_ISLAND_ORDER, CampaignPhaseFSM
from ai.emergency.fsm import EmergencyReflexFSM
from ai.layout.districts import DistrictPlanner, ParkDistricts, route_network_segments
from ai.main import build_arg_parser
from ai.optimizer.planner import IncubationDecision, plan_next_incubation
from ai.optimizer.species_db import REAL_BUILDING_IDS, SPECIES_CATALOG
from ai.strategic.optimizer import StrategicOptimizer
from ai.strategic.perfect_world import PerfectWorldArchitect
from ai.tactical.executor import ASYNC_BUILDER_COMMANDS, TacticalExecutor
from ai.tactical.sagas import (
    Saga,
    SagaRunner,
    SagaStep,
    make_build_enclosure_saga,
    make_connect_building_saga,
    make_monorail_loop_saga,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _make_world(
    *,
    island_id: str = "Matanceros",
    seq: int = 20,
    cash: float = 2_000_000.0,
    income_per_min: float = 60_000.0,
    stars: float = 3.0,
    storm_warning: bool = False,
    dinosaurs: list[dict] | None = None,
    buildings: list[dict] | None = None,
    network_nodes: list[dict] | None = None,
    ratings: dict | None = None,
    power: dict | None = None,
    reputation: dict | None = None,
    campaign: dict | None = None,
    rows: list[str] | None = None,
) -> WorldModel:
    wm = WorldModel()
    wm.apply_fast(
        FastFrame.model_validate(
            {
                "schema_version": "0.2.0",
                "seq": seq,
                "timestamp_ms": 200_000,
                "game_time_sec": 120.0,
                "island_id": island_id,
                "park": {
                    "cash": cash,
                    "income_per_min": income_per_min,
                    "star_rating": stars,
                    "shelters_open": False,
                },
                "weather": {
                    "state": "storm" if storm_warning else "clear",
                    "storm_warning": storm_warning,
                    "active_storm_count": 1 if storm_warning else 0,
                },
                "dinosaurs": dinosaurs if dinosaurs is not None else [],
            }
        ),
        now=10.0,
    )
    wm.apply_delta(
        DeltaFrame.model_validate(
            {
                "schema_version": "0.2.0",
                "seq": seq,
                "buildings": buildings if buildings is not None else [],
                "broken_fences": [],
                "network_nodes": network_nodes if network_nodes is not None else [],
            }
        ),
        now=10.0,
    )
    base_ratings = {
        "island_stars": stars,
        "dinosaur_stars": stars,
        "visitor_stars": stars,
        "food": 0.90,
        "drink": 0.90,
        "fun": 0.90,
        "shopping": 0.90,
        "toilet": 0.90,
        "safety": 0.90,
        "capacity": 0.90,
        "transport": 0.90,
        "dino_visibility": 0.90,
    }
    if ratings:
        base_ratings.update(ratings)
    wm.apply_macro(
        MacroFrame.model_validate(
            {
                "schema_version": "0.2.0",
                "seq": seq,
                "ratings": base_ratings,
                "power": power or {"total_output": 120.0, "actual_output": 50.0, "desired_usage": 50.0},
                "reputation": reputation or {"ent": 0.5, "sci": 0.5, "sec": 0.5},
                "campaign": campaign or {},
            }
        ),
        now=10.0,
    )
    grid_rows = rows if rows is not None else [
        "XXXXXXXXXXXX",
        "X..........X",
        "X..........X",
        "X..........X",
        "X..........X",
        "X..........X",
        "X..........X",
        "X..........X",
        "X..........X",
        "X..........X",
        "X..........X",
        "XXXXXXXXXXXX",
    ]
    wm.apply_map_chunk(
        MapChunk.model_validate(
            {
                "schema_version": "0.2.0",
                "map_id": "m-test",
                "island_id": island_id,
                "origin": {"x": 0.0, "y": 0.0, "z": 0.0},
                "size": {"x": 240.0, "y": 0.0, "z": 240.0},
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


# ---------------------------------------------------------------------------
# 1. Protocol v0.2 Extensions, Watcher [JAI_CATALOG], Paginated Reassembly
# ---------------------------------------------------------------------------


class TestProtocolAndPagination(unittest.TestCase):
    def test_v02_command_and_state_schemas_and_models(self) -> None:
        cmd_raw = (REPO_ROOT / "protocol" / "command.schema.json").read_text(encoding="utf-8")
        state_raw = (REPO_ROOT / "protocol" / "state.schema.json").read_text(encoding="utf-8")

        # Ensure state.schema.json has no duplicate "contract_entry" property keys
        self.assertEqual(state_raw.count('"contract_entry"'), 1)

        cmd_schema = json.loads(cmd_raw)
        state_schema = json.loads(state_raw)

        new_cmds = (
            "demolish",
            "gate_place",
            "dino_sell",
            "fossil_sell_redundant",
            "genome_modify",
            "contract_decline",
            "contract_cancel",
            "probe_catalog",
        )
        enum_types = set(cmd_schema["$defs"]["command_item"]["properties"]["type"]["enum"])
        for ct in new_cmds:
            self.assertIn(ct, enum_types)

        batch = CommandBatch(
            batch_id="p7-batch",
            issued_at_ms=10_000,
            ref_fast_seq=42,
            max_seq_lag=10,
            commands=[
                CommandItem(cmd_id=f"c-{i}", type=ct, priority="normal", params={})  # type: ignore[arg-type]
                for i, ct in enumerate(new_cmds)
            ],
        )
        self.assertEqual(len(batch.commands), 8)
        self.assertEqual(batch.ref_fast_seq, 42)

        ack = CommandAck(
            batch_id="p7-batch",
            processed_at_ms=10_500,
            results=[
                CommandResult(
                    cmd_id="c-0",
                    status="ok",
                    entity_id=12345,  # type: ignore[arg-type]
                    actual_pos={"x": 12.5, "y": 1.0, "z": -8.0},  # type: ignore[arg-type]
                )
            ],
        )
        self.assertEqual(ack.results[0].entity_id, "12345")
        self.assertAlmostEqual(ack.results[0].actual_pos.x, 12.5)  # type: ignore[union-attr]

        self.assertIn("catalog_chunk", state_schema["$defs"])
        one_of_refs = {entry["$ref"] for entry in state_schema["oneOf"]}
        self.assertIn("#/$defs/catalog_chunk", one_of_refs)

    def test_watcher_parses_catalog_chunks_and_world_ingests(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "jwe.log"
            c0 = {
                "schema_version": "0.2.0",
                "seq": 1,
                "chunk_index": 0,
                "total_chunks": 2,
                "buildings": ["PowerStationSmall", "Hotel"],
                "elements": ["WireElement"],
                "scenery": [],
            }
            c1 = {
                "schema_version": "0.2.0",
                "seq": 1,
                "chunk_index": 1,
                "total_chunks": 2,
                "buildings": ["Hotel", "ViewingPlatform"],
                "elements": ["HeavySteelElectricFence", "MonorailTrackElement"],
                "scenery": ["Fountain"],
            }
            log_path.write_text(
                f"info {CATALOG_LOG_MARKER}{json.dumps(c1)}\n"
                f"info {CATALOG_LOG_MARKER}{json.dumps(c0)}\n",
                encoding="utf-8",
            )
            watcher = LogStateWatcher(log_path=log_path)
            res = watcher.poll_frames()
            self.assertEqual(len(res.catalog_chunks), 2)

            wm = WorldModel()
            wm.apply_poll_result(res, now=1.0)
            self.assertEqual(wm.catalog["buildings"], ["PowerStationSmall", "Hotel", "ViewingPlatform"])
            self.assertEqual(
                wm.catalog["elements"],
                ["WireElement", "HeavySteelElectricFence", "MonorailTrackElement"],
            )
            self.assertEqual(wm.catalog["scenery"], ["Fountain"])

    def test_paginated_fast_and_delta_reassembly(self) -> None:
        wm = WorldModel()
        # Out-of-order 2-page [JAI_FAST]
        p2 = FastFrame.model_validate(
            {
                "schema_version": "0.2.0",
                "seq": 7,
                "page": 2,
                "total_pages": 2,
                "timestamp_ms": 7002,
                "island_id": "Matanceros",
                "park": {"cash": 900_000.0, "income_per_min": 42_000.0},
                "dinosaurs": [{"id": "d2", "species": "Triceratops"}],
            }
        )
        p1 = FastFrame.model_validate(
            {
                "schema_version": "0.2.0",
                "seq": 7,
                "page": 1,
                "total_pages": 2,
                "timestamp_ms": 7001,
                "island_id": "Matanceros",
                "park": {"cash": 900_000.0, "shelters_open": False},
                "dinosaurs": [{"id": "d1", "species": "Struthiomimus"}, {"id": "d2", "species": "Triceratops"}],
            }
        )
        wm.apply_fast(p2, now=1.0)
        self.assertFalse(wm.ready)  # Page 1 not received yet
        wm.apply_fast(p1, now=1.1)
        self.assertTrue(wm.ready)
        self.assertEqual(len(wm.dinosaurs), 2)
        self.assertEqual(wm.park.income_per_min, 42_000.0)  # type: ignore[union-attr]
        self.assertIs(wm.park.shelters_open, False)  # type: ignore[union-attr]

        # 2-page [JAI_DELTA]
        d1 = DeltaFrame.model_validate(
            {
                "schema_version": "0.2.0",
                "seq": 3,
                "page": 1,
                "total_pages": 2,
                "buildings": [
                    {
                        "id": "b1",
                        "type": "HammondCreationLab",
                        "is_supplied": False,
                        "is_powered": True,
                        "is_complete": True,
                        "is_turned_off": False,
                        "is_sabotaged": False,
                        "hatchery_available_space": 3,
                        "hatchery_incubating": 1,
                        "position": {"x": 10.0, "y": 0.0, "z": 10.0},
                    }
                ],
                "network_nodes": [{"id": "n1", "network": "Path", "position": {"x": 50.0, "y": 0.0, "z": 50.0}}],
            }
        )
        d2 = DeltaFrame.model_validate(
            {
                "schema_version": "0.2.0",
                "seq": 3,
                "page": 2,
                "total_pages": 2,
                "buildings": [
                    {
                        "id": "b2",
                        "type": "PowerStationSmall",
                        "is_supplied": True,
                        "is_powered": False,
                        "position": {"x": -20.0, "y": 0.0, "z": -20.0},
                    }
                ],
                "network_nodes": [{"id": "n2", "network": "Power", "position": {"x": -15.0, "y": 0.0, "z": -15.0}}],
            }
        )
        wm.apply_delta(d1, now=1.2)
        self.assertEqual(len(wm.buildings), 0)  # Buffered until page 2 arrives
        wm.apply_delta(d2, now=1.3)
        self.assertEqual(len(wm.buildings), 2)
        self.assertEqual(len(wm.network_nodes), 2)
        self.assertEqual(wm.buildings[0].hatchery_available_space, 3)
        self.assertEqual(wm.buildings[0].hatchery_incubating, 1)


# ---------------------------------------------------------------------------
# 2. WorldModel Helpers
# ---------------------------------------------------------------------------


class TestWorldModelHelpers(unittest.TestCase):
    def test_nearest_network_node_unconnected_unpowered_and_enclosures(self) -> None:
        wm = _make_world(
            buildings=[
                {"id": "b1", "type": "VisitorArrival", "is_operational": True, "is_supplied": True, "is_powered": True, "position": {"x": 0.0, "y": 0.0, "z": 0.0}},
                {"id": "b2", "type": "Hotel", "is_operational": False, "is_supplied": False, "is_powered": True, "position": {"x": 80.0, "y": 0.0, "z": 0.0}},
                {"id": "b3", "type": "Arcade", "is_operational": False, "is_supplied": True, "is_powered": False, "position": {"x": 40.0, "y": 0.0, "z": 40.0}},
            ],
            network_nodes=[
                {"id": "pn-1", "network": "Path", "position": {"x": 20.0, "y": 0.0, "z": 0.0}},
                {"id": "pn-2", "network": "Path", "position": {"x": 120.0, "y": 0.0, "z": 0.0}},
                {"id": "pw-1", "network": "Power", "position": {"x": -30.0, "y": 0.0, "z": -30.0}},
            ],
        )

        self.assertEqual([b.id for b in wm.unconnected_buildings()], ["b2"])
        self.assertEqual([b.id for b in wm.unpowered_buildings()], ["b3"])
        self.assertEqual(wm.nearest_network_node("Path", (100.0, 0.0)), (120.0, 0.0))
        self.assertEqual(wm.nearest_network_node("Power", (0.0, 0.0)), (-30.0, -30.0))

        # Path fallback when network_nodes is empty: b3 at (40,40) has is_supplied=True and is closer to (80,0) than b1 at (0,0)
        wm.network_nodes = []
        self.assertEqual(wm.nearest_network_node("Path", (80.0, 0.0)), (40.0, 40.0))
        self.assertIsNone(wm.nearest_network_node("Power", (80.0, 0.0)))

        wm.register_enclosure("enc-1", (45.0, -30.0), 35.0, theme="lush_forest", species=["Triceratops"])
        self.assertIn("enc-1", wm.enclosures)
        self.assertEqual(wm.enclosures["enc-1"]["species"], ["Triceratops"])
        wm.reset()
        self.assertEqual(wm.enclosures, {})


# ---------------------------------------------------------------------------
# 3. TacticalExecutor Async Timeout, Ack Listeners & DEFCON Freeze
# ---------------------------------------------------------------------------


class TestTacticalExecutorPhase7(unittest.TestCase):
    def test_async_timeout_15s_vs_3s_ack_listener_and_defcon_freeze(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            wm = _make_world()
            disp = CommandDispatcher(Path(tmpdir) / "command.json")
            exe = TacticalExecutor(dispatcher=disp, world_model=wm, ack_timeout_sec=3.0, async_ack_timeout_sec=15.0)

            seen_acks: list[str] = []
            exe.register_ack_listener(lambda ack: seen_acks.append(ack.batch_id))

            # Async builder command waits 15s (not timed out at 10s, times out at 15.1s)
            self.assertIn("demolish", ASYNC_BUILDER_COMMANDS)
            self.assertIn("gate_place", ASYNC_BUILDER_COMMANDS)
            exe.enqueue(CommandItem(cmd_id="b-1", type="build_place", priority="normal", params={"building_type": "Hotel"}), now=0.0)
            batch1 = exe.tick(now=0.0)
            self.assertIsNotNone(batch1)
            exe.tick(now=10.0)
            self.assertEqual(exe.timeout_count, 0)
            self.assertIsNotNone(exe.in_flight_batch)
            exe.tick(now=15.1)
            self.assertEqual(exe.timeout_count, 1)
            self.assertIsNone(exe.in_flight_batch)

            # Sync command uses 3s timeout
            exe.enqueue(CommandItem(cmd_id="p-1", type="ping", priority="normal", params={}), now=20.0)
            batch2 = exe.tick(now=20.0)
            self.assertIsNotNone(batch2)
            exe.tick(now=23.1)
            self.assertEqual(exe.timeout_count, 2)

            # Ack listener fires on valid in-flight Ack
            exe.enqueue(CommandItem(cmd_id="p-2", type="ping", priority="normal", params={}), now=30.0)
            batch3 = exe.tick(now=30.0)
            assert batch3 is not None
            exe.handle_ack(
                CommandAck(
                    batch_id=batch3.batch_id,
                    processed_at_ms=30_100,
                    results=[CommandResult(cmd_id="p-2", status="ok")],
                ),
                now=30.1,
            )
            self.assertEqual(seen_acks, [batch3.batch_id])

            # DEFCON_RED freezes demolish and gate_place
            wm_red = _make_world(storm_warning=True)
            exe_red = TacticalExecutor(dispatcher=disp, world_model=wm_red)
            exe_red.enqueue(CommandItem(cmd_id="d-1", type="demolish", priority="high", params={"target_id": "1"}), now=0.0)
            exe_red.enqueue(CommandItem(cmd_id="g-1", type="gate_place", priority="high", params={"position": {"x": 0, "z": 0}}), now=0.0)
            self.assertIsNone(exe_red.tick(now=0.0))


# ---------------------------------------------------------------------------
# 4. SagaRunner & Saga Factories
# ---------------------------------------------------------------------------


class TestSagaRunnerAndFactories(unittest.TestCase):
    def test_saga_runner_ack_progression_optional_skip_and_defcon_suspension(self) -> None:
        wm = _make_world(cash=2_000_000.0)
        runner = SagaRunner(max_concurrent=1, world=wm)

        s1 = Saga(
            saga_id="enc-s1",
            kind="build_enclosure",
            steps=[
                SagaStep(command=CommandItem(cmd_id="st-1", type="fence_place", priority="normal", params={}), estimated_cost=1000.0),
                SagaStep(command=CommandItem(cmd_id="st-2", type="gate_place", priority="normal", params={}), estimated_cost=1000.0, optional=True),
                SagaStep(command=CommandItem(cmd_id="st-3", type="build_place", priority="normal", params={}), estimated_cost=5000.0),
            ],
            metadata={"enclosure_id": "ENC-ALPHA", "centroid": (50.0, 50.0), "radius_m": 32.0, "theme": "lush_forest", "species": ["Triceratops"]},
        )
        self.assertTrue(runner.submit(s1))
        self.assertFalse(runner.submit(Saga(saga_id="enc-s2", kind="build_enclosure", steps=[])))

        # Step 1 emitted & Ack ok with entity_id + actual_pos
        emitted = runner.tick(wm, now=1.0)
        self.assertEqual([c.cmd_id for c in emitted], ["st-1"])
        runner.handle_ack(
            CommandAck(
                batch_id="b1",
                processed_at_ms=1000,
                results=[CommandResult(cmd_id="st-1", status="ok", entity_id="901", actual_pos={"x": 10.0, "y": 0.0, "z": 20.0})],  # type: ignore[arg-type]
            )
        )
        self.assertEqual(s1.metadata["last_entity_id"], "901")

        # DEFCON_RED suspends non-emergency saga before Step 2
        wm_red = _make_world(storm_warning=True)
        self.assertEqual(runner.tick(wm_red, now=2.0), [])

        # Back to DEFCON_GREEN -> Step 2 (optional) rejected -> skipped cleanly -> Step 3 -> succeeded + registered
        emitted2 = runner.tick(wm, now=3.0)
        self.assertEqual([c.cmd_id for c in emitted2], ["st-2"])
        runner.handle_ack(
            CommandAck(
                batch_id="b2",
                processed_at_ms=3000,
                results=[CommandResult(cmd_id="st-2", status="rejected", error_code="OBSTRUCTED")],
            )
        )
        self.assertEqual(s1.metadata["skipped_steps"], [1])

        emitted3 = runner.tick(wm, now=4.0)
        self.assertEqual([c.cmd_id for c in emitted3], ["st-3"])
        runner.handle_ack(
            CommandAck(
                batch_id="b3",
                processed_at_ms=4000,
                results=[CommandResult(cmd_id="st-3", status="ok", entity_id="903")],
            )
        )
        self.assertEqual(s1.status, "succeeded")
        self.assertIn("ENC-ALPHA", wm.enclosures)

    def test_saga_factories_connect_enclosure_and_monorail_loop(self) -> None:
        wm = _make_world(
            buildings=[
                {"id": "ps-1", "type": "PowerStationSmall", "is_operational": True, "is_powered": True, "position": {"x": -80.0, "y": 0.0, "z": -80.0}},
                {"id": "b-off", "type": "Hotel", "is_operational": False, "is_supplied": False, "is_powered": False, "position": {"x": 40.0, "y": 0.0, "z": 40.0}},
            ],
            network_nodes=[
                {"id": "n-path", "network": "Path", "position": {"x": -40.0, "y": 0.0, "z": 40.0}},
                {"id": "n-pwr", "network": "Power", "position": {"x": -60.0, "y": 0.0, "z": -60.0}},
            ],
        )

        connect_saga = make_connect_building_saga("b-off", (40.0, 40.0), wm, need_path=True, need_power=True)
        assert connect_saga is not None
        step_types = [s.command.type for s in connect_saga.steps]
        self.assertIn("network_place", step_types)
        self.assertIn("build_place", step_types)  # PowerSubStation placed since none within 65m
        for st in connect_saga.steps:
            if st.command.type == "network_place" and st.command.params["network"] == "Path":
                p0, p1 = st.command.params["start"], st.command.params["end"]
                self.assertLessEqual(math.hypot(p1["x"] - p0["x"], p1["z"] - p0["z"]), 45.01)

        enc_saga = make_build_enclosure_saga(
            "ENC-1",
            [(0.0, 0.0), (50.0, 0.0), (50.0, 50.0), (0.0, 50.0)],
            wm,
            wall_element="HeavySteelElectricFence",
            curve_offset_m=6.0,
            habitat_brushes=[{"brush_type": "water", "position": {"x": 25.0, "z": 25.0}, "radius": 12.0}],
        )
        fences = [s for s in enc_saga.steps if s.command.type == "fence_place"]
        self.assertGreaterEqual(len(fences), 4)
        self.assertTrue(any("curve_offset_m" in s.command.params for s in fences))
        self.assertTrue(any(s.command.type == "gate_place" for s in enc_saga.steps))
        self.assertTrue(any(s.command.type == "terrain_brush" for s in enc_saga.steps))

        mono_saga = make_monorail_loop_saga([(0.0, 0.0), (70.0, 0.0), (70.0, 70.0), (0.0, 70.0)], wm)
        assert mono_saga is not None
        stations = [s for s in mono_saga.steps if s.command.type == "build_place"]
        tracks = [s for s in mono_saga.steps if s.command.type == "network_place"]
        self.assertEqual(len(stations), 4)
        self.assertEqual(len(tracks), 4)
        for trk in tracks:
            self.assertEqual(trk.command.params["network"], "Monorail")
            p0, p1 = trk.command.params["start"], trk.command.params["end"]
            seg_len = math.hypot(p1["x"] - p0["x"], p1["z"] - p0["z"])
            self.assertGreaterEqual(seg_len, 40.0)
            self.assertLessEqual(seg_len, 110.0)


# ---------------------------------------------------------------------------
# 5. EmergencyReflexFSM & CampaignAutomationController
# ---------------------------------------------------------------------------


class TestEmergencyAndCampaignAutomation(unittest.TestCase):
    def test_emergency_surging_sedated_transport_sell_and_vaccine_research(self) -> None:
        wm = _make_world(
            dinosaurs=[
                {"id": "d-sed-trans", "species": "Triceratops", "is_sedated": True, "is_escaped": True, "comfort": 0.70},
                {"id": "d-sed-sell", "species": "Velociraptor", "is_sedated": True, "is_escaped": True, "comfort": 0.15},
                {"id": "d-sick", "species": "Edmontosaurus", "is_diseased": True, "disease_id": "Rabies"},
            ],
            buildings=[
                {"id": "b-surge", "type": "PowerStationSmall", "is_surging": True, "is_under_repair": False},
                {"id": "b-sab", "type": "RangerCentre", "is_sabotaged": True, "is_under_repair": False},
            ],
            campaign={
                "free_research_teams": 1,
                "disease_vaccine_techs": {"Rabies": 707},
            },
        )
        wm.register_enclosure("trike-pen", (45.0, -30.0), 35.0, species=["Triceratops"])

        snap = wm.to_snapshot()
        assert snap is not None
        fsm = EmergencyReflexFSM()
        cmds = fsm.evaluate(snap, now=10.0, world=wm)

        # Transport Triceratops to matching enclosure centroid
        trans_cmds = [c for c in cmds if c.type == "dino_transport" and c.params["target_id"] == "d-sed-trans"]
        self.assertEqual(len(trans_cmds), 1)
        self.assertEqual(trans_cmds[0].params["destination"], {"x": 45.0, "y": 0.0, "z": -30.0})

        # Note: Velociraptor has fallback enclosure ("trike-pen") in wm.enclosures -> test dino_sell when no enclosures exist
        wm_no_enc = _make_world(
            dinosaurs=[{"id": "d-sell", "species": "Velociraptor", "is_sedated": True, "is_escaped": True, "comfort": 0.10}],
        )
        snap_no_enc = wm_no_enc.to_snapshot()
        assert snap_no_enc is not None
        cmds_no_enc = EmergencyReflexFSM().evaluate(snap_no_enc, now=10.0, world=wm_no_enc)
        self.assertTrue(any(c.type == "dino_sell" and c.params["target_id"] == "d-sell" for c in cmds_no_enc))

        # Surging/sabotaged buildings emit emergency ranger_repair
        repairs = [c for c in cmds if c.type == "ranger_repair"]
        self.assertEqual({c.params["target_id"] for c in repairs}, {"b-surge", "b-sab"})
        self.assertTrue(all(c.priority == "emergency" for c in repairs))

        # Diseased dinosaur triggers vaccine research_start(tech_id=707)
        vaccines = [c for c in cmds if c.type == "research_start"]
        self.assertEqual(len(vaccines), 1)
        self.assertEqual(vaccines[0].params["tech_id"], 707)

    def test_campaign_automation_redundant_fossils_dig_sites_and_tiered_research(self) -> None:
        wm = _make_world(
            cash=1_500_000.0,
            campaign={
                "free_expedition_teams": 1,
                "free_extraction_slots": 0,
                "free_research_teams": 1,
                "redundant_fossil_ids": [91, 92],
                "available_dig_site_ids": ["MorrisonA", "HellCreekB"],
                "available_techs": [
                    {"id": 10, "name": "Cosmetic Skin Jungle", "cost": 20_000.0, "subcategory": "Genes"},
                    {"id": 20, "name": "Improved Power Output 2.0", "cost": 60_000.0, "subcategory": "Buildings"},
                ],
            },
        )
        ctrl = CampaignAutomationController()
        cmds = ctrl.evaluate(wm, now=10.0)
        types = [c.type for c in cmds]
        self.assertIn("fossil_sell_redundant", types)
        self.assertIn("expedition_start", types)
        self.assertIn("research_start", types)

        exp = next(c for c in cmds if c.type == "expedition_start")
        self.assertEqual(exp.params["site_id"], "MorrisonA")

        # Tier 1 power tech (id=20) beats Tier 3 cosmetic gene (id=10)
        res = next(c for c in cmds if c.type == "research_start")
        self.assertEqual(res.params["tech_id"], 20)


# ---------------------------------------------------------------------------
# 6. DistrictPlanner, Network Router, Incubation Planner, IslandProfile
# ---------------------------------------------------------------------------


class TestLayoutPlannerAndIslandProfiles(unittest.TestCase):
    def test_district_planner_and_astar_routing_around_outside_cells(self) -> None:
        # Island with an 'X' peninsula/bay blocking the straight diagonal between (-70,-70) and (70,70)
        rows = [
            "XXXXXXXXXXXX",
            "X..........X",
            "X..........X",
            "X...XXXX...X",
            "X...XXXX...X",
            "X...XXXX...X",
            "X..........X",
            "X..........X",
            "X..........X",
            "X..........X",
            "X..........X",
            "XXXXXXXXXXXX",
        ]
        bmap = BuildableMap(
            map_id="m-dist",
            origin=Vec3(x=0.0, y=0.0, z=0.0),
            size=Vec3(x=240.0, y=0.0, z=240.0),
            step_m=20.0,
            cols=12,
            total_rows=12,
            total_chunks=1,
            chunks={0: rows},
        )
        districts = DistrictPlanner(enclosure_radius_m=26.0, max_enclosures=6).analyze(bmap, [])
        self.assertIsInstance(districts, ParkDistricts)
        self.assertGreaterEqual(len(districts.enclosure_sites), 1)
        self.assertTrue(all(site.organic_curve_m > 0.0 for site in districts.enclosure_sites))

        segs = route_network_segments((-70.0, -70.0), (70.0, 70.0), max_segment_len=45.0, buildable_map=bmap)
        self.assertGreater(len(segs), 1)
        for p0, p1 in segs:
            seg_len = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
            self.assertGreaterEqual(seg_len, 4.5)
            self.assertLessEqual(seg_len, 45.01)
            # Ensure midpoint of every routed segment avoids the central 'X' block (-40..40, -60..0)
            mx, mz = (p0[0] + p1[0]) * 0.5, (p0[1] + p1[1]) * 0.5
            self.assertFalse(-35.0 <= mx <= 35.0 and -55.0 <= mz <= -5.0)

    def test_plan_next_incubation_and_real_building_ids(self) -> None:
        self.assertEqual(REAL_BUILDING_IDS["hatchery"], "Hatchery")
        self.assertEqual(REAL_BUILDING_IDS["storm_defense"], "StormDefenceStation")
        self.assertGreaterEqual(len(SPECIES_CATALOG), 16)
        self.assertGreater(SPECIES_CATALOG["Brachiosaurus"].forest_ratio, 0.3)

        # Case 1: Under-social species in existing enclosure -> top up
        wm = _make_world(
            dinosaurs=[{"id": "d1", "species": "Stegosaurus", "age": 10.0}],
            campaign={"viable_genomes": [{"species_id": "Stegosaurus", "percentage": 80.0}, {"species_id": "Triceratops", "percentage": 90.0}]},
        )
        wm.register_enclosure("enc-1", (0.0, 0.0), 50.0, species=["Stegosaurus"])
        dec1 = plan_next_incubation(wm, budget=1_000_000.0)
        assert dec1 is not None
        self.assertEqual(dec1.species_id, "Stegosaurus")
        self.assertFalse(dec1.needs_new_enclosure)

        # Case 2: Aging species replenishment
        wm_aging = _make_world(
            dinosaurs=[{"id": "d1", "species": "Triceratops", "age": 60.0}],  # >= 0.75 * 68
            campaign={"viable_genomes": [{"species_id": "Triceratops", "percentage": 100.0}]},
        )
        wm_aging.register_enclosure("enc-1", (0.0, 0.0), 45.0, species=["Triceratops"])
        dec2 = plan_next_incubation(wm_aging, budget=1_000_000.0, perfect_world=True)
        assert dec2 is not None
        self.assertEqual(dec2.species_id, "Triceratops")
        self.assertTrue(dec2.apply_genetics)

        # Case 3: New enclosure requested for uncollected species
        wm_empty = _make_world(
            campaign={"viable_genomes": [{"species_id": "Diplodocus", "percentage": 90.0}]},
        )
        dec3 = plan_next_incubation(wm_empty, budget=2_000_000.0, perfect_world=True)
        assert dec3 is not None
        self.assertEqual(dec3.species_id, "Diplodocus")
        self.assertTrue(dec3.needs_new_enclosure)
        self.assertTrue(dec3.apply_genetics)

    def test_island_profiles_tacano_pena_sorna_nublar(self) -> None:
        tacano = get_island_profile("IslaTacano")
        self.assertTrue(tacano.debt_recovery_mode)
        pena = get_island_profile("Pena")
        self.assertTrue(pena.storm_defense_required)
        self.assertLessEqual(pena.enclosure_radius_m, 30.0)
        sorna = get_island_profile("Sorna")
        self.assertTrue(sorna.wild_dino_capture)
        nublar = get_island_profile("Sandbox")
        self.assertEqual(nublar.island_id, "Nublar")


# ---------------------------------------------------------------------------
# 7. CampaignPhaseFSM 5-Phase, PerfectWorldArchitect, StrategicOptimizer & CLI
# ---------------------------------------------------------------------------


class TestCampaignPhase5AndPerfectWorld(unittest.TestCase):
    def test_5_phase_progression_into_perfect_world_and_island_openers(self) -> None:
        fsm = CampaignPhaseFSM(target_stars=5.0, perfect_world_enabled=True)
        fsm.completed_islands = list(CAMPAIGN_ISLAND_ORDER[:4])  # Matanceros..Pena done

        # Sorna early phase (remains in POSITIVE_CASHFLOW): wild uncontained dino -> acu_tranquilize
        w_sorna = _make_world(
            island_id="Sorna",
            cash=800_000.0,
            income_per_min=20_000.0,
            stars=1.5,
            dinosaurs=[
                {"id": "wild-1", "species": "Stegosaurus", "is_escaped": False, "is_sedated": False},
                {"id": "d-2", "species": "Triceratops"},
                {"id": "d-3", "species": "Struthiomimus"},
            ],
            buildings=[{"id": f"b-{i}", "type": "PowerStationSmall", "is_powered": True} for i in range(4)],
        )
        cmds_sorna = fsm.evaluate(w_sorna, now=1.0)
        self.assertTrue(any(c.type == "acu_tranquilize" and c.params["target_id"] == "wild-1" for c in cmds_sorna))

        # Reach 5.0 stars on Sorna -> transitions through ISLAND_SWITCH_READY -> PERFECT_WORLD
        w_sorna_5 = _make_world(
            island_id="Sorna",
            cash=3_000_000.0,
            income_per_min=80_000.0,
            stars=5.0,
            dinosaurs=[{"id": f"d-{i}", "species": "Triceratops"} for i in range(6)],
            buildings=[{"id": f"b-{i}", "type": "PowerStationSmall", "is_powered": True} for i in range(6)],
        )
        fsm.evaluate(w_sorna_5, now=5.0)
        self.assertEqual(fsm.phase, "PERFECT_WORLD")

        # Tacano debt recovery: cash < 0 -> demolish non-essential + sell junk/redundant fossils
        fsm_tac = CampaignPhaseFSM()
        w_tac = _make_world(
            island_id="Tacano",
            cash=-150_000.0,
            income_per_min=-5_000.0,
            buildings=[
                {"id": "ps-1", "type": "PowerStationSmall"},
                {"id": "shop-1", "type": "ClothesShop"},
            ],
            campaign={"junk_fossil_ids": [5], "redundant_fossil_ids": [6]},
        )
        cmds_tac = fsm_tac.evaluate(w_tac, now=2.0)
        self.assertTrue(any(c.type == "demolish" and c.params["target_id"] == "shop-1" for c in cmds_tac))
        self.assertFalse(any(c.type == "demolish" and c.params["target_id"] == "ps-1" for c in cmds_tac))
        self.assertTrue(any(c.type == "fossil_sell_junk" for c in cmds_tac))
        self.assertTrue(any(c.type == "fossil_sell_redundant" for c in cmds_tac))

        # Hazardous contract decline/cancel when rep >= 0.45
        w_contracts = _make_world(
            reputation={"ent": 0.60, "sci": 0.60, "sec": 0.60},
            campaign={
                "offered_contracts": [{"id": "m-off-bad", "division": "sec", "state": "offered", "title": "Combat fight dino"}],
                "active_contracts": [{"id": "m-act-bad", "division": "ent", "state": "active", "title": "Impossible no_shelter storm"}],
            },
        )
        cmds_con = fsm_tac.evaluate(w_contracts, now=20.0)
        self.assertTrue(any(c.type == "contract_decline" and c.params["mission_id"] == "m-off-bad" for c in cmds_con))
        self.assertTrue(any(c.type == "contract_cancel" and c.params["mission_id"] == "m-act-bad" for c in cmds_con))

    def test_perfect_world_architect_coverage_organic_enclosure_and_genetics(self) -> None:
        wm = _make_world(
            island_id="Nublar",
            cash=10_000_000.0,
            stars=5.0,
            ratings={"capacity": 0.80, "transport": 0.60, "dino_visibility": 0.90, "food": 0.98, "drink": 0.98, "fun": 0.98, "shopping": 0.98, "toilet": 0.98, "safety": 0.98},
            buildings=[
                {"id": "h1", "type": "HammondCreationLab", "is_hatchery": True, "is_operational": True, "is_powered": True, "hatchery_available_space": 3, "position": {"x": 0.0, "y": 0.0, "z": 0.0}},
            ],
            campaign={"viable_genomes": [{"species_id": "Brachiosaurus", "percentage": 100.0}]},
        )
        runner = SagaRunner(max_concurrent=2, world=wm)
        arch = PerfectWorldArchitect()
        profile = get_island_profile("Nublar")

        cmds = arch.evaluate(wm, runner, profile, now=10.0)
        # Should trigger monorail_loop (lowest deficit transport=0.60) + organic curved biome enclosure for Brachiosaurus
        self.assertTrue(runner.has_active("monorail_loop") or runner.has_active("build_enclosure"))
        self.assertGreater(len(cmds), 0)

        # Verify organic curved enclosure + biome brushes when transport >= 0.95
        wm2 = _make_world(
            island_id="Nublar",
            cash=10_000_000.0,
            stars=5.0,
            ratings={"capacity": 0.99, "transport": 0.99, "dino_visibility": 0.99, "food": 0.99, "drink": 0.99, "fun": 0.99, "shopping": 0.99, "toilet": 0.99, "safety": 0.99},
            buildings=[
                {"id": "h1", "type": "HammondCreationLab", "is_hatchery": True, "is_operational": True, "is_powered": True, "hatchery_available_space": 3, "position": {"x": 0.0, "y": 0.0, "z": 0.0}},
            ],
            campaign={"viable_genomes": [{"species_id": "Tyrannosaurus", "percentage": 100.0}]},
        )
        runner2 = SagaRunner(max_concurrent=2, world=wm2)
        arch2 = PerfectWorldArchitect()
        arch2.evaluate(wm2, runner2, profile, now=10.0)
        enc_saga = next(s for s in runner2._sagas.values() if s.kind == "build_enclosure")
        fence_steps = [st for st in enc_saga.steps if st.command.type == "fence_place"]
        brush_steps = [st for st in enc_saga.steps if st.command.type == "terrain_brush"]
        self.assertTrue(any(st.command.params.get("curve_offset_m", 0.0) != 0.0 for st in fence_steps))
        self.assertTrue(all(st.command.params.get("element_type") == "HeavySteelElectricFence" for st in fence_steps))
        brush_types = {st.command.params["brush_type"] for st in brush_steps}
        self.assertTrue({"water", "forest", "shrub", "smooth"}.issubset(brush_types))

        # When enclosure already exists for a social/aging species, emits genome_modify + hatchery_incubate
        wm3 = _make_world(
            island_id="Nublar",
            cash=10_000_000.0,
            stars=5.0,
            ratings={"capacity": 0.99, "transport": 0.99, "dino_visibility": 0.99, "food": 0.99, "drink": 0.99, "fun": 0.99, "shopping": 0.99, "toilet": 0.99, "safety": 0.99},
            buildings=[
                {"id": "h1", "type": "HammondCreationLab", "is_hatchery": True, "is_operational": True, "is_powered": True, "hatchery_available_space": 3, "position": {"x": 0.0, "y": 0.0, "z": 0.0}},
            ],
            dinosaurs=[{"id": "stego-1", "species": "Stegosaurus", "age": 60.0}],
            campaign={"viable_genomes": [{"species_id": "Stegosaurus", "percentage": 100.0}]},
        )
        wm3.register_enclosure("enc-stego", (20.0, 20.0), 45.0, species=["Stegosaurus"])
        runner3 = SagaRunner(max_concurrent=1, world=wm3)
        cmds3 = PerfectWorldArchitect().evaluate(wm3, runner3, profile, now=20.0)
        self.assertTrue(any(c.type == "genome_modify" and c.params["apply_cosmetic"] and c.params["apply_rating_genes"] for c in cmds3))
        self.assertTrue(any(c.type == "hatchery_incubate" and c.params["species_id"] == "Stegosaurus" for c in cmds3))

    def test_strategic_optimizer_connects_offline_buildings_and_cli_flags(self) -> None:
        wm = _make_world(
            buildings=[
                {"id": "ps-1", "type": "PowerStationSmall", "is_operational": True, "is_powered": True, "is_supplied": True, "position": {"x": -60.0, "y": 0.0, "z": -60.0}},
                {"id": "off-1", "type": "ExpeditionCentre", "is_operational": False, "is_powered": False, "is_supplied": False, "position": {"x": 50.0, "y": 0.0, "z": 50.0}},
            ],
            network_nodes=[
                {"id": "pn-1", "network": "Path", "position": {"x": -40.0, "y": 0.0, "z": -40.0}},
            ],
        )
        opt = StrategicOptimizer(eval_interval_sec=0.0)
        cmds = opt.evaluate(wm, now=10.0)
        self.assertTrue(opt.saga_runner.has_active("connect_building"))
        self.assertTrue(any(c.type in ("network_place", "build_place") for c in cmds))

        args = build_arg_parser().parse_args(["--probe-catalog", "--perfect-world", "--perfect-island", "Nublar"])
        self.assertTrue(args.probe_catalog)
        self.assertTrue(args.perfect_world)
        self.assertEqual(args.perfect_island, "Nublar")


# ---------------------------------------------------------------------------
# 8. Static Lua Syntax, Zero-Yield, Verified API & Command Coverage Audit
# ---------------------------------------------------------------------------


def _strip_lua_comments_and_strings(src: str) -> tuple[str, str]:
    out_nc: list[str] = []
    out_ncs: list[str] = []
    i = 0
    n = len(src)
    while i < n:
        if src[i : i + 2] == "--":
            m = re.match(r"--\[(=*)\[", src[i:])
            if m:
                eq = m.group(1)
                end = src.find(f"]{eq}]", i + len(m.group(0)))
                if end == -1:
                    break
                nl = src[i : end + 2 + len(eq)].count("\n")
                out_nc.append("\n" * nl)
                out_ncs.append("\n" * nl)
                i = end + 2 + len(eq)
                continue
            end = src.find("\n", i)
            if end == -1:
                break
            out_nc.append("\n")
            out_ncs.append("\n")
            i = end + 1
            continue
        m = re.match(r"\[(=*)\[", src[i:])
        if m:
            eq = m.group(1)
            end = src.find(f"]{eq}]", i + len(m.group(0)))
            if end == -1:
                break
            chunk = src[i : end + 2 + len(eq)]
            out_nc.append(chunk)
            out_ncs.append('""' + "\n" * chunk.count("\n"))
            i = end + 2 + len(eq)
            continue
        if src[i] in ('"', "'"):
            q = src[i]
            j = i + 1
            while j < n:
                if src[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if src[j] == q:
                    j += 1
                    break
                j += 1
            chunk = src[i:j]
            out_nc.append(chunk)
            out_ncs.append('""')
            i = j
            continue
        out_nc.append(src[i])
        out_ncs.append(src[i])
        i += 1
    return "".join(out_nc), "".join(out_ncs)


class TestLuaStaticAudit(unittest.TestCase):
    def test_lua_control_blocks_delimiters_and_zero_yield(self) -> None:
        for rel in (
            "mod/src/Managers/JurassicAIBridge.lua",
            "mod/src/Managers/JurassicAICommands.lua",
            "mod/src/Managers/JurassicAIBuilder.lua",
        ):
            src = (REPO_ROOT / rel).read_text(encoding="utf-8")
            _, ncs = _strip_lua_comments_and_strings(src)

            self.assertNotIn("coroutine.yield", ncs, msg=f"coroutine.yield found in {rel}")

            # Balanced (), {}, []
            stack: list[tuple[str, int]] = []
            pairs_map = {"(": ")", "{": "}", "[": "]"}
            closing = {v: k for k, v in pairs_map.items()}
            for line_no, line in enumerate(ncs.splitlines(), 1):
                for ch in line:
                    if ch in pairs_map:
                        stack.append((ch, line_no))
                    elif ch in closing:
                        self.assertTrue(
                            bool(stack) and stack[-1][0] == closing[ch],
                            msg=f"{rel}:{line_no} unmatched '{ch}' (stack={stack[-3:]})",
                        )
                        stack.pop()
            self.assertEqual(stack, [], msg=f"{rel} unclosed delimiters: {stack}")

            # Balanced function/if/for/while/do/repeat/until/end
            bstack: list[tuple[str, int]] = []
            expect_do = False
            for line_no, line in enumerate(ncs.splitlines(), 1):
                for m in re.finditer(r"(?<![.:])\b([A-Za-z_][A-Za-z0-9_]*)\b", line):
                    tok = m.group(1)
                    if tok in ("for", "while"):
                        bstack.append((tok, line_no))
                        expect_do = True
                    elif tok == "do":
                        if expect_do:
                            expect_do = False
                        else:
                            bstack.append(("do", line_no))
                    elif tok in ("if", "function", "repeat"):
                        bstack.append((tok, line_no))
                    elif tok == "end":
                        self.assertTrue(
                            bool(bstack) and bstack[-1][0] != "repeat",
                            msg=f"{rel}:{line_no} unexpected 'end' (stack={bstack[-5:]})",
                        )
                        bstack.pop()
                    elif tok == "until":
                        self.assertTrue(
                            bool(bstack) and bstack[-1][0] == "repeat",
                            msg=f"{rel}:{line_no} unexpected 'until'",
                        )
                        bstack.pop()
            self.assertEqual(bstack, [], msg=f"{rel} unclosed blocks: {bstack}")

    def test_lua_apis_match_verified_research_docs_and_cover_python_commands(self) -> None:
        docs_text = "\n".join(
            (REPO_ROOT / p).read_text(encoding="utf-8")
            for p in (
                "docs/research/01_auto_build.md",
                "docs/research/02_park_perception.md",
                "docs/research/03_campaign_systems.md",
            )
        )
        doc_tokens = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", docs_text))

        # Baseline live-verified pre-Phase-7 symbols present in docs/research/04 or live JWE1 runs
        baseline_verified = {
            "AddHatchlingByGenome",
            "AppendTask",
            "BindComplete",
            "BindParameter",
            "FindAvailableACUHelicopter",
            "FindAvailableRangerCar",
            "GetActiveStormCount",
            "GetAllBehaviourTags",
            "GetDinosaurs",
            "GetDiseaseTypeString",
            "GetFirstHatcheryWithAvailableSpace",
            "GetRealAge",
            "GetResultColumn",
            "GetSatisfactionLevels",
            "GetSpeciesID",
            "GetStormCount",
            "IsAnyHelicopterTranquillisingDinosaur",
            "IsDead",
            "IsDiseased",
            "IsFossilJunk",
            "IsReadyForResult",
            "ReleaseAllHatchlings",
            "SetAllVisitorSheltersPlayerOpened",
            "Step",
        }
        allowed_tokens = doc_tokens | baseline_verified

        bridge_src = (REPO_ROOT / "mod/src/Managers/JurassicAIBridge.lua").read_text(encoding="utf-8")
        commands_src = (REPO_ROOT / "mod/src/Managers/JurassicAICommands.lua").read_text(encoding="utf-8")
        builder_src = (REPO_ROOT / "mod/src/Managers/JurassicAIBuilder.lua").read_text(encoding="utf-8")

        all_local_methods: set[str] = set()
        for src in (bridge_src, commands_src, builder_src):
            nc, _ = _strip_lua_comments_and_strings(src)
            all_local_methods.update(
                m.split("=")[0].strip().lstrip(".")
                for m in re.findall(r"\.(?:_|[A-Za-z])[A-Za-z0-9_]*\s*=\s*function", nc)
            )

        for rel, src in (
            ("JurassicAIBridge.lua", bridge_src),
            ("JurassicAICommands.lua", commands_src),
            ("JurassicAIBuilder.lua", builder_src),
        ):
            nc, _ = _strip_lua_comments_and_strings(src)
            colon_calls = set(re.findall(r":([A-Za-z_][A-Za-z0-9_]*)\s*\(", nc))
            unknown = sorted(c for c in colon_calls if c not in allowed_tokens and c not in all_local_methods)
            self.assertEqual(unknown, [], msg=f"Unverified colon API calls in {rel}: {unknown}")

        # Verify every CommandType emitted by Python production code is handled in Lua
        emitted_cmds: set[str] = set()
        for py_file in (REPO_ROOT / "ai").rglob("*.py"):
            if "tests" in py_file.parts:
                continue
            text = py_file.read_text(encoding="utf-8")
            for m in re.finditer(r'type\s*=\s*"([a-z0-9_]+)"', text):
                emitted_cmds.add(m.group(1))

        self.assertGreaterEqual(len(emitted_cmds), 25)
        for cmd_type in sorted(emitted_cmds):
            self.assertTrue(
                f'"{cmd_type}"' in bridge_src or f'"{cmd_type}"' in commands_src or f'"{cmd_type}"' in builder_src,
                msg=f"Python-emitted command {cmd_type!r} is not handled in Lua!",
            )


if __name__ == "__main__":
    unittest.main()
