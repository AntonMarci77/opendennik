# Uzavretie roka 2026 v malej s. r. o., neplatiteľ DPH

Návod krok za krokom pre firmu, ktorá nie je platiteľ DPH a chce rok 2026 zaúčtovať a uzavrieť v programe OpenDenník. Programovať netreba vedieť, základy podvojného účtovníctva áno. Pri malej firme počítaj s jedným až dvoma dňami, najviac času zaberú doklady.

Program nie je účtovné ani daňové poradenstvo. Pri nejasnostiach sa spýtaj účtovníka alebo daňového poradcu.

## Čo si priprav

- výpisy z účtu za rok 2026, najlepšie vo formáte **camt.053 (XML)** z internetbankingu
- prijaté a vystavené faktúry, pokladničné doklady, zmluvy
- ak firma účtovala v roku 2025 inde: **obratovú predvahu k 31. 12. 2025** pred uzavretím kníh, priznanie za rok 2025 a zoznam neuhradených faktúr
- rekapitulácie miezd, ak má firma zamestnancov

## Termíny

| Čo | Dokedy | Predpis |
|---|---|---|
| Priznanie k dani z príjmov a zaplatenie dane | 31. 3. 2027 | [§ 49 ods. 2 zákona 595/2003](https://static.slov-lex.sk/static/SK/ZZ/2003/595/20261231.html#paragraf-49) |
| Predĺženie lehoty oznámením najviac o tri mesiace | oznámenie do 31. 3. 2027, nová lehota najneskôr 30. 6. 2027 | § 49 ods. 3 písm. a) |
| Uloženie účtovnej závierky v registri | 30. 6. 2027 | [§ 23a ods. 3 zákona 431/2002](https://static.slov-lex.sk/static/SK/ZZ/2002/431/20260601.html#paragraf-23a) |
| Oznámenie o dátume schválenia závierky, ak bola uložená neschválená | 15 pracovných dní od schválenia, najneskôr 31. 12. 2027 | § 23a ods. 4 a 7 |

Znenie zákonov je k 31. 12. 2026. Pred podaním over, či sa medzitým nič nezmenilo.

## 1. Založ firmu

Po prvom spustení vyber **Založiť moju firmu**. Zadaj IČO a klikni na **Načítať z registrov**, údaje potom skontroluj. DPH nechaj na **neplatiteľ**, účtovný rok **2026**.

**Firma vznikla v roku 2026?** Vyplň **Deň vzniku firmy**. Prvé účtovné aj zdaňovacie obdobie sa začne týmto dňom ([§ 3 ods. 5 zákona 431/2002](https://static.slov-lex.sk/static/SK/ZZ/2002/431/20260601.html#paragraf-3)) a program nepočíta minimálnu daň ([§ 46b ods. 7 písm. a) zákona 595/2003](https://static.slov-lex.sk/static/SK/ZZ/2003/595/20261231.html#paragraf-46b)).

Potom v **Nastavenia - Firma** doplň SK NACE a jeho text, zápis v registri a IBAN. Bez SK NACE sa závierka ani priznanie nevyrobí.

## 2. Zadaj počiatočné stavy

Firma, ktorá vznikla v roku 2026, tento krok preskočí.

V **Nastavenia - Obdobie a číslovanie** je karta **Počiatočné stavy 2026 z predvahy 2025**. Nahraj súbor CSV alebo XLSX, alebo tabuľku skopíruj z Excelu do poľa. Stĺpce:

```
Účet;Názov;Konečný stav MD;Konečný stav DAL;Partner;IČO;VS;Splatnosť
221;Banka;8640,50;0;;;;
311;Odberatelia;1200,00;0;Kaviareň Alfa s. r. o.;99002001;2025014;15.01.2026
411;Základné imanie;0;5000,00;;;;
518;Služby;16000,00;0;;;;
602;Tržby;0;38000,00;;;;
```

- Predvaha musí byť **pred uzavretím kníh**, teda aj s účtami tried 5 a 6. Z nich vznikne stĺpec minulého roka vo výkaze ziskov a strát a výsledok roka 2025 pôjde na účet 431.
- Každú neuhradenú faktúru na účtoch 311 a 321 daj na vlastný riadok s partnerom, VS a splatnosťou. Úhrada z banky sa s ňou potom spáruje sama.

Klikni na **Skontrolovať**. Kým sa strany MD a DAL nerovnajú, nič sa nezapíše. Ak kontrola sedí, klikni na **Zaúčtovať počiatočné stavy**.

Rozdelenie zisku alebo straty roka 2025 zaúčtuj v **Denníku** ku dňu rozhodnutia spoločníkov, napríklad 431 / 428.

## 3. Zaúčtuj doklady

- **Vystavené faktúry:** Doklady - Nový doklad - Vystavená faktúra. Ak si faktúry vystavil inde, zapíš ich v prijatej faktúre voľbou druhu **Vystavená faktúra**.
- **Prijaté faktúry:** Doklady - Nový doklad - Prijatá faktúra. Účet nákladu napríklad 501 materiál, 518 služby; dlhodobý majetok 022.
- **Pokladničné doklady:** Nový doklad - výdavkový alebo príjmový pokladničný doklad.
- **Mzdy:** Nový doklad - Mzdy, podľa rekapitulácie od mzdára.
- **Ostatné** (základné imanie 353 / 411, pôžička od spoločníka a podobne) priamo v **Denníku**.

Celý denník z iného programu sa dá načítať z CSV v **Nastavenia - Integrácie - Import denníka**.

Ak má firma zahraničných dodávateľov (napríklad softvér alebo reklamu z EÚ), môže mať povinnosti k DPH, aj keď nie je platiteľ. Tento návod ich nerieši, over si [§ 7a zákona 222/2004](https://static.slov-lex.sk/static/SK/ZZ/2004/222/20261219.html#paragraf-7a).

## 4. Načítaj bankové výpisy

V **Dokladoch** klikni na **Nahrať súbory** a vyber výpis camt.053. Program úhrady spáruje s faktúrami podľa VS a sumy. Výpis otvor a skontroluj:

- Pri riadku, ktorý program nepoznal, vyber účet, napríklad 341 daň z príjmov, 568 poplatok, 365 pôžička od spoločníka.
- Potom klikni na **Zaúčtovať výpis**. Čo ostalo nerozhodnuté, pôjde na **378.999** (peniaze odišli) alebo **379.999** (peniaze prišli). Neskôr to vybavíš tlačidlom **Vyjasniť**, pred uzavretím roka musia byť oba účty prázdne.

Zostatok účtu 221 v **Hlavnej knihe** k 31. 12. 2026 sa musí rovnať zostatku na poslednom výpise.

## 5. Majetok a odpisy

V **Evidencie - Majetok** založ kartu každého dlhodobého majetku: dátum zaradenia, cenu, počet mesiacov účtovného odpisovania a daňovú odpisovú skupinu. Pri majetku z minulých rokov vyplň aj **Prevzatie z iného softvéru**: prvý deň odpisov 01.01.2026, oprávky k 31. 12. 2025, uplatnené daňové odpisy a počet rokov.

Potom daj **odpisy do** 31.12.2026 a klikni na **Zaúčtovať odpisy**. Rozdiel medzi účtovnými a daňovými odpismi sa do priznania prenesie sám.

## 6. Daň z príjmov

Otvor **Závierka a daň - Daň z príjmov**.

1. **Nedaňové náklady.** V denníku zapni stĺpec **PP** (tlačidlo Stĺpce) a pri nedaňovom náklade zapíš sumu, napríklad reprezentácia na účte 513. V tabuľke **Položky upravujúce základ dane** potom skontroluj riadok priznania. Oranžový riadok je len návrh programu.
2. **Straty minulých rokov.** Zapíš ich do **Evidencie daňových strát** a uveď, koľko si už uplatnil. Takisto minimálnu daň z minulých rokov, ktorú ešte možno započítať.
3. **Pôžička od spoločníka, nájom od konateľa, obchody s prepojenou firmou.** Ak sú významné (nad 10 000 EUR, pri pôžičke istina nad 50 000 EUR, [§ 17 ods. 5](https://static.slov-lex.sk/static/SK/ZZ/2003/595/20261231.html#paragraf-17)), zapíš ich do tabuľky I. Ak boli menšie, zaškrtni **firma mala len menšie transakcie so závislými osobami**. Taká firma nie je mikrodaňovníkom, čo znižuje odpočet straty na polovicu základu dane.
4. **Preddavky** sa berú z účtu 341.100.

Program počíta s týmito hodnotami za rok 2026 ([§ 15](https://static.slov-lex.sk/static/SK/ZZ/2003/595/20261231.html#paragraf-15) a [§ 46b](https://static.slov-lex.sk/static/SK/ZZ/2003/595/20261231.html#paragraf-46b) zákona 595/2003):

| Zdaniteľné príjmy | Sadzba dane | | Zdaniteľné príjmy | Minimálna daň |
|---|---|---|---|---|
| do 100 000 EUR | 10 % | | do 50 000 EUR | 340 EUR |
| nad 100 000 do 5 000 000 EUR | 21 % | | nad 50 000 do 250 000 EUR | 960 EUR |
| nad 5 000 000 EUR | 24 % | | nad 250 000 do 500 000 EUR | 1 920 EUR |
| | | | nad 500 000 do 5 000 000 EUR | 3 840 EUR |
| | | | nad 5 000 000 EUR | 11 520 EUR |

Nakoniec v **Uzávierka roka** klikni na **Zaúčtovať 591 / 341**.

## 7. Výkazy a poznámky

- **Závierka a daň - Výkazy:** nechaj **mikro (Úč MÚJ)**, ak firma patrí medzi mikro účtovné jednotky ([§ 2 ods. 6 zákona 431/2002](https://static.slov-lex.sk/static/SK/ZZ/2002/431/20260601.html#paragraf-2): aspoň dve z podmienok majetok do 450 000 EUR, čistý obrat do 900 000 EUR, najviac 10 zamestnancov). Zadaj deň zostavenia a stiahni **XML pre finančnú správu** aj **PDF**. Program upozorní, ak súvaha nesedí alebo má účet zostatok na nesprávnej strane.
- **Poznámky:** doplň počet zamestnancov a texty, ktoré sa firmy týkajú, a otvor PDF.
- **Daň z príjmov:** zadaj dátum vyhlásenia a stiahni **DPPO XML pre eDane**.

## 8. Podaj

Program nič neodosiela. V aplikácii eDane alebo na [portáli finančnej správy](https://www.financnasprava.sk) otvor formulár, načítaj XML, spusti kontrolu, doplň, čo program nevypĺňa (napríklad poukázanie podielu zaplatenej dane alebo osobu oprávnenú na podanie), a podpíš ho. Závierku a poznámky podaj tou istou cestou.

XML priznania za rok 2026 je podľa novej schémy, ktorá k 26. 12. 2026 ešte nebola v zozname pre tvorcov softvéru. Ak ju eDane odmietne, prepíš hodnoty z PDF a napíš nám, čo kontrola ukázala.

## 9. Uzavri rok a urob zálohu

1. V **Závierka a daň - Uzávierka roka** prejdi kontrolu. Chyby treba opraviť, upozornenia si pozrieť.
2. V **Daň z príjmov** klikni na **Zapísať rok 2026 do evidencie**. Strata a minimálna daň sa tak prenesú do roku 2027.
3. Klikni na **Uzavrieť rok 2026 a otvoriť 2027** a potom na **Zamknúť rok 2026**.
4. V **Nastavenia - Kancelária** urob zálohu a skopíruj ju na iný disk.

Keď neskôr nájdeš chybu, rok sa dá odomknúť a uzávierka zrušiť. Otvoriť uzavreté knihy však možno len do schválenia účtovnej závierky ([§ 16 ods. 10 zákona 431/2002](https://static.slov-lex.sk/static/SK/ZZ/2002/431/20260601.html#paragraf-16)). Neskôr sa chyba opravuje v roku, keď si na ňu prišiel.
