"""Čitateľná podoba príloh, ktoré prehliadač sám nezobrazí: elektronická faktúra (UBL / Peppol XML), bankový výpis camt.053,
Word a Excel. Nič nezapisuje; obrazovka z výsledku kreslí hárok, ktorý vyzerá ako doklad (docSheet v app.js).

  kind = invoice    faktúra alebo dobropis: strany, dátumy, riadky, rozpis DPH, sumy, vložené prílohy (PDF od dodávateľa)
  kind = statement  bankový výpis: účet, obdobie, stavy a pohyby
  kind = sheet      Word a Excel ako riadky textu a tabuliek
  kind = text       ostatné textové súbory a XML, ktoré program nepozná: zdroj s odsadením
  kind = none       niet čo ukázať (súbor chýba, alebo ho prehliadač ukáže sám: PDF, obrázok)
"""
from __future__ import annotations

import base64
import binascii
import re
import xml.etree.ElementTree as ET
from xml.dom import minidom
from xml.parsers.expat import ExpatError

from . import bank, peppol, reader

NS = peppol.NS
SOURCE_MAX = 400_000        # najviac znakov zdroja na obrazovke
EMBED_MAX = 25 * 1024 * 1024
INLINE = ("application/pdf", "image/png", "image/jpeg")
MEANS = {"10": "hotovosť", "30": "prevod", "31": "prevod", "42": "prevod", "48": "platobná karta", "49": "inkaso", "54": "platobná karta", "55": "platobná karta",
         "57": "trvalý príkaz", "58": "SEPA prevod", "59": "SEPA inkaso", "97": "zápočet"}


def _is_camt(data: bytes) -> bool:
    return b"camt.05" in data[:3000] or b"BkToCstmrStmt" in data[:3000]


def is_xml(data: bytes) -> bool:
    return data[:400].lstrip(b"\xef\xbb\xbf \t\r\n")[:1] == b"<"


def source(data: bytes) -> str:
    """Zdroj XML s odsadením; vložené súbory (base64) sú nahradené veľkosťou, inak by zaplnili obrazovku."""
    text = data.decode("utf-8", "replace")
    if is_xml(data):
        try:
            doc = minidom.parseString(data)         # minidom drží pôvodné predpony; ET by ich musel registrovať pre celý program

            def tidy(node):
                for n in list(node.childNodes):
                    if n.nodeType == n.TEXT_NODE:
                        if not n.data.strip():
                            node.removeChild(n)
                        elif len(n.data) > 2000 and re.fullmatch(r"[A-Za-z0-9+/=\s]+", n.data):
                            n.data = f"[vložený súbor, {len(n.data) * 3 // 4 // 1024} kB]"
                    else:
                        tidy(n)
            tidy(doc.documentElement)
            text = doc.documentElement.toprettyxml(indent="  ")
        except (ExpatError, RecursionError):
            pass
    return text[:SOURCE_MAX] + ("\n..." if len(text) > SOURCE_MAX else "")


def embedded(data: bytes) -> list[dict]:
    """Súbory vložené do elektronickej faktúry (AdditionalDocumentReference): názov, typ, veľkosť a obsah."""
    out = []
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return out
    for ref in root.findall("cac:AdditionalDocumentReference", NS):
        b = ref.find("cac:Attachment/cbc:EmbeddedDocumentBinaryObject", NS)
        if b is None or not (b.text or "").strip():
            continue
        try:
            blob = base64.b64decode(re.sub(r"\s", "", b.text), validate=True)
        except (binascii.Error, ValueError):
            continue
        if not blob or len(blob) > EMBED_MAX:
            continue
        # typ podľa obsahu, nie podľa toho, čo o sebe súbor tvrdí: v okne sa otvorí len skutočné PDF a obrázok
        mime = mime_of(blob) or "application/octet-stream"
        name = b.get("filename") or (peppol._t(ref, "cbc:ID") or "priloha") + (".pdf" if mime == "application/pdf" else "")
        out.append({"name": name, "mime": mime, "bytes": len(blob), "data": blob, "about": peppol._t(ref, "cbc:DocumentDescription")})
    return out


def _invoice(data: bytes) -> dict:
    inv = peppol.parse(data)
    root = ET.fromstring(data)
    sign = -1 if inv["type"] == "credit_note" else 1
    t, f = peppol._t, peppol._f
    pm = root.find("cac:PaymentMeans", NS)
    code = t(pm, "cbc:PaymentMeansCode")
    period = root.find("cac:InvoicePeriod", NS)
    allow = [{"charge": (x.findtext("cbc:ChargeIndicator", "", NS) or "").strip().lower() == "true", "reason": t(x, "cbc:AllowanceChargeReason"),
              "amount": sign * f(x, "cbc:Amount")} for x in root.findall("cac:AllowanceCharge", NS)]
    unit = lambda ln: next((q.get("unitCode") for q in (ln.find("cbc:InvoicedQuantity", NS), ln.find("cbc:CreditedQuantity", NS)) if q is not None), None)
    raw = root.findall("cac:InvoiceLine", NS) or root.findall("cac:CreditNoteLine", NS)
    lines = [{**ln, "unit": unit(x), "note": t(x, "cbc:Note"), "code": t(x, "cac:Item/cac:SellersItemIdentification/cbc:ID")} for ln, x in zip(inv["lines"], raw)]
    return {"kind": "invoice", **{k: v for k, v in inv.items() if k != "lines"}, "lines": lines, "allowances": allow,
            "means": MEANS.get(code or "", code), "bic": t(pm, "cac:PayeeFinancialAccount/cac:FinancialInstitutionBranch/cbc:ID"),
            "terms": t(root, "cac:PaymentTerms/cbc:Note"), "period": [t(period, "cbc:StartDate"), t(period, "cbc:EndDate")] if period is not None else None,
            "with_vat": sign * f(root, "cac:LegalMonetaryTotal/cbc:TaxInclusiveAmount"), "rounding": sign * f(root, "cac:LegalMonetaryTotal/cbc:PayableRoundingAmount"),
            "contract": t(root, "cac:ContractDocumentReference/cbc:ID"), "files": [{k: v for k, v in x.items() if k != "data"} for x in embedded(data)]}


def _statement(data: bytes) -> dict:
    st = bank.parse_camt053(data)
    rows = [{k: e.get(k) for k in ("date", "amount", "name", "iban", "vs", "text")} for e in st.get("entries") or []]
    return {"kind": "statement", **{k: st.get(k) for k in ("iban", "number", "date_from", "date_to", "opening", "closing", "currency")}, "rows": rows,
            "income": round(sum(r["amount"] for r in rows if r["amount"] > 0), 2), "expense": round(-sum(r["amount"] for r in rows if r["amount"] < 0), 2)}


def _sheet(data: bytes, name: str) -> dict:
    blocks: list[dict] = []
    for ln in reader.office_text(data, name, limit=200_000).split("\n"):
        m = re.fullmatch(r"--- hárok (.*) ---", ln)
        cells = ln.split(" | ")
        if m:
            blocks.append({"title": m[1]})
        elif len(cells) > 1:
            if not blocks or "rows" not in blocks[-1]:
                blocks.append({"rows": []})
            blocks[-1]["rows"].append(cells)
        else:
            blocks.append({"text": ln})
    return {"kind": "sheet", "blocks": blocks}


def mime_of(head: bytes) -> str | None:
    """Typ podľa prvých bajtov súboru: len to, čo sa smie otvoriť v okne programu."""
    return "application/pdf" if head[:5] == b"%PDF-" else "image/png" if head[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg" if head[:3] == b"\xff\xd8\xff" else None


def view(data: bytes | None, name: str, mime: str | None = None) -> dict:
    """Podoba prílohy pre obrazovku. Súbor, ktorý sa nedá rozobrať, nie je chyba: ukáže sa jeho zdroj s dôvodom."""
    if data is None:
        return {"kind": "none"}
    if m := mime_of(data[:16]):         # súbor bez prípony: prehliadač ho ukáže sám
        return {"kind": "pdf" if m == "application/pdf" else "image"}
    why = None
    if is_xml(data):
        try:
            if peppol.is_ubl(data):
                return _invoice(data)
            if _is_camt(data):
                return _statement(data)
        except Exception as e:      # noqa: BLE001 - cudzí súbor: namiesto prázdneho okna sa ukáže zdroj
            why = str(e)
        return {"kind": "text", "text": source(data), "why": why}
    if data[:2] == b"PK":
        try:
            return _sheet(data, name)
        except Exception as e:      # noqa: BLE001
            return {"kind": "none", "why": str(e)}
    if (mime or "").startswith("text/") or name.lower().endswith((".txt", ".csv", ".json", ".gpc", ".sta")):
        return {"kind": "text", "text": data.decode("utf-8", "replace")[:SOURCE_MAX], "why": None}
    return {"kind": "none"}
