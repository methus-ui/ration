#!/usr/bin/env bash
# Ration Card Biometric Cross-Check - Linux/macOS launcher
set -e
cd "$(dirname "$0")"
# A venv created before the folder was moved has stale interpreter paths
# ("bad interpreter: No such file or directory"). Detect and recreate it.
if [ -d .venv ] && ! .venv/bin/pip --version >/dev/null 2>&1; then
  echo "Broken .venv detected (folder was moved?) - recreating it..."
  rm -rf .venv
fi
if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
.venv/bin/pip install -q -r requirements.txt
echo "Open http://localhost:5000 in your browser"
exec .venv/bin/python app.py
