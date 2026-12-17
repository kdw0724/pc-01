@echo off
chcp 65001 >nul
pip install pillow -q
python "%~dp0hitomi_gui.py"
pause
