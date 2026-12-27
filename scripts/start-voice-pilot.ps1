<#
.SYNOPSIS
    One-click launcher for agy-voice-pilot v0.4.0 (Desktop Voice Chatbot App & HUD).

.DESCRIPTION
    Resolves the repository root dynamically, enforces UTF-8 I/O, optionally applies
    `uv_cache_dir` from `config.local.json` if present, and launches `agy-voice-pilot`
    from the project `.venv` (or via `uv run`).

.EXAMPLE
    .\scripts\start-voice-pilot.ps1              # Launch Desktop Voice Chatbot App (--app)
    .\scripts\start-voice-pilot.ps1 --hud        # Classic floating tkinter HUD only
    .\scripts\start-voice-pilot.ps1 --web-only   # Headless local server without opening browser
#>
[CmdletBinding()]
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$PassThruArgs = @()
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$env:PYTHONUTF8 = '1'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)

# Respect uv_cache_dir from config.local.json if not already set in the environment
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

Push-Location $repoRoot
try {
    $venvExe = Join-Path $repoRoot '.venv\Scripts\agy-voice-pilot.exe'
    $venvPy = Join-Path $repoRoot '.venv\Scripts\python.exe'

    if (Test-Path -LiteralPath $venvExe -PathType Leaf) {
        & $venvExe @PassThruArgs
        exit $LASTEXITCODE
    }

    if (Test-Path -LiteralPath $venvPy -PathType Leaf) {
        & $venvPy -m agy_voice_pilot @PassThruArgs
        exit $LASTEXITCODE
    }

    if (Get-Command 'uv' -ErrorAction SilentlyContinue) {
        & uv run agy-voice-pilot @PassThruArgs
        exit $LASTEXITCODE
    }

    throw "Neither .venv nor uv was found. Run 'uv sync --extra dev' inside $repoRoot first."
} finally {
    Pop-Location
}
