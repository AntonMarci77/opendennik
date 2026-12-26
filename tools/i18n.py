"""Jazykové verzie: výpis textov rozhrania z app/static/app.js a kontrola, či majú anglický preklad.

    python tools/i18n.py            texty bez prekladu (prázdny výstup = všetko preložené)
    python tools/i18n.py --all      aj kandidáti bez diakritiky (medzi nimi sú aj kľúče a triedy z kódu, tie preklad nepotrebujú)

Text v šablóne `...${x}...` má kľúč s číslovanými miestami: "Na úhradu {0} {1}".
Preklady sú v app/static/i18n_en.js (rozhranie) a app/static/i18n_en_srv.js (hlášky a číselníky zo servera).
"""
import json, re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SK = "áäčďéíĺľňóôŕšťúýžÁÄČĎÉÍĹĽŇÓÔŔŠŤÚÝŽ"
REGEX_BEFORE = set("(,=:[!&|?{};+-*%<>~^") | {""}


def tokens(src: str, base: int = 0):
    """Vráti reťazce zo zdrojového kódu JS: ('s', text) pre '..' a "..", ('t', kľúč) pre šablóny; vnorené šablóny rekurzívne."""
    out, i, n, prev = [], 0, len(src), ""
    while i < n:
        c = src[i]
        if c in " \t\r\n":
            i += 1; continue
        if src.startswith("//", i):
            i = src.find("\n", i); i = n if i < 0 else i; continue
        if src.startswith("/*", i):
            i = src.find("*/", i) + 2; continue
        if c == "/" and prev in REGEX_BEFORE:                # regulárny výraz
            j, cls = i + 1, False
            while j < n and (src[j] != "/" or cls):
                if src[j] == "\\": j += 1
                elif src[j] == "[": cls = True
                elif src[j] == "]": cls = False
                j += 1
            i, prev = j + 1, "x"; continue
        if c in "'\"":
            j, buf = i + 1, []
            while src[j] != c:
                if src[j] == "\\":
                    buf.append({"n": "\n", "t": "\t"}.get(src[j + 1], src[j + 1])); j += 2
                else:
                    buf.append(src[j]); j += 1
            out.append(("s", "".join(buf), src[max(0, i - 40):i], src[j + 1:j + 4], base + i, base + j + 1)); i, prev = j + 1, "x"; continue
        if c == "`":
            j, buf, k = i + 1, [], 0
            while src[j] != "`":
                if src[j] == "\\":
                    buf.append({"n": "\n", "t": "\t"}.get(src[j + 1], src[j + 1])); j += 2
                elif src.startswith("${", j):
                    depth, e = 1, j + 2
                    while depth:                              # koniec výrazu ${...} s ohľadom na vnorené reťazce a zátvorky
                        ch = src[e]
                        if ch in "'\"`":
                            e = _skip(src, e)
                            continue
                        depth += ch == "{"; depth -= ch == "}"; e += 1
                    out.extend(tokens(src[j + 2:e - 1], base + j + 2))
                    buf.append("{%d}" % k); k += 1; j = e
                else:
                    buf.append(src[j]); j += 1
            out.append(("t", "".join(buf), src[max(0, i - 40):i], src[j + 1:j + 4], base + i, base + j + 1)); i, prev = j + 1, "x"; continue
        prev = c if not (c.isalnum() or c in "_$)]") else "x"
        i += 1
    return out


def _skip(src, i):
    q = src[i]; j = i + 1
    while src[j] != q:
        if src[j] == "\\": j += 1
        elif q == "`" and src.startswith("${", j):
            depth, j = 1, j + 2
            while depth:
                ch = src[j]
                if ch in "'\"`":
                    j = _skip(src, j); continue
                depth += ch == "{"; depth -= ch == "}"; j += 1
            continue
        j += 1
    return j + 1


CODE_KEYS = "class|style|type|id|href|accept|list|k|g|cls|target|method|rel|src|for|role|autocomplete|inputmode|step|min|max|name|kind|fmt|form|download|colspan|rowspan|data-\\w+"
CODE_CALLS = r"(?:\bh|api|\$|\bC|go|addEventListener|removeEventListener|getAttribute|setAttribute|querySelector|querySelectorAll|includes|startsWith|endsWith|split|indexOf|get|has|add|delete|append|createElement|toLocaleString|localeCompare|closest|matches|open|test|replace|padStart|padEnd|getItem|setItem|Set|encodeURIComponent)"


def ui_text(s: str, before: str = "", after: str = "") -> bool:
    """Text pre človeka: má písmená a nestojí na mieste, kde je v kóde kľúč, trieda, štýl, cesta alebo porovnávaná hodnota."""
    t = s.strip()
    core = re.sub(r"\{\d+\}", "", t)
    if not re.search(r"[A-Za-z" + SK + "]{2}", core):
        return False
    if any(ch in core for ch in SK):
        return True
    b = before.rstrip()
    if re.search(r"(?:[{,(]\s*|\s)(?:" + CODE_KEYS + r")\s*:\s*(?:[^,;{}?]*\?[^,;{}]*)?$", " " + before):      # hodnota vlastnosti class:, style:, k: ...
        return False
    if re.search(CODE_CALLS + r"\(\s*$", before) or re.search(r"(?:[=!]==?|\bcase|\bin|\btypeof)\s*$", b) or b.endswith("["):
        return False
    if re.match(r"\s*(?:[=!]==?|\])", after) or (re.match(r"\s*:", after) and re.search(r"[{,]\s*$", before)):     # porovnanie, index, kľúč objektu
        return False
    if re.match(r"^(/|#|\.\w|\?|&|https?:|application/|text/|image/)", t) or re.search(r"[;{}=<>]|:\s*\d|\dpx", core):
        return False
    if re.fullmatch(r"[A-Z0-9_.\-]{1,4}|[a-z]+[A-Z]\w*|\w+[._-]\w+", core):                                     # kódy (A1, FV), camelCase, názvy s bodkou
        return False
    return True


def strings():
    seen, out = set(), []
    for kind, s, before, after, _a, _b in tokens((ROOT / "app/static/app.js").read_text(encoding="utf8")):
        key = s.strip()
        if key and key not in seen and ui_text(key, before, after):
            seen.add(key); out.append(key)
    return out


def dictionary(name="i18n_en.js"):
    p = ROOT / "app/static" / name
    if not p.exists():
        return {}
    return json.loads(re.search(r"=\s*(\{.*\})\s*;", p.read_text(encoding="utf8"), re.S).group(1))


def missing(all_candidates=False):
    """Texty s diakritikou musia mať preklad. S all_candidates aj texty bez diakritiky, pri ktorých sa nedá spoľahlivo rozlíšiť text od kódu."""
    d = {**dictionary(), **dictionary("i18n_en_srv.js")}
    return [s for s in strings() if s not in d and (all_candidates or any(ch in SK for ch in s))]


def bad_placeholders():
    """Preklad musí mať tie isté miesta {0}, {1} ako slovenský text."""
    d = {**dictionary(), **dictionary("i18n_en_srv.js")}
    return [k for k, v in d.items() if sorted(re.findall(r"\{\d+\}", k)) != sorted(re.findall(r"\{\d+\}", v))]


if __name__ == "__main__":
    rows = missing("--all" in sys.argv)
    for s in rows:
        print(json.dumps(s, ensure_ascii=False))
    for k in bad_placeholders():
        print("MIESTA {n} NESEDIA:", json.dumps(k, ensure_ascii=False))
