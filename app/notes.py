"""Poznámky k účtovnej závierke pre mikro účtovnú jednotku (Poznámky Úč MÚJ 3 - 01) a malú účtovnú jednotku (Poznámky Úč PODV 3 - 01).

Obsah je podľa prílohy č. 1 opatrenia MF SR č. MF/15464/2013-74 (mikro, v znení MF/18008/2014-74 a MF/14775/2017-74) a prílohy č. 1
opatrenia MF SR č. MF/23378/2014-74 (malé, v znení MF/19927/2015-74 a MF/14774/2017-74). Uvádzajú sa len informácie, pre ktoré má
účtovná jednotka obsahovú náplň (§ 4 ods. 2 oboch opatrení); sumy sú v celých eurách (§ 4 ods. 3, resp. ods. 4).

Čo vie program sám: názov a sídlo, spôsoby ocenenia len pre majetok a záväzky, ktoré firma naozaj má (podľa zostatkov účtov),
odpisový plán z evidencie majetku, záväzky so splatnosťou nad päť rokov a budúce nájomné z kalendárov zmlúv, kapitálový fond
z príspevkov (účet 413). Čo sa dopĺňa ručne a ukladá pre firmu a rok: priemerný prepočítaný počet zamestnancov, nepretržité
pokračovanie v činnosti a voliteľné texty k ostatným bodom. Text predvoleného ocenenia vychádza z § 25 ods. 1 zákona o účtovníctve.
"""
from __future__ import annotations

import datetime as dt
import json

from . import db, ledger, schedules

FORMS = {"MUJ": "Poznámky Úč MÚJ 3 - 01", "POD": "Poznámky Úč PODV 3 - 01"}
# ručne dopĺňané údaje: kľúč -> (popis v obrazovke, pre ktoré členenie, typ)
FIELDS = [
    ("employees", "Priemerný prepočítaný počet zamestnancov", "MUJ,POD", "num"),
    ("employees_prev", "Počet zamestnancov v predchádzajúcom období", "POD", "num"),
    ("going_concern", "Účtovná závierka je zostavená za predpokladu nepretržitého pokračovania v činnosti", "MUJ,POD", "bool"),
    ("gc_text", "Ak predpoklad nie je splnený: dôvod a použitý spôsob účtovania", "MUJ,POD", "text"),
    ("activity", "Opis vykonávanej činnosti", "POD", "text"),
    ("prev_approved", "Dátum schválenia účtovnej závierky za predchádzajúce obdobie", "POD", "date"),
    ("legal_reason", "Právny dôvod na zostavenie účtovnej závierky", "POD", "text"),
    ("group", "Konsolidovaný celok (prázdne = bod sa neuvádza)", "MUJ,POD", "text"),
    ("organs", "Záruky, pôžičky a iné plnenia členom orgánov", "MUJ,POD", "text"),
    ("valuation", "Vlastný text o oceňovaní (prázdne = text programu podľa účtov)", "MUJ,POD", "text"),
    ("depreciation", "Vlastný text o odpisovom pláne (prázdne = z evidencie majetku)", "MUJ,POD", "text"),
    ("changes", "Zmeny účtovných zásad a metód", "MUJ,POD", "text"),
    ("offbalance_tx", "Transakcie, ktoré sa neuvádzajú v súvahe", "POD", "text"),
    ("subsidies", "Dotácie a ich ocenenie", "MUJ,POD", "text"),
    ("errors", "Opravy významných chýb minulých období", "MUJ,POD", "text"),
    ("exceptional", "Náklady a výnosy výnimočného rozsahu alebo výskytu", "MUJ,POD", "text"),
    ("secured", "Zabezpečené záväzky: suma, opis a spôsob zabezpečenia", "MUJ,POD", "text"),
    ("own_shares", "Vlastné akcie", "MUJ,POD", "text"),
    ("obligations", "Finančné povinnosti nevykázané v súvahe (prázdne = budúce nájomné zo zmlúv)", "MUJ,POD", "text"),
    ("contingent", "Podmienené záväzky a podmienený majetok", "MUJ,POD", "text"),
    ("events", "Udalosti po dni, ku ktorému sa zostavuje účtovná závierka", "POD", "text"),
    ("extra", "Ďalšie informácie nad rámec povinného obsahu", "MUJ,POD", "text"),
]
DEFAULTS = {"going_concern": True, "legal_reason": "Účtovná závierka je zostavená ako riadna účtovná závierka k poslednému dňu účtovného obdobia."}


def _eur(v) -> str:
    return f"{int(round(v or 0)):,}".replace(",", " ") + " EUR"


def _sk(d: str | None) -> str:
    return ". ".join(str(int(x)) for x in reversed(d.split("-"))) if d else ""          # 20. 5. 2026, ako v nadpise poznámok


def saved(cid: int, year: int) -> dict:
    r = db.one("SELECT data FROM notes WHERE company_id=? AND year=?", (cid, year))
    return json.loads(r["data"]) if r else {}


def answers(cid: int, year: int) -> dict:
    """Uložené údaje roka; čo ešte nie je uložené, preberie sa z predchádzajúceho roka (texty sa medzi rokmi väčšinou nemenia)."""
    cur, prev = saved(cid, year), saved(cid, year - 1)
    out = {**DEFAULTS, **{k: v for k, v in prev.items() if k not in ("employees", "employees_prev", "prev_approved", "events", "exceptional", "errors")}, **cur}
    if "employees_prev" not in cur and prev.get("employees") not in (None, ""):
        out["employees_prev"] = prev["employees"]
    return out


def save(cid: int, year: int, data: dict, actor: str) -> dict:
    keys = {k: t for k, _, _, t in FIELDS}
    clean = dict(saved(cid, year))          # formulár mikro ÚJ neposiela polia malej ÚJ: čo neprišlo, ostáva uložené
    for k, v in (data or {}).items():
        if k not in keys:
            continue
        if keys[k] == "bool":
            clean[k] = bool(v)
        elif keys[k] == "num":
            s = str(v if v is not None else "").strip()
            if s == "":
                clean.pop(k, None)
                continue
            n = ledger.to_num(s)
            if n < 0:
                raise ValueError("Počet zamestnancov nemôže byť záporný")
            clean[k] = int(n) if float(n).is_integer() else round(n, 1)
        elif keys[k] == "date":
            s = str(v or "").strip()
            clean.pop(k, None)
            if s:
                dt.date.fromisoformat(s)
                clean[k] = s
        else:
            clean[k] = str(v or "").strip()
    db.run("INSERT OR REPLACE INTO notes(company_id, year, data, updated_by, updated_at) VALUES (?,?,?,?,CURRENT_TIMESTAMP)",
           (cid, year, json.dumps(clean, ensure_ascii=False), actor))
    db.audit(actor, cid, "update", "notes", year, {"keys": sorted(clean)})
    db.commit()
    return clean


def facts(cid: int, year: int) -> dict:
    """Údaje, ktoré program pozná z účtovníctva: čo firma má (podľa zostatkov k 31. 12.), odpisový plán, záväzky nad päť rokov, budúce nájomné."""
    end = f"{year}-12-31"
    bal = ledger.balances(cid, end, synthetic=True)
    has = lambda *pref: any(abs(v["ks"]) >= 0.005 and a.startswith(pref) for a, v in bal.items())
    groups = {}
    for a in db.q("SELECT kind, account, acc_months FROM assets WHERE company_id=? AND date_in<=? AND (disposal_date IS NULL OR disposal_date>?)", (cid, end, f"{year}-01-01")):
        g = groups.setdefault((a["kind"], (a["account"] or "")[:3]), [])
        g.append(int(a["acc_months"]))
    plan = [{"kind": k, "account": acc, "min": min(m), "max": max(m), "count": len(m)} for (k, acc), m in sorted(groups.items())]
    com = schedules.commitments(cid, end)["total"]
    com_prev = schedules.commitments(cid, f"{year - 1}-12-31")["total"]
    return {"has": {"dnm": has("01"), "dhm": has("02", "03"), "dfm": has("06"), "zasoby_kupa": has("11", "13"), "zasoby_vlastne": has("12"),
                    "pohladavky": has("31", "35", "37"), "kfm": has("25"), "peniaze": has("21", "22"), "zavazky": has("32", "33", "34", "36", "47"),
                    "rezervy": has("323", "451", "459"), "uvery": has("461", "231", "232", "249", "479"), "derivaty": has("373", "376", "377")},
            "plan": plan, "over5": com["nad_5r"], "over5_prev": com_prev["nad_5r"], "lease": com["buduce_najomne"],
            "fund413": ledger.r2(-(bal.get("413") or {}).get("ks", 0.0))}


def _valuation(f: dict) -> list[str]:
    h, out = f["has"], []
    if h["dnm"] or h["dhm"]:
        out.append("Dlhodobý nehmotný majetok a dlhodobý hmotný majetok obstaraný kúpou sa oceňuje obstarávacou cenou, majetok vytvorený vlastnou činnosťou vlastnými nákladmi.")
    if h["dfm"]:
        out.append("Dlhodobý finančný majetok sa oceňuje obstarávacou cenou.")
    if h["zasoby_kupa"]:
        out.append("Zásoby obstarané kúpou sa oceňujú obstarávacou cenou.")
    if h["zasoby_vlastne"]:
        out.append("Zásoby vytvorené vlastnou činnosťou sa oceňujú vlastnými nákladmi.")
    if h["pohladavky"]:
        out.append("Pohľadávky sa pri ich vzniku oceňujú menovitou hodnotou, pri odplatnom nadobudnutí obstarávacou cenou.")
    if h["kfm"]:
        out.append("Krátkodobý finančný majetok sa oceňuje obstarávacou cenou.")
    if h["peniaze"]:
        out.append("Peňažné prostriedky a ceniny sa oceňujú menovitou hodnotou.")
    if h["zavazky"] or h["uvery"]:
        out.append("Záväzky vrátane pôžičiek a úverov sa pri ich vzniku oceňujú menovitou hodnotou, pri prevzatí obstarávacou cenou.")
    if h["rezervy"]:
        out.append("Rezervy sa oceňujú odhadom sumy potrebnej na splnenie povinnosti ku dňu, ku ktorému sa zostavuje účtovná závierka.")
    return out


def _depreciation(f: dict) -> str:
    if not f["plan"]:
        return ""
    parts = []
    for p in f["plan"]:
        m = f"{p['min']} mesiacov" if p["min"] == p["max"] else f"{p['min']} až {p['max']} mesiacov"
        rate = f"{1200 / p['max']:.1f}".replace(".", ",") + (" %" if p["min"] == p["max"] else f" až {1200 / p['min']:.1f} %".replace(".", ","))
        parts.append(f"{'nehmotný' if p['kind'] == 'N' else 'hmotný'} majetok na účte {p['account']}: {m} (ročná sadzba {rate})")
    return ("Dlhodobý majetok sa odpisuje rovnomerne po mesiacoch počas predpokladanej doby používania, od mesiaca zaradenia do užívania alebo "
            "od nasledujúceho mesiaca podľa odpisového plánu. Doby odpisovania: " + "; ".join(parts) + ".")


def build(company: dict, year: int, form: str = "MUJ", ans: dict | None = None) -> dict:
    """Text poznámok po článkoch: [{art, title, items: [(číslo bodu, text)]}]. Bod bez obsahovej náplne sa neuvádza."""
    form = "POD" if form == "POD" else "MUJ"
    cid = company["id"]
    a = ans if ans is not None else answers(cid, year)
    f = facts(cid, year)
    t = lambda k: str(a.get(k) or "").strip()
    seat = ", ".join(x for x in (" ".join(x for x in (company.get("street"), company.get("street_no")) if x), " ".join(x for x in (company.get("zip"), company.get("city")) if x)) if x)
    who = f"{company['name']}, {seat}" if seat else company["name"]
    emp = a.get("employees")
    emp_txt = f"Priemerný prepočítaný počet zamestnancov: {str(emp).replace('.', ',')}" if emp not in (None, "") else ""
    if emp_txt and form == "POD" and a.get("employees_prev") not in (None, ""):
        emp_txt += f" (predchádzajúce účtovné obdobie: {str(a['employees_prev']).replace('.', ',')})"
    gc = ("Účtovná závierka je zostavená za splnenia predpokladu, že účtovná jednotka bude nepretržite pokračovať vo svojej činnosti."
          if a.get("going_concern", True) else
          "Predpoklad nepretržitého pokračovania v činnosti nie je splnený. " + t("gc_text"))
    val = t("valuation") or " ".join(_valuation(f))
    dep = t("depreciation") or _depreciation(f)
    over5 = (f"Záväzky so zostatkovou dobou splatnosti dlhšou ako päť rokov: {_eur(f['over5'])}"
             + (f" (predchádzajúce účtovné obdobie: {_eur(f['over5_prev'])})" if form == "POD" and f["over5_prev"] else "") + ".") if f["over5"] else ""
    secured = ("Zabezpečené záväzky: " + t("secured")) if t("secured") else ""
    fund = (f"Účtovná jednotka vytvorila kapitálový fond z príspevkov podľa § 123 ods. 2 a § 217a Obchodného zákonníka, jeho stav je {_eur(f['fund413'])}."
            if f["fund413"] else "")
    oblig = t("obligations") or (f"Budúce nájomné z operatívneho prenájmu za zostávajúcu dobu zmlúv: {_eur(f['lease'])}." if f["lease"] else "")
    missing = [x for x, ok in (("priemerný prepočítaný počet zamestnancov", bool(emp_txt)), ("dôvod pri nesplnenom predpoklade pokračovania v činnosti", a.get("going_concern", True) or bool(t("gc_text"))),
                               ("opis vykonávanej činnosti", form != "POD" or bool(t("activity")))) if not ok]
    j = lambda *xs: " ".join(x for x in xs if x)
    if form == "MUJ":
        arts = [("Čl. I", "Všeobecné údaje", [("(1)", who), ("(2)", t("group")), ("(3)", emp_txt)]),
                ("Čl. II", "Informácie o prijatých postupoch", [("(1)", gc), ("(2)", val), ("(3)", dep), ("(4)", t("changes")), ("(5)", t("subsidies")), ("(6)", t("errors"))]),
                ("Čl. III", "Informácie, ktoré vysvetľujú a dopĺňajú súvahu a výkaz ziskov a strát",
                 [("(1)", t("exceptional")), ("(2)", j(over5, secured)), ("(3)", t("own_shares")), ("(4)", fund), ("(5)", t("organs")), ("(6)", j(oblig, t("contingent"))), ("", t("extra"))])]
    else:
        appr = f"Účtovná závierka za predchádzajúce účtovné obdobie bola schválená {_sk(a.get('prev_approved'))}." if a.get("prev_approved") else ""
        arts = [("Čl. I", "Všeobecné informácie", [("(1)", j(who + ".", t("activity"))), ("(2)", appr), ("(3)", t("legal_reason")), ("(4)", t("group")), ("(5)", emp_txt)]),
                ("Čl. II", "Informácie o orgánoch spoločnosti", [("", t("organs"))]),
                ("Čl. III", "Informácie o prijatých postupoch", [("(1)", gc), ("(2)", t("changes")), ("(3)", t("offbalance_tx")), ("(4)", j(val, dep, t("subsidies"))), ("(5)", t("errors"))]),
                ("Čl. IV", "Informácie, ktoré vysvetľujú a dopĺňajú súvahu a výkaz ziskov a strát", [("(3)", j(over5, secured)), ("(4)", t("own_shares")), ("(5)", fund), ("(6)", t("exceptional"))]),
                ("Čl. V", "Informácie o iných aktívach a iných pasívach", [("(1)", t("contingent")), ("(2)", oblig)]),
                ("Čl. VI", "Udalosti, ktoré nastali po dni, ku ktorému sa zostavuje účtovná závierka", [("", t("events"))]),
                ("Čl. VII", "Ostatné informácie", [("", t("extra"))])]
    sections = [{"art": art, "title": title, "items": [{"no": n, "text": x} for n, x in items if x]} for art, title, items in arts]
    sections = [s for s in sections if s["items"]]
    return {"form": form, "label": FORMS[form], "year": year, "sections": sections, "missing": missing, "facts": f, "answers": a,
            "closing": "Pre ostatné body obsahovej náplne poznámok účtovná jednotka nemá náplň, preto sa neuvádzajú.",
            "fields": [{"key": k, "label": lab, "type": typ} for k, lab, forms, typ in FIELDS if form in forms.split(",")]}


def pdf(company: dict, year: int, form: str = "MUJ") -> bytes:
    """Poznámky ako PDF: na každej strane vľavo označenie poznámok, vpravo IČO a DIČ; článok, body, na konci veta o bodoch bez náplne."""
    from .reports_pdf import FONTS
    from fpdf import FPDF
    b = build(company, year, form)
    if b["missing"]:
        raise ValueError("Do poznámok treba doplniť: " + ", ".join(b["missing"]))
    ids = "   ".join(x for x in (f"IČO {company.get('ico')}" if company.get("ico") else "", f"DIČ {company.get('dic')}" if company.get("dic") else "") if x)

    class Doc(FPDF):
        def header(self):
            self.set_font("dv", "", 8)
            self.cell(90, 5, b["label"], align="L")
            self.cell(0, 5, ids, align="R", new_x="LMARGIN", new_y="NEXT")
            self.ln(3)

        def footer(self):
            self.set_y(-11)
            self.set_font("dv", "", 7)
            self.cell(0, 4, f"Strana {self.page_no()} / {{nb}}", align="R")

    d = Doc(format="A4")
    d.add_font("dv", "", str(FONTS / "DejaVuSans.ttf"))
    d.add_font("dv", "B", str(FONTS / "DejaVuSans-Bold.ttf"))
    d.set_margins(18, 12, 18)
    d.set_auto_page_break(True, 16)
    d.alias_nb_pages()
    d.add_page()
    d.set_font("dv", "B", 12)
    d.multi_cell(0, 6, f"Poznámky k účtovnej závierke zostavenej k 31. 12. {year}", new_x="LMARGIN", new_y="NEXT")
    d.set_font("dv", "", 9)
    d.multi_cell(0, 4.6, company["name"].rstrip(". ") + ". " + ("Údaje sú za bežné účtovné obdobie, sumy v celých eurách." if b["form"] == "MUJ" else "Sumy sú v celých eurách."), new_x="LMARGIN", new_y="NEXT")
    for s in b["sections"]:
        d.ln(3)
        d.set_font("dv", "B", 10)
        d.multi_cell(0, 5, f"{s['art']}  {s['title']}", new_x="LMARGIN", new_y="NEXT")
        d.set_font("dv", "", 9)
        for it in s["items"]:
            d.ln(1)
            d.multi_cell(0, 4.6, (it["no"] + " " if it["no"] else "") + it["text"], new_x="LMARGIN", new_y="NEXT")
    d.ln(4)
    d.set_font("dv", "", 9)
    d.multi_cell(0, 4.6, b["closing"], new_x="LMARGIN", new_y="NEXT")
    return bytes(d.output())
