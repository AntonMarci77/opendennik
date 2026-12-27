"""Návrhy do evidencií pri doklade: karta majetku, vozidlo, zmluva so splátkami. Program ani model nič nezakladá sám -
návrh vyplní polia a účtovník ho jedným stlačením založí, upraví alebo odmietne (rovnaká zásada ako pri predkontácii).

Návrh vzniká z dvoch zdrojov:
  1. čítanie dokladu modelom (reader.PROMPT, pole records): čo je na doklade napísané - stroj, vozidlo z faktúry alebo osvedčenia,
     splátky zo zmluvy; uložené je v meta.read.records,
  2. program podľa riadkov dokladu: účet triedy 01 až 04 = majetok, slová o vozidle a EČV = vozidlo, zmluva alebo lízing = zmluva.
Odpisová skupina a doba odpisovania z modelu sú len návrh na overenie. Čo na doklade nie je, ostane prázdne.
"""
from __future__ import annotations

import datetime as dt
import json
import re

from . import assets, cars, db, schedules, vehicles
from .rules import norm

OBJ = ("asset", "vehicle", "schedule")
PLATE = re.compile(r"\b([A-Z]{2})[\s-]?(\d{3})[\s-]?([A-Z]{2})\b")
FUEL = ("std", "el", "hyb", "gas", "h2")


def _num(v, lo=0.0, hi=1e9):
    """Číslo z odpovede modelu, aj s jednotkou za ním („120,00 EUR“, „36 splátok“, „23 %“)."""
    m = re.match(r"-?\d[\d.,]*", re.sub(r"(?<=\d)[\s\u00a0](?=\d{3}(?!\d))", "", str(v if v is not None else "")).strip())
    if not m:
        return None
    t = m.group(0).rstrip(".,")
    if "," in t and "." in t:
        t = t.replace("." if t.rfind(",") > t.rfind(".") else ",", "")
    try:
        x = float(t.replace(",", "."))
    except ValueError:
        return None
    return x if lo <= x <= hi else None


def _day(v):
    m = re.match(r"\s*(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})", str(v or ""))
    try:
        return dt.date(int(m[3]), int(m[2]), int(m[1])).isoformat() if m else dt.date.fromisoformat(str(v)[:10]).isoformat() if v else None
    except ValueError:
        return None


def _s(v, n=120):
    """Názov alebo dôvod: dlhý text sa skráti na konci slova (reader.cut)."""
    from . import reader
    return reader.cut(re.sub(r"\s+", " ", str(v)), n) or None if v not in (None, "", False) else None


def _raw(v, n=40):
    """Číslo alebo označenie (zmluva, VIN, EČV): bez zmeny, len s obmedzenou dĺžkou."""
    return re.sub(r"\s+", " ", str(v)).strip()[:n] or None if v not in (None, "", False) else None


# slová, podľa ktorých sa pozná kód, keď model namiesto neho napísal popis; rozhodne len vtedy, keď ukazujú na jediný kód
KIND_WORDS = {"loan": r"uver|pozick", "fin_lease": r"financn\w* (?:lizing|leasing|prenaj)", "op_lease": r"operativn|\bnajom|\bnajm|prenajom", "accrual": r"casov\w* rozlis"}
FUEL_WORDS = {"std": r"benzin|nafta|diesel|spalovac", "el": r"^(?!.*hybrid).*elektr", "hyb": r"hybrid", "gas": r"\bcng\b|\blng\b", "h2": r"vodik"}


def _code(v, allowed, words=None, find=None):
    """Kód zo zoznamu: presný, kód s popisom za ním („op_lease nájom a operatívny lízing“), inak podľa slov popisu. Odpoveď s viacerými kódmi
    („std|el|hyb“) sa nedá rozhodnúť a vráti None."""
    t = str(v or "").strip()
    if not t:
        return None
    low = {a.lower(): a for a in allowed}
    hits = [low[x] for x in dict.fromkeys(find(t) if find else re.findall(r"[a-z0-9_]+", t.lower())) if x.lower() in low]
    if len(hits) == 1 and (find or t.lower().startswith(hits[0].lower())):
        return hits[0]
    if len(hits) > 1:
        return hits[0] if not re.search(r"[|/]|,", t) and t.lower().startswith(hits[0].lower()) else None
    named = [c for c, rx in (words or {}).items() if re.search(rx, norm(t))]
    return named[0] if len(named) == 1 else None


def clean(records, off: list | None = None) -> list[dict]:
    """Pole records z odpovede modelu: známe druhy, čísla ako čísla, dátumy ako dátumy, nič navyše. Najviac 5 záznamov.
    off: zoznam, do ktorého sa zapíše, čo sa nedalo použiť a prečo - {'obj', 'field', 'value', 'lost'} (lost = zahodený je celý návrh)."""
    out, off = [], off if off is not None else []
    for r in records if isinstance(records, list) else []:
        if not isinstance(r, dict) or r.get("obj") not in OBJ:
            off.append({"obj": None, "field": "obj", "value": _s(r.get("obj") if isinstance(r, dict) else r, 60), "lost": True})
            continue
        raw = f = r.get("fields") if isinstance(r.get("fields"), dict) else {}
        obj, bad = r["obj"], []

        def coded(key, val):            # pole s kódom: keď ho model vyplnil a program mu nerozumie, ostane o tom stopa
            if val is None and raw.get(key) not in (None, "", False, 0):
                bad.append(key)
            return val
        if obj == "asset":
            g = _num(f.get("tax_group"), 0, 6)
            f = {"name": _s(f.get("name")), "cost": coded("cost", _num(f.get("cost"), 0.01)), "date_in": coded("date_in", _day(f.get("date_in"))),
                 "tax_group": coded("tax_group", int(g) if g is not None and g == int(g) else None),
                 "account": coded("account", _code(f.get("account"), [f"0{a}{b}" for a in "12" for b in range(10)], {"013": r"softver", "021": r"stavb", "022": r"hnuteln|vozidl|stroj"}, lambda t: re.findall(r"(?<!\d)0[12]\d(?!\d)", t)))}
            need = [k for k in ("name", "cost") if not f[k]]
        elif obj == "vehicle":
            f = {"plate": vehicles._plate(_raw(f.get("plate"), 12)) or None, "name": _s(f.get("name")), "dmv_cat": coded("category", cars.category(f.get("category"))),
                 "dmv_first_reg": coded("first_registration", _day(f.get("first_registration"))), "dmv_ccm": coded("ccm", _num(f.get("ccm"), 1, 30000)), "dmv_kw": coded("kw", _num(f.get("kw"), 1, 2000)),
                 "dmv_fuel": coded("fuel", _code(f.get("fuel"), FUEL, FUEL_WORDS)), "vin": _raw(f.get("vin"), 20)}
            need = [] if f["plate"] or f["name"] else ["plate"]
        else:
            n = _num(f.get("n"), 1, 600)
            f = {"kind": coded("kind", _code(f.get("kind"), schedules.KINDS, KIND_WORDS)), "name": _s(f.get("name")), "partner": _s(f.get("partner")), "contract_no": _raw(f.get("contract_no"), 40),
                 "vs": re.sub(r"\D", "", str(f.get("vs") or ""))[:10] or None, "start_date": coded("start_date", _day(f.get("start_date"))), "first_due": coded("first_due", _day(f.get("first_due"))),
                 "principal": coded("amount", _num(f.get("amount"), 0.01)), "annual_rate": _num(f.get("annual_rate"), 0, 100), "n": coded("n", int(n) if n else None),
                 "down_payment": _num(f.get("down_payment"), 0.01), "residual": _num(f.get("residual"), 0.01), "vat_rate": _num(f.get("vat_rate"), 0, 100),
                 "vehicle": vehicles._plate(_raw(f.get("plate"), 12)) or None}
            need = (["kind"] if not f["kind"] else []) + (["amount"] if not (f["principal"] or f["n"]) else [])
        off += [{"obj": obj, "field": k, "value": _s(raw.get(k), 80), "lost": k in need} for k in dict.fromkeys([*need, *bad])]
        if not need:
            out.append({"obj": obj, "fields": {k: v for k, v in f.items() if v is not None}, "why": _s(r.get("why"), 600)})
    return out[:5]


FIELD_NAMES = {"obj": "druh evidencie", "name": "názov", "cost": "cena", "date_in": "dátum zaradenia", "tax_group": "odpisová skupina", "account": "účet", "category": "kategória", "first_registration": "prvá evidencia",
               "ccm": "objem", "kw": "výkon", "fuel": "pohon", "plate": "EČV", "kind": "druh", "start_date": "začiatok", "first_due": "prvá splátka", "amount": "suma", "n": "počet splátok"}
OBJ_NAMES = {"asset": "Majetok", "vehicle": "Vozidlo", "schedule": "Zmluva", None: "Evidencia"}


def trace(meta: dict) -> list[str]:
    """Vety o tom, čo z návrhu modelu do evidencií program nepoužil: celý návrh, alebo jednotlivé pole, ktoré treba doplniť ručne."""
    out = []
    for x in (meta.get("read") or {}).get("records_off") or []:
        said = f"model uviedol „{x['value']}“" if x.get("value") else "model ho neuviedol"
        what = f"{OBJ_NAMES.get(x.get('obj'), 'Evidencia')}: {FIELD_NAMES.get(x.get('field'), x.get('field'))}"
        out.append(f"{what} - {said}, návrh do evidencie sa preto nedal pripraviť" if x.get("lost") else f"{what} - {said}, program tomu nerozumie, doplň údaj ručne")
    return out


def _known_plates(cid: int) -> set[str]:
    return {r["plate"] for r in db.q("SELECT plate FROM vehicles WHERE company_id=?", (cid,))}


def of(cid: int, d: dict) -> list[dict]:
    """Návrhy pri doklade (d = doklad s rozobratým meta, riadkami entries a pripojenými záznamami links). Druh evidencie, ku ktorej
    už doklad pripojený je, alebo ktorú účtovník odmietol, sa nenavrhuje. Vybavený doklad návrhy nemá."""
    meta = d.get("meta") or {}
    if d.get("status") == "settled" or d["kind"] not in ("FP", "ID", "PD", "ZP"):
        return []
    if (meta.get("read") or {}).get("foreign"):          # zmluva medzi inými stranami: do evidencie firmy sa nenavrhuje nič
        return []
    done = {l["obj"] for l in d.get("links") or []} | set(meta.get("suggest_off") or [])
    rd = meta.get("read") or {}
    said = "program" if str(rd.get("engine") or "").startswith("program") else "ai"
    out = [{**r, "source": said, "fields": dict(r["fields"])} for r in rd.get("records") or [] if r.get("obj") in OBJ and r["obj"] not in done]
    has = {r["obj"] for r in out}
    rows = d.get("entries") or []
    text = " ".join(str(x) for x in (d.get("text"), rd.get("summary"), *(e.get("text") for e in rows), *(ln.get("name") for ln in meta.get("lines") or [])) if x)
    low = text.lower()
    fixed = [e for e in rows if re.match(r"0[1-4]", e.get("md") or "") and e.get("vat_part") != "D"]
    if d["kind"] == "FP" and fixed:
        acct, cost = fixed[0]["md"][:3], round(sum(e["amount"] for e in rows if re.match(r"0[1-4]", e.get("md") or "")), 2)
        base = {"name": _s(d.get("text") or fixed[0].get("text")), "cost": cost, "date_in": d.get("date_tax") or d.get("date_issue"), "account": {"041": "013"}.get(acct, "022" if acct.startswith("04") else acct)}
        mine = next((r for r in out if r["obj"] == "asset"), None)
        if mine:            # čo je zaúčtované, má pri cene prednosť pred čítaním len vtedy, keď ide o jeden majetok
            mine["fields"] = {**base, **mine["fields"]}
            if sum(r["obj"] == "asset" for r in out) == 1:
                mine["fields"]["cost"] = cost
        elif "asset" not in done:
            out.append({"obj": "asset", "source": "program", "fields": base, "why": f"doklad účtuje dlhodobý majetok (účet {acct}); bez karty sa majetok neodpisuje"})
    for r in out:
        if r["obj"] == "asset":
            f = r["fields"]
            f.setdefault("date_in", d.get("date_tax") or d.get("date_issue"))
            f.setdefault("account", "022")
            if f.get("tax_group") is not None and not f.get("acc_months"):
                f["acc_months"] = 12 * int(assets.RULE_DEFAULT["roky"][str(f["tax_group"])])
    known = _known_plates(cid)
    plates = [p for p in dict.fromkeys("".join(m.groups()) for m in PLATE.finditer(text)) if p not in known]
    if "vehicle" not in has and "vehicle" not in done and d["kind"] in ("FP", "ID"):
        car = re.search(r"vozid|automobil|\bauto\b|motocyk|príves|náves", low)
        if car and (any(e["md"][:3] in ("022", "042") for e in fixed) or plates):
            out.append({"obj": "vehicle", "source": "program", "fields": {k: v for k, v in {"plate": plates[0] if plates else None, "name": _s(d.get("text"))}.items() if v},
                        "why": f"na doklade je vozidlo {plates[0]}, ktoré nie je v evidencii" if plates else "doklad účtuje obstaranie vozidla"})
    out = [r for r in out if not (r["obj"] == "vehicle" and r["fields"].get("plate") in known)]
    for r in out:
        if r["obj"] == "vehicle" and r["fields"].get("dmv_cat") and r["fields"]["dmv_cat"] not in cars.CATS:
            r["fields"].setdefault("vat_pct", 100)          # § 85n sa týka len M1, L1e a L3e: predvoľba 50 % by dodávke odpočet zobrala
    if "schedule" not in has and "schedule" not in done:
        lease = re.search(r"l[íi]zing|leasing|úver|uver|splátkov", low)
        if rd.get("type") == "contract" or d["kind"] == "FP" and lease and d.get("status") != "posted":
            kind = "loan" if re.search(r"úver|uver|pôžičk|pozick", low) else "op_lease" if re.search(r"nájom|najom|prenájom|operat", low) else "fin_lease" if lease else None
            sup = (rd.get("supplier") or {}).get("name") or d.get("partner")
            out.append({"obj": "schedule", "source": "program", "fields": {k: v for k, v in {"kind": kind, "name": _s(d.get("text")), "partner": sup, "start_date": d.get("date_issue")}.items() if v},
                        "why": "zmluva sa neúčtuje; ak z nej plynú splátky alebo nájom, patrí do evidencie zmlúv" if rd.get("type") == "contract"
                               else "doklad vyzerá ako splátka podľa zmluvy; ak zmluva v evidencii je, spáruj ho s ňou, aby sa nezaúčtoval dvakrát"})
    for r in out:                       # nájom auta: splátky sa delia podľa vozidla z evidencie (§ 85n ods. 2 zákona o DPH)
        if r["obj"] == "schedule" and r["fields"].get("kind") in ("op_lease", "fin_lease"):
            here = [p for p in dict.fromkeys([*cars.plates(text), *(q["fields"].get("plate") for q in rd.get("records") or [] if q.get("obj") == "vehicle")]) if p]
            auto = next((q["fields"] for q in rd.get("records") or [] if q.get("obj") == "vehicle"), None)
            subject = norm(f"{r['fields'].get('name') or ''} {d.get('text') or ''}")
            if len([p for p in here if p in known]) == 1:
                r["fields"].setdefault("vehicle", next(p for p in here if p in known))
            elif auto and (auto.get("dmv_cat") or "M1") in cars.CATS or not auto and cars.CAR.search(subject) and not cars.OTHER.search(subject):
                r["note"] = "Nájom osobného auta: najprv pridaj vozidlo do evidencie a potom ho vyber pri zmluve, inak majú splátky plný odpočet DPH (§ 85n ods. 2 zákona o DPH dáva 50 %)."
    order = {k: i for i, k in enumerate(OBJ)}
    return sorted(out, key=lambda r: order[r["obj"]])


def dismiss(cid: int, did: int, obj: str, on: bool = True) -> None:
    """Účtovník návrh odmietol (on) alebo ho chce znova vidieť (off)."""
    if obj not in OBJ:
        raise ValueError("Neznáma evidencia")
    d = db.one("SELECT meta FROM documents WHERE id=? AND company_id=?", (did, cid))
    if not d:
        raise ValueError("Doklad neexistuje")
    meta = json.loads(d["meta"]) if d["meta"] else {}
    off = set(meta.get("suggest_off") or [])
    (off.add if on else off.discard)(obj)
    meta["suggest_off"] = sorted(off)
    db.run("UPDATE documents SET meta=? WHERE id=?", (json.dumps(meta, ensure_ascii=False), did))
