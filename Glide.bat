@echo off
rem Starts Glide without a console window. Logs go to glide.log.
cd /d "%~dp0"
start "" pythonw run.py
