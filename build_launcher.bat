@echo off
setlocal
cd /d "%~dp0"
set "CSC=%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if not exist "%CSC%" (
  echo [ERROR] csc.exe not found: %CSC%
  pause
  exit /b 1
)
"%CSC%" /nologo /target:winexe /out:"%~dp0MusicAnalyzerSetup.exe" /optimize+ ^
  /win32icon:"%~dp0assets\MusicAnalyzer.ico" ^
  /reference:System.dll /reference:System.Core.dll ^
  /reference:System.Drawing.dll /reference:System.Windows.Forms.dll ^
  /reference:System.IO.Compression.dll /reference:System.IO.Compression.FileSystem.dll ^
  "%~dp0launcher\MusicAnalyzerLauncher.cs"
if errorlevel 1 (
  echo [ERROR] build failed
  pause
  exit /b 1
)
echo Built: %~dp0MusicAnalyzerSetup.exe
if not "%~1"=="--no-pause" pause
