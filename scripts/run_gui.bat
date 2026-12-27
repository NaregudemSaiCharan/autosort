@echo off
setlocal
set "PROJECT_DIR=%~dp0.."
if defined PYTHONPATH (
    set "PYTHONPATH=%PROJECT_DIR%\src;%PYTHONPATH%"
) else (
    set "PYTHONPATH=%PROJECT_DIR%\src"
)
start "" pythonw -m download_sorter gui %*
