@echo off
REM Autoriza (una vez) a la app a enviar correos desde tu Gmail. Doble clic para ejecutar.
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" python -m venv .venv
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt
".venv\Scripts\python.exe" scripts\autorizar_gmail.py
echo.
pause
