"""Pohľad klienta: prehľad v číslach bez účtov a strán MD/D, úhrady (záväzky, pohľadávky, dane) a príkaz SEPA.

Čísla sa dajú vidieť dvoma spôsobmi: so všetkým, čo je v denníku vrátane návrhov, ktoré účtovník ešte neschválil
(predvolené, s upozornením), alebo len zo schválených dokladov. Doklad v schránke bez návrhu v číslach nie je nikdy."""
from __future__ import annotations

import datetime as dt
import json

from . import auth, db, exports, invoicing, ledger, statements, vat

r2 = lambda x: round(x + 1e-9, 2)
OWED, OWING = ("311", "315"), ("321", "325")          # zostatok pri platobnej bráne (315.101 až 315.199) nie je dlžník: položky s gateway sa vynechávajú


def _open(cid: int, all_rows: bool) -> tuple[list[dict], list[dict]]:
    items = ledger.open_items(cid, all_rows=all_rows)
    rec = [i for i in items if ledger.synth(i["account"]) in OWED and i["balance"] > 0 and not i.get("gateway")]
    pay = [i for i in items if ledger.synth(i["account"]) in OWING and i["balance"] < 0]          # 378 a 379 (aj nevyjasnené platby) klient medzi úhradami nevidí
    return rec, pay


def _line(i: dict) -> dict:
    return {"partner": i["partner"], "ref": i["ref"] if not str(i["ref"] or "").startswith("#") else i["doc_number"], "amount": r2(abs(i["balance"])),
            "date_due": i["date_due"], "overdue_days": i["overdue_days"] if (i["overdue_days"] or 0) > 0 else 0}


def _waiting(cid: int) -> dict:
    kinds = ",".join("'%s'" % k for k in auth.CLIENT_KINDS)
    n = {r["status"]: r["n"] for r in db.q(f"SELECT status, count(*) AS n FROM documents WHERE company_id=? AND status IN ('inbox','proposed') AND kind IN ({kinds}) GROUP BY status", (cid,))}
    return {"inbox": n.get("inbox", 0), "proposed": n.get("proposed", 0)}


def vat_closed(company: dict, limit: int = 3) -> list[dict]:
    """Posledné uzavreté obdobia DPH: výsledok z priznania pri uzavretí; s daňou na úhradu aj termín. Až tieto sumy smie klient platiť."""
    if not company.get("vat_payer"):
        return []
    out, lock = [], company.get("vat_locked_until") or ""
    for f in db.q("SELECT period, max(id) AS id FROM vat_filings WHERE company_id=? GROUP BY period ORDER BY period DESC", (company["id"],)):
        if vat.period_bounds(f["period"])[1] > lock:        # znova otvorené obdobie
            continue
        res = db.one("SELECT result FROM vat_filings WHERE id=?", (f["id"],))["result"] or 0
        out.append({"period": f["period"], "label": vat.period_label(f["period"]), "result": r2(res), "due": vat.due_date(f["period"]), "payable": res > 0})
        if len(out) >= limit:
            break
    return out


# ------------------------------------------------------------------ priebežný výsledok pre klienta: uvoľnenie a doplnky účtovníka
# Výhľad do konca roka a odhad dane vidí klient (obrazovka aj PDF) až vtedy, keď ich účtovník pri firme a roku uvoľní:
# z rozpracovaného účtovníctva by veta o výhľade zavádzala. Doplnky sú to, čo v účtovníctve ešte nie je (očakávaný výnos alebo
# náklad); idú do výhľadu a správa ich ukazuje vlastným riadkom.
REPORT_KINDS = {"revenue": "výnos", "cost": "náklad"}


def report_state(cid: int, year: int) -> dict:
    r = db.one("SELECT released, items, note, updated_at, updated_by FROM client_reports WHERE company_id=? AND year=?", (cid, year)) or {}
    try:
        items = json.loads(r.get("items") or "[]")
    except ValueError:
        items = []
    return {"year": year, "released": bool(r.get("released")), "items": items, "note": r.get("note") or "", "updated_at": r.get("updated_at"), "updated_by": r.get("updated_by")}


def report_save(cid: int, year: int, data: dict, by: str) -> dict:
    """Uloží uvoľnenie, doplnky a poznámku; čo v data nie je, ostáva. Doplnok = {kind: revenue | cost, amount, text}."""
    cur = report_state(cid, year)
    if "items" in data:
        items = []
        for it in data.get("items") or []:
            kind, text = str(it.get("kind") or ""), str(it.get("text") or "").strip()
            try:
                amount = r2(float(it.get("amount")))
            except (TypeError, ValueError):
                raise ValueError("Suma doplnku musí byť číslo")
            if kind not in REPORT_KINDS:
                raise ValueError("Doplnok je buď výnos, alebo náklad")
            if not amount or abs(amount) > 1e9:
                raise ValueError("Suma doplnku musí byť iná než nula")
            if not text:
                raise ValueError("Doplnok potrebuje text - klient ho uvidí v správe")
            items.append({"kind": kind, "amount": amount, "text": text[:120]})
        if len(items) > 20:
            raise ValueError("Doplnkov môže byť najviac 20")
        cur["items"] = items
    if "note" in data:
        cur["note"] = str(data.get("note") or "").strip()[:1500]
    if "released" in data:
        cur["released"] = bool(data.get("released"))
    db.run("""INSERT INTO client_reports (company_id, year, released, items, note, updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?, ?)
              ON CONFLICT(company_id, year) DO UPDATE SET released=excluded.released, items=excluded.items, note=excluded.note,
              updated_at=excluded.updated_at, updated_by=excluded.updated_by""",
           (cid, year, int(cur["released"]), json.dumps(cur["items"], ensure_ascii=False), cur["note"], dt.datetime.now().isoformat(timespec="seconds"), by))
    return report_state(cid, year)


def outlook(cid: int, year: int, as_of: str, state: dict | None = None) -> dict:
    """statements.interim s doplnkami účtovníka uloženými pri firme a roku."""
    st = state or report_state(cid, year)
    add = lambda kind: sum(i["amount"] for i in st["items"] if i["kind"] == kind)
    return statements.interim(cid, year, as_of, add("revenue"), add("cost"))


def summary(company: dict, posted_only: bool = False) -> dict:
    cid, year = company["id"], company["year"]
    today = dt.date.today().isoformat()
    as_of = today if today[:4] == str(year) else f"{year}-12-31"       # iný než bežný rok (auth.client_year): stav ku koncu tohto roka
    bal = ledger.balances(cid, as_of, synthetic=True, all_rows=not posted_only)
    ks = lambda *pre: sum(v["ks"] for a, v in bal.items() if a.startswith(pre))
    rec, pay = _open(cid, not posted_only)
    side = lambda xs: {"total": r2(sum(abs(i["balance"]) for i in xs)), "count": len(xs),
                       "overdue": r2(sum(abs(i["balance"]) for i in xs if (i["overdue_days"] or 0) > 0)),
                       "top": [_line(i) for i in sorted(xs, key=lambda i: (-(i["overdue_days"] or 0), -abs(i["balance"])))[:5]]}
    revenue, costs = r2(-ks("6")), r2(ks("5") - ks("59"))
    st = report_state(cid, year)
    out = {"year": year, "as_of": as_of, "posted_only": posted_only, "waiting": _waiting(cid), "released": st["released"],
           "bank": r2(ks("221")), "cash": r2(ks("211")), "receivables": side(rec), "payables": side(pay),
           "revenue": revenue, "costs": costs, "result": r2(revenue - costs), "vat": None, "tax": None,
           "last_year": _last_year(company, posted_only), "empty": not revenue and not costs}
    if company.get("vat_payer"):
        p = vat.next_period(company, today)
        ret = vat.dph_return(cid, p)        # priznanie sa počíta vždy len zo schválených dokladov
        out["vat"] = {"open": {"period": p, "label": vat.period_label(p), "result": ret["result"], "due": ret["due"], "ended": vat.period_bounds(p)[1] < today},
                      "closed": vat_closed(company, 1)}
    try:        # odhad dane z príjmov: zo schválených dokladov, s lineárnym výhľadom do konca roka; klient ho vidí až po uvoľnení účtovníkom
        it = outlook(cid, year, as_of, st) if st["released"] else {}
        if str(it.get("last_posted"))[:4] == str(year) and not out["empty"]:       # rok ešte nič nemá: odhad by bol z ničoho
            out["tax"] = {"estimate": it.get("odhad_dane"), "last_posted": it.get("last_posted"), "projected_result": it.get("proj_vh")}
    except Exception:
        pass
    return out


# Kam idú náklady: skupiny účtov triedy 5 tak, ako ich klient pozná z prehľadu výsledku (bez dane z príjmov, skupina 59)
COST_GROUPS = [("material", "Materiál, energie a tovar", ("50",)), ("sluzby", "Služby", ("51",)), ("osobne", "Mzdy a odvody", ("52",)),
               ("dane", "Dane a poplatky", ("53",)), ("odpisy", "Odpisy majetku", ("55",)), ("financne", "Úroky a finančné náklady", ("56", "57")),
               ("ine", "Ostatné náklady", ("54", "58"))]


def _months(cid: int, year: int, all_rows: bool) -> list[dict]:
    """Výnosy a náklady po mesiacoch roka (bez uzávierkových zápisov a dane z príjmov)."""
    rows = "(" + ledger._ROWS_ALL.format(e="") + ")" if all_rows else "status='posted'"
    q = db.q(f"""SELECT substr(date, 6, 2) AS m,
                        sum(CASE WHEN d LIKE '6%' THEN amount ELSE 0 END) - sum(CASE WHEN md LIKE '6%' THEN amount ELSE 0 END) AS revenue,
                        sum(CASE WHEN md LIKE '5%' AND md NOT LIKE '59%' THEN amount ELSE 0 END) - sum(CASE WHEN d LIKE '5%' AND d NOT LIKE '59%' THEN amount ELSE 0 END) AS costs
                 FROM entries WHERE company_id=? AND date BETWEEN ? AND ? AND {rows}
                       AND coalesce(doc_id, 0) NOT IN (SELECT id FROM documents WHERE company_id=? AND kind='UZ') GROUP BY m""",
             (cid, f"{year}-01-01", f"{year}-12-31", cid))
    by = {int(r["m"]): r for r in q}
    return [{"m": m, "revenue": r2((by.get(m) or {}).get("revenue") or 0), "costs": r2((by.get(m) or {}).get("costs") or 0)} for m in range(1, 13)]


def _cost_groups(bal: dict) -> dict[str, float]:
    return {key: r2(sum(v["ks"] for a, v in bal.items() if a[:2] in pre)) for key, _, pre in COST_GROUPS}


def charts(company: dict, posted_only: bool = False, office: bool = False) -> dict:
    """Podklad pre grafy prehľadu klienta: výnosy a náklady po mesiacoch, náklady podľa skupín, výhľad do konca roka a to isté za predošlý
    rok - ten len vtedy, keď je v programe (má vlastné výnosy alebo náklady, nie iba počiatočné stavy). Čísla sú z tých istých riadkov ako
    prehľad (summary): bez posted_only aj z návrhov, ktoré účtovník ešte neschválil; výhľad a odhad dane vždy len zo schválených, s doplnkami
    účtovníka, a len keď ich účtovník pre klienta uvoľnil (office=True ich dá vždy: náhľad správy a PDF v kancelárii)."""
    cid, year = company["id"], company["year"]
    today = dt.date.today().isoformat()
    as_of = today if today[:4] == str(year) else f"{year}-12-31"
    months = _months(cid, year, not posted_only)
    bal = ledger.balances(cid, as_of, synthetic=True, all_rows=not posted_only)
    now = _cost_groups(bal)
    revenue, costs = r2(sum(x["revenue"] for x in months)), r2(sum(x["costs"] for x in months))
    out = {"year": year, "as_of": as_of, "months": months, "revenue": revenue, "costs": costs, "result": r2(revenue - costs), "prev": None, "outlook": None,
           "last_month": max([x["m"] for x in months if x["revenue"] or x["costs"]] or [0])}
    pm = _months(cid, year - 1, not posted_only)
    prev = None
    if any(x["revenue"] or x["costs"] for x in pm):
        pb = _cost_groups(ledger.balances(cid, f"{year - 1}-12-31", synthetic=True, all_rows=not posted_only))
        pr, pc = r2(sum(x["revenue"] for x in pm)), r2(sum(x["costs"] for x in pm))
        prev = pb
        out["prev"] = {"year": year - 1, "months": pm, "revenue": pr, "costs": pc, "result": r2(pr - pc)}
    out["cost_groups"] = [{"key": key, "label": label, "amount": now[key], "prev": prev[key] if prev else None} for key, label, _ in COST_GROUPS
                          if abs(now[key]) >= 0.005 or (prev and abs(prev[key]) >= 0.005)]
    st = report_state(cid, year)
    out["released"] = st["released"]
    try:
        it = outlook(cid, year, as_of, st) if st["released"] or office else {}
        if str(it.get("last_posted"))[:4] == str(year) and (revenue or costs):
            if as_of[5:] != "12-31":          # skončený rok výhľad nemá, odhad dane áno
                out["outlook"] = {"revenue": it.get("proj_vynosy"), "costs": it.get("proj_naklady"), "result": it.get("proj_vh"), "tax": it.get("odhad_dane"),
                                  "last_posted": it.get("last_posted"), "added": st["items"]}
            if office:
                out["interim"] = it
    except Exception:
        pass
    return out


def payments(company: dict) -> dict:
    """Čo treba zaplatiť a čo má firma dostať - so všetkým, čo je v denníku vrátane návrhov (úhrada z výpisu, ktorý účtovník
    ešte neschválil, už záväzok znižuje, aby sa neplatilo dvakrát). approved=False: faktúru účtovník ešte neschválil, suma
    a účet sú z dokladu. K záväzkom patria aj prijaté faktúry v schránke, ktoré ešte nemajú ani návrh. Kľúč ide späť do príkazu SEPA."""
    cid = company["id"]
    rec, pay = _open(cid, True)
    ident = lambda i: (i["account"], i["partner_id"], i["ref"], i["doc_number"])
    posted = {ident(i) for i in ledger.open_items(cid, only_open=False)}
    ledger.mark_ibans(cid, pay)
    out_pay = [{**_line(i), "key": f"o|{i['account']}|{i['partner_id'] or ''}|{i['ref'] or ''}", "approved": ident(i) in posted, "iban": i["pay_iban"], "partner_id": i["partner_id"],
                "name": i["partner"], "vs": ledger.digits(i["ref"]), "doc": i["doc_number"]} for i in pay]
    known = ledger.partner_ibans(cid)
    today = dt.date.today()
    for d in db.q("""SELECT d.*, p.name AS partner FROM documents d LEFT JOIN partners p ON p.id=d.partner_id
                     WHERE d.company_id=? AND d.kind='FP' AND d.status IN ('inbox','proposed') AND d.total>0 AND coalesce(d.currency,'EUR')='EUR'
                     AND NOT EXISTS (SELECT 1 FROM entries e WHERE e.doc_id=d.id AND (e.d LIKE '321%' OR e.d LIKE '325%'))
                     ORDER BY d.date_due""", (cid,)):
        meta = json.loads(d["meta"] or "{}")
        mine = known.get(d["partner_id"], [])
        iban = ledger.norm_iban(meta.get("iban")) or (mine[0] if mine else None)
        over = (today - dt.date.fromisoformat(d["date_due"])).days if d["date_due"] else 0
        out_pay.append({"key": f"d|{d['id']}", "approved": False, "partner": d["partner"] or d["text"], "name": d["partner"] or d["text"], "ref": d["vs"] or d["ext_number"],
                        "vs": ledger.digits(d["vs"] or d["ext_number"]), "amount": r2(d["total"]), "date_due": d["date_due"], "overdue_days": max(over, 0),
                        "iban": iban, "partner_id": d["partner_id"], "doc": d["number"]})
    out_rec = [{**_line(i), "approved": ident(i) in posted} for i in rec]
    # účet príjemcu: overený (zoznam účtov oznámených Finančnej správe, alebo ho potvrdil účtovník) alebo len prevzatý z faktúry; iban_fs=False = platiteľ DPH tento účet neoznámil
    from . import fsiban
    for x, s in zip(out_pay, ledger.iban_states(cid, [(x["partner_id"], x["iban"]) for x in out_pay])):
        x["iban_checked"] = s["state"] in ("listed", "confirmed")
        if s["fs"] == fsiban.NOT_LISTED:
            x["iban_fs"] = False
    order = lambda xs: sorted(xs, key=lambda x: (x["date_due"] or "9999", x["partner"] or ""))
    return {"payables": order(out_pay), "receivables": order(out_rec), "vat": vat_closed(company)}


def sepa(company: dict, payer: dict, keys: list[str], date: str | None, actor: str, new_ok: bool = False) -> tuple[str, list[str]]:
    """Príkaz SEPA na vybrané záväzky. Sumy, príjemcov a účty berie zo svojho zoznamu, nie z požiadavky.
    Neoverený účet (len z faktúry) ide do príkazu, až keď to používateľ potvrdil (new_ok); zapíše sa to do histórie."""
    by_key = {p["key"]: p for p in payments(company)["payables"]}
    pay = [{"name": p["name"], "iban": p["iban"], "amount": p["amount"], "vs": p["vs"], "text": f"{company['name']} - úhrada {p['ref'] or p['doc']}"}
           for p in (by_key.get(k) for k in keys) if p]
    if not pay:
        raise ValueError("Nie je vybraná žiadna položka na úhradu")
    unchecked = [{"partner": p["name"], "iban": p["iban"]} for p in (by_key.get(k) for k in keys) if p and p.get("iban") and not p["iban_checked"]]
    if unchecked and not new_ok:
        raise ValueError(NEW_ACCOUNT + ", ".join(f"{x['partner']} {x['iban']}" for x in unchecked))
    xml, skipped = exports.sepa(payer, pay, date or dt.date.today().isoformat(), "zavazky")
    from . import fsiban
    off_list = [{"partner": p["name"], "iban": p["iban"]} for p in (by_key.get(k) for k in keys) if p and p.get("iban_fs") is False]
    db.audit(actor, company["id"], "export", "sepa", None, {"count": len(pay) - len(skipped), "skipped": skipped, "client": True, "new_accounts": unchecked,
                                                           "fs_iban": {"list_date": fsiban.state().get("list_date"), "not_listed": off_list} if company.get("vat_payer") else None,
                                                           "unapproved": sum(1 for k in keys if k.startswith("d|") and k in by_key)})
    return xml, skipped


NEW_ACCOUNT = "Účet je len z faktúry a nikto ho neoveril - over ho u dodávateľa (telefonicky, nie podľa kontaktu z faktúry) a úhradu potvrď: "


def still_open(cid: int, year: int) -> list[int]:
    """Faktúry vystavené pred rokom year, ktoré klient ešte potrebuje vidieť: neuhradené podľa saldokonta (s návrhmi) a zálohové faktúry neuhradené
    alebo bez vyúčtovania. Ostatné staršie doklady ukáže zoznam na požiadanie."""
    items = [i for i in ledger.open_items(cid, all_rows=True) if ledger.synth(i["account"]) in OWED + OWING and not i.get("gateway")]
    refs, ids = {(i["partner_id"], i["ref"]) for i in items if i["ref"]}, {i["doc_id"] for i in items}
    out = []
    for d in db.q("SELECT id, kind, vs, partner_id, total FROM documents WHERE company_id=? AND kind IN ('FV','FP','ZV','ZP') AND status='posted' AND date_issue<?", (cid, f"{year}-01-01")):
        if d["kind"] == "ZV":
            keep = not any(l["type"] == "final" for l in invoicing.linked(cid, d["id"]))
        elif d["kind"] == "ZP":
            keep = (d["total"] or 0) - invoicing.received_paid(cid, d["vs"], d["partner_id"]) > 0.005
        else:
            keep = d["id"] in ids or (d["partner_id"], d["vs"]) in refs
        if keep:
            out.append(d["id"])
    return out


def _last_year(company: dict, posted_only: bool) -> dict | None:
    """Predošlý rok, kým nie je uzavretý: klient má od 1. januára prehľad nového roka a výsledok ani odhad dane minulého roka sa mu nemá stratiť."""
    cid, y = company["id"], company["year"] - 1
    if db.one("SELECT 1 AS x FROM documents WHERE company_id=? AND kind='UZ' AND date_tax=?", (cid, f"{y}-12-31")):
        return None
    bal = ledger.balances(cid, f"{y}-12-31", synthetic=True, all_rows=not posted_only)
    revenue, costs = r2(-sum(v["ks"] for a, v in bal.items() if a[:1] == "6")), r2(sum(v["ks"] for a, v in bal.items() if a[:1] == "5" and a[:2] != "59"))
    if not revenue and not costs:
        return None
    st = report_state(cid, y)
    try:
        tax = outlook(cid, y, f"{y}-12-31", st).get("odhad_dane") if st["released"] else None
    except Exception:
        tax = None
    return {"year": y, "revenue": revenue, "costs": costs, "result": r2(revenue - costs), "tax": tax}


def invoice_states(company: dict, docs: list[dict]) -> None:
    """Doplní k vystaveným faktúram v zozname klienta stav úhrady: pay_state (paid, partial, overdue, open), balance = koľko
    ešte treba uhradiť, pri zálohovej faktúre aj paid (prijaté platby) a settled_by (číslo vyúčtovacej faktúry).
    Faktúra sa berie podľa saldokonta vrátane návrhov, takže úhrada z ešte neschváleného výpisu ju už uhrádza."""
    cid, today = company["id"], dt.date.today().isoformat()
    owed: dict[tuple, float] = {}
    for i in ledger.open_items(cid, all_rows=True):
        if ledger.synth(i["account"]) == "311":
            owed[(i["partner_id"], i["ref"])] = r2(owed.get((i["partner_id"], i["ref"]), 0) + i["balance"])
    for d in docs:
        if d["kind"] not in invoicing.TITLES or invoicing.is_draft_number(d["kind"], d["number"]):
            continue
        meta = d["meta"] if isinstance(d["meta"], dict) else json.loads(d["meta"] or "{}")
        inv = meta.get("invoice") or {}
        if d["kind"] == "ZV":
            d["paid"] = invoicing.advance_paid(cid, d["vs"], d["partner_id"])
            d["settled_by"] = next((l["ext_number"] for l in invoicing.linked(cid, d["id"]) if l["type"] == "final"), None)
            due, left = d["total"] or 0, r2((d["total"] or 0) - d["paid"])
            if d["settled_by"]:
                continue
        else:
            due = inv["to_pay"] if inv.get("to_pay") is not None else (d["total"] or 0)
            if inv.get("type") in ("advance", "credit") or due <= 0:
                continue
            left = owed.get((d["partner_id"], d["vs"]), 0.0)
        d["balance"] = max(left, 0.0)
        d["pay_state"] = "paid" if left < 0.005 else "overdue" if d["date_due"] and d["date_due"] < today else "partial" if left < due - 0.005 else "open"


def report_data(company: dict) -> dict:
    """Podklad správy „Priebežný výsledok“ (PDF, app/client_report.py): len zo schválených dokladov, s výhľadom a odhadom dane vrátane doplnkov
    účtovníka, bez ohľadu na uvoľnenie - o tom, kto správu dostane, rozhoduje volajúci."""
    c = charts(company, posted_only=True, office=True)
    if not c.get("interim"):
        raise ValueError(f"V roku {company['year']} nie sú zaúčtované žiadne výnosy ani náklady - priebežný výsledok nie je z čoho pripraviť")
    c["state"] = report_state(company["id"], company["year"])
    return c
