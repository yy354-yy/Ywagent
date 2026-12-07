# Stop local dev services: API/Web by listening port, Celery worker by command line,
# plus any leftover launcher window. Delegates to stack_ctl.ps1 so there is one
# implementation. Kept for backwards compatibility with older shortcuts/docs.
$ErrorActionPreference = "SilentlyContinue"
& (Join-Path $PSScriptRoot 'stack_ctl.ps1') -Action stop
