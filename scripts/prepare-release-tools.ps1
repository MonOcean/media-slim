[CmdletBinding()]
param(
    [string]$ToolsDir = "tools",
    [string]$WorkDir = $env:RUNNER_TEMP
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
if ([string]::IsNullOrWhiteSpace($WorkDir)) { $WorkDir = [System.IO.Path]::GetTempPath() }

$lock = Get-Content "toolchain.lock.json" -Raw | ConvertFrom-Json
$downloadDir = Join-Path $WorkDir "mediaslim-tools-download"
$extractDir = Join-Path $WorkDir "mediaslim-tools-extract"
New-Item -ItemType Directory -Force $downloadDir | Out-Null
New-Item -ItemType Directory -Force $extractDir | Out-Null
New-Item -ItemType Directory -Force $ToolsDir | Out-Null

function Get-Component([string]$id) {
    $c = $lock.components | Where-Object { $_.id -eq $id } | Select-Object -First 1
    if ($null -eq $c) { throw "toolchain.lock.json has no component '$id'" }
    return $c
}

function Get-VerifiedZip($component, [string]$fileName) {
    $path = Join-Path $downloadDir $fileName
    if (-not (Test-Path -LiteralPath $path)) {
        Write-Host "Downloading $($component.id) $($component.version) from $($component.url)"
        & curl.exe -fsSL --retry 3 --max-time 1800 -o $path $component.url
        if ($LASTEXITCODE -ne 0) { throw "Download failed for $($component.id) (curl exit $LASTEXITCODE)" }
    }
    $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $path).Hash.ToLowerInvariant()
    $expected = $component.sha256.ToLowerInvariant()
    if ($actual -ne $expected) {
        Remove-Item -LiteralPath $path -Force
        throw "SHA-256 mismatch for $($component.id): got $actual expected $expected"
    }
    Write-Host "Verified $($component.id) SHA-256 $actual"
    return $path
}

# ffmpeg 9.1 essentials_build (ffmpeg.exe + ffprobe.exe only)
$ffmpeg = Get-Component "ffmpeg"
$ffmpegZip = Get-VerifiedZip $ffmpeg "ffmpeg-$($ffmpeg.version).zip"
$ffmpegOut = Join-Path $extractDir "ffmpeg"
if (Test-Path $ffmpegOut) { Remove-Item $ffmpegOut -Recurse -Force }
Expand-Archive -LiteralPath $ffmpegZip -DestinationPath $ffmpegOut -Force
foreach ($name in @("ffmpeg.exe", "ffprobe.exe")) {
    $file = Get-ChildItem $ffmpegOut -Recurse -Filter $name | Select-Object -First 1
    if ($null -eq $file) { throw "$name not found in extracted ffmpeg zip" }
    Copy-Item -LiteralPath $file.FullName -Destination (Join-Path $ToolsDir $name) -Force
}

# libwebp 1.6.0 no-WIC build (cwebp.exe only)
$cwebp = Get-Component "cwebp"
$cwebpZip = Get-VerifiedZip $cwebp "libwebp-$($cwebp.version)-windows-x64-no-wic.zip"
$cwebpOut = Join-Path $extractDir "libwebp"
if (Test-Path $cwebpOut) { Remove-Item $cwebpOut -Recurse -Force }
Expand-Archive -LiteralPath $cwebpZip -DestinationPath $cwebpOut -Force
$cwebpExe = Get-ChildItem $cwebpOut -Recurse -Filter "cwebp.exe" | Select-Object -First 1
if ($null -eq $cwebpExe) { throw "cwebp.exe not found in extracted libwebp zip" }
Copy-Item -LiteralPath $cwebpExe.FullName -Destination (Join-Path $ToolsDir "cwebp.exe") -Force

# ExifTool 13.71 Windows 64-bit executable bundle (exiftool.exe + exiftool_files)
$exiftool = Get-Component "exiftool"
$exiftoolZip = Get-VerifiedZip $exiftool "exiftool-$($exiftool.version).zip"
$exiftoolOut = Join-Path $extractDir "exiftool"
if (Test-Path $exiftoolOut) { Remove-Item $exiftoolOut -Recurse -Force }
Expand-Archive -LiteralPath $exiftoolZip -DestinationPath $exiftoolOut -Force
# The Windows bundle ships exiftool(-k).exe (and exiftool_files); the official
# instructions rename it to exiftool.exe. Do that during packaging.
$exiftoolExe = Get-ChildItem $exiftoolOut -Recurse -File | Where-Object { $_.Name -match '^exiftool.*\.exe$' } | Select-Object -First 1
if ($null -eq $exiftoolExe) { throw "exiftool exe not found in extracted ExifTool zip" }
Copy-Item -Path (Join-Path $exiftoolExe.DirectoryName "*") -Destination $ToolsDir -Recurse -Force
Copy-Item -LiteralPath $exiftoolExe.FullName -Destination (Join-Path $ToolsDir "exiftool.exe") -Force
if ($exiftoolExe.Name -ne "exiftool.exe") { Remove-Item -LiteralPath (Join-Path $ToolsDir $exiftoolExe.Name) -Force -ErrorAction SilentlyContinue }

Write-Host "Pinned tools prepared in ${ToolsDir}:"
Get-ChildItem $ToolsDir | Select-Object Name, Length | Format-Table -AutoSize
