"""Regression tests for full-auto edge cases: connection deadlock guards, hatchery matching & enclosure persistence."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from ai.bridge.models import (
    BuildingState,
    CampaignState,
    CommandAck,
    CommandResult,
    DeltaFrame,
    DinosaurState,
    FastFrame,
    MacroFrame,
    PowerState,
    RatingsState,
    Vec3,
)
from ai.bridge.world_model import BuildableMap, WorldModel
from ai.campaign.phase_fsm import CampaignPhaseFSM
from ai.strategic.optimizer import ESSENTIAL_OPS_BUILDINGS, StrategicOptimizer
from ai.tactical.sagas import SagaRunner


def _make_world(
    *buildings: BuildingState,
    dinosaurs: list[DinosaurState] | None = None,
    cash: float = 2_000_000.0,
    island_id: str = "Matanceros",
    genomes: dict[str, float] | None = None,
) -> WorldModel:
    wm = WorldModel()
    wm.apply_fast(
        FastFrame(
            seq=1,
            timestamp_ms=1000,
            island_id=island_id,
            park={"cash": cash},
            weather={"storm_warning": False},
            dinosaurs=dinosaurs or [],
        )
    )
    wm.apply_delta(DeltaFrame(seq=1, buildings=list(buildings)))
    wm.apply_macro(
        MacroFrame(
            seq=1,
            ratings=RatingsState(
                island_stars=1.0,
                food=0.9,
                drink=0.9,
                fun=0.9,
                shopping=0.9,
                toilet=0.9,
                safety=0.9,
                capacity=0.9,
                dino_visibility=0.9,
                transport=0.9,
            ),
            power=PowerState(total_output=120.0, actual_output=40.0, desired_usage=40.0),
            campaign=CampaignState(genomes=genomes or {"Struthiomimus": 1.0, "Triceratops": 1.0}),
        )
    )
    wm.buildable_map = BuildableMap(
        origin=Vec3(x=0.0, y=0.0, z=0.0),
        size=Vec3(x=300.0, y=0.0, z=300.0),
        step_m=20.0,
        cols=15,
        total_rows=15,
        total_chunks=1,
        chunks={0: ["." * 15] * 15},
    )
    return wm


def _all_ops_buildings() -> list[BuildingState]:
    return [
        BuildingState(
            id=f"ops-{i}",
            type=btype,
            is_complete=True,
            is_operational=True,
            is_powered=True,
            is_supplied=True,
            position=Vec3(x=20.0 + i * 25.0, y=0.0, z=20.0),
        )
        for i, btype in enumerate(ESSENTIAL_OPS_BUILDINGS)
    ]


@pytest.mark.parametrize(
    "flag_name,flag_val",
    [
        ("is_complete", False),
        ("is_damaged", True),
        ("is_surging", True),
        ("is_sabotaged", True),
        ("is_under_repair", True),
        ("is_turned_off", True),
    ],
)
def test_constructing_emergency_or_switched_off_building_skips_connection_saga(
    flag_name: str, flag_val: bool
) -> None:
    target = BuildingState(
        id="b-special",
        type="ExpeditionCentre",
        is_operational=False,
        is_supplied=False,
        is_powered=False,
        position=Vec3(x=120.0, y=0.0, z=120.0),
        **{flag_name: flag_val},
    )
    power = BuildingState(
        id="pwr-1",
        type="PowerStationSmall",
        is_complete=True,
        is_operational=True,
        is_powered=True,
        is_supplied=True,
        position=Vec3(x=40.0, y=0.0, z=40.0),
    )
    wm = _make_world(target, power)
    opt = StrategicOptimizer(eval_interval_sec=0.0)

    cmds = opt.evaluate(wm, now=10.0)
    assert all(c.type != "network_place" for c in cmds)
    assert not opt.saga_runner.has_active("connect_building")


def test_offline_connection_retry_limit_and_recovery_reset() -> None:
    offline = BuildingState(
        id="b-off",
        type="ExpeditionCentre",
        is_complete=True,
        is_operational=False,
        is_supplied=False,
        is_powered=True,
        position=Vec3(x=120.0, y=0.0, z=120.0),
    )
    anchor = BuildingState(
        id="b-ok",
        type="PowerStationSmall",
        is_complete=True,
        is_operational=True,
        is_supplied=True,
        is_powered=True,
        position=Vec3(x=60.0, y=0.0, z=60.0),
    )
    wm = _make_world(offline, anchor)
    runner = SagaRunner(world=wm, max_step_retries=0)
    opt = StrategicOptimizer(
        eval_interval_sec=0.0,
        build_cooldown_sec=10.0,
        max_connection_attempts=2,
        saga_runner=runner,
    )

    # Attempt 1
    cmds1 = opt.evaluate(wm, now=10.0)
    assert cmds1 and cmds1[0].type == "network_place"
    runner.handle_ack(
        CommandAck(
            batch_id="b1",
            processed_at_ms=1000,
            results=[CommandResult(cmd_id=cmds1[0].cmd_id, status="rejected", error_code="BUILD_FAILED")],
        )
    )

    # Attempt 2 (after cooldown)
    cmds2 = opt.evaluate(wm, now=25.0)
    assert cmds2 and cmds2[0].type == "network_place"
    runner.handle_ack(
        CommandAck(
            batch_id="b2",
            processed_at_ms=2000,
            results=[CommandResult(cmd_id=cmds2[0].cmd_id, status="rejected", error_code="BUILD_FAILED")],
        )
    )

    # Attempt 3: cap reached -> stops retrying connection and moves on to missing ops building
    cmds3 = opt.evaluate(wm, now=40.0)
    assert cmds3 and cmds3[0].type == "build_place"
    assert cmds3[0].params["building_type"] == "Laboratory"

    # Building recovers -> retry counter resets
    offline.is_operational = True
    offline.is_supplied = True
    opt.evaluate(wm, now=50.0)

    # Goes offline again -> connection saga is allowed again
    offline.is_operational = False
    offline.is_supplied = False
    cmds4 = opt.evaluate(wm, now=70.0)
    assert cmds4 and cmds4[0].type == "network_place"


def test_infer_existing_enclosure_reuses_starter_hatchery_instead_of_building_new() -> None:
    hatch = BuildingState(
        id="h-starter",
        type="HammondCreationLab",
        is_hatchery=True,
        hatchery_id="h-starter",
        hatchery_available_space=2,
        is_complete=True,
        is_operational=True,
        is_powered=True,
        is_supplied=True,
        position=Vec3(x=100.0, y=0.0, z=100.0),
    )
    feeder = BuildingState(
        id="f-starter",
        type="HerbivoreFeeder",
        is_complete=True,
        is_operational=True,
        is_powered=True,
        is_supplied=True,
        position=Vec3(x=120.0, y=0.0, z=100.0),
    )
    wm = _make_world(*_all_ops_buildings(), hatch, feeder)
    assert wm.enclosures == {}

    opt = StrategicOptimizer(eval_interval_sec=0.0)
    cmds = opt.evaluate(wm, now=10.0)

    assert "INFERRED-h-starter" in wm.enclosures
    assert cmds and cmds[-1].type == "hatchery_incubate"
    assert cmds[-1].params["hatchery_id"] == "h-starter"


def test_hatchery_matches_target_enclosure_and_blocks_cross_enclosure_spawn() -> None:
    h_herb = BuildingState(
        id="h-herb",
        type="HammondCreationLab",
        is_hatchery=True,
        hatchery_id="h-herb",
        hatchery_available_space=2,
        is_complete=True,
        is_operational=True,
        is_powered=True,
        is_supplied=True,
        position=Vec3(x=60.0, y=0.0, z=60.0),
    )
    h_carn = BuildingState(
        id="h-carn",
        type="HammondCreationLab",
        is_hatchery=True,
        hatchery_id="h-carn",
        hatchery_available_space=2,
        is_complete=True,
        is_operational=True,
        is_powered=True,
        is_supplied=True,
        position=Vec3(x=240.0, y=0.0, z=240.0),
    )
    wm = _make_world(h_herb, h_carn)
    wm.register_enclosure("ENC-HERB", centroid=(60.0, 60.0), radius_m=40.0, theme="Herbivore")
    wm.register_enclosure("ENC-CARN", centroid=(240.0, 240.0), radius_m=40.0, theme="Carnivore")

    assert StrategicOptimizer._find_ready_hatchery(wm, target_enclosure_id="ENC-CARN") == "h-carn"
    assert StrategicOptimizer._find_ready_hatchery(wm, target_enclosure_id="ENC-HERB") == "h-herb"

    # If ENC-HERB's hatchery is full, do NOT fall back to ENC-CARN's hatchery!
    h_herb.hatchery_available_space = 0
    assert StrategicOptimizer._find_ready_hatchery(wm, target_enclosure_id="ENC-HERB") is None


def test_campaign_phase_fsm_persists_and_restores_enclosures_in_checkpoint() -> None:
    with TemporaryDirectory() as tmp:
        ckpt = Path(tmp) / "checkpoint.json"
        wm1 = _make_world(*_all_ops_buildings())
        wm1.register_enclosure(
            "ENC-1",
            centroid=(80.0, 90.0),
            radius_m=42.0,
            theme="Herbivore",
            species=["Triceratops"],
            hatchery_id="h-1",
        )
        fsm1 = CampaignPhaseFSM(checkpoint_path=ckpt)
        fsm1.evaluate(wm1, now=10.0)
        assert ckpt.exists()

        # Simulate process restart with fresh WorldModel & CampaignPhaseFSM
        wm2 = _make_world(*_all_ops_buildings())
        assert wm2.enclosures == {}
        fsm2 = CampaignPhaseFSM(checkpoint_path=ckpt)
        fsm2.evaluate(wm2, now=20.0)

        assert "ENC-1" in wm2.enclosures
        assert wm2.enclosures["ENC-1"]["centroid"] == (80.0, 90.0)
        assert wm2.enclosures["ENC-1"]["hatchery_id"] == "h-1"
        assert wm2.enclosures["ENC-1"]["species"] == ["Triceratops"]


def test_tutorial_progression_places_hatchery_incubates_and_releases_before_ops() -> None:
    from ai.bridge.models import TutorialPlacementBox

    wm = _make_world()
    wm.apply_macro(
        MacroFrame(
            seq=2,
            power=PowerState(total_output=60.0, actual_output=20.0, desired_usage=20.0),
            campaign=CampaignState(
                in_tutorial=True,
                tutorial_mission_id="TutorialMission1",
                tutorial_placement_boxes=[TutorialPlacementBox(x=-420.0, y=-53.0, z=45.0, rot=90.0)],
            ),
        )
    )
    opt = StrategicOptimizer(eval_interval_sec=0.0, build_cooldown_sec=10.0, release_cooldown_sec=5.0)

    # 1. Must place Hatchery inside tutorial box (NOT ExpeditionCentre)
    cmds1 = opt.evaluate(wm, now=10.0)
    assert len(cmds1) == 1
    assert cmds1[0].type == "build_place"
    assert cmds1[0].params["building_type"] == "Hatchery"
    assert cmds1[0].params["position"]["x"] == -420.0
    assert cmds1[0].params["position"]["z"] == 25.0
    assert cmds1[0].params["rotation_deg"] == 0.0

    # 2. Once hatchery is operational, must incubate Struthiomimus
    hatch = BuildingState(
        id="h-tut",
        type="HammondCreationLab",
        is_hatchery=True,
        hatchery_id="h-tut",
        hatchery_available_space=2,
        hatchery_incubating=0,
        hatchery_ready_count=0,
        is_complete=True,
        is_operational=True,
        is_powered=True,
        is_supplied=True,
        position=Vec3(x=-420.0, y=-53.0, z=45.0),
    )
    wm.apply_delta(DeltaFrame(seq=2, buildings=[hatch]))
    cmds2 = opt.evaluate(wm, now=25.0)
    assert len(cmds2) == 1
    assert cmds2[0].type == "hatchery_incubate"
    assert cmds2[0].params["species_id"] == "Struthiomimus"
    assert cmds2[0].params["hatchery_id"] == "h-tut"

    # 3. Once ready, must release
    hatch.hatchery_ready_count = 1
    cmds3 = opt.evaluate(wm, now=40.0)
    assert len(cmds3) == 1
    assert cmds3[0].type == "hatchery_release"
    assert cmds3[0].params["hatchery_id"] == "h-tut"

    # 4. Once tutorial ends, normal ops expansion (ExpeditionCentre) resumes
    wm.apply_macro(
        MacroFrame(
            seq=3,
            power=PowerState(total_output=60.0, actual_output=20.0, desired_usage=20.0),
            campaign=CampaignState(in_tutorial=False, tutorial_mission_id=None, tutorial_placement_boxes=[]),
        )
    )
    cmds4 = opt.evaluate(wm, now=55.0)
    assert len(cmds4) == 1
    assert cmds4[0].type == "build_place"
    assert cmds4[0].params["building_type"] == "ExpeditionCentre"


def test_starter_wall_and_ground_feeder_precede_release():
    from ai.bridge.models import NetworkNodeState, TutorialPlacementBox

    wm = _make_world()
    wm.network_nodes = [NetworkNodeState(id="w", network="Wall", position=Vec3(x=-449, y=-53, z=67))]
    wm.campaign = CampaignState(in_tutorial=True, tutorial_mission_id="TutorialMission1",
                                tutorial_placement_boxes=[TutorialPlacementBox(x=-447, y=-53, z=43, rot=260)])
    opt = StrategicOptimizer(eval_interval_sec=0)
    build, = opt.evaluate(wm, now=1)
    assert build.params["require_wall"]
    assert build.params["position"]["z"] < build.params["wall_cursor"]["z"]
    wm.buildings.append(BuildingState(id="h", type="Hatchery", is_hatchery=True,
                                      is_operational=True, hatchery_ready_count=1))
    feed, = opt.evaluate(wm, now=15)
    assert feed.params["building_type"] == "HerbivoreFeeder_Ground"
    assert feed.params["position"]["z"] > build.params["wall_cursor"]["z"]
    assert opt.evaluate(wm, now=16) == []
    wm.buildings.append(BuildingState(id="f", type=feed.params["building_type"], is_feeder=True,
                                      is_supplied=False, position=Vec3(**feed.params["position"])))
    assert opt.evaluate(wm, now=25)[0].type == "hatchery_release"


@pytest.mark.parametrize("network", ["Path", "Wall", "Power"])
def test_site_avoids_real_edges_and_nodes(network):
    from ai.bridge.models import NetworkNodeState
    from ai.layout.solver import find_buildable_site

    wm = _make_world()
    nodes = [NetworkNodeState(id="a", network=network, position=Vec3(x=-60, y=0, z=0), links=["b"]),
             NetworkNodeState(id="b", network=network, position=Vec3(x=60, y=0, z=0))]
    site = find_buildable_site(wm.buildable_map, network_nodes=nodes)
    assert abs(site.z) >= 18
    nodes[0].links.clear()
    assert find_buildable_site(wm.buildable_map, network_nodes=nodes).z == 0
    near = find_buildable_site(wm.buildable_map, (-60, 0), network_nodes=nodes)
    assert (near.x, near.z) != (-60, 0)


def test_ops_backoff_allows_guest_services():
    wm = _make_world(*_all_ops_buildings()[:3])
    wm.ratings.food = 0.0
    opt = StrategicOptimizer(eval_interval_sec=0)
    assert opt.evaluate(wm, now=1)[0].params["building_type"] == "ACU"
    wm.exhausted_sites["ACU"] = [(0, 0), (40, 0)]
    assert opt.evaluate(wm, now=35)[0].params["building_type"] == "RangerCentre"
    assert opt.evaluate(wm, now=40)[0].params["building_type"] == "FastFood"


def test_matanceros_gallery_resumes_from_real_path_and_shop_routes_around_research():
    from ai.bridge.models import NetworkNodeState
    from ai.tactical.sagas import make_connect_building_saga

    gallery = BuildingState(id="g", type="ViewingGallery", position=Vec3(x=-488, y=-54, z=58.1),
                            door_position=Vec3(x=-487, y=-54, z=43.12))
    wm = _make_world(gallery)
    wm.network_nodes = [
        NetworkNodeState(id="a", network="Path", position=Vec3(x=-443.86, y=0, z=-18.97)),
        NetworkNodeState(id="b", network="Path", position=Vec3(x=-487, y=-54, z=28.12)),
        NetworkNodeState(id="c", network="Power", position=Vec3(x=-443.605, y=-54, z=-75.104)),
    ]
    route = make_connect_building_saga("g", (-488, 58.1), wm, need_power=False)
    first, second = [s.command.params for s in route.steps]
    assert "from_building_id" not in first
    assert first["start"] == {"x": -487, "z": 28.12}
    assert first["end"] == second["start"] == {"x": -487, "z": -5}
    assert second["end"] == {"x": -443.86, "z": -18.97}

    power = make_connect_building_saga("shop", (-554, -94), wm, need_path=False)
    sub, first, second = [s.command.params for s in power.steps]
    assert sub["position"]["x"] == first["start"]["x"] == -530
    assert first["end"] == second["start"] == {"x": -478, "z": -141}
