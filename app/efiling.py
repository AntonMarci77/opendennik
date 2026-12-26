"""XML podania pre finančnú správu: účtovná závierka (UZPOD, UZMUJ), priznanie DPPO a oznámenie o predĺžení lehoty.

Kostra dokumentu sa stavia priamo z XSD schémy finančnej správy (app/data/xsd/), takže poradie a úplnosť elementov
drží schéma, nie tento kód. Sem patrí len to, čo sa do kostry vypĺňa. Schémy: uzpod-2014.xsd, uzmuj-2014.xsd,
dppo2025_v2.xsd (vzor tlačiva 2025), ozn493_2024.xsd. Nový vzor tlačiva = nová schéma v priečinku a úprava názvu tu.
"""
from __future__ import annotations

import calendar
import datetime as dt
import re
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path

XSD_DIR = Path(__file__).parent / "data" / "xsd"
_X = "{http://www.w3.org/2001/XMLSchema}"
DPPO_XSD = {2025: "dppo2025_v2.xsd", 2026: "dppo2026.xsd"}         # schéma podľa vzoru tlačiva (statements.dppo_form)


class FilingError(ValueError):
    """Chýba údaj, bez ktorého podanie nevznikne (hlásenie pre používateľa)."""


@lru_cache(maxsize=8)
def _schema(name: str):
    root = ET.parse(XSD_DIR / name).getroot()
    ctypes = {t.get("name"): t for t in root.findall(_X + "complexType")}
    stypes = {t.get("name"): t for t in root.findall(_X + "simpleType")}
    return root.find(_X + "element"), ctypes, stypes


def _leaf_default(type_name: str, stypes: dict) -> str:
    """Predvolený text listového elementu: 0 pre povinné zaškrtávacie pole, pevná hodnota pre typ s jediným vzorom."""
    if type_name == "only_0_1":
        return "0"
    st = stypes.get(type_name)
    pat = st.find(f"{_X}restriction/{_X}pattern") if st is not None else None
    if pat is not None and re.fullmatch(r"(\[\d\])+", pat.get("value") or ""):
        return re.sub(r"[\[\]]", "", pat.get("value"))
    return ""


def _build(el_def, ctypes, stypes) -> list[ET.Element]:
    name, tname = el_def.get("name"), el_def.get("type")
    ct = el_def.find(_X + "complexType")
    if ct is None and tname in ctypes:
        ct = ctypes[tname]
    seq = ct.find(_X + "sequence") if ct is not None else None
    out = []
    for _ in range(int(el_def.get("minOccurs", "1"))):
        e = ET.Element(name)
        if seq is not None:
            for child in seq.findall(_X + "element"):
                e.extend(_build(child, ctypes, stypes))
        else:
            e.text = _leaf_default(tname, stypes)
        out.append(e)
    return out


def skeleton(xsd: str) -> ET.Element:
    """Prázdny dokument so všetkými povinnými elementmi schémy v správnom poradí."""
    root_def, ctypes, stypes = _schema(xsd)
    return _build(root_def, ctypes, stypes)[0]


def _put(root: ET.Element, path: str, value) -> None:
    e = root.find(path)
    if e is None:
        raise KeyError(path)
    e.text = "" if value is None else str(value)


def _dump(root: ET.Element) -> bytes:
    ET.indent(root, space="")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True, short_empty_elements=False)


def _whole(v) -> str:
    v = int(round(v or 0))
    return str(v) if v else ""


def _money(v) -> str:
    v = round(float(v or 0), 2)
    return "" if not v else (str(int(v)) if v == int(v) else f"{v:.2f}")


def sk_date(iso: str | None) -> str:
    if not iso:
        return ""
    y, m, d = iso[:10].split("-")
    return f"{d}.{m}.{y}"


def _lines(text: str | None, n: int, width: int = 37) -> list[str]:
    text = (text or "").strip()
    return [text[i * width:(i + 1) * width] for i in range(n)]


def nace(company: dict) -> tuple[str, str, str]:
    d = re.sub(r"\D", "", company.get("nace") or "")
    if len(d) < 4:
        raise FilingError("Vo firme chýba SK NACE (Nastavenia, napr. 62.02.0) - bez neho podanie neprejde schémou")
    return d[:2], d[2:4], (d[4:5] or "0")


def period_start(company: dict, year: int) -> str:
    """Prvý deň účtovného a zdaňovacieho obdobia: 1. január, v roku vzniku firmy deň vzniku."""
    founded = company.get("founded") or ""
    return founded if founded[:4] == str(year) else f"{year}-01-01"


def _need(company: dict, *keys: str) -> None:
    names = {"dic": "DIČ", "ico": "IČO", "city": "obec", "zip": "PSČ"}
    missing = [names.get(k, k) for k in keys if not str(company.get(k) or "").strip()]
    if missing:
        raise FilingError("Vo firme chýba: " + ", ".join(missing) + " (Nastavenia)")


# ---------------------------------------------------------------- účtovná závierka
def uz_xml(company: dict, uz: dict, opts: dict | None = None) -> bytes:
    """UZPOD alebo UZMUJ podľa uz['form']. opts: typ (riadna|mimoriadna|priebezna), zostavena, schvalena (ISO dátumy),
    poznamky (1/0 - či sú priložené poznámky)."""
    o = opts or {}
    pod = uz["form"] == "POD"
    _need(company, "dic", "ico")
    root = skeleton("uzpod-2014.xsd" if pod else "uzmuj-2014.xsd")
    y, m, d = (int(x) for x in uz["date_to"].split("-"))
    k1, k2, k3 = nace(company)
    for k, v in (("datumK/den", d), ("datumK/mesiac", m), ("datumK/rok", y), ("dic", company["dic"]), ("ico", company["ico"]),
                 ("skNace/k1", k1), ("skNace/k2", k2), ("skNace/k3", k3),
                 ("obdobie/od/mesiac", int(period_start(company, y)[5:7])), ("obdobie/od/rok", y), ("obdobie/do/mesiac", m), ("obdobie/do/rok", y),
                 ("prilozeneSucasti/suvaha", 1), ("prilozeneSucasti/vykazZiskovStrat", 1),
                 ("prilozeneSucasti/poznamky", 1 if str(o.get("poznamky", "1")) != "0" else 0),
                 ("uctJednotka/sidlo/ulica", company.get("street")), ("uctJednotka/sidlo/cislo", company.get("street_no")),
                 ("uctJednotka/sidlo/psc", re.sub(r"\s", "", company.get("zip") or "")), ("uctJednotka/sidlo/obec", company.get("city")),
                 ("uctJednotka/sidlo/telefon", company.get("phone")), ("uctJednotka/sidlo/email", company.get("email")),
                 ("datZostavenia", sk_date(o.get("zostavena") or dt.date.today().isoformat())), ("datSchvalenia", sk_date(o.get("schvalena")))):
        _put(root, "hlavicka/" + k, v)
    typ = o.get("typ") or "riadna"
    for k in ("riadna", "mimoriadna", "priebezna"):
        _put(root, f"hlavicka/typUzavierky/{k}", 1 if k == typ else 0)
    if pod:
        big = (company.get("uz_size") or "mala").lower().startswith("v")
        _put(root, "hlavicka/typUzavierky/mala", 0 if big else 1)
        _put(root, "hlavicka/typUzavierky/velka", 1 if big else 0)
    prev = uz.get("prev")
    if prev:
        for k, v in (("od/mesiac", int(period_start(company, y - 1)[5:7])), ("od/rok", y - 1), ("do/mesiac", 12), ("do/rok", y - 1)):
            _put(root, "hlavicka/bPredObdobie/" + k, v)
    for path, text in (("hlavicka/uctJednotka/obchMeno", company["name"]), ("hlavicka/uctJednotka/sidlo/oznObchodReg", company.get("reg_text"))):
        for e, line in zip(root.find(path).findall("riadok"), _lines(text, 2)):
            e.text = line
    if pod:
        key = lambda dct, n: (dct or {}).get(n, (dct or {}).get(str(n)))
        sv = root.find("telo/ucPod1Suvaha")
        for n in range(1, 79):
            cur, pv = key(uz["aktiva"], n) or [0, 0, 0], key((prev or {}).get("aktiva"), n) or [0, 0, 0]
            for s, v in zip(("s1", "s2", "s3", "s4"), (cur[0], cur[1], cur[2], pv[2])):
                sv.find(f"r{n:03d}/{s}").text = _whole(v)
        for n in range(79, 146):
            sv.find(f"r{n:03d}/s5").text = _whole(key(uz["pasiva"], n))
            sv.find(f"r{n:03d}/s6").text = _whole(key((prev or {}).get("pasiva"), n))
        vz = root.find("telo/ucPod2VykazZS")
        for n in range(1, 62):
            vz.find(f"r{n:02d}/s1").text = _whole(key(uz["vzas"], n))
            vz.find(f"r{n:02d}/s2").text = _whole(key((prev or {}).get("vzas"), n))
    else:
        for tag, src, last in (("ucMuj1Suvaha", "suvaha", 45), ("ucMuj2VykazZS", "vzas", 38)):
            node = root.find("telo/" + tag)
            for n in range(1, last + 1):
                node.find(f"r{n:02d}/s1").text = _whole(uz[src].get(f"r{n:02d}"))
                node.find(f"r{n:02d}/s2").text = _whole(((prev or {}).get(src) or {}).get(f"r{n:02d}"))
    return _dump(root)


# ---------------------------------------------------------------- DPPO
def _tab_i_26(telo: ET.Element, tax: dict) -> None:
    """Tabuľka I vzoru 2026: transakcie (štyri riadky a ďalšie), úvery a pôžičky (päť riadkov a ďalšie) a označenie menších transakcií."""
    deals, loans = [t for t in tax["tabI"] if not t["loan"]], [t for t in tax["tabI"] if t["loan"]]
    for box, rows, fixed, more, before in (("tabIcast1", deals, 4, "dalsiaTransakcia", None), ("tabIcast2", loans, 5, "dalsiaTransakciaUver", "realizovaliKontrolTrans")):
        node = telo.find("tabI/" + box)
        tags = [e.tag for e in node.find("r01")]
        for n, t in enumerate(rows, 1):
            row = node.find(f"r{n:02d}")
            if n > fixed:
                row = ET.Element(more)
                for tag in tags:
                    ET.SubElement(row, tag)
                node.insert(list(node).index(node.find(before)) if before else len(node), row)
            vals = {"druh": t["kind"].lstrip("U"), "agregacia": "1" if t["agg"] else "0", "prepojenost": "1" if t["perm_est"] else "0", "vplyvNaR400": _dec(t["amount"]),
                    "sumaUveru": _dec(t["amount"]), "stavUveru": _dec(t["closing"] or 0), "kodStatu": t.get("country") or "", "nazovZavislejOsoby": t["name"]}
            for tag in tags:
                row.find(tag).text = vals[tag]
    telo.find("tabI/tabIcast2/realizovaliKontrolTrans").text = "1" if tax.get("mensie_transakcie") else "0"


def dppo_xml(company: dict, tax: dict, opts: dict | None = None) -> bytes:
    """Riadne priznanie DPPO z kalkulácie statements.dppo() podľa schémy vzoru 2025, za rok 2026 a ďalšie podľa vzoru 2026. Nevypĺňa:
    tabuľky C, G, H, J, IV. až VII. časť, vyhlásenie podľa § 50 (označí sa, že sa neuplatňuje) a osobu oprávnenú na podanie - dopĺňa sa v eDane."""
    o = opts or {}
    _need(company, "dic", "ico", "city", "zip")
    v26 = tax["form"] == 2026
    root = skeleton(DPPO_XSD[tax["form"]])
    k1, k2, k3 = nace(company)
    for k, v in (("dic", company["dic"]), ("ico", company["ico"]), ("pravnaForma", company.get("legal_code") or "112"),
                 ("typDP/rdp", 1), ("zdanovacieObdobie/od", sk_date(tax["period"]["od"])), ("zdanovacieObdobie/do", sk_date(tax["period"]["do"])),
                 ("skNace/k1", k1), ("skNace/k2", k2), ("skNace/k3", k3), ("skNace/cinnost", company.get("nace_text")),
                 ("sidlo/ulica", company.get("street")), ("sidlo/cislo", company.get("street_no")),
                 ("sidlo/psc", re.sub(r"\s", "", company.get("zip") or "")), ("sidlo/obec", company.get("city")),
                 ("sidlo/tel", company.get("phone")), ("sidlo/emailFax", company.get("email")),
                 ("mikrodanovnikPar2w", 1 if tax["mikro"] else 0), ("neplatenieMinDanePar46b7", 1 if tax["no_min"] else 0),
                 ("zapocitanieMinDanePar46b5", 1 if tax["rows"].get("r920") else 0), 
                 ("kontrolneTransakciePar2ab" if v26 else "prepojenie", 1 if tax.get("tabI") or tax.get("mensie_transakcie") else 0)):
        _put(root, "hlavicka/" + k, v)
    for e, line in zip(root.find("hlavicka/obchodneMeno").findall("riadok"), _lines(company["name"], 2)):
        e.text = line
    telo = root.find("telo")
    for k, v in tax["rows"].items():
        e = telo.find(k)
        if e is not None:
            e.text = _money(v) if k != "r550" else (str(int(v)) if v else "")
    for k, v in tax["tabA"].items():
        telo.find("tabA/" + k).text = _money(v)
    for k, v in tax["tabF"].items():
        telo.find("tabF/" + k).text = _money(v)
    if tax.get("tabB", {}).get("count"):
        for k in ("r01", "r02", "r04", "r05", "r06"):
            telo.find("tabB/" + k).text = _money(tax["tabB"][k])
    cols = ("tabDs04", "tabDs05", "tabDs06", "tabDs07", "tabDs08")        # stĺpce 4 až 8 tabuľky D = odpočet podľa § 30
    losses = tax["tabD"][-len(cols):]
    if len(tax["tabD"]) > len(cols):
        raise FilingError("Evidencia strát má viac ako 5 neuplatnených období - tabuľka D má na § 30 len 5 stĺpcov, skontroluj evidenciu")
    for col, l in zip(cols, losses):
        for k, v in (("datumOd", l["od"]), ("datumDo", l["do"]), ("r01", _money(l["r01"])), ("r02", _money(l["r02"])), ("r03", _money(l["r03"])),
                     *([("r04", _money(l["r04"]))] if v26 else [])):
            telo.find(f"tabD/{col}/{k}").text = v
    if losses:
        for k in ("r02",) if v26 else ("r01", "r02", "r03"):
            telo.find("tabD/tabDs09/" + k).text = _money(sum(l[k] for l in losses))
    if v26:
        _tab_i_26(telo, tax)
        telo.find("tabL/r1zuctovanePrijmy").text = _dec(tax["vynosy"])
        telo.find("tabL/r99Uhrn").text = _dec(tax["prijmy"])
        for n, x in enumerate(tax["tabL"], 1):
            row = ET.Element("riadokTabL")
            for tag, val in (("popis", x["text"]), ("suma", _dec(x["amount"])), ("riadok", re.sub(r"\D", "", "130" if x["row"].startswith("A") else x["row"]))):
                ET.SubElement(row, tag).text = val
            telo.find("tabL").insert(n, row)
    tab_i = telo.find("tabI")
    for n, t in enumerate([] if v26 else tax.get("tabI") or [], 1):
        row = telo.find(f"tabI/r{n:02d}") if n <= 18 else ET.SubElement(tab_i, "dalsiaTransakcia")
        if n > 18:
            for tag in ("druh", "vplyvNaR100", "nazovZavislejOsoby", "kodStatu"):
                ET.SubElement(row, tag)
        for tag, val in (("druh", t["kind"]), ("vplyvNaR100", _dec(t["amount"])), ("nazovZavislejOsoby", t["name"]), ("kodStatu", t.get("country") or "")):
            row.find(tag).text = val
    if tax.get("tabE"):
        for k, v in tax["tabE"].items():
            telo.find("tabE/" + k).text = _dec(v) if k in ("r01", "r02", "r03", "r04", "r08", "r09", "r10") else _money(v)
    for i, k in enumerate(tax.get("tabK") or [], 1):
        row = telo.find(f"tabK/obdobiaMinimalDane/obdobie{i}")
        for tag, val in (("datumOd", k["od"]), ("datumDo", k["do"]), ("vyskaKladnehoRozdielu", _dec(k["s2"])), ("zapocitanaVPredObdobiach", _money(k["s3"])),
                         ("zapocitanaVDanomObdobi", _money(k["s4"])), ("zostavajucaCast", _dec(k["s5"]))):
            row.find(tag).text = val
    if tax.get("tabK"):
        telo.find("tabK/spolu/zapocitanaVDanomObdobi").text = _money(sum(k["s4"] for k in tax["tabK"]))
        telo.find("tabK/spolu/zostavajucaCast").text = _dec(sum(k["s5"] for k in tax["tabK"]))
    _put(telo, "cast8/c8paragraf50" if v26 else "c7paragraf50", 1)      # 1 = postup podľa § 50 sa neuplatňuje; vyhlásenie sa dopĺňa v eDane
    _put(telo, "datumVyhlasenia", sk_date(o.get("datum") or dt.date.today().isoformat()))
    _put(telo, "pocetPriloh", re.sub(r"\D", "", str(o.get("pocet_priloh") or "")))
    return _dump(root)


# ---------------------------------------------------------------- oznámenie o predĺžení lehoty (§ 49 ods. 3 ZDP)
def ozn493_xml(company: dict, year: int, deadline: str, foreign: bool = False, author: str = "") -> bytes:
    """Oznámenie právnickej osoby o predĺžení lehoty na podanie priznania za kalendárny rok `year`.
    Nová lehota je koniec kalendárneho mesiaca, najviac 3 celé mesiace po riadnej lehote, pri príjmoch zo zahraničia 6."""
    _need(company, "dic")
    try:
        d = dt.date.fromisoformat(deadline)
    except (TypeError, ValueError):
        raise FilingError("Nová lehota musí byť dátum")
    months = (d.year - (year + 1)) * 12 + d.month - 3           # mesiacov po 31.3.
    if d.day != calendar.monthrange(d.year, d.month)[1] or not 1 <= months <= (6 if foreign else 3):
        raise FilingError(f"Nová lehota musí byť koniec mesiaca, najneskôr {'30.09' if foreign else '30.06'}.{year + 1} (§ 49 ods. 3 ZDP)")
    root = skeleton("ozn493_2024.xsd")
    h = root.find("hlavicka")
    for k, v in (("dic", company["dic"]), ("zaRok", year), ("pravnickaOsoba/ico", re.sub(r"\D", "", company.get("ico") or "")),
                 ("sidlo/ulica", company.get("street")), ("sidlo/supisneOrientacneCislo", company.get("street_no")),
                 ("sidlo/psc", re.sub(r"\s", "", company.get("zip") or "")), ("sidlo/obec", company.get("city")), ("sidlo/stat", "Slovenská republika"),
                 ("novaLehota/predlzenie493a", 0 if foreign else 1), ("novaLehota/predlzenie493b", 1 if foreign else 0),
                 ("novaLehota/datumLehota", sk_date(deadline)), ("vypracoval/vypr", author or company.get("signer")),
                 ("vypracoval/dna", sk_date(dt.date.today().isoformat())), ("vypracoval/telefon", company.get("phone")), ("podpis", 1)):
        _put(h, k, v)
    ET.SubElement(h.find("pravnickaOsoba/obchodneMeno"), "riadok").text = company["name"]
    return _dump(root)


def _dec(v) -> str:
    return f"{float(v):.2f}"


def _g(v) -> str:
    v = float(v)
    return str(int(v)) if v == int(v) else f"{v:g}"


def dmv_xml(company: dict, tax: dict, opts: dict | None = None) -> bytes:
    """Daňové priznanie k dani z motorových vozidiel, schéma DMVv25 (zdaňovacie obdobie od 2025). `tax` je výsledok dmv.calc.
    Právnická osoba, ročné zdaňovacie obdobie, riadne alebo opravné priznanie; na jednej strane III. oddielu sú dve vozidlá."""
    import copy
    opts = opts or {}
    _need(company, "dic")
    bad = [r["plate"] for r in tax["rows"] if not r["exempt"] and r["r13"] is None]
    if bad:
        raise FilingError("Vozidlám chýbajú údaje na určenie sadzby: " + ", ".join(bad))
    if not tax["rows"]:
        raise FilingError(f"V roku {tax['year']} nepodlieha dani žiadne vozidlo")
    y = tax["year"]
    root = skeleton("dmv2025.xsd")
    h, t = root.find("hlavicka"), root.find("telo")
    typ = (opts.get("typ") or "R").upper()
    for k, v in (("po", 1), ("dic", company["dic"]), ("typDP/rdp", int(typ == "R")), ("typDP/odp", int(typ == "O")),
                 ("zdanovacieObdobie/od", f"01.01.{y}"), ("zdanovacieObdobie/do", f"31.12.{y}"), ("ObdobiePar9/ods1", 1),
                 ("sidlo/ulica", company.get("street")), ("sidlo/cislo", company.get("street_no")), ("sidlo/psc", re.sub(r"\s", "", company.get("zip") or "")),
                 ("sidlo/obec", company.get("city")), ("sidlo/stat", "Slovenská republika"), ("sidlo/telefon", company.get("phone")),
                 ("sidlo/emailFax", company.get("email"))):
        _put(h, k, v)
    name = h.find("poObchodneMeno")
    for e in list(name):
        name.remove(e)
    for line in [ln for ln in _lines(company["name"], 4) if ln] or [""]:
        ET.SubElement(name, "riadok").text = line
    refund = bool(opts.get("vratit")) and tax["r39"] > 0
    pages = (len(tax["rows"]) + 1) // 2
    for k, v in (("r35", tax["r35"]), ("r36", _dec(tax["r36"])), ("r37", _dec(tax["r37"])), ("r38", _dec(tax["r38"]) if tax["r38"] else ""),
                 ("r39", _dec(tax["r39"]) if tax["r39"] else ""), ("r40", _dec(tax["r40"])), ("r41", pages),
                 ("vrateniePreplatku/vratit", int(refund)), ("vrateniePreplatku/sposobPlatby/ucet", int(refund)),
                 ("vrateniePreplatku/IBAN", re.sub(r"\s", "", company.get("iban") or "") if refund else ""),
                 ("vrateniePreplatku/datum", sk_date(opts.get("datum") or dt.date.today().isoformat()) if refund else ""),
                 ("poznamky", opts.get("poznamky") or ""), ("datumVyhlasenia", sk_date(opts.get("datum") or dt.date.today().isoformat()))):
        _put(t, k, v)
    blank = t.find("strana3")
    t.remove(blank)
    for p in range(pages):
        page = copy.deepcopy(blank)
        _put(page, "oznacenie/aktualna", p + 1)
        _put(page, "oznacenie/celkovo", pages)
        for col, r in zip(("stlpec1", "stlpec2"), tax["rows"][p * 2:p * 2 + 2]):
            c = page.find(col)
            v = r["vehicle"]
            cat = r["cat"]
            put = lambda k, val: _put(c, k, val)
            put("r01", sk_date(r["first_reg"]))
            put("r02vzniku", sk_date(r["from"]))
            put("r02zaniku", sk_date(r["to"]))
            put("r03Kategoria", cat)
            if cat == "N3":
                put("r04KodDruhuBA-BB", int(v.get("dmv_body") in ("BA", "BB")))
                put("r04KodDruhuBC-BD", int(v.get("dmv_body") in ("BC", "BD")))
            if cat in ("M3", "N3"):
                put("r05VzduchovePruzenie", int(bool(v.get("dmv_air"))))
                put("r05IneSystemy", int(not v.get("dmv_air")))
            put("r06-EVC", r["plate"])
            el = r["fuel"] == "el"
            if (cat[:1] == "L" or cat == "M1") and not el and v.get("dmv_ccm"):
                put("r07-ObjemValcov", _g(v["dmv_ccm"]))
            if el and (cat[:1] == "L" or cat in ("M1", "N1")) and v.get("dmv_kw"):
                put("r08-VykonMotora", _g(v["dmv_kw"]))
            if cat in ("M2", "M3", "N1", "N2", "N3"):
                if v.get("dmv_weight"):
                    put("r09Hmotnost", _g(v["dmv_weight"]))
                if v.get("dmv_axles"):
                    put("r10PocetNaprav", int(v["dmv_axles"]))
            put("r11pism", r["pism"])
            if r["exempt"]:
                put("r12pism", r["exempt"])
                put("r12oslobodene", 1)
                continue
            put("r13sadzba", r["r13"])
            for i, part in enumerate(r["parts"][:2], 1):
                if part["pct"]:
                    put(f"r14zvysenieSadzby{i}_{part['pct']}", 1)
                put(f"r15rocnaSadzba_{i}", _dec(part["r15"]))
                put(f"r17sadzba{i}", _dec(part["r17"]))
                put(f"r19sadzba{i}", _dec(part["r19"]))
                put(f"r20aPocMesS{i}", part["months"])
                put(f"r21dan{i}", _dec(part["r21"]))
            if r.get("eco"):
                put({"hyb": "r16hybrid", "gas": "r16plyn", "h2": "r16vodik"}[r["fuel"]], 1)
            if r.get("combined"):
                put("r18KombiDoprava", 1)
            put("r22", _dec(r["r22"]))
        t.append(page)
    return _dump(root)


def ozn87_xml(company: dict, year: int, plates: list[str], author: str = "") -> bytes:
    """Oznámenie o zániku daňovej povinnosti podľa § 8 ods. 7 zákona č. 361/2014 Z. z. (OZN87v19): vozidlá, ktoré sa v roku `year`
    na podnikanie nepoužili a neúčtovalo sa o nich; daňová povinnosť zanikla 31. 12. predošlého roka."""
    _need(company, "dic")
    if not plates:
        raise FilingError("V oznámení nie je žiadne vozidlo")
    root = skeleton("ozn87_2019.xsd")
    h = root.find("hlavicka")
    for k, v in (("osoba/po", 1), ("osoba/fo", 0), ("osoba/zahr", 0), ("osoba/dic", company["dic"]), ("osoba/obdobie/datumOd", f"01.01.{year}"),
                 ("osoba/obdobie/datumDo", f"31.12.{year}"), ("danovnik/sidlo/ulica", company.get("street")),
                 ("danovnik/sidlo/supisneOrientacneCislo", company.get("street_no")), ("danovnik/sidlo/psc", re.sub(r"\s", "", company.get("zip") or "")),
                 ("danovnik/sidlo/obec", company.get("city")), ("danovnik/sidlo/stat", "Slovenská republika"), ("danovnik/sidlo/telefon", company.get("phone")),
                 ("danovnik/sidlo/email", company.get("email")), ("vypracoval/vypr", author or company.get("signer")),
                 ("vypracoval/dna", sk_date(dt.date.today().isoformat())), ("vypracoval/telefon", company.get("phone"))):
        _put(h, k, v)
    for line in [ln for ln in _lines(company["name"], 2) if ln]:
        ET.SubElement(h.find("danovnik/po"), "riadok").text = line
    _put(root.find("telo"), "datumZaniku", f"31.12.{year - 1}")
    for p in plates:
        ET.SubElement(ET.SubElement(root.find("telo"), "vozidlo"), "ecv").text = p
    return _dump(root)
