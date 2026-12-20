@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo [ERROR] Python virtual environment not found: .venv\Scripts\python.exe
  echo Create it first:  python -m venv .venv
  pause
  exit /b 1
)

echo ============================================
echo   Herby - Eitaa Bot + Dashboard
echo   Dashboard: http://127.0.0.1:8000/dashboard
echo   Stop with Ctrl+C
echo ============================================
echo.

".venv\Scripts\python.exe" run_herby.py
echo.
echo Herby stopped.
pause
