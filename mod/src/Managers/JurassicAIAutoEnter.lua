-- Start through CareerSaveManager, never jump directly to a park world.
-- A fresh menu token must be echoed by the launcher within 30 seconds.
local global = _G
local api, tostring, pcall = global.api, global.tostring, global.pcall
local Mutators = require("Environment.ModuleMutators")
local AutoEnter = module(..., Mutators.Manager())
local REQUEST = "C:\\Users\\Administrator\\Desktop\\Jurassic-ai\\runtime\\new_campaign.request"
local consumed = false

AutoEnter.Init = function(self)
    self.done = true
end

AutoEnter.Activate = function(self)
    self.done = consumed
    self.elapsed = 0
    self.pollAt = 3
    self.token = nil
end

AutoEnter.Advance = function(self, dt)
    if self.done or consumed then return end
    self.elapsed = self.elapsed + (global.tonumber(dt) or 0)
    if self.elapsed < self.pollAt then return end
    self.pollAt = self.elapsed + 0.5
    if self.elapsed > 33 then
        self.done = true
        return
    end
    local ok, err = pcall(function()
        if not self.token then
            local stamp = api.time.PerformanceTimeToMilliseconds(api.time.GetPerformanceTimer())
            self.token = "NEW-" .. tostring(global.math.floor(stamp)) .. "-" .. tostring(self):gsub("%W","")
            api.debug.Trace("[JAI_MENU] " .. self.token)
            return
        end
        local request = api.debug.ReadStringFromFile(REQUEST)
        AutoEnter.nonblockingContracts = request == self.token .. "-unattended"
        if request ~= self.token and not AutoEnter.nonblockingContracts then return end
        consumed, self.done = true, true
        local owner = api.player.GetGameOwner()
        if not api.player.IsValid(owner) then
            api.debug.Trace("[JAI_NEW_ERROR] No game owner")
            return
        end
        local db = global.require("Database.GameDatabase")
        if db.GetGameModeForCareerID("Campaign") ~= "Campaign" then
            api.debug.Trace("[JAI_NEW_ERROR] Unrecognized career")
            return
        end
        local save = api.game.GetEnvironment():RequireInterface("Interfaces.ICareerSave")
        api.debug.Trace("[JAI_NEW] StartNewGame Campaign")
        local started, reason = save:StartNewGame("Campaign")
        if started == false then api.debug.Trace("[JAI_NEW_ERROR] " .. tostring(reason)) end
    end)
    if not ok then
        self.done = true
        api.debug.Trace("[JAI_NEW_ERROR] " .. tostring(err))
    end
end
AutoEnter.Deactivate = function(self) self.done = true end
AutoEnter.Shutdown = function(self) self.done = true end
Mutators.VerifyManagerModule(AutoEnter)
