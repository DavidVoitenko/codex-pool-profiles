@echo off
setlocal
set "PYTHONPATH=%~dp0src"
set "PYTHONUTF8=1"
if exist "%~dp0.venv\Scripts\python.exe" goto venv
where py >nul 2>nul
if not errorlevel 1 goto launcher
where python >nul 2>nul
if not errorlevel 1 goto python
echo Install Python 3.11 or later to start from source. 1>&2
if "%~1"=="" pause
exit /b 1

:venv
"%~dp0.venv\Scripts\python.exe" -P -m codex_pool_profiles %*
exit /b %errorlevel%

:launcher
py -3 -P -m codex_pool_profiles %*
exit /b %errorlevel%

:python
python -P -m codex_pool_profiles %*
exit /b %errorlevel%
