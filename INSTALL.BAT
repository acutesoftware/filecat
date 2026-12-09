@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "FILECAT_PROD="
for /f "delims=" %%I in ('python -B -c "from config import PROD_FOLDER; print(PROD_FOLDER)"') do set "FILECAT_PROD=%%I"
if not defined FILECAT_PROD goto failed
python -B -c "import sys; sys.exit(sys.version_info < (3, 12))" || goto failed
if not exist "%FILECAT_PROD%" mkdir "%FILECAT_PROD%" || goto failed
if not exist "%FILECAT_PROD%\filecat.local.json" copy /-Y "filecat.example.json" "%FILECAT_PROD%\filecat.local.json" || goto failed
if not exist "%FILECAT_PROD%\.venv\Scripts\python.exe" python -B -m venv "%FILECAT_PROD%\.venv" || goto failed
"%FILECAT_PROD%\.venv\Scripts\python.exe" -B -m pip install -r requirements.txt || goto failed
echo Start GUI.BAT and add folders in Setup. To replace live settings from JSON, use RUN.BAT import-config with --preview, then --apply.
popd
exit /b 0

:failed
echo FileCat installation failed. Check Python 3.12+ and access to PROD_FOLDER. 1>&2
popd
exit /b 1
