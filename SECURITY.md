# Bezpečnosť / Security

**Slovensky.** Bezpečnostnú chybu, prosím, nepíš do verejných hlásení. Na stránke projektu otvor **Security - Report a vulnerability**, správu uvidí len správca projektu. Napíš verziu, postup a čo sa dá chybou získať. Nepripájaj skutočné účtovné údaje, stačí ukážková firma. Lehotu na opravu nesľubujeme, na správu sa však pozrieme.

Podporovaná je len posledná vydaná verzia.

**English.** Please do not put a security problem into public issues. On the project page open **Security - Report a vulnerability**; only the maintainer sees the message. Include the version, the steps and the impact. Do not attach real accounting data, the sample company is enough. No repair deadline is promised, but every report is read. Only the latest release is supported.

## Ako je program nastavený / Defaults

- Bez prihlasovania program odpovedá len na tomto počítači (127.0.0.1, localhost) a odmietne zápis z inej webovej stránky. Kto má prístup k tvojmu účtu v počítači, má prístup aj k údajom. / Without sign-in the program answers only on this computer and refuses writes from other web pages. Whoever can use your computer account can reach the data.
- Prihlasovanie sa zapne vytvorením prvého používateľa. Prevádzka na serveri potrebuje HTTPS, pozri `docs/server.md`. / Sign-in switches on with the first user. Running on a server needs HTTPS, see `docs/server.md`.
- Databáza nie je šifrovaná. Zašifruj disk (BitLocker, FileVault). Kľúče k digitálnemu poštárovi a Odoo sú v databáze v čitateľnej podobe. / The database is not encrypted, use disk encryption. Keys for e-invoicing and Odoo are stored in it in readable form.
