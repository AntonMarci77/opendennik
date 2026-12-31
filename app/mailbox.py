"""Príjem dokladov z poštovej schránky (IMAP, len keď je nastavená v prostredí).

Jedna schránka (IMAP) pre celý program. Firmu určuje adresát: IČO firmy pred zavináčom (12345678@domena, doklady12345678@,
doklady+12345678@; firma bez IČO má kód f<číslo firmy>). Pôvodného adresáta nesie hlavička X-Original-To (doménový kôš správu
preposiela do jednej schránky), potom riadok Received "for <...>", až potom To a Cc - funguje to teda aj pri skrytej kópii.
Bez kódu rozhoduje odosielateľ: používateľ, ktorý má práve jednu firmu.

Kto smie posielať: používatelia s prístupom k firme a adresy, ktoré má firma v zozname (aj celá doména, @banka.sk). Správa
od iného odosielateľa pre známu firmu sa ZADRŽÍ: účtovník ju uvidí a buď odosielateľa schváli (správa sa prevezme a adresa
pribudne do zoznamu), prevezme len túto správu, alebo ju zahodí. Zadržanú správu nečíta program ani model. Správa bez známej
firmy od neznámeho odosielateľa sa ignoruje (doménový kôš chytá aj omyly a spam).

Adresa odosielateľa v správe (From) sa dá napísať akákoľvek. Verí sa jej, len keď správu podpísala (DKIM) doména tejto adresy a podpis sedí
s verejným kľúčom v DNS (signed). Správa od známej adresy bez platného podpisu sa zadrží s dôvodom unsigned a účtovník ju prevezme alebo zahodí.
DENNIK_INBOX_DKIM=off overovanie vypne (núdzový východ a skúšky).

Prílohy prevzatej správy idú tou istou cestou ako súbor nahratý do schránky dokladov (main._inbox): PDF a fotky do schránky
na čítanie, Peppol XML s návrhom, camt.053 ako neschválený bankový výpis (účet výpisu musí byť účtom firmy). PDF chránené heslom
sa otvorí heslom k výpisom uloženým pri bankovom účte firmy. Odosielateľovi program nič neodpovedá.

Spracovaná správa sa v schránke presunie do priečinka Spracovane, zadržaná do Zadrzane, nezaradená do Nezaradene, ignorovaná
do Ine. Program zo schránky sám nič nemaže; správca môže tlačidlom zmazať spracované správy staršie ako N dní.

Nastavenie je v prostredí (heslo schránky píše správca servera, do programu sa nezadáva): DENNIK_INBOX_HOST, DENNIK_INBOX_PORT
(993), DENNIK_INBOX_USER, DENNIK_INBOX_PASSWORD, DENNIK_INBOX_DOMAIN (domény adries firiem, predvolene doména používateľa),
DENNIK_INBOX_EVERY (minúty, predvolene 15 v režime servera; off = len ručne), DENNIK_INBOX_TLS=off (len skúšky)."""
from __future__ import annotations

import datetime as dt
import email
import email.policy
import email.utils
import imaplib
import io
import json
import os
import re
import threading

from . import auth, db

DIR = db.DATA_DIR / "posta"                 # zadržané a nezaradené správy (celé .eml), kým o nich niekto nerozhodne; do záloh nejdú
FOLDERS = {"taken": "Spracovane", "empty": "Spracovane", "held": "Zadrzane", "unassigned": "Nezaradene", "ignored": "Ine", "discarded": "Ine"}
MAX_MB, MAX_FILES, SMALL_INLINE = 40, 40, 20 * 1024
SKIP_EXT = (".p7s", ".p7m", ".asc", ".sig", ".vcf", ".ics", ".html", ".htm")
STATE: dict = {"running": False, "last": None, "error": None, "result": None}
_busy = threading.Lock()


def _env(k: str) -> str:
    return os.environ.get(k, "").strip()


def config() -> dict:
    user = _env("DENNIK_INBOX_USER")
    domains = [d.strip().lower().lstrip("@") for d in (_env("DENNIK_INBOX_DOMAIN") or user.partition("@")[2]).split(",") if d.strip()]
    every = _env("DENNIK_INBOX_EVERY").lower()
    minutes = None if every == "off" else int(every) if every.isdigit() and int(every) >= 1 else (15 if auth.server() else None)
    return {"host": _env("DENNIK_INBOX_HOST"), "port": int(_env("DENNIK_INBOX_PORT") or (143 if _env("DENNIK_INBOX_TLS").lower() == "off" else 993)), "user": user,
            "password": os.environ.get("DENNIK_INBOX_PASSWORD", ""), "tls": _env("DENNIK_INBOX_TLS").lower() != "off", "domains": domains, "every": minutes}


def configured() -> bool:
    c = config()
    return bool(c["host"] and c["user"] and c["password"] and c["domains"])


def public() -> dict:
    c = config()
    return {"configured": configured(), "host": c["host"], "user": c["user"], "domains": c["domains"], "every": c["every"], "running": STATE["running"],
            "last": STATE["last"], "error": STATE["error"], "result": STATE["result"]}


def address_of(company: dict) -> str | None:
    """Adresa, na ktorú sa posielajú doklady firmy: IČO@doména, bez IČO f<číslo firmy>@doména. None, kým schránka nie je nastavená."""
    c = config()
    if not c["domains"]:
        return None
    ico = re.sub(r"\D", "", str(company.get("ico") or ""))
    return f"{ico if len(ico) >= 6 else 'f' + str(company['id'])}@{c['domains'][0]}"


# ------------------------------------------------------------------ rozbor správy
def _addr(v) -> str:
    return email.utils.parseaddr(str(v or ""))[1].strip().lower()


def recipients(msg) -> list[str]:
    """Adresy, na ktoré bola správa poslaná, od najspoľahlivejšej: pôvodný adresát obálky, potom hlavičky, ktoré písal odosielateľ."""
    out = []
    for h in ("X-Original-To", "Envelope-To", "X-Envelope-To", "Delivered-To"):
        out += [_addr(v) for v in msg.get_all(h, [])]
    for v in msg.get_all("Received", []):
        out += [m.lower() for m in re.findall(r"\bfor\s+<?([^\s<>;]+@[^\s<>;]+)>?", str(v))]
    for h in ("To", "Cc"):
        out += [a.lower() for _, a in email.utils.getaddresses([str(v) for v in msg.get_all(h, [])])]
    return list(dict.fromkeys(a for a in out if "@" in a))


def code_of(addresses: list[str], domains: list[str]) -> str | None:
    """Kód firmy z adresáta: číslice IČO (6 až 10) alebo f<číslo firmy>, voliteľne za slovom doklady a znakom + . _ -"""
    for a in addresses:
        local, _, dom = a.partition("@")
        if dom not in domains:
            continue
        m = re.fullmatch(r"(?:doklady)?[+._-]?(\d{6,10}|f\d{1,9})", local)
        if m:
            return m[1]
    return None


def _dns(name, timeout=5):
    """Záznam TXT s verejným kľúčom domény (oddelene, aby ho skúšky vedeli nahradiť)."""
    import dkim.dnsplug
    return dkim.dnsplug.get_txt(name, timeout=timeout)


def _same_domain(sender: str, signer: str) -> bool:
    """Podpis patrí odosielateľovi: tá istá doména, alebo jedna je poddoménou druhej (firma.sk a mail.firma.sk). Podpis poskytovateľa pošty nestačí."""
    return "." in signer and (sender == signer or sender.endswith("." + signer) or signer.endswith("." + sender))


def signed(raw: bytes) -> bool:
    """Je adresa v From pravá? Platný podpis DKIM domény odosielateľa nad celým telom správy. Pýta sa DNS, preto sa volá mimo zámku zápisov.
    Čokoľvek nejasné (chýba podpis, knižnica alebo odpoveď DNS, dve hlavičky From, podpis len časti tela) = nie: správa sa zadrží, nestratí sa."""
    if _env("DENNIK_INBOX_DKIM").lower() == "off":
        return True
    try:
        import dkim
        from dkim.util import parse_tag_value
        msg = email.message_from_bytes(raw, policy=email.policy.compat32)
        if len(msg.get_all("From") or []) != 1:
            return False
        dom = _addr(email.message_from_bytes(raw, policy=email.policy.default).get("From")).partition("@")[2]
        if not dom:
            return False
        for i, h in enumerate((msg.get_all("DKIM-Signature") or [])[:5]):
            try:
                tags = parse_tag_value(str(h).encode("ascii", "ignore"))
                if b"l" in tags or not _same_domain(dom, tags.get(b"d", b"").decode("ascii", "ignore").strip().lower()):      # l= podpisuje len začiatok tela, zvyšok by sa dal pripísať
                    continue
                if dkim.DKIM(raw, minkey=1024, timeout=5).verify(idx=i, dnsfunc=_dns):
                    return True
            except Exception:      # noqa: BLE001 - neplatný podpis alebo DNS bez odpovede: skúsi sa ďalší
                continue
    except Exception as e:      # noqa: BLE001
        print(f"Podpis správy sa nedá overiť: {type(e).__name__}: {e}")
    return False


def _files(msg, depth: int = 0) -> list[dict]:
    out = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        ctype, name = part.get_content_type(), part.get_filename()
        disp = str(part.get_content_disposition() or "")
        if ctype in ("text/plain", "text/html") and disp != "attachment":
            continue
        try:
            data = part.get_payload(decode=True) or b""
        except Exception:      # noqa: BLE001 - poškodená časť správy ostatné prílohy nezastaví
            continue
        name = " ".join(str(name or "").split()) or f"priloha.{(ctype.split('/')[-1] or 'bin')[:8]}"
        if not data or name.lower().endswith(SKIP_EXT):
            continue
        if ctype.startswith("image/") and (disp == "inline" or part.get("Content-ID")) and len(data) < SMALL_INLINE:
            continue                                    # logo a podpis v tele správy
        if (ctype == "message/rfc822" or name.lower().endswith(".eml")) and depth < 2:      # správa preposlaná ako príloha: jej prílohy
            try:
                out += _files(email.message_from_bytes(data, policy=email.policy.default), depth + 1)
            except Exception:      # noqa: BLE001
                pass
            continue
        out.append({"name": name[:160], "data": data, "mime": ctype})
    return out[:MAX_FILES]


def parse(raw: bytes) -> dict:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    try:
        sent = email.utils.parsedate_to_datetime(str(msg.get("Date"))).astimezone().replace(tzinfo=None).isoformat(timespec="seconds")
    except (TypeError, ValueError):
        sent = None
    mid = " ".join(str(msg.get("Message-ID") or "").split())[:300]
    if not mid:
        import hashlib
        mid = "sha:" + hashlib.sha256(raw).hexdigest()[:40]
    name, sender = email.utils.parseaddr(str(msg.get("From") or ""))
    return {"message_id": mid, "sender": sender.strip().lower(), "sender_name": " ".join(name.split())[:120], "subject": " ".join(str(msg.get("Subject") or "").split())[:200],
            "sent": sent, "recipients": recipients(msg), "files": _files(msg), "bytes": len(raw)}


# ------------------------------------------------------------------ komu správa patrí a či ju smie poslať
def senders(company_id: int) -> list[dict]:
    return db.q("SELECT address, note, by, at FROM mail_senders WHERE company_id=? ORDER BY address", (company_id,))


def sender_ok(company_id: int, address: str) -> bool:
    """Používateľ s prístupom k firme (alebo správca), alebo adresa či doména zo zoznamu firmy."""
    address = (address or "").lower()
    if not address:
        return False
    today = dt.date.today().isoformat()
    if db.one("""SELECT 1 AS x FROM users u WHERE u.active=1 AND lower(u.email)=? AND (u.admin=1 OR EXISTS (SELECT 1 FROM user_company uc
                 WHERE uc.user_id=u.id AND uc.company_id=? AND uc.role<>'readonly' AND (uc.until IS NULL OR uc.until>=?)))""", (address, company_id, today)):
        return True
    dom = "@" + address.partition("@")[2]
    return bool(db.one("SELECT 1 AS x FROM mail_senders WHERE company_id=? AND address IN (?, ?)", (company_id, address, dom)))


def route(m: dict) -> tuple[str, int | None, str | None]:
    """(stav, firma, dôvod): taken = prevziať, held = zadržať (známa firma, neznámy odosielateľ), unassigned = nezaradená
    (odosielateľ je používateľ a firma nie je jasná, alebo IČO z adresy majú dve firmy), ignored = nič (ani firma, ani odosielateľ).
    m["signed"] = adresa odosielateľa je overená podpisom; bez toho sa aj známa adresa len zadrží."""
    real = m.get("signed", False)
    code = code_of(m["recipients"], config()["domains"])
    user = db.one("SELECT * FROM users WHERE active=1 AND lower(email)=?", (m["sender"],)) if m["sender"] else None
    if code:
        firms = [db.one("SELECT id FROM companies WHERE id=?", (int(code[1:]),))] if code.startswith("f") else \
            db.q("SELECT id FROM companies WHERE replace(coalesce(ico, ''), ' ', '') IN (?, ?)", (code, code.lstrip("0")))
        firms = [f for f in firms if f]
        if len(firms) == 1:
            cid = firms[0]["id"]
            return ("held", cid, "sender") if not sender_ok(cid, m["sender"]) else ("taken", cid, None) if real else ("held", cid, "unsigned")
        if firms:                   # to isté IČO majú dve firmy: rozhodne človek (správca vidí všetky nezaradené), nech je odosielateľ ktokoľvek
            return "unassigned", None, "ico_twice"
        return ("unassigned", None, "unknown_code") if user else ("ignored", None, "unknown_code")
    if not user:
        return "ignored", None, "no_code"
    mine = [] if user["admin"] else [c["id"] for c in auth.companies_of(user) if c["role"] != "readonly"]
    return ("unassigned", None, "no_code") if len(mine) != 1 else ("taken", mine[0], None) if real else ("held", mine[0], "unsigned")


# ------------------------------------------------------------------ prílohy do dokladov
def _unlock(data: bytes, name: str, company_id: int) -> tuple[bytes, str | None]:
    """PDF chránené heslom: skúsi heslá k výpisom z bankových účtov firmy a vráti odomknutú kópiu. (údaje, chyba)"""
    if not data.startswith(b"%PDF"):
        return data, None
    try:
        from pypdf import PdfReader, PdfWriter
        r = PdfReader(io.BytesIO(data))
        if not r.is_encrypted:
            return data, None
        for row in db.q("SELECT statement_password AS p FROM bank_accounts WHERE company_id=? AND coalesce(statement_password, '')<>''", (company_id,)):
            r = PdfReader(io.BytesIO(data))
            if r.decrypt(row["p"]):
                w = PdfWriter()
                for page in r.pages:
                    w.add_page(page)
                buf = io.BytesIO()
                w.write(buf)
                return buf.getvalue(), None
        return data, "súbor je chránený heslom - heslo k výpisom doplň pri bankovom účte (Nastavenia - Banka a pokladnice) a správu prevezmi znova"
    except Exception as e:      # noqa: BLE001 - nečitateľné PDF pôjde do schránky ako každý iný súbor
        return data, None if "encrypt" not in str(e).lower() else f"súbor sa nepodarilo odomknúť: {e}"


def deliver(mid: int, company: dict, files: list[dict], sender: str, put) -> dict:
    """Prílohy správy do dokladov firmy. put(company, name, data, sender) je main._inbox s aktérom pošty; vracia doklad alebo vyhodí chybu.
    Každá príloha zvlášť: chyba jednej ostatné nezastaví. Volá sa v zámku zápisov."""
    out, locked = [], False
    for f in files:
        data, err = _unlock(f["data"], f["name"], company["id"])
        rec = {"name": f["name"], "bytes": len(f["data"])}
        if err:
            locked = True
            rec["error"] = err
        else:
            db.run("SAVEPOINT priloha")
            try:
                r = put(company, f["name"], data, sender)
                docs = r.get("documents") if isinstance(r, dict) and "archive" in r else [r]
                rec["docs"] = [{"id": d.get("id") or d.get("doc_id"), "number": d.get("number"), "kind": d.get("kind")} for d in docs if isinstance(d, dict) and (d.get("id") or d.get("doc_id"))]
                if isinstance(r, dict) and r.get("skipped"):
                    rec["error"] = "; ".join(f"{s['name']}: {s['reason']}" for s in r["skipped"])[:400]
            except Exception as e:      # noqa: BLE001
                try:
                    db.run("ROLLBACK TO priloha")
                except Exception:      # noqa: BLE001 - príloha medzitým potvrdila transakciu (bankový výpis)
                    pass
                rec["error"] = str(getattr(e, "detail", None) or e)[:400]
            try:
                db.run("RELEASE priloha")
            except Exception:      # noqa: BLE001
                pass
        out.append(rec)
    return {"files": out, "locked": locked}


def _eml(mid: int):
    return DIR / f"{int(mid)}.eml"


def _keep(mid: int, raw: bytes) -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    _eml(mid).write_bytes(raw)


def _drop(mid: int) -> None:
    try:
        _eml(mid).unlink()
    except OSError:
        pass


def take(raw: bytes, put, real: bool | None = None) -> dict:
    """Jedna správa: zapíše ju do mail_in, prílohy prevzatej správy odovzdá do dokladov. Vráti riadok (stav rozhoduje o priečinku v schránke).
    Tú istú správu (Message-ID) druhýkrát nespracuje. Volá sa v zámku zápisov; real = výsledok signed(), zistený pred zámkom."""
    m = {**parse(raw), "signed": signed(raw) if real is None else real}
    old = db.one("SELECT * FROM mail_in WHERE message_id=?", (m["message_id"],))
    if old:
        return {**old, "again": True}
    state, cid, reason = route(m)
    names = [{"name": f["name"], "bytes": len(f["data"])} for f in m["files"]]
    if state == "taken" and not m["files"]:
        state, reason = "empty", "no_files"
    row = {"message_id": m["message_id"], "sent": m["sent"], "sender": m["sender"], "sender_name": m["sender_name"], "rcpt": (code_of(m["recipients"], config()["domains"]) or "")[:20],
           "subject": m["subject"] if state != "ignored" else None, "company_id": cid, "state": state, "reason": reason, "files": json.dumps(names, ensure_ascii=False), "bytes": m["bytes"]}
    mid = db.insert("mail_in", row)
    if state == "taken":
        _finish(mid, db.one("SELECT * FROM companies WHERE id=?", (cid,)), m, put, raw, "program")
    elif state in ("held", "unassigned"):
        _keep(mid, raw)
    return db.one("SELECT * FROM mail_in WHERE id=?", (mid,))


def _finish(mid: int, company: dict, m: dict, put, raw: bytes, by: str) -> None:
    res = deliver(mid, company, m["files"], m["sender"], put)
    if res["locked"]:           # príloha chránená heslom: správa čaká, kým účtovník doplní heslo, a prevezme ju znova
        db.run("UPDATE mail_in SET state='held', reason='password', company_id=?, files=? WHERE id=?", (company["id"], json.dumps(res["files"], ensure_ascii=False), mid))
        _keep(mid, raw)
        return
    db.run("UPDATE mail_in SET state='taken', reason=NULL, company_id=?, files=?, by=?, done_at=? WHERE id=?",
           (company["id"], json.dumps(res["files"], ensure_ascii=False), by, dt.datetime.now().isoformat(timespec="seconds"), mid))
    _drop(mid)


def release(mid: int, company_id: int, put, by: str, add_sender: bool = False) -> dict:
    """Zadržanú alebo nezaradenú správu prevezme do dokladov firmy; add_sender pridá odosielateľa do zoznamu firmy."""
    r = db.one("SELECT * FROM mail_in WHERE id=? AND state IN ('held', 'unassigned')", (mid,))
    if not r or (r["company_id"] and r["company_id"] != company_id):
        raise ValueError("Správa už nečaká - obnov zoznam")
    if not _eml(mid).exists():
        raise ValueError("Súbor správy sa nenašiel - je ešte v schránke v priečinku Zadrzane alebo Nezaradene, pošli ju znova")
    raw = _eml(mid).read_bytes()
    m = parse(raw)
    company = db.one("SELECT * FROM companies WHERE id=?", (company_id,))
    if add_sender and r["sender"]:
        add(company_id, r["sender"], "schválené pri prevzatí správy", by)
    if not m["files"]:
        db.run("UPDATE mail_in SET state='empty', reason='no_files', company_id=?, by=?, done_at=? WHERE id=?", (company_id, by, dt.datetime.now().isoformat(timespec="seconds"), mid))
        _drop(mid)
    else:
        _finish(mid, company, m, put, raw, by)
    return db.one("SELECT * FROM mail_in WHERE id=?", (mid,))


def discard(mid: int, company_id: int | None, by: str) -> None:
    r = db.one("SELECT * FROM mail_in WHERE id=? AND state IN ('held', 'unassigned')", (mid,))
    if not r or (company_id and r["company_id"] != company_id):
        raise ValueError("Správa už nečaká - obnov zoznam")
    db.run("UPDATE mail_in SET state='discarded', by=?, done_at=? WHERE id=?", (by, dt.datetime.now().isoformat(timespec="seconds"), mid))
    _drop(mid)


def add(company_id: int, address: str, note: str | None, by: str) -> None:
    a = str(address or "").strip().lower()
    if not re.fullmatch(r"(?:[^@\s<>,;]+)?@[^@\s<>,;]+\.[^@\s<>,;.]{2,}", a):
        raise ValueError("Zadaj e-mailovú adresu (meno@example.sk) alebo celú doménu (@banka.sk)")
    db.run("INSERT OR REPLACE INTO mail_senders(company_id, address, note, by) VALUES (?,?,?,?)", (company_id, a, (note or "").strip()[:200] or None, by))


def forget_company(company_id: int) -> None:
    """Pred zmazaním firmy: súbory jej čakajúcich správ."""
    for r in db.q("SELECT id FROM mail_in WHERE company_id=?", (company_id,)):
        _drop(r["id"])


def _show(r: dict) -> dict:
    return {**{k: r[k] for k in ("id", "received", "sent", "sender", "sender_name", "subject", "state", "reason", "company_id", "by", "done_at")}, "files": json.loads(r["files"] or "[]")}


def for_company(company: dict) -> dict:
    cid = company["id"]
    rows = lambda where, n: [_show(r) for r in db.q(f"SELECT * FROM mail_in WHERE company_id=? AND {where} ORDER BY id DESC LIMIT {n}", (cid,))]
    return {"address": address_of(company), "configured": configured(), "senders": senders(cid), "held": rows("state='held'", 100), "recent": rows("state IN ('taken', 'empty', 'discarded')", 15)}


def unassigned(user: dict | None) -> list[dict]:
    """Nezaradené správy: správca všetky, ostatní tie, ktoré poslali sami."""
    if user and not user["admin"]:
        return [_show(r) for r in db.q("SELECT * FROM mail_in WHERE state='unassigned' AND sender=? ORDER BY id DESC LIMIT 100", ((user.get("email") or "").lower(),))]
    return [_show(r) for r in db.q("SELECT * FROM mail_in WHERE state='unassigned' ORDER BY id DESC LIMIT 100")]


def counts() -> dict:
    out = {r["state"]: r["n"] for r in db.q("SELECT state, count(*) AS n FROM mail_in GROUP BY state")}
    out["held_by_company"] = {r["company_id"]: r["n"] for r in db.q("SELECT company_id, count(*) AS n FROM mail_in WHERE state='held' GROUP BY 1")}
    return out


# ------------------------------------------------------------------ schránka (IMAP)
def connect():
    c = config()
    im = (imaplib.IMAP4_SSL if c["tls"] else imaplib.IMAP4)(c["host"], c["port"], timeout=30)
    im.login(c["user"], c["password"])
    return im


def _ok(res) -> bool:
    return bool(res) and res[0] == "OK"


def _move(im, uid: bytes, folder: str, made: set) -> None:
    if folder not in made:
        im.create(folder)               # existujúci priečinok odpovie NO, to nevadí
        made.add(folder)
    if _ok(im.uid("COPY", uid, folder)):
        im.uid("STORE", uid, "+FLAGS", "(\\Deleted)")


def fetch(put, limit: int = 200) -> dict:
    """Jeden beh: prevezme správy z priečinka INBOX (najviac limit), každú zapíše v zámku zápisov a v schránke ju presunie do priečinka
    podľa stavu. Volá sa z vlákna mimo zámku (spojenie so schránkou zámok nedrží). Vráti súčty; naraz beží najviac jeden beh."""
    if not configured():
        return {"error": "Schránka na príjem dokladov nie je nastavená (DENNIK_INBOX_HOST, DENNIK_INBOX_USER, DENNIK_INBOX_PASSWORD)"}
    if not _busy.acquire(blocking=False):
        return {"busy": True}
    STATE.update(running=True)
    out: dict = {"taken": 0, "held": 0, "unassigned": 0, "ignored": 0, "empty": 0, "docs": 0, "problems": [], "left": 0}
    im = None
    try:
        im = connect()
        im.select("INBOX")
        res = im.uid("SEARCH", None, "ALL")
        uids = (res[1][0] or b"").split() if _ok(res) else []
        made: set = set()
        for uid in uids[:limit]:
            size = im.uid("FETCH", uid, "(RFC822.SIZE)")
            m = re.search(rb"RFC822\.SIZE (\d+)", b" ".join(x if isinstance(x, bytes) else b" ".join(y for y in x if isinstance(y, bytes)) for x in (size[1] or []) if x)) if _ok(size) else None
            if m and int(m[1]) > MAX_MB * 2 ** 20:
                out["problems"].append(f"správa {uid.decode()} má {int(m[1]) // 2 ** 20} MB, viac než {MAX_MB} MB - ostáva v schránke, prevezmi ju ručne")
                out["left"] += 1
                continue
            got = im.uid("FETCH", uid, "(RFC822)")
            raw = next((x[1] for x in (got[1] or []) if isinstance(x, tuple) and len(x) > 1), None) if _ok(got) else None
            if not raw:
                out["left"] += 1
                continue
            try:
                real = signed(raw)              # DNS mimo zámku zápisov
                with db.writing():
                    row = take(raw, put, real)
            except Exception as e:      # noqa: BLE001 - jedna správa nesmie zastaviť ostatné; ostáva v schránke na ďalší beh
                out["problems"].append(f"správa {uid.decode()}: {str(getattr(e, 'detail', None) or e)[:300]}")
                out["left"] += 1
                continue
            st = row["state"]
            if not row.get("again"):
                out[st] = out.get(st, 0) + 1
                files = json.loads(row["files"] or "[]")
                out["docs"] += sum(len(f.get("docs") or []) for f in files)
                for f in files:
                    if f.get("error") and st == "taken":
                        out["problems"].append(f"príloha {f['name']} od {row['sender']}: {f['error']}")
            _move(im, uid, FOLDERS.get(st, "Ine"), made)
        out["left"] += max(0, len(uids) - limit)
        im.expunge()
        with db.writing():              # ignorované správy sa v zázname nedržia dlhšie ako 30 dní
            db.run("DELETE FROM mail_in WHERE state='ignored' AND received < datetime('now', '-30 days')")
        STATE.update(error=None)
    except Exception as e:      # noqa: BLE001 - schránka neodpovedá alebo heslo nesedí: ostane v stave, beh sa zopakuje
        out["error"] = str(e)[:300] or type(e).__name__
        STATE.update(error=out["error"])
    finally:
        try:
            if im is not None:
                im.logout()
        except Exception:      # noqa: BLE001
            pass
        STATE.update(running=False, last=dt.datetime.now().isoformat(timespec="seconds"), result={k: v for k, v in out.items() if k != "problems"} | {"problems": out["problems"][:20]})
        _busy.release()
    return out


def box() -> dict:
    """Stav schránky pre kartu správcu: koľko správ je v priečinku spracovaných a koľko miesta schránka zaberá (ak to server povie)."""
    if not configured():
        return {"configured": False}
    im, out = None, {"configured": True, "processed": None, "quota_used_kb": None, "quota_kb": None, "error": None}
    try:
        im = connect()
        res = im.select(FOLDERS["taken"], readonly=True)
        out["processed"] = int(res[1][0]) if _ok(res) else 0
        try:
            q = im.getquotaroot("INBOX")
            m = re.search(rb"STORAGE (\d+) (\d+)", b" ".join(x for part in q[1] for x in (part or []) if isinstance(x, bytes)))
            if m:
                out.update(quota_used_kb=int(m[1]), quota_kb=int(m[2]))
        except Exception:      # noqa: BLE001 - server kvótu neoznamuje
            pass
    except Exception as e:      # noqa: BLE001
        out["error"] = str(e)[:300] or type(e).__name__
    finally:
        try:
            if im is not None:
                im.logout()
        except Exception:      # noqa: BLE001
            pass
    return out


def clean(days: int) -> dict:
    """Zmaže zo schránky spracované správy staršie ako days dní (priečinok Spracovane). Len na pokyn správcu; zadržané a nezaradené sa nedotkne."""
    days = int(days)
    if days < 7:
        raise ValueError("Zo schránky sa mažú len spracované správy staršie ako 7 dní")
    before = (dt.date.today() - dt.timedelta(days=days)).strftime("%d-%b-%Y")
    im = connect()
    try:
        if not _ok(im.select(FOLDERS["taken"])):
            return {"deleted": 0}
        res = im.uid("SEARCH", None, "BEFORE", before)
        uids = (res[1][0] or b"").split() if _ok(res) else []
        for uid in uids:
            im.uid("STORE", uid, "+FLAGS", "(\\Deleted)")
        im.expunge()
        return {"deleted": len(uids), "before": before}
    finally:
        try:
            im.logout()
        except Exception:      # noqa: BLE001
            pass
