"""Napodobenina poštovej schránky (IMAP4 bez šifrovania) pre skúšky príjmu dokladov e-mailom (app/mailbox.py).
Vie len to, čo program používa: LOGIN, SELECT, EXAMINE, CREATE, UID SEARCH (ALL, BEFORE), UID FETCH (RFC822.SIZE, RFC822),
UID COPY, UID STORE +FLAGS (\\Deleted), EXPUNGE, GETQUOTAROOT, LOGOUT. Správy drží v pamäti.

    srv = FakeImap().start()            # srv.port, srv.user, srv.password
    srv.add(message_bytes)              # do INBOX; days_old=120 = správa prijatá pred 120 dňami
    srv.folders["Spracovane"]           # zoznam správ priečinka
    srv.stop()

Samostatne (pre skúšky v prehliadači): python tests/fake_imap.py 1143 súbor.eml ..."""
from __future__ import annotations

import datetime as dt
import re
import socketserver
import threading
from email.message import EmailMessage


def message(sender: str, to: str, subject: str = "Doklady", files: list[tuple] | None = None, original_to: str | None = None,
            message_id: str | None = None, body: str = "V prílohe posielam doklady.") -> bytes:
    """Správa s prílohami [(názov, obsah, typ/podtyp)]. original_to = adresát obálky (hlavička X-Original-To), keď sa líši od To."""
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = sender, to, subject
    m["Date"] = dt.datetime.now(dt.timezone.utc).strftime("%a, %d %b %Y %H:%M:%S +0000")
    m["Message-ID"] = message_id or f"<{abs(hash((sender, to, subject, len(files or []), body))):x}@skuska.test>"
    if original_to:
        m["X-Original-To"] = original_to
    m.set_content(body)
    for name, data, mime, *inline in files or []:           # štvrtý prvok = obrázok v tele správy (logo v podpise), nie príloha
        main, _, sub = mime.partition("/")
        if inline and inline[0]:
            m.add_attachment(data, maintype=main, subtype=sub or "octet-stream", filename=name, disposition="inline", cid=f"<{name}@skuska.test>")
        else:
            m.add_attachment(data, maintype=main, subtype=sub or "octet-stream", filename=name)
    return m.as_bytes()


class FakeImap:
    user, password = "doklady@prijem.test", "heslo-skusky"

    def __init__(self, quota_kb: int = 512000):
        self.folders: dict[str, list[dict]] = {"INBOX": []}
        self.uid, self.quota_kb, self.lock, self.server, self.port, self.logins = 0, quota_kb, threading.Lock(), None, 0, 0

    def add(self, raw: bytes, folder: str = "INBOX", days_old: int = 0) -> int:
        with self.lock:
            self.uid += 1
            self.folders.setdefault(folder, []).append({"uid": self.uid, "raw": raw, "deleted": False, "date": dt.date.today() - dt.timedelta(days=days_old)})
            return self.uid

    def start(self, port: int = 0) -> "FakeImap":
        box = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                w = lambda s: self.wfile.write((s if isinstance(s, bytes) else s.encode()) + b"\r\n")
                w("* OK napodobenina IMAP")
                sel, ok = None, False
                while True:
                    line = self.rfile.readline()
                    if not line:
                        return
                    tag, _, rest = line.decode("utf8", "replace").strip().partition(" ")
                    cmd, _, arg = rest.partition(" ")
                    cmd = cmd.upper()
                    if cmd == "UID":
                        sub, _, arg = arg.partition(" ")
                        cmd = "UID " + sub.upper()
                    msgs = box.folders.get(sel, []) if sel else []
                    if cmd == "CAPABILITY":
                        w("* CAPABILITY IMAP4rev1 QUOTA"); w(f"{tag} OK hotovo")
                    elif cmd == "LOGIN":
                        u, p = [x.strip('"') for x in re.findall(r'"[^"]*"|\S+', arg)][:2]
                        ok = (u, p) == (box.user, box.password)
                        box.logins += ok
                        w(f"{tag} OK prihlásený" if ok else f"{tag} NO [AUTHENTICATIONFAILED] nesprávne meno alebo heslo")
                    elif cmd == "LOGOUT":
                        w("* BYE"); w(f"{tag} OK hotovo"); return
                    elif not ok:
                        w(f"{tag} NO najprv LOGIN")
                    elif cmd in ("SELECT", "EXAMINE"):
                        name = arg.strip().strip('"')
                        if name not in box.folders:
                            sel = None; w(f"{tag} NO priečinok neexistuje")
                        else:
                            sel = name; w(f"* {len(box.folders[name])} EXISTS"); w(f"{tag} OK [READ-WRITE]")
                    elif cmd == "CREATE":
                        name = arg.strip().strip('"')
                        if name in box.folders:
                            w(f"{tag} NO [ALREADYEXISTS]")
                        else:
                            box.folders[name] = []; w(f"{tag} OK hotovo")
                    elif cmd == "UID SEARCH":
                        m = re.search(r"BEFORE (\d+-\w+-\d+)", arg)
                        lim = dt.datetime.strptime(m[1], "%d-%b-%Y").date() if m else None
                        w("* SEARCH " + " ".join(str(x["uid"]) for x in msgs if lim is None or x["date"] < lim)); w(f"{tag} OK hotovo")
                    elif cmd == "UID FETCH":
                        uid, _, what = arg.partition(" ")
                        for i, x in enumerate(msgs, 1):
                            if str(x["uid"]) == uid:
                                if "RFC822.SIZE" in what:
                                    w(f"* {i} FETCH (UID {uid} RFC822.SIZE {len(x['raw'])})")
                                else:
                                    self.wfile.write(f"* {i} FETCH (UID {uid} RFC822 {{{len(x['raw'])}}}\r\n".encode() + x["raw"] + b")\r\n")
                        w(f"{tag} OK hotovo")
                    elif cmd == "UID COPY":
                        uid, _, name = arg.partition(" ")
                        name = name.strip().strip('"')
                        hit = next((x for x in msgs if str(x["uid"]) == uid), None)
                        if hit is None or name not in box.folders:
                            w(f"{tag} NO nejde")
                        else:
                            with box.lock:
                                box.uid += 1
                                box.folders[name].append({**hit, "uid": box.uid, "deleted": False})
                            w(f"{tag} OK hotovo")
                    elif cmd == "UID STORE":
                        uid = arg.split(" ")[0]
                        for x in msgs:
                            if str(x["uid"]) == uid and "\\Deleted" in arg:
                                x["deleted"] = True
                        w(f"{tag} OK hotovo")
                    elif cmd == "EXPUNGE":
                        if sel:
                            box.folders[sel] = [x for x in msgs if not x["deleted"]]
                        w(f"{tag} OK hotovo")
                    elif cmd == "GETQUOTAROOT":
                        used = sum(len(x["raw"]) for f in box.folders.values() for x in f) // 1024
                        w('* QUOTAROOT INBOX ""'); w(f'* QUOTA "" (STORAGE {used} {box.quota_kb})'); w(f"{tag} OK hotovo")
                    elif cmd == "NOOP":
                        w(f"{tag} OK hotovo")
                    else:
                        w(f"{tag} BAD neznámy príkaz {cmd}")

        class Server(socketserver.ThreadingTCPServer):
            allow_reuse_address, daemon_threads = True, True

        self.server = Server(("127.0.0.1", port), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        if self.server:
            self.server.shutdown(); self.server.server_close()

    def env(self) -> dict:
        return {"DENNIK_INBOX_HOST": "127.0.0.1", "DENNIK_INBOX_PORT": str(self.port), "DENNIK_INBOX_USER": self.user, "DENNIK_INBOX_PASSWORD": self.password,
                "DENNIK_INBOX_TLS": "off", "DENNIK_INBOX_DOMAIN": "prijem.test", "DENNIK_INBOX_EVERY": "off", "DENNIK_INBOX_DKIM": "off"}


if __name__ == "__main__":
    import pathlib, sys, time
    srv = FakeImap().start(int(sys.argv[1]) if len(sys.argv) > 1 else 1143)
    for f in sys.argv[2:]:
        srv.add(pathlib.Path(f).read_bytes())
    print(f"napodobenina IMAP na 127.0.0.1:{srv.port}, správ v INBOX: {len(srv.folders['INBOX'])}", flush=True)
    while True:
        time.sleep(3600)
