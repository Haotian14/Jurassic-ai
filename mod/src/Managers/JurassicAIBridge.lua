-----------------------------------------------------------------------
--  @file   Managers/JurassicAIBridge.lua
--  @brief  Jurassic-ai Phase 4 in-game bridge (Protocol v0.2.0 Eye + Hand).
--
--  Outbound (Mod -> Python via api.debug.Trace):
--    - [JAI_FAST]  <json> (1.0s): park (with income_per_min), weather, sabotage, paginated dinosaurs
--    - [JAI_DELTA] <json> (2.0s): paginated buildings, broken_fences (incl. power junctions), network_nodes
--    - [JAI_MACRO] <json> (5.0s): ratings, guests, power, reputation, campaign (dig sites, genomes, techs, vaccines)
--    - [JAI_MAP]   <json> (on-demand, <3KB/line): chunked buildable grid mask
--    - [JAI_CATALOG] <json> (on-demand, <3KB/line): chunked buildings/elements/scenery catalog
--    - [JURASSIC_AI_ACK] <json> (immediate): command batch execution results (incl. entity_id, actual_pos)
--
--  Inbound (Python -> Mod):
--    - Polls runtime/command.json every 0.2s via api.debug.ReadStringFromFile()
--
--  All Cobra / JWE1 1.12.4 APIs verified from unpacked Content0/Main.ovl:
--    - tWorldAPIs.money: GetCash(), CanModifyCash()
--    - tWorldAPIs.dinosaurs: GetDinosaurs(), GetDeadDinosaurs(false), GetSpeciesID(),
--        GetSatisfactionLevels(), IsDead(), IsDiseased(), GetDiseaseTypeString(),
--        GetRealAge(), GetAllBehaviourTags(), IsConscious()
--    - tWorldAPIs.building: GetRealBuildings(), GetBuilding(id),
--        SetAllVisitorSheltersPlayerOpened(bool),
--        GetAllVisitorSheltersPlayerOpenedOrClosed(),
--        IsBuildingFeeder(id), GetBuildingFeederReserves(id)
--    - tWorldAPIs.civileng: IsFoundationReal(id), IsFoundationDamaged(id),
--        IsFoundationPowered(id), IsFoundationUnderRepair(id),
--        IsFoundationOperational(id), IsSurging(id),
--        GetConnections(), GetNetworkEntity("Wall"|"Power"),
--        GetConnectionNetworkElementWidth(conn), GetConnectionBezierPositionXZ(conn, t),
--        Utility_Electricity, GetTotalActualUtilityProduction(u),
--        GetTotalDesiredUtilityProduction(u), GetPowerSurgeCount()
--    - tWorldAPIs.park: GetMostRecentGuestEconomyTick(), GetGuestCapacity(),
--        GetIslandID(), GetParkOrigin(), GetParkSize(), TestParkBoundary(vPos)
--    - tWorldAPIs.worldgrid: IsCellInNonPlayableArea(vPos),
--        IsCellBlocked(vPos, ObstructionGridType_LargeDino), IsCellReserved(vPos)
--    - tWorldAPIs.gameterrain: GetTerrainHeight(vPos)
--    - tWorldAPIs.Hatchery: FindHatcheryForBuildingEntityID(id),
--        GetNumberOfHatchlingsReadyToRelease(id),
--        GetFirstHatcheryWithAvailableSpace(), AddHatchlingByGenome(id, sGenome),
--        ReleaseAllHatchlings(id)
--    - tWorldAPIs.VehicleAIDirector: FindAvailableACUHelicopter(),
--        FindAvailableRangerCar(), IsAnyHelicopterTranquillisingDinosaur(id),
--        IsTransportRequestSubmitted(id), SubmitDinosaurTransportRequest(...)
--    - tWorldAPIs.VehicleTaskQueue: AppendTask(vehicleID, sTaskType, tParams)
--    - Interfaces.IStormManager: GetActiveStormCount(), GetStormCount()
--    - Interfaces.ISabotageManager: HasActiveSabotages(), IsSabotageObjectTypeActive(sType)
--    - Interfaces.IDigSiteManager: GetDigSiteData(sSiteID, true)
--    - Interfaces.IExpeditionManager: GetExpeditionTeamAvailability(), StartExpedition(sSiteID)
--    - Interfaces.IExpeditionData: IsFossilJunk(sFossilID), GetGenomeIDForFossil(sFossilID),
--        GetExtractionCostForFossil(nQuality)
--    - Interfaces.IFossilInventoryManager: GetFossil(nItemID), SellFossil(nItemID)
--    - Interfaces.IFossilExtractionManager: GetCurrentAndMaxExtractions(),
--        CanExtractFossil(nItemID, false), StartFossilExtraction(nItemID)
--    - Interfaces.IResearchManager: CanBeginAnyResearch(), GetResearchTeamAvailability(),
--        IsValidTech(nTechID), IsTechBeingResearched(nTechID), CouldResearchTech(nTechID),
--        BeginResearch(nTechID)
--    - Interfaces.IResearchData (api.game.GetEnvironment()): GetTech(nTechID, sMode, bJPEra, tCareer)
--    - Database.GameDatabase: GetCurrentCareer(), GetGameModeForCareerID(), GetIslandTable()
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
local Mutators = require("Environment.ModuleMutators")

local JurassicAIBridge = module(..., Mutators.Manager())

local RUNTIME_DIR  = "C:\\Users\\Administrator\\Desktop\\Jurassic-ai\\runtime"
local COMMAND_PATH = RUNTIME_DIR .. "\\command.json"

local SCHEMA_VERSION         = "0.2.0"
local FAST_INTERVAL_SEC      = 1.0
local DELTA_INTERVAL_SEC     = 2.0
local MACRO_INTERVAL_SEC     = 5.0
local CMD_POLL_INTERVAL      = 0.2
local MAX_MAP_CHUNK_BYTES    = 2700
local MAX_TRACE_LINE_BYTES   = 3450
local MAX_CATALOG_LINE_BYTES = 2900
local MAX_NETWORK_NODES      = 120
local MAX_AVAILABLE_TECHS    = 25

-----------------------------------------------------------------------
-- Minimal RFC-8259 JSON Encoder
-----------------------------------------------------------------------
local function _EscapeJsonString(s)
    s = tostring(s)
    s = string.gsub(s, "\\", "\\\\")
    s = string.gsub(s, "\"", "\\\"")
    s = string.gsub(s, "\b", "\\b")
    s = string.gsub(s, "\f", "\\f")
    s = string.gsub(s, "\n", "\\n")
    s = string.gsub(s, "\r", "\\r")
    s = string.gsub(s, "\t", "\\t")
    return "\"" .. s .. "\""
end

local function _IsArray(t)
    local count = 0
    for k, _ in pairs(t) do
        if type(k) ~= "number" or k < 1 or math.floor(k) ~= k then
            return false
        end
        count = count + 1
    end
    return count > 0 and count == #t
end

local function _EncodeJson(val, depth)
    depth = depth or 0
    if depth > 12 then return "null" end
    local tv = type(val)
    if val == nil then
        return "null"
    elseif tv == "boolean" then
        return val and "true" or "false"
    elseif tv == "number" then
        if val ~= val or val == math.huge or val == -math.huge then
            return "null"
        end
        if math.floor(val) == val and math.abs(val) < 1e15 then
            return string.format("%d", val)
        end
        return string.format("%.6g", val)
    elseif tv == "string" then
        return _EscapeJsonString(val)
    elseif tv == "table" then
        if val.__is_empty_array then return "[]" end
        local parts = {}
        if _IsArray(val) then
            for i = 1, #val do
                parts[#parts + 1] = _EncodeJson(val[i], depth + 1)
            end
            return "[" .. global.table.concat(parts, ",") .. "]"
        else
            for k, v in pairs(val) do
                if type(k) == "string" and k ~= "__is_empty_array" then
                    parts[#parts + 1] = _EscapeJsonString(k) .. ":" .. _EncodeJson(v, depth + 1)
                end
            end
            return "{" .. global.table.concat(parts, ",") .. "}"
        end
    else
        return _EscapeJsonString(tostring(val))
    end
end

-----------------------------------------------------------------------
-- Minimal RFC-8259 JSON Decoder (for runtime/command.json)
-----------------------------------------------------------------------
local _DecodeValue

local function _SkipWS(s, pos)
    local _, e = string.find(s, "^[ \t\r\n]+", pos)
    return e and (e + 1) or pos
end

local function _DecodeString(s, pos)
    pos = pos + 1
    local out = {}
    local len = #s
    while pos <= len do
        local c = string.sub(s, pos, pos)
        if c == "\"" then
            return global.table.concat(out), pos + 1
        elseif c == "\\" then
            local nxt = string.sub(s, pos + 1, pos + 1)
            if nxt == "\"" or nxt == "\\" or nxt == "/" then
                out[#out + 1] = nxt
                pos = pos + 2
            elseif nxt == "n" then out[#out + 1] = "\n"; pos = pos + 2
            elseif nxt == "r" then out[#out + 1] = "\r"; pos = pos + 2
            elseif nxt == "t" then out[#out + 1] = "\t"; pos = pos + 2
            elseif nxt == "b" then out[#out + 1] = "\b"; pos = pos + 2
            elseif nxt == "f" then out[#out + 1] = "\f"; pos = pos + 2
            else
                out[#out + 1] = nxt
                pos = pos + 2
            end
        else
            out[#out + 1] = c
            pos = pos + 1
        end
    end
    return nil, pos
end

local function _DecodeNumber(s, pos)
    local _, e = string.find(s, "^%-?%d+%.?%d*[eE]?[%+%-]?%d*", pos)
    if not e then return nil, pos end
    return tonumber(string.sub(s, pos, e)), e + 1
end

local function _DecodeArray(s, pos)
    pos = _SkipWS(s, pos + 1)
    local arr = {}
    if string.sub(s, pos, pos) == "]" then
        return arr, pos + 1
    end
    while pos <= #s do
        local val
        val, pos = _DecodeValue(s, pos)
        arr[#arr + 1] = val
        pos = _SkipWS(s, pos)
        local c = string.sub(s, pos, pos)
        if c == "]" then
            return arr, pos + 1
        elseif c == "," then
            pos = _SkipWS(s, pos + 1)
        else
            return nil, pos
        end
    end
    return nil, pos
end

local function _DecodeObject(s, pos)
    pos = _SkipWS(s, pos + 1)
    local obj = {}
    if string.sub(s, pos, pos) == "}" then
        return obj, pos + 1
    end
    while pos <= #s do
        if string.sub(s, pos, pos) ~= "\"" then return nil, pos end
        local key, val
        key, pos = _DecodeString(s, pos)
        pos = _SkipWS(s, pos)
        if string.sub(s, pos, pos) ~= ":" then return nil, pos end
        pos = _SkipWS(s, pos + 1)
        val, pos = _DecodeValue(s, pos)
        if key ~= nil then
            obj[key] = val
        end
        pos = _SkipWS(s, pos)
        local c = string.sub(s, pos, pos)
        if c == "}" then
            return obj, pos + 1
        elseif c == "," then
            pos = _SkipWS(s, pos + 1)
        else
            return nil, pos
        end
    end
    return nil, pos
end

_DecodeValue = function(s, pos)
    pos = _SkipWS(s, pos)
    local c = string.sub(s, pos, pos)
    if c == "{" then
        return _DecodeObject(s, pos)
    elseif c == "[" then
        return _DecodeArray(s, pos)
    elseif c == "\"" then
        return _DecodeString(s, pos)
    elseif string.sub(s, pos, pos + 3) == "true" then
        return true, pos + 4
    elseif string.sub(s, pos, pos + 4) == "false" then
        return false, pos + 5
    elseif string.sub(s, pos, pos + 3) == "null" then
        return nil, pos + 4
    else
        return _DecodeNumber(s, pos)
    end
end

local function _DecodeJson(s)
    if type(s) ~= "string" or #s == 0 then return nil end
    local ok, val = pcall(function()
        local v, _ = _DecodeValue(s, 1)
        return v
    end)
    if ok then return val end
    return nil
end

local function _SafeCall(fn, ...)
    local ok, res = pcall(fn, ...)
    if ok then return res, nil end
    return nil, tostring(res)
end

local function _FinalizeArray(arr)
    if #arr == 0 then
        arr.__is_empty_array = true
    end
    return arr
end

local function _GetPerfMs()
    if api.time and api.time.GetPerformanceTimer and api.time.PerformanceTimeToMilliseconds then
        return math.floor(tonumber(_SafeCall(function()
            return api.time.PerformanceTimeToMilliseconds(api.time.GetPerformanceTimer())
        end)) or 0)
    end
    return 0
end

local function _TryRequire(sModule)
    local ok, mod = pcall(global.require, sModule)
    if ok then return mod end
    return nil
end

local function _Vec3ToTable(v)
    if not v then return nil end
    return _SafeCall(function()
        return {
            x = tonumber((v.GetX and v:GetX()) or v.x) or 0,
            y = tonumber((v.GetY and v:GetY()) or v.y) or 0,
            z = tonumber((v.GetZ and v:GetZ()) or v.z) or 0,
        }
    end)
end

local function _GetTickValue(tTick, sKey)
    if type(tTick) ~= "table" then return nil end
    if type(tTick.output) == "table" and tTick.output[sKey] ~= nil then
        return tonumber(tTick.output[sKey])
    end
    if type(tTick.intermediate) == "table" and tTick.intermediate[sKey] ~= nil then
        return tonumber(tTick.intermediate[sKey])
    end
    if type(tTick.input) == "table" and tTick.input[sKey] ~= nil then
        return tonumber(tTick.input[sKey])
    end
    return nil
end

-----------------------------------------------------------------------
-- Manager Lifecycle
-----------------------------------------------------------------------
JurassicAIBridge._AcquireInterfaces = function(self, _tEnvironment)
    if _tEnvironment and _tEnvironment.RequireInterface then
        self._iStormManager = _SafeCall(function()
            return _tEnvironment:RequireInterface("Interfaces.IStormManager")
        end)
        self._iSabotageManager = _SafeCall(function()
            return _tEnvironment:RequireInterface("Interfaces.ISabotageManager")
        end)
        self._iDigSiteManager = _SafeCall(function()
            return _tEnvironment:RequireInterface("Interfaces.IDigSiteManager")
        end)
        self._iExpeditionManager = _SafeCall(function()
            return _tEnvironment:RequireInterface("Interfaces.IExpeditionManager")
        end)
        self._iExpeditionData = _SafeCall(function()
            return _tEnvironment:RequireInterface("Interfaces.IExpeditionData")
        end)
        self._iFossilInventoryManager = _SafeCall(function()
            return _tEnvironment:RequireInterface("Interfaces.IFossilInventoryManager")
        end)
        self._iFossilExtractionManager = _SafeCall(function()
            return _tEnvironment:RequireInterface("Interfaces.IFossilExtractionManager")
        end)
        self._iResearchManager = _SafeCall(function()
            return _tEnvironment:RequireInterface("Interfaces.IResearchManager")
        end)
        self._iGeneticEngineeringManager = _SafeCall(function()
            return _tEnvironment:RequireInterface("Interfaces.IGeneticEngineeringManager")
        end)
        self._iGeneLibraryManager = _SafeCall(function()
            return _tEnvironment:RequireInterface("Interfaces.IGeneLibraryManager")
        end)
        self._iGenomeLibraryManager = _SafeCall(function()
            return _tEnvironment:RequireInterface("Interfaces.IGenomeLibraryManager")
        end)
        self._iMissionManager = _SafeCall(function()
            return _tEnvironment:RequireInterface("Interfaces.IMissionManager")
        end)
        self._iIslandSwitchManager = _SafeCall(function()
            return _tEnvironment:RequireInterface("Interfaces.IIslandSwitchManager")
        end)
        self._iParkSystemsDisableManager = _SafeCall(function()
            return _tEnvironment:RequireInterface("Interfaces.IParkSystemsDisableManager")
        end)
    end
    if _tEnvironment and _tEnvironment.RequireManager then
        self._mMissionManager = _SafeCall(function()
            return _tEnvironment:RequireManager("Managers.MissionManager")
        end)
    end
    self._iResearchData = _SafeCall(function()
        local gameEnv = api.game and api.game.GetEnvironment and api.game.GetEnvironment()
        if gameEnv and gameEnv.RequireInterface then
            return gameEnv:RequireInterface("Interfaces.IResearchData")
        end
        return nil
    end)
    self._GameDatabase  = _TryRequire("Database.GameDatabase")
    self._Vector3       = _TryRequire("Vector3")
    self._BuilderModule = _TryRequire("Managers.JurassicAIBuilder")
end

JurassicAIBridge.Init = function(self, _tProperties, _tEnvironment)
    api.debug.Trace("[JurassicAI] JurassicAIBridge:Init() (Protocol v" .. SCHEMA_VERSION .. ")")
    self._tEnvironment = _tEnvironment
    self:_AcquireInterfaces(_tEnvironment)

    self._nAccumFast     = 0.0
    self._nAccumDelta    = 0.0
    self._nAccumMacro    = 0.0
    self._nAccumCmd      = 0.0
    self._nGameTime      = 0.0
    self._nFastSeq       = 0
    self._nDeltaSeq      = 0
    self._nMacroSeq      = 0
    self._nMapSeq        = 0
    self._bActive        = false
    self._tWorldAPIs     = nil
    self._sLastBatchId   = nil
    self._sLastCmdRaw    = nil
    self._pendingBatches = {}
    self._builder        = (self._BuilderModule and self._BuilderModule.New) and self._BuilderModule.New() or nil
end

JurassicAIBridge.Activate = function(self)
    api.debug.Trace("[JurassicAI] JurassicAIBridge:Activate()")
    self._tWorldAPIs  = _SafeCall(api.world.GetWorldAPIs)
    self._bActive     = true
    self._nAccumFast  = FAST_INTERVAL_SEC
    self._nAccumDelta = DELTA_INTERVAL_SEC
    self._nAccumMacro = MACRO_INTERVAL_SEC
    self._nAccumCmd   = CMD_POLL_INTERVAL

    global.JurassicAI_ForceExport = function()
        self:_ExportFast()
        self:_ExportDelta()
        self:_ExportMacro()
    end

    pcall(function() self:_ExportFast() end)
    pcall(function() self:_ExportDelta() end)
    pcall(function() self:_ExportMacro() end)
end

JurassicAIBridge.Deactivate = function(self)
    api.debug.Trace("[JurassicAI] JurassicAIBridge:Deactivate()")
    self._bActive = false
    if self._builder and self._builder.Shutdown then
        pcall(function() self._builder:Shutdown(self._tWorldAPIs) end)
    end
    self._pendingBatches = {}
    global.JurassicAI_ForceExport = nil
end

JurassicAIBridge.Shutdown = function(self)
    api.debug.Trace("[JurassicAI] JurassicAIBridge:Shutdown()")
    self._bActive                  = false
    if self._builder and self._builder.Shutdown then
        pcall(function() self._builder:Shutdown(self._tWorldAPIs) end)
    end
    self._builder                  = nil
    self._BuilderModule            = nil
    self._pendingBatches           = {}
    self._tWorldAPIs               = nil
    self._iStormManager            = nil
    self._iSabotageManager         = nil
    self._iDigSiteManager          = nil
    self._iExpeditionManager       = nil
    self._iExpeditionData          = nil
    self._iFossilInventoryManager  = nil
    self._iFossilExtractionManager = nil
    self._iResearchManager         = nil
    self._iResearchData            = nil
    self._iGeneticEngineeringManager = nil
    self._iGeneLibraryManager      = nil
    self._iGenomeLibraryManager    = nil
    self._iMissionManager          = nil
    self._mMissionManager          = nil
    self._iIslandSwitchManager     = nil
    self._iParkSystemsDisableManager = nil
    global.JurassicAI_ForceExport  = nil
end

JurassicAIBridge.Advance = function(self, nDeltaTime)
    if not self._bActive then return end
    local dt = tonumber(nDeltaTime) or 0.0
    self._nGameTime   = self._nGameTime + dt
    self._nAccumFast  = self._nAccumFast + dt
    self._nAccumDelta = self._nAccumDelta + dt
    self._nAccumMacro = self._nAccumMacro + dt
    self._nAccumCmd   = self._nAccumCmd + dt

    if self._builder and self._builder:IsBusy() then
        local okB, errB = pcall(function()
            self._builder:Advance(dt, self:_EnsureWorldAPIs(), function(sBatchId, sCmdId, status, errCode, msg, entityId, actualPos)
                self:_OnBuilderJobComplete(sBatchId, sCmdId, status, errCode, msg, entityId, actualPos)
            end)
        end)
        if not okB then
            api.debug.Trace("[JurassicAI] Builder Advance error: " .. tostring(errB))
        end
    end

    if self._nAccumCmd >= CMD_POLL_INTERVAL then
        self._nAccumCmd = 0.0
        local ok, err = pcall(function() self:_PollCommands() end)
        if not ok then
            api.debug.Trace("[JurassicAI] PollCommands error: " .. tostring(err))
        end
    end

    if self._nAccumFast >= FAST_INTERVAL_SEC then
        self._nAccumFast = 0.0
        local ok, err = pcall(function() self:_ExportFast() end)
        if not ok then
            api.debug.Trace("[JurassicAI] ExportFast error: " .. tostring(err))
        end
    end

    if self._nAccumDelta >= DELTA_INTERVAL_SEC then
        self._nAccumDelta = 0.0
        local ok, err = pcall(function() self:_ExportDelta() end)
        if not ok then
            api.debug.Trace("[JurassicAI] ExportDelta error: " .. tostring(err))
        end
    end

    if self._nAccumMacro >= MACRO_INTERVAL_SEC then
        self._nAccumMacro = 0.0
        local ok, err = pcall(function() self:_ExportMacro() end)
        if not ok then
            api.debug.Trace("[JurassicAI] ExportMacro error: " .. tostring(err))
        end
    end
end

-----------------------------------------------------------------------
-- Shared Helpers (Eye)
-----------------------------------------------------------------------
JurassicAIBridge._EnsureWorldAPIs = function(self)
    if not self._tWorldAPIs then
        self._tWorldAPIs = _SafeCall(api.world.GetWorldAPIs)
    end
    return self._tWorldAPIs
end

JurassicAIBridge._GetCurrentCareer = function(self)
    if not self._GameDatabase then
        self._GameDatabase = _TryRequire("Database.GameDatabase")
    end
    if self._GameDatabase and self._GameDatabase.GetCurrentCareer then
        return _SafeCall(function() return self._GameDatabase.GetCurrentCareer() end)
    end
    return nil
end

JurassicAIBridge._GetIslandID = function(self)
    local apis = self:_EnsureWorldAPIs()
    if apis and apis.park and apis.park.GetIslandID then
        local sID = _SafeCall(function() return apis.park:GetIslandID() end)
        if sID then return sID end
    end
    return _SafeCall(api.world.GetCurrent)
end

JurassicAIBridge._ReadEntityPosition = function(self, nEntityID)
    return _SafeCall(function()
        if api.transform then
            if api.transform.HasTransform and api.transform.CalculateWorldPosition then
                if api.transform.HasTransform(nEntityID) then
                    local v = api.transform.CalculateWorldPosition(nEntityID)
                    if v then return _Vec3ToTable(v) end
                end
            end
            if api.transform.GetTransform then
                local t = api.transform.GetTransform(nEntityID)
                if t and t.GetPos then
                    local v = t:GetPos()
                    if v then return _Vec3ToTable(v) end
                end
            end
        end
        return nil
    end)
end

JurassicAIBridge._IsVerifiedJunkFossil = function(self, tItem)
    if type(tItem) ~= "table" or not tItem.sFossilID then return false end
    if not self._iExpeditionData then return false end
    local bIsJunk = _SafeCall(function()
        return self._iExpeditionData:IsFossilJunk(tItem.sFossilID)
    end)
    local sGenome = _SafeCall(function()
        return self._iExpeditionData:GetGenomeIDForFossil(tItem.sFossilID)
    end)
    return (bIsJunk == true) and (sGenome == nil)
end

JurassicAIBridge._GetGenomeDisplayPercent = function(self, sGenomeID, tCareer, apis)
    if type(sGenomeID) ~= "string" or #sGenomeID == 0 or not tCareer then
        return nil
    end
    local bExists = _SafeCall(function() return tCareer:GetGenomeExists(sGenomeID) end)
    if bExists ~= true then
        return nil
    end
    local nInternal = tonumber(_SafeCall(function() return tCareer:GetGenomePercentage(sGenomeID) end))
    if nInternal == nil then
        return nil
    end
    if apis and apis.dinosaurs and apis.dinosaurs.ConvertGenomePercentageFromInternalToDisplay then
        local nDisplay = tonumber(_SafeCall(function()
            return apis.dinosaurs:ConvertGenomePercentageFromInternalToDisplay(nInternal)
        end))
        if nDisplay ~= nil then
            return nDisplay
        end
    end
    return nInternal
end

JurassicAIBridge._IsRedundantDNAFossil = function(self, tItem, tCareer, apis)
    if type(tItem) ~= "table" or not tItem.sFossilID then return false end
    if self:_IsVerifiedJunkFossil(tItem) then return false end
    if not self._iExpeditionData or not self._iExpeditionData.GetGenomeIDForFossil then return false end
    if not apis or not apis.dinosaurs or not apis.dinosaurs.GetGenomeMaxPercentage then return false end
    local sGenome = _SafeCall(function()
        return self._iExpeditionData:GetGenomeIDForFossil(tItem.sFossilID)
    end)
    if type(sGenome) ~= "string" or #sGenome == 0 then
        return false
    end
    local nDisplay = self:_GetGenomeDisplayPercent(sGenome, tCareer, apis)
    local nMaxPct  = tonumber(_SafeCall(function() return apis.dinosaurs:GetGenomeMaxPercentage() end))
    if nDisplay == nil or nMaxPct == nil then
        return false
    end
    return nDisplay >= nMaxPct
end

-----------------------------------------------------------------------
-- [JAI_FAST] Readers (1.0s)
-----------------------------------------------------------------------
JurassicAIBridge._ReadDinosaurs = function(self)
    local result = {}
    local apis = self:_EnsureWorldAPIs()
    if not apis or not apis.dinosaurs then
        return _FinalizeArray(result)
    end
    local dinoAPI = apis.dinosaurs
    local tDinoIDs = _SafeCall(function() return dinoAPI:GetDinosaurs() end)
    if type(tDinoIDs) ~= "table" or #tDinoIDs == 0 then
        return _FinalizeArray(result)
    end

    for _, nEntityID in ipairs(tDinoIDs) do
        local sSpecies  = _SafeCall(function() return dinoAPI:GetSpeciesID(nEntityID) end) or "unknown"
        local sName     = _SafeCall(function()
            if api.entity and api.entity.GetEntityName then
                return api.entity.GetEntityName(nEntityID)
            end
            return nil
        end)
        local bDead     = _SafeCall(function() return dinoAPI:IsDead(nEntityID) end)
        local bDiseased = _SafeCall(function() return dinoAPI:IsDiseased(nEntityID) end)
        local sDisease  = bDiseased and _SafeCall(function() return dinoAPI:GetDiseaseTypeString(nEntityID) end) or nil
        local nAge      = _SafeCall(function() return dinoAPI:GetRealAge(nEntityID) end)

        local tSat = _SafeCall(function() return dinoAPI:GetSatisfactionLevels(nEntityID) end)
        local nHealth, nFood, nWater, nComfort = nil, nil, nil, nil
        if type(tSat) == "table" then
            nHealth = tonumber(tSat.Health or tSat.health)
            nFood   = tonumber(tSat.Hunger or tSat.hunger or tSat.Food)
            nWater  = tonumber(tSat.Thirst or tSat.thirst or tSat.Water)
            local nStress = tonumber(tSat.Stress or tSat.stress)
            if nStress ~= nil then
                nComfort = math.max(0.0, math.min(1.0, nStress))
            end
        end

        local bSedated, bPanicking, bEscaped = nil, nil, nil
        local tTags = _SafeCall(function() return dinoAPI:GetAllBehaviourTags(nEntityID) end)
        if type(tTags) == "table" then
            bSedated, bPanicking, bEscaped = false, false, false
            for k, v in pairs(tTags) do
                local sTag = string.lower(tostring(v or k))
                if string.find(sTag, "tranquil") then bSedated = true end
                if string.find(sTag, "panic") then bPanicking = true end
                if string.find(sTag, "terror") or string.find(sTag, "attackingfence") or string.find(sTag, "escape") then
                    bEscaped = true
                end
            end
        end

        result[#result + 1] = {
            id           = tostring(nEntityID),
            name         = sName,
            species      = tostring(sSpecies),
            health       = nHealth,
            comfort      = nComfort,
            food         = nFood,
            water        = nWater,
            age          = tonumber(nAge),
            is_dead      = bDead,
            is_diseased  = bDiseased,
            disease_id   = sDisease,
            is_sedated   = bSedated,
            is_escaped   = bEscaped,
            is_panicking = bPanicking,
            position     = self:_ReadEntityPosition(nEntityID),
        }
    end

    return _FinalizeArray(result)
end

JurassicAIBridge._ReadWeather = function(self)
    local nActive, nTotal = 0, 0
    if self._iStormManager then
        nActive = tonumber(_SafeCall(function() return self._iStormManager:GetActiveStormCount() end)) or 0
        nTotal  = tonumber(_SafeCall(function() return self._iStormManager:GetStormCount() end)) or 0
    end
    local bWarning = (nActive > 0) or (nTotal > 0)
    return {
        state              = (nActive > 0) and "storm" or (bWarning and "storm_warning" or "clear"),
        storm_warning      = bWarning,
        active_storm_count = nActive,
        total_storm_count  = nTotal,
    }
end

JurassicAIBridge._ReadSabotage = function(self)
    local bActive        = false
    local bAllGatesOpen  = false
    local bDinoPoisoning = false
    local bPowerFailure  = false
    if self._iSabotageManager then
        bActive = _SafeCall(function() return self._iSabotageManager:HasActiveSabotages() end) == true
        bAllGatesOpen = _SafeCall(function()
            return self._iSabotageManager:IsSabotageObjectTypeActive("AllGatesOpen")
        end) == true
        bDinoPoisoning = _SafeCall(function()
            return self._iSabotageManager:IsSabotageObjectTypeActive("DinosaurPoisoning")
        end) == true
        bPowerFailure = _SafeCall(function()
            return self._iSabotageManager:IsSabotageObjectTypeActive("PowerFailure")
        end) == true
    end
    return {
        active         = bActive,
        all_gates_open = bAllGatesOpen,
        dino_poisoning = bDinoPoisoning,
        power_failure  = bPowerFailure,
    }
end

JurassicAIBridge._ReadSheltersOpen = function(self)
    local apis = self:_EnsureWorldAPIs()
    if not apis or not apis.building then
        return nil
    end
    local ok, bAllOpened, bAllClosed = pcall(function()
        return apis.building:GetAllVisitorSheltersPlayerOpenedOrClosed()
    end)
    if not ok then return nil end
    if bAllOpened and bAllClosed then return nil end
    return bAllOpened == true
end

JurassicAIBridge._ReadIncomePerMin = function(self)
    local apis = self:_EnsureWorldAPIs()
    if not apis or not apis.money then
        return nil
    end
    local moneyAPI = apis.money
    if not moneyAPI.GetTickLengthInSeconds or not moneyAPI.GetTotalBetweenTwoTicks then
        return nil
    end
    local nTickLenSec = tonumber(_SafeCall(function()
        return moneyAPI:GetTickLengthInSeconds()
    end))
    if not nTickLenSec or nTickLenSec <= 0 then
        return nil
    end
    local nEndTick = math.floor(60 / nTickLenSec + 1)
    local tSummary = _SafeCall(function()
        return moneyAPI:GetTotalBetweenTwoTicks(1, nEndTick)
    end)
    if type(tSummary) ~= "table" then
        return nil
    end
    local incomeKeys = {
        "nTicketSales",
        "nAttractionRevenue",
        "nTourBuildingRevenue",
        "nInnovationCentreProfit",
        "nScienceCentreProfit",
        "nSecurityCentreProfit",
    }
    local outgoingKeys = {
        "nPowerRunningCost",
        "nPowerWastageCost",
        "nAttractionRunningCost",
        "nTourBuildingRunningCost",
        "nBuildingRunningCost",
        "nPathRunningCost",
        "nLawsuit",
        "nChallengeFee",
    }
    local nIncome = 0.0
    for _, k in ipairs(incomeKeys) do
        nIncome = nIncome + (tonumber(tSummary[k]) or 0.0)
    end
    local nOutgoings = 0.0
    for _, k in ipairs(outgoingKeys) do
        -- JWE1 stores regular outgoings as negative values in tSummary (02_park_perception.md §1.3)
        nOutgoings = nOutgoings + math.abs(tonumber(tSummary[k]) or 0.0)
    end
    return nIncome - nOutgoings
end

JurassicAIBridge._ExportFast = function(self)
    local apis = self:_EnsureWorldAPIs()
    self._nFastSeq = self._nFastSeq + 1

    local nCash = 0
    if apis and apis.money then
        nCash = tonumber(_SafeCall(function() return apis.money:GetCash() end)) or 0
    end

    local tPark = {
        cash           = nCash,
        income_per_min = self:_ReadIncomePerMin(),
        shelters_open  = self:_ReadSheltersOpen(),
    }
    local tWeather  = self:_ReadWeather()
    local tSabotage = self:_ReadSabotage()
    local tDinos    = self:_ReadDinosaurs()
    local nPerfMs   = _GetPerfMs()
    local sIslandID = self:_GetIslandID()

    local function _BuildFastPage(nPage, nTotalPages, pageDinos)
        return {
            schema_version = SCHEMA_VERSION,
            seq            = self._nFastSeq,
            timestamp_ms   = nPerfMs,
            game_time_sec  = self._nGameTime,
            island_id      = sIslandID,
            page           = nPage,
            total_pages    = nTotalPages,
            park           = tPark,
            weather        = tWeather,
            sabotage       = tSabotage,
            dinosaurs      = _FinalizeArray(pageDinos),
        }
    end

    local sPrefix = "[JAI_FAST] "
    local nOverhead = #sPrefix + #_EncodeJson(_BuildFastPage(999, 999, {}))
    local pages = {}
    local curDinos = {}
    local curBytes = nOverhead

    for _, dino in ipairs(tDinos) do
        local nAdd = #_EncodeJson(dino) + 1
        if #curDinos > 0 and (curBytes + nAdd) >= MAX_TRACE_LINE_BYTES then
            pages[#pages + 1] = curDinos
            curDinos = {}
            curBytes = nOverhead
        end
        curDinos[#curDinos + 1] = dino
        curBytes = curBytes + nAdd
    end
    if #curDinos > 0 or #pages == 0 then
        pages[#pages + 1] = curDinos
    end

    local nTotal = #pages
    for idx, pageDinos in ipairs(pages) do
        api.debug.Trace(sPrefix .. _EncodeJson(_BuildFastPage(idx, nTotal, pageDinos)))
    end
end

-----------------------------------------------------------------------
-- [JAI_DELTA] Readers (2.0s)
-----------------------------------------------------------------------
JurassicAIBridge._ReadBuildings = function(self)
    local result = {}
    local apis = self:_EnsureWorldAPIs()
    if not apis or not apis.building then
        return _FinalizeArray(result)
    end
    local buildingAPI = apis.building
    local civilEngAPI = apis.civileng
    local hatcheryAPI = apis.Hatchery

    local tBuildings = _SafeCall(function() return buildingAPI:GetRealBuildings() end)
    if type(tBuildings) ~= "table" or #tBuildings == 0 then
        return _FinalizeArray(result)
    end

    for _, nEntityID in ipairs(tBuildings) do
        local sType = _SafeCall(function() return buildingAPI:GetBuilding(nEntityID) end) or "unknown"
        local sName = _SafeCall(function()
            if api.entity and api.entity.GetEntityName then
                return api.entity.GetEntityName(nEntityID)
            end
            return nil
        end)

        -- Verified in docs/research/02_park_perception.md §2:
        -- Foundation status methods live on tWorldAPIs.civileng, NOT building!
        local bDamaged, bPowered, bSupplied, bComplete, bUnderRepair, bTurnedOff, bOperational, bSurging, bSabotaged =
            nil, nil, nil, nil, nil, nil, nil, nil, nil
        if civilEngAPI then
            bDamaged     = _SafeCall(function() return civilEngAPI:IsFoundationDamaged(nEntityID) end)
            bPowered     = _SafeCall(function() return civilEngAPI:IsFoundationPowered(nEntityID) end)
            bSupplied    = _SafeCall(function() return civilEngAPI:IsFoundationSupplied(nEntityID) end)
            bComplete    = _SafeCall(function() return civilEngAPI:IsFoundationComplete(nEntityID) end)
            bUnderRepair = _SafeCall(function() return civilEngAPI:IsFoundationUnderRepair(nEntityID) end)
            bTurnedOff   = _SafeCall(function() return civilEngAPI:IsFoundationTurnedOff(nEntityID) end)
            bOperational = _SafeCall(function() return civilEngAPI:IsFoundationOperational(nEntityID) end)
            bSurging     = _SafeCall(function() return civilEngAPI:IsSurging(nEntityID) end)
            if civilEngAPI.GetFoundationSabotageState and civilEngAPI.SabotageState_Malfunctioning ~= nil then
                local sabState = _SafeCall(function()
                    return civilEngAPI:GetFoundationSabotageState(nEntityID)
                end)
                if sabState ~= nil then
                    bSabotaged = (sabState == civilEngAPI.SabotageState_Malfunctioning)
                end
            end
        end

        local bIsFeeder = _SafeCall(function() return buildingAPI:IsBuildingFeeder(nEntityID) end) == true
        local nFeederReserves = nil
        if bIsFeeder then
            local okF, nCount, nSize = pcall(function()
                return buildingAPI:GetBuildingFeederReserves(nEntityID)
            end)
            if okF and tonumber(nSize) and tonumber(nSize) > 0 then
                nFeederReserves = (tonumber(nCount) or 0) / tonumber(nSize)
            end
        end

        local bIsHatchery = false
        local sHatcheryId = nil
        local nReadyCount = nil
        local nAvailSpace = nil
        local nIncubating = nil
        if hatcheryAPI and hatcheryAPI.FindHatcheryForBuildingEntityID then
            local nHatcheryID = _SafeCall(function()
                return hatcheryAPI:FindHatcheryForBuildingEntityID(nEntityID)
            end)
            if nHatcheryID ~= nil then
                bIsHatchery = true
                sHatcheryId = tostring(nHatcheryID)
                nReadyCount = tonumber(_SafeCall(function()
                    return hatcheryAPI:GetNumberOfHatchlingsReadyToRelease(nHatcheryID)
                end)) or 0
                if hatcheryAPI.GetAvailableSpace then
                    nAvailSpace = tonumber(_SafeCall(function()
                        return hatcheryAPI:GetAvailableSpace(nHatcheryID, false)
                    end))
                end
                if hatcheryAPI.GetNumberOfHatchlingsIncubating then
                    nIncubating = tonumber(_SafeCall(function()
                        return hatcheryAPI:GetNumberOfHatchlingsIncubating(nHatcheryID)
                    end))
                end
            end
        end

        result[#result + 1] = {
            id                       = tostring(nEntityID),
            type                     = tostring(sType),
            name                     = sName,
            is_complete              = bComplete,
            is_operational           = bOperational,
            is_powered               = bPowered,
            is_supplied              = bSupplied,
            is_damaged               = bDamaged,
            is_under_repair          = bUnderRepair,
            is_turned_off            = bTurnedOff,
            is_surging               = bSurging,
            is_sabotaged             = bSabotaged,
            is_feeder                = bIsFeeder,
            feeder_reserves          = nFeederReserves,
            is_hatchery              = bIsHatchery,
            hatchery_id              = sHatcheryId,
            hatchery_ready_count     = nReadyCount,
            hatchery_available_space = nAvailSpace,
            hatchery_incubating      = nIncubating,
            position                 = self:_ReadEntityPosition(nEntityID),
        }
    end

    return _FinalizeArray(result)
end

JurassicAIBridge._ReadBrokenFences = function(self)
    local result = {}
    local apis = self:_EnsureWorldAPIs()
    if not apis or not apis.civileng then
        return _FinalizeArray(result)
    end
    local civilEngAPI = apis.civileng
    local terrainAPI  = apis.gameterrain
    local Vector3     = self._Vector3

    local wallNet  = _SafeCall(function() return civilEngAPI:GetNetworkEntity("Wall") end)
    local powerNet = _SafeCall(function() return civilEngAPI:GetNetworkEntity("Power") end)
    local tConns   = _SafeCall(function() return civilEngAPI:GetConnections() end)
    if type(tConns) == "table" then
        for _, conn in ipairs(tConns) do
            local okNet, netEntity = pcall(function()
                return civilEngAPI:GetConnectionNetworkElementWidth(conn)
            end)
            if okNet and (netEntity == wallNet or netEntity == powerNet) then
                local bReal = _SafeCall(function() return civilEngAPI:IsFoundationReal(conn) end)
                local bDmg  = _SafeCall(function() return civilEngAPI:IsFoundationDamaged(conn) end)
                if bReal and bDmg then
                    local bUnderRepair = _SafeCall(function() return civilEngAPI:IsFoundationUnderRepair(conn) end)
                    local tPos = nil
                    local okPos, x, z = pcall(function()
                        return civilEngAPI:GetConnectionBezierPositionXZ(conn, 0.5)
                    end)
                    if okPos and tonumber(x) and tonumber(z) then
                        local y = 0
                        if terrainAPI and Vector3 then
                            y = tonumber(_SafeCall(function()
                                return terrainAPI:GetTerrainHeight(Vector3:new(x, 0, z))
                            end)) or 0
                        end
                        tPos = { x = tonumber(x), y = y, z = tonumber(z) }
                    end
                    result[#result + 1] = {
                        id              = tostring(conn),
                        network         = (netEntity == wallNet) and "Wall" or "Power",
                        element_type    = "connection",
                        is_under_repair = bUnderRepair,
                        position        = tPos,
                    }
                end
            end
        end
    end

    -- Check junctions for damaged Power pylons and Wall junctions (02_park_perception.md §2.4)
    local tJuncs = civilEngAPI.GetJunctions and _SafeCall(function() return civilEngAPI:GetJunctions() end) or nil
    if type(tJuncs) == "table" and civilEngAPI.GetJunctionNetworkElementWidth then
        for _, junc in ipairs(tJuncs) do
            local okNet, netEntity = pcall(function()
                return civilEngAPI:GetJunctionNetworkElementWidth(junc)
            end)
            if okNet and netEntity ~= nil then
                if netEntity == powerNet then
                    local fnd = (civilEngAPI.GetFoundation and _SafeCall(function()
                        return civilEngAPI:GetFoundation(junc)
                    end)) or junc
                    local nRepairCost = 0
                    if civilEngAPI.CalcCostToRepairNetworkInstanceFoundation then
                        nRepairCost = tonumber(_SafeCall(function()
                            return civilEngAPI:CalcCostToRepairNetworkInstanceFoundation(fnd)
                        end)) or 0
                    end
                    local bUnderRepair = _SafeCall(function()
                        return civilEngAPI:IsFoundationUnderRepair(fnd)
                    end) == true
                    if nRepairCost > 0 and (not bUnderRepair) then
                        result[#result + 1] = {
                            id              = tostring(junc),
                            network         = "Power",
                            element_type    = "junction",
                            is_under_repair = bUnderRepair,
                            position        = self:_ReadEntityPosition(junc),
                        }
                    end
                elseif netEntity == wallNet then
                    local bReal = _SafeCall(function() return civilEngAPI:IsFoundationReal(junc) end)
                    local bDmg  = _SafeCall(function() return civilEngAPI:IsFoundationDamaged(junc) end)
                    if bReal and bDmg then
                        local bUnderRepair = _SafeCall(function()
                            return civilEngAPI:IsFoundationUnderRepair(junc)
                        end)
                        result[#result + 1] = {
                            id              = tostring(junc),
                            network         = "Wall",
                            element_type    = "junction",
                            is_under_repair = bUnderRepair,
                            position        = self:_ReadEntityPosition(junc),
                        }
                    end
                end
            end
        end
    end

    return _FinalizeArray(result)
end

JurassicAIBridge._ReadNetworkNodes = function(self)
    local result = {}
    local apis = self:_EnsureWorldAPIs()
    if not apis or not apis.civileng then
        return _FinalizeArray(result)
    end
    local civilEngAPI = apis.civileng
    if not civilEngAPI.GetJunctions or not civilEngAPI.GetJunctionNetworkElementWidth then
        return _FinalizeArray(result)
    end

    local pathNet  = _SafeCall(function() return civilEngAPI:GetNetworkEntity("Path") end)
    local powerNet = _SafeCall(function() return civilEngAPI:GetNetworkEntity("Power") end)
    local wallNet  = _SafeCall(function() return civilEngAPI:GetNetworkEntity("Wall") end)
    local tJuncs   = _SafeCall(function() return civilEngAPI:GetJunctions() end)
    if type(tJuncs) ~= "table" or #tJuncs == 0 then
        return _FinalizeArray(result)
    end

    local stride = 1
    if #tJuncs > MAX_NETWORK_NODES then
        stride = math.ceil(#tJuncs / MAX_NETWORK_NODES)
    end

    for idx = 1, #tJuncs, stride do
        local junc = tJuncs[idx]
        local okNet, netEntity = pcall(function()
            return civilEngAPI:GetJunctionNetworkElementWidth(junc)
        end)
        if okNet and netEntity ~= nil then
            local sNet = nil
            if netEntity == pathNet then
                sNet = "Path"
            elseif netEntity == powerNet then
                sNet = "Power"
            elseif netEntity == wallNet then
                sNet = "Wall"
            end
            if sNet ~= nil then
                local bReal = _SafeCall(function() return civilEngAPI:IsFoundationReal(junc) end)
                if bReal ~= false then
                    result[#result + 1] = {
                        id       = tostring(junc),
                        network  = sNet,
                        position = self:_ReadEntityPosition(junc),
                    }
                    if #result >= MAX_NETWORK_NODES then
                        break
                    end
                end
            end
        end
    end

    return _FinalizeArray(result)
end

JurassicAIBridge._ExportDelta = function(self)
    self._nDeltaSeq = self._nDeltaSeq + 1
    local tBuildings    = self:_ReadBuildings()
    local tBrokenFences = self:_ReadBrokenFences()
    local tNetworkNodes = self:_ReadNetworkNodes()

    local function _BuildDeltaPage(nPage, nTotalPages, pB, pBF, pNN)
        return {
            schema_version = SCHEMA_VERSION,
            seq            = self._nDeltaSeq,
            page           = nPage,
            total_pages    = nTotalPages,
            buildings      = _FinalizeArray(pB),
            broken_fences  = _FinalizeArray(pBF),
            network_nodes  = _FinalizeArray(pNN),
        }
    end

    local sPrefix = "[JAI_DELTA] "
    local nOverhead = #sPrefix + #_EncodeJson(_BuildDeltaPage(999, 999, {}, {}, {}))
    local pages = {}
    local curB, curBF, curNN = {}, {}, {}
    local curBytes = nOverhead

    local function _FlushIfNeeded(nAdd)
        if (#curB + #curBF + #curNN) > 0 and (curBytes + nAdd) >= MAX_TRACE_LINE_BYTES then
            pages[#pages + 1] = { b = curB, bf = curBF, nn = curNN }
            curB, curBF, curNN = {}, {}, {}
            curBytes = nOverhead
        end
    end

    for _, item in ipairs(tBuildings) do
        local nAdd = #_EncodeJson(item) + 1
        _FlushIfNeeded(nAdd)
        curB[#curB + 1] = item
        curBytes = curBytes + nAdd
    end
    for _, item in ipairs(tBrokenFences) do
        local nAdd = #_EncodeJson(item) + 1
        _FlushIfNeeded(nAdd)
        curBF[#curBF + 1] = item
        curBytes = curBytes + nAdd
    end
    for _, item in ipairs(tNetworkNodes) do
        local nAdd = #_EncodeJson(item) + 1
        _FlushIfNeeded(nAdd)
        curNN[#curNN + 1] = item
        curBytes = curBytes + nAdd
    end
    if (#curB + #curBF + #curNN) > 0 or #pages == 0 then
        pages[#pages + 1] = { b = curB, bf = curBF, nn = curNN }
    end

    local nTotal = #pages
    for idx, p in ipairs(pages) do
        api.debug.Trace(sPrefix .. _EncodeJson(_BuildDeltaPage(idx, nTotal, p.b, p.bf, p.nn)))
    end
end

-----------------------------------------------------------------------
-- [JAI_MACRO] Readers (5.0s)
-----------------------------------------------------------------------
JurassicAIBridge._ReadMacroData = function(self)
    local apis = self:_EnsureWorldAPIs()

    -- 1. Ratings & Guests from GetMostRecentGuestEconomyTick()
    local tTick = nil
    if apis and apis.park and apis.park.GetMostRecentGuestEconomyTick then
        tTick = _SafeCall(function() return apis.park:GetMostRecentGuestEconomyTick() end)
    end

    local nIslandNorm = _GetTickValue(tTick, "islandRating")
    local nDinoNorm   = _GetTickValue(tTick, "dinosaurRating")
    local nVisNorm    = _GetTickValue(tTick, "visitorRating")

    local nTargetPrestige, nTargetSpecies = nil, nil
    if apis and apis.park and apis.park.GetDinosaurRatingRequirements then
        local okReq, pReq, sReq = pcall(function()
            return apis.park:GetDinosaurRatingRequirements()
        end)
        if okReq then
            nTargetPrestige = tonumber(pReq)
            nTargetSpecies  = tonumber(sReq)
        end
    end
    local nSpeciesCount = nil
    if apis and apis.dinosaurs and apis.dinosaurs.GetSpeciesCount then
        nSpeciesCount = tonumber(_SafeCall(function() return apis.dinosaurs:GetSpeciesCount() end))
    end

    local tRatings = {
        island_stars    = nIslandNorm and (nIslandNorm * 5.0) or nil,
        dinosaur_stars  = nDinoNorm and (nDinoNorm * 5.0) or nil,
        visitor_stars   = nVisNorm and (nVisNorm * 5.0) or nil,
        target_prestige = nTargetPrestige,
        target_species  = nTargetSpecies,
        dino_prestige   = _GetTickValue(tTick, "dinosaurPrestige"),
        species_count   = nSpeciesCount,
        dino_variety    = _GetTickValue(tTick, "dinosaurVarietyRating"),
        dino_welfare    = _GetTickValue(tTick, "dinosaurWelfareRating"),
        dino_visibility = _GetTickValue(tTick, "dinosaurVisibilityRating"),
        safety          = _GetTickValue(tTick, "safetyRating"),
        capacity        = _GetTickValue(tTick, "capacityRating"),
        food            = _GetTickValue(tTick, "foodCoverage"),
        drink           = _GetTickValue(tTick, "drinkCoverage"),
        fun             = _GetTickValue(tTick, "funCoverage"),
        shopping        = _GetTickValue(tTick, "shoppingCoverage"),
        toilet          = _GetTickValue(tTick, "toiletCoverage"),
        transport       = _GetTickValue(tTick, "transportCoverage"),
    }

    local nGuestCap = nil
    if apis and apis.park and apis.park.GetGuestCapacity then
        nGuestCap = tonumber(_SafeCall(function() return apis.park:GetGuestCapacity() end))
    end
    local tGuests = {
        total    = _GetTickValue(tTick, "visitorCount"),
        capacity = nGuestCap,
    }

    -- 2. Power totals & outage buildings from civileng
    local nTotalOut, nActualOut, nDesiredUse, nSurgeCount = nil, nil, nil, nil
    if apis and apis.civileng then
        local ce = apis.civileng
        local util = ce.Utility_Electricity
        if util ~= nil then
            if ce.GetTotalUtilityProduction then
                nTotalOut = tonumber(_SafeCall(function() return ce:GetTotalUtilityProduction(util) end))
            end
            nActualOut  = tonumber(_SafeCall(function() return ce:GetTotalActualUtilityProduction(util) end))
            nDesiredUse = tonumber(_SafeCall(function() return ce:GetTotalDesiredUtilityProduction(util) end))
        end
        nSurgeCount = tonumber(_SafeCall(function() return ce:GetPowerSurgeCount() end))
    end
    local tOutageIds = {}
    if apis and apis.building and apis.building.GetRealBuildings and apis.civileng and apis.civileng.IsFoundationPowered then
        local tBldgs = _SafeCall(function() return apis.building:GetRealBuildings() end)
        if type(tBldgs) == "table" then
            for _, nEntityID in ipairs(tBldgs) do
                local bPowered = _SafeCall(function()
                    return apis.civileng:IsFoundationPowered(nEntityID)
                end)
                if bPowered == false then
                    tOutageIds[#tOutageIds + 1] = tostring(nEntityID)
                end
            end
        end
    end
    local tPower = {
        total_output        = nTotalOut,
        total_usage         = nActualOut,
        actual_output       = nActualOut,
        desired_usage       = nDesiredUse,
        surge_count         = nSurgeCount,
        outage_building_ids = _FinalizeArray(tOutageIds),
    }

    -- 3. Division Reputation from GameDatabase.GetIslandTable(sIslandID)
    local tReputation = { ent = nil, sci = nil, sec = nil }
    local sIslandID = self:_GetIslandID()
    if self._GameDatabase and self._GameDatabase.GetIslandTable and sIslandID then
        local tIslandTable = _SafeCall(function() return self._GameDatabase.GetIslandTable(sIslandID) end)
        if tIslandTable and tIslandTable.GetIslandReputation then
            local tRep = _SafeCall(function() return tIslandTable:GetIslandReputation() end)
            if type(tRep) == "table" then
                tReputation.ent = tonumber(tRep.ent)
                tReputation.sci = tonumber(tRep.sci)
                tReputation.sec = tonumber(tRep.sec)
            end
        end
    end

    -- 4. Campaign Systems (Expeditions, Fossils, Dead Dinos, Unlocked Islands)
    local nFreeExpTeams = 0
    if self._iExpeditionManager and self._iExpeditionManager.GetExpeditionTeamAvailability then
        local okE, nAvail = pcall(function()
            return self._iExpeditionManager:GetExpeditionTeamAvailability()
        end)
        if okE and tonumber(nAvail) then
            nFreeExpTeams = math.max(0, math.floor(tonumber(nAvail)))
        end
    end

    local nFreeExtractSlots = 0
    if self._iFossilExtractionManager and self._iFossilExtractionManager.GetCurrentAndMaxExtractions then
        local okX, nInProg, nMax = pcall(function()
            return self._iFossilExtractionManager:GetCurrentAndMaxExtractions()
        end)
        if okX and tonumber(nInProg) and tonumber(nMax) then
            nFreeExtractSlots = math.max(0, math.floor(tonumber(nMax) - tonumber(nInProg)))
        end
    end

    local tJunkIds          = {}
    local tRedundantIds     = {}
    local tExtractIds       = {}
    local tAvailDigSiteIds  = {}
    local tKnownGenomes     = {}
    local tCareer           = self:_GetCurrentCareer()

    if self._iDigSiteManager and self._iDigSiteManager.GetAllDigSiteData then
        local tAllSites = _SafeCall(function()
            return self._iDigSiteManager:GetAllDigSiteData(true)
        end)
        if type(tAllSites) == "table" then
            for sSiteKey, tSite in pairs(tAllSites) do
                if type(tSite) == "table" then
                    local sSiteID = tostring(tSite.sSiteID or sSiteKey)
                    if (not tSite.bLocked) and (tonumber(tSite.nTotalUnlockedFossilsRemaining) or 0) > 0 then
                        tAvailDigSiteIds[#tAvailDigSiteIds + 1] = sSiteID
                    end
                    if type(tSite.tFossils) == "table" and self._iExpeditionData and self._iExpeditionData.GetGenomeIDForFossil then
                        for _, fEntry in ipairs(tSite.tFossils) do
                            if type(fEntry) == "table" and fEntry.sFossilID then
                                local sGen = _SafeCall(function()
                                    return self._iExpeditionData:GetGenomeIDForFossil(fEntry.sFossilID)
                                end)
                                if type(sGen) == "string" and #sGen > 0 then
                                    tKnownGenomes[sGen] = true
                                end
                            end
                        end
                    end
                end
            end
        end
    end

    local nFossilInvSize, nFossilInvCap = nil, nil
    if self._iFossilInventoryManager then
        if self._iFossilInventoryManager.GetSize then
            nFossilInvSize = tonumber(_SafeCall(function() return self._iFossilInventoryManager:GetSize() end))
        end
        if self._iFossilInventoryManager.GetCapacity then
            nFossilInvCap = tonumber(_SafeCall(function() return self._iFossilInventoryManager:GetCapacity() end))
        end
    end

    if tCareer and tCareer.AccessFossilInventory then
        local tInv = _SafeCall(function() return tCareer:AccessFossilInventory() end)
        if type(tInv) == "table" and type(tInv.tItems) == "table" then
            for nItemID, tItem in pairs(tInv.tItems) do
                if self:_IsVerifiedJunkFossil(tItem) then
                    tJunkIds[#tJunkIds + 1] = nItemID
                else
                    if type(tItem) == "table" and tItem.sFossilID and self._iExpeditionData and self._iExpeditionData.GetGenomeIDForFossil then
                        local sGen = _SafeCall(function()
                            return self._iExpeditionData:GetGenomeIDForFossil(tItem.sFossilID)
                        end)
                        if type(sGen) == "string" and #sGen > 0 then
                            tKnownGenomes[sGen] = true
                        end
                    end
                    if self:_IsRedundantDNAFossil(tItem, tCareer, apis) then
                        tRedundantIds[#tRedundantIds + 1] = nItemID
                    end
                    if self._iFossilExtractionManager and self._iFossilExtractionManager.CanExtractFossil then
                        local bCan = _SafeCall(function()
                            return self._iFossilExtractionManager:CanExtractFossil(nItemID, false)
                        end)
                        if bCan == true then
                            tExtractIds[#tExtractIds + 1] = nItemID
                        end
                    end
                end
            end
        end
    end

    local tDiseaseVaccineTechs = {}
    if apis and apis.dinosaurs and apis.dinosaurs.GetDinosaurs then
        local tDinos = _SafeCall(function() return apis.dinosaurs:GetDinosaurs() end)
        if type(tDinos) == "table" then
            for _, nDinoID in ipairs(tDinos) do
                local sSpecies = _SafeCall(function() return apis.dinosaurs:GetSpeciesID(nDinoID) end)
                if type(sSpecies) == "string" and #sSpecies > 0 then
                    tKnownGenomes[sSpecies] = true
                end
                local bDead = _SafeCall(function() return apis.dinosaurs:IsDead(nDinoID) end) == true
                local bDiseased = _SafeCall(function() return apis.dinosaurs:IsDiseased(nDinoID) end) == true
                if (not bDead) and bDiseased and apis.dinosaurs.GetDiseaseTypeString then
                    local sDisease = _SafeCall(function() return apis.dinosaurs:GetDiseaseTypeString(nDinoID) end)
                    if type(sDisease) == "string" and #sDisease > 0 and tDiseaseVaccineTechs[sDisease] == nil
                        and self._GameDatabase and self._GameDatabase.GetDiseaseData and sIslandID then
                        local tDiseaseData = _SafeCall(function()
                            return self._GameDatabase.GetDiseaseData(sIslandID, sDisease)
                        end)
                        local nTechID = type(tDiseaseData) == "table" and tonumber(tDiseaseData.nResearchTechID) or nil
                        if nTechID ~= nil then
                            local bDone = tCareer and tCareer.GetResearchCompleted
                                and _SafeCall(function() return tCareer:GetResearchCompleted(nTechID) end) == true
                            if not bDone then
                                tDiseaseVaccineTechs[sDisease] = nTechID
                            end
                        end
                    end
                end
            end
        end
    end

    local tViableGenomes = {}
    local nMinPct = 50
    if apis and apis.dinosaurs and apis.dinosaurs.GetGenomeMinPercentage then
        nMinPct = tonumber(_SafeCall(function() return apis.dinosaurs:GetGenomeMinPercentage() end)) or 50
    end
    for sGen, _ in pairs(tKnownGenomes) do
        local nDisplay = self:_GetGenomeDisplayPercent(sGen, tCareer, apis)
        if nDisplay ~= nil and nDisplay >= nMinPct then
            tViableGenomes[#tViableGenomes + 1] = {
                species_id = sGen,
                percentage = nDisplay,
            }
        end
    end
    global.table.sort(tViableGenomes, function(a, b) return a.species_id < b.species_id end)

    local nFreeResearchTeams = 0
    if self._iResearchManager and self._iResearchManager.GetResearchTeamAvailability then
        local okRT, nAvail = pcall(function()
            return self._iResearchManager:GetResearchTeamAvailability()
        end)
        if okRT and tonumber(nAvail) then
            nFreeResearchTeams = math.max(0, math.floor(tonumber(nAvail)))
        end
    end

    local tAvailableTechs = {}
    if self._iResearchManager and self._iResearchData and self._iResearchData.GetAllTechsIncludingUIData and tCareer then
        local sGameMode = self._GameDatabase and self._GameDatabase.GetGameModeForCareerID and _SafeCall(function()
            return self._GameDatabase.GetGameModeForCareerID(tCareer:GetCareerType())
        end)
        local bIsJPEra = (tCareer.IsJPEra and _SafeCall(function() return tCareer:IsJPEra() end) == true) or false
        local tAllTechs = _SafeCall(function()
            return self._iResearchData:GetAllTechsIncludingUIData(sGameMode, bIsJPEra, tCareer)
        end)
        if type(tAllTechs) == "table" then
            for kTechID, tTechData in pairs(tAllTechs) do
                local nTechID = tonumber(kTechID) or (type(tTechData) == "table" and tonumber(tTechData.nTechID))
                if nTechID ~= nil then
                    local bDone = tCareer.GetResearchCompleted and _SafeCall(function() return tCareer:GetResearchCompleted(nTechID) end) == true
                    local bActive = self._iResearchManager.IsTechBeingResearched and _SafeCall(function() return self._iResearchManager:IsTechBeingResearched(nTechID) end) == true
                    local bCould = self._iResearchManager.CouldResearchTech and _SafeCall(function() return self._iResearchManager:CouldResearchTech(nTechID) end) == true
                    if (not bDone) and (not bActive) and bCould then
                        local sName = self._iResearchManager.GetTechName and _SafeCall(function()
                            return self._iResearchManager:GetTechName(nTechID)
                        end)
                        if not sName and type(tTechData) == "table" then
                            sName = tTechData.sName or tTechData.name
                        end
                        local sSub = self._iResearchManager.GetTechSubcategoryName and _SafeCall(function()
                            return self._iResearchManager:GetTechSubcategoryName(nTechID)
                        end)
                        if not sSub and type(tTechData) == "table" then
                            sSub = tTechData.sSubcategory or tTechData.subcategory
                        end
                        local nCost = type(tTechData) == "table" and tonumber(tTechData.nCost) or nil
                        tAvailableTechs[#tAvailableTechs + 1] = {
                            id          = nTechID,
                            name        = sName and tostring(sName) or nil,
                            cost        = nCost,
                            subcategory = sSub and tostring(sSub) or nil,
                        }
                    end
                end
            end
            global.table.sort(tAvailableTechs, function(a, b)
                local ca = a.cost or 0
                local cb = b.cost or 0
                if ca ~= cb then return ca < cb end
                return a.id < b.id
            end)
            while #tAvailableTechs > MAX_AVAILABLE_TECHS do
                global.table.remove(tAvailableTechs)
            end
        end
    end

    local tDeadIds = {}
    if apis and apis.dinosaurs and apis.dinosaurs.GetDeadDinosaurs then
        local tDead = _SafeCall(function() return apis.dinosaurs:GetDeadDinosaurs(false) end)
        if type(tDead) == "table" then
            for _, nDeadID in ipairs(tDead) do
                local bSubmitted = false
                if apis.VehicleAIDirector and apis.VehicleAIDirector.IsTransportRequestSubmitted then
                    bSubmitted = _SafeCall(function()
                        return apis.VehicleAIDirector:IsTransportRequestSubmitted(nDeadID)
                    end) == true
                end
                if not bSubmitted then
                    tDeadIds[#tDeadIds + 1] = tostring(nDeadID)
                end
            end
        end
    end

    local tUnlockedIslands = {}
    if tCareer and tCareer.GetIslandIDs and tCareer.GetIslandUnlocked then
        local tAllIslands = _SafeCall(function() return tCareer:GetIslandIDs() end)
        if type(tAllIslands) == "table" then
            for _, sID in pairs(tAllIslands) do
                if type(sID) == "string" then
                    local bUnl = _SafeCall(function() return tCareer:GetIslandUnlocked(sID) end)
                    if bUnl == true then
                        tUnlockedIslands[#tUnlockedIslands + 1] = sID
                    end
                end
            end
        end
    end

    local tOfferedContracts   = {}
    local tActiveContracts    = {}
    local tCompletedContracts = {}
    if self._mMissionManager and self._iMissionManager and sIslandID then
        local tIslandMissions = _SafeCall(function()
            return self._mMissionManager.tMissions and self._mMissionManager.tMissions[sIslandID]
        end)
        if type(tIslandMissions) == "table" then
            for sMissionID, tMission in pairs(tIslandMissions) do
                if type(tMission) == "table" and tMission.tTemplateConfig ~= nil then
                    local sState = _SafeCall(function()
                        return self._iMissionManager:GetMissionState(sIslandID, sMissionID)
                    end)
                    if sState == "offered" or sState == "active" or sState == "complete" then
                        local sDiv = nil
                        if type(tMission.tTemplateConfig) == "table" and tMission.tTemplateConfig.division then
                            sDiv = tostring(tMission.tTemplateConfig.division)
                        elseif self._GameDatabase and self._GameDatabase.GetMissionData then
                            local tCfg = _SafeCall(function()
                                return self._GameDatabase.GetMissionData(sIslandID, sMissionID)
                            end)
                            if type(tCfg) == "table" and tCfg.division then
                                sDiv = tostring(tCfg.division)
                            end
                        end
                        local entry = {
                            id       = tostring(sMissionID),
                            division = sDiv,
                            state    = tostring(sState),
                        }
                        if sState == "offered" then
                            tOfferedContracts[#tOfferedContracts + 1] = entry
                        elseif sState == "active" then
                            tActiveContracts[#tActiveContracts + 1] = entry
                        elseif sState == "complete" then
                            tCompletedContracts[#tCompletedContracts + 1] = entry
                        end
                    end
                end
            end
        end
    end

    local tCampaign = {
        free_expedition_teams     = nFreeExpTeams,
        free_extraction_slots     = nFreeExtractSlots,
        free_research_teams       = nFreeResearchTeams,
        fossil_inventory_size     = nFossilInvSize,
        fossil_inventory_capacity = nFossilInvCap,
        junk_fossil_ids           = _FinalizeArray(tJunkIds),
        redundant_fossil_ids      = _FinalizeArray(tRedundantIds),
        extractable_fossil_ids    = _FinalizeArray(tExtractIds),
        available_dig_site_ids    = _FinalizeArray(tAvailDigSiteIds),
        viable_genomes            = _FinalizeArray(tViableGenomes),
        available_techs           = _FinalizeArray(tAvailableTechs),
        disease_vaccine_techs     = tDiseaseVaccineTechs,
        dead_dino_ids             = _FinalizeArray(tDeadIds),
        unlocked_islands          = _FinalizeArray(tUnlockedIslands),
        offered_contracts         = _FinalizeArray(tOfferedContracts),
        active_contracts          = _FinalizeArray(tActiveContracts),
        completed_contracts       = _FinalizeArray(tCompletedContracts),
    }

    return tRatings, tGuests, tPower, tReputation, tCampaign
end

JurassicAIBridge._ExportMacro = function(self)
    self._nMacroSeq = self._nMacroSeq + 1
    local tRatings, tGuests, tPower, tReputation, tCampaign = self:_ReadMacroData()
    local tMacro = {
        schema_version = SCHEMA_VERSION,
        seq            = self._nMacroSeq,
        ratings        = tRatings,
        guests         = tGuests,
        power          = tPower,
        reputation     = tReputation,
        campaign       = tCampaign,
    }
    api.debug.Trace("[JAI_MACRO] " .. _EncodeJson(tMacro))
end

-----------------------------------------------------------------------
-- [JAI_MAP] On-Demand Buildable Grid Sampler (< 3KB per chunk line)
-----------------------------------------------------------------------
JurassicAIBridge._ProbeBuildableMap = function(self, nStepM)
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
        api.debug.Trace("[JAI_MAP] " .. _EncodeJson(tChunk))
    end

    return "ok", nil, "Streamed buildable map " .. sMapId .. " (" .. tostring(cols) .. "x" .. tostring(rows) .. ", " .. tostring(nTotal) .. " chunks)"
end

JurassicAIBridge._QueryDbRows = function(self, sDB, sStmt, param, nCols)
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

JurassicAIBridge._ProbeCatalog = function(self)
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
                    local rows = self:_QueryDbRows("Buildings", "GetBuildingBrushMenu", sBldg, 1)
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
        local rows = self:_QueryDbRows("Paths", "GetIdentBrushMenuBuildData", sElem, 4)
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
        local rows = self:_QueryDbRows("Buildings", "GetBrushMenuBuildings", sMenu, 3)
        for _, r in ipairs(rows) do
            if type(r[1]) == "string" and #r[1] > 0 then
                bldgSet[r[1]] = true
            end
        end
    end

    for sMenu, _ in pairs(pathMenus) do
        local rows = self:_QueryDbRows("Paths", "GetElementsForBrushMenu", sMenu, 3)
        for _, r in ipairs(rows) do
            if type(r[1]) == "string" and #r[1] > 0 then
                elemSet[r[1]] = true
            end
        end
    end

    -- Identify hero scenery buildings via Buildings/GetBuildingIsScenery
    for sBldg, _ in pairs(bldgSet) do
        local rows = self:_QueryDbRows("Buildings", "GetBuildingIsScenery", sBldg, 1)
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
    local nOverhead = #sPrefix + #_EncodeJson({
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
        local nAdd = #_EscapeJsonString(v) + 1
        _FlushCat(nAdd)
        curB[#curB + 1] = v
        curBytes = curBytes + nAdd
    end
    for _, v in ipairs(allE) do
        local nAdd = #_EscapeJsonString(v) + 1
        _FlushCat(nAdd)
        curE[#curE + 1] = v
        curBytes = curBytes + nAdd
    end
    for _, v in ipairs(allS) do
        local nAdd = #_EscapeJsonString(v) + 1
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
        api.debug.Trace(sPrefix .. _EncodeJson(tChunk))
    end

    return "ok", nil, string.format("Streamed catalog (%d buildings, %d elements, %d scenery, %d chunks)",
        #allB, #allE, #allS, nTotal)
end

-----------------------------------------------------------------------
-- Command Polling & Execution (Hand)
-----------------------------------------------------------------------
JurassicAIBridge._ExecuteCommand = function(self, cmd)
    local sType  = tostring(cmd.type or "")
    local params = (type(cmd.params) == "table") and cmd.params or {}
    local apis   = self:_EnsureWorldAPIs()

    if sType == "ping" then
        return "ok", nil, "pong from JWE1 (" .. tostring(self:_GetIslandID()) .. ")"
    end

    if not apis then
        return "error", "NO_WORLD_APIS", "tWorldAPIs not initialized"
    end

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
        local _, err = _SafeCall(function()
            apis.Hatchery:AddHatchlingByGenome(nHatchery, sGenome)
        end)
        if err then return "error", "INCUBATE_FAILED", err end
        return "ok", nil, "Started incubating " .. sGenome .. " at hatchery " .. tostring(nHatchery)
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
        local _, err = _SafeCall(function()
            self._iResearchManager:BeginResearch(nTechID)
        end)
        if err then return "error", "RESEARCH_START_FAILED", err end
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
        return self:_ProbeBuildableMap(params.step_m)
    end

    -- 12B. Phase 7: Probe Catalog (streams [JAI_CATALOG] chunks)
    if sType == "probe_catalog" then
        return self:_ProbeCatalog()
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

    return "unsupported", "UNKNOWN_COMMAND", "Unsupported command type: " .. sType
end

JurassicAIBridge._EmitAck = function(self, sBatchId, results)
    _FinalizeArray(results)
    local tAck = {
        schema_version  = SCHEMA_VERSION,
        kind            = "command_ack",
        batch_id        = sBatchId,
        processed_at_ms = _GetPerfMs(),
        results         = results,
    }
    api.debug.Trace("[JURASSIC_AI_ACK] " .. _EncodeJson(tAck))
end

JurassicAIBridge._OnBuilderJobComplete = function(self, sBatchId, sCmdId, status, errCode, msg, entityId, actualPos)
    local entry = {
        cmd_id     = tostring(sCmdId or "unknown"),
        status     = status,
        error_code = errCode,
        message    = msg,
        entity_id  = entityId,
        actual_pos = actualPos,
    }
    local pending = self._pendingBatches and self._pendingBatches[sBatchId]
    if pending then
        pending.results[#pending.results + 1] = entry
        pending.remaining = pending.remaining - 1
        if pending.remaining <= 0 then
            self._pendingBatches[sBatchId] = nil
            self:_EmitAck(sBatchId, pending.results)
        end
    else
        self:_EmitAck(sBatchId, { entry })
    end
end

JurassicAIBridge._PollCommands = function(self)
    local sRaw = _SafeCall(function() return api.debug.ReadStringFromFile(COMMAND_PATH) end)
    if type(sRaw) ~= "string" or #sRaw == 0 or sRaw == self._sLastCmdRaw then
        return
    end
    self._sLastCmdRaw = sRaw

    local tBatch = _DecodeJson(sRaw)
    if type(tBatch) ~= "table" or tBatch.kind ~= "command_batch" then
        return
    end

    local sBatchId = tostring(tBatch.batch_id or "")
    if #sBatchId == 0 or sBatchId == self._sLastBatchId then
        return
    end
    self._sLastBatchId = sBatchId

    local tCommands = (type(tBatch.commands) == "table") and tBatch.commands or {}

    local refSeq = tonumber(tBatch.ref_fast_seq)
    local maxLag = tonumber(tBatch.max_seq_lag)
    if refSeq ~= nil and maxLag ~= nil and (self._nFastSeq - refSeq) > maxLag then
        local expResults = {}
        for _, cmd in ipairs(tCommands) do
            expResults[#expResults + 1] = {
                cmd_id     = tostring(cmd.cmd_id or "unknown"),
                status     = "expired",
                error_code = "BATCH_EXPIRED",
                message    = string.format("Batch expired: fast_seq=%d ref_fast_seq=%d max_seq_lag=%d",
                    self._nFastSeq, refSeq, maxLag),
            }
        end
        self:_EmitAck(sBatchId, expResults)
        return
    end

    if not self._BuilderModule then
        self._BuilderModule = _TryRequire("Managers.JurassicAIBuilder")
        if self._BuilderModule and self._BuilderModule.New and not self._builder then
            self._builder = self._BuilderModule.New()
        end
    end

    local results = {}
    local nAsyncCount = 0
    for _, cmd in ipairs(tCommands) do
        local sCmdId = tostring(cmd.cmd_id or "unknown")
        local sType  = tostring(cmd.type or "")
        if self._BuilderModule and self._BuilderModule.IsAsyncCommand and self._BuilderModule.IsAsyncCommand(sType) and self._builder then
            self._builder:Enqueue(sBatchId, sCmdId, sType, cmd.params)
            nAsyncCount = nAsyncCount + 1
        else
            local status, errCode, msg, entityId, actualPos = self:_ExecuteCommand(cmd)
            results[#results + 1] = {
                cmd_id     = sCmdId,
                status     = status,
                error_code = errCode,
                message    = msg,
                entity_id  = entityId,
                actual_pos = actualPos,
            }
        end
    end

    if nAsyncCount == 0 then
        self:_EmitAck(sBatchId, results)
    else
        self._pendingBatches[sBatchId] = {
            batch_id  = sBatchId,
            remaining = nAsyncCount,
            results   = results,
        }
    end
end

Mutators.VerifyManagerModule(JurassicAIBridge)
