@echo off
chcp 65001 >nul
title IranOilJob CV Copilot v2.0
cd /d "%~dp0"

echo ===================================================================
echo             IranOilJob CV Copilot - Modernization v2.0
echo   Autonomous CV Review and Synchronization with Zero-Risk Sandbox
echo ===================================================================
echo.
echo [1/3] Checking Python environment...
python --version
if errorlevel 1 (
    echo [ERROR] Python is not installed or not in PATH!
    pause
    exit /b 1
)

echo.
echo [2/3] Checking port 8000 and freeing stale processes...
for /f "tokens=5" %%a in ('netstat -aon ^| findstr ":8000" ^| findstr "LISTENING" 2^>nul') do (
    taskkill /f /pid %%a >nul 2>&1
)

echo [3/3] Initializing IranOilJob CV Copilot Desktop Application...
echo.
python desktop_app.py

if errorlevel 1 (
    echo.
    echo [ERROR] Application terminated with an error.
)

pause
