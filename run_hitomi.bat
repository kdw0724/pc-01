@echo off
chcp 65001 >nul
python "%~dp0hitomi_dl.py" %*
pause
