# Build the portable single-file Repertorium.exe on Windows.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$stage = Join-Path $root 'build\repertorium-release'
python -m PyInstaller --noconfirm --clean --distpath $stage --workpath build\repertorium repertorium\repertorium.spec
$exe = Join-Path $stage 'Repertorium.exe'
if (-not (Test-Path -LiteralPath $exe)) { throw 'build did not produce Repertorium.exe' }
$size = (Get-Item -LiteralPath $exe).Length
Write-Host ("Built: {0} ({1:N0} bytes)" -f $exe, $size)
if ($size -gt 10000000) { throw ("Program exceeds 10,000,000 byte limit: {0}" -f $size) }
