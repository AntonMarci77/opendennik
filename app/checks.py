"""Kontrola obdobia pred jeho uzavretím (mesiac alebo štvrťrok): veci, ktoré program sám neopraví, ale účtovník ich má
vidieť skôr, než podá priznanie a obdobie zamkne. Každá kontrola vracia úroveň (err = chyba v údajoch, warn = treba
pozrieť, ok), vetu a položky, na ktoré sa dá kliknúť (doklad)."""
from __future__ import annotations

from collections import Counter

from . import bank, db, ledger, unclear, vat
from .ledger import r2

MONEY = ("211", "221", "261")


def _n(x: float) -> str:
    return f"{x:,.2f}".replace(",", " ").replace(".", ",")


def _sk(d: str) -> str:
    return ".".join(reversed(d.split("-")))


def period_end(company: dict, period: str) -> dict:
    cid = company["id"]
    d1, d2 = vat.period_bounds(period)
    out = []

    def add(code, level, text, items=None):
        items = items or []
        out.append({"code": code, "level": level, "text": text, "items": items[:15], "count": len(items)})

    rows = db.q("""SELECT e.*, d.number, d.kind AS doc_kind FROM entries e LEFT JOIN documents d ON d.id=e.doc_id
                   WHERE e.company_id=? AND e.status='posted' AND e.date BETWEEN ? AND ? AND coalesce(d.kind,'') NOT IN ('PS','UZ')
                   ORDER BY e.date, e.id""", (cid, d1, d2))
    item = lambda r, note="": {"doc_id": r.get("doc_id"), "label": f"{r.get('number') or 'bez dokladu'} {_sk(r['date'])} {r['md']}/{r['d']} {_n(r['amount'])}"
                                                                   + (f" {r['text']}" if r.get("text") else "") + note}

    # 1. doklady obdobia, ktoré nie sú zaúčtované
    pend = vat.pending(cid, period)
    add("pending", "warn" if pend else "ok", f"Nezaúčtované doklady s dátumom v období: {len(pend)}" if pend else "Všetky doklady obdobia sú zaúčtované",
        [{"doc_id": p["id"], "label": f"{p['number']} ({'schránka' if p['status'] == 'inbox' else 'návrh'})"} for p in pend])

    # 2. tá istá faktúra dvakrát: rovnaký partner a číslo faktúry
    seen_inv: dict[tuple, list] = {}
    first: dict[int, int] = {}          # partner, ktorý je v adresári dvakrát, je pre túto kontrolu jeden (počíta sa len pri číslach, ktoré sa opakujú)
    fps = [(ledger.norm_number(x["ext_number"]), x) for x in db.q("SELECT id, number, partner_id, ext_number, coalesce(date_tax, date_issue) AS day FROM documents WHERE company_id=? AND kind='FP' AND coalesce(ext_number,'')<>'' ORDER BY id", (cid,))]
    many = {n for n, k in Counter(n for n, _ in fps).items() if k > 1}
    for n, x in fps:
        if n in many and x["partner_id"] and x["partner_id"] not in first:
            first[x["partner_id"]] = min(ledger.partner_twins(cid, x["partner_id"]))
        seen_inv.setdefault((first.get(x["partner_id"], x["partner_id"]), n), []).append(x)
    dup = [{"id": g[0]["id"], "ext_number": g[0]["ext_number"], "nums": ", ".join(x["number"] for x in g)} for g in seen_inv.values()
           if len(g) > 1 and any(d1 <= x["day"] <= d2 for x in g)]      # tá istá faktúra aj inak napísaná a aj v inom roku
    add("dup_invoice", "err" if dup else "ok", f"Prijaté faktúry s rovnakým číslom od toho istého partnera: {len(dup)}" if dup else "Žiadna prijatá faktúra nie je v období dvakrát",
        [{"doc_id": x["id"], "label": f"č. {x['ext_number']}: doklady {x['nums']}"} for x in dup])

    # 3. ten istý pohyb na peňažnom účte v dvoch dokladoch (výpis načítaný dvakrát, pokladničný doklad zapísaný aj z výpisu)
    seen, dups = {}, []
    for r in rows:
        if r["md"][:3] in MONEY or r["d"][:3] in MONEY:
            key = (r["date"], r["md"], r["d"], r["amount"], r["ref"] or "", r["partner_id"] or 0)
            if key in seen and seen[key]["doc_id"] != r["doc_id"]:
                dups.append(item(r, f" - rovnaký riadok je aj v doklade {seen[key].get('number') or '?'}"))
            seen.setdefault(key, r)
    add("dup_money", "warn" if dups else "ok", f"Rovnaké pohyby na banke alebo v pokladnici vo dvoch dokladoch: {len(dups)}" if dups else "Žiadny pohyb peňazí nie je v dvoch dokladoch", dups)

    # 4. výpisy, ktorých stavy nesedia s účtom
    bad = []
    for d in db.q("SELECT * FROM documents WHERE company_id=? AND kind='BV' AND date_issue BETWEEN ? AND ?", (cid, d1, d2)):
        rec = bank.reconcile(cid, d)
        if rec and not rec["ok"]:
            bad.append({"doc_id": d["id"], "label": f"{d['number']} účet {rec['account']}: rozdiel konečného stavu {_n(rec.get('diff_closing') or 0)}"})
    add("bank_balance", "err" if bad else "ok", f"Bankové výpisy, ktorých stavy nesedia s účtom: {len(bad)}" if bad else "Stavy bankových výpisov sedia s účtami", bad)

    # 5. pokladnica pod nulou
    neg = []
    for desk in bank.cash_desks(cid):
        for day in bank.cash_book(cid, desk["account"], d1, d2)["negative"]:
            neg.append({"doc_id": None, "label": f"účet {desk['account']} dňa {_sk(day)}"})
    add("cash_negative", "err" if neg else "ok", f"Pokladnica so záporným zostatkom, dní: {len(neg)}" if neg else "Pokladnica nebola v období pod nulou", neg)

    # 6. prechodné účty, ktoré majú byť na konci obdobia nulové
    bal = ledger.balances(cid, d2, synthetic=True)
    wait = [r for r in unclear.rows(cid, "e.status='posted' AND e.date<=?", (d2,))]
    label = lambda r: {"doc_id": r["doc_id"], "label": f"{r['ref']} {_sk(r['date'])} {'-' if r['out'] else '+'}{_n(r['left'])} {r['text'] or ''}".strip()[:160]}
    add("unclear", "warn" if wait else "ok", f"Nevyjasnené riadky z výpisov na 378.999 a 379.999 k {_sk(d2)}: {len(wait)} v sume {_n(sum(r['left'] for r in wait))} - vyjasni ich interným dokladom (Saldokonto, Na overenie)"
        if wait else "Žiadny zaúčtovaný riadok výpisu nečaká na vyjasnenie", [label(r) for r in wait])
    for acct, name in (("395", "vnútorné zúčtovanie - nemá riadok v súvahe"), ("261", "peniaze na ceste")):
        ks = (bal.get(acct) or {}).get("ks", 0)
        add("zero_" + acct, "warn" if abs(ks) >= 0.005 else "ok",
            f"Účet {acct} ({name}) má k {_sk(d2)} zostatok {_n(ks)}" if abs(ks) >= 0.005 else f"Účet {acct} je k {_sk(d2)} nulový")

    # 7. nezvyčajné súvzťažnosti
    odd = [item(r, " - náklad proti výnosu") for r in rows if {r["md"][:1], r["d"][:1]} == {"5", "6"}]
    odd += [item(r, " - rovnaký účet na oboch stranách") for r in rows if r["md"] == r["d"] and not (r["md"][:3] == "343" and r["vat_code"])]   # samozdanenie je 343/343
    odd += [item(r, " - účet 343 bez kódu DPH") for r in rows if "343" in (r["md"][:3], r["d"][:3]) and not r["vat_code"]
            and not ({r["md"][:3], r["d"][:3]} & {"221", "211", "261", "395", "346", "347", "378", "379"})]
    add("odd_pairs", "warn" if odd else "ok", f"Nezvyčajné súvzťažnosti: {len(odd)}" if odd else "Žiadne nezvyčajné súvzťažnosti", odd)

    # 7a. doklad a jeho riadky musia mať jeden stav: zaúčtovaný doklad s návrhom riadka alebo bez riadkov, návrh so zaúčtovaným riadkom
    mixed = db.q("""SELECT d.id, d.number, d.status, SUM(e.status='draft') AS drafts, SUM(e.status='posted') AS posted, COUNT(e.id) AS n
                    FROM documents d LEFT JOIN entries e ON e.doc_id=d.id
                    WHERE d.company_id=? AND coalesce(d.date_tax, d.date_issue) BETWEEN ? AND ? AND d.status IN ('posted','proposed') AND d.kind NOT IN ('ZP','ZV')
                    GROUP BY d.id HAVING (d.status='posted' AND (n=0 OR drafts>0)) OR (d.status='proposed' AND posted>0)""", (cid, d1, d2))
    add("doc_state", "err" if mixed else "ok", f"Doklady, ktorých stav nesedí s riadkami: {len(mixed)}" if mixed else "Stav dokladov sedí so stavom ich riadkov",
        [{"doc_id": m["id"], "label": f"{m['number']}: " + ("zaúčtovaný doklad bez riadkov" if m["status"] == "posted" and not m["n"] else "zaúčtovaný doklad s nezaúčtovaným riadkom"
                                                              if m["status"] == "posted" else "návrh dokladu so zaúčtovaným riadkom")} for m in mixed])

    # 7c. zápisy pred prvým rokom s počiatočnými stavmi: v denníku sú, vo výkazoch žiadneho roka nie
    first = ledger.books_from(cid, sure=True)
    early = db.q("""SELECT e.*, d.number, d.kind AS doc_kind FROM entries e LEFT JOIN documents d ON d.id=e.doc_id
                    WHERE e.company_id=? AND e.status='posted' AND e.date<? AND coalesce(d.kind,'')<>'PS' ORDER BY e.date, e.id""", (cid, first)) if first else []
    add("before_books", "err" if early else "ok", f"Zápisy s dátumom pred prvým rokom vedeným v programe ({first[:4]}): {len(early)} - nie sú vo výkazoch žiadneho roka, zmeň im dátum účtovania" if early
        else "Žiadny zápis nie je pred prvým rokom vedeným v programe", [item(r) for r in early])

    # 7b. faktúra, ktorej riadky nedávajú sumu z hlavičky (chýba daň, zmazaný alebo zdvojený riadok)
    inv, by = db.q("SELECT * FROM documents WHERE company_id=? AND kind IN ('FP','FV') AND status='posted' AND coalesce(date_tax, date_issue) BETWEEN ? AND ?", (cid, d1, d2)), {}
    for e in db.q("""SELECT e.doc_id, e.md, e.d, e.amount, e.fc_amount, e.fx_of FROM entries e JOIN documents d ON d.id=e.doc_id
                     WHERE d.company_id=? AND d.kind IN ('FP','FV') AND coalesce(d.date_tax, d.date_issue) BETWEEN ? AND ?""", (cid, d1, d2)):
        by.setdefault(e["doc_id"], []).append(e)
    gaps = [(d, g) for d in inv if (g := ledger.total_gap(d, by.get(d["id"], []))) is not None]
    add("doc_total", "warn" if gaps else "ok", f"Faktúry, ktorých riadky nedávajú sumu z hlavičky: {len(gaps)}" if gaps else "Riadky faktúr dávajú sumu z hlavičky",
        [{"doc_id": d["id"], "label": f"{d['number']}: hlavička {_n(d['total'])}, riadky {_n(g)}"} for d, g in gaps])

    # 8. saldokonto: riadky na saldokontných účtoch bez partnera alebo bez VS sa nespárujú s úhradou (mzdový doklad má zrážky na 379 súhrnne)
    gw = ledger.gateways(cid)
    lone = [item(r, " - chýba " + " a ".join(x for x, miss in (("partner", not r["partner_id"]), ("VS", not r["ref"])) if miss)) for r in rows
            if r["doc_kind"] != "MZ" and any(ledger.synth(r[s]) in ledger.SALDO_ACCOUNTS and not ledger.no_party(r[s], gw) for s in ("md", "d")) and (not r["partner_id"] or not r["ref"])]
    add("open_items", "warn" if lone else "ok", f"Riadky na saldokontných účtoch (311, 321, 314, 324, 378, 379 ...) bez partnera alebo VS: {len(lone)}" if lone else "Riadky na saldokontných účtoch majú partnera aj VS", lone)

    if company.get("vat_payer"):
        # 9. výnosy bez kódu DPH a základy dane proti tržbám
        no_code = [item(r) for r in rows if r["d"][:2] == "60" and not r["vat_code"]]
        add("revenue_no_vat", "warn" if no_code else "ok", f"Tržby (účty 60x) bez kódu DPH: {len(no_code)} - nie sú v priznaní ani v kontrolnom výkaze" if no_code else "Všetky tržby na účtoch 60x majú kód DPH", no_code)
        ent = vat.vat_entries(cid, period)
        bases = r2(sum(e["amount"] for e in ent if e["side"] in ("out", "oss") and e["vat_part"] == "Z" and (e["d"][:2] == "60" or e["md"][:2] == "60")))
        revenue = r2(sum(r["amount"] for r in rows if r["d"][:2] == "60") - sum(r["amount"] for r in rows if r["md"][:2] == "60"))
        diff = r2(revenue - bases)
        add("vat_vs_revenue", "warn" if abs(diff) >= 0.005 else "ok",
            f"Tržby na účtoch 60x sú {_n(revenue)}, základy dane z nich v evidencii DPH {_n(bases)} - rozdiel {_n(diff)} (iné obdobie DPH, chýbajúci kód, alebo dátum dodania mimo obdobia)"
            if abs(diff) >= 0.005 else f"Tržby na účtoch 60x ({_n(revenue)}) sedia so základmi dane v evidencii DPH")
        # 9a. základ s kódom DPH, ku ktorému v doklade chýba riadok dane, a daň, ktorá nezodpovedá základu a sadzbe
        by_doc: dict[tuple, dict] = {}
        for e in ent:
            if e["side"] not in ("in", "out", "rc") or not (e["code_rate"] or 0):
                continue
            g = by_doc.setdefault((e["doc_id"] or -e["id"], e["vat_code"]), {"z": 0.0, "d": 0.0, "rate": e["code_rate"], "doc_id": e["doc_id"], "num": e["doc_number"] or "bez dokladu", "code": e["vat_code"], "base_in_tax": False})
            if e["vat_part"] == "Z":
                g["z"] += e["amount"]
            else:
                g["d"] += e["amount"]
            g["base_in_tax"] = g["base_in_tax"] or bool(e.get("vat_base"))
        no_tax = [{"doc_id": g["doc_id"], "label": f"{g['num']}: základ {_n(r2(g['z']))} s kódom {g['code']} bez riadka dane na účte 343"}
                  for g in by_doc.values() if abs(g["z"]) >= 0.005 and abs(g["d"]) < 0.005]
        add("vat_no_tax", "err" if no_tax else "ok", f"Doklady so základom dane bez riadka dane: {len(no_tax)} - v priznaní a KV je základ bez dane (riadok zapísaný jednou sumou s DPH?)"
            if no_tax else "Každý základ dane so sadzbou má v doklade riadok dane", no_tax)
        off = [{"doc_id": g["doc_id"], "label": f"{g['num']}: kód {g['code']}, základ {_n(r2(g['z']))}, daň {_n(r2(g['d']))}, podľa sadzby {_n(r2(g['z'] * g['rate'] / 100))}"}
               for g in by_doc.values() if abs(g["z"]) >= 0.005 and abs(g["d"]) >= 0.005 and not g["base_in_tax"]
               and abs(g["d"] - g["z"] * g["rate"] / 100) > max(0.10, abs(g["z"]) * 0.002)]
        add("vat_rate", "warn" if off else "ok", f"Daň nezodpovedá základu a sadzbe kódu: {len(off)}" if off else "Daň v dokladoch zodpovedá základu a sadzbe", off)
        # 9b. prijatý preddavok (účet 324) bez dane z prijatej platby v tom istom období
        adv: dict[tuple, dict] = {}
        for r in rows:
            if r["d"][:3] == "324" and r["md"][:3] != "343":
                a = adv.setdefault((r["partner_id"], r["ref"]), {"sum": 0.0, "tax": 0.0, "r": r})
                a["sum"] += r["amount"]
            if r["md"][:3] == "324" and r["d"][:3] == "343":
                adv.setdefault((r["partner_id"], r["ref"]), {"sum": 0.0, "tax": 0.0, "r": r})["tax"] += r["amount"]
            if r["md"][:3] == "324" and r["d"][:3] != "343":      # preddavok zúčtovaný v tom istom období (vyúčtovacia faktúra)
                adv.setdefault((r["partner_id"], r["ref"]), {"sum": 0.0, "tax": 0.0, "r": r})["sum"] -= r["amount"]
        adv_open = [item(a["r"], f" - preddavok {_n(r2(a['sum']))} bez faktúry k prijatej platbe") for a in adv.values() if a["sum"] > 0.005 and a["tax"] < 0.005]
        add("advance_vat", "warn" if adv_open else "ok", f"Prijaté preddavky bez dane z prijatej platby: {len(adv_open)} - daňová povinnosť vzniká dňom prijatia platby (§ 19 ods. 4 zákona o DPH); vyhotov Faktúru k prijatej platbe"
            if adv_open else "K prijatým preddavkom obdobia je daň z prijatej platby alebo sú zúčtované", adv_open)
        # 10. účet 343 proti výsledku priznania
        ret = vat.dph_return(cid, period)
        ks343 = (bal.get("343") or {}).get("ks", 0)
        diff = r2(ks343 + ret["result"])            # vlastná daňová povinnosť je zostatok na strane D
        add("vat_account", "warn" if abs(diff) >= 0.005 else "ok",
            f"Účet 343 má k {_sk(d2)} zostatok {_n(ks343)}, z priznania vychádza {_n(-ret['result'])} - rozdiel {_n(diff)} (neuhradená alebo nevrátená daň starších období, riadky 343 mimo priznania, odpočet presunutý do iného obdobia)"
            if abs(diff) >= 0.005 else f"Účet 343 ({_n(ks343)}) sedí s výsledkom priznania")
    _params_age(add, int(d2[:4]))
    problems = [c for c in out if c["level"] != "ok"]
    return {"period": period, "date_from": d1, "date_to": d2, "checks": out, "errors": sum(c["level"] == "err" for c in out),
            "warnings": sum(c["level"] == "warn" for c in out), "ok": not problems}


def _params_age(add, year: int) -> None:
    from . import seed
    if year > seed.PARAMS_CHECKED_TO:
        add("params", "warn", f"Sadzby a limity v programe sú overené voči predpisom len do roku {seed.PARAMS_CHECKED_TO}. Rok {year} sa počíta poslednými "
            "známymi hodnotami (daň z príjmov, DPH, daň z motorových vozidiel, cestovné náhrady, sviatky) - pred podaním ich over alebo aktualizuj program")


def year_end(company: dict, year: int) -> dict:
    """Kontrola pred uzavretím roka. Chyba (err) uzavretie zastaví, upozornenie (warn) treba pozrieť a uzavretie potvrdiť.
    Vracia ten istý tvar ako period_end; navyše 'income_tax' = suma, ktorú ešte treba zaúčtovať na 591 / 341."""
    from . import bank, fx, statements
    cid, d1, d2 = company["id"], f"{year}-01-01", f"{year}-12-31"
    out = []

    def add(code, level, text, items=None):
        items = items or []
        out.append({"code": code, "level": level, "text": text, "items": items[:15], "count": len(items)})

    st = ledger.year_status(cid, year)
    # 1. doklady v návrhu a v schránke
    dr = db.q("""SELECT DISTINCT d.id, d.number FROM entries e JOIN documents d ON d.id=e.doc_id
                 WHERE e.company_id=? AND e.status='draft' AND e.date BETWEEN ? AND ? ORDER BY d.number""", (cid, d1, d2))
    add("drafts", "err" if dr else "ok", f"Doklady v návrhu s riadkami v roku {year}: {len(dr)} - schváľ ich alebo zmaž" if dr else "Žiadny doklad roka nie je v návrhu",
        [{"doc_id": r["id"], "label": r["number"]} for r in dr])
    ib = db.q("SELECT id, number, file_name FROM documents WHERE company_id=? AND status='inbox' AND date_issue BETWEEN ? AND ? ORDER BY number", (cid, d1, d2))
    add("inbox", "warn" if ib else "ok", f"Doklady v schránke s dátumom v roku {year}: {len(ib)}" if ib else "Schránka nemá doklady z tohto roka",
        [{"doc_id": r["id"], "label": f"{r['number']} {r['file_name'] or ''}".strip()} for r in ib])
    # 2. odpisy a kalendáre zmlúv
    dep = db.one("""SELECT COUNT(*) AS n, MAX(i.period) AS last FROM asset_items i JOIN assets a ON a.id=i.asset_id
                    WHERE a.company_id=? AND i.doc_id IS NULL AND i.date BETWEEN ? AND ?""", (cid, d1, d2))
    add("depreciation", "err" if dep["n"] else "ok", f"Nezaúčtované odpisy majetku: {dep['n']} (do {dep['last'][5:7]}/{dep['last'][:4]}) - zaúčtuj ich v Majetku" if dep["n"]
        else "Odpisy majetku za rok sú zaúčtované")
    sch = db.q("""SELECT s.name, i.due_date, i.total FROM schedule_items i JOIN schedules s ON s.id=i.schedule_id
                  WHERE s.company_id=? AND s.status='active' AND i.doc_id IS NULL AND i.paid_entry_id IS NULL AND i.due_date BETWEEN ? AND ? ORDER BY i.due_date""", (cid, d1, d2))
    add("schedules", "warn" if sch else "ok", f"Splátky a položky zo zmlúv za rok {year} bez dokladu a bez úhrady: {len(sch)}" if sch else "Kalendáre zmlúv nemajú za rok nevybavené položky",
        [{"label": f"{r['name']} {_sk(r['due_date'])} {_n(r['total'])}"} for r in sch])
    # 3. účty, ktoré majú byť ku koncu roka vyrovnané, a pokladnica v mínuse
    bal = ledger.balances(cid, d2)
    wait = unclear.rows(cid, "e.status='posted' AND e.date<=?", (d2,))
    for acct, what in ((ledger.UNCLEAR_OUT, "nevyjasnené výdavky z výpisov"), (ledger.UNCLEAR_IN, "nevyjasnené príjmy z výpisov")):
        ks, mine = r2((bal.get(acct) or {}).get("ks", 0)), [r for r in wait if r["out"] == (acct == ledger.UNCLEAR_OUT)]
        add("acct_" + acct, "err" if abs(ks) >= 0.005 or mine else "ok", f"Účet {acct} ({what}) má k {_sk(d2)} zostatok {_n(ks)}, otvorených riadkov: {len(mine)} - pred uzavretím roka ich vyjasni (Saldokonto, Na overenie)"
            if abs(ks) >= 0.005 or mine else f"Účet {acct} ({what}) je vyrovnaný", [{"doc_id": r["doc_id"], "label": f"{r['ref']} {_sk(r['date'])} {_n(r['left'])} {r['text'] or ''}".strip()[:160]} for r in mine])
    for acct, what in (("395", "vnútorné zúčtovanie, nemá riadok v súvahe"), ("261", "peniaze na ceste")):
        ks = r2(sum(v["ks"] for a, v in bal.items() if a.startswith(acct)))
        add("acct_" + acct, "warn" if abs(ks) >= 0.005 else "ok", f"Účet {acct} ({what}) má k {_sk(d2)} zostatok {_n(ks)} - má byť nulový" if abs(ks) >= 0.005 else f"Účet {acct} je vyrovnaný")
    neg = []
    for acct in sorted(a for a in bal if a.startswith("211")):
        run = (bal[acct].get("ps") or 0.0)
        low, when = (run, d1) if run < -0.005 else (0.0, None)
        for r in db.q("SELECT date, sum(CASE WHEN md=? THEN amount ELSE 0 END) - sum(CASE WHEN d=? THEN amount ELSE 0 END) AS x FROM entries "
                      "WHERE company_id=? AND status='posted' AND date BETWEEN ? AND ? AND (md=? OR d=?) GROUP BY date ORDER BY date", (acct, acct, cid, d1, d2, acct, acct)):
            run = r2(run + (r["x"] or 0))
            if run < low - 0.005:
                low, when = run, r["date"]
        if when:
            neg.append({"label": f"{acct}: najnižší stav {_n(low)} dňa {_sk(when)}"})
    add("cash", "warn" if neg else "ok", "Pokladnica bola počas roka v mínuse" if neg else "Pokladnica nebola v mínuse", neg)
    # 4. cudzia mena, bankové výpisy
    fxo = fx.open_positions(cid, d2)
    fx_done = db.one("SELECT number FROM documents WHERE company_id=? AND source='fx' AND date_tax=?", (cid, d2))
    add("fx", "warn" if fxo and not fx_done else "ok", f"Otvorené položky v cudzej mene nie sú precenené k {_sk(d2)}: {len(fxo)}" if fxo and not fx_done
        else "Cudzia mena je precenená alebo nie je čo preceňovať")
    last = db.one("SELECT max(date_issue) AS d FROM documents WHERE company_id=? AND kind='BV' AND date_issue<=?", (cid, d2))["d"]
    if last or any(a.startswith("221") for a in bal):
        add("bank", "warn" if not last or last < f"{year}-12-20" else "ok",
            f"Posledný bankový výpis roka je z {_sk(last)} - december nemusí byť úplný" if last and last < f"{year}-12-20" else
            "V roku nie je žiadny bankový výpis" if not last else f"Bankové výpisy siahajú do {_sk(last)}")
    # 5. výkazy a daň z príjmov
    uz = statements.statements_for(cid, d2, (company.get("uz_form") or "MUJ").upper())
    if uz.get("wrong_side"):
        add("wrong_side", "warn", "Účty so zostatkom na opačnej strane (do súvahy nevstúpili): " + ", ".join(str(x.get("account") if isinstance(x, dict) else x) for x in uz.get("wrong_side")[:8]))
    if uz["unknown_accounts"]:
        add("unknown", "warn", "Účty bez riadku vo výkazoch: " + ", ".join(str(x) for x in uz["unknown_accounts"][:8]))
    gap = r2(uz.get("result_gap") or 0)
    diff = r2(uz["diff"]) or (gap if abs(gap) > 3 else 0)          # Úč POD: výsledok v súvahe je dopočet, rozdiel oproti VZaS je nesúlad
    add("balance", "err" if abs(diff) >= 1 and not uz.get("wrong_side") and not uz["unknown_accounts"] else "warn" if abs(diff) >= 1 else "ok",
        f"Súvaha nesedí: aktíva mínus pasíva je {_n(diff)}" if abs(diff) >= 1 else "Súvaha sedí (aktíva = pasíva)")
    tax_due = None
    if not st["closed"] and not db.param("dppo.sadzby", d2):
        add("income_tax", "warn", f"Sadzby dane z príjmov pre rok {year} nie sú v parametroch programu - daň vypočítaj a zaúčtuj ručne (591 / 341)")
    elif not st["closed"]:
        t = statements.dppo(cid, year, statements.dppo_inputs(cid, year))
        need = r2(t["zauctovanie"]["amount"])
        have = r2(sum(v["md"] - v["d"] for a, v in ledger.balances(cid, d2, d1).items() if a.startswith("591")))
        tax_due = r2(need - have)
        add("income_tax", "warn" if abs(tax_due) >= 0.005 else "ok",
            f"Daň z príjmov podľa kalkulácie je {_n(need)}, na účte 591 je zaúčtované {_n(have)} - " + (f"doúčtovať 591 / 341 {_n(tax_due)}" if tax_due > 0 else f"zaúčtované je o {_n(-tax_due)} viac")
            if abs(tax_due) >= 0.005 else f"Daň z príjmov je zaúčtovaná ({_n(have)})")
    first_ps = db.one("SELECT min(coalesce(date_tax, date_issue)) AS d FROM documents WHERE company_id=? AND kind='PS' AND coalesce(source, '') <> 'uzavierka'", (cid,))["d"]
    if first_ps:            # zápisy pred ručne zadanými počiatočnými stavmi nie sú v žiadnom výkaze: PS ich buď už obsahujú, alebo v knihách chýbajú
        n = db.one("SELECT count(*) AS n FROM entries WHERE company_id=? AND status='posted' AND date<?", (cid, first_ps))["n"]
        if n:
            add("before_start", "warn", f"Zápisy s dátumom pred počiatočnými stavmi ({_sk(first_ps)}): {n} - do výkazov tohto roka nevstupujú. Ak ide o doklady účtované až v programe, daj im dátum účtovného prípadu od {_sk(first_ps)}")
    prev = ledger.year_status(cid, year - 1)
    if not prev["closed"] and db.one("SELECT 1 AS x FROM entries WHERE company_id=? AND status='posted' AND date BETWEEN ? AND ? LIMIT 1", (cid, f"{year - 1}-01-01", f"{year - 1}-12-31")):
        add("prev_year", "warn", f"Rok {year - 1} má zápisy a nie je uzavretý - počiatočné stavy roka {year} nemusia byť úplné")
    _params_age(add, year)
    return {"year": year, "closed": st["closed"], "checks": out, "errors": sum(c["level"] == "err" for c in out), "warnings": sum(c["level"] == "warn" for c in out),
            "ok": all(c["level"] == "ok" for c in out), "income_tax": tax_due if tax_due and tax_due > 0 else None}
