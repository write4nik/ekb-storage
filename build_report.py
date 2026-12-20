import sqlite3, json, statistics, webbrowser, os, re
from datetime import datetime

DB_PATH = "avito_storage.db"
OUT_HTML = "report.html"

STREET_TO_DISTRICT = [
    (["космонавтов", "орджоникидзе", "партсъезда", "баумана", "фрезеровщиков", "стачек", "машиностроителей", "индустрии"], "Уралмаш / Эльмаш"),
    (["бебеля", "таватуйская", "пехотинцев", "колмогорова", "ольховская", "расточная"], "Железнодорожный / Заречный"),
    (["репина", "токарей", "татищева", "крауля", "начдива васильева", "викулова", "заводская", "посадская"], "Верх-Исетский (ВИЗ)"),
    (["ландау", "краснолесья", "савкова", "геннина", "парина", "сахарова", "рябинина", "шаманова", "мехренцева", "амундсена"], "Академический"),
    (["гагарина", "шадринский", "уральская", "блюхера", "майская", "советская", "сулимова", "учителей", "пионеров", "мира", "комсомольская"], "Пионерский / Втузгородок"),
    (["уктусская", "громова", "машинная", "щорса", "шаумяна", "белинского", "8 марта", "сурикова", "авиационная", "циалковского", "степана разина"], "Автовокзал / Юг-Центр"),
    (["шатурская", "походная", "родонитовая", "крестинского", "шварца", "самоцветный", "павлодарская", "щербакова"], "Ботаника / Уктус"),
    (["газорезчиков", "титова", "патриса лумумбы", "ферганская", "агрономическая"], "Вторчермет"),
    (["новосинарский", "экспо"], "Новокольцовский"),
    (["радищева", "куйбышева", "красноармейская", "олимпийская", "печёрская", "печерская", "челюскинцев", "малышева", "ленина", "хохрякова", "шейкмана"], "Центр"),
    (["зои пушкаревой", "сибирский тракт", "яламова", "луначарского", "восточная", "тверитина", "ткачей"], "Октябрьский / Парковый"),
]

def resolve_district(address: str, raw_district: str, desc: str) -> str:
    text_addr = f"{address} {desc}".lower()
    for keys, dist_name in STREET_TO_DISTRICT:
        if any(k in text_addr for k in keys):
            return dist_name
    rd = (raw_district or "").strip()
    if rd.startswith("р-н "):
        name = rd.replace("р-н ", "").strip()
        return "Верх-Исетский (ВИЗ)" if "верх-исет" in name.lower() else name
    return "Прочие районы Екб"

def normalize_street(address: str) -> str:
    if not address:
        return "Адрес не указан"
    s = re.sub(r"^(свердловская область|г\.?\s*екатеринбург)[,\s]*", "", address.strip(), flags=re.I)
    return s.strip() or "Адрес не указан"

from db import init_db
conn = init_db(DB_PATH)
conn.row_factory = sqlite3.Row
cur = conn.cursor()

rows = cur.execute("""
    SELECT l.*,
           (SELECT price FROM price_events WHERE avito_id = l.avito_id ORDER BY event_date DESC, id DESC LIMIT 1) AS cur_price,
           (SELECT price_per_m2 FROM price_events WHERE avito_id = l.avito_id ORDER BY event_date DESC, id DESC LIMIT 1) AS cur_ppm2,
           (SELECT price FROM price_events WHERE avito_id = l.avito_id ORDER BY event_date ASC, id ASC LIMIT 1) AS first_price,
           (SELECT event_date FROM price_events WHERE avito_id = l.avito_id ORDER BY event_date ASC, id ASC LIMIT 1) AS pub_date,
           (SELECT event_date FROM price_events WHERE avito_id = l.avito_id AND event_type = 'price_change' ORDER BY event_date DESC, id DESC LIMIT 1) AS last_chg_date
    FROM listings l WHERE l.is_active = 1
""").fetchall()
now = datetime.now()
items = []
for r in rows:
    d = dict(r)
    title, addr, desc = d["title"] or "", d["address"] or "", d["description"] or ""
    if "берёзовский" in addr.lower() or "березовский" in addr.lower() or "не загрузилась" in title.lower():
        continue
    p, area = d["cur_price"] or 0, d["area_m2"] or 0
    if p <= 0 or area <= 0:
        continue
    ppm2 = d["cur_ppm2"] or round(p / area)
    if d["deal_type"] == "sale" and (ppm2 < 65000 or p < 150000):
        continue
    if d["deal_type"] == "rent" and (p < 1500 or area > 8.5):
        continue

    fp = d["first_price"] or p
    drop = fp - p if fp > p else 0
    drop_pct = round((drop / fp) * 100, 1) if fp > 0 and drop > 0 else 0
    candidates = [x[:10] for x in (d.get("published_at"), d.get("pub_date")) if x]
    real_pub = min(candidates) if candidates else ""
    days_on = 0
    if real_pub:
        try:
            days_on = max(0, (now - datetime.strptime(real_pub, "%Y-%m-%d")).days)
        except Exception:
            pass

    low_desc = f"{title} {desc}".lower()
    tags = []
    if any(w in low_desc for w in ["24/7", "круглосуточ", "любое время"]): tags.append("24/7")
    if any(w in low_desc for w in ["стеллаж", "полк"]): tags.append("Стеллажи")
    if "сух" in low_desc: tags.append("Сухая")
    if any(w in low_desc for w in ["тепл", "тёпл", "отопл"]): tags.append("Тёплая")
    if any(w in low_desc for w in ["паркинг", "машин", "заезд", "разгруз"]): tags.append("Подъезд авто")
    if any(w in low_desc for w in ["розетк", "электр"]): tags.append("Электричество")

    items.append({
        "id": d["avito_id"], "deal": d["deal_type"], "title": title,
        "street": normalize_street(addr), "district": resolve_district(addr, d["district"], desc),
        "area": round(area, 2), "price": p, "first_price": fp, "ppm2": ppm2,
        "drop": drop, "drop_pct": drop_pct, "days": days_on,
        "added_date": real_pub,
        "is_new": (bool(real_pub) and days_on <= 3),
        "is_fresh_drop": (drop > 0 and d.get("last_chg_date") and (now - datetime.strptime(d["last_chg_date"][:10], "%Y-%m-%d")).days <= 3),
        "seller": d["seller_type"] or "Не указан", "tags": tags,
        "desc": desc[:240].replace("\n", " "), "url": d["url"] or "#"
    })

seen_clones = set()
for x in items:
    key = (x["deal"], x["street"].lower(), x["price"], x["area"], x["seller"])
    if x["seller"] != "Частное лицо" and key in seen_clones:
        x["is_clone"] = True
    else:
        x["is_clone"] = False
        if x["seller"] != "Частное лицо":
            seen_clones.add(key)

sales = [x for x in items if x["deal"] == "sale"]
rents = [x for x in items if x["deal"] == "rent"]
sales_unique = [x for x in sales if not x["is_clone"]]

global_rent_m2 = round(statistics.median([x["ppm2"] for x in rents])) if rents else 1150
rent_m2_by_dist = {d: round(statistics.median([x["ppm2"] for x in rents if x["district"] == d])) for d in set(x["district"] for x in rents)}
rent_m2_by_street = {st: round(statistics.median([x["ppm2"] for x in rents if x["street"] == st])) for st in set(x["street"] for x in rents)}

for x in items:
    if x["deal"] == "sale":
        if x["street"] in rent_m2_by_street:
            est_r_m2, est_src = rent_m2_by_street[x["street"]], "по этому ЖК"
        elif x["district"] in rent_m2_by_dist:
            est_r_m2, est_src = rent_m2_by_dist[x["district"]], "по району"
        else:
            est_r_m2, est_src = global_rent_m2, "по городу"
        est_rent = round(est_r_m2 * x["area"])
        net_year = max(0, est_rent * 0.90 - 350) * 12
        x["est_rent"] = est_rent
        x["est_src"] = est_src
        x["gross_yld"] = round((est_rent * 12 / x["price"]) * 100, 1)
        x["net_yld"] = round((net_year / x["price"]) * 100, 1)
        x["payback"] = round(x["price"] / net_year, 1) if net_year > 0 else 99.0
    else:
        x["est_rent"], x["est_src"], x["gross_yld"], x["net_yld"], x["payback"] = x["price"], "факт", 0, 0, 0
def calc_kpi(lst):
    if not lst: return {"cnt": 0, "med_p": 0, "avg_p": 0, "med_m2": 0, "avg_m2": 0, "avg_a": 0}
    return {
        "cnt": len(lst),
        "med_p": round(statistics.median([x["price"] for x in lst])),
        "avg_p": round(statistics.mean([x["price"] for x in lst])),
        "med_m2": round(statistics.median([x["ppm2"] for x in lst])),
        "avg_m2": round(statistics.mean([x["ppm2"] for x in lst])),
        "avg_a": round(statistics.mean([x["area"] for x in lst]), 1),
    }

dist_stats = []
for d in sorted(set(x["district"] for x in items)):
    ds = [x for x in sales_unique if x["district"] == d]
    dr = [x for x in rents if x["district"] == d]
    ds_priv = [x for x in ds if x["seller"] == "Частное лицо"]
    s_m2 = round(statistics.median([x["ppm2"] for x in ds])) if ds else 0
    r_m2 = round(statistics.median([x["ppm2"] for x in dr])) if dr else 0
    g_yld = round((r_m2 * 12 / s_m2) * 100, 1) if s_m2 > 0 and r_m2 > 0 else 0
    if s_m2 > 0 and r_m2 > 0:
        net_y = max(0, (r_m2 * 3.5 * 0.90 - 350)) * 12
        n_yld = round((net_y / (s_m2 * 3.5)) * 100, 1)
        p_yrs = round((s_m2 * 3.5) / net_y, 1) if net_y > 0 else 0
    else:
        n_yld, p_yrs = 0, 0
    dist_stats.append({
        "district": d, "s_cnt": len(ds),
        "s_med_p": round(statistics.median([x["price"] for x in ds])) if ds else 0,
        "s_med_m2": s_m2,
        "s_priv_m2": round(statistics.median([x["ppm2"] for x in ds_priv])) if ds_priv else 0,
        "r_cnt": len(dr),
        "r_med_p": round(statistics.median([x["price"] for x in dr])) if dr else 0,
        "r_med_m2": r_m2, "g_yld": g_yld, "n_yld": n_yld, "p_yrs": p_yrs
    })
dist_stats.sort(key=lambda x: (x["n_yld"], x["s_cnt"] + x["r_cnt"]), reverse=True)

streets_map = {}
for x in items:
    if x["street"] != "Адрес не указан":
        streets_map.setdefault(x["street"], {"district": x["district"], "sale": [], "rent": []})[x["deal"]].append(x)

jk_stats = []
for st, grp in streets_map.items():
    ds = [x for x in grp["sale"] if not x["is_clone"]]
    dr = grp["rent"]
    if len(grp["sale"]) + len(dr) < 2: continue
    s_m2 = round(statistics.median([x["ppm2"] for x in ds])) if ds else 0
    r_m2 = round(statistics.median([x["ppm2"] for x in dr])) if dr else 0
    if s_m2 > 0 and r_m2 > 0:
        net_y = max(0, (r_m2 * 3.5 * 0.90 - 350)) * 12
        n_yld = round((net_y / (s_m2 * 3.5)) * 100, 1)
        p_yrs = round((s_m2 * 3.5) / net_y, 1) if net_y > 0 else 0
    else:
        n_yld, p_yrs = 0, 0
    jk_stats.append({
        "street": st, "district": grp["district"], "s_cnt": len(ds), "s_total": len(grp["sale"]),
        "s_med_p": round(statistics.median([x["price"] for x in ds])) if ds else 0, "s_med_m2": s_m2,
        "r_cnt": len(dr), "r_med_p": round(statistics.median([x["price"] for x in dr])) if dr else 0,
        "r_med_m2": r_m2, "n_yld": n_yld, "p_yrs": p_yrs
    })
jk_stats.sort(key=lambda x: (x["n_yld"], x["s_total"] + x["r_cnt"]), reverse=True)

payload_json = json.dumps({
    "updated": now.strftime("%d.%m.%Y %H:%M"),
    "total_raw": len(items),
    "kpi_sale": calc_kpi(sales_unique),
    "kpi_rent": calc_kpi(rents),
    "dist_stats": dist_stats,
    "jk_stats": jk_stats,
    "items": items
}, ensure_ascii=False)
html_part1 = """<!DOCTYPE html><html lang="ru"><head><meta charset="utf-8"><meta name="robots" content="noindex, nofollow, noarchive, nosnippet"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Инвест-анализ кладовых Екатеринбурга</title>
<style>
  :root{--bg:#f4f6f9;--card:#fff;--ink:#0f172a;--muted:#64748b;--line:#e2e8f0;--sale:#2563eb;--rent:#059669;--star:#eab308;}
  *{box-sizing:border-box}body{margin:0;padding:20px 14px 50px;background:var(--bg);color:var(--ink);font:13.5px/1.45 -apple-system,Segoe UI,Roboto,sans-serif}
  .wrap{max-width:1300px;margin:0 auto}h1{font-size:23px;margin:0 0 4px}h2{font-size:17px;margin:28px 0 10px}h2 span{font-size:12.5px;font-weight:400;color:var(--muted)}
  .panel{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:15px;margin-bottom:14px;box-shadow:0 1px 2px rgba(0,0,0,.04)}
  .g4{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px;margin-bottom:14px}
  .kpi{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 14px}.kpi .l{font-size:11px;text-transform:uppercase;color:var(--muted);font-weight:600}.kpi .v{font-size:20px;font-weight:700;margin:3px 0}.kpi .h{font-size:12px;color:var(--muted)}
  .calc{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;align-items:end}
  .calc label{display:block;font-size:11.5px;font-weight:600;color:var(--muted);margin-bottom:3px}.calc input{width:100%;padding:7px 9px;border:1px solid var(--line);border-radius:7px;font:inherit}
  .calc-out{background:#f8fafc;border:1px solid var(--line);border-radius:8px;padding:8px 11px;font-size:12.5px}.calc-out b{color:var(--rent);font-size:14px}
  table{width:100%;border-collapse:collapse;font-size:12.5px}th,td{padding:7px 9px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
  th{background:#f8fafc;font-size:11px;text-transform:uppercase;color:var(--muted);position:sticky;top:0;z-index:1}th.sort{cursor:pointer}th.sort:hover{background:#eef2f6}
  td.num,th.num{text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}
  .cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(315px,1fr));gap:11px}
  .card{background:var(--card);border:1px solid var(--line);border-radius:11px;padding:13px;display:flex;flex-direction:column;gap:5px}
  .c-top{display:flex;justify-content:space-between;align-items:center}.c-price{font-size:17px;font-weight:700}.c-addr{font-weight:600}.c-meta{font-size:12px;color:var(--muted)}.c-desc{font-size:11.5px;color:#475569}
  .c-foot{margin-top:auto;padding-top:6px;border-top:1px solid #f1f5f9;display:flex;justify-content:space-between;font-size:12px}.c-foot a{color:var(--sale);font-weight:600;text-decoration:none}
  .inv-box{background:#f0fdf4;border:1px solid #bbf7d0;color:#166534;padding:5px 8px;border-radius:7px;font-size:12px;font-weight:600}
  .tag{display:inline-block;padding:1px 6px;border-radius:5px;font-size:10.5px;background:#eef2ff;color:#3730a3;margin:2px 4px 0 0}
  .badge{display:inline-block;padding:1px 5px;border-radius:4px;font-size:10.5px;background:#f1f5f9;color:var(--muted);margin-left:4px}
  .good{color:#059669;font-weight:700}.mid{color:#d97706;font-weight:700}.bad{color:#64748b}
  .star{background:none;border:none;font-size:17px;cursor:pointer;color:#cbd5e1;padding:0}.star.on{color:var(--star)}
  .filters{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:10px}
  .filters input[type=search],.filters select{padding:6px 9px;border:1px solid var(--line);border-radius:7px;font:inherit;background:#fff}.filters input[type=search]{min-width:200px;flex:1}
  .chk{display:inline-flex;align-items:center;gap:4px;font-size:12px;background:#f8fafc;padding:5px 9px;border:1px solid var(--line);border-radius:7px;cursor:pointer}
  .scroll{max-height:660px;overflow:auto;border:1px solid var(--line);border-radius:9px}
  .hist-g{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:14px}
  .h-r{display:flex;align-items:center;gap:8px;margin-bottom:6px;font-size:12px}.h-l{width:118px;color:var(--muted)}
  .h-b{flex:1;background:#f1f5f9;height:15px;border-radius:4px;overflow:hidden}.h-f{height:100%;background:var(--sale)}.h-f.r{background:var(--rent)}.h-f.y{background:#d97706}
  .h-c{width:46px;text-align:right;font-weight:600}
  .ibadge{display:inline-block;padding:2px 7px;border-radius:5px;font-size:11px;font-weight:700;margin:2px 4px 2px 0}
  .ibadge.hot{background:#dcfce7;color:#15803d}.ibadge.jk{background:#dbeafe;color:#1d4ed8}.ibadge.bargain{background:#fef3c7;color:#b45309}.ibadge.new{background:#f3e8ff;color:#7e22ce}
</style></head><body><div class="wrap">
  <h1>Инвест-анализ кладовых Екатеринбурга (Авито)</h1>
  <div id="sub" style="color:var(--muted);font-size:12.5px;margin-bottom:14px"></div>
  <div class="panel">
    <div style="font-weight:700;margin-bottom:8px">Калькулятор инвестора (сравнение со ставкой вклада)</div>
    <div class="calc">
      <div><label>Цена покупки (₽)</label><input type="number" id="cP" value="400000" step="10000"></div>
      <div><label>Аренда (₽/мес)</label><input type="number" id="cR" value="5000" step="200"></div>
      <div><label>КУ (₽/мес)</label><input type="number" id="cK" value="350" step="50"></div>
      <div><label>Порог вклада (% год.)</label><input type="number" id="cB" value="13" step="0.5"></div>
      <div class="calc-out" id="cOut"></div>
    </div>
  </div>
  <div class="g4" id="kpiBox"></div>
  <h2>0. Свежие новинки и изменения цен <span>добавлены в базу или подешевели за последние 3 дня</span></h2>
  <div class="cards" id="freshBox"></div>
  <div class="panel hist-g" id="histBox"></div>
  <h2>1. Срез по районам Екатеринбурга <span>чистая доходность (после КУ 350 ₽/мес и 10% на простой/налог) и окупаемость</span></h2>
  <div class="panel" style="overflow-x:auto"><table><thead><tr><th>Район</th><th class="num">Продаж</th><th class="num">Медиана лота</th><th class="num">Покупка ₽/м²</th><th class="num">Частники ₽/м²</th><th class="num">Аренд</th><th class="num">Аренда ₽/мес</th><th class="num">Аренда ₽/м²</th><th class="num">Валовая %</th><th class="num">Чистая %</th><th class="num">Окупаемость</th></tr></thead><tbody id="dBody"></tbody></table></div>
  <h2>2. Рейтинг конкретных домов и ЖК <span>прямое сравнение покупки и аренды в одном доме</span></h2>
  <div class="panel" style="overflow-x:auto"><table><thead><tr><th>Адрес / ЖК</th><th>Район</th><th class="num">Продаж (уник/всего)</th><th class="num">Медиана лота</th><th class="num">Покупка ₽/м²</th><th class="num">Аренд</th><th class="num">Аренда ₽/мес</th><th class="num">Чистая %</th><th class="num">Окупаемость</th></tr></thead><tbody id="jBody"></tbody></table></div>
  <h2>3. Топ-12 лучших лотов под сдачу <span>максимальная чистая доходность (% годовых) по прогнозу аренды</span></h2>
  <div class="cards" id="topInv"></div>
  <h2>4. Топ-12 самых дешёвых покупок за м² <span>уникальные лоты от 2 м²</span></h2>
  <div class="cards" id="topCheap"></div>
  <h2>5. Топ-12 максимальных снижений цены <span>торг и скидки продавцов</span></h2>
  <div class="cards" id="topDrop"></div>
  <h2>6. Все объявления <span id="cntLbl"></span></h2>
  <div class="panel">
    <div class="filters">
      <input type="search" id="q" placeholder="Поиск по улице, ЖК, описанию...">
      <select id="fDeal"><option value="">Все сделки</option><option value="sale">Продажа</option><option value="rent">Аренда</option></select>
      <select id="fDist"><option value="">Все районы</option></select>
      <select id="fSell"><option value="">Все продавцы</option><option value="Частное лицо">Частное лицо</option><option value="Компания">Компания</option></select>
      <input type="number" id="fPMin" placeholder="Цена от, ₽" style="width:115px;padding:6px 8px;border:1px solid var(--line);border-radius:7px;font:inherit">
      <input type="number" id="fPMax" placeholder="Цена до, ₽" style="width:115px;padding:6px 8px;border:1px solid var(--line);border-radius:7px;font:inherit">
      <input type="number" id="fM2Max" placeholder="₽/м² до" style="width:105px;padding:6px 8px;border:1px solid var(--line);border-radius:7px;font:inherit">
      <label class="chk"><input type="checkbox" id="fNoCl" checked> Без клонов</label>
      <label class="chk"><input type="checkbox" id="fNew"> 🆕 Только свежие (&le;3 дн.)</label>
      <label class="chk"><input type="checkbox" id="fHot"> 🔥 Выгодные (&ge;11% год.)</label>
      <label class="chk"><input type="checkbox" id="fDrp"> Со скидкой</label>
      <label class="chk"><input type="checkbox" id="fOld"> ⏳ Висяки (&gt;30 дн.)</label>
      <label class="chk"><input type="checkbox" id="fFav"> Избранное ★ (<span id="favCnt">0</span>)</label>
      <button id="btnRst" style="padding:6px 11px;border:1px solid var(--line);border-radius:7px;background:#fff;cursor:pointer">Сброс</button>
    </div>
    <div class="scroll"><table id="tbl"><thead><tr>
      <th>★</th><th>Сделка</th><th>Улица и название</th><th>Район</th><th>Продавец</th>
      <th class="num sort" data-k="area">м² ↕</th><th class="num sort" data-k="price">Цена ↕</th><th class="num sort" data-k="ppm2">₽/м² ↕</th>
      <th class="num sort" data-k="est_rent">Аренда/прогноз ↕</th><th class="num sort" data-k="net_yld">Чистая % ↕</th><th class="num sort" data-k="payback">Лет ↕</th>
      <th class="num sort" data-k="drop_pct">Скидка ↕</th><th class="num sort" data-k="days">Висит (дн.) ↕</th><th>Ссылка</th>
    </tr></thead><tbody id="tBody"></tbody></table></div>
  </div>
</div>
"""
html_part2 = """<script>
const D = __DATA__, FK = 'ekb_inv_favs';
let favs = new Set(JSON.parse(localStorage.getItem(FK)||'[]'));
const fmt = n => n ? Math.round(n).toLocaleString('ru-RU') : '—';
const yCls = y => y >= 11 ? 'good' : (y >= 8.5 ? 'mid' : 'bad');
document.getElementById('sub').textContent = `Срез: ${D.updated} · Очищенных лотов: ${D.total_raw}`;

function uCalc(){
  const p=+cP.value||0, r=+cR.value||0, k=+cK.value||0, b=+cB.value||0;
  const nm = Math.max(0, r*0.9 - k), ny = nm*12, yld = p>0 ? (ny/p*100) : 0, yrs = ny>0 ? (p/ny).toFixed(1) : '∞';
  const diff = (yld - b).toFixed(1);
  cOut.innerHTML = `Чистыми: <b>${fmt(nm)} ₽/мес</b> · Доходность: <b>${yld.toFixed(1)}%</b> (${diff>=0?'+':''}${diff}% к вкладу) · Окупаемость: <b>${yrs} лет</b>`;
}
['cP','cR','cK','cB'].forEach(i=>document.getElementById(i).addEventListener('input',uCalc)); uCalc();

const ks=D.kpi_sale, kr=D.kpi_rent;
kpiBox.innerHTML = `
  <div class="kpi"><div class="l">Продажа — Медиана лота</div><div class="v">${fmt(ks.med_p)} ₽</div><div class="h">Уник: ${ks.cnt} · Ср: ${fmt(ks.avg_p)} ₽</div></div>
  <div class="kpi"><div class="l">Продажа — Медиана ₽/м²</div><div class="v">${fmt(ks.med_m2)} ₽/м²</div><div class="h">Ср: ${fmt(ks.avg_m2)} ₽/м² · Площадь: ${ks.avg_a} м²</div></div>
  <div class="kpi"><div class="l">Аренда — Медиана ставки</div><div class="v">${fmt(kr.med_p)} ₽/мес</div><div class="h">Лотов: ${kr.cnt} · Ср: ${fmt(kr.avg_p)} ₽/мес</div></div>
  <div class="kpi"><div class="l">Аренда — Медиана ₽/м²</div><div class="v">${fmt(kr.med_m2)} ₽/м²</div><div class="h">Ср: ${fmt(kr.avg_m2)} ₽/м² · Площадь: ${kr.avg_a} м²</div></div>`;

dBody.innerHTML = D.dist_stats.map(r=>`<tr><td><b>${r.district}</b></td><td class="num">${r.s_cnt}</td><td class="num">${fmt(r.s_med_p)} ₽</td><td class="num">${fmt(r.s_med_m2)} ₽</td><td class="num">${fmt(r.s_priv_m2)} ₽</td><td class="num">${r.r_cnt}</td><td class="num">${fmt(r.r_med_p)} ₽</td><td class="num">${fmt(r.r_med_m2)} ₽</td><td class="num">${r.g_yld?r.g_yld+'%':'—'}</td><td class="num ${yCls(r.n_yld)}">${r.n_yld?r.n_yld+'%':'—'}</td><td class="num">${r.p_yrs?r.p_yrs+' л.':'—'}</td></tr>`).join('');
jBody.innerHTML = D.jk_stats.map(r=>`<tr><td><b>${r.street}</b></td><td>${r.district}</td><td class="num">${r.s_cnt} / ${r.s_total}</td><td class="num">${fmt(r.s_med_p)} ₽</td><td class="num">${fmt(r.s_med_m2)} ₽</td><td class="num">${r.r_cnt}</td><td class="num">${fmt(r.r_med_p)} ₽</td><td class="num ${yCls(r.n_yld)}">${r.n_yld?r.n_yld+'%':'—'}</td><td class="num">${r.p_yrs?r.p_yrs+' л.':'—'}</td></tr>`).join('');

function card(x){
  const dr = x.drop>0 ? `<span class="good">−${fmt(x.drop)} ₽ (−${x.drop_pct}%)</span>` : '';
  const inv = x.deal==='sale' ? `<div class="inv-box">Прогноз аренды (${x.est_src}): ~${fmt(x.est_rent)} ₽/мес · Чистая: ${x.net_yld}% год. · Окупаемость: ${x.payback} л.</div>` : '';
  return `<div class="card"><div class="c-top"><div class="c-price">${fmt(x.price)} ₽</div><div>${dr} <button class="star ${favs.has(x.id)?'on':''}" data-id="${x.id}">★</button></div></div>
  <div class="c-addr">${x.street}</div><div class="c-meta"><b>${x.district}</b> · ${x.area} м² · ${fmt(x.ppm2)} ₽/м² · ${x.seller} · ${x.days} дн.</div>
  ${inv}<div>${invMarks(x)}${x.tags.map(t=>`<span class="tag">${t}</span>`).join('')}</div><div class="c-desc">${x.desc}</div>
  <div class="c-foot"><a href="${x.url}" target="_blank">Открыть на Авито →</a><span style="color:var(--muted)">ID ${x.id}</span></div></div>`;
}
const freshList = D.items.filter(x=>!x.is_clone && (x.is_new || x.is_fresh_drop));
freshBox.innerHTML = freshList.length ? freshList.slice(0,12).map(card).join('') : '<div class="panel" style="color:var(--muted)">За последние 3 дня новых уникальных лотов или свежих скидок пока не зафиксировано.</div>';
const sUniq = D.items.filter(x=>x.deal==='sale' && !x.is_clone);
const rAll = D.items.filter(x=>x.deal==='rent');
function mHist(t, bins, cls){
  const mx = Math.max(...bins.map(b=>b[1]), 1);
  return `<div><div style="font-weight:700;margin-bottom:7px;font-size:12.5px">${t}</div>` + bins.map(([l,c]) =>
    `<div class="h-r"><div class="h-l">${l}</div><div class="h-b"><div class="h-f ${cls}" style="width:${(c/mx*100).toFixed(0)}%"></div></div><div class="h-c">${c} шт.</div></div>`
  ).join('') + `</div>`;
}
histBox.innerHTML =
  mHist('Покупка: цена за м²', [
    ['до 100 тыс.', sUniq.filter(x=>x.ppm2<100000).length],
    ['100–125 тыс.', sUniq.filter(x=>x.ppm2>=100000 && x.ppm2<=125000).length],
    ['125–155 тыс.', sUniq.filter(x=>x.ppm2>125000 && x.ppm2<=155000).length],
    ['свыше 155 тыс.', sUniq.filter(x=>x.ppm2>155000).length],
  ], '') +
  mHist('Аренда: ставка ₽/мес', [
    ['1 500–3 500 ₽', rAll.filter(x=>x.price<=3500).length],
    ['3 500–4 800 ₽', rAll.filter(x=>x.price>3500 && x.price<=4800).length],
    ['4 800–6 000 ₽', rAll.filter(x=>x.price>4800 && x.price<=6000).length],
    ['свыше 6 000 ₽', rAll.filter(x=>x.price>6000).length],
  ], 'r') +
  mHist('Инвест: чистая доходность', [
    ['12%+ (выше вклада)', sUniq.filter(x=>x.net_yld>=12).length],
    ['10–12% (норма)', sUniq.filter(x=>x.net_yld>=10 && x.net_yld<12).length],
    ['8–10% (умеренно)', sUniq.filter(x=>x.net_yld>=8 && x.net_yld<10).length],
    ['до 8% (перегрето)', sUniq.filter(x=>x.net_yld>0 && x.net_yld<8).length],
  ], 'y');

function invMarks(x){
  if(x.deal!=='sale') return '';
  let m = [];
  if(x.is_new) m.push('<span class="ibadge new">🆕 НОВОЕ</span>');
  if(x.is_fresh_drop) m.push('<span class="ibadge hot">⚡ СВЕЖАЯ СКИДКА</span>');
  if(x.net_yld >= 11.5) m.push('<span class="ibadge hot">🔥 Топ доходность</span>');
  if(x.est_src === 'по этому ЖК') m.push('<span class="ibadge jk">🏢 Есть аренда в ЖК</span>');
  if(x.drop_pct >= 8) m.push('<span class="ibadge bargain">📉 Скидка '+x.drop_pct+'%</span>');
  if(x.ppm2 <= 105000) m.push('<span class="ibadge bargain">💎 Дешевле рынка</span>');
  return m.join('');
}
topInv.innerHTML = [...sUniq].filter(x=>x.area>=2).sort((a,b)=>b.net_yld-a.net_yld).slice(0,12).map(card).join('');
topCheap.innerHTML = [...sUniq].filter(x=>x.area>=2).sort((a,b)=>a.ppm2-b.ppm2).slice(0,12).map(card).join('');
topDrop.innerHTML = D.items.filter(x=>x.deal==='sale' && x.drop>0).sort((a,b)=>b.drop_pct-a.drop_pct).slice(0,12).map(card).join('');

[...new Set(D.items.map(x=>x.district))].sort().forEach(d=>{const o=document.createElement('option');o.value=d;o.textContent=d;fDist.appendChild(o);});
let sCol='net_yld', sAsc=false;
function rTbl(){
  const qv=q.value.trim().toLowerCase().replace(/ё/g,'е');
  let lst = D.items.filter(x=>{
    if(fDeal.value && x.deal!==fDeal.value) return false;
    if(fDist.value && x.district!==fDist.value) return false;
    if(fSell.value && x.seller!==fSell.value) return false;
    const pMin = +document.getElementById('fPMin').value || 0;
    const pMax = +document.getElementById('fPMax').value || 0;
    const m2Max = +document.getElementById('fM2Max').value || 0;
    if(pMin > 0 && x.price < pMin) return false;
    if(pMax > 0 && x.price > pMax) return false;
    if(m2Max > 0 && x.ppm2 > m2Max) return false;
    if(fNoCl.checked && x.is_clone) return false;
    if(fNew.checked && !x.is_new && !x.is_fresh_drop) return false;
    if(fHot.checked && (x.deal!=='sale' || x.net_yld<11)) return false;
    if(fDrp.checked && x.drop<=0) return false;
    if(fOld.checked && x.days <= 30) return false;
    if(fFav.checked && !favs.has(x.id)) return false;
    if(qv && !(x.street+' '+x.title+' '+x.desc+' '+x.district).toLowerCase().replace(/ё/g,'е').includes(qv)) return false;
    return true;
  });
  lst.sort((a,b)=>sAsc?(a[sCol]-b[sCol]):(b[sCol]-a[sCol]));
  cntLbl.textContent=`показано ${lst.length} из ${D.items.length}`; favCnt.textContent=favs.size;
  tBody.innerHTML = lst.map(x=>`<tr>
    <td><button class="star ${favs.has(x.id)?'on':''}" data-id="${x.id}">★</button></td>
    <td>${x.deal==='sale'?'Продажа':'Аренда'}</td>
    <td><b>${x.street}</b>${x.is_clone?'<span class="badge">клон</span>':''}${invMarks(x)}<div style="font-size:11.5px;color:var(--muted)">${x.title}</div>${x.tags.map(t=>`<span class="tag">${t}</span>`).join('')}</td>
    <td>${x.district}</td><td>${x.seller}</td>
    <td class="num">${x.area}</td><td class="num"><b>${fmt(x.price)} ₽</b></td><td class="num">${fmt(x.ppm2)} ₽</td>
    <td class="num">${fmt(x.est_rent)} ₽ <span style="font-size:10.5px;color:var(--muted)">(${x.est_src})</span></td>
    <td class="num ${yCls(x.net_yld)}">${x.deal==='sale'?x.net_yld+'%':'—'}</td>
    <td class="num">${x.deal==='sale'?x.payback+' л.':'—'}</td>
    <td class="num">${x.drop>0?'<span class="good">−'+x.drop_pct+'%</span>':'—'}</td>
    <td class="num"><b>${x.days} дн.</b><div style="font-size:10.5px;color:var(--muted)">${x.added_date||'—'}</div></td>
    <td><a href="${x.url}" target="_blank" style="color:var(--sale);font-weight:600;text-decoration:none">Авито</a></td>
  </tr>`).join('');
}
document.addEventListener('click',e=>{if(e.target.classList.contains('star')){const id=e.target.dataset.id;favs.has(id)?favs.delete(id):favs.add(id);localStorage.setItem(FK,JSON.stringify([...favs]));document.querySelectorAll(`.star[data-id="${id}"]`).forEach(b=>b.classList.toggle('on',favs.has(id)));rTbl();}});
document.querySelectorAll('#tbl th.sort').forEach(th=>th.addEventListener('click',()=>{const k=th.dataset.k;if(sCol===k)sAsc=!sAsc;else{sCol=k;sAsc=k==='price'||k==='ppm2'||k==='payback'||k==='days';}rTbl();}));
['q','fDeal','fDist','fSell','fNew','fPMin','fPMax','fM2Max','fNoCl','fHot','fDrp','fOld','fFav'].forEach(i=>{document.getElementById(i).addEventListener('input',rTbl);document.getElementById(i).addEventListener('change',rTbl);});
btnRst.addEventListener('click',()=>{q.value='';fDeal.value='';fDist.value='';fSell.value='';document.getElementById('fPMin').value='';document.getElementById('fPMax').value='';document.getElementById('fM2Max').value='';fNoCl.checked=true;fNew.checked=false;fHot.checked=false;fDrp.checked=false;fOld.checked=false;fFav.checked=false;rTbl();});
rTbl();
</script></body></html>"""

final_html = (html_part1 + html_part2).replace("__DATA__", payload_json)
with open(OUT_HTML, "w", encoding="utf-8") as f:
    f.write(final_html)
print("ГОТОВО: инвест-отчёт report.html собран, размер:", len(final_html), "байт")
webbrowser.open("file://" + os.path.abspath(OUT_HTML))
