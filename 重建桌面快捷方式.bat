@echo off
setlocal
set "DIR=%~dp0"
if "%DIR:~-1%"=="\" set "DIR=%DIR:~0,-1%"
set "PYW="
set "PY="
for /f "delims=" %%I in ('where pythonw 2^>nul') do if not defined PYW set "PYW=%%I"
if not defined PYW (
  for /f "delims=" %%I in ('where python 2^>nul') do if not defined PY set "PY=%%I"
)
if not defined PYW (
  if defined PY (
    for %%I in ("%PY%") do if exist "%%~dpIpythonw.exe" set "PYW=%%~dpIpythonw.exe"
  )
)
if not defined PYW (
  echo Python not found. Install Python 3 and add it to PATH first.
  pause
  exit /b 1
)
set "TARGET=%USERPROFILE%\Desktop\Agan's Tool.cmd"
> "%TARGET%" echo @echo off
>> "%TARGET%" echo "%PYW%" "%DIR%\launch_dashboard.py"
if errorlevel 1 (
  echo FAILED: cannot write desktop shortcut.
) else (
  echo OK: desktop launcher created:
  echo   %TARGET%
)
echo.
pause
