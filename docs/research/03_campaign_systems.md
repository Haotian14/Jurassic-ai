# Track 3: Campaign Progression Systems (JWE1 1.12.4)

All managers, interfaces, methods, and database calls documented below were verified directly by decompiling `unpacked/Content0/*.lua.bin` (JWE1 1.12.4 Cobra Engine / Lua 5.3).

---

## 0. Accessing Managers, World APIs, and Career State

From any world-scoped Lua mod/bridge script (e.g., an ACSE manager or world script):

```lua
local GameDatabase = require("Database.GameDatabase")
local worldScript  = api.world.GetScript(api.world.GetActive())
local tEnv         = worldScript.tEnvironment
local tWorldAPIs   = api.world.GetWorldAPIs()

-- World-environment manager interfaces
local iDigSiteManager           = tEnv:RequireInterface("Interfaces.IDigSiteManager")
local iExpeditionManager        = tEnv:RequireInterface("Interfaces.IExpeditionManager")
local iFossilInventoryManager   = tEnv:RequireInterface("Interfaces.IFossilInventoryManager")
local iFossilExtractionManager  = tEnv:RequireInterface("Interfaces.IFossilExtractionManager")
local iResearchManager          = tEnv:RequireInterface("Interfaces.IResearchManager")
local iGeneticEngineeringManager = tEnv:RequireInterface("Interfaces.IGeneticEngineeringManager")
local iGenomeLibraryManager     = tEnv:RequireInterface("Interfaces.IGenomeLibraryManager")
local iGeneLibraryManager       = tEnv:RequireInterface("Interfaces.IGeneLibraryManager")
local iMissionManager           = tEnv:RequireInterface("Interfaces.IMissionManager")
local iSabotageManager          = tEnv:RequireInterface("Interfaces.ISabotageManager")
local iIslandSwitchManager      = tEnv:RequireInterface("Interfaces.IIslandSwitchManager")
local iIslandProgressManager    = tEnv:RequireInterface("Interfaces.IIslandProgressManager")
local iCareerProgressManager    = tEnv:RequireInterface("Interfaces.ICareerProgressManager")
local iParkSystemsDisableManager = tEnv:RequireInterface("Interfaces.IParkSystemsDisableManager")

-- Game-environment data interface (note: api.game.GetEnvironment(), not world tEnv)
local iResearchData = api.game.GetEnvironment():RequireInterface("Interfaces.IResearchData")

-- Career & Island database tables
local tCareer      = GameDatabase.GetCurrentCareer()
local sIslandID    = tWorldAPIs.park:GetIslandID()
local tIslandTable = GameDatabase.GetIslandTable(sIslandID)
```

> **Note on `RequireInterface` vs `RequireManager`**: `tEnv:RequireInterface("Interfaces.I*")` returns a proxy restricted to `Interface.Methods`. Some read-only internal tables (such as `MissionManager.tMissions`) are only exposed on the manager instance via `tEnv:RequireManager("Managers.MissionManager")` or via `tCareer` accessors.

---

## 1. Expeditions & Fossils

Verified files:
- `interfaces.idigsitemanager.lua.bin` / `managers.digsitemanager.lua.bin`
- `interfaces.iexpeditionmanager.lua.bin` / `managers.expeditionmanager.lua.bin`
- `interfaces.ifossilinventorymanager.lua.bin` / `managers.fossilinventorymanager.lua.bin`
- `interfaces.ifossilextractionmanager.lua.bin` / `managers.fossilextractionmanager.lua.bin`
- `editors.management.expeditioncenterscreen.lua.bin`

### 1.1 Listing Dig Sites (`Interfaces.IDigSiteManager`)
- `GetAllDigSiteData(bIncludeFossilAvailability, tAllFossilData)` → returns `map<sSiteID, tDigSite>` (pass `true` for `bIncludeFossilAvailability` to populate `tFossils` and remaining counts).
- `GetDigSiteData(sSiteID, bIncludeFossilAvailability, tAllFossilData)` → single `tDigSite` table.
- `GetRemainingGenomePercentage(sGenomeID)` → number.
- `GetAvailableGenomeData(sGenomeID)` → `{ nPerc, nCount }` (or `0` if absent).
- `AreAvailableDigSitesFullyDepleted()` / `AreAllDigSitesFullyDepleted()` → boolean.
- `SetDigSiteViewed(sSiteID)` → clears UI "new" flag.

Verified `tDigSite` fields (from `DigSiteManager._ConvertDigSiteRowToData`):
- `sSiteID`, `sName`, `sTerritoryID`, `sCountryName`, `sLocationName`, `nLongitude`, `nLatitude`
- `nStaffRequired`, `nExpeditionCost` (JP-era adjusted), `nExpeditionLength`
- `bLocked` (boolean), `bCurrentlyDepleted` (boolean), `bIsPlayerFacing` (boolean)
- When `bIncludeFossilAvailability == true`:
  - `tFossils` (array of `{ sFossilID, nQuality, nWeighting, nNumberOriginallyAvailable, nNumberRemaining, bIsJunk, nOperationsStrength, bLocked }`)
  - `nTotalFossilsOriginallyAvailable`, `nTotalFossilsRemaining`, `nTotalUnlockedFossilsOriginallyAvailable`, `nTotalUnlockedFossilsRemaining`

### 1.2 Dispatching Expeditions (`Interfaces.IExpeditionManager`)
- `GetExpeditionTeamAvailability()` → returns `(nAvailableStaff, nTotalStaff)`.
- `CalculateExpeditionLength(tDigSite)` → returns effective duration (seconds) after speed upgrades and challenge-mode multiplier.
- `StartExpedition(sSiteID)` → deducts `tDigSite.nExpeditionCost` via `moneyAPI:ModifyCash(-cost, ExpenditureCategory_Expedition)`, spawns helicopter (unless `DigsAndFossils.ExpeditionSkipTravel`), rolls fossils, emits `MsgType_ExpeditionStartedMessage`.
- `GetGenomePercentageHeldByExpeditions(sGenomeID)` → number.
- `UnlockDigTeam(nDigTeamIndex)` → unlocks team `2..MaxExpeditionTeams` (usually auto-triggered on `MsgType_TechChangedMessage`).
- Active expeditions can be read via `tCareer:AccessActiveExpeditions()` (each entry has `nExpeditionID`, `sSiteID`, `nStaffMembers`, `nLength`, `nTimeTaken`, `nState` where `1=Leaving, 2=Digging, 3=Returning, 4=WaitingForInventorySpace, 5=Finished`, and `tFossilsFound`).

**Preconditions for `StartExpedition(sSiteID)`** (all checked with `api.debug.Assert` before returning):
1. `tDigSite ~= nil` and `not tDigSite.bLocked`.
2. No expedition already active for `sSiteID`.
3. `tDigSite.nTotalUnlockedFossilsRemaining > 0`.
4. `nAvailableStaff >= tDigSite.nStaffRequired`.
5. `tWorldAPIs.money:CanModifyCash(-tDigSite.nExpeditionCost)`.
6. Expedition progress only ticks while `IGlobalBuildingStatusManager:HasFunctioningBuildingOnIsland(sIslandID, Building_ExpeditionCentre)` is true.
7. Returning expeditions stall in state `4` (`WaitingForInventorySpace`) until `FossilInventoryManager:GetSize() + #tFossilsFound <= FossilInventoryManager:GetCapacity()`.

### 1.3 Fossil Inventory & Selling Minerals/Fossils (`Interfaces.IFossilInventoryManager`)
- `GetSize()` / `GetCapacity()` → current count and capacity (base 8 + 1 per functioning `Building_Laboratory` `Upgrade_Other`).
- `GetFossil(nItemID)` → `{ nItemID, sFossilID, nQuality, nStrength, nNewTimestamp }`.
- To enumerate all inventory items: `local tInv = tCareer:AccessFossilInventory()` and iterate `pairs(tInv.tItems)`.
- `SellFossil(nItemID)` → removes fossil and credits `moneyAPI:ModifyCash(nSaleValue, ExpenditureCategory_MiscFossilSales or ExpenditureCategory_DinosaurFossilSales)`. Works for both sellable minerals (`bIsJunk == true`) and excess DNA fossils.
- `GetFossilPriceAdjustedByEra(nBasePrice, nQuality)` → era-adjusted sale price.
- `GetTotalPercentageOfGenome(sGenomeID)` → total DNA % currently sitting in inventory for `sGenomeID`.
- `RemoveFossil(nItemID)`, `AddFossil(sFossilID, nQuality, nStrength)`, `SetFossilViewed(nItemID)`, `GetFossilName(sFossilID, nQuality)`.

> **Important AI Guardrail for `SellFossil`**: `FossilInventoryManager:SellFossil(nItemID)` itself does **not** enforce the UI's soft-lock protection! In `_RefreshDataStoreSellDetails`, the UI blocks selling a DNA fossil if `(library% + inventory% + expeditions% + digSites%) - thisFossil% < dinosaursAPI:GetGenomeMaxPercentage()`. The AI should only sell `bIsJunk` fossils (minerals/amber/gold) or DNA fossils whose species is already at 100% (`dinosaursAPI:GetGenomeMaxPercentage()`).

### 1.4 Extracting DNA (`Interfaces.IFossilExtractionManager`)
- `CanExtractAnyFossil()` → returns `(bCanExtract, sReasonKey)`. Checks not sandbox mode and `nNumberOfExtractionsInProgress < 6` (1 concurrent + 5 queued).
- `GetCurrentAndMaxExtractions()` → returns `(nInProgress, nMaxTotal)`.
- `CanExtractFossil(nInventoryItemID, bAssertIfCant)` → pass `false` for `bAssertIfCant`! Verifies fossil exists, contains a genome (`iExpeditionData:GetGenomeIDForFossil(sFossilID) ~= nil`), not already queued/extracting, `Building_Laboratory` operations strength `>= tFossil.nStrength`, and `CanExtractAnyFossil()`.
- `StartFossilExtraction(nInventoryItemID)` → checks `CanExtractFossil` and cash (`moneyAPI:GetCash() >= iExpeditionData:GetExtractionCostForFossil(nQuality)`), deducts cost (`ExpenditureCategory_GenomeExtraction`), queues extraction, emits `MsgType_FossilExtractionStartedMessage`.
- `CancelFossilExtraction(nInventoryItemID)` → cancels and refunds full extraction cost (`ExpenditureCategory_GenomeExtractionRefund`).
- `IsFossilExtractingOrQueued(nInventoryItemID)` / `IsFossilExtracting(nInventoryItemID)` → boolean.
- `CalculateExtractionTime(tFossilInventoryItem)` / `CalculateFossilGenomePercentage(sFossilID, nQualityLevel)` → numbers.
- `GetExtractingGenomePercentage(sGenomeID)` → number.
- `CollectExtractedGenome(nInventoryItemID)` → **Note**: `FossilExtractionManager._AdvanceExtractions` automatically calls `self:CollectExtractedGenome(...)` as soon as `nTimeTaken >= nLength` (adding genome % via `GenomeLibraryManager:AddGenomePercentage`, removing the fossil from inventory, and emitting `MsgType_FossilExtractionCompletedMessage`), so manual collection is not required!
- Extractions only advance while `IGlobalBuildingStatusManager:HasFunctioningBuildingOnIsland(sIslandID, Building_Laboratory)` is true.

---

## 2. Research, Vaccines & Genetics

Verified files:
- `interfaces.iresearchmanager.lua.bin` / `managers.researchmanager.lua.bin`
- `editors.management.researchscreen.lua.bin`
- `interfaces.idiseasemanager.lua.bin` / `managers.diseasemanager.lua.bin`
- `interfaces.igeneticengineeringmanager.lua.bin` / `managers.geneticengineeringmanager.lua.bin`
- `interfaces.igenomelibrarymanager.lua.bin` / `managers.genomelibrarymanager.lua.bin`
- `interfaces.igenelibrarymanager.lua.bin`

### 2.1 Research & Tech Enumeration (`Interfaces.IResearchManager` + `Interfaces.IResearchData`)
Enumerating all techs & checking completion:
- `local sGameMode = GameDatabase.GetGameModeForCareerID(tCareer:GetCareerType())`
- `local bIsJPEra  = tCareer:IsJPEra()`
- `local tAllTechs = iResearchData:GetAllTechsIncludingUIData(sGameMode, bIsJPEra, tCareer)` → `map<nTechID, tTechData>`
- `local tTechData = iResearchData:GetTech(nTechID, sGameMode, bIsJPEra, tCareer)`
- `tCareer:GetResearchCompleted(nTechID)` → boolean (canonical unlocked/completed check).
- `tCareer:AccessActiveResearches()` → map of active/queued research entries (`nTechID`, `nCost`, `nLength`, `nTimeTaken`, `nState`, `nTeamIndex`).

Key `Interfaces.IResearchManager` methods:
- `CanBeginAnyResearch()` → `(bOK, sError)`.
- `GetResearchTeamAvailability()` → `(nAvailable, nTotal)`.
- `BeginResearch(nTechID)` → deducts cost (`ExpenditureCategory_Research`), assigns free research team, starts timer, emits `MsgType_TechChangedMessage`.
- JWE1 1.12.4, local disassembly of `managers.researchmanager.lua.bin` (603–721, 728–733, 781–786). `CouldResearchTech` checks operations strength only. `BeginResearch` asserts on failure of `_CanBeginResearch(nTechID, tTechData, false)`. Passing nil for the data requests the manager's own lookup. Reject the request if that guard cannot be evaluated.
- `CancelResearch(nTechID)` → cancels and refunds 50% (`Research.RefundAmount` default `0.5`, `ExpenditureCategory_ResearchRefund`).
- `GetRefundValueForActiveResearch(nTechID)` → number.
- `IsTechBeingResearched(nTechID)` / `IsValidTech(nTechID)` / `IsTechVisible(nTechID)` / `IsTechEasilyResearchable(nTechID)` / `CouldResearchTech(nTechID)` → boolean.
- Lock inspection helpers: `GetIsLockedByExternalUnlock(nTechID)`, `GetIsLockedByGameUnlock(nTechID)`, `GetIsLockedByReputation(nTechID)`, `GetIsLockedByRating(nTechID)`, `GetIsLockedByOperationsStrength(nTechID)`, `IsLockedByDLC(nTechID)`.
- Metadata: `GetTechName(nTechID)`, `GetTechDescription(nTechID)`, `GetTechSubcategoryName(nTechID)`, `GetAvailableTechCount()`.
- Unlock lists: `GetReputationTechs(sIslandID, sDivision, bIgnoreExt, bIgnoreDLC)`, `GetIslandRatingTechs(sIslandID)`, `GetExternalUnlockTechs(sExternalUnlockID)`.

### 2.2 Checking & Researching Disease Vaccines (`Managers.DiseaseManager`)
In `managers.diseasemanager.lua.bin` (`_OnDinosaurDiseaseCountChangedMessage`):
```lua
local tDiseaseData = GameDatabase.GetDiseaseData(sIslandID, sDiseaseType)
local nResearchTechID = tDiseaseData and tDiseaseData.nResearchTechID
local bVaccineUnlocked = (nResearchTechID == nil) or tCareer:GetResearchCompleted(nResearchTechID)
```
- If `not bVaccineUnlocked`, the AI can immediately start researching the cure by calling `iResearchManager:BeginResearch(nResearchTechID)` (after verifying locks/funds/team availability).
- Active diseased dinosaurs and spreadability are queried via `tWorldAPIs.dinosaurs` (`GetDiseaseSourceCount(nDiseaseType)`, `DiseaseTypeToString(nDiseaseType)`, `IsDiseaseSpreadable(sDiseaseType)`).

### 2.3 Genomes & Genetic Engineering (`Interfaces.IGenomeLibraryManager`, `Interfaces.IGeneticEngineeringManager`, `Interfaces.IGeneLibraryManager`)
**Genome progress & viability (`tCareer` + `IGenomeLibraryManager` + `tWorldAPIs.dinosaurs`):**
- `tCareer:GetGenomePercentage(sGenomeID)` → internal genome percentage.
- `tCareer:GetGenomeExists(sGenomeID)` → boolean.
- `tWorldAPIs.dinosaurs:GetGenomeMinPercentage()` / `GetGenomeMaxPercentage()` → viability threshold (typically 50% display) and max (100%).
- `tWorldAPIs.dinosaurs:ConvertGenomePercentageFromInternalToDisplay(nInternal)` → display percentage.
- `iGenomeLibraryManager:AddGenomePercentage(sGenomeID, nPercentage, bDisableNotifications)` / `IncreaseGenomeToPercentage(...)` / `UnlockGenome(sGenomeID, bDisableNotifications)` (primarily for hybrids or mission rewards; normal progression comes from `FossilExtractionManager`).

**Modifying genomes (`Interfaces.IGeneticEngineeringManager`):**
- `CanModifyGenome(sGenomeID)` → `(bCanModify, sReasonKey)` (requires `GetGenomePercentage(sGenomeID) >= GetGenomeMinPercentage()` and genome has sequence gaps).
- `GetAllGapTypesForGenome(sGenomeID)` / `GetAllUnlockedGapTypesForGenome(sGenomeID)` → inspect available sequence gap indices (`1..19`, with 3 initially unlocked and more unlocking linearly as genome % increases).
- `GetGapTypeIDForGenomeGap(sGenomeID, nGapIndex)` → `nGapTypeID` or `nil`.
- `GetGeneTypeForGenomeGap(sGenomeID, nGapIndex)` / `SetGeneTypeForGenomeGap(sGenomeID, nGapIndex, nGeneTypeID)` → reads/sets non-cosmetic gene slot; emits `MsgType_GenomeModifiedMessage`.
- `GetCosmeticForGenomeGap(sGenomeID, nGapIndex)` / `SetCosmeticForGenomeGap(sGenomeID, nGapIndex, nCosmeticID, sGeneID)` → reads/sets skin cosmetic slot; emits `MsgType_GenomeModifiedMessage`.
- `SetAllGenomeGapsToDefault(sGenomeID)` / `AreAllGenomeGapsSetToDefault(sGenomeID)` → reset/check defaults.
- `CalculateTraitModificationsForGenome(sGenomeID, bUsePreview)` → returns `(tTraitModifications, bAnyModifications)` including `viability`, `prestigeBonus`, `costMultiplier`, and stat deltas.
- `CalculateFinalIncubationCost(...)` → computes modified incubation cost.
- `GetModifiedSequenceGapsAndGeneTypesForGenome(sGenomeID)` → returns `(nModified, nUnmodified, tGeneTypes, tGeneTypePriorities, tCosmeticGenes)`.

**Checking unlocked genes/cosmetics (`Interfaces.IGeneLibraryManager`):**
- `IsGapTypeCosmetic(nGapTypeID)` → boolean.
- `GetGeneTypesForGapType(nGapTypeID)` / `GetCosmeticsForGapType(nGapTypeID, sGenomeID)` → valid IDs for a slot.
- `GetGeneUnlocked(nGeneID)` / `GetCosmeticUnlocked(nCosmeticID)` → boolean.
- `GetHighestPriorityGeneOfType(nGeneTypeID)` / `GetGeneTraits(nGeneID)` / `GetCosmeticInfo(nCosmeticID)` → trait/viability/cost info.

---

## 3. Dinosaur Transport, Selling & Carcass Removal

Verified files:
- `components.vehicleaidirector.lua.bin`
- `editors.dinosaur.transportselectdinosauruimode.lua.bin`
- `editors.dinosaur.selectdinosaurdestinationuimode.lua.bin`
- `vehicletasks.transportdinosaur.lua.bin`

`VehicleAIDirector` is a world component exposed directly on `tWorldAPIs.VehicleAIDirector` (no `RequireInterface` needed).

### 3.1 Verified `VehicleAIDirector` Transport API
- `SubmitDinosaurTransportRequest(dinosaurEntity, loanID, vDestination, tExistingStartEntities, nEffectiveDinosaurAge, bRaptorCapture)` → returns `boolean` (`false` if a transport request is already submitted for `dinosaurEntity`).
- `RetractDinosaurTransportRequest(dinosaurEntityID, loanID)` → cancels a queued (not yet active) transport request; returns `boolean`.
- `IsTransportRequestSubmitted(dinosaurEntity)` / `IsTransportRequestPending(dinosaurEntity)` → `boolean` (queued or active).
- `IsTransportRequestActive(dinosaurEntity)` → `boolean` (helicopter has already picked up the task).

### 3.2 Exact Call Patterns for All 3 Operations
**Preconditions** (from `TransportSelectDinosaurUIMode._IsValidTarget`):
- `not tWorldAPIs.dinosaurs:IsConscious(dinosaurEntity)` (must be tranquillized or dead).
- `not tWorldAPIs.VehicleAIDirector:IsTransportRequestSubmitted(dinosaurEntity)`.

1. **Relocate a tranquillized dinosaur to a world position (`vDestination` = `Vector3`)**:
   ```lua
   tWorldAPIs.VehicleAIDirector:SubmitDinosaurTransportRequest(dinoEntity, nil, vDestination, nil, nil, nil)
   ```
2. **Sell a live tranquillized dinosaur** (from `SelectDinosaurDestinationUIMode._SellDinosaur` & `vehicletasks.transportdinosaur.lua`):
   ```lua
   local nEffectiveAge = tWorldAPIs.dinosaurs:GetEffectiveAge(dinoEntity)
   tWorldAPIs.VehicleAIDirector:SubmitDinosaurTransportRequest(dinoEntity, nil, nil, nil, nEffectiveAge, nil)
   ```
   - Passing `_vDestination = nil` for a live dinosaur instructs the transport helicopter to fly it off-island, credit `DinosaurUtils.CalculateSellPrice(dinoEntity, dinosaursAPI, iGeneticEngineeringManager, nEffectiveAge)` via `money:ModifyCash(nSalePrice, ExpenditureCategory_DinosaurSales)`, and despawn it (`DRT_Sold`).
3. **Remove a dead dinosaur carcass** (from `TransportSelectDinosaurUIMode.Init` Confirm handler):
   ```lua
   local tDeadDinos = tWorldAPIs.dinosaurs:GetDeadDinosaurs(false)
   for _, deadEntity in ipairs(tDeadDinos) do
       if not tWorldAPIs.VehicleAIDirector:IsTransportRequestSubmitted(deadEntity) then
           tWorldAPIs.VehicleAIDirector:SubmitDinosaurTransportRequest(deadEntity, nil, nil, nil)
       end
   end
   ```
   - Passing `_vDestination = nil` for a dead dinosaur dispatches a transport helicopter to lift and remove the carcass (no sale payout).

---

## 4. Contracts, Missions, Reputation, Sabotage & Island Switching

Verified files:
- `interfaces.imissionmanager.lua.bin` / `managers.missionmanager.lua.bin`
- `editors.management.contractsscreen.lua.bin`
- `interfaces.iislandprogressmanager.lua.bin` / `managers.islandprogressmanager.lua.bin`
- `interfaces.isabotagemanager.lua.bin` / `managers.sabotagemanager.lua.bin`
- `interfaces.iislandswitchmanager.lua.bin` / `managers.islandswitchmanager.lua.bin`
- `interfaces.icareerprogressmanager.lua.bin` / `managers.careerprogressmanager.lua.bin`
- `interfaces.iparksystemsdisablemanager.lua.bin` / `managers.parksystemsdisablemanager.lua.bin`
- `helpers.divisions.lua.bin`

### 4.1 Division Reputation (`GameDatabase` + `Interfaces.IIslandProgressManager`)
Canonical division codes (`Helpers.Divisions`):
- Modern/JW divisions: `"sci"` (Science), `"ent"` (Entertainment), `"sec"` (Security) (plus `"dlc2"`).
- JP-era divisions: `"grant"`, `"sattler"`, `"malcolm"`, `"hammond"`, `"cabot"`.

Querying current & highest reputation on an island:
```lua
local tIslandTable = GameDatabase.GetIslandTable(sIslandID)
local tRep         = tIslandTable:GetIslandReputation()        -- { ent = num, sci = num, sec = num }
local tHighestRep  = tIslandTable:GetHighestIslandReputation() -- peak reputation achieved per division
local nHighestStar = tIslandTable:GetHighestIslandRating()     -- peak star rating
```
- `IParkSystemsDisableManager:IsReputationDisabled()` / `IsContractsDisabled()` / `IsFinanceDisabled()` / `IsRatingsDisabled()` tell the AI whether those systems are active on the current island/mode.
- `Interfaces.ITutorialUIManager` (verified in `unpacked/Content0/interfaces.itutorialuimanager.lua.bin` / `managers.tutorialuimanager.lua.bin`) exposes `GetIsInTutorial()` -> boolean, and `missions.actions.setplacementboxes.lua.bin` configures tutorial build boxes via `tWorldAPIs.civileng:ClearTutorialBoxes()` / `AddTutorialBox(...)`.
- `Components.Hatchery` (`unpacked/Content0/components.hatchery.lua.bin`) exposes `GetCapacity(nHatcheryEntityID)`, `GetHatchlingIDInSlotIndex(nHatcheryEntityID, nSlotIndex)`, and `AddHatchlingByGenome(nHatcheryEntityID, sGenomeID, nSlotIndex)`.

### 4.2 Contracts & Story Missions (`Interfaces.IMissionManager`)
Mission lifecycle states returned by `GetMissionState(sIslandID, sMissionID)`:
- `"unavailable"`, `"available"`, `"offered"`, `"active"`, `"complete"`, `"collected"`, `"declined"`, `"cancelled"`.

Key `Interfaces.IMissionManager` methods:
- **Requesting a contract**: `RequestDivisionContract(sDivision)` where `sDivision` is `"ent"`, `"sci"`, or `"sec"` (handles both curated early-campaign contracts and procedural template contracts; triggers cooldown `nRequestContractButtonCooldown`). `CancelRequestDivisionContract(sDivision)` resets the request cooldown flag.
- **Accepting**: `AcceptMission(sIslandID, sMissionID, bAllowCancelMissions)` → returns `(bSuccess, sError)`. Works for both `"offered"` contracts and `"offered"` story missions (pass `bAllowCancelMissions = true` if replacing an active story mission).
- **Declining**: `DeclineMission(sIslandID, sMissionID)` → declines an `"offered"` contract/mission; returns `(bSuccess, sError)`.
- **Cancelling**: `CancelMission(sIslandID, sMissionID)` → cancels an `"active"` or `"complete"` contract/mission (in Challenge mode, applies cash penalty queryable via `GetMissionCashPenalty(sIslandID, sMissionID)`); `CancelActiveStoryMission()` cancels the active story mission.
- **Collecting reward**: `CollectMissionReward(sIslandID, sMissionID)` → transitions `"complete"` → `"collected"`, applies cash/reputation/unlock rewards, triggers autosave on story missions.
- **Querying**:
  - `GetMissionState(sIslandID, sMissionID)` / `GetMissionUnlocked(sIslandID, sMissionID)` / `GetMissionCompleted(sIslandID, sMissionID)`
  - `GetMissionTitle(sIslandID, sMissionID)` / `GetMissionCashPenalty(sIslandID, sMissionID)` / `GetMissionVisibleInUI(sIslandID, sMissionID)`
  - `GetActiveTemplateMissionsOnCurrentIsland()` → array of active contract template names.
  - `HasSpaceToAcceptNewStoryMission()` → boolean.
  - `GetActiveStoryMissionDivisionOnCurrentIsland()` → division string or `nil`.
  - `GetReputationLockedStoryMissionsOnCurrentIsland(sDivision)` → table of locked story missions & thresholds.
  - `IsContractMissionActive(sIslandID, sTemplateName)` → boolean.
  - To enumerate all mission/contract IDs (including `"offered"` contracts) on the current island, inspect `tEnv:RequireManager("Managers.MissionManager").tMissions[sIslandID]` and check `iMissionManager:GetMissionState(sIslandID, sMissionID)` + `GameDatabase.GetMissionData(sIslandID, sMissionID)`.

### 4.3 Sabotage Detection & Prevention (`Interfaces.ISabotageManager`)
Three sabotage calamity modules exist (`managers.sabotagemanager.lua.bin` line 51):
- `"AllGatesOpen"` (`Calamities.AllGatesOpen`)
- `"DinosaurPoisoning"` (`Calamities.DinosaurPoisoning`)
- `"PowerFailure"` (`Calamities.PowerFailure`)

Verified `Interfaces.ISabotageManager` methods:
- `HasActiveSabotages()` → boolean (`#self.tSabotages > 0`).
- `GetActiveSabotageCount()` → integer.
- `IsSabotageObjectTypeActive(sType)` → boolean; pass `"AllGatesOpen"`, `"DinosaurPoisoning"`, or `"PowerFailure"`.
- `GetSabotageTimeLeftIfKnown(nSabotageIndex)` → seconds remaining or `nil`.
- `IsSabotagePossible(sDivision)` → boolean; checks if division neglect meets the island's `nNeglectThreshold` AND at least one calamity has weight > 0 (pass `"Entertainment"`, `"Science"`, or `"Security"` — internally lowercases first 3 chars).
- `SetSabotageEnabled(bEnabled)` / `ForceSabotage(sType, sDivision)` (debug/sandbox controls).

**Verified Sabotage Trigger Formula (`_PickSabotageDivisionAndType` / `_PickSabotageType`)**:
- `nMaxRep = math.max(tRep.ent, tRep.sci, tRep.sec)`
- `nNeglect(div) = nMaxRep - tRep[div]`
- A division can trigger sabotage whenever `nNeglect(div) >= nNeglectThreshold` (per-island config from `GameDatabase.GetSabotageDataForIsland(sIslandID)`).
- **AI Prevention Strategy**: Poll `iSabotageManager:IsSabotagePossible("Entertainment"|"Science"|"Security")` and `tIslandTable:GetIslandReputation()`. Whenever any division approaches or triggers `IsSabotagePossible == true`, prioritize `RequestDivisionContract(sLowestDivision)` to rebalance reputation.
- **AI Response Strategy**: There is no API to "cancel" an active sabotage directly; instead, detect via `IsSabotageObjectTypeActive(...)` and dispatch the appropriate park response (reboot power stations / close gates / cure poisoned dinosaurs with Ranger teams).

### 4.4 Island Unlocks & Island Switching (`Interfaces.ICareerProgressManager` + `Interfaces.IIslandSwitchManager`)
**Querying islands & unlock status:**
- `tCareer:GetIslandIDs()` → table of all island IDs in the current career (e.g., `"Matanceros"`, `"Muerta"`, `"Tacano"`, `"Pena"`, `"Sorna"`, `"Sandbox"`).
- `tCareer:GetIslandUnlocked(sIslandID)` → boolean.
- `iCareerProgressManager:CountAllIslands()` / `CountUnlockedIslands()` → integer counts.
- `iCareerProgressManager:GetIslandRatingRequiredForIsland(sIslandID)` → required star rating to unlock.
- `iCareerProgressManager:UnlockIsland(sIslandID)` → unlocks an island (normally triggered automatically when star rating threshold is reached).

**Switching islands (`Interfaces.IIslandSwitchManager`):**
- `IsSwitchingIsland()` → boolean (`self.sTargetIsland ~= nil`).
- `SwitchIsland(sIslandID)` → sets `ui.switchingIsland = true`, pauses `"World"` time (`api.time.Pause("World")`), resets intro flag, and calls `iCareerSave:SwitchIsland(sIslandID, fnCallback)` (auto-retries once after 0.5s if `"SaveBusy"`).

---

## 5. Key Blockers & AI Integration Notes

1. **Assert-Heavy Mutators**: `ExpeditionManager:StartExpedition`, `FossilExtractionManager:StartFossilExtraction`, `ResearchManager:BeginResearch`, and `IslandSwitchManager:SwitchIsland` all execute `api.debug.Assert(...)` on invalid preconditions before returning. The Lua bridge **must** pre-validate cash, locks, team slots, and active state before invoking them.
2. **UI-Only Soft-Lock Protection on Fossil Sales**: `FossilInventoryManager:SellFossil` does not guard against selling the last remaining DNA fossil needed to reach 100% genome. The AI must compute whether a fossil is junk (`bIsJunk`) or redundant before calling `SellFossil`.
3. **No Direct Contract Enumeration Method on `IMissionManager`**: `Interfaces.IMissionManager` exposes `GetActiveTemplateMissionsOnCurrentIsland()` (active contracts only), not a list of `"offered"` contracts. To inspect offered contracts and story missions, the Lua bridge must read `tEnv:RequireManager("Managers.MissionManager").tMissions[sIslandID]` (or listen to `MsgType_*` / UI DataStore contexts).
4. **Island Switch Tears Down the World Environment**: Calling `IIslandSwitchManager:SwitchIsland(sIslandID)` saves the current island and reloads the entire world. The AI bridge must treat `SwitchIsland` as a full session transition and re-acquire `tEnvironment`, `tWorldAPIs`, and manager interfaces after the new island's `Init` completes.
5. **No Direct Sabotage Cancellation**: Active sabotages cannot be aborted via `ISabotageManager` (only detected via `IsSabotageObjectTypeActive`); mitigation requires operational responses (Ranger repairs/healing, gate closing) plus proactive reputation balancing.

### Contract notification flow in JWE 1.12.4
Content0 managers.notificationmanager.lua.bin, _GetNotificationPopUpHUDData reads tPoppedUpNotificationSets[1].tNotificationData[1]. The native _IsFullScreenBlockingNotification checks UI.Controllers.NotificationsGUI.CONTRACT and PICK_CONTRACT among other types. Shell_DisableFullScreenNotifications toggles bDebugDisableFullScreenNotifications. The HUD builder uses that flag to return nonblocking display data before the World pause. Scope it to a contract notification and restore the previous flag immediately. This does not choose a division or accept a mission.
