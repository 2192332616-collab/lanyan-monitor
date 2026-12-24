# -*- coding: utf-8 -*-
"""
游泳实时监测系统 —— 数据持久化（SQLite）
=========================================
仅使用 Python 标准库 sqlite3，无需额外安装。
表结构：
    snapshots(ts, athlete_id, hr, pace_100, stroke, speed, distance, status)
    laps(ts, athlete_id, lap_index, split_s, pace_100, stroke, swolf)
    alerts(ts, athlete_id, level, atype, message)
"""

from __future__ import annotations

import os
import sqlite3
import threading
from typing import List

import config as C


class Storage:
    def __init__(self, path: str = None):
        self.path = path or C.DB_PATH
        parent = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(parent, exist_ok=True)
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self._init_schema()

    # ------------------------------------------------------------------
    def _init_schema(self) -> None:
        with self._lock:
            cur = self.conn.cursor()
            cur.execute("""
                CREATE TABLE IF NOT EXISTS snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts        TEXT NOT NULL,
                    seq       INTEGER,
                    athlete_id TEXT NOT NULL,
                    hr        INTEGER,
                    pace_100  REAL,
                    stroke    TEXT,
                    speed     REAL,
                    distance  INTEGER,
                    status    TEXT
                )
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS idx_snap_athlete ON snapshots(athlete_id, id)")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS laps (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts        TEXT NOT NULL,
                    athlete_id TEXT NOT NULL,
                    lap_index INTEGER,
                    split_s   REAL,
                    pace_100  REAL,
                    stroke    TEXT,
                    swolf     REAL
                )
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS idx_lap_athlete ON laps(athlete_id, id)")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts        TEXT NOT NULL,
                    athlete_id TEXT,
                    level     TEXT,
                    atype     TEXT,
                    message   TEXT
                )
            """)
            self.conn.commit()

    # ------------------------------------------------------------------
    def save_frame(self, frame: dict) -> None:
        """保存一帧快照（由引擎按 SNAPSHOT_INTERVAL_S 调用）。"""
        ts = frame.get("ts", "")
        seq = frame.get("seq", 0)
        rows = [
            (ts, seq, a["id"], a["hr"], a["pace_100"], a["stroke"],
             a["speed"], a["distance"], a["status"])
            for a in frame.get("athletes", [])
        ]
        with self._lock:
            try:
                self.conn.executemany(
                    "INSERT INTO snapshots (ts, seq, athlete_id, hr, pace_100, stroke, speed, distance, status)"
                    " VALUES (?,?,?,?,?,?,?,?,?)", rows)
                self.conn.commit()
            except sqlite3.Error:
                self.conn.rollback()

    def save_laps(self, athlete_id: str, laps: List[dict]) -> None:
        if not laps:
            return
        rows = [
            (l.get("ts", ""), athlete_id, l["index"], l["split"],
             l["pace_100"], l["stroke"], l["swolf"])
            for l in laps
        ]
        with self._lock:
            try:
                self.conn.executemany(
                    "INSERT INTO laps (ts, athlete_id, lap_index, split_s, pace_100, stroke, swolf)"
                    " VALUES (?,?,?,?,?,?,?)", rows)
                self.conn.commit()
            except sqlite3.Error:
                self.conn.rollback()

    # ------------------------------------------------------------------
    def history(self, athlete_id: str, limit: int = 300) -> List[dict]:
        with self._lock:
            cur = self.conn.execute(
                "SELECT ts, hr, pace_100, stroke, speed, distance, status FROM snapshots"
                " WHERE athlete_id = ? ORDER BY id DESC LIMIT ?", (athlete_id, limit))
            rows = cur.fetchall()
        rows.reverse()
        return [
            {"ts": r[0], "hr": r[1], "pace_100": r[2], "stroke": r[3],
             "speed": r[4], "distance": r[5], "status": r[6]}
            for r in rows
        ]

    def top_laps(self, athlete_id: str, limit: int = 20) -> List[dict]:
        with self._lock:
            cur = self.conn.execute(
                "SELECT ts, lap_index, split_s, pace_100, stroke, swolf FROM laps"
                " WHERE athlete_id = ? ORDER BY id DESC LIMIT ?", (athlete_id, limit))
            return [
                {"ts": r[0], "index": r[1], "split": r[2], "pace_100": r[3],
                 "stroke": r[4], "swolf": r[5]}
                for r in cur.fetchall()
            ]

    def all_snapshots(self, limit: int = 5000) -> List[tuple]:
        with self._lock:
            cur = self.conn.execute(
                "SELECT ts, athlete_id, hr, pace_100, stroke, speed, distance, status"
                " FROM snapshots ORDER BY id DESC LIMIT ?", (limit,))
            return cur.fetchall()

    def prune(self, keep: int = C.DATA_RETENTION_ROWS) -> None:
        with self._lock:
            try:
                self.conn.execute(
                    "DELETE FROM snapshots WHERE id <= (SELECT MAX(id) FROM snapshots) - ?", (keep,))
                self.conn.commit()
            except sqlite3.Error:
                self.conn.rollback()

    def close(self) -> None:
        with self._lock:
            self.conn.close()
