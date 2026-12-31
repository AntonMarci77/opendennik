"""Stropy na cudzie súbory: čo sa nahrá alebo príde poštou, sa pred rozbalením a rozborom zmeria.

Malý súbor sa po rozbalení môže zväčšiť tisíckrát (tabuľka, dokument, archív, obrázok) a zabrať pamäť celého servera. Preto:
  office / xml  spočítajú veľkosť a počet značiek rozbaleného XML ešte pred knižnicou, ktorá ho načíta celý do pamäte,
  heavy         najviac dva náročné rozbory naraz v celom programe,
  run           spustí rozbaľovač archívu a zastaví ho, len čo výstup prekročí strop."""
from __future__ import annotations

import io
import os
import re
import subprocess
import threading
import time
import zipfile

OFFICE_BYTES, OFFICE_UNITS = 60 * 2 ** 20, 5_000_000        # rozbalené XML dokumentu Word alebo Excel; jednotka = značka alebo atribút
XML_UNITS = 3_000_000                                       # samostatné XML (e-faktúra, camt.053); výpis s 5 000 pohybmi má asi 1 milión
PIXELS, PIXELS_JPEG = 60_000_000, 250_000_000               # sken A3 pri 400 DPI má 31 miliónov; JPEG sa dekóduje rovno zmenšený
heavy = threading.BoundedSemaphore(2)

BIG_OFFICE = "Dokument je po rozbalení priveľký - ulož ho ako PDF alebo rozdeľ na menšie súbory"
BIG_XML = "Súbor XML má priveľa položiek - rozdeľ ho na menšie súbory"
BIG_IMAGE = "Obrázok má priveľké rozmery - zmenši ho alebo ulož ako JPG"


def _units(chunk: bytes) -> int:
    return chunk.count(b"<") + chunk.count(b"=")


def xml(data: bytes) -> None:
    if _units(data) > XML_UNITS:
        raise ValueError(BIG_XML)


def office(data: bytes) -> None:
    """Word alebo Excel: skutočná (nie deklarovaná) veľkosť a počet značiek všetkých častí XML. Číta po kúskoch, pamäť nerastie."""
    size = units = 0
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for i in z.infolist():
            if not i.filename.lower().endswith((".xml", ".rels", ".vml")):
                continue
            with z.open(i) as f:
                while chunk := f.read(2 ** 20):
                    size += len(chunk)
                    units += _units(chunk)
                    if size > OFFICE_BYTES or units > OFFICE_UNITS:
                        raise ValueError(BIG_OFFICE)


def sheets(data: bytes) -> set[str]:
    """Názvy hárkov zošita bez načítania tabuľky (na rozpoznanie exportu eKasa)."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z, z.open("xl/workbook.xml") as f:
            text = f.read(2 ** 20).decode("utf8", "replace")
    except (KeyError, OSError, RuntimeError, zipfile.BadZipFile, ValueError):
        return set()
    return set(re.findall(r"<(?:\w+:)?sheet\b[^>]*?\bname=[\"']([^\"']*)", text))


def _written(folder: str) -> int:
    n = 0
    for root, _, files in os.walk(folder):
        for f in files:
            try:
                n += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return n


def run(cmd: list[str], folder: str, max_bytes: int, seconds: float = 60) -> int | None:
    """Spustí rozbaľovač a každých 50 ms zmeria, čo zapísal do folder. Nad strop alebo po čase ho ukončí a vyhodí OverflowError.
    Vráti návratový kód, None keď sa program nedá spustiť."""
    try:
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return None
    end = time.monotonic() + seconds
    try:
        while True:
            try:
                code = p.wait(timeout=0.05)
            except subprocess.TimeoutExpired:
                code = None
            if _written(folder) > max_bytes or (code is None and time.monotonic() > end):
                raise OverflowError
            if code is not None:
                return code
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
