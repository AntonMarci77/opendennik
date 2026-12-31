"""Uzavretie roka 2026 v malej s. r. o., ktorá nie je platiteľ DPH - celá cesta cez obrazovky, dve vymyslené firmy:
  a) firma založená 15. 8. 2026 (prvé obdobie kratšie ako rok),
  b) firma s počiatočnými stavmi z predvahy roka 2025.
Očakávané sumy sú v tomto súbore spočítané nezávisle od programu: zoznam účtovných prípadov BOOK_A a BOOK_B je napísaný ručne z dokladov
a výkazy aj daň z neho počíta krátky vlastný prepočet nižšie, nie kód aplikácie."""
import collections, datetime, io, json, re, sys, xml.etree.ElementTree as ET, harness as H
lang = sys.argv[1]; L = (lambda sk, en: sk if lang == 'sk' else en)
p, data = H.start(); ok = True
def check(name, cond, extra=''):
    global ok; ok = ok and bool(cond); print(('PASS ' if cond else 'FAIL ') + name, '' if cond else str(extra)[:3000].replace('\n', ' | '))
IBAN = 'SK2111000000002900009999'
def camt(no, seq, opening, rows):
    bal = opening; ntry = ''
    for d, a, vs, nm, tx in rows:
        bal += a; cr = a > 0; w = 'Dbtr' if cr else 'Cdtr'
        ntry += (f'<Ntry><Amt Ccy="EUR">{abs(a):.2f}</Amt><CdtDbtInd>{"CRDT" if cr else "DBIT"}</CdtDbtInd><BookgDt><Dt>{d}</Dt></BookgDt><NtryDtls><TxDtls>' + (f'<Refs><EndToEndId>/VS{vs}</EndToEndId></Refs>' if vs else '')
                 + f'<RltdPties><{w}><Nm>{nm}</Nm></{w}></RltdPties><RmtInf><Ustrd>{tx}</Ustrd></RmtInf></TxDtls></NtryDtls></Ntry>')
    b = lambda t, v, d: f'<Bal><Tp><CdOrPrtry><Cd>{t}</Cd></CdOrPrtry></Tp><Amt Ccy="EUR">{abs(v):.2f}</Amt><CdtDbtInd>{"CRDT" if v >= 0 else "DBIT"}</CdtDbtInd><Dt><Dt>{d}</Dt></Dt></Bal>'
    return (f'<?xml version="1.0" encoding="UTF-8"?><Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.02"><BkToCstmrStmt><GrpHdr><MsgId>S-{seq}</MsgId><CreDtTm>2026-12-31T20:00:00</CreDtTm></GrpHdr>'
            f'<Stmt><Id>{no}</Id><ElctrncSeqNb>{seq}</ElctrncSeqNb><Acct><Id><IBAN>{IBAN}</IBAN></Id></Acct>{b("OPBD", opening, rows[0][0])}{b("CLBD", bal, rows[-1][0])}{ntry}</Stmt></BkToCstmrStmt></Document>').encode()

# ------------------------------------------------------------ nezávislý prepočet
def balances(book):
    b = collections.defaultdict(float)
    for md, d, a in book:
        b[md] += a; b[d] -= a
    return {k: round(v, 2) for k, v in b.items() if abs(v) > 0.004}
half = lambda x: int(abs(x) + 0.5) * (1 if x >= 0 else -1)
def muj(b):
    """Riadky Úč MÚJ podľa vysvetliviek opatrenia: len účty, ktoré tieto dve firmy majú. Súčty z nezaokrúhlených súm, tolerancia 1 euro na riadok."""
    g = lambda *a: sum(b.get(x, 0) for x in a); r = {}
    r['majetok spolu'] = g('022', '082', '221', '211', '311'); r['neobežný'] = g('022', '082'); r['peniaze'] = g('221', '211'); r['pohľadávky'] = g('311')
    vh = -sum(v for k, v in b.items() if k[0] in '56'); r['VH po zdanení'] = vh; r['VH pred zdanením'] = vh + g('591'); r['vlastné imanie'] = -g('411', '428', '431') + vh
    r['záväzky'] = -g('321', '341', '365'); r['výnosy'] = -g('602'); r['daň'] = g('591')
    assert abs(r['majetok spolu'] - r['vlastné imanie'] - r['záväzky']) < 0.01, r
    return r
BOOK_A = [('353', '411', 5000), ('221', '353', 5000), ('518', '321', 480), ('022', '321', 2400), ('321', '221', 480), ('321', '221', 2400), ('311', '602', 1900), ('311', '602', 2750), ('311', '602', 1600), ('311', '602', 2100),
          ('221', '311', 1900), ('221', '311', 2750), ('221', '311', 1600), ('518', '321', 350), ('518', '321', 350), ('518', '321', 350), ('321', '221', 700), ('513', '221', 95), ('568', '221', 37.5), ('551', '082', 266.68)]
OPEN_B = {'022': 12000, '082': -4000, '221': 8640.5, '211': 159.5, '311': 2000, '321': -640, '341': -866, '365': -2000, '411': -5000, '428': -2500}
PL_B = {'501': 9000, '513': 200, '518': 16000, '551': 4000, '568': 140, '591': 866, '602': -38000}
VH25 = 7794
BOOK_B = [(a, '701', v) if v > 0 else ('701', a, -v) for a, v in OPEN_B.items()] + [('701', '431', VH25), ('431', '428', VH25), ('221', '311', 2000), ('321', '221', 640), ('341', '221', 866),
          ('311', '602', 9500), ('311', '602', 11200), ('311', '602', 8900), ('311', '602', 12400), ('221', '311', 29600), ('501', '321', 10150), ('518', '321', 13400), ('321', '221', 23550), ('513', '221', 260), ('568', '221', 144), ('551', '082', 3999.96)]

try:
    b = H.Browser(lang); pg = b.page; wait = lambda ms=600: pg.wait_for_timeout(ms)
    toast = lambda: pg.evaluate("[...document.querySelectorAll('.toast, #toast')].map(e => e.innerText).join(' / ')")
    field = lambda sk, en, box='#main': pg.locator(f'{box} label').filter(has_text=re.compile('^' + re.escape(L(sk, en)))).first.locator('input, select').first
    def put(sk, en, v, box='#main'):
        i = field(sk, en, box); i.click(); pg.keyboard.press('Control+a'); pg.keyboard.type(str(v)); pg.keyboard.press('Tab')
    docs = lambda c, kind=None: [d for d in H.req('GET', f'/c/{c}/documents?all=1') if not kind or d['kind'] == kind]

    def journal(date, text, md, d, amount, partner=''):
        b.go('dennik'); row = pg.locator('#jt tr.new'); cell = lambda ph: row.locator(f'input[placeholder="{ph}"]')
        x = row.locator('input').first; x.fill(date); cell('Text').fill(text); cell(L('MD', 'Dr')).first.fill(md) if cell('MD').count() == 0 else cell('MD').first.fill(md); (cell('D') if cell('D').count() else cell('Cr')).first.fill(d); a = cell(L('Suma', 'Amount')); a.fill(amount)
        if partner: cell('Partner').fill(partner)
        a.press('Enter'); wait(700)
    def issued(partner, text, price, day, due, first=False):
        pg.evaluate("vFaktura('FV')"); wait(400); pg.locator('#main form.f input').first.fill(partner); pg.locator('#main form.f input').first.press('Tab'); wait(150)
        if first:
            for k, v in ((L('IČO', 'Reg. no.'), '99001111'), (L('Ulica a číslo', 'Street and number'), 'Vymyslená 1'), (L('PSČ', 'Postcode'), '01001'), (L('Obec', 'City'), 'Skúšobná')):
                l = pg.locator('#main .card label').filter(has_text=re.compile('^' + re.escape(k))); l.first.locator('input').fill(v)
        put('Vystavená', 'Issued', day); put('Dodanie', 'Supply', day); put('Splatnosť', 'Due', due)
        pg.locator('#main [data-k=text]').first.fill(text); pg.locator('#main [data-k=price]').first.fill(price)
        assert pg.locator('#main [data-k=vat_code]').count() == 0, 'neplatiteľ nemá mať pole DPH'
        pg.locator('#main [data-key=post]').click(); wait(1100); pg.evaluate('closePane()')
    def received(partner, ext, account, base, day, due, text):
        pg.evaluate("vPrijata('FP')"); wait(350); f = pg.locator('#main form.f').first.locator('input'); f.nth(0).fill(partner); f.nth(1).fill(ext)
        for n, v in ((2, day), (3, day), (4, due)): f.nth(n).click(); pg.keyboard.press('Control+a'); pg.keyboard.type(v); pg.keyboard.press('Tab')
        r = pg.locator('#main table tbody tr').last; assert r.locator('[data-k=vat_code]').count() == 0, 'neplatiteľ nemá mať pole DPH'
        r.locator('[data-k=account]').fill(account); r.locator('[data-k=base]').fill(base); r.locator('[data-k=text]').fill(text); pg.locator('#main [data-key=post]').click(); wait(1000)
    def statement(cid, name, raw, fix):
        """Nahrá výpis cez Doklady, doplní účet pri pohyboch bez faktúry a zaúčtuje ho."""
        b.go('doklady'); pg.locator('#main input[type=file]').first.set_input_files({'name': name, 'mimeType': 'text/xml', 'buffer': raw}); wait(1800)
        d = max((x for x in docs(cid, 'BV') if x['status'] != 'posted'), key=lambda x: x['id']); pg.evaluate(f"openDoc({d['id']})"); wait(900)
        for amount, side, account in fix:
            full = H.req('GET', f"/c/{cid}/documents/{d['id']}")['entries']; k = next((i for i, e in enumerate(full) if abs(e['amount'] - amount) < 0.005 and e[side] in ('378.999', '379.999')), None)
            if k is None: continue          # program účet navrhol sám
            rid = full[k]['id']; [pg.locator('#st-groups .link-btn', has_text='▸').first.click() for _ in range(pg.locator('#st-groups .link-btn', has_text='▸').count())]; cell = pg.locator(f'#statement tr.sub:has([data-ok="{rid}"], [data-in="{rid}"])').locator('xpath=preceding-sibling::tr[1]').locator(f'[data-k={side}]'); cell.fill(account); cell.press('Tab'); wait(700)
        pg.locator('#btn-post').click(); wait(1500)
        d = H.req('GET', f"/c/{cid}/documents/{d['id']}"); check(f'statement {name} posted without unclear rows', d['status'] == 'posted' and not any(e.get('unclear') for e in d['entries']), [(e['md'], e['d'], e['amount'], e['text']) for e in d['entries']]); pg.evaluate('closePane()')
    def setup(ico, name, dic, extra):
        pg.goto(H.BASE); pg.wait_for_selector('#w-save') if extra.get('first') else None
        for k, v in {'ico': ico, 'name': name, 'dic': dic, 'street': 'Skúšobná', 'street_no': '12', 'zip': '811 01', 'city': 'Bratislava', 'year': '2026'}.items(): pg.fill('#w-' + k, v)
        if extra.get('founded'): put('Deň vzniku firmy', 'Date of incorporation', extra['founded'])
        pg.click('#w-save'); wait(1500); return H.req('GET', '/companies')[-1]['id']
    def settings(reg):
        b.go('nastavenia'); pg.evaluate("go('nastavenia', 'firma')"); wait(600)
        for sk, en, v in (('SK NACE', 'SK NACE', '62.10.0'), ('Hlavná činnosť', 'Main activity', 'Počítačové programovanie'), ('Zápis v registri', 'Register entry', reg), ('IBAN firmy', 'Company IBAN', IBAN)): field(sk, en).fill(v)
        pg.locator('#main .foot [data-key=post]').click(); wait(1200)
    def close_year(cid, form='MUJ', notes=None):
        for v in ('uzavierka',): pg.evaluate(f"go('zavierka', '{v}')"); wait(900)
        btn = pg.locator('#main button').filter(has_text=re.compile(L(r'^Zaúčtovať 591', r'^Post 591')))
        if btn.count(): btn.click(); wait(1200)
    def xml(path): return ET.fromstring(H.req('GET', path))
    def statements_ok(cid, exp, label, root, prev=None):
        t = lambda n: int(root.findtext(n) or 0)
        S, V = 'telo/ucMuj1Suvaha/r%02d/s%d', 'telo/ucMuj2VykazZS/r%02d/s%d'
        near = lambda a, e, tol=1: abs(a - half(e)) <= tol
        for col, e in ((1, exp), (2, prev)):
            if not e: continue
            got = {'majetok spolu': t(S % (1, col)), 'neobežný': t(S % (2, col)), 'VH po zdanení': t(V % (38, col)), 'daň': t(V % (36, col)), 'VH pred zdanením': t(V % (35, col)), 'vlastné imanie': t(S % (25, col)), 'záväzky': t(S % (34, col))}
            check(f'{label}: column {col} agrees with the independent calculation', all(near(got[k], e[k]) for k in got), {k: (got[k], round(e[k], 2)) for k in got})
            check(f'{label}: assets equal liabilities, column {col}', t(S % (1, col)) == t(S % (24, col)), (t(S % (1, col)), t(S % (24, col))))

    # ============================================================ a) firma založená 15. 8. 2026
    A = setup('99001234', 'Skúšobná dielňa s. r. o.', '2099123400', {'first': 1, 'founded': '15.08.2026'}); U = f'/c/{A}'
    check('no VAT screen for a non-payer', 'dph' not in pg.evaluate('VIEWS.map(v => v[0])') and pg.evaluate("document.querySelector('#nav').innerText").find('DPH') < 0)
    settings('Mestský súd Bratislava III, oddiel Sro, vložka č. 000000/B')
    c = H.req('GET', '/companies')[-1]; check('founded day stored', c.get('founded') == '2026-08-15' and not c['vat_payer'], c)
    journal('15.08.2026', 'Upísané základné imanie', '353', '411', '5000')
    received('Notár Vymyslený', '26081', '518', '480', '20.08.2026', '03.09.2026', 'Zakladateľské dokumenty')
    received('Počítače Vzor s. r. o.', '26450012', '022', '2400', '01.09.2026', '15.09.2026', 'Pracovná stanica')
    for n, (m, d1, d2) in enumerate((('10', '01.10.2026', '15.10.2026'), ('11', '01.11.2026', '15.11.2026'), ('12', '01.12.2026', '15.01.2027'))): received('Prenajímateľ Vzor s. r. o.', '2026' + m, '518', '350', d1, d2, 'Nájomné ' + m + '/2026')
    for n, (d1, d2, s) in enumerate((('30.09.2026', '14.10.2026', '1900'), ('31.10.2026', '14.11.2026', '2750'), ('30.11.2026', '14.12.2026', '1600'), ('31.12.2026', '14.01.2027', '2100'))): issued('Odberateľ Vzor s. r. o.', 'Programátorské práce', s, d1, d2, n == 0)
    fv = sorted(docs(A, 'FV'), key=lambda d: d['id']); check('four issued and five received invoices posted', len(fv) == 4 and len(docs(A, 'FP')) == 5 and all(d['status'] == 'posted' for d in fv), (len(fv), len(docs(A, 'FP')), toast()))
    vs = [d['vs'] for d in fv]
    statement(A, 'vypis-2026.xml', camt('2026/1', 1, 0, [('2026-08-20', 5000, '', 'Spoločník Vymyslený', 'splatenie vkladu'), ('2026-09-03', -480, '26081', 'Notár Vymyslený', 'FA 26081'), ('2026-09-15', -2400, '26450012', 'Počítače Vzor s. r. o.', 'FA'),
        ('2026-10-14', 1900, vs[0], 'Odberateľ Vzor s. r. o.', 'uhrada'), ('2026-10-15', -350, '202610', 'Prenajímateľ Vzor s. r. o.', 'najom'), ('2026-11-14', 2750, vs[1], 'Odberateľ Vzor s. r. o.', 'uhrada'), ('2026-11-15', -350, '202611', 'Prenajímateľ Vzor s. r. o.', 'najom'),
        ('2026-12-10', -95, '', 'Reštaurácia Vzor', 'platba kartou obed s klientom'), ('2026-12-14', 1600, vs[2], 'Odberateľ Vzor s. r. o.', 'uhrada'), ('2026-12-31', -37.5, '', 'Vzorová banka', 'poplatky')]),
        [(5000, 'd', '353'), (95, 'md', '513'), (37.5, 'md', '568')])
    # nedaňová položka: reprezentácia v denníku, stĺpec PP
    e = next(x for x in H.req('GET', U + '/journal?limit=500') if x['md'].startswith('513')); H.req('PATCH', U + f"/entries/{e['id']}", {'pp': 95})
    # majetok a odpisy
    b.go('majetok'); wait(400); put('Názov', 'Name', 'Pracovná stanica'); put('Zaradené do užívania', 'Put into use', '01.09.2026'); put('Obstarávacia cena', 'Acquisition cost', '2400'); put('Účt. odpisovanie', 'Accounting depreciation', '36')
    field('Odpisová skupina', 'Depreciation group').select_option('1'); pg.locator('#main details.enew [data-key=post]').click(); wait(900)
    b.go('majetok'); put('odpisy do', 'depreciation up to', '31.12.2026'); pg.locator('#main .ehead button.sec').first.click(); wait(1200)
    exp = balances(BOOK_A); tb = {}
    for r in H.req('GET', U + '/reports/trial-balance')['rows']: tb[r['account'][:3]] = round(tb.get(r['account'][:3], 0) + r['ks'], 2)
    check('a) trial balance equals the independent book before tax', {k: v for k, v in tb.items() if abs(v) > 0.004} == exp, (tb, exp))
    # daň: výnosy 8 350, náklady 1 929,18; + 95 reprezentácia, + 66,68 rozdiel odpisov (266,68 účtovné, 2 400 / 4 x 4/12 = 200 daňové)
    base = round(8350 - (480 + 1050 + 266.68 + 95 + 37.5) + 95 + 66.68, 2); tax = round(base * 0.10, 2)
    pg.evaluate("go('zavierka', 'dan')"); wait(900); b.shot('close_a_dan', full=True); t = pg.inner_text('#main').replace('\xa0', ' ')
    d = H.req('POST', U + '/reports/dppo', {'stored': 1}); check('a) tax base and tax', (d['r400'], d['r1050'], d['r810'], d['no_min']) == (base, tax, 0, True), (d['r400'], d['r1050'], d['r810'], base, tax))
    check('a) the screen shows the first period and no minimum tax', '15.08.2026' in t and f'{tax:,.2f}'.replace(',', ' ').replace('.', ',') in t, t[:900])
    close_year(A); book = BOOK_A + [('591', '341', tax)]; e = muj(balances(book))
    pg.evaluate("go('zavierka', 'vykazy')"); wait(900); b.shot('close_a_vykazy', full=True)
    r = xml(U + '/export/uz.xml?form=MUJ&zostavena=2027-02-20'); h = lambda k: r.findtext('hlavicka/' + k)
    check('a) statement header: period 08/2026 - 12/2026, no previous period', (h('obdobie/od/mesiac'), h('obdobie/od/rok'), h('obdobie/do/mesiac'), h('obdobie/do/rok'), h('bPredObdobie/od/rok') or '') == ('8', '2026', '12', '2026', ''))
    statements_ok(A, e, 'a) MUJ', r)
    x = xml(U + '/export/dppo.xml'); g = lambda k: x.findtext(k)
    check('a) DPPO XML 2026: period from the founding day, no minimum tax, table L, tax', (g('hlavicka/zdanovacieObdobie/od'), g('hlavicka/neplatenieMinDanePar46b7'), g('hlavicka/mikrodanovnikPar2w'), float(g('telo/tabL/r99Uhrn')), float(g('telo/r1050')), float(g('telo/r1100'))) == ('15.08.2026', '1', '0', 8350.0, tax, tax), [g('telo/r1050'), g('telo/r1100')])

    # ============================================================ b) počiatočné stavy z roka 2025
    pg.evaluate("S.me = S.me; document.body.classList.remove('login'); welcomeScreen()"); wait(500)
    for k, v in {'ico': '99005678', 'name': 'Vymyslená pekáreň s. r. o.', 'dic': '2099123499', 'street': 'Vzorová', 'street_no': '7', 'zip': '949 01', 'city': 'Nitra', 'year': '2026'}.items(): pg.fill('#w-' + k, v)
    pg.click('#w-save'); wait(1800); B = max(x['id'] for x in H.req('GET', '/companies')); U = f'/c/{B}'
    check('after creating the company the opening card is shown', pg.locator('#opening #op-text').count() == 1)
    rows = ['Účet;Názov;Konečný stav MD;Konečný stav DAL;Partner;IČO;VS;Splatnosť', '022;Automobil;12 000,00;0;;;;', '082;Oprávky;0;4 000,00;;;;', '211;Pokladnica;159,50;0;;;;', '221;Banka;8 640,50;0;;;;',
            '311;Odberatelia;1 200,00;0;Kaviareň Alfa s. r. o.;99002001;2025014;15.01.2026', '311;Odberatelia;800,00;0;Bistro Beta s. r. o.;99002002;2025015;20.01.2026', '321;Dodávatelia;0;640,00;Mlyn Gama s. r. o.;99002003;778899;10.01.2026',
            '341;Daň z príjmov;0;866,00;;;;', '365;Pôžička spoločníka;0;2 000,00;;;;', '411;Základné imanie;0;5 000,00;;;;', '428;Nerozdelený zisk;0;2 500,00;;;;', '501;Materiál;9 000,00;0;;;;', '513;Reprezentácia;200,00;0;;;;', '518;Služby;16 000,00;0;;;;',
            '551;Odpisy;4 000,00;0;;;;', '568;Poplatky;140,00;0;;;;', '591;Daň;866,00;0;;;;', '602;Tržby;0;38 000,00;;;;']
    pg.fill('#op-text', '\n'.join(rows[:-1])); pg.click('#op-check'); wait(900); check('incomplete trial balance is refused', pg.locator('#op-post').count() == 0 and '38000.00' in pg.inner_text('#opening'), pg.inner_text('#opening')[-600:])
    pg.fill('#op-text', '\n'.join(rows)); pg.click('#op-check'); wait(900); t = pg.inner_text('#opening').replace('\xa0', ' '); check('complete trial balance: result of 2025 shown', '7 794,00' in t, t[-500:]); b.shot('close_b_opening', full=True)
    pg.click('#op-post'); wait(1800); check('opening posted', 'PS' in pg.inner_text('#opening'), toast())
    settings('Okresný súd Nitra, oddiel Sro, vložka č. 000000/N')
    journal('30.06.2026', 'Rozdelenie zisku 2025 podľa rozhodnutia spoločníkov', '431', '428', '7794')
    for n, (d1, d2, s) in enumerate((('31.03.2026', '14.04.2026', '9500'), ('30.06.2026', '14.07.2026', '11200'), ('30.09.2026', '14.10.2026', '8900'), ('31.12.2026', '14.01.2027', '12400'))): issued('Kaviareň Alfa s. r. o.', 'Dodávka pečiva', s, d1, d2)
    received('Mlyn Gama s. r. o.', '26100', '501', '10150', '15.05.2026', '30.05.2026', 'Múka a suroviny'); received('Servis Delta s. r. o.', '26200', '518', '13400', '30.09.2026', '14.10.2026', 'Služby')
    vs = [d['vs'] for d in sorted(docs(B, 'FV'), key=lambda d: d['id'])]; check('b) four invoices issued', len(vs) == 4, toast())
    statement(B, 'vypis-b.xml', camt('2026/1', 1, 8640.5, [('2026-01-08', -640, '778899', 'Mlyn Gama s. r. o.', 'FA'), ('2026-01-14', 1200, '2025014', 'Kaviareň Alfa s. r. o.', 'uhrada'), ('2026-01-19', 800, '2025015', 'Bistro Beta s. r. o.', 'uhrada'),
        ('2026-03-30', -866, '', 'Daňový úrad', 'dan z prijmov 2025'), ('2026-04-14', 9500, vs[0], 'Kaviareň Alfa s. r. o.', 'uhrada'), ('2026-05-29', -10150, '26100', 'Mlyn Gama s. r. o.', 'FA'), ('2026-07-13', 11200, vs[1], 'Kaviareň Alfa s. r. o.', 'uhrada'),
        ('2026-08-10', -260, '', 'Reštaurácia Vzor', 'obed s klientom'), ('2026-10-13', -13400, '26200', 'Servis Delta s. r. o.', 'FA'), ('2026-10-14', 8900, vs[2], 'Kaviareň Alfa s. r. o.', 'uhrada'), ('2026-12-31', -144, '', 'Vzorová banka', 'poplatky')]),
        [(866, 'md', '341'), (260, 'md', '513'), (144, 'md', '568')])
    e = next(x for x in H.req('GET', U + '/journal?limit=500') if x['md'].startswith('513')); H.req('PATCH', U + f"/entries/{e['id']}", {'pp': 260})
    b.go('majetok'); wait(400); put('Názov', 'Name', 'Dodávka'); put('Zaradené do užívania', 'Put into use', '10.01.2025'); put('Obstarávacia cena', 'Acquisition cost', '12000'); put('Účt. odpisovanie', 'Accounting depreciation', '36')
    field('Odpisová skupina', 'Depreciation group').select_option('1'); put('Prvý deň odpisov v programe', 'First day of depreciation', '01.01.2026'); put('Oprávky ku dňu predtým', 'Accumulated depreciation', '4000'); put('Daňové odpisy už uplatnené', 'Tax depreciation already', '3000'); put('Roky daň. odpisovania', 'Years of tax depreciation', '1')
    pg.locator('#main details.enew [data-key=post]').click(); wait(900); b.go('majetok'); put('odpisy do', 'depreciation up to', '31.12.2026'); pg.locator('#main .ehead button.sec').first.click(); wait(1500)
    exp = balances(BOOK_B); tb = {}
    for r in H.req('GET', U + '/reports/trial-balance')['rows']: tb[r['account'][:3]] = round(tb.get(r['account'][:3], 0) + r['ks'], 2)
    check('b) trial balance equals the independent book before tax', {k: v for k, v in tb.items() if abs(v) > 0.004} == {k: v for k, v in exp.items() if k != '701'}, (tb, exp))
    # strata roka 2024: 3 000, z toho 1 000 uplatnených v priznaní za 2025; pôžička spoločníka = menšia kontrolovaná transakcia, firma nie je mikrodaňovník
    pg.evaluate("go('zavierka', 'dan')"); wait(900); box = pg.locator(f"#main input[placeholder='{L('strata spolu', 'total loss')}']").locator('xpath=..'); i = box.locator('input'); i.nth(0).fill('2024'); i.nth(1).fill('3000'); i.nth(2).fill('1000'); box.locator('button').click(); wait(900)
    pg.locator('#small-kt').check(); wait(900)
    base = round(42000 - (10150 + 13400 + 3999.96 + 260 + 144) + 260 + 999.96, 2); taxed = base - 2000; tax = round(taxed * 0.10, 2)          # rozdiel odpisov 4 000 - 3 000; strata do 50 % základu
    d = H.req('POST', U + '/reports/dppo', {'stored': 1}); check('b) base, loss deduction, tax', (d['r400'], d['r410'], d['r500'], d['r1050'], d['r810'], d['mikro']) == (base, 2000, taxed, tax, 340, False), (d['r400'], d['r410'], d['r1050'], d['mikro'], base, tax)); b.shot('close_b_dan', full=True)
    # poznámky
    pg.evaluate("go('zavierka', 'poznamky')"); wait(900); i = pg.locator('#main form.f label.w-l input'); i.first.fill('0'); pg.locator('#main .foot [data-key=post]').click(); wait(1200); n = H.req('GET', U + '/export/notes.pdf?year=2026&form=MUJ'); check('b) notes PDF', n[:4] == b'%PDF', n[:200]); b.shot('close_b_poznamky', full=True)
    close_year(B); b.shot('close_b_uzavierka', full=True)
    r = xml(U + '/export/uz.xml?form=MUJ&zostavena=2027-02-20'); prev = muj({**OPEN_B, **PL_B}); statements_ok(B, muj(balances(BOOK_B + [('591', '341', tax)])), 'b) MUJ', r, prev)
    check('b) header has the previous period', (r.findtext('hlavicka/bPredObdobie/od/mesiac'), r.findtext('hlavicka/bPredObdobie/od/rok'), r.findtext('hlavicka/bPredObdobie/do/mesiac')) == ('1', '2025', '12'))
    x = xml(U + '/export/dppo.xml'); check('b) DPPO XML: loss in table D with the part used before', (x.findtext('telo/tabD/tabDs04/r01'), x.findtext('telo/tabD/tabDs04/r02'), x.findtext('telo/tabD/tabDs04/r04'), float(x.findtext('telo/r1050')), x.findtext('hlavicka/kontrolneTransakciePar2ab')) == ('3000', '2000', '1000', tax, '1'), ET.tostring(x.find('telo/tabD'))[:600])
    for path in ('/export/uz.pdf?form=MUJ', '/export/dppo-form.pdf', '/export/dppo.pdf'): v = H.req('GET', U + path); check('PDF ' + path, v[:4] == b'%PDF')
    # uzavretie roka a záloha
    pg.evaluate("go('zavierka', 'uzavierka')"); wait(900); pg.locator('#main button').filter(has_text=re.compile(L('^Uzavrieť rok 2026', '^Close year 2026'))).click(); wait(2000)
    yc = H.req('GET', U + '/year-close'); check('b) year closed, 2027 opened', yc['closed'] and yc['ps_doc'], (yc, toast()))
    r2 = xml(U + '/export/uz.xml?form=MUJ&zostavena=2027-02-20'); check('b) statements are the same after closing', ET.tostring(r2) == ET.tostring(r))
    H.req('PATCH', U, {'year': 2027}); tb = {r['account']: r['ks'] for r in H.req('GET', U + '/reports/trial-balance')['rows']}; check('b) 2027 opens with the closing balances', abs(tb['221'] - 14780.5) < 0.005 and abs(tb['431'] + (14046.04 - tax)) < 0.005, tb)
    z = H.req('POST', '/backups', {}); check('backup made', z['size'] > 1000, z)
    check('no console errors', not [e for e in b.errors if '404' not in e], b.errors); m = [x for x in b.miss() if not re.match(r'(PP|OP): |tab\. |r\. |A?\d+ - |\S+$|.*(EUR$|s\. r\. o\.|Vymysl|Pracovná stanica|Dodávka|Vzor|Programátor|účtovník \d|vypis|SK21|dan z prijmov|PDF EN|Peppol XML)|(U\d\d|\d\d) - ', x)]; check('no untranslated texts', not m, m)
    b.close()
finally:
    p.terminate()
print('ALL OK' if ok else 'SOME FAILED'); sys.exit(0 if ok else 1)
