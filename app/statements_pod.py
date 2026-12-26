"""Súvaha a výkaz ziskov a strát Úč POD z konečných stavov účtov.

Riadky, ich texty a účty patriace do riadka sa čítajú z oficiálnej šablóny Registra účtovných závierok
(šablóna 699 "Úč POD", MF/18009/2014-74; app/data/ruz_sablona_699_uc_pod.json). Text riadka nesie účty v zátvorke,
korekcie medzi lomkami a pri súčtových riadkoch vzorec ("r. 04 až r. 10"). Kde šablóna ten istý účet (s príponou A)
uvádza vo viacerých riadkoch, rozhoduje predvolené zaradenie PREF; účet si môže niesť vlastný riadok (accounts.pod_row).
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

TEMPLATE = Path(__file__).parent / "data" / "ruz_sablona_699_uc_pod.json"

# predvolený riadok tam, kde šablóna pripúšťa viac riadkov: bez prepojených osôb, krátkodobé, "ostatné"
PREF = {
    "A": {"061": 22, "062": 23, "063": 24, "066": 25, "067": 27, "069": 28, "251": 68, "253": 68, "256": 68, "257": 68,
          "311": 57, "312": 57, "313": 57, "314": 57, "315": 57, "316": 58, "335": 65, "351": 59, "354": 61, "355": 61, "358": 61,
          "371": 65, "373": 64, "374": 65, "375": 65, "376": 64, "378": 65, "381": 76, "382": 76, "385": 78},
    "K": {"391": 57, "291": 68, "191": 35, "192": 36, "193": 36, "194": 37, "195": 38, "196": 39},
    "P": {"255": 140, "316": 127, "321": 126, "322": 126, "323": 137, "324": 126, "325": 126, "326": 126, "336": 132, "361": 128,
          "372": 135, "373": 134, "377": 134, "383": 143, "384": 145, "417": 88, "421": 88, "423": 91, "427": 92, "451": 119, "459": 120,
          "461": 121, "471": 108, "473": 113, "474": 115, "475": 111, "476": 106, "478": 112, "479": 110},
    "V": {"562": 51, "662": 41, "665": 34, "666": 38},
}
GROUP_FALLBACK = {"A": {"31": 57, "33": 65, "35": 61, "06": 28, "25": 68}, "K": {"09": None, "19": 39, "29": 68},
                  "P": {"32": 126, "36": 128, "47": 110, "46": 121, "42": 92}, "V": {}}


@lru_cache(maxsize=1)
def template() -> dict:
    """{'A': {riadok: {...}}, 'P': ..., 'V': ...} - označenie, text, účty (tokeny), korekcie, vzorec."""
    data = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    out = {}
    for key, tab in zip("APV", data["tabulky"]):
        rows = {}
        for r in tab["riadky"]:
            text = r["text"]["sk"]
            clean = text.replace("(+/-)", " ").replace("/+-/", " ").replace("+/-", " ").replace("/-/", " ")
            m = re.search(r"r\.\s*\d", clean)
            formula = clean[m.start():] if m else None
            head = clean[:m.start()] if m else clean
            if formula and re.search(r"\(\s*$", head):
                formula = "(" + formula
            corr = []
            if key == "A":
                c = re.search(r"-\s*/([^/]*)/\s*$", head)
                if c:
                    corr = re.findall(r"\d{2}[\dX]", c.group(1))
                    head = head[:c.start()]
            tokens = re.findall(r"\b\d{2}[\dX](?=A?\b)", head) + [g + "X" for g in re.findall(r"účtová skupina (\d{2})", head)]
            rows[r["cisloRiadku"]] = {"n": r["cisloRiadku"], "mark": r.get("oznacenie", ""), "text": text,
                                      "accounts": [] if formula else tokens, "corr": [] if formula else corr, "formula": formula}
        out[key] = rows
    return out


def _evaluate(formula: str, val) -> float:
    """'r. 42 + r. 46 až r. 52' -> súčet; povolené sú len odkazy na riadky, +, -, zátvorky a 'až'."""
    toks = re.findall(r"r\.\s*(\d+)|(až)|([+\-()])", formula)
    expr, i = [], 0
    while i < len(toks):
        num, az, op = toks[i]
        if num and i + 2 < len(toks) and toks[i + 1][1] and toks[i + 2][0]:
            expr.append("(" + "+".join(str(val(n)) for n in range(int(num), int(toks[i + 2][0]) + 1)) + ")")
            i += 3
            continue
        expr.append(str(val(int(num))) if num else op if op else "")
        i += 1
    out, depth = [], 0                  # zátvorky z textu riadka nemusia byť spárované (napr. ukončujúca zátvorka názvu)
    for tok in expr:
        if tok == ")":
            if depth == 0:
                continue
            depth -= 1
        elif tok == "(":
            depth += 1
        out.append(tok)
    s = "".join(out) + ")" * depth
    s = re.sub(r"\)\(", ")+(", s).replace("--", "+").replace("+-", "-").replace("()", "0")
    return float(eval(s, {"__builtins__": {}}, {})) if s else 0.0     # noqa: S307 - len čísla a operátory z pribalenej šablóny


def _candidates(tab: dict, account: str, field: str) -> list[int]:
    exact = [n for n, r in tab.items() if account in r[field]]
    return exact or [n for n, r in tab.items() if account[:2] + "X" in r[field]]


def _default(kind: str, acct: str, cands: list[int]) -> int | None:
    if len(cands) == 1:
        return cands[0]
    return PREF[kind].get(acct) or GROUP_FALLBACK[kind].get(acct[:2]) or (cands[0] if cands else None)


@lru_cache(maxsize=1024)
def row_options(acct: str) -> dict:
    """Riadky Úč POD, do ktorých tlačivo pripúšťa syntetický účet, a predvolené zaradenie (pre účtový rozvrh)."""
    t, a = template(), acct[:3]
    if a[:1] in "56":
        c = _candidates(t["V"], a, "accounts")
        d = _default("V", a, c)
        return {"default": f"VZaS r. {d}" if d else "", "options": [{"n": n, "tab": "V", "text": t["V"][n]["text"]} for n in c]}
    if a[:1] == "7":
        return {"default": "", "options": []}
    ca, ck, cp = _candidates(t["A"], a, "accounts"), _candidates(t["A"], a, "corr"), _candidates(t["P"], a, "accounts")
    if a == "431":
        return {"default": "pasíva r. 98 / 99 podľa znamienka", "options": []}
    if ck and not ca:
        d = _default("K", a, ck)
        return {"default": f"korekcia r. {d}" if d else "", "options": [{"n": n, "tab": "A", "text": t["A"][n]["text"]} for n in ck]}
    parts = ([f"aktíva r. {_default('A', a, ca)}"] if ca else []) + ([f"pasíva r. {_default('P', a, cp)}"] if cp else [])
    return {"default": " / ".join(parts), "options": [{"n": n, "tab": "A", "text": t["A"][n]["text"]} for n in ca] + [{"n": n, "tab": "P", "text": t["P"][n]["text"]} for n in cp]}


def _sums(t: dict, A: dict, P: dict, V: dict) -> None:
    for _ in range(6):                      # súčtové riadky podľa vzorcov v šablóne (viac prechodov kvôli závislostiam)
        for n, r in t["A"].items():
            if r["formula"]:
                for col in (0, 1, 2):
                    A[n][col] = round(_evaluate(r["formula"], lambda x, c=col: A[x][c] if x in A else 0))
        for n, r in t["V"].items():
            if r["formula"]:
                V[n] = round(_evaluate(r["formula"], lambda x: V.get(x, 0)))
        V[1] = V.get(3, 0) + V.get(4, 0) + V.get(5, 0)
        for n, r in t["P"].items():
            if r["formula"]:
                P[n] = round(_evaluate(r["formula"], lambda x: A[x][2] if x in A else P.get(x, 0)))


def resum(uz: dict) -> dict:
    """Prepočíta súčtové riadky po presunoch medzi riadkami (splatnosť)."""
    _sums(template(), uz["aktiva"], uz["pasiva"], uz["vzas"])
    return {"diff": uz["aktiva"][1][2] - uz["pasiva"][79]}


def compute(ks: dict[str, float], overrides: dict[str, int] | None = None) -> dict:
    """ks: konečné stavy účtov (MD kladné), kľúč je syntetický účet alebo analytika s vlastným riadkom. overrides: {účet: riadok}
    z účtového rozvrhu - riadok analytiky má prednosť pred riadkom syntetického účtu. Vráti aktíva [brutto, korekcia, netto],
    pasíva a VZaS po riadkoch."""
    t = template()
    overrides = overrides or {}
    gross, corr, pas, vz = {}, {}, {}, {}
    unknown, warn = [], []

    def pick(kind: str, acct: str, cands: list[int]) -> int | None:
        if acct in overrides:
            return overrides[acct]
        if acct[:3] in overrides:
            return overrides[acct[:3]]
        acct = acct[:3]
        if len(cands) == 1:
            return cands[0]
        pref = PREF[kind].get(acct) or GROUP_FALLBACK[kind].get(acct[:2])
        if pref:
            return pref
        if cands:
            warn.append(f"účet {acct}: šablóna pripúšťa riadky {cands}, použitý {cands[0]} - nastav riadok v účtovom rozvrhu")
            return cands[0]
        return None

    for acct, k in ks.items():
        if not k or acct[:1] == "7":
            continue
        a = acct[:3]
        if a[:1] in "56":
            row = pick("V", acct, _candidates(t["V"], a, "accounts"))
            if row is None:
                unknown.append((acct, round(k, 2)))
            else:
                vz[row] = vz.get(row, 0) + (k if a[:1] == "5" else -k)
            continue
        if a == "431":                      # výsledok v schvaľovaní: zisk k nerozdelenému zisku, strata k neuhradenej strate
            pas[98 if k < 0 else 99] = pas.get(98 if k < 0 else 99, 0) - k
            continue
        ca, ck, cp = (_candidates(t["A"], a, "accounts"), _candidates(t["A"], a, "corr"), _candidates(t["P"], a, "accounts"))
        forced = overrides.get(acct) or overrides.get(a)
        if forced and not (ck and not ca):          # riadok z rozvrhu určuje aj stranu súvahy
            if forced in t["A"]:
                gross[forced] = gross.get(forced, 0) + k
            else:
                pas[forced] = pas.get(forced, 0) - k
            continue
        if ck and not ca:
            row = pick("K", acct, ck)
            if row is None:
                warn.append(f"opravná položka {acct} ({-k:.2f}) nemá určený riadok - nastav ho v účtovom rozvrhu")
                unknown.append((acct, round(k, 2)))
            else:
                corr[row] = corr.get(row, 0) - k
        elif ca and (not cp or k > 0):
            row = pick("A", a, ca)
            gross[row] = gross.get(row, 0) + k
            if k < 0:
                warn.append(f"aktívny účet {acct} má zostatok na strane Dal ({k:.2f})")
        elif cp:
            row = pick("P", a, cp)
            pas[row] = pas.get(row, 0) - k
        else:
            unknown.append((acct, round(k, 2)))

    A = {n: [round(gross.get(n, 0)), round(corr.get(n, 0)), 0] for n in t["A"]}
    for v in A.values():
        v[2] = v[0] - v[1]
    P = {n: round(pas.get(n, 0)) for n in t["P"]}
    V = {n: round(vz.get(n, 0)) for n in t["V"]}
    _sums(t, A, P, V)
    notes = ["Čistý obrat (r. 01 VZaS) je vypočítaný ako tržby z predaja tovaru, výrobkov a služieb (r. 03 až r. 05)."]
    if P[100] != V[61]:
        notes.append(f"Výsledok hospodárenia v súvahe (r. 100: {P[100]}) sa od výkazu ziskov a strát (r. 61: {V[61]}) líši o {P[100] - V[61]} "
                     "- pri rozdiele nad pár eur skontroluj nezaradené účty.")
    labels = {k: {n: {"mark": r["mark"], "text": r["text"], "sum": bool(r["formula"])} for n, r in t[k].items()} for k in "APV"}
    return {"form": "POD", "aktiva": A, "pasiva": P, "vzas": V, "diff": A[1][2] - P[79], "result_gap": P[100] - V[61],
            "unknown_accounts": unknown, "warnings": warn, "notes": notes, "labels": labels}
