"""Priebežný výsledok pre klienta ako PDF na dve strany (bod 6, 25. 12. 2026): tie isté čísla ako na obrazovke klienta, v zelenej programu.

Strana 1: hlavička, štyri čísla, veta s výhľadom, stĺpce výnosov a výsledku (predošlý rok, len keď je v programe / doteraz / výhľad) a mesiace.
Strana 2: výnosy a náklady v prehľade, kam idú náklady, ako sme prišli k odhadu dane, ako počítame výhľad, poznámka účtovníka.
Čísla sú zo schválených dokladov (client.report_data); výhľad je statements.interim s doplnkami účtovníka. Grafy kreslí program sám.
lang = "en" dá anglické texty. Písmo Fira Sans je priložené v app/fonts (licencia SIL OFL, app/static/fonts/OFL.txt)."""
from __future__ import annotations

import datetime as dt
from pathlib import Path

FONTS = Path(__file__).parent / "fonts"
ACC, ACC2, PREV, COST = (11, 93, 75), (227, 239, 235), (185, 196, 192), (143, 163, 156)
INK, MUTE, LINE, BAD, WHITE = (23, 33, 30), (91, 102, 99), (221, 227, 224), (180, 35, 24), (255, 255, 255)
GROUPS_EN = {"material": "Material, energy and goods", "sluzby": "Services", "osobne": "Wages and contributions", "dane": "Taxes and fees",
             "odpisy": "Depreciation", "financne": "Interest and financial costs", "ine": "Other costs"}


def pdf(company: dict, data: dict, lang: str = "sk", prepared_by: str = "") -> bytes:
    from fpdf import FPDF
    en = lang == "en"
    t = lambda sk, e: e if en else sk
    year, it, st, prev, out = data["year"], data["interim"], data["state"], data.get("prev"), data.get("outlook")
    sep = "," if en else "\u00a0"
    n0 = lambda v: f"{abs(round(v)):,}".replace(",", sep).join(("-" if round(v) < 0 else "", ""))
    eur = lambda v: n0(v) + "\u00a0€"
    near = lambda v: eur(round(v / 100) * 100)
    date = lambda iso: dt.date.fromisoformat(iso).strftime("%d %b %Y" if en else "%d.%m.%Y")

    def short(v: float) -> str:
        a, sg = abs(v), "-" if v < 0 else ""
        dec = lambda x, d: f"{x:,.{d}f}".replace(",", " ").replace(".", "." if en else ",")
        if a >= 1e6:
            return f"{sg}{dec(a / 1e6, 2)} {t('mil.', 'm')}"
        if a >= 1e4:
            return f"{sg}{dec(a / 1e3, 0)} {t('tis.', 'k')}"
        if a >= 1e3:
            return f"{sg}{dec(a / 1e3, 1)} {t('tis.', 'k')}"
        return f"{sg}{dec(a, 0)}"

    class Doc(FPDF):
        def footer(self):
            self.set_y(-11)
            self.set_font("fs", "", 7.5)
            self.set_text_color(*MUTE)
            self.cell(0, 4, t("Odhad nie je daňové priznanie. Čísla sa spresnia po zaúčtovaní všetkých dokladov roka.",
                              "An estimate, not a tax return. The figures will change as the remaining documents of the year are booked."), align="L")
            self.cell(0, 4, f"{self.page_no()} / {{nb}}", align="R")

    f = Doc(format="A4")
    f.add_font("fs", "", str(FONTS / "FiraSans-Regular.ttf"))
    f.add_font("fs", "B", str(FONTS / "FiraSans-SemiBold.ttf"))
    f.set_margins(14, 12, 14)
    f.set_auto_page_break(False)
    f.alias_nb_pages()
    f.set_title(t(f"Priebežný výsledok {year} - {company['name']}", f"Interim result {year} - {company['name']}"))
    L, W = 14, 182

    def text(x, y, s, size=9, bold=False, color=INK, align="L", w=0):
        f.set_font("fs", "B" if bold else "", size)
        f.set_text_color(*color)
        f.set_xy(x, y)
        f.cell(w, size * 0.42, s, align=align)

    def para(x, y, w, s, size=9, color=INK, lh=4.4, md=False):
        f.set_font("fs", "", size)
        f.set_text_color(*color)
        f.set_xy(x, y)
        f.multi_cell(w, lh, s, markdown=md, align="L", new_x="LEFT", new_y="NEXT")
        return f.get_y()

    def box(x, y, w, h, fill=WHITE, line=LINE, r=1.6):
        f.set_fill_color(*fill)
        f.set_draw_color(*line)
        f.set_line_width(0.2)
        f.rect(x, y, w, h, style="DF", round_corners=True, corner_radius=r)

    def bar(x, y, w, h, kind):
        """Stĺpec: now = zelená, prev = sivá, cost = sivozelená, out = šrafovaná (výhľad)."""
        if h < 0.3 and w > h:
            h = 0.3
        if kind != "out":
            f.set_fill_color(*{"now": ACC, "prev": PREV, "cost": COST}[kind])
            f.rect(x, y, w, h, style="F")
            return
        f.set_fill_color(*ACC2)
        f.rect(x, y, w, h, style="F")
        f.set_draw_color(*ACC)
        f.set_line_width(0.45)
        with f.rect_clip(x, y, w, h):
            k = -h
            while k < w:
                f.line(x + k, y + h, x + k + h, y)
                k += 1.7
        f.set_line_width(0.25)
        f.rect(x, y, w, h, style="D")

    def heading(x, y, s, sub=""):
        text(x, y, s, 10.5, True, ACC)
        if sub:
            text(x, y + 5, sub, 7.5, False, MUTE)

    def legend(x, y, items):
        for kind, label in items:
            if kind == "line":
                f.set_draw_color(*INK)
                f.set_line_width(0.4)
                f.set_dash_pattern(dash=0.9, gap=0.6)
                f.line(x, y + 1.5, x + 4, y + 1.5)
                f.set_dash_pattern()
                x += 5.2
            else:
                bar(x, y, 3, 3, kind)
                x += 4.2
            text(x, y - 0.2, label, 7.5, False, MUTE)
            x += f.get_string_width(label) + 5

    def bars(x, y, w, h, items):
        """Zvislé stĺpce [(popis, hodnota, druh)]: nula je čiara, strata ide pod ňu."""
        vals = [v for _, v, _ in items]
        mx, mn = max(0, *vals), min(0, *vals)
        top, bot, pad = 6, 9, 4
        ph = h - top - bot
        sc = (ph - (pad if mx > 0 else 0) - (pad if mn < 0 else 0)) / ((mx - mn) or 1)
        y0 = y + top + (pad if mx > 0 else 0) + mx * sc
        slot = w / len(items)
        bw = min(17, slot * 0.56)
        for i, (label, v, kind) in enumerate(items):
            cx = x + slot * i + slot / 2
            bh = max(abs(v) * sc, 0.3)
            by = y0 - bh if v >= 0 else y0
            bar(cx - bw / 2, by, bw, bh, kind)
            text(cx - slot / 2, by - 4.6 if v >= 0 else by + bh + 1, short(v), 8.5, True, INK, "C", slot)
            for j, ln in enumerate(label.split("\n")):
                text(cx - slot / 2, y + h - bot + 1.4 + j * 3.6, ln, 7.5, False, MUTE, "C", slot)
        f.set_draw_color(154, 166, 162)
        f.set_line_width(0.25)
        f.line(x + 1, y0, x + w - 1, y0)

    def months(x, y, w, h):
        ms, pm = data["months"], prev["months"] if prev else None
        left, bot, top = 13, 6, 3
        ph = h - top - bot
        mx = max([1] + [max(m["revenue"], m["costs"]) for m in ms] + ([m["revenue"] for m in pm] if pm else []))
        yy = lambda v: y + top + ph - max(v, 0) / mx * ph
        slot = (w - left) / 12
        bw = slot * 0.34
        f.set_line_width(0.2)
        for fr in (0.5, 1):
            f.set_draw_color(*LINE)
            f.line(x + left, yy(mx * fr), x + w, yy(mx * fr))
            text(x, yy(mx * fr) - 1.6, short(mx * fr), 7, False, MUTE, "R", left - 1.5)
        text(x, yy(0) - 1.6, "0", 7, False, MUTE, "R", left - 1.5)
        for i, m in enumerate(ms):
            x0 = x + left + slot * i + slot / 2
            if m["m"] <= data["last_month"] or m["revenue"] or m["costs"]:
                bar(x0 - bw - 0.2, yy(m["revenue"]), bw, y + top + ph - yy(m["revenue"]), "now")
                bar(x0 + 0.2, yy(m["costs"]), bw, y + top + ph - yy(m["costs"]), "cost")
            if pm and pm[i]["revenue"]:
                f.set_draw_color(*INK)
                f.set_line_width(0.4)
                f.set_dash_pattern(dash=0.9, gap=0.6)
                f.line(x0 - bw - 0.8, yy(pm[i]["revenue"]), x0 + bw + 0.8, yy(pm[i]["revenue"]))
                f.set_dash_pattern()
            text(x0 - slot / 2, y + h - bot + 1.6, str(m["m"]), 7.5, False, MUTE, "C", slot)
        f.set_draw_color(154, 166, 162)
        f.set_line_width(0.25)
        f.line(x + left, y + top + ph, x + w, y + top + ph)

    # ------------------------------------------------------------------ strana 1
    f.add_page()
    f.set_fill_color(*ACC)
    f.rect(0, 0, 210, 34, style="F")
    text(L, 9, t(f"PRIEBEŽNÝ VÝSLEDOK {year}", f"INTERIM RESULT {year}"), 8.5, False, (190, 226, 214))
    text(L, 15, company["name"], 17, True, WHITE)
    text(L, 25, t(f"Stav k {date(data['as_of'])} z dokladov zaúčtovaných do {date(it['last_posted'])}", f"As of {date(data['as_of'])}, from documents booked up to {date(it['last_posted'])}"), 8.5, False, (214, 236, 228))
    vh, pvh = it["vh"], it["proj_vh"]
    ps = lambda v: t("zisk" if v >= 0 else "strata", "profit" if v >= 0 else "loss")
    tiles = [(t("Výnosy doteraz", "Revenue so far"), eur(it["vynosy"]), t(f"náklady {eur(it['naklady'])}", f"costs {eur(it['naklady'])}"), False),
             (t("Výsledok doteraz", "Result so far"), eur(abs(vh)), t(f"{ps(vh)} pred zdanením", f"{ps(vh)} before tax"), vh < 0)]
    if out:
        tiles.append((t("Výhľad na celý rok", "Full-year outlook"), eur(abs(pvh)), t(f"{ps(pvh)} pred zdanením", f"{ps(pvh)} before tax"), pvh < 0))
    else:
        tiles.append((t("Náklady", "Costs"), eur(it["naklady"]), t("bez dane z príjmov", "without income tax"), False))
    tiles.append((t("Odhad dane z príjmov", "Income tax estimate"), eur(it["odhad_dane"]), t(f"za rok {year}", f"for {year}"), False))
    tw = (W - 3 * 4) / 4
    for i, (label, val, sub, bad) in enumerate(tiles):
        x = L + i * (tw + 4)
        hl = i == len(tiles) - 2
        box(x, 40, tw, 23, ACC2 if hl else WHITE, (197, 221, 213) if hl else LINE)
        text(x + 3, 43, label.upper(), 6.8, False, MUTE)
        text(x + 3, 48.5, val, 14.5, True, BAD if bad else (ACC if hl else INK))
        text(x + 3, 57, sub, 7.5, False, MUTE)
    # veta
    if out:
        lead = t(f"Pri doterajšom tempe skončí rok {year} **{'ziskom' if pvh >= 0 else 'stratou'} približne {near(abs(pvh))}**{' pred zdanením' if pvh >= 0 else ''}",
                 f"At the pace so far, {year} will end with **a {'profit' if pvh >= 0 else 'loss'} of about {near(abs(pvh))}**{' before tax' if pvh >= 0 else ''}")
        if prev:
            d = pvh - prev["result"]
            lead += t(f", čo je o {near(abs(d))} {'lepšie' if d >= 0 else 'horšie'} ako v roku {prev['year']}", f", which is {near(abs(d))} {'better' if d >= 0 else 'worse'} than in {prev['year']}")
    else:
        lead = t(f"Rok {year} má pred uzávierkou **{ps(vh)} {eur(abs(vh))}** pred zdanením", f"Before closing, {year} shows **a {ps(vh)} of {eur(abs(vh))}** before tax")
    lead += t(f". Odhad dane z príjmov je {near(it['odhad_dane'])}.", f". The income tax estimate is {near(it['odhad_dane'])}.")
    f.set_font("fs", "", 10.5)
    hgt = len(f.multi_cell(W - 9, 5.2, lead, markdown=True, dry_run=True, output="LINES")) * 5.2 + 6
    box(L, 68, W, hgt, WHITE, LINE, 1.2)
    f.set_fill_color(*ACC)
    f.rect(L, 68, 1.3, hgt, style="F")
    para(L + 5, 71, W - 9, lead, 10.5, INK, 5.2, md=True)
    y = 68 + hgt + 5
    # dva grafy vedľa seba
    cw, ch = (W - 6) / 2, 86
    cmp = lambda now, pv, o: ([(str(prev["year"]), pv, "prev")] if prev else []) + [(t(f"{year}\ndoteraz", f"{year}\nso far"), now, "now")] + ([(t(f"{year}\nvýhľad", f"{year}\noutlook"), o, "out")] if out else [])
    for i, (title, sub, items) in enumerate([
            (t("Výnosy", "Revenue"), t("Koľko firma utŕžila a koľko utŕži, ak vydrží doterajšie tempo", "What the company earned and will earn at the pace so far") if out else t("Koľko firma utŕžila", "What the company earned"),
             cmp(it["vynosy"], prev and prev["revenue"], it["proj_vynosy"])),
            (t("Výsledok pred zdanením", "Result before tax"), t("Zisk je nad čiarou, strata pod čiarou", "Profit above the line, loss below it"), cmp(vh, prev and prev["result"], pvh))]):
        x = L + i * (cw + 6)
        box(x, y, cw, ch)
        heading(x + 4, y + 3.5, title, sub)
        bars(x + 4, y + 13, cw - 8, ch - 16, items)
    y += ch + 5
    mh = min(297 - 16 - y, 90)
    box(L, y, W, mh)
    heading(L + 4, y + 3.5, t("Výnosy a náklady po mesiacoch", "Revenue and costs by month"))
    legend(L + 4, y + mh - 6.5, [("now", t(f"výnosy {year}", f"revenue {year}")), ("cost", t(f"náklady {year}", f"costs {year}"))] + ([("line", t(f"výnosy {prev['year']}", f"revenue {prev['year']}"))] if prev else []))
    months(L + 4, y + 10, W - 8, mh - 19)

    # ------------------------------------------------------------------ strana 2
    f.add_page()
    text(L, 12, company["name"], 8.5, False, MUTE)
    text(L, 12, t(f"Priebežný výsledok {year}", f"Interim result {year}"), 8.5, False, MUTE, "R", W)
    f.set_draw_color(*LINE)
    f.line(L, 17.5, L + W, 17.5)
    y = 22
    # tabuľka
    heading(L, y, t("Výnosy a náklady v prehľade", "Revenue and costs at a glance"))
    y += 7
    cols = ([str(prev["year"])] if prev else []) + [t(f"{year} doteraz", f"{year} so far")] + ([t(f"{year} výhľad", f"{year} outlook")] if out else [])
    cwid, lw = 30, W - 30 * len(cols)
    f.set_fill_color(*ACC2)
    f.rect(L, y, W, 6, style="F")
    for i, c in enumerate(cols):
        text(L + lw + i * cwid, y + 1.3, c, 8, True, INK, "R", cwid - 2)
    y += 6
    groups = data["cost_groups"]

    def row(label, vals, bold=False, rule=False):
        nonlocal y
        if rule:
            f.set_draw_color(*INK)
            f.set_line_width(0.25)
            f.line(L, y, L + W, y)
        text(L + 2, y + 1.3, label, 8.5, bold)
        for i, v in enumerate(vals):
            text(L + lw + i * cwid, y + 1.3, "" if v is None else n0(v), 8.5, bold, BAD if (v or 0) < 0 and bold else INK, "R", cwid - 2)
        y += 5.6
        f.set_draw_color(*LINE)
        f.set_line_width(0.15)
        f.line(L, y, L + W, y)
    v3 = lambda p, now, o: ([p] if prev else []) + [now] + ([o] if out else [])
    row(t("Výnosy", "Revenue"), v3(prev and prev["revenue"], it["vynosy"], it["proj_vynosy"]), True)
    for g in groups:
        row("   " + (GROUPS_EN.get(g["key"], g["label"]) if en else g["label"]), v3(g["prev"], g["amount"], None))
    row(t("Náklady spolu", "Total costs"), v3(prev and prev["costs"], it["naklady"], it["proj_naklady"]), True)
    row(t("Výsledok pred zdanením", "Result before tax"), v3(prev and prev["result"], vh, pvh), True, True)
    text(L, y + 1.2, t("v eurách, náklady bez dane z príjmov", "in euros, costs without income tax") + (t("; výhľad sa po skupinách nákladov nepočíta", "; the outlook is not broken down by cost group") if out else ""), 7.3, False, MUTE)
    y += 9
    # kam idú náklady + odhad dane vedľa seba
    hw = (W - 6) / 2
    top = y
    heading(L, y, t("Kam idú náklady", "Where the costs go"))
    y += 8
    rows = sorted(groups, key=lambda g: -g["amount"])
    mx = max([1] + [max(g["amount"], g["prev"] or 0) for g in rows])
    pw = hw - 22
    for g in rows:
        text(L, y, GROUPS_EN.get(g["key"], g["label"]) if en else g["label"], 8.5)
        wb = max(g["amount"], 0) / mx * pw
        bar(L, y + 4.4, max(wb, 0.4), 2.8, "now")
        text(L + wb + 1.5, y + 3.9, short(g["amount"]), 8, True)
        if prev and g["prev"]:
            wa = max(g["prev"], 0) / mx * pw
            bar(L, y + 7.9, max(wa, 0.4), 1.8, "prev")
            text(L + wa + 1.5, y + 7, short(g["prev"]), 7, False, MUTE)
        y += 13 if prev else 10
    if prev:
        legend(L, y, [("now", str(year)), ("prev", str(prev["year"]))])
        y += 6
    left_end = y
    # odhad dane
    x, y = L + hw + 6, top
    heading(x, y, t("Ako sme prišli k odhadu dane", "How the tax estimate was reached"))
    y += 8

    def trow(label, val, bold=False, rule=False):
        nonlocal y
        if rule:
            f.set_draw_color(*INK)
            f.set_line_width(0.25)
            f.line(x, y - 0.4, x + hw, y - 0.4)
        text(x, y, label, 8.5, bold)
        text(x, y, val, 8.5, bold, INK, "R", hw)
        y += 5.4
    trow(t("Výhľad výsledku pred zdanením", "Outlook of the result before tax") if out else t("Výsledok pred zdanením", "Result before tax"), eur(pvh))
    if it["pripocitatelne"]:
        trow(t("+ náklady, ktoré daň neuzná", "+ costs not recognised for tax"), eur(it["pripocitatelne"]))
    if it["odpocitatelne"]:
        trow(t("- položky, ktoré základ znižujú", "- items reducing the tax base"), eur(-it["odpocitatelne"]))
    trow(t("Základ dane (odhad)", "Tax base (estimate)"), eur(it["zaklad_dane"]), True, True)
    rate = f"{it['sadzba']:g}".replace(".", "." if en else ",")
    trow(t(f"Daň {rate} % zo základu", f"Tax at {rate} % of the base"), eur(it["dan_zo_zakladu"]))
    if it["minimalna_dan"] > it["dan_zo_zakladu"]:
        trow(t("Minimálna daň pri týchto výnosoch", "Minimum tax at this revenue"), eur(it["minimalna_dan"]))
    trow(t(f"Odhad dane z príjmov za rok {year}", f"Income tax estimate for {year}"), eur(it["odhad_dane"]), True, True)
    y = para(x, y + 1, hw, t("Sadzba a minimálna daň sú určené podľa výhľadu výnosov. Odpočet daňovej straty z minulých rokov a úpravy, ktoré sa robia až v priznaní, v odhade nie sú.",
                             "The rate and the minimum tax follow from the revenue outlook. The deduction of tax losses of earlier years and adjustments made only in the tax return are not in the estimate."), 7.5, MUTE, 3.6)
    y = max(left_end, y) + 6
    # ako počítame výhľad
    if out:
        heading(L, y, t("Ako počítame výhľad", "How the outlook is counted"))
        md = f"{it['months_done']:.1f}".replace(".", "." if en else ",")
        s = t(f"Výnosy a náklady zaúčtované do {date(it['last_posted'])} sú dopočítané rovnomerne do konca roka (zaúčtovaných je {md} z 12 mesiacov). ",
              f"Revenue and costs booked up to {date(it['last_posted'])} are extended evenly to the end of the year ({md} of 12 months are booked). ")
        if it["known_future_costs"]:
            s += t(f"Náklady zo zmlúv a odpisov, ktoré do konca roka poznáme presne ({eur(it['known_future_costs'])}), sa nedopočítavajú, ale pripočítajú v skutočnej výške. ",
                   f"Costs from contracts and depreciation known exactly until the year end ({eur(it['known_future_costs'])}) are not extended but added at their real amount. ")
        y = para(L, y + 6, W, s, 8.5, INK, 4.2)
        if st["items"]:
            y = para(L, y + 1.5, W, t("Do výhľadu je navyše pripočítané to, čo v účtovníctve ešte nie je:", "The outlook also includes what is not in the books yet:"), 8.5, INK, 4.2)
            for i in st["items"]:
                kind = t("výnos", "revenue") if i["kind"] == "revenue" else t("náklad", "cost")
                text(L + 3, y + 0.6, f"{kind}: {i['text']}", 8.5)
                text(L, y + 0.6, eur(i["amount"]), 8.5, False, INK, "R", W)
                y += 4.8
        y += 5
    if st["note"]:
        heading(L, y, t("Poznámka účtovníka", "Accountant's note"))
        y = para(L, y + 6, W, st["note"], 8.5, INK, 4.2) + 5
    f.set_draw_color(*LINE)
    f.line(L, 276, L + W, 276)
    made = t(f"Pripravené {dt.date.today().strftime('%d.%m.%Y')}", f"Prepared on {dt.date.today().strftime('%d %b %Y')}")
    text(L, 278, (t("Pripravil: ", "Prepared by: ") + prepared_by + ". " if prepared_by else "") + made + ".", 8, False, MUTE)
    return bytes(f.output())
