"""
Mapovanie syntetických účtov (3-miestne) na riadky výkazu Súvaha a VZaS
pre mikro účtovnú jednotku (Úč MÚJ 1-01, 2-01).

Zdroj: tlačivo MF SR č. 18008/2014, overené proti XML skutočnej závierky.

Princíp: každý účet patrí do PRÁVE JEDNÉHO riadku. Tlačivo síce uvádza ten
istý účet vo viacerých riadkoch podľa analytiky (sufix "A"), ale pre default
generáciu mikro ÚJ priraďujeme typovo. Špecifické analytické rozdelenie
(napr. dlhodobé záväzky) je per firma manuálne.

Format: account_code -> (kind, row [, row2])

kind:
  "A"        — aktívum (berie ks > 0)
  "P"        — pasívum (berie ks < 0, flipne znamienko)
  "OP_A"     — opravná položka, kreditný zostatok znižuje aktívum
  "DUAL"     — (kind, aktiv_row, pasiv_row): rozhodne sa podľa znamienka
  "MINUS_A"  — prispieva záporne do aktíva (napr. /-/353)
  "MINUS_P"  — prispieva záporne do pasíva
  "N"        — nákladový účet, VZaS riadok
  "V"        — výnosový účet, VZaS riadok (flipne znamienko)
"""

ACCOUNT_HOME = {
    # ========= Trieda 0 — Dlhodobý majetok =========
    # A.I. Dlhodobý nehmotný majetok (r03)
    "012": ("A", "r03"), "013": ("A", "r03"), "014": ("A", "r03"),
    "015": ("A", "r03"), "019": ("A", "r03"), "041": ("A", "r03"),
    "051": ("A", "r03"),
    "072": ("OP_A", "r03"), "073": ("OP_A", "r03"), "074": ("OP_A", "r03"),
    "075": ("OP_A", "r03"), "079": ("OP_A", "r03"),
    "091": ("OP_A", "r03"), "093": ("OP_A", "r03"),

    # A.II.1. Pozemky a stavby (r05)
    "021": ("A", "r05"), "031": ("A", "r05"),
    "042": ("A", "r05"), "052": ("A", "r05"),
    "081": ("OP_A", "r05"), "092": ("OP_A", "r05"), "094": ("OP_A", "r05"),

    # A.II.2. Samostatné hnuteľné veci (r06)
    "022": ("A", "r06"),
    "082": ("OP_A", "r06"),

    # A.II.3. Ostatný DHM (r07)
    "025": ("A", "r07"), "026": ("A", "r07"), "029": ("A", "r07"),
    "032": ("A", "r07"),
    "085": ("OP_A", "r07"), "086": ("OP_A", "r07"), "089": ("OP_A", "r07"),

    # A.II.4. Opravná položka k nadobudnutému majetku (r08)
    "097": ("A", "r08"), "098": ("OP_A", "r08"),

    # A.III.1. Podielové cenné papiere (r10)
    "061": ("A", "r10"), "062": ("A", "r10"), "063": ("A", "r10"),

    # A.III.2. Ostatný DFM (r11)
    "065": ("A", "r11"), "066": ("A", "r11"), "067": ("A", "r11"),
    "069": ("A", "r11"), "043": ("A", "r11"), "053": ("A", "r11"),
    "095": ("OP_A", "r11"), "096": ("OP_A", "r11"),

    # ========= Trieda 1 — Zásoby (r15) =========
    "111": ("A", "r15"), "112": ("A", "r15"), "119": ("A", "r15"),
    "121": ("A", "r15"), "122": ("A", "r15"), "123": ("A", "r15"),
    "124": ("A", "r15"),
    "131": ("A", "r15"), "132": ("A", "r15"), "133": ("A", "r15"),
    "139": ("A", "r15"),
    "191": ("OP_A", "r15"), "192": ("OP_A", "r15"), "193": ("OP_A", "r15"),
    "194": ("OP_A", "r15"), "195": ("OP_A", "r15"), "196": ("OP_A", "r15"),

    # ========= Trieda 2 — Finančný majetok =========
    # B.IV.1. Peniaze a účty v bankách (r22)
    "211": ("A", "r22"), "213": ("A", "r22"),
    "221": ("DUAL", "r22", "r44"),    # bežný účet — kladne r22, debet r44 (úver)
    "261": ("A", "r22"),

    # B.IV.2. Ostatné finančné účty (r23)
    "251": ("A", "r23"), "252": ("A", "r23"), "253": ("A", "r23"),
    "256": ("A", "r23"), "257": ("A", "r23"), "259": ("A", "r23"),
    "291": ("OP_A", "r23"),

    # B.VI. Bežné bankové úvery (r44)
    "231": ("P", "r44"), "232": ("P", "r44"),

    # B.VII. Krátkodobé finančné výpomoci (r45)
    "241": ("P", "r45"), "249": ("P", "r45"), "473": ("P", "r45"),
    "255": ("MINUS_P", "r45"),

    # ========= Trieda 3 — Zúčtovacie vzťahy =========
    # Obchodný styk: kladne = pohľadávka (r18), záporne = záväzok (r39)
    "311": ("DUAL", "r18", "r39"),
    "312": ("DUAL", "r18", "r39"),
    "313": ("DUAL", "r18", "r39"),
    "314": ("DUAL", "r18", "r39"),
    "315": ("DUAL", "r18", "r39"),
    "316": ("DUAL", "r18", "r39"),
    "321": ("DUAL", "r18", "r39"),
    "322": ("P", "r39"), "324": ("DUAL", "r18", "r39"),
    "325": ("DUAL", "r18", "r39"), "326": ("P", "r39"),

    # Záväzky voči zamestnancom (r40) / sociálne pohľadávky (r19)
    "331": ("DUAL", "r20", "r40"), "333": ("P", "r40"),
    "336": ("DUAL", "r19", "r40"),
    # 335 Pohľadávky voči zamestnancom — bežne debetný zostatok → r20
    # (B.III.3. Ostatné pohľadávky); pri kreditnom (preplatok) → r42 záväzok.
    "335": ("DUAL", "r20", "r42"),

    # Daňové (r19 pohľadávka / r41 záväzok)
    "341": ("DUAL", "r19", "r41"),
    "342": ("DUAL", "r19", "r41"),
    "343": ("DUAL", "r19", "r41"),
    "345": ("DUAL", "r19", "r41"),
    "346": ("DUAL", "r19", "r41"),
    "347": ("DUAL", "r19", "r41"),

    # Pohľadávky za upísané vlastné imanie (záporne v r28)
    "353": ("MINUS_A", "r28"),

    # Ostatné pohľadávky/záväzky (r20 / r42)
    "354": ("DUAL", "r20", "r42"),
    "355": ("DUAL", "r20", "r42"),
    "358": ("DUAL", "r20", "r42"),
    "371": ("DUAL", "r20", "r42"),
    "374": ("DUAL", "r20", "r42"),
    "375": ("DUAL", "r20", "r42"),
    "378": ("DUAL", "r20", "r42"),
    "381": ("DUAL", "r20", "r42"),
    "382": ("DUAL", "r20", "r42"),
    "385": ("DUAL", "r20", "r42"),
    "398": ("DUAL", "r20", "r42"),

    "364": ("DUAL", "r20", "r42"),
    "351": ("DUAL", "r20", "r42"), "361": ("DUAL", "r20", "r42"),
    "365": ("DUAL", "r20", "r42"),
    "366": ("P", "r42"),
    "367": ("P", "r42"),
    "368": ("DUAL", "r20", "r42"),
    "372": ("DUAL", "r20", "r42"),
    "379": ("DUAL", "r20", "r42"),
    "383": ("DUAL", "r20", "r42"),
    "384": ("DUAL", "r20", "r42"),

    # Opravná položka k pohľadávkam
    "391": ("OP_A", "r18"),

    # ========= Trieda 4 — Vlastné imanie a dlhodobé záväzky =========
    "411": ("P", "r27"), "419": ("P", "r27"), "491": ("P", "r27"),
    "412": ("P", "r29"), "413": ("P", "r29"),
    "417": ("P", "r29"), "418": ("P", "r29"),
    "415": ("P", "r31"), "416": ("P", "r31"),
    "421": ("P", "r30"), "422": ("P", "r30"),
    "423": ("P", "r30"), "427": ("P", "r30"),
    "428": ("SIGNED_P", "r32"),      # so znamienkom: neuhradená strata na MD znižuje riadok
    "429": ("MINUS_P", "r32"),
    "431": ("SIGNED_P", "r32"),    # VH v schvaľovaní — typicky 0; ak nie, zvyčajne preferujeme r32

    "451": ("P", "r36"), "459": ("P", "r36"),
    "461": ("P", "r37"),
    "323": ("P", "r43"),

    # 47x - dlhodobé záväzky (r35); časť splatnú do roka presúva do r42 splátkový kalendár (statements.statements_for)
    "471": ("P", "r35"), "472": ("P", "r35"), "474": ("P", "r35"),
    "475": ("P", "r35"), "476": ("P", "r35"),
    "478": ("P", "r35"), "479": ("P", "r35"),

    # ========= Trieda 5 — Náklady (VZaS) =========
    "501": ("N", "r10"), "502": ("N", "r10"), "503": ("N", "r10"),
    "504": ("N", "r09"), "505": ("N", "r10"), "507": ("N", "r09"),

    "511": ("N", "r11"), "512": ("N", "r11"),
    "513": ("N", "r11"), "518": ("N", "r11"),

    "521": ("N", "r12"), "522": ("N", "r12"), "523": ("N", "r12"),
    "524": ("N", "r12"), "525": ("N", "r12"), "526": ("N", "r12"),
    "527": ("N", "r12"), "528": ("N", "r12"),

    "531": ("N", "r13"), "532": ("N", "r13"),
    "533": ("N", "r13"), "538": ("N", "r13"),

    "541": ("N", "r15"), "542": ("N", "r15"),
    "543": ("N", "r17"), "544": ("N", "r17"),
    "545": ("N", "r17"), "546": ("N", "r17"),
    "547": ("N", "r16"),
    "548": ("N", "r17"), "549": ("N", "r17"),

    "551": ("N", "r14"), "553": ("N", "r14"),
    "555": ("N", "r17"), "557": ("N", "r17"),

    "561": ("N", "r28"),
    "562": ("N", "r31"),
    "563": ("N", "r32"),
    "565": ("N", "r30"),
    "566": ("N", "r29"),
    "568": ("N", "r33"), "569": ("N", "r33"),

    "591": ("N", "r36"), "595": ("N", "r36"),
    "596": ("N", "r37"),

    # ========= Trieda 6 — Výnosy (VZaS) =========
    "601": ("V", "r03"), "602": ("V", "r03"), "606": ("V", "r03"),
    "604": ("V", "r02"), "607": ("V", "r02"),

    "611": ("V", "r04"), "612": ("V", "r04"),
    "613": ("V", "r04"), "614": ("V", "r04"),

    "621": ("V", "r05"), "622": ("V", "r05"),
    "623": ("V", "r05"), "624": ("V", "r05"),

    "641": ("V", "r06"), "642": ("V", "r06"),
    "644": ("V", "r07"), "645": ("V", "r07"), "646": ("V", "r07"),
    "648": ("V", "r07"), "655": ("V", "r07"), "657": ("V", "r07"),

    "661": ("V", "r21"),
    "662": ("V", "r24"),
    "663": ("V", "r25"),
    "665": ("V", "r22"),
    "666": ("V", "r23"),
    "668": ("V", "r26"),
}


SUVAHA_SUMS_ORDER = [
    ("r04", ("r05", "r06", "r07", "r08")),
    ("r09", ("r10", "r11", "r12", "r13")),
    ("r02", ("r03", "r04", "r09")),
    ("r17", ("r18", "r19", "r20")),
    ("r21", ("r22", "r23")),
    ("r14", ("r15", "r16", "r17", "r21")),
    ("r01", ("r02", "r14")),
    ("r38", ("r39", "r40", "r41", "r42")),
    ("r34", ("r35", "r36", "r37", "r38", "r43", "r44", "r45")),
    ("r26", ("r27", "r28")),
    ("r25", ("r26", "r29", "r30", "r31", "r32", "r33")),
    ("r24", ("r25", "r34")),
]
