"""Fakturačné programy klientov: SuperFaktúra, KROS Fakturácia a Doklado - preberanie faktúr do schránky.

Klient vystavuje faktúry vo svojom programe a kancelária ich doteraz dostávala e-mailom. Tu si ich program vypýta sám cez API:
  superfaktura  GET /invoices/index.json (vystavené: faktúry a dobropisy), GET /expenses/index.json (náklady, voliteľne)
                hlavička Authorization: SFAPI email=..&apikey=..&module=..&company_id=..     https://github.com/superfaktura/docs
  kros          GET /api/invoices?ExtendedFields=Items,VatBreakdowns (vystavené)
                hlavička Authorization: Bearer <token>, najviac 10 volaní za sekundu           https://developer.kros.sk
  doklado       POST /v2/documents (zoznam), POST /v2/documents/attachments/get (originál súboru), hlavička api_key
                za každý prečítaný doklad sa v Doklado odpočíta jednotka z balíka klienta      https://docs.doklado.sk

Zo SuperFaktúry a KROS idú údaje priamo (rovnaký tvar ako peppol.parse), z Doklado ide pôvodný súbor tou istou cestou ako nahratý
ručne: význam ceny položky (s DPH alebo bez) dokumentácia Doklado neuvádza a program ho nehádá.

Napísané podľa verejnej dokumentácie (stav 26. 12. 2026) a vyskúšané proti napodobenej službe, NIE proti skutočnému účtu. Odpoveď v inom
tvare, než program pozná, je preto chyba (UNKNOWN), nikdy nie "nič nové". Program v cudzích systémoch nič nemení.
Kľúče sú uložené pri firme a cez API sa nikdy nevracajú.
"""
from __future__ import annotations

import datetime as dt
import http.client
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from . import db

TIMEOUT = 30
UNKNOWN = "UNKNOWN_ANSWER"
NAMES = {"superfaktura": "SuperFaktúra", "kros": "KROS Fakturácia", "doklado": "Doklado"}
BASES = {"superfaktura": "https://moja.superfaktura.sk", "kros": "https://api-economy.kros.sk",
         "doklado": "https://api-gateway-prod-europe-west-1-7epuecvu.ew.gateway.dev"}
EU = set("AT BE BG CY CZ DE DK EE ES FI FR GR EL HR HU IE IT LT LU LV MT NL PL PT RO SE SI".split())
COUNTRY = {"slovensko": "SK", "slovenská republika": "SK", "slovakia": "SK", "svk": "SK", "česko": "CZ", "česká republika": "CZ", "czech republic": "CZ", "czechia": "CZ", "cze": "CZ",
           "maďarsko": "HU", "hungary": "HU", "hun": "HU", "poľsko": "PL", "poland": "PL", "pol": "PL", "rakúsko": "AT", "austria": "AT", "aut": "AT", "nemecko": "DE", "germany": "DE", "deu": "DE"}


class BillingError(Exception):
    def __init__(self, message: str, status: int | None = None, code: str | None = None):
        super().__init__(message)
        self.status, self.code = status, code


def base_url(provider: str) -> str:
    return (os.environ.get(f"DENNIK_{provider.upper()}_URL") or BASES[provider]).rstrip("/")      # adresa sa mení len pre skúšky, nie z obrazovky


# ------------------------------------------------------------------ prepojenie firmy
def link(cid: int, provider: str) -> dict | None:
    return db.one("SELECT * FROM billing_links WHERE company_id=? AND provider=?", (cid, provider))


def public(cid: int) -> list[dict]:
    """Stav všetkých troch prepojení bez kľúčov."""
    out = []
    for p, name in NAMES.items():
        l = link(cid, p)
        out.append({"provider": p, "name": name, "configured": bool(l), **({"login": l["login"], "remote_company": l["remote_company"], "account": l["account"], "received": bool(l["received"]),
                    "last_pull": l["last_pull"], "key_hint": "..." + l["api_key"][-4:] if len(l["api_key"]) > 12 else "uložený"} if l else {})})
    return out


def save(company: dict, provider: str, data: dict) -> dict:
    """Uloží prihlasovacie údaje (prázdny kľúč ostáva pôvodný) až po overení, že služba odpovedá a účet patrí tejto firme."""
    if provider not in NAMES:
        raise ValueError("Neznámy fakturačný program")
    cid, old = company["id"], link(company["id"], provider) or {}
    key = (data.get("api_key") or "").strip() or old.get("api_key")
    login = (data.get("login") or "").strip() or (old.get("login") if provider == "superfaktura" else None)
    remote = str(data.get("remote_company") or "").strip() or (old.get("remote_company") if provider != "doklado" else None)
    if not key or not re.fullmatch(r"[\x21-\x7e]{8,4000}", key):
        raise ValueError(f"Chýba API kľúč pre {NAMES[provider]} alebo má nečakaný tvar")
    if provider == "superfaktura" and not login:
        raise ValueError("SuperFaktúra potrebuje aj e-mail používateľa, ktorému patrí API kľúč")
    if provider == "doklado":
        remote = _digits(company.get("ico"))
        if not remote:
            raise ValueError("Doklado hľadá firmu podľa IČO - doplň ho v Nastaveniach")
    l = {"company_id": cid, "provider": provider, "login": login, "api_key": key, "remote_company": remote, "received": 1 if data.get("received") else 0}
    acc = CHECK[provider](l, company)
    remote = l["remote_company"]                    # SuperFaktúra: číslo firmy si overenie doplní podľa IČO
    same = old.get("api_key") == key and old.get("login") == login and old.get("remote_company") == remote
    with db.writing():
        db.run("INSERT OR REPLACE INTO billing_links(company_id, provider, login, api_key, remote_company, account, received, last_pull) VALUES (?,?,?,?,?,?,?,?)",
               (cid, provider, login, key, remote, acc, l["received"], old.get("last_pull") if same else None))
    return next(x for x in public(cid) if x["provider"] == provider)


# ------------------------------------------------------------------ volanie služby
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):            # presmerovanie by poslalo kľúč na cudziu adresu
        return None


def headers(l: dict) -> dict:
    if l["provider"] == "superfaktura":
        q = lambda s: urllib.parse.quote(str(s or ""), safe="")
        return {"Authorization": f"SFAPI email={q(l['login'])}&apikey={q(l['api_key'])}&module={q('OpenDennik 1.0')}&company_id={q(l['remote_company'])}"}
    return {"Authorization": "Bearer " + l["api_key"]} if l["provider"] == "kros" else {"api_key": l["api_key"]}


def request(l: dict, method: str, path: str, params: dict | None = None, body: dict | None = None) -> tuple[int, dict, bytes]:
    """Jedno volanie služby: (stav, hlavičky, telo) aj pri chybovom stave; BillingError len keď sa na službu nedá dostať."""
    url = base_url(l["provider"]) + path + ("?" + urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "")}) if params else "")
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, method=method,
                                 headers={**headers(l), "Accept": "application/json", "Content-Type": "application/json", "User-Agent": "opendennik"})
    try:
        try:
            with urllib.request.build_opener(_NoRedirect).open(req, timeout=TIMEOUT) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers or {}), e.read()
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as e:
        raise BillingError(f"{NAMES[l['provider']]}: služba je nedostupná ({getattr(e, 'reason', e)})")


def fetch_file(url: str) -> bytes:
    """Súbor z podpísaného odkazu Doklado; kľúč sa k nemu neposiela."""
    if urllib.parse.urlparse(url).scheme != "https":
        raise BillingError("Doklado: odkaz na súbor nie je https")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "opendennik"}), timeout=TIMEOUT) as r:
            data = r.read(25 * 1024 * 1024 + 1)
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError):
        raise BillingError("Doklado: súbor sa nepodarilo stiahnuť")
    if len(data) > 25 * 1024 * 1024:
        raise BillingError("Doklado: súbor je väčší ako 25 MB")
    return data


def call(l: dict, method: str, path: str, params: dict | None = None, body: dict | None = None):
    name = NAMES[l["provider"]]
    status, hd, raw = request(l, method, path, params, body)
    if status in (401, 403):
        raise BillingError(f"{name}: prihlásenie bolo odmietnuté - skontroluj kľúč a oprávnenia", status)
    if status == 402:
        raise BillingError(f"{name}: účet klienta nemá predplatené API", status)
    if status == 429:
        raise BillingError(f"{name}: vyčerpaný počet požiadaviek - skús to neskôr", status)
    if status != 200:
        raise BillingError(f"{name}: služba vrátila chybu {status}", status)
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise _odd(l["provider"], "odpoveď nie je JSON")


def _odd(provider: str, what: str) -> BillingError:
    return BillingError(f"{NAMES[provider]}: program nerozumie odpovedi - {what}", None, UNKNOWN)


# ------------------------------------------------------------------ spoločné prevody
def _digits(s) -> str:
    return "".join(ch for ch in str(s or "") if ch.isdigit())


def _num(x) -> float:
    try:
        return float(str(x).replace(",", ".")) if x not in (None, "") else 0.0
    except ValueError:
        return 0.0


def _day(x) -> str | None:
    m = re.match(r"\d{4}-\d{2}-\d{2}", str(x or ""))
    return m.group(0) if m and m.group(0) > "1990" else None


def _country(x) -> str | None:
    s = str(x or "").strip()
    return s.upper() if len(s) == 2 else COUNTRY.get(s.lower())


def _category(rate: float, transfer: bool, payer: bool, partner: dict) -> tuple[str | None, str | None]:
    """Kategória DPH riadka a upozornenie. Nulová sadzba nehovorí prečo: podľa štátu odberateľa sa len navrhne kód, vždy s upozornením."""
    if rate:
        return "S", None
    if not payer:
        return "O", None
    if transfer:
        return "AE", None
    country = (partner.get("country") or (partner.get("ic_dph") or "SK")[:2]).upper()
    if country in EU:
        return "K", "faktúra do iného členského štátu bez DPH - over, či ide o tovar alebo službu a či má odberateľ platné IČ DPH"
    if country != "SK":
        return "G", "faktúra mimo EÚ bez DPH - over, či ide o vývoz tovaru alebo službu"
    return "E", "tuzemská faktúra s nulovou sadzbou - over dôvod (oslobodenie, prenos daňovej povinnosti)"


def _invoice(credit: bool, number, issued, due, tax_day, currency, me: dict, partner: dict, lines: list[dict], total: float, vat_total: float | None, vs, billing_ref=None, note=None, rates=None) -> dict:
    """Tvar ako peppol.parse. Dobropis má záporné sumy, nech ich služba posiela s akýmkoľvek znamienkom. Riadky, ktoré nedajú sumu faktúry, sa označia."""
    flags = []
    if credit and total > 0:
        total, vat_total = -total, None if vat_total is None else -abs(vat_total)
        lines = [{**ln, "base": -ln["base"], "vat": None if ln.get("vat") is None else -ln["vat"]} for ln in lines]
    rates = rates or {}
    if not rates:
        for ln in lines:
            r = rates.setdefault(ln["rate"], [0.0, 0.0])
            r[0] += ln["base"]
        rates = {k: [round(v[0], 2), round(v[0] * k / 100, 2)] for k, v in rates.items()}
    elif credit and sum(v[0] for v in rates.values()) > 0:
        rates = {k: [-v[0], -v[1]] for k, v in rates.items()}
    # zľava na úrovni dokladu alebo zaokrúhlenie: rozhodujú súčty podľa sadzieb zo služby, riadky sa nahradia jedným riadkom na sadzbu
    per = {}
    for ln in lines:
        per[ln["rate"]] = round(per.get(ln["rate"], 0) + ln["base"], 2)
    if any(abs(per.get(k, 0) - v[0]) > 0.02 for k, v in rates.items()) or set(per) - set(rates):
        first = lines[0] if lines else {"name": note or "Faktúra"}
        lines = [{**first, "qty": 1, "price": round(v[0], 2), "base": round(v[0], 2), "vat": round(v[1], 2), "rate": k,
                  "tax_category": next((x["tax_category"] for x in lines if x["rate"] == k), first.get("tax_category"))} for k, v in rates.items() if v[0] or v[1]]
        flags.append("riadky faktúry nedávajú jej základ dane (zľava na celú faktúru alebo zaokrúhlenie), návrh má jeden riadok na sadzbu DPH")
    net, vat = round(sum(v[0] for v in rates.values()), 2), round(sum(v[1] for v in rates.values()), 2)
    if vat_total is not None and abs(vat - vat_total) > 0.02:
        flags.append(f"DPH podľa sadzieb ({vat:.2f}) sa líši od DPH na faktúre ({vat_total:.2f})")
    if abs(net + vat - total) > 0.02:
        flags.append(f"základ a DPH ({net + vat:.2f}) nedávajú sumu faktúry ({total:.2f})")
    for f in dict.fromkeys(ln.pop("warn", None) for ln in lines):
        if f:
            flags.append(f)
    return {"type": "credit_note" if credit else "invoice", "type_code": "381" if credit else "380", "number": str(number or "").strip() or None, "date_issue": issued, "date_due": due or issued,
            "date_tax": tax_day or issued, "currency": (currency or "EUR").upper(), "note": note, "buyer_reference": None, "order": None, "billing_ref": billing_ref, "supplier": me, "customer": partner,
            "vs": _digits(vs)[-10:] or None, "iban": None, "total_net": net, "total_vat": vat, "total": round(total, 2), "doc_allowance": 0, "prepaid": 0, "lines": lines,
            "vat": [{"category": None, "rate": k, "base": round(v[0], 2), "vat": round(v[1], 2), "reason": None} for k, v in rates.items()], "source_flags": flags}


def _me(company: dict) -> dict:
    return {k: company.get(k) for k in ("name", "ico", "ic_dph", "street", "city", "zip")} | {"country": "SK", "peppol_id": None}


def _pages(provider: str, get, size: int, limit: int = 200):
    """Všetky strany zoznamu; rovnaká strana dvakrát alebo priveľa strán je chyba, nie koniec."""
    seen = None
    for n in range(limit):
        rows = get(n)
        if not isinstance(rows, list):
            raise _odd(provider, "v odpovedi chýba zoznam dokladov")
        yield from rows
        if len(rows) < size:
            return
        mark = json.dumps(rows[0], sort_keys=True, default=str)
        if mark == seen:
            raise _odd(provider, "stránkovanie sa opakuje")
        seen = mark
    raise _odd(provider, f"zoznam má viac ako {limit} strán")


# ------------------------------------------------------------------ SuperFaktúra
def _sf_check(l: dict, company: dict) -> str:
    r = call(l, "GET", "/users/getUserCompaniesData/1")
    rows = r.get("data") if isinstance(r, dict) else None
    rows = list(rows.values()) if isinstance(rows, dict) else rows
    if not isinstance(rows, list):
        raise _odd("superfaktura", "chýba zoznam firiem účtu")
    prof = [x.get("UserProfile") or {} for x in rows if isinstance(x, dict)]
    mine = [p for p in prof if (_digits(p.get("ico")) and _digits(p.get("ico")) == _digits(company.get("ico"))) or (_digits(p.get("dic")) and _digits(p.get("dic")) == _digits(company.get("dic")))]
    if not mine:
        raise BillingError("SuperFaktúra: na tomto účte nie je firma s IČO alebo DIČ tejto firmy - faktúry by patrili niekomu inému", 400)
    l["remote_company"] = l["remote_company"] or str(mine[0].get("id") or "") or None
    if l["remote_company"] and str(mine[0].get("id")) != l["remote_company"] and l["remote_company"] not in [str(p.get("id")) for p in mine]:
        raise BillingError("SuperFaktúra: zadané číslo firmy (company_id) patrí inej firme", 400)
    return str(mine[0].get("company_name") or "SuperFaktúra")[:200]


def _sf_partner(cl: dict) -> dict:
    iso = _country((cl.get("Country") or {}).get("iso") or cl.get("country"))
    return {"name": cl.get("name"), "ico": _digits(cl.get("ico")) or None, "dic": cl.get("dic") or None, "ic_dph": (cl.get("ic_dph") or "").replace(" ", "") or None, "country": iso,
            "street": cl.get("address") or None, "city": cl.get("city") or None, "zip": cl.get("zip") or None, "email": cl.get("email") or None, "peppol_id": None}


def sf_invoice(x: dict, company: dict) -> dict:
    inv, cl = x.get("Invoice"), x.get("ClientData") or x.get("Client") or {}
    if not isinstance(inv, dict) or not isinstance(x.get("InvoiceItem"), list) or "amount" not in inv:
        raise _odd("superfaktura", "faktúra nemá hlavičku alebo položky")
    partner, payer = _sf_partner(cl), bool(company.get("vat_payer"))
    credit, transfer = inv.get("type") == "cancel", str(inv.get("vat_transfer") or "0") == "1"
    lines = []
    for it in x["InvoiceItem"]:
        rate = _num(it.get("tax"))
        cat, warn = _category(rate, transfer, payer, partner)
        # item_price je suma riadka bez DPH po zľave položky (dokumentácia: quantity 1, unit_price 10, item_price 10)
        base = _num(it.get("item_price")) if it.get("item_price") not in (None, "") else _num(it.get("quantity")) * _num(it.get("unit_price"))
        lines.append({"name": it.get("name"), "description": it.get("description") or None, "qty": _num(it.get("quantity")) or 1, "price": _num(it.get("unit_price")), "base": round(base, 2),
                      "tax_category": cat, "rate": rate, "account_ref": None, "warn": warn})
    s = x.get("Summary") if isinstance(x.get("Summary"), dict) else {}
    bases, vats = s.get("vat_base_separate"), s.get("vat_separate")
    rates = {_num(k): [_num(v), _num((vats or {}).get(k))] for k, v in bases.items()} if isinstance(bases, dict) and bases else None
    net, vat = _num(inv.get("amount")), _num(inv.get("vat"))
    if transfer and rates:
        rates = {0.0: [sum(v[0] for v in rates.values()), 0.0]}
    out = _invoice(credit, inv.get("invoice_no_formatted"), _day(inv.get("created")), _day(inv.get("due")), _day(inv.get("delivery")), inv.get("invoice_currency"), _me(company), partner, lines,
                   round(net + vat, 2), vat, inv.get("variable") or inv.get("invoice_no_formatted"), None, inv.get("name"), rates)
    if inv.get("special_vat_scheme"):
        out["source_flags"].append("faktúra používa osobitný režim DPH - over základ dane")
    if _num(inv.get("deposit")):
        out["source_flags"].append(f"faktúra odpočítava zálohu {_num(inv.get('deposit')):.2f} - zúčtuj preddavok")
    return out


def sf_expense(x: dict, company: dict) -> dict:
    e, cl = x.get("Expense"), x.get("Client") or {}
    if not isinstance(e, dict) or "total" not in e:
        raise _odd("superfaktura", "náklad nemá hlavičku")
    cl = cl if isinstance(cl, dict) else {}
    rates = {_num(r.get("tax")): [_num(r.get("amount")), round(_num(r.get("total")) - _num(r.get("amount")), 2)] for r in x.get("ExpenseBasicRate") or [] if isinstance(r, dict)}
    lines = [{"name": e.get("name"), "description": e.get("comment") or None, "qty": 1, "price": v[0], "base": round(v[0], 2), "vat": v[1], "tax_category": "S" if k else "E", "rate": k, "account_ref": None} for k, v in rates.items()]
    if not lines:
        lines = [{"name": e.get("name"), "description": None, "qty": 1, "price": _num(e.get("amount")), "base": _num(e.get("amount")), "tax_category": "E", "rate": 0.0, "account_ref": None}]
    out = _invoice(False, e.get("document_number") or None, _day(e.get("created")), _day(e.get("due")), _day(e.get("delivery")) or _day(e.get("taxdate")), e.get("currency"), _sf_partner(cl), _me(company), lines,
                   _num(e.get("total")), None, e.get("variable"), None, e.get("name"), rates or None)
    if not cl.get("name"):
        out["source_flags"].append("náklad nemá v SuperFaktúre dodávateľa")
    return out


def sf_pdf(l: dict, inv_id, token) -> bytes:
    """PDF faktúry tak, ako ho dostal odberateľ."""
    status, _, raw = request(l, "GET", f"/slo/invoices/pdf/{_digits(inv_id)}/token:{urllib.parse.quote(str(token or ''), safe='')}")
    if status in (401, 402, 429):
        raise BillingError("SuperFaktúra: vyčerpaný počet požiadaviek - skús to neskôr" if status == 429 else "SuperFaktúra: prihlásenie bolo odmietnuté - skontroluj kľúč a oprávnenia", status)
    if status != 200 or raw[:4] != b"%PDF":
        raise BillingError("SuperFaktúra: PDF faktúry sa nepodarilo stiahnuť", status)
    return raw


def sf_list(l: dict, company: dict, since: str) -> list[dict]:
    out = []
    def rows(kind, size, typ=""):
        def get(n):
            r = call(l, "GET", f"/{kind}/index.json/listinfo:1/per_page:{size}/page:{n + 1}/sort:id/direction:ASC{typ}/modified:3/modified_since:{since}/modified_to:{dt.date.today() + dt.timedelta(days=1)}")
            return r.get("items") if isinstance(r, dict) else None
        return _pages("superfaktura", get, size)
    for x in rows("invoices", 100, "/type:" + urllib.parse.quote("regular|cancel", safe="")):
        inv = x.get("Invoice") or {}
        if inv.get("type") in ("regular", "cancel"):
            out.append({"id": f"i{inv.get('id')}", "version": str(inv.get("modified") or ""), "side": "issued", "make": lambda x=x: sf_invoice(x, company), "label": inv.get("invoice_no_formatted"),
                        "pdf": lambda i=inv.get("id"), t=inv.get("token"): sf_pdf(l, i, t)})
    if l.get("received"):
        for x in rows("expenses", 100):
            e = x.get("Expense") or {}
            out.append({"id": f"e{e.get('id')}", "version": str(e.get("modified") or ""), "side": "received", "make": lambda x=x: sf_expense(x, company), "label": e.get("document_number") or e.get("number")})
    return out


# ------------------------------------------------------------------ KROS Fakturácia
def _kros_check(l: dict, company: dict) -> str:
    call_status = request(l, "GET", "/api/auth/check")[0]
    if call_status != 200:
        raise BillingError("KROS Fakturácia: prihlásenie bolo odmietnuté - skontroluj token (Nastavenia firmy - API prepojenia)" if call_status in (401, 403)
                           else f"KROS Fakturácia: služba vrátila chybu {call_status}", call_status)
    r = call(l, "GET", "/api/invoices", {"Top": 1})
    rows = r.get("data") if isinstance(r, dict) else None
    if not isinstance(rows, list):
        raise _odd("kros", "v odpovedi chýba zoznam dokladov")
    if rows:
        _kros_owner(rows[0], company)
        return str(((rows[0].get("myCompany") or {}).get("address") or {}).get("businessName") or "KROS")[:200]
    return "zatiaľ bez faktúr"


def _kros_owner(x: dict, company: dict) -> None:
    me = x.get("myCompany") or {}
    theirs = {_digits(me.get(k)) for k in ("registrationId", "taxId", "vatId")} - {""}
    if theirs and not theirs & {_digits(company.get(k)) for k in ("ico", "dic", "ic_dph")}:
        raise BillingError("KROS Fakturácia: token patrí inej firme (podľa IČO a DIČ dodávateľa na faktúrach)", 400)


def kros_invoice(x: dict, company: dict) -> dict:
    prices, p = x.get("prices") or {}, x.get("partner") or {}
    dp = prices.get("documentPrices")
    if not isinstance(dp, dict) or "totalPriceInclVat" not in dp or not isinstance(x.get("items"), list):
        raise _odd("kros", "faktúra nemá sumy alebo položky")
    _kros_owner(x, company)
    a = p.get("address") or {}
    partner = {"name": a.get("businessName") or a.get("contactName"), "ico": _digits(p.get("registrationId")) or None, "dic": p.get("taxId") or None, "ic_dph": (p.get("vatId") or "").replace(" ", "") or None,
               "country": _country(a.get("country")) or ((p.get("vatId") or "")[:2].upper() or None), "street": a.get("street") or None, "city": a.get("city") or None, "zip": a.get("postCode") or None,
               "email": p.get("email") or None, "peppol_id": None}
    lines = []
    for it in x["items"]:
        ip = ((it.get("prices") or {}).get("documentPrices")) or {}
        if "totalPrice" not in ip:
            raise _odd("kros", "položka nemá sumu bez DPH")
        rate = _num(it.get("vatRate"))
        cat, warn = _category(rate, False, bool(company.get("vat_payer")), partner)
        lines.append({"name": it.get("name"), "description": it.get("description") or None, "qty": _num(it.get("amount")) or 1, "price": _num(ip.get("unitPrice")), "base": round(_num(ip["totalPrice"]), 2),
                      "tax_category": cat, "rate": rate, "account_ref": None, "warn": warn})
    rates = {}
    for v in x.get("vatBreakdowns") or []:
        r = rates.setdefault(_num(v.get("vatRate")), [0.0, 0.0])
        r[0] += _num(v.get("totalPrice")); r[1] += _num(v.get("vatTotalPrice"))
    out = _invoice(x.get("invoiceType") == 1, x.get("documentNumber"), _day(x.get("issueDate")), _day(x.get("dueDate")), _day(x.get("deliveryDate")), prices.get("currency"), _me(company), partner, lines,
                   _num(dp["totalPriceInclVat"]), _num(dp["vatTotalPrice"]) if "vatTotalPrice" in dp else None, x.get("variableSymbol") or x.get("documentNumber"),
                   x.get("creditedInvoiceNumber") or None, x.get("openingText"), rates or None)
    if x.get("ossTaxState"):
        out["source_flags"].append("faktúra je v režime OSS - over štát spotreby a kód DPH")
    if _num(x.get("advancePaymentDeduction") if not isinstance(x.get("advancePaymentDeduction"), dict) else 1):
        out["source_flags"].append("faktúra odpočítava zálohu - zúčtuj preddavok")
    return out


def kros_list(l: dict, company: dict, since: str) -> list[dict]:
    def get(n):
        if n:
            time.sleep(0.25)                    # najviac 10 volaní za sekundu a 300 za minútu
        r = call(l, "GET", "/api/invoices", {"LastModifiedTimestamp": since + "T00:00:00", "ExtendedFields": "Items,VatBreakdowns", "Top": 100, "Skip": n * 100})
        return r.get("data") if isinstance(r, dict) else None
    out = []
    for x in _pages("kros", get, 100):
        if x.get("invoiceType") in (0, 1, 3):       # 2 = výzva na platbu (zálohová faktúra): neúčtuje sa
            out.append({"id": str(x.get("id")), "version": str(x.get("lastModifiedTimestamp") or ""), "side": "issued", "make": lambda x=x: kros_invoice(x, company), "label": x.get("documentNumber")})
    return out


# ------------------------------------------------------------------ Doklado
def _dk_documents(l: dict, body: dict) -> list[dict]:
    """Všetky strany zoznamu dokladov (searchAfter). HTTP 200 samo úspech neznamená, rozhoduje success a code."""
    out, after, used = [], None, set()
    for _ in range(200):
        r = call(l, "POST", "/v2/documents", body={"data": {"organizationId": l["remote_company"], **body, **({"searchAfter": after} if after else {})}})
        code = r.get("code") if isinstance(r, dict) else None
        if code == "APP_NO_MORE_DATA":
            return out
        if code == "APP_ORGANIZATION_NOT_FOUND_CODE":
            raise BillingError("Doklado: kľúč nemá prístup k firme s týmto IČO", 400)
        if code == "APP_UNAUTHENTICATED":
            raise BillingError("Doklado: prihlásenie bolo odmietnuté - skontroluj kľúč a oprávnenia", 401)
        if code == "APP_MAX_EXPORT_LIMIT_EXCEEDED":
            raise BillingError("Doklado: vyčerpaný počet požiadaviek - skús to neskôr", 429)
        if not isinstance(r, dict) or not r.get("success") or not isinstance(r.get("data"), list):
            raise _odd("doklado", f"kód {re.sub(r'[^A-Z_]', '', str(code or '?'))[:40] or '?'}")
        out += r["data"]
        after = r.get("searchAfter")
        if not after or not r["data"]:
            return out
        if json.dumps(after) in used:
            raise _odd("doklado", "stránkovanie sa opakuje")
        used.add(json.dumps(after))
    raise _odd("doklado", "zoznam má viac ako 200 strán")


def _dk_check(l: dict, company: dict) -> str:
    today = dt.date.today()
    _dk_documents(l, {"dateFrom": f"{today}T00:00:00Z", "dateTo": f"{today}T23:59:59Z", "dateType": "create", "orderBy": "creation_date", "orderByDescending": False, "resourceTypes": ["invoice"]})
    return f"IČO {l['remote_company']}"


def doklado_file(l: dict, doc_id: str) -> tuple[str, bytes]:
    """Originál dokladu: najprv XML zo siete Peppol, inak primárna príloha (PDF, fotka)."""
    for path, extra in (("/v2/documents/invoice-attachments/get", {"documentId": doc_id, "attachmentType": "peppol_document"}), ("/v2/documents/attachments/get", {"documentIds": [doc_id]})):
        try:
            r = call(l, "POST", path, body={"data": {"organizationId": l["remote_company"], **extra}})
        except BillingError as e:
            if "peppol" in str(extra) and e.status not in (401, 402, 429):
                continue
            raise
        rows = r if isinstance(r, list) else r.get("data") if isinstance(r, dict) else None
        rows = [x for x in rows or [] if isinstance(x, dict) and x.get("downloadUrl")]
        hit = next((x for x in rows if x.get("fileType") == "primary"), rows[0] if rows else None)
        if hit:
            return re.sub(r"[^\w.\- ]", "_", str(hit.get("fileName") or f"doklado-{doc_id}"))[-100:], fetch_file(hit["downloadUrl"])
    raise BillingError("Doklado: doklad nemá prílohu", 404)


def doklado_list(l: dict, company: dict, since: str) -> list[dict]:
    rows = _dk_documents(l, {"dateFrom": f"{since}T00:00:00Z", "dateTo": f"{dt.date.today() + dt.timedelta(days=1)}T00:00:00Z", "dateType": "create", "orderBy": "creation_date",
                             "orderByDescending": False, "resourceTypes": ["receipt", "invoice"] if l.get("received") else ["invoice"], "resourceSubType": None if l.get("received") else ["issued_invoice"]})
    issued = lambda x: "issued" in str(x.get("subType") or x.get("type") or "").lower()
    out = []
    for x in rows:
        if not x.get("documentId"):
            raise _odd("doklado", "doklad nemá identifikátor")
        if not l.get("received") and not issued(x) and x.get("subType"):
            pass                                # podtyp sa medzi verziami volá rôzne; o smere rozhodne prečítaný súbor
        out.append({"id": str(x["documentId"]), "version": "", "side": "issued" if issued(x) else "received", "file": lambda i=str(x["documentId"]): doklado_file(l, i), "label": x.get("invoiceNumber") or x.get("receiptUID"),
                    "total": x.get("totalPrice")})
    return out


CHECK = {"superfaktura": _sf_check, "kros": _kros_check, "doklado": _dk_check}
LIST = {"superfaktura": sf_list, "kros": kros_list, "doklado": doklado_list}


def since(l: dict, first: str) -> str:
    """Od ktorého dňa sa pýtať: 14 dní pred posledným prevzatím, pri prvom od zadaného dňa."""
    if l.get("last_pull"):
        return (dt.date.fromisoformat(l["last_pull"][:10]) - dt.timedelta(days=14)).isoformat()
    return first
