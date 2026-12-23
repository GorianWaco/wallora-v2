# Changelog

## 3.3.3 — animowana tapeta idzie przez kartę graficzną

### Zmienione
- Na GNOME odtwarzacz pulpitu rysuje przez `--vo=gpu` i nie czeka na vsync tej warstwy. Na NVIDIA dekoduje NVDEC, na innych kartach `--hwdec=auto-copy`. H.264 nie dostaje już dekodera Vulkan, który zatrzymywał obraz na pierwszej klatce

## 3.3.2 — tapeta nie zasłania ikon pulpitu

### Naprawione
- Animowane okno nie dostaje już stanu „pod spodem”. Mutter kładzie ten stan nad warstwą pulpitu, więc film zasłaniał foldery
- Na GNOME Wayland sam typ pulpitu i tak zostaje nad ikonami Desktop Icons, bo to okno X11. Rozszerzenie `wallora-desktop@gorian` opuszcza je pod foldery i pliki i oddaje kliknięcia. GNOME wczytuje je przy następnym logowaniu

## 3.3.1 — filmy na playliście grają raz, bez mignięcia

### Zmienione
- Playlista złożona z samych filmów gra każdy plik raz i od razu przechodzi do następnego. Nie czeka na interwał i nie restartuje odtwarzacza
- Przejście nie zmienia statycznej tapety, więc GNOME nie robi efektu zanikania
- Okno wideo jest warstwą pulpitu zanim się pojawi. Przy włączeniu nie miga już zwykłe okno

## 3.3.0 — nazwane playlisty

### Dodane
- Sekcja **Playlisty** w pasku bocznym: nazwa, **Zapisz**, **Nowa**, lista zapisów, **Wczytaj**, **Zmień** i **Usuń**
- Zapis zostaje w ustawieniach Wallory. Wczytanie otwiera tę listę i ustawia ją jako źródło automatycznej zmiany
- Otwarta playlista bez zapisu jest opisana jako niezapisana. Zmiana kolejności nie nadpisuje zapisu, dopóki nie naciśniesz Zapisz

## 3.2.0 — playlist tapet

### Dodane
- Playlist: własna kolejność tapet (przycisk „Do playlisty”, filtr Playlist, strzałki w górę i w dół)
- Odtwarzanie tej listy albo biblioteki **po kolei** albo **losowo**. Losowo przechodzi całą listę bez powtórki, potem tasuje od nowa
- Na pasku widać źródło (wszystkie, ulubione, ostatnie, playlista) i tryb

### Naprawione
- Tryb po kolei brał w kółko tę samą tapetę. Teraz idzie po liście i zawija się na początek

## 3.1.0 — Windows

### Dodane
- Ta sama Wallora 3 działa na Windows 10 i 11. Statyczna tapeta idzie przez pulpit Windowsa (wypełnij, dopasuj, rozciągnij, wyśrodkuj, kafelki, rozpięcie). Animacja (MP4, WebM, GIF) gra za ikonami przez mpv. Ekran blokady (Win+L) jest osobno od pulpitu
- Autostart losowej tapety i wznowienie animacji po zalogowaniu zapisują się w rejestrze użytkownika
- Import teł Steam czyta instalację z rejestru
- `windows\zainstaluj.ps1` stawia MSYS2, GTK 4, libadwaita, Pythona, Pillow, mpv i skrót na pulpicie

## 3.0.1 — korekcja obrazu w osobnym oknie

### Zmienione
- Korekcja obrazu nie siedzi już w pasku biblioteki. Otwiera się własnym oknem (przycisk w pasku i ikona w nagłówku), z dużym podglądem
- Suwaki są w grupach: światło, kolor, szczegół, krawędzie, tło po bokach. Tło po bokach jest aktywne przy skalowaniu z rozmytym tłem
- Doszły cienie i światła, wyglądy (ciepły, kinowy, nocny i inne), podgląd oryginału i reset jednego suwaka. Zapis suwaka czeka, aż przestanie się ruszać

## 3.0.0 — Wallora 3

### Zmienione
- Aplikacja nazywa się Wallora 3. Identyfikator Flatpak (`org.wallora.Wallora`), ustawienia i folder źródeł `wallora-v2` zostają

### Dodane
- Ta paczka wnosi też osobną statyczną tapetę ekranu logowania z 0.2.21

## 0.2.21 — osobna statyczna tapeta ekranu logowania

### Dodane
- Przycisk „Na ekran logowania” i sekcja w preferencjach ustawiają obraz GDM niezależnie od pulpitu. Film trafia tam jako jedna klatka. Zapis prosi o klucz FIDO. Widać go po wylogowaniu. `--set-login PLIK` i `--clear-login`

## 0.2.20 — animowana tapeta wraca po restarcie (Flatpak)

### Naprawione
- Autostart i usługa `wallora-restore-animated` lądowały w piaskownicy (`~/.var/app/org.wallora.Wallora/config`), a GNOME i `systemctl --user` czytają tylko `~/.config`. Po restarcie nic nie odpalało odtwarzacza. Teraz pliki idą na hosta, stare kopie z sandboxa są usuwane, a restore ponownie zapisuje autostart gdy tapeta już działa

## 0.2.19 — tapeta nie jest oknem w podglądzie GNOME

### Naprawione
- Druga instancja Flatpaka nie zabijała starego mpv (inny PID namespace), a przypinanie wracało po **pierwszym** oknie. Nowa tapeta zostawała zwykłym oknem `wallora-desktop-wallpaper` w Super/podglądzie. Teraz zabijane są wszystkie odtwarzacze (także przez `flatpak-spawn --host`), przypinane są **wszystkie** okna, a Mutter dostaje `_NET_WM_STATE` ClientMessage (`SKIP_TASKBAR` / `SKIP_PAGER` / `BELOW`)

## 0.2.18 — MP4 na GNOME (nie tylko WebM)

### Naprawione
- H.264 MP4 na GNOME Wayland z `--vo=gpu --hwdec=auto` (NVIDIA) często rysowało **jedną klatkę**. WebM/VP9 działało. Na GNOME mpv używa `--vo=x11 --hwdec=no`, żeby obraz się faktycznie odświeżał

## 0.2.17 — animowane tapety znowu na warstwie pulpitu

### Naprawione
- 0.2.16 zmieniało okno mpv na zwykłe (NORMAL + maximize). Na GNOME odtwarzacz stawał się zombie i **przestały działać też te tapety, które wcześniej szły**. Z powrotem `_NET_WM_WINDOW_TYPE_DESKTOP`
- Przypinanie warstwy trwa, dopóki odtwarzacz żyje (nie tylko 90 s)

## 0.2.16 — wideo na GNOME nie chowa się pod plakatem

### Naprawione
- Próba ułożenia wideo nad plakatem Muttera (cofnięte w 0.2.17 — psuło odtwarzacz)

## 0.2.15 — wszystkie posiadane tła profilu Steam (wideo)

### Naprawione
- Import ze Steam brał z ekwipunku tylko JPG „View Full Size”. Animowane tła (``movie_webm``) są w API `GetProfileItemsOwned` — Wallora ich nie widziała, więc w bibliotece były same klatki, bez wideo
- Po imporcie filtr skakał na „Animowane”, więc statyczne tła znikały z siatki

## 0.2.14 — tapety na GNOME 50 / Flatpak

### Naprawione
- **Statyczna tapeta w ogóle nie trafiała na pulpit.** GNOME Platform 50 w Flatpaku używa `GKeyfileSettingsBackend`, więc `gsettings` zapisywał tylko `~/.var/app/.../settings/keyfile`. Aplikacja zgłaszała sukces, a GNOME nadal miało starą tapetę. Teraz ustawienie idzie przez `flatpak-spawn --host gsettings`, z portalem Wallpaper jako zapasem; plik dostaje unikalną nazwę, żeby Mutter przeładował obraz
- Flatpakowy mpv jest budowany **bez Lua**, więc `--no-osc` to nieznana opcja i **mpv wychodzi od razu**. Wallora i tak zgłaszała „ustawiono tapetę”, a na pulpicie zostawała tylko klatka plakatu
- Nieznane flagi mpv są teraz odrzucane; po starcie sprawdzane jest, czy odtwarzacz żyje; log w `mpv.log`
- Na NVIDIA nie wymuszamy `gpu-context=x11egl` (działa Vulkan)

## 0.2.13 — Plasma: tapeta obraz i wideo bez mpv za panelem

### Nowe
- Na KDE Plasma statyczna tapeta idzie przez `plasma.py` (plugin obrazu + ekran blokady)
- Animowane tapety na Plasma używają wtyczki wideo, a nie `mpv-desktop` za `plasmashell`

## 0.2.12 — tapeta po przelogowaniu, nie zombie z poprzedniej sesji

### Naprawione
- `mpv` startuje w nowej sesji procesowej, więc **przeżywa wylogowanie**. Po kolejnym logowaniu restore widział żywy PID, pisał „już działa” i **nie odpalał odtwarzacza** — okno było na martwym XWayland (`saw=False` w `desktop_pin.log`)
- Restore wymaga okna na **bieżącym** `DISPLAY` / istniejącego `XAUTHORITY`. Stary proces jest zabijany i tapeta startuje od nowa
- Przy końcu sesji graficznej `ExecStop=wallora --release-session` gasi odtwarzacz, ale zostawia autostart na następne logowanie

## 0.2.11 — restore nie wyłącza sam siebie po logowaniu

### Naprawione
- `wallora --restore-animated` wołał `set_animated()` → `stop()` → `systemctl disable --now` i **zabijał własną usługę** zanim mpv zdążył wystartować. Stan tapety i autostart znikały przy każdym restarcie
- Plakat (`set_wallpaper`) też wywoływał pełny `stop()` i kasował przywracanie
- Usługa startowała z `WantedBy=default.target` (za wcześnie, bez `DISPLAY`/`WAYLAND_DISPLAY`). Teraz `WantedBy=graphical-session.target` i restore importuje środowisko z menedżera użytkownika / gnome-shell
- Status „przywracanie aktywne” nie kłamie już, gdy plik `.service` leży na dysku, ale `systemctl is-enabled` jest `disabled`

## 0.2.10 — restore po logowaniu na GNOME 50

### Naprawione
- GNOME 50 pomijało `org.wallora.Wallora.animated.desktop`, bo miało `X-GNOME-Autostart-Phase` (traktowane jako usługa sesji, której gnome-session już nie startuje). systemd-xdg-autostart-generator dopisywał wtedy `NotShowIn=GNOME` — tapeta nie wracała po zalogowaniu
- Autostart jest zwykłą aplikacją XDG + własna usługa `wallora-restore-animated.service` (`WantedBy=default.target`)
- Restore zapisuje `~/.cache/wallora/restore.log` i nie odpala dwóch odtwarzaczy naraz
- Stary PID z poprzedniej sesji nie blokuje restore (sprawdzane jest, czy proces to naprawdę tapeta Wallory)

## 0.2.9 — kopia ulubionych poza systemem

### Dodane
- Folder kopii ulubionych (drugi dysk / Nextcloud / Dokumenty / pendrive) — tapety przeżywają reinstalację
- Preferencje: wybór folderu, auto-kopiowanie przy ★, „Skopiuj obecne ulubione”, „Przywróć z folderu”
- Przycisk w sidebarze: „Zapisz kopię ulubionej…”
- Indeks `wallora-favorites.json` w folderze kopii + `CZYTAJ-MNIE.txt`
- Po dodaniu tego folderu do biblioteki ulubione wracają same
- CLI: `--export-favorites [FOLDER]`, `--restore-favorites [FOLDER]`

## 0.2.8 — restore po restarcie znowu jako tapeta, nie okno

### Naprawione
- Po logowaniu animacja nie zostaje zwykłym oknem mpv: `wallora --restore-animated` wychodził zanim wątek zdążył ustawić `_NET_WM_WINDOW_TYPE_DESKTOP`
- Przypinanie okna jest teraz **osobnym procesem** (`python -m wallora.animated --pin-desktop`) — przeżywa koniec restore i ponawia wskazówki przez ~90 s (GNOME/XWayland resetuje je przy starcie)
- Restore czeka na GNOME Shell + XWayland/EWMH zanim odpali mpv
- Jeśli player już działa jako zwykłe okno, restore przypina go ponownie zamiast nic nie robić

## 0.2.7 — import tapet ze Steam (ekwipunek + wideo)

### Naprawione
- Import nie kasuje już prawdziwych teł jako „za słabe” (odrzuca tylko kafelki sklepu ~300×168)
- W GUI widać postęp importu zamiast milczenia przez kilka minut
- Pobierane są też **MP4** (nie tylko webm)
- Animowana tapeta nie jest już oknem nad pulpitem: kursor zostaje, mysz przechodzi na wylot (GNOME Wayland / XWayland)

### Dodane
- Import **ekwipunku** Steam (zalogowany klient): posiadane tła profilu
- Przycisk: „Import tapet ze Steam”

## 0.2.6 — przywracanie animowanej tapety po restarcie

### Dodane
- Autostart `org.wallora.Wallora.animated.desktop` przy ustawieniu animacji
- CLI: `wallora --restore-animated` (używane przy logowaniu)
- Stan w `~/.cache/wallora/animated_state.json` jest wznawiany po restarcie
- „Zatrzymaj animację” usuwa autostart (nie wraca po restarcie)
- Preferencje: status przywracania + przycisk testowy

## 0.2.5 — auto-import tła ustawionego w profilu Steam

### Dodane
- Odczyt **aktualnie ustawionego** tła profilu z `localconfig.vdf` + publicznego API Steam
- **Historia**: każde kolejne tło, które ustawisz w profilu, zostaje zapamiętane i w bibliotece
- **Auto-import przy starcie** Wallory (+ co 10 min gdy app jest otwarta) — bez klikania
- Preferencje: przełącznik „Auto-import tła z profilu Steam”
- CLI: `--import-steam-profiles --equipped-only`

### Jak zbierać kupione tła
1. Steam → Edycja profilu → ustaw tło → Zapisz  
2. Wallora sama ściąga je z CDN przy starcie / pollu  
3. Zmień na kolejne tło i zapisz — dołączy do historii

## 0.2.4 — brak fałszywych crashy NVIDIA przy zmianie tapety

### Poprawione
- `animated_player`: przy SIGTERM/wyjściu zatrzymuje `Gtk.MediaFile` i robi `os._exit` zamiast `Py_Exit` — omija race GStreamer gstgl + sterownik NVIDIA (`_glFenceSync` SEGV)
- System (DrKonqi / „Usługa wysypała się”) nie zgłasza już awarii przy każdym przełączeniu animowanej tapety
- `animated.stop()`: po SIGTERM czeka chwilę, potem SIGKILL jeśli proces nie zejdzie

## 0.2.3 — pętla animowanej tapety

### Poprawione
- `Gtk.MediaFile.set_loop()` nie działa dla WebM/VP9 (zatrzymuje na ostatniej klatce) — ręczny restart `seek(0)+play()`
- `app.hold()` — player nie wychodzi po pierwszym odtworzeniu (okna typu DESKTOP nie trzymają refcount GTK)
- Backend **mpv-desktop** (`--loop-file=inf`) gdy `mpv` jest zainstalowane — najpewniejsza pętla na GNOME

## 0.2.2 — jakość Steam HD + prawdziwa tapeta na GNOME

### Poprawione
- Import Steam domyślnie **tylko HD** (≥ ~720p) — odrzuca podglądy Point Shop 300×168
- Preferencja CDN (czyste 1920×1080) + weryfikacja `ffprobe`
- Usuwanie starych podglądów z `~/.cache/wallora/steam-profiles/`
- Player animacji: okno typu **Desktop** przez XWayland (keep-below, skip-taskbar, click-through) zamiast zwykłego fullscreen „odtwarzacza”
- Skalowanie wideo: `COVER` (wypełnia ekran)

### CLI
- `--import-steam-profiles` (HD)
- `--import-steam-profiles --all-quality` (także miniatury)

## 0.2.1 — import teł profilu Steam

### Dodane
- Moduł `steam_import.py` — skan cache Chromium Steama + pobieranie z CDN
- Folder docelowy: `~/.cache/wallora/steam-profiles/`
- UI: przycisk **Import ze Steam (profil)** (sidebar + Preferencje)
- CLI: `./run --import-steam-profiles` (`--force` nadpisuje istniejące)

## 0.2.0 — animowane tapety (wallora-v2)

Nowa linia kodu w `~/Projekty/wallora-v2` — **nie zastępuje** `~/Projekty/wallora` (0.1.x).

### Dodane
- Obsługa plików wideo/animowanych: `.mp4`, `.webm`, `.mkv`, `.mov`, `.avi`, `.m4v`, `.ogv`, `.gif`
- Moduł `animated.py` — wybór backendu i sterowanie procesem
- Moduł `animated_player.py` — odłączony odtwarzacz GTK (przeżywa zamknięcie UI)
- Backendy: `gtk-player`, `mpvpaper`, `mpv-window`, `xwinwrap+mpv`
- Miniatury wideo (ffmpeg) + plakat (poster frame) jako statyczna tapeta DE
- Filtr „Animowane 🎬” w bibliotece
- Preferencje: wyciszenie, pętla, poster, backend, wideo w slideshow
- CLI: `--stop-animated`

### Bez zmian względem v1
- Korekcja obrazu, skalowanie, slideshow dla statycznych tapet
- Współdzielona konfiguracja `~/.config/wallora/`

## 0.1.0

- Pierwsza wersja (tylko obrazy statyczne) — `~/Projekty/wallora`
