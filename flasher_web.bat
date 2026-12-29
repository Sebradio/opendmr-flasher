@echo off
cd /d "%~dp0"
python -u web_flasher.py
if errorlevel 1 pause
