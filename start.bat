@echo off
setlocal
rem OpenDennik: spustenie vo Windows. Udaje su v %LOCALAPPDATA%\OpenDennik\data, mimo OneDrive (databaza sa so synchronizaciou neznasa),
rem kniznice maju vlastne prostredie v %LOCALAPPDATA%\OpenDennik\venv. Do systemu sa neinstaluje nic okrem Pythonu, ak chyba.
title OpenDennik
cd /d "%~dp0"
if "%OPENDENNIK_HOME%"=="" set "OPENDENNIK_HOME=%LOCALAPPDATA%\OpenDennik"
if "%DENNIK_DATA%"=="" set "DENNIK_DATA=%OPENDENNIK_HOME%\data"
set "VPY=%OPENDENNIK_HOME%\venv\Scripts\python.exe"
if not exist "%OPENDENNIK_HOME%" mkdir "%OPENDENNIK_HOME%"

if not exist run.py (
  echo.
  echo   Najprv rozbal cely ZIP do priecinka a start.bat spusti odtial.
  echo   Unpack the whole ZIP first and run start.bat from the unpacked folder.
  goto fail
)
if exist "%VPY%" goto libs

:findpy
set "PY="
for %%C in ("py -3" "python" "python3") do if not defined PY (
  %%~C -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>nul && set "PY=%%~C"
)
if not defined PY for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*" "%ProgramFiles%\Python3*") do if not defined PY (
  "%%~D\python.exe" -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>nul && set "PY="%%~D\python.exe""
)
if defined PY goto venv
if defined TRIED goto nopy
echo.
echo   Program potrebuje Python 3.11 alebo novsi a v pocitaci ho nenasiel.
echo   Python 3.11 or newer is needed and was not found on this computer.
echo.
where winget >nul 2>nul || goto nopy
choice /c AN /m "Nainstalovat Python teraz? A = ano / yes, N = nie / no"
if errorlevel 2 goto nopy
winget install --id Python.Python.3.13 --exact --source winget --scope user
set TRIED=1
goto findpy

:nopy
echo.
echo   Stiahni Python zo stranky https://www.python.org/downloads/ , nainstaluj ho a start.bat spusti znova.
echo   Download Python from https://www.python.org/downloads/ , install it and run start.bat again.
goto fail

:venv
echo   Pripravujem prostredie / Preparing the environment...
%PY% -m venv "%OPENDENNIK_HOME%\venv" || goto fail

:libs
fc /b requirements.lock "%OPENDENNIK_HOME%\venv\installed.lock" >nul 2>nul && goto run
echo   Instalujem kniznice, prvykrat to trva par minut / Installing libraries, the first time takes a few minutes...
"%VPY%" -m pip install --quiet --disable-pip-version-check -r requirements.lock
if errorlevel 1 (
  echo.
  echo   Kniznice sa nepodarilo stiahnut. Skontroluj pripojenie na internet a spusti start.bat znova.
  echo   The libraries could not be downloaded. Check the internet connection and run start.bat again.
  goto fail
)
copy /y requirements.lock "%OPENDENNIK_HOME%\venv\installed.lock" >nul

:run
echo.
echo   OpenDennik bezi na http://localhost:8765 . Toto okno nechaj otvorene, program ukoncis jeho zatvorenim.
echo   OpenDennik runs at http://localhost:8765 . Keep this window open; close it to stop the program.
echo.
"%VPY%" run.py %*
if errorlevel 1 goto fail
exit /b 0

:fail
echo.
if not defined OPENDENNIK_NOPAUSE pause
exit /b 1
