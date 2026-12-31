"""Cudzia mena: referenčné kurzy ECB, prepočet riadkov denníka, kurzové rozdiely pri úhrade a precenenie ku dňu závierky.

§ 24 ods. 2 zákona o účtovníctve: prepočet referenčným kurzom ECB a) z dňa predchádzajúceho dňu uskutočnenia účtovného prípadu,
b) z dňa, ku ktorému sa zostavuje účtovná závierka. Rovnaký deň (pred vznikom daňovej povinnosti) určuje § 26 ods. 1 zákona o DPH.
Kurz je počet jednotiek cudzej meny za 1 euro (zápis ECB), suma v eurách = suma v mene / kurz.
Rozsah: pohľadávky a záväzky v cudzej mene, ich úhrady z eurového aj devízového účtu a devízové bankové účty (bank_accounts.currency).
Pohyby devízového účtu sa prepočítavajú referenčným kurzom z predchádzajúceho dňa (ods. 2 písm. a); vážený priemer ani FIFO na úbytky
(ods. 6, možnosť) sa nepoužíva. Nákup a predaj meny za eurá (ods. 3: kurz obchodu alebo referenčný kurz z dňa obchodu) treba pri riadku
opraviť ručne na eurovú sumu z druhého účtu. Zostatok devízového účtu a valutovej pokladnice (cash_desks.currency) sa preceňuje ku dňu závierky; pre pokladnicu platí to isté čo pre účet.
"""
from __future__ import annotations

import csv
import re
import datetime as dt
import io
import time
import urllib.request

from . import db, ledger
from .ledger import PAYABLE, RECEIVABLE, SALDO_ACCOUNTS, gateways, no_party, r2, synth

ECB = "https://data-api.ecb.europa.eu/service/data/EXR/D.{cur}.EUR.SP00.A?startPeriod={a}&endPeriod={b}&format=csvdata"
ECB_90D = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist-90d.xml"
LOSS, GAIN = "563", "663"


def set_rate(date: str, currency: str, rate: float, source: str = "ručne") -> None:
    currency = currency.upper().strip()
    if len(currency) != 3 or float(rate) <= 0:
        raise ValueError("Kurz potrebuje trojpísmenový kód meny a kladnú hodnotu (jednotiek meny za 1 EUR)")
    dt.date.fromisoformat(date)
    db.run("INSERT OR REPLACE INTO fx_rates(date, currency, rate, source) VALUES (?,?,?,?)", (date, currency, float(rate), source))


def _from_xml(currency: str, date_from: str, date_to: str) -> list[tuple[str, str, float]]:
    """Náhradný zdroj: denný súbor ECB s kurzami za posledných 90 dní (ten istý referenčný kurz, iná adresa)."""
    with urllib.request.urlopen(urllib.request.Request(ECB_90D, headers={"Accept": "application/xml"}), timeout=8) as r:
        text = r.read().decode("utf-8", "replace")
    rows = []
    for day, body in re.findall(r"<Cube\s+time=['\"](\d{4}-\d{2}-\d{2})['\"]\s*>(.*?)</Cube>", text, re.S):
        if date_from <= day <= date_to:
            m = re.search(r"currency=['\"]%s['\"]\s+rate=['\"]([0-9.]+)['\"]" % re.escape(currency), body)
            if m:
                rows.append((day, currency, float(m.group(1))))
    return rows


def download(currency: str, date_from: str, date_to: str) -> int:
    """Stiahne referenčné kurzy ECB za obdobie do tabuľky kurzov; ručne zadané kurzy neprepisuje. Vráti počet nových dní.
    Keď dátová služba ECB neodpovie a obdobie siaha do posledných 90 dní, kurzy sa vezmú z denného súboru ECB (ECB_90D)."""
    currency = currency.upper()
    url = ECB.format(cur=currency, a=date_from, b=date_to)
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Accept": "text/csv"}), timeout=8) as r:
            text = r.read().decode("utf-8", "replace")
        rows = [(r["TIME_PERIOD"], r["CURRENCY"], float(r["OBS_VALUE"])) for r in csv.DictReader(io.StringIO(text)) if r.get("OBS_VALUE") and r.get("TIME_PERIOD") and r.get("CURRENCY")]
    except (OSError, ValueError, KeyError):
        if date_to < (dt.date.today() - dt.timedelta(days=85)).isoformat():
            raise
        rows = _from_xml(currency, date_from, date_to)
    if not rows:
        return 0
    _fresh.update({(cur, day): rate for day, cur, rate in rows})
    with db.writing(5):                      # až po stiahnutí a len na okamih: požiadavka, ktorá číta, si na zápis kurzov vezme zámok zápisov
        return sum(db.conn().execute("INSERT OR IGNORE INTO fx_rates(date, currency, rate, source) VALUES (?,?,?,'ECB')", (day, cur, rate)).rowcount for day, cur, rate in rows)


# kurzy stiahnuté od štartu programu: čítajúca požiadavka má jeden stav databázy z jej začiatku a kurz, ktorý si práve stiahla, v ňom ešte nie je
_fresh: dict[tuple[str, str], float] = {}
# kedy sa kurz pýtal z ECB: nedostupná služba sa pre tú istú menu skúša najviac raz za minútu a deň bez kurzu (víkend, sviatok, dnešok pred vyhlásením)
# najviac raz za hodinu - inak by každý riadok dokladu čakal na odpoveď znova, a to pri zápise v zámku ostatných
_asked: dict[tuple[str, str], float] = {}


def _worth_asking(currency: str, date: str) -> bool:
    now = time.monotonic()
    return now - _asked.get((currency, "nedostupné"), -1e9) > 60 and now - _asked.get((currency, date), -1e9) > 3600


def ahead(wants: list[tuple[str, str]]) -> None:
    """Kurzy, ktoré bude zápis potrebovať, sa stiahnu pred zámkom zápisov (main._transaction). wants = [(mena, deň účtovného prípadu)].
    Čo sa nepodarí, ohlási až samotný zápis."""
    for cur, day in dict.fromkeys(wants):
        try:
            rate_for(cur, day)
        except (ValueError, TypeError):
            pass


def get(currency: str, date: str, fetch: bool = True) -> dict:
    """Kurz vyhlásený v deň `date`; ak v ten deň ECB kurz nevyhlásila (víkend, sviatok), posledný predchádzajúci (najviac 10 dní späť)."""
    currency = currency.upper().strip()
    lo = (dt.date.fromisoformat(date) - dt.timedelta(days=10)).isoformat()
    def find():
        r = db.one("SELECT date, rate, source FROM fx_rates WHERE currency=? AND date<=? AND date>=? ORDER BY date DESC LIMIT 1", (currency, date, lo))
        day = max((d for c, d in list(_fresh) if c == currency and lo <= d <= date), default=None)
        return {"date": day, "rate": _fresh[currency, day], "source": "ECB"} if day and (not r or r["date"] < day) else r
    r = find()
    if (not r or r["date"] != date) and fetch and dt.date.fromisoformat(date) <= dt.date.today() and _worth_asking(currency, date):
        try:
            download(currency, lo, date)
            _asked[currency, date] = time.monotonic()
        except Exception:
            _asked[currency, "nedostupné"] = time.monotonic()      # bez siete ostáva to, čo je v tabuľke
        r = find()
    if not r:
        raise ValueError(f"Kurz {currency} k {date[8:10]}.{date[5:7]}.{date[:4]} nie je v tabuľke kurzov a nepodarilo sa ho stiahnuť z ECB - zadaj ho ručne (Závierka a daň, Cudzia mena)")
    return {"currency": currency, "rate": r["rate"], "rate_date": r["date"], "source": r["source"]}


def rate_for(currency: str, case_date: str) -> float:
    """Kurz na účtovný prípad z dňa `case_date`: kurz z predchádzajúceho dňa."""
    return get(currency, (dt.date.fromisoformat(case_date) - dt.timedelta(days=1)).isoformat())["rate"]


def _position(company_id: int, account: str, ref: str, partner_id: int | None, currency: str, skip_id: int | None = None, doc_id: int | None = None) -> tuple[float, float]:
    """Otvorený stav účtu pre partnera a párovací symbol v eurách a v cudzej mene (MD kladne), zo zaúčtovaných riadkov a z riadkov toho istého dokladu."""
    eur = fc = 0.0
    for r in db.q("""SELECT id, md, d, amount, fc_amount, currency, ref, ref_d, status, doc_id FROM entries
                     WHERE company_id=? AND (md=? OR d=?) AND (ref=? OR ref_d=?) AND partner_id IS ?""", (company_id, account, account, ref, ref, partner_id)):
        if r["id"] == skip_id or (r["status"] != "posted" and r["doc_id"] != doc_id):
            continue
        for side, sign in (("md", 1), ("d", -1)):
            if r[side] == account and (r["ref_d"] if side == "d" and r["ref_d"] else r["ref"]) == ref:
                eur += sign * r["amount"]
                if r["currency"] == currency:
                    fc += sign * (r["fc_amount"] or 0)
    return r2(eur), r2(fc)


def settle(company_id: int, entry_id: int, actor: str = "user") -> int | None:
    """Úhrada pohľadávky alebo záväzku v cudzej mene: eurová suma úhrady sa porovná s eurovým ocenením uhrádzanej časti
    a rozdiel sa doúčtuje ako kurzový rozdiel (563 strata, 663 zisk) do toho istého dokladu. Vráti id doúčtovaného riadka."""
    e = db.one("SELECT * FROM entries WHERE id=? AND company_id=?", (entry_id, company_id))
    if not e or not e["currency"] or not e["fc_amount"] or e["fx_of"]:
        return None
    for side, sign in (("md", 1), ("d", -1)):
        acct = e[side]
        ref = e["ref_d"] if side == "d" and e["ref_d"] else e["ref"]
        if synth(acct) not in SALDO_ACCOUNTS or not ref or no_party(acct, gateways(company_id)):       # nevyjasnený riadok nesie eurá banky, rozdiel vznikne až na faktúre
            continue
        receivable = synth(acct) in RECEIVABLE
        if (sign == -1) != receivable:                      # úhrada znižuje pohľadávku na strane D, záväzok na strane MD
            continue
        eur, fc = _position(company_id, acct, ref, e["partner_id"], e["currency"], skip_id=entry_id, doc_id=e["doc_id"])
        open_eur, open_fc = (eur, fc) if receivable else (-eur, -fc)
        if open_fc <= 0.004 or open_eur <= 0:
            return None
        paid_fc = abs(e["fc_amount"])
        share = open_eur if paid_fc >= open_fc - 0.004 else r2(open_eur * paid_fc / open_fc)
        diff = r2(e["amount"] - share)
        if abs(diff) < 0.005:
            return None
        gain = (diff > 0) == receivable                     # za pohľadávku prišlo viac eur, za záväzok odišlo menej eur
        md, d = (acct, GAIN) if (gain and receivable) else (LOSS, acct) if receivable else (acct, GAIN) if gain else (LOSS, acct)
        return ledger.add_entry(company_id, {"doc_id": e["doc_id"], "date": e["date"], "md": md, "d": d, "amount": abs(diff), "partner_id": e["partner_id"],
                                             "center_id": e["center_id"], "project_id": e["project_id"], "ref": ref, "status": e["status"], "currency": e["currency"],
                                             "fx_of": entry_id, "text": f"Kurzový {'zisk' if gain else 'strata'} - úhrada {ref}"[:200]}, actor)
    return None


def resettle(company_id: int, entry_id: int, actor: str = "user") -> None:
    db.run("DELETE FROM entries WHERE company_id=? AND fx_of=?", (company_id, entry_id))
    settle(company_id, entry_id, actor)


def open_positions(company_id: int, date_to: str) -> list[dict]:
    """Otvorené pohľadávky a záväzky v cudzej mene k dátumu, s precenením kurzom toho dňa (ak je známy)."""
    pos: dict[tuple, dict] = {}
    rows = db.q("""SELECT e.*, p.name AS partner, d.kind AS doc_kind FROM entries e LEFT JOIN partners p ON p.id=e.partner_id LEFT JOIN documents d ON d.id=e.doc_id
                   WHERE e.company_id=? AND e.status='posted' AND e.date<=? AND e.currency IS NOT NULL AND e.currency<>'EUR'""", (company_id, date_to))
    gw = gateways(company_id)
    for r in rows:
        for side, sign in (("md", 1), ("d", -1)):
            acct = r[side]
            ref = r["ref_d"] if side == "d" and r["ref_d"] else r["ref"]
            if acct in gw:              # zostatok pri bráne v cudzej mene: precení sa celý účet
                g = pos.setdefault((acct, None, None, r["currency"]), {"account": acct, "ref": None, "currency": r["currency"], "partner": gw[acct]["name"], "partner_id": None, "side": "R", "eur": 0.0, "fc": 0.0})
                g["eur"], g["fc"] = r2(g["eur"] + sign * r["amount"]), r2(g["fc"] + sign * (r["fc_amount"] or 0))
                continue
            if synth(acct) not in SALDO_ACCOUNTS or not ref or no_party(acct):       # 378.999 a 379.999 sa nepreceňujú: ku koncu roka musia byť prázdne
                continue
            p = pos.setdefault((acct, r["partner_id"], ref, r["currency"]), {"account": acct, "ref": ref, "currency": r["currency"], "partner": r["partner"], "partner_id": r["partner_id"],
                                                             "side": "R" if synth(acct) in RECEIVABLE else "P", "eur": 0.0, "fc": 0.0})
            p["eur"], p["fc"] = r2(p["eur"] + sign * r["amount"]), r2(p["fc"] + sign * (r["fc_amount"] or 0))
    # devízové bankové účty: zostatok v mene účtu proti jeho eurovému zostatku v hlavnej knihe
    money = db.q("""SELECT account, currency, name, iban FROM bank_accounts WHERE company_id=:c AND currency IS NOT NULL AND currency<>'EUR'
                    UNION ALL SELECT account, currency, name, 'pokladnica' FROM cash_desks WHERE company_id=:c AND currency IS NOT NULL AND currency<>'EUR'""", {"c": company_id})
    for b in money:
        r = db.one("""SELECT COALESCE(SUM(CASE WHEN md=:a THEN amount ELSE -amount END), 0) AS eur,
                             COALESCE(SUM(CASE WHEN currency=:c THEN (CASE WHEN md=:a THEN 1 ELSE -1 END) * COALESCE(fc_amount, 0) ELSE 0 END), 0) AS fc
                      FROM entries WHERE company_id=:cid AND status='posted' AND date<=:d AND (md=:a OR d=:a) AND md<>d
                        AND doc_id NOT IN (SELECT id FROM documents WHERE company_id=:cid AND (kind='UZ' OR source='uzavierka'))""",
                   {"a": b["account"], "c": b["currency"], "cid": company_id, "d": date_to})
        pos[(b["account"], "", b["currency"])] = {"account": b["account"], "ref": "", "currency": b["currency"], "partner": b["name"] or b["iban"], "partner_id": None,
                                                  "side": "R", "bank": True, "eur": r2(r["eur"]), "fc": r2(r["fc"])}
    # Čo je otvorené, určuje saldokonto (všetky riadky, aj úhrada bez meny z eurového účtu): položka vyrovnaná v eurách sa nepreceňuje,
    # a položka uhradená v mene, na ktorej ostal eurový zvyšok (úhrada zapísaná pred schválením faktúry), sa precení celá - zvyšok je kurzový rozdiel.
    from .ledger import open_items
    still = {}
    for o in open_items(company_id, date_to):
        k = (o["account"], o["partner_id"], o["ref"])
        still[k] = r2(still.get(k, 0) + o["balance"])
    out = []
    for p in pos.values():
        if not p.get("bank"):
            eur_open = still.get((p["account"], p["partner_id"], p["ref"]))
            if eur_open is None or abs(eur_open) < 0.005:
                continue                    # v saldokonte vyrovnané: nie je čo preceniť
            p["eur"] = eur_open             # eurový zostatok položky zo všetkých jej riadkov
            if abs(p["fc"]) >= 0.005 and (p["fc"] > 0) != (eur_open > 0):
                continue                    # zostatok v mene a v eurách na opačných stranách: nejasné, nechaj na účtovníka
        if abs(p["fc"]) < 0.005 and abs(p["eur"]) < 0.005:
            continue
        s = 1 if p["side"] == "R" else -1
        p["open_fc"], p["open_eur"] = r2(s * p["fc"]), r2(s * p["eur"])
        try:
            k = get(p["currency"], date_to)
            p["rate"], p["rate_date"] = k["rate"], k["rate_date"]
            p["new_eur"] = r2(p["open_fc"] / k["rate"])
            p["diff"] = r2(p["new_eur"] - p["open_eur"])
        except ValueError as err:
            p["rate"], p["rate_date"], p["new_eur"], p["diff"], p["error"] = None, None, None, None, str(err)
        out.append(p)
    return sorted(out, key=lambda x: (x["account"], x["ref"] or ""))


def revalue(company_id: int, date: str, actor: str = "user") -> dict:
    """Precenenie otvorených pohľadávok a záväzkov v cudzej mene kurzom ECB z dňa `date` (deň, ku ktorému sa zostavuje závierka)."""
    old = db.one("SELECT id, number FROM documents WHERE company_id=? AND source='fx' AND date_tax=?", (company_id, date))
    if old:
        raise ValueError(f"Precenenie k {date[8:10]}.{date[5:7]}.{date[:4]} už existuje (doklad {old['number']}) - pred novým precenením ho zmaž")
    pos = open_positions(company_id, date)
    missing = sorted({p["currency"] for p in pos if p["rate"] is None})
    if missing:
        raise ValueError("Chýba kurz ku dňu precenenia pre menu: " + ", ".join(missing))
    rows = []
    for p in pos:
        if abs(p["diff"]) < 0.005:
            continue
        up = p["diff"] > 0
        if p["side"] == "R":
            md, d = (p["account"], GAIN) if up else (LOSS, p["account"])
        else:
            md, d = (LOSS, p["account"]) if up else (p["account"], GAIN)
        rows.append({"date": date, "md": md, "d": d, "amount": abs(p["diff"]), "partner_id": p["partner_id"], "ref": p["ref"] or None, "currency": p["currency"],
                     "text": f"Kurzový rozdiel k {date[8:10]}.{date[5:7]}.{date[:4]} - {p['ref'] or 'zostatok účtu ' + p['account']} ({p['open_fc']:.2f} {p['currency']}, kurz {p['rate']:g})"[:200]})
    if not rows:
        return {"doc_id": None, "rows": 0, "gain": 0.0, "loss": 0.0}
    doc_id = ledger.create_document(company_id, {"kind": "ID", "date_issue": date, "date_tax": date, "source": "fx", "status": "posted",
                                                 "text": f"Precenenie pohľadávok a záväzkov v cudzej mene k {date[8:10]}.{date[5:7]}.{date[:4]}"}, actor)
    ledger.post_document(company_id, doc_id, rows, "posted", actor)
    return {"doc_id": doc_id, "rows": len(rows), "gain": r2(sum(r["amount"] for r in rows if r["d"] == GAIN)), "loss": r2(sum(r["amount"] for r in rows if r["md"] == LOSS))}
