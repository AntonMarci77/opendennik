"""Účtovná závierka mikro ÚJ (Súvaha, VZaS), kalkulácia DPPO, priebežný výsledok.

Mapovanie účtov na riadky je v uz_mapping.py. Pripočítateľné a odpočítateľné položky priznania
sa berú priamo z riadkov denníka (stĺpce PP/OP), sadzby z tabuľky params so zdrojom.
"""
from __future__ import annotations

import datetime as dt

import json

from . import db
from .ledger import balances, r2
from .uz_mapping import ACCOUNT_HOME, SUVAHA_SUMS_ORDER

SUVAHA_LABELS = {
    "r01": "SPOLU MAJETOK", "r02": "A. Neobežný majetok", "r03": "A.I. Dlhodobý nehmotný majetok",
    "r04": "A.II. Dlhodobý hmotný majetok", "r05": "A.II.1. Pozemky a stavby",
    "r06": "A.II.2. Samostatné hnuteľné veci", "r07": "A.II.3. Ostatný DHM", "r08": "A.II.4. Opravná položka k nadobudnutému majetku",
    "r09": "A.III. Dlhodobý finančný majetok", "r10": "A.III.1. Podielové cenné papiere a podiely",
    "r11": "A.III.2. Ostatný DFM", "r14": "B. Obežný majetok", "r15": "B.I. Zásoby",
    "r16": "B.II. Dlhodobé pohľadávky", "r17": "B.III. Krátkodobé pohľadávky",
    "r18": "B.III.1. Pohľadávky z obchodného styku", "r19": "B.III.2. Sociálne poistenie, daňové pohľadávky a dotácie",
    "r20": "B.III.3. Ostatné pohľadávky", "r21": "B.IV. Finančný majetok", "r22": "B.IV.1. Peniaze a účty v bankách",
    "r23": "B.IV.2. Ostatné finančné účty", "r24": "SPOLU VLASTNÉ IMANIE A ZÁVÄZKY", "r25": "A. Vlastné imanie",
    "r26": "A.I. Základné imanie a kapitálové fondy", "r27": "A.I.1. Základné imanie",
    "r28": "A.I.2. Pohľadávky za upísané vlastné imanie", "r29": "A.II. Emisné ážio a kapitálové fondy",
    "r30": "A.III. Fondy zo zisku", "r31": "A.IV. Oceňovacie rozdiely", "r32": "A.V. VH minulých rokov",
    "r33": "A.VI. VH za účtovné obdobie po zdanení", "r34": "B. Záväzky", "r35": "B.I. Dlhodobé záväzky okrem rezerv a úverov",
    "r36": "B.II. Dlhodobé rezervy", "r37": "B.III. Dlhodobé bankové úvery", "r38": "B.IV. Krátkodobé záväzky okrem rezerv a úverov",
    "r39": "B.IV.1. Záväzky z obchodného styku", "r40": "B.IV.2. Záväzky voči zamestnancom a zo sociálneho poistenia",
    "r41": "B.IV.3. Daňové záväzky a dotácie", "r42": "B.IV.4. Ostatné krátkodobé záväzky",
    "r43": "B.V. Krátkodobé rezervy", "r44": "B.VI. Bežné bankové úvery", "r45": "B.VII. Krátkodobé finančné výpomoci",
}
VZAS_LABELS = {
    "r01": "Výnosy z hospodárskej činnosti spolu", "r02": "Tržby z predaja tovaru", "r03": "Tržby z predaja vlastných výrobkov a služieb",
    "r04": "Zmeny stavu vnútroorganizačných zásob", "r05": "Aktivácia", "r06": "Tržby z predaja DNM, DHM a materiálu",
    "r07": "Ostatné výnosy z hospodárskej činnosti", "r08": "Náklady na hospodársku činnosť spolu",
    "r09": "Náklady na obstaranie predaného tovaru", "r10": "Spotreba materiálu, energie a ostatných dodávok",
    "r11": "Služby", "r12": "Osobné náklady", "r13": "Dane a poplatky", "r14": "Odpisy a opravné položky k DNM a DHM",
    "r15": "Zostatková cena predaného DM a materiálu", "r16": "Opravné položky k pohľadávkam",
    "r17": "Ostatné náklady na hospodársku činnosť", "r18": "VH z hospodárskej činnosti", "r19": "Pridaná hodnota",
    "r20": "Výnosy z finančnej činnosti spolu", "r27": "Náklady na finančnú činnosť spolu", "r31": "Nákladové úroky",
    "r33": "Ostatné náklady na finančnú činnosť", "r34": "VH z finančnej činnosti",
    "r35": "VH za účtovné obdobie pred zdanením", "r36": "Daň z príjmov", "r38": "VH za účtovné obdobie po zdanení",
}


def synthetic_ks(company_id: int, date_to: str) -> dict[str, float]:
    return {a: v["ks"] for a, v in balances(company_id, date_to, synthetic=True).items()}


def presentation(company_id: int, date_to: str) -> dict:
    """Úpravy vykazovania, ktoré hlavná kniha sama nedá - berú sa zo saldokonta a splátkových kalendárov:
      - preplatky odberateľov (311 s kreditným zostatkom partnera) sa vykážu ako záväzok, preplatky dodávateľom
        (321 s debetným zostatkom partnera) ako pohľadávka - žiadne záporné pohľadávky ani záväzky,
      - pohľadávky a záväzky z obchodného styku splatné neskôr ako rok po dni závierky sú dlhodobé,
      - časť úverov splatná do roka je krátkodobá."""
    from . import ledger, schedules
    ks = synthetic_ks(company_id, date_to)
    limit = (dt.date.fromisoformat(date_to) + dt.timedelta(days=365)).isoformat()
    net: dict[tuple, float] = {}
    long_r = long_p = 0.0
    for o in ledger.open_items(company_id, date_to):
        a = o["account"][:3]
        if a in ("311", "321"):
            net[(a, o["partner_id"])] = net.get((a, o["partner_id"]), 0) + o["balance"]
            if o["date_due"] and o["date_due"] > limit:
                if a == "311" and o["balance"] > 0:
                    long_r += o["balance"]
                elif a == "321" and o["balance"] < 0:
                    long_p -= o["balance"]
    over_r = r2(-sum(v for (a, _), v in net.items() if a == "311" and v < 0))      # preplatky odberateľov
    over_p = r2(sum(v for (a, _), v in net.items() if a == "321" and v > 0))       # preplatky dodávateľom
    notes = []
    if over_r:
        ks["311"] = ks.get("311", 0) + over_r
        ks["325"] = ks.get("325", 0) - over_r
        notes.append(f"Preplatky odberateľov {over_r:.2f} EUR (kreditné zostatky na 311 podľa partnerov) sú vykázané v záväzkoch, nie ako záporná pohľadávka.")
    if over_p:
        ks["321"] = ks.get("321", 0) - over_p
        ks["315"] = ks.get("315", 0) + over_p
        notes.append(f"Preplatky dodávateľom {over_p:.2f} EUR (debetné zostatky na 321 podľa partnerov) sú vykázané v pohľadávkach, nie ako záporný záväzok.")
    # časť úverov, pôžičiek a finančného lízingu splatná do roka - podľa účtu záväzku zo splátkového kalendára;
    # pri úvere aj splátky istiny, ktoré už boli splatné a nie sú uhradené (zostali na účte záväzku)
    import json as _json
    short: dict[str, float] = {}
    for r in schedules.commitments(company_id, date_to)["rows"]:
        if r["kind"] not in ("loan", "fin_lease"):
            continue
        sch = db.one("SELECT params FROM schedules WHERE id=?", (r["id"],))
        acct = ((_json.loads(sch["params"] or "{}").get("liability_account")) or schedules.DEFAULT_LIAB[r["kind"]])[:3]
        part = r["do_1r"]
        if r["kind"] == "loan":
            part += db.one("SELECT COALESCE(SUM(principal),0) AS s FROM schedule_items WHERE schedule_id=? AND due_date<=? AND paid_entry_id IS NULL",
                           (r["id"], date_to))["s"]
        short[acct] = r2(short.get(acct, 0) + part)
    short = {a: min(v, r2(max(-ks.get(a, 0), 0))) for a, v in short.items() if v > 0.005}      # najviac zostatok účtu
    unsplit = sorted(a for a, k in ks.items() if a[:2] in ("46", "47") and a != "472" and k < -0.005 and a not in short)
    if unsplit:
        notes.append("Účty " + ", ".join(unsplit) + " nemajú splátkový kalendár - celý zostatok je vykázaný ako dlhodobý. Časť splatnú do roka určí splátkový kalendár (Úvery a lízing).")
    return {"ks": ks, "long_receivables": r2(long_r), "long_payables": r2(long_p), "loans_short": r2(sum(short.values())),
            "short_by_account": short, "notes": notes}


def _move(d: dict, src, dst, amount: float, col=None) -> int:
    have = d.get(src, 0) if col is None else d[src][col]
    m = round(min(amount, max(have, 0)))
    if m <= 0:
        return 0
    if col is None:
        d[src] = d.get(src, 0) - m
        d[dst] = d.get(dst, 0) + m
    else:
        for c in (col, 2):
            d[src][c] -= m
            d[dst][c] += m
    return m


def statements_for(company_id: int, date_to: str, form: str = "MUJ") -> dict:
    """Súvaha a VZaS v členení MUJ alebo POD vrátane úprav vykazovania a stĺpca predchádzajúceho obdobia."""
    from . import opening, statements_pod
    def one(date: str, given: dict | None = None) -> dict:
        # given = konečné stavy z predvahy iného programu: bez saldokonta a kalendárov, preto bez úprav vykazovania
        p = {"ks": dict(given), "long_receivables": 0.0, "long_payables": 0.0, "short_by_account": {}, "notes": []} if given else presentation(company_id, date)
        if form == "POD":
            ov, ks, detail = {}, p["ks"], None
            for a in db.q("SELECT number, pod_row FROM accounts WHERE company_id=? AND pod_row IS NOT NULL", (company_id,)):
                ov[a["number"]] = a["pod_row"]
                if "." in a["number"]:          # analytika s vlastným riadkom sa vyčlení zo syntetického účtu
                    detail = detail or balances(company_id, date)
                    own = (detail.get(a["number"]) or {}).get("ks", 0)
                    if own:
                        ks[a["number"][:3]] = ks.get(a["number"][:3], 0) - own
                        ks[a["number"]] = own
            uz = statements_pod.compute(ks, ov)
            moved = [(_move(uz["aktiva"], 57, 45, p["long_receivables"], 0), "pohľadávok z obchodného styku", "r. 45"),
                     (_move(uz["pasiva"], 126, 106, p["long_payables"]), "záväzkov z obchodného styku", "r. 106"),
                     ] + [(-_move(uz["pasiva"], src, dst, amt), f"záväzkov z účtu {a}", f"r. {dst}")
                          for a, amt in sorted(p["short_by_account"].items())
                          for src, dst in [(ov.get(a) or statements_pod.PREF["P"].get(a) or statements_pod.GROUP_FALLBACK["P"].get(a[:2]),
                                            139 if a[:2] == "46" else {"471": 128, "473": 140}.get(a, 135))] if src and src != dst]
            if any(m for m, _, _ in moved):     # súčty po presunoch
                again = statements_pod.resum(uz)
                uz.update(again)
        else:
            uz = compute_uz(p["ks"])
            sv = uz["suvaha"]
            moved = [(_move(sv, "r18", "r16", p["long_receivables"]), "pohľadávok z obchodného styku", "r. 16"),
                     (_move(sv, "r39", "r35", p["long_payables"]), "záväzkov z obchodného styku", "r. 35"),
                     ] + [(-_move(sv, src, dst, amt), f"záväzkov z účtu {a}", f"r. {dst[1:]}")
                          for a, amt in sorted(p["short_by_account"].items())
                          for src, dst in [("r37", "r44") if a[:2] == "46" else ("r35", "r42")] if ACCOUNT_HOME.get(a, ("", ""))[1] == src]
            for row, parts in SUVAHA_SUMS_ORDER:
                sv[row] = sum(sv.get(x, 0) for x in parts)
            uz["form"] = "MUJ"
        for m, what, row in moved:
            if m > 0:
                uz["notes"].append(f"{m} EUR {what} je splatných neskôr ako o rok - vykázané ako dlhodobé ({row}) podľa splatnosti v saldokonte.")
            elif m < 0:
                uz["notes"].append(f"{-m} EUR {what} je splatných do roka (alebo po splatnosti) - presunuté do krátkodobých ({row}) podľa splátkových kalendárov.")
        uz["notes"] = p["notes"] + uz["notes"]
        # účty 701, 702, 710 do súvahy nevstupujú: ich zostatok je presne rozdiel, o ktorý súvaha nesedí (napr. počiatočný stav
        # zapísaný proti 701 bez druhej strany) - treba ho pomenovať, inak sa hľadá na nesprávnom mieste
        open7 = sorted((a, v) for a, v in p["ks"].items() if a[:1] == "7" and abs(v) >= 0.005)
        if open7:
            uz["warnings"] = [*(uz.get("warnings") or []),
                              "Účty triedy 7 majú zostatok, ktorý do súvahy nevstupuje: " + ", ".join(f"{a} {'MD' if v > 0 else 'D'} {abs(v):.2f}" for a, v in open7)
                              + " - zápisy počiatočných stavov cez 701 musia dať spolu nulu (hlavná kniha, účet 701)"]
        return uz
    cur = one(date_to)
    prev_date = f"{int(date_to[:4]) - 1}-12-31"
    has_prev = db.one("SELECT 1 AS x FROM entries WHERE company_id=? AND date<=? AND status='posted' LIMIT 1", (company_id, prev_date))
    before = None if has_prev else opening.prior(company_id, int(prev_date[:4]))
    prev = one(prev_date) if has_prev else one(prev_date, before) if before else None
    cur["date_to"] = date_to
    cur["prev"] = {k: prev[k] for k in (("aktiva", "pasiva", "vzas") if form == "POD" else ("suvaha", "vzas"))} if prev else None
    return cur


def statements_xlsx(company: dict, uz: dict) -> bytes:
    """Výkazy v Exceli: označenie, text, číslo riadka, bežné a predchádzajúce obdobie."""
    import io
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    wb.remove(wb.active)
    prev = uz.get("prev") or {}
    head = [company["name"], None, None, f"k {'.'.join(reversed(uz['date_to'].split('-')))}"]

    def sheet(title, cols, rows, bold):
        ws = wb.create_sheet(title)
        ws.append(head)
        ws.append(cols)
        for r in rows:
            ws.append(r)
            if bold(r):
                for c in ws[ws.max_row]:
                    c.font = Font(bold=True)
        for c in ws[2]:
            c.font = Font(bold=True)
        ws.column_dimensions["A"].width, ws.column_dimensions["B"].width = 9, 78
        for col in "DEFGH":
            ws.column_dimensions[col].width = 15
        for row in ws.iter_rows(min_row=3, min_col=4):
            for c in row:
                c.number_format = "#,##0"
    if uz["form"] == "POD":
        L = uz["labels"]
        sheet("Súvaha - aktíva", ["Označenie", "Strana aktív", "Riadok", "Brutto", "Korekcia", "Netto", "Netto predch. obdobie"],
              [[L["A"][n]["mark"], L["A"][n]["text"], n, *v, (prev.get("aktiva") or {}).get(n, [0, 0, 0])[2] if prev else None] for n, v in uz["aktiva"].items()],
              lambda r: uz["labels"]["A"][r[2]]["sum"])
        sheet("Súvaha - pasíva", ["Označenie", "Strana pasív", "Riadok", "Bežné obdobie", "Predch. obdobie"],
              [[L["P"][n]["mark"], L["P"][n]["text"], n, v, (prev.get("pasiva") or {}).get(n) if prev else None] for n, v in uz["pasiva"].items()],
              lambda r: uz["labels"]["P"][r[2]]["sum"])
        sheet("Výkaz ziskov a strát", ["Označenie", "Text", "Riadok", "Bežné obdobie", "Predch. obdobie"],
              [[L["V"][n]["mark"], L["V"][n]["text"], n, v, (prev.get("vzas") or {}).get(n) if prev else None] for n, v in uz["vzas"].items()],
              lambda r: uz["labels"]["V"][r[2]]["sum"])
    else:
        for key, title in (("suvaha", "Súvaha"), ("vzas", "Výkaz ziskov a strát")):
            lab = uz["labels"][key]
            sheet(title, ["Riadok", "Text", None, "Bežné obdobie", "Predch. obdobie"],
                  [[k.replace("r", ""), lab[k], None, uz[key].get(k, 0), (prev.get(key) or {}).get(k, 0) if prev else None] for k in lab],
                  lambda r: False)
    buf = io.BytesIO()
    from .exports import defuse
    defuse(wb).save(buf)
    return buf.getvalue()


def compute_uz(ks: dict[str, float]) -> dict:
    """Súvaha a VZaS mikro z konečných stavov syntetických účtov."""
    suvaha: dict[str, float] = {}
    vzas: dict[str, float] = {}
    unknown, wrong = [], []

    def add(d, row, val):
        d[row] = d.get(row, 0.0) + val

    for code, k in ks.items():
        if not k or code.startswith("7"):
            continue
        home = ACCOUNT_HOME.get(code)
        if home is None:
            unknown.append((code, k))
            continue
        kind = home[0]
        if (kind == "A" and k < 0) or (kind == "P" and k > 0):
            wrong.append((code, round(k, 2)))
        if kind == "A" and k > 0:
            add(suvaha, home[1], k)
        elif kind == "P" and k < 0:
            add(suvaha, home[1], -k)
        elif kind == "OP_A" and k < 0:
            add(suvaha, home[1], k)
        elif kind == "SIGNED_P":
            add(suvaha, home[1], -k)
        elif kind == "DUAL":
            add(suvaha, home[1] if k > 0 else home[2], abs(k))
        elif kind in ("MINUS_A", "MINUS_P") and k > 0:
            add(suvaha, home[1], -k)
        elif kind == "N":
            add(vzas, home[1], k)
        elif kind == "V":
            add(vzas, home[1], -k)
    suvaha = {k: round(v) for k, v in suvaha.items()}
    vzas = {k: round(v) for k, v in vzas.items()}
    g = vzas.get
    vzas["r01"] = sum(g(r, 0) for r in ("r02", "r03", "r04", "r05", "r06", "r07"))
    vzas["r08"] = sum(g(r, 0) for r in ("r09", "r10", "r11", "r12", "r13", "r14", "r15", "r16", "r17"))
    vzas["r18"] = vzas["r01"] - vzas["r08"]
    vzas["r19"] = (g("r02", 0) - g("r09", 0)) + (g("r03", 0) + g("r04", 0) + g("r05", 0)) - (g("r10", 0) + g("r11", 0))
    vzas["r20"] = sum(g(r, 0) for r in ("r21", "r22", "r23", "r24", "r25", "r26"))
    vzas["r27"] = sum(g(r, 0) for r in ("r28", "r29", "r30", "r31", "r32", "r33"))
    vzas["r34"] = vzas["r20"] - vzas["r27"]
    vzas["r35"] = vzas["r18"] + vzas["r34"]
    vzas["r38"] = vzas["r35"] - g("r36", 0) - g("r37", 0)
    suvaha["r33"] = vzas["r38"]
    notes = []

    def sums():
        for row, parts in SUVAHA_SUMS_ORDER:
            suvaha[row] = sum(suvaha.get(p, 0) for p in parts)
    sums()
    diff = suvaha["r01"] - suvaha["r24"]
    if diff and abs(diff) <= 3:      # rozdiel zo zaokrúhlenia riadkov na celé eurá ide do r. 32
        suvaha["r32"] = suvaha.get("r32", 0) + diff
        sums()
        notes.append(f"Zaokrúhľovací rozdiel {diff} EUR je vyrovnaný v riadku 32 pasív.")
    return {"suvaha": suvaha, "vzas": vzas, "diff": suvaha["r01"] - suvaha["r24"], "unknown_accounts": unknown,
            "notes": notes,
            "wrong_side": wrong,   # aktívny účet so zostatkom na D alebo pasívny na MD - do výkazu nevstúpil
            "labels": {"suvaha": SUVAHA_LABELS, "vzas": VZAS_LABELS}}


def _tier(tiers: list[dict], income: float, field: str):
    for t in tiers:
        if t["prijmy_do"] is None or income <= t["prijmy_do"]:
            return t[field]
    return tiers[-1][field]


# Riadky priznania DPPO (vzor 2025, MF/012187/2025-721), do ktorých sa zaraďujú položky PP a OP z denníka.
# Kód A1-A16 = tabuľka A (úhrn ide do r. 130), ostatné kódy sú priamo riadky II. časti. Texty sú skrátené znenia tlačiva.
DPPO_ROWS = [
    ("A1", "pp", "Obstarávacie a vstupné ceny cenných papierov nezahrňované do daňových výdavkov [§ 19 ods. 2 písm. f)]"),
    ("A2", "pp", "Obstarávacia a vstupná cena obchodného podielu alebo zmenky prevyšujúca príjem z predaja [§ 19 ods. 2 písm. g)]"),
    ("A3", "pp", "Spotreba pohonných látok nad sumu podľa § 19 ods. 2 písm. l)"),
    ("A4", "pp", "Postúpenie pohľadávky - rozdiel menovitej hodnoty a nižšieho príjmu alebo opravnej položky [§ 19 ods. 3 písm. h)]"),
    ("A5", "pp", "Odplaty za vymáhanie pohľadávky nad 50 % vymoženej pohľadávky [§ 19 ods. 3 písm. p)]"),
    ("A6", "pp", "Výdavky na reprezentáciu a reklamné predmety [§ 21 ods. 1 písm. h)]"),
    ("A7", "pp", "Manká a škody presahujúce prijaté náhrady [§ 21 ods. 2 písm. e)]"),
    ("A8", "pp", "Poskytnuté dary vrátane zostatkovej ceny darovaného majetku [§ 21 ods. 2 písm. f)]"),
    ("A9", "pp", "Tvorba opravných položiek neuznaná za daňový výdavok [§ 21 ods. 2 písm. j)]"),
    ("A10", "pp", "Tvorba rezerv neuznaná za daňový výdavok [§ 21 ods. 2 písm. j)]"),
    ("A11", "pp", "Daňovo neuznané výdavky podľa § 17 ods. 24"),
    ("A12", "pp", "Obstarávacia cena zásob vyradeného tovaru [§ 21 ods. 2 písm. m)]"),
    ("A13", "pp", "Úroky z úverov a pôžičiek a súvisiace výdavky neuznané podľa § 21a a § 17k"),
    ("A14", "pp", "Výdavky vynaložené na príjmy oslobodené od dane alebo nezahŕňané do základu dane"),
    ("A15", "pp", "Výdavky neuznané podľa § 19 ods. 2 písm. t)"),
    ("A16", "pp", "Ostatné výdavky neuznané za daňové, neuvedené v r. 1 až 15"),
    ("110", "pp", "Sumy, ktoré neoprávnene znížili príjmy vrátane rozdielu podľa § 17 ods. 5, nepeňažné plnenia"),
    ("140", "pp", "Sumy podľa § 17 ods. 19 nezaplatené do konca zdaňovacieho obdobia"),
    ("150", "pp", "Účtovné odpisy hmotného majetku prevyšujúce daňové odpisy (tabuľka B)"),
    ("170", "pp", "Zvýšenie základu dane pri likvidácii, konkurze, predaji podniku, nepeňažnom vklade, zrušení bez likvidácie"),
    ("180", "pp", "Ostatné položky zvyšujúce r. 100, neuvedené v r. 110 až 170"),
    ("210", "op", "Príjmy, ktoré nie sú predmetom dane (§ 12 ods. 7) a príjmy nezahrňované do základu dane [§ 17 ods. 3 písm. a)]"),
    ("220", "op", "Príjmy, ktoré nie sú predmetom dane u daňovníka nezaloženého na podnikanie (§ 12 ods. 3)"),
    ("230", "op", "Príjmy oslobodené od dane podľa § 13"),
    ("240", "op", "Príjmy oslobodené od dane podľa § 13a a 13b"),
    ("250", "op", "Daňové odpisy hmotného majetku prevyšujúce účtovné odpisy (tabuľka B)"),
    ("260", "op", "Príjmy oslobodené od dane podľa § 13c"),
    ("270", "op", "Sumy podľa § 17 ods. 19 zaplatené v zdaňovacom období"),
    ("280", "op", "Zníženie základu dane pri likvidácii, konkurze, predaji podniku, nepeňažnom vklade, zrušení bez likvidácie"),
    ("290", "op", "Ostatné položky znižujúce r. 100, neuvedené v r. 210 až 280"),
]
_ROW_SIDE = {c: side for c, side, _ in DPPO_ROWS}
DPPO_LABELS = {
    "r100": "Výsledok hospodárenia pred zdanením", "r110": "Sumy, ktoré neoprávnene znížili príjmy (§ 17 ods. 5)",
    "r130": "Výdavky, ktoré nie sú daňovými výdavkami (tabuľka A)", "r140": "Sumy podľa § 17 ods. 19 nezaplatené do konca obdobia",
    "r150": "Účtovné odpisy prevyšujúce daňové (tabuľka B)", "r170": "Zvýšenie základu dane (likvidácia, konkurz, predaj podniku, vklad)",
    "r180": "Ostatné položky zvyšujúce r. 100", "r200": "Medzisúčet (r. 110 + 130 + 140 + 150 + 170 + 180)",
    "r210": "Príjmy, ktoré nie sú predmetom dane, a príjmy nezahrňované do základu dane", "r220": "Príjmy mimo predmetu dane (§ 12 ods. 3)",
    "r230": "Príjmy oslobodené podľa § 13", "r240": "Príjmy oslobodené podľa § 13a a 13b", "r250": "Daňové odpisy prevyšujúce účtovné (tabuľka B)",
    "r260": "Príjmy oslobodené podľa § 13c", "r270": "Sumy podľa § 17 ods. 19 zaplatené v období", "r280": "Zníženie základu dane (likvidácia, konkurz, predaj podniku, vklad)",
    "r290": "Ostatné položky znižujúce r. 100", "r300": "Medzisúčet (r. 210 až r. 290)",
    "r301": "Základ dane (+) alebo daňová strata (-) (r. 100 + r. 200 - r. 300)", "r310": "Základ dane alebo strata po úprave o r. 302 až 308",
    "r400": "Základ dane (+) alebo daňová strata (-)", "r410": "Odpočet daňovej straty (z r. 2 stĺ. 9 tabuľky D)",
    "r500": "Základ dane znížený o odpočet daňovej straty", "r510": "Základ dane po odpočtoch podľa § 30c, 30e, 30ca",
    "r550": "Sadzba dane (v %)", "r560": "Úhrn zdaniteľných príjmov", "r600": "Daň pred uplatnením úľav", "r700": "Daň znížená o úľavu",
    "r710": "Zápočet dane zaplatenej v zahraničí", "r800": "Daň po úľavách a po zápočte", "r810": "Minimálna daň (§ 46b)",
    "r820": "Minimálna daň na úhradu (ak r. 810 > r. 800)", "r830": "Kladný rozdiel minimálnej dane a dane na zápočet v ďalších obdobiach",
    "r900": "Minimálna daň na úhradu (r. 820 + r. 840)", "r910": "Časť dane prevyšujúca minimálnu daň", "r920": "Zápočet minimálnej dane z minulých období (tabuľka K)",
    "r1000": "Daň po zápočte minimálnej dane z minulých období", "r1010": "Zaplatené preddavky (§ 42, § 51c)", "r1040": "Celková suma preddavkov",
    "r1050": "Daň alebo minimálna daň", "r1080": "Celková daň", "r1100": "Daň alebo minimálna daň na úhradu (nedoplatok)",
    "r1101": "Daňový preplatok", "r1110": "Daň na účely určenia výšky preddavkov (§ 42)",
}
DPPO_LABELS_26 = {          # riadky, ktoré majú vo vzore 2026 iný význam alebo sú nové
    "r310": "Úprava základu dane podľa § 17k", "r315": "Základ dane alebo strata po úprave o r. 302 až 310",
    "r560": "Úhrn zdaniteľných príjmov (z r. 99 tabuľky L)", "r900": "Minimálna daň na úhradu (r. 820)",
}


def dppo_row(code) -> str | None:
    """Kód riadka v zjednotenom tvare (a06 -> A6, r180 -> 180, 130 -> A16); None, ak taký riadok nie je."""
    c = str(code or "").strip().upper().replace(" ", "").lstrip("R").rstrip(".")
    if c.startswith("A") and c[1:].isdigit():
        c = "A" + str(int(c[1:]))
    if c == "130":
        c = "A16"
    return c if c in _ROW_SIDE else None


def _default_row(i: dict) -> str:
    """Návrh riadka, kým ho používateľ neurčí: podľa účtu nákladu a starého textu poznámky."""
    if not i["pp"]:
        return "290"
    acct, note = (i["md"] or "")[:3], (i.get("dppo_note") or "").lower()
    if acct == "513" or ("§ 21 ods. 1" in note and "písm. h" in note):
        return "A6"
    by_acct = {"543": "A8", "547": "A9", "549": "A7"}
    return by_acct.get(acct) or ("A16" if acct.startswith("5") else "180")


def loss_register(company_id: int, year: int) -> list[dict]:
    """Daňové straty, ktoré možno v roku `year` ešte odpočítať, od najstaršej; každá s tým, čo sa z nej už uplatnilo
    (used_prior = v priznaniach pred začatím evidencie v programe, uses = zapísané čerpania)."""
    rule = db.param("dppo.strata", f"{year}-12-31", {"rokov": 5})
    out = []
    for l in db.q("SELECT * FROM tax_losses WHERE company_id=? ORDER BY year", (company_id,)):
        used = db.q("SELECT use_year, amount FROM tax_loss_use WHERE company_id=? AND loss_year=? ORDER BY use_year", (company_id, l["year"]))
        prior = r2(l.get("used_prior") or 0)
        before = r2(prior + sum(u["amount"] for u in used if u["use_year"] < year))
        last = l["year"] + rule["rokov"]
        out.append({"year": l["year"], "amount": l["amount"], "note": l["note"], "used_prior": prior, "used_before": before, "last_year": last,
                    "available": r2(max(l["amount"] - before, 0)) if l["year"] < year <= last else 0.0,
                    "expired": year > last, "uses": used})
    return out


# druhy transakcií závislých osôb podľa tlačiva DPPOv25, tabuľka I
RELATED_KINDS = {
    "01": "Predaj/nákup výrobkov", "02": "Predaj/nákup tovaru", "03": "Predaj/nákup materiálu", "04": "Predaj/nákup hmotného majetku",
    "05": "Predaj/nákup nehmotného majetku", "06": "Predaj/nákup krátkodobého finančného majetku", "07": "Predaj/nákup dlhodobého finančného majetku",
    "08": "Prevod pohľadávok/záväzkov", "09": "Prevod obchodných podielov", "10": "Služby manažérske", "11": "Služby výskumu a vývoja",
    "12": "Služby marketingové", "13": "Služby sprostredkovateľské", "14": "Služby prenájmu", "15": "Služby práce vo mzde", "16": "Služby ostatné",
    "17": "Licenčný poplatok - softvér", "18": "Licenčný poplatok - použitie predmetu priemyselného vlastníctva", "19": "Licenčný poplatok - franchise",
    "20": "Licenčný poplatok - know-how", "21": "Licenčný poplatok - ostatné typy nehmotného majetku", "22": "Úroky z úverov", "23": "Úroky z dlhopisov",
    "24": "Úroky z cash-poolingu", "25": "Úroky ostatné", "26": "Derivátové operácie", "27": "Platba na základe dohody o príspevkoch na náklady",
    "28": "Poistné", "29": "Zaistné", "30": "Odplaty za záruky", "31": "Kompenzačné platby pri zmluvnom výrobcovi",
    "32": "Kompenzačné úpravy pri reštrukturalizácii podnikania", "33": "Koncoročné kompenzačné úpravy", "34": "Ostatné transakcie"}


# druhy podľa tlačiva DPPOv26 (vzor MF/014309/2026-721); U01 až U05 sú úvery a pôžičky z druhej časti tabuľky I
RELATED_KINDS_26 = {
    **{k: RELATED_KINDS[k] for k in ("01", "02", "03", "04", "05", "06", "07", "08", "09")},
    "10": "Prevod podniku alebo časti podniku", "11": "Služby manažérske", "12": "Služby výskumu a vývoja", "13": "Služby marketingové",
    "14": "Služby sprostredkovateľské", "15": "Služby podpory predaja", "16": "Služby prenájmu", "17": "Služby práce vo mzde",
    "18": "Služby správy aktív alebo portfólia", "19": "Služby ostatné", "20": "Licenčný poplatok - softvér",
    "21": "Licenčný poplatok - použitie predmetu priemyselného vlastníctva", "22": "Licenčný poplatok - franchise", "23": "Licenčný poplatok - know-how",
    "24": "Licenčný poplatok - ostatné typy nehmotného majetku", "25": "Úroky z úverov", "26": "Úroky z dlhopisov", "27": "Úroky z cash-poolingu",
    "28": "Úroky ostatné", "29": "Derivátové operácie", "30": "Platba na základe dohody o príspevkoch na náklady", "31": "Poistné", "32": "Zaistné",
    "33": "Odplaty za záruky", "34": "Kompenzačné platby pri zmluvnom výrobcovi", "35": "Kompenzačné úpravy pri reštrukturalizácii podnikania",
    "36": "Koncoročné kompenzačné úpravy", "37": "Ostatné transakcie",
    "U01": "Úver alebo pôžička", "U02": "Úver: dlhopisy", "U03": "Úver: zostatky z cash-poolingu", "U04": "Úver: zmenky", "U05": "Úver: ostatné"}
_KIND_25_TO_26 = {"10": "11", "11": "12", "12": "13", "13": "14", "14": "16", "15": "17", "16": "19", **{str(n): str(n + 3) for n in range(17, 35)}}


def dppo_form(year: int) -> int:
    """Vzor tlačiva priznania: 2026 pre zdaňovacie obdobia, ktorým lehota na podanie uplynie po 31. 12. 2026, inak 2025."""
    return 2026 if year >= 2026 else 2025


def related_kinds(year: int) -> dict:
    return RELATED_KINDS_26 if dppo_form(year) == 2026 else RELATED_KINDS


def period_of(company_id: int, year: int) -> tuple[str, str]:
    """Účtovné a zdaňovacie obdobie roka: kalendárny rok, v roku vzniku firmy odo dňa vzniku."""
    founded = (db.one("SELECT founded FROM companies WHERE id=?", (company_id,)) or {}).get("founded") or ""
    return (founded if founded[:4] == str(year) else f"{year}-01-01"), f"{year}-12-31"


def _span(company_id: int, year: int) -> tuple[str, str]:
    return tuple(".".join(reversed(d.split("-"))) for d in period_of(company_id, year))


def related_tx(company_id: int, year: int) -> list[dict]:
    kinds, rows = related_kinds(year), db.q("SELECT * FROM related_tx WHERE company_id=? AND year=? ORDER BY id", (company_id, year))
    for r in rows:              # riadok zapísaný podľa číselníka vzoru 2025 dostane v roku 2026 kód toho istého druhu z nového číselníka
        if kinds is RELATED_KINDS_26 and (r["form"] or 2025) < 2026:
            r["kind"] = _KIND_25_TO_26.get(r["kind"], r["kind"])
        r["kind_name"] = kinds.get(r["kind"], "")
        r["loan"] = r["kind"].startswith("U")
    return rows


def min_tax_register(company_id: int, year: int) -> list[dict]:
    """Kladné rozdiely medzi minimálnou daňou a daňou z minulých období (§ 46b ods. 5): zápočet najviac v troch bezprostredne
    nasledujúcich zdaňovacích obdobiach, od najstaršieho. used_prior = započítané pred začatím evidencie v programe."""
    out = []
    for m in db.q("SELECT * FROM min_tax WHERE company_id=? ORDER BY year", (company_id,)):
        used = db.q("SELECT use_year, amount FROM min_tax_use WHERE company_id=? AND min_year=? ORDER BY use_year", (company_id, m["year"]))
        prior = r2(m.get("used_prior") or 0)
        before = r2(prior + sum(u["amount"] for u in used if u["use_year"] < year))
        last = m["year"] + 3
        out.append({"year": m["year"], "amount": m["amount"], "note": m["note"], "used_prior": prior, "used_before": before, "last_year": last,
                    "available": r2(max(m["amount"] - before, 0)) if m["year"] < year <= last else 0.0, "expired": year > last, "uses": used})
    return out


def _hu(x: float) -> float:
    """Matematické zaokrúhlenie na centy (tlačivo: zaokruhli_matmj), bez prekvapení dvojkovej sústavy."""
    from decimal import ROUND_HALF_UP, Decimal
    return float(Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _turnover(company_id: int, account: str, year: int) -> float:
    r = db.one("""SELECT COALESCE(SUM(CASE WHEN e.md LIKE ? THEN e.amount ELSE 0 END) - SUM(CASE WHEN e.d LIKE ? THEN e.amount ELSE 0 END), 0) AS s
                  FROM entries e LEFT JOIN documents d ON d.id=e.doc_id WHERE e.company_id=? AND e.status='posted' AND e.date BETWEEN ? AND ?
                  AND COALESCE(d.kind, '') NOT IN ('PS', 'UZ')""", (account + "%", account + "%", company_id, f"{year}-01-01", f"{year}-12-31"))
    return r2(r["s"])


def _income_adjustments(items: list[dict], inputs: dict) -> list[dict]:
    """Tabuľka L vzoru 2026: úpravy zaúčtovaných výnosov na zdaniteľné príjmy. Z denníka sem patrí odpočítateľná položka na výnosovom
    účte (napr. dividenda alebo výnos zdanený zrážkou) ako zníženie a pripočítateľná položka na r. 110 ako zvýšenie; iné úpravy sa zadajú
    ručne (uprava_prijmov so znamienkom, uprava_prijmov_text)."""
    rows = []
    for i in items:
        amount = -i["op"] if i["op"] and (i["d"] or "")[:1] == "6" else i["pp"] if i["pp"] and i["row"] == "110" else 0
        if amount:
            rows.append({"text": " ".join((i["text"] or i["dppo_note"] or "").split())[:60], "amount": r2(amount), "row": i["row"]})
    if len(rows) > 25:                      # tlačivo má 26 riadkov: súčet podľa riadka priznania, jeden ostáva na ručnú úpravu
        rows = [{"text": f"{DPPO_LABELS.get('r' + k, 'Úprava')}"[:60], "amount": r2(sum(x["amount"] for x in rows if x["row"] == k)), "row": k}
                for k in sorted({x["row"] for x in rows})]
    if inputs.get("uprava_prijmov") not in (None, "", 0):
        rows.append({"text": str(inputs.get("uprava_prijmov_text") or "Iná úprava zdaniteľných príjmov")[:60], "amount": r2(float(inputs["uprava_prijmov"])), "row": ""})
    return rows


def dppo(company_id: int, year: int, inputs: dict | None = None) -> dict:
    """Kalkulácia dane z príjmov PO po riadkoch priznania (vzor 2025, od roka 2026 vzor 2026). Položky PP/OP z denníka sa zaraďujú do riadkov podľa
    entries.dppo_row (inak návrh podľa účtu), odpočet straty ide z evidencie strát (§ 30), preddavky a zápočet zahraničnej dane
    z denníka (analytiky v parametri dppo.ucty). Vstupy (inputs) ich vedia prepísať: strata_odpocet, preddavky, r710, mikro,
    bez_minimalnej_dane (§ 46b ods. 7), mesiacov (kratšie obdobie), r920 (zápočet minimálnej dane z minulých období)."""
    inputs = inputs or {}
    given = lambda k: inputs.get(k) not in (None, "")
    date_to = f"{year}-12-31"
    ks = synthetic_ks(company_id, date_to)
    naklady = r2(sum(v for a, v in ks.items() if a.startswith("5") and not a.startswith("59")))
    vynosy = r2(-sum(v for a, v in ks.items() if a.startswith("6")))
    R = {"r100": r2(vynosy - naklady)}
    items = db.q("""SELECT e.id, e.date, e.text, e.md, e.d, e.amount, e.pp, e.op, e.dppo_note, e.dppo_row, d.number AS doc
                    FROM entries e LEFT JOIN documents d ON d.id=e.doc_id
                    WHERE e.company_id=? AND e.status='posted' AND e.date BETWEEN ? AND ? AND (e.pp<>0 OR e.op<>0)
                    ORDER BY e.date""", (company_id, f"{year}-01-01", date_to))
    by_row: dict[str, float] = {}
    for i in items:
        side = "pp" if i["pp"] else "op"
        own = dppo_row(i["dppo_row"])
        i["row"] = own if own and _ROW_SIDE[own] == side else _default_row(i)
        i["row_auto"] = i["row"] != own
        by_row[i["row"]] = r2(by_row.get(i["row"], 0) + (i["pp"] or i["op"]))
    from . import assets
    tab_b = assets.tab_b(company_id, year)          # rozdiel účtovných a daňových odpisov hmotného majetku z evidencie majetku
    by_row["150"] = r2(by_row.get("150", 0) + tab_b["r150"])
    by_row["250"] = r2(by_row.get("250", 0) + tab_b["r250"])
    by_row["180"] = r2(by_row.get("180", 0) + float(inputs.get("pp_manual", 0)))
    by_row["290"] = r2(by_row.get("290", 0) + float(inputs.get("op_manual", 0)))
    tabA = {f"r{n:02d}": by_row.get(f"A{n}", 0.0) for n in range(1, 17)}
    tabA["r17"] = r2(sum(tabA.values()))
    for c in ("110", "140", "150", "170", "180", "210", "220", "230", "240", "250", "260", "270", "280", "290"):
        R["r" + c] = by_row.get(c, 0.0)
    R["r130"] = tabA["r17"]
    R["r200"] = r2(sum(R["r" + c] for c in ("110", "130", "140", "150", "170", "180")))
    R["r300"] = r2(sum(R["r" + c] for c in ("210", "220", "230", "240", "250", "260", "270", "280", "290")))
    v26 = dppo_form(year) == 2026
    p_from, p_to = period_of(company_id, year)
    first_year = p_from != f"{year}-01-01" or (db.one("SELECT founded FROM companies WHERE id=?", (company_id,)) or {}).get("founded") == p_from
    p_months = 13 - int(p_from[5:7])
    R["r301"] = R["r315" if v26 else "r310"] = R["r400"] = r400 = r2(R["r100"] + R["r200"] - R["r300"])
    # zdaniteľné príjmy (r. 560): vzor 2026 ich počíta v tabuľke L zo zaúčtovaných výnosov a úprav
    tabL = _income_adjustments(items, inputs) if v26 else []
    prijmy = r2(max(vynosy + sum(x["amount"] for x in tabL), 0))
    rule = db.param("dppo.strata", date_to, {"rokov": 5, "limit_percent": 50, "mikro_prijmy_do": 60000})
    # § 2 písm. w) bod 1 zákona 595/2003 (znenie k 31. 12. 2026): mikrodaňovníkom nie je závislá osoba, ktorá za toto obdobie realizuje
    # kontrolovanú transakciu. Riadok v tabuľke I za rok preto predvoľbu vypne; ručný prepínač ostáva. Mikrodaňovníkom nie je ani
    # daňovník so zdaňovacím obdobím kratším ako 12 mesiacov, teda firma v roku vzniku (ak nevznikla 1. januára).
    mikro_blocked = prijmy <= rule["mikro_prijmy_do"] and (bool(related_tx(company_id, year)) or bool(inputs.get("mensie_transakcie")))
    mikro_auto = prijmy <= rule["mikro_prijmy_do"] and not mikro_blocked and p_from == f"{year}-01-01"
    mikro = bool(inputs["mikro"]) if given("mikro") else mikro_auto
    # limit 50 % základu dane sa posudzuje pre každú stratu samostatne (stanovisko finančnej správy), spolu najviac do základu dane
    loss_limit = r2(max(r400, 0) * (1 if mikro else rule["limit_percent"] / 100))
    losses = loss_register(company_id, year)
    manual_loss = r2(min(float(inputs["strata_odpocet"]), max(r400, 0))) if given("strata_odpocet") else None
    left = manual_loss if manual_loss is not None else r2(max(r400, 0))
    for l in losses:                        # od najstaršej straty
        l["used_now"] = r2(min(l["available"], left) if manual_loss is not None else min(l["available"], loss_limit, left))
        l["remaining"] = r2(l["available"] - l["used_now"])
        left = r2(left - l["used_now"])
    auto_loss = r2(sum(l["used_now"] for l in losses)) if manual_loss is None else r2(sum(min(l["available"], loss_limit) for l in losses))
    r410 = manual_loss if manual_loss is not None else auto_loss
    R["r410"] = r410
    R["r500"] = R["r510"] = r500 = r2(r400 - r410)
    rates = db.param("dppo.sadzby", date_to)
    mins = db.param("dppo.minimalna_dan", date_to)
    if not rates or not mins:
        raise ValueError(f"Sadzby dane z príjmov pre rok {year} nie sú v parametroch programu (dppo.sadzby, dppo.minimalna_dan) - kalkuláciu dane za tento rok program neurobí")
    accts = db.param("dppo.ucty", date_to, {"preddavky": "341.100", "zahranicna_dan": "341.200"})
    adv_journal = _turnover(company_id, accts["preddavky"], year)
    foreign_journal = _turnover(company_id, accts["zahranicna_dan"], year)
    R["r560"] = prijmy
    R["r550"] = r550 = _tier(rates["tiers"], prijmy, "sadzba")
    R["r600"] = R["r700"] = r600 = r2(max(r500, 0) * r550 / 100)
    tabE = None
    if given("zahr_prijmy"):                # tabuľka E: zápočet dane zaplatenej v zahraničí metódou obyčajného zápočtu (k r. 710)
        e01, e02 = r2(r400), r2(float(inputs["zahr_prijmy"]))
        e08 = r2(float(inputs["zahr_dan"])) if given("zahr_dan") else r2(max(foreign_journal, 0))
        e03 = min(100.0, _hu(e02 / e01 * 100)) if e01 > 0 else 0.0
        e04 = _hu(r600 * e03 / 100)
        tabE = {"r01": e01, "r02": e02, "r03": e03, "r04": e04, "r05": 0.0, "r06": 0.0, "r07": 0.0, "r08": e08, "r09": e04, "r10": _hu(min(e08, e04))}
    R["r710"] = r710 = tabE["r10"] if tabE else float(inputs["r710"]) if given("r710") else r2(min(max(foreign_journal, 0), r600))
    R["r800"] = r800 = r2(max(r600 - r710, 0))
    months = int(inputs["mesiacov"]) if given("mesiacov") else p_months
    # § 46b ods. 7 písm. a): firma minimálnu daň neplatí za obdobie, v ktorom vznikla (okrem právneho nástupcu - vtedy sa prepínač vypne)
    no_min = bool(inputs["bez_minimalnej_dane"]) if given("bez_minimalnej_dane") else first_year
    R["r810"] = r810 = 0.0 if no_min else r2(_tier(mins["tiers"], prijmy, "dan") * months / 12)
    R["r820"] = r810 if r810 > r800 else 0.0
    R["r830"] = r2(max(r810 - r800, 0))
    R["r900"] = R["r820"]
    # zápočet kladného rozdielu z minulých období (tab. K): len na časť dane nad minimálnou daňou, od najstaršieho obdobia;
    # ručný vstup r920 sumu obmedzí, a ak evidencia nič neponúka, použije sa sám (starší postup bez evidencie)
    cap = r2(max(r800 - r810, 0))
    credits = min_tax_register(company_id, year)
    left = r2(min(float(inputs["r920"]), cap)) if given("r920") else cap
    for m in credits:
        m["used_now"] = r2(min(m["available"], left))
        m["remaining"] = r2(m["available"] - m["used_now"])
        left = r2(left - m["used_now"])
    r920 = r2(sum(m["used_now"] for m in credits))
    if not r920 and given("r920") and not any(m["available"] for m in credits):
        r920 = r2(min(float(inputs["r920"]), cap))
    R["r920"], R["r910"], R["r1000"] = r920, (r2(r800 - r810) if r920 else 0.0), (r2(r800 - r920) if r920 else 0.0)
    R["r1050"] = r1050 = r2(R["r900"] if r810 > r800 else (R["r1000"] if r920 else r800))
    prepayments = float(inputs["preddavky"]) if given("preddavky") else adv_journal
    R["r1010"] = R["r1040"] = r2(prepayments)
    R["r1080"] = r1050
    diff = r2(r1050 - prepayments)
    R["r1100"] = diff if diff > 5 else 0.0          # poznámka 3 tlačiva: daň na úhradu do 5 eur sa neplatí, uvádza sa nula
    R["r1101"] = r2(-diff) if diff < 0 else 0.0
    # § 42 ods. 6 a poučenie k r. 1110: základ z r. 500 krát sadzba, znížené len o úľavy; zápočet dane zaplatenej v zahraničí sa neodpočítava
    R["r1110"] = r2(max(r500, 0) * r550 / 100)
    span = lambda y: dict(zip(("od", "do"), _span(company_id, y)))
    tabD = [{**span(l["year"]), "r01": l["amount"], "r02": l["used_now"], "r03": l["remaining"], "r04": l["used_before"]}
            for l in losses if not l["expired"] and l["year"] < year and (l["available"] > 0)]
    src = [db.one("SELECT key, valid_from, source, note FROM params WHERE key=? AND valid_from<=? "
                  "ORDER BY valid_from DESC LIMIT 1", (k, date_to)) for k in ("dppo.sadzby", "dppo.minimalna_dan")]
    tabK = [{**span(m["year"]), "s2": m["amount"], "s3": m["used_before"], "s4": m["used_now"], "s5": m["remaining"]}
            for m in credits if m["year"] < year <= m["last_year"] and m["available"] > 0][-4:]
    labels = {**DPPO_LABELS, **(DPPO_LABELS_26 if v26 else {})}
    return {"year": year, "form": 2026 if v26 else 2025, "period": {"od": p_from, "do": p_to, "months": p_months, "first": first_year}, "no_min": no_min,
            "tabL": tabL, "prijmy": prijmy, "mensie_transakcie": bool(inputs.get("mensie_transakcie")), **R, "vynosy": vynosy, "naklady": naklady, "items": items, "rows": R, "tabA": tabA, "tabD": tabD,
            "tabE": tabE, "tabK": tabK, "tabI": related_tx(company_id, year), "min_tax": credits, "min_tax_current": R["r830"], "min_tax_cap": cap,
            "tabF": {"r01": vynosy, "r02": naklady, "r03": R["r100"]}, "tabB": tab_b, "labels": labels,
            "row_codes": [{"code": c, "side": sd, "text": t} for c, sd, t in DPPO_ROWS],
            "preddavky": prepayments, "doplatok": diff,
            "zauctovanie": {"md": "591", "d": "341", "amount": r1050}, "sources": src,
            "losses": losses, "loss_limit": loss_limit, "loss_auto": auto_loss, "mikro": mikro, "mikro_auto": mikro_auto, "mikro_blocked": mikro_blocked,
            "mikro_limit": rule["mikro_prijmy_do"], "loss_current": r2(-r400) if r400 < 0 else 0.0,
            "accounts": accts, "preddavky_dennik": adv_journal, "zahranicna_dan_dennik": foreign_journal,
            "manual": [k for k in ("strata_odpocet", "preddavky", "r710") if given(k)]}


def record_tax_year(company_id: int, year: int, inputs: dict | None = None, actor: str = "user") -> dict:
    """Zapíše výsledok roka do evidencie strát: novú stratu roka a čerpanie starších strát podľa kalkulácie."""
    t = dppo(company_id, year, inputs)
    db.run("DELETE FROM tax_loss_use WHERE company_id=? AND use_year=?", (company_id, year))
    for l in t["losses"]:
        if l["used_now"] > 0:
            db.run("INSERT INTO tax_loss_use(company_id, loss_year, use_year, amount) VALUES (?,?,?,?)", (company_id, l["year"], year, l["used_now"]))
    if t["loss_current"] > 0:
        db.run("INSERT OR REPLACE INTO tax_losses(company_id, year, amount, note) VALUES (?,?,?,?)",
               (company_id, year, t["loss_current"], f"z kalkulácie DPPO {year}"))
    else:
        db.run("DELETE FROM tax_losses WHERE company_id=? AND year=? AND note LIKE 'z kalkulácie DPPO%'", (company_id, year))
    db.run("DELETE FROM min_tax_use WHERE company_id=? AND use_year=?", (company_id, year))
    for m in t["min_tax"]:
        if m["used_now"] > 0:
            db.run("INSERT INTO min_tax_use(company_id, min_year, use_year, amount) VALUES (?,?,?,?)", (company_id, m["year"], year, m["used_now"]))
    if t["min_tax_current"] > 0:
        db.run("INSERT OR REPLACE INTO min_tax(company_id, year, amount, used_prior, note) VALUES (?,?,?,0,?)",
               (company_id, year, t["min_tax_current"], f"z kalkulácie DPPO {year}"))
    else:
        db.run("DELETE FROM min_tax WHERE company_id=? AND year=? AND note LIKE 'z kalkulácie DPPO%'", (company_id, year))
    db.audit(actor, company_id, "tax-year", "tax", None, {"year": year, "r410": t["r410"], "loss": t["loss_current"], "r830": t["min_tax_current"], "r920": t["r920"]})
    return {"year": year, "loss_recorded": t["loss_current"], "loss_used": t["r410"], "register": loss_register(company_id, year + 1),
            "min_tax_recorded": t["min_tax_current"], "min_tax_used": t["r920"]}


def interim(company_id: int, year: int, as_of: str | None = None, extra_revenue: float = 0,
            extra_cost: float = 0) -> dict:
    """Priebežný výsledok, výhľad do konca roka a odhad dane - podklad pre mail klientovi.

    Výhľad = skutočnosť + lineárny dopočet podľa uzavretých mesiacov + známe budúce náklady
    zo splátkových kalendárov a časového rozlíšenia (tie sa nedopočítavajú lineárne dvakrát).
    """
    from . import schedules
    as_of = as_of or dt.date.today().isoformat()
    as_of = min(as_of, f"{year}-12-31")
    ks = {a: v["ks"] for a, v in balances(company_id, as_of, synthetic=True).items()}
    naklady = r2(sum(v for a, v in ks.items() if a.startswith("5") and not a.startswith("59")))
    vynosy = r2(-sum(v for a, v in ks.items() if a.startswith("6")))
    last = db.one("SELECT max(date) AS d FROM entries WHERE company_id=? AND status='posted' AND date<=? "
                  "AND (md LIKE '5%' OR d LIKE '6%')", (company_id, as_of))["d"] or as_of
    ld = dt.date.fromisoformat(last)
    import calendar
    at = lambda d, start=False: (d.month - 1) + (d.day - start) / calendar.monthrange(d.year, d.month)[1]
    begin = dt.date.fromisoformat(period_of(company_id, year)[0])           # firma, ktorá v roku vznikla, má prvé mesiace mimo prepočtu
    months_done = max(at(ld) - at(begin, True), 1 / 31)                      # uplynutá časť obdobia v mesiacoch
    remaining = 12 - at(ld)
    from . import assets
    known = r2(schedules.future_costs(company_id, last, f"{year}-12-31") + assets.future_costs(company_id, last, f"{year}-12-31"))
    # náklady, ktoré prišli zo zmlúv a z odpisového plánu, sa lineárne nedopočítavajú - ich budúcnosť poznáme presne
    sched = db.one("""SELECT coalesce(sum(e.amount),0) AS s FROM entries e JOIN documents d ON d.id=e.doc_id
                      WHERE e.company_id=? AND e.status='posted' AND d.source IN ('schedule', 'asset') AND e.md LIKE '5%'
                      AND e.date BETWEEN ? AND ?""", (company_id, f"{year}-01-01", as_of))["s"]
    proj_rev = r2(vynosy + vynosy / months_done * remaining + extra_revenue)
    proj_cost = r2(naklady + (naklady - sched) / months_done * remaining + known + extra_cost)
    rates = db.param("dppo.sadzby", f"{year}-12-31")
    mins = db.param("dppo.minimalna_dan", f"{year}-12-31")
    if not rates or not mins:           # rok pred prvým riadkom parametrov: jasná hláška ako pri kalkulácii dane, nie chyba 500
        raise ValueError(f"Sadzby dane z príjmov pre rok {year} nie sú v parametroch programu (dppo.sadzby, dppo.minimalna_dan) - kalkuláciu dane za tento rok program neurobí")
    pp = db.one("SELECT coalesce(sum(pp),0) AS pp, coalesce(sum(op),0) AS op FROM entries WHERE company_id=? "
                "AND status='posted' AND date BETWEEN ? AND ?", (company_id, f"{year}-01-01", as_of))
    base = r2(proj_rev - proj_cost + pp["pp"] - pp["op"])
    rate = _tier(rates["tiers"], proj_rev, "sadzba")
    company = db.one("SELECT name, founded FROM companies WHERE id=?", (company_id,))
    min_tax = 0.0 if (company["founded"] or "")[:4] == str(year) else _tier(mins["tiers"], proj_rev, "dan")
    tax = r2(max(max(base, 0) * rate / 100, min_tax))
    f = lambda x: f"{x:,.0f}".replace(",", " ")
    vh, pvh = r2(vynosy - naklady), r2(proj_rev - proj_cost)
    mail = (f"v prílohe posielam priebežný výsledok hospodárenia za rok {year} s výhľadom do konca roka "
            f"a odhadom dane z príjmov.\n\n"
            f"- Výnosy doteraz: {f(vynosy)} €\n"
            f"- Výsledok pred zdanením doteraz: {'zisk' if vh >= 0 else 'strata'} {f(abs(vh))} €\n"
            f"- Výhľad na celý rok {year}: {'zisk' if pvh >= 0 else 'strata'} približne {f(abs(pvh))} €\n"
            f"- Odhad dane z príjmov za rok {year}: {f(tax)} €\n\n"
            f"Čísla vychádzajú z dokladov zaúčtovaných do {dt.date.fromisoformat(last).strftime('%d.%m.%Y')}, "
            f"takže sa ešte spresnia.")
    return {"company": company["name"], "year": year, "as_of": as_of, "last_posted": last,
            "vynosy": vynosy, "naklady": naklady, "vh": vh, "months_done": months_done,
            "known_future_costs": known, "proj_vynosy": proj_rev, "proj_naklady": proj_cost, "proj_vh": pvh,
            "zaklad_dane": base, "sadzba": rate, "odhad_dane": tax, "mail": mail,
            # rozpis odhadu pre správu klientovi: položky z denníka upravujúce základ, daň zo základu a minimálna daň
            "pripocitatelne": r2(pp["pp"]), "odpocitatelne": r2(pp["op"]), "dan_zo_zakladu": r2(max(base, 0) * rate / 100),
            "minimalna_dan": r2(min_tax), "extra_revenue": r2(extra_revenue), "extra_cost": r2(extra_cost)}


def apply_maturity_reclass(uz: dict, company_id: int, as_of: str) -> dict:
    """Súvaha: časť úverov splatná do 1 roka patrí do bežných bankových úverov (r. 44), nie do dlhodobých (r. 37).
    Rozdelenie nevie dať hlavná kniha - berie sa zo splátkových kalendárov."""
    from . import schedules
    short = sum(r["do_1r"] for r in schedules.commitments(company_id, as_of)["rows"] if r["kind"] == "loan")
    s = uz["suvaha"]
    move = round(min(short, s.get("r37", 0)))
    if move > 0:
        s["r37"] -= move
        s["r44"] = s.get("r44", 0) + move
        uz["notes"].append(f"Z dlhodobých bankových úverov (r. 37) je {move} EUR splatných do 1 roka presunutých do r. 44 "
                           f"podľa splátkových kalendárov.")
    return uz


def dppo_inputs(company_id: int, year: int) -> dict:
    """Vstupy kalkulácie DPPO, ktoré účtovník zadal na obrazovke (odpočet straty, mikrodaňovník, mesiace, ručné položky...).
    Sú uložené pri firme, aby kontrola pred uzávierkou a zaúčtovanie dane počítali s tým istým, čo je na obrazovke a v priznaní."""
    r = db.one("SELECT dppo_inputs FROM companies WHERE id=?", (company_id,)) or {}
    try:
        return (json.loads(r.get("dppo_inputs") or "{}")).get(str(year)) or {}
    except ValueError:
        return {}


def save_dppo_inputs(company_id: int, year: int, inp: dict) -> None:
    r = db.one("SELECT dppo_inputs FROM companies WHERE id=?", (company_id,)) or {}
    try:
        allv = json.loads(r.get("dppo_inputs") or "{}")
    except ValueError:
        allv = {}
    allv[str(year)] = inp or {}
    db.run("UPDATE companies SET dppo_inputs=? WHERE id=?", (json.dumps(allv, ensure_ascii=False), company_id))
