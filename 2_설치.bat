@echo off
chcp 65001 > nul
cd /d "%~dp0"
where python > nul 2>&1
if %errorlevel%==0 (python -m venv .venv) else (py -m venv .venv)
.venv\Scripts\python -m pip install --upgrade pip -q
.venv\Scripts\python -m pip install -r requirements.txt
echo.
echo 설치 완료
pause
