@echo off
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
where python >nul 2>nul || (echo Python not found. Install Python 3.10+ from python.org ^(check "Add to PATH"^) & pause & exit /b 1)
if not exist .venv\Scripts\python.exe (
  echo Creating virtual environment...
  python -m venv .venv || goto err
)
echo Installing libraries ^(first run downloads ~60 MB^)...
.venv\Scripts\python.exe -m pip install --progress-bar on -r requirements.txt || goto err
echo Starting app...
start "" .venv\Scripts\pythonw.exe app.py
exit /b 0
:err
echo Install failed.
pause
exit /b 1
