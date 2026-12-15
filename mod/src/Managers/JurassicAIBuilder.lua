-----------------------------------------------------------------------
--  @file   Managers/JurassicAIBuilder.lua
--  @brief  Jurassic-ai Phase 5 non-blocking async auto-builder for JWE1 1.12.4.
--
--  Implements frame-driven tick state machines (ZERO coroutine.yield)
--  serialized behind `not api.undo.IsBusy()` for:
--    1. build_place    (BuildFoundation + SnapAndHeightSample + Flatten)
--    2. gate_place     (BuildFoundation + FindBestBuildFoundationSetup)
--    3. fence_place    (JunctionFoundation + ConnectionFoundation on "Wall")
--    4. network_place  (JunctionFoundation + ConnectionFoundation on Wall/Path/Power/Monorail/Gyro/Tour)
--    5. demolish       (BuildDestroyChanges + DestroyFoundation/BuildReplacementFoundation)
--    6. terrain_brush  (HybridTerrain forest/shrub/clear_forest/water/remove_water/flatten/smooth/paint_*)
--
--  All Cobra / JWE1 1.12.4 APIs verified in docs/research/01_auto_build.md.
-----------------------------------------------------------------------
local global   = _G
local api      = global.api
local pairs    = global.pairs
local ipairs   = global.ipairs
local next     = global.next
local type     = global.type
local tostring = global.tostring
local tonumber = global.tonumber
local pcall    = global.pcall
local string   = global.string
local math     = global.math
local table    = global.table

local JurassicAIBuilder = module(...)

local UNDO_BUSY_TIMEOUT_SEC   = 3.0
local INSTANTIATE_TIMEOUT_SEC = 5.0
local PREVIEW_TIMEOUT_SEC     = 5.0
local FINALIZE_TIMEOUT_SEC    = 5.0
local MAX_VALIDATE_TICKS      = 200

local DEFAULT_SNAP_RANGE_M     = 12
local DEFAULT_GRADIENT_DEG     = 25
local DEFAULT_FLATTEN_MARGIN_M = 60

local NETWORK_SNAP_RADIUS = {
    Wall     = 4,
    Path     = 2,
    Power    = 8,
    Monorail = 2,
    Gyro     = 2,
    Tour     = 2,
}

local NETWORK_DEFAULT_WIDTH = {
    Wall     = 1.0,
    Path     = 12.0,
    Power    = 1.0,
    Monorail = 4.0,
    Gyro     = 4.0,
    Tour     = 4.0,
}

local NETWORK_DEFAULT_ELEMENT = {
    Wall     = "WireElement",
    Path     = "FlatFancyPathElement",
    Power    = "PylonElement",
    Monorail = "MonorailTrackElement",
    Gyro     = "GyroTrackElement",
    Tour     = "TourTrackElement",
}

local VALID_NETWORKS = {
    Wall     = true,
    Path     = true,
    Power    = true,
    Monorail = true,
    Gyro     = true,
    Tour     = true,
}

local ASYNC_COMMANDS = {
    build_place   = true,
    gate_place    = true,
    fence_place   = true,
    network_place = true,
    demolish      = true,
    terrain_brush = true,
}

local VALID_BRUSH_TYPES = {
    forest       = true,
    shrub        = true,
    clear_forest = true,
    water        = true,
    remove_water = true,
    flatten      = true,
    smooth       = true,
    paint_sand   = true,
    paint_rock   = true,
    paint_dirt   = true,
    paint_grass  = true,
}

-----------------------------------------------------------------------
-- Safe Helpers
-----------------------------------------------------------------------
local function _SafeCall(fn, ...)
    local ok, res = pcall(fn, ...)
    if ok then return res, nil end
    return nil, tostring(res)
end

local function _TryRequire(sModule)
    local ok, mod = pcall(global.require, sModule)
    if ok then return mod end
    return nil
end

local function _DestroyTempEntities(tEntities)
    if type(tEntities) ~= "table" then return end
    if not api or not api.entity or not api.entity.DestroyEntity then return end
    for i = #tEntities, 1, -1 do
        local ent = tEntities[i]
        if ent ~= nil then
            pcall(function()
                api.entity.DestroyEntity(ent)
            end)
        end
        tEntities[i] = nil
    end
end

local function _ReadVec3Coords(v)
    if not v then return nil, nil, nil end
    local ok, x, y, z = pcall(function()
        return tonumber((v.GetX and v:GetX()) or v.x),
               tonumber((v.GetY and v:GetY()) or v.y),
               tonumber((v.GetZ and v:GetZ()) or v.z)
    end)
    if ok and x and y and z then
        return x, y, z
    end
    return nil, nil, nil
end

local function _Vec3ToTable(v)
    local x, y, z = _ReadVec3Coords(v)
    if x and y and z then
        return { x = x, y = y, z = z }
    end
    return nil
end

-- Transform a world-space XZ tangent vector into a junction's local XZ space
-- using the conjugate of the junction's orientation quaternion.
local function _WorldXZToLocalVec2(Vector2, transQ, wx, wz)
    local lx, lz = wx, wz
    if transQ and transQ.GetOr then
        local ok, rx, rz = pcall(function()
            local q = transQ:GetOr()
            if not q or not q.GetX then return wx, wz end
            local qx = -(tonumber(q:GetX()) or 0)
            local qy = -(tonumber(q:GetY()) or 0)
            local qz = -(tonumber(q:GetZ()) or 0)
            local qw = tonumber(q:GetW()) or 1
            -- Rotate vector v = (wx, 0, wz) by quaternion (qx, qy, qz, qw)
            local tx = 2.0 * (qy * wz)
            local ty = 2.0 * (qz * wx - qx * wz)
            local tz = 2.0 * (-qy * wx)
            local outX = wx + qw * tx + (qy * tz - qz * ty)
            local outZ = wz + qw * tz + (qx * ty - qy * tx)
            return outX, outZ
        end)
        if ok and rx and rz then
            lx, lz = rx, rz
        end
    end
    -- C++ asserts StartControlOffset ~= Vector2.Zero and EndControlOffset ~= Vector2.Zero
    if (lx * lx + lz * lz) < 1e-6 then
        lx = 1.0
        lz = 0.0
    end
    return Vector2:new(lx, lz)
end

local function _FormatTrueKeys(t)
    if type(t) ~= "table" then return "" end
    local keys = {}
    for k, v in pairs(t) do
        if v == true then keys[#keys + 1] = tostring(k) end
    end
    table.sort(keys)
    return #keys > 0 and (" [" .. table.concat(keys, ",") .. "]") or ""
end

-- Map verified JWE1 GetCommitFailReasons() table keys to structured Phase 5 error codes.
local function _MapFailReasons(tReasons)
    if type(tReasons) ~= "table" then
        return "BUILD_FAILED", "Preview validation failed (no fail reasons returned)"
    end
    local detail = _FormatTrueKeys(tReasons)
    if tReasons.bTooExpensive then
        return "TOO_EXPENSIVE", "Insufficient cash for placement" .. detail
    end
    if tReasons.bOutsidePlayableArea then
        return "OUTSIDE_PLAYABLE_AREA", "Placement is outside playable park area" .. detail
    end
    if tReasons.bObstructed then
        return "OBSTRUCTED", "Placement is obstructed by existing object or building" .. detail
    end
    if tReasons.bCantFlattenTerrain or tReasons.bCantFlattenConstrainedTerrain or tReasons.bBuildingConstraints then
        return "CANT_FLATTEN_TERRAIN", "Terrain cannot be flattened within gradient or foundation constraints" .. detail
    end
    if tReasons.bInWater or tReasons.bNotInWater then
        return "IN_WATER", "Placement conflicts with water constraint" .. detail
    end
    if tReasons.bAreaUnsafe then
        return "AREA_UNSAFE", "Placement area is unsafe (too close to dinosaur)" .. detail
    end
    if tReasons.bMustJoinToExistingPath or tReasons.bMustJoinToExistingTrack or tReasons.bTrackNotLegal then
        return "OBSTRUCTED", "Placement violates network or track connectivity constraint" .. detail
    end
    if tReasons.bTutorialPlacementInvalid or tReasons.bTutorialRotationInvalid then
        return "BUILD_FAILED", "Placement blocked by tutorial constraint" .. detail
    end
    return "BUILD_FAILED", "Preview rejected by C++ foundation validator" .. detail
end

-- Query Paths/GetIdentBuildData(sIdent) via api.database if available.
local function _LookupPathElementData(sIdent)
    if type(sIdent) ~= "string" or #sIdent == 0 then
        return nil, nil, nil
    end
    if not api or not api.database or not api.database.GetPreparedStatementInstance then
        return nil, nil, nil
    end
    local ok, sNet, sElem, nWidth = pcall(function()
        local ps = api.database.GetPreparedStatementInstance("Paths", "GetIdentBuildData")
        if not ps then return nil, nil, nil end
        api.database.BindParameter(ps, 1, sIdent)
        api.database.BindComplete(ps)
        api.database.Step(ps)
        if api.database.IsReadyForResult(ps) then
            local col1 = api.database.GetResultColumn(ps, 1)
            local col2 = api.database.GetResultColumn(ps, 2)
            local col3 = api.database.GetResultColumn(ps, 3)
            return col1, col2, tonumber(col3)
        end
        return nil, nil, nil
    end)
    if ok then
        return sNet, sElem, nWidth
    end
    return nil, nil, nil
end

-----------------------------------------------------------------------
-- Public Static Check
-----------------------------------------------------------------------
JurassicAIBuilder.IsAsyncCommand = function(sCmdType)
    return ASYNC_COMMANDS[tostring(sCmdType or "")] == true
end

-----------------------------------------------------------------------
-- Builder Instance Construction & Lifecycle
-----------------------------------------------------------------------
JurassicAIBuilder.New = function()
    local self = {
        _queue     = {},
        _activeJob = nil,
        _Vector2   = nil,
        _Vector3   = nil,
        _Quaternion = nil,
        _TransformQ = nil,
    }
    global.setmetatable(self, { __index = JurassicAIBuilder })
    self:_EnsureMathTypes()
    return self
end

JurassicAIBuilder._EnsureMathTypes = function(self)
    if not self._Vector2    then self._Vector2    = _TryRequire("Vector2") end
    if not self._Vector3    then self._Vector3    = _TryRequire("Vector3") end
    if not self._Quaternion then self._Quaternion = _TryRequire("Quaternion") end
    if not self._TransformQ then self._TransformQ = _TryRequire("TransformQ") end
    return self._Vector2 ~= nil
       and self._Vector3 ~= nil
       and self._Quaternion ~= nil
       and self._TransformQ ~= nil
end

JurassicAIBuilder.IsBusy = function(self)
    return self._activeJob ~= nil or #self._queue > 0
end

JurassicAIBuilder.GetQueueLength = function(self)
    return #self._queue + (self._activeJob and 1 or 0)
end

JurassicAIBuilder.Enqueue = function(self, sBatchId, sCmdId, sCmdType, tParams)
    local job = {
        batch_id       = tostring(sBatchId or ""),
        cmd_id         = tostring(sCmdId or "unknown"),
        cmd_type       = tostring(sCmdType or ""),
        params         = (type(tParams) == "table") and tParams or {},
        state          = "WAIT_UNDO_FREE",
        stateTime      = 0.0,
        validateTicks  = 0,
        tempEntities   = {},
        previewActive  = false,
        canAdaptReset  = false,
        failStatus     = nil,
        failCode       = nil,
        failMsg        = nil,
    }
    self._queue[#self._queue + 1] = job
    return true
end

JurassicAIBuilder.Shutdown = function(self, worldAPIs)
    if self._activeJob then
        local job = self._activeJob
        self._activeJob = nil
        if job.previewActive and job.undoPreview ~= nil and api and api.undo and api.undo.AbandonPreview then
            pcall(function() api.undo.AbandonPreview(job.undoPreview) end)
        else
            _DestroyTempEntities(job.tempEntities)
        end
        if job.canAdaptReset and worldAPIs and worldAPIs.civileng and worldAPIs.civileng.SetCanAdaptNetworks then
            pcall(function() worldAPIs.civileng:SetCanAdaptNetworks(false) end)
        end
    end
    self._queue = {}
end

-----------------------------------------------------------------------
-- Internal Job Completion & Failure Helpers
-----------------------------------------------------------------------
JurassicAIBuilder._FinishJob = function(self, job, worldAPIs, onComplete, status, errCode, msg, entityId, actualPos)
    if job.canAdaptReset and worldAPIs and worldAPIs.civileng and worldAPIs.civileng.SetCanAdaptNetworks then
        pcall(function() worldAPIs.civileng:SetCanAdaptNetworks(false) end)
        job.canAdaptReset = false
    end
    self._activeJob = nil
    if type(onComplete) == "function" then
        pcall(onComplete, job.batch_id, job.cmd_id, status, errCode, msg, entityId, actualPos)
    end
end

JurassicAIBuilder._BeginCancelOrFail = function(self, job, worldAPIs, onComplete, status, errCode, msg)
    job.failStatus = status
    job.failCode   = errCode
    job.failMsg    = msg

    if job.previewActive and job.undoPreview ~= nil and api and api.undo and api.undo.CancelPreview then
        local okC, cancelToken = pcall(function()
            return api.undo.CancelPreview(job.undoPreview)
        end)
        job.previewActive = false
        if okC and cancelToken ~= nil then
            job.cancelToken = cancelToken
            job.state       = "WAIT_CANCEL"
            job.stateTime   = 0.0
            return
        end
        if api.undo.AbandonPreview then
            pcall(function() api.undo.AbandonPreview(job.undoPreview) end)
        end
        job.undoPreview = nil
    end

    _DestroyTempEntities(job.tempEntities)
    self:_FinishJob(job, worldAPIs, onComplete, status, errCode, msg)
end

JurassicAIBuilder._SampleTerrainY = function(self, worldAPIs, x, yParam, z)
    local y = tonumber(yParam)
    if y ~= nil and y ~= 0 then
        return y
    end
    if worldAPIs and worldAPIs.gameterrain and worldAPIs.gameterrain.GetTerrainHeight and self._Vector3 then
        local sampled = _SafeCall(function()
            return worldAPIs.gameterrain:GetTerrainHeight(self._Vector3:new(x, 0, z))
        end)
        if tonumber(sampled) then
            return tonumber(sampled)
        end
    end
    return 0.0
end

-----------------------------------------------------------------------
-- Step 1: Validate & Begin Job (INSTANTIATE or PREPARE_PREVIEW)
-----------------------------------------------------------------------
JurassicAIBuilder._StartBuildPlace = function(self, job, worldAPIs, onComplete, sDefaultBuilding)
    local params = job.params
    local sBuilding = tostring(params.building_type or "")
    if #sBuilding == 0 and type(sDefaultBuilding) == "string" and #sDefaultBuilding > 0 then
        sBuilding = sDefaultBuilding
    end
    if #sBuilding == 0 then
        self:_FinishJob(job, worldAPIs, onComplete, "rejected", "INVALID_BUILDING_TYPE", "Missing building_type")
        return
    end
    local pos = params.position
    if type(pos) ~= "table" or tonumber(pos.x) == nil or tonumber(pos.z) == nil then
        self:_FinishJob(job, worldAPIs, onComplete, "rejected", "INVALID_POSITION", "Missing position {x, z}")
        return
    end
    if not worldAPIs.building or not worldAPIs.civileng or not worldAPIs.editors or not worldAPIs.gameterrain then
        self:_FinishJob(job, worldAPIs, onComplete, "unsupported", "NO_BUILD_APIS", "building/civileng/editors/gameterrain unavailable")
        return
    end
    if not api or not api.entity or not api.transform or not api.undo then
        self:_FinishJob(job, worldAPIs, onComplete, "unsupported", "NO_ENGINE_APIS", "api.entity/transform/undo unavailable")
        return
    end

    local x = tonumber(pos.x)
    local z = tonumber(pos.z)
    local y = self:_SampleTerrainY(worldAPIs, x, pos.y, z)
    local rotDeg = tonumber(params.rotation_deg) or 0.0
    local yawRad = math.rad(rotDeg)

    local transQ, qErr = _SafeCall(function()
        local qRot = self._Quaternion.FromAxisAngle(self._Vector3.YAxis, yawRad)
        local vPos = self._Vector3:new(x, y, z)
        return self._TransformQ.FromOrPos(qRot, vPos)
    end)
    if not transQ then
        self:_FinishJob(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "Failed to construct TransformQ: " .. tostring(qErr))
        return
    end

    local token, tokErr = _SafeCall(function()
        return api.entity.CreateRequestCompletionToken()
    end)
    if not token then
        self:_FinishJob(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "CreateRequestCompletionToken failed: " .. tostring(tokErr))
        return
    end

    local ent, instErr = _SafeCall(function()
        return worldAPIs.building:InstantiateBuilding(sBuilding, transQ, token)
    end)
    if not ent then
        self:_FinishJob(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "InstantiateBuilding(" .. sBuilding .. ") failed: " .. tostring(instErr))
        return
    end

    job.sBuilding         = sBuilding
    job.transQ            = transQ
    job.buildingEntity    = ent
    job.bFlatten          = (params.flatten ~= false)
    job.completionToken   = token
    job.tempEntities[#job.tempEntities + 1] = ent
    job.state             = "WAIT_INSTANTIATE"
    job.stateTime         = 0.0
end

JurassicAIBuilder._StartDemolish = function(self, job, worldAPIs, onComplete)
    local params = job.params
    local nTarget = tonumber(params.target_id)
    if not nTarget then
        self:_FinishJob(job, worldAPIs, onComplete, "rejected", "INVALID_TARGET", "Missing numeric target_id")
        return
    end
    if not worldAPIs.civileng or not worldAPIs.civileng.BuildDestroyChanges or not worldAPIs.editors then
        self:_FinishJob(job, worldAPIs, onComplete, "unsupported", "NO_DEMOLISH_APIS", "civileng:BuildDestroyChanges or editors unavailable")
        return
    end
    if not api or not api.entity or not api.undo then
        self:_FinishJob(job, worldAPIs, onComplete, "unsupported", "NO_ENGINE_APIS", "api.entity or api.undo unavailable")
        return
    end

    if worldAPIs.building and worldAPIs.building.IsBuilding and worldAPIs.building.CanDeleteBuilding then
        local bIsBldg = _SafeCall(function() return worldAPIs.building:IsBuilding(nTarget) end) == true
        if bIsBldg then
            local bCanDel = _SafeCall(function() return worldAPIs.building:CanDeleteBuilding(nTarget) end) == true
            if not bCanDel then
                self:_FinishJob(job, worldAPIs, onComplete, "rejected", "CANNOT_DELETE_BUILDING", "Building cannot be deleted: " .. tostring(nTarget))
                return
            end
        end
    end

    local targetPos = nil
    if api.transform and api.transform.CalculateWorldPosition then
        local vPos = _SafeCall(function() return api.transform.CalculateWorldPosition(nTarget) end)
        targetPos = _Vec3ToTable(vPos)
    end

    local token, tokErr = _SafeCall(function()
        return api.entity.CreateRequestCompletionToken()
    end)
    if not token then
        self:_FinishJob(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "CreateRequestCompletionToken failed: " .. tostring(tokErr))
        return
    end

    local tChanges, chErr = _SafeCall(function()
        return worldAPIs.civileng:BuildDestroyChanges(nTarget, token)
    end)
    if not tChanges then
        self:_FinishJob(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "BuildDestroyChanges failed: " .. tostring(chErr))
        return
    end

    job.targetId        = nTarget
    job.targetPos       = targetPos
    job.destroyChanges  = tChanges
    job.completionToken = token
    job.state           = "WAIT_INSTANTIATE"
    job.stateTime       = 0.0
end

JurassicAIBuilder._StartNetworkPlace = function(self, job, worldAPIs, onComplete)
    local params = job.params
    local sNetwork = params.network
    if sNetwork == nil or tostring(sNetwork) == "" then
        sNetwork = "Wall"
    else
        sNetwork = tostring(sNetwork)
    end

    local sRawElem = params.element_type or params.fence_type
    if type(sRawElem) ~= "string" or #sRawElem == 0 then
        sRawElem = NETWORK_DEFAULT_ELEMENT[sNetwork]
    end
    if type(sRawElem) ~= "string" or #sRawElem == 0 then
        self:_FinishJob(job, worldAPIs, onComplete, "rejected", "INVALID_ELEMENT_TYPE", "Missing fence_type or element_type")
        return
    end

    local startPos = params.start
    local endPos   = params["end"]
    if type(startPos) ~= "table" or tonumber(startPos.x) == nil or tonumber(startPos.z) == nil then
        self:_FinishJob(job, worldAPIs, onComplete, "rejected", "INVALID_POSITION", "Missing start {x, z}")
        return
    end
    if type(endPos) ~= "table" or tonumber(endPos.x) == nil or tonumber(endPos.z) == nil then
        self:_FinishJob(job, worldAPIs, onComplete, "rejected", "INVALID_POSITION", "Missing end {x, z}")
        return
    end

    if not worldAPIs.civileng or not worldAPIs.editors or not worldAPIs.gameterrain then
        self:_FinishJob(job, worldAPIs, onComplete, "unsupported", "NO_NETWORK_APIS", "civileng/editors/gameterrain unavailable")
        return
    end
    if not api or not api.entity or not api.transform or not api.undo then
        self:_FinishJob(job, worldAPIs, onComplete, "unsupported", "NO_ENGINE_APIS", "api.entity/transform/undo unavailable")
        return
    end

    -- Resolve exact element & width from Paths DB if available
    local dbNet, dbElem, dbWidth = _LookupPathElementData(sRawElem)
    if (params.network == nil or params.network == "") and type(dbNet) == "string" and #dbNet > 0 then
        sNetwork = dbNet
    end
    if not VALID_NETWORKS[sNetwork] then
        self:_FinishJob(job, worldAPIs, onComplete, "rejected", "INVALID_NETWORK", "Unsupported network: " .. tostring(sNetwork))
        return
    end
    local sElement = (type(dbElem) == "string" and #dbElem > 0) and dbElem or sRawElem
    local nWidth   = (dbWidth and dbWidth > 0) and dbWidth or (NETWORK_DEFAULT_WIDTH[sNetwork] or 1.0)

    local civileng = worldAPIs.civileng
    local eNetwork, netErr = _SafeCall(function()
        return civileng:GetNetworkEntity(sNetwork)
    end)
    if not eNetwork then
        self:_FinishJob(job, worldAPIs, onComplete, "rejected", "INVALID_NETWORK", "GetNetworkEntity(" .. sNetwork .. ") failed: " .. tostring(netErr))
        return
    end

    local sx = tonumber(startPos.x)
    local sz = tonumber(startPos.z)
    local sy = self:_SampleTerrainY(worldAPIs, sx, startPos.y, sz)

    local ex = tonumber(endPos.x)
    local ez = tonumber(endPos.z)
    local ey = self:_SampleTerrainY(worldAPIs, ex, endPos.y, ez)

    local nSnapRadius = NETWORK_SNAP_RADIUS[sNetwork] or 4
    local qIdent = _SafeCall(function()
        return self._Quaternion.FromAxisAngle(self._Vector3.YAxis, 0.0)
    end)
    if not qIdent then
        self:_FinishJob(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "Failed to construct identity Quaternion")
        return
    end

    -- Snap start & end to existing junctions if within SnapRadius
    local startJunc, endJunc = nil, nil
    local needStartJunc, needEndJunc = true, true
    local startTransQ, endTransQ = nil, nil

    local fromBldg = tonumber(params.from_building_id)
    if fromBldg and sNetwork == "Path" and civileng.FindAutoBuildFromJunction then
        local autoJunc = _SafeCall(function()
            return civileng:FindAutoBuildFromJunction(fromBldg)
        end)
        if autoJunc ~= nil then
            startJunc     = autoJunc
            needStartJunc = false
            startTransQ   = _SafeCall(function() return api.transform.CalculateWorldTransform(autoJunc) end)
        end
    end

    if not startJunc then
        local nStartSnap = (fromBldg and sNetwork == "Path") and 32 or nSnapRadius
        local okS, snapSQ, snapSEnt, snapSType = pcall(function()
            return civileng:SnapToNetwork(eNetwork, self._Vector3:new(sx, sy, sz), nStartSnap, 1, 0, 0)
        end)
        if okS and snapSEnt ~= nil and snapSType == civileng.InstanceType_Junction then
            startJunc     = snapSEnt
            needStartJunc = false
            startTransQ   = snapSQ or _SafeCall(function() return api.transform.CalculateWorldTransform(snapSEnt) end)
            if fromBldg then
                local jx, _, jz = _ReadVec3Coords(_SafeCall(function() return startTransQ:GetPos() end))
                api.debug.Trace("[JAI_BUILDER] from_building_id=" .. tostring(fromBldg) .. " snapped to junc=" .. tostring(snapSEnt) .. " pos=(" .. tostring(jx) .. "," .. tostring(jz) .. ")")
            end
        end
    end
    if not startTransQ then
        startTransQ = _SafeCall(function()
            return self._TransformQ.FromOrPos(qIdent, self._Vector3:new(sx, sy, sz))
        end)
    end

    local okE, snapEQ, snapEEnt, snapEType = pcall(function()
        return civileng:SnapToNetwork(eNetwork, self._Vector3:new(ex, ey, ez), nSnapRadius, 1, 0, 0)
    end)
    if okE and snapEEnt ~= nil and snapEType == civileng.InstanceType_Junction and snapEEnt ~= startJunc then
        endJunc     = snapEEnt
        needEndJunc = false
        endTransQ   = snapEQ or _SafeCall(function() return api.transform.CalculateWorldTransform(snapEEnt) end)
    end
    if not endTransQ then
        endTransQ = _SafeCall(function()
            return self._TransformQ.FromOrPos(qIdent, self._Vector3:new(ex, ey, ez))
        end)
    end

    if not startTransQ or not endTransQ then
        self:_FinishJob(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "Failed to construct endpoint TransformQ")
        return
    end

    -- Compute non-zero Vector2 control offsets in each junction's local XZ space
    local p1x, _, p1z = _ReadVec3Coords(_SafeCall(function() return startTransQ:GetPos() end))
    local p2x, _, p2z = _ReadVec3Coords(_SafeCall(function() return endTransQ:GetPos() end))
    p1x, p1z = p1x or sx, p1z or sz
    p2x, p2z = p2x or ex, p2z or ez

    local dx = p2x - p1x
    local dz = p2z - p1z
    local dist = math.sqrt(dx * dx + dz * dz)
    if dist < 1.0 then
        self:_FinishJob(job, worldAPIs, onComplete, "rejected", "INVALID_SEGMENT_LENGTH", "Network segment endpoints are too close (< 1m)")
        return
    end

    local ux = dx / dist
    local uz = dz / dist
    local ctrlLen = math.max(0.5, dist / 3.0)

    local startCtrl, endCtrl
    local pStartCtrl = params.start_ctrl
    local pEndCtrl   = params.end_ctrl
    if type(pStartCtrl) == "table" and tonumber(pStartCtrl.x) ~= nil and tonumber(pStartCtrl.z) ~= nil
        and type(pEndCtrl) == "table" and tonumber(pEndCtrl.x) ~= nil and tonumber(pEndCtrl.z) ~= nil then
        startCtrl = _WorldXZToLocalVec2(self._Vector2, startTransQ, tonumber(pStartCtrl.x), tonumber(pStartCtrl.z))
        endCtrl   = _WorldXZToLocalVec2(self._Vector2, endTransQ, tonumber(pEndCtrl.x), tonumber(pEndCtrl.z))
    else
        local nCurveOffset = tonumber(params.curve_offset_m) or 0.0
        local bulge = 0.0
        if nCurveOffset ~= 0.0 and sNetwork ~= "Power" then
            -- Cubic Bezier midpoint bulge at t=0.5 is (3/4)*beta along perpendicular (-uz, ux)
            bulge = (4.0 / 3.0) * nCurveOffset
        end
        local swx = ux * ctrlLen + (-uz) * bulge
        local swz = uz * ctrlLen + ux * bulge
        local ewx = -ux * ctrlLen + (-uz) * bulge
        local ewz = -uz * ctrlLen + ux * bulge
        startCtrl = _WorldXZToLocalVec2(self._Vector2, startTransQ, swx, swz)
        endCtrl   = _WorldXZToLocalVec2(self._Vector2, endTransQ, ewx, ewz)
    end

    job.sNetwork       = sNetwork
    job.sElement       = sElement
    job.nWidth         = nWidth
    job.eNetwork       = eNetwork
    job.startJunc      = startJunc
    job.endJunc        = endJunc
    job.needStartJunc  = needStartJunc
    job.needEndJunc    = needEndJunc
    job.startTransQ    = startTransQ
    job.endTransQ      = endTransQ
    job.startCtrl      = startCtrl
    job.endCtrl        = endCtrl
    job.didFlattenPass = false

    -- Match JWE1 BuildJunction -> BuildJunctionAndConnection:
    -- Instantiate startJunc FIRST and wait until HaveRequestsCompleted(token1)
    -- before instantiating ConnectionFoundation referencing StartEntity = startJunc.
    if needStartJunc then
        local token1, tokErr = _SafeCall(function()
            return api.entity.CreateRequestCompletionToken()
        end)
        if not token1 then
            self:_FinishJob(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "CreateRequestCompletionToken failed: " .. tostring(tokErr))
            return
        end
        local ent, err = _SafeCall(function()
            return api.entity.InstantiatePrefab("JunctionFoundation", nil, token1, startTransQ, eNetwork, false, {
                Network = eNetwork,
                Element = sElement,
                Radius  = 0.5 * nWidth,
            })
        end)
        if not ent then
            self:_BeginCancelOrFail(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "InstantiatePrefab(start JunctionFoundation) failed: " .. tostring(err))
            return
        end
        job.startJunc       = ent
        job.completionToken = token1
        job.tempEntities[#job.tempEntities + 1] = ent
        job.state           = "WAIT_INSTANTIATE_START_JUNC"
        job.stateTime       = 0.0
        return
    end

    self:_InstantiateNetworkEndAndConn(job, worldAPIs, onComplete)
end

JurassicAIBuilder._InstantiateNetworkEndAndConn = function(self, job, worldAPIs, onComplete)
    local token2, tokErr = _SafeCall(function()
        return api.entity.CreateRequestCompletionToken()
    end)
    if not token2 then
        self:_BeginCancelOrFail(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "CreateRequestCompletionToken failed: " .. tostring(tokErr))
        return
    end

    if job.needEndJunc then
        local ent, err = _SafeCall(function()
            return api.entity.InstantiatePrefab("JunctionFoundation", nil, token2, job.endTransQ, job.eNetwork, false, {
                Network = job.eNetwork,
                Element = job.sElement,
                Radius  = 0.5 * job.nWidth,
            })
        end)
        if not ent then
            self:_BeginCancelOrFail(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "InstantiatePrefab(end JunctionFoundation) failed: " .. tostring(err))
            return
        end
        job.endJunc = ent
        job.tempEntities[#job.tempEntities + 1] = ent
    end

    local connEnt, connErr = _SafeCall(function()
        return api.entity.InstantiatePrefab("ConnectionFoundation", nil, token2, job.endTransQ, job.eNetwork, false, {
            Network            = job.eNetwork,
            Element            = job.sElement,
            Width              = job.nWidth,
            StartEntity        = job.startJunc,
            EndEntity          = job.endJunc,
            StartControlOffset = job.startCtrl,
            EndControlOffset   = job.endCtrl,
        })
    end)
    if not connEnt then
        self:_BeginCancelOrFail(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "InstantiatePrefab(ConnectionFoundation) failed: " .. tostring(connErr))
        return
    end
    job.tempEntities[#job.tempEntities + 1] = connEnt
    job.connEntity      = connEnt
    job.completionToken = token2
    job.state           = "WAIT_INSTANTIATE"
    job.stateTime       = 0.0
end

JurassicAIBuilder._StartTerrainBrush = function(self, job, worldAPIs, onComplete)
    local params = job.params
    local sBrush = tostring(params.brush_type or "")
    if not VALID_BRUSH_TYPES[sBrush] then
        self:_FinishJob(job, worldAPIs, onComplete, "rejected", "INVALID_BRUSH_TYPE", "Unsupported brush_type: " .. sBrush)
        return
    end
    local pos = params.position
    if type(pos) ~= "table" or tonumber(pos.x) == nil or tonumber(pos.z) == nil then
        self:_FinishJob(job, worldAPIs, onComplete, "rejected", "INVALID_POSITION", "Missing position {x, z}")
        return
    end
    if not worldAPIs.gameterrain or not worldAPIs.editors or not api or not api.undo then
        self:_FinishJob(job, worldAPIs, onComplete, "unsupported", "NO_TERRAIN_APIS", "gameterrain/editors/undo unavailable")
        return
    end

    local x = tonumber(pos.x)
    local z = tonumber(pos.z)
    local radius = math.max(1.0, math.min(100.0, tonumber(params.radius) or 15.0))
    local strength = math.max(0.05, math.min(1.0, tonumber(params.strength) or 0.5))

    local gt = worldAPIs.gameterrain
    local terrainID = _SafeCall(function() return gt:GetPrimaryHybridTerrainEntityID() end)
    local groundY = self:_SampleTerrainY(worldAPIs, x, nil, z)

    -- Match TerrainEditMode.BlockEditIfNearVehicle safety check
    if api.spatial and api.spatial.SphereQuery and api.spatial.Flag_Vehicle then
        local tVehicles = _SafeCall(function()
            return api.spatial.SphereQuery(self._Vector3:new(x, groundY, z), radius, api.spatial.Flag_Vehicle)
        end)
        if type(tVehicles) == "table" and #tVehicles > 0 then
            self:_FinishJob(job, worldAPIs, onComplete, "rejected", "OBSTRUCTED", "Vehicle inside terrain brush radius")
            return
        end
    end

    local hierarchy, hErr = _SafeCall(function()
        return worldAPIs.editors:CreateUndoOperationsHierarchy()
    end)
    if not hierarchy then
        self:_FinishJob(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "CreateUndoOperationsHierarchy failed: " .. tostring(hErr))
        return
    end

    local changeList, clErr = _SafeCall(function()
        return hierarchy:GetFullUndoChangeList()
    end)
    local terrainEditOp, opErr = _SafeCall(function()
        return hierarchy:GetTerrainEditOperation()
    end)
    local hybridChangeList, hybErr = _SafeCall(function()
        return gt:CreateHybridTerrainChangeList()
    end)
    if not changeList or not terrainEditOp or not hybridChangeList then
        self:_FinishJob(job, worldAPIs, onComplete, "error", "BUILD_FAILED",
            "Terrain changelist init failed: " .. tostring(clErr or opErr or hybErr))
        return
    end

    local _, setHybErr = _SafeCall(function()
        gt:SetHybridTerrainChangeList(terrainEditOp, hybridChangeList)
    end)
    if setHybErr then
        self:_FinishJob(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "SetHybridTerrainChangeList failed: " .. tostring(setHybErr))
        return
    end

    local vPosXZ = self._Vector2:new(x, z)
    local _, brushErr = _SafeCall(function()
        if sBrush == "forest" then
            local maskCL = gt:CreateQuarterResMaskChangeList()
            gt:SetQuarterResMaskChangeList(hybridChangeList, maskCL)
            gt:AddDefaultNatureDraw(maskCL, vPosXZ, radius, strength, 0, 1)
        elseif sBrush == "shrub" then
            local maskCL = gt:CreateQuarterResMaskChangeList()
            gt:SetQuarterResMaskChangeList(hybridChangeList, maskCL)
            gt:AddQuarterResMaskDrawWithBoundedBrush(maskCL, vPosXZ, radius, strength, 0, 0.4941176, gt.Nature)
        elseif sBrush == "clear_forest" then
            local maskCL = gt:CreateQuarterResMaskChangeList()
            gt:SetQuarterResMaskChangeList(hybridChangeList, maskCL)
            for _, nMask in ipairs({gt.Nature, gt.CoastalNature, gt.CragNature, gt.VibrantNature}) do
                if nMask ~= nil then
                    gt:AddQuarterResMaskDrawWithBoundedBrush(maskCL, vPosXZ, radius, -strength, 0, 1, nMask)
                end
            end
        elseif sBrush == "water" then
            local hmCL = gt:CreateHeightMapChangeList()
            gt:SetHeightMapChangeList(hybridChangeList, hmCL)
            local maskCL = gt:CreateQuarterResMaskChangeList()
            gt:SetQuarterResMaskChangeList(hybridChangeList, maskCL)
            local waterOffset = tonumber(gt.WaterBorderOffset) or 0
            local flatteningHeight = math.floor(groundY + 0.5) + waterOffset
            local innerR = radius + 2
            local outerR = innerR * 1.5
            gt:AddWaterPoolBrush(hmCL, maskCL, vPosXZ, radius, innerR, outerR, flatteningHeight, DEFAULT_GRADIENT_DEG, false, terrainID)
        elseif sBrush == "remove_water" then
            local maskCL = gt:CreateQuarterResMaskChangeList()
            gt:SetQuarterResMaskChangeList(hybridChangeList, maskCL)
            gt:AddWaterPoolBrush(nil, maskCL, vPosXZ, radius, 0, 0, 0, 0, true, terrainID)
        elseif sBrush == "flatten" then
            local hmCL = gt:CreateHeightMapChangeList()
            gt:SetHeightMapChangeList(hybridChangeList, hmCL)
            local targetY = tonumber(params.target_y) or groundY
            gt:AddHeightMapFlattenBrushWithGradientLimit(hmCL, vPosXZ, radius, radius * 1.5, targetY, strength, DEFAULT_GRADIENT_DEG)
        elseif sBrush == "smooth" then
            local hmCL = gt:CreateHeightMapChangeList()
            gt:SetHeightMapChangeList(hybridChangeList, hmCL)
            gt:AddHeightMapSmoothingBrush(hmCL, vPosXZ, radius, strength, 0.1)
        elseif sBrush == "paint_sand" or sBrush == "paint_rock" or sBrush == "paint_dirt" or sBrush == "paint_grass" then
            local maskCL = gt:CreateQuarterResMaskChangeList()
            gt:SetQuarterResMaskChangeList(hybridChangeList, maskCL)
            local targetMask = nil
            if sBrush == "paint_sand" then
                targetMask = gt.DevSand
            elseif sBrush == "paint_rock" then
                targetMask = gt.DevRock
            elseif sBrush == "paint_dirt" then
                targetMask = gt.Dirt
            end
            for _, nMask in ipairs({gt.DevSand, gt.DevRock, gt.Dirt}) do
                if nMask ~= nil then
                    local delta = (nMask == targetMask) and strength or -strength
                    gt:AddQuarterResMaskDrawWithBoundedBrush(maskCL, vPosXZ, radius, delta, 0, 1, nMask)
                end
            end
        end
    end)
    if brushErr then
        self:_FinishJob(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "Terrain brush (" .. sBrush .. ") failed: " .. tostring(brushErr))
        return
    end

    local okPrev, undoToken, undoPreview = pcall(function()
        return api.undo.PreviewChangeList(changeList)
    end)
    if (not okPrev) or undoToken == nil or undoPreview == nil then
        self:_FinishJob(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "PreviewChangeList failed: " .. tostring(undoToken))
        return
    end

    job.sBrush        = sBrush
    job.brushPos      = { x = x, y = groundY, z = z }
    job.hierarchy     = hierarchy
    job.undoToken     = undoToken
    job.undoPreview   = undoPreview
    job.previewActive = true
    job.state         = "WAIT_PREVIEW"
    job.stateTime     = 0.0
end

-----------------------------------------------------------------------
-- Step 2: Prepare Preview after Entity Instantiation Completes
-----------------------------------------------------------------------
JurassicAIBuilder._PreparePreview = function(self, job, worldAPIs, onComplete)
    local hierarchy, hErr = _SafeCall(function()
        return worldAPIs.editors:CreateUndoOperationsHierarchy()
    end)
    if not hierarchy then
        self:_BeginCancelOrFail(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "CreateUndoOperationsHierarchy failed: " .. tostring(hErr))
        return
    end
    local changeList, clErr = _SafeCall(function()
        return hierarchy:GetFullUndoChangeList()
    end)
    if not changeList then
        self:_BeginCancelOrFail(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "GetFullUndoChangeList failed: " .. tostring(clErr))
        return
    end

    if job.cmd_type == "build_place" or job.cmd_type == "gate_place" then
        local snappedQ = _SafeCall(function()
            return worldAPIs.civileng:SnapAndHeightSampleFoundationTransform(
                job.buildingEntity, job.transQ, DEFAULT_SNAP_RANGE_M, DEFAULT_GRADIENT_DEG, DEFAULT_FLATTEN_MARGIN_M
            )
        end)
        local targetQ = job.wallTransform or snappedQ or job.transQ

        -- Editors.Building.BuildFoundation.Update returns the setup, not a TransformQ.
        -- Mirror AddUndoOperations and BuildingMode.CreateReplacementConnection.
        if job.params.require_wall and not job.wallTransform then
            local ce = worldAPIs.civileng
            local ok, err = pcall(function()
                api.transform.SetTransform(job.buildingEntity, targetQ)
                local cursor = targetQ
                local pos = job.params.wall_cursor
                if pos then
                    cursor = self._TransformQ.FromOrPos(
                        self._Quaternion.FromAxisAngle(self._Vector3.YAxis, math.rad(pos.yaw)),
                        self._Vector3:new(pos.x, pos.y, pos.z))
                end
                local setup = ce:FindBestBuildFoundationSetup(job.buildingEntity, cursor, {})
                local joins = {}
                for _, j in pairs(setup.JoinList or {}) do joins[#joins+1] = j end
                if #joins ~= 2 or joins[1].Child == joins[2].Child or joins[1].Junction == joins[2].Junction then
                    global.error("Expected two wall joins, got " .. tostring(#joins))
                end
                job.wallJoins = {}
                job.completionToken = api.entity.CreateRequestCompletionToken()
                for _, j in ipairs(joins) do
                    if not j.Connection then
                        global.error("Missing replacement for " .. tostring(j.Connection))
                    end
                    local network, element, width = ce:GetConnectionNetworkElementWidth(j.Connection)
                    if network ~= ce:GetNetworkEntity("Wall") then global.error("Expected Wall") end
                    local a, b = ce:GetConnectionJunctions(j.Connection)
                    if j.Junction ~= a and j.Junction ~= b then global.error("Unexpected wall endpoint") end
                    local start = api.transform.CalculateWorldTransform(j.Child)
                    local finish = api.transform.CalculateWorldTransform(j.Junction)
                    local delta = (finish:GetPos() - start:GetPos()) / 3
                    local u, v = start:ToLocalDir(delta), finish:ToLocalDir(delta * -1)
                    local ent = api.entity.InstantiatePrefab("ConnectionFoundation", nil, job.completionToken,
                        targetQ, network, false, {
                            Network = network, Element = element, Width = width,
                            StartEntity = j.Child, EndEntity = j.Junction,
                            StartControlOffset = self._Vector2:new(u:GetX(), u:GetZ()),
                            EndControlOffset = self._Vector2:new(v:GetX(), v:GetZ()),
                        })
                    if not ent then global.error("Missing replacement") end
                    job.tempEntities[#job.tempEntities+1] = ent
                    job.wallJoins[#job.wallJoins+1] = ent
                end
                job.wallTransform, job.oldWalls = targetQ, setup.RemoveList
                job.state, job.stateTime = "WAIT_INSTANTIATE", 0
            end)
            if not ok then
                self:_BeginCancelOrFail(job, worldAPIs, onComplete, "rejected", "WALL_JOIN_FAILED", tostring(err))
            end
            return
        end

        if job.cmd_type == "gate_place" and worldAPIs.civileng.FindBestBuildFoundationSetup then
            local tSetup = {}
            local setupRes = _SafeCall(function()
                return worldAPIs.civileng:FindBestBuildFoundationSetup(job.buildingEntity, targetQ, tSetup)
            end)
            if type(setupRes) == "userdata" and setupRes.GetPos then
                targetQ = setupRes
            end
            if type(tSetup.RemoveList) == "table" then
                for _, remEnt in pairs(tSetup.RemoveList) do
                    _SafeCall(function()
                        worldAPIs.civileng:DestroyFoundation(hierarchy, remEnt)
                    end)
                end
            end
        end

        _SafeCall(function()
            api.transform.SetTransform(job.buildingEntity, targetQ)
        end)
        job.placedQ = targetQ

        local _, bfErr = _SafeCall(function()
            for entity in pairs(job.oldWalls or {}) do
                worldAPIs.civileng:DestroyFoundation(hierarchy, entity)
            end
            worldAPIs.civileng:BuildFoundation(hierarchy, job.buildingEntity)
            for _, join in ipairs(job.wallJoins or {}) do
                worldAPIs.civileng:BuildReplacementFoundation(hierarchy, join)
            end
        end)
        if bfErr then
            self:_BeginCancelOrFail(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "BuildFoundation failed: " .. tostring(bfErr))
            return
        end

        local bWaterReserved = _SafeCall(function()
            return hierarchy:AnyFoundationGeneratesWaterReservedArea()
        end) == true
        local _, updErr = _SafeCall(function()
            if job.bFlatten and not bWaterReserved then
                hierarchy:UpdateFoundationOperationsAndFlatten(DEFAULT_GRADIENT_DEG, DEFAULT_FLATTEN_MARGIN_M)
            else
                hierarchy:UpdateFoundationOperations()
            end
        end)
        if updErr then
            self:_BeginCancelOrFail(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "UpdateFoundationOperations failed: " .. tostring(updErr))
            return
        end
    elseif job.cmd_type == "demolish" then
        if type(job.destroyChanges) ~= "table" or next(job.destroyChanges) == nil then
            self:_BeginCancelOrFail(job, worldAPIs, onComplete, "rejected", "INVALID_TARGET", "No destroy changes found for target " .. tostring(job.targetId))
            return
        end
        for entity, sMethod in pairs(job.destroyChanges) do
            local fn = worldAPIs.civileng[sMethod]
            if type(fn) ~= "function" then
                self:_BeginCancelOrFail(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "Unknown civileng destroy method: " .. tostring(sMethod))
                return
            end
            local _, dErr = _SafeCall(function()
                fn(worldAPIs.civileng, hierarchy, entity)
            end)
            if dErr then
                self:_BeginCancelOrFail(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "Destroy op " .. tostring(sMethod) .. " failed: " .. tostring(dErr))
                return
            end
        end
    else
        -- fence_place / network_place:
        -- Match BuildingMode._BeginPreview + BuildJunctionAndConnection:
        -- PreviewChangeList runs first WITHOUT UpdateFoundationOperationsAndFlatten;
        -- if flatten is needed, VALIDATE_PREVIEW runs the 2nd pass (Cancel -> Flatten -> Preview).
        if worldAPIs.civileng.SetCanAdaptNetworks then
            _SafeCall(function() worldAPIs.civileng:SetCanAdaptNetworks(true) end)
            job.canAdaptReset = true
        end
        local _, bfErr = _SafeCall(function()
            if job.needStartJunc and job.startJunc then
                worldAPIs.civileng:BuildFoundation(hierarchy, job.startJunc)
            end
            if job.needEndJunc and job.endJunc then
                worldAPIs.civileng:BuildFoundation(hierarchy, job.endJunc)
            end
            worldAPIs.civileng:BuildFoundation(hierarchy, job.connEntity)
        end)
        if bfErr then
            self:_BeginCancelOrFail(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "Network BuildFoundation failed: " .. tostring(bfErr))
            return
        end
    end

    local okPrev, undoToken, undoPreview = pcall(function()
        return api.undo.PreviewChangeList(changeList)
    end)
    if (not okPrev) or undoToken == nil or undoPreview == nil then
        self:_BeginCancelOrFail(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "PreviewChangeList failed: " .. tostring(undoToken))
        return
    end

    job.hierarchy     = hierarchy
    job.changeList    = changeList
    job.undoToken     = undoToken
    job.undoPreview   = undoPreview
    job.previewActive = true
    job.state         = "WAIT_PREVIEW"
    job.stateTime     = 0.0
end

-----------------------------------------------------------------------
-- Frame-Driven Tick State Machine (Called from JurassicAIBridge:Advance)
-----------------------------------------------------------------------
JurassicAIBuilder.Advance = function(self, dt, worldAPIs, onComplete)
    if not self._activeJob then
        if #self._queue == 0 then
            return
        end
        self._activeJob = table.remove(self._queue, 1)
    end

    local job = self._activeJob
    job.stateTime = job.stateTime + (tonumber(dt) or 0.0)

    if not worldAPIs then
        self:_BeginCancelOrFail(job, worldAPIs, onComplete, "error", "NO_WORLD_APIS", "worldAPIs unavailable")
        return
    end

    if not self:_EnsureMathTypes() then
        self:_BeginCancelOrFail(job, worldAPIs, onComplete, "unsupported", "NO_MATH_TYPES", "Vector2/Vector3/Quaternion/TransformQ unavailable")
        return
    end

    -- STATE 1: Wait until global undo system is not busy
    if job.state == "WAIT_UNDO_FREE" then
        local bBusy = false
        if api and api.undo and api.undo.IsBusy then
            bBusy = _SafeCall(function() return api.undo.IsBusy() end) == true
        end
        if bBusy then
            if job.stateTime >= UNDO_BUSY_TIMEOUT_SEC then
                self:_FinishJob(job, worldAPIs, onComplete, "rejected", "UNDO_BUSY", "Undo system busy (timeout waiting for idle undo queue)")
            end
            return
        end
        if job.cmd_type == "build_place" then
            self:_StartBuildPlace(job, worldAPIs, onComplete)
        elseif job.cmd_type == "gate_place" then
            self:_StartBuildPlace(job, worldAPIs, onComplete, "RangerGate")
        elseif job.cmd_type == "demolish" then
            self:_StartDemolish(job, worldAPIs, onComplete)
        elseif job.cmd_type == "fence_place" or job.cmd_type == "network_place" then
            self:_StartNetworkPlace(job, worldAPIs, onComplete)
        elseif job.cmd_type == "terrain_brush" then
            self:_StartTerrainBrush(job, worldAPIs, onComplete)
        else
            self:_FinishJob(job, worldAPIs, onComplete, "unsupported", "UNKNOWN_BUILDER_CMD", "Unknown builder command: " .. tostring(job.cmd_type))
        end
        return
    end

    -- STATE 2A: Poll start junction instantiation before creating connection
    if job.state == "WAIT_INSTANTIATE_START_JUNC" then
        local bDone = _SafeCall(function()
            return api.entity.HaveRequestsCompleted(job.completionToken)
        end) == true
        if bDone then
            self:_InstantiateNetworkEndAndConn(job, worldAPIs, onComplete)
            return
        end
        if job.stateTime >= INSTANTIATE_TIMEOUT_SEC then
            self:_BeginCancelOrFail(job, worldAPIs, onComplete, "rejected", "PREVIEW_TIMEOUT", "Timed out waiting for start junction instantiation")
        end
        return
    end

    -- STATE 2B: Poll async entity instantiation completion
    if job.state == "WAIT_INSTANTIATE" then
        local bDone = _SafeCall(function()
            return api.entity.HaveRequestsCompleted(job.completionToken)
        end) == true
        if bDone then
            self:_PreparePreview(job, worldAPIs, onComplete)
            return
        end
        if job.stateTime >= INSTANTIATE_TIMEOUT_SEC then
            self:_BeginCancelOrFail(job, worldAPIs, onComplete, "rejected", "PREVIEW_TIMEOUT", "Timed out waiting for entity instantiation")
        end
        return
    end

    -- STATE 3: Poll PreviewChangeList completion
    if job.state == "WAIT_PREVIEW" then
        local bDone = _SafeCall(function()
            return api.undo.IsOperationComplete(job.undoToken)
        end) == true
        if bDone then
            job.state         = "VALIDATE_PREVIEW"
            job.stateTime     = 0.0
            job.validateTicks = 0
            return
        end
        if job.stateTime >= PREVIEW_TIMEOUT_SEC then
            self:_BeginCancelOrFail(job, worldAPIs, onComplete, "rejected", "PREVIEW_TIMEOUT", "Timed out waiting for PreviewChangeList")
        end
        return
    end

    -- STATE 4: Poll CanCommitPreview until C++ returns true/false (non-nil)
    if job.state == "VALIDATE_PREVIEW" then
        local okCan, bCanCommit = pcall(function()
            return api.undo.CanCommitPreview(job.undoPreview)
        end)
        if not okCan then
            self:_BeginCancelOrFail(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "CanCommitPreview error: " .. tostring(bCanCommit))
            return
        end
        if bCanCommit == nil then
            job.validateTicks = job.validateTicks + 1
            if job.validateTicks > MAX_VALIDATE_TICKS or job.stateTime >= PREVIEW_TIMEOUT_SEC then
                self:_BeginCancelOrFail(job, worldAPIs, onComplete, "rejected", "PREVIEW_TIMEOUT", "Timed out waiting for CanCommitPreview decision")
            end
            return
        end

        local nCashDelta = nil
        if job.hierarchy and job.hierarchy.GetCashDelta then
            nCashDelta = tonumber(_SafeCall(function() return job.hierarchy:GetCashDelta() end))
        end
        job.cashDelta = nCashDelta

        if bCanCommit == true then
            -- Adapt network junctions before committing fence/path/power segments
            if (job.cmd_type == "fence_place" or job.cmd_type == "network_place")
                and worldAPIs.civileng and worldAPIs.civileng.AdaptJunctionNetwork then
                _SafeCall(function()
                    worldAPIs.civileng:AdaptJunctionNetwork(job.startJunc or 0, job.eNetwork)
                    worldAPIs.civileng:AdaptJunctionNetwork(job.endJunc or 0, job.eNetwork)
                end)
            end

            local commitToken, commitErr = _SafeCall(function()
                return api.undo.CommitPreview(job.undoPreview)
            end)
            if not commitToken then
                self:_BeginCancelOrFail(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "CommitPreview failed: " .. tostring(commitErr))
                return
            end
            job.previewActive = false
            job.commitToken   = commitToken
            job.state         = "WAIT_COMMIT"
            job.stateTime     = 0.0
            return
        else
            local okR, tFailReasons = pcall(function()
                return api.undo.GetCommitFailReasons(job.undoPreview)
            end)
            local errCode, errMsg = _MapFailReasons(okR and tFailReasons or nil)
            -- For network placements, mirror BuildingMode._DealWithUpdate:
            -- if pass 1 fails on terrain flattening, cancel -> UpdateFoundationOperationsAndFlatten -> re-preview once.
            if (job.cmd_type == "fence_place" or job.cmd_type == "network_place")
                and (not job.didFlattenPass)
                and errCode == "CANT_FLATTEN_TERRAIN"
                and api and api.undo and api.undo.CancelPreview then
                local okC, cancelToken = pcall(function()
                    return api.undo.CancelPreview(job.undoPreview)
                end)
                if okC and cancelToken ~= nil then
                    job.didFlattenPass = true
                    job.previewActive  = false
                    job.cancelToken    = cancelToken
                    job.state          = "WAIT_CANCEL_FOR_FLATTEN"
                    job.stateTime      = 0.0
                    return
                end
            end
            local status = (errCode == "BUILD_FAILED") and "error" or "rejected"
            self:_BeginCancelOrFail(job, worldAPIs, onComplete, status, errCode, errMsg)
            return
        end
    end

    -- STATE 4B: Second-pass network flatten after CancelPreview (matches BuildingMode._DealWithUpdate)
    if job.state == "WAIT_CANCEL_FOR_FLATTEN" then
        local bDone = _SafeCall(function()
            return api.undo.IsOperationComplete(job.cancelToken)
        end) == true
        if bDone then
            local _, updErr = _SafeCall(function()
                job.hierarchy:UpdateFoundationOperationsAndFlatten(DEFAULT_GRADIENT_DEG, DEFAULT_FLATTEN_MARGIN_M)
            end)
            if updErr then
                self:_BeginCancelOrFail(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "UpdateFoundationOperationsAndFlatten failed: " .. tostring(updErr))
                return
            end
            local okPrev, undoToken, undoPreview = pcall(function()
                return api.undo.PreviewChangeList(job.changeList)
            end)
            if (not okPrev) or undoToken == nil or undoPreview == nil then
                self:_BeginCancelOrFail(job, worldAPIs, onComplete, "error", "BUILD_FAILED", "Re-preview failed: " .. tostring(undoToken))
                return
            end
            job.undoToken     = undoToken
            job.undoPreview   = undoPreview
            job.previewActive = true
            job.state         = "WAIT_PREVIEW"
            job.stateTime     = 0.0
            return
        end
        if job.stateTime >= FINALIZE_TIMEOUT_SEC then
            self:_BeginCancelOrFail(job, worldAPIs, onComplete, "rejected", "PREVIEW_TIMEOUT", "Timed out cancelling network preview for flatten pass")
        end
        return
    end

    -- STATE 5: Poll CommitPreview completion
    if job.state == "WAIT_COMMIT" then
        local bDone = _SafeCall(function()
            return api.undo.IsOperationComplete(job.commitToken)
        end) == true
        if bDone or job.stateTime >= FINALIZE_TIMEOUT_SEC then
            if api and api.undo and api.undo.Checkpoint then
                if job.cmd_type == "demolish" then
                    _SafeCall(function() api.undo.Checkpoint({ Editor = "DeleteMode" }) end)
                else
                    _SafeCall(function() api.undo.Checkpoint({}) end)
                end
            end
            local msg
            local entityId = nil
            local actualPos = nil
            if job.cmd_type == "build_place" or job.cmd_type == "gate_place" then
                entityId = job.buildingEntity and tostring(job.buildingEntity) or nil
                if job.buildingEntity and api and api.transform and api.transform.CalculateWorldPosition then
                    actualPos = _Vec3ToTable(_SafeCall(function()
                        return api.transform.CalculateWorldPosition(job.buildingEntity)
                    end))
                end
                if not actualPos and job.placedQ and job.placedQ.GetPos then
                    actualPos = _Vec3ToTable(_SafeCall(function() return job.placedQ:GetPos() end))
                end
                msg = string.format("Placed %s (ent=%s, cashDelta=%s)",
                    tostring(job.sBuilding), tostring(job.buildingEntity), tostring(job.cashDelta))
            elseif job.cmd_type == "fence_place" or job.cmd_type == "network_place" then
                entityId = job.connEntity and tostring(job.connEntity) or (job.endJunc and tostring(job.endJunc) or nil)
                if job.endTransQ and job.endTransQ.GetPos then
                    actualPos = _Vec3ToTable(_SafeCall(function() return job.endTransQ:GetPos() end))
                end
                msg = string.format("Placed %s/%s segment (conn=%s, cashDelta=%s)",
                    tostring(job.sNetwork), tostring(job.sElement), tostring(job.connEntity), tostring(job.cashDelta))
            elseif job.cmd_type == "demolish" then
                entityId = job.targetId and tostring(job.targetId) or nil
                actualPos = job.targetPos
                msg = string.format("Demolished entity %s (cashDelta=%s)",
                    tostring(job.targetId), tostring(job.cashDelta))
            else
                actualPos = job.brushPos
                msg = string.format("Applied terrain brush %s (cashDelta=%s)",
                    tostring(job.sBrush), tostring(job.cashDelta))
            end
            self:_FinishJob(job, worldAPIs, onComplete, "ok", nil, msg, entityId, actualPos)
        end
        return
    end

    -- STATE 6: Poll CancelPreview completion
    if job.state == "WAIT_CANCEL" then
        local bDone = _SafeCall(function()
            return api.undo.IsOperationComplete(job.cancelToken)
        end) == true
        if bDone or job.stateTime >= FINALIZE_TIMEOUT_SEC then
            self:_FinishJob(job, worldAPIs, onComplete, job.failStatus or "rejected", job.failCode or "BUILD_FAILED", job.failMsg or "Placement cancelled")
        end
        return
    end
end
