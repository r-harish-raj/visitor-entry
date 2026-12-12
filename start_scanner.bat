@echo off
setlocal
cd /d "%~dp0"
title Mill Gate - Scanner Service

echo ============================================================
echo  Mill Gate local WIA scanner bridge
echo  Keep this window open while the gate is operating.
echo ============================================================
echo.

python scanner_service\scanner_service.py
set "EXIT_CODE=%ERRORLEVEL%"
echo.
if not "%EXIT_CODE%"=="0" (
    echo Scanner service stopped with an error ^(code %EXIT_CODE%^).
) else (
    echo Scanner service stopped.
)
echo Check instance\scanner_service.log for details.
pause
exit /b %EXIT_CODE%
