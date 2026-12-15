"""Slideshow engine for Wallora (uses GLib timeout)."""
from __future__ import annotations

import random
from typing import Callable, List, Optional

from gi.repository import GLib


SLIDESHOW_SOURCES = ("all", "favorites", "recent", "playlist")


def resolve_slideshow_source(slideshow: dict | None) -> str:
    """Source id. Old configs only stored the favorites/recent checkboxes."""
    data = slideshow or {}
    src = str(data.get("source") or "")
    if src in SLIDESHOW_SOURCES:
        return src
    if data.get("only_recent"):
        return "recent"
    if data.get("only_favorites"):
        return "favorites"
    return "all"


class Slideshow:
    def __init__(self, config):
        self.config = config
        self._timeout_id: Optional[int] = None
        self._callback: Optional[Callable[[str], None]] = None
        self._order: List[str] = []
        self._index: int = -1
        self._deck: List[str] = []
        self._history: List[str] = []
        self._hist_pos: int = -1

    @property
    def is_running(self) -> bool:
        return self._timeout_id is not None

    @property
    def has_session(self) -> bool:
        """True after start, including while paused."""
        return self._callback is not None and bool(self._order)

    def start(
        self,
        wallpapers: List[str],
        callback: Callable[[str], None],
        interval_seconds: Optional[int] = None,
    ):
        """Start or restart. Applies the first wallpaper immediately."""
        self.stop()
        walls = [p for p in wallpapers if p]
        if not walls:
            return

        self._order = list(walls)
        self._index = -1
        self._deck = []
        self._history = []
        self._hist_pos = -1
        self._callback = callback

        interval = self._clamp_interval(interval_seconds)
        self._timeout_id = GLib.timeout_add_seconds(interval, self._tick)
        self._advance(forward=True)

    def pause(self):
        """Stop the timer. The list and the current position stay."""
        if self._timeout_id is not None:
            GLib.source_remove(self._timeout_id)
            self._timeout_id = None

    def resume(self, interval_seconds: Optional[int] = None):
        if not self.has_session or self._timeout_id is not None:
            return
        interval = self._clamp_interval(interval_seconds)
        self._timeout_id = GLib.timeout_add_seconds(interval, self._tick)

    def stop(self):
        self.pause()
        self._callback = None
        self._order = []
        self._index = -1
        self._deck = []
        self._history = []
        self._hist_pos = -1

    def _clamp_interval(self, interval_seconds: Optional[int]) -> int:
        if interval_seconds is None:
            interval_seconds = self.config.get("slideshow.interval_seconds", 300)
        try:
            interval = int(interval_seconds)
        except (TypeError, ValueError):
            interval = 300
        return max(5, min(interval, 86400))

    def _tick(self) -> bool:
        """GLib callback. Return True to keep repeating."""
        self._advance(forward=True)
        return True

    def _is_random(self) -> bool:
        return bool(self.config.get("slideshow.random", True))

    def _advance(self, forward: bool):
        if not self._order or not self._callback:
            return
        path = self._step(forward)
        if not path:
            return
        try:
            self._callback(path)
        except Exception as e:
            print("Slideshow callback error:", e)

    def _step(self, forward: bool) -> Optional[str]:
        if self._is_random():
            return self._step_random(forward)
        return self._step_order(forward)

    def _step_order(self, forward: bool) -> Optional[str]:
        count = len(self._order)
        if count == 0:
            return None
        if self._index < 0:
            self._index = 0 if forward else count - 1
        elif forward:
            self._index = (self._index + 1) % count
        else:
            self._index = (self._index - 1) % count
        return self._order[self._index]

    def _step_random(self, forward: bool) -> Optional[str]:
        if not self._order:
            return None
        if not forward:
            if self._hist_pos > 0:
                self._hist_pos -= 1
                return self._history[self._hist_pos]
            return None
        if 0 <= self._hist_pos < len(self._history) - 1:
            self._hist_pos += 1
            return self._history[self._hist_pos]
        path = self._take_from_deck()
        if not path:
            return None
        self._history.append(path)
        self._hist_pos = len(self._history) - 1
        if len(self._history) > 500:
            drop = len(self._history) - 500
            self._history = self._history[drop:]
            self._hist_pos -= drop
        return path

    def _take_from_deck(self) -> Optional[str]:
        if not self._order:
            return None
        if not self._deck:
            self._refill_deck()
        if not self._deck:
            return None
        return self._deck.pop(0)

    def _refill_deck(self):
        deck = list(self._order)
        random.shuffle(deck)
        last = None
        if 0 <= self._hist_pos < len(self._history):
            last = self._history[self._hist_pos]
        avoid = bool(self.config.get("slideshow.avoid_recent", True))
        if avoid and last and len(deck) > 1 and deck[0] == last:
            deck.append(deck.pop(0))
        self._deck = deck

    def current_path(self) -> Optional[str]:
        if self._is_random():
            if 0 <= self._hist_pos < len(self._history):
                return self._history[self._hist_pos]
            return None
        if 0 <= self._index < len(self._order):
            return self._order[self._index]
        return None

    def progress(self) -> tuple[int, int]:
        """1-based position and playlist length."""
        length = len(self._order)
        if length == 0:
            return 0, 0
        if self._is_random():
            shown = length - len(self._deck)
            if shown < 1 and self._history:
                shown = 1
            return min(max(shown, 0), length), length
        index = self._index if 0 <= self._index < length else 0
        return index + 1, length

    def note_mode_changed(self):
        """Keep the wallpaper on screen when order/random flips.

        The config flag is already the new mode, so the previous position
        is read from the list index (we were in order) or from history
        (we were on random).
        """
        if self._is_random():
            current = self._order[self._index] if 0 <= self._index < len(self._order) else None
        elif 0 <= self._hist_pos < len(self._history):
            current = self._history[self._hist_pos]
        else:
            current = None
        self._deck = []
        self._history = []
        self._hist_pos = -1
        if current and current in self._order:
            self._index = self._order.index(current)
            if self._is_random():
                self._history = [current]
                self._hist_pos = 0
        elif self._order and not self._is_random():
            self._index = -1

    def clear_deck(self):
        """Next random pick builds a fresh shuffle."""
        self._deck = []

    def replace_order(self, wallpapers: List[str]):
        """Swap the list without restarting the timer or skipping ahead."""
        current = self.current_path()
        self._order = [p for p in wallpapers if p]
        self._deck = []
        if current and current in self._order:
            self._index = self._order.index(current)
            self._history = [current]
            self._hist_pos = 0
        else:
            self._index = -1
            self._history = []
            self._hist_pos = -1

    def get_current_playlist(self) -> List[str]:
        return list(self._order)

    def update_interval(self, seconds: int):
        if self._timeout_id is None:
            return
        self.pause()
        self.resume(seconds)

    def advance_next(self):
        """Manually go to the next wallpaper (used by UI Next button)."""
        if not self._order or not self._callback:
            return
        self._advance(forward=True)

    def advance_prev(self):
        """Manually go to the previous wallpaper."""
        if not self._order or not self._callback:
            return
        self._advance(forward=False)

    def get_current_index(self) -> int:
        pos, _length = self.progress()
        return max(0, pos - 1)

    def get_playlist_length(self) -> int:
        return len(self._order)
