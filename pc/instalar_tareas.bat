@echo off
rem Crea (o reemplaza) las tareas programadas del PC. Horas de Bogota.
set B=%~dp0correr.bat
schtasks /Create /F /SC DAILY /ST 09:30 /TN "NCData\Rankings NBA" /TR "\"%B%\" rankings"
schtasks /Create /F /SC DAILY /ST 10:50 /TN "NCData\Betano NBA manana" /TR "\"%B%\" betano"
schtasks /Create /F /SC DAILY /ST 16:30 /TN "NCData\Betano NBA tarde" /TR "\"%B%\" betano"
