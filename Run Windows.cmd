@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not exist ".venv-win\Scripts\python.exe" (
    where py >nul 2>nul
    if not errorlevel 1 py -3.11-64 -m venv .venv-win
    if not exist ".venv-win\Scripts\python.exe" python -m venv .venv-win
)
set "APP_PY=.venv-win\Scripts\python.exe"
if not exist "%APP_PY%" (
    echo Install 64-bit Python 3.11 for Windows, then run this launcher again.
    goto failed
)
"%APP_PY%" -c "import struct, sys; sys.exit(0 if struct.calcsize('P') == 8 and sys.version_info >= (3, 10) else 1)"
if errorlevel 1 (
    echo This app needs 64-bit Python 3.10 or newer. Python 3.11 x64 is recommended.
    goto failed
)
"%APP_PY%" -c "import webview, mcp, MetaTrader5, PIL" >nul 2>nul
if errorlevel 1 (
    "%APP_PY%" -m pip install -r requirements.txt
    if errorlevel 1 goto failed
)
rem First launch (no arguments): check WebView2, pythonnet, the MetaTrader5 bindings and
rem terminal64.exe before starting, so a setup problem is named instead of silently failing.
if "%~1"=="" (
    "%APP_PY%" win_preflight.py
    if errorlevel 1 (
        echo.
        echo Fix the FAIL line^(s^) above, then run this launcher again.
        goto failed
    )
)
"%APP_PY%" app.py %*
if errorlevel 1 goto failed
exit /b 0
:failed
if "%~1"=="" pause
exit /b 1
