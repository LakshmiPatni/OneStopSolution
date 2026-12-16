@echo off
setlocal
title Model Orchestrator - launcher

set "ROOT=%~dp0"
set "BACKEND=%ROOT%backend"
set "FRONTEND=%ROOT%frontend"

if not exist "%BACKEND%\.venv\Scripts\python.exe" (
  echo [setup] Creating Python virtual environment...
  python -m venv "%BACKEND%\.venv" || goto :fail
  "%BACKEND%\.venv\Scripts\python.exe" -m pip install -r "%BACKEND%\requirements.txt" || goto :fail
)

if not exist "%BACKEND%\.env" (
  echo [setup] No backend\.env found. Copying .env.example - add your API keys there.
  copy "%BACKEND%\.env.example" "%BACKEND%\.env" >nul
)

if not exist "%FRONTEND%\node_modules" (
  echo [setup] Installing frontend packages...
  pushd "%FRONTEND%" && call npm install && popd || goto :fail
)

echo [start] Ollama check (optional, backend works without it)...
curl -s --max-time 3 http://localhost:11434/api/tags >nul 2>&1 || echo         Ollama not running. Start it for local models.

rem Use port 8000 if it is free, otherwise the next free port. Vite reads the choice from frontend\.backend-port.
for /f %%P in ('"%BACKEND%\.venv\Scripts\python.exe" "%BACKEND%\scripts\free_port.py" 8000') do set "PORT=%%P"
if not defined PORT set "PORT=8000"
> "%FRONTEND%\.backend-port" echo %PORT%

echo [start] Launching backend on http://localhost:%PORT%
start "Backend - FastAPI" cmd /k "cd /d "%BACKEND%" && call .venv\Scripts\activate.bat && uvicorn app.main:app --reload --port %PORT%"

echo [start] Launching frontend on http://localhost:5173
start "Frontend - Vite" cmd /k "cd /d "%FRONTEND%" && npm run dev"

echo [start] Waiting for the frontend to come up (first start can take a minute)...
set /a TRIES=0
:waitloop
set /a TRIES+=1
curl -s -o NUL http://localhost:5173 >NUL 2>&1 && goto ready
if %TRIES% GEQ 90 goto ready
ping -n 2 127.0.0.1 >NUL
goto waitloop
:ready
start "" http://localhost:5173
echo.
echo Both servers are running in their own windows. Close those windows to stop them.
exit /b 0

:fail
echo.
echo [error] Setup failed. Read the messages above.
pause
exit /b 1
