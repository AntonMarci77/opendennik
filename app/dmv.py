"""Daň z motorových vozidiel podľa zákona č. 361/2014 Z. z. v znení od 1. 1. 2025 (tlačivo DMVv25).

Výpočet ide po riadkoch III. oddielu priznania: r. 13 ročná sadzba z príloh, r. 14 a 15 zvýšenie podľa mesiacov od prvej evidencie
(§ 7 ods. 1; počas roka sa môžu stretnúť dve sadzby), r. 16 a 17 zníženie o 50 % pre hybrid, CNG/LNG a vodík (§ 7 ods. 2),
r. 18 a 19 kombinovaná doprava (§ 7 ods. 3), r. 20 počet mesiacov, r. 21 daň alebo pomerná časť, r. 22 daň za vozidlo.
Zaokrúhľuje sa na eurocenty nadol (§ 12). Sadzby sú v parametri dmv.sadzby.
Mimo rozsahu: výpočet na dni pri autobusoch mimo zmluvy vo verejnom záujme (§ 10 ods. 9), oslobodenie len na časť roka,
iné ako ročné zdaňovacie obdobie (§ 9 ods. 3 až 7) a dodatočné priznanie.
"""
from __future__ import annotations

import calendar
import datetime as dt
from decimal import ROUND_DOWN, Decimal

from . import db, ledger
from .ledger import r2

FUELS = {"std": "spaľovací motor", "el": "len elektrina", "hyb": "hybrid", "gas": "CNG / LNG", "h2": "vodík"}
C = Decimal("0.01")


def _floor(x: Decimal) -> Decimal:
    return x.quantize(C, rounding=ROUND_DOWN)


def params(year: int) -> dict:
    p = db.param("dmv.sadzby", f"{year}-12-31")
    if not p:
        raise ValueError(f"Pre rok {year} nie sú v parametroch sadzby dane z motorových vozidiel")
    return p


def _band(table: list, value: float, col: int = 1):
    for row in table:
        if row[0] is None or value <= row[0]:
            return row[col]
    return None


def annual_rate(v: dict, P: dict) -> tuple[int | None, str]:
    """Ročná sadzba z príloh č. 1 až 1e (r. 13); None a dôvod, ak chýba údaj z dokladu vozidla."""
    cat = v.get("dmv_cat") or ""
    el = v.get("dmv_fuel") == "el"
    if cat[:1] == "O":
        return P["O"].get(cat), ""
    if cat[:1] == "L" or cat == "M1":
        if el:
            return 0, ""
        if not v.get("dmv_ccm"):
            return None, "chýba zdvihový objem valcov"
        return _band(P["L_M1"], float(v["dmv_ccm"])), ""
    if not v.get("dmv_weight") and not (cat == "N1" and el) and not (cat == "N3" and v.get("dmv_body") in ("BC", "BD")):
        return None, "chýba hmotnosť"
    w = float(v.get("dmv_weight") or 0)
    if cat == "N1":
        if el:
            return 0, ""
        rate = _band(P["N1"], w)
        return rate, "" if rate is not None else "hmotnosť nad 3,5 t nepatrí ku kategórii N1"
    if cat in ("M2", "N2"):
        return _band(P["M2_N2"], w), ""
    col = 1 if v.get("dmv_air") else 2
    axles = int(v.get("dmv_axles") or 0)
    if not axles:
        return None, "chýba počet náprav"
    if cat == "N3" and v.get("dmv_body") in ("BC", "BD"):
        if axles not in (2, 3):
            return None, "príloha č. 1d má sadzby len pre 2 a 3 nápravy"
        if not w:
            return P["N3_suprava"]["bez_udaja"][col - 1], ""
        return _band(P["N3_suprava"][str(axles)], w, col), ""
    if cat == "N3" and not v.get("dmv_body"):
        return None, "chýba kód druhu karosérie"
    return _band(P["M3_N3"]["2" if axles <= 2 else "3" if axles == 3 else "4"], w, col), ""


def age_pct(first_reg: str | None, year: int, month: int, P: dict) -> int:
    """Zvýšenie sadzby v % v danom mesiaci: poradie mesiaca od mesiaca prvej evidencie (ten je prvý)."""
    if not first_reg:
        return 0
    f = dt.date.fromisoformat(first_reg)
    n = (year - f.year) * 12 + (month - f.month) + 1
    return _band(P["vek"], max(n, 1))


def months_in(v: dict, year: int) -> tuple[int, int]:
    """Prvý a posledný mesiac roka, v ktorom vozidlo podlieha dani; (0, 0), ak v roku nepodlieha."""
    a, b = 1, 12
    if v.get("dmv_from"):
        f = dt.date.fromisoformat(v["dmv_from"])
        if f.year > year:
            return 0, 0
        if f.year == year:
            a = f.month
    if v.get("dmv_to"):
        t = dt.date.fromisoformat(v["dmv_to"])
        if t.year < year:
            return 0, 0
        if t.year == year:
            b = t.month
    return (a, b) if a <= b else (0, 0)


def vehicle_calc(v: dict, year: int, P: dict) -> dict | None:
    """Riadky III. oddielu za jedno vozidlo; None, ak vozidlo v roku dani nepodlieha."""
    a, b = months_in(v, year)
    if not v.get("dmv_cat") or not a:
        return None
    cat = v["dmv_cat"]
    out = {"vehicle_id": v["id"], "vehicle": {k: v.get(k) for k in ("dmv_ccm", "dmv_kw", "dmv_weight", "dmv_axles", "dmv_body", "dmv_air")}, "plate": v["plate"], "name": v.get("name"), "cat": cat, "first_reg": v.get("dmv_first_reg"), "fuel": v.get("dmv_fuel") or "std",
           "pism": v.get("dmv_pism") or "a", "exempt": v.get("dmv_exempt") or "", "months": b - a + 1,
           "from": f"{year}-{a:02d}-01" if (v.get("dmv_from") or "")[:4] == str(year) else None,
           "to": f"{year}-{b:02d}-{calendar.monthrange(year, b)[1]:02d}" if (v.get("dmv_to") or "")[:4] == str(year) else None,
           "r13": None, "parts": [], "r22": 0.0, "warning": ""}
    if out["exempt"]:
        return out
    rate, why = annual_rate(v, P)
    if rate is None:
        out["warning"] = why or "sadzba sa nedá určiť"
        return out
    aged = cat[:1] != "O"                       # § 7 ods. 1 sa na prípojné vozidlá (§ 6 ods. 6) nevzťahuje
    if aged and not v.get("dmv_first_reg"):
        out["warning"] = "chýba dátum prvej evidencie - počíta sa bez zvýšenia sadzby"
    eco = out["fuel"] in ("hyb", "gas", "h2") and (cat[:1] == "L" or cat in ("M1", "N1"))
    segs: list[list[int]] = []                  # [zvýšenie %, počet mesiacov]
    for m in range(a, b + 1):
        pct = age_pct(v.get("dmv_first_reg"), year, m, P) if aged else 0
        if segs and segs[-1][0] == pct:
            segs[-1][1] += 1
        else:
            segs.append([pct, 1])
    total = Decimal(0)
    for pct, n in segs:
        r15 = _floor(Decimal(rate) * (100 + pct) / 100)
        r17 = _floor(r15 * (100 - P["zlava_pohon"]) / 100) if eco else r15
        r19 = _floor(r17 * (100 - P["zlava_kombi"]) / 100) if v.get("dmv_combined") else r17
        r21 = r19 if (len(segs) == 1 and n == 12) else _floor(n * r19 / 12)
        total += r21
        out["parts"].append({"pct": pct, "r15": float(r15), "r17": float(r17), "r19": float(r19), "months": n, "r21": float(r21)})
    out.update({"r13": rate, "eco": eco, "combined": bool(v.get("dmv_combined")), "r22": float(total)})
    return out


def expected(company_id: int, year: int) -> dict:
    """Predpokladaná daň na rok `year` (§ 10 ods. 2, r. 40 priznania za predošlý rok): ročné sadzby upravené podľa § 7 za vozidlá,
    ktoré sú predmetom dane k 1. januáru a nie sú oslobodené. Pri zmene sadzby počas roka sa berie sadzba platná v januári."""
    P = params(year)
    total, items = Decimal(0), []
    for v in db.q("SELECT * FROM vehicles WHERE company_id=? AND dmv_cat IS NOT NULL AND dmv_cat<>'' ORDER BY plate", (company_id,)):
        a, _ = months_in(v, year)
        if a != 1 or v.get("dmv_exempt"):
            continue
        c = vehicle_calc({**v, "dmv_from": None, "dmv_to": None}, year, P)
        if c and c["parts"]:
            total += Decimal(str(c["parts"][0]["r19"]))
            items.append({"plate": v["plate"], "rate": c["parts"][0]["r19"]})
    amount = float(total)
    lim = P["preddavky"]
    n = 12 if amount > lim["mesacne_nad"] else 4 if amount > lim["stvrtrocne_nad"] else 0
    adv = float(_floor(total / n)) if n else 0.0
    from .vat import shift_to_workday
    sched = []
    for i in range(1, n + 1):
        month = i if n == 12 else i * 3
        due = shift_to_workday(dt.date(year, month, calendar.monthrange(year, month)[1]))
        sched.append({"label": f"{month:02d}/{year}" if n == 12 else f"{i}. štvrťrok {year}", "amount": adv, "due": due.isoformat(),
                      "vs": f"1100{month:02d}{year}" if n == 12 else f"11004{i}{year}"})
    return {"year": year, "amount": amount, "items": items, "frequency": {12: "mesačne", 4: "štvrťročne", 0: "neplatia sa"}[n], "advance": adv, "schedule": sched,
            "vs_trvaly_prikaz": f"110000{year}" if n else ""}


def _accounts(company_id: int, year: int) -> dict:
    u = db.param("dmv.ucty", f"{year}-12-31", {"zavazok": "345", "naklad": "531"})
    own = [a["number"] for a in db.q("SELECT number, name FROM accounts WHERE company_id=? AND number LIKE ?", (company_id, u["zavazok"][:3] + "%"))
           if "motorov" in (a["name"] or "").lower() and a["number"] != u["zavazok"][:3]]
    return {**u, "own": own}


def advances_paid(company_id: int, year: int) -> float:
    """Zaplatené preddavky roka z denníka: obrat MD účtu záväzku z dane mínus začiatočný záväzok (doplatok za minulý rok)."""
    u = _accounts(company_id, year)
    bal = ledger.balances(company_id, f"{year}-12-31", f"{year}-01-01")
    paid = 0.0
    for num, x in bal.items():
        if (num in u["own"]) if u["own"] else num[:3] == u["zavazok"][:3]:
            paid += x["md"] - max(-x["ps"], 0)
    return r2(max(paid, 0))


def calc(company: dict, year: int, paid: float | None = None) -> dict:
    cid = company["id"]
    P = params(year)
    vs = db.q("SELECT * FROM vehicles WHERE company_id=? ORDER BY plate", (cid,))
    rows = [r for r in (vehicle_calc(v, year, P) for v in vs) if r]
    total = float(sum(Decimal(str(r["r22"])) for r in rows))
    journal_paid = advances_paid(cid, year)
    r37 = r2(journal_paid if paid is None else paid)
    diff = r2(total - r37)
    nxt = expected(cid, year + 1)
    from . import taxacct
    from .vat import shift_to_workday
    due = shift_to_workday(dt.date(year + 1, 1, 31)).isoformat()
    pay = None
    if diff > P["neplati_sa_do"]:
        pay = {"prijemca": "Finančné riaditeľstvo Slovenskej republiky", "iban": taxacct.tax_iban(company, "dmv", due), "vs": f"170099{year}", "suma": diff, "splatnost": due}
    posted = db.one("SELECT id, number FROM documents WHERE company_id=? AND source='dmv' AND date_tax=?", (cid, f"{year}-12-31"))
    ended = [v["plate"] for v in vs if v.get("dmv_cat") and v.get("dmv_to") == f"{year - 1}-12-31"]
    missing = [v["plate"] for v in vs if not v.get("dmv_cat")]
    warn = [f"{r['plate']}: {r['warning']}" for r in rows if r["warning"]]
    if diff > 0 and not pay:
        warn.append(f"Daň na úhradu {diff:.2f} EUR nepresahuje {P['neplati_sa_do']} EUR, neplatí sa (§ 10 ods. 15)")
    return {"year": year, "rows": rows, "r35": len(rows), "r36": r2(total), "r37": r37, "journal_paid": journal_paid, "r38": max(diff, 0.0), "r39": max(-diff, 0.0),
            "r40": nxt["amount"], "next": nxt, "current": expected(cid, year), "due": due, "payment": pay, "posted": posted, "ended_before": ended,
            "without_data": missing, "warnings": warn, "accounts": _accounts(cid, year)}


def post(company: dict, year: int, actor: str = "user") -> dict:
    """Zaúčtuje daň roka interným dokladom k 31. 12. (531 / 345). Druhý raz to isté neúčtuje."""
    c = calc(company, year)
    if c["posted"]:
        raise ValueError(f"Daň za rok {year} je už zaúčtovaná dokladom {c['posted']['number']}")
    if c["r36"] <= 0:
        raise ValueError("Daň je nulová, nie je čo účtovať")
    u = c["accounts"]
    date = f"{year}-12-31"
    liab = u["own"][0] if len(u["own"]) == 1 else u["zavazok"]
    doc_id = ledger.create_document(company["id"], {"kind": "ID", "date_issue": date, "date_tax": date, "source": "dmv", "status": "posted",
                                                    "total": c["r36"], "text": f"Daň z motorových vozidiel {year}"}, actor)
    ledger.post_document(company["id"], doc_id, [{"date": date, "md": u["naklad"], "d": liab, "amount": r["r22"], "vehicle_id": r["vehicle_id"],
                                                  "text": f"Daň z motorových vozidiel {year} - {r['plate']}"} for r in c["rows"] if r["r22"] > 0], "posted", actor)
    return {"doc_id": doc_id}
