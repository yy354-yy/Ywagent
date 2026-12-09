# Local dev API launcher (Windows PowerShell 5.1)
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File scripts/run_api_local.ps1
# The window closes automatically when uvicorn exits; pass -Pause to keep it open.
# -NoPause is accepted for backwards compatibility and is ignored.
# Local all-in-one defaults; root .env (loaded first) and existing env vars win.
# ASCII only on purpose: PowerShell 5.1 reads BOM-less scripts as GBK.

param([switch]$Pause, [switch]$NoPause)

$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

# Root .env is the single source of truth: export it before the fallbacks below,
# otherwise these process env vars would take precedence over .env in pydantic.
$envFile = Join-Path $root ".env"
if (Test-Path $envFile) {
    foreach ($raw in (Get-Content -Path $envFile -Encoding UTF8)) {
        $line = $raw.Trim()
        if (-not $line -or $line.StartsWith("#") -or -not $line.Contains("=")) { continue }
        $pair = $line.Split("=", 2)
        $key = $pair[0].Trim()
        $value = $pair[1].Trim().Trim("'").Trim('"')
        if ($key -and -not [Environment]::GetEnvironmentVariable($key, "Process")) {
            [Environment]::SetEnvironmentVariable($key, $value, "Process")
        }
    }
}

if (-not $env:OPS_DB_DSN) {
    $env:OPS_DB_DSN = "kingbase+psycopg2://system:system@127.0.0.1:54321/yw_agent"
}
if (-not $env:OPS_REDIS_URL) { $env:OPS_REDIS_URL = "redis://:123456@localhost:6379/0" }
if (-not $env:OPS_MINIO_ENDPOINT) { $env:OPS_MINIO_ENDPOINT = "http://localhost:9000" }
if (-not $env:OPS_MINIO_ACCESS_KEY) { $env:OPS_MINIO_ACCESS_KEY = "minioadmin" }
if (-not $env:OPS_MINIO_SECRET_KEY) { $env:OPS_MINIO_SECRET_KEY = "minioadmin123" }
if (-not $env:OPS_MILVUS_URI) { $env:OPS_MILVUS_URI = "http://127.0.0.1:19530" }
if (-not $env:OPS_NEO4J_URI) { $env:OPS_NEO4J_URI = "bolt://localhost:7687" }
if (-not $env:OPS_NEO4J_PASSWORD) { $env:OPS_NEO4J_PASSWORD = "neo4j123456" }
if (-not $env:OPS_LOG_LEVEL) { $env:OPS_LOG_LEVEL = "info" }
# Dev-only egress allowlist: the whole stack runs on 127.0.0.1 in local dev.
# Purpose keys are case-sensitive: DATASOURCE (datasources) and model (model gateway).
# Production must set OPS_EGRESS_PRIVATE_ALLOW explicitly and keep it fail-closed.
if (-not $env:OPS_EGRESS_PRIVATE_ALLOW) {
    $env:OPS_EGRESS_PRIVATE_ALLOW = '{"DATASOURCE":["127.0.0.1/32","10.0.0.0/8","172.16.0.0/12","192.168.0.0/16"],"model":["127.0.0.1/32","10.0.0.0/8","172.16.0.0/12","192.168.0.0/16"]}'
}
# Silence third-party warnings so PowerShell does not render stderr as red errors
if (-not $env:PYTHONWARNINGS) { $env:PYTHONWARNINGS = "ignore" }

$python = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $python) { $python = "C:\Python314\python.exe" }
$logDir = $env:YW_LOG_DIR
if (-not $logDir) { $logDir = $root }
$log = Join-Path $logDir "_api.log"

Write-Host "[run_api_local] python=$python port=8000 log=$log"
Write-Host "[run_api_local] starting... this window closes itself when uvicorn exits (log: $log)."
if (Test-Path $log) {
    try { Remove-Item $log -Force -ErrorAction SilentlyContinue } catch { }
}

# 2>&1 keeps uvicorn stderr in the log; the ForEach-Object turns ErrorRecords into
# plain strings so PowerShell does not render them as red NativeCommandError blocks.
& $python -m uvicorn --factory backend.app:create_app --host 0.0.0.0 --port 8000 --log-level info 2>&1 |
    ForEach-Object { "$_" } |
    Tee-Object -FilePath $log -Append

$code = $LASTEXITCODE
Write-Host ""
Write-Host "[run_api_local] API exited, exit=$code"
if ($code -ne 0) {
    Write-Host "[run_api_local] Traceback above is also saved in $log"
    Write-Host "[run_api_local] Tailing the last 20 log lines:"
    try { Get-Content -Path $log -Tail 20 -Encoding UTF8 | ForEach-Object { Write-Host $_ } } catch { }
}
Write-Host "[run_api_local] window closes now; use scripts\start_stack.bat to restart."
if ($Pause) { Read-Host "Press Enter to close" | Out-Null }
