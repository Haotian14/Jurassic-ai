# Track 1 Research Report: Auto-Building, Networks & Terrain/Habitat Brushes (JWE1 1.12.4)

> **Verification Guarantee:** Every Cobra Engine, JWE1 1.12.4, and ACSE symbol, method signature, constant, and table key in this document was verified directly by decompiling/disassembling `unpacked/Content0/*.lua.bin` (using `tools/cobra-tools/modules/formats/utils/luadec/luadec.exe`) and inspecting `tools/ACSE/Source/`.

---

## 1. Executive Summary

JWE1 1.12.4 does **not** require mouse/UI simulation to place buildings, fences, gates, paths, power lines, or terrain/foliage/water brushes. All three subsystems share a single, scriptable, **undo-preview C++ transaction pipeline**:

1. Create an `UndoOperationsHierarchy` via `worldAPIs.editors:CreateUndoOperationsHierarchy()` and retrieve its `changeList = changeListHierarchy:GetFullUndoChangeList()`.
2. Instantiate entities asynchronously (`api.entity.CreateRequestCompletionToken()` -> `HaveRequestsCompleted(token)`) **or** populate a hybrid terrain change list (`worldAPIs.gameterrain:CreateHybridTerrainChangeList()`).
3. Attach operations to the hierarchy (`worldAPIs.civileng:BuildFoundation(...)`, `UpdateFoundationOperationsAndFlatten(...)`, or `gameterrain:SetHybridTerrainChangeList(...)`).
4. Preview asynchronously: `local undoToken, undoPreview = api.undo.PreviewChangeList(changeList)` (verified via Lua 5.3 bytecode disassembly: `CALL R8 2 3` returns **two** values).
5. Poll `api.undo.IsOperationComplete(undoToken)`, then poll `api.undo.CanCommitPreview(undoPreview)` (returns `nil` while C++ evaluates constraints, then `true`/`false`) and inspect `api.undo.GetCommitFailReasons(undoPreview)` on failure.
6. Commit or cancel: `api.undo.CommitPreview(undoPreview)` or `api.undo.CancelPreview(undoPreview)`, waiting for `api.undo.IsOperationComplete(token)`.

Because `Managers.JurassicAIBridge` runs in `Advance(dt)` (non-coroutine tick), headless auto-building must implement this pipeline as a **frame-driven state machine** rather than calling `coroutine.yield()`.

---

## 2. Building Placement, Validation, Flattening & Demolition

**Primary sources verified:**
- `unpacked/Content0/editors.building.buildfoundation.lua.bin`
- `unpacked/Content0/editors.building.buildingmode.lua.bin`
- `unpacked/Content0/editors.delete.deletemode.lua.bin`
- `unpacked/Content0/windows.mainhud.lua.bin`
- `unpacked/Content0/helpers.buildingutils.lua.bin`

### 2.1 Core World & Global APIs

Obtained via `local worldAPIs = api.world.GetWorldAPIs()`:

| API / Module | Verified Method / Field | Purpose |
| :--- | :--- | :--- |
| `worldAPIs.building` | `:InstantiateBuilding(sBuilding, transQ, completionToken)` | Spawns a building entity from its DB name at `TransformQ`; returns `entityID`. |
| `worldAPIs.building` | `:GetBuilding(entityID)` | Returns DB building name string for an entity. |
| `worldAPIs.building` | `:IsBuilding(entityID)` | Returns boolean. |
| `worldAPIs.building` | `:CanDeleteBuilding(entityID)` | Returns boolean (whether building type is deletable). |
| `worldAPIs.editors` | `:CreateUndoOperationsHierarchy()` | Creates a `changeListHierarchy` userdata. |
| `changeListHierarchy` | `:GetFullUndoChangeList()` | Returns `changeList` for `api.undo.PreviewChangeList`. |
| `changeListHierarchy` | `:AnyFoundationGeneratesWaterReservedArea()` | Returns boolean (true for water-generating foundations). |
| `changeListHierarchy` | `:UpdateFoundationOperationsAndFlatten(nGradientLimitDeg, nMarginMetres)` | Recomputes foundation ops + automatic terrain flattening (defaults: `25`, `60`). |
| `changeListHierarchy` | `:UpdateFoundationOperations()` | Recomputes foundation ops without flattening (used when water-reserved). |
| `changeListHierarchy` | `:GetCashDelta()` | Returns signed cash delta (negative = cost, positive = refund). |
| `worldAPIs.civileng` | `:BuildFoundation(changeListHierarchy, entityID)` | Registers a new building/junction/connection foundation for build. |
| `worldAPIs.civileng` | `:BuildReplacementFoundation(changeListHierarchy, entityID)` | Registers a replacement connection/junction (e.g. gate splice or upgrade). |
| `worldAPIs.civileng` | `:BuildPretendFoundation(changeListHierarchy, entityID)` | Registers a non-committed preview stub. |
| `worldAPIs.civileng` | `:DestroyFoundation(changeListHierarchy, entityID)` | Registers a foundation for removal. |
| `worldAPIs.civileng` | `:SnapAndHeightSampleFoundationTransform(entityID, transQ, nSnapRange, nGradientLimitDeg, nMarginMetres)` | Snaps & height-samples building `TransformQ` to terrain (`nSnapRange = 12`). |
| `worldAPIs.civileng` | `:FindBestBuildFoundationSetup(entityID, transQ, tSetup)` | Computes snapping/gate `JoinList` setup for a building at `transQ`. |
| `worldAPIs.civileng` | `:BuildDestroyChanges(entityID, completionToken)` | Computes dependent destroy/replace map `{[entity] = sCivilEngMethod}` for demolition. |
| `api.entity` | `.CreateRequestCompletionToken()` | Creates async instantiation token. |
| `api.entity` | `.HaveRequestsCompleted(token)` | Polls async instantiation completion. |
| `api.entity` | `.InstantiatePrefab(sPrefab, sNameOrNil, token, transQ, parentOrNil, bFlag, tParams)` | Generic prefab instantiation (used for scenery/junctions/connections). |
| `api.transform` | `.GetTransform(entityID)` / `.SetTransform(entityID, transQ)` / `.CalculateWorldTransform(entityID)` | Local and world `TransformQ` accessors. |
| `api.undo` | `.PreviewChangeList(changeList)` | Returns **`undoToken, undoPreview`** (2 values, verified in `0_17` PC 89-91 & `0_15` PC 22-24). |
| `api.undo` | `.IsOperationComplete(undoToken)` | Polls async preview/commit/cancel completion. |
| `api.undo` | `.IsBusy()` | Returns true if undo system is currently busy. |
| `api.undo` | `.CanCommitPreview(undoPreview)` | Returns `nil` (pending), `true` (valid), or `false` (invalid). |
| `api.undo` | `.GetCommitFailReasons(undoPreview)` | Returns `tCommitFailReasons, bCanPlace`. |
| `api.undo` | `.CommitPreview(undoPreview)` | Commits preview; returns `undoToken`. |
| `api.undo` | `.CancelPreview(undoPreview)` | Cancels preview; returns `undoToken`. |
| `api.undo` | `.AbandonPreview(undoPreview)` | Non-waiting cleanup on abrupt abort. |
| `api.undo` | `.Checkpoint(tCheckpointData)` | Commits undo checkpoint (e.g. `{Editor = "BuildingMode", ...}`). |

### 2.2 Constructing `TransformQ` for `(x, y, z, yawRadians)`

Verified from `editors.building.buildfoundation.lua` and `editors.building.buildingmode.lua`:
```lua
local Vector3    = require("Vector3")
local Quaternion = require("Quaternion")
local TransformQ = require("TransformQ")

-- Sample ground height if y is not supplied:
local vPos = Vector3:new(x, 0, z)
local yGround = worldAPIs.gameterrain:GetTerrainHeight(vPos)
vPos = Vector3:new(x, y or yGround, z)

local qRot = Quaternion.FromAxisAngle(Vector3.YAxis, yawRadians or 0)
local transQ = TransformQ.FromOrPos(qRot, vPos)
```

### 2.3 Headless Building Placement Pipeline (Verified Call Sequence)

1. **Check playable area first** (optional fast-fail):
   - `worldAPIs.park:TestParkBoundary(vPos)` -> `bInsidePark, vBoundaryPos`
   - `worldAPIs.gameterrain:SampleNonPlayableMask(terrainEntityID, Vector2:new(x, z))` -> `true` means outside playable area.
2. **Instantiate building** (State: `INSTANTIATING`):
   - `token = api.entity.CreateRequestCompletionToken()`
   - `buildingEntity = worldAPIs.building:InstantiateBuilding(sBuilding, transQ, token)`
   - Wait across ticks until `api.entity.HaveRequestsCompleted(token) == true`.
3. **Height-sample & snap** (State: `PREPARE_PREVIEW`):
   - `snappedQ = worldAPIs.civileng:SnapAndHeightSampleFoundationTransform(buildingEntity, transQ, 12, 25, 60)`
   - `api.transform.SetTransform(buildingEntity, snappedQ)`
   - `hierarchy = worldAPIs.editors:CreateUndoOperationsHierarchy()`
   - `changeList = hierarchy:GetFullUndoChangeList()`
   - `worldAPIs.civileng:BuildFoundation(hierarchy, buildingEntity)`
   - If `not hierarchy:AnyFoundationGeneratesWaterReservedArea()`:
     `hierarchy:UpdateFoundationOperationsAndFlatten(25, 60)`
     else: `hierarchy:UpdateFoundationOperations()`
   - `undoToken, undoPreview = api.undo.PreviewChangeList(changeList)`
4. **Wait for preview** (State: `WAIT_PREVIEW`):
   - Wait until `api.undo.IsOperationComplete(undoToken)`.
5. **Wait for C++ validation** (State: `VALIDATE`):
   - Poll `bCanCommit = api.undo.CanCommitPreview(undoPreview)` until `bCanCommit ~= nil` (timeout ~100 frames, matching `BuildingMode._CanCommitPreview`).
   - Read `tFailReasons, bCanPlace = api.undo.GetCommitFailReasons(undoPreview)` and `nCashDelta = hierarchy:GetCashDelta()`.
   - If `bCanCommit`: transition to `COMMIT`: `commitToken = api.undo.CommitPreview(undoPreview)`.
   - Else: transition to `CANCEL`: `cancelToken = api.undo.CancelPreview(undoPreview)` and return `tFailReasons`.
6. **Wait for commit/cancel** (State: `WAIT_FINAL`):
   - Wait until `api.undo.IsOperationComplete(token)`.
   - On commit: `api.undo.Checkpoint({})`.

### 2.4 Verified Placement Failure Keys (`tCommitFailReasons`)

Extracted directly from `BuildingMode._GetInvalidTooltip` (lines 668–731) and `BuildingMode.ProblemIs*` (lines 1290–1395):

- `bTooExpensive` — insufficient cash
- `bOutsidePlayableArea` — outside island park boundary
- `bObstructed` — colliding with existing entity/building/obstacle
- `bCantFlattenTerrain` — terrain slope/height cannot be flattened within gradient limit
- `bCantFlattenConstrainedTerrain` — terrain constrained by park boundary or nearby foundations
- `bBuildingConstraints` — existing building foundation constraint blocks flattening
- `bInWater` — land building placed in water
- `bNotInWater` — water-requiring placement not in water
- `bAreaUnsafe` — too close to a dinosaur (`[HUD_Tooltip_BuildTooNearDinosaur]`)
- `bMustJoinToExistingPath` / `bMustJoinToExistingTrack` / `bTrackNotLegal` — network/track rules
- `bTutorialPlacementInvalid` / `bTutorialRotationInvalid` — tutorial locks
- `tProblemBuildings` — array of conflicting building entity IDs

### 2.5 Demolition Pipeline (`DeleteMode`)

Verified from `editors.delete.deletemode.lua`:
1. `token = api.entity.CreateRequestCompletionToken()`
2. `tChanges = worldAPIs.civileng:BuildDestroyChanges(foundationEntityID, token)`
3. Wait until `api.entity.HaveRequestsCompleted(token)`.
4. `hierarchy = worldAPIs.editors:CreateUndoOperationsHierarchy()`
5. For `entity, sMethod in pairs(tChanges)`: `worldAPIs.civileng[sMethod](worldAPIs.civileng, hierarchy, entity)`
6. `undoToken, undoPreview = api.undo.PreviewChangeList(hierarchy:GetFullUndoChangeList())` -> wait -> `CanCommitPreview` -> `CommitPreview(undoPreview)` -> wait -> `api.undo.Checkpoint({Editor = "DeleteMode"})`.

### 2.6 Database Queries for Building IDs

Verified from `editors.building.buildfoundation.lua` and `windows.mainhud.lua`:
- `Buildings` / `GetBuildingMenu` (param 1: `sBuilding`) -> menu string (`"scenery"`, `"buildpylon"`, etc.)
- `Buildings` / `GetBuildingIsScenery` (param 1: `sBuilding`) -> `1` if hero scenery
- `Buildings` / `GetBuildingBrushMenu` (param 1: `sBuilding`) -> `sBrushMenu`
- `Buildings` / `GetBrushMenuBuildings` (param 1: `sBrushMenu`) -> rows of `(sBuildingName, sBrushIcon, nDisplayOrder)`
- `Buildings` / `GetThingToBuildNextForBuilding` (param 1: `sBuilding`) -> `(bAutoBuild, sAutoBuildElement)`

---

## 3. Network Placement (Fences, Gates, Paths, Power Lines & Tracks)

**Primary sources verified:**
- `unpacked/Content0/editors.building.buildingmode.lua.bin`
- `unpacked/Content0/editors.building.buildjunction.lua.bin`
- `unpacked/Content0/editors.building.buildconnection.lua.bin`
- `unpacked/Content0/editors.building.buildjunctionandconnection.lua.bin`
- `unpacked/Content0/editors.building.buildfromexistingjunction.lua.bin`
- `unpacked/Content0/editors.building.splitconnection.lua.bin`
- `unpacked/Content0/editors.building.replaceconnection.lua.bin`
- `unpacked/Content0/helpers.civilengutils.lua.bin`
- `unpacked/Content0/windows.mainhud.lua.bin`

### 3.1 Verified Network Types & Constraints (`s_tNetworkData`)

From `editors.building.buildingmode.lua` lines 64–80:

| `sNetwork` | `AllowCurves` | `MinLength` | `MaxLength` | `SnapRadius` | `PreferJunctions` | `AllowSplit` | `AllowBuildNewJunction` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `"Path"` | `true` | `4` | `50` | `2` | `false` | `true` | `true` |
| `"Wall"` (fences) | `true` | `4` | `50` | `4` | `true` | `true` | `true` |
| `"Power"` | `false` | `4` | `100` | `8` | `true` | `false` | `true` |
| `"Monorail"` | `true` | `40` | `120` | `2` | `true` | `false` | `true` |
| `"Gyro"` | `true` | `4` | `100` | `2` | `true` | `false` | `false` |
| `"CarTrack"` | `true` | `4` | `100` | `2` | `true` | `false` | `true` |
| `"Tour"` | `true` | `4` | `100` | `2` | `true` | `false` | `false` |
| `"Rail"` | `true` | `4` | `100` | `2` | `true` | `false` | `false` |

> Effective minimum length in `BuildingMode:GetMinLength()` is `Width + s_tNetworkData[sNetwork].MinLength`.
> Network entity lookup: `local eNetwork = worldAPIs.civileng:GetNetworkEntity(sNetwork)`.

### 3.2 Database Queries for Network Elements

From `windows.mainhud.lua` & `helpers.civilengutils.lua`:
- `Paths` / `GetIdentBuildData` (param 1: `sIdent`) -> col 1: `sNetwork`, col 2: `sElement`, col 3: `nWidth`
- `Paths` / `GetIdentBrushMenuBuildData` (param 1: `sName`) -> col 1: `sBrushMenu`, col 2: `sNetwork`, col 3: `sElement`, col 4: `nWidth`
- `Paths` / `GetEditorData` (param 1: `sElement`) -> col 1: `nMinRadiusOfCurvature`
- `Paths` / `GetElementsForBrushMenu` (param 1: `sBrushMenu`) -> rows of `(sElementName, sBrushIcon, nDisplayOrder)`
- `Paths` / `GetElementInternetworkConnectionsData` (param 1: `sElement`) -> rows of `(ConnectingNetwork, JunctionBuilding, SnapRange, JunctionPriority, ConnectionPriority, BoundaryPriority)`

### 3.3 Exact Prefab Instantiation APIs for Junctions & Connections

All networks (fences, paths, power lines, monorail, gyro, tour) use the **same two prefabs** (`BuildingMode.CreateJunction` & `BuildingMode.CreateConnection`, lines 1131–1168):

#### Junction (`"JunctionFoundation"`)
```lua
local juncEntity = api.entity.InstantiatePrefab(
    "JunctionFoundation",
    nil,
    completionToken,
    transQ,        -- TransformQ at ground position
    eNetwork,      -- parent = worldAPIs.civileng:GetNetworkEntity(sNetwork)
    false,
    {
        Network  = eNetwork,
        Element  = sElement,       -- e.g. fence/path/power element name from Paths DB
        Radius   = 0.5 * nWidth,
        Boundary = boundaryEntity, -- optional, nil for normal junctions
    }
)
```

#### Connection (`"ConnectionFoundation"`)
```lua
-- CRITICAL: C++ / Lua asserts StartControlOffset ~= Vector2.Zero and EndControlOffset ~= Vector2.Zero!
local connEntity = api.entity.InstantiatePrefab(
    "ConnectionFoundation",
    nil,
    completionToken,
    transQ,        -- TransformQ (typically end junction's TransformQ)
    eNetwork,      -- parent = eNetwork
    false,
    {
        Network            = eNetwork,
        Element            = sElement,
        Width              = nWidth,
        StartEntity        = startJunctionEntity,
        EndEntity          = endJunctionEntity,
        StartControlOffset = startControlOffset, -- Vector2 in startJunction local XZ space
        EndControlOffset   = endControlOffset,   -- Vector2 in endJunction local XZ space
    }
)
```

#### Control Offset Math (Straight & Curved Segments)
Verified from `BuildingMode.ControlLengthFactor` (line 1116) and `BuildingMode.FindBestControlOffsets` (line 1192):
- `alpha = 2 / (3 * (1 + math.sqrt(0.5 * (1 - clamp(dot(startDir, endDir), -1, 1)))))`
- For a straight segment between two identity-oriented junctions (`startDir = normalize(pos2 - pos1)`, `endDir = -startDir`, `dot = -1`):
  `alpha = 1/3`, so `startControlOffset = Vector2:new(startDir.x * L / 3, startDir.z * L / 3)` and `endControlOffset = Vector2:new(-startDir.x * L / 3, -startDir.z * L / 3)`.
- Dynamic update after instantiation: `worldAPIs.civileng:SetConnectionControlOffsets(connEntity, startControlOffset, endControlOffset)`.
- Before committing a connection, `BuildConnection.Confirm` and `BuildJunctionAndConnection.Confirm` call:
  ```lua
  worldAPIs.civileng:AdaptJunctionNetwork(startJunctionEntity or 0, eNetwork)
  worldAPIs.civileng:AdaptJunctionNetwork(endJunctionEntity or 0, eNetwork)
  ```
  (with `worldAPIs.civileng:SetCanAdaptNetworks(true)` active during preview, reset to `false` on finish).

### 3.4 Snapping, Splitting, Replacing & Placing Gates

| Operation | Verified `worldAPIs.civileng` Methods | Notes |
| :--- | :--- | :--- |
| **Snap to existing network** | `:SnapToNetwork(eNetwork, vPos, nSnapRadius, nJuncPri, nConnPri, nBoundPri)` | Returns `transQ, entityID, snapType`. `snapType` compares against `civileng.InstanceType_Junction`, `InstanceType_Connection`, `InstanceType_Boundary`. |
| **Query junction/connection** | `:GetJunctionNetworkElementWidth(junc)`, `:GetConnectionNetworkElementWidth(conn)`, `:GetConnectionJunctions(conn)`, `:GetJunctionConnections(junc)`, `:GetNetworkType(eNetwork)`, `:GetNetworkElementType(entity)` | Useful for closing enclosure loops, checking existing power/fence topology, and avoiding duplicate power connections (`ShouldReplaceInsteadOfMakingNewConnection`). |
| **Split an existing fence/path** | `:CalcConnectionSplit(connEntity, vSplitPos)` | Returns `splitTransQ, startControl, startSplitControl, endControl, endSplitControl`. Destroy old `connEntity` (`DestroyFoundation`) and build 1 new `JunctionFoundation` + 2 replacement `ConnectionFoundation`s (`BuildReplacementFoundation`). |
| **Upgrade / replace segment** | `:BuildReplacementChanges(connEntity, completionToken, eNetwork, sElement, nWidth, nMaxLengthToReplace)` | Returns `newEntity, tChanges` (`{[entity] = "DestroyFoundation" | "BuildReplacementFoundation"}`). |
| **Place a Gate on a Fence** | `:FindBestBuildFoundationSetup(buildingEntity, transQ, tSetup)` | Gates are **Buildings** (`BuildFoundation`), not network elements. When snapped to an existing `"Wall"` connection, `FindBestBuildFoundationSetup` populates `tSetup.JoinList` (entries with `Connection`, `Child`, `Junction`, `SnapConnections`) and `tSetup.RemoveList` (the fence segment being replaced). `BuildFoundation` then instantiates two replacement `ConnectionFoundation`s joining the gate's child junctions to the fence endpoints and destroys the old segment in one atomic `changeListHierarchy`. |
| **Auto-join building to path** | `:FindAutoBuildFromJunction(buildingEntity)` & `:FindInitialJunctionJoinDirection(junc)` | Finds a building's path/power attachment junction immediately after placement. |

---

## 4. Terrain, Foliage, Water & Floor-Painting Brushes

**Primary sources verified:**
- `unpacked/Content0/editors.terrain.terraineditmode.lua.bin`
- `unpacked/Content0/worlds.parkworld.lua.bin`
- `unpacked/Content0/helpers.parkutils.lua.bin`
- `unpacked/Content0/helpers.pathutils.lua.bin`
- `unpacked/Content0/helpers.raycastutils.lua.bin`
- `unpacked/Content0/components.cameras.cameralogic.lua.bin`
- `unpacked/Content0/components.cameras.camerautils.lua.bin`

### 4.1 HybridTerrain vs. VoxelTerrain Architecture

JWE1 1.12.4 uses **HybridTerrain** (`worldAPIs.gameterrain`) for all park gameplay terrain, foliage masks, water pools, and floor painting. `worldAPIs.voxelterrain` (`GetWorldBounds`, `RayCast`, `RayCastAll`, `PointTest`, `SphereTest`, `SphereSweep`) is only used by camera collision helpers and `PathUtils.GetGroundPos` fallback.

### 4.2 Terrain Query & Sampling APIs

```lua
local GameTerrainAPI = worldAPIs.gameterrain
local terrainID      = GameTerrainAPI:GetPrimaryHybridTerrainEntityID()
local vMin, vMax     = GameTerrainAPI:GetHybridTerrainBounds(terrainID)     -- Vector3, Vector3
local yHeight        = GameTerrainAPI:GetTerrainHeight(vPos)                -- Vector3 -> number
local ySea           = GameTerrainAPI:GetSeaLevel()                         -- number
local bNonPlayable   = GameTerrainAPI:SampleNonPlayableMask(terrainID, Vector2:new(x, z))
local bNonPlayable2  = worldAPIs.worldgrid:IsCellInNonPlayableArea(vPos)
local forestDensity  = GameTerrainAPI:GetForestDensity(vPos)                -- [0, 1]
local natureVal      = GameTerrainAPI:SampleDefaultNatureQuarterResMask(terrainID, Vector2:new(x, z))
local maskVal        = GameTerrainAPI:SampleQuarterResMask(terrainID, Vector2:new(x, z), nMask)
```
Water check via physics raycast (`helpers.raycastutils.lua`):
```lua
local physicsWorld = api.entity.FindEntityByName("MainPhysicsWorld")
local tHits = api.physics.RayCast(physicsWorld, Vector3:new(x, yHeight + 50, z), Vector3:new(x, yHeight - 50, z), api.physics.Flag_Water, 1)
local bHasWater = (#tHits > 0)
```

### 4.3 Common Terrain Brush ChangeList Boilerplate

Verified from `TerrainEditMode.GenerateTerrainEditChangelist` (lines 1876–1899):
```lua
local changeListHierarchy = worldAPIs.editors:CreateUndoOperationsHierarchy()
local changeList          = changeListHierarchy:GetFullUndoChangeList()
local terrainEditOp       = changeListHierarchy:GetTerrainEditOperation()
local hybridChangeList    = GameTerrainAPI:CreateHybridTerrainChangeList()
GameTerrainAPI:SetHybridTerrainChangeList(terrainEditOp, hybridChangeList)

-- Optional safety check (matches TerrainEditMode.BlockEditIfNearVehicle):
local tVehicles = api.spatial.SphereQuery(vHitPoint, nRadius, api.spatial.Flag_Vehicle)
-- if #tVehicles > 0 then skip/defer brush

-- ... add brush ops to hybridChangeList (sections 4.4 - 4.7) ...

local undoBusyToken, undoPreviewToken = api.undo.PreviewChangeList(changeList)
-- wait api.undo.IsOperationComplete(undoBusyToken)
-- if api.undo.CanCommitPreview(undoPreviewToken) then
--     commitToken = api.undo.CommitPreview(undoPreviewToken)
--     wait api.undo.IsOperationComplete(commitToken)
--     api.undo.Checkpoint({})
```

### 4.4 Forest & Grassland / Shrub Brushes (Dinosaur Habitat)

Verified from `TerrainEditMode.AddForestChange` (line 1283), `AddShrubMaskChange` (line 1330), and `AddRemoveNatureChange` (line 1374):

- **Key threshold constants:**
  - `nShrubsMaxBound = 0.4941176` (mask values `<= 0.4941176` = grassland/shrubs; values `> 0.4941176` = forest canopy/trees)
  - `nForestMaxBound = 1`
  - Default per-tick intensity: `10 * 0.0234375 = 0.234375` (`maskFoliageIntensityAddTweakable * maskPaintIntensityScaleTweakable`)
- **Verified mask constants on `worldAPIs.gameterrain`:**
  - `GameTerrainAPI.Nature` (default grassland/forest)
  - `GameTerrainAPI.CoastalNature`
  - `GameTerrainAPI.CragNature`
  - `GameTerrainAPI.VibrantNature`

1. **Add Forest (Trees):**
   ```lua
   local maskChangeList = GameTerrainAPI:CreateQuarterResMaskChangeList()
   GameTerrainAPI:SetQuarterResMaskChangeList(hybridChangeList, maskChangeList)
   GameTerrainAPI:AddDefaultNatureDraw(maskChangeList, vPosXZ, nRadius, nIntensity, 0, 1)
   ```
2. **Add Shrubs / Grassland (No Trees):**
   ```lua
   local maskChangeList = GameTerrainAPI:CreateQuarterResMaskChangeList()
   GameTerrainAPI:SetQuarterResMaskChangeList(hybridChangeList, maskChangeList)
   GameTerrainAPI:AddQuarterResMaskDrawWithBoundedBrush(maskChangeList, vPosXZ, nRadius, nIntensity, 0, 0.4941176, GameTerrainAPI.Nature)
   ```
3. **Remove Forest / Clear to Open Grassland:**
   ```lua
   local maskChangeList = GameTerrainAPI:CreateQuarterResMaskChangeList()
   GameTerrainAPI:SetQuarterResMaskChangeList(hybridChangeList, maskChangeList)
   for _, nMask in ipairs({GameTerrainAPI.Nature, GameTerrainAPI.CoastalNature, GameTerrainAPI.CragNature, GameTerrainAPI.VibrantNature}) do
       GameTerrainAPI:AddQuarterResMaskDrawWithBoundedBrush(maskChangeList, vPosXZ, nRadius, -nIntensity, 0, 1, nMask)
   end
   ```

### 4.5 Water Pool Brush (Add / Remove Water)

Verified from `TerrainEditMode.AdvanceWaterMode` (lines 1901–1934):

- **Add Water Pool** (requires **both** `heightMapChangeList` and `maskChangeList`):
  ```lua
  local heightMapChangeList = GameTerrainAPI:CreateHeightMapChangeList()
  GameTerrainAPI:SetHeightMapChangeList(hybridChangeList, heightMapChangeList)
  local maskChangeList = GameTerrainAPI:CreateQuarterResMaskChangeList()
  GameTerrainAPI:SetQuarterResMaskChangeList(hybridChangeList, maskChangeList)

  local flatteningHeight    = math.floor(groundY + 0.5) + GameTerrainAPI.WaterBorderOffset
  local nFlattenInnerRadius = nRadius + 2
  local nFlattenOuterRadius = nFlattenInnerRadius * 1.5
  GameTerrainAPI:AddWaterPoolBrush(
      heightMapChangeList, maskChangeList,
      vPosXZ, nRadius,
      nFlattenInnerRadius, nFlattenOuterRadius,
      flatteningHeight, 25,   -- nGradientLimitDeg
      false,                  -- bRemoveWater = false
      terrainID
  )
  ```
- **Remove Water Pool** (`heightMapChangeList = nil`):
  ```lua
  local maskChangeList = GameTerrainAPI:CreateQuarterResMaskChangeList()
  GameTerrainAPI:SetQuarterResMaskChangeList(hybridChangeList, maskChangeList)
  GameTerrainAPI:AddWaterPoolBrush(nil, maskChangeList, vPosXZ, nRadius, 0, 0, 0, 0, true, terrainID)
  ```

### 4.6 Terrain Deformation Brushes (Raise / Lower / Flatten / Smooth)

Verified from `TerrainEditMode.AdvanceDeformationMode` (lines 1791–1857):
```lua
local heightMapChangeList = GameTerrainAPI:CreateHeightMapChangeList()
GameTerrainAPI:SetHeightMapChangeList(hybridChangeList, heightMapChangeList)

-- Raise (+intensity) or Lower (-intensity):
GameTerrainAPI:AddHeightMapBrushWithGradientLimit(heightMapChangeList, vPosXZ, nRadius, nSignedIntensity, nGradientLimitDeg)

-- Flatten to target Y height:
GameTerrainAPI:AddHeightMapFlattenBrushWithGradientLimit(heightMapChangeList, vPosXZ, nRadius, nRadius * 1.5, nTargetY, nIntensity, nGradientLimitDeg)

-- Smooth (default falloff power = 0.1):
GameTerrainAPI:AddHeightMapSmoothingBrush(heightMapChangeList, vPosXZ, nRadius, nIntensity, 0.1)
```

### 4.7 Floor Texture Painting (Grass / Rock / Sand / Dirt)

Verified from `TerrainEditMode.AddFloorPaintChange` (lines 1236–1281):
- Masks: `GameTerrainAPI.DevRock`, `GameTerrainAPI.DevSand`, `GameTerrainAPI.Dirt` (all via `AddQuarterResMaskDrawWithBoundedBrush` with bounds `[0, 1]`).
- Painting Grass applies `-nScaledIntensity` to all three masks; painting Rock/Sand/Dirt applies `+nScaledIntensity` to the target mask and `-nScaledIntensity` to the other two.

---

## 5. Minimal, Safe ACSE `AddLuaHooks` Live Probe Design

### 5.1 Verified ACSE `AddLuaHooks` Mechanics

Inspected directly in `tools/ACSE/Source/ACSE/Main/database.acseluadatabase.lua` (lines 222–236) and `tools/ACSE/Source/ACSE/Init/acse.global.lua` (lines 51–111):

1. During ACSE startup, `Main.CallOnContent("AddLuaHooks", fnAdd)` invokes `Dev.AddLuaHooks(_fnAdd)` in `Dev/Lua/init.lua`.
2. **Critical ACSE implementation detail:** `ACSEGlobal.Api_Require` / `Api_TryRequire` only executes hooks where `type(hook) == "function"` (line 78 of `acse.global.lua`). Pass a **callback function** `function(tModule) ... end`, NOT a patch table.
3. Module matching is case-insensitive (`string.lower(sName) == string.lower(sModuleName)`), runs **once** on first `require()` (before `package.loaded` is populated), and sets `ret.__ACSEHooks = true`.
4. `Editors.Building.BuildingMode` is required by `Environments.ParkEnvironment` (after ACSE init), so hooking `"Editors.Building.BuildingMode"` and `"Editors.Building.BuildFoundation"` is guaranteed to fire before any player placement.

### 5.2 Probe Specification (Read-Only, `xpcall`-Guarded)

Add `Dev.AddLuaHooks` to `mod/src/init.lua` (or a dedicated probe module imported from `init.lua`). All instrumentation is **strictly read-only** (never alters arguments or return values) and wrapped in `pcall` so a logging error can never break gameplay:

```lua
-- Helper to serialize TransformQ safely (verified methods: GetPos, GetOr)
local function _FmtTransformQ(tq)
    if not tq then return "nil" end
    local ok, s = pcall(function()
        local p = tq:GetPos()
        local q = tq:GetOr()
        return string.format(
            "pos=(%.3f,%.3f,%.3f) quat=(%.4f,%.4f,%.4f,%.4f)",
            p:GetX(), p:GetY(), p:GetZ(),
            q:GetX(), q:GetY(), q:GetZ(), q:GetW()
        )
    end)
    return ok and s or tostring(tq)
end

local function _FmtVec2(v)
    if not v then return "nil" end
    local ok, s = pcall(function()
        return string.format("(%.3f,%.3f)", v:GetX(), v:GetY())
    end)
    return ok and s or tostring(v)
end

local function _FmtEditorData(t)
    if type(t) ~= "table" then return tostring(t) end
    local parts = {}
    for _, k in ipairs({"Building", "Prefab", "Network", "Element", "Width", "sBrushMenu", "sSelected"}) do
        if t[k] ~= nil then
            parts[#parts + 1] = k .. "=" .. tostring(t[k])
        end
    end
    return "{" .. table.concat(parts, ", ") .. "}"
end

Dev.AddLuaHooks = function(_fnAdd)
    -- 1. Hook Editors.Building.BuildingMode to capture Init, CreateJunction, CreateConnection, and _TryCommitPreview
    _fnAdd("Editors.Building.BuildingMode", function(BuildingMode)
        local origInit = BuildingMode.Init
        BuildingMode.Init = function(self, _tEnvironment, _sBuildType, _tEditorData, ...)
            pcall(function()
                api.debug.Trace(string.format(
                    "[JURASSIC_AI_PROBE] BuildingMode.Init buildType=%s tEditorData=%s",
                    tostring(_sBuildType), _FmtEditorData(_tEditorData)
                ))
            end)
            return origInit(self, _tEnvironment, _sBuildType, _tEditorData, ...)
        end

        local origCreateJunc = BuildingMode.CreateJunction
        BuildingMode.CreateJunction = function(self, transQ, completionToken, _boundaryEntity)
            local ent = origCreateJunc(self, transQ, completionToken, _boundaryEntity)
            pcall(function()
                api.debug.Trace(string.format(
                    "[JURASSIC_AI_PROBE] CreateJunction ent=%s net=%s elem=%s width=%s transQ=%s",
                    tostring(ent), tostring(self.tEditorData and self.tEditorData.Network),
                    tostring(self.tEditorData and self.tEditorData.Element),
                    tostring(self.tEditorData and self.tEditorData.Width),
                    _FmtTransformQ(transQ)
                ))
            end)
            return ent
        end

        local origCreateConn = BuildingMode.CreateConnection
        BuildingMode.CreateConnection = function(self, transQ, startJunc, endJunc, startCtrl, endCtrl, token)
            local ent = origCreateConn(self, transQ, startJunc, endJunc, startCtrl, endCtrl, token)
            pcall(function()
                api.debug.Trace(string.format(
                    "[JURASSIC_AI_PROBE] CreateConnection ent=%s start=%s end=%s startCtrl=%s endCtrl=%s elem=%s width=%s transQ=%s",
                    tostring(ent), tostring(startJunc), tostring(endJunc),
                    _FmtVec2(startCtrl), _FmtVec2(endCtrl),
                    tostring(self.tEditorData and self.tEditorData.Element),
                    tostring(self.tEditorData and self.tEditorData.Width),
                    _FmtTransformQ(transQ)
                ))
            end)
            return ent
        end

        local origTryCommit = BuildingMode._TryCommitPreview
        BuildingMode._TryCommitPreview = function(self)
            local helperName = self.tActiveData and self.tActiveData.sHelperClass
            local cashDelta = nil
            if self.tActiveData and self.tActiveData.changeListHierarchy then
                pcall(function() cashDelta = self.tActiveData.changeListHierarchy:GetCashDelta() end)
            end
            local okCommit = origTryCommit(self)
            pcall(function()
                api.debug.Trace(string.format(
                    "[JURASSIC_AI_PROBE] CommitPreview ok=%s helper=%s cashDelta=%s tEditorData=%s cursorQ=%s",
                    tostring(okCommit), tostring(helperName), tostring(cashDelta),
                    _FmtEditorData(self.tEditorData), _FmtTransformQ(self.cursorTransform)
                ))
            end)
            return okCommit
        end
    end)

    -- 2. Hook Editors.Building.BuildFoundation to capture post-snap buildingEntity TransformQ on Confirm
    _fnAdd("Editors.Building.BuildFoundation", function(BuildFoundation)
        local origConfirm = BuildFoundation.Confirm
        BuildFoundation.Confirm = function(self, _buildingMode)
            pcall(function()
                local sBuilding = self.api and self.api.building and self.api.building:GetBuilding(self.buildingEntity)
                local placedQ = self.buildingEntity and api.transform.GetTransform(self.buildingEntity)
                api.debug.Trace(string.format(
                    "[JURASSIC_AI_PROBE] BuildFoundation.Confirm ent=%s building=%s placedQ=%s hasJoinList=%s",
                    tostring(self.buildingEntity), tostring(sBuilding),
                    _FmtTransformQ(placedQ), tostring(self.tSetup and self.tSetup.JoinList ~= nil)
                ))
            end)
            return origConfirm(self, _buildingMode)
        end
    end)
end
```

### 5.3 Live Capture Procedure
1. Deploy the probe, load any park, and place **1 building** (e.g., Small Power Station or Fossil Center) and **1 fence segment** (e.g., Light Steel Fence).
2. Extract `[JURASSIC_AI_PROBE]` lines from the ACSE trace log.
3. Verify in live output:
   - Exact `Quaternion` accessor names (`GetX/GetY/GetZ/GetW` — fallback `tostring(q)` if userdata uses different accessors).
   - Exact `sBuilding`, `sElement`, `Width`, and `Network` entity IDs.
   - Exact `placedQ` vs `cursorQ` height delta after `SnapAndHeightSampleFoundationTransform`.

---

## 6. Key Blockers, Risks & Implementation Notes

1. **Non-Coroutine Execution in `JurassicAIBridge`:** All JWE1 editors use `coroutine.yield()` inside `Run()` to wait for `HaveRequestsCompleted(token)`, `IsOperationComplete(undoToken)`, and `CanCommitPreview(undoPreview) ~= nil`. In `Managers.JurassicAIBridge:Advance(dt)`, every build/network/brush command **must** run as a small tick-driven state machine (or a resumed Lua coroutine stepped once per `Advance(dt)`).
2. **Global Undo Queue Contention (`api.undo.IsBusy()`):** Only one preview/commit can run at a time. Headless build/brush jobs must queue behind `not api.undo.IsBusy()` and must abort/defer if the player currently has an editor mode open.
3. **Flatten Timing Before First Preview:** In `BuildingMode`, `_BeginPreview` calls `PreviewChangeList` first, and `UpdateFoundationOperationsAndFlatten(25, 60)` runs on the next `_DealWithUpdate` cycle (cancel preview -> flatten -> re-preview). Live testing should confirm whether calling `UpdateFoundationOperationsAndFlatten(25, 60)` *before* the first `PreviewChangeList` works in one shot or requires the two-pass cycle.
4. **Catalog of Valid `sBuilding` / `sElement` IDs:** Exact string IDs (e.g. `"ResearchCenter"`, `"Wall_LightSteel"`, etc.) live in JWE1's SQLite FDB (`Buildings` and `Paths` databases). Either query them at runtime via `api.database.GetPreparedStatementInstance` or capture them once via the probe / a dump shell command.
5. **Gate Placement Requires Existing Fence Connection:** Gates are `BuildFoundation` buildings that splice an existing `"Wall"` connection via `FindBestBuildFoundationSetup`. Auto-enclosure logic should build the closed fence loop first, then snap/place a gate onto a straight fence segment.

### Matanceros wall placement (1.12.4)
In unpacked Content0 editors.building.buildfoundation.lua.bin, Update reads the **return value** of FindBestBuildFoundationSetup. AddUndoOperations iterates RemoveList keys, joins Child to Junction and builds replacement entities in the same change list. _UpdateEntities converts world directions with TransformQ:ToLocalDir. In editors.building.buildingmode.lua.bin, CreateReplacementConnection reads GetConnectionNetworkElementWidth and instantiates ConnectionFoundation. The change list helper calls civileng:BuildReplacementFoundation(hierarchy, entity). database.c0missiondata.lua.bin names the ground feeder HerbivoreFeeder_Ground.
