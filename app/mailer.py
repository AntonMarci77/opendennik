"""Odosielanie e-mailov z programu: kód pri prihlásení z nového zariadenia, odkaz na nové heslo, skúšobná správa.

Nastavuje sa premennými prostredia (na serveri v /etc/dennik/dennik.env), heslo schránky sa nikde inde neukladá:
  DENNIK_SMTP_HOST      server odchádzajúcej pošty (napr. smtp.example.com)
  DENNIK_SMTP_PORT      465 (predvolené, šifrované od začiatku) alebo 587 (STARTTLS)
  DENNIK_SMTP_SECURITY  ssl | starttls | none; bez hodnoty podľa portu (465 = ssl, inak starttls)
  DENNIK_SMTP_USER      prihlasovacie meno schránky (celá adresa)
  DENNIK_SMTP_PASSWORD  heslo schránky
  DENNIK_MAIL_FROM      odosielateľ, napr. Účtovný portál <portal@example.com>
  DENNIK_URL            verejná adresa programu, z ktorej sa skladajú odkazy (https://portal.example.com)
  DENNIK_MAIL_DIR       priečinok, do ktorého sa správy len zapíšu ako súbory .eml (skúšanie bez poštového servera)

Bez DENNIK_SMTP_HOST a DENNIK_MAIL_DIR program e-maily neposiela a všetko, čo na nich stojí (kód pre nové zariadenie,
zabudnuté heslo), je vypnuté - prihlásenie funguje ako predtým.

Správy idú na pozadí, aby pomalý poštový server nezdržal prihlásenie ani zápisy ostatných. Posledný výsledok (čas, komu,
chyba) si program pamätá a správca ho vidí v Nastaveniach; skúšobná správa sa posiela hneď a chybu vráti priamo.

E-maily klientom (tichý štart po načítaní firiem): jediná správa, ktorú program posiela klientovi
na adresu bez toho, aby si ju klient sám vyžiadal, je Správa pre klienta (priebežný výsledok v PDF, posiela ju účtovník). Kým o portáli
klienti nevedia, je zakázaná: prepínač pre celý program (posta.json v priečinku údajov), predvolene vypnutý, zapína ho správca."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import secrets
import smtplib
import ssl
import threading
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr

LAST: dict = {}            # posledný pokus o odoslanie: at, to, ok, error
_seq = threading.Lock()


def _env(k: str) -> str:
    return (os.environ.get(k) or "").strip()


def sender() -> str:
    return _env("DENNIK_MAIL_FROM") or _env("DENNIK_SMTP_USER")


def configured() -> bool:
    return bool((_env("DENNIK_SMTP_HOST") or _env("DENNIK_MAIL_DIR")) and "@" in parseaddr(sender())[1])


def base_url() -> str:
    return _env("DENNIK_URL").rstrip("/")


def valid(address: str) -> bool:
    return bool(re.fullmatch(r"[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;.]{2,}", address or ""))


def mask(address: str) -> str:
    """jana.novakova@example.com -> j***a@example.com: na obrazovke stačí, aby používateľ spoznal svoju schránku."""
    name, _, dom = (address or "").partition("@")
    return (name[:1] + "***" + (name[-1:] if len(name) > 2 else "")) + "@" + dom


def _switch_file():
    from . import db
    return db.DATA_DIR / "posta.json"


def to_clients() -> dict:
    """Smie program poslať e-mail klientovi (Správa pre klienta)? {on, at, by}; bez súboru nie."""
    c = {"on": False, "at": None, "by": None}
    try:
        c.update({k: v for k, v in json.loads(_switch_file().read_text(encoding="utf8")).items() if k in c})
    except (OSError, ValueError):
        pass
    c["on"] = bool(c["on"])
    return c


def set_to_clients(on: bool, by: str) -> dict:
    c = to_clients()
    if bool(on) != c["on"]:
        c = {"on": bool(on), "at": dt.datetime.now().isoformat(timespec="seconds"), "by": by}
        _switch_file().write_text(json.dumps(c, ensure_ascii=False), encoding="utf8")
    return c


def info() -> dict:
    """Stav pre správcu: či je odosielanie nastavené, odkiaľ a ako dopadol posledný pokus. Heslo ani meno schránky sa nevracia."""
    host = _env("DENNIK_SMTP_HOST")
    return {"configured": configured(), "from": sender(), "via": host or ("súbory v priečinku" if _env("DENNIK_MAIL_DIR") else ""),
            "url": base_url(), "last": dict(LAST) or None, "clients": to_clients()}


def _message(to: str, subject: str, text: str, attachments: list[tuple[str, bytes, str]] | None = None, reply_to: str | None = None) -> EmailMessage:
    """attachments = [(meno súboru, obsah, typ MIME)]. So správou, ktorú posiela človek (reply_to = jeho adresa), hlavička Auto-Submitted nejde."""
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = sender(), to, subject
    m["Date"], m["Message-ID"] = formatdate(localtime=True), make_msgid(domain=(parseaddr(sender())[1].split("@")[-1] or "localhost"))
    if reply_to and valid(reply_to):
        m["Reply-To"] = reply_to
    else:
        m["Auto-Submitted"] = "auto-generated"
    m.set_content(text)
    for name, data, mime in attachments or []:
        maintype, _, subtype = mime.partition("/")
        m.add_attachment(data, maintype=maintype, subtype=subtype or "octet-stream", filename=name)
    return m


def _deliver(m: EmailMessage) -> None:
    folder = _env("DENNIK_MAIL_DIR")
    if folder:
        os.makedirs(folder, exist_ok=True)
        with _seq:
            name = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f") + "-" + secrets.token_hex(3) + ".eml"
            with open(os.path.join(folder, name), "wb") as f:
                f.write(bytes(m))
        return
    host, port = _env("DENNIK_SMTP_HOST"), int(_env("DENNIK_SMTP_PORT") or 465)
    mode = _env("DENNIK_SMTP_SECURITY").lower() or ("ssl" if port == 465 else "starttls")
    ctx = ssl.create_default_context()
    if mode == "ssl":
        s = smtplib.SMTP_SSL(host, port, timeout=15, context=ctx)
    else:
        s = smtplib.SMTP(host, port, timeout=15)
    try:
        if mode == "starttls":
            s.starttls(context=ctx)
        if _env("DENNIK_SMTP_USER"):
            s.login(_env("DENNIK_SMTP_USER"), os.environ.get("DENNIK_SMTP_PASSWORD") or "")
        s.send_message(m)
    finally:
        try:
            s.quit()
        except Exception:
            pass


def _note(to: str, error: str | None) -> None:
    LAST.clear()
    LAST.update(at=dt.datetime.now().isoformat(timespec="seconds"), to=mask(to), ok=error is None, error=error)


def send_now(to: str, subject: str, text: str, attachments: list[tuple[str, bytes, str]] | None = None, reply_to: str | None = None) -> None:
    """Odošle hneď a chybu vyhodí (skúšobná správa správcu, priebežný výsledok klientovi s prílohou)."""
    if not configured():
        raise ValueError("Odosielanie e-mailov nie je nastavené (DENNIK_SMTP_HOST a DENNIK_MAIL_FROM v prostredí servera)")
    try:
        _deliver(_message(to, subject, text, attachments, reply_to))
    except Exception as e:
        _note(to, f"{type(e).__name__}: {e}"[:300])
        raise ValueError(f"E-mail sa nepodarilo odoslať: {type(e).__name__}: {e}"[:400])
    _note(to, None)


def send(to: str, subject: str, text: str) -> None:
    """Odošle na pozadí; výsledok ostane v LAST. Do súborov (DENNIK_MAIL_DIR) zapisuje hneď, aby ho skúšky našli."""
    if not configured():
        return
    m = _message(to, subject, text)

    def run():
        try:
            _deliver(m)
            _note(to, None)
        except Exception as e:      # chyba pošty nesmie zhodiť prihlásenie; správca ju vidí v Nastaveniach
            _note(to, f"{type(e).__name__}: {e}"[:300])
            print(f"[mail] {type(e).__name__}: {e}", flush=True)
    if _env("DENNIK_MAIL_DIR"):
        run()
    else:
        threading.Thread(target=run, daemon=True).start()
