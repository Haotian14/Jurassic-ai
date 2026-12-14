"""Island-specific risk, economic, and layout profiles for JWE1 campaign & sandbox."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class IslandProfile:
    """Per-island tuning parameters for PhaseFSM, StrategicOptimizer & PerfectWorld."""

    island_id: str
    emergency_cash_floor: float
    storm_priority: float  # 0..1
    storm_defense_required: bool
    target_dino_rating: float
    target_species_count: int
    enclosure_radius_m: float
    debt_recovery_mode: bool
    wild_dino_capture: bool
    preferred_wall_element: str


_ISLAND_PROFILES: dict[str, IslandProfile] = {
    "Matanceros": IslandProfile(
        island_id="Matanceros",
        emergency_cash_floor=250_000.0,
        storm_priority=0.15,
        storm_defense_required=False,
        target_dino_rating=1500.0,
        target_species_count=6,
        enclosure_radius_m=42.0,
        debt_recovery_mode=False,
        wild_dino_capture=False,
        preferred_wall_element="WireElement",
    ),
    "Muerta": IslandProfile(
        island_id="Muerta",
        emergency_cash_floor=450_000.0,
        storm_priority=0.80,
        storm_defense_required=True,
        target_dino_rating=2500.0,
        target_species_count=8,
        enclosure_radius_m=40.0,
        debt_recovery_mode=False,
        wild_dino_capture=False,
        preferred_wall_element="WireElement",
    ),
    "Tacano": IslandProfile(
        island_id="Tacano",
        emergency_cash_floor=350_000.0,
        storm_priority=0.45,
        storm_defense_required=False,
        target_dino_rating=3500.0,
        target_species_count=10,
        enclosure_radius_m=42.0,
        debt_recovery_mode=True,
        wild_dino_capture=False,
        preferred_wall_element="WireElement",
    ),
    "Pena": IslandProfile(
        island_id="Pena",
        emergency_cash_floor=500_000.0,
        storm_priority=0.95,
        storm_defense_required=True,
        target_dino_rating=4000.0,
        target_species_count=10,
        enclosure_radius_m=28.0,
        debt_recovery_mode=False,
        wild_dino_capture=False,
        preferred_wall_element="HeavySteelElectricFence",
    ),
    "Sorna": IslandProfile(
        island_id="Sorna",
        emergency_cash_floor=550_000.0,
        storm_priority=0.85,
        storm_defense_required=True,
        target_dino_rating=5000.0,
        target_species_count=12,
        enclosure_radius_m=45.0,
        debt_recovery_mode=False,
        wild_dino_capture=True,
        preferred_wall_element="HeavySteelElectricFence",
    ),
    "Nublar": IslandProfile(
        island_id="Nublar",
        emergency_cash_floor=250_000.0,
        storm_priority=0.25,
        storm_defense_required=True,
        target_dino_rating=6000.0,
        target_species_count=16,
        enclosure_radius_m=45.0,
        debt_recovery_mode=False,
        wild_dino_capture=False,
        preferred_wall_element="HeavySteelElectricFence",
    ),
}

_ALIASES: tuple[tuple[str, str], ...] = (
    ("matanceros", "Matanceros"),
    ("muerta", "Muerta"),
    ("tacano", "Tacano"),
    ("pena", "Pena"),
    ("sorna", "Sorna"),
    ("nublar", "Nublar"),
    ("sandbox", "Nublar"),
)


def get_island_profile(island_id: Optional[str]) -> IslandProfile:
    """Resolve an IslandProfile from a raw JWE1 island_id string (safe default if unknown)."""
    if not island_id:
        return _ISLAND_PROFILES["Matanceros"]
    low = island_id.strip().lower().replace("ñ", "n")
    for token, canonical in _ALIASES:
        if token in low:
            return _ISLAND_PROFILES[canonical]
    return IslandProfile(
        island_id=island_id,
        emergency_cash_floor=250_000.0,
        storm_priority=0.30,
        storm_defense_required=False,
        target_dino_rating=2000.0,
        target_species_count=8,
        enclosure_radius_m=42.0,
        debt_recovery_mode=False,
        wild_dino_capture=False,
        preferred_wall_element="WireElement",
    )
