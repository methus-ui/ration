@echo off
REM Ration Card Biometric Cross-Check - Windows launcher
cd /d %~dp0
REM A venv created before the folder was moved is broken - detect and recreate.
if exist .venv\Scripts\python.exe (
  .venv\Scripts\python.exe --version >nul 2>&1
  if errorlevel 1 (
    echo Broken .venv detected ^(folder was moved?^) - recreating it...
    rmdir /s /q .venv
  )
)
if not exist .venv (
  echo Creating virtual environment...
  python -m venv .venv
)
call .venv\Scripts\activate
python -m pip install -r requirements.txt
REM Real-browser fallback: download Chromium once (portal 404s scripted HTTP)
if not exist .venv\.playwright-browser-ok (
  echo Installing Playwright Chromium ^(one-time download - please wait a few minutes^)...
  python -m playwright install chromium
  if not errorlevel 1 type nul > .venv\.playwright-browser-ok
)
echo.
echo Opening http://localhost:5000 in your browser...
start http://localhost:5000
python app.py
pause
