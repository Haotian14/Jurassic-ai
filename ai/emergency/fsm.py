"""Deterministic, highest-priority Emergency Reflex State Machine (Phase 2)."""

from __future__ import annotations

import time
import uuid
from typing import Any, Optional

from ..bridge.models import CommandAck, CommandItem, DinosaurState, GameStateSnapshot


class EmergencyReflexFSM:
    """Evaluates each GameStateSnapshot and emits urgent reflex commands with cooldowns.

    Priority order:
      1. Storm warning -> open all visitor shelters; storm cleared -> close all shelters
      2. Escaped / rampaging dinosaur -> dispatch ACU helicopter to tranquilize;
         if sedated & escaped -> transport to enclosure (or sell if no enclosure & comfort critical)
      3. Diseased dinosaur -> dispatch Ranger team to medicate + auto-research vaccine
      4. Surging / sabotaged / damaged building -> dispatch Ranger team to repair
      5. Low feeder (<= 25%) -> dispatch Ranger team to resupply
      6. Broken fence / power network element -> dispatch Ranger team to repair
    """

    def __init__(
        self,
        shelter_cooldown_sec: float = 15.0,
        vehicle_target_cooldown_sec: float = 30.0,
        feeder_resupply_threshold: float = 0.25,
        world: Optional[Any] = None,
    ) -> None:
        self.shelter_cooldown_sec = shelter_cooldown_sec
        self.vehicle_target_cooldown_sec = vehicle_target_cooldown_sec
        self.feeder_resupply_threshold = feeder_resupply_threshold
        self._world = world
        self._cooldowns: dict[str, float] = {}
        self._storm_opened_shelters: bool = False
        self._shelter_order: tuple[str, bool] | None = None

    def handle_ack(self, ack: CommandAck) -> None:
        if self._shelter_order is None:
            return
        cmd_id, opening = self._shelter_order
        for result in ack.results:
            if result.cmd_id == cmd_id:
                if result.status == "ok":
                    self._storm_opened_shelters = opening
                self._shelter_order = None
                return

    def _ready(self, key: str, cooldown_sec: float, now: float) -> bool:
        last = self._cooldowns.get(key)
        return last is None or (now - last) >= cooldown_sec

    def _mark(self, key: str, now: float) -> None:
        self._cooldowns[key] = now

    @staticmethod
    def _cmd_id(prefix: str) -> str:
        return f"{prefix}-{uuid.uuid4().hex[:6]}"

    @staticmethod
    def _pick_enclosure_centroid(
        dino: DinosaurState, enclosures: Any
    ) -> Optional[tuple[float, float]]:
        if not enclosures:
            return None
        entries = list(enclosures.values()) if isinstance(enclosures, dict) else list(enclosures)
        for enc in entries:
            if not isinstance(enc, dict):
                continue
            centroid = enc.get("centroid")
            species_list = enc.get("species") or []
            if centroid is not None and dino.species in species_list:
                return (float(centroid[0]), float(centroid[1]))
        for enc in entries:
            if isinstance(enc, dict) and enc.get("centroid") is not None:
                centroid = enc["centroid"]
                return (float(centroid[0]), float(centroid[1]))
        return None

    @staticmethod
    def _fallback_safe_centroid(snap: GameStateSnapshot) -> tuple[float, float]:
        preferred_pts: list[tuple[float, float]] = []
        all_pts: list[tuple[float, float]] = []
        for b in snap.buildings:
            if b.position is None:
                continue
            pt = (float(b.position.x), float(b.position.z))
            all_pts.append(pt)
            btype = (b.type or "").lower()
            if any(tok in btype for tok in ("feeder", "viewinggallery", "hammond", "hatchery")):
                preferred_pts.append(pt)
        pts = preferred_pts or all_pts
        if not pts:
            return (0.0, 0.0)
        return (
            round(sum(p[0] for p in pts) / len(pts), 2),
            round(sum(p[1] for p in pts) / len(pts), 2),
        )

    def evaluate(
        self,
        snap: GameStateSnapshot,
        now: float | None = None,
        *,
        world: Optional[Any] = None,
        enclosures: Optional[Any] = None,
    ) -> list[CommandItem]:
        now = time.monotonic() if now is None else now
        commands: list[CommandItem] = []

        # 1. Storm Reflex (Shelters)
        if snap.weather is not None:
            storm_active = bool(snap.weather.storm_warning or (snap.weather.active_storm_count or 0) > 0)
            shelters_open = snap.park.shelters_open

            # A park without shelters reports neither open nor closed. Avoid
            # reissuing a successful blanket order every 15 s in that case.
            if storm_active and (shelters_open is False or
                                 (shelters_open is None and not self._storm_opened_shelters)):
                if self._ready("shelter:open", self.shelter_cooldown_sec, now):
                    commands.append(
                        CommandItem(
                            cmd_id=self._cmd_id("shelter-open"),
                            type="shelter_open_all",
                            priority="emergency",
                            params={},
                        )
                    )
                    self._mark("shelter:open", now)
                    self._shelter_order = (commands[-1].cmd_id, True)
            elif storm_active and shelters_open and self._shelter_order:
                self._storm_opened_shelters = True
            elif not storm_active and self._storm_opened_shelters:
                if shelters_open is False:
                    self._storm_opened_shelters = False
                    self._shelter_order = None
                elif self._ready("shelter:close", self.shelter_cooldown_sec, now):
                    commands.append(
                        CommandItem(
                            cmd_id=self._cmd_id("shelter-close"),
                            type="shelter_close_all",
                            priority="high",
                            params={},
                        )
                    )
                    self._mark("shelter:close", now)
                    self._shelter_order = (commands[-1].cmd_id, False)

        # 2. Escaped / Fence-Attacking Dinosaur Reflex (ACU Tranquilize & Sedated Transport/Sell)
        world_ref = world if world is not None else self._world
        enclosure_map = (
            enclosures
            if enclosures is not None
            else (
                getattr(world_ref, "enclosures", None)
                if world_ref is not None
                else getattr(snap, "enclosures", None)
            )
        )
        for d in snap.dinosaurs:
            if d.is_dead:
                continue
            if d.is_sedated and d.is_escaped:
                key = f"sedated-escaped:{d.id}"
                if self._ready(key, self.vehicle_target_cooldown_sec, now):
                    enc_centroid = self._pick_enclosure_centroid(d, enclosure_map)
                    if enc_centroid is not None:
                        commands.append(
                            CommandItem(
                                cmd_id=self._cmd_id("dino-transport"),
                                type="dino_transport",
                                priority="high",
                                params={
                                    "target_id": d.id,
                                    "destination": {"x": enc_centroid[0], "y": 0.0, "z": enc_centroid[1]},
                                    "species": d.species,
                                },
                            )
                        )
                    else:
                        crit_thresh = getattr(d, "comfort_threshold", None)
                        is_critical = d.comfort is not None and (
                            d.comfort < 0.35
                            or (crit_thresh is not None and d.comfort < float(crit_thresh) * 0.6)
                        )
                        if is_critical:
                            commands.append(
                                CommandItem(
                                    cmd_id=self._cmd_id("dino-sell"),
                                    type="dino_sell",
                                    priority="high",
                                    params={"target_id": d.id, "species": d.species},
                                )
                            )
                        else:
                            safe_xz = self._fallback_safe_centroid(snap)
                            commands.append(
                                CommandItem(
                                    cmd_id=self._cmd_id("dino-transport"),
                                    type="dino_transport",
                                    priority="high",
                                    params={
                                        "target_id": d.id,
                                        "destination": {"x": safe_xz[0], "y": 0.0, "z": safe_xz[1]},
                                        "species": d.species,
                                    },
                                )
                            )
                    self._mark(key, now)
                continue
            if d.is_sedated:
                continue
            if d.is_escaped:
                key = f"acu:{d.id}"
                if self._ready(key, self.vehicle_target_cooldown_sec, now):
                    commands.append(
                        CommandItem(
                            cmd_id=self._cmd_id("acu-tranq"),
                            type="acu_tranquilize",
                            priority="emergency",
                            params={"target_id": d.id, "species": d.species},
                        )
                    )
                    self._mark(key, now)

        # 3. Diseased Dinosaur Reflex (Ranger Medicate + Vaccine Auto-Research)
        active_diseases: set[str] = set()
        has_any_diseased = False
        for d in snap.dinosaurs:
            if d.is_dead:
                continue
            if d.is_diseased:
                has_any_diseased = True
                if getattr(d, "disease_id", None):
                    active_diseases.add(str(d.disease_id))
                key = f"medicate:{d.id}"
                if self._ready(key, self.vehicle_target_cooldown_sec, now):
                    commands.append(
                        CommandItem(
                            cmd_id=self._cmd_id("ranger-med"),
                            type="ranger_medicate",
                            priority="high",
                            params={"target_id": d.id, "disease_id": d.disease_id},
                        )
                    )
                    self._mark(key, now)

        if snap.campaign is not None and has_any_diseased:
            vaccine_techs = getattr(snap.campaign, "disease_vaccine_techs", None)
            free_teams = getattr(snap.campaign, "free_research_teams", None)
            if vaccine_techs and (free_teams is None or free_teams > 0):
                tech_ids: list[int] = []
                if isinstance(vaccine_techs, dict):
                    for dis_id, tid in vaccine_techs.items():
                        if tid is not None and (not active_diseases or str(dis_id) in active_diseases):
                            tech_ids.append(int(tid))
                elif isinstance(vaccine_techs, list):
                    for entry in vaccine_techs:
                        if isinstance(entry, dict):
                            dis_id = entry.get("disease_id") or entry.get("disease")
                            tid = entry.get("tech_id") or entry.get("id")
                            if tid is not None and (
                                not active_diseases or not dis_id or str(dis_id) in active_diseases
                            ):
                                tech_ids.append(int(tid))
                        elif isinstance(entry, (int, str)):
                            tech_ids.append(int(entry))
                for tid in tech_ids:
                    key = f"vaccine-research:{tid}"
                    if self._ready(key, self.vehicle_target_cooldown_sec, now):
                        commands.append(
                            CommandItem(
                                cmd_id=self._cmd_id("research-vaccine"),
                                type="research_start",
                                priority="high",
                                params={"tech_id": tid},
                            )
                        )
                        self._mark(key, now)

        # 4 & 5. Surging / Sabotaged / Damaged Building & Feeder Resupply Reflex (Ranger)
        for b in snap.buildings:
            is_urgent = bool(getattr(b, "is_surging", False) or getattr(b, "is_sabotaged", False))
            if (b.is_damaged or is_urgent) and not b.is_under_repair:
                key = f"repair:{b.id}"
                if self._ready(key, self.vehicle_target_cooldown_sec, now):
                    commands.append(
                        CommandItem(
                            cmd_id=self._cmd_id("ranger-repair"),
                            type="ranger_repair",
                            priority="emergency" if is_urgent else "high",
                            params={"target_id": b.id},
                        )
                    )
                    self._mark(key, now)

            if (
                b.feeder_reserves is not None
                and b.feeder_reserves <= self.feeder_resupply_threshold
            ):
                key = f"feeder:{b.id}"
                if self._ready(key, self.vehicle_target_cooldown_sec, now):
                    commands.append(
                        CommandItem(
                            cmd_id=self._cmd_id("ranger-feeder"),
                            type="ranger_resupply_feeder",
                            priority="normal",
                            params={"target_id": b.id},
                        )
                    )
                    self._mark(key, now)

        # 6. Broken Fence / Power Network Element Reflex (Ranger Repair)
        for fence in snap.broken_fences:
            if not fence.is_under_repair:
                key = f"repair-fence:{fence.id}"
                if self._ready(key, self.vehicle_target_cooldown_sec, now):
                    commands.append(
                        CommandItem(
                            cmd_id=self._cmd_id("ranger-repair-fence"),
                            type="ranger_repair",
                            priority="high",
                            params={"target_id": fence.id},
                        )
                    )
                    self._mark(key, now)

        return commands
