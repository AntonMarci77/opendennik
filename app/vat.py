"""DPH: daňové priznanie, kontrolný výkaz, súhrnný výkaz, OSS - výpočet z denníka a XML pre eDane.

Štruktúry XML sú odvodené z reálne podaných súborov (DP DPH a KV 09/2026, SV II/2026,
OSS Q3/2026). Mapovanie kód DPH -> riadok je v tabuľke vat_codes, nie v kóde.
"""
from __future__ import annotations

import calendar
import datetime as dt
import hashlib
import json
import re
from decimal import ROUND_HALF_UP, Decimal
from xml.sax.saxutils import escape

from . import db
from .ledger import r2

DPH_ROWS = ["r01", "r01a", "r02", "r02a", "r03", "r04", "r05", "r05a", "r06", "r06a", "r07", "r08",
            "r09", "r09a", "r09b", "r10", "r10a", "r10b",
            "r11", "r11a", "r11b", "r11c", "r11d", "r11e", "r12", "r12a", "r12b", "r12c", "r12d", "r12e",
            "r13", "r14", "r15", "r16", "r17", "r18", "r18a", "r19", "r20", "r20a", "r21",
            "r22", "r22a", "r23", "r23a", "r23b", "r23c", "r24", "r25", "r26", "r27", "r28", "r29",
            "r30", "r31", "r32", "r33", "r34", "r35", "r36", "r37"]
ROW_DATED = ("BV", "PD", "ID", "MZ", "PS")      # doklady bez jedného dňa dodania: obdobie DPH podľa dňa riadka
TAX_ROWS = ["r02", "r02a", "r04", "r06", "r06a", "r08", "r10", "r10a", "r10b",
            "r12", "r12a", "r12b", "r12c", "r12d", "r12e", "r16"]
DED_TOTAL_ROWS = ["r18", "r18a", "r19"]
ROW_LABELS = {
    "r01": "Dodanie tovaru a služby - znížená sadzba 19 % - základ", "r02": "daň",
    "r01a": "Dodanie tovaru a služby - znížená sadzba 5 % - základ", "r02a": "daň",
    "r03": "Dodanie tovaru a služby - základná sadzba 23 % - základ", "r04": "daň",
    "r05": "Nadobudnutie tovaru z IČŠ - 19 % - základ", "r06": "daň",
    "r05a": "Nadobudnutie tovaru z IČŠ - 5 % - základ", "r06a": "daň",
    "r07": "Nadobudnutie tovaru z IČŠ - 23 % - základ", "r08": "daň",
    "r09": "Tovary a služby, pri ktorých daň platí príjemca (§ 69) - 19 % - základ", "r10": "daň",
    "r09a": "Daň platí príjemca (§ 69) - 5 % - základ", "r10a": "daň", "r09b": "Daň platí príjemca (§ 69) - 23 % - základ", "r10b": "daň",
    "r11": "Trojstranný obchod, druhý odberateľ - 19 % - základ", "r12": "daň", "r11a": "Trojstranný obchod - 5 % - základ", "r12a": "daň",
    "r11b": "Trojstranný obchod - 23 % - základ", "r12b": "daň",
    "r11c": "Dovoz so samozdanením (§ 84a ods. 3) - 19 % - základ", "r12c": "daň", "r11d": "Dovoz so samozdanením - 5 % - základ", "r12d": "daň",
    "r11e": "Dovoz so samozdanením - 23 % - základ", "r12e": "daň",
    "r13": "Dodanie tovarov a služieb oslobodené od dane - základ", "r14": "z toho dodanie tovaru do IČŠ (§ 43)",
    "r15": "z toho vývoz a oslobodené podľa § 46, 47 a 48 ods. 8",
    "r16": "Daň podľa § 48ca, 48d a 48e",
    "r17": "Daň celkom",
    "r18": "Odpočítanie dane celkom - 19 %", "r18a": "Odpočítanie dane celkom - 5 %",
    "r19": "Odpočítanie dane celkom - 23 %",
    "r20": "z toho z tuzemska - 19 %", "r20a": "z toho z tuzemska - 5 %", "r21": "z toho z tuzemska - 23 %",
    "r22": "z toho zaplatená colnému úradu pri dovoze - 19 %", "r22a": "z toho pri dovoze - 5 %", "r23": "z toho pri dovoze - 23 %",
    "r23a": "z toho samozdanenie pri dovoze - 19 %", "r23b": "z toho samozdanenie pri dovoze - 5 %", "r23c": "z toho samozdanenie pri dovoze - 23 %",
    "r24": "Oprava základu dane podľa § 25 ods. 1 až 3", "r25": "Oprava dane podľa § 25 ods. 1 až 3",
    "r28": "Oprava odpočítanej dane podľa § 53",
    "r32": "Vlastná daňová povinnosť", "r33": "Nadmerný odpočet",
}


def period_bounds(period: str) -> tuple[str, str]:
    """'2026-11' alebo '2026-Q4' -> (od, do)."""
    y = int(period[:4])
    if "Q" in period:
        qn = int(period[-1])
        m1, m2 = 3 * qn - 2, 3 * qn
    else:
        m1 = m2 = int(period[5:7])
    return f"{y}-{m1:02d}-01", f"{y}-{m2:02d}-{calendar.monthrange(y, m2)[1]:02d}"


def next_period(company: dict, today: str | None = None) -> str:
    """Prvé obdobie DPH, ktoré ešte nie je uzavreté: obdobie po dni zámku DPH, bez zámku posledné skončené obdobie.
    Firma prevzatá z iného softvéru (ledger.books_from) nemá v programe obdobia pred prvým rokom, ktorý program vedie: tie boli podané
    z pôvodného softvéru, preto bez zámku začína prvým obdobím toho roka - inak by Moje firmy a ranný súhrn hlásili podané priznania
    ako zmeškané."""
    quarterly = (company.get("vat_period") or "M") == "Q"
    if company.get("vat_locked_until"):
        d = dt.date.fromisoformat(company["vat_locked_until"]) + dt.timedelta(days=1)
    else:
        d = (dt.date.fromisoformat(today) if today else dt.date.today()).replace(day=1) - dt.timedelta(days=1)
        if quarterly:           # posledný deň predošlého štvrťroka
            m = 3 * ((d.month - 1) // 3 + 1)
            if d.month != m:
                d = dt.date(d.year - 1, 12, 31) if m == 3 else dt.date(d.year, m - 3, 28)
        from . import ledger
        first = ledger.books_from(company["id"]) if company.get("id") else None
        if first and d.isoformat() < first:
            d = dt.date.fromisoformat(first)
    return f"{d.year}-Q{(d.month - 1) // 3 + 1}" if quarterly else f"{d.year}-{d.month:02d}"


def pending(company_id: int, period: str) -> list[dict]:
    """Doklady obdobia, ktoré ešte nie sú zaúčtované (schránka, návrh): kým sa neschvália, priznanie ani KV ich neobsahujú."""
    d1, d2 = period_bounds(period)
    return db.q("SELECT id, number, kind, status, ext_number FROM documents WHERE company_id=? AND status IN ('inbox','proposed') "
                "AND coalesce(date_tax, date_issue) BETWEEN ? AND ? ORDER BY date_issue, id", (company_id, d1, d2))


def vat_entries(company_id: int, period: str) -> list[dict]:
    """Riadky denníka s kódom DPH patriace do obdobia (podľa vat_period, inak podľa dátumu dodania dokladu)."""
    d1, d2 = period_bounds(period)
    months = {f"{d1[:4]}-{m:02d}" for m in range(int(d1[5:7]), int(d2[5:7]) + 1)}
    rows = db.q("""SELECT e.*, d.kind AS doc_kind, d.number AS doc_number, d.ext_number, d.date_tax, d.date_issue,
                          d.total AS doc_total, d.meta AS doc_meta,
                          p.name AS partner, p.ic_dph, p.ico AS p_ico, p.country AS p_country,
                          v.side, v.rate AS code_rate, v.base_row, v.tax_row, v.ded_row, v.ded_sub_row, v.kv, v.sv
                   FROM entries e JOIN vat_codes v ON v.code=e.vat_code
                   LEFT JOIN documents d ON d.id=e.doc_id LEFT JOIN partners p ON p.id=e.partner_id
                   WHERE e.company_id=? AND e.status='posted'""", (company_id,))
    out = []
    for r in rows:
        # výpis, pokladničný a interný doklad majú riadky s vlastnými dňami: obdobie DPH určuje deň riadka, nie hlavička dokladu
        tax_date = r["date"] if r["doc_kind"] in ROW_DATED else (r["date_tax"] or r["date"])
        per = r["vat_period"] or tax_date[:7]
        if per in months:
            r["tax_date"] = tax_date
            # znamienko na výstupe: storno dane (343 na MD, napr. odpočet DPH z preddavku) a zníženie výnosu (6xx na MD)
            # základ sa znižuje aj vtedy, keď je na strane Dal pohľadávka alebo peniaze (dobropis so základom mimo triedy 6)
            if r["side"] in ("out", "oss") and ((r["vat_part"] == "D" and r["md"].startswith("343") and not r["d"].startswith("343"))
                                                or (r["side"] == "oss" and r["vat_part"] == "D" and r["d"][:3] in ("311", "315", "211", "221"))
                                                or (r["vat_part"] == "Z" and (r["md"][:1] == "6" or r["d"][:3] in ("311", "315", "211", "221")))):
                r["amount"] = -r["amount"]
            # znamienko na vstupe: oprava odpočítanej dane (343 na D) a dobropis dodávateľa (záväzok na MD)
            if r["side"] == "in" and ((r["vat_part"] == "D" and r["d"].startswith("343") and not r["md"].startswith("343"))
                                      or (r["vat_part"] in ("Z", "N") and (r["md"][:2] == "32" or r["md"][:3] in ("211", "221")))):
                r["amount"] = -r["amount"]
            out.append(r)
            if r["vat_part"] == "D" and r["vat_base"]:      # základ dane nesený riadkom dane (faktúra k prijatej platbe)
                out.append({**r, "vat_part": "Z", "amount": r["vat_base"] if r["amount"] > 0 else -r["vat_base"]})
    return out


def easter(year: int) -> dt.date:
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return dt.date(year, month, day + 1)


def shift_to_workday(d: dt.date) -> dt.date:
    """§ 27 ods. 4 daňového poriadku: sobota, nedeľa, deň pracovného pokoja -> najbližší pracovný deň."""
    hol = db.param("dni_pracovneho_pokoja", d.isoformat(), [])

    def off(x: dt.date) -> bool:
        if x.weekday() >= 5 or x.strftime("%m-%d") in hol:
            return True
        e = easter(x.year)
        return ("velky_piatok" in hol and x == e - dt.timedelta(days=2)) or \
               ("velkonocny_pondelok" in hol and x == e + dt.timedelta(days=1))
    while off(d):
        d += dt.timedelta(days=1)
    return d


def due_date(period: str) -> str:
    _, d2 = period_bounds(period)
    days = db.param("dph.splatnost_dni", d2, 25)
    return shift_to_workday(dt.date.fromisoformat(d2) + dt.timedelta(days=days)).isoformat()


def _corrects(e: dict) -> dict | None:
    """Odkaz na pôvodnú faktúru, ak je doklad opravnou faktúrou (vystavený dobropis alebo prijatý dobropis s číslom pôvodnej faktúry)."""
    return corrects_of(json.loads(e["doc_meta"] or "{}"))


def corrects_of(meta: dict) -> dict | None:
    """Číslo pôvodnej faktúry opravného dokladu: z faktúry vystavenej v programe, z hlavičky (meta.corrects), alebo z čítania dokladu,
    ktoré pôvodnú faktúru našlo (meta.read.credit_of - doklady prečítané pred 26. 12. 2026 majú odkaz len tam)."""
    found = (meta.get("read") or {}).get("credit_of") if isinstance(meta.get("read"), dict) else None
    return (meta.get("invoice") or {}).get("corrects") or meta.get("corrects") or \
        ({"number": found.get("ext_number") or found.get("number")} if isinstance(found, dict) and (found.get("ext_number") or found.get("number")) else None)


def dph_return(company_id: int, period: str) -> dict:
    """Riadky priznania z denníka podľa poučenia k tlačivu platnému od 1. 7. 2025 (MF/007833/2025-731).

    Opravná faktúra (doklad s odkazom na pôvodnú faktúru) nejde do riadkov pôvodného plnenia: vystavená do r. 24 a 25 (body 39 a 40),
    prijatá do r. 28 so znamienkom plus pri znížení odpočtu (bod 43). Oprava plnení oslobodených od dane ostáva v r. 13 až 15.
    Program nevypĺňa r. 26, 27, 29 až 31 ani opravy pri nadobudnutí z iného členského štátu a pri dani, ktorú platí príjemca."""
    rows = {r: 0.0 for r in DPH_ROWS}
    detail: dict[str, list] = {}
    warn = set()
    for e in vat_entries(company_id, period):
        if e["side"] in ("oss", "none", "refund"):
            continue
        hits = []
        corr = _corrects(e)
        if e["vat_part"] == "Z":
            if corr and e["side"] == "out" and e["tax_row"]:
                hits.append(("r24", e["amount"]))
            else:
                hits += [(x, e["amount"]) for x in (e["base_row"] or "").split(",") if x]       # základ môže ísť do viacerých riadkov (r13 a z toho r14)
        elif e["vat_part"] == "D":
            if corr and e["side"] == "out" and e["tax_row"]:
                hits.append(("r25", e["amount"]))
            elif corr and e["side"] == "in" and e["ded_row"]:
                hits.append(("r28", -e["amount"]))
            else:
                if e["side"] in ("out", "rc") and e["tax_row"]:
                    hits.append((e["tax_row"], e["amount"]))
                if e["side"] in ("in", "rc"):
                    hits += [(x, e["amount"]) for x in (e["ded_row"], e["ded_sub_row"]) if x]
        for h, amount in hits:
            rows[h] += amount
            detail.setdefault(h, []).append({"entry_id": e["id"], "doc": e["doc_number"], "partner": e["partner"],
                                             "amount": amount, "code": e["vat_code"]})
    rows = {k: r2(v) for k, v in rows.items()}
    rows["r17"] = r2(sum(rows[r] for r in TAX_ROWS))
    ded = r2(sum(rows[r] for r in DED_TOTAL_ROWS))
    # bod 47 poučenia: r. 17 - 18 - 18a - 19 ± 25 ± 27 ± 28 ± 29 - 30 - 31
    res = r2(rows["r17"] - ded + rows["r25"] + rows["r27"] + rows["r28"] + rows["r29"] - rows["r30"] - rows["r31"])
    rows["r32"], rows["r33"] = (res, 0.0) if res >= 0 else (0.0, -res)
    unverified = [c["code"] for c in db.q("SELECT code FROM vat_codes WHERE verified=0")
                  if any(d["code"] == c["code"] for lst in detail.values() for d in lst)]
    if unverified:
        warn.add("Použité kódy s neovereným riadkom priznania: " + ", ".join(sorted(set(unverified))))
    company = db.one("SELECT * FROM companies WHERE id=?", (company_id,))
    pay = None
    base = _payment_base(company_id, period, res)
    if base is not None:                    # obdobie už bolo raz podané: doplatiť treba len rozdiel oproti poslednému podanému stavu
        diff = r2(res - base["result"])
        if diff > 0:
            from . import taxacct
            vs = f"1100{period[5:7]}{period[:4]}" if "Q" not in period else f"11004{period[-1]}{period[:4]}"
            found = dt.date.fromisoformat(base["found"])
            end = (found.replace(day=1) + dt.timedelta(days=62)).replace(day=1) - dt.timedelta(days=1)      # koniec mesiaca nasledujúceho po zistení (§ 16 daňového poriadku)
            pay = {"prijemca": "Finančné riaditeľstvo Slovenskej republiky", "iban": taxacct.tax_iban(company, "dph", period_bounds(period)[1]),
                   "vs": vs, "suma": diff, "splatnost": end.isoformat(), "additional": True, "filed": base["result"]}
    elif res > 0:
        # variabilný symbol podľa zoznamu FR SR: mesiac 1100MMRRRR, štvrťrok 11004QRRRR (napr. 1100432026 za III. štvrťrok 2026)
        vs = f"1100{period[5:7]}{period[:4]}" if "Q" not in period else f"11004{period[-1]}{period[:4]}"
        from . import taxacct
        pay = {"prijemca": "Finančné riaditeľstvo Slovenskej republiky", "iban": taxacct.tax_iban(company, "dph", period_bounds(period)[1]),
               "vs": vs, "suma": res, "splatnost": due_date(period)}
    return {"period": period, "rows": rows, "labels": ROW_LABELS, "detail": detail,
            "deduction": ded, "result": res, "due": due_date(period), "payment": pay, "warnings": sorted(warn)}


def _payment_base(company_id: int, period: str, res: float) -> dict | None:
    """Posledný podaný stav, voči ktorému sa platí rozdiel: pri otvorenom období posledný uložený stav, pri znova uzavretom ten pred ním."""
    f = db.q("SELECT result, closed_at, reopened_at FROM vat_filings WHERE company_id=? AND period=? ORDER BY id", (company_id, period))
    if not f:
        return None
    if f[-1]["reopened_at"]:
        return {"result": f[-1]["result"] or 0, "found": dt.date.today().isoformat()} if r2(res - (f[-1]["result"] or 0)) else None
    if len(f) >= 2:
        return {"result": f[-2]["result"] or 0, "found": (f[-1]["closed_at"] or dt.date.today().isoformat())[:10]}
    return None


def period_label(period: str) -> str:
    """2026-11 -> 'november 2026', 2026-Q4 -> 'IV. štvrťrok 2026'."""
    if "Q" in period:
        return f"{['I', 'II', 'III', 'IV'][int(period[-1]) - 1]}. štvrťrok {period[:4]}"
    months = ["január", "február", "marec", "apríl", "máj", "jún", "júl", "august", "september", "október", "november", "december"]
    return f"{months[int(period[5:7]) - 1]} {period[:4]}"


def payment_text(company: dict, ret: dict) -> str:
    """Text mailu klientovi s údajmi na úhradu DPH (rovnaká štruktúra, akú dnes posielame ručne)."""
    p = ret["payment"]
    d = dt.date.fromisoformat(ret["due"]).strftime("%d.%m.%Y")
    label = period_label(ret["period"])
    rec = "V prílohe posielam záznamy DPH za toto obdobie (prehľad dokladov podľa § 70 zákona o DPH)."
    if not p:
        if ret["rows"]["r33"] <= 0:
            return f"za {label} nevzniká z priznania žiadna suma na úhradu.\n\n{rec}"
        odp = f"{ret['rows']['r33']:.2f}".replace(".", ",")
        return f"za {label} vyšiel nadmerný odpočet {odp} EUR, DPH sa neuhrádza.\n\n{rec}"
    if p.get("additional"):
        suma = f"{p['suma']:.2f}".replace(".", ",")
        return (f"z dodatočného priznania k DPH za {label} vychádza doplatok (rozdiel oproti podanému priznaniu):\n\n"
                f"Názov príjemcu: {p['prijemca']}\n\nIBAN: {p['iban']}\n\nVariabilný symbol: {p['vs']}\n\n"
                f"Suma: {suma} EUR\n\nSplatnosť: {dt.date.fromisoformat(p['splatnost']).strftime('%d.%m.%Y')}\n\n{rec}")
    suma = f"{p['suma']:.2f}".replace(".", ",")
    return (f"posielam nižšie údaje pre úhradu DPH za {label}:\n\n"
            f"Názov príjemcu: {p['prijemca']}\n\nIBAN: {p['iban']}\n\nVariabilný symbol: {p['vs']}\n\n"
            f"Suma: {suma} EUR\n\nSplatnosť: {d}\n\n{rec}")


def payment_mail(company: dict, ret: dict) -> dict:
    """Predmet a text mailu klientovi; adresát je e-mail firmy z nastavení."""
    kind = "štvrťrok" if "Q" in ret["period"] else "mesiac"
    per = f"Q{ret['period'][-1]}/{ret['period'][:4]}" if "Q" in ret["period"] else f"{ret['period'][5:7]}/{ret['period'][:4]}"
    return {"to": company.get("email") or "", "subject": f"{company['name']} - DPH za {kind} {per}",
            "body": f"Dobrý deň,\n\n{payment_text(company, ret)}\n\nS pozdravom"}


def _el(tag: str, val) -> str:
    if val is None or val == "" or (isinstance(val, float) and abs(val) < 0.005):
        return f"<{tag} />"
    if isinstance(val, float):
        val = f"{val:.2f}".rstrip("0").rstrip(".")
    return f"<{tag}>{escape(str(val))}</{tag}>"


def additional(company_id: int, period: str, settle: float | None = None) -> dict | None:
    """Údaje dodatočného priznania oproti poslednému uloženému (podanému) stavu obdobia. Riadok 36 je rozdiel oproti poslednej známej
    vlastnej daňovej povinnosti alebo nadmernému odpočtu: zvýšenie povinnosti a zníženie odpočtu so znamienkom plus, opačne mínus
    (informácia FR SR 5/DPH/2022/IM). Riadok 37 je suma na vysporiadanie so štátnym rozpočtom; spravidla sa rovná riadku 36, inak
    ju zadá používateľ (napríklad keď pôvodný nadmerný odpočet nebol vrátený). Bez uloženého stavu vráti None."""
    last = db.one("SELECT * FROM vat_filings WHERE company_id=? AND period=? ORDER BY id DESC LIMIT 1", (company_id, period))
    if not last:
        return None
    now = dph_return(company_id, period)["result"]
    r36 = r2(now - (last["result"] or 0))
    return {"filed_result": last["result"] or 0, "filed_at": last["closed_at"], "now_result": now, "r36": r36,
            "r37": r36 if settle is None else r2(settle)}


def dph_xml(company: dict, ret: dict, kind: str = "R", found: str | None = None, add: dict | None = None) -> str:
    period = ret["period"]
    if kind == "D" and add:
        ret = {**ret, "rows": {**ret["rows"], "r36": add["r36"], "r37": add["r37"]}}
    found_sk = dt.date.fromisoformat(found).strftime("%d.%m.%Y") if kind == "D" and found else ""
    m = "" if "Q" in period else period[5:7]
    qn = period[-1] if "Q" in period else ""
    dic = (company.get("ic_dph") or "").replace("SK", "")
    body = "\n".join("    " + _el(r, ret["rows"].get(r)) +
                     ("\n    <splneniePodmienok>0</splneniePodmienok>" if r == "r32" else "")
                     for r in DPH_ROWS)
    return f"""<?xml version="1.0" encoding="UTF-8" standalone="no"?>
<dokument xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:noNamespaceSchemaLocation="universal.xsd">
  <hlavicka>
    <identifikacneCislo>
      <kodStatu>SK</kodStatu>
      {_el('cislo', dic)}
    </identifikacneCislo>
    <dic />
    {_el('danovyUrad', company.get('du'))}
    <nevzniklaPov>0</nevzniklaPov>
    <typDP>
      <rdp>{1 if kind == 'R' else 0}</rdp>
      <odp>{1 if kind == 'O' else 0}</odp>
      <ddp>{1 if kind == 'D' else 0}</ddp>
      {_el('datumZisteniaDdp', found_sk)}
    </typDP>
    <osoba>
      <platitel>1</platitel>
      <registrovana>0</registrovana>
      <inaPovinna>0</inaPovinna>
      <zdanitelna>0</zdanitelna>
      <zastupca>0</zastupca>
      <zastupca69aa>0</zastupca69aa>
    </osoba>
    <zdanObd>
      {_el('mesiac', m)}
      {_el('stvrtrok', qn)}
      <rok>{period[:4]}</rok>
    </zdanObd>
    <meno>
      {_el('riadok', company['name'])}
      <riadok />
      <riadok />
      <riadok />
    </meno>
    <adresa>
      {_el('ulica', company.get('street'))}
      {_el('cislo', company.get('street_no'))}
      {_el('psc', company.get('zip'))}
      {_el('obec', company.get('city'))}
      <telefon />
      <email />
    </adresa>
    <opravnenaOsoba>
      {_el('menoPriezvisko', company.get('signer'))}
      <telefon />
      <email />
    </opravnenaOsoba>
    <datumVyhlasenia>{dt.date.today().strftime('%d.%m.%Y')}</datumVyhlasenia>
  </hlavicka>
  <telo>
{body}
  </telo>
</dokument>
"""


# ---------------------------------------------------------------- kontrolný výkaz
def kv(company_id: int, period: str) -> dict:
    docs: dict[tuple, dict] = {}
    for e in vat_entries(company_id, period):
        if not e["kv"]:
            continue
        sect = e["kv"]
        if e["doc_kind"] == "EK":
            sect = "D1"          # tržby evidované pokladnicou eKasa
        elif sect == "A1" and not e["ic_dph"] and not e.get("p_ico"):
            sect = "D2"          # občan (ani IČ DPH, ani IČO): faktúru netreba vyhotoviť, patrí do súhrnu D.2; zdaniteľná osoba bez IČ DPH ostáva v A.1
        meta = json.loads(e["doc_meta"] or "{}")
        corr = corrects_of(meta)
        if corr and sect in ("A1", "A2"):
            sect = "C1"          # opravné faktúry vystavené
        elif corr and sect in ("B1", "B2"):
            sect = "C2"          # opravné faktúry prijaté
        rate = e["code_rate"]
        key = (sect, e["doc_id"], rate)
        it = docs.setdefault(key, {"sect": sect, "doc_id": e["doc_id"], "doc": e["doc_number"],
                                   "partner": e["partner"], "ic_dph": e["ic_dph"],
                                   "f": e["ext_number"] or e["doc_number"], "den": e["tax_date"],
                                   "z": 0.0, "d": 0.0, "o": 0.0, "s": rate, "total": e["doc_total"] or 0,
                                   "fp": (corr or {}).get("number")})
        if e.get("vehicle_id"):
            it["veh"] = True
        if e["vat_part"] == "Z":
            it["z"] = r2(it["z"] + e["amount"])
        elif e["vat_part"] == "N":          # neodpočítaná časť dane (vozidlá): patrí do dane z dokladu, nie do odpočtu
            it["d"] = r2(it["d"] + e["amount"])
        elif e["vat_part"] == "D":
            it["d"] = r2(it["d"] + e["amount"])
            it["o"] = r2(it["o"] + e["amount"])
    sections: dict[str, list] = {k: [] for k in ("A1", "A2", "B1", "B2", "B3", "C1", "C2", "D1", "D2")}
    for it in docs.values():
        # čiastočný odpočet pri vozidle: v KV je základ a daň z dokladu v plnej výške a odpočet len v odpočítanej (poučenie ku KV,
        # časť B.2 a B.3). Ak neodpočítaná DPH nie je v denníku označená (Z/D = N), daň z dokladu sa dopočíta zo základu a sadzby.
        full = r2(it["z"] * (it["s"] or 0) / 100)
        if it.pop("veh", False) and it["sect"] in ("B2", "B3") and it["z"] > 0 and it["d"] < full - 0.05:
            it["d"] = full
        sections[it["sect"]].append(it)
    for lst in sections.values():
        lst.sort(key=lambda x: (x["den"] or "", x["f"] or ""))
    b3 = {"z": r2(sum(i["z"] for i in sections["B3"])), "d": r2(sum(i["d"] for i in sections["B3"])), "o": r2(sum(i["o"] for i in sections["B3"]))}
    basic = max(db.param("dph.sadzby", period_bounds(period)[1], [23]))
    def dsum(sect):
        lst = sections[sect]
        return {"z": r2(sum(i["z"] for i in lst if i["s"] == basic)), "d": r2(sum(i["d"] for i in lst if i["s"] == basic)),
                "zzn": r2(sum(i["z"] for i in lst if i["s"] != basic)), "dzn": r2(sum(i["d"] for i in lst if i["s"] != basic))}
    d2 = dsum("D2")
    d1 = dsum("D1")
    d1["suma_obratov"] = r2(sum({i["doc_id"]: i["total"] for i in sections["D1"]}.values()))
    warn = [f"{i['doc']}: dodávateľ bez IČ DPH v oddiele {i['sect']}" for i in sections["B2"] if not i["ic_dph"]]
    b32 = None
    if b3["o"] >= 3000:
        per: dict[str, dict] = {}
        for i in sections["B3"]:
            k = _spaceless(i["ic_dph"])
            if not k:
                warn.append(f"{i['doc']}: zjednodušená faktúra bez IČ DPH dodávateľa - pri odpočte 3 000 eur a viac sa B.3 uvádza po dodávateľoch (§ 78a ods. 6)")
                continue
            x = per.setdefault(k, {"ic_dph": k, "z": 0.0, "d": 0.0, "o": 0.0})
            x["z"], x["d"], x["o"] = r2(x["z"] + i["z"]), r2(x["d"] + i["d"]), r2(x["o"] + i["o"])
        b32 = sorted(per.values(), key=lambda x: x["ic_dph"])
    for sec in ("A1", "A2", "B1", "B2", "C1", "C2"):         # schéma KV: slovenské IČ DPH v tvare SK + 10 číslic, číslo faktúry do 32 znakov bez medzier
        for i in sections[sec]:
            if i["ic_dph"] and sec in ("A2", "B2") and not re.fullmatch(r"SK\d{10}", _spaceless(i["ic_dph"])):
                warn.append(f"{i['doc']}: IČ DPH {i['ic_dph']} v oddiele {sec} nie je slovenské (SK a 10 číslic) - portál riadok odmietne; skontroluj kód DPH dokladu")
            if len(_spaceless(i["f"])) > 32:
                warn.append(f"{i['doc']}: číslo faktúry je dlhšie ako 32 znakov, portál ho odmietne")
    neg = [i for sec in ("A1", "B2") for i in sections[sec] if i["z"] < 0]
    warn += [f"{i['doc']}: záporná faktúra v oddiele {i['sect']} - opravná faktúra patrí do C.{'1' if i['sect'] == 'A1' else '2'}, doplň číslo opravovanej faktúry (Upraviť hlavičku)" for i in neg]
    return {"period": period, "sections": sections, "b3_total": b3, "d1_total": d1, "d2_total": d2, "b32": b32, "warnings": warn}


def _n(x: float) -> str:
    return f"{x:.2f}".rstrip("0").rstrip(".") if x else "0"


KV_ORDER = ["A1", "A2", "B1", "B2", "B31", "B32", "C1", "C2", "D1", "D2"]      # poradie elementov podľa XSD


def _spaceless(s) -> str:
    return re.sub(r"\s+", "", str(s or ""))


def kv_lines(data: dict) -> list[list]:
    """Riadky kontrolného výkazu v tvare [element, atribúty] tak, ako idú do XML. Ten istý tvar sa ukladá pri uzavretí obdobia,
    aby sa dodatočný výkaz dal zostaviť z rozdielu oproti podanému stavu."""
    s, out = data["sections"], []
    for i in s["A1"]:
        out.append(["A1", {**({"Odb": _spaceless(i["ic_dph"])} if i["ic_dph"] else {}), "F": _spaceless(i["f"]), "Den": i["den"], "Z": _n(i["z"]), "D": _n(i["d"]), "S": f'{i["s"]:g}'}])
    for i in s["A2"]:
        out.append(["A2", {"Odb": _spaceless(i["ic_dph"]), "F": _spaceless(i["f"]), "Den": i["den"], "Z": _n(i["z"])}])
    for i in s["B1"]:
        out.append(["B1", {**({"Dod": _spaceless(i["ic_dph"])} if i["ic_dph"] else {}), "F": _spaceless(i["f"]), "Den": i["den"], "Z": _n(i["z"]), "D": _n(i["d"]),
                           "S": f'{i["s"]:g}', "O": _n(i["o"])}])
    for i in s["B2"]:
        out.append(["B2", {"Dod": _spaceless(i["ic_dph"]), "F": _spaceless(i["f"]), "Den": i["den"], "Z": _n(i["z"]), "D": _n(i["d"]), "S": f'{i["s"]:g}', "O": _n(i["o"])}])
    b3, d2, d1 = data["b3_total"], data["d2_total"], data["d1_total"]
    if s["B3"] and data.get("b32"):          # odpočet zo zjednodušených faktúr 3 000 eur a viac: po dodávateľoch (§ 78a ods. 6)
        for x in data["b32"]:
            out.append(["B32", {"Dod": _spaceless(x["ic_dph"]), "Z": _n(x["z"]), "D": _n(x["d"]), "O": _n(x["o"])}])
    elif s["B3"]:
        out.append(["B31", {"Z": _n(b3["z"]), "D": _n(b3["d"]), "O": _n(b3.get("o", b3["d"]))}])
    for i in s["C1"]:
        out.append(["C1", {"Odb": i["ic_dph"] or "", "FO": _spaceless(i["f"]), "FP": _spaceless(i["fp"]), "ZR": _n(i["z"]), "DR": _n(i["d"]), "S": f'{i["s"]:g}'}])
    for i in s["C2"]:
        out.append(["C2", {**({"Dod": i["ic_dph"]} if i["ic_dph"] else {}), "FO": i["f"] or "", "FP": i["fp"] or "", "ZR": _n(i["z"]), "DR": _n(i["d"]),
                           "S": f'{i["s"]:g}', "OR": _n(i["o"])}])
    if s["D1"]:
        out.append(["D1", {"SumaObratov": _n(d1["suma_obratov"]), "Z": _n(d1["z"]), "D": _n(d1["d"]), "ZZn": _n(d1["zzn"]), "DZn": _n(d1["dzn"])}])
    if s["D2"]:
        out.append(["D2", {"Z": _n(d2["z"]), "D": _n(d2["d"]), "ZZn": _n(d2["zzn"]), "DZn": _n(d2["dzn"])}])
    return out


def _filed_summary(company_id: int, period: str) -> dict | None:
    last = db.one("SELECT summary FROM vat_filings WHERE company_id=? AND period=? ORDER BY id DESC LIMIT 1", (company_id, period))
    return json.loads(last["summary"] or "{}") if last else None


def kv_additional(company_id: int, period: str) -> dict | None:
    """Dodatočný kontrolný výkaz: len riadky, ktoré sa líšia od posledného podaného stavu. Riadok, ktorý v podanom výkaze bol
    a dnes nie je alebo je iný, ide s pôvodnými údajmi a kódom opravy 1 (storno); nový alebo správny riadok s kódom 2
    (poučenie na vyplnenie KV, časť o dodatočnom výkaze; atribút KOpr v schéme). Súhrnné riadky B.3.1, D.1 a D.2 sa opravujú
    rovnako, celým riadkom. Vráti None, ak uložený stav riadky KV nemá (obdobie uzavreté staršou verziou programu)."""
    summ = _filed_summary(company_id, period)
    if not summ or "kv_lines" not in summ:
        return None
    key = lambda l: json.dumps(l, sort_keys=True, ensure_ascii=False)
    filed, now = [list(x) for x in summ["kv_lines"]], kv_lines(kv(company_id, period))
    left = {}
    for l in now:
        left[key(l)] = left.get(key(l), 0) + 1
    storno = []
    for l in filed:
        if left.get(key(l), 0) > 0:
            left[key(l)] -= 1
        else:
            storno.append(l)
    fresh, seen = [], {}
    for l in filed:
        seen[key(l)] = seen.get(key(l), 0) + 1
    for l in now:
        if seen.get(key(l), 0) > 0:
            seen[key(l)] -= 1
        else:
            fresh.append(l)
    lines = [[t, a, 1] for t, a in storno] + [[t, a, 2] for t, a in fresh]
    lines.sort(key=lambda l: (KV_ORDER.index(l[0]), l[2]))
    return {"period": period, "lines": lines, "storno": len(storno), "new": len(fresh)}


def kv_xml(company: dict, data: dict, kind: str = "R", lines: list | None = None) -> str:
    """XML kontrolného výkazu. kind R riadny, O opravný (všetky správne údaje), D dodatočný: vtedy `lines` nesie len opravované
    riadky s kódom opravy [element, atribúty, kód]. Schéma podľa zdaňovacieho obdobia, nie podľa dňa podania: KVDPH_2025 za obdobia
    od 1. 1. 2025 (https://ekr.financnasprava.sk/Formulare/XSD/kv_dph_2025.xsd), KVDPH_2021 za staršie."""
    period = data["period"]
    form = 2025 if int(period[:4]) >= 2025 else 2021
    per = (f"<Stvrtrok>{period[-1]}</Stvrtrok>" if "Q" in period else f"<Mesiac>{int(period[5:7])}</Mesiac>")
    rows = lines if lines is not None else [[t, a, None] for t, a in kv_lines(data)]
    lines = ["<" + t + "".join(f' {k}="{escape(str(v), {chr(34): "&quot;"})}"' for k, v in a.items()) + (f' KOpr="{c}"' if c else "") + " />" for t, a, c in rows]
    body = "\n".join("    " + x for x in lines)
    return f"""<?xml version="1.0" encoding="utf-8" standalone="yes"?>
<KVDPH_{form} xmlns="https://ekr.financnasprava.sk/Formulare/XSD/kv_dph_{form}.xsd">
  <Identifikacia>
    <IcDphPlatitela>{escape(company.get('ic_dph') or '')}</IcDphPlatitela>
    <Druh>{kind}</Druh>
    <Obdobie>
      <Rok>{period[:4]}</Rok>
      {per}
    </Obdobie>
    <Nazov>{escape(company['name'])}</Nazov>
    <Stat>SK</Stat>
    <Obec>{escape(company.get('city') or '')}</Obec>
    <PSC>{escape(company.get('zip') or '')}</PSC>
    <Ulica>{escape(company.get('street') or '')}</Ulica>
    <Cislo>{escape(company.get('street_no') or '')}</Cislo>
  </Identifikacia>
  <Transakcie>
{body}
  </Transakcie>
</KVDPH_{form}>
"""


# ---------------------------------------------------------------- súhrnný výkaz
def sv(company_id: int, period: str) -> dict:
    agg: dict[tuple, float] = {}
    warn = []
    for e in vat_entries(company_id, period):
        if e["sv"] is None or e["vat_part"] != "Z":
            continue
        ic = (e["ic_dph"] or "").replace(" ", "")
        if len(ic) < 3:
            warn.append(f"{e['doc_number']}: odberateľ {e['partner']} nemá IČ DPH")
            continue
        key = (ic[:2], ic[2:], "" if e["sv"] == "0" else e["sv"])
        agg[key] = agg.get(key, 0.0) + e["amount"]
    rec = [{"stat": k[0], "id": k[1], "kod": k[2], "hodnota": int(Decimal(str(r2(v))).quantize(Decimal("1"), rounding=ROUND_HALF_UP))} for k, v in sorted(agg.items())]
    return {"period": period, "records": rec, "total": sum(x["hodnota"] for x in rec), "warnings": warn}


def sv_additional(company_id: int, period: str) -> dict | None:
    """Dodatočný súhrnný výkaz: len doplnené alebo opravené údaje (poučenie na vyplnenie súhrnného výkazu). Zmenená hodnota ide
    jedným riadkom so správnou hodnotou a pôvodným kódom, chýbajúci údaj celým riadkom. Údaj, ktorý v podanom výkaze bol
    a dnes nie je, ide s hodnotou 0; ak to isté IČ DPH dnes nesie iný kód (oprava kódu), storno riadok má kód 0.
    Vráti None, ak uložený stav záznamy nemá (obdobie uzavreté staršou verziou programu)."""
    summ = _filed_summary(company_id, period)
    if not summ or "sv_records" not in summ:
        return None
    k = lambda r: (r["stat"], r["id"], r["kod"] or "")
    filed, now = {k(r): r["hodnota"] for r in summ["sv_records"]}, {k(r): r["hodnota"] for r in sv(company_id, period)["records"]}
    rec = []
    for key in sorted(set(filed) | set(now)):
        if key in now and filed.get(key) != now[key]:
            rec.append({"stat": key[0], "id": key[1], "kod": key[2], "hodnota": now[key], "change": "new" if key not in filed else "value"})
        elif key not in now:
            recoded = any(o[:2] == key[:2] and o not in filed for o in now)
            rec.append({"stat": key[0], "id": key[1], "kod": "0" if recoded else key[2], "hodnota": 0, "change": "storno"})
    rec.sort(key=lambda r: (r["stat"], r["id"], r["change"] != "storno"))
    return {"period": period, "records": rec, "total": sum(r["hodnota"] for r in rec), "warnings": []}


def sv_xml(company: dict, data: dict, kind: str = "R") -> str:
    period = data["period"]
    m = "" if "Q" in period else period[5:7]
    qn = ["", "I", "II", "III", "IV"][int(period[-1])] if "Q" in period else ""
    rec = data["records"] or []
    pages = [rec[i:i + 27] for i in range(0, max(len(rec), 1), 27)]
    today = dt.date.today()
    out = []
    for n, page in enumerate(pages, 1):
        zz = []
        for i in range(27):
            x = page[i] if i < len(page) else None
            zz.append("      <zaznam>\n        " + "\n        ".join([
                _el("kodStatu", x and x["stat"]), _el("idCislo", x and x["id"]),
                (f"<hodnota>{x['hodnota']}</hodnota>" if x else "<hodnota />"), _el("kod", x and x["kod"])]) + "\n      </zaznam>")
        out.append(f"    <strana>\n      <oznacenie>\n        <aktualna>{n}</aktualna>\n        <celkovo>{len(pages)}</celkovo>"
                   f"\n      </oznacenie>\n" + "\n".join(zz) + "\n    </strana>")
    return f"""<?xml version="1.0" encoding="UTF-8" standalone="no"?>
<dokument xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:noNamespaceSchemaLocation="universal.xsd">
  <hlavicka>
    <identifikacneCislo>
      <kodStatu>SK</kodStatu>
      {_el('dic', (company.get('ic_dph') or '').replace('SK', ''))}
    </identifikacneCislo>
    <danovyUrad />
    <druhSV>
      <riadny>{1 if kind == 'R' else 0}</riadny>
      <opravny>{1 if kind == 'O' else 0}</opravny>
      <dodatocny>{1 if kind == 'D' else 0}</dodatocny>
    </druhSV>
    <obdobie>
      {_el('mesiac', m)}
      {_el('stvrtrok', qn)}
      <rok>{period[:4]}</rok>
    </obdobie>
    <obchodneMeno>
      {_el('riadok', company['name'])}
      <riadok />
      <riadok />
      <riadok />
    </obchodneMeno>
    <adresa>
      {_el('ulica', company.get('street'))}
      {_el('cislo', company.get('street_no'))}
      {_el('psc', company.get('zip'))}
      {_el('obec', company.get('city'))}
      <tel>
        <predcislie />
        <cislo />
      </tel>
      <fax>
        <predcislie />
        <cislo />
      </fax>
    </adresa>
    <celkovaHodnota>{data['total']}</celkovaHodnota>
    <pocet2Stran>{len(pages)}</pocet2Stran>
    {_el('konatel', company.get('signer'))}
    <konatelTel>
      <predcislie />
      <cislo />
    </konatelTel>
    <datumVyhlasenia>
      <den>{today.day:02d}</den>
      <mesiac>{today.month:02d}</mesiac>
      <rok>{today.year}</rok>
    </datumVyhlasenia>
  </hlavicka>
  <telo>
{chr(10).join(out)}
  </telo>
</dokument>
"""


# ---------------------------------------------------------------- OSS (úniová schéma)
def oss(company_id: int, period: str) -> dict:
    agg: dict[tuple, dict] = {}
    for e in vat_entries(company_id, period):
        if e["side"] != "oss":
            continue
        key = (e["vat_country"] or "??", float(e["vat_rate"] or 0))
        it = agg.setdefault(key, {"country": key[0], "rate": key[1], "base": 0.0, "vat": 0.0})
        if e["vat_part"] == "Z":
            it["base"] = r2(it["base"] + e["amount"])
        else:
            it["vat"] = r2(it["vat"] + e["amount"])
    rows = sorted(agg.values(), key=lambda x: (x["country"], -x["rate"]))
    bal: dict[str, float] = {}
    for x in rows:
        bal[x["country"]] = r2(bal.get(x["country"], 0) + x["vat"])
    warn = [f"Riadok OSS bez štátu spotreby (sadzba {x['rate']:g} %)" for x in rows if x["country"] == "??"]
    return {"period": period, "rows": rows, "balances": bal, "total": r2(sum(bal.values())), "warnings": warn}


def oss_xml(company: dict, data: dict, supply_type: str = "GOODS") -> str:
    period = data["period"]
    ns = "vun"
    sup = "".join(f"""
		<{ns}:MSIDSupplies>
			<{ns}:SupplyType>{supply_type}</{ns}:SupplyType>
			<{ns}:MSCONCountrycode>{x['country']}</{ns}:MSCONCountrycode>
			<{ns}:VATRate type="STANDARD">{x['rate']:g}</{ns}:VATRate>
			<{ns}:TaxableAmount currency="EUR">{x['base']:.2f}</{ns}:TaxableAmount>
			<{ns}:VATAmount currency="EUR">{x['vat']:.2f}</{ns}:VATAmount>
		</{ns}:MSIDSupplies>""" for x in data["rows"])
    bal = "".join(f"""
		<{ns}:Balance>
			<{ns}:MSCONCountryCode>{c}</{ns}:MSCONCountryCode>
			<{ns}:BalanceOfVATDue currency="EUR">{v:.2f}</{ns}:BalanceOfVATDue>
		</{ns}:Balance>""" for c, v in data["balances"].items())
    tot = data["total"]
    goods, serv = (tot, 0.0) if supply_type == "GOODS" else (0.0, tot)
    return f"""<vun:OSSVATReturnMSCON xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:vun="urn:ec.europa.eu:taxud:frsr:vatunion:v1.0" xsi:schemaLocation="urn:ec.europa.eu:taxud:frsr:vatunion:v1.0 VatUnionXml_v1.0.xsd">
	<vun:TraderID>
		<vun:VATNumber issuedBy="SK">{escape(company.get('ic_dph') or '')}</vun:VATNumber>
	</vun:TraderID>
	<vun:Period>
		<vun:Year>{period[:4]}</vun:Year>
		<vun:Quarter>{period[-1]}</vun:Quarter>
	</vun:Period>
	<vun:NilVatReturn>{0 if data['rows'] else 1}</vun:NilVatReturn>
	<vun:Supplies>{sup}
	</vun:Supplies>
	<vun:GrandTotalMSIDServices currency="EUR">{serv:.2f}</vun:GrandTotalMSIDServices>
	<vun:GrandTotalMSIDGoods currency="EUR">{goods:.2f}</vun:GrandTotalMSIDGoods>
	<vun:GrandTotalMSESTServices currency="EUR">0.00</vun:GrandTotalMSESTServices>
	<vun:GrandTotalMSESTGoods currency="EUR">0.00</vun:GrandTotalMSESTGoods>
	<vun:GrandTotal currency="EUR">{tot:.2f}</vun:GrandTotal>
	<vun:Balances>{bal}
	</vun:Balances>
	<vun:TotalVATAmountDue currency="EUR">{tot:.2f}</vun:TotalVATAmountDue>
</vun:OSSVATReturnMSCON>
"""


# ---------------------------------------------------------------- záznamy podľa § 70

# Členenie podľa § 70 ods. 1 zákona o DPH: dodané a prijaté plnenia, osobitne dodania do iného členského štátu, nadobudnutie
# tovaru z iného členského štátu, služby z iného členského štátu a dovoz; prijaté plnenia podľa možnosti odpočítania dane;
# platby prijaté a poskytnuté pred dodaním.
RECORD_SECTIONS = [
    ("A", "Dodané tovary a služby v tuzemsku"),
    ("B", "Dodanie tovarov a služieb do iného členského štátu"),
    ("C", "Vývoz tovaru"),
    ("J", "Platby prijaté pred dodaním tovarov a služieb"),
    ("D", "Nadobudnutie tovaru z iného členského štátu"),
    ("E", "Prijaté služby z iného členského štátu a iné plnenia, pri ktorých daň platí príjemca"),
    ("F", "Dovoz tovaru"),
    ("G", "Prijaté tovary a služby s možnosťou odpočítania dane"),
    ("H", "Prijaté tovary a služby s pomerným odpočítaním dane"),
    ("I", "Prijaté tovary a služby bez možnosti odpočítania dane"),
    ("K", "Platby poskytnuté pred dodaním tovarov a služieb"),
    ("L", "Predaj cez OSS - daň iného členského štátu (mimo daňového priznania)"),
]


def records(company_id: int, period: str) -> dict:
    """Záznamy DPH za zdaňovacie obdobie po dokladoch (§ 70 ods. 1 zákona o DPH), s rekapituláciou na riadky priznania."""
    items: dict[tuple, dict] = {}
    for e in vat_entries(company_id, period):
        side = e["side"]
        if side == "refund":            # zahraničná DPH na vrátenie má vlastnú evidenciu (Vrátenie DPH z EÚ)
            continue
        accts = (e["md"][:3], e["d"][:3])
        if side == "oss":
            sect = "L"
        elif side == "out":
            sect = "J" if "324" in accts else "B" if e["sv"] is not None else "C" if "r15" in (e["base_row"] or "") else "A"
        elif side == "rc":
            sect = "D" if e["base_row"] in ("r05", "r05a", "r07") else "E"
        elif "314" in accts:
            sect = "K"
        elif (e["ded_sub_row"] or "") in ("r22", "r22a", "r23", "r23a", "r23b", "r23c"):
            sect = "F"
        else:
            sect = "IN"                  # rozdelí sa podľa odpočtu až po sčítaní dokladu
        corr = _corrects(e)
        it = items.setdefault((sect, e["doc_id"], e["vat_code"]), {
            "sect": sect, "doc_id": e["doc_id"], "doc": e["doc_number"], "inv": e["ext_number"] or "", "date": e["tax_date"],
            "partner": e["partner"] or "", "ic_dph": e["ic_dph"] or "", "code": e["vat_code"], "rate": e["code_rate"], "side": side,
            "z": 0.0, "d": 0.0, "o": 0.0, "kv": e["kv"] or "", "sv": e["sv"], "rows": set(), "veh": False,
            "note": f"oprava k {corr.get('number')}" if corr else ""})
        if e.get("vehicle_id"):
            it["veh"] = True
        if e["vat_part"] == "Z":
            it["z"] += e["amount"]
            it["rows"].update(["r24"] if corr and side == "out" and e["tax_row"] else [x for x in (e["base_row"] or "").split(",") if x])
        elif e["vat_part"] == "N":       # neodpočítaná časť dane: patrí do dane z dokladu, nie do odpočtu
            it["d"] += e["amount"]
        elif e["vat_part"] == "D":
            it["d"] += e["amount"]
            if side in ("in", "rc"):
                it["o"] += e["amount"]
                it["rows"].update(["r28"] if corr and side == "in" else [x for x in (e["ded_row"], e["ded_sub_row"]) if x])
            if side in ("out", "rc") and e["tax_row"]:
                it["rows"].add("r25" if corr and side == "out" else e["tax_row"])
    order = {r: i for i, r in enumerate(DPH_ROWS)}
    sections = {k: [] for k, _ in RECORD_SECTIONS}
    for it in items.values():
        it["z"], it["d"], it["o"] = r2(it["z"]), r2(it["d"]), r2(it["o"])
        full = r2(it["z"] * (it["rate"] or 0) / 100)
        if it.pop("veh") and it["side"] == "in" and it["z"] > 0 and it["d"] < full - 0.05:
            it["d"] = full                # vozidlo s čiastočným odpočtom bez označenej neodpočítanej dane: daň z dokladu v plnej výške
        if it["sect"] == "IN":
            it["sect"] = "I" if it["side"] == "none" or (not it["o"] and not it["d"]) or (it["d"] and not it["o"]) \
                else "H" if abs(it["d"] - it["o"]) > 0.005 else "G"
        it["rows"] = ", ".join([x[1:] for x in sorted(it["rows"], key=lambda x: order.get(x, 99))] + ([f"SV {it['sv']}"] if it["sv"] is not None else []))
        sections[it["sect"]].append(it)
    out = []
    for key, title in RECORD_SECTIONS:
        lst = sorted(sections[key], key=lambda x: (x["date"] or "", x["doc"] or "", x["code"]))
        if lst:
            out.append({"key": key, "title": title, "rows": lst, "z": r2(sum(i["z"] for i in lst)), "d": r2(sum(i["d"] for i in lst)),
                        "o": r2(sum(i["o"] for i in lst))})
    ret = dph_return(company_id, period)
    tax = r2(sum(s["d"] for s in out if s["key"] in ("A", "B", "C", "J", "D", "E")))
    ded = r2(sum(s["o"] for s in out if s["key"] in ("D", "E", "F", "G", "H", "I", "K")))
    recap = [{"row": r[1:], "label": ROW_LABELS.get(r, ""), "amount": ret["rows"][r]} for r in DPH_ROWS if ret["rows"].get(r)]
    # opravné faktúry sú v záznamoch pri svojom oddiele so znamienkom, v priznaní v r. 25 (daň) a r. 28 (odpočítaná daň)
    tax_ret, ded_ret = r2(ret["rows"]["r17"] + ret["rows"]["r25"]), r2(ret["deduction"] - ret["rows"]["r28"])
    return {"period": period, "label": period_label(period), "sections": out, "recap": recap, "result": ret["result"], "due": ret["due"],
            "tax_records": tax, "tax_return": tax_ret, "ded_records": ded, "ded_return": ded_ret,
            "agrees": abs(tax - tax_ret) < 0.005 and abs(ded - ded_ret) < 0.005}


# ---------------------------------------------------------------- uzavretie obdobia DPH
VAT_LOCKED = ("Obdobie DPH je uzavreté - doklad s DPH sa doň nedá zaúčtovať, zmeniť ani z neho zmazať. Neskoro doručenej faktúre nastav "
              "odpočet v neskoršom období (náhľad dokladu, Upraviť hlavičku), inak obdobie na obrazovke DPH znova otvor")


def _snapshot(company_id: int, period: str, parts: tuple | None = None) -> dict:
    ret, k, s = parts or (dph_return(company_id, period), kv(company_id, period), sv(company_id, period))
    return {"result": ret["result"], "rows": {r: v for r, v in ret["rows"].items() if v},
            "summary": {"kv": {sec: len(rows) for sec, rows in k["sections"].items() if rows}, "sv": len(s["records"]),
                        "kv_lines": kv_lines(k), "sv_records": s["records"]}}


def seen_state(company_id: int, period: str, parts: tuple | None = None) -> str:
    """Odtlačok priznania, KV a SV: obrazovka ho pošle pri uzavretí a program spozná, že sa od zobrazenia niečo zmenilo."""
    return hashlib.sha256(json.dumps(_snapshot(company_id, period, parts), sort_keys=True, default=str).encode()).hexdigest()[:16]


def close_question(company_id: int, period: str, seen: dict) -> str | None:
    """Uzavretie uloží dnešný stav ako „podané“. Ak sa priznanie líši od toho, čo ukazovala obrazovka (seen: state, result, at), alebo od naposledy
    stiahnutého XML, treba sa opýtať - inak by uložený stav nesedel s podaným priznaním."""
    now, result, out = seen_state(company_id, period), dph_return(company_id, period)["result"], []
    if seen.get("state") and seen["state"] != now:
        docs = [r["number"] for r in db.q("""SELECT DISTINCT d.number FROM audit a LEFT JOIN entries e ON a.obj='entry' AND e.id=a.obj_id
                                            JOIN documents d ON d.id = CASE WHEN a.obj='entry' THEN e.doc_id WHEN a.obj='document' THEN a.obj_id END
                                            WHERE a.company_id=? AND a.ts>=? AND EXISTS (SELECT 1 FROM entries x WHERE x.doc_id=d.id AND x.vat_code IS NOT NULL) LIMIT 6""", (company_id, str(seen.get("at") or "9999")))]
        out.append(f"Od zobrazenia priznania sa zmenili doklady obdobia: výsledok {float(seen.get('result') or 0):.2f} -> {result:.2f} (zmenené doklady: {', '.join(docs) or '?'}). Uzavrieť so súčasným stavom?")
    x = db.one("SELECT ts, detail FROM audit WHERE company_id=? AND action='vat-xml' AND json_extract(detail, '$.period')=? ORDER BY id DESC LIMIT 1", (company_id, period))
    d = json.loads(x["detail"]) if x else {}
    if d and d["state"] != now:
        at = dt.datetime.fromisoformat(x["ts"]).replace(tzinfo=dt.timezone.utc).astimezone()
        out.append(f"XML priznania stiahnuté {at:%d.%m.%Y %H:%M} malo iný obsah (výsledok {d['result']:.2f}, teraz {result:.2f}). Ak už je podané, uložený stav s ním nebude sedieť. Uzavrieť napriek tomu?")
    return "\n".join(out) or None


def filing(company_id: int, period: str) -> dict:
    """Stav uzavretia obdobia: či je uzavreté, kto a kedy ho uzavrel a čím sa dnešné priznanie líši od stavu pri uzavretí."""
    lock = (db.one("SELECT vat_locked_until FROM companies WHERE id=?", (company_id,)) or {}).get("vat_locked_until") or ""
    d1, d2 = period_bounds(period)
    last = db.one("SELECT * FROM vat_filings WHERE company_id=? AND period=? ORDER BY id DESC LIMIT 1", (company_id, period))
    out = {"closed": bool(lock) and d2 <= lock, "locked_until": lock or None, "closed_at": None, "actor": None, "diff": [], "reopened_at": None}
    if last:
        filed = json.loads(last["rows"] or "{}")
        now = {r: v for r, v in dph_return(company_id, period)["rows"].items() if v}
        out["additional"] = additional(company_id, period)
        ak, asv = kv_additional(company_id, period), sv_additional(company_id, period)
        out["additional_kv"] = None if ak is None else len(ak["lines"])        # None = uložený stav riadky KV nemá
        out["additional_sv"] = None if asv is None else len(asv["records"])
        out.update(closed_at=last["closed_at"], actor=last["actor"], reopened_at=last["reopened_at"], filed_result=last["result"],
                   diff=[{"row": r, "filed": filed.get(r, 0), "now": now.get(r, 0)} for r in sorted(set(filed) | set(now)) if round(filed.get(r, 0) - now.get(r, 0), 2)])
    return out


def _open_before(company: dict, period: str) -> list[str]:
    """Obdobia pred `period`, ktoré zámok DPH ešte nepokrýva a majú zaúčtované riadky s kódom DPH alebo uložený stav."""
    lock, first = company.get("vat_locked_until") or "", period_bounds(period)[0]
    r = db.one("SELECT min(date) AS d FROM entries WHERE company_id=? AND status='posted' AND vat_code IS NOT NULL", (company["id"],))
    start = max(lock, (r or {}).get("d") or first)
    out, quarterly = [], "Q" in period
    y, m = int(start[:4]), int(start[5:7])
    if lock:                                # prvé obdobie po zámku
        nxt = dt.date.fromisoformat(lock) + dt.timedelta(days=1)
        y, m = nxt.year, nxt.month
    while f"{y}-{m:02d}-01" < first and len(out) < 60:
        out.append(f"{y}-Q{(m - 1) // 3 + 1}" if quarterly else f"{y}-{m:02d}")
        m += 3 if quarterly else 1
        if m > 12:
            y, m = y + 1, m - 12
    return list(dict.fromkeys(out))


def close_period(company: dict, period: str, actor: str = "user") -> dict:
    """Uzavrie obdobie DPH po podaní priznania: zaúčtované riadky s kódom DPH v ňom (a v skorších obdobiach) sa už nedajú
    pridať, meniť ani mazať; doklady bez DPH áno. Uloží sa stav priznania, KV a SV, aby bolo vidieť, čo bolo podané."""
    if not company.get("vat_payer"):
        raise ValueError("Obdobie DPH sa uzatvára len platiteľovi DPH")
    d1, d2 = period_bounds(period)
    lock = company.get("vat_locked_until") or ""
    if lock and d2 <= lock:
        raise ValueError(f"Obdobie {period_label(period)} je už uzavreté")
    # zámok je jeden dátum: uzavretím obdobia sa zamknú aj skoršie otvorené obdobia. Každé z nich dostane uložený stav,
    # inak by sa k nemu neskôr nedalo zostaviť dodatočné priznanie ani dodatočný KV.
    for per in _open_before(company, period) + [period]:
        snap = _snapshot(company["id"], per)
        last = db.one("SELECT rows, summary, reopened_at FROM vat_filings WHERE company_id=? AND period=? ORDER BY id DESC LIMIT 1", (company["id"], per))
        if per != period and last and not last["reopened_at"]:
            continue
        if per != period and not last and not snap["rows"] and not snap["summary"]["kv"] and not snap["summary"]["sv"]:
            continue                        # skoršie obdobie bez DPH: nie je čo uložiť
        db.insert("vat_filings", {"company_id": company["id"], "period": per, "actor": actor, "result": snap["result"],
                                  "rows": json.dumps(snap["rows"]), "summary": json.dumps(snap["summary"])})
    snap = _snapshot(company["id"], period)
    db.run("UPDATE companies SET vat_locked_until=? WHERE id=?", (d2, company["id"]))
    db.audit(actor, company["id"], "vat-close", "period", None, {"period": period, "result": snap["result"]})
    return filing(company["id"], period)


def reopen_period(company: dict, period: str, actor: str = "user") -> dict:
    """Otvorí obdobie DPH (dodatočné alebo opravné priznanie). Otvoria sa s ním aj všetky neskoršie uzavreté obdobia."""
    d1, d2 = period_bounds(period)
    lock = company.get("vat_locked_until") or ""
    if not lock or d1 > lock:
        raise ValueError(f"Obdobie {period_label(period)} nie je uzavreté")
    before = (dt.date.fromisoformat(d1) - dt.timedelta(days=1)).isoformat()
    db.run("UPDATE companies SET vat_locked_until=? WHERE id=?", (before, company["id"]))      # skoršie obdobia ostávajú uzavreté
    for f in db.q("SELECT id, period FROM vat_filings WHERE company_id=? AND reopened_at IS NULL", (company["id"],)):
        if period_bounds(f["period"])[1] >= d1:
            db.run("UPDATE vat_filings SET reopened_at=CURRENT_TIMESTAMP, reopened_by=? WHERE id=?", (actor, f["id"]))
    db.audit(actor, company["id"], "vat-reopen", "period", None, {"period": period})
    return filing(company["id"], period)
