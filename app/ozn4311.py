"""Oznámenie platiteľa dane o zrazení a odvedení dane vyberanej zrážkou podľa § 43 ods. 11 zákona č. 595/2003 Z. z.
(tlačivo OZN4311v26, XML pre portál finančnej správy).

Štruktúra XML je prevzatá z troch súborov uložených z formulára finančnej správy v roku 2026 (schéma ozn4311_2026.xsd
nie je zverejnená): hlavička so súhrnnými údajmi (r. 01, 01a, 02, 03, 04), samostatné strany A (dvaja daňovníci na strane)
a samostatné strany B (jeden príjem na strane). Program vypĺňa oznámenie z dokladov rozdelenia zisku (zdroj `dividendy`):

  - fyzická osoba s neobmedzenou daňovou povinnosťou: r. 01 a z toho r. 01a, samostatná strana A,
  - fyzická osoba s obmedzenou daňovou povinnosťou: r. 02, samostatná strana B, druh príjmu § 16 ods. 1 písm. e) deviaty bod,
  - daňovník nespolupracujúceho štátu: r. 03, samostatná strana B.

Iná daň vyberaná zrážkou toho istého mesiaca (napríklad z autorských honorárov) sa dá pridať sumou do r. 01; samostatnú
stranu nemá. Osobné údaje príjemcu (rodné číslo alebo dátum narodenia, meno, adresa) sú pri partnerovi v stĺpci `person`.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from xml.sax.saxutils import escape

from . import db
from .ledger import r2

PERSON_FIELDS = ("resident", "first_name", "surname", "birth_no", "birth_date", "street", "street_no", "zip", "city",
                 "country_code", "country_name", "tax_id", "legal_name", "confirm")
COUNTRY = {"SK": "Slovensko", "CZ": "Česko", "AT": "Rakúsko", "HU": "Maďarsko", "PL": "Poľsko", "DE": "Nemecko", "CY": "Cyprus",
           "GB": "Spojené kráľovstvo", "US": "Spojené štáty", "CH": "Švajčiarsko", "IT": "Taliansko", "EE": "Estónsko",
           "UA": "Ukrajina", "NL": "Holandsko", "FR": "Francúzsko", "ES": "Španielsko", "IE": "Írsko", "MT": "Malta"}
E_POINTS = 13            # § 16 ods. 1 písm. e) má vo formulári body 1 až 13
DIVIDEND_POINT = 9       # podiel na zisku (dividenda)


def person_of(partner: dict | None) -> dict:
    """Údaje príjemcu na oznámenie: uložené pri partnerovi, doplnené z jeho mena a adresy."""
    partner = partner or {}
    try:
        p = json.loads(partner.get("person") or "{}")
    except ValueError:
        p = {}
    name = (partner.get("name") or "").strip()
    words = [w for w in name.replace(",", " ").split() if not re.fullmatch(r"(?i)(ing|mgr|bc|judr|mudr|phdr|rndr|paeddr|doc|prof|phd|csc|mba)\.?", w)]
    if not p.get("surname") and not p.get("legal_name") and words:
        p["surname"], p["first_name"] = words[-1], p.get("first_name") or " ".join(words[:-1])
    street = (partner.get("street") or "").strip()
    if not p.get("street") and street:
        m = re.match(r"^(.*?)[\s,]+(\d[\w/ ,.\-]*)$", street)
        p["street"], p["street_no"] = (m.group(1), p.get("street_no") or m.group(2)) if m else (street, p.get("street_no") or "")
    p.setdefault("zip", (partner.get("zip") or "").replace(" ", ""))
    p.setdefault("city", partner.get("city") or "")
    p.setdefault("country_code", (partner.get("country") or "SK").upper())
    if not p.get("country_name"):
        p["country_name"] = COUNTRY.get(p["country_code"], "")
    p["resident"] = bool(p.get("resident", p["country_code"] == "SK"))
    return p


def save_person(cid: int, pid: int, data: dict) -> dict:
    cur = db.one("SELECT * FROM partners WHERE id=? AND company_id=?", (pid, cid))
    if not cur:
        raise ValueError("Partner neexistuje")
    p = {k: (data[k].strip() if isinstance(data[k], str) else data[k]) for k in PERSON_FIELDS if k in data and data[k] not in (None, "")}
    if p.get("birth_no"):
        p["birth_no"] = re.sub(r"\D", "", str(p["birth_no"]))
        if len(p["birth_no"]) not in (9, 10):
            raise ValueError("Rodné číslo má 9 alebo 10 číslic")
    if p.get("birth_date"):
        dt.date.fromisoformat(p["birth_date"])
    if p.get("country_code"):
        p["country_code"] = str(p["country_code"]).upper()
        if not re.fullmatch(r"[A-Z]{2}", p["country_code"]):
            raise ValueError("Kód štátu sú dve písmená (napríklad SK, CZ, CY)")
    for k in ("resident", "confirm"):
        if k in data:
            p[k] = bool(data[k])
    db.run("UPDATE partners SET person=? WHERE id=?", (json.dumps(p, ensure_ascii=False), pid))
    return person_of(db.one("SELECT * FROM partners WHERE id=?", (pid,)))


def _remitted(cid: int, paid: str, amount: float, used: set | None = None) -> str | None:
    """Deň odvedenia dane: prvý zaúčtovaný zápis MD 342 proti banke v sume dane do 60 dní od výplaty. Jeden zápis v banke
    kryje jeden doklad rozdelenia zisku (`used`), aby jedna úhrada neoznačila za odvedenú daň dvoch dokladov."""
    end = (dt.date.fromisoformat(paid) + dt.timedelta(days=60)).isoformat()
    for e in db.q("""SELECT id, date FROM entries WHERE company_id=? AND status='posted' AND md LIKE '342%' AND d LIKE '221%'
                     AND date>=? AND date<=? AND ABS(amount-?)<0.005 ORDER BY date, id""", (cid, paid, end, amount)):
        if used is None or e["id"] not in used:
            if used is not None:
                used.add(e["id"])
            return e["date"]
    return None


def build(company: dict, year: int, month: int, opts: dict | None = None) -> dict:
    """Oznámenie za mesiac: riadky súhrnných údajov, položky samostatných strán A a B a zoznam toho, čo chýba.
    opts: remitted (deň odvedenia dane, inak sa hľadá v denníku), other_withheld a other_remitted (iná daň do r. 01),
    prepared (deň vypracovania), correction (oprava predchádzajúceho oznámenia) a original_date (deň jeho podania)."""
    opts, cid = opts or {}, company["id"]
    if not 1 <= int(month) <= 12:
        raise ValueError("Mesiac oznámenia je 1 až 12")
    ym = f"{int(year):04d}-{int(month):02d}"
    plist = db.q("SELECT * FROM partners WHERE company_id=?", (cid,))
    partners, by_id = {p["name"].strip().lower(): p for p in plist}, {p["id"]: p for p in plist}
    used: set = set()
    items, docs, warn, drafts = [], [], [], 0
    for d in db.q("SELECT id, number, status, meta FROM documents WHERE company_id=? AND source='dividendy' ORDER BY id", (cid,)):
        dv = (json.loads(d["meta"] or "{}").get("dividends")) or {}
        if (dv.get("paid") or "")[:7] != ym:
            continue
        if d["status"] != "posted":
            drafts += 1
            continue
        tax = r2(sum(r["tax"] for r in dv["rows"]))
        rem = opts.get("remitted") or _remitted(cid, dv["paid"], tax, used)
        docs.append({"id": d["id"], "number": d["number"], "paid": dv["paid"], "tax": tax, "remitted": rem})
        for r in dv["rows"]:
            if not r.get("tax"):
                continue                      # bez zrazenej dane (právnická osoba, zisk 2004 až 2016) do oznámenia nejde
            partner = by_id.get(r.get("partner_id")) or partners.get(r["name"].strip().lower())
            p = person_of(partner or {"name": r["name"]})
            row = "03" if r["kind"] == "ns" else "01" if p["resident"] else "02"
            items.append({"doc": d["number"], "partner_id": (partner or {}).get("id"), "name": r["name"], "row": row, "kind": r["kind"],
                          "base": r["amount"], "rate": r["rate"], "tax": r["tax"], "paid": dv["paid"], "remitted": rem, "person": p})
    if drafts:
        warn.append(f"Nezaúčtované doklady rozdelenia zisku s výplatou v tomto mesiaci: {drafts}. Do oznámenia idú len zaúčtované.")
    for it in items:
        p, miss = it["person"], []
        if it["row"] == "01":
            if not (p.get("birth_no") or p.get("birth_date")):
                miss.append("birth")
        elif not p.get("legal_name") and not p.get("birth_date"):
            miss.append("birth_date")
        miss += [k for k in ("street", "city", "zip", "country_name") if not p.get(k)]
        it["missing"] = miss                  # kľúče chýbajúcich údajov; text k nim skladá obrazovka
    if any(not d["remitted"] for d in docs):
        warn.append("Odvod dane správcovi dane (MD 342 / D 221 v sume dane) nie je v denníku: stĺpec Daň odvedená a deň odvedenia ostávajú prázdne. Zadaj deň odvedenia alebo zaúčtuj výpis.")
    ow, orr = r2(float(opts.get("other_withheld") or 0)), r2(float(opts.get("other_remitted") or 0))
    def tot(row, only_paid=False):
        return r2(sum(i["tax"] for i in items if i["row"] == row and (i["remitted"] or not only_paid)))
    rows = {"01": {"withheld": r2(tot("01") + ow), "remitted": r2(tot("01", True) + orr)},
            "01a": {"withheld": tot("01"), "remitted": tot("01", True)},
            "02": {"withheld": tot("02"), "remitted": tot("02", True)},
            "03": {"withheld": tot("03"), "remitted": tot("03", True)}}
    rows["04"] = {k: r2(rows["01"][k] + rows["02"][k] + rows["03"][k]) for k in ("withheld", "remitted")}
    if not items and not ow:
        warn.append("V tomto mesiaci nie je zaúčtovaná výplata podielov na zisku so zrazenou daňou.")
    last = dt.date(int(year) + (int(month) == 12), int(month) % 12 + 1, 15)
    return {"year": int(year), "month": int(month), "rows": rows, "items": items, "docs": docs, "warnings": warn,
            "a": [i for i in items if i["row"] == "01"], "b": [i for i in items if i["row"] != "01"],
            "deadline": last.isoformat(), "prepared": opts.get("prepared") or dt.date.today().isoformat(),
            "correction": bool(opts.get("correction")), "original_date": opts.get("original_date") or "",
            "other": {"withheld": ow, "remitted": orr}}


def _t(tag: str, val="", ind: int = 0) -> str:
    return "\t" * ind + f"<{tag}>{escape(str(val)) if val not in (None, '') else ''}</{tag}>"


def _amt(x) -> str:
    return f"{x:.2f}" if x else ""


def _rate(x) -> str:
    return f"{x:g}" if x or x == 0 else ""


def _sk(d: str | None) -> str:
    return dt.date.fromisoformat(d).strftime("%d.%m.%Y") if d else ""


def _period(n: dict, ind: int) -> list[str]:
    return ["\t" * ind + "<zaObdobie>", _t("mesiac", n["month"], ind + 1), _t("rok", n["year"], ind + 1), "\t" * ind + "</zaObdobie>"]


def _address(p: dict, ind: int, state: bool = True) -> list[str]:
    out = ["\t" * ind + "<adresa>", _t("ulica", p.get("street"), ind + 1), _t("supisneOrientacneCislo", p.get("street_no"), ind + 1),
           _t("psc", p.get("zip"), ind + 1), _t("obec", p.get("city"), ind + 1)]
    if state:
        out += [_t("stat", p.get("country_name"), ind + 1), _t("kodStatu", p.get("country_code"), ind + 1)]
    return out + ["\t" * ind + "</adresa>"]


def _a_block(tag: str, it: dict | None) -> list[str]:
    p = (it or {}).get("person") or {}
    return [f"\t\t<{tag}>", _t("rodneCislo", p.get("birth_no"), 3), _t("datumNarodenia", "" if p.get("birth_no") else _sk(p.get("birth_date")), 3),
            _t("priezvisko", p.get("surname"), 3), _t("meno", p.get("first_name"), 3), *_address(p, 3),
            "\t\t\t<udajeOZrazeniAOdvedeni>", _t("sumaZdanPrijmu", _amt(it["base"]) if it else "", 4), _t("datumUhrady", _sk(it["paid"]) if it else "", 4),
            _t("sadzbaDane", _rate(it["rate"]) if it else "", 4), _t("sumaZrazenejDane", _amt(it["tax"]) if it else "", 4),
            _t("datumOdvedenia", _sk(it["remitted"]) if it else "", 4), "\t\t\t</udajeOZrazeniAOdvedeni>", f"\t\t</{tag}>"]


def _b_page(n: dict, it: dict, i: int, total: int) -> list[str]:
    p = it["person"]
    kind = ["\t\t\t\t<druhZdanitelnehoPrijmu>"] + [_t("ods" + c, 0, 5) for c in "ABCD"] + ["\t\t\t\t<odsE>"]
    kind += [_t(f"odsEbod{k}", 1 if k == DIVIDEND_POINT else 0, 6) for k in range(1, E_POINTS + 1)] + ["\t\t\t\t</odsE>"]
    kind += [_t("ods" + c, 0, 5) for c in "FGHIJK"] + ["\t\t\t\t</druhZdanitelnehoPrijmu>"]
    legal = bool(p.get("legal_name"))
    return ["\t<prilohaB>", "\t\t<strana>", _t("aktualna", i, 3), _t("celkovo", total, 3), "\t\t</strana>", *_period(n, 2),
            "\t\t<udajeB>", _t("identifikacneCislo", p.get("tax_id"), 3), _t("priezvisko", "" if legal else p.get("surname"), 3),
            _t("meno", "" if legal else p.get("first_name"), 3), _t("datumNarodenia", "" if legal else _sk(p.get("birth_date")), 3),
            "\t\t\t<nazov>", _t("riadok", p.get("legal_name"), 4), "\t\t\t</nazov>", *_address(p, 3),
            "\t\t\t<udajeOZrazeniAOdvedeni>", *kind, _t("datumUhrady", _sk(it["paid"]), 4), _t("sumaZdanPrijmu", _amt(it["base"]), 4),
            _t("sadzbaDane", _rate(it["rate"]), 4), _t("sumaZrazenejDane", _amt(it["tax"]), 4), _t("datumOdvedenia", _sk(it["remitted"]), 4),
            _t("ziadamVydaniePotvrdenia", 1 if p.get("confirm") else 0, 4), "\t\t\t</udajeOZrazeniAOdvedeni>", "\t\t</udajeB>", "\t</prilohaB>"]


def xml(company: dict, n: dict) -> str:
    """XML oznámenia v poradí prvkov podľa súborov uložených z formulára finančnej správy (OZN4311v26)."""
    pages_a = [n["a"][i:i + 2] for i in range(0, len(n["a"]), 2)]
    prep = dt.date.fromisoformat(n["prepared"])
    def pair(tag, row):
        r = n["rows"][row]
        return [f"\t\t\t<{tag}>", _t("danZrazena", _amt(r["withheld"]), 4), _t("danOdvedena", _amt(r["remitted"]), 4), f"\t\t\t</{tag}>"]
    name = company["name"]
    head = ['<?xml version="1.0" encoding="utf-8"?>',
            '<dokument xsi:noNamespaceSchemaLocation="ozn4311_2026.xsd" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">',
            "\t<hlavicka>", _t("dic", company.get("dic"), 2), _t("ico", company.get("ico"), 2), *_period(n, 2),
            _t("dovodDoplnenia", 1 if n["correction"] else 0, 2), _t("datumPovodne", _sk(n["original_date"]) if n["correction"] else "", 2),
            "\t\t<fyzickaOsoba>", _t("priezvisko", "", 3), _t("meno", "", 3), _t("titulPred", "", 3), _t("titulZa", "", 3), "\t\t</fyzickaOsoba>",
            "\t\t<pravnickaOsoba>", "\t\t\t<obchodneMeno>", _t("riadok", name[:37] if len(name) > 37 else name, 4), _t("riadok", name[37:74] if len(name) > 37 else "", 4),
            "\t\t\t</obchodneMeno>", "\t\t</pravnickaOsoba>",
            "\t\t<sidlo>", _t("ulica", company.get("street"), 3), _t("supisneOrientacneCislo", company.get("street_no"), 3),
            _t("psc", (company.get("zip") or "").replace(" ", ""), 3), _t("obec", company.get("city"), 3), _t("stat", "Slovensko", 3), "\t\t</sidlo>",
            "\t\t<adresaSr>", _t("ulica", "", 3), _t("supisneOrientacneCislo", "", 3), _t("psc", "", 3), _t("obec", "", 3), "\t\t</adresaSr>",
            "\t\t<suhrnneUdaje>", *pair("zPrijmDan01", "01"), *pair("zPrijmDan01a", "01a"), *pair("zPrijmDan02", "02"), *pair("zPrijmDan03", "03"),
            *pair("spolu04", "04"), "\t\t</suhrnneUdaje>",
            "\t\t<vypracoval>", "\t\t\t<dna>", _t("den", f"{prep.day:02d}", 4), _t("mesiac", f"{prep.month:02d}", 4), _t("rok", prep.year, 4), "\t\t\t</dna>",
            "\t\t\t<tel>", _t("cislo", "", 4), "\t\t\t</tel>", _t("vypr", company.get("signer"), 3), "\t\t</vypracoval>",
            _t("pocetStrPrilohyA", len(pages_a), 2), _t("pocetStrPrilohyB", len(n["b"]), 2), _t("podpis", 0, 2), "\t</hlavicka>", "\t<telo>"]
    body = []
    for i, pg in enumerate(pages_a, 1):
        body += ["\t<prilohaA>", "\t\t<strana>", _t("aktualna", i, 3), _t("celkovo", len(pages_a), 3), "\t\t</strana>", *_period(n, 2),
                 *_a_block("udajeA_1", pg[0]), *_a_block("udajeA_2", pg[1] if len(pg) > 1 else None), "\t</prilohaA>"]
    for i, it in enumerate(n["b"], 1):
        body += _b_page(n, it, i, len(n["b"]))
    return "\n".join(head + body + ["\t</telo>", "</dokument>"]) + "\n"
