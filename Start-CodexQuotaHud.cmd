@echo off
if exist "%~dp0.venv\Scripts\pythonw.exe" (
  start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0app.py"
  exit /b
)
where pythonw.exe >nul 2>&1
if errorlevel 1 (
  echo Run Install-CodexQuotaHud.cmd first.
  pause
  exit /b 1
)
start "" pythonw.exe "%~dp0app.py"
