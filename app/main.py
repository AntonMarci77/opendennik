"""REST API + webové rozhranie. Dokumentácia API: /docs (OpenAPI).

Všetko, čo vie rozhranie, vie aj API - rozhranie je len jeho klient. Integrácie
(Doklado, banka, digitálny poštár, AI) sa pripájajú kľúčom X-API-Key; kľúč s rolou
"draft" smie doklady len vkladať a navrhovať, nie účtovať.
"""
from __future__ import annotations

import asyncio
import os
import contextlib
import csv
import contextvars
import datetime as dt
import io
import hashlib
import json
import sqlite3
import mimetypes
import re
import secrets
import urllib.parse
import zlib
from pathlib import Path

from fastapi import Body, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.concurrency import run_in_threadpool

from . import travel
from . import periodic
from . import ozn4311
from . import billing, ipostar, mailer
from . import jobs, digest
from . import mailbox, rules, fsiban, activity, limits, offices
from . import terms
from . import bankrows, cars, docview, providers, suggest, unclear
from . import ai, assets, auth, backup, bank, chart, checks, client as clientview, client_report, db, dividends, dmv, efiling, engine, intake, notes as notesmod, reader, fx, taxpay, exports, forms_pdf, imports, invoicing, ledger, odoo, opening, payroll, peppol, refund, registers, reports_pdf, schedules, seed, statements, taxacct, vat, vehicles

STATIC = Path(__file__).parent / "static"


@contextlib.asynccontextmanager
async def _lifespan(_: FastAPI):
    db.init()
    seed.seed_static()
    n = unclear.migrate()           # návrhy na 395 zo staršej verzie idú na 378.999 a 379.999
    if n:
        print(f"Nevyjasnené riadky: {n} návrhov z účtu 395 presunutých na 378.999 a 379.999")
    task = asyncio.create_task(_backup_loop())
    # čítanie nahratých dokladov na pozadí; DENNIK_AI_QUEUE=off ho vypne (testy čítajú cez /read?wait=1)
    reading = asyncio.create_task(intake.worker(_write_lock, _store_file)) if os.environ.get("DENNIK_AI_QUEUE") != "off" else None
    night = asyncio.create_task(_jobs_loop())
    post = asyncio.create_task(_mail_loop())
    yield
    task.cancel()
    night.cancel()
    post.cancel()
    if reading:
        reading.cancel()


async def _backup_loop():
    """Automatická záloha pri štarte a potom každú hodinu, ak je posledná staršia ako deň a údaje sa zmenili.
    Beží mimo požiadaviek; chyba zálohy program nezastaví, ukáže sa v Nastaveniach ako stará posledná záloha."""
    while True:
        try:
            await asyncio.to_thread(backup.auto)
        except Exception as e:      # noqa: BLE001 - záloha nesmie zhodiť program
            print(f"Automatická záloha zlyhala: {e}")
        await asyncio.sleep(3600)



async def _jobs_run(names: list[str] | None = None, who: str = "program") -> dict:
    """Beh nočných úloh mimo požiadaviek: číta cez vlastné spojenie, vonkajšie volania nedržia zámok zápisov, zapisuje v blokoch db.writing()."""
    with db.reading(whole=False):
        return await run_in_threadpool(jobs.run, names, who)


async def _jobs_loop():
    """Každých päť minút pozrie, či niektorej úlohe prišiel čas (jobs.due). Chyba behu program nezastaví - ostane v job_runs alebo vo výpise."""
    await asyncio.sleep(60)
    while True:
        try:
            with db.reading():
                todo = jobs.due()
            if todo:
                await _jobs_run(todo)
        except Exception as e:      # noqa: BLE001 - nočná úloha nesmie zhodiť program
            print(f"Nočné úlohy zlyhali: {e}")
        await asyncio.sleep(300)


async def _mail_loop():
    """Schránka na príjem dokladov (app/mailbox.py): každých DENNIK_INBOX_EVERY minút (v režime servera 15) prevezme nové správy.
    Beží mimo požiadaviek ako nočné úlohy; chyba schránky program nezastaví, ostane v stave schránky (Nastavenia - Kancelária)."""
    await asyncio.sleep(90)
    while True:
        every = mailbox.config()["every"]
        try:
            if every and mailbox.configured():
                with db.reading(whole=False):
                    await run_in_threadpool(mailbox.fetch, _mail_put)
        except Exception as e:      # noqa: BLE001
            print(f"Príjem dokladov e-mailom zlyhal: {e}")
        await asyncio.sleep(60 * (every or 15))


def _build_id() -> str:
    import hashlib
    h = hashlib.sha1()
    root = Path(__file__).parent
    for f in sorted([*root.glob("*.py"), *(f for f in (root / "static").rglob("*") if f.is_file())]):
        h.update(f.name.encode() + f.read_bytes())
    return h.hexdigest()[:10]


BUILD = _build_id()
STARTED = dt.datetime.now().isoformat(timespec="seconds")

# Dokumentácia API je vlastná stránka bez cudzieho kódu (docs_page). Swagger z CDN by bežal na adrese programu s právami prihláseného správcu
# (v režime jedného používateľa s právom na všetko), preto sa načíta len na výslovné želanie: DENNIK_DOCS=swagger.
_SWAGGER = os.environ.get("DENNIK_DOCS", "").strip().lower() == "swagger"
app = FastAPI(title="OpenDenník - účtovný systém", version="0.3.0", lifespan=_lifespan, docs_url="/docs" if _SWAGGER else None, redoc_url=None,
              description="Denník ako jadro; DPH, KV, SV, OSS, hlavná kniha, závierka, DPPO, zmluvy s kalendárom, Peppol.")


_write_lock = db.write_lock

# Nahrávanie: jeden súbor najviac UPLOAD_MB, prílohy jednej firmy spolu najviac QUOTA_MB (od 80 % upozornenie správcovi).
# Hodnoty sa dajú zmeniť v prostredí (DENNIK_UPLOAD_MB, DENNIK_QUOTA_MB); BODY_MB je strop pre ostatné požiadavky (importy).
UPLOAD_MB, QUOTA_MB, BODY_MB = int(os.environ.get("DENNIK_UPLOAD_MB") or 25), int(os.environ.get("DENNIK_QUOTA_MB") or 2048), 100
_UPLOAD_PATH = re.compile(r"/c/\d+/(inbox|client/inbox)\b")
_usage: dict[int, tuple[float, int]] = {}


def _too_big(size: int) -> str:
    return f"Súbor má {size / 2 ** 20:.0f} MB - jeden súbor smie mať najviac {UPLOAD_MB} MB. Rozdeľ ho alebo zmenši (sken s nižším rozlíšením)"


def _used(cid: int, fresh: bool = False) -> int:
    """Koľko bajtov zaberajú prílohy firmy. Počíta sa z priečinka firmy, výsledok sa drží 10 minút."""
    import time
    t = _usage.get(cid)
    if t and not fresh and time.time() - t[0] < 600:
        return t[1]
    root = db.FILES_DIR / str(cid)
    n = sum(f.stat().st_size for f in root.rglob("*") if f.is_file()) if root.is_dir() else 0
    _usage[cid] = (time.time(), n)
    return n


def _storage(cid: int) -> dict | None:
    """Stav miesta firmy pre prehľad Moje firmy: vráti sa len od 80 % limitu."""
    pct = round(100 * _used(cid) / (QUOTA_MB * 2 ** 20))
    return {"pct": pct, "used_mb": round(_used(cid) / 2 ** 20), "quota_mb": QUOTA_MB} if pct >= 80 else None


def _quota(cid: int, c: dict, size: int, inside: int = 0) -> None:
    """Pred uložením nahratého súboru: jeden súbor do UPLOAD_MB, firma spolu do QUOTA_MB. Pri prekročení 80 % dostanú správcovia
    e-mail (ak program posiela poštu) a riadok v histórii, najviac raz za 7 dní na firmu."""
    import time
    if size > UPLOAD_MB * 2 ** 20:
        raise HTTPException(413, _too_big(size))
    size += inside                      # obsah archívu: do limitu firmy sa ráta to, čo sa naozaj uloží
    quota = QUOTA_MB * 2 ** 20
    if _used(cid) + size > quota and _used(cid, fresh=True) + size > quota:
        raise HTTPException(413, f"Miesto na prílohy firmy {c['name']} je plné ({QUOTA_MB} MB) - súbor sa neuložil. Povedz to účtovníkovi alebo správcovi programu")
    used = _used(cid) + size
    _usage[cid] = (time.time(), used)
    if used >= 0.8 * quota and not db.one("SELECT 1 AS x FROM audit WHERE action='quota-warning' AND company_id=? AND ts > datetime('now', '-7 days')", (cid,)):
        pct = round(100 * used / quota)
        db.audit("program", cid, "quota-warning", "company", cid, {"pct": pct, "used_mb": round(used / 2 ** 20), "quota_mb": QUOTA_MB})
        for u in db.q("SELECT email FROM users WHERE admin=1 AND active=1 AND email IS NOT NULL AND email<>''"):
            mailer.send(u["email"], f"Miesto na prílohy: {c['name']} {pct} % / Attachment storage {pct} %",
                        f"Firma {c['name']} má obsadených {pct} % miesta na prílohy ({round(used / 2 ** 20)} z {QUOTA_MB} MB). Po zaplnení sa ďalšie súbory "
                        "neuložia. Zmažte nepotrebné doklady s prílohami alebo zvýšte limit v nastavení servera (DENNIK_QUOTA_MB).\n\n--\n\n"
                        f"The company {c['name']} uses {pct} % of its attachment storage ({round(used / 2 ** 20)} of {QUOTA_MB} MB). When it is full, "
                        "further files are refused. Delete documents with attachments that are not needed or raise the limit in the server settings (DENNIK_QUOTA_MB).\n")


# Content-Security-Policy. Stránka programu smie spúšťať len skripty z vlastnej adresy a jeden vložený skript s číslom
# platným pre jednu odpoveď (nonce); vložený <style> nesmie nič, atribút style áno (h() a index.html ním nastavujú rozmery).
# Staršie prehliadače, ktoré nepoznajú style-src-elem / style-src-attr, sa riadia riadkom style-src. Dokumentácia API je vlastná
# stránka s rovnakými pravidlami, len Swagger (DENNIK_DOCS=swagger) z CDN má voľnejšie; príloha dokladu si nesie svoje prísnejšie (sandbox).
_CSP_PAGE = ("default-src 'self'; script-src 'self'{nonce}; style-src 'self' 'unsafe-inline'; style-src-elem 'self'; style-src-attr 'unsafe-inline'; "
             "img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'self'")
_CSP_DOCS = ("default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com; "
             "img-src 'self' data: https://fastapi.tiangolo.com https://cdn.redoc.ly; font-src 'self' https://fonts.gstatic.com; connect-src 'self'; worker-src blob:; "
             "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'self'")
_DOCS_PATHS = ("/docs", "/docs/oauth2-redirect") if _SWAGGER else ()


def _csp_mode() -> str:
    """DENNIK_CSP: nič alebo on = zapnuté; report = prehliadač porušenie len hlási do konzoly a nič neblokuje; off = bez hlavičky."""
    m = os.environ.get("DENNIK_CSP", "").strip().lower()
    return m if m in ("on", "report", "off") else "on"


def _csp_set(resp, policy: str):
    """Hlavičku nastaví len tam, kde ju odpoveď ešte nemá (príloha dokladu, stránka s vlastným nonce)."""
    mode = _csp_mode()
    if mode != "off" and "content-security-policy" not in resp.headers and "content-security-policy-report-only" not in resp.headers:
        resp.headers["Content-Security-Policy" if mode == "on" else "Content-Security-Policy-Report-Only"] = policy
    return resp


def _server_headers(resp, path: str = ""):
    """Prehliadač nesmie hádať typ súboru, vložiť stránku ani odpoveď do cudzej stránky ani posielať adresu ďalej; v režime servera ju smie
    pýtať len cez HTTPS. Prílohu v paneli ukazuje rám z tej istej adresy, preto SAMEORIGIN."""
    if auth.server():
        resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    resp.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
    return _csp_set(resp, _CSP_DOCS if path in _DOCS_PATHS else _CSP_PAGE.format(nonce=""))


def _no_store(request: Request, resp):
    """Odpovede API nesú údaje firiem a osôb: prehliadač ani nič po ceste si ich nemá odkladať (spoločný počítač, tlačidlo Späť po odhlásení)."""
    if request.url.path.startswith("/api/"):
        resp.headers["X-Restored"] = db.restore_mark()          # značka poslednej obnovy zo zálohy, prehliadač ju posiela so zápismi
        if auth.server():
            resp.headers.setdefault("Cache-Control", "no-store")
    return resp


_LOOPBACK = ("localhost", "127.0.0.1", "[::1]")


def _netloc_name(netloc: str) -> str:
    """Meno počítača z hlavičky Host alebo z adresy, bez portu: localhost:8765 -> localhost, [::1]:8765 -> [::1]."""
    n = netloc.strip().lower()
    return n[:n.find("]") + 1] if n.startswith("[") else n.split(":")[0]


def _foreign(request: Request) -> str | None:
    """Požiadavka, ktorú do programu poslala cudzia webová stránka cez prehliadač používateľa. Vráti dôvod odmietnutia, inak None.
    1. Režim jedného používateľa nemá prihlásenie: miestny počítač smie všetko. Cudzia stránka, ktorej meno sa po načítaní preloží na 127.0.0.1
       (DNS rebinding), a verejný tunel na tento port by preto videli celé účtovníctvo. Program odpovedá len na meno tohto počítača.
    2. Zápis z inej stránky (Origin, Sec-Fetch-Site) sa odmietne v každom režime. Kľúč API sa posiela v hlavičke, ktorú cudzia stránka nepozná."""
    if request.headers.get("x-api-key"):
        return None
    host = request.headers.get("host") or ""
    if not auth.enabled() and _netloc_name(host) not in _LOOPBACK and not (request.client and request.client.host == "testclient"):
        return "Bez prihlasovania program odpovedá len na adrese http://localhost - otvor ho na počítači, na ktorom beží"
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return None
    origin = request.headers.get("origin")
    if origin is not None:
        o = urllib.parse.urlsplit(origin).netloc.lower()
        if not o or o not in (host.lower(), urllib.parse.urlsplit(mailer.base_url()).netloc.lower()):
            return "Zápis z inej stránky program odmietol"
    elif request.headers.get("sec-fetch-site") in ("cross-site", "same-site"):
        return "Zápis z inej stránky program odmietol"
    return None


@app.middleware("http")
async def _transaction(request: Request, call_next):
    """Každá zapisujúca požiadavka je jedna transakcia: úspech = commit, chyba = rollback. Zápisy idú po jednom.
    Každá odpoveď nesie X-Build - stránka podľa neho spozná, že jej odpovedá iná (staršia) spustená inštancia."""
    with db.reading():
        bad = _foreign(request)
    if bad:
        return _server_headers(Response(json.dumps({"detail": bad}, ensure_ascii=False), status_code=403, media_type="application/json", headers={"X-Build": BUILD}))
    if request.method in ("GET", "HEAD", "OPTIONS"):
        with db.reading():
            closed = request.url.path in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect") and auth.enabled() and not auth.user_of(request.cookies.get(auth.COOKIE))
        if closed:
            return _server_headers(Response(json.dumps({"detail": "Prihlás sa"}, ensure_ascii=False), status_code=401, media_type="application/json"))
        with db.reading():                 # vlastné spojenie len na čítanie, celá odpoveď z jedného potvrdeného stavu
            resp = await call_next(request)
        resp.headers["X-Build"] = BUILD
        return _no_store(request, _server_headers(resp, request.url.path))
    # telo požiadavky sa načíta pred zámkom zápisov: pomalé nahrávanie veľkého súboru tak nedrží ostatných
    size = request.headers.get("content-length")
    if size and size.isdigit() and int(size) > (UPLOAD_MB if _UPLOAD_PATH.search(request.url.path) else BODY_MB) * 2 ** 20:
        return _server_headers(Response(json.dumps({"detail": _too_big(int(size))}, ensure_ascii=False), status_code=413, media_type="application/json"))
    if stop := await _body_guard(request):
        return stop
    _go_on.set(request.headers.get("x-go-on") == "1")
    if (seen := request.headers.get("x-restored")) and seen != db.restore_mark():
        return _no_store(request, _server_headers(_restored()))
    if request.url.path in (P + "/login", P + "/me/password") and (stop := await _password_ahead(request)):
        return stop
    if any(m == request.method and p.fullmatch(request.url.path) for m, p in FREE):
        async with _free_slots:
            with db.reading(whole=False):
                resp = await call_next(request)
        resp.headers["X-Build"] = BUILD
        return _no_store(request, _server_headers(resp))
    if wants := _currencies(request.url.path, await request.body()):
        with db.reading(whole=False):
            await run_in_threadpool(_rates_ahead, request.url.path, wants)
    # Kto sa nedočká zámku do LOCK_WAIT, dostane jasnú odpoveď skôr, než prehliadač po 30 s prestane čakať: nič sa nezapísalo.
    try:
        await asyncio.wait_for(_write_lock.acquire(), LOCK_WAIT)
    except TimeoutError:
        return _no_store(request, _server_headers(Response(json.dumps({"detail": "Program práve dokončuje dlhšiu operáciu iného používateľa - nič sa neuložilo, skús to o chvíľu znova"}, ensure_ascii=False),
                                                           status_code=503, media_type="application/json", headers={"X-Build": BUILD})))
    try:
        if seen and seen != db.restore_mark():              # obnova prebehla, kým požiadavka čakala na zámok
            return _no_store(request, _server_headers(_restored()))
        key = (request.headers.get("x-req-id") or "")[:64] if request.url.path.startswith((P + "/c/", P + "/companies", P + "/demo")) else ""
        if key and (first := _answered(request, key)):
            first.headers["X-Build"] = BUILD
            return _no_store(request, _server_headers(first))
        try:
            resp = await call_next(request)
            if key and resp.status_code < 400:
                resp = await _answer(request, key, resp)
        except Exception:
            db.rollback()
            raise
        if resp.status_code >= 400:
            db.rollback()
        else:
            tok = request.cookies.get(auth.COOKIE)          # úspešný zápis prihláseného predĺži jeho reláciu (najviac raz za deň)
            sets = any(v.startswith(auth.COOKIE + "=") for k, v in resp.headers.items() if k.lower() == "set-cookie")      # prihlásenie a odhlásenie si cookie riadia samy
            if tok and not sets and auth.extend_session(tok):
                _cookie(request, resp, auth.COOKIE, tok, auth.SESSION_DAYS * 86400)
            db.commit()
        resp.headers["X-Build"] = BUILD
        return _no_store(request, _server_headers(resp))
    finally:
        _write_lock.release()


ANON_KB, ANON_WAIT, BODY_WAIT = 64, 20.0, 600.0         # prihlasovacie cesty: kB a sekundy; prihlásený nahráva aj cez pomalú linku
_ANON = re.compile(r"/api/v1/(login(/code)?|password/(forgot|reset)|logout)")


async def _body_guard(request: Request) -> Response | None:
    """Telo požiadavky sa v režime servera číta do pamäte až po overení, kto ju posiela: bez relácie alebo kľúča API odpovie 401 a nečíta nič, cesty prihlásenia
    majú strop ANON_KB. Strop platí aj pre telo bez Content-Length (chunked) a celé telo musí prísť do ANON_WAIT, prihlásenému do BODY_WAIT sekúnd."""
    say = lambda code, text: _no_store(request, _server_headers(Response(json.dumps({"detail": text}, ensure_ascii=False), status_code=code, media_type="application/json",
                                                                         headers={"X-Build": BUILD, "Connection": "close"})))
    wait, path, cap = BODY_WAIT, request.url.path, (UPLOAD_MB if _UPLOAD_PATH.search(request.url.path) else BODY_MB) * 2 ** 20
    if auth.server():
        if _ANON.fullmatch(path):
            cap, wait = ANON_KB * 1024, ANON_WAIT
        else:
            key = request.headers.get("x-api-key")
            with db.reading():
                known = db.one("SELECT 1 AS x FROM api_keys WHERE key=?", (key,)) if key else auth.user_of(request.cookies.get(auth.COOKIE))
            if not known:
                return say(401, "Neplatný API kľúč" if key else "Prihlás sa")
    size = request.headers.get("content-length") or ""
    if size.isdigit() and int(size) > cap:
        return say(413, "Požiadavka je priveľká")
    parts, got = [], 0
    try:
        async with asyncio.timeout(wait if auth.server() else None):
            async for chunk in request.stream():
                got += len(chunk)
                if got > cap:
                    return say(413, "Požiadavka je priveľká")
                parts.append(chunk)
    except TimeoutError:
        return say(408, "Požiadavka neprišla celá včas - skús to znova")
    request._body = b"".join(parts)
    return None


LOCK_WAIT = 20.0


def _restored() -> Response:
    return Response(json.dumps({"detail": db.RESTORED}, ensure_ascii=False), status_code=409, media_type="application/json", headers={"X-Build": BUILD})


def _who(request: Request) -> int:
    return (auth.user_of(request.cookies.get(auth.COOKIE)) or {}).get("id") or 0 if auth.enabled() else 0


def _answered(request: Request, key: str) -> Response | None:
    """Prehliadač posiela s každým zápisom náhodný kľúč (X-Req-Id); keď sa odpoveď stratí a používateľ stlačí to isté tlačidlo s tým istým obsahom, pošle
    ten istý kľúč. Zápis, ktorý už prebehol, sa nezopakuje a vráti sa jeho prvá odpoveď. Kľúč platí len pre toho istého používateľa a cestu."""
    r = db.one("SELECT * FROM saved_answers WHERE key=?", (key,))
    if not r or r["user_id"] != _who(request) or r["path"] != f"{request.method} {request.url.path}" or auth.enabled() and not r["user_id"]:
        return None
    return Response(zlib.decompress(r["body"]), status_code=r["status"], media_type="application/json", headers={"X-Repeated": "1"})


async def _answer(request: Request, key: str, resp):
    """Odloží odpoveď úspešného zápisu v jeho transakcii. Otázka (needs_confirm) nič nezapísala a nesmie sa zopakovať namiesto potvrdeného zápisu."""
    if not (resp.headers.get("content-type") or "").startswith("application/json"):
        return resp
    body = b"".join([x if isinstance(x, bytes) else x.encode() async for x in resp.body_iterator])
    out = Response(body, status_code=resp.status_code)
    out.raw_headers = [(k, v) for k, v in resp.headers.raw if k != b"content-length"] + [(b"content-length", str(len(body)).encode())]
    if b'"needs_confirm"' not in body[:2000] and len(body) < 2 ** 20:
        db.run("DELETE FROM saved_answers WHERE at < datetime('now', '-1 day')")
        db.run("INSERT OR REPLACE INTO saved_answers(key, user_id, path, status, body) VALUES (?,?,?,?,?)", (key, _who(request), f"{request.method} {request.url.path}", resp.status_code, zlib.compress(body)))
    return out


# Požiadavky, ktoré čakajú na vonkajšiu službu (VIES, poštový server, model, iPoštár, Odoo) alebo dlho robia niečo mimo databázy (záloha): bežia mimo zámku
# zápisov. Čítajú cez vlastné spojenie posledný potvrdený stav a zapisujú len v krátkych blokoch db.writing(). Najviac osem naraz, aby visiaca
# služba nezabrala všetky pracovné vlákna.
FREE = [(m, re.compile("/api/v1" + p)) for m, p in (
    ("POST", r"/c/\d+/partners/\d+/vies"), ("POST", r"/mail/test"), ("POST", r"/ai/test"), ("POST", r"/c/\d+/documents/\d+/read"), ("POST", r"/c/\d+/documents/\d+/propose"), ("PUT", r"/c/\d+/ipostar"),
    ("POST", r"/c/\d+/ipostar/take/[^/]+"), ("POST", r"/c/\d+/documents/\d+/ipostar(/status)?"), ("PUT", r"/c/\d+/odoo"), ("POST", r"/c/\d+/odoo/pull"), ("PUT", r"/c/\d+/billing/\w+"), ("POST", r"/c/\d+/billing/\w+/pull"), ("POST", r"/backups"),
    ("POST", r"/jobs/run"), ("POST", r"/mailbox/fetch"), ("POST", r"/mailbox/clean"), ("POST", r"/fs-iban/update"),
    ("POST", r"/c/\d+/client-report/send"))]         # spustenie nočných úloh samo nič nezapisuje; pod zámkom by úloha na pozadí čakala na koniec vlastnej požiadavky
_free_slots = asyncio.Semaphore(8)


def _currencies(path: str, body: bytes) -> dict | None:
    """Zápis dokladu, faktúry alebo riadka denníka, ktorý môže potrebovať kurz ECB: vráti telo požiadavky, inak None."""
    if not re.fullmatch(r"/api/v1/c/\d+/(documents|invoices|entries)(/\d+)?", path) or len(body) > 2 ** 20:
        return None
    try:
        d = json.loads(body or b"{}")
    except ValueError:
        return None
    return d if isinstance(d, dict) else None


def _rates_ahead(path: str, d: dict) -> None:
    """Kurzy pre doklad v cudzej mene sa stiahnu pred zámkom zápisov: mena a dátum z tela požiadavky, pri zmene riadka z uloženého riadka, pri pokladničnom
    doklade a výpise podľa účtu. Čo tu nevyjde, stiahne alebo ohlási zápis sám."""
    try:
        cid = int(path.split("/")[4]); base = d.get("date_tax") or d.get("date_issue") or d.get("date"); out = []
        rows = [d, *(r for r in d.get("entries") or [] if isinstance(r, dict))]
        if m := re.search(r"/entries/(\d+)$", path):
            cur = db.one("SELECT currency, date FROM entries WHERE id=? AND company_id=?", (int(m[1]), cid)) or {}
            rows, base = [{"currency": cur.get("currency"), **d}], d.get("date") or cur.get("date")
        for r in rows:
            out.append((r.get("currency"), r.get("date") or base))
        money = d.get("money") if isinstance(d.get("money"), dict) else None
        if money:
            out += [(bank.currency_of(cid, str(money.get("account") or "")), (l or {}).get("date") or base) for l in money.get("lines") or [{}]]
        fx.ahead([(str(c).upper(), str(day)) for c, day in out if c and str(c).upper() != "EUR" and day])
    except (ValueError, TypeError, AttributeError):
        pass


_scrypt = asyncio.Semaphore(2)


async def _password_ahead(request: Request) -> Response | None:
    """Prihlásenie a zmena hesla: heslo sa overí pred zámkom zápisov (najviac dve naraz), aby hádanie hesiel nespomaľovalo ukladanie ostatných.
    Zámka po zlých heslách sa pozrie hneď a pod zámkom zápisov ju obsluha pozrie znova; tam sa aj zapíše pokus."""
    try:
        d = json.loads(await request.body())
        change = request.url.path.endswith("/me/password")
        pwd, new = str(d.get("old" if change else "password") or ""), str(d.get("new") or "") if change else ""
        who = str(d.get("login") or "").strip().lower()
    except (ValueError, AttributeError):
        return None                         # nečitateľné telo odmietne obsluha
    with db.reading():
        if change:
            me_ = auth.user_of(request.cookies.get(auth.COOKIE))
            if not me_:
                return None
            u = db.one("SELECT pwd FROM users WHERE id=?", (me_["id"],))
        elif _login_blocked(who[:60], _addr(request)):
            return _no_store(request, _server_headers(Response(json.dumps({"detail": LOGIN_WAIT}, ensure_ascii=False), status_code=429, media_type="application/json", headers={"X-Build": BUILD})))
        else:
            u = db.one("SELECT pwd FROM users WHERE login=? AND active=1", (who,))
    async with _scrypt:
        auth._ahead.set(await asyncio.to_thread(auth.ahead, pwd, u and u["pwd"], new))
    return None


@app.exception_handler(ValueError)
async def _value_error(_: Request, exc: ValueError):
    return Response(json.dumps({"detail": str(exc)}, ensure_ascii=False), status_code=400,
                    media_type="application/json")


@app.exception_handler(sqlite3.IntegrityError)
async def _locked(_: Request, exc: sqlite3.IntegrityError):
    db.rollback()
    msg = "Obdobie je zamknuté - riadky denníka s dátumom do dňa zámku sa nedajú pridať, meniť ani mazať (Nastavenia, Zamknuté do)" \
        if "OBDOBIE_ZAMKNUTE" in str(exc) else ledger.YEAR_CLOSED if "ROK_UZAVRETY" in str(exc) \
        else "Obdobie je zamknuté - mena, suma v mene a kurz riadka sa v ňom nemenia; partner a VS sa dajú zmeniť do uzavretia roka (Nastavenia, Zamknuté do)" if "MENA_ZAMKNUTA" in str(exc) \
        else vat.VAT_LOCKED if "DPH_UZAVRETE" in str(exc) else f"Zápis odmietla databáza: {exc}"
    return Response(json.dumps({"detail": msg}, ensure_ascii=False), status_code=400, media_type="application/json")


class Actor:
    """Kto volá: role full (smie účtovať), draft (len navrhuje), client, read alebo user (prihlásený bez firmy v ceste).
    user je prihlásený používateľ (inak None), urole jeho rola pri firme z cesty (admin, accountant, junior, owner, staff, readonly)."""
    def __init__(self, name: str, role: str, company_id: int | None = None, user: dict | None = None, urole: str | None = None):
        self.name, self.role, self.company_id, self.user, self.urole = name, role, company_id, user, urole


def actor(request: Request) -> Actor:
    key = request.headers.get("x-api-key")
    if key:
        k = db.one("SELECT * FROM api_keys WHERE key=?", (key,))
        if not k:
            raise HTTPException(401, "Neplatný API kľúč")
        return Actor(f"api:{k['name']}", k["role"], k["company_id"])
    if auth.enabled():                  # prihlasovanie je zapnuté: platí len prihlásený používateľ a jeho rola pri firme z cesty
        user = auth.user_of(request.cookies.get(auth.COOKIE))
        if not user:
            raise HTTPException(401, "Prihlás sa")
        if terms.active() and not terms.accepted(user["id"]):          # podmienky používania: bez potvrdenia aktuálnej verzie nejde nič okrem /me a potvrdenia
            raise HTTPException(403, terms.FIRST)
        cid = request.path_params.get("cid")
        if cid is None:
            return Actor(user["name"], "full" if user["admin"] else "user", None, user, "admin" if user["admin"] else None)
        urole = auth.role_for(user, int(cid))
        if not urole:
            raise HTTPException(403, "K tejto firme nemáš prístup")
        sub = request.url.path.split(f"/c/{cid}", 1)[-1]
        books = urole == "owner" and bool((db.one("SELECT client_books FROM companies WHERE id=?", (int(cid),)) or {}).get("client_books"))
        if not auth.allowed(urole, request.method, sub, books):
            raise HTTPException(403, "Na túto časť programu nemá tvoja rola oprávnenie")
        m = re.match(r"/(?:documents|invoices)/(\d+)", sub)
        if m and urole in ("owner", "staff"):          # klient vidí faktúry a doklady, nie výpisy, mzdy a interné doklady
            k = db.one("SELECT kind FROM documents WHERE id=? AND company_id=?", (int(m[1]), int(cid)))
            if k and k["kind"] not in auth.CLIENT_KINDS:
                raise HTTPException(404, "Doklad neexistuje")
        activity.seen(user["id"], int(cid), urole)          # čas práce na firme: počíta sa z požiadaviek, len ľuďom kancelárie a len kde je meranie zapnuté
        return Actor(user["name"], auth.INNER[urole], None, user, urole)
    host = request.client.host if request.client else ""
    if host in ("127.0.0.1", "::1", "localhost", "testclient"):       # režim jedného používateľa: miestny počítač, kým nie je založený žiadny používateľ
        return Actor(urllib.parse.unquote(request.headers.get("x-user") or "") or "účtovník", "full", None, None, "admin")
    raise HTTPException(401, "Mimo lokálneho počítača je potrebný X-API-Key")


def full(a: Actor = Depends(actor)) -> Actor:
    if a.role != "full":
        raise HTTPException(403, "Kľúč s rolou draft nesmie účtovať ani meniť zaúčtované údaje" if a.role == "draft" and not a.user
                            else "Na túto operáciu treba oprávnenie účtovníka alebo správcu")
    return a


def company(cid: int, request: Request, a: Actor = Depends(actor)) -> dict:
    if a.company_id and a.company_id != cid:
        raise HTTPException(403, "Kľúč nepatrí k tejto firme")
    c = db.one("SELECT * FROM companies WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "Firma neexistuje")
    # pracovný rok: c["year"] je rok obrazovky, z ktorej požiadavka prišla (hlavička X-Year, v odkazoch x_year), inak rok,
    # ktorý si používateľ pri firme zvolil, inak rok firmy (kľúče API, kolega bez voľby, režim jedného používateľa). Rok uložený pri firme je company_year.
    # Klient má vždy bežný kalendárny rok (auth.client_year), používateľ len na čítanie tiež, kým si nezvolí iný.
    c["company_year"] = c["year"]
    y = request.headers.get("x-year") or request.query_params.get("x_year")
    if y and not re.fullmatch(r"20\d\d", y):
        raise HTTPException(400, f"Neplatný pracovný rok: {y[:20]}")
    c["year"] = auth.client_year(cid) if a.role == "client" else int(y) if y else auth.year_of(a.user, cid) or (auth.client_year(cid) if a.role == "read" and a.user else c["year"])
    if request.method not in ("GET", "HEAD") and (request.headers.get("x-ver") or request.headers.get("x-doc-ver")):
        _seen_state(request, cid, a, c["year"])
    return c


class Stale(Exception):
    """Obrazovka, z ktorej prišla zmena, ukazuje starší stav: údaj medzitým zmenil who v čase at (UTC). me = bol to ten istý používateľ."""
    def __init__(self, who: str | None, at: str | None, me: bool):
        self.who, self.at, self.me = who, at, me


@app.exception_handler(Stale)
async def _stale(_: Request, exc: Stale):
    at = dt.datetime.fromisoformat(exc.at).replace(tzinfo=dt.timezone.utc).astimezone().strftime("%d.%m.%Y %H:%M") if exc.at else "?"
    text = f"Nič sa neuložilo: medzitým to zmenil(a) {exc.who or 'iný používateľ'} ({at}). Načítaj aktuálny stav a zmenu urob znova"
    return Response(json.dumps({"detail": text, "conflict": {"who": exc.who, "at": exc.at and exc.at.replace(" ", "T") + "Z", "me": exc.me}}, ensure_ascii=False), status_code=409, media_type="application/json")


VERSIONED = [(re.compile(p), t, o) for p, t, o in (
    (r"/partners/(\d+)", "partners", "partner"), (r"/(?:documents|invoices)/(\d+)(?:/.*)?", "documents", "document"), (r"/entries/(\d+)", "entries", "entry"),
    (r"/assets/(\d+)(?:/dispose)?", "assets", "asset"), (r"/vehicles/(\d+)", "vehicles", "vehicle"), (r"/trips/(\d+)(?:/.*)?", "trips", "trip"),
    (r"/schedules/(\d+)(?:/end)?", "schedules", "schedule"))]


def _seen_state(request: Request, cid: int, a: Actor, year: int) -> None:
    """Poistka proti prepísaniu cudzej zmeny: obrazovka posiela počítadlo zmien záznamu, ktorý ukazuje (hlavička X-Ver, pri riadku
    otvoreného dokladu aj X-Doc-Ver). Ak sa záznam odvtedy zmenil, nič sa nezapíše a odpoveď 409 povie, kto ho zmenil a kedy.
    Volá sa pod zámkom zápisov. Bez hlavičky (kľúče API, importy, staré záložky) sa nič nekontroluje."""
    sub = request.url.path.split(f"/c/{cid}", 1)[-1]
    want, doc_want = request.headers.get("x-ver"), request.headers.get("x-doc-ver")
    if sub == "/notes":
        r = db.one("SELECT updated_by, updated_at FROM notes WHERE company_id=? AND year=?", (cid, year)) or {}
        if want and want != (r.get("updated_at") or "0"):
            raise Stale("účtovník" if a.role == "client" else r.get("updated_by"), r.get("updated_at"), r.get("updated_by") == a.name)
        return
    t, obj, oid = ("companies", "company", cid) if sub == "" else next(((t, o, int(m[1])) for p, t, o in VERSIONED if (m := p.fullmatch(sub))), (None, None, None))
    if not t:
        return
    r = db.one(f"SELECT ver{', doc_id' if t == 'entries' else ''} FROM {t} WHERE id=?" + ("" if t == "companies" else " AND company_id=?"), (oid,) if t == "companies" else (oid, cid))
    if not r:
        return                              # zmazaný záznam ohlási obsluha
    if want and want != str(r["ver"] or 0):
        pass
    elif doc_want and r.get("doc_id") and doc_want != str((db.one("SELECT ver FROM documents WHERE id=?", (r["doc_id"],)) or {}).get("ver") or 0):
        obj, oid = "document", r["doc_id"]
    else:
        return
    rec = lambda cond, *args: db.one(f"SELECT id, actor, ts, action FROM audit WHERE company_id=? AND {cond} ORDER BY id DESC LIMIT 1", (cid, *args))
    last = rec("obj=? AND obj_id=?", obj, oid)
    if obj == "entry":                      # riadok sa mení aj so schválením alebo hlavičkou dokladu
        last = max((x for x in (last, rec("obj='document' AND obj_id=?", r["doc_id"])) if x), key=lambda x: x["id"], default=None)
    if obj == "document":                   # zmena dokladu je aj zmena, pribudnutie alebo zmazanie jeho riadka
        last = max((x for x in (last, rec("obj='entry' AND obj_id IN (SELECT id FROM entries WHERE doc_id=?)", oid),
                                rec("obj='entry' AND action='delete' AND json_extract(detail, '$.doc_id')=?", oid)) if x), key=lambda x: x["id"], default=None)
        new = db.one("SELECT created_by AS actor, created_at AS ts FROM entries WHERE doc_id=? ORDER BY id DESC LIMIT 1", (oid,))      # pridanie riadka v histórii nie je
        if new and new["ts"] and (not last or new["ts"] > last["ts"] or new["ts"] == last["ts"] and last["action"] == "create"):
            last = new
    who = (last or {}).get("actor")
    raise Stale("účtovník" if a.role == "client" and who != a.name else who, (last or {}).get("ts"), who == a.name)


def _shown(request: Request, a: Actor, cid: int, now: dict | None, audit_where: str = "", audit_args: tuple = ()) -> None:
    """Poistka pre nastavenia a evidencie, ktoré nemajú vlastné počítadlo zmien (účtový rozvrh, bankové účty, pokladnice, zámok obdobia,
    číselné rady, evidencia strát, minimálnej dane a transakcií závislých osôb): obrazovka pošle v hlavičke X-Seen hodnoty, ktoré pri
    zázname ukazovala (JSON; null = záznam podľa nej neexistuje). Ak sa medzitým zmenili, nič sa nezapíše a odpoveď 409 povie, kto a kedy
    (z histórie zmien, ak tam zmena je). Bez hlavičky sa nekontroluje nič - kľúče API a staré záložky idú ako doteraz."""
    raw = request.headers.get("x-seen") if request is not None else None
    if raw is None:
        return
    try:
        seen = json.loads(urllib.parse.unquote(raw))
    except ValueError:
        return

    def norm(v):
        if isinstance(v, str) and v.strip()[:1] in ("{", "["):
            try:
                v = json.loads(v)
            except ValueError:
                pass
        if isinstance(v, (dict, list)):
            return json.dumps(v, sort_keys=True, ensure_ascii=False)
        if isinstance(v, (bool, int, float)):
            return f"{float(v):.4f}"
        v = "" if v is None else str(v).strip()
        return f"{float(v):.4f}" if re.fullmatch(r"-?\d+(\.\d+)?", v) else v      # 45 a "45", 1 a true sú tá istá hodnota

    same = lambda db_value, shown: bool(db_value) == shown if isinstance(shown, bool) else norm(db_value) == norm(shown)      # zaškrtávacie pole: prázdne v databáze = nezaškrtnuté
    if seen is None and now is None:
        return
    if isinstance(seen, dict) and now is not None and all(same(now.get(k), v) for k, v in seen.items()):
        return
    last = db.one(f"SELECT actor, ts FROM audit WHERE company_id=? AND {audit_where} ORDER BY id DESC LIMIT 1", (cid, *audit_args)) if audit_where else None
    who = (last or {}).get("actor")
    raise Stale(who, (last or {}).get("ts"), who == a.name)


def _unposted_only(a: Actor, cid: int, doc_id: int | None = None, entry_id: int | None = None) -> None:
    """Rola full smie všetko. Rola draft (účtovník - len návrhy, kľúč stroja) smie meniť a mazať len nezaúčtované riadky
    a doklady. Ostatné roly nič."""
    if a.role == "full":
        return
    if a.role != "draft":
        raise HTTPException(403, "Na túto operáciu treba oprávnenie účtovníka alebo správcu")
    e = db.one("SELECT status, doc_id, created_by FROM entries WHERE id=? AND company_id=?", (entry_id, cid)) if entry_id else None
    doc_id = doc_id or (e or {}).get("doc_id")
    d = db.one("SELECT status, created_by FROM documents WHERE id=? AND company_id=?", (doc_id, cid)) if doc_id else None
    if (e and e["status"] == "posted") or (d and d["status"] == "posted"):
        raise HTTPException(403, "Zaúčtované údaje smie meniť len účtovník alebo správca")


def _system_doc(d: dict | None, rows: bool = False) -> None:
    """Uzávierkové doklady (uzavretie účtov a počiatočné stavy z uzávierky) vytvára a ruší len uzávierka roka.
    `rows`: ide o zmenu riadkov - doklad odpisov majetku má sumy z karty majetku, inak by sa karta a hlavná kniha rozišli."""
    if d and d.get("source") == "uzavierka":
        raise HTTPException(400, "Doklad uzávierky roka sa nemení ručne - zmeň údaje roka a uzávierku urob znova (Závierka a daň, Uzávierka roka, Zrušiť uzávierku)")
    if rows and d and d.get("source") == "asset":
        raise HTTPException(400, "Riadky dokladu odpisov sa nemenia ručne - sumy sú z karty majetku. Zmaž doklad, uprav kartu (Evidencie - Majetok) a odpisy zaúčtuj znova")


def _issued_row(cid: int, eid: int, change: dict | None) -> None:
    """Zaúčtovaný riadok vystavenej faktúry: suma sa v denníku nemení a riadok sa nemaže - faktúra (PDF, saldokonto, DPH) by prestala
    sedieť s účtovníctvom. Oprava ide cez formulár faktúry po vrátení dokladu do návrhu alebo dobropisom."""
    r = db.one("""SELECT e.*, d.number, d.kind, d.meta, p.name AS partner FROM entries e JOIN documents d ON d.id=e.doc_id LEFT JOIN partners p ON p.id=e.partner_id
                  WHERE e.id=? AND e.company_id=? AND e.status='posted' AND d.kind='FV'""", (eid, cid))
    if not r or not _issued(r):
        return
    if change is None:
        raise HTTPException(400, f"Riadok vystavenej faktúry {r['number']} sa z denníka nemaže - vráť doklad do návrhu a oprav faktúru vo formulári, alebo vystav dobropis")
    if "amount" in change and abs(ledger.to_num(change["amount"]) - r["amount"]) >= 0.005:
        raise HTTPException(400, f"Suma riadka vystavenej faktúry {r['number']} sa v denníku nemení - vráť doklad do návrhu a oprav faktúru vo formulári, alebo vystav dobropis")
    # čo je na faktúre alebo z nej ide do priznania, kontrolného výkazu a saldokonta: dátum, DPH, odberateľ, symbol, mena, účty 311, 324 a 343.
    # Účet výnosu, stredisko, zákazka, text a položky dane z príjmov sú vec účtovníka a menia sa ďalej.
    same = lambda k, v: (v if v not in ("", None) else None) == (r[k] if r[k] != "" else None)
    fixed = any(k in change and not same(k, change[k]) for k in ("date", "vat_code", "vat_part", "vat_period", "vat_base", "vat_country", "vat_rate", "ref", "ref_d", "currency", "fc_amount", "fx_rate", "partner_id"))
    fixed = fixed or "partner" in change and "partner_id" not in change and str(change["partner"] or "").strip().lower() != (r["partner"] or "").lower()
    side = lambda x: ledger.synth(x) in ("311", "324", "343")
    fixed = fixed or any(k in change and ledger.plain(change[k]) != r[k] and (side(r[k]) or side(ledger.plain(change[k]))) for k in ("md", "d"))
    if fixed:
        raise HTTPException(400, f"Dátum, DPH, odberateľ, VS, mena a účty 311, 324 a 343 vystavenej faktúry {r['number']} sa v denníku nemenia - vráť doklad do návrhu a oprav faktúru vo formulári, alebo vystav dobropis")


def _issued(d: dict) -> bool:
    """Faktúra vystavená v programe s číslom z radu (nie návrh s dočasným číslom)."""
    return d["kind"] == "FV" and bool(json.loads(d["meta"] or "{}").get("invoice")) and not invoicing.is_draft_number(d["kind"], d["number"])


SENT = ("EXISTS (SELECT 1 FROM ipostar_sent s WHERE s.company_id=d.company_id AND s.doc_id=d.id AND s.sandbox=0 AND coalesce(s.status, '') NOT IN ('FAILED', 'REJECTED'))")      # poštár ju prijal na ostrom účte a príjemca ju neodmietol
_go_on: contextvars.ContextVar[bool] = contextvars.ContextVar("go_on", default=False)      # používateľ potvrdil otázku AskFirst (hlavička X-Go-On)


class AskFirst(Exception):
    """Zmena, na ktorú sa program najprv opýta: 409 s otázkou v poli ask. Po súhlase pošle obrazovka tú istú požiadavku s hlavičkou X-Go-On: 1."""


@app.exception_handler(AskFirst)
async def _ask_first(_: Request, exc: AskFirst):
    return Response(json.dumps({"detail": str(exc), "ask": str(exc)}, ensure_ascii=False), status_code=409, media_type="application/json")


def _sent_guard(cid: int, did: int | None) -> None:
    """Faktúra, ktorú poštár prijal na ostrom účte, je u odberateľa: nemení sa, nevracia do návrhu ani nemaže nikomu, opravuje sa dobropisom.
    Zásielka zo skúšobného účtu a neodoslaná (FAILED) nebránia. Účty riadkov: _sent_row.
    Faktúra odmietnutá príjemcom (REJECTED) sa smie meniť ako neodoslaná; platiteľa DPH sa program raz za odmietnutie opýta, lebo odoslaná elektronická faktúra sa mení novým dokladom: § 85o ods. 5 zákona 222/2004 Z. z. v znení od 1. 1. 2027, „Doklad alebo oznámenie
    podľa prvej vety musí obsahovať poradové číslo pôvodnej elektronickej faktúry a údaje, ktoré sa menia.“ (týka sa platiteľov podľa § 4, 4b a 4c)
    https://static.slov-lex.sk/static/SK/ZZ/2004/222/20270101.html#paragraf-85o.odsek-5"""
    d = db.one(f"SELECT d.number FROM documents d WHERE d.id=? AND d.company_id=? AND {SENT}", (did, cid)) if did else None
    if d:
        raise HTTPException(409, f"Faktúra {d['number']} už odišla odberateľovi cez iPoštár: nedá sa zmeniť, vrátiť do návrhu ani zmazať, oprava sa robí opravnou faktúrou (dobropisom). "
                                 "Účtovník smie zmeniť len účty jej riadkov")
    d = db.one("""SELECT d.number FROM documents d JOIN ipostar_sent s ON s.company_id=d.company_id AND s.doc_id=d.id JOIN companies c ON c.id=d.company_id
                  WHERE d.id=? AND d.company_id=? AND s.sandbox=0 AND s.status='REJECTED' AND s.note IS NULL AND c.vat_payer=1""", (did, cid)) if did else None
    if d:
        if not _go_on.get():
            raise AskFirst(f"Faktúru {d['number']} príjemca odmietol. Platiteľ DPH opravuje odoslanú elektronickú faktúru spravidla novým dokladom, ktorý uvádza jej číslo a zmenené údaje "
                           "(opravná faktúra, dobropis; § 85o ods. 5 zákona o DPH). Chceš napriek tomu zmeniť pôvodnú faktúru?")
        db.run("UPDATE ipostar_sent SET note=? WHERE company_id=? AND doc_id=? AND sandbox=0", (f"zmena potvrdená {dt.datetime.now().isoformat(timespec='seconds')}", cid, did))


# údaje riadka, ktoré na faktúre nie sú: účty (klient dá 604 na služby alebo 602 na tovar), stredisko, zákazka, vozidlo a zaradenie do priznania dane z príjmov
SENT_FREE = {"md", "d", "center", "center_id", "project", "project_id", "vehicle", "vehicle_id", "pp", "op", "dppo_row", "dppo_note", "other_year"}


def _sent_row(cid: int, eid: int, change: dict | None, a: Actor) -> None:
    """Riadok odoslanej faktúry: účtovník mení účty (nie na 343 ani z neho, tým by sa zmenila daň) a vnútorné zaradenie, nič, čo má odberateľ."""
    rejected = SENT.replace("NOT IN ('FAILED', 'REJECTED')", "= 'REJECTED'")       # mimo f-reťazca: vnorené úvodzovky v ňom pozná až Python 3.12
    r = db.one(f"SELECT e.*, d.number, p.name AS partner FROM entries e JOIN documents d ON d.id=e.doc_id LEFT JOIN partners p ON p.id=e.partner_id WHERE e.id=? AND e.company_id=? AND ({SENT} OR {rejected})", (eid, cid))
    if not r:
        return
    same = lambda k, v: abs(ledger.to_num(v) - (r[k] or 0)) < 0.005 if k in ("amount", "fc_amount", "vat_base") else (v or None) == (r.get(k) or None)
    tax = any(k in (change or {}) and str(change[k] or "").startswith("343") != r[k].startswith("343") for k in ("md", "d"))
    if change is None or tax or any(k not in SENT_FREE and not same(k, v) for k, v in change.items()):
        _sent_guard(cid, r["doc_id"])
    elif a.role != "full" and db.one(f"SELECT 1 AS x FROM documents d WHERE d.id=? AND {SENT}", (r["doc_id"],)):
        _sent_guard(cid, r["doc_id"])


def _by_hand(a: Actor) -> bool:
    """Účet partnera zapisuje človek, ktorý smie účtovať - taký účet je overený. Kľúč stroja (integrácia) ho len prenáša z dokladu."""
    return a.role == "full" and not a.company_id and not a.name.startswith("api:")


def _admin(a: Actor) -> None:
    """Veci nad rámec jednej firmy (nová firma, používatelia, kľúče, kurzy, zálohy): správca kancelárie; v režime jedného používateľa miestny počítač."""
    if a.company_id or (a.user and not a.user["admin"]):
        raise HTTPException(403, "Túto operáciu smie len správca kancelárie")


P = "/api/v1"


@app.get(P + "/health", tags=["správa"])
def health():
    """Stav pre dohľad a nasadenie: databáza odpovedá. Bez prihlásenia, bez údajov."""
    db.one("SELECT 1 AS x")
    return {"ok": True, "build": BUILD}


# ------------------------------------------------------------------ prihlásenie a používatelia
@app.get(P + "/me", tags=["správa"])
def me(request: Request):
    """Režim programu (single = jeden používateľ bez prihlasovania, login = prihlasovanie), prihlásený používateľ a jeho firmy s rolami."""
    if not auth.enabled():
        return {"mode": "single", "user": None, "companies": None, "roles": auth.ROLES}
    user = auth.user_of(request.cookies.get(auth.COOKIE))
    tp = terms.public()         # podmienky používania: odkaz a riadok prevádzkovateľa už na prihlasovacej karte; prihlásenému aj čo má ešte potvrdiť
    return {"mode": "login", "user": user, "roles": auth.ROLES, "setup": auth.server() and not auth.has_users(), "mail": mailer.configured(),
            "companies": [{"id": c["id"], "name": c["name"], "ico": c["ico"], "role": c["role"]} for c in auth.companies_of(user)] if user else [],
            **({"terms": {**tp, **(terms.state(user) if user and terms.active() else {})}} if tp else {})}


@app.get(P + "/workload", tags=["správa"])
def workload(month: str | None = None, a: Actor = Depends(full)):
    """Prácnosť firiem za mesiac (RRRR-MM, predvolene bežný): minúty práce podľa používateľa, doklady podľa druhu, riadky denníka, uzavreté
    obdobia DPH a minúty na doklad; k tomu kancelárie s prepínačom merania a stav podmienok používania. Len správca."""
    _admin(a)
    activity.flush(wait=2)
    try:
        return activity.report(month or dt.date.today().isoformat()[:7])
    except ValueError:
        raise HTTPException(400, "Mesiac má tvar RRRR-MM")


@app.get(P + "/workload.csv", tags=["správa"])
def workload_csv(month: str, a: Actor = Depends(full)):
    _admin(a)
    activity.flush(wait=2)
    try:
        text = activity.csv_text(month)
    except ValueError:
        raise HTTPException(400, "Mesiac má tvar RRRR-MM")
    return Response(text.encode("utf8"), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": _disposition(f"pracnost-firiem-{month}.csv")})


@app.get(P + "/workload/user/{uid}.csv", tags=["správa"])
def workload_user(uid: int, a: Actor = Depends(full)):
    """Čas práce jedného používateľa po mesiacoch a firmách - všetko, čo o ňom program v tejto veci má (vydáva sa mu na požiadanie). Len správca."""
    _admin(a)
    activity.flush(wait=2)
    got = activity.user_csv(uid)
    if not got:
        raise HTTPException(404, "Používateľ neexistuje")
    with db.writing():
        db.audit(a.name, None, "export", "activity", uid, {"user": got[0]})
    return Response(got[1].encode("utf8"), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": _disposition(f"cas-prace-{uid}.csv")})


@app.put(P + "/workload", tags=["správa"])
def workload_switch(data: dict = Body(...), a: Actor = Depends(full)):
    """Zapne alebo vypne meranie času práce pre jednu účtovnú kanceláriu (office, on). Predvolene je vypnuté a zapnúť sa dá, len keď sú nahraté
    a vyžadované podmienky používania s odsekom Čas práce na firme. Len správca, len pri zapnutom prihlasovaní."""
    _admin(a)
    office = " ".join(str(data.get("office") or "").split())
    if data.get("on") and not a.user:
        raise HTTPException(400, "V režime jedného používateľa sa čas nemeria")
    before = activity.config().get(office, {}).get("on", False)
    try:
        c = activity.save(office, bool(data.get("on")), a.name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if c["on"] != before:
        db.audit(a.name, None, "update", "activity", None, {"office": office, "on": [before, c["on"]], "terms": activity.terms_state()["version"]})
    return activity.report(dt.date.today().isoformat()[:7])


@app.get(P + "/terms/file", tags=["správa"])
def terms_file():
    """Podmienky používania a ochrana údajov (PDF, ktoré nahral správca). Bez prihlásenia: odkaz je už na prihlasovacej karte."""
    if not terms.FILE.exists():
        raise HTTPException(404, "Podmienky používania nie sú v programe nahraté")
    c = terms.config()
    return Response(terms.FILE.read_bytes(), media_type="application/pdf",
                    headers={"Content-Disposition": _disposition(f"Podmienky-pouzivania-v{c['version'] or '0'}.pdf", "inline")})


@app.post(P + "/me/terms", tags=["správa"])
def terms_accept(request: Request, data: dict = Body(...)):
    """Prihlásený používateľ potvrdzuje podmienky (version = verzia, ktorú videl) a pri firmách, kde je majiteľom, voliteľne aj potvrdenie
    za firmu (companies = id firiem, pri ktorých ho zaškrtol). Zapíše sa kto, ktorú verziu a kedy."""
    user = auth.enabled() and auth.user_of(request.cookies.get(auth.COOKIE))
    if not user:
        raise HTTPException(401, "Prihlás sa")
    st = terms.accept(user, data.get("version"), data.get("companies") or [])
    db.audit(user["name"], None, "terms", "user", user["id"], {"version": terms.config()["version"], "companies": sorted(int(x) for x in data.get("companies") or [])})
    return st


@app.post(P + "/login", tags=["správa"])
def login(request: Request, response: Response, data: dict = Body(...)):
    """Prihlásenie menom a heslom; odpoveď nastaví cookie relácie. Po 8 neúspešných pokusoch na jedno meno z jednej adresy za 15 minút sa ďalšie odmietajú (_login_blocked)."""
    who = str(data.get("login") or "").strip().lower()[:60]
    if _login_blocked(who, _addr(request)):
        raise HTTPException(429, LOGIN_WAIT)
    try:
        u = auth.password_ok(data.get("login"), data.get("password"))
    except PermissionError as e:
        db.audit(who, None, "login-refused", "user", None, {"ip": _addr(request)})
        db.commit()
        raise HTTPException(401, str(e))
    if auth.device_check(u) and not auth.device_known(u["id"], request.cookies.get(auth.DEVICE_COOKIE)):
        # heslo sedí, ale prehliadač je nový: kód na e-mail, relácia až po ňom
        if db.one("SELECT count(*) AS n FROM audit WHERE action='login-code' AND actor=? AND ts > datetime('now', '-60 minutes')", (u["login"],))["n"] >= 6:
            raise HTTPException(429, "Priveľa kódov za poslednú hodinu - skús to neskôr alebo z prehliadača, z ktorého sa už prihlasuješ")
        pending, code = auth.code_start(u)
        mailer.send(u["email"], "Prihlasovací kód / Sign-in code", _mail_code(u, code))
        db.audit(u["login"], None, "login-code", "user", u["id"])
        _cookie(request, response, auth.PENDING_COOKIE, pending, auth.CODE_MINUTES * 60)
        return {"step": "code", "to": mailer.mask(u["email"]), "minutes": auth.CODE_MINUTES}
    return _signed_in(request, response, u)


REFUSED_MONTHS = 12
LOGIN_WAIT = "Priveľa neúspešných pokusov o prihlásenie - skús to znova o 15 minút"
LOGIN_TRIES, LOGIN_TRIES_NAME, LOGIN_TRIES_ADDR = 8, 40, 30


def _addr(request: Request) -> str:
    """Adresa, z ktorej požiadavka prišla. Na serveri ju dodáva reverzná proxy (uvicorn verí jej hlavičke len z vlastného stroja)."""
    return (request.client.host if request.client else "")[:60]


def _login_blocked(who: str, addr: str) -> bool:
    """Zámka po zlých heslách za posledných 15 minút: 8 pokusov na dvojicu meno + adresa. Kto pozná cudzie prihlasovacie meno,
    tým zamkne len seba - kolega zo svojej adresy sa prihlási ďalej. Poistky: 40 pokusov na jedno meno zo všetkých adries spolu
    (hádanie z mnohých adries) a 30 pokusov z jednej adresy na všetky mená spolu (skúšanie jedného hesla na veľa mien)."""
    w = "FROM audit WHERE action='login-refused' AND ts > datetime('now', '-15 minutes')"
    mark = json.dumps({"ip": addr}, ensure_ascii=False)
    n = lambda cond, args: db.one(f"SELECT count(*) AS n {w} AND {cond}", args)["n"]
    return n("actor=? AND detail=?", (who, mark)) >= LOGIN_TRIES or n("actor=?", (who,)) >= LOGIN_TRIES_NAME or n("detail=?", (mark,)) >= LOGIN_TRIES_ADDR


def _cookie(request: Request, response: Response, name: str, value: str, max_age: int) -> None:
    response.set_cookie(name, value, max_age=max_age, httponly=True, samesite="lax", secure=auth.server() or request.url.scheme == "https")


def _signed_in(request: Request, response: Response, u: dict, new_device: bool = False) -> dict:
    """Založí reláciu a pošle jej cookie; zapamätanému zariadeniu predĺži platnosť, novému (po kóde alebo po novom hesle) ju založí."""
    token = auth.start_session(u)
    db.audit(u["name"], None, "login", "user", u["id"])
    # neúspešné prihlásenia nesú IP adresu: po 12 mesiacoch sa mažú (podmienky používania - Ochrana osobných údajov)
    db.run("DELETE FROM audit WHERE action='login-refused' AND ts < datetime('now', ?)", (f"-{REFUSED_MONTHS} months",))
    activity.purge()                                    # minúty práce na firme staršie než 3 roky
    _cookie(request, response, auth.COOKIE, token, auth.SESSION_DAYS * 86400)
    if auth.device_check(u):
        dev = auth.remember_device(u["id"], request.headers.get("user-agent")) if new_device else request.cookies.get(auth.DEVICE_COOKIE)
        if dev:
            _cookie(request, response, auth.DEVICE_COOKIE, dev, auth.DEVICE_DAYS * 86400)
    response.delete_cookie(auth.PENDING_COOKIE)
    return auth._public(u)


def _mail_code(u: dict, code: str) -> str:
    return (f"Dobrý deň,\n\ndo účtovného portálu sa práve prihlasuje účet {u['login']} z prehliadača, ktorý ešte nepoznáme.\n\n"
            f"Kód na prihlásenie: {code}\n\nPlatí {auth.CODE_MINUTES} minút a dá sa použiť raz. Po jeho zadaní si portál tento prehliadač zapamätá "
            "a kód už pýtať nebude.\n\nAk sa neprihlasujete vy, kód nikomu nedávajte a zmeňte si heslo - niekto ho pozná.\n\n"
            "--\n\n"
            f"Hello,\n\nthe account {u['login']} is signing in to the accounting portal from a browser we have not seen before.\n\n"
            f"Sign-in code: {code}\n\nIt is valid for {auth.CODE_MINUTES} minutes and works once. After you enter it the portal remembers this browser "
            "and will not ask again.\n\nIf this is not you, do not give the code to anyone and change your password - somebody knows it.\n")


def _mail_reset(u: dict, link: str) -> str:
    return (f"Dobrý deň,\n\npre účet {u['login']} v účtovnom portáli bolo vyžiadané nové heslo. Nastavíte ho na tejto adrese "
            f"(platí {auth.RESET_MINUTES} minút a dá sa použiť raz):\n\n{link}\n\n"
            "Ak ste o nové heslo nežiadali, túto správu si nevšímajte - heslo ostáva pôvodné.\n\n"
            "--\n\n"
            f"Hello,\n\na new password was requested for the account {u['login']} in the accounting portal. Set it at this address "
            f"(valid for {auth.RESET_MINUTES} minutes, works once):\n\n{link}\n\n"
            "If you did not ask for a new password, ignore this message - your password stays as it is.\n")


@app.post(P + "/login/code", tags=["správa"])
def login_code(request: Request, response: Response, data: dict = Body(...)):
    """Druhý krok prihlásenia z nového zariadenia: kód z e-mailu. Najviac 5 pokusov na jeden kód, zlé pokusy sa rátajú do zámky mena."""
    r = auth.code_check(request.cookies.get(auth.PENDING_COOKIE), data.get("code"))
    if r.get("error"):
        if r.get("login"):
            db.audit(r["login"], None, "login-refused", "user", None, {"ip": _addr(request)})
        db.commit()                                  # pokus sa zaráta aj pri odmietnutí
        raise HTTPException(410 if r.get("over") else 401, r["error"])
    return _signed_in(request, response, r["user"], new_device=True)


@app.post(P + "/password/forgot", tags=["správa"])
def password_forgot(request: Request, data: dict = Body(...)):
    """Zabudnuté heslo: prihlasovacie meno alebo e-mail. Odpoveď je vždy rovnaká, aby sa z nej nedalo zistiť, či účet existuje;
    odkaz na nové heslo príde na adresu uloženú pri používateľovi. Najviac 3 žiadosti na jedno meno za hodinu."""
    u = auth.reset_user(str(data.get("login") or "")[:120]) if mailer.configured() else None
    if u and db.one("SELECT count(*) AS n FROM audit WHERE action='reset-request' AND actor=? AND ts > datetime('now', '-60 minutes')", (u["login"],))["n"] < 3:
        token = auth.reset_start(u)
        db.audit(u["login"], None, "reset-request", "user", u["id"])
        # adresa v odkaze je na serveri vždy z DENNIK_URL, nikdy z hlavičky Host požiadavky (tú určuje ten, kto požiadavku poslal)
        base = mailer.base_url() or ("" if auth.server() else str(request.base_url).rstrip("/"))
        if base:
            mailer.send(u["email"], "Nové heslo do účtovného portálu / New password", _mail_reset(u, f"{base}/#reset={token}"))
        else:
            print("Odkaz na nové heslo sa neposlal: v režime servera chýba DENNIK_URL (verejná adresa programu)")
    return {"ok": True}


@app.post(P + "/password/reset", tags=["správa"])
def password_reset(request: Request, response: Response, data: dict = Body(...)):
    """Nové heslo cez odkaz z e-mailu (token z odkazu, heslo aspoň 10 znakov). Používateľ je hneď prihlásený a tento prehliadač
    sa ráta za overený - odkaz prišiel do jeho schránky. Ostatné relácie a zapamätané zariadenia sa zrušia."""
    u = auth.reset_finish(data.get("token"), data.get("password"))
    db.audit(u["name"], None, "password-reset", "user", u["id"])
    return _signed_in(request, response, u, new_device=True)


@app.get(P + "/mail", tags=["správa"])
def mail_info(a: Actor = Depends(full)):
    """Odosielanie e-mailov z programu: či je nastavené, odkiaľ a ako dopadol posledný pokus."""
    _admin(a)
    return mailer.info()


@app.put(P + "/mail", tags=["správa"])
def mail_switch(data: dict = Body(...), a: Actor = Depends(full)):
    """E-maily klientom (clients = true alebo false): kým je vypnuté, program klientovi nepošle Správu pre klienta. Predvolene vypnuté. Len správca."""
    _admin(a)
    before = mailer.to_clients()["on"]
    c = mailer.set_to_clients(bool(data.get("clients")), a.name)
    if c["on"] != before:
        db.audit(a.name, None, "update", "mail", None, {"clients": [before, c["on"]]})
    return mailer.info()


@app.post(P + "/mail/test", tags=["správa"])
def mail_test(data: dict = Body(default={}), a: Actor = Depends(full)):
    """Skúšobný e-mail na adresu prihláseného správcu (alebo na adresu v poli to). Chybu poštového servera vráti doslova."""
    _admin(a)
    to = str(data.get("to") or (a.user or {}).get("email") or "").strip()
    if not mailer.valid(to):
        raise HTTPException(400, "Chýba adresa, na ktorú má skúšobný e-mail prísť - doplň si e-mail v zozname používateľov")
    mailer.send_now(to, "Skúšobná správa z účtovného portálu / Test message",
                    "Odosielanie e-mailov z účtovného portálu funguje.\n\nSending e-mail from the accounting portal works.\n")
    return {"ok": True, "to": to}


@app.post(P + "/me/password", tags=["správa"])
def my_password(request: Request, data: dict = Body(...), a: Actor = Depends(actor)):
    """Zmena vlastného hesla: doterajšie a nové heslo (aspoň 10 znakov). Ostatné zariadenia používateľa sa odhlásia."""
    if not a.user:
        raise HTTPException(400, "Heslo si mení prihlásený používateľ")
    who = a.user["login"]
    if db.one("SELECT count(*) AS n FROM audit WHERE action='password-refused' AND actor=? AND ts > datetime('now', '-15 minutes')", (who,))["n"] >= 8:
        raise HTTPException(429, "Priveľa neúspešných pokusov - skús to znova o 15 minút")
    try:
        auth.change_own_password(a.user["id"], data.get("old"), data.get("new"), request.cookies.get(auth.COOKIE), request.cookies.get(auth.DEVICE_COOKIE))
    except PermissionError as e:
        db.audit(who, None, "password-refused", "user", a.user["id"])
        db.commit()
        raise HTTPException(403, str(e))
    db.audit(a.user["name"], None, "password", "user", a.user["id"])
    return {"ok": True}


@app.post(P + "/logout", tags=["správa"])
def logout(request: Request, response: Response):
    auth.logout(request.cookies.get(auth.COOKIE))
    response.delete_cookie(auth.COOKIE)
    return {"ok": True}


@app.get(P + "/overview", tags=["správa"])
def overview(a: Actor = Depends(actor)):
    """Moje firmy: riadok za každú firmu, ku ktorej má volajúci prístup - čakajúce doklady (počet, najstarší), nespárované
    riadky banky (378.999 a 379.999, zaúčtované aj v návrhoch), posledný zaúčtovaný deň, prvé neuzavreté obdobie DPH s termínom, zámky a uzavretý rok.
    Klient dostane len názov, rolu a počet svojich dokladov, ktoré čakajú u účtovníka."""
    cs = auth.companies_of(a.user) if a.user else db.q("SELECT * FROM companies WHERE id=?", (a.company_id,)) if a.company_id else db.q("SELECT * FROM companies ORDER BY name")
    today, out = dt.date.today().isoformat(), []
    mine = {r["company_id"] for r in db.q("SELECT company_id FROM user_company WHERE user_id=? AND (until IS NULL OR until>=?)", (a.user["id"], today))} if a.user else set()
    held = mailbox.counts()["held_by_company"]
    for c in cs:
        role = c.get("role") or ("admin" if not a.company_id else a.role)
        client = role in ("owner", "staff")
        c["year"] = auth.client_year(c["id"]) if client else auth.year_of(a.user, c["id"]) or (auth.client_year(c["id"]) if role == "readonly" else c["year"])
        kinds = " AND kind IN (%s)" % ",".join("'%s'" % k for k in auth.CLIENT_KINDS) if client else ""
        w = db.one("SELECT count(*) AS n, min(coalesce(date_issue, substr(created_at, 1, 10))) AS oldest FROM documents "
                   "WHERE company_id=? AND status IN ('inbox', 'proposed')" + kinds, (c["id"],))
        row = {"id": c["id"], "name": c["name"], "ico": c["ico"], "role": role, "year": c["year"], "waiting": w["n"], "oldest": w["oldest"], "mine": c["id"] in mine}
        if not client:
            b = unclear.counts(c["id"])
            row.update(bank_rows=b["n"], bank_sum=b["s"], locked_until=c["locked_until"], vat_locked_until=c["vat_locked_until"],
                       last_posted=db.one("SELECT max(date) AS d FROM entries WHERE company_id=? AND status='posted'", (c["id"],))["d"],
                       year_closed=bool(db.one("SELECT 1 AS x FROM documents WHERE company_id=? AND kind='UZ' AND date_tax=?", (c["id"], f"{c['year']}-12-31"))), vat=None,
                       storage=_storage(c["id"]), mail_held=held.get(c["id"], 0),
                       rejected=db.one("SELECT count(*) AS n FROM ipostar_sent s JOIN ipostar_links l ON l.company_id=s.company_id AND coalesce(l.sandbox, 0)=s.sandbox "
                                       "WHERE s.company_id=? AND s.status='REJECTED'", (c["id"],))["n"])
            if c["vat_payer"]:
                p = vat.next_period(c, today)
                st = db.one("SELECT state, by, at FROM vat_status WHERE company_id=? AND period=?", (c["id"], p))
                row["vat"] = {"period": p, "label": vat.period_label(p), "due": vat.due_date(p), "ended": vat.period_bounds(p)[1] < today,
                              "state": st and st["state"], "state_at": st and st["at"], "state_by": st and st["by"]}
        out.append(row)
    return out


@app.get(P + "/users", tags=["správa"])
def users(a: Actor = Depends(full)):
    _admin(a)
    return auth.users()


@app.post(P + "/users", tags=["správa"])
def user_create(data: dict = Body(...), a: Actor = Depends(full)):
    """Nový používateľ. Prvý používateľ je vždy správca a jeho založením sa zapne prihlasovanie pre všetkých."""
    _admin(a)
    u = auth.create_user(data)
    db.audit(a.name, None, "create", "user", u["id"], {"login": u["login"], "admin": u["admin"]})
    return u


@app.patch(P + "/users/{uid}", tags=["správa"])
def user_update(uid: int, data: dict = Body(...), a: Actor = Depends(full)):
    _admin(a)
    u = auth.update_user(uid, data)
    db.audit(a.name, None, "update", "user", uid, {k: v for k, v in data.items() if k != "password"} | ({"password": "zmenené"} if data.get("password") else {}))
    return u


@app.delete(P + "/users/{uid}", tags=["správa"])
def user_delete(uid: int, a: Actor = Depends(full)):
    _admin(a)
    auth.delete_user(uid)
    db.audit(a.name, None, "delete", "user", uid)
    return {"ok": True}


@app.put(P + "/users/{uid}/companies/{company_id}", tags=["správa"])
def user_assign(uid: int, company_id: int, data: dict = Body(default={}), a: Actor = Depends(full)):
    """Rola používateľa pri firme: accountant, junior, owner, staff alebo readonly (until = dátum, dokedy platí); prázdna rola prístup odoberie."""
    _admin(a)
    auth.assign(uid, company_id, data.get("role") or None, data.get("until"))
    db.audit(a.name, company_id, "assign", "user", uid, {"role": data.get("role") or None, "until": data.get("until")})
    return {"ok": True}


# ------------------------------------------------------------------ firmy a číselníky
@app.get(P + "/companies", tags=["firmy"])
def companies(a: Actor = Depends(actor)):
    """Firmy, ku ktorým má volajúci prístup: prihlásený používateľ svoje (s rolou), kľúč stroja svoju jednu, režim jedného používateľa všetky."""
    if a.user:
        return auth.companies_of(a.user)
    if a.company_id:
        return db.q("SELECT * FROM companies WHERE id=?", (a.company_id,))
    return db.q("SELECT * FROM companies ORDER BY name")


def _founded(v) -> str | None:
    try:
        return dt.date.fromisoformat(str(v)).isoformat() if v else None
    except ValueError:
        raise HTTPException(400, "Deň vzniku firmy musí byť dátum v tvare RRRR-MM-DD")


@app.post(P + "/companies", tags=["firmy"])
def company_create(data: dict = Body(...), a: Actor = Depends(actor)):
    """Nová firma. Zakladá ju správca kancelárie, alebo používateľ s právom "smie zakladať firmy" (nastavuje správca): ten sa pri svojej firme stáva
    účtovníkom a okrem neho ju vidí len správca - nikomu ďalšiemu sa sama nepriradí."""
    own = bool(a.user and not a.user["admin"] and a.user.get("add_companies"))
    if not own:
        if a.role != "full":
            raise HTTPException(403, "Novú firmu smie založiť len správca kancelárie alebo používateľ, ktorému to správca povolil")
        _admin(a)
    if not str(data.get("name") or "").strip():
        raise HTTPException(400, "Firma potrebuje názov")
    data.setdefault("year", dt.date.today().year)
    data["founded"] = _founded(data.get("founded"))
    data["office"] = offices.canonical(data.get("office"))          # kanceláriu volí ten, kto firmu zakladá; jeden tvar názvu
    cid = seed.create_company({k: v for k, v in data.items() if k != "id"})
    if own:
        auth.assign(a.user["id"], cid, "accountant")
    db.audit(a.name, cid, "create", "company", cid, {"name": str(data.get("name")).strip(), **({"own": a.user["login"]} if own else {})})
    return {"id": cid}


@app.get(P + "/offices", tags=["firmy"])
def offices_list(a: Actor = Depends(actor)):
    """Účtovné kancelárie, ktoré už firmy majú (na výber pri zakladaní firmy a v Nastaveniach firmy). Pre toho, kto kanceláriu firme smie určiť:
    správca a používateľ s právom zakladať firmy; v režime jedného používateľa miestny používateľ."""
    if a.company_id or (a.user and not (a.user["admin"] or a.user.get("add_companies"))) or (not a.user and a.role != "full"):
        raise HTTPException(403, "Zoznam kancelárií je len pre správcu a toho, kto smie zakladať firmy")
    return [o["office"] for o in offices.listing()]


@app.put(P + "/offices", tags=["firmy"])
def offices_rename(data: dict = Body(...), a: Actor = Depends(full)):
    """Premenuje účtovnú kanceláriu (from, to) pri všetkých jej firmách naraz - aj keď ide len o iný tvar toho istého názvu. Len správca."""
    _admin(a)
    try:
        r = offices.rename(data.get("from"), data.get("to"), a.name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.commit()
    return r


@app.put(P + "/c/{cid}/my-year", tags=["firmy"])
def my_year(cid: int, data: dict = Body(...), a: Actor = Depends(actor), c: dict = Depends(company)):
    """Pracovný rok prihláseného používateľa pri tejto firme. Rok firmy (kľúče API, kolegovia bez voľby) mení PATCH firmy; klient má kalendárny rok."""
    if not a.user or a.role == "client":
        raise HTTPException(400, "Vlastný pracovný rok má len prihlásený používateľ kancelárie - rok firmy sa mení v Nastaveniach")
    y = int(data.get("year") or 0)
    if not 2000 <= y <= 2099:
        raise HTTPException(400, f"Neplatný pracovný rok: {y}")
    db.run("INSERT OR REPLACE INTO user_year(user_id, company_id, year) VALUES (?,?,?)", (a.user["id"], cid, y))
    return {"year": y}


@app.patch(P + "/c/{cid}", tags=["firmy"])
def company_update(cid: int, data: dict = Body(...), a: Actor = Depends(full), c: dict = Depends(company), request: Request = None):
    c["year"] = c.pop("company_year", c["year"])          # mení sa rok firmy, nie pracovný rok používateľa
    if "locked_until" in data or "series" in data:        # zámok a číselné rady nemajú počítadlo zmien firmy: obrazovka pošle, čo ukazovala
        _shown(request, a, cid, c, "obj='company' AND obj_id=? AND action='update' AND (json_extract(detail, '$.locked_until') IS NOT NULL OR json_extract(detail, '$.series') IS NOT NULL)", (cid,))
    if "office" in data:                                  # jeden tvar názvu; po založení firmy ju mení len správca (súčty čítania, meranie času)
        data["office"] = offices.canonical(data["office"])
        if a.user and not a.user["admin"] and (c["office"] or "") != (data["office"] or ""):
            raise HTTPException(403, "Účtovnú kanceláriu firmy mení len správca")
    if "founded" in data:
        data["founded"] = _founded(data["founded"])
    if data.get("oud"):
        data["oud"] = taxacct.oud_clean(data["oud"])
        if not taxacct.oud_ok(data["oud"]):
            raise HTTPException(400, "OÚD nie je platné základné číslo účtu daňovníka (10 číslic, napr. z oznámenia o čísle účtu správcu dane)")
    if "locked_until" in data:
        data["locked_until"] = data["locked_until"] or None
        if data["locked_until"]:
            dt.date.fromisoformat(data["locked_until"])
    if "series" in data:
        ser = data["series"] if isinstance(data["series"], dict) else json.loads(data["series"] or "{}")
        clean = {}
        for kind, cfg in ser.items():
            if not (cfg or {}).get("pattern"):
                continue
            ledger.series_pattern(kind, cfg["pattern"])
            clean[kind] = {"pattern": cfg["pattern"].strip(), "start": max(int(cfg.get("start") or 1), 1)}
        data["series"] = json.dumps(clean, ensure_ascii=False) if clean else None
    if "locked_until" in data:
        closed = db.one("SELECT max(date_tax) AS d FROM documents WHERE company_id=? AND kind='UZ'", (cid,))["d"]
        if closed and (data["locked_until"] or "") < closed:
            raise HTTPException(400, f"Rok {closed[:4]} je uzavretý - zámok nemôže byť pred {'.'.join(reversed(closed.split('-')))}. Na opravu najprv zruš uzávierku roka (Závierka a daň, Uzávierka roka).")
    row = {k: v for k, v in data.items() if k in c and k not in ("id", "ver", "vat_locked_until", "paypal")}      # zámok DPH mení len uzavretie a otvorenie obdobia
    db.update("companies", cid, row)
    changed = {k: [c[k], v] for k, v in row.items() if c[k] != v}
    if changed:
        db.audit(a.name, cid, "update", "company", cid, changed)
    db.commit()
    return db.one("SELECT * FROM companies WHERE id=?", (cid,))


@app.get(P + "/c/{cid}/series", tags=["firmy"])
def series_list(cid: int, c: dict = Depends(company)):
    """Číselné rady dokladov: vzor pre každý druh dokladu a číslo, ktoré by dostal ďalší doklad s dnešným dátumom."""
    cfg = ledger.series(cid)
    today = dt.date.today().isoformat()
    names = {**ledger.KIND_NAMES, ledger.EXTERNAL_SERIES: ledger.EXTERNAL_NAME, "PD": "Pokladničný doklad bez určeného smeru", **ledger.CASH_NAMES}
    return [{"kind": k, "name": n, "pattern": (cfg.get(k) or {}).get("pattern") or f"{k}RRRR-####", "start": (cfg.get(k) or {}).get("start") or 1,
             "custom": k in cfg, "next": ledger.next_number(cid, k, today)} for k, n in names.items()]


@app.get(P + "/c/{cid}/tax-payment", tags=["dane"])
def tax_payment(cid: int, request: Request, c: dict = Depends(company)):
    """Príkaz na úhradu dane: tax (druh dane z číselníka predčíslí), kind (1100/1700/8100), period (M/Q/P/Y/A/N), value, year,
    amount + basis (tax = daň priamo, gross = suma pred zrazením, net = suma po zrazení) + rate, due. Vráti účet, VS a výpočet."""
    return {**taxpay.order(c, dict(request.query_params)), "kinds": taxpay.KINDS, "periods": taxpay.PERIODS, "rates": taxpay.RATES}


@app.get(P + "/c/{cid}/tax-payment.{fmt}", tags=["dane"])
def tax_payment_file(cid: int, fmt: str, request: Request, c: dict = Depends(company)):
    """Príkaz na úhradu dane ako PDF s QR kódom PAY by square (pdf) alebo prevodný príkaz SEPA (xml)."""
    o = taxpay.order(c, dict(request.query_params))
    pay = o["payment"]
    name = f"Uhrada_{o['prefix']}_{pay['vs']}"
    if fmt == "xml":
        x, _ = exports.sepa(_payer(cid, c, request.query_params.get("from_iban")), [{"name": pay["prijemca"], "iban": pay["iban"], "amount": pay["suma"], "vs": pay["vs"], "text": o["tax_name"][:60]}], pay["splatnost"], name[:30])
        return _file(x.encode() if isinstance(x, str) else x, name + ".xml", "application/xml")
    pdf = invoicing.tax_payment_pdf(c, o["title"], pay, o["summary"],
                                    f"Daň sa platí na účet správcu dane: predčíslie {o['prefix']} ({o['tax_name']}) a osobný účet daňovníka (OÚD).")
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": _disposition(name + ".pdf", "inline")})


@app.get(P + "/c/{cid}/dividends/info", tags=["dane"])
def dividends_info(cid: int, date: str | None = None, c: dict = Depends(company)):
    """Podiely na zisku: zdroje na rozdelenie podľa účtov 428, 429 a 431 k dátumu, tabuľka sadzieb podľa roka zisku a druhy príjemcov."""
    d = date or dt.date.today().isoformat()
    dt.date.fromisoformat(d)
    return {"available": dividends.available(cid, d), "rates": dividends.rates(d), "kinds": dividends.KINDS}


@app.post(P + "/c/{cid}/dividends/calc", tags=["dane"])
def dividends_calc(cid: int, data: dict = Body(...), c: dict = Depends(company)):
    """Výpočet bez zápisu: profit_year, decided, paid, recipients [{name, kind (fo/po/ns), amount, rate?}] -> daň, výplata, príkaz na úhradu dane."""
    return dividends.calc(c, data)


@app.post(P + "/c/{cid}/dividends", tags=["dane"])
def dividends_create(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(actor)):
    """Interný doklad s rozdelením zisku (431 alebo 428 / 364, 364 / 342). post=true zaúčtuje len rola full; klient a rola návrhov uložia návrh."""
    _check_year(c, data, "decided", "paid")
    did = dividends.create(c, data, a.name, bool(data.get("post")) and a.role == "full")
    db.commit()
    d = db.one("SELECT id, number, status FROM documents WHERE id=?", (did,))
    return {"id": d["id"], "number": d["number"], "status": d["status"]}


def _notice_opts(q: dict) -> dict:
    for k in ("remitted", "prepared", "original_date"):
        if q.get(k):
            dt.date.fromisoformat(q[k])
    return q


@app.get(P + "/c/{cid}/withholding-notice", tags=["dane"])
def withholding_notice(cid: int, year: int, month: int, remitted: str | None = None, other_withheld: float = 0, other_remitted: float = 0,
                       prepared: str | None = None, correction: int = 0, original_date: str | None = None,
                       c: dict = Depends(company), a: Actor = Depends(full)):
    """Oznámenie o zrazení a odvedení dane vyberanej zrážkou (§ 43 ods. 11) za mesiac výplaty: súhrnné riadky 01 až 04,
    príjemcovia na samostatné strany A a B a zoznam chýbajúcich údajov. Zdrojom sú zaúčtované doklady rozdelenia zisku."""
    return ozn4311.build(c, year, month, _notice_opts({"remitted": remitted, "other_withheld": other_withheld, "other_remitted": other_remitted,
                                                       "prepared": prepared, "correction": correction, "original_date": original_date}))


@app.get(P + "/c/{cid}/export/ozn4311.xml", tags=["dane"])
def withholding_notice_xml(cid: int, year: int, month: int, remitted: str | None = None, other_withheld: float = 0, other_remitted: float = 0,
                           prepared: str | None = None, correction: int = 0, original_date: str | None = None,
                           c: dict = Depends(company), a: Actor = Depends(full)):
    """XML oznámenia OZN4311v26 na načítanie do formulára finančnej správy."""
    n = ozn4311.build(c, year, month, _notice_opts({"remitted": remitted, "other_withheld": other_withheld, "other_remitted": other_remitted,
                                                    "prepared": prepared, "correction": correction, "original_date": original_date}))
    if not n["items"] and not n["other"]["withheld"]:
        raise HTTPException(400, "V tomto mesiaci nie je zrazená daň, oznámenie nie je z čoho zostaviť")
    if not c.get("dic"):
        raise HTTPException(400, "Firma nemá v Nastaveniach DIČ")
    name = f"{c['name'].split()[0]}_OZN4311_{year}{month:02d}.xml"
    return Response(ozn4311.xml(c, n), media_type="application/xml", headers={"Content-Disposition": _disposition(name)})


@app.put(P + "/c/{cid}/partners/{pid}/person", tags=["číselníky"])
def partner_person(cid: int, pid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    """Údaje príjemcu na oznámenie podľa § 43 ods. 11: rodné číslo alebo dátum narodenia, meno, priezvisko, adresa, štát,
    daňová rezidencia, identifikačné číslo v zahraničí. V číselníkoch (lookups) sa tieto údaje nevracajú."""
    p = ozn4311.save_person(cid, pid, data)
    db.audit(a.name, cid, "update", "partner-person", pid, {"fields": sorted(k for k in data if k in ozn4311.PERSON_FIELDS)})
    db.commit()
    return p


@app.get(P + "/c/{cid}/notes", tags=["výkazy"])
def notes_get(cid: int, year: int | None = None, form: str | None = None, c: dict = Depends(company)):
    """Poznámky k účtovnej závierke: text po článkoch, ručne doplnené údaje a to, čo program zistil z účtovníctva."""
    return _notes(c, year or c["year"], form)


def _notes(c: dict, year: int, form: str | None) -> dict:
    r = db.one("SELECT updated_at FROM notes WHERE company_id=? AND year=?", (c["id"], year)) or {}
    return {**notesmod.build(c, year, (form or c.get("uz_form") or "MUJ").upper()), "ver": r.get("updated_at") or "0"}


@app.put(P + "/c/{cid}/notes", tags=["výkazy"])
def notes_put(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    """Uloží ručne doplnené údaje poznámok za rok (year, form, answers)."""
    year = int(data.get("year") or c["year"])
    notesmod.save(cid, year, data.get("answers") or {}, a.name)
    return _notes(c, year, data.get("form"))


@app.get(P + "/c/{cid}/export/notes.pdf", tags=["výkazy"])
def notes_pdf(cid: int, year: int | None = None, form: str | None = None, c: dict = Depends(company)):
    """Poznámky ako PDF (Poznámky Úč MÚJ 3 - 01 alebo Poznámky Úč PODV 3 - 01)."""
    y, f = year or c["year"], (form or c.get("uz_form") or "MUJ").upper()
    return Response(notesmod.pdf(c, y, f), media_type="application/pdf",
                    headers={"Content-Disposition": _disposition(f"Poznamky_{c.get('dic') or cid}_{y}.pdf", "inline")})


@app.get(P + "/c/{cid}/vehicles", tags=["majetok"])
def vehicles_list(cid: int, c: dict = Depends(company)):
    """Vozidlá s režimom DPH a dane z príjmov a s nákladmi bežného roka."""
    return vehicles.listing(cid, c["year"])


@app.post(P + "/c/{cid}/vehicles", tags=["majetok"])
def vehicle_create(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    return vehicles.create(cid, data)


@app.patch(P + "/c/{cid}/vehicles/{vid}", tags=["majetok"])
def vehicle_update(cid: int, vid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    return vehicles.update(cid, vid, data)


@app.delete(P + "/c/{cid}/vehicles/{vid}", tags=["majetok"])
def vehicle_delete(cid: int, vid: int, c: dict = Depends(company), a: Actor = Depends(full)):
    vehicles.delete(cid, vid)
    db.run("DELETE FROM doc_links WHERE company_id=? AND obj='vehicle' AND obj_id=?", (cid, vid))
    return {"ok": True}


@app.get(P + "/c/{cid}/assets", tags=["majetok"])
def assets_list(cid: int, year: int | None = None, c: dict = Depends(company)):
    """Dlhodobý majetok so stavom k 31.12. roka, účtovnými a daňovými odpismi a tabuľkou B priznania."""
    return {**assets.listing(cid, year or c["year"]), "before_year": assets.unposted_before(cid, f"{c['year']}-01-01")}


@app.post(P + "/c/{cid}/assets", tags=["majetok"])
def asset_create(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    return assets.card(cid, assets.create(cid, data, a.name))


@app.post(P + "/c/{cid}/assets/post-due", tags=["majetok"])
def assets_post_due(cid: int, data: dict = Body(default={}), c: dict = Depends(company), a: Actor = Depends(full)):
    """Zaúčtuje účtovné odpisy mesiacov končiacich do dátumu upto (predvolene dnes): jeden interný doklad za mesiac."""
    y = int(c["year"])
    start = f"{y}-01-01"
    # predchádzajúci rok, ktorý ešte nie je uzavretý a má účtovníctvo v programe, sa dá ešte doúčtovať (december pred uzávierkou)
    if not ledger.year_status(cid, y - 1)["closed"] and db.one("SELECT 1 AS x FROM entries WHERE company_id=? AND date BETWEEN ? AND ? LIMIT 1",
                                                                  (cid, f"{y - 1}-01-01", f"{y - 1}-12-31")):
        start = f"{y - 1}-01-01"
    docs = assets.post_due(cid, data.get("upto") or dt.date.today().isoformat(), a.name, not_before=start)
    return {"documents": len(docs), "skipped": assets.unposted_before(cid, start)}


@app.get(P + "/c/{cid}/assets/{aid}", tags=["majetok"])
def asset_card(cid: int, aid: int, c: dict = Depends(company)):
    return assets.card(cid, aid)


@app.patch(P + "/c/{cid}/assets/{aid}", tags=["majetok"])
def asset_update(cid: int, aid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    assets.update(cid, aid, data, a.name)
    return assets.card(cid, aid)


@app.delete(P + "/c/{cid}/assets/{aid}", tags=["majetok"])
def asset_delete(cid: int, aid: int, c: dict = Depends(company), a: Actor = Depends(full)):
    assets.delete(cid, aid)
    return {"ok": True}


@app.post(P + "/c/{cid}/assets/{aid}/dispose", tags=["majetok"])
def asset_dispose(cid: int, aid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    """Vyradenie predajom alebo likvidáciou (date, kind: predaj|likvidacia, prorata: pomerný daňový odpis podľa § 22 ods. 12)."""
    return assets.dispose(cid, aid, data["date"], data.get("kind") or "predaj", bool(data.get("prorata")), a.name)


@app.delete(P + "/c/{cid}/assets/{aid}/dispose", tags=["majetok"])
def asset_undo_dispose(cid: int, aid: int, c: dict = Depends(company), a: Actor = Depends(full)):
    assets.undo_dispose(cid, aid)
    return assets.card(cid, aid)


@app.get(P + "/c/{cid}/accounts", tags=["číselníky"])
def accounts_list(cid: int, all: int = 0, c: dict = Depends(company)):
    """Účtový rozvrh firmy (all=1: celá osnova) so stavmi bežného roka a zaradením do riadkov Úč POD."""
    return chart.listing(cid, c["year"], bool(all))


@app.post(P + "/c/{cid}/accounts", tags=["číselníky"])
def account_add(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    r = chart.add(cid, data.get("number"), data.get("name"))
    db.audit(a.name, cid, "create", "account", None, r)
    return r


@app.patch(P + "/c/{cid}/accounts/{number}", tags=["číselníky"])
def account_update(cid: int, number: str, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full), request: Request = None):
    _shown(request, a, cid, db.one("SELECT * FROM accounts WHERE company_id=? AND number=?", (cid, number)), "obj='account' AND json_extract(detail, '$.number')=?", (number,))
    chart.update(cid, number, data)
    db.audit(a.name, cid, "update", "account", None, {"number": number, **data})
    return {"ok": True}


@app.delete(P + "/c/{cid}/accounts/{number}", tags=["číselníky"])
def account_delete(cid: int, number: str, c: dict = Depends(company), a: Actor = Depends(full), request: Request = None):
    _shown(request, a, cid, db.one("SELECT * FROM accounts WHERE company_id=? AND number=?", (cid, number)), "obj='account' AND json_extract(detail, '$.number')=?", (number,))
    if not db.one("SELECT 1 AS x FROM accounts WHERE company_id=? AND number=?", (cid, number)):      # zmazanie účtu, ktorý v rozvrhu nie je, neodpovie „hotovo“
        raise HTTPException(404, f"Účet {number} nie je v účtovom rozvrhu")
    chart.delete(cid, number)
    db.audit(a.name, cid, "delete", "account", None, {"number": number})
    return {"ok": True}


@app.get(P + "/c/{cid}/export/chart.xlsx", tags=["číselníky"])
def export_chart(cid: int, c: dict = Depends(company)):
    return _file(chart.xlsx(c, c["year"]), f"uctovy_rozvrh_{c['year']}.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@app.get(P + "/c/{cid}/lookups", tags=["číselníky"])
def lookups(cid: int, c: dict = Depends(company), a: Actor = Depends(actor)):
    """Všetko, čo rozhranie potrebuje na našepkávanie, jedným volaním."""
    if a.role == "client":
        c = {k: v for k, v in c.items() if k not in ("note", "series", "locked_until", "dppo_inputs")}
    c = {**c, "books_from": ledger.books_from(cid)}
    extra: dict[int, list] = {}
    for r in db.q("SELECT id, partner_id, iban, note, bic FROM partner_ibans WHERE company_id=? ORDER BY id", (cid,)):
        extra.setdefault(r["partner_id"], []).append({"id": r["id"], "iban": r["iban"], "note": r["note"], "bic": r["bic"]})
    me_ = {"name": a.name, "role": a.urole or a.role, "login": bool(a.user)}
    return {"me": me_, "company": c, "provisional_opening": ledger.provisional_opening(cid, int(c["year"])) if c.get("year") else False,
            "accounts": db.q("SELECT number, name FROM accounts WHERE company_id=? ORDER BY number", (cid,)),
            "partners": [{**{k: v for k, v in p.items() if k != "person" and (k != "note" or a.role != "client")}, "ibans": extra.get(p["id"], [])}      # osobné údaje príjemcu dividend sem nejdú
                         for p in db.q("SELECT * FROM partners WHERE company_id=? ORDER BY name", (cid,))],
            "centers": db.q("SELECT * FROM centers WHERE company_id=? ORDER BY kind, code", (cid,)),
            "vat_codes": db.q("SELECT * FROM vat_codes ORDER BY side DESC, code"),
            "kinds": ledger.KIND_NAMES, "schedule_kinds": schedules.KINDS, "units": list(invoicing.UNITS),
            "vehicles": db.q("SELECT id, plate, name, vat_pct, tax_pct FROM vehicles WHERE company_id=? ORDER BY plate", (cid,)),
            "dppo_rows": [{"code": c, "side": sd, "text": t} for c, sd, t in statements.DPPO_ROWS], "related_kinds": statements.related_kinds(int(c["year"] or 0)),
            "tax_accounts": taxacct.accounts(c), "bank_accounts": _bank_rows(cid, a), "cash_desks": bank.cash_desks(cid), "cash_names": ledger.CASH_NAMES}


@app.post(P + "/c/{cid}/partners", tags=["číselníky"])
def partner_create(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(actor)):
    if a.role != "full":            # účet partnera (kam pôjdu úhrady) nastavuje a mení len účtovník alebo správca
        data = {k: v for k, v in data.items() if k != "iban"}
    if not str(data.get("name") or "").strip():
        raise HTTPException(400, "Partner potrebuje meno")
    # only_new (formulár Nový partner): partner s tým istým IČO, DIČ, IČ DPH, účtom alebo názvom už v adresári je - vráti sa s exists=true a nič sa
    # nezakladá ani nemení; obrazovka otvorí jeho kartu. Bez toho by formulár uložil svoje prázdne polia do nájdeného partnera.
    found = ledger.find_partner(cid, {k: v for k, v in data.items() if k not in ("person", "only_new")}) if data.get("only_new") else None
    if found:
        return {**{k: v for k, v in (db.one("SELECT * FROM partners WHERE id=?", (found,)) or {}).items() if k != "person"}, "exists": True}
    pid = ledger.get_or_create_partner(cid, {k: v for k, v in data.items() if k not in ("person", "only_new")}, trusted=_by_hand(a))
    db.commit()
    return {k: v for k, v in (db.one("SELECT * FROM partners WHERE id=?", (pid,)) or {}).items() if k != "person"}


@app.patch(P + "/c/{cid}/partners/{pid}", tags=["číselníky"])
def partner_update(cid: int, pid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    cur = db.one("SELECT * FROM partners WHERE id=? AND company_id=?", (pid, cid))
    if not cur:
        raise HTTPException(404, "Partner neexistuje")
    row = {k: (v if v != "" else None) for k, v in data.items() if k in cur and k not in ("id", "ver", "company_id", "person", "iban_new")}
    if "ic_dph" in row and row["ic_dph"] != cur["ic_dph"]:
        row.update(vies_valid=None, vies_checked=None, vies_name=None)
    for k in ("ic_dph", "ico", "dic", "iban"):
        if row.get(k):
            row[k] = re.sub(r"\s+", "", str(row[k])).upper() if k != "iban" else re.sub(r"\s+", "", str(row[k])).upper()
    if "iban" in row and ledger.norm_iban(row["iban"]) != ledger.norm_iban(cur["iban"]):       # účet zapísal účtovník; uloženie karty bez zmeny účtu ho neoveruje
        row["iban_new"] = 0
    warning = None
    if ("ic_dph" in row and (row["ic_dph"] or None) != (cur["ic_dph"] or None)) or ("ico" in row and (row["ico"] or None) != (cur["ico"] or None)):
        lock = c.get("vat_locked_until") or ""
        n = db.one("SELECT count(DISTINCT doc_id) AS n FROM entries WHERE company_id=? AND partner_id=? AND status='posted' AND vat_code IS NOT NULL AND date<=?",
                   (cid, pid, lock))["n"] if lock else 0
        if n:       # KV a SV berú IČ DPH z karty partnera: zmena sa prejaví aj v už podaných obdobiach
            warning = (f"Partner má doklady s DPH v uzavretých obdobiach DPH ({n}). Kontrolný a súhrnný výkaz týchto období sa zmenou údaja líšia od podaných - "
                       "na obrazovke DPH pri danom období ponúkne program dodatočný KV alebo SV.")
    db.update("partners", pid, row)
    db.audit(a.name, cid, "update", "partner", pid, {k: [cur[k], v] for k, v in row.items() if cur[k] != v})
    db.commit()
    return {**{k: v for k, v in db.one("SELECT * FROM partners WHERE id=?", (pid,)).items() if k != "person"}, "warning": warning}


@app.post(P + "/c/{cid}/partners/{pid}/ibans", tags=["číselníky"])
def partner_iban_add(cid: int, pid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    """Ďalší bankový účet partnera (hlavný je v poli iban partnera). Použije sa pri párovaní výpisov a dá sa vybrať pri úhrade.
    Pri hlavnom účte prevzatom z faktúry ten istý účet = účtovník ho overil (partners.iban_new sa zloží).
    bic je nepovinný (pri slovenskom účte ho program pozná z kódu banky)."""
    p = db.one("SELECT id, iban FROM partners WHERE id=? AND company_id=?", (pid, cid))
    if not p:
        raise HTTPException(404, "Partner neexistuje")
    iban = ledger.norm_iban(data.get("iban"))
    if not exports.iban_ok(iban):
        raise HTTPException(400, "IBAN nemá platný tvar alebo kontrolné číslo")
    owner = ledger.partner_by_iban(cid, iban)
    if owner == pid and ledger.new_ibans(cid).get(pid) == iban:
        db.run("UPDATE partners SET iban_new=0 WHERE id=?", (pid,))
        db.audit(a.name, cid, "confirm", "partner_iban", pid, {"iban": iban})
        return {"iban": iban, "confirmed": True}
    if owner:
        raise HTTPException(400, "Tento IBAN už partner má" if owner == pid else "Tento IBAN už patrí inému partnerovi")
    bic = re.sub(r"\s", "", str(data.get("bic") or "")).upper() or None
    if bic and not re.fullmatch(r"[A-Z]{6}[A-Z0-9]{2}([A-Z0-9]{3})?", bic):
        raise HTTPException(400, "BIC má 8 alebo 11 znakov (napr. TATRSKBX)")
    i = db.insert("partner_ibans", {"company_id": cid, "partner_id": pid, "iban": iban, "note": (data.get("note") or "").strip() or None, "bic": bic})
    db.audit(a.name, cid, "add", "partner_iban", pid, {"iban": iban, "bic": bic})
    return db.one("SELECT * FROM partner_ibans WHERE id=?", (i,))


@app.delete(P + "/c/{cid}/partners/{pid}/ibans/{iid}", tags=["číselníky"])
def partner_iban_delete(cid: int, pid: int, iid: int, c: dict = Depends(company), a: Actor = Depends(full)):
    r = db.one("SELECT * FROM partner_ibans WHERE id=? AND partner_id=? AND company_id=?", (iid, pid, cid))
    if not r:
        raise HTTPException(404, "Účet partnera neexistuje")
    db.run("DELETE FROM partner_ibans WHERE id=?", (iid,))
    db.audit(a.name, cid, "delete", "partner_iban", pid, {"iban": r["iban"]})
    return {"ok": True}


@app.get(P + "/c/{cid}/providers", tags=["číselníky"])
def providers_list(cid: int, c: dict = Depends(company)):
    """Poskytovatelia platieb a ich stále účty 315.x (v každej firme rovnaké), nastavenie PayPalu a terminál pre platby kartou z eKasa."""
    return {"rows": providers.listing(cid), "paypal": providers.paypal(cid), "paypal_suggest": providers.paypal_suggest(cid), "terminal": providers.terminal_account(cid)}


@app.put(P + "/c/{cid}/paypal", tags=["číselníky"])
def paypal_set(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    """PayPal firmy: mode gateway = brána 315.110, mode account = vlastný účet 221.x (account; bez neho prvá voľná analytika), keď klient z PayPalu aj platí."""
    r = providers.set_paypal(cid, str(data.get("mode") or ""), data.get("account"), a.name)
    db.commit()
    return r


@app.get(P + "/c/{cid}/cash-desks", tags=["číselníky"])
def cash_desks(cid: int, c: dict = Depends(company)):
    """Pokladnice firmy: účet 211 alebo 211.x a jeho mena."""
    return bank.cash_desks(cid)


@app.post(P + "/c/{cid}/cash-desks", tags=["číselníky"])
def cash_desk_save(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full), request: Request = None):
    acc = ledger.plain(str(data.get("account") or ""))
    _shown(request, a, cid, db.one("SELECT * FROM cash_desks WHERE company_id=? AND account=?", (cid, acc)), "obj='cash_desk' AND json_extract(detail, '$.account')=?", (acc,))
    r = bank.save_cash_desk(cid, data)
    db.audit(a.name, cid, "save", "cash_desk", r["id"], {"account": r["account"], "currency": r["currency"]})
    return r


@app.delete(P + "/c/{cid}/cash-desks/{did}", tags=["číselníky"])
def cash_desk_delete(cid: int, did: int, c: dict = Depends(company), a: Actor = Depends(full), request: Request = None):
    r = db.one("SELECT * FROM cash_desks WHERE id=? AND company_id=?", (did, cid))
    _shown(request, a, cid, r, "obj='cash_desk' AND obj_id=?", (did,))
    if not r:
        raise HTTPException(404, "Pokladnica neexistuje")
    db.run("DELETE FROM cash_desks WHERE id=?", (did,))
    db.audit(a.name, cid, "delete", "cash_desk", did, {"account": r["account"]})
    return {"ok": True}


@app.get(P + "/c/{cid}/reports/cash-book", tags=["výkazy"])
def cash_book(cid: int, account: str = "211", date_from: str | None = None, date_to: str | None = None, c: dict = Depends(company)):
    """Pokladničná kniha: začiatočný stav, doklady s príjmom, výdajom a zostatkom, obraty a konečný stav; dni so záporným zostatkom."""
    return bank.cash_book(cid, account, date_from or f"{c['year']}-01-01", date_to or f"{c['year']}-12-31")


# ------------------------------------------------------------------ zálohy a export firmy
async def _raw(request: Request) -> bytes:
    """Telo požiadavky (súbor). Samotné spracovanie súboru beží v obyčajnej funkcii, teda v pracovnom vlákne: v async def by kým trvá import neodpovedal
    program nikomu, ani na čítanie."""
    return await request.body()


def office(a: Actor = Depends(full)) -> Actor:
    """Zálohy obsahujú všetky firmy: smie ich len plné oprávnenie, ktoré nie je viazané na jednu firmu (pri prihlasovaní správca)."""
    _admin(a)
    if a.company_id:
        raise HTTPException(403, "Zálohy celého programu nie sú dostupné kľúču jednej firmy")
    return a


@app.get(P + "/backups", tags=["zálohy"])
def backups(a: Actor = Depends(office)):
    """Priečinok záloh, zoznam záloh (najnovšia prvá) a vek poslednej v hodinách."""
    return backup.state()


@app.put(P + "/backups/config", tags=["zálohy"])
def backups_config(data: dict = Body(...), a: Actor = Depends(office)):
    """Priečinok záloh (celá cesta; prázdne = v priečinku údajov) a počet uchovávaných automatických záloh."""
    backup.save_config(data)
    return backup.state()


@app.post(P + "/backups", tags=["zálohy"])
def backups_make(a: Actor = Depends(office)):
    """Záloha hneď: databáza a prílohy všetkých firiem do jedného ZIP súboru."""
    return backup.make("rucna", a.name)          # beží mimo zámku zápisov (FREE), ako automatická záloha: kópia databázy je z vlastného spojenia


@app.get(P + "/backups/{name}", tags=["zálohy"])
def backups_download(name: str, a: Actor = Depends(office)):
    return Response(backup.read(name), media_type="application/zip", headers={"Content-Disposition": _disposition(name)})


@app.post(P + "/backups/{name}/restore", tags=["zálohy"])
def backups_restore(name: str, data: dict = Body(default={}), a: Actor = Depends(office)):
    """Obnova celého programu zo zálohy: všetky firmy sa vrátia do stavu zálohy. Vyžaduje confirm = názov zálohy.
    Pred obnovou sa súčasný stav sám zazálohuje (záloha „pred obnovou“), takže krok sa dá vrátiť."""
    if data.get("confirm") != name:
        raise HTTPException(400, "Obnovu treba potvrdiť názvom zálohy")
    db.commit()
    return backup.restore(name, a.name)


@app.get(P + "/c/{cid}/export/company.zip", tags=["zálohy"])
def export_company(cid: int, c: dict = Depends(company), a: Actor = Depends(full)):
    """Export jednej firmy: všetky jej záznamy (firma.json), zaúčtovaný denník v tvare pre Import denníka (dennik.csv) a prílohy."""
    name = "".join(ch if ch.isalnum() else "-" for ch in c["name"]).strip("-")
    out = backup.export_company(c)
    with db.writing():                  # export sa zapíše do histórie: zmazanie firmy ho vyžaduje
        db.audit(a.name, cid, "export", "company", cid, {"bytes": len(out)})
    return Response(out, media_type="application/zip",
                    headers={"Content-Disposition": _disposition(f"firma-{name}-{dt.date.today().isoformat()}.zip")})


EXPORT_HOURS = 24


@app.delete(P + "/c/{cid}", tags=["firmy"])
def company_delete(cid: int, data: dict = Body(default={}), a: Actor = Depends(full), c: dict = Depends(company)):
    """Zmazanie celej firmy (len správca): všetky jej záznamy, prílohy, história zmien, prístupy a kľúče. Podmienky: export firmy stiahnutý za posledných
    24 hodín (GET export/company.zip) a v tele name = presný názov firmy. Nedá sa vrátiť inak než obnovou celej zálohy programu. V programe ostáva len
    zápis, kto a kedy firmu zmazal, jej názov a IČO a súčty čítania modelom po rokoch."""
    _admin(a)
    if str(data.get("name") or "").strip() != c["name"].strip():
        raise HTTPException(400, "Presný názov firmy na potvrdenie nesedí")
    if not db.one("SELECT 1 AS x FROM audit WHERE company_id=? AND action='export' AND obj='company' AND ts > datetime('now', ?)", (cid, f"-{EXPORT_HOURS} hours")):
        raise HTTPException(400, "Firmu možno zmazať až po exporte: najprv stiahni export firmy (posledných 24 hodín) a odlož ho alebo odovzdaj klientovi")
    c["office"] = db.one("SELECT office FROM companies WHERE id=?", (cid,))["office"]
    waiting = [r["id"] for r in db.q("SELECT id FROM mail_in WHERE company_id=? AND state='held'", (cid,))]
    counts = backup.delete_company(c, a.name)
    db.audit(a.name, None, "delete", "company", cid, {"name": c["name"], "ico": c["ico"], "rows": counts})
    db.commit()
    import shutil
    shutil.rmtree(backup.files_of(cid), ignore_errors=True)        # prílohy až po potvrdení zápisu: zlyhaný zápis ich nesmie stáť
    for mid in waiting:                                             # zadržané správy firmy (celé .eml)
        mailbox._drop(mid)
    return {"ok": True, "rows": counts}


@app.get(P + "/terms", tags=["správa"])
def terms_admin(cid: int | None = None, a: Actor = Depends(office)):
    """Podmienky používania pre správcu: verzia, účinnosť, riadok prevádzkovateľa, súbor, koľko používateľov aktuálnu verziu potvrdilo a kto nie,
    pri koľkých firmách je potvrdenie za firmu; s cid aj potvrdenia pri tej firme."""
    return terms.admin(cid)


@app.put(P + "/terms", tags=["správa"])
def terms_save(data: dict = Body(...), a: Actor = Depends(office)):
    """Verzia (zmena verzie si vypýta nové potvrdenie od všetkých), deň účinnosti a riadok prevádzkovateľa na prihlasovacej karte."""
    before = terms.config()
    r = terms.save_config(data, a.name)
    db.audit(a.name, None, "update", "terms", None, {k: [before[k], r[k]] for k in ("version", "effective", "operator") if before[k] != r[k]})
    return r


@app.post(P + "/terms/file", tags=["správa"])
def terms_upload(body: bytes = Depends(_raw), filename: str = "podmienky.pdf", a: Actor = Depends(office)):
    """Súbor podmienok (telo požiadavky = PDF, najviac 5 MB). Samotné nahratie nové potvrdenia nepýta - to robí zmena verzie."""
    r = terms.save_file(body, filename, a.name)
    db.audit(a.name, None, "update", "terms", None, {"file": r["file_name"], "bytes": len(body)})
    return r


@app.get(P + "/ai/usage", tags=["integrácie"])
def ai_usage(year: int | None = None, a: Actor = Depends(office)):
    """Čítanie dokladov modelom po firmách a kanceláriách za kalendárny rok: volania, tokeny, suma podľa cien uložených pri odoslaní, z nej časť
    na vyúčtovanie (od dňa bill_from v nastavení čítania) a počet firiem kancelárie k 31. 12."""
    return engine.usage(year or dt.date.today().year)


@app.get(P + "/ai/usage.csv", tags=["integrácie"])
def ai_usage_csv(year: int | None = None, a: Actor = Depends(office)):
    u = engine.usage(year or dt.date.today().year)
    buf = io.StringIO(); w = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    num = lambda x: f"{x:.4f}".replace(".", ",")
    w.writerow(["kancelaria", "firma", "ico", "volania", "tokeny_vstup", "tokeny_vystup", "suma", "na_vyuctovanie", "bez_ceny", "zmazana"])
    for r in u["rows"]:
        w.writerow([r["office"], r["name"], r["ico"] or "", r["calls"], r["tokens_in"], r["tokens_out"], num(r["cost"]), num(r["billable"]), r["unpriced"] or 0, r["deleted"] or ""])
    w.writerow([])
    w.writerow(["kancelaria", f"firiem k 31.12.{u['year']}", "", "volania", "", "", "suma", "na_vyuctovanie"])
    for o in u["offices"]:
        w.writerow([o["office"], o["companies"], "", o["calls"], "", "", num(o["cost"]), num(o["billable"])])
    return _file(("\ufeff" + buf.getvalue()).encode("utf-8"), f"citanie-dokladov-{u['year']}.csv", "text/csv; charset=utf-8")


@app.get(P + "/c/{cid}/export/cash-book.xlsx", tags=["výkazy"])
def export_cash_book(cid: int, account: str = "211", date_from: str | None = None, date_to: str | None = None, c: dict = Depends(company)):
    from openpyxl import Workbook
    from openpyxl.styles import Font
    b = bank.cash_book(cid, account, date_from or f"{c['year']}-01-01", date_to or f"{c['year']}-12-31")
    fc = b["currency"] != "EUR"
    wb = Workbook()
    ws = wb.active
    ws.title = f"Pokladňa {account}"[:31]
    ws.append([c["name"], None, f"Pokladničná kniha - účet {account}" + (f" ({b['name']})" if b["name"] else ""), None, None, f"{b['date_from']} - {b['date_to']}", b["currency"]])
    ws.append(["Dátum", "Doklad", "Text", "Partner", "Príjem", "Výdaj", "Zostatok", *(["Príjem EUR", "Výdaj EUR"] if fc else [])])
    ws.append([None, None, "Začiatočný stav", None, None, None, b["opening"]])
    for r in b["rows"]:
        ws.append([dt.date.fromisoformat(r["date"]), r["number"], r["text"], r["partner"], r["in"] or None, r["out"] or None, r["balance"],
                   *([r["eur_in"] or None, r["eur_out"] or None] if fc else [])])
    ws.append([None, None, "Obraty a konečný stav", None, b["total_in"], b["total_out"], b["closing"]])
    for row in (ws[1], ws[2], ws[ws.max_row]):
        for cell in row:
            cell.font = Font(bold=True)
    for col, w in zip("ABCDEFGHI", (11, 15, 44, 28, 13, 13, 13, 13, 13)):
        ws.column_dimensions[col].width = w
    for row in ws.iter_rows(min_row=3):
        row[0].number_format = "DD.MM.YYYY"
        for cell in row[4:]:
            cell.number_format = "#,##0.00"
    buf = io.BytesIO()
    exports.defuse(wb).save(buf)
    return _file(buf.getvalue(), f"pokladnicna_kniha_{account}_{b['date_from']}_{b['date_to']}.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@app.post(P + "/c/{cid}/partners/{pid}/vies", tags=["číselníky"])
def partner_vies(cid: int, pid: int, c: dict = Depends(company), a: Actor = Depends(actor)):
    """Overí IČ DPH partnera vo VIES a výsledok s dátumom uloží k partnerovi."""
    p = db.one("SELECT * FROM partners WHERE id=? AND company_id=?", (pid, cid))
    if not p or not p["ic_dph"]:
        raise HTTPException(400, "Partner nemá IČ DPH")
    r = registers.vies(p["ic_dph"])
    if r["valid"] is not None:
        with db.writing():          # kým služba odpovedala, mohol niekto IČ DPH zmeniť: výsledok patrí len k tomu, ktoré sa overovalo
            if (db.one("SELECT ic_dph FROM partners WHERE id=?", (pid,)) or {}).get("ic_dph") == p["ic_dph"]:
                db.update("partners", pid, {"vies_valid": int(r["valid"]), "vies_checked": r.get("checked"), "vies_name": r.get("name")})
                db.audit(a.name, cid, "vies", "partner", pid, r)
    return {**r, "partner": db.one("SELECT * FROM partners WHERE id=?", (pid,))}


def _lookup(a: Actor, fn, arg: str) -> dict:
    """Hľadanie v registroch; v režime jedného používateľa bez obmedzenia."""
    if not auth.enabled():
        return fn(arg)
    try:
        return registers.limited(str(a.user["id"]) if a.user else a.name, fn, arg)
    except registers.TooMany as e:
        raise HTTPException(429, str(e))


@app.get(P + "/lookup/vies/{vat}", tags=["číselníky"])
def lookup_vies(vat: str, a: Actor = Depends(actor)):
    return _lookup(a, registers.vies, vat)


@app.get(P + "/lookup/ico/{ico}", tags=["číselníky"])
def lookup_ico(ico: str, a: Actor = Depends(actor)):
    """Partner podľa IČO: názov a sídlo z Registra právnických osôb (ŠÚ SR), DIČ z Registra účtovných závierok a IČ DPH
    (SK + DIČ), ak ho potvrdí VIES. Pole vat: valid, none alebo unknown; notes hovorí, čo sa nenašlo."""
    return registers.cached(ico) or _lookup(a, registers.by_ico, ico)


def _bank_rows(cid: int, a: Actor) -> list[dict]:
    """Bankové účty firmy pre toho, kto sa pýta: heslo k PDF výpisom vidí len ten, kto smie účtovať; ostatní len to, či je vyplnené."""
    rows = bank.accounts(cid)
    for r in rows:
        if a.role != "full" and r.pop("statement_password", None):
            r["has_statement_password"] = True
    return rows


@app.get(P + "/c/{cid}/bank-accounts", tags=["číselníky"])
def bank_accounts(cid: int, c: dict = Depends(company), a: Actor = Depends(actor)):
    """Bankové účty firmy: IBAN a účet hlavnej knihy (221 alebo analytika), na ktorý sa účtujú jeho výpisy. Heslo k výpisom posielaným e-mailom
    (statement_password) vidí len ten, kto smie účtovať; ostatní len to, či je vyplnené."""
    return _bank_rows(cid, a)


@app.post(P + "/c/{cid}/bank-accounts", tags=["číselníky"])
def bank_account_save(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full), request: Request = None):
    iban = re.sub(r"\s", "", str(data.get("iban") or "")).upper()
    _shown(request, a, cid, db.one("SELECT * FROM bank_accounts WHERE company_id=? AND iban=?", (cid, iban)), "obj='bank_account' AND json_extract(detail, '$.iban')=?", (iban,))
    r = bank.save_account(cid, data)
    db.audit(a.name, cid, "save", "bank_account", r["id"], {"iban": r["iban"], "account": r["account"]})
    return r


@app.delete(P + "/c/{cid}/bank-accounts/{bid}", tags=["číselníky"])
def bank_account_delete(cid: int, bid: int, c: dict = Depends(company), a: Actor = Depends(full), request: Request = None):
    r = db.one("SELECT * FROM bank_accounts WHERE id=? AND company_id=?", (bid, cid))
    _shown(request, a, cid, r, "obj='bank_account' AND obj_id=?", (bid,))
    if not r:
        raise HTTPException(404, "Bankový účet neexistuje")
    db.run("DELETE FROM bank_accounts WHERE id=?", (bid,))
    db.audit(a.name, cid, "delete", "bank_account", bid, {"iban": r["iban"], "account": r["account"]})
    return {"ok": True}


@app.post(P + "/c/{cid}/centers", tags=["číselníky"])
def center_create(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    i = db.insert("centers", {"company_id": cid, "code": data["code"], "name": data.get("name"),
                              "kind": data.get("kind", "stredisko")})
    db.commit()
    return db.one("SELECT * FROM centers WHERE id=?", (i,))


@app.get(P + "/params", tags=["číselníky"])
def params(a: Actor = Depends(actor)):
    return db.q("SELECT * FROM params ORDER BY key, valid_from")


# ------------------------------------------------------------------ denník
@app.get(P + "/c/{cid}/journal", tags=["denník"])
def journal(cid: int, request: Request, response: Response, c: dict = Depends(company), a: Actor = Depends(actor)):
    """Riadky denníka. tail=N vráti posledných N riadkov; počet a obrat celého filtra sú v hlavičkách X-Total-Count a X-Total-Amount."""
    f = dict(request.query_params)
    st = ledger.journal_stats(cid, f)
    response.headers["X-Total-Count"], response.headers["X-Total-Amount"] = str(st["count"]), str(st["amount"])
    rows = ledger.journal(cid, f)
    if a.role == "client":          # klient s denníkom na čítanie nevidí, kto v kancelárii doklad založil a zaúčtoval (ako v zozname dokladov)
        rows = _client_rows(cid, rows, JOURNAL_CLIENT)
    return rows


def _client_rows(cid: int, rows: list[dict], keep: tuple) -> list[dict]:
    """Riadky denníka alebo pohyby účtu pre klienta s knihami na čítanie: len dohodnuté polia a dva príznaky, podľa ktorých obrazovka robí odkaz.
    has_file: doklad má prílohu, ktorú klient smie otvoriť (len druhy dokladov, ktoré vidí aj v zozname);
    has_pdf: faktúra vystavená v programe (dá sa otvoriť ako PDF); faktúra zapísaná len riadkami denníka PDF nemá."""
    pdf = {x["id"] for x in db.q("SELECT id FROM documents WHERE company_id=? AND kind IN ('FV', 'ZV') AND json_extract(meta, '$.invoice') IS NOT NULL", (cid,))}
    return [{**{k: r.get(k) for k in keep}, "has_file": bool(r.get("file_name")) and r.get("doc_kind") in auth.CLIENT_KINDS, "has_pdf": r.get("doc_id") in pdf} for r in rows]


# Klient s denníkom na čítanie (client_books) dostane z riadka len toto: dátum, doklad, účty, sumu, text, partnera, stredisko a zákazku.
# Kto riadok založil a zaúčtoval, DPH, párovanie a položky k dani z príjmov ostávajú v kancelárii.
JOURNAL_CLIENT = ("id", "doc_id", "status", "date", "doc_number", "doc_kind", "ext_number", "md", "d", "amount", "currency", "fc_amount",
                  "text", "partner", "partner_id", "center", "center_id", "project", "project_id")


JOURNAL_KINDS = ("ID", "PS", "PD", "BV", "MZ")       # druhy dokladov, ktoré sa dajú založiť riadkom v denníku (faktúry majú vlastné formuláre)


def _check_year(c: dict, data: dict, *keys: str) -> None:
    """Preklep v roku (2031 namiesto 2026) by založil nový číselný rad a riadok by zmizol z pohľadu na rok.
    Dátum smie byť v účtovnom roku firmy, rok pred ním alebo po ňom; ďalej len s výslovným potvrdením other_year."""
    if data.get("other_year") or not c.get("year"):
        return
    y = int(c["year"])
    for k in keys:
        v = str(data.get(k) or "")
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", v) and not y - 1 <= int(v[:4]) <= y + 1:
            raise ValueError(f"Dátum {'.'.join(reversed(v.split('-')))} je ďaleko od účtovného roka {y} (preklep?) - zapíše sa len s potvrdením")


def _before_books(cid: int, date: str | None, doc_id: int | None = None) -> None:
    """Riadok s dátumom pred prvým rokom s počiatočnými stavmi by nebol v žiadnom výkaze toho roka: zapíše sa len s potvrdením other_year."""
    first = ledger.books_from(cid, sure=True)
    if first and str(date or first) < first and (db.one("SELECT kind FROM documents WHERE id=?", (doc_id,)) or {}).get("kind") != "PS":
        raise HTTPException(400, f"Dátum {'.'.join(reversed(str(date).split('-')))} je pred prvým účtovným rokom vedeným v programe ({first[:4]}) - riadok by v ňom chýbal. Zapíš dátum účtovania v roku {first[:4]}, deň dodania uveď v texte alebo na doklade; starý dátum sa zapíše len s potvrdením")


OWNED = {"clears_id": "entries", "doc_id": "documents", "partner_id": "partners", "center_id": "centers", "project_id": "centers", "vehicle_id": "vehicles"}


def _owned(cid: int, e: dict) -> None:
    """Id z tela požiadavky musia patriť tejto firme: inak by riadok visel na doklade alebo partnerovi inej firmy."""
    for k, table in OWNED.items():
        if e.get(k) not in (None, ""):
            try:
                ok = db.one(f"SELECT 1 AS x FROM {table} WHERE id=? AND company_id=?", (int(e[k]), cid))
            except (TypeError, ValueError):
                ok = None
            if not ok:
                raise HTTPException(404, "Doklad, partner, stredisko, vozidlo alebo riadok z požiadavky v tejto firme neexistuje")


def _resolve(cid: int, e: dict) -> dict:
    """Rozhranie posiela partnera a stredisko textom; preložíme na id (partner sa založí)."""
    _owned(cid, e)
    if e.get("partner") and not e.get("partner_id"):
        e["partner_id"] = ledger.get_or_create_partner(cid, {"name": e["partner"]})
    for fld in ("center", "project"):
        if e.get(fld) and not e.get(fld + "_id"):
            r = db.one("SELECT id FROM centers WHERE company_id=? AND code=?", (cid, e[fld]))
            if not r:
                r = {"id": db.insert("centers", {"company_id": cid, "code": e[fld], "name": e[fld],
                                                 "kind": "zakazka" if fld == "project" else "stredisko"})}
            e[fld + "_id"] = r["id"]
        if fld in e and e[fld] == "":
            e[fld + "_id"] = None
    if "partner" in e and e["partner"] == "":
        e["partner_id"] = None
    if e.get("vehicle"):
        e["vehicle_id"] = vehicles.get(cid, e["vehicle"])["id"]
    elif "vehicle" in e:
        e["vehicle_id"] = None
    return e


def _seen(cid: int, data: dict, table: str = "documents") -> tuple[str, str, int | None]:
    """Formulár posiela s každým pokusom o uloženie to isté náhodné req_id. Keď sa odpoveď servera stratí a používateľ stlačí uložiť znova,
    dostane záznam z prvého pokusu a nič sa nezapíše dvakrát. Vráti (kľúč, odtlačok obsahu, id už uloženého záznamu)."""
    key = str(data.pop("req_id", None) or "")[:64]
    if not key:
        return "", "", None
    sha = hashlib.sha256(json.dumps({k: v for k, v in data.items() if k not in ("force", "other_year")}, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()
    r = db.one(f"SELECT s.sha, s.obj_id FROM saved_requests s JOIN {table} t ON t.id=s.obj_id AND t.company_id=s.company_id WHERE s.company_id=? AND s.key=?", (cid, key))
    if r and r["sha"] != sha:       # medzi pokusmi sa formulár zmenil: starý výsledok by zmenu zamlčal, nový zápis by bol druhý doklad
        doc = db.one("SELECT number FROM documents WHERE id=?" if table == "documents" else "SELECT d.number FROM entries e JOIN documents d ON d.id=e.doc_id WHERE e.id=?", (r["obj_id"],)) or {}
        raise HTTPException(409, f"Tento formulár už je uložený ako doklad {doc.get('number')} (odpoveď servera sa predtým stratila) a potom sa v ňom niečo zmenilo. Otvor doklad {doc.get('number')} a oprav ho tam")
    return key, sha, r["obj_id"] if r else None


def _saved(cid: int, key: str, sha: str, obj_id: int) -> None:
    if key:
        db.run("DELETE FROM saved_requests WHERE at < datetime('now', '-2 days')")
        db.run("INSERT OR REPLACE INTO saved_requests(company_id, key, sha, obj_id) VALUES (?,?,?,?)", (cid, key, sha, obj_id))
        db.commit()


@app.post(P + "/c/{cid}/entries", tags=["denník"])
def entry_create(cid: int, e: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(actor)):
    """Jeden riadok denníka. Bez doc_id sa priradí k dokladu podľa doc_number, inak vznikne interný doklad.
    Dátum ďalej ako rok od účtovného roka firmy treba potvrdiť (other_year: true). req_id = náhodný kľúč pokusu, opakovanie vráti prvý riadok."""
    with_vat, tax = bool(e.pop("with_vat", None)), e.pop("vat_amount", None)
    key, sha, old = _seen(cid, e, "entries")
    if old:
        return next(r for r in ledger.journal(cid, {"doc_id": db.one("SELECT doc_id FROM entries WHERE id=?", (old,))["doc_id"]}) if r["id"] == old)
    _check_year(c, e, "date")
    e = _resolve(cid, e)
    if not e.get("doc_id"):
        num, kind = str(e.get("doc_number") or "").strip(), str(e.get("kind") or "").strip().upper()
        if not kind and num.upper() in (*JOURNAL_KINDS, "PPD", "VPD"):       # v poli Doklad je len druh (PS, PPD, VPD, BV, MZ, ID) = nový doklad toho druhu
            kind, num = "PD" if num.upper() in ("PPD", "VPD") else num.upper(), ""
        if kind and kind not in ledger.KIND_NAMES:
            raise HTTPException(400, f"Neznámy druh dokladu: {kind} (ručne v denníku: {', '.join(JOURNAL_KINDS)})")
        d = db.one("SELECT id FROM documents WHERE company_id=? AND number=?", (cid, num)) if num else None
        if not d and num:       # vlastné číslo dokladu napísané znova (PS2027, VPD 15): ďalší riadok toho istého dokladu, nie nový doklad
            same = db.q(f"SELECT id FROM documents WHERE company_id=? AND ext_number=? AND kind IN ({','.join('?' * len(JOURNAL_KINDS))}) "
                        "AND source='manual' AND substr(date_issue, 1, 4)=?", (cid, num, *JOURNAL_KINDS, e["date"][:4]))
            d = same[0] if len(same) == 1 else None
        if not d and not kind and num[:2].upper() in JOURNAL_KINDS and not num[2:3].isalpha():
            kind = num[:2].upper()                          # číslo začína druhom dokladu (PS2027 -> počiatočné stavy)
        cash = None
        if not d and kind == "PD":      # pokladničný doklad: príjmový alebo výdavkový podľa strany účtu 211, každý má svoj číselný rad
            cash = "in" if str(e.get("md") or "").startswith("211") else "out" if str(e.get("d") or "").startswith("211") else None
        e["doc_id"] = d["id"] if d else ledger.create_document(
            cid, {"kind": kind or "ID", "date_issue": e["date"], "text": e.get("text"),
                  "number": ledger.next_number(cid, ledger.CASH_SERIES[cash], e["date"]) if cash else None,
                  "meta": {"cash": cash} if cash else None,
                  "ext_number": num or None, "partner_id": e.get("partner_id"),
                  "status": "posted" if a.role == "full" and e.get("status") != "draft" else "proposed"}, a.name)
    _sent_guard(cid, e["doc_id"])
    e["status"] = "posted" if a.role == "full" and e.get("status") != "draft" else "draft"
    host = db.one("SELECT status, source, number, kind, meta FROM documents WHERE id=?", (e["doc_id"],)) or {}
    _system_doc(host, rows=True)
    if host.get("status") == "posted" and _issued(host):
        raise HTTPException(400, f"Do vystavenej faktúry {host['number']} sa riadok v denníku nepridáva - vráť doklad do návrhu a oprav faktúru vo formulári, alebo vystav dobropis")
    if host.get("status") == "posted" and a.role != "full":
        raise HTTPException(403, f"Doklad {host['number']} je zaúčtovaný - riadok do neho doplní účtovník alebo správca")
    if host.get("status") == "posted":
        e["status"] = "posted"              # riadok zaúčtovaného dokladu je zaúčtovaný: doklad a jeho riadky majú jeden stav
    if host.get("status") in ("proposed", "inbox"):
        e["status"] = "draft"               # riadok do návrhu dokladu je návrh: zaúčtuje sa s dokladom, nie pred ním
    if not e.get("other_year"):
        _before_books(cid, e.get("date"), e["doc_id"])
    for k in ("bank_kind", "bank_why", "bank_ok"):       # druh pohybu a schválenie riadka výpisu zapisuje len program
        e.pop(k, None)
    e.pop("clears_id", None) if not unclear.touches({k: ledger.plain(str(e.get(k) or "")) for k in ("md", "d")}) else None
    unclear.prepare(cid, e)
    e["ref"] = ledger.pair_symbol(cid, ledger.plain(e.get("md")), ledger.plain(e.get("d")), e.get("partner_id"), e.get("ref"))
    ask = None if e.pop("force", None) else ledger.paid_twice(cid, [e])
    if ask:
        db.rollback()
        return {"needs_confirm": ask}
    extra = vehicles.journal_rows(c, e)         # riadok s vozidlom: doplní PP a doúčtuje odpočítanú a neodpočítanú DPH
    if with_vat and not extra:
        extra = _vat_row(cid, c, e, tax)
    eid = ledger.add_entry(cid, e, a.name)
    if host.get("status") == "inbox":           # doklad zo schránky s ručným riadkom je návrh, ktorý čaká na schválenie
        db.run("UPDATE documents SET status='proposed' WHERE id=?", (e["doc_id"],))
    for x in extra:
        ledger.add_entry(cid, x, a.name)
    db.commit()
    _saved(cid, key, sha, eid)
    return next(r for r in ledger.journal(cid, {"doc_id": e["doc_id"]}) if r["id"] == eid)


def _vat_row(cid: int, c: dict, e: dict, tax=None) -> list[dict]:
    """Riadok dane k ručne zapísanému základu faktúry (with_vat): prijatá náklad / 321, vystavená 311 / výnos, s kódom DPH so sadzbou.
    Daň počíta to isté miesto ako návrh predkontácie (ledger.build_invoice_entries); vat_amount = daň ako rozdiel sumy s daňou a základu, od výpočtu
    zo základu sa smie líšiť len o zaokrúhlenie. Iný tvar riadka ostáva bez doplnenia."""
    doc = db.one("SELECT * FROM documents WHERE id=? AND company_id=?", (e["doc_id"], cid))
    code = ledger.vat_code(e.get("vat_code")) if e.get("vat_code") else None
    md, d = str(e.get("md") or ""), str(e.get("d") or "")
    if not doc or not code or not code["rate"] or code["side"] not in ("in", "out", "rc") or doc["kind"] not in ("FP", "FV") or not c.get("vat_payer") or e.get("currency"):
        return []
    if tax not in (None, ""):
        tax = ledger.r2(ledger.to_num(tax))
        if abs(tax - ledger.r2(ledger.to_num(e.get("amount")) * code["rate"] / 100)) > 0.011:
            raise HTTPException(400, "Suma DPH nezodpovedá základu a sadzbe")
    counter = "321" if doc["kind"] == "FP" else "311"
    acct, own = (md, d) if doc["kind"] == "FP" else (d, md)
    if not own.startswith(counter) or acct.startswith("343"):
        return []
    rows = ledger.build_invoice_entries(c, {**doc, "partner_id": e.get("partner_id") or doc["partner_id"]}, [{"account": acct, "base": e.get("amount"), "vat_code": code["code"], "rate": code["rate"], "text": e.get("text"), "vat": tax}])
    return [{**r, "doc_id": e["doc_id"], "date": e["date"], "status": e["status"], "ref": e.get("ref") or r.get("ref")} for r in rows if r.get("vat_part") == "D"]


@app.patch(P + "/c/{cid}/entries/{eid}", tags=["denník"])
def entry_update(cid: int, eid: int, e: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(actor)):
    _unposted_only(a, cid, entry_id=eid)
    host = db.one("SELECT d.source, d.id, d.ver FROM entries e JOIN documents d ON d.id=e.doc_id WHERE e.id=? AND e.company_id=?", (eid, cid))
    _system_doc(host, rows=True)
    force = bool(e.pop("force", None))
    if a.role != "full":
        e = {k: v for k, v in e.items() if k != "status" or v == "draft"}
    _sent_row(cid, eid, e, a)
    _issued_row(cid, eid, e)
    unclear.guard_row(cid, eid, e)
    _check_year(c, e, "date")
    if e.get("date") and not e.get("other_year"):
        _before_books(cid, e["date"], (db.one("SELECT doc_id FROM entries WHERE id=? AND company_id=?", (eid, cid)) or {}).get("doc_id"))
    e = _resolve(cid, e)
    was = db.one("SELECT * FROM entries WHERE id=? AND company_id=?", (eid, cid)) or {}
    unclear.prepare(cid, e, was)
    e.pop("_bank_kind", None)
    if was.get("bank_kind") and was["status"] == "draft" and any(k in e and ledger.plain(str(e[k] or "")) != was[k] for k in ("md", "d")):
        e["_bank_kind"] = "hand"
    if e.get("ref"):
        row = {**(db.one("SELECT md, d, partner_id FROM entries WHERE id=? AND company_id=?", (eid, cid)) or {}), **{k: e[k] for k in ("md", "d", "partner_id") if k in e}}
        e["ref"] = ledger.pair_symbol(cid, ledger.plain(row.get("md")), ledger.plain(row.get("d")), row.get("partner_id"), e["ref"])
    if not force and {"md", "d", "partner_id", "ref", "amount"} & set(e):
        cur = db.one("SELECT * FROM entries WHERE id=? AND company_id=?", (eid, cid)) or {}
        ask = ledger.paid_twice(cid, [{**cur, **e}], eid) if any(str(e[k] if e[k] is not None else "") != str(cur.get(k) if cur.get(k) is not None else "") for k in ("md", "d", "partner_id", "ref", "amount") if k in e) else None
        if ask:
            db.rollback()
            return {"needs_confirm": ask}
    ledger.update_entry(cid, eid, e, a.name)
    if {"amount", "fc_amount", "currency", "ref", "md", "d"} & set(e):
        fx.resettle(cid, eid, a.name)          # úhrada v cudzej mene: kurzový rozdiel sa prepočíta
    db.commit()
    # počítadlo zmien dokladu pred touto zmenou a po nej: obrazovka, ktorá ukazovala doc_was, ukazuje po vlastnej zmene doc_ver
    return {**db.one("SELECT * FROM entries WHERE id=?", (eid,)), "doc_was": (host or {}).get("ver"), "doc_ver": (db.one("SELECT ver FROM documents WHERE id=?", ((host or {}).get("id"),)) or {}).get("ver")}


@app.delete(P + "/c/{cid}/entries/{eid}", tags=["denník"])
def entry_delete(cid: int, eid: int, c: dict = Depends(company), a: Actor = Depends(actor)):
    _unposted_only(a, cid, entry_id=eid)
    before = db.one("SELECT * FROM entries WHERE id=? AND company_id=?", (eid, cid))
    if not before:
        raise HTTPException(404, "Riadok neexistuje")
    _system_doc(db.one("SELECT source FROM documents WHERE id=?", (before["doc_id"],)) if before["doc_id"] else None)
    _sent_row(cid, eid, None, a)
    _issued_row(cid, eid, None)
    unclear.guard_row(cid, eid, None)
    link = db.one("SELECT d.number FROM asset_items i JOIN documents d ON d.id=i.doc_id WHERE i.doc_id=? LIMIT 1", (before["doc_id"],))
    if link:        # zmazaný riadok by v evidencii majetku ostal ako zaúčtovaný odpis a po doklade by ostal prázdny obal
        raise HTTPException(400, f"Riadok odpisu vytvorila evidencia majetku - vráť doklad {link['number']} do návrhu a zmaž ho celý, odpis sa tým vráti medzi nezaúčtované")
    db.run("DELETE FROM entries WHERE id=?", (eid,))
    db.run("DELETE FROM entries WHERE company_id=? AND fx_of=?", (cid, eid))       # kurzový rozdiel doúčtovaný k tejto úhrade
    if before["doc_id"] and not db.one("SELECT 1 AS x FROM entries WHERE doc_id=? LIMIT 1", (before["doc_id"],)):
        # posledný riadok dokladu: prázdny doklad neostane medzi zaúčtovanými - vráti sa medzi doklady na spracovanie,
        # kde ho účtovník zmaže alebo mu doplní riadky
        db.run("UPDATE documents SET status='inbox', posted_by=NULL, posted_at=NULL WHERE id=? AND company_id=? AND (status='posted' OR status='proposed' AND kind IN ('FP', 'PD', 'ID'))", (before["doc_id"], cid))
    db.audit(a.name, cid, "delete", "entry", eid, before)
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ doklady
@app.get(P + "/c/{cid}/documents", tags=["doklady"])
def documents(cid: int, response: Response, status: str | None = None, kind: str | None = None, year: int | None = None, all: int = 0,
              c: dict = Depends(company), a: Actor = Depends(actor)):
    """Doklady firmy. Bez `all=1` sú to doklady pracovného roka firmy (alebo `year`) a všetko, čo ešte nie je zaúčtované ani vybavené -
    starší neuhradený návrh sa tak nestratí zo zoznamu. Klient vidí navyše faktúry zo starších rokov, ktoré ešte nie sú
    uhradené alebo vyúčtované (jeho rok sa v januári zmení sám). Hlavička X-Total-Count nesie počet všetkých dokladov firmy."""
    where, args = ["d.company_id=?"], [cid]
    y = year or c.get("year")
    if not all and y and not (status or kind):
        still = clientview.still_open(cid, int(y)) if a.role == "client" else []        # čísla z databázy, nie z požiadavky
        where.append(f"(d.id IN ({','.join(map(str, still))}) OR substr(d.date_issue,1,4)=? OR d.status IN ('inbox','proposed') OR (d.kind IN ('FP','FV') AND EXISTS (SELECT 1 FROM entries e WHERE e.doc_id=d.id AND substr(e.date,1,4)=?)))"); args += [str(y)] * 2      # aj faktúra z minulého roka zaúčtovaná v tomto
    if status:
        where.append("d.status IN (%s)" % ",".join("?" * len(status.split(","))))
        args += status.split(",")
    if kind:
        where.append("d.kind=?"); args.append(kind)
    if a.role == "client":
        where.append("d.kind IN (%s)" % ",".join("?" * len(auth.CLIENT_KINDS)))
        args += auth.CLIENT_KINDS
    rows = db.q(f"""SELECT d.*, p.name AS partner, (SELECT count(*) FROM entries e WHERE e.doc_id=d.id) AS rows
                    FROM documents d LEFT JOIN partners p ON p.id=d.partner_id
                    WHERE {' AND '.join(where)} ORDER BY d.date_issue DESC, d.id DESC LIMIT 5000""", args)
    response.headers["X-Total-Count"] = str(db.one("SELECT count(*) AS n FROM documents WHERE company_id=?", (cid,))["n"])
    sums = {r["doc_id"]: r for r in db.q("""SELECT doc_id, SUM(CASE WHEN d LIKE '321%' THEN amount WHEN md LIKE '321%' THEN -amount ELSE 0 END) AS p,
                                                   SUM(CASE WHEN md LIKE '311%' THEN amount WHEN d LIKE '311%' THEN -amount ELSE 0 END) AS r
                                            FROM entries WHERE company_id=? AND doc_id IS NOT NULL GROUP BY doc_id""", (cid,))}
    for d in rows:
        _fill_total(d, sums.get(d["id"]))
    for d in rows:              # vybavené bez účtovania: dôvod vidí účtovník aj klient
        if d["status"] == "settled" and d["meta"]:
            d["settled"] = (json.loads(d["meta"]).get("settled") or {}).get("reason")
    if a.role != "client":
        busy = set(intake.pending(cid)["pending"])
        for d in rows:          # doklady v schránke: či sa práve čítajú, ako dopadlo čítanie a či ešte čakajú na prečítanie
            if d["status"] == "inbox":
                d["reading"], d["waiting"] = d["id"] in busy, intake.waiting(d)
                if d["meta"] and '"read"' in d["meta"]:
                    d["read"] = (json.loads(d["meta"]).get("read") or {}).get("decision")
        return rows
    for d in rows:              # doklad bez sumy v hlavičke: suma pohľadávky alebo záväzku z jeho riadkov
        if not d["total"]:
            d["total"] = db.one("SELECT coalesce(sum(amount), 0) AS s FROM entries WHERE doc_id=? AND (md LIKE '311%' OR d LIKE '321%' OR md LIKE '211%' OR d LIKE '211%')", (d["id"],))["s"]
    clientview.invoice_states(c, rows)
    for d in rows:
        if d["kind"] == "FV":
            d["ipostar"] = _postar_of(cid, d)
    return [_client_doc(d, a) for d in rows]


CLIENT_HIDDEN = ("prior", "suggest", "suggest_lost", "car", "ai_note", "ai_conf", "entries", "bank", "advances", "created_by", "posted_by", "source", "file_path")


def _client_doc(d: dict, a: Actor) -> dict:
    """Doklad tak, ako ho vidí klient: hlavička, stav a pri vlastnej faktúre jej riadky; bez predkontácie, poznámok a mien účtovníkov."""
    meta = d.get("meta")
    meta = json.loads(meta) if isinstance(meta, str) and meta else meta
    if d.get("ipostar"):
        d = {**d, "ipostar": _client_postar(d["ipostar"], a)}
    return {**{k: v for k, v in d.items() if k not in CLIENT_HIDDEN},
            "meta": {"invoice": meta["invoice"]} if d["kind"] in invoicing.TITLES and (meta or {}).get("invoice") else {"external": True} if ledger.is_external(d) else None}


def _fill_total(d: dict, s: dict | None) -> None:
    """Faktúra zapísaná ručne (riadkami) nemá v hlavičke sumu: doplní sa z riadkov - záväzok na 321 pri prijatej, pohľadávka na 311
    pri vystavenej - aby ju zoznam Doklady ukázal a dala sa podľa sumy nájsť. Len doklady v eurách."""
    if s and not d.get("total") and (d.get("currency") or "EUR") == "EUR" and d["kind"] in ("FP", "FV"):
        t = ledger.r2(s["p"] if d["kind"] == "FP" else s["r"])
        if t:
            d["total"] = t


def _doc(cid: int, did: int) -> dict:
    d = db.one("SELECT d.*, p.name AS partner FROM documents d LEFT JOIN partners p ON p.id=d.partner_id "
               "WHERE d.id=? AND d.company_id=?", (did, cid))
    if not d:
        raise HTTPException(404, "Doklad neexistuje")
    d["meta"] = json.loads(d["meta"]) if d["meta"] else None
    d["entries"] = ledger.journal(cid, {"doc_id": did})
    _fill_total(d, {"p": sum(e["amount"] * (1 if e["d"].startswith("321") else -1 if e["md"].startswith("321") else 0) for e in d["entries"]),
                    "r": sum(e["amount"] * (1 if e["md"].startswith("311") else -1 if e["d"].startswith("311") else 0) for e in d["entries"])})
    if d["kind"] == "FP":       # odpočet DPH presunutý do neskoršieho obdobia (neskoro doručená faktúra)
        d["vat_period"] = next((e["vat_period"] for e in d["entries"] if e.get("vat_period")), None)
    if d["kind"] in ("BV", "PD", "ID"):       # platobné doklady: pri riadku vidno, s čím sa páruje (partner, symbol, faktúra)
        ledger.pairing(cid, d["entries"])
    if d["kind"] == "BV":
        d["bank"] = bank.reconcile(cid, d)
        d["groups"] = bankrows.view(cid, d, d["entries"])
    if d["kind"] == "EK":       # platby kartou: účet terminálu na výber, predvolený podľa firmy
        d["terminal"] = {"account": (d["meta"] or {}).get("card_account") or providers.terminal_account(cid), "list": [{"account": p["account"], "name": p["name"]} for p in providers.ALL if p["kind"] in (providers.TERMINAL, providers.GATEWAY)]}
    if d["kind"] == "ZV":
        d["paid"] = invoicing.advance_paid(cid, d["vs"], d["partner_id"])
        d["linked"] = [{k: v for k, v in l.items() if k != "invoice"} for l in invoicing.linked(cid, did)]
    if d["kind"] == "FV":       # odoslanie cez digitálneho poštára: stav poslednej zásielky a či je prepojenie nastavené
        d["ipostar"] = _postar_of(cid, d)
        if _unclear(cid, did):          # po stratenej odpovedi smie účtovník označiť faktúru ako odoslanú ručne
            d["ipostar"]["unclear"] = True
    if d["kind"] in invoicing.TITLES:
        d["to_pay"] = invoicing.amount_due(d)
    if d["status"] == "inbox" and (d["meta"] or {}).get("read"):
        d["not_ours"] = reader.not_ours(db.one("SELECT * FROM companies WHERE id=?", (cid,)), d["meta"]["read"])
    d["links"] = _links_of_doc(cid, did)
    d["suggest"] = suggest.of(cid, d)
    d["car"] = cars.state(cid, d)
    d["suggest_lost"] = suggest.trace(d["meta"] or {}) if d["status"] not in ("posted", "settled") else []
    d["prior"] = _prior(cid, d)
    if d["kind"] in ("FP", "ZP") and d["partner_id"] and (d["meta"] or {}).get("iban"):       # účet na úhradu z faktúry: overený alebo nový
        d["pay_account"] = {"iban": ledger.norm_iban(d["meta"]["iban"]), **ledger.iban_states(cid, [(d["partner_id"], d["meta"]["iban"])])[0]}
    if d["kind"] == "ZP":
        d["paid"] = invoicing.received_paid(cid, d["vs"], d["partner_id"])
        d["linked"] = [{k: l[k] for k in ("id", "number", "ext_number", "total", "status", "type")} for l in invoicing.received_linked(cid, did)]
    if d["kind"] == "FP" and not (d["meta"] or {}).get("advance_link"):
        d["advances"] = invoicing.open_received(cid, d["partner_id"])
    return d


@app.get(P + "/c/{cid}/documents/{did}", tags=["doklady"])
def document(cid: int, did: int, c: dict = Depends(company), a: Actor = Depends(actor)):
    return _client_doc(_doc(cid, did), a) if a.role == "client" else _doc(cid, did)


def _file_of(cid: int, did: int) -> tuple[dict, Path]:
    """Doklad a cesta k jeho prílohe v priečinku príloh; 404, keď ju nemá."""
    d = _doc(cid, did)

    def there(path: str) -> bool:
        try:
            return Path(path).is_file()
        except OSError:                 # cesta z iného systému sa tu nemusí dať ani overiť
            return False
    if d["file_path"] and not there(d["file_path"]):       # údaje prenesené z iného počítača: príloha je v tunajšom priečinku príloh
        d["file_path"] = str(db.FILES_DIR.joinpath(*[x for x in re.split(r"[\\/]", d["file_path"]) if x][-2:]))
    if not d["file_path"] or not there(d["file_path"]):
        raise HTTPException(404, "Doklad nemá prílohu")
    try:                                # súbor mimo priečinka príloh sa nevydá (cesta v riadku dokladu nie je dôvera)
        Path(d["file_path"]).resolve().relative_to(db.FILES_DIR.resolve())
    except ValueError:
        raise HTTPException(404, "Doklad nemá prílohu")
    return d, Path(d["file_path"])


FILE_CSP = "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:"


@app.get(P + "/c/{cid}/documents/{did}/view", tags=["doklady"])
def document_view(cid: int, did: int, source: int = 0, c: dict = Depends(company)):
    """Čitateľná podoba prílohy, ktorú prehliadač sám nezobrazí: elektronická faktúra (XML), bankový výpis camt.053, Word a Excel.
    source=1 vráti zdrojový text XML. Doklad bez prílohy má kind none."""
    try:
        d, path = _file_of(cid, did)
    except HTTPException as e:
        if e.detail != "Doklad nemá prílohu":
            raise
        return {"kind": "none"}
    data = path.read_bytes()
    if source:
        return {"kind": "text", "text": docview.source(data) if docview.is_xml(data) else "", "why": None}
    return docview.view(data, d["file_name"] or path.name, d["file_mime"])


@app.get(P + "/c/{cid}/documents/{did}/attachment/{n}", tags=["doklady"])
def document_attachment(cid: int, did: int, n: int, c: dict = Depends(company)):
    """Súbor vložený do elektronickej faktúry (n od nuly, poradie z view.files), najčastejšie PDF od dodávateľa."""
    _, path = _file_of(cid, did)
    data = path.read_bytes()
    files = docview.embedded(data) if peppol.is_ubl(data) else []
    if not 0 <= n < len(files):
        raise HTTPException(404, "Príloha vo faktúre nie je")
    x = files[n]
    return Response(x["data"], media_type=x["mime"], headers={"Content-Disposition": _disposition(x["name"], "inline" if x["mime"] in docview.INLINE else "attachment"),
                                                              "X-Content-Type-Options": "nosniff", "Content-Security-Policy": FILE_CSP})


@app.get(P + "/c/{cid}/documents/{did}/file", tags=["doklady"])
def document_file(cid: int, did: int, jpeg: int = 0, c: dict = Depends(company)):
    """Príloha dokladu. jpeg=1 vráti fotku HEIC alebo TIFF ako JPEG, lebo prehliadač tieto formáty nezobrazí."""
    d, path = _file_of(cid, did)
    if jpeg:
        try:
            data = path.read_bytes()
            return Response(reader.image_jpeg(data, reader.sniff(data, d["file_name"] or "") == "heic"), media_type="image/jpeg", headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": FILE_CSP})
        except reader.ReadError as e:
            raise HTTPException(400, str(e))
    # príloha je cudzí súbor: v okne prehliadača sa smie otvoriť len PDF a obrázok; HTML, SVG a XML by bežali ako stránka programu
    mime = (d["file_mime"] or "application/octet-stream").split(";")[0].strip().lower()
    if mime == "application/octet-stream":          # názov bez prípony (príloha z pošty): PDF a obrázok sa poznajú podľa obsahu
        with path.open("rb") as f:
            mime = docview.mime_of(f.read(16)) or mime
    inline = mime in ("application/pdf", "image/png", "image/jpeg", "image/gif", "image/webp", "image/heic", "image/heif", "text/plain")
    return FileResponse(d["file_path"], media_type=mime if inline else "application/octet-stream",
                        headers={"Content-Disposition": _disposition(d["file_name"] or "doklad", "inline" if inline else "attachment"),
                                 "X-Content-Type-Options": "nosniff", "Content-Security-Policy": FILE_CSP})


@app.post(P + "/c/{cid}/documents", tags=["doklady"])
def document_create(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(actor)):
    """Doklad s riadkami. Buď `lines` (účet, základ, kód DPH - riadky denníka sa vyrobia), alebo hotové `entries`.
    post=true zaúčtuje (len rola full), inak ostáva návrh. req_id = náhodný kľúč formulára: opakované odoslanie vráti už uložený doklad."""
    key, sha, old = _seen(cid, data)
    if old:
        return _doc(cid, old)
    _check_year(c, data, "date_issue", "date_tax")
    data = {k: v for k, v in data.items() if k not in ("file_path", "file_mime", "file_name", "status", "ai_note", "ai_conf")}      # tieto polia vypĺňa len program
    _owned(cid, data)
    if data.get("partner") and not data.get("partner_id"):
        p = data["partner"] if isinstance(data["partner"], dict) else {"name": data["partner"]}
        data["partner_id"] = ledger.get_or_create_partner(cid, p, trusted=_by_hand(a))
    if data.get("kind") == "FP" and data.get("partner_id") and str(data.get("ext_number") or "").strip() and not data.get("force"):
        dup = ledger.same_invoice(cid, data["partner_id"], data["ext_number"])
        if dup:         # tá istá faktúra dodávateľa druhý raz: nič sa nezapíše, kým to používateľ nepotvrdí
            return {"needs_confirm": f"Faktúra č. {str(data['ext_number']).strip()} tohto dodávateľa už je v dokladoch ako {dup['number']} "
                                     f"z {'.'.join(reversed(dup['date_issue'].split('-')))} ({_dup_amount(dup, '321')} EUR). Zapísať ešte raz?"}
    fv_src = None
    if data.get("kind") == "FV" and data.get("from_doc"):
        # doklad zo schránky, ktorý firma vystavila mimo programu: zmení sa na vystavenú faktúru, príloha ide s ním. Poradové číslo dostane
        # z radu FVX (rad faktúr programu ostáva súvislý), číslo faktúry je v ext_number; cez poštára sa neposiela (meta.external)
        ext = " ".join(str(data.get("ext_number") or "").split())
        fv_src = _doc(cid, int(data["from_doc"]))
        if fv_src["status"] != "inbox" or fv_src["entries"]:
            raise HTTPException(400, "Na vystavenú faktúru sa dá zmeniť len doklad zo schránky bez riadkov")
        if not ext:
            raise HTTPException(400, "Vystavená faktúra zo schránky potrebuje číslo faktúry tak, ako je na doklade")
        dup = None if data.get("force") else ledger.issued_twice(cid, ext)
        if dup:         # to isté číslo vystavenej faktúry druhý raz: nič sa nezapíše, kým to používateľ nepotvrdí
            return {"needs_confirm": f"Vystavená faktúra č. {ext} už je v dokladoch ako {dup['number']} "
                                     f"z {'.'.join(reversed((dup['date_issue'] or '').split('-')))} ({_dup_amount(dup, '311')} EUR). Zapísať ešte raz?"}
        data = {**{k: v for k, v in data.items() if k != "number"}, "source": fv_src.get("source") or "upload", "meta": {**(data.get("meta") or {}), "external": True}}
    if data.get("kind") == "ZP":        # prijatá zálohová faktúra sa len eviduje
        src = None
        if data.get("from_doc"):        # zo schránky: prečítaný doklad sa zmení na zálohovú faktúru, príloha ide s ním
            src = _doc(cid, int(data["from_doc"]))
            if src["status"] != "inbox" or src["entries"]:
                raise HTTPException(400, "Na zálohovú faktúru sa dá zmeniť len doklad zo schránky bez riadkov")
            data = {**data, "source": src.get("source") or "upload"}
        zp = invoicing.create_received_advance(c, data, a.name)
        if src:
            db.run("DELETE FROM documents WHERE id=?", (src["id"],))
            db.run("UPDATE documents SET file_path=?, file_name=?, file_mime=?, file_hash=?, ai_note=? WHERE id=?",
                   (src.get("file_path"), src.get("file_name"), src.get("file_mime"), src.get("file_hash"), src.get("ai_note"), zp))
            db.audit(a.name, cid, "convert", "document", zp, {"from": src["number"], "kind": "ZP"})
        _saved(cid, key, sha, zp)
        return _doc(cid, zp)
    if data.get("corrects"):            # opravná faktúra prijatá: číslo pôvodnej faktúry (KV oddiel C2, párovanie v saldokonte)
        data["meta"] = {**(data.get("meta") or {}), "corrects": {"number": str(data["corrects"]).strip()}}
    money = data.get("money")           # pokladničný doklad alebo bankový výpis ručne: {account, lines: [{account, in, out, vat_code, vs, ...}]}
    if money:
        kind, acct = data.get("kind"), str(money.get("account") or "").strip()
        if kind not in ("PD", "BV") or not re.fullmatch(r"(211|221)(\.\w+)?", acct) or (kind == "PD") != acct.startswith("211"):
            raise HTTPException(400, "Pokladničný doklad potrebuje účet 211 (alebo jeho analytiku), bankový výpis účet 221 (alebo jeho analytiku)")
        cur = bank.currency_of(cid, acct)       # devízový účet alebo valutová pokladnica: sumy riadkov sú v ich mene
        lines = [_resolve(cid, dict(l)) for l in money.get("lines") or []]
        data["entries"] = ledger.build_money_entries(c, lines, acct, data.get("date_issue") or dt.date.today().isoformat(), data.get("partner_id"), cur)
        if not data["entries"]:
            raise HTTPException(400, "Doklad nemá žiadny riadok so sumou")
        sides = {"in" if e["md"] == acct else "out" for e in data["entries"]}
        if kind == "PD":
            if len(sides) > 1:
                raise HTTPException(400, "Príjmový a výdavkový pokladničný doklad sú samostatné doklady - príjmy a výdaje rozdeľ")
            side = sides.pop()
            data["number"] = ledger.next_number(cid, ledger.CASH_SERIES[side], data.get("date_issue") or dt.date.today().isoformat())
            data["meta"] = {**(data.get("meta") or {}), "cash": side, "account": acct, "currency": cur}
        else:
            data["meta"] = {**(data.get("meta") or {}), "account": acct, "currency": cur, "manual": True}
        data["total"] = ledger.r2(sum(ledger.to_num(l.get("in")) + ledger.to_num(l.get("out")) for l in lines)) if cur == "EUR" else None
    if data.get("kind") == "FP" and (data.get("book_date") or data.get("vat_period")):      # dodanie pred prvým rokom v programe: voľba účtovníka
        book = ledger.book_choice(cid, {**data, "date_issue": data.get("date_issue") or dt.date.today().isoformat()}, data)
        data["meta"] = {**(data.get("meta") or {}), **({"book": book} if book else {})}
    did = ledger.create_document(cid, {**data, "source": data.get("source") or ("api" if a.name.startswith("api:") else "manual")}, a.name)
    if fv_src:
        db.run("DELETE FROM documents WHERE id=?", (fv_src["id"],))
        db.run("UPDATE documents SET file_path=?, file_name=?, file_mime=?, file_hash=?, ai_note=? WHERE id=?",
               (fv_src.get("file_path"), fv_src.get("file_name"), fv_src.get("file_mime"), fv_src.get("file_hash"), fv_src.get("ai_note"), did))
        db.audit(a.name, cid, "convert", "document", did, {"from": fv_src["number"], "kind": "FV", "external": True})
    doc = db.one("SELECT * FROM documents WHERE id=?", (did,))
    if data.get("corrects"):
        doc["pair_ref"] = ledger.digits(str(data["corrects"]))
    entries = data.get("entries")
    if data.get("lines"):
        if not c.get("vat_payer") and any(str(l.get("vat_code") or "").strip() for l in data["lines"]):
            raise HTTPException(400, "Firma nie je platiteľ DPH - riadok nemôže mať kód DPH. Základ zadaj ako sumu s daňou, daň je súčasť nákladu")
        lines = [_resolve(cid, dict(l)) for l in data["lines"]]
        if data.get("country"):         # štát dodávateľa zadaný pri doklade (zahraničná DPH s kódom REF); doplní sa aj partnerovi
            country = str(data["country"]).strip().upper()[:2]
            lines = [{**l, "country": l.get("country") or country} for l in lines]
            db.run("UPDATE partners SET country=? WHERE id=? AND (country IS NULL OR country='' OR country='SK')", (country, doc["partner_id"]))
        entries = ledger.build_invoice_entries(c, doc, lines)
    if entries:
        entries = [_resolve(cid, dict(e)) for e in entries]
        if data.get("kind") != "PS" and not data.get("other_year"):
            for day in {e.get("date") or ledger.booking(cid, doc)["date"] for e in entries}:
                _before_books(cid, day, did)
        ask = ledger.paid_twice(cid, entries) if data.get("kind") in ("PD", "BV", "ID") and not data.get("force") else None
        if ask:
            db.rollback()
            return {"needs_confirm": ask}
        status = "posted" if data.get("post") and a.role == "full" else "draft"
        if status == "posted":          # priame zaúčtovanie má tie isté podmienky ako schválenie návrhu
            rows = [{**e, "partner_id": e.get("partner_id"), "md": str(e.get("md") or ""), "d": str(e.get("d") or "")} for e in entries]
            _partner_or_refuse(cid, did, rows, form=True)
            ask = None if data.get("force") else "\n".join(x for x in (_total_question(doc, rows), _prior_question(cid, doc)) if x)
            if ask:
                db.rollback()
                return {"needs_confirm": ask}
        ledger.post_document(cid, did, entries, status, a.name)
    db.commit()
    _saved(cid, key, sha, did)
    return _doc(cid, did)


def _dup_amount(dup: dict, acct: str) -> str:
    """Suma dokladu do otázky o duplicite: z hlavičky, pri faktúre zapísanej riadkami (bez sumy v hlavičke) z riadkov na 321 alebo 311; slovenský zápis."""
    total = dup.get("total")
    if not total:
        s = db.one("""SELECT coalesce(sum(CASE WHEN substr(d,1,3)=:a THEN amount WHEN substr(md,1,3)=:a THEN -amount ELSE 0 END), 0) AS x FROM entries WHERE doc_id=:d""", {"a": acct, "d": dup["id"]})["x"]
        total = s if acct == "321" else -s
    return f"{total or 0:,.2f}".replace(",", " ").replace(".", ",")


def _invoice_input(cid: int, data: dict, a: Actor, did: int | None = None) -> dict:
    """Partner faktúry musí patriť tejto firme; klient si účet výnosov nevyberá (platí predvolený) a faktúru nezaúčtuje."""
    if data.get("partner_id") and not db.one("SELECT 1 AS x FROM partners WHERE id=? AND company_id=?", (data["partner_id"], cid)):
        raise HTTPException(400, "Partner nepatrí k tejto firme")
    if a.role == "client":          # klient vystavuje (číslo a PDF hneď), nezaúčtuje; vystavenú faktúru už nemení
        if did and (json.loads((db.one("SELECT meta FROM documents WHERE id=? AND company_id=?", (did, cid)) or {}).get("meta") or "{}").get("invoice") or {}).get("issued"):
            raise HTTPException(400, "Vystavenú faktúru už nemožno upraviť - oprav ju opravnou faktúrou")
        adv = cor = None            # pri úprave návrhu ostáva väzba z uloženého návrhu; novú väzbu treba overiť
        if not did and data.get("advance_of"):
            zv = db.one("SELECT id, vs, status FROM documents WHERE id=? AND company_id=? AND kind='ZV'", (data["advance_of"], cid))
            if not zv or zv["status"] != "posted":
                raise HTTPException(400, "Zálohová faktúra neexistuje alebo nie je vystavená")
            if db.one("SELECT 1 AS x FROM entries WHERE company_id=? AND status='draft' AND d LIKE '324%' AND md NOT LIKE '343%' AND ref=?", (cid, zv["vs"])):
                raise HTTPException(400, "Platbu k zálohovej faktúre účtovník ešte neschválil - vyúčtovaciu faktúru vystav až potom, aby na nej bol preddavok odpočítaný správne")
            adv = zv["id"]
        if not did and data.get("corrects"):
            o = db.one("SELECT number, meta FROM documents WHERE id=? AND company_id=? AND kind='FV'", (data["corrects"], cid))
            if not o or invoicing.is_draft_number("FV", o["number"]) or (json.loads(o["meta"] or "{}").get("invoice") or {}).get("type") in ("advance", "credit"):
                raise HTTPException(400, "Opraviť sa dá len vystavená faktúra")
            cor = int(data["corrects"])
        data = {**data, "post": False, "issue": bool(data.get("post") or data.get("issue")), "advance_of": adv, "corrects": cor,
                "lines": [{k: v for k, v in (ln or {}).items() if k not in ("account", "center")} for ln in data.get("lines") or []]}
    else:
        data = {**data, "issue": False}
    return data


def _prior_choice(c: dict, data: dict, a: Actor) -> None:
    """Vystaviť a zaúčtovať faktúru s dodaním pred prvým rokom v programe smie len ten, kto zvolil dátum účtovania; klient faktúru vystaví a dátum zvolí účtovník pri schválení."""
    if a.role == "full" and data.get("post") and not data.get("book_date") and (data.get("kind") or "FV") == "FV" and ledger.booking(c["id"], {**data, "kind": "FV", "meta": None})["first"]:
        raise HTTPException(400, "Dodanie je pred prvým účtovným rokom vedeným v programe - zvoľ dátum účtovania a obdobie DPH")


@app.post(P + "/c/{cid}/invoices", tags=["doklady"])
def invoice_create(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(actor)):
    """Vystavená faktúra (kind FV) alebo zálohová faktúra (kind ZV) z riadkov: text, qty, unit, price, vat_code, account.
    post=true faktúru zaúčtuje (zálohovú len vystaví); číslo a variabilný symbol pridelí číselný rad. req_id ako pri dokladoch."""
    key, sha, old = _seen(cid, data)
    if not old:
        _check_year(c, data, "date_issue", "date_tax")
        _prior_choice(c, data, a)
        new = invoicing.save(c, _invoice_input(cid, data, a), a.name, None, a.role == "full")
        _saved(cid, key, sha, new)
    d = _doc(cid, old or new)
    return _client_doc(d, a) if a.role == "client" else d


@app.put(P + "/c/{cid}/invoices/{did}", tags=["doklady"])
def invoice_update(cid: int, did: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(actor)):
    _check_year(c, data, "date_issue", "date_tax")
    _sent_guard(cid, did)
    _prior_choice(c, data, a)
    d = _doc(cid, invoicing.save(c, _invoice_input(cid, data, a, did), a.name, did, a.role == "full"))
    return _client_doc(d, a) if a.role == "client" else d


@app.delete(P + "/c/{cid}/invoices/{did}", tags=["doklady"])
def invoice_delete(cid: int, did: int, c: dict = Depends(company), a: Actor = Depends(actor)):
    """Zmaže návrh faktúry, ktorý ešte nebol vystavený (má dočasné číslo). Vystavená faktúra sa nemaže - rad faktúr musí ostať súvislý."""
    d = db.one("SELECT * FROM documents WHERE id=? AND company_id=?", (did, cid))
    if not d or d["kind"] not in invoicing.TITLES:
        raise HTTPException(404, "Faktúra neexistuje")
    if d["status"] == "posted" or not invoicing.is_draft_number(d["kind"], d["number"]):
        raise HTTPException(400, "Vystavenú faktúru nemožno zmazať")
    _sent_guard(cid, did)           # návrh, ktorý odišiel staršou verziou programu
    if a.role == "read":
        raise HTTPException(403, "Na túto operáciu treba oprávnenie účtovníka alebo správcu")
    db.run("DELETE FROM entries WHERE doc_id=?", (did,))
    db.run("DELETE FROM documents WHERE id=?", (did,))
    db.audit(a.name, cid, "delete", "document", did, {"number": d["number"]})
    return {"ok": True}


# ------------------------------------------------------------------ pohľad klienta
@app.get(P + "/c/{cid}/client/summary", tags=["klient"])
def client_summary(cid: int, posted_only: int = 0, c: dict = Depends(company)):
    """Prehľad pre klienta: peniaze, pohľadávky, záväzky, výsledok, DPH a odhad dane. posted_only=1 počíta len zo schválených
    dokladov; inak aj z návrhov, ktoré účtovník ešte neschválil (waiting hovorí, koľko ich je)."""
    return clientview.summary(c, bool(posted_only))


@app.get(P + "/c/{cid}/client/charts", tags=["klient"])
def client_charts(cid: int, posted_only: int = 0, c: dict = Depends(company)):
    """Grafy prehľadu klienta: výnosy a náklady po mesiacoch, náklady podľa skupín, výhľad do konca roka a predošlý rok, ak je v programe."""
    return clientview.charts(c, bool(posted_only))


def _report_by(a: Actor, state: dict) -> str:
    """Kto správu pripravil: prihlásený človek kancelárie; klientovi ten, kto ju uvoľnil. V režime jedného používateľa meno z hlavičky X-User, ak je."""
    if a.role == "client":
        return state.get("updated_by") or ""
    return a.user["name"] if a.user else ("" if a.name == "účtovník" else a.name)


def _report_file(c: dict, lang: str) -> str:
    return f"{'Interim_result' if lang == 'en' else 'Priebezny_vysledok'}_{c['year']}_{re.sub(r'[^A-Za-z0-9]+', '_', _plain(c['name'])).strip('_')[:40]}.pdf"


def _plain(text: str) -> str:
    import unicodedata
    return "".join(ch for ch in unicodedata.normalize("NFKD", text or "") if not unicodedata.combining(ch))


@app.get(P + "/c/{cid}/client/report.pdf", tags=["klient"])
def client_report_pdf(cid: int, lang: str = "sk", c: dict = Depends(company), a: Actor = Depends(actor)):
    """Priebežný výsledok roka ako PDF na dve strany: čísla zo schválených dokladov, výhľad do konca roka s doplnkami účtovníka, odhad dane a ako
    k nemu program prišiel. Klient ho dostane, až keď účtovník výhľad pre firmu a rok uvoľnil; kancelária vždy (náhľad). lang=en dá anglické texty."""
    st = clientview.report_state(cid, c["year"])
    if a.role == "client" and not st["released"]:
        raise HTTPException(403, "Priebežný výsledok s výhľadom účtovník pre tento rok ešte neuvoľnil")
    lang = "en" if lang == "en" else "sk"
    try:
        data = clientview.report_data(c)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return Response(client_report.pdf(c, data, lang, _report_by(a, st)), media_type="application/pdf", headers={"Content-Disposition": _disposition(_report_file(c, lang), "inline")})


def _report_recipients(cid: int, c: dict) -> list[dict]:
    """Komu možno správu poslať: aktívni majitelia firmy s adresou (key = číslo používateľa) a e-mail firmy z Nastavení (key = company)."""
    out = [{"key": str(u["id"]), "name": u["name"], "email": u["email"], "owner": True}
           for u in db.q("""SELECT u.id, u.name, u.email FROM users u JOIN user_company uc ON uc.user_id=u.id
                            WHERE uc.company_id=? AND uc.role='owner' AND u.active=1 AND coalesce(u.email, '')<>'' ORDER BY u.name""", (cid,)) if mailer.valid(u["email"])]
    mail = (c.get("email") or "").strip()
    if mailer.valid(mail) and mail.lower() not in {x["email"].lower() for x in out}:
        out.append({"key": "company", "name": c["name"], "email": mail, "owner": False})
    return out


def _report_mail(c: dict, it: dict, lang: str, by: str) -> tuple[str, str]:
    """Predvolený predmet a text sprievodného e-mailu; účtovník ich pred odoslaním môže prepísať."""
    f = lambda x: f"{x:,.0f}".replace(",", "," if lang == "en" else " ")
    y, vh, pvh = c["year"], it["vh"], it["proj_vh"]
    last = dt.date.fromisoformat(it["last_posted"])
    if lang == "en":
        return (f"{c['name']}: interim result {y}",
                f"Hello,\n\nplease find attached the interim result for {y} with the outlook to the end of the year and the income tax estimate.\n\n"
                f"- Revenue so far: {f(it['vynosy'])} EUR\n- Result before tax so far: {'profit' if vh >= 0 else 'loss'} {f(abs(vh))} EUR\n"
                f"- Outlook for the whole of {y}: {'profit' if pvh >= 0 else 'loss'} of about {f(abs(pvh))} EUR\n- Income tax estimate for {y}: {f(it['odhad_dane'])} EUR\n\n"
                f"The figures come from documents booked up to {last.strftime('%d %b %Y')}, so they will still change.\n\nBest regards\n{by}".rstrip())
    return (f"{c['name']}: priebežný výsledok {y}", f"Dobrý deň,\n\n{it['mail']}\n\nS pozdravom\n{by}".rstrip())


@app.get(P + "/c/{cid}/client-report", tags=["klient"])
def client_report_get(cid: int, lang: str = "sk", c: dict = Depends(company), a: Actor = Depends(actor)):
    """Správa pre klienta pri firme a roku, ako ju vidí kancelária: uvoľnenie výhľadu, doplnky, poznámka, výhľad s doplnkami (interim), komu ju
    možno poslať, predvolený text e-mailu a posledné odoslania."""
    st = clientview.report_state(cid, c["year"])
    try:
        it = clientview.outlook(cid, c["year"], dt.date.today().isoformat() if dt.date.today().year == c["year"] else f"{c['year']}-12-31", st)
        ready = str(it.get("last_posted"))[:4] == str(c["year"]) and bool(it["vynosy"] or it["naklady"])
    except ValueError:
        it, ready = None, False
    subject, text = _report_mail(c, it, "en" if lang == "en" else "sk", _report_by(a, st)) if ready else ("", "")
    sent = [{"ts": r["ts"], "actor": r["actor"], **json.loads(r["detail"] or "{}")} for r in
            db.q("SELECT ts, actor, detail FROM audit WHERE company_id=? AND action='send' AND obj='client_report' AND obj_id=? ORDER BY id DESC LIMIT 5", (cid, c["year"]))]
    return {**st, "interim": it, "ready": ready, "recipients": [{**r, "email": r["email"] if r["key"] == "company" else mailer.mask(r["email"])} for r in _report_recipients(cid, c)],
            "mail": mailer.configured(), "mail_clients": mailer.to_clients()["on"], "can_send": a.role == "full", "subject": subject, "text": text, "sent": sent}


@app.put(P + "/c/{cid}/client-report", tags=["klient"])
def client_report_save(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    """Uloží released (výhľad a odhad dane ukázať klientovi), items (doplnky: kind revenue | cost, amount, text) a note. Čo v tele nie je, ostáva."""
    before = clientview.report_state(cid, c["year"])
    try:
        r = clientview.report_save(cid, c["year"], data, a.name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    diff = {k: [before[k], r[k]] for k in ("released", "items", "note") if before[k] != r[k]}
    if diff:
        db.audit(a.name, cid, "update", "client_report", c["year"], diff)
    return r


@app.post(P + "/c/{cid}/client-report/send", tags=["klient"])
def client_report_send(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    """Pošle priebežný výsledok v PDF e-mailom: to = kľúče príjemcov z GET client-report (majitelia firmy, company = e-mail firmy), subject, text,
    lang. Len účtovník a správca, nič sa neposiela samo; odoslanie ostáva v histórii firmy. Odpoveď klienta ide na adresu odosielajúceho."""
    if not mailer.configured():
        raise HTTPException(400, "Odosielanie e-mailov nie je nastavené (DENNIK_SMTP_HOST a DENNIK_MAIL_FROM v prostredí servera)")
    if not mailer.to_clients()["on"]:
        raise HTTPException(403, "E-maily klientom sú vypnuté - zapína ich správca v Nastavenia - Kancelária - E-maily z programu. PDF sa dá stiahnuť.")
    lang = "en" if data.get("lang") == "en" else "sk"
    subject, text = str(data.get("subject") or "").strip(), str(data.get("text") or "").strip()
    if not subject or not text:
        raise HTTPException(400, "E-mail potrebuje predmet aj text")
    pool = {r["key"]: r for r in _report_recipients(cid, c)}
    to = [pool[k] for k in dict.fromkeys(str(k) for k in data.get("to") or []) if k in pool]
    if not to:
        raise HTTPException(400, "Vyber aspoň jedného príjemcu")
    st = clientview.report_state(cid, c["year"])
    try:
        rep_data = clientview.report_data(c)
    except ValueError as e:
        raise HTTPException(400, str(e))
    pdf = client_report.pdf(c, rep_data, lang, _report_by(a, st))
    done, failed = [], []
    for r in to:
        try:
            mailer.send_now(r["email"], subject[:200], text[:6000], [(_report_file(c, lang), pdf, "application/pdf")], (a.user or {}).get("email"))
            done.append(r)
        except ValueError as e:
            failed.append(f"{r['name']}: {e}")
    if done:
        with db.writing():
            db.audit(a.name, cid, "send", "client_report", c["year"], {"to": [f"{r['name']} <{mailer.mask(r['email'])}>" for r in done], "subject": subject[:200], "lang": lang,
                                                                      "result": rep_data["interim"]["proj_vh"], "tax": rep_data["interim"]["odhad_dane"]})
    if not done:
        raise HTTPException(400, "E-mail sa nepodarilo odoslať: " + "; ".join(failed)[:400])
    return {"sent": len(done), "failed": failed}


@app.get(P + "/c/{cid}/client/payments", tags=["klient"])
def client_payments(cid: int, c: dict = Depends(company)):
    """Záväzky na úhradu (aj neschválené prijaté faktúry, approved=false), pohľadávky a DPH za uzavreté obdobia."""
    return clientview.payments(c)


@app.post(P + "/c/{cid}/client/sepa", tags=["klient"])
def client_sepa(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(actor)):
    """Príkaz SEPA (pain.001) na položky vybrané kľúčom zo zoznamu client/payments; from_iban = účet firmy, date = deň splatnosti príkazu.
    new_ok = používateľ potvrdil platbu na účty, ktoré sú len z faktúry (iban_checked = false); bez toho sa príkaz s nimi odmietne."""
    if a.role not in ("full", "client"):
        raise HTTPException(403, "Na túto operáciu treba oprávnenie účtovníka alebo správcu")
    xml, skipped = clientview.sepa(c, _payer(cid, c, data.get("from_iban")), [str(k) for k in data.get("keys") or []], data.get("date"), a.name, data.get("new_ok") is True)
    return Response(xml, media_type="application/xml", headers={"Content-Disposition": _disposition("uhrady.xml"),
                                                                "X-Skipped": urllib.parse.quote("; ".join(skipped))})


@app.get(P + "/c/{cid}/documents/{did}/invoice.pdf", tags=["doklady"])
def invoice_pdf(cid: int, did: int, lang: str = "sk", c: dict = Depends(company)):
    """Faktúra alebo zálohová faktúra v PDF s QR kódom PAY by square; lang=en dá anglické popisy."""
    d = db.one("SELECT * FROM documents WHERE id=? AND company_id=?", (did, cid))
    if not d or d["kind"] not in invoicing.TITLES:
        raise HTTPException(404, "Faktúra neexistuje")
    if ledger.is_external(d):
        raise HTTPException(404, OUTSIDE + " (jej podoba je v prílohe dokladu)")
    partner = db.one("SELECT * FROM partners WHERE id=?", (d["partner_id"],)) or {}
    en = lang == "en"
    name = f"{('Invoice' if en else 'Faktura') if d['kind'] == 'FV' else ('Advance_invoice' if en else 'Zalohova_faktura')}_{d['ext_number']}.pdf"
    return Response(invoicing.pdf(invoicing.company_for(c, d), partner, d, "en" if en else "sk"), media_type="application/pdf", headers={"Content-Disposition": _disposition(name, "inline")})


@app.get(P + "/c/{cid}/documents/{did}/qr.svg", tags=["doklady"])
def invoice_qr(cid: int, did: int, c: dict = Depends(company)):
    d = db.one("SELECT * FROM documents WHERE id=? AND company_id=?", (did, cid))
    code = invoicing.payment_qr(invoicing.company_for(c, d), d) if d else None
    if not code:
        raise HTTPException(404, "QR kód sa nedá vyrobiť - skontroluj IBAN firmy v Nastaveniach")
    return Response(invoicing.qr_svg(code), media_type="image/svg+xml")


@app.post(P + "/c/{cid}/documents/{did}/advance-invoice", tags=["doklady"])
def advance_invoice(cid: int, did: int, c: dict = Depends(company), a: Actor = Depends(full)):
    """Faktúra k prijatej platbe zo zálohovej faktúry: na sumu prijatých platieb, ku ktorým ešte nebola vyhotovená."""
    return _doc(cid, invoicing.advance_invoice(c, did, a.name))


@app.post(P + "/c/{cid}/documents/{did}/received-payment-invoice", tags=["doklady"])
def received_payment_invoice(cid: int, did: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    """Daňový doklad dodávateľa k zaplatenému preddavku (ext_number = jeho číslo) k prijatej zálohovej faktúre."""
    return _doc(cid, invoicing.received_payment_invoice(c, did, data.get("ext_number") or "", a.name))


@app.post(P + "/c/{cid}/documents/{did}/settle-advance", tags=["doklady"])
def settle_advance(cid: int, did: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    """Zúčtuje zaplatenú prijatú zálohovú faktúru (zp_id) s vyúčtovacou faktúrou dodávateľa: 321/314 a oprava dane 314/343."""
    invoicing.settle_received(c, did, int(data["zp_id"]), a.name)
    return _doc(cid, did)


@app.patch(P + "/c/{cid}/documents/{did}", tags=["doklady"])
def document_update(cid: int, did: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(actor)):
    """Oprava hlavičky dokladu: partner (meno alebo partner_id), ext_number, vs, date_issue, date_tax, date_due, text, pri návrhu aj total.
    vat_period (RRRR-MM, len prijatá faktúra) presunie odpočet dane do neskoršieho obdobia; prázdna hodnota ho vráti do obdobia dodania.
    Riadky denníka s pôvodným dátumom, partnerom a párovacím symbolom dokladu sa zmenia s hlavičkou (aj obdobie DPH podľa dátumu dodania).
    Zaúčtovaný doklad smie opraviť len rola full. Ak by zmena VS odpárovala úhradu, odpoveď nesie needs_confirm a nič sa nezmení,
    kým požiadavka nepríde s force=true."""
    doc = _doc(cid, did)
    if doc["status"] == "posted" and a.role != "full":
        raise HTTPException(403, "Zaúčtovaný doklad smie opraviť len účtovník s plným oprávnením")
    _system_doc(doc)
    _check_year(c, data, "date_issue", "date_tax")
    if "partner" in data and "partner_id" not in data:
        name = str(data["partner"] or "").strip()
        data["partner_id"] = ledger.get_or_create_partner(cid, {"name": name}) if name else None
    r = ledger.update_document_header(cid, did, data, a.name, bool(data.get("force")))
    if r.get("needs_confirm"):
        db.rollback()
        return r
    db.commit()
    return {**_doc(cid, did), **r}


@app.post(P + "/c/{cid}/documents/{did}/copy", tags=["doklady"])
def document_copy(cid: int, did: int, c: dict = Depends(company), a: Actor = Depends(actor)):
    return _doc(cid, ledger.copy_document(cid, did, a.name))


def _to_propose(cid: int, did: int) -> dict:
    doc = db.one("SELECT * FROM documents WHERE id=? AND company_id=?", (did, cid))
    if not doc or doc["status"] == "posted":
        raise HTTPException(400, "Doklad neexistuje alebo je už zaúčtovaný")
    if doc["status"] == "settled":
        raise HTTPException(400, "Doklad je vybavený bez účtovania - najprv ho vráť na spracovanie")
    _sent_guard(cid, did)
    return doc


def _rows_print(did: int) -> list[tuple]:
    """Riadky dokladu tak, ako ich číta účtovník: podľa nich sa pozná, či nový návrh niečo zmenil."""
    return [tuple(r.values()) for r in db.q("SELECT md, d, amount, coalesce(vat_code, '') v, coalesce(text, '') t, coalesce(pp, 0) pp, coalesce(center_id, 0) c FROM entries WHERE doc_id=? ORDER BY id", (did,))]


@app.post(P + "/c/{cid}/documents/{did}/propose", tags=["doklady"])
def document_propose_again(cid: int, did: int, c: dict = Depends(company), a: Actor = Depends(actor)):
    """Navrhne predkontáciu (história partnera, pravidlá, voliteľne model) a uloží ju ako návrh; doterajšie riadky návrhu nahradí.
    Keď doklad riadky už má a firma má model povolený, opýta sa modelu vždy - účtovník chce iný návrh. Volanie modelu nedrží zámok zápisov.
    proposal v odpovedi hovorí, čo sa stalo: same = riadky vyšli rovnaké, before a after = počet riadkov, engine = kto navrhol."""
    _unposted_only(a, cid, doc_id=did)
    doc = _to_propose(cid, did)
    log: list = []
    pr = ai.propose(cid, doc, log=log, ask=bool(_rows_print(did)))
    with db.writing():
        engine.write_log(log, did)
    with db.writing():
        now = _to_propose(cid, did)
        if (now["ver"] or 0) != (doc["ver"] or 0):          # kým model odpovedal, doklad niekto zmenil: jeho zmena sa neprepíše
            raise HTTPException(409, "Doklad sa medzitým zmenil, návrh sa nezapísal - otvor ho znova a návrh zopakuj")
        before = _rows_print(did)
        _write_proposal(cid, c, now, pr)
        after = _rows_print(did)
        out = {**_doc(cid, did), "proposal": {"same": before == after, "before": len(before), "after": len(after), "engine": pr["engine"]}}
    return out


def document_propose(cid: int, did: int, c: dict, a: Actor) -> dict:
    """Návrh pri prevzatí elektronickej faktúry (_ubl_document): v transakcii toho, kto doklad zakladá."""
    doc = _to_propose(cid, did)
    _write_proposal(cid, c, doc, ai.propose(cid, doc))
    db.commit()
    return _doc(cid, did)


def _write_proposal(cid: int, c: dict, doc: dict, pr: dict) -> None:
    did = doc["id"]
    entries = ledger.build_invoice_entries(c, doc, pr["lines"])
    if not entries:     # doklad bez sumy (napr. zadaný ručne v denníku): návrh by zmazal jeho riadky a nič nedal namiesto nich
        raise HTTPException(400, "Doklad nemá sumu, z ktorej by sa dala navrhnúť predkontácia - riadky ostali bez zmeny")
    ledger.post_document(cid, did, entries, "draft", "ai")
    # upozornenia z čítania dokladu a z elektronickej faktúry (preddavok, zľava, duplicita) platia ďalej, nový návrh ich nesmie zahodiť
    meta = json.loads(doc["meta"]) if doc.get("meta") else {}
    flags = [*((meta.get("read") or {}).get("flags") or []), *(meta.get("flags") or [])]
    note = f"[{pr['engine']}] {pr['note']}" + ("; " if " | POZOR: " in pr["note"] else " | POZOR: " if flags else "") + "; ".join(flags) if flags else f"[{pr['engine']}] {pr['note']}"
    db.run("UPDATE documents SET ai_note=?, ai_conf=? WHERE id=?", (note, min(pr["confidence"], 0.5) if meta.get("flags") else pr["confidence"], did))
    db.audit("ai", cid, "propose", "document", did, pr)


ROW_FIELDS = ("date", "text", "md", "d", "amount", "partner_id", "center_id", "project_id", "vat_code", "vat_part", "vat_period", "vat_country", "vat_rate", "vat_base",
              "pp", "op", "dppo_note", "dppo_row", "ref", "ref_d", "vehicle_id", "currency", "fc_amount", "fx_rate", "clears_id")


@app.put(P + "/c/{cid}/documents/{did}/entries", tags=["doklady"])
def document_rows(cid: int, did: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(actor)):
    """Nastaví riadky nezaúčtovaného dokladu na zoznam entries (prázdny = vymaže celý návrh, doklad sa vráti medzi doklady na spracovanie).
    Obrazovka tak maže návrh naraz a vracia zmazané riadky späť."""
    rows = data.get("entries")
    if not isinstance(rows, list) or len(rows) > 2000:
        raise HTTPException(400, "entries je zoznam riadkov dokladu")
    _unposted_only(a, cid, doc_id=did)
    d = _doc(cid, did)
    if d["status"] not in ("inbox", "proposed"):
        raise HTTPException(400, "Riadky sa takto menia len pri nezaúčtovanom doklade")
    _system_doc(d, rows=True)
    _sent_guard(cid, did)
    if not rows and d["kind"] in invoicing.TITLES and (d["meta"] or {}).get("invoice"):
        raise HTTPException(400, "Riadky faktúry vystavenej v programe vznikajú z formulára faktúry - uprav faktúru, alebo ju zmaž")
    if db.one("SELECT 1 AS x FROM asset_items WHERE doc_id=? LIMIT 1", (did,)):
        raise HTTPException(400, "Riadky dokladu odpisov sa nemenia ručne - sumy sú z karty majetku")
    new = []
    for r in rows:
        if not isinstance(r, dict) or r.get("fx_of"):       # kurzový rozdiel si program doúčtuje sám
            continue
        e = {k: r[k] for k in ROW_FIELDS if r.get(k) not in (None, "")}
        _owned(cid, e)
        if e.get("currency") and e.get("fc_amount"):
            e.pop("amount", None)
        _before_books(cid, e.get("date"), did)
        new.append(e)
    before = [{k: e.get(k) for k in ("text", "md", "d", "amount", "vat_code")} for e in d["entries"]]
    db.run("UPDATE schedule_items SET paid_entry_id=NULL WHERE paid_entry_id IN (SELECT id FROM entries WHERE doc_id=? AND company_id=?)", (did, cid))
    ledger.post_document(cid, did, new, "draft", a.name)
    if not new:
        db.run("UPDATE documents SET status='inbox' WHERE id=? AND company_id=?", (did, cid))
    db.audit(a.name, cid, "rows", "document", did, {"number": d["number"], "before": before, "after": len(new)})
    db.commit()
    return _doc(cid, did)


@app.post(P + "/c/{cid}/documents/{did}/vehicle-rows", tags=["doklady"])
def document_vehicle_rows(cid: int, did: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(actor)):
    """Prepočíta riadky nezaúčtovaného dokladu podľa režimu vozidla z evidencie (vehicle_id): odpočítaná a neodpočítaná DPH, nedaňová časť.
    Ponúka to pole car.recalc dokladu; program to sám nikdy neurobí."""
    _unposted_only(a, cid, doc_id=did)
    d = db.one("SELECT * FROM documents WHERE id=? AND company_id=?", (did, cid))
    if not d or d["status"] not in ("inbox", "proposed"):
        raise HTTPException(400, "Riadky sa takto menia len pri nezaúčtovanom doklade")
    _system_doc(d, rows=True)
    _owned(cid, {"vehicle_id": data.get("vehicle_id")})
    if not data.get("vehicle_id"):
        raise HTTPException(400, "Chýba vozidlo")
    before = _rows_print(did)
    ledger.post_document(cid, did, cars.rows_for(cid, d, int(data["vehicle_id"])), "draft", a.name)
    db.audit(a.name, cid, "rows", "document", did, {"number": d["number"], "vehicle_id": int(data["vehicle_id"]), "before": before, "after": _rows_print(did)})
    db.commit()
    return _doc(cid, did)


@app.post(P + "/c/{cid}/documents/{did}/suggest", tags=["doklady"])
def document_suggest(cid: int, did: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(actor)):
    """Účtovník odmietol návrh do evidencie (obj: asset, vehicle, schedule); off=false ho vráti."""
    _staff(a)
    _doc(cid, did)
    suggest.dismiss(cid, did, str(data.get("obj") or ""), bool(data.get("off", True)))
    db.audit(a.name, cid, "suggest", "document", did, {"obj": data.get("obj"), "off": bool(data.get("off", True))})
    db.commit()
    return _doc(cid, did)


@app.post(P + "/c/{cid}/documents/{did}/post", tags=["doklady"])
def document_post(cid: int, did: int, data: dict = Body(default={}), c: dict = Depends(company), a: Actor = Depends(full)):
    """Schválenie návrhu - riadky dokladu sa stanú zaúčtovanými. Keď riadky faktúry nedávajú sumu z hlavičky, odpoveď nesie
    needs_confirm a nič sa nezaúčtuje, kým požiadavka nepríde s force=true."""
    if not db.one("SELECT 1 FROM entries WHERE doc_id=?", (did,)):
        raise HTTPException(400, "Doklad nemá žiadne riadky")
    _partner_or_refuse(cid, did)
    doc = db.one("SELECT * FROM documents WHERE id=? AND company_id=?", (did, cid)) or {}
    if doc.get("status") == "posted" and not db.one("SELECT 1 AS x FROM entries WHERE doc_id=? AND status<>'posted' LIMIT 1", (did,)):
        # druhé schválenie toho istého dokladu nič nemení - nezapíše druhý záznam do histórie a povie, kto ho zaúčtoval.
        # To isté stlačenie tým istým človekom tesne po sebe (dvojklik) dostane doklad bez chyby.
        fresh = db.one("SELECT 1 AS x FROM documents WHERE id=? AND posted_by=? AND posted_at > datetime('now', '-15 seconds')", (did, a.name))
        if fresh:
            return _doc(cid, did)
        when = (doc.get("posted_at") or "")[:16]
        raise HTTPException(409, f"Doklad {doc.get('number') or did} už zaúčtoval(a) {doc.get('posted_by') or 'niekto iný'} ({when} UTC) - nič sa nezmenilo")
    lines = bankrows.applies(doc)
    ask = None if data.get("force") else "\n".join(x for x in (bankrows.question(cid, doc) if lines else _unclear_question(cid, doc), _total_question(doc, db.q("SELECT * FROM entries WHERE doc_id=?", (did,))), _prior_question(cid, doc), _car_question(cid, doc)) if x)
    if ask:
        return {"needs_confirm": ask}
    if lines:
        bankrows.release(cid, doc, a.name)
    ledger.post_document(cid, did, None, "posted", a.name)
    return _doc(cid, did)


@app.post(P + "/c/{cid}/documents/{did}/rows/approve", tags=["doklady"])
def statement_rows_approve(cid: int, did: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    """Schválenie riadkov výpisu v návrhu: ids = riadky, mode = group (skupina), pairs (označené páry) alebo one (jeden riadok); off=true schválenie zruší.
    Skupina s účtom, ktorý firma ešte nepoužila, sa neschváli, kým ho účtovník nepotvrdí (rows/confirm-account). Po poslednom riadku sa výpis zaúčtuje."""
    ids, mode = data.get("ids"), str(data.get("mode") or "one")
    if not isinstance(ids, list) or not ids or not all(isinstance(i, int) for i in ids) or mode not in ("group", "pairs", "one"):
        raise HTTPException(400, "ids je zoznam riadkov výpisu, mode je group, pairs alebo one")
    if not data.get("force") and not data.get("off") and mode != "group":
        ask = ledger.paid_twice(cid, db.q(f"SELECT * FROM entries WHERE doc_id=? AND id IN ({','.join('?' * len(ids))})", (did, *ids)), did, whole_doc=True)
        if ask:
            return {"needs_confirm": ask}
    r = bankrows.approve(cid, did, ids, a.name, mode, bool(data.get("off")))
    db.commit()
    return {**_doc(cid, did), **r}


@app.post(P + "/c/{cid}/documents/{did}/rows/confirm-account", tags=["doklady"])
def statement_account_confirm(cid: int, did: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    """Účtovník potvrdí účet, ktorý sa vo firme použije prvýkrát; skupina s ním sa potom dá schváliť."""
    d = _doc(cid, did)
    acct = ledger.plain(str(data.get("account") or ""))
    if not d.get("groups") or acct not in {g["account"] for g in d["groups"]["groups"]}:
        raise HTTPException(400, "Účet nie je v žiadnej skupine tohto výpisu")
    bankrows.confirm_account(cid, acct, a.name)
    db.commit()
    return _doc(cid, did)


def _unclear_question(cid: int, d: dict) -> str | None:
    """Doklad s riadkami bez účtu: pred zaúčtovaním povie, koľko ich ostane nevyjasnených a v akej sume."""
    rows = unclear.rows(cid, "e.doc_id=?", (d["id"],))
    if not rows:
        return None
    out, inn = [r for r in rows if r["out"]], [r for r in rows if not r["out"]]
    part = lambda rs, a: f"{len(rs)} v sume {cars._money(ledger.r2(sum(r['amount'] for r in rs)))} na {a}" if rs else ""
    return f"Doklad {d['number']}: nevyjasnené platby ostanú na overenie - {' a '.join(x for x in (part(out, ledger.UNCLEAR_OUT), part(inn, ledger.UNCLEAR_IN)) if x)}. Zaúčtovať?"


def _prior(cid: int, d: dict) -> dict | None:
    """Faktúra s dodaním pred prvým účtovným rokom vedeným v programe: ku ktorému dňu a do ktorého obdobia DPH ide, s vetou pre obrazovku."""
    b = ledger.booking(cid, d)
    if not b["first"]:
        return None
    day = lambda x: ".".join(reversed(x.split("-")))
    natural = d["date_tax"] or d["date_issue"]
    per, y = b["vat_period"] or natural[:7], b["first"][:4]
    vat_rows = db.one("SELECT 1 AS x FROM entries WHERE doc_id=? AND vat_code IS NOT NULL LIMIT 1", (d["id"],))
    text = f"Dodanie {day(natural)} je pred prvým účtovným rokom vedeným v programe ({y}). Doklad sa účtuje v roku {b['date'][:4]} k {day(b['date'])}; účet (náklad alebo výnos bežného roka, alebo výsledok minulých rokov) volí účtovník."
    tax = "" if not vat_rows else (f"DPH je v období {per[5:]}/{per[:4]}, za ktoré program priznanie nepodáva - daň patrí do priznania zo starého programu, alebo zvoľ iné obdobie." if per < b["first"][:7]
                                   else f"DPH je v období {per[5:]}/{per[:4]}.")
    stale = db.one("SELECT 1 AS x FROM entries WHERE doc_id=? AND date<? LIMIT 1", (d["id"], b["first"]))
    return {**b, "text": text, "tax": tax, "stale": "Riadky majú ešte starý dátum a vo výkazoch chýbajú - zvoľ dátum účtovania v hlavičke dokladu." if stale else ""}


def _prior_question(cid: int, d: dict) -> str | None:
    p = _prior(cid, d)
    if not p or p["chosen"]:
        return None
    per = p["vat_period"] or (d["date_tax"] or d["date_issue"])[:7]
    return (f"Doklad {d['number']}: dodanie je pred prvým rokom vedeným v programe ({p['first'][:4]}). Zaúčtuje sa k {'.'.join(reversed(p['date'].split('-')))}, DPH v období {per[5:]}/{per[:4]}. "
            "Dátum účtovania a obdobie DPH zmeníš v hlavičke dokladu. Zaúčtovať takto?")


def _car_question(cid: int, d: dict) -> str | None:
    warn = cars.state(cid, d)["warn"]
    return f"Doklad {d['number']}: {warn}. Zaúčtovať napriek tomu?" if warn else None


def _total_question(d: dict, rows: list[dict]) -> str | None:
    gap = ledger.total_gap(d, rows)
    return None if gap is None else (f"Doklad {d['number']}: suma v hlavičke je {cars._money(d['total'])}, riadky dávajú {cars._money(gap)}. Skontroluj riadky a DPH. Zaúčtovať napriek tomu?")


def _partner_or_refuse(cid: int, did: int, rows: list[dict] | None = None, form: bool = False) -> None:
    """Faktúra sa neschváli, kým jej riadok na 311 alebo 321 nemá partnera: saldokonto bez partnera sa nedá párovať ani upomínať.
    form = doklad práve vzniká z formulára a odmietnutím zanikne: hláška nemenuje jeho číslo a odkazuje na pole Partner, nie na hlavičku."""
    d = db.one("SELECT kind, number FROM documents WHERE id=? AND company_id=?", (did, cid))
    acct = ledger.no_partner_account(d["kind"], rows or db.q("SELECT md, d, partner_id FROM entries WHERE doc_id=?", (did,))) if d else None
    if acct and form:
        raise HTTPException(400, f"Faktúra má riadok na účte {acct} bez partnera - vyplň pole Partner, založí sa aj v adresári. Nič sa neuložilo")
    if acct:
        raise HTTPException(400, f"Doklad {d['number']} má riadok na účte {acct} bez partnera - doplň partnera cez Upraviť hlavičku, založí sa aj v adresári")


# ------------------------------------------------------------------ cestovné náhrady
def _staff(a: Actor) -> None:
    if a.role not in ("full", "draft"):
        raise HTTPException(403, "Cestovné náhrady vedie účtovník")


@app.get(P + "/c/{cid}/trips", tags=["cestovné náhrady"])
def trips(cid: int, c: dict = Depends(company)):
    return {"rows": travel.listing(cid, c["year"]), "rates": {"stravne": db.param("cestovne.stravne", "9999-12-31", travel.STRAVNE), "km": db.param("cestovne.km", "9999-12-31", travel.KM)}}


@app.get(P + "/c/{cid}/trips/{tid}", tags=["cestovné náhrady"])
def trip(cid: int, tid: int, c: dict = Depends(company)):
    return travel.get(cid, tid)


@app.get(P + "/c/{cid}/trip-countries", tags=["cestovné náhrady"])
def trip_countries(cid: int, c: dict = Depends(company)):
    """Základné sadzby zahraničného stravného podľa krajín (opatrenie MF SR č. 401/2012 Z. z.), zdroj a deň overenia."""
    return travel.countries()


@app.get(P + "/c/{cid}/trips/{tid}/statement.pdf", tags=["cestovné náhrady"])
def trip_pdf(cid: int, tid: int, c: dict = Depends(company)):
    """Vyúčtovanie pracovnej cesty na podpis (PDF, jedna strana)."""
    t = travel.get(cid, tid)
    return Response(travel.pdf(c, tid), media_type="application/pdf", headers={"Content-Disposition": _disposition(f"Vyuctovanie_{t['number']}.pdf", "inline")})


# ------------------------------------------------------------------ doklady pri karte majetku a pri zmluve
LINK_OBJ = {"asset": ("assets", "inv_no || ' ' || name"), "schedule": ("schedules", "name"), "vehicle": ("vehicles", "plate || coalesce(' ' || nullif(name, ''), '')")}


def _links_of_doc(cid: int, did: int) -> list[dict]:
    out = []
    for l in db.q("SELECT id, obj, obj_id FROM doc_links WHERE company_id=? AND doc_id=?", (cid, did)):
        table, label = LINK_OBJ[l["obj"]]
        o = db.one(f"SELECT {label} AS label FROM {table} WHERE id=? AND company_id=?", (l["obj_id"], cid))
        if o:
            out.append({**l, "label": o["label"]})
    return out


@app.get(P + "/c/{cid}/links", tags=["doklady"])
def links(cid: int, obj: str, obj_id: int, c: dict = Depends(company)):
    """Doklady pripojené ku karte majetku (obj=asset) alebo k zmluve (obj=schedule)."""
    return db.q("""SELECT l.id AS link_id, d.id, d.number, d.kind, d.ext_number, d.text, d.total, d.status, d.file_name FROM doc_links l
                   JOIN documents d ON d.id=l.doc_id WHERE l.company_id=? AND l.obj=? AND l.obj_id=? ORDER BY d.date_issue, d.id""", (cid, obj, obj_id))


@app.post(P + "/c/{cid}/links", tags=["doklady"])
def link_create(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(actor)):
    """Pripojí doklad (doc_id alebo number = interné číslo dokladu) ku karte majetku alebo k zmluve."""
    _staff(a)
    obj = data.get("obj")
    if obj not in LINK_OBJ or not db.one(f"SELECT 1 FROM {LINK_OBJ[obj][0]} WHERE id=? AND company_id=?", (data.get("obj_id"), cid)):
        raise HTTPException(400, "Doklad sa pripája ku karte majetku, k vozidlu alebo k zmluve tejto firmy")
    d = db.one("SELECT id FROM documents WHERE company_id=? AND (id=? OR number=?)", (cid, data.get("doc_id"), str(data.get("number") or "").strip()))
    if not d:
        raise HTTPException(400, "Doklad s týmto číslom vo firme nie je")
    if not db.one("SELECT 1 FROM doc_links WHERE obj=? AND obj_id=? AND doc_id=?", (obj, data["obj_id"], d["id"])):
        db.insert("doc_links", {"company_id": cid, "obj": obj, "obj_id": data["obj_id"], "doc_id": d["id"], "created_by": a.name})
    return links(cid, obj, data["obj_id"], c)


@app.delete(P + "/c/{cid}/links/{lid}", tags=["doklady"])
def link_delete(cid: int, lid: int, c: dict = Depends(company), a: Actor = Depends(actor)):
    _staff(a)
    db.run("DELETE FROM doc_links WHERE id=? AND company_id=?", (lid, cid))
    return {"ok": True}


@app.post(P + "/c/{cid}/trips/calc", tags=["cestovné náhrady"])
def trip_calc(cid: int, data: dict = Body(...), c: dict = Depends(company)):
    """Výpočet bez zápisu: stravné po dňoch, vozidlo, ostatné výdavky, preddavok, doplatok."""
    return travel.calc(data)


@app.post(P + "/c/{cid}/trips", tags=["cestovné náhrady"])
def trip_create(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(actor)):
    _staff(a)
    t = travel.save(cid, data, a.name)
    if data.get("from_doc"):                # doklad zo schránky ako prvý riadok vyúčtovania
        t = travel.add_document(cid, t["id"], int(data["from_doc"]), a.name)
    return t


@app.put(P + "/c/{cid}/trips/{tid}", tags=["cestovné náhrady"])
def trip_update(cid: int, tid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(actor)):
    _staff(a)
    return travel.save(cid, data, a.name, tid)


@app.post(P + "/c/{cid}/trips/{tid}/documents/{did}", tags=["cestovné náhrady"])
def trip_add_document(cid: int, tid: int, did: int, c: dict = Depends(company), a: Actor = Depends(actor)):
    _staff(a)
    return travel.add_document(cid, tid, did, a.name)


@app.post(P + "/c/{cid}/trips/{tid}/post", tags=["cestovné náhrady"])
def trip_post(cid: int, tid: int, c: dict = Depends(company), a: Actor = Depends(full)):
    _check_year(c, {"d": travel.get(cid, tid)["end"][:10]}, "d")
    return travel.post(c, tid, a.name)


@app.post(P + "/c/{cid}/trips/{tid}/unpost", tags=["cestovné náhrady"])
def trip_unpost(cid: int, tid: int, c: dict = Depends(company), a: Actor = Depends(full)):
    return travel.unpost(cid, tid, a.name)


@app.delete(P + "/c/{cid}/trips/{tid}", tags=["cestovné náhrady"])
def trip_delete(cid: int, tid: int, c: dict = Depends(company), a: Actor = Depends(actor)):
    _staff(a)
    travel.delete(cid, tid, a.name)
    return {"ok": True}


def _trip_guard(did: int) -> None:
    t = db.one("SELECT number FROM trips WHERE doc_id=?", (did,))
    if t:
        raise HTTPException(400, f"Doklad patrí k cestovnému vyúčtovaniu {t['number']} - vráť ho do návrhu tam (Evidencie - Cestovné náhrady)")


@app.post(P + "/c/{cid}/documents/{did}/settle", tags=["doklady"])
def document_settle(cid: int, did: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(actor)):
    """Vybaviť bez účtovania: doklad, ktorý sa neúčtuje (zmluva, objednávka, doklad inej firmy, duplicita), ostáva v evidencii aj s prílohou
    a dôvodom, ale už nie je medzi dokladmi na spracovanie. Návrh riadkov, ak nejaký má, sa zahodí."""
    _unposted_only(a, cid, doc_id=did)
    d = _doc(cid, did)
    reason = str(data.get("reason") or "").strip()
    if d["status"] not in ("inbox", "proposed"):
        raise HTTPException(400, "Bez účtovania sa dá vybaviť len doklad zo schránky alebo návrh")
    _sent_guard(cid, did)
    if any(e["status"] == "posted" for e in d["entries"]):
        raise HTTPException(400, "Doklad má zaúčtované riadky - najprv ho vráť do návrhu")
    if len(reason) < 3:
        raise HTTPException(400, "Napíš dôvod, prečo sa doklad neúčtuje")
    db.run("DELETE FROM entries WHERE doc_id=?", (did,))
    meta = {**(d["meta"] or {}), "settled": {"reason": reason[:300], "by": a.name, "at": dt.datetime.now().isoformat(timespec="minutes")}}
    db.run("UPDATE documents SET status='settled', ai_conf=NULL, meta=? WHERE id=?", (json.dumps(meta, ensure_ascii=False), did))
    db.audit(a.name, cid, "settle", "document", did, {"number": d["number"], "reason": reason[:300]})
    return _doc(cid, did)


@app.post(P + "/c/{cid}/documents/{did}/unsettle", tags=["doklady"])
def document_unsettle(cid: int, did: int, c: dict = Depends(company), a: Actor = Depends(actor)):
    """Vráti doklad vybavený bez účtovania medzi doklady na spracovanie (do schránky)."""
    _unposted_only(a, cid, doc_id=did)
    d = _doc(cid, did)
    if d["status"] != "settled":
        raise HTTPException(400, "Doklad nie je vybavený bez účtovania")
    tr_ = ((d["meta"] or {}).get("settled") or {}).get("trip_id")
    if tr_ and db.one("SELECT 1 FROM trips WHERE id=? AND company_id=?", (tr_, cid)):
        raise HTTPException(400, "Doklad je riadkom cestovného vyúčtovania - odober ho tam (Evidencie - Cestovné náhrady)")
    meta = {k: v for k, v in (d["meta"] or {}).items() if k != "settled"}
    db.run("UPDATE documents SET status='inbox', meta=? WHERE id=?", (json.dumps(meta, ensure_ascii=False) if meta else None, did))
    db.audit(a.name, cid, "unsettle", "document", did, {"number": d["number"]})
    return _doc(cid, did)


@app.post(P + "/c/{cid}/documents-bulk/post", tags=["doklady"])
def documents_post_bulk(cid: int, data: dict = Body(default={}), c: dict = Depends(company), a: Actor = Depends(full)):
    """Hromadné schválenie návrhov: zoznam ids, alebo všetky do date_to, alebo všetky s all=true. Nevyjasnené riadky výpisov sa zaúčtujú na 378.999 a 379.999 a čakajú na vyjasnenie.
    Prázdny alebo chýbajúci zoznam bez date_to a all neschváli nič."""
    if "ids" not in data and not data.get("date_to") and not data.get("all"):
        raise HTTPException(400, "Nie je vybraný žiadny doklad na schválenie")
    return ledger.bulk_post(cid, data.get("ids") if "ids" in data else None, data.get("date_to"), a.name, data.get("vers"))


@app.post(P + "/c/{cid}/close-month", tags=["doklady"])
def close_month(cid: int, period: str, c: dict = Depends(company), a: Actor = Depends(full)):
    """Mesačný krok jedným klikom: predpisy zo zmlúv splatné do konca mesiaca + schválenie všetkých návrhov do konca mesiaca."""
    _, end = vat.period_bounds(period)
    n = schedules.post_all_due(cid, end, a.name)
    res = ledger.bulk_post(cid, None, end, a.name)
    db.audit(a.name, cid, "close-month", "period", None, {"period": period, "schedule_docs": n, **res})
    db.commit()
    return {"period": period, "schedule_documents": n, **res}


@app.post(P + "/c/{cid}/documents/{did}/unpost", tags=["doklady"])
def document_unpost(cid: int, did: int, c: dict = Depends(company), a: Actor = Depends(full)):
    _trip_guard(did)
    _system_doc(db.one("SELECT source FROM documents WHERE id=? AND company_id=?", (did, cid)))
    _sent_guard(cid, did)
    unclear.guard_unpost(cid, did)
    ledger.post_document(cid, did, None, "draft", a.name)
    db.audit(a.name, cid, "unpost", "document", did)
    db.commit()
    return _doc(cid, did)


@app.delete(P + "/c/{cid}/documents/{did}", tags=["doklady"])
def document_delete(cid: int, did: int, c: dict = Depends(company), a: Actor = Depends(actor)):
    _unposted_only(a, cid, doc_id=did)
    d = _doc(cid, did)
    if d["status"] == "posted":
        raise HTTPException(400, "Zaúčtovaný doklad treba najprv vrátiť do návrhu")
    _system_doc(d)
    if d["kind"] in invoicing.TITLES and (d.get("meta") or {}).get("invoice") and not invoicing.is_draft_number(d["kind"], d["number"]):
        # faktúra vystavená programom má číslo, ktoré už môže mať odberateľ: rad musí ostať súvislý, opravuje sa dobropisom
        raise HTTPException(400, "Vystavenú faktúru nemožno zmazať - oprav ju opravnou faktúrou (dobropisom)")
    _sent_guard(cid, did)
    db.run("UPDATE schedule_items SET paid_entry_id=NULL WHERE paid_entry_id IN (SELECT id FROM entries WHERE doc_id=? AND company_id=?)", (did, cid))
    db.run("DELETE FROM entries WHERE doc_id=? AND company_id=?", (did, cid))
    db.run("DELETE FROM documents WHERE id=? AND company_id=?", (did, cid))
    db.run("UPDATE schedule_items SET doc_id=NULL WHERE doc_id=?", (did,))
    db.run("UPDATE asset_items SET doc_id=NULL WHERE doc_id=?", (did,))
    db.run("DELETE FROM doc_links WHERE doc_id=?", (did,))
    db.audit(a.name, cid, "delete", "document", did, {"number": d["number"], "file": d.get("file_name")})
    db.commit()
    _drop_file(d.get("file_path"))
    return {"ok": True}


def _drop_file(path: str | None) -> bool:
    """Súbor zmazaného dokladu: zmaže sa, ak leží v priečinku príloh a nenesie ho iný doklad (výpis z PDF, zálohová faktúra zo schránky).
    Volá sa až po potvrdení transakcie; zálohy programu staršie súbory obsahujú ďalej."""
    if not path or db.one("SELECT 1 FROM documents WHERE file_path=?", (path,)):
        return False
    try:
        p = Path(path).resolve()
        if db.FILES_DIR.resolve() in p.parents and p.is_file():
            p.unlink()
            return True
    except OSError:
        pass
    return False


def _store_file(cid: int, data: bytes, filename: str) -> dict:
    safe = "".join(ch if ch.isalnum() or ch in "._- " else "_" for ch in filename)[-120:]
    path = db.FILES_DIR / str(cid) / f"{secrets.token_hex(4)}_{safe}"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return {"file_path": str(path), "file_name": filename,
            "file_mime": mimetypes.guess_type(filename)[0] or "application/octet-stream"}


def _ubl_side(c: dict, inv: dict, received: bool) -> tuple[bool, dict]:
    mine = (c.get("ic_dph") or "").replace(" ", "")
    issued = not received and bool(mine) and (inv["supplier"].get("ic_dph") or "").replace(" ", "") == mine
    other = inv["customer"] if issued else inv["supplier"]
    return issued, {**other, "iban": None if issued else inv.get("iban")}


def _ubl_duplicate(cid: int, c: dict, data: bytes, received: bool = False) -> dict | None:
    """Doklad s tým istým číslom faktúry od toho istého partnera, ktorý už vo firme je (v akomkoľvek stave, aj návrh)."""
    inv = peppol.parse(data)
    issued, other = _ubl_side(c, inv, received)
    pid = ledger.find_partner(cid, other)
    if not pid or not inv.get("number"):
        return None
    return db.one("SELECT id, number, status FROM documents WHERE company_id=? AND kind=? AND partner_id=? AND ext_number=?",
                  (cid, "FV" if issued else "FP", pid, inv["number"]))


def _ubl_document(cid: int, c: dict, a: Actor, data: bytes, base: dict, received: bool = False, inv: dict | None = None, issued: bool | None = None) -> dict:
    """Faktúra alebo dobropis v UBL (Peppol): založí partnera a doklad v schránke a navrhne predkontáciu.
    received=True je doklad doručený zo siete (vždy prijatá faktúra), inak sa smer určí podľa IČ DPH dodávateľa."""
    if inv is None:
        inv = peppol.parse(data)
        issued, other = _ubl_side(c, inv, received)
    else:                               # údaje z fakturačného programu klienta (billing.py) majú ten istý tvar a smer je známy
        other = {**(inv["customer"] if issued else inv["supplier"]), "iban": None if issued else inv.get("iban")}
    pid = ledger.get_or_create_partner(cid, other)
    if inv.get("billing_ref") and (inv["type"] == "credit_note" or inv["type_code"] in ("381", "384") or (inv["total"] or 0) < 0):
        inv["corrects"] = {"number": inv["billing_ref"]}       # opravná faktúra: KV oddiel C a párovanie s pôvodnou faktúrou
    did = ledger.create_document(cid, {**base, "kind": "FV" if issued else "FP", "ext_number": inv["number"],
                                       "vs": inv["vs"] or "".join(ch for ch in (inv["number"] or "") if ch.isdigit())[-10:],
                                       "partner_id": pid, "date_issue": inv["date_issue"], "date_tax": inv["date_tax"],
                                       "date_due": inv["date_due"], "total": inv["total"], "currency": inv["currency"],
                                       "text": inv["lines"][0]["name"] if inv["lines"] else inv.get("note"),
                                       "source": "peppol", "status": "inbox", "meta": {**inv, "external": True} if issued else inv}, a.name)
    db.commit()
    out = document_propose(cid, did, c, a)
    flags = list(inv.pop("source_flags", None) or [])
    if abs(inv.get("doc_allowance") or 0) >= 0.005:
        flags.append(f"faktúra má zľavu alebo prirážku na úrovni dokladu ({inv['doc_allowance']:.2f}), návrh je z riadkov bez nej")
    if abs(inv.get("prepaid") or 0) >= 0.005:
        flags.append(f"faktúra odpočítava zaplatený preddavok ({inv['prepaid']:.2f}), návrh je na celú sumu - zúčtuj preddavok")
    if not issued and (dup := ledger.same_invoice(cid, pid, inv["number"], did)):       # iný zápis čísla alebo partnera než pri ručnom zápise: upozorní, nezastaví
        flags.append(f"tá istá faktúra už možno je v dokladoch ako {dup['number']} (číslo {dup['ext_number']}) - porovnaj ich a duplicitu vybav bez účtovania")
    if flags:               # návrh nesedí so sumou na úhradu: nesmie prejsť hromadným schválením bez pozretia
        inv["flags"] = flags
        db.run("UPDATE documents SET meta=?, ai_conf=min(coalesce(ai_conf, 0.5), 0.5), ai_note=coalesce(ai_note || ' | ', '') || ? WHERE id=?",       # oddeľovač, podľa ktorého náhľad ukáže upozornenie vo vlastnom rámčeku
               (json.dumps({**inv, "external": True} if issued else inv, ensure_ascii=False), "POZOR: " + "; ".join(flags), did))
        db.commit()
        out = _doc(cid, did)
    return out


def _mrp_payroll(cid: int, c: dict, a: Actor, data: bytes, filename: str, by_employee: bool) -> dict:
    _check_year(c, {"date_issue": payroll.read_mrp(data, by_employee)["date"]}, "date_issue")
    did = payroll.import_mrp(c, data, a.name, by_employee, lambda: _store_file(cid, data, filename))
    db.commit()
    return _doc(cid, did)


@app.post(P + "/c/{cid}/import/mrp-payroll", tags=["doklady"])
def import_mrp_payroll(cid: int, body: bytes = Depends(_raw), filename: str = "map_pu.dbf", by_employee: int = 0,
                       c: dict = Depends(company), a: Actor = Depends(actor)):
    """Mzdy z MRP: telo požiadavky je súbor map_pu*.dbf (MRP Mzdy - Výstupy - Export do PÚ). Vznikne návrh mzdového dokladu
    k poslednému dňu mesiaca; by_employee=1 dá riadok za každého zamestnanca, inak sú riadky spočítané po položkách.
    Odpoveď je doklad, v meta.payroll sú súčty (k výplate, poisťovne, daň) a upozornenia. Ten istý mesiac sa druhýkrát nenačíta."""
    return _mrp_payroll(cid, c, a, body, filename, bool(by_employee))


@app.post(P + "/c/{cid}/inbox", tags=["doklady"])
def inbox(cid: int, body: bytes = Depends(_raw), filename: str = "doklad", kind: str = "FP",
          c: dict = Depends(company), a: Actor = Depends(actor)):
    """Príjem dokladu (telo požiadavky = súbor). Peppol/UBL XML sa rozparsuje a navrhne sa predkontácia,
    camt.053 sa naimportuje ako bankový výpis, export miezd z MRP (map_pu*.dbf) dá návrh mzdového dokladu,
    PDF/obrázok sa uloží do schránky na spracovanie. Klientovi sa vráti len potvrdenie prijatia (bez predkontácie)."""
    if a.role != "client":
        return _inbox(cid, body, filename, kind, c, a)
    r = _inbox(cid, body, filename, kind if kind in auth.CLIENT_KINDS else "FP", c, a)
    return {k: r.get(k) for k in ("id", "kind", "number", "status", "file_name")} if isinstance(r, dict) else {"ok": True}


def _inbox(cid: int, data: bytes, filename: str, kind: str, c: dict, a: Actor):
    if not data:
        raise HTTPException(400, "Prázdny súbor")
    _quota(cid, c, len(data))
    return _inbox_bytes(cid, data, filename, kind, c, a)


def _inbox_archive(cid: int, data: bytes, filename: str, kind: str, c: dict, a: Actor) -> dict:
    """Archív (zip, rar, 7z): každý súbor ide tou istou cestou ako samostatne nahratý. Súbor, ktorý sa nedá prijať, ostatné nezastaví.
    Limity na jeden súbor a na firmu platia aj pre rozbalený obsah, nielen pre archív."""
    out = {"archive": filename, "documents": [], "skipped": []}
    files = reader.unpack(data, filename)
    _quota(cid, c, 0, sum(len(b) for _, b in files))
    for name, blob in files:
        if len(blob) > UPLOAD_MB * 2 ** 20:
            out["skipped"].append({"name": name, "reason": _too_big(len(blob))})
            continue
        if reader.sniff(blob, name) in ("zip", "rar", "7z"):
            out["skipped"].append({"name": name, "reason": "archív v archíve sa nerozbaľuje"})
            continue
        db.run("SAVEPOINT clen")
        try:
            r = _inbox_bytes(cid, blob, name, kind, c, a, True)
            d = r if "number" in r else _doc(cid, r["doc_id"]) if r.get("doc_id") else None
            out["documents"].append({k: d.get(k) for k in ("id", "kind", "number", "status", "file_name")} if d else {"file_name": name})
        except (ValueError, HTTPException) as e:
            try:
                db.run("ROLLBACK TO clen")
            except sqlite3.OperationalError:      # člen medzitým potvrdil transakciu (bankový výpis): niet čo vracať
                pass
            out["skipped"].append({"name": name, "reason": str(getattr(e, "detail", e))})
        try:
            db.run("RELEASE clen")
        except sqlite3.OperationalError:
            pass
    if not out["documents"] and not out["skipped"]:
        raise HTTPException(400, "Archív je prázdny")
    return out


def _inbox_bytes(cid: int, data: bytes, filename: str, kind: str, c: dict, a: Actor, nested: bool = False):
    what = reader.sniff(data, filename)
    if what in ("zip", "rar", "7z"):
        if nested:
            raise HTTPException(400, "Archív v archíve sa nerozbaľuje")
        return _inbox_archive(cid, data, filename, kind, c, a)
    if what == "xml":
        limits.xml(data)                # skôr, než ho ktorýkoľvek rozbor načíta celý do pamäte
    head = data[:3000]
    if b"camt.053" in head or b"BkToCstmrStmt" in head:
        return bank.import_statement(cid, data, filename, a.name, a.role == "full", store=lambda: _store_file(cid, data, filename))
    if data[:2] == b"PK" and filename.lower().endswith(".xlsx"):
        for parse, imp in ((imports.parse_ekasa, imports.import_ekasa), (imports.parse_ekasa_detail, imports.import_ekasa_detail)):
            try:
                parse(data)
            except Exception:
                continue
            r = imp(c, data, file_name=filename, actor=a.name)
            db.commit()
            return _doc(cid, r["doc_id"])
    if payroll.is_mrp(data):            # MRP mzdy: export zaúčtovania do PÚ (map_pu*.dbf) -> návrh mzdového dokladu
        return _mrp_payroll(cid, c, a, data, filename, False)
    if peppol.is_ubl(data) and (dup := _ubl_duplicate(cid, c, data)):
        raise HTTPException(400, f"Táto faktúra už je v programe ako doklad {dup['number']} - druhýkrát sa nenačíta")
    digest = hashlib.sha256(data).hexdigest()
    # malý súbor (pod 2 kB) sa za ten istý berie len s rovnakým názvom: krátke doklady z jednej šablóny môžu mať rovnaký obsah
    same = db.one("SELECT number, file_name FROM documents WHERE company_id=? AND file_hash=? ORDER BY id LIMIT 1", (cid, digest)) if len(data) >= 2048 else \
        db.one("SELECT number, file_name FROM documents WHERE company_id=? AND file_hash=? AND file_name=? ORDER BY id LIMIT 1", (cid, digest, filename))
    if same:        # ten istý súbor druhý raz (bajt po bajte): druhý doklad by sa zaúčtoval dvakrát
        raise HTTPException(400, f"Tento súbor už v dokladoch je ako {same['number']} ({same['file_name'] or 'príloha'}) - druhýkrát sa nenahráva")
    base = _store_file(cid, data, filename)
    if peppol.is_ubl(data):
        return _ubl_document(cid, c, a, data, base)
    did = ledger.create_document(cid, {**base, "kind": kind, "text": filename, "source": "upload", "status": "inbox"}, a.name)
    db.run("UPDATE documents SET file_hash=? WHERE id=?", (digest, did))
    if not nested:
        db.commit()
    if what in intake.READABLE and engine.config()["auto"]:       # PDF, sken, fotka: prečíta sa na pozadí (model len keď ho má firma povolený)
        intake.enqueue(cid, did, a.name)
    return _doc(cid, did)


# ------------------------------------------------------------------ zoznam účtov platiteľov DPH (app/fsiban.py)
@app.get(P + "/fs-iban", tags=["číselníky"])
def fs_iban_state(a: Actor = Depends(actor)):
    """Zoznam bankových účtov, ktoré platitelia DPH oznámili Finančnej správe: či je načítaný, ku ktorému dňu platí, počty."""
    return fsiban.state()


@app.post(P + "/fs-iban/update", tags=["číselníky"])
def fs_iban_update(a: Actor = Depends(full)):
    """Stiahne aktuálny zoznam z Finančnej správy (denný export, asi 13 MB) a postaví ho nanovo. Inak to robí nočná úloha."""
    try:
        r = fsiban.update()
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:      # noqa: BLE001 - sieť alebo server Finančnej správy
        raise HTTPException(400, f"Zoznam účtov z Finančnej správy sa nepodarilo stiahnuť: {e}")
    if r.get("busy"):
        raise HTTPException(409, "Zoznam sa práve sťahuje - počkaj na výsledok")
    return r


@app.get(P + "/c/{cid}/partners/{pid}/fs-ibans", tags=["číselníky"])
def partner_fs_ibans(cid: int, pid: int, c: dict = Depends(company)):
    """Účty partnera voči zoznamu Finančnej správy: stav každého účtu z adresára (listed, not_listed, no_accounts, no_list) a účty, ktoré
    má partner v zozname a v adresári chýbajú. applies = partner má slovenské IČ DPH (inak sa neoveruje nič)."""
    p = db.one("SELECT id, ic_dph FROM partners WHERE id=? AND company_id=?", (pid, cid))
    if not p:
        raise HTTPException(404, "Partner neexistuje")
    mine = ledger.partner_ibans(cid).get(pid, [])
    st = fsiban.state()
    listed = fsiban.accounts_of(p["ic_dph"]) if re.fullmatch(r"SK\d{10}", re.sub(r"\s", "", (p["ic_dph"] or "").upper())) else None
    return {"state": st, "applies": listed is not None, "ibans": {i: fsiban.check(p["ic_dph"], i) for i in mine} if listed is not None else {},
            "missing": [i for i in (listed or []) if i not in mine]}


# ------------------------------------------------------------------ pravidlá návrhu predkontácie (app/rules.py)
def _rule_scope(cid: int, rid: int | None, data: dict | None, a: Actor) -> int | None:
    """Rozsah, v ktorom sa mení: None = kancelária (len správca), inak firma z cesty. Pri existujúcom pravidle rozhoduje jeho riadok."""
    if rid is not None:
        r = db.one("SELECT company_id FROM proposal_rules WHERE id=? AND active>=0", (rid,))
        if not r or r["company_id"] not in (None, cid):
            raise HTTPException(404, "Pravidlo neexistuje")
        office_rule = r["company_id"] is None
    else:
        office_rule = (data or {}).get("scope") == "office"
    if office_rule:
        _admin(a)
        return None
    return cid


@app.get(P + "/c/{cid}/rules", tags=["číselníky"])
def rules_list(cid: int, c: dict = Depends(company)):
    """Pravidlá návrhu predkontácie: pravidlá firmy a pravidlá kancelárie (platia pre všetky firmy), každé v poradí svojho zoznamu.
    V návrhu platí: história partnera, pravidlá so vzorom textu (firma, potom kancelária), pravidlá len podľa partnera (firma, potom
    kancelária), kľúčové slová programu."""
    return {"company": rules.rows(cid), "office": rules.rows(None)}


@app.post(P + "/c/{cid}/rules", tags=["číselníky"])
def rule_create(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    """Nové pravidlo. scope: company (predvolené) alebo office (len správca). Polia: kind (FP, FV), name, pattern (slová oddelené čiarkou,
    hviezdička = ľubovoľný koniec slova), partner (IČO alebo IČ DPH), partner_name (slová z názvu partnera, zápis ako vzor), amount_from, amount_to, account, vat_code, pp_pct, dppo_note, text,
    center_id (len pravidlo firmy), note, basis, active."""
    scope = _rule_scope(cid, None, data, a)
    try:
        r = rules.save(scope, data, a.name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.audit(a.name, scope, "create", "rule", r["id"], {k: r[k] for k in ("name", "pattern", "partner", "partner_name", "account", "vat_code", "pp_pct")})
    return r


@app.put(P + "/c/{cid}/rules/{rid}", tags=["číselníky"])
def rule_update(cid: int, rid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    scope = _rule_scope(cid, rid, None, a)
    try:
        r = rules.save(scope, data, a.name, rid)
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.audit(a.name, scope, "update", "rule", rid, {k: r[k] for k in ("name", "pattern", "partner", "partner_name", "account", "vat_code", "pp_pct", "active")})
    return r


@app.delete(P + "/c/{cid}/rules/{rid}", tags=["číselníky"])
def rule_delete(cid: int, rid: int, c: dict = Depends(company), a: Actor = Depends(full)):
    scope = _rule_scope(cid, rid, None, a)
    r = rules.delete(scope, rid)
    db.audit(a.name, scope, "delete", "rule", rid, {k: r[k] for k in ("name", "pattern", "partner", "account")})
    return {"ok": True}


@app.post(P + "/c/{cid}/rules/{rid}/move", tags=["číselníky"])
def rule_move(cid: int, rid: int, data: dict = Body(default={}), c: dict = Depends(company), a: Actor = Depends(full)):
    """Posunie pravidlo o miesto vyššie (up: true) alebo nižšie v jeho zozname (rozsah a skupina: so vzorom textu, alebo len podľa partnera)."""
    rules.move(_rule_scope(cid, rid, None, a), rid, bool(data.get("up")))
    return {"ok": True}


@app.post(P + "/c/{cid}/rules/try", tags=["číselníky"])
def rule_try(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(actor)):
    """Skúška: ktoré pravidlo by platilo na text riadka (text), partnera (ico = IČO, IČ DPH alebo názov) a sumu (amount) pri doklade druhu kind.
    Nič nezapisuje."""
    try:
        amount = float(str(data.get("amount") or 0).replace(" ", "").replace(",", "."))
    except ValueError:
        raise HTTPException(400, "Suma je číslo")
    who = {"ico": data.get("ico"), "ic_dph": data.get("ico"), "name": data.get("ico")}
    return {"rule": rules.try_text(cid, "FV" if data.get("kind") == "FV" else "FP", str(data.get("text") or ""), who, amount)}


# ------------------------------------------------------------------ príjem dokladov z poštovej schránky (app/mailbox.py)
def _mail_put(c: dict, name: str, data: bytes, sender: str):
    """Príloha správy do dokladov firmy: tá istá cesta ako súbor nahratý do schránky dokladov. Výpis camt.053 len z účtu, ktorý firma má
    medzi bankovými účtami (z pošty sa nový bankový účet nezakladá), a vždy ako návrh. Doklad dostane zdroj mail."""
    cid = c["id"]
    a = Actor(("pošta: " + (sender or "?"))[:80], "draft")
    head = data[:3000]
    if b"camt.053" in head or b"BkToCstmrStmt" in head:
        iban = bank.parse_camt053(data)["iban"]
        if not bank.known(cid, iban):
            raise ValueError(f"výpis je z účtu {iban or '(bez IBAN-u)'}, ktorý firma nemá medzi bankovými účtami (Nastavenia - Banka a pokladnice) - nenačítal sa")
    r = _inbox(cid, data, name, "FP", c, a)
    ids = [d.get("id") for d in r.get("documents", [])] if isinstance(r, dict) and "archive" in r else [r.get("id") or r.get("doc_id")]
    for did in filter(None, ids):
        db.run("UPDATE documents SET source='mail' WHERE id=? AND company_id=? AND source='upload'", (did, cid))
    db.commit()
    return r


def _mail_company(cid: int) -> dict:
    c = db.one("SELECT * FROM companies WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "Firma neexistuje")
    return c


def _mail_office(a: Actor) -> None:
    """Pošta kancelárie: správca alebo účtovník (používateľ s rolou účtovník aspoň pri jednej firme); v režime jedného používateľa miestny počítač."""
    if a.company_id or (a.user and not a.user["admin"] and not any(c["role"] == "accountant" for c in auth.companies_of(a.user))):
        raise HTTPException(403, "Na túto operáciu treba oprávnenie účtovníka alebo správcu")


@app.get(P + "/mailbox", tags=["integrácie"])
def mailbox_state(a: Actor = Depends(actor)):
    """Príjem dokladov e-mailom: stav schránky (bez hesla), posledný beh, počty správ podľa stavu a nezaradené správy (správca všetky, účtovník svoje)."""
    _mail_office(a)
    return {**mailbox.public(), "counts": mailbox.counts(), "unassigned": mailbox.unassigned(a.user)}


@app.get(P + "/mailbox/box", tags=["integrácie"])
def mailbox_box(a: Actor = Depends(office)):
    """Schránka na serveri pošty: koľko spracovaných správ v nej leží a koľko miesta zaberá (ak to server oznamuje). Len správca."""
    return mailbox.box()


@app.post(P + "/mailbox/fetch", tags=["integrácie"])
def mailbox_fetch(a: Actor = Depends(actor)):
    """Prevezme správy zo schránky hneď (inak každých DENNIK_INBOX_EVERY minút). Vráti súčty behu."""
    _mail_office(a)
    r = mailbox.fetch(_mail_put)
    if r.get("busy"):
        raise HTTPException(409, "Schránka sa práve preberá - počkaj na výsledok")
    if r.get("error"):
        raise HTTPException(400, f"Schránka na príjem dokladov: {r['error']}")
    return r


@app.post(P + "/mailbox/clean", tags=["integrácie"])
def mailbox_clean(data: dict = Body(default={}), a: Actor = Depends(office)):
    """Zmaže zo schránky spracované správy staršie ako data.days dní (najmenej 7). Len správca, len na pokyn - program sám zo schránky nič nemaže.
    Doklady v programe ostávajú, zadržaných a nezaradených správ sa to netýka."""
    try:
        r = mailbox.clean(int(data.get("days") or 90))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:      # noqa: BLE001 - schránka neodpovedá
        raise HTTPException(400, f"Schránka na príjem dokladov: {e}")
    with db.writing():
        db.audit(a.name, None, "clean", "mailbox", None, r)
    return r


def _mail_row(mid: int, a: Actor) -> dict:
    r = db.one("SELECT * FROM mail_in WHERE id=? AND state='unassigned'", (mid,))
    if not r or (a.user and not a.user["admin"] and r["sender"] != (a.user.get("email") or "").lower()):
        raise HTTPException(404, "Správa už nečaká - obnov zoznam")
    return r


@app.post(P + "/mailbox/{mid}/assign", tags=["integrácie"])
def mailbox_assign(mid: int, data: dict = Body(...), a: Actor = Depends(actor)):
    """Nezaradenú správu priradí firme (data.company_id) a jej prílohy prevezme do dokladov. Smie ten, kto pri tej firme smie účtovať."""
    _mail_office(a)
    _mail_row(mid, a)
    c = _mail_company(int(data.get("company_id") or 0))
    if a.user and not a.user["admin"] and auth.role_for(a.user, c["id"]) != "accountant":
        raise HTTPException(403, "K tejto firme nemáš oprávnenie účtovníka")
    try:
        r = mailbox.release(mid, c["id"], _mail_put, a.name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.audit(a.name, c["id"], "assign", "mail", mid, {"from": r["sender"], "subject": r["subject"]})
    return mailbox._show(r)


@app.post(P + "/mailbox/{mid}/discard", tags=["integrácie"])
def mailbox_discard(mid: int, a: Actor = Depends(actor)):
    """Nezaradenú správu zahodí: do dokladov nepôjde. V schránke na serveri pošty ostáva v priečinku Nezaradene."""
    _mail_office(a)
    r = _mail_row(mid, a)
    mailbox.discard(mid, None, a.name)
    db.audit(a.name, None, "discard", "mail", mid, {"from": r["sender"], "subject": r["subject"]})
    return {"ok": True}


@app.get(P + "/c/{cid}/mailbox", tags=["integrácie"])
def mailbox_company(cid: int, c: dict = Depends(company), a: Actor = Depends(actor)):
    """Príjem dokladov e-mailom pri firme: adresa firmy, kto smie posielať, zadržané správy a posledné prevzaté. Klient a používateľ len na čítanie dostanú len adresu."""
    if a.role in ("client", "read"):
        return {"address": mailbox.address_of(c) if mailbox.configured() else None}
    r = mailbox.for_company(c)
    r["users"] = [u["email"] for u in db.q("""SELECT DISTINCT u.email FROM users u LEFT JOIN user_company uc ON uc.user_id=u.id AND uc.company_id=?
                  WHERE u.active=1 AND coalesce(u.email, '')<>'' AND (u.admin=1 OR (uc.role IS NOT NULL AND uc.role<>'readonly')) ORDER BY u.email""", (cid,))]
    return r


@app.post(P + "/c/{cid}/mailbox/senders", tags=["integrácie"])
def mailbox_sender_add(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    """Pridá adresu (meno@example.sk) alebo celú doménu (@banka.sk), z ktorej firma prijíma doklady e-mailom bez zadržania."""
    try:
        mailbox.add(cid, data.get("address"), data.get("note"), a.name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.audit(a.name, cid, "save", "mail_sender", None, {"address": str(data.get("address")).strip().lower()})
    return mailbox.senders(cid)


@app.delete(P + "/c/{cid}/mailbox/senders", tags=["integrácie"])
def mailbox_sender_delete(cid: int, address: str, c: dict = Depends(company), a: Actor = Depends(full)):
    if not db.one("SELECT 1 AS x FROM mail_senders WHERE company_id=? AND address=?", (cid, address.strip().lower())):
        raise HTTPException(404, "Adresa v zozname nie je")
    db.run("DELETE FROM mail_senders WHERE company_id=? AND address=?", (cid, address.strip().lower()))
    db.audit(a.name, cid, "delete", "mail_sender", None, {"address": address.strip().lower()})
    return mailbox.senders(cid)


@app.post(P + "/c/{cid}/mailbox/{mid}/release", tags=["integrácie"])
def mailbox_release(cid: int, mid: int, data: dict = Body(default={}), c: dict = Depends(company), a: Actor = Depends(full)):
    """Zadržanú správu prevezme do dokladov firmy. data.add_sender = odosielateľa zároveň pridať do zoznamu firmy (ďalšie jeho správy sa už nezadržia)."""
    try:
        r = mailbox.release(mid, cid, _mail_put, a.name, bool(data.get("add_sender")))
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.audit(a.name, cid, "release", "mail", mid, {"from": r["sender"], "subject": r["subject"], "add_sender": bool(data.get("add_sender"))})
    return mailbox._show(r)


@app.post(P + "/c/{cid}/mailbox/{mid}/discard", tags=["integrácie"])
def mailbox_held_discard(cid: int, mid: int, c: dict = Depends(company), a: Actor = Depends(full)):
    """Zadržanú správu zahodí: do dokladov nepôjde. V schránke na serveri pošty ostáva v priečinku Zadrzane."""
    try:
        mailbox.discard(mid, cid, a.name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.audit(a.name, cid, "discard", "mail", mid, None)
    return {"ok": True}


# ------------------------------------------------------------------ čítanie dokladov modelom
@app.get(P + "/ai", tags=["integrácie"])
def ai_state(a: Actor = Depends(office)):
    """Nastavenie stroja, ktorý číta doklady (platí pre celý program; vidí ho správca, pri firme je v /c/{firma}/ai).
    Kľúč sa nevracia, len či je nastavený v prostredí."""
    return engine.public()


@app.put(P + "/ai", tags=["integrácie"])
def ai_save(data: dict = Body(...), a: Actor = Depends(office)):
    """Stroj (off, anthropic, openai, replay), model, adresa rozhrania, ceny za milión tokenov na odhad nákladov. Mení len správca."""
    r = engine.save_config(data)
    db.audit(a.name, None, "update", "ai", None, {k: r[k] for k in ("engine", "model", "url", "auto")})
    return r


@app.post(P + "/ai/test", tags=["integrácie"])
def ai_test(a: Actor = Depends(office)):
    """Skúška spojenia s modelom: krátka otázka bez údajov firiem. Overí kľúč, názov modelu a adresu skôr, než sa nahrá prvý doklad."""
    try:
        r = engine.test(a.name)
    except engine.EngineError as e:
        raise HTTPException(400, str(e))
    return r


@app.get(P + "/c/{cid}/ai", tags=["integrácie"])
def ai_company(cid: int, c: dict = Depends(company), a: Actor = Depends(actor)):
    """Čítanie dokladov pri firme: či je povolené, čo čaká v schránke, fronta a záznam o tom, čo bolo odoslané modelu."""
    if a.role in ("client", "read"):
        raise HTTPException(403, "Nedostupné")
    docs = db.q("SELECT * FROM documents WHERE company_id=? AND status='inbox'", (cid,))
    return {"engine": engine.public(), "ai_read": bool(c.get("ai_read")), "waiting": [d["id"] for d in docs if intake.waiting(d)],
            "queue": intake.pending(cid), **engine.log(cid)}


@app.get(P + "/c/{cid}/ai/queue", tags=["integrácie"])
def ai_queue(cid: int, c: dict = Depends(company)):
    return intake.pending(cid)


@app.post(P + "/c/{cid}/documents/{did}/read", tags=["doklady"])
def document_read(cid: int, did: int, wait: int = 0, model: int | None = None, side: str | None = None, c: dict = Depends(company), a: Actor = Depends(actor)):
    """Prečíta súbor dokladu zo schránky (model, ak ho má firma povolený, inak program z textu PDF) a navrhne predkontáciu, alebo
    zapíše dôvod, prečo sa doklad neúčtuje. wait=1 počká na výsledok; inak sa doklad zaradí do fronty. model=0 číta bez modelu.
    side=received je rozhodnutie účtovníka pri faktúre, pri ktorej program nevedel určiť, či ju firma vystavila alebo prijala: prečíta sa
    ako prijatá (side=issued ako vystavená). Bez tohto rozhodnutia sa z takej faktúry náklad nenavrhne."""
    if side not in (None, "", "received", "issued"):
        raise HTTPException(400, "side je received alebo issued")
    side = {"received": "customer", "issued": "supplier"}.get(side or "")
    wait = 1 if side else wait
    if a.role in ("client", "read"):
        raise HTTPException(403, "Čítanie dokladov spúšťa účtovník")
    doc = _doc(cid, did)
    if doc["status"] != "inbox":
        raise HTTPException(400, "Čítajú sa len doklady v schránke - tento už má návrh alebo je zaúčtovaný")
    if doc["entries"]:
        raise HTTPException(400, "Doklad už má riadky - čítanie by ich prepísalo")
    if not wait and intake.enqueue(cid, did, a.name):
        return {"queued": True}
    res = intake.phase_read(cid, did, a.name, None if model is None else bool(model) and engine.allowed(c), side)
    if res is None:
        raise HTTPException(400, "Doklad nemá súbor, ktorý sa dá čítať (PDF, JPG, PNG, HEIC)")
    try:
        with db.writing():
            out = intake.phase_apply(cid, did, res, a.name, _store_file)
    except Exception as e:                  # zápis sa vrátil celý: doklad dostane poznámku a záznam o odoslaní modelu ostane
        with db.writing():
            intake.apply_failed(cid, did, res, e)
        raise HTTPException(400, f"Doklad sa prečítal, ale návrh sa nepodarilo zapísať: {getattr(e, 'detail', None) or e}")
    for o in out.get("documents") or []:
        if o.get("wants_model") and model != 0:
            pr = intake.propose_read(cid, o["id"])
            try:
                with db.writing():
                    intake.propose_apply(cid, o["id"], pr)
            except Exception as e:          # návrh pravidiel ostáva, poznámka povie, že návrh modelu sa nezapísal
                with db.writing():
                    intake.propose_failed(cid, o["id"], pr, e)
    return {**out, "error": res.get("error")}


@app.post(P + "/c/{cid}/ai/read-inbox", tags=["doklady"])
def ai_read_inbox(cid: int, c: dict = Depends(company), a: Actor = Depends(actor)):
    """Zaradí do fronty čítania všetky doklady v schránke, ktoré ešte nikto nečítal ani nevyplnil."""
    if a.role in ("client", "read"):
        raise HTTPException(403, "Čítanie dokladov spúšťa účtovník")
    ids = [d["id"] for d in db.q("SELECT * FROM documents WHERE company_id=? AND status='inbox'", (cid,)) if intake.waiting(d)]
    return {"queued": [i for i in ids if intake.enqueue(cid, i, a.name)], "waiting": len(ids)}


# ------------------------------------------------------------------ Odoo: prístupový bod Peppol
def _odoo_error(e: Exception):
    raise HTTPException(502 if isinstance(e, odoo.OdooError) else 400, str(e))


@app.get(P + "/c/{cid}/odoo", tags=["integrácie"])
def odoo_get(cid: int, c: dict = Depends(company)):
    """Stav prepojenia na Odoo. API kľúč sa nevracia, len informácia, či je uložený."""
    return odoo.public(odoo.link(cid))


@app.put(P + "/c/{cid}/odoo", tags=["integrácie"])
def odoo_put(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    """Uloží adresu, databázu a API kľúč Odoo (prázdny kľúč ponechá pôvodný) a hneď overí spojenie."""
    try:
        with db.writing():                           # údaje ostanú uložené, aj keď Odoo práve neodpovedá
            odoo.save(cid, data)
            db.audit(a.name, cid, "update", "odoo_link", cid, {"url": data.get("url"), "db": data.get("db")})
        r = odoo.check(cid, c, data.get("odoo_company_id"))
    except (odoo.OdooError, ValueError) as e:
        _odoo_error(e)
    return r


@app.delete(P + "/c/{cid}/odoo", tags=["integrácie"])
def odoo_delete(cid: int, c: dict = Depends(company), a: Actor = Depends(full)):
    db.run("DELETE FROM odoo_links WHERE company_id=?", (cid,))
    db.audit(a.name, cid, "delete", "odoo_link", cid)
    db.commit()
    return {"ok": True}


@app.post(P + "/c/{cid}/odoo/pull", tags=["integrácie"])
def odoo_pull(cid: int, c: dict = Depends(company), a: Actor = Depends(actor)):
    """Prevezme z Odoo faktúry doručené cez Peppol, ktoré v programe ešte nie sú: pôvodné XML ide do schránky
    s návrhom predkontácie. Správa Peppol sa pozná podľa identifikátora, takže sa neprevezme dvakrát ani po zmazaní dokladu."""
    l = odoo.link(cid)
    if not l or not l["odoo_company_id"]:
        raise HTTPException(400, "Prepojenie na Odoo nie je nastavené alebo v ňom nie je vybraná firma")
    try:
        moves = odoo.received(l)
        have = {r["uuid"] for r in db.q("SELECT uuid FROM odoo_seen WHERE company_id=?", (cid,))}
        new = [m for m in moves if m["peppol_message_uuid"] not in have]
        files = odoo.xml_files(l, [m["id"] for m in new])
        # stav registrácie firmy v sieti Peppol sa číta pri každom prevzatí: kým nie je "receiver", faktúry jej nemôžu prísť
        state = next((r["peppol_state"] for r in odoo.companies(l) if r["id"] == l["odoo_company_id"]), l["peppol_state"])
    except odoo.OdooError as e:
        _odoo_error(e)
    with db.writing():
        db.run("UPDATE odoo_links SET peppol_state=? WHERE company_id=?", (state, cid))
        imported, no_xml, duplicate = [], [], []
        have = {r["uuid"] for r in db.q("SELECT uuid FROM odoo_seen WHERE company_id=?", (cid,))}      # medzitým mohol preberať aj kolega
        new = [m for m in new if m["peppol_message_uuid"] not in have]
        for m in reversed(new):                          # od najstaršej, aby interné čísla išli v poradí doručenia
            f = files.get(m["id"])
            if not f:
                no_xml.append(m.get("ref") or m.get("name") or str(m["id"]))
                continue
            dup = _ubl_duplicate(cid, c, f[1], received=True)
            if dup:                                      # tá istá faktúra už prišla inou cestou (napr. nahratá ručne)
                db.run("INSERT OR REPLACE INTO odoo_seen(company_id, uuid, doc_id) VALUES (?,?,?)", (cid, m["peppol_message_uuid"], dup["id"]))
                duplicate.append(dup["number"])
                continue
            d = _ubl_document(cid, c, a, f[1], _store_file(cid, f[1], f[0]), received=True)
            db.run("INSERT OR REPLACE INTO odoo_seen(company_id, uuid, doc_id) VALUES (?,?,?)", (cid, m["peppol_message_uuid"], d["id"]))
            imported.append({"id": d["id"], "number": d["number"], "ext_number": d.get("ext_number"), "total": d.get("total")})
        db.run("UPDATE odoo_links SET last_pull=? WHERE company_id=?", (dt.datetime.now().isoformat(timespec="seconds"), cid))
        db.audit(a.name, cid, "pull", "odoo_link", cid, {"imported": len(imported), "in_odoo": len(moves)})
    return {"in_odoo": len(moves), "already": len(moves) - len(new), "imported": imported, "no_xml": no_xml, "duplicate": duplicate,
            "peppol_state": state, "peppol_state_text": odoo.STATES.get(state or "", state), "can_receive": state == "receiver"}


# ------------------------------------------------------------------ fakturačné programy klientov: SuperFaktúra, KROS Fakturácia, Doklado
def _billing_error(e: Exception):
    raise HTTPException(502 if isinstance(e, billing.BillingError) and (e.status is None or e.status >= 500) else 400, str(e))


@app.get(P + "/c/{cid}/billing", tags=["integrácie"])
def billing_get(cid: int, c: dict = Depends(company)):
    """Stav prepojení na SuperFaktúru, KROS Fakturáciu a Doklado. Kľúče sa nevracajú."""
    return billing.public(cid)


@app.put(P + "/c/{cid}/billing/{provider}", tags=["integrácie"])
def billing_put(cid: int, provider: str, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    """Overí a uloží prihlasovacie údaje: login (e-mail, len SuperFaktúra), api_key (prázdny = ostáva), remote_company (company_id
    SuperFaktúry), received (preberať aj prijaté doklady). Účet, ktorý patrí inej firme, sa neuloží."""
    try:
        r = billing.save(c, provider, data)
    except (billing.BillingError, ValueError) as e:
        _billing_error(e)
    with db.writing():
        db.audit(a.name, cid, "update", "billing_link", cid, {"provider": provider, "account": r.get("account"), "received": r.get("received")})
    return r


@app.delete(P + "/c/{cid}/billing/{provider}", tags=["integrácie"])
def billing_delete(cid: int, provider: str, c: dict = Depends(company), a: Actor = Depends(full)):
    db.run("DELETE FROM billing_links WHERE company_id=? AND provider=?", (cid, provider))
    db.audit(a.name, cid, "delete", "billing_link", cid, {"provider": provider})
    db.commit()
    return {"ok": True}


@app.post(P + "/c/{cid}/billing/{provider}/pull", tags=["integrácie"])
def billing_pull(cid: int, provider: str, data: dict = Body(default={}), c: dict = Depends(company), a: Actor = Depends(actor)):
    """Prevezme nové faktúry z fakturačného programu klienta do schránky s návrhom predkontácie; nič neschvaľuje. since = od ktorého dňa
    pri prvom prevzatí (inak 1. január pracovného roka). Doklad zmenený u klienta po prevzatí sa neprepíše, vráti sa v changed.
    Doklad, ktorý sa nedá spracovať, ostatné nezastaví (failed) a nabudúce sa skúsi znova."""
    l = billing.link(cid, provider)
    if not l:
        raise HTTPException(400, "Prepojenie na fakturačný program nie je nastavené (Nastavenia - Integrácie)")
    first = str(data.get("since") or f"{c.get('year') or dt.date.today().year}-01-01")
    try:
        since = billing.since(l, dt.date.fromisoformat(first).isoformat())
        rows = billing.LIST[provider](l, c, since)
    except (billing.BillingError, ValueError) as e:
        _billing_error(e)
    out = {"since": since, "listed": len(rows), "imported": [], "duplicate": [], "changed": [], "failed": []}
    for x in rows:
        label = str(x.get("label") or x["id"])
        seen = db.one("SELECT version, result, doc_id FROM billing_seen WHERE company_id=? AND provider=? AND remote_id=?", (cid, provider, x["id"]))
        if seen:
            if x["version"] and seen["version"] and x["version"] != seen["version"]:
                out["changed"].append({"number": label, "id": seen["doc_id"]})
            continue
        try:
            inv = x["make"]() if "make" in x else None
            blob = None if inv else x["file"]()
            if inv and not (inv["number"] or x["side"] == "received"):
                raise billing.BillingError("doklad nemá číslo")
            if inv and not inv["date_issue"]:
                raise billing.BillingError("doklad nemá dátum vystavenia")
            pdf, pdf_missing = None, False
            if inv and x.get("pdf"):                # obraz faktúry k dokladu; bez neho sa faktúra prevezme tiež
                try:
                    pdf = x["pdf"]()
                except billing.BillingError as e:
                    if e.status in (401, 402, 429):
                        raise
                    pdf_missing = True
        except billing.BillingError as e:
            if e.status in (401, 402, 429):
                out["failed"].append({"number": label, "error": str(e)})
                break
            out["failed"].append({"number": label, "error": str(e)})
            continue
        try:
            with db.writing():
                if db.one("SELECT 1 AS x FROM billing_seen WHERE company_id=? AND provider=? AND remote_id=?", (cid, provider, x["id"])):
                    continue                                    # medzitým ho prevzal kolega
                issued, dup, d = x["side"] == "issued", None, None
                if inv:
                    pid = ledger.find_partner(cid, inv["customer"] if issued else inv["supplier"])
                    dup = db.one("SELECT id, number FROM documents WHERE company_id=? AND kind=? AND ext_number=? AND (partner_id IS ? OR ?)",
                                 (cid, "FV" if issued else "FP", inv["number"], pid, 1 if issued else 0)) if inv["number"] else None      # číslo vlastnej faktúry je jedinečné aj bez partnera
                    if not dup:
                        if pdf_missing:
                            inv["source_flags"].append("PDF faktúry sa nepodarilo stiahnuť, doklad je bez prílohy")
                        d = _ubl_document(cid, c, a, b"", _store_file(cid, pdf, f"{provider}-{label}.pdf") if pdf else {}, inv=inv, issued=issued)
                        db.run("UPDATE documents SET source=? WHERE id=? AND company_id=?", (provider, d["id"], cid))
                else:
                    r = _inbox_bytes(cid, blob[1], blob[0], "FV" if issued else "FP", c, a)
                    d = r if isinstance(r, dict) and r.get("id") else {"id": None, "number": label}
                hit = dup or d
                out["duplicate" if dup else "imported"].append({"id": hit["id"], "number": hit["number"], "ext_number": label, "flags": ((d or {}).get("meta") or {}).get("flags") or []})
                db.run("INSERT OR REPLACE INTO billing_seen(company_id, provider, remote_id, doc_id, result, version) VALUES (?,?,?,?,?,?)",
                       (cid, provider, x["id"], hit["id"], "duplicate" if dup else "imported", x["version"]))
        except (ValueError, HTTPException) as e:
            out["failed"].append({"number": label, "error": str(getattr(e, "detail", e))})
    with db.writing():
        if not out["failed"]:                       # kým sa niečo nepodarilo, ďalšie prevzatie sa pýta od toho istého dňa
            db.run("UPDATE billing_links SET last_pull=? WHERE company_id=? AND provider=?", (dt.datetime.now().isoformat(timespec="seconds"), cid, provider))
        db.audit(a.name, cid, "pull", "billing_link", cid, {"provider": provider, **{k: len(out[k]) for k in ("imported", "duplicate", "changed", "failed")}})
    return out


@app.get(P + "/c/{cid}/documents/{did}/peppol.xml", tags=["doklady"])
def document_peppol(cid: int, did: int, scheme: str = "0245", c: dict = Depends(company)):
    """Vystavená faktúra ako Peppol BIS Billing 3.0 (UBL)."""
    return Response(_peppol_xml(cid, c, _doc(cid, did), scheme), media_type="application/xml")


def _peppol_xml(cid: int, c: dict, d: dict, scheme: str = "0245") -> bytes:
    if d["kind"] != "FV":
        raise HTTPException(400, "Export je len pre vystavené faktúry")
    if ledger.is_external(d):
        raise HTTPException(400, OUTSIDE)
    partner = db.one("SELECT * FROM partners WHERE id=?", (d["partner_id"],)) or {}
    codes = {v["code"]: v for v in db.q("SELECT * FROM vat_codes")}
    cat = {"VPDP": "AE", "VEUT": "K", "VEUS": "AE", "VEX": "G", "VOSL": "E"}     # služba do IČŠ: daň platí príjemca (AE), K je len pre tovar
    inv = (d["meta"] or {}).get("invoice")
    if inv:     # faktúra vystavená v aplikácii: riadky s množstvom a jednotkovou cenou
        lines = [{"name": l["text"], "base": l["base"], "rate": l["rate"], "qty": l["qty"], "price": l["price"], "unit": invoicing.UNITS.get(l["unit"], "C62"),
                  "category": cat.get(l["vat_code"], "S" if l["vat_code"] else "O")} for l in inv["lines"]]
    else:
        lines = [{"name": e["text"], "base": e["amount"], "rate": codes[e["vat_code"]]["rate"] if e["vat_code"] else 0,
                  "category": cat.get(e["vat_code"], "S" if e["vat_code"] else "O")}
                 for e in d["entries"] if e["vat_part"] not in ("D", "N")]
    typ = (inv or {}).get("type")
    prepaid = d["total"] if typ == "advance" else inv["advance"]["cleared"] if typ == "final" else 0.0
    ref = (inv["corrects"]["number"], inv["corrects"]["date"]) if typ == "credit" else None
    x = peppol.generate(invoicing.company_for(c, d), partner, d, lines, scheme, {"advance": "386", "credit": "384"}.get(typ, "380"), prepaid, ref)
    return x if isinstance(x, bytes) else x.encode("utf-8")


# ------------------------------------------------------------------ iPoštár (digitálny poštár)
def _postar_error(e: Exception):
    raise HTTPException(502 if isinstance(e, ipostar.PostarError) and (e.status is None or e.status >= 500) else 400, str(e))


OUTSIDE = "Faktúra bola vystavená mimo programu - odberateľovi ju doručil systém, v ktorom vznikla; z programu sa neposiela ani netlačí"


def _may_be_sent(d: dict) -> bool:
    """Je faktúra vystavená? Má číslo z radu faktúr (nie dočasné číslo návrhu NFV...) a je zaúčtovaná, alebo ju vystavil klient
    a čaká na schválenie účtovníkom. Len taká smie odísť odberateľovi."""
    meta = d.get("meta") or {}
    meta = json.loads(meta) if isinstance(meta, str) else meta
    if meta.get("external"):        # faktúra vystavená mimo programu: odberateľovi ju doručil systém, v ktorom vznikla
        return False
    if not d["number"] or any(invoicing.is_draft_number(d["kind"], n) for n in (d["number"], d.get("ext_number"))):
        return False
    return d["status"] == "posted" or (d["status"] == "proposed" and bool((meta.get("invoice") or {}).get("issued")))


def _postar_box(l: dict | None) -> int:
    """1 = firma je napojená na skúšobný účet poštára. Záznamy o prevzatých a odoslaných dokladoch oboch účtov sú oddelené."""
    return 1 if l and l.get("sandbox") else 0


def _ipostar_state(cid: int, did: int) -> dict:
    l = ipostar.link(cid)
    s = db.one("SELECT remote_id, status, error, mls_status, sandbox, sent_at, checked_at, sent_by, note FROM ipostar_sent WHERE company_id=? AND doc_id=? AND sandbox=?", (cid, did, _postar_box(l)))
    if _interrupted(s):         # program počas odosielania spadol: ponúkne sa odoslanie znova, faktúra ostáva zamknutá, kým sa to nevyrieši
        s = {**s, "status": "FAILED", "error": "Odosielanie sa prerušilo a nie je isté, či faktúra odišla. Pozri zákaznícku zónu iPoštár, potom ju odošli znova - tú istú faktúru služba druhýkrát neprijme"}
    return {"on": bool(l and l.get("api_key")), "sent": ({**s, "status_text": ipostar.STATUS.get(s["status"] or "", s["status"] or "odoslaná, stav neznámy"),
                                                           # odoslaná bez odpovede príjemcu ešte nie je konečná: odmietnutie príde až po odoslaní
                                                           "final": (s["status"] or "") in ipostar.DONE and not (s["status"] == "SENT" and not s["mls_status"])} if s else None)}


def _postar_of(cid: int, d: dict) -> dict:
    """Stav vystavenej faktúry u poštára pre obrazovku: draft = ešte sa nedá poslať, locked = je odoslaná odberateľovi a neponúka sa úprava."""
    out = _ipostar_state(cid, d["id"])
    if not _may_be_sent(d):
        out["draft"] = True
    if db.one(f"SELECT 1 AS x FROM documents d WHERE d.id=? AND {SENT}", (d["id"],)):
        out["locked"] = True
    return out


def _client_postar(p: dict, a: Actor) -> dict:
    """To isté pre klienta: bez mena účtovníka, jeho poznámky a označenia u poštára."""
    s = p.get("sent")
    return {**{k: v for k, v in p.items() if k != "unclear"}, "sent": s and {**{k: v for k, v in s.items() if k not in ("note", "remote_id")}, "sent_by": s["sent_by"] if s["sent_by"] == a.name else None}}


def _unclear(cid: int, did: int) -> bool:
    """Skončil sa niektorý pokus o odoslanie tak, že nie je isté, či faktúra odišla (stratená odpoveď, prerušené odosielanie)?"""
    box = _postar_box(ipostar.link(cid))
    if _interrupted(db.one("SELECT * FROM ipostar_sent WHERE company_id=? AND doc_id=? AND sandbox=?", (cid, did, box))):
        return True
    last = db.one("SELECT action FROM audit WHERE company_id=? AND obj='document' AND obj_id=? AND action IN ('send', 'send-unclear', 'mark-sent') "
                  "AND coalesce(json_extract(detail, '$.sandbox'), ?)=? ORDER BY id DESC LIMIT 1", (cid, did, box, box))
    return bool(last) and last["action"] != "send"          # po jasnej odpovedi už nie je čo označovať, ani keď ju príjemca potom odmietol


@app.get(P + "/c/{cid}/ipostar", tags=["integrácie"])
def ipostar_get(cid: int, c: dict = Depends(company)):
    """Stav prepojenia firmy na digitálneho poštára iPoštár (bez kľúča)."""
    return ipostar.public(ipostar.link(cid))


@app.put(P + "/c/{cid}/ipostar", tags=["integrácie"])
def ipostar_put(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    """Uloží API kľúč iPoštár (ipk_..., zo zákazníckej zóny iPoštár) a overí ho. Prázdny kľúč = ostáva uložený a len sa overí."""
    try:
        r = ipostar.save_key(cid, data.get("api_key"))
    except (ipostar.PostarError, ValueError) as e:
        _postar_error(e)
    with db.writing():
        db.audit(a.name, cid, "update", "ipostar_link", cid, {"account": r.get("account"), "sandbox": r.get("sandbox")})
    return r


@app.delete(P + "/c/{cid}/ipostar", tags=["integrácie"])
def ipostar_delete(cid: int, c: dict = Depends(company), a: Actor = Depends(full)):
    db.run("DELETE FROM ipostar_links WHERE company_id=?", (cid,))
    db.audit(a.name, cid, "delete", "ipostar_link", cid)
    return {"ok": True}


@app.get(P + "/c/{cid}/ipostar/inbox", tags=["integrácie"])
def ipostar_inbox(cid: int, c: dict = Depends(company), a: Actor = Depends(actor)):
    """Doručené doklady u poštára, o ktorých program ešte nerozhodol. Len zoznam identifikátorov - každý sa preberá zvlášť
    volaním POST .../ipostar/take/{id}, aby dlhé preberanie nedržalo zápisy ostatných."""
    l = ipostar.link(cid)
    _own_ids(c)
    done = l and (l["done_until"] or (l["last_pull"] or "")[:10])      # čo bolo doručené skôr, o tom je rozhodnuté; 14 dní je rezerva na neskoré doručenie
    since = (dt.date.fromisoformat(done) - dt.timedelta(days=14) if done else dt.date.today() - dt.timedelta(days=120)).isoformat()
    try:
        ids = ipostar.inbox_ids(l or {}, since)
    except ipostar.PostarError as e:
        _postar_error(e)
    have = {r["remote_id"] for r in db.q("SELECT remote_id FROM ipostar_seen WHERE company_id=? AND sandbox=?", (cid, _postar_box(l)))}
    return {"since": since, "total": len(ids), "new": [i for i in ids if i not in have], "listed": dt.date.today().isoformat()}


@app.post(P + "/c/{cid}/ipostar/pulled", tags=["integrácie"])
def ipostar_pulled(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(actor)):
    """Koniec preberania bez chyby: o všetkých dokladoch zoznamu zo dňa listed je rozhodnuté, ďalší zoznam sa môže pýtať od neho. Kým sa
    niektorý doklad nepodarilo prevziať, obrazovka túto cestu nevolá a doklad ostáva v zozname."""
    day = min(dt.date.fromisoformat(str(data.get("listed") or "")), dt.date.today()).isoformat()
    db.run("UPDATE ipostar_links SET done_until=? WHERE company_id=? AND coalesce(done_until, '')<?", (day, cid, day))
    return {"ok": True}


def _own_ids(c: dict) -> set[str]:
    """IČO, DIČ a IČ DPH firmy ako čísla. Bez nich sa nedá povedať, ktorý doručený doklad je jej, preto sa nič nepreberá."""
    mine = {"".join(ch for ch in (c.get(k) or "") if ch.isdigit()) for k in ("ico", "dic", "ic_dph")} - {""}
    if not mine:
        raise HTTPException(400, "Firma nemá v Nastaveniach IČO ani DIČ - bez nich sa nedá overiť, že doručené doklady patria jej. Doplň ich a preber doklady znova")
    return mine


def _for_company(c: dict, inv: dict) -> bool | None:
    """Je doručená faktúra adresovaná tejto firme? Porovnáva IČO, DIČ a IČ DPH odberateľa. None = faktúra žiadne číslo odberateľa nemá."""
    num = lambda s: "".join(ch for ch in (s or "") if ch.isdigit())
    cu = inv.get("customer") or {}
    theirs = {num(cu.get(k)) for k in ("ico", "ic_dph")} | {num((cu.get("peppol_id") or "").split(":")[-1])}
    theirs -= {""}
    return bool(_own_ids(c) & theirs) if theirs else None


@app.post(P + "/c/{cid}/ipostar/take/{rid}", tags=["integrácie"])
def ipostar_take(cid: int, rid: str, c: dict = Depends(company), a: Actor = Depends(actor)):
    """Prevezme jeden doručený doklad: pôvodné XML ide do schránky s návrhom predkontácie. Výsledok: imported, duplicate
    (tá istá faktúra už vo firme je), foreign (odberateľom je iná firma), unknown_buyer (faktúra nemá číslo odberateľa a kľúč používa
    viac firiem), unreadable (celý doklad v XML, ale nie faktúra: ide do schránky ako súbor) alebo failed (doklad sa nepodarilo
    stiahnuť celý). Pri foreign, unknown_buyer a failed sa nič nezapíše ani neoznačí, doklad ostáva v zozname nových.
    Chybu HTTP vráti len to, čo sa týka všetkých dokladov (kľúč, kredit, počet požiadaviek)."""
    import xml.etree.ElementTree as ET
    l = ipostar.link(cid)
    if not l or not l["api_key"]:
        raise HTTPException(400, "Prepojenie na iPoštár nie je nastavené (Nastavenia - Integrácie)")
    _own_ids(c)
    box = _postar_box(l)
    if db.one("SELECT 1 AS x FROM ipostar_seen WHERE company_id=? AND remote_id=? AND sandbox=?", (cid, rid, box)):
        return {"result": "known"}
    try:
        xml = ipostar.inbox_xml(l, rid)
        root = ET.fromstring(xml).tag
        if root.split("}")[-1].lower() == "html":
            raise ET.ParseError()
    except ipostar.PostarError as e:
        if e.status in (401, 402, 429):
            _postar_error(e)
        return {"result": "failed", "id": rid, "error": str(e), "unreachable": e.status is None}
    except (ET.ParseError, LookupError, ValueError):        # výpadok služby (stránka HTML), useknutý súbor, iný obal: nabudúce sa skúsi znova
        return {"result": "failed", "id": rid, "error": "Doklad neprišiel ako celé XML (výpadok služby alebo prerušené sťahovanie)", "unreachable": False}
    try:
        inv = peppol.parse(xml) if root.startswith("{urn:oasis:names:specification:ubl:schema:xsd:") else None
    except Exception:
        inv = None
    out: dict = {"result": "unreadable", "remote_id": rid}
    mine = _for_company(c, inv) if inv else None
    if mine is False:
        return {"result": "foreign", "customer": (inv.get("customer") or {}).get("name")}      # pri spoločnom kľúči patrí inej firme: nechať tak
    if inv and mine is None and ipostar.shared(l):
        return {"result": "unknown_buyer", "id": rid, "customer": (inv.get("customer") or {}).get("name"), "supplier": (inv.get("supplier") or {}).get("name")}
    with db.writing():
        if db.one("SELECT 1 AS x FROM ipostar_seen WHERE company_id=? AND remote_id=? AND sandbox=?", (cid, rid, box)):
            return {"result": "known"}              # kým sa doklad sťahoval, prevzal ho kolega
        if inv:
            dup = _ubl_duplicate(cid, c, xml, received=True)
            if dup:
                out = {"result": "duplicate", "id": dup["id"], "number": dup["number"]}
            else:
                d = _ubl_document(cid, c, a, xml, _store_file(cid, xml, f"ipostar-{rid}.xml"), received=True)
                db.run("UPDATE documents SET source='peppol' WHERE id=? AND company_id=?", (d["id"], cid))
                out = {"result": "imported", "id": d["id"], "number": d["number"], "ext_number": d.get("ext_number"), "total": d.get("total"), "partner": d.get("partner"),
                       "flags": (d.get("meta") or {}).get("flags") or []}
        elif not ipostar.shared(l):             # nedá sa prečítať ako faktúra, ale prišiel celý: nestratí sa, čaká v schránke so súborom
            did = ledger.create_document(cid, {**_store_file(cid, xml, f"ipostar-{rid}.xml"), "kind": "ID", "date_issue": dt.date.today().isoformat(), "text": f"Doručené cez iPoštár ({rid})",
                                               "source": "peppol", "status": "inbox", "ai_note": "Doručený doklad nie je faktúra, ktorú program vie prečítať - pozri prílohu a zapíš ho ručne alebo vybav bez účtovania"}, a.name)
            out.update(id=did, number=_doc(cid, did)["number"])
        now = dt.datetime.now()
        db.run("INSERT OR REPLACE INTO ipostar_seen(company_id, remote_id, doc_id, result, sandbox) VALUES (?,?,?,?,?)", (cid, rid, out.get("id"), out["result"], box))
        db.run("UPDATE ipostar_links SET last_pull=?, done_until=coalesce(done_until, substr(last_pull, 1, 10), ?) WHERE company_id=?",
               (now.isoformat(timespec="seconds"), (now.date() - dt.timedelta(days=106)).isoformat(), cid))     # prvé preberanie: okno ostáva 120 dní, kým sa neprejde celé
        db.audit(a.name, cid, "pull", "ipostar_link", cid, {"remote_id": rid, "result": out["result"], "doc_id": out.get("id")})
    return out


@app.post(P + "/c/{cid}/documents/{did}/ipostar", tags=["integrácie"])
def ipostar_send(cid: int, did: int, data: dict = Body(default={}), c: dict = Depends(company), a: Actor = Depends(actor)):
    """Odošle vystavenú faktúru odberateľovi cez iPoštár (Peppol). Najprv overí, že odberateľ faktúry prijíma; faktúru,
    ktorá už odišla, neposiela znova. check=true len overí príjemcu a nič neodošle."""
    d = _doc(cid, did)
    if d["kind"] != "FV":
        raise HTTPException(400, "Cez poštára sa posielajú len vystavené faktúry")
    if ledger.is_external(d):
        raise HTTPException(400, OUTSIDE)
    if not _may_be_sent(d):
        raise HTTPException(400, "Faktúra ešte nie je vystavená (je to návrh) - cez poštára odíde až vystavená faktúra s číslom z radu")
    l = ipostar.link(cid)
    _not_sent_yet(cid, did, d["number"], _postar_box(l), a.role == "client")
    prev = db.one("SELECT remote_id, xml_hash FROM ipostar_sent WHERE company_id=? AND doc_id=? AND sandbox=? AND status='REJECTED'", (cid, did, _postar_box(l)))
    if prev and prev["xml_hash"] and prev["xml_hash"] == hashlib.sha256(_peppol_xml(cid, c, d)).hexdigest()[:16]:
        raise HTTPException(409, f"Faktúru {d['number']} príjemca odmietol a odvtedy sa nezmenila - znova sa pošle až opravená. Ak s odmietnutím nesúhlasíš, spoj sa s odberateľom")
    partner = db.one("SELECT * FROM partners WHERE id=?", (d["partner_id"],)) or {}
    pid = ipostar.peppol_id(partner)
    if not pid:
        raise HTTPException(400, "Odberateľ nemá DIČ ani Peppol ID - doplň ho v adresári, inak sa faktúra nemá kam doručiť")
    try:
        who = ipostar.participant(l or {}, pid)
        if not (who.get("registered") and who.get("receivesInvoices", True)):
            raise HTTPException(409, f"Odberateľ {partner.get('name') or ''} ({pid}) nie je v sieti Peppol registrovaný na príjem faktúr - cez poštára mu faktúra nepríde")
        if data.get("check"):
            return {"ok": True, "recipient": pid, "name": who.get("name"), "access_point": (who.get("accessPoint") or {}).get("name")}
    except ipostar.PostarError as e:
        _postar_error(e)
    # Služba odpovedá aj desiatky sekúnd, preto sa volá mimo zámku zápisov. Proti dvojitému odoslaniu a zmene faktúry počas odosielania ju pred volaním
    # obsadí riadok so stavom SENDING bez označenia poštára (faktúra je ním zamknutá, _sent_guard); odosiela sa presne to, čo bolo v databáze v okamihu obsadenia.
    with db.writing():
        old = _not_sent_yet(cid, did, d["number"], _postar_box(l), a.role == "client")
        now_ = _doc(cid, did)
        if not _may_be_sent(now_) or now_["ver"] != d["ver"]:
            raise HTTPException(409, "Faktúra sa počas overovania príjemcu zmenila - nič sa neodoslalo. Otvor ju, skontroluj a odošli znova")
        d = now_
        xml = _peppol_xml(cid, c, d); sha = hashlib.sha256(xml).hexdigest()[:16]
        db.run("INSERT OR REPLACE INTO ipostar_sent(company_id, doc_id, status, sandbox, sent_at, sent_by) VALUES (?,?,'SENDING',?,?,?)",
               (cid, did, _postar_box(l), dt.datetime.now().isoformat(timespec="seconds"), a.name))

    def release():          # služba faktúru neprijala alebo nie je isté, čo sa stalo: platí stav pred pokusom
        db.run("DELETE FROM ipostar_sent WHERE company_id=? AND doc_id=? AND sandbox=? AND status='SENDING' AND remote_id IS NULL", (cid, did, _postar_box(l)))
        if old:
            db.insert("ipostar_sent", old)
    try:
        # odtlačok obsahu v kľúči: opakovanie toho istého súboru je tá istá požiadavka, opravená faktúra už nie (služba by vrátila starý výsledok)
        r = ipostar.send(l, xml, f"dennik-{cid}-{did}-{d['number']}-{sha}")
    except ipostar.PostarError as e:
        with db.writing():
            release()
            if e.status == 409 or e.code in (ipostar.NO_ANSWER, ipostar.UNKNOWN):        # nie je isté, čo sa u poštára stalo: v histórii ostane stopa, faktúra je ďalej neodoslaná
                db.audit(a.name, cid, "send-unclear", "document", did, {"via": "ipostar", "number": d["number"], "message": str(e), "sandbox": bool(_postar_box(l))})
        _postar_error(e)
    except Exception:
        with db.writing():
            release()
        raise
    now = dt.datetime.now().isoformat(timespec="seconds")
    box = _postar_box(l) if r["sandbox"] is None else int(r["sandbox"])
    with db.writing():
        db.run("DELETE FROM ipostar_sent WHERE company_id=? AND doc_id=? AND sandbox=? AND status='SENDING' AND remote_id IS NULL", (cid, did, _postar_box(l)))
        if box != _postar_box(l):           # účet je v skutočnosti iného druhu, než hovorilo overenie kľúča
            db.run("UPDATE ipostar_links SET sandbox=? WHERE company_id=?", (box, cid))
        db.run("INSERT OR REPLACE INTO ipostar_sent(company_id, doc_id, remote_id, status, error, mls_status, sandbox, sent_at, checked_at, sent_by, xml_hash) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
               (cid, did, str(r["id"]), r["status"], None, None, box, now, now, a.name, sha))
        db.audit(a.name, cid, "send", "document", did, {"via": "ipostar", "remote_id": r["id"], "recipient": pid, "duplicate": r["duplicate"], "sandbox": bool(box),
                                                        **({"after_rejected": prev["remote_id"]} if prev else {})})
        out = _ipostar_state(cid, did)
        return {**(_client_postar(out, a) if a.role == "client" else out), "recipient": pid, "duplicate": r["duplicate"]}


SENDING_MINUTES = 5          # dlhšie volanie služby byť nemôže (TIMEOUT): starší riadok SENDING ostal po páde programu


def _interrupted(s: dict | None) -> bool:
    return bool(s) and s["status"] == "SENDING" and not s["remote_id"] and (s["sent_at"] or "") < (dt.datetime.now() - dt.timedelta(minutes=SENDING_MINUTES)).isoformat(timespec="seconds")


def _not_sent_yet(cid: int, did: int, number: str, box: int, client: bool = False) -> dict | None:
    """Riadok predošlého pokusu, ktorý nebráni odoslaniu (neodoslaná, odmietnutá príjemcom, prerušené odosielanie), inak 409."""
    old = db.one("SELECT * FROM ipostar_sent WHERE company_id=? AND doc_id=? AND sandbox=?", (cid, did, box))
    claim = bool(old) and old["status"] == "SENDING" and not old["remote_id"]      # SENDING s označením poštára je skutočný stav zásielky
    if claim and not _interrupted(old):
        raise HTTPException(409, f"Faktúru {number} práve odosiela {not client and old['sent_by'] or 'iný používateľ'} - počkaj na výsledok a obnov náhľad dokladu")
    if old and old["status"] not in ("FAILED", "REJECTED") and not claim:
        raise HTTPException(409, f"Faktúra {number} už cez iPoštár odišla ({ipostar.STATUS.get(old['status'] or '', 'stav neznámy')})")
    return old


@app.post(P + "/c/{cid}/documents/{did}/ipostar/status", tags=["integrácie"])
def ipostar_status(cid: int, did: int, c: dict = Depends(company), a: Actor = Depends(actor)):
    """Zistí u poštára aktuálny stav odoslanej faktúry (čaká, odosiela sa, odoslaná, neodoslaná, odmietnutá)."""
    l = ipostar.link(cid)
    s = db.one("SELECT * FROM ipostar_sent WHERE company_id=? AND doc_id=? AND sandbox=?", (cid, did, _postar_box(l)))
    if not s:
        raise HTTPException(404, "Faktúra cez iPoštár neodišla")
    if s["status"] == "MANUAL":
        raise HTTPException(409, "Faktúra je označená ako odoslaná ručne - stav pozri v zákazníckej zóne iPoštár")
    if not s["remote_id"]:
        raise HTTPException(409, "Faktúra sa práve odosiela - počkaj na výsledok a obnov náhľad dokladu")
    try:
        r = ipostar.sent_status(l or {}, s["remote_id"])
    except ipostar.PostarError as e:
        _postar_error(e)
    with db.writing():
        db.run("UPDATE ipostar_sent SET status=coalesce(?, status), error=?, mls_status=?, checked_at=? WHERE company_id=? AND doc_id=? AND sandbox=? AND remote_id=?",
               (r["status"], r["error"], r["mls_status"], dt.datetime.now().isoformat(timespec="seconds"), cid, did, s["sandbox"], s["remote_id"]))
        if r["status"] == "REJECTED" != s["status"]:        # nové odoslanie stav prepíše, v histórii odmietnutie ostane
            db.audit(a.name, cid, "rejected", "document", did, {"via": "ipostar", "remote_id": s["remote_id"], "reason": r["error"], "sandbox": bool(s["sandbox"])})
    out = _ipostar_state(cid, did)
    return _client_postar(out, a) if a.role == "client" else out


@app.post(P + "/c/{cid}/documents/{did}/ipostar/manual", tags=["integrácie"])
def ipostar_mark(cid: int, did: int, data: dict = Body(default={}), c: dict = Depends(company), a: Actor = Depends(full)):
    """Po stratenej odpovedi poštára označí účtovník faktúru ako odoslanú: reason = dôvod, remote_id = označenie
    zo zákazníckej zóny (nepovinné). Platí potom ako odoslaná - zamkne sa a znova sa neposiela; v stave aj v histórii ostáva, že ide o ručné označenie."""
    d = _doc(cid, did)
    if d["kind"] != "FV" or not _may_be_sent(d):
        raise HTTPException(400, "Ako odoslaná sa dá označiť len vystavená faktúra s číslom z radu")
    reason, rid = str(data.get("reason") or "").strip()[:500], str(data.get("remote_id") or "").strip()[:100] or None
    if len(reason) < 3:
        raise HTTPException(400, "Napíš dôvod, prečo sa faktúra označuje ako odoslaná")
    box = _postar_box(ipostar.link(cid))
    _not_sent_yet(cid, did, d["number"], box)
    if not _unclear(cid, did):
        raise HTTPException(409, "Ručne sa označuje len faktúra, pri ktorej sa odosielanie skončilo bez jasnej odpovede iPoštár - túto odošli tlačidlom")
    db.run("INSERT OR REPLACE INTO ipostar_sent(company_id, doc_id, remote_id, status, sandbox, sent_at, sent_by, note) VALUES (?,?,?,'MANUAL',?,?,?,?)",
           (cid, did, rid, box, dt.datetime.now().isoformat(timespec="seconds"), a.name, reason))
    db.audit(a.name, cid, "mark-sent", "document", did, {"via": "ipostar", "number": d["number"], "reason": reason, "remote_id": rid, "sandbox": bool(box)})
    return _ipostar_state(cid, did)


@app.delete(P + "/c/{cid}/documents/{did}/ipostar/manual", tags=["integrácie"])
def ipostar_unmark(cid: int, did: int, c: dict = Depends(company), a: Actor = Depends(full)):
    """Zruší ručné označenie: faktúra je znova neodoslaná. Skutočná zásielka sa takto zrušiť nedá."""
    box = _postar_box(ipostar.link(cid))
    s = db.one("SELECT * FROM ipostar_sent WHERE company_id=? AND doc_id=? AND sandbox=? AND status='MANUAL'", (cid, did, box))
    if not s:
        raise HTTPException(409, "Faktúra nie je označená ako odoslaná ručne")
    db.run("DELETE FROM ipostar_sent WHERE company_id=? AND doc_id=? AND sandbox=?", (cid, did, box))
    db.audit(a.name, cid, "unmark-sent", "document", did, {"via": "ipostar", "reason": s["note"], "remote_id": s["remote_id"], "marked_by": s["sent_by"], "marked_at": s["sent_at"], "sandbox": bool(box)})
    return _ipostar_state(cid, did)


# ------------------------------------------------------------------ výkazy
@app.get(P + "/c/{cid}/reports/trial-balance", tags=["výkazy"])
def trial_balance(cid: int, date_from: str | None = None, date_to: str | None = None,
                  center_id: int | None = None, groups: int = 0, c: dict = Depends(company)):
    """groups=1: účet s analytikami dostane súčtový riadok (total) a zápisy bez analytiky riadok NNN.000 (bare)."""
    return ledger.trial_balance(cid, date_from or f"{c['year']}-01-01", date_to or f"{c['year']}-12-31", center_id, bool(groups))


@app.get(P + "/c/{cid}/reports/account/{account}", tags=["výkazy"])
def account_ledger(cid: int, account: str, date_from: str | None = None, date_to: str | None = None, limit: int = 0,
                   c: dict = Depends(company), a: Actor = Depends(actor)):
    """Pohyby účtu. limit=N: len posledných N riadkov, count = počet všetkých, carried = zostatok pred prvým vráteným.
    Klient s knihami na čítanie dostane z riadka to isté ako v denníku (JOURNAL_CLIENT) a obraty riadka. Odpoveď sa skladá priamo
    do JSON-u: pri účte s tisíckami zápisov je to niekoľkokrát rýchlejšie ako všeobecný prevod."""
    out = ledger.account_ledger(cid, account, date_from, date_to, max(0, int(limit or 0)))
    if a.role == "client":
        out["rows"] = _client_rows(cid, out["rows"], JOURNAL_CLIENT + ("turn_md", "turn_d", "counter", "running"))
    return Response(json.dumps(out, ensure_ascii=False, default=str), media_type="application/json")


@app.get(P + "/c/{cid}/reports/t-accounts", tags=["výkazy"])
def t_accounts(cid: int, date_from: str | None = None, date_to: str | None = None, prefix: str = "", c: dict = Depends(company)):
    return ledger.t_accounts(cid, date_from or f"{c['year']}-01-01", date_to or f"{c['year']}-12-31", prefix)


@app.get(P + "/c/{cid}/export/account.xlsx", tags=["výkazy"])
def export_account(cid: int, account: str, date_from: str | None = None, date_to: str | None = None, c: dict = Depends(company)):
    """Pohyby účtu v Exceli: počiatočný stav, zápisy s protiúčtom a priebežným zostatkom, obraty a konečný stav."""
    from openpyxl import Workbook
    from openpyxl.styles import Font
    a = ledger.account_ledger(cid, account, date_from or f"{c['year']}-01-01", date_to or f"{c['year']}-12-31")
    wb = Workbook()
    ws = wb.active
    ws.title = f"Účet {account}"[:31]
    ws.append([c["name"], None, f"Účet {account}", None, None, f"{a['date_from']} - {a['date_to']}"])
    ws.append(["Dátum", "Doklad", "Text", "Partner", "Protiúčet", "MD", "D", "Zostatok"])
    ws.append([None, None, "Počiatočný stav", None, None, None, None, a["ps"]])
    for r in a["rows"]:
        ws.append([dt.date.fromisoformat(r["date"]), r["doc_number"], r["text"], r["partner"], r["counter"],
                   r["turn_md"] or None, r["turn_d"] or None, r["running"]])
    ws.append([None, None, "Obraty a konečný stav", None, None, a["md"], a["d"], a["ks"]])
    for row in (ws[1], ws[2], ws[ws.max_row]):
        for cell in row:
            cell.font = Font(bold=True)
    for col, w in zip("ABCDEFGH", (11, 14, 46, 28, 10, 13, 13, 13)):
        ws.column_dimensions[col].width = w
    for row in ws.iter_rows(min_row=3):
        row[0].number_format = "DD.MM.YYYY"
        for cell in row[5:]:
            cell.number_format = "#,##0.00"
    buf = io.BytesIO()
    exports.defuse(wb).save(buf)
    return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="ucet_{account}_{a["date_to"]}.xlsx"'})


@app.get(P + "/c/{cid}/year-close", tags=["výkazy"])
def year_close_status(cid: int, year: int | None = None, c: dict = Depends(company)):
    return ledger.year_status(cid, year or c["year"])


@app.post(P + "/c/{cid}/year-close", tags=["výkazy"])
def year_close(cid: int, year: int | None = None, c: dict = Depends(company), a: Actor = Depends(full)):
    """Ročná uzávierka: uzávierkové zápisy cez 710 a 702 k 31.12. a otvorenie cez 701 k 1.1. nasledujúceho roka."""
    y = year or c["year"]
    ck = checks.year_end(c, y)
    if ck["errors"] and not ledger.year_status(cid, y)["closed"]:
        raise HTTPException(400, "Rok sa nedá uzavrieť: " + "; ".join(x["text"] for x in ck["checks"] if x["level"] == "err"))
    r = ledger.close_year(cid, y, a.name)
    if (c.get("locked_until") or "") < f"{y}-12-31":       # uzavretý rok je zamknutý: do neho sa už neúčtuje nič
        db.run("UPDATE companies SET locked_until=? WHERE id=?", (f"{y}-12-31", cid))
    db.audit(a.name, cid, "close-year", "period", None, r)
    return {**r, "locked_until": max(c.get("locked_until") or "", f"{y}-12-31")}


@app.get(P + "/c/{cid}/year-close/checks", tags=["výkazy"])
def year_close_checks(cid: int, year: int | None = None, c: dict = Depends(company)):
    """Kontrola pred uzavretím roka: chyby uzavretie zastavia, upozornenia treba pozrieť. income_tax = suma na doúčtovanie 591 / 341."""
    return checks.year_end(c, year or c["year"])


@app.post(P + "/c/{cid}/year-close/income-tax", tags=["výkazy"])
def year_close_income_tax(cid: int, year: int | None = None, c: dict = Depends(company), a: Actor = Depends(full)):
    """Doúčtuje daň z príjmov podľa kalkulácie interným dokladom 591 / 341 k 31. 12. (rozdiel oproti tomu, čo už na 591 je)."""
    y = year or c["year"]
    due = checks.year_end(c, y)["income_tax"]
    if not due:
        raise HTTPException(400, "Daň z príjmov je už zaúčtovaná alebo je zaúčtované viac, než vychádza z kalkulácie - oprav riadky ručne")
    did = ledger.create_document(cid, {"kind": "ID", "date_issue": f"{y}-12-31", "date_tax": f"{y}-12-31", "total": due, "text": f"Daň z príjmov {y}", "source": "dppo"}, a.name)
    ledger.post_document(cid, did, [{"date": f"{y}-12-31", "md": "591", "d": "341", "amount": due, "text": f"Daň z príjmov {y} podľa kalkulácie"}], "posted", a.name)
    db.audit(a.name, cid, "income-tax", "document", did, {"year": y, "amount": due})
    return _doc(cid, did)


@app.delete(P + "/c/{cid}/year-close", tags=["výkazy"])
def year_reopen(cid: int, year: int | None = None, c: dict = Depends(company), a: Actor = Depends(full)):
    """Zruší uzávierku roka. Zámok, ktorý dala uzávierka (31.12. toho roka), sa vráti na koniec predchádzajúceho uzavretého roka."""
    y = year or c["year"]
    if c.get("locked_until") == f"{y}-12-31":
        db.run("UPDATE companies SET locked_until=? WHERE id=?", (f"{y - 1}-12-31" if ledger.year_status(cid, y - 1)["closed"] else None, cid))
    return ledger.reopen_year(cid, y, a.name)


@app.get(P + "/c/{cid}/reports/open-items", tags=["výkazy"])
def open_items(cid: int, date_to: str | None = None, c: dict = Depends(company)):
    return ledger.mark_ibans(cid, ledger.open_items(cid, date_to, with_advances=True))


@app.get(P + "/c/{cid}/unclear", tags=["denník"])
def unclear_list(cid: int, c: dict = Depends(company), a: Actor = Depends(actor)):
    """Nevyjasnené riadky z výpisov (378.999 peniaze odišli, 379.999 peniaze prišli), zaúčtované aj v návrhoch: koľko z nich ostáva, návrh
    vyjasnenia, ktorý pripravil program, a položky saldokonta, ktoré mohli uhradiť. items = všetky položky na výber."""
    got = unclear.rows(cid)
    its = unclear.items(cid) if got else []
    index = unclear.Index(its)
    out = [{**{k: r[k] for k in ("id", "doc_id", "doc_number", "doc_kind", "date", "amount", "left", "out", "text", "partner", "ref", "bank_vs", "bank_kind", "status", "cleared_by", "proposal", "ver")},
            "candidates": unclear.candidates(r, index) if r["status"] == "posted" else []} for r in got]
    return {"rows": out, "out": ledger.r2(sum(r["left"] for r in out if r["out"])), "in": ledger.r2(sum(r["left"] for r in out if not r["out"])), "items": its}


@app.post(P + "/c/{cid}/unclear/clear", tags=["denník"])
def unclear_clear(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(actor)):
    """Vyjasniť: jeden interný doklad k jednému alebo viacerým zaúčtovaným riadkom. rows: [{id, account, partner_id, ref, nontax}], date =
    dátum účtovného prípadu (bez neho deň riadka, ak je obdobie otvorené). Účtovník doklad rovno zaúčtuje, rola s návrhmi vytvorí návrh."""
    if a.role not in ("full", "draft"):
        raise HTTPException(403, "Platby z výpisov vyjasňuje účtovník")
    picks = data.get("rows")
    if not isinstance(picks, list) or len(picks) > 500 or not all(isinstance(p, dict) for p in picks):
        raise HTTPException(400, "rows je zoznam riadkov na vyjasnenie")
    if data.get("date"):
        _check_year(c, data, "date")
    if not data.get("force"):
        by = {r["id"]: r for r in unclear.rows(cid)}
        ask = ledger.paid_twice(cid, [{**({"md": p.get("account"), "d": "221"} if by[p["id"]]["out"] else {"md": "221", "d": p.get("account")}), "ref": p.get("ref"), "partner_id": p.get("partner_id"),
                                       "amount": by[p["id"]]["left"]} for p in picks if p.get("id") in by and p.get("partner_id")])
        if ask:
            return {"needs_confirm": ask}
    did = unclear.clear(cid, picks, a.name, a.role == "full", data.get("date"))
    db.commit()
    return _doc(cid, did)


@app.get(P + "/c/{cid}/reports/ageing", tags=["výkazy"])
def ageing(cid: int, date_to: str | None = None, side: str = "R", c: dict = Depends(company)):
    """Saldokonto k dňu po partneroch a pásmach omeškania (v lehote, 1-30, 31-90, 91-180, 181-360, nad 360 dní). side: R pohľadávky, P záväzky."""
    return periodic.ageing(cid, date_to or dt.date.today().isoformat(), "P" if side == "P" else "R")


@app.get(P + "/c/{cid}/reports/inventory", tags=["výkazy"])
def inventory(cid: int, account: str, date_to: str | None = None, c: dict = Depends(company)):
    """Podklad inventúrneho súpisu saldokontného účtu k dňu: položky, súčet, zostatok účtu v hlavnej knihe, rozdiel."""
    return periodic.inventory(cid, date_to or f"{c['year']}-12-31", account)


@app.get(P + "/c/{cid}/reports/inventory.pdf", tags=["výkazy"])
def inventory_pdf(cid: int, account: str, date_to: str | None = None, c: dict = Depends(company)):
    """Inventúrny súpis a inventarizačný zápis saldokontného účtu k dňu (§ 30 ods. 2 a 3 zákona o účtovníctve), PDF na podpis."""
    day = date_to or f"{c['year']}-12-31"
    return Response(periodic.inventory_pdf(c, day, account), media_type="application/pdf",
                    headers={"Content-Disposition": _disposition(f"Inventurny_supis_{ledger.synth(account)}_{day}.pdf", "inline")})


@app.get(P + "/c/{cid}/reports/compare", tags=["výkazy"])
def compare(cid: int, a_from: str, a_to: str, b_from: str, b_to: str, c: dict = Depends(company)):
    """Náklady a výnosy dvoch období vedľa seba po syntetických účtoch, s rozdielom a zmenou v percentách."""
    return periodic.compare(cid, a_from, a_to, b_from, b_to)


@app.get(P + "/c/{cid}/year-open/reversal", tags=["závierka"])
def reversal(cid: int, c: dict = Depends(company)):
    """Čo by sa k 1. 1. otvoreného roka rozpustilo z časového rozlíšenia (381 až 385) a krátkodobých rezerv (323) minulého roka."""
    return periodic.reversal_status(cid, c["year"])


@app.post(P + "/c/{cid}/year-open/reversal", tags=["závierka"])
def reversal_create(cid: int, c: dict = Depends(company), a: Actor = Depends(actor)):
    """Založí interný doklad k 1. 1. s rozpustením ako návrh; schvaľuje ho účtovník po kontrole riadkov."""
    _staff(a)
    _check_year(c, {"d": f"{c['year']}-01-01"}, "d")
    return _doc(cid, periodic.reversal_create(cid, c["year"], a.name))


@app.get(P + "/c/{cid}/reports/statements", tags=["výkazy"])
def uz(cid: int, date_to: str | None = None, form: str | None = None, c: dict = Depends(company)):
    """Súvaha a VZaS: form = MUJ (mikro) alebo POD; predvolené je členenie nastavené pri firme."""
    return statements.statements_for(cid, date_to or f"{c['year']}-12-31", (form or c.get("uz_form") or "MUJ").upper())


@app.get(P + "/c/{cid}/export/statements.xlsx", tags=["výkazy"])
def export_statements(cid: int, date_to: str | None = None, form: str | None = None, c: dict = Depends(company)):
    f = (form or c.get("uz_form") or "MUJ").upper()
    data = statements.statements_xlsx(c, statements.statements_for(cid, date_to or f"{c['year']}-12-31", f))
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="vykazy_{f}_{c["year"]}.xlsx"'})


def _uz_opts(typ, zostavena, schvalena, poznamky) -> dict:
    return {"typ": typ or "riadna", "zostavena": zostavena, "schvalena": schvalena, "poznamky": poznamky}


def _disposition(name: str, kind: str = "attachment") -> str:
    """Hlavička s názvom súboru: hlavičky HTTP unesú len latin-1, takže názov ide bez diakritiky a celý ešte raz v UTF-8."""
    import unicodedata
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    plain = "".join(ch if ch.isalnum() or ch in "._ -" else "_" for ch in plain) or "subor"
    return f"{kind}; filename=\"{plain}\"; filename*=UTF-8''{urllib.parse.quote(name)}"


def _file(data: bytes, name: str, mime: str) -> Response:
    return Response(data, media_type=mime, headers={"Content-Disposition": _disposition(name)})


@app.get(P + "/c/{cid}/export/uz.xml", tags=["výkazy"])
def export_uz_xml(cid: int, date_to: str | None = None, form: str | None = None, typ: str | None = None, zostavena: str | None = None,
                  schvalena: str | None = None, poznamky: str = "1", c: dict = Depends(company)):
    """Účtovná závierka ako XML pre finančnú správu (UZPOD alebo UZMUJ, schémy 2014)."""
    f = (form or c.get("uz_form") or "MUJ").upper()
    uz = statements.statements_for(cid, date_to or f"{c['year']}-12-31", f)
    if uz.get("diff"):
        raise HTTPException(400, f"Súvaha nesedí o {uz['diff']} EUR - XML sa nevytvorí, kým aktíva a pasíva nie sú zhodné")
    try:
        data = efiling.uz_xml(c, uz, _uz_opts(typ, zostavena, schvalena, poznamky))
    except efiling.FilingError as e:
        raise HTTPException(400, str(e))
    return _file(data, f"UZ{f}_{c.get('dic') or cid}_{uz['date_to']}.xml", "application/xml")


@app.get(P + "/c/{cid}/export/uz.pdf", tags=["výkazy"])
def export_uz_pdf(cid: int, date_to: str | None = None, form: str | None = None, typ: str | None = None, zostavena: str | None = None,
                  schvalena: str | None = None, poznamky: str = "1", c: dict = Depends(company)):
    """Účtovná závierka ako PDF na tlačive finančnej správy (UZMUJv14 alebo UZPODv14)."""
    f = (form or c.get("uz_form") or "MUJ").upper()
    uz = statements.statements_for(cid, date_to or f"{c['year']}-12-31", f)
    return _file(forms_pdf.uz_form_pdf(c, uz, _uz_opts(typ, zostavena, schvalena, poznamky)),
                 f"UZ{f}_{c.get('dic') or cid}_{uz['date_to']}.pdf", "application/pdf")


def _dppo_inputs(inputs: str | None, c: dict) -> dict:
    """Vstupy kalkulácie z adresy; bez nich tie, ktoré účtovník zadal na obrazovke a sú uložené pri firme a roku."""
    try:
        return json.loads(inputs) if inputs else statements.dppo_inputs(c["id"], int(c["year"]))
    except ValueError:
        raise HTTPException(400, "inputs musí byť JSON")


@app.get(P + "/c/{cid}/export/dppo.xml", tags=["výkazy"])
def export_dppo_xml(cid: int, inputs: str | None = None, c: dict = Depends(company)):
    """Priznanie DPPO ako XML na načítanie do eDane (schéma vzoru 2025, od roka 2026 vzoru 2026). inputs = JSON rovnaký ako pri /reports/dppo."""
    i = _dppo_inputs(inputs, c)
    try:
        data = efiling.dppo_xml(c, statements.dppo(cid, int(i.get("year") or c["year"]), i), i)
    except efiling.FilingError as e:
        raise HTTPException(400, str(e))
    return _file(data, f"DPPOv{statements.dppo_form(int(i.get('year') or c['year'])) % 100}_{c.get('dic') or cid}_{i.get('year') or c['year']}.xml", "application/xml")


@app.get(P + "/c/{cid}/export/dppo.pdf", tags=["výkazy"])
def export_dppo_pdf(cid: int, inputs: str | None = None, c: dict = Depends(company)):
    i = _dppo_inputs(inputs, c)
    return _file(reports_pdf.dppo_pdf(c, statements.dppo(cid, int(i.get("year") or c["year"]), i)),
                 f"DPPO_{c.get('dic') or cid}_{i.get('year') or c['year']}.pdf", "application/pdf")


@app.get(P + "/c/{cid}/dmv", tags=["majetok"])
def dmv_calc(cid: int, year: int | None = None, paid: float | None = None, c: dict = Depends(company)):
    """Daň z motorových vozidiel za rok: riadky III. oddielu priznania za každé vozidlo, sumarizácia (r. 35 až 40), preddavky na ďalší rok."""
    try:
        return dmv.calc(c, year or c["year"], paid)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post(P + "/c/{cid}/dmv/post", tags=["majetok"])
def dmv_post(cid: int, year: int | None = None, c: dict = Depends(company), a: Actor = Depends(full)):
    """Zaúčtuje daň roka interným dokladom k 31. 12. (531 / 345)."""
    try:
        return dmv.post(c, year or c["year"], a.name)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get(P + "/c/{cid}/export/dmv.xml", tags=["majetok"])
def export_dmv(cid: int, year: int | None = None, paid: float | None = None, typ: str = "R", datum: str | None = None, vratit: int = 0,
               poznamky: str = "", c: dict = Depends(company)):
    """Priznanie k dani z motorových vozidiel ako XML pre eDane / portál FS (schéma DMVv25)."""
    try:
        tax = dmv.calc(c, year or c["year"], paid)
        data = efiling.dmv_xml(c, tax, {"typ": typ, "datum": datum, "vratit": vratit, "poznamky": poznamky})
    except (efiling.FilingError, ValueError) as e:
        raise HTTPException(400, str(e))
    return _file(data, f"DMV_{c.get('dic') or cid}_{tax['year']}.xml", "application/xml")


@app.get(P + "/c/{cid}/export/ozn87.xml", tags=["majetok"])
def export_ozn87(cid: int, year: int | None = None, c: dict = Depends(company), a: Actor = Depends(actor)):
    """Oznámenie o zániku daňovej povinnosti podľa § 8 ods. 7 (OZN87v19) za vozidlá so zánikom k 31. 12. predošlého roka."""
    y = year or c["year"]
    try:
        data = efiling.ozn87_xml(c, y, dmv.calc(c, y)["ended_before"], a.name if a.name not in ("user", "účtovník") else "")
    except (efiling.FilingError, ValueError) as e:
        raise HTTPException(400, str(e))
    return _file(data, f"OZN87_{c.get('dic') or cid}_{y}.xml", "application/xml")


@app.get(P + "/c/{cid}/dmv/payment.{fmt}", tags=["majetok"])
def dmv_payment(cid: int, fmt: str, year: int | None = None, paid: float | None = None, from_iban: str | None = None, c: dict = Depends(company)):
    """Úhrada dane z motorových vozidiel: pdf = údaje pre klienta s QR kódom, xml = prevodný príkaz SEPA."""
    tax = dmv.calc(c, year or c["year"], paid)
    pay = tax["payment"]
    if not pay:
        raise HTTPException(400, "Za tento rok nie je čo uhrádzať")
    if not pay["iban"]:
        raise HTTPException(400, "Firma nemá vyplnené OÚD - účet správcu dane sa nedá zložiť")
    n = lambda v: f"{v:,.2f}".replace(",", " ").replace(".", ",") + " EUR"
    if fmt == "xml":
        x, _ = exports.sepa(_payer(cid, c, from_iban), [{"name": pay["prijemca"], "iban": pay["iban"], "amount": pay["suma"], "vs": pay["vs"], "text": f"DzMV {tax['year']}"}],
                            pay["splatnost"], f"DMV-{tax['year']}")
        return _file(x.encode() if isinstance(x, str) else x, f"DMV_{tax['year']}_uhrada.xml", "application/xml")
    pdf = invoicing.tax_payment_pdf(c, f"Úhrada dane z motorových vozidiel za rok {tax['year']}", pay,
                                    [("Daň za všetky vozidlá (r. 36)", n(tax["r36"])), ("Zaplatené preddavky (r. 37)", n(tax["r37"])), ("Daň na úhradu (r. 38)", n(tax["r38"]))],
                                    "Daň sa platí na účet správcu dane: predčíslie dane z motorových vozidiel 501163 a osobný účet daňovníka (OÚD).")
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": _disposition(f"DMV_{tax['year']}_uhrada.pdf", "inline")})


@app.get(P + "/c/{cid}/export/ozn493.xml", tags=["výkazy"])
def export_ozn493(cid: int, lehota: str, zahranicie: int = 0, c: dict = Depends(company), a: Actor = Depends(actor)):
    """Oznámenie o predĺžení lehoty na podanie priznania (§ 49 ods. 3 ZDP), schéma OZN493v24."""
    try:
        data = efiling.ozn493_xml(c, c["year"], lehota, bool(zahranicie), a.name if a.name not in ("user", "účtovník") else "")
    except efiling.FilingError as e:
        raise HTTPException(400, str(e))
    return _file(data, f"OZN493_{c.get('dic') or cid}_{c['year']}.xml", "application/xml")


@app.post(P + "/c/{cid}/reports/dppo", tags=["výkazy"])
def dppo(cid: int, inputs: dict = Body(default={}), c: dict = Depends(company), a: Actor = Depends(actor)):
    """Kalkulácia DPPO. Vstupy z obrazovky sa pri firme a roku ukladajú (rola účtovníka), aby s nimi počítala aj kontrola
    pred uzávierkou, zaúčtovanie dane 591 / 341, XML a PDF; `stored: true` počíta s uloženými vstupmi bez ich zmeny."""
    y = int(inputs.get("year") or c["year"])
    if inputs.get("stored"):
        inputs = {**statements.dppo_inputs(cid, y), "year": y}
    elif a.role in ("full", "draft"):
        statements.save_dppo_inputs(cid, y, {k: v for k, v in inputs.items() if k not in ("year", "stored")})
        db.commit()
    return {**statements.dppo(cid, y, inputs), "inputs": {k: v for k, v in inputs.items() if k not in ("year", "stored")}}


@app.post(P + "/c/{cid}/reports/dppo/record", tags=["výkazy"])
def dppo_record(cid: int, inputs: dict = Body(default={}), c: dict = Depends(company), a: Actor = Depends(full)):
    """Zapíše rok do evidencie daňových strát: stratu roka, alebo čerpanie starších strát podľa kalkulácie."""
    return statements.record_tax_year(cid, int(inputs.get("year") or c["year"]), inputs, a.name)


@app.get(P + "/c/{cid}/tax-losses", tags=["výkazy"])
def tax_losses(cid: int, year: int | None = None, c: dict = Depends(company)):
    return statements.loss_register(cid, year or c["year"])


@app.post(P + "/c/{cid}/tax-losses", tags=["výkazy"])
def tax_loss_add(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full), request: Request = None):
    """Ručný zápis straty z minulých rokov (year, amount, note) - napr. pri prevzatí firmy z iného softvéru."""
    if float(data.get("amount") or 0) <= 0:
        raise HTTPException(400, "Zadaj rok a kladnú sumu straty")
    _shown(request, a, cid, db.one("SELECT * FROM tax_losses WHERE company_id=? AND year=?", (cid, int(data["year"]))), "obj='tax_loss' AND obj_id=?", (int(data["year"]),))
    db.audit(a.name, cid, "save", "tax_loss", int(data["year"]), {"amount": float(data["amount"]), "used_prior": float(data.get("used_prior") or 0)})
    used = float(data.get("used_prior") or 0)
    if used < 0 or used > float(data["amount"]):
        raise HTTPException(400, "Už uplatnená časť musí byť medzi nulou a výškou straty")
    db.run("INSERT OR REPLACE INTO tax_losses(company_id, year, amount, note, used_prior) VALUES (?,?,?,?,?)",
           (cid, int(data["year"]), float(data["amount"]), data.get("note") or "ručný zápis", used))
    return statements.loss_register(cid, c["year"])


@app.get(P + "/fx/rate", tags=["cudzia mena"])
def fx_rate(currency: str, date: str, day_before: int = 1, a: Actor = Depends(actor)):
    """Referenčný kurz ECB: day_before=1 kurz na účtovný prípad z dňa `date` (deň predtým), 0 kurz vyhlásený v deň `date` (závierka)."""
    d = (dt.date.fromisoformat(date) - dt.timedelta(days=1)).isoformat() if day_before else date
    return fx.get(currency, d)


@app.post(P + "/fx/rates", tags=["cudzia mena"])
def fx_rate_set(data: dict = Body(...), a: Actor = Depends(full)):
    _admin(a)
    """Ručný kurz (date, currency, rate = jednotiek meny za 1 EUR) - má prednosť pred stiahnutým."""
    fx.set_rate(data["date"], data["currency"], float(data["rate"]))
    return fx.get(data["currency"], data["date"], fetch=False)


@app.get(P + "/c/{cid}/fx/open", tags=["cudzia mena"])
def fx_open(cid: int, date: str | None = None, c: dict = Depends(company)):
    """Otvorené pohľadávky a záväzky v cudzej mene k dátumu s návrhom precenenia kurzom toho dňa."""
    d = date or f"{c['year']}-12-31"
    return {"date": d, "rows": fx.open_positions(cid, d),
            "posted": db.one("SELECT id, number FROM documents WHERE company_id=? AND source='fx' AND date_tax=?", (cid, d))}


@app.post(P + "/c/{cid}/fx/revalue", tags=["cudzia mena"])
def fx_revalue(cid: int, date: str | None = None, c: dict = Depends(company), a: Actor = Depends(full)):
    """Zaúčtuje precenenie otvorených položiek v cudzej mene ku dňu závierky (563 / 663) jedným interným dokladom."""
    return fx.revalue(cid, date or f"{c['year']}-12-31", a.name)


@app.get(P + "/c/{cid}/related-tx", tags=["výkazy"])
def related_list(cid: int, year: int | None = None, c: dict = Depends(company)):
    """Transakcie závislých osôb roka (tabuľka I priznania DPPO) a číselník druhov transakcií."""
    return {"rows": statements.related_tx(cid, year or c["year"]), "kinds": statements.related_kinds(year or c["year"])}


@app.post(P + "/c/{cid}/related-tx", tags=["výkazy"])
def related_add(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full), request: Request = None):
    """Riadok tabuľky I: kind podľa číselníka tlačiva (related_kinds), amount (vplyv na základ dane: výnos kladne, náklad záporne), name, country
    (číselný kód štátu, napr. 703). Od roka 2026 aj agg (skupina transakcií), perm_est (stála prevádzkareň) a úvery a pôžičky druhu U01 až U05:
    amount je najvyššia suma počas obdobia, closing stav ku koncu obdobia."""
    year = int(data.get("year") or c["year"])
    kinds, kind = statements.related_kinds(year), str(data.get("kind") or "").strip().upper().zfill(2)
    country = str(data.get("country") or "").strip()
    if kind not in kinds or not (data.get("name") or "").strip() or not float(data.get("amount") or 0):
        raise HTTPException(400, "Riadok potrebuje druh transakcie z číselníka tlačiva, sumu a názov závislej osoby")
    if country and not re.fullmatch(r"\d{3}", country):
        raise HTTPException(400, "Kód štátu je trojmiestne číslo podľa číselníka v tlačive (Slovensko 703, Česko 203)")
    row = {"company_id": cid, "year": year, "form": statements.dppo_form(year), "agg": 1 if data.get("agg") else 0, "perm_est": 1 if data.get("perm_est") else 0,
           "closing": round(float(data.get("closing") or 0), 2) if kind.startswith("U") else None, "kind": kind, "amount": round(float(data["amount"]), 2),
           "name": data["name"].strip()[:80], "country": country or None}
    if data.get("id"):
        old = db.one("SELECT * FROM related_tx WHERE company_id=? AND id=?", (cid, int(data["id"])))
        if not old:                         # riadok inej firmy alebo už zmazaný: predtým sa prepísal riadok s tým id, nech patril komukoľvek
            raise HTTPException(404, "Riadok tabuľky I neexistuje - načítaj obrazovku znova")
        _shown(request, a, cid, old, "obj='related_tx' AND obj_id=?", (int(data["id"]),))
        db.update("related_tx", int(data["id"]), row)
        db.audit(a.name, cid, "update", "related_tx", int(data["id"]), {k: [old.get(k), row[k]] for k in ("kind", "amount", "name", "country") if old.get(k) != row[k]})
    else:
        db.audit(a.name, cid, "create", "related_tx", db.insert("related_tx", row), {"kind": kind, "name": row["name"], "amount": row["amount"]})
    return related_list(cid, row["year"], c)


@app.delete(P + "/c/{cid}/related-tx/{rid}", tags=["výkazy"])
def related_delete(cid: int, rid: int, c: dict = Depends(company), a: Actor = Depends(full), request: Request = None):
    old = db.one("SELECT * FROM related_tx WHERE company_id=? AND id=?", (cid, rid))
    _shown(request, a, cid, old, "obj='related_tx' AND obj_id=?", (rid,))
    if old:
        db.audit(a.name, cid, "delete", "related_tx", rid, {"kind": old.get("kind"), "name": old.get("name"), "amount": old.get("amount")})
    db.run("DELETE FROM related_tx WHERE company_id=? AND id=?", (cid, rid))
    return related_list(cid, None, c)


@app.get(P + "/c/{cid}/export/dppo-form.pdf", tags=["výkazy"])
def export_dppo_form(cid: int, inputs: str | None = None, c: dict = Depends(company)):
    """Priznanie DPPO na tlačive finančnej správy (vzor DPPOv25, od roka 2026 DPPOv26) - vyplnené rovnakými údajmi ako XML."""
    i = _dppo_inputs(inputs, c)
    try:
        data = forms_pdf.dppo_form_pdf(c, statements.dppo(cid, int(i.get("year") or c["year"]), i), i)
    except efiling.FilingError as e:
        raise HTTPException(400, str(e))
    return _file(data, f"DPPO_{c.get('dic') or cid}_{i.get('year') or c['year']}_tlacivo.pdf", "application/pdf")


@app.get(P + "/c/{cid}/min-tax", tags=["výkazy"])
def min_tax_list(cid: int, year: int | None = None, c: dict = Depends(company)):
    """Evidencia kladných rozdielov medzi minimálnou daňou a daňou (§ 46b ods. 5 ZDP, tabuľka K priznania)."""
    return statements.min_tax_register(cid, year or c["year"])


@app.post(P + "/c/{cid}/min-tax", tags=["výkazy"])
def min_tax_add(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full), request: Request = None):
    """Ručný zápis kladného rozdielu z minulých období (year, amount, used_prior, note) - napr. z priznaní podaných mimo programu."""
    if float(data.get("amount") or 0) <= 0:
        raise HTTPException(400, "Zadaj rok a kladnú sumu rozdielu")
    _shown(request, a, cid, db.one("SELECT * FROM min_tax WHERE company_id=? AND year=?", (cid, int(data["year"]))), "obj='min_tax' AND obj_id=?", (int(data["year"]),))
    db.audit(a.name, cid, "save", "min_tax", int(data["year"]), {"amount": float(data["amount"]), "used_prior": float(data.get("used_prior") or 0)})
    used = float(data.get("used_prior") or 0)
    if used < 0 or used > float(data["amount"]):
        raise HTTPException(400, "Už započítaná časť musí byť medzi nulou a výškou rozdielu")
    db.run("INSERT OR REPLACE INTO min_tax(company_id, year, amount, used_prior, note) VALUES (?,?,?,?,?)",
           (cid, int(data["year"]), float(data["amount"]), used, data.get("note") or "ručný zápis"))
    return statements.min_tax_register(cid, c["year"])


@app.delete(P + "/c/{cid}/min-tax/{year}", tags=["výkazy"])
def min_tax_delete(cid: int, year: int, c: dict = Depends(company), a: Actor = Depends(full), request: Request = None):
    old = db.one("SELECT * FROM min_tax WHERE company_id=? AND year=?", (cid, year))
    _shown(request, a, cid, old, "obj='min_tax' AND obj_id=?", (year,))
    if old:
        db.audit(a.name, cid, "delete", "min_tax", year, {"amount": old.get("amount")})
    db.run("DELETE FROM min_tax WHERE company_id=? AND year=?", (cid, year))
    db.run("DELETE FROM min_tax_use WHERE company_id=? AND min_year=?", (cid, year))
    return statements.min_tax_register(cid, c["year"])


@app.delete(P + "/c/{cid}/tax-losses/{year}", tags=["výkazy"])
def tax_loss_delete(cid: int, year: int, c: dict = Depends(company), a: Actor = Depends(full), request: Request = None):
    old = db.one("SELECT * FROM tax_losses WHERE company_id=? AND year=?", (cid, year))
    _shown(request, a, cid, old, "obj='tax_loss' AND obj_id=?", (year,))
    if old:
        db.audit(a.name, cid, "delete", "tax_loss", year, {"amount": old.get("amount")})
    db.run("DELETE FROM tax_losses WHERE company_id=? AND year=?", (cid, year))
    db.run("DELETE FROM tax_loss_use WHERE company_id=? AND loss_year=?", (cid, year))
    return statements.loss_register(cid, c["year"])


@app.get(P + "/c/{cid}/reports/interim", tags=["výkazy"])
def interim(cid: int, as_of: str | None = None, extra_revenue: float = 0, extra_cost: float = 0,
            c: dict = Depends(company)):
    return statements.interim(cid, c["year"], as_of, extra_revenue, extra_cost)


@app.get(P + "/c/{cid}/reports/centers", tags=["výkazy"])
def by_center(cid: int, c: dict = Depends(company)):
    """Náklady a výnosy podľa stredísk a zákaziek."""
    rows = db.q("""SELECT coalesce(z.code, s.code, '(bez)') AS code, coalesce(z.name, s.name, '') AS name,
                          sum(CASE WHEN e.d LIKE '6%' THEN e.amount WHEN e.md LIKE '6%' THEN -e.amount ELSE 0 END) AS vynosy,
                          sum(CASE WHEN e.md LIKE '5%' THEN e.amount WHEN e.d LIKE '5%' THEN -e.amount ELSE 0 END) AS naklady
                   FROM entries e LEFT JOIN centers s ON s.id=e.center_id LEFT JOIN centers z ON z.id=e.project_id
                   LEFT JOIN documents dd ON dd.id=e.doc_id
                   WHERE e.company_id=? AND e.status='posted' AND (e.md LIKE '5%' OR e.d LIKE '5%' OR e.md LIKE '6%' OR e.d LIKE '6%')
                     AND e.date BETWEEN ? AND ? AND coalesce(dd.kind, '') NOT IN ('PS', 'UZ') AND coalesce(dd.source, '') <> 'uzavierka'
                   GROUP BY 1, 2 ORDER BY 1""", (cid, f"{c['year']}-01-01", f"{c['year']}-12-31"))
    for r in rows:
        r["vynosy"], r["naklady"] = ledger.r2(r["vynosy"]), ledger.r2(r["naklady"])
        r["vh"] = ledger.r2(r["vynosy"] - r["naklady"])
    return rows


@app.get(P + "/c/{cid}/export/hk.xlsx", tags=["výkazy"])
def export_hk(cid: int, date_from: str | None = None, date_to: str | None = None, c: dict = Depends(company)):
    """Hlavná kniha (obratová predvaha) v Exceli."""
    from openpyxl import Workbook
    tb = ledger.trial_balance(cid, date_from or f"{c['year']}-01-01", date_to or f"{c['year']}-12-31")
    wb = Workbook()
    ws = wb.active
    ws.title = "Hlavná kniha"
    ws.append(["Účet", "Názov", "Počiatočný stav", "Obrat MD", "Obrat Dal", "Konečný stav"])
    for r in tb["rows"]:
        ws.append([r["account"], r["name"], r["ps"], r["md"], r["d"], r["ks"]])
    buf = io.BytesIO()
    exports.defuse(wb).save(buf)
    return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="HK_{c["year"]}.xlsx"'})


@app.get(P + "/c/{cid}/export/saldo.xlsx", tags=["výkazy"])
def export_saldo(cid: int, side: str = "R", date_to: str | None = None, partner_id: int | None = None,
                 c: dict = Depends(company)):
    """Saldokonto pre klienta: side=R pohľadávky (odberatelia), side=P záväzky (dodávatelia)."""
    as_of = date_to or dt.date.today().isoformat()
    items = [i for i in ledger.open_items(cid, date_to) if i["side"] == side and (not partner_id or i["partner_id"] == partner_id) and not i.get("unclear") and not i.get("gateway")]
    name = f"saldo_{'odberatelia' if side == 'R' else 'dodavatelia'}_{as_of}.xlsx"
    return Response(exports.saldo_xlsx(c, items, side, as_of),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": _disposition(name)})


def _partner_bic(cid: int, pid: int | None, iban: str | None) -> str | None:
    """BIC účtu partnera: pri ďalšom účte jeho vlastný, pri hlavnom BIC partnera. Slovenský účet ho nepotrebuje (exports.bic_of)."""
    if not pid or not iban:
        return None
    r = db.one("SELECT bic FROM partner_ibans WHERE company_id=? AND partner_id=? AND iban=?", (cid, pid, iban))
    if r:
        return r["bic"]
    p = db.one("SELECT iban, bic FROM partners WHERE id=? AND company_id=?", (pid, cid))
    return p["bic"] if p and ledger.norm_iban(p["iban"]) == iban else None


def _fs_checks(cid: int, c: dict, pay: list[dict]) -> dict | None:
    """Účty príjemcov voči zoznamu účtov oznámených Finančnej správe (app/fsiban.py): len keď je firma platiteľ DPH a príjemca má slovenské
    IČ DPH. Vráti {list_date, checked, not_listed: [{partner, iban}], no_accounts: [...]} na zápis k príkazu a na upozornenie pred ním."""
    if not c.get("vat_payer"):
        return None
    st = fsiban.state()
    out: dict = {"list_date": st.get("list_date"), "loaded": bool(st.get("loaded")), "checked": 0, "not_listed": [], "no_accounts": []}
    vats = {p["id"]: p["ic_dph"] for p in db.q("SELECT id, ic_dph FROM partners WHERE company_id=?", (cid,))}
    for p in pay:
        r = fsiban.check(vats.get(p.get("partner_id")), p.get("iban"))
        if r in (fsiban.LISTED, fsiban.NOT_LISTED, fsiban.NO_ACCOUNTS):
            out["checked"] += 1
        if r in (fsiban.NOT_LISTED, fsiban.NO_ACCOUNTS):
            out[r].append({"partner": p.get("name"), "iban": p.get("iban")})
    return out


def _payer(cid: int, c: dict, iban: str | None) -> dict:
    """Firma s účtom, z ktorého ide príkaz na úhradu: jeden z jej eurových bankových účtov, bez voľby IBAN firmy."""
    iban = ledger.norm_iban(iban)
    if not iban or iban == ledger.norm_iban(c.get("iban")):
        return c
    if not any(b["iban"] == iban and (b.get("currency") or "EUR") == "EUR" for b in bank.accounts(cid)):
        raise HTTPException(400, "Účet, z ktorého sa má platiť, musí byť jeden z eurových bankových účtov firmy (Nastavenia, Bankové účty)")
    return {**c, "iban": iban}


def _sepa_items(cid: int, c: dict, data: dict) -> list[dict]:
    """Položky príkazu na úhradu zo saldokonta podľa výberu obrazovky: suma z aktuálneho zostatku, účet zvolený, z faktúry alebo hlavný."""
    want = {(i["account"], i.get("partner_id"), i.get("ref")): ledger.norm_iban(i.get("iban")) for i in data.get("items", [])}
    pay = []
    for o in ledger.open_items(cid, with_advances=True):
        key = (o["account"], o["partner_id"], o["ref"])
        if o["side"] == "P" and key in want and o["balance"] < 0 and not ledger.no_party(o["account"]):       # nevyjasnený príjem sa príkazom nevracia
            iban = want[key] or o["pay_iban"]          # zvolený účet musí byť účet partnera alebo účet z faktúry
            if want[key] and want[key] not in (*o["ibans"], o["pay_iban"]):
                raise HTTPException(400, f"Účet {want[key]} nepatrí partnerovi {o['partner']} ani nie je na faktúre - pridaj ho partnerovi v adresári")
            pay.append({"name": o["partner"], "iban": iban, "amount": -o["balance"], "vs": ledger.digits(o["ref"]), "partner_id": o["partner_id"],
                        "bic": _partner_bic(cid, o["partner_id"], iban), "text": f"{c['name']} - úhrada {o['ref'] or o['doc_number']}"})
    return pay


@app.post(P + "/c/{cid}/export/sepa-check", tags=["výkazy"])
def export_sepa_check(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    """Pred príkazom na úhradu: účty príjemcov so slovenským IČ DPH voči zoznamu účtov oznámených Finančnej správe (§ 6 a § 69 ods. 13
    písm. c) zákona o DPH). Nič nezapisuje; ten istý výsledok sa zapíše do histórie pri vytvorení príkazu. Firma, ktorá nie je platiteľ, nič neoveruje."""
    return _fs_checks(cid, c, _sepa_items(cid, c, data)) or {"loaded": None, "checked": 0, "not_listed": [], "no_accounts": []}


@app.post(P + "/c/{cid}/export/sepa.xml", tags=["výkazy"])
def export_sepa(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    """Hromadný prevodný príkaz (pain.001.001.09) na úhradu vybraných záväzkov.
    items: [{account, partner_id, ref, iban}] zo saldokonta; suma sa berie z aktuálneho zostatku. iban položky = účet príjemcu
    (bez neho účet z faktúry, inak hlavný účet partnera). from_iban = účet firmy, z ktorého sa platí (bez neho IBAN firmy).
    new_ok = potvrdená platba na účty, ktoré nikto neoveril (iban_state = new); bez toho sa príkaz odmietne.
    K príkazu sa do histórie zapíše, voči zoznamu účtov Finančnej správy z ktorého dňa boli účty príjemcov overené a ktoré v ňom neboli."""
    pay = _sepa_items(cid, c, data)
    unchecked = [{"partner": p["name"], "iban": p["iban"]} for p, s in zip(pay, ledger.iban_states(cid, [(p["partner_id"], p["iban"]) for p in pay])) if s["state"] == "new"]
    if unchecked and data.get("new_ok") is not True:
        raise HTTPException(400, clientview.NEW_ACCOUNT + ", ".join(f"{x['partner']} {x['iban']}" for x in unchecked))
    xml, skipped = exports.sepa(_payer(cid, c, data.get("from_iban")), pay, data.get("date") or dt.date.today().isoformat(), "zavazky")
    db.audit(a.name, cid, "export", "sepa", None, {"count": len(pay) - len(skipped), "skipped": skipped, "new_accounts": unchecked, "fs_iban": _fs_checks(cid, c, pay)})
    db.commit()
    return Response(xml, media_type="application/xml",
                    headers={"Content-Disposition": 'attachment; filename="prikaz_na_uhradu.xml"',
                             "X-Skipped": urllib.parse.quote("; ".join(skipped))})


@app.post(P + "/c/{cid}/import/ekasa", tags=["doklady"])
def import_ekasa(cid: int, body: bytes = Depends(_raw), revenue_account: str = "602", cash_account: str = "211",
                       filename: str = "ekasa.xlsx", c: dict = Depends(company), a: Actor = Depends(actor)):
    """Mesačný export sumárnych obratov z eKasa zóny FS SR (XLSX) -> návrh dokladu s tržbami podľa sadzieb DPH."""
    r = imports.import_ekasa(c, body, revenue_account, cash_account, filename, a.name)
    db.commit()
    return {**r, "document": _doc(cid, r["doc_id"])}


@app.post(P + "/c/{cid}/documents/{did}/ekasa-card", tags=["doklady"])
def ekasa_card(cid: int, did: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(actor)):
    """Platby kartou za mesiac podľa pokladníc ({kód pokladnice: suma}) - preúčtujú sa z pokladnice na účet terminálu
    (_account z tabuľky poskytovateľov; bez neho jediný terminál firmy, inak 315.199)."""
    _unposted_only(a, cid, doc_id=did)
    imports.set_ekasa_card(c, did, data, a.name)
    return _doc(cid, did)


@app.post(P + "/c/{cid}/import/journal-csv", tags=["denník"])
def import_csv(cid: int, body: bytes = Depends(_raw), dry: int = 0, force: int = 0, closing: int = 0, filename: str = "dennik.csv",
                     c: dict = Depends(company), a: Actor = Depends(full)):
    """Import denníka z CSV (oddeľovač ;). Povinné stĺpce datum;suma;md;dal, riadky spája stĺpec doklad. Voliteľné: popis, druh, cislo,
    partner, ico, vs, splatnost, kod_dph, zd, mena, suma_mena, pripocitatelna, odpocitatelna, paragraf.
    dry=1 nič nezapíše a vráti správu (počty, obraty účtov, upozornenia, chyby s číslom riadka). Ten istý súbor sa druhýkrát
    nenačíta (force=1 to obíde). Riadky na 702 a 710 sa vynechajú (closing=1 ich ponechá)."""
    return imports.import_journal(c, body, a.name, bool(dry), bool(force), bool(closing), filename)


@app.get(P + "/c/{cid}/opening", tags=["denník"])
def opening_state(cid: int, year: int | None = None, c: dict = Depends(company)):
    """Počiatočné stavy roka: či ich firma má, či má staršie zápisy a koľko účtov má stĺpec minulého obdobia z predvahy."""
    return opening.state(cid, year or c["year"])


@app.post(P + "/c/{cid}/opening", tags=["denník"])
def opening_load(cid: int, body: bytes = Depends(_raw), dry: int = 1, year: int | None = None, c: dict = Depends(company), a: Actor = Depends(full)):
    """Počiatočné stavy z obratovej predvahy k 31. 12. minulého roka (CSV alebo XLSX): účet, konečný stav MD a DAL alebo zostatok so znamienkom,
    nepovinne partner, IČO, VS a splatnosť. dry=1 len skontroluje. Zápis založí doklady počiatočných stavov a stĺpec minulého obdobia vo výkazoch."""
    if len(body) > 5_000_000:
        raise HTTPException(400, "Predvaha je väčšia ako 5 MB")
    return opening.load(c, year or c["year"], body, a.name, bool(dry))


@app.delete(P + "/c/{cid}/opening/prior", tags=["denník"])
def opening_prior_clear(cid: int, year: int | None = None, c: dict = Depends(company), a: Actor = Depends(full)):
    """Zmaže stĺpec minulého obdobia načítaný z predvahy (doklady počiatočných stavov ostávajú, mažú sa v Dokladoch)."""
    return {"deleted": opening.clear(cid, (year or c["year"]) - 1, a.name)}


# ------------------------------------------------------------------ kontrola obdobia
@app.get(P + "/c/{cid}/checks/{period}", tags=["výkazy"])
def period_checks(cid: int, period: str, c: dict = Depends(company)):
    """Kontrola obdobia pred uzavretím (2026-11 alebo 2026-Q4): nezaúčtované doklady, dvojité faktúry a pohyby peňazí, stavy výpisov,
    záporná pokladnica, nevyjasnené riadky výpisov, zostatky 395 a 261, nezvyčajné súvzťažnosti, saldokonto bez partnera alebo VS, tržby proti evidencii DPH
    a účet 343 proti výsledku priznania. Každá kontrola má úroveň err, warn alebo ok a položky s odkazom na doklad."""
    if not re.fullmatch(r"\d{4}-(\d{2}|Q[1-4])", period):
        raise HTTPException(400, "Obdobie zadaj ako RRRR-MM alebo RRRR-Q1 až Q4")
    return checks.period_end(c, period)


# ------------------------------------------------------------------ DPH
@app.get(P + "/c/{cid}/vat/{period}", tags=["DPH"])
def vat_all(cid: int, period: str, c: dict = Depends(company)):
    """Priznanie, KV, SV a OSS za obdobie (2026-11 alebo 2026-Q4) naraz, s údajmi na úhradu."""
    ret, k, s = vat.dph_return(cid, period), vat.kv(cid, period), vat.sv(cid, period)
    seen = {"state": vat.seen_state(cid, period, (ret, k, s)), "result": ret["result"], "at": db.one("SELECT datetime('now') AS t")["t"]}
    out = {"dph": ret, "kv": k, "sv": s, "seen": seen, "payment_text": vat.payment_text(c, ret),
           "mail": vat.payment_mail(c, ret), "label": vat.period_label(period), "pending": vat.pending(cid, period)}
    quarter = period if "Q" in period else f"{period[:4]}-Q{(int(period[5:7]) - 1) // 3 + 1}"
    out["oss"] = vat.oss(cid, quarter)
    out["lock"] = vat.filing(cid, period)
    return out


@app.put(P + "/c/{cid}/vat/{period}/state", tags=["DPH"])
def vat_state(cid: int, period: str, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(actor)):
    """Pracovný stav obdobia DPH pred uzavretím: state "sent" = priznanie odoslané klientovi na odsúhlasenie, null = zrušiť.
    Vidno ho na obrazovke Moje firmy; uzavretím obdobia stráca význam."""
    _staff(a)
    vat.period_bounds(period)
    state = data.get("state")
    if state not in (None, "", "sent"):
        raise HTTPException(400, "Stav obdobia DPH: sent alebo prázdny")
    db.run("DELETE FROM vat_status WHERE company_id=? AND period=?", (cid, period))
    if state:
        db.run("INSERT INTO vat_status (company_id, period, state, by, at) VALUES (?,?,?,?,?)", (cid, period, state, a.name, dt.date.today().isoformat()))
    db.audit(a.name, cid, "vat-state", "vat", None, {"period": period, "state": state or None})
    return {"period": period, "state": state or None}


@app.post(P + "/c/{cid}/vat/{period}/close", tags=["DPH"])
def vat_close(cid: int, period: str, data: dict = Body(default={}), c: dict = Depends(company), a: Actor = Depends(full)):
    """Uzavrie obdobie DPH po podaní priznania. Zaúčtované riadky s kódom DPH v ňom a v skorších obdobiach sa už nedajú pridať, meniť
    ani mazať; doklady bez DPH (banka, mzdy, interné doklady) sa účtujú ďalej. Uloží sa stav priznania pri uzavretí.
    seen = pole seen z GET /vat/{obdobie}: ak sa odvtedy doklady obdobia zmenili, odpoveď nesie needs_confirm a nič sa neuzavrie bez force=true."""
    if isinstance(data.get("seen"), dict) and not data.get("force") and c.get("vat_payer"):
        ask = [vat.close_question(cid, period, data["seen"])]
        try:
            end = vat.period_bounds(period)[1]
        except Exception:
            end = None
        if end and dt.date.today().isoformat() <= end:        # obdobie ešte beží: doklady s DPH, ktoré do konca obdobia prídu, sa doň už nezaúčtujú
            ask.append(f"Obdobie sa ešte neskončilo (končí {'.'.join(reversed(end.split('-')))}). Po uzavretí sa doň doklady s DPH už nezaúčtujú. Uzavrieť už teraz?")
        if any(ask):
            return {"needs_confirm": "\n".join(x for x in ask if x)}
    return vat.close_period(c, period, a.name)


@app.post(P + "/c/{cid}/vat/{period}/reopen", tags=["DPH"])
def vat_reopen(cid: int, period: str, c: dict = Depends(company), a: Actor = Depends(full)):
    """Otvorí obdobie DPH a všetky neskoršie (dodatočné alebo opravné priznanie). Rozdiel oproti stavu pri uzavretí ukazuje GET /vat/{obdobie}."""
    return vat.reopen_period(c, period, a.name)


@app.get(P + "/c/{cid}/vat-refund", tags=["DPH"])
def vat_refund(cid: int, year: int | None = None, c: dict = Depends(company)):
    """Kniha vrátenia DPH z iných členských štátov: riadky s kódom REF po štátoch, žiadosti a ich stav."""
    return refund.register(cid, year or c["year"])


@app.post(P + "/c/{cid}/vat-refund/claims", tags=["DPH"])
def vat_refund_claim(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    """Nárok na vrátenie za štát a rok (country, year, date): zaúčtuje 378/648 a zaradí doň všetky voľné riadky."""
    return refund.create_claim(cid, data["country"], int(data.get("year") or c["year"]), data.get("date"), a.name)


@app.post(P + "/c/{cid}/vat-refund/claims/{claim_id}/status", tags=["DPH"])
def vat_refund_status(cid: int, claim_id: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    """status = filed (podaná) | refunded (amount = vrátená suma; rozdiel sa zaúčtuje 548/378 alebo 378/648) | rejected."""
    return refund.set_status(cid, claim_id, data["status"], data.get("date"), data.get("amount"), a.name)


@app.delete(P + "/c/{cid}/vat-refund/claims/{claim_id}", tags=["DPH"])
def vat_refund_delete(cid: int, claim_id: int, c: dict = Depends(company), a: Actor = Depends(full)):
    refund.delete_claim(cid, claim_id, a.name)
    return {"ok": True}


@app.post(P + "/c/{cid}/vat-refund/skip", tags=["DPH"])
def vat_refund_skip(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    """Označí riadky (entry_ids) ako neuplatnené - ostávajú v nákladoch; on=false označenie zruší."""
    refund.skip(cid, data.get("entry_ids") or [], data.get("on", True))
    return refund.register(cid, int(data.get("year") or c["year"]))


@app.get(P + "/c/{cid}/vat/{period}/records", tags=["DPH"])
def vat_records(cid: int, period: str, c: dict = Depends(company)):
    """Záznamy DPH podľa § 70 zákona o DPH: doklady obdobia v členení podľa § 70 ods. 1 a rekapitulácia na riadky priznania."""
    return vat.records(cid, period)


@app.get(P + "/c/{cid}/vat/{period}/records.pdf", tags=["DPH"])
def vat_records_pdf(cid: int, period: str, c: dict = Depends(company)):
    """Záznamy DPH podľa § 70 v PDF - pre klienta spolu s údajmi na úhradu a na uchovanie pre správcu dane."""
    pdf = reports_pdf.vat_records_pdf(c, vat.records(cid, period))
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="DPH_{period}_zaznamy.pdf"'})


@app.get(P + "/c/{cid}/vat/{period}/payment.pdf", tags=["DPH"])
def vat_payment_pdf(cid: int, period: str, c: dict = Depends(company), a: Actor = Depends(actor)):
    """Údaje na úhradu DPH pre klienta v PDF s QR kódom PAY by square. Klient ich dostane až po uzavretí obdobia DPH účtovníkom."""
    if a.role == "client" and not vat.filing(cid, period)["closed"]:
        raise HTTPException(403, "Úhrada DPH bude k dispozícii, keď účtovník obdobie uzavrie")
    ret = vat.dph_return(cid, period)
    if not ret["payment"]:
        raise HTTPException(400, "Za toto obdobie nie je čo uhrádzať")
    n = lambda v: f"{v:,.2f}".replace(",", " ").replace(".", ",") + " EUR"
    pdf = invoicing.tax_payment_pdf(c, f"Úhrada DPH za {vat.period_label(period)}", ret["payment"],
                                    [("Daň celkom (r. 17)", n(ret["rows"]["r17"])), ("Odpočítanie dane celkom", n(ret["deduction"])),
                                     *([("Opravy (r. 25 a 28)", n(ret["rows"]["r25"] + ret["rows"]["r28"]))] if ret["rows"]["r25"] or ret["rows"]["r28"] else []),
                                     ("Vlastná daňová povinnosť (r. 32)", n(ret["result"]))],
                                    "Daň sa platí na účet správcu dane: predčíslie dane z pridanej hodnoty 500240 a osobný účet daňovníka (OÚD).")
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="DPH_{period}_uhrada.pdf"'})


@app.get(P + "/c/{cid}/vat/{period}/{form}.xml", tags=["DPH"])
def vat_xml(cid: int, period: str, form: str, from_iban: str | None = None, kind: str = "R", found: str | None = None,
            settle: float | None = None, c: dict = Depends(company), a: Actor = Depends(actor)):
    """XML pre eDane / portál FS: form = dph | kv | sv | oss; form = payment je prevodný príkaz SEPA na úhradu DPH.
    Dodatočné priznanie k DPH: form = dph, kind = D, found = deň zistenia (RRRR-MM-DD), settle = suma do r. 37, ak sa má líšiť
    od r. 36. Riadky 01 až 35 sú v plnej správnej výške, r. 36 je rozdiel oproti poslednému stavu uloženému pri uzavretí obdobia."""
    tag = form.upper()
    if form == "payment":
        pay = vat.dph_return(cid, period)["payment"]
        if not pay:
            raise HTTPException(400, "Za toto obdobie nie je čo uhrádzať")
        x, _ = exports.sepa(_payer(cid, c, from_iban), [{"name": pay["prijemca"], "iban": pay["iban"], "amount": pay["suma"], "vs": pay["vs"],
                                 "text": f"DPH {period}"}], pay["splatnost"], f"DPH-{period}")
    elif form == "dph" and kind == "D":
        add = vat.additional(cid, period, settle)
        if not add:
            raise HTTPException(400, "Dodatočné priznanie potrebuje uložený stav podaného priznania: obdobie DPH ešte nebolo uzavreté")
        try:
            day = dt.date.fromisoformat(found or "")
        except ValueError:
            raise HTTPException(400, "Zadaj deň zistenia skutočnosti na podanie dodatočného priznania")
        if day > dt.date.today() or day.isoformat() <= vat.period_bounds(period)[1]:
            raise HTTPException(400, "Deň zistenia musí byť po skončení zdaňovacieho obdobia a nie v budúcnosti")
        x, tag = vat.dph_xml(c, vat.dph_return(cid, period), "D", day.isoformat(), add), "DPH_DODATOCNE"
    elif form == "dph":
        x = vat.dph_xml(c, vat.dph_return(cid, period), kind if kind in ("R", "O") else "R")
        mark = {"period": period, "result": vat.dph_return(cid, period)["result"], "state": vat.seen_state(cid, period)}
        with contextlib.suppress(TimeoutError), db.writing(5):          # čo bolo stiahnuté na podanie: pri uzavretí obdobia sa s tým porovná (vat.close_question)
            db.audit(a.name, cid, "vat-xml", "period", None, mark)
    elif form == "kv" and kind == "D":
        ak = vat.kv_additional(cid, period)
        if ak is None:
            raise HTTPException(400, "Uložený stav podaného výkazu nemá jednotlivé riadky (obdobie bolo uzavreté staršou verziou programu alebo vôbec). Dodatočný výkaz zostav vo formulári finančnej správy.")
        if not ak["lines"]:
            raise HTTPException(400, "Kontrolný výkaz sa od podaného nelíši, dodatočný netreba")
        x, tag = vat.kv_xml(c, vat.kv(cid, period), "D", ak["lines"]), "KV_DODATOCNY"
    elif form == "sv" and kind == "D":
        asv = vat.sv_additional(cid, period)
        if asv is None:
            raise HTTPException(400, "Uložený stav podaného výkazu nemá jednotlivé riadky (obdobie bolo uzavreté staršou verziou programu alebo vôbec). Dodatočný výkaz zostav vo formulári finančnej správy.")
        if not asv["records"]:
            raise HTTPException(400, "Súhrnný výkaz sa od podaného nelíši, dodatočný netreba")
        x, tag = vat.sv_xml(c, asv, "D"), "SV_DODATOCNY"
    elif form == "kv":
        x = vat.kv_xml(c, vat.kv(cid, period), kind if kind in ("R", "O") else "R")
    elif form == "sv":
        x = vat.sv_xml(c, vat.sv(cid, period), kind if kind in ("R", "O") else "R")
    elif form == "oss":
        if "Q" not in period:               # OSS je štvrťročné: mesiac sa prevedie na svoj štvrťrok
            period = f"{period[:4]}-Q{(int(period[5:7]) - 1) // 3 + 1}"
        x = vat.oss_xml(c, vat.oss(cid, period))
    else:
        raise HTTPException(404, "Neznámy výkaz")
    name = f"{c['name'].split()[0]}_{tag}_{period.replace('-', '')}.xml"
    return Response(x, media_type="application/xml", headers={"Content-Disposition": _disposition(name)})


# ------------------------------------------------------------------ zmluvy a kalendáre
@app.get(P + "/c/{cid}/schedules", tags=["zmluvy"])
def schedule_list(cid: int, as_of: str | None = None, c: dict = Depends(company)):
    return schedules.commitments(cid, as_of or dt.date.today().isoformat())


@app.post(P + "/c/{cid}/schedules", tags=["zmluvy"])
def schedule_create(cid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(actor)):
    """Nová zmluva. Kalendár sa vygeneruje z parametrov (anuitne) alebo sa pošle hotový v `items`
    (presne podľa kalendára od banky/lízingovky). Úvodné zaúčtovanie vznikne ako návrh."""
    if data.get("partner") and not data.get("partner_id"):
        data["partner_id"] = ledger.get_or_create_partner(cid, {"name": data["partner"]})
    p = data.get("params") or {}
    if p.get("vehicle") and not p.get("vehicle_id"):
        p["vehicle_id"] = vehicles.get(cid, p.pop("vehicle"))["id"]
    sid = schedules.create(cid, data, a.name)
    try:
        doc = schedules.initial_proposal(cid, sid, a.name) if data.get("initial", True) else None
    except Exception:       # doklad si cestou zapisuje číslo z radu; zmluva bez úvodného zaúčtovania nesmie ostať uložená
        db.rollback()
        db.run("DELETE FROM schedule_items WHERE schedule_id=?", (sid,))
        db.run("DELETE FROM schedules WHERE id=?", (sid,))
        db.commit()
        raise
    return {**schedules.get(cid, sid), "initial_doc_id": doc}


@app.delete(P + "/c/{cid}/schedules/{sid}", tags=["zmluvy"])
def schedule_delete(cid: int, sid: int, c: dict = Depends(company), a: Actor = Depends(full)):
    """Zmaže zmluvu bez zaúčtovaných dokladov (omyl, duplicita)."""
    schedules.remove(cid, sid, a.name)
    return {"ok": True}


@app.post(P + "/c/{cid}/schedules/{sid}/end", tags=["zmluvy"])
def schedule_end(cid: int, sid: int, data: dict = Body(...), c: dict = Depends(company), a: Actor = Depends(full)):
    """Ukončí zmluvu k dňu: nezaúčtované splátky po ňom sa odstránia, zmluva vypadne z predpisov a prehľadov."""
    return schedules.end(cid, sid, data.get("date") or dt.date.today().isoformat(), a.name)


@app.post(P + "/c/{cid}/schedules/preview", tags=["zmluvy"])
def schedule_preview(cid: int, data: dict = Body(...), c: dict = Depends(company)):
    return schedules.generate_items(data["kind"], data.get("params") or {})


@app.get(P + "/c/{cid}/schedules/{sid}", tags=["zmluvy"])
def schedule_get(cid: int, sid: int, c: dict = Depends(company)):
    return schedules.get(cid, sid)


@app.post(P + "/c/{cid}/schedules/post-due", tags=["zmluvy"])
def schedule_post_due(cid: int, upto: str | None = None, sid: int | None = None,
                      c: dict = Depends(company), a: Actor = Depends(full)):
    """Zaúčtuje predpisy splátok splatných do dátumu (jedna zmluva alebo všetky)."""
    upto = upto or dt.date.today().isoformat()
    n = len(schedules.post_due(cid, sid, upto, a.name)) if sid else schedules.post_all_due(cid, upto, a.name)
    return {"posted_documents": n, "upto": upto}


@app.post(P + "/c/{cid}/schedules/{sid}/year-end", tags=["zmluvy"])
def schedule_year_end(cid: int, sid: int, year: int | None = None, c: dict = Depends(company), a: Actor = Depends(actor)):
    doc = schedules.year_end_accrual(cid, sid, year or c["year"], a.name)
    return {"doc_id": doc}


# ------------------------------------------------------------------ správa
@app.get(P + "/api-keys", tags=["správa"])
def keys(a: Actor = Depends(full)):
    _admin(a)
    return db.q("SELECT id, name, role, company_id, created_at, substr(key,1,6)||'…' AS key_hint FROM api_keys")


@app.post(P + "/api-keys", tags=["správa"])
def key_create(data: dict = Body(...), a: Actor = Depends(full)):
    """Kľúč stroja (príjem dokladov, integrácia): zakladá len správca, patrí presne jednej firme a má rolu draft alebo full."""
    _admin(a)
    if data.get("role", "draft") not in ("draft", "full") or (auth.enabled() and not db.one("SELECT 1 AS x FROM companies WHERE id=?", (data.get("company_id"),))):
        raise HTTPException(400, "Kľúč potrebuje rolu draft alebo full a firmu, ku ktorej patrí")
    key = "dk_" + secrets.token_urlsafe(24)
    db.insert("api_keys", {"name": data["name"], "key": key, "role": data.get("role", "draft"),
                           "company_id": data.get("company_id")})
    db.commit()
    return {"key": key, "note": "Kľúč sa zobrazí len raz."}


@app.get(P + "/c/{cid}/audit", tags=["správa"])
def audit(cid: int, limit: int = 200, c: dict = Depends(company), a: Actor = Depends(full)):
    return db.q("SELECT * FROM audit WHERE company_id=? ORDER BY id DESC LIMIT ?", (cid, limit))


@app.post(P + "/demo", tags=["správa"])
def demo(a: Actor = Depends(full)):
    _admin(a)
    """Založí fiktívnu demo firmu s dátami, aby bolo hneď čo skúšať."""
    from .demo import build
    return {"id": build()}


# ------------------------------------------------------------------ nočné úlohy (app/jobs.py)
_PROGRAM = Actor("program", "full")


def _job_postar_status(c: dict) -> dict | None:
    """Stav faktúr odoslaných cez iPoštár, ktorý ešte nie je konečný (najviac 60 dní od odoslania): odmietnutie príjemcom alebo neodoslanie
    sa tak ukáže ráno, nie až keď niekto stlačí Zistiť stav. Len firmy s nastaveným kľúčom. Nič neodosiela."""
    l = ipostar.link(c["id"])
    if not l or not l.get("api_key"):
        return None
    since = (dt.datetime.now() - dt.timedelta(days=60)).isoformat(timespec="seconds")
    rows = db.q("""SELECT s.doc_id, s.status, s.mls_status, d.number, d.ext_number FROM ipostar_sent s JOIN documents d ON d.id=s.doc_id
                   WHERE s.company_id=? AND s.sandbox=? AND s.remote_id IS NOT NULL AND coalesce(s.sent_at, '')>=?
                   AND coalesce(s.status, '') NOT IN ('MANUAL', 'REJECTED', 'FAILED')""", (c["id"], _postar_box(l), since))
    out: dict = {"checked": 0, "rejected": [], "failed": []}
    for r in rows:
        if r["status"] == "SENT" and r["mls_status"]:       # odoslaná a príjemca odpovedal: konečný stav
            continue
        st = (ipostar_status(c["id"], r["doc_id"], c, _PROGRAM).get("sent") or {})      # chyba služby (kľúč, kredit) skončí firmu a ostane medzi problémami
        out["checked"] += 1
        if st.get("status") in ("REJECTED", "FAILED"):
            out["rejected" if st["status"] == "REJECTED" else "failed"].append({"doc_id": r["doc_id"], "number": r["ext_number"] or r["number"], "reason": st.get("error")})
    return out


def _job_postar_inbox(c: dict) -> dict | None:
    """Doručené faktúry od poštára: každá nová ide do schránky s návrhom predkontácie, tou istou cestou ako tlačidlo Prevziať z iPoštára.
    Doklad, ktorý sa nepodarilo stiahnuť alebo nemá číslo odberateľa, ostáva u poštára na ďalší beh. Len firmy s nastaveným kľúčom."""
    l = ipostar.link(c["id"])
    if not l or not l.get("api_key"):
        return None
    box = ipostar_inbox(c["id"], c, _PROGRAM)
    out: dict = {"imported": 0, "duplicate": 0, "left": 0, "new_docs": [], "problems": []}
    todo, down = box["new"][:300], 0
    for rid in todo:
        r = ipostar_take(c["id"], rid, c, _PROGRAM)
        down = down + 1 if r.get("unreachable") else 0
        if r["result"] == "imported":
            out["imported"] += 1
            out["new_docs"].append({"doc_id": r["id"], "number": r.get("ext_number") or r["number"], "partner": r.get("partner"), "total": r.get("total")})
        elif r["result"] == "duplicate":
            out["duplicate"] += 1
        elif r["result"] in ("failed", "unknown_buyer"):
            out["left"] += 1
            out["problems"].append(f"doklad {rid}: " + (r.get("error") or "faktúra nemá číslo odberateľa a kľúč používa viac firiem - prevezmi ju ručne"))
        if down >= 3:                                   # služba neodpovedá: zvyšok nabudúce
            out["problems"].append("iPoštár neodpovedá - preberanie prerušené, zvyšok pri ďalšom behu")
            break
    if not out["left"] and down < 3 and len(box["new"]) <= len(todo):
        with db.writing():
            ipostar_pulled(c["id"], {"listed": box["listed"]}, c, _PROGRAM)
    return out


def _job_checks(c: dict) -> dict | None:
    """Kontroly obdobia (checks.period_end) za prvé neuzavreté obdobie DPH, pri neplatiteľovi za minulý mesiac. Do súhrnu idú len chyby
    (úroveň err); čo je v nich nové oproti predošlému behu, pozná ranný súhrn. Firmy bez jediného zápisu sa preskočia."""
    if not db.one("SELECT 1 AS x FROM entries WHERE company_id=? LIMIT 1", (c["id"],)):
        return None
    today = dt.date.today()
    period = vat.next_period(c, today.isoformat()) if c.get("vat_payer") else (today.replace(day=1) - dt.timedelta(days=1)).strftime("%Y-%m")
    found = [{"period": period, "code": x["code"], "text": x["text"]} for x in checks.period_end(c, period)["checks"] if x["level"] == "err"]
    return {"errors": len(found), "found": found}


def _job_digest(_: None) -> dict:
    """Ranný súhrn e-mailom každému aktívnemu človeku kancelárie s adresou (správca, účtovník, účtovník - len návrhy): nové doručené doklady,
    odmietnuté a neodoslané faktúry, DPH s termínom do 7 dní, nové chyby kontrol, čo sa v noci nepodarilo. Posiela sa, len keď je čo hlásiť."""
    if not mailer.configured():
        return {"sent": 0, "note": "pošta z programu nie je nastavená - súhrn sa neposiela"}
    # Čo súhrn hlási: všetky behy úloh od posledného súhrnu, ktorý sa naozaj vyhodnotil (nie len posledný beh dňa - úlohy môžu v jeden deň
    # bežať viackrát, nočne aj ručne), najviac dva dni dozadu. Chyby kontrol obdobia: len tie, ktoré pri predošlom súhrne ešte neboli.
    cut = db.one("SELECT max(id) AS m FROM job_runs WHERE job='digest' AND summary NOT LIKE '%\"note\"%'")["m"] or 0
    since = (dt.date.today() - dt.timedelta(days=2)).isoformat()
    got: dict[str, list] = {}
    for r in db.q("SELECT job, summary FROM job_runs WHERE id>? AND day>=? AND job<>'digest' ORDER BY id", (cut, since)):
        sm = json.loads(r["summary"] or "{}")
        if r["job"] == "period_checks":
            got["found"] = sm.get("found") or []                 # platí posledný beh kontrol
        for key in ("new_docs", "rejected", "failed", "month_docs", "lost", "problems"):
            for x in sm.get(key) or []:
                if x not in got.setdefault(key, []):
                    got[key].append(x)
    by = lambda key: {cid: [x for x in got.get(key, []) if x.get("company_id") == cid] for cid in {x.get("company_id") for x in got.get(key, [])}}
    new_docs, rej, fail, probs, month, lost, now_err = by("new_docs"), by("rejected"), by("failed"), by("problems"), by("month_docs"), by("lost"), by("found")
    prev = db.one("SELECT summary FROM job_runs WHERE job='period_checks' AND id<=? ORDER BY id DESC LIMIT 1", (cut,))
    old = {(x.get("company_id"), x.get("period"), x.get("code")) for x in (json.loads(prev["summary"]).get("found") or [])} if prev else None
    sent, skipped = 0, 0
    # pošta s dokladmi: čo pribudlo od včera (zadržané pri firme, nezaradené podľa toho, kto ich vidí)
    mail_new: dict[int, list] = {}
    for m in db.q("SELECT company_id, sender, subject FROM mail_in WHERE state='held' AND received >= datetime('now', 'localtime', '-1 day') ORDER BY id"):
        mail_new.setdefault(m["company_id"], []).append({"sender": m["sender"], "subject": m["subject"]})
    loose = db.q("SELECT sender, received >= datetime('now', 'localtime', '-1 day') AS fresh FROM mail_in WHERE state='unassigned'")
    for u in db.q("SELECT * FROM users WHERE active=1 AND email IS NOT NULL AND email<>'' ORDER BY id"):
        pub = {k: u.get(k) for k in ("id", "login", "name", "admin", "active", "email")}
        rows = [r for r in overview(Actor(u["name"], "user", None, pub)) if r["role"] in ("admin", "accountant", "junior")]
        if not rows:
            continue                        # klient súhrn kancelárie nedostáva
        for r in rows:
            cid = r["id"]
            r.update(mail_new=mail_new.get(cid),
                     new_docs=new_docs.get(cid), rejected_new=rej.get(cid), failed_new=fail.get(cid), rejected_open=r.get("rejected"), month_docs=month.get(cid), vies_lost=lost.get(cid),
                     problems=[p["text"] for p in probs.get(cid, [])],
                     # prvý beh kontrol nemá s čím porovnať: všetky staré chyby by prišli naraz, preto až od druhého behu len nové
                     checks=[f"{vat.period_label(x['period'])}: {x['text']}" for x in now_err.get(cid, []) if old is not None and (cid, x["period"], x["code"]) not in old])
        mine = [x for x in loose if u["admin"] or x["sender"] == (u["email"] or "").lower()]
        post = {"unassigned": len(mine), "unassigned_new": sum(1 for x in mine if x["fresh"]), "error": mailbox.STATE["error"] if u["admin"] else None}
        m = digest.build(u["name"], rows, mailer.base_url(), post=post)
        if not m:
            skipped += 1
            continue
        mailer.send(u["email"], *m)
        sent += 1
    return {"sent": sent, "nothing_to_report": skipped}


def _job_fs_iban() -> dict:
    """Denný zoznam účtov, ktoré platitelia DPH oznámili Finančnej správe (app/fsiban.py): stiahne sa a postaví nanovo. Bez siete ostáva starý."""
    r = fsiban.update()
    return {"accounts": r.get("accounts", 0), "payers": r.get("payers", 0), "list_date": r.get("list_date"), **({"note": r["note"]} if r.get("note") else {})}


def _job_month_start(c: dict) -> dict | None:
    """Raz za mesiac, pri prvom nočnom behu v ňom: predpisy zo zmlúv (lízing, úver, nájom, časové rozlíšenie) splatné do konca minulého mesiaca
    a odpisy mesiacov, ktoré sa dovtedy skončili, pripraví ako NÁVRHY - neschvaľuje nič, schváli ich účtovník (jednotlivo alebo tlačidlom
    Uzávierka mesiaca). Nejde pred 1. január roka, do ktorého minulý mesiac patrí, pred prvý rok vedený v programe, do uzavretého roka
    ani do zamknutého obdobia. Zmazaný návrh sa pri ďalšom mesačnom behu pripraví znova."""
    cid = c["id"]
    upto = dt.date.today().replace(day=1) - dt.timedelta(days=1)
    start = f"{upto.year}-01-01"
    if ledger.year_status(cid, upto.year)["closed"]:
        return None
    first = ledger.books_from(cid, sure=True)
    lock = c.get("locked_until")
    start = max(x for x in (start, first, lock and (dt.date.fromisoformat(lock) + dt.timedelta(days=1)).isoformat()) if x)
    if start > upto.isoformat():
        return None
    out: dict = {"schedule_docs": 0, "depreciation_docs": 0, "month_docs": [], "problems": []}
    label = lambda i: (db.one("SELECT number, text FROM documents WHERE id=?", (i,)) or {})
    for sch in db.q("SELECT id, name FROM schedules WHERE company_id=? AND status='active' ORDER BY id", (cid,)):
        try:
            with db.writing():
                ids = schedules.post_due(cid, sch["id"], upto.isoformat(), _PROGRAM.name, "draft", start)
        except Exception as e:      # noqa: BLE001 - jedna zmluva nesmie zastaviť ostatné
            out["problems"].append(f"zmluva {sch['name']}: {getattr(e, 'detail', None) or e}")
            continue
        out["schedule_docs"] += len(ids)
        out["month_docs"] += [{"doc_id": i, **label(i)} for i in ids]
    try:
        with db.writing():
            ids = assets.post_due(cid, upto.isoformat(), _PROGRAM.name, not_before=start, status="draft")
        out["depreciation_docs"] += len(ids)
        out["month_docs"] += [{"doc_id": i, **label(i)} for i in ids]
    except Exception as e:          # noqa: BLE001
        out["problems"].append(f"odpisy: {getattr(e, 'detail', None) or e}")
    return out if out["month_docs"] or out["problems"] else None


VIES_NIGHT, VIES_AGE, VIES_PAUSE = 500, 30, 0.2      # najviac toľko rôznych IČ DPH za noc; overenie staršie ako toľko dní sa opakuje; pauza medzi otázkami (s)
_vies_run: dict = {"day": None, "used": 0, "down": 0, "seen": {}}


def _job_vies(c: dict) -> dict | None:
    """Opakované overenie IČ DPH partnerov vo VIES: partneri s IČ DPH, ktorí majú v posledných šiestich mesiacoch zápis v denníku a ich overenie
    chýba alebo je staršie ako VIES_AGE dní. Za noc najviac VIES_NIGHT rôznych čísel za celý program (od najdlhšie neoverených), to isté číslo
    sa pri viacerých firmách pýta raz. Do ranného súhrnu ide len partner, ktorého číslo VIES prestal potvrdzovať."""
    import time
    if os.environ.get("DENNIK_REGISTERS", "").strip().lower() == "off":      # počítač bez prístupu k registrom (skúšky): úloha nerobí nič
        return None
    today = dt.date.today()
    if _vies_run["day"] != today.isoformat():
        _vies_run.update(day=today.isoformat(), used=0, down=0, seen={}, told=False)
    since, old = (today - dt.timedelta(days=183)).isoformat(), (today - dt.timedelta(days=VIES_AGE)).isoformat()
    rows = db.q("""SELECT p.id, p.name, p.ic_dph, p.vies_valid, p.vies_checked FROM partners p
                   WHERE p.company_id=? AND coalesce(p.ic_dph,'')<>'' AND (p.vies_checked IS NULL OR substr(p.vies_checked,1,10)<?)
                     AND EXISTS (SELECT 1 FROM entries e WHERE e.company_id=p.company_id AND e.partner_id=p.id AND e.date>=?)
                   ORDER BY coalesce(p.vies_checked,''), p.id""", (c["id"], old, since))
    if not rows:
        return None
    out: dict = {"checked": 0, "unknown": 0, "postponed": 0, "lost": [], "problems": []}
    for p in rows:
        vat_no = re.sub(r"[^A-Za-z0-9]", "", p["ic_dph"]).upper()
        r = _vies_run["seen"].get(vat_no)
        if r is None:
            if _vies_run["used"] >= VIES_NIGHT or _vies_run["down"] >= 5:
                out["postponed"] += 1
                continue
            r = registers.vies(p["ic_dph"])
            _vies_run["used"] += 1
            _vies_run["down"] = _vies_run["down"] + 1 if r["valid"] is None and "nedostupn" in (r.get("error") or "") else 0
            if r["valid"] is not None:
                _vies_run["seen"][vat_no] = r
            time.sleep(VIES_PAUSE)
        if r["valid"] is None:
            out["unknown"] += 1
            continue
        with db.writing():          # ako pri ručnom overení: výsledok patrí len k číslu, ktoré sa overovalo
            if (db.one("SELECT ic_dph FROM partners WHERE id=?", (p["id"],)) or {}).get("ic_dph") == p["ic_dph"]:
                db.update("partners", p["id"], {"vies_valid": int(r["valid"]), "vies_checked": r.get("checked"), "vies_name": r.get("name")})
                if (p["vies_valid"] is None) or bool(p["vies_valid"]) != r["valid"]:
                    db.audit(_PROGRAM.name, c["id"], "vies", "partner", p["id"], r)
        out["checked"] += 1
        if not r["valid"] and p["vies_valid"] != 0:
            out["lost"].append({"partner_id": p["id"], "partner": p["name"], "ic_dph": p["ic_dph"]})
    if _vies_run["down"] >= 5 and not _vies_run.get("told"):
        _vies_run["told"] = True
        out["problems"].append("VIES neodpovedá - overovanie prerušené, pokračuje ďalšiu noc")
    return out


jobs.register("postar_status", "Stav faktúr odoslaných cez iPoštár", _job_postar_status)
jobs.register("postar_inbox", "Prevzatie doručených faktúr z iPoštára", _job_postar_inbox)
jobs.register("period_checks", "Kontroly obdobia vo všetkých firmách", _job_checks)
jobs.register("month_start", "Mesačné návrhy: predpisy zo zmlúv a odpisy", _job_month_start, monthly=True)
jobs.register("vies", "Overenie IČ DPH partnerov vo VIES", _job_vies)
jobs.register("fs_iban", "Zoznam účtov platiteľov DPH z Finančnej správy", lambda _: _job_fs_iban(), whole=True)
jobs.register("digest", "Ranný súhrn e-mailom účtovníkom", _job_digest, slot="digest", whole=True)


@app.get(P + "/jobs", tags=["správa"])
def jobs_get(a: Actor = Depends(office)):
    """Nočné úlohy: kedy bežia, čo práve beží a posledný beh každej (súčty a problémy)."""
    return jobs.overview()


@app.post(P + "/jobs/run", tags=["správa"])
def jobs_run(data: dict = Body(default={}), a: Actor = Depends(office)):
    """Spustí úlohy hneď (nočné alebo data.jobs) na pozadí; výsledok je potom v GET /jobs. Kým beh trvá, ďalší sa nespustí."""
    _admin(a)
    if jobs.STATE["running"]:
        raise HTTPException(409, "Nočné úlohy práve bežia - počkaj na výsledok")
    # bez vymenovania len nočné úlohy: ranný súhrn je e-mail všetkým účtovníkom, ten sa ručne posiela len výslovne (jobs: ["digest"])
    names = [n for n in (data.get("jobs") or [k for k, j in jobs.REG.items() if j["slot"] == "night"]) if n in jobs.REG]
    def start():                # úloha na pozadí sa zakladá v slučke udalostí; obsluha sama beží vo vlákne (žiadna obsluha nie je async)
        task = asyncio.create_task(_jobs_run(names, a.name))
        _tasks.add(task); task.add_done_callback(_tasks.discard)
    if not names:
        return {"started": []}
    jobs.STATE.update(running=names[0], started=dt.datetime.now().isoformat(timespec="seconds"))      # hneď, nie až keď sa vlákno rozbehne: GET /jobs tesne po tomto už hlási beh
    from anyio import from_thread
    from_thread.run_sync(start)
    return {"started": names}


_tasks: set = set()         # bežiace úlohy na pozadí (aby ich zberač pamäte nezrušil pred koncom)


@app.get(P + "/version", tags=["systém"])
def version():
    """Označenie spusteného zostavenia (odtlačok súborov programu pri štarte) a čas štartu."""
    return {"build": BUILD, "started": STARTED}


@app.get("/", include_in_schema=False)
def index():
    """Stránka dostane označenie zostavenia a skripty s ním v adrese, aby prehliadač nepoužil staré súbory z vyrovnávacej pamäte."""
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    csp = _csp_mode() != "off"                   # vložený skript dostane číslo platné len pre túto odpoveď a hlavička ho povolí
    nonce = secrets.token_urlsafe(18) if csp else ""
    tag = f'<script nonce="{nonce}">' if csp else "<script>"
    html = html.replace('/static/style.css"', f'/static/style.css?v={BUILD}"').replace(
        '<script src="/static/app.js"></script>', f'{tag}window.BUILD = "{BUILD}";</script>\n<script src="/static/app.js?v={BUILD}"></script>')
    html = html.replace('/static/i18n_en.js"', f'/static/i18n_en.js?v={BUILD}"').replace('/static/i18n_en_srv.js"', f'/static/i18n_en_srv.js?v={BUILD}"')
    resp = Response(html, media_type="text/html", headers={"Cache-Control": "no-store"})
    return _csp_set(resp, _CSP_PAGE.format(nonce=f" 'nonce-{nonce}'")) if csp else resp


if not _SWAGGER:
    @app.get("/docs", include_in_schema=False)
    def docs_page():
        """Dokumentácia API ako jedna stránka zo schémy OpenAPI, bez skriptov a bez cudzích adries. Strojová podoba je na /openapi.json."""
        import html as _html
        e, groups = _html.escape, {}
        for path, ops in app.openapi()["paths"].items():
            for method, op in ops.items():
                groups.setdefault((op.get("tags") or ["ostatné"])[0], []).append((path, method.upper(), op))
        out = []
        for tag in sorted(groups):
            out.append(f"<h2>{e(tag)}</h2>")
            for path, method, op in groups[tag]:
                args = ", ".join(e(x["name"]) + ("" if x.get("required") else "?") for x in op.get("parameters") or [] if x["in"] == "query")
                out.append(f"<details><summary><b>{method}</b> <code>{e(path)}</code></summary><p>{e(op.get('description') or op.get('summary') or '')}</p>"
                           + (f"<p>query: <code>{args}</code></p>" if args else "") + "</details>")
        text = ('<!doctype html><html lang="sk"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>API</title></head>'
                '<body style="font:14px/1.5 system-ui,sans-serif;max-width:1000px;margin:24px auto;padding:0 16px"><h1>REST API</h1>'
                '<p>Kľúč sa posiela v hlavičke <code>X-API-Key</code> (Nastavenia - Integrácie). Strojová podoba: <a href="/openapi.json">/openapi.json</a>.</p>'
                + "\n".join(out) + "</body></html>")
        return Response(text, media_type="text/html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
