@echo off
setlocal
set "PYTHONUTF8=1"
set "PYTHONNOUSERSITE=1"
if exist "%~dp0.venv-windows\Scripts\python.exe" (
    "%~dp0.venv-windows\Scripts\python.exe" "%~dp0backend\windows_launcher.py" %*
) else (
    where python.exe >nul 2>&1
    if errorlevel 1 (
        py -3 "%~dp0backend\windows_launcher.py" %*
    ) else (
        python.exe "%~dp0backend\windows_launcher.py" %*
    )
)
set "result=%errorlevel%"
if not "%result%"=="0" if "%~1"=="" pause
exit /b %result%
