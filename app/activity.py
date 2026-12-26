"""Prácnosť firiem: koľko práce dá ktorá firma, ako podklad k cenám služieb (podmienky používania - odsek Čas práce na firme).

Dve veci vedľa seba, po firmách a mesiacoch:
- objem práce z údajov, ktoré program už má: doklady zaúčtované v mesiaci podľa druhu, riadky denníka a uzavreté obdobia DPH. Nič nové sa
  o nikom nezbiera a funguje to aj dozadu.
- čas práce na firme: minúty podľa používateľa, firmy a mesiaca. Počíta ich server z požiadaviek, ktoré pri práci aj tak dostáva (main.actor vidí
  každú, aj otvorenie a listovanie): čas medzi dvoma požiadavkami toho istého človeka sa pripočíta firme, pri ktorej bola tá prvá, a medzera dlhšia
  než GAP blok ukončí (obed, odchod od počítača). Prehliadač o klávesoch, klikaní, posúvaní ani viditeľnej karte neoznamuje nič.

Čo papiere sľubujú a program preto dodržiava:
- ukladajú sa len minúty za používateľa, firmu a mesiac. Deň ani hodina sa neukladá nikde - ani v histórii zmien, ani v pomocnej tabuľke;
  kedy prišla posledná požiadavka, drží program len v pamäti a po reštarte to nevie;
- len ľudia kancelárie (účtovník, účtovník - len návrhy, správca), klienti nikdy; v režime jedného používateľa a cez kľúč API sa nemeria nič;
- zapína sa po kanceláriách (pole Účtovná kancelária pri firme), predvolene je vypnuté a firmy bez kancelárie sa nemerajú;
- prepínač účinkuje, len kým sú nahraté a vyžadované podmienky používania, v ktorých je odsek Čas práce na firme;
- vidí to len správca; údaje jedného používateľa sa dajú vyviezť; mažú sa po KEEP_MONTHS mesiacoch a spolu s firmou (backup.delete_company).
Časy dokladov a riadkov sú v databáze v UTC (CURRENT_TIMESTAMP), ich mesiac sa preto na prelome mesiaca môže líšiť o hodinu či dve."""
from __future__ import annotations

import datetime as dt
import json
import threading
import time
import unicodedata

from . import db, terms

CONFIG = db.DATA_DIR / "aktivita.json"
GAP = 600               # s: dlhšia medzera medzi požiadavkami ukončí blok práce
START = 60              # s: prvá požiadavka bloku sa počíta ako minúta práce
FLUSH = 60              # s: ako často sa minúty z pamäte zapisujú do databázy
KEEP_MONTHS = 36
ROLES = ("admin", "accountant", "junior")
PARAGRAPH = "Čas práce na firme"
GROUPS = (("prijate", "Prijaté", ("FP", "ZP")), ("vystavene", "Vystavené", ("FV", "ZV")), ("banka", "Banka", ("BV",)), ("pokladna", "Pokladňa", ("PD",)))
FORMER = "bývalí používatelia"
NO_TERMS = "Meranie času sa dá zapnúť, až keď sú nahraté a vyžadované podmienky používania (Nastavenia - Kancelária)"
NO_PARAGRAPH = "V nahratých podmienkach používania nie je odsek Čas práce na firme - nahraj verziu podmienok s týmto odsekom"

_lock = threading.Lock()
_last: dict[int, tuple[float, int | None]] = {}          # používateľ -> (kedy prišla posledná požiadavka, pri ktorej meranej firme); len v pamäti
_pend: dict[tuple[str, int, int], float] = {}            # (mesiac, používateľ, firma) -> sekundy, ktoré ešte nie sú v databáze
_flushed = [0.0]
_cfg: dict = {"key": None, "val": None}
_par: dict = {"key": None, "val": False}
_now = time.monotonic


def _fold(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c) and not c.isspace()).lower()


def config() -> dict:
    """{kancelária: {on, since, by}} - čítané pri každej požiadavke, preto s pamäťou podľa času zmeny súboru."""
    try:
        key = CONFIG.stat().st_mtime_ns
    except OSError:
        key = None
    if _cfg["key"] != key or _cfg["val"] is None:
        val = {}
        if key is not None:
            try:
                raw = json.loads(CONFIG.read_text(encoding="utf8")).get("offices") or {}
                val = {str(k): {"on": bool(v.get("on")), "since": v.get("since"), "by": v.get("by")} for k, v in raw.items() if isinstance(v, dict)}
            except (OSError, ValueError, AttributeError):
                pass
        _cfg.update(key=key, val=val)
    return {k: dict(v) for k, v in _cfg["val"].items()}


def terms_state() -> dict:
    """Smie sa merať? Len keď sa podmienky používania vyžadujú (verzia a súbor) a v ich texte je odsek Čas práce na firme."""
    if not terms.active():
        return {"ok": False, "reason": NO_TERMS, "version": None}
    try:
        key = terms.FILE.stat().st_mtime_ns
    except OSError:
        return {"ok": False, "reason": NO_TERMS, "version": None}
    if _par["key"] != key:
        found = False
        try:
            from pypdf import PdfReader
            found = _fold(PARAGRAPH) in _fold(" ".join(p.extract_text() or "" for p in PdfReader(str(terms.FILE)).pages))
        except Exception:
            found = False
        _par.update(key=key, val=found)
    return {"ok": _par["val"], "reason": None if _par["val"] else NO_PARAGRAPH, "version": terms.config()["version"]}


def save(office: str, on: bool, by: str) -> dict:
    office = " ".join(str(office or "").split())
    if not office or not db.one("SELECT 1 AS x FROM companies WHERE office=?", (office,)):
        raise ValueError("Takú účtovnú kanceláriu nemá žiadna firma")
    t = terms_state()
    if on and not t["ok"]:
        raise ValueError(t["reason"])
    c = config()
    was = c.get(office, {"on": False, "since": None, "by": None})
    if bool(on) != was["on"]:
        c[office] = {"on": bool(on), "since": dt.date.today().isoformat() if on else was["since"], "by": by}
        CONFIG.write_text(json.dumps({"offices": c}, ensure_ascii=False, indent=1), encoding="utf8")
        _cfg["val"] = None
    return config().get(office, was)


def rename(old: list[str], new: str) -> None:
    """Kancelária dostala nový názov (offices.rename): prepínač ide s ňou. Pri zlúčení dvoch tvarov platí stav presného starého názvu, inak prvého."""
    c = config()
    keys = [k for k in old if k in c]
    if not keys or keys == [new]:
        return
    state = c[keys[0]]
    for k in keys:
        c.pop(k)
    c[new] = state
    CONFIG.write_text(json.dumps({"offices": c}, ensure_ascii=False, indent=1), encoding="utf8")
    _cfg["val"] = None


def _measured(company_id: int) -> bool:
    on = {k for k, v in config().items() if v["on"]}
    if not on or not terms_state()["ok"]:
        return False
    c = db.one("SELECT office FROM companies WHERE id=?", (company_id,))
    return bool(c and c["office"] in on)


def seen(user_id: int, company_id: int, role: str | None) -> None:
    """Požiadavka prihláseného človeka pri firme (volá main.actor). Do databázy nepíše, len počíta v pamäti."""
    if role not in ROLES:
        return
    cid = company_id if _measured(company_id) else None
    if cid is None and user_id not in _last:
        return
    now, month = _now(), dt.date.today().isoformat()[:7]
    with _lock:
        last = _last.get(user_id)
        if last and now - last[0] <= GAP:
            if last[1]:
                _pend[(month, user_id, last[1])] = _pend.get((month, user_id, last[1]), 0.0) + (now - last[0])
        elif cid:
            _pend[(month, user_id, cid)] = _pend.get((month, user_id, cid), 0.0) + START
        if cid is None and not (last and now - last[0] <= GAP):
            _last.pop(user_id, None)
        else:
            _last[user_id] = (now, cid)
    if now - _flushed[0] >= FLUSH and db._reader.get() is not None:        # zapisujúca požiadavka má vlastnú transakciu, ktorá sa môže vrátiť: minúty počkajú na najbližšie čítanie
        flush(wait=1)


def flush(wait: float | None = None) -> None:
    """Celé minúty z pamäte zapíše do databázy; zvyšné sekundy ostávajú v pamäti. Keď sa zámku zápisov nedočká, skúsi to nabudúce."""
    _flushed[0] = _now()
    with _lock:
        rows = [(k, int(v // 60)) for k, v in _pend.items() if v >= 60]
    if not rows:
        return
    try:
        with db.writing(wait=wait):
            for (month, uid, cid), m in rows:
                db.run("""INSERT INTO activity (month, user_id, company_id, minutes) VALUES (?, ?, ?, ?)
                          ON CONFLICT(month, user_id, company_id) DO UPDATE SET minutes = minutes + excluded.minutes""", (month, uid, cid, m))
    except TimeoutError:
        return
    db.fresh()
    with _lock:
        for k, m in rows:
            _pend[k] = _pend.get(k, 0.0) - m * 60
            if _pend[k] < 1:
                _pend.pop(k, None)


def _cutoff() -> str:
    t = dt.date.today()
    n = t.year * 12 + t.month - 1 - KEEP_MONTHS
    return f"{n // 12}-{n % 12 + 1:02d}"


def purge() -> None:
    """Minúty staršie než KEEP_MONTHS mesiacov sa mažú (volá sa pri prihlásení, v zapisujúcej požiadavke)."""
    db.run("DELETE FROM activity WHERE month < ?", (_cutoff(),))


def forget_user(user_id: int) -> None:
    """Zmazaný používateľ: jeho minúty ostávajú pri firmách, ale už bez mena (používateľ 0 = bývalí používatelia). Číslo zmazaného používateľa
    môže dostať nový, preto pri ňom nesmie nič ostať - ani v pamäti."""
    with _lock:
        _last.pop(user_id, None)
        for k in [k for k in _pend if k[1] == user_id]:
            _pend.pop(k)
    db.run("""INSERT INTO activity (month, user_id, company_id, minutes) SELECT month, 0, company_id, minutes FROM activity WHERE user_id=?
              ON CONFLICT(month, user_id, company_id) DO UPDATE SET minutes = minutes + excluded.minutes""", (user_id,))
    db.run("DELETE FROM activity WHERE user_id=?", (user_id,))


def months() -> list[str]:
    """Mesiace na výber: posledných 13 a všetky, v ktorých je niečo namerané."""
    today = dt.date.today()
    out = {f"{today.year + (today.month - 1 - k) // 12}-{(today.month - 1 - k) % 12 + 1:02d}" for k in range(13)}
    out |= {r["m"] for r in db.q("SELECT DISTINCT month AS m FROM activity WHERE month >= ?", (_cutoff(),))}
    return sorted(out, reverse=True)


def offices() -> list[dict]:
    c, t = config(), terms_state()
    return [{"office": r["office"], "companies": r["n"], "on": bool(c.get(r["office"], {}).get("on")), "since": c.get(r["office"], {}).get("since"),
             "by": c.get(r["office"], {}).get("by"), "counting": bool(c.get(r["office"], {}).get("on")) and t["ok"]}
            for r in db.q("SELECT office, count(*) AS n FROM companies WHERE office IS NOT NULL AND office<>'' GROUP BY office ORDER BY office")]


def report(month: str) -> dict:
    """Prácnosť firiem za mesiac RRRR-MM: minúty podľa používateľa, doklady zaúčtované v mesiaci podľa druhu, riadky denníka, uzavreté obdobia DPH
    a minúty na doklad. Firma je v prehľade, keď má v mesiaci čas alebo prácu."""
    dt.date.fromisoformat(month + "-01")
    names = {c["id"]: c for c in db.q("SELECT id, name, ico, office FROM companies")}
    rows: dict[int, dict] = {}

    def row(cid: int) -> dict:
        c = names.get(cid) or {}
        return rows.setdefault(cid, {"company_id": cid, "name": c.get("name") or str(cid), "ico": c.get("ico"), "office": c.get("office") or "", "minutes": 0, "by_user": {},
                                     "docs": {g[0]: 0 for g in GROUPS} | {"ine": 0}, "docs_total": 0, "entries": 0, "vat": 0})
    users = {}
    for r in db.q("""SELECT a.user_id, a.company_id, a.minutes AS m, u.name FROM activity a LEFT JOIN users u ON u.id=a.user_id
                     WHERE a.month=? AND a.month >= ?""", (month, _cutoff())):
        users[r["user_id"]] = r["name"] or FORMER
        x = row(r["company_id"])
        x["minutes"] += r["m"]
        x["by_user"][str(r["user_id"])] = r["m"]
    kind_of = {k: g[0] for g in GROUPS for k in g[2]}
    for r in db.q("SELECT company_id, kind, count(*) AS n FROM documents WHERE status='posted' AND substr(posted_at, 1, 7)=? GROUP BY company_id, kind", (month,)):
        x = row(r["company_id"])
        x["docs"][kind_of.get(r["kind"], "ine")] += r["n"]
        x["docs_total"] += r["n"]
    for r in db.q("SELECT company_id, count(*) AS n FROM entries WHERE status='posted' AND substr(created_at, 1, 7)=? GROUP BY company_id", (month,)):
        row(r["company_id"])["entries"] = r["n"]
    for r in db.q("SELECT company_id, count(*) AS n FROM vat_filings WHERE substr(closed_at, 1, 7)=? GROUP BY company_id", (month,)):
        row(r["company_id"])["vat"] = r["n"]
    out = sorted(rows.values(), key=lambda x: (-x["minutes"], -x["docs_total"], x["name"]))
    for x in out:
        x["min_per_doc"] = round(x["minutes"] / x["docs_total"], 1) if x["minutes"] and x["docs_total"] else None
    total = {"minutes": sum(x["minutes"] for x in out), "docs_total": sum(x["docs_total"] for x in out), "entries": sum(x["entries"] for x in out), "vat": sum(x["vat"] for x in out),
             "by_user": {str(u): sum(x["by_user"].get(str(u), 0) for x in out) for u in users}}
    people = [{"id": r["id"], "name": r["name"]} for r in db.q("SELECT id, name FROM users WHERE id IN (SELECT DISTINCT user_id FROM activity) ORDER BY name")]
    return {"month": month, "months": months(), "terms": terms_state(), "offices": offices(), "keep_months": KEEP_MONTHS, "people": people,
            "users": [{"id": u, "name": n} for u, n in sorted(users.items(), key=lambda kv: (not kv[0], kv[1]))],
            "groups": [{"key": g[0], "label": g[1]} for g in GROUPS] + [{"key": "ine", "label": "Iné"}], "rows": out, "total": total}


def _hm(m: int) -> str:
    return f"{m // 60}:{m % 60:02d}"


def csv_text(month: str) -> str:
    r = report(month)
    head = ["firma", "ico", "kancelaria", "cas_spolu"] + [u["name"] for u in r["users"]] + [g["label"].lower() for g in r["groups"]] + ["doklady_spolu", "riadky_dennika", "obdobia_dph", "minut_na_doklad"]
    lines = [";".join(head)]
    for x in r["rows"]:
        lines.append(";".join(str(v if v is not None else "") for v in [x["name"].replace(";", ","), x["ico"] or "", x["office"].replace(";", ","), _hm(x["minutes"])]
                              + [_hm(x["by_user"].get(str(u["id"]), 0)) for u in r["users"]] + [x["docs"][g["key"]] for g in r["groups"]]
                              + [x["docs_total"], x["entries"], x["vat"], str(x["min_per_doc"] or "").replace(".", ",")]))
    return "\ufeff" + "\n".join(lines) + "\n"


def user_csv(user_id: int) -> tuple[str, str] | None:
    """Všetko, čo program o čase jedného používateľa má (na jeho žiadosť): mesiac, firma, minúty. Vráti (meno, CSV) alebo None, keď používateľ neexistuje."""
    u = db.one("SELECT id, name FROM users WHERE id=?", (user_id,))
    if not u:
        return None
    lines = ["pouzivatel;mesiac;firma;ico;kancelaria;minuty"]
    for r in db.q("""SELECT a.month, a.minutes, c.name, c.ico, c.office FROM activity a LEFT JOIN companies c ON c.id=a.company_id
                     WHERE a.user_id=? AND a.month >= ? ORDER BY a.month, c.name""", (user_id, _cutoff())):
        lines.append(";".join(str(v or "").replace(";", ",") for v in (u["name"], r["month"], r["name"], r["ico"], r["office"], r["minutes"])))
    return u["name"], "\ufeff" + "\n".join(lines) + "\n"
