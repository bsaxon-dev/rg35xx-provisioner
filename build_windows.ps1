#requires -Version 5.1
# Builds dist\rg35xx-provisioner.exe (standalone, no Python needed on the target machine).
# Native tools write progress/notices to stderr; rely on exit codes instead of ErrorActionPreference.
$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot

if (-not (Test-Path .venv)) { python -m venv .venv }
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install --quiet --disable-pip-version-check -e ".[dev]"
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }
& $py -m pytest -q
if ($LASTEXITCODE -ne 0) { throw "tests failed" }

& $py -m PyInstaller --noconfirm --clean --onefile --name rg35xx-provisioner `
    --paths src --collect-submodules rg35xx_provisioner packaging\entry.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

# Windowed (no console) build of the guided wizard: double-click to run.
& $py -m PyInstaller --noconfirm --onefile --windowed --name rg35xx-provisioner-gui `
    --paths src --collect-submodules rg35xx_provisioner packaging\gui_entry.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller (gui) failed" }

Write-Host "Built: $PSScriptRoot\dist\rg35xx-provisioner.exe  (CLI; also has the 'gui' command)"
Write-Host "Built: $PSScriptRoot\dist\rg35xx-provisioner-gui.exe  (double-click wizard)"
