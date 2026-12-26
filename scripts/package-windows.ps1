[CmdletBinding()]
param(
    [string]$Version = "0.2.0",
    [string]$ToolsDir = "tools",
    [string]$Runtime = "win-x64",
    [switch]$SkipSmoke,
    [switch]$SkipInstaller
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

# IMPORTANT: publish only the App. Its ProjectReference brings the matching Worker
# apphost/dll/deps/runtimeconfig into the output without mixing another self-contained
# runtime tree. Publishing Worker separately and copying it over the App overwrote the
# WPF WindowsBase.dll with the smaller .NET runtime WindowsBase.dll (v4 vs v10) and broke
# window startup. See docs/ARCHITECTURE.md "打包".
if (Test-Path "publish\app") { Remove-Item "publish\app" -Recurse -Force }
if (Test-Path "publish\worker") { Remove-Item "publish\worker" -Recurse -Force }

Write-Host "Publishing MediaSlim.App ($Runtime, self-contained) - the App references Worker, so its files are included..."
& dotnet publish "src\MediaSlim.App\MediaSlim.App.csproj" -c Release -r $Runtime --self-contained true `
    -p:EnableWindowsTargeting=true -o "publish\app"
if ($LASTEXITCODE -ne 0) { throw "dotnet publish MediaSlim.App failed with exit code $LASTEXITCODE" }

$workerExe = Join-Path (Join-Path $root "publish\app") "MediaSlim.Worker.exe"
if (-not (Test-Path -LiteralPath $workerExe)) {
    throw "Self-contained App publish is missing MediaSlim.Worker.exe. Check the App -> Worker ProjectReference; do NOT copy a separate Worker publish tree."
}

$windowsBase = Join-Path (Join-Path $root "publish\app") "WindowsBase.dll"
if (-not (Test-Path -LiteralPath $windowsBase)) {
    throw "Self-contained App publish is missing WindowsBase.dll; the WPF runtime was not published."
}
$windowsBaseAssembly = [System.Reflection.AssemblyName]::GetAssemblyName($windowsBase)
Write-Host "WindowsBase.dll assembly version: $($windowsBaseAssembly.Version)"
if ($windowsBaseAssembly.Version.Major -ne 10) {
    throw "WindowsBase.dll is version $($windowsBaseAssembly.Version), expected 10.x (WPF WindowsDesktop runtime). Another runtime tree was copied over the App."
}

if (Test-Path $ToolsDir) {
    New-Item -ItemType Directory -Force (Join-Path $root "publish\app\tools") | Out-Null
    Copy-Item "$ToolsDir\*" (Join-Path $root "publish\app\tools") -Recurse -Force
    Write-Host "Copied external tools from $ToolsDir to publish\app\tools."
    # Functional self-test (cwebp EXIF/XMP round-trip, ffmpeg 10-bit HDR HEVC encode+decode).
    # It rejects the Windows libwebp WIC build and broken ffmpeg snapshots even if version
    # strings look fine. See toolchain.lock.json for the pinned distributions and hashes.
    $env:MEDIASLIM_TOOL_DIR = (Join-Path $root "publish\app\tools")
    & $workerExe tools --self-test --json --data-dir (Join-Path $root "publish\selftest-data")
    if ($LASTEXITCODE -ne 0) {
        throw "Toolchain --self-test failed. Use the pinned no-WIC libwebp and verified ffmpeg from toolchain.lock.json."
    }
    Remove-Item (Join-Path $root "publish\selftest-data") -Recurse -Force -ErrorAction SilentlyContinue
} else {
    Write-Warning "No $ToolsDir directory found. The packaged app will look for ffmpeg/ffprobe/cwebp/ExifTool on PATH or via MEDIASLIM_* environment variables. Copy the licensed binaries and license texts before distributing."
}

if (-not $SkipSmoke) {
    Write-Host "Starting the self-contained GUI once to verify the final publish directory..."
    & (Join-Path $root "scripts\smoke-windows.ps1") -AppDir (Join-Path $root "publish\app")
    if ($LASTEXITCODE -ne 0) { throw "Windows GUI smoke test failed" }
}

if ($SkipInstaller) {
    Write-Host "Skipping installer build. Publish output is in publish\app."
    exit 0
}

$iscc = Get-Command iscc.exe -ErrorAction SilentlyContinue
if ($null -eq $iscc) {
    Write-Warning "Inno Setup (iscc.exe) not found. Publish output is in publish\app; install Inno Setup 6 to build the installer."
    exit 0
}

& $iscc.Source "/DVersion=$Version" "installer\MediaSlim.iss"
if ($LASTEXITCODE -ne 0) { throw "iscc failed with exit code $LASTEXITCODE" }
Write-Host "Installer written to installer\Output\MediaSlim-Setup-$Version.exe"
