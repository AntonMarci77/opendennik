"""Osobné auto na prijatom doklade a odpočet DPH v rozsahu 50 % (§ 85n zákona č. 222/2004 Z. z.).

Pravidlo (znenie účinné od 1. 1. 2026, bez zmeny aj v znení od 1. 1. 2027, porovnané 27. 12. 2026):
  ods. 1  osobné motorové vozidlo kategórie M1, L1e alebo L3e nadobudnuté ako dlhodobý majetok od 1. 1. 2026 do 30. 6. 2028: odpočet 50 %,
  ods. 2  nájom takého vozidla iný ako krátkodobý: odpočet 50 %,
  ods. 3  služby a tovar k vozidlu používanému aj na iný účel ako na podnikanie: odpočet 50 %,
  ods. 4 a 5  výnimky s plným odpočtom (nájom, taxislužba, autoškola, predvádzacie vozidlo; výlučne podnikanie s elektronickými záznamami podľa ods. 6),
  ods. 9  použitie výnimky sa oznamuje daňovému úradu.
https://static.slov-lex.sk/static/SK/ZZ/2004/222/20261219.html#paragraf-85n

Rozdelenie nerobí model ani tento modul: riadok návrhu dostane len značku (vehicle_id = vozidlo z evidencie, car = osobné auto mimo evidencie)
a základ, odpočítanú a neodpočítanú daň z nej vyrobí ledger.build_invoice_entries cez vehicles.split.
  detect  - ktoré riadky dokladu sú auto (záznam z čítania, EČV v evidencii, VIN, slová),
  repair  - návrh modelu s nesprávnym základom alebo kódom (celá suma s N0) sa nahradí riadkami podľa dokladu,
  mark    - značky na riadky a upozornenia do návrhu,
  state   - pri otvorenom doklade: upozornenia podľa skutočných riadkov a ponuka prepočtu podľa režimu vozidla. Nič sa nemení samo.
"""
from __future__ import annotations

import json
import re

from . import db, ledger, vehicles
from .ledger import r2
from .rules import norm

CATS, PCT, SINCE, UNTIL = ("M1", "L1e", "L3e"), 50, "2026-01-01", "2028-06-30"
FIXED = 1700.0          # hranica hmotného majetku (§ 22 ods. 2 písm. a) ZDP), tá istá ako pravidlo kancelárie S09
PLATE = re.compile(r"\b([A-Z]{2})[\s-]?(\d{3})[\s-]?([A-Z]{2})\b")
VIN = re.compile(r"\b(?=[A-HJ-NPR-Z0-9]*[A-Z])(?=[A-HJ-NPR-Z0-9]*\d)[A-HJ-NPR-Z0-9]{17}\b")
CAR = re.compile(r"automobil(?!ov\w)|motocyk|\bvozidl|\baut[oa]\b|\bskuter|\bmoped")
OTHER = re.compile(r"nakladn|uzitkov|kamion|dodavkov|tahac|\bprives|\bnaves|traktor|autobus|vysokozdvi|bicyk|kolobez|\bn[123]\b")
LEASE = re.compile(r"\bnajom|\bnajm|prenaj|lizing|leasing|splatk")
LONG = re.compile(r"lizing|leasing|operativn|splatk|mesacn|dlhodob")
SERVICE = re.compile(r"oprav|servis|udrzb|pneumat|\bolej|umyt|umyva|parkov|dialnic|poisten|poistn|\bpzp\b|\bstk\b|emisn|nahradn|sucias|prezut|nabija|dobija|cisten|geometr|prehliad"
                     r"|rohoz|nosic|\bdiel|doprav|preprav|reklam|sprostredk|znaleck|posudok|odtah|polep|lakov|myt[oa]\b|skolen|kurz|softver|aplikac|priestor|garaz|ploch|\bmiest|\bgps\b|monitoring|sledovan|zdvihak|\bstanic")
BRAND = re.compile(r"\b(?:skoda|volkswagen|vw|audi|bmw|mercedes|toyota|hyundai|kia|ford|opel|peugeot|renault|citroen|dacia|seat|cupra|volvo|mazda|nissan|suzuki|fiat|tesla|lexus|jeep|subaru|mitsubishi|porsche)\b")
BRAND_FROM = 5000.0
MODEL_RULE = ("Osobné auto (kategória M1, L1e alebo L3e) - kúpa, nájom aj služby a tovar k nemu: DPH sa odpočíta v rozsahu 50 % podľa § 85n zákona o DPH "
              "(dodanie od 1. 1. 2026 do 30. 6. 2028), plný odpočet je len pri výnimkách podľa ods. 4 a 5. § 49 ods. 2 odpočet pri aute nevylučuje. Rozdelenie dane robí program: "
              "ty daj na riadok základ bez dane, sadzbu a bežný kód nákupu (napr. N23), nikdy celú sumu s kódom N0, daň nerozdeľuj a v zdôvodnení neuvádzaj vlastný prepočet odpočtu. "
              "Kúpa auta ako dlhodobého majetku je účet 042, auto na ďalší predaj 131. ")


def category(v) -> str | None:
    """Kategória vozidla z textu: „M1“, „M1 osobné vozidlo“, „M1G“, „L3e-A2“ -> kód zo zoznamu vehicles.DMV_CATS."""
    m = re.match(r"\s*([LMNO])\s?([1-7])\s?(e?)", str(v or ""), re.I)
    if not m:
        return None
    c = m.group(1).upper() + m.group(2) + ("e" if m.group(1).upper() == "L" else "")
    return c if c in vehicles.DMV_CATS else None


def plates(text) -> list[str]:
    return list(dict.fromkeys("".join(m.groups()) for m in PLATE.finditer(str(text or ""))))


def item_in(text: str, sums: list[float]) -> dict | None:
    """Kúpa vozidla v texte PDF faktúry (čítanie bez modelu): riadok, ktorý menuje vozidlo a nesie sumu dokladu. Polia ako v odpovedi modelu:
    name, plate, vin, category. None, keď taký riadok nie je práve jeden alebo ide o službu či nájom."""
    amount = r"\d{1,3}(?:[ \u00a0.]\d{3})*,\d{2}|\d+[.,]\d{2}(?!\d)"
    want = {f"{abs(x):.2f}".replace(".", "") for x in sums if abs(x) > FIXED}
    hits = []
    for line in str(text or "").splitlines():
        flat = re.sub(r"[ \u00a0.,]", "", line)
        if not any(w in flat for w in want):
            continue
        name = re.split(amount, line, maxsplit=1)[0].strip(" -,;|")
        t = norm(name)
        if len(name) > 5 and (CAR.search(t) or VIN.search(line) or plates(name) or BRAND.search(t)) and not SERVICE.search(t) and not LEASE.search(t):
            hits.append(name)
    if len(hits) != 1:
        return None
    cat = re.search(r"kateg[oó]ri[ae][^\n]{0,25}?\b([LMNO][1-7][eG]?)\b", str(text), re.I)
    vin = VIN.search(hits[0]) or VIN.search(str(text))
    got = {"name": hits[0], "plate": next(iter(plates(hits[0])), None), "vin": vin.group(0) if vin else None, "category": cat.group(1) if cat else None}
    return {k: v for k, v in got.items() if v}


def _line_text(ln: dict, doc: dict) -> str:
    return " ".join(x for x in (ln.get("name"), ln.get("description")) if x) or ln.get("text") or doc.get("text") or ""


def _meta(doc: dict) -> dict:
    m = doc.get("meta")
    return (json.loads(m) if m else {}) if isinstance(m, str) else (m or {})


def _day(doc: dict) -> str:
    return str(doc.get("date_tax") or doc.get("date_issue") or "")


def _linked(cid: int, did) -> list[int]:
    return [r["obj_id"] for r in db.q("SELECT obj_id FROM doc_links WHERE company_id=? AND doc_id=? AND obj='vehicle'", (cid, did))] if did else []


def detect(cid: int, doc: dict, src: list[dict]) -> list[dict | None]:
    """Pre každý riadok dokladu None, alebo čo je na ňom za vozidlo: {'vehicle': riadok evidencie alebo None, 'passenger': osobné auto,
    'cat': kategória z dokladu, 'use': buy | lease | other}. Vozidlo z evidencie sa pozná podľa EČV na doklade alebo pripojenia k dokladu;
    mimo evidencie podľa záznamu z čítania (records), VIN alebo slov pri sume, ktorá je kúpou."""
    if doc.get("kind") != "FP":
        return [None] * len(src)
    meta = _meta(doc)
    rd = meta.get("read") or {}
    recs = [r.get("fields") or {} for r in rd.get("records") or [] if r.get("obj") == "vehicle"]
    goods = [r.get("fields") or {} for r in rd.get("records") or [] if r.get("obj") == "asset"]
    leased = any(r.get("obj") == "schedule" for r in rd.get("records") or []) and not goods
    texts = [_line_text(ln, doc) for ln in src]
    regs = {v["plate"]: v for v in db.q("SELECT * FROM vehicles WHERE company_id=?", (cid,))}
    whole = " ".join(str(x) for x in (*texts, doc.get("text"), rd.get("summary")) if x)
    links = _linked(cid, doc.get("id"))
    known = {p for p in (*plates(whole), *(f.get("plate") for f in recs)) if p in regs} | {v["plate"] for v in regs.values() if v["id"] in links}
    words = lambda s: {w for w in re.findall(r"[a-z0-9]+", norm(s)) if len(w) > 3 and not CAR.search(w)}
    out: list[dict | None] = []
    for ln, text in zip(src, texts):
        t, base = norm(text), abs(ledger.to_num(ln.get("base") or 0))
        lease = bool(LEASE.search(t)) or leased
        use = "lease" if lease else "buy" if base > FIXED and not SERVICE.search(t) else "other"
        own = [p for p in plates(text) if p in regs]
        if len(own) == 1 or (not own and len(known) == 1 and not plates(text)) or (len(known) == 1 and plates(text) and not own and links):
            v = regs[own[0] if own else next(iter(known))]
            cat = v.get("dmv_cat")
            out.append({"vehicle": v, "cat": cat, "passenger": cat in CATS if cat else float(v["vat_pct"]) < 100, "use": use})
            continue
        if known:                       # viac áut z evidencie na doklade a riadok nehovorí, ktorému patrí
            out.append(None)
            continue
        named = next((f for f in recs if f.get("name") and words(f["name"]) & words(text)), None)
        rec = named or (recs[0] if len(recs) == 1 else None)
        thing = next((f for f in goods if f.get("name") and words(f["name"]) & words(text)), None)
        if thing and not named and not CAR.search(t) and rec and not (words(thing["name"]) & words(rec.get("name"))):
            out.append(None)            # iný majetok na tom istom doklade
            continue
        cat = category((rec or {}).get("dmv_cat"))
        if rec is None:                 # bez záznamu z čítania: len kúpa alebo dlhodobý nájom, nie každá zmienka o aute
            sure = CAR.search(t) or VIN.search(text)
            if not (use == "buy" and (sure or (base >= BRAND_FROM and BRAND.search(t)))) and not (lease and CAR.search(t) and not SERVICE.search(t)):
                out.append(None)
                continue
        elif use == "other" and named and (base > FIXED or ledger.to_num(ln.get("base") or 0) < 0):
            use = "buy"
        other = bool(OTHER.search(t + " " + norm((rec or {}).get("name"))))
        out.append({"vehicle": None, "cat": cat, "passenger": cat in CATS if cat else not other, "use": use,
                    "short": use == "lease" and not leased and not LONG.search(t)})
    return out


def original(cid: int, doc: dict) -> dict | None:
    """Pôvodná faktúra, ktorú dobropis opravuje: {'split': bol odpočet rozdelený, 'vehicle_id', 'account': účet majetku}; None = nejde o dobropis alebo sa nenašla."""
    meta = _meta(doc)
    ref = ((meta.get("read") or {}).get("credit_of") or {}).get("id")
    num = (meta.get("corrects") or {}).get("number")
    if not ref and num and doc.get("partner_id"):
        o = db.one("SELECT id FROM documents WHERE company_id=? AND partner_id=? AND kind='FP' AND id<>? AND ext_number=? ORDER BY id DESC", (cid, doc["partner_id"], doc.get("id") or 0, num))
        ref = o["id"] if o else None
    rows = db.q("SELECT vat_part, vehicle_id, md FROM entries WHERE company_id=? AND doc_id=? ORDER BY id", (cid, ref)) if ref else []
    if not rows:
        return None
    return {"split": any(r["vat_part"] == "N" for r in rows), "vehicle_id": next((r["vehicle_id"] for r in rows if r["vehicle_id"]), None),
            "account": next((r["md"] for r in rows if re.match(r"0[1-4]", r["md"])), None)}


def _tax(ln: dict) -> float:
    base = ledger.to_num(ln.get("base") or 0)
    return r2(ln["vat"]) if ln.get("vat") not in (None, "") else r2(base * float(ln.get("rate") or 0) / 100)


def _codes() -> dict:
    return {c["code"]: c for c in db.q("SELECT code, side, rate FROM vat_codes")}


def _deductible(ln: dict, codes: dict) -> bool:
    c = codes.get(ln.get("vat_code") or "")
    return bool(c and c["side"] == "in" and c["rate"])


_money = ledger._sk         # suma v texte pre človeka: 28 000,00


def repair(lines: list[dict], src: list[dict], infos: list[dict | None], base_lines: list[dict]) -> tuple[list[dict], list[dict | None], list[str]]:
    """Návrh modelu pri doklade s vozidlom: z odpovede sa berie účet a text, základ, daň a kód sú z dokladu (base_lines = návrh pravidiel, riadok
    na riadok s src). Keď ich model dal inak (celá suma s N0, vlastné rozdelenie dane), riadky vozidla sa nahradia a povie sa to.
    Vráti riadky, ich vozidlá a upozornenia."""
    codes = _codes()
    idx = [i for i, f in enumerate(infos) if f]
    if not idx:
        return lines, [None] * len(lines), []
    whole = len(idx) == len(src)
    num = lambda x: abs(ledger.to_num(x.get("base") or 0))

    def near(ln):           # riadok dokladu, ku ktorému riadok návrhu patrí: podľa základu alebo sumy s daňou, inak podľa textu
        hit = next((i for i, s in enumerate(src) if min(abs(num(ln) - num(s)), abs(num(ln) - abs(ledger.to_num(s.get("base") or 0) + _tax(s)))) <= 0.02), None)
        if hit is None:
            t = norm(ln.get("text"))
            hit = next((i for i, s in enumerate(src) if s.get("name") and norm(s["name"])[:40] and norm(s["name"])[:40] in t), None)
        return hit if hit is not None else (idx[0] if whole else None)
    at = [near(ln) for ln in lines]
    mine = [k for k, i in enumerate(at) if i in idx]
    fixable = [i for i in idx if _deductible(base_lines[i], codes)]
    asset = lambda acct, i: base_lines[i]["account"] if infos[i]["use"] == "buy" and str(acct)[:1] == "5" and str(base_lines[i]["account"])[:1] == "0" else acct
    ok = mine and abs(sum(num(lines[k]) for k in mine) - sum(num(src[i]) for i in idx)) <= 0.02 and all(_deductible(lines[k], codes) for k in mine if at[k] in fixable) \
        and all(asset(lines[k]["account"], at[k]) == lines[k]["account"] for k in mine)
    if ok or not fixable or not mine:
        warn = [] if ok or not fixable else ["model pri vozidle nedodržal základ a daň z dokladu - over riadky"]
        return lines, [infos[i] if i is not None else None for i in at], warn
    said = ", ".join(f"{lines[k].get('account')} {_money(ledger.to_num(lines[k].get('base') or 0))} {lines[k].get('vat_code') or 'bez kódu DPH'}" for k in mine)
    new, where = [], []
    for i in idx:
        pool = [k for k in mine if at[k] == i] or mine
        k = max((x for x in pool if str(lines[x].get("account"))[:3] != "343"), key=lambda x: num(lines[x]), default=pool[0])
        acct = lines[k]["account"] if str(lines[k]["account"])[:3] != "343" else base_lines[i]["account"]
        new.append({**base_lines[i], "account": asset(acct, i), "center_id": lines[k].get("center_id") or base_lines[i].get("center_id"),
                    "text": (lines[k].get("text") if whole and len(idx) == 1 else None) or base_lines[i].get("text")})
        where.append(infos[i])
    first = mine[0]
    keep = [(ln, infos[at[k]] if at[k] is not None else None) for k, ln in enumerate(lines) if k not in mine]
    before = sum(1 for k in range(first) if k not in mine)
    pairs = keep[:before] + list(zip(new, where)) + keep[before:]
    return [p[0] for p in pairs], [p[1] for p in pairs], [f"model navrhol riadky vozidla inak, než je na doklade ({said}) - program ich nahradil: základ, daň a kód DPH sú z dokladu, rozdelenie odpočtu robí program"]


def mark(company: dict, doc: dict, lines: list[dict], infos: list[dict | None]) -> tuple[list[str], list[str]]:
    """Označí riadky návrhu, ktoré sú vozidlo (vehicle_id alebo car), a vráti poznámky a upozornenia. Tovar na ďalší predaj (13x, 504) nie je
    dlhodobý majetok, pravidlo sa naň nevzťahuje; rovnako samozdanenie, ktoré sa rozdelí len ručne."""
    if not any(infos):
        return [], []
    codes, day, payer = _codes(), _day(doc), bool(company.get("vat_payer"))
    notes, warn = [], []
    credit = any(ledger.to_num(ln.get("base") or 0) < 0 for ln in lines)
    orig = original(company["id"], doc) if credit else None
    for ln, f in zip(lines, infos):
        acct = str(ln.get("account") or "")
        if not f or acct[:2] == "13" or acct[:3] == "504":
            continue
        v, code = f["vehicle"], codes.get(ln.get("vat_code") or "")
        limited = f["passenger"] if not v else float(v["vat_pct"]) < 100
        if payer and limited and code and code["side"] == "rc":
            warn.append("osobné auto so samozdanením: odpočet v rozsahu 50 % (§ 85n zákona o DPH) program pri samozdanení nerozdelí - zaúčtuj ho ručne v denníku")
            continue
        if payer and orig and _deductible(ln, codes):       # dobropis: odpočet sa opravuje v rozsahu, v akom bol uplatnený
            if not orig["split"]:
                notes.append("dobropis k vozidlu: pôvodná faktúra má plný odpočet, oprava je v tom istom rozsahu")
                continue
            if orig["vehicle_id"]:
                ln["vehicle_id"] = orig["vehicle_id"]
            else:
                ln["car"] = True
            notes.append("dobropis k vozidlu: odpočet je rozdelený rovnako ako pri pôvodnej faktúre")
            continue
        if payer and limited and _deductible(ln, codes) and day and day < SINCE:
            warn.append("osobné auto s dodaním pred 1. 1. 2026: § 85n zákona o DPH sa nepoužije, návrh má plný odpočet - pri použití aj na iný účel ako na podnikanie over rozsah odpočtu (§ 49 ods. 5)")
            continue
        if v:
            ln["vehicle_id"] = v["id"]
            notes.append(f"vozidlo {v['plate']} z evidencie: odpočet DPH {float(v['vat_pct']):g} %, daňovo {float(v['tax_pct']):g} %" if payer else f"vozidlo {v['plate']} z evidencie: daňovo {float(v['tax_pct']):g} %")
            continue
        if not payer or not f["passenger"] or (day and day > UNTIL):
            continue
        if not _deductible(ln, codes):
            if ln.get("_taxed"):
                warn.append("osobné auto je podľa pravidla navrhnuté bez odpočtu DPH: § 85n zákona o DPH dáva odpočet v rozsahu 50 % - over, či firma nemá nárok na odpočet")
            continue
        if f.get("short"):
            warn.append("nájom auta: ak nejde o krátkodobý nájom, odpočet je v rozsahu 50 % (§ 85n ods. 2 zákona o DPH) - pridaj vozidlo do evidencie a riadky prepočítaj")
            continue
        ln["car"] = True
        para = {"buy": 1, "lease": 2}.get(f["use"], 3)
        warn.append(f"osobné auto nie je v evidencii vozidiel: DPH je odpočítaná v rozsahu 50 % (§ 85n ods. {para} zákona o DPH) - over výnimky s plným odpočtom: ods. 4 (nájom, taxislužba, autoškola, "
                    "predvádzacie auto) a ods. 5 (výlučne podnikanie s elektronickými záznamami), použitie výnimky sa oznamuje daňovému úradu (ods. 9)")
        if not f["cat"]:
            warn.append("kategória vozidla na doklade nie je: 50 % platí pre M1, L1e a L3e, pri N1 je odpočet plný")
        if credit:
            warn.append("dobropis k autu: pôvodná faktúra sa nenašla - over, v akom rozsahu bola z nej daň odpočítaná (§ 53 zákona o DPH)")
    for ln in lines:
        ln.pop("_taxed", None)
    return list(dict.fromkeys(notes)), list(dict.fromkeys(warn))


# ------------------------------------------------------------------ otvorený doklad: upozornenia a prepočet podľa vozidla
def _rows(cid: int, did: int) -> list[dict]:
    return db.q("SELECT * FROM entries WHERE company_id=? AND doc_id=? ORDER BY id", (cid, did))


def _groups(rows: list[dict]) -> list[dict] | None:
    """Riadky dokladu po položkách: základ (Z alebo bez kódu) a k nemu neodpočítaná (N) a odpočítaná (D) daň. None = riadky sa takto poskladať nedajú."""
    out: list[dict] = []
    for r in rows:
        neg = r["md"].startswith("321")
        acct = r["d"] if neg else r["md"]
        if not (r["md"].startswith("321") or r["d"].startswith("321")):
            out.append({"other": r})
        elif r["vat_part"] == "D" and acct.startswith("343"):
            g = next((g for g in reversed(out) if "z" in g and g["z"]["vat_code"] == r["vat_code"] and not g["tax"]), None)
            if not g:
                return None
            g["tax"].append(r)
        elif r["vat_part"] == "N":
            g = next((g for g in reversed(out) if "z" in g and g["z"]["vat_code"] == r["vat_code"] and not g["nd"]), None)
            if not g:
                return None
            g["nd"].append(r)
        else:
            out.append({"z": r, "acct": acct, "neg": neg, "tax": [], "nd": []})
    return out


def _all(g: dict) -> list[dict]:
    return [g["other"]] if "other" in g else [g["z"], *g["nd"], *g["tax"]]


KEEP = ("date", "partner_id", "center_id", "project_id", "ref", "ref_d", "vat_period")


def _recalc(company: dict, d: dict, groups: list[dict], infos: list[dict | None], v: dict) -> list[dict] | None:
    """Riadky dokladu podľa režimu vozidla v (ostatné položky bez zmeny); None, keď sa prepočítať nedajú (cudzia mena, samozdanenie)."""
    codes, payer = _codes(), bool(company.get("vat_payer"))
    src = [ln for ln in _meta(d).get("lines") or [] if ledger.to_num(ln.get("base") or 0)]
    gross = r2(sum(abs(ledger.to_num(ln["base"]) + _tax(ln)) for ln in src))
    out = []
    for g, f in zip(groups, infos):
        if "other" in g or not f or g["acct"][:1] not in "05" or g["acct"][:3] == "504":
            out += _all(g)
            continue
        z = g["z"]
        if z["currency"] or z["vat_code"] == "REF":
            return None
        code = codes.get(z["vat_code"] or "")
        if code and code["side"] == "rc":
            return None
        sign = -1 if g["neg"] else 1
        ln = {"account": g["acct"], "text": z["text"], "vehicle_id": v["id"], "vat_code": z["vat_code"], "dppo_note": z["dppo_note"]}
        if code and code["side"] == "in" and code["rate"]:
            todo = [{**ln, "base": sign * z["amount"], "vat": r2(sum(r["amount"] for r in g["tax"] + g["nd"])), "rate": code["rate"]}]
        elif payer and float(v["vat_pct"]) and len(groups) == 1 and any(_tax(x) for x in src) and abs(gross - z["amount"]) <= 0.02 \
                and all(f"N{float(x.get('rate') or 0):g}" in codes or not _tax(x) for x in src):       # celá suma bez odpočtu: základ a daň späť z dokladu
            todo = [{**ln, "base": sign * abs(ledger.to_num(x["base"])), "vat": abs(_tax(x)) or None, "rate": x.get("rate") or 0,
                     "vat_code": f"N{float(x['rate']):g}" if _tax(x) else "N0"} for x in src]
        else:
            todo = [{**ln, "base": sign * z["amount"], "rate": 0}]
        over = {k: z[k] for k in KEEP if z[k] is not None}
        out += [{**r, **over} for r in ledger.build_invoice_entries(company, d, todo)]
    return out


def _print(rows: list[dict], full: bool = True) -> list[tuple]:
    return [(ledger.plain(r["md"]), ledger.plain(r["d"]), r2(r["amount"]), r.get("vat_code") or "", r.get("vat_part") or "", r2(r.get("pp") or 0), *((r.get("vehicle_id") or 0,) if full else ())) for r in rows]


def _open(cid: int, d: dict, rows: list[dict] | None):
    """Spoločný základ pre state a rows_for: firma, riadky po položkách, vozidlá pri nich a vozidlo z evidencie, ak je pri doklade práve jedno."""
    if d.get("kind") != "FP" or d.get("status") not in ("inbox", "proposed"):
        return None
    rows = _rows(cid, d["id"]) if rows is None else rows
    groups = _groups(rows) if rows else None
    if not groups:
        return None
    infos = [None] * len(groups)
    lines = [(i, {"text": g["z"]["text"], "base": g["z"]["amount"]}) for i, g in enumerate(groups) if "z" in g]
    for (i, _), f in zip(lines, detect(cid, d, [ln for _, ln in lines])):
        infos[i] = f
    here = {r["vehicle_id"] for r in rows if r["vehicle_id"]}
    if here:                    # riadky už vozidlo majú: prepočet sa týka len ich položiek
        infos = [f if "z" in g and any(r["vehicle_id"] for r in _all(g)) else None if f and f["vehicle"] else f for g, f in zip(groups, infos)]
        for i, g in enumerate(groups):
            vid = next((r["vehicle_id"] for r in _all(g) if r["vehicle_id"]), None)
            if vid and "z" in g and (not infos[i] or not infos[i]["vehicle"] or infos[i]["vehicle"]["id"] != vid):
                infos[i] = {"vehicle": vehicles.get(cid, vid), "cat": None, "passenger": True, "use": (infos[i] or {}).get("use") or "other"}
    mine = {f["vehicle"]["id"]: f["vehicle"] for f in infos if f and f["vehicle"]}
    company = db.one("SELECT * FROM companies WHERE id=?", (cid,))
    return company, rows, groups, infos, next(iter(mine.values())) if len(mine) == 1 else None


def rows_for(cid: int, d: dict, vid: int) -> list[dict]:
    """Riadky nezaúčtovaného dokladu prepočítané podľa režimu vozidla vid (tlačidlo Prepočítať riadky)."""
    o = _open(cid, d, None)
    v = vehicles.get(cid, vid)
    new = _recalc(o[0], d, o[2], [({**f, "vehicle": v} if f else None) for f in o[3]], v) if o else None
    if not new:
        raise ValueError("Riadky tohto dokladu sa podľa vozidla prepočítať nedajú (cudzia mena, samozdanenie alebo ručne upravené riadky dane) - uprav ich ručne")
    return new


def _asset_hint(cid: int, d: dict, groups: list[dict]) -> str | None:
    """Karta majetku pripojená k jedinému dokladu a riadky, ktoré jej nezodpovedajú: majetok ostal v náklade, alebo sa zmenila cena."""
    cards = db.q("SELECT a.inv_no, a.name, a.cost FROM doc_links l JOIN assets a ON a.id=l.obj_id AND a.company_id=l.company_id WHERE l.company_id=? AND l.obj='asset' AND l.doc_id=? "
                 "AND NOT EXISTS (SELECT 1 FROM doc_links x WHERE x.obj='asset' AND x.obj_id=l.obj_id AND x.doc_id<>l.doc_id)", (cid, d["id"]))
    if len(cards) != 1:
        return None
    c = cards[0]
    fixed = r2(sum(r["amount"] * (-1 if g["neg"] else 1) for g in groups if "z" in g and g["acct"][:2] in ("01", "02", "03", "04") for r in (g["z"], *g["nd"])))
    if fixed:
        return None if abs(fixed - c["cost"]) <= 0.02 else f"Karta majetku {c['inv_no']} {c['name']} má obstarávaciu cenu {_money(c['cost'])}, riadky dokladu dávajú {_money(fixed)} - oprav cenu na karte alebo riadky"
    for g in groups:
        if "z" in g and g["acct"][:1] == "5" and any(abs(x - c["cost"]) <= 0.02 for x in (g["z"]["amount"], g["z"]["amount"] + sum(r["amount"] for r in g["nd"]), g["z"]["amount"] + sum(r["amount"] for r in g["nd"] + g["tax"]))):
            return f"Karta majetku {c['inv_no']} {c['name']} je založená, riadok dokladu je však stále v náklade (účet {g['acct']}) - zmeň účet na 042 alebo 022, inak bude majetok v náklade aj v odpisoch"
    return None


def state(cid: int, d: dict, rows: list[dict] | None = None) -> dict:
    """Pre obrazovku a pre schválenie: {'warn': upozornenie na odpočet pri osobnom aute alebo None, 'hints': [ďalšie upozornenia],
    'recalc': {vehicle_id, plate, vat_pct, tax_pct, same, now, new} keď riadky nezodpovedajú vozidlu z evidencie}."""
    out: dict = {"warn": None, "hints": [], "recalc": None}
    o = _open(cid, d, rows)
    if not o:
        return out
    company, rows, groups, infos, v = o
    hint = _asset_hint(cid, d, groups)
    if hint:
        out["hints"].append(hint)
    apart = next(((g["acct"], a) for g in groups if "z" in g for r in g["nd"] if (a := r["d"] if g["neg"] else r["md"]) != g["acct"]), None)
    if apart:               # účet základu zmenený ručne a riadok neodpočítanej dane ostal: cena by bola na dvoch účtoch
        out["hints"].append(f"Neodpočítaná DPH je na účte {apart[1]}, jej základ na účte {apart[0]} - daj obom riadkom rovnaký účet")
    day, codes = _day(d), _codes()
    credit = any(g.get("neg") for g in groups)
    if not day or day < SINCE or (credit and original(cid, d)):        # odpočet podľa staršieho práva alebo podľa pôvodnej faktúry: nič neponúkať
        return out
    if company.get("vat_payer") and day <= UNTIL:
        taxed = any(_tax(ln) for ln in _meta(d).get("lines") or [])
        for g, f in zip(groups, infos):
            if not f or "z" not in g or g["acct"][:1] not in "05" or g["acct"][:3] == "504":
                continue
            if not f["passenger"] or f.get("short") or (f["vehicle"] and (float(f["vehicle"]["vat_pct"]) == 100 or not float(f["vehicle"]["vat_pct"]))):
                continue
            code = codes.get(g["z"]["vat_code"] or "")
            if code and code["side"] == "in" and code["rate"] and g["tax"] and not g["nd"]:
                out["warn"] = ("Osobné auto má v riadkoch plný odpočet DPH. § 85n zákona o DPH ho dáva v rozsahu 50 %, plný len pri výnimkách podľa ods. 4 a 5. "
                               "Oprav riadky, alebo zapíš vozidlo do evidencie s jeho režimom a riadky prepočítaj")
            elif taxed and (not code or code["side"] == "none") and f["use"] != "other":
                out["warn"] = ("Osobné auto má v riadkoch celú sumu bez odpočtu DPH. § 85n zákona o DPH dáva odpočet v rozsahu 50 %. "
                               "Oprav riadky, alebo zapíš vozidlo do evidencie s jeho režimom a riadky prepočítaj")
    if v and not apart:
        new = _recalc(company, d, groups, infos, v)
        if new and _print(new) != _print(rows):
            ded = lambda rs: r2(sum(r["amount"] for r in rs if r.get("vat_part") == "D" and r["md"].startswith("343")) - sum(r["amount"] for r in rs if r.get("vat_part") == "D" and r["d"].startswith("343")))
            out["recalc"] = {"vehicle_id": v["id"], "plate": v["plate"], "vat_pct": float(v["vat_pct"]), "tax_pct": float(v["tax_pct"]), "same": _print(new, False) == _print(rows, False),
                             "now": ded(rows), "new": ded(new), "pp_now": r2(sum(r["pp"] or 0 for r in rows)), "pp_new": r2(sum(r.get("pp") or 0 for r in new))}
    return out
