@echo off
REM Saját gépen futtatás (hosting nélkül): 5 percenként ellenőriz, amíg nyitva van az ablak.
REM Előtte másold le a config.local.example.json-t config.local.json néven, és írd bele a webhookot.
cd /d "%~dp0"
where python >nul 2>nul
if %errorlevel%==0 (
  python bot.py --loop 300
) else (
  py -3 bot.py --loop 300
)
pause
