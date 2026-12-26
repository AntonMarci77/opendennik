"""Spustenie: python run.py  ->  http://localhost:8765"""
import os
import socket
import sys
import threading
import webbrowser

import uvicorn


def port_busy(port: int) -> bool:
    """Na porte už niečo počúva (IPv4 alebo IPv6 loopback). Windows dovolí spustiť druhý server na tom istom porte bez chyby
    a prehliadač potom dostáva odpovede od toho staršieho - preto sa to kontroluje vopred."""
    for family, addr in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        try:
            with socket.socket(family, socket.SOCK_STREAM) as s:
                s.settimeout(0.6)
                if s.connect_ex((addr, port)) == 0:
                    return True
        except OSError:
            pass
    return False


if __name__ == "__main__":
    port = int(os.environ.get("DENNIK_PORT", "8765"))
    host = os.environ.get("DENNIK_HOST", "127.0.0.1")
    if port_busy(port):
        print(f"""
  Denník sa nespustil: na porte {port} už beží iný program - najskôr staršie spustenie Denníka.

  1. Zatvor všetky ostatné okná, v ktorých beží start.bat (čierne okná s textom "Uvicorn running").
  2. Ak žiadne nevidíš, ukonči v Správcovi úloh (Ctrl+Shift+Esc) procesy python.exe / py.exe.
  3. Spusti start.bat znova.
""")
        sys.exit(1)
    # HTTPS: certifikát a kľúč v súboroch PEM (DENNIK_TLS_CERT, DENNIK_TLS_KEY). Bez nich beží program na http a patrí len na vlastný počítač.
    cert, key = os.environ.get("DENNIK_TLS_CERT"), os.environ.get("DENNIK_TLS_KEY")
    if bool(cert) != bool(key) or (cert and not (os.path.isfile(cert) and os.path.isfile(key))):
        print("\n  Denník sa nespustil: DENNIK_TLS_CERT a DENNIK_TLS_KEY musia obe ukazovať na existujúce súbory PEM.\n")
        sys.exit(1)
    # Režim servera (DENNIK_SERVER=1): program počúva len na vlastnom stroji, HTTPS a verejnú adresu drží reverzná proxy pred ním
    # (deploy/Caddyfile). Prihlasovanie je zapnuté vždy, prehliadač sa neotvára, hlavičkám proxy sa verí len z vlastného stroja.
    server = os.environ.get("DENNIK_SERVER") == "1"
    if server and os.environ.get("DENNIK_SINGLE_USER") == "1":
        print("\n  Denník sa nespustil: DENNIK_SERVER=1 a DENNIK_SINGLE_USER=1 sa vylučujú - na serveri sa bez prihlásenia nepracuje.\n")
        sys.exit(1)
    if server and host not in ("127.0.0.1", "localhost", "::1") and not cert:
        print(f"\n  Denník sa nespustil: v režime servera bez vlastného certifikátu musí počúvať na 127.0.0.1 (za reverznou proxy), nie na {host}.\n")
        sys.exit(1)
    if server and (os.environ.get("DENNIK_SMTP_HOST") or os.environ.get("DENNIK_MAIL_DIR")) and not (os.environ.get("DENNIK_URL") or "").strip().lower().startswith(("https://", "http://127.0.0.1", "http://localhost")):
        print("\n  Denník sa nespustil: v režime servera s nastavenou poštou musí byť v DENNIK_URL verejná adresa programu (https://...) - z nej sa skladá odkaz na nové heslo.\n")
        sys.exit(1)
    if not server and host not in ("127.0.0.1", "localhost", "::1") and not cert:
        print(f"\n  POZOR: program počúva na {host} bez HTTPS - heslá a údaje idú sieťou nešifrované. Nastav DENNIK_TLS_CERT a DENNIK_TLS_KEY.\n")
    if "--no-browser" not in sys.argv and not server:      # prehliadač až po štarte servera, aby nenačítal stránku od iného procesu
        threading.Timer(1.5, lambda: webbrowser.open(f"{'https' if cert else 'http'}://localhost:{port}")).start()
    uvicorn.run("app.main:app", host=host, port=port, reload="--reload" in sys.argv, ssl_certfile=cert or None, ssl_keyfile=key or None,
                proxy_headers=server, forwarded_allow_ips="127.0.0.1" if server else None)
