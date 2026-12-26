"""iPoštár (ipostar.app) - digitálny poštár: odoslanie vystavenej faktúry do siete Peppol a prevzatie doručených faktúr.

Napísané podľa verejnej dokumentácie https://ipostar.app/vyvojari (stav 23. 12. 2026), REST API s kľúčom účtu:
  hlavička X-API-Key: ipk_...                 základ https://ipostar.app/api/v1
  GET  /account                               overenie kľúča (profil účtu)
  GET  /participants/{id}                     je príjemca registrovaný na príjem faktúr? (Peppol ID alebo DIČ, zadarmo)
  POST /invoices   telo = UBL XML             202 {id, status: QUEUED, invoiceRef, sandbox, ...}; 422 = kontrola neprešla (issues[])
  GET  /invoices/{id}                         status QUEUED / SENDING / SENT / FAILED, error, mls_status
  GET  /inbox?from=&limit=&cursor=            doručené doklady (documents[] alebo items[], nextCursor, hasMore)
  GET  /inbox/{id}/xml                        pôvodné UBL XML na zaúčtovanie

Čo program o doručených dokladoch vie, berie z XML, nie zo zoznamu: zo zoznamu číta len identifikátor. Ktoré doklady už
prevzal, si pamätá sám (tabuľka ipostar_seen), takže nezávisí od toho, čo si o stiahnutiach pamätá poštár, a jeden kľúč
môže slúžiť viacerým firmám - doklad pre inú firmu sa preskočí a nič sa oňom neoznačí (silentDownload).

Dokumentácia neukazuje telo /account ani položky /inbox a program so skutočnou službou ešte nehovoril. Odpoveď v inom tvare, než program
pozná, je preto vždy chyba (UNKNOWN), nikdy sa nehádá a nikdy neznamená "nič nové" ani "odoslané".

Kľúč je uložený pri firme a z programu sa cez API nikdy nevracia. Adresa služby sa nedá nastaviť z obrazovky
(DENNIK_IPOSTAR_URL ju mení len pre skúšky), aby sa cez toto pole nedal program poslať na cudzí server.
"""
from __future__ import annotations

import datetime as dt
import http.client
import json
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request

from . import db

BASE = "https://ipostar.app/api/v1"
TIMEOUT = 25
STATUS = {"QUEUED": "čaká na odoslanie", "SENDING": "odosiela sa", "SENT": "odoslaná", "FAILED": "neodoslaná", "REJECTED": "odmietnutá príjemcom",
          "MANUAL": "odoslaná - označené ručne"}      # MANUAL nedáva služba, ale účtovník po stratenej odpovedi (main.ipostar_mark)
DONE = ("SENT", "FAILED", "REJECTED", "MANUAL")
UNKNOWN = "UNKNOWN_ANSWER"      # služba odpovedala, ale program odpovedi nerozumie
NO_ANSWER = "NO_ANSWER"         # požiadavka odišla, odpoveď neprišla celá: pri odosielaní nie je isté, či službu zastihla


class PostarError(Exception):
    def __init__(self, message: str, status: int | None = None, code: str | None = None, body: dict | None = None):
        super().__init__(message)
        self.status, self.code, self.body = status, code, body or {}


def base_url() -> str:
    return (os.environ.get("DENNIK_IPOSTAR_URL") or BASE).rstrip("/")


def link(cid: int) -> dict | None:
    return db.one("SELECT * FROM ipostar_links WHERE company_id=?", (cid,))


def public(l: dict | None) -> dict:
    """Stav prepojenia bez kľúča."""
    if not l or not l.get("api_key"):
        return {"configured": False}
    return {"configured": True, "account": l["account"], "sandbox": bool(l["sandbox"]), "checked_at": l["checked_at"], "last_pull": l["last_pull"],
            "key_hint": "ipk_..." + l["api_key"][-4:] if len(l["api_key"]) > 12 else "uložený"}


def save_key(cid: int, key: str | None) -> dict:
    """Uloží kľúč (prázdne pole = kľúč ostáva) a overí ho volaním /account."""
    old = link(cid)
    key = (key or "").strip() or (old or {}).get("api_key")
    if not key:
        raise ValueError("Chýba API kľúč iPoštár - vygeneruje sa v zákazníckej zóne iPoštár")
    if not re.fullmatch(r"[A-Za-z0-9_\-.]{8,200}", key):
        raise ValueError("API kľúč iPoštár má nečakaný tvar (má začínať ipk_ a nesmie obsahovať medzery)")
    try:
        acc = account({"company_id": cid, "api_key": key})
    except PostarError as e:
        raise PostarError(f"{e}. Kľúč sa neuložil", e.status, e.code, e.body) if e.code == UNKNOWN else e
    box = 1 if acc["sandbox"] else 0
    same = old and old["api_key"] == key and (old["sandbox"] or 0) == box        # iný kľúč alebo iné prostredie = zoznam doručených sa prejde od začiatku
    with db.writing():
        db.run("INSERT OR REPLACE INTO ipostar_links(company_id, api_key, account, sandbox, last_pull, checked_at, done_until) VALUES (?,?,?,?,?,?,?)",
               (cid, key, acc["name"], box, old["last_pull"] if same else None, _now(), old["done_until"] if same else None))
        return {**public(link(cid)), "profile": acc}


def shared(l: dict) -> bool:
    """Používa ten istý účet poštára (kľúč alebo meno účtu) aj iná firma v programe? Potom doklad bez údajov odberateľa môže patriť jej."""
    return bool(db.one("SELECT 1 AS x FROM ipostar_links WHERE company_id<>? AND (api_key=? OR account=?)", (l["company_id"], l["api_key"], l["account"])))


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Presmerovanie sa nenasleduje: urllib by na novú adresu poslal aj hlavičku s kľúčom a z POST by spravil GET."""
    def redirect_request(self, *a, **k):
        return None


def request(l: dict, method: str, path: str, params: dict | None = None, data: bytes | None = None, headers: dict | None = None) -> tuple[int, dict, bytes]:
    """Jedno volanie služby. Vracia (stav, hlavičky, telo) aj pri chybovom stave; PostarError len keď sa na službu nedá dostať."""
    url = base_url() + path + ("?" + urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v not in (None, "")}) if params else "")
    req = urllib.request.Request(url, data=data, method=method, headers={"X-API-Key": l["api_key"], "Accept": "application/json", "User-Agent": "opendennik", **(headers or {})})
    try:
        try:
            with urllib.request.build_opener(_NoRedirect).open(req, timeout=TIMEOUT) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers or {}), e.read()
    except http.client.HTTPException:
        raise PostarError("Odpoveď iPoštár prišla neúplná - skús to znova", None, NO_ANSWER)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        why = getattr(e, "reason", e)
        raise PostarError(f"iPoštár je nedostupný: {why}", None, None if isinstance(why, (ConnectionRefusedError, socket.gaierror)) else NO_ANSWER)


def _json(body: bytes):
    """Telo chybovej odpovede; čo nie je JSON, je prázdny slovník."""
    try:
        return json.loads(body.decode("utf-8")) if body else {}
    except (ValueError, UnicodeDecodeError):
        return {}


def _odd(what: str, got) -> PostarError:
    """Odpoveď, ktorej program nerozumie: čo sa robilo a čo prišlo. Ukážu sa len názvy polí, nie ich obsah (mohol by v ňom byť kľúč)."""
    if isinstance(got, dict):
        names = [re.sub(r"[^\w.\-]", "", str(k))[:40] for k in list(got)[:10]]
        desc = "odpoveď má polia " + ", ".join(names) if names else "odpoveď je prázdna"
    elif isinstance(got, bytes):
        desc = "prišla stránka HTML namiesto údajov" if b"<html" in got[:2000].lower() or b"<!doctype" in got[:200].lower() else "prišiel iný text namiesto údajov" if got else "odpoveď je prázdna"
    else:
        desc = "prišiel zoznam alebo hodnota namiesto údajov"
    return PostarError(f"Program nerozumie odpovedi iPoštár - {what} ({desc})", None, UNKNOWN)


def _fail(status: int, headers: dict, body: bytes) -> PostarError:
    j = _json(body)
    j = j if isinstance(j, dict) else {}
    code = str(j.get("error") or j.get("code") or "")
    detail = re.sub(r"ipk_[A-Za-z0-9_\-.]+", "ipk_***", str(j.get("message") or ""))[:300]       # kľúč sa neukáže, ani keby ho služba zopakovala v texte chyby
    if 300 <= status < 400:
        host = urllib.parse.urlparse(headers.get("Location") or headers.get("location") or "").hostname or "?"
        msg = f"iPoštár presmeroval požiadavku na adresu {host} - program ju nenasledoval, aby kľúč neodišiel na cudzí server"
    elif status == 401:
        msg = "iPoštár odmietol API kľúč - skontroluj ho v zákazníckej zóne iPoštár"
    elif status == 402:
        msg = "Na účte iPoštár nie je dosť kreditu na odoslanie"
    elif status == 403 and code == "NOT_AUTHORIZED_PARTICIPANT":
        msg = "Dodávateľ z faktúry nie je na tomto účte iPoštár oprávneným odosielateľom - skontroluj DIČ firmy a jej registráciu v iPoštár"
    elif status == 403 and code == "NO_SEND_PLAN":
        msg = "Účet iPoštár nemá balík na odosielanie faktúr"
    elif status == 422:
        issues = [i for i in (j.get("issues") or []) if isinstance(i, dict)]
        fatal = [i for i in issues if i.get("flag") != "warning"] or issues
        msg = "iPoštár faktúru neprijal, kontrola našla chyby: " + "; ".join(f"{i.get('ruleId') or ''} {i.get('message') or ''}".strip() for i in fatal[:5]) if fatal else "iPoštár faktúru neprijal: kontrola neprešla"
    elif status == 429:
        msg = f"iPoštár obmedzil počet požiadaviek - skús to o {headers.get('Retry-After') or 'chvíľu'} s"
    elif status == 503:
        msg = "Kontrola faktúr v iPoštár je dočasne nedostupná - skús to neskôr"
    else:
        msg = f"iPoštár vrátil chybu {status}" + (f" ({code})" if code else "") + (f": {detail}" if detail else "")
    return PostarError(msg, status, code, j)


def call(l: dict, method: str, path: str, what: str, ok: tuple = (200,), **kw):
    """Volanie, ktorého odpoveďou je JSON. what = čo sa robí, do hlášky pri odpovedi, ktorej program nerozumie."""
    if not l or not l.get("api_key"):
        raise PostarError("Prepojenie na iPoštár nie je nastavené (Nastavenia - Integrácie)", 400)
    status, headers, body = request(l, method, path, **kw)
    if status not in ok:
        raise _fail(status, headers, body)
    try:
        return json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise _odd(what, body)


def account(l: dict) -> dict:
    """Profil účtu {name, sandbox}. Platí len odpoveď, z ktorej je jasné, čí je účet a či je skúšobný alebo ostrý."""
    r = call(l, "GET", "/account", "overenie kľúča")
    name = next((r[k] for k in ("name", "companyName", "company", "email") if isinstance(r.get(k), str) and r[k].strip()), None) if isinstance(r, dict) else None
    if not name or not isinstance(r.get("sandbox"), bool):
        raise _odd("overenie kľúča", r)
    return {"name": name.strip()[:200], "sandbox": r["sandbox"]}


def participant(l: dict, ident: str) -> dict:
    """Je príjemca v sieti Peppol a prijíma faktúry? ident = Peppol ID (0245:DIČ) alebo slovenské DIČ."""
    r = call(l, "GET", "/participants/" + urllib.parse.quote(ident, safe=":"), "overenie príjemcu")
    if not isinstance(r, dict) or not isinstance(r.get("registered"), bool) or not isinstance(r.get("receivesInvoices", True), bool):
        raise _odd("overenie príjemcu", r)
    return r


def send(l: dict, xml: bytes, idem: str) -> dict:
    """Pošle UBL faktúru. Vráti {id, status, sandbox, duplicate}. Odpoveď 409 (číslo už poštár má) platí ako odoslaná, len ak v nej služba
    vráti kľúč požiadavky tejto faktúry (idem) - číslo samo nestačí, na spoločnom účte ho môže mať faktúra inej firmy."""
    try:
        r = call(l, "POST", "/invoices", "odoslanie faktúry", ok=(200, 201, 202), data=xml, headers={"Content-Type": "application/xml", "Idempotency-Key": idem})
    except PostarError as e:
        if e.status == 409 and e.code == "DUPLICATE_INVOICE_REF":
            if e.body.get("id") and idem in [v for v in e.body.values() if isinstance(v, str)]:
                return {"id": e.body["id"], "status": None, "sandbox": None, "duplicate": True}
            raise PostarError(f"iPoštár už má faktúru s týmto číslom (u poštára označenie {str(e.body.get('id') or '?')[:80]}) a z odpovede sa nedá zistiť, či je to táto faktúra. V programe ostáva "
                              "neodoslaná. Pozri zákaznícku zónu iPoštár: ak tam faktúra je, znova ju neposielaj; ak číslo patrí inej faktúre, táto odberateľovi neprišla", 409, e.code, e.body)
        if e.code == NO_ANSWER:
            raise PostarError(f"Nie je isté, či iPoštár faktúru prijal ({e}). Pozri zákaznícku zónu iPoštár, až potom ju skús odoslať znova", None, NO_ANSWER)
        if e.code != UNKNOWN:
            raise
        r = {}
    if not isinstance(r, dict) or isinstance(r.get("id"), bool) or not isinstance(r.get("id"), (str, int)) or not r["id"]:
        raise PostarError("iPoštár faktúru prijal, ale nevrátil jej identifikátor - stav pozri v zákazníckej zóne iPoštár", None, UNKNOWN)
    return {"id": r["id"], "status": str(r.get("status") or "QUEUED"), "sandbox": r["sandbox"] if isinstance(r.get("sandbox"), bool) else None, "duplicate": False}


def sent_status(l: dict, remote_id) -> dict:
    r = call(l, "GET", f"/invoices/{urllib.parse.quote(str(remote_id), safe='')}", "stav odoslanej faktúry")
    if not isinstance(r, dict) or not isinstance(r.get("status"), str) or not r["status"].strip():
        raise _odd("stav odoslanej faktúry", r)
    txt = lambda x: None if x in (None, "") else str(x)[:500]
    st = "REJECTED" if str(r.get("mls_status") or "").upper() in ("REJECTED", "RE") else r["status"].strip().upper()
    return {"status": st, "error": txt(r.get("error")) or txt(r.get("mls_reason")), "mls_status": txt(r.get("mls_status"))}


def inbox_ids(l: dict, since: str | None, pages: int = 100) -> list[str]:
    """Identifikátory doručených dokladov od dátumu since (RRRR-MM-DD), od najstaršieho. Zoznam môže byť documents[] aj items[].
    Odpoveď bez známeho zoznamu, položka bez identifikátora, stránkovanie iné než hasMore + nextCursor alebo súčet vyšší než prečítaný
    počet je chyba: tichý výpadok by vyzeral ako "nič nové"."""
    what, out, cursor, total, used = "zoznam doručených dokladov", [], None, 0, set()
    for _ in range(pages):
        r = call(l, "GET", "/inbox", what, params={"from": since, "limit": 200, "cursor": cursor})
        key = None if not isinstance(r, dict) else next((k for k in ("documents", "items", "data") if isinstance(r.get(k), list)), None)
        if key is None and not isinstance(r, list):
            raise _odd(what, r)
        for x in r if key is None else r[key]:
            i = x.get("id") if isinstance(x, dict) else None
            if isinstance(i, bool) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:\-]{0,99}", str(i if i is not None else "")):
                raise _odd(what, x)
            out.append(str(i))
        if key is None:
            if len(r) >= 200:           # plná strana a nikde, či je ďalšia
                raise _odd(what, r)
            break
        more, cursor = r.get("hasMore"), r.get("nextCursor")
        rest = [(k, v) for k, v in r.items() if k not in (key, "hasMore", "nextCursor") and not isinstance(v, dict)]
        rest += [(k, v) for d in r.values() if isinstance(d, dict) for k, v in d.items()]          # stránkovanie môže byť aj vnorené (meta, pagination)
        strange = [k for k, v in rest if re.search(r"more|cursor|next|page|offset", k, re.I) and not re.search(r"size|limit|per", k, re.I) and (v is True or v not in (None, False, "", 0, 1))]
        if strange or more not in (None, False, True) or (more and not cursor) or (cursor and more is None) or (more is None and len(r[key]) >= 200):
            raise _odd(what, r)
        total = max([total, *(v for k, v in rest if k in ("total", "totalCount", "total_count") and isinstance(v, int))])
        if not more:
            break
        if str(cursor) in used:
            raise _odd(what, r)
        used.add(str(cursor))
    else:
        raise PostarError(f"Zoznam doručených dokladov v iPoštár sa nedal prečítať celý - má viac ako {pages} strán", None, UNKNOWN)
    if total > len(out):
        raise PostarError(f"Zoznam doručených dokladov v iPoštár sa nedal prečítať celý: služba uvádza {total} dokladov, prečítalo sa {len(out)}", None, UNKNOWN)
    return sorted(dict.fromkeys(out), key=lambda x: (len(x), x))


def inbox_xml(l: dict, remote_id: str, silent: bool = True) -> bytes:
    status, headers, body = request(l, "GET", f"/inbox/{urllib.parse.quote(str(remote_id), safe='')}/xml", params={"silentDownload": "true"} if silent else None,
                                    headers={"Accept": "application/xml"})
    if status != 200:
        raise _fail(status, headers, body)
    return body


def peppol_id(partner: dict) -> str | None:
    """Adresa príjemcu v sieti: uložené Peppol ID partnera, inak 0245 a DIČ slovenského partnera."""
    pid = (partner.get("peppol_id") or "").strip()
    if pid:
        return pid
    dic = re.sub(r"\D", "", partner.get("dic") or "") or re.sub(r"\D", "", (partner.get("ic_dph") or "") if (partner.get("ic_dph") or "").upper().startswith("SK") else "")
    return f"0245:{dic}" if len(dic) == 10 and (partner.get("country") or "SK").upper() == "SK" else None
