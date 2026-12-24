@echo off
REM ============================================================================
REM ATHENA x LUX x DIVA — Lightweight Auto-Restart Launcher (Drive B Isolated)
REM Safe to run concurrently with MT5 LIVE P32_C5 (~30 MB RAM, $0 Cloud API)
REM ============================================================================
title ATHENA x LUX x DIVA Bot (@YourAthenaDivaBot)
cd /d .
set TEMP=.\.cache\tmp
set TMP=.\.cache\tmp
set PYTHONUNBUFFERED=1

:loop
echo [%date% %time%] Starting @YourAthenaDivaBot...
.\.venv\Scripts\python.exe -u tools\athena_diva_bot\athena_lux_telegram_bot.py
echo [%date% %time%] Bot exited (code %errorlevel%). Restarting in 5s...
timeout /t 5 /nobreak >nul
goto loop
