@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "TCL_LIBRARY=%~dp0runtime\tcl\tcl8.6"
set "TK_LIBRARY=%~dp0runtime\tcl\tk8.6"
set "HF_HUB_OFFLINE=1"
set "TRANSFORMERS_OFFLINE=1"
start "" "%~dp0runtime\pythonw.exe" -B -X utf8 -m meeting_capture
