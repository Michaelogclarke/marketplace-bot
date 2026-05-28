from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from scraper import RawListing
    from analyzer import Analysis


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS listings (
    id              TEXT PRIMARY KEY,
    url             TEXT NOT NULL,
    title           TEXT NOT NULL,
    price           INTEGER,
    location        TEXT,
    image_url       TEXT,
    description     TEXT,
    search_keyword  TEXT,
    first_seen      TEXT NOT NULL,
    analyzed        INTEGER NOT NULL DEFAULT 0,
    alerted         INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS analyses (
    listing_id      TEXT PRIMARY KEY REFERENCES listings(id),
    analyzed_at     TEXT NOT NULL,
    resale_value    INTEGER,
    profit_margin   REAL,
    confidence      TEXT,
    where_to_sell   TEXT,
    reasoning       TEXT,
    worth_flipping  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS run_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at      TEXT NOT NULL,
    ended_at        TEXT,
    search_keyword  TEXT,
    listings_found  INTEGER DEFAULT 0,
    new_listings    INTEGER DEFAULT 0,
    alerts_sent     INTEGER DEFAULT 0,
    error_message   TEXT
);
"""


class Database:
    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def is_seen(self, listing_id: str) -> bool:
        cur = self._conn.execute("SELECT 1 FROM listings WHERE id = ?", (listing_id,))
        return cur.fetchone() is not None

    def get_unseen_ids(self, ids: list[str]) -> list[str]:
        if not ids:
            return []
        placeholders = ",".join("?" * len(ids))
        cur = self._conn.execute(
            f"SELECT id FROM listings WHERE id IN ({placeholders})", ids
        )
        seen = {row["id"] for row in cur.fetchall()}
        return [i for i in ids if i not in seen]

    def mark_seen(self, listing: "RawListing") -> None:
        self._conn.execute(
            """
            INSERT OR IGNORE INTO listings
                (id, url, title, price, location, image_url, description, search_keyword, first_seen)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                listing.id,
                listing.url,
                listing.title,
                listing.price_cents,
                listing.location,
                listing.image_url,
                listing.description,
                listing.search_keyword,
                _now_iso(),
            ),
        )
        self._conn.commit()

    def save_analysis(self, listing_id: str, analysis: "Analysis") -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO analyses
                (listing_id, analyzed_at, resale_value, profit_margin, confidence,
                 where_to_sell, reasoning, worth_flipping)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                listing_id,
                _now_iso(),
                analysis.resale_value_cents,
                analysis.profit_margin,
                analysis.confidence,
                json.dumps(analysis.where_to_sell),
                analysis.reasoning,
                int(analysis.worth_flipping),
            ),
        )
        self._conn.execute(
            "UPDATE listings SET analyzed = 1 WHERE id = ?", (listing_id,)
        )
        self._conn.commit()

    def mark_alerted(self, listing_id: str) -> None:
        self._conn.execute(
            "UPDATE listings SET alerted = 1 WHERE id = ?", (listing_id,)
        )
        self._conn.commit()

    def start_run(self, keyword: str) -> int:
        cur = self._conn.execute(
            "INSERT INTO run_log (started_at, search_keyword) VALUES (?, ?)",
            (_now_iso(), keyword),
        )
        self._conn.commit()
        return cur.lastrowid  # type: ignore[return-value]

    def end_run(
        self,
        run_id: int,
        found: int,
        new: int,
        alerts: int,
        error: Optional[str],
    ) -> None:
        self._conn.execute(
            """
            UPDATE run_log
            SET ended_at = ?, listings_found = ?, new_listings = ?,
                alerts_sent = ?, error_message = ?
            WHERE id = ?
            """,
            (_now_iso(), found, new, alerts, error, run_id),
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()
