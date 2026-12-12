"""Phase 1 & Phase 2 CLI: live monitor, AI Copilot (Emergency FSM), and command tester."""

from __future__ import annotations

import argparse
import time
import uuid
from pathlib import Path

from .bridge.commands import CommandDispatcher
from .bridge.models import CommandAck, CommandItem, GameStateSnapshot
from .bridge.watcher import DEFAULT_JWE_LOG, LogStateWatcher
from .emergency.fsm import EmergencyReflexFSM
from .layout.solver import IndustrialLayoutSolver
from .optimizer.planner import plan_cohabitation_park, rank_species_by_roi


def _fmt_pct(val: float | None) -> str:
    if val is None:
        return "  --  "
    pct = val * 100.0 if val <= 1.0 else val
    return f"{pct:5.1f}%"


def format_snapshot(snap: GameStateSnapshot) -> str:
    island = snap.island_id or "Unknown"
    gt = f"{snap.game_time_sec:.1f}s" if snap.game_time_sec is not None else "--"
    weather_str = snap.weather.state if (snap.weather and snap.weather.state) else "--"
    shelter_str = (
        "OPEN"
        if snap.park.shelters_open is True
        else ("CLOSED" if snap.park.shelters_open is False else "--")
    )
    header = (
        f"[seq={snap.seq} | island={island} | t={gt} | weather={weather_str} | shelters={shelter_str}] "
        f"Cash: ${snap.park.cash:,.0f} | Dinosaurs: {len(snap.dinosaurs)}"
    )
    lines = ["=" * len(header), header, "-" * len(header)]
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


def main() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    default_mirror = repo_root / "runtime" / "state.json"
    default_cmd_file = repo_root / "runtime" / "command.json"

    parser = argparse.ArgumentParser(description="Jurassic-ai Phase 1/2 Bridge & AI Copilot")
    parser.add_argument("--log-file", type=Path, default=DEFAULT_JWE_LOG)
    parser.add_argument("--command-file", type=Path, default=default_cmd_file)
    parser.add_argument("--interval", type=float, default=0.25)
    parser.add_argument("--once", action="store_true", help="Read latest snapshot once and exit")
    parser.add_argument("--copilot", action="store_true", help="Enable Emergency Reflex FSM")
    parser.add_argument("--ping", action="store_true", help="Send a ping command and wait for Ack")
    parser.add_argument("--cmd", type=str, default=None, help="Send a single command type and wait for Ack")
    parser.add_argument("--target", type=str, default=None, help="Optional target_id for --cmd")
    parser.add_argument("--timeout", type=float, default=8.0, help="Ack wait timeout for --ping / --cmd")
    parser.add_argument("--plan", action="store_true", help="Generate optimal 5-star cohabitation & industrial layout plan")
    parser.add_argument("--budget", type=int, default=8_000_000, help="Budget for --plan")
    parser.add_argument("--target-rating", type=int, default=2200, help="Target dinosaur rating for --plan")
    args = parser.parse_args()

    if args.plan:
        enclosures = plan_cohabitation_park(
            target_rating=args.target_rating,
            budget=args.budget,
            max_enclosures=4,
        )
        print("=== Top Species by ROI (Rating per $100k, Comfort <= 65%) ===")
        for sp, roi in rank_species_by_roi(max_comfort_threshold=0.65)[:8]:
            print(f"  {sp.display_name:<20} Rating={sp.base_rating:<4} Cost=${sp.base_cost:>9,}  ROI={roi:5.1f}  Social={sp.social_min}-{sp.social_max} PopMax={sp.pop_max}")

        print("\n=== Optimal Modular Cohabitation Plan ===")
        total_rating = sum(e.total_rating for e in enclosures)
        total_cost = sum(e.total_cost for e in enclosures)
        for e in enclosures:
            mix = ", ".join(f"{s} x{n}" for s, n in e.species_counts.items())
            print(f"  {e.enclosure_id} [{e.theme}] Pop={e.total_population}/{e.max_allowed_population()} Rating={e.total_rating} Cost=${e.total_cost:,} -> {mix}")
        print(f"  TOTAL: {len(enclosures)} enclosures | Rating={total_rating} | Cost=${total_cost:,}")

        solver = IndustrialLayoutSolver()
        bp = solver.solve(enclosures)
        cmds = bp.to_commands()
        print(f"\n=== Modular Industrial Park Layout ({len(bp.fences)} fence segments, {len(bp.buildings)} buildings, {len(cmds)} commands) ===")
        print(bp.render_ascii())
        return

    watcher = LogStateWatcher(
        log_path=args.log_file,
        mirror_state_path=default_mirror,
        poll_interval_sec=args.interval,
    )
    dispatcher = CommandDispatcher(args.command_file)

    if args.ping or args.cmd:
        cmd_type = "ping" if args.ping else args.cmd
        params = {"target_id": args.target} if args.target else {}
        watcher.seek_to_end()
        item = CommandItem(
            cmd_id=f"cli-{uuid.uuid4().hex[:6]}",
            type=cmd_type,  # type: ignore[arg-type]
            priority="high",
            params=params,
        )
        batch = dispatcher.send([item])
        print(f"[Jurassic-ai] Sent {cmd_type} (batch={batch.batch_id}), waiting for Ack...")
        deadline = time.monotonic() + args.timeout
        while time.monotonic() < deadline:
            _, acks = watcher.poll()
            for ack in acks:
                if ack.batch_id == batch.batch_id:
                    print(format_ack(ack))
                    return
            time.sleep(0.2)
        print(f"[Jurassic-ai] Timeout ({args.timeout}s) waiting for Ack.")
        return

    if args.once:
        snap = watcher.read_latest()
        print(format_snapshot(snap) if snap else "[Jurassic-ai] No state frame found in log.")
        return

    fsm = EmergencyReflexFSM() if args.copilot else None
    mode = "AI COPILOT (Emergency FSM ACTIVE)" if args.copilot else "MONITOR ONLY"
    print(f"[Jurassic-ai] Mode: {mode} | Tailing {args.log_file} (Ctrl+C to stop)...")

    def on_snapshot(snap: GameStateSnapshot) -> None:
        print(format_snapshot(snap), flush=True)
        if fsm is not None:
            cmds = fsm.evaluate(snap)
            if cmds:
                batch = dispatcher.send(cmds)
                names = ", ".join(f"{c.type}({c.params})" for c in cmds)
                print(f"[Copilot] Dispatched batch={batch.batch_id}: {names}", flush=True)

    try:
        watcher.watch(on_snapshot=on_snapshot, on_ack=lambda a: print(format_ack(a), flush=True))
    except KeyboardInterrupt:
        print("\n[Jurassic-ai] Stopped.")


if __name__ == "__main__":
    main()
