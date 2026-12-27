@echo off
setlocal
set "PROJECT_DIR=%~dp0.."
if defined PYTHONPATH (
    set "PYTHONPATH=%PROJECT_DIR%\src;%PYTHONPATH%"
) else (
    set "PYTHONPATH=%PROJECT_DIR%\src"
)
python -m download_sorter %*
