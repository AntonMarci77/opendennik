#!/usr/bin/env python3
"""Príprava šablón tlačív účtovnej závierky pre app/forms_pdf.py (jednorazový nástroj, nie súčasť behu programu).

Z PDF finančnej správy vyrobí čisté pozadie tlačiva a mapu polí (názov, strana, x, y, šírka, výška v bodoch PDF):
  UZMUJ - z PDF s formulárovými poľami (uloženého z eDane): polia sa prečítajú a z dokumentu odstránia,
  UZPOD - z vyplneného PDF z portálu, kde sú polia "sploštené" na objekty /Xi...: ich obsah sa vyprázdni
          a názvy polí sa určia z polohy (riadky tlačiva idú zhora nadol).
  DPPO  - zo vzoru tlačiva, ktorý Ministerstvo financií vydalo vo Finančnom spravodajcovi (PDF bez polí): polia sú biele okienka tlačiva
          a mená dostanú podľa poradia riadkov (dppo26, vzor MF/014309/2026-721).
Potrebuje pikepdf a pdfplumber:  python tools/build_forms.py muj <vstup.pdf> | pod <vstup.pdf> [kontrola.xml] | dppo26 <vzor.pdf>
"""
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pdfplumber
import pikepdf

OUT = Path(__file__).parent.parent / "app" / "data" / "forms"


def _save(name: str, pdf: pikepdf.Pdf, fields: list) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for key in ("/AcroForm", "/Perms"):          # prázdny formulár a oprávnenia podpisu z pôvodného PDF do šablóny nepatria
        if key in pdf.Root:
            del pdf.Root[key]
    with pdf.open_metadata() as meta:
        for k in list(meta.keys()):
            del meta[k]
    pdf.save(OUT / f"{name}.pdf")
    box = [float(v) for v in pdf.pages[0].MediaBox]
    (OUT / f"{name}.json").write_text(json.dumps({"size": [box[2], box[3]], "pages": len(pdf.pages), "fields": fields}, ensure_ascii=False,
                                                 separators=(",", ":")), encoding="utf8")
    with pdfplumber.open(OUT / f"{name}.pdf") as p:
        text = " ".join(pg.extract_text() or "" for pg in p.pages)
    print(name, "polí:", len(fields), "strán:", len(pdf.pages))
    return text


def muj(src: str, out: str = "UZMUJv14") -> None:
    pdf = pikepdf.Pdf.open(src)
    fields = []
    for pi, pg in enumerate(pdf.pages):
        keep = []
        for a in pg.get("/Annots", []):
            if a.get("/Subtype") != "/Widget":
                keep.append(a)
                continue
            name = str(a.get("/T") or a.Parent.T)
            x0, y0, x1, y1 = (float(v) for v in a.Rect)
            if name != "print":
                fields.append([name, pi, round(x0, 2), round(y0, 2), round(x1 - x0, 2), round(y1 - y0, 2)])
        pg["/Annots"] = pikepdf.Array(keep)
    _save(out, pdf, fields)


def pod(src: str, check_xml: str | None = None) -> None:
    pdf = pikepdf.Pdf.open(src)
    fields, texts = [], {}
    counters = {"A": 0, "P": 78, "V": 0}
    for pi, pg in enumerate(pdf.pages):
        xo, cm, place = pg.Resources.XObject, None, []
        for operands, op in pikepdf.parse_content_stream(pg):
            if str(op) == "cm":
                cm = [float(v) for v in operands]
            elif str(op) == "Do" and str(operands[0]).startswith("/Xi"):
                o = xo[str(operands[0])]
                m = re.search(rb"\((.*?)\)\s*Tj", o.read_bytes())
                place.append({"x": round(cm[4], 2), "y": round(cm[5], 2), "w": round(float(o.BBox[2]), 2), "h": round(float(o.BBox[3]), 2),
                              "text": m.group(1).decode("cp1250") if m else "", "obj": o})
        named = []
        if pi == 0:
            order = sorted(place, key=lambda p: (-p["y"], p["x"]))
            names = ["den", "mesiac", "rok", "zood_mes", "zood_rok", "dic", "uzr", "mala", "zodo_mes", "zodo_rok", "uzm", "velka", "ico",
                     "bpood_mes", "bpood_rok", "uzp", "sknace1", "sknace2", "sknace3", "bpodo_mes", "bpodo_rok", "ucto1", "ucto2",
                     "s_ulica", "s_cislo", "s_psc", "s_obec", "s_obchreg1", "s_obchreg2", "s_tel", "s_fax", "s_email",
                     "z_den", "z_mesiac", "z_rok", "print"]
            assert len(order) == len(names), len(order)
            named = list(zip(names, order))
            z = dict(named)
            for a, b in (("s_den", "z_den"), ("s_mesiac", "z_mesiac"), ("s_rok", "z_rok")):     # schválená dňa nemá v tomto PDF pole:
                named.append((a, {**z[b], "x": round(z[b]["x"] + 140.4, 2), "text": ""}))        # predtlač "20" je o 140,4 bodu vpravo
        else:
            top = sorted((p for p in place if p["y"] > 780), key=lambda p: p["x"])
            assert len(top) == 2
            named += [("dic", top[0]), ("ico", top[1])]
            lines: dict[float, list] = {}
            for p in place:
                if p["y"] <= 780:
                    key = next((k for k in lines if abs(k - p["y"]) < 2), p["y"])
                    lines.setdefault(key, []).append(p)
            pending = None
            for y in sorted(lines, reverse=True):
                row = sorted(lines[y], key=lambda p: p["x"])
                assert len(row) == 2, (pi, y, row)
                if row[0]["x"] < 200:                 # strana aktív: dva riadky polí na jeden riadok tlačiva
                    if row[1]["x"] < 400:             # horný: brutto + netto bežného obdobia
                        counters["A"] += 1
                        pending = counters["A"]
                        named += [(f"A{pending:03d}_1", row[0]), (f"A{pending:03d}_3", row[1])]
                    else:                             # dolný: korekcia + netto predchádzajúceho obdobia
                        named += [(f"A{pending:03d}_2", row[0]), (f"A{pending:03d}_4", row[1])]
                else:
                    k = "P" if pi <= 8 else "V"
                    counters[k] += 1
                    fmt = f"P{counters[k]:03d}" if k == "P" else f"V{counters[k]:02d}"
                    named += [(fmt + "_1", row[0]), (fmt + "_2", row[1])]
        for name, p in named:
            if name != "print":
                fields.append([name, pi, p["x"], p["y"], p["w"], p["h"]])
                texts[name] = p["text"]
        for p in place:
            p["obj"].write(b"")
    assert counters == {"A": 78, "P": 145, "V": 61}, counters
    if check_xml:       # kontrola mapy: hodnoty z PDF musia sedieť s XML toho istého podania
        t = ET.parse(check_xml).getroot().find("telo")
        bad = []
        for n in range(1, 146):
            cols = [("A", i, f"s{i}") for i in range(1, 5)] if n <= 78 else [("P", 1, "s5"), ("P", 2, "s6")]
            for k, i, s in cols:
                if (t.findtext(f"ucPod1Suvaha/r{n:03d}/{s}") or "") != texts[f"{k}{n:03d}_{i}"]:
                    bad.append((k, n, i))
        for n in range(1, 62):
            for i in (1, 2):
                if (t.findtext(f"ucPod2VykazZS/r{n:02d}/s{i}") or "") != texts[f"V{n:02d}_{i}"]:
                    bad.append(("V", n, i))
        print("kontrola proti XML:", "v poriadku, " + str(sum(1 for v in texts.values() if v)) + " vyplnených polí sedí" if not bad else bad)
    left = _save("UZPODv14", pdf, fields)
    leak = [v for v in set(texts.values()) if len(v) >= 5 and v in left]
    print("zvyšky údajov pôvodnej firmy v šablóne:", leak or "žiadne")


def _white(page) -> list[tuple]:
    """Biele okienka strany zoskupené do polí, po riadkoch zhora: [(x0, y0, x1, y1), ...] v bodoch PDF, y zdola."""
    top, found = float(page.height), set()
    for r in page.rects + page.curves:
        c = r.get("non_stroking_color")
        c = tuple(c) if isinstance(c, (list, tuple)) else (c,)
        if r.get("fill") and c in ((1,), (1, 1, 1), (0, 0, 0, 0)) and r["width"] > 4 and r["height"] > 4:
            found.add(tuple(round(v, 1) for v in (r["x0"], top - r["bottom"], r["x1"], top - r["top"])))
    lines: list[list] = []
    for b in sorted(found, key=lambda b: (-b[1], b[0])):
        if lines and abs(lines[-1][0][1] - b[1]) < 5:
            lines[-1].append(b)
        else:
            lines.append([b])
    out = []
    for line in lines:
        fields: list[list] = []
        for b in sorted(line):
            if fields and b[0] - fields[-1][2] < 2.5 and abs(fields[-1][3] - b[3]) < 3:
                fields[-1][2] = b[2]
            else:
                fields.append(list(b))
        out.append([tuple(f) for f in fields])
    return out


def _dppo26_names() -> dict[int, list[list[str]]]:
    """Mená polí po stranách a riadkoch okienok (číslo strany od 0). Suma = znamienko (z), eurá, centy (d); None = pole program nevypĺňa."""
    amt = lambda n, z=False: ([n + "z"] if z else []) + [n, n + "d"]
    rows = lambda names, signed=(): [amt(n, n in signed) for n in names]
    day = lambda n: [n + "o" + c for c in "dmr"], lambda n: [n + "d" + c for c in "dmr"]
    pair = lambda a, b: [day[0](a) + day[0](b), day[1](a) + day[1](b)] + [amt(f"{a}-{r}") + amt(f"{b}-{r}") for r in (1, 2, 3, 4)]
    head = [["dic"]]
    p: dict[int, list] = {}
    p[0] = [[None], ["dp1"], ["dic", "03a"], ["dp2", "zood1", "zood2", "zood3"], ["dp3"], ["zodo1", "zodo2", "zodo3"], ["02"], ["04a", "04b", "04c", "04d"], ["05a"], ["05b"], ["05c"],
            ["06", "07"], ["08", "09", "10"], ["11", "12"], ["12-1", "12-5"], ["12-6"], ["12-2"], ["12-7"], ["12-3", "12-8"], ["12-4", "12-9"], ["13", "14"], ["15", "16", "17"], [None, None]]
    p[1] = head + rows("100 110 130 140 150 170 180 200 210 220 230 240 250 260 270 280 290 300 301 302 303 304".split(), ("100", "301"))
    p[2] = head + rows("305 306 307 308 309 310 315 320 330 400 410 500 501 502 503 510".split(), ("309", "315", "320", "330", "400")) + [["550"], amt("560"), amt("600"),
            ["610a", "610", "610d"], amt("700"), amt("710"), amt("800")]
    p[3] = head + rows("810 820 830 900 910 920 1000 1010 1020 1030 1040 1050 1060 1061 1062 1070 1071 1072 1080 1090 1100 1101 1110".split())
    p[4] = head + [["dzvdp1", "dzvdp2", "dzvdp3"]] + rows("1120 1130 1140 1150 1160 1170 1180 1190 1191 1192".split(), ("1130", "1150", "1170", "1190", "1192")) + rows([f"a{n}" for n in range(1, 14)])
    p[5] = head + rows([f"a{n}" for n in range(14, 18)] + [f"b{n}" for n in range(1, 7)]) + rows([f"c{t}-{n}" for t in (1, 2) for n in range(1, 7)], [f"c{t}-{n}" for t in (1, 2) for n in (1, 2, 3)])
    p[6] = head + rows([f"d1-{r}" for r in (1, 2, 3, 4)]) + pair("d2", "d3") + pair("d4", "d5") + pair("d6", "d7") + [day[0]("d8"), day[1]("d8"), amt("d8-1")]
    p[7] = head + [amt("d8-2") + amt("d9-2"), amt("d8-3"), amt("d8-4")] + rows([f"e{n}" for n in range(1, 11)]) + rows([f"f{n}" for n in (1, 2, 3)], ("f1", "f2", "f3")) \
        + rows([f"g{t}-{n}" for t in (1, 2) for n in (1, 2, 3)], [f"g{t}-{n}" for t in (1, 2) for n in (1, 2, 3)])
    p[8] = head + rows([f"g3-{n}" for n in (1, 2, 3, 4)], ("g3-1", "g3-4")) + rows(["h1"], ("h1",)) + [amt(f"h{n}-1") + amt(f"h{n}-2") for n in range(2, 11)] + rows(["h11"], ("h11",)) \
        + [x for n in range(1, 5) for x in ([f"i{n}-1", f"i{n}-a", f"i{n}-p"] + amt(f"i{n}-2", True) + [f"i{n}-4"], [f"i{n}-3"])]
    p[9] = head + [x for n in range(1, 6) for x in ([f"u{n}-1"] + amt(f"u{n}-2", True) + amt(f"u{n}-3", True) + [f"u{n}-5"], [f"u{n}-6"])] + [["i-nizsie"], amt("j1"), amt("j2"),
            ["jod", "jom", "jor", "jdd", "jdm", "jdr", "jtin"]] + [x for n in range(1, 5) for x in (day[0](f"k{n}") + [y for c in (2, 3, 4, 5) for y in amt(f"k{n}{c}")], day[1](f"k{n}"))] \
        + [amt("k54") + amt("k55")]
    p[10] = head + [amt("l1")] + [[f"l{n}-t"] + amt(f"l{n}", True) + [f"l{n}-r"] for n in [*range(2, 22), *range(23, 29)]] + [amt("l99", True)]      # riadok 22 vzor nemá
    p[14] = head + [None, None, None, ["vpp1", "suhlasim"]]
    p[15] = head + [None, None, None, None, None, ["pp"], None, ["vyhl1", "vyhl2", "vyhl3"]]
    return p


def dppo26(src: str, out: str = "DPPOv26") -> None:
    fields = []
    with pdfplumber.open(src) as doc:
        n_pages = len(doc.pages)
        for pi, wanted in _dppo26_names().items():
            got = _white(doc.pages[pi])
            assert len(got) >= len(wanted) and (len(got) == len(wanted) or None in wanted), (pi + 1, len(got), len(wanted))
            for line, names in zip(got, wanted):
                if names is None:
                    continue
                assert len(line) == len(names), (pi + 1, names, line)
                for name, (x0, y0, x1, y1) in zip(names, line):
                    if name is None:
                        continue
                    if 50 < x1 - x0 < 60 and (name[-2:] in ("or", "dr") or name in ("zood3", "zodo3", "vyhl3", "dzvdp3")):
                        x0 = (x0 + x1) / 2                          # rok má predtlač „20“, vypĺňa sa len druhá polovica
                    small = x1 - x0 < 13 and y1 - y0 < 12           # zaškrtávacie okienko alebo znamienko
                    dx, dy, h = (3.5, 3.9, 16.97) if small else (2.5, 0.6, 32.62 if y1 - y0 > 28 else 21.01)
                    fields.append([name, pi, round(x0 - dx, 2), round(y0 - dy, 2), round(x1 - x0 + 2 * dx, 2), h])
        fields += [["dic", pi, *f[2:]] for pi in range(1, n_pages) if pi not in _dppo26_names() for f in fields if f[0] == "dic" and f[1] == 1]
    pdf = pikepdf.Pdf.open(src)
    for k in list(pdf.docinfo.keys()):
        del pdf.docinfo[k]
    _save(out, pdf, fields)


if __name__ == "__main__":
    {"muj": muj, "pod": pod, "dppo26": dppo26}[sys.argv[1]](*sys.argv[2:])
