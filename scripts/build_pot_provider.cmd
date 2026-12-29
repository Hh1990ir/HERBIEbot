@echo off
rem Build the local bgutil PO-token provider server used by the PV downloader to
rem defeat YouTube's "confirm you're not a bot" wall.
rem
rem Steps: (1) clone the provider repo under tools\ (git-ignored) if missing,
rem (2) npm ci, (3) npx tsc -> build\main.js.  The plugin itself (the client)
rem is pip-installed as bgutil-ytdlp-pot-provider and the app starts the built
rem server automatically (PV_DOWNLOAD_POT_AUTOSTART, default true, port 4416).
setlocal
pushd "%~dp0.."
set "TOOLS=%CD%\tools"
set "SERVER=%TOOLS%\bgutil-pot-provider\server"

where node >nul 2>nul
if errorlevel 1 (
  echo ERROR: Node.js ^(^>=22^) not found on PATH. Install it first.
  popd
  exit /b 1
)

if not exist "%SERVER%" (
  echo Cloning Brainicism/bgutil-ytdlp-pot-provider into "%TOOLS%" ...
  if not exist "%TOOLS%" mkdir "%TOOLS%"
  git clone --depth 1 https://github.com/Brainicism/bgutil-ytdlp-pot-provider.git "%TOOLS%\bgutil-pot-provider"
  if errorlevel 1 (echo CLONE FAILED. & popd & exit /b 1)
)

pushd "%SERVER%"
echo Installing dependencies ^(npm ci^) ...
call npm ci
if errorlevel 1 (echo npm ci FAILED. & popd & popd & exit /b 1)
echo Building ^(npx tsc^) ...
call npx tsc
if errorlevel 1 (echo tsc FAILED. & popd & popd & exit /b 1)
popd

if exist "%SERVER%\build\main.js" (
  echo OK: provider server built at "%SERVER%\build\main.js".
  echo The app will start it automatically on port 4416 ^(PV_DOWNLOAD_POT_AUTOSTART^).
) else (
  echo BUILD FAILED: build\main.js not produced.
  popd
  exit /b 1
)
popd
exit /b 0
