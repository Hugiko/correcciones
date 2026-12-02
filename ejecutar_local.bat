@echo off
REM ============================================================================
REM  Demostración local de la app de correcciones (doble clic para arrancar).
REM  - No necesita claves, base de datos ni LaTeX: todo se guarda en .\data
REM  - La IA y la compilación LaTeX están SIMULADAS (la versión real va en Render).
REM  - Para pararla: cierra esta ventana o pulsa Ctrl+C.
REM ============================================================================
setlocal
chcp 65001 >nul
cd /d "%~dp0"
title Correcciones - demostracion local

where python >nul 2>nul
if errorlevel 1 (
    echo No se encuentra Python. Instalalo desde https://www.python.org/downloads/ ^(marca "Add python.exe to PATH"^).
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo Creando el entorno de Python ^(solo la primera vez^)...
    python -m venv .venv || goto :error
)
echo Comprobando dependencias...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt || goto :error

REM --- Configuracion de la demo (ignora cualquier .env con datos de la nube) ---
set NO_DOTENV=1
set RENDER=
set DEMO_IA=1
set DATABASE_URL=sqlite:///data/demo.db
set LOCAL_STORAGE_DIR=data\demo-storage
set SUPABASE_URL=
set SUPABASE_KEY=
set GEMINI_API_KEY=
set RESEND_API_KEY=
set ADMIN_USER=profe
set ADMIN_PASSWORD=profe1234
set SECRET_KEY=demo-local-no-usar-en-produccion-0123456789abcdef
set BASE_URL=http://localhost:8000

".venv\Scripts\python.exe" scripts\preparar_demo.py || goto :error

echo.
echo  ==================================================================
echo   App en marcha:  http://localhost:8000
echo.
echo   Profesor:  usuario  profe     contrasena  profe1234
echo   Alumno:    usuario  alumno    contrasena  alumno1234
echo.
echo   PDF de ejemplo para subir como alumno:
echo   %~dp0data\demo\solucion_ejemplo.pdf
echo.
echo   Consejo: abre el alumno en una ventana de incognito.
echo   Para parar: cierra esta ventana.
echo  ==================================================================
echo.

if not defined NO_BROWSER start "" cmd /c "timeout /t 3 >nul & start http://localhost:8000"
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8000
goto :eof

:error
echo.
echo Ha ocurrido un error. Revisa los mensajes de arriba.
pause
exit /b 1
