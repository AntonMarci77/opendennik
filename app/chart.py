"""Účtový rozvrh firmy (§ 13 ods. 2 zákona o účtovníctve): syntetické a analytické účty, ktoré firma používa.

Tabuľka accounts drží celú rámcovú účtovú osnovu aj analytiky. Do rozvrhu patrí účet, na ktorom sa účtovalo,
analytický účet a účet, ktorý doň používateľ zaradil ručne (in_chart). Ostatné účty osnovy sú len ponuka.
"""
from __future__ import annotations

import io
import re

from . import db, seed, statements_pod
from .ledger import balances

KINDS = {"0": "súvahový", "1": "súvahový", "2": "súvahový", "3": "súvahový", "4": "súvahový", "5": "nákladový", "6": "výnosový", "7": "závierkový / podsúvahový"}


def osnova() -> set[str]:
    return {line.split(" ", 1)[0] for line in seed.CHART.strip().splitlines()}


def _usage(company_id: int) -> dict[str, int]:
    out: dict[str, int] = {}
    for col in ("md", "d"):
        for r in db.q(f"SELECT {col} AS a, COUNT(*) AS n FROM entries WHERE company_id=? GROUP BY {col}", (company_id,)):
            out[r["a"]] = out.get(r["a"], 0) + r["n"]
    return out


def listing(company_id: int, year: int, everything: bool = False) -> list[dict]:
    """Účty rozvrhu (alebo celá osnova) so stavmi roka, počtom zápisov a zaradením do riadka Úč POD."""
    used = _usage(company_id)
    used_synth: dict[str, int] = {}
    for a, n in used.items():
        used_synth[a[:3]] = used_synth.get(a[:3], 0) + n
    date_to = f"{year}-12-31"
    bal, bal_s = balances(company_id, date_to), balances(company_id, date_to, synthetic=True)
    rows = db.q("SELECT number, name, pod_row, in_chart, note FROM accounts WHERE company_id=? ORDER BY number", (company_id,))
    has_child = {r["number"][:3] for r in rows if "." in r["number"]}
    base = osnova()
    out = []
    for r in rows:
        n, analytic = r["number"], "." in r["number"]
        count = used.get(n, 0) if analytic else used_synth.get(n, 0)
        member = bool(analytic or count or r["in_chart"] or n in has_child)
        if not (member or everything):
            continue
        b = (bal if analytic else bal_s).get(n) or {}
        opt = statements_pod.row_options(n[:3])
        out.append({"number": n, "name": r["name"], "analytic": analytic, "kind": KINDS.get(n[:1], ""), "entries": count, "own_entries": used.get(n, 0),
                    "member": member, "in_chart": bool(r["in_chart"]), "custom": not analytic and n not in base, "note": r["note"],
                    "ps": b.get("ps", 0), "md": b.get("md", 0), "d": b.get("d", 0), "ks": b.get("ks", 0),
                    "pod_row": r["pod_row"], "pod_default": opt["default"], "pod_options": opt["options"] if len(opt["options"]) > 1 else []})
    return out


def add(company_id: int, number: str, name: str) -> dict:
    number, name = (number or "").strip(), " ".join((name or "").split())
    if not re.fullmatch(r"\d{3}(\.[0-9A-Za-z]{1,10})?", number):
        raise ValueError("Číslo účtu má tvar 311 alebo 311.100 (syntetický účet, bodka, analytika)")
    if number.endswith(".000"):
        raise ValueError(f"Analytika 000 je vyhradená pre zápisy bez analytiky: {number} je ten istý účet ako {number[:3]}")
    if db.one("SELECT 1 FROM accounts WHERE company_id=? AND number=?", (company_id, number)):
        raise ValueError(f"Účet {number} už existuje")
    parent = db.one("SELECT name FROM accounts WHERE company_id=? AND number=?", (company_id, number[:3]))
    if "." in number:
        if not parent:
            raise ValueError(f"Syntetický účet {number[:3]} nie je v účtovej osnove - najprv ho treba pridať")
        name = name or parent["name"]
    else:       # syntetické účty sú len tie z rámcovej účtovej osnovy; tie v tabuľke už sú, takže sem sa dostane len cudzie číslo
        raise ValueError(f"Účet {number} nie je v rámcovej účtovej osnove - pridávajú sa len analytiky k jej účtom")
    db.run("INSERT INTO accounts(company_id, number, name, in_chart) VALUES (?,?,?,1)", (company_id, number, name))
    return {"number": number, "name": name}


def update(company_id: int, number: str, patch: dict) -> None:
    acct = db.one("SELECT * FROM accounts WHERE company_id=? AND number=?", (company_id, number))
    if not acct:
        raise ValueError(f"Účet {number} neexistuje")
    row = {}
    if "name" in patch:
        row["name"] = " ".join(str(patch["name"] or "").split())
        if not row["name"]:
            raise ValueError("Názov účtu nesmie byť prázdny")
    if "note" in patch:
        row["note"] = (patch["note"] or "").strip() or None
    if "in_chart" in patch:
        row["in_chart"] = 1 if patch["in_chart"] else 0
    if "pod_row" in patch:
        v = patch["pod_row"]
        if v in (None, "", 0, "0"):
            row["pod_row"] = None
        else:
            allowed = {o["n"] for o in statements_pod.row_options(number[:3])["options"]}
            if int(v) not in allowed:
                raise ValueError(f"Riadok {v} tlačivo Úč POD pre účet {number[:3]} nepripúšťa (možné: {sorted(allowed)})")
            row["pod_row"] = int(v)
    if row:
        sets = ", ".join(f"{k}=?" for k in row)
        db.run(f"UPDATE accounts SET {sets} WHERE company_id=? AND number=?", (*row.values(), company_id, number))


def delete(company_id: int, number: str) -> None:
    if _usage(company_id).get(number):
        raise ValueError(f"Na účte {number} sú zápisy v denníku - nedá sa zmazať")
    if "." not in number:
        if number in osnova():
            raise ValueError("Účet rámcovej osnovy sa nemaže - dá sa len vyradiť z rozvrhu")
        if db.one("SELECT 1 FROM accounts WHERE company_id=? AND number LIKE ?", (company_id, number + ".%")):
            raise ValueError("Účet má analytiky - najprv zmaž tie")
    db.run("DELETE FROM accounts WHERE company_id=? AND number=?", (company_id, number))


def xlsx(company: dict, year: int) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    ws = wb.active
    ws.title = "Účtový rozvrh"
    ws.append([f"Účtový rozvrh na účtovné obdobie {year}"])
    ws.append([company["name"], None, f"IČO {company.get('ico') or ''}"])
    ws.append([])
    ws.append(["Účet", "Názov", "Druh", "Riadok Úč POD", "Poznámka"])
    for c in ws[1] + ws[4]:
        c.font = Font(bold=True)
    for a in listing(company["id"], year):
        ws.append([a["number"], a["name"], a["kind"], a["pod_row"], a["note"]])
        if not a["analytic"]:
            ws.cell(ws.max_row, 1).font = ws.cell(ws.max_row, 2).font = Font(bold=True)
    ws.column_dimensions["A"].width, ws.column_dimensions["B"].width, ws.column_dimensions["C"].width = 12, 70, 24
    ws.column_dimensions["D"].width, ws.column_dimensions["E"].width = 14, 40
    buf = io.BytesIO()
    from .exports import defuse
    defuse(wb).save(buf)
    return buf.getvalue()
