"""Riadky bankového výpisu: druh pohybu podľa kódu banky, skupiny na výpise a schvaľovanie po skupinách.

Kódy pohybov slovenských bánk (camt.053, BkTxCd/Prtry/Cd): 900008011xx daň z finančných transakcií, 30000201000 platba kartou (aj vrátená),
30000101001 výber hotovosti, 900002011xx úrok, 4000060xxxx a 4000030xxxx poplatky. Jedna banka posiela daň kódom poplatku a bez textu, iná ten istý kód
používa na bežné poplatky: rozhodne text, a keď chýba, či je suma daňou z platby toho istého dňa. Banky s inými kódmi rozozná text.
Sadzby dane: 0,4 % najviac 40 eur z jednej platby, 0,8 % z výberu hotovosti (§ 6 zákona č. 279/2024 Z. z.,
https://static.slov-lex.sk/static/SK/ZZ/2024/279/20261217.html#paragraf-6).

Schvaľovanie: riadky návrhu dostanú bank_ok (kto ich schválil). Keď sú schválené všetky, výpis sa zaúčtuje sám - výpis a jeho riadky majú vždy jeden stav.
"""
from __future__ import annotations

import json
import re
from statistics import median

from . import db, ledger, providers, unclear
from .ledger import r2

TAX_TEXT = re.compile(r"da[nň]\w* z fin\w*\.?\s?transak|transak[cč]n\w+ da[nň]|\bdft\b|financial transaction tax", re.I)
FEE_TEXT = re.compile(r"poplat(?:ok|ky|kov|ku)\b|vedenie [uú][cč]tu|bal[ií]k slu[zž]ieb|service fee|monthly fee|account maintenance|teenustasu", re.I)
CARD_TEXT = re.compile(r"platba kart|n[aá]kup kart|kartov[aá] (?:platba|transakcia)|card (?:payment|purchase|transaction)|\(\.\.\d{4}\)", re.I)
CASH_TEXT = re.compile(r"v[yý]ber (?:hotovosti|z bankomatu|v hotovosti)|vklad hotovosti|vklad v hotovosti|cash (?:withdrawal|deposit)|\batm\b", re.I)
TITLES = {"tax": "Daň z finančných transakcií", "fee": "Bankové poplatky", "interest": "Úroky", "cash": "Výbery a vklady hotovosti", "own": "Prevody medzi vlastnými účtami",
          "card": "Platby kartou bez dokladu", "cardback": "Vrátené platby kartou", "gateway": "Platobné brány, terminály a kuriéri", "gwfee": "Poplatky platobných brán", "office": "Platby daní",
          "social": "Sociálna poisťovňa", "health": "Zdravotné poisťovne", "wage": "Výplaty miezd"}
# druh: skupina na výpise. pair = spárovaný s výhradou (jeden zoznam na potvrdenie), check = návrh s pochybnosťou, hand = upravil účtovník, inak po jednom
AUTO = "program"
_sk = lambda d: ".".join(reversed(d.split("-")))
_eur = lambda x: f"{x:,.2f}".replace(",", " ").replace(".", ",")


def digits(code) -> str:
    m = re.search(r"\d{9,}", str(code or ""))
    return m.group(0) if m else ""


def is_tax_of(amount: float, day: list[dict]) -> bool:
    """Je suma daňou z platby toho dňa? 0,4 % (najviac 40 eur) z jednej platby alebo zo všetkých spolu, 0,8 % z výberu hotovosti."""
    pays = [(abs(p["amount"]), 0.008 if digits(p.get("code")).startswith("30000101") else 0.004) for p in day]
    one = [min(40.0, r2(p * rate)) if rate == 0.004 else r2(p * rate) for p, rate in pays]
    return any(abs(t - amount) < 0.011 for t in one if t) or (len(one) > 1 and abs(r2(sum(one)) - amount) < 0.011)


def recognise(e: dict, day: list[dict], own: set[str]) -> dict | None:
    """Druh pohybu, ktorý sa nepáruje s faktúrami: {kind, account, why}. account None = platba kartou, ku ktorej sa hľadá blok, inak nevyjasnená.
    day = ostatné platby z účtu toho istého dňa, own = účty firmy."""
    code, credit, amt = digits(e.get("code")), e["amount"] > 0, abs(e["amount"])
    text = f"{e.get('name') or ''} {e.get('text') or ''}".strip()
    tax, fee = bool(TAX_TEXT.search(text)), bool(FEE_TEXT.search(text))
    if (e.get("iban") or "").replace(" ", "").upper()[4:8] == "8180":          # Štátna pokladnica: platba úradu, nie zrážka banky
        return None
    if code.startswith("900008011") and not (fee and not tax):
        return {"kind": "tax", "account": "538", "why": "Daň z finančných transakcií podľa kódu banky (§ 67 ods. 2 postupov účtovania)"}
    if code.startswith(("4000060", "4000030", "900008011")):
        if tax:
            return {"kind": "tax", "account": "538", "why": "Daň z finančných transakcií podľa textu banky (§ 67 ods. 2 postupov účtovania)"}
        if text:
            return {"kind": "fee", "account": "568", "why": "Bankový poplatok podľa kódu banky"}
        if not credit and is_tax_of(amt, day):
            return {"kind": "tax", "account": "538", "why": "Daň z finančných transakcií: kód bez textu, suma je daňou z platby toho dňa"}
        return {"kind": "check", "account": "568", "why": "poplatok podľa kódu banky bez textu, nezodpovedá dani z platby toho dňa - over"}
    if code.startswith("30000101") or not code and CASH_TEXT.search(text):
        return {"kind": "cash", "account": "261", "why": "Hotovosť, druhú stranu dá pokladničný doklad (§ 46 ods. 2 postupov účtovania)"}
    if code.startswith("900002011"):
        if re.search(r"da[nň]", text, re.I):
            return None
        return {"kind": "interest", "account": "662" if credit else "562", "why": "Úrok podľa kódu banky"}
    if code.startswith("30000201") or not code and not credit and CARD_TEXT.search(text):
        return {"kind": "cardback" if credit else "card", "account": None, "why": "Vrátená platba kartou" if credit else "Platba kartou, chýba doklad"}
    if tax:
        return {"kind": "tax", "account": "538", "why": "Daň z finančných transakcií podľa textu banky (§ 67 ods. 2 postupov účtovania)"}
    if (e.get("iban") or "").replace(" ", "").upper() in own:
        return {"kind": "own", "account": "261", "why": "Druhý účet firmy, peniaze na ceste (§ 46 ods. 2 postupov účtovania)"}
    return None


# ---------------------------------------------------------------- skupiny na výpise

def counter(r: dict, bank: str) -> tuple[str, bool]:
    """Účet protistrany a smer (True = peniaze odišli)."""
    if r.get("bank_kind") == "gwfee":           # poplatok stiahnutý z výplaty: 568 proti účtu poskytovateľa, bankového účtu sa netýka
        return r["md"], True
    out = r["d"] == bank or not r["md"] == bank and r["d"].startswith("221")
    return (r["md"], True) if out else (r["d"], False)


def is_new(company_id: int, acct: str) -> bool:
    """Účet, ktorý sa vo firme ešte nepoužil a účtovník ho nepotvrdil. Účty nevyjasnených platieb zakladá program, tie sa nepotvrdzujú."""
    a = db.one("SELECT confirmed, provider FROM accounts WHERE company_id=? AND number=?", (company_id, acct))
    if acct in providers.BY_ACCOUNT and a and not a["provider"]:          # číslo má vo firme iný význam spred tabuľky poskytovateľov: rozhodne účtovník
        return True
    if acct in ledger.UNCLEAR or db.one("SELECT 1 AS x FROM entries WHERE company_id=? AND status='posted' AND (md=? OR d=?) LIMIT 1", (company_id, acct, acct)):
        return False
    return not (a and a["confirmed"])


def bank_of(doc: dict) -> str:
    m = doc.get("meta") or {}
    return (json.loads(m) if isinstance(m, str) else m).get("account") or "221"


def applies(doc: dict) -> bool:
    return doc["kind"] == "BV" and doc["source"] == "bank" and doc["status"] == "proposed"


def section(r: dict) -> str:
    if r.get("bank_ok"):
        return "done"
    if r.get("bank_kind") == "pair":
        return "pairs"
    return "groups" if r.get("bank_kind") in TITLES else "singles"


def _unusual(company_id: int, kind: str, acct: str, amounts: list[float]) -> str:
    top = max(amounts)
    if kind == "tax":
        return f"suma {_eur(top)} je vyššia než 40,00 - najvyššia daň z jednej platby" if top > 40.004 else ""
    past = [r["amount"] for r in db.q("SELECT amount FROM entries WHERE company_id=? AND status='posted' AND bank_kind=? AND (md=? OR d=?) ORDER BY id DESC LIMIT 200", (company_id, kind, acct, acct))]
    if len(past) >= 3 and top > 3 * max(past) and top > 20:
        return f"suma {_eur(top)} je výrazne vyššia než obvykle (doteraz najviac {_eur(max(past))})"
    if kind in ("fee", "gwfee") and len(amounts) >= 5 and top > 10 * median(amounts) and top > 20:
        return f"suma {_eur(top)} je výrazne vyššia než ostatné v skupine"
    return ""


def view(company_id: int, doc: dict, rows: list[dict]) -> dict | None:
    """Obrazovka výpisu v návrhu: skupiny (jeden riadok, jedno schválenie), páry na potvrdenie, zvyšok po jednom a hotové riadky."""
    if not applies(doc):
        return None
    bank, groups, out = bank_of(doc), {}, {"pairs": [], "singles": [], "done": []}
    names = {a["number"]: a["name"] for a in db.q("SELECT number, name FROM accounts WHERE company_id=?", (company_id,))}
    todo = 0
    for r in rows:
        if r.get("fx_of"):
            continue
        s = section(r)
        todo += s != "done"
        if s != "groups":
            out[s].append(r["id"])
            continue
        acct, gone = counter(r, bank)
        g = groups.setdefault((r["bank_kind"], acct, gone), {"key": f"{r['bank_kind']}|{acct}|{int(gone)}", "kind": r["bank_kind"], "title": TITLES[r["bank_kind"]], "account": acct, "account_name": names.get(acct) or "",
                                                             "out": gone, "count": 0, "sum": 0.0, "why": r["bank_why"] or "", "ids": [], "_a": []})
        g["count"], g["sum"] = g["count"] + 1, r2(g["sum"] + r["amount"])
        g["ids"].append(r["id"]); g["_a"].append(r["amount"])
    for (kind, acct, _), g in groups.items():
        g["new"], g["warn"], g["unclear"] = is_new(company_id, acct), _unusual(company_id, kind, acct, g.pop("_a")), acct in ledger.UNCLEAR
        if kind == "gateway":
            g["title"] = g["account_name"] or g["title"]
            g["why"] = "Výplata od poskytovateľa platieb (§ 49 ods. 5 postupov účtovania)"          # čísla jednotlivých výplat sú pri riadkoch
    order = list(TITLES)
    ask = None
    if providers.paypal(company_id) is None and any(providers.is_paypal("", r["text"]) and counter(r, bank)[1] for r in rows if r.get("bank_kind") != "gwfee"):
        ask = providers.paypal_suggest(company_id)          # z účtu odišla platba cez PayPal: raz sa opýtať, či firma z PayPalu aj platí
    return {"groups": sorted(groups.values(), key=lambda g: (order.index(g["kind"]), g["account"], not g["out"])), **out, "paypal": ask, "rows": sum(not r.get("fx_of") for r in rows), "todo": todo}


def confirm_account(company_id: int, acct: str, actor: str) -> None:
    ledger.ensure_account(company_id, acct)
    p = providers.BY_ACCOUNT.get(acct)
    db.run("UPDATE accounts SET confirmed=?, provider=? WHERE company_id=? AND number=?", (actor, p and p["key"], company_id, acct))
    db.audit(actor, company_id, "confirm", "account", None, {"number": acct})


def approve(company_id: int, doc_id: int, ids: list[int], actor: str, mode: str = "one", off: bool = False) -> dict:
    """Schváli vybrané riadky výpisu (mode: group, pairs, one); off = schválenie zruší. Skupina s novým účtom sa neschváli, kým účtovník účet nepotvrdí.
    Po poslednom riadku sa výpis zaúčtuje. Vráti {"approved": počet, "posted": bool}."""
    doc = db.one("SELECT * FROM documents WHERE id=? AND company_id=?", (doc_id, company_id))
    if not doc or not applies(doc):
        raise ValueError("Po riadkoch sa schvaľuje len výpis, ktorý čaká na schválenie")
    want = {int(i) for i in ids}
    rows = [r for r in db.q("SELECT * FROM entries WHERE doc_id=? AND fx_of IS NULL", (doc_id,)) if r["id"] in want]
    if not rows or len(rows) != len(want):
        raise ValueError("Riadky výpisu sa medzitým zmenili - otvor ho znova")
    bank = bank_of(doc)
    if off:
        db.run(f"UPDATE entries SET bank_ok=NULL WHERE id IN ({','.join('?' * len(want))})", tuple(want))
        db.audit(actor, company_id, "unapprove-rows", "document", doc_id, {"rows": sorted(want)})
        return {"approved": 0, "posted": False}
    if mode == "group":
        for acct in sorted({counter(r, bank)[0] for r in rows}):
            if is_new(company_id, acct):
                name = (db.one("SELECT name FROM accounts WHERE company_id=? AND number=?", (company_id, acct)) or {}).get("name") or ""
                raise ValueError(f"Účet {acct} {name} sa vo firme ešte nepoužil - skupina sa schváli, až keď ho potvrdíš")
    fresh = [r for r in rows if not r["bank_ok"]]
    for r in fresh:
        db.run("UPDATE entries SET bank_ok=? WHERE id=?", (actor, r["id"]))
    db.audit(actor, company_id, "approve-rows", "document", doc_id, {"mode": mode, "count": len(fresh), "sum": r2(sum(r["amount"] for r in fresh)), "rows": sorted(want),
                                                                    "accounts": sorted({counter(r, bank)[0] for r in rows})})
    left = db.one("SELECT count(*) AS n FROM entries WHERE doc_id=? AND fx_of IS NULL AND bank_ok IS NULL", (doc_id,))["n"]
    if not left:
        ledger.post_document(company_id, doc_id, None, "posted", actor)
    return {"approved": len(fresh), "posted": not left}


# ---------------------------------------------------------------- Zaúčtovať výpis skôr, než je schválené všetko

def unconfirmed(rows: list[dict]) -> list[dict]:
    """Riadky, ktoré program len tipuje: páry s výhradou a návrhy s pochybnosťou, ktoré nikto nepotvrdil."""
    return [r for r in rows if not r.get("bank_ok") and r.get("bank_kind") in ("pair", "check") and not unclear.opens(r)]


def question(company_id: int, doc: dict) -> str | None:
    rows, bank = db.q("SELECT * FROM entries WHERE doc_id=? AND fx_of IS NULL", (doc["id"],)), bank_of(doc)
    guess = unconfirmed(rows)
    wait = [r for r in rows if unclear.opens(r)]
    part = lambda rs, a: f"{len(rs)} v sume {_eur(r2(sum(r['amount'] for r in rs)))} na {a}" if rs else ""
    parts = [part([r for r in wait + guess if counter(r, bank)[1] == gone], ledger.UNCLEAR_OUT if gone else ledger.UNCLEAR_IN) for gone in (True, False)]
    out = []
    if any(parts):
        out.append(f"Doklad {doc['number']}: nevyjasnené platby ostanú na overenie - {' a '.join(p for p in parts if p)}." + (f" Z toho nepotvrdené páry: {len(guess)}." if guess else "") + " Zaúčtovať?")
    ready = [r for r in rows if not r["bank_ok"] and r not in guess and not unclear.opens(r)]
    new = sorted({a for r in ready if is_new(company_id, a := counter(r, bank)[0])})
    if ready and (out or new):          # samé jasné návrhy na známe účty: stlačenie tlačidla je ich schválenie, bez otázky
        out.append(f"Neschválené návrhy, ktoré sa zaúčtujú na navrhnuté účty: {len(ready)} v sume {_eur(r2(sum(r['amount'] for r in ready)))}.")
    if new:
        out.append(f"Účty, ktoré firma ešte nepoužila: {', '.join(new)}.")
    return "\n".join(out) or None


def release(company_id: int, doc: dict, actor: str) -> int:
    """Pred zaúčtovaním celého výpisu: nepotvrdené páry a pochybné návrhy idú na účty nevyjasnených platieb."""
    bank, n = bank_of(doc), 0
    for r in unconfirmed(db.q("SELECT * FROM entries WHERE doc_id=? AND fx_of IS NULL", (doc["id"],))):
        gone = counter(r, bank)[1]
        ledger.update_entry(company_id, r["id"], {"md" if gone else "d": ledger.UNCLEAR_OUT if gone else ledger.UNCLEAR_IN, **({"clears_id": None} if r["clears_id"] else {})}, actor)
        db.run("DELETE FROM entries WHERE fx_of=? AND company_id=?", (r["id"], company_id))
        n += 1
    return n


SUMMED = {"tax": ("tax_rows", "Daň z finančných transakcií"), "gwfee": ("fee_rows", "Poplatky platobných brán")}


def sum_rows(company_id: int, doc: dict, actor: str) -> None:
    """Daň z finančných transakcií a poplatky brán idú do denníka jedným riadkom za výpis a mesiac, k poslednému dňu v tom mesiaci; jednotlivé sumy ostávajú
    pri výpise (meta.tax_rows, meta.fee_rows). Súhrnné záznamy dovoľuje § 4 ods. 6 zákona o účtovníctve."""
    if doc["kind"] != "BV":
        return
    by: dict[tuple, list] = {}
    for r in db.q("SELECT * FROM entries WHERE doc_id=? AND bank_kind IN ('tax', 'gwfee') AND status='draft' AND currency IS NULL AND partner_id IS NULL AND center_id IS NULL AND project_id IS NULL ORDER BY date, id", (doc["id"],)):
        by.setdefault((r["date"][:7], r["md"], r["d"], r["bank_kind"]), []).append(r)
    kept: dict[str, list] = {}
    for (month, md, d, kind), rs in by.items():
        if len(rs) < 2:
            continue
        slot, title = SUMMED[kind]
        kept.setdefault(slot, []).extend({"date": r["date"], "amount": r["amount"], "text": r["text"], "out": md[:1] == "5", "account": md if md[:1] == "5" else d} for r in rs)
        ledger.add_entry(company_id, {"doc_id": doc["id"], "date": rs[-1]["date"], "md": md, "d": d, "amount": r2(sum(r["amount"] for r in rs)), "status": "draft", "bank_kind": kind, "bank_ok": rs[-1]["bank_ok"] or actor,
                                      "bank_why": rs[0]["bank_why"], "text": f"{title} {month[5:]}/{month[:4]}, položiek výpisu: {len(rs)}"}, actor)
        db.run(f"DELETE FROM entries WHERE id IN ({','.join('?' * len(rs))})", tuple(r["id"] for r in rs))
    if kept:
        meta = json.loads(db.one("SELECT meta FROM documents WHERE id=?", (doc["id"],))["meta"] or "{}")
        for slot, rs in kept.items():
            meta[slot] = (meta.get(slot) or []) + rs
        db.run("UPDATE documents SET meta=? WHERE id=?", (json.dumps(meta, ensure_ascii=False), doc["id"]))
        db.audit(actor, company_id, "sum-rows", "document", doc["id"], {slot: {"count": len(rs), "sum": r2(sum(k["amount"] * (1 if k["out"] else -1) for k in rs))} for slot, rs in kept.items()})


def bulk_refusal(company_id: int, doc_id: int) -> str | None:
    """Hromadné schválenie dokladov: výpis s nepotvrdenými pármi alebo s účtom, ktorý firma ešte nepoužila, treba najprv otvoriť."""
    doc = db.one("SELECT * FROM documents WHERE id=?", (doc_id,))
    if not applies(doc):
        return None
    rows, bank = db.q("SELECT * FROM entries WHERE doc_id=? AND fx_of IS NULL", (doc_id,)), bank_of(doc)
    n = len(unconfirmed(rows))
    if n:
        return f"výpis má nepotvrdené páry: {n} - otvor ho a potvrď ich"
    new = sorted({a for r in rows if not r["bank_ok"] and r["bank_kind"] and is_new(company_id, a := counter(r, bank)[0])})
    return f"výpis má účty, ktoré firma ešte nepoužila ({', '.join(new)}) - otvor ho a potvrď ich" if new else None
