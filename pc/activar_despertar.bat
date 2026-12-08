@echo off
rem Activa en las 3 tareas NCData "Activar el equipo para ejecutar" y "Ejecutar lo antes posible si se perdio".
rem Doble clic una vez. No cambia el usuario ni el modo de inicio de sesion.
powershell -NoProfile -ExecutionPolicy Bypass -Command "foreach ($n in 'Rankings NBA','Betano NBA manana','Betano NBA tarde') { $s=(Get-ScheduledTask -TaskPath '\NCData\' -TaskName $n).Settings; $s.WakeToRun=$true; $s.StartWhenAvailable=$true; Set-ScheduledTask -TaskPath '\NCData\' -TaskName $n -Settings $s | Out-Null; $t=(Get-ScheduledTask -TaskPath '\NCData\' -TaskName $n).Settings; Write-Host $n ': despertar=' $t.WakeToRun ' recuperar=' $t.StartWhenAvailable }"
pause
