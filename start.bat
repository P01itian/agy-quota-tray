@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" "%~dp0tray_app.py" --show %*
) else (
    start "" pythonw "%~dp0tray_app.py" --show %*
)
