"""Bankové výpisy: import camt.053 (ISO 20022) a automatické párovanie.

Poradie párovania: 1. otvorená položka saldokonta podľa VS a sumy, 2. splátka úveru
z kalendára, 3. pravidlá podľa protistrany a textu (dane, odvody, poplatky),
4. zvyšok ide na účty nevyjasnených riadkov 378.999 (peniaze odišli) a 379.999 (peniaze prišli), app/unclear.py.
"""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET

from . import bankrows, db, ledger, providers, schedules, taxacct
from .ledger import r2


def _strip(tag: str) -> str:
    return tag.split("}")[-1]


def _find(node, *names):
    """Prvý potomok podľa cesty lokálnych mien (bez ohľadu na verziu namespace camt.053)."""
    cur = [node]
    for name in names:
        nxt = []
        for c in cur:
            nxt += [x for x in c.iter() if _strip(x.tag) == name and x is not c]
        if not nxt:
            return None
        cur = nxt[:1] if name != names[-1] else nxt
    return cur[0]


def _txt(node, *names):
    x = _find(node, *names) if node is not None else None
    return x.text.strip() if x is not None and x.text else None


def parse_camt053(data: bytes) -> dict:
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise ValueError("Súbor výpisu nie je platné XML (poškodený alebo neúplný súbor) - stiahni ho z banky znova")
    stmt = _find(root, "Stmt")
    if stmt is None:
        raise ValueError("Súbor nie je camt.053 (chýba Stmt)")
    out = {"iban": _txt(stmt, "Acct", "IBAN"), "number": _txt(stmt, "ElctrncSeqNb") or _txt(stmt, "Id"), "entries": [],
           "opening": None, "closing": None, "currency": (_txt(stmt, "Acct", "Ccy") or "").upper() or None}
    if not out["currency"]:         # mena účtu nie je uvedená: platí mena pohybov
        ccy = {a.get("Ccy") for n in stmt if _strip(n.tag) == "Ntry" for a in n if _strip(a.tag) == "Amt" and a.get("Ccy")}
        out["currency"] = ccy.pop().upper() if len(ccy) == 1 else "EUR"
    for b in [x for x in stmt if _strip(x.tag) == "Bal"]:      # začiatočný (OPBD, PRCD) a konečný (CLBD) stav účtu podľa banky
        code, amt = _txt(b, "Tp", "CdOrPrtry", "Cd"), _txt(b, "Amt")
        if amt is None or code not in ("OPBD", "PRCD", "CLBD"):
            continue
        val = round(float(amt) * (-1 if _txt(b, "CdtDbtInd") == "DBIT" else 1), 2)
        key = "closing" if code == "CLBD" else "opening"
        if key == "closing" or code == "OPBD" or out["opening"] is None:
            out[key] = val
    for n in [x for x in stmt if _strip(x.tag) == "Ntry"]:
        amt = float(_txt(n, "Amt"))
        credit = _txt(n, "CdtDbtInd") == "CRDT"
        text = " ".join(dict.fromkeys(t.text.strip() for t in n.iter() if _strip(t.tag) in ("Ustrd", "AddtlNtryInf", "AddtlTxInf") and t.text and t.text.strip()))
        refs = " ".join(t.text for t in n.iter() if _strip(t.tag) in ("EndToEndId", "Ref") and t.text)
        m = re.search(r"/?VS[:/]?\s*(\d{1,10})", refs + " " + text)
        party = "Dbtr" if credit else "Cdtr"
        name = _txt(n, "RltdPties", party, "Nm")
        acct = _find(n, "RltdPties", party + "Acct")
        out["entries"].append({"date": _txt(n, "BookgDt", "Dt") or (_txt(n, "BookgDt", "DtTm") or "")[:10] or _txt(n, "ValDt", "Dt") or (_txt(n, "ValDt", "DtTm") or "")[:10],
                               "amount": amt if credit else -amt, "vs": m.group(1) if m else None,
                               "name": name, "iban": _txt(acct, "IBAN") if acct is not None else None,
                               "text": text.strip(), "code": _txt(n, "BkTxCd", "Prtry", "Cd")})      # kód pohybu podľa banky (app/bankrows.py)
    return out


RULES = [  # (regex na text/protistranu, účet protistrany, popis, druh v skupinách výpisu; daň z transakcií, karty a hotovosť rozozná app/bankrows.py, výplaty brán app/providers.py)
    (r"da[nň] z pr[ií]jmov(?! zo z[aá]visl)", "341", "Daň z príjmov právnickej osoby (overiť podľa VS)", "office"),
    (r"da[nň] z motorov", "345", "Daň z motorových vozidiel", "office"),
    (r"finan[cč]n[eé] riadite[lľ]stvo|da[nň]ov[yý] [uú]rad", "343", "Úhrada dane (overiť druh dane podľa VS)", "office"),
    (r"soci[aá]lna pois[tť]ov[nň]a", "336.1", "Sociálna poisťovňa", "social"),
    (r"d[oô]vera|v[sš]zp|union zdravotn", "336.2", "Zdravotná poisťovňa", "health"),
    (bankrows.FEE_TEXT.pattern, "568", "Bankový poplatok", "fee"),
    (r"mzda|v[yý]plata", "331", "Výplata mzdy", "wage"),
]


TAX_ACCOUNTS = {"dph": "343", "zavisla": "342", "zrazka": "342", "dppo": "341", "dppo_zahr": "341", "dmv": "345", "dft": "345"}


def _tax_rule(iban: str | None, on_date: str | None) -> tuple | None:
    """Platba na účet správcu dane: predčíslie v IBAN-e (Štátna pokladnica 8180) určuje druh dane, a tým aj účet -
    preddavky na daň zo závislej činnosti 342, DPH 343, daň z príjmov právnických osôb 341, daň z motorových vozidiel a daň z finančných transakcií vypočítaná mimo programu 345 (interný doklad 538 / 345)."""
    s = (iban or "").replace(" ", "").upper()
    if len(s) != 24 or not s.startswith("SK") or s[4:8] != taxacct.BANK:
        return None
    for key, (prefix, name) in taxacct.prefixes(on_date).items():
        if key in TAX_ACCOUNTS and f"{int(prefix):06d}" == s[8:14]:
            return ("", TAX_ACCOUNTS[key], name, "office")
    return None


def _payout(e: dict, pay_pal: str | None) -> tuple | None:
    """Výplata od brány, terminálu, kuriéra alebo trhoviska (len pripísaná platba): účet 315.x poskytovateľa. PayPal, ktorý má firma ako vlastný
    účet 221.x, je prevod cez 261 oboma smermi."""
    if providers.is_paypal(e["name"], e["text"]) and (pay_pal or "").startswith("221."):
        return ("", "261", "Prevod na vlastný účet PayPal alebo z neho, peniaze na ceste", "own")
    p = providers.find(e["name"], e["text"], e["iban"]) if e["amount"] > 0 else None
    if not p:
        return None
    num, parts = providers.ident(p, e["text"]), providers.split(e["text"])
    why = f"Výplata: {p['name']}" + (f", {num}" if num else "")
    if parts and abs(r2(parts[0] - parts[1]) - abs(e["amount"])) >= 0.005:
        why = f"Výplata: {p['name']} - hrubá suma a poplatok v texte nedávajú vyplatenú sumu - over"
    return ("", p["account"], why, "gateway")


def _fingerprint(st: dict) -> str:
    """Ten istý výpis = ten istý účet, obdobie, počet a súčet pohybov (aj keď banka nedá číslo výpisu)."""
    dates = [e["date"] for e in st["entries"]]
    total = round(sum(e["amount"] for e in st["entries"]), 2)
    return f"{(st['iban'] or '').replace(' ', '')}|{min(dates)}|{max(dates)}|{len(dates)}|{total:.2f}"


def find_duplicate(company_id: int, st: dict) -> dict | None:
    """Výpis, ktorý už vo firme je: rovnaký IBAN a číslo výpisu, alebo rovnaký odtlačok (účet, dátumy, počet a súčet pohybov)."""
    fp, iban = _fingerprint(st), (st["iban"] or "").replace(" ", "")
    for d in db.q("SELECT id, number, ext_number, date_issue, meta FROM documents WHERE company_id=? AND kind='BV' AND source='bank'", (company_id,)):
        m = json.loads(d["meta"] or "{}")
        if m.get("fingerprint") == fp:
            return d
        if st["number"] and d["ext_number"] == st["number"] and (m.get("iban") or "").replace(" ", "") == iban:
            # banky číslujú výpisy každý rok od 1: rovnaké číslo je ten istý výpis len vtedy, keď sa obdobia prekrývajú
            a1, a2, b1, b2 = m.get("date_from") or d["date_issue"], m.get("date_to") or d["date_issue"], min((e["date"] for e in st.get("entries") or []), default=""), max((e["date"] for e in st.get("entries") or []), default="")
            if not (b1 and b2) or (b1 <= a2 and a1 <= b2):
                return d
    return None


def _norm(iban: str | None) -> str:
    return (iban or "").replace(" ", "").upper()


def accounts(company_id: int, seed: bool = False) -> list[dict]:
    """Bankové účty firmy (IBAN -> účet 221.x). Kým firma žiadny nemá, platí IBAN firmy na účte 221; seed=True ho pri zápise
    aj uloží (čítanie nič nezapisuje)."""
    rows = db.q("SELECT * FROM bank_accounts WHERE company_id=? ORDER BY account, id", (company_id,))
    if not rows:
        c = db.one("SELECT iban FROM companies WHERE id=?", (company_id,))
        if c and _norm(c["iban"]):
            row = {"company_id": company_id, "iban": _norm(c["iban"]), "account": "221", "name": "hlavný účet", "currency": "EUR"}
            rows = [{"id": db.insert("bank_accounts", row) if seed else None, **row}]
    return rows


def known(company_id: int, iban: str | None) -> bool:
    """Je IBAN medzi bankovými účtami firmy? Výpis z pošty sa bez toho neprijme (z pošty sa nový bankový účet nezakladá)."""
    return bool(_norm(iban)) and any(r["iban"] == _norm(iban) for r in accounts(company_id))


def save_account(company_id: int, data: dict) -> dict:
    iban, account = _norm(data.get("iban")), ledger.plain(str(data.get("account") or "221"))
    from .exports import iban_ok
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{10,30}", iban) or not iban_ok(iban):
        raise ValueError("IBAN bankového účtu nemá platný tvar alebo kontrolné číslo")
    if not re.fullmatch(r"221(\.\w+)?", account):
        raise ValueError("Účet výpisu musí byť 221 alebo jeho analytika (napr. 221.2)")
    accounts(company_id, seed=True)        # prvé použitie: najprv účet z IBAN-u firmy
    currency = str(data.get("currency") or "EUR").strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("Mena účtu je trojpísmenový kód (EUR, USD, CZK)")
    cur = db.one("SELECT id FROM bank_accounts WHERE company_id=? AND iban=?", (company_id, iban))
    if cur and db.one("SELECT currency FROM bank_accounts WHERE id=?", (cur["id"],))["currency"] != currency and \
            db.one("SELECT 1 AS x FROM entries WHERE company_id=? AND (md=? OR d=?) LIMIT 1", (company_id, account, account)):
        raise ValueError(f"Účet {account} už má pohyby - menu bankového účtu už nemožno zmeniť")
    if providers.paypal(company_id) == account:
        raise ValueError(f"Účet {account} patrí účtu PayPal - každý bankový účet potrebuje vlastnú analytiku")
    other = db.one("SELECT iban FROM bank_accounts WHERE company_id=? AND account=? AND iban<>?", (company_id, account, iban))
    if other:
        raise ValueError(f"Účet {account} už patrí k bankovému účtu {other['iban']} - každý bankový účet potrebuje vlastnú analytiku")
    ledger.ensure_account(company_id, account)
    row = {"iban": iban, "account": account, "name": (data.get("name") or "").strip() or None, "currency": currency}
    if "statement_password" in data:        # heslo k PDF výpisom, ktoré banka posiela e-mailom; čitateľné, program ním výpis otvára (app/mailbox.py)
        row["statement_password"] = str(data.get("statement_password") or "").strip()[:100] or None
    if cur:
        db.update("bank_accounts", cur["id"], row)
        return db.one("SELECT * FROM bank_accounts WHERE id=?", (cur["id"],))
    return db.one("SELECT * FROM bank_accounts WHERE id=?", (db.insert("bank_accounts", {**row, "company_id": company_id}),))


def currency_of(company_id: int, account: str) -> str:
    """Mena peňažného účtu hlavnej knihy podľa bankových účtov a pokladníc firmy (EUR, ak účet medzi nimi nie je)."""
    r = db.one("SELECT currency FROM bank_accounts WHERE company_id=? AND account=?", (company_id, account)) or \
        db.one("SELECT currency FROM cash_desks WHERE company_id=? AND account=?", (company_id, account))
    return (r and r["currency"]) or "EUR"


def cash_desks(company_id: int) -> list[dict]:
    """Pokladnice firmy. Účet 211 v eurách platí vždy, aj keď nie je zapísaný; ďalšie (211.1 USD...) sa pridávajú v Nastaveniach."""
    rows = db.q("SELECT * FROM cash_desks WHERE company_id=? ORDER BY account", (company_id,))
    if not any(r["account"] == "211" for r in rows):
        rows.insert(0, {"id": None, "company_id": company_id, "account": "211", "currency": "EUR", "name": "hlavná pokladnica"})
    return rows


def save_cash_desk(company_id: int, data: dict) -> dict:
    account, currency = ledger.plain(str(data.get("account") or "")), str(data.get("currency") or "EUR").strip().upper()
    if not re.fullmatch(r"211(\.\w+)?", account):
        raise ValueError("Účet pokladnice musí byť 211 alebo jeho analytika (napr. 211.1)")
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("Mena účtu je trojpísmenový kód (EUR, USD, CZK)")
    cur = db.one("SELECT * FROM cash_desks WHERE company_id=? AND account=?", (company_id, account))
    if currency != ((cur and cur["currency"]) or "EUR") and db.one("SELECT 1 AS x FROM entries WHERE company_id=? AND (md=? OR d=?) LIMIT 1", (company_id, account, account)):
        raise ValueError(f"Účet {account} už má pohyby - menu pokladnice už nemožno zmeniť")
    ledger.ensure_account(company_id, account)
    row = {"account": account, "currency": currency, "name": (data.get("name") or "").strip() or None}
    if cur:
        db.update("cash_desks", cur["id"], row)
        return db.one("SELECT * FROM cash_desks WHERE id=?", (cur["id"],))
    return db.one("SELECT * FROM cash_desks WHERE id=?", (db.insert("cash_desks", {**row, "company_id": company_id}),))


def cash_book(company_id: int, account: str, date_from: str, date_to: str) -> dict:
    """Pokladničná kniha jednej pokladnice: začiatočný stav, jeden riadok za doklad a deň (príjem, výdaj, zostatok), obraty a konečný
    stav. Valutová pokladnica je v svojej mene, eurá sú vedľa. Uzávierkové zápisy sa neberú; doklad počiatočných stavov ide do
    začiatočného stavu. negative = dni, keď zostatok klesol pod nulu (v pokladnici nemôže byť menej ako nič)."""
    cur = currency_of(company_id, account)
    fc = cur != "EUR"
    val = (lambda r: (r["fc_amount"] or 0) if r["currency"] == cur else 0.0) if fc else (lambda r: r["amount"])
    opening = _ledger_balance(company_id, account, date_from, True, -1, cur)
    rows = db.q("""SELECT e.date, e.md, e.d, e.amount, e.fc_amount, e.currency, e.text, e.doc_id, d.number, d.ext_number, d.kind, d.text AS doc_text,
                          p.name AS partner, dp.name AS doc_partner
                   FROM entries e JOIN documents d ON d.id=e.doc_id LEFT JOIN partners p ON p.id=e.partner_id LEFT JOIN partners dp ON dp.id=d.partner_id
                   WHERE e.company_id=? AND e.status='posted' AND (e.md=? OR e.d=?) AND e.md<>e.d AND e.date BETWEEN ? AND ?
                     AND d.kind<>'UZ' AND COALESCE(d.source, '')<>'uzavierka' ORDER BY e.date, d.number, e.id""",
                (company_id, account, account, date_from, date_to))
    out, by = [], {}
    for r in rows:
        sign = 1 if r["md"] == account else -1
        if r["kind"] == "PS" and r["date"] == date_from:        # počiatočné stavy k prvému dňu obdobia
            opening = r2(opening + sign * val(r))
            continue
        key = (r["date"], r["doc_id"])
        it = by.get(key)
        if not it:
            it = by[key] = {"date": r["date"], "doc_id": r["doc_id"], "number": r["number"], "ext_number": r["ext_number"], "partner": r["doc_partner"] or r["partner"],
                            "text": r["doc_text"] or r["text"], "in": 0.0, "out": 0.0, "eur_in": 0.0, "eur_out": 0.0}
            out.append(it)
        k = "in" if sign == 1 else "out"
        it[k], it["eur_" + k] = r2(it[k] + val(r)), r2(it["eur_" + k] + r["amount"])
    bal, negative = opening, []
    for it in out:
        if it["in"] and it["out"]:      # storno v tom istom doklade: ukáž čistý pohyb
            net, neur = r2(it["in"] - it["out"]), r2(it["eur_in"] - it["eur_out"])
            it["in"], it["out"], it["eur_in"], it["eur_out"] = max(net, 0.0), max(-net, 0.0), max(neur, 0.0), max(-neur, 0.0)
        bal = it["balance"] = r2(bal + it["in"] - it["out"])
        if bal < -0.004 and it["date"] not in negative:
            negative.append(it["date"])
    desk = next((d for d in cash_desks(company_id) if d["account"] == account), {})
    return {"account": account, "name": desk.get("name"), "currency": cur, "date_from": date_from, "date_to": date_to, "opening": opening, "rows": out,
            "total_in": r2(sum(i["in"] for i in out)), "total_out": r2(sum(i["out"] for i in out)), "closing": bal, "negative": negative}


def account_for(company_id: int, iban: str | None, currency: str = "EUR") -> str:
    """Účet hlavnej knihy pre výpis z daného IBAN-u. Neznámy IBAN sa odmietne: výpis cudzieho alebo druhého účtu by inak skončil na 221.
    Mena výpisu musí sedieť s menou bankového účtu."""
    rows, iban = accounts(company_id, seed=True), _norm(iban)
    hit = next((r for r in rows if r["iban"] == iban), None)
    if hit:
        if (hit.get("currency") or "EUR") != currency:
            raise ValueError(f"Výpis je v mene {currency}, bankový účet {iban} je vedený v mene {hit.get('currency') or 'EUR'} - oprav menu účtu v Nastaveniach (Bankové účty)")
        return hit["account"]
    if currency != "EUR":
        raise ValueError(f"Výpis je v mene {currency} z účtu {iban or '(bez IBAN-u)'} - devízový účet najprv pridaj v Nastaveniach (Bankové účty) s menou a vlastnou analytikou 221")
    if not iban and len(rows) <= 1:         # výpis bez IBAN-u: jediný účet firmy
        return rows[0]["account"] if rows else "221"
    if not rows:                            # firma zatiaľ nemá žiadny bankový účet: prvý výpis ho založí na 221
        db.insert("bank_accounts", {"company_id": company_id, "iban": iban, "account": "221", "name": "hlavný účet"})
        return "221"
    raise ValueError(f"Výpis je z účtu {iban or '(bez IBAN-u)'}, ktorý firma nemá medzi bankovými účtami - pridaj ho v Nastaveniach (Bankové účty) "
                     "s vlastnou analytikou 221, potom výpis načítaj znova")


def _ledger_balance(company_id: int, account: str, date: str, before: bool, skip_doc: int, currency: str = "EUR") -> float:
    """Zostatok účtu zo zaúčtovaných riadkov do dňa (before: pred dňom), bez daného dokladu a bez uzávierkových zápisov (702)
    a nimi vytvorených počiatočných stavov, takže súčet cez roky dáva skutočný zostatok. Devízový účet: zostatok v jeho mene."""
    col, cond = ("amount", "") if currency == "EUR" else ("COALESCE(fc_amount, 0)", " AND currency=?")
    r = db.one(f"""SELECT COALESCE(SUM(CASE WHEN md=? THEN {col} ELSE 0 END), 0) - COALESCE(SUM(CASE WHEN d=? THEN {col} ELSE 0 END), 0) AS s
                   FROM entries WHERE company_id=? AND status='posted' AND doc_id<>? AND date{'<' if before else '<='}?{cond}
                     AND doc_id NOT IN (SELECT id FROM documents WHERE company_id=? AND (kind='UZ' OR source='uzavierka'))""",
               (account, account, company_id, skip_doc, date, *([] if currency == "EUR" else [currency]), company_id))
    return r2(r["s"])


def reconcile(company_id: int, doc: dict) -> dict | None:
    """Porovnanie stavov z výpisu s hlavnou knihou: začiatočný stav proti zostatku účtu pred výpisom (chýbajúci alebo dvojitý
    predchádzajúci výpis), konečný stav proti zostatku po riadkoch tohto výpisu."""
    m = doc.get("meta") or {}
    m = json.loads(m) if isinstance(m, str) else m
    if doc.get("kind") != "BV" or (m.get("opening") is None and m.get("closing") is None) or not m.get("date_from"):
        return None
    acct, cur = m.get("account") or "221", m.get("currency") or "EUR"
    rows = db.q("SELECT md, d, amount, fc_amount, currency FROM entries WHERE doc_id=?", (doc["id"],))
    val = (lambda r: r["amount"]) if cur == "EUR" else (lambda r: (r["fc_amount"] or 0) if r["currency"] == cur else 0)
    net = r2(sum(val(r) for r in rows if r["md"] == acct) - sum(val(r) for r in rows if r["d"] == acct))
    before = _ledger_balance(company_id, acct, m["date_from"], True, doc["id"], cur)
    after = r2(_ledger_balance(company_id, acct, m["date_to"], False, doc["id"], cur) + net)
    out = {"account": acct, "currency": cur, "opening": m.get("opening"), "closing": m.get("closing"), "ledger_before": before, "ledger_after": after,
           "diff_opening": None if m.get("opening") is None else r2(before - m["opening"]),
           "diff_closing": None if m.get("closing") is None else r2(after - m["closing"])}
    out["ok"] = not out["diff_opening"] and not out["diff_closing"]
    return out


def learn_ibans(company_id: int, doc_id: int, actor: str = "program") -> int:
    """Bod 3 párovania: po zaúčtovaní výpisu uloží k partnerovi účet, z ktorého zaplatil faktúru so správnym VS a sumou a ktorého
    majiteľ sa volá ako on (kandidátov pripravil import_statement do meta dokladu). Riadok musí byť zaúčtovaný tak, ako ho program spároval
    (ten istý partner, symbol, deň a suma) a účet nesmie mať v adresári nikto. Vráti počet uložených účtov; druhýkrát už nerobí nič."""
    d = db.one("SELECT meta, status FROM documents WHERE id=? AND company_id=? AND kind='BV'", (doc_id, company_id))
    if not d or d["status"] != "posted":
        return 0
    try:
        meta = json.loads(d["meta"] or "{}")
    except ValueError:
        return 0
    cands = meta.pop("learn_ibans", None)
    if not cands:
        return 0
    n = 0
    for c in cands:
        ok = db.one("SELECT 1 AS x FROM entries WHERE doc_id=? AND company_id=? AND status='posted' AND partner_id=? AND ref=? AND date=? AND abs(amount-?)<0.011",
                    (doc_id, company_id, c["partner_id"], c["ref"], c["date"], c["amount"]))
        if not ok or ledger.partner_by_iban(company_id, c["iban"]) or not db.one("SELECT 1 AS x FROM partners WHERE id=? AND company_id=?", (c["partner_id"], company_id)):
            continue
        db.insert("partner_ibans", {"company_id": company_id, "partner_id": c["partner_id"], "iban": c["iban"], "note": "z výpisu"})
        db.audit(actor, company_id, "add", "partner_iban", c["partner_id"], {"iban": c["iban"], "note": "z výpisu", "doc_id": doc_id})
        n += 1
    db.run("UPDATE documents SET meta=? WHERE id=?", (json.dumps(meta, ensure_ascii=False), doc_id))
    return n


def import_statement(company_id: int, data: bytes, file_name: str | None = None, actor: str = "user", may_post: bool = True,
                     store=None, parsed: dict | None = None) -> dict:
    """Bankový výpis camt.053 -> doklad BV. Spárované riadky (saldokonto, zálohy, splátky) a riadky podľa pravidiel sú návrh, kým
    nie je spárované všetko: až vtedy sa výpis zaúčtuje celý. Výpis s nespárovaným riadkom čaká na schválenie a nič z neho
    nie je v knihách. Ten istý výpis sa druhýkrát nenačíta (každé opakovanie by znova pohlo 221 a protiúčty).

    Kto platil a čí dlh sa platil:
    1. Účet protistrany hovorí, kto platil, nie čí dlh. VS a suma na práve jednej otvorenej položke idú pred účtom: keď účet patrí inému
       partnerovi než položka, riadok sa navrhne na partnera položky s poznámkou „platí iný subjekt“ a výpis čaká na účtovníka.
    2. Keď účet protistrany nemá v adresári žiadny partner, skúsi sa zoznam účtov platiteľov DPH z Finančnej správy (fsiban) opačne:
       účet -> IČ DPH -> partner firmy; len keď sedí práve jeden. Do účtov partnera sa tým nič nezapisuje.
    3. Učenie (learn_ibans): riadok spárovaný VS a sumou, ktorého platiteľ sa volá ako partner, po zaúčtovaní výpisu uloží účet k partnerovi
       s poznámkou „z výpisu“. Nikdy z riadka podľa bodu 1, nikdy len podľa sumy a nie účet, ktorý už má iný partner alebo z ktorého
       v tom istom výpise platili dvaja partneri (platobná brána, zberný účet).
    4. VS chýba alebo nesedí na nič: partner známy podľa účtu a práve jedna jeho otvorená položka s tou sumou = návrh, nikdy sám
       nezaúčtovaný; keď má tú istú sumu otvorenú aj iný partner, poznámka to povie.
    Poznámky k riadkom na overenie sú v meta dokladu (bank_notes) a karta dokladu ich ukáže."""
    st = parsed or parse_camt053(data)          # parsed: výpis prečítaný z PDF (reader), v tom istom tvare ako z camt.053
    if not st["entries"]:
        raise ValueError("Výpis neobsahuje pohyby")
    dup = find_duplicate(company_id, st)
    if dup:
        raise ValueError(f"Tento výpis je už načítaný ako doklad {dup['number']} - druhýkrát sa nenačíta (ak treba načítať znova, najprv ten doklad zmaž)")
    dates = [e["date"] for e in st["entries"]]
    cur = st["currency"] or "EUR"
    bank = account_for(company_id, st["iban"], cur)
    fc = cur != "EUR"           # devízový účet: sumy výpisu sú v cudzej mene, eurá dopočíta riadok kurzom z predchádzajúceho dňa
    file = store() if store else {"file_name": file_name}        # pôvodný súbor výpisu sa uchová pri doklade
    doc_id = ledger.create_document(company_id, {"kind": "BV", "ext_number": st["number"], "date_issue": max(dates),
                                                 "date_tax": max(dates), "text": f"Bankový výpis {st['iban'] or ''}",
                                                 "source": "bank", **file, "status": "proposed",
                                                 "meta": {"iban": st["iban"], "fingerprint": _fingerprint(st), "account": bank, "currency": cur,
                                                          "opening": st["opening"], "closing": st["closing"],
                                                          "date_from": min(dates), "date_to": max(dates)}}, actor)
    open_items = [o for o in ledger.open_items(company_id) if not (o.get("unclear") or o.get("gateway"))]
    pay_pal = providers.paypal(company_id)
    # položky podľa symbolu (bez úvodných núl) a podľa sumy v centoch: prezerať všetky pri každom pohybe trvalo vo veľkej firme sekundy
    by_vs, by_sum, used = {}, {}, set()
    for o in open_items:
        by_vs.setdefault((o["ref"] or "").lstrip("0"), []).append(o)
        by_sum.setdefault(round(abs(o["balance"]) * 100), []).append(o)
    pnames = {p["id"]: p["name"] for p in db.q("SELECT id, name FROM partners WHERE company_id=?", (company_id,))}
    stats = {"paired": 0, "schedule": 0, "rule": 0, "unmatched": 0}
    own_c = db.one("SELECT vat_payer, ic_dph FROM companies WHERE id=?", (company_id,)) or {}
    no_vat = not own_c.get("vat_payer") and not own_c.get("ic_dph")
    rows = []
    # bod 2: účty protistrán, ktoré v adresári nikto nemá, sa naraz pozrú v zozname Finančnej správy (účet -> IČ DPH -> práve jeden partner firmy)
    by_iban = {ledger.norm_iban(e["iban"]): ledger.partner_by_iban(company_id, e["iban"]) for e in st["entries"] if e["iban"]}
    unknown = [i for i, pid in by_iban.items() if not pid]
    if unknown:
        from . import fsiban
        vat = {}
        for r in db.q("SELECT id, ic_dph FROM partners WHERE company_id=? AND coalesce(ic_dph, '')<>''", (company_id,)):
            vat.setdefault(fsiban._norm(r["ic_dph"]), []).append(r["id"])
        for iban, payers in fsiban.payers_for(unknown).items():
            fit = {pid for v in payers for pid in vat.get(v, ())}
            if len(fit) == 1:
                by_iban[iban] = fit.pop()
    notes, learn = [], []
    sk = lambda d: ".".join(reversed(d.split("-")))
    money = lambda v: f"{v:,.2f}".replace(",", " ").replace(".", ",")
    own_ibans = {_norm(a["iban"]) for a in accounts(company_id)}
    days: dict[str, list] = {}
    for e in st["entries"]:         # platby z účtu podľa dňa: podľa nich sa pozná daň, ktorú banka poslala bez textu
        if e["amount"] < 0 and not bankrows.digits(e.get("code")).startswith(("4000060", "4000030", "900008011", "900002011", "30000201")):
            days.setdefault(e["date"], []).append(e)
    for e in st["entries"]:
        # druh pohybu podľa kódu banky; kód bez textu sa vysvetľuje platbami toho istého dňa. Daň, poplatok a hotovosť sa s faktúrami nepárujú;
        # VS pri platbe kartou dáva banka svoj (jedna ho má pri každej rovnaký), na párovanie sa nepoužije.
        fixed = bankrows.recognise(e, [x for x in days.get(e["date"], ()) if x is not e], own_ibans)
        if fixed:
            e = {**e, "vs": None}
        card = fixed if fixed and fixed["kind"] in ("card", "cardback") else None
        fixed = None if card else fixed
        amt, credit = abs(e["amount"]), e["amount"] > 0
        base = {"date": e["date"], "amount": amt, "text": (e["name"] or "") + (" - " + e["text"] if e["text"] else ""),
                "ref": e["vs"]}
        if fc:          # otvorená položka sa hľadá podľa zostatku v mene výpisu
            from . import fx
            hit = next((o for o in by_vs.get((e["vs"] or "").lstrip("0"), ()) if id(o) not in used and e["vs"] and o["ref"] == e["vs"] and (o["balance"] > 0) == credit
                        and abs(abs(fx._position(company_id, o["account"], e["vs"], o["partner_id"], cur)[1]) - amt) < 0.011), None)
        partner = None
        if e["iban"] and not fixed:
            pid = by_iban.get(ledger.norm_iban(e["iban"]))             # hlavný aj ďalšie účty partnera, inak zoznam Finančnej správy
            partner = {"id": pid} if pid else None
        doubt, third = None, None
        if not fc:
            # variabilný symbol sa porovnáva bez úvodných núl (banka ho dopĺňa na 10 miest); rovnaký VS a sumu môžu mať dvaja partneri
            vsn = (e["vs"] or "").lstrip("0")
            cands = [o for o in (by_vs.get(vsn, ()) if vsn else ()) if id(o) not in used and abs(abs(o["balance"]) - amt) < 0.011 and (o["balance"] > 0) == credit]
            if partner and cands:
                mine = [o for o in cands if o.get("partner_id") == partner["id"]]
                cands = mine or cands          # položka partnera, ktorému účet patrí, má prednosť; inak rozhodne VS a suma (bod 1)
            if len(cands) > 1 and e["name"]:
                from . import reader
                named = [o for o in cands if reader.same_party_name(pnames.get(o["partner_id"]), e["name"])]
                cands = named if len(named) == 1 else cands
            if len(cands) > 1:
                doubt = "rovnaký VS a suma u viacerých partnerov - over, komu úhrada patrí"
            hit = cands[0] if len(cands) == 1 else None
            if hit and partner and hit.get("partner_id") and hit["partner_id"] != partner["id"]:
                third, hit = hit, None          # účet protistrany patrí inému partnerovi než položka: platí iný subjekt
        guess = None
        if not hit and not fixed and not fc and not e["vs"] and e["name"]:          # platba bez VS (kartou za blok): jediná otvorená položka s tou istou sumou a tým istým partnerom
            from . import reader
            same = [o for k in (-1, 0, 1) for o in by_sum.get(round(amt * 100) + k, ()) if id(o) not in used and abs(abs(o["balance"]) - amt) < 0.011 and (o["balance"] > 0) == credit and o.get("partner_id")
                    and reader.same_party_name(pnames.get(o["partner_id"]), e["name"])]
            guess = same[0] if len(same) == 1 else None
        own = None
        if not hit and not third and not guess and not doubt and not fc and partner:          # bod 4: VS chýba alebo nesedí, partner je známy podľa účtu
            same = [o for k in (-1, 0, 1) for o in by_sum.get(round(amt * 100) + k, ()) if id(o) not in used and abs(abs(o["balance"]) - amt) < 0.011 and (o["balance"] > 0) == credit]
            his = [o for o in same if o.get("partner_id") == partner["id"]]
            if len(his) == 1:
                own = his[0]
                others = sorted({pnames.get(o["partner_id"]) or "bez partnera" for o in same if o.get("partner_id") != partner["id"]})
        if fixed:
            row = {**base, "status": "draft", "how": fixed["why"], "bank_kind": fixed["kind"]}
            row["md"], row["d"] = (bank, fixed["account"]) if credit else (fixed["account"], bank)
            stats["rule"] += 1
        elif hit:
            used.add(id(hit))
            row = {**base, "ref": hit["ref"], "partner_id": hit["partner_id"], "status": "posted", "how": "saldokonto"}
            row["md"], row["d"] = (bank, hit["account"]) if credit else (hit["account"], bank)
            stats["paired"] += 1
            if credit and e["iban"] and e["name"] and hit.get("partner_id"):          # bod 3: kandidát na naučenie účtu, rozhodne sa po zaúčtovaní výpisu
                from . import reader
                if reader.same_party_name(pnames.get(hit["partner_id"]), e["name"]):
                    learn.append({"iban": ledger.norm_iban(e["iban"]), "partner_id": hit["partner_id"], "ref": hit["ref"], "date": e["date"], "amount": amt})
        elif third:               # bod 1: návrh na partnera položky, výpis sa sám nezaúčtuje
            used.add(id(third))
            who = pnames.get(partner["id"]) or e["name"] or ""
            row = {**base, "ref": third["ref"], "partner_id": third["partner_id"], "status": "draft",
                   "how": (f"platí iný subjekt: {who} - over" if credit else f"úhrada na účet iného subjektu: {who} - over")}
            row["md"], row["d"] = (bank, third["account"]) if credit else (third["account"], bank)
            stats["rule"] += 1
        elif guess:               # len návrh: výpis sa sám nezaúčtuje, účtovník spárovanie potvrdí
            used.add(id(guess))
            row = {**base, "ref": guess["ref"], "partner_id": guess["partner_id"], "status": "draft", "how": "suma a názov partnera, bez VS - over"}
            row["md"], row["d"] = (bank, guess["account"]) if credit else (guess["account"], bank)
            stats["rule"] += 1
        elif doubt:               # sporné spárovanie: riadok ostane nespárovaný s poznámkou a výpis sa sám nezaúčtuje
            row = {**base, "partner_id": partner["id"] if partner else None, "status": "draft", "how": doubt}
            row["md"], row["d"] = (bank, ledger.UNCLEAR_IN) if credit else (ledger.UNCLEAR_OUT, bank)
            stats["unmatched"] += 1
        elif not fc and credit and e["vs"] and (zv := db.one("SELECT partner_id FROM documents WHERE company_id=? AND kind='ZV' AND status='posted' AND vs=?",
                                                 (company_id, e["vs"]))) and (not partner or partner["id"] == zv["partner_id"]):
            row = {**base, "md": bank, "d": "324", "partner_id": zv["partner_id"], "status": "posted", "how": "zálohová faktúra"}
            stats["advance"] = stats.get("advance", 0) + 1
        elif not fc and not credit and e["vs"] and (zp := db.one("SELECT partner_id FROM documents WHERE company_id=? AND kind='ZP' AND status='posted' AND vs=?",
                                                     (company_id, e["vs"]))) and (not partner or partner["id"] == zp["partner_id"]):
            row = {**base, "md": "314", "d": bank, "partner_id": zp["partner_id"], "status": "posted", "how": "zálohová faktúra prijatá"}
            stats["advance"] = stats.get("advance", 0) + 1
        elif not fc and not credit and (sm := schedules.match_payment(company_id, e["vs"], amt, e["date"])):
            row = {**base, "md": sm["liability_account"], "d": bank, "partner_id": sm["schedule"]["partner_id"],
                   "status": "posted", "how": "splátkový kalendár", "_item": sm["item"]["id"]}
            stats["schedule"] += 1
        elif own:                 # bod 4: len návrh
            used.add(id(own))
            row = {**base, "ref": own["ref"], "partner_id": own["partner_id"], "status": "draft",
                   "how": ("partner podľa účtu protistrany a suma, VS nesedí na žiadnu položku - over" if e["vs"] else "partner podľa účtu protistrany a suma, VS chýba - over")
                          + (f" (rovnakú sumu má otvorenú aj: {', '.join(others)})" if others else "")}
            row["md"], row["d"] = (bank, own["account"]) if credit else (own["account"], bank)
            stats["rule"] += 1
        else:
            hay = f"{e['name'] or ''} {e['text']}".lower()
            rule = None if card else _tax_rule(e["iban"], e["date"]) or _payout(e, pay_pal) or next((r for r in RULES if re.search(r[0], hay)), None)
            if rule and rule[1] == "343" and no_vat:          # neplatiteľ DPH neplatí: platbu úradu bez určenej dane rozhodne účtovník
                rule = None
            other = rule[1] if rule else ledger.UNCLEAR_IN if credit else ledger.UNCLEAR_OUT
            row = {**base, "partner_id": partner["id"] if partner else None, "status": "draft",
                   "how": rule[2] if rule else card["why"] if card else "nespárované", "bank_kind": rule[3] if rule else card["kind"] if card else None}
            row["md"], row["d"] = (bank, other) if credit else (other, bank)
            stats["rule" if rule else "unmatched"] += 1
        if row.get("bank_kind") == "gateway" and row["how"].endswith("over"):         # suma v texte nesedí: rozhodne účtovník
            row["bank_kind"] = "check"
        if (row["how"].endswith("over") or " - over" in row["how"]) and row.get("bank_kind") is None and not ledger.no_party(row["d"] if credit else row["md"]):
            row["bank_kind"] = "pair"           # spárované s výhradou: jeden zoznam na potvrdenie
        row["bank_why"] = row["how"]
        row["bank_ok"] = bankrows.AUTO if row["status"] == "posted" else None          # VS a presná suma: netreba sa pýtať
        if row["how"].endswith("over") or " - over" in row["how"]:          # poznámka pre účtovníka na karte dokladu
            notes.append(f"{sk(e['date'])} {money(amt)}{' VS ' + e['vs'] if e['vs'] else ''}: {row['how']}")
        rows.append(row)
        if row.get("bank_kind") == "gateway" and not fc and (parts := providers.split(e["text"])) and parts[1] > 0:          # hrubá suma a poplatok sú v texte: poplatok ide proti bráne
            rows.append({"date": e["date"], "amount": r2(parts[1]), "text": f"Poplatok z platieb {money(parts[0])} - {e['name'] or ''}".rstrip(" -"), "md": providers.FEE_ACCOUNT, "d": row["d"], "ref": None, "partner_id": None,
                         "status": "draft", "how": "Poplatok poskytovateľa podľa textu platby (§ 70 ods. 7 postupov účtovania)", "bank_kind": "gwfee", "bank_why": "Poplatok poskytovateľa podľa textu platby (§ 70 ods. 7 postupov účtovania)", "bank_ok": None})
    # z účtu, z ktorého v tom istom výpise platili dvaja partneri (platobná brána, zberný účet), sa neučí nič
    twice = {i for i in {c["iban"] for c in learn} if len({c["partner_id"] for c in learn if c["iban"] == i}) > 1}
    learn = [c for c in learn if c["iban"] not in twice]
    if notes or learn:
        meta = json.loads(db.one("SELECT meta FROM documents WHERE id=?", (doc_id,))["meta"] or "{}")
        meta.update({k: v for k, v in (("bank_notes", notes), ("learn_ibans", learn)) if v})
        db.run("UPDATE documents SET meta=? WHERE id=?", (json.dumps(meta, ensure_ascii=False), doc_id))
    complete = may_post and not stats["rule"] and not stats["unmatched"]
    for row in rows:
        item = row.pop("_item", None)
        how = row.pop("how")
        row["status"] = "posted" if complete else "draft"        # riadky výpisu idú do kníh spolu s dokladom, nie skôr
        if fc:
            row.update(currency=cur, fc_amount=row["amount"], amount=None)
        eid = ledger.add_entry(company_id, {**row, "doc_id": doc_id, "dppo_note": None}, actor)
        if item:
            db.run("UPDATE schedule_items SET paid_entry_id=? WHERE id=?", (eid, item))
        row["how"] = how
    if complete:
        db.run("UPDATE documents SET status='posted', posted_by=?, posted_at=CURRENT_TIMESTAMP WHERE id=?", (actor, doc_id))
        learn_ibans(company_id, doc_id, actor)
    db.run("UPDATE documents SET ai_note=? WHERE id=?",
           (f"Spárované: {stats['paired']} saldokonto, {stats['schedule']} splátky; návrhy podľa pravidiel: "
            f"{stats['rule']}; nespárované: {stats['unmatched']}" + (f"; úhrady zálohových faktúr (324): {stats['advance']}" if stats.get("advance") else ""), doc_id))
    rec = reconcile(company_id, db.one("SELECT * FROM documents WHERE id=?", (doc_id,)))
    return {"doc_id": doc_id, "stats": stats, "rows": rows, "bank": rec}
