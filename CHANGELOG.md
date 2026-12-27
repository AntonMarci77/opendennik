# Zmeny / Changelog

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
