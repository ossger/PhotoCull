# Smoke-test a frozen PhotoCull worker: start it the way the Electron shell
# does (src/main/sidecar.ts), read the one-line JSON handshake {port, token}
# from stdout, then check that GET /health answers with the expected version
# and that the handshake token opens a token-guarded route.
#
# Usage (PowerShell 7 or Windows PowerShell 5.1):
#   ./packaging/smoke-worker.ps1 -Exe apps/worker/dist-bin/photocull-worker/photocull-worker.exe -ExpectVersion 0.4.2
#   ./packaging/smoke-worker.ps1 -Exe apps/shell/release/win-unpacked/resources/worker/photocull-worker.exe
#
# Exits non-zero (throws) on any failure, so CI fails the job.

param(
    [Parameter(Mandatory = $true)][string]$Exe,
    [string]$ExpectVersion = "",
    [int]$TimeoutSec = 180
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path $Exe)) { throw "worker executable not found: $Exe" }
$Exe = (Resolve-Path $Exe).Path

$tmp = Join-Path ([System.IO.Path]::GetTempPath()) ("photocull-smoke-" + [System.IO.Path]::GetRandomFileName())
New-Item -ItemType Directory -Path $tmp | Out-Null
$outLog = Join-Path $tmp "stdout.log"
$errLog = Join-Path $tmp "stderr.log"

Write-Host "starting $Exe"
$proc = Start-Process -FilePath $Exe `
    -ArgumentList @("--host", "127.0.0.1", "--port", "0", "--print-handshake") `
    -WorkingDirectory (Split-Path -Parent $Exe) `
    -RedirectStandardOutput $outLog -RedirectStandardError $errLog `
    -NoNewWindow -PassThru

try {
    # 1. Wait for the handshake line. The first frozen start unpacks nothing
    #    (one-folder build) but still imports mediapipe/onnxruntime, so allow time.
    $handshake = $null
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while ((Get-Date) -lt $deadline) {
        if ($proc.HasExited) { throw "worker exited early with code $($proc.ExitCode)" }
        if (Test-Path $outLog) {
            $line = Get-Content -Path $outLog -ErrorAction SilentlyContinue |
                Where-Object { $_.Trim().StartsWith("{") } | Select-Object -First 1
            if ($line) { $handshake = $line | ConvertFrom-Json; break }
        }
        Start-Sleep -Milliseconds 500
    }
    if (-not $handshake) { throw "no handshake within $TimeoutSec s" }
    if (-not $handshake.port -or -not $handshake.token) { throw "malformed handshake: $line" }
    $base = "http://127.0.0.1:$($handshake.port)"
    Write-Host "handshake ok: port $($handshake.port)"

    # 2. /health is unauthenticated; the shell polls it before connecting.
    $health = Invoke-RestMethod -Uri "$base/health" -TimeoutSec 30
    if ($health.status -ne "ok") { throw "/health status was '$($health.status)'" }
    if ($ExpectVersion -and $health.version -ne $ExpectVersion) {
        throw "/health version '$($health.version)' != expected '$ExpectVersion'"
    }
    Write-Host "/health ok: version $($health.version)"

    # 3. A token-guarded route: refused without the token, served with it.
    $refused = $false
    try {
        Invoke-RestMethod -Uri "$base/shoot/progress" -TimeoutSec 30 | Out-Null
    } catch {
        $code = $_.Exception.Response.StatusCode.value__
        if ($code -eq 401) { $refused = $true } else { throw "unexpected error without token: $_" }
    }
    if (-not $refused) { throw "/shoot/progress answered without the token" }
    Invoke-RestMethod -Uri "$base/shoot/progress" -Headers @{ "X-PhotoCull-Token" = $handshake.token } -TimeoutSec 30 | Out-Null
    Write-Host "token check ok"
    Write-Host "SMOKE OK"
} catch {
    Write-Host "---- worker stderr ----"
    if (Test-Path $errLog) { Get-Content $errLog | Select-Object -Last 60 | ForEach-Object { Write-Host $_ } }
    throw
} finally {
    if (-not $proc.HasExited) { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue }
    # The one-folder bootloader may leave a child; kill the tree by image name.
    Get-Process -Name ([System.IO.Path]::GetFileNameWithoutExtension($Exe)) -ErrorAction SilentlyContinue |
        Stop-Process -Force -ErrorAction SilentlyContinue
    Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
}
