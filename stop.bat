@echo off
cd /d "%~dp0"
set PYTHONPATH=%CD%;%PYTHONPATH%
python main.py stop %*
