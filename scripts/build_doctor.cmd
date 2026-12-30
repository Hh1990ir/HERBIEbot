@echo off
rem Build HerbyDoctor.exe with the built-in .NET Framework compiler (no packages).
setlocal
set "CSC=%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if not exist "%CSC%" set "CSC=%WINDIR%\Microsoft.NET\Framework\v4.0.30319\csc.exe"
if not exist "%CSC%" (
  echo ERROR: csc.exe not found. Install .NET Framework 4.x.
  exit /b 1
)
pushd "%~dp0.."
echo Building HerbyDoctor.exe with "%CSC%" ...
"%CSC%" /nologo /target:winexe /codepage:65001 /optimize+ ^
  /out:HerbyDoctor.exe ^
  /r:System.Windows.Forms.dll /r:System.Drawing.dll ^
  /r:System.Web.Extensions.dll ^
  scripts\herby_doctor.cs
set "RC=%ERRORLEVEL%"
popd
if "%RC%"=="0" (echo OK: HerbyDoctor.exe built.) else (echo BUILD FAILED with code %RC%.)
exit /b %RC%
