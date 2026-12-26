"""Podiely na zisku (dividendy): daň vyberaná zrážkou podľa roka, za ktorý bol zisk vykázaný, čistá výplata, príkaz na úhradu
dane a návrh účtovania. Do denníka ide len to, čo uloží používateľ (interný doklad, pri klientovi vždy návrh).

Sadzby sú v parametri `dividendy.sadzby` so zdrojom na Slov-Lexe (zákon č. 595/2003 Z. z., znenie účinné 31. 12. 2026):
  - zisk za roky do 2003: 7 % (§ 52zi ods. 6 a 7),
  - zisk za roky 2004 až 2016: fyzickej osobe sa nezdaňuje (§ 52 ods. 24); zo ziskov 2011 až 2016 sa platí zdravotné poistenie,
    to program nepočíta,
  - zisk za roky 2017 až 2023: 7 % (§ 52zi ods. 5 a § 43 ods. 1 písm. a) v znení do 31. 12. 2023),
  - zisk za rok 2024: 10 % (§ 52zzz ods. 4),
  - zisk za roky od 2025: 7 % (§ 52zzzb ods. 5 a § 43 ods. 1 písm. a)),
  - právnická osoba: podiel na zisku nie je predmetom dane (§ 12 ods. 7 písm. c)); daňovník nespolupracujúceho štátu 35 %
    (§ 43 ods. 1 písm. c)).
Zdravotné poistenie sa neplatí z dividend zo zisku za účtovné obdobia začaté 1. 1. 2017 alebo neskôr (§ 29b ods. 21 zákona
č. 580/2004 Z. z.). Daň sa zaokrúhľuje na centy matematicky (§ 47), odvádza sa do 15. dňa mesiaca po výplate a v tej istej
lehote sa podáva oznámenie o zrazení a odvedení dane (§ 43 ods. 11). Účtovné obdobie je kalendárny rok.
"""
from __future__ import annotations

import datetime as dt
from decimal import ROUND_HALF_UP, Decimal

from . import db, ledger, taxpay

KINDS = {"fo": "fyzická osoba", "po": "právnická osoba", "ns": "daňovník nespolupracujúceho štátu"}
C = Decimal("0.01")
DEFAULT = {"fo": [{"od": 0, "do": 2003, "sadzba": 7, "zdroj": "§ 52zi ods. 6 a 7"},
                  {"od": 2004, "do": 2016, "sadzba": 0, "zdroj": "§ 52 ods. 24 - fyzickej osobe sa nezdaňuje"},
                  {"od": 2017, "do": 2023, "sadzba": 7, "zdroj": "§ 52zi ods. 5"},
                  {"od": 2024, "do": 2024, "sadzba": 10, "zdroj": "§ 52zzz ods. 4"},
                  {"od": 2025, "do": 9999, "sadzba": 7, "zdroj": "§ 52zzzb ods. 5, § 43 ods. 1 písm. a)"}],
           "po": 0, "ns": 35, "zdravotne_od": 2011, "zdravotne_do": 2016}


def _r(x) -> Decimal:
    return Decimal(str(x)).quantize(C, rounding=ROUND_HALF_UP)


def rates(on_date: str | None = None) -> dict:
    return db.param("dividendy.sadzby", on_date or dt.date.today().isoformat(), DEFAULT)


def rate_for(kind: str, profit_year: int, table: dict | None = None) -> tuple[float, str]:
    """Sadzba dane vyberanej zrážkou a ustanovenie, z ktorého vychádza."""
    t = table or rates()
    if kind == "po":
        return float(t.get("po", 0)), "§ 12 ods. 7 písm. c) - nie je predmetom dane"
    if kind == "ns":
        return float(t.get("ns", 35)), "§ 43 ods. 1 písm. c)"
    for b in t["fo"]:
        if b["od"] <= profit_year <= b["do"]:
            return float(b["sadzba"]), b["zdroj"]
    raise ValueError("Pre tento rok zisku nie je v parametri dividendy.sadzby sadzba")


def available(cid: int, on_date: str) -> dict:
    """Zdroje na rozdelenie podľa účtov k dátumu rozhodnutia a údaje na test podľa § 179 ods. 3 a 4 Obchodného zákonníka
    (pre s. r. o. cez § 123 ods. 2). Zákon vychádza zo schválenej riadnej účtovnej závierky; toto je stav účtov, na kontrolu."""
    bal = ledger.balances(cid, on_date, synthetic=True)
    cr = lambda a: ledger.r2(-(bal.get(a) or {}).get("ks", 0.0))      # zostatok na strane D kladne
    equity = ledger.r2(-sum(v["ks"] for a, v in bal.items() if a[:2] in ("41", "42", "43")))
    y = int(on_date[:4])
    # minulý rok účtovaný v programe a neuzavretý: jeho zostatky nie sú v počiatočných stavoch, takže čísla nižšie nie sú úplné
    unclosed = not ledger.year_status(cid, y - 1)["ps_doc"] and bool(
        db.one("SELECT 1 AS x FROM entries WHERE company_id=? AND status='posted' AND date<? LIMIT 1", (cid, f"{y}-01-01")))
    debit = lambda a: (bal.get(a) or {}).get("ks", 0.0)
    floor = ledger.r2(cr("411") + cr("421") + cr("422") - debit("353"))      # základné imanie, rezervný a nedeliteľný fond, mínus nesplatené imanie
    return {"date": on_date, "a428": cr("428"), "a429": ledger.r2(debit("429")), "a431": cr("431"),
            "total": ledger.r2(cr("428") + cr("431") - debit("429")), "unclosed_year": y - 1 if unclosed else None,
            "equity": equity, "floor": floor}


def calc(company: dict, data: dict) -> dict:
    """data: profit_year, decided (deň rozhodnutia), paid (deň výplaty), recipients [{name, kind, amount, rate?}].
    Vráti riadky príjemcov (podiel, sadzba, daň, výplata), súčty, príkaz na úhradu dane, kontroly a návrh riadkov denníka."""
    cid = company["id"]
    try:
        year = int(data.get("profit_year") or 0)
    except (TypeError, ValueError):
        year = 0
    today = dt.date.today()
    if not 1993 <= year <= 9998:
        raise ValueError("Zadaj rok, za ktorý bol zisk vykázaný")
    decided, paid = str(data.get("decided") or today.isoformat()), str(data.get("paid") or data.get("decided") or today.isoformat())
    dt.date.fromisoformat(decided), dt.date.fromisoformat(paid)
    if paid < decided:
        raise ValueError("Deň výplaty nemôže byť pred dňom rozhodnutia o rozdelení zisku")
    if decided <= f"{year}-12-31":
        raise ValueError("O rozdelení zisku sa rozhoduje až po skončení roka, za ktorý bol vykázaný")
    table, rows = rates(paid), []
    for r in data.get("recipients") or []:
        name = str(r.get("name") or "").strip()
        amount = ledger.to_num(r.get("amount"))
        if not name and not amount:
            continue
        if not name:
            raise ValueError("Príjemca podielu na zisku nemá meno")
        if amount <= 0:
            raise ValueError(f"Podiel na zisku pre {name} musí byť kladná suma")
        kind = r.get("kind") or "fo"
        if kind not in KINDS:
            raise ValueError("Druh príjemcu musí byť fo, po alebo ns")
        rate, src = rate_for(kind, year, table)
        own = str(r.get("rate") if r.get("rate") is not None else "").strip()
        if own != "":                       # iná sadzba, napríklad podľa zmluvy o zamedzení dvojitého zdanenia
            rate, src = ledger.to_num(own), "sadzba zadaná ručne"
            if not 0 <= rate < 100:
                raise ValueError("Sadzba dane musí byť medzi 0 a 100 %")
        gross = _r(amount)
        tax = _r(gross * Decimal(str(rate)) / 100)
        rows.append({"name": name, "kind": kind, "kind_name": KINDS[kind], "amount": float(gross), "rate": rate, "source": src,
                     "tax": float(tax), "net": float(gross - tax)})
    if not rows:
        raise ValueError("Zadaj aspoň jedného príjemcu a sumu podielu na zisku")
    total = ledger.r2(sum(r["amount"] for r in rows))
    tax = ledger.r2(sum(r["tax"] for r in rows))
    av = available(cid, decided)
    notes, warn = [], []
    fo = any(r["kind"] == "fo" for r in rows)
    if fo and 2004 <= year <= 2016:
        notes.append("Podiel na zisku za roky 2004 až 2016 sa fyzickej osobe nezdaňuje (§ 52 ods. 24 zákona o dani z príjmov).")
        if table.get("zdravotne_od", 2011) <= year <= table.get("zdravotne_do", 2016):
            warn.append("Dividendy zo zisku za roky 2011 až 2016 podliehajú zdravotnému poisteniu - povinnosť odpadá až pri zisku z účtovných období začatých od 1. 1. 2017 (§ 29b ods. 21 zákona č. 580/2004 Z. z.; pre zisk 2011 a 2012 pozri § 38b ods. 9). Program ho nepočíta - výpočet a oznámenie zdravotnej poisťovni treba urobiť osobitne.")
    if any(r["kind"] == "po" for r in rows):
        notes.append("Podiel na zisku vyplácaný právnickej osobe nie je predmetom dane (§ 12 ods. 7 písm. c) zákona o dani z príjmov); pri príjemcovi z nespolupracujúceho štátu zvoľ tento druh príjemcu.")
    if av["unclosed_year"]:
        warn.append(f"Rok {av['unclosed_year']} ešte nie je v programe uzavretý, preto zostatky účtov vlastného imania k {_sk(decided)} nie sú úplné - zdroje na rozdelenie a test vlastného imania sa nedajú overiť. Najprv uzavri rok.")
    elif total > av["total"] + 0.005:
        warn.append(f"Na účtoch 428, 429 a 431 je k {_sk(decided)} na rozdelenie {_eur(av['total'])}, podiely spolu sú {_eur(total)}.")
    if not av["unclosed_year"] and av["equity"] - total < av["floor"] - 0.005:
        warn.append(f"Vlastné imanie po rozdelení ({_eur(av['equity'] - total)}) by bolo nižšie ako základné imanie s rezervným fondom ({_eur(av['floor'])}) - "
                    "podiely na zisku sa vtedy vyplatiť nesmú (§ 123 ods. 2 a § 179 ods. 4 Obchodného zákonníka).")
    order, order_error = None, None
    if tax > 0:
        try:
            order = taxpay.order(company, {"tax": "zrazka", "kind": "1700", "period": "M", "value": int(paid[5:7]), "year": int(paid[:4]), "amount": tax, "basis": "tax"})
        except ValueError as e:
            order_error = str(e)
        notes.append("Do toho istého dňa sa správcovi dane podáva aj oznámenie o zrazení a odvedení dane (§ 43 ods. 11 zákona o dani z príjmov); XML oznámenia je na tejto obrazovke nižšie, po zaúčtovaní rozdelenia zisku.")
    # zdroj: najprv výsledok v schvaľovaní (431, len zisk predošlého roka), zvyšok z nerozdeleného zisku (428)
    from_431 = min(total, max(av["a431"], 0.0)) if year == int(decided[:4]) - 1 else 0.0
    from_428 = ledger.r2(total - from_431)
    src_acct = "431" if from_428 < 0.005 else "428" if from_431 < 0.005 else "431 + 428"
    if not av["unclosed_year"] and from_428 > av["a428"] + 0.005 and total <= av["total"] + 0.005:
        warn.append(f"Z účtu 428 by sa vyplatilo {_eur(from_428)}, je na ňom {_eur(av['a428'])} - účet by ostal so zostatkom na strane MD.")
    entries, left_431 = [], from_431
    for r in rows:
        part431 = ledger.r2(min(r["amount"], left_431))
        left_431 = ledger.r2(left_431 - part431)
        for acct, amt in (("431", part431), ("428", ledger.r2(r["amount"] - part431))):
            if amt >= 0.005:
                entries.append({"date": decided, "md": acct, "d": "364", "amount": amt, "partner": r["name"], "text": f"Podiel na zisku za rok {year} - {r['name']}"})
        if r["tax"]:
            entries.append({"date": paid, "md": "364", "d": "342", "amount": r["tax"], "partner": r["name"], "text": f"Daň vyberaná zrážkou {r['rate']:g} % - podiel na zisku {year} - {r['name']}"})
    q = {"tax": "zrazka", "kind": "1700", "period": "M", "value": int(paid[5:7]), "year": int(paid[:4]), "amount": f"{tax:.2f}", "basis": "tax"}
    return {"profit_year": year, "decided": decided, "paid": paid, "rows": rows, "total": total, "tax": tax, "net": ledger.r2(total - tax),
            "available": av, "notes": notes, "warnings": warn, "payment": order["payment"] if order else None, "payment_query": q if order else None,
            "order_error": order_error, "entries": entries, "source_account": src_acct}


def create(company: dict, data: dict, actor: str, post: bool) -> int:
    """Interný doklad s rozdelením zisku: 431 alebo 428 / 364 ku dňu rozhodnutia a 364 / 342 ku dňu výplaty. Výplata príde z banky (364 / 221)."""
    cid, c = company["id"], calc(company, data)
    import json as _json
    for d in db.q("SELECT number, meta FROM documents WHERE company_id=? AND source='dividendy'", (cid,)):
        old = (_json.loads(d["meta"] or "{}").get("dividends")) or {}
        if (old.get("profit_year"), old.get("decided"), old.get("paid"), old.get("total")) == (c["profit_year"], c["decided"], c["paid"], c["total"]) \
                and sorted(r["name"] for r in old.get("rows") or []) == sorted(r["name"] for r in c["rows"]) and not data.get("force"):
            raise ValueError(f"To isté rozdelenie zisku (rok, dni, príjemcovia a suma) už je v doklade {d['number']} - druhýkrát sa nezapíše")
    entries, pids = [], {}
    for e in c["entries"]:
        pid = pids.setdefault(e["partner"], ledger.get_or_create_partner(cid, {"name": e["partner"]}))
        entries.append({k: v for k, v in e.items() if k != "partner"} | {"partner_id": pid})
    for r in c["rows"]:
        r["partner_id"] = pids.get(r["name"])          # oznámenie § 43 ods. 11 nájde príjemcu podľa id, nie podľa napísaného mena
    did = ledger.create_document(cid, {"kind": "ID", "date_issue": c["decided"], "date_tax": c["decided"], "total": c["total"],
                                       "text": f"Podiely na zisku za rok {c['profit_year']}", "source": "dividendy",
                                       "meta": {"dividends": {k: c[k] for k in ("profit_year", "decided", "paid", "rows", "total", "tax", "net")}}}, actor)
    ledger.post_document(cid, did, entries, "posted" if post else "draft", actor)
    return did


def _sk(d: str) -> str:
    return ".".join(reversed(d.split("-")))


def _eur(v: float) -> str:
    return f"{v:,.2f}".replace(",", " ").replace(".", ",") + " EUR"
