@echo off
cd /d "%~dp0"
python -m wordplotter
if errorlevel 1 pause
