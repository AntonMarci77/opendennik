"""Pravidlá návrhu predkontácie. Vzor v texte riadka alebo partner (IČO, IČ DPH alebo slová
z jeho názvu - partner zo zahraničia často nemá ani jedno číslo), voliteľne suma od - do, dá účet, kód DPH, nedaňový podiel, text,
stredisko a poznámku do návrhu. Rozsah: celá kancelária (company_id NULL, mení správca) alebo jedna firma.

Poradie (text ide vždy pred partnerom): najprv pravidlá so vzorom textu - firma, potom
kancelária - a až po nich pravidlá len podľa partnera - firma, potom kancelária. Pokuta, občerstvenie alebo poistenie na faktúre
obvyklého dodávateľa tak nejde na účet dodávateľa. V každej skupine platí prvé pravidlo, ktoré sedí. V návrhu (ai.propose) stojí pred
pravidlami história partnera a za nimi kľúčové slová programu a predvolený účet. Pravidlá dostane v tom istom poradí aj model.

Vzor: slová alebo slovné spojenia oddelené čiarkou; stačí, aby sedelo jedno. Porovnáva sa bez diakritiky a veľkosti písmen,
celé slovo; hviezdička znamená ľubovoľný koniec slova (nájom* sedí na nájom aj nájomné, nie na prenájom).

Východiskové pravidlá kancelárie (SEED) sa založia raz; zmazané východiskové pravidlo sa len skryje (active = -1), aby ho ďalší
štart programu nezaložil znova."""
from __future__ import annotations

import re
import unicodedata

from . import db

FIELDS = ("kind", "name", "pattern", "partner", "partner_name", "amount_from", "amount_to", "account", "vat_code", "pp_pct", "dppo_note", "text", "center_id", "note", "basis", "active")
REPRE = "§ 21 ods. 1 písm. h) ZDP - reprezentácia"

# (kód, druh, názov, vzor, suma od, suma do, účet, kód DPH, nedaňový podiel %, dôvod nedaňového podielu, poznámka do návrhu, z čoho pravidlo vychádza)
SEED = [
    ("S08", "FP", "Drobný hmotný majetok do 1 700 eur", "notebook*, počítač, počítača, počítače, počítačov, monitor*, tlačiareň, tlačiarne, nábytok, nábytku, stôl, stoly, stolička, stoličky, mobiln* telefón*, smartfón*", None, 1700, "501", None, 0, None, "suma riadka do 1 700 eur: priamo do spotreby; pri viac kusoch posúď cenu za kus", "PÚ § 13 ods. 7; hranica § 22 ods. 2 písm. a) ZDP"),
    ("S09", "FP", "Hmotný majetok nad 1 700 eur", "notebook*, počítač, počítača, počítače, počítačov, monitor*, tlačiareň, tlačiarne, nábytok, nábytku, mobiln* telefón*, smartfón*, stroj, stroje", 1700.01, None, "042", None, 0, None, "nad hranicu hmotného majetku: založ kartu majetku (pri viac kusoch posúď cenu za kus)", "PÚ § 13 ods. 4; hranica § 22 ods. 2 písm. a) ZDP"),
    ("S01", "FP", "Nájomné", "nájom*, prenájom*", None, None, "518", None, 0, None, "daňový výdavok až po zaplatení (§ 17 ods. 19 písm. b) ZDP)", "PÚ § 65"),
    ("S02", "FP", "Telefón, internet, hosting", "telefón*, mobil*, internet*, hosting*, doména, domény, webhosting*", None, None, "518", None, 0, None, None, "PÚ § 65"),
    ("S03", "FP", "Softvér a licencie do 2 400 eur", "softvér*, software, licenc*, predplatné, subscription", None, 2400, "518", None, 0, None, None, "PÚ § 13 ods. 3; hranica § 22 ods. 7 ZDP"),
    ("S04", "FP", "Softvér a licencie nad 2 400 eur", "softvér*, software, licenc*", 2400.01, None, "041", None, 0, None, "nad hranicu nehmotného majetku: založ kartu majetku", "PÚ § 13 ods. 2; hranica § 22 ods. 7 ZDP"),
    ("S05", "FP", "Energie a voda", "elektrin*, elektrick* energi*, plyn, plynu, teplo, tepla, vodné, stočné, dodávk* vody, energi*", None, None, "502", None, 0, None, None, "PÚ § 64 ods. 2"),
    ("S27", "FP", "Nabíjanie elektromobilu", "nabíjan*, dobíjan* auta, dobíjan* elektromobil*", None, None, "502", None, 0, None, "režim vozidla (odpočet DPH, nedaňová časť) sa použije podľa stĺpca Vozidlo", "PÚ § 64 ods. 2"),
    ("S06", "FP", "Pohonné látky", "nafta, nafty, benzín*, phm, pohonn*, diesel, natural 95", None, None, "501", None, 0, None, "režim vozidla (odpočet DPH, nedaňová časť) sa použije podľa stĺpca Vozidlo", "PÚ § 64"),
    ("S07", "FP", "Kancelárske potreby a drobný materiál", "kancelársk*, papier*, toner*, drogéri*, čistiac* prostriedk*, čistiac* potreb*", None, None, "501", None, 0, None, None, "PÚ § 64; zásoby spôsobom B"),
    ("S10", "FP", "Opravy a údržba", "oprav*, servis*, údržb*", None, None, "511", None, 0, None, None, "účet 511"),
    ("S11", "FP", "Cestovné", "letenk*, ubytovan*, hotel*, vlak*, taxi, cestovn* lístk*", None, None, "512", None, 0, None, None, "účet 512; cestovné náhrady sú v evidencii Cestovné náhrady"),
    ("S12", "FP", "Pohostenie a reprezentácia", "občerstven*, catering*, pohosten*, reštaurác*, reprezent*", None, None, "513", "N0", 100, REPRE, "bez odpočtu DPH (§ 49 ods. 7 písm. a) ZDPH), celá suma nedaňová", "§ 21 ods. 1 písm. h) ZDP; § 49 ods. 7 písm. a) ZDPH"),
    ("S13", "FP", "Reklamné predmety", "reklamn* predmet*", None, None, "501", None, 0, None, "daňový výdavok len do 17 eur za kus (§ 21 ods. 1 písm. h) ZDP)", "§ 21 ods. 1 písm. h) ZDP"),
    ("S14", "FP", "Účtovníctvo, audit, právne a daňové služby", "účtovn*, audit*, právn*, daňov* poraden*, poradenstv*, konzult*", None, None, "518", None, 0, None, "daňový výdavok až po zaplatení (§ 17 ods. 19 písm. f) ZDP)", "PÚ § 65"),
    ("S15", "FP", "Reklama a marketing", "reklam*, inzerc*, inzerát*, marketing*", None, None, "518", None, 0, None, None, "PÚ § 65; § 56 ods. 6"),
    ("S16", "FP", "Sprostredkovanie a provízie", "sprostredkov*, províz*", None, None, "518", None, 0, None, "daňový výdavok až po zaplatení (§ 17 ods. 19 písm. d) ZDP)", "PÚ § 65"),
    ("S17", "FP", "Poistenie", "poisten*, poistn*, pzp, havarijn*", None, None, "548", None, 0, None, "poistné obdobie cez koniec roka: časť budúceho roka na 381 (PÚ § 56 ods. 2)", "PÚ § 68 ods. 7"),
    ("S18", "FP", "Bankové poplatky", "bankov* poplat*, poplatok za vedenie účtu, poplatky banke", None, None, "568", None, 0, None, None, "PÚ § 70 ods. 7"),
    ("S19", "FP", "Poštovné a doprava", "poštovn*, kuriér*, doprav*, prepravné, preprava, prepravy, prepravu, prepravn* služb*", None, None, "518", None, 0, None, None, "PÚ § 65"),
    ("S20", "FP", "Školenia a kurzy", "školen*, kurz, kurzy, kurzu, seminár*, konferenc*", None, None, "518", None, 0, None, None, "PÚ § 65; § 56 ods. 6"),
    ("S21", "FP", "Diaľničná známka a mýto", "diaľničn* známk*, diaľničn* poplat*, mýto, mýta, mýtne", None, None, "518", None, 0, None, None, "PÚ § 65: úhrada za službu Národnej diaľničnej spoločnosti s DPH, nie daň ani poplatok podľa § 67"),
    ("S22", "FP", "Kolky, správne a súdne poplatky", "kolok, kolky, kolkov*, správn* poplat*, súdn* poplat*", None, None, "538", None, 0, None, None, "PÚ § 67"),
    ("S23", "FP", "Parkovné", "parkovn*, parking*", None, None, "518", None, 0, None, None, "PÚ § 65"),
    ("S24", "FP", "Zmluvné pokuty a úroky z omeškania", "zmluvn* pokut*, úrok* z omeškania", None, None, "544", None, 0, None, "u dlžníka daňový výdavok až po zaplatení (§ 17 ods. 19 písm. g) ZDP)", "PÚ § 68 ods. 4"),
    ("S25", "FP", "Pokuty a penále", "pokut*, penále", None, None, "545", None, 100, "§ 21 ods. 2 písm. a) ZDP - pokuty a penále", None, "PÚ § 68 ods. 4; § 21 ods. 2 písm. a) ZDP"),
    ("S26", "FV", "Predaj tovaru", "tovar, tovaru, tovary", None, None, "604", None, 0, None, None, "tržby za tovar; služby ostávajú na 602"),
]


# Vzory východiskových pravidiel pred zúžením (chytali aj tlačiarenské služby, počítačové spracovanie,
# čistiace služby, prepravnú dosku a názov podujatia so slovom voda). Pravidlo, ktoré má ešte starý vzor, ho pri štarte dostane nový;
# vzor, ktorý niekto zmenil, ostáva.
SEED_WAS = {
    "S08": "notebook*, počítač*, monitor*, tlačiar*, nábytok, nábytku, stôl, stoly, stolička, stoličky, mobiln* telefón*, smartfón*",
    "S09": "notebook*, počítač*, monitor*, tlačiar*, nábytok, nábytku, mobiln* telefón*, smartfón*, stroj, stroje",
    "S05": "elektrin*, elektrick* energi*, plyn, plynu, teplo, tepla, voda, vodné, stočné, energi*",
    "S07": "kancelársk*, papier*, toner*, drogéri*, čistiac*",
    "S19": "poštovn*, kuriér*, doprav*, prepravn*",
}


def norm(s) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFD", str(s or "").lower()) if unicodedata.category(ch) != "Mn")


def _words(pattern: str) -> list[str]:
    return [w for w in (" ".join(norm(x).split()) for x in str(pattern or "").split(",")) if w]


def regex(pattern: str):
    """Vzor pravidla ako regulárny výraz nad textom bez diakritiky; None = vzor je prázdny (pravidlo len podľa partnera)."""
    ws = _words(pattern)
    if not ws:
        return None
    one = lambda w: r"\s+".join(re.escape(p).replace(r"\*", "[a-z0-9]*") for p in w.split(" "))
    return re.compile(r"(?<![a-z0-9])(?:" + "|".join(one(w) for w in ws) + r")(?![a-z0-9])")


def _ident(v) -> str:
    return re.sub(r"[^0-9A-Z]", "", str(v or "").upper())


def seed() -> None:
    have = {r["seed"]: r for r in db.q("SELECT id, seed, pattern FROM proposal_rules WHERE seed IS NOT NULL")}
    pos = (db.one("SELECT max(position) AS m FROM proposal_rules WHERE company_id IS NULL")["m"] or 0)
    for code, kind, name, pattern, lo, hi, account, vat, pp, dppo, note, basis in SEED:
        if code in have:
            if SEED_WAS.get(code) and have[code]["pattern"] == SEED_WAS[code]:
                db.run("UPDATE proposal_rules SET pattern=? WHERE id=?", (pattern, have[code]["id"]))
            continue
        pos += 10
        db.insert("proposal_rules", {"company_id": None, "seed": code, "position": pos, "kind": kind, "name": name, "pattern": pattern, "amount_from": lo, "amount_to": hi,
                                     "account": account, "vat_code": vat, "pp_pct": pp, "dppo_note": dppo, "note": note, "basis": basis, "active": 1, "by": "program"})


def rows(company_id: int | None) -> list[dict]:
    """Pravidlá jedného rozsahu (firma alebo kancelária = None) v poradí, v akom sa skúšajú; skryté východiskové pravidlá nie."""
    where, args = ("company_id IS NULL", ()) if company_id is None else ("company_id=?", (company_id,))
    return db.q(f"SELECT * FROM proposal_rules WHERE {where} AND active>=0 ORDER BY position, id", args)


def for_company(company_id: int) -> list[dict]:
    """Platné pravidlá v poradí návrhu: pravidlá so vzorom textu (firma, potom kancelária), po nich pravidlá len podľa partnera (firma,
    potom kancelária). Každé nesie scope, group (text | partner) a pripravené výrazy pre vzor (rx) a názov partnera (prx)."""
    both = [{**r, "scope": scope, "rx": regex(r["pattern"]), "prx": regex(r.get("partner_name"))}
            for scope, rs in (("firma", rows(company_id)), ("kancelária", rows(None))) for r in rs if r["active"] == 1]
    for r in both:
        r["group"] = "text" if r["rx"] is not None else "partner"
    return [r for r in both if r["group"] == "text"] + [r for r in both if r["group"] == "partner"]


def match(rules: list[dict], kind: str, text: str, partner: dict | None, amount: float | None) -> dict | None:
    """Prvé pravidlo, ktoré sedí: druh dokladu, partner (ak ho pravidlo má: číslo alebo slová z názvu, stačí jedno), vzor (ak ho má)
    a suma riadka v rozsahu."""
    t, ids = norm(text), {_ident((partner or {}).get(k)) for k in ("ico", "ic_dph")} - {""}
    pname = norm((partner or {}).get("name"))
    amt = abs(float(amount or 0))
    for r in rules:
        if (r["kind"] or "FP") != kind:
            continue
        prx, bound = r.get("prx"), bool(r["partner"] or r.get("prx"))
        if bound and not ((r["partner"] and _ident(r["partner"]) in ids) or (prx is not None and pname and prx.search(pname))):
            continue
        if r["rx"] is not None and not r["rx"].search(t):
            continue
        if r["rx"] is None and not bound:
            continue
        if r["amount_from"] is not None and amt < r["amount_from"] - 0.005:
            continue
        if r["amount_to"] is not None and amt > r["amount_to"] + 0.005:
            continue
        return r
    return None


def label(r: dict) -> str:
    return f"pravidlo {'firmy' if r.get('scope') == 'firma' else 'kancelárie'} „{r.get('name') or r.get('pattern') or r.get('partner') or r.get('partner_name')}“"


def for_model(rules: list[dict], kind: str) -> list[dict]:
    """Pravidlá pre model: len to, čo potrebuje na rozhodnutie, v poradí platnosti."""
    keep = ("name", "pattern", "partner", "partner_name", "amount_from", "amount_to", "account", "vat_code", "pp_pct", "note")
    return [{k: r[k] for k in keep if r.get(k) not in (None, "", 0)} | {"scope": r["scope"]} for r in rules if (r["kind"] or "FP") == kind]


def save(company_id: int | None, data: dict, by: str, rid: int | None = None) -> dict:
    """Nové pravidlo alebo zmena. company_id None = pravidlo kancelárie. Overí účet (syntetika z rámcovej osnovy alebo účet firmy), kód DPH
    z číselníka, stredisko firmy, rozsah sumy a to, že pravidlo má vzor alebo partnera."""
    old = db.one("SELECT * FROM proposal_rules WHERE id=?", (rid,)) if rid else None
    if rid and (not old or old["company_id"] != company_id or old["active"] < 0):
        raise ValueError("Pravidlo neexistuje")
    d = {k: data[k] for k in FIELDS if k in data}
    cur = {**(old or {"kind": "FP", "active": 1, "pp_pct": 0}), **d}
    txt = lambda k: " ".join(str(cur.get(k) or "").split()) or None
    num = lambda k: None if cur.get(k) in (None, "") else float(str(cur[k]).replace(" ", "").replace(",", "."))
    try:
        lo, hi, pp = num("amount_from"), num("amount_to"), num("pp_pct") or 0
    except ValueError:
        raise ValueError("Suma od, suma do a nedaňový podiel sú čísla")
    row = {"kind": "FV" if cur.get("kind") == "FV" else "FP", "name": txt("name"), "pattern": ", ".join(x.strip() for x in str(cur.get("pattern") or "").split(",") if x.strip()) or None,
           "partner": _ident(cur.get("partner")) or None, "partner_name": ", ".join(x.strip() for x in str(cur.get("partner_name") or "").split(",") if x.strip()) or None, "amount_from": lo, "amount_to": hi, "account": str(cur.get("account") or "").strip(), "vat_code": txt("vat_code"),
           "pp_pct": pp, "dppo_note": txt("dppo_note"), "text": txt("text"), "center_id": cur.get("center_id") or None, "note": txt("note"), "basis": txt("basis"),
           "active": 1 if cur.get("active") in (1, True, "1", None) else 0}
    if not row["pattern"] and not row["partner"] and not row["partner_name"]:
        raise ValueError("Pravidlo potrebuje vzor (slová z textu dokladu) alebo partnera (IČO, IČ DPH alebo názov)")
    if row["pattern"] and regex(row["pattern"]) is None:
        raise ValueError("Vzor neobsahuje žiadne slovo")
    if row["partner_name"] and regex(row["partner_name"]) is None:
        raise ValueError("Názov partnera neobsahuje žiadne slovo")
    if not re.fullmatch(r"\d{3}(\.\w+)?", row["account"]):
        raise ValueError("Účet pravidla je trojmiestny účet alebo jeho analytika (napr. 518 alebo 518.100)")
    if company_id is None and "." in row["account"]:
        raise ValueError("Pravidlo kancelárie platí pre všetky firmy, preto má len trojmiestny účet; analytiku daj do pravidla firmy")
    if company_id is not None and not db.one("SELECT 1 AS x FROM accounts WHERE company_id=? AND number=?", (company_id, row["account"])):
        raise ValueError(f"Účet {row['account']} firma v účtovom rozvrhu nemá - najprv ho pridaj")
    if row["vat_code"] and not db.one("SELECT 1 AS x FROM vat_codes WHERE code=?", (row["vat_code"],)):
        raise ValueError(f"Kód DPH {row['vat_code']} nie je v číselníku")
    if not 0 <= pp <= 100:
        raise ValueError("Nedaňový podiel je v percentách od 0 do 100")
    if pp and not row["dppo_note"]:
        row["dppo_note"] = "nedaňový výdavok podľa pravidla"
    if lo is not None and hi is not None and lo > hi:
        raise ValueError("Suma od je vyššia ako suma do")
    if row["center_id"]:
        if company_id is None or not db.one("SELECT 1 AS x FROM centers WHERE id=? AND company_id=?", (row["center_id"], company_id)):
            raise ValueError("Stredisko môže mať len pravidlo firmy a musí byť strediskom tej firmy")
    if not row["name"]:
        row["name"] = (row["pattern"] or row["partner"] or row["partner_name"])[:60]
    if old:
        db.update("proposal_rules", rid, {**row, "by": by, "at": db.one("SELECT datetime('now', 'localtime') AS t")["t"]})
    else:
        where, args = ("company_id IS NULL", ()) if company_id is None else ("company_id=?", (company_id,))
        pos = (db.one(f"SELECT max(position) AS m FROM proposal_rules WHERE {where}", args)["m"] or 0) + 10
        rid = db.insert("proposal_rules", {**row, "company_id": company_id, "position": pos, "by": by})
    return db.one("SELECT * FROM proposal_rules WHERE id=?", (rid,))


def delete(company_id: int | None, rid: int) -> dict:
    r = db.one("SELECT * FROM proposal_rules WHERE id=?", (rid,))
    if not r or r["company_id"] != company_id or r["active"] < 0:
        raise ValueError("Pravidlo neexistuje")
    if r["seed"]:
        db.run("UPDATE proposal_rules SET active=-1 WHERE id=?", (rid,))      # východiskové pravidlo sa len skryje, aby ho štart programu nezaložil znova
    else:
        db.run("DELETE FROM proposal_rules WHERE id=?", (rid,))
    return r


def move(company_id: int | None, rid: int, up: bool) -> None:
    """Posunie pravidlo o jedno miesto vyššie alebo nižšie medzi pravidlami toho istého rozsahu a tej istej skupiny (so vzorom textu, alebo
    len podľa partnera) - medzi skupinami poradie určuje program, v skupine platí prvé pravidlo, ktoré sedí."""
    rs = rows(company_id)
    i = next((k for k, r in enumerate(rs) if r["id"] == rid), None)
    if i is None:
        raise ValueError("Pravidlo neexistuje")
    text = lambda r: bool(str(r["pattern"] or "").strip())
    same = [k for k, r in enumerate(rs) if text(r) == text(rs[i])]
    at = same.index(i) + (-1 if up else 1)
    if 0 <= at < len(same):
        j = same[at]
        rs[i], rs[j] = rs[j], rs[i]
        for n, r in enumerate(rs, 1):
            db.run("UPDATE proposal_rules SET position=? WHERE id=?", (n * 10, r["id"]))


def try_text(company_id: int, kind: str, text: str, partner: dict | None, amount: float | None) -> dict | None:
    """Skúška na obrazovke: ktoré pravidlo by na tento text platilo."""
    r = match(for_company(company_id), kind, text, partner, amount)
    return {k: v for k, v in r.items() if k not in ("rx", "prx")} if r else None
