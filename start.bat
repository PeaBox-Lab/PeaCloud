@echo off
setlocal
rem Start the PeaCloud developer preview on Windows.
rem
rem Default: Docker Compose (API, worker, Redis, GUI).
rem Local:   API + worker + Vite from this shell, without Docker.

cd /d "%~dp0"

set "MODE=%~1"
if "%MODE%"=="" set "MODE=docker"

if /I "%MODE%"=="-h" goto help
if /I "%MODE%"=="--help" goto help
if /I "%MODE%"=="local" goto local
if /I "%MODE%"=="--local" goto local
if /I "%MODE%"=="docker" (
  shift
  goto docker
)
rem Anything else is treated as a Docker Compose argument (for example -d).
goto docker

:help
echo Usage: start.bat [docker^|local] [args...]
echo.
echo   docker  Start the Docker Compose preview stack ^(default^).
echo   local   Run the API, worker, and Vite GUI directly from this shell.
echo   -h      Show this help.
echo.
echo Extra arguments are passed to `docker compose up` in docker mode.
echo.
echo Examples:
echo   start.bat
echo   start.bat -d
echo   start.bat local
exit /b 0

:docker
where docker >nul 2>&1
if errorlevel 1 (
  echo Docker was not found. Run "start.bat local" to use Python and Node.
  exit /b 1
)
docker compose version >nul 2>&1
if errorlevel 1 (
  echo Docker Compose v2 was not found. Install the Compose plugin or run "start.bat local".
  exit /b 1
)

if not exist .env copy /Y .env.example .env >nul

echo Starting PeaCloud with Docker Compose...
echo   GUI:  http://localhost:5173
echo   API:  http://localhost:8000/api/health
echo   Docs: http://localhost:8000/docs

rem Rebuild the argument list without the optional mode token.
set "EXTRA="
:collect
if "%~1"=="" goto collected
set "EXTRA=%EXTRA% %~1"
shift
goto collect
:collected

docker compose up --build %EXTRA%
exit /b %ERRORLEVEL%

:local
if not exist .env copy /Y .env.example .env >nul

where python >nul 2>&1
if not errorlevel 1 (
  set "PYTHON=python"
) else (
  where py >nul 2>&1
  if errorlevel 1 (
    echo Python 3.10+ is required for local mode.
    exit /b 1
  )
  set "PYTHON=py -3"
)

where npm >nul 2>&1
if errorlevel 1 (
  echo Node.js/npm is required for local mode.
  exit /b 1
)

if not exist .venv\Scripts\python.exe (
  echo Creating Python virtual environment...
  %PYTHON% -m venv .venv
  if errorlevel 1 exit /b 1
)
call .venv\Scripts\activate.bat

python -m pip install -r requirements.txt
if errorlevel 1 exit /b 1

rem PeaCloud reads process environment variables; it does not load .env itself.
for /f "usebackq eol=# tokens=1,* delims==" %%A in (".env") do set "%%A=%%B"

if not exist frontend\node_modules (
  echo Installing frontend dependencies...
  pushd frontend
  npm ci
  popd
  if errorlevel 1 exit /b 1
)

echo Starting PeaCloud locally (dev-header mode)...
echo   GUI:  http://localhost:5173
echo   API:  http://localhost:8000/api/health
echo   Docs: http://localhost:8000/docs
echo Closing the API/Worker console windows stops those services.

start "PeaCloud API" /MIN cmd /c "uvicorn app.main:app --reload --port 8000"
start "PeaCloud Worker" /MIN cmd /c "python -m app.workers.worker"

pushd frontend
npm run dev
set "EXITCODE=%ERRORLEVEL%"
popd

taskkill /FI "WINDOWTITLE eq PeaCloud API*" /T /F >nul 2>&1
taskkill /FI "WINDOWTITLE eq PeaCloud Worker*" /T /F >nul 2>&1
exit /b %EXITCODE%
