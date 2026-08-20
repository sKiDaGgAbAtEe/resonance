@echo off
cd /d "%~dp0"
python start_resonance.py
if errorlevel 1 pause
