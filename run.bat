@echo off
REM Ration Card Biometric Cross-Check - Windows launcher
cd /d %~dp0
if not exist .venv (
  echo Creating virtual environment...
  python -m venv .venv
)
call .venv\Scripts\activate
python -m pip install -r requirements.txt
echo.
echo Opening http://localhost:5000 in your browser...
start http://localhost:5000
python app.py
pause
