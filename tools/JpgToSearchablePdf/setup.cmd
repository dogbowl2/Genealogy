@echo off
rem Creates the tool's Python environment (.venv) and installs the OCR engine into it.
rem
rem Usage: setup.cmd [path to python.exe]
rem
rem On Windows on ARM, pass an x64 Python: one of RapidOCR's dependencies (pyclipper) has no ARM64 build.
setlocal
set "PY=%~1"
if "%PY%"=="" set "PY=python"
"%PY%" -m venv "%~dp0.venv" || exit /b 1
"%~dp0.venv\Scripts\python.exe" -m pip install --only-binary=:all: --disable-pip-version-check -r "%~dp0requirements.txt" || exit /b 1
echo Done. Run jpg2pdf.cmd ^<folder^> to convert a folder of JPEGs.
