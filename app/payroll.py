"""Mzdy z programu MRP Mzdy a personalistika: zaúčtovanie z exportu do podvojného účtovníctva (Výstupy - Export do PÚ,
súbor map_puNNNN.dbf).

Súbor je dBase III v kódovaní CP852. Riadok = položka mzdového číselníka jedného zamestnanca, pri odvodoch zamestnávateľa
riadok firmy (FIRMA = T), s účtami Má dať a Dal podľa vzorových účtov nastavených v MRP. Položka bez vzorového účtu sa do
exportu nedostane vôbec, preto import kontroluje, či súbor obsahuje aj odvody zamestnávateľa.

Z jedného súboru vznikne jeden mzdový doklad (MZ) k poslednému dňu mesiaca ako návrh: riadky sú spočítané po položkách
(alebo po zamestnancoch), účet 336 bez analytiky sa rozdelí na 336.1 Sociálna poisťovňa a 336.2 zdravotné poisťovne,
tak ako ich účtuje párovanie bankového výpisu.
"""
from __future__ import annotations

import calendar
import hashlib
import json
import re
import struct

from . import db, ledger
from .ledger import r2

NEEDED = ("ROK", "MESIAC", "POLOZKA", "NAZOV", "HODNOTA", "MADSYN", "DALSYN")
HEALTH_ITEMS = {217, 705, 803, 804, 805}        # zdravotné poisťovne a ročné zúčtovanie zdravotného poistenia; ostatné na 336 ide Sociálnej poisťovni
# syntetické účty, na ktoré mzdy bežne účtujú; iný účet vo vzorových účtoch MRP je skôr preklep (napr. číslo položky namiesto účtu)
USUAL = {"211", "221", "331", "333", "335", "336", "342", "366", "379", "472", "479", "521", "522", "523", "524", "525", "526", "527", "528"}
SP, ZP = "336.1", "336.2"


def is_mrp(data: bytes) -> bool:
    return len(data) > 64 and data[0] in (0x03, 0x83, 0x30, 0xF5) and b"POLOZKA" in data[:2000] and b"MADSYN" in data[:2000]


def parse_dbf(raw: bytes) -> list[dict]:
    """Riadky súboru dBase III ako slovníky (názov poľa -> text); zmazané záznamy sa vynechajú."""
    try:
        n, hlen, rlen = struct.unpack("<IHH", raw[4:12])
        enc = "cp1250" if raw[29] == 0xC8 else "cp852"         # MRP zapisuje CP852 (jazykový kód 0x87)
        fields, o = [], 32
        while raw[o] != 0x0D:
            fields.append((raw[o:o + 11].split(b"\0")[0].decode("ascii"), raw[o + 16]))
            o += 32
        if not fields or 1 + sum(w for _, w in fields) != rlen or hlen + n * rlen > len(raw) + 1:
            raise ValueError
        rows = []
        for i in range(n):
            rec, p, row = raw[hlen + i * rlen: hlen + (i + 1) * rlen], 1, {}
            for name, w in fields:
                row[name] = rec[p:p + w].decode(enc, "replace").strip()
                p += w
            if rec[:1] != b"*":
                rows.append(row)
        return rows
    except (ValueError, IndexError, struct.error, UnicodeDecodeError):
        raise ValueError("Súbor sa nedá prečítať ako export MRP (dBase .dbf)")


def _acct(syn: str, anal: str, health: bool) -> str:
    if not re.fullmatch(r"\d{3}", syn or ""):
        return ""
    if anal and anal.strip("0"):
        return f"{syn}.{anal}"
    return (ZP if health else SP) if syn == "336" else syn


def _nice(name: str) -> str:
    s = " ".join((name or "").split()).lower()
    s = re.sub(r"\b(zp|rzzp|dds|sp)\b", lambda m: m.group(1).upper(), s)
    return s[:1].upper() + s[1:]


def _n(x: float) -> str:
    return f"{x:,.2f}".replace(",", " ").replace(".", ",")


def read_mrp(raw: bytes, by_employee: bool = False) -> dict:
    """Prečíta export a vráti {period, label, date, entries, employees, net, sp, zp, tax, cost, warnings}. Chyba = ValueError."""
    rows = parse_dbf(raw)
    if not rows or any(k not in rows[0] for k in NEEDED):
        raise ValueError("Súbor nie je export zaúčtovania miezd z MRP (Výstupy - Export do PÚ, súbor map_pu*.dbf)")
    periods = {(r["ROK"], r["MESIAC"]) for r in rows}
    if len(periods) != 1:
        raise ValueError("Export z MRP obsahuje viac mesiacov - exportuj každý mesiac samostatne")
    year, month = (int(x) for x in periods.pop())
    if not 1 <= month <= 12:
        raise ValueError("Export z MRP nemá platný mesiac")
    if any((r.get("KOD_MENY") or "EUR").upper() != "EUR" for r in rows):
        raise ValueError("Export z MRP je v inej mene ako EUR - mzdy v cudzej mene nie sú riešené")
    errors, warn, groups, employees, odd = [], [], {}, set(), {}
    for r in rows:
        code, name = int(r["POLOZKA"] or 0), r["NAZOV"]
        health = code in HEALTH_ITEMS or bool(re.search(r"ZDRAV|\bZP\b|RZZP", name.upper()))
        md, d = _acct(r["MADSYN"], r.get("MADANAL", ""), health), _acct(r["DALSYN"], r.get("DALANAL", ""), health)
        amount = float(r["HODNOTA"]) if re.fullmatch(r"-?\d+\.\d+", r["HODNOTA"]) else ledger.to_num(r["HODNOTA"])      # číslo z dBase má vždy desatinnú bodku
        if not md or not d:
            errors.append(f"{code} {_nice(name)}")
            continue
        if not amount:
            continue
        firm = (r.get("FIRMA") or "").upper() in ("T", "Y")
        if not firm:
            employees.add(r.get("ID_ZAMEST") or r.get("OSCISLO") or f"{r.get('PRIEZVISKO')} {r.get('MENO')}")
        for a in (md, d):
            if a[:3] not in USUAL:
                odd.setdefault(f"{code} {_nice(name)}", a[:3])
        who = " ".join(x for x in (r.get("PRIEZVISKO"), r.get("MENO")) if x) if by_employee and not firm else ""
        key = (firm, code, name, md, d, r.get("STREDISKO") or "", who)
        groups[key] = r2(groups.get(key, 0) + amount)
    if errors:
        raise ValueError("Export z MRP má položky bez účtu Má dať alebo Dal: " + ", ".join(sorted(set(errors))[:10]) + " - doplň vzorové účty v MRP")
    entries, tot = [], {"c331": 0.0, "d331": 0.0, "sp": 0.0, "zp": 0.0, "tax": 0.0, "cost": 0.0}
    for (firm, code, name, md, d, center, who), amount in sorted(groups.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][6], kv[0][5])):
        if not amount:
            continue
        text = _nice(name) + (" - zamestnávateľ" if firm else " - zamestnanci" if not who and "336" in (md[:3], d[:3]) else "") + (f" - {who}" if who else "")
        entries.append({"text": text, "md": md, "d": d, "amount": amount, "center": center or None})
        for side, sign in ((d, 1), (md, -1)):
            if side[:3] == "331":
                tot["c331" if sign == 1 else "d331"] = r2(tot["c331" if sign == 1 else "d331"] + amount)
            k = "sp" if side == SP else "zp" if side == ZP else "tax" if side[:3] == "342" else None
            if k:
                tot[k] = r2(tot[k] + sign * amount)
        if md[:1] == "5":
            tot["cost"] = r2(tot["cost"] + amount)
    if not entries:
        raise ValueError("Export z MRP neobsahuje žiadnu sumu na zaúčtovanie")
    net = r2(tot["c331"] - tot["d331"])
    ins = lambda firm: {k[1] for k, v in groups.items() if v and k[0] == firm and "336" in (k[3][:3], k[4][:3])}
    only_employee = sorted(ins(False) - ins(True) - {217, 705})        # ročné zúčtovanie zdravotného poistenia zamestnanca nemá podiel firmy
    if only_employee and not ins(True):
        warn.append("V exporte nie sú odvody zamestnávateľa (524 / 336): položky poistného nemajú v MRP nastavený vzorový účet pre organizáciu - doplň ich v MRP a exportuj znova, alebo dopíš riadky do dokladu ručne")
    elif only_employee:
        warn.append(f"Pri položkách {', '.join(str(c) for c in only_employee)} je v exporte len poistné zamestnancov, nie zamestnávateľa - over vzorové účty pre organizáciu v MRP")
    for item, a in sorted(odd.items()):
        warn.append(f"Položka {item} sa účtuje na účet {a}, ktorý nie je mzdový - over vzorový účet v MRP")
    if net < 0:
        warn.append(f"Účet 331 vychádza záporne ({_n(net)}): zrážky sú vyššie ako mzdy - v exporte zrejme chýba položka mzdy bez vzorového účtu")
    return {"period": f"{year}-{month:02d}", "label": f"{month:02d}/{year}", "date": f"{year}-{month:02d}-{calendar.monthrange(year, month)[1]:02d}",
            "entries": entries, "employees": len(employees), "wages": tot["c331"], "net": net, "sp": tot["sp"], "zp": tot["zp"], "tax": tot["tax"],
            "cost": tot["cost"], "warnings": warn, "by_employee": bool(by_employee)}


def import_mrp(company: dict, raw: bytes, actor: str = "user", by_employee: bool = False, store=None) -> int:
    """Založí mzdový doklad (návrh) z exportu MRP a vráti jeho id. Ten istý mesiac sa druhýkrát nenačíta.
    store je funkcia, ktorá uloží súbor a vráti jeho údaje pre doklad; volá sa až po kontrolách."""
    cid = company["id"]
    p = read_mrp(raw, by_employee)
    for d in db.q("SELECT number, meta FROM documents WHERE company_id=? AND kind='MZ' AND meta LIKE '%\"payroll\"%'", (cid,)):
        if (json.loads(d["meta"]).get("payroll") or {}).get("period") == p["period"]:
            raise ValueError(f"Mzdy za {p['label']} z MRP už sú v programe ako doklad {d['number']} - pred novým importom ho zmaž (zaúčtovaný najprv vráť do návrhu)")
    entries = []
    for e in p.pop("entries"):
        code = e.pop("center")
        if code:
            c = db.one("SELECT id FROM centers WHERE company_id=? AND code=?", (cid, code))
            e["center_id"] = c["id"] if c else db.insert("centers", {"company_id": cid, "code": code, "name": code, "kind": "stredisko"})
        entries.append(e)
    note = (f"MRP mzdy {p['label']}: zamestnanci {p['employees']}, k výplate {_n(p['net'])} (účet 331), Sociálna poisťovňa {_n(p['sp'])}, "
            f"zdravotné poisťovne {_n(p['zp'])}, daň {_n(p['tax'])}, náklady {_n(p['cost'])}" + "".join(f". {w}" for w in p["warnings"]))
    did = ledger.create_document(cid, {**(store() if store else {}), "kind": "MZ", "date_issue": p["date"], "date_tax": p["date"], "text": f"Mzdy {p['label']}",
                                       "total": p["wages"], "source": "import", "status": "proposed", "ai_note": note,
                                       "meta": {"payroll": {**p, "source": "mrp", "sha": hashlib.sha256(raw).hexdigest()}}}, actor)
    ledger.post_document(cid, did, entries, "draft", actor)
    return did
