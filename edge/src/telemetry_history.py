"""Persistent, read-only-to-the-UI Solar Fortress telemetry history.

The running dashboard sampler is the *only writer*. The controller never imports
this module. In particular, history faults must not affect electrical control.

Python standard library only. SQLite file is outside versioned application code:
    /data/solar-fortress/history/telemetry.sqlite3
"""

import math
from contextlib import closing
import os
import sqlite3
import time
from pathlib import Path


HISTORY_DB_PATH = "/data/solar-fortress/history/telemetry.sqlite3"
DEFAULT_SAMPLE_SECONDS = 5.0
DEFAULT_RETENTION_DAYS = 30


def _finite(value):
    """Return a float only for a real, finite numeric sensor reading."""
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS telemetry (
        timestamp_ms INTEGER PRIMARY KEY,
        soc REAL,
        solar_w REAL,
        load_w REAL,
        grid_w REAL,
        battery_w REAL,
        battery_current_a REAL,
        operating_mode TEXT NOT NULL,
        mppt_complete INTEGER NOT NULL
    )""")
    db.execute("PRAGMA user_version=1")


class TelemetryRecorder:
    """Single-threaded sampler with one transaction per ~minute, not per sample."""

    def __init__(self, db_path=HISTORY_DB_PATH, sample_seconds=DEFAULT_SAMPLE_SECONDS,
                 batch_size=12, retention_days=DEFAULT_RETENTION_DAYS):
        if sample_seconds <= 0 or batch_size < 1 or retention_days < 1:
            raise ValueError("Invalid history sampling configuration")
        self.db_path = str(db_path)
        self.sample_seconds = float(sample_seconds)
        self.batch_size = int(batch_size)
        self.retention_days = int(retention_days)
        self.pending = []
        self.last_sample_mono = None
        self.last_cleanup_day = None
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.db_path, timeout=3)
        self.db.execute("PRAGMA busy_timeout=3000")
        # Default DELETE/FULL journal mode favours predictable crash recovery
        # and simple offline backups; ~1 write transaction/minute.
        self.db.execute("PRAGMA synchronous=FULL")
        with self.db:
            _schema(self.db)

    def record(self, snapshot, now_mono=None, now_ms=None):
        """Record one 5s observation from an already-acquired dashboard snapshot.

        Invalid/stale Victron snapshots are skipped, never converted to zero.
        Missing solar data is stored as NULL with mppt_complete=0.
        Returns True only when a valid observation was accepted.
        """
        if now_mono is None:
            now_mono = time.monotonic()
        if now_ms is None:
            now_ms = time.time_ns() // 1_000_000
        if self.last_sample_mono is not None and now_mono - self.last_sample_mono < self.sample_seconds:
            return False
        if not isinstance(snapshot, dict) or snapshot.get("victron_connected") is not True or snapshot.get("error"):
            return False
        soc = _finite(snapshot.get("soc"))
        bp = _finite(snapshot.get("battery_power"))
        if soc is None or not 0 <= soc <= 100 or bp is None:
            return False
        if not isinstance(now_ms, int) or now_ms < 0:
            return False
        chargers = snapshot.get("solar_chargers")
        complete = bool(isinstance(chargers, list) and len(chargers) == 4
                        and all(isinstance(c, dict) and _finite(c.get("power")) is not None
                                for c in chargers))
        solar = _finite(snapshot.get("solar_power")) if complete else None
        mode = str(snapshot.get("mode") or "UNKNOWN")[:40]
        row = (now_ms, soc, solar, _finite(snapshot.get("ac_output_power")),
               _finite(snapshot.get("ac_input_power")), bp,
               _finite(snapshot.get("battery_current")), mode, int(complete))
        self.pending.append(row)
        self.last_sample_mono = now_mono
        if len(self.pending) >= self.batch_size:
            self.flush(now_ms=now_ms)
        return True

    def flush(self, now_ms=None):
        if now_ms is None:
            now_ms = time.time_ns() // 1_000_000
        day = now_ms // 86_400_000
        if not self.pending and self.last_cleanup_day == day:
            return
        with self.db:
            if self.pending:
                self.db.executemany("""INSERT OR REPLACE INTO telemetry
                  (timestamp_ms,soc,solar_w,load_w,grid_w,battery_w,
                   battery_current_a,operating_mode,mppt_complete)
                  VALUES (?,?,?,?,?,?,?,?,?)""", self.pending)
            if self.last_cleanup_day != day:
                cutoff = now_ms - self.retention_days * 86_400_000
                self.db.execute("DELETE FROM telemetry WHERE timestamp_ms < ?", (cutoff,))
        self.pending.clear()  # Only after successful transaction commit.
        self.last_cleanup_day = day

    def close(self):
        self.flush()
        self.db.close()


def read_recent(db_path=HISTORY_DB_PATH, hours=24, bucket_seconds=15,
                now_ms=None):
    """Read a bounded and downsampled time series for graph rendering."""
    hours = int(hours)
    bucket_seconds = int(bucket_seconds)
    if hours < 1 or hours > 24 or bucket_seconds < 5 or bucket_seconds > 3600:
        raise ValueError("History request outside supported bounds")
    if now_ms is None:
        now_ms = time.time_ns() // 1_000_000
    cutoff = now_ms - hours * 3_600_000
    bucket_ms = bucket_seconds * 1000
    # Read-only SQLite connection, separate from the background writer.
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=3)) as db:
        rows = db.execute("""SELECT
            (timestamp_ms / ?) * ? AS bucket,
            AVG(solar_w), AVG(soc), AVG(load_w), AVG(grid_w), AVG(battery_w)
          FROM telemetry
          WHERE timestamp_ms >= ? AND timestamp_ms <= ?
          GROUP BY bucket ORDER BY bucket""",
          (bucket_ms, bucket_ms, cutoff, now_ms)).fetchall()
    samples = [{"t": int(t), "solar": s, "soc": soc, "load": load,
                "grid": grid, "battery": bp} for t, s, soc, load, grid, bp in rows]
    return {"samples": samples, "hours": hours, "bucket_seconds": bucket_seconds,
            "retention_days": DEFAULT_RETENTION_DAYS, "source": "pi-sqlite",
            "server_time_ms": now_ms}
