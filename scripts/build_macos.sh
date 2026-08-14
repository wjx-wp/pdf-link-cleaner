#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"

python3 -m venv .venv-build
source .venv-build/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[test]" "pyinstaller>=6,<7"
python -m pytest
python -m PyInstaller \
  --noconfirm \
  --clean \
  --windowed \
  --name "PDF Link Cleaner" \
  src/pdf_link_cleaner.py
codesign --force --deep --sign - "dist/PDF Link Cleaner.app"
codesign --verify --deep --strict --verbose=2 "dist/PDF Link Cleaner.app"
ditto -c -k --sequesterRsrc --keepParent \
  "dist/PDF Link Cleaner.app" \
  "dist/PDF-Link-Cleaner-macOS.zip"

echo "Built: $ROOT_DIR/dist/PDF-Link-Cleaner-macOS.zip"
