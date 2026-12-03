@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "HUD_VENV=%LOCALAPPDATA%\CQHud\qt6112"
if exist "%HUD_VENV%\install.complete" if exist "%HUD_VENV%\Scripts\pythonw.exe" (
  start "" "%HUD_VENV%\Scripts\pythonw.exe" "%~dp0app.py"
  exit /b
)
where pythonw.exe >nul 2>&1
if errorlevel 1 (
  echo Run Install-CodexQuotaHud.cmd first.
  pause
  exit /b 1
)
start "" pythonw.exe "%~dp0app.py"
