"""SQLite database operations for Market Lens."""

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Generator
from uuid import uuid4

from analysis.pattern_models import PatternMatch
from utils.logger import get_logger

logger = get_logger(__name__)

_APP_DIR = Path.home() / ".market-lens"
_DB_PATH = _APP_DIR / "market_lens.db"


def db_path() -> Path:
    """Return the path to the SQLite database file."""
    return _DB_PATH


@contextmanager
def _get_conn() -> Generator[sqlite3.Connection, None, None]:
    """Yield a database connection with row factory set."""
    conn = sqlite3.connect(_DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    """Create database directory and all tables if they do not exist."""
    _APP_DIR.mkdir(parents=True, exist_ok=True)
    with _get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS watchlists (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                name       TEXT    NOT NULL UNIQUE,
                created_at TEXT    NOT NULL,
                updated_at TEXT    NOT NULL
            );

            CREATE TABLE IF NOT EXISTS stocks (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                watchlist_id INTEGER NOT NULL REFERENCES watchlists(id) ON DELETE CASCADE,
                symbol       TEXT    NOT NULL,
                exchange     TEXT    NOT NULL DEFAULT 'NSE',
                added_at     TEXT    NOT NULL
            );

            CREATE TABLE IF NOT EXISTS analysis_results (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                stock_id      INTEGER NOT NULL REFERENCES stocks(id) ON DELETE CASCADE,
                analysis_type TEXT    NOT NULL,
                result_json   TEXT    NOT NULL DEFAULT '{}',
                status        TEXT    NOT NULL DEFAULT 'pending',
                created_at    TEXT    NOT NULL
            );

            CREATE TABLE IF NOT EXISTS latest_analysis_snapshot (
                id            INTEGER PRIMARY KEY CHECK (id = 1),
                results_json  TEXT    NOT NULL DEFAULT '{}',
                metadata_json TEXT    NOT NULL DEFAULT '{}',
                created_at    TEXT    NOT NULL
            );

            CREATE TABLE IF NOT EXISTS alerts (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                stock_id      INTEGER NOT NULL REFERENCES stocks(id) ON DELETE CASCADE,
                analysis_type TEXT    NOT NULL,
                message       TEXT    NOT NULL,
                is_read       INTEGER NOT NULL DEFAULT 0,
                created_at    TEXT    NOT NULL
            );

            CREATE TABLE IF NOT EXISTS stock_notes (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                stock_id   INTEGER NOT NULL REFERENCES stocks(id) ON DELETE CASCADE,
                note_text  TEXT    NOT NULL,
                created_at TEXT    NOT NULL,
                updated_at TEXT    NOT NULL
            );

            CREATE TABLE IF NOT EXISTS pattern_scans (
                id             TEXT PRIMARY KEY,
                settings_json  TEXT NOT NULL DEFAULT '{}',
                universe_label TEXT NOT NULL DEFAULT '',
                source_name    TEXT NOT NULL DEFAULT '',
                results_json   TEXT NOT NULL DEFAULT '[]',
                created_at     TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS gap_scans (
                id             TEXT PRIMARY KEY,
                settings_json  TEXT NOT NULL DEFAULT '{}',
                universe_label TEXT NOT NULL DEFAULT '',
                source_name    TEXT NOT NULL DEFAULT '',
                results_json   TEXT NOT NULL DEFAULT '[]',
                created_at     TEXT NOT NULL
            );

            -- Trade journal: one row per bought option. DELIBERATELY no
            -- foreign key to stocks or watchlists: deleting a watchlist
            -- cascades through stocks, and a trade that was taken must
            -- outlive the list it was found on. The plan columns are a COPY
            -- taken when the trade was saved, never a reference.
            -- CREATE TABLE IF NOT EXISTS is the whole upgrade path: an
            -- existing database gains this table and loses nothing.
            CREATE TABLE IF NOT EXISTS journal_trades (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                save_token      TEXT UNIQUE,
                created_at      TEXT    NOT NULL,
                updated_at      TEXT    NOT NULL,
                is_practice     INTEGER NOT NULL DEFAULT 0,
                source          TEXT    NOT NULL DEFAULT 'manual',
                symbol          TEXT    NOT NULL,
                option_type     TEXT    NOT NULL,
                strike          REAL    NOT NULL,
                expiry          TEXT    NOT NULL,
                lot_size        INTEGER NOT NULL,
                entry_date      TEXT    NOT NULL,
                price_paid      REAL    NOT NULL,
                lots            INTEGER NOT NULL,
                note            TEXT    NOT NULL DEFAULT '',
                plan_side       TEXT    NOT NULL DEFAULT '',
                zone_type       TEXT    NOT NULL DEFAULT '',
                odd_score       REAL,
                timeframe       TEXT    NOT NULL DEFAULT '',
                stock_entry     REAL,
                stock_stop_loss REAL,
                stock_target1   REAL,
                stock_target2   REAL,
                premium_shown   REAL,
                premium_source  TEXT    NOT NULL DEFAULT '',
                suggested_lots  INTEGER,
                risk_pct        REAL,
                loss_limit      REAL,
                over_limit      INTEGER NOT NULL DEFAULT 0,
                exit_date       TEXT,
                exit_price      REAL,
                exit_reason     TEXT,
                charges         REAL
            );
            """
        )
    logger.info("Database initialised at %s", _DB_PATH)


# ---------------------------------------------------------------------------
# Watchlist CRUD
# ---------------------------------------------------------------------------

def create_watchlist(name: str) -> int:
    now = _now()
    with _get_conn() as conn:
        cursor = conn.execute(
            "INSERT INTO watchlists (name, created_at, updated_at) VALUES (?, ?, ?)",
            (name, now, now),
        )
        return cursor.lastrowid  # type: ignore[return-value]


def get_all_watchlists() -> list[dict[str, Any]]:
    with _get_conn() as conn:
        rows = conn.execute("SELECT * FROM watchlists ORDER BY created_at").fetchall()
        return [dict(r) for r in rows]


def delete_watchlist(watchlist_id: int) -> None:
    with _get_conn() as conn:
        conn.execute("DELETE FROM watchlists WHERE id = ?", (watchlist_id,))


def touch_watchlist(watchlist_id: int) -> None:
    with _get_conn() as conn:
        conn.execute(
            "UPDATE watchlists SET updated_at = ? WHERE id = ?", (_now(), watchlist_id)
        )


# ---------------------------------------------------------------------------
# Stock CRUD
# ---------------------------------------------------------------------------

def add_stock(watchlist_id: int, symbol: str, exchange: str) -> int:
    with _get_conn() as conn:
        cursor = conn.execute(
            "INSERT INTO stocks (watchlist_id, symbol, exchange, added_at) VALUES (?, ?, ?, ?)",
            (watchlist_id, symbol.upper(), exchange.upper(), _now()),
        )
        return cursor.lastrowid  # type: ignore[return-value]


def get_stocks(watchlist_id: int) -> list[dict[str, Any]]:
    with _get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM stocks WHERE watchlist_id = ? ORDER BY added_at",
            (watchlist_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def remove_stock(stock_id: int) -> None:
    with _get_conn() as conn:
        conn.execute("DELETE FROM stocks WHERE id = ?", (stock_id,))


def count_stocks(watchlist_id: int) -> int:
    with _get_conn() as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM stocks WHERE watchlist_id = ?", (watchlist_id,)
        ).fetchone()
        return row[0]


# ---------------------------------------------------------------------------
# Analysis Results CRUD (history preserved)
# ---------------------------------------------------------------------------

def save_analysis_result(
    stock_id: int,
    analysis_type: str,
    result: dict[str, Any],
    status: str = "completed",
) -> int:
    """Append a new analysis result row (history is preserved, not overwritten).

    Keeps the last 20 results per stock+analysis_type to bound DB growth.
    """
    with _get_conn() as conn:
        cursor = conn.execute(
            """INSERT INTO analysis_results
               (stock_id, analysis_type, result_json, status, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            (stock_id, analysis_type, json.dumps(result), status, _now()),
        )
        row_id = cursor.lastrowid
        # Prune oldest beyond 20 rows per stock+type
        conn.execute(
            """DELETE FROM analysis_results WHERE id NOT IN (
               SELECT id FROM analysis_results
               WHERE stock_id = ? AND analysis_type = ?
               ORDER BY created_at DESC LIMIT 20
            ) AND stock_id = ? AND analysis_type = ?""",
            (stock_id, analysis_type, stock_id, analysis_type),
        )
        return row_id  # type: ignore[return-value]


def get_analysis_result(
    stock_id: int, analysis_type: str
) -> dict[str, Any] | None:
    """Retrieve the most recent analysis result for a stock."""
    with _get_conn() as conn:
        row = conn.execute(
            """SELECT * FROM analysis_results
               WHERE stock_id = ? AND analysis_type = ?
               ORDER BY created_at DESC LIMIT 1""",
            (stock_id, analysis_type),
        ).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["result_json"] = json.loads(data["result_json"])
        return data


def save_latest_analysis_snapshot(
    results: dict[str, dict[str, Any]],
    metadata: dict[str, Any] | None = None,
) -> None:
    """Replace the local snapshot of the latest completed watchlist scan.

    Predefined universes such as F&O have no rows in the ``stocks`` table, so
    their per-stock analysis cannot be restored from ``analysis_results``.
    This one-row snapshot preserves the complete last scan across a normal
    URL navigation that starts a fresh Streamlit session.
    """
    with _get_conn() as conn:
        conn.execute(
            """INSERT INTO latest_analysis_snapshot
               (id, results_json, metadata_json, created_at)
               VALUES (1, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET
                 results_json = excluded.results_json,
                 metadata_json = excluded.metadata_json,
                 created_at = excluded.created_at""",
            (
                json.dumps(results, default=str),
                json.dumps(metadata or {}, default=str),
                _now(),
            ),
        )


def load_latest_analysis_snapshot() -> dict[str, Any] | None:
    """Return the most recent completed scan snapshot, if one exists."""
    with _get_conn() as conn:
        row = conn.execute(
            "SELECT results_json, metadata_json, created_at "
            "FROM latest_analysis_snapshot WHERE id = 1"
        ).fetchone()
    if row is None:
        return None
    try:
        results = json.loads(row["results_json"] or "{}")
        metadata = json.loads(row["metadata_json"] or "{}")
    except (TypeError, json.JSONDecodeError) as exc:
        logger.warning("Could not load latest analysis snapshot: %s", exc)
        return None
    if not isinstance(results, dict):
        return None
    return {
        "results": results,
        "metadata": metadata if isinstance(metadata, dict) else {},
        "created_at": row["created_at"],
    }


def get_analysis_history(
    stock_id: int, analysis_type: str, limit: int = 7
) -> list[dict[str, Any]]:
    """Return the last *limit* analysis results for a stock, newest first.

    Args:
        stock_id: Database ID of the stock.
        analysis_type: Analysis type to filter by.
        limit: Maximum number of rows to return.

    Returns:
        List of dicts with id, status, strength, created_at, summary fields
        extracted from result_json for easy timeline display.
    """
    with _get_conn() as conn:
        rows = conn.execute(
            """SELECT id, status, result_json, created_at FROM analysis_results
               WHERE stock_id = ? AND analysis_type = ?
               ORDER BY created_at DESC LIMIT ?""",
            (stock_id, analysis_type, limit),
        ).fetchall()

    history = []
    for row in rows:
        result = json.loads(row["result_json"])
        history.append({
            "id": row["id"],
            "status": row["status"],
            "strength": result.get("strength", "—"),
            "summary": result.get("summary", ""),
            "created_at": row["created_at"],
        })
    return history


def compare_analysis_results(
    stock_id: int, analysis_type: str
) -> dict[str, Any]:
    """Compare the last 7 analysis results to detect trend consistency.

    Returns:
        Dict with: history (list), consistent_trend (bool),
        dominant_status (str), trend_direction (improving/deteriorating/stable).
    """
    history = get_analysis_history(stock_id, analysis_type, limit=7)
    if not history:
        return {"history": [], "consistent_trend": False, "dominant_status": "neutral"}

    statuses = [h["status"] for h in history]
    bullish_count = statuses.count("bullish")
    bearish_count = statuses.count("bearish")
    dominant = "bullish" if bullish_count > bearish_count else (
        "bearish" if bearish_count > bullish_count else "neutral"
    )
    consistent = (bullish_count >= 5 or bearish_count >= 5)

    # Trend direction: compare first half vs second half of history
    mid = len(statuses) // 2
    recent = statuses[:mid]
    older = statuses[mid:]
    recent_bull = recent.count("bullish") / max(len(recent), 1)
    older_bull = older.count("bullish") / max(len(older), 1)
    if recent_bull > older_bull + 0.2:
        direction = "improving"
    elif older_bull > recent_bull + 0.2:
        direction = "deteriorating"
    else:
        direction = "stable"

    return {
        "history": history,
        "consistent_trend": consistent,
        "dominant_status": dominant,
        "trend_direction": direction,
    }


# ---------------------------------------------------------------------------
# Pattern Scanner cache
# ---------------------------------------------------------------------------

def save_pattern_scan(
    settings: dict[str, Any],
    universe_label: str,
    source_name: str,
    matches: list[PatternMatch],
) -> str:
    """Persist a Pattern Scanner result set for cross-tab navigation."""
    scan_id = uuid4().hex
    payload = [m.to_dict() for m in matches]
    with _get_conn() as conn:
        conn.execute(
            """INSERT INTO pattern_scans
               (id, settings_json, universe_label, source_name, results_json, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                scan_id,
                json.dumps(settings),
                universe_label,
                source_name,
                json.dumps(payload),
                _now(),
            ),
        )
        conn.execute(
            """DELETE FROM pattern_scans WHERE id NOT IN (
               SELECT id FROM pattern_scans ORDER BY created_at DESC LIMIT 20
            )"""
        )
    return scan_id


def get_pattern_scan(scan_id: str) -> dict[str, Any] | None:
    """Return a cached pattern scan, or None when the id is unknown."""
    if not scan_id:
        return None
    with _get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM pattern_scans WHERE id = ?",
            (scan_id,),
        ).fetchone()
    if row is None:
        return None
    data = dict(row)
    raw_matches = json.loads(data.get("results_json") or "[]")
    data["settings"] = json.loads(data.get("settings_json") or "{}")
    data["matches"] = [
        PatternMatch.from_dict(m)
        for m in raw_matches
        if isinstance(m, dict)
    ]
    return data


def save_gap_scan(
    settings: dict[str, Any],
    universe_label: str,
    source_name: str,
    rows: list[dict[str, Any]],
) -> str:
    """Persist a Gap Signals result set for cross-tab navigation.

    Rows are plain dicts (no domain objects in the storage layer)."""
    scan_id = uuid4().hex
    with _get_conn() as conn:
        conn.execute(
            """INSERT INTO gap_scans
               (id, settings_json, universe_label, source_name, results_json, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                scan_id,
                json.dumps(settings, default=str),
                universe_label,
                source_name,
                json.dumps(rows, default=str),
                _now(),
            ),
        )
        conn.execute(
            """DELETE FROM gap_scans WHERE id NOT IN (
               SELECT id FROM gap_scans ORDER BY created_at DESC LIMIT 20
            )"""
        )
    return scan_id


def get_gap_scan(scan_id: str) -> dict[str, Any] | None:
    """Return a cached gap scan, or None when the id is unknown."""
    if not scan_id:
        return None
    with _get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM gap_scans WHERE id = ?",
            (scan_id,),
        ).fetchone()
    if row is None:
        return None
    data = dict(row)
    data["settings"] = json.loads(data.get("settings_json") or "{}")
    data["rows"] = [r for r in json.loads(data.get("results_json") or "[]")
                    if isinstance(r, dict)]
    return data


def clear_all_analysis_history() -> None:
    """Delete all analysis result rows from the database."""
    with _get_conn() as conn:
        conn.execute("DELETE FROM analysis_results")


# ---------------------------------------------------------------------------
# Alerts CRUD
# ---------------------------------------------------------------------------

def create_alert(stock_id: int, analysis_type: str, message: str) -> int:
    with _get_conn() as conn:
        cursor = conn.execute(
            """INSERT INTO alerts (stock_id, analysis_type, message, is_read, created_at)
               VALUES (?, ?, ?, 0, ?)""",
            (stock_id, analysis_type, message, _now()),
        )
        return cursor.lastrowid  # type: ignore[return-value]


def get_unread_alerts() -> list[dict[str, Any]]:
    with _get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM alerts WHERE is_read = 0 ORDER BY created_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]


def get_all_alerts(limit: int = 50) -> list[dict[str, Any]]:
    """Return all alerts (read and unread) for export."""
    with _get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM alerts ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]


def mark_alert_read(alert_id: int) -> None:
    with _get_conn() as conn:
        conn.execute("UPDATE alerts SET is_read = 1 WHERE id = ?", (alert_id,))


def mark_all_alerts_read() -> None:
    with _get_conn() as conn:
        conn.execute("UPDATE alerts SET is_read = 1")


# ---------------------------------------------------------------------------
# Stock Notes CRUD
# ---------------------------------------------------------------------------

def save_note(stock_id: int, note_text: str) -> int:
    """Insert a new note for a stock and return its id.

    Args:
        stock_id: Database ID of the stock.
        note_text: The note content to save.
    """
    now = _now()
    with _get_conn() as conn:
        cursor = conn.execute(
            """INSERT INTO stock_notes (stock_id, note_text, created_at, updated_at)
               VALUES (?, ?, ?, ?)""",
            (stock_id, note_text.strip(), now, now),
        )
        return cursor.lastrowid  # type: ignore[return-value]


def get_notes(stock_id: int, limit: int = 5) -> list[dict[str, Any]]:
    """Return the last *limit* notes for a stock, newest first.

    Args:
        stock_id: Database ID of the stock.
        limit: Maximum number of notes to return.
    """
    with _get_conn() as conn:
        rows = conn.execute(
            """SELECT * FROM stock_notes WHERE stock_id = ?
               ORDER BY created_at DESC LIMIT ?""",
            (stock_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]


def delete_note(note_id: int) -> None:
    """Delete a single note by id.

    Args:
        note_id: Primary key of the note to delete.
    """
    with _get_conn() as conn:
        conn.execute("DELETE FROM stock_notes WHERE id = ?", (note_id,))


def clear_all_notes() -> None:
    """Delete all stock notes from the database."""
    with _get_conn() as conn:
        conn.execute("DELETE FROM stock_notes")


# ---------------------------------------------------------------------------
# Trade journal
# ---------------------------------------------------------------------------
# These functions do NOT log. A journal row holds amounts of the user's own
# money (price paid, loss limit, charges) and those stay on this machine:
# out of the log file, and out of anything the alert monitor sends.
#
# Nothing else in this module deletes from journal_trades. The "clear"
# functions above (analysis history, notes) and watchlist deletion never
# reach it; only delete_journal_trade does, one row at a time.

# Every column a caller may write. id and the two timestamps are set here.
_JOURNAL_COLUMNS = (
    "is_practice", "source", "symbol", "option_type", "strike", "expiry",
    "lot_size", "entry_date", "price_paid", "lots", "note", "plan_side",
    "zone_type", "odd_score", "timeframe", "stock_entry", "stock_stop_loss",
    "stock_target1", "stock_target2", "premium_shown", "premium_source",
    "suggested_lots", "risk_pct", "loss_limit", "over_limit", "exit_date",
    "exit_price", "exit_reason", "charges",
)


def add_journal_trade(trade: dict[str, Any],
                      save_token: str | None = None) -> tuple[int, bool]:
    """Insert one journal entry; return ``(id, created)``.

    *save_token* guards against saving twice: the form that collects a trade
    carries one token, and a second save with the same token (a double
    click, a replayed submit) inserts nothing and returns the id of the row
    the first save made, with ``created`` False. No token means no guard.
    """
    columns = [c for c in _JOURNAL_COLUMNS if c in trade]
    now = _now()
    with _get_conn() as conn:
        if save_token:
            row = conn.execute(
                "SELECT id FROM journal_trades WHERE save_token = ?",
                (save_token,)).fetchone()
            if row:
                return int(row["id"]), False
        names = ", ".join(["save_token", "created_at", "updated_at", *columns])
        marks = ", ".join("?" * (len(columns) + 3))
        cur = conn.execute(
            f"INSERT INTO journal_trades ({names}) VALUES ({marks})",
            (save_token, now, now, *[trade[c] for c in columns]),
        )
        return int(cur.lastrowid), True


def get_journal_trades() -> list[dict[str, Any]]:
    """Every journal entry, newest entry date first."""
    with _get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM journal_trades ORDER BY entry_date DESC, id DESC"
        ).fetchall()
    return [dict(r) for r in rows]


def get_journal_trade(trade_id: int) -> dict[str, Any] | None:
    """One journal entry, or None when there is no such row."""
    with _get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM journal_trades WHERE id = ?", (trade_id,)).fetchone()
    return dict(row) if row else None


def update_journal_trade(trade_id: int, fields: dict[str, Any]) -> bool:
    """Change the given columns of one entry; True when a row was changed.

    Only columns in ``_JOURNAL_COLUMNS`` are written, so a stray key can
    never touch the id, the save token or the creation time.
    """
    columns = [c for c in _JOURNAL_COLUMNS if c in fields]
    if not columns:
        return False
    assignments = ", ".join(f"{c} = ?" for c in columns)
    with _get_conn() as conn:
        cur = conn.execute(
            f"UPDATE journal_trades SET {assignments}, updated_at = ? WHERE id = ?",
            (*[fields[c] for c in columns], _now(), trade_id),
        )
        return cur.rowcount > 0


def delete_journal_trade(trade_id: int) -> bool:
    """Permanently delete ONE journal entry; True when a row was deleted.

    The page calls this only after its confirm step.
    """
    with _get_conn() as conn:
        cur = conn.execute("DELETE FROM journal_trades WHERE id = ?", (trade_id,))
        return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _now() -> str:
    return datetime.utcnow().isoformat()
