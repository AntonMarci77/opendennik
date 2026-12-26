"""Vystavené faktúry a zálohové faktúry: riadky, súčty, číslovanie, QR kód PAY by square, PDF.

Faktúra (FV) sa účtuje 311/6xx a 311/343. Zálohová faktúra (ZV) nie je účtovný ani daňový doklad -
je to výzva na úhradu; prijatá platba sa z výpisu spáruje podľa variabilného symbolu na 221/324.
"""
from __future__ import annotations

import binascii
import datetime as dt
import json
import logging
import lzma
import re
import struct
from pathlib import Path

from . import db, exports, ledger
from .ledger import r2, to_num

FONTS = Path(__file__).parent / "fonts"
# merné jednotky a ich kódy UN/ECE Rec. 20 pre Peppol; jednotka bez kódu ide ako C62 (kus)
UNITS = {"ks": "C62", "hod": "HUR", "deň": "DAY", "týždeň": "WEE", "mes": "MON", "rok": "ANN", "km": "KMT", "m": "MTR", "m2": "MTK",
         "m3": "MTQ", "kg": "KGM", "g": "GRM", "t": "TNE", "l": "LTR", "bal": "XPK", "sada": "SET", "pár": "PR", "osoba": "C62",
         "noc": "C62", "strana": "C62", "licencia": "C62", "paušál": "C62", "projekt": "C62"}
TITLES = {"FV": "Faktúra", "ZV": "Zálohová faktúra"}
# slovná informácia na faktúre podľa § 74 ods. 1 písm. h) a k) zákona o DPH
VAT_NOTES = {"VPDP": "prenesenie daňovej povinnosti", "VEUS": "prenesenie daňovej povinnosti",
             "VEUT": "dodanie je oslobodené od dane", "VEX": "dodanie je oslobodené od dane", "VOSL": "dodanie je oslobodené od dane"}


# Anglická verzia faktúry: slovenský text tlače -> anglický. Čísla a dátumy ostávajú v slovenskom tvare.
PDF_EN = {
    "Faktúra": "Invoice", "Zálohová faktúra": "Advance invoice", "Faktúra k prijatej platbe": "Invoice for payment received", "Opravná faktúra": "Credit note",
    "{0} č. {1}": "{0} no. {1}", "DPH spolu v EUR": "Total VAT in EUR", "Kurz ECB z {0}": "ECB rate of {0}",
    "Daňový doklad k platbe prijatej pred dodaním, k zálohovej faktúre č. {0}. Neuhrádzajte, suma je zaplatená.":
        "Tax document for a payment received before the supply, for advance invoice no. {0}. Do not pay, the amount has been paid.",
    "Oprava faktúry č. {0} zo dňa {1}. Uvedené sú rozdiely oproti pôvodnej faktúre.":
        "Correction of invoice no. {0} dated {1}. The differences from the original invoice are shown.",
    "Zálohová faktúra nie je daňovým dokladom. Faktúru vystavíme po prijatí platby.":
        "An advance invoice is not a tax document. We will issue the invoice after the payment is received.",
    "Dodávateľ": "Supplier", "Odberateľ": "Customer", "Dodávateľ nie je platiteľom DPH.": "The supplier is not a VAT payer.",
    "IČO: {0}": "Reg. no.: {0}", "DIČ: {0}": "Tax ID: {0}", "IČ DPH: {0}": "VAT ID: {0}",
    "Dátum vystavenia": "Issue date", "Dátum prijatia platby": "Payment received on", "Dátum dodania": "Date of supply", "Dátum splatnosti": "Due date",
    "Variabilný symbol": "Variable symbol", "Objednávka": "Order", "Popis": "Description", "Množstvo": "Quantity", "MJ": "Unit", "Cena za MJ": "Unit price",
    "Základ": "Base", "DPH": "VAT", "Spolu": "Total", "Sadzba": "Rate", "Platba prijatá {0}": "Payment received {0}",
    "Odpočet preddavku, faktúra {0}, {1} %": "Advance deducted, invoice {0}, {1} %", "Uhradené preddavkom k ZF {0}": "Paid in advance against advance invoice {0}",
    "Na vrátenie": "To refund", "Na úhradu": "To pay", "Slovná informácia podľa § 74 zákona o DPH: ": "Statement under § 74 of the Slovak VAT Act: ",
    "prenesenie daňovej povinnosti": "Reverse charge (prenesenie daňovej povinnosti)",
    "dodanie je oslobodené od dane": "VAT exempt supply (dodanie je oslobodené od dane)", "Vystavil: {0}": "Issued by: {0}",
}


DRAFT = "N"       # predpona radu návrhov: NFV2026-0001, NZV2026-0001


def is_draft_number(kind: str, number: str | None) -> bool:
    return (number or "").startswith(DRAFT + kind)


def _assign_number(cid: int, kind: str, doc_id: int) -> None:
    """Poradové číslo z radu faktúr a z neho číslo faktúry a variabilný symbol - pri vystavení."""
    d = db.one("SELECT date_issue FROM documents WHERE id=?", (doc_id,))
    number = ledger.next_number(cid, kind, d["date_issue"])
    num = customer_number(kind, number)
    db.run("UPDATE documents SET number=?, ext_number=?, vs=? WHERE id=?", (number, num, num, doc_id))


def issue_draft(company: dict, doc_id: int, actor: str = "user") -> None:
    """Návrh faktúry s dočasným číslom schválený inde ako vo formulári faktúry (Doklady, hromadné schválenie, uzávierka mesiaca):
    pridelí poradové číslo a riadky vyrobí nanovo, aby text a variabilný symbol v denníku niesli skutočné číslo faktúry."""
    doc = db.one("SELECT * FROM documents WHERE id=? AND company_id=?", (doc_id, company["id"]))
    inv = json.loads(doc["meta"] or "{}").get("invoice") or {}
    save(company, {"kind": doc["kind"], "partner_id": doc["partner_id"], "date_issue": doc["date_issue"], "date_tax": doc["date_tax"],
                   "date_due": doc["date_due"], "text": doc["text"], "lines": inv.get("lines") or [], "note": inv.get("note"), "order": inv.get("order"),
                   "advance_of": inv.get("advance_of"), "corrects": (inv.get("corrects") or {}).get("id"), "iban": inv.get("iban"), "currency": doc.get("currency") or "EUR", "post": True}, actor, doc_id, True)


def customer_number(kind: str, number: str) -> str:
    """FV2026-0007 -> 20260007, ZV2026-0007 -> 202690007 (vlastný rad, aby sa variabilné symboly nekrížili)."""
    year, seq = number[2:6], number.split("-")[-1]
    return f"{year}{'9' if kind == 'ZV' else ''}{seq}"


def compute(company: dict, lines: list[dict]) -> dict:
    """Riadky (text, qty, unit, price, vat_code, account) -> základ po riadkoch, rekapitulácia DPH po kódoch, suma."""
    codes = {c["code"]: c for c in db.q("SELECT * FROM vat_codes WHERE side='out'")}
    payer = bool(company.get("vat_payer"))
    out, recap = [], {}
    for ln in lines:
        text = (ln.get("text") or "").strip()
        qty = to_num(ln["qty"]) if ln.get("qty") not in (None, "") else 1.0         # prázdne množstvo = 1, nula je chyba
        base = r2(qty * to_num(ln.get("price")))
        if not text and not base:
            continue
        if not text:
            raise ValueError("Riadok faktúry nemá text")
        if not qty:
            raise ValueError(f"Riadok '{text}': množstvo nemôže byť 0")
        code = None
        if payer:
            code = codes.get((ln.get("vat_code") or "").strip().upper())
            if not code:
                raise ValueError(f"Riadok '{text}': chýba kód DPH (V23, V19, V5, VEUT, VEUS, VEX, VPDP, VOSL)")
        rate = code["rate"] if code else 0
        out.append({"text": text, "qty": qty, "unit": (ln.get("unit") or "ks").strip(), "price": to_num(ln.get("price")), "base": base,
                    "vat_code": code["code"] if code else None, "rate": rate, "account": (ln.get("account") or "602").strip(),
                    "center": ln.get("center") or None})
        g = recap.setdefault(code["code"] if code else "", {"vat_code": code["code"] if code else None, "rate": rate, "base": 0.0})
        g["base"] = r2(g["base"] + base)
    for g in recap.values():
        g["vat"] = r2(g["base"] * g["rate"] / 100)
        g["total"] = r2(g["base"] + g["vat"])
    rec = list(recap.values())
    return {"lines": out, "recap": rec, "base": r2(sum(g["base"] for g in rec)), "vat": r2(sum(g["vat"] for g in rec)),
            "total": r2(sum(g["total"] for g in rec))}


def _posting_lines(calc: dict, text: str) -> list[dict]:
    """Riadky faktúry zoskupené podľa účtu, kódu DPH a strediska; DPH kódu sa rozdelí tak, aby sedela s rekapituláciou."""
    groups: dict[tuple, float] = {}
    for ln in calc["lines"]:
        k = (ln["account"], ln["vat_code"], ln["center"])
        groups[k] = r2(groups.get(k, 0) + ln["base"])
    out = []
    for g in calc["recap"]:
        keys = [k for k in groups if k[1] == g["vat_code"]]
        left = g["vat"]
        for i, k in enumerate(keys):
            vat = left if i == len(keys) - 1 else r2(g["vat"] * groups[k] / g["base"]) if g["base"] else 0
            left = r2(left - vat)
            out.append({"account": k[0], "base": groups[k], "vat_code": k[1], "vat": vat, "center": k[2], "text": text})
    return out


def save(company: dict, data: dict, actor: str = "user", doc_id: int | None = None, may_post: bool = True) -> int:
    """Uloží faktúru. post = vystaviť a zaúčtovať (len kto smie účtovať). issue = vystaviť bez zaúčtovania (klient): faktúra
    dostane číslo z radu a je hotová pre odberateľa, jej riadky v denníku čakajú ako návrh na schválenie účtovníkom."""
    cid, kind = company["id"], data.get("kind") or "FV"
    if kind not in TITLES:
        raise ValueError("Vystaviť sa dá faktúra (FV) alebo zálohová faktúra (ZV)")
    partner_id = data.get("partner_id")
    if not partner_id and data.get("partner"):
        p = data["partner"]
        partner_id = ledger.get_or_create_partner(cid, p if isinstance(p, dict) else {"name": p})
    if not partner_id:
        raise ValueError("Chýba odberateľ")
    calc = compute(company, data.get("lines") or [])
    if not calc["lines"]:
        raise ValueError("Faktúra nemá riadky")
    issue = data.get("date_issue") or dt.date.today().isoformat()
    due = data.get("date_due") or (dt.date.fromisoformat(issue) + dt.timedelta(days=int(company.get("due_days") or 14))).isoformat()
    fields = {"partner_id": partner_id, "date_issue": issue, "date_tax": (data.get("date_tax") or issue) if kind == "FV" else issue,
              "date_due": due, "total": calc["total"], "text": (data.get("text") or calc["lines"][0]["text"])[:200]}
    inv = {**calc, "note": data.get("note") or None, "order": data.get("order") or None}
    cur = str(data.get("currency") or "EUR").strip().upper()
    if len(cur) != 3 or not cur.isalpha():
        raise ValueError("Mena faktúry je trojpísmenový kód (EUR, USD, CZK)")
    pay_iban = (data.get("iban") or "").replace(" ", "").upper()
    if pay_iban:        # účet na úhradu: bankový účet firmy v eurách alebo v mene faktúry
        from . import bank
        if not any(b["iban"] == pay_iban and (b.get("currency") or "EUR") in ("EUR", cur) for b in bank.accounts(cid)):
            raise ValueError("Účet na úhradu faktúry musí byť bankový účet firmy v eurách alebo v mene faktúry (Nastavenia, Bankové účty)")
        inv["iban"] = pay_iban
    old = json.loads(db.one("SELECT meta FROM documents WHERE id=?", (doc_id,))["meta"] or "{}").get("invoice", {}) if doc_id else {}
    if old.get("type") == "advance":
        raise ValueError("Faktúra k prijatej platbe sa neupravuje - zmaž ju a vyhotov znova zo zálohovej faktúry")
    zv_id = data.get("advance_of") or old.get("advance_of")
    adv = _settlement(company, int(zv_id), calc["total"], doc_id) if kind == "FV" and zv_id else None
    if adv:
        inv.update({"type": "final", "advance_of": adv["zv_id"], "advance": adv, "to_pay": r2(calc["total"] - adv["cleared"])})
    corr_id = data.get("corrects") or (old.get("corrects") or {}).get("id")
    corr = None
    if kind == "FV" and corr_id:        # opravná faktúra (§ 71 ods. 2): rozdiel ide do obdobia vyhotovenia (§ 25 ods. 3)
        o = db.one("SELECT id, ext_number, vs, date_issue, date_tax, currency, fx_rate, meta FROM documents WHERE id=? AND company_id=? AND kind='FV'", (int(corr_id), cid))
        if not o:
            raise ValueError("Pôvodná faktúra neexistuje")
        corr = {"id": o["id"], "number": o["ext_number"], "vs": o["vs"], "date": o["date_issue"], "date_tax": o["date_tax"] or o["date_issue"]}      # date_tax: deň dodania pôvodnej faktúry (§ 85o ods. 22)
        inv.update({"type": "credit", "corrects": corr, "to_pay": calc["total"]})
        fields["date_tax"] = issue
        if (o["currency"] or "EUR") != cur:
            raise ValueError(f"Opravná faktúra musí byť v mene pôvodnej faktúry ({o['currency'] or 'EUR'})")
    fields.update(currency=cur, fx_rate=None)
    if cur != "EUR":    # faktúra v cudzej mene: základ dane a daň sa prepočítajú kurzom z dňa pred vznikom daňovej povinnosti (§ 26 ods. 1 zákona o DPH)
        if kind != "FV" or zv_id:
            raise ValueError("Zálohová faktúra a vyúčtovanie preddavku v cudzej mene nie sú riešené - vystav ich v eurách")
        from . import fx
        if corr:        # oprava základu dane: kurz, ktorý sa použil pri vzniku daňovej povinnosti (§ 26 ods. 1 posledná veta)
            k = {"rate": o["fx_rate"], "rate_date": (json.loads(o["meta"] or "{}").get("invoice", {}).get("fx") or {}).get("rate_date")}
        else:
            k = fx.get(cur, (dt.date.fromisoformat(fields["date_tax"]) - dt.timedelta(days=1)).isoformat())
        fields["fx_rate"] = k["rate"]
        inv["fx"] = {"currency": cur, "rate": k["rate"], "rate_date": k["rate_date"]}
    kept = json.loads(db.one("SELECT meta FROM documents WHERE id=?", (doc_id,))["meta"] or "{}") if doc_id else {}
    book = ledger.book_choice(cid, {**fields, "kind": kind, "meta": kept}, data)          # dodanie pred prvým rokom v programe
    if doc_id:
        doc = db.one("SELECT * FROM documents WHERE id=? AND company_id=?", (doc_id, cid))
        if not doc or doc["kind"] != kind:
            raise ValueError("Doklad neexistuje")
        if doc["status"] == "posted":
            raise ValueError("Vystavený doklad treba pred úpravou vrátiť do návrhu")
        meta = json.loads(doc["meta"] or "{}")
        db.update("documents", doc_id, {**fields, "meta": json.dumps({**meta, "invoice": inv, **({"book": book} if book else {})}, ensure_ascii=False)})
    else:
        # návrh dostane dočasné číslo z vlastného radu (NFV2026-0001); poradové číslo faktúry až pri vystavení,
        # aby zmazaný návrh nenechal v rade faktúr dieru
        draft_no = None if data.get("post") and may_post else ledger.next_number(cid, DRAFT + kind, issue)
        doc_id = ledger.create_document(cid, {**fields, "kind": kind, "status": "proposed", "meta": {"invoice": inv, **({"book": book} if book else {})}, "number": draft_no}, actor)
        num = draft_no or customer_number(kind, db.one("SELECT number FROM documents WHERE id=?", (doc_id,))["number"])
        db.run("UPDATE documents SET ext_number=?, vs=? WHERE id=?", (num, None if draft_no else num, doc_id))
    post = bool(data.get("post")) and may_post
    issue = bool(data.get("issue")) and not post
    if (post or issue) and is_draft_number(kind, db.one("SELECT number FROM documents WHERE id=?", (doc_id,))["number"]):
        _assign_number(cid, kind, doc_id)
    if issue:
        meta = json.loads(db.one("SELECT meta FROM documents WHERE id=?", (doc_id,))["meta"] or "{}")
        meta["invoice"]["issued"] = {"by": actor, "at": dt.datetime.now().isoformat(timespec="minutes")}
        db.run("UPDATE documents SET meta=? WHERE id=?", (json.dumps(meta, ensure_ascii=False), doc_id))
        db.audit(actor, cid, "issue", "document", doc_id)
    doc = db.one("SELECT * FROM documents WHERE id=?", (doc_id,))
    if kind == "FV":
        label = f"Opravná faktúra {doc['ext_number']} k {corr['number']}" if corr else f"Faktúra {doc['ext_number']}"
        lines = _posting_lines(calc, f"{label} - {fields['text']}"[:200])
        for ln in lines:
            if ln["center"]:
                c = db.one("SELECT id FROM centers WHERE company_id=? AND code=?", (cid, ln["center"]))
                ln["center_id"] = c["id"] if c else None
        ents = ledger.build_invoice_entries(company, {**doc, "pair_ref": corr["vs"] if corr else None}, lines)
        if adv:     # faktúra je na 311 celá; preddavok sa zúčtuje 324/311 a daň z faktúr k prijatej platbe sa stornuje 343/324
            day = ents[0].get("date") or doc["date_issue"]
            for dp in adv["docs"]:
                ents += [{"date": day, "md": "343", "d": "324", "amount": g["vat"], "vat_code": g["vat_code"], "vat_part": "D", "vat_base": g["base"],
                          "partner_id": partner_id, "ref": adv["zv_vs"], "text": f"Odpočet DPH z preddavku - faktúra k prijatej platbe {dp['number']}"}
                         for g in dp["recap"] if g["vat"]]
            if adv["cleared"]:
                ents.append({"date": day, "md": "324", "d": "311", "amount": adv["cleared"], "partner_id": partner_id, "ref": adv["zv_vs"],
                             "ref_d": doc["vs"], "text": f"Zúčtovanie preddavku - zálohová faktúra {adv['zv_number']}"})
            db.update("documents", doc_id, {"ai_note": "; ".join(adv["notes"]) or None})
        ledger.post_document(cid, doc_id, ents, "posted" if post else "draft", actor)
        if issue:       # účtovník pri schvaľovaní vidí, že faktúra už odišla odberateľovi
            db.update("documents", doc_id, {"ai_note": "; ".join(x for x in (db.one("SELECT ai_note FROM documents WHERE id=?", (doc_id,))["ai_note"],
                                                                       f"Faktúru vystavil klient ({actor}) - odberateľ ju už má, čaká na schválenie") if x)})
        if cur != "EUR":    # daň spolu v eurách na faktúru (§ 74 ods. 1 písm. i) zákona o DPH) - presne tá, ktorá je v denníku
            v = db.one("""SELECT COALESCE(SUM(CASE WHEN d LIKE '343%' THEN amount WHEN md LIKE '343%' THEN -amount ELSE 0 END), 0) AS s
                          FROM entries WHERE doc_id=? AND vat_part='D'""", (doc_id,))["s"]
            meta = json.loads(db.one("SELECT meta FROM documents WHERE id=?", (doc_id,))["meta"] or "{}")
            meta["invoice"]["vat_eur"] = r2(v)
            db.run("UPDATE documents SET meta=? WHERE id=?", (json.dumps(meta, ensure_ascii=False), doc_id))
    elif post or issue:      # zálohová faktúra sa neúčtuje, len vystaví
        db.run("UPDATE documents SET status='posted', posted_by=?, posted_at=CURRENT_TIMESTAMP WHERE id=?", (actor, doc_id))
        db.audit(actor, cid, "issue", "document", doc_id)
    return doc_id


def advance_payments(company_id: int, vs: str | None, partner_id: int | None) -> list[dict]:
    """Prijaté platby k zálohovej faktúre: zápisy v prospech 324 s jej partnerom a variabilným symbolom (bez storna DPH 343/324)."""
    if not vs:
        return []
    return db.q("""SELECT date, amount FROM entries WHERE company_id=? AND status='posted' AND d LIKE '324%'
                   AND md NOT LIKE '343%' AND ref=? AND partner_id IS ? ORDER BY date""", (company_id, vs, partner_id))


def advance_paid(company_id: int, vs: str | None, partner_id: int | None) -> float:
    return r2(sum(p["amount"] for p in advance_payments(company_id, vs, partner_id)))


def linked(company_id: int, zv_id: int) -> list[dict]:
    """Faktúry k prijatej platbe a vyúčtovacia faktúra naviazané na zálohovú faktúru."""
    rows = db.q("""SELECT id, number, ext_number, total, status, meta FROM documents WHERE company_id=? AND kind='FV'
                   AND json_extract(meta, '$.invoice.advance_of')=? ORDER BY id""", (company_id, zv_id))
    return [{**{k: r[k] for k in ("id", "number", "ext_number", "total", "status")}, "type": json.loads(r["meta"])["invoice"].get("type"),
             "invoice": json.loads(r["meta"])["invoice"]} for r in rows]


def _zv(company_id: int, zv_id: int) -> dict:
    zv = db.one("SELECT * FROM documents WHERE id=? AND company_id=? AND kind='ZV'", (zv_id, company_id))
    if not zv or zv["status"] != "posted":
        raise ValueError("Zálohová faktúra neexistuje alebo nie je vystavená")
    return zv


def advance_invoice(company: dict, zv_id: int, actor: str = "user") -> int:
    """Faktúra k prijatej platbe (§ 19 ods. 4 a § 73 zákona o DPH): daň z prijatej platby 324/343, základ ide len do evidencie DPH."""
    cid = company["id"]
    zv = _zv(cid, zv_id)
    if not company.get("vat_payer"):
        raise ValueError("Faktúra k prijatej platbe sa vyhotovuje len u platiteľa DPH")
    pays = advance_payments(cid, zv["vs"], zv["partner_id"])
    done = r2(sum(l["total"] for l in linked(cid, zv_id) if l["type"] == "advance"))
    amount = r2(sum(p["amount"] for p in pays) - done)
    if amount <= 0:
        raise ValueError("K zálohovej faktúre nie je prijatá platba, ku ktorej ešte nebola vyhotovená faktúra")
    paid_on = pays[-1]["date"]
    zinv = json.loads(zv["meta"])["invoice"]
    lines, recap, left = [], [], amount
    for i, g in enumerate(zinv["recap"]):
        share = left if i == len(zinv["recap"]) - 1 else r2(amount * g["total"] / zinv["total"])
        left = r2(left - share)
        vat = r2(share * g["rate"] / (100 + g["rate"]))
        base = r2(share - vat)
        recap.append({"vat_code": g["vat_code"], "rate": g["rate"], "base": base, "vat": vat, "total": share})
        lines.append({"text": f"Platba prijatá {_dsk(paid_on)} k zálohovej faktúre č. {zv['ext_number']}", "qty": 1.0, "unit": "ks", "price": base,
                      "base": base, "vat_code": g["vat_code"], "rate": g["rate"], "account": "324", "center": None})
    if not any(g["vat"] for g in recap):
        raise ValueError("Zálohová faktúra nemá riadky so sadzbou dane - daňovú povinnosť z platby treba posúdiť ručne")
    today = dt.date.today().isoformat()
    inv = {"type": "advance", "advance_of": zv_id, "zv_number": zv["ext_number"], "paid_on": paid_on, "lines": lines, "recap": recap,
           "base": r2(sum(g["base"] for g in recap)), "vat": r2(sum(g["vat"] for g in recap)), "total": amount, "to_pay": 0.0, "note": None, "order": None}
    doc_id = ledger.create_document(cid, {"kind": "FV", "partner_id": zv["partner_id"], "date_issue": today, "date_tax": paid_on, "date_due": today,
                                          "total": amount, "text": f"Faktúra k prijatej platbe - zálohová faktúra {zv['ext_number']}",
                                          "status": "proposed", "meta": {"invoice": inv}}, actor)
    num = customer_number("FV", db.one("SELECT number FROM documents WHERE id=?", (doc_id,))["number"])
    db.run("UPDATE documents SET ext_number=?, vs=? WHERE id=?", (num, num, doc_id))
    rows = [{"date": paid_on, "md": "324", "d": "343", "amount": g["vat"], "vat_code": g["vat_code"], "vat_part": "D", "vat_base": g["base"],
             "partner_id": zv["partner_id"], "ref": zv["vs"], "text": f"DPH z prijatej platby - faktúra {num} k zálohovej faktúre {zv['ext_number']}"}
            for g in recap if g["vat"]]
    ledger.post_document(cid, doc_id, rows, "posted", actor)
    return doc_id


def _settlement(company: dict, zv_id: int, total: float, fv_id: int | None) -> dict:
    """Čo sa vo vyúčtovacej faktúre odpočíta: prijaté platby a daň už priznaná faktúrami k prijatej platbe."""
    cid = company["id"]
    zv = _zv(cid, zv_id)
    links = linked(cid, zv_id)
    other = [l for l in links if l["type"] == "final" and l["id"] != fv_id]
    if other:
        raise ValueError(f"Zálohová faktúra je už vyúčtovaná faktúrou {other[0]['ext_number']}")
    pays = advance_payments(cid, zv["vs"], zv["partner_id"])
    paid = r2(sum(p["amount"] for p in pays))
    dps = [{"number": l["ext_number"], "recap": l["invoice"]["recap"], "total": l["total"]} for l in links if l["type"] == "advance" and l["status"] == "posted"]
    notes = []
    if company.get("vat_payer") and paid and r2(sum(d["total"] for d in dps)) < paid:
        notes.append(f"k prijatej platbe {paid:.2f} ({_dsk(pays[-1]['date'])}) nie je vyhotovená faktúra k prijatej platbe na celú sumu - "
                     "skontroluj daňovú povinnosť z platby (§ 19 ods. 4 zákona o DPH)")
    if paid > total:
        notes.append(f"prijatý preddavok {paid:.2f} je vyšší ako faktúra {total:.2f} - rozdiel ostáva na 324")
    return {"zv_id": zv_id, "zv_number": zv["ext_number"], "zv_vs": zv["vs"], "paid": paid, "cleared": min(paid, total), "docs": dps, "notes": notes}


# ---------------------------------------------------------------- PAY by square

def pay_by_square(amount: float, iban: str, bic: str = "", vs: str = "", due: str | None = None, name: str = "",
                  note: str = "", ks: str = "", ss: str = "", currency: str = "EUR") -> str:
    """Reťazec pre QR kód PAY by square (platobný príkaz, jeden účet). due = RRRR-MM-DD."""
    clean = lambda s: (s or "").replace("\t", " ").strip()
    data = "\t".join(["", "1", "1", f"{amount:.2f}", currency, (due or "").replace("-", ""), clean(vs), clean(ks), clean(ss), "",
                      clean(note)[:140], "1", clean(iban).replace(" ", ""), clean(bic), "0", "0", clean(name)[:70], "", ""]).encode("utf-8")
    body = struct.pack("<I", binascii.crc32(data)) + data
    packed = lzma.compress(body, format=lzma.FORMAT_RAW,
                           filters=[{"id": lzma.FILTER_LZMA1, "lc": 3, "lp": 0, "pb": 2, "dict_size": 128 * 1024}])
    raw = b"\x00\x00" + struct.pack("<H", len(body)) + packed
    bits = "".join(f"{b:08b}" for b in raw)
    bits += "0" * (-len(bits) % 5)
    return "".join("0123456789ABCDEFGHIJKLMNOPQRSTUV"[int(bits[i:i + 5], 2)] for i in range(0, len(bits), 5))


def _dsk(d: str | None) -> str:
    return ".".join(reversed(d.split("-"))) if d else ""


def _inv(doc: dict) -> dict:
    return (json.loads(doc["meta"]) if isinstance(doc.get("meta"), str) else doc.get("meta") or {}).get("invoice") or {}


def company_for(company: dict, doc: dict) -> dict:
    """Firma s účtom na úhradu zvoleným pri faktúre (jeden z jej bankových účtov); bez voľby platí IBAN firmy."""
    iban = (_inv(doc).get("iban") or "").replace(" ", "").upper()
    if not iban or iban == (company.get("iban") or "").replace(" ", "").upper():
        return company
    return {**company, "iban": iban, "bic": None}


def amount_due(doc: dict) -> float:
    """Suma na úhradu: faktúra k prijatej platbe 0, vyúčtovacia faktúra bez zúčtovaného preddavku."""
    inv = _inv(doc)
    return inv["to_pay"] if inv.get("to_pay") is not None else doc["total"]


def payment_qr(company: dict, doc: dict) -> str | None:
    iban = (company.get("iban") or "").replace(" ", "")
    amount = amount_due(doc)
    if not exports.iban_ok(iban) or amount <= 0 or (doc.get("currency") or "EUR") != "EUR":
        return None
    return pay_by_square(amount, iban, exports.bic_of(iban, company.get("bic")) or "", doc.get("vs") or "", doc.get("date_due"),
                         company["name"], f"{TITLES.get(doc['kind'], 'Doklad')} {doc.get('ext_number') or doc['number']}")


PAY_LOGO = {k: Path(__file__).parent / "data" / f"pay-by-square-{k}.svg" for k in ("print", "screen")}
# Rozmery z Logo manuálu PAY by square 1.0.4: tlač odporúčaná veľkosť 37,254 x 43,657 mm s 36 mm na kód (strana 12), pokojná zóna 4 moduly.
# Logo je povinné pri každom kóde (podmienky SBA, body 2.2.4 a 2.3); jeho tvar, farby ani pomer strán sa nesmú meniť.
LOGO_W, LOGO_H, QR_MM, QUIET = 37.254, 43.657, 36.0, 4
logging.getLogger("fpdf.svg").setLevel(logging.ERROR)      # súbor loga nesie údaj o pôvode (metadata), fpdf by pri každom PDF zapísal, že ho nepozná


def _runs(text: str) -> tuple[int, list[tuple[int, int, int]]]:
    """Počet modulov strany a súvislé úseky (stĺpec, riadok, dĺžka): kreslia sa naraz, aby medzi modulmi nevznikali vlasové medzery."""
    import segno
    m, out = segno.make(text, error="m", micro=False).matrix, []
    for r, row in enumerate(m):
        c = 0
        while c < len(row):
            e = c
            while e < len(row) and row[e]:
                e += 1
            if e > c:
                out.append((c, r, e - c))
            c = e + 1
    return len(m), out


def _draw_pay_qr(f, text: str, x: float, y: float) -> None:
    """Platobný QR kód s logom PAY by square (rám s názvom) v odporúčanej veľkosti na tlač."""
    n, runs = _runs(text)
    size, off = QR_MM / (n + 2 * QUIET), (LOGO_W - QR_MM) / 2
    f.image(str(PAY_LOGO["print"]), x=x, y=y, w=LOGO_W, h=LOGO_H)
    f.set_fill_color(0)
    for c, r, k in runs:
        f.rect(x + off + (QUIET + c) * size, y + off + (QUIET + r) * size, k * size, size + 0.03, style="F")


def qr_svg(text: str) -> str:
    """Platobný QR kód na obrazovku: kód s pokojnou zónou a pod ním logo PAY by square vpravo (Logo manuál, strana 9)."""
    n, runs = _runs(text)
    side = n + 2 * QUIET
    logo = PAY_LOGO["screen"].read_text(encoding="utf-8").strip()
    vb = [float(v) for v in re.search(r'viewBox="([^"]+)"', logo)[1].split()]
    h = round(side * vb[3] / vb[2], 4)
    d = "".join(f"M{c + QUIET} {r + QUIET}h{k}v1h-{k}z" for c, r, k in runs)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {side} {h}" width="{side * 4}" height="{round(h * 4, 2)}"><rect width="{side}" height="{h}" fill="#fff"/>'
            + logo.replace("<svg ", f'<svg x="0" y="0" width="{side}" height="{h}" ', 1) + f'<path d="{d}" shape-rendering="crispEdges"/></svg>')


# ---------------------------------------------------------------- PDF

def pdf(company: dict, partner: dict, doc: dict, lang: str = "sk") -> bytes:
    """Faktúra v PDF; lang "en" dá anglické popisy (texty riadkov a poznámka ostávajú, ako boli zadané)."""
    from fpdf import FPDF
    L = (lambda s: PDF_EN.get(s, s)) if lang == "en" else (lambda s: s)
    inv = _inv(doc)
    if not inv:
        raise ValueError("Doklad nemá riadky faktúry - PDF sa robí len z faktúr vystavených v aplikácii")
    payer, kind = bool(company.get("vat_payer")), doc["kind"]
    num = lambda v: f"{v:,.2f}".replace(",", " ").replace(".", ",")
    dsk = lambda d: ".".join(reversed(d.split("-"))) if d else ""
    f = FPDF(format="A4")
    f.set_margins(15, 14, 15)
    f.set_auto_page_break(True, 16)
    f.add_font("dv", "", str(FONTS / "DejaVuSans.ttf"))
    f.add_font("dv", "B", str(FONTS / "DejaVuSans-Bold.ttf"))
    typ = inv.get("type")
    title = L("Faktúra k prijatej platbe" if typ == "advance" else "Opravná faktúra" if typ == "credit" else TITLES[kind])
    f.set_title(f"{title} {doc['ext_number']}")
    f.add_page()
    W = 180

    def txt(x, w, s, size=9, bold=False, align="L", h=4.6):
        f.set_font("dv", "B" if bold else "", size)
        f.set_x(x)
        f.multi_cell(w, h, s, align=align, new_x="LMARGIN", new_y="NEXT")

    txt(15, W, L("{0} č. {1}").format(title, doc["ext_number"]), 16, True, h=8)
    if typ == "advance":
        txt(15, W, L("Daňový doklad k platbe prijatej pred dodaním, k zálohovej faktúre č. {0}. Neuhrádzajte, suma je zaplatená.").format(inv["zv_number"]), 8)
    if typ == "credit":
        txt(15, W, L("Oprava faktúry č. {0} zo dňa {1}. Uvedené sú rozdiely oproti pôvodnej faktúre.").format(inv["corrects"]["number"], dsk(inv["corrects"]["date"])), 8)
    if kind == "ZV":
        txt(15, W, L("Zálohová faktúra nie je daňovým dokladom. Faktúru vystavíme po prijatí platby."), 8)
    f.ln(3)
    y0 = f.get_y()

    def party(x, title, p, extra=()):
        f.set_y(y0)
        txt(x, 86, title, 8)
        txt(x, 86, p.get("name") or "", 11, True, h=5.4)
        street = " ".join(str(v) for v in (p.get("street"), p.get("street_no")) if v)
        rows = [street, " ".join(str(v) for v in (p.get("zip"), p.get("city")) if v), p.get("country") if (p.get("country") or "SK") != "SK" else "",
                L("IČO: {0}").format(p["ico"]) if p.get("ico") else "", L("DIČ: {0}").format(p["dic"]) if p.get("dic") else "",
                L("IČ DPH: {0}").format(p["ic_dph"]) if p.get("ic_dph") else "", *extra]
        txt(x, 86, "\n".join(r for r in rows if r))
        return f.get_y()

    ya = party(15, L("Dodávateľ"), company, [company.get("reg_text") or "", "" if payer else L("Dodávateľ nie je platiteľom DPH.")])
    yb = party(109, L("Odberateľ"), partner)
    f.set_y(max(ya, yb) + 4)
    iban = (company.get("iban") or "").replace(" ", "")
    info = [("Dátum vystavenia", dsk(doc["date_issue"])),
            *([("Dátum prijatia platby", dsk(doc["date_tax"]))] if typ == "advance" else [] if typ == "credit" else [("Dátum dodania", dsk(doc["date_tax"]))] if kind == "FV" else []),
            *([] if typ == "advance" else [("Dátum splatnosti", dsk(doc["date_due"]))]), ("Variabilný symbol", doc.get("vs") or ""),
            ("IBAN", " ".join(iban[i:i + 4] for i in range(0, len(iban), 4))), ("BIC", exports.bic_of(iban, company.get("bic")) or ""),
            *([("Objednávka", inv["order"])] if inv.get("order") else [])]
    y = f.get_y()
    f.set_draw_color(190)
    f.line(15, y - 2, 195, y - 2)
    col = 0
    for k, v in info:
        span = 2 if k == "IBAN" else 1
        if k == "IBAN" and col % 4:          # účet začína nový riadok, aby sa zmestil celý
            col += 4 - col % 4
        x, yy = 15 + (col % 4) * 45, y + (col // 4) * 10
        f.set_xy(x, yy)
        f.set_font("dv", "", 7.5)
        f.cell(45 * span, 4, L(k))
        f.set_xy(x, yy + 4)
        f.set_font("dv", "B", 8.5)
        f.cell(45 * span, 4.6, str(v))
        col += span
    f.set_y(y + (col + 3) // 4 * 10 + 3)
    # riadky
    cols = [("Popis", 70 if payer else 104, "L"), ("Množstvo", 17, "R"), ("MJ", 11, "L"), ("Cena za MJ", 24, "R"),
            *([("Základ", 24, "R"), ("DPH", 12, "R"), ("Spolu", 22, "R")] if payer else [("Spolu", 24, "R")])]

    def head():
        f.set_font("dv", "B", 8)
        f.set_fill_color(236)
        for t, w, a in cols:
            f.cell(w, 6, L(t), align=a, fill=True)
        f.ln(6)

    head()
    for ln in inv["lines"]:
        f.set_font("dv", "", 8.5)
        n = len(f.multi_cell(cols[0][1], 4.6, ln["text"], dry_run=True, output="LINES"))
        if f.get_y() + n * 4.6 + 2 > 297 - 16:
            f.add_page()
            head()
            f.set_font("dv", "", 8.5)
        y = f.get_y() + 1
        f.set_xy(15, y)
        f.multi_cell(cols[0][1], 4.6, ln["text"], new_x="RIGHT", new_y="TOP")
        vals = [f"{ln['qty']:g}".replace(".", ","), ln["unit"], num(ln["price"]),
                *([num(ln["base"]), f"{ln['rate']:g} %", num(r2(ln["base"] * (1 + ln["rate"] / 100)))] if payer else [num(ln["base"])])]
        x = 15 + cols[0][1]
        for (t, w, a), v in zip(cols[1:], vals):
            f.set_xy(x, y)
            f.cell(w, 4.6, v, align=a)
            x += w
        f.set_y(y + n * 4.6 + 1)
        f.line(15, f.get_y(), 195, f.get_y())
    if f.get_y() > 297 - 16 - 62:
        f.add_page()
    f.ln(4)
    y = f.get_y()
    # rekapitulácia vpravo
    f.set_xy(105, y)
    if payer:
        f.set_font("dv", "B", 8)
        for t, w in ((L("Sadzba"), 18), (L("Základ"), 24), (L("DPH"), 24), (L("Spolu"), 24)):
            f.cell(w, 5.5, t, align="R", fill=True)
        for g in inv["recap"]:
            f.set_xy(105, f.get_y() + 5.5)
            f.set_font("dv", "", 8.5)
            for v, w in ((f"{g['rate']:g} %", 18), (num(g["base"]), 24), (num(g["vat"]), 24), (num(g["total"]), 24)):
                f.cell(w, 5.5, v, align="R")
        f.set_y(f.get_y() + 8)
    cur = doc.get("currency") or "EUR"

    def right(label, value, bold=False, size=8.5, h=5.5):
        f.set_x(105)
        f.set_font("dv", "B" if bold else "", size)
        f.cell(60, h, label)
        f.cell(30, h, value, align="R", new_x="LMARGIN", new_y="NEXT")

    if cur != "EUR" and inv.get("fx"):          # daň v eurách a použitý kurz
        if inv.get("vat_eur"):
            right(L("DPH spolu v EUR"), f"{num(inv['vat_eur'])} EUR")
        if inv["fx"].get("rate_date"):
            right(L("Kurz ECB z {0}").format(dsk(inv["fx"]["rate_date"])), f"{inv['fx']['rate']:g}".replace(".", ",") + f" {cur}/EUR", size=7.5, h=4.6)
    if typ in ("advance", "final"):
        right(L("Spolu"), f"{num(inv['total'])} {cur}", True)
    if typ == "advance":
        right(L("Platba prijatá {0}").format(dsk(inv["paid_on"])), f"-{num(inv['total'])} {cur}")
    if typ == "final":
        for dp in inv["advance"]["docs"]:
            for g in dp["recap"]:
                if g["vat"]:
                    right(L("Odpočet preddavku, faktúra {0}, {1} %").format(dp["number"], f"{g['rate']:g}"), f"-{num(g['base'])} / -{num(g['vat'])}", size=7.5, h=4.6)
        right(L("Uhradené preddavkom k ZF {0}").format(inv["advance"]["zv_number"]), f"-{num(inv['advance']['cleared'])} {cur}", size=7.5)
    f.set_x(105)
    f.set_font("dv", "B", 12)
    due = amount_due(doc)
    f.cell(42, 8, L("Na vrátenie" if due < 0 else "Na úhradu"))
    f.cell(48, 8, f"{num(abs(due))} {cur}", align="R")
    yr = f.get_y() + 12
    # QR kód vľavo
    code = payment_qr(company, doc)
    yq = y
    if code:
        _draw_pay_qr(f, code, 15, y + 2)
        yq = y + 46
    f.set_y(max(yr, yq) + 2)
    notes = list(dict.fromkeys(VAT_NOTES[l["vat_code"]] for l in inv["lines"] if l["vat_code"] in VAT_NOTES))
    if notes and kind == "FV":
        txt(15, W, L("Slovná informácia podľa § 74 zákona o DPH: ") + "; ".join(L(n) for n in notes) + ".", 8.5)
    if inv.get("note"):
        txt(15, W, inv["note"], 8.5)
    if company.get("signer"):
        f.ln(3)
        txt(15, W, L("Vystavil: {0}").format(company["signer"]), 8.5)
    return bytes(f.output())


# ---------------------------------------------------------------- prijaté zálohové faktúry (ZP)

def received_payments(company_id: int, vs: str | None, partner_id: int | None) -> list[dict]:
    """Platby dodávateľovi k prijatej zálohovej faktúre: zápisy na ťarchu 314 s jej partnerom a variabilným symbolom (bez opravy DPH 314/343).
    Partner je súčasť kľúča ako v saldokonte: rovnaký symbol (2026001) používajú viacerí dodávatelia."""
    if not vs:
        return []
    return db.q("""SELECT date, amount FROM entries WHERE company_id=? AND status='posted' AND md LIKE '314%'
                   AND d NOT LIKE '343%' AND ref=? AND partner_id IS ? ORDER BY date""", (company_id, vs, partner_id))


def received_paid(company_id: int, vs: str | None, partner_id: int | None) -> float:
    return r2(sum(p["amount"] for p in received_payments(company_id, vs, partner_id)))


def received_linked(company_id: int, zp_id: int) -> list[dict]:
    rows = db.q("""SELECT id, number, ext_number, total, status, meta FROM documents WHERE company_id=? AND kind='FP'
                   AND json_extract(meta, '$.advance_link.of')=? ORDER BY id""", (company_id, zp_id))
    return [{**{k: r[k] for k in ("id", "number", "ext_number", "total", "status")}, **json.loads(r["meta"])["advance_link"]} for r in rows]


def create_received_advance(company: dict, data: dict, actor: str = "user") -> int:
    """Prijatá zálohová faktúra: eviduje sa na úhradu, neúčtuje sa. Riadky (účet, základ, kód DPH) slúžia na rozdelenie podľa sadzieb."""
    cid = company["id"]
    codes = {c["code"]: c for c in db.q("SELECT * FROM vat_codes WHERE side='in'")}
    recap: dict[str, dict] = {}
    for ln in data.get("lines") or []:
        base = r2(ln.get("base"))
        if not base:
            continue
        code = codes.get((ln.get("vat_code") or "").strip().upper()) if company.get("vat_payer") else None
        if company.get("vat_payer") and (ln.get("vat_code") or "").strip() and not code:
            raise ValueError(f"Neznámy kód DPH na vstupe: {ln['vat_code']} (N23, N19, N5, N0 ...)")
        g = recap.setdefault(code["code"] if code else "", {"vat_code": code["code"] if code else None, "rate": code["rate"] if code else 0, "base": 0.0})
        g["base"] = r2(g["base"] + base)
    if not recap:
        raise ValueError("Zálohová faktúra potrebuje aspoň jeden riadok so sumou")
    for g in recap.values():
        g["vat"] = r2(g["base"] * g["rate"] / 100)
        g["total"] = r2(g["base"] + g["vat"])
    rec = list(recap.values())
    total = r2(sum(g["total"] for g in rec))
    doc_id = ledger.create_document(cid, {"kind": "ZP", "partner_id": data.get("partner_id"), "ext_number": data.get("ext_number"), "vs": data.get("vs"),
                                          "date_issue": data.get("date_issue"), "date_tax": data.get("date_issue"), "date_due": data.get("date_due"),
                                          "total": total, "text": data.get("text") or "Zálohová faktúra prijatá", "source": data.get("source") or "manual",
                                          "status": "posted", "meta": {"advance": {"recap": rec, "total": total, "lines": data.get("lines")}}}, actor)
    db.run("UPDATE documents SET posted_by=?, posted_at=CURRENT_TIMESTAMP WHERE id=?", (actor, doc_id))
    return doc_id


def _zp(company_id: int, zp_id: int) -> dict:
    zp = db.one("SELECT * FROM documents WHERE id=? AND company_id=? AND kind='ZP'", (zp_id, company_id))
    if not zp or zp["status"] != "posted":
        raise ValueError("Prijatá zálohová faktúra neexistuje")
    return zp


def received_payment_invoice(company: dict, zp_id: int, ext_number: str, actor: str = "user") -> int:
    """Daňový doklad dodávateľa k zaplatenému preddavku: odpočítanie dane 343/314, základ ide len do evidencie DPH."""
    cid = company["id"]
    zp = _zp(cid, zp_id)
    if not company.get("vat_payer"):
        raise ValueError("Daňový doklad k platbe sa eviduje len u platiteľa DPH")
    if not (ext_number or "").strip():
        raise ValueError("Chýba číslo daňového dokladu dodávateľa")
    pays = received_payments(cid, zp["vs"], zp["partner_id"])
    done = r2(sum(l["total"] for l in received_linked(cid, zp_id) if l["type"] == "advance"))
    amount = r2(sum(p["amount"] for p in pays) - done)
    if amount <= 0:
        raise ValueError("K zálohovej faktúre nie je zaplatená suma, ku ktorej ešte nie je daňový doklad")
    paid_on = pays[-1]["date"]
    src = json.loads(zp["meta"])["advance"]
    recap, left = [], amount
    for i, g in enumerate(src["recap"]):
        share = left if i == len(src["recap"]) - 1 else r2(amount * g["total"] / src["total"])
        left = r2(left - share)
        vat = r2(share * g["rate"] / (100 + g["rate"]))
        recap.append({"vat_code": g["vat_code"], "rate": g["rate"], "base": r2(share - vat), "vat": vat, "total": share})
    if not any(g["vat"] for g in recap):
        raise ValueError("Zálohová faktúra nemá riadky so sadzbou dane - odpočítanie dane z platby treba posúdiť ručne")
    today = dt.date.today().isoformat()
    doc_id = ledger.create_document(cid, {"kind": "FP", "partner_id": zp["partner_id"], "ext_number": ext_number.strip(), "date_issue": today,
                                          "date_tax": paid_on, "date_due": today, "total": amount, "status": "proposed", "source": "manual",
                                          "text": f"Daňový doklad k platbe - zálohová faktúra {zp['ext_number'] or zp['number']}",
                                          "meta": {"advance_link": {"of": zp_id, "type": "advance", "recap": recap, "paid_on": paid_on}}}, actor)
    rows = [{"date": paid_on, "md": "343", "d": "314", "amount": g["vat"], "vat_code": g["vat_code"], "vat_part": "D", "vat_base": g["base"],
             "partner_id": zp["partner_id"], "ref": zp["vs"], "text": f"DPH zo zaplateného preddavku - doklad {ext_number.strip()}"} for g in recap if g["vat"]]
    ledger.post_document(cid, doc_id, rows, "posted", actor)
    return doc_id


def settle_received(company: dict, fp_id: int, zp_id: int, actor: str = "user") -> None:
    """Vyúčtovacia faktúra dodávateľa je celá na 321; preddavok sa zúčtuje 321/314 a daň z dokladov k platbe sa opraví 314/343."""
    cid = company["id"]
    zp = _zp(cid, zp_id)
    fp = db.one("SELECT * FROM documents WHERE id=? AND company_id=? AND kind='FP'", (fp_id, cid))
    if not fp:
        raise ValueError("Prijatá faktúra neexistuje")
    meta = json.loads(fp["meta"] or "{}")
    links = received_linked(cid, zp_id)
    if meta.get("advance_link") or any(l["type"] == "final" for l in links):
        raise ValueError("Faktúra alebo zálohová faktúra je už zúčtovaná")
    paid = received_paid(cid, zp["vs"], zp["partner_id"])
    if paid <= 0:
        raise ValueError("Zálohová faktúra nie je zaplatená")
    # suma faktúry z jej riadkov na 321: faktúra zapísaná rukou nemá sumu v hlavičke a zúčtoval by sa celý preddavok aj proti nižšej faktúre
    owed = r2(sum(r["amount"] * (1 if r["d"].startswith("321") else -1) for r in db.q("SELECT d, amount FROM entries WHERE doc_id=? AND (d LIKE '321%' OR md LIKE '321%')", (fp_id,))))
    cleared = min(paid, abs(owed or fp["total"] or 0)) or paid
    status = "posted" if fp["status"] == "posted" else "draft"
    day = fp["date_tax"] or fp["date_issue"]
    base = {"doc_id": fp_id, "date": day, "partner_id": fp["partner_id"], "status": status}
    dps = [l for l in links if l["type"] == "advance" and l["status"] == "posted"]
    for dp in dps:
        for g in dp["recap"]:
            if g["vat"]:
                ledger.add_entry(cid, {**base, "md": "314", "d": "343", "amount": g["vat"], "vat_code": g["vat_code"], "vat_part": "D", "vat_base": g["base"],
                                       "ref": zp["vs"], "text": f"Oprava odpočítanej DPH z preddavku - doklad {dp['ext_number']}"}, actor)
    ledger.add_entry(cid, {**base, "md": "321", "d": "314", "amount": cleared, "ref": fp["vs"] or ledger.digits(fp["ext_number"]), "ref_d": zp["vs"],
                           "text": f"Zúčtovanie preddavku - zálohová faktúra {zp['ext_number'] or zp['number']}"}, actor)
    notes = [fp["ai_note"]] if fp["ai_note"] else []
    if company.get("vat_payer") and r2(sum(d["total"] for d in dps)) < paid:
        notes.append(f"k zaplatenému preddavku {paid:.2f} nie je daňový doklad k platbe na celú sumu - daň sa odpočíta až z tejto faktúry")
    meta["advance_link"] = {"of": zp_id, "type": "final", "cleared": cleared, "zp_number": zp["ext_number"] or zp["number"]}
    db.update("documents", fp_id, {"meta": json.dumps(meta, ensure_ascii=False), "ai_note": "; ".join(notes) or None})
    db.audit(actor, cid, "settle-advance", "document", fp_id, {"zp": zp_id, "cleared": cleared})


def open_received(company_id: int, partner_id: int | None) -> list[dict]:
    """Zaplatené a ešte nezúčtované prijaté zálohové faktúry partnera - ponuka pri vyúčtovacej faktúre."""
    out = []
    for z in db.q("SELECT id, number, ext_number, vs, total FROM documents WHERE company_id=? AND kind='ZP' AND status='posted' AND partner_id=?",
                  (company_id, partner_id)):
        paid = received_paid(company_id, z["vs"], partner_id)
        if paid > 0 and not any(l["type"] == "final" for l in received_linked(company_id, z["id"])):
            out.append({**z, "paid": paid})
    return out


# ---------------------------------------------------------------- príkaz na úhradu dane v PDF

def tax_payment_pdf(company: dict, title: str, payment: dict, summary: list[tuple[str, str]], note: str = "") -> bytes:
    """Jednostranové PDF pre klienta: komu, koľko a dokedy zaplatiť daň, s QR kódom PAY by square.
    payment: {prijemca, iban, vs, suma, splatnost}; summary: riadky rekapitulácie (popis, hodnota)."""
    from fpdf import FPDF
    num = lambda v: f"{v:,.2f}".replace(",", " ").replace(".", ",")
    f = FPDF(format="A4")
    f.set_margins(15, 14, 15)
    f.add_font("dv", "", str(FONTS / "DejaVuSans.ttf"))
    f.add_font("dv", "B", str(FONTS / "DejaVuSans-Bold.ttf"))
    f.set_title(title)
    f.add_page()

    def line(text, size=9, bold=False, h=5):
        f.set_font("dv", "B" if bold else "", size)
        f.multi_cell(180, h, text, new_x="LMARGIN", new_y="NEXT")

    line(title, 16, True, 8)
    line(" ".join(str(x) for x in (company["name"], f"IČ DPH {company['ic_dph']}" if company.get("ic_dph") else "") if x), 9)
    f.ln(4)
    y = f.get_y()
    iban = (payment.get("iban") or "").replace(" ", "")
    valid = exports.iban_ok(iban)
    rows = [("Príjemca", payment["prijemca"]), ("IBAN", " ".join(iban[i:i + 4] for i in range(0, len(iban), 4)) if valid else (payment.get("iban") or "nie je vyplnený")),
            ("Variabilný symbol", payment["vs"]), ("Suma", f"{num(payment['suma'])} EUR"), ("Splatnosť", _dsk(payment["splatnost"]))]
    for k, v in rows:
        f.set_x(65)
        f.set_font("dv", "", 8)
        f.cell(38, 7, k)
        f.set_font("dv", "B", 10.5 if k in ("Suma", "Variabilný symbol") else 9.5)
        f.cell(92, 7, str(v), new_x="LMARGIN", new_y="NEXT")
    if valid:
        code = pay_by_square(payment["suma"], iban, exports.bic_of(iban) or "", payment["vs"], payment["splatnost"], payment["prijemca"], title)
        _draw_pay_qr(f, code, 15, y)
    f.set_y(max(f.get_y(), y + 48) + 2)
    if not valid:
        line("QR kód chýba: v nastaveniach firmy nie je vyplnený osobný účet daňovníka (OÚD).", 8)
    f.set_draw_color(190)
    f.line(15, f.get_y(), 195, f.get_y())
    f.ln(3)
    for k, v in summary:
        f.set_font("dv", "", 9)
        f.cell(130, 6, k)
        f.cell(50, 6, v, align="R", new_x="LMARGIN", new_y="NEXT")
    if note:
        f.ln(3)
        line(note, 8)
    return bytes(f.output())
