@echo off
setlocal enabledelayedexpansion

cd /d "%~dp0"
set PYTHONPATH=%CD%;%PYTHONPATH%

set "SKIP_PAUSE=0"
for %%A in (%*) do (
    if /I "%%~A"=="-d" set "SKIP_PAUSE=1"
    if /I "%%~A"=="--detach" set "SKIP_PAUSE=1"
    if /I "%%~A"=="stop" set "SKIP_PAUSE=1"
    if /I "%%~A"=="status" set "SKIP_PAUSE=1"
    if /I "%%~A"=="logs" set "SKIP_PAUSE=1"
)

echo [INFO] Launching AODLF Server from: %CD%
python main.py %*
set "EXIT_CODE=%ERRORLEVEL%"

if %EXIT_CODE% NEQ 0 (
    echo.
    echo [ERROR] Server exited with error code %EXIT_CODE%.
    if "!SKIP_PAUSE!"=="0" pause
) else (
    if "!SKIP_PAUSE!"=="0" (
        echo.
        echo [SUCCESS] Server exited normally.
        pause
    )
)
exit /b %EXIT_CODE%
