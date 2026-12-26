"""Prepojenie na Odoo: preberanie faktúr prijatých cez Peppol.

Odoo (verzia 19 a novšia, modul account_peppol, pre Slovensko l10n_sk_peppol) robí prístupový bod:
firma sa v ňom zaregistruje do siete Peppol a doručené faktúry v ňom čakajú ako dodávateľské faktúry
s priloženým pôvodným XML. Program si cez JSON-2 API Odoo (POST /json/2/<model>/<metóda>, hlavička
Authorization: bearer <API kľúč>) prevezme to pôvodné XML a spracuje ho rovnako ako XML nahraté ručne.
V Odoo sa nič nemení ani neúčtuje - číta sa len zoznam faktúr a ich prílohy.
"""
import base64
import json
import urllib.error
import urllib.request

from . import db, engine, peppol

TIMEOUT = 30
STATES = {"not_registered": "neregistrovaná", "sender": "len odosielanie", "smp_registration": "registrácia na príjem prebieha",
          "receiver": "odosielanie aj príjem", "rejected": "registrácia zamietnutá"}


class OdooError(Exception):
    pass


def link(cid: int) -> dict | None:
    return db.one("SELECT * FROM odoo_links WHERE company_id=?", (cid,))


def public(l: dict | None) -> dict:
    """Stav prepojenia bez API kľúča - kľúč sa z programu von nedostane."""
    if not l:
        return {"configured": False}
    return {"configured": True, "url": l["url"], "db": l["db"], "has_key": bool(l["api_key"]),
            "odoo_company_id": l["odoo_company_id"], "odoo_company": l["odoo_company"],
            "peppol_state": l["peppol_state"], "peppol_state_text": STATES.get(l["peppol_state"] or "", l["peppol_state"]),
            "last_pull": l["last_pull"]}


def save(cid: int, data: dict) -> dict:
    url = (data.get("url") or "").strip().rstrip("/")
    name = (data.get("db") or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        raise ValueError("Adresa Odoo musí začínať http:// alebo https://")
    if url.lower().startswith("http://") and not engine._is_local(url):
        raise ValueError("Mimo vlastnej siete musí byť adresa https:// - inak by kľúč a údaje išli nešifrované")
    if not name:
        raise ValueError("Chýba názov databázy Odoo")
    old = link(cid)
    key = (data.get("api_key") or "").strip() or (old or {}).get("api_key")      # prázdne pole = kľúč ostáva
    same = bool(old) and old["url"] == url and old["db"] == name
    db.run("INSERT OR REPLACE INTO odoo_links(company_id,url,db,api_key,odoo_company_id,odoo_company,peppol_state,last_pull) VALUES (?,?,?,?,?,?,?,?)",
           (cid, url, name, key, old["odoo_company_id"] if same else None, old["odoo_company"] if same else None,
            old["peppol_state"] if same else None, old["last_pull"] if same else None))
    return link(cid)


def call(l: dict, model: str, method: str, **kw):
    if not l.get("api_key"):
        raise OdooError("Chýba API kľúč Odoo")
    req = urllib.request.Request(f"{l['url']}/json/2/{model}/{method}", data=json.dumps(kw).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": "bearer " + l["api_key"],
                                          "X-Odoo-Database": l["db"], "User-Agent": "opendennik"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            msg = (json.loads(e.read()[:4000]) or {}).get("message") or e.reason
        except Exception:
            msg = e.reason
        if e.code in (401, 403):
            raise OdooError("Odoo odmietlo API kľúč alebo používateľ kľúča nemá práva na fakturáciu")
        if e.code == 404:
            raise OdooError("Odoo na tejto adrese nepozná JSON-2 API (treba verziu 19 alebo novšiu) alebo databáza neexistuje")
        raise OdooError(f"Odoo vrátilo chybu {e.code}: {msg}")
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise OdooError("Odoo je na zadanej adrese nedostupné")


def companies(l: dict) -> list[dict]:
    rows = call(l, "res.company", "search_read", domain=[],
                fields=["name", "vat", "peppol_eas", "peppol_endpoint", "account_peppol_proxy_state"])
    return [{"id": r["id"], "name": r["name"], "vat": r.get("vat") or None, "peppol_eas": r.get("peppol_eas") or None,
             "peppol_endpoint": r.get("peppol_endpoint") or None, "peppol_state": r.get("account_peppol_proxy_state") or None,
             "peppol_state_text": STATES.get(r.get("account_peppol_proxy_state") or "", r.get("account_peppol_proxy_state"))}
            for r in rows or []]


def _digits(s) -> str:
    return "".join(ch for ch in str(s or "") if ch.isdigit())


def check(cid: int, company: dict, odoo_company_id: int | None = None) -> dict:
    """Overí spojenie a nájde v Odoo firmu podľa DIČ (identifikátor Peppol 0245) alebo IČ DPH; jednoznačnú zhodu uloží."""
    l = link(cid)
    if not l:
        raise OdooError("Prepojenie na Odoo nie je nastavené")
    rows = companies(l)
    mine = {x for x in (_digits(company.get("dic")), _digits(company.get("ic_dph"))) if x}
    hit = [r for r in rows if r["id"] == odoo_company_id] if odoo_company_id else \
          [r for r in rows if mine & {_digits(r["peppol_endpoint"]), _digits(r["vat"])}]
    with db.writing():
        if len(hit) == 1:
            db.run("UPDATE odoo_links SET odoo_company_id=?, odoo_company=?, peppol_state=? WHERE company_id=?",
                   (hit[0]["id"], hit[0]["name"], hit[0]["peppol_state"], cid))
        elif not odoo_company_id:
            db.run("UPDATE odoo_links SET odoo_company_id=NULL, odoo_company=NULL, peppol_state=NULL WHERE company_id=?", (cid,))
        return {**public(link(cid)), "companies": rows, "matched": len(hit) == 1}


def received(l: dict, limit: int = 300) -> list[dict]:
    """Dodávateľské faktúry a dobropisy, ktoré do Odoo prišli cez Peppol, najnovšie prvé."""
    ocid = l["odoo_company_id"]
    return call(l, "account.move", "search_read",
                domain=[["peppol_message_uuid", "!=", False], ["move_type", "in", ["in_invoice", "in_refund"]], ["company_id", "=", ocid]],
                fields=["name", "ref", "move_type", "peppol_message_uuid", "peppol_move_state", "invoice_date", "amount_total", "state"],
                order="id desc", limit=limit, context={"allowed_company_ids": [ocid]}) or []


def xml_files(l: dict, move_ids: list[int]) -> dict[int, tuple[str, bytes]]:
    """Pôvodné XML faktúry ku každému dokladu. Daňový dátový dokument (TDD) a iné XML prílohy sa preskočia."""
    if not move_ids:
        return {}
    atts = call(l, "ir.attachment", "search_read",
                domain=[["res_model", "=", "account.move"], ["res_id", "in", move_ids], ["mimetype", "in", ["application/xml", "text/xml", "text/plain"]]],
                fields=["res_id", "name", "datas"], order="id", context={"allowed_company_ids": [l["odoo_company_id"]]}) or []
    out: dict[int, tuple[str, bytes]] = {}
    for a in atts:
        if a["res_id"] in out or not a.get("datas"):
            continue
        try:
            data = base64.b64decode(a["datas"])
            if not peppol.is_ubl(data):
                continue
            peppol.parse(data)                       # len faktúra alebo dobropis v UBL
        except Exception:
            continue
        out[a["res_id"]] = (a.get("name") or f"peppol_{a['res_id']}.xml", data)
    return out
