"""Exporty pre banku a klienta: hromadný prevodný príkaz SEPA (pain.001.001.09) a saldokonto v Exceli.

Štruktúra XML zodpovedá súboru, ktorý dnes generuje mzdový softvér a banky ho prijímajú
(symboly v EndToEndId v tvare /VS.../SS.../KS...).
"""
from __future__ import annotations

import datetime as dt
import io
import re
from xml.sax.saxutils import escape

# Kód banky (5.-8. znak slovenského IBAN-u) -> BIC. Neznáma banka sa uvedie ako NOTPROVIDED.
BIC = {"0200": "SUBASKBX", "0900": "GIBASKBX", "1100": "TATRSKBX", "1111": "UNCRSKBX", "3100": "LUBASKBX",
       "5600": "KOMASK2X", "6500": "POBNSKBA", "7500": "CEKOSKBX", "8180": "SPSRSKBA", "8330": "FIOZSKBA",
       "8360": "BREXSKBX"}


def iban_ok(iban: str) -> bool:
    s = re.sub(r"\s", "", iban or "").upper()
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{10,30}", s):
        return False
    n = "".join(str(int(ch, 36)) for ch in s[4:] + s[:4])
    return int(n) % 97 == 1


def bic_of(iban: str, given: str | None = None) -> str | None:
    s = re.sub(r"\s", "", iban or "").upper()
    return given or (BIC.get(s[4:8]) if s.startswith("SK") else None)


def _agent(tag: str, bic: str | None, required: bool) -> str:
    if bic:
        return f"<{tag}><FinInstnId><BICFI>{bic}</BICFI></FinInstnId></{tag}>"
    return f"<{tag}><FinInstnId><Othr><Id>NOTPROVIDED</Id></Othr></FinInstnId></{tag}>" if required else ""


def sepa(company: dict, payments: list[dict], exec_date: str, batch_id: str = "") -> tuple[str, list[str]]:
    """payments: [{name, iban, amount, vs, ss, ks, text, bic}] -> (xml, zoznam vynechaných s dôvodom)."""
    if not iban_ok(company.get("iban") or ""):
        raise ValueError("Firma nemá v nastaveniach platný IBAN - bez neho sa príkaz nedá vytvoriť")
    ok, skipped = [], []
    for p in payments:
        if not iban_ok(p.get("iban") or ""):
            skipped.append(f"{p.get('name')}: chýba alebo je neplatný IBAN")
        elif not p.get("amount") or p["amount"] <= 0:
            skipped.append(f"{p.get('name')}: suma musí byť kladná")
        else:
            ok.append(p)
    if not ok:
        raise ValueError("Žiadna položka na úhradu: " + "; ".join(skipped))
    num = lambda s, n: re.sub(r"\D", "", str(s or ""))[-n:].zfill(n)
    now = dt.datetime.now(dt.timezone.utc)
    tx = ""
    for p in ok:
        iban = re.sub(r"\s", "", p["iban"]).upper()
        tx += f"""
      <CdtTrfTxInf>
        <PmtId><EndToEndId>/VS{num(p.get('vs'), 10)}/SS{num(p.get('ss'), 10)}/KS{num(p.get('ks'), 4)}</EndToEndId></PmtId>
        <Amt><InstdAmt Ccy="EUR">{p['amount']:.2f}</InstdAmt></Amt>
        {_agent('CdtrAgt', bic_of(iban, p.get('bic')), False)}
        <Cdtr><Nm>{escape((p.get('name') or '')[:70])}</Nm></Cdtr>
        <CdtrAcct><Id><IBAN>{iban}</IBAN></Id></CdtrAcct>
        <RmtInf><Ustrd>{escape((p.get('text') or '')[:140])}</Ustrd></RmtInf>
      </CdtTrfTxInf>"""
    own = re.sub(r"\s", "", company["iban"]).upper()
    total = sum(p["amount"] for p in ok)
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Document xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns="urn:iso:std:iso:20022:tech:xsd:pain.001.001.09" xsi:schemaLocation="urn:iso:std:iso:20022:tech:xsd:pain.001.001.09 pain.001.001.09.xsd">
  <CstmrCdtTrfInitn>
    <GrpHdr>
      <MsgId>{now.strftime('%Y%m%d%H%M%S')}</MsgId>
      <CreDtTm>{now.strftime('%Y-%m-%dT%H:%M:%SZ')}</CreDtTm>
      <NbOfTxs>{len(ok)}</NbOfTxs>
      <CtrlSum>{total:.2f}</CtrlSum>
      <InitgPty><Nm>{escape(company['name'][:70])}</Nm></InitgPty>
    </GrpHdr>
    <PmtInf>
      <PmtInfId>{escape(batch_id or exec_date)}</PmtInfId>
      <PmtMtd>TRF</PmtMtd>
      <PmtTpInf/>
      <ReqdExctnDt><Dt>{exec_date}</Dt></ReqdExctnDt>
      <Dbtr><Nm>{escape(company['name'][:70])}</Nm></Dbtr>
      <DbtrAcct><Id><IBAN>{own}</IBAN></Id><Ccy>EUR</Ccy></DbtrAcct>
      {_agent('DbtrAgt', bic_of(own), True)}
      <ChrgBr>SLEV</ChrgBr>{tx}
    </PmtInf>
  </CstmrCdtTrfInitn>
</Document>
"""
    return xml, skipped


def saldo_xlsx(company: dict, items: list[dict], side: str, as_of: str) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    ws = wb.active
    ws.title = "Pohľadávky" if side == "R" else "Záväzky"
    ws.append([f"{company['name']} - {'neuhradené pohľadávky' if side == 'R' else 'neuhradené záväzky'} k "
               f"{dt.date.fromisoformat(as_of).strftime('%d.%m.%Y')}"])
    ws["A1"].font = Font(bold=True, size=12)
    ws.append([])
    head = ["Partner", "Faktúra / VS", "Doklad", "Dátum", "Splatnosť", "Suma", "Uhradené", "Zostatok", "Dní po splatnosti"]
    ws.append(head)
    for c in ws[3]:
        c.font = Font(bold=True)
    sgn = 1 if side == "R" else -1
    first = ws.max_row + 1
    for i in items:
        d = lambda x: dt.date.fromisoformat(x) if x else None
        ws.append([i["partner"], i["ref"], i["doc_number"], d(i["date"]), d(i["date_due"]), i["billed"], i["paid"],
                   sgn * i["balance"], i["overdue_days"] if (i["overdue_days"] or 0) > 0 else None])
    last = ws.max_row
    if last >= first:
        ws.append(["Spolu", None, None, None, None, f"=SUM(F{first}:F{last})", f"=SUM(G{first}:G{last})", f"=SUM(H{first}:H{last})"])
        for c in ws[ws.max_row]:
            c.font = Font(bold=True)
    for row in ws.iter_rows(min_row=first):
        for c in row[3:5]:
            c.number_format = "DD.MM.YYYY"
        for c in row[5:8]:
            c.number_format = "#,##0.00"
    for col, w in zip("ABCDEFGHI", (34, 16, 14, 12, 12, 13, 13, 13, 10)):
        ws.column_dimensions[col].width = w
    buf = io.BytesIO()
    defuse(wb).save(buf)
    return buf.getvalue()


_OWN_FORMULA = re.compile(r"=SUM\([A-Z]{1,3}\d+:[A-Z]{1,3}\d+\)")


def defuse(wb):
    """Text z údajov (meno partnera, text riadka, číslo dokladu) nesmie v zošite ožiť ako vzorec: bunka, ktorá sa začína znakom =
    a nie je súčtom, ktorý píše program, sa uloží ako obyčajný text. Volá sa pred každým uložením zošita."""
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                if c.data_type == "f" and not _OWN_FORMULA.fullmatch(str(c.value)):
                    c.data_type = "s"
    return wb
