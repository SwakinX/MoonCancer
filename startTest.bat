@echo off
cd /d "%~dp0"
if not exist "MoonCancer\resource\resource.py" (
    .venv\Scripts\python.exe devTools\update_i18n.py --release || exit /b 1
    .venv\Scripts\python.exe devTools\generate_resource.py || exit /b 1
)
.venv\Scripts\python.exe devTools\testGUI.py
pause
