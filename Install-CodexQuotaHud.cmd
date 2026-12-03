@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1

if /i "%PROCESSOR_ARCHITECTURE%"=="AMD64" goto :platform_ok
if /i "%PROCESSOR_ARCHITEW6432%"=="AMD64" goto :platform_ok
echo This release requires 64-bit Windows on an x64 PC.
goto :failed

:platform_ok
set "HUD_VENV=%LOCALAPPDATA%\CQHud\qt6112"
if exist "%HUD_VENV%\Scripts\python.exe" goto :install_dependencies

set "HUD_PY_VERSION="
for %%V in (3.12 3.13 3.14) do (
    py -%%V -I -c "import struct; assert struct.calcsize('P') == 8" >nul 2>&1 && set "HUD_PY_VERSION=%%V"
)
if defined HUD_PY_VERSION goto :use_launcher

set "HUD_PY_EXE=%LOCALAPPDATA%\Programs\Python\Python314\python.exe"
if exist "%HUD_PY_EXE%" goto :use_installed
where winget.exe >nul 2>&1
if errorlevel 1 (
    echo Install 64-bit Python 3.12, 3.13 or 3.14 from python.org, then run this installer again.
    goto :failed
)
echo Installing Python 3.14 for your Windows user via WinGet.
winget.exe install --id Python.Python.3.14 --exact --architecture x64 --scope user --source winget
if errorlevel 1 goto :failed
if not exist "%HUD_PY_EXE%" (
    echo Python was installed. Run this installer again in a new window.
    goto :failed
)

:use_installed
"%HUD_PY_EXE%" -I -m venv "%HUD_VENV%" || goto :failed
goto :install_dependencies

:use_launcher
py -%HUD_PY_VERSION% -I -m venv "%HUD_VENV%" || goto :failed

:install_dependencies
echo Installing verified dependencies in "%HUD_VENV%".
"%HUD_VENV%\Scripts\python.exe" -I -m pip --isolated --disable-pip-version-check install --index-url https://pypi.org/simple --require-hashes --only-binary=:all: -r requirements-win-x64.txt
if errorlevel 1 goto :failed
type nul > "%HUD_VENV%\install.complete" || goto :failed

if exist "composer-reader.exe" goto :done
set "HUD_CSC=%SystemRoot%\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
set "HUD_GAC=%SystemRoot%\Microsoft.NET\assembly\GAC_MSIL"
if not exist "%HUD_CSC%" (
    echo The Windows .NET Framework 4 compiler is missing.
    goto :failed
)
"%HUD_CSC%" /nologo /noconfig /platform:x64 /optimize+ /out:composer-reader.exe ^
    /reference:System.dll /reference:System.Core.dll ^
    /reference:"%HUD_GAC%\System.Web.Extensions\v4.0_4.0.0.0__31bf3856ad364e35\System.Web.Extensions.dll" ^
    /reference:"%HUD_GAC%\UIAutomationClient\v4.0_4.0.0.0__31bf3856ad364e35\UIAutomationClient.dll" ^
    /reference:"%HUD_GAC%\UIAutomationTypes\v4.0_4.0.0.0__31bf3856ad364e35\UIAutomationTypes.dll" ^
    /reference:"%HUD_GAC%\WindowsBase\v4.0_4.0.0.0__31bf3856ad364e35\WindowsBase.dll" composer_reader.cs
if errorlevel 1 goto :failed

:done
echo Installed. Use Start-CodexQuotaHud.cmd to open the widget again.
if /i not "%~1"=="--no-launch" call "%~dp0Start-CodexQuotaHud.cmd"
popd
exit /b 0

:failed
echo Installation did not complete.
popd
if /i not "%~1"=="--no-launch" pause
exit /b 1
