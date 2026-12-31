"""Ochrana pred zneužitím: telo požiadavky pred prihlásením, sfalšovaný odosielateľ, neoverený účet dodávateľa, súbory,
ktoré sa po rozbalení nafúknu. Všetko na vymyslených údajoch; kľúč na podpisovanie správ vzniká pri skúške."""
import base64
import io
import json
import random
import re
import shutil
import sys
import zipfile
from email.message import EmailMessage

import pytest

sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
from test_core import C, ROOT, _iban, _no_users, _with_users  # noqa: E402


# ------------------------------------------------------------------ telo až po overení
def test_request_body_is_read_only_after_the_caller_is_known(monkeypatch):
    from fastapi.testclient import TestClient
    from app import main
    _with_users({"accountant": C.post("/api/v1/companies", json={"name": "Telo s. r. o.", "year": 2026}).json()["id"]})
    monkeypatch.setenv("DENNIK_SERVER", "1")
    out = TestClient(main.app)

    def body(n):
        for _ in range(n):
            yield b" " * 1024
    try:
        _body_checks(out, body)
    finally:
        monkeypatch.delenv("DENNIK_SERVER")
        _no_users()


def _body_checks(out, body):
    assert out.post("/api/v1/c/1/entries", content=b" " * 200_000).status_code == 401
    assert out.post("/api/v1/c/1/entries", content=b"{}", headers={"cookie": "dennik_session=falosna"}).status_code == 401
    assert out.post("/api/v1/c/1/entries", content=b"{}", headers={"x-api-key": "dk_falosny"}).status_code == 401
    assert out.post("/api/v1/login", content=b" " * 100_000).status_code == 413
    assert out.post("/api/v1/login", content=body(100), headers={"content-type": "application/json"}).status_code == 413      # bez Content-Length
    assert out.post("/api/v1/login", json={"login": "nikto", "password": "zle"}).status_code == 401


# ------------------------------------------------------------------ DKIM
def _prime(bits, rnd):
    while True:
        n = rnd.getrandbits(bits) | (3 << bits - 2) | 1
        if all(n % p for p in (3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37)) and all(pow(a, n - 1, n) == 1 for a in (2, 3, 5, 7, 11, 13)) and (n - 1) % 65537:
            return n


def _key(seed):
    rnd = random.Random(seed)
    p, q = _prime(512, rnd), _prime(512, rnd)
    n, d = p * q, pow(65537, -1, (p - 1) * (q - 1))
    priv = {"version": 0, "modulus": n, "publicExponent": 65537, "privateExponent": d, "prime1": p, "prime2": q, "exponent1": d % (p - 1), "exponent2": d % (q - 1), "coefficient": pow(q, -1, p)}

    def der(tag, body):
        size = bytes([len(body)]) if len(body) < 128 else (lambda x: bytes([128 + len(x)]) + x)(len(body).to_bytes((len(body).bit_length() + 7) // 8, "big"))
        return bytes([tag]) + size + body
    num = lambda x: der(2, x.to_bytes(x.bit_length() // 8 + 1, "big"))
    spki = der(48, der(48, bytes.fromhex("06092a864886f70d0101010500")) + der(3, b"\0" + der(48, num(n) + num(65537))))
    return priv, b"v=DKIM1; k=rsa; p=" + base64.b64encode(spki)


def test_forged_sender_is_held_and_signed_message_passes(monkeypatch):
    dkim = pytest.importorskip("dkim")
    from app import db, mailbox, main
    for k, v in {"DENNIK_INBOX_HOST": "x", "DENNIK_INBOX_USER": "doklady@prijem.test", "DENNIK_INBOX_PASSWORD": "x", "DENNIK_INBOX_DOMAIN": "prijem.test", "DENNIK_INBOX_EVERY": "off"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("DENNIK_INBOX_DKIM", raising=False)
    cid = C.post("/api/v1/companies", json={"name": "Podpísaná s. r. o.", "ico": "77665544", "year": 2026}).json()["id"]
    V = f"/api/v1/c/{cid}"
    assert C.post(V + "/mailbox/senders", json={"address": "kolega@kancelaria.test"}).status_code == 200
    (good, good_txt), (evil, evil_txt) = _key(1), _key(2)
    zone = {b"s1._domainkey.kancelaria.test.": good_txt, b"s1._domainkey.podvod.test.": evil_txt}
    monkeypatch.setattr(mailbox, "_dns", lambda name, timeout=5: zone.get(name if isinstance(name, bytes) else name.encode()))
    monkeypatch.setattr(dkim, "parse_pem_private_key", lambda key: {b"good": good, b"evil": evil}[key])

    def mail(n, sender="kolega@kancelaria.test", key=None, domain=b"kancelaria.test", **kw):
        m = EmailMessage()
        m["From"], m["To"], m["Subject"], m["Message-ID"] = sender, "77665544@prijem.test", f"Faktúra {n}", f"<podpis-{n}@x>"
        m.set_content("V prílohe.")
        m.add_attachment(b"%PDF-1.4 " + str(n).encode() * 900, maintype="application", subtype="pdf", filename=f"f{n}.pdf")
        raw = m.as_bytes(policy=m.policy.clone(linesep="\r\n"))
        return dkim.sign(raw, b"s1", domain, key, **kw) + raw if key else raw

    def got(raw):
        with db.writing():
            r = mailbox.take(raw, main._mail_put)
        return r["state"], r["reason"]
    held = ("held", "unsigned")
    assert got(mail(1)) == held                                                                     # bez podpisu
    assert got(mail(2, key=b"good")) == ("taken", None)                                             # podpis domény odosielateľa
    assert got(mail(3, key=b"evil", domain=b"podvod.test")) == held                                 # platný podpis, ale cudzej domény
    assert got(mail(4, key=b"evil")) == held                                                        # cudzí kľúč pod menom domény
    assert got(mail(5, key=b"good").replace(b"f5.pdf", b"f6.pdf")) == held                          # telo po podpise zmenené
    assert got(mail(6, key=b"good", length=True) + b"\r\npripisane\r\n") == held                    # podpis len časti tela
    assert got(b"From: kolega@kancelaria.test\r\n" + mail(7, sender="x@podvod.test", key=b"evil", domain=b"podvod.test")) == held      # dve hlavičky From
    assert got(mail(8, sender="cudzi@podvod.test", key=b"evil", domain=b"podvod.test")) == ("held", "sender")
    zone.clear()
    assert got(mail(9, key=b"good")) == held                                                        # DNS nič nevrátilo
    assert not mailbox._same_domain("kancelaria.test", "test") and mailbox._same_domain("kancelaria.test", "mail.kancelaria.test") and not mailbox._same_domain("kancelaria.test", "inakancelaria.test")
    # účtovník zadržanú správu vidí s dôvodom a prevezme ju; ďalšia bez podpisu sa zadrží znova
    box = C.get(V + "/mailbox").json()["held"]
    one = next(m for m in box if m["subject"] == "Faktúra 1")
    assert one["reason"] == "unsigned" and C.post(V + f"/mailbox/{one['id']}/release").json()["state"] == "taken"
    assert got(mail(10)) == held
    for f in mailbox.DIR.glob("*.eml"):
        f.unlink()


# ------------------------------------------------------------------ účet dodávateľa
def test_new_supplier_account_is_never_shown_as_verified():
    from app import db, fsiban
    a_new, a_fs, a_bad = "LT601010012345678901", _iban("02000000002901000005"), _iban("11000000002901000006")
    own = "SK3112000000198742637541"
    cid = C.post("/api/v1/companies", json={"name": "Neplatiteľ s účtami s. r. o.", "ico": "66554433", "vat_payer": 0, "year": 2026, "iban": own}).json()["id"]
    V = f"/api/v1/c/{cid}"
    raw = (ROOT / "sample" / "peppol_faktura_prijata.xml").read_text(encoding="utf8")
    first = C.post(V + "/inbox?filename=a.xml", content=raw.encode()).json()
    base, vat, no = first["meta"]["iban"], first["meta"]["supplier"]["ic_dph"], first["ext_number"]
    vs = first["vs"]
    pays = lambda: {x["doc"]: x for x in C.get(V + "/client/payments").json()["payables"]}
    items = lambda n: next(i for i in C.get(V + "/reports/open-items").json() if i["doc_number"] == n)
    try:
        # 1. nový dodávateľ, zoznam FS nie je: účet z faktúry nie je overený nikde
        assert not pays()[first["number"]]["iban_checked"]
        assert first["pay_account"]["state"] == "new" and C.get(V + f"/documents/{first['id']}").json()["pay_account"]["fs"] == "no_list"
        key = pays()[first["number"]]["key"]
        r = C.post(V + "/client/sepa", json={"keys": [key], "date": "2026-12-31"})
        assert r.status_code == 400 and base in r.json()["detail"]
        assert C.post(V + "/client/sepa", json={"keys": [key], "date": "2026-12-31", "new_ok": True}).status_code == 200
        assert json.loads(db.one("SELECT detail FROM audit WHERE company_id=? AND obj='sepa' ORDER BY id DESC", (cid,))["detail"])["new_accounts"][0]["iban"] == base
        # 2. platiteľ DPH: účet je v zozname FS = overený bez účtovníka, aj keď firma sama platiteľom nie je; iný účet nie
        item = lambda v, i: f"<ITEM><IC_DPH>{v}</IC_DPH><IBAN>{i}</IBAN></ITEM>"
        fsiban.load_zip(("<?xml version='1.0' encoding='UTF-8'?><ZoznamPlatitDPHIBAN><DatumAktualizacieZoznamu>30122026</DatumAktualizacieZoznamu><DS_DPH_IBAN>" + item(vat, base) + item(vat, a_fs) + "</DS_DPH_IBAN></ZoznamPlatitDPHIBAN>").encode())
        p = pays()[first["number"]]
        assert p["iban_checked"] and "iban_fs" not in p and C.post(V + "/client/sepa", json={"keys": [p["key"]], "date": "2026-12-31"}).status_code == 200
        other = C.post(V + "/inbox?filename=b.xml", content=raw.replace(base, a_bad).replace(f"<cbc:ID>{no}</cbc:ID>", "<cbc:ID>ZMENENA9</cbc:ID>").replace(vs, "909090").encode()).json()
        p = pays()[other["number"]]
        assert p["iban"] == a_bad and not p["iban_checked"] and p["iban_fs"] is False and other["pay_account"]["fs"] == "not_listed"
        # 3. dodávateľ mimo DPH: hromadné schválenie účet neoverí, účtovník jedným krokom áno
        d = C.post(V + "/inbox?filename=c.xml", content=re.sub(r"<cac:PartyTaxScheme>.*?</cac:PartyTaxScheme>", "", raw, flags=re.S).replace(base, a_new).replace(f"<cbc:ID>{no}</cbc:ID>", "<cbc:ID>CUDZI-1</cbc:ID>")
                   .replace(first["meta"]["supplier"]["name"], "Neznámy dodávateľ").replace(first["meta"]["supplier"].get("ico") or "-", "99999999").replace(vs, "808080").encode()).json()
        assert d["partner"] == "Neznámy dodávateľ" and d["pay_account"] == {"iban": a_new, "state": "new", "fs": None}
        assert C.post(V + "/documents-bulk/post", json={"ids": [d["id"]]}).json()["posted"] == [d["number"]]
        o = items(d["number"])
        assert o["iban_unknown"] and o["iban_state"] == "new" and not pays()[d["number"]]["iban_checked"]
        order = {"date": "2026-12-31", "items": [{"account": o["account"], "partner_id": o["partner_id"], "ref": o["ref"]}]}
        assert C.post(V + "/export/sepa.xml", json=order).status_code == 400 and C.post(V + "/export/sepa.xml", json={**order, "new_ok": True}).status_code == 200
        P = V + f"/partners/{d['partner_id']}"
        assert C.patch(P, json={"note": "x", "iban": a_new, "iban_new": 0}).status_code == 200 and items(d["number"])["iban_unknown"]          # uloženie karty bez zmeny účtu ho neoverí
        assert C.post(P + "/ibans", json={"iban": a_new}).json() == {"iban": a_new, "confirmed": True}
        assert not items(d["number"])["iban_unknown"] and pays()[d["number"]]["iban_checked"] and C.post(V + "/export/sepa.xml", json=order).status_code == 200
        assert C.post(P + "/ibans", json={"iban": a_new}).status_code == 400                       # druhý raz: už ho má
        # účet, ktorý zapísal účtovník, je overený hneď
        hand = C.post(V + "/partners", json={"name": "Ručne zapísaný", "iban": _iban("75000000002901000007")}).json()
        assert not hand["iban_new"]
    finally:
        fsiban.PATH.unlink(missing_ok=True)


# ------------------------------------------------------------------ súbory, ktoré sa nafúknu
def _xlsx(rows):
    from openpyxl import Workbook
    a, b = io.BytesIO(), io.BytesIO()
    wb = Workbook(); wb.active.title = "Obraty"; wb.active["A1"] = "x"; wb.save(a)
    with zipfile.ZipFile(a) as z, zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as out:
        for n in z.namelist():
            d = z.read(n)
            out.writestr(n, d.replace(b"</sheetData>", b"<row><c/></row>" * rows + b"</sheetData>") if n.endswith("sheet1.xml") else d)
    return b.getvalue()


def test_small_files_that_grow_after_unpacking_are_refused(tmp_path, monkeypatch):
    from PIL import Image
    from app import imports, limits, reader
    bomb = _xlsx(2_000_000)
    assert len(bomb) < 400_000 and limits.sheets(bomb) == {"Obraty"}
    for f in (imports.parse_ekasa, lambda d: reader.office_text(d, "a.xlsx")):
        with pytest.raises(ValueError, match="po rozbalení priveľký"):
            f(bomb)
    doc = io.BytesIO()
    with zipfile.ZipFile(doc, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", b"<w:document xmlns:w='http://schemas.openxmlformats.org/wordprocessingml/2006/main'><w:body>" + b"<w:p/>" * 6_000_000 + b"</w:body></w:document>")
    with pytest.raises(ValueError, match="po rozbalení priveľký"):
        reader.office_text(doc.getvalue(), "a.docx")
    with pytest.raises(ValueError, match="priveľa položiek"):
        limits.xml(b"<a/>" * 3_100_000)
    png = io.BytesIO(); Image.new("1", (13000, 13000)).save(png, "PNG")
    assert len(png.getvalue()) < 30_000
    with pytest.raises(ValueError, match="priveľké rozmery"):
        reader.image_jpeg(png.getvalue())
    # bežné súbory prejdú: sken A3 a veľká fotka z telefónu natočená podľa EXIF
    im = Image.new("RGB", (8000, 6000), "white"); im.paste("red", (0, 0, 4000, 6000))
    ex = Image.Exif(); ex[0x0112] = 6
    jpg = io.BytesIO(); im.save(jpg, "JPEG", exif=ex)
    got = Image.open(io.BytesIO(reader.image_jpeg(jpg.getvalue())))
    assert got.size == (1650, 2200) and got.getpixel((800, 100))[1] < 60 and got.getpixel((800, 2100))[1] > 200
    scan = io.BytesIO(); Image.new("L", (4677, 6622), 255).save(scan, "TIFF", compression="tiff_lzw")
    assert reader.image_jpeg(scan.getvalue())[:3] == b"\xff\xd8\xff"
    # rozbaľovač sa zastaví počas zápisu, nie až po ňom
    monkeypatch.setattr(reader, "MAX_BYTES", 5 * 2 ** 20)
    if shutil.which("bsdtar"):
        big = tmp_path / "x.bin"; big.write_bytes(b"\0" * 60 * 2 ** 20)
        import subprocess
        subprocess.run(["bsdtar", "-a", "-cf", str(tmp_path / "x.7z"), "-C", str(tmp_path), "x.bin"], check=True)
        with pytest.raises(ValueError, match="priveľký"):
            reader.unpack((tmp_path / "x.7z").read_bytes(), "x.7z")
    with pytest.raises(OverflowError):
        limits.run([sys.executable, "-c", "import sys,time\nf=open(sys.argv[1],'wb')\nwhile 1: f.write(b'0'*2**20); f.flush(); time.sleep(.005)", str(tmp_path / "rast.bin")], str(tmp_path / "."), sum(f.stat().st_size for f in tmp_path.iterdir()) + 8 * 2 ** 20)


def test_archive_content_counts_to_the_limit_of_the_company(monkeypatch):
    from app import main
    cid = C.post("/api/v1/companies", json={"name": "Archív s. r. o.", "year": 2026}).json()["id"]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("velky.txt", b"0" * 3 * 2 ** 20); z.writestr("maly.txt", b"maly subor")
    monkeypatch.setattr(main, "UPLOAD_MB", 2)
    r = C.post(f"/api/v1/c/{cid}/inbox?filename=a.zip", content=buf.getvalue()).json()
    assert [s["name"] for s in r["skipped"]] == ["velky.txt"] and [d["file_name"] for d in r["documents"]] == ["maly.txt"]
    monkeypatch.setattr(main, "QUOTA_MB", 2)
    assert C.post(f"/api/v1/c/{cid}/inbox?filename=b.zip", content=buf.getvalue()).status_code == 413
