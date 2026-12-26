#!/usr/bin/env bash
# Ration Card Biometric Cross-Check - Linux/macOS launcher
set -e
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
.venv/bin/pip install -q -r requirements.txt
echo "Open http://localhost:5000 in your browser"
exec .venv/bin/python app.py
