"""Zmluvy s kalendárom: úvery, finančný a operatívny lízing, časové rozlíšenie.

Princíp: celý splátkový kalendár (aj budúce úroky a poplatky) je uložený ako podkniha
MIMO denníka. Do denníka sa dostane len to, čo do daného obdobia patrí - predpis splátky
ku dňu splatnosti, na konci roka alikvotný úrok. Budúce položky sú viditeľné ako
záväzky podľa zostatkovej splatnosti (poznámky), cash-flow a výhľad nákladov.
"""
from __future__ import annotations

import calendar
import datetime as dt
import json

from . import db, ledger
from .ledger import r2

KINDS = {"loan": "Úver / pôžička", "fin_lease": "Finančný lízing", "op_lease": "Operatívny lízing",
         "accrual": "Časové rozlíšenie nákladov"}
DEFAULT_LIAB = {"loan": "461", "fin_lease": "474"}


def add_months(d: dt.date, n: int) -> dt.date:
    y, m = divmod(d.month - 1 + n, 12)
    y, m = d.year + y, m + 1
    return dt.date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def generate_items(kind: str, p: dict) -> list[dict]:
    n = int(p.get("n") or 0)
    first = dt.date.fromisoformat(p["first_due"])
    vat_rate = float(p.get("vat_rate") or 0)
    items = []
    if kind in ("loan", "fin_lease"):
        bal = r2(float(p["principal"]) - float(p.get("down_payment") or 0))
        residual = float(p.get("residual") or 0)
        i = float(p.get("annual_rate") or 0) / 1200
        if p.get("payment"):
            pay = float(p["payment"])
        elif i:
            pay = (bal - residual / (1 + i) ** n) * i / (1 - (1 + i) ** -n)
        else:
            pay = (bal - residual) / n
        pay = r2(pay)
        for k in range(n):
            interest = r2(bal * i)
            principal = r2(pay - interest)
            if k == n - 1:
                principal = r2(bal - residual)
            bal = r2(bal - principal)
            fee = float(p.get("fee_monthly") or 0)
            vat = r2((principal + interest + fee) * vat_rate / 100) if kind == "fin_lease" and p.get("vat_on_installments") else 0
            items.append({"seq": k + 1, "due_date": add_months(first, k).isoformat(), "principal": principal,
                          "interest": interest, "fee": fee, "vat": vat,
                          "total": r2(principal + interest + fee + vat), "balance_after": bal})
    elif kind == "op_lease":
        m = float(p["monthly"])
        for k in range(n):
            vat = r2(m * vat_rate / 100)
            items.append({"seq": k + 1, "due_date": add_months(first, k).isoformat(), "principal": 0, "interest": 0,
                          "fee": r2(m), "vat": vat, "total": r2(m + vat), "balance_after": r2(m * (n - k - 1))})
    elif kind == "accrual":
        total, done = float(p["total"]), 0.0
        for k in range(n):
            part = r2(total / n) if k < n - 1 else r2(total - done)
            done = r2(done + part)
            items.append({"seq": k + 1, "due_date": add_months(first, k).isoformat(), "principal": 0, "interest": 0,
                          "fee": part, "vat": 0, "total": part, "balance_after": r2(total - done)})
    return items


def create(company_id: int, data: dict, actor: str = "user") -> int:
    p = data.get("params") or {}
    if data.get("kind") not in KINDS:
        raise ValueError("Neznámy druh zmluvy")
    if not str(data.get("name") or "").strip():
        raise ValueError("Zmluva potrebuje názov")
    items = data.get("items") or generate_items(data["kind"], p)
    # zmluva bez kalendára alebo s nulovou istinou by sa uložila a jej úvodné zaúčtovanie by zlyhalo až potom
    if not items:
        raise ValueError("Zmluva nemá žiadnu splátku - skontroluj počet splátok a deň prvej splátky")
    if data["kind"] in ("loan", "fin_lease") and ledger.r2(sum(float(it.get("principal") or 0) for it in items)) <= 0:
        raise ValueError("Istina zmluvy je nulová - skontroluj sumu (číslo bez znaku meny)")
    if not any(abs(float(it.get(k) or 0)) >= 0.005 for it in items for k in ("principal", "interest", "fee", "total")):
        raise ValueError("Splátky zmluvy sú nulové - skontroluj sumu")
    sid = db.insert("schedules", {"company_id": company_id, "kind": data["kind"], "name": data["name"],
                                  "partner_id": data.get("partner_id"), "contract_no": data.get("contract_no"),
                                  "vs": data.get("vs"), "start_date": data.get("start_date") or p.get("first_due"),
                                  "center_id": data.get("center_id"), "params": json.dumps(p, ensure_ascii=False)})
    for n, it in enumerate(items, 1):
        row = {k: r2(it.get(k)) for k in ("principal", "interest", "fee", "vat", "total", "balance_after")}
        if not row["total"]:
            row["total"] = r2(row["principal"] + row["interest"] + row["fee"] + row["vat"])
        db.insert("schedule_items", {"schedule_id": sid, "seq": it.get("seq", n), "due_date": it["due_date"], **row})
    db.audit(actor, company_id, "create", "schedule", sid, {"name": data["name"], "items": len(items)})
    return sid


def _initial_docs(company_id: int, s: dict) -> list[dict]:
    return db.q("SELECT id, number, status FROM documents WHERE company_id=? AND source='schedule' AND text LIKE ? AND date_issue=?",
                (company_id, f"%úvodné zaúčtovanie: {s['name']}", s["start_date"]))


def remove(company_id: int, sid: int, actor: str = "user") -> None:
    """Zmaže zmluvu, z ktorej v účtovníctve nič zaúčtované nie je (omyl, duplicita). Návrh úvodného zaúčtovania ide s ňou."""
    s = get(company_id, sid)
    docs = db.q("SELECT DISTINCT d.number FROM schedule_items i JOIN documents d ON d.id=i.doc_id WHERE i.schedule_id=?", (sid,))
    init = _initial_docs(company_id, s)
    posted = [d["number"] for d in docs] + [d["number"] for d in init if d["status"] == "posted"]
    if posted:
        raise ValueError("Zmluva má doklady v účtovníctve (" + ", ".join(posted[:6]) + ") - najprv ich vráť do návrhu a zmaž, alebo zmluvu ukonči k dňu")
    for d in init:
        db.run("DELETE FROM entries WHERE doc_id=?", (d["id"],))
        db.run("DELETE FROM documents WHERE id=?", (d["id"],))
    db.run("DELETE FROM schedule_items WHERE schedule_id=?", (sid,))
    db.run("DELETE FROM schedules WHERE id=?", (sid,))
    db.audit(actor, company_id, "delete", "schedule", sid, {"name": s["name"]})


def end(company_id: int, sid: int, date: str, actor: str = "user") -> dict:
    """Ukončenie zmluvy k dňu (predčasné splatenie, odstúpenie, chybný kalendár nahradený novou zmluvou): nezaúčtované splátky
    po tomto dni sa z kalendára odstránia a zmluva prestane vstupovať do predpisov a prehľadov. Zostatok záväzku sa doúčtuje ručne."""
    s = get(company_id, sid)
    date = ledger.iso_day(date, "Deň ukončenia")
    gone = db.q("SELECT id FROM schedule_items WHERE schedule_id=? AND due_date>? AND (doc_id IS NULL OR doc_id<0)", (sid, date))
    db.run("DELETE FROM schedule_items WHERE schedule_id=? AND due_date>? AND (doc_id IS NULL OR doc_id<0)", (sid, date))
    db.run("UPDATE schedules SET status='ended' WHERE id=?", (sid,))
    db.audit(actor, company_id, "end", "schedule", sid, {"name": s["name"], "date": date, "removed_items": len(gone)})
    return {"ended": date, "removed_items": len(gone)}


def get(company_id: int, sid: int) -> dict:
    s = db.one("SELECT s.*, p.name AS partner FROM schedules s LEFT JOIN partners p ON p.id=s.partner_id "
               "WHERE s.id=? AND s.company_id=?", (sid, company_id))
    if not s:
        raise ValueError("Zmluva neexistuje")
    s["params"] = json.loads(s["params"] or "{}")
    s["items"] = db.q("SELECT * FROM schedule_items WHERE schedule_id=? ORDER BY seq", (sid,))
    return s


def _doc(company_id, s, date, text, actor, status):
    return ledger.create_document(company_id, {"kind": "ID", "date_issue": date, "date_tax": date,
                                               "partner_id": s["partner_id"], "text": text, "vs": s.get("vs"),
                                               "ext_number": s.get("contract_no"), "source": "schedule",
                                               "status": "proposed" if status == "draft" else "posted"}, actor)


def initial_proposal(company_id: int, sid: int, actor: str = "user") -> int | None:
    """Návrh úvodného zaúčtovania zmluvy - vždy ako návrh, schvaľuje účtovník."""
    s = get(company_id, sid)
    p, kind, date = s["params"], s["kind"], s["start_date"]
    c = {"partner_id": s["partner_id"], "center_id": s["center_id"], "ref": s.get("vs") or s.get("contract_no")}
    liab = p.get("liability_account") or DEFAULT_LIAB.get(kind)
    vat_rate = float(p.get("vat_rate") or 0)
    e = []
    if kind == "loan":
        e.append({**c, "md": p.get("bank_account", "221"), "d": liab, "amount": p["principal"], "text": f"Čerpanie - {s['name']}"})
        if p.get("fee_upfront"):
            e.append({**c, "md": "568", "d": p.get("bank_account", "221"), "amount": p["fee_upfront"],
                      "text": f"Spracovateľský poplatok - {s['name']} (pri dlhšom úvere zvážiť časové rozlíšenie cez 381)"})
    elif kind == "fin_lease":
        e.append({**c, "md": "042", "d": liab, "amount": p["principal"], "text": f"Predmet lízingu v istine - {s['name']}"})
        e.append({**c, "md": p.get("asset_account", "022"), "d": "042", "amount": p["principal"], "text": f"Zaradenie do užívania - {s['name']}"})
        if p.get("down_payment"):
            e.append({**c, "md": liab, "d": "321", "amount": p["down_payment"], "text": "Akontácia",
                      "vat_code": "N23" if vat_rate else None, "vat_part": "Z" if vat_rate else None})
            if vat_rate:
                e.append({**c, "md": "343", "d": "321", "amount": r2(p["down_payment"] * vat_rate / 100),
                          "text": "DPH k akontácii", "vat_code": "N23", "vat_part": "D"})
    elif kind == "op_lease" and p.get("down_payment"):
        e.append({**c, "md": "381", "d": "321", "amount": p["down_payment"], "text": f"Mimoriadna splátka - {s['name']} (časovo rozlíšiť)",
                  "vat_code": p.get("vat_code", "N23") if vat_rate else None, "vat_part": "Z" if vat_rate else None})
        if vat_rate:
            e.append({**c, "md": "343", "d": "321", "amount": r2(p["down_payment"] * vat_rate / 100),
                      "text": "DPH k mimoriadnej splátke", "vat_code": p.get("vat_code", "N23"), "vat_part": "D"})
    if not e:
        return None
    doc_id = _doc(company_id, s, date, f"{KINDS[kind]} - úvodné zaúčtovanie: {s['name']}", actor, "draft")
    ledger.post_document(company_id, doc_id, e, "draft", actor)
    return doc_id


def post_due(company_id: int, sid: int, upto: str, actor: str = "user", status: str = "posted", not_before: str | None = None) -> list[int]:
    """Predpis splátok splatných do dátumu. Úhrada príde z banky a spáruje sa podľa VS. not_before: staršie splátky sa preskočia (mesačný beh)."""
    s = get(company_id, sid)
    p, kind = s["params"], s["kind"]
    liab = p.get("liability_account") or DEFAULT_LIAB.get(kind)
    ref = s.get("vs") or s.get("contract_no")
    n = len(s["items"]) or 1
    docs = []
    for it in s["items"]:
        if it["doc_id"] or it["due_date"] > upto or not_before and it["due_date"] < not_before:
            continue
        c = {"partner_id": s["partner_id"], "center_id": s["center_id"], "ref": ref, "date": it["due_date"]}
        tag = f"{s['name']} - splátka {it['seq']}/{n}"
        e = []
        if kind == "loan":
            if it["interest"]:
                e.append({**c, "md": p.get("interest_account", "562"), "d": liab, "amount": it["interest"], "text": f"Úrok - {tag}"})
            if it["fee"]:
                e.append({**c, "md": "568", "d": liab, "amount": it["fee"], "text": f"Poplatok - {tag}"})
        elif kind == "fin_lease":
            if it["interest"]:
                e.append({**c, "md": "562", "d": liab, "amount": it["interest"], "text": f"Finančný náklad - {tag}"})
            if it["fee"]:
                e.append({**c, "md": "568", "d": liab, "amount": it["fee"], "text": f"Poplatok - {tag}"})
            base = r2(it["principal"] + it["interest"] + it["fee"])
            vc = "N23" if it["vat"] else None
            e.append({**c, "md": liab, "d": "321", "amount": base, "text": f"Splatná splátka - {tag}",
                      "vat_code": vc, "vat_part": "Z" if vc else None})
            if it["vat"]:
                e.append({**c, "md": "343", "d": "321", "amount": it["vat"], "text": f"DPH - {tag}", "vat_code": vc, "vat_part": "D"})
        elif kind == "op_lease":
            from . import vehicles
            vc = p.get("vat_code", "N23") if it["vat"] else None
            acct = p.get("cost_account", "518")
            veh = vehicles.get(company_id, p["vehicle_id"]) if p.get("vehicle_id") else None       # nájom vozidla: režim DPH a dane z príjmov z vozidla
            sp = vehicles.split(veh, it["fee"], it["vat"], acct) if veh else None
            vid = veh["id"] if veh else None
            e.append({**c, "md": acct, "d": "321", "amount": it["fee"], "text": f"Nájomné - {tag}",
                      "vat_code": vc, "vat_part": "Z" if vc else None, "vehicle_id": vid,
                      "pp": sp["pp_base"] if sp else r2(it["fee"] * float(p.get("nondeductible_pct") or 0) / 100),
                      "dppo_row": sp["row"] if sp and sp["pp_base"] else None, "dppo_note": p.get("dppo_note")})
            deduct = sp["deduct"] if sp else it["vat"]
            if deduct:
                e.append({**c, "md": "343", "d": "321", "amount": deduct, "text": f"DPH - {tag}", "vat_code": vc, "vat_part": "D", "vehicle_id": vid})
            if sp and sp["nd"]:
                e.append({**c, "md": acct, "d": "321", "amount": sp["nd"], "text": f"Neodpočítaná DPH - {tag}", "vat_code": vc, "vat_part": "N",
                          "pp": sp["pp_nd"], "dppo_row": sp["row"] if sp["pp_nd"] else None, "vehicle_id": vid})
            if p.get("down_payment"):
                part = r2(p["down_payment"] / n)
                if it["seq"] == max(x["seq"] for x in s["items"]):       # posledná splátka dorovná zaokrúhlenie, na 381 neostane nič
                    part = r2(p["down_payment"] - part * (n - 1))
                e.append({**c, "md": acct, "d": "381", "amount": part, "text": f"Rozpustenie mimoriadnej splátky - {tag}", "vehicle_id": vid,
                          "pp": vehicles.split(veh, part, 0, acct)["pp_base"] if veh else 0,
                          "dppo_row": sp["row"] if sp and sp["pp_base"] else None})
        elif kind == "accrual":
            e.append({**c, "md": p.get("cost_account", "518"), "d": p.get("accrual_account", "381"), "amount": it["fee"],
                      "text": f"Časové rozlíšenie - {tag}"})
        if not e:
            db.run("UPDATE schedule_items SET doc_id=-1 WHERE id=?", (it["id"],))
            continue
        doc_id = _doc(company_id, s, it["due_date"], tag, actor, status)
        ledger.post_document(company_id, doc_id, e, status, actor)
        db.run("UPDATE schedule_items SET doc_id=? WHERE id=?", (doc_id, it["id"]))
        docs.append(doc_id)
    return docs


def post_all_due(company_id: int, upto: str, actor: str = "user") -> int:
    return sum(len(post_due(company_id, s["id"], upto, actor))
               for s in db.q("SELECT id FROM schedules WHERE company_id=? AND status='active'", (company_id,)))


def year_end_accrual(company_id: int, sid: int, year: int, actor: str = "user") -> int | None:
    """Alikvotný úrok od poslednej splátky do 31. 12. (562/383) so stornom k 1. 1. - ako návrh."""
    s = get(company_id, sid)
    if s["kind"] not in ("loan", "fin_lease"):
        return None
    end = dt.date(year, 12, 31)
    nxt = next((i for i in s["items"] if i["due_date"] > end.isoformat()), None)
    prev = [i for i in s["items"] if i["due_date"] <= end.isoformat()]
    if not nxt or not nxt["interest"]:
        return None
    d0 = dt.date.fromisoformat(prev[-1]["due_date"]) if prev else dt.date.fromisoformat(s["start_date"])
    d1 = dt.date.fromisoformat(nxt["due_date"])
    part = r2(nxt["interest"] * (end - d0).days / max((d1 - d0).days, 1))
    if not part:
        return None
    c = {"partner_id": s["partner_id"], "center_id": s["center_id"], "ref": s.get("vs") or s.get("contract_no")}
    title = f"Alikvotný úrok k 31. 12. {year} - {s['name']}"
    have = db.one("SELECT number FROM documents WHERE company_id=? AND source='schedule' AND date_tax=? AND text=?", (company_id, end.isoformat(), title))
    if have:
        raise ValueError(f"Alikvotný úrok k 31. 12. {year} pre túto zmluvu už je v doklade {have['number']}")
    doc_id = _doc(company_id, s, end.isoformat(), title, actor, "draft")
    ledger.post_document(company_id, doc_id, [
        {**c, "date": end.isoformat(), "md": "562", "d": "383", "amount": part,
         "text": f"Úrok za {(end - d0).days} dní z {(d1 - d0).days} - {s['name']}"},
        {**c, "date": f"{year + 1}-01-01", "md": "383", "d": "562", "amount": part,
         "text": f"Zúčtovanie výdavkov budúcich období - {s['name']}"}], "draft", actor)
    return doc_id


def commitments(company_id: int, as_of: str) -> dict:
    """Záväzky podľa zostatkovej doby splatnosti + budúce finančné náklady, ktoré v účtovníctve ešte nie sú."""
    d = dt.date.fromisoformat(as_of)
    y1, y5 = add_months(d, 12).isoformat(), add_months(d, 60).isoformat()
    rows, tot = [], {"do_1r": 0.0, "od_1_do_5r": 0.0, "nad_5r": 0.0, "buduce_uroky": 0.0, "buduce_najomne": 0.0, "cash_12m": 0.0}
    for s in db.q("SELECT s.*, p.name AS partner FROM schedules s LEFT JOIN partners p ON p.id=s.partner_id "
                  "WHERE s.company_id=? AND s.status='active'", (company_id,)):
        r = {"id": s["id"], "name": s["name"], "kind": s["kind"], "kind_name": KINDS[s["kind"]], "partner": s["partner"],
             "do_1r": 0.0, "od_1_do_5r": 0.0, "nad_5r": 0.0, "buduce_uroky": 0.0, "buduce_najomne": 0.0,
             "cash_12m": 0.0, "next_due": None, "remaining": 0}
        for it in db.q("SELECT * FROM schedule_items WHERE schedule_id=? AND due_date>? ORDER BY seq", (s["id"], as_of)):
            r["remaining"] += 1
            r["next_due"] = r["next_due"] or it["due_date"]
            bucket = "do_1r" if it["due_date"] <= y1 else "od_1_do_5r" if it["due_date"] <= y5 else "nad_5r"
            r[bucket] = r2(r[bucket] + it["principal"])
            r["buduce_uroky"] = r2(r["buduce_uroky"] + it["interest"])
            if s["kind"] == "op_lease":
                r["buduce_najomne"] = r2(r["buduce_najomne"] + it["fee"])
            if it["due_date"] <= y1 and s["kind"] != "accrual":
                r["cash_12m"] = r2(r["cash_12m"] + it["total"])
        rows.append(r)
        for k in tot:
            tot[k] = r2(tot[k] + r[k])
    return {"as_of": as_of, "rows": rows, "total": tot}


def future_costs(company_id: int, after: str, upto: str) -> float:
    """Náklady zo zmlúv, ktoré ešte len prídu (úrok, poplatky, nájomné, rozpúšťanie) - pre výhľad VH."""
    total = 0.0
    for s in db.q("SELECT * FROM schedules WHERE company_id=? AND status='active'", (company_id,)):
        p = json.loads(s["params"] or "{}")
        items = db.q("SELECT * FROM schedule_items WHERE schedule_id=?", (s["id"],))
        n = len(items) or 1
        for it in items:
            if not (after < it["due_date"] <= upto) or (it["doc_id"] or 0) > 0:
                continue
            total += it["interest"] + it["fee"]
            if s["kind"] == "op_lease" and p.get("down_payment"):
                total += p["down_payment"] / n
    return r2(total)


def match_payment(company_id: int, vs: str | None, amount: float, date: str) -> dict | None:
    """Nájde splátku úveru podľa VS a sumy (lízingy sa párujú cez saldokonto 321)."""
    if not vs:
        return None
    for s in db.q("SELECT * FROM schedules WHERE company_id=? AND status='active' AND kind='loan' AND (vs=? OR contract_no=?)",
                  (company_id, vs, vs)):
        it = db.one("SELECT * FROM schedule_items WHERE schedule_id=? AND paid_entry_id IS NULL AND abs(total-?)<0.011 "
                    "ORDER BY abs(julianday(due_date)-julianday(?)) LIMIT 1", (s["id"], abs(amount), date))
        if it:
            p = json.loads(s["params"] or "{}")
            return {"schedule": s, "item": it, "liability_account": p.get("liability_account") or "461"}
    return None
