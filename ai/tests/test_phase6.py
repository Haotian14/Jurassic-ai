"""Comprehensive Phase 6 unit tests: CampaignPhaseFSM, Anti-Sabotage Balancer, Island Switch, Checkpointing & Real Network IDs."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from ai.bridge.models import (
    CommandBatch,
    CommandItem,
    DeltaFrame,
    FastFrame,
    MacroFrame,
)
from ai.bridge.world_model import WorldModel
from ai.campaign.phase_fsm import CampaignPhaseFSM
from ai.layout.solver import (
    DEFAULT_NETWORK_ELEMENTS,
    DEFAULT_PATH_ELEMENT,
    DEFAULT_POWER_ELEMENT,
    DEFAULT_WALL_ELEMENT,
    IndustrialLayoutSolver,
)
from ai.main import build_arg_parser
from ai.optimizer.planner import plan_cohabitation_park

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _build_world(
    island_id: str = "Matanceros",
    cash: float = 1_500_000.0,
    income_per_min: float = 50_000.0,
    stars: float = 3.0,
    dino_count: int = 4,
    bldg_count: int = 4,
    storm_warning: bool = False,
    rep_ent: float = 0.5,
    rep_sci: float = 0.5,
    rep_sec: float = 0.5,
    offered_contracts: list[dict] | None = None,
    active_contracts: list[dict] | None = None,
    completed_contracts: list[dict] | None = None,
    unlocked_islands: list[str] | None = None,
) -> WorldModel:
    wm = WorldModel()
    dinos = [
        {"id": f"d-{i}", "species": "Triceratops", "health": 1.0, "comfort": 0.9}
        for i in range(dino_count)
    ]
    bldgs = [
        {"id": f"b-{i}", "type": "PowerStationSmall", "is_powered": True}
        for i in range(bldg_count)
    ]
    wm.apply_fast(
        FastFrame.model_validate(
            {
                "schema_version": "0.2.0",
                "seq": 10,
                "timestamp_ms": 110000,
                "island_id": island_id,
                "park": {
                    "cash": cash,
                    "income_per_min": income_per_min,
                    "star_rating": stars,
                },
                "weather": {
                    "state": "storm" if storm_warning else "clear",
                    "storm_warning": storm_warning,
                    "active_storm_count": 1 if storm_warning else 0,
                },
                "dinosaurs": dinos,
            }
        ),
        now=10.0,
    )
    wm.apply_delta(
        DeltaFrame.model_validate(
            {
                "schema_version": "0.2.0",
                "seq": 5,
                "buildings": bldgs,
                "broken_fences": [],
            }
        ),
        now=10.0,
    )
    wm.apply_macro(
        MacroFrame.model_validate(
            {
                "schema_version": "0.2.0",
                "seq": 2,
                "ratings": {"island_stars": stars},
                "reputation": {"ent": rep_ent, "sci": rep_sci, "sec": rep_sec},
                "campaign": {
                    "unlocked_islands": unlocked_islands if unlocked_islands is not None else ["Matanceros", "Muerta"],
                    "offered_contracts": offered_contracts or [],
                    "active_contracts": active_contracts or [],
                    "completed_contracts": completed_contracts or [],
                },
            }
        ),
        now=10.0,
    )
    return wm


class TestProtocolPhase6(unittest.TestCase):
    def test_schemas_and_models_include_phase6_commands_and_contracts(self) -> None:
        cmd_schema = json.loads(
            (REPO_ROOT / "protocol" / "command.schema.json").read_text(encoding="utf-8")
        )
        state_schema = json.loads(
            (REPO_ROOT / "protocol" / "state.schema.json").read_text(encoding="utf-8")
        )

        enum_types = set(cmd_schema["$defs"]["command_item"]["properties"]["type"]["enum"])
        for cmd_type in ("contract_request", "contract_accept", "contract_collect", "island_switch"):
            self.assertIn(cmd_type, enum_types)

        camp_props = state_schema["$defs"]["macro_frame"]["properties"]["campaign"]["properties"]
        for field_name in ("offered_contracts", "active_contracts", "completed_contracts"):
            self.assertIn(field_name, camp_props)

        batch = CommandBatch(
            batch_id="p6-batch",
            issued_at_ms=2000,
            commands=[
                CommandItem(cmd_id="c1", type="contract_request", priority="normal", params={"division": "sec"}),
                CommandItem(cmd_id="c2", type="contract_accept", priority="normal", params={"mission_id": "m-1"}),
                CommandItem(cmd_id="c3", type="contract_collect", priority="high", params={"mission_id": "m-2"}),
                CommandItem(cmd_id="c4", type="island_switch", priority="low", params={"island_id": "Muerta"}),
            ],
        )
        self.assertEqual(len(batch.commands), 4)


class TestRealNetworkElementIDs(unittest.TestCase):
    def test_solver_uses_live_captured_jwe1_element_ids(self) -> None:
        self.assertEqual(DEFAULT_WALL_ELEMENT, "WireElement")
        self.assertEqual(DEFAULT_POWER_ELEMENT, "PylonElement")
        self.assertEqual(DEFAULT_PATH_ELEMENT, "FlatFancyPathElement")
        self.assertEqual(
            DEFAULT_NETWORK_ELEMENTS,
            {"Wall": "WireElement", "Power": "PylonElement", "Path": "FlatFancyPathElement"},
        )

        enclosures = plan_cohabitation_park(target_rating=1500, budget=5_000_000, max_enclosures=2)
        bp = IndustrialLayoutSolver().solve(enclosures)
        self.assertGreater(len(bp.fences), 0)
        for seg in bp.fences:
            self.assertEqual(seg.fence_type, "WireElement")
        fence_cmds = [c for c in bp.to_commands() if c.type == "fence_place"]
        self.assertTrue(all(c.params["element_type"] == "WireElement" for c in fence_cmds))


class TestCampaignPhaseFSM(unittest.TestCase):
    def test_phase_transitions_and_austerity_fallback(self) -> None:
        fsm = CampaignPhaseFSM(target_stars=5.0)
        self.assertEqual(fsm.phase, "BOOTSTRAP")

        # Still BOOTSTRAP when < 3 dinos
        w0 = _build_world(cash=400_000.0, income_per_min=10_000.0, stars=0.5, dino_count=1, bldg_count=2)
        fsm.evaluate(w0, now=1.0)
        self.assertEqual(fsm.phase, "BOOTSTRAP")

        # BOOTSTRAP -> POSITIVE_CASHFLOW
        w1 = _build_world(cash=600_000.0, income_per_min=20_000.0, stars=1.5, dino_count=4, bldg_count=4)
        fsm.evaluate(w1, now=2.0)
        self.assertEqual(fsm.phase, "POSITIVE_CASHFLOW")

        # POSITIVE_CASHFLOW -> FIVE_STAR_EXPANSION
        w2 = _build_world(cash=1_500_000.0, income_per_min=45_000.0, stars=2.5, dino_count=6, bldg_count=8)
        fsm.evaluate(w2, now=3.0)
        self.assertEqual(fsm.phase, "FIVE_STAR_EXPANSION")

        # Austerity fallback: FIVE_STAR_EXPANSION -> POSITIVE_CASHFLOW
        w_austere = _build_world(cash=200_000.0, income_per_min=-15_000.0, stars=2.5, dino_count=6, bldg_count=8)
        fsm.evaluate(w_austere, now=4.0)
        self.assertEqual(fsm.phase, "POSITIVE_CASHFLOW")

        # Back to FIVE_STAR_EXPANSION -> ISLAND_SWITCH_READY at 5.0 stars
        w5 = _build_world(cash=3_000_000.0, income_per_min=80_000.0, stars=5.0, dino_count=10, bldg_count=12)
        fsm.evaluate(w5, now=5.0)
        self.assertEqual(fsm.phase, "ISLAND_SWITCH_READY")

    def test_anti_sabotage_collect_request_and_accept_contracts(self) -> None:
        fsm = CampaignPhaseFSM(target_stars=5.0)

        # 1. Completed contract -> contract_collect; low sec rep (0.18 < 0.25) & no contracts -> contract_request("sec")
        w_low_sec = _build_world(
            rep_ent=0.55,
            rep_sci=0.50,
            rep_sec=0.18,
            completed_contracts=[{"id": "m-done-1", "division": "ent", "state": "completed"}],
        )
        cmds = fsm.evaluate(w_low_sec, now=10.0)
        types = {c.type: c.params for c in cmds}
        self.assertEqual(types["contract_collect"], {"mission_id": "m-done-1"})
        self.assertEqual(types["contract_request"], {"division": "sec"})

        # 2. Spread > 0.30 (ent=0.80, sci=0.40) with safe offered sci contract -> contract_accept
        w_spread = _build_world(
            rep_ent=0.80,
            rep_sci=0.40,
            rep_sec=0.65,
            offered_contracts=[
                {"id": "m-bad", "division": "sci", "state": "offered", "title": "Combat fight dino"},
                {"id": "m-good", "division": "Science", "state": "offered", "title": "Reach 80% genome"},
            ],
        )
        cmds2 = fsm.evaluate(w_spread, now=30.0)
        self.assertEqual(len(cmds2), 1)
        self.assertEqual(cmds2[0].type, "contract_accept")
        self.assertEqual(cmds2[0].params["mission_id"], "m-good")

    def test_island_switch_triggers_at_target_stars_in_defcon_green_only(self) -> None:
        fsm = CampaignPhaseFSM(target_stars=5.0)

        # DEFCON_RED blocks island_switch even at 5.0 stars
        w_red = _build_world(
            island_id="Matanceros",
            stars=5.0,
            storm_warning=True,
            unlocked_islands=["Matanceros", "Muerta"],
        )
        cmds_red = fsm.evaluate(w_red, now=10.0)
        self.assertFalse(any(c.type == "island_switch" for c in cmds_red))

        # DEFCON_GREEN at 5.0 stars with Muerta unlocked -> emits island_switch("Muerta")
        w_green = _build_world(
            island_id="Matanceros",
            stars=5.0,
            storm_warning=False,
            unlocked_islands=["Matanceros", "Muerta"],
        )
        cmds_green = fsm.evaluate(w_green, now=20.0)
        switch_cmds = [c for c in cmds_green if c.type == "island_switch"]
        self.assertEqual(len(switch_cmds), 1)
        self.assertEqual(switch_cmds[0].params["island_id"], "Muerta")
        self.assertIn("Matanceros", fsm.completed_islands)

    def test_checkpoint_save_and_load_across_restarts(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ckpt_path = Path(tmpdir) / "checkpoint.json"
            fsm1 = CampaignPhaseFSM(target_stars=5.0, checkpoint_path=ckpt_path)

            w = _build_world(
                island_id="Matanceros",
                cash=2_000_000.0,
                income_per_min=60_000.0,
                stars=5.0,
                unlocked_islands=["Matanceros", "Muerta"],
            )
            fsm1.evaluate(w, now=10.0)
            self.assertTrue(ckpt_path.exists())

            # Simulate process crash/restart: create new FSM pointing at same checkpoint
            fsm2 = CampaignPhaseFSM(target_stars=5.0, checkpoint_path=ckpt_path)
            self.assertEqual(fsm2.current_island, "Matanceros")
            self.assertEqual(fsm2.phase, "ISLAND_SWITCH_READY")
            self.assertEqual(fsm2.island_star_high_water.get("Matanceros"), 5.0)
            self.assertIn("Matanceros", fsm2.completed_islands)


class TestPhase6CLI(unittest.TestCase):
    def test_switch_island_arg(self) -> None:
        parser = build_arg_parser()
        args = parser.parse_args(["--switch-island", "Muerta"])
        self.assertEqual(args.switch_island, "Muerta")


if __name__ == "__main__":
    unittest.main()
