@echo off
cd /d "%~dp0"
python -u opendmr_flasher.py
if errorlevel 1 pause
