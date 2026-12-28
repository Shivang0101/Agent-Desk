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
if /i "%~1"=="server" goto server

echo Usage: .\desk.bat setup, up, workspace, check, logs, down or server
echo   setup      make .env, or fill in what is missing in it
echo   up         build and start everything
echo   workspace  make a workspace and print your invitation link
echo   check      ask each AI model one tiny question, to see which ones work
echo   logs       follow the logs
echo   down       stop everything, keep the data
echo   server     prepare a server of your own for the public version; docs\server.md says how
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
  echo   "Failed to download", "timed out" or "Idle timeout": the internet connection was too slow or stopped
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

:server
if "%~3"=="" (
  echo Usage: .\desk.bat server NAME@ADDRESS KEYFILE
  echo For example: .\desk.bat server azureuser@my-desk.centralindia.cloudapp.azure.com "%USERPROFILE%\Downloads\my-desk_key.pem"
  exit /b 1
)
if not exist "%~3" (
  echo There is no file "%~3". It is the key that Azure let you download once, usually in your Downloads folder.
  exit /b 1
)
rem The first time, ssh asks whether to trust the server. Answer yes.
scp -i "%~3" -r server "%~2:"
if errorlevel 1 (
  echo.
  echo The server could not be reached. Is it running, is the address right, and is port 22 open for your address?
  exit /b 1
)
ssh -t -i "%~3" "%~2" "sudo bash server/setup.sh"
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
