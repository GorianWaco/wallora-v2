"""Ordered wallpaper playlist and the named library. Pure data, no GTK."""
from __future__ import annotations

MAX_NAME = 80


def normalize(items) -> list[str]:
    """Drop blanks and duplicates. Keep the first occurrence."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in items or []:
        path = str(raw).strip()
        if not path or path in seen:
            continue
        seen.add(path)
        out.append(path)
    return out


def add_path(items, path: str) -> list[str]:
    paths = normalize(items)
    path = str(path).strip()
    if path and path not in paths:
        paths.append(path)
    return paths


def remove_path(items, path: str) -> list[str]:
    path = str(path).strip()
    return [p for p in normalize(items) if p != path]


def move_path(items, path: str, delta: int) -> list[str]:
    paths = normalize(items)
    path = str(path).strip()
    if path not in paths or not delta:
        return paths
    index = paths.index(path)
    target = index + int(delta)
    if target < 0 or target >= len(paths):
        return paths
    paths[index], paths[target] = paths[target], paths[index]
    return paths


def contains(items, path: str) -> bool:
    return str(path).strip() in normalize(items)


def normalize_name(name: str) -> str:
    """One line, collapsed spaces, capped length. Empty means no name."""
    text = " ".join(str(name or "").split())
    return text[:MAX_NAME].strip()


def normalize_store(raw) -> list[dict]:
    """Saved playlists as {name, items}, first name wins, order kept."""
    if isinstance(raw, dict):
        entries = [{"name": key, "items": value} for key, value in raw.items()]
    elif isinstance(raw, list):
        entries = raw
    else:
        entries = []
    out: list[dict] = []
    seen: set[str] = set()
    for entry in entries:
        if isinstance(entry, dict):
            name = normalize_name(entry.get("name", ""))
            items = entry.get("items", [])
        else:
            continue
        if not name or name in seen:
            continue
        seen.add(name)
        out.append({"name": name, "items": normalize(items)})
    return out


def named_names(store) -> list[str]:
    return [entry["name"] for entry in normalize_store(store)]


def named_items(store, name: str) -> list[str] | None:
    name = normalize_name(name)
    if not name:
        return None
    for entry in normalize_store(store):
        if entry["name"] == name:
            return list(entry["items"])
    return None


def named_upsert(store, name: str, items) -> list[dict]:
    """Insert or replace one playlist. An empty name leaves the store as it was."""
    name = normalize_name(name)
    paths = normalize(items)
    out = normalize_store(store)
    if not name:
        return out
    for entry in out:
        if entry["name"] == name:
            entry["items"] = paths
            return out
    out.append({"name": name, "items": paths})
    return out


def named_rename(store, old: str, new: str) -> tuple[list[dict], str]:
    """Return the store and a status: ok, same, empty, exists, missing."""
    old_n = normalize_name(old)
    new_n = normalize_name(new)
    out = normalize_store(store)
    if not new_n:
        return out, "empty"
    if not old_n or not any(entry["name"] == old_n for entry in out):
        return out, "missing"
    if old_n == new_n:
        return out, "same"
    if any(entry["name"] == new_n for entry in out):
        return out, "exists"
    for entry in out:
        if entry["name"] == old_n:
            entry["name"] = new_n
            break
    return out, "ok"


def named_delete(store, name: str) -> list[dict]:
    name = normalize_name(name)
    return [entry for entry in normalize_store(store) if entry["name"] != name]


def named_dirty(store, name: str, items) -> bool:
    """True when the open list is not exactly the saved playlist of that name."""
    current = normalize(items)
    name = normalize_name(name)
    if not name:
        return bool(current)
    saved = named_items(store, name)
    if saved is None:
        return True
    return saved != current
