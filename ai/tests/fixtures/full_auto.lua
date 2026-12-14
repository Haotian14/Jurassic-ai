-- Exercise the real bridge readers and JSON encoder without loading JWE1.
local bridge = { _nDeltaSeq = 0, _nMacroSeq = 0 }
function module() return bridge end
package.loaded["Environment.ModuleMutators"] = {
    Manager = function() end,
    VerifyManagerModule = function() end,
}
api = { debug = { Trace = print } }
dofile("mod/src/Managers/JurassicAIBridge.lua")

local function constant(value)
    return function() return value end
end
local career = {
    GetCareerType = constant("Campaign"),
    IsJPEra = constant(false),
    GetGenomePercentage = function(_, id)
        return ({ Struthiomimus = 50, Triceratops = 75, Ceratosaurus = 49 })[id]
    end,
    AccessActiveExpeditions = constant({ [12] = { sSiteID = "Busy" } }),
    GetResearchCompleted = function(_, tech) return tech == 2 end,
}
bridge._GameDatabase = {
    GetCurrentCareer = constant(career),
    GetGameModeForCareerID = constant("Campaign"),
    GetDiseaseData = function(island, disease)
        assert(island == "Matanceros")
        return { nResearchTechID = tonumber(disease) }
    end,
}
bridge._iExpeditionData = {
    GetAllGenomeIDs = function(_, mode, jp)
        assert(mode == "Campaign" and jp == false)
        return { Struthiomimus = true, Triceratops = true, Ceratosaurus = true }
    end,
}
bridge._iDigSiteManager = {
    GetAllDigSiteData = function(_, includeAvailability)
        assert(includeAvailability)
        return {
            West = { nTotalUnlockedFossilsRemaining = 5 },
            East = { nTotalUnlockedFossilsRemaining = "1" },
            Locked = { nTotalUnlockedFossilsRemaining = 2, bLocked = true },
            Busy = { nTotalUnlockedFossilsRemaining = 4 },
            Empty = { nTotalUnlockedFossilsRemaining = 0 },
        }
    end,
}
bridge._iResearchManager = {
    GetResearchTeamAvailability = function() return 1, 3 end,
    IsTechBeingResearched = function(_, tech) return tech == 3 end,
    CouldResearchTech = function(_, tech) return tech ~= 4 end,
}
bridge._tWorldAPIs = {
    park = { GetIslandID = constant("Matanceros") },
    money = {
        GetTickLengthInSeconds = constant(5),
        GetTotalBetweenTwoTicks = function(_, first, last)
            assert(first == 1 and last == 13)
            return {
                nTicketSales = 30, nAttractionRevenue = 2, nTourBuildingRevenue = 1,
                nInnovationCentreProfit = 1, nScienceCentreProfit = 1, nSecurityCentreProfit = 1,
                nPowerRunningCost = -40, nPowerWastageCost = -1, nAttractionRunningCost = -1,
                nTourBuildingRunningCost = -1, nBuildingRunningCost = -1, nPathRunningCost = -1,
                nLawsuit = -1, nChallengeFee = -1, unrelated = -500,
            }
        end,
    },
    building = {
        GetRealBuildings = constant({42}),
        GetBuilding = constant("HammondCreationLab"),
    },
    civileng = {
        Utility_Electricity = 7,
        GetTotalUtilityProduction = function(_, util) assert(util == 7) return 80 end,
        GetTotalActualUtilityProduction = constant(22),
        GetTotalDesiredUtilityProduction = constant(38),
        GetPowerSurgeCount = constant(0),
        IsFoundationComplete = constant(true),
        IsFoundationSupplied = constant(false),
        IsFoundationTurnedOff = constant(false),
    },
    Hatchery = {
        FindHatcheryForBuildingEntityID = constant(91),
        GetAvailableSpace = function(_, hid, includeOffline)
            assert(hid == 91 and includeOffline == false)
            return 2
        end,
        GetNumberOfHatchlingsIncubating = constant(1),
        GetNumberOfHatchlingsReadyToRelease = constant(0),
        GetDinosaurExitPosition = constant({ x = 1, y = 2, z = 3 }),
    },
    dinosaurs = {
        GetGenomeMinPercentage = constant(50),
        GetDinosaurs = constant({ 8, 2, 3, 4, 5, 6, 7, 1 }),
        IsDead = function(_, id) return id == 5 end,
        IsDiseased = function(_, id) return id ~= 6 end,
        GetDiseaseTypeString = function(_, id) return tostring(id == 7 and 1 or id) end,
    },
}
bridge:_ExportDelta()
bridge:_ExportMacro()
-- Verify optional APIs can be absent and empty arrays still encode as [].
bridge._tWorldAPIs.money.GetTickLengthInSeconds = constant(0)
bridge._tWorldAPIs.dinosaurs = nil
bridge._iDigSiteManager = nil
bridge:_ExportMacro()
