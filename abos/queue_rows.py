"""Read-only job rows for the leaderboard, from an external queue SQLite file.

Off unless ABOS_QUEUE_DB names the file. The path comes from the environment only,
never from a request. Only the five leaderboard columns are read.
"""
import os
import sqlite3
from contextlib import closing
from pathlib import Path

COLUMNS = ("agent", "status", "error", "started_at", "finished_at")


def _quote(name):
    return '"%s"' % name.replace('"', '""')


def read_rows(path):
    """Return row dicts from the one table that has all of COLUMNS. Raises ValueError."""
    uri = Path(os.path.abspath(path)).as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as con:
            tables = [r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            found = [t for t in tables if set(COLUMNS) <= {
                r[1] for r in con.execute("PRAGMA table_info(%s)" % _quote(t))}]
            if len(found) != 1:
                raise ValueError("expected one table with columns %s, found %d"
                                 % (", ".join(COLUMNS), len(found)))
            cursor = con.execute("SELECT %s FROM %s" % (", ".join(COLUMNS), _quote(found[0])))
            return [dict(zip(COLUMNS, row)) for row in cursor]
    except sqlite3.Error as error:
        raise ValueError("cannot read the queue database (%s)" % type(error).__name__)
