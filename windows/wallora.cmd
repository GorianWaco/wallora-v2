@echo off
rem Double-click launcher. The console closes; the window stays (pythonw).
setlocal
set "HERE=%~dp0"
if exist "%HERE%..\ucrt64\bin\python.exe" (
  set "ROOT=%HERE%.."
  set "UCRT=%HERE%..\ucrt64"
) else if exist "%HERE%ucrt64\bin\python.exe" (
  set "ROOT=%HERE%"
  set "UCRT=%HERE%ucrt64"
) else (
  set "ROOT=%HERE%.."
  set "UCRT=C:\msys64\ucrt64"
)
set "PATH=%UCRT%\bin;%ROOT%\tools\mpv;%ROOT%\tools\ffmpeg;%PATH%"
set "PYTHONPATH=%ROOT%\src"
set "GI_TYPELIB_PATH=%UCRT%\lib\girepository-1.0"
set "XDG_DATA_DIRS=%UCRT%\share"
set "GDK_PIXBUF_MODULE_FILE=%UCRT%\lib\gdk-pixbuf-2.0\2.10.0\loaders.cache"
if not exist "%GDK_PIXBUF_MODULE_FILE%" (
  if exist "%UCRT%\bin\gdk-pixbuf-query-loaders.exe" (
    "%UCRT%\bin\gdk-pixbuf-query-loaders.exe" > "%GDK_PIXBUF_MODULE_FILE%"
  )
)
set "PYW=%UCRT%\bin\pythonw.exe"
set "PY=%UCRT%\bin\python.exe"
if exist "%PYW%" (
  start "" "%PYW%" -m wallora.main %*
  exit /b 0
)
if exist "%PY%" (
  start "" "%PY%" -m wallora.main %*
  exit /b 0
)
echo Wallora: najpierw windows\zainstaluj.ps1 albo uruchom Wallora.exe
exit /b 1
