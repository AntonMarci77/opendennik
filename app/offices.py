"""Účtovná kancelária firmy (companies.office): kancelária, ktorá má s klientom zmluvu a fakturuje mu - nie ten, kto účtovníctvo robí.
Podľa nej sa sčítava čítanie dokladov modelom (engine.usage), počet firiem k 31. 12. a zapína meranie času práce (activity). Pole je voľný
text a všetko sa porovnáva písmeno po písmene, preto má každá kancelária v programe jeden tvar názvu:
- názov, ktorý sa od už používaného líši len medzerami, interpunkciou alebo veľkosťou písmen, sa uloží v už používanom tvare (canonical);
- nový tvar pre všetky firmy naraz robí správca premenovaním (rename), nie prepisovaním firmy po firme;
- kanceláriu si volí ten, kto firmu zakladá; neskôr ju mení len správca (main.company_update)."""
from __future__ import annotations

import re

from . import db


def clean(name) -> str:
    return " ".join(str(name or "").split())


def fold(name) -> str:
    """Tvar na porovnanie: bez medzier a interpunkcie, malými písmenami."""
    return re.sub(r"\W", "", str(name or "")).lower()


def listing() -> list[dict]:
    return [{"office": r["office"], "companies": r["n"]}
            for r in db.q("SELECT office, count(*) AS n FROM companies WHERE office IS NOT NULL AND office<>'' GROUP BY office ORDER BY office")]


def canonical(name) -> str | None:
    """Názov tak, ako sa uloží: prázdny = bez kancelárie; inak tvar, ktorý už program používa (pri viacerých ten s najviac firmami), alebo zadaný."""
    c = clean(name)
    if not c:
        return None
    same = sorted((o for o in listing() if fold(o["office"]) == fold(c) and fold(c)), key=lambda o: (-o["companies"], o["office"] != c))
    return same[0]["office"] if same else c


def rename(old: str, new: str, by: str) -> dict:
    """Nový názov alebo nový tvar názvu kancelárie pri všetkých jej firmách (aj zmazaných, kvôli súčtom čítania) a v prepínači merania času."""
    from . import activity
    old, new = clean(old), clean(new)
    have = listing()
    mine = sorted((o["office"] for o in have if o["office"] == old or (fold(old) and fold(o["office"]) == fold(old))), key=lambda o: o != old)
    if not old or not mine:
        raise ValueError("Takú účtovnú kanceláriu nemá žiadna firma")
    if not new:
        raise ValueError("Kancelária potrebuje názov")
    other = next((o["office"] for o in have if o["office"] not in mine and fold(o["office"]) == fold(new)), None)
    if other:
        raise ValueError(f"Kancelária {other} už v programe je - firmu do nej preraď v Nastaveniach firmy")
    n = 0
    for o in mine:
        if o != new:
            n += db.one("SELECT count(*) AS n FROM companies WHERE office=?", (o,))["n"]
            db.run("UPDATE companies SET office=? WHERE office=?", (new, o))
            db.run("UPDATE deleted_companies SET office=? WHERE office=?", (new, o))
    activity.rename(mine, new)
    if n:
        db.audit(by, None, "update", "office", None, {"name": [old, new], "companies": n})
    return {"office": new, "companies": db.one("SELECT count(*) AS n FROM companies WHERE office=?", (new,))["n"], "changed": n}
