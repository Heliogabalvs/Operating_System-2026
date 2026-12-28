@echo off
chcp 65001 >nul
title OS SIMULATOR
cd /d "%~dp0"
python run.py %*
echo.
echo [EXIT] Press any key to close...
pause >nul
