"""Číselníky: rámcová účtová osnova, kódy DPH, daňové parametre so zdrojom, demo firma."""
from __future__ import annotations

import json

from . import db

# Syntetické účty rámcovej účtovej osnovy pre podnikateľov (opatrenie MF SR č. 23054/2002-92).
CHART = """
012 Aktivované náklady na vývoj
013 Softvér
014 Oceniteľné práva
015 Goodwill
019 Ostatný dlhodobý nehmotný majetok
021 Stavby
022 Samostatné hnuteľné veci a súbory hnuteľných vecí
025 Pestovateľské celky trvalých porastov
026 Základné stádo a ťažné zvieratá
029 Ostatný dlhodobý hmotný majetok
031 Pozemky
032 Umelecké diela a zbierky
041 Obstaranie dlhodobého nehmotného majetku
042 Obstaranie dlhodobého hmotného majetku
043 Obstaranie dlhodobého finančného majetku
051 Poskytnuté preddavky na dlhodobý nehmotný majetok
052 Poskytnuté preddavky na dlhodobý hmotný majetok
053 Poskytnuté preddavky na dlhodobý finančný majetok
061 Podielové cenné papiere a podiely v prepojenej účtovnej jednotke
062 Podielové cenné papiere a podiely s podielovou účasťou
063 Realizovateľné cenné papiere a podiely
065 Dlhové cenné papiere držané do splatnosti
066 Pôžičky prepojenej účtovnej jednotke
067 Ostatné pôžičky
069 Ostatný dlhodobý finančný majetok
072 Oprávky k aktivovaným nákladom na vývoj
073 Oprávky k softvéru
074 Oprávky k oceniteľným právam
075 Oprávky ku goodwillu
079 Oprávky k ostatnému dlhodobému nehmotnému majetku
081 Oprávky k stavbám
082 Oprávky k samostatným hnuteľným veciam a súborom hnuteľných vecí
085 Oprávky k pestovateľským celkom trvalých porastov
086 Oprávky k základnému stádu a ťažným zvieratám
089 Oprávky k ostatnému dlhodobému hmotnému majetku
091 Opravné položky k dlhodobému nehmotnému majetku
092 Opravné položky k dlhodobému hmotnému majetku
096 Opravné položky k dlhodobému finančnému majetku
111 Obstaranie materiálu
112 Materiál na sklade
119 Materiál na ceste
121 Nedokončená výroba
122 Polotovary vlastnej výroby
123 Výrobky
124 Zvieratá
131 Obstaranie tovaru
132 Tovar na sklade a v predajniach
133 Nehnuteľnosť na predaj
139 Tovar na ceste
191 Opravné položky k materiálu
196 Opravné položky k tovaru
211 Pokladnica
213 Ceniny
221 Bankové účty
231 Krátkodobé bankové úvery
232 Eskontné úvery
241 Vydané krátkodobé dlhopisy
249 Ostatné krátkodobé finančné výpomoci
251 Majetkové cenné papiere na obchodovanie
253 Dlhové cenné papiere na obchodovanie
261 Peniaze na ceste
291 Opravné položky ku krátkodobému finančnému majetku
311 Odberatelia
312 Zmenky na inkaso
314 Poskytnuté preddavky
315 Ostatné pohľadávky
316 Čistá hodnota zákazky
321 Dodávatelia
322 Zmenky na úhradu
323 Krátkodobé rezervy
324 Prijaté preddavky
325 Ostatné záväzky
326 Nevyfakturované dodávky
331 Zamestnanci
333 Ostatné záväzky voči zamestnancom
335 Pohľadávky voči zamestnancom
336 Zúčtovanie s orgánmi sociálneho poistenia a zdravotného poistenia
341 Daň z príjmov
342 Ostatné priame dane
343 Daň z pridanej hodnoty
345 Ostatné dane a poplatky
346 Dotácie zo štátneho rozpočtu
347 Ostatné dotácie
351 Pohľadávky v rámci konsolidovaného celku
353 Pohľadávky za upísané vlastné imanie
354 Pohľadávky voči spoločníkom a členom pri úhrade straty
355 Ostatné pohľadávky voči spoločníkom a členom
361 Záväzky v rámci konsolidovaného celku
364 Záväzky voči spoločníkom a členom pri rozdeľovaní zisku
365 Ostatné záväzky voči spoločníkom a členom
366 Záväzky voči spoločníkom a členom zo závislej činnosti
367 Záväzky z upísaných nesplatených cenných papierov a vkladov
371 Pohľadávky z predaja podniku
372 Záväzky z kúpy podniku
373 Pohľadávky a záväzky z pevných termínových operácií
374 Pohľadávky z nájmu
375 Pohľadávky z vydaných dlhopisov
378 Iné pohľadávky
379 Iné záväzky
381 Náklady budúcich období
382 Komplexné náklady budúcich období
383 Výdavky budúcich období
384 Výnosy budúcich období
385 Príjmy budúcich období
391 Opravné položky k pohľadávkam
395 Vnútorné zúčtovanie
398 Spojovací účet pri združení
411 Základné imanie
412 Emisné ážio
413 Ostatné kapitálové fondy
414 Oceňovacie rozdiely z precenenia majetku a záväzkov
417 Zákonný rezervný fond z kapitálových vkladov
419 Zmeny základného imania
421 Zákonný rezervný fond
423 Štatutárne fondy
427 Ostatné fondy
428 Nerozdelený zisk minulých rokov
429 Neuhradená strata minulých rokov
431 Výsledok hospodárenia v schvaľovaní
451 Rezervy zákonné
459 Ostatné rezervy
461 Bankové úvery
471 Dlhodobé záväzky v rámci konsolidovaného celku
472 Záväzky zo sociálneho fondu
473 Vydané dlhopisy
474 Záväzky z nájmu
475 Dlhodobé prijaté preddavky
478 Dlhodobé zmenky na úhradu
479 Ostatné dlhodobé záväzky
481 Odložený daňový záväzok a odložená daňová pohľadávka
491 Vlastné imanie fyzickej osoby - podnikateľa
501 Spotreba materiálu
502 Spotreba energie
503 Spotreba ostatných neskladovateľných dodávok
504 Predaný tovar
505 Tvorba a zúčtovanie opravných položiek k zásobám
507 Predaná nehnuteľnosť
511 Opravy a udržiavanie
512 Cestovné
513 Náklady na reprezentáciu
518 Ostatné služby
521 Mzdové náklady
522 Príjmy spoločníkov a členov zo závislej činnosti
523 Odmeny členom orgánov spoločnosti a družstva
524 Zákonné sociálne poistenie
525 Ostatné sociálne poistenie
526 Sociálne náklady fyzickej osoby - podnikateľa
527 Zákonné sociálne náklady
528 Ostatné sociálne náklady
531 Daň z motorových vozidiel
532 Daň z nehnuteľností
538 Ostatné dane a poplatky
541 Zostatková cena predaného dlhodobého nehmotného majetku a dlhodobého hmotného majetku
542 Predaný materiál
543 Dary
544 Zmluvné pokuty, penále a úroky z omeškania
545 Ostatné pokuty, penále a úroky z omeškania
546 Odpis pohľadávky
547 Tvorba a zúčtovanie opravných položiek k pohľadávkam
548 Ostatné náklady na hospodársku činnosť
549 Manká a škody
551 Odpisy dlhodobého nehmotného majetku a dlhodobého hmotného majetku
553 Tvorba a zúčtovanie opravných položiek k dlhodobému majetku
555 Zúčtovanie komplexných nákladov budúcich období
557 Zúčtovanie oprávky k opravnej položke k nadobudnutému majetku
561 Predané cenné papiere a podiely
562 Úroky
563 Kurzové straty
564 Náklady na precenenie cenných papierov
565 Tvorba a zúčtovanie opravných položiek k finančnému majetku
566 Náklady na krátkodobý finančný majetok
567 Náklady na derivátové operácie
568 Ostatné finančné náklady
569 Manká a škody na finančnom majetku
591 Splatná daň z príjmov
592 Odložená daň z príjmov
595 Dodatočné odvody dane z príjmov
601 Tržby za vlastné výrobky
602 Tržby z predaja služieb
604 Tržby za tovar
606 Výnosy zo zákazky
607 Výnosy z nehnuteľnosti na predaj
611 Zmena stavu nedokončenej výroby
613 Zmena stavu výrobkov
621 Aktivácia materiálu a tovaru
622 Aktivácia vnútroorganizačných služieb
623 Aktivácia dlhodobého nehmotného majetku
624 Aktivácia dlhodobého hmotného majetku
641 Tržby z predaja dlhodobého nehmotného majetku a dlhodobého hmotného majetku
642 Tržby z predaja materiálu
644 Zmluvné pokuty, penále a úroky z omeškania
645 Ostatné pokuty, penále a úroky z omeškania
646 Výnosy z odpísaných pohľadávok
648 Ostatné výnosy z hospodárskej činnosti
655 Zúčtovanie komplexných nákladov budúcich období
657 Zúčtovanie oprávky k opravnej položke k nadobudnutému majetku
661 Tržby z predaja cenných papierov a podielov
662 Úroky
663 Kurzové zisky
664 Výnosy z precenenia cenných papierov
665 Výnosy z dlhodobého finančného majetku
666 Výnosy z krátkodobého finančného majetku
667 Výnosy z derivátových operácií
668 Ostatné finančné výnosy
701 Začiatočný účet súvahový
702 Konečný účet súvahový
710 Účet ziskov a strát
"""

# Kódy DPH. Riadky DP DPH podľa vzoru MF/007833/2025-731 (platný od 1. 7. 2025).
# verified=1: mapovanie overené na reálne podanom priznaní (09/2026);
# verified=0: riadok doplnený podľa logiky tlačiva, treba overiť podľa poučenia DPHv25.
#  code, name, rate, side, base_row, tax_row, ded_row, ded_sub_row, kv, sv, verified, note
# Riadky priznania sú overené podľa poučenia na vyplnenie daňového priznania k DPH za obdobia od 1. 7. 2025
# (vzor č. MF/007833/2025-731, Ministerstvo financií SR, jún 2025; https://pfseform.financnasprava.sk/Formulare/Poucenia/DPHv25-poucenie.pdf).
# Základ môže ísť do viacerých riadkov naraz ("r13,r14"). Stĺpec verified = 1 znamená overené voči tomuto poučeniu.
VAT_CODES = [
    ("V23", "Dodanie v tuzemsku 23 %", 23, "out", "r03", "r04", None, None, "A1", None, 1, "§ 8, § 9"),
    ("V19", "Dodanie v tuzemsku 19 %", 19, "out", "r01", "r02", None, None, "A1", None, 1, "§ 27 ods. 2"),
    ("V5", "Dodanie v tuzemsku 5 %", 5, "out", "r01a", "r02a", None, None, "A1", None, 1, "§ 27 ods. 3"),
    ("VEUT", "Dodanie tovaru do IČŠ oslobodené (§ 43)", 0, "out", "r13,r14", None, None, None, None, "0", 1, "r. 13 a z toho r. 14 (body 31 a 32 poučenia); do SV kód 0"),
    ("VEUS", "Služba do IČŠ s miestom dodania u odberateľa (§ 15 ods. 1)", 0, "out", None, None, None, None, None, "2", 1,
     "miesto dodania mimo tuzemska: do priznania nejde, len do SV kód 2; r. 16 je daň podľa § 48ca až 48e (minerálne oleje)"),
    ("VEX", "Vývoz tovaru (§ 47)", 0, "out", "r13,r15", None, None, None, None, None, 1, "r. 13 a z toho r. 15; v období výstupu tovaru z územia EÚ"),
    ("VPDP", "Tuzemský prenos daňovej povinnosti - dodávateľ (§ 69 ods. 12)", 0, "out", None, None, None, None, "A2", None, 1,
     "dodávateľ daň neprizná, do priznania nejde; len KV A.2"),
    ("VOSL", "Oslobodené bez nároku na odpočet (§ 28 až 42)", 0, "out", "r13", None, None, None, None, None, 1, "len r. 13 (r. 13 nie je súčtom r. 14 a 15)"),
    ("REF", "Zahraničná DPH s nárokom na vrátenie z iného členského štátu (§ 55f)", 0, "refund", None, None, None, None, None, None, 1,
     "nejde do priznania ani KV; eviduje sa v knihe vrátenia DPH, účtuje sa do nákladov"),
    ("VOSS", "Predaj cez OSS (úniová schéma) - DPH štátu spotreby", 0, "oss", None, None, None, None, None, None, 1, "ide do výkazu OSS, nie do DP DPH"),
    ("N23", "Nákup v tuzemsku 23 % s odpočtom", 23, "in", None, None, "r19", "r21", "B2", None, 1, "§ 49 ods. 2 písm. a)"),
    ("N19", "Nákup v tuzemsku 19 % s odpočtom", 19, "in", None, None, "r18", "r20", "B2", None, 1, ""),
    ("N5", "Nákup v tuzemsku 5 % s odpočtom", 5, "in", None, None, "r18a", "r20a", "B2", None, 1, ""),
    ("N23B", "Nákup 23 % - zjednodušená faktúra (blok)", 23, "in", None, None, "r19", "r21", "B3", None, 1, ""),
    ("N19B", "Nákup 19 % - zjednodušená faktúra (blok)", 19, "in", None, None, "r18", "r20", "B3", None, 1, ""),
    ("N5B", "Nákup 5 % - zjednodušená faktúra (blok)", 5, "in", None, None, "r18a", "r20a", "B3", None, 1, ""),
    ("NEUT23", "Nadobudnutie tovaru z IČŠ 23 % (§ 11)", 23, "rc", "r07", "r08", "r19", None, "B1", None, 1, ""),
    ("NEUT19", "Nadobudnutie tovaru z IČŠ 19 %", 19, "rc", "r05", "r06", "r18", None, "B1", None, 1, ""),
    ("NEUT5", "Nadobudnutie tovaru z IČŠ 5 %", 5, "rc", "r05a", "r06a", "r18a", None, "B1", None, 1, ""),
    ("NEUS23", "Služba zo zahraničia 23 % (§ 69 ods. 3)", 23, "rc", "r09b", "r10b", "r19", None, "B1", None, 1, ""),
    ("NEUS19", "Služba zo zahraničia 19 % (§ 69 ods. 3)", 19, "rc", "r09", "r10", "r18", None, "B1", None, 1, ""),
    ("NEUS5", "Služba zo zahraničia 5 % (§ 69 ods. 3)", 5, "rc", "r09a", "r10a", "r18a", None, "B1", None, 1, ""),
    ("NPDP23", "Tuzemský prenos daňovej povinnosti - odberateľ 23 % (§ 69 ods. 12)", 23, "rc", "r09b", "r10b", "r19", None, "B1", None, 1,
     "r. 09b a 10b: všetky plnenia, pri ktorých daň platí príjemca (r. 11 a 12 sú trojstranný obchod)"),
    ("NDOV23", "Dovoz tovaru 23 % - daň vyrubená colným úradom", 23, "in", None, None, "r19", "r23", None, None, 1,
     "odpočet r. 19, z toho r. 23 (r. 22 je 19 %, r. 22a 5 %); do KV nejde; samozdanenie pri dovoze podľa § 84a ods. 3 (r. 11c až 12e, 23a až 23c) kód nemá"),
    ("N0", "Nákup bez nároku na odpočet / mimo DPH", 0, "none", None, None, None, None, None, None, 1, "DPH je súčasťou nákladu"),
]

# Daňové parametre. Každý má zdroj (konsolidované znenie na Slov-Lexe), aby sa dali skontrolovať
# a aby novela znamenala nový riadok s valid_from, nie prepis kódu.
PARAMS = [
    ("oud.predcislia", "2014-02-01", {
        "dph": ["500240", "Daň z pridanej hodnoty"],
        "dpfo_nerezident": ["500216", "Daň z príjmov fyzických osôb nerezidentov zo zdrojov na území SR"],
        "dpfo": ["500208", "Daň z príjmov fyzických osôb rezidentov (aj úhrada dane na základe DP FO typ A a typ B)"],
        "zavisla": ["500259", "Daň z príjmov fyzických osôb zo závislej činnosti"],
        "dppo": ["500224", "Daň z príjmov právnických osôb so sídlom v tuzemsku"],
        "dppo_zahr": ["500232", "Daň z príjmov právnických osôb so sídlom v zahraničí"],
        "zrazka": ["500267", "Daň z príjmu vyberaná zrážkou"],
        "zab_dpfo": ["501120", "Zabezpečenie dane na DPFO"],
        "zab_dppo": ["501139", "Zabezpečenie dane na DPPO"],
        "dmv": ["501163", "Daň z motorových vozidiel"],
        "vratky": ["500689", "Vratky prostriedkov poukázaných na osobitné účely"],
        "odvod_sp": ["501198", "Odvod časti poistného"],
        "poistenie": ["501219", "Daň z poistenia"],
        "nadmerny_prijem": ["501374", "Odvod z nadmerných príjmov"],
        "solidarny": ["501366", "Solidárny príspevok"],
        "odvod_regul": ["501382", "Osobitný odvod z podnikania v regulovaných odvetviach"],
        "sladene": ["501390", "Daň zo sladených nealkoholických nápojov"],
        "dft": ["501403", "Daň z finančných transakcií"],
        "dorovnavacia": ["501411", "Dorovnávacia daň"]},
     "https://www.financnasprava.sk/sk/infoservis/platenie-dani",
     "Zoznam predčíslí účtov pre dane spravované daňovými úradmi (19 účtov, stav 12.12.2026); číslo účtu = predčíslie-OÚD/8180"),
    ("dph.sadzby", "2025-01-01", [23, 19, 5],
     "https://static.slov-lex.sk/static/SK/ZZ/2004/222/20260101.html#paragraf-27",
     "§ 27 zákona č. 222/2004 Z. z., znenie účinné 1. 1. 2026 - 31. 12. 2026; znenie od 1. 1. 2027 (385/2025, 335/2026) § 27 ani § 85n nemení (porovnané 23. 12. 2026)"),
    ("dppo.sadzby", "2026-01-01",
     {"tiers": [{"prijmy_do": 100000, "sadzba": 10}, {"prijmy_do": 5000000, "sadzba": 21},
                {"prijmy_do": None, "sadzba": 24}]},
     "https://static.slov-lex.sk/static/SK/ZZ/2003/595/20261231.html#paragraf-15",
     "§ 15 písm. b) bod 1 zákona č. 595/2003 Z. z., znenie účinné 31. 12. 2026. Znenie účinné od 1. 1. 2027 (novely 243/2026, 317/2026, 336/2026 a 338/2026) toto ustanovenie nemení (znenia porovnané 23. 12. 2026)."),
    ("dppo.odpisy", "2020-01-01", {"roky": {"0": 2, "1": 4, "2": 6, "3": 8, "4": 12, "5": 20, "6": 40}, "zrychlene": {"2": [6, 7], "3": [8, 9]}},
     "https://static.slov-lex.sk/static/SK/ZZ/2003/595/20261231.html#paragraf-26",
     "Doby odpisovania podľa § 26 ods. 1 a koeficienty zrýchleného odpisovania podľa § 28 ods. 1 (prvý rok, ďalšie roky) zákona č. 595/2003 Z. z., "
     "znenie účinné 31. 12. 2026. Znenie účinné od 1. 1. 2027 § 26 ods. 1 a § 28 nemení (porovnané 23. 12. 2026); do § 26 pribudli "
     "ods. 15 (konštrukcia s informačnou plochou pevne spojená so zemou je drobná stavba v skupine 4) a ods. 16 (vlastné bytové budovy "
     "na bývanie zamestnancov možno pri daňovníkovi s viac ako 49 zamestnancami odpisovať 6 rokov, prvýkrát za obdobie od 1. 1. 2027, "
     "§ 52zzzo). Odsek 16 program nepočíta - takú budovu treba viesť mimo evidencie majetku."),
    ("dividendy.sadzby", "2025-01-01", {"fo": [{"od": 0, "do": 2003, "sadzba": 7, "zdroj": "§ 52zi ods. 6 a 7"},
                                                {"od": 2004, "do": 2016, "sadzba": 0, "zdroj": "§ 52 ods. 24 - fyzickej osobe sa nezdaňuje"},
                                                {"od": 2017, "do": 2023, "sadzba": 7, "zdroj": "§ 52zi ods. 5"},
                                                {"od": 2024, "do": 2024, "sadzba": 10, "zdroj": "§ 52zzz ods. 4"},
                                                {"od": 2025, "do": 9999, "sadzba": 7, "zdroj": "§ 52zzzb ods. 5, § 43 ods. 1 písm. a)"}],
                                         "po": 0, "ns": 35, "zdravotne_od": 2011, "zdravotne_do": 2016},
     "https://static.slov-lex.sk/static/SK/ZZ/2003/595/20261231.html#paragraf-43",
     "Daň vyberaná zrážkou z podielu na zisku fyzickej osobe podľa roka, za ktorý bol zisk vykázaný (od, do = rok zisku): § 43 ods. 1 písm. a) "
     "a prechodné ustanovenia § 52 ods. 24, § 52zi ods. 5 až 7, § 52zzz ods. 4 a § 52zzzb ods. 5, znenie účinné 31. 12. 2026. Právnická osoba: "
     "§ 12 ods. 7 písm. c); nespolupracujúci štát: § 43 ods. 1 písm. c). Zdravotné poistenie z dividend zo ziskov 2011 až 2016 program nepočíta "
     "(od zisku za rok 2017 sa neplatí, § 29b ods. 21 zákona č. 580/2004 Z. z.). Znenie účinné od 1. 1. 2027 (novely 243/2026, 317/2026, 336/2026 a 338/2026) § 43 nemení (porovnané 23. 12. 2026)."),
    ("cestovne.stravne", "2025-12-01", [{"od": "2025-12-01", "a": 9.30, "b": 13.80, "c": 20.60, "zdroj": "oznámenie MPSVR č. 280/2025 Z. z."},
                                        {"od": "2026-12-01", "a": 9.80, "b": 14.60, "c": 21.70, "zdroj": "oznámenie MPSVR č. 255/2026 Z. z."}],
     "https://static.slov-lex.sk/static/SK/ZZ/2026/255/20261028.html",
     "Sumy stravného pri tuzemskej pracovnej ceste pre pásma 5 až 12 h (a), nad 12 až 18 h (b), nad 18 h (c) podľa § 5 ods. 1 a § 8 ods. 1 zákona "
     "č. 283/2002 Z. z.; od = prvý deň, od ktorého sa sumy uplatňujú. Overené na Slov-Lexe 19. 12. 2026: oznámenia č. 280/2025 a č. 255/2026 Z. z. "
     "Novšie oznámenie v registri Zbierky zákonov 2026 po č. 368/2026 nie je. Nové oznámenie pridaj ako ďalší riadok zoznamu. Cesty pred 1. 12. 2025 program nepočíta."),
    ("cestovne.km", "2026-01-01", [{"od": "2026-01-01", "osobne": 0.313, "jednostopove": 0.090, "zdroj": "oznámenie MPSVR č. 340/2025 Z. z."}],
     "https://static.slov-lex.sk/static/SK/ZZ/2025/340/20251128.html",
     "Základná náhrada za každý aj začatý kilometer jazdy podľa § 7 ods. 2 a § 8 ods. 2 zákona č. 283/2002 Z. z.: osobné vozidlá a dvojkolesové, "
     "trojkolesové vozidlá a štvorkolky. Overené na Slov-Lexe 19. 12. 2026: oznámenie č. 340/2025 Z. z., uplatňuje sa od 1. 1. 2026; "
     "novšie oznámenie sa nenašlo ani 23. 12. 2026 (register Zbierky zákonov 2026 po č. 368/2026), sumy platia aj od 1. 1. 2027."),
    ("dppo.strata", "2020-01-01", {"rokov": 5, "limit_percent": 50, "mikro_prijmy_do": 60000},
     "https://static.slov-lex.sk/static/SK/ZZ/2003/595/20261231.html#paragraf-30",
     "§ 30 ods. 1 (odpočet počas najviac 5 bezprostredne nasledujúcich období; mikrodaňovník do výšky základu dane, inak do 50 %) "
     "a § 2 písm. w) (mikrodaňovník: zdaniteľné príjmy do 60 000 eur, s výnimkami bodov 1 až 3), znenie účinné 31. 12. 2026. "
     "Znenie účinné od 1. 1. 2027 (novely 243/2026, 317/2026, 336/2026 a 338/2026) toto ustanovenie nemení (znenia porovnané 23. 12. 2026)."),
    ("dppo.ucty", "2020-01-01", {"preddavky": "341.100", "zahranicna_dan": "341.200"},
     "", "Analytické účty, z ktorých kalkulácia DPPO berie zaplatené preddavky bežného roka a daň zaplatenú v zahraničí na zápočet "
         "(obrat MD mínus obrat D v roku). Dohoda v programe, nie predpis - dá sa zmeniť."),
    ("dppo.minimalna_dan", "2026-01-01",
     {"tiers": [{"prijmy_do": 50000, "dan": 340}, {"prijmy_do": 250000, "dan": 960},
                {"prijmy_do": 500000, "dan": 1920}, {"prijmy_do": 5000000, "dan": 3840},
                {"prijmy_do": None, "dan": 11520}]},
     "https://static.slov-lex.sk/static/SK/ZZ/2003/595/20261231.html#paragraf-46b",
     "§ 46b ods. 2 zákona č. 595/2003 Z. z., znenie účinné 31. 12. 2026. Výnimky podľa ods. 7 rieši používateľ (prepínač). Znenie účinné od 1. 1. 2027 § 46b nemení (porovnané 23. 12. 2026)."),
    ("dmv.sadzby", "2025-01-01", {
        # [horná hranica vrátane (None = bez hranice), ročná sadzba]; pri M3/N3 [hranica, vzduchové pruženie, iné pruženie]
        "L_M1": [[150, 50], [900, 62], [1200, 80], [1500, 115], [2000, 148], [3000, 180], [None, 218]],
        "N1": [[1, 74], [2, 133], [3.5, 212]],
        "M2_N2": [[4, 150], [6, 200], [8, 250], [10, 300], [None, 350]],
        "M3_N3": {"2": [[13, 31, 31], [14, 31, 86], [15, 86, 121], [18, 121, 274], [21, 180, 280], [None, 250, 350]],
                  "3": [[17, 31, 54], [19, 54, 111], [21, 111, 144], [23, 144, 222], [26, 222, 245], [27, 300, 400], [29, 400, 500], [None, 500, 600]],
                  "4": [[25, 144, 146], [27, 146, 228], [29, 228, 362], [32, 362, 537], [36, 450, 550], [None, 500, 600]]},
        "N3_suprava": {"2": [[29, 100, 150], [31, 120, 190], [33, 190, 320], [38, 320, 560], [40, 370, 560], [None, 400, 600]],
                       "3": [[38, 190, 320], [40, 320, 480], [None, 480, 780]], "bez_udaja": [400, 600]},
        "O": {"O1": 75, "O2": 100, "O3": 125, "O4": 150},
        "vek": [[36, 0], [72, 10], [108, 20], [144, 30], [180, 40], [None, 50]],
        "zlava_pohon": 50, "zlava_kombi": 50,
        "preddavky": {"stvrtrocne_nad": 700, "mesacne_nad": 8300}, "neplati_sa_do": 5},
     "https://static.slov-lex.sk/static/SK/ZZ/2014/361/20250101.html#prilohy",
     "Prílohy č. 1 až 1e, § 7 ods. 1 až 3 (zvýšenie podľa mesiacov od prvej evidencie, zníženie o 50 %), § 10 ods. 3, 4, 15 zákona č. 361/2014 Z. z., "
     "znenie účinné od 1. 1. 2025 (novela 357/2024); použije sa prvýkrát za zdaňovacie obdobie 2025 (§ 15d). Neskoršie znenie k 23. 12. 2026 nie je vyhlásené, sadzby platia aj za rok 2027."),
    ("dmv.ucty", "2020-01-01", {"zavazok": "345", "naklad": "531"},
     "", "Účty, na ktoré program účtuje daň z motorových vozidiel (531 / 345) a z ktorých číta zaplatené preddavky (obrat MD účtu 345 "
         "mínus začiatočný záväzok). Ak má firma analytiku 345 s názvom obsahujúcim 'motorov', berie sa len tá. Dohoda v programe, dá sa zmeniť."),
    ("dph.splatnost_dni", "2021-01-01", 25,
     "https://www.financnasprava.sk/sk/podnikatelia/dane/dan-z-pridanej-hodnoty/danove-priznanie",
     "do 25 dní po skončení zdaňovacieho obdobia; posun podľa § 27 ods. 4 daňového poriadku"),
    ("dni_pracovneho_pokoja", "2025-01-01",
     ["01-01", "01-06", "05-01", "05-08", "07-05", "08-29", "09-15", "11-01", "11-17", "12-24", "12-25", "12-26", "velky_piatok", "velkonocny_pondelok"],
     "https://static.slov-lex.sk/static/SK/ZZ/1993/241/20240101.html#paragraf-2",
     "§ 1 a § 2 zákona č. 241/1993 Z. z., znenie účinné od 1. 1. 2024 do 31. 10. 2025: 1. 9. a 28. 10. nie sú dňami pracovného pokoja (§ 2 ods. 3). "
     "Riadok je tu len pre lehoty z období roka 2025; skoršie roky program nepozná."),
    ("dni_pracovneho_pokoja", "2025-11-01",
     ["01-01", "01-06", "05-01", "05-08", "07-05", "08-29", "09-15", "11-01", "12-24", "12-25", "12-26", "velky_piatok", "velkonocny_pondelok"],
     "https://static.slov-lex.sk/static/SK/ZZ/1993/241/20251101.html#paragraf-2",
     "§ 2 ods. 3 v znení zákona č. 261/2025 Z. z. účinnom od 1. 11. 2025: ani 17. november už nie je dňom pracovného pokoja."),
    ("dni_pracovneho_pokoja", "2026-01-01",
     ["01-01", "01-06", "05-01", "07-05", "08-29", "11-01", "12-24", "12-25", "12-26", "velky_piatok", "velkonocny_pondelok"],
     "https://static.slov-lex.sk/static/SK/ZZ/1993/241/20261029.html#paragraf-4b",
     "§ 1 a § 2 zákona č. 241/1993 Z. z., znenie účinné od 29. 10. 2026. Podľa § 4b v roku 2026 nie sú 8. máj a 15. september dňami pracovného pokoja; "
     "1. 9., 28. 10. a 17. 11. nimi nie sú podľa § 2 ods. 3."),
    ("dni_pracovneho_pokoja", "2027-01-01",
     ["01-01", "01-06", "05-01", "05-08", "07-05", "08-29", "09-15", "11-01", "12-24", "12-25", "12-26", "velky_piatok", "velkonocny_pondelok"],
     "https://static.slov-lex.sk/static/SK/ZZ/1993/241/20261029.html#paragraf-2",
     "§ 1 a § 2 zákona č. 241/1993 Z. z., znenie účinné od 29. 10. 2026: od roku 2027 sú 8. máj a 15. september opäť dňami pracovného pokoja "
     "(výnimka § 4b platí len pre rok 2026). Neskoršie znenie k 23. 12. 2026 nie je vyhlásené."),
]


USER_PARAMS = ("dppo.ucty", "dmv.ucty")
# Posledný rok, pre ktorý boli sadzby, limity a číselníky v PARAMS porovnané s predpismi (README, Kontrola predpisov). Neskorší rok
# počíta program poslednými známymi hodnotami a kontroly na to len upozornia.
PARAMS_CHECKED_TO = 2027


def seed_static() -> None:
    for c in VAT_CODES:
        # riadky priznania, KV a SV pri kódoch z programu určuje tlačivo, nie používateľ: pri štarte sa vždy prepíšu stavom z programu
        db.run("INSERT OR REPLACE INTO vat_codes(code,name,rate,side,base_row,tax_row,ded_row,ded_sub_row,kv,sv,verified,note)"
               " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", c)
    for key, vf, val, src, note in PARAMS:
        # číselník predčíslí sa pri štarte vždy prepíše stavom z programu; ostatné parametre ostávajú, ak ich niekto upravil
        # číselníky, ktoré určuje predpis a nie používateľ, sa pri štarte vždy prepíšu stavom z programu; ostatné hodnoty ostávajú,
        # ak ich niekto upravil, ale zdroj a poznámka sa aktualizujú vždy (hovoria, voči akému zneniu je hodnota overená)
        # hodnotu, ktorú určuje predpis (sadzby, stravné, sviatky), nemá kto v programe upraviť, takže
        # nová hodnota z aktualizácie programu musí prepísať starú - inak by sa po oznámení ministerstva účtovalo starou sumou.
        # Len mapy účtov (USER_PARAMS) ostávajú, ako ich má firma; pri nich sa nemení ani poznámka.
        verb = "INSERT OR IGNORE" if key in USER_PARAMS else "INSERT OR REPLACE"
        db.run(f"{verb} INTO params(key,valid_from,value,source,note) VALUES (?,?,?,?,?)",
               (key, vf, json.dumps(val), src, note))
    from . import rules
    rules.seed()            # východiskové pravidlá návrhu predkontácie (raz; zmazané sa nevracajú)
    db.commit()             # až po pravidlách: nepotvrdený zápis by po štarte držal databázu zamknutú pre tools/admin.py (chyba nájdená 25. 12. 2026)


def seed_chart(company_id: int) -> None:
    for line in CHART.strip().splitlines():
        num, name = line.split(" ", 1)
        db.run("INSERT OR IGNORE INTO accounts(company_id, number, name) VALUES (?,?,?)", (company_id, num, name))
    db.commit()


def create_company(data: dict) -> int:
    import datetime as _dt
    cid = db.insert("companies", {**data, "created_at": data.get("created_at") or _dt.date.today().isoformat()})
    seed_chart(cid)
    db.commit()
    return cid
