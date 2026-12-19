"""Импорт исторических заметок из notes_2025.csv в ту же базу SQLite.

Колонки CSV: date,deal_type,title,address,area_m2,price,description
Запуск: python import_notes.py [путь_к_csv]
"""

import csv
import json
import os
import sys
from datetime import date, datetime

import config
from db import init_db

CSV_PATH = "notes_2025.csv"
SOURCE = "notes_2025"


def pick_delimiter(path: str) -> str:
    with open(path, "r", encoding="utf-8-sig", newline="") as handle:
        sample = handle.readline()
    return ";" if sample.count(";") > sample.count(",") else ","


def to_int(value) -> int | None:
    digits = "".join(char for char in str(value or "") if char.isdigit())
    return int(digits) if digits else None


def to_float(value) -> float | None:
    if value is None:
        return None
    text = str(value).replace("\u00a0", "").replace(" ", "").replace(",", ".")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def to_date(value) -> str:
    text = str(value or "").strip()
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d.%m.%y", "%Y.%m.%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return date.today().isoformat()


def main(path: str = CSV_PATH) -> None:
    if not os.path.exists(path):
        print(
            f"Файл {path} не найден. Ожидаемые колонки: "
            "date,deal_type,title,address,area_m2,price,description"
        )
        return

    conn = init_db(config.DB_PATH)
    now = datetime.now().isoformat(timespec="seconds")
    imported = 0

    with open(path, "r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle, delimiter=pick_delimiter(path))
        for index, row in enumerate(reader, start=1):
            avito_id = f"note_{index}"
            deal_type = (row.get("deal_type") or "").strip()
            title = (row.get("title") or "").strip()
            address = (row.get("address") or "").strip()
            description = (row.get("description") or "").strip()
            area = to_float(row.get("area_m2"))
            price = to_int(row.get("price"))
            event_date = to_date(row.get("date"))

            conn.execute(
                """
                INSERT INTO listings (avito_id, deal_type, title, address, area_m2, params_json,
                                      description, url, source, is_active, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, '', ?, 1, ?)
                ON CONFLICT(avito_id) DO UPDATE SET
                    deal_type = excluded.deal_type,
                    title = excluded.title,
                    address = excluded.address,
                    area_m2 = excluded.area_m2,
                    params_json = excluded.params_json,
                    description = excluded.description,
                    source = excluded.source,
                    updated_at = excluded.updated_at
                """,
                (
                    avito_id,
                    deal_type,
                    title,
                    address,
                    area,
                    json.dumps({}, ensure_ascii=False),
                    description,
                    SOURCE,
                    now,
                ),
            )

            if price is not None:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO price_events
                        (avito_id, event_date, price, price_diff, event_type, scraped_at)
                    VALUES (?, ?, ?, 0, 'published', ?)
                    """,
                    (avito_id, event_date, price, now),
                )

            imported += 1

    conn.commit()
    conn.close()
    print(f"Импортировано записей: {imported} (source='{SOURCE}') в {config.DB_PATH}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else CSV_PATH)
