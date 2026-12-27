"""Vozidlá a ich daňový režim: rozsah odpočítania DPH (§ 85n ZDPH) a daňovo uznaný podiel nákladov (§ 19 ods. 2 písm. l), t) ZDP).

Režim sa nastavuje na vozidle, lebo sa líši auto od auta: s evidenciou jázd plný odpočet, bez nej 50 % DPH a paušál 80 %.
Riadok dokladu alebo splátka nájmu s vozidlom sa pri zaúčtovaní rozdelí: základ do nákladov (nedaňová časť ako PP),
odpočítaná DPH na 343 a neodpočítaná DPH do nákladov ako samostatný riadok (vat_part N), aby kontrolný výkaz
ukázal celú daň z dokladu a len odpočítanú časť ako odpočet.
"""
from __future__ import annotations

import datetime as dt
import re

from . import db
from .ledger import r2

FIELDS = ("plate", "name", "vat_pct", "tax_pct", "nd_vat_tax", "fuel_account", "asset_id", "note",
          "dmv_cat", "dmv_first_reg", "dmv_fuel", "dmv_ccm", "dmv_kw", "dmv_weight", "dmv_axles", "dmv_body", "dmv_air", "dmv_from", "dmv_to",
          "dmv_pism", "dmv_exempt", "dmv_combined")
# osobné auto z dokladu, ktoré v evidencii ešte nie je (cars.mark): odpočet DPH 50 % podľa § 85n; nedaňový podiel nákladov sa bez evidencie nenavrhuje
UNLISTED = {"id": None, "vat_pct": 50, "tax_pct": 100, "nd_vat_tax": 1, "fuel_account": "501"}
DMV_CATS = ("L1e", "L2e", "L3e", "L4e", "L5e", "L6e", "L7e", "M1", "M2", "M3", "N1", "N2", "N3", "O1", "O2", "O3", "O4")


def _plate(s) -> str:
    return re.sub(r"[\s-]", "", str(s or "")).upper()


def get(company_id: int, ref) -> dict:
    """Vozidlo podľa id alebo EČV."""
    v = None
    if isinstance(ref, int) or str(ref).isdigit():
        v = db.one("SELECT * FROM vehicles WHERE company_id=? AND id=?", (company_id, int(ref)))
    v = v or db.one("SELECT * FROM vehicles WHERE company_id=? AND plate=?", (company_id, _plate(ref)))
    if not v:
        raise ValueError(f"Vozidlo {ref} nie je v evidencii vozidiel")
    return v


def _clean(data: dict) -> dict:
    row = {k: data[k] for k in FIELDS if k in data}
    if "plate" in row:
        row["plate"] = _plate(row["plate"])
        if not row["plate"]:
            raise ValueError("Vozidlo potrebuje EČV")
    for k in ("vat_pct", "tax_pct"):
        if k in row:
            row[k] = float(row[k] if row[k] not in (None, "") else 100)
            if not 0 <= row[k] <= 100:
                raise ValueError("Podiel musí byť medzi 0 a 100 %")
    if "nd_vat_tax" in row:
        row["nd_vat_tax"] = 1 if row["nd_vat_tax"] in (1, True, "1") else 0
    if "asset_id" in row:
        row["asset_id"] = int(row["asset_id"]) if row["asset_id"] not in (None, "") else None
    if "fuel_account" in row:
        row["fuel_account"] = re.sub(r"^(\d{3})\.0*$", r"\1", (row["fuel_account"] or "501").strip())
    if "dmv_cat" in row:
        row["dmv_cat"] = (row["dmv_cat"] or "").strip() or None
        if row["dmv_cat"] and row["dmv_cat"] not in DMV_CATS:
            raise ValueError("Kategória vozidla musí byť jedna z: " + ", ".join(DMV_CATS))
    for k in ("dmv_first_reg", "dmv_from", "dmv_to"):
        if k in row:
            row[k] = row[k] or None
            if row[k]:
                dt.date.fromisoformat(row[k])
    for k in ("dmv_ccm", "dmv_kw", "dmv_weight"):
        if k in row:
            row[k] = float(str(row[k]).replace(",", ".")) if row[k] not in (None, "") else None
    if "dmv_axles" in row:
        row["dmv_axles"] = int(row["dmv_axles"]) if row["dmv_axles"] not in (None, "") else None
    for k in ("dmv_air", "dmv_combined"):
        if k in row:
            row[k] = 1 if row[k] in (1, True, "1") else 0
    for k, allowed in (("dmv_fuel", ("std", "el", "hyb", "gas", "h2")), ("dmv_body", ("", "BA", "BB", "BC", "BD")), ("dmv_pism", ("a", "b", "c", "d", "e")),
                       ("dmv_exempt", ("", "b", "c", "d"))):
        if k in row:
            row[k] = (row[k] or allowed[0]).strip()
            if row[k] not in allowed:
                raise ValueError(f"Nepovolená hodnota {k}: {row[k]}")
    return row


def create(company_id: int, data: dict) -> dict:
    row = _clean({"vat_pct": 50, "tax_pct": 80, "fuel_account": "501", **data})
    if db.one("SELECT 1 AS x FROM vehicles WHERE company_id=? AND plate=?", (company_id, row["plate"])):
        raise ValueError(f"Vozidlo {row['plate']} už v evidencii je")
    return get(company_id, db.insert("vehicles", {**row, "company_id": company_id}))


def update(company_id: int, vid: int, data: dict) -> dict:
    get(company_id, vid)
    row = _clean(data)
    if row:
        db.update("vehicles", vid, row)
    return get(company_id, vid)


def delete(company_id: int, vid: int) -> None:
    get(company_id, vid)
    if db.one("SELECT 1 AS x FROM entries WHERE company_id=? AND vehicle_id=?", (company_id, vid)):
        raise ValueError("Na vozidlo sú zaúčtované doklady - nedá sa zmazať")
    db.run("DELETE FROM vehicles WHERE id=?", (vid,))


def split(v: dict, base: float, vat: float, account: str) -> dict:
    """Rozdelenie jedného nákladu vozidla: odpočítaná a neodpočítaná DPH, pripočítateľná položka zo základu a z neodpočítanej
    DPH a riadok priznania. Pri majetkovom účte (obstaranie vozidla) sa PP netvorí - neodpočítaná DPH zvyšuje obstarávaciu cenu."""
    d, t = float(v["vat_pct"]) / 100, float(v["tax_pct"]) / 100
    deduct = r2(vat * d)
    nd = r2(vat - deduct)
    cost = account[:1] == "5"
    pp_base = r2(base * (1 - t)) if cost else 0.0
    pp_nd = (r2(nd * (1 - t)) if v.get("nd_vat_tax") else nd) if cost else 0.0
    row = "A3" if account[:3] == (v.get("fuel_account") or "501")[:3] else "A15"
    return {"deduct": deduct, "nd": nd, "pp_base": pp_base, "pp_nd": pp_nd, "row": row}


def journal_rows(company: dict, e: dict) -> list[dict]:
    """Riadok zapísaný priamo v denníku s vozidlom a bez označenia Z/D sa berie ako základ nákladu: doplní sa mu PP a riadok
    priznania a vrátia sa ďalšie riadky na doúčtovanie - odpočítaná DPH (343) a neodpočítaná DPH (do nákladov, vat_part N).
    Riadok s vyplneným Z/D sa nemení, vozidlo je na ňom len označenie."""
    from .ledger import vat_code
    if not e.get("vehicle_id") or e.get("vat_part"):
        return []
    v = get(company["id"], e["vehicle_id"])
    acct, counter = e["md"], e["d"]
    if acct[:1] not in "05":                 # náklad alebo obstaranie majetku na strane MD, inak len označenie
        return []
    code = vat_code(e.get("vat_code")) if company.get("vat_payer") and e.get("vat_code") else None
    base = r2(e["amount"])
    if not code or code["side"] != "in":
        if not code and not e.get("pp"):
            sp = split(v, base, 0, acct)
            e["pp"], e["dppo_row"] = sp["pp_base"], (sp["row"] if sp["pp_base"] else None)
        return []
    sp = split(v, base, r2(base * (code["rate"] or 0) / 100), acct)
    e["vat_part"], e["pp"], e["dppo_row"] = "Z", sp["pp_base"], (sp["row"] if sp["pp_base"] else None)
    common = {k: e.get(k) for k in ("date", "doc_id", "partner_id", "center_id", "project_id", "ref", "status", "vehicle_id")}
    text = e.get("text") or ""
    extra = []
    if sp["deduct"]:
        extra.append({**common, "md": "343", "d": counter, "amount": sp["deduct"], "vat_code": code["code"], "vat_part": "D", "text": f"DPH {code['rate']:g} % - {text}"[:200]})
    if sp["nd"]:
        extra.append({**common, "md": acct, "d": counter, "amount": sp["nd"], "vat_code": code["code"], "vat_part": "N", "pp": sp["pp_nd"],
                      "dppo_row": sp["row"] if sp["pp_nd"] else None, "text": f"Neodpočítaná DPH - {text}"[:200]})
    return extra


def listing(company_id: int, year: int) -> list[dict]:
    """Vozidlá s nákladmi roka: náklady spolu, z toho nedaňové (PP), odpočítaná a neodpočítaná DPH."""
    out = []
    for v in db.q("SELECT * FROM vehicles WHERE company_id=? ORDER BY plate", (company_id,)):
        s = db.one("""SELECT COALESCE(SUM(CASE WHEN md LIKE '5%' THEN amount ELSE 0 END), 0) AS cost, COALESCE(SUM(pp), 0) AS pp,
                             COALESCE(SUM(CASE WHEN vat_part='N' THEN amount ELSE 0 END), 0) AS nd, COUNT(DISTINCT doc_id) AS docs
                      FROM entries WHERE company_id=? AND vehicle_id=? AND status='posted' AND date BETWEEN ? AND ?""",
                   (company_id, v["id"], f"{year}-01-01", f"{year}-12-31"))
        ded = db.one("""SELECT COALESCE(SUM(t.amount), 0) AS s FROM entries t WHERE t.company_id=? AND t.status='posted' AND t.vat_part='D' AND t.md LIKE '343%'
                        AND t.date BETWEEN ? AND ? AND t.doc_id IN (SELECT doc_id FROM entries WHERE company_id=? AND vehicle_id=?)
                        AND t.vehicle_id=?""", (company_id, f"{year}-01-01", f"{year}-12-31", company_id, v["id"], v["id"]))["s"]
        asset = db.one("SELECT id, inv_no, name, cost, tax_cost, tax_share FROM assets WHERE id=?", (v["asset_id"],)) if v.get("asset_id") else None
        warn = ""
        if asset and float(asset["tax_share"] if asset["tax_share"] is not None else 100) != float(v["tax_pct"]):
            warn = f"karta majetku má uznaný podiel {asset['tax_share']:g} %, vozidlo {v['tax_pct']:g} %"
        out.append({**v, "cost": r2(s["cost"]), "pp": r2(s["pp"]), "vat_nd": r2(s["nd"]), "vat_deducted": r2(ded), "docs": s["docs"], "asset": asset, "warning": warn})
    return out
