-----------------------------------------------------------------------
--  @file   Managers/JurassicAICommands.lua
--  @brief  Modular command handlers & map/catalog probes split out from
--          JurassicAIBridge.lua to keep each Lua chunk under Cobra/ACSE limits.
-----------------------------------------------------------------------
local global   = _G
local api      = global.api
local pairs    = global.pairs
local ipairs   = global.ipairs
local type     = global.type
local tostring = global.tostring
local tonumber = global.tonumber
local pcall    = global.pcall
local string   = global.string
local math     = global.math

local JurassicAICommands = module(...)

local SCHEMA_VERSION         = "0.2.0"
local MAX_MAP_CHUNK_BYTES    = 2700
local MAX_CATALOG_LINE_BYTES = 2900

local function _SafeCall(fn, ...)
    local ok, res = pcall(fn, ...)
    if ok then return res, nil end
    return nil, tostring(res)
end

local function _FinalizeArray(t)
    if type(t) == "table" and #t == 0 then
        t.__jai_empty_array = true
    end
    return t
end

local function _Vec3ToTable(v)
    if not v then return nil end
    local ok, x, y, z = pcall(function()
        return (v.GetX and v:GetX()) or v.x,
               (v.GetY and v:GetY()) or v.y,
               (v.GetZ and v:GetZ()) or v.z
    end)
    if ok and tonumber(x) and tonumber(y) and tonumber(z) then
        return { x = tonumber(x), y = tonumber(y), z = tonumber(z) }
    end
    return nil
end


-----------------------------------------------------------------------
-- [JAI_MAP] On-Demand Buildable Grid Sampler (< 3KB per chunk line)
-----------------------------------------------------------------------
JurassicAICommands.ProbeBuildableMap = function(self, nStepM)
    local apis = self:_EnsureWorldAPIs()
    local Vector3 = self._Vector3
    if not apis or not apis.park or not apis.worldgrid or not Vector3 then
        return "unsupported", "NO_MAP_APIS", "park, worldgrid, or Vector3 unavailable"
    end

    local step = math.max(8, math.min(100, math.floor(tonumber(nStepM) or 20)))
    local vOrigin = _SafeCall(function() return apis.park:GetParkOrigin() end)
    local vSize   = _SafeCall(function() return Vector3:new(apis.park:GetParkSize()) end)
    local tOrigin = _Vec3ToTable(vOrigin)
    local tSize   = _Vec3ToTable(vSize)
    if not tOrigin or not tSize or tSize.x <= 0 or tSize.z <= 0 then
        return "error", "INVALID_PARK_BOUNDS", "Could not read park origin/size"
    end

    local cols = math.max(1, math.floor(tSize.x / step))
    local rows = math.max(1, math.floor(tSize.z / step))
    local minX = tOrigin.x - (tSize.x * 0.5)
    local minZ = tOrigin.z - (tSize.z * 0.5)

    local parkAPI   = apis.park
    local gridAPI   = apis.worldgrid
    local blockType = gridAPI.ObstructionGridType_LargeDino

    local allRows = {}
    for r = 0, rows - 1 do
        local z = minZ + (r + 0.5) * step
        local chars = {}
        for c = 0, cols - 1 do
            local x = minX + (c + 0.5) * step
            local vPos = Vector3:new(x, 0, z)
            local bInside = _SafeCall(function() return parkAPI:TestParkBoundary(vPos) end) == true
            local bNonPlayable = _SafeCall(function() return gridAPI:IsCellInNonPlayableArea(vPos) end) == true
            if (not bInside) or bNonPlayable then
                chars[c + 1] = "X"
            else
                local bBlocked = false
                if blockType ~= nil then
                    bBlocked = _SafeCall(function() return gridAPI:IsCellBlocked(vPos, blockType) end) == true
                end
                local bReserved = _SafeCall(function() return gridAPI:IsCellReserved(vPos) end) == true
                chars[c + 1] = (bBlocked or bReserved) and "#" or "."
            end
        end
        allRows[r + 1] = global.table.concat(chars)
    end

    -- Pack rows into chunks strictly under MAX_MAP_CHUNK_BYTES (< 3KB per Trace line)
    local chunks = {}
    local curRows = {}
    local curRowStart = 0
    local curBytes = 320 -- header overhead estimate
    for idx = 1, #allRows do
        local rowStr = allRows[idx]
        local addBytes = #rowStr + 3 -- quotes + comma
        if #curRows > 0 and (curBytes + addBytes) > MAX_MAP_CHUNK_BYTES then
            chunks[#chunks + 1] = { row_start = curRowStart, row_data = curRows }
            curRows = {}
            curRowStart = idx - 1
            curBytes = 320
        end
        curRows[#curRows + 1] = rowStr
        curBytes = curBytes + addBytes
    end
    if #curRows > 0 then
        chunks[#chunks + 1] = { row_start = curRowStart, row_data = curRows }
    end

    self._nMapSeq = self._nMapSeq + 1
    local sMapId    = "m-" .. tostring(self._nMapSeq)
    local sIslandId = self:_GetIslandID()
    local nTotal    = #chunks

    for i, ch in ipairs(chunks) do
        local tChunk = {
            schema_version = SCHEMA_VERSION,
            map_id         = sMapId,
            island_id      = sIslandId,
            origin         = tOrigin,
            size           = tSize,
            step_m         = step,
            cols           = cols,
            rows           = rows,
            chunk_index    = i - 1,
            total_chunks   = nTotal,
            row_start      = ch.row_start,
            row_data       = _FinalizeArray(ch.row_data),
        }
        api.debug.Trace("[JAI_MAP] " .. self._EncodeJson(tChunk))
    end

    return "ok", nil, "Streamed buildable map " .. sMapId .. " (" .. tostring(cols) .. "x" .. tostring(rows) .. ", " .. tostring(nTotal) .. " chunks)"
end

JurassicAICommands.QueryDbRows = function(self, sDB, sStmt, param, nCols)
    if not api or not api.database or not api.database.GetPreparedStatementInstance then
        return {}
    end
    local rows = {}
    pcall(function()
        local ps = api.database.GetPreparedStatementInstance(sDB, sStmt)
        if not ps then return end
        if param ~= nil and api.database.BindParameter then
            api.database.BindParameter(ps, 1, param)
        end
        if api.database.BindComplete then
            api.database.BindComplete(ps)
        end
        api.database.Step(ps)
        for _ = 1, 500 do
            if not api.database.IsReadyForResult(ps) then
                break
            end
            local row = {}
            for c = 1, (nCols or 1) do
                row[c] = api.database.GetResultColumn(ps, c)
            end
            rows[#rows + 1] = row
            api.database.Step(ps)
        end
    end)
    return rows
end

JurassicAICommands.ProbeCatalog = function(self)
    local apis = self:_EnsureWorldAPIs()
    local bldgSet    = {}
    local elemSet    = {}
    local scenerySet = {}
    local bldgMenus  = {}
    local pathMenus  = {}

    -- Seed from placed buildings & network instances
    if apis and apis.building and apis.building.GetRealBuildings then
        local tBldgs = _SafeCall(function() return apis.building:GetRealBuildings() end)
        if type(tBldgs) == "table" then
            for _, entId in ipairs(tBldgs) do
                local sBldg = _SafeCall(function() return apis.building:GetBuilding(entId) end)
                if type(sBldg) == "string" and #sBldg > 0 then
                    bldgSet[sBldg] = true
                    local rows = JurassicAICommands.QueryDbRows(self, "Buildings", "GetBuildingBrushMenu", sBldg, 1)
                    for _, r in ipairs(rows) do
                        if type(r[1]) == "string" and #r[1] > 0 then
                            bldgMenus[r[1]] = true
                        end
                    end
                end
            end
        end
    end

    if apis and apis.civileng then
        if apis.civileng.GetConnections and apis.civileng.GetConnectionNetworkElementWidth then
            local tConns = _SafeCall(function() return apis.civileng:GetConnections() end)
            if type(tConns) == "table" then
                for _, conn in ipairs(tConns) do
                    local ok, _, sElem = pcall(function()
                        return apis.civileng:GetConnectionNetworkElementWidth(conn)
                    end)
                    if ok and type(sElem) == "string" and #sElem > 0 then
                        elemSet[sElem] = true
                    end
                end
            end
        end
        if apis.civileng.GetJunctions and apis.civileng.GetJunctionNetworkElementWidth then
            local tJuncs = _SafeCall(function() return apis.civileng:GetJunctions() end)
            if type(tJuncs) == "table" then
                for _, junc in ipairs(tJuncs) do
                    local ok, _, sElem = pcall(function()
                        return apis.civileng:GetJunctionNetworkElementWidth(junc)
                    end)
                    if ok and type(sElem) == "string" and #sElem > 0 then
                        elemSet[sElem] = true
                    end
                end
            end
        end
    end

    for sElem, _ in pairs(elemSet) do
        local rows = JurassicAICommands.QueryDbRows(self, "Paths", "GetIdentBrushMenuBuildData", sElem, 4)
        for _, r in ipairs(rows) do
            if type(r[1]) == "string" and #r[1] > 0 then
                pathMenus[r[1]] = true
            end
        end
    end

    -- Query Buildings/GetBrushMenuBuildings & Paths/GetElementsForBrushMenu
    for _, sMenu in ipairs({"Operations", "Enclosures", "Guests", "Power", "Attractions", "Fossil", "Scenery"}) do
        bldgMenus[sMenu] = true
    end
    for _, sMenu in ipairs({"Path", "Fence", "Wall", "Power", "Monorail", "Gyro", "Tour"}) do
        pathMenus[sMenu] = true
    end

    for sMenu, _ in pairs(bldgMenus) do
        local rows = JurassicAICommands.QueryDbRows(self, "Buildings", "GetBrushMenuBuildings", sMenu, 3)
        for _, r in ipairs(rows) do
            if type(r[1]) == "string" and #r[1] > 0 then
                bldgSet[r[1]] = true
            end
        end
    end

    for sMenu, _ in pairs(pathMenus) do
        local rows = JurassicAICommands.QueryDbRows(self, "Paths", "GetElementsForBrushMenu", sMenu, 3)
        for _, r in ipairs(rows) do
            if type(r[1]) == "string" and #r[1] > 0 then
                elemSet[r[1]] = true
            end
        end
    end

    -- Identify hero scenery buildings via Buildings/GetBuildingIsScenery
    for sBldg, _ in pairs(bldgSet) do
        local rows = JurassicAICommands.QueryDbRows(self, "Buildings", "GetBuildingIsScenery", sBldg, 1)
        if rows[1] and tonumber(rows[1][1]) == 1 then
            scenerySet[sBldg] = true
        end
    end

    -- Safely touch GetAllTechsIncludingUIData & GetIslandTable if available
    local tCareer = self:_GetCurrentCareer()
    if self._iResearchData and self._iResearchData.GetAllTechsIncludingUIData and tCareer then
        _SafeCall(function()
            local sMode = self._GameDatabase and self._GameDatabase.GetGameModeForCareerID
                and self._GameDatabase.GetGameModeForCareerID(tCareer:GetCareerType())
            local bJP = tCareer.IsJPEra and tCareer:IsJPEra() == true
            return self._iResearchData:GetAllTechsIncludingUIData(sMode, bJP, tCareer)
        end)
    end
    local sIslandID = self:_GetIslandID()
    if self._GameDatabase and self._GameDatabase.GetIslandTable and sIslandID then
        _SafeCall(function() return self._GameDatabase.GetIslandTable(sIslandID) end)
    end

    local function _SortedKeys(set)
        local arr = {}
        for k, _ in pairs(set) do
            arr[#arr + 1] = tostring(k)
        end
        global.table.sort(arr)
        return arr
    end

    local allB = _SortedKeys(bldgSet)
    local allE = _SortedKeys(elemSet)
    local allS = _SortedKeys(scenerySet)

    local sPrefix = "[JAI_CATALOG] "
    local nOverhead = #sPrefix + #self._EncodeJson({
        schema_version = SCHEMA_VERSION,
        chunk_index    = 99,
        total_chunks   = 99,
        buildings      = _FinalizeArray({}),
        elements       = _FinalizeArray({}),
        scenery        = _FinalizeArray({}),
    })

    local chunks = {}
    local curB, curE, curS = {}, {}, {}
    local curBytes = nOverhead

    local function _FlushCat(nAdd)
        if (#curB + #curE + #curS) > 0 and (curBytes + nAdd) >= MAX_CATALOG_LINE_BYTES then
            chunks[#chunks + 1] = { b = curB, e = curE, s = curS }
            curB, curE, curS = {}, {}, {}
            curBytes = nOverhead
        end
    end

    for _, v in ipairs(allB) do
        local nAdd = #self._EscapeJsonString(v) + 1
        _FlushCat(nAdd)
        curB[#curB + 1] = v
        curBytes = curBytes + nAdd
    end
    for _, v in ipairs(allE) do
        local nAdd = #self._EscapeJsonString(v) + 1
        _FlushCat(nAdd)
        curE[#curE + 1] = v
        curBytes = curBytes + nAdd
    end
    for _, v in ipairs(allS) do
        local nAdd = #self._EscapeJsonString(v) + 1
        _FlushCat(nAdd)
        curS[#curS + 1] = v
        curBytes = curBytes + nAdd
    end
    if (#curB + #curE + #curS) > 0 or #chunks == 0 then
        chunks[#chunks + 1] = { b = curB, e = curE, s = curS }
    end

    local nTotal = #chunks
    for i, ch in ipairs(chunks) do
        local tChunk = {
            schema_version = SCHEMA_VERSION,
            chunk_index    = i - 1,
            total_chunks   = nTotal,
            buildings      = _FinalizeArray(ch.b),
            elements       = _FinalizeArray(ch.e),
            scenery        = _FinalizeArray(ch.s),
        }
        api.debug.Trace(sPrefix .. self._EncodeJson(tChunk))
    end

    return "ok", nil, string.format("Streamed catalog (%d buildings, %d elements, %d scenery, %d chunks)",
        #allB, #allE, #allS, nTotal)
end


-----------------------------------------------------------------------
-- Command Execution Sub-Handlers (split to keep locals/constants compact)
-----------------------------------------------------------------------
local function _ExecParkAndHatchery(self, sType, params, apis)
    -- 1. Shelters Open / Close All
    if sType == "shelter_open_all" or sType == "shelter_close_all" then
        if not apis.building or not apis.building.SetAllVisitorSheltersPlayerOpened then
            return "unsupported", "NO_SHELTER_API", "building:SetAllVisitorSheltersPlayerOpened unavailable"
        end
        local bOpen = (sType == "shelter_open_all")
        local _, err = _SafeCall(function()
            apis.building:SetAllVisitorSheltersPlayerOpened(bOpen)
        end)
        if err then return "error", "SHELTER_CALL_FAILED", err end
        return "ok", nil, bOpen and "Opened all visitor shelters" or "Closed all visitor shelters"
    end

    -- 2. ACU Tranquilize Dinosaur
    if sType == "acu_tranquilize" then
        local nTarget = tonumber(params.target_id)
        if not nTarget then return "rejected", "INVALID_TARGET", "Missing numeric target_id" end
        if not apis.VehicleAIDirector or not apis.VehicleTaskQueue then
            return "unsupported", "NO_VEHICLE_API", "VehicleAIDirector or VehicleTaskQueue unavailable"
        end
        local bAlready = _SafeCall(function()
            return apis.VehicleAIDirector:IsAnyHelicopterTranquillisingDinosaur(nTarget)
        end)
        if bAlready then
            return "ok", nil, "ACU already assigned to tranquilize " .. tostring(nTarget)
        end
        local nHeli = _SafeCall(function() return apis.VehicleAIDirector:FindAvailableACUHelicopter() end)
        if not nHeli then
            return "rejected", "NO_ACU_AVAILABLE", "No available ACU helicopter"
        end
        local _, err = _SafeCall(function()
            apis.VehicleTaskQueue:AppendTask(nHeli, "TranquilliseDinosaur", { targetEntityID = nTarget })
        end)
        if err then return "error", "TASK_APPEND_FAILED", err end
        return "ok", nil, "Assigned ACU " .. tostring(nHeli) .. " -> TranquilliseDinosaur(" .. tostring(nTarget) .. ")"
    end

    -- 3. Ranger Medicate / Repair / Resupply Feeder
    if sType == "ranger_medicate" or sType == "ranger_repair" or sType == "ranger_resupply_feeder" then
        local nTarget = tonumber(params.target_id)
        if not nTarget then return "rejected", "INVALID_TARGET", "Missing numeric target_id" end
        if not apis.VehicleAIDirector or not apis.VehicleTaskQueue then
            return "unsupported", "NO_VEHICLE_API", "VehicleAIDirector or VehicleTaskQueue unavailable"
        end
        local nCar = _SafeCall(function() return apis.VehicleAIDirector:FindAvailableRangerCar() end)
        if not nCar then
            return "rejected", "NO_RANGER_AVAILABLE", "No available Ranger car"
        end
        local sTaskType, tTaskParams
        if sType == "ranger_medicate" then
            sTaskType   = "MedicateDinosaur"
            tTaskParams = { targetEntityID = nTarget }
        elseif sType == "ranger_repair" then
            sTaskType   = "RepairFoundation"
            tTaskParams = { targetEntityID = nTarget }
        else
            sTaskType   = "ResupplyFeeder"
            tTaskParams = { feederEntityID = nTarget }
        end
        local _, err = _SafeCall(function()
            apis.VehicleTaskQueue:AppendTask(nCar, sTaskType, tTaskParams)
        end)
        if err then return "error", "TASK_APPEND_FAILED", err end
        return "ok", nil, "Assigned Ranger " .. tostring(nCar) .. " -> " .. sTaskType .. "(" .. tostring(nTarget) .. ")"
    end

    -- 4. Hatchery Incubate / Release
    if sType == "hatchery_incubate" then
        local sGenome = tostring(params.genome_id or params.species_id or "")
        if #sGenome == 0 then return "rejected", "MISSING_GENOME", "Missing genome_id / species_id" end
        if not apis.Hatchery then
            return "unsupported", "NO_HATCHERY_API", "tWorldAPIs.Hatchery unavailable"
        end
        local nHatchery = tonumber(params.hatchery_id) or _SafeCall(function()
            return apis.Hatchery:GetFirstHatcheryWithAvailableSpace()
        end)
        if not nHatchery then
            return "rejected", "NO_HATCHERY_SPACE", "No hatchery with available incubation slot"
        end
        local nSlot = tonumber(params.slot_index)
        if not nSlot then
            local nCap = _SafeCall(function() return apis.Hatchery:GetCapacity(nHatchery) end) or 2
            for i = 1, nCap do
                local existing = _SafeCall(function()
                    return apis.Hatchery:GetHatchlingIDInSlotIndex(nHatchery, i)
                end)
                if existing == nil then
                    nSlot = i
                    break
                end
            end
        end
        if not nSlot then
            return "rejected", "NO_HATCHERY_SPACE", "No free slot index in hatchery " .. tostring(nHatchery)
        end
        local _, err = _SafeCall(function()
            apis.Hatchery:AddHatchlingByGenome(nHatchery, sGenome, nSlot)
        end)
        if err then return "error", "INCUBATE_FAILED", err end
        return "ok", nil, "Started incubating " .. sGenome .. " at hatchery " .. tostring(nHatchery) .. " slot " .. tostring(nSlot)
    end

    if sType == "hatchery_release" then
        if not apis.Hatchery then
            return "unsupported", "NO_HATCHERY_API", "tWorldAPIs.Hatchery unavailable"
        end
        local nHatchery = tonumber(params.hatchery_id)
        if not nHatchery then
            return "rejected", "MISSING_HATCHERY_ID", "Missing numeric hatchery_id"
        end
        local _, err = _SafeCall(function()
            apis.Hatchery:ReleaseAllHatchlings(nHatchery)
        end)
        if err then return "error", "RELEASE_FAILED", err end
        return "ok", nil, "Triggered ReleaseAllHatchlings at hatchery " .. tostring(nHatchery)
    end

    -- 5. Phase 5+: Async Builder commands are dispatched via JurassicAIBuilder in _PollCommands
    if sType == "build_place" or sType == "gate_place" or sType == "fence_place"
        or sType == "network_place" or sType == "demolish" or sType == "terrain_brush" then
        return "unsupported", "NO_BUILDER_MODULE", "Managers.JurassicAIBuilder unavailable for async command: " .. sType
    end

    return nil
end

local function _ExecCampaignFossilsAndGenetics(self, sType, params, apis)
    -- 6. Phase 4: Expedition Start (Assert-safe pre-validation)
    if sType == "expedition_start" then
        local sSiteID = tostring(params.site_id or "")
        if #sSiteID == 0 then
            return "rejected", "INVALID_SITE_ID", "Missing site_id"
        end
        if not self._iExpeditionManager or not self._iDigSiteManager or not apis.money then
            return "unsupported", "NO_EXPEDITION_API", "ExpeditionManager, DigSiteManager, or money API unavailable"
        end
        local tDigSite = _SafeCall(function()
            return self._iDigSiteManager:GetDigSiteData(sSiteID, true)
        end)
        if type(tDigSite) ~= "table" then
            return "rejected", "SITE_NOT_FOUND", "Dig site not found: " .. sSiteID
        end
        if tDigSite.bLocked then
            return "rejected", "SITE_LOCKED", "Dig site is locked: " .. sSiteID
        end
        if (tonumber(tDigSite.nTotalUnlockedFossilsRemaining) or 0) <= 0 then
            return "rejected", "SITE_DEPLETED", "Dig site has no unlocked fossils remaining: " .. sSiteID
        end
        local tCareer = self:_GetCurrentCareer()
        if tCareer and tCareer.AccessActiveExpeditions then
            local tActive = _SafeCall(function() return tCareer:AccessActiveExpeditions() end)
            if type(tActive) == "table" then
                for _, exp in pairs(tActive) do
                    if type(exp) == "table" and exp.sSiteID == sSiteID then
                        return "rejected", "EXPEDITION_ALREADY_ACTIVE", "Expedition already active at " .. sSiteID
                    end
                end
            end
        end
        local okTeams, nAvail = pcall(function()
            return self._iExpeditionManager:GetExpeditionTeamAvailability()
        end)
        local nRequired = tonumber(tDigSite.nStaffRequired) or 1
        if (not okTeams) or (tonumber(nAvail) or 0) < nRequired then
            return "rejected", "NO_EXPEDITION_TEAM", "Insufficient expedition teams available"
        end
        local nCost = tonumber(tDigSite.nExpeditionCost) or 0
        local bCanAfford = _SafeCall(function() return apis.money:CanModifyCash(-nCost) end) == true
        if not bCanAfford then
            return "rejected", "INSUFFICIENT_FUNDS", "Insufficient cash for expedition (cost=" .. tostring(nCost) .. ")"
        end
        local _, err = _SafeCall(function()
            self._iExpeditionManager:StartExpedition(sSiteID)
        end)
        if err then return "error", "EXPEDITION_START_FAILED", err end
        return "ok", nil, "Started expedition to " .. sSiteID
    end

    -- 7. Phase 4: Fossil Extract (Assert-safe pre-validation)
    if sType == "fossil_extract" then
        local nItemID = tonumber(params.item_id)
        if not nItemID then
            return "rejected", "INVALID_ITEM_ID", "Missing numeric item_id"
        end
        if not self._iFossilExtractionManager or not self._iFossilInventoryManager or not apis.money then
            return "unsupported", "NO_FOSSIL_API", "FossilExtractionManager or FossilInventoryManager unavailable"
        end
        local tItem = _SafeCall(function()
            return self._iFossilInventoryManager:GetFossil(nItemID)
        end)
        if type(tItem) ~= "table" then
            return "rejected", "FOSSIL_NOT_FOUND", "Fossil item not found: " .. tostring(nItemID)
        end
        -- CRITICAL: Pass false for bAssertIfCant to avoid C++ assert
        local bCanExtract = _SafeCall(function()
            return self._iFossilExtractionManager:CanExtractFossil(nItemID, false)
        end) == true
        if not bCanExtract then
            return "rejected", "CANNOT_EXTRACT_FOSSIL", "CanExtractFossil returned false for item " .. tostring(nItemID)
        end
        if self._iExpeditionData and self._iExpeditionData.GetExtractionCostForFossil and tItem.nQuality ~= nil then
            local nCost = tonumber(_SafeCall(function()
                return self._iExpeditionData:GetExtractionCostForFossil(tItem.nQuality)
            end)) or 0
            local nCash = tonumber(_SafeCall(function() return apis.money:GetCash() end)) or 0
            if nCash < nCost then
                return "rejected", "INSUFFICIENT_FUNDS", "Insufficient cash for fossil extraction (cost=" .. tostring(nCost) .. ")"
            end
        end
        local _, err = _SafeCall(function()
            self._iFossilExtractionManager:StartFossilExtraction(nItemID)
        end)
        if err then return "error", "FOSSIL_EXTRACT_FAILED", err end
        return "ok", nil, "Started fossil extraction for item " .. tostring(nItemID)
    end

    -- 8. Phase 4: Fossil Sell Junk (STRICT: never sells DNA fossils!)
    if sType == "fossil_sell_junk" then
        if not self._iFossilInventoryManager or not self._iExpeditionData then
            return "unsupported", "NO_FOSSIL_API", "FossilInventoryManager or ExpeditionData unavailable"
        end
        if params.item_id ~= nil then
            local nItemID = tonumber(params.item_id)
            if not nItemID then
                return "rejected", "INVALID_ITEM_ID", "Invalid numeric item_id"
            end
            local tItem = _SafeCall(function()
                return self._iFossilInventoryManager:GetFossil(nItemID)
            end)
            if type(tItem) ~= "table" then
                return "rejected", "FOSSIL_NOT_FOUND", "Fossil item not found: " .. tostring(nItemID)
            end
            if not self:_IsVerifiedJunkFossil(tItem) then
                return "rejected", "NOT_JUNK_FOSSIL", "Refusing to sell non-junk/DNA fossil item " .. tostring(nItemID)
            end
            local _, err = _SafeCall(function()
                self._iFossilInventoryManager:SellFossil(nItemID)
            end)
            if err then return "error", "FOSSIL_SELL_FAILED", err end
            return "ok", nil, "Sold junk fossil item " .. tostring(nItemID)
        else
            local tCareer = self:_GetCurrentCareer()
            if not tCareer or not tCareer.AccessFossilInventory then
                return "unsupported", "NO_CAREER_INVENTORY", "Career fossil inventory unavailable"
            end
            local tInv = _SafeCall(function() return tCareer:AccessFossilInventory() end)
            if type(tInv) ~= "table" or type(tInv.tItems) ~= "table" then
                return "ok", nil, "Sold 0 junk fossils (inventory empty)"
            end
            local toSell = {}
            for nItemID, tItem in pairs(tInv.tItems) do
                if self:_IsVerifiedJunkFossil(tItem) then
                    toSell[#toSell + 1] = nItemID
                end
            end
            local nSold = 0
            for _, nItemID in ipairs(toSell) do
                local _, err = _SafeCall(function()
                    self._iFossilInventoryManager:SellFossil(nItemID)
                end)
                if not err then
                    nSold = nSold + 1
                end
            end
            return "ok", nil, "Sold " .. tostring(nSold) .. " junk fossil(s)"
        end
    end

    -- 8B. Phase 7: Fossil Sell Redundant (only when genome already >= GetGenomeMaxPercentage)
    if sType == "fossil_sell_redundant" then
        if not self._iFossilInventoryManager or not self._iExpeditionData or not apis.dinosaurs then
            return "unsupported", "NO_FOSSIL_API", "FossilInventoryManager, ExpeditionData, or dinosaurs API unavailable"
        end
        local tCareer = self:_GetCurrentCareer()
        if not tCareer then
            return "error", "NO_CAREER", "Career table unavailable"
        end
        if params.item_id ~= nil then
            local nItemID = tonumber(params.item_id)
            if not nItemID then
                return "rejected", "INVALID_ITEM_ID", "Invalid numeric item_id"
            end
            local tItem = _SafeCall(function()
                return self._iFossilInventoryManager:GetFossil(nItemID)
            end)
            if type(tItem) ~= "table" then
                return "rejected", "FOSSIL_NOT_FOUND", "Fossil item not found: " .. tostring(nItemID)
            end
            if not self:_IsRedundantDNAFossil(tItem, tCareer, apis) then
                return "rejected", "NOT_REDUNDANT_FOSSIL", "Refusing to sell fossil whose genome is not at max %: " .. tostring(nItemID)
            end
            local _, err = _SafeCall(function()
                self._iFossilInventoryManager:SellFossil(nItemID)
            end)
            if err then return "error", "FOSSIL_SELL_FAILED", err end
            return "ok", nil, "Sold redundant DNA fossil item " .. tostring(nItemID)
        else
            if not tCareer.AccessFossilInventory then
                return "unsupported", "NO_CAREER_INVENTORY", "Career fossil inventory unavailable"
            end
            local tInv = _SafeCall(function() return tCareer:AccessFossilInventory() end)
            if type(tInv) ~= "table" or type(tInv.tItems) ~= "table" then
                return "ok", nil, "Sold 0 redundant fossils (inventory empty)"
            end
            local toSell = {}
            for nItemID, tItem in pairs(tInv.tItems) do
                if self:_IsRedundantDNAFossil(tItem, tCareer, apis) then
                    toSell[#toSell + 1] = nItemID
                end
            end
            local nSold = 0
            for _, nItemID in ipairs(toSell) do
                local _, err = _SafeCall(function()
                    self._iFossilInventoryManager:SellFossil(nItemID)
                end)
                if not err then
                    nSold = nSold + 1
                end
            end
            return "ok", nil, "Sold " .. tostring(nSold) .. " redundant DNA fossil(s)"
        end
    end

    -- 8C. Phase 7: Genome Modify (Cosmetics & Rating/Lifespan Traits)
    if sType == "genome_modify" then
        local sGenome = tostring(params.genome_id or params.species_id or "")
        if #sGenome == 0 then
            return "rejected", "MISSING_GENOME", "Missing genome_id / species_id"
        end
        if self._EnsureGeneticsInterfaces then
            self:_EnsureGeneticsInterfaces()
        end
        if not self._iGeneticEngineeringManager or not self._iGeneLibraryManager then
            return "unsupported", "NO_GENETICS_API", "GeneticEngineeringManager or GeneLibraryManager unavailable"
        end
        local gem = self._iGeneticEngineeringManager
        local glm = self._iGeneLibraryManager

        local okCan, bCanModify, sReason = pcall(function()
            return gem:CanModifyGenome(sGenome)
        end)
        if (not okCan) or bCanModify ~= true then
            return "rejected", "CANNOT_MODIFY_GENOME", tostring(sReason or "CanModifyGenome returned false")
        end

        local tUnlocked = gem.GetAllUnlockedGapTypesForGenome and _SafeCall(function()
            return gem:GetAllUnlockedGapTypesForGenome(sGenome)
        end)
        local unlockedTypeSet = {}
        if type(tUnlocked) == "table" then
            for _, v in pairs(tUnlocked) do
                if v ~= nil then unlockedTypeSet[v] = true end
            end
        end

        local gaps = {}
        for nGapIndex = 1, 19 do
            local nGapTypeID = gem.GetGapTypeIDForGenomeGap and _SafeCall(function()
                return gem:GetGapTypeIDForGenomeGap(sGenome, nGapIndex)
            end)
            if nGapTypeID ~= nil then
                local bIsUnlocked = (tUnlocked == nil)
                    or (type(tUnlocked) == "table" and (tUnlocked[nGapIndex] ~= nil or unlockedTypeSet[nGapTypeID]))
                if bIsUnlocked then
                    gaps[#gaps + 1] = { idx = nGapIndex, type_id = nGapTypeID }
                end
            end
        end
        if #gaps == 0 and type(tUnlocked) == "table" then
            for k, v in pairs(tUnlocked) do
                if type(k) == "number" and v ~= nil then
                    gaps[#gaps + 1] = { idx = k, type_id = v }
                end
            end
            global.table.sort(gaps, function(a, b) return a.idx < b.idx end)
        end

        local bApplyCosmetic = (params.apply_cosmetic ~= false)
        local bApplyRating   = (params.apply_rating_genes ~= false)
        local nSeed          = math.max(0, math.floor(tonumber(params.seed) or 1))
        local nApplied       = 0

        for _, g in ipairs(gaps) do
            local nGapIndex  = g.idx
            local nGapTypeID = g.type_id
            local bCosmetic  = glm.IsGapTypeCosmetic and _SafeCall(function()
                return glm:IsGapTypeCosmetic(nGapTypeID)
            end) == true

            if bCosmetic and bApplyCosmetic and glm.GetCosmeticsForGapType and gem.SetCosmeticForGenomeGap then
                local tCosmetics = _SafeCall(function()
                    return glm:GetCosmeticsForGapType(nGapTypeID, sGenome)
                end)
                if type(tCosmetics) == "table" then
                    local unlockedCos = {}
                    for _, cEntry in pairs(tCosmetics) do
                        local cid = (type(cEntry) == "table") and (cEntry.nCosmeticID or cEntry.id) or cEntry
                        local sGene = (type(cEntry) == "table") and (cEntry.sGeneID or cEntry.geneID) or nil
                        if cid ~= nil then
                            local bUnl = true
                            if glm.GetCosmeticUnlocked then
                                bUnl = _SafeCall(function() return glm:GetCosmeticUnlocked(cid) end) == true
                            end
                            if bUnl then
                                if not sGene and glm.GetCosmeticInfo then
                                    local tInfo = _SafeCall(function() return glm:GetCosmeticInfo(cid) end)
                                    if type(tInfo) == "table" then
                                        sGene = tInfo.sGeneID or tInfo.geneID
                                    end
                                end
                                unlockedCos[#unlockedCos + 1] = { id = cid, gene = sGene }
                            end
                        end
                    end
                    if #unlockedCos > 0 then
                        local chosen = nil
                        if params.cosmetic_id ~= nil then
                            for _, item in ipairs(unlockedCos) do
                                if tostring(item.id) == tostring(params.cosmetic_id) then
                                    chosen = item
                                    break
                                end
                            end
                        end
                        if not chosen then
                            local pickIdx = ((nSeed + nGapIndex - 1) % #unlockedCos) + 1
                            chosen = unlockedCos[pickIdx]
                        end
                        local _, setErr = _SafeCall(function()
                            gem:SetCosmeticForGenomeGap(sGenome, nGapIndex, chosen.id, chosen.gene)
                        end)
                        if not setErr then
                            nApplied = nApplied + 1
                        end
                    end
                end
            elseif (not bCosmetic) and bApplyRating and glm.GetGeneTypesForGapType and gem.SetGeneTypeForGenomeGap then
                local tGeneTypes = _SafeCall(function()
                    return glm:GetGeneTypesForGapType(nGapTypeID)
                end)
                if type(tGeneTypes) == "table" then
                    local bestGeneType = nil
                    local bestScore    = -1e9
                    for _, nGeneTypeID in pairs(tGeneTypes) do
                        if nGeneTypeID ~= nil then
                            local bMatchExplicit = (params.gene_type_id == nil)
                                or (tostring(nGeneTypeID) == tostring(params.gene_type_id))
                            if bMatchExplicit then
                                local nGeneID = glm.GetHighestPriorityGeneOfType and _SafeCall(function()
                                    return glm:GetHighestPriorityGeneOfType(nGeneTypeID)
                                end)
                                local bUnl = true
                                if glm.GetGeneUnlocked then
                                    bUnl = (nGeneID ~= nil) and (_SafeCall(function()
                                        return glm:GetGeneUnlocked(nGeneID)
                                    end) == true)
                                end
                                if bUnl then
                                    local score = 1.0
                                    if nGeneID ~= nil and glm.GetGeneTraits then
                                        local tTraits = _SafeCall(function() return glm:GetGeneTraits(nGeneID) end)
                                        if type(tTraits) == "table" then
                                            local pBonus = tonumber(tTraits.prestigeBonus or tTraits.rating or 0) or 0
                                            local lBonus = tonumber(tTraits.lifespan or tTraits.lifespanDelta or 0) or 0
                                            local vDelta = tonumber(tTraits.viability or 0) or 0
                                            score = pBonus + (lBonus * 0.5) + vDelta
                                        end
                                    end
                                    if score > bestScore then
                                        bestScore    = score
                                        bestGeneType = nGeneTypeID
                                    end
                                end
                            end
                        end
                    end
                    if bestGeneType ~= nil then
                        local prevGeneType = gem.GetGeneTypeForGenomeGap and _SafeCall(function()
                            return gem:GetGeneTypeForGenomeGap(sGenome, nGapIndex)
                        end)
                        local _, setErr = _SafeCall(function()
                            gem:SetGeneTypeForGenomeGap(sGenome, nGapIndex, bestGeneType)
                        end)
                        if not setErr then
                            local bRevert = false
                            if gem.CalculateTraitModificationsForGenome then
                                local tMods = _SafeCall(function()
                                    return gem:CalculateTraitModificationsForGenome(sGenome, false)
                                end)
                                local v = type(tMods) == "table" and tonumber(tMods.viability) or nil
                                if v ~= nil and ((v >= -1.0 and v < -0.35) or (v < -35.0)) then
                                    bRevert = true
                                end
                            end
                            if bRevert and prevGeneType ~= nil then
                                _SafeCall(function()
                                    gem:SetGeneTypeForGenomeGap(sGenome, nGapIndex, prevGeneType)
                                end)
                            else
                                nApplied = nApplied + 1
                            end
                        end
                    end
                end
            end
        end

        return "ok", nil, string.format("Modified genome %s (%d gap(s) applied)", sGenome, nApplied)
    end
    return nil
end

local function _ExecResearchTransportAndMissions(self, sType, params, apis)
    -- 9. Phase 4: Research Start (Assert-safe pre-validation)
    if sType == "research_start" then
        local nTechID = tonumber(params.tech_id)
        if not nTechID then
            return "rejected", "INVALID_TECH_ID", "Missing numeric tech_id"
        end
        if not self._iResearchManager or not self._iResearchData or not apis.money then
            return "unsupported", "NO_RESEARCH_API", "ResearchManager, ResearchData, or money API unavailable"
        end
        local okAny, bCanAny, sAnyErr = pcall(function()
            return self._iResearchManager:CanBeginAnyResearch()
        end)
        if (not okAny) or (bCanAny ~= true) then
            return "rejected", "CANNOT_BEGIN_RESEARCH", tostring(sAnyErr or "Research unavailable")
        end
        local okTeams, nAvail = pcall(function()
            return self._iResearchManager:GetResearchTeamAvailability()
        end)
        if (not okTeams) or (tonumber(nAvail) or 0) <= 0 then
            return "rejected", "NO_RESEARCH_TEAM", "No free research team slots"
        end
        local tCareer = self:_GetCurrentCareer()
        if not tCareer then
            return "error", "NO_CAREER", "Career table unavailable"
        end
        if _SafeCall(function() return tCareer:GetResearchCompleted(nTechID) end) == true then
            return "rejected", "ALREADY_RESEARCHED", "Tech already completed: " .. tostring(nTechID)
        end
        if _SafeCall(function() return self._iResearchManager:IsTechBeingResearched(nTechID) end) == true then
            return "rejected", "ALREADY_RESEARCHING", "Tech already in progress: " .. tostring(nTechID)
        end
        local bValid = _SafeCall(function() return self._iResearchManager:IsValidTech(nTechID) end) == true
        local bCould = _SafeCall(function() return self._iResearchManager:CouldResearchTech(nTechID) end) == true
        if (not bValid) or (not bCould) then
            return "rejected", "TECH_LOCKED_OR_INVALID", "Tech locked or invalid: " .. tostring(nTechID)
        end
        local sGameMode = self._GameDatabase and self._GameDatabase.GetGameModeForCareerID and _SafeCall(function()
            return self._GameDatabase.GetGameModeForCareerID(tCareer:GetCareerType())
        end)
        local bIsJPEra = _SafeCall(function() return tCareer:IsJPEra() end) == true
        local tTechData = _SafeCall(function()
            return self._iResearchData:GetTech(nTechID, sGameMode, bIsJPEra, tCareer)
        end)
        if type(tTechData) == "table" and tonumber(tTechData.nCost) then
            local bCanAfford = _SafeCall(function()
                return apis.money:CanModifyCash(-tonumber(tTechData.nCost))
            end) == true
            if not bCanAfford then
                return "rejected", "INSUFFICIENT_FUNDS", "Insufficient cash for research tech " .. tostring(nTechID)
            end
        end
        local canStart, reason = self:_CanStartResearch(nTechID)
        if not canStart then
            return "rejected", "TECH_NOT_AVAILABLE", tostring(reason or "Eligibility not confirmed")
        end
        local _, err = _SafeCall(function()
            return self._iResearchManager:BeginResearch(nTechID)
        end)
        if err then return "error", "RESEARCH_START_FAILED", err end
        local active = _SafeCall(function() return self._iResearchManager:IsTechBeingResearched(nTechID) end)
        local done = _SafeCall(function() return tCareer:GetResearchCompleted(nTechID) end)
        if active ~= true and done ~= true then
            return "error", "RESEARCH_NOT_CONFIRMED", "No active or completed research for tech " .. tostring(nTechID)
        end
        return "ok", nil, "Started research for tech " .. tostring(nTechID)
    end

    -- 10. Phase 4: Dinosaur Carcass Removal
    if sType == "dino_remove_carcass" then
        local nTarget = tonumber(params.target_id)
        if not nTarget then
            return "rejected", "INVALID_TARGET", "Missing numeric target_id"
        end
        if not apis.dinosaurs or not apis.VehicleAIDirector then
            return "unsupported", "NO_TRANSPORT_API", "dinosaurs or VehicleAIDirector unavailable"
        end
        local tDead = _SafeCall(function() return apis.dinosaurs:GetDeadDinosaurs(false) end)
        local bIsDeadTarget = false
        if type(tDead) == "table" then
            for _, deadID in ipairs(tDead) do
                if tonumber(deadID) == nTarget then
                    bIsDeadTarget = true
                    break
                end
            end
        end
        if not bIsDeadTarget then
            return "rejected", "NOT_DEAD_DINO", "Entity is not in dead dinosaurs list: " .. tostring(nTarget)
        end
        if _SafeCall(function() return apis.VehicleAIDirector:IsTransportRequestSubmitted(nTarget) end) == true then
            return "ok", nil, "Carcass removal already submitted for " .. tostring(nTarget)
        end
        local _, err = _SafeCall(function()
            apis.VehicleAIDirector:SubmitDinosaurTransportRequest(nTarget, nil, nil, nil, nil, nil)
        end)
        if err then return "error", "CARCASS_REMOVE_FAILED", err end
        return "ok", nil, "Submitted carcass removal transport for " .. tostring(nTarget)
    end

    -- 11. Phase 4: Dinosaur Transport (relocate sedated dinosaur to Vector3)
    if sType == "dino_transport" then
        local nTarget = tonumber(params.target_id)
        if not nTarget then
            return "rejected", "INVALID_TARGET", "Missing numeric target_id"
        end
        local dest = params.destination
        if type(dest) ~= "table" or tonumber(dest.x) == nil or tonumber(dest.z) == nil then
            return "rejected", "INVALID_DESTINATION", "Missing destination {x, y, z}"
        end
        if not apis.dinosaurs or not apis.VehicleAIDirector or not self._Vector3 then
            return "unsupported", "NO_TRANSPORT_API", "dinosaurs, VehicleAIDirector, or Vector3 unavailable"
        end
        local bConscious = _SafeCall(function() return apis.dinosaurs:IsConscious(nTarget) end)
        if bConscious == true then
            return "rejected", "DINO_STILL_CONSCIOUS", "Dinosaur must be tranquillized before transport: " .. tostring(nTarget)
        end
        if _SafeCall(function() return apis.VehicleAIDirector:IsTransportRequestSubmitted(nTarget) end) == true then
            return "ok", nil, "Transport already submitted for " .. tostring(nTarget)
        end
        local x = tonumber(dest.x)
        local z = tonumber(dest.z)
        local y = tonumber(dest.y)
        if y == nil and apis.gameterrain then
            y = tonumber(_SafeCall(function()
                return apis.gameterrain:GetTerrainHeight(self._Vector3:new(x, 0, z))
            end)) or 0
        end
        local vDest = self._Vector3:new(x, y or 0, z)
        local _, err = _SafeCall(function()
            apis.VehicleAIDirector:SubmitDinosaurTransportRequest(nTarget, nil, vDest, nil, nil, nil)
        end)
        if err then return "error", "TRANSPORT_FAILED", err end
        return "ok", nil, "Submitted transport for " .. tostring(nTarget) .. " -> (" .. tostring(x) .. "," .. tostring(y or 0) .. "," .. tostring(z) .. ")"
    end

    -- 11B. Phase 7: Dinosaur Sell (sedated live dino transport off-island)
    if sType == "dino_sell" then
        local nTarget = tonumber(params.target_id)
        if not nTarget then
            return "rejected", "INVALID_TARGET", "Missing numeric target_id"
        end
        if not apis.dinosaurs or not apis.VehicleAIDirector then
            return "unsupported", "NO_TRANSPORT_API", "dinosaurs or VehicleAIDirector unavailable"
        end
        if apis.dinosaurs.IsDead and _SafeCall(function() return apis.dinosaurs:IsDead(nTarget) end) == true then
            return "rejected", "DINO_IS_DEAD", "Cannot sell dead dinosaur; use dino_remove_carcass: " .. tostring(nTarget)
        end
        local bConscious = _SafeCall(function() return apis.dinosaurs:IsConscious(nTarget) end)
        if bConscious == true then
            return "rejected", "DINO_STILL_CONSCIOUS", "Dinosaur must be tranquillized before selling: " .. tostring(nTarget)
        end
        if _SafeCall(function() return apis.VehicleAIDirector:IsTransportRequestSubmitted(nTarget) end) == true then
            return "ok", nil, "Sell transport already submitted for " .. tostring(nTarget), tostring(nTarget)
        end
        local nEffectiveAge = apis.dinosaurs.GetEffectiveAge and _SafeCall(function()
            return apis.dinosaurs:GetEffectiveAge(nTarget)
        end)
        local _, err = _SafeCall(function()
            apis.VehicleAIDirector:SubmitDinosaurTransportRequest(nTarget, nil, nil, nil, nEffectiveAge, nil)
        end)
        if err then return "error", "DINO_SELL_FAILED", err end
        return "ok", nil, "Submitted sell transport for dinosaur " .. tostring(nTarget), tostring(nTarget)
    end

    -- 12. Phase 4: Probe Buildable Map (streams [JAI_MAP] chunks)
    if sType == "probe_buildable_map" then
        return JurassicAICommands.ProbeBuildableMap(self, params.step_m)
    end

    -- 12B. Phase 7: Probe Catalog (streams [JAI_CATALOG] chunks)
    if sType == "probe_catalog" then
        return JurassicAICommands.ProbeCatalog(self)
    end

    -- 13. Phase 6: Request Division Contract ("ent" | "sci" | "sec")
    if sType == "contract_request" then
        local sDivision = string.lower(tostring(params.division or ""))
        if sDivision ~= "ent" and sDivision ~= "sci" and sDivision ~= "sec" then
            return "rejected", "INVALID_DIVISION", "division must be 'ent', 'sci', or 'sec'"
        end
        if not self._iMissionManager or not self._iMissionManager.RequestDivisionContract then
            return "unsupported", "NO_MISSION_API", "Interfaces.IMissionManager unavailable"
        end
        if self._iParkSystemsDisableManager and self._iParkSystemsDisableManager.IsContractsDisabled then
            local bDisabled = _SafeCall(function()
                return self._iParkSystemsDisableManager:IsContractsDisabled()
            end) == true
            if bDisabled then
                return "rejected", "CONTRACTS_DISABLED", "Contracts are disabled on this island/mode"
            end
        end
        local _, err = _SafeCall(function()
            self._iMissionManager:RequestDivisionContract(sDivision)
        end)
        if err then return "error", "CONTRACT_REQUEST_FAILED", err end
        return "ok", nil, "Requested division contract for " .. sDivision
    end

    -- 14. Phase 6: Accept Offered Contract / Mission
    if sType == "contract_accept" then
        local sMissionID = tostring(params.mission_id or "")
        if #sMissionID == 0 then
            return "rejected", "INVALID_MISSION_ID", "Missing mission_id"
        end
        if not self._iMissionManager or not self._iMissionManager.AcceptMission then
            return "unsupported", "NO_MISSION_API", "Interfaces.IMissionManager unavailable"
        end
        local sIslandID = self:_GetIslandID()
        if not sIslandID then
            return "error", "NO_ISLAND_ID", "Could not determine current island ID"
        end
        local sState = _SafeCall(function()
            return self._iMissionManager:GetMissionState(sIslandID, sMissionID)
        end)
        if sState ~= "offered" then
            return "rejected", "MISSION_NOT_OFFERED", "Mission " .. sMissionID .. " is not offered (state=" .. tostring(sState) .. ")"
        end
        local okA, bSuccess, sErr = pcall(function()
            return self._iMissionManager:AcceptMission(sIslandID, sMissionID, false)
        end)
        if not okA then return "error", "CONTRACT_ACCEPT_FAILED", tostring(bSuccess) end
        if bSuccess == false then
            return "rejected", "CONTRACT_ACCEPT_REJECTED", tostring(sErr or "AcceptMission returned false")
        end
        return "ok", nil, "Accepted contract/mission " .. sMissionID
    end

    -- 15. Phase 6: Collect Completed Contract / Mission Reward
    if sType == "contract_collect" then
        local sMissionID = tostring(params.mission_id or "")
        if #sMissionID == 0 then
            return "rejected", "INVALID_MISSION_ID", "Missing mission_id"
        end
        if not self._iMissionManager or not self._iMissionManager.CollectMissionReward then
            return "unsupported", "NO_MISSION_API", "Interfaces.IMissionManager unavailable"
        end
        local sIslandID = self:_GetIslandID()
        if not sIslandID then
            return "error", "NO_ISLAND_ID", "Could not determine current island ID"
        end
        local sState = _SafeCall(function()
            return self._iMissionManager:GetMissionState(sIslandID, sMissionID)
        end)
        if sState ~= "complete" then
            return "rejected", "MISSION_NOT_COMPLETE", "Mission " .. sMissionID .. " is not complete (state=" .. tostring(sState) .. ")"
        end
        local okC, bSuccess, sErr = pcall(function()
            return self._iMissionManager:CollectMissionReward(sIslandID, sMissionID)
        end)
        if not okC then return "error", "CONTRACT_COLLECT_FAILED", tostring(bSuccess) end
        if bSuccess == false then
            return "rejected", "CONTRACT_COLLECT_REJECTED", tostring(sErr or "CollectMissionReward returned false")
        end
        return "ok", nil, "Collected reward for contract/mission " .. sMissionID
    end

    -- 15B. Phase 7: Decline Offered Contract / Mission
    if sType == "contract_decline" then
        local sMissionID = tostring(params.mission_id or "")
        if #sMissionID == 0 then
            return "rejected", "INVALID_MISSION_ID", "Missing mission_id"
        end
        if not self._iMissionManager or not self._iMissionManager.DeclineMission then
            return "unsupported", "NO_MISSION_API", "Interfaces.IMissionManager:DeclineMission unavailable"
        end
        local sIslandID = self:_GetIslandID()
        if not sIslandID then
            return "error", "NO_ISLAND_ID", "Could not determine current island ID"
        end
        local sState = _SafeCall(function()
            return self._iMissionManager:GetMissionState(sIslandID, sMissionID)
        end)
        if sState ~= "offered" then
            return "rejected", "MISSION_NOT_OFFERED", "Mission " .. sMissionID .. " is not offered (state=" .. tostring(sState) .. ")"
        end
        local okD, bSuccess, sErr = pcall(function()
            return self._iMissionManager:DeclineMission(sIslandID, sMissionID)
        end)
        if not okD then return "error", "CONTRACT_DECLINE_FAILED", tostring(bSuccess) end
        if bSuccess == false then
            return "rejected", "CONTRACT_DECLINE_REJECTED", tostring(sErr or "DeclineMission returned false")
        end
        return "ok", nil, "Declined contract/mission " .. sMissionID
    end

    -- 15C. Phase 7: Cancel Active / Complete Contract / Mission
    if sType == "contract_cancel" then
        local sMissionID = tostring(params.mission_id or "")
        if #sMissionID == 0 then
            return "rejected", "INVALID_MISSION_ID", "Missing mission_id"
        end
        if not self._iMissionManager or not self._iMissionManager.CancelMission then
            return "unsupported", "NO_MISSION_API", "Interfaces.IMissionManager:CancelMission unavailable"
        end
        local sIslandID = self:_GetIslandID()
        if not sIslandID then
            return "error", "NO_ISLAND_ID", "Could not determine current island ID"
        end
        local sState = _SafeCall(function()
            return self._iMissionManager:GetMissionState(sIslandID, sMissionID)
        end)
        if sState ~= "active" and sState ~= "complete" then
            return "rejected", "MISSION_NOT_ACTIVE", "Mission " .. sMissionID .. " is not active/complete (state=" .. tostring(sState) .. ")"
        end
        local okC, bSuccess, sErr = pcall(function()
            return self._iMissionManager:CancelMission(sIslandID, sMissionID)
        end)
        if not okC then return "error", "CONTRACT_CANCEL_FAILED", tostring(bSuccess) end
        if bSuccess == false then
            return "rejected", "CONTRACT_CANCEL_REJECTED", tostring(sErr or "CancelMission returned false")
        end
        return "ok", nil, "Cancelled contract/mission " .. sMissionID
    end

    -- 16. Phase 6: Switch Island (Assert-safe pre-validation)
    if sType == "island_switch" then
        local sTargetIsland = tostring(params.island_id or "")
        if #sTargetIsland == 0 then
            return "rejected", "INVALID_ISLAND_ID", "Missing island_id"
        end
        if not self._iIslandSwitchManager or not self._iIslandSwitchManager.SwitchIsland then
            return "unsupported", "NO_ISLAND_SWITCH_API", "Interfaces.IIslandSwitchManager unavailable"
        end
        local bSwitching = _SafeCall(function()
            return self._iIslandSwitchManager:IsSwitchingIsland()
        end) == true
        if bSwitching then
            return "rejected", "ALREADY_SWITCHING_ISLAND", "Island switch already in progress"
        end
        local sCurrentIsland = self:_GetIslandID()
        if sTargetIsland == sCurrentIsland then
            return "rejected", "ALREADY_ON_ISLAND", "Already on island " .. sTargetIsland
        end
        local tCareer = self:_GetCurrentCareer()
        if not tCareer or not tCareer.GetIslandUnlocked then
            return "error", "NO_CAREER", "Career table unavailable"
        end
        local bUnlocked = _SafeCall(function()
            return tCareer:GetIslandUnlocked(sTargetIsland)
        end) == true
        if not bUnlocked then
            return "rejected", "ISLAND_LOCKED", "Island is not unlocked: " .. sTargetIsland
        end
        local _, err = _SafeCall(function()
            self._iIslandSwitchManager:SwitchIsland(sTargetIsland)
        end)
        if err then return "error", "ISLAND_SWITCH_FAILED", err end
        return "ok", nil, "Initiated island switch to " .. sTargetIsland
    end

    return nil
end

JurassicAICommands.ExecuteCommand = function(self, cmd)
    local sType  = tostring(cmd.type or "")
    local params = (type(cmd.params) == "table") and cmd.params or {}
    local apis   = self:_EnsureWorldAPIs()

    if sType == "ping" then
        return "ok", nil, "pong from JWE1 (" .. tostring(self:_GetIslandID()) .. ")"
    end

    if not apis then
        return "error", "NO_WORLD_APIS", "tWorldAPIs not initialized"
    end

    local s, e, m, eid, pos = _ExecParkAndHatchery(self, sType, params, apis)
    if s ~= nil then return s, e, m, eid, pos end

    s, e, m, eid, pos = _ExecCampaignFossilsAndGenetics(self, sType, params, apis)
    if s ~= nil then return s, e, m, eid, pos end

    s, e, m, eid, pos = _ExecResearchTransportAndMissions(self, sType, params, apis)
    if s ~= nil then return s, e, m, eid, pos end

    return "unsupported", "UNKNOWN_COMMAND", "Unsupported command type: " .. sType
end
