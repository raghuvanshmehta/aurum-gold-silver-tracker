import sqlite3
import json
import contextlib
from datetime import datetime, timedelta, timezone
from config import DB_PATH

@contextlib.contextmanager
def get_connection(db_path=DB_PATH):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()

def init_db(db_path: str = DB_PATH) -> None:
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        # Persist last successful API response across restarts
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS app_state (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        # Historical snapshots recorded ONLY upon fresh successful API responses
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS historical_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                metal TEXT NOT NULL,
                purity TEXT NOT NULL,
                price_per_gram REAL NOT NULL,
                currency TEXT NOT NULL
            )
        """)
        # Price alerts table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS price_alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                metal TEXT NOT NULL,
                purity TEXT NOT NULL,
                condition TEXT NOT NULL,
                target_price REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL,
                triggered_at TEXT,
                triggered_price REAL
            )
        """)
        # Separate domestic benchmark snapshots table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS domestic_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                date TEXT NOT NULL,
                metal TEXT NOT NULL,
                purity TEXT NOT NULL,
                session TEXT,
                price_per_gram REAL NOT NULL,
                price_per_unit REAL NOT NULL,
                unit TEXT NOT NULL,
                currency TEXT NOT NULL DEFAULT 'INR'
            )
        """)
        # Query performance indexes
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_historical_metal_purity_ts
            ON historical_snapshots (metal, purity, timestamp DESC)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_domestic_metal_purity_date
            ON domestic_snapshots (metal, purity, date DESC, timestamp DESC)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_alerts_status
            ON price_alerts (status)
        """)
        conn.commit()

def save_last_response(payload: dict, db_path: str = DB_PATH) -> None:
    now_utc = datetime.now(timezone.utc).isoformat()
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT OR REPLACE INTO app_state (key, value, updated_at)
            VALUES (?, ?, ?)
        """, ("last_successful_response", json.dumps(payload), now_utc))
        conn.commit()

def load_last_response(db_path: str = DB_PATH) -> dict | None:
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT value FROM app_state WHERE key = ?", ("last_successful_response",))
        row = cursor.fetchone()
        if row:
            try:
                return json.loads(row["value"])
            except json.JSONDecodeError:
                return None
        return None

def record_snapshots(snapshots: list[dict], db_path: str = DB_PATH) -> None:
    """Stores snapshots only when a successful fresh API response is received."""
    if not snapshots:
        return
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.executemany("""
            INSERT INTO historical_snapshots (timestamp, metal, purity, price_per_gram, currency)
            VALUES (:timestamp, :metal, :purity, :price_per_gram, :currency)
        """, snapshots)
        conn.commit()

def get_historical_snapshots(
    metal: str = "XAU",
    purity: str = "24K",
    limit: int | None = 50,
    days: int | None = None,
    db_path: str = DB_PATH,
) -> list[dict]:
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        params: list = [metal, purity]
        date_clause = ""
        if days is not None:
            cutoff_date = (datetime.now(timezone.utc) - timedelta(days=days)).date().isoformat()
            date_clause = " AND date(timestamp) >= ?"
            params.append(cutoff_date)

        limit_clause = ""
        if limit is not None:
            limit_clause = " LIMIT ?"
            params.append(limit)

        cursor.execute(f"""
            SELECT id, timestamp, metal, purity, price_per_gram, currency
            FROM historical_snapshots
            WHERE metal = ? AND purity = ?{date_clause}
            ORDER BY timestamp DESC, id DESC{limit_clause}
        """, params)
        rows = cursor.fetchall()
        return [dict(row) for row in rows]

def get_snapshot_count(db_path: str = DB_PATH) -> int:
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) as count FROM historical_snapshots")
        row = cursor.fetchone()
        return int(row["count"]) if row else 0

def get_previous_day_snapshot(metal: str, purity: str, current_timestamp: str, db_path: str = DB_PATH) -> dict | None:
    """
    Retrieves the latest snapshot for (metal, purity) recorded strictly on the
    immediately preceding calendar day (yesterday). If yesterday's snapshot is missing,
    returns None (never falls back to older dates).
    """
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT id, timestamp, metal, purity, price_per_gram, currency
            FROM historical_snapshots
            WHERE metal = ?
              AND purity = ?
              AND date(timestamp) = date(?, '-1 day')
            ORDER BY timestamp DESC
            LIMIT 1
        """, (metal, purity, current_timestamp))
        row = cursor.fetchone()
        return dict(row) if row else None

def create_alert(metal: str, purity: str, condition: str, target_price: float, db_path: str = DB_PATH) -> dict:
    created_at = datetime.now(timezone.utc).isoformat()
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO price_alerts (metal, purity, condition, target_price, status, created_at)
            VALUES (?, ?, ?, ?, 'active', ?)
        """, (metal, purity, condition, target_price, created_at))
        conn.commit()
        alert_id = cursor.lastrowid
        return {
            "id": alert_id,
            "metal": metal,
            "purity": purity,
            "condition": condition,
            "target_price": target_price,
            "status": "active",
            "created_at": created_at,
            "triggered_at": None,
            "triggered_price": None
        }

def get_alerts(status: str | None = None, db_path: str = DB_PATH) -> list[dict]:
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        if status:
            cursor.execute("""
                SELECT id, metal, purity, condition, target_price, status, created_at, triggered_at, triggered_price
                FROM price_alerts
                WHERE status = ?
                ORDER BY id DESC
            """, (status,))
        else:
            cursor.execute("""
                SELECT id, metal, purity, condition, target_price, status, created_at, triggered_at, triggered_price
                FROM price_alerts
                ORDER BY id DESC
            """)
        return [dict(row) for row in cursor.fetchall()]

def get_alert_by_id(alert_id: int, db_path: str = DB_PATH) -> dict | None:
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT id, metal, purity, condition, target_price, status, created_at, triggered_at, triggered_price
            FROM price_alerts
            WHERE id = ?
        """, (alert_id,))
        row = cursor.fetchone()
        return dict(row) if row else None

def delete_alert(alert_id: int, db_path: str = DB_PATH) -> bool:
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM price_alerts WHERE id = ?", (alert_id,))
        conn.commit()
        return cursor.rowcount > 0

def trigger_alert(alert_id: int, triggered_price: float, triggered_at: str, db_path: str = DB_PATH) -> bool:
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("""
            UPDATE price_alerts
            SET status = 'triggered', triggered_at = ?, triggered_price = ?
            WHERE id = ? AND status = 'active'
        """, (triggered_at, triggered_price, alert_id))
        conn.commit()
        return cursor.rowcount > 0

# --- Domestic Benchmark Snapshot Persistence ---

def save_last_domestic_response(payload: dict, db_path: str = DB_PATH) -> None:
    now_utc = datetime.now(timezone.utc).isoformat()
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT OR REPLACE INTO app_state (key, value, updated_at)
            VALUES (?, ?, ?)
        """, ("last_successful_domestic_response", json.dumps(payload), now_utc))
        conn.commit()

def load_last_domestic_response(db_path: str = DB_PATH) -> dict | None:
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT value FROM app_state WHERE key = ?", ("last_successful_domestic_response",))
        row = cursor.fetchone()
        if row:
            try:
                return json.loads(row["value"])
            except json.JSONDecodeError:
                return None
        return None

def record_domestic_snapshots(snapshots: list[dict], db_path: str = DB_PATH) -> None:
    if not snapshots:
        return
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.executemany("""
            INSERT INTO domestic_snapshots (timestamp, date, metal, purity, session, price_per_gram, price_per_unit, unit, currency)
            VALUES (:timestamp, :date, :metal, :purity, :session, :price_per_gram, :price_per_unit, :unit, :currency)
        """, snapshots)
        conn.commit()

def get_domestic_snapshots(
    metal: str = "gold",
    purity: str = "24K",
    limit: int | None = 50,
    days: int | None = None,
    db_path: str = DB_PATH,
) -> list[dict]:
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        params: list = [metal, purity]
        date_clause = ""
        if days is not None:
            cutoff_date = (datetime.now(timezone.utc) - timedelta(days=days)).date().isoformat()
            date_clause = " AND COALESCE(NULLIF(date, ''), date(timestamp)) >= ?"
            params.append(cutoff_date)

        limit_clause = ""
        if limit is not None:
            limit_clause = " LIMIT ?"
            params.append(limit)

        cursor.execute(f"""
            SELECT id, timestamp, date, metal, purity, session, price_per_gram, price_per_unit, unit, currency
            FROM domestic_snapshots
            WHERE metal = ? AND purity = ?{date_clause}
            ORDER BY COALESCE(NULLIF(date, ''), date(timestamp)) DESC,
                     CASE WHEN upper(COALESCE(session, '')) = 'PM' THEN 2
                          WHEN upper(COALESCE(session, '')) = 'AM' THEN 1
                          ELSE 0 END DESC,
                     timestamp DESC,
                     id DESC{limit_clause}
        """, params)
        return [dict(row) for row in cursor.fetchall()]

def get_domestic_snapshot_count(db_path: str = DB_PATH) -> int:
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) as count FROM domestic_snapshots")
        row = cursor.fetchone()
        return int(row["count"]) if row else 0


