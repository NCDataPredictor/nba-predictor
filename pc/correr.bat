@echo off
rem Tarea de Windows (sin Claude): correr.bat rankings | betano
cd /d "%~dp0.."
set PY=%~dp0..\..\.venv-auto\Scripts\python.exe
"%PY%" pc\tarea_pc.py %*
