"""Jadro: doklady, denník, hlavná kniha, saldokonto.

Denník je jediný zdroj pravdy. Každý riadok = MD účet, D účet, suma a k tomu
atribúty navyše oproti zákonu: partner, stredisko, zákazka, kód DPH (Z/D),
pripočítateľná/odpočítateľná položka, párovací symbol. Výkazy sú len pohľady.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import unicodedata

from . import db

SALDO_ACCOUNTS = ("311", "314", "315", "321", "324", "325", "379", "378")
KIND_NAMES = {"FP": "Prijatá faktúra", "FV": "Vystavená faktúra", "BV": "Bankový výpis",
              "PD": "Pokladničný doklad", "ID": "Interný doklad", "PS": "Počiatočné stavy", "UZ": "Uzávierkové zápisy", "ZV": "Zálohová faktúra vystavená", "ZP": "Zálohová faktúra prijatá", "MZ": "Mzdy",
              "EK": "Tržby eKasa"}
RECEIVABLE = ("311", "314", "315", "378")
PAYABLE = ("321", "324", "325", "379")
# nevyjasnené riadky z výpisov (app/unclear.py), v každej firme rovnaké účty; 378.900 patrí vráteniu zahraničnej DPH (refund.py)
UNCLEAR_OUT, UNCLEAR_IN = "378.999", "379.999"
UNCLEAR = (UNCLEAR_OUT, UNCLEAR_IN)
FIXED_NAMES = {UNCLEAR_OUT: "Nevyjasnené výdavky z výpisov - na overenie", UNCLEAR_IN: "Nevyjasnené príjmy z výpisov - na overenie"}


def gateways(company_id: int) -> dict[str, dict]:
    """Účty poskytovateľov platieb vo firme (315.101 až 315.199): priebežný zostatok pri bráne, nie položky odberateľov."""
    from . import providers
    return providers.accounts_of(company_id)


def no_party(acct: str | None, gw=()) -> bool:
    """Saldokontný účet, ktorého položky nemajú partnera: nevyjasnené riadky z výpisov a účty poskytovateľov platieb (gw = gateways firmy)."""
    return acct in UNCLEAR or acct in gw


def _has_party(acct: str | None, group: tuple, gw=()) -> bool:
    return synth(acct) in group and not no_party(acct, gw)


def digits(s: str | None, maxlen: int = 10) -> str | None:
    """Variabilný symbol: v SK/CZ platobnom styku len číslice, najviac 10."""
    d = "".join(ch for ch in str(s or "") if ch.isdigit())[-maxlen:]
    return d or None


_DOUBT = re.compile(r"[+-]?([1-9]\d{0,2})\.(\d{3})")      # 1.200 alebo 25.000: tisíce, alebo desatiny?


def _doubt(x: str) -> str | None:
    """Jediná bodka, pred ňou jedna až tri číslice (nie nula) a za ňou presne tri: neurčité, program neháda - vráti text otázky."""
    m = _DOUBT.fullmatch(re.sub(r"[\s\u00a0\u202f']", "", x))
    if not m:
        return None
    frac = m[2].rstrip("0").ljust(2, "0")
    return f"Neurčité číslo {x.strip()}: bodka môže oddeľovať tisíce aj desatinné miesta - napíš {m[1]}{m[2]} alebo {m[1]},{frac}"


_THOUSANDS = {".": re.compile(r"\d{1,3}(?:\.\d{3})+"), ",": re.compile(r"\d{1,3}(?:,\d{3})+")}


def to_num(x) -> float:
    """Číslo zo vstupu. Text môže mať medzery (aj nezlomiteľné) a apostrof ako oddeľovač tisícov; pri bodke aj čiarke je desatinná
    tá posledná (1.234,50 aj 1,234.50 = 1234,5); jediná bodka alebo čiarka je desatinná; opakovaná je oddeľovač tisícov (1.234.567).
    Jediná bodka s presne tromi číslicami za ňou (1.200) je neurčitá: chyba s otázkou, či 1200 alebo 1,20 (_doubt).
    Text, ktorý sa takto prečítať nedá, je chyba - nesmie sa potichu skrátiť (1.234,50 nie je 1,23)."""
    if x is None or x == "":
        return 0.0
    if not isinstance(x, str):
        return float(x)
    if _doubt(x):
        raise ValueError(_doubt(x))
    t = re.sub(r"[\s\u00a0\u202f']", "", x)
    sign = -1.0 if t.startswith("-") else 1.0
    t = t[1:] if t[:1] in "+-" else t
    seps = [ch for ch in ".," if ch in t]
    if len(seps) == 2:
        dec = "." if t.rfind(".") > t.rfind(",") else ","
        whole, frac = t[:t.rfind(dec)], t[t.rfind(dec) + 1:]
        ts = "," if dec == "." else "."
        if not _THOUSANDS[ts].fullmatch(whole):
            raise ValueError(f"Neplatné číslo: {x}")
        whole = whole.replace(ts, "")
    elif seps and t.count(seps[0]) > 1:
        if not _THOUSANDS[seps[0]].fullmatch(t):
            raise ValueError(f"Neplatné číslo: {x}")
        whole, frac = t.replace(seps[0], ""), ""
    elif seps:
        whole, frac = t.split(seps[0])
    else:
        whole, frac = t, ""
    if not re.fullmatch(r"\d*", whole) or not re.fullmatch(r"\d*", frac) or not (whole or frac):
        raise ValueError(f"Neplatné číslo: {x}")
    return sign * float(f"{whole or 0}.{frac or 0}")


def r2(x: float) -> float:
    return round(to_num(x) + 1e-9, 2)


def check_vat_code(code, kind: str | None = None) -> str | None:
    """Kód DPH z číselníka v jeho presnom tvare (veľké/malé písmená sa zjednotia); prázdny = bez kódu.
    Neznámy kód je chyba: riadok s ním by sa do priznania a KV nedostal a nikto by si to nevšimol.
    Pri prijatej (FP) alebo vystavenej (FV) faktúre musí kód patriť k tej strane."""
    code = (code or "").strip()
    if not code:
        return None
    r = db.one("SELECT code, side FROM vat_codes WHERE upper(code)=upper(?)", (code,))
    if not r:
        raise ValueError(f"Neznámy kód DPH: {code} (zoznam kódov je v Nastaveniach a v našepkávači poľa DPH)")
    if kind == "FP" and r["side"] in ("out", "oss"):
        raise ValueError(f"Kód DPH {r['code']} patrí k vystaveným faktúram, prijatá faktúra potrebuje kód na vstupe (N..)")
    if kind == "FV" and r["side"] in ("in", "rc", "refund"):
        raise ValueError(f"Kód DPH {r['code']} patrí k prijatým faktúram, vystavená faktúra potrebuje kód na výstupe (V..)")
    return r["code"]


def synth(acct: str) -> str:
    return (acct or "")[:3]


BARE = "000"     # analytika vyhradená pre zápisy bez analytiky: účet 311.000 je to isté ako 311 a ukladá sa ako 311


def plain(number: str | None) -> str:
    """311.000 -> 311. Zápis bez analytiky a zápis na analytike 000 sú ten istý účet; v databáze je vždy tvar bez analytiky."""
    n = (number or "").strip()
    return n[:3] if re.fullmatch(r"\d{3}\.0*", n) else n      # aj 311. a 311.0: analytika zo samých núl je účet bez analytiky


ACCOUNT_RE = re.compile(r"\d{3}(\.[0-9A-Za-z]{1,10})?")


def import_account(number: str | None) -> str:
    """Číslo účtu z importu z iného programu: 311100 sa číta ako 311.100 a 311000 ako 311;
    medzery sa vypustia. Iný tvar ako tri číslice a analytika sa odmietne s textom, čo je zle."""
    n = re.sub(r"\s+", "", number or "")
    if re.fullmatch(r"\d{4,13}", n):
        n = n[:3] + "." + n[3:]
    n = plain(n)
    if n and not ACCOUNT_RE.fullmatch(n):
        raise ValueError(f"účet {number} nemá tvar účtu - tri číslice a prípadne analytika (311, 311.100 alebo 311100)")
    return n


def account_filter(account: str):
    """Ako sa číslo účtu z filtra alebo z kliknutia porovnáva s účtom riadka. Číslo s analytikou (311.1) znamená presne ten účet,
    nie aj 311.100; 311.000 znamená zápisy na 311 bez analytiky; 311 alebo kratší začiatok (31, 3) znamená všetko, čo sa ním začína.
    Vráti (presne, hodnota) - jedno pravidlo pre denník aj pre pohyby účtu."""
    a = (account or "").strip()
    return ("." in a, plain(a))


def ensure_account(company_id: int, number: str) -> None:
    """Analytický účet vznikne pri prvom použití (321.001 zdedí názov od 321)."""
    number = (number or "").strip()
    if not number:
        raise ValueError("Chýba účet")
    if db.one("SELECT 1 FROM accounts WHERE company_id=? AND number=?", (company_id, number)):
        return
    if re.fullmatch(r"\d{3}\.0*", number):
        raise ValueError(f"Účet {number} zapíš bez analytiky ako {number[:3]} - analytika 000 je vyhradená pre zápisy bez analytiky")
    if not ACCOUNT_RE.fullmatch(number):
        raise ValueError(f"Účet {number} nemá tvar účtu - tri číslice a prípadne analytika za bodkou (311 alebo 311.100)")
    parent = db.one("SELECT name FROM accounts WHERE company_id=? AND number=?", (company_id, synth(number)))
    if not parent:
        raise ValueError(f"Účet {number} nie je v účtovej osnove")
    from . import providers
    p = providers.BY_ACCOUNT.get(number)
    db.run("INSERT INTO accounts(company_id, number, name, provider) VALUES (?,?,?,?)", (company_id, number, FIXED_NAMES.get(number) or providers.account_name(number) or parent["name"], p and p["key"]))


def series_pattern(kind: str, pattern: str | None = None) -> tuple[str, int, str]:
    """Vzor číselného radu -> (časť pred poradovým číslom, počet číslic, časť za ním). V častiach ostávajú značky RRRR, RR a MM."""
    pattern = (pattern or f"{kind}RRRR-####").strip()
    m = re.fullmatch(r"([^#]*)(#+)([^#]*)", pattern)
    if not m or len(pattern) > 30:
        raise ValueError(f"Vzor číselného radu '{pattern}' musí obsahovať jednu skupinu znakov # pre poradové číslo (napr. FVRRRR-####)")
    return m[1], len(m[2]), m[3]


def series(company_id: int) -> dict:
    r = db.one("SELECT series FROM companies WHERE id=?", (company_id,))
    return json.loads(r["series"]) if r and r["series"] else {}


def next_number(company_id: int, kind: str, date: str, skip_id: int | None = None) -> str:
    """Ďalšie číslo dokladu podľa číselného radu firmy pre daný druh; bez nastavenia DRUHRRRR-#### (napr. FV2026-0013).
    Značky: RRRR rok, RR rok dvojmiestne, MM mesiac dokladu, #### poradové číslo na daný počet miest. Rad bez roka pokračuje cez roky.
    skip_id = doklad, ktorý sa práve prečísluje: jeho doterajšie číslo sa nepočíta (faktúra na nový rok dostala inak 0002 namiesto 0001)."""
    date = date or dt.date.today().isoformat()
    cfg = series(company_id).get(kind) or {}
    pre, width, post = series_pattern(kind, cfg.get("pattern"))
    fill = lambda t: t.replace("RRRR", date[:4]).replace("RR", date[2:4]).replace("MM", date[5:7])
    pre, post = fill(pre), fill(post)
    rx = re.compile(re.escape(pre) + r"(\d+)" + re.escape(post))
    used = [int(m[1]) for r in db.q("SELECT number FROM documents WHERE company_id=? AND number LIKE ? AND id IS NOT ?", (company_id, pre + "%" + post, skip_id))
            if (m := rx.fullmatch(r["number"] or ""))]
    n = max(used) + 1 if used else max(int(cfg.get("start") or 1), 1)
    return f"{pre}{n:0{width}d}{post}"


def norm_number(s) -> str:
    return re.sub(r"[^0-9A-Z]", "", str(s or "").upper())


def partner_key(p: dict) -> tuple[set[str], str]:
    """Totožnosť partnera na hľadanie duplicít: jeho čísla (IČO, DIČ, IČ DPH; slovenské IČ DPH je SK + DIČ) a názov bez diakritiky, medzier a právnej formy."""
    n = lambda k: re.sub(r"[^0-9A-Z]", "", str(p.get(k) or "").upper())
    ids = {("i", n("ico").zfill(8)) if n("ico") else None, ("v", n("dic")) if n("dic") else None, ("v", re.sub(r"^SK(?=\d{10}$)", "", n("ic_dph"))) if n("ic_dph") else None} - {None}
    name = "".join(ch for ch in unicodedata.normalize("NFD", str(p.get("name") or "").lower()) if not unicodedata.combining(ch))
    name = re.sub(r"[^a-z0-9]", "", re.sub(r"\b(s\.?\s*r\.?\s*o|spol\.?\s*s\s*r\.?\s*o|a\.?\s*s|k\.?\s*s|v\.?\s*o\.?\s*s|j\.?\s*s\.?\s*a|o\.?\s*z|n\.?\s*o)\.?\s*$", "", name.strip()))
    return ids, name


def partner_twins(company_id: int, partner_id: int | None) -> list[int]:
    """Partner a jeho dvojníci v adresári: spoločné IČO, DIČ alebo IČ DPH (aj inak napísané), alebo rovnaký názov, ak aspoň jeden z nich čísla nemá."""
    rows = [(r["id"], *partner_key(r)) for r in db.q("SELECT id, name, ico, dic, ic_dph FROM partners WHERE company_id=?", (company_id,))]
    me = next((r for r in rows if r[0] == partner_id), None)
    if not me:
        return [partner_id] if partner_id else []
    return [r[0] for r in rows if r[0] == partner_id or (r[1] & me[1]) or (me[2] and r[2] == me[2] and not (r[1] and me[1]))]


def same_invoice(company_id: int, partner_id: int, ext_number, skip_id: int | None = None) -> dict | None:
    """Iná prijatá faktúra toho istého partnera (aj keď je v adresári dvakrát, partner_twins) s tým istým číslom (bez medzier a oddeľovačov) alebo variabilným symbolom, v ľubovoľnom roku."""
    n, vs = norm_number(ext_number), digits(ext_number)
    if not n:
        return None
    ids = partner_twins(company_id, partner_id)
    for r in db.q(f"SELECT id, number, ext_number, vs, date_issue, total FROM documents WHERE company_id=? AND kind='FP' AND partner_id IN ({','.join('?' * len(ids))}) AND id<>? ORDER BY id",
                  (company_id, *ids, skip_id or 0)):
        if norm_number(r["ext_number"]) == n or (vs and len(vs) >= 4 and r["vs"] == vs):
            return r
    return None


EXTERNAL_SERIES = "FVX"       # faktúry, ktoré firma vystavila mimo programu: vlastný číselný rad, nikdy rad faktúr programu (ten musí ostať súvislý)
EXTERNAL_NAME = "Vystavená faktúra mimo programu"


def is_external(doc: dict | None) -> bool:
    """Vystavená faktúra, ktorá nevznikla v programe (prišla poštou, nahratím, z Peppolu alebo ju účtovník zapísal s jej vlastným číslom):
    v programe má poradové číslo z radu FVX, číslo faktúry je v ext_number. Neposiela sa cez poštára a netlačí sa z nej PDF."""
    if not doc or doc.get("kind") != "FV":
        return False
    meta = doc.get("meta")
    meta = json.loads(meta) if isinstance(meta, str) and meta else (meta or {})
    return bool(meta.get("external"))


def issued_twice(company_id: int, ext_number, skip_id: int | None = None) -> dict | None:
    """Iná vystavená faktúra firmy s tým istým číslom faktúry (bez medzier a oddeľovačov), v ľubovoľnom roku a stave. Číslo vystavenej faktúry
    je jedinečné v celej firme, nie len pri jednom odberateľovi - porovnáva sa aj s faktúrami vystavenými v programe."""
    n = norm_number(ext_number)
    if not n:
        return None
    for r in db.q("SELECT id, number, ext_number, date_issue, total, status FROM documents WHERE company_id=? AND kind='FV' AND id<>? ORDER BY id", (company_id, skip_id or 0)):
        if n in (norm_number(r["ext_number"]), norm_number(r["number"])):
            return r
    return None


def create_document(company_id: int, data: dict, actor: str = "user") -> int:
    d = {k: data.get(k) for k in ("kind", "ext_number", "vs", "partner_id", "date_issue", "date_tax", "date_due",
                                  "total", "currency", "fx_rate", "text", "status", "source", "file_path", "file_mime",
                                  "file_name", "ai_note", "ai_conf") if data.get(k) is not None}
    d.setdefault("kind", "ID")
    d.setdefault("date_issue", dt.date.today().isoformat())
    d.setdefault("date_tax", d["date_issue"])
    d["date_issue"], d["date_tax"] = iso_day(d["date_issue"], "Dátum dokladu"), iso_day(d["date_tax"], "Dátum dodania")
    if d.get("date_due"):               # splatnosť nie je účtovný dátum: neplatný deň (29. 2. v neprestupnom roku z prečítaného dokladu) sa vynechá
        try:
            d["date_due"] = iso_day(d["date_due"], "Dátum splatnosti")
        except ValueError:
            d.pop("date_due")
    if d.get("ext_number"):
        d["ext_number"] = str(d["ext_number"]).strip()
    if d.get("vs") or d.get("ext_number"):
        d["vs"] = digits(d.get("vs") or d.get("ext_number"))
        if not d["vs"]:
            d.pop("vs")
    d["company_id"] = company_id
    if (d.get("currency") or "EUR").upper() != "EUR":      # doklad v cudzej mene: kurz z dňa pred dňom účtovného prípadu
        from . import fx
        d["currency"] = d["currency"].upper()
        d["fx_rate"] = float(d.get("fx_rate") or 0) or fx.rate_for(d["currency"], d["date_tax"])
        if d["fx_rate"] < 0:
            raise ValueError("Kurz musí byť kladné číslo")
    outside = d["kind"] == "FV" and isinstance(data.get("meta"), dict) and bool(data["meta"].get("external"))
    d["number"] = data.get("number") or next_number(company_id, EXTERNAL_SERIES if outside else d["kind"], d["date_issue"])
    if data.get("number") and db.one("SELECT 1 AS x FROM documents WHERE company_id=? AND number=?", (company_id, d["number"])):
        raise ValueError(f"Doklad s číslom {d['number']} už existuje")
    d["created_by"] = actor
    if data.get("meta") is not None:
        d["meta"] = json.dumps(data["meta"], ensure_ascii=False)
    doc_id = db.insert("documents", d)
    db.audit(actor, company_id, "create", "document", doc_id, {"number": d["number"], "source": d.get("source")})
    return doc_id


def _dppo_row(value):
    """Riadok priznania v zjednotenom tvare; prázdne = bez riadka, neznámy kód je chyba."""
    if value in (None, ""):
        return None
    from .statements import dppo_row
    code = dppo_row(value)
    if not code:
        raise ValueError(f"Neznámy riadok priznania DPPO: {value} (A1 až A16, 110 až 180, 210 až 290)")
    return code


def iso_day(v, what: str = "Dátum") -> str:
    """Dátum v tvare RRRR-MM-DD, ktorý naozaj existuje. Iný text by riadok vyradil zo všetkých období a obišiel zámok."""
    v = str(v or "").strip()
    try:
        if len(v) != 10:
            raise ValueError
        return dt.date.fromisoformat(v).isoformat()
    except ValueError:
        raise ValueError(f"{what} musí byť platný deň v tvare RRRR-MM-DD")


def vat_part_default(md: str, d: str, code, part):
    """Riadok s kódom DPH bez označenia Z/D by v priznaní aj KV chýbal: daň je riadok na účte 343, ostatné je základ."""
    if not code or part:
        return part or None
    return "D" if (md or "").startswith("343") or (d or "").startswith("343") else "Z"


def add_entry(company_id: int, e: dict, actor: str = "user") -> int:
    md, d = plain(e.get("md")), plain(e.get("d"))
    e = {**e, "date": iso_day(e.get("date"), "Dátum riadka")}
    if isinstance(e.get("amount"), str) and not _doubt(e["amount"]) and re.search(r"[.,]\d{3,}$", e["amount"].strip()) and not re.search(r"[.,].*[.,]", e["amount"]):
        raise ValueError("Suma má viac ako dve desatinné miesta (preklep?)")
    ensure_account(company_id, md)
    ensure_account(company_id, d)
    amount = r2(e.get("amount"))
    cur = (e.get("currency") or "").upper().strip() or None
    cur = None if cur == "EUR" else cur
    fc, rate, scale = (r2(e.get("fc_amount")) or None) if cur else None, None, 1.0
    if cur and fc and not amount:           # suma zadaná v cudzej mene: prepočet kurzom riadka, dokladu alebo ECB z predchádzajúceho dňa
        from . import fx
        rate = float(e.get("fx_rate") or 0) or fx.rate_for(cur, e["date"])
        amount, scale = r2(fc / rate), 1 / rate
    if amount == 0:
        raise ValueError("Suma riadku nesmie byť nulová")
    if e.get("_fc_all") and scale != 1.0:   # riadok dokladu v cudzej mene: aj PP, OP a základ DPH prišli v mene dokladu
        e = {**e, **{k: r2(float(e[k]) * scale) for k in ("pp", "op", "vat_base") if e.get(k)}}
    row = {
        "company_id": company_id, "doc_id": e.get("doc_id"), "date": e["date"], "text": e.get("text"),
        "md": md, "d": d, "amount": amount, "partner_id": e.get("partner_id"),
        "center_id": e.get("center_id"), "project_id": e.get("project_id"),
        "vat_code": check_vat_code(e.get("vat_code")), "vat_part": vat_part_default(md, d, e.get("vat_code"), e.get("vat_part")),
        "vat_period": e.get("vat_period") or None,
        "vat_country": e.get("vat_country") or None, "vat_rate": e.get("vat_rate"),
        "pp": r2(e.get("pp")), "op": r2(e.get("op")), "dppo_note": e.get("dppo_note"),
        "dppo_row": _dppo_row(e.get("dppo_row")), "vehicle_id": e.get("vehicle_id"),
        "ref": e.get("ref"), "ref_d": e.get("ref_d"), "vat_base": e.get("vat_base"),
        "status": e.get("status", "posted"), "created_by": actor,
        "currency": cur, "fc_amount": fc, "fx_rate": rate or (e.get("fx_rate") if cur and e.get("clears_id") else None), "fx_of": e.get("fx_of"),
        "clears_id": e.get("clears_id"), "bank_kind": e.get("bank_kind"), "bank_why": e.get("bank_why"), "bank_ok": e.get("bank_ok"),
    }
    eid = db.insert("entries", row)
    if md == UNCLEAR_OUT or d == UNCLEAR_IN:
        from . import unclear
        unclear.settle_symbol(company_id, eid)
    if cur and fc and not row["fx_of"] and not e.get("_no_settle"):
        from . import fx
        fx.settle(company_id, eid, actor)
    return eid


def update_entry(company_id: int, entry_id: int, patch: dict, actor: str = "user") -> None:
    allowed = {"date", "text", "md", "d", "amount", "partner_id", "center_id", "project_id", "vat_code",
               "vat_part", "vat_period", "vat_country", "vat_rate", "pp", "op", "dppo_note", "dppo_row", "ref", "ref_d", "vat_base", "vehicle_id",
               "currency", "fc_amount", "fx_rate", "clears_id"}
    row = {k: v for k, v in patch.items() if k in allowed}
    for k in ("md", "d"):
        if k in row:
            row[k] = plain(row[k])
            ensure_account(company_id, row[k])
    if patch.get("_bank_kind"):         # riadok výpisu, ktorému účtovník zmenil účet, už nie je v skupine
        row["bank_kind"] = patch["_bank_kind"]
    for k in ("vat_code", "vat_part", "vat_period", "ref", "dppo_note", "dppo_row"):
        if k in row and row[k] == "":
            row[k] = None
    if "dppo_row" in row:
        row["dppo_row"] = _dppo_row(row["dppo_row"])
    if "vat_code" in row:
        host = db.one("SELECT d.kind FROM entries e LEFT JOIN documents d ON d.id=e.doc_id WHERE e.id=? AND e.company_id=?", (entry_id, company_id)) or {}
        row["vat_code"] = check_vat_code(row["vat_code"], host.get("kind"))
    for k in ("amount", "pp", "op"):
        if k in row:
            row[k] = r2(row[k])
    for k in ("fc_amount", "vat_base"):
        if row.get(k) not in (None, ""):
            row[k] = r2(row[k])
    if "amount" in row and not row["amount"] and not row.get("fc_amount"):
        raise ValueError("Suma riadku nesmie byť nulová")
    before = db.one("SELECT * FROM entries WHERE id=? AND company_id=?", (entry_id, company_id))
    if not before:
        raise ValueError("Riadok neexistuje")
    if "date" in row:
        row["date"] = iso_day(row["date"], "Dátum riadka")
    if {"vat_code", "vat_part", "md", "d"} & set(row):       # kód DPH bez Z/D: daň je riadok na účte 343, ostatné základ
        code = row.get("vat_code", before["vat_code"])
        row["vat_part"] = vat_part_default(row.get("md", before["md"]), row.get("d", before["d"]), code, row.get("vat_part", before["vat_part"])) if code else None
    from . import unclear
    mine = unclear.opens(before) and not ({"md", "d"} & set(row) and not unclear.opens({**before, **row}))
    if mine and "ref" in row:           # nevyjasnený riadok má vlastný symbol; VS napísaný účtovníkom je údaj banky, podľa ktorého sa hľadá faktúra
        vs = row.pop("ref")
        db.run("UPDATE entries SET bank_vs=? WHERE id=?", (vs, entry_id))
        if vs != before["bank_vs"]:
            db.audit(actor, company_id, "update", "entry", entry_id, {"bank_vs": [before["bank_vs"], vs]})
    if row:
        db.update("entries", entry_id, row)
    if unclear.opens(before) or unclear.opens({**before, **row}):
        unclear.settle_symbol(company_id, entry_id, before)
        after = db.one("SELECT ref FROM entries WHERE id=?", (entry_id,))
        if after["ref"] != before["ref"]:
            row["ref"] = after["ref"]
    if before.get("bank_ok") and before["status"] == "draft" and any(k in row and row[k] != before.get(k) for k in ("md", "d", "amount", "partner_id", "ref", "date")):
        db.run("UPDATE entries SET bank_ok=NULL WHERE id=?", (entry_id,))        # schválený riadok návrhu sa zmenil: schváliť ho treba znova
    db.audit(actor, company_id, "update", "entry", entry_id,
             {k: [before.get(k), v] for k, v in row.items() if before.get(k) != v})


def vat_code(code: str) -> dict | None:
    return db.one("SELECT * FROM vat_codes WHERE code=?", (code,)) if code else None


def _pair_ref(doc: dict) -> str | None:
    """Párovací symbol opravnej faktúry: variabilný symbol pôvodnej faktúry (podľa jej čísla u toho istého partnera)."""
    if doc.get("pair_ref"):
        return doc["pair_ref"]
    meta = doc.get("meta")
    meta = json.loads(meta) if isinstance(meta, str) else (meta or {})
    number = (meta.get("corrects") or {}).get("number")
    if not number:
        return None
    o = db.one("SELECT vs FROM documents WHERE company_id=? AND kind=? AND partner_id IS ? AND ext_number=? AND id<>?",
               (doc.get("company_id"), doc.get("kind"), doc.get("partner_id"), number, doc.get("id") or 0))
    return (o and o["vs"]) or digits(number)


def build_invoice_entries(company: dict, doc: dict, lines: list[dict]) -> list[dict]:
    """Z riadkov faktúry (účet, základ, kód DPH, stredisko...) vyrobí riadky denníka.

    FP: MD náklad/majetok, D 321;  FV: MD 311, D výnos.  DPH podľa strany kódu:
    in  -> 343/321, out -> 311/343, rc (samozdanenie) -> 343/343 jedným riadkom,
    oss -> 311/343.8 (DPH iného štátu), none -> nič.
    """
    from . import vehicles
    kind = doc["kind"]
    counter = "321" if kind == "FP" else "311"
    # opravná faktúra sa v saldokonte páruje na pôvodnú faktúru (pair_ref); záporný základ = opačné strany účtov
    ref = _pair_ref(doc) or doc.get("vs") or doc.get("ext_number") or doc.get("number")
    book = booking(company["id"], doc)
    date = book["date"]
    out = []
    for ln in lines:
        base = r2(ln.get("base") if ln.get("base") is not None else ln.get("amount"))
        if not base:
            continue
        neg, base = base < 0, abs(base)
        code = vat_code(check_vat_code(ln.get("vat_code"), kind)) if company.get("vat_payer") else None
        if neg and code and code["side"] == "rc":
            # samozdanenie je jeden riadok 343 / 343 a znamienko neunesie: dobropis by daň aj odpočet zvýšil namiesto zníženia
            raise ValueError(f"Dobropis so samozdanením (kód {code['code']}) program nezaúčtuje sám - zaúčtuj ho ručne v denníku: zníženie dane 343 na MD, zníženie odpočtu 343 na D")
        acct = ln["account"]
        common = {"date": date, "partner_id": doc.get("partner_id"), "center_id": ln.get("center_id"),
                  "project_id": ln.get("project_id"), "ref": ref}
        text = ln.get("text") or doc.get("text") or ""
        if code and code["side"] == "oss":
            common = {**common, "vat_country": ln.get("country"), "vat_rate": ln.get("rate")}
        e = {**common, "text": text, "amount": base, "pp": ln.get("pp", 0), "op": ln.get("op", 0),
             "dppo_note": ln.get("dppo_note"),
             "vat_code": code["code"] if code else None, "vat_part": "Z" if code else None}
        e["md"], e["d"] = (acct, counter) if (kind == "FP") != neg else (counter, acct)
        out.append(e)
        # car = osobné auto, ktoré v evidencii ešte nie je: odpočet 50 % (§ 85n zákona o DPH), daňový podiel nákladu určí až evidencia
        veh = vehicles.get(company["id"], ln["vehicle_id"]) if ln.get("vehicle_id") else vehicles.UNLISTED if ln.get("car") and kind == "FP" else None
        if veh:
            e["vehicle_id"] = veh["id"]
        if not code or code["side"] == "none":
            if veh:                         # bez DPH: len daňovo uznaný podiel nákladu (dobropis ho znižuje)
                sp = vehicles.split(veh, base, 0, acct)
                e["pp"], e["dppo_row"] = (-sp["pp_base"] if neg else sp["pp_base"]), (sp["row"] if sp["pp_base"] else None)
            continue
        if code["side"] == "refund":        # zahraničná DPH: do nákladov na ten istý účet, riadok nesie štát a základ pre knihu vrátenia DPH
            e["vat_code"] = e["vat_part"] = None
            tax = abs(r2(ln["vat"])) if ln.get("vat") not in (None, "") else r2(base * (ln.get("rate") or 0) / 100)
            if not tax:
                raise ValueError("Pri kóde REF treba zadať sumu zahraničnej DPH")
            p = db.one("SELECT country, ic_dph FROM partners WHERE id=?", (doc.get("partner_id"),)) or {}
            country = (ln.get("country") or p.get("country") or (p.get("ic_dph") or "")[:2] or "").upper()
            if not country or country == "SK":
                raise ValueError("Pri kóde REF musí mať dodávateľ štát iný ako SK - vyplň Štát dodávateľa pri doklade alebo v adresári partnerov")
            t = {**common, "text": f"Zahraničná DPH {country} - {text}"[:200], "amount": tax, "vat_code": "REF", "vat_part": "D",
                 "vat_base": base, "vat_country": country, "pp": 0, "op": 0}
            t["md"], t["d"] = (acct, counter) if not neg else (counter, acct)
            out.append(t)
            continue
        tax = abs(r2(ln["vat"])) if ln.get("vat") not in (None, "") else r2(base * (ln.get("rate", code["rate"]) or 0) / 100)
        if veh:                             # vozidlo: čiastočný odpočet DPH a daňovo uznaný podiel podľa režimu vozidla
            if code["side"] != "in" and float(veh["vat_pct"]) < 100:
                raise ValueError("Čiastočný odpočet DPH pri vozidle je riešený len pre tuzemské nákupy - samozdanenie zaúčtuj ručne")
            sp = vehicles.split(veh if code["side"] == "in" else {**veh, "vat_pct": 100}, base, tax, acct)
            e["pp"], e["dppo_row"] = (-sp["pp_base"] if neg else sp["pp_base"]), (sp["row"] if sp["pp_base"] else None)
            if sp["nd"]:
                n = {**common, "text": f"Neodpočítaná DPH - {text}"[:200], "amount": sp["nd"], "vat_code": code["code"], "vat_part": "N",
                     "pp": -sp["pp_nd"] if neg else sp["pp_nd"], "dppo_row": sp["row"] if sp["pp_nd"] else None, "vehicle_id": veh["id"]}
                n["md"], n["d"] = (acct, counter) if not neg else (counter, acct)
                out.append(n)
            tax = sp["deduct"]
        if not tax:
            continue
        t = {**common, "text": f"DPH {code['rate']:g} % - {text}"[:200], "amount": tax, "vehicle_id": veh["id"] if veh else None,
             "vat_code": code["code"], "vat_part": "D"}
        if code["side"] == "in":
            t["md"], t["d"] = "343", counter
        elif code["side"] == "rc":
            t["md"], t["d"] = "343", "343"
        elif code["side"] == "oss":
            t["md"], t["d"] = counter, "343.800"
            t["text"] = f"DPH OSS {ln.get('country', '')} {ln.get('rate', 0):g} % - {text}"[:200]
        else:
            t["md"], t["d"] = counter, "343"
        if neg and t["md"] != t["d"]:
            t["md"], t["d"] = t["d"], t["md"]
        out.append(t)
    if book["vat_period"]:
        for t in out:
            if t.get("vat_code"):
                t["vat_period"] = book["vat_period"]
    return out


CASH_SERIES = {"in": "PPD", "out": "VPD"}       # príjmový a výdavkový pokladničný doklad majú vlastné číselné rady, druh dokladu ostáva PD
CASH_NAMES = {"PPD": "Príjmový pokladničný doklad", "VPD": "Výdavkový pokladničný doklad"}


def build_money_entries(company: dict, lines: list[dict], money: str, date: str, partner_id: int | None = None, currency: str = "EUR") -> list[dict]:
    """Riadky pokladničného dokladu alebo ručného bankového výpisu. Riadok: účet protistrany a príjem alebo výdaj (suma s DPH);
    peňažný účet (211, 221.x) doplní program: príjem MD peniaze / D účet, výdaj MD účet / D peniaze. S kódom DPH sa suma rozdelí
    na základ a daň (výdaj: kódy vstupu N.., príjem: kódy výstupu V..). Záporná suma = storno (strany sa otočia).
    Devízový účet (currency iné ako EUR): sumy sú v cudzej mene a na eurá ich prepočíta riadok denníka."""
    out = []
    for n, ln in enumerate(lines, 1):
        inc, exp = r2(ln.get("in")), r2(ln.get("out"))
        if not inc and not exp:
            continue
        if inc and exp:
            raise ValueError(f"Riadok {n}: vyplň príjem alebo výdaj, nie oboje")
        acct = plain(str(ln.get("account") or ""))
        if not acct:
            raise ValueError(f"Riadok {n}: chýba účet")
        if acct == plain(money):
            raise ValueError(f"Riadok {n}: účet protistrany je ten istý ako peňažný účet {money}")
        receipt, gross = bool(inc), inc or exp
        neg, gross = gross < 0, abs(gross)
        code = vat_code(check_vat_code(ln.get("vat_code"), "FV" if receipt else "FP")) if company.get("vat_payer") else None
        if code and code["side"] not in ("in", "out", "none"):
            raise ValueError(f"Riadok {n}: kód DPH {code['code']} (samozdanenie, OSS, vrátenie dane) sa v pokladničnom doklade nerieši - zaúčtuj ho v denníku")
        rate = float(code["rate"] or 0) if code and code["side"] != "none" else 0.0
        base = r2(gross / (1 + rate / 100)) if rate else gross
        tax = r2(gross - base)
        common = {"date": ln.get("date") or date, "partner_id": ln.get("partner_id") or partner_id, "center_id": ln.get("center_id"),
                  "project_id": ln.get("project_id"), "ref": digits(ln.get("vs")) if ln.get("vs") else None}
        text = (ln.get("text") or "").strip() or None
        parts = [(acct, base, "Z" if code else None, text)]
        if tax:
            parts.append(("343", tax, "D", f"DPH {rate:g} % - {text or ''}".rstrip(" -")[:200]))
        for a, amount, part, t in parts:
            e = {**common, "text": t, "vat_code": code["code"] if code else None, "vat_part": part}
            e["md"], e["d"] = (money, a) if receipt != neg else (a, money)
            if currency != "EUR":
                e.update(currency=currency, fc_amount=amount, amount=None)
            else:
                e["amount"] = amount
            out.append(e)
    return out


def post_document(company_id: int, doc_id: int, entries: list[dict] | None = None,
                  status: str = "posted", actor: str = "user") -> None:
    """Zapíše riadky dokladu. status='draft' = návrh (AI, import), 'posted' = zaúčtované."""
    doc = db.one("SELECT * FROM documents WHERE id=? AND company_id=?", (doc_id, company_id))
    if not doc:
        raise ValueError("Doklad neexistuje")
    if status == "posted" and entries is None and doc["kind"] == "BV":
        from . import bankrows          # daň z transakcií a poplatky brán jedným riadkom za mesiac
        bankrows.sum_rows(company_id, doc, actor)
    if status == "posted" and entries is None and doc["kind"] in ("FV", "ZV") and (doc["number"] or "").startswith("N" + doc["kind"]):
        from . import invoicing         # návrh faktúry s dočasným číslom: číslo z radu sa pridelí až teraz
        invoicing.issue_draft(db.one("SELECT * FROM companies WHERE id=?", (company_id,)), doc_id, actor)
        return
    if entries is not None:
        db.run("DELETE FROM entries WHERE doc_id=?", (doc_id,))
        foreign = (doc.get("currency") or "EUR").upper() != "EUR" and doc.get("fx_rate")
        day = booking(company_id, doc)["date"]
        for e in entries:
            if foreign and not e.get("currency") and not e.get("fx_of"):       # riadky dokladu v cudzej mene sú v mene dokladu
                e = {**e, "currency": doc["currency"], "fc_amount": e.get("amount"), "amount": None, "fx_rate": doc["fx_rate"], "_fc_all": True}
            add_entry(company_id, {**e, "doc_id": doc_id, "status": status,
                                   "date": e.get("date") or day}, actor)
    else:
        db.run("UPDATE entries SET status=? WHERE doc_id=?", (status, doc_id))
    if status == "posted":
        db.run("UPDATE documents SET status='posted', posted_by=?, posted_at=CURRENT_TIMESTAMP WHERE id=?",
               (actor, doc_id))
        db.audit(actor, company_id, "post", "document", doc_id)
        from . import unclear
        unclear.check_clears(company_id, doc_id)
        db.run("SAVEPOINT vyjasnenie")          # hotové návrhy vyjasnenia k čakajúcim platbám sú pomoc, ich chyba nesmie zastaviť zaúčtovanie dokladu
        try:
            unclear.offer(company_id, doc_id)
        except Exception as err:
            db.run("ROLLBACK TO vyjasnenie")
            print(f"Návrh vyjasnenia k dokladu {doc_id} sa nepodaril: {err}")
        db.run("RELEASE vyjasnenie")
        if doc["kind"] == "BV" and "learn_ibans" in (doc.get("meta") or ""):
            from . import bank          # účty platiteľov z riadkov spárovaných VS a sumou (bank.learn_ibans)
            bank.learn_ibans(company_id, doc_id, actor)
    else:
        db.run("UPDATE documents SET status='proposed' WHERE id=?", (doc_id,))
        if doc["status"] == "posted":
            from . import unclear
            unclear.withdraw(company_id, doc_id, actor)
    # nepotvrdzuje: potvrdenie patrí celej požiadavke, inak by uzávierka roka alebo import po páde ostali napoly


def _jwhere(company_id: int, f: dict) -> tuple[str, list]:
    where, args = ["e.company_id=?"], [company_id]
    if f.get("date_from"):
        where.append("e.date>=?"); args.append(f["date_from"])
    if f.get("date_to"):
        where.append("e.date<=?"); args.append(f["date_to"])
    if f.get("account"):
        exact, acc = account_filter(f["account"])
        where.append("(e.md = ? OR e.d = ?)" if exact else "(e.md LIKE ? OR e.d LIKE ?)"); args += [acc if exact else acc + "%"] * 2
    if f.get("partner_id"):
        where.append("e.partner_id=?"); args.append(f["partner_id"])
    if f.get("center_id"):
        where.append("(e.center_id=? OR e.project_id=?)"); args += [f["center_id"]] * 2
    if f.get("doc_id"):
        where.append("e.doc_id=?"); args.append(f["doc_id"])
    if f.get("status") == "unclear":        # riadky na 378.999 a 379.999, ktoré ešte nikto nevyjasnil
        from . import unclear
        where.append(f"e.id IN (SELECT e.id FROM entries e LEFT JOIN documents x ON x.id=e.doc_id WHERE e.company_id=? AND {unclear.OPENS} AND abs(e.amount - {unclear.CLEARED}) >= 0.005)")
        args.append(company_id)
    elif f.get("status"):
        where.append("e.status=?"); args.append(f["status"])
    if f.get("q"):
        where.append("(e.text LIKE ? OR d.number LIKE ? OR d.ext_number LIKE ? OR p.name LIKE ?)")
        args += [f"%{f['q']}%"] * 4
    return " AND ".join(where), args


_JFROM = """FROM entries e LEFT JOIN documents d ON d.id=e.doc_id
              LEFT JOIN partners p ON p.id=e.partner_id
              LEFT JOIN centers c ON c.id=e.center_id LEFT JOIN centers z ON z.id=e.project_id
              LEFT JOIN vehicles vh ON vh.id=e.vehicle_id"""


def journal(company_id: int, f: dict) -> list[dict]:
    """Riadky denníka vzostupne podľa dátumu. tail=N vráti posledných N riadkov filtra (denník sa otvára na konci)."""
    where, args = _jwhere(company_id, f)
    tail = int(f.get("tail") or 0)
    order = "e.date DESC, e.doc_id DESC, e.id DESC" if tail else "e.date, e.doc_id, e.id"
    sql = f"""SELECT e.*, d.ver AS doc_ver, d.number AS doc_number, d.kind AS doc_kind, d.ext_number, d.file_name,
                     d.created_by AS doc_created_by, d.posted_by, d.posted_at, d.source AS doc_source,
                     p.name AS partner, c.code AS center, z.code AS project, vh.plate AS vehicle
              {_JFROM} WHERE {where} ORDER BY {order} LIMIT ?"""
    rows = db.q(sql, [*args, tail or int(f.get("limit") or 2000)])
    from . import unclear
    unclear.mark(company_id, rows)
    return rows[::-1] if tail else rows


def pairing(company_id: int, entries: list[dict]) -> None:
    """Riadky platobného dokladu (výpis, pokladnica, interný doklad) doplní o `pair`: s ktorou položkou saldokonta sa riadok páruje.
    state: paired (položka má faktúru; doc_id, doc_number, balance = čo je na položke otvorené zo zaúčtovaných riadkov),
    no_invoice (saldokontný účet, ale k partnerovi a symbolu nie je faktúra - preddavok alebo zlý symbol),
    incomplete (saldokontný účet bez partnera alebo bez symbolu), unmatched (nevyjasnený riadok na 378.999 alebo 379.999; candidates = položky,
    ktoré mohol uhradiť), cleared (vyjasnil ho interný doklad docs), clears (riadok interného dokladu, ktorý vyjasňuje riadok ref dokladu doc_id)."""
    from . import unclear
    items = open_items(company_id, only_open=False)
    by_key = {(i["account"], i["partner_id"], i["ref"]): i for i in items}
    gw = gateways(company_id)
    old = lambda e: "395" in (synth(e["md"]), synth(e["d"]))       # riadok na 395 zo staršej verzie alebo napísaný rukou: ponúkne položky rovnako
    todo = any(unclear.opens(e) and not e.get("cleared_by") or old(e) for e in entries)
    its = unclear.Index(unclear.items(company_id) if todo else [])
    returns = unclear.rows(company_id) if todo else []
    for e in entries:
        e["pair"] = None
        if unclear.opens(e) or old(e):
            # nevyjasnený riadok: kým nie je zaúčtovaný, účet sa mení tu; potom ho vyjasní interný doklad (cleared_by)
            e["pair"] = ({"state": "cleared", "docs": e["cleared_by"]} if e.get("cleared_by") and abs(e.get("left") or 0) < 0.005 else
                         {"state": "unmatched", "side": "md" if e["md"] in (UNCLEAR_OUT, "395") else "d", "docs": e.get("cleared_by") or [], "proposal": e.get("proposal"),
                          "candidates": unclear.candidates(e, its, returns)})
            continue
        if e.get("clears_id"):
            src = db.one("SELECT e.ref, e.doc_id, d.number FROM entries e LEFT JOIN documents d ON d.id=e.doc_id WHERE e.id=?", (e["clears_id"],))
            if src and not any(synth(e[s]) in SALDO_ACCOUNTS and not no_party(e[s], gw) for s in ("md", "d")):
                e["pair"] = {"state": "clears", "ref": src["ref"], "doc_id": src["doc_id"]}
                continue
            e["clears_ref"], e["clears_doc"] = (src or {}).get("ref"), (src or {}).get("doc_id")
        sides = [(s, e[s]) for s in ("md", "d") if _has_party(e[s], SALDO_ACCOUNTS, gw)]
        if sides:
            side, acct = sides[0]
            ref = e.get("ref_d") if side == "d" and e.get("ref_d") else e.get("ref")
            it = by_key.get((acct, e["partner_id"], ref)) if ref else None
            if not e["partner_id"] or not ref:
                e["pair"] = {"state": "incomplete", "account": acct}
            elif it and it["doc_number"] and it["doc_id"] != e["doc_id"]:
                e["pair"] = {"state": "paired", "account": acct, "doc_id": it["doc_id"], "doc_number": it["doc_number"], "balance": it["balance"]}
            elif it and it["doc_number"]:
                e["pair"] = None            # riadok položku sám zakladá (interný doklad)
            else:           # zálohové faktúry sa neúčtujú: platba na 324 / 314 sa páruje s dokladom ZV / ZP podľa VS
                z = db.one("SELECT id, number FROM documents WHERE company_id=? AND kind IN ('ZV','ZP') AND vs=? AND partner_id IS ? AND status='posted'",
                           (company_id, ref, e["partner_id"])) if synth(acct) in ("324", "314") else None
                e["pair"] = ({"state": "paired", "account": acct, "doc_id": z["id"], "doc_number": z["number"], "balance": None} if z
                             else {"state": "no_invoice", "account": acct})


def pair_symbol(company_id: int, md: str, d: str, partner_id: int | None, ref) -> str | None:
    """Symbol úhrady zapísanej v denníku rukou (321, 325, 324, 379 na MD alebo 311, 314, 315, 378 na D): medzery na okrajoch sa odstránia
    a symbol napísaný inak (2026-0077, 0 na začiatku) sa zmení na symbol položky toho istého partnera, ak je taká práve jedna."""
    ref = str(ref or "").strip() or None
    acct = md if _has_party(md, PAYABLE) else d if _has_party(d, RECEIVABLE, gateways(company_id)) else None
    if not ref or not acct or not partner_id or not re.fullmatch(r"[\d\s./-]+", ref):
        return ref
    bare = lambda x: re.sub(r"\D", "", x).lstrip("0")
    known = {r["ref"] for r in db.q("SELECT DISTINCT ref FROM entries WHERE company_id=? AND partner_id=? AND (md=? OR d=?) AND coalesce(ref,'')<>'' AND status='posted'",
                                    (company_id, partner_id, acct, acct))}
    same = [k for k in known if re.fullmatch(r"[\d\s./-]+", k) and bare(k) == bare(ref)]
    return ref if ref in known or len(same) != 1 or not bare(ref) else same[0]


def paid_twice(company_id: int, rows: list[dict], skip_id: int | None = None, whole_doc: bool = False) -> str | None:
    """Otázka pred spárovaním ďalšej platby s faktúrou, ktorú už uhradila iná platba (aj neschválená) a nový riadok by ju preplatil.
    None = netreba sa pýtať. Skutočné preplatky existujú, preto otázka, nie zákaz. Faktúra v cudzej mene sa posudzuje v tej mene (suma v mene
    riadkov, kurzové rozdiely sa nerátajú); kde sú na tom istom symbole riadky v rôznych menách, program sa nepýta - porovnať ich nevie.
    whole_doc: skip_id je doklad, ktorého riadky sa nerátajú (schvaľovanie riadkov výpisu)."""
    out, gw = [], gateways(company_id)
    for r in rows:
        md, d, ref = plain(r.get("md")), plain(r.get("d")), str(r.get("ref") or "").strip()
        if r.get("ref_d") and _has_party(d, RECEIVABLE, gw) and not _has_party(md, PAYABLE):
            ref = str(r["ref_d"]).strip()
        cur = str(r.get("currency") or "EUR").upper()
        amount = to_num(r.get("amount")) if cur == "EUR" else to_num(r.get("fc_amount"))
        side, acct = ("md", md) if _has_party(md, PAYABLE) else ("d", d) if _has_party(d, RECEIVABLE, gw) else (None, None)
        if not side or not ref or not r.get("partner_id") or not amount or amount <= 0 or r.get("fx_of"):
            continue
        bill, paid, by, inv, mixed = 0.0, 0.0, [], None, False
        for e in db.q("""SELECT e.id, e.doc_id, e.md, e.d, e.amount, e.currency, e.fc_amount, e.ref, e.ref_d, x.kind, x.number FROM entries e JOIN documents x ON x.id=e.doc_id
                         WHERE e.company_id=? AND e.partner_id=? AND (e.md=? OR e.d=?) AND (e.ref=? OR e.ref_d=?) AND e.fx_of IS NULL AND coalesce(x.source, '')<>'uzavierka'""",
                      (company_id, r["partner_id"], acct, acct, ref, ref)):
            for s_ in ("md", "d"):
                if (e["doc_id"] if whole_doc else e["id"]) == skip_id or e[s_] != acct or ((e["ref_d"] if s_ == "d" and e["ref_d"] else e["ref"]) != ref):
                    continue
                if (e["currency"] or "EUR").upper() != cur:
                    mixed = True
                    continue
                val = e["amount"] if cur == "EUR" else (e["fc_amount"] or 0)
                if e["kind"] in ("FP", "FV") or s_ != side:      # faktúra, jej dobropis, počiatočný stav
                    bill += val if s_ != side else -val
                    inv = inv or (e["number"] if s_ != side else None)
                else:
                    paid += val; by.append(e["number"])
        if inv and by and not mixed and paid + amount > bill + 0.005:
            unit = "" if cur == "EUR" else f" {cur}"
            out.append(f"Faktúra {inv} (VS {ref}) je už uhradená dokladom {', '.join(dict.fromkeys(by))}: {paid:.2f} z {bill:.2f}{unit}. S ďalšou platbou {amount:.2f}{unit} bude preplatená o {paid + amount - bill:.2f}{unit}. Spárovať aj tak?")
    return "\n".join(dict.fromkeys(out)) or None


def books_from(company_id: int, sure: bool = False) -> str | None:
    """Prvý deň prvého účtovného roka vedeného v programe pri firme prevzatej z iného softvéru: rok prvého dokladu počiatočných stavov
    zapísaného rukou alebo importom. Kým počiatočné stavy nie sú zapísané a pred účtovným rokom firmy nie je nič zaúčtované, je to
    odhadom účtovný rok firmy (sure=True odhad vynechá). None = program vedie aj skoršie roky."""
    ps = db.one("SELECT MIN(coalesce(date_tax, date_issue)) AS d FROM documents WHERE company_id=? AND kind='PS' AND coalesce(source,'')<>'uzavierka'", (company_id,))["d"]
    if ps:
        return f"{ps[:4]}-01-01"
    y = (db.one("SELECT year FROM companies WHERE id=?", (company_id,)) or {}).get("year")
    if sure or not y or db.one("SELECT 1 AS x FROM entries WHERE company_id=? AND status='posted' AND date<? LIMIT 1", (company_id, f"{y}-01-01")):
        return None
    return f"{y}-01-01"


def booking(company_id: int, doc: dict) -> dict:
    """Ku ktorému dňu a do ktorého obdobia DPH idú riadky faktúry. Bežne podľa dodania.
    Faktúra s dodaním pred prvým rokom vedeným v programe sa účtuje v prvom roku k dňu, ktorý zvolí účtovník (meta.book; bez voľby
    deň vystavenia, najskôr 1. január); deň dodania ostáva na doklade. Obdobie DPH volí účtovník, bez voľby ostáva podľa dodania."""
    natural = doc.get("date_tax") or doc.get("date_issue")
    first = books_from(company_id) if doc.get("kind") in ("FP", "FV") and natural else None
    if first and (doc.get("date_issue") or natural) < first:        # aj vystavená v minulom roku: bez počiatočných stavov môže ísť o firmu, ktorá v programe vedie aj ten rok
        first = books_from(company_id, sure=True)
    if not first or natural >= first:
        return {"date": natural, "vat_period": None, "first": None}
    meta = doc.get("meta")
    book = ((json.loads(meta) if isinstance(meta, str) else meta) or {}).get("book") or {}
    return {"date": max(book.get("date") or doc.get("date_issue") or first, first), "vat_period": book.get("vat_period"), "first": first, "chosen": bool(book.get("date"))}


def book_choice(company_id: int, doc: dict, data: dict) -> dict:
    """Voľba účtovníka z požiadavky (book_date, vat_period) pri faktúre s dodaním pred prvým rokom v programe, overená; nezadané ostáva."""
    first = booking(company_id, doc)["first"]
    meta = doc.get("meta")
    book = dict(((json.loads(meta) if isinstance(meta, str) else meta) or {}).get("book") or {})
    if first and data.get("book_date"):
        day = iso_day(data["book_date"], "Dátum účtovania")
        if day < first:
            raise ValueError(f"Dátum účtovania musí byť v roku, ktorý sa v programe vedie - najskôr {'.'.join(reversed(first.split('-')))}")
        book["date"] = day
    if first and "vat_period" in data:
        book["vat_period"] = _period(data["vat_period"])
        if book["vat_period"] and book["vat_period"] < (doc.get("date_tax") or doc["date_issue"])[:7]:
            raise ValueError("Obdobie DPH nemôže byť pred dodaním")
    return book


def journal_stats(company_id: int, f: dict) -> dict:
    where, args = _jwhere(company_id, f)
    r = db.one(f"SELECT COUNT(*) AS n, COALESCE(SUM(e.amount), 0) AS amount {_JFROM} WHERE {where}", args)
    return {"count": r["n"], "amount": r2(r["amount"])}


# Pohľad klienta "aj s návrhmi": zaúčtované riadky a návrhy, okrem návrhov faktúr, ktoré ešte neboli vystavené (dočasné číslo NFV, NZV)
_ROWS_ALL = "({e}status='posted' OR {e}doc_id NOT IN (SELECT id FROM documents WHERE kind IN ('FV', 'ZV') AND number LIKE 'N' || kind || '%'))"


def balances(company_id: int, date_to: str | None = None, date_from: str | None = None,
             center_id: int | None = None, synthetic: bool = False, closing: bool = False, all_rows: bool = False, _depth: int = 0) -> dict[str, dict]:
    """Obratová predvaha: {účet: ps, md, d, ks}. KS kladný = zostatok na MD. all_rows = aj riadky návrhov (prehľad pre klienta)."""
    where, args = ["company_id=?", _ROWS_ALL.format(e="") if all_rows else "status='posted'"], [company_id]
    if date_to:
        where.append("date<=?"); args.append(date_to)
    if center_id:
        where.append("(center_id=? OR project_id=?)"); args += [center_id, center_id]
    year_start = f"{(date_from or date_to)[:4]}-01-01" if (date_from or date_to) else None
    if year_start:      # staršie roky sú v počiatočných stavoch daného roka, nie v jeho pohyboch
        where.append("date>=?"); args.append(year_start)
    rows = db.q(f"SELECT md, d, amount, date, doc_id FROM entries WHERE {' AND '.join(where)}", args)
    special = db.q("SELECT id, kind, source, date_tax FROM documents WHERE company_id=? AND kind IN ('PS','UZ')", (company_id,))
    kinds = {r["id"]: r["kind"] for r in special}
    ps_docs = {i for i, k in kinds.items() if k == "PS"}
    if not closing:     # uzávierkové zápisy (710, 702) by vynulovali všetky účty
        rows = [r for r in rows if kinds.get(r["doc_id"]) != "UZ"]
    if year_start:      # obdobie cez koniec uzavretého roka: počiatočné stavy neskoršieho roka z uzávierky by sa pripočítali k zápisom staršieho
        later_ps = {r["id"] for r in special if r["kind"] == "PS" and r["source"] == "uzavierka" and (r["date_tax"] or "")[:4] > year_start[:4]}
        rows = [r for r in rows if r["doc_id"] not in later_ps]
    out: dict[str, dict] = {}

    def acc(a):
        a = synth(a) if synthetic else a
        return out.setdefault(a, {"ps": 0.0, "md": 0.0, "d": 0.0})

    for r in rows:
        opening = r["doc_id"] in ps_docs or (date_from and r["date"] < date_from)
        if opening:
            acc(r["md"])["ps"] += r["amount"]
            acc(r["d"])["ps"] -= r["amount"]
        else:
            acc(r["md"])["md"] += r["amount"]
            acc(r["d"])["d"] += r["amount"]
    if year_start and not center_id and _depth < 12 and provisional_opening(company_id, int(year_start[:4])):
        # Predošlý rok má zápisy a nie je uzavretý: súvahové účty sa prenesú predbežne z jeho konečných stavov a jeho výsledok ide na 431,
        # presne ako to urobí uzávierka. Bez toho by banka, saldokontné účty aj súvaha nového roka začínali od nuly.
        y = int(year_start[:4])
        prev = balances(company_id, f"{y - 1}-12-31", f"{y - 1}-01-01", synthetic=synthetic, all_rows=all_rows, _depth=_depth + 1)
        result = 0.0
        for a, v in prev.items():
            if a[:1] in "01234":
                acc(a)["ps"] += v["ks"]
            elif a[:1] in "56":
                result += v["ks"]
        if abs(result) >= 0.005:
            acc("431")["ps"] += result          # zisk má zostatok na strane Dal (záporný KS výnosov prevyšuje náklady)
    for a, v in out.items():
        v["ps"], v["md"], v["d"] = r2(v["ps"]), r2(v["md"]), r2(v["d"])
        v["ks"] = r2(v["ps"] + v["md"] - v["d"])
    return dict(sorted(out.items()))


def provisional_opening(company_id: int, year: int) -> bool:
    """Rok nemá doklad počiatočných stavov a pred ním sú zaúčtované zápisy: počiatočné stavy sa berú predbežne z konečných stavov predošlého roka."""
    if db.one("SELECT 1 AS x FROM documents WHERE company_id=? AND kind='PS' AND substr(coalesce(date_tax, date_issue),1,4)=? LIMIT 1", (company_id, str(year))):
        return False
    return bool(db.one("SELECT 1 AS x FROM entries WHERE company_id=? AND status='posted' AND date<? LIMIT 1", (company_id, f"{year}-01-01")))


def trial_balance(company_id: int, date_from: str | None, date_to: str | None, center_id: int | None = None, groups: bool = False):
    """Obratová predvaha po účtoch. groups=True (obrazovka hlavnej knihy): syntetický účet, ktorý má analytiky, dostane
    súčtový riadok (total) a jeho zápisy bez analytiky sa ukážu ako analytika 000 - riadok 311 je potom vždy súčet a
    neskoršie zavedenie analytík nemení význam starších zápisov. Bez groups ostáva jeden riadok na účet (exporty, API)."""
    names = {a["number"]: a["name"] for a in db.q("SELECT number, name FROM accounts WHERE company_id=?", (company_id,))}
    bal = balances(company_id, date_to, date_from, center_id)
    rows = [{"account": a, "name": names.get(a, names.get(synth(a), "")), **v}
            for a, v in bal.items() if not a.startswith("7")]
    if groups:
        split = {synth(r["account"]) for r in rows if "." in r["account"]}
        out = []
        for s in sorted({synth(r["account"]) for r in rows}):
            mine = [r for r in rows if synth(r["account"]) == s]
            if s not in split:
                out += mine
                continue
            out.append({"account": s, "name": names.get(s, ""), "total": True, **{k: r2(sum(r[k] for r in mine)) for k in ("ps", "md", "d", "ks")}})
            out += [{**r, "account": f"{s}.{BARE}", "bare": True} if r["account"] == s else r for r in mine]
        rows = out
    return {"rows": rows,
            "check": {"sum_ks": r2(sum(v["ks"] for a, v in bal.items())),
                      "sum_md": r2(sum(v["md"] for v in bal.values())), "sum_d": r2(sum(v["d"] for v in bal.values()))}}


def account_ledger(company_id: int, account: str, date_from: str | None, date_to: str | None, limit: int = 0) -> dict:
    """Pohyby účtu (aj syntetiky so všetkými analytikami) s počiatočným stavom k date_from a priebežným zostatkom.
    limit=N vráti len posledných N riadkov (obraty a stavy sú vždy za celé obdobie); count je počet všetkých riadkov,
    carried zostatok pred prvým vráteným riadkom: účet s desaťtisícmi zápisov)."""
    date_from = date_from or f"{(date_to or dt.date.today().isoformat())[:4]}-01-01"
    bal = balances(company_id, date_to, date_from)
    exact, acc = account_filter(account)                # 311.000 = len zápisy na 311 bez analytiky; 311.1 = presne tento účet, nie 311.100
    hit = (lambda a: a == acc) if exact else (lambda a: (a or "").startswith(acc))
    ps = r2(sum(v["ps"] for a, v in bal.items() if hit(a)))
    rows = [r for r in journal(company_id, {"account": account, "date_from": date_from, "date_to": date_to,
                                            "status": "posted", "limit": 200000}) if r["doc_kind"] not in ("PS", "UZ") and (hit(r["md"]) or hit(r["d"]))]
    run, md, d = ps, 0.0, 0.0
    for r in rows:
        side_md, side_d = hit(r["md"]), hit(r["d"])
        r["turn_md"] = r["amount"] if side_md else 0
        r["turn_d"] = r["amount"] if side_d else 0
        r["counter"] = r["d"] if side_md else r["md"]
        md, d = md + r["turn_md"], d + r["turn_d"]
        run = r2(run + r["turn_md"] - r["turn_d"])
        r["running"] = run
    count, carried = len(rows), ps
    if limit and count > limit:
        carried, rows = rows[-limit - 1]["running"], rows[-limit:]
    return {"account": account, "date_from": date_from, "date_to": date_to, "ps": ps, "md": r2(md), "d": r2(d), "ks": run, "count": count, "carried": carried, "rows": rows}


def t_accounts(company_id: int, date_from: str, date_to: str, prefix: str = "") -> list[dict]:
    """Účty v tvare T: počiatočný stav, zápisy na MD a D, obraty a konečný stav."""
    names = {a["number"]: a["name"] for a in db.q("SELECT number, name FROM accounts WHERE company_id=?", (company_id,))}
    bal = {a: v for a, v in balances(company_id, date_to, date_from).items() if a.startswith(prefix) and not a.startswith("7")}
    split = {synth(a) for a in names if "." in a}        # účty, ktoré majú analytiky: ich T je len časť bez analytiky (NNN.000)
    out = {a: {"account": a + ".000" if a in split else a, "bare": a in split, "name": names.get(a, names.get(synth(a), "")), **v, "md_rows": [], "d_rows": []}
           for a, v in bal.items()}
    for r in db.q("""SELECT e.date, e.md, e.d, e.amount, e.text, d.number AS doc, d.kind FROM entries e
                     LEFT JOIN documents d ON d.id=e.doc_id WHERE e.company_id=? AND e.status='posted'
                     AND e.date BETWEEN ? AND ? ORDER BY e.date, e.id""", (company_id, date_from, date_to)):
        if r["kind"] in ("PS", "UZ"):
            continue
        for side, other in (("md", "d"), ("d", "md")):
            if r[side] in out:
                out[r[side]][side + "_rows"].append({"date": r["date"], "doc": r["doc"], "counter": r[other], "amount": r["amount"], "text": r["text"]})
    return list(out.values())


YEAR_CLOSED = "Rok je uzavretý - partner a VS zaúčtovaných riadkov sa menia len do uzavretia roka (Závierka a daň, Uzávierka roka, Zrušiť uzávierku)"
HEADER_KINDS = ("FP", "ZP", "ID", "PD", "MZ", "PS", "BV", "EK")


def update_document_header(company_id: int, doc_id: int, patch: dict, actor: str = "user", force: bool = False) -> dict:
    """Oprava hlavičky dokladu po založení: partner, číslo dokladu, VS, dátumy vystavenia, dodania a splatnosti, text,
    pri nezaúčtovanom doklade aj suma. Riadky denníka idú s hlavičkou: riadky s pôvodným dátumom dokladu dostanú nový
    dátum (a tým aj obdobie DPH), riadky s pôvodným partnerom nového partnera a riadky s pôvodným párovacím symbolom nový.
    Zámok obdobia platí pre pôvodný aj nový dátum. Vráti {"changed": [...]} alebo {"needs_confirm": text}, keď by zmena
    VS odpárovala úhradu a force nie je zapnuté."""
    doc = db.one("SELECT * FROM documents WHERE id=? AND company_id=?", (doc_id, company_id))
    if not doc:
        raise ValueError("Doklad neexistuje")
    if doc["kind"] not in HEADER_KINDS and not is_external(doc):
        raise ValueError("Vystavená faktúra sa neopravuje v hlavičke: návrh sa upraví vo formulári faktúry, vystavená faktúra opravnou faktúrou")
    new = {}
    for k in ("date_issue", "date_tax", "date_due"):
        if k in patch:
            v = (patch[k] or "").strip() or None
            if v:
                dt.date.fromisoformat(v)
            elif k != "date_due":
                raise ValueError("Dátum vystavenia a dátum dodania nemôžu ostať prázdne")
            new[k] = v
    if "partner_id" in patch:
        new["partner_id"] = patch["partner_id"] or None
        if new["partner_id"] and not db.one("SELECT 1 AS x FROM partners WHERE id=? AND company_id=?", (new["partner_id"], company_id)):
            raise ValueError("Partner neexistuje")
    if "ext_number" in patch:
        new["ext_number"] = " ".join(str(patch["ext_number"] or "").split()) or None
    if "vs" in patch:                               # prázdny VS sa odvodí z čísla dokladu, tak ako pri založení
        new["vs"] = digits(str(patch["vs"] or "").strip() or new.get("ext_number", doc["ext_number"]))
    elif new.get("ext_number", doc["ext_number"]) != doc["ext_number"] and (doc["vs"] or None) == digits(doc["ext_number"]):
        new["vs"] = digits(new["ext_number"])       # VS bol odvodený z pôvodného čísla, ide s novým číslom
    if "text" in patch:
        new["text"] = " ".join(str(patch["text"] or "").split()) or None
    if "total" in patch and r2(patch["total"]) != r2(doc["total"] or 0):
        if doc["status"] == "posted":
            raise ValueError("Suma zaúčtovaného dokladu je daná jeho riadkami - oprav riadky v denníku")
        new["total"] = r2(patch["total"])
    new = {k: v for k, v in new.items() if v != doc[k]}
    after = {**doc, **new}
    vat_rows, vat_to = None, None
    meta_what = []
    if "corrects" in patch and (doc["kind"] == "FP" or is_external(doc)):
        # opravná faktúra (dobropis): číslo pôvodnej faktúry - kontrolný výkaz oddiel C a párovanie s ňou v saldokonte (_pair_ref)
        meta = json.loads(doc["meta"] or "{}")
        num = " ".join(str(patch["corrects"] or "").split())
        seen = (meta.get("read") or {}).get("credit_of") if isinstance(meta.get("read"), dict) else None
        if num != ((meta.get("corrects") or {}).get("number") or (seen or {}).get("ext_number") or (seen or {}).get("number") or ""):
            meta = {**meta, "corrects": {"number": num}} if num else {k: v for k, v in meta.items() if k != "corrects"}
            if not num and isinstance(meta.get("read"), dict):
                meta["read"] = {k: v for k, v in meta["read"].items() if k != "credit_of"}      # zrušený odkaz sa nevráti cez prečítaný údaj
            new["meta"] = after["meta"] = json.dumps(meta, ensure_ascii=False)
            meta_what.append("corrects")
    if booking(company_id, after)["first"]:     # dodanie pred prvým rokom v programe: dátum účtovania a obdobie DPH volí účtovník
        meta = json.loads(after["meta"] or "{}")
        book = book_choice(company_id, after, patch)
        if book != (meta.get("book") or {}):
            new["meta"] = after["meta"] = json.dumps({**meta, "book": book}, ensure_ascii=False)
            meta_what.append("book")
    elif "vat_period" in patch:           # odpočet dane z neskoro doručenej faktúry v neskoršom období (riadky s kódom DPH na vstupe)
        vat_rows, vat_to = _late_deduction(company_id, doc, after, patch["vat_period"])
    if not new and not vat_rows:
        return {"changed": []}
    if after["date_issue"][:4] != doc["date_issue"][:4]:       # iný rok = iný číselný rad: návrh dostane nové číslo, zaúčtovaný doklad číslo nemení
        if doc["status"] == "posted":
            raise ValueError(f"Dátum vystavenia zaúčtovaného dokladu nemožno presunúť do iného roka: číslo {doc['number']} je z radu roka {doc['date_issue'][:4]}. Vráť doklad do návrhu, potom dostane číslo z radu nového roka")
        cash = (json.loads(doc["meta"]) if doc["meta"] else {}).get("cash")
        new["number"] = after["number"] = next_number(company_id, CASH_SERIES[cash] if doc["kind"] == "PD" and cash else EXTERNAL_SERIES if is_external(doc) else doc["kind"], after["date_issue"], doc_id)
    if doc["kind"] == "FP" and after["ext_number"] and ("ext_number" in new or "partner_id" in new):
        dup = same_invoice(company_id, after["partner_id"], after["ext_number"], doc_id) if after["partner_id"] else None
        if dup:
            raise ValueError(f"Faktúra č. {after['ext_number']} od tohto partnera už je v programe ako doklad {dup['number']}")
    if is_external(doc) and after["ext_number"] and "ext_number" in new:
        dup = issued_twice(company_id, after["ext_number"], doc_id)
        if dup:
            raise ValueError(f"Vystavená faktúra č. {after['ext_number']} už je v programe ako doklad {dup['number']}")
    ref_of = lambda d: _pair_ref(d) or d.get("vs") or d.get("ext_number") or d.get("number")
    old_ref, new_ref = ref_of(doc), ref_of(after)
    was, now = booking(company_id, doc), booking(company_id, after)
    old_date, new_date = was["date"], now["date"]
    locked = (db.one("SELECT locked_until FROM companies WHERE id=?", (company_id,)) or {}).get("locked_until") or ""
    # partner a VS (dodatočné párovanie) sa v zamknutom období menia, kým rok nie je uzavretý, potom nie; číslo faktúry a dátumy sa v zamknutom období nemenia
    closed = db.one("SELECT 1 AS x FROM documents WHERE company_id=? AND kind='UZ' AND substr(date_tax,1,4)>=?", (company_id, min(old_date, new_date)[:4]))
    if closed and doc["status"] == "posted" and set(new) & {"partner_id", "vs"}:
        raise ValueError(YEAR_CLOSED)
    if locked and (set(new) - {"text", "date_due", "total", "partner_id", "vs"}) and (old_date <= locked or new_date <= locked):
        raise ValueError("Obdobie je zamknuté - v doklade so zamknutým dátumom sa dá opraviť len text, splatnosť a do uzavretia roka partner a VS (Nastavenia, Zamknuté do)")
    vlock = (db.one("SELECT vat_locked_until FROM companies WHERE id=?", (company_id,)) or {}).get("vat_locked_until") or ""
    if vlock and (set(new) & {"date_tax", "date_issue", "partner_id", "ext_number"} or "corrects" in meta_what):
        # uzavreté obdobie DPH: dátum dodania, partner a číslo faktúry dokladu so zaúčtovanou DPH sú v podanom priznaní a kontrolnom výkaze
        inside = db.one("""SELECT 1 AS x FROM entries WHERE doc_id=? AND status='posted' AND vat_code IS NOT NULL
                           AND coalesce(vat_period || '-01', ?) <= ? LIMIT 1""", (doc_id, doc["date_tax"] or doc["date_issue"], vlock))
        moving = (after["date_tax"] or after["date_issue"]) <= vlock and db.one("SELECT 1 AS x FROM entries WHERE doc_id=? AND status='posted' AND vat_code IS NOT NULL AND vat_period IS NULL LIMIT 1", (doc_id,))
        if inside or moving:
            from .vat import VAT_LOCKED
            raise ValueError(VAT_LOCKED)
    if old_ref != new_ref and not force:
        paid = db.one("""SELECT COUNT(*) AS n FROM entries WHERE company_id=? AND status='posted' AND ref=? AND (doc_id IS NULL OR doc_id<>?)
                         AND partner_id IS ? AND (substr(md,1,3) IN ('311','321','314','324') OR substr(d,1,3) IN ('311','321','314','324'))""",
                      (company_id, old_ref, doc_id, doc["partner_id"]))["n"]
        if paid:
            return {"needs_confirm": f"S pôvodným symbolom {old_ref} je už spárovaná úhrada alebo iný zápis (riadkov: {paid}). Po zmene na {new_ref or 'prázdny'} sa v saldokonte odpárujú. Zmeniť napriek tomu?"}
    moved_partner = []
    if "partner_id" in new and doc["partner_id"] and new["partner_id"] != doc["partner_id"]:
        # úhrady a zápočty tejto faktúry v iných dokladoch (rovnaký symbol a pôvodný partner na saldokontnom účte) idú s faktúrou
        moved_partner = [r["id"] for r in db.q("""SELECT id FROM entries WHERE company_id=? AND ref=? AND partner_id=? AND (doc_id IS NULL OR doc_id<>?)
                         AND (substr(md,1,3) IN ('311','321','314','324','315','325') OR substr(d,1,3) IN ('311','321','314','324','315','325'))""",
                                               (company_id, old_ref, doc["partner_id"], doc_id))] if old_ref else []
        if moved_partner and not force:
            return {"needs_confirm": f"K faktúre je už spárovaná úhrada alebo iný zápis s pôvodným partnerom (riadkov: {len(moved_partner)}). "
                                     "Zmena partnera ich presunie na nového partnera, aby faktúra ostala uhradená. Pokračovať?"}
    db.update("documents", doc_id, new)
    for eid in moved_partner:
        db.run("UPDATE entries SET partner_id=? WHERE id=?", (new["partner_id"], eid))
    moved = {}
    if vat_rows:
        for r in vat_rows:
            db.run("UPDATE entries SET vat_period=? WHERE id=?", (vat_to, r["id"]))
        moved["vat_period"] = len(vat_rows)
        new = {**new, "vat_period": vat_to}
    if (was["first"] or now["first"]) and was["vat_period"] != now["vat_period"]:
        moved["vat_period"] = db.conn().execute("UPDATE entries SET vat_period=? WHERE doc_id=? AND vat_code IS NOT NULL", (now["vat_period"], doc_id)).rowcount
    if old_date != new_date:
        moved["date"] = db.conn().execute("UPDATE entries SET date=? WHERE doc_id=? AND date=?", (new_date, doc_id, old_date)).rowcount
    if now["first"]:        # doklad zaúčtovaný skôr, než boli zapísané počiatočné stavy, má riadky ešte v starom roku
        moved["date"] = moved.get("date", 0) + db.conn().execute("UPDATE entries SET date=? WHERE doc_id=? AND date<?", (new_date, doc_id, now["first"])).rowcount
    if "partner_id" in new:
        moved["partner"] = db.conn().execute("UPDATE entries SET partner_id=? WHERE doc_id=? AND partner_id IS ?", (new["partner_id"], doc_id, doc["partner_id"])).rowcount
    if old_ref != new_ref and old_ref:
        moved["ref"] = db.conn().execute("UPDATE entries SET ref=? WHERE doc_id=? AND ref=?", (new_ref, doc_id, old_ref)).rowcount
        if new_ref and doc["kind"] == "FP":     # kópia faktúry vzniká bez symbolu: riadky záväzku ho dostanú s číslom faktúry, inak by sa úhrada nespárovala
            moved["ref"] += db.conn().execute("""UPDATE entries SET ref=? WHERE doc_id=? AND coalesce(ref,'')=''
                                                 AND (substr(md,1,3)='321' OR substr(d,1,3)='321')""", (new_ref, doc_id)).rowcount
    db.audit(actor, company_id, "update", "document", doc_id, {"number": doc["number"], "before": {k: doc.get(k) for k in new}, "after": new, "rows": moved})
    out = {"changed": sorted([k for k in new if k != "meta"] + meta_what), "rows": moved}
    if vat_rows and vat_to and vat_to[:4] != (after["date_tax"] or after["date_issue"])[:4]:
        # § 51 ods. 2 zákona č. 222/2004 Z. z. v znení účinnom od 1. 1. 2027 (https://static.slov-lex.sk/static/SK/ZZ/2004/222/20270101.html#paragraf-51.odsek-2)
        out["note"] = ("Odpočet je v inom kalendárnom roku ako dodanie. Podľa § 51 ods. 2 zákona o DPH to ide len vtedy, keď faktúra neprišla do lehoty "
                       "na podanie priznania za posledné obdobie roka dodania - odpočet potom patrí do obdobia, v ktorom faktúra prišla.")
    return out


def _period(value) -> str | None:
    """Obdobie DPH z textu RRRR-MM alebo MM/RRRR; prázdne = None."""
    value = str(value or "").strip()
    if not value:
        return None
    m = re.fullmatch(r"(\d{4})-(\d{1,2})|(\d{1,2})[./ ]+(\d{4})", value)
    if not m:
        raise ValueError("Obdobie DPH zadaj ako RRRR-MM alebo MM/RRRR")
    y, mo = (int(m[1]), int(m[2])) if m[1] else (int(m[4]), int(m[3]))
    if not 1 <= mo <= 12:
        raise ValueError("Obdobie DPH zadaj ako RRRR-MM alebo MM/RRRR")
    return f"{y}-{mo:02d}"


def _late_deduction(company_id: int, doc: dict, after: dict, value) -> tuple[list[dict], str | None]:
    """Riadky dokladu, ktorým sa mení obdobie DPH, a nová hodnota (None = podľa dátumu dodania). Mení sa len odpočet:
    riadky s kódom DPH na vstupe. Samozdanenie (daň na výstupe aj odpočet v jednom doklade) ostáva v období dodania."""
    value = str(value or "").strip()
    natural = (after["date_tax"] or after["date_issue"])[:7]
    if value:
        value = _period(value)
        if value < natural:
            raise ValueError(f"Odpočet nemôže ísť do obdobia pred dodaním ({natural[5:]}/{natural[:4]})")
    target = value if value and value != natural else None
    if doc["kind"] != "FP":
        if target:
            raise ValueError("Obdobie odpočtu DPH sa nastavuje len pri prijatej faktúre")
        return [], None
    rows = db.q("""SELECT e.id, e.vat_period FROM entries e JOIN vat_codes v ON v.code=e.vat_code
                   WHERE e.doc_id=? AND e.company_id=? AND v.side='in'""", (doc["id"], company_id))
    rows = [r for r in rows if (r["vat_period"] or None) != target]
    if not rows:
        if target and not db.one("SELECT 1 AS x FROM entries e JOIN vat_codes v ON v.code=e.vat_code WHERE e.doc_id=? AND v.side='in'", (doc["id"],)):
            raise ValueError("Doklad nemá riadky s kódom DPH na vstupe - obdobie odpočtu nie je čo nastaviť (samozdanenie ostáva v období dodania)")
        return [], None
    lk = db.one("SELECT locked_until, vat_locked_until FROM companies WHERE id=?", (company_id,)) or {}
    locked = max(lk.get("locked_until") or "", lk.get("vat_locked_until") or "")       # zamknutý rok aj uzavreté obdobie DPH
    for per in {r["vat_period"] or natural for r in rows} | {target or natural}:
        y, mo = int(per[:4]), int(per[5:7])
        if locked and f"{per}-01" <= locked and doc["status"] == "posted":
            raise ValueError(f"Obdobie DPH {mo:02d}/{y} je zamknuté - odpočet sa doň ani z neho nedá presunúť (Nastavenia, Zamknuté do)")
    return rows, target


def copy_document(company_id: int, doc_id: int, actor: str = "user") -> int:
    """Kópia dokladu s dnešným dátumom ako návrh (opakované faktúry, nájmy, interné doklady)."""
    doc = db.one("SELECT * FROM documents WHERE id=? AND company_id=?", (doc_id, company_id))
    if doc and doc["source"] == "clear":
        raise ValueError("Doklad, ktorý vyjasňuje platbu z výpisu, sa nekopíruje - každú platbu vyjasní len raz")
    if not doc or doc["kind"] not in ("FP", "ID", "PD", "MZ"):
        raise ValueError("Kopírovať sa dajú prijaté faktúry, interné, pokladničné a mzdové doklady")
    today = dt.date.today().isoformat()
    new = create_document(company_id, {"kind": doc["kind"], "partner_id": doc["partner_id"], "date_issue": today, "date_tax": today,
                                       "total": doc["total"], "currency": doc["currency"], "text": doc["text"], "status": "proposed",
                                       "source": "manual", "ai_note": f"kópia dokladu {doc['number']} - doplň číslo a dátumy"}, actor)
    keep = ("md", "d", "amount", "text", "partner_id", "center_id", "project_id", "vat_code", "vat_part", "vat_country", "vat_rate", "pp", "op", "dppo_note", "dppo_row", "vehicle_id")
    rows = db.q("SELECT * FROM entries WHERE doc_id=? ORDER BY id", (doc_id,))
    post_document(company_id, new, [{**{k: r[k] for k in keep}, "date": today} for r in rows], "draft", actor)
    return new


# ---------------------------------------------------------------- ročná uzávierka a otvorenie

def year_status(company_id: int, year: int) -> dict:
    uz = db.one("SELECT id, number, status FROM documents WHERE company_id=? AND kind='UZ' AND substr(date_tax,1,4)=?", (company_id, str(year)))
    ps = db.one("SELECT id, number FROM documents WHERE company_id=? AND kind='PS' AND substr(date_tax,1,4)=? AND source='uzavierka'", (company_id, str(year + 1)))
    drafts = db.one("SELECT COUNT(DISTINCT doc_id) AS n FROM entries WHERE company_id=? AND status='draft' AND date BETWEEN ? AND ?",
                    (company_id, f"{year}-01-01", f"{year}-12-31"))["n"]
    bal = balances(company_id, f"{year}-12-31", f"{year}-01-01")
    result = r2(-sum(v["ks"] for a, v in bal.items() if a[:1] in "56"))
    return {"year": year, "closed": bool(uz), "uz_doc": uz, "ps_doc": ps, "drafts": drafts, "result": result}


def close_year(company_id: int, year: int, actor: str = "user") -> dict:
    """Uzavrie účty cez 710 a 702 k 31.12. a otvorí ich cez 701 k 1.1. (výsledok hospodárenia na 431).
    Daň z príjmov (591/341) a ostatné závierkové operácie musia byť zaúčtované predtým."""
    st = year_status(company_id, year)
    if st["closed"]:
        raise ValueError(f"Rok {year} je už uzavretý ({st['uz_doc']['number']})")
    if st["drafts"]:
        raise ValueError(f"Rok {year} má doklady v návrhu ({st['drafts']}) - najprv ich schváľ alebo zmaž")
    dep = db.one("""SELECT COUNT(*) AS n, MAX(i.period) AS last FROM asset_items i JOIN assets a ON a.id=i.asset_id
                    WHERE a.company_id=? AND i.doc_id IS NULL AND i.date BETWEEN ? AND ?""", (company_id, f"{year}-01-01", f"{year}-12-31"))
    if dep["n"]:        # po uzavretí by sa už zaúčtovať nedali a výsledok roka by bol bez nich
        raise ValueError(f"Rok {year} má nezaúčtované odpisy majetku (do {dep['last'][5:7]}/{dep['last'][:4]}) - zaúčtuj ich v Majetku a potom uzavri rok")
    if provisional_opening(company_id, year):
        raise ValueError(f"Rok {year - 1} má zápisy a nie je uzavretý - najprv uzavri rok {year - 1} (počiatočné stavy roka {year} sú zatiaľ len predbežné)")
    end, start = f"{year}-12-31", f"{year + 1}-01-01"
    if db.one("SELECT 1 AS x FROM documents WHERE company_id=? AND kind='PS' AND date_tax>=? AND date_tax<=?", (company_id, start, f"{year + 1}-12-31")):
        raise ValueError(f"Rok {year + 1} už má doklad počiatočných stavov - najprv ho zmaž")
    for n, name in (("701", "Začiatočný účet súvahový"), ("702", "Konečný účet súvahový"), ("710", "Účet ziskov a strát")):
        if not db.one("SELECT 1 AS x FROM accounts WHERE company_id=? AND number=?", (company_id, n)):
            db.insert("accounts", {"company_id": company_id, "number": n, "name": name})
    bal = {a: v["ks"] for a, v in balances(company_id, end, f"{year}-01-01").items() if abs(v["ks"]) >= 0.005 and a[:1] != "7"}
    uz, ps = [], []

    def row(lst, md, d, amount, text):
        if amount < 0:
            md, d, amount = d, md, -amount
        lst.append({"md": md, "d": d, "amount": r2(amount), "text": text})

    for a, ks in bal.items():
        if a[:1] == "5":
            row(uz, "710", a, ks, f"Uzavretie nákladového účtu {a}")
        elif a[:1] == "6":
            row(uz, a, "710", -ks, f"Uzavretie výnosového účtu {a}")
    result = r2(-sum(ks for a, ks in bal.items() if a[:1] in "56"))
    if result:
        row(uz, "710", "702", result, "Výsledok hospodárenia - prevod na konečný účet súvahový")
        row(ps, "701", "431", result, "Výsledok hospodárenia v schvaľovaní")
    for a, ks in bal.items():
        if a[:1] not in "56":
            row(uz, "702", a, ks, f"Uzavretie účtu {a}")
            row(ps, a, "701", ks, f"Otvorenie účtu {a}")
    uz_id = create_document(company_id, {"kind": "UZ", "date_issue": end, "date_tax": end, "source": "uzavierka",
                                         "text": f"Uzavretie účtovných kníh {year}", "total": abs(result)}, actor)
    post_document(company_id, uz_id, [{"date": end, **e} for e in uz], "posted", actor)
    ps_id = create_document(company_id, {"kind": "PS", "date_issue": start, "date_tax": start, "source": "uzavierka",
                                         "text": f"Otvorenie účtovných kníh {year + 1}"}, actor)
    post_document(company_id, ps_id, [{"date": start, **e} for e in ps], "posted", actor)
    db.run("UPDATE documents SET vs=NULL WHERE id IN (?, ?)", (uz_id, ps_id))
    return {"year": year, "result": result, "uz_doc": uz_id, "ps_doc": ps_id, "uz_rows": len(uz), "ps_rows": len(ps)}


def reopen_year(company_id: int, year: int, actor: str = "user") -> dict:
    """Zruší uzávierkové a otváracie zápisy vytvorené uzávierkou roka."""
    st = year_status(company_id, year)
    if not st["closed"]:
        raise ValueError(f"Rok {year} nie je uzavretý")
    if year_status(company_id, year + 1)["closed"]:
        raise ValueError(f"Najprv treba otvoriť rok {year + 1}")
    ids = [d["id"] for d in (st["uz_doc"], st["ps_doc"]) if d]
    for i in ids:
        db.run("DELETE FROM entries WHERE doc_id=?", (i,))
        db.run("DELETE FROM documents WHERE id=?", (i,))
    db.audit(actor, company_id, "reopen-year", "period", None, {"year": year, "documents": ids})
    return {"year": year, "deleted_documents": len(ids)}


def open_items(company_id: int, date_to: str | None = None, only_open: bool = True, with_advances: bool = False,
               all_rows: bool = False) -> list[dict]:
    """Saldokonto: neuhradené položky podľa účtu, partnera a párovacieho symbolu. all_rows = aj riadky návrhov (prehľad pre klienta)."""
    where, args = ["e.company_id=?", _ROWS_ALL.format(e="e.") if all_rows else "e.status='posted'"], [company_id]
    if date_to:
        where.append("e.date<=?"); args.append(date_to)
    like = " OR ".join(["e.md LIKE ? OR e.d LIKE ?"] * len(SALDO_ACCOUNTS))
    for a in SALDO_ACCOUNTS:
        args += [a + "%", a + "%"]
    known = partner_ibans(company_id)
    rows = db.q(f"""SELECT e.*, p.name AS partner, p.iban AS partner_iban, d.date_due, d.number AS doc_number, d.kind AS doc_kind,
                           d.ext_number, CASE WHEN d.kind='FP' THEN json_extract(d.meta, '$.iban') END AS doc_iban
                    FROM entries e LEFT JOIN partners p ON p.id=e.partner_id
                    LEFT JOIN documents d ON d.id=e.doc_id
                    WHERE {' AND '.join(where)} AND ({like}) AND COALESCE(d.source, '') <> 'uzavierka' ORDER BY e.date""", args)
    # bez technických zápisov uzávierky roka (702 / účet k 31. 12. a účet / 701 k 1. 1.): sú za celý účet bez partnera a k dátumu
    # pred otvorením ďalšieho roka by saldokonto vynulovali
    items: dict[tuple, dict] = {}
    gw = gateways(company_id)
    for r in rows:
        for side, sign in (("md", 1), ("d", -1)):
            a = r[side]
            if synth(a) not in SALDO_ACCOUNTS:
                continue
            ref = (r["ref_d"] if side == "d" and r["ref_d"] else r["ref"])     # ref_d: iný párovací symbol pre stranu D (zúčtovanie preddavku 324/311)
            if a in gw:                 # brána, terminál, kuriér: jeden priebežný zostatok za účet, výplata neuzatvára jednotlivú platbu
                it = items.setdefault((a, None, None), {"account": a, "partner_id": None, "partner": gw[a]["name"], "partner_iban": None, "ibans": [], "pay_iban": None, "iban_unknown": False, "side": "R", "ref": None,
                                                        "date": r["date"], "date_due": None, "doc_number": None, "doc_id": None, "billed": 0.0, "paid": 0.0, "balance": 0.0, "gateway": True})
                it["balance"], k = r2(it["balance"] + sign * r["amount"]), "billed" if sign == 1 else "paid"
                it[k], it["date"] = r2(it[k] + r["amount"]), r["date"]
                continue
            if no_party(a):             # nevyjasnený riadok z výpisu: položka je sám riadok, partner k nej nepatrí
                it = items.setdefault((a, None, ref), {"account": a, "partner_id": None, "partner": (r["text"] or "")[:90], "partner_iban": None, "ibans": [], "pay_iban": None, "iban_unknown": False,
                                                       "side": "R" if a == UNCLEAR_OUT else "P", "ref": ref, "date": r["date"], "date_due": None, "doc_number": None, "doc_id": None,
                                                       "billed": 0.0, "paid": 0.0, "balance": 0.0, "unclear": True, "entry_id": None})
                it["balance"] = r2(it["balance"] + sign * r["amount"])
                k = "billed" if (sign == 1) == (a == UNCLEAR_OUT) else "paid"
                it[k] = r2(it[k] + r["amount"])
                if k == "billed" and it["entry_id"] is None:
                    it.update(entry_id=r["id"], doc_id=r["doc_id"], doc_number=r["doc_number"], date=r["date"], partner=(r["text"] or "")[:90], bank_vs=r["bank_vs"])
                continue
            key = (a, r["partner_id"], ref or f"#{r['doc_id']}")
            it = items.setdefault(key, {"account": a, "partner_id": r["partner_id"], "partner": r["partner"],
                                        "partner_iban": r["partner_iban"], "ibans": known.get(r["partner_id"], []), "pay_iban": None, "iban_unknown": False,
                                        "side": "R" if synth(a) in RECEIVABLE else "P",
                                        "ref": ref, "date": r["date"], "date_due": None,
                                        "doc_number": None, "doc_id": None, "billed": 0.0, "paid": 0.0, "balance": 0.0})
            it["balance"] = r2(it["balance"] + sign * r["amount"])
            is_invoice = r["doc_kind"] in ("FP", "FV", "PS", "ID")
            if is_invoice and not it["doc_number"]:
                it["doc_number"], it["doc_id"], it["date_due"], it["date"], it["ext_number"] = r["doc_number"], r["doc_id"], r["date_due"], r["date"], r["ext_number"]
                inv_iban = norm_iban(r["doc_iban"])     # účet uvedený na faktúre má prednosť pred hlavným účtom partnera
                if inv_iban:
                    it["pay_iban"], it["iban_unknown"] = inv_iban, inv_iban not in it["ibans"]
            creditor = synth(a) in ("321", "325", "379", "324")
            if (sign == -1) == creditor:
                it["billed"] = r2(it["billed"] + r["amount"])
            else:
                it["paid"] = r2(it["paid"] + r["amount"])
    today = date_to or dt.date.today().isoformat()
    out = []
    for it in items.values():
        if only_open and abs(it["balance"]) < 0.005:
            continue
        try:
            it["overdue_days"] = (dt.date.fromisoformat(today) - dt.date.fromisoformat(it["date_due"])).days if it["date_due"] else None
        except ValueError:      # splatnosť z importu, ktorá nie je dátum (30. február): položka ostáva, len bez počtu dní
            it["overdue_days"] = None
        it["pay_iban"] = it["pay_iban"] or (it["ibans"][0] if it["ibans"] else None)
        out.append(it)
    out = sorted(out, key=lambda x: (x["account"], x["partner"] or "", x["date"] or ""))
    if with_advances:       # neuhradené prijaté zálohové faktúry: nie sú zaúčtované, ale treba ich vidieť a zaplatiť
        from . import invoicing
        for z in db.q("""SELECT d.*, p.name AS partner, p.iban AS partner_iban FROM documents d LEFT JOIN partners p ON p.id=d.partner_id
                         WHERE d.company_id=? AND d.kind='ZP' AND d.status='posted'""", (company_id,)):
            rest = r2(z["total"] - invoicing.received_paid(company_id, z["vs"], z["partner_id"]))
            if rest > 0:
                out.append({"account": "ZP", "partner_id": z["partner_id"], "partner": z["partner"], "partner_iban": z["partner_iban"], "side": "P",
                            "ref": z["vs"], "date": z["date_issue"], "date_due": z["date_due"], "doc_number": z["number"], "billed": z["total"],
                            "paid": r2(z["total"] - rest), "balance": -rest, "overdue_days": max(0, (dt.date.fromisoformat(today) - dt.date.fromisoformat(z["date_due"])).days) if z["date_due"] else 0,       # k zvolenému dňu, ako ostatné riadky
                            "advance": True, "ibans": known.get(z["partner_id"], []), "pay_iban": (known.get(z["partner_id"]) or [None])[0], "iban_unknown": False})
    return out


def find_partner(company_id: int, p: dict) -> int | None:
    """Existujúci partner podľa IČ DPH, IČO, DIČ, IBAN alebo presného názvu; nič nezakladá."""
    if not p:
        return None
    for key in ("ic_dph", "ico", "dic", "iban"):
        if p.get(key):
            r = db.one(f"SELECT id FROM partners WHERE company_id=? AND {key}=?", (company_id, p[key]))
            if r:
                return r["id"]
    if p.get("iban"):
        r = partner_by_iban(company_id, p["iban"])
        if r:
            return r
    if p.get("name"):
        r = db.one("SELECT id FROM partners WHERE company_id=? AND lower(name)=lower(?)", (company_id, p["name"]))
        if r:
            return r["id"]
    return None


def norm_iban(iban: str | None) -> str:
    return re.sub(r"\s", "", iban or "").upper()


def partner_by_iban(company_id: int, iban: str | None) -> int | None:
    """Partner podľa hlavného alebo ktoréhokoľvek ďalšieho bankového účtu."""
    iban = norm_iban(iban)
    if not iban:
        return None
    r = db.one("SELECT id FROM partners WHERE company_id=? AND replace(upper(iban), ' ', '')=?", (company_id, iban)) or \
        db.one("SELECT partner_id AS id FROM partner_ibans WHERE company_id=? AND iban=?", (company_id, iban))
    return r["id"] if r else None


def partner_ibans(company_id: int) -> dict[int, list[str]]:
    """Všetky známe účty partnerov: {partner: [hlavný, ďalšie...]}."""
    out: dict[int, list[str]] = {}
    for r in db.q("SELECT id, iban FROM partners WHERE company_id=? AND iban IS NOT NULL AND iban<>''", (company_id,)):
        out[r["id"]] = [norm_iban(r["iban"])]
    for r in db.q("SELECT partner_id, iban FROM partner_ibans WHERE company_id=? ORDER BY id", (company_id,)):
        if r["iban"] not in out.setdefault(r["partner_id"], []):
            out[r["partner_id"]].append(r["iban"])
    return out


def new_ibans(company_id: int) -> dict[int, str]:
    """Hlavné účty partnerov prevzaté z dokladu, ktoré ešte nikto neoveril: {partner: účet}."""
    return {r["id"]: norm_iban(r["iban"]) for r in db.q("SELECT id, iban FROM partners WHERE company_id=? AND iban_new=1 AND coalesce(iban, '')<>''", (company_id,))}


def iban_states(company_id: int, pairs: list[tuple[int | None, str | None]]) -> list[dict]:
    """Dá sa účtu príjemcu veriť? Pre dvojice (partner, účet) vráti {"state": listed | confirmed | new | None, "fs": výsledok fsiban.check}.
      listed     dodávateľ účet oznámil Finančnej správe (len platitelia DPH) - overené bez účtovníka,
      confirmed  účet pri partnerovi potvrdil alebo zapísal účtovník, alebo je naučený z prijatej úhrady vo výpise,
      new        účet je len z dokladu: firma naň podľa programu ešte neplatila a nikto ho neoveril.
    Účet z faktúry sa sám overeným nestane; podvodná faktúra by si ním inak potvrdila vlastný účet."""
    from . import fsiban
    known, fresh, seen = partner_ibans(company_id), new_ibans(company_id), {}
    vats = {r["id"]: r["ic_dph"] for r in db.q("SELECT id, ic_dph FROM partners WHERE company_id=? AND ic_dph LIKE 'SK%'", (company_id,))}
    out = []
    for pid, iban in pairs:
        iban = norm_iban(iban)
        if not iban:
            out.append({"state": None, "fs": None})
            continue
        if (pid, iban) not in seen:
            fs = fsiban.check(vats.get(pid), iban)
            ok = iban in known.get(pid, []) and fresh.get(pid) != iban
            seen[pid, iban] = {"state": "listed" if fs == fsiban.LISTED else "confirmed" if ok else "new", "fs": fs}
        out.append(seen[pid, iban])
    return out


def mark_ibans(company_id: int, items: list[dict]) -> list[dict]:
    """Položky saldokonta na úhradu: iban_state, iban_fs a iban_unknown (účet treba pred úhradou overiť) podľa iban_states."""
    pay = [i for i in items if i["side"] == "P" and i.get("pay_iban") and not i.get("unclear") and not i.get("gateway")]
    for i, s in zip(pay, iban_states(company_id, [(i["partner_id"], i["pay_iban"]) for i in pay])):
        i.update(iban_state=s["state"], iban_fs=s["fs"], iban_unknown=s["state"] == "new")
    return items


def get_or_create_partner(company_id: int, p: dict, trusted: bool = False) -> int | None:
    """trusted = údaje zapísal účtovník (alebo sú z prevzatia firmy); inak je účet nového partnera z dokladu a čaká na overenie."""
    if not p or not (p.get("name") or p.get("ico") or p.get("ic_dph")):
        return None
    for key in ("ic_dph", "ico", "dic", "iban"):
        if p.get(key):
            r = db.one(f"SELECT id FROM partners WHERE company_id=? AND {key}=?", (company_id, p[key]))
            if r:
                return r["id"]
    if p.get("name"):
        r = db.one("SELECT id FROM partners WHERE company_id=? AND lower(name)=lower(?)", (company_id, p["name"]))
        if r:
            return r["id"]
    row = {k: p.get(k) for k in ("name", "ico", "dic", "ic_dph", "country", "street", "zip", "city", "iban",
                                 "peppol_id", "email") if p.get(k)}
    row.setdefault("name", p.get("ic_dph") or p.get("ico"))
    row["company_id"] = company_id
    if row.get("iban") and not trusted:
        row["iban_new"] = 1
    return db.insert("partners", row)


def no_partner_account(kind: str, rows: list[dict]) -> str | None:
    """Faktúra (FP, FV) s riadkom na 311 alebo 321 bez partnera sa neschvaľuje: vráti ten účet, inak None."""
    if kind not in ("FP", "FV"):
        return None
    for r in rows:
        if r.get("partner_id") is None:
            for a in (r["md"][:3], r["d"][:3]):
                if a in ("311", "321"):
                    return a
    return None


def total_gap(doc: dict, rows: list[dict]) -> float | None:
    """Čo riadky faktúry (FP na 321, FV na 311) dávajú na úhradu, ak sa to líši od sumy v hlavičke o viac ako 0,02 (zaokrúhlenie
    v hotovosti); inak None. V mene dokladu. Úhrada alebo zápočet v tom istom doklade (321/211, 321/314, 324/311) sa neráta."""
    acct, total = {"FP": "321", "FV": "311"}.get(doc.get("kind")), r2(doc.get("total"))
    if not acct or not total:
        return None
    up, down = ("d", "md") if (doc["kind"] == "FP") == (total > 0) else ("md", "d")
    foreign, got, seen = (doc.get("currency") or "EUR").upper() != "EUR", 0.0, False
    for r in rows:
        amount = to_num((r.get("fc_amount") if foreign else None) or r.get("amount"))
        if synth(r[up]) == acct:
            got, seen = got + amount, True
        if synth(r[down]) == acct and not (r[up][:1] == "2" or r[up][:2] in ("31", "32", "33", "36", "37", "39")) and not r.get("fx_of"):
            got, seen = got - amount, True
    got = r2(got if total > 0 else -got)
    return got if seen and abs(got - total) > 0.021 else None


def bulk_post(company_id: int, ids: list[int] | None = None, date_to: str | None = None, actor: str = "user", vers: dict | None = None) -> dict:
    """Hromadné schválenie návrhov. Preskočí doklady bez riadkov a doklady, ktoré sa od zobrazenia
    zoznamu zmenili (vers = {id: počítadlo zmien zo zoznamu})."""
    if ids is not None and not ids:         # prázdny výber nie je "všetko" (schválilo by to bez opýtania všetky návrhy)
        return {"posted": [], "skipped": []}
    where, args = ["company_id=?", "status IN ('proposed','inbox')"], [company_id]
    if ids:
        where.append("id IN (%s)" % ",".join("?" * len(ids))); args += ids
    if date_to:
        where.append("coalesce(date_tax, date_issue)<=?"); args.append(date_to)
    posted, skipped = [], []
    for d in db.q(f"SELECT id, number, kind, total, currency, date_tax, date_issue, meta, ver FROM documents WHERE {' AND '.join(where)} ORDER BY date_issue, id", args):
        rows = db.q("SELECT md, d, partner_id, amount, fc_amount, fx_of FROM entries WHERE doc_id=?", (d["id"],))
        if str((vers or {}).get(str(d["id"]), d["ver"])) != str(d["ver"]):
            skipped.append({"id": d["id"], "number": d["number"], "reason": "medzitým ho niekto zmenil - otvor ho a skontroluj"})
        elif not rows:
            skipped.append({"id": d["id"], "number": d["number"], "reason": "bez riadkov"})
        elif no_partner_account(d["kind"], rows):
            skipped.append({"id": d["id"], "number": d["number"], "reason": f"riadok na účte {no_partner_account(d['kind'], rows)} bez partnera"})
        elif booking(company_id, d)["first"] and not booking(company_id, d)["chosen"]:
            skipped.append({"id": d["id"], "number": d["number"], "reason": "dodanie pred prvým rokom v programe - schváľ ho jednotlivo, zvoľ dátum účtovania a obdobie DPH"})
        elif (gap := total_gap(d, rows)) is not None:
            skipped.append({"id": d["id"], "number": d["number"], "reason": f"suma v hlavičke {_sk(d['total'])}, riadky dávajú {_sk(gap)}"})
        elif d["kind"] == "FP" and _car_warn(company_id, d["id"]):
            skipped.append({"id": d["id"], "number": d["number"], "reason": "osobné auto bez odpočtu DPH alebo s plným odpočtom (§ 85n zákona o DPH) - otvor ho a skontroluj riadky"})
        elif d["kind"] == "BV" and (why := _bank_refusal(company_id, d["id"])):
            skipped.append({"id": d["id"], "number": d["number"], "reason": why})
        elif not ids and _read_flags(d["id"]):
            # prečítaný doklad s výhradou (súčty nesedia, nízka istota) sa hromadne neschvaľuje - len výslovným výberom alebo jednotlivo
            skipped.append({"id": d["id"], "number": d["number"], "reason": "čítanie má výhrady: " + _read_flags(d["id"])})
        else:
            db.commit()                         # doterajšie doklady sú zapísané; zlyhanie jedného dokladu vráti len ten jeden
            try:
                post_document(company_id, d["id"], None, "posted", actor)
                posted.append(d["number"])
            except Exception as e:              # zámok obdobia, uzavreté obdobie DPH: doklad ostane návrhom, ostatné sa schvália
                db.conn().rollback()
                txt = str(e)
                skipped.append({"id": d["id"], "number": d["number"],
                                "reason": "DPH v uzavretom období - nastav Odpočet DPH v období" if "DPH_UZAVRETE" in txt or "DPH je uzavreté" in txt
                                else "dátum v zamknutom období" if "OBDOBIE_ZAMKNUTE" in txt or "zamknut" in txt else txt[:120]})
    return {"posted": posted, "skipped": skipped}


def _bank_refusal(company_id: int, doc_id: int) -> str | None:
    from . import bankrows
    return bankrows.bulk_refusal(company_id, doc_id)


def _sk(x: float) -> str:
    return f"{x:,.2f}".replace(",", " ").replace(".", ",")


def _car_warn(company_id: int, doc_id: int) -> bool:
    from . import cars
    return bool(cars.state(company_id, db.one("SELECT * FROM documents WHERE id=?", (doc_id,)))["warn"])


def _read_flags(doc_id: int) -> str:
    m = json.loads((db.one("SELECT meta FROM documents WHERE id=?", (doc_id,)) or {}).get("meta") or "{}")
    return ", ".join(str(f) for f in ((m.get("read") or {}).get("flags") or []) + (m.get("flags") or []))[:160]
