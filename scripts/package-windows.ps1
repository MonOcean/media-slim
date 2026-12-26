[CmdletBinding()]
param(
    [string]$Version = "0.1.0",
    [string]$ToolsDir = "tools",
    [string]$Runtime = "win-x64"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

Write-Host "Publishing MediaSlim.App ($Runtime, self-contained)..."
dotnet publish "src\MediaSlim.App\MediaSlim.App.csproj" -c Release -r $Runtime --self-contained true `
    -p:EnableWindowsTargeting=true -o "publish\app"

Write-Host "Publishing MediaSlim.Worker ($Runtime, self-contained)..."
dotnet publish "src\MediaSlim.Worker\MediaSlim.Worker.csproj" -c Release -r $Runtime --self-contained true `
    -p:EnableWindowsTargeting=true -o "publish\worker"

# The GUI resolves MediaSlim.Worker.exe next to itself first.
Copy-Item "publish\worker\*" "publish\app" -Recurse -Force

if (Test-Path $ToolsDir) {
    New-Item -ItemType Directory -Force "publish\app\tools" | Out-Null
    Copy-Item "$ToolsDir\*" "publish\app\tools" -Recurse -Force
    Write-Host "Copied external tools from $ToolsDir to publish\app\tools."
} else {
    Write-Warning "No $ToolsDir directory found. The packaged app will look for ffmpeg/ffprobe/cwebp/ExifTool on PATH or via MEDIASLIM_* environment variables. Copy the licensed binaries and license texts before distributing."
}

$iscc = Get-Command iscc.exe -ErrorAction SilentlyContinue
if ($null -eq $iscc) {
    Write-Warning "Inno Setup (iscc.exe) not found. Publish output is in publish\app; install Inno Setup 6 to build the installer."
    exit 0
}

& $iscc.Source "/DVersion=$Version" "installer\MediaSlim.iss"
if ($LASTEXITCODE -ne 0) { throw "iscc failed with exit code $LASTEXITCODE" }
Write-Host "Installer written to installer\Output\MediaSlim-Setup-$Version.exe"
