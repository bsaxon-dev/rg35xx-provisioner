#!/usr/bin/env bash
# Builds dist/rg35xx-provisioner for the host architecture (x86_64 or arm64).
# PyInstaller cannot cross-compile: run on each target arch (CI does this).
set -euo pipefail
cd "$(dirname "$0")"

[ -d .venv ] || python3 -m venv .venv
PY=.venv/bin/python
$PY -m pip install --quiet -e ".[dev]"
$PY -m pytest -q

$PY -m PyInstaller --noconfirm --clean --onefile --name rg35xx-provisioner \
    --paths src --collect-submodules rg35xx_provisioner packaging/entry.py

# Optional GUI build (needs Tk: sudo apt install python3-tk)
if $PY -c "import tkinter" 2>/dev/null; then
    $PY -m PyInstaller --noconfirm --onefile --windowed --name rg35xx-provisioner-gui \
        --paths src --collect-submodules rg35xx_provisioner packaging/gui_entry.py
else
    echo "tkinter not available: skipping GUI build"
fi

ARCH=$(uname -m)
cp dist/rg35xx-provisioner "dist/rg35xx-provisioner-linux-${ARCH}"
echo "Built: dist/rg35xx-provisioner-linux-${ARCH}"
