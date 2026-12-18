# Builds dist\LowKey.exe (single file, no console window).
# Usage:  powershell -ExecutionPolicy Bypass -File build.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

python -m pip install --upgrade -r requirements.txt pyinstaller
if ($LASTEXITCODE) { throw "pip install failed" }

python tools/make_icon.py
if ($LASTEXITCODE) { throw "icon generation failed" }

python -m PyInstaller --noconfirm --clean --onefile --windowed `
    --name LowKey `
    --icon assets/icon.ico `
    --add-data "assets/icon.png;assets" `
    --hidden-import pystray._win32 `
    main.py
if ($LASTEXITCODE) { throw "PyInstaller failed" }

Write-Host "`nBuilt: $PSScriptRoot\dist\LowKey.exe" -ForegroundColor Green
