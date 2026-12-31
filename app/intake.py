"""Príjem nahratých dokladov: čítanie súboru (reader) a zápis výsledku do dokladov.

Čítanie má dve fázy, aby volanie modelu nedržalo zámok zápisov celého programu:
  phase_read   - nič nezapisuje: načíta súbor, zavolá čítanie (model alebo program) a vráti výsledok,
  phase_apply  - zapíše výsledok v jednej transakcii: hlavička dokladu, partner, návrh predkontácie, alebo dôvod, prečo sa neúčtuje.
Fronta (queue, worker) spúšťa obe fázy na pozadí po nahratí; cesta /read?wait=1 ich spraví hneď za sebou.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import re
import unicodedata

from . import ai, auth, bank, db, engine, ledger, reader, registers

STATE: dict[int, dict] = {}          # doklad -> {"company_id", "state": queued|reading|done|error, "error"}; len v pamäti
_queue: asyncio.Queue | None = None
_loop: asyncio.AbstractEventLoop | None = None
READABLE = ("pdf", "image", "heic", "office")


def _doc(cid: int, did: int) -> dict | None:
    return db.one("SELECT * FROM documents WHERE id=? AND company_id=?", (did, cid))


def _file(doc: dict) -> bytes | None:
    p = doc.get("file_path")
    if not p or not os.path.exists(p):
        return None
    with open(p, "rb") as f:
        return f.read()


def waiting(doc: dict) -> bool:
    """Doklad zo schránky so súborom, ktorý ešte nikto nečítal ani nevyplnil."""
    if doc["status"] != "inbox" or doc["kind"] not in ("FP", "PD", "ZP") or not doc.get("file_path"):
        return False
    meta = json.loads(doc["meta"]) if doc.get("meta") else {}
    return "read" not in meta and not doc.get("partner_id") and not doc.get("total")


def phase_read(cid: int, did: int, actor: str = "ai", use_model: bool | None = None, side: str | None = None) -> dict | None:
    doc, company = _doc(cid, did), db.one("SELECT * FROM companies WHERE id=?", (cid,))
    if not doc or not company or doc["status"] != "inbox":
        return None
    data = _file(doc)
    if data is None or reader.sniff(data, doc.get("file_name") or "") not in READABLE:
        return None
    res = reader.read(data, doc.get("file_name") or "doklad", company, did, actor, use_model, accounts=lambda found: accounts_of(company, found), side=side)
    res["data"] = data
    for d in res.get("documents") or []:        # nový slovenský dodávateľ: údaje z registrov, kým sa nedrží zámok zápisov (automatizácia 7)
        dec = (d.get("triage") or {}).get("decision")
        sup = (d.get("customer") if dec == "issue" else d.get("supplier")) or {}       # pri faktúre, ktorú firma vystavila, je partnerom odberateľ
        ico = re.sub(r"\D", "", str(sup.get("ico") or ""))
        if dec in ("book", "issue") and len(ico) == 8 and str(sup.get("country") or "SK").upper() == "SK" \
                and not ledger.find_partner(cid, {k: v for k, v in sup.items() if k != "person"}):
            d["register"] = registers.for_reading(ico)
        # nový dodávateľ z iného členského štátu s IČ DPH: názov a adresa z VIES hneď pri čítaní, nielen overenie v nočnej úlohe
        vat = re.sub(r"[^A-Za-z0-9]", "", str(sup.get("ic_dph") or "")).upper()
        if dec in ("book", "issue") and len(vat) > 4 and vat[:2] in ai.EU \
                and not ledger.find_partner(cid, {k: v for k, v in sup.items() if k != "person"}):
            d["vies"] = registers.vies_for_reading(vat)
    return res


def accounts_of(company: dict, found: list[str]) -> tuple[set[str], set[str]]:
    """Z účtov nájdených na doklade: ktoré sú účty firmy a ktoré preukázateľne patria niekomu inému. Účet firmy = jej IBAN, jej bankové účty
    a účty, ktoré firma oznámila Finančnej správe; cudzí = účet partnera z adresára alebo účet iného platiteľa v zozname Finančnej správy.
    Podklad pre reader.party_role: vlastný účet ako účet na úhradu znamená, že doklad vystavila firma."""
    cid, norm = company["id"], ledger.norm_iban
    own = {norm(company.get("iban"))} | {norm(r["iban"]) for r in bank.accounts(cid)}
    own.discard("")
    rest = [i for i in map(norm, found) if i and i not in own]
    other = {i for i in rest if ledger.partner_by_iban(cid, i)}
    mine = re.sub(r"[^A-Za-z0-9]", "", str(company.get("ic_dph") or "")).upper()
    try:
        from . import fsiban
        for iban, payers in fsiban.payers_for(rest).items():
            if mine and mine in payers:
                own.add(iban), other.discard(iban)
            elif payers:
                other.add(iban)
    except Exception:
        pass
    return own, other


def _lines(d: dict, flags: list[str]) -> list[dict]:
    lines = [dict(ln) for ln in d["lines"]]
    if not lines and d.get("total") is not None:
        net, vat = d.get("total_net"), d.get("vat_total")
        if net is not None and vat is not None and net:
            lines = [{"name": d["summary"], "base": net, "rate": round(100 * vat / net), "vat": vat}]
        elif not (d.get("supplier") or {}).get("ic_dph") and d["type"] != "receipt":
            lines = [{"name": d["summary"], "base": d["total"], "rate": 0, "vat": None}]       # dodávateľ bez IČ DPH: neplatiteľ
        else:
            flags.append("rozpis DPH sa nepodarilo prečítať - návrh počíta so základnou sadzbou")
    if d["type"] == "credit_note":
        for ln in lines:
            ln["base"] = -abs(ln["base"])
            if ln.get("vat") is not None:
                ln["vat"] = -abs(ln["vat"])
    return lines


def _note(eng: str | None, text: str, flags: list[str]) -> str:
    return f"[{eng or 'program'}] " + "; ".join(x for x in [text.strip(), *("POZOR: " + f for f in flags)] if x)


def _set_meta(did: int, meta: dict) -> None:
    db.run("UPDATE documents SET meta=? WHERE id=?", (json.dumps(meta, ensure_ascii=False), did))


def _partner_from_register(cid: int, sup: dict, reg: dict, flags: list[str], who: str = "dodávateľ") -> int:
    """Nový partner z prečítaného dokladu: názov, sídlo, DIČ a IČ DPH z registrov (RPO, Register účtovných závierok, VIES), z dokladu len to,
    čo registre nemajú (účet, e-mail). Čo sa od dokladu líši, ide do poznámky pre účtovníka - partnera potvrdí schválením dokladu."""
    row = {k: sup.get(k) for k in ("iban", "email", "peppol_id") if sup.get(k)}
    row.update({k: reg[k] for k in ("name", "ico", "street", "zip", "city", "country", "dic") if reg.get(k)})
    read_vat = re.sub(r"[^A-Za-z0-9]", "", str(sup.get("ic_dph") or "")).upper()
    note = []
    if reg.get("vat") == "valid":
        row.update(ic_dph=reg["ic_dph"], vies_valid=1, vies_checked=reg.get("vies_checked"), vies_name=reg.get("vies_name"))
        if read_vat and read_vat != reg["ic_dph"]:
            note.append(f"na doklade je IČ DPH {sup['ic_dph']}, VIES potvrdil {reg['ic_dph']}")
    elif read_vat:
        row["ic_dph"] = sup["ic_dph"]
        note.append(f"IČ DPH {sup['ic_dph']} z dokladu VIES nepozná - over, či je {who} platiteľ" if reg.get("vat") == "none" else f"IČ DPH {sup['ic_dph']} je z dokladu, VIES ho nepotvrdil ani nevyvrátil")
    if not row.get("dic") and sup.get("dic"):
        row["dic"] = sup["dic"]
    fold = lambda x: re.sub(r"[^a-z0-9]", "", "".join(ch for ch in unicodedata.normalize("NFD", str(x).lower()) if not unicodedata.combining(ch)))
    same = lambda a, b: fold(a) == fold(b)
    if sup.get("name") and not same(sup["name"], reg["name"]):
        note.append(f"na doklade je názov {sup['name']}")
    if reg.get("terminated"):
        note.append(f"subjekt je podľa registra zaniknutý ({reg['terminated']})")
    row.update(company_id=cid, iban_new=1 if row.get("iban") else 0)          # účet je z dokladu, registre ho nemajú
    pid = db.insert("partners", row)
    db.audit("ai", cid, "create", "partner", pid, {"from": "register", "sources": reg.get("sources"), "ico": reg.get("ico")})
    flags.append(f"nový partner {reg['name']} je založený podľa registrov ({', '.join(reg.get('sources') or [])})" + ("; " + "; ".join(note) if note else ""))
    return pid


def _partner_from_vies(cid: int, sup: dict, v: dict, flags: list[str], who: str = "dodávateľ") -> int | None:
    """Nový zahraničný partner z prečítaného dokladu: VIES číslo potvrdil - názov a adresa sú z VIES (štáty, ktoré ich nezverejňujú, napr. Nemecko,
    dajú len potvrdenie; vtedy ostáva, čo sa prečítalo), z dokladu účet a e-mail. VIES číslo nepozná - partner je z dokladu s upozornením."""
    vat = v.get("vat") or re.sub(r"[^A-Za-z0-9]", "", str(sup.get("ic_dph") or "")).upper()
    country = {"EL": "GR"}.get(vat[:2], vat[:2])
    if v.get("valid") is False:
        flags.append(f"IČ DPH {vat} VIES nepozná - over ho u dodávateľa; bez platného čísla nejde o nadobudnutie ani službu s prenosom daňovej povinnosti" if who == "dodávateľ" else
                     f"IČ DPH {vat} VIES nepozná - over ho u odberateľa skôr, než ostane kód dodania do iného členského štátu")
        return None
    name = v.get("name") or sup.get("name")
    if not name:
        return None
    row = {k: sup.get(k) for k in ("iban", "email", "peppol_id", "street", "zip", "city") if sup.get(k)}
    addr = registers.address_parts(v.get("address_lines") or [], vat[:2])
    if addr:
        row.update({k: None for k in ("street", "zip", "city")}); row.update(addr)
    row.update(name=name, ic_dph=vat, country=country, vies_valid=1, vies_checked=v.get("checked"), vies_name=v.get("name"), company_id=cid, iban_new=1 if row.get("iban") else 0)
    pid = db.insert("partners", {k: x for k, x in row.items() if x is not None})
    fold = lambda x: re.sub(r"[^a-z0-9]", "", "".join(ch for ch in unicodedata.normalize("NFD", str(x).lower()) if not unicodedata.combining(ch)))
    note = []
    if v.get("name") and sup.get("name") and fold(sup["name"]) != fold(v["name"]):
        note.append(f"na doklade je názov {sup['name']}")
    if not v.get("name"):
        note.append("štát partnera názov a adresu vo VIES nezverejňuje, sú z dokladu")
    db.audit("ai", cid, "create", "partner", pid, {"from": "vies", "ic_dph": vat})
    flags.append(f"nový partner {name} je založený podľa VIES (IČ DPH {vat} je platné)" + ("; " + "; ".join(note) if note else ""))
    return pid


def _book(company: dict, doc: dict, d: dict, eng: str | None, actor: str) -> dict:
    """Doklad firmy: hlavička z prečítaných údajov a návrh predkontácie (pravidlá a história partnera)."""
    cid, did, tri = company["id"], doc["id"], d["triage"]
    flags = list(tri["flags"])
    sup = {k: v for k, v in (d.get("supplier") or {}).items() if k != "person"}
    pid = ledger.find_partner(cid, sup)
    reg = d.get("register") if not pid else None
    if reg and reg.get("name"):
        pid = _partner_from_register(cid, sup, reg, flags)
    elif not pid and d.get("vies"):
        pid = _partner_from_vies(cid, sup, d["vies"], flags)
    if not pid and sup.get("name"):
        pid = ledger.get_or_create_partner(cid, sup)
    if not pid and (sup.get("ico") or sup.get("ic_dph")):       # názov sa neprečítal: partner sa nezakladá len z čísla
        flags.append("dodávateľ " + " / ".join(x for x in (sup.get("ico"), sup.get("ic_dph")) if x) + " nie je v adresári partnerov a jeho názov sa nepodarilo prečítať")
    total = d["total"] if d["type"] != "credit_note" else -abs(d["total"])
    issue = d.get("date_issue") or dt.date.today().isoformat()
    lines = _lines(d, flags)
    lo, year = auth.years_open(company, int(issue[:4]))
    if not lo - 1 <= int(issue[:4]) <= year + 1:
        flags.append(f"dátum dokladu {issue} je ďaleko od účtovného roka {year}")
    meta = {**(json.loads(doc["meta"]) if doc.get("meta") else {}), "lines": lines, "supplier": d.get("supplier") or {}, "customer": d.get("customer") or {},
            "iban": (d.get("supplier") or {}).get("iban"), "total": total, "currency": d.get("currency") or "EUR", "total_net": d.get("total_net"), "simplified": d["type"] == "receipt",
            "payment": d.get("payment"), "paid": d.get("paid"),
            "read": {"engine": eng, "type": d["type"], "decision": "book", "flags": flags, "confidence": d["confidence"], "summary": d["summary"], **{k: d[k] for k in ("records", "records_off") if d.get(k)}}}
    if lines and len({ln["rate"] for ln in lines}) == 1:
        meta["rate"] = lines[0]["rate"]
    credit_vs = None
    if d["type"] == "credit_note":           # dobropis: pôvodná faktúra toho istého dodávateľa podľa čísla; jej VS spojí oba doklady v saldokonte
        ref = str(d.get("ref_number") or "").strip()
        orig = pid and ref and db.one("""SELECT id, number, ext_number, vs FROM documents WHERE company_id=? AND partner_id=? AND kind='FP' AND id<>? AND total>0
                                         AND (ext_number=? OR (vs<>'' AND vs=?)) ORDER BY date_issue DESC""", (cid, pid, did, ref, ledger.digits(ref)))
        if orig:
            credit_vs = orig["vs"] or ledger.digits(orig["ext_number"] or "")
            meta["corrects"] = {"number": orig["ext_number"] or ref}        # kontrolný výkaz oddiel C.2
            meta["read"]["credit_of"] = {"id": orig["id"], "number": orig["number"], "ext_number": orig["ext_number"]}
            flags.append(f"dobropis k faktúre {orig['ext_number'] or ref} (doklad {orig['number']}): účtuje sa opačne ako faktúra, 321 na strane MD a sumy riadkov sú kladné, v saldokonte sa započíta s ňou")
        else:
            if ref:
                meta["corrects"] = {"number": ref}
            flags.append("dobropis: účtuje sa opačne ako faktúra, 321 na strane MD a sumy riadkov sú kladné")
            flags.append("pôvodná faktúra" + (f" {ref}" if ref else "") + " sa v programe nenašla" +
                         (", jej číslo je zapísané z dokladu - over ho v hlavičke (Opravuje faktúru č.)" if ref else " a jej číslo sa nepodarilo prečítať - doplň ho v hlavičke (Opravuje faktúru č.), patrí do kontrolného výkazu"))
    cur = d.get("currency") or "EUR"
    if cur != "EUR":
        try:
            from . import fx
            db.run("UPDATE documents SET currency=?, fx_rate=? WHERE id=?", (cur, fx.rate_for(cur, d.get("date_tax") or issue), did))
        except Exception:
            flags.append(f"doklad je v mene {cur}, kurz sa nepodarilo zistiť - doplň ho v hlavičke")
    _set_meta(did, meta)
    patch = {"partner_id": pid, "ext_number": d.get("number"), "vs": credit_vs or d.get("vs") or "", "date_issue": issue, "date_tax": d.get("date_tax") or issue,
             "date_due": d.get("date_due") or "", "total": total, "text": (lines[0]["name"] if lines and lines[0].get("name") else reader.cut(d["summary"], 300)) or doc.get("file_name")}
    try:
        ledger.update_document_header(cid, did, patch, actor)
    except ValueError as e:              # duplicita čísla faktúry pri partnerovi, zamknuté obdobie: doklad ostáva v schránke s dôvodom
        patch.pop("ext_number"), patch.pop("vs")
        try:
            ledger.update_document_header(cid, did, patch, actor)
        except ValueError:
            pass
        meta["read"].update(decision="ask", reason=str(e))
        _set_meta(did, meta)
        db.run("UPDATE documents SET ai_note=?, ai_conf=NULL WHERE id=?", (_note(eng, str(e), flags), did))
        return {"id": did, "decision": "ask"}
    doc = _doc(cid, did)
    pr = ai.propose(cid, doc, use_model=False)
    entries = ledger.build_invoice_entries(company, doc, pr["lines"])
    if not entries:
        meta["read"].update(decision="ask", reason="Doklad nemá sumu, z ktorej by sa dala navrhnúť predkontácia")
        _set_meta(did, meta)
        db.run("UPDATE documents SET ai_note=? WHERE id=?", (_note(eng, meta["read"]["reason"], flags), did))
        return {"id": did, "decision": "ask"}
    ledger.post_document(cid, did, entries, "draft", "ai")
    conf = round(min(pr["confidence"], d["confidence"] or 0.4) * (0.8 if flags else 1), 2)
    db.run("UPDATE documents SET ai_note=?, ai_conf=? WHERE id=?", (_note(eng, f"prečítané: {reader.TYPES[d['type']]}; {pr['note']}", flags), conf, did))
    db.audit("ai", cid, "read", "document", did, {"engine": eng, "type": d["type"], "confidence": conf, "flags": flags})
    return {"id": did, "decision": "book", "wants_model": pr["confidence"] < 0.8}


def _issue(company: dict, doc: dict, d: dict, eng: str | None, actor: str) -> dict:
    """Faktúra alebo dobropis, ktorý firma vystavila mimo programu (prišiel poštou alebo nahratím): doklad zo schránky sa zmení na vystavenú
    faktúru s poradovým číslom z radu FVX (rad faktúr programu ostáva súvislý), číslo faktúry je v ext_number, a dostane návrh 311 / 60x a 343.
    Odberateľ je partner (z registrov ako dodávateľ pri prijatej faktúre), príloha ostáva pri doklade. To isté číslo faktúry druhý raz sa
    nenavrhne: doklad ostane v schránke s dôvodom. Nič sa neúčtuje - výsledkom je návrh, ktorý schvaľuje účtovník."""
    cid, did, tri = company["id"], doc["id"], d["triage"]
    flags = list(tri["flags"])
    number = " ".join(str(d.get("number") or "").split())
    back = lambda reason: _hold(company, doc, {**d, "triage": {**tri, "decision": "ask", "reason": reason}}, eng, actor)
    dup = ledger.issued_twice(cid, number, did)
    if dup:
        return back(f"Vystavená faktúra č. {number} už je v dokladoch ako {dup['number']} z {'.'.join(reversed((dup['date_issue'] or '').split('-')))} "
                    f"({dup['total'] or 0:.2f} EUR) - druhýkrát sa nenavrhla. Ak je to ten istý doklad, tento zmaž.")
    if not number:
        flags.append("číslo faktúry sa nepodarilo prečítať - doplň ho v hlavičke, bez neho program nestráži, či tu faktúra už nie je")
    cus = {k: v for k, v in (d.get("customer") or {}).items() if k not in ("person", "iban")}       # účet na vystavenej faktúre je účet firmy, nie odberateľa
    db.run("SAVEPOINT vystavena")
    try:
        pid = ledger.find_partner(cid, cus)
        reg = d.get("register") if not pid else None
        if reg and reg.get("name"):
            pid = _partner_from_register(cid, cus, reg, flags, "odberateľ")
        elif not pid and d.get("vies"):
            pid = _partner_from_vies(cid, cus, d["vies"], flags, "odberateľ")
        if not pid and cus.get("name"):
            pid = ledger.get_or_create_partner(cid, cus)
            if str(eng or "").startswith("program") and not (cus.get("ico") or cus.get("ic_dph")):
                flags.append(f"odberateľ bez IČO: názov {cus['name']} je z riadku pri označení Odberateľ - over ho")
        if not pid:
            ids = " / ".join(x for x in (cus.get("ico"), cus.get("ic_dph")) if x)
            flags.append((f"odberateľ {ids} nie je v adresári partnerov a jeho názov sa nepodarilo prečítať" if ids else "odberateľ sa nepodarilo prečítať") + " - doplň ho v hlavičke")
        credit = d["type"] == "credit_note"
        total = -abs(d["total"]) if credit else d["total"]
        issue = d.get("date_issue") or dt.date.today().isoformat()
        lines = _lines(d, flags)
        bare = False
        if company.get("vat_payer") and any(not ln.get("rate") for ln in lines):       # platiteľ fakturuje bez dane: dôvod z odberateľa alebo z textu dokladu
            vat = re.sub(r"[^A-Za-z0-9]", "", str(((db.one("SELECT ic_dph FROM partners WHERE id=?", (pid,)) or {}) if pid else {}).get("ic_dph") or cus.get("ic_dph") or "")).upper()
            cat = "K" if len(vat) > 4 and vat[:2] in ai.EU and vat[:2] != "SK" else d.get("zero_hint")
            for ln in lines:
                if not ln.get("rate") and cat:
                    ln["tax_category"] = cat
            bare = not cat
            flags.append("faktúra je bez dane: " + ({"K": "odberateľ má IČ DPH iného členského štátu, navrhnutý je kód dodania do IČŠ - over, či ide o tovar (VEUT) alebo službu (VEUS)",
                                                   "AE": "podľa textu dokladu ide o prenesenie daňovej povinnosti (VPDP)", "G": "podľa textu dokladu ide o vývoz tovaru (VEX)",
                                                   "E": "podľa textu dokladu ide o oslobodené plnenie (VOSL)"}.get(cat) or
                                                  "dôvod sa z dokladu nedá určiť, riadok je bez kódu DPH - vyber ho (VPDP, VOSL, VEUS, VEUT, VEX) alebo nechaj bez kódu, ak plnenie nie je predmetom dane v tuzemsku"))
        lo, year = auth.years_open(company, int(issue[:4]))
        if not lo - 1 <= int(issue[:4]) <= year + 1:
            flags.append(f"dátum dokladu {issue} je ďaleko od účtovného roka {year}")
        meta = {**(json.loads(doc["meta"]) if doc.get("meta") else {}), "external": True, "lines": lines, "supplier": d.get("supplier") or {}, "customer": d.get("customer") or {},
                "total": total, "currency": d.get("currency") or "EUR", "total_net": d.get("total_net"), "payment": d.get("payment"), "paid": d.get("paid"),
                "read": {"engine": eng, "type": d["type"], "decision": "issue", "flags": flags, "confidence": d["confidence"], "summary": d["summary"]}}
        if lines and len({ln["rate"] for ln in lines}) == 1:
            meta["rate"] = lines[0]["rate"]
        if credit:              # dobropis: pôvodná vystavená faktúra tomu istému odberateľovi podľa čísla (KV oddiel C.1, párovanie v saldokonte)
            ref = " ".join(str(d.get("ref_number") or "").split())
            orig = pid and ref and next((r for r in db.q("SELECT id, number, ext_number, vs FROM documents WHERE company_id=? AND partner_id=? AND kind='FV' AND id<>? AND total>0 ORDER BY date_issue DESC",
                                                         (cid, pid, did)) if ledger.norm_number(ref) in (ledger.norm_number(r["ext_number"]), ledger.norm_number(r["number"]))), None)
            if orig:
                meta["corrects"] = {"number": orig["ext_number"] or orig["number"]}
                meta["read"]["credit_of"] = {"id": orig["id"], "number": orig["number"], "ext_number": orig["ext_number"]}
                flags.append(f"dobropis k faktúre {orig['ext_number'] or orig['number']} (doklad {orig['number']}): účtuje sa opačne ako faktúra, 311 na strane D a sumy riadkov sú kladné, v saldokonte sa započíta s ňou")
            else:
                if ref:
                    meta["corrects"] = {"number": ref}
                flags.append("dobropis: účtuje sa opačne ako faktúra, 311 na strane D a sumy riadkov sú kladné")
                flags.append("pôvodná faktúra" + (f" {ref}" if ref else "") + " sa v programe nenašla" +
                             (", jej číslo je zapísané z dokladu" if ref else " a jej číslo sa nepodarilo prečítať - doplň ho, patrí do kontrolného výkazu"))
        old = doc["number"]
        db.run("UPDATE documents SET kind='FV', number=?, meta=? WHERE id=?", (ledger.next_number(cid, ledger.EXTERNAL_SERIES, issue), json.dumps(meta, ensure_ascii=False), did))
        cur = d.get("currency") or "EUR"
        if cur != "EUR":
            try:
                from . import fx
                db.run("UPDATE documents SET currency=?, fx_rate=? WHERE id=?", (cur, fx.rate_for(cur, d.get("date_tax") or issue), did))
            except Exception:
                flags.append(f"doklad je v mene {cur}, kurz sa nepodarilo zistiť - doplň ho v hlavičke")
        ledger.update_document_header(cid, did, {"partner_id": pid, "ext_number": number or None, "vs": d.get("vs") or "", "date_issue": issue, "date_tax": d.get("date_tax") or issue,
                                                 "date_due": d.get("date_due") or "", "total": total,
                                                 "text": (lines[0]["name"] if lines and lines[0].get("name") else reader.cut(d["summary"], 300)) or doc.get("file_name")}, actor)
        now = _doc(cid, did)
        pr = ai.propose(cid, now, use_model=False)
        if bare:                # dôvod nulovej sadzby je neznámy: riadok bez kódu DPH, nie V23 s nulovou daňou
            pr["lines"] = [{**ln, "vat_code": None} if not float(ln.get("rate") or 0) else ln for ln in pr["lines"]]
        entries = ledger.build_invoice_entries(company, now, pr["lines"])
        if not entries:
            raise ValueError("Doklad nemá sumu, z ktorej by sa dala navrhnúť predkontácia")
        _set_meta(did, {**json.loads(now["meta"] or "{}"), **{k: meta[k] for k in ("read",)}})
        ledger.post_document(cid, did, entries, "draft", "ai")
    except ValueError as e:          # zamknuté obdobie, neplatný dátum, doklad bez sumy: nič z premeny neostane, doklad čaká v schránke s dôvodom
        db.run("ROLLBACK TO vystavena")
        db.run("RELEASE vystavena")
        return back(f"Faktúru vystavila táto firma, návrh vystavenej faktúry sa však nepodarilo pripraviť: {e}")
    db.run("RELEASE vystavena")
    conf = round(min(pr["confidence"], d["confidence"] or 0.4) * (0.8 if flags else 1), 2)
    db.run("UPDATE documents SET ai_note=?, ai_conf=? WHERE id=?", (_note(eng, f"prečítané: {reader.TYPES[d['type']]} vystavená firmou mimo programu; {pr['note']}", flags), conf, did))
    db.audit("ai", cid, "convert", "document", did, {"from": old, "kind": "FV", "external": True})
    db.audit("ai", cid, "read", "document", did, {"engine": eng, "type": d["type"], "decision": "issue", "confidence": conf, "flags": flags})
    return {"id": did, "decision": "issue", "wants_model": pr["confidence"] < 0.8}


def _hold(company: dict, doc: dict, d: dict, eng: str | None, actor: str) -> dict:
    """Doklad, ktorý sa neúčtuje alebo pri ktorom treba rozhodnutie: ostáva v schránke, v hlavičke je len to, čo pomôže pri pohľade na zoznam."""
    cid, did, tri = company["id"], doc["id"], d["triage"]
    if (d.get("party") or {}).get("role") == "unknown":        # druhá strana dokladu, ktorú program pozná z adresára: jej názov do formulára
        other = dict(d["party"].get("other") or {})
        known = not other.get("name") and ledger.find_partner(cid, other)
        if known:
            other["name"] = (db.one("SELECT name FROM partners WHERE id=?", (known,)) or {}).get("name")
        d = {**d, "party": {**d["party"], "other": {k: v for k, v in other.items() if v}}}
    meta = {**(json.loads(doc["meta"]) if doc.get("meta") else {}),
            "read": {"engine": eng, "type": d["type"], "decision": tri["decision"], "reason": tri["reason"], "flags": tri["flags"],
                     "supplier": d.get("supplier") or {}, "customer": d.get("customer") or {}, "summary": d["summary"], "confidence": d["confidence"],
                     # kto doklad vystavil: issued = firma (je na ňom ako dodávateľ), party = program to nevedel určiť (role unknown, other = druhá strana)
                     **({"issued": True} if reader.is_party(company, d.get("supplier")) and not reader.is_party(company, d.get("customer")) else {}),
                     **({"party": d["party"]} if (d.get("party") or {}).get("role") == "unknown" else {}),
                     **({"ref_number": d["ref_number"]} if d.get("ref_number") else {}),
                     **{k: d[k] for k in ("records", "records_off", "parties", "foreign") if d.get(k)},
                     # hlavička a rozpis podľa sadzieb: z nich sa predvyplní zálohová faktúra prijatá (tlačidlo v náhľade)
                     "number": d.get("number"), "vs": d.get("vs"), "date_due": d.get("date_due"), "currency": d.get("currency") or "EUR",
                     "lines": [{"base": ln["base"], "rate": ln["rate"]} for ln in _lines(d, [])] if (d.get("party") or {}).get("role") != "unknown" else
                              [{"base": ln["base"], "rate": ln["rate"]} for ln in d.get("lines") or []]}}
    _set_meta(did, meta)
    patch = {"text": reader.cut(d["summary"], 300) or doc.get("text")}
    if d.get("date_issue"):
        patch.update(date_issue=d["date_issue"], date_tax=d.get("date_tax") or d["date_issue"])
    if d.get("total") is not None:
        patch["total"] = d["total"]
    try:
        ledger.update_document_header(cid, did, patch, actor)
    except ValueError:
        pass
    db.run("UPDATE documents SET ai_note=?, ai_conf=NULL WHERE id=?", (_note(eng, tri["reason"], tri["flags"]), did))
    db.audit("ai", cid, "read", "document", did, {"engine": eng, "type": d["type"], "decision": tri["decision"], "reason": tri["reason"]})
    return {"id": did, "decision": tri["decision"]}


def payroll_entries(p: dict, day: str) -> tuple[list[dict], float]:
    """Riadky mzdového dokladu z mesačnej rekapitulácie a rozdiel kontroly: hrubá mzda + náhrada pri PN + príspevok na stravovanie
    + daňový bonus - odvody zamestnanca - daň - zrážky má dať sumu na výplatu."""
    SP, ZP = "336.1", "336.2"
    rows = [("521", "331", p["gross"], "Hrubé mzdy"), ("527", "331", p["sick_pay"], "Náhrada príjmu pri dočasnej PN"),
            ("527", "331", p["meal_allowance"], "Finančný príspevok na stravovanie"),
            ("331", SP, p["employee_social"], "Sociálne poistenie zamestnancov"), ("331", ZP, p["employee_health"], "Zdravotné poistenie zamestnancov"),
            ("524", SP, p["employer_social"], "Sociálne poistenie zamestnávateľa"), ("524", ZP, p["employer_health"], "Zdravotné poistenie zamestnávateľa"),
            ("331", "342", p["tax_advance"], "Preddavok na daň zo závislej činnosti"), ("331", "342", p["tax_withheld"], "Daň vyberaná zrážkou"),
            ("342", "331", p["tax_bonus"], "Daňový bonus"), ("331", "379", p["other_deductions"], "Zrážky zo mzdy"),
            ("527", "472", p["social_fund"], "Tvorba sociálneho fondu")]
    label = f"{p['period'][5:]}/{p['period'][:4]}"
    ents = [{"date": day, "md": md, "d": cr, "amount": a, "text": f"{t} {label}"} for md, cr, a, t in rows if a]
    net = round(p["gross"] + p["sick_pay"] + p["meal_allowance"] + p["tax_bonus"] - p["employee_social"] - p["employee_health"]
                - p["tax_advance"] - p["tax_withheld"] - p["other_deductions"], 2)
    return ents, round(net - p["net"], 2)


def _payroll(company: dict, doc: dict, d: dict, eng: str | None, actor: str) -> dict:
    """Mesačná mzdová rekapitulácia: mzdový doklad (MZ) k poslednému dňu mesiaca ako návrh, vždy na schválenie. Nahradí doklad zo schránky."""
    import calendar
    cid, p = company["id"], d["payroll"]
    y, m = int(p["period"][:4]), int(p["period"][5:])
    day, flags = f"{y}-{m:02d}-{calendar.monthrange(y, m)[1]:02d}", list(d["triage"]["flags"])
    hold = lambda why: _hold(company, doc, {**d, "triage": {"decision": "ask", "reason": why, "flags": flags}}, eng, actor)
    for x in db.q("SELECT number, meta FROM documents WHERE company_id=? AND kind='MZ' AND meta LIKE '%\"payroll\"%'", (cid,)):
        if (json.loads(x["meta"]).get("payroll") or {}).get("period") == p["period"]:
            return hold(f"Mzdy za {m:02d}/{y} už sú v programe ako doklad {x['number']}. Ak má platiť táto rekapitulácia, ten doklad najprv zmaž.")
    lo, year = auth.years_open(company, y)
    if not lo - 1 <= y <= year:
        return hold(f"Mzdová rekapitulácia je za {m:02d}/{y}, firma je otvorená v roku {year}.")
    ents, diff = payroll_entries(p, day)
    if abs(diff) > 0.05:
        flags.append(f"kontrola nevyšla: zložky dávajú na výplatu o {diff:+.2f} inak, než je v rekapitulácii - over prečítané sumy alebo chýbajúcu zložku")
    if not p["employer_social"] and not p["employer_health"]:
        flags.append("v rekapitulácii nie sú odvody zamestnávateľa - doplň riadky 524 / 336")
    file = {k: doc.get(k) for k in ("file_path", "file_name", "file_mime")}
    how = (f"mzdová rekapitulácia {m:02d}/{y}: zamestnanci {p['employees'] or '?'}, hrubé mzdy {p['gross']:.2f}, na výplatu {p['net']:.2f} (účet 331), "
           f"Sociálna poisťovňa {p['employee_social'] + p['employer_social']:.2f}, zdravotné poisťovne {p['employee_health'] + p['employer_health']:.2f}, "
           f"daň {p['tax_advance'] + p['tax_withheld'] - p['tax_bonus']:.2f}")
    try:
        mz = ledger.create_document(cid, {**file, "kind": "MZ", "date_issue": day, "date_tax": day, "text": f"Mzdy {m:02d}/{y}", "total": p["gross"], "source": doc.get("source") or "upload",
                                          "status": "proposed", "ai_note": _note(eng, how, flags), "ai_conf": round((d["confidence"] or 0.5) * (0.6 if abs(diff) > 0.05 else 1), 2),
                                          "meta": {"payroll": {**p, "source": "read", "date": day},
                                                   "read": {"engine": eng, "type": "payroll", "decision": "payroll", "flags": flags, "confidence": d["confidence"]}}}, actor)
        ledger.post_document(cid, mz, ents, "draft", "ai")
    except ValueError as e:
        return hold(f"Mzdová rekapitulácia: {e}")
    db.run("DELETE FROM documents WHERE id=? AND status='inbox'", (doc["id"],))
    db.audit("ai", cid, "read", "document", mz, {"engine": eng, "type": "payroll", "period": p["period"], "check": diff, "replaces": doc["number"]})
    return {"id": mz, "decision": "payroll"}


def _statement(company: dict, doc: dict, d: dict, eng: str | None, actor: str) -> dict:
    """Bankový výpis z PDF: riadky idú do toho istého párovania ako camt.053, vždy ako návrh. Doklad zo schránky nahradí bankový výpis."""
    cid, st = company["id"], d["statement"]
    file = {k: doc.get(k) for k in ("file_path", "file_name", "file_mime")}
    try:
        if doc.get("source") == "mail" and not bank.known(cid, st.get("iban")):         # výpis z pošty: len z účtu, ktorý firma má
            raise ValueError(f"výpis je z účtu {st.get('iban') or '(bez IBAN-u)'}, ktorý firma nemá medzi bankovými účtami (Nastavenia - Banka a pokladnice)")
        r = bank.import_statement(cid, b"", doc.get("file_name"), actor, may_post=False, store=lambda: file, parsed=st)
    except ValueError as e:
        d["triage"] = {"decision": "ask", "reason": f"Bankový výpis: {e}", "flags": d["triage"]["flags"]}
        return _hold(company, doc, d, eng, actor)
    bv = r["doc_id"]
    new = _doc(cid, bv)
    meta = {**(json.loads(new["meta"]) if new.get("meta") else {}),
            "read": {"engine": eng, "type": "bank_statement", "decision": "statement", "flags": d["triage"]["flags"], "confidence": d["confidence"]}}
    _set_meta(bv, meta)
    how = f"výpis prečítaný z PDF: {len(st['entries'])} pohybov" + (", začiatočný stav a pohyby dávajú konečný stav" if st["opening"] is not None and st["closing"] is not None else "")
    db.run("UPDATE documents SET ai_note=?, ai_conf=? WHERE id=?",
           (_note(eng, how, d["triage"]["flags"]) + " | " + (new.get("ai_note") or ""), d["confidence"] or None, bv))
    db.run("DELETE FROM documents WHERE id=? AND status='inbox'", (doc["id"],))
    db.audit("ai", cid, "read", "document", bv, {"engine": eng, "type": "bank_statement", "rows": len(st["entries"]), "replaces": doc["number"]})
    return {"id": bv, "decision": "statement"}


def phase_apply(cid: int, did: int, res: dict | None, actor: str = "ai", store=None) -> dict:
    """Zapíše výsledok čítania. store(data, názov) uloží súbor a vráti jeho polia (pre doklady oddelené z viacstranového PDF)."""
    doc, company = _doc(cid, did), db.one("SELECT * FROM companies WHERE id=?", (cid,))
    if res is None or not doc or doc["status"] != "inbox" or db.one("SELECT 1 AS x FROM entries WHERE doc_id=? LIMIT 1", (did,)):
        return {"documents": [], "skipped": True}
    eng = res.get("engine")
    if not res["documents"]:
        engine.write_log(res.get("log") or [], did)
        if res.get("error"):
            meta = {**(json.loads(doc["meta"]) if doc.get("meta") else {}), "read": {"engine": None, "decision": "error", "reason": res["error"]}}
            _set_meta(did, meta)
            db.run("UPDATE documents SET ai_note=? WHERE id=?", (f"Čítanie zlyhalo: {res['error']}", did))
        return {"documents": [], "error": res.get("error")}
    out, many = [], len(res["documents"]) > 1
    is_pdf = reader.sniff(res["data"], doc.get("file_name") or "") == "pdf"
    for i, d in enumerate(res["documents"]):
        target = doc
        if i:               # ďalší doklad z toho istého súboru: vlastný doklad v schránke, pri PDF len so svojimi stranami
            file = {k: doc.get(k) for k in ("file_path", "file_name", "file_mime")}
            if is_pdf and d["pages"] and store:
                name = f"{os.path.splitext(doc.get('file_name') or 'doklad')[0]}_s{'-'.join(str(p) for p in d['pages'])}.pdf"
                file = store(cid, reader.pdf_split(res["data"], d["pages"]), name)
            nid = ledger.create_document(cid, {**file, "kind": doc["kind"], "text": doc.get("file_name"), "source": doc.get("source") or "upload", "status": "inbox"}, actor)
            target = _doc(cid, nid)
        if many:
            d["triage"]["flags"].append(f"v súbore je viac dokladov ({len(res['documents'])}), toto je {i + 1}." + (f" (strany {', '.join(str(p) for p in d['pages'])})" if d["pages"] else ""))
        if res.get("error"):
            d["triage"]["flags"].append(f"model neodpovedal ({res['error']}), čítal program z textu PDF")
        dec = d["triage"]["decision"]
        out.append((_statement if dec == "statement" else _payroll if dec == "payroll" else _book if dec == "book" else _issue if dec == "issue" else _hold)(company, target, d, eng, actor))
    engine.write_log(res.get("log") or [], out[0]["id"])          # výpis nahradí doklad zo schránky: záznam patrí novému dokladu
    return {"documents": out}


# ------------------------------------------------------------------ predkontácia modelom (druhý krok, len keď si pravidlá nie sú isté)
def propose_read(cid: int, did: int) -> dict | None:
    """Bez zápisu: opýta sa modelu na predkontáciu dokladu, pri ktorom majú pravidlá a história nízku istotu."""
    doc, company = _doc(cid, did), db.one("SELECT * FROM companies WHERE id=?", (cid,))
    if not doc or doc["status"] == "posted" or not engine.allowed(company):
        return None
    log: list = []
    pr = ai.propose(cid, doc, use_model=True, log=log)
    return {"proposal": pr, "log": log}


def propose_apply(cid: int, did: int, res: dict | None) -> None:
    doc, company = _doc(cid, did), db.one("SELECT * FROM companies WHERE id=?", (cid,))
    if not res or not doc or doc["status"] == "posted":
        return
    engine.write_log(res["log"], did)
    pr = res["proposal"]
    if pr.get("engine") in (None, "pravidlá+história"):
        return
    entries = ledger.build_invoice_entries(company, doc, pr["lines"])
    if not entries:
        return
    ledger.post_document(cid, did, entries, "draft", "ai")
    flags = ((json.loads(doc["meta"]) if doc.get("meta") else {}).get("read") or {}).get("flags") or []
    db.run("UPDATE documents SET ai_note=?, ai_conf=? WHERE id=?", (_note(pr["engine"], pr["note"], flags), pr["confidence"], did))
    db.audit("ai", cid, "propose", "document", did, pr)


# ------------------------------------------------------------------ fronta
def enqueue(cid: int, did: int, actor: str) -> bool:
    if _queue is None or _loop is None or STATE.get(did, {}).get("state") in ("queued", "reading"):
        return False
    STATE[did] = {"company_id": cid, "state": "queued", "error": None}
    _loop.call_soon_threadsafe(_queue.put_nowait, (cid, did, actor))       # volá sa aj z vlákien požiadaviek
    return True


def apply_failed(cid: int, did: int, res: dict | None, error) -> None:
    """Zápis výsledku čítania zlyhal a transakcia sa vrátila: doklad ostáva v schránke, ale s poznámkou, prečo, a záznam o odoslaní
    modelu (ai_log) sa zapíše znova - súbor modelu naozaj odišiel. Volá sa po rollbacku, pod zámkom zápisov."""
    doc = _doc(cid, did)
    if not doc:
        return
    engine.write_log((res or {}).get("log") or [], did)
    why = str(getattr(error, "detail", None) or error)[:1000]
    meta = {**(json.loads(doc["meta"]) if doc.get("meta") else {}), "read": {"engine": (res or {}).get("engine"), "decision": "error", "reason": why}}
    _set_meta(did, meta)
    db.run("UPDATE documents SET ai_note=? WHERE id=?", (f"Doklad sa prečítal, ale návrh sa nepodarilo zapísať: {why}. Zaúčtuj ho ručne alebo ho daj prečítať znova.", did))


def propose_failed(cid: int, did: int, res: dict | None, error) -> None:
    """Návrh modelu sa nepodarilo zapísať (doklad si necháva návrh pravidiel): záznam o odoslaní ostane a poznámka dokladu to povie."""
    doc = _doc(cid, did)
    if not doc:
        return
    engine.write_log((res or {}).get("log") or [], did)
    why = str(getattr(error, "detail", None) or error)[:1000]
    db.run("UPDATE documents SET ai_note=? WHERE id=?", (((doc.get("ai_note") or "") + f" | Návrh modelu sa nepodarilo zapísať: {why}")[:9000], did))


def pending(cid: int) -> dict:
    mine = {d: s for d, s in STATE.items() if s["company_id"] == cid}
    return {"pending": sorted(d for d, s in mine.items() if s["state"] in ("queued", "reading")),
            "errors": {d: s["error"] for d, s in mine.items() if s["state"] == "error"}}


async def worker(write_lock: asyncio.Lock, store) -> None:
    """Číta doklady z fronty po jednom. Volanie modelu beží mimo zámku zápisov, zápis výsledku pod ním v jednej transakcii."""
    global _queue, _loop
    _queue, _loop = asyncio.Queue(), asyncio.get_running_loop()
    while True:
        cid, did, actor = await _queue.get()
        STATE[did]["state"], mark = "reading", db.restore_mark()
        try:
            with db.reading(whole=False):      # model môže odpovedať aj minúty: čítanie cez vlastné spojenie, bez nepotvrdených zápisov iných
                res = await asyncio.to_thread(phase_read, cid, did, actor)
            async with write_lock:
                if mark != db.restore_mark():       # kým sa čítalo, údaje sa obnovili zo zálohy: id môže patriť inému dokladu
                    raise ValueError(db.RESTORED)
                try:
                    out = await asyncio.to_thread(phase_apply, cid, did, res, actor, store)
                    db.commit()
                except Exception as e:
                    db.rollback()
                    try:                    # doklad nesmie ostať v schránke bez slova a odoslanie modelu bez záznamu
                        await asyncio.to_thread(apply_failed, cid, did, res, e)
                        db.commit()
                    except Exception:
                        db.rollback()
                    raise
            for o in out.get("documents") or []:
                if o.get("wants_model"):
                    with db.reading(whole=False):
                        pr = await asyncio.to_thread(propose_read, cid, o["id"])
                    async with write_lock:
                        try:
                            await asyncio.to_thread(propose_apply, cid, o["id"], pr)
                            db.commit()
                        except Exception as e:
                            db.rollback()
                            try:
                                await asyncio.to_thread(propose_failed, cid, o["id"], pr, e)
                                db.commit()
                            except Exception:
                                db.rollback()
                            raise
            STATE[did] = {"company_id": cid, "state": "done", "error": None}
        except Exception as e:             # jedna chyba nesmie zastaviť frontu
            STATE[did] = {"company_id": cid, "state": "error", "error": str(e)[:1000]}
        finally:
            _queue.task_done()
