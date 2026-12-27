@echo off
REM ==========================================================================
REM  ApexWealth Launcher - double-click this file.
REM
REM  Opens a small window with one Start / Stop button. Start runs the backend
REM  and then the frontend and opens the app in your browser. Stop (or closing
REM  the window) shuts both down. No terminal windows stay open.
REM
REM  The window itself is launcher\apexwealth_launcher.pyw (plain Python +
REM  tkinter). This file only finds Python and starts it without a console.
REM ==========================================================================
setlocal
set "LAUNCHER=%~dp0launcher\apexwealth_launcher.pyw"
set "CHECK=import sys, tkinter; sys.exit(0 if sys.version_info >= (3, 7) else 1)"
set "PYW="

REM 1) The "py" launcher installed with Python from python.org
where py >nul 2>nul || goto try_pythonw
where pyw >nul 2>nul || goto try_pythonw
py -3 -c "%CHECK%" >nul 2>nul || goto try_pythonw
start "" pyw -3 "%LAUNCHER%"
exit /b 0

REM 2) pythonw.exe on PATH (Microsoft Store Python, Python install manager, ...)
:try_pythonw
for /f "delims=" %%P in ('where pythonw 2^>nul') do (
  if not defined PYW set "PYW=%%P"
)
if defined PYW goto check_pyw

REM 3) Usual install folders, in case Python isn't on PATH
for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*" "%LOCALAPPDATA%\Python\pythoncore-3*" "%ProgramFiles%\Python3*") do (
  if exist "%%~D\pythonw.exe" set "PYW=%%~D\pythonw.exe"
)
if not defined PYW goto no_python

:check_pyw
"%PYW%" -c "%CHECK%" >nul 2>nul || goto no_python
start "" "%PYW%" "%LAUNCHER%"
exit /b 0

:no_python
echo.
echo   ApexWealth needs Python 3.10 or newer, including tkinter.
echo.
echo   Install Python 3.12 from https://www.python.org/downloads/
echo   - tick "Add python.exe to PATH" in the installer
echo   - keep "tcl/tk and IDLE" ticked, it is on by default
echo.
echo   Then double-click "ApexWealth Launcher.bat" again.
echo.
pause
exit /b 1
