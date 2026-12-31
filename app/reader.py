"""Čítanie nahratých dokladov: z PDF, skenu alebo fotky údaje dokladu a rozhodnutie, čo s ním.

Postup pre jeden súbor:
  1. druh súboru podľa obsahu (PDF, obrázok, HEIC, archív, XML ...); archív sa rozbalí a každý súbor ide rovnakou cestou,
  2. čítanie: model (ak je pri firme povolený a stroj pripravený), inak program z textovej vrstvy PDF,
  3. triedenie (triage): čí je doklad a či sa vôbec účtuje. Rozhoduje program z prečítaných údajov, nie model:
       book  - doklad firmy, ide do návrhu predkontácie,
       issue - faktúra alebo dobropis, ktorý firma vystavila mimo programu: návrh vystavenej faktúry (311 / 60x, 343), nikdy náklad,
       ask   - nie je isté (fyzická osoba, zálohová faktúra, nečitateľné údaje, alebo sa nedá určiť, či faktúru firma vystavila alebo
               prijala - party_role): ostáva v schránke s otázkou,
       skip  - neúčtuje sa (zmluva, objednávka, doklad inej firmy): ostáva v schránke s dôvodom,
       statement - bankový výpis: riadky idú do toho istého párovania ako camt.053.
Nič z toho neúčtuje: výsledkom je vždy návrh alebo doklad v schránke.
"""
from __future__ import annotations

import datetime as dt
import io
import json
import os
import re
import shutil
import tempfile
import unicodedata
import zipfile

from . import engine, limits

TYPES = {"invoice": "faktúra", "receipt": "blok (zjednodušená faktúra)", "credit_note": "dobropis",
         "proforma": "zálohová faktúra / predfaktúra", "bank_statement": "bankový výpis", "contract": "zmluva",
         "payroll": "mzdový doklad", "order": "objednávka / ponuka", "delivery_note": "dodací list", "reminder": "upomienka",
         "other": "iný dokument"}
BOOKABLE = ("invoice", "receipt", "credit_note")
MAX_FILES, MAX_BYTES, MAX_PAGES = 200, 200 * 1024 * 1024, 40
IMG_EDGE = 2200          # dlhšia strana fotky pre model; bloky majú drobné písmo
JUNK = re.compile(r"(^|/)(__MACOSX/|\.DS_Store$|Thumbs\.db$|desktop\.ini$|\._)", re.I)
LEGAL = re.compile(r"\b(s\.? ?r\.? ?o\.?|spol\.? s r\.? ?o\.?|a\.? ?s\.?|j\.? ?s\.? ?a\.?|k\.? ?s\.?|v\.? ?o\.? ?s\.?|o\.? ?z\.?|n\.? ?o\.?|"
                   r"s\.? ?e\.?|gmbh|ltd\.?|inc\.?|llc|o[uü]|ag|sp\. z o\.o\.|s\.r\.l\.|s\.p\.a\.|družstvo|štátny podnik|š\.? ?p\.?)(?=\W|$)", re.I)


class ReadError(ValueError):
    pass


# ------------------------------------------------------------------ druh súboru a archívy
def sniff(data: bytes, filename: str = "") -> str:
    h, ext = data[:16], os.path.splitext(filename.lower())[1]
    if b"%PDF" in data[:1024]:
        return "pdf"
    if h[:3] == b"\xff\xd8\xff" or h[:8] == b"\x89PNG\r\n\x1a\n" or h[:4] in (b"GIF8", b"II*\x00", b"MM\x00*") or (h[:4] == b"RIFF" and data[8:12] == b"WEBP"):
        return "image"
    if data[4:8] == b"ftyp" and data[8:12] in (b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1", b"heif", b"avif"):
        return "heic"
    if h[:4] in (b"PK\x03\x04", b"PK\x05\x06"):
        return "office" if ext in (".xlsx", ".docx", ".pptx", ".odt", ".ods") or b"[Content_Types].xml" in data or b"mimetypeapplication/vnd.oasis" in data[:100] else "zip"
    if h[:7] == b"Rar!\x1a\x07\x00" or h[:8] == b"Rar!\x1a\x07\x01\x00":
        return "rar"
    if h[:6] == b"7z\xbc\xaf\x27\x1c":
        return "7z"
    if data[:200].lstrip()[:1] == b"<" or data[:3] == b"\xef\xbb\xbf":
        return "xml"
    return "other"


def _zip_name(i: zipfile.ZipInfo) -> str:
    if i.flag_bits & 0x800:
        return i.filename
    try:                                    # starší zip z Windows: názvy v kódovej stránke 852, Python ich číta ako 437
        return i.filename.encode("cp437").decode("cp852")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return i.filename


def unpack(data: bytes, filename: str) -> list[tuple[str, bytes]]:
    """Súbory z archívu (zip, rar, 7z) ako [(názov, obsah)]. Priečinky a systémové súbory sa vynechajú."""
    kind = sniff(data, filename)
    out: list[tuple[str, bytes]] = []
    if kind == "zip":
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile:
            raise ReadError(f"Archív {filename} je poškodený") from None
        infos = [i for i in z.infolist() if not i.is_dir() and i.file_size and not JUNK.search(i.filename)]
        if len(infos) > MAX_FILES or sum(i.file_size for i in infos) > MAX_BYTES:
            raise ReadError(f"Archív {filename} je priveľký (najviac {MAX_FILES} súborov a {MAX_BYTES // 1024 // 1024} MB po rozbalení)")
        for i in infos:
            if i.flag_bits & 0x1:
                raise ReadError(f"Archív {filename} je chránený heslom - pošli ho bez hesla")
            out.append((os.path.basename(_zip_name(i)), z.read(i)))
        return out
    if kind not in ("rar", "7z"):
        raise ReadError("Súbor nie je archív")
    tools = [t for t in (("bsdtar", "-xf", "{src}", "-C", "{dst}"), ("7z", "x", "-y", "-o{dst}", "{src}"), ("7za", "x", "-y", "-o{dst}", "{src}"),
                         ("unrar", "x", "-y", "-p-", "{src}", "{dst}" + os.sep), ("unar", "-o", "{dst}", "{src}"),
                         ("tar", "-xf", "{src}", "-C", "{dst}")) if shutil.which(t[0])]       # tar vo Windows 10+ je bsdtar a RAR číta
    with tempfile.TemporaryDirectory() as tmp:
        src, dst = os.path.join(tmp, "a." + kind), os.path.join(tmp, "x")
        os.mkdir(dst)
        with open(src, "wb") as f:
            f.write(data)
        ok = False
        for t in tools:
            try:                        # strop sa meria už počas rozbaľovania: malý archív by inak stihol zaplniť disk
                code = limits.run([a.format(src=src, dst=dst) for a in t], dst, MAX_BYTES)
            except OverflowError:
                raise ReadError(f"Archív {filename} je priveľký (najviac {MAX_FILES} súborov a {MAX_BYTES // 1024 // 1024} MB po rozbalení)") from None
            if code == 0 and any(files for _, _, files in os.walk(dst)):
                ok = True
                break
            shutil.rmtree(dst, ignore_errors=True)
            os.mkdir(dst)
        if not ok:
            raise ReadError(f"Archív {filename} ({kind.upper()}) sa na tomto počítači nedá rozbaliť - pošli ho ako ZIP alebo súbory jednotlivo")
        total = 0
        for root, _, files in os.walk(dst):
            for name in sorted(files):
                p = os.path.join(root, name)
                if os.path.islink(p) or JUNK.search(name) or not os.path.getsize(p):
                    continue
                total += os.path.getsize(p)
                if len(out) >= MAX_FILES or total > MAX_BYTES:
                    raise ReadError(f"Archív {filename} je priveľký (najviac {MAX_FILES} súborov a {MAX_BYTES // 1024 // 1024} MB po rozbalení)")
                with open(p, "rb") as f:
                    out.append((name, f.read()))
    return out


# ------------------------------------------------------------------ príprava súboru
def pdf_pages(data: bytes) -> list[str]:
    """Text strán PDF (prázdny reťazec pri skene bez textovej vrstvy)."""
    from pypdf import PdfReader
    try:
        r = PdfReader(io.BytesIO(data))
        if r.is_encrypted:
            raise ReadError("PDF je chránené heslom")
        return [(p.extract_text() or "").strip() for p in r.pages[:MAX_PAGES]]
    except ReadError:
        raise
    except Exception:
        raise ReadError("PDF sa nedá otvoriť") from None


def pdf_split(data: bytes, pages: list[int]) -> bytes:
    from pypdf import PdfReader, PdfWriter
    r, w = PdfReader(io.BytesIO(data)), PdfWriter()
    for p in pages:
        if 1 <= p <= len(r.pages):
            w.add_page(r.pages[p - 1])
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


IMG_FORMATS = ("JPEG", "PNG", "WEBP", "TIFF", "GIF")      # len druhy, ktoré program prijíma; ostatné čítačky knižnice sa cudziemu súboru nesprístupnia. MPO (dvojfotka z telefónu) otvára čítačka JPEG; ako vlastný druh ju knižnica nepozná a každé HEIC za ňou skončilo chybou


def image_jpeg(data: bytes, heic: bool = False) -> bytes:
    """Fotka otočená podľa EXIF, zmenšená na IMG_EDGE a uložená ako JPEG. HEIC potrebuje knižnicu pillow-heif."""
    from PIL import Image
    if heic:
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
        except ImportError:
            raise ReadError("Fotku HEIC program neotvorí bez knižnice pillow-heif (pip install pillow-heif) - pošli ju ako JPG alebo PDF") from None
    try:
        with limits.heavy:
            im = Image.open(io.BytesIO(data), formats=IMG_FORMATS + (("HEIF",) if heic else ()))
            if im.width * im.height > (limits.PIXELS_JPEG if im.format in ("JPEG", "MPO") else limits.PIXELS):
                raise ReadError(limits.BIG_IMAGE)
            im.draft("RGB", (IMG_EDGE, IMG_EDGE))               # veľký JPEG sa rozbalí rovno zmenšený, na ostatné druhy nemá vplyv
            turn = im.getexif().get(0x0112, 1)
            im = im.convert("RGB")
            im.thumbnail((IMG_EDGE, IMG_EDGE))
            ops = {2: (0,), 3: (3,), 4: (1,), 5: (5,), 6: (4,), 7: (6,), 8: (2,)}.get(turn, ())      # natočenie podľa EXIF až na zmenšenej kópii
            for op in ops:
                im = im.transpose(Image.Transpose(op))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=85)
            return buf.getvalue()
    except ReadError:
        raise
    except Exception:
        raise ReadError("Obrázok sa nedá otvoriť") from None


def pdf_images(data: bytes, limit: int = 8) -> list[bytes]:
    """Strany PDF ako obrázky pre stroj, ktorý PDF nečíta (lokálny model). Potrebuje knižnicu pypdfium2."""
    try:
        import pypdfium2
    except ImportError:
        raise ReadError("Sken v PDF sa pre tento stroj nedá zmeniť na obrázky bez knižnice pypdfium2 (pip install pypdfium2)") from None
    doc, out = pypdfium2.PdfDocument(data), []
    for i in range(min(len(doc), limit)):
        w, h = doc[i].get_size()                   # strana s nezmyselnými rozmermi: mierka tak, aby obrázok nepresiahol dvojnásobok IMG_EDGE
        im = doc[i].render(scale=min(2, 2 * IMG_EDGE / max(w, h, 1))).to_pil().convert("RGB")
        im.thumbnail((IMG_EDGE, IMG_EDGE))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
        out.append(buf.getvalue())
    return out


# ------------------------------------------------------------------ čítanie programom (bez modelu)
AMOUNT = r"(-?\d{1,3}(?:[  .]\d{3})+(?:,\d{2})|-?\d+(?:[.,]\d{2}))"
DATE = r"(\d{1,2})\s*[./]\s*(\d{1,2})\s*[./]\s*(\d{4})"


def _num(s: str) -> float | None:
    s = s.replace(" ", "").replace(" ", "")
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    try:
        return round(float(s), 2)
    except ValueError:
        return None


def _date(m) -> str | None:
    try:
        return dt.date(int(m.group(3)), int(m.group(2)), int(m.group(1))).isoformat()
    except (ValueError, AttributeError):
        return None


def _after(text: str, labels: str, pattern: str, span: int = 60):
    m = re.search(rf"(?:{labels})[^\n\d-]{{0,{span}}}{pattern}", text, re.I)
    return m


SUP_LABEL = r"dodavatel|predavajuci|poskytovatel|zhotovitel|supplier|seller|vendor|issuer|lieferant|rechnungssteller"
CUS_LABEL = (r"odberatel|kupujuci|zakaznik|objednavatel|customer(?!\s*(?:number|no\b|nr\b|id\b|service|care|support|portal|account))|buyer|purchaser|"
             r"bill(?:ed)? to|invoiced? to|sold to|kunde|rechnungsempfanger")
RATES = (23, 19, 5, 20, 10)
IBAN_LEN = {"SK": 24, "CZ": 24, "AT": 20, "DE": 22, "HU": 28, "PL": 28, "GB": 22, "NL": 18, "BE": 16, "FR": 27, "IT": 27, "ES": 24, "EE": 20, "LT": 20, "LV": 21, "IE": 22,
            "CH": 21, "SI": 19, "HR": 21, "RO": 24, "BG": 22, "LU": 20, "DK": 18, "SE": 24, "FI": 18, "PT": 25, "MT": 31, "CY": 28, "GR": 27, "NO": 15, "LI": 21}


def ibans_in(text: str) -> list[str]:
    """Bankové účty (IBAN) v texte dokladu, bez medzier, len s platným kontrolným číslom. Za účtom môže v texte nasledovať iné slovo
    (BIC, začiatok ďalšieho riadka): účet sa skráti na dĺžku podľa štátu."""
    from .exports import iban_ok
    out = []
    for m in re.finditer(r"\b[A-Z]{2}\d{2}(?:[ \u00a0]?[0-9A-Z]{4}){2,7}(?:[ \u00a0]?[0-9A-Z]{1,3})?", text):
        raw = _id(m.group(0))
        n = IBAN_LEN.get(raw[:2])
        cand = raw[:n] if n and len(raw) >= n else raw if not n else ""
        if cand and iban_ok(cand) and cand not in out:
            out.append(cand)
    return out


def party_role(text: str, company: dict, own_ibans: set[str] | None = None, other_ibans: set[str] | None = None) -> dict:
    """Kto je firma na doklade, bez modelu: {'role': 'supplier' | 'customer' | 'unknown' | None, 'why': ...}. None = firma na doklade nie je.
    Rozhoduje označenie Dodávateľ / Odberateľ pri číslach (IČO, DIČ, IČ DPH) alebo názve firmy a účet na úhradu:
    - bloky pod sebou (medzi označeniami je text): strana patrí k označeniu, ktoré je najbližšie pred jej prvým výskytom; pätička s údajmi
      dodávateľa na konci nerozhoduje, strana v hlavičke pred prvým označením je tá druhá,
    - bloky vedľa seba (označenia hneď za sebou, alebo obe strany až za oboma označeniami): text ide po riadkoch cez oba stĺpce, takže prvé
      IČO (DIČ, IČ DPH) patrí prvému označeniu; keď má čísla len jedna strana, označenia nerozhodnú,
    - vlastný účet firmy ako účet na úhradu = doklad vystavila firma; účet, ktorý preukázateľne patrí druhej strane = doklad firma prijala.
    Keď sa znaky nezhodnú alebo žiadny nie je, vráti 'unknown' - z takého dokladu sa náklad nikdy nenavrhuje (bezpečnosť pred pohodlím:
    faktúra, ktorú firma vystavila, by sa inak zaúčtovala ako jej náklad s odpočtom DPH)."""
    low = _plain(text)
    mine = {k: _id(company.get(k)) for k in ("ico", "ic_dph", "dic")}
    found = []                                  # (pozícia, druh, hodnota)
    for kind, rx in (("ico", r"\bico\s*[:.]?\s*(\d{2}\s?\d{3}\s?\d{3})\b"), ("ic_dph", r"\bic\s?dph\s*[:.]?\s*([a-z]{2}\s?[0-9a-z]{8,12})\b"), ("dic", r"\bdic\s*[:.]?\s*(\d{10})\b")):
        found += [(m.start(), kind, _id(m.group(1))) for m in re.finditer(rx, low)]
    found.sort()
    is_mine = lambda k, v: bool(mine[k]) and v == mine[k]
    own_pos = [p for p, k, v in found if is_mine(k, v)]
    words = _core(company.get("name")).split()
    nm = re.search(r"\b" + r"[^a-z0-9]+".join(map(re.escape, words)) + r"\b", low) if words and len(" ".join(words)) >= 4 else None
    if nm:
        own_pos.append(nm.start())
    if not own_pos:
        return {"role": None, "why": "firma na doklade nie je"}
    other_pos = [p for p, k, v in found if not is_mine(k, v)]
    labels = sorted([(m.start(), m.end(), "S") for m in re.finditer(rf"\b(?:{SUP_LABEL})\b", low)] + [(m.start(), m.end(), "C") for m in re.finditer(rf"\b(?:{CUS_LABEL})\b", low)])
    before = lambda pos: next((r for p, _, r in reversed(labels) if p < pos), "H")       # H = hlavička pred prvým označením
    first = {r: next(((p, e) for p, e, x in labels if x == r), None) for r in ("S", "C")}
    by_label, why = None, []

    def by_order() -> str | None:               # obe strany až za oboma označeniami: poradie čísel toho istého druhu = poradie označení
        if not first["S"] or not first["C"]:
            return None
        start, lead = max(first["S"][0], first["C"][0]), "S" if first["S"][0] < first["C"][0] else "C"
        for kind in ("ico", "ic_dph", "dic"):
            vals = list(dict.fromkeys(v for p, k, v in found if k == kind and p > start))
            if len(vals) >= 2 and mine[kind] in vals[:2]:
                return lead if vals[0] == mine[kind] else ("C" if lead == "S" else "S")
        return None

    if first["S"] and first["C"] and not re.search(r"[a-z0-9]", low[min(first["S"][1], first["C"][1]):max(first["S"][0], first["C"][0])]):
        by_label = by_order()                   # označenia hneď za sebou: bloky vedľa seba
        if by_label:
            why.append("poradie čísel pri označeniach Dodávateľ a Odberateľ vedľa seba")
    elif labels:
        mine_at, other_at = before(min(own_pos)), (before(min(other_pos)) if other_pos else None)
        if mine_at in ("S", "C") and other_at != mine_at:
            by_label = mine_at
        elif mine_at == "H" and other_at in ("S", "C"):
            by_label = "C" if other_at == "S" else "S"
        elif mine_at in ("S", "C") and other_at == mine_at:
            by_label = by_order()
        if by_label:
            why.append("označenie " + ("Dodávateľ" if by_label == "S" else "Odberateľ") + " pri údajoch firmy")
    ibans = set(ibans_in(text))
    own_iban = bool(ibans & {_id(x) for x in (own_ibans or set()) if x})
    their_iban = bool(ibans & {_id(x) for x in (other_ibans or set()) if x})
    if own_iban:
        why.append("účet na úhradu je účet firmy")
    if their_iban:
        why.append("účet na úhradu patrí druhej strane")
    if own_iban and their_iban or (by_label == "C" and own_iban) or (by_label == "S" and their_iban):
        return {"role": "unknown", "why": "znaky si odporujú: " + ", ".join(why)}
    if by_label == "S" or (by_label is None and own_iban):
        return {"role": "supplier", "why": ", ".join(why)}
    if by_label == "C" or (by_label is None and their_iban):
        return {"role": "customer", "why": ", ".join(why)}
    return {"role": "unknown", "why": "pri údajoch firmy nie je označenie Dodávateľ ani Odberateľ a účet na úhradu nerozhodol"}


def _label_name(text: str, label: str) -> str | None:
    """Názov strany: text za označením na tom istom riadku, inak prvý ďalší riadok (len pri blokoch pod sebou)."""
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        m = re.search(rf"\b(?:{label})\b\s*[:.]?\s*(.*)$", _plain(ln))
        if not m:
            continue
        rest = ln[len(ln) - len(m.group(1)):].strip() if m.group(1) else ""
        if re.search(rf"\b(?:{SUP_LABEL}|{CUS_LABEL})\b", _plain(rest)):       # obe označenia na jednom riadku: bloky vedľa seba, názov sa nedá priradiť
            return None
        cand = rest or next((x.strip() for x in lines[i + 1:i + 3] if x.strip()), "")
        if 3 <= len(cand) <= 80 and not re.match(r"(ico|dic|ic dph|iban|ulica|adresa)\b", _plain(cand)) and re.search(r"[^\W\d]{2}", cand):
            return cand
        return None
    return None


def vat_recap(text: str, total: float | None) -> list[dict]:
    """Rozpis podľa sadzieb DPH z textu dokladu: [{'base', 'rate', 'vat'}]. Berie len riadky, kde základ krát sadzba dáva daň, a len vtedy,
    keď rozpis dáva sumu dokladu; inak nič (návrh potom upozorní, že rozpis sa nepodarilo prečítať). Riadok rekapitulácie (Základ 23 % ...)
    má prednosť pred riadkami položiek; keď sedia so sumou len položky, sčítajú sa podľa sadzby."""
    if total is None:
        return []
    amt = r"(?<![\d,.])(-?\d{1,3}(?:[ \u00a0.]\d{3})*,\d{2}|-?\d+[.,]\d{2})(?![\d,.])"

    def bases(raw: str):            # "5 100,00" môže byť 5 100,00 alebo množstvo 5 a suma 100,00: skúsi sa aj bez úvodných skupín
        yield _num(raw)
        while re.match(r"-?\d{1,3}[ \u00a0.]\d{3}", raw):
            raw = re.sub(r"^-?\d{1,3}[ \u00a0.]", "", raw)
            yield _num(raw)

    recap, items = {}, {}
    for ln in text.splitlines():
        low = _plain(ln)
        box = recap if re.search(r"zaklad|sadzb|rekapitul|spolu|celkom|subtotal|\bvat\b", low) else items
        hit = None
        for r in RATES:
            for rx in (rf"{amt}\s+{r}(?:[.,]0+)?\s*%?\s+{amt}", rf"(?<![\d,.]){r}(?:[.,]0+)?\s*%[^\n\d-]{{0,12}}{amt}\s+(?:eur\s+)?{amt}"):
                for m in re.finditer(rx, ln, re.I):
                    v = _num(m.group(2))
                    b = next((x for x in bases(m.group(1)) if x and v is not None and abs(abs(x) * r / 100 - abs(v)) <= 0.02 + abs(x) * 0.00005 and (x < 0) == (v < 0)), None)
                    if b is not None:
                        hit = (r, b, v)
                        break
                if hit:
                    break
            if hit:
                break
        if not hit:                 # riadok bez dane: základ, sadzba 0 a daň 0,00
            m = re.search(rf"{amt}\s+0(?:[.,]0+)?\s*%?\s+-?0[.,]00(?![\d,.])", ln)
            b = m and next((x for x in reversed(list(bases(m.group(1)))) if x), None)
            if b:
                hit = (0, b, 0.0)
        if hit:
            box[hit[0]] = (box.get(hit[0], (0.0, 0.0))[0] + hit[1], box.get(hit[0], (0.0, 0.0))[1] + hit[2])
    both = {r: (recap.get(r, (0, 0))[0] + items.get(r, (0, 0))[0], recap.get(r, (0, 0))[1] + items.get(r, (0, 0))[1]) for r in {*recap, *items}}
    for box in (recap, items, both):
        if box and abs(sum(b + v for b, v in box.values()) - total) <= 0.05:
            return [{"name": "", "base": round(b, 2), "rate": r, "vat": round(v, 2)} for r, (b, v) in sorted(box.items(), reverse=True)]
    return []


def local_read(pages: list[str], company: dict, own_ibans: set[str] | None = None, other_ibans: set[str] | None = None, side: str | None = None) -> dict | None:
    """Údaje z textovej vrstvy PDF bez modelu. Vracia len to, čo v texte naozaj našiel; None, keď text chýba.
    own_ibans = bankové účty firmy, other_ibans = účty, ktoré preukázateľne patria druhej strane dokladu (adresár, zoznam Finančnej správy).
    side = rozhodnutie účtovníka pri doklade, kde to program nevedel určiť: 'customer' (firma doklad prijala) alebo 'supplier' (vystavila)."""
    text = "\n".join(pages)
    if len(re.sub(r"\s", "", text)) < 40:
        return None
    low = _plain(text)
    head = low[:600]
    if re.search(r"vypis z uctu|vypis c\.|bankovy vypis|account statement", head) and re.search(r"zostatok|stav|balance", low):
        typ = "bank_statement"
    elif re.search(r"\bzmluva\b|\bdohoda o\b|\bdodatok c", head) and not re.search(r"faktura|danovy doklad", head):
        typ = "contract"
    elif re.search(r"zalohova faktura|predfaktura|proforma|pro forma|vyzva na uhradu", low):
        typ = "proforma"
    elif re.search(r"dobropis|opravna faktura|credit note", low):
        typ = "credit_note"
    elif re.search(r"faktura|danovy doklad|invoice", low):
        typ = "invoice"
    elif re.search(r"pokladnicny doklad|ekasa|\bokp\b|\buid\b", low):
        typ = "receipt"
    elif re.search(r"objednavka|cenova ponuka", head):
        typ = "order"
    elif re.search(r"dodaci list", head):
        typ = "delivery_note"
    elif re.search(r"upomienka", head):
        typ = "reminder"
    else:
        typ = "other"
    icos = list(dict.fromkeys(re.findall(r"I[ČC]O\s*[:.]?\s*(\d{2}\s?\d{3}\s?\d{3})\b", text)))
    icos = [re.sub(r"\s", "", x) for x in icos]
    vats = list(dict.fromkeys(re.sub(r"\s", "", x) for x in re.findall(r"I[ČC]\s?DPH\s*[:.]?\s*([A-Z]{2}\s?[0-9A-Z]{8,12})\b", text)))
    dics = list(dict.fromkeys(re.findall(r"DI[ČC]\s*[:.]?\s*(\d{10})\b", text)))
    mine = {k: re.sub(r"\s", "", str(company.get(k) or "")) for k in ("ico", "ic_dph", "dic")}
    role = party_role(text, company, own_ibans, other_ibans) if typ in ("invoice", "credit_note", "receipt", "proforma") else {"role": None}
    if side in ("customer", "supplier") and typ in ("invoice", "credit_note", "receipt", "proforma"):
        role = {"role": side, "why": "určil účtovník"}
    own = role["role"] == "customer" if role["role"] else bool(typ not in ("invoice", "credit_note", "receipt", "proforma") and (
        (mine["ico"] and mine["ico"] in icos) or (mine["ic_dph"] and mine["ic_dph"] in vats) or (mine["dic"] and mine["dic"] in dics) or _same_name(company.get("name"), text)))
    other_ico = [x for x in icos if x != mine["ico"]]
    other_vat = [x for x in vats if x != mine["ic_dph"]]
    other_dic = [x for x in dics if x != mine["dic"]]
    ibans = [re.sub(r"\s", "", x) for x in re.findall(r"\b([A-Z]{2}\d{2}(?:\s?\d{4}){3,7})\b", text)]
    supplier = {"ico": other_ico[0] if other_ico else None, "ic_dph": other_vat[0] if other_vat else None,
                "dic": other_dic[0] if other_dic else None, "iban": next((i for i in ibans if i != re.sub(r"\s", "", company.get("iban") or "")), None)}
    customer = ({"name": company.get("name"), "ico": mine["ico"] or None, "ic_dph": mine["ic_dph"] or None} if own
                else {"ico": other_ico[1], "ic_dph": other_vat[1] if len(other_vat) > 1 else None} if len(other_ico) > 1 and any(mine.values()) else {})
    if role["role"] in ("supplier", "unknown"):       # firma je dodávateľ, alebo sa nedá povedať: druhá strana nie je dodávateľ
        me = {"name": company.get("name"), "ico": mine["ico"] or None, "ic_dph": mine["ic_dph"] or None, "dic": mine["dic"] or None}
        them = {"name": _label_name(text, CUS_LABEL) if role["role"] == "supplier" else None, "ico": supplier["ico"], "ic_dph": supplier["ic_dph"], "dic": supplier["dic"]}
        if them["name"] and _same_name(company.get("name"), them["name"]):
            them["name"] = None
        supplier, customer = (me, them) if role["role"] == "supplier" else ({}, {})
    m = re.search(r"(?:fakt[úu]ra|da[ňn]ov[ýy] doklad|invoice|dobropis)[^\n\d]{0,30}?(?:č\.|číslo|c\.|no\.?|#)?\s*[:.]?\s*([0-9][0-9A-Z/\-]{3,19})", text, re.I)
    vs = re.search(r"(?:VS|variabiln[ýy] symbol)\s*[:.]?\s*(\d{1,10})\b", text, re.I)
    tot = None
    for lab in (r"k [úu]hrade|spolu k [úu]hrade|celkom k [úu]hrade|suma na [úu]hradu|total due|amount due", r"spolu s DPH|celkom s DPH|celkom|spolu"):
        hits = [_num(x) for x in re.findall(rf"(?:{lab})[^\n\d-]{{0,40}}{AMOUNT}", text, re.I)]
        hits = [x for x in hits if x is not None]
        if hits:
            tot = hits[-1]
            break
    d = {"type": typ, "supplier": {k: v for k, v in supplier.items() if v}, "customer": {k: v for k, v in customer.items() if v},
         "number": m.group(1) if m else None, "vs": vs.group(1) if vs else None,
         "date_issue": _date(_after(text, r"d[áa]tum vystavenia|d[áa]tum vyhotovenia|vystaven[ée]|issue date", DATE)),
         "date_tax": _date(_after(text, r"d[áa]tum dodania|d[áa]tum zdaniteľn[ée]ho plnenia|dodanie|duzp", DATE)),
         "date_due": _date(_after(text, r"d[áa]tum splatnosti|splatnos[ťt]|due date", DATE)),
         "total": tot, "currency": "EUR", "lines": vat_recap(text, tot) if role["role"] in ("supplier", "unknown") else [], "confidence": 0.4,
         "summary": next((ln.strip() for ln in text.splitlines() if len(ln.strip()) > 3), "")[:120]}
    ref = re.search(r"(?:k fakt[úu]re|opravuje fakt[úu]ru|p[ôo]vodn[áa] fakt[úu]ra|to invoice)[^\n\d]{0,20}([0-9][0-9A-Z/\-]{3,19})", text, re.I)
    if typ == "credit_note" and ref:        # číslo pôvodnej faktúry: kontrolný výkaz oddiel C a párovanie v saldokonte
        d["ref_number"] = ref.group(1)
    if role["role"] == "unknown":
        d["party"] = {"role": "unknown", "why": role["why"], "other": {k: v for k, v in them.items() if v}}
    elif role["role"] == "supplier":
        d["party"] = {"role": "supplier", "why": role["why"]}
    if role["role"] in ("supplier", "unknown"):
        if d["lines"]:
            d["total_net"], d["vat_total"] = round(sum(x["base"] for x in d["lines"]), 2), round(sum(x["vat"] for x in d["lines"]), 2)
        elif tot is not None:       # rozpis podľa sadzieb sa nenašiel: aspoň základ a daň spolu, ak dávajú sumu dokladu
            amt = r"(-?\d{1,3}(?:[ \u00a0.]\d{3})*,\d{2}|-?\d+[.,]\d{2})"
            net = re.search(r"(?:zaklad spolu|spolu bez dph|suma bez dph|celkom bez dph|zaklad dane|total excl[a-z. ]*|subtotal)\D{0,15}?" + amt, low)
            vat = re.search(r"(?:dph spolu|spolu dph|suma dph|celkom dph|dan spolu|total vat|vat total)\D{0,15}?" + amt, low)
            if net and vat and _num(net.group(1)) is not None and _num(vat.group(1)) is not None and abs(_num(net.group(1)) + _num(vat.group(1)) - tot) <= 0.02:
                d["total_net"], d["vat_total"] = _num(net.group(1)), _num(vat.group(1))
    if typ in ("invoice", "credit_note") and role["role"] == "customer":       # kúpa vozidla: riadok faktúry s jeho názvom dá text dokladu a záznam do evidencie
        from . import cars
        car = cars.item_in(text, [x for x in (tot, d.get("total_net"), *(ln["base"] for ln in d["lines"])) if x])
        if car:
            d["summary"] = car["name"]
            if len(d["lines"]) == 1 and not d["lines"][0].get("name"):
                d["lines"][0]["name"] = car["name"]
            d["records"] = [{"obj": "vehicle", "why": "vozidlo je na riadku faktúry; údaje sú z textu PDF, over ich", "fields": car}]
    return {"documents": [d], "engine": "program (text PDF)"}


# ------------------------------------------------------------------ čítanie modelom
PAYROLL_FIELDS = ("gross", "sick_pay", "meal_allowance", "employee_social", "employee_health", "employer_social", "employer_health",
                  "tax_advance", "tax_withheld", "tax_bonus", "other_deductions", "social_fund", "net")


def office_text(data: bytes, filename: str = "", limit: int = 60000) -> str:
    """Text dokumentu Word (.docx) alebo tabuľky Excel (.xlsx) pre model: odseky a riadky tabuliek, bunky oddelené zvislou čiarou.
    Staré formáty .doc a .xls, prezentácie a OpenDocument sa nečítajú."""
    with limits.heavy:
        return _office_text(data, limit)


def _office_text(data: bytes, limit: int) -> str:
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        names = set(z.namelist())
        limits.office(data)
    except zipfile.BadZipFile:
        raise ReadError("Súbor sa nedá otvoriť") from None
    except ValueError as e:
        raise ReadError(str(e)) from None
    if "word/document.xml" in names:
        from xml.etree import ElementTree as ET
        W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        body = ET.fromstring(z.read("word/document.xml")).find(W + "body")
        para = lambda p: "".join((t.text or "") if t.tag == W + "t" else ("\t" if t.tag == W + "tab" else "\n" if t.tag == W + "br" else "") for t in p.iter()).strip()
        out = []
        for el in body if body is not None else []:
            if el.tag == W + "p":
                out.append(para(el))
            elif el.tag == W + "tbl":
                for row in el.iter(W + "tr"):
                    out.append(" | ".join(" ".join(para(p) for p in c.iter(W + "p")).strip() for c in row.findall(W + "tc")))
        text = "\n".join(x for x in out if x)
    elif "xl/workbook.xml" in names:
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
        out = []
        for ws in wb.worksheets[:8]:
            out.append(f"--- hárok {ws.title} ---")
            for row in ws.iter_rows(max_row=400, values_only=True):
                cells = ["" if v is None else (f"{v:.2f}" if isinstance(v, float) else str(v)) for v in row]
                while cells and not cells[-1]:
                    cells.pop()
                if any(cells):
                    out.append(" | ".join(cells))
        text = "\n".join(out)
    else:
        raise ReadError("Z kancelárskych súborov program číta Word (.docx) a Excel (.xlsx); tento súbor ulož ako PDF")
    if len(text.strip()) < 20:
        raise ReadError("V súbore nie je žiadny text, ktorý by sa dal prečítať")
    return text[:limit]


SYSTEM = ("Si asistent slovenskej účtovnej kancelárie. Z priloženého súboru prepíš údaje dokladov presne tak, ako sú na ňom. "
          "Nič nedopĺňaj z hlavy: čo sa nedá prečítať, daj null a vymenuj v poli unreadable. Odpovedz iba jedným objektom JSON.")
PROMPT = """Súbor môže obsahovať jeden alebo viac dokladov (napr. niekoľko blokov na jednom skene). Pre každý vráť položku v "documents":
{"documents":[{
 "pages":[1],                         // strany súboru, ktoré k dokladu patria
 "type":"invoice|receipt|credit_note|proforma|bank_statement|contract|payroll|order|delivery_note|reminder|other",
 "supplier":{"name":null,"ico":null,"dic":null,"ic_dph":null,"street":null,"city":null,"zip":null,"country":"SK","iban":null},
 "customer":{"name":null,"ico":null,"dic":null,"ic_dph":null,"person":false},   // person=true, ak je odberateľom fyzická osoba bez IČO
 "number":null,"vs":null,"date_issue":"RRRR-MM-DD","date_tax":null,"date_due":null,
 "ref_number":null,                   // len pri dobropise: číslo pôvodnej faktúry, ku ktorej patrí
 "currency":"EUR","total":0.00,"total_net":null,"vat_total":null,
 "lines":[{"name":"","base":0.00,"rate":23,"vat":0.00}],   // base bez DPH; pri bloku súčty podľa sadzieb DPH
 "payment":"cash|card|transfer|unknown","paid":false,
 "statement":null,                    // len pri bankovom výpise: {"iban":"","number":"","date_from":"","date_to":"","opening":0.00,"closing":0.00,"currency":"EUR",
                                      //  "rows":[{"date":"RRRR-MM-DD","amount":-12.50,"name":"protistrana","iban":null,"vs":null,"text":"popis"}]}  amount: príjem kladne, výdavok záporne, všetky riadky
 "payroll":null,                      // len pri mesačnej mzdovej rekapitulácii za celú firmu (súhrn miezd, nie výplatná páska jedného človeka):
                                      //  {"period":"RRRR-MM","employees":0,"gross":0.00,"sick_pay":0.00,"meal_allowance":0.00,"employee_social":0.00,"employee_health":0.00,
                                      //   "employer_social":0.00,"employer_health":0.00,"tax_advance":0.00,"tax_withheld":0.00,"tax_bonus":0.00,"other_deductions":0.00,
                                      //   "social_fund":0.00,"net":0.00}
                                      //  gross = hrubé mzdy bez náhrady príjmu pri PN; sick_pay = náhrada príjmu pri dočasnej PN; meal_allowance = finančný príspevok
                                      //  na stravovanie vyplatený so mzdou; tax_withheld = zrážková daň; tax_bonus = vyplatený daňový bonus; other_deductions = zrážky
                                      //  zo mzdy (exekúcie, sporenie, stravné lístky); net = suma na výplatu. Čo v súhrne nie je, daj 0.
 "parties":[],                        // len pri zmluve: všetky zmluvné strany, tvar {"name":"","role":"prenajímateľ, nájomca, objednávateľ...","ico":null}
 "records":[],                        // návrhy do evidencií, len keď ich doklad naozaj zakladá, inak prázdne pole. Čo na doklade nie je, vynechaj. Tvar: {"obj":"asset","why":"dôvod","fields":{...}}
                                      //  Polia account, category, fuel a kind sú kódy: napíš len jeden kód zo zoznamu, bez vysvetlenia a bez ďalšieho textu. Čísla bez jednotiek.
                                      //  asset (kúpený stroj, prístroj, nábytok, vozidlo, softvér dlhodobej povahy, nie drobný materiál ani tovar na predaj):
                                      //   {"name":"","cost":0.00 cena bez DPH,"date_in":"RRRR-MM-DD deň dodania","account":"022","tax_group":2}
                                      //   account: 022 = hnuteľné veci a vozidlá; 021 = stavby; 013 = softvér. tax_group: odpisová skupina 0 až 6, len ak je zrejmá
                                      //  vehicle (kúpa alebo nájom vozidla, osvedčenie o evidencii, nie tankovanie ani servis):
                                      //   {"plate":"EČV","name":"značka a model","vin":"","category":"M1","first_registration":"RRRR-MM-DD","fuel":"std","ccm":0,"kw":0}
                                      //   category: kategória z dokladu alebo osvedčenia (M1 = osobné auto, N1 = nákladné do 3,5 t, L1e, L3e = motocykle...), vynechaj ju, ak na doklade nie je
                                      //   fuel: std = benzín alebo nafta; el = len elektrina; hyb = hybrid; gas = CNG alebo LNG; h2 = vodík
                                      //  schedule (zmluva alebo doklad, z ktorého plynú splátky, nájomné alebo úver; nie jednorazová zmluva):
                                      //   {"kind":"op_lease","name":"krátky názov predmetu alebo zmluvy","partner":"druhá strana","contract_no":"","vs":"","start_date":"RRRR-MM-DD",
                                      //    "first_due":"RRRR-MM-DD prvá splátka","amount":istina úveru alebo cena predmetu, pri nájme mesačné nájomné bez DPH,"annual_rate":úrok % ročne,"n":počet splátok,"down_payment":0.00,"residual":0.00,"vat_rate":0,"plate":"EČV pri aute"}
                                      //   kind: loan = úver alebo pôžička; fin_lease = finančný lízing; op_lease = nájom alebo operatívny lízing; accrual = časové rozlíšenie
 "summary":"čo je to za doklad a čo je na ňom pre zaúčtovanie dôležité, jedna až tri celé vety",
 "unreadable":[],"confidence":0.0}]}
Pravidlá: sumy ako čísla s bodkou; dátumy RRRR-MM-DD; IČO, DIČ a IČ DPH bez medzier; blok z registračnej pokladnice je "receipt";
zálohová faktúra alebo predfaktúra je "proforma"; doklad, ktorý nie je účtovný (zmluva, objednávka, ponuka, upomienka), nerozpisuj na riadky."""


def model_read(data: bytes, filename: str, company: dict, doc_id: int | None, actor: str, log: list | None = None) -> dict:
    """Prečíta súbor modelom. Vracia {'documents': [...], 'engine': názov}; chyba stroja je EngineError."""
    kind, c = sniff(data, filename), engine.config()
    who = (f"Doklady patria firme: {company.get('name')}, IČO {company.get('ico') or '-'}, DIČ {company.get('dic') or '-'}, "
           f"IČ DPH {company.get('ic_dph') or '-'}.")
    parts: list[dict] = [{"type": "text", "text": who + "\n" + PROMPT}]
    if kind == "pdf":
        if c["engine"] == "openai":
            pages = pdf_pages(data)
            if sum(len(p) for p in pages) >= 200:
                parts.append({"type": "text", "text": "\n".join(f"--- strana {i + 1} ---\n{p}" for i, p in enumerate(pages))})
            else:
                parts += [{"type": "image", "data": im, "mime": "image/jpeg", "name": f"{filename} s. {i + 1}"} for i, im in enumerate(pdf_images(data))]
        else:
            parts.append({"type": "pdf", "data": data, "name": filename})
    elif kind in ("image", "heic"):
        parts.append({"type": "image", "data": image_jpeg(data, kind == "heic"), "mime": "image/jpeg", "name": filename})
    elif kind == "office":
        parts.append({"type": "text", "text": f"--- obsah súboru {filename} (text a tabuľky) ---\n" + office_text(data, filename)})
    else:
        raise ReadError("Tento druh súboru model nečíta")
    out = engine.ask("read", SYSTEM, parts, key_=engine.digest(data), company_id=company["id"], doc_id=doc_id, actor=actor, log=log)
    docs = out.get("documents") if isinstance(out, dict) else None
    if not isinstance(docs, list) or not docs:
        raise engine.EngineError("Model nevrátil žiadny doklad")
    return {"documents": [d for d in docs if isinstance(d, dict)], "engine": c["model"] or c["engine"]}


# ------------------------------------------------------------------ triedenie
def _plain(s: str | None) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFD", (s or "").lower()) if unicodedata.category(ch) != "Mn")


def _core(name: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", _plain(LEGAL.sub(" ", name or ""))).strip()


def same_party_name(a: str | None, b: str | None) -> bool:
    """Ten istý subjekt podľa názvu bez právnej formy a diakritiky: zhodné jadro, alebo jedno je začiatkom druhého (aspoň dve slová)."""
    a, b = _core(a), _core(b)
    if not a or not b:
        return False
    short, long_ = sorted((a, b), key=len)
    return a == b or (len(short.split()) >= 2 and (long_ + " ").startswith(short + " "))


def _same_name(a: str | None, b: str | None) -> bool:
    a, b = _core(a), _core(b)
    return bool(a) and len(a) >= 4 and (a == b or f" {a} " in f" {b} ")


def _id(x) -> str:
    return re.sub(r"[\s.\-]", "", str(x or "")).upper()


def is_party(company: dict, p: dict | None) -> bool:
    """Je strana na doklade táto firma? Stačí zhoda IČO, DIČ alebo IČ DPH; názov rozhoduje len vtedy, keď identifikátory chýbajú."""
    if not p:
        return False
    ids = [(k, _id(p.get(k)), _id(company.get(k))) for k in ("ico", "ic_dph", "dic")]
    if any(a and b and a == b for _, a, b in ids):
        return True
    if any(a and b and a != b for _, a, b in ids):
        return False
    return _same_name(company.get("name"), p.get("name"))


def _is_person(company: dict, p: dict) -> bool:
    if p.get("person"):
        return True
    name = (p.get("name") or "").strip()
    if not name or p.get("ico") or p.get("ic_dph") or LEGAL.search(name):
        return False
    words = [w for w in re.split(r"\s+", re.sub(r"\b(ing|mgr|bc|judr|mudr|phd|doc|prof|rndr|phdr|mba)\.?,?\b", "", name, flags=re.I)) if w.strip(".,")]
    return 2 <= len(words) <= 3 and all(w[:1].isupper() for w in words)


def _f(x) -> float | None:
    try:
        return round(float(str(x).replace(",", ".").replace(" ", "")), 2) if x not in (None, "") else None
    except ValueError:
        return None


def _iso(x) -> str | None:
    try:
        return dt.date.fromisoformat(str(x)[:10]).isoformat() if x else None
    except ValueError:
        return None


def cut(text: str, limit: int) -> str:
    """Dlhý text sa skráti na konci slova a skrátenie je vidieť; uprostred vety bez znaku nekončí nikdy."""
    text = str(text or "").strip()
    return text if len(text) <= limit else text[:limit - 2].rsplit(None, 1)[0] + " …"


def party_of(x) -> dict | None:
    """Zmluvná strana z odpovede modelu: objekt s názvom, úlohou a IČO, alebo len text („Stavby Vzor, s. r. o., IČO: 99000051“)."""
    if isinstance(x, dict):
        get = lambda *ks: next((str(x[k]).strip() for k in ks if x.get(k) not in (None, "", False)), "")
        p = {"name": cut(get("name", "názov", "nazov", "meno"), 160), "role": cut(get("role", "rola", "úloha", "type", "typ"), 60), **{k: _id(x.get(k)) for k in ("ico", "dic", "ic_dph")}}
    else:
        text = " ".join(str(x or "").split())
        ico = re.search(r"I[ČC]O\s*[:.]?\s*(\d{2}\s?\d{3}\s?\d{3})\b", text)
        p = {"name": cut(re.sub(r"[\s,;(]*I[ČC]O\s*[:.]?\s*\d{2}\s?\d{3}\s?\d{3}\)?", "", text), 160), "ico": _id(ico.group(1)) if ico else ""}
    p = {k: v for k, v in p.items() if v}
    return p if p.get("name") or p.get("ico") else None


def party_text(p: dict) -> str:
    more = ", ".join(x for x in (p.get("role"), f"IČO {p['ico']}" if p.get("ico") else None) if x)
    return (p.get("name") or "strana bez názvu") + (f" ({more})" if more else "")


def foreign_contract(company: dict, d: dict, text: str = "") -> bool:
    """Zmluva, v ktorej firma nie je stranou: v texte zmluvy nie je jej IČO, DIČ, IČ DPH ani názov; bez textu (sken) sú prečítané aspoň dve strany
    a žiadna z nich to nie je. Keď sa to povedať nedá, zmluva cudzia nie je."""
    if d.get("type") != "contract":
        return False
    sides = [p for p in (*(d.get("parties") or []), d.get("supplier"), d.get("customer")) if p]
    if any(is_party(company, p) for p in sides):
        return False
    flat = re.sub(r"[\s.\-]", "", text).upper()
    if len(flat) >= 200:
        return not any(_id(company.get(k)) and _id(company.get(k)) in flat for k in ("ico", "dic", "ic_dph")) and not _same_name(company.get("name"), " ".join(text.split()))
    return len({_core(p.get("name")) or p.get("ico") for p in sides}) >= 2


def clean(d: dict) -> dict:
    """Odpoveď modelu v tvare, s ktorým program počíta: známy druh, čísla ako čísla, dátumy ako dátumy, identifikátory bez medzier."""
    typ = d.get("type") if d.get("type") in TYPES else "other"
    party = lambda p: {k: (_id(v) if k in ("ico", "dic", "ic_dph", "iban") else (bool(v) if k == "person" else str(v).strip()))
                       for k, v in (p or {}).items() if v not in (None, "", False) and k in ("name", "ico", "dic", "ic_dph", "street", "city", "zip", "country", "iban", "person")}
    lines = []
    for ln in d.get("lines") or []:
        if isinstance(ln, dict) and _f(ln.get("base")) is not None:
            lines.append({"name": str(ln.get("name") or "").strip()[:200], "base": _f(ln.get("base")), "rate": _f(ln.get("rate")) or 0, "vat": _f(ln.get("vat"))})
    out = {"type": typ, "pages": [int(p) for p in d.get("pages") or [] if str(p).isdigit()], "supplier": party(d.get("supplier")), "customer": party(d.get("customer")),
           "number": str(d["number"]).strip()[:40] if d.get("number") else None, "vs": re.sub(r"\D", "", str(d.get("vs") or ""))[:10] or None,
           "date_issue": _iso(d.get("date_issue")), "date_tax": _iso(d.get("date_tax")), "date_due": _iso(d.get("date_due")),
           "currency": (str(d.get("currency") or "EUR").upper()[:3]), "total": _f(d.get("total")), "total_net": _f(d.get("total_net")),
           "vat_total": _f(d.get("vat_total")), "lines": lines, "payment": d.get("payment") if d.get("payment") in ("cash", "card", "transfer") else "unknown",
           "paid": bool(d.get("paid")), "parties": [p for p in map(party_of, d.get("parties") or []) if p][:6] if isinstance(d.get("parties"), list) else [], "summary": cut(str(d.get("summary") or ""), 1500),
           "unreadable": [str(x)[:40] for x in d.get("unreadable") or []][:12],
           "confidence": max(0.0, min(1.0, _f(d.get("confidence")) or 0.0))}
    if d.get("records"):
        from . import suggest
        off: list = []
        out["records"] = suggest.clean(d["records"], off)
        if off:                 # čo sa z návrhu do evidencií nedalo použiť a prečo: vidí to účtovník pri doklade (suggest.trace)
            out["records_off"] = off
    if typ == "credit_note" and d.get("ref_number"):
        out["ref_number"] = str(d["ref_number"]).strip()[:40]
    pay = d.get("payroll")
    if typ == "payroll" and isinstance(pay, dict) and re.fullmatch(r"\d{4}-\d{2}", str(pay.get("period") or "")):
        out["payroll"] = {"period": pay["period"], "employees": int(_f(pay.get("employees")) or 0),
                          **{k: round(abs(_f(pay.get(k)) or 0.0), 2) for k in PAYROLL_FIELDS}}
    st = d.get("statement")
    if typ == "bank_statement" and isinstance(st, dict):
        rows = []
        for r in st.get("rows") or []:
            if isinstance(r, dict) and _iso(r.get("date")) and _f(r.get("amount")):
                rows.append({"date": _iso(r["date"]), "amount": _f(r["amount"]), "name": str(r.get("name") or "").strip() or None,
                             "iban": _id(r.get("iban")) or None, "vs": re.sub(r"\D", "", str(r.get("vs") or ""))[:10] or None,
                             "text": str(r.get("text") or "").strip()[:200]})
        out["statement"] = {"iban": _id(st.get("iban")) or None, "number": str(st.get("number") or "").strip() or None,
                            "opening": _f(st.get("opening")), "closing": _f(st.get("closing")),
                            "currency": str(st.get("currency") or "EUR").upper()[:3], "entries": rows, "rows_read": len(st.get("rows") or [])}
    return out


UNSURE = ("Nedá sa spoľahlivo určiť, či túto faktúru firma vystavila alebo prijala ({0}). Náklad sa z nej preto nenavrhol. "
          "Rozhodni tlačidlom: Je to prijatá faktúra, alebo Zaevidovať ako vystavenú.")
UNSURE_ADVANCE = ("Nedá sa spoľahlivo určiť, či túto zálohovú faktúru firma vystavila alebo prijala ({0}). Ako prijatú ju zaeviduj len vtedy, "
                  "keď ju firma naozaj dostala od dodávateľa.")


def not_ours(company: dict, read: dict) -> bool:
    """Prečítaná faktúra, na ktorej firma nie je ani dodávateľ, ani odberateľ (iná firma, súkromná osoba): vystavená ani prijatá faktúra z nej nebude."""
    sup, cus = read.get("supplier") or {}, read.get("customer") or {}
    return bool(cus) and (read.get("party") or {}).get("role") != "unknown" and not is_party(company, sup) and not is_party(company, cus)


def triage(company: dict, d: dict) -> dict:
    """Čo s prečítaným dokladom. Vracia {'decision': book|issue|ask|skip|statement|payroll, 'reason': text pre účtovníka, 'flags': [upozornenia]}.
    issue = faktúra alebo dobropis, ktorý firma vystavila mimo programu: ide do návrhu vystavenej faktúry (311 / 60x, 343), nikdy do nákladu."""
    typ, flags = d["type"], []
    name = TYPES[typ]
    sup, cus = d.get("supplier") or {}, d.get("customer") or {}
    if typ == "bank_statement":
        st = d.get("statement")
        if not st or not st["entries"]:
            return {"decision": "ask", "reason": "Bankový výpis v PDF: riadky sa nepodarilo prečítať (program bez modelu výpisy z PDF nečíta). "
                                                 "Nahraj výpis vo formáte camt.053 (XML) alebo ho zapíš ručne.", "flags": flags}
        if st["rows_read"] != len(st["entries"]):
            return {"decision": "ask", "reason": "Bankový výpis: niektoré riadky nemajú dátum alebo sumu, čítanie je neúplné. Nahraj výpis vo formáte camt.053 (XML).", "flags": flags}
        if st["opening"] is not None and st["closing"] is not None:
            diff = round(st["opening"] + sum(r["amount"] for r in st["entries"]) - st["closing"], 2)
            if abs(diff) > 0.01:
                return {"decision": "ask", "reason": f"Bankový výpis: začiatočný stav a pohyby nedávajú konečný stav (rozdiel {diff:.2f}), čítanie je neúplné. "
                                                     "Nahraj výpis vo formáte camt.053 (XML).", "flags": flags}
        else:
            flags.append("výpis nemá začiatočný a konečný stav - úplnosť riadkov sa nedá overiť")
        own = _id(company.get("iban"))
        if st["iban"] and own and st["iban"] != own:
            flags.append(f"účet výpisu {st['iban']} nie je hlavný účet firmy - over, či je medzi bankovými účtami")
        return {"decision": "statement", "reason": "", "flags": flags}
    if typ == "payroll" and d.get("payroll") and d["payroll"]["gross"] > 0:
        return {"decision": "payroll", "reason": "", "flags": flags}
    if typ == "proforma" and (d.get("party") or {}).get("role") == "unknown":
        return {"decision": "ask", "reason": UNSURE_ADVANCE.format(d["party"].get("why") or "údaje strán sa nedajú priradiť"), "flags": flags}
    if typ == "proforma" and is_party(company, sup) and not is_party(company, cus):
        return {"decision": "ask", "reason": "Zálohovú faktúru vystavila táto firma (je na nej ako dodávateľ). Neeviduje sa ako prijatá: vystavené zálohové faktúry sú vo Faktúrach, "
                                             "prijatá platba sa zaúčtuje z banky.", "flags": flags}
    if typ not in BOOKABLE:
        extra = {"contract": (" Firma v nej nie je zmluvnou stranou - over, či k nej patrí; do evidencie zmlúv sa nenavrhuje." if d.get("foreign") else " Ak zakladá splátky alebo nájom, zadaj ju v Zmluvách.")
                             + (f" Zmluvné strany: {' / '.join(party_text(p) for p in d['parties'])}." if d.get("parties") else ""),
                 "proforma": " Úhrada sa zaúčtuje z banky ako preddavok; faktúra príde po úhrade.",
                 "payroll": " Z mesačnej mzdovej rekapitulácie za firmu vie program navrhnúť mzdový doklad; výplatnú pásku jedného zamestnanca ani "
                            "prehľad bez hrubých miezd nezaúčtuje. Mzdy z MRP sa dajú načítať aj exportom do PÚ."}.get(typ, "")
        return {"decision": "ask" if typ == "proforma" else "skip", "reason": f"{name[:1].upper() + name[1:]} - neúčtuje sa ako faktúra.{extra}", "flags": flags}
    if (d.get("party") or {}).get("role") == "unknown":
        return {"decision": "ask", "reason": UNSURE.format(d["party"].get("why") or "údaje strán sa nedajú priradiť"), "flags": flags}
    if is_party(company, sup):
        if is_party(company, cus):
            return {"decision": "ask", "reason": "Firma je na doklade ako dodávateľ aj ako odberateľ - over ho a zapíš ručne.", "flags": flags}
        if typ == "receipt":
            return {"decision": "ask", "reason": "Blok vystavila táto firma (je na ňom ako dodávateľ) - nie je to jej náklad. Tržby z pokladnice sa účtujú z uzávierok eKasa.", "flags": flags}
        if d.get("total") is None:
            return {"decision": "ask", "reason": "Doklad vystavila táto firma (je na ňom ako dodávateľ), sumu sa nepodarilo prečítať. "
                                                 "Zaeviduj ho tlačidlom Zaevidovať ako vystavenú a sumu doplň.", "flags": flags}
        if not d.get("date_issue"):
            flags.append("dátum dokladu sa nepodarilo prečítať - doplnený dnešný")
        if d.get("total_net") is not None and d.get("vat_total") is not None and abs(d["total_net"] + d["vat_total"] - d["total"]) > 0.02:
            flags.append("základ a DPH nedávajú sumu dokladu")
        if d.get("unreadable"):
            flags.append("nečitateľné: " + ", ".join(d["unreadable"]))
        return {"decision": "issue", "reason": "", "flags": flags}
    if is_party(company, cus):
        pass
    elif not cus:
        if typ == "receipt":
            flags.append("blok bez odberateľa")
        else:
            return {"decision": "ask", "reason": "Na doklade sa nenašiel odberateľ - over, či patrí firme.", "flags": flags}
    elif _is_person(company, cus):
        who = cus.get("name") or "fyzickú osobu"
        return {"decision": "ask", "reason": f"Doklad je vystavený na meno {who}, nie na firmu. Ak ide o výdavok z pracovnej cesty, patrí do vyúčtovania "
                                             "cestovných náhrad; ako faktúra firmy sa neúčtuje.", "flags": flags}
    else:
        who = " ".join(x for x in (cus.get("name"), f"(IČO {cus['ico']})" if cus.get("ico") else None) if x) or "inú osobu"
        return {"decision": "skip", "reason": f"Doklad je vystavený na inú osobu: {who}. Do účtovníctva tejto firmy nepatrí.", "flags": flags}
    if d.get("total") is None:
        return {"decision": "ask", "reason": "Na doklade sa nepodarilo prečítať sumu.", "flags": flags}
    if not d.get("date_issue"):
        flags.append("dátum dokladu sa nepodarilo prečítať - doplnený dnešný")
    if d.get("total_net") is not None and d.get("vat_total") is not None and abs(d["total_net"] + d["vat_total"] - d["total"]) > 0.02:
        flags.append("základ a DPH nedávajú sumu dokladu")
    if d["lines"] and d.get("total_net") is not None and abs(sum(ln["base"] for ln in d["lines"]) - d["total_net"]) > 0.02:
        flags.append("riadky nedávajú základ dokladu")
    if d.get("unreadable"):
        flags.append("nečitateľné: " + ", ".join(d["unreadable"]))
    if not sup.get("name") and not sup.get("ico") and not sup.get("ic_dph"):
        flags.append("dodávateľ sa nepodarilo prečítať")
    return {"decision": "book", "reason": "", "flags": flags}


def zero_hint(text: str) -> str | None:
    """Dôvod, prečo je vystavená faktúra platiteľa bez dane, podľa textu dokladu: 'AE' prenesenie daňovej povinnosti, 'E' oslobodené, 'G' vývoz.
    Len nápoveď pre návrh kódu DPH (ai._vat_code); keď text nič nehovorí, návrh ostane bez kódu a upozorní na to."""
    low = _plain(text)
    if re.search(r"prenesen\w* danovej povinnosti|prenos\w* danovej povinnosti|reverse charge|§\s*69 ods\.?\s*12", low):
        return "AE"
    if re.search(r"vyvoz tovaru|§\s*47\b", low):
        return "G"
    if re.search(r"oslobod\w+ od dane|vat exempt|exempt from vat", low):
        return "E"
    return None


def _side(company: dict, d: dict) -> str | None:
    return "supplier" if is_party(company, d.get("supplier")) else "customer" if is_party(company, d.get("customer")) else None


def read(data: bytes, filename: str, company: dict, doc_id: int | None = None, actor: str = "ai", use_model: bool | None = None,
         accounts=None, side: str | None = None) -> dict:
    """Prečíta jeden súbor (nie archív): {'documents': [{...údaje, 'triage': {...}}], 'engine', 'error', 'log'}. Do databázy nič nepíše;
    záznamy o odoslaní modelu vracia v 'log' a zapíše ich ten, kto výsledok ukladá.
    accounts(zoznam IBAN z dokladu) -> (účty firmy, účty druhej strany): podklad na určenie, kto doklad vystavil. side = rozhodnutie účtovníka
    ('customer' = firma doklad prijala, 'supplier' = vystavila) pri doklade, kde to program nevedel určiť.
    Faktúra s textovou vrstvou, ktorú model prečítal ako prijatú, sa ešte porovná s označeniami Dodávateľ / Odberateľ v texte: keď text hovorí,
    že ju firma vystavila, doklad ostane v schránke s otázkou (náklad z vlastnej faktúry sa nesmie navrhnúť ani omylom modelu)."""
    kind, log = sniff(data, filename), []
    if kind not in ("pdf", "image", "heic", "office"):
        return {"documents": [], "engine": None, "error": None, "log": log}
    use_model = engine.allowed(company) if use_model is None else use_model
    if kind == "office" and not use_model:         # Word a Excel číta len model; bez neho doklad čaká v schránke s vysvetlením
        return {"documents": [], "engine": None, "error": "Súbory Word a Excel číta len model - zapni čítanie dokladov pri firme, alebo doklad ulož ako PDF", "log": log}
    res, err = None, None
    if use_model:
        try:
            res = model_read(data, filename, company, doc_id, actor, log)
        except (engine.EngineError, ReadError) as e:
            err = str(e)
    pages, own, other = None, set(), set()
    if kind == "pdf":
        try:
            pages = pdf_pages(data)
        except ReadError as e:
            if res is None:
                err = err or str(e)
        if pages and accounts:
            own, other = accounts(ibans_in("\n".join(pages)))
    by_model = res is not None
    if res is None and pages is not None:
        res = local_read(pages, company, own, other, side)
    if res is None:
        return {"documents": [], "engine": None, "error": err, "log": log}
    docs = []
    for raw in res["documents"]:
        d = clean(raw)
        if isinstance(raw.get("party"), dict):
            d["party"] = raw["party"]
        if d["type"] == "contract":
            mine = [pages[p - 1] for p in d["pages"] if 1 <= p <= len(pages)] if pages and len(res["documents"]) > 1 else pages
            if foreign_contract(company, d, "\n".join(mine or [])):
                d["foreign"] = True
        d["triage"] = triage(company, d)
        docs.append(d)
    if by_model and pages:
        for i, d in enumerate(docs):
            if d["type"] not in ("invoice", "credit_note", "receipt", "proforma"):
                continue
            part = [pages[p - 1] for p in d["pages"] if 1 <= p <= len(pages)] if len(docs) > 1 else pages
            text = "\n".join(part)
            if len(re.sub(r"\s", "", text)) < 40:
                continue
            seen, said = party_role(text, company, own, other)["role"], _side(company, d)
            if side in ("customer", "supplier"):
                if said and said != side and len(docs) == 1:        # účtovník rozhodol inak, než čítal model: údaje z textu s jeho rozhodnutím
                    loc = local_read(pages, company, own, other, side)
                    if loc:
                        docs[i] = d = clean(loc["documents"][0])
                        d["party"] = loc["documents"][0].get("party") or {"role": side, "why": "určil účtovník"}
                        d["triage"] = triage(company, d)
                        res = {**res, "engine": loc["engine"]}
                continue
            if (said == "customer" and seen == "supplier") or (said == "supplier" and seen == "customer"):
                d["party"] = {"role": "unknown", "why": "model a označenia Dodávateľ / Odberateľ v texte dokladu sa nezhodli",
                              "other": {k: v for k, v in ((d.get("supplier") if said == "customer" else d.get("customer")) or {}).items() if k in ("name", "ico", "ic_dph", "dic") and v}}
                d["triage"] = triage(company, d)
    if pages:
        for d in docs:
            if d["triage"]["decision"] == "issue" or (d.get("party") or {}).get("role") == "unknown":
                part = [pages[p - 1] for p in d["pages"] if 1 <= p <= len(pages)] if len(docs) > 1 else pages
                d["zero_hint"] = zero_hint("\n".join(part))
    return {"documents": docs, "engine": res["engine"], "error": err, "log": log}
