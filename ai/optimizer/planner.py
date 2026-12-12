"""Dinosaur ROI calculator and optimal modular cohabitation enclosure planner."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from .species_db import SPECIES_CATALOG, SpeciesSpec, are_compatible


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
