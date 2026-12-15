@echo off
cd /d "%~dp0"
if not exist .venv (
  echo Creating virtual environment...
  python -m venv .venv
)
call .venv\Scripts\activate.bat
echo Installing requirements (first time takes a minute)...
pip install -q -r requirements.txt
echo.
if not exist .env echo NOTE: no .env file yet. Copy .env.example to .env and add your GEMINI_API_KEY for AI features.
where ffmpeg >nul 2>nul || echo NOTE: FFmpeg was not found. Install it and add it to PATH to create thank-you videos.
echo Starting TreeTalk AI at http://127.0.0.1:8000
python -m uvicorn backend.app.main:app --reload --host 127.0.0.1 --port 8000
pause
