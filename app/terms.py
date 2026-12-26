"""Podmienky používania a ochrana údajov.

Text podmienok spravuje prevádzkovateľ mimo programu; správca ho do programu nahrá ako PDF s označením verzie. Program potom:
- na prihlasovacej karte ukáže odkaz na podmienky a riadok prevádzkovateľa,
- od každého prihláseného používateľa si raz vypýta potvrdenie (pri novej verzii znova) a zapíše kto, ktorú verziu a kedy,
- majiteľovi firmy (rola owner) ponúkne pri každej jeho firme nezaškrtnuté potvrdenie za firmu a zapíše, či ho dal.

Kým správca nenastaví verziu a nenahrá súbor, nič sa nepýta a program beží ako doteraz (aj režim jedného používateľa)."""
from __future__ import annotations

import datetime as dt
import json

from . import auth, db

CONFIG = db.DATA_DIR / "podmienky.json"
FILE = db.DATA_DIR / "podmienky.pdf"
MAX_MB = 5
FIRST = "Najprv potvrď podmienky používania - obnov stránku a potvrď ich"

_cache: dict = {"key": None, "val": None}


def config() -> dict:
    """Nastavenie: verzia (text, napr. 1), účinnosť (deň), riadok prevádzkovateľa. Číta sa pri každej požiadavke, preto s pamäťou podľa času zmeny súboru."""
    try:
        key = (CONFIG.stat().st_mtime_ns, FILE.exists() and FILE.stat().st_mtime_ns)
    except OSError:
        key = (None, FILE.exists())
    if _cache["key"] != key or _cache["val"] is None:
        c = {"version": "", "effective": None, "operator": "", "saved_at": None, "by": None, "file_name": None, "file_at": None}
        if CONFIG.exists():
            try:
                c.update({k: v for k, v in json.loads(CONFIG.read_text(encoding="utf8")).items() if k in c})
            except (ValueError, OSError):
                pass
        c["file"] = FILE.exists()
        _cache.update(key=key, val=c)
    return dict(_cache["val"])


def active() -> bool:
    """Podmienky sa vyžadujú, keď majú verziu aj súbor."""
    c = config()
    return bool(c["version"] and c["file"])


def public() -> dict | None:
    """Čo smie vidieť každý ešte pred prihlásením: verzia, účinnosť, riadok prevádzkovateľa a či je čo otvoriť. None = nie je čo ukázať."""
    c = config()
    if not (c["operator"] or active()):
        return None
    return {"version": c["version"] if active() else None, "effective": c["effective"] if active() else None, "operator": c["operator"] or None, "file": active()}


def _write(c: dict) -> None:
    CONFIG.write_text(json.dumps({k: v for k, v in c.items() if k != "file"}, ensure_ascii=False, indent=1), encoding="utf8")
    _cache["val"] = None


def save_config(data: dict, by: str) -> dict:
    c = config()
    version = " ".join(str(data.get("version", c["version"]) or "").split())[:20]
    effective = str(data.get("effective", c["effective"]) or "").strip() or None
    if effective:
        dt.date.fromisoformat(effective)
    operator = " ".join(str(data.get("operator", c["operator"]) or "").split())[:200]
    if version and not c["file"]:
        raise ValueError("Najprv nahraj súbor podmienok (PDF) - bez neho by nebolo čo potvrdzovať")
    c.update(version=version, effective=effective, operator=operator, saved_at=dt.datetime.now().isoformat(timespec="seconds"), by=by)
    _write(c)
    return admin()


def save_file(raw: bytes, name: str, by: str) -> dict:
    if not raw.startswith(b"%PDF"):
        raise ValueError("Podmienky nahraj ako súbor PDF")
    if len(raw) > MAX_MB * 2 ** 20:
        raise ValueError(f"Súbor podmienok môže mať najviac {MAX_MB} MB")
    FILE.write_bytes(raw)
    c = config()
    c.update(file_name=str(name or "podmienky.pdf")[:120], file_at=dt.datetime.now().isoformat(timespec="seconds"), by=by)
    _write(c)
    return admin()


def accepted(uid: int) -> bool:
    return bool(db.one("SELECT 1 AS x FROM terms_accepted WHERE user_id=? AND company_id=0 AND version=? AND yes=1", (uid, config()["version"])))


def state(user: dict) -> dict:
    """Čo má prihlásený používateľ ešte potvrdiť: needs = podmienky tejto verzie za seba, companies = firmy, pri ktorých je majiteľom
    a potvrdenie za firmu ešte nevidel."""
    c = config()
    asked = {r["company_id"] for r in db.q("SELECT company_id FROM terms_accepted WHERE user_id=? AND version=?", (user["id"], c["version"]))}
    own = [] if user["admin"] else [{"id": x["id"], "name": x["name"]} for x in auth.companies_of(user) if x["role"] == "owner" and x["id"] not in asked]
    return {"needs": 0 not in asked, "companies": own}


def accept(user: dict, version: str, companies: list) -> dict:
    """Potvrdenie používateľa za seba a zápis, pri ktorých jeho firmách dal aj potvrdenie za firmu (ostatné ponúknuté sa zapíšu ako nepotvrdené,
    aby sa otázka neopakovala pri každom prihlásení)."""
    c = config()
    if not active():
        raise ValueError("Podmienky používania nie sú v programe nastavené")
    if str(version or "") != c["version"]:
        raise ValueError("Podmienky sa medzitým zmenili - obnov stránku a prečítaj si aktuálnu verziu")
    st = state(user)
    yes = {int(x) for x in companies or []}
    if yes - {x["id"] for x in st["companies"]}:
        raise ValueError("Potvrdenie za firmu môže dať len jej majiteľ")
    row = lambda cid, y: db.run("INSERT OR REPLACE INTO terms_accepted(user_id, company_id, version, yes, name, login) VALUES (?,?,?,?,?,?)",
                                (user["id"], cid, c["version"], y, user["name"], user["login"]))
    if st["needs"]:
        row(0, 1)
    for x in st["companies"]:
        row(x["id"], 1 if x["id"] in yes else 0)
    return state(user)


def admin(company_id: int | None = None) -> dict:
    """Pre správcu: nastavenie, koľko aktívnych používateľov aktuálnu verziu potvrdilo, kto ešte nie, pri koľkých firmách je potvrdenie za firmu
    a stav pri zvolenej firme."""
    c = config()
    users = db.q("SELECT id, name, login FROM users WHERE active=1 ORDER BY name")
    done = {r["user_id"] for r in db.q("SELECT user_id FROM terms_accepted WHERE company_id=0 AND version=? AND yes=1", (c["version"],))} if c["version"] else set()
    firms = db.one("SELECT count(DISTINCT company_id) AS n FROM terms_accepted WHERE company_id>0 AND version=? AND yes=1 "
                   "AND company_id IN (SELECT id FROM companies)", (c["version"],))["n"] if c["version"] else 0
    here = db.q("SELECT name, login, yes, at, version FROM terms_accepted WHERE company_id=? ORDER BY at DESC, rowid DESC", (company_id,)) if company_id else []
    return {**c, "active": active(), "users": len(users), "accepted": sum(1 for u in users if u["id"] in done),
            "missing": [u["name"] for u in users if u["id"] not in done][:50] if active() else [], "companies_confirmed": firms, "company": here}
