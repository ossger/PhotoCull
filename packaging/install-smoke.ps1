# Install-and-launch smoke test for the Windows NSIS installer: the layer that
# smoke-worker.ps1 cannot cover. It does what a user does and checks what the
# app writes, so a slow or failing first launch (antivirus scanning the freshly
# written files) shows up in CI instead of on a tester's PC.
#
#   1. Silent-install the installer (`/S --force-run`: electron-builder's NSIS
#      one-click template starts the app after a silent install only when
#      --force-run is given). If no PhotoCull process shows up shortly after, the
#      shell launch did not happen (a CI runner has no desktop shell to speak
#      of), so launch the installed exe directly, as the installer would.
#   2. Wait for worker.log (src/main/main.ts writes it on every launch) to show
#      "worker handshake after N ms (port P)", then require /health on that
#      port to answer with the expected version. The waits mirror the app's own
#      budget (WORKER_START_ATTEMPTS x (WORKER_HANDSHAKE_TIMEOUT_MS + the 30 s
#      /health wait) + the retry delay), so a start the app would survive does
#      not fail here. A retry that succeeded passes with a warning.
#   3. Launch PhotoCull.exe a second time: it must hand off to the open
#      instance and exit (requestSingleInstanceLock), leaving the log untouched
#      (a second instance would rotate worker.log to worker.prev.log), the
#      worker count unchanged, and /health still answering.
#
# On any failure it prints the log contents and throws, so CI fails the job.
#
# Usage (PowerShell 7 or Windows PowerShell 5.1; per-user install, so no admin):
#   ./packaging/install-smoke.ps1 -Installer apps/shell/release/PhotoCull-0.4.3-Windows-x64.exe -ExpectVersion 0.4.3
#
# It installs over any existing PhotoCull and leaves it installed. It replaces
# %APPDATA%\@photocull\shell\logs\worker.log, so run it on a CI runner or a test
# PC, not on a machine whose log you still need.

param(
    [Parameter(Mandatory = $true)][string]$Installer,
    [string]$ExpectVersion = "",
    # Where to copy the logs and the Defender status for upload/inspection.
    [string]$OutDir = (Join-Path ([System.IO.Path]::GetTempPath()) "photocull-install-smoke"),
    # The app's own start budget (main.ts): attempts, per-attempt handshake
    # timeout, and the /health wait that follows each handshake.
    [int]$WorkerAttempts = 2,
    [int]$HandshakeTimeoutSec = 120,
    [int]$HealthBudgetSec = 30,
    # Slack on top of the app's budget for process start and polling.
    [int]$SlackSec = 30,
    [int]$InstallTimeoutSec = 300,
    [int]$SecondLaunchTimeoutSec = 30
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path $Installer)) { throw "installer not found: $Installer" }
$Installer = (Resolve-Path $Installer).Path
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$OutDir = (Resolve-Path $OutDir).Path

$startBudgetSec = $WorkerAttempts * ($HandshakeTimeoutSec + $HealthBudgetSec) + 2 + $SlackSec

function Write-Step([string]$m) { Write-Host ("[{0}] {1}" -f (Get-Date -Format "HH:mm:ss"), $m) }

# The log folder is %APPDATA%\@photocull\shell\logs (userData of the package
# "@photocull/shell" + "logs"). If Electron ever names it differently, search.
function Find-LogDir {
    $expected = Join-Path $env:APPDATA "@photocull\shell\logs"
    if (Test-Path (Join-Path $expected "worker.log")) { return $expected }
    $hit = Get-ChildItem -Path $env:APPDATA -Filter "worker.log" -Recurse -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($hit) { return $hit.DirectoryName }
    return $expected
}

# Read a file the app still has open for writing.
function Read-Shared([string]$File) {
    if (-not (Test-Path $File)) { return "" }
    try {
        $fs = [System.IO.File]::Open($File, "Open", "Read", "ReadWrite,Delete")
        try {
            $sr = New-Object System.IO.StreamReader($fs)
            return $sr.ReadToEnd()
        } finally { $fs.Dispose() }
    } catch { return "" }
}

function Get-WorkerCount { @(Get-Process -Name "photocull-worker" -ErrorAction SilentlyContinue).Count }
function Get-AppCount { @(Get-Process -Name "PhotoCull" -ErrorAction SilentlyContinue).Count }

function Get-DefenderSummary {
    try {
        $s = Get-MpComputerStatus
        return ("RealTimeProtectionEnabled={0} AntivirusEnabled={1} AMServiceEnabled={2}" -f `
            $s.RealTimeProtectionEnabled, $s.AntivirusEnabled, $s.AMServiceEnabled)
    } catch { return "Get-MpComputerStatus unavailable: $($_.Exception.Message)" }
}

$logDir = Find-LogDir
$logFile = Join-Path $logDir "worker.log"
$prevFile = Join-Path $logDir "worker.prev.log"
$installedExe = Join-Path $env:LOCALAPPDATA "Programs\PhotoCull\PhotoCull.exe"
$launchedBy = "installer (--force-run)"

function Save-Diagnostics([string]$Reason) {
    try {
        $dir = Find-LogDir
        $lf = Join-Path $dir "worker.log"
        $pf = Join-Path $dir "worker.prev.log"
        if (Test-Path $lf) { Copy-Item $lf (Join-Path $OutDir "worker.log") -Force }
        if (Test-Path $pf) { Copy-Item $pf (Join-Path $OutDir "worker.prev.log") -Force }
        $meta = @(
            "result: $Reason",
            "installer: $Installer",
            "installed exe: $installedExe (exists: $(Test-Path $installedExe))",
            "launched by: $launchedBy",
            "defender: $(Get-DefenderSummary)",
            "PhotoCull processes: $(Get-AppCount); worker processes: $(Get-WorkerCount)"
        )
        $meta | Set-Content -Path (Join-Path $OutDir "install-smoke.txt") -Encoding UTF8
    } catch { Write-Host "could not save diagnostics: $_" }
}

$ok = $false
try {
    Write-Step "defender: $(Get-DefenderSummary)"

    # --- 1. install ---------------------------------------------------------
    # Clear an older log so the one we read is from this launch.
    foreach ($f in @($logFile, $prevFile)) { Remove-Item $f -Force -ErrorAction SilentlyContinue }

    Write-Step "installing: $Installer /S --force-run"
    $inst = Start-Process -FilePath $Installer -ArgumentList @("/S", "--force-run") -PassThru
    if (-not $inst.WaitForExit($InstallTimeoutSec * 1000)) {
        throw "the installer did not finish within $InstallTimeoutSec s"
    }
    if ($inst.ExitCode -ne 0) { throw "the installer exited with code $($inst.ExitCode)" }
    if (-not (Test-Path $installedExe)) {
        # electron-builder names the per-user folder after the package name
        # (@photocull/shell -> "@photocullshell"), not the product name.
        $candidates = @(
            (Join-Path $env:LOCALAPPDATA "Programs\@photocullshell\PhotoCull.exe"),
            (Join-Path $env:ProgramFiles "PhotoCull\PhotoCull.exe")
        )
        $found = $candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
        if (-not $found) {
            $found = Get-ChildItem -Path (Join-Path $env:LOCALAPPDATA "Programs") -Filter "PhotoCull.exe" -Recurse -ErrorAction SilentlyContinue |
                Select-Object -First 1 -ExpandProperty FullName
        }
        if ($found) { $installedExe = $found }
        else { throw "installed exe not found under $env:LOCALAPPDATA\Programs or $env:ProgramFiles" }
    }
    Write-Step "installed: $installedExe"

    # --force-run starts the app asynchronously through the shell. Give it a
    # short window; if nothing starts, launch it the way the installer would.
    $deadline = (Get-Date).AddSeconds(30)
    while ((Get-AppCount) -eq 0 -and -not (Test-Path (Join-Path (Find-LogDir) "worker.log")) -and (Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 500
    }
    if ((Get-AppCount) -eq 0 -and -not (Test-Path (Join-Path (Find-LogDir) "worker.log"))) {
        Write-Host "::warning::--force-run did not start PhotoCull within 30 s (no desktop shell?); launching the installed exe directly"
        $launchedBy = "direct launch (--force-run started nothing)"
        Start-Process -FilePath $installedExe | Out-Null
    } else {
        Write-Step "PhotoCull was started by the installer"
    }

    # --- 2. wait for a healthy worker ----------------------------------------
    Write-Step "waiting up to $startBudgetSec s for the worker handshake in worker.log"
    $logDir = Find-LogDir
    $logFile = Join-Path $logDir "worker.log"
    $port = $null
    $handshakeMs = 0
    $deadline = (Get-Date).AddSeconds($startBudgetSec)
    $log = ""
    while ((Get-Date) -lt $deadline) {
        $logDir = Find-LogDir
        $logFile = Join-Path $logDir "worker.log"
        $log = Read-Shared $logFile
        $m = [regex]::Match($log, "worker handshake after (\d+) ms \(port (\d+)\)")
        if ($m.Success) { $port = [int]$m.Groups[2].Value; $handshakeMs = [int]$m.Groups[1].Value; break }
        if ($log -match "attempt $WorkerAttempts failed") {
            throw "the worker failed to start on all $WorkerAttempts attempts (the app shows its error dialog)"
        }
        if ((Get-AppCount) -eq 0 -and $log -ne "") {
            throw "PhotoCull exited before the worker was ready"
        }
        Start-Sleep -Milliseconds 1000
    }
    if (-not $port) {
        if ($log -eq "") { throw "no worker.log appeared in $logDir within $startBudgetSec s (the app never got as far as opening it)" }
        throw "no worker handshake in worker.log within $startBudgetSec s"
    }
    Write-Step "worker handshake after $handshakeMs ms, port $port"
    if ($log -match "attempt 1 failed") {
        Write-Host "::warning::the first worker start failed and the retry succeeded (the slow-first-launch case); see the log"
    }
    if ($ExpectVersion -and $log -notmatch ("PhotoCull " + [regex]::Escape($ExpectVersion) + " ")) {
        throw "worker.log does not name version $ExpectVersion in its first line"
    }

    # /health is unauthenticated. The app waits up to $HealthBudgetSec for it.
    $health = $null
    $deadline = (Get-Date).AddSeconds($HealthBudgetSec + $SlackSec)
    while ((Get-Date) -lt $deadline) {
        try { $health = Invoke-RestMethod -Uri "http://127.0.0.1:$port/health" -TimeoutSec 5; break }
        catch { Start-Sleep -Milliseconds 500 }
    }
    if (-not $health) { throw "the worker gave a handshake but /health on port $port never answered" }
    if ($health.status -ne "ok") { throw "/health status was '$($health.status)'" }
    if ($ExpectVersion -and $health.version -ne $ExpectVersion) {
        throw "/health version '$($health.version)' != expected '$ExpectVersion'"
    }
    Write-Step "/health ok: version $($health.version)"

    # Informational: did the app open a window? (Not a failure on a runner.)
    $win = Get-Process -Name "PhotoCull" -ErrorAction SilentlyContinue |
        Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
    if ($win) { Write-Step "main window present: '$($win.MainWindowTitle)'" }
    else { Write-Step "no main window handle seen (normal on a headless runner)" }

    # --- 3. second launch must hand off and exit ------------------------------
    $workersBefore = Get-WorkerCount
    if ($workersBefore -lt 1) { throw "no photocull-worker process is running although /health answered" }
    $logBefore = Read-Shared $logFile
    $startsBefore = ([regex]::Matches($logBefore, "starting worker:")).Count

    Write-Step "second launch: $installedExe"
    $second = Start-Process -FilePath $installedExe -PassThru
    if (-not $second.WaitForExit($SecondLaunchTimeoutSec * 1000)) {
        throw "the second PhotoCull.exe was still running after $SecondLaunchTimeoutSec s (it should hand off to the open instance and exit)"
    }
    Write-Step "second launch exited with code $($second.ExitCode)"
    Start-Sleep -Seconds 3   # let a wrongly started second worker show itself

    $workersAfter = Get-WorkerCount
    if ($workersAfter -ne $workersBefore) {
        throw "worker processes went from $workersBefore to $workersAfter after the second launch"
    }
    if (Test-Path (Join-Path $logDir "worker.prev.log")) {
        throw "worker.prev.log appeared: the second launch opened a new log, so it ran as a second instance"
    }
    $logAfter = Read-Shared $logFile
    $startsAfter = ([regex]::Matches($logAfter, "starting worker:")).Count
    if ($startsAfter -ne $startsBefore) {
        throw "worker.log shows $startsAfter worker starts after the second launch (was $startsBefore)"
    }
    try { Invoke-RestMethod -Uri "http://127.0.0.1:$port/health" -TimeoutSec 10 | Out-Null }
    catch { throw "/health on port $port stopped answering after the second launch: $_" }
    Write-Step "second launch handed off: one worker, log untouched, /health still ok"

    $ok = $true
    Write-Host "INSTALL SMOKE OK"
} catch {
    $reason = $_.Exception.Message
    Write-Host "::error::install smoke failed: $reason"
    Write-Host "---- failure: $reason ----"
    $lf = Join-Path (Find-LogDir) "worker.log"
    Write-Host "---- $lf ----"
    $t = Read-Shared $lf
    if ($t) { Write-Host $t } else { Write-Host "(missing or empty)" }
    $pf = Join-Path (Find-LogDir) "worker.prev.log"
    if (Test-Path $pf) { Write-Host "---- $pf ----"; Write-Host (Read-Shared $pf) }
    Write-Host "---- processes ----"
    Get-Process -Name "PhotoCull", "photocull-worker" -ErrorAction SilentlyContinue |
        Format-Table Id, ProcessName, StartTime -AutoSize | Out-String | Write-Host
    Write-Host "---- defender ----"
    Write-Host (Get-DefenderSummary)
    Save-Diagnostics $reason
    throw
} finally {
    if ($ok) { Save-Diagnostics "ok" }
    Get-Process -Name "PhotoCull", "photocull-worker" -ErrorAction SilentlyContinue |
        Stop-Process -Force -ErrorAction SilentlyContinue
}
