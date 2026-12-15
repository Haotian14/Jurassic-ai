"""Curated JWE1 base-game species dataset for ROI and cohabitation optimization."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

DietType = Literal["herbivore", "carnivore"]
SizeClass = Literal["small_herbivore", "armored_herbivore", "hadrosaur", "sauropod", "small_carnivore", "large_carnivore"]


@dataclass(frozen=True)
class SpeciesSpec:
    species_id: str
    display_name: str
    diet: DietType
    size_class: SizeClass
    base_rating: int
    base_cost: int
    social_min: int
    social_max: int
    pop_min: int
    pop_max: int
    min_area_m2: int
    comfort_threshold: float  # 0..1
    forest_ratio: float = 0.25
    grassland_ratio: float = 0.60
    water_ratio: float = 0.15
    biome_theme: str = "temperate_meadow"
    fence_security_level: int = 1
    lifespan_min: float = 60.0


# Verified JWE1 1.12.4 building IDs (docs/research/01_auto_build.md & 02_park_perception.md)
REAL_BUILDING_IDS: dict[str, str] = {
    "power_small": "PowerStationSmall",
    "power_medium": "PowerStationMedium",
    "power_large": "PowerStationLarge",
    "substation": "PowerSubStation",
    "substation_large": "PowerSubStation_Large",
    "expedition": "ExpeditionCentre",
    "fossil_lab": "Laboratory",
    "research": "ResearchCenter",
    "acu": "ACU",
    "ranger": "RangerCentre",
    "hatchery": "Hatchery",  # Matanceros BuildFoundation.Confirm and live building state
    "viewing_gallery": "ViewingGallery",
    "viewing_platform": "ViewingPlatform",
    "hotel": "Hotel",
    "monorail_station": "MonorailStation",
    "shelter": "VisitorShelter",
    "fast_food": "FastFood",
    "restaurant": "Restaurant",
    "clothes_shop": "ClothesShop",
    "arcade": "Arcade",
    "restroom": "Restroom",
    "storm_defense": "StormDefenceStation",
    "gate": "RangerGate",
    "herbivore_feeder": "HerbivoreFeeder_Ground",
    "carnivore_feeder": "CarnivoreFeeder",
}


# Core JWE1 base-game species spanning early (Matanceros) to 5-star endgame
SPECIES_CATALOG: dict[str, SpeciesSpec] = {
    "Struthiomimus": SpeciesSpec(
        "Struthiomimus", "Struthiomimus", "herbivore", "small_herbivore",
        base_rating=14, base_cost=30_000, social_min=1, social_max=10, pop_min=0, pop_max=20,
        min_area_m2=2_500, comfort_threshold=0.45,
        forest_ratio=0.15, grassland_ratio=0.70, water_ratio=0.15,
        biome_theme="open_savanna", fence_security_level=1, lifespan_min=55.0,
    ),
    "Triceratops": SpeciesSpec(
        "Triceratops", "Triceratops", "herbivore", "armored_herbivore",
        base_rating=42, base_cost=100_000, social_min=1, social_max=6, pop_min=0, pop_max=16,
        min_area_m2=4_500, comfort_threshold=0.55,
        forest_ratio=0.25, grassland_ratio=0.60, water_ratio=0.15,
        biome_theme="temperate_meadow", fence_security_level=1, lifespan_min=68.0,
    ),
    "Edmontosaurus": SpeciesSpec(
        "Edmontosaurus", "Edmontosaurus", "herbivore", "hadrosaur",
        base_rating=32, base_cost=75_000, social_min=1, social_max=10, pop_min=0, pop_max=21,
        min_area_m2=5_000, comfort_threshold=0.50,
        forest_ratio=0.25, grassland_ratio=0.60, water_ratio=0.15,
        biome_theme="temperate_meadow", fence_security_level=1, lifespan_min=65.0,
    ),
    "Corythosaurus": SpeciesSpec(
        "Corythosaurus", "Corythosaurus", "herbivore", "hadrosaur",
        base_rating=34, base_cost=80_000, social_min=2, social_max=11, pop_min=0, pop_max=21,
        min_area_m2=5_000, comfort_threshold=0.55,
        forest_ratio=0.30, grassland_ratio=0.55, water_ratio=0.15,
        biome_theme="river_floodplain", fence_security_level=1, lifespan_min=65.0,
    ),
    "Parasaurolophus": SpeciesSpec(
        "Parasaurolophus", "Parasaurolophus", "herbivore", "hadrosaur",
        base_rating=38, base_cost=95_000, social_min=4, social_max=12, pop_min=0, pop_max=22,
        min_area_m2=5_500, comfort_threshold=0.55,
        forest_ratio=0.30, grassland_ratio=0.55, water_ratio=0.15,
        biome_theme="river_floodplain", fence_security_level=1, lifespan_min=68.0,
    ),
    "Ankylosaurus": SpeciesSpec(
        "Ankylosaurus", "Ankylosaurus", "herbivore", "armored_herbivore",
        base_rating=68, base_cost=175_000, social_min=1, social_max=4, pop_min=0, pop_max=8,
        min_area_m2=5_000, comfort_threshold=0.65,
        forest_ratio=0.35, grassland_ratio=0.50, water_ratio=0.15,
        biome_theme="rocky_highlands", fence_security_level=2, lifespan_min=75.0,
    ),
    "Stegosaurus": SpeciesSpec(
        "Stegosaurus", "Stegosaurus", "herbivore", "armored_herbivore",
        base_rating=72, base_cost=190_000, social_min=5, social_max=10, pop_min=0, pop_max=18,
        min_area_m2=7_000, comfort_threshold=0.65,
        forest_ratio=0.35, grassland_ratio=0.50, water_ratio=0.15,
        biome_theme="fern_woodland", fence_security_level=2, lifespan_min=72.0,
    ),
    "Diplodocus": SpeciesSpec(
        "Diplodocus", "Diplodocus", "herbivore", "sauropod",
        base_rating=105, base_cost=300_000, social_min=1, social_max=8, pop_min=0, pop_max=24,
        min_area_m2=9_500, comfort_threshold=0.50,
        forest_ratio=0.40, grassland_ratio=0.45, water_ratio=0.15,
        biome_theme="lush_forest", fence_security_level=1, lifespan_min=90.0,
    ),
    "Brachiosaurus": SpeciesSpec(
        "Brachiosaurus", "Brachiosaurus", "herbivore", "sauropod",
        base_rating=138, base_cost=450_000, social_min=1, social_max=5, pop_min=0, pop_max=25,
        min_area_m2=13_000, comfort_threshold=0.65,
        forest_ratio=0.50, grassland_ratio=0.35, water_ratio=0.15,
        biome_theme="redwood_canopy", fence_security_level=2, lifespan_min=105.0,
    ),
    "Camarasaurus": SpeciesSpec(
        "Camarasaurus", "Camarasaurus", "herbivore", "sauropod",
        base_rating=98, base_cost=280_000, social_min=2, social_max=7, pop_min=0, pop_max=22,
        min_area_m2=11_000, comfort_threshold=0.65,
        forest_ratio=0.45, grassland_ratio=0.40, water_ratio=0.15,
        biome_theme="lush_forest", fence_security_level=2, lifespan_min=95.0,
    ),
    "Ceratosaurus": SpeciesSpec(
        "Ceratosaurus", "Ceratosaurus", "carnivore", "large_carnivore",
        base_rating=76, base_cost=210_000, social_min=1, social_max=3, pop_min=0, pop_max=20,
        min_area_m2=6_500, comfort_threshold=0.50,
        forest_ratio=0.30, grassland_ratio=0.55, water_ratio=0.15,
        biome_theme="arid_scrubland", fence_security_level=2, lifespan_min=62.0,
    ),
    "Dilophosaurus": SpeciesSpec(
        "Dilophosaurus", "Dilophosaurus", "carnivore", "small_carnivore",
        base_rating=56, base_cost=145_000, social_min=2, social_max=12, pop_min=0, pop_max=16,
        min_area_m2=4_500, comfort_threshold=0.55,
        forest_ratio=0.35, grassland_ratio=0.50, water_ratio=0.15,
        biome_theme="jungle_thicket", fence_security_level=2, lifespan_min=55.0,
    ),
    "Velociraptor": SpeciesSpec(
        "Velociraptor", "Velociraptor", "carnivore", "small_carnivore",
        base_rating=84, base_cost=250_000, social_min=2, social_max=6, pop_min=0, pop_max=16,
        min_area_m2=5_500, comfort_threshold=0.75,
        forest_ratio=0.40, grassland_ratio=0.45, water_ratio=0.15,
        biome_theme="jungle_thicket", fence_security_level=3, lifespan_min=58.0,
    ),
    "Metricanthosaurus": SpeciesSpec(
        "Metricanthosaurus", "Metriacanthosaurus", "carnivore", "large_carnivore",
        base_rating=88, base_cost=270_000, social_min=1, social_max=2, pop_min=0, pop_max=15,
        min_area_m2=6_500, comfort_threshold=0.55,
        forest_ratio=0.30, grassland_ratio=0.55, water_ratio=0.15,
        biome_theme="coastal_scrub", fence_security_level=3, lifespan_min=65.0,
    ),
    "Tyrannosaurus": SpeciesSpec(
        "Tyrannosaurus", "Tyrannosaurus Rex", "carnivore", "large_carnivore",
        base_rating=241, base_cost=1_960_000, social_min=1, social_max=1, pop_min=0, pop_max=15,
        min_area_m2=10_000, comfort_threshold=0.65,
        forest_ratio=0.35, grassland_ratio=0.50, water_ratio=0.15,
        biome_theme="ancient_forest", fence_security_level=4, lifespan_min=85.0,
    ),
    "IndominusRex": SpeciesSpec(
        "IndominusRex", "Indominus Rex", "carnivore", "large_carnivore",
        base_rating=306, base_cost=2_500_000, social_min=1, social_max=1, pop_min=0, pop_max=10,
        min_area_m2=11_000, comfort_threshold=0.75,
        forest_ratio=0.45, grassland_ratio=0.40, water_ratio=0.15,
        biome_theme="restricted_apex", fence_security_level=4, lifespan_min=95.0,
    ),
}


def are_compatible(a: SpeciesSpec, b: SpeciesSpec) -> bool:
    """Return True if two JWE1 species can safely cohabitate without hunting/fighting."""
    if a.species_id == b.species_id:
        return True
    # Herbivores & sauropods always cohabitate peacefully
    if a.diet == "herbivore" and b.diet == "herbivore":
        return True
    # Large carnivores + small carnivores cohabitate in JWE1 (except Indominus kills everything!)
    if a.species_id == "IndominusRex" or b.species_id == "IndominusRex":
        return False
    pair = {a.size_class, b.size_class}
    if pair == {"large_carnivore", "small_carnivore"}:
        return True
    if pair == {"large_carnivore", "sauropod"} or pair == {"small_carnivore", "sauropod"}:
        return True
    return False
