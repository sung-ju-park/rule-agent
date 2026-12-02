@echo off
chcp 65001 > nul
cd /d "%~dp0"
set PYTHONUTF8=1
.venv\Scripts\python -m pip install -q -r requirements.txt
start "" http://127.0.0.1:8000
.venv\Scripts\python -m uvicorn rule_agent.web:app --host 127.0.0.1 --port 8000
pause
