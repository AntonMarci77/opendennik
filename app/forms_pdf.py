"""Účtovná závierka na tlačive finančnej správy (UZMUJv14, UZPODv14) ako PDF.

Čisté pozadie tlačiva a mapa polí sú v app/data/forms/ (pripravuje ich tools/build_forms.py z PDF finančnej správy).
Hodnoty sa kreslia do polí rovnako ako v PDF z portálu: rozostúpené znaky, čísla vpravo, text vľavo, veľkosť podľa
dĺžky údaja. Výsledok je bežné PDF bez formulárových polí, takže vyzerá rovnako v každom prehliadači aj po vytlačení.
"""
from __future__ import annotations

import io
import json
import re
from functools import lru_cache
from pathlib import Path

from .efiling import FilingError, nace, period_start, sk_date

FORMS = Path(__file__).parent / "data" / "forms"
FONTS = Path(__file__).parent / "fonts"
PITCH, BASE_SIZE, BASE_H = 1.026, 16.73, 21.01        # rozostup znakov a veľkosť písma v poli podľa PDF z portálu


@lru_cache(maxsize=4)
def _spec(form: str) -> dict:
    return json.loads((FORMS / f"{form}.json").read_text(encoding="utf8"))


def fill(form: str, values: dict[str, str], right: set | None = None) -> bytes:
    """Vyplní tlačivo: values = {názov poľa: text}. Polia s rovnakým názvom (DIČ a IČO na každej strane) dostanú tú istú hodnotu."""
    try:
        from pypdf import PdfReader, PdfWriter
    except ImportError:
        raise FilingError("Chýba knižnica pypdf - spusti start.bat (nainštaluje ju) alebo: py -m pip install pypdf")
    from fpdf import FPDF
    spec = _spec(form)
    w, h = spec["size"]
    f = FPDF(unit="pt", format=(w, h))
    f.set_auto_page_break(False)
    f.add_font("dv", "", str(FONTS / "DejaVuSans.ttf"))
    by_page: dict[int, list] = {}
    for name, page, x, y, fw, fh in spec["fields"]:
        text = str(values.get(name) or "").strip()
        if text:
            by_page.setdefault(page, []).append((name, text, x, y, fw, fh))
    for page in range(spec["pages"]):
        f.add_page()
        for name, text, x, y, fw, fh in by_page.get(page, []):
            n = len(text)
            size = min(BASE_SIZE * fh / BASE_H, (fw - 4) / (n * PITCH))
            pitch = size * PITCH
            if text.isascii():
                f.set_font("Helvetica", "", size)
            else:
                f.set_font("dv", "", size * 0.92)
            start = x + fw - 2 - n * pitch if (name in right if right is not None else re.fullmatch(r"[SAPV]\d+_\d", name)) else x + 2   # čísla vpravo
            base = h - (y + 3.5 + (BASE_SIZE - size) * 0.12)
            for i, ch in enumerate(text):
                if ch != " ":
                    f.text(start + i * pitch + (pitch - f.get_string_width(ch)) / 2, base, ch)
    overlay = PdfReader(io.BytesIO(bytes(f.output())))
    out = PdfWriter(clone_from=str(FORMS / f"{form}.pdf"))
    for i, page in enumerate(out.pages):
        if i in by_page:
            page.merge_page(overlay.pages[i])
    buf = io.BytesIO()
    out.write(buf)
    return buf.getvalue()


def _two_lines(text: str | None, fit: int = 52) -> tuple[str, str]:
    """Text do dvoch riadkov poľa: kým sa zmestí čitateľne do jedného, ostáva v prvom; inak sa zalomí na medzere."""
    text = " ".join((text or "").split())
    if len(text) <= fit:
        return text, ""
    cut = text.rfind(" ", 0, fit + 1)
    cut = cut if cut > 0 else fit
    return text[:cut].strip(), text[cut:].strip()


def _dmy(iso: str | None) -> tuple[str, str, str]:
    if not iso:
        return "", "", ""
    y, m, d = iso[:10].split("-")
    return d, m, y[2:]


def uz_values(company: dict, uz: dict, opts: dict | None = None) -> tuple[str, dict[str, str]]:
    """Názov šablóny a hodnoty polí pre účtovnú závierku. opts ako pri efiling.uz_xml; dátum zostavenia sa nedopĺňa sám."""
    o = opts or {}
    pod = uz["form"] == "POD"
    prev = uz.get("prev") or {}
    d, m, yy = _dmy(uz["date_to"])
    try:
        k1, k2, k3 = nace(company)
    except FilingError:
        k1 = k2 = k3 = ""
    name1, name2 = _two_lines(company["name"], 40)
    reg1, reg2 = _two_lines(company.get("reg_text"))
    zd, zm, zy = _dmy(o.get("zostavena"))
    sd, sm, sy = _dmy(o.get("schvalena"))
    py = f"{int(uz['date_to'][:4]) - 1}"[2:]
    v = {"den": d, "mesiac": m, "rok": yy, "dic": company.get("dic"), "ico": company.get("ico"), "sknace1": k1, "sknace2": k2, "sknace3": k3,
         {"riadna": "uzr", "mimoriadna": "uzm", "priebezna": "uzp"}[o.get("typ") or "riadna"]: "X",
         "zood_mes": period_start(company, int(uz["date_to"][:4]))[5:7], "zood_rok": yy, "zodo_mes": m, "zodo_rok": yy,
         "ucto1": name1, "ucto2": name2, "s_ulica": company.get("street"), "s_cislo": company.get("street_no"),
         "s_psc": re.sub(r"\s", "", company.get("zip") or ""), "s_obec": company.get("city"), "s_obchreg1": reg1, "s_obchreg2": reg2,
         "s_tel": company.get("phone"), "s_email": company.get("email"),
         "z_den": zd, "z_mesiac": zm, "z_rok": zy, "s_den": sd, "s_mesiac": sm, "s_rok": sy}
    if prev:
        v.update({"bpood_mes": period_start(company, int(uz["date_to"][:4]) - 1)[5:7], "bpood_rok": py, "bpodo_mes": "12", "bpodo_rok": py})
    num = lambda x: str(int(round(x))) if x and int(round(x)) else ""
    if pod:
        v["velka" if (company.get("uz_size") or "").lower().startswith("v") else "mala"] = "X"
        g = lambda dct, n: (dct or {}).get(n, (dct or {}).get(str(n)))
        for n in range(1, 79):
            cur, pv = g(uz["aktiva"], n) or [0, 0, 0], g(prev.get("aktiva"), n) or [0, 0, 0]
            for i, x in enumerate((cur[0], cur[1], cur[2], pv[2]), 1):
                v[f"A{n:03d}_{i}"] = num(x)
        for n in range(79, 146):
            v[f"P{n:03d}_1"], v[f"P{n:03d}_2"] = num(g(uz["pasiva"], n)), num(g(prev.get("pasiva"), n))
        for n in range(1, 62):
            v[f"V{n:02d}_1"], v[f"V{n:02d}_2"] = num(g(uz["vzas"], n)), num(g(prev.get("vzas"), n))
    else:
        for key, pre, last in (("suvaha", "S", 45), ("vzas", "V", 38)):
            for n in range(1, last + 1):
                v[f"{pre}{n:02d}_1"] = num(uz[key].get(f"r{n:02d}"))
                v[f"{pre}{n:02d}_2"] = num((prev.get(key) or {}).get(f"r{n:02d}"))
    return ("UZPODv14" if pod else "UZMUJv14"), v


def uz_form_pdf(company: dict, uz: dict, opts: dict | None = None) -> bytes:
    form, values = uz_values(company, uz, opts)
    return fill(form, values)


def dppo_values(company: dict, tax: dict, opts: dict | None = None) -> tuple[dict[str, str], set]:
    """Hodnoty polí tlačiva DPPOv25 alebo DPPOv26 z kalkulácie statements.dppo a mená polí, ktoré sa zarovnávajú vpravo (celé eurá).
    Suma má tri polia: znamienko (prípona z), eurá a centy (prípona d). Nulové riadky ostávajú prázdne ako v XML."""
    o = opts or {}
    v26 = tax["form"] == 2026
    v: dict[str, str] = {}
    right: set = set()

    def amount(field: str, x, always: bool = False) -> None:
        x = round(float(x or 0), 2)
        if not x and not always:
            return
        whole, cents = divmod(int(round(abs(x) * 100)), 100)
        v[field], v[field + "d"] = str(whole), f"{cents:02d}"
        right.add(field)
        if x < 0:
            v[field + "z"] = "-"

    def date(prefix: str, sk: str, names=("od", "om", "or")) -> None:
        if sk:
            d, m, yy = sk.split(".")
            v[prefix + names[0]], v[prefix + names[1]], v[prefix + names[2]] = d, m, yy[2:]

    try:
        k1, k2, k3 = nace(company)
    except FilingError:
        k1 = k2 = k3 = ""
    name = " ".join((company.get("name") or "").split()).upper()
    (od, om, oy), (dd, dm, dy) = _dmy(tax["period"]["od"]), _dmy(tax["period"]["do"])
    v.update({"dic": company.get("dic"), "02": company.get("ico"), "03a": company.get("legal_code") or "112", "dp1": "X",
              "zood1": od, "zood2": om, "zood3": oy, "zodo1": dd, "zodo2": dm, "zodo3": dy,
              "04a": k1, "04b": k2, "04c": k3, "04d": company.get("nace_text"), "05a": name[:37], "05b": name[37:74], "05c": name[74:111],
              "06": (company.get("street") or "").upper(), "07": company.get("street_no"), "08": re.sub(r"\s", "", company.get("zip") or ""),
              "09": (company.get("city") or "").upper(), "10": "SLOVENSKO", "11": company.get("phone"), "12": company.get("email")})
    if tax.get("tabI") or tax.get("mensie_transakcie"):
        v["12-4"] = "X"
    if tax.get("mikro"):
        v["12-6"] = "X"
    if tax["no_min"]:
        v["12-8"] = "X"
    if tax["rows"].get("r920"):
        v["12-9"] = "X"
    for k, x in tax["rows"].items():
        if k == "r550":
            if x:
                v["550"] = str(int(x))
                right.add("550")
        else:
            amount(k[1:], x)
    for k, x in tax["tabA"].items():
        amount("a" + str(int(k[1:])), x)
    if tax.get("tabB", {}).get("count"):
        for k in ("r01", "r02", "r04", "r05", "r06"):
            amount("b" + str(int(k[1:])), tax["tabB"][k])
    losses = tax["tabD"][-5:]
    for idx, l in zip((4, 5, 6, 7, 8), losses):
        date(f"d{idx}", l["od"])
        date(f"d{idx}", l["do"], ("dd", "dm", "dr"))
        for c, k in ((1, "r01"), (2, "r02"), (3, "r03"), *([(4, "r04")] if v26 else [])):
            amount(f"d{idx}-{c}", l[k])
    for c, k in ((2, "r02"),) if v26 else ((1, "r01"), (2, "r02"), (3, "r03")):
        amount(f"d9-{c}", sum(l[k] for l in losses))
    for k, x in (tax.get("tabE") or {}).items():
        amount("e" + str(int(k[1:])), x, always=k in ("r01", "r02", "r03", "r04", "r08", "r09", "r10"))
    for i, k in enumerate(("r01", "r02", "r03"), 1):
        amount(f"f{i}", tax["tabF"][k])
    if v26:
        deals, loans = [t for t in tax["tabI"] if not t["loan"]], [t for t in tax["tabI"] if t["loan"]]
        if len(deals) > 4 or len(loans) > 5:
            raise FilingError("Tlačivo má v tabuľke I miesto na 4 transakcie a 5 úverov - pri väčšom počte použi XML, v ňom sú všetky riadky")
        for n, t in enumerate(deals, 1):
            v.update({f"i{n}-1": t["kind"], f"i{n}-3": t["name"], f"i{n}-4": t.get("country") or "", f"i{n}-a": "X" if t["agg"] else "", f"i{n}-p": "X" if t["perm_est"] else ""})
            amount(f"i{n}-2", t["amount"])
        for n, t in enumerate(loans, 1):
            v.update({f"u{n}-1": t["kind"].lstrip("U"), f"u{n}-5": t.get("country") or "", f"u{n}-6": t["name"]})
            amount(f"u{n}-2", t["amount"])
            amount(f"u{n}-3", t["closing"], always=True)
        v["i-nizsie"] = "X" if tax.get("mensie_transakcie") else ""
        amount("l1", tax["vynosy"], always=True)
        amount("l99", tax["prijmy"], always=True)
        for n, x in zip([*range(2, 22), *range(23, 29)], tax["tabL"]):
            v[f"l{n}-t"], v[f"l{n}-r"] = x["text"], "130" if x["row"].startswith("A") else x["row"]
            amount(f"l{n}", x["amount"])
            v[f"l{n}z"] = "-" if x["amount"] < 0 else "+"
    for n, t in enumerate([] if v26 else (tax.get("tabI") or [])[:18], 1):
        v[f"i{n}-1"], v[f"i{n}-3"], v[f"i{n}-4"] = t["kind"], t["name"], t.get("country") or ""
        amount(f"i{n}-2", t["amount"])
    for i, k in enumerate(tax.get("tabK") or [], 1):
        date(f"k{i}", k["od"])
        date(f"k{i}", k["do"], ("dd", "dm", "dr"))
        for c in (2, 3, 4, 5):
            amount(f"k{i}{c}", k[f"s{c}"], always=c in (2, 5))
    if tax.get("tabK"):
        amount("k54", sum(k["s4"] for k in tax["tabK"]))
        amount("k55", sum(k["s5"] for k in tax["tabK"]), always=True)
    v["vpp1"] = "X"                                # vyhlásenie podľa § 50 sa neuplatňuje (rovnako ako v XML)
    (dd, dm, dy) = _dmy(o.get("datum"))
    v.update({"vyhl1": dd, "vyhl2": dm, "vyhl3": dy})
    if o.get("pocet_priloh") not in (None, ""):
        v["pp"] = str(o["pocet_priloh"])
        right.add("pp")
    return v, right


def dppo_form_pdf(company: dict, tax: dict, opts: dict | None = None) -> bytes:
    values, right = dppo_values(company, tax, opts)
    return fill(f"DPPOv{tax['form'] % 100}", values, right)
