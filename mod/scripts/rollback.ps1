# Rollback script: cleanly removes Jurassic-ai Dev/Lua and ACSE/ACSEDebug from JWE1
param(
    [string]$JweRoot = "D:\SteamLibrary\steamapps\common\Jurassic World Evolution",
    [switch]$KeepACSE
)

$ErrorActionPreference = "Stop"
$OvlRoot = Join-Path $JweRoot "Win64\ovldata"
$DevLua  = Join-Path $JweRoot "Dev\Lua"

if (Test-Path $DevLua) {
    Write-Host "[Rollback] Removing $DevLua"
    Remove-Item -Path $DevLua -Recurse -Force
}

if (-not $KeepACSE) {
    foreach ($folder in @("ACSE", "ACSEDebug")) {
        $target = Join-Path $OvlRoot $folder
        if (Test-Path $target) {
            Write-Host "[Rollback] Removing $target"
            Remove-Item -Path $target -Recurse -Force
        }
    }
}

Write-Host "[Rollback] Complete. Vanilla game files were never modified."
