"""Kniha vrátenia DPH z iných členských štátov (§ 55f zákona o DPH).

Účtovanie podľa usmernenia MF SR č. MF/014716/2006-721 (Finančný spravodajca 4/2006), ako ho uvádza Finančná správa:
  - zahraničná DPH sa pri nákupe účtuje do nákladov (5xx/321) - riadok s kódom REF,
  - nárok na vrátenie najneskôr ku dňu, ku ktorému sa zostavuje závierka: 378/648,
  - vrátená suma 221/378; rozdiel medzi nárokom a priznanou sumou 548/378 (nižšia) alebo 378/648 (vyššia),
  - bez nároku alebo pod limitom štátu vrátenia ostáva DPH v nákladoch.
"""
from __future__ import annotations

import datetime as dt

from . import db, ledger
from .ledger import r2

RECEIVABLE = "378.900"
STATUS = {"prepared": "pripravená", "filed": "podaná", "refunded": "vrátená", "rejected": "zamietnutá"}


def _rows(company_id: int, year: int) -> list[dict]:
    return db.q("""SELECT e.id AS entry_id, e.date, e.md, e.d, e.amount, e.vat_base, e.vat_country AS country, e.refund_claim_id AS claim_id,
                          e.doc_id, d.number AS doc, d.ext_number AS invoice, p.name AS partner, p.ic_dph
                   FROM entries e LEFT JOIN documents d ON d.id=e.doc_id LEFT JOIN partners p ON p.id=e.partner_id
                   WHERE e.company_id=? AND e.vat_code='REF' AND e.status='posted' AND e.date BETWEEN ? AND ?
                   ORDER BY e.vat_country, e.date, e.id""", (company_id, f"{year}-01-01", f"{year}-12-31"))


def register(company_id: int, year: int) -> dict:
    rows = _rows(company_id, year)
    for r in rows:
        r["vat"] = -r["amount"] if r["md"][:2] == "32" else r["amount"]       # dobropis dodávateľa (záväzok na MD) znižuje nárok
        r["base"] = r["vat_base"] if r["vat"] > 0 else -(r["vat_base"] or 0)
        r["skipped"] = r["claim_id"] == -1
    claims = db.q("""SELECT c.*, d.number AS doc FROM refund_claims c LEFT JOIN documents d ON d.id=c.doc_id
                     WHERE c.company_id=? AND c.year=? ORDER BY c.country, c.id""", (company_id, year))
    for c in claims:
        c["status_label"] = STATUS[c["status"]]
    countries = []
    for cc in sorted({r["country"] for r in rows}):
        rs = [r for r in rows if r["country"] == cc]
        countries.append({"country": cc, "rows": rs, "vat": r2(sum(r["vat"] for r in rs)),
                          "open": r2(sum(r["vat"] for r in rs if not r["claim_id"])),
                          "claimed": r2(sum(r["vat"] for r in rs if (r["claim_id"] or 0) > 0)),
                          "skipped": r2(sum(r["vat"] for r in rs if r["skipped"]))})
    deadline = f"{year + 1}-09-30"                  # § 55f ods. 1: do 30. septembra nasledujúceho kalendárneho roka
    today = dt.date.today().isoformat()
    warn = []
    open_total = r2(sum(c["open"] for c in countries))
    if open_total and today > f"{year}-12-31":
        warn.append(f"Za rok {year} je zahraničná DPH {open_total:.2f} bez rozhodnutia - nárok sa účtuje najneskôr ku dňu závierky (378/648), "
                    "alebo ju označ ako neuplatnenú.")
    if open_total and today > deadline:
        warn.append(f"Lehota na podanie žiadosti za rok {year} uplynula {'.'.join(reversed(deadline.split('-')))}.")
    return {"year": year, "deadline": deadline, "countries": countries, "claims": claims, "warnings": warn, "receivable": RECEIVABLE}


def _post(company_id: int, date: str, text: str, rows: list[dict], actor: str) -> int:
    doc_id = ledger.create_document(company_id, {"kind": "ID", "date_issue": date, "date_tax": date, "text": text, "source": "refund",
                                                 "total": r2(sum(r["amount"] for r in rows)), "status": "proposed"}, actor)
    db.run("UPDATE documents SET vs=NULL WHERE id=?", (doc_id,))
    ledger.post_document(company_id, doc_id, [{"date": date, "text": text, **r} for r in rows], "posted", actor)
    return doc_id


def create_claim(company_id: int, country: str, year: int, date: str | None = None, actor: str = "user") -> dict:
    """Nárok na vrátenie za štát a rok zo všetkých ešte nezaradených riadkov: 378/648."""
    country = country.upper()
    rows = [r for r in register(company_id, year)["countries"] if r["country"] == country]
    rows = [r for r in (rows[0]["rows"] if rows else []) if not r["claim_id"]]
    amount = r2(sum(r["vat"] for r in rows))
    if amount <= 0:
        raise ValueError(f"Za {country} {year} nie je žiadna zahraničná DPH na uplatnenie")
    n = db.one("SELECT COUNT(*) AS n FROM refund_claims WHERE company_id=? AND country=? AND year=?", (company_id, country, year))["n"]
    code = f"VR-{country}-{year}" + (f"-{n + 1}" if n else "")
    if not date:        # po skončení roka sa nárok účtuje ku dňu závierky, kým rok nie je uzavretý
        today = dt.date.today().isoformat()
        date = f"{year}-12-31" if today > f"{year}-12-31" and not ledger.year_status(company_id, year)["closed"] else today
    ledger.ensure_account(company_id, RECEIVABLE)
    doc_id = _post(company_id, date, f"Nárok na vrátenie DPH {country} za rok {year} ({code})",
                   [{"md": RECEIVABLE, "d": "648", "amount": amount, "ref": code}], actor)
    cid = db.insert("refund_claims", {"company_id": company_id, "code": code, "country": country, "year": year, "status": "prepared",
                                      "claimed": amount, "date_created": date, "doc_id": doc_id})
    db.run(f"UPDATE entries SET refund_claim_id=? WHERE id IN ({','.join('?' * len(rows))})", (cid, *[r["entry_id"] for r in rows]))
    db.audit(actor, company_id, "refund-claim", "refund", cid, {"code": code, "amount": amount, "rows": len(rows)})
    return db.one("SELECT * FROM refund_claims WHERE id=?", (cid,))


def set_status(company_id: int, claim_id: int, status: str, date: str | None = None, amount: float | None = None, actor: str = "user") -> dict:
    c = db.one("SELECT * FROM refund_claims WHERE id=? AND company_id=?", (claim_id, company_id))
    if not c:
        raise ValueError("Žiadosť neexistuje")
    if c["status"] in ("refunded", "rejected"):
        raise ValueError("Žiadosť je už uzavretá")
    date = date or dt.date.today().isoformat()
    if status == "filed":
        db.update("refund_claims", claim_id, {"status": "filed", "date_filed": date})
    elif status in ("refunded", "rejected"):
        got = 0.0 if status == "rejected" else r2(amount)
        if status == "refunded" and got <= 0:
            raise ValueError("Zadaj vrátenú sumu")
        diff = r2(c["claimed"] - got)
        if diff > 0:        # priznané menej, ako sa žiadalo
            _post(company_id, date, f"Rozdiel medzi nárokom a vrátenou DPH ({c['code']})", [{"md": "548", "d": RECEIVABLE, "amount": diff, "ref": c["code"]}], actor)
        elif diff < 0:
            _post(company_id, date, f"Vrátená DPH nad pôvodný nárok ({c['code']})", [{"md": RECEIVABLE, "d": "648", "amount": -diff, "ref": c["code"]}], actor)
        db.update("refund_claims", claim_id, {"status": status, "refunded": got, "date_closed": date})
    else:
        raise ValueError("Stav môže byť filed, refunded alebo rejected")
    db.audit(actor, company_id, "refund-status", "refund", claim_id, {"status": status, "amount": amount})
    return db.one("SELECT * FROM refund_claims WHERE id=?", (claim_id,))


def delete_claim(company_id: int, claim_id: int, actor: str = "user") -> None:
    """Zruší pripravenú žiadosť: zmaže zápis 378/648 a riadky vráti medzi nezaradené."""
    c = db.one("SELECT * FROM refund_claims WHERE id=? AND company_id=?", (claim_id, company_id))
    if not c or c["status"] != "prepared":
        raise ValueError("Zrušiť sa dá len pripravená žiadosť")
    db.run("UPDATE entries SET refund_claim_id=NULL WHERE company_id=? AND refund_claim_id=?", (company_id, claim_id))
    db.run("DELETE FROM entries WHERE doc_id=?", (c["doc_id"],))
    db.run("DELETE FROM documents WHERE id=?", (c["doc_id"],))
    db.run("DELETE FROM refund_claims WHERE id=?", (claim_id,))
    db.audit(actor, company_id, "refund-delete", "refund", claim_id, {"code": c["code"]})


def skip(company_id: int, entry_ids: list[int], on: bool = True) -> None:
    """Riadky bez nároku alebo pod limitom štátu vrátenia: ostávajú v nákladoch a do žiadosti nejdú."""
    for i in entry_ids:
        db.run("UPDATE entries SET refund_claim_id=? WHERE id=? AND company_id=? AND vat_code='REF' AND COALESCE(refund_claim_id, 0) <= 0",
               (-1 if on else None, int(i), company_id))
