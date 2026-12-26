@echo off
rem The Makefile's everyday commands, for Windows. Run from this folder: .\desk.bat setup
cd /d "%~dp0"
set DOCKER_CLI_HINTS=false

if /i "%~1"=="setup" goto setup
if /i "%~1"=="up" goto up
if /i "%~1"=="workspace" goto workspace
if /i "%~1"=="check" goto check
if /i "%~1"=="logs" goto logs
if /i "%~1"=="down" goto down

echo Usage: .\desk.bat setup, up, workspace, check, logs or down
echo   setup      make .env, or fill in what is missing in it
echo   up         build and start everything
echo   workspace  make a workspace and print your invitation link
echo   check      ask each AI model one tiny question, to see which ones work
echo   logs       follow the logs
echo   down       stop everything, keep the data
exit /b 1

:setup
powershell -NoProfile -ExecutionPolicy Bypass -File local\setup.ps1
exit /b %errorlevel%

:up
call :ready || exit /b 1
docker compose up --build --detach
if errorlevel 1 (
  echo.
  echo It did not start. The reason is in the lines above. Common ones:
  echo   "port is already allocated" or "ports are not available": change WEB_PORT or SIGN_IN_PORT in .env
  echo   "no space left on device": free some disk space, or run: docker system prune
  echo Then run this again. It goes on from where it stopped.
  exit /b 1
)
docker compose run --rm --no-deps worker python -m app.cli wait
exit /b %errorlevel%

:workspace
call :ready || exit /b 1
docker compose run --rm --env DB_PASSWORD=local-owner migrate python -m app.cli create-workspace "My company" "Me" --examples
exit /b %errorlevel%

:check
call :ready || exit /b 1
docker compose run --rm --no-deps worker python -m app.cli check-ai
exit /b %errorlevel%

:logs
call :ready || exit /b 1
docker compose logs --follow api guard worker
exit /b %errorlevel%

:down
call :ready || exit /b 1
docker compose down
exit /b %errorlevel%

:ready
if not exist .env (
  echo There is no .env yet. Run this first: .\desk.bat setup
  exit /b 1
)
docker info >nul 2>&1
if not errorlevel 1 exit /b 0
echo Docker is not running. Start Docker Desktop, wait until it says that the engine is running, and try again.
exit /b 1
