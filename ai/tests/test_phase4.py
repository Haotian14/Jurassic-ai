"""Comprehensive Phase 4 unit tests: Protocol v0.2, Watcher, WorldModel, TacticalExecutor, CampaignAutomation."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from ai.bridge.commands import CommandDispatcher
from ai.bridge.models import (
    CommandAck,
    CommandItem,
    CommandResult,
    DeltaFrame,
    FastFrame,
    MacroFrame,
    MapChunk,
)
from ai.bridge.watcher import LogStateWatcher
from ai.bridge.world_model import WorldModel
from ai.campaign.automation import CampaignAutomationController
from ai.emergency.fsm import EmergencyReflexFSM
from ai.tactical.executor import TacticalExecutor

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _sample_fast_payload(
    seq: int = 10,
    island_id: str = "Matanceros",
    cash: float = 1_500_000.0,
    storm_warning: bool = False,
    sabotage_active: bool = False,
    escaped: bool = False,
    dead: bool = False,
) -> dict:
    return {
        "schema_version": "0.2.0",
        "seq": seq,
        "timestamp_ms": 100000 + seq * 1000,
        "game_time_sec": float(seq),
        "island_id": island_id,
        "park": {"cash": cash, "shelters_open": False},
        "weather": {
            "state": "storm" if storm_warning else "clear",
            "storm_warning": storm_warning,
            "active_storm_count": 1 if storm_warning else 0,
            "total_storm_count": 1 if storm_warning else 0,
        },
        "sabotage": {
            "active": sabotage_active,
            "all_gates_open": False,
            "dino_poisoning": False,
            "power_failure": sabotage_active,
        },
        "dinosaurs": [
            {
                "id": "dino-1",
                "species": "Triceratops",
                "health": 0.0 if dead else 0.95,
                "comfort": 0.85,
                "food": 0.8,
                "water": 0.8,
                "is_dead": dead,
                "is_diseased": False,
                "is_sedated": False,
                "is_escaped": escaped,
                "is_panicking": False,
                "position": {"x": 10.0, "y": 1.0, "z": 20.0},
            }
        ],
    }


def _sample_delta_payload(seq: int = 5, broken_fence: bool = False) -> dict:
    fences = []
    if broken_fence:
        fences.append(
            {
                "id": "fence-42",
                "network": "Wall",
                "element_type": "connection",
                "is_under_repair": False,
                "position": {"x": 55.0, "y": 2.0, "z": -12.0},
            }
        )
    return {
        "schema_version": "0.2.0",
        "seq": seq,
        "buildings": [
            {
                "id": "bldg-1",
                "type": "PowerStationSmall",
                "is_powered": True,
                "is_damaged": False,
                "is_under_repair": False,
                "feeder_reserves": None,
                "is_hatchery": False,
                "hatchery_ready_count": 0,
                "position": {"x": 0.0, "y": 0.0, "z": 0.0},
            }
        ],
        "broken_fences": fences,
    }


def _sample_macro_payload(
    seq: int = 2,
    free_teams: int = 2,
    free_slots: int = 2,
    junk_ids: list[int] | None = None,
    extract_ids: list[int] | None = None,
    dead_ids: list[str] | None = None,
    dig_sites: list[str] | None = None,
    surge_count: int = 0,
) -> dict:
    return {
        "schema_version": "0.2.0",
        "seq": seq,
        "ratings": {
            "island_stars": 3.5,
            "dinosaur_stars": 3.8,
            "visitor_stars": 3.2,
            "dino_variety": 0.8,
            "dino_welfare": 0.95,
            "dino_visibility": 0.75,
            "safety": 0.9,
            "capacity": 0.85,
            "food": 0.7,
            "drink": 0.75,
            "fun": 0.65,
            "shopping": 0.6,
            "toilet": 0.8,
            "transport": 0.7,
        },
        "guests": {"total": 420, "capacity": 600},
        "power": {"actual_output": 60.0, "desired_usage": 42.0, "surge_count": surge_count},
        "reputation": {"ent": 0.5, "sci": 0.55, "sec": 0.48},
        "campaign": {
            "free_expedition_teams": free_teams,
            "free_extraction_slots": free_slots,
            "junk_fossil_ids": [101, 102] if junk_ids is None else junk_ids,
            "extractable_fossil_ids": [201, 202, 203] if extract_ids is None else extract_ids,
            "dead_dino_ids": [] if dead_ids is None else dead_ids,
            "unlocked_islands": ["Matanceros", "Muerta"],
            "available_dig_site_ids": ["MorrisonFormation", "HellCreek"] if dig_sites is None else dig_sites,
        },
    }


class TestProtocolSchemas(unittest.TestCase):
    def test_schemas_are_valid_json_and_contain_phase4_commands(self) -> None:
        state_schema = json.loads(
            (REPO_ROOT / "protocol" / "state.schema.json").read_text(encoding="utf-8")
        )
        cmd_schema = json.loads(
            (REPO_ROOT / "protocol" / "command.schema.json").read_text(encoding="utf-8")
        )
        self.assertEqual(
            state_schema["$schema"], "https://json-schema.org/draft/2020-12/schema"
        )
        self.assertEqual(
            cmd_schema["$schema"], "https://json-schema.org/draft/2020-12/schema"
        )

        cmd_types = set(cmd_schema["$defs"]["command_item"]["properties"]["type"]["enum"])
        expected_phase4 = {
            "expedition_start",
            "fossil_extract",
            "fossil_sell_junk",
            "research_start",
            "dino_remove_carcass",
            "dino_transport",
            "probe_buildable_map",
        }
        self.assertTrue(expected_phase4.issubset(cmd_types))


class TestLogStateWatcherV2(unittest.TestCase):
    def test_parses_all_v02_streams_and_v01_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "Jurassic World Evolution.log"
            fast = _sample_fast_payload(seq=10)
            delta = _sample_delta_payload(seq=5, broken_fence=True)
            macro = _sample_macro_payload(seq=2)
            map0 = {
                "schema_version": "0.2.0",
                "map_id": "m-1",
                "island_id": "Matanceros",
                "origin": {"x": 0.0, "y": 0.0, "z": 0.0},
                "size": {"x": 100.0, "y": 0.0, "z": 100.0},
                "step_m": 20,
                "cols": 4,
                "rows": 2,
                "chunk_index": 0,
                "total_chunks": 2,
                "row_start": 0,
                "row_data": ["..#X"],
            }
            map1 = {
                **map0,
                "chunk_index": 1,
                "row_start": 1,
                "row_data": ["...."],
            }
            ack = {
                "schema_version": "0.2.0",
                "kind": "command_ack",
                "batch_id": "b-1",
                "processed_at_ms": 12345,
                "results": [{"cmd_id": "c-1", "status": "ok"}],
            }
            legacy = {
                "schema_version": "0.1.0",
                "seq": 1,
                "timestamp_ms": 5000,
                "park": {"cash": 500000.0},
            }

            lines = [
                f"[12:00:00] [JURASSIC_AI_STATE] {json.dumps(legacy)}",
                f"[12:00:01] [JAI_FAST] {json.dumps(fast)}",
                f"[12:00:02] [JAI_DELTA] {json.dumps(delta)}",
                f"[12:00:03] [JAI_MACRO] {json.dumps(macro)}",
                f"[12:00:04] [JAI_MAP] {json.dumps(map0)}",
                f"[12:00:04] [JAI_MAP] {json.dumps(map1)}",
                f"[12:00:05] [JURASSIC_AI_ACK] {json.dumps(ack)}",
            ]
            log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

            watcher = LogStateWatcher(log_path=log_path)
            res = watcher.poll_frames()

            self.assertEqual(len(res.legacy_snapshots), 1)
            self.assertEqual(len(res.fast_frames), 1)
            self.assertEqual(len(res.delta_frames), 1)
            self.assertEqual(len(res.macro_frames), 1)
            self.assertEqual(len(res.map_chunks), 2)
            self.assertEqual(len(res.acks), 1)
            self.assertEqual(res.delta_frames[0].broken_fences[0].id, "fence-42")
            self.assertEqual(res.macro_frames[0].campaign.junk_fossil_ids, [101, 102])


class TestWorldModel(unittest.TestCase):
    def test_fuses_streams_and_reassembles_map(self) -> None:
        wm = WorldModel()
        wm.apply_fast(FastFrame.model_validate(_sample_fast_payload(seq=10)), now=10.0)
        wm.apply_delta(DeltaFrame.model_validate(_sample_delta_payload(seq=5, broken_fence=True)), now=10.5)
        wm.apply_macro(MacroFrame.model_validate(_sample_macro_payload(seq=2)), now=11.0)
        wm.apply_map_chunk(
            MapChunk.model_validate(
                {
                    "schema_version": "0.2.0",
                    "map_id": "m-1",
                    "island_id": "Matanceros",
                    "step_m": 20,
                    "cols": 4,
                    "rows": 2,
                    "chunk_index": 0,
                    "total_chunks": 2,
                    "row_start": 0,
                    "row_data": ["..#X"],
                }
            )
        )
        self.assertFalse(wm.buildable_map.is_complete)
        wm.apply_map_chunk(
            MapChunk.model_validate(
                {
                    "schema_version": "0.2.0",
                    "map_id": "m-1",
                    "island_id": "Matanceros",
                    "step_m": 20,
                    "cols": 4,
                    "rows": 2,
                    "chunk_index": 1,
                    "total_chunks": 2,
                    "row_start": 1,
                    "row_data": ["...."],
                }
            )
        )
        self.assertTrue(wm.buildable_map.is_complete)
        self.assertEqual(wm.buildable_map.rows, ["..#X", "...."])
        self.assertEqual(
            wm.buildable_map.cell_counts(), {"buildable": 6, "blocked": 1, "outside": 1}
        )

        snap = wm.to_snapshot()
        self.assertIsNotNone(snap)
        assert snap is not None
        self.assertEqual(snap.seq, 10)
        self.assertEqual(snap.park.star_rating, 3.5)
        self.assertEqual(snap.park.guest_count, 420)
        self.assertEqual(len(snap.buildings), 1)
        self.assertEqual(len(snap.broken_fences), 1)
        self.assertEqual(wm.defcon, "DEFCON_GREEN")

    def test_resets_on_seq_drop_and_island_switch(self) -> None:
        wm = WorldModel()
        wm.apply_fast(FastFrame.model_validate(_sample_fast_payload(seq=50, island_id="Matanceros")), now=10.0)
        wm.apply_delta(DeltaFrame.model_validate(_sample_delta_payload(seq=25)), now=10.0)
        wm.reserve_cash("exp-1", 100_000.0)
        self.assertEqual(len(wm.buildings), 1)

        # Simulate game restart (seq drops from 50 -> 1)
        wm.apply_fast(FastFrame.model_validate(_sample_fast_payload(seq=1, island_id="Matanceros")), now=20.0)
        self.assertEqual(len(wm.buildings), 0)
        self.assertEqual(wm.total_reserved_cash, 0.0)

        # Simulate island switch (Matanceros -> Muerta even with higher seq)
        wm.apply_delta(DeltaFrame.model_validate(_sample_delta_payload(seq=2)), now=21.0)
        wm.apply_fast(FastFrame.model_validate(_sample_fast_payload(seq=5, island_id="Muerta")), now=22.0)
        self.assertEqual(wm.island_id, "Muerta")
        self.assertEqual(len(wm.buildings), 0)

    def test_defcon_transitions_and_reservations(self) -> None:
        wm = WorldModel()
        wm.apply_fast(FastFrame.model_validate(_sample_fast_payload(seq=1, storm_warning=True)), now=1.0)
        self.assertEqual(wm.defcon, "DEFCON_RED")

        wm.apply_fast(FastFrame.model_validate(_sample_fast_payload(seq=2, storm_warning=False)), now=2.0)
        self.assertEqual(wm.defcon, "DEFCON_GREEN")

        wm.apply_fast(FastFrame.model_validate(_sample_fast_payload(seq=3, escaped=True)), now=3.0)
        self.assertEqual(wm.defcon, "DEFCON_RED")

        wm.reserve_cash("b-1", 200_000.0)
        self.assertAlmostEqual(wm.available_capex(250_000.0), 1_050_000.0)
        wm.release_cash("b-1")
        self.assertAlmostEqual(wm.available_capex(250_000.0), 1_250_000.0)

        wm.reserve_target("acu:dino-1", ttl_sec=5.0, now=10.0)
        self.assertTrue(wm.is_target_reserved("acu:dino-1", now=12.0))
        self.assertFalse(wm.is_target_reserved("acu:dino-1", now=15.0))


class TestTacticalExecutor(unittest.TestCase):
    def test_p0_preemption_requeues_non_emergency(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            dispatcher = CommandDispatcher(Path(tmpdir) / "command.json")
            wm = WorldModel()
            wm.apply_fast(FastFrame.model_validate(_sample_fast_payload(seq=10)), now=0.0)
            executor = TacticalExecutor(dispatcher=dispatcher, world_model=wm)

            low_cmd = CommandItem(
                cmd_id="exp-1",
                type="expedition_start",
                priority="low",
                params={"site_id": "MorrisonFormation"},
            )
            executor.enqueue(low_cmd, now=1.0)
            b1 = executor.tick(now=1.0)
            self.assertIsNotNone(b1)
            assert b1 is not None
            self.assertEqual([c.type for c in b1.commands], ["expedition_start"])

            # While b1 is still in flight, P0 emergency arrives -> preempts immediately
            p0_cmd = CommandItem(
                cmd_id="shelter-1",
                type="shelter_open_all",
                priority="emergency",
                params={},
            )
            executor.enqueue(p0_cmd, now=1.2)
            b2 = executor.tick(now=1.2)
            self.assertIsNotNone(b2)
            assert b2 is not None
            self.assertNotEqual(b1.batch_id, b2.batch_id)
            self.assertEqual(b2.commands[0].type, "shelter_open_all")
            self.assertEqual(executor.preemption_count, 1)
            # Re-queued low_cmd is also preserved (included after P0 in b2 or pending)
            types_in_b2 = [c.type for c in b2.commands]
            self.assertIn("expedition_start", types_in_b2)

    def test_exponential_backoff_on_vehicle_busy(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            dispatcher = CommandDispatcher(Path(tmpdir) / "command.json")
            executor = TacticalExecutor(dispatcher=dispatcher)

            cmd = CommandItem(
                cmd_id="acu-1",
                type="acu_tranquilize",
                priority="emergency",
                params={"target_id": "dino-1"},
            )
            executor.enqueue(cmd, now=10.0)

            expected_delays = [3.0, 6.0, 12.0]
            t = 10.0
            for delay in expected_delays:
                batch = executor.tick(now=t)
                self.assertIsNotNone(batch)
                assert batch is not None
                sent_cmd_id = batch.commands[0].cmd_id
                executor.handle_ack(
                    CommandAck(
                        batch_id=batch.batch_id,
                        processed_at_ms=int(t * 1000),
                        results=[
                            CommandResult(
                                cmd_id=sent_cmd_id,
                                status="rejected",
                                error_code="NO_ACU_AVAILABLE",
                            )
                        ],
                    ),
                    now=t,
                )
                # Not ready before delay elapses
                self.assertIsNone(executor.tick(now=t + delay - 0.1))
                t += delay

            # Ready right at 12.0s after third rejection
            final_batch = executor.tick(now=t)
            self.assertIsNotNone(final_batch)

    def test_circuit_breaker_on_unsupported(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            dispatcher = CommandDispatcher(Path(tmpdir) / "command.json")
            executor = TacticalExecutor(dispatcher=dispatcher)

            cmd = CommandItem(
                cmd_id="build-1",
                type="build_place",
                priority="normal",
                params={"building_type": "Hotel"},
            )
            self.assertTrue(executor.enqueue(cmd, now=1.0))
            batch = executor.tick(now=1.0)
            assert batch is not None

            executor.handle_ack(
                CommandAck(
                    batch_id=batch.batch_id,
                    processed_at_ms=1000,
                    results=[
                        CommandResult(
                            cmd_id=cmd.cmd_id,
                            status="unsupported",
                            error_code="NOT_IMPLEMENTED",
                        )
                    ],
                ),
                now=1.5,
            )

            self.assertTrue(executor.is_circuit_broken("build_place"))
            # Subsequent enqueues of build_place are rejected by circuit breaker
            cmd2 = CommandItem(
                cmd_id="build-2",
                type="build_place",
                priority="normal",
                params={"building_type": "Hotel"},
            )
            self.assertFalse(executor.enqueue(cmd2, now=2.0))


class TestCampaignAutomationController(unittest.TestCase):
    def test_schedules_carcass_junk_extract_and_expedition_in_defcon_green(self) -> None:
        wm = WorldModel()
        wm.apply_fast(FastFrame.model_validate(_sample_fast_payload(seq=1, cash=1_000_000.0)), now=10.0)
        wm.apply_macro(
            MacroFrame.model_validate(
                _sample_macro_payload(
                    seq=1,
                    free_teams=1,
                    free_slots=2,
                    junk_ids=[101, 102],
                    extract_ids=[201, 202, 203],
                    dead_ids=["dino-dead-9"],
                    dig_sites=["MorrisonFormation"],
                )
            ),
            now=10.0,
        )

        ctrl = CampaignAutomationController(emergency_cash_floor=250_000.0)
        cmds = ctrl.evaluate(wm, now=10.0)

        by_type: dict[str, list[CommandItem]] = {}
        for c in cmds:
            by_type.setdefault(c.type, []).append(c)

        self.assertEqual(len(by_type.get("dino_remove_carcass", [])), 1)
        self.assertEqual(by_type["dino_remove_carcass"][0].params["target_id"], "dino-dead-9")
        self.assertEqual(len(by_type.get("fossil_sell_junk", [])), 2)
        self.assertEqual(len(by_type.get("fossil_extract", [])), 2)  # capped by free_slots=2
        self.assertEqual(len(by_type.get("expedition_start", [])), 1)
        self.assertEqual(by_type["expedition_start"][0].params["site_id"], "MorrisonFormation")

    def test_pauses_capex_during_defcon_red(self) -> None:
        wm = WorldModel()
        wm.apply_fast(
            FastFrame.model_validate(
                _sample_fast_payload(seq=1, cash=1_000_000.0, storm_warning=True)
            ),
            now=10.0,
        )
        wm.apply_macro(
            MacroFrame.model_validate(
                _sample_macro_payload(
                    seq=1,
                    free_teams=2,
                    free_slots=2,
                    junk_ids=[101],
                    extract_ids=[201],
                    dead_ids=["dino-dead-1"],
                    dig_sites=["MorrisonFormation"],
                )
            ),
            now=10.0,
        )
        self.assertEqual(wm.defcon, "DEFCON_RED")

        ctrl = CampaignAutomationController()
        cmds = ctrl.evaluate(wm, now=10.0)
        cmd_types = {c.type for c in cmds}

        # CapEx actions MUST be paused in DEFCON_RED
        self.assertNotIn("fossil_extract", cmd_types)
        self.assertNotIn("expedition_start", cmd_types)
        # Zero-CapEx hygiene & cash-positive junk sales still allowed
        self.assertIn("dino_remove_carcass", cmd_types)
        self.assertIn("fossil_sell_junk", cmd_types)

    def test_respects_emergency_cash_floor(self) -> None:
        wm = WorldModel()
        wm.apply_fast(
            FastFrame.model_validate(_sample_fast_payload(seq=1, cash=200_000.0)),
            now=10.0,
        )
        wm.apply_macro(
            MacroFrame.model_validate(
                _sample_macro_payload(
                    seq=1,
                    free_teams=2,
                    free_slots=2,
                    junk_ids=[],
                    extract_ids=[201],
                    dig_sites=["MorrisonFormation"],
                )
            ),
            now=10.0,
        )
        ctrl = CampaignAutomationController(emergency_cash_floor=250_000.0)
        cmds = ctrl.evaluate(wm, now=10.0)
        self.assertEqual(cmds, [])


class TestEmergencyBrokenFenceAndClosedLoop(unittest.TestCase):
    def test_fsm_repairs_broken_fence_from_delta_frame(self) -> None:
        wm = WorldModel()
        wm.apply_fast(FastFrame.model_validate(_sample_fast_payload(seq=1)), now=10.0)
        wm.apply_delta(
            DeltaFrame.model_validate(_sample_delta_payload(seq=1, broken_fence=True)),
            now=10.0,
        )
        snap = wm.to_snapshot()
        assert snap is not None

        fsm = EmergencyReflexFSM()
        cmds = fsm.evaluate(snap, now=10.0)
        self.assertEqual(len(cmds), 1)
        self.assertEqual(cmds[0].type, "ranger_repair")
        self.assertEqual(cmds[0].params["target_id"], "fence-42")


if __name__ == "__main__":
    unittest.main()
