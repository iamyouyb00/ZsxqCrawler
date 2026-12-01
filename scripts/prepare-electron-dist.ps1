# prepare-electron-dist.ps1
# Stage an extracted Electron runtime for scripts\build-offline.bat.
#
# Why this exists:
#   electron-builder needs a local Electron runtime. When `electronDist` is not
#   set it validates its download cache over the network (it fetches
#   SHASUMS256.txt) and, with no network, blocks for the full 600s request
#   timeout before failing. Staging the dist from an already-downloaded zip
#   removes that network dependency completely.
#
# Usage:
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\prepare-electron-dist.ps1
#   powershell ... -Destination D:\path\to\electron-dist -ZipPath C:\path\electron-v45.5.0-win32-x64.zip
#
# This script NEVER downloads. It only extracts a zip that is already on disk.

[CmdletBinding()]
param(
    [string]$Destination = "",
    [string]$ZipPath = "",
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.IO.Compression.FileSystem

function Write-Step([string]$message) {
    Write-Host "[prepare-electron-dist] $message"
}

$repoRoot = Split-Path -Parent $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($Destination)) {
    $Destination = Join-Path $repoRoot ".offline\electron-dist"
}
$Destination = [System.IO.Path]::GetFullPath($Destination)

# Prefer the exact version pinned by node_modules/electron. When it has not been
# installed yet (prepare-offline-cache runs before the first build), fall back to
# whatever electron-v*-win32-x64.zip already sits in the local cache.
$packageJson = Join-Path $repoRoot "node_modules\electron\package.json"
$version = ""
if (Test-Path -LiteralPath $packageJson) {
    $version = (Get-Content -LiteralPath $packageJson -Raw | ConvertFrom-Json).version
}
if ([string]::IsNullOrWhiteSpace($version)) {
    $zipName = "electron-v*-win32-x64.zip"
    Write-Step "node_modules\electron is absent; accepting any cached electron zip"
} else {
    $zipName = "electron-v$version-win32-x64.zip"
}

# Fast path: an already staged runtime with a matching version file.
$exePath = Join-Path $Destination "electron.exe"
$versionPath = Join-Path $Destination "version"
if (-not $Force -and $version -and (Test-Path -LiteralPath $exePath) -and (Test-Path -LiteralPath $versionPath)) {
    $stagedVersion = (Get-Content -LiteralPath $versionPath -Raw).Trim().TrimStart("v")
    if ($stagedVersion -eq $version) {
        Write-Step "already staged: $Destination (v$version)"
        exit 0
    }
    Write-Step "staged version '$stagedVersion' differs from v$version; re-staging"
}

# Locate a local zip. Never download.
if ([string]::IsNullOrWhiteSpace($ZipPath)) {
    $candidates = @()
    $searchRoots = @()
    if ($env:ELECTRON_CACHE) { $searchRoots += $env:ELECTRON_CACHE }
    if ($env:LOCALAPPDATA) { $searchRoots += (Join-Path $env:LOCALAPPDATA "electron\Cache") }
    foreach ($root in $searchRoots) {
        if (-not (Test-Path -LiteralPath $root)) { continue }
        $candidates += Get-ChildItem -LiteralPath $root -Recurse -File -Filter $zipName -ErrorAction SilentlyContinue
    }
    $candidate = $candidates | Sort-Object Length -Descending | Select-Object -First 1
    if (-not $candidate) {
        throw "No local electron-v*-win32-x64.zip found. Set -ZipPath or run prepare-offline-cache.bat on a networked machine first."
    }
    $ZipPath = $candidate.FullName
}

# Derive the version from the file name when node_modules could not tell us.
if ([string]::IsNullOrWhiteSpace($version)) {
    if ($ZipPath -match "electron-v([0-9][0-9.]*)-win32-x64\.zip$") {
        $version = $Matches[1]
        $zipName = "electron-v$version-win32-x64.zip"
    }
}

if (-not (Test-Path -LiteralPath $ZipPath)) {
    throw "Electron zip not found: $ZipPath"
}
$ZipPath = [System.IO.Path]::GetFullPath($ZipPath)
$zipInfo = Get-Item -LiteralPath $ZipPath
if ($zipInfo.Length -le 0) {
    throw "Electron zip is empty: $ZipPath"
}

# Verify the cached zip against node_modules/electron/checksums.json when possible.
$checksumsPath = Join-Path $repoRoot "node_modules\electron\checksums.json"
if ($version -and (Test-Path -LiteralPath $checksumsPath)) {
    $checksums = Get-Content -LiteralPath $checksumsPath -Raw | ConvertFrom-Json
    $expected = $checksums.$zipName
    if ($expected) {
        Write-Step "verifying sha256 of $zipName"
        $actual = (Get-FileHash -LiteralPath $ZipPath -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actual -ne $expected.ToLowerInvariant()) {
            throw "Checksum mismatch for $ZipPath (expected $expected, got $actual). The cached zip is corrupt."
        }
    }
}

$parent = Split-Path -Parent $Destination
New-Item -ItemType Directory -Force -Path $parent | Out-Null
$staging = Join-Path $parent (".electron-dist-tmp-" + [guid]::NewGuid().ToString("N"))

Write-Step "extracting $zipName to $staging"
try {
    [System.IO.Compression.ZipFile]::ExtractToDirectory($ZipPath, $staging)
} catch {
    Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue
    throw
}

$stagedExe = Join-Path $staging "electron.exe"
if (-not (Test-Path -LiteralPath $stagedExe)) {
    Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue
    throw "Extracted archive has no electron.exe; $zipName is not a Windows x64 Electron runtime."
}

# Replace the destination. Antivirus / indexers may hold handles for a few
# seconds, so retry instead of failing the whole build.
$removeAttempts = 6
for ($attempt = 1; $attempt -le $removeAttempts; $attempt++) {
    try {
        if (Test-Path -LiteralPath $Destination) {
            Remove-Item -LiteralPath $Destination -Recurse -Force -ErrorAction Stop
        }
        Move-Item -LiteralPath $staging -Destination $Destination -ErrorAction Stop
        break
    } catch {
        if ($attempt -eq $removeAttempts) {
            Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue
            throw "Cannot replace $Destination after $removeAttempts attempts: $($_.Exception.Message)"
        }
        Start-Sleep -Seconds 5
    }
}

$finalExe = Join-Path $Destination "electron.exe"
$finalVersion = Join-Path $Destination "version"
if (-not (Test-Path -LiteralPath $finalExe)) {
    throw "Staging finished but electron.exe is missing: $finalExe"
}
$finalVersionValue = ""
if (Test-Path -LiteralPath $finalVersion) {
    $finalVersionValue = (Get-Content -LiteralPath $finalVersion -Raw).Trim()
}

Write-Step "staged: $Destination ($finalVersionValue, electron.exe $((Get-Item -LiteralPath $finalExe).Length) bytes)"
exit 0
