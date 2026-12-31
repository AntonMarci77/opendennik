"""Nevyjasnené riadky z výpisov: 378.999 (peniaze odišli) a 379.999 (peniaze prišli) namiesto účtu 395.

395 nemá riadok v súvahe, takže zostatok na ňom ju rozhodí; 378 a 379 riadok majú. Čísla účtov sú rovnaké v každej firme a účet vznikne
pri prvom použití. Riadok má vlastný symbol (číslo dokladu / poradie), aby sa riadky jedného výpisu v saldokonte nezliali; VS banky je v bank_vs.

Život riadka: v návrhu výpisu sa účet mení priamo. Po zaúčtovaní sa riadok neprepisuje - vyjasní ho interný doklad, ktorého riadok naň ukazuje
(entries.clears_id). Oprava účtovného zápisu potrebuje účtovný doklad: § 34 ods. 3 zákona č. 431/2002 Z. z.
(https://static.slov-lex.sk/static/SK/ZZ/2002/431/20270101.html#paragraf-34). Či je riadok vyjasnený, sa neukladá: vyplýva to zo zaúčtovaných
riadkov, ktoré naň ukazujú, takže po zrušení interného dokladu je riadok sám znova otvorený.
"""
from __future__ import annotations

import datetime as dt
import json
import re

from . import db, ledger, providers
from .ledger import UNCLEAR, UNCLEAR_IN, UNCLEAR_OUT, r2

# riadok, ktorý nevyjasnenú položku založil (peniaze odišli na 378.999, prišli na 379.999) a sám nič nevyjasňuje
OPENS = f"((e.md='{UNCLEAR_OUT}' OR e.d='{UNCLEAR_IN}') AND e.clears_id IS NULL AND coalesce(x.source, '')<>'uzavierka')"
# koľko z neho už vyjasnili zaúčtované riadky (interný doklad, vrátenie peňazí na výpise)
CLEARED = f"""(SELECT coalesce(sum(c.amount), 0) FROM entries c WHERE c.clears_id=e.id AND c.status='posted'
               AND (CASE WHEN e.md='{UNCLEAR_OUT}' THEN c.d='{UNCLEAR_OUT}' ELSE c.md='{UNCLEAR_IN}' END))"""
COSTS_NO_DOC = "548"        # doklad nikdy nepríde: ostatné náklady na hospodársku činnosť, celá suma pripočítateľná
_sk = lambda d: ".".join(reversed(d.split("-")))
_eur = lambda x: f"{x:,.2f}".replace(",", " ").replace(".", ",")
GENERIC = {"obchodna", "obchodny", "spolocnost", "firma", "slovak", "slovakia", "slovenska", "slovensko", "bratislava", "kosice", "platba", "group", "holding", "trade", "service", "services"}
_num = lambda s: re.sub(r"\D", "", str(s or "")).lstrip("0")


def account(credit: bool) -> str:
    return UNCLEAR_IN if credit else UNCLEAR_OUT


def opens(e: dict) -> bool:
    return (e.get("md") == UNCLEAR_OUT or e.get("d") == UNCLEAR_IN) and not e.get("clears_id")


def touches(e: dict) -> bool:
    return e.get("md") in UNCLEAR or e.get("d") in UNCLEAR


def symbol(company_id: int, doc_id: int | None, eid: int) -> str:
    """Vlastný symbol nevyjasneného riadka: číslo dokladu / poradie riadka v doklade, vo firme jedinečný."""
    d = db.one("SELECT number FROM documents WHERE id=?", (doc_id,)) if doc_id else None
    n = db.one("SELECT count(*) AS n FROM entries WHERE doc_id=? AND id<=?", (doc_id, eid))["n"] if d else eid
    base = (d and d["number"]) or "NV"
    while db.one("SELECT 1 AS x FROM entries WHERE company_id=? AND ref=? AND id<>? AND (md=? OR d=?) AND clears_id IS NULL LIMIT 1", (company_id, f"{base}/{n}", eid, UNCLEAR_OUT, UNCLEAR_IN)):
        n += 1
    return f"{base}/{n}"


def is_symbol(ref) -> bool:
    return bool(re.search(r"/\d+$", str(ref or "")))


def settle_symbol(company_id: int, eid: int, before: dict | None = None) -> None:
    """Po zápise alebo zmene riadka: nevyjasnený riadok dostane vlastný symbol a VS banky si odloží; riadok, ktorý prestal byť nevyjasnený,
    dostane VS naspäť, ak mu ho nikto nedal iný."""
    e = db.one("SELECT id, doc_id, md, d, ref, ref_d, bank_vs, clears_id FROM entries WHERE id=?", (eid,))
    if opens(e):
        if before and opens(before) and e["ref"] == before["ref"] and e["ref"]:
            return
        vs = e["ref"] if e["ref"] and not is_symbol(e["ref"]) else e["bank_vs"]
        keep = before["ref"] if before and opens(before) and before["ref"] else symbol(company_id, e["doc_id"], eid)
        db.run("UPDATE entries SET ref=?, bank_vs=? WHERE id=?", (keep, vs, eid))
    elif before and opens(before) and e["ref"] and e["ref"] == before["ref"] and not e["clears_id"]:
        db.run("UPDATE entries SET ref=? WHERE id=?", (e["bank_vs"], eid))


def row(company_id: int, eid: int) -> dict | None:
    return next(iter(rows(company_id, "e.id=?", (eid,), False)), None)


def rows(company_id: int, where: str = "", args: tuple = (), only_open: bool = True) -> list[dict]:
    """Nevyjasnené riadky firmy aj s tým, koľko z nich ostáva (left) a ktorý doklad ich vyjasnil alebo navrhuje vyjasniť."""
    got = db.q(f"""SELECT e.*, x.number AS doc_number, x.kind AS doc_kind, x.status AS doc_status, p.name AS partner, {CLEARED} AS cleared
                   FROM entries e LEFT JOIN documents x ON x.id=e.doc_id LEFT JOIN partners p ON p.id=e.partner_id
                   WHERE e.company_id=? AND {OPENS} {'AND ' + where if where else ''} ORDER BY e.date, e.id""", (company_id, *args))
    out = []
    for r in got:
        r["left"] = r2(r["amount"] - r["cleared"])
        if only_open and abs(r["left"]) < 0.005:
            continue
        r["out"] = r["md"] == UNCLEAR_OUT
        out.append(r)
    ids = [r["id"] for r in out]
    by: dict[int, list] = {}
    for i in range(0, len(ids), 400):
        part = ids[i:i + 400]
        for c in db.q(f"""SELECT c.clears_id, c.amount, x.id AS doc_id, x.number, x.status FROM entries c JOIN documents x ON x.id=c.doc_id
                          WHERE c.clears_id IN ({','.join('?' * len(part))}) ORDER BY c.id""", part):
            by.setdefault(c["clears_id"], []).append(c)
    for r in out:
        cs = by.get(r["id"], [])
        r["cleared_by"] = [{"doc_id": c["doc_id"], "number": c["number"]} for c in cs if c["status"] == "posted"]
        r["proposal"] = next(({"doc_id": c["doc_id"], "number": c["number"]} for c in cs if c["status"] != "posted"), None)
    return out


def mark(company_id: int, got: list[dict]) -> None:
    """Riadky denníka: nevyjasnený riadok dostane unclear, left, cleared_by a proposal (značka „na overenie“ a odkaz na interný doklad)."""
    ids = [e["id"] for e in got if opens(e)]
    info: dict[int, dict] = {}
    for i in range(0, len(ids), 400):
        part = ids[i:i + 400]
        info.update({r["id"]: r for r in rows(company_id, f"e.id IN ({','.join('?' * len(part))})", tuple(part), False)})
    for e in got:
        r = info.get(e["id"])
        if r:
            e.update(unclear=abs(r["left"]) >= 0.005, left=r["left"], cleared_by=r["cleared_by"], proposal=r["proposal"])


def counts(company_id: int) -> dict:
    """Moje firmy: počet a súčet otvorených nevyjasnených riadkov, zaúčtovaných aj v návrhoch."""
    r = db.one(f"""SELECT count(*) AS n, coalesce(sum(amount - done), 0) AS s FROM
                   (SELECT e.amount AS amount, {CLEARED} AS done FROM entries e LEFT JOIN documents x ON x.id=e.doc_id
                    WHERE e.company_id=? AND e.md='{UNCLEAR_OUT}' AND {OPENS}
                    UNION ALL SELECT e.amount, {CLEARED} FROM entries e LEFT JOIN documents x ON x.id=e.doc_id
                    WHERE e.company_id=? AND e.d='{UNCLEAR_IN}' AND e.md<>'{UNCLEAR_OUT}' AND {OPENS}) WHERE abs(amount - done) >= 0.005""", (company_id, company_id))
    return {"n": r["n"], "s": r2(r["s"])}


# ---------------------------------------------------------------- položky, s ktorými sa riadok dá spárovať

def items(company_id: int) -> list[dict]:
    """Otvorené položky saldokonta a neuhradené zálohové faktúry, ktoré môže riadok uhradiť. out=True: záväzok (peniaze odišli)."""
    out = [{"account": i["account"], "partner_id": i["partner_id"], "partner": i["partner"], "ref": i["ref"], "doc_id": i["doc_id"], "doc_number": i["doc_number"],
            "balance": abs(i["balance"]), "date": i["date"], "out": i["balance"] < 0, "ext_number": i.get("ext_number")}
           for i in ledger.open_items(company_id) if i["doc_number"] and i["ref"] and not i.get("unclear") and not i.get("gateway")]
    from . import invoicing
    for z in db.q("SELECT d.*, p.name AS partner FROM documents d LEFT JOIN partners p ON p.id=d.partner_id WHERE d.company_id=? AND d.kind IN ('ZV','ZP') AND d.status='posted'", (company_id,)):
        paid = (invoicing.advance_paid if z["kind"] == "ZV" else invoicing.received_paid)(company_id, z["vs"], z["partner_id"])
        if r2((z["total"] or 0) - paid) >= 0.005 and z["vs"] and (z["currency"] or "EUR") == "EUR":
            out.append({"account": "324" if z["kind"] == "ZV" else "314", "partner_id": z["partner_id"], "partner": z["partner"], "ref": z["vs"], "doc_id": z["id"],
                        "doc_number": z["number"], "balance": r2(z["total"] - paid), "date": z["date_issue"], "out": z["kind"] == "ZP", "ext_number": z["ext_number"]})
    return out


def _signs(e: dict, i: dict) -> list[str]:
    """Čo hovorí pre to, že riadok uhrádza položku: VS, číslo faktúry v texte, názov partnera."""
    from . import reader
    text = str(e.get("text") or "")
    long = [n for n in {_num(i["ref"]), _num(i.get("ext_number"))} if len(n) >= 4]
    seen = {_num(x) for x in re.findall(r"\d[\d/-]{3,}", text)}
    out = []
    if e.get("bank_vs") and _num(e["bank_vs"]) and _num(e["bank_vs"]) == _num(i["ref"]):
        out.append("VS")
    if any(n in seen for n in long):
        out.append("číslo faktúry v texte")
    word = next((w for w in (reader._core(i["partner"]) or "").split() if len(w) >= 4), None)          # obchodník z platby kartou: „LIDL 0123 BRATISLAVA“
    if i["partner"] and (word and word not in GENERIC and f" {word} " in f" {reader._core(text)} " or reader.same_party_name(i["partner"], text.split(" - ")[0]) or e.get("partner_id") and e["partner_id"] == i["partner_id"]):
        out.append("partner")
    return out


class Index:
    """Položky podľa sumy, čísel a partnera: pri výpise s tisíc riadkami sa pri každom nepozerajú všetky."""
    def __init__(self, its: list[dict]):
        self.sum, self.num, self.partner = {}, {}, {}
        for i in its:
            self.sum.setdefault(round(abs(i["balance"]) * 100), []).append(i)
            for n in {_num(i["ref"]), _num(i.get("ext_number"))} - {""}:
                self.num.setdefault(n, []).append(i)
            if i["partner_id"]:
                self.partner.setdefault(i["partner_id"], []).append(i)

    def near(self, e: dict, amount: float) -> list[dict]:
        nums = {_num(x) for x in re.findall(r"\d[\d/-]{3,}", str(e.get("text") or ""))} | {_num(e.get("bank_vs"))}
        got = [*self.sum.get(round(amount * 100), ()), *(i for n in nums for i in self.num.get(n, ())), *(self.partner.get(e.get("partner_id"), ()) if e.get("partner_id") else ())]
        return list({id(i): i for i in got}.values())


def candidates(e: dict, its: Index, returns: list[dict] = (), limit: int = 6) -> list[dict]:
    """Položky na ponúknutie pri riadku: najprv s rovnakou sumou, potom podľa VS, čísla v texte a partnera. returns = otvorené nevyjasnené
    riadky opačného smeru s tou istou sumou (vrátený nákup kartou, vrátená platba)."""
    amount, out = e.get("left") or e["amount"], []
    want = e["md"] in (UNCLEAR_OUT, "395")
    for i in its.near(e, amount):
        if i["out"] != want:
            continue
        same, signs = abs(i["balance"] - amount) < 0.005, _signs(e, i)
        if same or signs:
            out.append((not same, -len(signs), i["date"] or "", {**{k: i[k] for k in ("account", "partner_id", "partner", "ref", "doc_id", "doc_number", "balance", "date")}, "signs": signs, "same": same}))
    out.sort(key=lambda x: x[:3])
    back = [{"account": UNCLEAR_IN if want else UNCLEAR_OUT, "partner_id": None, "partner": o["text"], "ref": o["ref"], "doc_id": o["doc_id"], "doc_number": o["ref"],
             "balance": o["left"], "date": o["date"], "clears_id": o["id"], "signs": [], "same": True}
            for o in returns if touches(e) and o["out"] != want and o["id"] != e.get("id") and o["status"] == "posted" and abs(o["left"] - amount) < 0.005 and o["date"] <= e["date"]]
    return (back + [x[3] for x in out])[:limit]


# ---------------------------------------------------------------- vyjasnenie interným dokladom

def clear_date(company_id: int, day: str) -> str:
    """Dátum účtovného prípadu interného dokladu: deň riadka banky, ak je to obdobie otvorené, inak prvý otvorený deň - nikdy po 31. 12.
    roka riadka, kým ten rok nie je uzavretý."""
    lock = (db.one("SELECT locked_until FROM companies WHERE id=?", (company_id,)) or {}).get("locked_until") or ""
    closed = (db.one("SELECT max(date_tax) AS d FROM documents WHERE company_id=? AND kind='UZ'", (company_id,)) or {})["d"] or ""
    limit = max(lock, closed)
    if day > limit:
        return day
    first = (dt.date.fromisoformat(limit) + dt.timedelta(days=1)).isoformat()
    if first[:4] != day[:4] and closed < f"{day[:4]}-12-31":
        raise ValueError(f"Rok {day[:4]} nie je uzavretý, ale je celý zamknutý do {_sk(lock)} - interný doklad k riadku z {_sk(day)} patrí do toho roka. Posuň zámok obdobia (Nastavenia, Zamknuté do), alebo zvoľ dátum")
    return first


def _line(company_id: int, r: dict, pick: dict, day: str) -> dict:
    acct = ledger.plain(str(pick.get("account") or "").strip())
    if not acct:
        raise ValueError(f"Riadok {r['ref']}: vyber položku alebo účet")
    if acct in UNCLEAR:
        raise ValueError(f"Riadok {r['ref']}: účet {acct} je účet nevyjasnených riadkov - vyber položku alebo iný účet")
    if ledger.synth(acct) in ("211", "221"):
        raise ValueError(f"Riadok {r['ref']}: peňažný účet {acct} mení len výpis alebo pokladničný doklad - prevod medzi vlastnými účtami je 261")
    if ledger.synth(acct) == "343":
        raise ValueError(f"Riadok {r['ref']}: DPH patrí na faktúru, nie do interného dokladu, ktorý vyjasňuje platbu")
    partner, ref = pick.get("partner_id") or None, str(pick.get("ref") or "").strip() or None
    if ledger.synth(acct) in ledger.SALDO_ACCOUNTS and not ledger.no_party(acct, providers.BY_ACCOUNT) and not (partner and ref):
        raise ValueError(f"Riadok {r['ref']}: na účte {acct} treba vybrať položku saldokonta (partner a VS), nie len účet")
    if partner and not db.one("SELECT 1 AS x FROM partners WHERE id=? AND company_id=?", (partner, company_id)):
        raise ValueError("Partner neexistuje")
    e = {"date": day, "amount": r["left"], "partner_id": partner, "center_id": r["center_id"], "project_id": r["project_id"], "clears_id": r["id"],
         "text": f"Vyjasnenie {r['ref']} z {_sk(r['date'])}: {r['text'] or ''}".strip()[:200]}
    if r["currency"] and r["fc_amount"] and r["left"] == r2(r["amount"]):      # devízový výpis: položka v tej istej mene, eurá podľa riadka banky
        e.update(currency=r["currency"], fc_amount=r["fc_amount"], fx_rate=r["fx_rate"])
    if r["out"]:
        e.update(md=acct, d=UNCLEAR_OUT, ref=ref, ref_d=r["ref"])
    else:
        e.update(md=UNCLEAR_IN, d=acct, ref=r["ref"], ref_d=ref)
    if pick.get("nontax"):
        if not r["out"] or acct[:1] != "5":
            raise ValueError("Nedaňový náklad sa dá zvoliť len pri výdavku a na účte nákladov")
        e["pp"] = r["left"]
        e["dppo_note"] = "výdavok bez dokladu"
    return e


def clear(company_id: int, picks: list[dict], actor: str, post: bool = True, date: str | None = None, auto: dict | None = None) -> int:
    """Jeden interný doklad, ktorý vyjasní jeden alebo viac zaúčtovaných riadkov. picks: [{id, account, partner_id, ref, nontax}].
    Vystavený dnes, účtovaný ku dňu riadka banky (clear_date); každý riadok má svoj deň. Bez DPH. Pôvodný riadok sa nemení."""
    if not picks:
        raise ValueError("Nie je vybraný žiadny riadok na vyjasnenie")
    if len({p.get("id") for p in picks}) != len(picks):
        raise ValueError("Ten istý riadok je vo výbere dvakrát")
    lines, src = [], []
    for p in picks:
        r = row(company_id, int(p.get("id") or 0))
        if not r:
            raise ValueError("Riadok na vyjasnenie neexistuje")
        if r["status"] != "posted":
            raise ValueError(f"Riadok {r['ref']} ešte nie je zaúčtovaný - účet mu zmeň priamo na výpise {r['doc_number']}")
        if abs(r["left"]) < 0.005:
            raise ValueError(f"Riadok {r['ref']} už je vyjasnený dokladom {', '.join(c['number'] for c in r['cleared_by'])}")
        if r["proposal"] and not auto:          # návrh programu na ten istý riadok nahradí rozhodnutie účtovníka, návrh človeka nie
            if not drop_proposal(company_id, r["proposal"]["doc_id"], r["id"], actor):
                raise ValueError(f"Riadok {r['ref']} už má návrh vyjasnenia {r['proposal']['number']} - schváľ ho alebo zmaž")
        day = ledger.iso_day(date, "Dátum účtovného prípadu") if date else clear_date(company_id, r["date"])
        if day < r["date"]:
            raise ValueError(f"Dátum účtovného prípadu nemôže byť pred dňom riadka {r['ref']} ({_sk(r['date'])})")
        lines.append(_line(company_id, r, p, day))
        src.append({"entry_id": r["id"], "ref": r["ref"], "doc_id": r["doc_id"], "number": r["doc_number"]})
    nums = list(dict.fromkeys(s["number"] or "" for s in src))
    did = ledger.create_document(company_id, {
        "kind": "ID", "date_issue": dt.date.today().isoformat(), "date_tax": max(x["date"] for x in lines), "source": "clear", "status": "proposed",
        "total": r2(sum(x["amount"] for x in lines)), "text": ("Vyjasnenie platby " if len(src) == 1 else f"Vyjasnenie platieb ({len(src)}) ") + (src[0]["ref"] if len(src) == 1 else ", ".join(nums)[:120]),
        "ai_note": (auto or {}).get("note"), "ai_conf": (auto or {}).get("conf"),
        "meta": {"clears": src, **({"auto": {"for_doc": auto["for_doc"]}} if auto else {}), **({"flags": auto["flags"]} if (auto or {}).get("flags") else {})}}, actor)
    ledger.post_document(company_id, did, lines, "posted" if post else "draft", actor)
    db.audit(actor, company_id, "clear" if post else "clear-proposal", "document", did, {"rows": src, "accounts": [x["md"] + "/" + x["d"] for x in lines]})
    return did


def drop_proposal(company_id: int, doc_id: int, entry_id: int | None, actor: str) -> bool:
    """Zmaže návrh vyjasnenia, ktorý vyrobil program (nie človek). Vráti False, keď ho vyrobil človek alebo už je zaúčtovaný."""
    d = db.one("SELECT number, status, meta FROM documents WHERE id=? AND company_id=? AND source='clear'", (doc_id, company_id))
    if not d or d["status"] == "posted" or "auto" not in json.loads(d["meta"] or "{}"):
        return False
    db.run("DELETE FROM entries WHERE doc_id=? AND company_id=?", (doc_id, company_id))
    db.run("DELETE FROM documents WHERE id=? AND company_id=?", (doc_id, company_id))
    db.audit(actor, company_id, "delete", "document", doc_id, {"number": d["number"], "why": "návrh vyjasnenia už neplatí"})
    return True


def withdraw(company_id: int, doc_id: int, actor: str) -> None:
    """Faktúra alebo výpis sa vrátili do návrhu: návrhy vyjasnenia, ktoré z nich program vyrobil, už neplatia."""
    for d in db.q("""SELECT DISTINCT x.id FROM documents x LEFT JOIN entries c ON c.doc_id=x.id LEFT JOIN entries e ON e.id=c.clears_id
                     WHERE x.company_id=? AND x.source='clear' AND x.status<>'posted' AND (json_extract(x.meta, '$.auto.for_doc')=? OR e.doc_id=?)""", (company_id, doc_id, doc_id)):
        drop_proposal(company_id, d["id"], None, actor)


def match(r: dict, its: list[dict]) -> tuple[dict, list[str]] | None:
    """Položka, ktorú riadok uhrádza: rovnaká suma a VS, číslo v texte alebo partner; bez nich len jediná položka s tou sumou a blízkym dátumom."""
    fit = [i for i in its if i["out"] == r["out"] and abs(i["balance"] - r["left"]) < 0.005]
    strong = [(i, s) for i in fit if (s := _signs(r, i))]
    best = max((len(s) for _, s in strong), default=0)
    top = [x for x in strong if len(x[1]) == best]
    if top:
        return top[0] if len(top) == 1 else None
    near = [i for i in fit if i["date"] and abs((dt.date.fromisoformat(i["date"]) - dt.date.fromisoformat(r["date"])).days) <= 31]
    return (near[0], []) if len(fit) == 1 and near else None


def offer(company_id: int, doc_id: int, actor: str = "program") -> list[int]:
    """Po zaúčtovaní dokladu: program sám pozrie, či nový doklad vysvetľuje otvorený nevyjasnený riadok (alebo či nový nevyjasnený riadok vysvetľuje
    otvorená položka), a pripraví hotový interný doklad na schválenie. Nič nezaúčtuje."""
    doc = db.one("SELECT id, kind, number, ext_number, source, status FROM documents WHERE id=? AND company_id=?", (doc_id, company_id))
    if not doc or doc["status"] != "posted" or doc["source"] in ("clear", "uzavierka") or not db.one("SELECT 1 AS x FROM entries WHERE company_id=? AND (md=? OR d=?) LIMIT 1", (company_id, UNCLEAR_OUT, UNCLEAR_IN)):
        return []
    mine = db.q("SELECT id, md, d, amount, partner_id, ref, ref_d, clears_id FROM entries WHERE doc_id=?", (doc_id,))
    todo = [r for r in rows(company_id, "e.status='posted'") if not r["proposal"]]
    if any(opens(e) for e in mine):                 # výpis s nevyjasnenými riadkami: hľadajú sa k nim položky, ktoré už v saldokonte sú
        ids = {e["id"] for e in mine}
        todo, its = [r for r in todo if r["id"] in ids], items(company_id)
    else:                                           # nová faktúra alebo doklad: len keď niektorý riadok čaká presne na jeho sumu
        net: dict[tuple, float] = {}
        for e in mine:
            for s, sign in (("md", 1), ("d", -1)):
                if ledger.synth(e[s]) in ("311", "321", "325", "379") and e[s] not in UNCLEAR:
                    k = (e[s], e["partner_id"], e["ref_d"] if s == "d" and e["ref_d"] else e["ref"])
                    net[k] = r2(net.get(k, 0) + sign * e["amount"])
        sums = {round(abs(v) * 100) for v in net.values() if v}
        todo = [r for r in todo if round(r["left"] * 100) in sums]
        its = [i for i in items(company_id) if i["doc_id"] == doc_id] if todo else []
    for i in its:
        i.setdefault("ext_number", None)
        if i["doc_id"] == doc_id:
            i["ext_number"] = i["ext_number"] or doc["ext_number"]
    pairs: dict[tuple, list] = {}
    for r in todo if its else []:
        hit = match(r, its)
        if hit:
            pairs.setdefault((hit[0]["account"], hit[0]["partner_id"], hit[0]["ref"]), []).append((r, *hit))
    out = []
    for got in pairs.values():
        got = [g for g in got if len(g[2]) == max(len(x[2]) for x in got)]
        if len(got) != 1:                           # dve platby na jednu faktúru: rozhodne účtovník
            continue
        r, i, signs = got[0]
        note = f"Platba {r['ref']} z {_sk(r['date'])} na {_eur(r['left'])} zodpovedá dokladu {i['doc_number']}" + (f": suma a {', '.join(signs)}" if signs else " len sumou - over")
        out.append(clear(company_id, [{"id": r["id"], "account": i["account"], "partner_id": i["partner_id"], "ref": i["ref"]}], actor, post=False,
                         auto={"for_doc": doc_id, "note": note, "conf": 0.9 if signs else 0.6, "flags": None if signs else ["spárované len podľa sumy"]}))
    return out


# ---------------------------------------------------------------- strážcovia

def check_clears(company_id: int, doc_id: int) -> None:
    """Pred zaúčtovaním dokladu: riadok, ktorý niečo vyjasňuje, musí ukazovať na zaúčtovaný nevyjasnený riadok a nesmie ho vyjasniť viackrát."""
    for e in db.q("SELECT clears_id, sum(amount) AS s FROM entries WHERE doc_id=? AND clears_id IS NOT NULL GROUP BY clears_id", (doc_id,)):
        r = row(company_id, e["clears_id"])
        if not r or r["status"] != "posted":
            raise ValueError("Riadok, ktorý tento doklad vyjasňuje, už nie je zaúčtovaný ako nevyjasnený - doklad zmaž")
        done = db.one("SELECT coalesce(sum(amount), 0) AS s FROM entries WHERE clears_id=? AND status='posted' AND doc_id<>?", (e["clears_id"], doc_id))["s"]
        if r2(done + e["s"]) > r2(r["amount"]) + 0.004:
            raise ValueError(f"Riadok {r['ref']} už je vyjasnený dokladom {', '.join(c['number'] for c in r['cleared_by']) or '?'} - tento doklad zmaž")


def guard_unpost(company_id: int, doc_id: int) -> None:
    """Výpis, ktorého riadok už vyjasnil interný doklad, sa do návrhu nevráti: najprv treba vrátiť ten doklad."""
    ids = db.q("""SELECT DISTINCT x.number FROM entries e JOIN entries c ON c.clears_id=e.id JOIN documents x ON x.id=c.doc_id
                  WHERE e.doc_id=? AND e.company_id=? AND (c.status='posted' OR json_extract(x.meta, '$.auto') IS NULL) ORDER BY x.number""", (doc_id, company_id))
    if ids:
        raise ValueError(f"Riadky dokladu už vyjasnil doklad {', '.join(i['number'] for i in ids[:5])} - do návrhu sa nevráti. Ak treba, najprv vráť do návrhu a zmaž ten doklad")


FROZEN = ("md", "d", "amount", "date", "ref", "ref_d", "currency", "fc_amount", "fx_rate", "vat_code")


def guard_row(company_id: int, eid: int, change: dict | None) -> None:
    """Zaúčtovaný nevyjasnený riadok sa neprepisuje ani nemaže - vyjasní ho interný doklad. Text, partner a stredisko sa meniť smú."""
    e = db.one("SELECT * FROM entries WHERE id=? AND company_id=?", (eid, company_id))
    if not e or e["status"] != "posted" or not opens(e) or (db.one("SELECT source FROM documents WHERE id=?", (e["doc_id"],)) or {}).get("source") == "uzavierka":
        return
    same = lambda k: abs(ledger.to_num(change[k]) - (e[k] or 0)) < 0.005 if k in ("amount", "fc_amount") and change[k] not in (None, "") else \
        (ledger.plain(str(change[k] or "")) or None) == (e[k] or None) if k in ("md", "d") else (change[k] or None) == (e[k] or None)
    if change is None or any(k in change and not same(k) for k in FROZEN):
        raise ValueError(f"Riadok {e['ref']} čaká na vyjasnenie na účte {UNCLEAR_OUT if e['md'] == UNCLEAR_OUT else UNCLEAR_IN} a je zaúčtovaný - neprepisuje sa. Použi tlačidlo Vyjasniť, vznikne interný doklad")


def prepare(company_id: int, e: dict, before: dict | None = None) -> None:
    """Riadok zapísaný rukou, ktorý ide proti účtu nevyjasnených (MD 379.999 alebo D 378.999): buď ukazuje na otvorený riadok (jeho symbol vo VS,
    výber ponuky na výpise), alebo sa odmietne - inak by pôvodný riadok ostal navždy otvorený."""
    cur = {**(before or {}), **e}
    md, d = ledger.plain(str(cur.get("md") or "")), ledger.plain(str(cur.get("d") or ""))
    side = UNCLEAR_OUT if d == UNCLEAR_OUT else UNCLEAR_IN if md == UNCLEAR_IN else None
    was = (before or {}).get("clears_id")
    if side is None or md == d:
        if was and {"md", "d"} & set(e):
            e["clears_id"] = None
        return
    if was and not {"clears_id", "md", "d", "ref", "ref_d", "amount"} & set(e):
        return
    open_ = [r for r in rows(company_id, only_open=False) if r["out"] == (side == UNCLEAR_OUT)]
    syms = {str(x).strip() for x in (cur.get("ref"), cur.get("ref_d")) if x}
    r = next((x for x in open_ if x["id"] == e.get("clears_id")), None) or next((x for x in open_ if x["ref"] in syms), None) or next((x for x in open_ if x["id"] == was), None)
    if r is None:
        raise ValueError(f"Na účte {side} sa nevyjasnené riadky uzatvárajú tlačidlom Vyjasniť (Saldokonto, Na overenie). V denníku zapíš do VS symbol riadka, napríklad BV2027001/3")
    left = r["left"] + (before["amount"] if before and before.get("status") == "posted" and was == r["id"] else 0)
    if ledger.to_num(cur.get("amount")) > left + 0.004:
        raise ValueError(f"Riadok {r['ref']} má otvorených len {_eur(left)}")
    e["clears_id"] = r["id"]
    other = md if side == UNCLEAR_OUT else d
    party = ledger.synth(other) in ledger.SALDO_ACCOUNTS and not ledger.no_party(other, providers.BY_ACCOUNT)       # druhá strana má vlastnú položku saldokonta
    if side == UNCLEAR_OUT:
        e["ref_d"] = r["ref"]
        if cur.get("ref") == r["ref"] and party:
            e["ref"] = None
    else:
        if party and cur.get("ref") and cur["ref"] != r["ref"] and not cur.get("ref_d"):
            e["ref_d"] = cur["ref"]
        e["ref"] = r["ref"]


def migrate() -> int:
    """Jednorazovo pri štarte: návrhy riadkov na 395 (staršie nespárované riadky výpisov a eKasa) idú na 378.999 a 379.999. Zaúčtované riadky na 395
    ostávajú, ukazuje ich kontrola obdobia a roka."""
    n = 0
    for e in db.q("""SELECT e.* FROM entries e JOIN documents x ON x.id=e.doc_id WHERE e.status='draft' AND x.status<>'posted' AND (x.source='bank' OR x.kind='EK')
                     AND (e.md='395' OR e.d='395')"""):
        side = "md" if e["md"] == "395" else "d"
        new = UNCLEAR_OUT if side == "md" else UNCLEAR_IN
        ledger.ensure_account(e["company_id"], new)
        db.run(f"UPDATE entries SET {side}=? WHERE id=?", (new, e["id"]))
        settle_symbol(e["company_id"], e["id"], e)
        db.audit("program", e["company_id"], "update", "entry", e["id"], {side: ["395", new]})
        n += 1
    if n:
        db.commit()
    return n
