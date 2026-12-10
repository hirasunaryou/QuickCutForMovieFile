@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "launcher=python"
where py.exe >nul 2>nul && set "launcher=py -3"
if exist "App\.venv\Scripts\python.exe" set "launcher=App\.venv\Scripts\python.exe"
%launcher% -m App.launcher %*
if errorlevel 1 goto :failed
popd
exit /b 0
:failed
echo QuickCut could not start. Check Python 3.10+ with Tk and the messages above.
pause
popd
exit /b 1
