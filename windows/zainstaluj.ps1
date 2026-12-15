# Installs MSYS2 UCRT64 packages Wallora 3 needs, then a desktop shortcut.
# Run:  powershell -ExecutionPolicy Bypass -File windows\zainstaluj.ps1
$ErrorActionPreference = "Stop"

$Msys = "C:\msys64"
$Bash = Join-Path $Msys "usr\bin\bash.exe"
$Python = Join-Path $Msys "ucrt64\bin\python.exe"
$Repo = Split-Path -Parent $PSScriptRoot
$Launcher = Join-Path $PSScriptRoot "wallora.cmd"

function Invoke-MsysPacman([string]$Command) {
    & $Bash -lc $Command
    if ($LASTEXITCODE -ne 0) {
        throw "pacman nie powiódł się ($LASTEXITCODE): $Command"
    }
}

if (-not (Test-Path $Bash)) {
    Write-Host "Instaluję MSYS2 (winget)..."
    winget install --id MSYS2.MSYS2 -e --accept-package-agreements --accept-source-agreements
    if (-not (Test-Path $Bash)) {
        throw "Nie ma $Bash. Zainstaluj MSYS2 z https://www.msys2.org i uruchom ten skrypt jeszcze raz."
    }
}

Write-Host "Aktualizuję MSYS2..."
# The first -Syu can ask for a restart of the shell. A second pass finishes it.
& $Bash -lc "pacman -Syu --noconfirm" | Out-Host
& $Bash -lc "pacman -Syu --noconfirm" | Out-Host

Write-Host "Instaluję GTK 4, libadwaita, Pythona, Pillow, mpv i ffmpeg..."
Invoke-MsysPacman "pacman -S --needed --noconfirm mingw-w64-ucrt-x86_64-gtk4 mingw-w64-ucrt-x86_64-libadwaita mingw-w64-ucrt-x86_64-python mingw-w64-ucrt-x86_64-python-gobject mingw-w64-ucrt-x86_64-python-pillow mingw-w64-ucrt-x86_64-mpv mingw-w64-ucrt-x86_64-ffmpeg"

if (-not (Test-Path $Python)) {
    throw "Po instalacji nadal nie ma $Python"
}

$Wsh = New-Object -ComObject WScript.Shell
$Desktop = [Environment]::GetFolderPath("Desktop")
$Shortcut = $Wsh.CreateShortcut((Join-Path $Desktop "Wallora 3.lnk"))
$Shortcut.TargetPath = $Launcher
$Shortcut.WorkingDirectory = $Repo
$Shortcut.WindowStyle = 7
$Shortcut.Description = "Wallora 3"
$Shortcut.Save()

Write-Host ""
Write-Host "Gotowe. Skrót „Wallora 3” jest na pulpicie."
Write-Host "Albo z tego folderu:  windows\wallora.cmd"
Write-Host "Tapeta z konsoli:      windows\wallora-cli.cmd --set C:\obraz.jpg"
Write-Host "Animacja wymaga mpv (właśnie zainstalowany) i rysuje się za ikonami pulpitu."
