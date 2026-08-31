# Build script for Terminal Auto-Enter.
# Produces:
#   dist\TerminalAutoEnter\TerminalAutoEnter.exe  (the app folder, PyInstaller)
#   installer\Output\TerminalAutoEnter-Setup-*.exe (Windows installer, Inno Setup)
#
# Usage:  powershell -ExecutionPolicy Bypass -File build.ps1
# Requires: Python 3.8+, PyInstaller (pip install pyinstaller), Inno Setup 6.

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

# The updater compares APP_VERSION against the newest GitHub release tag, and the
# release is named after MyAppVersion. If the two ever drift, a shipped build
# either nags forever or never offers the update at all, so fail here instead.
Write-Host "==> [1/5] Checking the app and installer agree on the version..." -ForegroundColor Cyan
$issMatch = Select-String -Path "installer\TerminalAutoEnter.iss" -Pattern '^#define\s+MyAppVersion\s+"([^"]+)"'
$appMatch = Select-String -Path "auto_enter.pyw" -Pattern '^APP_VERSION\s*=\s*"([^"]+)"'
if (-not $issMatch) { throw "MyAppVersion not found in installer\TerminalAutoEnter.iss" }
if (-not $appMatch) { throw "APP_VERSION not found in auto_enter.pyw" }
$issVersion = $issMatch.Matches[0].Groups[1].Value
$appVersion = $appMatch.Matches[0].Groups[1].Value
if ($issVersion -ne $appVersion) {
    throw "Version mismatch: installer says $issVersion, auto_enter.pyw says $appVersion. Make them match."
}
Write-Host "    version $issVersion" -ForegroundColor DarkGray

# Without this, Properties > Details on the exe is blank: no publisher, no
# version, nothing. Generated from $issVersion rather than kept as a file in the
# repo, so it cannot fall behind the version everything else uses.
Write-Host "==> [2/5] Writing the exe version resource..." -ForegroundColor Cyan
$parts = $issVersion.Split(".")
$quad = "{0}, {1}, {2}, 0" -f $parts[0], $parts[1], $parts[2]
$versionFile = Join-Path $env:TEMP "TerminalAutoEnter-version-info.txt"
@"
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=($quad), prodvers=($quad),
    mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable('040904B0', [
        StringStruct('CompanyName', 'iSoutien'),
        StringStruct('FileDescription', 'Terminal Auto-Enter'),
        StringStruct('FileVersion', '$issVersion.0'),
        StringStruct('InternalName', 'TerminalAutoEnter'),
        StringStruct('LegalCopyright', 'Copyright (c) 2026 Moad Dahbi'),
        StringStruct('OriginalFilename', 'TerminalAutoEnter.exe'),
        StringStruct('ProductName', 'Terminal Auto-Enter'),
        StringStruct('ProductVersion', '$issVersion.0')
      ])
    ]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"@ | Set-Content -Path $versionFile -Encoding UTF8

Write-Host "==> [3/5] Building the app folder with PyInstaller..." -ForegroundColor Cyan
# --onedir, never --onefile. A onefile exe unpacks Python and sixty-odd DLLs
# into %TEMP% on every single launch and loads python313.dll out of there. When
# anything disturbs that unpacking (a virus scanner meeting a brand new unsigned
# exe seconds after an update wrote it, a temp cleaner, a force-killed copy that
# left its folder behind) the app dies on the spot with "Failed to load Python
# DLL ... the specified module could not be found". Shipping those files as real
# installed files means there is nothing to unpack, nothing left in %TEMP%, one
# process instead of two, and a much faster start.
python -m PyInstaller --clean --noconfirm --onedir --windowed --name TerminalAutoEnter `
    --icon assets\icon.ico `
    --version-file $versionFile `
    --add-data "assets\icon.ico;assets" `
    --add-data "assets\icon_40.png;assets" `
    --add-data "assets\icon_64.png;assets" auto_enter.pyw
if (-not (Test-Path "dist\TerminalAutoEnter\TerminalAutoEnter.exe")) { throw "PyInstaller build failed." }

Write-Host "==> [4/5] Locating Inno Setup compiler (ISCC.exe)..." -ForegroundColor Cyan
$iscc = @(
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "${env:ProgramFiles}\Inno Setup 6\ISCC.exe",
    "${env:LOCALAPPDATA}\Programs\Inno Setup 6\ISCC.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) {
    throw "ISCC.exe not found. Install Inno Setup 6:  winget install JRSoftware.InnoSetup"
}

Write-Host "==> [5/5] Compiling installer with $iscc" -ForegroundColor Cyan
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
