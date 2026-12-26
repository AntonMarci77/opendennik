"""Účty správcu dane: jeden osobný účet daňovníka (OÚD) a predčíslie podľa druhu dane.

Číslo účtu = predčíslie (druh dane) - základné číslo účtu daňovníka (OÚD) / 8180 (Štátna pokladnica); IBAN z neho treba
vytvoriť. Predčíslia sú v parametri oud.predcislia (zdroj: financnasprava.sk, Platenie daní).
"""
from __future__ import annotations

import datetime as dt
import re

from . import db

BANK = "8180"           # Štátna pokladnica, BIC SPSRSKBA


def _mod11(number: str, weights: tuple) -> bool:
    return sum(int(d) * w for d, w in zip(number, weights)) % 11 == 0


def oud_clean(value: str | None) -> str:
    """Prijme OÚD, číslo účtu 500240-8000000007/8180 aj IBAN a vráti základné číslo účtu (10 číslic)."""
    s = re.sub(r"\s", "", value or "").upper()
    if s.startswith("SK") and len(s) == 24:
        return s[-10:]
    m = re.search(r"(\d{10})(/8180)?$", s)
    return m.group(1) if m else s


def oud_ok(oud: str | None) -> bool:
    """Základné číslo účtu: 10 číslic s kontrolou modulo 11 (váhy slovenských čísel účtov)."""
    return bool(oud) and bool(re.fullmatch(r"\d{10}", oud)) and _mod11(oud, (6, 3, 7, 9, 10, 5, 8, 4, 2, 1))


def iban(prefix: str, oud: str) -> str:
    bban = f"{BANK}{int(prefix):06d}{oud}"
    return f"SK{98 - int(bban + '282000') % 97:02d}{bban}"


def prefixes(on_date: str | None = None) -> dict:
    return db.param("oud.predcislia", on_date or dt.date.today().isoformat(), {})


def tax_iban(company: dict, tax: str = "dph", on_date: str | None = None) -> str:
    """IBAN účtu pre daný druh dane; prázdny reťazec, ak firma nemá platné OÚD (starší údaj tax_iban sa použije len pre DPH)."""
    oud = oud_clean(company.get("oud"))
    p = prefixes(on_date).get(tax)
    if oud_ok(oud) and p:
        return iban(p[0], oud)
    return (company.get("tax_iban") or "") if tax == "dph" else ""


def accounts(company: dict) -> list[dict]:
    oud = oud_clean(company.get("oud"))
    ok = oud_ok(oud)
    return [{"tax": k, "name": v[1], "prefix": v[0], "account": f"{v[0]}-{oud}/{BANK}" if ok else "", "iban": iban(v[0], oud) if ok else ""}
            for k, v in prefixes().items()]
