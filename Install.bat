@echo off
rem Copies this folder to %LOCALAPPDATA%\AtlasDataExtractor and puts a shortcut on your Desktop.
rem Running it again updates the program and keeps the data you already saved.
setlocal
set "SRC=%~dp0"
if "%SRC:~-1%"=="\" set "SRC=%SRC:~0,-1%"
set "DST=%LOCALAPPDATA%\AtlasDataExtractor"
echo Installing to %DST% ...
if exist "%DST%\app\data" (
  robocopy "%SRC%" "%DST%" /E /NFL /NDL /NJH /NJS /NP /XD "%SRC%\app\data" "%SRC%\.git" >nul
) else (
  robocopy "%SRC%" "%DST%" /E /NFL /NDL /NJH /NJS /NP /XD "%SRC%\.git" >nul
)
if errorlevel 8 (
  echo Copy failed.
  pause
  exit /b 1
)
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$d=[Environment]::GetFolderPath('Desktop'); $s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d 'Atlas Data Extractor.lnk'));" ^
  "$s.TargetPath='%DST%\Atlas Data Extractor.bat'; $s.WorkingDirectory='%DST%'; $s.IconLocation='%SystemRoot%\System32\shell32.dll,22';" ^
  "$s.Description='Find a company''s annual report on NSE and check its figures'; $s.Save()"
echo.
echo Done. Open "Atlas Data Extractor" on your Desktop.
pause
