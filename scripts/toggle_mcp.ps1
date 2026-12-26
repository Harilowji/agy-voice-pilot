<#
.SYNOPSIS
    Safely enable, disable, or inspect the `windows-mcp` server entry in Antigravity's `mcp_config.json`.

.DESCRIPTION
    Auto-discovers the active `mcp_config.json` under `%USERPROFILE%\.gemini\` (or uses `-ConfigPath`),
    creates a timestamped backup before every modification, preserves all other MCP server entries,
    writes UTF-8 without BOM, and validates the resulting JSON.

.EXAMPLE
    .\scripts\toggle_mcp.ps1 -Status
    .\scripts\toggle_mcp.ps1 -Enable
    .\scripts\toggle_mcp.ps1 -Enable -UvCacheDir "D:\uv-cache"
    .\scripts\toggle_mcp.ps1 -Disable
#>
[CmdletBinding(DefaultParameterSetName = 'Status')]
param(
    [Parameter(ParameterSetName = 'Enable', Mandatory = $true)]
    [switch]$Enable,

    [Parameter(ParameterSetName = 'Disable', Mandatory = $true)]
    [switch]$Disable,

    [Parameter(ParameterSetName = 'Status')]
    [switch]$Status,

    [Parameter()]
    [string]$ConfigPath = '',

    [Parameter()]
    [string]$UvCacheDir = '',

    [Parameter()]
    [string[]]$ServerArgs = @('windows-mcp', 'serve')
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Resolve-McpConfigPath {
    param([string]$ExplicitPath)

    if (-not [string]::IsNullOrWhiteSpace($ExplicitPath)) {
        if (-not (Test-Path -LiteralPath $ExplicitPath -PathType Leaf)) {
            throw "Specified mcp_config.json was not found: $ExplicitPath"
        }
        return (Resolve-Path -LiteralPath $ExplicitPath).Path
    }

    $geminiRoot = Join-Path -Path $env:USERPROFILE -ChildPath '.gemini'
    if (-not (Test-Path -LiteralPath $geminiRoot -PathType Container)) {
        throw "Antigravity directory not found under '$geminiRoot'. Pass -ConfigPath explicitly."
    }

    $candidates = @(
        (Join-Path -Path $geminiRoot -ChildPath 'config\mcp_config.json'),
        (Join-Path -Path $geminiRoot -ChildPath 'antigravity\mcp_config.json'),
        (Join-Path -Path $geminiRoot -ChildPath 'antigravity-ide\mcp_config.json')
    )

    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate -PathType Leaf) {
            $item = Get-Item -LiteralPath $candidate
            if ($item.Length -gt 0) {
                return $item.FullName
            }
        }
    }

    throw "Could not locate a non-empty mcp_config.json under '$geminiRoot'. Checked: $($candidates -join ', '). No file was created."
}

function ConvertTo-OrderedHashtable {
    param([Parameter(ValueFromPipeline = $true)]$InputObject)

    if ($null -eq $InputObject) {
        return $null
    }

    if ($InputObject -is [System.Collections.IDictionary]) {
        $ordered = [ordered]@{}
        foreach ($key in $InputObject.Keys) {
            $ordered[$key] = ConvertTo-OrderedHashtable $InputObject[$key]
        }
        return $ordered
    }

    if ($InputObject -is [System.Management.Automation.PSCustomObject]) {
        $ordered = [ordered]@{}
        foreach ($prop in $InputObject.PSObject.Properties) {
            $ordered[$prop.Name] = ConvertTo-OrderedHashtable $prop.Value
        }
        return $ordered
    }

    if ($InputObject -is [System.Collections.IEnumerable] -and -not ($InputObject -is [string])) {
        $list = @()
        foreach ($item in $InputObject) {
            $list += ,(ConvertTo-OrderedHashtable $item)
        }
        return ,$list
    }

    return $InputObject
}

function Write-Utf8NoBomValidatedJson {
    param(
        [string]$Path,
        [System.Collections.IDictionary]$Data
    )

    $jsonText = ($Data | ConvertTo-Json -Depth 32)
    # Normalize trailing newline for clean diffs
    if (-not $jsonText.EndsWith("`n")) {
        $jsonText += "`n"
    }

    # Validate before writing
    $null = $jsonText | ConvertFrom-Json

    $utf8NoBom = [System.Text.UTF8Encoding]::new($false)
    [System.IO.File]::WriteAllText($Path, $jsonText, $utf8NoBom)

    # Re-read and validate on disk
    $diskText = [System.IO.File]::ReadAllText($Path, $utf8NoBom)
    $null = $diskText | ConvertFrom-Json
}

function New-ConfigBackup {
    param([string]$Path)

    $timestamp = Get-Date -Format 'yyyyMMdd_HHmmss_fff'
    $backupPath = "$Path.bak.$timestamp"
    Copy-Item -LiteralPath $Path -Destination $backupPath -Force
    return $backupPath
}

function Assert-UvxAvailable {
    $uvxCmd = Get-Command 'uvx' -ErrorAction SilentlyContinue
    if (-not $uvxCmd) {
        throw "uvx was not found on PATH. Install uv (https://docs.astral.sh/uv/) before enabling windows-mcp."
    }
    $versionOutput = & uvx --version 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "uvx --version failed: $versionOutput"
    }
    return ($versionOutput | Out-String).Trim()
}

$resolvedConfigPath = Resolve-McpConfigPath -ExplicitPath $ConfigPath
$utf8Encoding = [System.Text.UTF8Encoding]::new($false)
$rawJson = [System.IO.File]::ReadAllText($resolvedConfigPath, $utf8Encoding)

if ([string]::IsNullOrWhiteSpace($rawJson)) {
    throw "Config file is empty: $resolvedConfigPath"
}

$parsed = $rawJson | ConvertFrom-Json
$configMap = ConvertTo-OrderedHashtable $parsed

if (-not ($configMap -is [System.Collections.IDictionary])) {
    throw "Expected a JSON object at root of $resolvedConfigPath"
}

if (-not $configMap.Contains('mcpServers') -or $null -eq $configMap['mcpServers']) {
    $configMap['mcpServers'] = [ordered]@{}
}

$servers = $configMap['mcpServers']
$serverKey = 'windows-mcp'

if ($Enable) {
    $uvxVersion = Assert-UvxAvailable
    $backupFile = New-ConfigBackup -Path $resolvedConfigPath

    $entry = [ordered]@{
        command = 'uvx'
        args    = @($ServerArgs)
    }

    $effectiveCacheDir = $UvCacheDir
    if ([string]::IsNullOrWhiteSpace($effectiveCacheDir) -and -not [string]::IsNullOrWhiteSpace($env:UV_CACHE_DIR)) {
        $effectiveCacheDir = $env:UV_CACHE_DIR
    }
    if (-not [string]::IsNullOrWhiteSpace($effectiveCacheDir)) {
        $entry['env'] = [ordered]@{
            UV_CACHE_DIR = $effectiveCacheDir
        }
    }

    $servers[$serverKey] = $entry
    Write-Utf8NoBomValidatedJson -Path $resolvedConfigPath -Data $configMap

    Write-Output "STATUS: ENABLED"
    Write-Output "CONFIG: $resolvedConfigPath"
    Write-Output "BACKUP: $backupFile"
    Write-Output "UVX: $uvxVersion"
    exit 0
}

if ($Disable) {
    $backupFile = New-ConfigBackup -Path $resolvedConfigPath
    $removed = $false
    if ($servers.Contains($serverKey)) {
        $servers.Remove($serverKey)
        $removed = $true
    }
    Write-Utf8NoBomValidatedJson -Path $resolvedConfigPath -Data $configMap

    Write-Output "STATUS: DISABLED"
    Write-Output "REMOVED: $removed"
    Write-Output "CONFIG: $resolvedConfigPath"
    Write-Output "BACKUP: $backupFile"
    exit 0
}

# Default: -Status
$isEnabled = $servers.Contains($serverKey)
if ($isEnabled) {
    Write-Output "ENABLED"
} else {
    Write-Output "DISABLED"
}
Write-Output "CONFIG: $resolvedConfigPath"
exit 0
