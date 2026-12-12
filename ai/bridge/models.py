"""Pydantic v2 models matching protocol/state.schema.json & command.schema.json (v0.2.0 + v0.1.0)."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _coerce_str_id(v: Any) -> Any:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return str(int(v)) if float(v).is_integer() else str(v)
    return v


def _coerce_str_id_list(v: Any) -> Any:
    if isinstance(v, list):
        return [str(_coerce_str_id(item)) for item in v if item is not None]
    return v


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


class SabotageState(BaseModel):
    model_config = ConfigDict(extra="allow")

    active: Optional[bool] = None
    all_gates_open: Optional[bool] = None
    dino_poisoning: Optional[bool] = None
    power_failure: Optional[bool] = None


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

    @field_validator("id", mode="before")
    @classmethod
    def _v_id(cls, v: Any) -> Any:
        return _coerce_str_id(v)


class BuildingState(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    type: str = "building"
    name: Optional[str] = None
    is_complete: Optional[bool] = None
    is_operational: Optional[bool] = None
    is_powered: Optional[bool] = None
    is_supplied: Optional[bool] = None
    is_damaged: Optional[bool] = None
    is_under_repair: Optional[bool] = None
    is_turned_off: Optional[bool] = None
    is_surging: Optional[bool] = None
    is_sabotaged: Optional[bool] = None
    health: Optional[float] = None
    feeder_reserves: Optional[float] = None
    is_hatchery: Optional[bool] = None
    hatchery_id: Optional[str] = None
    hatchery_ready_count: Optional[int] = None
    position: Optional[Vec3] = None

    @field_validator("id", mode="before")
    @classmethod
    def _v_id(cls, v: Any) -> Any:
        return _coerce_str_id(v)

    @field_validator("hatchery_id", mode="before")
    @classmethod
    def _v_hatchery_id(cls, v: Any) -> Any:
        return _coerce_str_id(v) if v is not None else None


class BrokenFenceState(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    network: Optional[str] = None
    element_type: Optional[str] = None
    is_under_repair: Optional[bool] = None
    position: Optional[Vec3] = None

    @field_validator("id", mode="before")
    @classmethod
    def _v_id(cls, v: Any) -> Any:
        return _coerce_str_id(v)


class RatingsState(BaseModel):
    model_config = ConfigDict(extra="allow")

    island_stars: Optional[float] = None
    dinosaur_stars: Optional[float] = None
    visitor_stars: Optional[float] = None
    dino_variety: Optional[float] = None
    dino_welfare: Optional[float] = None
    dino_visibility: Optional[float] = None
    safety: Optional[float] = None
    capacity: Optional[float] = None
    food: Optional[float] = None
    drink: Optional[float] = None
    fun: Optional[float] = None
    shopping: Optional[float] = None
    toilet: Optional[float] = None
    transport: Optional[float] = None


class GuestsState(BaseModel):
    model_config = ConfigDict(extra="allow")

    total: Optional[int] = None
    capacity: Optional[int] = None


class PowerState(BaseModel):
    model_config = ConfigDict(extra="allow")

    actual_output: Optional[float] = None
    desired_usage: Optional[float] = None
    total_output: Optional[float] = None
    total_usage: Optional[float] = None
    surge_count: Optional[int] = None
    outage_building_ids: list[str] = Field(default_factory=list)

    @field_validator("outage_building_ids", mode="before")
    @classmethod
    def _v_outage_ids(cls, v: Any) -> Any:
        return _coerce_str_id_list(v)


class ReputationState(BaseModel):
    model_config = ConfigDict(extra="allow")

    ent: Optional[float] = None
    sci: Optional[float] = None
    sec: Optional[float] = None


class ContractEntry(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    division: Optional[str] = None
    state: Optional[str] = None

    @field_validator("id", mode="before")
    @classmethod
    def _v_id(cls, v: Any) -> Any:
        return _coerce_str_id(v)


class CampaignState(BaseModel):
    model_config = ConfigDict(extra="allow")

    free_expedition_teams: Optional[int] = None
    free_extraction_slots: Optional[int] = None
    junk_fossil_ids: list[int] = Field(default_factory=list)
    extractable_fossil_ids: list[int] = Field(default_factory=list)
    dead_dino_ids: list[str] = Field(default_factory=list)
    unlocked_islands: list[str] = Field(default_factory=list)
    available_dig_site_ids: list[str] = Field(default_factory=list)
    offered_contracts: list[ContractEntry] = Field(default_factory=list)
    active_contracts: list[ContractEntry] = Field(default_factory=list)
    completed_contracts: list[ContractEntry] = Field(default_factory=list)

    @field_validator("junk_fossil_ids", "extractable_fossil_ids", mode="before")
    @classmethod
    def _v_int_id_lists(cls, v: Any) -> Any:
        if isinstance(v, list):
            out: list[int] = []
            for item in v:
                if item is not None:
                    out.append(int(item))
            return out
        return v

    @field_validator("dead_dino_ids", mode="before")
    @classmethod
    def _v_dead_dino_ids(cls, v: Any) -> Any:
        return _coerce_str_id_list(v)


# ---------------------------------------------------------------------------
# Protocol v0.2.0 Rate-Split Telemetry Frames
# ---------------------------------------------------------------------------


class FastFrame(BaseModel):
    """[JAI_FAST] 1 Hz emergency & operational telemetry frame."""

    model_config = ConfigDict(extra="ignore")

    schema_version: Literal["0.2.0"] = "0.2.0"
    seq: int = Field(ge=0)
    timestamp_ms: int = Field(ge=0)
    game_time_sec: Optional[float] = None
    is_paused: Optional[bool] = None
    island_id: Optional[str] = None
    park: ParkState
    weather: Optional[WeatherState] = None
    sabotage: Optional[SabotageState] = None
    dinosaurs: list[DinosaurState] = Field(default_factory=list)


class DeltaFrame(BaseModel):
    """[JAI_DELTA] 0.5 Hz buildings & broken fences frame."""

    model_config = ConfigDict(extra="ignore")

    schema_version: Literal["0.2.0"] = "0.2.0"
    seq: int = Field(ge=0)
    timestamp_ms: Optional[int] = Field(default=None, ge=0)
    buildings: list[BuildingState] = Field(default_factory=list)
    broken_fences: list[BrokenFenceState] = Field(default_factory=list)


class MacroFrame(BaseModel):
    """[JAI_MACRO] 0.2 Hz ratings, guests, power, reputation, and campaign frame."""

    model_config = ConfigDict(extra="ignore")

    schema_version: Literal["0.2.0"] = "0.2.0"
    seq: int = Field(ge=0)
    timestamp_ms: Optional[int] = Field(default=None, ge=0)
    ratings: Optional[RatingsState] = None
    guests: Optional[GuestsState] = None
    power: Optional[PowerState] = None
    reputation: Optional[ReputationState] = None
    campaign: Optional[CampaignState] = None


class MapChunk(BaseModel):
    """[JAI_MAP] Chunked buildable area mask frame."""

    model_config = ConfigDict(extra="allow")

    schema_version: Literal["0.2.0"] = "0.2.0"
    map_id: Optional[str] = None
    seq: Optional[int] = Field(default=None, ge=0)
    island_id: Optional[str] = None
    chunk_index: int = Field(default=0, ge=0)
    total_chunks: int = Field(default=1, ge=1)
    origin: Optional[Vec3] = None
    size: Optional[Vec3] = None
    step_m: Optional[float] = None
    row_start: Optional[int] = Field(default=None, ge=0)
    cols: Optional[int] = Field(default=None, ge=1)
    rows: Optional[int] = Field(default=None, ge=1)
    row_data: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Unified / Legacy Snapshot (v0.1.0 + v0.2.0 fused view)
# ---------------------------------------------------------------------------


class GameStateSnapshot(BaseModel):
    model_config = ConfigDict(extra="ignore")

    schema_version: Literal["0.1.0", "0.2.0"] = "0.1.0"
    seq: int = Field(ge=0)
    timestamp_ms: int = Field(ge=0)
    game_time_sec: Optional[float] = None
    is_paused: Optional[bool] = None
    island_id: Optional[str] = None
    park: ParkState
    weather: Optional[WeatherState] = None
    sabotage: Optional[SabotageState] = None
    dinosaurs: list[DinosaurState] = Field(default_factory=list)
    buildings: list[BuildingState] = Field(default_factory=list)
    broken_fences: list[BrokenFenceState] = Field(default_factory=list)
    ratings: Optional[RatingsState] = None
    guests: Optional[GuestsState] = None
    power: Optional[PowerState] = None
    reputation: Optional[ReputationState] = None
    campaign: Optional[CampaignState] = None
    alerts: list[dict[str, Any]] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Commands & Acks (v0.2.0 + v0.1.0 compatible)
# ---------------------------------------------------------------------------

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
    "network_place",
    "terrain_brush",
    "expedition_start",
    "fossil_extract",
    "fossil_sell_junk",
    "research_start",
    "dino_remove_carcass",
    "dino_transport",
    "probe_buildable_map",
    "contract_request",
    "contract_accept",
    "contract_collect",
    "island_switch",
]

CommandPriority = Literal["emergency", "high", "normal", "low"]


class CommandItem(BaseModel):
    cmd_id: str
    type: CommandType
    priority: CommandPriority = "normal"
    params: dict[str, Any] = Field(default_factory=dict)


class CommandBatch(BaseModel):
    schema_version: Literal["0.1.0", "0.2.0"] = "0.2.0"
    kind: Literal["command_batch"] = "command_batch"
    batch_id: str
    issued_at_ms: int = Field(ge=0)
    ttl_ms: int = Field(default=5000, ge=100)
    ref_fast_seq: Optional[int] = Field(default=None, ge=0)
    max_seq_lag: Optional[int] = Field(default=None, ge=1)
    commands: list[CommandItem]


class CommandResult(BaseModel):
    model_config = ConfigDict(extra="allow")

    cmd_id: str
    status: Literal["ok", "rejected", "unsupported", "expired", "error"]
    error_code: Optional[str] = None
    message: Optional[str] = None
    entity_id: Optional[str] = None
    actual_pos: Optional[Vec3] = None

    @field_validator("entity_id", mode="before")
    @classmethod
    def _v_entity_id(cls, v: Any) -> Any:
        return _coerce_str_id(v) if v is not None else None


class CommandAck(BaseModel):
    model_config = ConfigDict(extra="allow")

    schema_version: Literal["0.1.0", "0.2.0"] = "0.2.0"
    kind: Literal["command_ack"] = "command_ack"
    batch_id: str
    processed_at_ms: int = Field(ge=0)
    results: list[CommandResult] = Field(default_factory=list)
