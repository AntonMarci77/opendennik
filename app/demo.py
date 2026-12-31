"""Fiktívna demo firma - všetky názvy a čísla sú vymyslené."""
from __future__ import annotations

from pathlib import Path

from . import bank, db, ledger, schedules, seed

SAMPLE = Path(__file__).resolve().parent.parent / "sample"


def build() -> int:
    cid = seed.create_company({
        "name": "DEMO Ateliér s. r. o.", "ico": "99999999", "dic": "2099999999", "ic_dph": "SK2099999999",
        "street": "Skúšobná", "street_no": "5", "zip": "81102", "city": "Bratislava", "du": "Bratislava",
        "vat_payer": 1, "vat_period": "M", "year": 2026, "iban": "SK2111000000002900009999",
        "oud": "8000000007", "signer": "Účtovník Demo"})
    c = db.one("SELECT * FROM companies WHERE id=?", (cid,))
    P = lambda **k: ledger.get_or_create_partner(cid, k, trusted=True)
    odb = P(name="Vzorový odberateľ, a. s.", ico="99000010", ic_dph="SK2099000010", country="SK", iban="SK9702000000001000000010")
    at = P(name="Muster Kunde GmbH", ic_dph="ATU99000020", country="AT")
    fo = P(name="Drobný predaj (fyzické osoby)", country="SK")
    de = P(name="OSS zákazníci Nemecko", country="DE")
    naj = P(name="Vzorový prenajímateľ, s. r. o.", ico="99000001", ic_dph="SK2099000001", country="SK",
            iban="SK2309000000005000000001")
    tel = P(name="Vzorový operátor, a. s.", ico="99000002", ic_dph="SK2099000002", country="SK", iban="SK5111000000002600000002")
    ie = P(name="Sample Software Ltd", ic_dph="IE9900003AB", country="IE")
    cz = P(name="Vzorový dodavatel s.r.o.", ic_dph="CZ99000004", country="CZ")
    bnk = P(name="Vzorová banka, a. s.", country="SK")
    lea = P(name="Vzorový lízing, s. r. o.", ic_dph="SK2099000005", country="SK", iban="SK5475000000004000000005")
    poi = P(name="Vzorová poisťovňa, a. s.", country="SK")
    ba = db.insert("centers", {"company_id": cid, "code": "BA", "name": "Prevádzka Bratislava", "kind": "stredisko"})
    ke = db.insert("centers", {"company_id": cid, "code": "KE", "name": "Prevádzka Košice", "kind": "stredisko"})
    zk = db.insert("centers", {"company_id": cid, "code": "Z2026-01", "name": "Zákazka Interiér Dunaj", "kind": "zakazka"})

    def doc(kind, date, partner, lines, ext=None, vs=None, due=None, text=None, entries=None):
        did = ledger.create_document(cid, {"kind": kind, "date_issue": date, "date_tax": date, "date_due": due,
                                           "partner_id": partner, "ext_number": ext, "vs": vs or ext, "text": text,
                                           "status": "posted", "source": "manual"}, "demo")
        d = db.one("SELECT * FROM documents WHERE id=?", (did,))
        ledger.post_document(cid, did, entries or ledger.build_invoice_entries(c, d, lines), "posted", "demo")
        return did

    doc("PS", "2026-01-01", None, None, text="Počiatočné stavy", entries=[
        {"md": "221", "d": "701", "amount": 20000, "text": "PS - bankový účet"},
        {"md": "211", "d": "701", "amount": 100, "text": "PS - pokladnica"},
        {"md": "701", "d": "411", "amount": 5000, "text": "PS - základné imanie"},
        {"md": "701", "d": "428", "amount": 15100, "text": "PS - nerozdelený zisk minulých rokov"}])
    for m in range(1, 11):
        d = f"2026-{m:02d}-15"
        n = f"2026{m:03d}"
        doc("FV", d, odb, [{"account": "602", "base": 8000, "vat_code": "V23", "center_id": ba if m % 2 else ke,
                            "text": f"Projektové služby {m}/2026"}], ext=n, due=f"2026-{m:02d}-28")
        doc("FP", d, naj, [{"account": "518", "base": 1200, "vat_code": "N23", "center_id": ba, "text": f"Nájom kancelárie {m}/2026"}],
            ext=f"2026{m:02d}0045", due=f"2026-{m:02d}-28")
        doc("FP", d, tel, [{"account": "518", "base": 80, "vat_code": "N23", "center_id": ba, "text": "Telekomunikačné služby"}],
            ext=f"88{m:02d}2026")
        doc("BV", f"2026-{m:02d}-28", None, None, text=f"Úhrady {m}/2026", ext=f"2026/{m:03d}", entries=[
            {"md": "221", "d": "311", "amount": 9840, "partner_id": odb, "ref": n, "text": "Úhrada FV"},
            {"md": "321", "d": "221", "amount": 1476, "partner_id": naj, "ref": f"2026{m:02d}0045", "text": "Úhrada nájmu"},
            {"md": "321", "d": "221", "amount": 98.4, "partner_id": tel, "ref": f"88{m:02d}2026", "text": "Úhrada operátor"},
            {"md": "521", "d": "221", "amount": 3200, "text": "Mzdy vrátane odvodov (zjednodušene)", "center_id": ba}])
    # november - rôzne režimy DPH
    doc("FV", "2026-11-10", odb, [{"account": "602", "base": 10000, "vat_code": "V23", "center_id": ba, "project_id": zk,
                                   "text": "Projekt Interiér Dunaj - 1. etapa"}], ext="2026011", due="2026-11-24")
    doc("FV", "2026-11-12", at, [{"account": "602", "base": 3000, "vat_code": "VEUS", "center_id": ke, "text": "Design services"}],
        ext="2026012", due="2026-11-26")
    doc("FV", "2026-11-14", fo, [{"account": "604", "base": 200, "vat_code": "V5", "text": "Predaj kníh"}], ext="2026013")
    doc("FV", "2026-11-20", de, [{"account": "604", "base": 1000, "vat_code": "VOSS", "country": "DE", "rate": 19,
                                  "text": "Predaj tovaru spotrebiteľom DE"}], ext="2026014")
    doc("FP", "2026-11-15", naj, [{"account": "518", "base": 1200, "vat_code": "N23", "center_id": ba, "text": "Nájom kancelárie 11/2026"}],
        ext="2026110045", due="2026-11-28")
    doc("FP", "2026-11-15", tel, [{"account": "518", "base": 80, "vat_code": "N23", "center_id": ba, "text": "Telekomunikačné služby"}],
        ext="88112026")
    doc("FP", "2026-11-03", ie, [{"account": "518", "base": 500, "vat_code": "NEUS23", "text": "Softvérové predplatné"}], ext="INV-7781")
    doc("FP", "2026-11-08", cz, [{"account": "131", "base": 2000, "vat_code": "NEUT23", "text": "Nákup tovaru z CZ"}], ext="FV260877")
    doc("PD", "2026-11-09", None, None, text="Blok PHM", ext="BLOK-0911", entries=[
        {"md": "501", "d": "211", "amount": 60, "vat_code": "N23B", "vat_part": "Z", "text": "PHM", "center_id": ke},
        {"md": "343", "d": "211", "amount": 13.8, "vat_code": "N23B", "vat_part": "D", "text": "DPH 23 % - PHM"}])
    doc("FP", "2026-11-21", None, [{"account": "513", "base": 369, "vat_code": "N0", "text": "Pohostenie klientov",
                                    "pp": 369, "dppo_note": "§ 21 ods. 1 písm. h) ZDP"}], ext="R-5521")
    doc("FP", "2026-12-03", tel, [{"account": "518", "base": 80, "vat_code": "N23", "center_id": ba, "text": "Telekomunikačné služby"}],
        ext="88122026", due="2026-12-17")
    doc("FV", "2026-12-04", odb, [{"account": "602", "base": 4000, "vat_code": "V23", "center_id": ba, "project_id": zk,
                                   "text": "Projekt Interiér Dunaj - 2. etapa"}], ext="2026015", due="2026-12-18")
    # zmluvy
    loan = schedules.create(cid, {"kind": "loan", "name": "Investičný úver", "partner_id": bnk, "contract_no": "U-2026-07",
                                  "vs": "7700123", "start_date": "2026-02-20",
                                  "params": {"principal": 30000, "annual_rate": 5.9, "n": 48, "first_due": "2026-03-15",
                                             "fee_upfront": 150}}, "demo")
    lease = schedules.create(cid, {"kind": "op_lease", "name": "Operatívny lízing - osobné auto", "partner_id": lea,
                                   "contract_no": "308711-O", "vs": "308711", "start_date": "2026-06-01", "center_id": ba,
                                   "params": {"monthly": 450, "n": 36, "first_due": "2026-06-05", "down_payment": 3000,
                                              "vat_rate": 23, "vat_code": "N23", "cost_account": "518"}}, "demo")
    doc("FP", "2026-07-01", poi, [{"account": "381", "base": 1200, "vat_code": "N0", "text": "Poistenie zodpovednosti 07/2026 - 06/2027"}],
        ext="P-900100")
    acc = schedules.create(cid, {"kind": "accrual", "name": "Poistenie zodpovednosti 07/2026 - 06/2027", "partner_id": poi,
                                 "start_date": "2026-07-01",
                                 "params": {"total": 1200, "n": 12, "first_due": "2026-07-31", "cost_account": "548"}}, "demo")
    for s in (loan, lease):
        did = schedules.initial_proposal(cid, s, "demo")
        ledger.post_document(cid, did, None, "posted", "demo")
    schedules.post_all_due(cid, "2026-11-30", "demo")
    # úhrady splátok za 03-10 (november príde z výpisu)
    items = db.q("SELECT i.*, s.kind FROM schedule_items i JOIN schedules s ON s.id=i.schedule_id "
                 "WHERE s.id IN (?,?) AND i.due_date<'2026-11-01'", (loan, lease))
    e = [{"date": i["due_date"], "md": "461" if i["kind"] == "loan" else "321", "d": "221", "amount": i["total"],
          "partner_id": bnk if i["kind"] == "loan" else lea, "ref": "7700123" if i["kind"] == "loan" else "308711",
          "text": "Úhrada splátky"} for i in items]
    e.append({"date": "2026-06-03", "md": "321", "d": "221", "amount": 3690, "partner_id": lea, "ref": "308711",
              "text": "Úhrada mimoriadnej splátky"})
    doc("BV", "2026-10-31", None, None, text="Úhrady splátok 03-10/2026", ext="2026/S", entries=e)
    bank.import_statement(cid, (SAMPLE / "vypis_camt053_2026-11.xml").read_bytes(), "vypis_camt053_2026-11.xml", "demo")
    db.commit()
    return cid
