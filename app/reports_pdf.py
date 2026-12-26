"""Pracovný PDF prehľad priznania DPPO po riadkoch. Účtovná závierka na tlačive finančnej správy je vo forms_pdf.py."""
from __future__ import annotations

from pathlib import Path

from .efiling import sk_date

FONTS = Path(__file__).parent / "fonts"


def _pdf(footer_text: str, orientation: str = "P"):
    from fpdf import FPDF

    class Doc(FPDF):
        def footer(self):
            self.set_y(-10)
            self.set_font("dv", "", 7)
            self.set_text_color(110)
            self.cell(0, 4, footer_text, align="L")
            self.cell(0, 4, f"Strana {self.page_no()} / {{nb}}", align="R")
            self.set_text_color(0)

    f = Doc(orientation=orientation, format="A4")
    f.add_font("dv", "", str(FONTS / "DejaVuSans.ttf"))
    f.add_font("dv", "B", str(FONTS / "DejaVuSans-Bold.ttf"))
    f.set_margins(12, 12, 12)
    f.set_auto_page_break(True, 14)
    f.alias_nb_pages()
    return f


def _num(v) -> str:
    v = int(round(v or 0))
    return f"{v:,}".replace(",", " ") if v else ""


def _eur(v) -> str:
    return f"{float(v or 0):,.2f}".replace(",", " ").replace(".", ",")


def _table(f, title: str, head: list[str], widths: list[float], rows: list[tuple[list[str], bool]], text_cols: int = 2, new_page: bool = True) -> None:
    from fpdf.fonts import FontFace
    if new_page:
        f.add_page()
    else:
        f.ln(4)
    f.set_font("dv", "B", 11)
    f.cell(0, 7, title, new_x="LMARGIN", new_y="NEXT")
    f.ln(1)
    f.set_font("dv", "", 7.5)
    f.set_draw_color(150)
    bold, grey = FontFace(emphasis="BOLD"), FontFace(emphasis="BOLD", fill_color=(232, 236, 233))
    align = tuple("LEFT" if i < text_cols else "RIGHT" for i in range(len(head)))
    with f.table(col_widths=tuple(widths), text_align=align, line_height=3.8, headings_style=grey, padding=0.8, repeat_headings=1) as t:
        h = t.row()
        for x in head:
            h.cell(x)
        for cells, strong in rows:
            r = t.row()
            for x in cells:
                r.cell(str(x), style=bold if strong else None)


def dppo_pdf(company: dict, tax: dict) -> bytes:
    """Prehľad priznania DPPO po riadkoch: II. časť, tabuľka A, tabuľka D a položky z denníka. Pracovný výtlačok, nie tlačivo."""
    f = _pdf(f"{company['name']} - daň z príjmov právnickej osoby {tax['year']}")
    L, R = tax["labels"], tax["rows"]
    rows = [([k[1:], L.get(k, ""), (f"{int(R[k])} %" if k == "r550" else _eur(R[k]))], k in ("r100", "r200", "r300", "r400", "r500", "r600", "r800", "r1050", "r1100", "r1101"))
            for k in sorted(R, key=lambda x: int(x[1:])) if R[k] or k in ("r100", "r200", "r300", "r400", "r500", "r550", "r560", "r600", "r800", "r810", "r1050", "r1100")]
    _table(f, f"Daň z príjmov právnickej osoby za rok {tax['year']} - II. časť priznania", ["Riadok", "Položka", "EUR"], [16, 140, 30], rows)
    f.ln(3)
    f.set_font("dv", "", 8)
    f.multi_cell(0, 4, f"{company['name']}, DIČ {company.get('dic') or ''}. Mikrodaňovník: {'áno' if tax['mikro'] else 'nie'}. "
                       f"Zaúčtovanie dane: 591 / 341 {_eur(tax['zauctovanie']['amount'])}.", new_x="LMARGIN", new_y="NEXT")
    names = {r["code"]: r["text"] for r in tax["row_codes"]}
    a = [([k[1:].lstrip("0"), names.get("A" + k[1:].lstrip("0"), "Úhrn r. 1 až 16 (k r. 130)"), _eur(v)], k == "r17") for k, v in tax["tabA"].items() if v]
    if a:
        _table(f, "Tabuľka A - položky, ktoré nie sú daňovými výdavkami", ["Riadok", "Položka", "EUR"], [16, 140, 30], a, new_page=False)
    if tax["tabD"]:
        _table(f, "Tabuľka D - evidencia a odpočet daňovej straty (§ 30)", ["Obdobie", "Strata spolu", "Odpočet v období", "Zostáva na odpočet"], [66, 40, 40, 40],
               [([f"{l['od']} - {l['do']}", _eur(l["r01"]), _eur(l["r02"]), _eur(l["r03"])], False) for l in tax["tabD"]], text_cols=1, new_page=False)
    if tax["items"]:
        _table(f, "Položky upravujúce základ dane z denníka", ["Dátum", "Doklad", "Text", "Riadok", "PP", "OP"], [18, 26, 82, 16, 22, 22],
               [([sk_date(i["date"]), i["doc"] or "", (i["text"] or "") + (f" ({i['dppo_note']})" if i.get("dppo_note") else ""),
                  i["row"], _eur(i["pp"]) if i["pp"] else "", _eur(i["op"]) if i["op"] else ""], False) for i in tax["items"]], text_cols=4, new_page=False)
    return bytes(f.output())


def vat_records_pdf(company: dict, rec: dict) -> bytes:
    """Záznamy DPH podľa § 70 zákona o DPH za zdaňovacie obdobie: doklady v členení podľa § 70 ods. 1 a rekapitulácia na riadky priznania."""
    import datetime as dt
    f = _pdf(f"{company['name']} - záznamy DPH podľa § 70 zákona o DPH za {rec['label']}", "L")
    cols = [("Dodanie", 17, "L"), ("Doklad", 24, "L"), ("Číslo faktúry", 27, "L"), ("Partner", 58, "L"), ("IČ DPH", 26, "L"), ("Kód", 14, "L"),
            ("Sadzba", 12, "R"), ("Základ", 23, "R"), ("Daň", 21, "R"), ("Odpočítané", 21, "R"), ("Riadky DP", 18, "L"), ("KV", 9, "L")]
    H = 4.4

    def fit(text: str, w: float) -> str:
        text = str(text or "")
        if f.get_string_width(text) <= w - 1.6:
            return text
        while text and f.get_string_width(text + "…") > w - 1.6:
            text = text[:-1]
        return text + "…"

    def line(vals, bold=False, fill=False):
        f.set_font("dv", "B" if bold else "", 7)
        for (t, w, a), v in zip(cols, vals):
            f.cell(w, H, fit(v, w), align=a, fill=fill)
        f.ln(H)

    def head(title: str, cont: bool = False):
        f.set_font("dv", "B", 9)
        f.cell(0, 6, title + (" - pokračovanie" if cont else ""), new_x="LMARGIN", new_y="NEXT")
        f.set_fill_color(232, 236, 233)
        line([c[0] for c in cols], bold=True, fill=True)

    f.add_page()
    f.set_font("dv", "B", 13)
    f.cell(0, 7, f"Záznamy podľa § 70 zákona o DPH za {rec['label']}", new_x="LMARGIN", new_y="NEXT")
    f.set_font("dv", "", 8)
    f.cell(0, 4.5, f"{company['name']}, IČ DPH {company.get('ic_dph') or ''}, {' '.join(str(v) for v in (company.get('street'), company.get('street_no')) if v)}, {' '.join(str(v) for v in (company.get('zip'), company.get('city')) if v)}",
           new_x="LMARGIN", new_y="NEXT")
    f.cell(0, 4.5, f"Zdaňovacie obdobie: {rec['label']}. Odpočítanie dane uvedené v záznamoch je vykonané v tomto zdaňovacom období. "
                   f"Vyhotovené {dt.date.today().strftime('%d.%m.%Y')}.", new_x="LMARGIN", new_y="NEXT")
    f.ln(2)
    limit = f.h - 16
    for s in rec["sections"]:
        if f.get_y() + 6 + 3 * H > limit:
            f.add_page()
        head(s["title"])
        for r in s["rows"]:
            if f.get_y() + H > limit:
                f.add_page()
                head(s["title"], True)
            inv = r["inv"] + (f" ({r['note']})" if r["note"] else "")
            line([sk_date(r["date"]), r["doc"], inv, r["partner"], r["ic_dph"], r["code"], f"{r['rate']:g} %" if r["rate"] else "",
                  _eur(r["z"]), _eur(r["d"]) if r["d"] or r["rate"] else "", _eur(r["o"]) if r["side"] in ("in", "rc") else "", r["rows"], r["kv"]])
        f.set_draw_color(150)
        f.line(f.l_margin, f.get_y(), f.l_margin + sum(c[1] for c in cols), f.get_y())
        ins = any(r["side"] in ("in", "rc") for r in s["rows"])
        line(["", "", "", f"Spolu ({len(s['rows'])})", "", "", "", _eur(s["z"]), _eur(s["d"]), _eur(s["o"]) if ins else "", "", ""], bold=True)
        f.ln(3)
    if not rec["sections"]:
        f.set_font("dv", "", 9)
        f.cell(0, 6, "V tomto zdaňovacom období nie sú žiadne záznamy.", new_x="LMARGIN", new_y="NEXT")
    if f.get_y() + 12 + (len(rec["recap"]) + 4) * H > limit:
        f.add_page()
    f.set_font("dv", "B", 9)
    f.cell(0, 6, "Rekapitulácia na riadky daňového priznania", new_x="LMARGIN", new_y="NEXT")
    for r in rec["recap"]:
        f.set_font("dv", "B" if r["row"] in ("17", "32", "33") else "", 7.5)       # noqa: E501
        f.cell(14, H, r["row"])
        f.cell(120, H, r["label"])
        f.cell(28, H, _eur(r["amount"]), align="R", new_x="LMARGIN", new_y="NEXT")
    f.ln(1.5)
    f.set_font("dv", "", 7.5)
    f.multi_cell(0, 4, f"Kontrola: daň zo záznamov {_eur(rec['tax_records'])}, riadky 17 a 25 priznania {_eur(rec['tax_return'])}; odpočítaná daň zo záznamov "
                       f"{_eur(rec['ded_records'])}, riadky 18, 18a a 19 priznania po oprave v riadku 28 {_eur(rec['ded_return'])}. "
                       + ("Záznamy súhlasia s priznaním." if rec["agrees"] else "POZOR: záznamy nesúhlasia s priznaním - skontroluj riadky bez kódu DPH alebo bez označenia základ / daň.")
                       + " Záznamy sa uchovávajú do konca kalendárneho roka, v ktorom uplynie desať rokov od skončenia roka, ktorého sa týkajú (§ 70 ods. 11 písm. a) zákona o DPH).",
                 new_x="LMARGIN", new_y="NEXT")
    return bytes(f.output())
