-----------------------------------------------------------------------
--  @file   Managers/JurassicAIAutoEnter.lua
--  @brief  Optional StartScreen manager: if runtime/auto_enter.flag is
--          present, automatically transitions into the requested park
--          world using verified Cobra API api.game.RequestTransition.
-----------------------------------------------------------------------
local global   = _G
local api      = global.api
local ipairs   = global.ipairs
local tostring = global.tostring
local tonumber = global.tonumber
local pcall    = global.pcall
local string   = global.string
local Mutators = require("Environment.ModuleMutators")

local JurassicAIAutoEnter = module(..., Mutators.Manager())

local RUNTIME_DIR = "C:\\Users\\Administrator\\Desktop\\Jurassic-ai\\runtime"
local FLAG_PATH   = RUNTIME_DIR .. "\\auto_enter.flag"
local WORLDS_PATH = RUNTIME_DIR .. "\\worlds.txt"

JurassicAIAutoEnter.Init = function(self, _tProperties, _tEnvironment)
    api.debug.Trace("[JurassicAI] AutoEnter:Init()")
    self._bTriggered = false
    self._nTimer     = 0.0
end

JurassicAIAutoEnter.Activate = function(self)
    api.debug.Trace("[JurassicAI] AutoEnter:Activate()")
    self._bTriggered = false
    self._nTimer     = 0.0
end

JurassicAIAutoEnter.Advance = function(self, nDeltaTime)
    if self._bTriggered then return end
    self._nTimer = self._nTimer + (tonumber(nDeltaTime) or 0.0)
    if self._nTimer < 2.0 then return end
    self._bTriggered = true

    pcall(function()
        local tWorlds = api.world.GetValidWorldNames("")
        local lines = {}
        if tWorlds then
            for _, w in ipairs(tWorlds) do
                lines[#lines + 1] = tostring(w)
            end
        end
        api.debug.Trace("[JurassicAI] Valid worlds: " .. global.table.concat(lines, ", "))
        local wr = api.debug.WriteStringToFile(WORLDS_PATH, global.table.concat(lines, "\n") .. "\n", false)
        api.debug.Trace("[JurassicAI] WriteStringToFile(worlds.txt) returned: " .. tostring(wr) .. " | io=" .. tostring(global.type(global.io)))

        local sFlag = api.debug.ReadStringFromFile(FLAG_PATH)
        if not sFlag or #sFlag == 0 then
            api.debug.Trace("[JurassicAI] AutoEnter: no auto_enter.flag, staying on StartScreen")
            return
        end

        local sQuery = string.lower(string.gsub(sFlag, "%s+", ""))
        local sTarget = nil
        if tWorlds then
            for _, w in ipairs(tWorlds) do
                local wl = string.lower(tostring(w))
                if sQuery == "auto" then
                    if string.find(wl, "matanceros") or string.find(wl, "island1") or string.find(wl, "nublar") then
                        sTarget = w
                        break
                    end
                elseif string.find(wl, sQuery, 1, true) then
                    sTarget = w
                    break
                end
            end
        end

        if sTarget then
            api.debug.Trace("[JurassicAI] AutoEnter: RequestTransition(" .. tostring(sTarget) .. ")")
            api.game.RequestTransition(sTarget)
        else
            api.debug.Trace("[JurassicAI] AutoEnter: no world matched query '" .. sQuery .. "'. See runtime/worlds.txt")
        end
    end)
end

JurassicAIAutoEnter.Deactivate = function(self) end
JurassicAIAutoEnter.Shutdown   = function(self) end

Mutators.VerifyManagerModule(JurassicAIAutoEnter)
