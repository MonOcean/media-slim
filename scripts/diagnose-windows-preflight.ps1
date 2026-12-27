[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$Path
)

# One-shot diagnostics for a MediaSlim preflight "root write/delete probe failed" error.
# It performs the same .NET FileStream create as the probe, plus comparison tests, and
# prints ACL / identity / volume / filter-driver context. No media files are modified.

$ErrorActionPreference = "Continue"
$report = New-Object System.Collections.Generic.List[string]
function Add-Line([string]$text) {
    $report.Add($text) | Out-Null
    Write-Host $text
}

Add-Line "MediaSlim preflight diagnostics $(Get-Date -Format o)"
Add-Line ("OS: " + [Environment]::OSVersion.VersionString)
Add-Line ("PowerShell: " + $PSVersionTable.PSVersion)
try {
    $item = Get-Item -LiteralPath $Path -Force -ErrorAction Stop
} catch {
    Add-Line ("Path error: " + $_.Exception.Message)
    exit 2
}
$full = $item.FullName
Add-Line ("Path: " + $full)
Add-Line ("Is directory: " + $item.PSIsContainer)
Add-Line ("Attributes: " + $item.Attributes)
if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
    Add-Line ("Reparse target: " + $item.Target)
}

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
Add-Line ("User: " + $identity.Name)
Add-Line ("Elevated (Administrators token): " + $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator))
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Add-Line "Note: fltmc / driver details may need an Administrator PowerShell; the ACL and create tests still work unelevated."
}
try {
    $groups = (& whoami.exe /groups) -join "`n"
    $mandatory = ($groups -split "`n" | Where-Object { $_ -match 'S-1-16-' -or $_ -match 'Mandatory' }) -join "`n"
    Add-Line ("Integrity: " + $mandatory.Trim())
} catch { }

Add-Line ""
Add-Line "--- icacls ---"
try { Add-Line (((& icacls.exe $full) -join "`n").Trim()) } catch { Add-Line ("icacls failed: " + $_.Exception.Message) }
try {
    $acl = Get-Acl -LiteralPath $full
    Add-Line ("Owner: " + $acl.Owner)
    Add-Line ("Group: " + $acl.Group)
    Add-Line "Access rules:"
    foreach ($rule in @($acl.Access)) {
        Add-Line ("  {0} | {1} | {2} | inherited={3}" -f $rule.IdentityReference, $rule.FileSystemRights, $rule.AccessControlType, $rule.IsInherited)
    }
} catch { Add-Line ("Get-Acl failed: " + $_.Exception.Message) }

Add-Line ""
Add-Line "--- volume ---"
$root = [IO.Path]::GetPathRoot($full)
try { Add-Line (((& fsutil.exe fsinfo volumeinfo $root) -join "`n").Trim()) } catch { Add-Line ("fsutil failed: " + $_.Exception.Message) }
try {
    $drive = $root.TrimEnd('\').TrimEnd(':')
    Add-Line ((Get-CimInstance Win32_LogicalDisk -Filter ("DeviceID='{0}:'" -f $drive) | Format-List * | Out-String).Trim())
} catch { Add-Line ("Win32_LogicalDisk failed: " + $_.Exception.Message) }

Add-Line ""
Add-Line "--- file system filter drivers (fltmc) ---"
try { Add-Line (((& fltmc.exe filters) -join "`n").Trim()) } catch { Add-Line ("fltmc filters failed: " + $_.Exception.Message) }
try { Add-Line (((& fltmc.exe instances -v $root) -join "`n").Trim()) } catch { Add-Line ("fltmc instances failed: " + $_.Exception.Message) }
try {
    Add-Line "Non-Microsoft driver files under system32\drivers (for reference):"
    Get-ChildItem (Join-Path $env:WINDIR "System32\drivers") -Filter "*.sys" -ErrorAction SilentlyContinue |
        Where-Object { $_.VersionInfo.CompanyName -and $_.VersionInfo.CompanyName -notmatch 'Microsoft' } |
        Sort-Object Name |
        ForEach-Object { Add-Line ("  {0} | {1} | {2}" -f $_.Name, $_.VersionInfo.CompanyName, $_.VersionInfo.FileVersion) }
} catch { }

Add-Line ""
Add-Line "--- create tests (same API as preflight) ---"
function Get-RootException($exception) {
    $ex = $exception
    while ($ex.InnerException) { $ex = $ex.InnerException }
    return $ex
}
function Test-FileCreate([string]$fileName) {
    $probe = Join-Path $full $fileName
    try {
        $stream = [IO.File]::Open($probe, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
        try {
            $stream.WriteByte(0x4D)
            $stream.Flush()
        } finally {
            $stream.Dispose()
        }
        $size = (Get-Item -LiteralPath $probe -Force).Length
        $deleteOk = $false
        try { Remove-Item -LiteralPath $probe -Force -ErrorAction Stop; $deleteOk = -not (Test-Path -LiteralPath $probe) } catch { }
        Add-Line ("OK create+write+delete={4}: {0} (size={1})" -f $fileName, $size, "", "", $deleteOk)
    } catch {
        $ex = Get-RootException $_.Exception
        Add-Line ("FAIL create: {0}`n  {1} (0x{2:X8}): {3}" -f $fileName, $ex.GetType().FullName, $ex.HResult, $ex.Message)
        try { if (Test-Path -LiteralPath $probe) { Remove-Item -LiteralPath $probe -Force -ErrorAction SilentlyContinue } } catch { }
    }
}
$tag = [Guid]::NewGuid().ToString("N")
Test-FileCreate (".mediaslim.diagnose." + $tag + ".tmp")
Test-FileCreate ("mediaslim-diagnose-" + $tag + ".tmp")

$dirProbe = Join-Path $full ("mediaslim-diagnose-dir-" + $tag)
try {
    [void][IO.Directory]::CreateDirectory($dirProbe)
    Add-Line ("OK create directory: " + [IO.Path]::GetFileName($dirProbe))
    try { [IO.Directory]::Delete($dirProbe, $false); Add-Line "OK delete directory" } catch { Add-Line ("FAIL delete directory: " + $_.Exception.Message) }
} catch {
    $ex = Get-RootException $_.Exception
    Add-Line ("FAIL create directory: {0} (0x{1:X8}): {2}" -f $ex.GetType().FullName, $ex.HResult, $ex.Message)
}

$side = Join-Path $env:TEMP ("mediaslim-diagnose-temp-" + $tag + ".tmp")
try {
    [IO.File]::WriteAllText($side, "ok")
    Add-Line "OK control file in TEMP"
    Remove-Item -LiteralPath $side -Force -ErrorAction SilentlyContinue
} catch {
    $ex = Get-RootException $_.Exception
    Add-Line ("FAIL control file in TEMP: {0} (0x{1:X8}): {2}" -f $ex.GetType().FullName, $ex.HResult, $ex.Message)
}

Add-Line ""
$reportPath = Join-Path $env:TEMP ("MediaSlim-preflight-diagnostics-" + (Get-Date -Format "yyyyMMdd-HHmmss") + ".txt")
try {
    $report | Set-Content -LiteralPath $reportPath -Encoding UTF8
    Write-Host ""
    Write-Host ("Report saved: " + $reportPath)
    Write-Host "请检查/脱敏后把这个 txt 的内容发给我。"
} catch {
    Write-Host ("Could not save report: " + $_.Exception.Message)
}
