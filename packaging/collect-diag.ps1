# Collect PhotoCull diagnostics on a Windows PC into one zip, and copy it to a
# machine you name. For a tester (or the maintainer) whose first launch was
# slow or failed. Nothing is uploaded anywhere but the destination you give.
#
# Gathers:
#   - the worker logs, current and previous (worker.log, worker.prev.log)
#   - the installed PhotoCull version and Windows version
#   - Get-MpComputerStatus (Microsoft Defender state)
#   - the last 50 events of "Microsoft-Windows-Windows Defender/Operational"
#     (may need an elevated prompt; the error is recorded if it does)
# The logs hold file paths from the folders you opened, so send the zip only to
# someone you trust.
#
# Usage (PowerShell 7 or Windows PowerShell 5.1; scp.exe ships with Windows 10+):
#   ./collect-diag.ps1 -Dest user@host:path/to/folder/
# -Dest is scp-style: [user@]host:path. A path without a leading slash is
# relative to that user's home folder on the destination. If the copy fails
# the zip is kept and its path is printed, so it can be sent some other way.

param(
    [Parameter(Mandatory = $true)][string]$Dest,
    [int]$Events = 50
)

$ErrorActionPreference = "Continue"

if ($Dest -notmatch '^[^\s:]+:.+') {
    throw "-Dest must look like user@host:path (scp style); got '$Dest'"
}

$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$work = Join-Path ([System.IO.Path]::GetTempPath()) "photocull-diag-$stamp"
New-Item -ItemType Directory -Force -Path $work | Out-Null

# --- worker logs --------------------------------------------------------------
$logDir = Join-Path $env:APPDATA "@photocull\shell\logs"
if (-not (Test-Path (Join-Path $logDir "worker.log"))) {
    $hit = Get-ChildItem -Path $env:APPDATA -Filter "worker.log" -Recurse -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($hit) { $logDir = $hit.DirectoryName }
}
$found = 0
foreach ($name in @("worker.log", "worker.prev.log")) {
    $f = Join-Path $logDir $name
    if (Test-Path $f) {
        try {
            # The app may still hold worker.log open; read it shared.
            $fs = [System.IO.File]::Open($f, "Open", "Read", "ReadWrite,Delete")
            try {
                $out = [System.IO.File]::Create((Join-Path $work $name))
                try { $fs.CopyTo($out) } finally { $out.Dispose() }
            } finally { $fs.Dispose() }
            $found++
        } catch { "could not read ${f}: $_" | Add-Content (Join-Path $work "notes.txt") }
    }
}
if ($found -eq 0) { "no worker.log found under $env:APPDATA (looked in $logDir)" | Add-Content (Join-Path $work "notes.txt") }

# --- versions -----------------------------------------------------------------
$info = New-Object System.Collections.Generic.List[string]
$info.Add("collected: $((Get-Date).ToString('o'))")
$info.Add("PowerShell: $($PSVersionTable.PSVersion)")
try {
    $os = Get-CimInstance Win32_OperatingSystem
    $info.Add("Windows: $($os.Caption) $($os.Version) build $($os.BuildNumber) $($os.OSArchitecture)")
} catch { $info.Add("Windows: unavailable ($_)") }
$exe = @(
    (Join-Path $env:LOCALAPPDATA "Programs\@photocullshell\PhotoCull.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\PhotoCull\PhotoCull.exe"),
    (Join-Path $env:ProgramFiles "PhotoCull\PhotoCull.exe")
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $exe) {
    $exe = Get-ChildItem -Path (Join-Path $env:LOCALAPPDATA "Programs") -Filter "PhotoCull.exe" -Recurse -ErrorAction SilentlyContinue |
        Select-Object -First 1 -ExpandProperty FullName
}
if (-not $exe) { $exe = "(not found)" }
if (Test-Path $exe) {
    $vi = (Get-Item $exe).VersionInfo
    $info.Add("PhotoCull exe: $exe")
    $info.Add("PhotoCull version: $($vi.ProductVersion) (file $($vi.FileVersion))")
    $info.Add("PhotoCull installed: $((Get-Item $exe).CreationTime.ToString('o'))")
} else {
    $info.Add("PhotoCull exe: not found in the per-user or Program Files install folders")
}
$info.Add("PhotoCull processes running: $(@(Get-Process -Name 'PhotoCull','photocull-worker' -ErrorAction SilentlyContinue).Count)")
$info | Set-Content -Path (Join-Path $work "system.txt") -Encoding UTF8

# --- Defender -----------------------------------------------------------------
try {
    Get-MpComputerStatus | Format-List * | Out-String -Width 200 |
        Set-Content -Path (Join-Path $work "defender-status.txt") -Encoding UTF8
} catch { "Get-MpComputerStatus failed: $_" | Set-Content -Path (Join-Path $work "defender-status.txt") -Encoding UTF8 }

try {
    Get-WinEvent -LogName "Microsoft-Windows-Windows Defender/Operational" -MaxEvents $Events -ErrorAction Stop |
        Format-List TimeCreated, Id, LevelDisplayName, Message | Out-String -Width 200 |
        Set-Content -Path (Join-Path $work "defender-events.txt") -Encoding UTF8
} catch {
    "Could not read the Defender event log (try an elevated prompt): $_" |
        Set-Content -Path (Join-Path $work "defender-events.txt") -Encoding UTF8
}

# --- zip ----------------------------------------------------------------------
$zip = Join-Path ([System.IO.Path]::GetTempPath()) "photocull-diag-$stamp.zip"
Compress-Archive -Path (Join-Path $work "*") -DestinationPath $zip -Force
Remove-Item -Recurse -Force $work -ErrorAction SilentlyContinue
Write-Host "diagnostics zip: $zip"

# --- send ---------------------------------------------------------------------
$scp = Get-Command scp.exe -ErrorAction SilentlyContinue
if (-not $scp) {
    Write-Host "scp.exe not found (Settings > Optional features > OpenSSH Client). Send the zip by hand: $zip"
    exit 1
}
Write-Host "copying to $Dest (you may be asked for a password)"
& $scp.Source $zip $Dest
if ($LASTEXITCODE -ne 0) {
    Write-Host "scp failed (exit $LASTEXITCODE). The zip is kept at $zip; send it by hand."
    exit 1
}
Write-Host "sent: $Dest"
