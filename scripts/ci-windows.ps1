# ci-windows.ps1 - PhoneCtl Windows local gate (ASCII only for PowerShell 5 compatibility)
#
# Usage (repo root):
#   powershell -ExecutionPolicy Bypass -File scripts\ci-windows.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\ci-windows.ps1 -SkipTests
#
# Steps: venv bootstrap (optional) -> compileall -> pytest -> fetch_bins verify/fetch (windows-x86_64).
param(
  [switch]$SkipTests,
  [switch]$FetchBins
)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)

if (Test-Path '.venv\Scripts\python.exe') {
  $PY = '.venv\Scripts\python.exe'
} else {
  $PY = 'python'
}

Write-Host '== [1/3] compileall'
& $PY -m compileall -q phonectl

if (-not $SkipTests) {
  Write-Host '== [2/3] pytest -q'
  & $PY -m pytest -q
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} else {
  Write-Host '== [2/3] pytest skipped (-SkipTests)'
}

Write-Host '== [3/3] bundled binaries (windows-x86_64)'
if ($FetchBins) {
  & $PY packaging\desktop\fetch_bins.py --fetch --platform windows-x86_64
} else {
  & $PY packaging\desktop\fetch_bins.py --verify --platform windows-x86_64
}
exit $LASTEXITCODE
