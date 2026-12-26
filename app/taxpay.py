"""Príkaz na úhradu ľubovoľnej dane spravovanej daňovým úradom: účet podľa druhu dane (predčíslie-OÚD/8180), variabilný symbol
podľa prílohy č. 1 vyhlášky MF SR č. 378/2011 Z. z. (druh platby + obdobie) a pri dani vyberanej zrážkou výpočet dane zo sumy
pred zrazením alebo po zrazení (§ 43 ods. 1 ZDP, zaokrúhlenie podľa § 47 ZDP - matematicky na centy).
"""
from __future__ import annotations

import calendar
import datetime as dt
from decimal import ROUND_HALF_UP, Decimal

from . import taxacct

KINDS = {"1100": "preddavok na daň (a DPH na úhradu)", "1700": "daň na úhradu okrem DPH", "8100": "iná platba dane"}
PERIODS = {"M": "mesiac", "Q": "štvrťrok", "P": "polrok", "Y": "rok - vyúčtovanie z priznania alebo hlásenia", "A": "rok - preddavky (trvalý príkaz)", "N": "bez obdobia"}
# sadzby dane vyberanej zrážkou podľa § 43 ods. 1 zákona č. 595/2003 Z. z., znenie účinné 31. 12. 2026; novela 243/2026 účinná od 1. 1. 2027 § 43 nemení
RATES = [{"rate": 7, "text": "7 % - § 43 ods. 1 písm. a): príjmy podľa ods. 3 písm. r) a s), najmä podiely na zisku fyzickej osobe"},
         {"rate": 19, "text": "19 % - § 43 ods. 1 písm. b): ostatné príjmy podľa ods. 2 a 3 (licencie, autorské honoráre, úroky ...)"},
         {"rate": 35, "text": "35 % - § 43 ods. 1 písm. c): daňovník nespolupracujúceho štátu"},
         {"rate": 13, "text": "13 % - § 43 ods. 1 písm. d): výnosy zo štátnych dlhopisov podľa ods. 3 písm. v)"}]
C = Decimal("0.01")


def _r(x) -> Decimal:
    return Decimal(str(x)).quantize(C, rounding=ROUND_HALF_UP)


def vs(kind: str, period: str, value: int | None, year: int | None) -> str:
    if kind not in KINDS:
        raise ValueError("Druh platby musí byť 1100, 1700 alebo 8100")
    if period == "N":
        return kind + "000000"
    if not year or not 2000 <= int(year) <= 2100:
        raise ValueError("Chýba rok obdobia")
    v = int(value or 0)
    lim = {"M": 12, "Q": 4, "P": 2}
    if period in lim and not 1 <= v <= lim[period]:
        raise ValueError(f"Obdobie ({PERIODS[period]}) musí byť 1 až {lim[period]}")
    code = {"M": f"{v:02d}", "Q": f"4{v}", "P": f"2{v}", "Y": "99", "A": "00"}.get(period)
    if code is None:
        raise ValueError("Neznámy typ obdobia")
    return f"{kind}{code}{int(year)}"


def withholding(amount: float, rate: float, basis: str) -> dict:
    """Daň vyberaná zrážkou: basis = gross (suma pred zrazením), net (vyplatená suma po zrazení) alebo tax (daň je zadaná priamo)."""
    a, r = Decimal(str(amount)), Decimal(str(rate)) / 100
    if basis == "tax":
        return {"gross": None, "tax": float(_r(a)), "net": None, "note": ""}
    if not 0 < r < 1:
        raise ValueError("Sadzba dane musí byť medzi 0 a 100 %")
    gross = _r(a) if basis == "gross" else _r(a / (1 - r))
    tax = _r(gross * r)
    net = gross - tax
    note = ""
    if basis == "net" and net != _r(a):
        note = f"Zo zaokrúhlenia vychádza vyplatená suma {net:.2f}, nie {float(_r(a)):.2f} - skontroluj sumu pred zrazením."
    return {"gross": float(gross), "tax": float(tax), "net": float(net), "note": note}


def order(company: dict, q: dict) -> dict:
    """Údaje príkazu: {payment, calc, title, summary}. q: tax, kind, period, value, year, amount, basis, rate, due."""
    from .ledger import to_num
    from .vat import due_date, shift_to_workday
    tax = q.get("tax") or "zrazka"
    names = taxacct.prefixes()
    if tax not in names:
        raise ValueError("Neznámy druh dane")
    period, year, value = q.get("period") or "M", q.get("year"), q.get("value")
    symbol = vs(q.get("kind") or "1700", period, value, year)
    calc = withholding(to_num(q.get("amount")), to_num(q.get("rate")) or 19.0, q.get("basis") or "tax")     # 901,60 aj 1 234,50
    if calc["tax"] <= 0:
        raise ValueError("Suma dane musí byť kladná")
    due = q.get("due")
    if not due and tax == "zrazka" and period == "M":      # § 43 ods. 11: do 15. dňa mesiaca za predchádzajúci kalendárny mesiac
        y, m = (int(year), int(value) + 1) if int(value) < 12 else (int(year) + 1, 1)
        due = shift_to_workday(dt.date(y, m, 15)).isoformat()
    if not due and tax == "dph" and period in ("M", "Q") and value:      # splatnosť DPH za obdobie počíta modul DPH (parameter dph.splatnost_dni)
        due = due_date(f"{int(year)}-{int(value):02d}" if period == "M" else f"{int(year)}-Q{int(value)}")
    if not due:
        raise ValueError("Chýba dátum splatnosti")
    dt.date.fromisoformat(due)
    iban = taxacct.tax_iban(company, tax, due)
    if not iban:
        raise ValueError("Firma nemá vyplnené OÚD - účet správcu dane sa nedá zložiť (Nastavenia)")
    label = {"M": f"{int(value or 0):02d}/{year}", "Q": f"{value}. štvrťrok {year}", "P": f"{value}. polrok {year}", "Y": f"rok {year}", "A": f"rok {year}", "N": ""}[period]
    n = lambda v: f"{v:,.2f}".replace(",", " ").replace(".", ",") + " EUR"
    summary = [("Druh platby", f"{q.get('kind') or '1700'} - {KINDS[q.get('kind') or '1700']}")]
    if calc["gross"] is not None:
        summary += [("Suma pred zrazením dane", n(calc["gross"])), (f"Daň {to_num(q.get('rate')) or 19.0:g} %", n(calc["tax"])), ("Suma po zrazení dane", n(calc["net"]))]
    return {"payment": {"prijemca": "Finančné riaditeľstvo Slovenskej republiky", "iban": iban, "vs": symbol, "suma": calc["tax"], "splatnost": due},
            "calc": calc, "tax_name": names[tax][1], "prefix": names[tax][0], "title": f"Úhrada dane: {names[tax][1]}" + (f" za {label}" if label else ""),
            "summary": summary, "label": label}
