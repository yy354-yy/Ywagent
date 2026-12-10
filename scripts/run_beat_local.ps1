# Local dev Celery beat launcher (Windows PowerShell 5.1)
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File scripts/run_beat_local.ps1
#
# Celery on Windows does not support "worker -B", so beat runs as its own process.
# Beat drives job.lease_recover / job.pending_rescan / job.retry_due / outbox scans.
# Without it, jobs whose worker died stay RUNNING forever (task center looks stuck).
# The window closes automatically when beat exits; pass -Pause to keep it open.
# ASCII only on purpose: PowerShell 5.1 reads BOM-less scripts as GBK.

param([switch]$Pause)

$ErrorActionPreference = "Continue"
Set-Location (Split-Path -Parent $PSScriptRoot)

if (-not $env:OPS_DB_DSN) {
    $env:OPS_DB_DSN = "kingbase+psycopg2://ywops:ywops-kingbase-2026@192.168.27.129:54321/yw_agent"
}
if (-not $env:OPS_REDIS_URL) { $env:OPS_REDIS_URL = "redis://192.168.27.129:16379/0" }
if (-not $env:OPS_MINIO_ENDPOINT) { $env:OPS_MINIO_ENDPOINT = "http://192.168.27.129:19000" }
if (-not $env:OPS_MINIO_ACCESS_KEY) { $env:OPS_MINIO_ACCESS_KEY = "ywops" }
if (-not $env:OPS_MINIO_SECRET_KEY) { $env:OPS_MINIO_SECRET_KEY = "ywops-minio-2026" }
if (-not $env:OPS_MILVUS_URI) { $env:OPS_MILVUS_URI = "http://192.168.27.129:19530" }
if (-not $env:OPS_NEO4J_URI) { $env:OPS_NEO4J_URI = "bolt://192.168.27.129:17687" }
if (-not $env:OPS_NEO4J_PASSWORD) { $env:OPS_NEO4J_PASSWORD = "ywops-neo4j-2026" }
if (-not $env:PYTHONWARNINGS) { $env:PYTHONWARNINGS = "ignore" }

$python = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $python) { $python = "C:\Python314\python.exe" }
$root = Split-Path -Parent $PSScriptRoot
$logDir = $env:YW_LOG_DIR
if (-not $logDir) { $logDir = $root }
$log = Join-Path $logDir "_beat.log"
$schedule = Join-Path $logDir "_celerybeat-schedule"

Write-Host "[run_beat_local] python=$python log=$log"
Write-Host "[run_beat_local] starting... this window closes itself when beat exits."

& $python -m celery -A backend.worker beat --loglevel=info --schedule $schedule 2>&1 |
    ForEach-Object { "$_" } |
    Tee-Object -FilePath $log -Append

$code = $LASTEXITCODE
Write-Host ""
Write-Host "[run_beat_local] beat exited, exit=$code"
if ($code -ne 0) {
    Write-Host "[run_beat_local] last 20 log lines:"
    try { Get-Content -Path $log -Tail 20 -Encoding UTF8 | ForEach-Object { Write-Host $_ } } catch { }
}
Write-Host "[run_beat_local] window closes now; use scripts\start_stack.bat to restart."
if ($Pause) { Read-Host "Press Enter to close" | Out-Null }
