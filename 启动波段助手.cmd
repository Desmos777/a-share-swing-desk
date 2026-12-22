@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set "PY=.venv\Scripts\python.exe"
set "PYW=.venv\Scripts\pythonw.exe"
if not exist "%PY%" if exist ".runtime\python.exe" set "PY=.runtime\python.exe"
if not exist "%PYW%" if exist ".runtime\pythonw.exe" set "PYW=.runtime\pythonw.exe"
if "%~1"=="" (
    if exist "%PYW%" (
        start "" "%PYW%" -X utf8 swing.py --desktop
    ) else (
        start "" pyw -3.11 -X utf8 swing.py --desktop
    )
    exit /b
)
if exist "%PY%" (
    "%PY%" -X utf8 swing.py %*
) else (
    py -3.11 -X utf8 swing.py %*
)
