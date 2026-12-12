# Track 2 Research: Full Park Perception (JWE1 1.12.4 Cobra Engine)

> **Verification Guarantee**: Every Lua API, method signature, table field, constant, and message type documented below was verified directly by decompiling JWE1 1.12.4 bytecode from `unpacked/Content0/*.lua.bin` using `tools/cobra-tools/modules/formats/utils/luadec/luadec.exe`. Zero symbols are fabricated.

---

## 1. 5-Star Rating & Guest Economy

### 1.1 Primary Data Source: Guest Economy Tick

**Verified in**: `editors.management.parkoverviewscreen.lua.bin` (lines 373–624, 1168–1186), `managers.islandprogressmanager.lua.bin` (lines 288–299), `managers.careerprogressmanager.lua.bin` (lines 451–459, 1694).

```lua
local tWorldAPIs = api.world.GetWorldAPIs()
local parkAPI    = tWorldAPIs.park
local tNewTick   = parkAPI:GetMostRecentGuestEconomyTick()
local tOldTick   = parkAPI:GetHistoricalGuestEconomyTick(5) -- optional delta comparison
```

`GetMostRecentGuestEconomyTick()` returns a table with three sub-tables:
```lua
{
    input        = { ... },
    intermediate = { ... },
    output       = { ... },
}
```
The game's own lookup helper (`ParkOverviewScreen._GetValueForMandate`) resolves any mandate key in priority order `tTick.output[k] -> tTick.intermediate[k] -> tTick.input[k]` (defaulting to `0`).

> **Scale / Normalization**: `islandRating`, `dinosaurRating`, and `visitorRating` are **normalized floats in `[0.0, 1.0]`**, where `1.0 == 5.0 stars` (verified in `CareerProgressManager.AdjustStarRatingForDisplay`, which computes `math.floor(_nIslandRating * 5)`, and line 1694 `if _nIslandRating == 1 then ... MaxIslandRating`). Multiply by `5.0` to produce `[0.0, 5.0]` star ratings for `state.schema.json`. Do **not** apply `AdjustStarRatingForDisplay`—it only visually remaps fractional stars `[0,1] -> [0.2,0.8]` for the Flash HUD widget.

### 1.2 Verified Rating & Guest Mandate Keys

| Category | Verified Key / API Call | Sub-table / Owner | Meaning / Range |
| :--- | :--- | :--- | :--- |
| **Overall Stars** | `islandRating` | `tTick` (`* 5.0`) | Overall park star rating (`[0, 1]` -> `[0, 5]`) |
| **Dino Stars** | `dinosaurRating` | `tTick` (`* 5.0`) | Dinosaur star rating (`[0, 1]` -> `[0, 5]`) |
| **Facility Stars** | `visitorRating` | `tTick` (`* 5.0`) | Facility star rating (`[0, 1]` -> `[0, 5]`) |
| **Dino Variety** | `dinosaurVarietyRating` | `tTick` | Variety sub-score (`[0, 1]`) |
| **Dino Welfare** | `dinosaurWelfareRating` | `tTick` | Welfare sub-score (`[0, 1]`) |
| **Dino Visibility** | `dinosaurVisibilityRating` | `tTick` | Guest dinosaur visibility rating (`[0, 1]`) |
| **Dino Prestige** | `dinosaurPrestige` | `tTick` | Total dinosaur prestige score |
| **Prestige Breakdown** | `dinosaurBasePrestige`, `dinosaurPurityPrestige`, `dinosaurGeneticsPrestige`, `dinosaurWelfarePrestige`, `dinosaurInfamyPrestige`, `dinosaurVarietyPrestige`, `dinosaurHeroSceneryPrestige`, `dinosaurDietaryPrestige` (Paleobotany DLC), `dinosaurVisibilityPrestige` (`tTick.input`) | `tTick` / `tTick.input` | Additive prestige bonuses & penalties |
| **Dino Targets** | `parkAPI:GetDinosaurRatingRequirements()` | `tWorldAPIs.park` | Returns `(nTargetPrestige, nTargetNumSpecies)` |
| **Dino Counts** | `dinosaursAPI:GetDinosaurPopulation(false, true)`, `dinosaursAPI:GetSpeciesCount()` | `tWorldAPIs.dinosaurs` | Total living dinos & distinct species count |
| **Guest Count** | `visitorCount` | `tTick.output` | Total guests in park |
| **Guest Breakdown** | `researcherCount` (Science), `guestCount` (Entertainment), `consultantCount` (Security) | `tTick.output` | Guest demographic counts |
| **Guest Capacity** | `parkAPI:GetGuestCapacity()` | `tWorldAPIs.park` | Max guest capacity before overcrowding |
| **Park Open** | `tTick.input.parkOpen` / `parkAPI:IsParkOpenForGuests()` | `tTick.input` / `tWorldAPIs.park` | Boolean whether park is open |
| **Safety** | `safetyRating`, `visitorDeathsRating`, `dangerExposureRating` | `tTick` | Overall safety, deaths penalty, storm/danger exposure |
| **Capacity** | `capacityRating` | `tTick` | Hotel/capacity satisfaction (`[0, 1]`) |
| **Guest Satisfaction** | `guestSatisfactionRating` | `tTick` | Aggregate guest satisfaction (`[0, 1]`) |
| **Guest Coverage** | `foodCoverage`, `drinkCoverage`, `funCoverage` *(JW era)*, `shoppingCoverage`, `toiletCoverage`, `transportCoverage` *(JW era)* | `tTick` | Per-need coverage scores (`[0, 1]`) |
| **Key Facility Counts** | `buildingAPI:GetOperationalBuildingCount("VisitorShelter")`, `GetOperationalBuildingCount("Hotel")` (or `"PDLC6_Hotel"` in JP Era) | `tWorldAPIs.building` | Operational shelter & hotel counts |

### 1.3 Income, Outgoings & Profit per Minute

**Verified in**: `editors.management.parkoverviewscreen.lua.bin` (lines 943–991), `missions.conditions.income.lua.bin` (lines 234–257), `helpers.moneyutils.lua.bin` (line 9).

There is **no** direct `GetProfitPerMinute()` or `GetIncomePerMinute()` method on `tWorldAPIs.money`. Instead, JWE1 computes per-minute finances by summing a 60-second tick window:

```lua
local moneyAPI     = tWorldAPIs.money
local nTickLenSec  = moneyAPI:GetTickLengthInSeconds()
local tSummary     = moneyAPI:GetTotalBetweenTwoTicks(1, 60 / nTickLenSec + 1)
```

Verified fields in `tSummary` (matching `MoneyUtils.RegularExpenditureCategories`):
- **Regular Income** (non-negative values):
  - `nTicketSales`
  - `nAttractionRevenue`
  - `nTourBuildingRevenue`
  - `nInnovationCentreProfit`, `nScienceCentreProfit`, `nSecurityCentreProfit` *(JW era)*
- **Regular Outgoings** (negative values in `tSummary`):
  - `nPowerRunningCost`, `nPowerWastageCost`
  - `nAttractionRunningCost`, `nTourBuildingRunningCost`
  - `nBuildingRunningCost`, `nPathRunningCost` *(present in `MoneyUtils.RegularExpenditureCategories`)*
  - `nLawsuit`, `nChallengeFee`
- **Additional Money APIs**:
  - `moneyAPI:GetCash()`, `moneyAPI:GetCashForIsland(sIslandID)`, `moneyAPI:HasUnlimitedCash()`, `moneyAPI:GetMonthLengthInTicks()`.

---

## 2. Full Building, Power, Feeder, Hatchery & Fence Enumeration

> **CRITICAL BUG IN EXISTING `JurassicAIBridge.lua` DOCSTRING**: Lines 18–19 of `mod/src/Managers/JurassicAIBridge.lua` list `IsFoundationDamaged`, `IsFoundationPowered`, and `IsFoundationUnderRepair` under `tWorldAPIs.building`. Bytecode verification proves these methods live on **`tWorldAPIs.civileng`**, NOT `tWorldAPIs.building`.

### 2.1 Enumerating All Placed Buildings

**Verified in**: `managers.localbuildingstatusmanager.lua.bin` (lines 165–172, 277–327), `viewmodes.baseviewmode.lua.bin` (line 116), `helpers.compasshelper.lua.bin` (lines 158–186, 268–273).

```lua
local buildingAPI = tWorldAPIs.building
local civilEngAPI = tWorldAPIs.civileng

-- Returns array of all real (non-ghost/preview) building entity IDs.
-- Optional filter: buildingAPI:GetRealBuildings(sBuildingType)
local tBuildings = buildingAPI:GetRealBuildings()
```

For each `nEntityID` in `tBuildings`:
- **Identity & Position**:
  - `buildingAPI:GetBuilding(nEntityID)` -> building type string (e.g., `"PowerStationSmall"`, `"PowerStationMedium"`, `"PowerStationLarge"`, `"PowerSubStation"`, `"PowerSubStation_Large"`, `"PDLC6_PowerStationGeo"`, `"PDLC6_PowerSubStation"`, `"Hotel"`, `"PDLC6_Hotel"`, `"VisitorShelter"`, `"RangerCentre"`, `"PDLC6_RangerOutpost"`, etc.)
  - `buildingAPI:IsBuilding(nEntityID)` -> boolean
  - `api.ui.GetEntityName(nEntityID)` or `api.entity.GetEntityName(nEntityID)` -> display name
  - `api.transform.HasTransform(nEntityID)` and `api.transform.CalculateWorldPosition(nEntityID)` -> `Vector3` world position (`x, y, z`)
  - `buildingAPI:GetRealUpgrades(nEntityID)` -> array of upgrade entity IDs (upgrades can be damaged independently; check `civilEngAPI:IsFoundationDamaged(upgradeID)`)
- **Operational, Power, Path, Damage & Sabotage Status** (`tWorldAPIs.civileng`):
  - `civilEngAPI:IsFoundationReal(nEntityID)`
  - `civilEngAPI:IsFoundationComplete(nEntityID)` *(construction finished)*
  - `civilEngAPI:IsFoundationOperational(nEntityID)` *(complete, powered, path-supplied, undamaged, turned on)*
  - `civilEngAPI:IsFoundationPowered(nEntityID)`
  - `civilEngAPI:IsFoundationSupplied(nEntityID)` *(connected to arrival point via path)*
  - `civilEngAPI:IsFoundationDamaged(nEntityID)`
  - `civilEngAPI:IsFoundationUnderRepair(nEntityID)`
  - `civilEngAPI:IsFoundationTurnedOff(nEntityID)`
  - `civilEngAPI:HasFoundationBeenOperationalPreviously(nEntityID)`
  - `civilEngAPI:IsSurging(nEntityID)` *(power outage / surge needing Ranger reboot)*
  - `civilEngAPI:GetFoundationSabotageState(nEntityID) == civilEngAPI.SabotageState_Malfunctioning`
  - `civilEngAPI:IsFoundationTourEnabled(nEntityID)`

### 2.2 Park-Wide & Per-Building Power Grid

**Verified in**: `viewmodes.powerviewmode.lua.bin` (lines 26–54), `managers.localbuildingstatusmanager.lua.bin` (lines 165–173), `missions.conditions.powerreliability.lua.bin` (line 71), `components.buildinguicontext.lua.bin`.

- **Park-Wide Power Totals** (`tWorldAPIs.civileng`):
  ```lua
  local nTotalPower   = civilEngAPI:GetTotalUtilityProduction(civilEngAPI.Utility_Electricity)
  local nUsedPower    = civilEngAPI:GetTotalActualUtilityProduction(civilEngAPI.Utility_Electricity)
  local nDesiredPower = civilEngAPI:GetTotalDesiredUtilityProduction(civilEngAPI.Utility_Electricity)
  local nUnusedPower  = nTotalPower - nUsedPower
  local nDeficit      = math.max(0, nDesiredPower - nUnusedPower)
  local nSurgeCount   = civilEngAPI:GetPowerSurgeCount()
  ```
- **Per-Building Power Data** (`tWorldAPIs.building` & `tWorldAPIs.civileng`):
  ```lua
  local tPowerData = buildingAPI:GetBuildingPowerData(nEntityID)
  -- Fields: tPowerData.nBaseOutput, tPowerData.nUpgradeOutput,
  --         tPowerData.nBaseUsage,  tPowerData.nUpgradeUsage
  ```
  Also available on `civilEngAPI`: `GetFoundationNeedsPower(id)`, `GetFoundationUtilityProduction(id)`, `GetFoundationUtilityActualProduction(id)`, `IsFoundationUtilityTransmitter(id)`, `GetFoundationUtilityTransmissionLinkCount(id)`.
- **Power Station & Substation Counts**:
  - JW Era: `PowerStationSmall`, `PowerStationMedium`, `PowerStationLarge`, `PowerSubStation`, `PowerSubStation_Large`
  - JP Era: `PDLC6_PowerStationGeo`, `PDLC6_PowerSubStation`
  - Countable via `buildingAPI:GetRealBuildingCount(sType)`.

### 2.3 Feeders, Shelters & Hatcheries

- **Feeders** (`tWorldAPIs.building`, verified in `helpers.compasshelper.lua.bin:169-175` & `components.buildinguicontext.lua.bin`):
  - `buildingAPI:DoesBuildingHaveAnyFeeders(id)` / `IsBuildingFeeder(id)` / `IsBuildingPaleoFeeder(id)` / `IsLiveBaitSpawner(id)`
  - `local nCount, nSize = buildingAPI:GetBuildingFeederReserves(id)` -> **returns two integers** (`remaining`, `capacity`); normalized ratio is `(nSize and nSize > 0) and (nCount / nSize) or 0`.
- **Visitor Shelters** (`tWorldAPIs.building`, verified in `components.buildinguicontext.lua.bin`):
  - `buildingAPI:IsVisitorShelter(id)` -> boolean
  - `buildingAPI:GetVisitorShelterPlayerOpened(id)` -> boolean
  - `buildingAPI:GetAllVisitorSheltersPlayerOpenedOrClosed()` -> `(bAllOpened, bAllClosed)`
- **Hatcheries** (`tWorldAPIs.Hatchery`, verified in `components.hatchery.lua.bin`):
  - Link a building entity to its hatchery component: `local nHatcheryID = tWorldAPIs.Hatchery:FindHatcheryForBuildingEntityID(nBuildingEntityID)`
  - Query status:
    - `Hatchery:GetCapacity(nHatcheryID)`
    - `Hatchery:GetAvailableSpace(nHatcheryID, false)`
    - `Hatchery:GetNumberOfHatchlings(nHatcheryID)`
    - `Hatchery:GetNumberOfHatchlingsIncubating(nHatcheryID)`
    - `Hatchery:GetNumberOfHatchlingsReadyToRelease(nHatcheryID)`
    - `Hatchery:GetNumberOfHatchlingsBeingReleased(nHatcheryID)`
    - `Hatchery:IsAviary(nHatcheryID)`
    - `Hatchery:GetDinosaurExitPosition(nHatcheryID)` -> `Vector3`
    - `Hatchery:GetHatchlingIDInSlotIndex(nHatcheryID, nSlotIndex)` and `Hatchery:GetHatchlingGenome(nHatcheryID, nHatchlingID)`

### 2.4 Fences, Gates & Power Network Elements (Damaged Infrastructure)

**Verified in**: `helpers.compasshelper.lua.bin` (lines 187–213, 257–265), `viewmodes.powerviewmode.lua.bin` (lines 74–83).

Buildings alone do **not** include fence segments or power pylons. Those are CivilEng network elements:
```lua
local tConnections      = civilEngAPI:GetConnections()
local tJunctions        = civilEngAPI:GetJunctions()
local wallNetworkEntity = civilEngAPI:GetNetworkEntity("Wall")
local powerNetworkEntity= civilEngAPI:GetNetworkEntity("Power")
```
- For each `conn` in `tConnections`:
  - `local netEntity, sElement, nWidth = civilEngAPI:GetConnectionNetworkElementWidth(conn)`
  - If `netEntity == wallNetworkEntity and civilEngAPI:IsFoundationReal(conn) and civilEngAPI:IsFoundationDamaged(conn)`:
    - Midpoint XZ position: `local x, z = civilEngAPI:GetConnectionBezierPositionXZ(conn, 0.5)` (and `y = gameterrain:GetTerrainHeight(...)`)
    - Repair status: `civilEngAPI:IsFoundationUnderRepair(conn)`
- For each `junc` in `tJunctions`:
  - `local netEntity, sElement, nWidth = civilEngAPI:GetJunctionNetworkElementWidth(junc)`
  - For `wallNetworkEntity`: check `IsFoundationReal(junc)` and `IsFoundationDamaged(junc)`.
  - For `powerNetworkEntity`: `local fnd = civilEngAPI:GetFoundation(junc)`, check `(civilEngAPI:CalcCostToRepairNetworkInstanceFoundation(fnd) or 0) > 0` and `not civilEngAPI:IsFoundationUnderRepair(fnd)`.
  - Position: `api.transform.CalculateWorldPosition(junc)`.

> **Performance Recommendation**: Do not dump all intact fence/path/pylon connections at 1 Hz (a mature park has hundreds). Export only **damaged or sabotaged** network elements in `damaged_network_elements` on every 1 Hz tick.

---

## 3. Buildable Area Mask & Terrain Queries

### 3.1 Note on `mapparkboundarylinesoverlaygui.lua.bin`

Decompiling `ui.controllers.mapparkboundarylinesoverlaygui.lua.bin` (49 lines) confirms it is strictly a Flash/Scaleform `UIWrapper` for the `"MapParkBoundaryLinesOverlay"` movie (`Show()`, `Hide()`, `SetMode(_sMode)`, `Close()`). It does **not** expose boundary polygon vertices to Lua. All spatial boundary and occupancy queries must use `tWorldAPIs.park`, `tWorldAPIs.worldgrid`, and `tWorldAPIs.gameterrain`.

### 3.2 Verified Spatial Query APIs

**Verified in**: `helpers.parkutils.lua.bin` (lines 29–43, 164–173), `editors.building.buildingmode.lua.bin` (line 928), `helpers.vehicleutils.lua.bin` (line 419), `editors.dinosaur.selectdinosaurdestinationuimode.lua.bin` (lines 396–400), `helpers.dinosaurutils.lua.bin` (lines 120–123), `vehicletasks.resupplyfeeder.lua.bin` (line 37), `editors.delete.deletemode.lua.bin` (lines 209–210), `editors.terrain.terraineditmode.lua.bin` (lines 173, 841–842).

| Query | Verified API Call | Returns / Notes |
| :--- | :--- | :--- |
| **Park AABB Center** | `tWorldAPIs.park:GetParkOrigin()` | `Vector3` center of island playbox |
| **Park AABB Size** | `tWorldAPIs.park:GetParkSize()` | Dimensions for `Vector3:new(parkAPI:GetParkSize()) / 2` half-extents |
| **Exact Buildable Boundary** | `tWorldAPIs.park:TestParkBoundary(vPos)` | `(bInsidePark, vNearestBoundaryPos, bIsExternalBoundary)` — exact concave island build boundary test used by `BuildingMode`! |
| **Convex Boundary** | `tWorldAPIs.park:TestConvexParkBoundary(vPos)` | `bInsideBoundary` (faster camera hull test) |
| **Terrain Non-Playable Mask** | `local tid = gameterrain:GetPrimaryHybridTerrainEntityID()`<br>`gameterrain:SampleNonPlayableMask(tid, Vector2:new(x, z))` | `true` if `(x, z)` is outside playable terrain mask |
| **WorldGrid Playable Check** | `tWorldAPIs.worldgrid:IsCellInNonPlayableArea(vPos)` | `true` if cell is non-playable |
| **WorldGrid Occupancy** | `tWorldAPIs.worldgrid:IsCellBlocked(vPos, worldgrid.ObstructionGridType_LargeDino)` | `true` if cell is obstructed by buildings, fences, water, steep terrain, etc. (Also `ObstructionGridType_MediumDino`, `ObstructionGridType_SmallDino`) |
| **WorldGrid Reservation** | `tWorldAPIs.worldgrid:IsCellReserved(vPos)` | `true` if cell is reserved by an active structure/task |
| **Terrain Height & Sea Level** | `tWorldAPIs.gameterrain:GetTerrainHeight(vPos)`<br>`tWorldAPIs.gameterrain:GetSeaLevel()` | Height in meters at `(x, z)` & island sea level (also `GetForestDensity(vPos)`) |

### 3.3 Recommended Grid Sampling Strategy

To give the Python planner a buildable-area & occupancy map without stalling the 1 Hz bridge tick:
1. **Compute AABB once on island load**: `vOrigin = park:GetParkOrigin()`, `vHalf = Vector3:new(park:GetParkSize()) / 2`.
2. **Sample at a fixed stride** (e.g. `cell_size_m = 16.0` m; a typical 1000m × 1000m island yields ~62 × 62 = 3,844 cells, which samples in a few milliseconds in Lua).
3. For each cell center `vPos = Vector3:new(x, 0, z)`:
   - `bInside = park:TestParkBoundary(vPos)` and `not worldgrid:IsCellInNonPlayableArea(vPos)` -> if false, cell state = `'X'` (outside buildable boundary).
   - Else if `worldgrid:IsCellBlocked(vPos, worldgrid.ObstructionGridType_LargeDino)` or `worldgrid:IsCellReserved(vPos)` -> cell state = `'#'` (occupied/obstructed).
   - Else -> cell state = `'.'` (buildable & unoccupied).
4. **Update cadence**: Refresh the grid only on island load and when `MsgType_FoundationChangedMessage` fires (throttled to at most once every 5–10 seconds), bumping an integer `revision` counter so the 1 Hz snapshot only includes `buildable_grid` when `revision` changes (or on demand).

### 3.4 Known Limitations / Blockers to Verify Live

- **`IsCellBlocked` granularity vs. building footprint**: `ObstructionGridType_LargeDino` accurately flags buildings, fences, and steep slopes, but exact building placement validity (slope tolerances, snap points, path clearance) is enforced by C++ `BuildingMode` during placement preview. The grid is ideal for macro candidate-site selection; Track 1 placement commands must still handle placement rejection gracefully.
- **No direct Lua water-height API**: No `GetWaterHeight` or `SampleWaterMask` method was found in `Content0/*.lua.bin` (only `GetSeaLevel()` and `RaycastUtils.IsWaterUnderRaycast`). Shallow pond water placed by the player is partially reflected via `IsCellBlocked` / terrain height depressions, and should be verified live on Isla Matanceros.
- **Building health float**: No continuous `[0.0, 1.0]` building health getter was found on `buildingAPI` or `civilEngAPI`—only boolean `IsFoundationDamaged(id)`, `IsFoundationUnderRepair(id)`, and repair cost `CalcCostToRepairBuilding(id)` / `CalcCostToRepairNetworkInstanceFoundation(id)`.

---

## 4. Proposed Protocol v0.2 Additions to `protocol/state.schema.json`

Bump `schema_version` to `"0.2.0"` (backward-compatible additions; all new fields nullable or optional so degraded islands still validate):

```json
{
  "schema_version": { "type": "string", "const": "0.2.0" },
  "park": {
    "properties": {
      "cash": { "type": "number" },
      "has_unlimited_cash": { "type": ["boolean", "null"] },
      "income_per_min": { "type": ["number", "null"] },
      "outgoings_per_min": { "type": ["number", "null"] },
      "profit_per_min": { "type": ["number", "null"] },
      "star_rating": { "type": ["number", "null"], "minimum": 0, "maximum": 5 },
      "dinosaur_rating": { "type": ["number", "null"], "minimum": 0, "maximum": 5 },
      "facility_rating": { "type": ["number", "null"], "minimum": 0, "maximum": 5 },
      "park_open": { "type": ["boolean", "null"] },
      "guest_count": { "type": ["integer", "null"], "minimum": 0 },
      "guest_capacity": { "type": ["integer", "null"], "minimum": 0 },
      "shelters_open": { "type": ["boolean", "null"] },
      "guest_breakdown": {
        "type": ["object", "null"],
        "properties": {
          "science": { "type": ["integer", "null"] },
          "entertainment": { "type": ["integer", "null"] },
          "security": { "type": ["integer", "null"] }
        }
      },
      "dinosaur_rating_breakdown": {
        "type": ["object", "null"],
        "properties": {
          "species_count": { "type": ["integer", "null"] },
          "target_species": { "type": ["integer", "null"] },
          "prestige_total": { "type": ["number", "null"] },
          "target_prestige": { "type": ["number", "null"] },
          "variety_rating": { "type": ["number", "null"], "minimum": 0, "maximum": 1 },
          "welfare_rating": { "type": ["number", "null"], "minimum": 0, "maximum": 1 },
          "visibility_rating": { "type": ["number", "null"], "minimum": 0, "maximum": 1 },
          "prestige_base": { "type": ["number", "null"] },
          "prestige_genetics": { "type": ["number", "null"] },
          "prestige_welfare": { "type": ["number", "null"] },
          "prestige_variety": { "type": ["number", "null"] },
          "prestige_infamy": { "type": ["number", "null"] },
          "prestige_visibility": { "type": ["number", "null"] }
        }
      },
      "facility_rating_breakdown": {
        "type": ["object", "null"],
        "properties": {
          "safety_rating": { "type": ["number", "null"], "minimum": 0, "maximum": 1 },
          "visitor_deaths_rating": { "type": ["number", "null"], "minimum": 0, "maximum": 1 },
          "danger_exposure_rating": { "type": ["number", "null"], "minimum": 0, "maximum": 1 },
          "capacity_rating": { "type": ["number", "null"], "minimum": 0, "maximum": 1 },
          "guest_satisfaction": { "type": ["number", "null"], "minimum": 0, "maximum": 1 },
          "food_coverage": { "type": ["number", "null"], "minimum": 0, "maximum": 1 },
          "drink_coverage": { "type": ["number", "null"], "minimum": 0, "maximum": 1 },
          "fun_coverage": { "type": ["number", "null"], "minimum": 0, "maximum": 1 },
          "shopping_coverage": { "type": ["number", "null"], "minimum": 0, "maximum": 1 },
          "restroom_coverage": { "type": ["number", "null"], "minimum": 0, "maximum": 1 },
          "transport_coverage": { "type": ["number", "null"], "minimum": 0, "maximum": 1 },
          "dinosaur_visibility": { "type": ["number", "null"], "minimum": 0, "maximum": 1 },
          "operational_shelters": { "type": ["integer", "null"], "minimum": 0 },
          "operational_hotels": { "type": ["integer", "null"], "minimum": 0 }
        }
      }
    }
  },
  "power": {
    "properties": {
      "total_output": { "type": ["number", "null"] },
      "total_usage": { "type": ["number", "null"] },
      "total_desired": { "type": ["number", "null"] },
      "unused_output": { "type": ["number", "null"] },
      "power_deficit": { "type": ["number", "null"] },
      "surge_count": { "type": ["integer", "null"], "minimum": 0 },
      "outage_building_ids": { "type": "array", "items": { "type": "string" } },
      "surging_building_ids": { "type": "array", "items": { "type": "string" } },
      "sabotaged_building_ids": { "type": "array", "items": { "type": "string" } }
    }
  },
  "buildings": {
    "items": {
      "properties": {
        "id": { "type": "string" },
        "type": { "type": "string" },
        "name": { "type": ["string", "null"] },
        "is_complete": { "type": ["boolean", "null"] },
        "is_operational": { "type": ["boolean", "null"] },
        "is_powered": { "type": ["boolean", "null"] },
        "is_supplied": { "type": ["boolean", "null"] },
        "is_damaged": { "type": ["boolean", "null"] },
        "is_under_repair": { "type": ["boolean", "null"] },
        "is_turned_off": { "type": ["boolean", "null"] },
        "is_surging": { "type": ["boolean", "null"] },
        "is_sabotaged": { "type": ["boolean", "null"] },
        "power_output": { "type": ["number", "null"] },
        "power_usage": { "type": ["number", "null"] },
        "is_feeder": { "type": ["boolean", "null"] },
        "is_paleo_feeder": { "type": ["boolean", "null"] },
        "feeder_reserves": { "type": ["number", "null"], "minimum": 0, "maximum": 1 },
        "feeder_reserve_count": { "type": ["integer", "null"], "minimum": 0 },
        "feeder_reserve_max": { "type": ["integer", "null"], "minimum": 0 },
        "is_shelter": { "type": ["boolean", "null"] },
        "shelter_open": { "type": ["boolean", "null"] },
        "hatchery": {
          "type": ["object", "null"],
          "properties": {
            "hatchery_id": { "type": "string" },
            "capacity": { "type": "integer" },
            "available_space": { "type": "integer" },
            "incubating": { "type": "integer" },
            "ready_to_release": { "type": "integer" },
            "releasing": { "type": "integer" },
            "is_aviary": { "type": "boolean" },
            "exit_position": { "$ref": "#/$defs/vec3" }
          }
        },
        "position": { "$ref": "#/$defs/vec3" }
      }
    }
  },
  "damaged_network_elements": {
    "type": "array",
    "description": "Damaged fence segments (Wall) and power pylons/junctions (Power) requiring Ranger repair.",
    "items": {
      "type": "object",
      "required": ["id", "network", "element_type"],
      "properties": {
        "id": { "type": "string" },
        "network": { "type": "string", "enum": ["Wall", "Power"] },
        "element_type": { "type": "string", "enum": ["connection", "junction"] },
        "is_under_repair": { "type": ["boolean", "null"] },
        "position": { "$ref": "#/$defs/vec3" }
      }
    }
  },
  "buildable_grid": {
    "type": ["object", "null"],
    "description": "Low-cadence sampled buildable/occupancy grid over park AABB (emitted on island load or revision change).",
    "properties": {
      "revision": { "type": "integer", "minimum": 0 },
      "origin": { "$ref": "#/$defs/vec3" },
      "size": { "$ref": "#/$defs/vec3" },
      "sea_level": { "type": ["number", "null"] },
      "cell_size_m": { "type": "number", "exclusiveMinimum": 0 },
      "cols": { "type": "integer", "minimum": 1 },
      "rows": { "type": "integer", "minimum": 1 },
      "rows_rle": {
        "type": "array",
        "items": { "type": "string" },
        "description": "One string per Z-row: '.'=buildable, '#'=blocked/occupied, 'X'=outside boundary."
      }
    }
  }
}
```
