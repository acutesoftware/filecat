@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "FILECAT_PROD="
for /f "delims=" %%I in ('python -B -c "from config import PROD_FOLDER; print(PROD_FOLDER)"') do set "FILECAT_PROD=%%I"
if not defined FILECAT_PROD goto failed
if not exist "%FILECAT_PROD%\.venv\Scripts\python.exe" goto failed
"%FILECAT_PROD%\.venv\Scripts\python.exe" -B -c "from PySide6.QtWidgets import QApplication" >nul 2>&1
if errorlevel 1 goto missing_qt
popd
"%FILECAT_PROD%\.venv\Scripts\python.exe" -B "%~dp0filecat_gui.py" %*
exit /b %ERRORLEVEL%
:missing_qt
echo Cannot load PySide6 from "%FILECAT_PROD%\.venv". Run INSTALL.BAT for the current PROD_FOLDER. 1>&2
popd
exit /b 1
:failed
echo FileCat installation is missing. Run INSTALL.BAT first. 1>&2
popd
exit /b 1

