# Hlásenie chýb a nápady / Reporting bugs and ideas

**Slovensky.** Najviac pomôže presné hlásenie chyby: čo si robil, čo program ukázal a čo malo vyjsť. Pri daniach a účtovaní pripoj odkaz na predpis (slov-lex.sk, financnasprava.sk). Použi **Issues** a len vymyslené údaje: žiadne skutočné faktúry, IČO, účty ani mená.

Zmeny kódu (pull requesty) projekt zatiaľ neprijíma. Program sa vyvíja na jednom mieste a sem sa vydávajú hotové verzie, takže by sa cudzia zmena pri ďalšom vydaní stratila. Licencia ti dovoľuje urobiť si vlastnú verziu.

**English.** A precise bug report helps most: what you did, what the program showed and what the result should be. For tax and accounting questions add a link to the regulation. Use **Issues** and only invented data, never real invoices, company numbers, accounts or names.

Pull requests are not accepted for now. Development happens in one place and finished versions are released here, so an outside change would be lost with the next release. The licence lets you make your own version.

## Testy / Tests

    pip install -r requirements.txt -r requirements-dev.txt
    python -m pytest tests -q
    python tools/i18n.py          # chýbajúce anglické texty, prázdny výstup je v poriadku

Skúška celej cesty uzavretia roka v prehliadači (Chrome a `pip install playwright`): `python tools/browser/close2026_test.py sk`
