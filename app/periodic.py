"""Review F: saldokonto k dátumu s pásmami splatnosti a inventúrny súpis (G15), rozpustenie časového rozlíšenia a rezerv na začiatku
roka (G17), porovnanie dvoch období (G20).

Inventúrny súpis a inventarizačný zápis: § 30 ods. 2 a 3 zákona č. 431/2002 Z. z. (znenie účinné od 1. 6. 2026,
https://static.slov-lex.sk/static/SK/ZZ/2002/431/20260601.html#paragraf-30). Súpis pohľadávok a záväzkov sa robí dokladovou inventúrou:
zoznam otvorených položiek k dňu, súčet, porovnanie so zostatkom účtu v hlavnej knihe, miesto na mená a podpisy.
"""
from __future__ import annotations

import datetime as dt

from . import db, ledger
from .ledger import r2

BANDS = [("not_due", "v lehote splatnosti", None, 0), ("d30", "1 až 30 dní", 1, 30), ("d90", "31 až 90 dní", 31, 90), ("d180", "91 až 180 dní", 91, 180),
         ("d360", "181 až 360 dní", 181, 360), ("over", "nad 360 dní", 361, None)]
ACCRUALS = ("381", "382", "383", "384", "385", "323")        # časové rozlíšenie a krátkodobé rezervy


def band(days: int | None) -> str:
    if days is None or days <= 0:
        return "not_due"
    return next(k for k, _, lo, hi in BANDS if lo is not None and days >= lo and (hi is None or days <= hi))


def ageing(cid: int, date_to: str, side: str = "R") -> dict:
    """Otvorené položky k dňu po partneroch a pásmach omeškania. Položka bez splatnosti sa počíta do pásma v lehote."""
    rows = [x for x in ledger.open_items(cid, date_to) if x["side"] == side and not x.get("unclear")]       # nevyjasnená platba nie je dlžník ani veriteľ
    sign = 1 if side == "R" else -1
    per: dict = {}
    for x in rows:
        p = per.setdefault(x["partner_id"], {"partner_id": x["partner_id"], "partner": x["partner"] or "(bez partnera)", "total": 0.0, **{k: 0.0 for k, *_ in BANDS}})
        b = band(x.get("overdue_days"))
        amt = r2(sign * x["balance"])
        p[b], p["total"] = r2(p[b] + amt), r2(p["total"] + amt)
    out = sorted(per.values(), key=lambda p: -p["total"])
    return {"date_to": date_to, "side": side, "bands": [{"key": k, "label": lab} for k, lab, *_ in BANDS], "rows": out,
            "total": {"total": r2(sum(p["total"] for p in out)), **{k: r2(sum(p[k] for p in out)) for k, *_ in BANDS}}}


def inventory(cid: int, date_to: str, account: str) -> dict:
    """Podklad inventúrneho súpisu jedného saldokontného účtu: položky, súčet, zostatok účtu v hlavnej knihe a rozdiel."""
    acct = ledger.synth(account)
    if acct not in ledger.SALDO_ACCOUNTS:
        raise ValueError("Inventúrny súpis sa robí pre saldokontné účty: " + ", ".join(sorted(ledger.SALDO_ACCOUNTS)))
    items = [x for x in ledger.open_items(cid, date_to) if ledger.synth(x["account"]) == acct]
    listed = r2(sum(x["balance"] for x in items))
    # zostatok účtu zo všetkých zaúčtovaných riadkov do dňa, bez technických zápisov uzávierky (tie sa cez roky navzájom rušia)
    b = db.one("""SELECT COALESCE(SUM(CASE WHEN e.md LIKE ? THEN e.amount ELSE 0 END), 0) - COALESCE(SUM(CASE WHEN e.d LIKE ? THEN e.amount ELSE 0 END), 0) AS ks
                    FROM entries e LEFT JOIN documents d ON d.id=e.doc_id
                    WHERE e.company_id=? AND e.status='posted' AND e.date<=? AND COALESCE(d.source, '') <> 'uzavierka'""", (acct + "%", acct + "%", cid, date_to))
    book = r2(b["ks"])
    name = (db.one("SELECT name FROM accounts WHERE company_id=? AND number=?", (cid, acct)) or {}).get("name") or ""
    return {"account": acct, "name": name, "date_to": date_to, "items": items, "listed": listed, "book": book, "difference": r2(book - listed)}


def inventory_pdf(company: dict, date_to: str, account: str) -> bytes:
    from .reports_pdf import FONTS
    from fpdf import FPDF
    inv = inventory(company["id"], date_to, account)
    num = lambda x: f"{x:,.2f}".replace(",", " ").replace(".", ",")
    day = lambda s: ".".join(reversed(s[:10].split("-"))) if s else ""
    credit = inv["account"] in ("321", "325", "379", "324")
    sgn = -1 if credit else 1
    d = FPDF(format="A4")
    d.add_font("dv", "", str(FONTS / "DejaVuSans.ttf"))
    d.add_font("dv", "B", str(FONTS / "DejaVuSans-Bold.ttf"))
    d.set_margins(14, 14, 14)
    d.set_auto_page_break(True, 16)
    d.add_page()
    W = d.w - 28
    d.set_font("dv", "", 8)
    seat = ", ".join(x for x in (company.get("street"), " ".join(x for x in (company.get("zip"), company.get("city")) if x)) if x)
    d.multi_cell(0, 4.4, "   ".join(x for x in (company["name"], seat, f"IČO {company['ico']}" if company.get("ico") else "") if x), new_x="LMARGIN", new_y="NEXT")
    d.ln(2)
    d.set_font("dv", "B", 12.5)
    d.multi_cell(0, 6.5, f"Inventúrny súpis - účet {inv['account']} {inv['name']}", new_x="LMARGIN", new_y="NEXT")
    d.set_font("dv", "", 8.5)
    d.multi_cell(0, 4.8, f"Dokladová inventúra {'záväzkov' if credit else 'pohľadávok'} ku dňu {day(date_to)}. Deň začatia inventúry: ....................  "
                         f"Deň skončenia inventúry: ....................", new_x="LMARGIN", new_y="NEXT")
    d.ln(2)
    ws = [50, 26, 24, 19, 19, 19, W - 157]
    head = [("Partner", "L"), ("Doklad", "L"), ("VS / faktúra", "L"), ("Dátum", "L"), ("Splatnosť", "L"), ("Dní po spl.", "R"), ("Suma EUR", "R")]

    def row(cells, bold=False):
        d.set_font("dv", "B" if bold else "", 7.6)
        for (txt, al), w in zip(cells, ws):
            d.cell(w, 4.8, txt, border="B", align=al)
        d.ln(4.8)

    row(head, True)
    for x in inv["items"]:
        od = x.get("overdue_days")
        row([((x["partner"] or "(bez partnera)")[:32], "L"), (x.get("doc_number") or "", "L"), (str(x.get("ref") or "")[:14], "L"), (day(x.get("date")), "L"),
             (day(x.get("date_due")), "L"), (str(od) if od and od > 0 else "", "R"), (num(sgn * x["balance"]), "R")])
    if not inv["items"]:
        d.set_font("dv", "", 8)
        d.cell(0, 6, "K tomuto dňu nie je na účte žiadna otvorená položka.", new_x="LMARGIN", new_y="NEXT")
    d.ln(3)

    def total(a, b, bold=False):
        d.set_font("dv", "B" if bold else "", 9 if bold else 8.5)
        d.cell(W - 38, 5.4, a, align="R")
        d.cell(38, 5.4, b, align="R", new_x="LMARGIN", new_y="NEXT")

    total(f"Stav podľa súpisu (položiek: {len(inv['items'])})", num(sgn * inv["listed"]), True)
    d.ln(3)
    d.set_font("dv", "B", 10.5)
    d.cell(0, 6, "Inventarizačný zápis", new_x="LMARGIN", new_y="NEXT")
    total("Stav podľa inventúrneho súpisu", num(sgn * inv["listed"]))
    total(f"Stav účtu {inv['account']} v účtovníctve ku dňu {day(date_to)}", num(sgn * inv["book"]))
    total("Inventarizačný rozdiel", num(sgn * inv["difference"] if abs(inv["difference"]) >= 0.005 else 0.0), True)
    d.set_font("dv", "", 8)
    d.multi_cell(0, 4.4, ("Skutočný stav sa zhoduje so stavom v účtovníctve." if abs(inv["difference"]) < 0.005 else
                          "Rozdiel tvoria zápisy na účte bez partnera a párovacieho symbolu alebo zápisy mimo saldokonta; treba ho vysvetliť a vysporiadať "
                          "v účtovnom období, za ktoré sa inventarizácia robí.") +
                 " Odporúčania k oceneniu (opravné položky k pohľadávkam po splatnosti, § 26 a § 27 zákona o účtovníctve): "
                 "........................................................................................", new_x="LMARGIN", new_y="NEXT")
    d.ln(2)
    d.multi_cell(0, 4.4, "Poznámky: ......................................................................................................................", new_x="LMARGIN", new_y="NEXT")
    d.ln(12)
    half = W / 2 - 6
    y = d.get_y()
    for x, label in ((14, "Meno, priezvisko a podpis osoby zodpovednej za zistenie stavu"), (14 + half + 12, "Meno, priezvisko a podpis zodpovednej osoby")):
        d.line(x, y, x + half, y)
        d.set_xy(x, y + 1)
        d.cell(half, 4.5, label)
    return bytes(d.output())


def reversal_rows(cid: int, year: int) -> list[dict]:
    """Riadky na rozpustenie časového rozlíšenia a krátkodobých rezerv k 1. 1. roka: zostatky dvojíc (účet 38x alebo 323, výsledkový účet)
    zaúčtované v predchádzajúcom roku, otočené. Dvojica, ktorá sa v tom roku sama vyrovnala, riadok nedostane."""
    prev = year - 1
    pairs: dict = {}
    # Zápisy kalendárov zmlúv a majetku sem nepatria: tie si časové rozlíšenie tvoria aj rozpúšťajú samy (mesačné rozpúšťanie, alikvotný úrok
    # so stornom k 1. 1.). Berú sa ručné zápisy predošlého roka a odpočíta sa, čo už je k 1. 1. nového roka zapísané (aj ako návrh).
    for e in db.q("""SELECT e.md, e.d, e.amount, e.text, e.date FROM entries e LEFT JOIN documents d ON d.id=e.doc_id
                     WHERE e.company_id=? AND ((e.status='posted' AND e.date BETWEEN ? AND ?) OR e.date=?)
                       AND COALESCE(d.kind, '') NOT IN ('PS', 'UZ') AND COALESCE(d.source, '') NOT IN ('schedule', 'asset', 'uzavierka', 'rozpustenie')""",
                  (cid, f"{prev}-01-01", f"{prev}-12-31", f"{year}-01-01")):
        for acc, other, sign in ((e["md"], e["d"], 1), (e["d"], e["md"], -1)):
            if ledger.synth(acc) in ACCRUALS and other[:1] in "56":
                p = pairs.setdefault((acc, other), {"amount": 0.0, "text": e["text"]})
                p["amount"] = r2(p["amount"] + sign * e["amount"])
    out = []
    for (acc, other), p in sorted(pairs.items()):
        if abs(p["amount"]) < 0.005:
            continue
        md, cr = (other, acc) if p["amount"] > 0 else (acc, other)          # zostatok na MD účtu 38x sa rozpustí MD náklad / D 38x a naopak
        out.append({"date": f"{year}-01-01", "md": md, "d": cr, "amount": abs(p["amount"]), "text": f"Rozpustenie {acc} z roku {prev}: {p['text'] or ''}".strip()[:200]})
    return out


def reversal_status(cid: int, year: int) -> dict:
    doc = db.one("SELECT id, number, status FROM documents WHERE company_id=? AND kind='ID' AND source='rozpustenie' AND date_tax=?", (cid, f"{year}-01-01"))
    rows = [] if doc else reversal_rows(cid, year)
    return {"year": year, "doc": doc, "rows": rows, "total": r2(sum(r["amount"] for r in rows))}


def reversal_create(cid: int, year: int, actor: str) -> int:
    """Interný doklad k 1. 1. roka ako návrh: účtovník z neho vymaže riadky, ktoré sa rozpúšťať nemajú (napr. 381 na viac rokov), a schváli ho."""
    st = reversal_status(cid, year)
    if st["doc"]:
        raise ValueError(f"Rozpustenie k 1. 1. {year} už je v programe ako doklad {st['doc']['number']}")
    if not st["rows"]:
        raise ValueError(f"V roku {year - 1} nie je na účtoch 381 až 385 a 323 nič, čo by sa dalo rozpustiť")
    did = ledger.create_document(cid, {"kind": "ID", "date_issue": f"{year}-01-01", "date_tax": f"{year}-01-01", "source": "rozpustenie", "status": "proposed",
                                       "total": st["total"], "text": f"Rozpustenie časového rozlíšenia a rezerv z roku {year - 1}",
                                       "ai_note": "Návrh: každý riadok otáča zostatok dvojice účtov z minulého roka. Vymaž riadky, ktoré sa k 1. 1. rozpúšťať nemajú "
                                                  "(náklady budúcich období na viac rokov, rezerva, ktorá sa ešte nečerpá), a doklad schváľ."}, actor)
    ledger.post_document(cid, did, st["rows"], "draft", actor)
    return did


def compare(cid: int, a_from: str, a_to: str, b_from: str, b_to: str) -> dict:
    """Náklady a výnosy dvoch období vedľa seba po syntetických účtoch: suma, rozdiel, zmena v percentách. Bez uzávierkových zápisov."""
    for x in (a_from, a_to, b_from, b_to):
        dt.date.fromisoformat(x)
    names = {a["number"]: a["name"] for a in db.q("SELECT number, name FROM accounts WHERE company_id=?", (cid,))}

    def period(d1, d2):
        out: dict = {}
        for e in db.q("""SELECT e.md, e.d, e.amount FROM entries e LEFT JOIN documents d ON d.id=e.doc_id
                         WHERE e.company_id=? AND e.status='posted' AND e.date BETWEEN ? AND ? AND COALESCE(d.kind, '') NOT IN ('PS', 'UZ')""", (cid, d1, d2)):
            for acc, sign in ((e["md"], 1), (e["d"], -1)):
                if acc[:1] in "56":
                    s = ledger.synth(acc)
                    out[s] = r2(out.get(s, 0.0) + sign * e["amount"] * (1 if acc[:1] == "5" else -1))       # náklad kladne na MD, výnos kladne na D
        return out

    A, B = period(a_from, a_to), period(b_from, b_to)
    rows = []
    for acc in sorted(set(A) | set(B)):
        a, b = A.get(acc, 0.0), B.get(acc, 0.0)
        rows.append({"account": acc, "name": names.get(acc, ""), "kind": "cost" if acc[:1] == "5" else "revenue", "a": a, "b": b, "diff": r2(a - b),
                     "pct": round((a - b) / abs(b) * 100, 1) if abs(b) >= 0.005 else None})
    tot = lambda kind, key: r2(sum(r[key] for r in rows if r["kind"] == kind))
    summary = {k: {"a": tot(k, "a"), "b": tot(k, "b"), "diff": r2(tot(k, "a") - tot(k, "b"))} for k in ("cost", "revenue")}
    summary["result"] = {"a": r2(summary["revenue"]["a"] - summary["cost"]["a"]), "b": r2(summary["revenue"]["b"] - summary["cost"]["b"])}
    summary["result"]["diff"] = r2(summary["result"]["a"] - summary["result"]["b"])
    return {"a": {"from": a_from, "to": a_to}, "b": {"from": b_from, "to": b_to}, "rows": rows, "summary": summary}
