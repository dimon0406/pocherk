@echo off
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
where python >nul 2>nul || (echo Python not found. Install Python 3.10+ from python.org ^(check "Add to PATH"^) & pause & exit /b 1)
if not exist .venv python -m venv .venv || goto err
call .venv\Scripts\activate.bat
python -m pip install --progress-bar on -r requirements.txt pyinstaller || goto err
pyinstaller --noconfirm --clean --onefile --windowed --name Pocherk --icon pocherk.ico --add-data "pocherk.ico;." --add-data "blank_cursive.pdf;." --add-data "blank_print.pdf;." --add-data "default_glyphs.json;." --collect-data pyphen --collect-data sv_ttk --hidden-import PIL._tkinter_finder app.py || goto err
echo.
echo Done: dist\Pocherk.exe
explorer dist
pause
exit /b 0
:err
echo Build failed.
pause
exit /b 1
