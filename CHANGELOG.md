# Zmeny / Changelog

## 0.3.0

Bezpečnostné vydanie: kto má program na serveri alebo prijíma doklady e-mailom, nech ho aktualizuje. / Security release: update if you run the program on a server or receive documents by e-mail.

- Server: neprihlásená požiadavka sa odmietne skôr, než program prečíta jej obsah; prihlasovacie cesty majú strop 64 kB. Nový vzor `deploy/Caddyfile` s limitmi veľkosti a času.
- Doklady e-mailom: adresa odosielateľa sa uzná, len keď správu podpísala jeho doména (DKIM). Ostatné správy od známych adries čakajú na účtovníka.
- Účet dodávateľa z dokladu je overený, až keď je v zozname účtov platiteľov DPH, firma naň už platila alebo ho potvrdí účtovník. Pri novom účte program upozorní a platobný príkaz vytvorí až po potvrdení.
- Súbory, ktoré sa po rozbalení nafúknu (tabuľky, dokumenty, archívy, obrázky, XML), sa odmietnu pred spracovaním.
- Bankový výpis: riadok, ktorý program nevie zaúčtovať, ide na 378.999 (peniaze odišli) alebo 379.999 (peniaze prišli) namiesto 395 a vyjasní sa interným dokladom; výpis sa dá zaúčtovať hneď a súvaha sedí.
- Schvaľovanie výpisu po skupinách podľa kódov banky; nový účet sa raz potvrdí. Daň z transakcií a poplatky brán ako jeden riadok za mesiac.
- Tabuľka platobných brán, terminálov, kuriérov a trhovísk s rovnakými účtami 315.1xx v každej firme; PayPal ako brána alebo vlastný účet.
- Zatiaľ nevyskúšané: podpisy DKIM sú overené len pri niekoľkých poskytovateľoch pošty. Zadržanú správu prevezmeš jedným klikom.
- Opravy: po nahratí viacerých súborov ostane zoznam, číslo dokladu v Saldokonte je odkaz, faktúra cudzej firmy neponúka Zaevidovať ako vystavenú.
- Server: an unauthenticated request is refused before its body is read, sign-in paths accept 64 kB at most; new template `deploy/Caddyfile` with size and time limits.
- Documents by e-mail: the sender's address is trusted only when the message is signed by its domain (DKIM); other messages from known addresses wait for the accountant.
- A supplier's bank account taken from a document is not verified until it is in the list of accounts of VAT payers, the company has already paid to it, or the accountant confirms it. A payment order to a new account needs a confirmation.
- Files that grow after unpacking (spreadsheets, documents, archives, images, XML) are refused before they are processed.
- Not tried yet: DKIM signatures were checked with a few mail providers only; a held message is released with one click.
- Bank statements: unclear rows go to 378.999 or 379.999 instead of 395 and are cleared later by an internal document; approval by group; one table of payment providers with the same accounts 315.1xx in every company.

## 0.2.0

- Doklad cez celé okno: vľavo doklad, vpravo účtovanie; riadky návrhu sa dajú pridať, zmazať a vrátiť priamo pri doklade.
- Elektronická faktúra (XML), bankový výpis camt.053, Word a Excel v čitateľnej podobe, aj s PDF vloženým do XML.
- Karta majetku, vozidlo a zmluva sa zakladajú priamo z dokladu; celé zdôvodnenie návrhu modelu.
- Prevzatie faktúr zo SuperFaktúry, KROS a Doklada. Oprava: vlastná faktúra nahratá ako XML s preddavkom sa už neponúkne na druhé odoslanie.
- DPH pri osobnom aute (§ 85n zákona o DPH): faktúra za auto M1, L1e alebo L3e sa rozdelí na 50 % odpočet a zvyšok do ceny, aj keď vozidlo ešte nie je v evidencii; servis, PHM a nájom podľa EČV na doklade. Upozornenie pri plnom odpočte a pri N0, prepočet riadkov po zmene režimu vozidla.
- Návrhy do evidencií prijmú aj kód s popisom a povedia, čo sa použiť nedalo; zmluva cudzích strán sa do evidencie neponúka.
- Kontrolný výkaz podľa schémy KVDPH_2025 za obdobia od januára 2025, za staršie KVDPH_2021.
- Opravy: daň vlastného riadku z ponúknutej sumy na cent, popis dobropisu (321 na strane MD), okno okolo 810 px, pole po klávese Enter.
- Zatiaľ nevyskúšané: preberanie zo SuperFaktúry, KROS a Doklada je overené len proti napodobeným službám, nie proti skutočnému účtu; kontrolný výkaz KVDPH_2025 prechádza zverejnenou schémou, ale na portál finančnej správy sa ešte nenahral. Prvý súbor si tam najprv skontrolujte.
- Document across the whole window, rows edited at the document, readable XML invoices and bank statements, assets, vehicles and contracts created from a document, invoices from SuperFaktúra, KROS and Doklado.
- Passenger cars: 50 % VAT deduction under § 85n of the Slovak VAT act split by the program, also before the car is in the register; warnings and recalculation by the regime of the vehicle. Fixes of register proposals, contracts of other parties, a one-cent VAT difference and narrow windows.
- VAT control statement in the KVDPH_2025 schema for periods from January 2025, KVDPH_2021 for older ones.
- Not tried yet: invoices from SuperFaktúra, KROS and Doklado were tested only against imitated services, not a real account; the KVDPH_2025 statement passes the published schema, but no file has been loaded on the portal of the Financial Administration. Check your first file there.

## 0.1.0

Prvé verejné vydanie. / First public release.

- Uzavretie roka 2026 v s. r. o.: účtovná závierka Úč MÚJ a Úč POD, poznámky, daň z príjmov na vzore 2026 (XML a PDF), aj pre firmu založenú počas roka.
- Počiatočné stavy a stĺpec minulého obdobia z obratovej predvahy iného programu.
- Closing 2026 for a Slovak s. r. o.: financial statements, notes and the 2026 income tax return, also for a company founded during the year. Opening balances and the previous-period column from a trial balance.
