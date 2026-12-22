@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" if exist ".runtime\python.exe" set "PY=.runtime\python.exe"
if exist "%PY%" (
    "%PY%" -X utf8 swing.py doctor
) else (
    py -3.11 -X utf8 swing.py doctor
)
set "result=%ERRORLEVEL%"
if "%result%"=="2" echo 有停止项，请先核实，不要下单。
if not "%result%"=="0" echo 请参阅 docs\USAGE.md
pause
exit /b %result%
