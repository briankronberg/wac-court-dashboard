"""Persistent member-name cache for the dashboard (host_id -> full name).

The scheduler API only exposes a truncated host name ("Doe, J."); the full
name costs one directory lookup per member. Names rarely change, so they
are cached on disk and re-resolved in the background at most once per day.

Hard rules:
  * Only successful lookups are cached - a transient failure must never
    pin a truncated name on the board (it is retried next refresh).
  * The cache file is a convenience, never a source of truth: a corrupt or
    missing file just means starting cold.

Storage: cache/names.json (gitignored), shaped
{"hosts": {"<id>": {"name": "...", "ts": 1734...}}, "refreshed": "YYYY-MM-DD"}
Thread-safe: the HTTP server is multithreaded.
"""
from __future__ import annotations

import json
import os
import threading
import time


class NameCache:
    def __init__(self, path: str, log=print):
        self.path = path
        self.log = log
        self._lock = threading.Lock()
        self._hosts: dict = {}            # str(hid) -> {"name": str, "ts": float}
        self._refreshed: str | None = None  # date of the last full refresh pass
        self._dirty = False
        self._load()

    # ---- persistence ------------------------------------------------------

    def _load(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            hosts = data.get("hosts") or {}
            self._hosts = {str(k): v for k, v in hosts.items()
                           if isinstance(v, dict) and v.get("name")}
            self._refreshed = data.get("refreshed")
        except FileNotFoundError:
            pass
        except Exception as e:
            self.log(f"names cache: load failed ({e}) - starting cold")
            self._hosts = {}
            self._refreshed = None

    def save(self) -> None:
        with self._lock:
            if not self._dirty:
                return
            data = {"hosts": self._hosts, "refreshed": self._refreshed}
            tmp = self.path + ".tmp"
            try:
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False)
                os.replace(tmp, self.path)
                self._dirty = False
            except Exception as e:
                self.log(f"names cache: save failed ({e})")

    # ---- access -----------------------------------------------------------

    def get(self, hid) -> str | None:
        if hid is None:
            return None
        with self._lock:
            rec = self._hosts.get(str(hid))
            return rec.get("name") if rec else None

    def set(self, hid, name) -> None:
        if hid is None or not name:
            return
        with self._lock:
            self._hosts[str(hid)] = {"name": name, "ts": time.time()}
            self._dirty = True

    def items(self) -> dict:
        """str(hid) -> name for every cached entry (for the daily refresh)."""
        with self._lock:
            return {k: v.get("name", "") for k, v in self._hosts.items()}

    # ---- daily freshness ----------------------------------------------------

    def needs_daily_refresh(self) -> bool:
        today = time.strftime("%Y-%m-%d")
        with self._lock:
            return self._refreshed != today

    def mark_refreshed(self) -> None:
        with self._lock:
            self._refreshed = time.strftime("%Y-%m-%d")
            self._dirty = True