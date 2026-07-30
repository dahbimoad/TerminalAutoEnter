# Build script for Terminal Auto-Enter.
# Produces:
#   dist\TerminalAutoEnter.exe                    (standalone app, PyInstaller)
#   installer\Output\TerminalAutoEnter-Setup-*.exe (Windows installer, Inno Setup)
#
# Usage:  powershell -ExecutionPolicy Bypass -File build.ps1
# Requires: Python 3.8+, PyInstaller (pip install pyinstaller), Inno Setup 6.

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

Write-Host "==> [1/3] Building standalone exe with PyInstaller..." -ForegroundColor Cyan
python -m PyInstaller --noconfirm --onefile --windowed --name TerminalAutoEnter `
    --icon assets\icon.ico `
    --add-data "assets\icon.ico;assets" `
    --add-data "assets\icon_40.png;assets" `
    --add-data "assets\icon_64.png;assets" auto_enter.pyw
if (-not (Test-Path "dist\TerminalAutoEnter.exe")) { throw "PyInstaller build failed." }

Write-Host "==> [2/3] Locating Inno Setup compiler (ISCC.exe)..." -ForegroundColor Cyan
$iscc = @(
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "${env:ProgramFiles}\Inno Setup 6\ISCC.exe",
    "${env:LOCALAPPDATA}\Programs\Inno Setup 6\ISCC.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) {
    throw "ISCC.exe not found. Install Inno Setup 6:  winget install JRSoftware.InnoSetup"
}

Write-Host "==> [3/3] Compiling installer with $iscc" -ForegroundColor Cyan
# Compile into a temp dir first. Embedding the setup icon (EndUpdateResource)
# can fail with error 110 if the repo lives in a synced/AV-scanned folder
# (OneDrive, Google Drive). Building in %TEMP% avoids that lock, then we copy
# the finished installer back into installer\Output.
$tmp = Join-Path $env:TEMP ("tae_build_" + [Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
& $iscc "/O$tmp" "installer\TerminalAutoEnter.iss"

New-Item -ItemType Directory -Force -Path "installer\Output" | Out-Null
Copy-Item "$tmp\*.exe" "installer\Output\" -Force
Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue

Write-Host "`n==> Done. Installer ready:" -ForegroundColor Green
Get-ChildItem installer\Output\*.exe | ForEach-Object {
    "   {0}  ({1:N1} MB)" -f $_.Name, ($_.Length / 1MB)
}
