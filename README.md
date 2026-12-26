# OpenDenník

**Bezplatný účtovný program s otvoreným kódom pre malé slovenské s. r. o. - podvojné účtovníctvo na vlastnom počítači.**

[English version](README.en.md) | [Návod: uzavretie roka 2026 v s. r. o., ktorá nie je platiteľ DPH](docs/uzavretie-roka-2026.md)

![Daň z príjmov za rok 2026 v ukážkovej firme](docs/img/dan-z-prijmov.png)

## Čo program robí

- účtovný denník, hlavná kniha, saldokonto, pokladnica, slovenská rámcová účtová osnova
- vystavené faktúry v PDF s QR kódom na platbu, prijaté faktúry, bankové výpisy camt.053 s párovaním úhrad
- import denníka z CSV, počiatočné stavy z obratovej predvahy iného programu
- majetok s účtovnými a daňovými odpismi, úvery a lízing, vozidlá, cestovné náhrady
- DPH pre platiteľov: priznanie, kontrolný výkaz a súhrnný výkaz ako XML pre finančnú správu, OSS
- daň z príjmov právnickej osoby za rok 2026 na novom vzore (MF/014309/2026-721), XML aj PDF
- účtovná závierka mikro (Úč MÚJ) aj Úč POD ako XML a PDF, poznámky, uzavretie roka
- prijaté e-faktúry vo formáte Peppol (UBL XML), slovenské a anglické rozhranie

![Účtovný denník v ukážkovej firme](docs/img/uctovny-dennik.png)

![Účtovná závierka mikro účtovnej jednotky](docs/img/uctovna-zavierka.png)

## Pre koho je a pre koho nie

Je pre malú s. r. o. (aj j. s. a. alebo a. s.), ktorá účtuje v podvojnom účtovníctve a má kalendárny rok, a pre účtovníka, ktorý ju vedie. Predpokladá, že používateľ vie, čo je MD a DAL.

Nehodí sa pre:

- živnostníkov a iné fyzické osoby, jednoduché účtovníctvo a paušálne výdavky
- občianske združenia, neziskové organizácie, nadácie a obce (majú inú osnovu a iné výkazy)
- firmy s hospodárskym rokom, konsolidáciu a závierku podľa IFRS
- výpočet miezd: mzdy sa zaúčtujú z rekapitulácie, program ich nepočíta

Čo zatiaľ nevie:

- Nepodáva nič úradom sám. XML sa načíta do aplikácie eDane alebo na portál finančnej správy a odošle ho používateľ.
- V priznaní dane z príjmov nevypĺňa tabuľky C, G, H, J, časti IV až VII a prílohy (napríklad výskum a vývoj) ani poukázanie podielu zaplatenej dane. Dopĺňajú sa v eDane.
- Schéma XML priznania za rok 2026 je z formulárového servera finančnej správy. V zozname schém pre tvorcov softvéru k 26. 12. 2026 ešte nebola, preto XML pred podaním vždy skontroluj v eDane.
- Roky pred 2026 nemá: sadzby dane z príjmov sú v programe od roku 2026.

## Inštalácia vo Windows

1. Na stránke projektu klikni na **Code** a **Download ZIP**, súbor rozbaľ, napríklad do priečinka `C:\OpenDennik`.
2. Dvakrát klikni na `start.bat`. Ak v počítači nie je Python, skript ponúkne jeho inštaláciu.
3. Prvé spustenie stiahne potrebné knižnice a trvá pár minút. Potom sa v prehliadači otvorí `http://localhost:8765`.
4. Vyber **Založiť moju firmu**, alebo si najprv pozri ukážkovú.

Okno `start.bat` nechaj otvorené, kým s programom pracuješ. Ukončíš ho jeho zatvorením. Windows môže pri prvom spustení ukázať upozornenie na súbor stiahnutý z internetu; `start.bat` je obyčajný text a dá sa pozrieť v Poznámkovom bloku.

Linux a macOS (Python 3.11 alebo novší): `sh start.sh`.

## Údaje a záloha

Všetko je v jednom priečinku v tvojom počítači: `%LOCALAPPDATA%\OpenDennik\data` (Linux a macOS `~/.opendennik/data`). Program počúva len na tvojom počítači, nemá účet v cloude a nič o tebe neposiela.

- Program robí zálohu raz za deň. Priečinok na zálohy nastav v **Nastavenia - Kancelária** na iný disk alebo USB kľúč.
- Pred novou verziou programu urob zálohu ručne tým istým miestom.
- Priečinok s údajmi nedávaj do OneDrive ani Dropboxu, databáza sa so synchronizáciou počas práce neznesie. Zálohy tam ísť môžu.

Na internet sa program pripojí len pri konkrétnej práci: vyhľadanie firmy podľa IČO (Štatistický úrad, Register účtovných závierok, VIES), kurzy ECB, zoznam účtov platiteľov DPH, a len ak si ich zapneš, digitálny poštár, Odoo, e-mail alebo čítanie dokladov. Čítanie dokladov umelou inteligenciou je **vypnuté** a funguje len s vlastným kľúčom alebo s modelom na vlastnom počítači.

## Aktualizácia

Stiahni nový ZIP, rozbaľ ho do nového priečinka a spusti `start.bat`. Údaje sú mimo programu, nová verzia ich nájde. Zmeny sú v [CHANGELOG.md](CHANGELOG.md).

## Upozornenie

Program je bezplatný a poskytuje sa **tak, ako je, bez akejkoľvek záruky**. Nie je to účtovné ani daňové poradenstvo a neprichádza s ním žiadna podpora. Za správnosť účtovníctva, výkazov a podaní zodpovedá ten, kto ich podáva. Pred podaním si výsledok skontroluj, pri pochybnosti sa obráť na účtovníka alebo daňového poradcu.

## Licencia

[GNU AGPL 3.0 alebo novšia](LICENSE). Program môžeš používať, kopírovať a meniť aj na podnikanie. Ak zmenenú verziu dáš ďalej alebo ju sprístupníš iným cez sieť, musíš im dať aj jej zdrojový kód pod tou istou licenciou. Cudzie časti sú v [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).

Chyby a nápady: [CONTRIBUTING.md](CONTRIBUTING.md). Bezpečnostné chyby súkromne: [SECURITY.md](SECURITY.md).
