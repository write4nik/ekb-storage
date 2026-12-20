import sqlite3
from datetime import datetime


def ensure_columns(cur, table: str, columns: dict) -> None:
    """Безопасно добавляет недостающие колонки в существующую таблицу."""
    cur.execute(f"PRAGMA table_info({table})")
    existing = {row[1] for row in cur.fetchall()}
    for name, ddl in columns.items():
        if name not in existing:
            cur.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def init_db(db_path: str):
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS listings (
            avito_id TEXT PRIMARY KEY,
            deal_type TEXT,
            title TEXT,
            address TEXT,
            district TEXT,
            seller_type TEXT,
            area_m2 REAL,
            params_json TEXT,
            description TEXT,
            url TEXT,
            source TEXT DEFAULT 'avito',
            is_active INTEGER DEFAULT 1,
            updated_at TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS price_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            avito_id TEXT,
            event_date TEXT,
            price INTEGER,
            price_per_m2 INTEGER,
            price_diff INTEGER DEFAULT 0,
            event_type TEXT,
            scraped_at TEXT,
            UNIQUE(avito_id, event_date, price),
            FOREIGN KEY(avito_id) REFERENCES listings(avito_id)
        )
    """)
    # Миграция уже созданных баз: добавляем новые колонки, если их ещё нет.
    ensure_columns(
        cur,
        "listings",
        {
            "district": "TEXT",
            "seller_type": "TEXT",
            "published_at": "TEXT",
        },
    )
    ensure_columns(
        cur,
        "price_events",
        {
            "price_per_m2": "INTEGER",
        },
    )
    conn.commit()
    return conn

def get_last_price(conn, avito_id: str):
    cur = conn.cursor()
    cur.execute("""
        SELECT price FROM price_events 
        WHERE avito_id = ? 
        ORDER BY event_date DESC, id DESC LIMIT 1
    """, (avito_id,))
    row = cur.fetchone()
    return row[0] if row else None
