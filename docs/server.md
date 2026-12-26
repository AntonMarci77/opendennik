# Prevádzka na serveri / Running on a server

OpenDenník je určený na vlastný počítač. Server má zmysel, keď s programom pracuje viac ľudí. Vyžaduje správcu, ktorý vie spravovať Linux; vzory súborov sú v priečinku `deploy/`.

1. Program daj do `/opt/dennik/app`, prostredie vytvor v `/opt/dennik/venv` a nainštaluj `requirements.lock`. Služba beží pod vlastným používateľom `dennik`, údaje sú v `/var/lib/dennik`.
2. Nastavenia podľa `deploy/dennik.env.example` ulož do `/etc/dennik/dennik.env` (práva 640). `DENNIK_SERVER=1` zapne prihlasovanie pre každého a bezpečné cookies.
3. `deploy/dennik.service` spúšťa program len na `127.0.0.1:8765`. HTTPS zabezpečí reverzná proxy, vzor pre Caddy je v `deploy/Caddyfile`. Port 8765 nikdy neotváraj do internetu.
4. Prvého správcu založ na serveri: `python tools/admin.py create meno "Meno Priezvisko" --email adresa`.
5. Zálohy sú v priečinku s údajmi. Kopíruj ich mimo servera a obnovu si vyskúšaj.

**English.** The program is meant for one computer. If several people need it, run it on a Linux server behind an HTTPS reverse proxy; templates are in `deploy/`. `DENNIK_SERVER=1` makes sign-in mandatory. Never open port 8765 to the internet, create the first administrator with `tools/admin.py`, and copy the backups off the server.
