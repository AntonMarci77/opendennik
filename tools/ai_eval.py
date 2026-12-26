"""Vyhodnotenie návrhov na dokladoch, ktoré už sú zaúčtované: čo by program navrhol, keby doklad prišiel dnes, proti tomu, ako bol naozaj zaúčtovaný.

    python tools/ai_eval.py --company 1                       # len pravidlá a história, nič neopúšťa počítač
    python tools/ai_eval.py --company "DEMO" --model          # aj model podľa nastavenia kancelárie (stojí peniaze, doklady idú poskytovateľovi)
    python tools/ai_eval.py --company 1 --read --model        # aj čítanie priložených PDF a fotiek a porovnanie hlavičky
    voľby: --data PRIEČINOK (inak DENNIK_DATA), --from / --to RRRR-MM-DD, --limit N, --csv súbor.csv, --kinds FP,FV

Pracuje na KÓPII databázy v dočasnom priečinku: pôvodné údaje len číta (databázu skopíruje, prílohy otvára na čítanie).
Doklady prechádza v poradí dátumov; história partnera pri každom obsahuje len doklady pred ním, tak ako v deň, keď prišiel.
Zhoda účtu = rovnaké syntetické účty nákladov alebo výnosov, zhoda DPH = rovnaké kódy DPH na riadkoch základu.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data"), ap.add_argument("--company", required=True), ap.add_argument("--from", dest="d_from"), ap.add_argument("--to", dest="d_to")
    ap.add_argument("--limit", type=int, default=0), ap.add_argument("--csv"), ap.add_argument("--kinds", default="FP")
    ap.add_argument("--model", action="store_true"), ap.add_argument("--read", action="store_true")
    a = ap.parse_args()
    src = Path(a.data or os.environ.get("DENNIK_DATA") or ROOT / "data")
    if not (src / "dennik.sqlite").exists():
        print(f"V priečinku {src} nie je databáza dennik.sqlite - zadaj --data")
        return 2
    tmp = Path(tempfile.mkdtemp(prefix="dennik-eval-"))
    for f in src.glob("dennik.sqlite*"):                  # databáza aj s WAL súbormi; pôvodný priečinok sa nemení
        shutil.copy2(f, tmp / f.name)
    if (src / "ai.json").exists():
        shutil.copy2(src / "ai.json", tmp / "ai.json")
    os.environ["DENNIK_DATA"], os.environ["DENNIK_BACKUP"] = str(tmp), "off"
    sys.path.insert(0, str(ROOT))
    from app import ai, db, engine, ledger, reader

    db.init()
    cs = db.q("SELECT * FROM companies")
    c = next((x for x in cs if str(x["id"]) == a.company or a.company.lower() in (x["name"] or "").lower()), None)
    if not c:
        print("Firma sa nenašla. Firmy v databáze: " + ", ".join(f"{x['id']} {x['name']}" for x in cs))
        return 2
    cid = c["id"]
    eng = engine.public()
    if a.model and not eng["ready"]:
        print("Model nie je pripravený: " + (eng["why"] or "stroj je vypnutý") + ". Spusti bez --model alebo ho nastav v Nastavenia - Integrácie.")
        return 2
    if a.model:
        print(f"POZOR: doklady firmy {c['name']} sa posielajú modelu {eng['model'] or eng['engine']}" + (" mimo tohto počítača." if eng["leaves"] else " (lokálny stroj)."))
    db.run("UPDATE companies SET locked_until=NULL, vat_locked_until=NULL, ai_read=? WHERE id=?", (1 if a.model else 0, cid))
    kinds = [k for k in a.kinds.split(",") if k in ("FP", "FV")]
    where, args = [f"company_id=? AND status='posted' AND kind IN ({','.join('?' * len(kinds))})"], [cid, *kinds]
    if a.d_from:
        where.append("date_issue>=?"), args.append(a.d_from)
    if a.d_to:
        where.append("date_issue<=?"), args.append(a.d_to)
    docs = db.q(f"SELECT * FROM documents WHERE {' AND '.join(where)} ORDER BY date_issue, id", args)
    if a.limit:
        docs = docs[-a.limit:]
    if not docs:
        print("V zadanom rozsahu nie sú zaúčtované doklady.")
        return 0
    ids = [d["id"] for d in docs]
    db.run(f"UPDATE entries SET status='draft' WHERE doc_id IN ({','.join('?' * len(ids))})", ids)      # ako keby ešte neboli zaúčtované
    db.commit()
    company = db.one("SELECT * FROM companies WHERE id=?", (cid,))
    rows, log = [], []
    for d in docs:
        counter = "321" if d["kind"] == "FP" else "311"
        truth = [e for e in db.q("SELECT * FROM entries WHERE doc_id=?", (d["id"],))
                 if (e["vat_part"] in (None, "Z")) and not any((e[s] or "").startswith(p) for s in ("md", "d") for p in ("343",))]
        t_acc = sorted({(e["d"] if (e["md"] or "").startswith(counter) else e["md"])[:3] for e in truth})
        t_vat = sorted({e["vat_code"] or "" for e in truth})
        pr = ai.propose(cid, d, use_model=a.model, log=log)
        p_acc = sorted({str(l["account"])[:3] for l in pr["lines"]})
        p_vat = sorted({l.get("vat_code") or "" for l in pr["lines"]})
        row = {"doklad": d["number"], "datum": d["date_issue"], "partner": (db.one("SELECT name FROM partners WHERE id=?", (d["partner_id"],)) or {}).get("name") or "",
               "suma": d["total"], "zauctovane": " ".join(t_acc), "navrh": " ".join(p_acc), "ucet": t_acc == p_acc, "dph_zauctovane": " ".join(t_vat),
               "dph_navrh": " ".join(p_vat), "dph": t_vat == p_vat, "istota": pr["confidence"], "kto": pr.get("engine"), "citanie": ""}
        if a.read and d.get("file_path") and os.path.exists(d["file_path"]):
            with open(d["file_path"], "rb") as f:
                data = f.read()
            if reader.sniff(data, d.get("file_name") or "") in ("pdf", "image", "heic"):
                res = reader.read(data, d.get("file_name") or "doklad", company, None, "eval", a.model)
                log += res["log"]
                r0 = res["documents"][0] if res["documents"] else None
                if not r0:
                    row["citanie"] = "neprečítané" + (f" ({res['error']})" if res.get("error") else "")
                else:
                    bad = [k for k, ok in (("rozhodnutie " + r0["triage"]["decision"], r0["triage"]["decision"] == ("issue" if d["kind"] == "FV" else "book")),       # vystavená faktúra mimo programu: issue
                                           ("číslo", (r0.get("number") or "") == (d.get("ext_number") or "")),
                                           ("suma", abs((r0.get("total") or 0) - abs(d.get("total") or 0)) < 0.011),
                                           ("dátum", r0.get("date_issue") == d["date_issue"])) if not ok]
                    row["citanie"] = "zhoda" if not bad else "rozdiel: " + ", ".join(bad)
        rows.append(row)
        db.run("UPDATE entries SET status='posted' WHERE doc_id=?", (d["id"],))       # ďalší doklad už tento vidí v histórii partnera
    n = len(rows)
    pct = lambda k, sub=None: (lambda xs: f"{100 * sum(1 for r in xs if r[k]) / len(xs):.0f} % ({sum(1 for r in xs if r[k])} z {len(xs)})" if xs else "-")(sub if sub is not None else rows)
    print(f"\nFirma {company['name']}, doklady {', '.join(kinds)}: {n}, {rows[0]['datum']} až {rows[-1]['datum']}")
    print(f"  zhoda účtu:          {pct('ucet')}")
    print(f"  zhoda kódu DPH:      {pct('dph')}")
    both = [dict(r, oba=r["ucet"] and r["dph"]) for r in rows]
    print(f"  zhoda účtu aj DPH:   {pct('oba', both)}")
    for lab, lo, hi in (("istota 0,8 a viac", 0.8, 2), ("istota 0,5 až 0,8", 0.5, 0.8), ("istota pod 0,5", -1, 0.5)):
        sub = [r for r in both if lo <= r["istota"] < hi]
        print(f"  {lab + ':':21}{pct('oba', sub)}")
    if a.read:
        rd = [r for r in rows if r["citanie"]]
        print(f"  čítanie súborov:     {sum(1 for r in rd if r['citanie'] == 'zhoda')} zhôd z {len(rd)} dokladov so súborom")
    by = {}
    for r in rows:
        by[r["kto"]] = by.get(r["kto"], 0) + 1
    print("  návrh pripravil:     " + ", ".join(f"{k}: {v}" for k, v in by.items()))
    if log:
        tin, tout = sum(x["tokens_in"] for x in log), sum(x["tokens_out"] for x in log)
        cost = f", odhad nákladov {(tin * eng['price_in'] + tout * eng['price_out']) / 1e6:.4f}" if eng["price_in"] is not None and eng["price_out"] is not None else ""
        print(f"  volania modelu:      {len(log)} ({sum(1 for x in log if not x['ok'])} chýb), tokeny {tin} + {tout}{cost}")
    miss = [r for r in rows if not (r["ucet"] and r["dph"])]
    if miss:
        print("\nRozdiely (zaúčtované -> návrh):")
        for r in miss[:40]:
            print(f"  {r['doklad']:14}{r['datum']}  {r['partner'][:28]:28}  účet {r['zauctovane'] or '-'} -> {r['navrh'] or '-'}   DPH {r['dph_zauctovane'] or '-'} -> {r['dph_navrh'] or '-'}   istota {r['istota']}")
        if len(miss) > 40:
            print(f"  ... a ďalších {len(miss) - 40} (všetky sú v CSV)")
    if a.csv:
        with open(a.csv, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]), delimiter=";")
            w.writeheader()
            w.writerows(rows)
        print(f"\nPodrobnosti: {a.csv}")
    shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
