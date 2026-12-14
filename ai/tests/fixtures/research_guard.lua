-- Run from the repository root with Lua 5.3. No game or live mailbox required.
local bridge, commands = {}, {}
function module() return bridge end
api = {debug={Trace=function() end}}
package.loaded["Environment.ModuleMutators"] = {Manager=function() end, VerifyManagerModule=function() end}
dofile("mod/src/Managers/JurassicAIBridge.lua")
function module() return commands end
dofile("mod/src/Managers/JurassicAICommands.lua")
local calls, active = 0, false
local function yes() return true end
bridge._EnsureWorldAPIs=function() return {money={CanModifyCash=yes}} end
bridge._GetCurrentCareer=function() return {GetResearchCompleted=function() return false end,IsJPEra=function() return false end} end
bridge._iResearchData={GetTech=function() return {nCost=0} end}
local manager={
    CanBeginAnyResearch=yes, GetResearchTeamAvailability=function() return 1 end,
    IsValidTech=yes, CouldResearchTech=yes,
    IsTechBeingResearched=function() return active end,
    BeginResearch=function() calls=calls+1 end
}
bridge._iResearchManager=manager
local function run()
    return commands.ExecuteCommand(bridge,{type="research_start",params={tech_id=110}})
end
assert(run()=="rejected" and calls==0)
manager._CanBeginResearch=function(_,id,data,ignore)
    assert(id==110 and data==nil and ignore==false)
    return false, "insufficient reputation"
end
local status,code,msg=run()
assert(status=="rejected" and code=="TECH_NOT_AVAILABLE" and msg=="insufficient reputation" and calls==0)
manager._CanBeginResearch=yes
assert(run()=="error" and calls==1)
manager.BeginResearch=function() calls=calls+1;active=true end
assert(run()=="ok" and calls==2)
assert(run()=="rejected" and calls==2)
print("PASS: unavailable, locked, unconfirmed, started, duplicate")
