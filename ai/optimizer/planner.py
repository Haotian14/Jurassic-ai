"""Dinosaur ROI calculator and optimal modular cohabitation enclosure planner."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Iterable, Optional

from .species_db import SPECIES_CATALOG, SpeciesSpec, are_compatible

if TYPE_CHECKING:
    from ..bridge.world_model import WorldModel


@dataclass
class EnclosurePlan:
    enclosure_id: str
    theme: str
    species_counts: dict[str, int] = field(default_factory=dict)

    @property
    def total_population(self) -> int:
        return sum(self.species_counts.values())

    @property
    def total_rating(self) -> int:
        return sum(
            SPECIES_CATALOG[s].base_rating * cnt
            for s, cnt in self.species_counts.items()
        )

    @property
    def total_cost(self) -> int:
        return sum(
            SPECIES_CATALOG[s].base_cost * cnt
            for s, cnt in self.species_counts.items()
        )

    @property
    def required_area_m2(self) -> int:
        if not self.species_counts:
            return 0
        return max(SPECIES_CATALOG[s].min_area_m2 for s in self.species_counts)

    def max_allowed_population(self) -> int:
        if not self.species_counts:
            return 999
        return min(SPECIES_CATALOG[s].pop_max for s in self.species_counts)

    def can_add_species(self, spec: SpeciesSpec, count: int) -> bool:
        if count < spec.social_min or count > spec.social_max:
            return False
        for existing_id in self.species_counts:
            if not are_compatible(SPECIES_CATALOG[existing_id], spec):
                return False
        new_pop = self.total_population + count
        new_cap = min(self.max_allowed_population(), spec.pop_max)
        return new_pop <= new_cap


def rank_species_by_roi(
    unlocked: Iterable[str] | None = None,
    max_comfort_threshold: float = 0.70,
) -> list[tuple[SpeciesSpec, float]]:
    """Rank species by Rating per $100k (filtering out overly fragile comfort thresholds)."""
    pool = (
        [SPECIES_CATALOG[s] for s in unlocked if s in SPECIES_CATALOG]
        if unlocked is not None
        else list(SPECIES_CATALOG.values())
    )
    scored = [
        (sp, (sp.base_rating / sp.base_cost) * 100_000.0)
        for sp in pool
        if sp.comfort_threshold <= max_comfort_threshold
    ]
    scored.sort(key=lambda pair: (-pair[1], -pair[0].base_rating))
    return scored


def plan_cohabitation_park(
    target_rating: int = 2000,
    budget: int = 10_000_000,
    unlocked: Iterable[str] | None = None,
    max_enclosures: int = 4,
) -> list[EnclosurePlan]:
    """Greedy modular cohabitation planner maximizing Dinosaur Rating + Species Variety.

    Prefers stable species (comfort_threshold <= 0.65) and packs compatible species
    into standardized enclosures respecting social_min/social_max and min(pop_max).
    """
    ranked = rank_species_by_roi(unlocked=unlocked, max_comfort_threshold=0.65)
    enclosures: list[EnclosurePlan] = []
    spent = 0
    achieved_rating = 0

    # Pass 1: Seed diverse species across enclosures (1 group of each high-ROI species)
    for spec, _roi in ranked:
        if achieved_rating >= target_rating:
            break
        desired = min(spec.social_max, max(spec.social_min, 2))
        cost = spec.base_cost * desired
        if spent + cost > budget:
            desired = spec.social_min
            cost = spec.base_cost * desired
            if spent + cost > budget:
                continue

        placed = False
        for enc in enclosures:
            if spec.species_id not in enc.species_counts and enc.can_add_species(spec, desired):
                enc.species_counts[spec.species_id] = desired
                spent += cost
                achieved_rating += spec.base_rating * desired
                placed = True
                break

        if not placed and len(enclosures) < max_enclosures:
            enc = EnclosurePlan(
                enclosure_id=f"ENC-{len(enclosures) + 1}",
                theme="Herbivore/Sauropod" if spec.diet == "herbivore" else "Carnivore+Coexist",
            )
            if enc.can_add_species(spec, desired):
                enc.species_counts[spec.species_id] = desired
                enclosures.append(enc)
                spent += cost
                achieved_rating += spec.base_rating * desired

    # Pass 2: Top up existing groups up to social_max & enclosure pop_max if below target_rating
    if achieved_rating < target_rating:
        for enc in enclosures:
            # Sort species in enclosure by base_rating descending
            for sid in sorted(
                enc.species_counts.keys(),
                key=lambda s: -SPECIES_CATALOG[s].base_rating,
            ):
                spec = SPECIES_CATALOG[sid]
                while (
                    achieved_rating < target_rating
                    and enc.species_counts[sid] < spec.social_max
                    and enc.total_population < enc.max_allowed_population()
                    and spent + spec.base_cost <= budget
                ):
                    enc.species_counts[sid] += 1
                    spent += spec.base_cost
                    achieved_rating += spec.base_rating

    return enclosures


STARTER_SPECIES: tuple[str, ...] = (
    "Struthiomimus",
    "Triceratops",
    "Edmontosaurus",
    "Corythosaurus",
    "Parasaurolophus",
    "Ceratosaurus",
    "Dilophosaurus",
)


@dataclass
class IncubationDecision:
    species_id: str
    count: int
    reason: str
    target_enclosure_id: Optional[str]
    needs_new_enclosure: bool
    theme: str
    apply_genetics: bool = False


@dataclass
class _NormalizedEnclosure:
    enc_id: str
    species_counts: dict[str, int]
    species_set: set[str]
    area_m2: float
    theme: str

    @property
    def total_population(self) -> int:
        return sum(self.species_counts.values())

    @property
    def pop_max(self) -> int:
        known = [SPECIES_CATALOG[s].pop_max for s in self.species_set if s in SPECIES_CATALOG]
        return min(known) if known else 999


def _extract_viable_species(world: WorldModel) -> list[str]:
    campaign = getattr(world, "campaign", None)
    raw_genomes = getattr(campaign, "viable_genomes", None) if campaign is not None else None
    if not raw_genomes:
        return []
    viable: list[str] = []
    for entry in raw_genomes:
        if isinstance(entry, str):
            sid = entry
        elif isinstance(entry, dict):
            sid = str(entry.get("species_id") or "")
        else:
            sid = str(getattr(entry, "species_id", "") or "")
        if sid in SPECIES_CATALOG and sid not in viable:
            viable.append(sid)
    return viable


def _normalize_enclosures(
    world: WorldModel,
    live_dinos: list[Any],
    live_pop: dict[str, int],
) -> list[_NormalizedEnclosure]:
    raw_enclosures = getattr(world, "enclosures", None) or {}
    if not isinstance(raw_enclosures, dict):
        return []

    out: list[_NormalizedEnclosure] = []
    for enc_id, enc_obj in raw_enclosures.items():
        if isinstance(enc_obj, EnclosurePlan):
            counts = dict(enc_obj.species_counts)
            out.append(
                _NormalizedEnclosure(
                    enc_id=enc_obj.enclosure_id or str(enc_id),
                    species_counts=counts,
                    species_set=set(counts.keys()),
                    area_m2=float(enc_obj.required_area_m2),
                    theme=enc_obj.theme,
                )
            )
            continue

        if not isinstance(enc_obj, dict):
            continue

        radius_m = float(enc_obj.get("radius_m") or 0.0)
        area_m2 = math.pi * radius_m * radius_m if radius_m > 0.0 else 0.0
        theme = str(enc_obj.get("theme") or "general")
        listed_species = [str(s) for s in (enc_obj.get("species") or []) if s]

        raw_counts = enc_obj.get("species_counts")
        if isinstance(raw_counts, dict):
            counts = {str(k): int(v) for k, v in raw_counts.items() if int(v) >= 0}
        else:
            counts = {}
            centroid = enc_obj.get("centroid")
            has_positions = any(getattr(d, "position", None) is not None for d in live_dinos)
            if centroid is not None and len(centroid) >= 2 and radius_m > 0.0 and has_positions:
                cx, cz = float(centroid[0]), float(centroid[1])
                bound = radius_m * 1.25
                for d in live_dinos:
                    pos = getattr(d, "position", None)
                    if pos is None:
                        continue
                    if math.hypot(float(pos.x) - cx, float(pos.z) - cz) <= bound:
                        sid = getattr(d, "species", "")
                        if sid:
                            counts[sid] = counts.get(sid, 0) + 1
            elif listed_species:
                for sid in listed_species:
                    counts[sid] = live_pop.get(sid, 0)

        species_set = set(counts.keys()) | set(listed_species)
        for sid in listed_species:
            counts.setdefault(sid, 0)
        out.append(
            _NormalizedEnclosure(
                enc_id=str(enc_obj.get("enclosure_id") or enc_id),
                species_counts=counts,
                species_set=species_set,
                area_m2=area_m2,
                theme=theme,
            )
        )
    return out


def _select_candidate_pool(
    viable_ids: list[str],
    max_comfort_threshold: float,
    perfect_world: bool,
) -> list[SpeciesSpec]:
    if viable_ids:
        base_pool = [SPECIES_CATALOG[s] for s in viable_ids]
    elif perfect_world:
        base_pool = list(SPECIES_CATALOG.values())
    else:
        base_pool = [SPECIES_CATALOG[s] for s in STARTER_SPECIES if s in SPECIES_CATALOG]

    filtered = [sp for sp in base_pool if sp.comfort_threshold <= max_comfort_threshold]
    if perfect_world and max_comfort_threshold >= 0.65:
        extra = [sp for sp in base_pool if sp.comfort_threshold > max_comfort_threshold]
        filtered.extend(extra)
    return filtered


def _sort_candidates(
    specs: list[SpeciesSpec],
    live_pop: dict[str, int],
    *,
    perfect_world: bool,
    needs_prestige: bool,
    needs_variety: bool,
) -> list[SpeciesSpec]:
    def key_fn(sp: SpeciesSpec) -> tuple[int, float, float]:
        uncollected_rank = 0 if live_pop.get(sp.species_id, 0) == 0 else 1
        roi = (sp.base_rating / max(1, sp.base_cost)) * 100_000.0
        if perfect_world or (needs_prestige and not needs_variety):
            return (uncollected_rank, -float(sp.base_rating), -roi)
        return (uncollected_rank, -roi, -float(sp.base_rating))

    return sorted(specs, key=key_fn)


def plan_next_incubation(
    world: WorldModel,
    budget: float,
    *,
    max_comfort_threshold: float = 0.65,
    perfect_world: bool = False,
) -> Optional[IncubationDecision]:
    """Select the next dinosaur incubation action from live WorldModel telemetry.

    Decision order:
      (a) Top up an under-social or aging species in an existing compatible enclosure.
      (b) Add a new compatible species to an existing enclosure for variety.
      (c) Request a new enclosure (`needs_new_enclosure=True`) for an uncollected
          or high-ROI species (enabling genetic upgrades in `perfect_world`).
    """
    if budget <= 0.0:
        return None

    live_dinos = [d for d in (getattr(world, "dinosaurs", None) or []) if not getattr(d, "is_dead", False)]
    live_pop: dict[str, int] = {}
    aging_pop: dict[str, int] = {}
    for d in live_dinos:
        sid = getattr(d, "species", "")
        if not sid:
            continue
        live_pop[sid] = live_pop.get(sid, 0) + 1
        spec = SPECIES_CATALOG.get(sid)
        age = getattr(d, "age", None)
        lifespan = getattr(d, "lifespan", None)
        if lifespan is None and spec is not None:
            lifespan = spec.lifespan_min
        if age is not None and lifespan is not None and float(lifespan) > 0.0:
            if float(age) >= 0.75 * float(lifespan):
                aging_pop[sid] = aging_pop.get(sid, 0) + 1

    viable_ids = _extract_viable_species(world)
    candidates = _select_candidate_pool(viable_ids, max_comfort_threshold, perfect_world)
    if not candidates:
        return None
    allowed_ids = {sp.species_id for sp in candidates}
    enclosures = _normalize_enclosures(world, live_dinos, live_pop)

    ratings = getattr(world, "ratings", None)
    target_species = getattr(ratings, "target_species", None) if ratings else None
    species_count = getattr(ratings, "species_count", None) if ratings else None
    target_prestige = getattr(ratings, "target_prestige", None) if ratings else None
    dino_prestige = getattr(ratings, "dino_prestige", None) if ratings else None
    needs_variety = bool(
        target_species is not None and species_count is not None and species_count < target_species
    )
    needs_prestige = bool(
        target_prestige is not None and dino_prestige is not None and dino_prestige < target_prestige
    )

    # (a.1) Top up under-social species in existing enclosures
    for enc in enclosures:
        for sid, cnt in enc.species_counts.items():
            spec = SPECIES_CATALOG.get(sid)
            if spec is None or (viable_ids and sid not in viable_ids):
                continue
            if 0 < cnt < spec.social_min and budget >= spec.base_cost:
                headroom = enc.pop_max - enc.total_population
                if headroom >= 1:
                    count = min(spec.social_min - cnt, headroom, int(budget // spec.base_cost))
                    if count >= 1:
                        return IncubationDecision(
                            species_id=sid,
                            count=count,
                            reason=f"top_up_under_social:{sid}",
                            target_enclosure_id=enc.enc_id,
                            needs_new_enclosure=False,
                            theme=spec.biome_theme,
                            apply_genetics=perfect_world,
                        )

    if not enclosures:
        for sid, cnt in live_pop.items():
            spec = SPECIES_CATALOG.get(sid)
            if spec is None or (viable_ids and sid not in viable_ids):
                continue
            if 0 < cnt < spec.social_min and budget >= spec.base_cost:
                count = min(spec.social_min - cnt, int(budget // spec.base_cost))
                if count >= 1:
                    return IncubationDecision(
                        species_id=sid,
                        count=count,
                        reason=f"top_up_under_social:{sid}",
                        target_enclosure_id=None,
                        needs_new_enclosure=False,
                        theme=spec.biome_theme,
                        apply_genetics=perfect_world,
                    )

    # (a.2) Replenish aging species (age >= 0.75 * lifespan)
    for sid, aging_cnt in aging_pop.items():
        if aging_cnt <= 0:
            continue
        spec = SPECIES_CATALOG.get(sid)
        if spec is None or (viable_ids and sid not in viable_ids):
            continue
        if budget < spec.base_cost:
            continue
        healthy = live_pop.get(sid, 0) - aging_cnt
        if healthy >= spec.social_min and not perfect_world:
            continue
        for enc in enclosures:
            if sid in enc.species_set:
                cur_cnt = enc.species_counts.get(sid, 0)
                if cur_cnt < spec.social_max and enc.total_population < enc.pop_max:
                    return IncubationDecision(
                        species_id=sid,
                        count=1,
                        reason=f"replenish_aging:{sid}",
                        target_enclosure_id=enc.enc_id,
                        needs_new_enclosure=False,
                        theme=spec.biome_theme,
                        apply_genetics=perfect_world,
                    )
        if not enclosures and live_pop.get(sid, 0) < spec.social_max:
            return IncubationDecision(
                species_id=sid,
                count=1,
                reason=f"replenish_aging:{sid}",
                target_enclosure_id=None,
                needs_new_enclosure=False,
                theme=spec.biome_theme,
                apply_genetics=perfect_world,
            )

    ranked = _sort_candidates(
        [sp for sp in candidates if sp.species_id in allowed_ids],
        live_pop,
        perfect_world=perfect_world,
        needs_prestige=needs_prestige,
        needs_variety=needs_variety,
    )

    # (b) Add a new compatible species to an existing enclosure for variety
    for spec in ranked:
        if spec.base_cost * spec.social_min > budget:
            continue
        desired = min(spec.social_max, max(spec.social_min, 2))
        if spec.base_cost * desired > budget:
            desired = spec.social_min
        for enc in enclosures:
            if spec.species_id in enc.species_set:
                continue
            if enc.area_m2 > 0.0 and enc.area_m2 < spec.min_area_m2 * 0.75:
                continue
            if not all(
                are_compatible(SPECIES_CATALOG[ex], spec)
                for ex in enc.species_set
                if ex in SPECIES_CATALOG
            ):
                continue
            new_cap = min(enc.pop_max, spec.pop_max)
            count = desired
            if enc.total_population + count > new_cap:
                count = spec.social_min
            if enc.total_population + count <= new_cap and count * spec.base_cost <= budget:
                return IncubationDecision(
                    species_id=spec.species_id,
                    count=count,
                    reason=f"add_variety_to_enclosure:{enc.enc_id}",
                    target_enclosure_id=enc.enc_id,
                    needs_new_enclosure=False,
                    theme=spec.biome_theme,
                    apply_genetics=perfect_world,
                )

    # If campaign targets are explicitly satisfied and not in perfect_world, stop expanding
    targets_met = (
        not perfect_world
        and target_species is not None
        and target_species > 0
        and species_count is not None
        and species_count >= target_species
        and target_prestige is not None
        and target_prestige > 0
        and dino_prestige is not None
        and dino_prestige >= target_prestige
    )
    if targets_met:
        return None

    # (c) Request a new enclosure for an uncollected or high-ROI species
    for spec in ranked:
        if perfect_world and live_pop.get(spec.species_id, 0) >= spec.social_max:
            continue
        desired = min(spec.social_max, max(spec.social_min, 2))
        if spec.base_cost * desired > budget:
            desired = spec.social_min
        if spec.base_cost * desired > budget:
            continue
        is_uncollected = live_pop.get(spec.species_id, 0) == 0
        return IncubationDecision(
            species_id=spec.species_id,
            count=desired,
            reason="new_enclosure_uncollected" if is_uncollected else "new_enclosure_high_roi",
            target_enclosure_id=None,
            needs_new_enclosure=True,
            theme=spec.biome_theme,
            apply_genetics=perfect_world,
        )

    return None
