"""SQLite key/value cache with expiry. Safe to use from plugin calls and the service."""
import json
import os
import sqlite3
import threading
import time

from .common import PROFILE

_DB = os.path.join(PROFILE, "cache.db")
_lock = threading.Lock()


def _conn():
    c = sqlite3.connect(_DB, timeout=10)
    c.execute("CREATE TABLE IF NOT EXISTS cache (k TEXT PRIMARY KEY, exp INTEGER, v TEXT)")
    return c


def get(key):
    with _lock, _conn() as c:
        row = c.execute("SELECT exp, v FROM cache WHERE k=?", (key,)).fetchone()
    if not row or row[0] < time.time():
        return None
    return json.loads(row[1])


def put(key, value, ttl):
    with _lock, _conn() as c:
        c.execute("REPLACE INTO cache (k, exp, v) VALUES (?,?,?)",
                  (key, int(time.time() + ttl), json.dumps(value)))


def delete_prefix(prefix):
    with _lock, _conn() as c:
        c.execute("DELETE FROM cache WHERE k LIKE ?", (prefix + "%",))


def clear():
    with _lock, _conn() as c:
        c.execute("DELETE FROM cache")
        c.execute("VACUUM")


def prune():
    with _lock, _conn() as c:
        c.execute("DELETE FROM cache WHERE exp < ?", (int(time.time()),))


def cached(key, ttl, fn):
    v = get(key)
    if v is None:
        v = fn()
        if v is not None:
            put(key, v, ttl)
    return v
