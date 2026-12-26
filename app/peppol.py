"""Štruktúrované faktúry: Peppol BIS Billing 3.0 (UBL 2.1, EN 16931) - čítanie aj zápis.

Čítanie berie Invoice aj CreditNote. Zápis generuje faktúru z vystaveného dokladu.
Identifikátor schémy účastníka (EndpointID schemeID) je parameter - pre SK ho treba
nastaviť podľa pravidiel slovenskej e-faktúry od 1. 1. 2027.
"""
from __future__ import annotations

import json

import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

NS = {"cbc": "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2",
      "cac": "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"}
CUSTOMIZATION = "urn:cen.eu:en16931:2017#compliant#urn:fdc:peppol.eu:2017:poacc:billing:3.0"
PROFILE = "urn:fdc:peppol.eu:2017:poacc:billing:01:1.0"


def _t(node, path):
    if node is None:
        return None
    x = node.find(path, NS)
    return x.text.strip() if x is not None and x.text else None


def _f(node, path):
    v = _t(node, path)
    return float(v) if v else 0.0


def _party(p) -> dict:
    if p is None:
        return {}
    vat = None
    for ts in p.findall("cac:PartyTaxScheme", NS):
        cid = _t(ts, "cbc:CompanyID")
        if cid and (_t(ts, "cac:TaxScheme/cbc:ID") or "VAT").upper() == "VAT":
            vat = cid
    ep = p.find("cbc:EndpointID", NS)
    return {"name": _t(p, "cac:PartyLegalEntity/cbc:RegistrationName") or _t(p, "cac:PartyName/cbc:Name"),
            "ico": _t(p, "cac:PartyLegalEntity/cbc:CompanyID"), "ic_dph": vat,
            "country": _t(p, "cac:PostalAddress/cac:Country/cbc:IdentificationCode"),
            "street": _t(p, "cac:PostalAddress/cbc:StreetName"), "city": _t(p, "cac:PostalAddress/cbc:CityName"),
            "zip": _t(p, "cac:PostalAddress/cbc:PostalZone"),
            "peppol_id": f"{ep.get('schemeID')}:{ep.text.strip()}" if ep is not None and ep.text else None}


def is_ubl(data: bytes) -> bool:
    head = data[:2000]
    return b"urn:oasis:names:specification:ubl:schema:xsd:" in head


def parse(data: bytes) -> dict:
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise ValueError("Súbor faktúry nie je platné XML (poškodený alebo neúplný súbor)")
    tag = root.tag.split("}")[-1]
    if tag == "TaxData":        # daňový dátový dokument, ktorý Odoo prikladá k odoslanej faktúre (hlásenie finančnej správe)
        raise ValueError("Toto je daňový dátový dokument (TDD) k faktúre, nie faktúra - nahraj XML samotnej faktúry")
    if tag not in ("Invoice", "CreditNote"):
        raise ValueError(f"Nepodporovaný UBL dokument: {tag}")
    credit = tag == "CreditNote"
    sign = -1 if credit else 1
    line_tag, qty_tag = ("cac:CreditNoteLine", "cbc:CreditedQuantity") if credit else ("cac:InvoiceLine", "cbc:InvoicedQuantity")
    lines = []
    for ln in root.findall(line_tag, NS):
        lines.append({"name": _t(ln, "cac:Item/cbc:Name"), "description": _t(ln, "cac:Item/cbc:Description"),
                      "qty": _f(ln, qty_tag), "price": _f(ln, "cac:Price/cbc:PriceAmount"),
                      "base": sign * _f(ln, "cbc:LineExtensionAmount"),
                      "tax_category": _t(ln, "cac:Item/cac:ClassifiedTaxCategory/cbc:ID"),
                      "rate": _f(ln, "cac:Item/cac:ClassifiedTaxCategory/cbc:Percent"),
                      "account_ref": _t(ln, "cbc:AccountingCost")})
    vat = [{"category": _t(st, "cac:TaxCategory/cbc:ID"), "rate": _f(st, "cac:TaxCategory/cbc:Percent"),
            "base": sign * _f(st, "cbc:TaxableAmount"), "vat": sign * _f(st, "cbc:TaxAmount"),
            "reason": _t(st, "cac:TaxCategory/cbc:TaxExemptionReason")}
           for st in root.findall("cac:TaxTotal/cac:TaxSubtotal", NS)]
    pm = root.find("cac:PaymentMeans", NS)
    return {
        "type": "credit_note" if credit else "invoice", "type_code": _t(root, "cbc:InvoiceTypeCode") or _t(root, "cbc:CreditNoteTypeCode"),
        "number": _t(root, "cbc:ID"), "date_issue": _t(root, "cbc:IssueDate"),
        "date_due": _t(root, "cbc:DueDate") or _t(pm, "cbc:PaymentDueDate"),
        "date_tax": _t(root, "cbc:TaxPointDate") or _t(root, "cac:Delivery/cbc:ActualDeliveryDate") or _t(root, "cbc:IssueDate"),
        "currency": _t(root, "cbc:DocumentCurrencyCode") or "EUR", "note": _t(root, "cbc:Note"),
        "buyer_reference": _t(root, "cbc:BuyerReference"), "order": _t(root, "cac:OrderReference/cbc:ID"),
        "billing_ref": _t(root, "cac:BillingReference/cac:InvoiceDocumentReference/cbc:ID"),
        "supplier": _party(root.find("cac:AccountingSupplierParty/cac:Party", NS)),
        "customer": _party(root.find("cac:AccountingCustomerParty/cac:Party", NS)),
        "vs": _t(pm, "cbc:PaymentID"), "iban": _t(pm, "cac:PayeeFinancialAccount/cbc:ID"),
        "total_net": sign * _f(root, "cac:LegalMonetaryTotal/cbc:TaxExclusiveAmount"),
        "total_vat": sign * _f(root, "cac:TaxTotal/cbc:TaxAmount"),
        "total": sign * _f(root, "cac:LegalMonetaryTotal/cbc:PayableAmount"),
        # zľava alebo prirážka na úrovni dokladu a už zaplatený preddavok: riadky faktúry potom nedajú sumu na úhradu
        "doc_allowance": sign * sum((_f(x, "cbc:Amount") or 0) * (1 if (x.findtext("cbc:ChargeIndicator", "", NS) or "").strip().lower() == "true" else -1)
                                    for x in root.findall("cac:AllowanceCharge", NS)),
        "prepaid": sign * (_f(root, "cac:LegalMonetaryTotal/cbc:PrepaidAmount") or 0),
        "lines": lines, "vat": vat,
    }


# kódy EAS pre IČ DPH podľa štátu (elektronická adresa partnera, keď nemá vlastné Peppol ID)
EAS_VAT = {"AT": "9914", "BE": "9925", "BG": "9926", "CY": "9928", "CZ": "9929", "DE": "9930", "EE": "9931", "GB": "9932", "GR": "9933",
           "HR": "9934", "IE": "9935", "LT": "9937", "LU": "9938", "LV": "9939", "MT": "9943", "NL": "9944", "PL": "9945", "PT": "9946",
           "RO": "9947", "SI": "9949", "SK": "9950", "FR": "9957", "ES": "9920", "HU": "9910", "SE": "9955"}


def endpoint(p: dict, scheme: str = "0245") -> tuple[str, str] | None:
    """Elektronická adresa: vlastné Peppol ID (schéma:hodnota), inak DIČ v slovenskej schéme, inak IČ DPH v schéme štátu."""
    ep = (p.get("peppol_id") or "").split(":", 1)
    if len(ep) == 2 and ep[1].strip():
        return ep[0].strip(), ep[1].strip()
    country = (p.get("country") or (p.get("ic_dph") or "SK")[:2] or "SK").upper()
    if country == "SK" and p.get("dic"):
        return scheme, str(p["dic"]).strip()
    vat = (p.get("ic_dph") or "").replace(" ", "")
    if vat and EAS_VAT.get(vat[:2].upper()):
        return EAS_VAT[vat[:2].upper()], vat
    return None


def _dec(x: float, least: int = 0) -> str:
    """Množstvo a cena za jednotku: najviac 6 desatinných miest, bez exponentu a zbytočných núl (1234567, 0.0334, 7.5); least = najmenej miest (cena 100.00)."""
    whole, frac = f"{x:.6f}".split(".")
    frac = frac.rstrip("0").ljust(least, "0")
    return whole + ("." + frac if frac else "")


def _party_xml(tag: str, p: dict, scheme: str) -> str:
    ep = endpoint(p, scheme)
    if not ep:
        raise ValueError(f"{p.get('name') or 'Partner'} nemá elektronickú adresu pre Peppol - doplň Peppol ID, DIČ alebo IČ DPH")
    el = lambda name, val: f"<cbc:{name}>{escape(str(val))}</cbc:{name}>" if val else ""        # Peppol nepripúšťa prázdne elementy
    street = " ".join(str(x) for x in (p.get("street"), p.get("street_no")) if x)
    country = (p.get("country") or (p.get("ic_dph") or "SK")[:2] or "SK").upper()
    vat = (f"<cac:PartyTaxScheme><cbc:CompanyID>{escape(p['ic_dph'])}</cbc:CompanyID>"
           f"<cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme></cac:PartyTaxScheme>") if p.get("ic_dph") else ""
    return f"""  <cac:{tag}>
    <cac:Party>
      <cbc:EndpointID schemeID="{escape(ep[0])}">{escape(ep[1])}</cbc:EndpointID>
      <cac:PartyName><cbc:Name>{escape(p.get('name') or '')}</cbc:Name></cac:PartyName>
      <cac:PostalAddress>{el('StreetName', street)}{el('CityName', p.get('city'))}{el('PostalZone', p.get('zip'))}<cac:Country><cbc:IdentificationCode>{escape(country)}</cbc:IdentificationCode></cac:Country></cac:PostalAddress>
      {vat}
      <cac:PartyLegalEntity>
        <cbc:RegistrationName>{escape(p.get('name') or '')}</cbc:RegistrationName>{el('CompanyID', p.get('ico'))}
      </cac:PartyLegalEntity>
    </cac:Party>
  </cac:{tag}>"""


def generate(company: dict, partner: dict, doc: dict, lines: list[dict], scheme: str = "0245", type_code: str = "380",
             prepaid: float = 0.0, billing_ref: tuple | None = None) -> str:
    """lines: [{name, base, rate, category}] - category S (štandard), AE (prenos), K (IČŠ), G (vývoz), E, Z, O."""
    cur = (doc.get("currency") or "EUR").upper()
    meta = doc.get("meta") or {}
    meta = json.loads(meta) if isinstance(meta, str) else meta
    vat_eur = (meta.get("invoice") or {}).get("vat_eur")
    # faktúra v cudzej mene: mena dane je euro (BT-6) a celková daň sa uvádza aj v eurách (BT-111)
    tax_cur = "" if cur == "EUR" else "\n  <cbc:TaxCurrencyCode>EUR</cbc:TaxCurrencyCode>"
    tax_eur = "" if cur == "EUR" else f"""
  <cac:TaxTotal>
    <cbc:TaxAmount currencyID="EUR">{float(vat_eur or 0):.2f}</cbc:TaxAmount>
  </cac:TaxTotal>"""
    groups: dict[tuple, list] = {}
    for ln in lines:
        groups.setdefault((ln.get("category", "S"), float(ln.get("rate") or 0)), []).append(ln)
    net = round(sum(l["base"] for l in lines), 2)
    subs, vat_total = "", 0.0
    for (cat, rate), ls in groups.items():
        base = round(sum(l["base"] for l in ls), 2)
        tax = round(base * rate / 100, 2)
        vat_total += tax
        # dôvod oslobodenia: kód VATEX pre prenos, IČŠ, vývoz a mimo predmetu; pri oslobodení (E) slovná informácia
        reason = {"S": "", "E": "<cbc:TaxExemptionReason>dodanie je oslobodené od dane</cbc:TaxExemptionReason>",
                  "AE": "<cbc:TaxExemptionReasonCode>VATEX-EU-AE</cbc:TaxExemptionReasonCode>",
                  "K": "<cbc:TaxExemptionReasonCode>VATEX-EU-IC</cbc:TaxExemptionReasonCode>",
                  "G": "<cbc:TaxExemptionReasonCode>VATEX-EU-G</cbc:TaxExemptionReasonCode>"}.get(cat, "<cbc:TaxExemptionReasonCode>VATEX-EU-O</cbc:TaxExemptionReasonCode>")
        pct = "" if cat == "O" else f"<cbc:Percent>{rate:g}</cbc:Percent>"        # mimo predmetu dane sa sadzba neuvádza (BR-O-05)
        subs += f"""
    <cac:TaxSubtotal>
      <cbc:TaxableAmount currencyID="{cur}">{base:.2f}</cbc:TaxableAmount>
      <cbc:TaxAmount currencyID="{cur}">{tax:.2f}</cbc:TaxAmount>
      <cac:TaxCategory><cbc:ID>{cat}</cbc:ID>{pct}{reason}<cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme></cac:TaxCategory>
    </cac:TaxSubtotal>"""
    vat_total = round(vat_total, 2)
    if groups and all(cat == "O" for cat, _ in groups):      # celá faktúra mimo DPH (neplatiteľ): IČ DPH dodávateľa ani odberateľa na nej nesmie byť (BR-O-02)
        scheme_of = lambda p: {**p, "peppol_id": ":".join(endpoint(p, scheme) or ()) or None, "ic_dph": None, "country": p.get("country") or (p.get("ic_dph") or "SK")[:2]}
        company, partner = scheme_of(company), scheme_of(partner)
    body = ""
    for n, ln in enumerate(lines, 1):
        # riadok = množstvo x cena (PEPPOL-EN16931-R120): cena je tá, ktorú má faktúra, nie základ vydelený a zaokrúhlený na centy
        qty = ln.get("qty") or 1
        price = ln["price"] if ln.get("price") is not None else ln["base"] / qty
        if price < 0:           # zľava ako záporná cena: záporné je množstvo, cena v XML záporná byť nesmie (BR-27)
            qty, price = -qty, -price
        body += f"""
  <cac:InvoiceLine>
    <cbc:ID>{n}</cbc:ID>
    <cbc:InvoicedQuantity unitCode="{ln.get('unit', 'C62')}">{_dec(qty)}</cbc:InvoicedQuantity>
    <cbc:LineExtensionAmount currencyID="{cur}">{ln['base']:.2f}</cbc:LineExtensionAmount>
    <cac:Item>
      <cbc:Name>{escape(ln.get('name') or doc.get('text') or 'Položka')}</cbc:Name>
      <cac:ClassifiedTaxCategory><cbc:ID>{ln.get('category', 'S')}</cbc:ID>{'' if ln.get('category') == 'O' else f"<cbc:Percent>{float(ln.get('rate') or 0):g}</cbc:Percent>"}<cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme></cac:ClassifiedTaxCategory>
    </cac:Item>
    <cac:Price><cbc:PriceAmount currencyID="{cur}">{_dec(price, 2)}</cbc:PriceAmount></cac:Price>
  </cac:InvoiceLine>"""
    number = doc.get("ext_number") or doc["number"]
    # deň dodania (BT-72) a štát dodania (BT-80); pri dodaní do iného členského štátu (kategória K) sú povinné
    to = (partner.get("country") or (partner.get("ic_dph") or "SK")[:2] or "SK").upper()
    delivery = "" if type_code == "386" else f"""  <cac:Delivery>
    <cbc:ActualDeliveryDate>{doc.get('date_tax') or doc['date_issue']}</cbc:ActualDeliveryDate>
    <cac:DeliveryLocation><cac:Address><cac:Country><cbc:IdentificationCode>{escape(to)}</cbc:IdentificationCode></cac:Country></cac:Address></cac:DeliveryLocation>
  </cac:Delivery>
"""
    iban = (company.get("iban") or "").replace(" ", "")        # bez účtu sa spôsob úhrady neuvádza: prázdny údaj ani prevod bez účtu nie sú prípustné (BR-50, PEPPOL-EN16931-R008)
    pay = f"""  <cac:PaymentMeans>
    <cbc:PaymentMeansCode>30</cbc:PaymentMeansCode>
    <cbc:PaymentID>{escape(doc.get('vs') or number)}</cbc:PaymentID>
    <cac:PayeeFinancialAccount><cbc:ID>{escape(iban)}</cbc:ID></cac:PayeeFinancialAccount>
  </cac:PaymentMeans>
""" if iban else ""
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2" xmlns:cac="{NS['cac']}" xmlns:cbc="{NS['cbc']}">
  <cbc:CustomizationID>{CUSTOMIZATION}</cbc:CustomizationID>
  <cbc:ProfileID>{PROFILE}</cbc:ProfileID>
  <cbc:ID>{escape(number)}</cbc:ID>
  <cbc:IssueDate>{doc['date_issue']}</cbc:IssueDate>
  <cbc:DueDate>{doc.get('date_due') or doc['date_issue']}</cbc:DueDate>
  <cbc:InvoiceTypeCode>{type_code}</cbc:InvoiceTypeCode>
  <cbc:TaxPointDate>{doc.get('date_tax') or doc['date_issue']}</cbc:TaxPointDate>
  <cbc:DocumentCurrencyCode>{cur}</cbc:DocumentCurrencyCode>{tax_cur}
  <cbc:BuyerReference>{escape(doc.get('vs') or number)}</cbc:BuyerReference>
{f"  <cac:BillingReference><cac:InvoiceDocumentReference><cbc:ID>{escape(billing_ref[0])}</cbc:ID><cbc:IssueDate>{billing_ref[1]}</cbc:IssueDate></cac:InvoiceDocumentReference></cac:BillingReference>" + chr(10) if billing_ref else ""}{_party_xml('AccountingSupplierParty', company, scheme)}
{_party_xml('AccountingCustomerParty', partner, scheme)}
{delivery}{pay}  <cac:TaxTotal>
    <cbc:TaxAmount currencyID="{cur}">{vat_total:.2f}</cbc:TaxAmount>{subs}
  </cac:TaxTotal>{tax_eur}
  <cac:LegalMonetaryTotal>
    <cbc:LineExtensionAmount currencyID="{cur}">{net:.2f}</cbc:LineExtensionAmount>
    <cbc:TaxExclusiveAmount currencyID="{cur}">{net:.2f}</cbc:TaxExclusiveAmount>
    <cbc:TaxInclusiveAmount currencyID="{cur}">{net + vat_total:.2f}</cbc:TaxInclusiveAmount>
{f'    <cbc:PrepaidAmount currencyID="{cur}">{prepaid:.2f}</cbc:PrepaidAmount>' + chr(10) if prepaid else ''}    <cbc:PayableAmount currencyID="{cur}">{net + vat_total - prepaid:.2f}</cbc:PayableAmount>
  </cac:LegalMonetaryTotal>{body}
</Invoice>
"""
