@echo off
rem ============================================================
rem  WAC Lake Country Court Dashboard - start
rem  Starts the local server (hidden) if it is not already
rem  running, then opens the dashboard maximized in Edge. Windows'
rem  "Remember window locations" setting (Settings > System > Display >
rem  Multiple displays) makes it reappear on the monitor it was last on.
rem  Port must match "port" in config.json (default 8765).
rem ============================================================
cd /d "%~dp0"

rem Python environment: built automatically on first run by setup.ps1.
set "PY=.venv\Scripts\pythonw.exe"
if not exist "%PY%" (
    echo First run - setting up the Python environment, one time only...
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1"
)
if not exist "%PY%" goto nosetup

rem Single port source: WAC_DASH_PORT env overrides, else the config default.
set "PORT=8765"
if defined WAC_DASH_PORT set "PORT=%WAC_DASH_PORT%"

curl.exe -s -o NUL --max-time 3 http://127.0.0.1:%PORT%/api/status
if not errorlevel 1 goto already

start "WAC Court Dashboard" /MIN "%PY%" server.py
echo Waiting for the dashboard server...
set /a WAITED=0
:waitloop
timeout /t 1 /nobreak >NUL
set /a WAITED+=1
curl.exe -s -o NUL --max-time 3 http://127.0.0.1:%PORT%/api/status
if errorlevel 1 goto waited_more
goto ready

:waited_more
if %WAITED% LSS 30 goto waitloop
echo The server did not start. Check the logs folder.
pause
exit /b 1

:ready
start "" msedge --app=http://127.0.0.1:%PORT% --start-maximized
exit /b 0

:already
start "" msedge --app=http://127.0.0.1:%PORT% --start-maximized
exit /b 0

:nosetup
echo Setup did not complete - see the messages above.
echo You can also run setup.ps1 manually: right-click it, "Run with PowerShell".
pause
exit /b 1