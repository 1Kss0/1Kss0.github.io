@echo off
title Mortar Ranging

set "PYW=C:\Users\21959\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\pythonw.exe"

if not exist "%PYW%" (
    echo Python runtime not found:
    echo   %PYW%
    echo.
    echo Please install DeepSeek Harness, or edit the PYW path in this file.
    pause
    exit /b
)

start "" "%PYW%" "%~dp0app.py"