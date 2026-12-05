@echo off

cd /d "%~dp0"
set PYTHONPATH=%CD%;%PYTHONPATH%

echo [INFO] Launching AODLF Server from: %CD%
echo [INFO] Open http://127.0.0.1:22489 in your browser once started.
python main.py %*

if %ERRORLEVEL% NEQ 0 (
    echo.
    echo [ERROR] Server crashed or failed to start!
    pause
) else (
    echo.
    echo [SUCCESS] Server exited normally.
    pause
)
