"""Zálohy údajov: databáza a prílohy dokladov v jednom ZIP súbore, obnova zo zálohy a export jednej firmy.

Údaje programu (dennik.sqlite a priečinok doklady) sú zámerne mimo synchronizovaných priečinkov, lebo SQLite sa so
synchronizáciou neznáša. Preto ich program zálohuje sám: raz denne a pred každou obnovou. Záloha je snímka databázy
urobená cez zálohovacie rozhranie SQLite (bezpečná aj počas práce) a kópia príloh. Priečinok záloh sa nastavuje
v Nastaveniach; kým je v priečinku údajov, záloha nechráni pred stratou disku alebo profilu.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import os
import re
import sqlite3
import tempfile
import zipfile
from pathlib import Path

from . import db

CONFIG = db.DATA_DIR / "zalohy.json"
NAME = re.compile(r"dennik-(\d{4}-\d{2}-\d{2})-(\d{6})-(auto|rucna|pred-obnovou)\.zip")
KINDS = {"auto": "automatická", "rucna": "ručná", "pred-obnovou": "pred obnovou"}
AUTO_HOURS, KEEP = 20, 30


def config() -> dict:
    c = {}
    if CONFIG.exists():
        try:
            c = json.loads(CONFIG.read_text(encoding="utf8"))
        except (ValueError, OSError):
            c = {}
    folder = c.get("dir") or os.environ.get("DENNIK_BACKUP_DIR") or str(db.DATA_DIR / "zalohy")
    return {"dir": folder, "keep": int(c.get("keep") or KEEP), "auto": os.environ.get("DENNIK_BACKUP", "") != "off",
            "inside_data": _inside(Path(folder), db.DATA_DIR)}


def _inside(p: Path, parent: Path) -> bool:
    try:
        p.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def save_config(data: dict) -> dict:
    folder = str(data.get("dir") or "").strip().strip('"')
    keep = int(data.get("keep") or KEEP)
    if not 3 <= keep <= 365:
        raise ValueError("Počet uchovávaných automatických záloh musí byť 3 až 365")
    if folder:
        p = Path(folder).expanduser()
        if not p.is_absolute():
            raise ValueError("Priečinok záloh zadaj celou cestou (napr. C:\\Users\\meno\\OneDrive\\DennikZalohy)")
        if _inside(p, db.FILES_DIR):
            raise ValueError("Priečinok záloh nemôže byť v priečinku príloh - záloha by zálohovala samu seba")
        try:
            p.mkdir(parents=True, exist_ok=True)
            probe = p / ".dennik-zapis"
            probe.write_text("ok")
            probe.unlink()
        except OSError as e:
            raise ValueError(f"Do priečinka záloh sa nedá zapisovať: {e}")
        folder = str(p)
    db.DATA_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps({"dir": folder, "keep": keep}, ensure_ascii=False), encoding="utf8")
    return config()


def _tmp() -> Path:
    fd, path = tempfile.mkstemp(suffix=".sqlite")
    os.close(fd)                    # vo Windows by otvorený súbor nešiel zmazať
    return Path(path)


def _snapshot(dest: Path) -> None:
    """Snímka databázy z vlastného spojenia len na čítanie: obsahuje iba potvrdené zápisy a nebrzdí prácu."""
    src = sqlite3.connect(db.DB_PATH.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    try:
        out = sqlite3.connect(dest)
        try:
            src.backup(out)
            if out.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Snímka databázy neprešla kontrolou celistvosti - záloha sa neurobila")
        finally:
            out.close()
    finally:
        src.close()


def make(kind: str = "rucna", actor: str = "program") -> dict:
    """Urobí zálohu a vráti jej opis. Súbor sa najprv zapíše pod dočasným menom a po kontrole premenuje."""
    cfg = config()
    folder = Path(cfg["dir"])
    folder.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now()
    name = lambda: f"dennik-{now:%Y-%m-%d}-{now:%H%M%S}-{kind}.zip"
    while list(folder.glob(name()[:24] + "*")):          # dve zálohy v tej istej sekunde: názov nesie čas, posunie sa o sekundu
        now += dt.timedelta(seconds=1)
    name = name()
    tmp_db = _tmp()
    tmp_zip = folder / (name + ".tmp")
    try:
        _snapshot(tmp_db)
        con = sqlite3.connect(tmp_db)
        try:
            firms = [{"id": r[0], "name": r[1]} for r in con.execute("SELECT id, name FROM companies ORDER BY id")]
            counts = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("documents", "entries")}
        finally:
            con.close()
        files = 0
        with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(tmp_db, "dennik.sqlite")
            if db.FILES_DIR.exists():
                for f in sorted(db.FILES_DIR.rglob("*")):
                    if f.is_file():
                        z.write(f, "doklady/" + f.relative_to(db.FILES_DIR).as_posix())
                        files += 1
            z.writestr("info.json", json.dumps({"created": now.isoformat(timespec="seconds"), "kind": kind, "actor": actor, "companies": firms,
                                                **counts, "files": files}, ensure_ascii=False, indent=1))
        with zipfile.ZipFile(tmp_zip) as z:
            if z.testzip() is not None:
                raise ValueError("Súbor zálohy je poškodený - záloha sa neurobila")
        os.replace(tmp_zip, folder / name)
    finally:
        tmp_db.unlink(missing_ok=True)
        if tmp_zip.exists():
            tmp_zip.unlink()
    if kind == "auto":
        prune(cfg["keep"])
    return next(b for b in listing() if b["name"] == name)


def listing() -> list[dict]:
    folder = Path(config()["dir"])
    out = []
    for f in sorted(folder.glob("dennik-*.zip"), reverse=True) if folder.exists() else []:
        m = NAME.fullmatch(f.name)
        if not m:
            continue
        info = {}
        try:
            with zipfile.ZipFile(f) as z:
                info = json.loads(z.read("info.json"))
        except (zipfile.BadZipFile, KeyError, ValueError, OSError):
            info = {"damaged": True}
        t = m.group(2)
        out.append({"name": f.name, "created": f"{m.group(1)}T{t[:2]}:{t[2:4]}:{t[4:]}", "kind": m.group(3), "kind_text": KINDS[m.group(3)],
                    "size": f.stat().st_size, "companies": len(info.get("companies") or []), "documents": info.get("documents"),
                    "entries": info.get("entries"), "files": info.get("files"), "damaged": bool(info.get("damaged"))})
    return out


def prune(keep: int) -> None:
    """Automatických záloh ostáva posledných `keep`; ručné a zálohy pred obnovou program sám nemaže."""
    folder = Path(config()["dir"])
    for b in [b for b in listing() if b["kind"] == "auto"][keep:]:
        (folder / b["name"]).unlink(missing_ok=True)


def state() -> dict:
    cfg, items = config(), listing()
    last = next((b for b in items if not b["damaged"]), None)
    age = (dt.datetime.now() - dt.datetime.fromisoformat(last["created"])).total_seconds() / 3600 if last else None
    return {**cfg, "items": items, "last": last, "age_hours": round(age, 1) if age is not None else None,
            "data_dir": str(db.DATA_DIR), "kinds": KINDS}


def auto() -> dict | None:
    """Automatická záloha: ak je program v prevádzke (aspoň jedna firma), posledná záloha je staršia ako AUTO_HOURS
    a údaje sa odvtedy zmenili. Volá sa pri štarte a potom každú hodinu."""
    if not config()["auto"] or not db.DB_PATH.exists():
        return None
    with db.reading():
        if not db.one("SELECT 1 AS x FROM companies LIMIT 1"):
            return None
    last = next((b for b in listing() if not b["damaged"]), None)
    if last:
        made = dt.datetime.fromisoformat(last["created"])
        changed = max((p.stat().st_mtime for p in (db.DB_PATH, Path(str(db.DB_PATH) + "-wal")) if p.exists()), default=0)
        if (dt.datetime.now() - made).total_seconds() < AUTO_HOURS * 3600 or changed <= made.timestamp():
            return None
    return make("auto")


def _path(name: str) -> Path:
    if not NAME.fullmatch(name or ""):
        raise ValueError("Neplatný názov zálohy")
    p = Path(config()["dir"]) / name
    if not p.exists():
        raise ValueError("Záloha neexistuje")
    return p


def read(name: str) -> bytes:
    return _path(name).read_bytes()


def restore(name: str, actor: str = "user") -> dict:
    """Obnoví databázu a prílohy zo zálohy. Predtým urobí zálohu súčasného stavu (pred obnovou), takže obnova sa dá vrátiť.
    Databáza sa prepíše cez zálohovacie rozhranie SQLite do otvoreného spojenia - netreba zatvárať program ani mazať súbory."""
    src_zip = _path(name)
    tmp_db = _tmp()
    try:
        with zipfile.ZipFile(src_zip) as z:
            if z.testzip() is not None or "dennik.sqlite" not in z.namelist():
                raise ValueError("Záloha je poškodená alebo neobsahuje databázu - obnova sa nevykonala")
            tmp_db.write_bytes(z.read("dennik.sqlite"))
            src = sqlite3.connect(tmp_db)
            try:
                tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if src.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or not {"companies", "documents", "entries"} <= tables:
                    raise ValueError("Databáza v zálohe neprešla kontrolou - obnova sa nevykonala")
                safety = make("pred-obnovou", actor)
                with db._lock:
                    live = db.conn()
                    live.rollback()
                    src.backup(live)
            finally:
                src.close()
            files = 0
            for n in z.namelist():
                rel = Path(n)
                if n.startswith("doklady/") and not n.endswith("/") and ".." not in rel.parts:
                    target = db.FILES_DIR.joinpath(*rel.parts[1:])
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(z.read(n))
                    files += 1
    finally:
        tmp_db.unlink(missing_ok=True)
    db.init()                               # záloha zo staršej verzie programu: doplnia sa chýbajúce stĺpce a spúšťače
    relocate_files()
    db.run("DELETE FROM sessions")          # relácie zo zálohy by oživili aj odhlásené zariadenia; každý sa prihlási znova a dostane stránku s obnovenými údajmi
    db.run("DELETE FROM auth_tokens")
    db.restore_mark(dt.datetime.now().isoformat(timespec="milliseconds"))
    db.audit(actor, None, "restore", "backup", None, {"name": name, "safety": safety["name"]})
    db.commit()
    return {"restored": name, "safety": safety["name"], "files": files,
            "companies": db.one("SELECT COUNT(*) AS n FROM companies")["n"], "documents": db.one("SELECT COUNT(*) AS n FROM documents")["n"]}


def relocate_files() -> int:
    """Cesty príloh v dokladoch sú úplné; po obnove na inom počítači alebo v inom profile sa prepíšu na tunajší priečinok príloh."""
    n = 0
    for d in db.q("SELECT id, file_path FROM documents WHERE file_path IS NOT NULL AND file_path<>''"):
        parts = [x for x in re.split(r"[\\/]", d["file_path"]) if x]
        new = str(db.FILES_DIR.joinpath(*parts[-2:]))
        if new != d["file_path"]:
            db.run("UPDATE documents SET file_path=? WHERE id=?", (new, d["id"]))
            n += 1
    return n


# ---------------------------------------------------------------- export jednej firmy
CHILDREN = {"asset_items": ("asset_id", "assets"), "schedule_items": ("schedule_id", "schedules")}
SECRET = {"api_keys": None, "user_company": None, "saved_requests": None, "user_year": None, "activity": None, "odoo_links": ("api_key",), "ipostar_links": ("api_key",), "billing_links": ("api_key",)}       # API kľúče sa neexportujú vôbec, z prepojenia na Odoo sa vynechá kľúč


def delete_company(company: dict, by: str) -> dict:
    """Zmaže celú firmu: jej záznamy vo všetkých tabuľkách vrátane histórie zmien, prístupy používateľov k nej, kľúče API
    a priečinok príloh. Ostáva len riadok v deleted_companies: názov, IČO, kancelária, kto a kedy a súčty čítania modelom po rokoch (vyúčtovanie).
    Volajúci overil oprávnenie a export; súbory príloh sa mažú až po potvrdení transakcie (files_of vráti priečinok)."""
    from . import engine
    cid = company["id"]
    usage = engine.usage_of(cid)
    counts: dict[str, int] = {}
    # zámky obdobia strážia spúšťače nad riadkami denníka podľa údajov firmy: pred mazaním sa zložia
    db.run("UPDATE companies SET locked_until=NULL, vat_locked_until=NULL WHERE id=?", (cid,))
    tables = [r["name"] for r in db.q("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    for t, (fk, parent) in CHILDREN.items():
        if t in tables:
            counts[t] = db.one(f"SELECT count(*) AS n FROM {t} WHERE {fk} IN (SELECT id FROM {parent} WHERE company_id=?)", (cid,))["n"]
            db.run(f"DELETE FROM {t} WHERE {fk} IN (SELECT id FROM {parent} WHERE company_id=?)", (cid,))
    for t in sorted(tables, key=lambda x: x != "entries"):          # riadky denníka pred dokladmi (spúšťač počítadla zmien dokladu)
        if t in ("companies", "deleted_companies") or t in CHILDREN:
            continue
        if "company_id" in {r["name"] for r in db.q(f"PRAGMA table_info({t})")}:
            counts[t] = db.one(f"SELECT count(*) AS n FROM {t} WHERE company_id=?", (cid,))["n"]
            db.run(f"DELETE FROM {t} WHERE company_id=?", (cid,))
    db.run("DELETE FROM companies WHERE id=?", (cid,))
    db.insert("deleted_companies", {"name": company["name"], "ico": company.get("ico"), "office": company.get("office"), "created_at": company.get("created_at"),
                                    "by": by, "usage": json.dumps(usage, ensure_ascii=False)})
    return {k: v for k, v in counts.items() if v}


def files_of(cid: int) -> Path:
    return db.FILES_DIR / str(int(cid))


def export_company(company: dict) -> bytes:
    """ZIP jednej firmy na odovzdanie alebo archív: firma.json (všetky jej záznamy po tabuľkách), dennik.csv (zaúčtované riadky
    v tvare, ktorý načíta Import denníka), prílohy dokladov a info.json."""
    cid = company["id"]
    tables: dict[str, list[dict]] = {}
    for t in [r["name"] for r in db.q("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]:
        if t == "companies" or SECRET.get(t, ()) is None:
            continue
        cols = {r["name"] for r in db.q(f"PRAGMA table_info({t})")}
        if "company_id" in cols:
            rows = db.q(f"SELECT * FROM {t} WHERE company_id=?", (cid,))
        elif t in CHILDREN:
            fk, parent = CHILDREN[t]
            rows = db.q(f"SELECT * FROM {t} WHERE {fk} IN (SELECT id FROM {parent} WHERE company_id=?)", (cid,))
        else:
            continue                          # spoločné číselníky (kódy DPH, parametre, kurzy) nie sú údaje firmy
        for col in SECRET.get(t) or ():
            for r in rows:
                r.pop(col, None)
        tables[t] = rows
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";", lineterminator="\n")
    w.writerow(["poradie", "datum", "doklad", "popis", "suma", "md", "dal", "pripocitatelna", "odpocitatelna", "paragraf", "druh", "cislo",
                "partner", "ico", "vs", "splatnost", "kod_dph", "zd", "mena", "suma_mena"])
    sk = lambda d: ".".join(reversed(d.split("-"))) if d else ""
    num = lambda x: f"{x:.2f}".replace(".", ",") if x else ""
    rows = db.q("""SELECT e.*, d.number, d.kind, d.ext_number, d.date_due, p.name AS partner, p.ico FROM entries e
                   LEFT JOIN documents d ON d.id=e.doc_id LEFT JOIN partners p ON p.id=e.partner_id
                   WHERE e.company_id=? AND e.status='posted' ORDER BY e.date, e.id""", (cid,))
    for i, e in enumerate(rows, 1):
        w.writerow([i, sk(e["date"]), e["number"] or "", e["text"] or "", num(e["amount"]), e["md"], e["d"], num(e["pp"]), num(e["op"]), e["dppo_note"] or "",
                    e["kind"] if e["kind"] in ("ID", "PS", "FP", "FV", "BV", "PD", "MZ") else "ID" if e["kind"] else "", e["ext_number"] or "",
                    e["partner"] or "", e["ico"] or "", e["ref"] or "", sk(e["date_due"]), e["vat_code"] or "", e["vat_part"] or "",
                    e["currency"] or "", num(e["fc_amount"]) if e["currency"] else ""])
    out, files = io.BytesIO(), 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("firma.json", json.dumps({"company": company, "tables": tables}, ensure_ascii=False, indent=1, default=str))
        z.writestr("dennik.csv", "\ufeff" + buf.getvalue())
        folder = db.FILES_DIR / str(cid)
        if folder.exists():
            for f in sorted(folder.rglob("*")):
                if f.is_file():
                    z.write(f, "doklady/" + f.relative_to(folder).as_posix())
                    files += 1
        z.writestr("info.json", json.dumps({"created": dt.datetime.now().isoformat(timespec="seconds"), "company": company["name"], "ico": company.get("ico"),
                                            "entries": len(rows), "documents": len(tables.get("documents", [])), "files": files,
                                            "tables": {t: len(r) for t, r in tables.items()}}, ensure_ascii=False, indent=1))
    return out.getvalue()
