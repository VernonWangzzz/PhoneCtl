# build-win.ps1 - PhoneCtl Windows green zip one-shot build (ASCII only for PowerShell 5)
#
# Usage (repo root, Windows x64, PowerShell 5+):
#   powershell -ExecutionPolicy Bypass -File scripts\build-win.ps1            # version from pyproject.toml
#   powershell -ExecutionPolicy Bypass -File scripts\build-win.ps1 -Version 0.1.0
#   powershell -ExecutionPolicy Bypass -File scripts\build-win.ps1 -Version 0.1.0 -RuntimeDir C:\prebuilt\phonectl
#
# Steps: venv/deps -> fetch_bins (windows-x86_64) -> build_win.py (sidecar + electron-builder zip + README/layout check)
#        -> client-smoke.py --zip -> release_manifest.py
param(
  [string]$Version = '',
  [string]$Out = '',
  [string]$RuntimeDir = '',
  [switch]$SkipSmoke
)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)

if (-not $Version) {
  $m = Select-String -Path 'pyproject.toml' -Pattern '^version\s*=\s*"([^"]+)"' | Select-Object -First 1
  if ($m -and $m.Matches.Count -gt 0) { $Version = $m.Matches[0].Groups[1].Value }
  if (-not $Version) { throw 'cannot read version from pyproject.toml; pass -Version X.Y.Z' }
}
if (-not $Out) { $Out = "dist\releases\v$Version" }

$py = '.venv\Scripts\python.exe'
if (-not (Test-Path $py)) {
  Write-Host "== creating venv (.venv) with Python 3.13"
  if (Get-Command py -ErrorAction SilentlyContinue) { py -3.13 -m venv .venv } else { python -m venv .venv }
  & $py -m pip install -e ".[dev,desktop]"
}

Write-Host "== [1/5] bundled binaries (windows-x86_64)"
& $py packaging\desktop\fetch_bins.py --fetch --platform windows-x86_64
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "== [2/5] build_win.py (sidecar + electron-builder --win zip) version=$Version"
$buildArgs = @('packaging\desktop\build_win.py', '--out', $Out, '--version', $Version)
if ($RuntimeDir) { $buildArgs += @('--runtime-dir', $RuntimeDir) }
& $py @buildArgs
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$zip = Join-Path $Out "PhoneCtl-$Version-win-x64.zip"
if (-not (Test-Path $zip)) { throw "zip not found: $zip" }

if (-not $SkipSmoke) {
  Write-Host '== [3/5] client-smoke --zip'
  & $py tools\client-smoke.py --zip $zip
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} else {
  Write-Host '== [3/5] client-smoke skipped (-SkipSmoke)'
}

Write-Host '== [4/5] release manifest'
& $py tools\release_manifest.py --out $Out --version $Version
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "== [5/5] done: $zip"
