"""Importy sumárnych podkladov, ktoré sa účtujú raz mesačne."""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import re

from . import db, ledger, limits, providers
from .ledger import r2


def parse_ekasa(data: bytes) -> dict:
    """Export 'Report sumárnych obratov' z eKasa zóny FS SR (XLSX, hárok Obraty)."""
    from openpyxl import load_workbook
    if "Obraty" not in limits.sheets(data):             # názov hárka sa zistí bez načítania tabuľky: iný Excel tu nestojí nič
        raise ValueError("Súbor nie je export sumárnych obratov eKasa (chýba hárok Obraty)")
    limits.office(data)
    wb = load_workbook(io.BytesIO(data), data_only=True)
    rows = [r for r in wb["Obraty"].iter_rows(values_only=True) if any(v is not None for v in r)]
    head = next((r for r in rows if r and r[0] == "Obdobie od"), None)
    if not head or rows.index(head) + 1 >= len(rows):
        raise ValueError("V hárku Obraty chýba hlavička alebo riadok s údajmi")
    val = dict(zip(head, rows[rows.index(head) + 1]))
    rates: dict[int, dict] = {}
    for k, v in val.items():
        m = re.match(r"Celková suma (základov dane|dane) \((\d+) %\)", str(k))
        if m:
            rates.setdefault(int(m.group(2)), {"base": 0.0, "vat": 0.0})["base" if "základ" in m.group(1) else "vat"] = r2(v)
    dic = None
    if "Filtrovacie kritériá" in wb.sheetnames:
        for r in wb["Filtrovacie kritériá"].iter_rows(values_only=True):
            if r and r[0] == "Vystavil":
                dic = str(r[1]).strip()
    return {"date_from": val["Obdobie od"].date().isoformat(), "date_to": val["Obdobie do"].date().isoformat(),
            "count": int(val.get("Počet dokladov") or 0), "total": r2(val.get("Celková suma obratov")),
            "rates": {k: v for k, v in sorted(rates.items()) if v["base"] or v["vat"]}, "dic": dic}


def parse_ekasa_detail(data: bytes) -> dict:
    """Export 'Report evidovaných dokladov' jednej pokladnice (XLSX, hárky Doklady a Filtrovacie kritériá).
    Export neobsahuje spôsob úhrady - hotovosť a kartu z neho rozlíšiť nejde."""
    from openpyxl import load_workbook
    if "Doklady" not in limits.sheets(data):
        raise ValueError("Súbor nie je export evidovaných dokladov eKasa")
    limits.office(data)
    wb = load_workbook(io.BytesIO(data), data_only=True)
    if "Filtrovacie kritériá" not in wb.sheetnames:
        raise ValueError("Súbor nie je export evidovaných dokladov eKasa")
    crit = {r[0]: r[1] for r in wb["Filtrovacie kritériá"].iter_rows(values_only=True) if r and r[0]}
    rows = [r for r in wb["Doklady"].iter_rows(values_only=True) if any(v is not None for v in r)]
    hi = next((i for i, r in enumerate(rows) if "Typ dokladu" in r), None)
    if hi is None or "Kód pokladnice" not in crit:
        raise ValueError("V exporte chýba hlavička dokladov alebo kód pokladnice")
    ix = {n: i for i, n in enumerate(rows[hi])}
    out = {"register": str(crit["Kód pokladnice"]), "dic": str(crit.get("Vystavil") or "") or None,
           "date_from": crit["Dátum od"].date().isoformat(), "date_to": crit["Dátum do"].date().isoformat(),
           "count": 0, "sales": {}, "sales_total": 0.0, "rounding": 0.0, "invoices": [], "deposits": 0.0,
           "withdrawals": 0.0, "ignored": {}}
    for r in rows[hi + 1:]:
        typ, amount = r[ix["Typ dokladu"]], r2(r[ix["Suma dokladu"]])
        if typ in ("Pokladničný doklad", "Paragón"):
            out["count"] += 1
            out["sales_total"] += amount
            out["rounding"] += r2(r[ix["Suma zaokrúhlenia"]])
            for k, i in ix.items():
                m = re.match(r"Celková suma (základov dane|dane) \((\d+) %\)", str(k))
                if m and r[i]:
                    d = out["sales"].setdefault(m.group(2), {"base": 0.0, "vat": 0.0})
                    d["base" if "základ" in m.group(1) else "vat"] += r[i]
        elif typ == "Úhrada faktúry":
            out["rounding"] += r2(r[ix["Suma zaokrúhlenia"]])
            out["invoices"].append({"number": str(r[ix["Číslo faktúry"]] or "").strip(), "amount": amount,
                                    "date": r[ix["Dátum vystavenia dokladu"]].date().isoformat()})
        elif typ == "Vklad":
            out["deposits"] += amount
        elif typ == "Výber":
            out["withdrawals"] += amount
        else:
            out["ignored"][typ] = r2(out["ignored"].get(typ, 0) + amount)
    for k in ("sales_total", "rounding", "deposits", "withdrawals"):
        out[k] = r2(out[k])
    out["sales"] = {k: {"base": r2(v["base"]), "vat": r2(v["vat"])} for k, v in sorted(out["sales"].items(), key=lambda x: int(x[0]))}
    return out


def _cash(account: str, register: str) -> str:
    """Analytika pokladnice podľa kódu: ORP ...0002 -> 211.002, virtuálna pokladnica (999...) -> 211.901."""
    if not register:
        return account
    return f"{account}.{'9' if register.startswith('999') else '0'}{register[-2:]}"


def _sales_rows(company: dict, sales: dict, cash: str, revenue: str, label: str, codes: dict, notes: list) -> list[dict]:
    out = []
    for rate, v in sales.items():
        rate = int(rate)
        code = codes.get(float(rate)) if company.get("vat_payer") and rate else None
        if rate and company.get("vat_payer") and not code:
            notes.append(f"sadzba {rate} % nemá kód DPH - riadok je bez kódu")
        if not company.get("vat_payer"):
            out.append({"md": cash, "d": revenue, "amount": r2(v["base"] + v["vat"]), "text": f"{label} - {rate} %"})
            continue
        if v["base"]:
            out.append({"md": cash, "d": revenue, "amount": v["base"], "text": f"{label} - základ {rate} %",
                        "vat_code": code, "vat_part": "Z" if code else None})
        if v["vat"]:
            out.append({"md": cash, "d": "343", "amount": v["vat"], "text": f"{label} - DPH {rate} %",
                        "vat_code": code, "vat_part": "D" if code else None})
    return out


def rebuild_ekasa(company: dict, doc_id: int, actor: str = "user") -> None:
    """Riadky dokladu eKasa sa vždy vyrobia nanovo z uložených podkladov (meta) - po doplnení ďalšej pokladnice alebo platieb kartou."""
    doc = db.one("SELECT * FROM documents WHERE id=? AND company_id=?", (doc_id, company["id"]))
    if not doc or doc["kind"] != "EK":
        raise ValueError("Doklad nie je doklad tržieb eKasa")
    if doc["status"] == "posted":
        raise ValueError("Doklad je zaúčtovaný - najprv ho vráť do návrhu")
    meta = json.loads(doc["meta"])
    cash0, revenue = meta.get("cash_account", "211"), meta.get("revenue_account", "602")
    codes = {c["rate"]: c["code"] for c in db.q("SELECT code, rate FROM vat_codes WHERE side='out' AND kv='A1'")}
    period = doc["date_tax"][:7]
    label0 = f"Tržby eKasa {period[5:]}/{period[:4]}"
    notes, entries, total, count = [], [], 0.0, 0
    card = meta.get("card") or {}
    dics = set()
    if meta["kind"] == "summary":
        ek = meta["summary"]
        dics.add(ek.get("dic"))
        entries += _sales_rows(company, ek["rates"], cash0, revenue, label0, codes, notes)
        diff = r2(ek["total"] - sum(v["base"] + v["vat"] for v in ek["rates"].values()))
        if abs(diff) >= 0.005:
            entries.append({**({"md": cash0, "d": ledger.UNCLEAR_IN} if diff > 0 else {"md": ledger.UNCLEAR_OUT, "d": cash0}), "amount": abs(diff),
                            "text": f"{label0} - obrat mimo základov dane (úhrady faktúr, zaokrúhlenie - presne to ukáže export evidovaných dokladov)"})
            notes.append(f"obrat {ek['total']:.2f} je o {diff:.2f} vyšší ako základy a daň spolu - riadok na {ledger.UNCLEAR_IN if diff > 0 else ledger.UNCLEAR_OUT} treba vyjasniť")
        total, count = ek["total"], ek["count"]
    else:
        open_r = [o for o in ledger.open_items(company["id"]) if o["side"] == "R"]
        for reg, ek in sorted(meta["registers"].items()):
            dics.add(ek.get("dic"))
            if not (ek["count"] or ek["invoices"] or ek["deposits"] or ek["withdrawals"]):
                continue
            cash, tag = _cash(cash0, reg), f"{label0} [{reg[-4:]}]"
            entries += _sales_rows(company, ek["sales"], cash, revenue, tag, codes, notes)
            if ek["rounding"] > 0:
                entries.append({"md": cash, "d": "648", "amount": ek["rounding"], "text": f"{tag} - zaokrúhlenie hotovostných platieb"})
            elif ek["rounding"] < 0:
                entries.append({"md": "548", "d": cash, "amount": -ek["rounding"], "text": f"{tag} - zaokrúhlenie hotovostných platieb"})
            for inv in ek["invoices"]:
                ref = ledger.digits(inv["number"])
                hit = next((o for o in open_r if o["ref"] == ref), None)
                entries.append({"md": cash, "d": "311", "amount": inv["amount"], "ref": ref, "date": inv["date"],
                                "partner_id": hit["partner_id"] if hit else None,
                                "text": f"Úhrada faktúry {inv['number']} cez pokladnicu [{reg[-4:]}]"})
                if not hit:
                    notes.append(f"faktúra {inv['number']} nie je medzi otvorenými pohľadávkami")
            if ek["deposits"]:
                entries.append({"md": cash, "d": "261", "amount": ek["deposits"], "text": f"{tag} - vklady do pokladnice"})
            if ek["withdrawals"]:
                entries.append({"md": "261", "d": cash, "amount": ek["withdrawals"], "text": f"{tag} - výbery z pokladnice"})
            for typ, amt in ek["ignored"].items():
                notes.append(f"pokladnica {reg[-4:]}: typ dokladu '{typ}' ({amt:.2f}) sa neúčtuje")
            total += ek["sales_total"] + sum(i["amount"] for i in ek["invoices"])
            count += ek["count"] + len(ek["invoices"])
    for reg, amt in sorted(card.items()):
        if amt:
            entries.append({"md": meta.get("card_account") or providers.terminal_account(company["id"]), "d": "261" if meta.get("card_from") == "261" else _cash(cash0, reg), "amount": r2(amt),
                            "text": f"{label0}{' [' + reg[-4:] + ']' if reg else ''} - platby kartou, do pripísania na účet (§ 49 ods. 5 postupov účtovania)"})
    if not any(card.values()):
        notes.append(f"platby kartou: export eKasa neobsahuje spôsob úhrady - doplň sumu podľa výpisu z terminálu ({meta.get('card_account') or providers.terminal_account(company['id'])}/211)")
    dics.discard(None)
    if company.get("dic") and any(d != str(company["dic"]).strip() for d in dics):
        notes.insert(0, f"POZOR: export je pre DIČ {', '.join(sorted(dics))}, firma má {company['dic']}")
    db.update("documents", doc_id, {"total": r2(total), "text": f"{label0} ({count} dokladov)", "ai_note": "; ".join(notes)})
    end = doc["date_tax"]
    ledger.post_document(company["id"], doc_id, [{"date": end, **e} for e in entries], "draft", actor)


def _ekasa_doc(company: dict, period_end: str, file_name: str | None, actor: str) -> dict | None:
    return db.one("SELECT * FROM documents WHERE company_id=? AND kind='EK' AND ext_number=?",
                  (company["id"], f"eKasa {period_end[:7]}"))


def import_ekasa(company: dict, data: bytes, revenue_account: str = "602", cash_account: str = "211",
                 file_name: str | None = None, actor: str = "user") -> dict:
    """Mesačné tržby zo sumárneho exportu ako návrh dokladu. Do KV idú oddielom D1 vrátane sumy obratov."""
    ek = parse_ekasa(data)
    cid = company["id"]
    if _ekasa_doc(company, ek["date_to"], file_name, actor):
        raise ValueError(f"Tržby eKasa za {ek['date_to'][:7]} sú už naimportované")
    did = ledger.create_document(cid, {"kind": "EK", "ext_number": f"eKasa {ek['date_to'][:7]}", "date_issue": ek["date_to"],
                                       "date_tax": ek["date_to"], "source": "import", "file_name": file_name, "status": "proposed",
                                       "meta": {"kind": "summary", "summary": ek, "revenue_account": revenue_account,
                                                "cash_account": cash_account, "card": {}}}, actor)
    db.run("UPDATE documents SET vs=NULL WHERE id=?", (did,))
    rebuild_ekasa(company, did, actor)
    return {"doc_id": did, "ekasa": ek}


def import_ekasa_detail(company: dict, data: bytes, revenue_account: str = "602", cash_account: str = "211",
                        file_name: str | None = None, actor: str = "user") -> dict:
    """Detailný export jednej pokladnice. Viac pokladníc za ten istý mesiac sa skladá do jedného dokladu;
    návrh zo sumárneho exportu za ten istý mesiac sa detailom nahradí."""
    ek = parse_ekasa_detail(data)
    cid = company["id"]
    doc = _ekasa_doc(company, ek["date_to"], file_name, actor)
    if doc and doc["status"] == "posted":
        raise ValueError(f"Tržby eKasa za {ek['date_to'][:7]} sú už zaúčtované - najprv vráť doklad do návrhu")
    if doc:
        meta = json.loads(doc["meta"])
        if meta.get("kind") != "detail":
            meta = {"kind": "detail", "registers": {}, "card": {}, "revenue_account": meta.get("revenue_account", revenue_account),
                    "cash_account": meta.get("cash_account", cash_account)}
        did = doc["id"]
    else:
        meta = {"kind": "detail", "registers": {}, "card": {}, "revenue_account": revenue_account, "cash_account": cash_account}
        did = ledger.create_document(cid, {"kind": "EK", "ext_number": f"eKasa {ek['date_to'][:7]}", "date_issue": ek["date_to"],
                                           "date_tax": ek["date_to"], "source": "import", "file_name": file_name,
                                           "status": "proposed", "meta": meta}, actor)
        db.run("UPDATE documents SET vs=NULL WHERE id=?", (did,))
    meta["registers"][ek["register"]] = ek
    db.update("documents", did, {"meta": json.dumps(meta, ensure_ascii=False)})
    rebuild_ekasa(company, did, actor)
    return {"doc_id": did, "ekasa": ek}


def set_ekasa_card(company: dict, doc_id: int, card: dict, actor: str = "user") -> None:
    """Platby kartou za mesiac podľa pokladníc (kód pokladnice -> suma; prázdny kód = bez rozlíšenia)."""
    doc = db.one("SELECT meta FROM documents WHERE id=? AND company_id=? AND kind='EK'", (doc_id, company["id"]))
    if not doc:
        raise ValueError("Doklad eKasa neexistuje")
    meta = json.loads(doc["meta"])
    meta["card_from"] = "261" if card.get("_from") == "261" else "cash"   # 261: výbery z pokladnice už platby kartou obsahujú
    if card.get("_account"):
        if card["_account"] not in providers.BY_ACCOUNT:
            raise ValueError("Účet terminálu musí byť z tabuľky poskytovateľov (315.101 až 315.199)")
        meta["card_account"] = card["_account"]
    meta["card"] = {str(k): r2(v) for k, v in card.items() if k not in ("_from", "_account") and r2(v)}
    db.update("documents", doc_id, {"meta": json.dumps(meta, ensure_ascii=False)})
    rebuild_ekasa(company, doc_id, actor)


# ---------------------------------------------------------------- import denníka z CSV (prevzatie účtovníctva z iného softvéru)
JOURNAL_COLUMNS = ("poradie", "datum", "doklad", "popis", "suma", "md", "dal", "pripocitatelna", "odpocitatelna", "paragraf",
                   "druh", "cislo", "partner", "ico", "vs", "splatnost", "kod_dph", "zd", "mena", "suma_mena")
_KINDS = ("ID", "PS", "FP", "FV", "BV", "PD", "MZ")


def _csv_date(s: str) -> str:
    s = (s or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return dt.date.fromisoformat(s).isoformat()
    m = re.fullmatch(r"(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})", s)
    if not m:
        raise ValueError(f"neplatný dátum '{s}' (DD.MM.RRRR)")
    return dt.date(int(m[3]), int(m[2]), int(m[1])).isoformat()


def import_journal(company: dict, raw: bytes, actor: str = "user", dry: bool = False, force: bool = False,
                   closing: bool = False, file_name: str | None = None) -> dict:
    """Denník z CSV (oddeľovač ;). Povinné stĺpce: datum, suma, md, dal; doklad spája riadky do jedného dokladu.
    Voliteľné: druh (PS, ID, FP, FV, BV, PD, MZ), cislo (pôvodné číslo dokladu), partner, ico, vs, splatnost, kod_dph, zd (Z/D),
    mena, suma_mena, pripocitatelna, odpocitatelna, paragraf. Partner, VS a splatnosť na riadkoch 311/321/314/324 dajú saldokonto,
    s ktorým sa od prvého dňa párujú úhrady. Doklad s riadkom na 701 je doklad počiatočných stavov; riadky na 702 a 710
    (uzávierka v pôvodnom softvéri) sa vynechajú, ak closing nie je zapnuté. dry=True nič nezapíše a vráti len správu.
    Chyba v ktoromkoľvek riadku = nezapíše sa nič; chyby sa vrátia s číslom riadka súboru."""
    import hashlib
    cid = company["id"]
    sha = hashlib.sha256(raw).hexdigest()
    before = db.one("SELECT ts, actor, rows FROM import_log WHERE company_id=? AND sha=? ORDER BY id DESC LIMIT 1", (cid, sha))
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1250")
    reader = csv.DictReader(io.StringIO(text), delimiter=";")
    cols = [(c or "").strip().lower() for c in (reader.fieldnames or [])]
    missing = [c for c in ("datum", "suma", "md", "dal") if c not in cols]
    if missing:
        raise ValueError(f"V súbore chýbajú stĺpce: {', '.join(missing)} (oddeľovač je bodkočiarka, prvý riadok sú názvy stĺpcov)")
    errors, groups, skipped = [], {}, 0
    for n, rec in enumerate(reader, start=2):
        r = {(k or "").strip().lower(): (v or "").strip() for k, v in rec.items() if k}
        if not any(r.values()):
            continue
        try:
            row = {"line": n, "date": _csv_date(r["datum"]), "md": ledger.import_account(r["md"]), "d": ledger.import_account(r["dal"]), "amount": ledger.to_num(r["suma"]), "text": r.get("popis") or None,
                   "pp": ledger.to_num(r.get("pripocitatelna")), "op": ledger.to_num(r.get("odpocitatelna")), "dppo_note": r.get("paragraf") or None,
                   "kind": (r.get("druh") or "").upper(), "number": r.get("cislo") or None, "partner": r.get("partner") or None, "ico": r.get("ico") or None,
                   "vs": ledger.digits(r.get("vs")), "due": _csv_date(r["splatnost"]) if r.get("splatnost") else None,
                   "vat_code": r.get("kod_dph") or None, "vat_part": (r.get("zd") or "").upper() or None,
                   "currency": (r.get("mena") or "").upper() or None, "fc_amount": ledger.to_num(r.get("suma_mena")) or None}
            if not row["md"] or not row["d"]:
                raise ValueError("chýba účet MD alebo D")
            if not row["amount"]:
                raise ValueError("suma je nulová alebo chýba")
            if row["kind"] and row["kind"] not in _KINDS:
                raise ValueError(f"neznámy druh dokladu '{row['kind']}' ({', '.join(_KINDS)})")
            if row["vat_part"] and row["vat_part"] not in ("Z", "D", "N"):
                raise ValueError("stĺpec zd môže byť Z (základ), D (daň) alebo N (neodpočítaná daň)")
            if row["vat_code"]:
                row["vat_code"] = ledger.check_vat_code(row["vat_code"])
                row["vat_part"] = row["vat_part"] or ("D" if "343" in (row["md"][:3], row["d"][:3]) else "Z")
            for acct in (row["md"], row["d"]):
                if not db.one("SELECT 1 AS x FROM accounts WHERE company_id=? AND number=?", (cid, acct[:3])):
                    raise ValueError(f"účet {acct} nie je v účtovej osnove")
        except (ValueError, KeyError) as ex:
            errors.append(f"riadok {n}: {str(ex).replace('Neplatné číslo', 'neplatné číslo')}")
            continue
        if not closing and (row["md"][:3] in ("702", "710") or row["d"][:3] in ("702", "710")):
            skipped += 1
            continue
        groups.setdefault(r.get("doklad") or f"ID {row['date']}", []).append(row)
    report = {"file": file_name, "rows": sum(len(g) for g in groups.values()), "documents": len(groups), "skipped_closing": skipped,
              "errors": errors[:50], "error_count": len(errors), "dry": dry,
              "already": {"ts": before["ts"], "actor": before["actor"], "rows": before["rows"]} if before else None}
    if errors:
        if dry:
            return report
        raise ValueError("Import sa nevykonal, súbor má chyby - " + "; ".join(errors[:8]) + (f" a ďalších {len(errors) - 8}" if len(errors) > 8 else ""))
    if before and not force and not dry:
        raise ValueError(f"Tento súbor už bol naimportovaný {'.'.join(reversed(before['ts'][:10].split('-')))} ({before['actor']}, riadkov {before['rows']}) - druhýkrát by zdvojil účtovníctvo")
    totals, kinds, partners_new, saldo = {}, {}, set(), {"items": 0, "no_partner": 0, "no_vs": 0, "no_due": 0}
    balance701 = 0.0
    for key, rows in groups.items():
        first = rows[0]
        kind = first["kind"] or ("PS" if any("701" in (x["md"][:3], x["d"][:3]) for x in rows) or key.upper().startswith("PS") else "ID")
        kinds[kind] = kinds.get(kind, 0) + 1
        pid = {}
        for x in rows:
            who = (x["partner"], x["ico"])
            if any(who) and who not in pid:
                known = ledger.find_partner(cid, {"name": x["partner"], "ico": x["ico"]})
                if not known:
                    partners_new.add(x["partner"] or x["ico"])
                pid[who] = known or ledger.get_or_create_partner(cid, {"name": x["partner"], "ico": x["ico"]})
            x["partner_id"] = pid.get(who)
        doc_id = ledger.create_document(cid, {"kind": kind, "ext_number": first["number"] or key, "vs": first["vs"], "partner_id": first["partner_id"],
                                              "date_issue": first["date"], "date_tax": first["date"], "date_due": first["due"],
                                              "text": (first["text"] or "")[:80], "source": "import", "status": "posted"}, actor)
        for x in rows:
            ledger.add_entry(cid, {"doc_id": doc_id, "date": x["date"], "text": x["text"], "md": x["md"], "d": x["d"], "amount": x["amount"],
                                   "pp": x["pp"], "op": x["op"], "dppo_note": x["dppo_note"], "partner_id": x["partner_id"], "ref": x["vs"],
                                   "vat_code": x["vat_code"], "vat_part": x["vat_part"],
                                   "currency": x["currency"], "fc_amount": x["fc_amount"] if x["currency"] else None,
                                   "_no_settle": True}, actor)       # kurzové rozdiely úhrad sú už v importovanom denníku
            for side, sign in (("md", 1), ("d", -1)):
                t = totals.setdefault(x[side], {"md": 0.0, "d": 0.0})
                t["md" if sign == 1 else "d"] = r2(t["md" if sign == 1 else "d"] + x["amount"])
                if x[side][:3] == "701":
                    balance701 = r2(balance701 + sign * x["amount"])
                if x[side][:3] in ledger.SALDO_ACCOUNTS:
                    saldo["items"] += 1
                    saldo["no_partner"] += not x["partner_id"]
                    saldo["no_vs"] += not x["vs"]
                    saldo["no_due"] += not first["due"]
    warnings = []
    if abs(balance701) >= 0.005:
        warnings.append(f"Účet 701 po importe nesedí o {balance701:.2f} (MD mínus D) - počiatočné stavy nie sú úplné a súvaha nebude sedieť")
    if saldo["no_partner"] or saldo["no_vs"]:
        warnings.append(f"Riadky na účtoch saldokonta bez partnera: {saldo['no_partner']}, bez VS: {saldo['no_vs']} z {saldo['items']} - úhrady sa s nimi nebudú párovať")
    if saldo["no_due"]:
        warnings.append(f"Riadky na účtoch saldokonta bez splatnosti dokladu: {saldo['no_due']} - nebudú v prehľade po splatnosti")
    if skipped:
        warnings.append(f"Vynechané riadky uzávierky na účtoch 702 a 710: {skipped}")
    if before:
        warnings.append(f"Ten istý súbor už bol naimportovaný {'.'.join(reversed(before['ts'][:10].split('-')))} ({before['actor']}) - druhý import by zdvojil účtovníctvo")
    report.update({"kinds": kinds, "new_partners": sorted(partners_new)[:30], "new_partner_count": len(partners_new), "saldo": saldo,
                   "balance_701": balance701, "warnings": warnings,
                   "totals": [{"account": a, **v} for a, v in sorted(totals.items())], "entries": report["rows"]})
    if dry:
        db.rollback()
    else:
        db.insert("import_log", {"company_id": cid, "sha": sha, "file_name": file_name, "rows": report["rows"], "documents": report["documents"], "actor": actor})
        db.audit(actor, cid, "import", "journal", None, {"file": file_name, "rows": report["rows"], "documents": report["documents"]})
    return report
