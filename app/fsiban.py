"""Zoznam bankových účtov, ktoré platitelia DPH oznámili Finančnej správe (§ 6 zákona 222/2004 Z. z.; platba na iný účet je jeden
z dôvodov ručenia za daň podľa § 69 ods. 13 písm. c)). Zdroj: denný export Finančného riaditeľstva
https://report.financnasprava.sk/ds_dph_iban.zip (XML ZoznamPlatitDPHIBAN: IC_DPH, IBAN, hlavička DatumAktualizacieZoznamu).

Program si zo zoznamu drží len dvojice IČ DPH - účet a deň, ku ktorému zoznam platí, v samostatnom súbore vedľa databázy
(fs_dph_iban.sqlite). Súbor nie je v zálohách a pri každom stiahnutí sa postaví nanovo; mená a adresy zo zoznamu sa neukladajú.
Zoznam nemá históriu: program preto pri príkaze na úhradu zapíše, voči zoznamu z ktorého dňa účet overil.

Stiahnutie robí nočná úloha (main._job_fs_iban) alebo tlačidlo v Nastavenia - Číselníky. DENNIK_REGISTERS=off stiahnutie vypne
(skúšky); load_zip() naplní zoznam z pripraveného súboru."""
from __future__ import annotations

import datetime as dt
import io
import os
import re
import sqlite3
import threading
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

from . import db

URL = "https://report.financnasprava.sk/ds_dph_iban.zip"
PATH = db.DATA_DIR / "fs_dph_iban.sqlite"
MAX_ZIP = 200 * 2 ** 20
_busy = threading.Lock()

LISTED, NOT_LISTED, NO_ACCOUNTS, NO_LIST = "listed", "not_listed", "no_accounts", "no_list"


def _norm(v) -> str:
    return re.sub(r"[^0-9A-Z]", "", str(v or "").upper())


def _con() -> sqlite3.Connection | None:
    if not PATH.exists():
        return None
    c = sqlite3.connect(f"file:{PATH}?mode=ro", uri=True, timeout=10)
    c.row_factory = sqlite3.Row
    return c


def state() -> dict:
    """Stav zoznamu: či je načítaný, ku ktorému dňu platí (deň zo súboru Finančnej správy), kedy sa stiahol a koľko má účtov a platiteľov."""
    c = _con()
    if c is None:
        return {"loaded": False}
    try:
        m = {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM meta")}
    except sqlite3.Error:
        return {"loaded": False}
    finally:
        c.close()
    return {"loaded": True, "list_date": m.get("list_date"), "downloaded_at": m.get("downloaded_at"), "accounts": int(m.get("accounts") or 0), "payers": int(m.get("payers") or 0)}


def accounts_of(ic_dph: str) -> list[str] | None:
    """Účty platiteľa v zozname; None = zoznam nie je načítaný."""
    c = _con()
    if c is None:
        return None
    try:
        return [r["iban"] for r in c.execute("SELECT iban FROM acc WHERE ic_dph=? ORDER BY iban", (_norm(ic_dph),))]
    except sqlite3.Error:
        return None
    finally:
        c.close()


def payers_for(ibans: list[str]) -> dict[str, set[str]]:
    """Zoznam čítaný opačne: účet -> IČ DPH platiteľov, ktorí ho Finančnej správe oznámili ({} keď zoznam nie je načítaný).
    Slúži pri výpise na určenie platiteľa úhrady, keď účet protistrany nemá v adresári žiadny partner."""
    want = sorted({_norm(i) for i in ibans if _norm(i)})
    c = _con()
    if c is None or not want:
        return {}
    out: dict[str, set[str]] = {}
    try:
        for k in range(0, len(want), 400):
            part = want[k:k + 400]
            for r in c.execute(f"SELECT iban, ic_dph FROM acc WHERE iban IN ({','.join('?' * len(part))})", part):
                out.setdefault(r["iban"], set()).add(r["ic_dph"])
    except sqlite3.Error:
        return {}
    finally:
        c.close()
    return out


def check(ic_dph: str | None, iban: str | None) -> str | None:
    """Účet dodávateľa voči zoznamu. None = netýka sa (partner nemá slovenské IČ DPH alebo účet chýba); listed = účet v zozname je;
    not_listed = platiteľ v zozname je, tento účet nie; no_accounts = platiteľ v zozname žiadny účet nemá; no_list = zoznam nie je načítaný."""
    vat, acct = _norm(ic_dph), _norm(iban)
    if not re.fullmatch(r"SK\d{10}", vat) or not acct:
        return None
    mine = accounts_of(vat)
    if mine is None:
        return NO_LIST
    if not mine:
        return NO_ACCOUNTS
    return LISTED if acct in mine else NOT_LISTED


def check_many(pairs: list[tuple[str | None, str | None]]) -> list[str | None]:
    return [check(v, i) for v, i in pairs]


def sk_date(d: str | None) -> str:
    return ".".join(reversed(d.split("-"))) if d else "?"


def warning(iban: str, st: dict | None = None) -> str:
    """Upozornenie do návrhu dokladu a pred príkazom na úhradu."""
    st = st or state()
    return (f"účet {iban} nie je medzi účtami, ktoré dodávateľ oznámil Finančnej správe (zoznam k {sk_date(st.get('list_date'))}) - "
            f"platba na iný účet je dôvod ručenia za daň (§ 69 ods. 13 písm. c) zákona o DPH)")


def load_zip(data: bytes) -> dict:
    """Postaví zoznam zo súboru ZIP Finančnej správy (alebo zo samotného XML). Nový súbor sa zapíše vedľa a vymení naraz, aby čítanie
    počas stavby videlo starý úplný zoznam."""
    if len(data) > MAX_ZIP:
        raise ValueError("Súbor zoznamu je neobvykle veľký - nenačítal sa")
    if data[:2] == b"PK":
        z = zipfile.ZipFile(io.BytesIO(data))
        name = next((n for n in z.namelist() if n.lower().endswith(".xml")), None)
        if not name:
            raise ValueError("V archíve zoznamu nie je súbor XML")
        src = z.open(name)
    else:
        src = io.BytesIO(data)
    tmp = PATH.with_suffix(".new")
    if tmp.exists():
        tmp.unlink()
    PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(tmp)
    try:
        c.execute("CREATE TABLE acc (ic_dph TEXT NOT NULL, iban TEXT NOT NULL)")
        c.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        day, rows, n, cur = None, [], 0, {}
        for ev, el in ET.iterparse(src, events=("end",)):
            tag = el.tag.rsplit("}", 1)[-1]
            if tag == "DatumAktualizacieZoznamu" and el.text and re.fullmatch(r"\d{8}", el.text.strip()):
                t = el.text.strip()
                day = f"{t[4:]}-{t[2:4]}-{t[:2]}"
            elif tag in ("IC_DPH", "IBAN"):
                cur[tag] = _norm(el.text)
            elif tag == "ITEM":
                if cur.get("IC_DPH") and cur.get("IBAN"):
                    rows.append((cur["IC_DPH"], cur["IBAN"]))
                    n += 1
                cur = {}
                el.clear()
                if len(rows) >= 20000:
                    c.executemany("INSERT INTO acc VALUES (?,?)", rows)
                    rows = []
        if rows:
            c.executemany("INSERT INTO acc VALUES (?,?)", rows)
        if not n or not day:
            raise ValueError("Súbor nevyzerá ako zoznam účtov platiteľov DPH (chýbajú položky alebo dátum aktualizácie)")
        c.execute("CREATE INDEX acc_vat ON acc (ic_dph)")
        c.execute("CREATE INDEX acc_iban ON acc (iban)")            # opačné čítanie pri výpisoch (payers_for)
        payers = c.execute("SELECT count(DISTINCT ic_dph) FROM acc").fetchone()[0]
        now = dt.datetime.now().isoformat(timespec="seconds")
        c.executemany("INSERT INTO meta VALUES (?,?)", [("list_date", day), ("downloaded_at", now), ("accounts", str(n)), ("payers", str(payers))])
        c.commit()
    except ET.ParseError:
        c.close(); tmp.unlink(missing_ok=True)
        raise ValueError("Súbor zoznamu nie je platné XML")
    except Exception:
        c.close(); tmp.unlink(missing_ok=True)
        raise
    c.close()
    os.replace(tmp, PATH)
    return state()


def update() -> dict:
    """Stiahne aktuálny zoznam z Finančnej správy a postaví ho nanovo. Volá sa mimo zámku zápisov (nič v databáze programu nemení)."""
    if os.environ.get("DENNIK_REGISTERS", "").strip().lower() == "off":
        return {**state(), "note": "sťahovanie z verejných registrov je vypnuté (DENNIK_REGISTERS=off)"}
    if not _busy.acquire(blocking=False):
        return {**state(), "busy": True}
    try:
        req = urllib.request.Request(URL, headers={"User-Agent": "opendennik"})
        with urllib.request.urlopen(req, timeout=120) as f:
            data = f.read(MAX_ZIP + 1)
        return load_zip(data)
    finally:
        _busy.release()
