@echo off
setlocal
pushd "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
    py -3 -m venv .venv 2>nul || python -m venv .venv || goto :failed
)
".venv\Scripts\python.exe" -c "import sys; sys.exit(sys.version_info < (3, 10))" || goto :failed
if not exist ".venv\quickcut-1.4.ready" (
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :failed
    type nul > ".venv\quickcut-1.4.ready"
)
".venv\Scripts\python.exe" quickcut.py %*
if errorlevel 1 goto :failed
popd
exit /b 0
:failed
echo QuickCut could not start. Check Python 3.10+ with Tk and the messages above.
pause
popd
exit /b 1
