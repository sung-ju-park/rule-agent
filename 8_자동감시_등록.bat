@echo off
chcp 65001 > nul
cd /d "%~dp0"
schtasks /create /tn "rule-agent 개정감시" /tr "%~dp0.venv\Scripts\python.exe %~dp0scripts\watch_revisions.py" /sc daily /st 09:00 /f
echo.
echo 매일 오전 9시에 법제처에서 개정을 확인하도록 등록했어요.
echo 끄려면: schtasks /delete /tn "rule-agent 개정감시" /f
pause
