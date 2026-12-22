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
# -Visible opens one window per service.
#
# Logs: _api.log / _web.log / _worker.log in the repo root.

param(
    [ValidateSet('start', 'stop', 'status')] [string]$Action = 'start',
    [ValidateSet('api','web','worker','beat')] [string]$Component,
    [switch]$Visible
)

$ErrorActionPreference = 'SilentlyContinue'
$root = Split-Path -Parent $PSScriptRoot
# 端口与 OPS_* 配置：读项目根 .env（环境变量优先）
# Configuration — 读取项目根 .env（单一配置入口；环境变量优先）

if (-not $DotEnv) {
    $script:DotEnv = @{}
    $envFile = Join-Path $PSScriptRoot "..\.env"
    if (Test-Path $envFile) {
        foreach ($line in Get-Content $envFile -Encoding UTF8) {
            $t = $line.Trim()
            if (-not $t -or $t.StartsWith("#")) { continue }
            $eq = $t.IndexOf("=")
            if ($eq -lt 1) { continue }
            $k = $t.Substring(0, $eq).Trim()
            $v = $t.Substring($eq + 1).Trim().Trim('"').Trim("'")
            $script:DotEnv[$k] = $v
            # 环境变量优先：进程里已有的不覆盖
            if (-not [System.Environment]::GetEnvironmentVariable($k, "Process")) {
                [System.Environment]::SetEnvironmentVariable($k, $v, "Process")
            }
        }
    }
}
$ApiPort = if ($env:API_PORT) { [int]$env:API_PORT }  else { 8000 }
$WebPort = if ($env:WEB_PORT) { [int]$env:WEB_PORT } else { 5173 }


if ($Component) {
    Set-Location $root
    $ErrorActionPreference = 'Continue'
    $logDir = if ($env:YW_LOG_DIR) { $env:YW_LOG_DIR } else { $root }
    New-Item -ItemType Directory -Force -Path $logDir | Out-Null
    $log = Join-Path $logDir "_$Component.log"
    $exe = 'python'
    # Local compatibility: prefer the project virtualenv when present.
    $venvPy = Join-Path $root '.venv\Scripts\python.exe'
    if (Test-Path $venvPy) { $exe = $venvPy }
    $queues = 'q.ingest,q.episode,q.diagnosis,q.document,q.graph,q.metric,q.outbound,q.report,q.risk,q.maintenance,q.task,q.task.long'
    switch ($Component) {
        'api' { $params = @('-m','uvicorn','--factory','backend.app:create_app','--host','0.0.0.0','--port',$ApiPort) }
        'web' {
            Set-Location frontend
            $env:VITE_USE_MOCK = 'false'
            $env:VITE_API_TARGET = "http://127.0.0.1:$ApiPort"
            $exe = '.\node_modules\.bin\vite.cmd'
            $params = @('--host','0.0.0.0','--port',$WebPort,'--strictPort')
        }
        'worker' { $params = @('-m','celery','-A','backend.worker','worker','-Q',$queues,'--pool=solo','--loglevel=info','-n','ywops-worker@local') }
        'beat' { $params = @('-m','celery','-A','backend.worker','beat','--loglevel=info','--schedule',(Join-Path $logDir '_celerybeat-schedule')) }
    }
    & $exe @params 2>&1 | ForEach-Object { "$_" } | Tee-Object -FilePath $log
    exit $LASTEXITCODE
}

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
        Where-Object { $_.CommandLine -and $_.CommandLine -match 'stack_ctl\.ps1.*-Component (api|web|worker|beat)' }
}

function Stop-Stack {
    # Children first (by port / command line), wrappers last, so nothing is orphaned.
    foreach ($ownerId in (Get-PortOwnerId $ApiPort, $WebPort)) {
        if ($ownerId) { Stop-Process -Id $ownerId -Force -ErrorAction SilentlyContinue }
    }
    Get-WorkerProcess | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Get-BeatProcess | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Get-WrapperProcess | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}

function Show-Status {
    $api = Get-NetTCPConnection -LocalPort $ApiPort -State Listen -ErrorAction SilentlyContinue
    $web = Get-NetTCPConnection -LocalPort $WebPort -State Listen -ErrorAction SilentlyContinue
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
            $r = Invoke-WebRequest -Uri ('http://127.0.0.1:' + $ApiPort + '/healthz') -UseBasicParsing -TimeoutSec 5
            Write-Output ("healthz: {0}" -f $r.StatusCode)
        } catch {
            Write-Output ("healthz: error {0}" -f $_.Exception.Message)
        }
    }
    $wrappers = Get-WrapperProcess
    Write-Output ("wrappers: {0}" -f $(if ($wrappers) { ($wrappers | ForEach-Object { $_.ProcessId }) -join ',' } else { 'none' }))
}

function Start-Component($name) {
    $file = $PSCommandPath
    if (-not (Test-Path $file)) {
        Write-Output ("[{0}] missing launcher: {1}" -f $name, $file)
        return
    }
    if ($Visible) {
        $psArgs = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', ('"{0}"' -f $file), '-Component', $name)
        Start-Process -FilePath 'powershell.exe' -ArgumentList $psArgs -WorkingDirectory $root | Out-Null
        Write-Output ("[{0}] started (visible window)" -f $name)
    } else {
        # Detached background process: no console window is created and the service
        # does not belong to the launcher's console, so it survives the launcher exiting
        # and leaves nothing behind once it dies.
        $cmdLine = 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "{0}" -Component {1}' -f $file, $name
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
            $r = Invoke-WebRequest -Uri ('http://127.0.0.1:' + $ApiPort + '/healthz') -UseBasicParsing -TimeoutSec 3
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
        Start-Component 'api'
        Write-Output "waiting for api /healthz (up to 90s)..."
        $apiOk = Wait-Api 90

        Start-Component 'web'
        Start-Component 'worker'
        Start-Component 'beat'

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
        Write-Output "Stop:  powershell -File scripts/stack_ctl.ps1 -Action stop"
        if (-not $apiOk -or -not $webOk) { exit 1 }
    }
}
