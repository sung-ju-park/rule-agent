@echo off
chcp 65001 > nul
cd /d "%~dp0"
set PYTHONUTF8=1
where python > nul 2>&1
if %errorlevel%==0 (python scripts\check_gemini.py) else (py scripts\check_gemini.py)
echo.
pause
