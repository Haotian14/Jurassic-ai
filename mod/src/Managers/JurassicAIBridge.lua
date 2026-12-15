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
local MAX_TRACE_LINE_BYTES   = 3450
local MAX_NETWORK_NODES      = 512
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
        self._iMissionManager = _SafeCall(function()
            return _tEnvironment:RequireInterface("Interfaces.IMissionManager")
        end)
        self._iIslandSwitchManager = _SafeCall(function()
            return _tEnvironment:RequireInterface("Interfaces.IIslandSwitchManager")
        end)
        self._iParkSystemsDisableManager = _SafeCall(function()
            return _tEnvironment:RequireInterface("Interfaces.IParkSystemsDisableManager")
        end)
        self._iTutorialUIManager = _SafeCall(function()
            return _tEnvironment:RequireInterface("Interfaces.ITutorialUIManager")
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

-- Lazily acquire genetics interfaces after ParkEnvironment is fully active
-- (calling RequireInterface on them during Init can crash ParkEnvironment startup).
JurassicAIBridge._EnsureGeneticsInterfaces = function(self)
    local env = self._tEnvironment
    if not env or not env.RequireInterface then return end
    if not self._iGeneticEngineeringManager then
        self._iGeneticEngineeringManager = _SafeCall(function()
            return env:RequireInterface("Interfaces.IGeneticEngineeringManager")
        end)
    end
    if not self._iGeneLibraryManager then
        self._iGeneLibraryManager = _SafeCall(function()
            return env:RequireInterface("Interfaces.IGeneLibraryManager")
        end)
    end
    if not self._iGenomeLibraryManager then
        self._iGenomeLibraryManager = _SafeCall(function()
            return env:RequireInterface("Interfaces.IGenomeLibraryManager")
        end)
    end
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
    self._iTutorialUIManager       = nil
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

-- JWE1 ResearchManager.lua:603-721, 781-786. CouldResearchTech only
-- checks operations strength. Use the exact guard used by BeginResearch.
JurassicAIBridge._CanStartResearch = function(self, id)
    local manager = self._iResearchManager
    if not manager then return false, "Missing research interface" end
    local ok, allowed, reason = pcall(function()
        if not manager._CanBeginResearch and self._tEnvironment and self._tEnvironment.RequireManager then
            manager = self._tEnvironment:RequireManager("Managers.ResearchManager")
        end
        if not manager or not manager._CanBeginResearch then
            return false, "Research eligibility unavailable"
        end
        return manager:_CanBeginResearch(id, nil, false)
    end)
    if not ok then return false, tostring(allowed) end
    return allowed == true, reason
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
        -- JWE1 stores regular outgoings as negative values in tSummary (02_park_perception.md sec.1.3)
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
    local pathNet     = civilEngAPI and _SafeCall(function() return civilEngAPI:GetNetworkEntity("Path") end) or nil
    local Vector3     = self._Vector3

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

        -- Verified in docs/research/02_park_perception.md sec.2:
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

        local tPos = self:_ReadEntityPosition(nEntityID)
        local tDoorPos = nil
        if bComplete == true and bSupplied == false and tPos and pathNet and Vector3 and civilEngAPI and civilEngAPI.SnapToNetwork then
            local okD, snapQ, snapEnt, snapType = pcall(function()
                return civilEngAPI:SnapToNetwork(pathNet, Vector3:new(tPos.x, tPos.y, tPos.z), 32, 1, 0, 0)
            end)
            if okD and snapEnt ~= nil and snapType == civilEngAPI.InstanceType_Junction then
                local vDoor = snapQ and _SafeCall(function() return snapQ:GetPos() end)
                if vDoor then tDoorPos = _Vec3ToTable(vDoor) end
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
            door_position            = tDoorPos,
            position                 = tPos,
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

    -- Check junctions for damaged Power pylons and Wall junctions (02_park_perception.md sec.2.4)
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

    -- Export each real edge once. Junction order does not represent connectivity.
    local links = {}
    local connections = _SafeCall(function() return civilEngAPI:GetConnections() end)
    for _, conn in ipairs(connections or {}) do
        if _SafeCall(function() return civilEngAPI:IsFoundationReal(conn) end) then
            local ok, a, b = pcall(function() return civilEngAPI:GetConnectionJunctions(conn) end)
            if ok and a and b then
                links[a] = links[a] or {}
                links[a][#links[a]+1] = tostring(b)
            end
        end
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
                        links    = links[junc],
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
                    if (not bDone) and (not bActive) and bCould and self:_CanStartResearch(nTechID) then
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
    local bInTutorial         = false
    local sTutorialMissionID  = nil
    local tTutorialBoxes      = {}
    if self._iTutorialUIManager and self._iTutorialUIManager.GetIsInTutorial then
        bInTutorial = _SafeCall(function()
            return self._iTutorialUIManager:GetIsInTutorial() == true
        end) == true
    end
    local function _FindTutorialBoxes(tNode, nDepth, tSeen)
        if type(tNode) ~= "table" or nDepth > 7 or tSeen[tNode] then return end
        tSeen[tNode] = true
        local tBoxes = tNode.tBoxes
        if type(tBoxes) == "table" then
            for _, tBox in pairs(tBoxes) do
                if type(tBox) == "table" and tBox.vPos ~= nil then
                    local pos = _Vec3ToTable(tBox.vPos)
                    local sz  = _Vec3ToTable(tBox.vSize)
                    if pos then
                        tTutorialBoxes[#tTutorialBoxes + 1] = {
                            x   = pos.x,
                            y   = pos.y,
                            z   = pos.z,
                            sx  = sz and sz.x or 0.0,
                            sy  = sz and sz.y or 0.0,
                            sz  = sz and sz.z or 0.0,
                            rot = tonumber(tBox.nRot) or 0.0,
                        }
                    end
                end
            end
            return
        end
        for _, v in pairs(tNode) do
            if type(v) == "table" then
                _FindTutorialBoxes(v, nDepth + 1, tSeen)
            end
        end
    end
    if self._mMissionManager and self._iMissionManager and sIslandID then
        local tIslandMissions = _SafeCall(function()
            return self._mMissionManager.tMissions and self._mMissionManager.tMissions[sIslandID]
        end)
        if type(tIslandMissions) == "table" then
            for sMissionID, tMission in pairs(tIslandMissions) do
                if type(tMission) == "table" then
                    local sState = _SafeCall(function()
                        return self._iMissionManager:GetMissionState(sIslandID, sMissionID)
                    end)
                    if (sState == "active" or sState == "available") and sTutorialMissionID == nil then
                        local tCfg = (self._GameDatabase and self._GameDatabase.GetMissionData) and _SafeCall(function()
                            return self._GameDatabase.GetMissionData(sIslandID, sMissionID)
                        end) or nil
                        local bIsTut = (type(tCfg) == "table" and tCfg.tutorial == true)
                            or (string.find(tostring(sMissionID), "Tutorial", 1, true) ~= nil)
                        if bIsTut then
                            sTutorialMissionID = tostring(sMissionID)
                            bInTutorial = true
                            if type(tCfg) == "table" then
                                _FindTutorialBoxes(tCfg, 0, {})
                            end
                        end
                    end
                    if tMission.tTemplateConfig ~= nil and (sState == "offered" or sState == "active" or sState == "complete") then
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
        in_tutorial               = bInTutorial,
        tutorial_mission_id       = sTutorialMissionID,
        tutorial_placement_boxes  = _FinalizeArray(tTutorialBoxes),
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
-- Delegated Probes & Command Execution (Managers.JurassicAICommands)
-----------------------------------------------------------------------
JurassicAIBridge._EscapeJsonString = _EscapeJsonString
JurassicAIBridge._EncodeJson       = _EncodeJson

JurassicAIBridge._EnsureCommandsModule = function(self)
    if not self._CommandsModule then
        self._CommandsModule = _TryRequire("Managers.JurassicAICommands")
    end
    return self._CommandsModule
end

JurassicAIBridge._ExecuteCommand = function(self, cmd)
    local mod = self:_EnsureCommandsModule()
    if mod and mod.ExecuteCommand then
        return mod.ExecuteCommand(self, cmd)
    end
    return "error", "NO_COMMANDS_MODULE", "Managers.JurassicAICommands unavailable"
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

api.debug.Trace("[JurassicAI] JurassicAIBridge module loaded")
Mutators.VerifyManagerModule(JurassicAIBridge)
