@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  py -3.12 -m venv .venv || python -m venv .venv
)
if not exist ".venv\Scripts\python.exe" goto :fail
".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :fail
echo Setup finished. Double-click run.bat to start.
pause
exit /b 0
:fail
echo Setup failed. Check the error above.
pause
exit /b 1
