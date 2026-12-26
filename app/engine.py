"""Prístup k jazykovému modelu: jedno rozhranie, vymeniteľný stroj. Nič účtovné tu nie je.

Stroje (nastavuje správca v Nastavenia - Integrácie, uložené v ai.json v priečinku údajov):
  - off        bez modelu: doklady číta len program (text z PDF, pravidlá, história partnera), nič neopúšťa počítač,
  - anthropic  hostovaný model cez Anthropic Messages API (PDF ide ako dokument, fotka ako obrázok),
  - openai     rozhranie "chat completions" - aj lokálny model (Ollama, LM Studio, vLLM) alebo iný poskytovateľ;
               PDF sa preň mení na text a obrázky strán,
  - replay     prehráva zaznamenané odpovede z priečinka (skúšky bez kľúča a opakované vyhodnotenie bez platenia).

Kľúč sa do programu nezadáva a nikde sa neukladá: číta sa z premennej prostredia DENNIK_AI_KEY (pri Anthropic aj
ANTHROPIC_API_KEY). Každé odoslanie sa zapíše do tabuľky ai_log: komu, ktorý doklad, čo išlo von (názvy a veľkosti súborov,
počet znakov textu), koľko tokenov a ako dopadlo. Obsah dokladov sa do logu neukladá.
"""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from . import db

CONFIG = db.DATA_DIR / "ai.json"
ENGINES = {"off": "bez modelu - číta len program, nič neopúšťa počítač",
           "anthropic": "Anthropic (Claude) cez API",
           "openai": "rozhranie OpenAI - aj lokálny model (Ollama, LM Studio)",
           "replay": "prehrávanie zaznamenaných odpovedí (skúšky)"}
DEFAULT_URL = {"anthropic": "https://api.anthropic.com/v1", "openai": "http://localhost:11434/v1"}
ANTHROPIC_VERSION = "2026-10-21"       # https://platform.claude.com/docs/en/api/versioning (overené 19. 12. 2026); telo požiadavky neposiela temperature
TIMEOUT = 120


class EngineError(ValueError):
    """Model neodpovedal alebo odpovedal nepoužiteľne. Príjem dokladov to nesmie zastaviť."""


def config() -> dict:
    c = {"engine": "off", "model": "", "url": "", "record": "", "replay": "", "price_in": None, "price_out": None, "auto": True, "bill_from": None}
    if CONFIG.exists():
        try:
            c.update({k: v for k, v in json.loads(CONFIG.read_text(encoding="utf8")).items() if k in c})
        except ValueError:
            pass
    elif os.environ.get("ANTHROPIC_API_KEY") and os.environ.get("DENNIK_AI_MODEL"):      # staršie nastavenie len cez premenné
        c.update(engine="anthropic", model=os.environ["DENNIK_AI_MODEL"])
    for k, env in (("engine", "DENNIK_AI_ENGINE"), ("model", "DENNIK_AI_MODEL"), ("url", "DENNIK_AI_URL"),
                   ("replay", "DENNIK_AI_REPLAY"), ("record", "DENNIK_AI_RECORD")):
        if os.environ.get(env):
            c[k] = os.environ[env]
    if c["engine"] not in ENGINES:
        c["engine"] = "off"
    return c


def save_config(data: dict) -> dict:
    cur = config()
    engine = str(data.get("engine", cur["engine"]) or "off")
    if engine not in ENGINES:
        raise ValueError("Neznámy stroj - možnosti: " + ", ".join(ENGINES))
    new = {"engine": engine, "model": str(data.get("model", cur["model"]) or "").strip(), "url": str(data.get("url", cur["url"]) or "").strip().rstrip("/"),
           "record": str(data.get("record", cur["record"]) or "").strip(), "replay": str(data.get("replay", cur["replay"]) or "").strip(),
           "auto": bool(data.get("auto", cur["auto"]))}
    for k in ("price_in", "price_out"):
        v = data.get(k, cur[k])
        new[k] = float(str(v).replace(",", ".")) if v not in (None, "") else None
    bf = str(data.get("bill_from", cur["bill_from"]) or "").strip() or None      # odkedy sa čítanie účtuje kanceláriám (deň prechodu na kľúč prevádzkovateľa)
    if bf:
        import datetime as _dt
        _dt.date.fromisoformat(bf)
    new["bill_from"] = bf
    if engine in ("anthropic", "openai") and not new["model"]:
        raise ValueError("Zadaj názov modelu")
    if new["url"] and not new["url"].lower().startswith(("http://", "https://")):
        raise ValueError("Adresa rozhrania musí začínať http:// alebo https://")
    if new["url"].lower().startswith("http://") and not _is_local(new["url"]):
        raise ValueError("Mimo vlastnej siete musí byť adresa https:// - inak by kľúč a údaje išli nešifrované")
    CONFIG.write_text(json.dumps(new, ensure_ascii=False, indent=1), encoding="utf8")
    return public()


def key(engine: str) -> str | None:
    return os.environ.get("DENNIK_AI_KEY") or (os.environ.get("ANTHROPIC_API_KEY") if engine == "anthropic" else None)


def public() -> dict:
    """Stav pre obrazovku nastavení. Kľúč sa nevracia, len či je nastavený."""
    c = config()
    why = None
    if c["engine"] == "anthropic" and not key("anthropic"):
        why = "Chýba kľúč: nastav premennú prostredia DENNIK_AI_KEY a spusti program znova"
    elif c["engine"] in ("anthropic", "openai") and not c["model"]:
        why = "Chýba názov modelu"
    elif c["engine"] == "replay" and not (c["replay"] and os.path.isdir(c["replay"])):
        why = "Priečinok so záznamami neexistuje"
    return {**c, "url_effective": c["url"] or DEFAULT_URL.get(c["engine"], ""), "key_present": bool(key(c["engine"])),
            "ready": c["engine"] != "off" and not why, "why": why, "engines": ENGINES,
            "leaves": c["engine"] in ("anthropic", "openai") and not _is_local(c["url"] or DEFAULT_URL.get(c["engine"], ""))}


def _is_local(url: str) -> bool:
    """Adresa tohto počítača alebo domácej (firemnej) siete. Meno, ktoré sa tak len začína (10.example.com), miestne nie je."""
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False


def ready() -> bool:
    return public()["ready"]


def allowed(company: dict) -> bool:
    """Doklady firmy smie čítať model, len keď je stroj pripravený a firma to má zapnuté."""
    return bool(company.get("ai_read")) and ready()


def digest(*chunks) -> str:
    h = hashlib.sha256()
    for c in chunks:
        h.update(c if isinstance(c, bytes) else str(c).encode("utf8"))
    return h.hexdigest()[:20]


def _json(text: str) -> dict:
    try:
        return json.loads(text[text.index("{"):text.rindex("}") + 1])
    except ValueError:
        raise EngineError("Model nevrátil JSON") from None


def _post(url: str, headers: dict, body: dict) -> dict:
    req = urllib.request.Request(url, method="POST", headers={"content-type": "application/json", **headers},
                                 data=json.dumps(body).encode("utf8"))
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode("utf8", "replace")
        raise EngineError(f"Model odpovedal chybou {e.code}: {detail}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise EngineError(f"Model je nedostupný: {getattr(e, 'reason', e)}") from None


def _anthropic(c: dict, system: str, parts: list[dict], max_tokens: int) -> tuple[str, int, int]:
    content = []
    for p in parts:
        if p["type"] == "text":
            content.append({"type": "text", "text": p["text"]})
        elif p["type"] == "pdf":
            content.append({"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                                           "data": base64.b64encode(p["data"]).decode()}})
        else:
            content.append({"type": "image", "source": {"type": "base64", "media_type": p.get("mime") or "image/jpeg",
                                                        "data": base64.b64encode(p["data"]).decode()}})
    r = _post((c["url"] or DEFAULT_URL["anthropic"]) + "/messages",
              {"x-api-key": key("anthropic") or "", "anthropic-version": ANTHROPIC_VERSION},
              {"model": c["model"], "max_tokens": max_tokens, "system": system, "messages": [{"role": "user", "content": content}]})
    if r.get("stop_reason") == "max_tokens":         # do limitu sa počíta aj premýšľanie modelu; useknutý JSON by sa nedal čítať
        raise EngineError("Odpoveď modelu sa nezmestila do limitu výstupu - doklad je príliš dlhý, rozdeľ ho na menšie súbory")
    text = "".join(b.get("text", "") for b in r.get("content", []) if b.get("type") == "text")
    u = r.get("usage") or {}
    return text, int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0)


def _openai(c: dict, system: str, parts: list[dict], max_tokens: int) -> tuple[str, int, int]:
    content = []
    for p in parts:
        if p["type"] == "text":
            content.append({"type": "text", "text": p["text"]})
        elif p["type"] == "pdf":
            raise EngineError("Tento stroj nečíta PDF priamo - doklad treba poslať ako text a obrázky strán")
        else:
            content.append({"type": "image_url", "image_url": {"url": f"data:{p.get('mime') or 'image/jpeg'};base64," + base64.b64encode(p["data"]).decode()}})
    k = key("openai")
    r = _post((c["url"] or DEFAULT_URL["openai"]) + "/chat/completions", {"authorization": f"Bearer {k}"} if k else {},
              {"model": c["model"], "max_tokens": max_tokens, "temperature": 0,
               "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}]})
    try:
        text = r["choices"][0]["message"]["content"] or ""
        cut = r["choices"][0].get("finish_reason") == "length"
    except (KeyError, IndexError, TypeError, AttributeError):
        raise EngineError("Model vrátil odpoveď v neznámom tvare") from None
    if cut:
        raise EngineError("Odpoveď modelu sa nezmestila do limitu výstupu - doklad je príliš dlhý, rozdeľ ho na menšie súbory")
    u = r.get("usage") or {}
    return text, int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)


def ask(purpose: str, system: str, parts: list[dict], *, key_: str, company_id: int | None = None, doc_id: int | None = None,
        actor: str = "ai", max_tokens: int = 16000, note: str | None = None, log: list | None = None) -> dict:
    """Jedna otázka modelu, odpoveď je JSON. purpose: read (čítanie dokladu) alebo propose (predkontácia).
    key_ je odtlačok vstupu (napr. súboru): pod ním sa odpoveď zaznamená a pri stroji replay prehrá.
    parts: [{'type': 'text', 'text'}, {'type': 'pdf', 'data', 'name'}, {'type': 'image', 'data', 'mime', 'name'}].
    Záznam o odoslaní sa pridá do zoznamu log (zapíše ho volajúci cez write_log v svojej transakcii); bez neho sa zapíše hneď."""
    c = config()
    if c["engine"] == "off":
        raise EngineError("Model je vypnutý")
    sent = {"files": [{"name": p.get("name"), "type": p["type"], "bytes": len(p["data"])} for p in parts if p["type"] != "text"],
            "text_chars": sum(len(p["text"]) for p in parts if p["type"] == "text") + len(system)}
    if note:
        sent["note"] = note
    t0, tin, tout, err, out, quiet = time.time(), 0, 0, None, None, False
    name = f"{purpose}_{key_}.json"
    try:
        if c["engine"] == "replay":
            path = os.path.join(c["replay"], name)
            if not os.path.exists(path):
                quiet = True            # prehrávanie bez záznamu nie je odoslanie: do logu nejde
                raise EngineError(f"Záznam odpovede chýba ({name})")
            with open(path, encoding="utf8") as f:
                out = json.load(f)
        else:
            text, tin, tout = (_anthropic if c["engine"] == "anthropic" else _openai)(c, system, parts, max_tokens)
            out = _json(text)
            if c["record"]:
                os.makedirs(c["record"], exist_ok=True)
                with open(os.path.join(c["record"], name), "w", encoding="utf8") as f:
                    json.dump(out, f, ensure_ascii=False, indent=1)
        return out
    except EngineError as e:
        err = str(e)
        raise
    finally:
        rec = {"company_id": company_id, "doc_id": doc_id, "purpose": purpose, "engine": c["engine"], "model": c["model"] or None,
               "sent": json.dumps(sent, ensure_ascii=False), "tokens_in": tin, "tokens_out": tout, "ms": int((time.time() - t0) * 1000),
               "ok": 0 if err else 1, "error": err, "actor": actor, **price(c, tin, tout)}
        if quiet:
            pass
        elif log is None:
            write_log([rec])
        else:
            log.append(rec)


def price(c: dict, tin: int, tout: int) -> dict:
    """Cena platná v okamihu odoslania sa uloží pri zázname (cena za milión tokenov a suma): neskoršia zmena cenníka staré záznamy nemení."""
    if c.get("price_in") is None or c.get("price_out") is None:
        return {"price_in": None, "price_out": None, "cost": None}
    return {"price_in": c["price_in"], "price_out": c["price_out"], "cost": round(((tin or 0) * c["price_in"] + (tout or 0) * c["price_out"]) / 1e6, 6)}


def write_log(recs: list[dict], doc_id: int | None = None) -> None:
    if not recs:
        return
    with db.writing():
        for r in recs:
            db.insert("ai_log", {**r, "doc_id": doc_id} if doc_id else r)


def test(actor: str = "user") -> dict:
    """Skúška spojenia so strojom: krátka textová otázka bez akýchkoľvek údajov firmy. Vracia model, tokeny a čas, alebo chybu stroja."""
    rec: list = []
    try:
        out = ask("test", "Odpovedz iba jedným objektom JSON.", [{"type": "text", "text": 'Odpovedz presne týmto: {"ok": true}'}],
                  key_="spojenie", actor=actor, max_tokens=2000, log=rec)
    finally:
        write_log(rec)                  # aj neúspešná skúška patrí do záznamu odoslaní (volajúci potvrdí transakciu)
    c = config()
    return {"ok": bool(isinstance(out, dict) and out.get("ok")), "model": c["model"] or c["engine"], "tokens_in": rec[0]["tokens_in"],
            "tokens_out": rec[0]["tokens_out"], "ms": rec[0]["ms"]}


def log(company_id: int, limit: int = 100) -> dict:
    rows = db.q("SELECT l.id, l.at, l.doc_id, d.number AS doc, l.purpose, l.engine, l.model, l.sent, l.tokens_in, l.tokens_out, l.ms, l.ok, "
                "l.error, l.actor FROM ai_log l LEFT JOIN documents d ON d.id=l.doc_id WHERE l.company_id=? ORDER BY l.id DESC LIMIT ?",
                (company_id, limit))
    for r in rows:
        r["sent"] = json.loads(r["sent"] or "{}")
    t = db.one("SELECT count(*) AS n, coalesce(sum(tokens_in),0) AS tin, coalesce(sum(tokens_out),0) AS tout FROM ai_log WHERE company_id=? AND ok=1",
               (company_id,))
    # náklady: záznamy s uloženou cenou podľa nej; staršie záznamy bez ceny len odhadom podľa dnešného cenníka (cost_estimated)
    c = config()
    k = db.one("SELECT coalesce(sum(cost),0) AS cost, coalesce(sum(CASE WHEN cost IS NULL THEN tokens_in END),0) AS tin, "
               "coalesce(sum(CASE WHEN cost IS NULL THEN tokens_out END),0) AS tout, sum(cost IS NOT NULL) AS priced FROM ai_log WHERE company_id=? AND ok=1", (company_id,))
    est = round((k["tin"] * c["price_in"] + k["tout"] * c["price_out"]) / 1e6, 4) if c["price_in"] is not None and c["price_out"] is not None else None
    cost = round(k["cost"] + (est or 0), 4) if k["priced"] or est is not None else None
    return {"rows": rows, "total": {"calls": t["n"], "tokens_in": t["tin"], "tokens_out": t["tout"], "cost": cost, "cost_estimated": est or 0}}


def _bill_from() -> str:
    return config().get("bill_from") or "9999-12-31"


def usage_of(company_id: int) -> dict:
    """Súčty čítania modelom jednej firmy po rokoch (pre zápis o zmazanej firme): volania, tokeny, uložená cena a z nej časť na vyúčtovanie."""
    rows = db.q("SELECT substr(at, 1, 4) AS y, count(*) AS calls, coalesce(sum(tokens_in),0) AS tokens_in, coalesce(sum(tokens_out),0) AS tokens_out, "
                "coalesce(sum(cost),0) AS cost, coalesce(sum(CASE WHEN substr(at, 1, 10) >= ? THEN cost END),0) AS billable, sum(cost IS NULL) AS unpriced "
                "FROM ai_log WHERE company_id=? AND ok=1 GROUP BY 1", (_bill_from(), company_id))
    return {r["y"]: {k: (round(v, 6) if isinstance(v, float) else v) for k, v in r.items() if k != "y"} for r in rows}


def usage(year: int) -> dict:
    """Čítanie modelom po firmách za kalendárny rok: volania, tokeny, suma z cien uložených pri odoslaní a z nej časť
    na vyúčtovanie (odoslané odo dňa bill_from - odkedy server používa kľúč prevádzkovateľa). K tomu počet firiem každej kancelárie k 31. 12.
    Zmazané firmy ostávajú v súčtoch cez deleted_companies."""
    y, end = str(int(year)), f"{int(year)}-12-31"
    live = {r["company_id"]: r for r in db.q(
        "SELECT company_id, count(*) AS calls, coalesce(sum(tokens_in),0) AS tokens_in, coalesce(sum(tokens_out),0) AS tokens_out, coalesce(sum(cost),0) AS cost, "
        "coalesce(sum(CASE WHEN substr(at, 1, 10) >= ? THEN cost END),0) AS billable, sum(cost IS NULL) AS unpriced FROM ai_log WHERE ok=1 AND substr(at, 1, 4)=? "
        "AND company_id IS NOT NULL GROUP BY 1", (_bill_from(), y))}
    rows, offices = [], {}
    def office(name):
        return offices.setdefault(name or "", {"office": name or "", "companies": 0, "calls": 0, "cost": 0.0, "billable": 0.0})
    for c in db.q("SELECT id, name, ico, office, created_at FROM companies ORDER BY name"):
        u = live.get(c["id"])
        if (c["created_at"] or "")[:10] <= end:
            office(c["office"])["companies"] += 1
        if u:
            rows.append({"id": c["id"], "name": c["name"], "ico": c["ico"], "office": c["office"] or "", "deleted": None,
                         **{k: u[k] for k in ("calls", "tokens_in", "tokens_out", "unpriced")}, "cost": round(u["cost"], 4), "billable": round(u["billable"], 4)})
    for d in db.q("SELECT * FROM deleted_companies ORDER BY name"):
        u = (json.loads(d["usage"] or "{}") or {}).get(y)
        if (d["created_at"] or "")[:10] <= end < (d["deleted_at"] or "")[:10]:
            office(d["office"])["companies"] += 1
        if u:
            rows.append({"id": None, "name": d["name"], "ico": d["ico"], "office": d["office"] or "", "deleted": (d["deleted_at"] or "")[:10],
                         **{k: u.get(k) or 0 for k in ("calls", "tokens_in", "tokens_out", "unpriced")}, "cost": round(u.get("cost") or 0, 4), "billable": round(u.get("billable") or 0, 4)})
    for r in rows:
        o = office(r["office"]); o["calls"] += r["calls"]; o["cost"] = round(o["cost"] + r["cost"], 4); o["billable"] = round(o["billable"] + r["billable"], 4)
    years = sorted({r["y"] for r in db.q("SELECT DISTINCT substr(at, 1, 4) AS y FROM ai_log WHERE ok=1")} | {y}, reverse=True)
    return {"year": int(year), "years": [int(x) for x in years], "bill_from": config().get("bill_from"), "rows": rows, "offices": sorted(offices.values(), key=lambda o: o["office"]),
            "total": {"calls": sum(r["calls"] for r in rows), "cost": round(sum(r["cost"] for r in rows), 4), "billable": round(sum(r["billable"] for r in rows), 4),
                      "unpriced": sum(r["unpriced"] or 0 for r in rows)}}
