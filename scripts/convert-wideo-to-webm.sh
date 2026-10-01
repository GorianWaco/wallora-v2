#!/usr/bin/env bash
# MP4/MOV → VP9 WebM pod Wallorę (ten format już się animuje na GNOME).
set -euo pipefail
SRC="${1:-$HOME/Wideo}"
DST="${2:-$HOME/Wideo/webm-wallora}"
mkdir -p "$DST"
LOG="$DST/convert.log"

convert_one() {
  local in="$1"
  local base
  base="$(basename "$in")"
  local out="$DST/${base%.*}.webm"
  if [[ -f "$out" && -s "$out" ]]; then
    echo "skip $base"
    return 0
  fi
  echo ">> $base"
  ffmpeg -y -hide_banner -loglevel error -stats \
    -i "$in" -an \
    -c:v libvpx-vp9 -crf 34 -b:v 0 \
    -deadline good -cpu-used 6 -row-mt 1 -threads 8 \
    -vf "scale=3440:1440:force_original_aspect_ratio=increase,crop=3440:1440,format=yuv420p" \
    "$out"
}

export -f convert_one
export DST

{
  echo "=== $(date -Iseconds) start $SRC → $DST ==="
  mapfile -t files < <(find "$SRC" -maxdepth 1 -type f \( -iname '*.mp4' -o -iname '*.mov' -o -iname '*.mkv' \) | sort)
  echo "plików: ${#files[@]}"
  if command -v parallel >/dev/null 2>&1; then
    printf '%s\n' "${files[@]}" | parallel -j 3 convert_one
  else
    n=0
    for f in "${files[@]}"; do
      convert_one "$f" &
      n=$((n + 1))
      if (( n >= 3 )); then
        wait -n || true
        n=$((n - 1))
      fi
    done
    wait
  fi
  echo "=== $(date -Iseconds) done ==="
  ls -lh "$DST"/*.webm 2>/dev/null | wc -l
} 2>&1 | tee -a "$LOG"
