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

# Startup-failure smoke: point MEDIASLIM_DATA_DIR at a regular file. An explicit
# data directory must not be silently replaced; the app must show an actionable
# dialog and exit with code 1 instead of terminating with an unhandled exception.
$badDir = Join-Path ([IO.Path]::GetTempPath()) ("mediaslim-bad-data-" + [Guid]::NewGuid().ToString("N"))
$previousDataDir = $env:MEDIASLIM_DATA_DIR
$p2 = $null
try {
    Set-Content -LiteralPath $badDir -Value "not a directory" -Encoding ascii
    $env:MEDIASLIM_DATA_DIR = $badDir
    $p2 = Start-Process -FilePath $exe -PassThru -WorkingDirectory $app
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    $seenDialog = $false
    while ((Get-Date) -lt $deadline) {
        if ($p2.HasExited) { throw "MediaSlim exited without showing a data-directory error dialog (exit code $($p2.ExitCode))." }
        $p2.Refresh()
        if ($p2.MainWindowHandle -ne [IntPtr]::Zero) { $seenDialog = $true; break }
        Start-Sleep -Milliseconds 300
    }
    if (-not $seenDialog) { throw "MediaSlim did not show a data-directory error dialog within $TimeoutSeconds seconds." }
    Write-Host "Data-directory error dialog appeared: title='$($p2.MainWindowTitle)'"
    if ($p2.MainWindowTitle -notlike '*启动失败*') {
        throw "Unexpected dialog title '$($p2.MainWindowTitle)'; expected the MediaSlim startup-failure dialog."
    }

    # UIAutomation cannot see the text/buttons of this native Win32 MessageBox on the hosted
    # runner. Read its static text and click its button through Win32 child-window APIs.
    if (-not ('MediaSlimSmokeNative' -as [type])) {
        Add-Type @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public static class MediaSlimSmokeNative
{
    private delegate bool EnumProc(IntPtr hWnd, IntPtr lParam);
    [DllImport("user32.dll")] private static extern bool EnumChildWindows(IntPtr parent, EnumProc callback, IntPtr lParam);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetClassName(IntPtr hWnd, StringBuilder name, int maxCount);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetWindowText(IntPtr hWnd, StringBuilder text, int maxCount);
    [DllImport("user32.dll")] private static extern IntPtr SendMessage(IntPtr hWnd, uint message, IntPtr wParam, IntPtr lParam);
    private static List<string> _texts = new List<string>();
    private static IntPtr _button = IntPtr.Zero;
    private static string ClassName(IntPtr hWnd)
    {
        var name = new StringBuilder(128);
        GetClassName(hWnd, name, name.Capacity);
        return name.ToString();
    }
    private static bool CollectText(IntPtr hWnd, IntPtr lParam)
    {
        if (ClassName(hWnd) == "Static")
        {
            var text = new StringBuilder(4096);
            GetWindowText(hWnd, text, text.Capacity);
            _texts.Add(text.ToString());
        }
        return true;
    }
    private static bool FindButton(IntPtr hWnd, IntPtr lParam)
    {
        if (_button == IntPtr.Zero && ClassName(hWnd) == "Button") _button = hWnd;
        return true;
    }
    public static string GetDialogText(IntPtr dialog)
    {
        _texts = new List<string>();
        EnumChildWindows(dialog, CollectText, IntPtr.Zero);
        return string.Join("\n", _texts);
    }
    public static bool ClickFirstButton(IntPtr dialog)
    {
        _button = IntPtr.Zero;
        EnumChildWindows(dialog, FindButton, IntPtr.Zero);
        if (_button == IntPtr.Zero) return false;
        SendMessage(_button, 0x00F5, IntPtr.Zero, IntPtr.Zero); // BM_CLICK
        return true;
    }
}
'@
    }
    $dialogText = [MediaSlimSmokeNative]::GetDialogText($p2.MainWindowHandle)
    if ([string]::IsNullOrWhiteSpace($dialogText)) {
        Write-Warning "Could not read text from the native startup-failure dialog; checking the title only."
    }
    elseif ($dialogText -notmatch '数据目录' -or $dialogText -notmatch 'MEDIASLIM_DATA_DIR') {
        throw "Data-directory error dialog did not contain the expected message: $dialogText"
    }
    if (-not [MediaSlimSmokeNative]::ClickFirstButton($p2.MainWindowHandle)) {
        throw "Data-directory error dialog has no Win32 button to dismiss."
    }
    if (-not $p2.WaitForExit(15000)) { throw "MediaSlim did not exit after dismissing the data-directory error dialog." }
    if ($p2.ExitCode -ne 1) { throw "MediaSlim exited with code $($p2.ExitCode) after a data-directory error; expected 1." }
    Write-Host "Invalid data-directory smoke passed: dialog shown, process exited gracefully with code 1."
} finally {
    $env:MEDIASLIM_DATA_DIR = $previousDataDir
    if ($null -ne $p2) {
        try { $p2.Refresh() } catch { }
        if (-not $p2.HasExited) {
            try { Stop-Process -Id $p2.Id -Force -ErrorAction SilentlyContinue } catch { }
        }
    }
    Remove-Item -LiteralPath $badDir -Force -ErrorAction SilentlyContinue
}
