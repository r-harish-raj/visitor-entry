@echo off
setlocal
cd /d "%~dp0"
title Mill Gate - Visitor Application

echo ============================================================
echo  Mill Gate Visitor Management System
echo ============================================================
echo.

echo Applying database migrations...
python manage.py migrate --noinput
if errorlevel 1 goto error

echo Preparing static files...
python manage.py collectstatic --noinput >nul
if errorlevel 1 goto error

echo.
echo Starting the application at http://127.0.0.1:8000/
echo Keep this window open. Press Ctrl+C to stop.
echo.
python -m waitress --listen=127.0.0.1:8000 --threads=8 millgate.wsgi:application
if errorlevel 1 goto error

echo.
echo Application stopped.
pause
exit /b 0

:error
echo.
echo Startup failed. Review the messages above.
pause
exit /b 1
