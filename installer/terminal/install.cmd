@echo off
setlocal DisableDelayedExpansion

if /I not "%PROCESSOR_ARCHITECTURE%"=="AMD64" goto unsupported
if /I "%PROCESSOR_ARCHITEW6432%"=="ARM64" goto unsupported
set "package=%~dp0"
set "base=%DS2_INSTALLER_HOME%"
if not defined base set "base=%LOCALAPPDATA%\DS2 Installer"
set "runtime=%base%\Runtime\windows-amd64"
set "uv=%package%Bootstrap\windows-amd64\uv.exe"
set "requirements=%package%Source\requirements.lock"
set "python=%runtime%\venv\Scripts\python.exe"
if not exist "%uv%" goto incomplete
if not exist "%requirements%" goto incomplete

set "UV_CONFIG_FILE="
set "UV_INDEX="
set "UV_DEFAULT_INDEX="
set "UV_INDEX_URL="
set "UV_EXTRA_INDEX_URL="
set "UV_PYTHON="
set "UV_PYTHON_DOWNLOADS="
set "UV_PYTHON_INSTALL_MIRROR="
set "UV_PYTHON_DOWNLOADS_JSON_URL="
set "UV_NO_CONFIG=1"
set "UV_NO_PROGRESS=1"
set "UV_CACHE_DIR=%runtime%\cache"
set "UV_PYTHON_INSTALL_DIR=%runtime%\python"

if not exist "%python%" goto prepare
if not exist "%runtime%\installed.lock" goto prepare
"%SystemRoot%\System32\fc.exe" /b "%requirements%" "%runtime%\installed.lock" >nul
if not errorlevel 1 goto launch

:prepare
echo Preparing the Python environment. The first run requires a download.
if not exist "%runtime%" mkdir "%runtime%"
if not exist "%runtime%" goto failed
if not exist "%python%" (
  "%uv%" --quiet venv --managed-python --python 3.12 "%runtime%\venv"
  if errorlevel 1 goto failed
)
"%uv%" --quiet pip sync --require-hashes --only-binary :all: --python "%python%" "%requirements%"
if errorlevel 1 goto failed
copy /y "%requirements%" "%runtime%\installed.lock" >nul
if errorlevel 1 goto failed

:launch
"%python%" -X utf8 "%package%Source\terminal.py" --source "%package%Source" --base "%base%"
exit /b %errorlevel%

:unsupported
echo Run this installer in 64-bit PowerShell on Windows 11 for Intel or AMD processors. 1>&2
exit /b 1
:incomplete
echo Extract the complete installer ZIP, then run .\install.cmd again. 1>&2
exit /b 1
:failed
echo Python setup did not finish. Check the error above, then run .\install.cmd again. 1>&2
exit /b 1
