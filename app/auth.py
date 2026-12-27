"""Používatelia, prihlásenie a roly. Rola patrí dvojici používateľ - firma; kancelársky správca (admin) vidí všetky firmy.

Kým v programe nie je žiadny používateľ, beží v režime jedného používateľa ako doteraz (miestny počítač = plné oprávnenie
s napísaným menom). Založením prvého používateľa (vždy správca) sa prihlasovanie zapne pre všetkých. Premenná prostredia
DENNIK_SINGLE_USER=1 vráti režim jedného používateľa (zabudnuté heslo správcu)."""
from __future__ import annotations

import contextvars
import datetime as dt
import hashlib
import hmac
import os
import re
import secrets

from . import db, mailer

ROLES = {"accountant": "účtovník", "junior": "účtovník - len návrhy", "owner": "klient - majiteľ", "staff": "klient - fakturácia a doklady",
         "readonly": "len na čítanie (banka, audítor)"}
# rola pri firme -> rola, akú pozná zvyšok programu: full smie účtovať, draft len navrhuje, client a read majú zoznam povolených ciest
INNER = {"admin": "full", "accountant": "full", "junior": "draft", "owner": "client", "staff": "client", "readonly": "read"}
SESSION_DAYS = 14
COOKIE = "dennik_session"
# Nové zariadenie: kto sa prihlási správnym heslom z prehliadača, ktorý program ešte nepozná, dostane na e-mail kód. Po jeho zadaní
# si program prehliadač zapamätá (cookie na rok, pri každom prihlásení sa predĺži) a kód už nepýta. Funguje len vtedy, keď program
# vie posielať e-maily a používateľ má adresu; DENNIK_DEVICE_CHECK=off to vypne (núdzový východ pri nefunkčnej pošte).
DEVICE_COOKIE, PENDING_COOKIE = "dennik_device", "dennik_pending"
DEVICE_DAYS, CODE_MINUTES, CODE_TRIES, RESET_MINUTES = 365, 10, 5, 60


def server() -> bool:
    """Režim servera (DENNIK_SERVER=1): program beží na verejnej adrese za reverznou proxy. Prihlasovanie je zapnuté vždy,
    aj keď ešte neexistuje žiadny používateľ - inak by bol server do založenia prvého správcu otvorený každému, kto pozná adresu.
    Prvého správcu zakladá príkaz na serveri (tools/admin.py), nie obrazovka."""
    return os.environ.get("DENNIK_SERVER") == "1"


def has_users() -> bool:
    return bool(db.one("SELECT 1 AS x FROM users LIMIT 1"))


def enabled() -> bool:
    if server():
        return True
    return os.environ.get("DENNIK_SINGLE_USER") != "1" and has_users()


# Výpočet scrypt trvá desiatky milisekúnd a nesmie bežať v zámku zápisov: main._password_ahead ho spraví pred zámkom a výsledok
# nechá tu. Platí len pre to isté heslo a ten istý uložený odtlačok; ak sa heslo medzitým zmenilo, počíta sa znova.
_ahead: contextvars.ContextVar[dict] = contextvars.ContextVar("ahead", default={})


def ahead(password: str, stored: str | None, new: str = "") -> dict:
    """Overenie hesla (neznáme meno: proti vzoru, rovnako dlho) a pri zmene hesla aj odtlačok nového - bez databázy, mimo zámku."""
    ref = stored or _dummy()
    ok = _check(password, ref)
    return {(password, ref): ok, **({new: _hash(new)} if ok and len(new) >= 10 and new != password else {})}


def _hash(password: str, salt: bytes | None = None) -> str:
    if salt is None and password in _ahead.get():
        return _ahead.get()[password]
    salt = salt or secrets.token_bytes(16)
    return "scrypt$" + salt.hex() + "$" + hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32).hex()


def _check(password: str, stored: str) -> bool:
    if (password, stored) in _ahead.get():
        return _ahead.get()[password, stored]
    try:
        _, salt, _h = stored.split("$")
        return hmac.compare_digest(_hash(password, bytes.fromhex(salt)), stored)
    except ValueError:
        return False


_DUMMY: str | None = None


def _dummy() -> str:
    """Vzor hesla pre neexistujúce meno: prihlásenie tak trvá rovnako dlho, či účet existuje alebo nie."""
    global _DUMMY
    if _DUMMY is None:
        _DUMMY = _hash(secrets.token_urlsafe(16))
    return _DUMMY


def _public(u: dict) -> dict:
    return {k: u.get(k) for k in ("id", "login", "name", "admin", "active", "email", "add_companies")}


def _h(x: str) -> str:
    return hashlib.sha256(x.encode()).hexdigest()


def _at(minutes: float = 0) -> str:
    return (dt.datetime.now() + dt.timedelta(minutes=minutes)).isoformat(timespec="seconds")


def _email(value, uid: int | None = None) -> str | None:
    """Adresa používateľa: prázdna alebo platná a jedinečná - podľa adresy sa hľadá účet pri zabudnutom hesle."""
    e = str(value or "").strip().lower()
    if not e:
        return None
    if not mailer.valid(e):
        raise ValueError(f"E-mailová adresa {e} nie je platná")
    if db.one("SELECT 1 AS x FROM users WHERE lower(email)=? AND id<>?", (e, uid or 0)):
        raise ValueError(f"Adresu {e} už má iný používateľ - každý používateľ má vlastnú")
    return e


def create_user(data: dict) -> dict:
    login, name, pwd = str(data.get("login") or "").strip().lower(), " ".join(str(data.get("name") or "").split()), str(data.get("password") or "")
    if not re.fullmatch(r"[a-z0-9._@-]{3,60}", login):
        raise ValueError("Prihlasovacie meno: 3 až 60 znakov, malé písmená, číslice a . _ @ -")
    if not name:
        raise ValueError("Chýba meno používateľa")
    if len(pwd) < 10:
        raise ValueError("Heslo musí mať aspoň 10 znakov")
    if db.one("SELECT 1 AS x FROM users WHERE login=?", (login,)):
        raise ValueError(f"Používateľ {login} už existuje")
    email = _email(data.get("email"))
    first = not db.one("SELECT 1 AS x FROM users LIMIT 1")
    uid = db.insert("users", {"login": login, "name": name, "pwd": _hash(pwd), "admin": 1 if first or data.get("admin") else 0, "email": email,
                            "add_companies": 1 if data.get("add_companies") else 0})
    return _public(db.one("SELECT * FROM users WHERE id=?", (uid,)))


def update_user(uid: int, data: dict) -> dict:
    u = db.one("SELECT * FROM users WHERE id=?", (uid,))
    if not u:
        raise ValueError("Používateľ neexistuje")
    row = {}
    if data.get("password"):
        if len(str(data["password"])) < 10:
            raise ValueError("Heslo musí mať aspoň 10 znakov")
        row["pwd"] = _hash(str(data["password"]))
        db.run("DELETE FROM sessions WHERE user_id=?", (uid,))          # zmena hesla odhlási všetky zariadenia
        forget_devices(uid)                                              # a nové prihlásenie si znova vypýta kód z e-mailu
    if "email" in data:
        row["email"] = _email(data["email"], uid)
    if data.get("forget_devices"):
        forget_devices(uid)
    if "name" in data and str(data["name"]).strip():
        row["name"] = " ".join(str(data["name"]).split())
    for k in ("admin", "active", "add_companies"):
        if k in data:
            row[k] = 1 if data[k] else 0
    if (row.get("admin") == 0 or row.get("active") == 0) and u["admin"] and not db.one("SELECT 1 AS x FROM users WHERE admin=1 AND active=1 AND id<>?", (uid,)):
        raise ValueError("Posledného správcu nemožno zrušiť ani vypnúť - bez správcu by sa prístupy nedali spravovať")
    db.update("users", uid, row)
    if row.get("active") == 0:
        db.run("DELETE FROM sessions WHERE user_id=?", (uid,))
        forget_devices(uid)
    return _public(db.one("SELECT * FROM users WHERE id=?", (uid,)))


def change_own_password(uid: int, old: str, new: str, keep_token: str | None, keep_device: str | None = None) -> None:
    """Používateľ si mení heslo sám: overí sa staré heslo, nové má aspoň 10 znakov. Ostatné zariadenia sa odhlásia, toto ostáva."""
    u = db.one("SELECT * FROM users WHERE id=? AND active=1", (uid,))
    if not u or not _check(str(old or ""), u["pwd"]):
        raise PermissionError("Doterajšie heslo nesedí")
    if len(str(new or "")) < 10:
        raise ValueError("Heslo musí mať aspoň 10 znakov")
    if str(new) == str(old):
        raise ValueError("Nové heslo musí byť iné ako doterajšie")
    db.run("UPDATE users SET pwd=? WHERE id=?", (_hash(str(new)), uid))
    keep = hashlib.sha256(keep_token.encode()).hexdigest() if keep_token else ""
    db.run("DELETE FROM sessions WHERE user_id=? AND token<>?", (uid, keep))
    forget_devices(uid, keep_device)


def delete_user(uid: int) -> None:
    u = db.one("SELECT * FROM users WHERE id=?", (uid,))
    if not u:
        raise ValueError("Používateľ neexistuje")
    others = db.one("SELECT COUNT(*) AS n FROM users WHERE id<>?", (uid,))["n"]
    if u["admin"] and others and not db.one("SELECT 1 AS x FROM users WHERE admin=1 AND active=1 AND id<>?", (uid,)):
        raise ValueError("Posledného správcu možno zmazať až ako posledného používateľa (program sa tým vráti do režimu jedného používateľa)")
    for t in ("sessions", "user_company", "user_year", "devices", "auth_tokens"):
        db.run(f"DELETE FROM {t} WHERE user_id=?", (uid,))
    from . import activity
    activity.forget_user(uid)
    db.run("DELETE FROM users WHERE id=?", (uid,))


def assign(uid: int, company_id: int, role: str | None, until: str | None = None) -> None:
    if not db.one("SELECT 1 AS x FROM users WHERE id=?", (uid,)) or not db.one("SELECT 1 AS x FROM companies WHERE id=?", (company_id,)):
        raise ValueError("Používateľ alebo firma neexistuje")
    db.run("DELETE FROM user_company WHERE user_id=? AND company_id=?", (uid, company_id))
    if role:
        if role not in ROLES:
            raise ValueError(f"Neznáma rola (možné: {', '.join(ROLES)})")
        if until:
            dt.date.fromisoformat(until)
        db.insert("user_company", {"user_id": uid, "company_id": company_id, "role": role, "until": until or None})


def users() -> list[dict]:
    rows = [_public(u) for u in db.q("SELECT * FROM users ORDER BY name")]
    for u in rows:
        u["devices"] = db.one("SELECT count(*) AS n FROM devices WHERE user_id=?", (u["id"],))["n"]
        u["companies"] = db.q("SELECT uc.company_id, uc.role, uc.until, c.name FROM user_company uc JOIN companies c ON c.id=uc.company_id WHERE uc.user_id=? ORDER BY c.name", (u["id"],))
    return rows


def password_ok(login_name: str, password: str) -> dict:
    """Aktívny používateľ so správnym heslom, inak PermissionError. Reláciu ešte nezakladá - z nového zariadenia nasleduje kód."""
    u = db.one("SELECT * FROM users WHERE login=? AND active=1", (str(login_name or "").strip().lower(),))
    # heslo sa počíta aj pri neznámom mene (proti vzoru), inak by sa z času odpovede dalo zistiť, ktoré mená existujú
    ok = _check(str(password or ""), u["pwd"] if u else _dummy())
    if not u or not ok:
        raise PermissionError("Nesprávne prihlasovacie meno alebo heslo")
    return u


def start_session(u: dict) -> str:
    token = secrets.token_urlsafe(32)
    db.run("DELETE FROM sessions WHERE expires<?", (_at(),))
    db.insert("sessions", {"token": _h(token), "user_id": u["id"], "expires": _at(SESSION_DAYS * 1440)})
    return token


def login(login_name: str, password: str) -> tuple[str, dict]:
    u = password_ok(login_name, password)
    return start_session(u), _public(u)


# ------------------------------------------------------------------ nové zariadenie a zabudnuté heslo
def device_check(u: dict) -> bool:
    """Pýta sa pri tomto používateľovi kód z e-mailu, keď príde z neznámeho prehliadača?"""
    return bool(u.get("email")) and mailer.configured() and os.environ.get("DENNIK_DEVICE_CHECK", "").strip().lower() != "off"


def device_known(uid: int, token: str | None) -> bool:
    if not token:
        return False
    d = db.one("SELECT id FROM devices WHERE hash=? AND user_id=? AND coalesce(last_used, created_at)>?", (_h(token), uid, _at(-DEVICE_DAYS * 1440)))
    if d:
        db.run("UPDATE devices SET last_used=? WHERE id=?", (_at(), d["id"]))
    return bool(d)


def remember_device(uid: int, agent: str | None) -> str:
    token = secrets.token_urlsafe(32)
    db.run("DELETE FROM devices WHERE coalesce(last_used, created_at)<?", (_at(-DEVICE_DAYS * 1440),))
    db.insert("devices", {"user_id": uid, "hash": _h(token), "agent": (agent or "")[:200], "last_used": _at()})
    return token


def forget_devices(uid: int, keep_token: str | None = None) -> None:
    db.run("DELETE FROM devices WHERE user_id=? AND hash<>?", (uid, _h(keep_token) if keep_token else ""))


def code_start(u: dict) -> tuple[str, str]:
    """Heslo sedelo, prehliadač je nový: vráti token rozpracovaného prihlásenia (ide do cookie) a šesťmiestny kód (ide e-mailom)."""
    pending, code = secrets.token_urlsafe(32), f"{secrets.randbelow(10 ** 6):06d}"
    db.run("DELETE FROM auth_tokens WHERE kind='pending' AND (user_id=? OR expires<?)", (u["id"], _at()))
    db.insert("auth_tokens", {"kind": "pending", "user_id": u["id"], "hash": _h(pending), "code": _h(pending + code), "expires": _at(CODE_MINUTES)})
    return pending, code


def code_check(pending: str | None, code) -> dict:
    """Overí kód k rozpracovanému prihláseniu. Vráti {'user': ...} alebo {'error': ..., 'login': ...}; po piatich zlých kódoch
    alebo po čase sa treba prihlásiť znova. Volajúci po chybe potvrdí transakciu, aby sa pokus zarátal."""
    t = pending and db.one("SELECT * FROM auth_tokens WHERE kind='pending' AND hash=?", (_h(pending),))
    u = t and db.one("SELECT * FROM users WHERE id=? AND active=1", (t["user_id"],))
    if not t or not u or t["expires"] < _at():
        if t:
            db.run("DELETE FROM auth_tokens WHERE id=?", (t["id"],))
        return {"error": "Kód už neplatí - prihlás sa znova menom a heslom", "login": u["login"] if u else "", "over": True}
    digits = re.sub(r"\D", "", str(code or ""))
    if hmac.compare_digest(_h(pending + digits), t["code"]):
        db.run("DELETE FROM auth_tokens WHERE id=?", (t["id"],))
        return {"user": u}
    if t["tries"] + 1 >= CODE_TRIES:
        db.run("DELETE FROM auth_tokens WHERE id=?", (t["id"],))
        return {"error": "Kód nesedí a pokusy sa minuli - prihlás sa znova menom a heslom, príde nový kód", "login": u["login"], "over": True}
    db.run("UPDATE auth_tokens SET tries=tries+1 WHERE id=?", (t["id"],))
    return {"error": "Kód nesedí", "login": u["login"], "over": False}


def reset_user(who: str) -> dict | None:
    """Zabudnuté heslo: who je prihlasovacie meno alebo e-mail. Vráti aktívneho používateľa s adresou, inak nič."""
    w = str(who or "").strip().lower()
    return (w and db.one("SELECT * FROM users WHERE active=1 AND email IS NOT NULL AND email<>'' AND (login=? OR lower(email)=?)", (w, w))) or None


def reset_start(u: dict) -> str:
    """Token do odkazu na nové heslo; starší nepoužitý odkaz toho istého používateľa tým prestáva platiť."""
    token = secrets.token_urlsafe(32)
    db.run("DELETE FROM auth_tokens WHERE kind='reset' AND (user_id=? OR expires<?)", (u["id"], _at()))
    db.insert("auth_tokens", {"kind": "reset", "user_id": u["id"], "hash": _h(token), "expires": _at(RESET_MINUTES)})
    return token


def reset_finish(token: str | None, new: str) -> dict:
    """Nové heslo cez odkaz z e-mailu: odkaz platí hodinu a raz. Všetky relácie aj zapamätané zariadenia používateľa sa zrušia."""
    t = token and db.one("SELECT * FROM auth_tokens WHERE kind='reset' AND hash=? AND expires>?", (_h(str(token)), _at()))
    u = t and db.one("SELECT * FROM users WHERE id=? AND active=1", (t["user_id"],))
    if not u:
        raise ValueError("Odkaz na nové heslo už neplatí - vyžiadaj si na prihlasovacej obrazovke nový")
    if len(str(new or "")) < 10:
        raise ValueError("Heslo musí mať aspoň 10 znakov")
    db.run("UPDATE users SET pwd=? WHERE id=?", (_hash(str(new)), u["id"]))
    db.run("DELETE FROM auth_tokens WHERE user_id=?", (u["id"],))
    db.run("DELETE FROM sessions WHERE user_id=?", (u["id"],))
    forget_devices(u["id"])
    return u


def logout(token: str | None) -> None:
    if token:
        db.run("DELETE FROM sessions WHERE token=?", (hashlib.sha256(token.encode()).hexdigest(),))


SESSION_MAX_DAYS = 90


def extend_session(token: str | None) -> bool:
    """Relácia sa predlžuje prácou: kto do programu zapisuje, nebude po 14 dňoch odhlásený uprostred roboty. Predlžuje sa
    len pri zápise (čítanie nič nezapisuje), najviac raz za deň a najdlhšie SESSION_MAX_DAYS od prihlásenia - potom sa treba prihlásiť
    znova, aby ukradnutá cookie nežila donekonečna. Vráti True, keď sa relácia predĺžila (volajúci obnoví aj cookie)."""
    if not token:
        return False
    h = _h(token)
    s = db.one("SELECT 1 AS x FROM sessions WHERE token=? AND expires>? AND expires<? AND created_at > datetime('now', ?)",
               (h, _at(), _at((SESSION_DAYS - 1) * 1440), f"-{SESSION_MAX_DAYS} days"))
    if not s:
        return False
    db.run("UPDATE sessions SET expires=? WHERE token=?", (_at(SESSION_DAYS * 1440), h))
    return True


def user_of(token: str | None) -> dict | None:
    if not token:
        return None
    s = db.one("SELECT user_id FROM sessions WHERE token=? AND expires>?", (hashlib.sha256(token.encode()).hexdigest(), dt.datetime.now().isoformat(timespec="seconds")))
    u = s and db.one("SELECT * FROM users WHERE id=? AND active=1", (s["user_id"],))
    return _public(u) if u else None


def role_for(user: dict, company_id: int) -> str | None:
    """Rola používateľa pri firme: admin pre správcu kancelárie, inak rola z priradenia (kým neuplynul dátum), inak nič."""
    if user["admin"]:
        return "admin"
    m = db.one("SELECT role, until FROM user_company WHERE user_id=? AND company_id=?", (user["id"], company_id))
    if not m or (m["until"] and m["until"] < dt.date.today().isoformat()):
        return None
    return m["role"]


def year_of(user: dict | None, company_id: int) -> int | None:
    """Pracovný rok, ktorý si používateľ pri firme zvolil; None = nezvolil, platí rok firmy."""
    r = db.one("SELECT year FROM user_year WHERE user_id=? AND company_id=?", (user["id"], company_id)) if user else None
    return r["year"] if r else None


def client_year(company_id: int) -> int:
    """Rok klienta: bežný kalendárny rok, nikto ho v januári nemusí prepínať. Firma, ktorej účtovníctvo sa v programe
    začína až neskorším rokom (prevzatá od 1. 1., pripravená už v decembri), má tento prvý rok."""
    from . import ledger
    return max(dt.date.today().year, int((ledger.books_from(company_id) or "0")[:4]))


def years_open(company: dict, default: int) -> tuple[int, int]:
    """Od ktorého do ktorého roka sa pri firme pracuje: rok firmy, pracovné roky používateľov a rok klienta, ak firma klienta má. Pre čítanie dokladov na pozadí, ktoré nepatrí žiadnej obrazovke."""
    ys = [int(company.get("year") or default)] + [r["year"] for r in db.q("SELECT y.year FROM user_year y JOIN users u ON u.id=y.user_id WHERE y.company_id=?", (company["id"],))]
    if db.one("SELECT 1 AS x FROM user_company WHERE company_id=? AND role IN ('owner', 'staff')", (company["id"],)):
        ys.append(client_year(company["id"]))
    return min(ys), max(ys)


def companies_of(user: dict) -> list[dict]:
    if user["admin"]:
        return [{**c, "role": "admin"} for c in db.q("SELECT * FROM companies ORDER BY name")]
    today = dt.date.today().isoformat()
    return db.q("""SELECT c.*, uc.role FROM companies c JOIN user_company uc ON uc.company_id=c.id
                   WHERE uc.user_id=? AND (uc.until IS NULL OR uc.until>=?) ORDER BY c.name""", (user["id"], today))


# Cesty pod /c/{firma}, ktoré smie klient. Všetko ostatné je pre účtovníkov. Majiteľ má navyše saldokonto, úhrady a prehľad,
# a ak to účtovník pri firme zapne (client_books), aj denník a hlavnú knihu na čítanie.
CLIENT_KINDS = ("FV", "ZV", "FP", "ZP", "PD")
CLIENT = [("GET", r"/lookups"), ("GET", r"/documents(/\d+(/(file|view|attachment/\d+|invoice\.pdf|qr\.svg|peppol\.xml))?)?"), ("POST", r"/invoices"), ("PUT", r"/invoices/\d+"),
          ("POST", r"/documents/\d+/ipostar(/status)?"),          # klient smie svoju vystavenú faktúru poslať cez poštára a pozrieť jej stav
          ("DELETE", r"/invoices/\d+"), ("POST", r"/inbox"), ("GET", r"/partners"), ("POST", r"/partners"), ("GET", r"/bank-accounts"), ("GET", r"/series"),
          ("GET", r"/mailbox")]            # klient dostane len adresu, na ktorú sa posielajú doklady firmy
OWNER = [("GET", r"/client/[a-z-]+"), ("POST", r"/client/[a-z-]+"), ("GET", r"/client/report\.pdf"), ("GET", r"/reports/open-items"), ("GET", r"/vat/[\dQ-]+/payment\.pdf"),
         ("GET", r"/tax-payment(\.(pdf|xml))?"), ("GET", r"/dividends/info"), ("POST", r"/dividends(/calc)?")]
BOOKS = [("GET", r"/journal"), ("GET", r"/reports/(trial-balance|account/[\w.]+|statements)")]
READ_DENIED = (r"/audit", r"/odoo", r"/ipostar", r"/billing", r"/api-keys")


def allowed(role: str, method: str, path: str, books: bool = False) -> bool:
    """Smie rola pri firme túto cestu (časť za /c/{firma})? Účtovníkov a kľúče stroja strážia pravidlá full a draft pri jednotlivých cestách."""
    if role in ("owner", "staff"):
        ok = lambda rules: any(m == method and re.fullmatch(p, path) for m, p in rules)
        return ok(CLIENT) or (role == "owner" and (ok(OWNER) or (books and ok(BOOKS))))
    if method == "PUT" and path == "/my-year":      # vlastný pracovný rok si prepína každý okrem klienta
        return True
    if role == "readonly":      # len čítanie; výpočty, ktoré nič nezapisujú (kalkulácia dane, náhľad kalendára), idú cez POST a čítaním sú
        if method == "POST" and re.fullmatch(r"/reports/dppo|/schedules/preview|/dividends/calc|/trips/calc", path):
            return True
        return method == "GET" and not any(path.startswith(p) for p in READ_DENIED)
    return True
