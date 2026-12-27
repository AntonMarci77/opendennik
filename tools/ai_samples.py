"""Skúšobné doklady pre čítanie dokladov (demo firma DEMO Ateliér s. r. o.) a zaznamenané odpovede k nim.

    python tools/ai_samples.py [priečinok]        # predvolene sample/ai

Vyrobí PDF, obrázky a zip so situáciami, ktoré má čítanie rozlíšiť (faktúra firmy, blok bez odberateľa, zmluva cudzích strán,
hotel na meno fyzickej osoby, faktúra pre inú firmu, zálohová faktúra, sken s dvoma blokmi, bankový výpis v PDF) a k nim
priečinok zaznamy/ s odpoveďami v tvare, aký vracia model. Odpovede NIE SÚ z modelu: napísal ich človek podľa obsahu dokladov,
aby sa celá cesta dala skúšať bez kľúča (stroj "replay", premenná DENNIK_AI_REPLAY). O presnosti modelu nehovoria nič.
Všetky mená, IČO a účty sú vymyslené.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FONTS = ROOT / "app" / "fonts"
ME = {"name": "DEMO Ateliér s. r. o.", "ico": "99999999", "dic": "2099999999", "ic_dph": "SK2099999999",
      "addr": "Skúšobná 5, 811 02 Bratislava", "iban": "SK2111000000002900009999"}
FIXED = dt.datetime(2026, 12, 14, 8, 0, 0, tzinfo=dt.timezone.utc)


def _pdf():
    from fpdf import FPDF
    f = FPDF(format="A4")
    f.add_font("dv", "", str(FONTS / "DejaVuSans.ttf"))
    f.add_font("dv", "B", str(FONTS / "DejaVuSans-Bold.ttf"))
    f.set_creation_date(FIXED)
    f.set_auto_page_break(True, 15)
    return f


def _out(f) -> bytes:
    return bytes(f.output())


def _eur(x: float) -> str:
    return f"{x:,.2f}".replace(",", " ").replace(".", ",")


def invoice(title: str, number: str, sup: dict, cus: dict, issue: str, due: str, lines: list[tuple], vs: str | None = None, note: str = "") -> bytes:
    """lines: (text, základ, sadzba). Textové PDF s rozpisom DPH."""
    f = _pdf()
    f.add_page()
    f.set_font("dv", "B", 15)
    f.cell(0, 9, f"{title} č. {number}", new_x="LMARGIN", new_y="NEXT")
    f.set_font("dv", "", 9)
    y = f.get_y() + 3
    for x, head, p in ((10, "Dodávateľ", sup), (110, "Odberateľ", cus)):
        f.set_xy(x, y)
        f.set_font("dv", "B", 9)
        f.cell(90, 5, head, new_x="LEFT", new_y="NEXT")
        f.set_font("dv", "", 9)
        rows = [p["name"], p.get("addr", "")] + [f"{lab}: {p[k]}" for k, lab in (("ico", "IČO"), ("dic", "DIČ"), ("ic_dph", "IČ DPH")) if p.get(k)]
        if x == 10 and p.get("iban"):
            rows.append(f"IBAN: {p['iban']}")
        for r in rows:
            f.set_x(x)
            f.cell(90, 4.6, r, new_x="LEFT", new_y="NEXT")
    f.set_xy(10, y + 42)
    sk = lambda d: ".".join(reversed(d.split("-")))
    f.cell(0, 5, f"Dátum vystavenia: {sk(issue)}     Dátum dodania: {sk(issue)}     Dátum splatnosti: {sk(due)}", new_x="LMARGIN", new_y="NEXT")
    if vs:
        f.cell(0, 5, f"Variabilný symbol: {vs}", new_x="LMARGIN", new_y="NEXT")
    f.ln(3)
    f.set_font("dv", "B", 9)
    for w, t, a in ((96, "Položka", "L"), (30, "Základ", "R"), (20, "DPH %", "R"), (20, "DPH", "R"), (24, "Spolu", "R")):
        f.cell(w, 6, t, border="B", align=a)
    f.ln()
    f.set_font("dv", "", 9)
    net = vat = 0.0
    for text, base, rate in lines:
        v = round(base * rate / 100, 2)
        net, vat = net + base, vat + v
        for w, t, a in ((96, text, "L"), (30, _eur(base), "R"), (20, f"{rate:g}", "R"), (20, _eur(v), "R"), (24, _eur(base + v), "R")):
            f.cell(w, 6, t, align=a)
        f.ln()
    f.ln(2)
    f.cell(0, 5, f"Základ spolu: {_eur(net)} EUR     DPH spolu: {_eur(vat)} EUR", align="R", new_x="LMARGIN", new_y="NEXT")
    f.set_font("dv", "B", 11)
    f.cell(0, 8, f"K úhrade: {_eur(net + vat)} EUR", align="R", new_x="LMARGIN", new_y="NEXT")
    if note:
        f.set_font("dv", "", 8)
        f.multi_cell(0, 4.4, note)
    return _out(f)


def receipt_png(shop: str, ico: str, vat_id: str, when: str, items: list[tuple], rate: float, pay: str) -> bytes:
    """Blok z registračnej pokladnice ako obrázok (bez odberateľa), sumy s DPH."""
    from PIL import Image, ImageDraw, ImageFont
    font = lambda s, b=False: ImageFont.truetype(str(FONTS / ("DejaVuSans-Bold.ttf" if b else "DejaVuSans.ttf")), s)
    total = round(sum(p for _, p in items), 2)
    base = round(total / (1 + rate / 100), 2)
    rows = [(shop, 26, True), (f"IČO: {ico}  IČ DPH: {vat_id}", 18, False), ("POKLADNIČNÝ DOKLAD", 20, True), (when, 18, False), ("", 10, False)]
    rows += [(f"{t:<24}{_eur(p):>10}", 20, False) for t, p in items]
    rows += [("", 10, False), (f"SPOLU EUR {_eur(total):>12}", 24, True), (f"Základ {rate:g} %: {_eur(base)}   DPH: {_eur(total - base)}", 18, False),
             (f"Platba: {pay}", 18, False), ("UID: O-DEMO0000000000000000000000000001", 14, False), ("OKP: 1a2b3c4d-00000000-00000000", 14, False)]
    im = Image.new("RGB", (640, 80 + sum(s + 12 for _, s, _ in rows)), "white")
    d, y = ImageDraw.Draw(im), 30
    for t, s, b in rows:
        d.text((36, y), t, fill="black", font=font(s, b))
        y += s + 12
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def scan_pdf(images: list[bytes]) -> bytes:
    """PDF bez textovej vrstvy: každá strana je obrázok, ako sken."""
    f = _pdf()
    for im in images:
        f.add_page()
        f.image(io.BytesIO(im), x=45, y=20, w=120)
    return _out(f)


def text_pdf(title: str, paragraphs: list[str]) -> bytes:
    f = _pdf()
    f.add_page()
    f.set_font("dv", "B", 14)
    f.multi_cell(0, 8, title, new_x="LMARGIN", new_y="NEXT")
    f.set_font("dv", "", 10)
    for p in paragraphs:
        f.ln(2)
        f.multi_cell(0, 5.2, p, new_x="LMARGIN", new_y="NEXT")
    return _out(f)


def statement_pdf(iban: str, number: str, d_from: str, d_to: str, opening: float, rows: list[tuple]) -> bytes:
    """rows: (dátum, suma so znamienkom, protistrana, IBAN protistrany, VS, popis)."""
    f = _pdf()
    f.add_page()
    sk = lambda d: ".".join(reversed(d.split("-")))
    f.set_font("dv", "B", 14)
    f.cell(0, 8, f"Výpis z účtu č. {number}", new_x="LMARGIN", new_y="NEXT")
    f.set_font("dv", "", 9)
    f.cell(0, 5, f"Vzorová banka, a. s.     Majiteľ účtu: {ME['name']}", new_x="LMARGIN", new_y="NEXT")
    f.cell(0, 5, f"IBAN: {iban}     Mena: EUR     Obdobie: {sk(d_from)} - {sk(d_to)}", new_x="LMARGIN", new_y="NEXT")
    f.cell(0, 6, f"Počiatočný stav: {_eur(opening)} EUR", new_x="LMARGIN", new_y="NEXT")
    f.ln(2)
    f.set_font("dv", "B", 8)
    cols = ((22, "Dátum", "L"), (58, "Protistrana", "L"), (48, "Účet protistrany", "L"), (22, "VS", "L"), (20, "Suma", "R"))
    for w, t, a in cols:
        f.cell(w, 6, t, border="B", align=a)
    f.ln()
    f.set_font("dv", "", 8)
    for d, amt, name, acc, vs, text in rows:
        for (w, _, a), t in zip(cols, (sk(d), name, acc or "", vs or "", _eur(amt))):
            f.cell(w, 5.4, t, align=a)
        f.ln()
        f.set_text_color(110)
        f.cell(22, 4, "")
        f.cell(0, 4, text, new_x="LMARGIN", new_y="NEXT")
        f.set_text_color(0)
    f.ln(2)
    f.set_font("dv", "B", 9)
    f.cell(0, 6, f"Konečný zostatok: {_eur(opening + sum(r[1] for r in rows))} EUR", new_x="LMARGIN", new_y="NEXT")
    return _out(f)


def _zip(members: dict[str, str]) -> bytes:
    """Archív s pevným dátumom členov, aby mal súbor pri každom vyrobení ten istý odtlačok (záznam odpovede sa hľadá podľa neho)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in members.items():
            zi = zipfile.ZipInfo(name, date_time=(2026, 12, 14, 8, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(zi, text.encode("utf8"))
    return buf.getvalue()


def docx(paragraphs: list[str], table: list[list[str]]) -> bytes:
    """Jednoduchý dokument Word: odseky a jedna tabuľka."""
    from xml.sax.saxutils import escape as e
    W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    p = lambda t: f"<w:p><w:r><w:t xml:space=\"preserve\">{e(t)}</w:t></w:r></w:p>"
    tbl = "<w:tbl>" + "".join("<w:tr>" + "".join(f"<w:tc>{p(c)}</w:tc>" for c in row) + "</w:tr>" for row in table) + "</w:tbl>"
    return _zip({"[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                                        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
                                        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
                 "_rels/.rels": '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
                 "word/document.xml": f'<?xml version="1.0" encoding="UTF-8"?><w:document {W}><w:body>{"".join(p(t) for t in paragraphs)}{tbl}</w:body></w:document>'})


def xlsx(rows: list[list]) -> bytes:
    """Jednoduchý zošit Excel s jedným hárkom; text ako inline reťazce, čísla ako čísla."""
    from xml.sax.saxutils import escape as e
    col = lambda i: chr(65 + i)
    cell = lambda r, c, v: (f'<c r="{col(c)}{r}"><v>{v}</v></c>' if isinstance(v, (int, float)) else f'<c r="{col(c)}{r}" t="inlineStr"><is><t>{e(str(v))}</t></is></c>') if v != "" else ""
    sheet = "".join(f'<row r="{r}">' + "".join(cell(r, c, v) for c, v in enumerate(row)) + "</row>" for r, row in enumerate(rows, 1))
    NS, REL = "http://schemas.openxmlformats.org/spreadsheetml/2006/main", "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    return _zip({"[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                                        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
                                        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                                        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>',
                 "_rels/.rels": f'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="{REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
                 "xl/workbook.xml": f'<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="{NS}" xmlns:r="{REL}"><sheets><sheet name="Faktúra" sheetId="1" r:id="rId1"/></sheets></workbook>',
                 "xl/_rels/workbook.xml.rels": f'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="{REL}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
                 "xl/worksheets/sheet1.xml": f'<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="{NS}"><sheetData>{sheet}</sheetData></worksheet>'})


def two_photo(a: bytes, b: bytes) -> bytes:
    """Dva bloky vedľa seba na jednej fotke (JPEG)."""
    from PIL import Image
    x, y = Image.open(io.BytesIO(a)), Image.open(io.BytesIO(b))
    im = Image.new("RGB", (x.width + y.width + 90, max(x.height, y.height) + 60), (236, 232, 224))
    im.paste(x, (30, 30))
    im.paste(y, (x.width + 60, 30))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    return buf.getvalue()


def _party(p: dict, **extra) -> dict:
    street, _, rest = p.get("addr", "").partition(", ")
    return {"name": p["name"], "ico": p.get("ico"), "dic": p.get("dic"), "ic_dph": p.get("ic_dph"), "street": street or None,
            "zip": rest[:6].replace(" ", "") or None, "city": rest[7:] or None, "country": "SK", "iban": p.get("iban"), **extra}


def _inv_answer(typ: str, number: str, sup: dict, cus: dict | None, issue: str, due: str | None, lines: list[tuple], vs=None, summary="", **extra) -> dict:
    ls = [{"name": t, "base": b, "rate": r, "vat": round(b * r / 100, 2)} for t, b, r in lines]
    net, vat = round(sum(x["base"] for x in ls), 2), round(sum(x["vat"] for x in ls), 2)
    d = {"pages": [1], "type": typ, "supplier": _party(sup), "customer": cus or {}, "number": number, "vs": vs, "date_issue": issue, "date_tax": issue,
         "date_due": due, "currency": "EUR", "total": round(net + vat, 2), "total_net": net, "vat_total": vat, "lines": ls, "payment": "transfer", "paid": False,
         "statement": None, "parties": [], "summary": summary, "unreadable": [], "confidence": 0.95}
    d.update(extra)
    return d


def build(target: Path) -> dict:
    """Vyrobí súbory a záznamy; vráti {názov súboru: očakávané rozhodnutie}."""
    rec = target / "zaznamy"
    rec.mkdir(parents=True, exist_ok=True)
    files: dict[str, bytes] = {}
    answers: dict[str, dict] = {}
    expect: dict[str, str] = {}
    cus_me = {"name": ME["name"], "ico": ME["ico"], "dic": ME["dic"], "ic_dph": ME["ic_dph"], "person": False}

    def add(name: str, data: bytes, docs: list[dict], decision: str):
        files[name], answers[name], expect[name] = data, {"documents": docs}, decision

    # 1. faktúra nového dodávateľa na firmu
    sup = {"name": "Papiernictvo Vzor, s. r. o.", "addr": "Obchodná 12, 811 06 Bratislava", "ico": "99000031", "dic": "2099000031", "ic_dph": "SK2099000031", "iban": "SK6402000000001000000031"}
    ls = [("Kancelársky papier A4, 20 balíkov", 80.00, 23), ("Toner do tlačiarne", 64.50, 23)]
    add("faktura_papiernictvo.pdf", invoice("Faktúra", "20260471", sup, ME, "2026-12-08", "2026-12-22", ls, "20260471"),
        [_inv_answer("invoice", "20260471", sup, cus_me, "2026-12-08", "2026-12-22", ls, "20260471", "Faktúra za kancelársky papier a toner")], "book")
    # 2. faktúra známeho dodávateľa (história v demo údajoch)
    sup = {"name": "Vzorový operátor, a. s.", "addr": "Telefónna 1, 821 08 Bratislava", "ico": "99000002", "dic": "2099000002", "ic_dph": "SK2099000002", "iban": "SK5111000000002600000002"}
    ls = [("Mobilné a dátové služby 12/2026", 80.00, 23)]
    add("faktura_operator_2026-12b.pdf", invoice("Faktúra", "8813202612", sup, ME, "2026-12-10", "2026-12-24", ls, "8813202612"),
        [_inv_answer("invoice", "8813202612", sup, cus_me, "2026-12-10", "2026-12-24", ls, "8813202612", "Faktúra za mobilné a dátové služby")], "book")
    # 3. blok bez odberateľa (fotka)
    shop = {"name": "Čerpacia stanica Vzor, s. r. o.", "ico": "99000041", "ic_dph": "SK2099000041"}
    png = receipt_png(shop["name"], shop["ico"], shop["ic_dph"], "09.12.2026 17:42", [("Natural 95  31,2 l", 49.20)], 23, "kartou")
    add("blok_phm.png", png, [{**_inv_answer("receipt", "0012/0458", shop, None, "2026-12-09", None, [("Natural 95, 31,2 l", 40.00, 23)], None, "Blok z čerpacej stanice, benzín Natural 95"),
                               "payment": "card", "paid": True, "confidence": 0.9}], "book")
    # 4. sken s dvoma blokmi na dvoch stranách
    p1 = receipt_png("Parkovanie Centrum, s. r. o.", "99000042", "SK2099000042", "10.12.2026 09:15", [("Parkovné 2 h", 6.00)], 23, "v hotovosti")
    p2 = receipt_png("Kaviareň Vzor", "99000043", "SK2099000043", "10.12.2026 11:02", [("Káva 3x", 8.40), ("Minerálka 2x", 4.60)], 23, "kartou")
    a1 = _inv_answer("receipt", "0003/0101", {"name": "Parkovanie Centrum, s. r. o.", "ico": "99000042", "ic_dph": "SK2099000042"}, None, "2026-12-10", None,
                     [("Parkovné 2 h", round(6 / 1.23, 2), 23)], None, "Blok za parkovné", payment="cash", paid=True)
    a1.update(total=6.00, vat_total=round(6 - round(6 / 1.23, 2), 2))
    a1["lines"][0]["vat"] = a1["vat_total"]
    a2 = _inv_answer("receipt", "0007/0220", {"name": "Kaviareň Vzor", "ico": "99000043", "ic_dph": "SK2099000043"}, None, "2026-12-10", None,
                     [("Občerstvenie - káva a minerálka", round(13 / 1.23, 2), 23)], None, "Blok z kaviarne, občerstvenie", payment="card", paid=True, pages=[2])
    a2.update(total=13.00, vat_total=round(13 - round(13 / 1.23, 2), 2))
    a2["lines"][0]["vat"] = a2["vat_total"]
    add("sken_bloky.pdf", scan_pdf([p1, p2]), [a1, a2], "book")
    # 5. zmluva medzi cudzími stranami
    add("zmluva_o_dielo.pdf", text_pdf("Zmluva o dielo č. 14/2026", [
        "Objednávateľ: Ján Príklad, Záhradná 8, 900 01 Modra",
        "Zhotoviteľ: Stavby Vzor, s. r. o., Priemyselná 3, 917 01 Trnava, IČO: 99000051",
        "Predmetom zmluvy je rekonštrukcia kúpeľne v rodinnom dome objednávateľa. Cena diela je 6 800,00 EUR vrátane DPH, splatná po odovzdaní diela.",
        "V Trnave dňa 01.12.2026"]),
        [{"pages": [1], "type": "contract", "supplier": {}, "customer": {}, "number": "14/2026", "date_issue": "2026-12-01", "currency": "EUR", "total": 6800.00, "lines": [],
          "parties": ["Ján Príklad", "Stavby Vzor, s. r. o."], "summary": "Zmluva o dielo na rekonštrukciu kúpeľne", "unreadable": [], "confidence": 0.95}], "skip")
    # 6. hotel na meno fyzickej osoby
    hotel = {"name": "Hotel Vzor Košice, a. s.", "addr": "Hlavná 20, 040 01 Košice", "ico": "99000061", "dic": "2099000061", "ic_dph": "SK2099000061", "iban": "SK1009000000005000000061"}
    person = {"name": "Ing. Peter Demo", "addr": "Bytová 7, 841 01 Bratislava"}
    ls = [("Ubytovanie 2 noci, 08.-10.12.2026", 152.38, 5), ("Raňajky 2x", 19.05, 5)]
    add("faktura_hotel.pdf", invoice("Faktúra", "H-2026-3312", hotel, person, "2026-12-10", "2026-12-10", ls, None, "Uhradené platobnou kartou pri odchode."),
        [_inv_answer("invoice", "H-2026-3312", hotel, {"name": "Ing. Peter Demo", "person": True}, "2026-12-10", "2026-12-10", ls, None, "Faktúra za ubytovanie v hoteli", payment="card", paid=True)], "ask")
    # 7. faktúra pre inú firmu
    other = {"name": "Iná Firma, s. r. o.", "addr": "Cudzia 9, 010 01 Žilina", "ico": "99000077", "dic": "2099000077", "ic_dph": "SK2099000077"}
    ls = [("Grafické práce", 300.00, 23)]
    add("faktura_ina_firma.pdf", invoice("Faktúra", "2026118", {**sup, "name": "Grafik Vzor, s. r. o.", "ico": "99000078", "dic": "2099000078", "ic_dph": "SK2099000078", "iban": "SK5511000000002600000078"}, other, "2026-12-05", "2026-12-19", ls, "2026118"),
        [_inv_answer("invoice", "2026118", {"name": "Grafik Vzor, s. r. o.", "ico": "99000078", "dic": "2099000078", "ic_dph": "SK2099000078"},
                     {"name": other["name"], "ico": other["ico"], "ic_dph": other["ic_dph"], "person": False}, "2026-12-05", "2026-12-19", ls, "2026118", "Faktúra za grafické práce")], "skip")
    # 8. zálohová faktúra
    skol = {"name": "Školenia Vzor, s. r. o.", "addr": "Učebná 4, 949 01 Nitra", "ico": "99000081", "dic": "2099000081", "ic_dph": "SK2099000081", "iban": "SK7702000000001000000081"}
    ls = [("Školenie BIM, účastnícky poplatok", 400.00, 23)]
    add("zalohova_faktura_skolenie.pdf", invoice("Zálohová faktúra", "ZF260090", skol, ME, "2026-12-11", "2026-12-18", ls, "260090", "Nie je daňovým dokladom. Faktúru vystavíme po prijatí úhrady."),
        [_inv_answer("proforma", "ZF260090", skol, cus_me, "2026-12-11", "2026-12-18", ls, "260090", "Zálohová faktúra za školenie")], "ask")
    # 9. bankový výpis v PDF: úhrady otvorených faktúr demo firmy podľa VS a poplatok
    rows = [("2026-12-07", 4920.00, "Vzorový odberateľ, a. s.", "SK9702000000001000000010", "2026015", "Úhrada faktúry 2026015"),
            ("2026-12-08", -98.40, "Vzorový operátor, a. s.", "SK5111000000002600000002", "88122026", "Faktúra 12/2026"),
            ("2026-12-09", -49.20, "Čerpacia stanica Vzor", None, None, "Platba kartou 09.12.2026"),
            ("2026-12-11", -6.00, "Vzorová banka, a. s.", None, None, "Poplatok za vedenie účtu")]
    add("vypis_2026-12.pdf", statement_pdf(ME["iban"], "12/2026", "2026-12-05", "2026-12-11", 18250.35, rows),
        [{"pages": [1], "type": "bank_statement", "supplier": {}, "customer": {}, "summary": "Výpis z účtu 12/2026", "unreadable": [], "confidence": 0.95, "lines": [],
          "statement": {"iban": ME["iban"], "number": "12/2026", "date_from": "2026-12-05", "date_to": "2026-12-11", "opening": 18250.35,
                        "closing": round(18250.35 + sum(r[1] for r in rows), 2), "currency": "EUR",
                        "rows": [{"date": d, "amount": a, "name": n, "iban": i, "vs": v, "text": t} for d, a, n, i, v, t in rows]}}], "statement")
    # 10. mesačná mzdová rekapitulácia za firmu: mzdový doklad ako návrh
    pay = {"period": "2026-11", "employees": 3, "gross": 5400.00, "sick_pay": 120.00, "meal_allowance": 198.00, "employee_social": 518.88, "employee_health": 220.80,
           "employer_social": 1392.96, "employer_health": 607.20, "tax_advance": 612.45, "tax_withheld": 0.0, "tax_bonus": 100.00, "other_deductions": 150.00,
           "social_fund": 32.40, "net": 4315.87}
    add("mzdy_rekapitulacia_2026-11.pdf", text_pdf("Rekapitulácia miezd za november 2026", [
        f"{ME['name']}, IČO {ME['ico']}. Počet zamestnancov: 3.",
        "Hrubé mzdy: 5 400,00 EUR. Náhrada príjmu pri dočasnej pracovnej neschopnosti: 120,00 EUR. Finančný príspevok na stravovanie: 198,00 EUR.",
        "Poistné zamestnanci: sociálne poistenie 518,88 EUR, zdravotné poistenie 220,80 EUR.",
        "Poistné zamestnávateľ: sociálne poistenie 1 392,96 EUR, zdravotné poistenie 607,20 EUR.",
        "Preddavok na daň: 612,45 EUR. Daňový bonus: 100,00 EUR. Zrážky zo mzdy (exekúcia): 150,00 EUR. Tvorba sociálneho fondu: 32,40 EUR.",
        "Na výplatu spolu: 4 315,87 EUR."]),
        [{"pages": [1], "type": "payroll", "supplier": {}, "customer": {}, "summary": "Rekapitulácia miezd za november 2026", "unreadable": [], "confidence": 0.93, "lines": [], "payroll": pay}], "payroll")
    # 11. dobropis k faktúre č. 1 (vrátený toner): sumy záporné, pôvodná faktúra sa nájde podľa čísla
    sup = {"name": "Papiernictvo Vzor, s. r. o.", "addr": "Obchodná 12, 811 06 Bratislava", "ico": "99000031", "dic": "2099000031", "ic_dph": "SK2099000031", "iban": "SK6402000000001000000031"}
    ls = [("Vrátený toner do tlačiarne", 64.50, 23)]
    add("dobropis_papiernictvo.pdf", invoice("Dobropis", "D2026012", sup, ME, "2026-12-15", "2026-12-29", ls, "2026012", "Opravná faktúra k faktúre č. 20260471."),
        [_inv_answer("credit_note", "D2026012", sup, cus_me, "2026-12-15", "2026-12-29", ls, "2026012", "Dobropis za vrátený toner", ref_number="20260471")], "book")
    # 12. faktúra vo Worde a vyúčtovanie v Exceli: model dostane text súboru
    prek = {"name": "Preklady Vzor, s. r. o.", "addr": "Jazyková 3, 040 01 Košice", "ico": "99000091", "dic": "2099000091", "iban": "SK1209000000005000000091"}
    ls = [("Preklad zmluvy do angličtiny, 12 normostrán", 216.00, 0)]
    add("faktura_preklady.docx", docx(["Faktúra č. 2026-0158", f"Dodávateľ: {prek['name']}, {prek['addr']}, IČO {prek['ico']}, DIČ {prek['dic']}. Nie sme platiteľ DPH.",
                                       f"Odberateľ: {ME['name']}, IČO {ME['ico']}, IČ DPH {ME['ic_dph']}", "Dátum vystavenia: 10.12.2026   Splatnosť: 24.12.2026   Variabilný symbol: 20260158",
                                       f"IBAN: {prek['iban']}"], [["Položka", "Množstvo", "Cena", "Spolu"], ["Preklad zmluvy do angličtiny", "12 NS", "18,00", "216,00"], ["Spolu na úhradu", "", "", "216,00 EUR"]]),
        [_inv_answer("invoice", "2026-0158", prek, cus_me, "2026-12-10", "2026-12-24", ls, "20260158", "Faktúra za preklad zmluvy")], "book")
    sprava = {"name": "Správa budov Vzor, s. r. o.", "addr": "Domová 7, 811 01 Bratislava", "ico": "99000092", "dic": "2099000092", "ic_dph": "SK2099000092", "iban": "SK3311000000002900000092"}
    ls = [("Upratovanie spoločných priestorov 11/2026", 90.00, 23), ("Odvoz odpadu 11/2026", 35.00, 23)]
    add("vyuctovanie_sluzieb_2026-11.xlsx", xlsx([["Faktúra č.", "FV2611045", "", "Variabilný symbol", "2611045"], ["Dodávateľ", sprava["name"], "IČO", sprava["ico"], "IČ DPH", sprava["ic_dph"]],
                                                  ["Odberateľ", ME["name"], "IČO", ME["ico"], "IČ DPH", ME["ic_dph"]], ["Vystavená", "2026-12-03", "Splatná", "2026-12-17", "IBAN", sprava["iban"]], [],
                                                  ["Položka", "Základ", "DPH %", "DPH", "Spolu"], ["Upratovanie spoločných priestorov 11/2026", 90.0, 23, 20.7, 110.7],
                                                  ["Odvoz odpadu 11/2026", 35.0, 23, 8.05, 43.05], ["Spolu", 125.0, "", 28.75, 153.75]]),
        [_inv_answer("invoice", "FV2611045", sprava, cus_me, "2026-12-03", "2026-12-17", ls, "2611045", "Vyúčtovanie služieb správy budovy 11/2026")], "book")
    # 13. dva bloky na jednej fotke: dva doklady z jedného súboru
    r1 = receipt_png("Železiarstvo Vzor", "99000093", "SK2099000093", "12.12.2026 10:41", [("Skrutky 4x40, 200 ks", 7.90), ("Vŕtačka príklepová", 89.00)], 23, "kartou")
    r2 = receipt_png("Kvetinárstvo Vzor", "99000094", "SK2099000094", "12.12.2026 11:05", [("Kytica do kancelárie", 24.60)], 23, "v hotovosti")
    mk = lambda shop, ico, vat, total, name, pay: {"pages": [1], "type": "receipt", "supplier": {"name": shop, "ico": ico, "ic_dph": vat, "country": "SK"}, "customer": {}, "number": None, "vs": None,
        "date_issue": "2026-12-12", "currency": "EUR", "total": total, "lines": [{"name": name, "base": round(total / 1.23, 2), "rate": 23, "vat": round(total - round(total / 1.23, 2), 2)}],
        "payment": pay, "paid": True, "summary": name, "unreadable": [], "confidence": 0.9}
    add("foto_dva_bloky.jpg", two_photo(r1, r2), [mk("Železiarstvo Vzor", "99000093", "SK2099000093", 96.90, "Spojovací materiál a vŕtačka", "card"),
                                                  mk("Kvetinárstvo Vzor", "99000094", "SK2099000094", 24.60, "Kytica do kancelárie", "cash")], "book")
    # archív: tri z dokladov a systémový súbor, ktorý sa má vynechať
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for n in ("faktura_papiernictvo.pdf", "blok_phm.png", "zmluva_o_dielo.pdf"):
            zi = zipfile.ZipInfo("doklady 12-2026/" + n, date_time=(2026, 12, 14, 8, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(zi, files[n])
        z.writestr(zipfile.ZipInfo("__MACOSX/._faktura_papiernictvo.pdf", date_time=(2026, 12, 14, 8, 0, 0)), b"x")
    files["doklady_2026-12.zip"] = buf.getvalue()
    for name, data in files.items():
        (target / name).write_bytes(data)
    for name, ans in answers.items():
        key = hashlib.sha256(files[name]).hexdigest()[:20]
        (rec / f"read_{key}.json").write_text(json.dumps(ans, ensure_ascii=False, indent=1), encoding="utf8")
    (target / "ocakavane.json").write_text(json.dumps(expect, ensure_ascii=False, indent=1), encoding="utf8")
    return expect


def registers(target: Path, me: dict = ME) -> dict:
    """Doklady, z ktorých vznikajú záznamy v evidenciách (27. 12. 2026): faktúra za osobné auto, nájomná zmluva firmy a nájomná zmluva cudzích strán.
    Odpovede modelu sú v tvare, v akom ich model naozaj vracia, aj s kódom spolu s popisom. Vráti {názov súboru: obsah}."""
    rec = target / "zaznamy"
    rec.mkdir(parents=True, exist_ok=True)
    cus = {"name": me["name"], "ico": me["ico"], "dic": me.get("dic"), "ic_dph": me.get("ic_dph"), "person": False}
    out = {}
    shop = {"name": "Autosalón Vzor, s. r. o.", "addr": "Diaľničná 5, 821 04 Bratislava", "ico": "99000881", "dic": "2099000881", "ic_dph": "SK2099000881", "iban": "SK5402000000001000000881"}
    ls = [("Škoda Octavia, VIN TMBSKUSKA26000001, BA883XY", 28000.00, 23)]
    out["faktura_auto.pdf"] = (invoice("Faktúra", "2026883", shop, me, "2026-12-18", "2027-01-08", ls, "2026883", "Kategória vozidla M1."), [_inv_answer(
        "invoice", "2026883", shop, cus, "2026-12-18", "2027-01-08", ls, "2026883", "Faktúra za osobné motorové vozidlo Škoda Octavia Combi", records=[
            {"obj": "asset", "why": "kúpa vozidla", "fields": {"name": "Škoda Octavia Combi 2.0 TDI", "cost": 28000.00, "date_in": "2026-12-18", "account": "022 hnuteľné veci"}},
            {"obj": "vehicle", "why": "vozidlo z faktúry", "fields": {"plate": "BA 883 XY", "name": "Škoda Octavia Combi 2.0 TDI", "vin": "TMBSKUSKA26000001", "category": "M1 osobné vozidlo",
                                                                       "first_registration": "2026-12-18", "fuel": "std benzín alebo nafta", "ccm": 1968, "kw": 110}}])])
    lessor = {"name": "SKÚŠKA Prenájom techniky, s. r. o.", "ico": "99000883"}
    name = "Multifunkčné kopírovacie zariadenie MK-300, výrobné číslo 0883"
    out["zmluva_najom_kopirka.pdf"] = (text_pdf("Zmluva o operatívnom lízingu č. OL-883/2026", [
        f"Prenajímateľ: {lessor['name']}, Skúšobná 83, 811 01 Bratislava, IČO: {lessor['ico']}", f"Nájomca: {me['name']}, IČO: {me['ico']}",
        f"Predmet nájmu: {name}. Nájom sa začína 01.01.2027 a trvá 36 mesiacov.",
        "Mesačné nájomné 120,00 EUR bez DPH, prvá splátka 15.01.2027, ďalšie vždy k 15. dňu mesiaca, variabilný symbol 8832026. K nájomnému sa účtuje DPH 23 %.",
        "V Bratislave dňa 18.12.2026"]), [
        {"pages": [1], "type": "contract", "supplier": {}, "customer": {}, "number": "OL-883/2026", "date_issue": "2026-12-18", "currency": "EUR", "total": None, "lines": [],
         "parties": [{"name": lessor["name"], "ico": lessor["ico"], "role": "prenajímateľ"}, {"name": me["name"], "ico": me["ico"], "role": "nájomca"}],
         "records": [{"obj": "schedule", "why": "zmluva zakladá mesačné nájomné", "fields": {
             "kind": "op_lease nájom a operatívny lízing", "name": name, "partner": lessor["name"], "contract_no": "OL-883/2026", "vs": "8832026", "start_date": "2027-01-01",
             "first_due": "2027-01-15", "amount": 120.0, "n": 36, "vat_rate": 23}}],
         "summary": "Zmluva o operatívnom lízingu kopírovacieho zariadenia na 36 mesiacov", "unreadable": [], "confidence": 0.95}])
    out["zmluva_najom_cudzia.pdf"] = (text_pdf("Zmluva o nájme nebytových priestorov č. 7/2026", [
        "Prenajímateľ: Budovy Vzor, a. s., Domová 7, 811 01 Bratislava, IČO: 99000884", "Nájomca: Kvetinárstvo Vzor, s. r. o., Lipová 2, 917 01 Trnava, IČO: 99000094",
        "Predmetom nájmu je predajňa s výmerou 42 m2. Mesačné nájomné 350,00 EUR, splatné k 5. dňu mesiaca, prvá splátka 05.01.2027, nájom na 24 mesiacov.", "V Trnave dňa 15.12.2026"]), [
        {"pages": [1], "type": "contract", "supplier": {}, "customer": {}, "number": "7/2026", "date_issue": "2026-12-15", "currency": "EUR", "total": None, "lines": [],
         "parties": [{"name": "Budovy Vzor, a. s.", "ico": "99000884", "role": "prenajímateľ"}, {"name": "Kvetinárstvo Vzor, s. r. o.", "ico": "99000094", "role": "nájomca"}],
         "records": [{"obj": "schedule", "why": "zmluva zakladá mesačné nájomné", "fields": {"kind": "op_lease", "name": "Nájom predajne", "partner": "Budovy Vzor, a. s.", "first_due": "2027-01-05", "amount": 350.0, "n": 24}}],
         "summary": "Zmluva o nájme predajne na 24 mesiacov", "unreadable": [], "confidence": 0.95}])
    for data, docs in out.values():
        (rec / f"read_{hashlib.sha256(data).hexdigest()[:20]}.json").write_text(json.dumps({"documents": docs}, ensure_ascii=False, indent=1), encoding="utf8")
    return {n: x[0] for n, x in out.items()}


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "sample" / "ai"
    for name, dec in build(out).items():
        print(f"{dec:10} {name}")
    print("záznamy odpovedí:", out / "zaznamy")
