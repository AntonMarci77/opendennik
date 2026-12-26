"""Dlhodobý majetok: karta majetku, účtovné odpisy po mesiacoch a daňové odpisy po rokoch (§ 22 až 28 ZDP).

Účtovné odpisy sú vopred rozpísaný plán po mesiacoch (asset_items) a účtujú sa postupne ako splátkové kalendáre:
jeden interný doklad za mesiac, MD 551 / D oprávky. Majetok prevzatý z iného softvéru má dátum prevzatia a stav
oprávok k nemu, takže plán pokračuje od prevzatia a do minulosti sa neúčtuje nič.
Daňové odpisy sa neúčtujú. Počítajú sa po rokoch z daňovej vstupnej ceny (môže sa líšiť od účtovnej) a rozdiel oproti
účtovným odpisom hmotného majetku ide do tabuľky B a riadku 150 alebo 250 priznania DPPO.
Nerieši: technické zhodnotenie, limit 48 000 eur pri osobných automobiloch (§ 17 ods. 34), prenajatý majetok.
"""
from __future__ import annotations

import calendar
import json

from . import db, ledger
from .ledger import r2

DEP_ACCOUNT = {"012": "072", "013": "073", "014": "074", "015": "075", "019": "079",
               "021": "081", "022": "082", "025": "085", "026": "086", "029": "089"}
RULE_DEFAULT = {"roky": {"0": 2, "1": 4, "2": 6, "3": 8, "4": 12, "5": 20, "6": 40}, "zrychlene": {"2": [6, 7], "3": [8, 9]}}
FIELDS = ("inv_no", "name", "kind", "account", "dep_account", "cost_account", "center_id", "date_in", "cost", "acc_months", "acc_start",
          "tax_cost", "tax_group", "tax_method", "tax_share", "tax_pause", "tax_manual", "takeover_date", "acc_dep_before",
          "tax_dep_before", "tax_years_before", "note")


def _period_end(period: str) -> str:
    y, m = int(period[:4]), int(period[5:7])
    return f"{period}-{calendar.monthrange(y, m)[1]:02d}"


def _add(period: str, n: int) -> str:
    y, m = divmod(int(period[:4]) * 12 + int(period[5:7]) - 1 + n, 12)
    return f"{y}-{m + 1:02d}"


def _months(a: str, b: str) -> int:
    """Počet mesiacov od obdobia a po obdobie b vrátane."""
    return (int(b[:4]) - int(a[:4])) * 12 + int(b[5:7]) - int(a[5:7]) + 1


def _load(row: dict) -> dict:
    row["tax_pause"] = json.loads(row.get("tax_pause") or "[]")
    row["tax_manual"] = {int(k): v for k, v in json.loads(row.get("tax_manual") or "{}").items()}
    return row


def rule(date: str) -> dict:
    return db.param("dppo.odpisy", date, RULE_DEFAULT)


# ---------------------------------------------------------------- účtovné odpisy
def acc_plan(a: dict) -> list[tuple[str, float]]:
    """Plán účtovných odpisov [(obdobie RRRR-MM, suma)] od zaradenia, alebo od prevzatia do programu so zvyškom."""
    start = a["date_in"][:7] if (a.get("acc_start") or "same") == "same" else _add(a["date_in"][:7], 1)
    last = _add(start, int(a["acc_months"]) - 1)
    total, first = r2(a["cost"]), start
    if a.get("takeover_date"):
        first = max(start, a["takeover_date"][:7])
        total = r2(a["cost"] - (a.get("acc_dep_before") or 0))
    if a.get("disposal_date"):
        last = min(last, _add(a["disposal_date"][:7], -1))
    n = _months(first, last)
    if total <= 0 or n < 1:
        return [(first, total)] if total > 0 and not a.get("disposal_date") else []
    if a.get("disposal_date"):      # po vyradení ostáva pôvodná mesačná suma, zvyšok ide do zostatkovej ceny
        full_last = _add(start, int(a["acc_months"]) - 1)
        month = r2(total / max(_months(first, full_last), 1))
        return [(_add(first, i), month) for i in range(n)]
    month = r2(total / n)
    return [(_add(first, i), month if i < n - 1 else r2(total - month * (n - 1))) for i in range(n)]


def rebuild_items(asset_id: int) -> None:
    """Prepíše nezaúčtované mesiace plánu; zaúčtované ostávajú a posledný plánovaný mesiac dorovná rozdiel."""
    a = _load(db.one("SELECT * FROM assets WHERE id=?", (asset_id,)))
    posted = {r["period"]: r["amount"] for r in db.q("SELECT period, amount FROM asset_items WHERE asset_id=? AND doc_id IS NOT NULL", (asset_id,))}
    db.run("DELETE FROM asset_items WHERE asset_id=? AND doc_id IS NULL", (asset_id,))
    plan = [(p, amt) for p, amt in acc_plan(a) if p not in posted]
    if plan and not a.get("disposal_date"):
        target = r2(a["cost"] - (a.get("acc_dep_before") or 0) - sum(posted.values()))
        if posted:                  # po zmene plánu sa zvyšok rozloží rovnomerne na nezaúčtované mesiace
            plan = [(p, r2(target / len(plan))) for p, _ in plan]
        fix = r2(target - sum(amt for _, amt in plan))
        plan[-1] = (plan[-1][0], r2(plan[-1][1] + fix))
    for p, amt in plan:
        if amt > 0:
            db.run("INSERT INTO asset_items(asset_id, period, date, amount) VALUES (?,?,?,?)", (asset_id, p, _period_end(p), amt))


# ---------------------------------------------------------------- daňové odpisy
def tax_plan(a: dict) -> list[dict]:
    """Daňové odpisy po rokoch: [{year, amount, deductible, total, zc, note}]. Rovnomerne podľa § 27, zrýchlene podľa § 28;
    prvý rok pomerná časť podľa mesiacov od zaradenia, zvyšok v roku po uplynutí doby odpisovania. Prerušenie (§ 22 ods. 9)
    rok preskočí, ručná suma (napr. mikrodaňovník podľa § 26 ods. 12) má prednosť pred výpočtom."""
    if a["kind"] != "H" or (a.get("tax_method") or "R") == "U" or a.get("tax_group") in (None, ""):
        return []
    r = rule(a["date_in"])
    group, method = str(int(a["tax_group"])), a.get("tax_method") or "R"
    years = int(r["roky"][group])
    cost, share = r2(a.get("tax_cost") if a.get("tax_cost") not in (None, "") else a["cost"]), float(a.get("tax_share") if a.get("tax_share") is not None else 100) / 100
    y0, m0 = int(a["date_in"][:4]), int(a["date_in"][5:7])
    if method == "Z" and group not in r["zrychlene"]:
        raise ValueError("Zrýchlené odpisovanie pripúšťa § 26 ods. 3 len v odpisovej skupine 2 a 3")
    k1, k2 = r["zrychlene"].get(group, [years, years])
    full = r2(cost / (years if method == "R" else k1))
    first = r2(full * (13 - m0) / 12)
    out, total, n, year, calc = [], 0.0, 0, y0, r2(cost - full)
    if a.get("takeover_date") and a.get("tax_years_before") not in (None, ""):      # pokračovanie odpisovania prevzatého majetku
        n, total, year = int(a["tax_years_before"]), r2(a.get("tax_dep_before") or 0), int(a["takeover_date"][:4])
        calc = r2(cost - full - max(total - first, 0))
    end_year = int(a["disposal_date"][:4]) if a.get("disposal_date") else None
    while total < cost - 0.004 and year < y0 + years + 60:
        nth = n + 1
        would = (first if nth == 1 else full) if method == "R" else (first if nth == 1 else r2(2 * calc / (k2 - (nth - 1))) if nth <= years else cost)
        would = r2(min(would, cost - total))
        note = ""
        if end_year and year == end_year:
            amount = r2(would * (int(a["disposal_date"][5:7]) - 1) / 12) if a.get("disposal_prorata") else 0.0
            note = "vyradenie" + (" - pomerná časť" if amount else "")
        elif year in a["tax_pause"]:
            amount, note = 0.0, "prerušené"
        elif year in a["tax_manual"]:
            amount, note = r2(min(float(a["tax_manual"][year]), cost - total)), "ručne"
        else:
            amount = would
        if note != "prerušené" and not (end_year and year == end_year):
            n = nth
            if method == "Z" and nth >= 2:
                calc = r2(calc - amount)
        total = r2(total + amount)
        out.append({"year": year, "amount": amount, "deductible": r2(amount * share), "would": would, "total": total, "zc": r2(cost - total), "note": note})
        if end_year and year >= end_year:
            break
        year += 1
    return out


# ---------------------------------------------------------------- karta
def _clean(data: dict, old: dict | None = None) -> dict:
    row = {k: data[k] for k in FIELDS if k in data}
    for k in ("account", "dep_account", "cost_account"):
        if row.get(k):
            row[k] = ledger.plain(str(row[k]))
    for k in ("cost", "tax_cost", "acc_dep_before", "tax_dep_before", "tax_share"):
        if k in row:
            row[k] = None if row[k] in (None, "") else float(row[k])
    for k in ("acc_months", "tax_group", "tax_years_before", "center_id"):
        if k in row:
            row[k] = None if row[k] in (None, "") else int(row[k])
    for k in ("takeover_date", "note", "inv_no"):
        if k in row:
            row[k] = row[k] or None
    if "tax_pause" in row:
        row["tax_pause"] = json.dumps(sorted(int(y) for y in (row["tax_pause"] or [])))
    if "tax_manual" in row:
        row["tax_manual"] = json.dumps({str(int(y)): float(v) for y, v in (row["tax_manual"] or {}).items() if v not in (None, "")})
    m = {**(old or {}), **row}
    if not (m.get("name") or "").strip():
        raise ValueError("Majetok potrebuje názov")
    if not m.get("date_in") or not m.get("cost") or m["cost"] <= 0:
        raise ValueError("Zadaj dátum zaradenia a obstarávaciu cenu")
    if not m.get("acc_months") or m["acc_months"] < 1:
        raise ValueError("Zadaj dobu účtovného odpisovania v mesiacoch")
    if m.get("takeover_date") and (m.get("acc_dep_before") or 0) > m["cost"]:
        raise ValueError("Oprávky pri prevzatí nemôžu byť vyššie ako obstarávacia cena")
    return row


def create(company_id: int, data: dict, actor: str = "user") -> int:
    data = dict(data)
    data.setdefault("kind", "N" if str(data.get("account") or "022").startswith("01") else "H")
    data.setdefault("account", "022" if data["kind"] == "H" else "013")
    data.setdefault("dep_account", DEP_ACCOUNT.get(str(data["account"])[:3], "082"))
    data.setdefault("cost_account", "551")
    data.setdefault("tax_method", "R" if data["kind"] == "H" else "U")
    row = _clean(data)
    for acct in (row["account"], row["dep_account"], row["cost_account"]):
        ledger.ensure_account(company_id, acct)
    if row.get("center_id") is None and data.get("center"):
        c = db.one("SELECT id FROM centers WHERE company_id=? AND code=?", (company_id, data["center"]))
        row["center_id"] = c["id"] if c else None
    if not row.get("inv_no"):
        n = db.one("SELECT COUNT(*) AS n FROM assets WHERE company_id=?", (company_id,))["n"] + 1
        row["inv_no"] = f"{row['account'][:3]}-{n:03d}"
    aid = db.insert("assets", {**row, "company_id": company_id, "created_by": actor})
    tax_plan(get(company_id, aid))          # overí skupinu a metódu
    rebuild_items(aid)
    db.audit(actor, company_id, "create", "asset", aid, {"name": row["name"], "cost": row["cost"]})
    return aid


def get(company_id: int, asset_id: int) -> dict:
    a = db.one("SELECT * FROM assets WHERE id=? AND company_id=?", (asset_id, company_id))
    if not a:
        raise ValueError("Majetok neexistuje")
    return _load(a)


def update(company_id: int, asset_id: int, data: dict, actor: str = "user") -> None:
    old = get(company_id, asset_id)
    row = _clean(data, old)
    posted = db.one("SELECT COUNT(*) AS n FROM asset_items WHERE asset_id=? AND doc_id IS NOT NULL", (asset_id,))["n"]
    if posted and any(k in row and row[k] != old.get(k) for k in ("date_in", "takeover_date", "acc_dep_before", "account", "dep_account")):
        raise ValueError("Majetok už má zaúčtované odpisy - zaradenie, prevzatie a účty sa meniť nedajú (zmaž najprv doklady odpisov)")
    if posted and "acc_months" in row and int(row["acc_months"] or 0) != int(old.get("acc_months") or 0) and not (row.get("disposal_date") or old.get("disposal_date")):
        new = {**old, **row}
        left = [1 for per, _ in acc_plan(new) if not db.one("SELECT 1 AS x FROM asset_items WHERE asset_id=? AND period=? AND doc_id IS NOT NULL", (asset_id, per))]
        rest = r2(new["cost"] - (new.get("acc_dep_before") or 0)
                  - db.one("SELECT COALESCE(SUM(amount),0) AS s FROM asset_items WHERE asset_id=? AND doc_id IS NOT NULL", (asset_id,))["s"])
        if rest > 0.005 and not left:
            raise ValueError(f"Doba odpisovania {int(row['acc_months'])} mesiacov sa skončí v mesiacoch, ktoré už majú zaúčtované odpisy - zvyšok {rest:.2f} EUR by sa nikdy neodpísal. Zadaj dlhšiu dobu")
    if row:
        db.update("assets", asset_id, row)
    tax_plan(get(company_id, asset_id))
    rebuild_items(asset_id)
    db.audit(actor, company_id, "update", "asset", asset_id, {k: data[k] for k in data if k in FIELDS})


def delete(company_id: int, asset_id: int) -> None:
    get(company_id, asset_id)
    if db.one("SELECT 1 AS x FROM asset_items WHERE asset_id=? AND doc_id IS NOT NULL", (asset_id,)):
        raise ValueError("Majetok má zaúčtované odpisy - najprv zmaž doklady odpisov alebo ho vyraď")
    db.run("DELETE FROM asset_items WHERE asset_id=?", (asset_id,))
    db.run("DELETE FROM assets WHERE id=?", (asset_id,))


def card(company_id: int, asset_id: int) -> dict:
    a = get(company_id, asset_id)
    items = db.q("""SELECT i.*, d.number AS doc_number FROM asset_items i LEFT JOIN documents d ON d.id=i.doc_id
                    WHERE i.asset_id=? ORDER BY i.period""", (asset_id,))
    by_year: dict[int, dict] = {}
    run = r2(a.get("acc_dep_before") or 0)
    for i in items:
        y = by_year.setdefault(int(i["period"][:4]), {"year": int(i["period"][:4]), "amount": 0.0, "posted": 0.0, "months": 0})
        y["amount"], y["months"] = r2(y["amount"] + i["amount"]), y["months"] + 1
        y["posted"] = r2(y["posted"] + (i["amount"] if i["doc_id"] else 0))
        run = r2(run + i["amount"])
        y["zc"] = r2(a["cost"] - run)
    return {"asset": a, "items": items, "acc_years": list(by_year.values()), "tax": tax_plan(a)}


def listing(company_id: int, year: int) -> dict:
    """Zoznam majetku so stavom k 31.12. roka: oprávky, účtovná zostatková cena, daňový odpis roka a daňová zostatková cena."""
    end = f"{year}-12-31"
    rows = []
    for a in db.q("SELECT * FROM assets WHERE company_id=? ORDER BY account, inv_no", (company_id,)):
        a = _load(a)
        it = db.q("SELECT period, amount, doc_id FROM asset_items WHERE asset_id=?", (a["id"],))
        acc_year = r2(sum(i["amount"] for i in it if i["period"][:4] == str(year)))
        dep = r2((a.get("acc_dep_before") or 0) + sum(i["amount"] for i in it if _period_end(i["period"]) <= end))
        gone = bool(a.get("disposal_date") and a["disposal_date"] <= end)
        tax = {t["year"]: t for t in tax_plan(a)}
        t = tax.get(year)
        last = max((v for y, v in tax.items() if y <= year), key=lambda v: v["year"], default=None)
        rows.append({**{k: a[k] for k in ("id", "inv_no", "name", "kind", "account", "date_in", "cost", "tax_group", "tax_method", "tax_cost", "tax_share",
                                           "takeover_date", "disposal_date", "disposal_kind")},
                     "acc_year": acc_year, "acc_dep": a["cost"] if gone else dep, "acc_zc": 0.0 if gone else r2(a["cost"] - dep),
                     "unposted": sum(1 for i in it if not i["doc_id"] and _period_end(i["period"]) <= end),
                     "tax_year": t["deductible"] if t else (acc_year if not tax else 0.0), "tax_zc": last["zc"] if last else None, "tax_note": t["note"] if t else ""})
    active = [r for r in rows if not (r["disposal_date"] and r["disposal_date"] <= end)]
    return {"rows": rows, "year": year, "tab_b": tab_b(company_id, year),
            "totals": {k: r2(sum(r[k] for r in active)) for k in ("cost", "acc_dep", "acc_zc", "acc_year", "tax_year")}}


# ---------------------------------------------------------------- účtovanie
def post_due(company_id: int, upto: str, actor: str = "user", asset_id: int | None = None, not_before: str | None = None, status: str = "posted") -> list[int]:
    """Zaúčtuje odpisy všetkých mesiacov končiacich do dátumu: jeden interný doklad za mesiac, riadok za každý majetok.
    not_before: mesiace pred týmto dňom sa neúčtujú (hromadné účtovanie nejde do rokov pred bežným účtovným rokom).
    status="draft": doklad vznikne ako návrh na schválenie (mesačný beh); zmazaním návrhu sa mesiac vráti medzi nezaúčtované."""
    items = db.q("""SELECT i.*, a.name, a.inv_no, a.cost_account, a.dep_account, a.center_id FROM asset_items i JOIN assets a ON a.id=i.asset_id
                    WHERE a.company_id=? AND i.doc_id IS NULL AND i.date<=? AND (? IS NULL OR a.id=?) AND (? IS NULL OR i.date>=?)
                    ORDER BY i.period, a.inv_no""", (company_id, upto, asset_id, asset_id, not_before, not_before))
    docs = []
    for period in sorted({i["period"] for i in items}):
        date = _period_end(period)
        doc_id = ledger.create_document(company_id, {"kind": "ID", "date_issue": date, "date_tax": date, "source": "asset", "status": "proposed" if status == "draft" else "posted",
                                                     "text": f"Odpisy dlhodobého majetku {period[5:7]}/{period[:4]}"}, actor)
        mine = [i for i in items if i["period"] == period]
        ledger.post_document(company_id, doc_id, [{"date": date, "md": i["cost_account"], "d": i["dep_account"], "amount": i["amount"], "center_id": i["center_id"],
                                                   "text": f"Odpis {i['inv_no']} {i['name']} {period[5:7]}/{period[:4]}"} for i in mine], status, actor)
        db.run(f"UPDATE asset_items SET doc_id=? WHERE id IN ({','.join('?' * len(mine))})", (doc_id, *[i["id"] for i in mine]))
        docs.append(doc_id)
    return docs


def unposted_before(company_id: int, date: str) -> list[dict]:
    """Majetok s plánovanými, nezaúčtovanými odpismi pred daným dňom - zvyčajne zle zadaný deň prevzatia do programu."""
    return db.q("""SELECT a.id, a.inv_no, a.name, COUNT(*) AS months, MIN(i.period) AS first FROM asset_items i JOIN assets a ON a.id=i.asset_id
                   WHERE a.company_id=? AND i.doc_id IS NULL AND i.date<? GROUP BY a.id ORDER BY a.inv_no""", (company_id, date))


def dispose(company_id: int, asset_id: int, date: str, kind: str = "predaj", prorata: bool = False, actor: str = "user") -> dict:
    """Vyradenie: doúčtuje odpisy do konca predchádzajúceho mesiaca, zostatkovú cenu dá na 541 (predaj) alebo 551 (likvidácia)
    a majetok odúčtuje proti oprávkam. Tržbu z predaja účtuje faktúra."""
    a = get(company_id, asset_id)
    if a.get("disposal_date"):
        raise ValueError("Majetok je už vyradený")
    if date < a["date_in"] or (a.get("takeover_date") and date < a["takeover_date"]):
        raise ValueError("Dátum vyradenia je pred zaradením alebo prevzatím majetku")
    if db.one("SELECT 1 AS x FROM asset_items WHERE asset_id=? AND doc_id IS NOT NULL AND period>=?", (asset_id, date[:7])):
        raise ValueError("V mesiaci vyradenia alebo neskôr sú už zaúčtované odpisy - najprv zmaž ich doklady")
    db.update("assets", asset_id, {"disposal_date": date, "disposal_kind": kind, "disposal_prorata": 1 if prorata else 0})
    rebuild_items(asset_id)
    post_due(company_id, _period_end(_add(date[:7], -1)), actor, asset_id)
    dep = r2((a.get("acc_dep_before") or 0) + db.one("SELECT COALESCE(SUM(amount), 0) AS s FROM asset_items WHERE asset_id=?", (asset_id,))["s"])
    zc = r2(a["cost"] - dep)
    doc_id = ledger.create_document(company_id, {"kind": "ID", "date_issue": date, "date_tax": date, "source": "asset", "status": "posted",
                                                 "text": f"Vyradenie majetku {a['inv_no']} {a['name']} ({kind})"}, actor)
    lines = []
    if zc > 0:
        lines.append({"date": date, "md": "541" if kind == "predaj" else a["cost_account"], "d": a["dep_account"], "amount": zc, "center_id": a["center_id"],
                      "text": f"Zostatková cena pri vyradení - {a['inv_no']} {a['name']}"})
    lines.append({"date": date, "md": a["dep_account"], "d": a["account"], "amount": r2(a["cost"]), "text": f"Vyradenie - {a['inv_no']} {a['name']}"})
    ledger.post_document(company_id, doc_id, lines, "posted", actor)
    db.update("assets", asset_id, {"disposal_doc": doc_id})
    tax = tax_plan(get(company_id, asset_id))
    db.audit(actor, company_id, "dispose", "asset", asset_id, {"date": date, "kind": kind, "zc": zc})
    return {"doc_id": doc_id, "acc_zc": zc, "tax_zc": tax[-1]["zc"] if tax else None}


def undo_dispose(company_id: int, asset_id: int) -> None:
    a = get(company_id, asset_id)
    if a.get("disposal_doc") and db.one("SELECT 1 AS x FROM documents WHERE id=?", (a["disposal_doc"],)):
        raise ValueError("Najprv zmaž doklad vyradenia")
    db.update("assets", asset_id, {"disposal_date": None, "disposal_kind": None, "disposal_doc": None, "disposal_prorata": 0})
    rebuild_items(asset_id)


# ---------------------------------------------------------------- väzba na priznanie a výhľad
def tab_b(company_id: int, year: int) -> dict:
    """Tabuľka B priznania DPPO (odpisy hmotného majetku): r. 1 účtovné, r. 2 daňové, r. 4 prerušené, r. 5 pomerná časť pri
    predaji, r. 6 = r. 2 - r. 4 + r. 5. Daňové odpisy idú v daňovo uznanej výške (po podiele súkromného použitia)."""
    r1 = r2v = r4 = r5 = 0.0
    count = unposted = 0
    for a in db.q("SELECT * FROM assets WHERE company_id=? AND kind='H'", (company_id,)):
        a = _load(a)
        it = db.q("SELECT amount, doc_id FROM asset_items WHERE asset_id=? AND period LIKE ?", (a["id"], f"{year}-%"))
        acc = r2(sum(i["amount"] for i in it))
        plan = tax_plan(a)
        t = next((x for x in plan if x["year"] == year), None)
        if not acc and not t:
            continue
        count += 1
        unposted += sum(1 for i in it if not i["doc_id"])
        r1 += acc
        share = float(a.get("tax_share") if a.get("tax_share") is not None else 100) / 100
        if not plan:                                     # hmotný majetok bez daňovej skupiny: daňový odpis = účtovný
            r2v += acc
        elif t and t["note"] == "prerušené":
            r2v += r2(t["would"] * share)
            r4 += r2(t["would"] * share)
        elif t and t["note"].startswith("vyradenie"):
            r5 += t["deductible"]
        elif t:
            r2v += t["deductible"]
    r6 = r2(r2v - r4 + r5)
    diff = r2(r1 - r6)
    return {"r01": r2(r1), "r02": r2(r2v), "r04": r2(r4), "r05": r2(r5), "r06": r6, "r150": diff if diff > 0 else 0.0, "r250": r2(-diff) if diff < 0 else 0.0,
            "count": count, "unposted": unposted}


def future_costs(company_id: int, after: str, upto: str) -> float:
    """Plánované, ešte nezaúčtované účtovné odpisy v období (pre výhľad výsledku)."""
    r = db.one("""SELECT COALESCE(SUM(i.amount), 0) AS s FROM asset_items i JOIN assets a ON a.id=i.asset_id
                  WHERE a.company_id=? AND i.doc_id IS NULL AND i.date>? AND i.date<=?""", (company_id, after, upto))
    return r2(r["s"])
