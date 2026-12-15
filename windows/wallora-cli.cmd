@echo off
rem Wallora 3 on Windows. Uses the bundled runtime when this tree has ucrt64\,
rem otherwise a system-wide MSYS2 install.
rem Pass arguments through: wallora-cli.cmd --set C:\obraz.jpg
setlocal
set "HERE=%~dp0"
if exist "%HERE%..\ucrt64\bin\python.exe" (
  set "ROOT=%HERE%.."
  set "UCRT=%HERE%..\ucrt64"
) else (
  set "ROOT=%HERE%.."
  set "UCRT=C:\msys64\ucrt64"
)
set "PATH=%UCRT%\bin;%ROOT%\tools\mpv;%ROOT%\tools\ffmpeg;%PATH%"
set "PYTHONPATH=%ROOT%\src"
set "GI_TYPELIB_PATH=%UCRT%\lib\girepository-1.0"
set "XDG_DATA_DIRS=%UCRT%\share"
set "GDK_PIXBUF_MODULE_FILE=%UCRT%\lib\gdk-pixbuf-2.0\2.10.0\loaders.cache"
if not exist "%LOCALAPPDATA%\wallora" mkdir "%LOCALAPPDATA%\wallora"
if not exist "%GDK_PIXBUF_MODULE_FILE%" (
  if exist "%UCRT%\bin\gdk-pixbuf-query-loaders.exe" (
    "%UCRT%\bin\gdk-pixbuf-query-loaders.exe" > "%GDK_PIXBUF_MODULE_FILE%"
  )
)
set "PY=%UCRT%\bin\python.exe"
if not exist "%PY%" (
  echo Wallora: brak %PY%.
  echo Uruchom w PowerShellu:  powershell -ExecutionPolicy Bypass -File "%HERE%zainstaluj.ps1"
  exit /b 1
)
"%PY%" -m wallora.main %*
exit /b %ERRORLEVEL%
