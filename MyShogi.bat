@echo off
cd /d "%~dp0gui"
start "" "http://127.0.0.1:8765/"
python -u server.py
