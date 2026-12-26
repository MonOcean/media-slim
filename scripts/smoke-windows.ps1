[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$AppDir,
    [int]$TimeoutSeconds = 45
)

$ErrorActionPreference = "Stop"
$app = (Resolve-Path -LiteralPath $AppDir).Path
$exe = Join-Path $app "MediaSlim.exe"
$workerExe = Join-Path $app "MediaSlim.Worker.exe"
if (-not (Test-Path -LiteralPath $exe)) { throw "MediaSlim.exe not found in $app" }
if (-not (Test-Path -LiteralPath $workerExe)) {
    throw "MediaSlim.Worker.exe not found next to MediaSlim.exe. App publish must include its ProjectReference worker host."
}

# Regression guard for the WindowsBase.dll overwrite that happened when a separate
# Worker self-contained publish tree was copied over the App publish tree.
$windowsBase = Join-Path $app "WindowsBase.dll"
if (-not (Test-Path -LiteralPath $windowsBase)) { throw "WindowsBase.dll missing from $app" }
$assembly = [System.Reflection.AssemblyName]::GetAssemblyName($windowsBase)
Write-Host "WindowsBase.dll assembly version: $($assembly.Version)"
if ($assembly.Version.Major -ne 10) {
    throw "WindowsBase.dll is $($assembly.Version), expected 10.x (WPF WindowsDesktop runtime) - wrong runtime was copied over the app."
}

# Start the real final publish directory. The ProgressBar TwoWay-binding crash happened
# before a window could appear, so a visible main window is the meaningful smoke signal.
$p = $null
try {
    $p = Start-Process -FilePath $exe -PassThru -WorkingDirectory $app
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    $seen = $false
    while ((Get-Date) -lt $deadline) {
        if ($p.HasExited) { throw "MediaSlim exited during startup with code $($p.ExitCode)" }
        $p.Refresh()
        if ($p.MainWindowHandle -ne [IntPtr]::Zero) { $seen = $true; break }
        Start-Sleep -Milliseconds 300
    }
    if (-not $seen) { throw "MediaSlim did not create a visible main window within $TimeoutSeconds seconds." }
    Write-Host "Main window appeared: title='$($p.MainWindowTitle)' pid=$($p.Id)"

    # Wait for window initialization (view model constructor, DB open, tool check).
    Start-Sleep -Seconds 2
    $p.Refresh()
    if ($p.HasExited) { throw "MediaSlim exited after the window appeared (exit code $($p.ExitCode))." }

    # Best-effort UI Automation check of the tab headers. Some non-interactive runners
    # restrict UIA; window creation above remains the mandatory smoke gate.
    try {
        Add-Type -AssemblyName UIAutomationClient
        Add-Type -AssemblyName UIAutomationTypes
        $rootElement = [System.Windows.Automation.AutomationElement]::FromHandle($p.MainWindowHandle)
        $tabCondition = [System.Windows.Automation.PropertyCondition]::new(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            [System.Windows.Automation.ControlType]::TabItem)
        $tabs = $rootElement.FindAll([System.Windows.Automation.TreeScope]::Descendants, $tabCondition)
        $names = @()
        foreach ($tab in $tabs) { $names += $tab.Current.Name }
        Write-Host "UI Automation tabs: $($names -join ' | ')"
    } catch {
        Write-Warning "UI Automation inspection unavailable: $($_.Exception.Message)"
    }
} finally {
    if ($null -ne $p) {
        try { $p.Refresh() } catch { }
        if (-not $p.HasExited) {
            try { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue } catch { }
        }
    }
}
