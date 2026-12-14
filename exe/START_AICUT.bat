@echo off
chcp 65001 > nul
cd /d "%~dp0"
set "EXPECTED=246070272"
if exist "AICUT.exe" (
  for %%F in ("AICUT.exe") do if "%%~zF"=="%EXPECTED%" goto run
  del "AICUT.exe"
)
echo AICUT.exe 조각 6개를 합치는 중입니다. 처음 한 번만 합니다...
copy /b "AICUT.exe.001"+"AICUT.exe.002"+"AICUT.exe.003"+"AICUT.exe.004"+"AICUT.exe.005"+"AICUT.exe.006" "AICUT.exe" > nul
if errorlevel 1 goto failed
for %%F in ("AICUT.exe") do if not "%%~zF"=="%EXPECTED%" goto failed
:run
start "" "%~dp0AICUT.exe"
exit /b 0
:failed
if exist "AICUT.exe" del "AICUT.exe"
echo AICUT.exe를 합치지 못했습니다. 이 폴더에 AICUT.exe.001부터 AICUT.exe.006까지 6개가 모두 있는지 확인하세요.
pause
exit /b 1
