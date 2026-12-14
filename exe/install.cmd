@echo off
rem AICUT Studio install (current user, no administrator rights needed)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
pause
