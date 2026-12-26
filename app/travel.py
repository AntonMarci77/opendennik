"""Cestovné náhrady: vyúčtovanie pracovnej cesty podľa zákona č. 283/2002 Z. z. (znenie účinné od 1. 11. 2025,
https://static.slov-lex.sk/static/SK/ZZ/2002/283/20251101.html).

Čo program počíta:
  - tuzemské stravné za každý kalendárny deň podľa času v ňom (§ 5 ods. 1): 5 až 12 h, nad 12 až 18 h, nad 18 h; sumy sú v parametri
    `cestovne.stravne` podľa dňa cesty (oznámenia MPSVR č. 280/2025 Z. z. od 1. 12. 2025 a č. 255/2026 Z. z. od 1. 12. 2026),
  - zahraničné stravné za každý kalendárny deň podľa času mimo územia SR (§ 13 ods. 4): do 6 h 25 %, nad 6 až 12 h 50 %, nad 12 h 100 %
    základnej sadzby krajiny; sadzbu a menu zadáva účtovník (opatrenie MF SR č. 401/2012 Z. z.), program ich neobsahuje,
  - krátenie za bezplatne poskytnuté jedlo (§ 5 ods. 6 a 7, § 13 ods. 7 a 8): raňajky 25 %, obed 40 %, večera 35 % zo sumy pre pásmo
    nad 18 h, v zahraničí zo základnej sadzby; po dňoch, zaokrúhlené na cent nahor, najviac do nuly,
  - vlastné vozidlo (§ 7 ods. 1 písm. a): základná náhrada za km z parametra `cestovne.km` (oznámenie MPSVR č. 340/2025 Z. z. od
    1. 1. 2026) a pohonné látky: km x spotreba / 100 x cena,
  - ostatné preukázané výdavky po riadkoch (ubytovanie, cestovné lístky, parkovné), s odkazom na doklad zo schránky.

  - základné sadzby zahraničného stravného podľa krajín ponúka zo súboru app/data/stravne_zahranicie_401_2012.json (opatrenie MF SR
    č. 401/2012 Z. z. v znení účinnom od 30. 1. 2026, 193 krajín); osobitné sadzby pre vodičov v cestnej doprave (§ 1a) sú v súbore tiež,
  - DPH z ostatných výdavkov: riadok s kódom DPH na vstupe (platiteľ) sa zaúčtuje 512 základ a 343 daň. Podmienkou odpočtu je faktúra
    (§ 51 ods. 1 písm. a) zákona č. 222/2004 Z. z.); doklad bez údajov odberateľa ňou je len ako zjednodušená faktúra podľa § 74 ods. 3:
    do 100 eur, alebo doklad z pokladnice e-kasa do 400 eur (kódy N5B, N19B, N23B, oddiel B.3 kontrolného výkazu). Faktúra nad tieto
    sumy vystavená na meno osoby údaje platiteľa podľa § 74 ods. 1 písm. b) nemá; program pri nej kód neponúka a rozhodnutie je na účtovníkovi.

Čo program nerobí: náhrady nad rámec zákona a ich zdanenie, vreckové (§ 14), paušály (§ 7 ods. 10, § 34), viac krajín v jednom dni
(§ 13 ods. 5), krátenie finančného príspevku na stravovanie za deň cesty.
Čas na území SR pri zahraničnej ceste (pred prechodom hranice a po návrate) sa posudzuje po kalendárnych dňoch pásmami § 5.
"""
from __future__ import annotations

import datetime as dt
import json
import math
from pathlib import Path

from . import db, ledger

RATES_FILE = Path(__file__).parent / "data" / "stravne_zahranicie_401_2012.json"


def countries() -> dict:
    """Základné sadzby zahraničného stravného podľa krajín (opatrenie MF SR č. 401/2012 Z. z.) so zdrojom a dňom overenia."""
    return json.loads(RATES_FILE.read_text(encoding="utf8"))

STRAVNE = [{"od": "2025-12-01", "a": 9.30, "b": 13.80, "c": 20.60, "zdroj": "oznámenie MPSVR č. 280/2025 Z. z."},
           {"od": "2026-12-01", "a": 9.80, "b": 14.60, "c": 21.70, "zdroj": "oznámenie MPSVR č. 255/2026 Z. z."}]
KM = [{"od": "2026-01-01", "osobne": 0.313, "jednostopove": 0.090, "zdroj": "oznámenie MPSVR č. 340/2025 Z. z."}]
MEALS = {"R": 0.25, "O": 0.40, "V": 0.35}        # raňajky, obed, večera
r2 = lambda x: round(float(x or 0) + 1e-9, 2)
ceil2 = lambda x: math.ceil(round(float(x) * 100, 6)) / 100


def _rate(key: str, default: list, day: str) -> dict:
    # sumy môžu byť v jednom riadku parametra (zoznam s dátumami "od") aj vo viacerých riadkoch s vlastnou platnosťou: berú sa všetky
    merged = {r["od"]: r for p in db.q("SELECT value FROM params WHERE key=? ORDER BY valid_from", (key,)) for r in json.loads(p["value"])}
    rows = [r for r in (list(merged.values()) or default) if r["od"] <= day]
    if not rows:
        raise ValueError(f"Pre deň {day} nie je v parametri {key} žiadna suma - najstaršia je od {min(r['od'] for r in default)}")
    return max(rows, key=lambda r: r["od"])


def _t(v, what: str) -> dt.datetime:
    try:
        return dt.datetime.fromisoformat(str(v).strip().replace(" ", "T")[:16])
    except (TypeError, ValueError):
        raise ValueError(f"{what}: dátum a čas v tvare RRRR-MM-DD HH:MM") from None


def _days(a: dt.datetime, b: dt.datetime) -> dict[str, float]:
    """Hodiny úseku <a, b) po kalendárnych dňoch."""
    out, cur = {}, a
    while cur < b:
        nxt = min(b, dt.datetime.combine(cur.date() + dt.timedelta(days=1), dt.time()))
        out[cur.date().isoformat()] = out.get(cur.date().isoformat(), 0) + (nxt - cur).total_seconds() / 3600
        cur = nxt
    return out


def calc(t: dict) -> dict:
    """Výpočet bez zápisu. t: start, end, foreign {country, rate, currency, fx, out, back, legs, pocket_pct} alebo None,
    meals {deň: 'RO'}, car {km, cons, price, kind}, items [{text, amount}], advance, extras {over_pct, over_amount, flat, over_account}.

    foreign.legs [{from, country, rate, currency, fx}] = ďalšie krajiny po prvej: stravné dňa je v mene a výške krajiny, kde osoba
    v ten deň strávila najviac hodín, pri rovnosti výhodnejšie (§ 13 ods. 5 zákona č. 283/2002 Z. z.). foreign.pocket_pct =
    vreckové v % zahraničného stravného pred krátením za jedlo (§ 14: do 40 %). extras.over_pct a over_amount = náhrady nad rámec
    zákona dohodnuté podľa § 9; extras.flat = paušálna suma stravného podľa § 34 namiesto výpočtu po dňoch."""
    start, end = _t(t.get("start"), "Začiatok cesty"), _t(t.get("end"), "Koniec cesty")
    if end <= start:
        raise ValueError("Koniec cesty musí byť po začiatku")
    if (end - start).days > 92:
        raise ValueError("Cesta dlhšia ako tri mesiace - rozdeľ ju na viac vyúčtovaní")
    f = t.get("foreign") or None
    home, abroad = _days(start, end), {}
    if f:
        out, back = _t(f.get("out") or t["start"], "Prechod hranice tam"), _t(f.get("back") or t["end"], "Prechod hranice späť")
        if not start <= out < back <= end:
            raise ValueError("Prechod hranice tam a späť musí ležať medzi začiatkom a koncom cesty")
        rate, fx = float(f.get("rate") or 0), float(f.get("fx") or 1)
        cur = str(f.get("currency") or "EUR").upper()
        if rate <= 0:
            raise ValueError("Zahraničná cesta potrebuje základnú sadzbu stravného krajiny (opatrenie MF SR č. 401/2012 Z. z.)")
        if cur != "EUR" and fx <= 0:
            raise ValueError("Stravné v cudzej mene potrebuje kurz (jednotiek meny za 1 EUR)")
        home = _days(start, out)
        for d, h in _days(back, end).items():
            home[d] = home.get(d, 0) + h
        abroad = _days(out, back)
        # úseky po krajinách: prvá krajina od prechodu hranice, každá ďalšia od svojho času
        legs = [{"from": out, "country": f.get("country") or "", "rate": rate, "currency": cur, "fx": fx}]
        for l in f.get("legs") or []:
            if not (l.get("from") and (l.get("rate") or l.get("country"))):
                continue
            lf, lr, lc = _t(l["from"], "Vstup do ďalšej krajiny"), float(l.get("rate") or 0), str(l.get("currency") or "EUR").upper()
            lx = float(l.get("fx") or 1)
            if not out < lf < back:
                raise ValueError("Vstup do ďalšej krajiny musí ležať medzi prechodom hranice tam a späť")
            if lr <= 0 or (lc != "EUR" and lx <= 0):
                raise ValueError("Ďalšia krajina potrebuje základnú sadzbu stravného a pri cudzej mene kurz")
            legs.append({"from": lf, "country": l.get("country") or "", "rate": lr, "currency": lc, "fx": lx})
        legs.sort(key=lambda l: l["from"])
        for i, l in enumerate(legs):
            l["hours"] = _days(l["from"], legs[i + 1]["from"] if i + 1 < len(legs) else back)
        pocket_pct = float(f.get("pocket_pct") or 0)
        if not 0 <= pocket_pct <= 100:
            raise ValueError("Vreckové sa zadáva v percentách stravného, 0 až 100")
    meals = {d: "".join(ch for ch in str(m).upper() if ch in MEALS) for d, m in (t.get("meals") or {}).items()}
    days, dom, fgn_cur, fgn_eur, by_cur, pocket, pocket_over = [], 0.0, 0.0, 0.0, {}, 0.0, 0.0
    for d in sorted(set(home) | set(abroad)):
        hh, ha = round(home.get(d, 0), 2), round(abroad.get(d, 0), 2)
        row = {"date": d, "hours_home": hh, "hours_abroad": ha, "meals": meals.get(d, ""), "home": 0.0, "abroad": 0.0}
        cut = sum(MEALS[m] for m in set(row["meals"]))
        if ha > 0:
            # krajina dňa: najviac hodín, pri rovnosti vyššia sadzba v eurách
            leg = max((l for l in legs if l["hours"].get(d, 0) > 0), key=lambda l: (round(l["hours"].get(d, 0), 2), l["rate"] / l["fx"]))
            band = 0.25 if ha <= 6 else 0.5 if ha <= 12 else 1.0
            base = leg["rate"] * band
            row["abroad"] = max(0.0, ceil2(base - cut * leg["rate"])) if cut else r2(base)
            row.update(country=leg["country"], currency=leg["currency"], abroad_eur=r2(row["abroad"] / leg["fx"]))
            by_cur[leg["currency"]] = r2(by_cur.get(leg["currency"], 0) + row["abroad"])
            fgn_eur = r2(fgn_eur + row["abroad_eur"])
            if pocket_pct:                            # vreckové z neskráteného stravného dňa; nad 40 % je náhrada nad rámec zákona
                row["pocket"] = r2(base * min(pocket_pct, 40) / 100 / leg["fx"])
                pocket, pocket_over = r2(pocket + row["pocket"]), r2(pocket_over + base * max(pocket_pct - 40, 0) / 100 / leg["fx"])
            cut = 0                                   # jedlo v dni so zahraničným stravným kráti zahraničné stravné
        if hh >= 5:
            s = _rate("cestovne.stravne", STRAVNE, d)
            base = s["a"] if hh <= 12 else s["b"] if hh <= 18 else s["c"]
            row["home"] = max(0.0, ceil2(base - cut * s["c"])) if cut else base
            row["source"] = s["zdroj"]
        dom, fgn_cur = r2(dom + row["home"]), r2(fgn_cur + row["abroad"])
        days.append(row)
    fgn = fgn_eur if f else 0.0
    one_cur = len(by_cur) <= 1
    x = t.get("extras") or {}
    flat = r2(x.get("flat")) if x.get("flat") not in (None, "") else None
    statutory = {"meal_home": dom, "meal_abroad": fgn}
    if flat is not None:                              # paušálna suma stravného podľa § 34 nahrádza výpočet po dňoch
        if flat < 0:
            raise ValueError("Paušálna suma stravného nemôže byť záporná")
        dom, fgn = flat, 0.0
    over_pct = float(x.get("over_pct") or 0)
    if over_pct < 0 or r2(x.get("over_amount")) < 0:
        raise ValueError("Náhrada nad rámec zákona nemôže byť záporná")
    over = r2((dom + fgn) * over_pct / 100 + r2(x.get("over_amount")) + pocket_over)
    car, c = {"base": 0.0, "fuel": 0.0}, t.get("car") or {}
    km = float(c.get("km") or 0)
    if km > 0:
        k = _rate("cestovne.km", KM, start.date().isoformat())
        per = k["jednostopove"] if c.get("kind") == "moto" else k["osobne"]
        car = {"km": km, "per_km": per, "base": r2(math.ceil(km) * per), "source": k["zdroj"],
               "fuel": r2(math.ceil(km) * float(c.get("cons") or 0) / 100 * float(c.get("price") or 0))}
        if not car["fuel"]:
            car["note"] = "bez spotreby a ceny pohonnej látky sa počíta len základná náhrada"
    items, vat = [], 0.0
    for i in t.get("items") or []:
        if not r2(i.get("amount")):
            continue
        it = {"text": str(i.get("text") or "").strip()[:120], "amount": r2(i.get("amount")), "doc_id": i.get("doc_id")}
        code = str(i.get("vat_code") or "").strip().upper()
        if code:                                      # suma riadka je s DPH; daň sa odpočíta len s kódom na vstupe
            vc = db.one("SELECT code, rate FROM vat_codes WHERE code=? AND side='in'", (code,))
            if not vc:
                raise ValueError(f"Neznámy kód DPH na vstupe: {code} (N5B, N19B, N23B pri bloku, N5, N19, N23 pri faktúre)")
            it.update(vat_code=vc["code"], vat=r2(it["amount"] - it["amount"] / (1 + float(vc["rate"] or 0) / 100)))
            vat = r2(vat + it["vat"])
        items.append(it)
    other = r2(sum(i["amount"] for i in items))
    total = r2(dom + fgn + pocket + over + car["base"] + car["fuel"] + other)
    adv = r2(t.get("advance"))
    taxable = r2(pocket + over)
    the_cur = next(iter(by_cur), cur if f else "EUR") if one_cur else "EUR"
    return {"days": days, "meal_home": dom, "meal_abroad": fgn, "meal_abroad_cur": by_cur.get(the_cur, 0.0) if one_cur and the_cur != "EUR" else fgn,
            "currency": the_cur, "abroad_by_currency": by_cur, "countries": sorted({r["country"] for r in days if r.get("country")}),
            "flat": flat, "statutory": statutory, "pocket": pocket, "pocket_pct": pocket_pct if f else 0.0, "over": over,
            "over_account": str(x.get("over_account") or "528").strip() or "528", "taxable": taxable,
            "car": car, "items": items, "other": other, "vat": vat, "total": total, "advance": adv, "to_pay": r2(total - adv),
            "start": start.isoformat(timespec="minutes"), "end": end.isoformat(timespec="minutes")}


FIELDS = ("person", "account", "purpose", "place", "start", "end", "advance")
JSONS = ("foreign", "meals", "car", "items", "extras")


COLS = {"start": "start_at", "end": "end_at", "foreign": "abroad"}        # stĺpce tabuľky: end a foreign sú slová jazyka SQL


def _row(r: dict) -> dict:
    for k, col in COLS.items():
        r[k] = r.pop(col)
    for k in JSONS + ("calc",):
        r[k] = json.loads(r[k]) if r.get(k) else None
    return r


def get(cid: int, tid: int) -> dict:
    r = db.one("SELECT t.*, d.number AS doc_number FROM trips t LEFT JOIN documents d ON d.id=t.doc_id WHERE t.id=? AND t.company_id=?", (tid, cid))
    if not r:
        raise ValueError("Vyúčtovanie neexistuje")
    return _row(r)


def listing(cid: int, year: int | None = None) -> list[dict]:
    rows = db.q("""SELECT t.id, t.number, t.person, t.purpose, t.place, t.start_at, t.end_at, t.status, t.calc, t.doc_id, d.number AS doc_number
                   FROM trips t LEFT JOIN documents d ON d.id=t.doc_id WHERE t.company_id=? AND (? IS NULL OR substr(t.end_at,1,4)=?)
                   ORDER BY t.start_at DESC, t.id DESC""", (cid, year, str(year) if year else None))
    for r in rows:
        r["start"], r["end"] = r.pop("start_at"), r.pop("end_at")
        c = json.loads(r.pop("calc") or "{}")
        r.update(total=c.get("total"), to_pay=c.get("to_pay"))
    return rows


def save(cid: int, data: dict, actor: str, tid: int | None = None) -> dict:
    """Uloží vyúčtovanie (návrh) s prepočítaným výsledkom. Zaúčtované vyúčtovanie sa nemení - najprv ho vráť."""
    old = get(cid, tid) if tid else None
    if old and old["status"] == "posted":
        raise ValueError("Vyúčtovanie je zaúčtované - najprv ho vráť do návrhu")
    if not str(data.get("person") or "").strip():
        raise ValueError("Vyúčtovanie potrebuje meno osoby, ktorá bola na ceste")
    acct = ledger.plain(str(data.get("account") or "333"))
    if not acct[:3] in ("333", "365", "379", "479", "211", "221"):
        raise ValueError("Účet záväzku voči osobe: 333 (zamestnanec), 365 alebo 379 (spoločník, konateľ bez pracovného pomeru)")
    c = calc(data)
    kept = {i.get("doc_id") for i in c["items"]}
    for i in (old or {}).get("items") or []:          # doklad odobratý z vyúčtovania sa vráti do schránky
        if i.get("doc_id") and i["doc_id"] not in kept:
            _release(cid, i["doc_id"])
    row = {k: (str(data.get(k)).strip() if data.get(k) is not None else None) for k in FIELDS}
    row.update(account=acct, advance=c["advance"], start=c["start"], end=c["end"], calc=json.dumps(c, ensure_ascii=False),
               **{k: json.dumps(data.get(k), ensure_ascii=False) if data.get(k) else None for k in JSONS})
    row["items"] = json.dumps(c["items"], ensure_ascii=False) if c["items"] else None
    row = {COLS.get(k, k): v for k, v in row.items()}
    if tid:
        db.update("trips", tid, row)
    else:
        n = db.one("SELECT count(*) AS n FROM trips WHERE company_id=? AND substr(end_at,1,4)=?", (cid, c["end"][:4]))["n"] + 1
        while db.one("SELECT 1 FROM trips WHERE company_id=? AND number=?", (cid, f"CP{c['end'][:4]}-{n:03d}")):
            n += 1
        tid = db.insert("trips", {**row, "company_id": cid, "number": f"CP{c['end'][:4]}-{n:03d}", "status": "draft", "created_by": actor})
    t = get(cid, tid)
    had = {i.get("doc_id") for i in (old or {}).get("items") or []}
    for did in kept - had - {None}:                   # nový riadok s dokladom zo schránky: doklad je tým vybavený bez účtovania
        _claim(cid, did, t, actor)
    db.audit(actor, cid, "save", "trip", tid, {"total": c["total"]})
    return t


def _release(cid: int, doc_id: int) -> None:
    d = db.one("SELECT id, meta FROM documents WHERE id=? AND company_id=? AND status='settled'", (doc_id, cid))
    if d:
        meta = {k: v for k, v in json.loads(d["meta"] or "{}").items() if k != "settled"}
        db.run("UPDATE documents SET status='inbox', meta=? WHERE id=?", (json.dumps(meta, ensure_ascii=False) if meta else None, d["id"]))


def _claim(cid: int, doc_id: int, t: dict, actor: str) -> None:
    d = db.one("SELECT * FROM documents WHERE id=? AND company_id=?", (doc_id, cid))
    if not d or d["status"] != "inbox" or db.one("SELECT 1 FROM entries WHERE doc_id=?", (doc_id,)):
        raise ValueError("Do vyúčtovania sa dá pridať len doklad zo schránky bez riadkov")
    meta = {**(json.loads(d["meta"]) if d["meta"] else {}), "settled": {"reason": f"V cestovnom vyúčtovaní {t['number']} ({t['person']})", "by": actor,
                                                                       "at": dt.datetime.now().isoformat(timespec="minutes"), "trip_id": t["id"]}}
    db.run("UPDATE documents SET status='settled', ai_conf=NULL, meta=? WHERE id=?", (json.dumps(meta, ensure_ascii=False), doc_id))
    db.audit(actor, cid, "settle", "document", doc_id, {"number": d["number"], "trip": t["number"]})


def add_document(cid: int, tid: int, doc_id: int, actor: str) -> dict:
    """Doklad zo schránky (hotel na meno osoby, cestovný lístok) sa stane riadkom vyúčtovania; v schránke je tým vybavený bez účtovania."""
    t = get(cid, tid)
    if t["status"] == "posted":
        raise ValueError("Vyúčtovanie je zaúčtované - najprv ho vráť do návrhu")
    d = db.one("SELECT * FROM documents WHERE id=? AND company_id=?", (doc_id, cid))
    if not d or not d["total"]:
        raise ValueError("Doklad nemá sumu - doplň ju cez Upraviť hlavičku")
    if (d.get("currency") or "EUR") != "EUR":
        raise ValueError("Doklad v cudzej mene pridaj do vyúčtovania ručne prepočítaný na eurá")
    items = (t["items"] or []) + [{"text": (d["text"] or d["file_name"] or d["number"])[:120], "amount": r2(d["total"]), "doc_id": doc_id}]
    return save(cid, {**{k: t[k] for k in FIELDS + JSONS}, "items": items}, actor, tid)


def post(company: dict, tid: int, actor: str) -> dict:
    """Interný doklad k dňu konca cesty: 512 / účet záväzku po zložkách náhrady; preddavok sa zúčtuje účet záväzku / 335."""
    cid = company["id"]
    t = get(cid, tid)
    if t["status"] == "posted":
        raise ValueError("Vyúčtovanie je už zaúčtované")
    c = calc({k: t[k] for k in FIELDS + JSONS})
    if c["total"] <= 0:
        raise ValueError("Vyúčtovanie nemá žiadnu náhradu na zaúčtovanie")
    day, acct, who = c["end"][:10], t["account"] or "333", t["person"]
    rows = [("Stravné paušálne (§ 34)" if c["flat"] is not None else "Stravné tuzemské", c["meal_home"], None, "512"), ("Stravné zahraničné", c["meal_abroad"], None, "512"),
            ("Vreckové (zdaniteľný príjem)", c["pocket"], None, "512"), ("Náhrady nad rámec zákona (zdaniteľný príjem)", c["over"], None, c["over_account"]),
            ("Základná náhrada za vozidlo", c["car"]["base"], None, "512"), ("Náhrada za pohonné látky", c["car"]["fuel"], None, "512")] + \
           [(i["text"] or "Výdavok", i["amount"], i.get("vat_code"), "512") for i in c["items"]]
    if c["over"] and not db.one("SELECT 1 AS x FROM accounts WHERE company_id=? AND number=?", (cid, c["over_account"])):
        raise ValueError(f"Účet {c['over_account']} pre náhrady nad rámec zákona nie je v účtovom rozvrhu")
    # účet záväzku je tu "peňažný" účet: 512 / záväzok, s kódom DPH 512 základ a 343 daň (to isté delenie ako pokladničný doklad)
    ents = ledger.build_money_entries(company, [{"account": ac, "out": a, "vat_code": vc if company.get("vat_payer") else None,
                                                 "text": f"{n} - {who}, {t['number']}"} for n, a, vc, ac in rows if a], acct, day)
    if c["advance"] > 0:
        ents.append({"date": day, "md": acct, "d": "335", "amount": min(c["advance"], c["total"]), "text": f"Zúčtovanie preddavku - {who}, {t['number']}"})
    doc_id = ledger.create_document(cid, {"kind": "ID", "date_issue": day, "date_tax": day, "source": "travel", "status": "proposed", "total": c["total"],
                                          "ext_number": t["number"], "text": f"Cestovné náhrady {who}: {t['place'] or t['purpose'] or ''} {c['start'][:10]}".strip()}, actor)
    ledger.post_document(cid, doc_id, ents, "posted", actor)
    db.update("trips", tid, {"status": "posted", "doc_id": doc_id, "calc": json.dumps(c, ensure_ascii=False)})
    db.audit(actor, cid, "post", "trip", tid, {"doc": doc_id, "total": c["total"]})
    return get(cid, tid)


def unpost(cid: int, tid: int, actor: str) -> dict:
    t = get(cid, tid)
    if t["status"] != "posted":
        raise ValueError("Vyúčtovanie nie je zaúčtované")
    if t["doc_id"]:
        db.run("DELETE FROM entries WHERE doc_id=?", (t["doc_id"],))        # zámok obdobia stráži databáza: v zamknutom období zmazanie zlyhá
        db.run("DELETE FROM documents WHERE id=?", (t["doc_id"],))
    db.update("trips", tid, {"status": "draft", "doc_id": None})
    db.audit(actor, cid, "unpost", "trip", tid)
    return get(cid, tid)


def delete(cid: int, tid: int, actor: str) -> None:
    t = get(cid, tid)
    if t["status"] == "posted":
        raise ValueError("Zaúčtované vyúčtovanie sa nemaže - najprv ho vráť do návrhu")
    for i in t["items"] or []:            # doklady zo schránky sa vrátia na spracovanie
        if i.get("doc_id"):
            _release(cid, i["doc_id"])
    db.run("DELETE FROM trips WHERE id=?", (tid,))
    db.audit(actor, cid, "delete", "trip", tid, {"number": t["number"]})


def pdf(company: dict, tid: int) -> bytes:
    """Vyúčtovanie pracovnej cesty na podpis: jedna strana A4, hlavička firmy, cesta, stravné po dňoch, vozidlo, výdavky, súčet, podpisy."""
    from .reports_pdf import FONTS
    from fpdf import FPDF
    cid = company["id"]
    t = get(cid, tid)
    c = calc({k: t[k] for k in FIELDS + JSONS})
    num = lambda x: f"{x:,.2f}".replace(",", " ").replace(".", ",")
    day = lambda s: ".".join(reversed(s[:10].split("-")))
    when = lambda s: f"{day(s)} {s[11:16]}"
    d = FPDF(format="A4")
    d.add_font("dv", "", str(FONTS / "DejaVuSans.ttf"))
    d.add_font("dv", "B", str(FONTS / "DejaVuSans-Bold.ttf"))
    d.set_margins(16, 14, 16)
    d.set_auto_page_break(True, 14)
    d.add_page()
    W = d.w - 32
    d.set_font("dv", "", 8)
    ids = "   ".join(x for x in (company["name"], f"IČO {company['ico']}" if company.get("ico") else "", f"DIČ {company['dic']}" if company.get("dic") else "") if x)
    d.cell(0, 4.5, ids, new_x="LMARGIN", new_y="NEXT")
    d.ln(2)
    d.set_font("dv", "B", 13)
    d.cell(0, 7, f"Vyúčtovanie pracovnej cesty {t['number']}", new_x="LMARGIN", new_y="NEXT")
    d.ln(1)

    def pair(a, b):
        d.set_font("dv", "", 8.5)
        d.cell(42, 5.2, a)
        d.set_font("dv", "B", 8.5)
        d.multi_cell(W - 42, 5.2, str(b or ""), new_x="LMARGIN", new_y="NEXT")

    pair("Osoba", t["person"])
    pair("Účel cesty", t["purpose"])
    pair("Miesto", t["place"])
    pair("Začiatok a koniec", f"{when(c['start'])} - {when(c['end'])}")
    f = t.get("foreign")
    if f:
        pair("Zahraničná cesta", f"{f.get('country') or ''}, prechod hranice {when(str(f.get('out') or c['start']))} a {when(str(f.get('back') or c['end']))}, "
                                 f"základná sadzba {num(float(f.get('rate') or 0))} {str(f.get('currency') or 'EUR').upper()}"
                                 + (f", kurz {str(f.get('fx')).replace('.', ',')}" if str(f.get('currency') or 'EUR').upper() != "EUR" else ""))
        for l in f.get("legs") or []:
            if l.get("from"):
                pair("Ďalšia krajina", f"{l.get('country') or ''} od {when(str(l['from']))}, základná sadzba {num(float(l.get('rate') or 0))} {str(l.get('currency') or 'EUR').upper()}"
                                       + (f", kurz {str(l.get('fx')).replace('.', ',')}" if str(l.get('currency') or 'EUR').upper() != "EUR" else ""))
    multi = len(c.get("abroad_by_currency") or {}) > 1

    def row(cells, widths, bold=False, h=5.2):
        d.set_font("dv", "B" if bold else "", 8)
        for (txt, al), w in zip(cells, widths):
            d.cell(w, h, txt, border="B", align=al)
        d.ln(h)

    d.ln(3)
    d.set_font("dv", "B", 9.5)
    d.cell(0, 6, "Stravné", new_x="LMARGIN", new_y="NEXT")
    ws = [26, 26, 30, 44, 26, W - 152]
    row([("Deň", "L"), ("Hodín v SR", "R"), ("Hodín v zahraničí", "R"), ("Bezplatné jedlo", "L"), ("Tuzemské", "R"), ((("Zahraničné" if multi else f"Zahraničné {c['currency']}") if f else ""), "R")], ws, True)
    names = {"R": "raňajky", "O": "obed", "V": "večera"}
    for r in c["days"]:
        row([(day(r["date"]), "L"), (num(r["hours_home"]), "R"), (num(r["hours_abroad"]) if f else "", "R"), (", ".join(names[m] for m in "ROV" if m in r["meals"]), "L"),
             (num(r["home"]), "R"), ((num(r["abroad"]) + (" " + r.get("currency", "") if multi and r.get("abroad") else "")) if f else "", "R")], ws)
    srcs = sorted({r["source"] for r in c["days"] if r.get("source")})
    if srcs or f:
        d.set_font("dv", "", 7)
        d.multi_cell(0, 3.8, "Sumy: " + "; ".join(srcs + (["základná sadzba podľa opatrenia MF SR č. 401/2012 Z. z."] if f else [])), new_x="LMARGIN", new_y="NEXT")
    if c["car"].get("km"):
        d.ln(2)
        d.set_font("dv", "B", 9.5)
        d.cell(0, 6, "Vlastné vozidlo", new_x="LMARGIN", new_y="NEXT")
        car = t.get("car") or {}
        d.set_font("dv", "", 8)
        d.multi_cell(0, 4.6, f"{math.ceil(c['car']['km'])} km x {str(c['car']['per_km']).replace('.', ',')} EUR = {num(c['car']['base'])} EUR ({c['car']['source']})"
                     + (f"; pohonné látky {math.ceil(c['car']['km'])} km x {str(car.get('cons')).replace('.', ',')} l / 100 km x {str(car.get('price')).replace('.', ',')} EUR = {num(c['car']['fuel'])} EUR"
                        if c["car"]["fuel"] else ""), new_x="LMARGIN", new_y="NEXT")
    if c["items"]:
        d.ln(2)
        d.set_font("dv", "B", 9.5)
        d.cell(0, 6, "Ostatné preukázané výdavky", new_x="LMARGIN", new_y="NEXT")
        wi = [W - 60, 30, 30]
        row([("Výdavok", "L"), ("z toho DPH", "R"), ("Suma EUR", "R")], wi, True)
        for i in c["items"]:
            row([(i["text"][:80], "L"), (num(i["vat"]) if i.get("vat") else "", "R"), (num(i["amount"]), "R")], wi)
    d.ln(4)

    def total(a, b, bold=False):
        d.set_font("dv", "B" if bold else "", 9.5 if bold else 8.5)
        d.cell(W - 40, 5.6, a, align="R")
        d.cell(40, 5.6, b, align="R", new_x="LMARGIN", new_y="NEXT")

    fx_note = (" (" + " + ".join(f"{num(v)} {k}" for k, v in c["abroad_by_currency"].items()) + ")") if multi else (f" ({num(c['meal_abroad_cur'])} {c['currency']})" if c["currency"] != "EUR" else "")
    for a, b in (("Stravné paušálne podľa § 34" if c["flat"] is not None else "Stravné tuzemské", c["meal_home"]), ("Stravné zahraničné" + fx_note, c["meal_abroad"]),
                 (f"Vreckové {min(c['pocket_pct'], 40):g} % zahraničného stravného (§ 14)", c["pocket"]), ("Náhrady nad rámec zákona (§ 9)", c["over"]),
                 ("Základná náhrada za vozidlo", c["car"]["base"]), ("Náhrada za pohonné látky", c["car"]["fuel"]), ("Ostatné výdavky", c["other"])):
        if b:
            total(a, num(b))
    total("Náhrady spolu", num(c["total"]) + " EUR", True)
    if c["advance"]:
        total("Poskytnutý preddavok", "-" + num(c["advance"]))
        total("Osoba vráti" if c["to_pay"] < 0 else "Doplatok osobe", num(abs(c["to_pay"])) + " EUR", True)
    if c["flat"] is not None or c["taxable"]:
        d.ln(2)
        d.set_font("dv", "", 7.5)
        notes = []
        if c["flat"] is not None:
            notes.append(f"Stravné je určené paušálnou sumou podľa § 34 zákona č. 283/2002 Z. z.; výpočet po dňoch podľa zákona dáva {num(c['statutory']['meal_home'] + c['statutory']['meal_abroad'])} EUR.")
        if c["taxable"]:
            notes.append(f"Zdaniteľný príjem zo závislej činnosti: {num(c['taxable'])} EUR (vreckové a náhrady nad rámec zákona, § 5 ods. 5 písm. a) zákona č. 595/2003 Z. z.) - zúčtuje sa v mzde.")
        d.multi_cell(0, 4, " ".join(notes), new_x="LMARGIN", new_y="NEXT")
    d.ln(6)
    d.set_font("dv", "", 8)
    d.multi_cell(0, 4.4, "Vyhlasujem, že údaje vo vyúčtovaní sú úplné a pravdivé a že bezplatne poskytnuté jedlo je uvedené pri dňoch cesty "
                         "(§ 5 ods. 9 a § 13 ods. 10 zákona č. 283/2002 Z. z.).", new_x="LMARGIN", new_y="NEXT")
    d.ln(12)
    half = W / 2 - 6
    y = d.get_y()
    for x, label in ((16, "Dátum a podpis osoby, ktorá bola na ceste"), (16 + half + 12, "Dátum a podpis toho, kto vyúčtovanie schválil")):
        d.line(x, y, x + half, y)
        d.set_xy(x, y + 1)
        d.cell(half, 4.5, label)
    return bytes(d.output())
