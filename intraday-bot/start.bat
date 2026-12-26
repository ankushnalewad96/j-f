@echo off
cd /d "%~dp0"
if not exist bot.env (
  copy server\bot.env.example bot.env >nul
  echo Fill in your settings in Notepad, save, then run start.bat again.
  notepad bot.env
  pause
  exit /b
)
python -c "import numpy, pandas" 2>nul || python -m pip install numpy pandas
python intraday_bot.py check
python intraday_bot.py serve
pause
