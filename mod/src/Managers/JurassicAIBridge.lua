-----------------------------------------------------------------------
--  @file   Managers/JurassicAIBridge.lua
--  @brief  Jurassic-ai Phase 1 + Phase 2 in-game bridge (Eye + Hand).
--
--  Outbound (Mod -> Python):
--    - Periodic state snapshots via api.debug.Trace("[JURASSIC_AI_STATE] " .. json)
--    - Command execution acks via api.debug.Trace("[JURASSIC_AI_ACK] " .. json)
--
--  Inbound (Python -> Mod):
--    - Polls runtime/command.json via api.debug.ReadStringFromFile()
--
--  All Cobra / JWE1 1.12.4 APIs verified from unpacked Content0/Main.ovl:
--    - tWorldAPIs.money:GetCash()
--    - tWorldAPIs.dinosaurs:GetDinosaurs(), GetSpeciesID(), GetSatisfactionLevels(),
--        IsDead(), IsDiseased(), GetDiseaseTypeString(), GetRealAge(), GetAllBehaviourTags()
--    - tWorldAPIs.building:SetAllVisitorSheltersPlayerOpened(bool),
--        GetAllVisitorSheltersPlayerOpenedOrClosed(),
--        IsFoundationDamaged(id), IsFoundationPowered(id), IsFoundationUnderRepair(id),
--        IsBuildingFeeder(id), GetBuildingFeederReserves(id)
--    - tWorldAPIs.VehicleAIDirector:FindAvailableACUHelicopter(), FindAvailableRangerCar(),
--        IsAnyHelicopterTranquillisingDinosaur(id)
--    - tWorldAPIs.VehicleTaskQueue:AppendTask(vehicleID, sTaskType, tParams)
--        Tasks: TranquilliseDinosaur({targetEntityID}), MedicateDinosaur({targetEntityID}),
--               RepairFoundation({targetEntityID}), ResupplyFeeder({feederEntityID})
--    - Interfaces.IStormManager:GetActiveStormCount(), GetStormCount()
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
local table    = require("Common.tableplus")
local Mutators = require("Environment.ModuleMutators")

local JurassicAIBridge = module(..., Mutators.Manager())

local RUNTIME_DIR  = "C:\\Users\\Administrator\\Desktop\\Jurassic-ai\\runtime"
local COMMAND_PATH = RUNTIME_DIR .. "\\command.json"

local EXPORT_INTERVAL_SEC = 1.0
local CMD_POLL_INTERVAL   = 0.5
local SCHEMA_VERSION      = "0.1.0"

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
    pos = pos + 1 -- skip opening quote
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

local function _GetPerfMs()
    if api.time and api.time.GetPerformanceTimer and api.time.PerformanceTimeToMilliseconds then
        return math.floor(tonumber(_SafeCall(function()
            return api.time.PerformanceTimeToMilliseconds(api.time.GetPerformanceTimer())
        end)) or 0)
    end
    return 0
end

-----------------------------------------------------------------------
-- Manager Lifecycle
-----------------------------------------------------------------------
JurassicAIBridge.Init = function(self, _tProperties, _tEnvironment)
    api.debug.Trace("[JurassicAI] JurassicAIBridge:Init()")
    self._tEnvironment  = _tEnvironment
    self._iStormManager = nil
    if _tEnvironment and _tEnvironment.RequireInterface then
        self._iStormManager = _SafeCall(function()
            return _tEnvironment:RequireInterface("Interfaces.IStormManager")
        end)
    end
    self._nAccumExport  = 0.0
    self._nAccumCmd     = 0.0
    self._nGameTime     = 0.0
    self._nSeq          = 0
    self._bActive       = false
    self._tWorldAPIs    = nil
    self._sLastBatchId  = nil
    self._sLastCmdRaw   = nil
end

JurassicAIBridge.Activate = function(self)
    api.debug.Trace("[JurassicAI] JurassicAIBridge:Activate()")
    self._tWorldAPIs   = _SafeCall(api.world.GetWorldAPIs)
    self._bActive      = true
    self._nAccumExport = EXPORT_INTERVAL_SEC
    self._nAccumCmd    = CMD_POLL_INTERVAL

    global.JurassicAI_ForceExport = function()
        self:_ExportState()
    end

    pcall(function() self:_ExportState() end)
end

JurassicAIBridge.Deactivate = function(self)
    api.debug.Trace("[JurassicAI] JurassicAIBridge:Deactivate()")
    self._bActive = false
    global.JurassicAI_ForceExport = nil
end

JurassicAIBridge.Shutdown = function(self)
    api.debug.Trace("[JurassicAI] JurassicAIBridge:Shutdown()")
    self._bActive       = false
    self._tWorldAPIs    = nil
    self._iStormManager = nil
    global.JurassicAI_ForceExport = nil
end

JurassicAIBridge.Advance = function(self, nDeltaTime)
    if not self._bActive then return end
    local dt = tonumber(nDeltaTime) or 0.0
    self._nGameTime    = self._nGameTime + dt
    self._nAccumExport = self._nAccumExport + dt
    self._nAccumCmd    = self._nAccumCmd + dt

    if self._nAccumCmd >= CMD_POLL_INTERVAL then
        self._nAccumCmd = 0.0
        local ok, err = pcall(function() self:_PollCommands() end)
        if not ok then
            api.debug.Trace("[JurassicAI] PollCommands error: " .. tostring(err))
        end
    end

    if self._nAccumExport >= EXPORT_INTERVAL_SEC then
        self._nAccumExport = 0.0
        local ok, err = pcall(function() self:_ExportState() end)
        if not ok then
            api.debug.Trace("[JurassicAI] ExportState error: " .. tostring(err))
        end
    end
end

-----------------------------------------------------------------------
-- State Reading Helpers (Eye)
-----------------------------------------------------------------------
JurassicAIBridge._ReadEntityPosition = function(self, nEntityID)
    return _SafeCall(function()
        if api.transform and api.transform.GetTransform then
            local t = api.transform.GetTransform(nEntityID)
            if t and t.GetPos then
                local v = t:GetPos()
                if v then
                    return {
                        x = tonumber(v:GetX() or v.x) or 0,
                        y = tonumber(v:GetY() or v.y) or 0,
                        z = tonumber(v:GetZ() or v.z) or 0,
                    }
                end
            end
        end
        return nil
    end)
end

JurassicAIBridge._ReadDinosaurs = function(self)
    local result = {}
    if not self._tWorldAPIs or not self._tWorldAPIs.dinosaurs then
        result.__is_empty_array = true
        return result
    end
    local dinoAPI = self._tWorldAPIs.dinosaurs
    local tDinoIDs = _SafeCall(function() return dinoAPI:GetDinosaurs() end)
    if type(tDinoIDs) ~= "table" or #tDinoIDs == 0 then
        result.__is_empty_array = true
        return result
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

    if #result == 0 then result.__is_empty_array = true end
    return result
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

JurassicAIBridge._ReadSheltersOpen = function(self)
    if not self._tWorldAPIs or not self._tWorldAPIs.building then
        return nil
    end
    local ok, bAllOpened, bAllClosed = pcall(function()
        return self._tWorldAPIs.building:GetAllVisitorSheltersPlayerOpenedOrClosed()
    end)
    if not ok then return nil end
    -- When 0 shelters exist in the park, both flags can be true (vacuous truth)
    if bAllOpened and bAllClosed then return nil end
    return bAllOpened == true
end

JurassicAIBridge._ExportState = function(self)
    if not self._tWorldAPIs then
        self._tWorldAPIs = _SafeCall(api.world.GetWorldAPIs)
    end
    self._nSeq = self._nSeq + 1

    local nCash = 0
    if self._tWorldAPIs and self._tWorldAPIs.money then
        nCash = tonumber(_SafeCall(function() return self._tWorldAPIs.money:GetCash() end)) or 0
    end

    local tSnapshot = {
        schema_version = SCHEMA_VERSION,
        seq            = self._nSeq,
        timestamp_ms   = _GetPerfMs(),
        game_time_sec  = self._nGameTime,
        island_id      = _SafeCall(api.world.GetCurrent),
        park = {
            cash          = nCash,
            shelters_open = self:_ReadSheltersOpen(),
        },
        weather   = self:_ReadWeather(),
        dinosaurs = self:_ReadDinosaurs(),
    }

    api.debug.Trace("[JURASSIC_AI_STATE] " .. _EncodeJson(tSnapshot))
end

-----------------------------------------------------------------------
-- Command Polling & Execution (Hand)
-----------------------------------------------------------------------
JurassicAIBridge._ExecuteCommand = function(self, cmd)
    local sType  = tostring(cmd.type or "")
    local params = (type(cmd.params) == "table") and cmd.params or {}
    local apis   = self._tWorldAPIs

    if sType == "ping" then
        return "ok", nil, "pong from JWE1 (" .. tostring(_SafeCall(api.world.GetCurrent)) .. ")"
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

    -- 4. Hatchery Incubate / Release (Phase 3, verified from components.hatchery.lua.bin)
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

    -- 5. Build / Fence Placement (Phase 3 exploration: safely reports civileng/building status until C++ transform args are calibrated)
    if sType == "build_place" or sType == "fence_place" then
        local hasBuilding = (apis.building ~= nil)
        local hasCivilEng = (apis.civileng ~= nil)
        return "unsupported", "BUILD_API_CALIBRATION_PENDING",
            "Placement command received (building=" .. tostring(hasBuilding) .. ", civileng=" .. tostring(hasCivilEng) .. "); requires live BuildFoundation/BuildConnection C++ struct calibration"
    end

    return "unsupported", "UNKNOWN_COMMAND", "Unsupported command type: " .. sType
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

    local results = {}
    local tCommands = (type(tBatch.commands) == "table") and tBatch.commands or {}
    for _, cmd in ipairs(tCommands) do
        local sCmdId = tostring(cmd.cmd_id or "unknown")
        local status, errCode, msg = self:_ExecuteCommand(cmd)
        results[#results + 1] = {
            cmd_id     = sCmdId,
            status     = status,
            error_code = errCode,
            message    = msg,
        }
    end
    if #results == 0 then results.__is_empty_array = true end

    local tAck = {
        schema_version  = SCHEMA_VERSION,
        kind            = "command_ack",
        batch_id        = sBatchId,
        processed_at_ms = _GetPerfMs(),
        results         = results,
    }
    api.debug.Trace("[JURASSIC_AI_ACK] " .. _EncodeJson(tAck))
end

Mutators.VerifyManagerModule(JurassicAIBridge)
