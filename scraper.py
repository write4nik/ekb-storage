"""Парсер Авито: Екатеринбург — кладовки и склады в жилых домах (продажа/аренда).

Запуск:
    python scraper.py          # все категории из config.URLS
    python scraper.py sale     # только продажа
    python scraper.py rent     # только аренда

Установка зависимостей:
    pip install playwright && playwright install chromium

Логика: обходим выдачу постранично, собираем карточки, затем открываем карточку
только если объявление новое или цена изменилась. Внутри карточки снимаем
параметры, описание и (если есть кнопка) историю цены.
"""

from __future__ import annotations

import json
import random
import re
import sys
from datetime import date, datetime, timedelta

from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

import config
from db import get_last_price, init_db

# Паузы (секунды): строго между страницами поиска и между открытием карточек.
PAGE_DELAY = (1.0, 2.0)
CARD_DELAY = (1.5, 3.0)

AVITO_ORIGIN = "https://avito.ru"

MONTHS = {
    "января": 1,
    "февраля": 2,
    "марта": 3,
    "апреля": 4,
    "мая": 5,
    "июня": 6,
    "июля": 7,
    "августа": 8,
    "сентября": 9,
    "октября": 10,
    "ноября": 11,
    "декабря": 12,
    # сокращения, которые Авито иногда показывает в узком тултипе
    "янв": 1,
    "фев": 2,
    "мар": 3,
    "апр": 4,
    "май": 5,
    "июн": 6,
    "июл": 7,
    "авг": 8,
    "сен": 9,
    "сент": 9,
    "окт": 10,
    "ноя": 11,
    "нояб": 11,
    "дек": 12,
}

DATE_RE = re.compile(r"(?<!\d)(\d{1,2})\s+([а-яё]{3,9})\.?(?!\w)", re.IGNORECASE)
AREA_RE = re.compile(r"(\d+[.,]?\d*)\s*м²")
ARROW_RE = re.compile(r"[↑↓]")
PRICE_RE = re.compile(r"([\d][\d\s\u00a0\u202f]*)\s*₽")
PER_M2_RE = re.compile(r"([\d\s\u00a0\u202f]+)\s*₽[^₽]*?за\s*м²", re.IGNORECASE)
DISTRICT_AFTER_RE = re.compile(
    r"\bр-н\.?\s*([А-ЯЁа-яё][\w-]*(?:\s+[А-ЯЁа-яё][\w-]*)?)", re.IGNORECASE
)
DISTRICT_BEFORE_RE = re.compile(
    r"([А-ЯЁа-яё][\w-]*(?:\s+[А-ЯЁа-яё][\w-]*)?)\s+р-н\.?\b", re.IGNORECASE
)
METRO_RE = re.compile(
    r"(?:\bм\.|\bметро)\s*([А-ЯЁ][А-Яа-яЁё-]+(?:\s+[А-ЯЁ][А-Яа-яЁё-]+)?)",
    re.IGNORECASE,
)
SELLER_TYPES = {
    "частное лицо": "Частное лицо",
    "агентство": "Агентство",
    "застройщик": "Застройщик",
    "компания": "Компания",
}


# --------------------------------------------------------------------------
# Мелкие утилиты
# --------------------------------------------------------------------------


def parse_price(value) -> int | None:
    """'500 000 ₽' / '500000' -> 500000."""
    if value is None:
        return None
    digits = re.sub(r"[^\d]", "", str(value))
    return int(digits) if digits else None


def calc_price_per_m2(price, area_m2) -> int | None:
    """Цена за м²: round(price / area_m2), если площадь известна и > 0."""
    if price is None or area_m2 is None:
        return None
    try:
        if float(area_m2) <= 0:
            return None
        return round(int(price) / float(area_m2))
    except (TypeError, ValueError):
        return None


def parse_price_per_m2(text: str | None) -> int | None:
    """Достаёт цену за м² из подзаголовка вида '12 345 ₽ за м²'."""
    if not text:
        return None
    for match in PER_M2_RE.finditer(text):
        value = parse_price(match.group(1))
        if value is not None:
            return value
    return None


def strip_per_m2(text: str) -> str:
    """Убирает из текста подзаголовки '… ₽ за м²', чтобы не спутать их с общей ценой."""
    if not text:
        return ""
    lines = []
    for line in text.splitlines():
        cleaned = PER_M2_RE.sub(" ", line)
        if "за м²" in cleaned.lower():
            # подзаголовок мог быть без символа рубля перед «за м²»
            continue
        lines.append(cleaned)
    return "\n".join(lines)


def price_from_line(line: str) -> int | None:
    """Цена из строки тултипа; дата из строки вырезается, чтобы '30 ноября'
    не превратилось в цену 30."""
    cleaned = DATE_RE.sub(" ", line)
    match = PRICE_RE.search(cleaned)
    if match:
        return parse_price(match.group(1))
    return None


def parse_ru_date(line: str, today: date | None = None) -> date | None:
    """'30 ноября' -> date(YYYY, 11, 30) с учётом перехода через год."""
    today = today or date.today()
    low = line.lower()
    if "сегодня" in low:
        return today
    if "вчера" in low:
        return today - timedelta(days=1)
    match = DATE_RE.search(low)
    if not match:
        return None
    day = int(match.group(1))
    month = MONTHS.get(match.group(2))
    if month is None:
        return None
    year = today.year - 1 if month > today.month else today.year
    try:
        return date(year, month, day)
    except ValueError:
        return None


def parse_area(text: str | None) -> float | None:
    if not text:
        return None
    match = AREA_RE.search(text.replace("\u00a0", " "))
    if not match:
        return None
    try:
        return float(match.group(1).replace(",", "."))
    except ValueError:
        return None


def first_text(page, selectors) -> str:
    for selector in selectors:
        try:
            locator = page.locator(selector)
            if locator.count() == 0:
                continue
            text = locator.first.inner_text().strip()
            if text:
                return text
        except PlaywrightTimeoutError:
            continue
        except Exception:
            continue
    return ""


def absolute_url(href: str) -> str:
    href = (href or "").strip()
    if not href:
        return ""
    if href.startswith("//"):
        return "https:" + href
    if href.startswith("/"):
        return AVITO_ORIGIN + href
    return href


# --------------------------------------------------------------------------
# Защита Авито
# --------------------------------------------------------------------------


def handle_protection(page, reload_url: str | None = None) -> None:
    """Если Авито показал защиту/капчу — сигналит и ждёт, пока вы пройдёте проверку в браузере."""
    try:
        title = page.title().lower()
    except Exception:
        return
    if "доступ ограничен" not in title and "проверка" not in title:
        return

    print("[!] Авито показал защиту: '" + page.title() + "'")
    print("  [~] Решите капчу в открытом окне Chromium — скрипт сам продолжит, когда страница загрузится.")

    while True:
        page.wait_for_timeout(1500)
        try:
            cur_title = page.title().lower()
            if "доступ ограничен" not in cur_title and "проверка" not in cur_title:
                print("  [+] Защита пройдена — продолжаем работу.")
                if reload_url:
                    page.goto(reload_url, wait_until="domcontentloaded", timeout=60000)
                return
        except Exception:
            pass


def build_page_url(base_url: str, page_number: int) -> str:
    base_url = base_url.strip()
    separator = "&" if "?" in base_url else "?"
    return f"{base_url}{separator}p={page_number}"


def page_is_empty(page) -> bool:
    try:
        body = page.locator("body").inner_text(timeout=3000)
    except Exception:
        body = ""
    if "ничего не найдено" in body.lower():
        return True
    try:
        return page.locator('[data-marker="item"]').count() == 0
    except Exception:
        return True


def parse_search_page(page, url: str) -> list[dict]:
    """Собирает плитки выдачи: avito_id, url, price."""
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
    except PlaywrightTimeoutError:
        print("  [~] таймаут загрузки страницы выдачи")
        return []
    page.wait_for_timeout(1200)
    handle_protection(page, reload_url=url)
    if page_is_empty(page):
        return []

    tiles = page.locator('[data-marker="item"]')
    total = tiles.count()
    items: list[dict] = []
    seen: set[str] = set()

    for index in range(total):
        tile = tiles.nth(index)
        try:
            avito_id = tile.get_attribute("data-item-id")
        except Exception:
            avito_id = None
        if not avito_id or avito_id in seen:
            continue
        seen.add(avito_id)

        item_url = ""
        try:
            link = tile.locator('[data-marker="item-title"]')
            if link.count() > 0:
                item_url = absolute_url(link.first.get_attribute("href") or "")
        except Exception:
            item_url = ""

        price = None
        price_text = ""
        try:
            meta = tile.locator('[itemprop="price"]')
            if meta.count() > 0:
                price = parse_price(meta.first.get_attribute("content"))
        except Exception:
            price = None
        if price is None:
            try:
                price_locator = tile.locator('[data-marker="item-price"]')
                if price_locator.count() > 0:
                    price_text = price_locator.first.inner_text()
                    price = parse_price(strip_per_m2(price_text))
            except Exception:
                price = None

        price_per_m2 = parse_price_per_m2(price_text)
        if price_per_m2 is None:
            # подзаголовок «за м²» может лежать рядом с основным блоком цены
            try:
                tile_text = tile.inner_text()
            except Exception:
                tile_text = price_text
            price_per_m2 = parse_price_per_m2(tile_text)

        search_address = ""
        search_district = None
        try:
            loc = tile.locator('[data-marker="item-location"]')
            if loc.count() == 0:
                loc = tile.locator('[data-marker="item-address"]')
            if loc.count() > 0:
                ps = loc.first.locator("p")
                if ps.count() >= 1:
                    search_address = ps.nth(0).inner_text().strip()
                if ps.count() >= 2:
                    search_district = ps.nth(1).inner_text().strip() or None
        except Exception:
            pass

        items.append(
            {
                "avito_id": str(avito_id),
                "url": item_url,
                "price": price,
                "price_per_m2": price_per_m2,
                "address": search_address,
                "district": search_district,
            }
        )

    return items


def mark_inactive(conn, deal_type: str, seen_ids: set[str]) -> None:
    """Помечает снятыми те объявления категории, которых не было в выдаче."""
    if not seen_ids:
        print("  [БД] выдача пуста — is_active не трогаем (чтобы не сбросить базу)")
        return
    cursor = conn.cursor()
    cursor.execute(
        "SELECT avito_id FROM listings WHERE deal_type = ? AND source = 'avito'",
        (deal_type,),
    )
    stale = [row[0] for row in cursor.fetchall() if row[0] not in seen_ids]
    if not stale:
        return
    cursor.executemany(
        "UPDATE listings SET is_active = 0 WHERE avito_id = ?",
        [(avito_id,) for avito_id in stale],
    )
    print(f"  [БД] помечено неактивными: {len(stale)}")


# --------------------------------------------------------------------------
# Карточка объявления
# --------------------------------------------------------------------------


def card_price(page) -> int | None:
    try:
        meta = page.locator('[itemprop="price"]')
        if meta.count() > 0:
            value = parse_price(meta.first.get_attribute("content"))
            if value is not None:
                return value
    except Exception:
        pass
    for selector in ('[data-marker="item-view/item-price"]', '[data-marker="item-price"]'):
        try:
            locator = page.locator(selector)
            if locator.count() > 0:
                value = parse_price(strip_per_m2(locator.first.inner_text()))
                if value is not None:
                    return value
        except Exception:
            continue
    return None


def card_price_per_m2(page) -> int | None:
    """Цена за м² из подзаголовка карточки ('… ₽ за м²')."""
    for selector in (
        '[data-marker="item-view/item-price"]',
        '[itemprop="price"]',
        '[data-marker="item-view/item-price-container"]',
        '[data-marker="item-view/item-price-block"]',
    ):
        try:
            locator = page.locator(selector)
            if locator.count() == 0:
                continue
            node = locator.first
            # сам подзаголовок «за м²» может быть соседом основного блока цены
            try:
                container = node.locator("xpath=ancestor::*[self::div or self::section][1]")
                text = container.first.inner_text()
            except Exception:
                text = node.inner_text()
            value = parse_price_per_m2(text)
            if value is not None:
                return value
        except Exception:
            continue
    return None


def _parent_text(node) -> str:
    try:
        container = node.locator("xpath=ancestor::*[self::div or self::section or self::li][1]")
        return container.first.inner_text()
    except Exception:
        try:
            return node.inner_text()
        except Exception:
            return ""


def extract_district(page, address: str = "") -> str | None:
    """Район ('р-н …') или ближайшее метро из блока адреса карточки."""
    texts: list[str] = []
    for selector in (
        '[itemprop="address"]',
        '[data-marker="delivery/location"]',
        '[data-marker="item-view/item-address"]',
    ):
        try:
            locator = page.locator(selector)
            if locator.count() == 0:
                continue
            node = locator.first
            for candidate in (node.inner_text(), _parent_text(node)):
                if candidate and candidate not in texts:
                    texts.append(candidate)
        except Exception:
            continue
    # соседние спаны с гео-меткой (адрес/метро)
    try:
        geo = page.locator(
            '[data-marker*="geo"] span, span[class*="geo"], '
            '[itemprop="address"] + *, [data-marker="delivery/location"] + *'
        )
        for index in range(min(geo.count(), 20)):
            try:
                text = geo.nth(index).inner_text()
            except Exception:
                continue
            if text and text not in texts:
                texts.append(text)
    except Exception:
        pass
    if address and address not in texts:
        texts.append(address)

    for text in texts:
        match = DISTRICT_AFTER_RE.search(text)
        if match:
            return match.group(1).strip()
        match = DISTRICT_BEFORE_RE.search(text)
        if match:
            return match.group(1).strip()
    for text in texts:
        match = METRO_RE.search(text)
        if match:
            return match.group(1).strip()
    return None


def extract_seller_type(page) -> str | None:
    """Продавец: Частное лицо / Агентство / Застройщик / Компания."""
    candidates: list[str] = []
    try:
        label = page.locator('[data-marker="seller-info/label"]')
        for index in range(min(label.count(), 10)):
            try:
                candidates.append(label.nth(index).inner_text())
            except Exception:
                continue
    except Exception:
        pass
    try:
        seller = page.locator('[data-marker="seller-info"]')
        if seller.count() > 0:
            try:
                candidates.append(_parent_text(seller.first))
            except Exception:
                pass
            for index in range(min(seller.count(), 10)):
                try:
                    candidates.append(seller.nth(index).inner_text())
                except Exception:
                    continue
    except Exception:
        pass
    for selector in (
        '[data-marker*="seller-info/"]',
        '[data-marker="item-view/seller"]',
    ):
        try:
            locator = page.locator(selector)
            for index in range(min(locator.count(), 15)):
                candidates.append(locator.nth(index).inner_text())
        except Exception:
            continue

    for text in candidates:
        if not text:
            continue
        low = text.lower()
        for key, label in SELLER_TYPES.items():
            if key in low:
                return label
    return None


def parse_params(page) -> dict:
    """'О кладовой': li -> {ключ: значение}."""
    params: dict[str, str] = {}
    try:
        locator = page.locator('[data-marker="item-view/item-params"] li')
        count = locator.count()
    except Exception:
        return params
    for index in range(min(count, 200)):
        try:
            text = locator.nth(index).inner_text().strip()
        except Exception:
            continue
        if not text:
            continue
        if ":" in text:
            key, value = text.split(":", 1)
            params[key.strip()] = value.strip()
        else:
            params[text] = ""
    return params


def collect_history_text(page) -> str:
    """Наводит курсор (а при отсутствии тултипа — кликает) на кнопку «История цены» и возвращает текст тултипа."""
    button = page.locator(
        '[data-marker="price-history/tooltip/reference"] button[aria-label="История цены"]'
    )
    try:
        if button.count() == 0:
            return ""
    except Exception:
        return ""

    tooltip = page.locator('[role="tooltip"]')

    acted = False
    try:
        button.first.hover()
        acted = True
    except Exception:
        acted = False

    if acted:
        page.wait_for_timeout(600)

    tooltip_visible = False
    try:
        tooltip_visible = tooltip.count() > 0 and tooltip.first.is_visible()
    except Exception:
        tooltip_visible = False

    if not tooltip_visible:
        try:
            button.first.click(force=True)
            acted = True
        except Exception:
            pass
        page.wait_for_timeout(1000)

    if not acted:
        return ""


    candidates: list[str] = []
    for selector in ('[role="tooltip"]', '[data-marker*="price-history"]'):
        try:
            locator = page.locator(selector)
            count = locator.count()
        except Exception:
            continue
        for index in range(min(count, 10)):
            try:
                text = locator.nth(index).inner_text()
            except Exception:
                continue
            if text and text.strip():
                candidates.append(text)

    text = ""
    if candidates:
        text = max(candidates, key=lambda value: (value.count("₽"), len(value)))

    try:
        page.keyboard.press("Escape")
    except Exception:
        pass

    return text


def parse_history(
    text: str, today: date | None = None, area_m2: float | None = None
) -> list[dict]:
    """Разбирает тултип истории цены в записи price_events.

    События в тултипе идут сверху вниз от новых к старым. Год не указан,
    поэтому ведём current_year и prev_month: если месяц следующей строки
    больше предыдущего (январь -> октябрь), значит был переход на год назад.
    """
    today = today or date.today()
    lines = [line.strip() for line in (text or "").splitlines()]
    lines = [line for line in lines if line and "история цены" not in line.lower()]

    blocks: list[list[str]] = []
    for line in lines:
        if parse_ru_date(line, today) is not None:
            blocks.append([line])
        elif blocks:
            blocks[-1].append(line)

    current_year = datetime.now().year
    prev_month: int | None = None
    first_dated_block = True
    records: list[dict] = []
    for block in blocks:
        header = block[0]
        low_header = header.lower()
        date_match = DATE_RE.search(low_header)
        event_date: date | None = None

        if "сегодня" in low_header or "вчера" in low_header:
            event_date = parse_ru_date(header, today)
            if event_date is not None:
                current_year = event_date.year
                prev_month = event_date.month
                first_dated_block = False
        elif date_match:
            day = int(date_match.group(1))
            month = MONTHS.get(date_match.group(2))
            if month is None:
                continue
            if first_dated_block:
                # если первый (самый свежий) месяц больше месяца запуска —
                # это ещё прошлый год
                if month > today.month:
                    current_year -= 1
                first_dated_block = False
            elif prev_month is not None and month > prev_month:
                current_year -= 1
            prev_month = month
            try:
                event_date = date(current_year, month, day)
            except ValueError:
                event_date = None
        else:
            event_date = None

        if event_date is None:
            continue
        joined = " ".join(block).lower()
        published = "публикац" in joined

        price = None
        diff = 0
        for line in block:
            if ARROW_RE.search(line):
                value = price_from_line(line)
                if value is not None:
                    diff = value if "↑" in line else -value
                continue
            value = price_from_line(line)
            if value is not None and price is None:
                price = value

        if price is None:
            continue

        records.append(
            {
                "date": event_date.isoformat(),
                "price": price,
                "price_per_m2": calc_price_per_m2(price, area_m2),
                "diff": diff,
                "event_type": "published" if published else "price_change",
            }
        )

    # Записи идут от новых к старым: если стрелки нет, разницу считаем по соседу.
    for index, record in enumerate(records):
        if record["diff"] == 0 and index + 1 < len(records):
            record["diff"] = record["price"] - records[index + 1]["price"]

    return records


def parse_avito_pub_text(text: str, today: date | None = None) -> str | None:
    if not text:
        return None
    today = today or date.today()
    low = " ".join(text.lower().split())
    if "сегодня" in low:
        return today.isoformat()
    if "вчера" in low:
        return (today - timedelta(days=1)).isoformat()
    m = re.search(r"(\d{1,2})\s+([а-яё]{3,9})\.?(?:\s+(\d{4}))?", low)
    if not m:
        return None
    day = int(m.group(1))
    month = MONTHS.get(m.group(2))
    if month is None:
        return None
    if m.group(3):
        year = int(m.group(3))
    else:
        year = today.year - 1 if month > today.month else today.year
    try:
        dt = date(year, month, day)
        if not m.group(3) and dt > today:
            dt = date(year - 1, month, day)
        return dt.isoformat()
    except ValueError:
        return None


def extract_published_at(page, avito_id: str) -> str | None:
    raw = first_text(page, ['[data-marker="item-view/item-date"]', '[data-marker*="item-date"]'])
    parsed = parse_avito_pub_text(raw)
    if parsed:
        return parsed
    try:
        body = page.locator("body").inner_text(timeout=3000)
        m = re.search(rf"№\s*{re.escape(str(avito_id))}\s*[·•\n\r]+([^\n\r]+)", body)
        if m:
            parsed = parse_avito_pub_text(m.group(1))
            if parsed:
                return parsed
        m2 = re.search(r"[·•]\s*((?:сегодня|вчера|\d{1,2}\s+[а-яё]{3,9}(?:\s+\d{4})?)\s+в\s+\d{2}:\d{2})", body, re.I)
        if m2:
            return parse_avito_pub_text(m2.group(1))
    except Exception:
        pass
    return None


def scrape_card(page, url: str, fallback_price: int | None, avito_id: str = "") -> dict | None:
    """Открывает карточку и возвращает все данные объявления."""
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
    except PlaywrightTimeoutError:
        print("      [~] таймаут загрузки карточки")
        return None
    page.wait_for_timeout(1200)
    handle_protection(page)

    title = first_text(page, ['[data-marker="item-view/title-info"]', "h1"])
    address = first_text(
        page, ['[itemprop="address"]', '[data-marker="delivery/location"]']
    )
    params = parse_params(page)
    description = first_text(page, ['[data-marker="item-view/item-description"]'])
    price = card_price(page)
    if price is None:
        price = fallback_price
    price_per_m2 = card_price_per_m2(page)
    district = extract_district(page, address)
    seller_type = extract_seller_type(page)

    area = parse_area(title)
    if area is None:
        area = parse_area(" ".join(params.values()))
    if area is None:
        area = parse_area(" ".join(params.keys()))
    if price_per_m2 is None:
        price_per_m2 = calc_price_per_m2(price, area)

    history: list[dict] = []
    if price is not None:
        history = parse_history(collect_history_text(page), date.today(), area)

    published_at = extract_published_at(page, avito_id)

    return {
        "title": title,
        "published_at": published_at,
        "address": address,
        "district": district,
        "seller_type": seller_type,
        "area": area,
        "params": params,
        "description": description,
        "price": price,
        "price_per_m2": price_per_m2,
        "history": history,
    }


# --------------------------------------------------------------------------
# Запись в БД
# --------------------------------------------------------------------------


def upsert_listing(conn, avito_id: str, deal_type: str, url: str, card: dict) -> None:
    now = datetime.now().isoformat(timespec="seconds")
    conn.execute(
        """
        INSERT INTO listings (avito_id, deal_type, title, address, district, seller_type,
                              area_m2, params_json, description, url, source, is_active, updated_at, published_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'avito', 1, ?, ?)
        ON CONFLICT(avito_id) DO UPDATE SET
            deal_type = excluded.deal_type,
            title = excluded.title,
            address = excluded.address,
            district = COALESCE(excluded.district, listings.district),
            seller_type = COALESCE(excluded.seller_type, listings.seller_type),
            area_m2 = COALESCE(excluded.area_m2, listings.area_m2),
            params_json = excluded.params_json,
            description = excluded.description,
            url = excluded.url,
            is_active = 1,
            updated_at = excluded.updated_at,
            published_at = COALESCE(excluded.published_at, listings.published_at)
        """,
        (
            avito_id,
            deal_type,
            card.get("title") or "",
            card.get("address") or "",
            card.get("district"),
            card.get("seller_type"),
            card.get("area"),
            json.dumps(card.get("params") or {}, ensure_ascii=False),
            card.get("description") or "",
            url,
            now,
            card.get("published_at"),
        ),
    )


def save_price_events(
    conn,
    avito_id: str,
    history: list[dict],
    current_price: int | None,
    last_price: int | None,
    area_m2: float | None = None,
    current_price_per_m2: int | None = None,
) -> None:
    now = datetime.now().isoformat(timespec="seconds")
    today = date.today().isoformat()

    for record in history:
        price_per_m2 = record.get("price_per_m2")
        if price_per_m2 is None:
            price_per_m2 = calc_price_per_m2(record.get("price"), area_m2)
        conn.execute(
            """
            INSERT OR IGNORE INTO price_events
                (avito_id, event_date, price, price_per_m2, price_diff, event_type, scraped_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                avito_id,
                record["date"],
                record["price"],
                price_per_m2,
                record.get("diff", 0),
                record["event_type"],
                now,
            ),
        )

    if current_price is not None:
        diff = 0 if last_price is None else current_price - last_price
        if current_price_per_m2 is None:
            current_price_per_m2 = calc_price_per_m2(current_price, area_m2)
        conn.execute(
            """
            INSERT OR IGNORE INTO price_events
                (avito_id, event_date, price, price_per_m2, price_diff, event_type, scraped_at)
            VALUES (?, ?, ?, ?, ?, 'snapshot', ?)
            """,
            (avito_id, today, current_price, current_price_per_m2, diff, now),
        )


def process_item(page, conn, deal_type: str, item: dict) -> None:
    avito_id = item["avito_id"]
    current_price = item["price"]
    last_price = get_last_price(conn, avito_id)

    row_meta = conn.execute("SELECT published_at, title FROM listings WHERE avito_id = ?", (avito_id,)).fetchone()
    need_backfill = (row_meta is None) or (not row_meta[0]) or ("не загрузилась" in (row_meta[1] or "").lower())

    # Умный заход: карточку открываем для новых, изменивших цену или без даты публикации.
    if last_price is not None and current_price is not None and last_price == current_price and not need_backfill:
        conn.execute(
            """
            UPDATE listings SET
                is_active = 1,
                url = ?,
                address = CASE WHEN address IS NULL OR address = '' THEN ? ELSE address END,
                district = COALESCE(district, ?),
                updated_at = ?
            WHERE avito_id = ?
            """,
            (
                item["url"],
                item.get("address") or "",
                item.get("district"),
                datetime.now().isoformat(timespec="seconds"),
                avito_id,
            ),
        )
        print(f"    = {avito_id}: цена не изменилась ({current_price} ₽) | район: {item.get('district')}")
        return

    if not item["url"]:
        print(f"    ! {avito_id}: не удалось получить ссылку — пропуск")
        return

    reason = "новое" if last_price is None else ("дозагрузка даты" if last_price == current_price else f"цена {last_price} -> {current_price}")
    print(f"    + {avito_id}: {reason} — открываем карточку")

    card = scrape_card(page, item["url"], current_price, avito_id=avito_id)
    if card is None:
        return

    if not card.get("address") and item.get("address"):
        card["address"] = item["address"]
    if not card.get("district") and item.get("district"):
        card["district"] = item["district"]

    upsert_listing(conn, avito_id, deal_type, item["url"], card)
    save_price_events(
        conn,
        avito_id,
        card["history"],
        card["price"],
        last_price,
        area_m2=card.get("area"),
        current_price_per_m2=card.get("price_per_m2"),
    )
    print(
        f"      цена: {card['price']} ₽ | за м²: {card.get('price_per_m2')} | "
        f"площадь: {card['area']} | район: {card.get('district')} | "
        f"продавец: {card.get('seller_type')} | "
        f"дата: {card.get('published_at')} | история: {len(card['history'])} записей"
    )


# --------------------------------------------------------------------------
# Основной цикл
# --------------------------------------------------------------------------


def is_search_url(url: str) -> bool:
    if not url or "ВСТАВИТЬ" in url.upper():
        return False
    stripped = url.strip().rstrip("/").lower()
    return stripped not in {
        "https://avito.ru",
        "http://avito.ru",
        "https://www.avito.ru",
        "http://www.avito.ru",
    }


def run_category(page, conn, deal_type: str, base_url: str) -> None:
    print(f"\n=== Категория '{deal_type}': {base_url}")
    items: list[dict] = []
    seen: set[str] = set()
    page_number = 1
    total_expected: int | None = None

    while True:
        page_url = build_page_url(base_url, page_number)
        print(f"  [поиск] страница {page_number}")
        page_items = parse_search_page(page, page_url)
        if page_number == 1 and total_expected is None:
            try:
                cnt_loc = page.locator('[data-marker="page-title/count"]')
                if cnt_loc.count() > 0:
                    digits = re.sub(r"\D", "", cnt_loc.first.inner_text())
                    if digits:
                        total_expected = int(digits)
                        print(f"  [поиск] всего по фильтру в регионе: {total_expected}")
            except Exception:
                pass
        if not page_items:
            print("  [поиск] карточек нет (или «Ничего не найдено») — конец пагинации")
            break

        fresh = 0
        ekb_on_page = 0
        for item in page_items:
            if not item.get("url") or "/ekaterinburg/" not in item["url"]:
                continue
            ekb_on_page += 1
            if item["avito_id"] in seen:
                continue
            seen.add(item["avito_id"])
            items.append(item)
            fresh += 1

        print(f"  [поиск] карточек на странице: {len(page_items)}, по Екатеринбургу: {ekb_on_page}, новых: {fresh}")
        if fresh == 0 or ekb_on_page < 50:
            print("  [поиск] достигнут конец выдачи Екатеринбурга — останавливаемся")
            break

        page_number += 1
        delay = random.uniform(*PAGE_DELAY)
        page.wait_for_timeout(delay * 1000)

    print(f"  [итог] собрано объявлений: {len(items)}")
    mark_inactive(conn, deal_type, seen)
    conn.commit()

    for index, item in enumerate(items):
        if index > 0:
            delay = random.uniform(*CARD_DELAY)
            page.wait_for_timeout(delay * 1000)
        try:
            process_item(page, conn, deal_type, item)
        except Exception as error:
            print(f"    ! ошибка на {item['avito_id']}: {error}")
        conn.commit()


def main() -> None:
    requested = [arg.strip().lower() for arg in sys.argv[1:]]
    targets = [
        (deal_type, url)
        for deal_type, url in config.URLS.items()
        if not requested or deal_type in requested
    ]
    if not targets:
        print(f"Нет категорий для запуска. Доступно: {', '.join(config.URLS)}")
        return

    conn = init_db(config.DB_PATH)
    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(
            user_data_dir=config.PROFILE_DIR,
            headless=False,
            args=["--disable-blink-features=AutomationControlled"],
            viewport={"width": 1366, "height": 900},
            locale="ru-RU",
            timezone_id="Asia/Yekaterinburg",
        )
        page = context.pages[0] if context.pages else context.new_page()
        try:
            for deal_type, base_url in targets:
                if not is_search_url(base_url):
                    print(
                        f"[!] Категория '{deal_type}' пропущена: в config.URLS заглушка "
                        f"({base_url!r}). Вставьте ссылку на выдачу поиска Авито."
                    )
                    continue
                run_category(page, conn, deal_type, base_url)
        except KeyboardInterrupt:
            print("\n[!] Прервано пользователем")
        finally:
            conn.commit()
            conn.close()
            context.close()
            print("\nГотово. База:", config.DB_PATH)


if __name__ == "__main__":
    main()
