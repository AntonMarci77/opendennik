"""Správa používateľov z príkazového riadka servera - pre chvíle, keď sa to z obrazovky nedá:
založenie prvého správcu na novom serveri a nové heslo správcovi, ktorý svoje zabudol.

    python tools/admin.py list
    python tools/admin.py create <prihlasovacie-meno> "<Meno Priezvisko>" [--email adresa]   (prvý používateľ je správca; ďalší s --admin)
    python tools/admin.py passwd <prihlasovacie-meno>                          (nové heslo, odhlási všetky jeho zariadenia)
    python tools/admin.py email <prihlasovacie-meno> <adresa>                  (adresa na kód pre nové zariadenie a na zabudnuté heslo; - ju zmaže)

Heslo sa pýta na klávesnici a nikde sa nezobrazí ani neuloží v čitateľnej podobe. Pracuje s databázou v DENNIK_DATA
(tá istá premenná ako pri spustení programu), preto ho spúšťaj pod tým istým používateľom a s tým istým prostredím ako službu."""
import getpass
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import auth, db  # noqa: E402


def _password() -> str:
    a = getpass.getpass("Heslo (aspoň 10 znakov): ")
    if a != getpass.getpass("Heslo ešte raz: "):
        sys.exit("Heslá sa nezhodujú - nič sa nezmenilo.")
    return a


def create(login: str, name: str, password: str, admin: bool = False, email: str | None = None) -> dict:
    u = auth.create_user({"login": login, "name": name, "password": password, "admin": admin, "email": email})
    db.audit("server", None, "create", "user", u["id"], {"login": u["login"], "admin": u["admin"]})
    db.commit()
    return u


def passwd(login: str, password: str) -> dict:
    u = db.one("SELECT id FROM users WHERE login=?", (login.strip().lower(),))
    if not u:
        raise ValueError(f"Používateľ {login} neexistuje")
    out = auth.update_user(u["id"], {"password": password})
    db.run("DELETE FROM sessions WHERE user_id=?", (u["id"],))
    db.audit("server", None, "password", "user", u["id"])
    db.commit()
    return out


def email(login: str, address: str) -> dict:
    u = db.one("SELECT id FROM users WHERE login=?", (login.strip().lower(),))
    if not u:
        raise ValueError(f"Používateľ {login} neexistuje")
    out = auth.update_user(u["id"], {"email": "" if address.strip() == "-" else address})
    db.audit("server", None, "update", "user", u["id"], {"email": out["email"]})
    db.commit()
    return out


def main(argv: list[str]) -> int:
    known = {"list": (1, 1), "create": (3, 6), "email": (3, 3), "passwd": (2, 2)}
    if not argv or argv[0] not in known or not known[argv[0]][0] <= len(argv) <= known[argv[0]][1]:
        print(__doc__)                  # pomoc alebo neznámy príkaz: databázy sa program ani nedotkne
        return 2
    db.init()
    try:
        if argv[:1] == ["list"]:
            for u in auth.users():
                print(f"{u['login']:<28} {u['name']:<30} {u.get('email') or '(bez e-mailu)':<32} {'správca' if u['admin'] else ''} {'' if u.get('active', 1) else 'neaktívny'}")
            print(f"Používateľov: {len(auth.users())}")
        elif argv[:1] == ["create"] and len(argv) >= 3:
            mail = argv[argv.index("--email") + 1] if "--email" in argv and argv.index("--email") + 1 < len(argv) else None
            u = create(argv[1], argv[2], _password(), "--admin" in argv, mail)
            print(f"Založený: {u['login']} ({u['name']}){' - správca' if u['admin'] else ''}{', e-mail ' + u['email'] if u.get('email') else ', bez e-mailu'}")
        elif argv[:1] == ["email"] and len(argv) == 3:
            u = email(argv[1], argv[2])
            print(f"E-mail používateľa {u['login']}: {u['email'] or 'zmazaný'}")
        elif argv[:1] == ["passwd"] and len(argv) == 2:
            u = passwd(argv[1], _password())
            print(f"Heslo zmenené: {u['login']}. Všetky jeho zariadenia sú odhlásené.")
        else:
            print(__doc__)
            return 2
    except ValueError as e:
        print(f"Chyba: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
