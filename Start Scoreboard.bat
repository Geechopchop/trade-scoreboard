@echo off
setlocal
pushd "%~dp0"
title Trade Scoreboard
echo.
echo   ============================================
echo    TRADE SCOREBOARD
echo   ============================================
echo.

set "PY="
where python >nul 2>nul && set "PY=python"
if not defined PY (where py >nul 2>nul && set "PY=py")

if not defined PY (
  echo   [!] Python was not found on PATH.
  echo       Install Python 3 from python.org, or ask for help installing it.
  echo.
  pause
  popd
  exit /b 1
)

rem ---- openpyxl is the only third-party dependency ----------------
%PY% -c "import openpyxl" >nul 2>nul
if errorlevel 1 (
  echo   [i] installing openpyxl ^(one-time^)...
  %PY% -m pip install --quiet openpyxl
  %PY% -c "import openpyxl" >nul 2>nul
  if errorlevel 1 (
    echo   [!] could not install openpyxl. Run manually:
    echo       %PY% -m pip install openpyxl
    echo.
    pause
    popd
    exit /b 1
  )
)

%PY% app.py
set RC=%ERRORLEVEL%
echo.
if not "%RC%"=="0" echo   [!] server exited with code %RC%
echo   Server stopped.
popd
pause
