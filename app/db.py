"""SQLite vrstva. Jedna databáza, viac firiem (company_id na každej tabuľke).

Zámerne bez ORM - schéma je čitateľná a dá sa preniesť do PostgreSQL
(typy sú konzervatívne, žiadne SQLite špeciality okrem AUTOINCREMENT).
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import os
import sqlite3
import threading
from pathlib import Path

DATA_DIR = Path(os.environ.get("DENNIK_DATA", Path(__file__).resolve().parent.parent / "data"))
DB_PATH = DATA_DIR / "dennik.sqlite"
FILES_DIR = DATA_DIR / "doklady"

SCHEMA = """
CREATE TABLE IF NOT EXISTS companies (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL, ico TEXT, dic TEXT, ic_dph TEXT,
  street TEXT, street_no TEXT, zip TEXT, city TEXT, country TEXT DEFAULT 'SK',
  du TEXT, legal_form TEXT DEFAULT 's. r. o.',
  vat_payer INTEGER DEFAULT 1, vat_period TEXT DEFAULT 'M',
  year INTEGER NOT NULL, iban TEXT, tax_iban TEXT, signer TEXT,
  peppol_id TEXT, chart TEXT DEFAULT 'podnikatelia', note TEXT
);
CREATE TABLE IF NOT EXISTS accounts (
  company_id INTEGER NOT NULL, number TEXT NOT NULL, name TEXT NOT NULL,
  PRIMARY KEY (company_id, number)
);
CREATE TABLE IF NOT EXISTS partners (
  id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL,
  name TEXT NOT NULL, ico TEXT, dic TEXT, ic_dph TEXT, country TEXT DEFAULT 'SK',
  street TEXT, zip TEXT, city TEXT, iban TEXT, peppol_id TEXT, email TEXT, note TEXT
);
CREATE TABLE IF NOT EXISTS centers (
  id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL,
  code TEXT NOT NULL, name TEXT, kind TEXT DEFAULT 'stredisko'   -- stredisko | zakazka
);
CREATE TABLE IF NOT EXISTS documents (
  id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL,
  kind TEXT NOT NULL,            -- FP FV BV PD ID PS MZ EK
  number TEXT,                   -- interné číslo
  ext_number TEXT,               -- číslo faktúry dodávateľa / výpisu
  vs TEXT, partner_id INTEGER,
  date_issue TEXT, date_tax TEXT, date_due TEXT,
  total REAL DEFAULT 0, currency TEXT DEFAULT 'EUR', text TEXT,
  status TEXT DEFAULT 'inbox',   -- inbox | proposed | posted
  source TEXT DEFAULT 'manual',  -- manual | upload | peppol | bank | api | schedule | import
  file_path TEXT, file_mime TEXT, file_name TEXT,
  ai_note TEXT, ai_conf REAL,
  meta TEXT,                     -- JSON: riadky faktúry, rozpis DPH z Peppol XML...
  created_by TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  posted_by TEXT, posted_at TEXT
);
CREATE TABLE IF NOT EXISTS entries (
  id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL,
  doc_id INTEGER, date TEXT NOT NULL, text TEXT,
  md TEXT NOT NULL, d TEXT NOT NULL, amount REAL NOT NULL,
  partner_id INTEGER, center_id INTEGER, project_id INTEGER,
  vat_code TEXT, vat_part TEXT,          -- Z = základ, D = daň
  vat_country TEXT, vat_rate REAL,       -- len OSS: štát spotreby a jeho sadzba
  vat_period TEXT,                       -- RRRR-MM, do ktorého obdobia DPH riadok patrí (prázdne = podľa dátumu dodania dokladu)
  pp REAL DEFAULT 0, op REAL DEFAULT 0,  -- pripočítateľná / odpočítateľná položka k základu dane
  dppo_note TEXT,                        -- § a riadok DPPO
  ref TEXT,                              -- párovací symbol (VS / číslo faktúry) pre saldokonto
  status TEXT DEFAULT 'posted',          -- posted | draft (návrh, nevstupuje do výkazov)
  created_by TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_entries_company_date ON entries(company_id, date);
CREATE INDEX IF NOT EXISTS ix_entries_doc ON entries(doc_id);
CREATE TABLE IF NOT EXISTS vehicles (
  id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, plate TEXT NOT NULL, name TEXT,
  vat_pct REAL DEFAULT 50, tax_pct REAL DEFAULT 80,      -- rozsah odpočítania DPH a daňovo uznaný podiel nákladov v %
  nd_vat_tax INTEGER DEFAULT 0,                          -- 1 = neodpočítaná DPH je daňovým výdavkom v uznanom podiele, 0 = celá nedaňová
  fuel_account TEXT DEFAULT '501', asset_id INTEGER, note TEXT
);
CREATE TABLE IF NOT EXISTS assets (
  id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL,
  inv_no TEXT, name TEXT NOT NULL, kind TEXT DEFAULT 'H',            -- H hmotný, N nehmotný
  account TEXT, dep_account TEXT, cost_account TEXT DEFAULT '551', center_id INTEGER,
  date_in TEXT NOT NULL, cost REAL NOT NULL,                         -- zaradenie do užívania, účtovná obstarávacia cena
  acc_months INTEGER NOT NULL, acc_start TEXT DEFAULT 'same',        -- doba účtovného odpisovania; začiatok v mesiaci zaradenia (same) alebo nasledujúcom (next)
  tax_cost REAL, tax_group INTEGER, tax_method TEXT DEFAULT 'R',     -- daňová vstupná cena, odpisová skupina 0-6, R rovnomerne / Z zrýchlene / U podľa účtovníctva
  tax_share REAL DEFAULT 100, tax_pause TEXT, tax_manual TEXT,       -- daňovo uznaný podiel odpisu v %, roky prerušenia, ručné ročné odpisy
  takeover_date TEXT, acc_dep_before REAL, tax_dep_before REAL, tax_years_before INTEGER,   -- majetok prevzatý z iného softvéru
  disposal_date TEXT, disposal_kind TEXT, disposal_doc INTEGER, disposal_prorata INTEGER DEFAULT 0,
  note TEXT, created_by TEXT
);
CREATE TABLE IF NOT EXISTS asset_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT, asset_id INTEGER NOT NULL, period TEXT NOT NULL, date TEXT NOT NULL,
  amount REAL NOT NULL, doc_id INTEGER
);
CREATE TABLE IF NOT EXISTS tax_losses (
  company_id INTEGER NOT NULL, year INTEGER NOT NULL, amount REAL NOT NULL, note TEXT, PRIMARY KEY (company_id, year)
);
CREATE TABLE IF NOT EXISTS fx_rates (      -- referenčné kurzy ECB: jednotiek cudzej meny za 1 EUR; source = ECB alebo ručne
  date TEXT NOT NULL, currency TEXT NOT NULL, rate REAL NOT NULL, source TEXT, PRIMARY KEY (date, currency)
);
CREATE TABLE IF NOT EXISTS related_tx (    -- tabuľka I priznania: transakcie závislých osôb, zapisujú sa ručne
  id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, year INTEGER NOT NULL,
  kind TEXT NOT NULL, amount REAL NOT NULL, name TEXT NOT NULL, country TEXT
);
CREATE TABLE IF NOT EXISTS min_tax (       -- kladný rozdiel medzi minimálnou daňou a daňou (§ 46b ods. 5 ZDP), tabuľka K priznania
  company_id INTEGER NOT NULL, year INTEGER NOT NULL, amount REAL NOT NULL, used_prior REAL DEFAULT 0, note TEXT, PRIMARY KEY (company_id, year)
);
CREATE TABLE IF NOT EXISTS min_tax_use (
  company_id INTEGER NOT NULL, min_year INTEGER NOT NULL, use_year INTEGER NOT NULL, amount REAL NOT NULL,
  PRIMARY KEY (company_id, min_year, use_year)
);
CREATE TABLE IF NOT EXISTS tax_loss_use (
  company_id INTEGER NOT NULL, loss_year INTEGER NOT NULL, use_year INTEGER NOT NULL, amount REAL NOT NULL,
  PRIMARY KEY (company_id, loss_year, use_year)
);
CREATE TABLE IF NOT EXISTS refund_claims (
  id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL, code TEXT NOT NULL, country TEXT NOT NULL, year INTEGER NOT NULL,
  status TEXT DEFAULT 'prepared',          -- prepared | filed | refunded | rejected
  claimed REAL DEFAULT 0, refunded REAL, date_created TEXT, date_filed TEXT, date_closed TEXT, doc_id INTEGER, note TEXT
);
CREATE TABLE IF NOT EXISTS vat_codes (
  code TEXT PRIMARY KEY, name TEXT NOT NULL, rate REAL DEFAULT 0,
  side TEXT NOT NULL,          -- out | in | rc (samozdanenie) | oss | refund (zahraničná DPH na vrátenie) | none
  base_row TEXT, tax_row TEXT, -- riadky DP DPH pre základ a daň na výstupe
  ded_row TEXT, ded_sub_row TEXT,  -- riadky odpočtu (celkom / z toho)
  kv TEXT,                     -- oddiel KV: A1 A2 B1 B2 B3 D1 D2
  sv TEXT,                     -- kód plnenia v SV: 0 tovar, 1 call-off/triangulácia, 2 služba
  verified INTEGER DEFAULT 0, note TEXT
);
CREATE TABLE IF NOT EXISTS schedules (
  id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL,
  kind TEXT NOT NULL,          -- loan | fin_lease | op_lease | accrual
  name TEXT NOT NULL, partner_id INTEGER, contract_no TEXT, vs TEXT,
  start_date TEXT, params TEXT, status TEXT DEFAULT 'active', center_id INTEGER
);
CREATE TABLE IF NOT EXISTS schedule_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT, schedule_id INTEGER NOT NULL,
  seq INTEGER, due_date TEXT NOT NULL,
  principal REAL DEFAULT 0, interest REAL DEFAULT 0, fee REAL DEFAULT 0,
  vat REAL DEFAULT 0, total REAL DEFAULT 0, balance_after REAL DEFAULT 0,
  doc_id INTEGER, paid_entry_id INTEGER
);
CREATE TABLE IF NOT EXISTS params (
  key TEXT NOT NULL, valid_from TEXT NOT NULL, value TEXT NOT NULL,
  source TEXT, note TEXT, PRIMARY KEY (key, valid_from)
);
CREATE TABLE IF NOT EXISTS odoo_links (   -- prepojenie firmy na Odoo (prístupový bod Peppol); kľúč sa cez API nikdy nevracia
  company_id INTEGER PRIMARY KEY, url TEXT NOT NULL, db TEXT NOT NULL, api_key TEXT,
  odoo_company_id INTEGER, odoo_company TEXT, peppol_state TEXT, last_pull TEXT
);
CREATE TABLE IF NOT EXISTS odoo_seen (    -- správy Peppol už prevzaté z Odoo; ostáva aj po zmazaní dokladu, aby sa zmazaný doklad nevracal
  company_id INTEGER NOT NULL, uuid TEXT NOT NULL, doc_id INTEGER, ts TEXT DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (company_id, uuid)
);
CREATE TABLE IF NOT EXISTS ipostar_links (   -- prepojenie firmy na digitálneho poštára iPoštár; kľúč sa cez API nikdy nevracia
  company_id INTEGER PRIMARY KEY, api_key TEXT, account TEXT, sandbox INTEGER DEFAULT 0, last_pull TEXT, checked_at TEXT,
  done_until TEXT              -- do tohto dňa je o všetkých doručených dokladoch rozhodnuté; zoznam sa pýta od neho (14 dní dozadu)
);
CREATE TABLE IF NOT EXISTS ipostar_seen (    -- doručené doklady, o ktorých už program rozhodol (prevzatý, duplicitný, pre inú firmu, nečitateľný)
  company_id INTEGER NOT NULL, remote_id TEXT NOT NULL, doc_id INTEGER, result TEXT, ts TEXT DEFAULT CURRENT_TIMESTAMP,
  sandbox INTEGER NOT NULL DEFAULT 0,      -- 1 = skúšobný účet; skúšobný a ostrý účet majú záznamy oddelené
  PRIMARY KEY (company_id, remote_id, sandbox)
);
CREATE TABLE IF NOT EXISTS ipostar_sent (    -- vystavené faktúry odoslané cez iPoštár a ich posledný známy stav
  company_id INTEGER NOT NULL, doc_id INTEGER NOT NULL, remote_id TEXT, status TEXT, error TEXT, mls_status TEXT, sandbox INTEGER NOT NULL DEFAULT 0,
  sent_at TEXT, checked_at TEXT, sent_by TEXT,
  note TEXT,                   -- dôvod ručného označenia (status MANUAL: označil ju účtovník, poštár to nepotvrdil); pri REJECTED, že zmenu odmietnutej faktúry už niekto potvrdil
  xml_hash TEXT,               -- odtlačok odoslaného XML: odmietnutá faktúra sa pošle znova, len keď sa zmenila
  PRIMARY KEY (company_id, doc_id, sandbox)
);
CREATE TABLE IF NOT EXISTS billing_links (   -- fakturačný program klienta (SuperFaktúra, KROS Fakturácia, Doklado); kľúč sa cez API nikdy nevracia
  company_id INTEGER NOT NULL, provider TEXT NOT NULL, login TEXT, api_key TEXT NOT NULL, remote_company TEXT, account TEXT,
  received INTEGER NOT NULL DEFAULT 0,      -- 1 = preberať aj prijaté doklady (náklady)
  last_pull TEXT, PRIMARY KEY (company_id, provider)
);
CREATE TABLE IF NOT EXISTS billing_seen (    -- doklady z fakturačných programov, o ktorých sa už rozhodlo; version = čas zmeny u klienta pri prevzatí
  company_id INTEGER NOT NULL, provider TEXT NOT NULL, remote_id TEXT NOT NULL, doc_id INTEGER, result TEXT, version TEXT, ts TEXT DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (company_id, provider, remote_id)
);
CREATE TABLE IF NOT EXISTS api_keys (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, key TEXT UNIQUE NOT NULL,
  role TEXT DEFAULT 'full',    -- full | draft (smie len vkladať doklady a návrhy)
  company_id INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS bank_accounts (      -- bankové účty firmy: IBAN -> analytický účet 221.x, na ktorý sa účtujú výpisy
  id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, iban TEXT NOT NULL,
  account TEXT NOT NULL DEFAULT '221', name TEXT, currency TEXT DEFAULT 'EUR', UNIQUE (company_id, iban)
);
CREATE TABLE IF NOT EXISTS cash_desks (         -- pokladnice firmy: účet 211 alebo 211.x a jeho mena (valutová pokladnica má menu inú ako EUR)
  id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, account TEXT NOT NULL,
  currency TEXT DEFAULT 'EUR', name TEXT, UNIQUE (company_id, account)
);
CREATE TABLE IF NOT EXISTS partner_ibans (      -- ďalšie bankové účty partnera; hlavný ostáva v partners.iban
  id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, partner_id INTEGER NOT NULL,
  iban TEXT NOT NULL, note TEXT, UNIQUE (partner_id, iban)
);
CREATE TABLE IF NOT EXISTS prior_balances (     -- konečné stavy roka vedeného v inom programe: stĺpec minulého obdobia vo výkazoch (app/opening.py)
  company_id INTEGER NOT NULL, year INTEGER NOT NULL, account TEXT NOT NULL, amount REAL NOT NULL, PRIMARY KEY (company_id, year, account)
);
CREATE TABLE IF NOT EXISTS import_log (         -- naimportované súbory denníka (odtlačok obsahu), aby sa ten istý súbor nenačítal dvakrát
  id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, sha TEXT NOT NULL, file_name TEXT,
  rows INTEGER, documents INTEGER, actor TEXT, ts TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS users (              -- prihlásenie; admin = správca kancelárie so všetkými firmami
  id INTEGER PRIMARY KEY AUTOINCREMENT, login TEXT NOT NULL UNIQUE, name TEXT NOT NULL, pwd TEXT NOT NULL,
  admin INTEGER DEFAULT 0, active INTEGER DEFAULT 1, created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS user_company (       -- rola patrí dvojici používateľ - firma: accountant, junior, owner, staff, readonly
  user_id INTEGER NOT NULL, company_id INTEGER NOT NULL, role TEXT NOT NULL, until TEXT, PRIMARY KEY (user_id, company_id)
);
CREATE TABLE IF NOT EXISTS sessions (           -- prihlásené zariadenia; uložený je len odtlačok tokenu
  token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP, expires TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS devices (            -- zariadenia (prehliadače), z ktorých sa používateľ už raz overil kódom z e-mailu; uložený je len odtlačok
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, hash TEXT NOT NULL UNIQUE, agent TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP, last_used TEXT
);
CREATE TABLE IF NOT EXISTS auth_tokens (        -- jednorazové veci prihlásenia: pending = čaká sa na kód z e-mailu, reset = odkaz na nové heslo
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, user_id INTEGER NOT NULL, hash TEXT NOT NULL UNIQUE, code TEXT,
  expires TEXT NOT NULL, tries INTEGER DEFAULT 0, created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS vat_filings (        -- uzavreté obdobia DPH: stav priznania, KV a SV v okamihu uzavretia (čo bolo podané)
  id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, period TEXT NOT NULL, closed_at TEXT DEFAULT CURRENT_TIMESTAMP,
  actor TEXT, result REAL, rows TEXT, summary TEXT, reopened_at TEXT, reopened_by TEXT
);
CREATE TABLE IF NOT EXISTS ai_log (id INTEGER PRIMARY KEY, at TEXT DEFAULT CURRENT_TIMESTAMP, company_id INTEGER, doc_id INTEGER,
  purpose TEXT, engine TEXT, model TEXT, sent TEXT, tokens_in INTEGER DEFAULT 0, tokens_out INTEGER DEFAULT 0, ms INTEGER, ok INTEGER, error TEXT, actor TEXT);
CREATE TABLE IF NOT EXISTS notes (              -- poznámky k účtovnej závierke: ručne doplnené údaje firmy za rok (JSON)
  company_id INTEGER NOT NULL, year INTEGER NOT NULL, data TEXT, updated_by TEXT, updated_at TEXT, PRIMARY KEY (company_id, year)
);
CREATE TABLE IF NOT EXISTS vat_status (         -- pracovný stav obdobia DPH pred uzavretím: priznanie odoslané klientovi na odsúhlasenie
  company_id INTEGER NOT NULL, period TEXT NOT NULL, state TEXT NOT NULL, by TEXT, at TEXT, PRIMARY KEY (company_id, period)
);
CREATE TABLE IF NOT EXISTS doc_links (          -- doklad pri karte majetku alebo pri zmluve (obstarávacia faktúra, zmluva v PDF)
  id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, obj TEXT NOT NULL, obj_id INTEGER NOT NULL, doc_id INTEGER NOT NULL,
  created_by TEXT, UNIQUE (obj, obj_id, doc_id)
);
CREATE TABLE IF NOT EXISTS trips (              -- cestovné náhrady: vyúčtovanie pracovnej cesty (app/travel.py)
  id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, number TEXT, person TEXT, account TEXT DEFAULT '333',
  purpose TEXT, place TEXT, start_at TEXT, end_at TEXT, abroad TEXT, meals TEXT, car TEXT, items TEXT, advance REAL DEFAULT 0,
  calc TEXT, status TEXT DEFAULT 'draft', doc_id INTEGER, created_by TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS user_year (          -- pracovný rok používateľa pri firme: prepnutie roka jedného používateľa nemení rok ostatných; bez riadku platí companies.year
  user_id INTEGER NOT NULL, company_id INTEGER NOT NULL, year INTEGER NOT NULL, PRIMARY KEY (user_id, company_id)
);
CREATE TABLE IF NOT EXISTS saved_requests (     -- čo už formulár uložil: opakované odoslanie po stratenej odpovedi dostane prvý výsledok (main._seen)
  company_id INTEGER NOT NULL, key TEXT NOT NULL, sha TEXT NOT NULL, obj_id INTEGER NOT NULL, at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (company_id, key)
);
CREATE TABLE IF NOT EXISTS saved_answers (      -- odpovede na úspešné zápisy z obrazovky (jeden deň): to isté stlačenie poslané znova po stratenej odpovedi dostane prvú odpoveď (main._transaction)
  key TEXT PRIMARY KEY, user_id INTEGER, path TEXT NOT NULL, status INTEGER NOT NULL, body BLOB, at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_saved_answers_at ON saved_answers(at);
CREATE TABLE IF NOT EXISTS job_runs (           -- nočné úlohy (app/jobs.py): jeden riadok za beh úlohy; summary = JSON so súčtami a problémami
  id INTEGER PRIMARY KEY AUTOINCREMENT, job TEXT NOT NULL, day TEXT NOT NULL, started TEXT, finished TEXT, ok INTEGER, summary TEXT, error TEXT, actor TEXT
);
CREATE INDEX IF NOT EXISTS ix_job_runs_job ON job_runs(job, id);
CREATE TABLE IF NOT EXISTS terms_accepted (     -- potvrdenie podmienok používania (app/terms.py): company_id 0 = používateľ za seba, inak majiteľ za firmu
  user_id INTEGER NOT NULL, company_id INTEGER NOT NULL DEFAULT 0, version TEXT NOT NULL,      -- yes 0 pri firme = majiteľ potvrdenie za firmu videl a nezaškrtol
  yes INTEGER DEFAULT 1, at TEXT DEFAULT CURRENT_TIMESTAMP, name TEXT, login TEXT, PRIMARY KEY (user_id, company_id, version)
);
CREATE TABLE IF NOT EXISTS proposal_rules (     -- pravidlá návrhu predkontácie (app/rules.py); company_id NULL = pravidlo kancelárie pre všetky firmy
  id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER, seed TEXT, position INTEGER DEFAULT 0, active INTEGER DEFAULT 1,   -- active -1 = zmazané východiskové pravidlo
  kind TEXT DEFAULT 'FP', name TEXT, pattern TEXT, partner TEXT, partner_name TEXT, amount_from REAL, amount_to REAL,
  account TEXT NOT NULL, vat_code TEXT, pp_pct REAL DEFAULT 0, dppo_note TEXT, text TEXT, center_id INTEGER, note TEXT, basis TEXT,
  by TEXT, at TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS proposal_rules_co ON proposal_rules (company_id, position);
CREATE TABLE IF NOT EXISTS mail_in (            -- správy zo schránky na príjem dokladov (app/mailbox.py); state: taken, empty, held, unassigned, ignored, discarded
  id INTEGER PRIMARY KEY AUTOINCREMENT, message_id TEXT NOT NULL UNIQUE, received TEXT DEFAULT (datetime('now', 'localtime')), sent TEXT,
  sender TEXT, sender_name TEXT, rcpt TEXT, subject TEXT, company_id INTEGER, state TEXT NOT NULL, reason TEXT, files TEXT, bytes INTEGER,
  by TEXT, done_at TEXT
);
CREATE INDEX IF NOT EXISTS mail_in_state ON mail_in (state, company_id);
CREATE TABLE IF NOT EXISTS client_reports (     -- priebežný výsledok pre klienta (app/client.py): uvoľnenie výhľadu a odhadu dane a doplnky účtovníka, na firmu a rok
  company_id INTEGER NOT NULL, year INTEGER NOT NULL, released INTEGER DEFAULT 0, items TEXT, note TEXT,
  updated_at TEXT, updated_by TEXT, PRIMARY KEY (company_id, year)
);
CREATE TABLE IF NOT EXISTS activity (           -- čas práce na firme: minúty za používateľa, firmu a mesiac RRRR-MM (app/activity.py); deň ani hodina sa neukladá; user_id 0 = bývalí používatelia
  month TEXT NOT NULL, user_id INTEGER NOT NULL, company_id INTEGER NOT NULL, minutes INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (month, user_id, company_id)
);
CREATE TABLE IF NOT EXISTS mail_senders (       -- kto smie firme posielať doklady e-mailom okrem jej používateľov: adresa alebo celá doména (@banka.sk)
  company_id INTEGER NOT NULL, address TEXT NOT NULL, note TEXT, by TEXT, at TEXT DEFAULT (datetime('now', 'localtime')), PRIMARY KEY (company_id, address)
);
CREATE TABLE IF NOT EXISTS deleted_companies (  -- zmazané firmy: z údajov ostáva len názov, IČO, kancelária, kto a kedy a súčty čítania modelom po rokoch (vyúčtovanie)
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, ico TEXT, office TEXT, created_at TEXT, deleted_at TEXT DEFAULT CURRENT_TIMESTAMP, by TEXT, usage TEXT
);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT DEFAULT CURRENT_TIMESTAMP,
  actor TEXT, company_id INTEGER, action TEXT, obj TEXT, obj_id INTEGER, detail TEXT
);
CREATE INDEX IF NOT EXISTS ix_audit_action_ts ON audit(action, ts);
"""

# Jedno spojenie pre celý proces, chránené zámkom. Zápisové požiadavky serializuje API vrstva
# (jedna transakcia na požiadavku: commit pri úspechu, rollback pri chybe), takže pri páde
# uprostred dokladu nezostane otvorená transakcia ani polovičný zápis.
_conn: sqlite3.Connection | None = None
_lock = threading.RLock()


# Čítanie: požiadavka, ktorá len číta, má vlastné spojenie otvorené iba na čítanie a celá vidí jeden potvrdený stav databázy.
# Na spoločnom spojení by videla aj nepotvrdené zápisy rozrobenej požiadavky niekoho iného. Zápis z takej požiadavky SQLite odmietne.
write_lock = asyncio.Lock()          # zápisy idú po jednom; drží ho main._transaction, fronta čítania dokladov a writing()
_reader: contextvars.ContextVar["_Reader | None"] = contextvars.ContextVar("reader", default=None)
_idle: list[sqlite3.Connection] = []
# Obnova zo zálohy vymení celú databázu a to isté id potom môže patriť inému dokladu. Značka obnovy sa pri nej zmení: obrazovka alebo požiadavka
# rozbehnutá predtým už nič nezapíše. Je v súbore, aby platila aj po reštarte programu.
RESTORED = "Program bol medzitým obnovený zo zálohy - nič sa neuložilo. Obnov stránku (F5) a skontroluj údaje"
_mark: str | None = None


def restore_mark(new: str | None = None) -> str:
    global _mark
    path = DATA_DIR / "obnova.txt"
    if new:
        path.write_text(new, encoding="utf-8")
        _mark = new
    if _mark is None:
        _mark = path.read_text(encoding="utf-8").strip()[:40] if path.exists() else "0"
    return _mark


class _Reader:
    def __init__(self, whole: bool):
        self.whole, self.con, self.mark = whole, None, restore_mark()       # whole = jeden stav pre celú požiadavku; inak vidí každý dopyt posledný potvrdený stav

    def get(self) -> sqlite3.Connection:
        if self.con is None:
            try:
                self.con = _idle.pop()
            except IndexError:
                shared()                         # databáza a priečinok existujú
                self.con = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False, isolation_level=None)
                self.con.row_factory = sqlite3.Row
                self.con.execute("PRAGMA query_only=ON")
            if self.whole:
                self.con.execute("BEGIN")
        return self.con


@contextlib.contextmanager
def reading(whole: bool = True):
    """Čítanie mimo zámku zápisov: q a one vo vnútri idú cez vlastné spojenie len na čítanie (jeden potvrdený stav)."""
    r = _Reader(whole)
    token = _reader.set(r)
    try:
        yield
        if r.con is not None:                    # po výnimke sa spojenie zahodí: vlákno prerušenej požiadavky ho ešte môže používať
            if r.con.in_transaction:
                r.con.rollback()
            if len(_idle) < 8:
                _idle.append(r.con)
            else:
                r.con.close()
    finally:
        _reader.reset(token)


@contextlib.contextmanager
def writing(wait: float | None = None):
    """Krátky zápis z požiadavky, ktorá beží mimo zámku zápisov (len číta alebo čaká na vonkajšiu službu): počká na zámok, zapíše, potvrdí a uvoľní ho.
    Vo vnútri sa číta aj píše cez spoločné spojenie. V požiadavke, ktorá zámok už má, je to súčasť jej transakcie a potvrdí ju ona.
    wait = najviac koľko sekúnd čakať na zámok (potom TimeoutError)."""
    if _reader.get() is None:
        yield
        return
    from anyio import from_thread
    if wait:
        from_thread.run(lambda: asyncio.wait_for(write_lock.acquire(), wait))
    else:
        from_thread.run(write_lock.acquire)
    mark, token = _reader.get().mark, _reader.set(None)
    try:
        if mark != restore_mark():
            raise ValueError(RESTORED)
        yield
        commit()
    except BaseException:
        rollback()
        raise
    finally:
        _reader.reset(token)
        from_thread.run_sync(write_lock.release)


def fresh() -> None:
    """Čítajúca požiadavka po vlastnom krátkom zápise (writing): jej ďalšie čítanie uvidí aj to, čo práve potvrdila. Bez toho číta stav spred zápisu."""
    r = _reader.get()
    if r is not None and r.whole and r.con is not None and r.con.in_transaction:
        r.con.rollback()
        r.con.execute("BEGIN")


def conn() -> sqlite3.Connection:
    r = _reader.get()
    return r.get() if r is not None else shared()


def shared() -> sqlite3.Connection:
    global _conn
    with _lock:
        if _conn is None:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            FILES_DIR.mkdir(parents=True, exist_ok=True)
            _conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
            _conn.row_factory = sqlite3.Row
            _conn.execute("PRAGMA journal_mode=WAL")
            _conn.execute("PRAGMA foreign_keys=ON")
        return _conn


MIGRATIONS = [  # (tabuľka, stĺpec, definícia) - doplnenie stĺpcov do už existujúcej databázy
    ("partners", "iban_new", "INTEGER DEFAULT 0"),     # 1 = hlavný účet je prevzatý z dokladu a nikto ho neoveril (ledger.iban_state)
    ("partner_ibans", "bic", "TEXT"),                  # BIC ďalšieho účtu partnera (zahraničná banka)
    ("bank_accounts", "statement_password", "TEXT"),   # heslo, ktorým banka chráni PDF výpisy posielané e-mailom; uložené čitateľne, program ním výpis otvára
    ("entries", "currency", "TEXT"), ("entries", "fc_amount", "REAL"), ("entries", "fx_rate", "REAL"),   # suma v cudzej mene a použitý kurz
    ("entries", "fx_of", "INTEGER"),               # kurzový rozdiel doúčtovaný k úhrade s týmto id
    ("documents", "fx_rate", "REAL"),              # kurz dokladu v cudzej mene (documents.currency)
    ("companies", "locked_until", "TEXT"),         # riadky denníka s dátumom do tohto dňa vrátane sa nedajú pridať, meniť ani mazať
    ("companies", "series", "TEXT"),               # číselné rady dokladov: JSON {druh: {"pattern": "FVRRRR-####", "start": 1}}
    # daň z motorových vozidiel: údaje z dokladu vozidla; prázdna kategória = vozidlo do priznania nejde
    ("vehicles", "dmv_cat", "TEXT"), ("vehicles", "dmv_first_reg", "TEXT"), ("vehicles", "dmv_fuel", "TEXT DEFAULT 'std'"),
    ("vehicles", "dmv_ccm", "REAL"), ("vehicles", "dmv_kw", "REAL"), ("vehicles", "dmv_weight", "REAL"), ("vehicles", "dmv_axles", "INTEGER"),
    ("vehicles", "dmv_body", "TEXT"), ("vehicles", "dmv_air", "INTEGER DEFAULT 0"), ("vehicles", "dmv_from", "TEXT"), ("vehicles", "dmv_to", "TEXT"),
    ("vehicles", "dmv_pism", "TEXT DEFAULT 'a'"), ("vehicles", "dmv_exempt", "TEXT"), ("vehicles", "dmv_combined", "INTEGER DEFAULT 0"),
    ("partners", "person", "TEXT"), ("trips", "extras", "TEXT"), ("documents", "file_hash", "TEXT"), ("companies", "dppo_inputs", "TEXT"),
    ("partners", "vies_valid", "INTEGER"), ("partners", "vies_checked", "TEXT"), ("partners", "vies_name", "TEXT"),
    ("partners", "bic", "TEXT"), ("ipostar_links", "done_until", "TEXT"), ("ipostar_sent", "note", "TEXT"), ("ipostar_sent", "xml_hash", "TEXT"),
    ("companies", "bic", "TEXT"), ("companies", "reg_text", "TEXT"), ("companies", "email", "TEXT"),
    ("companies", "due_days", "INTEGER DEFAULT 14"),
    ("companies", "uz_form", "TEXT DEFAULT 'MUJ'"),   # členenie výkazov: MUJ (mikro) alebo POD
    ("accounts", "confirmed", "TEXT"),             # kto potvrdil účet použitý na výpise prvýkrát (schvaľovanie po skupinách)
    ("accounts", "provider", "TEXT"),              # účet poskytovateľa platieb z tabuľky app/providers.py (315.101 až 315.199)
    ("companies", "paypal", "TEXT"),               # PayPal firmy: prázdne = nerozhodnuté, 315 = brána, 221.x = vlastný účet
    ("accounts", "pod_row", "INTEGER"),
    ("accounts", "in_chart", "INTEGER DEFAULT 0"), ("accounts", "note", "TEXT"),   # ručné zaradenie do účtového rozvrhu, poznámka               # vlastný riadok súvahy/VZaS Úč POD pre účet (ak šablóna pripúšťa viac riadkov)
    ("companies", "oud", "TEXT"),                  # základné číslo osobného účtu daňovníka; IBAN podľa druhu dane sa z neho skladá
    ("entries", "vat_base", "REAL"), ("entries", "ref_d", "TEXT"),
    ("entries", "vehicle_id", "INTEGER"),          # vozidlo, ktorého sa náklad týka (vat_part N = neodpočítaná DPH v nákladoch)
    ("entries", "dppo_row", "TEXT"),               # riadok priznania DPPO pre položku PP/OP: A1-A16 (tab. A k r. 130), 110-180, 210-290
    ("tax_losses", "used_prior", "REAL DEFAULT 0"),  # časť straty uplatnená v priznaniach pred začatím evidencie v programe
    ("companies", "nace", "TEXT"), ("companies", "nace_text", "TEXT"), ("companies", "legal_code", "TEXT DEFAULT '112'"),
    ("companies", "founded", "TEXT"),              # deň vzniku: prvé účtovné a zdaňovacie obdobie sa ním začína (§ 3 ods. 5 zákona o účtovníctve)
    ("related_tx", "form", "INTEGER"), ("related_tx", "agg", "INTEGER DEFAULT 0"), ("related_tx", "perm_est", "INTEGER DEFAULT 0"),    # vzor tlačiva, z ktorého je kód druhu; stĺpce 3 a 4
    ("related_tx", "closing", "REAL"),             # úver a pôžička (druh U01 až U05): stav ku koncu obdobia, amount je najvyššia suma
    ("companies", "phone", "TEXT"), ("companies", "uz_size", "TEXT DEFAULT 'mala'"),
    ("bank_accounts", "currency", "TEXT DEFAULT 'EUR'"),      # mena účtu: devízový účet má pohyby v cudzej mene, eurá sa dopočítajú kurzom
    ("companies", "client_books", "INTEGER DEFAULT 0"),   # klient - majiteľ vidí aj denník a hlavnú knihu (inak len faktúry, úhrady, doklady a prehľad)
    ("companies", "vat_locked_until", "TEXT"),     # DPH uzavreté do tohto dňa: zaúčtované riadky s kódom DPH v uzavretých obdobiach sa nedajú pridať, meniť ani mazať
    ("companies", "ai_read", "INTEGER DEFAULT 0"),        # doklady firmy smie čítať jazykový model (inak len program, nič neopúšťa počítač)
    ("proposal_rules", "partner_name", "TEXT"),    # pravidlo podľa slov z názvu partnera: partner bez IČO a IČ DPH
    ("users", "email", "TEXT"),                    # adresa na kód pri prihlásení z nového zariadenia a na odkaz pri zabudnutom hesle
    # vyúčtovanie čítania modelom: cena platná pri odoslaní ostáva pri zázname, neskoršia zmena cenníka ju nemení
    ("ai_log", "price_in", "REAL"), ("ai_log", "price_out", "REAL"), ("ai_log", "cost", "REAL"),
    ("companies", "office", "TEXT"),               # účtovná kancelária, ktorej firma patrí (súčty čítania modelom a počet firiem k 31. 12. po kanceláriách)
    ("companies", "created_at", "TEXT"),           # deň založenia firmy v programe; staršie firmy ho nemajú (rátajú sa ako založené skôr)
    ("users", "add_companies", "INTEGER DEFAULT 0"),      # smie zakladať firmy: pri firme, ktorú založí, je účtovníkom; okrem neho ju vidí len správca
    # počítadlo zmien: zvyšujú ho spúšťače trg_ver_*, obrazovka ho posiela späť a server odmietne zmenu zo staršieho stavu
    *((t, "ver", "INTEGER DEFAULT 0") for t in ("companies", "partners", "documents", "entries", "assets", "vehicles", "trips", "schedules")),
    # výpisy: druh pohybu podľa kódu banky a pravidiel, prečo je riadok navrhnutý tak, kto ho schválil (celý výpis sa zaúčtuje, keď sú schválené všetky)
    ("entries", "bank_kind", "TEXT"), ("entries", "bank_why", "TEXT"), ("entries", "bank_ok", "TEXT"),
    ("entries", "bank_vs", "TEXT"),                # VS banky pri nevyjasnenom riadku, ktorého párovací symbol je číslo dokladu / poradie
    ("entries", "clears_id", "INTEGER"),           # riadok, ktorý tento riadok vyjasňuje (app/unclear.py)
    ("entries", "refund_claim_id", "INTEGER"),     # žiadosť o vrátenie zahraničnej DPH; -1 = neuplatňuje sa (ostáva v nákladoch)
]


def init() -> None:
    with _lock:
        conn().executescript(SCHEMA)
        for table, col, ddl in MIGRATIONS:
            if col not in {r["name"] for r in conn().execute(f"PRAGMA table_info({table})")}:
                conn().execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
        # záznam o prevzatých a odoslaných dokladoch patrí ku skúšobnému alebo ostrému účtu zvlášť, sandbox je v kľúči tabuľky.
        # Staršie riadky ipostar_seen účet nemali: dostanú účet, na ktorý je firma napojená teraz.
        for t, box in (("ipostar_seen", "coalesce((SELECT l.sandbox FROM ipostar_links l WHERE l.company_id=o.company_id), 0)"), ("ipostar_sent", "coalesce(o.sandbox, 0)")):
            info = conn().execute(f"PRAGMA table_info({t})").fetchall()
            if any(r["name"] == "sandbox" and r["pk"] for r in info):
                continue
            cols = ", ".join(r["name"] for r in info if r["name"] != "sandbox")
            ddl = SCHEMA[SCHEMA.index(f"CREATE TABLE IF NOT EXISTS {t} ("):]
            conn().execute("SAVEPOINT ipostar")
            conn().execute(f"ALTER TABLE {t} RENAME TO {t}_old")
            conn().execute(ddl[:ddl.index("\n);") + 2])
            conn().execute(f"INSERT INTO {t} ({cols}, sandbox) SELECT {cols}, {box} FROM {t}_old o")
            conn().execute(f"DROP TABLE {t}_old")
            conn().execute("RELEASE ipostar")
        # staršie údaje: z IBAN-u účtu DPH v Štátnej pokladnici sa OÚD dá vyčítať (posledných 10 číslic)
        conn().execute("""UPDATE companies SET oud = substr(replace(tax_iban, ' ', ''), -10)
                          WHERE (oud IS NULL OR oud = '') AND length(replace(tax_iban, ' ', '')) = 24
                          AND upper(substr(replace(tax_iban, ' ', ''), 1, 2)) = 'SK' AND substr(replace(tax_iban, ' ', ''), 5, 4) = '8180'""")
        # nastavenia uložené ako 221.000 sa nezhodli so zápismi na 221 (precenenie, pokladničná kniha).
        # Prepíšu sa na tvar bez analytiky; kde by tým dva riadky dostali ten istý účet, riadok ostane a vypíše sa.
        for table, cols in (("bank_accounts", ("account",)), ("cash_desks", ("account",)), ("assets", ("account", "dep_account", "cost_account")),
                            ("vehicles", ("fuel_account",)), ("trips", ("account",))):
            have = {r["name"] for r in conn().execute(f"PRAGMA table_info({table})")}
            for col in cols:
                if col not in have:
                    continue
                for r in conn().execute(f"SELECT id, company_id, {col} AS a FROM {table} WHERE {col} GLOB '[0-9][0-9][0-9].*'").fetchall():
                    if set(r["a"][4:]) - {"0"}:
                        continue
                    if table in ("bank_accounts", "cash_desks") and conn().execute(f"SELECT 1 FROM {table} WHERE company_id=? AND {col}=?", (r["company_id"], r["a"][:3])).fetchone():
                        print(f"Nastavenie {table} id {r['id']}: účet {r['a']} sa nedal prepísať na {r['a'][:3]}, ten už má iný riadok - oprav v Nastaveniach")
                        continue
                    conn().execute(f"UPDATE {table} SET {col}=? WHERE id=?", (r["a"][:3], r["id"]))
        conn().execute("CREATE INDEX IF NOT EXISTS ix_entries_clears ON entries(clears_id) WHERE clears_id IS NOT NULL")
        conn().execute("""DELETE FROM accounts WHERE number GLOB '[0-9][0-9][0-9].*' AND replace(substr(number, 5), '0', '') = ''
                          AND NOT EXISTS (SELECT 1 FROM entries e WHERE e.company_id = accounts.company_id AND (e.md = accounts.number OR e.d = accounts.number))""")
        # zámok obdobia stráži databáza, takže platí pre každú cestu zápisu (denník, doklady, importy, API)
        guard = "(SELECT locked_until FROM companies WHERE id = {r}.company_id) >= {r}.date"
        for old in ("trg_lock_del", "trg_vatlock_ins", "trg_vatlock_del", "trg_vatlock_upd_old", "trg_vatlock_upd_new", "trg_lock_cur", "trg_lock_year"):
            conn().execute(f"DROP TRIGGER IF EXISTS {old}")         # zmenené pravidlá: spúšťače sa vytvoria nanovo
        # riadok denníka zapísaný v staršej verzii doslova na 311.000 je ten istý účet ako 311 - prepíše sa na tvar bez analytiky,
        # inak má hlavná kniha dva riadky s rovnakým číslom. Sám význam zápisu sa nemení, preto to smie prejsť aj zamknutým obdobím:
        # spúšťač zámku pre zmenu účtu sa na ten krok zloží (o pár riadkov nižšie vzniká znova, spolu so spúšťačmi obdobia DPH).
        zero = "{c} GLOB '[0-9][0-9][0-9].*' AND replace(substr({c}, 5), '0', '') = ''"
        if conn().execute(f"SELECT 1 FROM entries WHERE ({zero.format(c='md')}) OR ({zero.format(c='d')}) LIMIT 1").fetchone():
            conn().execute("DROP TRIGGER IF EXISTS trg_lock_upd_old")
            for col in ("md", "d"):
                n = conn().execute(f"UPDATE entries SET {col} = substr({col}, 1, 3) WHERE {zero.format(c=col)}").rowcount
                if n:
                    print(f"Denník: {n} zápisov malo účet {col.upper()} v tvare NNN.000 - prepísané na NNN (ten istý účet bez analytiky)")
            conn().execute(f"DELETE FROM accounts WHERE {zero.format(c='number')}")
        # návrh (riadok v stave draft) v zamknutom období sa dá zmazať - v knihách nie je; inak by ostal navždy visieť
        conn().execute(f"CREATE TRIGGER IF NOT EXISTS trg_lock_del BEFORE DELETE ON entries FOR EACH ROW WHEN OLD.status = 'posted' AND {guard.format(r='OLD')} "
                       "BEGIN SELECT RAISE(ABORT, 'OBDOBIE_ZAMKNUTE'); END")
        for name, when, ref in (("ins", "BEFORE INSERT ON entries", "NEW"), ("del", "BEFORE DELETE ON entries", "OLD"),
                                ("upd_old", "BEFORE UPDATE OF date, md, d, amount, vat_code, vat_part, vat_period, pp, op, dppo_row, status, company_id, doc_id ON entries", "OLD"),
                                ("upd_new", "BEFORE UPDATE OF date, company_id ON entries", "NEW")):
            conn().execute(f"CREATE TRIGGER IF NOT EXISTS trg_lock_{name} {when} FOR EACH ROW WHEN {guard.format(r=ref)} "
                           "BEGIN SELECT RAISE(ABORT, 'OBDOBIE_ZAMKNUTE'); END")
        # partner a VS riadka sa v zamknutom období smú meniť (dodatočné párovanie), kým rok nie je uzavretý,
        # potom nie; mena, suma v mene a kurz sa v zamknutom období nemenia nikdy
        differs = lambda *cols: " OR ".join(f"OLD.{c} IS NOT NEW.{c}" for c in cols)
        conn().execute(f"CREATE TRIGGER trg_lock_cur BEFORE UPDATE OF currency, fc_amount, fx_rate ON entries FOR EACH ROW WHEN {guard.format(r='OLD')} "
                       f"AND ({differs('currency', 'fc_amount', 'fx_rate')}) BEGIN SELECT RAISE(ABORT, 'MENA_ZAMKNUTA'); END")
        conn().execute("CREATE TRIGGER trg_lock_year BEFORE UPDATE OF partner_id, ref, ref_d ON entries FOR EACH ROW WHEN OLD.status = 'posted' "
                       "AND EXISTS (SELECT 1 FROM documents WHERE company_id = OLD.company_id AND kind = 'UZ' AND substr(date_tax, 1, 4) >= substr(OLD.date, 1, 4)) "
                       f"AND ({differs('partner_id', 'ref', 'ref_d')}) BEGIN SELECT RAISE(ABORT, 'ROK_UZAVRETY'); END")
        # uzavreté obdobie DPH: stráži len zaúčtované riadky s kódom DPH; banka, mzdy a ostatné doklady toho istého mesiaca idú ďalej.
        # Obdobie riadku = vat_period, inak dátum dodania dokladu, inak dátum riadku.
        vguard = ("{r}.vat_code IS NOT NULL AND {r}.status = 'posted' AND (SELECT vat_locked_until FROM companies WHERE id = {r}.company_id) >= "
                  "coalesce({r}.vat_period || '-01', (SELECT coalesce(date_tax, date_issue) FROM documents WHERE id = {r}.doc_id "
                  "AND kind NOT IN ('BV', 'PD', 'ID', 'MZ', 'PS')), {r}.date)")
        for name, when, ref in (("ins", "BEFORE INSERT ON entries", "NEW"), ("del", "BEFORE DELETE ON entries", "OLD"),
                                ("upd_old", "BEFORE UPDATE OF date, md, d, amount, vat_code, vat_part, vat_period, vat_base, vat_country, vat_rate, partner_id, status, company_id, doc_id ON entries", "OLD"),
                                ("upd_new", "BEFORE UPDATE OF date, vat_code, vat_period, status, company_id, doc_id ON entries", "NEW")):
            conn().execute(f"CREATE TRIGGER IF NOT EXISTS trg_vatlock_{name} {when} FOR EACH ROW WHEN {vguard.format(r=ref)} "
                           "BEGIN SELECT RAISE(ABORT, 'DPH_UZAVRETE'); END")
        # počítadlo zmien: zvýši sa len pri skutočnej zmene údaja, ktorý obrazovka ukazuje. Pri firme sa nerátajú zámky, rok, vstupy kalkulácie dane a
        # voľby s vlastným prepínačom, pri partnerovi výsledok overenia VIES. Zmena, pribudnutie alebo zmazanie riadka mení aj doklad.
        skip = {"companies": {"year", "dppo_inputs", "locked_until", "vat_locked_until", "client_books", "ai_read", "series"}, "partners": {"vies_valid", "vies_checked", "vies_name", "person"}, "documents": {"file_path", "file_hash"}}
        for t in ("companies", "partners", "documents", "entries", "assets", "vehicles", "trips", "schedules"):
            cols = [r["name"] for r in conn().execute(f"PRAGMA table_info({t})") if r["name"] not in {"id", "ver"} | skip.get(t, set())]
            conn().execute(f"DROP TRIGGER IF EXISTS trg_ver_{t}")
            conn().execute(f"CREATE TRIGGER trg_ver_{t} AFTER UPDATE ON {t} FOR EACH ROW WHEN {' OR '.join(f'OLD.{c} IS NOT NEW.{c}' for c in cols)} "
                           f"BEGIN UPDATE {t} SET ver = coalesce(ver, 0) + 1 WHERE id = NEW.id;"
                           + (" UPDATE documents SET ver = coalesce(ver, 0) + 1 WHERE id IN (OLD.doc_id, NEW.doc_id);" if t == "entries" else "") + " END")
        for name, when, ref in (("ins", "INSERT", "NEW"), ("del", "DELETE", "OLD")):
            conn().execute(f"DROP TRIGGER IF EXISTS trg_ver_doc_{name}")
            conn().execute(f"CREATE TRIGGER trg_ver_doc_{name} AFTER {when} ON entries FOR EACH ROW WHEN {ref}.doc_id IS NOT NULL "
                           f"BEGIN UPDATE documents SET ver = coalesce(ver, 0) + 1 WHERE id = {ref}.doc_id; END")
        conn().commit()


def q(sql: str, args: tuple | list = ()) -> list[dict]:
    if _reader.get() is not None:
        return [dict(r) for r in conn().execute(sql, args).fetchall()]
    with _lock:
        return [dict(r) for r in conn().execute(sql, args).fetchall()]


def one(sql: str, args: tuple | list = ()) -> dict | None:
    if _reader.get() is not None:
        r = conn().execute(sql, args).fetchone()
        return dict(r) if r else None
    with _lock:
        r = conn().execute(sql, args).fetchone()
        return dict(r) if r else None


def run(sql: str, args: tuple | list = ()) -> int:
    with _lock:
        return conn().execute(sql, args).lastrowid


def commit() -> None:
    if _reader.get() is not None:                # čítajúca požiadavka nič nezapísala a transakcia na spoločnom spojení patrí inému
        return
    with _lock:
        shared().commit()


def rollback() -> None:
    if _reader.get() is not None:
        return
    with _lock:
        shared().rollback()


def insert(table: str, row: dict) -> int:
    cols = ", ".join(row)
    ph = ", ".join("?" for _ in row)
    return run(f"INSERT INTO {table} ({cols}) VALUES ({ph})", list(row.values()))


def update(table: str, id_: int, row: dict) -> None:
    if not row:
        return
    sets = ", ".join(f"{k}=?" for k in row)
    run(f"UPDATE {table} SET {sets} WHERE id=?", [*row.values(), id_])


def audit(actor: str, company_id: int | None, action: str, obj: str, obj_id: int | None, detail=None) -> None:
    run("INSERT INTO audit(actor, company_id, action, obj, obj_id, detail) VALUES (?,?,?,?,?,?)",
        (actor, company_id, action, obj, obj_id,
         json.dumps(detail, ensure_ascii=False) if detail is not None else None))


def param(key: str, on_date: str, default=None):
    """Hodnota parametra platná k dátumu (JSON)."""
    r = one("SELECT value FROM params WHERE key=? AND valid_from<=? ORDER BY valid_from DESC LIMIT 1",
            (key, on_date))
    return json.loads(r["value"]) if r else default
