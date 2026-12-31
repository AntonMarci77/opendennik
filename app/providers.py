"""Platobné brány, terminály, kuriéri, trhoviská a poukážky: jedna tabuľka pre všetky firmy.

Každý poskytovateľ má svoju analytiku účtu 315, vo všetkých firmách rovnakú; vo firme vznikne, až keď sa poskytovateľ prvýkrát objaví. Číslo sa
nikdy nepoužije znova pre iného; voľné čísla v bloku sú pre nových. Účet 315: § 49 ods. 5 postupov účtovania (pokladničné tržby platené kartou do
pripísania na účet), pri internetovej bráne a kuriérovi obdobne. Výplata na účet je 221 / 315.x, poplatok 568 / 315.x; výnos z výplaty nikdy nevzniká.

Poskytovateľ sa pozná podľa protistrany a textu pripísanej platby. Pri platbe z účtu nie: tie isté názvy sú aj medzi nákupmi (ubytovanie, jazdy, poštovné).
Čísla účtov protistrán zatiaľ nie sú známe (ibans je prázdne pole na doplnenie z overených výpisov). ident = údaj z textu, podľa ktorého sa výplata nájde
v prehľade poskytovateľa. pays: gross / net = vypláca hrubú sumu alebo po odpočítaní poplatku.
"""
from __future__ import annotations

import re

from . import db

GATEWAY, TERMINAL, COURIER, MARKET, VOUCHER = "brána", "terminál", "kuriér", "trhovisko", "poukážky"
TABLE = [  # kľúč, číslo, názov, druh, text, ident, pays
    ("cardpay", "315.101", "CardPay, TatraPay", GATEWAY, r"card ?pay|tatra ?pay", None, "gross"),
    ("gopay", "315.102", "GoPay", GATEWAY, r"\bgo ?pay\b", None, "net"),
    ("stripe", "315.103", "Stripe", GATEWAY, r"\bstripe\b", None, "net"),
    ("sumup", "315.104", "SumUp", TERMINAL, r"\bsum ?up\b", r"\bPID\s*:?\s*(\d+)", "net"),
    ("globalpayments", "315.105", "Global Payments, GP webpay", TERMINAL, r"global ?payments|gp ?webpay", None, "net"),
    ("skpay", "315.106", "SKPAY, PEP", TERMINAL, r"\bsk ?pay\b|\bpep\b", r"\bT(?:ID)?\s*[:=]\s*(\w+)", "net"),
    ("vub", "315.107", "VÚB terminál", TERMINAL, r"dtplatba pos", None, None),
    ("teya", "315.108", "Teya", TERMINAL, r"\bteya\b", None, "net"),
    ("braintree", "315.109", "Braintree, AIB", GATEWAY, r"braintree|\baib merchant|allied irish", None, "net"),
    ("paypal", "315.110", "PayPal", GATEWAY, r"\bpay ?pal\b", None, "net"),
    ("comgate", "315.111", "Comgate", GATEWAY, r"\bcomgate\b", None, None),
    ("shoptetpay", "315.112", "Shoptet Pay", GATEWAY, r"shoptet ?pay", None, None),
    ("besteron", "315.113", "Besteron", GATEWAY, r"\bbesteron\b", None, None),
    ("trustpay", "315.114", "TrustPay", GATEWAY, r"\btrust ?pay\b", None, None),
    ("barion", "315.115", "Barion", GATEWAY, r"\bbarion\b", None, None),
    ("packeta", "315.131", "Packeta", COURIER, r"\bpacketa\b|z[aá]sielkov[nň]a", None, None),
    ("sps", "315.132", "SPS", COURIER, r"slovak parcel service|\bsps\b", None, None),
    ("gls", "315.133", "GLS", COURIER, r"\bgls\b|general logistics", None, None),
    ("dpd", "315.134", "DPD", COURIER, r"\bdpd\b|direct parcel", None, None),
    ("posta", "315.135", "Slovenská pošta", COURIER, r"slovensk[aá] po[sš]ta", None, None),
    ("wolt", "315.151", "Wolt", MARKET, r"\bwolt\b", None, "net"),
    ("airbnb", "315.152", "Airbnb", MARKET, r"\bairbnb\b", None, "net"),
    ("booking", "315.153", "Booking.com", MARKET, r"\bbooking(?:\.com| b\.? ?v)", None, "net"),
    ("etsy", "315.154", "Etsy", MARKET, r"\betsy\b", None, "net"),
    ("bolt", "315.155", "Bolt", MARKET, r"\bbolt\b", None, "net"),
    ("ticketportal", "315.156", "Ticketportal", MARKET, r"\bticketportal\b", None, "net"),
    ("edenred", "315.171", "Edenred", VOUCHER, r"\bedenred\b", None, None),
    ("up", "315.172", "Up Déjeuner", VOUCHER, r"up d[eé]jeuner|\bup slovensko\b", None, None),
    ("terminal", "315.199", "terminál, poskytovateľ zatiaľ neznámy", TERMINAL, r"\bnexi\b|six payment|worldline|viva ?wallet|platby kartou|\bpos termin", None, None),
]
KEYS = ("key", "account", "name", "kind", "text", "ident", "pays")
ALL = [dict(zip(KEYS, t), ibans=[]) for t in TABLE]
BY_ACCOUNT, BY_KEY = {p["account"]: p for p in ALL}, {p["key"]: p for p in ALL}
_RX = [(re.compile(p["text"], re.I), p) for p in ALL]
UNKNOWN_TERMINAL = "315.199"
FEE_ACCOUNT = "568"
_amount = r"(\d{1,3}(?:[ \u00a0]\d{3})+[.,]\d{2}|\d+[.,]\d{2})"
SPLIT = re.compile(r"\bHS\s*[:=]?\s*" + _amount + r".*?\bP\s*[:=]?\s*" + _amount, re.I | re.S)          # SKPAY, PEP: hrubá suma a poplatok v texte


def account_name(number: str) -> str | None:
    p = BY_ACCOUNT.get(number)
    return f"{p['name']} - zúčtovanie platieb" if p else None


def find(name: str | None, text: str | None, iban: str | None = None) -> dict | None:
    iban = re.sub(r"\s", "", iban or "").upper()
    hay = f"{name or ''} {text or ''}"
    return next((p for p in ALL if iban and iban in p["ibans"]), None) or next((p for rx, p in _RX if rx.search(hay)), None)


def ident(p: dict, text: str | None) -> str | None:
    m = re.search(p["ident"], text or "", re.I) if p["ident"] else None
    return m.group(1) if m else None


def split(text: str | None) -> tuple[float, float] | None:
    """Hrubá suma a poplatok, keď ich poskytovateľ píše do textu platby."""
    m = SPLIT.search(text or "")
    if not m:
        return None
    num = lambda s: float(re.sub(r"[ \u00a0]", "", s).replace(",", "."))
    return num(m.group(1)), num(m.group(2))


def accounts_of(company_id: int) -> dict[str, dict]:
    """Účty poskytovateľov, ktoré firma už má: číslo -> poskytovateľ. Účet s takým číslom, ktorý si firma predtým založila na niečo iné, sem nepatrí."""
    return {r["number"]: BY_ACCOUNT[r["number"]] for r in db.q("SELECT number FROM accounts WHERE company_id=? AND provider IS NOT NULL", (company_id,)) if r["number"] in BY_ACCOUNT}


def terminals(company_id: int) -> list[dict]:
    """Terminály, ktoré firma už používa (podľa účtov), okrem neznámeho."""
    return [p for p in accounts_of(company_id).values() if p["kind"] == TERMINAL and p["account"] != UNKNOWN_TERMINAL]


def terminal_account(company_id: int) -> str:
    """Kam idú platby kartou z eKasa: jediný terminál firmy, inak 315.199."""
    t = terminals(company_id)
    return t[0]["account"] if len(t) == 1 else UNKNOWN_TERMINAL


def listing(company_id: int | None = None) -> list[dict]:
    mine = accounts_of(company_id) if company_id else {}
    return [{"key": p["key"], "account": p["account"], "name": p["name"], "kind": p["kind"], "used": p["account"] in mine} for p in ALL]


# ---------------------------------------------------------------- PayPal: brána alebo vlastný účet

def paypal(company_id: int) -> str | None:
    """Nastavenie firmy: None = ešte nerozhodnuté (správa sa ako brána 315.110), '315' = brána, '221.x' = vlastný účet PayPal."""
    return (db.one("SELECT paypal FROM companies WHERE id=?", (company_id,)) or {}).get("paypal")


def is_paypal(name: str | None, text: str | None) -> bool:
    return bool(re.search(BY_KEY["paypal"]["text"], f"{name or ''} {text or ''}", re.I))


def paypal_suggest(company_id: int) -> str:
    """Voľná analytika 221 pre PayPal."""
    used = {r["number"] for r in db.q("SELECT number FROM accounts WHERE company_id=? AND number LIKE '221.%'", (company_id,))} | \
           {r["account"] for r in db.q("SELECT account FROM bank_accounts WHERE company_id=?", (company_id,))}
    n = 1
    while f"221.{n}" in used:
        n += 1
    return f"221.{n}"


def set_paypal(company_id: int, mode: str, account: str | None, actor: str) -> dict:
    """mode gateway = 315.110, account = vlastný účet 221.x (bez čísla prvá voľná analytika). Riadky výpisov v návrhu sa prepíšu podľa voľby,
    zaúčtované ostanú. Vráti {"paypal": hodnota, "rows": počet prepísaných riadkov}."""
    from . import ledger
    old = paypal(company_id)
    if mode == "gateway":
        new = "315"
    elif mode == "account":
        new = ledger.plain(str(account or "").strip()) or (old if (old or "").startswith("221.") else paypal_suggest(company_id))
        if not re.fullmatch(r"221\.\w{1,10}", new):
            raise ValueError("Účet PayPal musí byť analytika účtu 221, napríklad 221.5")
        if db.one("SELECT 1 AS x FROM bank_accounts WHERE company_id=? AND account=?", (company_id, new)):
            raise ValueError(f"Účet {new} už patrí bankovému účtu firmy - PayPal potrebuje vlastnú analytiku")
        if not db.one("SELECT 1 AS x FROM accounts WHERE company_id=? AND number=?", (company_id, new)):
            ledger.ensure_account(company_id, new)
            db.run("UPDATE accounts SET name='PayPal' WHERE company_id=? AND number=?", (company_id, new))
    else:
        raise ValueError("PayPal je buď brána (gateway), alebo vlastný účet (account)")
    db.run("UPDATE companies SET paypal=? WHERE id=?", (new, company_id))
    db.audit(actor, company_id, "update", "company", company_id, {"paypal": [old, new]})
    n, own = 0, new != "315"
    gate = BY_KEY["paypal"]["account"]
    for e in db.q("""SELECT e.* FROM entries e JOIN documents d ON d.id=e.doc_id WHERE e.company_id=? AND e.status='draft' AND d.kind='BV' AND d.source='bank' AND d.status='proposed'
                     AND e.bank_kind IN ('gateway', 'own') AND lower(replace(e.text, ' ', '')) LIKE '%paypal%'""", (company_id,)):
        was, to = (gate, "261") if own else ("261", gate)
        side = "d" if e["d"] == was else "md" if e["md"] == was else None
        if side:
            ledger.update_entry(company_id, e["id"], {side: to, "_bank_kind": "own" if own else "gateway"}, actor)
            db.run("UPDATE entries SET bank_why=? WHERE id=?", ("Prevod na vlastný účet PayPal alebo z neho, peniaze na ceste" if own else "Výplata: PayPal", e["id"]))
            n += 1
    return {"paypal": new, "rows": n}
