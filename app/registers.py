"""Verejné registre: overenie IČ DPH vo VIES (Európska komisia), údaje o subjekte z RPO (Štatistický úrad SR)
a DIČ z Registra účtovných závierok (registeruz.sk, otvorené API, údaje pod licenciou CC0).

Načítanie partnera podľa IČO (by_ico): názov a sídlo z RPO, DIČ z Registra účtovných závierok a IČ DPH ako SK + DIČ,
ak ho VIES potvrdí. RPO DIČ neobsahuje; Register účtovných závierok pozná len účtovné jednotky, ktoré doň ukladajú
závierky (obchodné spoločnosti, družstvá, neziskové organizácie) - živnostník v ňom spravidla nie je.

Všetky zdroje sú verejné a bez kľúča. Volania majú krátky timeout a chybu vracajú ako text -
výpadok registra nesmie zablokovať prácu s partnerom.
"""
from __future__ import annotations

import http.client
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

VIES_URL = "https://ec.europa.eu/taxation_customs/vies/rest-api/ms/{cc}/vat/{num}"
RPO_URL = "https://api.statistics.sk/rpo/v1/search?identifier={ico}"
RUZ_URL = "https://www.registeruz.sk/cruz-public/api"
FAULTS = (OSError, http.client.HTTPException, ValueError)      # OSError zahŕňa URLError aj vypršaný čas; neúplná odpoveď je HTTPException, iný tvar než JSON ValueError


def _get(url: str, timeout: int = 10) -> dict:
    # jedno volanie najviac 10 s (RPO 15 s); celé hľadanie podľa IČO tak skončí do 25 s, skôr než prehliadač po 30 s prestane čakať
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "opendennik"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode("utf-8"))
    if not isinstance(d, dict):
        raise ValueError("odpoveď v neznámom tvare")
    return d


def vies(vat: str) -> dict:
    """{'valid': True/False/None, 'name', 'address', 'checked', 'error'} - None = nevie sa: služba členského štátu neodpovedá alebo odpoveď
    nehovorí jasne áno či nie. Neplatné je číslo, len keď to VIES výslovne povie (isValid false a INVALID alebo bez kódu chyby)."""
    v = re.sub(r"[^A-Za-z0-9]", "", vat or "").upper()
    if len(v) < 4 or not v[:2].isalpha():
        return {"valid": None, "error": "IČ DPH musí začínať kódom štátu (napr. SK2020123456)"}
    try:
        d = _get(VIES_URL.format(cc=urllib.parse.quote(v[:2]), num=urllib.parse.quote(v[2:])))
    except FAULTS as ex:
        return {"valid": None, "error": f"VIES nedostupný: {ex}"}
    err = d.get("userError")
    clean = lambda x: None if x in (None, "", "---") else " ".join(str(x).split())
    ok = d.get("isValid")
    valid = True if ok is True and err in ("VALID", None) else False if ok is False and err in ("INVALID", None) and not d.get("errorWrappers") else None
    if valid is None and err in ("VALID", "INVALID", None):
        w = d.get("errorWrappers")
        err = next((str(x["error"]) for x in w if isinstance(x, dict) and x.get("error")), None) if isinstance(w, list) else None
        err = err or "VIES odpovedal v neznámom tvare"
    lines = [" ".join(x.split()) for x in str(d.get("address") or "").replace("\r", "\n").split("\n")]
    return {"valid": valid, "name": clean(d.get("name")), "address": clean(d.get("address")), "address_lines": [x for x in lines if x and x != "---"],
            "checked": d.get("requestDate"), "error": None if valid is not None else err, "vat": v}


def address_parts(lines: list[str], country: str = "") -> dict:
    """Adresa z VIES (riadky, ako ich poslal členský štát) na ulicu, PSČ a obec. Tvar sa medzi štátmi líši: prvý riadok je ulica, posledný
    riadok s poštovým smerovacím číslom dá PSČ a obec; čo sa nedá rozdeliť, ostáva celé v obci, nič sa nezahadzuje."""
    lines = [x for x in (lines or []) if x]
    if not lines:
        return {}
    if len(lines) == 1:                      # jeden riadok: "Ulica 1, 1010 Wien" alebo len obec
        parts = [x.strip() for x in lines[0].split(",") if x.strip()]
        lines = parts if len(parts) > 1 else lines
    cc = re.escape((country or "")[:2])
    m = re.match(rf"^(?:{cc}[- ]?)?(\d[\d -]{{2,6}}\d|[A-Z]{{1,2}}\d[A-Z\d]? ?\d[A-Z]{{2}}|\d{{4}} ?[A-Z]{{2}})\s+(.+)$", lines[-1]) if len(lines) > 1 or re.match(r"^\d", lines[-1]) else None
    if len(lines) == 1 and not m:
        return {"city": lines[0]}
    out = {"street": lines[0]} if len(lines) > 1 else {}
    if m:
        out.update(zip=" ".join(m[1].split()), city=", ".join([*lines[1:-1], m[2]]) if len(lines) > 2 else m[2])
    else:
        out["city"] = ", ".join(lines[1:])
    return out


def vies_for_reading(vat: str) -> dict | None:
    """VIES pre nového zahraničného dodávateľa z prečítaného dokladu: krátke čakanie, žiadna chyba von. None = vypnuté (DENNIK_REGISTERS=off),
    registre nedávno neodpovedali alebo VIES nepovedal áno ani nie. Volá sa mimo zámku zápisov."""
    global _down_until
    import os
    if os.environ.get("DENNIK_REGISTERS", "").strip().lower() == "off" or time.time() < _down_until:
        return None
    r = vies(vat)
    if r.get("valid") is None:
        if str(r.get("error") or "").startswith("VIES nedostupný"):
            _down_until = time.time() + 600
        return None
    return r


def _current(items: list | None):
    """Z historizovaných záznamov RPO vyberie platný (bez validTo), inak posledný."""
    items = items or []
    cur = [i for i in items if not i.get("validTo")]
    return (cur or items or [None])[-1]


def _val(x):
    return x.get("value") if isinstance(x, dict) else x


def rpo(ico: str) -> dict:
    """Názov, právna forma a sídlo podľa IČO. DIČ a IČ DPH register neobsahuje."""
    ico = re.sub(r"\D", "", ico or "")
    if len(ico) not in (6, 8):
        return {"error": "IČO má mať 8 číslic"}
    try:
        d = _get(RPO_URL.format(ico=ico.zfill(8)), timeout=15)
    except FAULTS as ex:
        return {"error": f"Register právnických osôb nedostupný: {ex}"}
    res = d.get("results") or []
    if not res:
        return {"error": f"IČO {ico} sa v registri nenašlo"}
    r = res[0]
    a = _current(r.get("addresses")) or {}
    street = " ".join(str(x) for x in (a.get("street"),) if x)
    no = "/".join(str(x) for x in (a.get("regNumber"), a.get("buildingNumber")) if x not in (None, "", 0))
    pc = a.get("postalCodes") or []
    lf = _current(r.get("legalForms")) or {}
    return {"ico": ico.zfill(8), "name": _val(_current(r.get("fullNames")) or {}),
            "street": " ".join(x for x in (street, no) if x), "zip": str(pc[0]).replace(" ", "") if pc else None,
            "city": _val(a.get("municipality")), "country": "SK",
            "legal_form": _val(_val(lf)) if isinstance(_val(lf), dict) else _val(lf),
            "founded": (str(r.get("establishment") or "")[:10] or None), "terminated": r.get("termination"), "source": "RPO ŠÚ SR"}


def ruz(ico: str) -> dict:
    """DIČ (a názov so sídlom) účtovnej jednotky podľa IČO z Registra účtovných závierok. Pri viacerých záznamoch berie
    nezrušený a naposledy upravený."""
    ico = re.sub(r"\D", "", ico or "")
    if len(ico) not in (6, 8):
        return {"error": "IČO má mať 8 číslic"}
    try:
        ids = (_get(f"{RUZ_URL}/uctovne-jednotky?zmenene-od=2000-01-01&ico={ico.zfill(8)}") or {}).get("id") or []
        units = [_get(f"{RUZ_URL}/uctovna-jednotka?id={int(i)}") for i in ids[:5]]
    except FAULTS as ex:
        return {"error": f"Register účtovných závierok nedostupný: {ex}"}
    units = [u for u in units if isinstance(u, dict)]
    if not units:
        return {"error": f"IČO {ico} v Registri účtovných závierok nie je"}
    rank = lambda x: (not x.get("datumZrusenia"), bool(x.get("dic")), str(x.get("datumPoslednejUpravy") or ""))
    u = max(units, key=rank)
    dic = re.sub(r"\D", "", str(u.get("dic") or ""))
    return {"ico": ico.zfill(8), "dic": dic if len(dic) == 10 else None, "name": u.get("nazovUJ"), "street": u.get("ulica"),
            "zip": str(u.get("psc") or "").replace(" ", "") or None, "city": u.get("mesto"), "terminated": u.get("datumZrusenia"),
            "source": "Register účtovných závierok"}


_cache: dict[str, tuple[float, dict]] = {}
_calls: dict[str, list[float]] = {}
_busy = threading.BoundedSemaphore(4)
_guard = threading.Lock()
CACHE_S, LIMIT, LIMIT_S, WAIT_S = 900, 30, 600, 16


class TooMany(Exception):
    pass


def limited(who: str, fn, *args):
    """Jedno hľadanie za prihláseného používateľa: najviac LIMIT za 10 minút na osobu a štyri naraz v celom programe, aby pomalý register
    neobsadil program ostatným a registre neodmietli adresu kancelárie."""
    now = time.time()
    with _guard:
        mine = _calls[who] = [t for t in _calls.get(who, []) if now - t < LIMIT_S]
        if len(mine) >= LIMIT:
            raise TooMany(f"Priveľa hľadaní v registroch za sebou - skús to o {int(LIMIT_S - (now - mine[0])) // 60 + 1} min")
        if not _busy.acquire(blocking=False):
            raise TooMany("Registre sú práve vyťažené inými hľadaniami - skús to o chvíľu")
        mine.append(now)
    try:
        return fn(*args)
    finally:
        _busy.release()


def cached(ico: str) -> dict | None:
    """Odpoveď na to isté IČO z posledných 15 minút, ak odpovedali všetky registre."""
    r = _cache.get(re.sub(r"\D", "", ico or "").zfill(8))
    return dict(r[1]) if r and time.time() - r[0] < CACHE_S else None


_down_until = 0.0        # po hľadaní, pri ktorom neodpovedal žiadny register, sa čítanie dokladov 10 minút nepýta (počítač bez siete)


def for_reading(ico: str, wait_s: float = 6.0) -> dict | None:
    """Hľadanie pre partnera z prečítaného dokladu: krátke čakanie, žiadna chyba von. None = vypnuté (DENNIK_REGISTERS=off), registre neodpovedajú
    alebo IČO v nich nie je. Volá sa mimo zámku zápisov."""
    global _down_until
    import os
    ico = re.sub(r"\D", "", ico or "")
    if os.environ.get("DENNIK_REGISTERS", "").strip().lower() == "off" or len(ico) != 8 or time.time() < _down_until:
        return None
    r = cached(ico) or by_ico(ico, wait_s)
    if r.get("error"):
        if "nenašlo" not in r["error"]:
            _down_until = time.time() + 600
        return None
    return r


def by_ico(ico: str, wait_s: float | None = None) -> dict:
    """Partner podľa IČO jedným volaním: názov a sídlo (RPO, náhradne Register účtovných závierok), DIČ (Register účtovných
    závierok) a IČ DPH = SK + DIČ, ak ho VIES potvrdí. vat: valid = potvrdené, none = VIES také IČ DPH nepozná,
    unknown = VIES neodpovedal alebo chýba DIČ. notes = čo sa nepodarilo, vetami pre používateľa."""
    from concurrent.futures import ThreadPoolExecutor
    ico = re.sub(r"\D", "", ico or "")
    ex = ThreadPoolExecutor(max_workers=2)       # oba registre naraz, spolu najviac WAIT_S: kto neodpovie včas, berie sa ako nedostupný
    try:
        fa, fb = ex.submit(rpo, ico), ex.submit(ruz, ico)
        end = time.time() + (wait_s or WAIT_S)

        def take(f, name):
            try:
                return f.result(timeout=max(0.1, end - time.time()))
            except TimeoutError:
                return {"error": f"{name} neodpovedal včas"}
        a, b = take(fa, "Register právnických osôb"), take(fb, "Register účtovných závierok")
    finally:
        ex.shutdown(wait=False)
    if a.get("error") and b.get("error"):
        return {"error": a["error"]}
    out = {**b, "country": "SK"} if a.get("error") else dict(a)
    notes, sources = [], [x["source"] for x in (a, b) if not x.get("error")]
    if a.get("error"):
        notes.append(a["error"])
    out["dic"] = None if b.get("error") else b.get("dic")
    out["ic_dph"], out["vat"] = None, "unknown"
    if not out["dic"]:
        notes.append((b.get("error") or "Register účtovných závierok pri tomto IČO DIČ neuvádza") + " - DIČ a IČ DPH doplň ručne (živnostník v ňom spravidla nie je)")
    else:
        v = vies("SK" + out["dic"])
        if v.get("valid") is True:
            out["ic_dph"], out["vat"] = "SK" + out["dic"], "valid"
            out["vies_checked"], out["vies_name"] = v.get("checked"), v.get("name")
            sources.append("VIES")
        elif v.get("valid") is False:
            out["vat"] = "none"
            notes.append("VIES IČ DPH SK" + out["dic"] + " nepozná - subjekt podľa neho nie je registrovaný pre DPH")
        else:
            notes.append("VIES neodpovedal, IČ DPH sa nepodarilo overiť - skús neskôr tlačidlo Overiť IČ DPH vo VIES")
    out["sources"], out["notes"] = sources, notes
    if not a.get("error") and not b.get("error") and (out["vat"] != "unknown" or not out["dic"]):      # výpadok sa neodkladá, ďalší pokus sa opýta znova
        if len(_cache) > 500:
            _cache.clear()
        _cache[ico.zfill(8)] = (time.time(), dict(out))
    return out

