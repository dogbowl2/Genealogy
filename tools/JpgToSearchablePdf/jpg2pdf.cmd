@echo off
rem Runs jpg2pdf with the tool's own Python environment, from any folder.
setlocal
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo The Python environment is missing. Run setup.cmd in %~dp0 first. 1>&2
  exit /b 1
)
set "PYTHONPATH=%~dp0"
"%~dp0.venv\Scripts\python.exe" -m jpg2pdf %*
