# Local dev stack controller (Windows PowerShell 5.1)
#
# Usage:
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts/stack_ctl.ps1 -Action start
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts/stack_ctl.ps1 -Action start -Visible
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts/stack_ctl.ps1 -Action stop
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts/stack_ctl.ps1 -Action status
#
# Default start is hidden: services run in background, no console window is left
# on the desktop, and nothing stays behind after a service dies.
# -Visible opens one window per service; that window closes itself when the
# service exits (run_*.ps1 no longer waits for Enter unless -Pause is passed).
#
# Logs: _api.log / _web.log / _worker.log in the repo root.
# ASCII only on purpose: PowerShell 5.1 reads BOM-less scripts as GBK.

param(
    [ValidateSet('start', 'stop', 'status')] [string]$Action = 'start',
    [switch]$Visible
)

$ErrorActionPreference = 'SilentlyContinue'
$root = Split-Path -Parent $PSScriptRoot

function Get-PortOwnerId([int[]]$Ports) {
    Get-NetTCPConnection -LocalPort $Ports -State Listen -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty OwningProcess -Unique
}

function Get-WorkerProcess {
    Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and $_.CommandLine -like '*backend.worker*' -and $_.CommandLine -like '*worker*' -and $_.CommandLine -notmatch 'beat' }
}

function Get-BeatProcess {
    Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and $_.CommandLine -like '*backend.worker*' -and $_.CommandLine -match 'beat' }
}

function Get-WrapperProcess {
    Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and $_.CommandLine -match 'run_(api|web|worker|beat)_local\.ps1' }
}

function Stop-Stack {
    # Children first (by port / command line), wrappers last, so nothing is orphaned.
    foreach ($ownerId in (Get-PortOwnerId 8000, 5173)) {
        if ($ownerId) { Stop-Process -Id $ownerId -Force -ErrorAction SilentlyContinue }
    }
    Get-WorkerProcess | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Get-BeatProcess | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Get-WrapperProcess | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}

function Show-Status {
    $api = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue
    $web = Get-NetTCPConnection -LocalPort 5173 -State Listen -ErrorAction SilentlyContinue
    $worker = Get-WorkerProcess
    $beat = Get-BeatProcess

    if ($api) { Write-Output ("api    : listening pid={0}" -f $api[0].OwningProcess) }
    else { Write-Output "api    : down" }

    if ($web) { Write-Output ("web    : listening pid={0}" -f $web[0].OwningProcess) }
    else { Write-Output "web    : down" }

    if ($worker) { Write-Output ("worker : running pid={0}" -f (($worker | ForEach-Object { $_.ProcessId }) -join ',')) }
    else { Write-Output "worker : down" }

    if ($beat) { Write-Output ("beat   : running pid={0}" -f (($beat | ForEach-Object { $_.ProcessId }) -join ',')) }
    else { Write-Output "beat   : down" }

    if ($api) {
        try {
            $r = Invoke-WebRequest -Uri 'http://127.0.0.1:8000/healthz' -UseBasicParsing -TimeoutSec 5
            Write-Output ("healthz: {0}" -f $r.StatusCode)
        } catch {
            Write-Output ("healthz: error {0}" -f $_.Exception.Message)
        }
    }
    $wrappers = Get-WrapperProcess
    Write-Output ("wrappers: {0}" -f $(if ($wrappers) { ($wrappers | ForEach-Object { $_.ProcessId }) -join ',' } else { 'none' }))
}

function Start-Component($name, $scriptName) {
    $file = Join-Path $PSScriptRoot $scriptName
    if (-not (Test-Path $file)) {
        Write-Output ("[{0}] missing launcher: {1}" -f $name, $file)
        return
    }
    if ($Visible) {
        # Visible window; run_*.ps1 exits as soon as the service exits, so the window goes away.
        $psArgs = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', ('"{0}"' -f $file))
        Start-Process -FilePath 'powershell.exe' -ArgumentList $psArgs -WorkingDirectory $root | Out-Null
        Write-Output ("[{0}] started (visible window)" -f $name)
    } else {
        # Detached background process: no console window is created and the service
        # does not belong to the launcher's console, so it survives the launcher exiting
        # and leaves nothing behind once it dies.
        $cmdLine = 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "{0}"' -f $file
        $r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
            CommandLine      = $cmdLine
            CurrentDirectory = $root
        }
        if ($r.ReturnValue -eq 0) {
            Write-Output ("[{0}] started (hidden, pid={1})" -f $name, $r.ProcessId)
        } else {
            Write-Output ("[{0}] failed to start (Win32_Process.Create rc={1})" -f $name, $r.ReturnValue)
        }
    }
}

function Wait-Api([int]$TimeoutSec) {
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while ((Get-Date) -lt $deadline) {
        try {
            $r = Invoke-WebRequest -Uri 'http://127.0.0.1:8000/healthz' -UseBasicParsing -TimeoutSec 3
            if ($r.StatusCode -eq 200) { return $true }
        } catch { }
        Start-Sleep -Milliseconds 1500
    }
    return $false
}

function Wait-Port([int]$Port, [int]$TimeoutSec) {
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while ((Get-Date) -lt $deadline) {
        if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) { return $true }
        Start-Sleep -Milliseconds 1000
    }
    return $false
}

switch ($Action) {
    'stop' {
        Stop-Stack
        Start-Sleep -Milliseconds 500
        Write-Output "stopped."
    }
    'status' {
        Show-Status
    }
    default {
        Write-Output "stopping previous instance (if any)..."
        Stop-Stack
        Start-Sleep -Seconds 2

        # API first. The Vite dev server proxies /api to 127.0.0.1:8000, and a browser
        # tab left open at :5173 would otherwise log ECONNREFUSED until uvicorn listens.
        Start-Component 'api' 'run_api_local.ps1'
        Write-Output "waiting for api /healthz (up to 90s)..."
        $apiOk = Wait-Api 90

        Start-Component 'web' 'run_web_local.ps1'
        Start-Component 'worker' 'run_worker_local.ps1'
        Start-Component 'beat' 'run_beat_local.ps1'

        $webOk = Wait-Port 5173 60

        Write-Output ""
        if ($apiOk) { Write-Output "API:   http://127.0.0.1:8000/healthz  OK" }
        else { Write-Output "API:   NOT READY - check _api.log (web will proxy-error until it is up)" }
        if ($webOk) { Write-Output "Web:   http://127.0.0.1:5173/  OK" }
        else { Write-Output "Web:   NOT READY - check _web.log" }
        Write-Output "Login: admin / Admin@12345"
        Write-Output ""
        Write-Output "Logs:  _api.log / _web.log / _worker.log / _beat.log (repo root)"
        Write-Output "Mode:  $(if ($Visible) { 'visible windows, each closes when its service exits' } else { 'hidden background, no window left behind' })"
        Write-Output "Stop:  cmd /c scripts\stop_stack.bat"
        if (-not $apiOk -or -not $webOk) { exit 1 }
    }
}
