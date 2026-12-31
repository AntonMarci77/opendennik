"""Počiatočné stavy z obratovej predvahy minulého roka (prechod z iného programu).

Predvaha je tabuľka účtov s konečnými stavmi: účet, názov (nepovinný), konečný stav MD a DAL v dvoch stĺpcoch alebo jeden zostatok so znamienkom
(mínus = strana Dal), nepovinne partner, IČO, VS a splatnosť. Pri účtoch 311, 321 a ďalších účtoch saldokonta môže mať každá neuhradená
faktúra vlastný riadok, potom sa s ňou úhrada z banky spáruje.

Z jedného súboru vzniknú dve veci:
  - doklad počiatočných stavov k 1. januáru (súvahové účty proti 701, výsledok z účtov tried 5 a 6 na 431),
  - stĺpec bezprostredne predchádzajúceho obdobia v súvahe a vo výkaze ziskov a strát (tabuľka prior_balances)."""
from __future__ import annotations

import csv
import io
import re
import unicodedata

from . import db, imports, ledger, limits

r2 = ledger.r2
HEAD = {"account": ("ucet", "cislo uctu", "synteticky ucet", "su"), "name": ("nazov", "nazov uctu"), "md": ("konecny stav md", "zostatok md", "ks md", "konecny zostatok md", "md", "ma dat"),
        "d": ("konecny stav dal", "zostatok dal", "ks dal", "ks d", "konecny zostatok dal", "dal", "d"), "ks": ("konecny stav", "konecny zostatok", "zostatok", "saldo", "ks"),
        "partner": ("partner", "firma", "odberatel", "dodavatel"), "ico": ("ico",), "vs": ("vs", "variabilny symbol", "faktura"), "due": ("splatnost", "datum splatnosti")}


def _norm(s) -> str:
    s = unicodedata.normalize("NFD", str(s or "")).encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", s).split())


def _table(raw: bytes) -> list[list[str]]:
    if raw[:2] == b"PK":
        from openpyxl import load_workbook
        limits.office(raw)
        ws = load_workbook(io.BytesIO(raw), read_only=True, data_only=True).worksheets[0]
        return [["" if v is None else v.isoformat()[:10] if hasattr(v, "isoformat") else str(v) for v in row] for row in ws.iter_rows(values_only=True)]
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1250")
    lines = [x for x in text.splitlines() if x.strip()]
    sep = max((";", "\t"), key=lambda c: sum(x.count(c) for x in lines[:20]))
    return [row for row in csv.reader(io.StringIO("\n".join(lines)), delimiter=sep)]


def parse(raw: bytes) -> dict:
    """Riadky predvahy {account, amount (MD mínus D), partner, ico, vs, due} a chyby s číslom riadka."""
    rows, cols, out, errors = _table(raw), None, [], []
    for n, row in enumerate(rows, 1):
        cells = [str(c).strip() for c in row]
        first = re.sub(r"[\s.]", "", cells[0]) if cells else ""
        if cols is None and not re.fullmatch(r"\d{3,}", first):
            names = [_norm(c) for c in cells]
            found = {k: next((names.index(a) for a in al if a in names), None) for k, al in HEAD.items()}
            if found["account"] is not None and (found["ks"] is not None or found["md"] is not None and found["d"] is not None):
                cols = found
            continue
        if cols is None:            # bez hlavičky: účet, [názov], MD, DAL alebo účet, [názov], zostatok
            nums = [i for i, c in enumerate(cells[1:], 1) if re.fullmatch(r"-?[\d\s\u00a0]+([.,]\d+)?", c)]
            if not nums:
                errors.append(f"riadok {n}: chýba suma")
                continue
            cols = {**dict.fromkeys(HEAD), "account": 0, **({"md": nums[0], "d": nums[1]} if len(nums) > 1 else {"ks": nums[0]})}
        get = lambda k: cells[cols[k]] if cols.get(k) is not None and cols[k] < len(cells) else ""
        acct = re.sub(r"\s", "", get("account"))
        if not re.match(r"\d{3}", acct):
            continue                # súčty tried, prázdne riadky a texty
        try:
            amount = r2(ledger.to_num(get("ks"))) if cols.get("ks") is not None and cols.get("md") is None else r2(ledger.to_num(get("md")) - ledger.to_num(get("d")))
            out.append({"line": n, "account": ledger.import_account(acct), "amount": amount, "partner": get("partner") or None, "ico": re.sub(r"\D", "", get("ico")) or None,
                        "vs": ledger.digits(get("vs")) or None, "due": imports._csv_date(get("due")) if get("due") else None})
        except ValueError as ex:
            errors.append(f"riadok {n}: {ex}")
    if cols is None:
        errors.append("v súbore nie je riadok s číslom účtu a sumou")
    # predvaha s analytikami máva aj súčtový riadok syntetického účtu: vynechá sa, ak sa rovná súčtu svojich analytík
    for s in sorted({r["account"] for r in out if "." not in r["account"]}):
        own, parts = [r for r in out if r["account"] == s], [r for r in out if r["account"].startswith(s + ".")]
        if len(own) == 1 and parts and not own[0]["partner"] and abs(own[0]["amount"] - sum(r["amount"] for r in parts)) < 0.005:
            out.remove(own[0])
    return {"rows": [r for r in out if r["amount"]], "errors": errors}


def state(company_id: int, year: int) -> dict:
    ps = db.one("SELECT id, number FROM documents WHERE company_id=? AND kind='PS' AND substr(coalesce(date_tax, date_issue),1,4)=? LIMIT 1", (company_id, str(year)))
    before = db.one("SELECT 1 AS x FROM entries WHERE company_id=? AND status='posted' AND date<? LIMIT 1", (company_id, f"{year}-01-01"))
    n = db.one("SELECT COUNT(*) AS n FROM prior_balances WHERE company_id=? AND year=?", (company_id, year - 1))["n"]
    return {"year": year, "ps": ps, "earlier_entries": bool(before), "prior": n}


def load(company: dict, year: int, raw: bytes, actor: str = "user", dry: bool = True) -> dict:
    """Skontroluje predvahu k 31. 12. roka year - 1 a (dry=False) založí počiatočné stavy roka year a stĺpec minulého obdobia."""
    cid, p, warnings = company["id"], parse(raw), []
    rows, errors = p["rows"], list(p["errors"])
    st = state(cid, year)
    if st["ps"]:
        raise ValueError(f"Rok {year} už má počiatočné stavy (doklad {st['ps']['number']}) - najprv ich zmaž")
    if st["earlier_entries"]:
        raise ValueError(f"Firma má v programe zápisy pred rokom {year} - počiatočné stavy vzniknú uzávierkou roka {year - 1}, nie z predvahy")
    known = {a["number"] for a in db.q("SELECT number FROM accounts WHERE company_id=?", (cid,))}
    errors += [f"riadok {r['line']}: účet {r['account']} nie je v účtovej osnove" for r in rows if r["account"][:3] not in known]
    rows = [r for r in rows if r["account"][0] != "7"]          # 701, 702 a 710 do výkazov nevstupujú
    books = [r for r in rows if r["account"][0] in "01234"]
    result = r2(-sum(r["amount"] for r in rows if r["account"][0] in "56"))
    diff = r2(sum(r["amount"] for r in rows))
    if not books and not errors:
        errors.append("v súbore nie sú súvahové účty (triedy 0 až 4)")
    if abs(diff) >= 0.005:
        errors.append(f"strany MD a DAL sa líšia o {diff:.2f} EUR - predvaha nie je úplná alebo sú v nej súčtové riadky dvakrát")
    has_pl = any(r["account"][0] in "56" for r in rows)
    if not has_pl:
        warnings.append("V súbore nie sú účty nákladov a výnosov (triedy 5 a 6): výkaz ziskov a strát nebude mať stĺpec minulého obdobia. Predvaha má byť pred uzavretím účtovných kníh.")
    if result and any(r["account"][:3] == "431" for r in rows):
        warnings.append(f"Na účte 431 je zostatok a zároveň sú v súbore náklady a výnosy s výsledkom {result:.2f} EUR - skontroluj, či výsledok nie je v predvahe dvakrát")
    open_items = [r for r in books if r["account"][:3] in ledger.SALDO_ACCOUNTS and r["account"][:3] in ("311", "321")]
    if any(not r["partner"] and not r["vs"] for r in open_items):
        warnings.append("Neuhradené faktúry na účtoch 311 a 321 nemajú partnera ani VS: do výkazov idú správne, ale úhrady z banky sa s nimi nespárujú")
    report = {"year": year, "accounts": len({r["account"] for r in books}), "assets": r2(sum(r["amount"] for r in books if r["amount"] > 0)), "result": result, "difference": diff,
              "errors": errors[:30], "error_count": len(errors), "warnings": warnings, "dry": dry, "rows": [{"account": r["account"], "amount": r["amount"], "partner": r["partner"], "vs": r["vs"]} for r in rows]}
    if errors:
        if dry:
            return report
        raise ValueError("Počiatočné stavy sa nezaúčtovali - " + "; ".join(errors[:6]))
    if dry:
        return report
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["doklad", "druh", "datum", "popis", "md", "dal", "suma", "partner", "ico", "vs", "splatnost"])
    items = [*books, *([{"account": "431", "amount": -result, "partner": None, "ico": None, "vs": None, "due": None}] if result else [])]
    for n, r in enumerate(items, 1):
        single = bool(r["partner"] or r["vs"])          # neuhradená faktúra je vlastný doklad so splatnosťou, ostatné účty sú v jednom doklade
        md, d = (r["account"], "701") if r["amount"] > 0 else ("701", r["account"])
        text = "Výsledok hospodárenia v schvaľovaní" if r["account"] == "431" and r["amount"] == -result else "Počiatočný stav"
        w.writerow([f"PS {year}/{n}" if single else f"PS {year}", "PS", f"{year}-01-01", text, md, d, f"{abs(r['amount']):.2f}", r["partner"] or "", r["ico"] or "", r["vs"] or "", r["due"] or ""])
    imports.import_journal(company, buf.getvalue().encode("utf-8"), actor, force=True, file_name=f"predvaha {year - 1}")
    db.run("DELETE FROM prior_balances WHERE company_id=? AND year=?", (cid, year - 1))
    total: dict[str, float] = {}
    for r in rows:
        total[r["account"][:3]] = r2(total.get(r["account"][:3], 0) + r["amount"])
    for a, v in total.items():
        db.insert("prior_balances", {"company_id": cid, "year": year - 1, "account": a, "amount": v})
    db.audit(actor, cid, "import", "opening", None, {"year": year, "accounts": report["accounts"], "result": result})
    return report


def prior(company_id: int, year: int) -> dict[str, float]:
    """Konečné stavy syntetických účtov roka, ktorý firma viedla v inom programe (stĺpec minulého obdobia vo výkazoch)."""
    return {r["account"]: r["amount"] for r in db.q("SELECT account, amount FROM prior_balances WHERE company_id=? AND year=?", (company_id, year))}


def clear(company_id: int, year: int, actor: str = "user") -> int:
    n = db.one("SELECT COUNT(*) AS n FROM prior_balances WHERE company_id=? AND year=?", (company_id, year))["n"]
    db.run("DELETE FROM prior_balances WHERE company_id=? AND year=?", (company_id, year))
    db.audit(actor, company_id, "delete", "prior_balances", None, {"year": year})
    return n
