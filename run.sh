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
# Real-browser fallback (portal 404s scripted HTTP): download Chromium
# once. Skipped if a system Chrome/Chromium already exists.
if [ ! -f .venv/.playwright-browser-ok ]; then
  if [ -x /usr/bin/google-chrome ] || [ -x /usr/bin/chromium ] || [ -x /usr/bin/chromium-browser ]; then
    touch .venv/.playwright-browser-ok
  else
    echo "Installing Playwright Chromium (one-time download - please wait a few minutes)..."
    if .venv/bin/python -m playwright install chromium; then
      touch .venv/.playwright-browser-ok
    else
      echo "WARNING: Chromium download failed (no internet to browser CDN?). HTTP mode still runs; retry later with: .venv/bin/python -m playwright install chromium"
    fi
  fi
fi
echo "Open http://localhost:5000 in your browser"
exec .venv/bin/python app.py
