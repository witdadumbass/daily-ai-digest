@echo off
chcp 65001 >nul
cd /d "%~dp0"
set GEMINI_API_KEY=
set DISCORD_WEBHOOK_URL=
python scripts\fetch_digest.py

pause