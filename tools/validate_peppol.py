"""Kontrola Peppol XML proti UBL 2.1 XSD, pravidlám EN 16931 (CEN) a Peppol BIS Billing 3.0 vrátane slovenských pravidiel SK-R.

Pravidlá nie sú súčasťou aplikácie. Stiahni si:
  - skompilované pravidlá OpenPeppol (CEN-EN16931-UBL.xslt, PEPPOL-EN16931-UBL.xslt), napr. z github.com/phax/phive-rules,
    priečinok phive-rules-peppol/src/main/resources/external/schematron/openpeppol/<vydanie>/xslt
  - UBL 2.1 XSD z https://docs.oasis-open.org/ubl/os-UBL-2.1/UBL-2.1.zip (priečinok xsd)
a nainštaluj: pip install saxonche lxml

Použitie:  python tools/validate_peppol.py --rules <priečinok xslt> --xsd <priečinok xsd> faktura1.xml faktura2.xml
Návratový kód 1, ak niektorý súbor porušuje pravidlo s úrovňou fatal alebo schému.
"""
import argparse
import sys
from pathlib import Path

SVRL = {"s": "http://purl.oclc.org/dsdl/svrl"}


def run(files: list[str], rules: Path, xsd: Path) -> bool:
    from lxml import etree
    from saxonche import PySaxonProcessor
    ok = True
    with PySaxonProcessor(license=False) as proc:
        xp = proc.new_xslt30_processor()
        sheets = {n: xp.compile_stylesheet(stylesheet_file=str(rules / n)) for n in ("CEN-EN16931-UBL.xslt", "PEPPOL-EN16931-UBL.xslt")}
        for f in files:
            doc = etree.parse(f)
            root = etree.QName(doc.getroot()).localname
            schema = etree.XMLSchema(etree.parse(str(xsd / "maindoc" / f"UBL-{root}-2.1.xsd")))
            found = [] if schema.validate(doc) else [("XSD", "fatal", str(e.message)[:220]) for e in schema.error_log][:8]
            for name, sheet in sheets.items():
                out = etree.fromstring(sheet.transform_to_string(source_file=f).encode())
                for fa in out.findall(".//s:failed-assert", SVRL):
                    found.append((name.split("-")[0], fa.get("flag"), " ".join((fa.findtext("s:text", namespaces=SVRL) or "").split())[:260]))
            fatal = [x for x in found if x[1] == "fatal"]
            print(f"{Path(f).name} ({root}): {'CHYBY' if fatal else 'v poriadku'}" + (f", upozornenia: {len(found) - len(fatal)}" if len(found) > len(fatal) else ""))
            for x in found:
                print("   ", *x)
            ok = ok and not fatal
    return ok


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rules", required=True, type=Path)
    ap.add_argument("--xsd", required=True, type=Path)
    ap.add_argument("files", nargs="+")
    a = ap.parse_args()
    sys.exit(0 if run(a.files, a.rules, a.xsd) else 1)
