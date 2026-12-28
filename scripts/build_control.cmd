@echo off
rem Build HerbyControl.exe with the built-in .NET Framework compiler (no packages).
setlocal
set "CSC=%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if not exist "%CSC%" set "CSC=%WINDIR%\Microsoft.NET\Framework\v4.0.30319\csc.exe"
if not exist "%CSC%" (
  echo ERROR: csc.exe not found. Install .NET Framework 4.x.
  exit /b 1
)
pushd "%~dp0.."
echo Building HerbyControl.exe with "%CSC%" ...
"%CSC%" /nologo /target:winexe /codepage:65001 /optimize+ ^
  /out:HerbyControl.exe ^
  /r:System.Windows.Forms.dll /r:System.Drawing.dll ^
  /r:System.Management.dll /r:System.Web.Extensions.dll ^
  scripts\herby_control.cs
set "RC=%ERRORLEVEL%"
popd
if "%RC%"=="0" (echo OK: HerbyControl.exe built.) else (echo BUILD FAILED with code %RC%.)
exit /b %RC%
