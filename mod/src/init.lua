-----------------------------------------------------------------------
--  @file   Dev/Lua/init.lua (Jurassic-ai Phase 1 Entry)
--  @brief  Injects Managers.JurassicAIBridge into JWE1 ParkEnvironment
--          via ACSE + ACSEDebug Dev/Lua loader.
-----------------------------------------------------------------------
local global = _G
local api    = global.api
local pairs  = global.pairs
local ipairs = global.ipairs

local Dev = module(...)

Dev.tLuaManagers = {
    ["Environments.StartScreenEnvironment"] = {
        ["Managers.JurassicAIAutoEnter"] = {},
    },
    ["Environments.ParkEnvironment"] = {
        ["Managers.JurassicAIBridge"] = {},
    },
}

Dev.AddLuaManagers = function(_fnAdd)
    api.debug.Trace("[JurassicAI] Dev.AddLuaManagers() called")
    -- Import non-manager helper modules before ParkEnvironment managers initialize
    global.pcall(function()
        api.debug.Trace("[JurassicAI] Importing module: Managers.JurassicAIBuilder")
        api.debug.RunShellCommand("ImportModule Managers.JurassicAIBuilder")
    end)
    global.pcall(function()
        api.debug.Trace("[JurassicAI] Importing module: Managers.JurassicAICommands")
        api.debug.RunShellCommand("ImportModule Managers.JurassicAICommands")
    end)
    for sEnvName, tManagers in pairs(Dev.tLuaManagers) do
        for sManagerName, _ in pairs(tManagers) do
            api.debug.Trace("[JurassicAI] Importing module: " .. sManagerName)
            api.debug.RunShellCommand("ImportModule " .. sManagerName)
        end
        _fnAdd(sEnvName, tManagers)
    end
end

-- Register function hooks (ACSE Api_Require only invokes function hooks)
Dev.AddLuaHooks = function(_fnAdd)
    api.debug.Trace("[JurassicAI] Dev.AddLuaHooks() called")
    -- Only the career started by the single-use launcher can opt into nonblocking offers.
    _fnAdd("Managers.NotificationManager", function(manager)
        local getPopup = manager._GetNotificationPopUpHUDData
        if global.type(getPopup) ~= "function" then return end
        api.debug.Trace("[JAI_NOTIFY] hook ready")
        manager._GetNotificationPopUpHUDData = function(self)
            local first = self.tPoppedUpNotificationSets and self.tPoppedUpNotificationSets[1]
            local data = first and first.tNotificationData and first.tNotificationData[1]
            if not data or not self:_IsFullScreenBlockingNotification(data) then return getPopup(self) end
            local gui = global.require("UI.Controllers.NotificationsGUI")
            local contract = data.sUIType == gui.CONTRACT or data.sUIType == gui.PICK_CONTRACT
            local auto = global.require("Managers.JurassicAIAutoEnter")
            local suppress = contract and auto.nonblockingContracts
            api.debug.Trace("[JAI_NOTIFY] type=" .. global.tostring(data.sUIType)
                .. " nonblocking=" .. global.tostring(suppress))
            if not suppress then return getPopup(self) end
            local prev = self.bDebugDisableFullScreenNotifications
            self:Shell_DisableFullScreenNotifications(true)
            local ok, popup, full, prompt = global.pcall(getPopup, self)
            self:Shell_DisableFullScreenNotifications(prev)
            if not ok then global.error(popup) end
            return popup, full, prompt
        end
    end)
    local ok, err = global.pcall(function()
        api.debug.RunShellCommand("ImportModule Managers.JurassicAIBuildProbe")
        local BuildProbe = global.require("Managers.JurassicAIBuildProbe")
        if BuildProbe and BuildProbe.RegisterHooks then
            BuildProbe.RegisterHooks(_fnAdd)
            api.debug.Trace("[JurassicAI] Registered JurassicAIBuildProbe function hooks")
        end
    end)
    if not ok then
        api.debug.Trace("[JurassicAI] Dev.AddLuaHooks error: " .. global.tostring(err))
    end
end

Dev.tShellCommands = {}

Dev.Init = function()
    api.debug.Trace("[JurassicAI] Dev.Init() - Jurassic-ai Phase 1 loader active")
    Dev.tShellCommands = {
        api.debug.RegisterShellCommand(
            function(tEnv, tArgs)
                if global.JurassicAI_ForceExport then
                    local ok, err = global.pcall(global.JurassicAI_ForceExport)
                    if ok then
                        return true, "[JurassicAI] Export triggered.\n"
                    else
                        return false, "[JurassicAI] Export error: " .. global.tostring(err) .. "\n"
                    end
                end
                return false, "[JurassicAI] Bridge manager not active (load a park first).\n"
            end,
            "JurassicAIDump",
            "Force an immediate Jurassic-ai state.json export.\n"
        ),
    }
end

Dev.Shutdown = function()
    api.debug.Trace("[JurassicAI] Dev.Shutdown()")
    if Dev.tShellCommands then
        for _, oCmd in ipairs(Dev.tShellCommands) do
            api.debug.UnregisterShellCommand(oCmd)
        end
        Dev.tShellCommands = nil
    end
end
