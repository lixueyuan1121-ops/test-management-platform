@echo off
setlocal
cd /d "%~dp0" || exit /b 1
python -B scripts\pack_runner.py %*
exit /b %errorlevel%
