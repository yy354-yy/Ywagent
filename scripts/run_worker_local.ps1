# Local dev Celery worker launcher (Windows PowerShell 5.1)
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File scripts/run_worker_local.ps1
# The window closes automatically when the worker exits; pass -Pause to keep it open.
# -NoPause is accepted for backwards compatibility and is ignored.
# Consumes all v1.4 queues with the solo pool (Windows-safe). Existing env vars win.
# ASCII only on purpose: PowerShell 5.1 reads BOM-less scripts as GBK.

param([switch]$Pause, [switch]$NoPause)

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
if (-not $env:OPS_EGRESS_PRIVATE_ALLOW) {
    $env:OPS_EGRESS_PRIVATE_ALLOW = '{"DATASOURCE":["192.168.27.0/24"],"model":["192.168.27.0/24"],"NOTIFY":["192.168.27.0/24"]}'
}
if (-not $env:PYTHONWARNINGS) { $env:PYTHONWARNINGS = "ignore" }

$python = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $python) { $python = "C:\Python314\python.exe" }
$root = Split-Path -Parent $PSScriptRoot
$logDir = $env:YW_LOG_DIR
if (-not $logDir) { $logDir = $root }
$log = Join-Path $logDir "_worker.log"

$queues = "q.ingest,q.episode,q.diagnosis,q.document,q.graph,q.metric,q.outbound,q.report,q.risk,q.maintenance,q.task,q.task.long"

Write-Host "[run_worker_local] python=$python queues=$queues log=$log"
Write-Host "[run_worker_local] starting... this window closes itself when the worker exits (log: $log)."

# 2>&1 keeps celery stderr in the log; the ForEach-Object turns ErrorRecords into
# plain strings so PowerShell does not render them as red NativeCommandError blocks.
# Beat is a separate process (Celery refuses "worker -B" on Windows): lease_recover /
# pending_rescan / retry_due / outbox scans live there. Without beat, a lost-lease job
# stays RUNNING forever and the task center looks stuck. stack_ctl starts
# run_beat_local.ps1 as its own component.
& $python -m celery -A backend.worker worker -Q $queues --pool=solo --loglevel=info -n "ywops-worker@local" 2>&1 |
    ForEach-Object { "$_" } |
    Tee-Object -FilePath $log -Append

$code = $LASTEXITCODE
Write-Host ""
Write-Host "[run_worker_local] worker exited, exit=$code"
if ($code -ne 0) {
    Write-Host "[run_worker_local] last 20 log lines:"
    try { Get-Content -Path $log -Tail 20 -Encoding UTF8 | ForEach-Object { Write-Host $_ } } catch { }
}
Write-Host "[run_worker_local] window closes now; use scripts\start_stack.bat to restart."
if ($Pause) { Read-Host "Press Enter to close" | Out-Null }
