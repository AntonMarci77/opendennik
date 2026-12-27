"""Vrstva predkontácie. Navrhuje, nikdy neúčtuje - výstup je vždy návrh (status draft),
ktorý schvaľuje účtovník. Tri úrovne, od najlacnejšej:

  1. história partnera (ako sa rovnaký dodávateľ účtoval naposledy),
  2. pravidlá návrhu firmy a kancelárie (app/rules.py: vzor alebo partner dá účet, kód DPH, nedaňový podiel, text, stredisko),
     potom kľúčové slová programu (KEYWORDS),
  3. jazykový model (voliteľne, cez rozhranie nižšie) - dostane doklad, osnovu, kódy DPH
     a históriu partnera a vráti rovnakú štruktúru riadkov.

Model je len ďalší klient API s rolou "draft": nemá ako doklad zaúčtovať ani zmeniť
zaúčtované riadky. Každý návrh nesie zdôvodnenie a istotu, všetko ide do audit logu.
"""
from __future__ import annotations

import json
import re

from . import cars, db, engine, reader, rules

KEYWORDS = [  # (regex, účet, pp %, poznámka)
    (r"n[aá]jom|pren[aá]jom|rent", "518", 0, None),
    (r"telef[oó]n|mobil|internet|hosting|dom[eé]na|softv[eé]r|licenc|predplatn|subscription|cloud", "518", 0, None),
    (r"elektrin|plyn|energi|teplo|vodn[eé]|sto[cč]n[eé]", "502", 0, None),
    (r"nafta|benz[ií]n|phm|pohonn|diesel|natural 95", "501", 0, None),
    (r"poisten|poistn[eé]", "548", 0, None),
    (r"ob[cč]erstven|catering|reprezent|poho[sš]ten", "513", 100, "§ 21 ods. 1 písm. h) ZDP - reprezentácia"),
    (r"oprav|servis|[uú]dr[zž]b", "511", 0, None),
    (r"parkovn|parking|dia[lľ]ni[cč]n|m[ýy]to", "518", 0, None),
    (r"letenk|ubytovan|hotel|cestovn", "512", 0, None),
    (r"[uú][cč]tovn|audit|pr[aá]vn|poradenstv|konzult|marketing|reklam|preklad|doprav|kuri[eé]r|po[sš]tovn", "518", 0, None),
    (r"kancel[aá]rsk|papier|toner|materi[aá]l|drog[eé]ri", "501", 0, None),
    (r"tovar", "131", 0, None),
]


def _history(company_id: int, partner_id: int | None, kind: str) -> list[dict]:
    if not partner_id:
        return []
    # účet nákladu alebo výnosu je ten, ktorý nie je záväzkom či pohľadávkou - pri dobropise sú strany otočené
    counter = "321" if kind == "FP" else "311"
    acct = f"CASE WHEN e.md LIKE '{counter}%' THEN e.d ELSE e.md END"
    return db.q(f"""SELECT {acct} AS account, e.vat_code, e.center_id, e.project_id, e.pp, e.amount, e.dppo_note,
                           count(*) AS n, max(e.date) AS last
                    FROM entries e JOIN documents d ON d.id=e.doc_id
                    WHERE e.company_id=? AND e.partner_id=? AND d.kind=? AND e.status='posted'
                          AND (e.vat_part='Z' OR e.vat_part IS NULL) AND substr({acct}, 1, 3) NOT IN ('343', '314', '324', '311', '321')
                    GROUP BY {acct}, e.vat_code, e.center_id ORDER BY last DESC, n DESC LIMIT 5""",
                (company_id, partner_id, kind))


# členské štáty EÚ okrem SK (GR aj EL): DPH z ich dokladu je zahraničná daň s možným vrátením podľa § 55f, nie odpočet v priznaní
EU = {"AT", "BE", "BG", "CY", "CZ", "DE", "DK", "EE", "EL", "GR", "ES", "FI", "FR", "HR", "HU", "IE", "IT", "LT", "LU", "LV", "MT", "NL", "PL", "PT", "RO", "SE", "SI"}


def _country(partner: dict | None, meta: dict) -> str:
    """Štát dodávateľa. Rozhoduje predpona IČ DPH partnera, potom jeho štát iný než SK; pri partnerovi bez toho (nový partner má SK len
    ako predvolenú hodnotu) predpona IČ DPH a štát z prečítaného dokladu. Bez údaju SK."""
    pre = lambda v: (re.match(r"\s*([A-Za-z]{2})\s*[0-9A-Za-z]", str(v or "")) or [None, None])[1]
    two = lambda v: str(v).strip().upper() if v and len(str(v).strip()) == 2 else None
    sup = meta.get("supplier") or {}
    for v in (pre((partner or {}).get("ic_dph")), two((partner or {}).get("country")) if two((partner or {}).get("country")) != "SK" else None,
              pre(sup.get("ic_dph")), two(sup.get("country")), two((partner or {}).get("country"))):
        if v:
            return v.upper()
    return "SK"


def _foreign_code(country: str) -> str:
    """Kód pre nákup s DPH iného štátu: z členského štátu REF (daň ide do nákladu a do knihy vrátenia DPH), inak N0 (celá suma do nákladu)."""
    return "REF" if country in EU else "N0"


def _to_gross(ln: dict) -> None:
    """Riadok bez nároku na odpočet: základ sa zvýši o daň z dokladu (alebo základ x sadzba) a daň sa na riadku zruší."""
    base = float(ln.get("base") or 0)
    tax = abs(float(ln["vat"])) if ln.get("vat") not in (None, "") else abs(base) * float(ln.get("rate") or 0) / 100
    full = round(base + (-tax if base < 0 else tax), 2)
    if ln.get("pp") and base:
        ln["pp"] = round(float(ln["pp"]) * full / base, 2)
    ln.update(base=full, vat=None, rate=0, vat_code="N0")


def _safe_codes(lines: list[dict], kind: str, country: str, payer: bool) -> list[str]:
    """Posledná kontrola návrhu (pravidiel aj modelu), aby zápis nezlyhal a zahraničná daň sa neodpočítala ako slovenská:
    - prijatý doklad zo zahraničia so sadzbou a tuzemským kódom nákupu (N23, N19B ...) dostane REF alebo N0,
    - kód, ktorý v číselníku nie je (N21 pri českej sadzbe, stará sadzba), sa nahradí: nákup ide celou sumou do nákladu bez odpočtu.
    Vráti upozornenia pre účtovníka."""
    if not payer:
        return []
    known = {c["code"]: c for c in db.q("SELECT code, side FROM vat_codes")}
    warn = []
    for ln in lines:
        code, rate = ln.get("vat_code"), float(ln.get("rate") or 0)
        if code == "REF" and ln.get("country"):
            continue                        # už upravený riadok (druhý prechod po návrhu modelu)
        if kind == "FP" and country != "SK" and rate and code and (code not in known or known[code]["side"] == "in" or code in ("REF", "N0")):
            new = _foreign_code(country)
            if new == "REF":
                ln.update(vat_code="REF", country=country)
                warn.append(f"DPH {rate:g} % je daň štátu {country}: nie je odpočítaná, ide do nákladu a do knihy vrátenia DPH (kód REF); ak sa o vrátenie nežiada, zmeň kód na N0")
            else:
                _to_gross(ln)
                warn.append(f"DPH {rate:g} % je daň štátu {country} mimo EÚ: celá suma ide do nákladu bez odpočtu (kód N0)")
        elif code and code not in known:
            if kind == "FP":
                _to_gross(ln)
                warn.append(f"sadzba {rate:g} % nemá v číselníku kód DPH (kód {code}): riadok je navrhnutý celou sumou bez odpočtu (N0) - over sadzbu a štát dodávateľa")
            else:
                ln["vat_code"] = None
                warn.append(f"sadzba {rate:g} % nemá v číselníku kód DPH (kód {code}): riadok je bez kódu DPH - doplň ho")
    return list(dict.fromkeys(warn))


def _carry_vat(lines: list[dict], src: list[dict]) -> None:
    """Daň z prečítaného dokladu má prednosť pred výpočtom základ x sadzba (rozdiel centa na bloku): riadkom návrhu bez dane sa doplní
    daň z riadkov dokladu s tou istou sadzbou, ak sedia ich základy - jeden k jednému, alebo súčtom, keď návrh riadky sadzby spojil."""
    rates = {float(ln.get("rate") or 0) for ln in lines if ln.get("vat") in (None, "") and float(ln.get("rate") or 0)}
    for r in rates:
        mine = [ln for ln in lines if float(ln.get("rate") or 0) == r]
        theirs = [x for x in src if float(x.get("rate") or 0) == r]
        if not theirs or any(x.get("vat") in (None, "") for x in theirs) or any(ln.get("vat") not in (None, "") for ln in mine):
            continue
        if abs(sum(float(ln.get("base") or 0) for ln in mine) - sum(float(x.get("base") or 0) for x in theirs)) > 0.005:
            continue
        if len(mine) == 1:
            mine[0]["vat"] = round(sum(float(x["vat"]) for x in theirs), 2)
        elif len(mine) == len(theirs):
            left = list(theirs)
            for ln in mine:
                hit = next((x for x in left if abs(float(x.get("base") or 0) - float(ln.get("base") or 0)) <= 0.005), None)
                if hit is None:
                    for l2 in mine:
                        l2["vat"] = None
                    break
                ln["vat"] = float(hit["vat"]); left.remove(hit)


def _vat_code(company: dict, partner: dict | None, kind: str, rate: float, category: str | None, goods: bool, country: str | None = None) -> str | None:
    if not company.get("vat_payer"):
        return None
    r = f"{rate:g}" if rate else "23"
    country = country or (partner or {}).get("country") or "SK"
    if kind == "FV":
        if category == "AE":
            return "VPDP"
        if category == "K":
            return "VEUT" if goods else "VEUS"
        if category == "G":
            return "VEX"
        if category in ("E", "O"):
            return "VOSL"
        return f"V{r}"
    if category == "AE" and country == "SK":
        return "NPDP23"
    if category in ("K", "AE") or (country != "SK" and not rate):
        return f"NEUT{r}" if goods else f"NEUS{r}"
    if country != "SK" and rate:            # doklad s daňou iného štátu: nikdy tuzemský kód s odpočtom
        return _foreign_code(country)
    if category in ("E", "O", "Z") or not rate:
        return "N0"
    return f"N{r}"


def _gross(lines: list[dict], total: float | None) -> list[dict]:
    """Firma, ktorá nie je platiteľ DPH: daň z prijatej faktúry je súčasť nákladu, riadok preto nesie sumu s daňou a žiadny kód DPH.
    Riadky, ktorých súčet už dáva sumu dokladu, sa neprepočítajú; zaokrúhľovací rozdiel do sumy dokladu dostane posledný riadok,
    väčší rozdiel ostáva a schválenie sa naň opýta (ledger.total_gap)."""
    if not (total and abs(sum(float(ln.get("base") or 0) for ln in lines) - total) <= 0.005):
        for ln in lines:
            base = float(ln.get("base") or 0)
            tax = abs(float(ln["vat"])) if ln.get("vat") not in (None, "") else abs(base) * float(ln.get("rate") or 0) / 100
            full = round(base + (-tax if base < 0 else tax), 2)
            if ln.get("pp") and base:
                ln["pp"] = round(float(ln["pp"]) * full / base, 2)
            ln["base"] = full
        diff = round((total or 0) - sum(ln["base"] for ln in lines), 2)
        if total and lines and abs(diff) <= 0.02 + 0.01 * len(lines):
            lines[-1]["base"] = round(lines[-1]["base"] + diff, 2)
    return [{**ln, "vat_code": None, "vat": None, "rate": 0} for ln in lines]


def propose(company_id: int, doc: dict, use_model: bool | None = None, log: list | None = None, ask: bool = False) -> dict:
    """Vráti {'lines': [...], 'confidence': 0..1, 'note': str} pre faktúru (FP/FV). use_model: None = podľa nastavenia firmy
    a stroja, False = len pravidlá a história (nič neopúšťa počítač).
    ask = účtovník chce iný návrh, než už doklad má: model (ak ho firma má povolený) sa opýta aj vtedy, keď sú si pravidlá isté."""
    company = db.one("SELECT * FROM companies WHERE id=?", (company_id,))
    partner = db.one("SELECT * FROM partners WHERE id=?", (doc["partner_id"],)) if doc.get("partner_id") else None
    meta = json.loads(doc["meta"]) if isinstance(doc.get("meta"), str) and doc.get("meta") else (doc.get("meta") or {})
    kind = doc["kind"]
    rate0 = meta.get("rate", 23 if company.get("vat_payer") else 0)
    one = {"name": doc.get("text"), "base": meta.get("total_net") or 0, "rate": rate0}
    if not one["base"] and doc.get("total"):        # doklad má len sumu na úhradu (hlavička doplnená ručne): suma je s DPH
        one["base"] = round(doc["total"] / (1 + float(rate0 or 0) / 100), 2)
        one["vat"] = round(doc["total"] - one["base"], 2) if rate0 else None
    if doc.get("total") and kind == "FP" and not company.get("vat_payer"):       # neplatiteľ: jeden riadok na celú sumu dokladu
        one = {"name": doc.get("text"), "base": doc["total"], "rate": 0}
    src = meta.get("lines") or [one]
    hist = _history(company_id, doc.get("partner_id"), kind)
    country = _country(partner, meta)
    book = rules.for_company(company_id)
    who = partner or {k: (meta.get("supplier" if kind == "FP" else "customer") or {}).get(k) for k in ("ico", "ic_dph", "name")}
    autos = cars.detect(company_id, doc, src)          # riadky dokladu, na ktorých je vozidlo (§ 85n zákona o DPH, app/cars.py)
    lines, notes, conf = [], [], []
    for ln, auto in zip(src, autos):
        text = " ".join(x for x in (ln.get("name"), ln.get("description")) if x) or (doc.get("text") or "")
        rate = float(ln.get("rate") or 0)
        cat = ln.get("tax_category")
        acct, pp_pct, why, c, center, dppo_note = None, 0, "", 0.3, None, None
        # suma riadka pre pravidlo s rozsahom: základ, u neplatiteľa s daňou (jeho vstupná cena)
        amount = abs(float(ln.get("base") or 0)) * (1 if company.get("vat_payer") else 1 + rate / 100)
        rule = rules.match(book, kind, text, who, amount)
        kw = next((k for k in KEYWORDS if re.search(k[0], text.lower())), None) if kind == "FP" else None
        firm = bool(rule) and rule["scope"] == "firma"
        if rule and hist:           # s históriou partnera je pravidlo so vzorom textu len nápoveď, rovnako ako kľúčové slovo;
            if rule["group"] == "text":         # pravidlo len podľa partnera pred jeho vlastnou históriou v programe ustúpi celkom
                kw = (rule["account"], rule["account"][:3], rule["pp_pct"] or 0, rule["dppo_note"])
            rule = None
        if hist:
            h = hist[0]
            acct, center = h["account"], h["center_id"]
            c = min(0.6 + 0.1 * h["n"], 0.95)
            why = f"rovnako ako posledných {h['n']}x pri tomto partnerovi ({h['account']})"
            if h["pp"] and h["amount"]:
                pp_pct, dppo_note = round(100 * h["pp"] / h["amount"]), h["dppo_note"]
            if kw and kw[1] != h["account"][:3]:
                alt = next((x for x in hist if x["account"][:3] == kw[1]), None)
                if alt:
                    acct, center, why = alt["account"], alt["center_id"], f"text položky + história partnera ({alt['account']})"
                else:
                    hint = kw[0] if kw[0][:3] == kw[1] else kw[1]          # pravidlo nesie celý účet (aj analytiku), kľúčové slovo syntetiku
                    acct, pp_pct, dppo_note, c = hint, kw[2], kw[3], 0.5
                    why = f"partner sa doteraz účtoval na {h['account']}, text položky ukazuje na {hint} - skontrolovať"
        elif rule:
            acct, pp_pct, dppo_note, center, c = rule["account"], rule["pp_pct"] or 0, rule["dppo_note"], rule["center_id"], 0.6
            why = f"{rules.label(rule)} ({acct})" + (f" - {rule['note']}" if rule["note"] else "")
        elif kw and kind == "FP":
            acct, pp_pct, dppo_note, c = kw[1], kw[2], kw[3], 0.55
            why = f"podľa textu položky ({kw[1]})"
        if not acct:
            acct = "518" if kind == "FP" else "602"
            why = "predvolený účet - partner bez histórie, text nič nenapovedá"
        if auto and auto["use"] == "buy" and acct[:1] == "5" and not firm:       # kúpa vozidla nie je náklad, ani keď sa u toho istého partnera účtuje servis
            acct, pp_pct, dppo_note, c = "042", 0, None, 0.6
            why = "obstaranie vozidla (042) - založ kartu majetku a vozidlo"
        if auto and float(ln.get("base") or 0) < 0 and acct[:1] in ("0", "5"):          # dobropis k autu znižuje účet, na ktorom je jeho cena
            was = cars.original(company_id, doc)
            if was and was["account"]:
                acct, pp_pct, dppo_note, why = was["account"], 0, None, f"účet z pôvodnej faktúry ({was['account']})"
        goods = acct[:1] in ("0", "1") or acct[:3] in ("501", "604", "601")
        code = _vat_code(company, partner, kind, rate, cat, goods, country)
        abroad = kind == "FP" and country != "SK" and rate and cat not in ("K", "AE")      # daň iného štátu: história ani blok kód nemenia
        if hist and hist[0]["vat_code"] and not cat and not abroad:
            code = hist[0]["vat_code"] if hist[0]["vat_code"].rstrip("B").endswith(f"{rate:g}") or not rate else code
        if meta.get("simplified") and kind == "FP" and not abroad and code and re.fullmatch(r"N[1-9]\d*", code) and db.one("SELECT 1 AS x FROM vat_codes WHERE code=?", (code + "B",)):
            code += "B"          # blok (zjednodušená faktúra): kontrolný výkaz oddiel B.3
        base = float(ln.get("base") or 0)
        lines.append({"account": acct, "base": base, "vat_code": code, "rate": rate, "vat": ln.get("vat"), "center_id": center,
                      "text": ((rule or {}).get("text") or text)[:200], "pp": round(base * pp_pct / 100, 2), "dppo_note": dppo_note, **({"_taxed": bool(ln.get("vat") or rate)} if auto else {})})
        if rule and rule["vat_code"] and company.get("vat_payer") and not abroad and not cat:      # kód DPH z pravidla: len tuzemský doklad platiteľa
            if rule["vat_code"] == "N0" and rate:
                _to_gross(lines[-1])                # bez odpočtu: daň z dokladu ide do nákladu (a do nedaňovej sumy v tom istom pomere)
            else:
                lines[-1]["vat_code"] = rule["vat_code"]
        notes.append(f"{reader.cut(text, 90)}: {why}")
        conf.append(c)
    no_payer = kind == "FP" and not company.get("vat_payer")
    if no_payer:
        lines = _gross(lines, doc.get("total"))
    checks = _safe_codes(lines, kind, country, bool(company.get("vat_payer")))
    plain = [dict(ln) for ln in lines]              # návrh pravidiel pred značkami vozidiel: podklad na opravu návrhu modelu
    more, warned = cars.mark(company, doc, lines, autos)
    notes += more
    checks += warned
    if partner is None:
        checks.append("partner nie je v evidencii")
    if meta.get("customer", {}).get("ic_dph") and company.get("ic_dph") and kind == "FP" \
            and meta["customer"]["ic_dph"].replace(" ", "") != company["ic_dph"].replace(" ", ""):
        checks.append(f"faktúra je vystavená na iné IČ DPH ({meta['customer']['ic_dph']})")
    inv_iban = re.sub(r"\s", "", meta.get("iban") or "").upper()
    if kind == "FP" and partner and inv_iban:       # zmenený účet na faktúre je typický znak podvodnej faktúry
        from . import ledger
        known = ledger.partner_ibans(company_id).get(partner["id"], [])
        if known and inv_iban not in known:
            checks.append(f"IBAN na faktúre ({inv_iban}) nie je medzi účtami partnera v adresári - over ho pred úhradou")
        if company.get("vat_payer"):                # platiteľ ručí za daň pri platbe na účet, ktorý dodávateľ neoznámil Finančnej správe
            from . import fsiban
            if fsiban.check(partner.get("ic_dph"), inv_iban) == fsiban.NOT_LISTED:
                checks.append(fsiban.warning(inv_iban))
    dup = db.one("SELECT number FROM documents WHERE company_id=? AND kind=? AND ext_number=? AND partner_id IS ? AND id<>?",
                 (company_id, kind, doc.get("ext_number"), doc.get("partner_id"), doc.get("id") or 0))     # aj návrh, nielen zaúčtovaný
    if dup and doc.get("ext_number"):
        checks.append(f"možná duplicita s dokladom {dup['number']}")
    confidence = round(min(conf) if conf else 0.2, 2)
    if checks:
        confidence = round(confidence * 0.6, 2)
    note = "; ".join(notes) + ((" | POZOR: " + "; ".join(checks)) if checks else "")
    result = {"lines": lines, "confidence": confidence, "note": note, "engine": "pravidlá+história"}
    if (engine.allowed(company) if use_model is None else use_model) and (ask or confidence < 0.8):
        try:
            res = _llm(company, partner, doc, meta, hist, result, log)
            if no_payer:
                res["lines"] = _gross(res["lines"], doc.get("total") or sum(ln["base"] for ln in lines))
                if len(set(map(bool, autos))) == 1 and autos[0] and autos[0]["vehicle"]:        # neplatiteľ: vozidlo z evidencie určí len daňovú časť nákladu
                    told, _ = cars.mark(company, doc, res["lines"], [autos[0]] * len(res["lines"]))
                    res["note"] = "\n".join(x for x in (res.get("note"), *told) if x)
            else:
                _carry_vat(res["lines"], src)
                more = _safe_codes(res["lines"], kind, country, True)
                res["lines"], where, fixed = cars.repair(res["lines"], src, autos, plain)
                told, warned = cars.mark(company, doc, res["lines"], where)
                more += fixed + warned
                res["note"] = "\n".join(x for x in (res.get("note"), *told) if x)
                if more:
                    res["note"] = (res.get("note") or "") + " | POZOR: " + "; ".join(more)
            result = res
        except Exception as ex:  # model je voliteľný; výpadok nesmie zastaviť príjem dokladov
            result["note"] += f" | model nedostupný: {ex}"
    return result


def _llm(company, partner, doc, meta, hist, fallback, log=None) -> dict:
    """Voliteľné volanie jazykového modelu cez engine.ask (stroj a model určuje nastavenie kancelárie). Model dostane len údaje
    dokladu, osnovu, kódy DPH a históriu partnera, nie prístup do systému; odpoveď s neznámym účtom sa zahodí."""
    accounts = db.q("SELECT number, name FROM accounts WHERE company_id=? AND length(number)=3", (company["id"],))
    codes = db.q("SELECT code, name FROM vat_codes")
    system = ("Si slovenský účtovník. Navrhni predkontáciu dokladu v podvojnom účtovníctve. Odpovedz iba JSON: "
              '{"lines":[{"account":"518","base":0,"vat_code":"N23","rate":23,"text":"","pp":0,"dppo_note":null}],'
              '"confidence":0.0,"note":"zdôvodnenie"}. Účet a kód DPH vyber len zo zoznamov. Ak si nie si istý, daj nízku confidence. '
              + cars.MODEL_RULE +
              'Zdôvodnenie píš v celých vetách po slovensky: pri každom riadku prečo práve tento účet a kód DPH (z čoho na doklade to vyplýva), '
              'a na konci, čo má účtovník overiť. Každý riadok dokladu začni na novom riadku, spolu najviac 1500 znakov.')
    slim = {k: meta.get(k) for k in ("lines", "supplier", "customer", "total_net", "simplified", "payment", "note") if meta.get(k)}
    head = {k: doc.get(k) for k in ("kind", "ext_number", "date_issue", "date_tax", "total", "currency", "text")}
    book = rules.for_model(rules.for_company(company["id"]), doc["kind"])
    book_txt = (f"Pravidlá firmy a kancelárie v poradí platnosti: najprv pravidlá so vzorom textu (pattern), po nich pravidlá len podľa partnera "
                f"(partner = IČO alebo IČ DPH, partner_name = slová z názvu). Prvé pravidlo, ktorého vzor alebo partner a suma sedia na riadok, má prednosť "
                f"pred vlastným úsudkom, história partnera má prednosť pred pravidlom; hviezdička vo vzore je ľubovoľný koniec slova: {json.dumps(book, ensure_ascii=False)}\n") if book else ""
    prompt = (f"Firma: {company['name']}, platiteľ DPH: {bool(company['vat_payer'])}\n"
              f"Doklad: {json.dumps(head, ensure_ascii=False)}\nÚdaje dokladu: {json.dumps(slim, ensure_ascii=False)[:6000]}\n"
              f"Partner: {json.dumps({k: (partner or {}).get(k) for k in ('name', 'ico', 'ic_dph', 'country')}, ensure_ascii=False)}\n"
              f"História partnera: {json.dumps(hist, ensure_ascii=False)}\n"
              f"{book_txt}"
              f"Návrh pravidiel: {json.dumps(fallback, ensure_ascii=False)}\n"
              f"Účty: {json.dumps(accounts, ensure_ascii=False)}\nKódy DPH: {json.dumps(codes, ensure_ascii=False)}")
    out = engine.ask("propose", system, [{"type": "text", "text": prompt}], key_=engine.digest(json.dumps([head, slim], ensure_ascii=False, sort_keys=True)),
                     company_id=company["id"], doc_id=doc.get("id"), max_tokens=8000, log=log)
    valid, vat = {a["number"] for a in accounts}, {c["code"] for c in codes}
    lines = out.get("lines") if isinstance(out, dict) else None
    if not lines or any(str(l.get("account") or "")[:3] not in valid for l in lines):
        raise engine.EngineError("model vrátil neplatný účet")
    if any(l.get("vat_code") and l["vat_code"] not in vat for l in lines):
        raise engine.EngineError("model vrátil neznámy kód DPH")
    try:
        conf = max(0.0, min(1.0, float(out.get("confidence") or 0)))
    except (TypeError, ValueError):
        conf = 0.0
    return {"lines": lines, "confidence": round(conf, 2), "note": reader.cut(out.get("note"), 6000), "engine": engine.config()["model"] or engine.config()["engine"]}
