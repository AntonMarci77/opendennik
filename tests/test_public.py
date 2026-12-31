"""Kontrola, že v repozitári nie sú skutočné údaje: každé číslo v tvare IČO, DIČ a IBAN, e-mailová adresa, IP adresa a cesta k domovskému
priečinku musí byť zo zoznamu vymyslených alebo verejných hodnôt nižšie. Test nehovorí, čo hľadá: hlási len súbor a riadok."""
import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parent.parent
TEXT = {".py", ".js", ".css", ".html", ".md", ".txt", ".json", ".xml", ".xsd", ".yml", ".sh", ".bat", ".lock", ".example", ".service", ".csv", ".svg", ""}
INVENTED = r"99\d{6}|9900\d{4}|2099\d{6}|2999\d{6}|(\d)\1{7}|(\d)\2{9}"
NUMBERS = set("""00000001 01234567 10000000 10000003 1100002027 1100112026 1100412027 1100422027 1100432026 1100432027 1100442026 1100442027 11112026
    11112222 12345678 13572468 1700072026 1700112026 1700992026 2012345678 2020000000 2020000001 2020000002 2020000010 2020000011 2020000012 2020000021
    2020000032 2020000043 2020000098 2020000099 2020000765 2020000776 2020111111 2020111222 2020111223 2020111333 2020123456 2020707070 2020888003
    2020888009 2020888888 2020999000 2020999001 2020999002 2020999003 2020999991 2020999999 2021000001 2021000002 2021000006 2021000077 2021000078
    2021000088 20260077 20260158 20260471 2026110045 2026120045 2026120099 2026129001 2026129002 20267001 20267002 20267009 2029999999 2099000771
    2099000772 2099000773 2099000881 2120000001 2120000002 2120000003 2120000077 2120000088 2120000099 2121999001 24122026 26450012 2901000001 2901000002
    2901000003 2901000009 2901000077 2901000100 2901000101 2902000000 29990001 29990002 29990009 30000101 30000201 30122026 31313131 31536000 33334444
    36123456 44445555 44556671 44556677 50000001 50000002 51000001 51000002 51000006 51000077 51000078 51000088 53999001 55550001 55550002 55550003
    55667781 55667788 55667792 55667799 66554433 66666667 70707070 70707071 77665544 8000000007 8000000008 8001011234 80808001 80808002 80808003 87654321
    88112026 88122026 8813202612 90000001 90000002 90000003 90000004 90000005 90000006 90000007 90000008 90000009 90000010 90000011 90000012 90000013
    90000014 90000015 90909000 90909001 99000771 99000772 99000773 99000774 99000881 99000883 99000884""".split())
IBANS = set("""AT611904300234573201 LT601010012345678901 SK0000000000000000000000 SK1009000000005000000061 SK1209000000005000000091
    SK1502000000001000000031 SK2111000000002900009999 SK2309000000005000000001 SK2309000000005000000777 SK3112000000198742637541 SK3311000000002900000092
    SK4511000000002900008888 SK5111000000002600000002 SK5402000000001000000881 SK5475000000004000000005 SK5511000000002600000078 SK6402000000001000000031
    SK6709000000005100000777 SK6807200002891987426353 SK6809000000005100000777 SK7702000000001000000081 SK8002000000001000000801 SK8381805002408000000007
    SK8975000000000012345671 SK8975000000000012345671BIC SK9702000000001000000010""".split())
MAIL = r"(.*\.)?example\.(com|sk|org|cz)|[\w-]+\.test"
NETS = ('127.', '0.0.0.0', '10.', '192.168.', '203.0.113.')


def _files():
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True)
    names = [n for n in out.stdout.decode("utf8").split("\0") if n] if out.returncode == 0 else []
    return [ROOT / n for n in names] or [p for p in ROOT.rglob("*") if p.is_file() and not {".git", "__pycache__", "data", ".venv"} & set(p.relative_to(ROOT).parts[:1])]


def problems(text: str):
    """Čísla riadkov, na ktorých je hodnota mimo zoznamu."""
    for n, line in enumerate(text.split("\n"), 1):
        bad = [x for x in re.findall(r"(?<![\w.,-])(\d{8}|\d{10})(?![\w,]|\.\d)", line) if x not in NUMBERS and not re.fullmatch(INVENTED, x) and not re.fullmatch(r"(19|20)\d\d(0\d|1[0-2])([0-2]\d|3[01])", x)]
        bad += [x for x in re.findall(r"(?<!\w)SK(\d{10})(?!\d)", line) if x not in NUMBERS and not re.fullmatch(INVENTED, x)]
        bad += [x for x in re.findall(r"(?<!\w)([A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,3})?)(?!\w)", line) if x[:2].isalpha() and sum(c.isdigit() for c in x) > 12 and x.replace(" ", "") not in IBANS]
        bad += [x for x in re.findall(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)", line) if not re.fullmatch(MAIL, x.lower())]
        bad += [x for x in re.findall(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])", line) if all(int(p) < 256 for p in x.split(".")) and not x.startswith(NETS)]
        bad += re.findall(r"(?i)c:\\\\?users\\\\?(?!iny\b|meno\b|name\b|%)\w+|/home/(?!user\b)\w+/", line)
        bad += re.findall(r"-----BEGIN [A-Z ]*PRIVATE KEY|sk-ant-\w{8}|gh[pousr]_\w{20}|AKIA[0-9A-Z]{16}|ipk_[A-Za-z0-9]{20}", line)
        if bad:
            yield n


def test_only_invented_data():
    found = []
    for p in _files():
        if p.suffix.lower() in TEXT and p.is_file():
            found += [f"{p.relative_to(ROOT)}:{n}" for n in problems(p.read_text(encoding="utf8", errors="replace"))]
    assert not found, "hodnota mimo zoznamu vymyslených údajov: " + ", ".join(found[:40])


def test_no_documents_outside_the_sample():
    """Dokumenty a obrázky smú byť len tam, kde sú ukážkové súbory, tlačivá, písma a obrázky do návodu."""
    ok = ("sample/", "app/data/forms/", "docs/img/")
    extra = [str(p.relative_to(ROOT)) for p in _files() if p.suffix.lower() in {".pdf", ".png", ".jpg", ".jpeg", ".docx", ".xlsx", ".zip", ".sqlite", ".db", ".pfx", ".pem", ".key"}
             and not p.relative_to(ROOT).as_posix().startswith(ok)]
    assert not extra, extra
