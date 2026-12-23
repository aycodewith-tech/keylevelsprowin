@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "APP_PY=.venv-win\Scripts\python.exe"
if not exist "%APP_PY%" set "APP_PY=python"
"%APP_PY%" win_preflight.py %*
if errorlevel 1 goto failed
if "%~1"=="" pause
exit /b 0
:failed
if "%~1"=="" pause
exit /b 1
