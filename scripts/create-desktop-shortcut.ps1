<#
.SYNOPSIS
    Create or remove a silent Windows Desktop shortcut for agy-voice-pilot (zero console window).

.DESCRIPTION
    Resolves the repository root dynamically via `$PSScriptRoot` and creates `AGY Voice Pilot.lnk`
    on the current user's Desktop pointing directly to `.venv\Scripts\pythonw.exe` with
    `-m agy_voice_pilot.main --app` and the custom dark-purple app icon — avoiding any black
    terminal flash or `.vbs` antivirus warnings.

.EXAMPLE
    .\scripts\create-desktop-shortcut.ps1
    .\scripts\create-desktop-shortcut.ps1 -Remove
#>
[CmdletBinding()]
param(
    [Parameter()]
    [switch]$Remove
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$desktopDir = [Environment]::GetFolderPath('Desktop')
if ([string]::IsNullOrWhiteSpace($desktopDir) -or -not (Test-Path -LiteralPath $desktopDir -PathType Container)) {
    throw "Could not resolve the current user's Desktop directory."
}

$shortcutName = 'AGY Voice Pilot.lnk'
$shortcutPath = Join-Path $desktopDir $shortcutName

if ($Remove) {
    if (Test-Path -LiteralPath $shortcutPath -PathType Leaf) {
        Remove-Item -LiteralPath $shortcutPath -Force
        Write-Output "REMOVED: $shortcutPath"
    } else {
        Write-Output "NOT_FOUND: $shortcutPath"
    }
    exit 0
}

# Respect uv_cache_dir from config.local.json if we need to run uv sync
$localConfigPath = Join-Path $repoRoot 'config.local.json'
if ((Test-Path -LiteralPath $localConfigPath -PathType Leaf) -and [string]::IsNullOrWhiteSpace($env:UV_CACHE_DIR)) {
    try {
        $localCfg = Get-Content -LiteralPath $localConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
        $cfgUvCache = $null
        if ($localCfg.PSObject.Properties['paths'] -and $localCfg.paths.PSObject.Properties['uv_cache_dir']) {
            $cfgUvCache = [string]$localCfg.paths.uv_cache_dir
        } elseif ($localCfg.PSObject.Properties['uv_cache_dir']) {
            $cfgUvCache = [string]$localCfg.uv_cache_dir
        }
        if (-not [string]::IsNullOrWhiteSpace($cfgUvCache)) {
            $env:UV_CACHE_DIR = $cfgUvCache
        }
    } catch {
        Write-Warning "Could not parse config.local.json for uv_cache_dir: $_"
    }
}

$pythonwPath = Join-Path $repoRoot '.venv\Scripts\pythonw.exe'
if (-not (Test-Path -LiteralPath $pythonwPath -PathType Leaf)) {
    if (-not (Get-Command 'uv' -ErrorAction SilentlyContinue)) {
        throw "'.venv\Scripts\pythonw.exe' was not found and 'uv' is unavailable on PATH."
    }
    Write-Output "Virtual environment missing — running 'uv sync' in $repoRoot ..."
    Push-Location $repoRoot
    try {
        & uv sync
        if ($LASTEXITCODE -ne 0) {
            throw "uv sync failed with exit code $LASTEXITCODE"
        }
    } finally {
        Pop-Location
    }
}

if (-not (Test-Path -LiteralPath $pythonwPath -PathType Leaf)) {
    throw "Expected silent Python launcher not found: $pythonwPath"
}

$iconPath = Join-Path $repoRoot 'src\agy_voice_pilot\assets\app_icon.ico'

$wsh = New-Object -ComObject WScript.Shell
$shortcut = $wsh.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $pythonwPath
$shortcut.Arguments = '-m agy_voice_pilot.main --app'
$shortcut.WorkingDirectory = $repoRoot
$shortcut.WindowStyle = 1
$shortcut.Description = 'AGY Voice Pilot — Antigravity Desktop Voice Chatbot & 3-Layer OS Emergency Stop'
if (Test-Path -LiteralPath $iconPath -PathType Leaf) {
    $shortcut.IconLocation = "$iconPath,0"
}
$shortcut.Save()

Write-Output "CREATED: $shortcutPath"
Write-Output "TARGET: $pythonwPath -m agy_voice_pilot.main --app"
if (Test-Path -LiteralPath $iconPath -PathType Leaf) {
    Write-Output "ICON: $iconPath"
}
exit 0
