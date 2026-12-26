"""Nočné úlohy: práca, ktorú program urobí sám raz za deň, aby ju ráno nemusel nikto klikať firmu po firme.

Úlohu registruje main (jobs.register) - funkcia dostane firmu a vráti slovník s výsledkom alebo None, keď sa firmy netýka.
Beh (run) ide mimo požiadaviek a mimo zámku zápisov: volania vonkajších služieb zámok nedržia, každá funkcia zapisuje
v krátkych blokoch db.writing(). Chyba jednej firmy nezastaví ostatné ani ďalšie úlohy. O každom behu úlohy ostane jeden
riadok v job_runs (koľko firiem, súčty, zoznam problémov); riadky staršie ako 90 dní sa mažú.

Kedy: DENNIK_JOBS = HH:MM alebo off. Bez nastavenia 02:30 v režime servera a vypnuté pri spustení na vlastnom počítači
(počítač v noci nebeží a nikto nečaká, že program sám volá von). Ranný súhrn má vlastný čas DENNIK_DIGEST (07:00, off).
Nič z toho nikomu nič neodosiela okrem súhrnu účtovníkom kancelárie: faktúry odberateľom posiela vždy človek."""
from __future__ import annotations

import datetime as dt
import json
import time
import os
import re
import threading

from . import auth, db

REG: dict[str, dict] = {}            # meno -> {title, fn, slot, monthly}; poradie registrácie = poradie behu
_busy = threading.Lock()             # naraz beží najviac jeden beh (nočný alebo ručný)
STATE: dict = {"running": None, "started": None}


def register(name: str, title: str, fn, slot: str = "night", monthly: bool = False, whole: bool = False) -> None:
    """slot: night (DENNIK_JOBS) alebo digest (DENNIK_DIGEST). monthly: len prvý beh v mesiaci. whole: funkcia sa volá raz za
    celý program (fn(None)), nie za každú firmu."""
    REG[name] = {"title": title, "fn": fn, "slot": slot, "monthly": monthly, "whole": whole}


def _time(var: str, default: str) -> str | None:
    v = os.environ.get(var, "").strip().lower()
    if v == "off":
        return None
    if re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", v):
        return v.zfill(5)
    return default if auth.server() else None


def times() -> dict:
    return {"night": _time("DENNIK_JOBS", "02:30"), "digest": _time("DENNIK_DIGEST", "07:00")}


def last(job: str) -> dict | None:
    r = db.one("SELECT * FROM job_runs WHERE job=? ORDER BY id DESC LIMIT 1", (job,))
    if r:
        r["summary"] = json.loads(r["summary"] or "{}")
    return r


def due(now: dt.datetime | None = None) -> list[str]:
    """Úlohy, ktorých čas dnes už prišiel a dnes ešte nebežali (mesačné: tento mesiac)."""
    now = now or dt.datetime.now()
    t, out = times(), []
    for name, j in REG.items():
        at = t.get(j["slot"])
        if not at or now.strftime("%H:%M") < at:
            continue
        done = (last(name) or {}).get("day") or ""
        if done[:7 if j["monthly"] else 10] != now.date().isoformat()[:7 if j["monthly"] else 10]:
            out.append(name)
    return out


def run(names: list[str] | None = None, actor: str = "program") -> dict:
    """Spustí úlohy (všetky alebo vymenované) po poradí. Volá sa z vlákna, v čítacom kontexte (db.reading), bez zámku zápisov.
    Vráti {meno: súhrn}; keď už iný beh prebieha, {"busy": True}."""
    if not _busy.acquire(blocking=False):
        return {"busy": True}
    out = {}
    try:
        for name in (names or list(REG)):
            j = REG.get(name)
            if not j:
                continue
            STATE.update(running=name, started=dt.datetime.now().isoformat(timespec="seconds"))
            out[name] = _one(name, j, actor)
    finally:
        STATE.update(running=None, started=None)
        _busy.release()
    return out


def _one(name: str, j: dict, actor: str) -> dict:
    started = dt.datetime.now()
    s: dict = {"companies": 0, "problems": []}
    try:
        targets = [None] if j["whole"] else db.q("SELECT * FROM companies ORDER BY id")
        for c in targets:
            try:
                r = j["fn"](c)
            except Exception as e:              # noqa: BLE001 - jedna firma nesmie zastaviť ostatné
                detail = getattr(e, "detail", None) or str(e) or type(e).__name__
                s["problems"].append({"company_id": c and c["id"], "company": c and c["name"], "text": str(detail)[:400]})
                continue
            if r is None:
                continue
            s["companies"] += 0 if j["whole"] else 1
            for k, v in r.items():
                if k == "problems":
                    s["problems"] += [{"company_id": c and c["id"], "company": c and c["name"], "text": str(x)[:400]} for x in v]
                elif isinstance(v, (int, float)) and not isinstance(v, bool):
                    s[k] = s.get(k, 0) + v
                elif isinstance(v, list):
                    s.setdefault(k, []).extend(({**x, "company_id": c["id"], "company": c["name"]} if isinstance(x, dict) and c else x) for x in v)
                else:
                    s[k] = v
        error = None
    except Exception as e:                      # noqa: BLE001
        error = str(e)[:400] or type(e).__name__
    with db.writing():
        rid = db.insert("job_runs", {"job": name, "day": started.date().isoformat(), "started": started.isoformat(timespec="seconds"),
                                     "finished": dt.datetime.now().isoformat(timespec="seconds"), "ok": 0 if error or s["problems"] else 1,
                                     "summary": json.dumps(s, ensure_ascii=False, default=str), "error": error, "actor": actor})
        STATE.update(last_id=rid, last_job=name, finished=time.monotonic())
        db.run("DELETE FROM job_runs WHERE day<?", ((started.date() - dt.timedelta(days=90)).isoformat(),))
    return {**s, "error": error}


def overview() -> dict:
    """Pre kartu Nočné úlohy: čas behu, čo práve beží a posledný beh každej úlohy."""
    t = times()
    running = STATE["running"]
    # odpoveď číta stav databázy zo začiatku požiadavky: beh, ktorý skončil medzitým, v ňom ešte nemá riadok - taký sa ešte hlási ako bežiaci
    if not running and STATE.get("last_id") and time.monotonic() - STATE.get("finished", 0) < 5 and not db.one("SELECT 1 AS x FROM job_runs WHERE id=?", (STATE["last_id"],)):
        running = STATE.get("last_job")
    return {"times": t, "running": running, "started": STATE["started"],
            "jobs": [{"name": n, "title": j["title"], "slot": j["slot"], "monthly": j["monthly"], "at": t.get(j["slot"]), "last": last(n)} for n, j in REG.items()]}
