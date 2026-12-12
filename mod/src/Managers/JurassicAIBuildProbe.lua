-----------------------------------------------------------------------
--  @file   Managers/JurassicAIBuildProbe.lua
--  @brief  Read-only ACSE AddLuaHooks live probe for JWE1 1.12.4.
--          Passively logs [JAI_BUILD_PROBE] trace lines when the player
--          manually places a building or fence/network element in-game.
--
--  All hooked symbols verified from unpacked Content0/Main.ovl:
--    - Editors.Building.BuildingMode: Init, CreateJunction,
--        CreateConnection, _TryCommitPreview
--    - Editors.Building.BuildFoundation: Confirm
--    - ACSEGlobal.Api_Require invokes ONLY function hooks registered
--      via Dev.AddLuaHooks(_fnAdd).
-----------------------------------------------------------------------
local global   = _G
local api      = global.api
local ipairs   = global.ipairs
local type     = global.type
local tostring = global.tostring
local pcall    = global.pcall
local string   = global.string
local table    = global.table

local JurassicAIBuildProbe = module(...)

local function _FmtTransformQ(tq)
    if not tq then return "nil" end
    local ok, s = pcall(function()
        local p = tq:GetPos()
        local q = tq:GetOr()
        local px = p and (p.GetX and p:GetX() or p.x) or 0
        local py = p and (p.GetY and p:GetY() or p.y) or 0
        local pz = p and (p.GetZ and p:GetZ() or p.z) or 0
        local qStr = tostring(q)
        if q and q.GetX and q.GetY and q.GetZ and q.GetW then
            qStr = string.format("(%.4f,%.4f,%.4f,%.4f)", q:GetX(), q:GetY(), q:GetZ(), q:GetW())
        end
        return string.format("pos=(%.3f,%.3f,%.3f) quat=%s", px, py, pz, qStr)
    end)
    return ok and s or tostring(tq)
end

local function _FmtVec2(v)
    if not v then return "nil" end
    local ok, s = pcall(function()
        local vx = (v.GetX and v:GetX()) or v.x or 0
        local vy = (v.GetY and v:GetY()) or v.y or 0
        return string.format("(%.3f,%.3f)", vx, vy)
    end)
    return ok and s or tostring(v)
end

local function _FmtEditorData(t)
    if type(t) ~= "table" then return tostring(t) end
    local ok, s = pcall(function()
        local parts = {}
        local keys = { "Building", "Prefab", "Network", "Element", "Width", "sBrushMenu", "sSelected" }
        for _, k in ipairs(keys) do
            if t[k] ~= nil then
                parts[#parts + 1] = k .. "=" .. tostring(t[k])
            end
        end
        return "{" .. table.concat(parts, ", ") .. "}"
    end)
    return ok and s or tostring(t)
end

-- Registers strictly read-only function hooks via ACSE's _fnAdd.
-- Never mutates arguments or return values; every probe log is pcall-guarded.
JurassicAIBuildProbe.RegisterHooks = function(_fnAdd)
    if type(_fnAdd) ~= "function" then
        return
    end

    -- 1. Hook Editors.Building.BuildingMode (buildings + fences/paths/power networks)
    pcall(function()
        _fnAdd("Editors.Building.BuildingMode", function(BuildingMode)
            if type(BuildingMode) ~= "table" then return end

            if type(BuildingMode.Init) == "function" then
                local origInit = BuildingMode.Init
                BuildingMode.Init = function(self, _tEnvironment, _sBuildType, _tEditorData, ...)
                    pcall(function()
                        api.debug.Trace(string.format(
                            "[JAI_BUILD_PROBE] event=BuildingMode.Init buildType=%s tEditorData=%s",
                            tostring(_sBuildType), _FmtEditorData(_tEditorData)
                        ))
                    end)
                    return origInit(self, _tEnvironment, _sBuildType, _tEditorData, ...)
                end
            end

            if type(BuildingMode.CreateJunction) == "function" then
                local origCreateJunc = BuildingMode.CreateJunction
                BuildingMode.CreateJunction = function(self, transQ, completionToken, _boundaryEntity)
                    local ent = origCreateJunc(self, transQ, completionToken, _boundaryEntity)
                    pcall(function()
                        api.debug.Trace(string.format(
                            "[JAI_BUILD_PROBE] event=CreateJunction ent=%s net=%s elem=%s width=%s transQ=%s",
                            tostring(ent),
                            tostring(self.tEditorData and self.tEditorData.Network),
                            tostring(self.tEditorData and self.tEditorData.Element),
                            tostring(self.tEditorData and self.tEditorData.Width),
                            _FmtTransformQ(transQ)
                        ))
                    end)
                    return ent
                end
            end

            if type(BuildingMode.CreateConnection) == "function" then
                local origCreateConn = BuildingMode.CreateConnection
                BuildingMode.CreateConnection = function(self, transQ, startJunc, endJunc, startCtrl, endCtrl, token)
                    local ent = origCreateConn(self, transQ, startJunc, endJunc, startCtrl, endCtrl, token)
                    pcall(function()
                        api.debug.Trace(string.format(
                            "[JAI_BUILD_PROBE] event=CreateConnection ent=%s start=%s end=%s startCtrl=%s endCtrl=%s elem=%s width=%s transQ=%s",
                            tostring(ent), tostring(startJunc), tostring(endJunc),
                            _FmtVec2(startCtrl), _FmtVec2(endCtrl),
                            tostring(self.tEditorData and self.tEditorData.Element),
                            tostring(self.tEditorData and self.tEditorData.Width),
                            _FmtTransformQ(transQ)
                        ))
                    end)
                    return ent
                end
            end

            if type(BuildingMode._TryCommitPreview) == "function" then
                local origTryCommit = BuildingMode._TryCommitPreview
                BuildingMode._TryCommitPreview = function(self)
                    local helperName = nil
                    local cashDelta = nil
                    pcall(function()
                        helperName = self.tActiveData and self.tActiveData.sHelperClass
                        if self.tActiveData and self.tActiveData.changeListHierarchy then
                            cashDelta = self.tActiveData.changeListHierarchy:GetCashDelta()
                        end
                    end)
                    local okCommit = origTryCommit(self)
                    pcall(function()
                        api.debug.Trace(string.format(
                            "[JAI_BUILD_PROBE] event=CommitPreview ok=%s helper=%s cashDelta=%s tEditorData=%s cursorQ=%s",
                            tostring(okCommit), tostring(helperName), tostring(cashDelta),
                            _FmtEditorData(self.tEditorData), _FmtTransformQ(self.cursorTransform)
                        ))
                    end)
                    return okCommit
                end
            end

            pcall(function()
                api.debug.Trace("[JAI_BUILD_PROBE] Hooked Editors.Building.BuildingMode")
            end)
        end)
    end)

    -- 2. Hook Editors.Building.BuildFoundation (post-snap building TransformQ on Confirm)
    pcall(function()
        _fnAdd("Editors.Building.BuildFoundation", function(BuildFoundation)
            if type(BuildFoundation) ~= "table" then return end

            if type(BuildFoundation.Confirm) == "function" then
                local origConfirm = BuildFoundation.Confirm
                BuildFoundation.Confirm = function(self, _buildingMode)
                    pcall(function()
                        local sBuilding = self.api and self.api.building and self.api.building:GetBuilding(self.buildingEntity)
                        local placedQ = self.buildingEntity and api.transform and api.transform.GetTransform(self.buildingEntity)
                        api.debug.Trace(string.format(
                            "[JAI_BUILD_PROBE] event=BuildFoundation.Confirm ent=%s building=%s placedQ=%s hasJoinList=%s",
                            tostring(self.buildingEntity), tostring(sBuilding),
                            _FmtTransformQ(placedQ), tostring(self.tSetup and self.tSetup.JoinList ~= nil)
                        ))
                    end)
                    return origConfirm(self, _buildingMode)
                end
            end

            pcall(function()
                api.debug.Trace("[JAI_BUILD_PROBE] Hooked Editors.Building.BuildFoundation")
            end)
        end)
    end)
end
