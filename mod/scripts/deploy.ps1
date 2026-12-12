# Safe deployment script for Jurassic-ai Phase 1 Mod (ACSE + ACSEDebug Dev/Lua)
# Touches ONLY:
#   - <JWE1>\Win64\ovldata\ACSE
#   - <JWE1>\Win64\ovldata\ACSEDebug
#   - <JWE1>\Dev\Lua
# Rollback: run mod\scripts\rollback.ps1 to remove all three directories.

param(
    [string]$JweRoot = "D:\SteamLibrary\steamapps\common\Jurassic World Evolution"
)

$ErrorActionPreference = "Stop"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..\..")
$OvlRoot  = Join-Path $JweRoot "Win64\ovldata"
$DevLua   = Join-Path $JweRoot "Dev\Lua"
$Runtime  = Join-Path $RepoRoot "runtime"

if (-not (Test-Path $OvlRoot)) {
    throw "JWE1 ovldata directory not found at: $OvlRoot"
}

# 1. Ensure runtime/ exchange directory exists
New-Item -ItemType Directory -Force -Path $Runtime | Out-Null

# 2. Ensure ACSE & ACSEDebug are installed
$AcseRelease = Join-Path $RepoRoot "tools\ACSE\Release\Jurassic World Evolution"
foreach ($folder in @("ACSE", "ACSEDebug")) {
    $dst = Join-Path $OvlRoot $folder
    if (-not (Test-Path $dst)) {
        $src = Join-Path $AcseRelease $folder
        if (-not (Test-Path $src)) {
            throw "Missing ACSE release folder: $src"
        }
        Write-Host "[Deploy] Installing $folder -> $dst"
        Copy-Item -Path $src -Destination $OvlRoot -Recurse -Force
    } else {
        Write-Host "[Deploy] $folder already present at $dst"
    }
}

# 3. Deploy loose Lua scripts to <JWE1>\Dev\Lua
New-Item -ItemType Directory -Force -Path $DevLua | Out-Null
$ModSrc = Join-Path $RepoRoot "mod\src\*"
Write-Host "[Deploy] Copying mod/src -> $DevLua"
Copy-Item -Path $ModSrc -Destination $DevLua -Recurse -Force

Write-Host "`n[Deploy] Done! Deployed files:"
Get-ChildItem -Path $DevLua -Recurse -File | Select-Object FullName
