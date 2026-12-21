<#
.SYNOPSIS
    Wave 12 Release Builder for IranOilJob CV Copilot (Windows Desktop .exe).
    Cleans previous build/dist artifacts, runs syntax checks, and builds dist\IranOilJob-CV-Copilot.
#>
$ErrorActionPreference = "Stop"

Write-Host "=== IranOilJob CV Copilot — Windows Release Builder ===" -ForegroundColor Cyan

# 1. Syntax check core Python entrypoints
python -m py_compile desktop_app.py backend/config.py backend/main.py
if ($LASTEXITCODE -ne 0) { throw "Python syntax check failed." }

# 2. Clean previous build artifacts
if (Test-Path "build") { Remove-Item -Recurse -Force "build" }
if (Test-Path "dist\IranOilJob-CV-Copilot") { Remove-Item -Recurse -Force "dist\IranOilJob-CV-Copilot" }

# 3. Build with PyInstaller
python -m PyInstaller --noconfirm --clean build_windows_app.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed." }

# 4. Copy .env.example as template beside executable (never copy real secrets!)
if (Test-Path ".env.example") {
    Copy-Item ".env.example" "dist\IranOilJob-CV-Copilot\.env.example" -Force
}

$exePath = Resolve-Path "dist\IranOilJob-CV-Copilot\IranOilJob-CV-Copilot.exe"
Write-Host "`n[SUCCESS] Build ready at: $exePath" -ForegroundColor Green
