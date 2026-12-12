"""Pydantic v2 models matching protocol/state.schema.json & command.schema.json (v0.1.0)."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class Vec3(BaseModel):
    x: float
    y: float
    z: float


class ParkState(BaseModel):
    model_config = ConfigDict(extra="allow")

    cash: float
    income_per_min: Optional[float] = None
    star_rating: Optional[float] = None
    dinosaur_rating: Optional[float] = None
    facility_rating: Optional[float] = None
    guest_count: Optional[int] = None
    shelters_open: Optional[bool] = None


class WeatherState(BaseModel):
    model_config = ConfigDict(extra="allow")

    state: Optional[str] = None
    storm_warning: Optional[bool] = None
    severity: Optional[float] = None
    active_storm_count: Optional[int] = None
    total_storm_count: Optional[int] = None


class DinosaurState(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    species: str
    name: Optional[str] = None
    rating: Optional[float] = None
    health: Optional[float] = None
    comfort: Optional[float] = None
    comfort_threshold: Optional[float] = None
    food: Optional[float] = None
    water: Optional[float] = None
    age: Optional[float] = None
    is_dead: Optional[bool] = None
    is_diseased: Optional[bool] = None
    disease_id: Optional[str] = None
    is_sedated: Optional[bool] = None
    is_escaped: Optional[bool] = None
    is_panicking: Optional[bool] = None
    position: Optional[Vec3] = None


class BuildingState(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    type: str = "building"
    name: Optional[str] = None
    is_powered: Optional[bool] = None
    is_damaged: Optional[bool] = None
    is_under_repair: Optional[bool] = None
    health: Optional[float] = None
    feeder_reserves: Optional[float] = None
    position: Optional[Vec3] = None


class GameStateSnapshot(BaseModel):
    model_config = ConfigDict(extra="ignore")

    schema_version: Literal["0.1.0"]
    seq: int = Field(ge=0)
    timestamp_ms: int = Field(ge=0)
    game_time_sec: Optional[float] = None
    is_paused: Optional[bool] = None
    island_id: Optional[str] = None
    park: ParkState
    weather: Optional[WeatherState] = None
    dinosaurs: list[DinosaurState] = Field(default_factory=list)
    buildings: list[BuildingState] = Field(default_factory=list)
    alerts: list[dict[str, Any]] = Field(default_factory=list)


CommandType = Literal[
    "ping",
    "shelter_open_all",
    "shelter_close_all",
    "acu_tranquilize",
    "acu_transport",
    "ranger_medicate",
    "ranger_repair",
    "ranger_resupply_feeder",
    "hatchery_incubate",
    "hatchery_release",
    "build_place",
    "fence_place",
]

CommandPriority = Literal["emergency", "high", "normal", "low"]


class CommandItem(BaseModel):
    cmd_id: str
    type: CommandType
    priority: CommandPriority = "normal"
    params: dict[str, Any] = Field(default_factory=dict)


class CommandBatch(BaseModel):
    schema_version: Literal["0.1.0"] = "0.1.0"
    kind: Literal["command_batch"] = "command_batch"
    batch_id: str
    issued_at_ms: int = Field(ge=0)
    ttl_ms: int = Field(default=5000, ge=100)
    commands: list[CommandItem]


class CommandResult(BaseModel):
    cmd_id: str
    status: Literal["ok", "rejected", "unsupported", "expired", "error"]
    error_code: Optional[str] = None
    message: Optional[str] = None


class CommandAck(BaseModel):
    schema_version: Literal["0.1.0"]
    kind: Literal["command_ack"]
    batch_id: str
    processed_at_ms: int = Field(ge=0)
    results: list[CommandResult] = Field(default_factory=list)
