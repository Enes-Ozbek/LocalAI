@echo off
rem Double-click to open Folder Assistant in a window of its own. Closing that window quits the app and stops
rem the model. For a Start menu and desktop icon instead of this file, run: .venv\Scripts\python.exe make_shortcut.py
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo The .venv folder is missing. Set it up first: see "Setup (Windows)" in README.md.
    pause
    exit /b 1
)
rem The window needs pywebview (in requirements.txt). A .venv made before it was added gets it here, once.
".venv\Scripts\python.exe" -c "import webview" 2>nul || (
    echo Installing pywebview for the app window, once...
    ".venv\Scripts\python.exe" -m pip install -q pywebview
)
set "ANSWER=y"
set /p ANSWER="Use the test sandbox instead of your real folders? [Y/n] "
if /i "%ANSWER:~0,1%"=="n" (
    set "BASE=%USERPROFILE%"
) else (
    if not exist sandbox ".venv\Scripts\python.exe" make_sandbox.py
    set "BASE=sandbox"
)
rem pythonw: this black window closes now and the app runs without one. Errors go to
rem %USERPROFILE%\.local-assistant\app.log and a message box.
start "" ".venv\Scripts\pythonw.exe" app.py --base "%BASE%"
