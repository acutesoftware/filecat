@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "FILECAT_PROD="
for /f "delims=" %%I in ('python -B -c "from config import PROD_FOLDER; print(PROD_FOLDER)"') do set "FILECAT_PROD=%%I"
if not defined FILECAT_PROD goto failed
if not exist "%FILECAT_PROD%\.venv\Scripts\python.exe" goto failed
if "%~1"=="" (
    "%FILECAT_PROD%\.venv\Scripts\python.exe" -B -m filecat run
) else (
    "%FILECAT_PROD%\.venv\Scripts\python.exe" -B -m filecat %*
)
set "FILECAT_EXIT=%ERRORLEVEL%"
popd
exit /b %FILECAT_EXIT%

:failed
echo FileCat installation is missing. Run INSTALL.BAT first. 1>&2
popd
exit /b 1
