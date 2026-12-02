@echo off
chcp 65001 > nul
cd /d "%~dp0"
set PYTHONUTF8=1
.venv\Scripts\python scripts\impact_backtest.py --suggest
.venv\Scripts\python scripts\impact_backtest.py --holdout
pause
