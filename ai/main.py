"""Jurassic-ai CLI: live monitor, Phase 4 Copilot, Phase 5 Autonomous 5-Star Brain, & live builder."""

from __future__ import annotations

import argparse
import time
import uuid
from pathlib import Path
from typing import Optional

from .bridge.commands import CommandDispatcher
from .bridge.models import CommandAck, CommandItem, GameStateSnapshot
from .bridge.watcher import DEFAULT_JWE_LOG, LogStateWatcher
from .bridge.world_model import WorldModel
from .campaign.automation import CampaignAutomationController
from .campaign.phase_fsm import CampaignPhaseFSM
from .emergency.fsm import EmergencyReflexFSM
from .layout.solver import IndustrialLayoutSolver
from .optimizer.planner import plan_cohabitation_park, rank_species_by_roi
from .strategic.optimizer import StrategicOptimizer
from .tactical.executor import TacticalExecutor


def parse_xz(value: str) -> tuple[float, float]:
    """Parse an 'x,z' coordinate string into a (float, float) tuple."""
    parts = [p.strip() for p in value.split(",")]
    if len(parts) != 2:
        raise ValueError(f"Expected 'x,z' coordinate pair, got: {value!r}")
    return float(parts[0]), float(parts[1])


def _fmt_pct(val: float | None) -> str:
    if val is None:
        return "  --  "
    pct = val * 100.0 if val <= 1.0 else val
    return f"{pct:5.1f}%"


def format_snapshot(
    snap: GameStateSnapshot, defcon: Optional[str] = None
) -> str:
    island = snap.island_id or "Unknown"
    gt = f"{snap.game_time_sec:.1f}s" if snap.game_time_sec is not None else "--"
    weather_str = snap.weather.state if (snap.weather and snap.weather.state) else "--"
    shelter_str = (
        "OPEN"
        if snap.park.shelters_open is True
        else ("CLOSED" if snap.park.shelters_open is False else "--")
    )
    defcon_str = f" | {defcon}" if defcon else ""
    stars_str = (
        f" | Stars: {snap.ratings.island_stars:.2f}"
        if (snap.ratings and snap.ratings.island_stars is not None)
        else ""
    )
    header = (
        f"[seq={snap.seq} | island={island} | t={gt} | weather={weather_str} | shelters={shelter_str}{defcon_str}] "
        f"Cash: ${snap.park.cash:,.0f}{stars_str} | Dinosaurs: {len(snap.dinosaurs)} | Buildings: {len(snap.buildings)}"
    )
    lines = ["=" * len(header), header, "-" * len(header)]
    if snap.broken_fences:
        lines.append(f"  [!] Broken fences/network elements: {len(snap.broken_fences)}")
    if snap.sabotage and snap.sabotage.active:
        lines.append("  [!] ACTIVE SABOTAGE DETECTED")
    if snap.campaign is not None:
        lines.append(
            f"  Campaign: teams={snap.campaign.free_expedition_teams} "
            f"extract_slots={snap.campaign.free_extraction_slots} "
            f"junk={len(snap.campaign.junk_fossil_ids)} "
            f"extractable={len(snap.campaign.extractable_fossil_ids)} "
            f"carcasses={len(snap.campaign.dead_dino_ids)}"
        )
    if not snap.dinosaurs:
        lines.append("  (No dinosaurs currently in park)")
    else:
        lines.append(
            f"  {'ID':<10} {'Species':<22} {'Health':>6} {'Comf':>6} {'Food':>6} {'Water':>6}  Flags"
        )
        for d in snap.dinosaurs:
            flags = []
            if d.is_dead:
                flags.append("DEAD")
            if d.is_escaped:
                flags.append("ESCAPED")
            if d.is_diseased:
                flags.append(f"SICK({d.disease_id or '?'})")
            if d.is_sedated:
                flags.append("SEDATED")
            if d.is_panicking:
                flags.append("PANIC")
            pos_str = (
                f" ({d.position.x:.0f},{d.position.z:.0f})"
                if d.position is not None
                else ""
            )
            lines.append(
                f"  {d.id:<10} {d.species:<22} "
                f"{_fmt_pct(d.health)} {_fmt_pct(d.comfort)} "
                f"{_fmt_pct(d.food)} {_fmt_pct(d.water)}  "
                f"{','.join(flags) or 'OK'}{pos_str}"
            )
    return "\n".join(lines)


def format_ack(ack: CommandAck) -> str:
    parts = [f"[ACK batch={ack.batch_id}]"]
    for r in ack.results:
        err = f" ({r.error_code})" if r.error_code else ""
        parts.append(f"  - {r.cmd_id}: {r.status.upper()}{err} | {r.message or ''}")
    return "\n".join(parts)


def run_probe_map(
    watcher: LogStateWatcher,
    dispatcher: CommandDispatcher,
    step_m: float = 20.0,
    timeout: float = 12.0,
) -> None:
    watcher.seek_to_end()
    world = WorldModel()
    item = CommandItem(
        cmd_id=f"probe-map-{uuid.uuid4().hex[:6]}",
        type="probe_buildable_map",
        priority="high",
        params={"step_m": step_m},
    )
    batch = dispatcher.send([item])
    print(
        f"[Jurassic-ai] Sent probe_buildable_map (step_m={step_m}, batch={batch.batch_id}), waiting for [JAI_MAP] chunks..."
    )
    deadline = time.monotonic() + timeout
    ack_seen = False
    while time.monotonic() < deadline:
        res = watcher.poll_frames()
        world.apply_poll_result(res)
        for ack in res.acks:
            if ack.batch_id == batch.batch_id:
                print(format_ack(ack))
                ack_seen = True
        if world.buildable_map.is_complete:
            bmap = world.buildable_map
            counts = bmap.cell_counts()
            print(
                f"[Jurassic-ai] Received complete map_id={bmap.map_id} island={bmap.island_id} "
                f"({len(bmap.rows)} rows x {bmap.cols or '?'} cols, step={bmap.step_m}m)"
            )
            print(
                f"  Cells: buildable(.)={counts['buildable']} blocked(#)={counts['blocked']} outside(X)={counts['outside']}"
            )
            for row in bmap.rows[:24]:
                print(f"  {row}")
            if len(bmap.rows) > 24:
                print(f"  ... ({len(bmap.rows) - 24} more rows)")
            return
        time.sleep(0.2)

    if not ack_seen:
        print(f"[Jurassic-ai] Timeout ({timeout}s) waiting for Ack and [JAI_MAP] chunks.")
    else:
        print(
            f"[Jurassic-ai] Timeout ({timeout}s): received {len(world.buildable_map.chunks)}/{world.buildable_map.total_chunks} map chunks."
        )


def send_and_wait_ack(
    watcher: LogStateWatcher,
    dispatcher: CommandDispatcher,
    item: CommandItem,
    timeout: float = 8.0,
) -> Optional[CommandAck]:
    """Send a single CommandItem and block until its matching CommandAck arrives or times out."""
    watcher.seek_to_end()
    batch = dispatcher.send([item])
    print(f"[Jurassic-ai] Sent {item.type} (batch={batch.batch_id}), waiting for Ack...")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        _, acks = watcher.poll()
        for ack in acks:
            if ack.batch_id == batch.batch_id:
                print(format_ack(ack))
                return ack
        time.sleep(0.2)
    print(f"[Jurassic-ai] Timeout ({timeout}s) waiting for Ack.")
    return None


def build_arg_parser(default_cmd_file: Optional[Path] = None) -> argparse.ArgumentParser:
    if default_cmd_file is None:
        repo_root = Path(__file__).resolve().parent.parent
        default_cmd_file = repo_root / "runtime" / "command.json"

    parser = argparse.ArgumentParser(description="Jurassic-ai Phase 5 Bridge, Builder & Autonomous Brain")
    parser.add_argument("--log-file", type=Path, default=DEFAULT_JWE_LOG)
    parser.add_argument("--command-file", type=Path, default=default_cmd_file)
    parser.add_argument("--interval", type=float, default=0.25)
    parser.add_argument("--once", action="store_true", help="Read latest snapshot once and exit")
    parser.add_argument(
        "--copilot",
        action="store_true",
        help="Enable Phase 4 closed-loop AI Copilot (WorldModel + EmergencyFSM + TacticalExecutor + CampaignAutomation)",
    )
    parser.add_argument(
        "--autonomous",
        action="store_true",
        help="Enable Phase 5 Full Autonomous mode (Emergency + Tactical Jitter + Campaign + Layer 3 StrategicOptimizer + auto map probe)",
    )
    parser.add_argument("--ping", action="store_true", help="Send a ping command and wait for Ack")
    parser.add_argument("--cmd", type=str, default=None, help="Send a single command type and wait for Ack")
    parser.add_argument("--target", type=str, default=None, help="Optional target_id for --cmd")
    parser.add_argument(
        "--build",
        type=str,
        default=None,
        metavar="BUILDING_TYPE",
        help="Send a live build_place command for BUILDING_TYPE (requires --pos x,z)",
    )
    parser.add_argument(
        "--pos",
        type=str,
        default=None,
        metavar="X,Z",
        help="Target world coordinate 'x,z' for --build",
    )
    parser.add_argument(
        "--rot",
        type=float,
        default=0.0,
        metavar="DEG",
        help="Rotation in degrees for --build (default: 0.0)",
    )
    parser.add_argument(
        "--fence",
        type=str,
        default=None,
        metavar="FENCE_TYPE",
        help="Send a live fence_place command for FENCE_TYPE (requires --from x1,z1 --to x2,z2)",
    )
    parser.add_argument(
        "--from",
        dest="fence_from",
        type=str,
        default=None,
        metavar="X1,Z1",
        help="Start world coordinate 'x1,z1' for --fence",
    )
    parser.add_argument(
        "--to",
        dest="fence_to",
        type=str,
        default=None,
        metavar="X2,Z2",
        help="End world coordinate 'x2,z2' for --fence",
    )
    parser.add_argument(
        "--switch-island",
        type=str,
        default=None,
        metavar="ISLAND_ID",
        help="Send an island_switch command to switch to ISLAND_ID and wait for Ack",
    )
    parser.add_argument(
        "--probe-map",
        action="store_true",
        help="Request buildable area map via probe_buildable_map and print summary",
    )
    parser.add_argument("--step-m", type=float, default=20.0, help="Grid sampling step (meters) for --probe-map / --autonomous")
    parser.add_argument("--timeout", type=float, default=8.0, help="Ack wait timeout for --ping / --cmd / --build / --fence / --probe-map")
    parser.add_argument("--plan", action="store_true", help="Generate optimal 5-star cohabitation & industrial layout plan")
    parser.add_argument("--budget", type=int, default=8_000_000, help="Budget for --plan")
    parser.add_argument("--target-rating", type=int, default=2200, help="Target dinosaur rating for --plan")
    return parser


def main() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    default_mirror = repo_root / "runtime" / "state.json"
    default_cmd_file = repo_root / "runtime" / "command.json"

    parser = build_arg_parser(default_cmd_file=default_cmd_file)
    args = parser.parse_args()

    if args.plan:
        enclosures = plan_cohabitation_park(
            target_rating=args.target_rating,
            budget=args.budget,
            max_enclosures=4,
        )
        print("=== Top Species by ROI (Rating per $100k, Comfort <= 65%) ===")
        for sp, roi in rank_species_by_roi(max_comfort_threshold=0.65)[:8]:
            print(
                f"  {sp.display_name:<20} Rating={sp.base_rating:<4} Cost=${sp.base_cost:>9,}  ROI={roi:5.1f}  Social={sp.social_min}-{sp.social_max} PopMax={sp.pop_max}"
            )

        print("\n=== Optimal Modular Cohabitation Plan ===")
        total_rating = sum(e.total_rating for e in enclosures)
        total_cost = sum(e.total_cost for e in enclosures)
        for e in enclosures:
            mix = ", ".join(f"{s} x{n}" for s, n in e.species_counts.items())
            print(
                f"  {e.enclosure_id} [{e.theme}] Pop={e.total_population}/{e.max_allowed_population()} Rating={e.total_rating} Cost=${e.total_cost:,} -> {mix}"
            )
        print(f"  TOTAL: {len(enclosures)} enclosures | Rating={total_rating} | Cost=${total_cost:,}")

        solver = IndustrialLayoutSolver()
        bp = solver.solve(enclosures)
        cmds = bp.to_commands()
        print(
            f"\n=== Modular Industrial Park Layout ({len(bp.fences)} fence segments, {len(bp.buildings)} buildings, {len(cmds)} commands) ==="
        )
        print(bp.render_ascii())
        return

    watcher = LogStateWatcher(
        log_path=args.log_file,
        mirror_state_path=default_mirror,
        poll_interval_sec=args.interval,
    )
    dispatcher = CommandDispatcher(args.command_file)

    if args.probe_map:
        run_probe_map(
            watcher=watcher,
            dispatcher=dispatcher,
            step_m=args.step_m,
            timeout=max(args.timeout, 12.0),
        )
        return

    if args.build:
        if not args.pos:
            parser.error("--build requires --pos <x,z>")
        bx, bz = parse_xz(args.pos)
        item = CommandItem(
            cmd_id=f"cli-build-{uuid.uuid4().hex[:6]}",
            type="build_place",
            priority="high",
            params={
                "building_type": args.build,
                "position": {"x": bx, "y": 0.0, "z": bz},
                "rotation_deg": float(args.rot),
                "flatten": True,
            },
        )
        send_and_wait_ack(watcher, dispatcher, item, timeout=args.timeout)
        return

    if args.fence:
        if not args.fence_from or not args.fence_to:
            parser.error("--fence requires --from <x1,z1> and --to <x2,z2>")
        x1, z1 = parse_xz(args.fence_from)
        x2, z2 = parse_xz(args.fence_to)
        item = CommandItem(
            cmd_id=f"cli-fence-{uuid.uuid4().hex[:6]}",
            type="fence_place",
            priority="high",
            params={
                "network": "Wall",
                "fence_type": args.fence,
                "element_type": args.fence,
                "start": {"x": x1, "z": z1},
                "end": {"x": x2, "z": z2},
            },
        )
        send_and_wait_ack(watcher, dispatcher, item, timeout=args.timeout)
        return

    if args.switch_island:
        item = CommandItem(
            cmd_id=f"cli-switch-{uuid.uuid4().hex[:6]}",
            type="island_switch",
            priority="high",
            params={"island_id": args.switch_island},
        )
        send_and_wait_ack(watcher, dispatcher, item, timeout=args.timeout)
        return

    if args.ping or args.cmd:
        cmd_type = "ping" if args.ping else args.cmd
        params = {"target_id": args.target} if args.target else {}
        item = CommandItem(
            cmd_id=f"cli-{uuid.uuid4().hex[:6]}",
            type=cmd_type,  # type: ignore[arg-type]
            priority="high",
            params=params,
        )
        send_and_wait_ack(watcher, dispatcher, item, timeout=args.timeout)
        return

    if args.once:
        world = WorldModel()
        res = watcher.poll_frames()
        world.apply_poll_result(res)
        snap = world.to_snapshot()
        print(
            format_snapshot(snap, defcon=world.defcon)
            if snap
            else "[Jurassic-ai] No state frame found in log."
        )
        return

    active_ai = bool(args.copilot or args.autonomous)
    world = WorldModel()
    fsm = EmergencyReflexFSM() if active_ai else None
    campaign_ctrl = CampaignAutomationController() if active_ai else None
    phase_fsm = (
        CampaignPhaseFSM(checkpoint_path=repo_root / "runtime" / "checkpoint.json")
        if args.autonomous
        else None
    )
    strategic_opt = StrategicOptimizer() if args.autonomous else None
    executor = TacticalExecutor(dispatcher=dispatcher, world_model=world) if active_ai else None

    if args.autonomous and executor is not None:
        executor.enqueue(
            CommandItem(
                cmd_id=f"startup-map-{uuid.uuid4().hex[:6]}",
                type="probe_buildable_map",
                priority="high",
                params={"step_m": args.step_m},
            )
        )

    if args.autonomous:
        mode = "PHASE 6 AUTONOMOUS (Emergency + Tactical Jitter + Campaign + Layer 2 PhaseFSM + Layer 3 StrategicOptimizer)"
    elif args.copilot:
        mode = "PHASE 4 AI COPILOT (WorldModel + EmergencyFSM + TacticalExecutor + CampaignAutomation)"
    else:
        mode = "MONITOR ONLY"
    print(f"[Jurassic-ai] Mode: {mode} | Tailing {args.log_file} (Ctrl+C to stop)...")

    try:
        while True:
            res = watcher.poll_frames()
            for ack in res.acks:
                print(format_ack(ack), flush=True)
                if executor is not None:
                    executor.handle_ack(ack)

            updated = world.apply_poll_result(res)
            if updated:
                snap = world.to_snapshot()
                if snap is not None:
                    watcher.mirror_snapshot(snap)
                    print(format_snapshot(snap, defcon=world.defcon), flush=True)
                    if fsm is not None and executor is not None:
                        emergency_cmds = fsm.evaluate(snap)
                        executor.enqueue_many(emergency_cmds)
                    if campaign_ctrl is not None and executor is not None:
                        campaign_cmds = campaign_ctrl.evaluate(world)
                        executor.enqueue_many(campaign_cmds)
                    if phase_fsm is not None and executor is not None:
                        phase_cmds = phase_fsm.evaluate(world)
                        executor.enqueue_many(phase_cmds)
                    if strategic_opt is not None and executor is not None:
                        strategic_cmds = strategic_opt.evaluate(world)
                        executor.enqueue_many(strategic_cmds)

            if executor is not None:
                batch = executor.tick()
                if batch is not None:
                    names = ", ".join(f"{c.type}({c.params})" for c in batch.commands)
                    tag = "Autonomous" if args.autonomous else "Copilot"
                    print(
                        f"[{tag}/{world.defcon}] Dispatched batch={batch.batch_id}: {names}",
                        flush=True,
                    )

            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\n[Jurassic-ai] Stopped.")


if __name__ == "__main__":
    main()
