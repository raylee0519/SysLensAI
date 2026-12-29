@echo off
rem Builds dist\SysLens\SysLens.exe and, if NSIS is installed, the installer dist\SysLens_setup.exe.
rem Needs Python 3.10 or newer; run by double click.
cd /d "%~dp0.."
set PY=
where py >nul 2>nul && set PY=py -3
if not defined PY where python >nul 2>nul && set PY=python
if not defined PY goto nopython
if not exist .venv-build\Scripts\python.exe %PY% -m venv .venv-build
if errorlevel 1 goto nopython
.venv-build\Scripts\python.exe -m pip install --quiet --upgrade pyinstaller -r app\requirements.txt
if errorlevel 1 goto failed
.venv-build\Scripts\python.exe -m PyInstaller --noconfirm --distpath build\out --workpath build app\syslens.spec
if errorlevel 1 goto failed
rem Replace only the program, so that a downloaded model and the alert history stay
if exist dist\SysLens\_internal rmdir /s /q dist\SysLens\_internal
robocopy build\out\SysLens dist\SysLens /E /R:2 /W:1 /NFL /NDL /NJH /NJS /NP
if errorlevel 8 goto inuse
if not exist dist\SysLens\models mkdir dist\SysLens\models
if not exist dist\SysLens\llama mkdir dist\SysLens\llama
echo.
echo Done: dist\SysLens\SysLens.exe
set NSIS=%ProgramFiles(x86)%\NSIS\makensis.exe
if not exist "%NSIS%" goto nonsis
"%NSIS%" /V2 app\installer.nsi
if errorlevel 1 goto failed
echo Done: dist\SysLens_setup.exe
goto finish
:nonsis
echo.
echo No installer was made, because NSIS is missing. Install it and run this file again:
echo   winget install NSIS.NSIS
:finish
explorer dist
set /p _=Press Enter to close.
exit /b 0
:nopython
echo Python was not found. Install it with:  winget install Python.Python.3.12
echo Then open this file again.
set /p _=Press Enter to close.
exit /b 1
:inuse
echo.
echo SysLens.exe could not be replaced. Close it if it is open, then run this file again.
set /p _=Press Enter to close.
exit /b 1
:failed
echo.
echo The build failed. The reason is shown above.
set /p _=Press Enter to close.
exit /b 1
