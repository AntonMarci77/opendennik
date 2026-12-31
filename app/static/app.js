/* Denník - webové rozhranie. Čistý JavaScript bez build kroku; všetko ide cez /api/v1. */
'use strict';
const $ = (s, r = document) => r.querySelector(s);
const S = { cid: null, L: null, view: 'dennik', docId: null, jf: {}, vatPeriod: null, tab: {} };      // tab = zvolená karta obrazovky (Nastavenia, Závierka)
const ALL_VIEWS = [['dennik', 'Denník'], ['doklady', 'Doklady'], ['partneri', 'Partneri'], ['saldo', 'Saldokonto'], ['hk', 'Hlavná kniha'], ['rozvrh', 'Účtový rozvrh'], ['majetok', 'Majetok'], ['vozidla', 'Vozidlá'], ['cesty', 'Cestovné náhrady'],
  ['dph', 'DPH'], ['platby', 'Platby daní'], ['zavierka', 'Závierka a daň'], ['zmluvy', 'Zmluvy a kalendáre'], ['nastavenia', 'Nastavenia']];
// Obrazovky podľa roly pri firme: klient má vlastné (doklady a ich stav), čitateľ nemá Nastavenia, ostatní všetko.
const CLIENT_VIEWS = [['kprehlad', 'Prehľad'], ['kfaktury', 'Faktúry'], ['kuhrady', 'Úhrady'], ['kdoklady', 'Dokumenty'], ['platby', 'Platby daní']], STAFF_VIEWS = ['kfaktury', 'kdoklady'];
let VIEWS = ALL_VIEWS;
const myRole = () => (S.L && S.L.me && S.L.me.role) || 'admin';
const isClient = () => ['owner', 'staff'].includes(myRole());
const isAdmin = () => !S.me || S.me.mode === 'single' || !!(S.me.user && S.me.user.admin);
// právo "smie zakladať firmy" (nastavuje správca): používateľ kancelárie, ktorý nie je správcom, si zakladá vlastné firmy - vidí ich len on a správca
const mayAddCompany = () => !!(S.me && S.me.mode === 'login' && S.me.user && !S.me.user.admin && S.me.user.add_companies);
const canPost = () => ['admin', 'accountant', 'full'].includes(myRole());
// Denník a hlavnú knihu na čítanie má klient - majiteľ len pri firme, kde mu ich účtovník zapol (client_books)
// Neplatiteľ bez IČ DPH obrazovku DPH nemá; s IČ DPH (registrácia podľa § 7 alebo § 7a) ju potrebuje
const noVat = () => !!(S.L && S.L.company && !S.L.company.vat_payer && !S.L.company.ic_dph);
const viewsFor = role => roleViews(role).filter(v => v[0] !== 'dph' || !noVat());
const roleViews = role => role === 'owner' ? (S.L && S.L.company.client_books ? [...CLIENT_VIEWS.slice(0, 4), ['kdennik', 'Denník'], ['khk', 'Hlavná kniha'], ...CLIENT_VIEWS.slice(4)] : CLIENT_VIEWS) : role === 'staff' ? CLIENT_VIEWS.filter(v => STAFF_VIEWS.includes(v[0])) : role === 'readonly' ? ALL_VIEWS.filter(v => v[0] !== 'nastavenia') : ALL_VIEWS;

/* Jazykové verzie. Zdrojové texty sú slovenské; v anglickej verzii sa prekladajú až pri vykreslení (h, toast, confirm) podľa slovníkov
   i18n_en.js (rozhranie) a i18n_en_srv.js (hlášky a číselníky zo servera). Kľúč je slovenský text, pri šablóne s miestami {0}, {1}.
   Text skladaný cez + treba zabaliť do tx(), inak ho slovník nenájde. Čísla, dátumy a všetko, čo sa ukladá, ostáva rovnaké v oboch jazykoch. */
const LANG = localStorage.lang === 'en' ? 'en' : 'sk';
const I18N = LANG === 'en' ? Object.assign({}, window.I18N_EN, window.I18N_EN_SRV) : null;
const I18N_SEEN = new Map(), I18N_OUT = new Set(); let I18N_RX = null;
window.I18N_MISS = new Set();      // texty bez prekladu, ktoré sa v anglickej verzii naozaj zobrazili (pomôcka pri dopĺňaní slovníka)
function i18nPatterns() {
  const esc = x => x.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), out = [];
  for (const [k, en] of Object.entries(I18N)) {
    if (!/\{\d+\}/.test(k)) continue;
    const lit = k.replace(/\{\d+\}/g, '');
    if ((lit.match(/\p{L}/gu) || []).length < 3) continue;          // šablóna takmer bez textu by chytila hocičo
    const order = [...k.matchAll(/\{(\d+)\}/g)].map(m => +m[1]);
    out.push([new RegExp('^' + k.split(/\{\d+\}/).map(esc).join('([\\s\\S]*?)') + '$'), en, order, lit.length, (lit.match(/\p{L}/gu) || []).length]);
  }
  return out.sort((a, b) => b[3] - a[3]);
}
function trCore(s, strict) {
  let out = I18N[s];
  if (out !== undefined) { if (out.length > 3) I18N_OUT.add(out); return out; }
  if (!/\p{L}{2}/u.test(s)) return s;
  const ck = (strict ? '1' : '0') + s;
  if (I18N_SEEN.has(ck)) return I18N_SEEN.get(ck);
  for (const [rx, en, order, , letters] of (I18N_RX = I18N_RX || i18nPatterns())) {
    if (strict && letters < 12) continue;       // krátka šablóna (Náklady {0}) by pri vykreslení chytila aj údaje; platí len cez tx()
    const m = rx.exec(s);
    if (m) { out = en.replace(/\{(\d+)\}/g, (_, i) => tr(m[order.indexOf(+i) + 1] ?? '', true)); break; }
  }
  if (out === undefined) { out = s; if (![...I18N_OUT].some(x => s.includes(x))) window.I18N_MISS.add(s); } else if (out.length > 3) I18N_OUT.add(out);
  if (I18N_SEEN.size > 30000) I18N_SEEN.clear();
  I18N_SEEN.set(ck, out);
  return out;
}
function tr(s, strict = true) {
  if (!I18N || typeof s !== 'string' || !s) return s;
  const m = /^(\s*)([\s\S]*?)(\s*)$/.exec(s);
  return m[2] ? m[1] + trCore(m[2], strict) + m[3] : s;
}
const tx = s => tr(s, false);      // výslovný preklad v kóde: text skladaný cez + a krátke šablóny. Meno tx sa nesmie použiť pre lokálnu premennú.
if (I18N) for (const f of ['confirm', 'prompt', 'alert']) { const o = window[f].bind(window); window[f] = (m, ...a) => o(tr(m), ...a); }

/* Dlhý pokyn: text triedy hint dlhší ako HINT_MAX znakov je zbalený - prvá veta je nadpis, zvyšok sa rozbalí kliknutím.
   Čo si používateľ rozbalil, si prehliadač pamätá (podľa obrazovky a textu), takže kto pokyn potrebuje, má ho otvorený stále. */
const HINT_MAX = 140, HINT_ABBR = new Set(['ods', 'pism', 'napr', 'resp', 'tzv', 'max', 'min', 'cca', 'prip', 'str', 'tel', 'art', 'para', 'no', 'e.g', 'i.e', 'incl', 'approx',
  'ing', 'mgr', 'bc', 'mudr', 'mddr', 'mvdr', 'judr', 'phdr', 'rndr', 'pharmdr', 'paeddr', 'thdr', 'thlic', 'icdr', 'dr', 'doc', 'prof', 'phd', 'ph.d', 'csc', 'drsc', 'arch', 'akad', 'mba', 'll.m', 'dis', 'artd', 'dipl', 'nar', 'st', 'ml']);      // skratky bez diakritiky
const hintsOpen = () => { try { return JSON.parse(localStorage.hintsOpen || '[]'); } catch (e) { return []; } };
function firstSentence(text) {      // prvá veta textu; bodka za skratkou, číslom alebo jedným písmenom (s. r. o., § 24 ods. 2) vetu nekončí
  for (const m of text.matchAll(/[.!?]\s+(?=\p{Lu})/gu)) {
    const w = (/(\S+)$/.exec(text.slice(0, m.index)) || [, ''])[1].replace(/^[(„"']+/, '').toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '');
    if (w.length < 2 || /\d$/.test(w) || HINT_ABBR.has(w)) continue;
    return text.slice(0, m.index + 1);
  }
  return text;
}
function longHint(attrs, text) {
  const full = tr(text).trim(); let cut = -1;
  for (const m of full.matchAll(/[.!?]\s+(?=\p{Lu})/gu)) {      // koniec prvej vety: nie za skratkou, číslom ani jedným písmenom (s. r. o., § 24 ods. 2, 1. 1.)
    if (m.index < 12) continue; if (m.index > 170) break;
    const w = (/(\S+)$/.exec(full.slice(0, m.index)) || [, ''])[1].replace(/^[(„"']+/, '').toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '');
    if (w.length < 2 || /\d$/.test(w) || HINT_ABBR.has(w)) continue;
    cut = m.index + 1; break;
  }
  const head = cut > 0 ? full.slice(0, cut) : full.slice(0, 90).replace(/\s+\S*$/, '') + ' …', rest = cut > 0 ? full.slice(cut).trim() : full;
  let key = 0; for (let i = 0; i < text.length; i++) key = (key * 31 + text.charCodeAt(i)) | 0;
  const id = `${S.view}.${key}`, d = document.createElement('details'), s = document.createElement('summary'), b = document.createElement('div');
  d.className = 'hint'; if (attrs.style) d.setAttribute('style', attrs.style); if (attrs.id) d.id = attrs.id; d.open = hintsOpen().includes(id); s.textContent = head; b.textContent = rest; d.append(s, b);
  d.addEventListener('toggle', () => { try { const o = new Set(hintsOpen()); if (d.open) o.add(id); else o.delete(id); localStorage.hintsOpen = JSON.stringify([...o].slice(-200)); } catch (e) { } });
  return d;
}
function h(tag, attrs, ...kids) {
  if ((tag === 'p' || tag === 'span') && attrs && attrs.class === 'hint' && kids.length === 1 && typeof kids[0] === 'string' && kids[0].length > HINT_MAX) return longHint(attrs, kids[0]);
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k === 'html') e.innerHTML = v;
    else if (k === 'href') e.setAttribute(k, withYear(v));
    else if (k === 'value') { e.value = v; if (tag === 'input') e.defaultValue = v; }      // defaultValue = čím pole začínalo (lineEnter podľa neho pozná prázdny riadok)
    else e.setAttribute(k, v === true ? '' : (k === 'title' || k === 'placeholder') ? tr(v) : v);
  }
  for (const k of kids.flat(9)) if (k != null && k !== false) e.append(k.nodeType ? k : document.createTextNode(tr(k)));
  if (e.dataset.key) e.title = [e.title, KEY_HINT[e.dataset.key]].filter(Boolean).join(' - ');      // skratka formulára je vidno v bubline tlačidla
  return e;
}
/* Klávesy formulárov: Ctrl+Enter stlačí hlavné tlačidlo formulára, Esc tlačidlo na zavretie alebo návrat.
   Tlačidlo sa označí 'data-key': 'post' alebo 'esc' a patrí k najbližšiemu rámcu (karta, rozbaľovací blok, náhľad dokladu, obrazovka).
   Od poľa s kurzorom sa hľadá smerom von; v rámci s viacerými formulármi platí prvé označené tlačidlo za poľom, jediné platí vždy.
   Zmazanie, uzávierka, obnova zo zálohy a iné kroky, ktoré sa nedajú vziať späť, sa neoznačujú. */
const KEY_HINT = { post: 'Ctrl+Enter', esc: 'Esc' }, KEY_SCOPE = '.card, details, #pane, #main';
function keyButton(from, key) {
  const own = s => [...s.querySelectorAll(`button[data-key=${key}]`)].filter(b => !b.disabled && b.getClientRects().length && b.closest(KEY_SCOPE) === s);
  const first = from && from.closest && from.closest(KEY_SCOPE);
  if (!first) { const bs = own($('#pane').classList.contains('open') ? $('#pane') : $('#main')); return bs.length === 1 ? bs[0] : null; }      // kurzor nie je v žiadnom poli
  for (let s = first; s; s = s.parentElement && s.parentElement.closest(KEY_SCOPE)) {
    const bs = own(s);
    if (bs.length) return bs.find(b => from.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) || (bs.length === 1 ? bs[0] : null);
  }
  return null;
}
// rozpísaný formulár: Esc a tlačidlo Späť sa najprv opýtajú (príznak nastavuje písanie do poľa, nové vykreslenie ho zruší)
const isDirty = s => !!s && [s, ...s.querySelectorAll(KEY_SCOPE)].some(x => x._dirty);
const leaveOk = el => !isDirty(el && el.closest(KEY_SCOPE)) || confirm('Formulár má rozpísané údaje, ktoré sa neuložia. Zavrieť ho?');
document.addEventListener('input', e => { const s = e.target.closest && e.target.closest(KEY_SCOPE); if (s) s._dirty = true; });
/* Odchod z obrazovky (menu, Alt+číslo, iná firma, iný rok, Späť v prehliadači, zatvorenie karty): rozpísaný formulár - časť obrazovky,
   do ktorej sa písalo a ktorá má viditeľné tlačidlo na uloženie - sa nezahodí bez otázky. Filtre a hľadanie formulárom nie sú. */
const dirtyForm = root => !!root && [root, ...root.querySelectorAll(KEY_SCOPE)].some(x => x._dirty && [...x.querySelectorAll('button[data-key=post]')].some(b => b.getClientRects().length));
const leaveMain = pane => !(dirtyForm($('#main')) || pane && $('#pane').classList.contains('open') && dirtyForm($('#pane'))) || confirm('Formulár má rozpísané údaje, ktoré sa neuložia. Odísť z neho?');
window.addEventListener('beforeunload', e => { if (dirtyForm($('#main'))) { e.preventDefault(); e.returnValue = ''; } });
// Enter v riadku tabuľky formulára: ďalší riadok, na poslednom nový (prázdny posledný riadok ďalší nepridá)
function lineEnter(e, tb, addLine) {
  if (e.key !== 'Enter' || e.ctrlKey || e.altKey || e.target.tagName !== 'INPUT' || e.target.closest('tbody') !== tb) return;
  e.preventDefault(); const row = e.target.closest('tr'), next = row.nextElementSibling;
  if (!next && ![...row.querySelectorAll('input')].some(i => i.value.trim() && i.value !== i.defaultValue)) return;
  if (!next) addLine(); (row.nextElementSibling.querySelector('input') || e.target).focus();
}
const fmt = n => (n == null || n === '') ? '' : (Math.abs(Number(n)) < 0.005 ? 0 : Number(n)).toLocaleString('sk-SK', { minimumFractionDigits: 2, maximumFractionDigits: 2 });      // -0,00 sa ukáže ako 0,00
const fmt0 = n => Number(n || 0).toLocaleString('sk-SK', { maximumFractionDigits: 0 });
const dsk = d => d ? d.split('-').reverse().join('.') : '';
/* Čísla: medzery a apostrof oddeľujú tisíce; pri bodke aj čiarke je desatinná tá posledná (1.234,50 aj 1,234.50 = 1234,5);
   jediná bodka alebo čiarka je desatinná, opakovaná oddeľuje tisíce (1.234.567). Čo sa takto prečítať nedá, je NaN - nesmie sa
   potichu skrátiť (parseFloat urobil z 1.234,50 sumu 1,23). Rovnaké pravidlo má server (ledger.to_num). */
function parseNum(s) {
  let t = String(s ?? '').replace(/[\s\u00a0\u202f']/g, '');
  if (!t) return NaN;
  const sign = t[0] === '-' ? -1 : 1; if ('+-'.includes(t[0])) t = t.slice(1);
  const grp = sep => new RegExp('^\\d{1,3}(\\' + sep + '\\d{3})+$');
  let whole = t, frac = '';
  if (t.includes('.') && t.includes(',')) {
    const dec = t.lastIndexOf('.') > t.lastIndexOf(',') ? '.' : ',', ts = dec === '.' ? ',' : '.';
    whole = t.slice(0, t.lastIndexOf(dec)); frac = t.slice(t.lastIndexOf(dec) + 1);
    if (!grp(ts).test(whole)) return NaN; whole = whole.split(ts).join('');
  } else for (const sep of ['.', ',']) {
    const parts = t.split(sep); if (parts.length < 2) continue;
    if (parts.length === 2) [whole, frac] = parts; else { if (!grp(sep).test(t)) return NaN; whole = parts.join(''); }
  }
  if (!/^\d*$/.test(whole) || !/^\d*$/.test(frac) || !(whole || frac)) return NaN;
  return sign * parseFloat(`${whole || 0}.${frac || 0}`);
}
/* jediná bodka, pred ňou jedna až tri číslice (nie nula) a za ňou presne tri (1.200, 25.000): tisíce, alebo desatiny? Program neháda,
   uloženie zastaví s otázkou. 1200, 1 200, 1,20, 1.200,50 aj 0.125 sú jednoznačné. Rovnaké pravidlo má server (ledger._doubt). */
function numDoubt(s) {
  const m = /^[+-]?([1-9]\d{0,2})\.(\d{3})$/.exec(String(s ?? '').replace(/[\s\u00a0\u202f']/g, ''));
  return m ? tx(`Neurčité číslo ${String(s).trim()}: bodka môže oddeľovať tisíce aj desatinné miesta - napíš ${m[1] + m[2]} alebo ${m[1] + ',' + m[2].replace(/0+$/, '').padEnd(2, '0')}`) : '';
}
class InputError extends Error { }        // chyba vstupu zistená v prehliadači (toast ukáže volajúci), nie odpoveď servera
/* číslo z formulára pri ukladaní: prázdne = 0; znak meny, % a ",-" na konci sa odpustia. Čo sa prečítať nedá, sa NESMIE uložiť
   ako 0 (z "1 200,- €" bola cena 0, z "2 hod" množstvo 1) - vyhodí InputError; kto ju nechytí sám, tomu ju ukáže spoločný odchyt nižšie */
function num(s) {
  let t = String(s ?? '').trim(); if (t === '') return 0;
  t = t.replace(/\s*(€|eur|%)$/i, '').replace(/[,.]-+$/, '');
  if (numDoubt(t)) throw new InputError(numDoubt(t));
  const v = parseNum(t); if (isNaN(v)) throw new InputError(tx(`Neplatné číslo: ${s}`));
  return v;
}
const numSoft = s => { try { return num(s); } catch (e) { return 0; } };       // len pre priebežné súčty pri písaní, nikdy pre ukladanie
window.addEventListener('unhandledrejection', e => { if (e.reason instanceof InputError) { e.preventDefault(); toast(e.reason.message, true); } });
window.addEventListener('error', e => { if (e.error instanceof InputError) { e.preventDefault(); toast(e.error.message, true); } });
// suma v eurách: prázdna = 0, inak presne čitateľné číslo s najviac dvomi desatinnými miestami (1,234 je preklep, nie 1,23)
function money(s) {
  if (String(s ?? '').trim() === '') return 0;
  if (numDoubt(s)) throw new InputError(numDoubt(s));
  const v = parseNum(s);
  if (isNaN(v)) throw new InputError(tx(`Neplatná suma: ${s}`));
  if (Math.abs(Math.round(v * 100) - v * 100) > 1e-6) throw new InputError(tx(`Suma ${s} má viac ako dve desatinné miesta - preklep?`));
  return v;
}
// kód DPH len z číselníka (v jeho presnom tvare); neznámy kód by riadok potichu vynechal z priznania aj KV
const vatCanon = v => { v = String(v || '').trim(); if (!v) return v; const c = S.L.vat_codes.find(x => x.code.toUpperCase() === v.toUpperCase()); if (!c) throw new InputError(tx(`Neznámy kód DPH: ${v}`)); return c.code; };
// partner, stredisko a zákazka napísané rukou: nový záznam v číselníku vznikne len po potvrdení (inak z "Vzorový pren" vznikol nový partner)
function confirmNew(v) {
  const low = x => String(x || '').trim().toLowerCase(), uniq = x => [...new Set([].concat(x || []).map(y => String(y || '').trim()).filter(Boolean))];
  const p = String(v.partner || '').trim();
  if (p && !S.L.partners.some(x => low(x.name) === low(p)) && !confirm(tx(`Partner „${p}“ nie je v adresári partnerov. Založiť nového partnera?`))) return false;
  for (const code of uniq(v.center)) if (!S.L.centers.some(c => c.code === code) && !confirm(tx(`Stredisko „${code}“ nie je v číselníku. Založiť nové stredisko?`))) return false;
  for (const code of uniq(v.project)) if (!S.L.centers.some(c => c.code === code) && !confirm(tx(`Zákazka „${code}“ nie je v číselníku. Založiť novú zákazku?`))) return false;
  return true;
}
// dátum mimo účtovného roka firmy (preklep 2031, 2062 by založil nový číselný rad): len po potvrdení; null = používateľ odmietol
function yearOk(...isos) {
  const y = +S.L.company.year, bad = isos.find(d => d && +String(d).slice(0, 4) !== y);
  // deň a mesiac bez roka dostane bežný rok: 3112 napísané v januári je 31.12. o rok neskôr. Dátum viac ako 31 dní po dnešku sa zapíše len po otázke.
  const lim = new Date(); lim.setDate(lim.getDate() + 31); const p2 = n => String(n).padStart(2, '0'), max = `${lim.getFullYear()}-${p2(lim.getMonth() + 1)}-${p2(lim.getDate())}`;
  const far = isos.find(d => d && d !== bad && String(d) > max);
  if (far && !confirm(tx(`Dátum ${dsk(far)} je v budúcnosti, viac ako mesiac od dnes. Zapísať ho napriek tomu?`))) return null;
  if (!bad) return {};
  if (priorDate(bad)) return confirm(tx(`Dátum ${dsk(bad)} je pred prvým účtovným rokom vedeným v programe: riadok nebude vo výkazoch žiadneho roka. Správne je zapísať dátum účtovania v roku ${S.L.company.books_from.slice(0, 4)}. Zapísať starý dátum napriek tomu?`)) ? { other_year: true } : null;
  return confirm(tx(`Dátum ${dsk(bad)} je mimo účtovného roka ${y}. Zapísať ho napriek tomu?`)) ? { other_year: true } : null;
}
function toast(msg, err) { const t = $('#toast'); t.textContent = tr(typeof msg === 'string' ? msg : String(msg)); t.className = err ? 'err' : ''; t.style.display = 'block'; clearTimeout(toast.t); toast.t = setTimeout(() => t.style.display = 'none', err ? 7000 : 2500); }

const STALE = 'Zatvor všetky okná start.bat (prípadne ukonči python.exe v Správcovi úloh), spusti start.bat znova a obnov stránku.';
const NOLINE = 'Server je nedostupný. Skontroluj pripojenie na internet a skús to o chvíľu; ak to trvá, povedz to správcovi.', LOST = new Map();
// rada „zatvor okná start.bat“ patrí len programu spustenému na vlastnom počítači. Na serveri (prihlasovanie, alebo adresa iná než tento počítač -
// aj skôr, než sa stihne načítať /me) sa radí pripojenie a správca.
const office = () => !!(S.me && S.me.mode === 'login') || !/^(localhost|127\.0\.0\.1|\[::1\])$/.test(location.hostname);
const RELOAD = 'Obnov stránku (Ctrl+F5); ak to trvá, povedz to správcovi.';
// kľúč formulára (alebo nového riadka): ide s každým pokusom o uloženie, server podľa neho spozná opakovanie po stratenej odpovedi (main._seen)
const reqId = () => [...crypto.getRandomValues(new Uint8Array(16))].map(x => x.toString(16).padStart(2, '0')).join('');
function fatal(msg) { let b = $('#fatal'); if (!b) { b = h('div', { id: 'fatal', class: 'warnbox', style: 'margin:12px;font-size:14px' }); $('#wrap').before(b); } b.textContent = tr(msg); }

/* Pracovný rok: pri prihlasovaní má každý používateľ pri každej firme vlastný. Rok obrazovky ide s každou požiadavkou (hlavička x-year,
   v obyčajnom odkaze x_year), takže export, tlačidlo ani zápis nikdy nepoužije rok, ktorý si medzitým zvolil kolega. Zvolený rok drží záložka
   (sessionStorage) a pri používateľovi server. Režim jedného používateľa má rok firmy ako doteraz, klient bežný kalendárny rok (dá ho server). */
const ownYear = () => !!(S.me && S.me.mode === 'login' && S.me.user) && !isClient(), yearKey = cid => `year/${S.me.user.login}/${cid}`;
function yearFor(path) {
  const cid = (/^(?:\/api\/v1)?\/c\/(\d+)(?:\/|\?|$)/.exec(path) || [])[1];
  if (!cid || !S.me || S.me.mode !== 'login' || !S.me.user) return null;
  if (S.L && S.L.company.id === +cid) return ownYear() ? S.L.company.year : null;
  try { return +sessionStorage[yearKey(cid)] || null; } catch (e) { return null; }
}
const hdrs = path => { const y = yearFor(path); return { 'x-user': encodeURIComponent(localStorage.user || ''), ...(S.restored ? { 'x-restored': S.restored } : {}), ...(y ? { 'x-year': String(y) } : {}) }; };
const withYear = url => { const y = yearFor(url); return y ? `${url}${url.includes('?') ? '&' : '?'}x_year=${y}` : url; };
async function setYear(y) {      // prepnutie roka v hlavičke alebo v Nastaveniach
  if (!ownYear()) await api('PATCH', C(''), { year: y });
  else { await api('PUT', C('/my-year'), { year: y }); try { sessionStorage[yearKey(S.cid)] = y; } catch (e) { } S.L.company.year = y; S.refY = null; }
  await boot();
}

async function api(method, path, body, raw, meta) {
  const opt = { method, headers: hdrs(path) };
  if (meta && meta.ver != null) opt.headers['x-ver'] = String(meta.ver); if (meta && meta.doc != null) opt.headers['x-doc-ver'] = String(meta.doc);      // stav, ktorý obrazovka ukazuje (staleBox)
  if (meta && meta.sure) opt.headers['x-go-on'] = '1';
  if (meta && 'seen' in meta) opt.headers['x-seen'] = encodeURIComponent(JSON.stringify(meta.seen ?? null));      // hodnoty záznamu, ako ich obrazovka ukazuje (main._shown): rozvrh, banka, pokladnice, zámok, rady, daňové evidencie
  if (raw) opt.body = body; else if (body !== undefined) { opt.body = JSON.stringify(body); opt.headers['content-type'] = 'application/json'; }
  // server, ktorý neodpovedá alebo je z iného spustenia, sa musí ukázať na obrazovke - nie ostať ako prázdna stránka
  const ctl = new AbortController(), timer = setTimeout(() => ctl.abort(), raw ? 120000 : /\/(read|propose)(\?|$)/.test(path) ? 180000 : 30000);      // čítanie a návrh čakajú na model
  // zápis, na ktorý neprišla odpoveď, mohol prebehnúť: to isté stlačenie s tým istým obsahom pošle ten istý kľúč a server zápis nezopakuje
  const write = method !== 'GET' && !raw && !/\/(calc|preview)(\?|$)/.test(path), sig = write ? `${method} ${path} ${opt.body || ''}` : ''; if (write) opt.headers['x-req-id'] = LOST.get(sig) || reqId();
  let r;
  try { r = await fetch('/api/v1' + path, { ...opt, signal: ctl.signal }); }
  catch (e) { if (write) { LOST.set(sig, opt.headers['x-req-id']); if (LOST.size > 50) LOST.delete(LOST.keys().next().value); }
    fatal((body && body.req_id ? tx('Odpoveď servera neprišla. Ulož formulár ešte raz: ak sa doklad už zapísal, druhý raz sa nezapíše. ') : method !== 'GET' ? tx('Odpoveď servera neprišla a nie je isté, či sa zmena uložila. Skôr než uložíš znova, pozri, či záznam už nie je v programe; nezmenený formulár sa druhý raz nezapíše. ') : '')
      + (e.name === 'AbortError' ? tx('Server neodpovedá. ') + (office() ? tr(NOLINE) : tr(STALE)) : office() ? tr(NOLINE) : tx('Server je nedostupný - beží okno start.bat? ') + tr(STALE))); throw e; }
  finally { clearTimeout(timer); }
  LOST.delete(sig);
  const build = r.headers.get('x-build');
  if (!window.BUILD || !build) fatal(tx('Na tejto adrese odpovedá staršie spustenie programu. ') + tr(office() ? RELOAD : STALE));
  else if (build === window.BUILD && r.ok) { const f = $('#fatal'); if (f) f.remove(); }
  else if (build !== window.BUILD) fatal('Program bol medzitým aktualizovaný alebo reštartovaný - obnov stránku (Ctrl+F5).');
  const mark = r.headers.get('x-restored'); if (mark && !S.restored) S.restored = mark;      // obnova zo zálohy: otvorené obrazovky ukazujú doklady, ktorých id už môže patriť inému dokladu
  if (mark && mark !== S.restored) fatal('Program bol medzitým obnovený zo zálohy. Táto obrazovka ukazuje staré údaje a už nič neuloží - obnov stránku (F5).');
  if (r.status === 401 && S.me && S.me.mode === 'login' && !/^\/(login|password)/.test(path)) { if (S.L && (isDirty($('#main')) || isDirty($('#pane')))) reLogin(); else loginScreen(); throw new Error('login'); }      // prihlásenie vypršalo alebo bolo zrušené
  if (!r.ok) { let m = r.statusText, j = {}; try { j = await r.json(); m = j.detail || m; } catch (e) { }
    if (j.ask) {       // otázka servera pred zmenou (main.AskFirst): po súhlase ide tá istá požiadavka znova s potvrdením
      if (!confirm(tr(j.ask))) throw new InputError(tx('Zmena zrušená'));
      return api(method, path, body, raw, { ...(meta || {}), sure: true });
    }
    if (j.conflict) { staleBox(j.conflict, meta || {}); throw Object.assign(new Error(m), { status: 409, conflict: j.conflict }); }
    toast(typeof m === 'string' ? m : JSON.stringify(m), true); throw Object.assign(new Error(m), { status: r.status }); }
  if (meta) meta.h = r.headers;
  const out = await ((r.headers.get('content-type') || '').includes('json') ? r.json() : r.text());
  // úspešný zápis = formulár je uložený, otázka pri odchode by bola planá. Výpočet pri písaní (calc, preview) a odpoveď,
  // ktorá si pýta potvrdenie (needs_confirm), nič neuložili - príznak rozpísaného formulára ostáva.
  if (method !== 'GET' && !/\/(calc|preview)(\?|$)/.test(path) && !(out && out.needs_confirm)) for (const x of [$('#main'), ...$('#main').querySelectorAll(KEY_SCOPE)]) x._dirty = false;
  return out;
}
// zápis, na ktorý sa server môže opýtať (needs_confirm): po súhlase sa pošle znova s force, bez neho sa nič neuloží
async function apiAsk(method, path, body, meta) {
  const r = await api(method, path, body, false, meta); if (!r || !r.needs_confirm) return r;
  if (!confirm(r.needs_confirm.split('\n').map(x => tr(x)).join('\n'))) throw new InputError(tx('Zmena zrušená'));
  return api(method, path, { ...body, force: true }, false, meta);
}
/* Zmena zo zastaranej obrazovky: záznam medzitým zmenil niekto iný, server nič nezapísal. Napísané ostáva, kým si používateľ nenačíta
   aktuálny stav. meta = { ver: počítadlo zmien záznamu, doc: počítadlo dokladu pri jeho riadku, reload: načítanie obrazovky, typed: hodnota bunky denníka }. */
function staleBox(c, meta) {
  const old = $('#stale'), p2 = n => String(n).padStart(2, '0'), t = c.at ? new Date(c.at) : null, at = t ? `${p2(t.getDate())}.${p2(t.getMonth() + 1)}. ${p2(t.getHours())}:${p2(t.getMinutes())}` : '?'; if (old) old.remove();
  const box = h('div', { id: 'stale', class: 'warnbox', style: 'margin:12px;font-size:14px' },
    h('b', {}, c.me ? tx(`Medzitým si to zmenil ty v inom okne alebo na inej obrazovke (${at}).`) : tx(`Medzitým to zmenil(a) ${c.who || tx('iný používateľ')} (${at}).`)), ' ',
    'Nič sa neuložilo. Čo si napísal, ostáva na obrazovke a dá sa skopírovať.', meta.typed ? ` ${tx('Napísaná hodnota:')} ${meta.typed} ` : ' ',
    meta.reload ? h('button', { onclick: async () => { box.remove(); await meta.reload(); } }, 'Načítať aktuálny stav') : null, ' ', h('button', { class: 'sec', onclick: () => box.remove() }, 'Zavrieť'));
  $('#wrap').before(box);
}
const C = p => `/c/${S.cid}${p}`;
// čo obrazovka pri zázname ukazuje (pre hlavičku X-Seen); záznam, ktorý podľa obrazovky neexistuje, je null
const seenOf = (row, keys) => row ? Object.fromEntries(keys.map(k => [k, row[k] ?? null])) : null;

const NOWRAP = new Set(['date', 'date_issue', 'date_due', 'date_tax', 'doc', 'doc_number', 'number', 'code', 'kod', 'vat_code', 'period', 'valid_from', 'plate', 'iban', 'ic_dph', 'year', 'next_due']);      // stĺpce, ktoré sa nezalamujú (dátum, číslo dokladu, kód)
// klient na telefóne: bunka ručne skladanej tabuľky (riadky faktúry) nesie názov stĺpca ako bunky z table()
const kth = t => document.body.classList.contains('client') ? { 'data-th': tr(t) } : {};
function table(cols, rows, opt = {}) {
  // cols: [{k, t, num, f(row)->node|string, cls, raw}]; raw = údaj sa v anglickej verzii neprekladá (riadky zákonných tlačív)
  // klient na telefóne vidí riadok tabuľky ako kartu: názov stĺpca ide do bunky (data-th) a ukáže ho štýl body.client pri úzkej obrazovke
  const client = document.body.classList.contains('client');
  return h('table', {}, h('thead', {}, h('tr', {}, cols.map(c => h('th', { class: (c.num ? 'num ' : '') + (c.hc || '') }, c.t)))),
    h('tbody', {}, rows.map(r => h('tr', { class: (opt.rowClass ? opt.rowClass(r) : '') + (opt.onRow ? ' click' : ''), onclick: opt.onRow ? () => opt.onRow(r) : null },
      cols.map(c => h('td', { class: (c.num ? 'num ' : '') + (NOWRAP.has(c.k) ? 'nw ' : '') + (c.hc ? c.hc + ' ' : '') + (c.cls || ''), 'data-th': client && typeof c.t === 'string' && c.t ? tr(c.t) : null }, c.raw ? document.createTextNode(r[c.k] ?? '') : c.f ? c.f(r) : (c.num ? fmt(r[c.k]) : r[c.k] ?? ''))))),
    opt.foot ? h('tr', { class: 'sum' }, opt.foot.map((x, i) => h('td', { class: typeof x === 'number' ? 'num' : '', 'data-th': client && typeof x === 'number' && cols[i] && typeof cols[i].t === 'string' && cols[i].t ? tr(cols[i].t) : null }, typeof x === 'number' ? fmt(x) : x))) : null));
}

/* Evidencie: spoločný vzor obrazovky.
   ehead: hlavička v jednom riadku - názov, za ním filtre (left), vpravo obdobie a jedno hlavné tlačidlo (right).
   enew: nový záznam ako zbalená karta hneď pod hlavičkou; Insert ju otvorí a postaví kurzor do prvého poľa, Ctrl+Enter uloží, Esc zavrie.
   elist: zoznam, v ktorom šípky hore a dole idú po riadkoch a Enter otvorí kartu riadka (onRow: aj klik myšou; onEnter: len kláves, keď sú
   v riadku zaškrtávacie polia); stĺpec so šírkou má w (px). ehead s back = [názov, funkcia] dá pred názov tlačidlo späť (Esc). */
const ehead = (title, left = [], right = [], back) => h('div', { class: 'bar ehead' }, back ? h('button', { class: 'sec', 'data-key': 'esc', title: 'Esc', onclick: back[1] }, '← ' + tr(back[0])) : null, h('h2', {}, title), left, h('span', { class: 'sp' }), right);
function enew(title, body, open) {
  const d = h('details', { class: 'card enew', open: !!open }, h('summary', {}, title, h('span', { class: 'hint' }, 'Insert')), body);
  d.querySelectorAll('button[data-key=esc]').forEach(b => { b.onclick = () => { if (!leaveOk(b)) return; d.open = false; d._dirty = false; const r = $('#main table.elist tbody tr.click'); if (r) r.focus(); }; });
  return d;
}
function enewOpen() {
  const d = $('#main details.enew'); if (!d) { const b = $('#main .ehead [data-new]'); if (b) b.click(); return !!b; }      // obrazovky, kde nový záznam má vlastný formulár (partner, cestovná náhrada, pokladničný doklad)
  d.open = true; const f = d.querySelector('input:not([type=hidden]), select'); if (f) { f.focus(); if (f.select) f.select(); } d.scrollIntoView({ block: 'nearest' });
  return true;
}
function elist(cols, rows, opt = {}) {
  const t = table(cols, rows, opt); t.classList.add('elist');
  const cg = h('colgroup', {}, cols.map(c => h('col', { style: c.w ? `width:${c.w}px` : '' }))); t.prepend(cg);
  if (cols.some(c => c.w)) t.style.tableLayout = 'fixed';
  const trs = [...t.tBodies[0].rows].filter(r => !r.classList.contains('sum'));
  const enter = opt.onRow || opt.onEnter;
  if (enter) trs.forEach((tr, i) => { tr.tabIndex = 0; tr.classList.add('kb');
    tr.onkeydown = e => { if (e.target !== tr) return;                // písanie v poli riadka riadok neotvára
      if (e.key === 'Enter') { e.preventDefault(); enter(rows[i]); }
      else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); const to = trs[i + (e.key === 'ArrowDown' ? 1 : -1)]; if (to) to.focus(); } }; });
  return t;
}

async function loadLookups() {
  S.L = await api('GET', C('/lookups'));
  const fill = (id, arr) => { const d = $(id); d.innerHTML = ''; arr.forEach(([v, l]) => d.append(h('option', { value: v }, l || ''))); };
  fill('#dl-acct', S.L.accounts.map(a => [a.number, a.name]));
  fill('#dl-synt', S.L.accounts.filter(a => !a.number.includes('.')).map(a => [a.number, a.name]));
  fill('#dl-partner', S.L.partners.map(p => [p.name, p.ic_dph || p.ico || '']));
  fill('#dl-center', S.L.centers.filter(c => c.kind === 'stredisko').map(c => [c.code, c.name]));
  fill('#dl-project', S.L.centers.filter(c => c.kind !== 'stredisko').map(c => [c.code, c.name]));
  fill('#dl-vat', S.L.vat_codes.map(v => [v.code, v.name]));
  fill('#dl-vehicle', (S.L.vehicles || []).map(v => [v.plate, tx(`${v.name || ''} - DPH ${v.vat_pct} %, daňovo ${v.tax_pct} %`)]));
  fill('#dl-kind', ['PS', 'PPD', 'VPD', 'BV', 'MZ', 'ID'].map(k => [k, tx(`nový doklad - ${S.L.kinds[k] || S.L.cash_names[k]}`)]));      // druh v poli Doklad nového riadka denníka
  fill('#dl-dppo', (S.L.dppo_rows || []).map(r => [r.code, `${r.side === 'pp' ? 'PP' : 'OP'}: ${r.text}`]));
}

/* Firma patrí k záložke prehliadača: je v adrese (#3/dennik) a v sessionStorage, takže F5 v jednej záložke neukáže firmu z druhej.
   localStorage.cid je len predvoľba pre novú záložku. */
function hashState() { const m = /^#?(?:(\d+)\/)?([\w-]*)(?:\/([\w-]+))?/.exec(location.hash) || []; return { cid: m[1] ? +m[1] : null, view: m[2] || '', tab: m[3] || '' }; }
function rememberCid(id) { S.cid = +id; try { sessionStorage.cid = S.cid; localStorage.cid = S.cid; } catch (e) { } }
function useCompany(id) { rememberCid(id); history.replaceState(null, '', `#${S.cid}/${S.view}`); boot(); }      // nová alebo demo firma
async function switchCompany(id, view) {
  rememberCid(id); $('#company').value = S.cid;
  // predvoľby nového riadka a filtre patria firme: číslo dokladu z inej firmy by riadok pripojilo k cudziemu dokladu s tým istým číslom
  S.jf = {}; S.newDoc = S.newDate = S.focusNew = null; S.jTail = null; S.payFrom = S.newDocDesk = null; S.quick = null; S.dokQ = '';
  closePane(); await loadLookups(); go(view || (S.view === 'firmy' ? null : S.view));
}

// Prihlásenie: kým nie je založený žiadny používateľ, program beží bez neho (režim jedného používateľa). Potom sa dnu dostane
// len ten, kto má meno a heslo, a vidí len firmy, ktoré má priradené.
function loginScreen(msg, over) {      // over = prihlásenie cez rozpísaný formulár {box, done}, inak celá obrazovka a po prihlásení nové načítanie
  if (!over) { document.body.classList.add('login'); closePane && closePane(); }
  const done = over ? over.done : () => location.reload();
  const L = {}, card = (...kids) => { const c = h('div', { class: 'card', style: 'max-width:340px;margin:60px auto' }, ...kids); over ? over.box.replaceChildren(c) : main(c, termsFoot()); }, lnk = (t, f) => h('a', { class: 'link', style: 'cursor:pointer;font-size:12px', onclick: f }, t);
  const send = async () => {
    let r;
    try { r = await api('POST', '/login', { login: L.login.value, password: L.pwd.value }); } catch (e) { L.pwd.value = ''; L.pwd.focus(); return; }
    if (r && r.step === 'code') return codeStep(r);
    done();
  };
  // nové zariadenie: heslo sedelo, na e-mail odišiel kód; po jeho zadaní si program prehliadač zapamätá
  const codeStep = r => {
    const code = h('input', { placeholder: 'kód z e-mailu', inputmode: 'numeric', autocomplete: 'one-time-code', maxlength: 8, style: 'font-size:18px;letter-spacing:3px;text-align:center', onkeydown: e => { if (e.key === 'Enter') ok(); } });
    const ok = async () => {
      try { await api('POST', '/login/code', { code: code.value }); }
      catch (e) { if (e.status === 410 || e.status === 429) return loginScreen(e.message, over); code.value = ''; code.focus(); return; }
      done();
    };
    card(h('h3', { style: 'margin-top:0' }, 'Overenie nového zariadenia'),
      h('p', {}, tx(`Z tohto prehliadača sa prihlasuješ prvý raz. Na adresu ${r.to} sme poslali kód, platí ${r.minutes} minút. Po jeho zadaní si program prehliadač zapamätá a kód už pýtať nebude.`)),
      h('div', { style: 'display:grid;gap:8px' }, code, h('button', { onclick: ok }, 'Potvrdiť kód'), lnk('Späť na prihlásenie', () => loginScreen(undefined, over))));
    code.focus();
  };
  const forgot = () => {
    const who = h('input', { placeholder: 'prihlasovacie meno alebo e-mail', value: L.login.value, onkeydown: e => { if (e.key === 'Enter') ask(); } });
    const ask = async () => {
      if (!who.value.trim()) return who.focus();
      await api('POST', '/password/forgot', { login: who.value });
      card(h('h3', { style: 'margin-top:0' }, 'Zabudnuté heslo'), h('p', {}, 'Ak taký účet existuje a má uloženú e-mailovú adresu, odkaz na nové heslo je na ceste. Platí 60 minút. Pozri aj priečinok s nevyžiadanou poštou.'), lnk('Späť na prihlásenie', () => loginScreen(undefined, over)));
    };
    card(h('h3', { style: 'margin-top:0' }, 'Zabudnuté heslo'), h('p', { class: 'hint' }, 'Na e-mail uložený pri tvojom účte pošleme odkaz, cez ktorý si nastavíš nové heslo.'),
      h('div', { style: 'display:grid;gap:8px' }, who, h('button', { onclick: ask }, 'Poslať odkaz'), lnk('Späť na prihlásenie', () => loginScreen(undefined, over))));
    who.focus();
  };
  const key = e => { if (e.key === 'Enter') send(); };
  card(h('h3', { style: 'margin-top:0' }, 'Prihlásenie'),
    msg ? h('div', { class: 'warnbox' }, msg) : null,
    S.me && S.me.setup ? h('div', { class: 'warnbox' }, 'Na tomto serveri ešte nie je založený žiadny používateľ. Prvého správcu založí ten, kto server spravuje, príkazom tools/admin.py priamo na serveri.') : null,
    h('div', { style: 'display:grid;gap:8px' }, L.login = h('input', { placeholder: 'prihlasovacie meno', autocomplete: 'username', onkeydown: key }),
      L.pwd = h('input', { type: 'password', placeholder: 'heslo', autocomplete: 'current-password', onkeydown: key }), h('button', { onclick: send }, 'Prihlásiť'),
      S.me && S.me.mail ? lnk('Zabudnuté heslo', forgot) : null));
  L.login.focus();
}
// Pod prihlasovacou kartou: odkaz na podmienky používania a riadok prevádzkovateľa (oboje nastavuje správca v Nastavenia - Kancelária; bez nastavenia nič)
function termsFoot() {
  const T = S.me && S.me.terms; if (!T || !(T.file || T.operator)) return null;
  return h('div', { class: 'loginfoot' }, T.file ? h('a', { href: '/api/v1/terms/file', target: '_blank', rel: 'noopener' }, 'Podmienky používania a ochrana údajov') : null, T.operator ? h('div', {}, document.createTextNode(T.operator)) : null);
}
// Prvé prihlásenie alebo nová verzia podmienok: používateľ ich raz potvrdí; majiteľ firmy má pri každej svojej firme nezaškrtnuté potvrdenie za firmu.
function termsScreen() {
  document.body.classList.add('login');
  const T = S.me.terms, row = 'display:flex;gap:8px;align-items:flex-start;font-size:13px;color:var(--ink);margin:8px 0', ok = h('input', { type: 'checkbox', style: 'margin-top:2px' });
  const firms = (T.companies || []).map(c => [c, h('input', { type: 'checkbox', style: 'margin-top:2px' })]);
  const send = async () => {
    if (T.needs && !ok.checked) { ok.focus(); return toast('Bez potvrdenia podmienok sa v programe nedá pokračovať', true); }
    try { await api('POST', '/me/terms', { version: T.version, companies: firms.filter(([, b]) => b.checked).map(([c]) => c.id) }); } catch (e) { return; }
    location.reload();
  };
  main(h('div', { class: 'card', style: 'max-width:520px;margin:60px auto' }, h('h3', { style: 'margin-top:0' }, 'Podmienky používania a ochrana údajov'),
    h('p', {}, tx(`Verzia ${T.version}`) + (T.effective ? tx(`, účinná od ${dsk(T.effective)}`) : '') + '. ', h('a', { href: '/api/v1/terms/file', target: '_blank', rel: 'noopener' }, 'Otvoriť podmienky (PDF)')),
    T.needs ? h('label', { style: row }, ok, h('span', {}, 'Prečítal(a) som si podmienky používania a súhlasím s nimi'))
      : h('p', { class: 'hint' }, 'Podmienky máš potvrdené. Ostáva potvrdenie za firmu, pri ktorej si majiteľom.'),
    firms.length ? [h('p', { class: 'hint' }, 'Potvrdenie za firmu je nepovinné. Nezaškrtávaj ho, ak už máš o spracúvaní údajov s účtovnou kanceláriou zmluvu.'),
      firms.map(([c, b]) => h('label', { style: row }, b, h('span', {}, tx(`Potvrdzujem za firmu ${c.name} časť Potvrdenie za firmu`))))] : null,
    h('div', { style: 'display:grid;gap:8px;margin-top:12px' }, h('button', { 'data-key': 'post', onclick: send }, 'Potvrdiť a pokračovať'),
      h('a', { class: 'link', style: 'cursor:pointer;font-size:12px', onclick: async () => { await api('POST', '/logout'); location.hash = ''; location.reload(); } }, 'Odhlásiť'))), termsFoot());
  (T.needs ? ok : firms[0][1]).focus();
}
/* Prihlásenie skončilo pri rozpísanom formulári (vypršalo, odhlásenie v inej karte, zmena hesla): prihlasovacia karta prekryje obrazovku,
   formulár pod ňou ostane a po prihlásení toho istého používateľa sa ukáže tak, ako bol napísaný. Nič sa neposiela samo, uloží ho používateľ. */
function reLogin() {
  if ($('#relogin')) return;
  const box = h('div', { id: 'relogin' }), under = [$('header'), $('#wrap')], who = S.me.user && S.me.user.login;
  const done = async () => {
    let me = null; try { me = await (await fetch('/api/v1/me')).json(); } catch (e) { }
    if (!me || !me.user || me.user.login !== who) { [$('#main'), ...$('#main').querySelectorAll(KEY_SCOPE)].forEach(x => { x._dirty = false; }); location.reload(); return; }      // iný používateľ: cudzí formulár mu neostane
    S.me = me; box.remove(); under.forEach(e => { e.inert = false; }); toast('Si znova prihlásený. Formulár ostal, ako si ho napísal - ulož ho ešte raz.');
  };
  under.forEach(e => { e.inert = true; }); document.body.append(box);
  loginScreen('Prihlásenie vypršalo a posledný zápis sa neuložil. Po prihlásení nájdeš formulár tak, ako si ho napísal.', { box, done });
}
// Nové heslo cez odkaz z e-mailu (#reset=token): po uložení je používateľ prihlásený a prehliadač zapamätaný.
function resetScreen(token) {
  document.body.classList.add('login');
  const f = () => h('input', { type: 'password', autocomplete: 'new-password' }), n1 = f(), n2 = f(), home = () => { history.replaceState(null, '', location.pathname); location.reload(); };
  const save = async () => {
    if (n1.value !== n2.value) return toast('Nové heslo sa v oboch poliach nezhoduje', true);
    try { await api('POST', '/password/reset', { token, password: n1.value }); } catch (e) { return; }
    home();
  };
  main(h('div', { class: 'card', style: 'max-width:340px;margin:60px auto' }, h('h3', { style: 'margin-top:0' }, 'Nové heslo'),
    h('div', { style: 'display:grid;gap:8px' }, h('label', {}, 'Nové heslo (aspoň 10 znakov)', n1), h('label', {}, 'Nové heslo ešte raz', n2), h('button', { onclick: save }, 'Uložiť heslo a prihlásiť'),
      h('a', { class: 'link', style: 'cursor:pointer;font-size:12px', onclick: home }, 'Späť na prihlásenie'))));
  n1.focus();
}
function headUser() {
  const w = $('#whoami'), box = $('#userbox'), docs = $('header a[href="/docs"]'); w.innerHTML = '';
  if (docs) docs.style.display = isAdmin() ? '' : 'none';
  if (!S.me || S.me.mode !== 'login') return;
  box.style.display = 'none';
  const out = async () => { await api('POST', '/logout'); location.hash = ''; location.reload(); };
  if (!$('#hmenu')) $('#lang').after(h('details', { id: 'hmenu' }, h('summary', { title: 'Ponuka' }, '☰'), h('div', { class: 'hm' },          // telefón klienta: meno, jazyk, heslo a odhlásenie pod jedným tlačidlom
    h('div', { class: 'hint', style: 'padding:6px 10px' }, document.createTextNode(S.me.user.name)), h('a', { onclick: () => { $('#hmenu').open = false; vHeslo(); } }, 'Zmeniť heslo'),
    h('a', { onclick: () => { localStorage.lang = LANG === 'en' ? 'sk' : 'en'; location.reload(); } }, LANG === 'en' ? 'Slovensky' : 'English'), h('a', { onclick: out }, 'Odhlásiť'))));
  w.append(Object.assign(h('span', { style: 'color:#9fb3ad' }, S.me.user.name), { title: `${S.me.user.name} (${S.me.user.login})` }), ' ',
    h('a', { style: 'color:#9fb3ad;cursor:pointer;text-decoration:underline', onclick: () => vHeslo() }, 'Zmeniť heslo'), ' ',
    h('a', { style: 'color:#9fb3ad;cursor:pointer;text-decoration:underline', onclick: async () => { await api('POST', '/logout'); location.hash = ''; location.reload(); } }, 'Odhlásiť'));
}
async function boot() {
  try { S.me = await (await fetch('/api/v1/me')).json(); } catch (e) { S.me = null; }
  { const lg = $('#lang'); lg.value = LANG; lg.onchange = () => { localStorage.lang = lg.value; location.reload(); }; }      // jazyk sa dá prepnúť už na prihlásení
  { const rm = location.hash.match(/^#reset=([\w-]+)/); if (rm && S.me && S.me.mode === 'login') return resetScreen(rm[1]); }
  if (S.me && S.me.mode === 'login' && !S.me.user) return loginScreen();
  if (S.me && S.me.user && S.me.terms && S.me.terms.file && (S.me.terms.needs || (S.me.terms.companies || []).length)) { headUser(); return termsScreen(); }
  document.body.classList.remove('login'); headUser();
  let cs = await api('GET', '/companies');
  if (!cs.length && isAdmin()) return welcomeScreen();
  if (!cs.length && mayAddCompany()) { document.body.classList.add('login'); const k = newCompanyCard(true); k.style.cssText = 'max-width:620px;margin:60px auto';
    main(h('p', { class: 'hint', style: 'max-width:620px;margin:60px auto -48px' }, 'K tomuto prihláseniu zatiaľ nie je priradená žiadna firma. Môžeš si založiť vlastnú.'), k); const f = k.querySelector('input'); if (f) f.focus(); return; }
  if (!cs.length) { document.body.classList.add('login'); return main(h('div', { class: 'card', style: 'max-width:460px;margin:60px auto' }, 'K tomuto prihláseniu zatiaľ nie je priradená žiadna firma. Prístup k firme nastaví správca kancelárie.')); }
  const sel = $('#company'); sel.innerHTML = ''; S.companies = cs; sel.title = tx('Firma (Ctrl+K = hľadať podľa názvu alebo IČO)');
  cs.forEach(c => sel.append(h('option', { value: c.id }, c.name)));
  let ss = null; try { ss = +sessionStorage.cid; } catch (e) { }
  rememberCid([hashState().cid, ss, +localStorage.cid].find(id => id && cs.some(c => c.id === id)) || cs[0].id);
  S.newDoc = S.newDate = null;
  sel.value = S.cid;
  const u = $('#user'); u.value = localStorage.user || ''; u.onchange = () => { localStorage.user = u.value.trim(); };
  const lg = $('#lang'); lg.value = LANG; lg.onchange = () => { localStorage.lang = lg.value; location.reload(); };
  if (I18N && !boot.done) {          // pevné texty hlavičky z index.html
    boot.done = true; document.documentElement.lang = 'en';
    document.querySelectorAll('header [title]:not(#whoami span)').forEach(e => { e.title = tr(e.title); });
    document.querySelectorAll('header [placeholder]').forEach(e => { e.placeholder = tr(e.placeholder); });
    document.querySelectorAll('header [data-t]').forEach(e => { e.textContent = tr(e.textContent); });
  }
  sel.onchange = () => { if (leaveMain(true)) switchCompany(sel.value); else sel.value = S.cid; };
  await loadLookups();
  $('#brand').onclick = () => { if (S.L && leaveMain()) go('firmy'); };
  // po prihlásení s viacerými firmami sa začína prehľadom firiem; s jednou firmou alebo bez prihlasovania rovno v nej
  const hs = hashState();
  go(hs.view || (S.me && S.me.mode === 'login' && cs.length > 1 ? 'firmy' : viewsFor(myRole())[0][0]), hs.view && hs.tab ? hs.tab : undefined);
}

// Hlavička sa zmestí na 1366 px: sedem obrazoviek priamo, ostatné pod Evidencie. Alt+1 až Alt+9 prepína obrazovky, Ctrl+K hľadá firmu.
const NAV_MAIN = ['dennik', 'doklady', 'saldo', 'hk', 'dph', 'zavierka', 'nastavenia'], NAV_KEYS = ['dennik', 'doklady', 'saldo', 'hk', 'dph', 'zavierka', 'partneri', 'rozvrh', 'nastavenia'];
async function nav() {
  const pend = isClient() ? [] : await api('GET', C('/documents?status=inbox,proposed'));
  const n = $('#nav'); n.innerHTML = '';
  const link = ([k, t]) => { const key = NAV_KEYS.indexOf(k) + 1; return h('a', { class: S.view === k ? 'on' : '', title: key ? `Alt+${key}` : null, onclick: () => { if (leaveMain()) { if (k === 'doklady' && $('#wrap').classList.contains('docs')) closePane(); go(k); } } }, t,
    k === 'doklady' && pend.length ? h('span', { class: 'n' }, pend.length) : null); };
  const c = S.L.company, p = $('#period'), d2 = x => `${x.slice(8, 10)}.${x.slice(5, 7)}.${x.slice(2, 4)}`;
  document.body.classList.toggle('client', isClient());
  if (isClient()) { VIEWS.forEach(v => n.append(link(v)));
    // telefón: dolná lišta ukazuje prvé štyri obrazovky, ostatné sú pod „Viac“ (na širokej obrazovke sú všetky v hlavičke a „Viac“ sa neukáže)
    const more = VIEWS.slice(4), on = more.find(v => v[0] === S.view); n.classList.toggle('many', more.length > 0);
    if (more.length) n.append(h('details', { class: 'more kmore' + (on ? ' on' : '') }, h('summary', {}, on ? tr(on[1]) : 'Viac'), h('div', { class: 'menu' }, more.map(link))));
    if (p) { p.innerHTML = ''; p.append(h('span', { class: 'tag' }, c.year)); } return; }
  VIEWS.filter(v => NAV_MAIN.includes(v[0]) && v[0] !== 'nastavenia').forEach(v => n.append(link(v)));
  const rest = VIEWS.filter(v => !NAV_MAIN.includes(v[0])), cur = rest.find(v => v[0] === S.view), set = VIEWS.find(v => v[0] === 'nastavenia');
  n.append(h('details', { class: 'more' + (cur ? ' on' : '') }, h('summary', {}, cur ? tr(cur[1]) : 'Evidencie'), h('div', { class: 'menu' }, rest.map(link))), set ? link(set) : null);
  // rok a zámky sú vidieť stále: účtovný rok firmy (dá sa prepnúť), zamknuté obdobie a uzavreté obdobie DPH
  if (p) { p.innerHTML = ''; p.append(...[h('select', { title: ownYear() ? 'Tvoj pracovný rok pri tejto firme - ostatným používateľom sa nemení' : 'Účtovný rok firmy', disabled: !canPost() && !ownYear(), onchange: async e => { if (!leaveMain(true)) { e.target.value = c.year; return; } await setYear(+e.target.value); } }, [c.year - 1, c.year, c.year + 1].map(y => h('option', { value: y, selected: y === c.year }, y))),
    S.L.provisional_opening ? h('span', { class: 'tag w', title: 'Predošlý rok má zápisy a nie je uzavretý. Počiatočné stavy tohto roka sú predbežné: súvahové účty z konečných stavov predošlého roka, jeho výsledok na účte 431. Po uzavretí predošlého roka ich nahradí doklad počiatočných stavov.' }, 'PS predbežné') : null,
    c.locked_until ? h('span', { class: 'tag', title: 'Zamknuté obdobie: do tohto dňa sa neúčtuje nič' }, tx(`zámok ${d2(c.locked_until)}`)) : null,
    c.vat_locked_until ? h('span', { class: 'tag', title: 'Uzavreté obdobie DPH: do tohto dňa sa neúčtuje nič, čo mení DPH' }, `DPH ${c.vat_locked_until.slice(5, 7)}/${c.vat_locked_until.slice(2, 4)}`) : null].filter(Boolean)); }
}
document.addEventListener('click', e => { document.querySelectorAll('nav details.more[open], details.menu[open], #hmenu[open]').forEach(d => { if (!d.contains(e.target)) d.open = false; }); });
// Ctrl+K: firma podľa názvu, IČO alebo IČ DPH (pri stovkách firiem je zoznam v hlavičke pomalý)
function firmFinder() {
  if ($('#finder')) return;
  const plain = x => (x || '').toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, ''), cs = S.companies || [];
  const box = h('div', { id: 'finder' }), inp = h('input', { placeholder: 'názov firmy, IČO alebo IČ DPH' }), list = h('div');
  let m = [], at = 0;
  const close = () => box.remove(), pick = c => { close(); if (c && (c.id !== S.cid || S.view === 'firmy') && leaveMain(true)) switchCompany(c.id); };      // z Moje firmy otvorí aj práve vybranú firmu
  const draw = () => { const q = plain(inp.value.trim()); m = cs.filter(c => !q || plain(c.name).includes(q) || (c.ico || '').startsWith(q) || plain(c.ic_dph).includes(q)).slice(0, 10); at = Math.min(at, Math.max(m.length - 1, 0));
    list.innerHTML = ''; m.forEach((c, i) => list.append(h('div', { class: 'opt' + (i === at ? ' on' : ''), onmousedown: e => { e.preventDefault(); pick(c); } }, c.name, c.ico ? h('span', { class: 'hint' }, ' ' + c.ico) : null)));
    if (!m.length) list.append(h('div', { class: 'hint', style: 'padding:6px 8px' }, 'Žiadna firma nevyhovuje.')); };
  inp.oninput = () => { at = 0; draw(); };
  inp.onkeydown = e => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); } else if (e.key === 'Enter') { e.preventDefault(); pick(m[at]); }
    else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); at = Math.max(0, Math.min(m.length - 1, at + (e.key === 'ArrowDown' ? 1 : -1))); draw(); } };
  inp.onblur = () => setTimeout(close, 120);
  box.append(inp, list); document.body.append(box); draw(); inp.focus();
}
// Karty obrazovky: zvolená karta je v adrese (#firma/obrazovka/karta), takže ju drží F5 aj Alt+šípka; go(v) bez karty ostáva na poslednej
const tabBar = (view, tabs, cur) => h('span', { class: 'seg' }, tabs.map(([k, t]) => h('button', { class: k === cur ? 'on' : '', onclick: () => go(view, k) }, t)));
function go(v, tab) {
  S.small = false;
  if ($('#stale')) $('#stale').remove();
  VIEWS = viewsFor(myRole());
  if (v === 'firmy') { S.view = 'firmy'; location.hash = `${S.cid}/firmy`; document.title = tr('Moje firmy'); closePane(); nav(); return vFirmy(); }
  S.view = VIEWS.some(x => x[0] === v) ? v : VIEWS[0][0]; if (tab !== undefined) S.tab[S.view] = tab || null;
  location.hash = `${S.cid}/${S.view}` + (S.tab[S.view] ? '/' + S.tab[S.view] : '');
  document.title = `${S.L.company.name} - ${tr(VIEWS.find(x => x[0] === S.view)[1])} ${S.L.company.year}`;      // záložky s rôznymi firmami sa dajú rozlíšiť
  nav(); ({ dennik: vDennik, doklady: vDoklady, partneri: vPartneri, saldo: vSaldo, hk: vHK, rozvrh: vRozvrh, majetok: vMajetok, vozidla: vVozidla, cesty: () => vCesty(), dph: vDPH, platby: vPlatby, zavierka: vZavierka, zmluvy: vZmluvy, nastavenia: vNastavenia, kdoklady: vKlientDoklady, kprehlad: vKlientPrehlad, kfaktury: vKlientFaktury, kuhrady: vKlientUhrady, kdennik: vKlientDennik, khk: () => vKlientHK() })[S.view](); placePane(); }
const main = (...k) => { const m = $('#main'); m.innerHTML = ''; m._dirty = false; m.ondragover = m.ondragleave = m.ondrop = null; m.classList.remove('dropping'); m.append(...k.flat(9).filter(Boolean)); };

/* ------------------------------------------------------------------ denník */
const JCOLS = [
  { k: 'date', t: 'Dátum', w: 86 }, { k: 'doc_number', t: 'Doklad', w: 108, ro: 1 }, { k: 'text', t: 'Text' },
  { k: 'md_s', t: 'MD', w: 64 }, { k: 'md_a', t: 'AÚ', w: 52, g: 'an' }, { k: 'd_s', t: 'D', w: 64 }, { k: 'd_a', t: 'AÚ', w: 52, g: 'an' },
  { k: 'amount', t: 'Suma', w: 96, num: 1 }, { k: 'partner', t: 'Partner', w: 150, list: 'dl-partner' },
  { k: 'center', t: 'Stred.', w: 58, list: 'dl-center' }, { k: 'project', t: 'Zákazka', w: 78, list: 'dl-project' },
  { k: 'vat_code', t: 'DPH', w: 68, list: 'dl-vat' }, { k: 'vat_part', t: 'Z/D', w: 36 },
  { k: 'pp', t: 'PP', w: 72, num: 1 }, { k: 'op', t: 'OP', w: 72, num: 1 }, { k: 'dppo_row', t: 'R. DP', w: 54, list: 'dl-dppo', g: 'pp' }, { k: 'vehicle', t: 'Vozidlo', w: 78, list: 'dl-vehicle' },
  { k: 'currency', t: 'Mena', w: 48, g: 'currency' }, { k: 'fc_amount', t: 'V mene', w: 84, num: 1, g: 'currency' }, { k: 'ref', t: 'VS', w: 92 },
  { k: 'who', t: 'Kto', w: 52, ro: 1 }];
const HARD = ['date', 'md_s', 'md_a', 'd_s', 'd_a', 'amount', 'vat_code', 'vat_part', 'pp', 'op', 'fc_amount'];      // stĺpce, ktoré menia hlavnú knihu alebo daň
const JHIDE = [['names', 'Názvy účtov'], ['an', 'Analytika'], ['partner', 'Partner'], ['center', 'Stredisko'], ['project', 'Zákazka'], ['vat_code', 'Kód DPH'],
  ['vat_part', 'Z/D (základ alebo daň)'], ['pp', 'PP'], ['op', 'OP'], ['vehicle', 'Vozidlo'], ['ref', 'VS'], ['who', 'Kto zaúčtoval']];
const splitA = a => { a = a || ''; const i = a.indexOf('.'); return i < 0 ? [a, ''] : [a.slice(0, i), a.slice(i + 1)]; };
const joinA = (s, a) => (s || '').trim() + ((a || '').trim() ? '.' + a.trim() : '');
const acctName = a => (S.L.accounts.find(x => x.number === a) || {}).name || '';
function jval(r, k) {
  switch (k) {
    case 'md_s': return splitA(r.md)[0]; case 'md_a': return splitA(r.md)[1];
    case 'd_s': return splitA(r.d)[0]; case 'd_a': return splitA(r.d)[1];
    case 'who': return initials(r.created_by) + (r.status === 'draft' ? '' : ' ✓');
    default: return r[k];
  }
}
function parseDate(s, year) {
  s = String(s || '').trim(); let d, m, y;
  if (/^\d{4}-\d{2}-\d{2}$/.test(s)) return s;
  if (s.includes('.')) [d, m, y] = s.split('.').map(x => x.trim());
  else { const t = s.replace(/\D/g, ''); if (t.length === 8 || t.length === 6) [d, m, y] = [t.slice(0, 2), t.slice(2, 4), t.slice(4)]; else if (t.length === 4) [d, m] = [t.slice(0, 2), t.slice(2)]; else return null; }
  y = y ? (String(y).length === 2 ? '20' + y : String(y)) : String(year);
  d = +d; m = +m; const x = new Date(Date.UTC(+y, m - 1, d));
  if (!d || !m || y.length !== 4 || x.getUTCMonth() !== m - 1 || x.getUTCDate() !== d) return null;
  return `${y}-${String(m).padStart(2, '0')}-${String(d).padStart(2, '0')}`;
}
// dátumové pole v slovenskom tvare DD.MM.RRRR (prehliadačové type=date sa riadi jazykom systému); .iso vracia RRRR-MM-DD
function dateIn(iso, on) {
  const i = h('input', { value: dsk(iso || ''), placeholder: 'DD.MM.RRRR', style: 'width:98px' });
  let last = iso || '';
  Object.defineProperty(i, 'iso', { get: () => parseDate(i.value, new Date().getFullYear()) || '', set: v => { last = v || ''; i.value = dsk(last); } });
  maskDate(i);
  i.addEventListener('change', () => { const v = i.value.trim(), d = v ? parseDate(v, new Date().getFullYear()) : '';
    if (v && !d) { toast('Neplatný dátum - zadaj DD.MM.RRRR', true); i.value = dsk(last); return; }
    last = d; i.value = dsk(d); if (on) on(d); });
  return i;
}
function maskDate(i) {   // stačí písať číslice: 11112026 -> 11.11.2026
  i.addEventListener('focus', () => i.select());          // písanie prepíše starý dátum (inak sa nový dátum zahodil a ostal starý)
  i.addEventListener('beforeinput', e => {                // plný dátum a kurzor na konci bez výberu: prvá číslica začne nový dátum
    if (e.inputType === 'insertText' && /^\d$/.test(e.data || '') && i.selectionStart === i.selectionEnd && i.value.replace(/\D/g, '').length >= 8) {      // aj s kurzorom uprostred (klik do poľa, ktoré už malo kurzor): vložená číslica by dala neplatný dátum
      e.preventDefault(); i.value = e.data;
    }
  });
  i.addEventListener('input', e => {
    if (e.data === '.' || (e.inputType || '').startsWith('delete')) return;
    const p = i.value.split('.'); if (p.length > 1 && (p[0].length !== 2 || (p.length > 2 && p[1].length !== 2))) return;
    const t = i.value.replace(/\D/g, '').slice(0, 8);
    i.value = t.length > 4 ? `${t.slice(0, 2)}.${t.slice(2, 4)}.${t.slice(4)}` : t.length > 2 ? `${t.slice(0, 2)}.${t.slice(2)}` : t;
  });
}
function dateBox(iso, onchange, w) {
  const i = h('input', { value: dsk(iso), placeholder: 'DD.MM.RRRR', style: `width:${w || 96}px`, inputmode: 'numeric' }); maskDate(i);
  i.addEventListener('change', () => { if (!i.value.trim()) return onchange(''); const v = parseDate(i.value, S.L.company.year); if (!v) { toast('Neplatný dátum', true); i.value = dsk(iso); return; } onchange(v); });
  return i;
}
const fillAn = syn => { const d = $('#dl-an'); d.innerHTML = ''; S.L.accounts.filter(a => syn && a.number.startsWith(syn + '.')).forEach(a => d.append(h('option', { value: a.number.slice(syn.length + 1) }, a.name))); };
const colList = c => c.list || (c.k === 'doc_number' ? 'dl-kind' : c.k === 'md_s' || c.k === 'd_s' ? 'dl-synt' : c.k === 'md_a' || c.k === 'd_a' ? 'dl-an' : null);

// Základné stĺpce denníka: zmestia sa na šírku 1366 px. Stredisko a zákazka ostávajú, ak ich firma používa; názvy účtov až od širšej obrazovky.
const basicCols = () => ['vat_part', 'pp', 'op', 'vehicle', ...(S.L.centers.some(c => c.kind === 'stredisko') ? [] : ['center']), ...(S.L.centers.some(c => c.kind !== 'stredisko') ? [] : ['project']), ...(window.innerWidth < 1600 ? ['names'] : [])];
async function vDennik() {
  const y = S.L.company.year;
  const f = S.jf = Object.assign({ date_from: `${y}-01-01`, date_to: `${y}-12-31`, account: '', q: '', status: '' }, S.jf);
  const mEl = $('#main'), prevPos = mEl.querySelector('#jt') && !S.jBottom ? { top: mEl.scrollTop, h: mEl.scrollHeight } : null;
  S.jTail = S.jTail || 200;
  const hidKey = 'hid_' + S.cid;
  let hid; try { hid = new Set(JSON.parse(localStorage[hidKey])); } catch (e) { hid = new Set(basicCols()); }       // bez uloženej voľby platia základné stĺpce
  const cols = JCOLS.filter(c => c.g === 'currency' ? hid.has('currency_on') : !hid.has(c.g || c.k) && !(noVat() && (c.k === 'vat_code' || c.k === 'vat_part'))), names = !hid.has('names');   // cudzia mena sa zapína, ostatné stĺpce vypínajú
  const qs = new URLSearchParams(Object.fromEntries(Object.entries({ ...f, tail: S.jTail }).filter(([, v]) => v !== '' && v != null)));
  const jm = {}, rows = await api('GET', C('/journal?' + qs), undefined, false, jm);
  const totalN = +jm.h.get('x-total-count') || rows.length, totalA = +jm.h.get('x-total-amount') || 0;
  const inp = (k, ph, w) => h('input', { value: f[k] || '', placeholder: ph, style: `width:${w}px`, list: k === 'account' ? 'dl-acct' : null, onchange: e => { f[k] = e.target.value; S.jBottom = 1; S.jTail = 200; vDennik(); } });
  const tb = h('tbody');
  if (totalN > rows.length) tb.append(h('tr', { class: 'older' }, h('td', { colspan: cols.length + 1 }, `Zobrazených posledných ${rows.length} z ${totalN} riadkov. `,
    h('span', { class: 'link', onclick: () => { S.jTail += 500; S.jOlder = 1; vDennik(); } }, 'Načítať starších 500'), ' | ', h('span', { class: 'link', onclick: () => { S.jTail = 1e6; S.jOlder = 1; vDennik(); } }, 'Načítať všetky'))));
  const status = h('span', { class: 'hint' }, 'Tab = ďalšie pole; Tab na konci nového riadku ho uloží a prejde na ďalší. Prázdny Doklad = nový interný doklad; PS, PPD, VPD, BV alebo MZ v poli Doklad = nový doklad toho druhu (počiatočné stavy, príjem a výdaj pokladne, banka, mzdy), ďalšie riadky sa k nemu pridajú. Klik na číslo dokladu = náhľad vpravo.');
  const view = (td, r, c) => {
    const v = jval(r, c.k); td.textContent = ''; td.classList.remove('ed');
    if (c.num) td.textContent = v ? fmt(v) : ''; else if (c.k === 'date') td.textContent = dsk(v);
    else if (c.k === 'md_s' || c.k === 'd_s') { td.append(v || ''); if (names && v) td.append(h('div', { class: 'an', title: acctName(v) }, acctName(v))); }
    else if (c.k === 'ref') td.textContent = rowVs(r) ?? '';
    else td.textContent = v ?? '';
    if (c.k === 'text' && r.unclear) td.prepend(unclearTag(r), ' ');
  };
  const patchOf = (r, c, v) => {
    switch (c.k) {
      case 'date': { const d = parseDate(v, y); if (!d) throw new InputError(tx('Neplatný dátum')); const yo = yearOk(d); if (!yo) throw new InputError(tx('Zmena dátumu zrušená')); return { date: d, ...yo }; }
      case 'vat_code': return { vat_code: vatCanon(v) };
      case 'partner': case 'center': case 'project': if (!confirmNew({ [c.k]: v })) throw new InputError(tx('Zmena zrušená')); return { [c.k]: v };
      case 'md_s': return { md: joinA(v, splitA(r.md)[1]) }; case 'md_a': return { md: joinA(splitA(r.md)[0], v) };
      case 'd_s': return { d: joinA(v, splitA(r.d)[1]) }; case 'd_a': return { d: joinA(splitA(r.d)[0], v) };
      default: return { [c.k]: c.num ? money(v) : v };
    }
  };
  // pohyb v mriežke existujúcich riadkov
  let curCell = null;
  const setCur = td => { if (curCell && curCell !== td) curCell.tabIndex = -1; td.tabIndex = 0; curCell = td; };
  const cellsOf = tr => [...tr.querySelectorAll('td.gc')];
  const toNew = () => { if (ni.date) { ni.date.focus(); ni.date.select(); } return true; };
  const moveCell = (td, dr, dc) => {
    const tr = td.parentElement, row = dr > 0 ? tr.nextElementSibling : dr < 0 ? tr.previousElementSibling : tr;
    if (!row) return false; if (row === ntr) return toNew();
    const cs = cellsOf(row), t = cs[Math.max(0, Math.min(cellsOf(tr).indexOf(td) + dc, cs.length - 1))];
    if (t) t.focus(); return !!t;
  };
  const stepCell = (td, dir) => {       // ďalšia alebo predchádzajúca bunka, ktorá sa dá opraviť; za poslednou je nový riadok
    const all = [...tb.querySelectorAll('td.gc')].filter(x => x._edit), t = all[all.indexOf(td) + dir];
    if (t) { t.focus(); t._edit(); } else if (dir > 0) toNew(); else td.focus();
  };
  const delRow = async td => { const r = td._row;
    if (!confirm(tx(`Zmazať riadok dokladu ${r.doc_number || '?'}: ${r.md} / ${r.d}, ${fmt(r.amount)}?`) + (r.status === 'posted' ? ' ' + tx('Riadok je zaúčtovaný, doklad ostane bez neho.') : ''))) return td.focus();
    S.jCur = { i: [...tb.children].indexOf(td.parentElement), k: td.dataset.k }; await delEntry(r); };
  const delEntry = async r => { await r._job; await api('DELETE', C('/entries/' + r.id), undefined, false, { ver: r.ver, reload: vDennik }); vDennik(); if (S.paneRows) S.paneRows(r.doc_id); };
  tb.addEventListener('keydown', ev => {
    const td = ev.target; if (td.tagName !== 'TD' || !td.classList.contains('gc')) return;       // pri oprave rieši klávesy samotné pole
    const mv = { ArrowLeft: [0, -1], ArrowRight: [0, 1], ArrowUp: [-1, 0], ArrowDown: [1, 0] }[ev.key];
    if (mv && !ev.altKey) { ev.preventDefault(); moveCell(td, ...mv); }
    else if (ev.key === 'Home' || ev.key === 'End') { ev.preventDefault(); if (ev.ctrlKey && ev.key === 'End') return toNew(); const cs = cellsOf(td.parentElement); cs[ev.key === 'Home' ? 0 : cs.length - 1].focus(); }
    else if (ev.key === 'Insert') { ev.preventDefault(); toNew(); }
    else if (ev.key === 'Enter' && !ev.ctrlKey || ev.key === 'F2') { ev.preventDefault(); if (td._open) openDoc(td._row.doc_id); else if (td._edit) td._edit(); }
    else if (ev.key === ' ') { ev.preventDefault(); if (td._row.doc_id) openDoc(td._row.doc_id); }
    else if (ev.key === 'Delete') { ev.preventDefault(); delRow(td); }
    else if (ev.key.length === 1 && !ev.ctrlKey && !ev.altKey && !ev.metaKey && td._edit) { ev.preventDefault(); td._edit(ev.key); }
  });
  rows.forEach(r => {
    const tr = h('tr', { class: (r.status === 'draft' ? 'draft ' : '') + (r.doc_id === S.docId ? 'sel' : ''), 'data-doc': r.doc_id });
    cols.forEach(c => {
      // mriežka: bunka je vybraná (šípky, Tab má v celej mriežke jedinú zastávku), oprava sa začne klávesom F2, Enter, písmenom alebo kliknutím
      if (c.k === 'doc_number') { const td = h('td', { tabindex: -1, class: 'gc', 'data-k': c.k }, h('span', { class: 'link', onclick: () => openDoc(r.doc_id) }, r.doc_number || '?'), r.file_name ? ' (príl.)' : ''); td._row = r; td._open = true; tr.append(td); return; }
      const td = h('td', { tabindex: -1, 'data-k': c.k, class: 'gc ' + (c.num ? 'num ' : '') + (/^(md|d)_/.test(c.k) ? 'acct' : '') + (c.k === 'who' ? ' hint' : '') });
      td._row = r;
      view(td, r, c);
      if (c.k === 'who') td.title = whoLong(r.created_by, r.status === 'draft' ? null : (r.posted_by || r.created_by));
      else if (c.k === 'text' || c.k === 'partner') td.title = jval(r, c.k) || '';
      td.addEventListener('focus', () => { setCur(td); if (/_s$/.test(c.k)) status.textContent = `${jval(r, c.k)} ${acctName(jval(r, c.k))}`; });
      if (c.ro) { tr.append(td); return; }
      const edit = (typed, all) => {       // all = označiť celý obsah (klik); F2 a Enter dajú kurzor na koniec, písmeno obsah prepíše
        if (td.firstChild && td.firstChild.tagName === 'INPUT') return;
        const before = c.k === 'date' ? dsk(r.date) : c.k === 'ref' ? rowVs(r) ?? '' : c.num ? (r[c.k] ? String(r[c.k]).replace('.', ',') : '') : (jval(r, c.k) ?? '');
        if (c.g === 'an') fillAn(splitA(c.k === 'md_a' ? r.md : r.d)[0]);
        const i = h('input', { value: typed != null && c.k !== 'date' ? typed : before, list: colList(c) });
        if (c.k === 'date') maskDate(i);
        td.textContent = ''; td.classList.add('ed'); td.append(i); i.focus(); if (all || c.k === 'date') i.select(); else i.setSelectionRange(i.value.length, i.value.length);
        let done = false;
        const finish = async (save, then, blur) => {
          if (done) return; done = true;
          const v = i.value.trim(), same = c.num ? !numDoubt(v) && parseNum(v || '0') === (r[c.k] || 0) : v === String(before);
          // zaúčtovaný riadok: sumu, účty, dátum a DPH nezmení preklep a klik inde - ukladá len Enter alebo Tab a po otázke
          if (save && !same && r.status === 'posted' && HARD.includes(c.k)) {
            if (blur) { save = false; toast(tx(`Zmena neuložená: zaúčtovaný riadok dokladu ${r.doc_number || '?'} sa mení klávesom Enter alebo Tab`), true); }
            else if (!confirm(tx(`Riadok dokladu ${r.doc_number || '?'} je zaúčtovaný. ${c.t}: ${before || '(prázdne)'} -> ${v || '(prázdne)'}. Uložiť?`))) save = false;
          }
          if (save && !same) {
            try { const p = patchOf(r, c, v), job = (r._job || Promise.resolve()).then(() => apiAsk('PATCH', C('/entries/' + r.id), p, { ver: r.ver, reload: vDennik, typed: v })); r._job = job.catch(() => { });      // dve rýchle opravy riadka idú po sebe, druhá už pozná stav po prvej
              const saved = await job; delete p.other_year; if ('ref' in p) p.ref = saved.ref; Object.assign(r, p, { ver: saved.ver, ref: saved.ref, bank_vs: saved.bank_vs, clears_id: saved.clears_id }); toast('Uložené');
              rows.forEach(x => { if (x.doc_id === r.doc_id && x.doc_ver === saved.doc_was) x.doc_ver = saved.doc_ver; }); if (S.paneRows) S.paneRows(r.doc_id); if (!c.num && c.k !== 'date' && c.k !== 'text') loadLookups(); }
            catch (e) { if (e instanceof InputError) toast(e.message, true); }       // chyby servera už ukázal api()
          }
          view(td, r, c); if (then) then();
        };
        i.addEventListener('keydown', ev => {
          if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); finish(false, () => td.focus()); }
          else if (ev.key === 'Enter' && !ev.ctrlKey) { ev.preventDefault(); finish(true, () => { if (!moveCell(td, 1, 0)) td.focus(); }); }
          else if (ev.key === 'Tab') { ev.preventDefault(); finish(true, () => stepCell(td, ev.shiftKey ? -1 : 1)); }
        });
        i.addEventListener('blur', () => finish(true, null, true));
      };
      td._edit = edit;
      td.addEventListener('click', () => edit(undefined, true));
      tr.append(td);
    });
    tr.append(h('td', { class: 'x' }, h('span', { class: 'link', title: 'Zmazať riadok (Delete)', onclick: async () => { if (confirm('Zmazať riadok denníka?')) await delEntry(r); } }, '×')));
    tb.append(tr);
  });
  // nový riadok: Enter kdekoľvek alebo Tab na poslednom poli uloží a kurzor skočí na ďalší nový riadok
  const last = rows[rows.length - 1] || {};
  const nv = { date: dsk(S.newDate || last.date || `${y}-01-01`), doc_number: S.newDoc || '' };
  const ntr = h('tr', { class: 'new' }), ni = {}, rid = reqId();
  const commit = async () => {
    const e = {};
    for (const c of cols) {
      if (!ni[c.k]) continue; const v = ni[c.k].value.trim(); if (v === '') continue;
      try { e[c.k] = c.num ? money(v) : c.k === 'vat_code' ? vatCanon(v) : v; } catch (err) { toast(err.message, true); ni[c.k].focus(); return; }
    }
    const d = parseDate(e.date || '', y); if (!d) { toast('Neplatný dátum', true); ni.date.focus(); return; }
    e.date = d; e.md = joinA(e.md_s, e.md_a); e.d = joinA(e.d_s, e.d_a); ['md_s', 'md_a', 'd_s', 'd_a'].forEach(k => delete e[k]);
    if (e.currency) e.currency = e.currency.toUpperCase();
    if (!e.md || !e.d || !(e.amount || (e.currency && e.fc_amount))) { toast('Vyplň MD, D a sumu (alebo menu a sumu v mene)', true); ni[!e.md ? 'md_s' : !e.d ? 'd_s' : 'amount'].focus(); return; }
    const yo = yearOk(d); if (!yo) { ni.date.focus(); return; }
    if (!confirmNew(e)) { ni[['partner', 'center', 'project'].find(k => ni[k] && ni[k].value.trim()) || 'text'].focus(); return; }
    // kým sa ukladá, druhý Enter nič neuloží a do riadka sa nedá písať (text by po prekreslení zmizol)
    S.jSaving = true; ntr.classList.add('busy'); Object.values(ni).forEach(i => { i.readOnly = true; });
    let saved;
    try { saved = await apiAsk('POST', C('/entries'), { ...e, ...yo, req_id: rid }); }
    catch (err) { if (err instanceof InputError) toast(err.message, true); S.jSaving = false; ntr.classList.remove('busy'); Object.values(ni).forEach(i => { i.readOnly = false; }); return; }
    S.jSaving = false;
    S.newDate = e.date; S.newDoc = saved.doc_number; S.focusNew = 'date'; await loadLookups(); vDennik();
  };
  const editable = cols.filter(c => c.k !== 'who');
  editable.forEach((c, idx) => {
    const i = ni[c.k] = h('input', { placeholder: c.k === 'doc_number' ? '(nový)' : c.t, value: nv[c.k] || '', list: colList(c), style: c.num ? 'text-align:right' : '' });
    if (c.k === 'date') maskDate(i);
    if (c.g === 'an') i.addEventListener('focus', () => fillAn(ni[c.k === 'md_a' ? 'md_s' : 'd_s'].value.trim()));
    if (/_s$/.test(c.k)) i.addEventListener('input', () => status.textContent = `${i.value} ${acctName(i.value)}`);
    i.addEventListener('keydown', ev => {
      const touched = ['text', 'md_s', 'd_s', 'amount'].some(k => ni[k] && ni[k].value.trim());
      if (ev.key === 'Enter' || (ev.key === 'Tab' && !ev.shiftKey && idx === editable.length - 1 && touched)) { ev.preventDefault(); if (!S.jSaving) commit(); }
    });
  });
  cols.forEach(c => ntr.append(h('td', {}, ni[c.k] || '')));
  ntr.append(h('td', {}));
  tb.append(ntr);
  const drafts = [...new Set(rows.filter(r => r.status === 'draft').map(r => r.doc_id))];
  const skipTxt = r => r.skipped.length ? tx(`; preskočené: ${r.skipped.map(x => `${x.number} (${tr(x.reason)})`).join(', ')}`) : '';
  const per = (f.date_to || `${y}-12-31`).slice(0, 7), perT = `${per.slice(5)}/${per.slice(0, 4)}`;
  main(h('div', { class: 'bar jbar' }, h('h2', { style: 'margin:0 8px 0 0' }, 'Účtovný denník'),
    h('label', {}, 'od', dateBox(f.date_from, v => { f.date_from = v; S.jBottom = 1; S.jTail = 200; vDennik(); })), h('label', {}, 'do', dateBox(f.date_to, v => { f.date_to = v; S.jBottom = 1; S.jTail = 200; vDennik(); })),
    h('label', {}, 'účet', inp('account', '321', 70)), h('label', {}, 'hľadať', inp('q', 'text, doklad, partner', 170)),
    h('label', {}, 'stav', h('select', { onchange: e => { f.status = e.target.value; S.jBottom = 1; S.jTail = 200; vDennik(); } },
      [['', 'všetko'], ['posted', 'zaúčtované'], ['draft', 'návrhy'], ['unclear', 'na overenie']].map(([v, l]) => h('option', { value: v, selected: f.status === v }, l)))),
    f.doc_id ? h('button', { class: 'sec', onclick: () => { delete f.doc_id; vDennik(); } }, 'zrušiť filter dokladu') : null,
    h('details', { class: 'colmenu' }, h('summary', {}, 'Stĺpce'), h('div', {},
      h('div', { class: 'bar', style: 'margin-bottom:4px' }, h('button', { class: 'sec', title: 'Dátum, doklad, text, účty, suma, partner, DPH, VS a Kto - zmestí sa na šírku notebooku', onclick: () => { localStorage[hidKey] = JSON.stringify([...(hid.has('currency_on') ? ['currency_on'] : []), ...basicCols()]); vDennik(); } }, 'Základné'),
        h('button', { class: 'sec', onclick: () => { localStorage[hidKey] = JSON.stringify(hid.has('currency_on') ? ['currency_on'] : []); vDennik(); } }, 'Všetky')),
      h('label', {}, h('input', { type: 'checkbox', checked: hid.has('currency_on'), onchange: e => { e.target.checked ? hid.add('currency_on') : hid.delete('currency_on'); localStorage[hidKey] = JSON.stringify([...hid]); vDennik(); } }), 'Cudzia mena'), JHIDE.map(([k, t]) => h('label', {}, h('input', { type: 'checkbox', checked: !hid.has(k), onchange: e => { e.target.checked ? hid.delete(k) : hid.add(k); localStorage[hidKey] = JSON.stringify([...hid]); vDennik(); } }), t)))),
    drafts.length ? h('button', { onclick: async () => { if (!confirm(tx(`Schváliť a zaúčtovať zobrazené návrhy (${drafts.length})?`))) return; const r = await api('POST', C('/documents-bulk/post'), { ids: drafts, vers: Object.fromEntries(rows.map(x => [x.doc_id, x.doc_ver])) }); toast(`Zaúčtované doklady: ${r.posted.length}${skipTxt(r)}`, r.skipped.length > 0); nav(); vDennik(); } }, `Schváliť návrhy (${drafts.length})`) : null,
    h('button', { class: 'sec', title: 'Zaúčtuje predpisy zo zmlúv splatné do konca mesiaca a schváli všetky návrhy do konca mesiaca', onclick: async () => { if (!confirm(`Uzávierka mesiaca ${perT}: zaúčtovať predpisy zo zmlúv splatné do konca mesiaca a schváliť všetky návrhy do konca mesiaca?`)) return; const r = await api('POST', C('/close-month?period=' + per)); toast(`Uzávierka ${perT}: predpisy zo zmlúv ${r.schedule_documents}, schválené návrhy ${r.posted.length}${skipTxt(r)}`, r.skipped.length > 0); nav(); vDennik(); } }, tx(`Uzávierka ${perT}`)),
    h('span', { class: 'tag' }, `${totalN} riadkov, obrat ${fmt(totalA)}`)),
    h('table', { id: 'jt' }, h('thead', {}, h('tr', {}, cols.map(c => h('th', { style: c.w ? `width:${names && /_s$/.test(c.k) ? 132 : c.w}px` : '', class: c.num ? 'num' : '' }, c.t)), h('th', { style: 'width:22px' }))), tb),
    h('div', { class: 'bar', style: 'margin-top:8px' }, status),
    h('div', { class: 'hint' }, 'V zapísaných riadkoch: šípky = pohyb, Enter alebo F2 = oprava (písmeno bunku prepíše), Tab = ďalšia bunka, Esc = vrátiť, Delete = zmazať riadok, medzera = náhľad dokladu, Insert alebo Ctrl+End = nový riadok.'));
  const jbar = mEl.querySelector('.jbar'); if (jbar) mEl.style.setProperty('--jbar', jbar.offsetHeight + 'px');
  const jtEl = mEl.querySelector('#jt'); if (jtEl) jtEl.style.minWidth = cols.reduce((a, c) => a + (c.w ? (names && /_s$/.test(c.k) ? 132 : c.w) : 160), 22) + 'px';      // stĺpec Text má aspoň 160 px (šírky stĺpcov sú vrátane okrajov bunky)      // hlavička tabuľky sa drží pod lištou filtra
  // denník sa otvára na konci (posledné zápisy a nový riadok); pri úprave v tabuľke ostáva pozícia zachovaná
  if (S.focusNew && ni[S.focusNew]) { mEl.scrollTop = mEl.scrollHeight; ni[S.focusNew].focus(); ni[S.focusNew].select(); S.focusNew = null; }
  else if (S.jOlder && prevPos) mEl.scrollTop = mEl.scrollHeight - (prevPos.h - prevPos.top);
  else if (prevPos) mEl.scrollTop = prevPos.top;
  else { mEl.scrollTop = mEl.scrollHeight; if (!f.doc_id && ni.date) ni.date.focus({ preventScroll: true }); }
  // jediná zastávka klávesu Tab v mriežke je posledný riadok; po zmazaní riadku ostáva kurzor na jeho mieste, inak sa vracia do nového riadku
  const lastTr = ntr.previousElementSibling, first = lastTr && cellsOf(lastTr).find(x => x._edit);
  if (first) setCur(first);
  if (S.jCur) { const trs = [...tb.children].filter(x => x !== ntr), tr = trs[Math.min(S.jCur.i, trs.length - 1)], td = tr && (tr.querySelector(`td.gc[data-k="${S.jCur.k}"]`) || cellsOf(tr)[0]); S.jCur = null; if (td) td.focus({ preventScroll: true }); else toNew(); }
  else if (!f.doc_id && ni.date && !mEl.contains(document.activeElement)) ni.date.focus({ preventScroll: true });
  S.jBottom = S.jOlder = null;
}

/* ------------------------------------------------------------------ náhľad dokladu (pravý panel) */
// Spoločná reč stavov. Istota návrhu v troch pásmach: od 85 % zelená, 60 až 84 % neutrálna, pod 60 % oranžová.
const CONF = [0.85, 0.6];
const confTag = c => c == null ? '' : h('span', { class: 'tag ' + (c >= CONF[0] ? 'ok' : c >= CONF[1] ? '' : 'w'), title: 'Istota návrhu predkontácie' }, Math.round(c * 100) + ' %');
// Kto: iniciály autora, návrh programu ako „ai“, fajka = schválené; celé mená sú v bubline
const initials = n => n === 'ai' ? 'ai' : /^pošta: /.test(n || '') ? mailInitials(n.slice(7)) : (n || '').split(/[\s.@_:-]+/).filter(Boolean).slice(0, 2).map(w => w[0].toUpperCase()).join('');
const whoLong = (created, posted, at) => [created ? tx(`vytvoril ${created}`) : null, posted ? tx(`schválil ${posted}`) + (at ? ' ' + dsk(String(at).slice(0, 10)) : '') : null].filter(Boolean).join(', ');
const whoTag = (created, posted, at) => h('span', { title: whoLong(created, posted, at) }, created === 'ai' ? h('span', { class: 'tag' }, 'ai') : initials(created), posted ? ' ✓' : '');
/* Podoba dokladu: čo vidí účtovník vľavo, keď doklad kontroluje. PDF a obrázok ukáže prehliadač, faktúru vystavenú v programe
   jej PDF; elektronickú faktúru (XML), bankový výpis camt.053, Word a Excel rozoberie server (docview.py) a tu sa z nich nakreslí hárok. */
const txt = x => document.createTextNode(String(x ?? ''));        // údaj z dokladu: neprekladá sa
const UNIT = { C62: 'ks', H87: 'ks', EA: 'ks', HUR: 'hod', DAY: 'deň', WEE: 'týždeň', MON: 'mes.', ANN: 'rok', KGM: 'kg', GRM: 'g', TNE: 't', LTR: 'l', MTR: 'm', MTK: 'm²', MTQ: 'm³', KMT: 'km', KWH: 'kWh', SET: 'sada', PR: 'pár', XPK: 'bal' };
const VCAT = { AE: 'prenesenie daňovej povinnosti', K: 'dodanie do iného členského štátu', E: 'oslobodené od dane', Z: 'nulová sadzba', G: 'vývoz', O: 'mimo predmetu dane' };
function docSheet(v) {
  const cur = v.currency || 'EUR', two = (a, b, wide) => b == null || b === '' ? null : h('div', { class: 'kv' + (wide ? ' w2' : '') }, h('span', {}, a), h('b', {}, txt(b)));
  if (v.kind === 'invoice') {
    const party = (t, p) => h('div', { class: 'party' }, h('div', { class: 'cap' }, t), h('b', {}, txt(p.name || '-')), h('div', {}, txt([p.street, [p.zip, p.city].filter(Boolean).join(' '), p.country].filter(Boolean).join(', '))),
      h('div', {}, txt([p.ico ? tx(`IČO ${p.ico}`) : null, p.ic_dph ? tx(`IČ DPH ${p.ic_dph}`) : null].filter(Boolean).join(' · '))), p.peppol_id ? h('div', { class: 'hint' }, txt('Peppol ' + p.peppol_id)) : null);
    const some = k => v.lines.some(l => l[k]);
    return h('div', { class: 'sheet' },
      h('div', { class: 'top' }, h('h3', {}, tx(v.type === 'credit_note' ? 'Dobropis' : 'Faktúra') + ' ' + (v.number || '')), h('span', { class: 'tag' }, 'elektronická faktúra')),
      h('div', { class: 'cols' }, party('Dodávateľ', v.supplier || {}), party('Odberateľ', v.customer || {})),
      h('div', { class: 'kvs' }, two('Vystavená', dsk(v.date_issue)), two('Dodanie', dsk(v.date_tax)), two('Splatnosť', dsk(v.date_due)), v.period && (v.period[0] || v.period[1]) ? two('Obdobie', v.period.map(dsk).join(' - ')) : null,
        two('Variabilný symbol', v.vs), two('IBAN', v.iban, 1), two('BIC', v.bic), two('Úhrada', v.means ? tr(v.means) : null), two('Objednávka', v.order), two('Zmluva', v.contract), two('Referencia odberateľa', v.buyer_reference !== v.vs ? v.buyer_reference : null), two('Opravuje faktúru č.', v.billing_ref)),
      v.note ? h('p', { class: 'pre' }, txt(v.note)) : null,
      table([some('code') ? { k: 'code', t: 'Kód', raw: 1 } : null, { k: 'name', t: 'Položka', f: l => [txt(l.name), l.description && l.description !== l.name ? h('div', { class: 'hint' }, txt(l.description)) : null, l.note ? h('div', { class: 'hint' }, txt(l.note)) : null] },
        { k: 'qty', t: 'Množstvo', num: 1, f: l => [Number(l.qty || 0).toLocaleString('sk-SK', { maximumFractionDigits: 4 }), ' ', UNIT[l.unit] ? tr(UNIT[l.unit]) : txt(l.unit || '')] }, { k: 'price', t: 'Cena za MJ', num: 1, f: l => Number(l.price || 0).toLocaleString('sk-SK', { minimumFractionDigits: 2, maximumFractionDigits: 6 }) },
        { k: 'base', t: 'Základ', num: 1 }, { k: 'rate', t: 'DPH %', num: 1, f: l => VCAT[l.tax_category] ? h('span', { title: VCAT[l.tax_category] }, `${l.rate || 0} (${l.tax_category})`) : `${l.rate || 0}` }].filter(Boolean), v.lines),
      (v.allowances || []).length ? h('div', { class: 'kvs' }, v.allowances.map(a => two(a.reason || tr(a.charge ? 'Prirážka' : 'Zľava'), `${a.charge ? '' : '-'}${fmt(Math.abs(a.amount))} ${cur}`))) : null,
      h('div', { class: 'foot' }, (v.vat || []).length ? table([{ k: 'rate', t: 'Sadzba', f: x => `${x.rate || 0} %` }, { k: 'base', t: 'Základ', num: 1 }, { k: 'vat', t: 'DPH', num: 1 }, v.vat.some(x => x.reason || VCAT[x.category]) ? { k: 'reason', t: 'Dôvod', f: x => x.reason ? txt(x.reason) : VCAT[x.category] || '' } : null].filter(Boolean), v.vat) : h('div'),
        h('div', { class: 'sums' }, [['Základ spolu', v.total_net], ['DPH spolu', v.total_vat], ['Spolu s DPH', v.with_vat], ['Uhradené vopred', v.prepaid ? -v.prepaid : 0], ['Zaokrúhlenie', v.rounding]].filter(([, n], i) => i < 2 || n).map(([t, n]) => h('div', {}, h('span', {}, t), h('span', {}, fmt(n)))),
          h('div', { class: 'pay' }, h('span', {}, v.total < 0 ? 'Na vrátenie' : 'Na úhradu'), h('span', {}, `${fmt(Math.abs(v.total))} ${cur}`)))),
      v.terms ? h('p', { class: 'pre hint' }, txt(v.terms)) : null);
  }
  if (v.kind === 'statement') return h('div', { class: 'sheet' },
    h('div', { class: 'top' }, h('h3', {}, tx('Bankový výpis') + (v.number ? ' ' + v.number : '')), h('span', { class: 'tag' }, 'camt.053')),
    h('div', { class: 'kvs' }, two('Účet', v.iban, 1), two('Mena', cur), two('Začiatočný stav', v.opening == null ? null : fmt(v.opening)), two('Príjmy', fmt(v.income)), two('Výdavky', fmt(v.expense)), two('Konečný stav', v.closing == null ? null : fmt(v.closing))),
    table([{ k: 'date', t: 'Dátum', f: r => dsk(r.date) }, { k: 'name', t: 'Protistrana a popis', f: r => [r.name ? h('b', {}, txt(r.name)) : null, r.text ? h('div', {}, txt(r.text)) : null, r.iban ? h('div', { class: 'hint' }, txt(r.iban)) : null] }, { k: 'vs', t: 'VS', raw: 1 },
      { k: 'amount', t: 'Suma', num: 1, f: r => h('span', { style: r.amount < 0 ? 'color:var(--bad)' : '' }, fmt(r.amount)) }], v.rows));
  if (v.kind === 'sheet') return h('div', { class: 'sheet' }, v.blocks.map(b => b.title ? h('h3', {}, txt(b.title)) : b.rows ? h('div', { class: 'scroll-x' }, h('table', { style: 'margin:8px 0' }, h('tbody', {}, b.rows.map(r => h('tr', {}, r.map(c => h('td', {}, txt(c)))))))) : h('p', { class: 'pre' }, txt(b.text))));
  if (v.kind === 'text') return h('div', { class: 'sheet' }, v.why ? h('div', { class: 'warnbox' }, tx('Súbor sa nepodarilo zobraziť ako doklad, ukazuje sa jeho zdroj: '), txt(tr(v.why))) : null, h('pre', { class: 'src' }, txt(v.text)));
  return h('div', { class: 'empty' }, v.why ? [tx('Prílohu sa nepodarilo zobraziť: '), txt(tr(v.why)), '. '] : null, 'Tento druh súboru sa v programe nezobrazuje - otvor ho v novom okne.');
}
// Obrázok (fotka bloku): klik zväčší na skutočnú veľkosť a späť, tlačidlo otočí o 90 stupňov
function docImage(src) {
  let deg = 0; const img = h('img', { class: 'prev', src, onclick: () => box.classList.toggle('zoom'), title: 'Klik zväčší alebo zmenší', onerror: () => box.replaceChildren(h('div', { class: 'empty' }, 'Obrázok sa v prehliadači nedá zobraziť - otvor ho v novom okne.')) }), box = h('div', { class: 'imgbox' }, img);
  const turn = () => { deg = (deg + 90) % 360; img.style.transform = deg ? `rotate(${deg}deg)` : ''; const side = deg % 180; box.style.minHeight = side ? img.offsetWidth + 'px' : ''; img.style.marginTop = side ? Math.max(0, (img.offsetWidth - img.offsetHeight) / 2) + 'px' : ''; };
  return { node: box, tools: [h('button', { class: 'sec', onclick: turn, title: 'Otočiť o 90 stupňov' }, 'Otočiť')] };
}
/* Doklad a jeho lišta. Vráti null, keď niet čo ukázať (interný doklad bez prílohy). */
function docVisual(d, id) {
  const base = `/api/v1${C('/documents/' + id)}`, name = d.file_name || '', mime = d.file_mime || '', open = u => h('a', { href: u, target: '_blank' }, 'Otvoriť v novom okne');
  const frame = u => h('iframe', { class: 'prev', src: u + '#navpanes=0&view=FitH' });      // PDF bez pásu miniatúr, strana na šírku okna
  const wrap = (body, ...tools) => h('div', { class: 'docbox' }, h('div', { class: 'bar doctools' }, tools), body);
  if (d.file_path || (isClient() && name)) {
    if (/pdf/.test(mime) || /\.pdf$/i.test(name)) return wrap(frame(base + '/file'), h('span', { class: 'hint', title: name }, txt(name)), h('span', { style: 'flex:1' }), open(base + '/file'));
    if (/^image/.test(mime) || /\.(jpe?g|png|gif|webp|heic|heif|tiff?)$/i.test(name)) { const i = docImage(base + '/file' + (/hei[cf]|tif/i.test(mime + name) ? '?jpeg=1' : '')); return wrap(i.node, h('span', { class: 'hint', title: name }, txt(name)), h('span', { style: 'flex:1' }), i.tools, open(base + '/file')); }
    const box = h('div', { class: 'docview' }, h('p', { class: 'hint' }, 'Načítava sa…')), seg = h('span', { class: 'seg' }), bar = [seg, h('span', { class: 'hint', title: name }, txt(name)), h('span', { style: 'flex:1' }), h('a', { href: base + '/file', target: '_blank' }, 'Stiahnuť súbor')];
    (async () => { let v; try { v = await api('GET', C(`/documents/${id}/view`)); } catch (e) { box.replaceChildren(h('div', { class: 'empty' }, 'Doklad nemá prílohu')); return; }
      if (v.kind === 'pdf') return box.replaceChildren(frame(base + '/file')); if (v.kind === 'image') return box.replaceChildren(docImage(base + '/file').node);
      const tabs = [['Doklad', () => docSheet(v)], ...(v.files || []).map((f, n) => [f.mime === 'application/octet-stream' ? null : f.name, () => /pdf/.test(f.mime) ? frame(`${base}/attachment/${n}`) : docImage(`${base}/attachment/${n}`).node])];
      if (['invoice', 'statement'].includes(v.kind)) tabs.push(['Zdroj XML', async () => docSheet(await api('GET', C(`/documents/${id}/view?source=1`)))]);
      const show = async i => { [...seg.children].forEach((b, n) => b.classList.toggle('on', n === i)); box.replaceChildren(await tabs[i][1]()); };
      const list = tabs.filter(t => t[0]); tabs.splice(0, tabs.length, ...list);
      if (tabs.length > 1) tabs.forEach(([t], i) => seg.append(h('button', { onclick: () => show(i) }, i && t !== 'Zdroj XML' ? txt(t.length > 28 ? t.slice(0, 27) + '…' : t) : t))); else seg.remove();
      show(0); })();
    return wrap(box, bar);
  }
  if (['FV', 'ZV'].includes(d.kind) && d.meta && d.meta.invoice) return wrap(frame(base + '/invoice.pdf'), h('span', { class: 'hint' }, 'Faktúra vystavená v programe'), h('span', { style: 'flex:1' }), open(base + '/invoice.pdf'));
  return null;
}
// Klient: elektronická faktúra alebo výpis v čitateľnej podobe cez celú obrazovku (Dokumenty, odkaz „zobraziť“)
async function sheetOver(id) {
  const old = $('#sheet'); if (old) old.remove();
  const box = h('div', { id: 'sheet', role: 'dialog', tabindex: '-1', onkeydown: e => { if (e.key === 'Escape') { e.stopPropagation(); box.remove(); } }, onclick: e => { if (e.target === box) box.remove(); } });
  const v = await api('GET', C(`/documents/${id}/view`)); box.append(h('div', { class: 'in' }, h('div', { class: 'bar' }, h('span', { style: 'flex:1' }), h('button', { class: 'sec', onclick: () => box.remove() }, 'Zavrieť')), docSheet(v))); document.body.append(box); box.focus();
}

/* Do evidencií priamo od dokladu: majetok, vozidlo, zmluva so splátkami. Návrh dáva čítanie dokladu alebo program (suggest.py),
   účtovník ho doplní a založí jedným stlačením bez odchodu z dokladu; záznam sa k dokladu pripojí. Program sám nezakladá nič. */
const EVID = {
  asset: { t: 'Majetok', one: 'Karta majetku', view: 'majetok', btn: 'Založiť kartu majetku', open: id => vMajetok(id) },
  vehicle: { t: 'Vozidlo', one: 'Vozidlo', view: 'vozidla', btn: 'Pridať vozidlo', open: () => vVozidla() },
  schedule: { t: 'Zmluva', one: 'Zmluva', view: 'zmluvy', btn: 'Uložiť zmluvu', open: id => vZmluvy(id) } };
function evidForm(d, s, done) {
  const f = s.fields, F = {}, W = s.obj, no = v => v == null || v === '' ? '' : String(v).replace('.', ','), payer = !!S.L.company.vat_payer;
  const inp = (k, t, o = {}) => h('label', { class: o.w ? 'w' + o.w : null, title: o.title || null }, t, F[k] = h('input', { value: o.num ? no(f[k]) : f[k] ?? o.def ?? '', style: o.num ? 'text-align:right' : null, list: o.list || null, placeholder: o.ph || null }));
  const day = (k, t) => h('label', {}, t, F[k] = dateIn(f[k] || ''));
  const sel = (k, t, opts, def, w) => h('label', { class: w ? 'w' + w : null }, t, F[k] = h('select', {}, opts.map(([v, l]) => h('option', { value: v, selected: String(f[k] ?? def ?? '') === String(v) }, l))));
  const n = k => F[k].value.trim() === '' ? null : num(F[k].value), val = k => F[k].value.trim();
  let grid, send, full = null;
  if (W === 'asset') {
    const YEARS = [2, 4, 6, 8, 12, 20, 40];
    grid = [inp('name', 'Názov', { w: 2 }), inp('account', 'Účet', { list: 'dl-synt' }), day('date_in', 'Zaradené do užívania'), inp('cost', 'Obstarávacia cena', { num: 1 }),
      sel('tax_group', 'Odpisová skupina', [['', 'podľa účtovníctva'], ...YEARS.map((y, g) => [g, `${g} (${y} r.)`])]), inp('acc_months', 'Účt. odpisovanie (mesiace)', { num: 1 })];
    F.tax_group.onchange = () => { if (F.tax_group.value !== '') F.acc_months.value = 12 * YEARS[+F.tax_group.value]; };
    send = async () => (await api('POST', C('/assets'), { name: val('name'), account: val('account') || '022', date_in: F.date_in.iso, cost: n('cost'), acc_months: n('acc_months'), tax_group: F.tax_group.value === '' ? null : +F.tax_group.value, tax_method: 'R', acc_start: 'same', tax_share: 100 })).asset.id;
    full = () => { S.assetPre = { doc_id: d.id, name: val('name'), cost: val('cost'), date_in: F.date_in.iso, account: val('account'), acc_months: val('acc_months'), tax_group: F.tax_group.value }; closePane(); go('majetok'); };
  } else if (W === 'vehicle') {
    const CATS = ['M1', 'N1', 'N2', 'N3', 'M2', 'M3', 'L1e', 'L2e', 'L3e', 'L4e', 'L5e', 'L6e', 'L7e', 'O1', 'O2', 'O3', 'O4'];
    grid = [inp('plate', 'EČV', { ph: 'BA123XY' }), inp('name', 'Vozidlo', { w: 2, ph: 'napr. Škoda Octavia' }),
      payer ? sel('vat_pct', 'Odpočet DPH', [[100, '100 % - len podnikanie, s evidenciou jázd'], [50, '50 % - aj súkromne (§ 85n)'], [0, '0 % - bez odpočtu']], 50, 2) : null, sel('tax_pct', 'Daňovo uznané náklady', [[100, '100 % - len podnikanie'], [80, '80 % - paušál'], [0, '0 %']], 80, 2),
      sel('dmv_cat', 'Kategória', [['', '- nevyplnené'], ...CATS.map(c => [c, c === 'M1' ? 'M1 - osobné' : c === 'N1' ? 'N1 - nákladné do 3,5 t' : c])]), day('dmv_first_reg', 'Prvá evidencia'), sel('dmv_fuel', 'Pohon', [['std', 'spaľovací'], ['el', 'len elektrina'], ['hyb', 'hybrid'], ['gas', 'CNG / LNG'], ['h2', 'vodík']], 'std'), inp('dmv_ccm', 'Objem cm³', { num: 1 }), inp('dmv_kw', 'Výkon kW', { num: 1 })];
    if (payer) { let own = false; F.vat_pct.onchange = () => { own = true; };      // § 85n platí pre M1, L1e a L3e: predvoľba odpočtu ide s kategóriou, kým ju účtovník nezvolí sám
      F.dmv_cat.addEventListener('change', () => { if (!own) F.vat_pct.value = !F.dmv_cat.value || ['M1', 'L1e', 'L3e'].includes(F.dmv_cat.value) ? '50' : '100'; }); }
    send = async () => { const card = (d.links || []).find(l => l.obj === 'asset');
      return (await api('POST', C('/vehicles'), { plate: val('plate'), name: val('name'), ...(payer ? { vat_pct: +F.vat_pct.value } : { vat_pct: 0 }), tax_pct: +F.tax_pct.value, dmv_cat: F.dmv_cat.value || null, dmv_first_reg: F.dmv_first_reg.iso || null, dmv_fuel: F.dmv_fuel.value, dmv_ccm: n('dmv_ccm'), dmv_kw: n('dmv_kw'), ...(f.vin ? { note: 'VIN ' + f.vin } : {}), ...(card ? { asset_id: card.obj_id } : {}) })).id; };
  } else {
    const collect = () => { const v = n('principal') || 0; return { kind: F.kind.value, name: val('name'), partner: val('partner'), contract_no: val('contract_no'), vs: val('vs'), start_date: F.start_date.iso || F.first_due.iso,
      params: { principal: v, monthly: v, total: v, annual_rate: n('annual_rate') || 0, n: n('n') || 0, first_due: F.first_due.iso, down_payment: n('down_payment') || undefined, residual: n('residual') || undefined, vat_rate: n('vat_rate') || undefined, vat_on_installments: (n('vat_rate') || 0) > 0, vehicle: val('vehicle') || undefined } }; };
    grid = [sel('kind', 'Druh', Object.entries(S.L.schedule_kinds)), inp('name', 'Názov', { w: 2 }), inp('partner', 'Partner', { w: 2, list: 'dl-partner' }), inp('contract_no', 'Číslo zmluvy'), inp('vs', 'VS splátok'), day('start_date', 'Začiatok'),
      inp('principal', 'Istina / mesačné nájomné / suma na rozlíšenie', { num: 1, w: 2 }), inp('annual_rate', 'Úrok % p. a.', { num: 1 }), inp('n', 'Počet splátok', { num: 1 }), day('first_due', 'Prvá splátka'), inp('down_payment', 'Akontácia', { num: 1 }), inp('residual', 'Zostatková hodnota', { num: 1 }), inp('vat_rate', 'DPH % na splátkach', { num: 1 }), inp('vehicle', 'Vozidlo (EČV)', { list: 'dl-vehicle' })];
    send = async () => { const x = collect(); if (!x.name) throw new InputError(tx('Chýba názov')); if (!x.params.first_due || !x.params.n) throw new InputError(tx('Doplň prvú splátku a počet splátok')); if (x.partner && !confirmNew({ partner: x.partner })) throw new InputError(tx('Zmena zrušená'));
      const r = await api('POST', C('/schedules'), x); if (r.initial_doc_id) toast('Zmluva uložená, úvodné zaúčtovanie čaká ako návrh'); return r.id; };
    full = () => { S.schedPre = { doc_id: d.id, number: d.number }; closePane(); go('zmluvy'); };
  }
  // zmluva sa neúčtuje: po zapísaní do evidencie sa doklad hneď vybaví, ak to účtovník nevypne
  const settle = W === 'schedule' && (((d.meta || {}).read || {}).type === 'contract') && !['posted', 'settled'].includes(d.status) && !d.entries.length ? h('input', { type: 'checkbox', checked: !((d.meta || {}).read || {}).foreign }) : null;      // cudzia zmluva sa zápisom nevybaví sama
  const save = async e => { const b = e.currentTarget; b.disabled = true;
    try { const oid = await send(); await api('POST', C('/links'), { obj: W, obj_id: oid, doc_id: d.id });
      if (settle && settle.checked) await api('POST', C(`/documents/${d.id}/settle`), { reason: tr('Zmluva je zapísaná v evidencii Zmluvy a kalendáre') });
      toast(W === 'asset' ? 'Karta majetku založená a pripojená k dokladu' : W === 'vehicle' ? 'Vozidlo pridané a pripojené k dokladu' : 'Zmluva zapísaná a pripojená k dokladu'); await loadLookups(); nav(); await done(); }
    catch (x) { b.disabled = false; if (x instanceof InputError) toast(x.message, true); else if (x.status === undefined) throw x; } };
  return h('div', {}, s.why ? h('p', { class: 'why' }, s.source === 'ai' ? h('span', { class: 'tag', title: 'Údaje prečítal z dokladu model - over ich' }, 'ai') : null, ' ', s.source === 'ai' ? txt(s.why) : s.why) : null, s.note ? h('div', { class: 'warnbox' }, s.note) : null,
    s.source === 'ai' && f.tax_group != null ? h('p', { class: 'hint' }, 'Odpisová skupina je návrh modelu - over ju podľa prílohy č. 1 zákona o dani z príjmov.') : null,
    h('div', { class: 'fgrid' }, grid), settle ? h('label', { class: 'chk' }, settle, ' ', 'doklad hneď vybaviť bez účtovania') : null,
    h('div', { class: 'bar', style: 'margin:0' }, h('button', { 'data-key': 'post', onclick: save }, EVID[W].btn), full ? h('button', { class: 'sec', onclick: full, title: 'Otvorí úplný formulár v evidencii s týmito údajmi' }, 'Všetky polia') : null,
      s.source ? h('button', { class: 'sec', onclick: async () => { await api('POST', C(`/documents/${d.id}/suggest`), { obj: W }); await done(); }, title: 'Pri tomto doklade sa už nenavrhne' }, 'Nenavrhovať') : null));
}
function evidBox(d, reload) {
  if (isClient()) return [];
  const out = [], may = canPost() && ['FP', 'ID', 'PD', 'ZP'].includes(d.kind);
  (d.links || []).forEach(l => { const E = EVID[l.obj]; out.push(h('div', { class: 'note next' }, h('b', {}, tx(E.one) + ': '), h('span', { class: 'link', onclick: () => { closePane(); S.view = E.view; location.hash = `${S.cid}/${E.view}`; nav(); E.open(l.obj_id); } }, txt(l.label)))); });
  if (!may) return out;
  (d.suggest_lost || []).forEach(x => out.push(h('p', { class: 'hint lost' }, x)));      // čo z návrhu modelu program nepoužil a prečo
  const sug = d.suggest || [], line = s => { const f = s.fields; return [f.plate, f.name, f.cost ? fmt(f.cost) + ' €' : null, f.principal ? fmt(f.principal) + ' €' : null, f.n ? tx(`${f.n} splátok`) : null].filter(Boolean).join(' · '); };
  sug.forEach(s => out.push(h('details', { class: 'card evid', open: sug.length === 1 && s.source === 'ai' }, h('summary', {}, h('span', { class: 'tag w' }, tx('Do evidencie: ') + tx(EVID[s.obj].t)), ' ', txt(line(s))), evidForm(d, s, reload))));
  const slot = h('div');      // prázdny formulár na požiadanie: doklad patrí do evidencie, hoci to program nenavrhol
  if (d.status !== 'settled') out.push(h('div', { class: 'bar evidadd' }, h('span', { class: 'hint' }, 'Zapísať do evidencie:'), Object.entries(EVID).map(([k, E]) => h('button', { class: 'sec', onclick: () => {
    const base = { asset: { name: d.text || '', cost: null, date_in: d.date_tax || d.date_issue, account: '022' }, vehicle: { name: '' }, schedule: { name: d.text || '', partner: d.partner || '', start_date: d.date_issue } }[k];
    slot.replaceChildren(h('div', { class: 'card evid' }, h('b', {}, E.one), evidForm(d, { obj: k, fields: base }, reload))); const i = slot.querySelector('input'); if (i) i.focus(); } }, E.t))), slot);
  return out;
}

/* Zdôvodnenie návrhu v plnom znení a upozornenia (POZOR, kontroly importu miezd, riadky výpisu na overenie) každé vo vlastnom rámčeku. */
function noteParts(d) {
  let note = d.ai_note || ''; const warns = [];
  ((d.meta && d.meta.payroll && d.meta.payroll.warnings) || []).forEach(w => { note = note.replace('. ' + w, ''); warns.push(w); });
  const i = note.indexOf(' | POZOR: '); if (i >= 0) { warns.push(...note.slice(i + 10).split('; ')); note = note.slice(0, i); }
  const parts = note.split(/; POZOR: /); note = parts.shift(); warns.push(...parts);
  if (d.status !== 'posted' && !d.groups) ((d.meta && d.meta.bank_notes) || []).forEach(w => warns.push(w));      // riadky výpisu na overenie (bank.import_statement)
  const m = /^\[([^\]]+)\]\s*([\s\S]*)$/.exec(note);
  const inReg = (d.links || []).some(l => l.obj === 'vehicle') || (d.entries || []).some(e => e.vehicle);      // vozidlo je medzitým v evidencii: upozornenie, že v nej nie je, už neplatí
  return { engine: m ? m[1] : null, text: (m ? m[2] : note).trim(), warns: [...new Set(warns.map(w => w.replace(/^POZOR: /, '').trim()).filter(w => w && !(inReg && /^(osobné auto nie je v evidencii vozidiel|kategória vozidla na doklade nie je)/.test(w))))] };
}
const warnBoxes = d => [...noteParts(d).warns, ...(d.car && d.car.warn ? [d.car.warn] : []), ...((d.car || {}).hints || [])].map(w => h('div', { class: 'warnbox' }, w));
const spIban = x => (x || '').replace(/(.{4})/g, '$1 ').trim(), freshIban = (p, iban) => !!(p && p.iban_new && (p.iban || '').replace(/\s/g, '').toUpperCase() === iban);
/* Účet na úhradu z faktúry, ktorý nikto neoveril (ledger.iban_states): platiteľa DPH overí zoznam Finančnej správy sám, pri ostatných ho jedným stlačením potvrdí účtovník. */
function payBox(d, run) {
  const a = d.pay_account; if (!a || isClient() || (a.state !== 'new' && a.fs !== 'not_listed')) return null;
  const why = a.fs === 'not_listed' ? 'Dodávateľ je platiteľ DPH, ale tento účet Finančnej správe neoznámil.' : a.fs === 'no_accounts' ? 'Dodávateľ má IČ DPH, ale v zozname Finančnej správy nemá žiadny účet.' : a.fs === 'no_list' ? 'Zoznam účtov z Finančnej správy nie je načítaný, účet sa nedal porovnať.' : 'Dodávateľ nie je slovenský platiteľ DPH, účet sa nedá porovnať so zoznamom Finančnej správy.';
  const ok = async () => { if (!confirm(tx(`Overil si u dodávateľa ${d.partner || ''}, že účet ${spIban(a.iban)} je jeho? Účet sa zapíše ako overený a ďalšie faktúry naň upozorňovať nebudú.`))) return;
    try { await api('POST', C(`/partners/${d.partner_id}/ibans`), { iban: a.iban, note: tr('overený pri doklade') }); } catch (e) { return; } toast('Účet dodávateľa je overený'); await loadLookups(); run(); };
  return h('div', { class: 'warnbox', id: 'pay-account' }, h('b', {}, a.state === 'new' ? 'Neoverený účet na úhradu: ' : 'Účet na úhradu: '), h('span', { class: 'acct' }, spIban(a.iban)), ' ', tr(why), ' ',
    a.state === 'new' ? h('span', {}, 'Over ho telefonicky alebo podľa staršej zmluvy, nie podľa kontaktu z tejto faktúry.') : null, ' ',
    a.state === 'new' && canPost() ? h('button', { class: 'sec', id: 'btn-iban-ok', onclick: ok }, 'Účet je overený') : null);
}
/* Vozidlo z evidencie má iný režim, než s akým sú riadky navrhnuté (cars.state): program ponúkne prepočet, sám nič nezmení. */
function carBox(d, run) {
  const r = d.car && d.car.recalc; if (!r || isClient() || myRole() === 'readonly') return null;
  const vat = !!S.L.company.vat_payer, sums = [vat && r.now !== r.new ? tx(`odpočítaná DPH ${fmt(r.now)} → ${fmt(r.new)}`) : null, r.pp_now !== r.pp_new ? tx(`nedaňová časť ${fmt(r.pp_now)} → ${fmt(r.pp_new)}`) : null].filter(Boolean).join(', ');
  return h('div', { class: 'note next', id: 'car-recalc' }, h('span', {}, r.same ? tx(`Riadky ešte nie sú priradené k vozidlu ${r.plate}.`) : tx(`Vozidlo ${r.plate} má v evidencii iný režim, než s akým sú riadky navrhnuté.`) + (sums ? ' ' + tx('Po prepočte:') + ' ' + sums + '.' : '')), ' ',
    h('button', { class: r.same ? 'sec' : '', id: 'btn-car', title: 'Nahradí riadky vozidla podľa jeho režimu v evidencii; pôvodné riadky sa dajú vrátiť', onclick: run }, r.same ? 'Priradiť riadky k vozidlu' : 'Prepočítať riadky'));
}
function noteBox(d) {
  const n = noteParts(d); if (!n.text) return null;
  const rules = !n.engine || /^(pravidlá|program)/.test(n.engine), stmt = /^Spárované/.test(n.text), whole = stmt || !rules ? tr(n.text) : n.text, part = rules && !stmt ? x => x : txt;        // poznámka výpisu má preklad celá, návrh pravidiel po bodoch, text modelu žiadny
  const items = whole.split(rules ? /; (?=\S)/ : /\n+/).map(x => x.trim()).filter(Boolean);
  const old = !rules && n.text.length === 500;       // staršia verzia programu ukladala z odpovede modelu len prvých 500 znakov
  return h('div', { class: 'why-box' }, h('div', { class: 'cap' }, h('b', {}, d.ai_conf != null ? 'Zdôvodnenie návrhu' : 'Poznámka'), n.engine ? h('span', { class: 'hint' }, txt(rules ? tr(n.engine) : 'model ' + n.engine)) : null),
    items.length > 1 ? h('ul', {}, items.map(x => h('li', {}, part(x)))) : h('p', {}, part(items[0])),
    old ? h('p', { class: 'hint' }, 'Staršia verzia programu uložila len začiatok zdôvodnenia. Celé ho dá Navrhnúť znova.') : null);
}

// Doklady pripojené ku karte majetku alebo k zmluve: zoznam s otvorením dokladu, odpojenie a pripojenie podľa interného čísla dokladu.
async function linkBox(obj, objId) {
  const box = h('div', { class: 'card', style: 'margin-top:12px' });
  const draw = rows => { const no = h('input', { placeholder: 'číslo dokladu, napr. FP2026-0031', style: 'width:230px' });
    box.innerHTML = ''; box.append(h('b', {}, 'Doklady'), h('span', { class: 'hint', style: 'margin-left:8px' }, obj === 'asset' ? 'obstarávacia faktúra a ďalšie doklady ku karte' : 'zmluva v PDF, dodatky a ďalšie doklady'),
      rows.length ? h('div', { style: 'margin:6px 0' }, rows.map(r => h('div', {}, h('span', { class: 'link', onclick: () => openDocIf(r.id) }, r.number), ` ${r.ext_number || ''} ${r.text || r.file_name || ''}${r.total ? ' · ' + fmt(r.total) : ''} `,
        isClient() ? null : h('span', { class: 'link', title: 'Odpojiť doklad (doklad sa nemaže)', onclick: async () => { await api('DELETE', C('/links/' + r.link_id)); draw(await api('GET', C(`/links?obj=${obj}&obj_id=${objId}`))); } }, '×')))) : h('p', { class: 'hint' }, 'Zatiaľ žiadny doklad.'),
      isClient() ? null : h('div', { class: 'bar' }, no, h('button', { class: 'sec', onclick: async () => { if (!no.value.trim()) return; draw(await api('POST', C('/links'), { obj, obj_id: objId, number: no.value.trim() })); } }, 'Pripojiť doklad'))); };
  draw(await api('GET', C(`/links?obj=${obj}&obj_id=${objId}`)));
  return box;
}

// doklad z pošty: iniciály odosielateľa z časti adresy pred zavináčom (eva.novakova@ -> EN, eva@ -> EV), nie "PE" zo slova pošta
const mailInitials = a => { const w = (a.split('@')[0] || '').split(/[._+-]+/).filter(Boolean); return (w.length > 1 ? w[0][0] + w[1][0] : (w[0] || '?').slice(0, 2)).toUpperCase(); };
const altDigit = e => (/^(?:Digit|Numpad)(\d)$/.exec(e.code || '') || [])[1] || (/^\d$/.test(e.key) ? e.key : '');
function closePane() { S.small = false; const id = S.docId, big = $('#wrap').classList.contains('docs'); S.docId = S.rowUndo = null; $('#pane').classList.remove('open'); $('#pane').innerHTML = ''; $('#wrap').classList.remove('paned', 'docs', 'nodoc'); document.querySelectorAll('#dok tr.sel').forEach(tr => tr.classList.remove('sel'));
  jbarFit();
  if (big) { const row = document.querySelector(`#dok tr[data-doc="${id}"]`); if (row) { row.focus(); row.scrollIntoView({ block: 'nearest' }); } } }      // späť v zozname na riadku dokladu
/* Rozloženie dokladu: v Dokladoch je doklad veľký vľavo a účtovanie vpravo cez celé okno, zoznam sa schová; na ostatných obrazovkách
   (Denník, Saldokonto) ostáva doklad v paneli vpravo. Prepínač v hlavičke dokladu si pamätá voľbu pre obe miesta zvlášť, hranicu možno posunúť myšou. */
const bigKey = () => S.view === 'doklady' ? 'docBig' : 'docBigElse';
const paneAside = () => { S.small = true; placePane(); };        // formulár na obrazovke (faktúra, prijatá faktúra, doklad): otvorený doklad ustúpi do panela vedľa neho
const docBig = () => !isClient() && !S.small && innerWidth > 1100 && !dirtyForm($('#main')) && (localStorage[bigKey()] ?? (S.view === 'doklady' ? '1' : '0')) === '1';
function placePane() {
  const p = $('#pane'), w = $('#wrap'); if (!p.classList.contains('open')) return;
  const big = docBig(), more = p.querySelector('.pane-more'), head = p.querySelector('.pane-head'), body = p.querySelector('.pane-body');
  w.classList.toggle('docs', big); w.classList.toggle('nodoc', big && !p.querySelector('.docbox'));
  if (more && head && body) (big ? head : body).append(more);      // údaje a karty dokladu: pri veľkom doklade pod riadkami, v paneli pod dokladom (presun nenačíta PDF znova)
  if (localStorage.docW) p.style.setProperty('--docw', localStorage.docW + '%');
  const t = p.querySelector('#btn-big'); if (t) { t.textContent = tr(big ? 'Doklad do panela' : 'Veľký doklad'); }
  const back = p.querySelector('#btn-back'); if (back) back.style.display = big ? '' : 'none';
  jbarFit();
}
const jbarFit = () => { const j = $('#main .jbar'); if (j && j.offsetHeight) $('#main').style.setProperty('--jbar', j.offsetHeight + 'px'); };      // lišta denníka sa pri otvorenom paneli zalomí: hlavička tabuľky ostáva pod ňou
const splitter = () => h('div', { class: 'pane-split', title: 'Potiahnutím zmeníš šírku dokladu', onpointerdown: e => { const el = e.currentTarget, p = $('#pane'); el.setPointerCapture(e.pointerId); p.classList.add('drag');
  el.onpointermove = x => { const r = p.getBoundingClientRect(), v = Math.min(75, Math.max(30, 100 * (x.clientX - r.left) / r.width)); localStorage.docW = v.toFixed(1); p.style.setProperty('--docw', localStorage.docW + '%'); };
  el.onpointerup = el.onpointercancel = () => { el.onpointermove = null; p.classList.remove('drag'); }; } });
// Poradie dokladov na obrazovke Doklady (S.docOrder): Alt+šípka dole/hore otvorí ďalší alebo predchádzajúci, po schválení sa otvorí ďalší na spracovanie.
async function nextPending(after) {
  const list = await api('GET', C('/documents?status=inbox,proposed')), order = S.docOrder || [], i = order.indexOf(after);
  const later = i < 0 ? null : order.slice(i + 1).find(x => list.some(d => d.id === x && d.rows));
  return later || (list.find(d => d.rows) || {}).id || null;
}
function stepDoc(dir) {
  const order = S.docOrder || [], i = order.indexOf(S.docId), to = i < 0 ? null : order[i + dir];
  if (to != null) openDoc(to);
}
async function openDoc(id) {
  S.docId = id; S.small = false;
  const d = await api('GET', C('/documents/' + id));
  const p = $('#pane'); p.innerHTML = ''; p.classList.add('open'); $('#wrap').classList.add('paned'); if (S.rowUndo && S.rowUndo.doc !== id) S.rowUndo = null;
  document.querySelectorAll('tr[data-doc]').forEach(tr => tr.classList.toggle('sel', +tr.dataset.doc === id));
  const st = { inbox: ['na spracovanie', ''], proposed: ['návrh - čaká na schválenie', 'w'], posted: ['zaúčtovaný', 'ok'], settled: ['vybavený bez účtovania', ''] }[d.status];
  const open = !['posted', 'settled'].includes(d.status), sett = (d.meta && d.meta.settled) || null;
  const seen = extra => ({ ver: d.ver, reload: () => openDoc(id), ...extra });      // stav dokladu, ktorý náhľad ukazuje: zmena, schválenie aj zmazanie platia len preň
  const settle = async () => { const rd = (d.meta && d.meta.read) || {}, r = prompt(tr('Dôvod, prečo sa doklad neúčtuje (uvidí ho aj klient):'), rd.decision && rd.decision !== 'book' ? firstSentence(rd.reason || '') : '');      // len prvá veta dôvodu: ďalšie sú pokyny pre účtovníka, klient ich nemá čítať
    if (r == null) return; if (r.trim().length < 3) return toast('Napíš dôvod, prečo sa doklad neúčtuje', true);
    await api('POST', C(`/documents/${id}/settle`), { reason: r.trim() }, false, seen()); toast('Vybavené bez účtovania'); nav(); if (S.view === 'doklady') await vDoklady(); openDocIf(id); };
  const act = async (path, method = 'POST') => { const a = await api(method, C(`/documents/${id}${path}`), undefined, false, seen());
    if (a && a.needs_confirm) { if (!confirm(a.needs_confirm.split('\n').map(x => tr(x)).join('\n'))) return; await api(method, C(`/documents/${id}${path}`), { force: true }, false, seen()); }
    nav(); if (path === '' && method === 'DELETE') { closePane(); go(S.view); return; }
    const nxt = path === '/post' ? await nextPending(id) : null;      // po schválení sa otvorí ďalší doklad na spracovanie
    toast(path === '/post' ? tx(`Zaúčtovaný ${d.number}`) + (nxt ? '' : tx(' - žiadny ďalší doklad na spracovanie')) : 'Hotovo');
    await openDoc(nxt || id); if (S.view !== 'doklady') go(S.view); else vDoklady(); };
  const m = d.meta || {}, inv = ['FV', 'ZV'].includes(d.kind) && m.invoice, gone = d.ipostar && d.ipostar.locked;       // gone = faktúra je u odberateľa, menia sa len účty riadkov
  // oprava hlavičky po založení: partner, číslo, VS, dátumy, text, pri návrhu aj suma; riadky idú s hlavičkou (aj obdobie DPH)
  const outsideFv = d.kind === 'FV' && !!m.external, corrNo = (m.corrects && m.corrects.number) || (m.read && m.read.credit_of && (m.read.credit_of.ext_number || m.read.credit_of.number)) || '';
  const editHead = () => {
    const E = {}, f = (k, t, el, cls) => h('label', { class: cls || '' }, t, E[k] = el);
    const save = async () => {
      const body = { partner: E.partner.value.trim(), ext_number: E.ext.value.trim(), vs: E.vs.value.trim(), date_issue: E.di.iso, date_tax: E.dt.iso, date_due: E.dd.iso || null, text: E.text.value.trim() };
      if (E.corr) body.corrects = E.corr.value.trim();
      if (E.vp) body.vat_period = E.vp.value.trim();
      if (E.bd && priorDate(body.date_tax)) { if (!E.bd.iso) return toast('Neplatný dátum', true); body.book_date = E.bd.iso; }
      if (!body.date_issue || !body.date_tax) return toast('Neplatný dátum', true);
      try { if (E.total) body.total = E.total.value.trim() ? money(E.total.value) : 0; } catch (err) { return toast(err.message, true); }
      if (body.partner && body.partner !== (d.partner || '') && !confirmNew({ partner: body.partner })) return;
      const yo = body.book_date ? yearOk(body.book_date) && { other_year: true } : yearOk(body.date_issue, body.date_tax); if (!yo) return;
      let r = await api('PATCH', C('/documents/' + id), { ...yo, ...body }, false, seen());
      if (r.needs_confirm) { if (!confirm(tr(r.needs_confirm))) return; r = await api('PATCH', C('/documents/' + id), { ...yo, ...body, force: true }, false, seen()); }
      toast(r.changed.length ? tx(`Hlavička dokladu ${r.number} opravená`) : 'Bez zmeny'); if (r.note) alert(tr(r.note)); await loadLookups(); nav(); await openDoc(id); if (S.view === 'doklady') vDoklady(); else go(S.view);
    };
    const form = h('form', { class: 'f card', style: 'margin:8px 0', onsubmit: e => e.preventDefault(),
      onkeydown: e => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); openDoc(id); } else if (e.key === 'Enter') { e.preventDefault(); e.stopPropagation(); save(); } } },
      f('partner', 'Partner', h('input', { value: d.partner || '', list: 'dl-partner' }), 'w2'), f('ext', 'Číslo dokladu', h('input', { value: d.ext_number || '' })), f('vs', 'VS', h('input', { value: d.vs || '' })),
      f('di', 'Vystavený', dateIn(d.date_issue)), f('dt', 'Dodanie', dateIn(d.date_tax)), f('dd', 'Splatnosť', dateIn(d.date_due)),
      d.status !== 'posted' ? f('total', 'Suma s DPH', h('input', { value: d.total ? fmt(d.total) : '', style: 'text-align:right' })) : null,
      f('text', 'Text', h('input', { value: d.text || '' }), 'w2'),
      d.kind === 'FP' || outsideFv ? f('corr', 'Opravuje faktúru č. (dobropis)', h('input', { id: 'head-corr', value: corrNo, title: 'Číslo pôvodnej faktúry, ktorú tento doklad opravuje. Opravná faktúra ide v kontrolnom výkaze do oddielu C a v saldokonte sa páruje s pôvodnou faktúrou.' })) : null,
      d.kind === 'FP' && d.prior ? f('bd', 'Dátum účtovania', dateIn(d.prior.date)) : null,
      d.kind === 'FP' && S.L.company.vat_payer ? f('vp', 'Odpočet DPH v období', h('input', { value: d.vat_period || '', placeholder: (d.date_tax || d.date_issue || '').slice(0, 7), style: 'width:90px',
        title: 'Neskoro doručená faktúra: obdobie (RRRR-MM), v ktorom sa odpočíta daň. Prázdne = obdobie dodania. Platí pre odpočet; samozdanenie ostáva v období dodania.' })) : null,
      h('div', { class: 'bar', style: 'flex-basis:100%' }, h('button', { onclick: save, title: 'Enter' }, 'Uložiť hlavičku'), h('button', { class: 'sec', type: 'button', onclick: () => openDoc(id), title: 'Esc' }, 'Zrušiť'),
        h('span', { class: 'hint' }, d.status === 'posted' ? 'Riadky denníka s pôvodným dátumom, partnerom a VS dokladu sa zmenia s hlavičkou; dátum dodania určuje obdobie DPH.' : 'Po doplnení partnera, čísla, dátumov a sumy sa dá navrhnúť predkontácia.')));
    headSum.replaceWith(form); E.partner.focus(); E.partner.select();
  };
  let headTbl, chain = Promise.resolve();
  // opravy riadkov idú po jednej: ďalšia už nesie stav po predchádzajúcej
  const patchRow = (r, body) => { const job = chain.then(() => apiAsk('PATCH', C('/entries/' + r.id), body, seen({ ver: r.ver, doc: d.ver }))).then(x => { r.ver = x.ver; d.ver = x.doc_ver; return x; }); chain = job.catch(() => { }); return job; };
  // riadky návrhu sa opravujú priamo tu: text, MD, D a kód DPH; Enter ide na to isté pole ďalšieho riadka. Zaúčtované riadky sa menia v denníku.
  const saving = new Set(), editable = d.status !== 'posted';
  // platobné doklady (výpis, pokladnica, interný doklad): riadok má vlastného partnera a VS, podľa nich sa páruje v saldokonte
  const payDoc = ['BV', 'PD', 'ID'].includes(d.kind), pairBox = {};
  const pairCell = r => { const q = r.pair; if (!q) return '';
    const from = r.clears_ref ? h('span', { class: 'hint' }, 'vyjasňuje riadok ', h('span', { class: 'link', onclick: () => openDoc(r.clears_doc) }, r.clears_ref)) : null;
    if (from && q.state !== 'cleared') return [from, q.state === 'paired' ? h('span', { class: 'link', onclick: () => openDoc(q.doc_id) }, q.doc_number) : q.state === 'no_invoice' ? h('span', { class: 'tag w', title: 'K tomuto partnerovi a symbolu nie je v saldokonte faktúra: preddavok, alebo iný partner či VS' }, 'bez faktúry') : null];
    if (q.state === 'paired') return h('span', { class: 'link', title: q.balance != null ? tx(`Spárované s dokladom ${q.doc_number}; na položke je zo zaúčtovaných riadkov otvorené ${fmt(Math.abs(q.balance))}`) : null, onclick: () => openDoc(q.doc_id) }, q.doc_number);
    if (q.state === 'no_invoice') return h('span', { class: 'tag w', title: 'K tomuto partnerovi a symbolu nie je v saldokonte faktúra: preddavok, alebo iný partner či VS' }, 'bez faktúry');
    if (q.state === 'incomplete') return h('span', { class: 'tag bad', title: 'Riadok na saldokontnom účte potrebuje partnera aj VS, inak ostane v saldokonte nepriradený' }, 'chýba partner alebo VS');
    if (q.state === 'cleared') return h('span', { class: 'tag ok', title: 'Riadok výpisu ostáva tak, ako bol zaúčtovaný; opravil ho interný doklad' }, 'vyjasnené dokladom ', q.docs.map(x => [h('span', { class: 'link', onclick: () => openDoc(x.doc_id) }, x.number), ' ']));
    if (q.state === 'clears') return h('span', { class: 'hint' }, 'vyjasňuje riadok ', h('span', { class: 'link', onclick: () => openDoc(q.doc_id) }, q.ref));
    if (r.unclear && !editable) return [unclearTag(r), q.docs.map(x => h('span', { class: 'link', onclick: () => openDoc(x.doc_id) }, x.number)),
      q.proposal ? h('span', { class: 'link', title: 'Program našiel doklad k tejto platbe a pripravil interný doklad; otvor ho a schváľ', onclick: () => openDoc(q.proposal.doc_id) }, tx(`návrh ${q.proposal.number}`)) : null,
      clearRole() ? h('button', { class: 'sec mini', 'data-clear': r.id, title: 'Vytvorí interný doklad: vyberieš položku alebo účet, riadok výpisu ostane bez zmeny', onclick: () => clearOpen([r.id]) }, 'Vyjasniť') : null];
    return [h('span', { class: 'tag bad', title: 'Program nevie, čo táto platba je. Vyber položku, s ktorou sa má spárovať, alebo doplň účet, partnera a VS. Inak sa zaúčtuje na účet nevyjasnených platieb a počká na vyjasnenie.' }, 'nespárované'),
      editable ? q.candidates.map(c => h('button', { class: 'sec', style: 'padding:1px 6px;font-size:12px;white-space:nowrap', title: tx(`Spárovať: účet ${c.account}, ${c.partner || ''}, VS ${c.ref}, otvorené ${fmt(c.balance)}`),
        onclick: async () => { await Promise.all([...saving]); await patchRow(r, { [q.side]: c.account, partner_id: c.partner_id, ref: c.ref, ...(c.clears_id ? { clears_id: c.clears_id } : {}) }); if (d.groups && canPost()) return approve([r.id], 'one'); toast(tx(`Spárované s ${c.doc_number}`)); await openDoc(id); if (S.view === 'dennik') vDennik(); } },
        `${c.doc_number} · ${fmt(c.balance)}`)) : null]; };
  // platobný doklad: pod každým riadkom druhý riadok cez celú šírku s partnerom, VS a párovaním (panel je úzky, stĺpce by sumu vytlačili von)
  const payRows = (t, list, extra) => { if (!payDoc) return t;
    [...t.tBodies[0].rows].forEach((tr, n) => { const r = list[n];
      tr.after(h('tr', { class: tr.className + ' sub' }, h('td', {}), h('td', { colspan: tr.cells.length - 1, style: 'padding-top:0' }, h('div', { style: 'display:flex;gap:6px;align-items:center;flex-wrap:wrap' },
        editable ? [cell(r, 'partner', '90px;flex:1 1 90px', 'dl-partner'), cell(r, 'ref', '88px')] : h('span', { class: 'hint' }, [r.partner, rowVs(r) ? 'VS ' + rowVs(r) : null].filter(Boolean).join(' · ')),
        pairBox[r.id] = h('span', { style: 'display:flex;gap:6px;align-items:center;flex-wrap:wrap' }, pairCell(r)), extra ? extra(r) : null)))); [...tr.cells].forEach(c => { c.style.borderBottom = '0'; }); });
    return t; };
  const pairRefresh = async () => { const f = await api('GET', C('/documents/' + id)); for (const e of f.entries) { const r = d.entries.find(x => x.id === e.id), b = pairBox[e.id]; if (r && b) { r.pair = e.pair; r.partner_id = e.partner_id; r.unclear = e.unclear; r.clears_ref = e.clears_ref; r.clears_doc = e.clears_doc; b.replaceChildren(...[].concat(pairCell(r) || []).flat().filter(Boolean)); } } };
  // riadky sa v náhľade aj pridávajú a mažú; pri výpise nie (riadky dáva banka) a pri faktúre vystavenej v programe tiež nie (riadky dáva jej formulár)
  const rowsOpen = editable && ['inbox', 'proposed'].includes(d.status) && !isClient() && myRole() !== 'readonly' && !(m.invoice && !m.external) && !['BV', 'EK'].includes(d.kind) && !['uzavierka', 'asset'].includes(d.source);
  const cell = (r, k, w, list) => !editable || (k === 'amount' && (r.currency || !rowsOpen)) ? (k === 'vat_code' ? (r.vat_code ? `${r.vat_code} ${r.vat_part || ''}` : '') : k === 'amount' ? fmt(r.amount) : r[k] ?? '') : h('input', { value: k === 'amount' ? fmt(r.amount) : (k === 'ref' ? rowVs(r) : r[k]) ?? '', list: list || null, 'data-k': k, placeholder: k === 'partner' ? 'partner' : k === 'ref' ? 'VS' : null, class: 'cell' + (k === 'text' || k === 'partner' ? '' : k === 'amount' ? ' amt' : ' acct'), style: `width:${w}` + '',
    title: k === 'vat_code' && r.vat_part ? tx(`časť ${r.vat_part}`) : k === 'text' ? (r.text || null) : k === 'partner' ? (r.partner || null) : null,
    onmouseleave: e => e.target.classList.remove('left'), onfocus: e => e.target.classList.remove('left'),
    // odmietnutá oprava ostáva v poli tak, ako bola napísaná, pole je červené s dôvodom v bubline a doklad sa nedá schváliť, kým ju používateľ neopraví alebo nevráti (Esc)
    onchange: e => { if (e.target._dead) return; const i = e.target, bad = why => { i.classList.toggle('bad', !!why); i.title = why || (k === 'text' || k === 'partner' ? i.value : ''); }; let v; try { v = k === 'vat_code' ? (vatCanon(i.value) || null) : k === 'amount' ? money(i.value) : i.value.trim(); if (k === 'amount' && !v) throw new InputError(tx('Suma riadku nesmie byť nulová')); } catch (err) { toast(err.message, true); bad(err.message); return; }
      if ((v ?? '') === ((k === 'ref' ? rowVs(r) : r[k]) ?? '')) { bad(''); return; }
      if (k === 'partner' && v && !confirmNew({ partner: v })) { i.value = r[k] ?? ''; bad(''); p._declined = Date.now(); return; }
      const job = patchRow(r, { [k]: v }).then(async saved => { if (k === 'ref') v = isUnclear(saved) ? saved.bank_vs : saved.ref; else if (k === 'md' || k === 'd') { r.ref = saved.ref; r.bank_vs = saved.bank_vs; r.clears_id = saved.clears_id; r.md = saved.md; r.d = saved.d; const vs = i.closest('tr').nextElementSibling && i.closest('tr').nextElementSibling.querySelector('[data-k=ref]'); if (vs) vs.value = rowVs(r) || ''; } r[k === 'ref' && isUnclear(saved) ? 'bank_vs' : k] = v; bad(''); i.value = k === 'amount' ? fmt(v) : v ?? ''; checkSum(); i.classList.add('saved'); setTimeout(() => i.classList.remove('saved'), 900);
        if (payDoc && ['partner', 'ref', 'md', 'd'].includes(k)) { if (k === 'partner') await loadLookups(); await pairRefresh(); if (d.groups && (k === 'md' || k === 'd') && !d.groups.singles.includes(r.id)) await restate(); } }, err => { if (err instanceof InputError) toast(err.message, true); bad(tr(err.message) || tx('Zmena sa neuložila')); }).finally(() => saving.delete(job));
      saving.add(job); },
    onkeydown: e => { if (e.key === 'Enter' && !e.ctrlKey) { e.preventDefault(); e.target.classList.add('left'); let nx = e.target.closest('tr').nextElementSibling; while (nx && !nx.querySelector(`[data-k=${k}]`)) nx = nx.nextElementSibling; (nx && nx.querySelector(`[data-k=${k}]`) || e.target).focus(); if (!nx) e.target.blur(); }
      else if (e.key === 'Delete' && e.ctrlKey && rowsOpen) { e.preventDefault(); e.target._dead = 1; delRow(r); }
      else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); e.target.value = k === 'amount' ? fmt(r.amount) : (k === 'ref' ? rowVs(r) : r[k]) ?? ''; e.target.classList.remove('bad'); e.target.blur(); } } });
  // kontrola súčtu faktúry: riadky na 321 (311) proti sume dokladu, priebežne pri každej zmene
  const sumBox = h('span', { id: 'row-sum' }), side = d.kind === 'FP' ? '321' : '311', bal = () => Math.round(100 * d.entries.reduce((x, r) => x + (r.amount || 0) * ((r.d || '').startsWith(side) ? 1 : 0) - (r.amount || 0) * ((r.md || '').startsWith(side) ? 1 : 0), 0) * (side === '321' ? 1 : -1)) / 100;
  const missing = () => ['FP', 'FV'].includes(d.kind) && d.total && (d.currency || 'EUR') === 'EUR' ? Math.round(100 * (d.total - bal())) / 100 : null;
  const checkSum = () => { const x = missing(); sumBox.replaceChildren(); if (x == null || (!d.entries.length && !rowsOpen)) return;
    sumBox.append(h('span', { class: 'tag ' + (Math.abs(x) < 0.005 ? 'ok' : 'w') }, Math.abs(x) < 0.005 ? tx('riadky sedia so sumou dokladu') : tx(`riadky ${fmt(bal())}, doklad ${fmt(d.total)}, rozdiel ${fmt(x)}`))); };
  const reloadDoc = async () => { nav(); await openDoc(id); if (S.view === 'dennik') vDennik(); else if (S.view === 'doklady') vDoklady(); };
  const undo = (label, fn) => { S.rowUndo = { doc: id, label, fn }; };
  const back = r => Object.fromEntries(['date', 'text', 'md', 'd', 'amount', 'partner_id', 'center_id', 'project_id', 'vat_code', 'vat_part', 'vat_period', 'vat_country', 'vat_rate', 'vat_base', 'pp', 'op', 'dppo_note', 'dppo_row', 'ref', 'ref_d', 'vehicle_id', 'currency', 'fc_amount', 'fx_rate', 'fx_of', 'clears_id'].map(k => [k, r[k]]));
  const setRows = async rows => { const x = await api('PUT', C(`/documents/${id}/entries`), { entries: rows }, false, seen()); d.ver = x.ver; return x; };
  const delRow = async r => { await Promise.all([...saving]); await api('DELETE', C('/entries/' + r.id), undefined, false, seen({ ver: r.ver, doc: d.ver }));
    undo(tx(`Riadok ${r.md} / ${r.d} ${fmt(r.amount)} je zmazaný.`), async () => { await api('POST', C('/entries'), { ...back(r), doc_id: id, force: true, other_year: true }); }); await reloadDoc(); };
  const delAll = async () => { const old = d.entries.map(back); await Promise.all([...saving]); await setRows([]); undo(tx(`Vymazané riadky návrhu: ${old.length}.`), () => setRows(old)); await reloadDoc(); };
  const undoBar = () => S.rowUndo && S.rowUndo.doc === id ? h('div', { class: 'undo', id: 'row-undo' }, h('span', {}, S.rowUndo.label), S.rowUndo.fn ? h('button', { class: 'sec', onclick: async e => { e.target.disabled = true; const u = S.rowUndo; S.rowUndo = null; await u.fn(); await reloadDoc(); } }, S.rowUndo.back || 'Vrátiť späť') : null) : null;
  // nový riadok: Enter uloží a kurzor ostáva v ďalšom prázdnom. Pri faktúre sa k základu s kódom DPH doplní aj riadok dane.
  const newRow = () => { const N = {}, first = d.entries[0] || {}, inv2 = ['FP', 'FV'].includes(d.kind); let auto = false;
    const ni = (k, o = {}) => N[k] = h('input', { value: o.v ?? '', 'data-n': k, list: o.list || null, placeholder: o.ph || null, title: o.title || null, class: o.cls || '', onkeydown: async e => { if (e.key === 'Enter' && !e.ctrlKey) { e.preventDefault(); e.stopPropagation(); await add(); } else if (e.key === 'Escape') { e.stopPropagation(); e.target.value = ''; e.target.blur(); } } });
    const add = async () => { let body;
      try { const code = vatCanon(N.vat.value) || null, c2 = code && S.L.vat_codes.find(x => x.code === code); let amount = money(N.amount.value), tax;
        if (!N.md.value.trim() || !N.d.value.trim()) { (N.md.value.trim() ? N.d : N.md).focus(); return toast('Doplň účty MD a D', true); }
        if (!amount) { N.amount.focus(); return toast('Doplň sumu riadka', true); }
        if (auto && inv2 && c2 && c2.rate && ['in', 'out'].includes(c2.side)) { const all = amount; amount = Math.round(100 * all / (1 + c2.rate / 100)) / 100; tax = Math.round(100 * (all - amount)) / 100; }      // ponúknutá suma je s daňou: základ sa z nej vypočíta a daň je zvyšok, aby spolu dali presne ju
        body = { doc_id: id, date: first.date || d.date_tax || d.date_issue, text: N.text.value.trim() || d.text || '', md: N.md.value.trim(), d: N.d.value.trim(), amount, vat_code: code, partner_id: d.partner_id || first.partner_id || null, ref: first.ref || d.vs || null, with_vat: inv2 && !!code, ...(tax ? { vat_amount: tax } : {}) };
      } catch (x) { return toast(x.message, true); }
      const n0 = d.entries.length; await Promise.all([...saving]); await apiAsk('POST', C('/entries'), body, { reload: () => openDoc(id) }); S.rowUndo = null; S.rowNew = true; await reloadDoc();
      const n1 = $('#pane').querySelectorAll('#pane-rows tr.rw').length; toast(n1 - n0 > 1 ? 'Riadok aj riadok DPH pridané' : 'Riadok pridaný'); };
    const row = h('tr', { class: 'new', id: 'row-new' }, h('td', { colspan: 2 }, ni('text', { ph: 'nový riadok: text' })), h('td', {}, ni('md', { list: 'dl-acct', v: d.kind === 'FV' ? '311' : '', ph: 'MD', cls: 'acct' })), h('td', {}, ni('d', { list: 'dl-acct', v: d.kind === 'FP' ? '321' : '', ph: 'D', cls: 'acct' })),
      h('td', {}, ni('amount', { ph: 'suma', cls: 'amt' })), h('td', {}, ni('vat', { list: 'dl-vat', ph: 'DPH' })), h('td', { class: 'x' }, h('span', { class: 'link', title: 'Pridať riadok (Enter)', onclick: () => add() }, '+')));
    N.amount.onfocus = () => { const x = missing(); if (!N.amount.value && x > 0.004) { N.amount.value = fmt(x); auto = true; N.amount.select(); } }; N.amount.oninput = () => { auto = false; };
    if (S.rowNew) { S.rowNew = null; setTimeout(() => { if (N.md.isConnected) (d.kind === 'FV' ? N.d : N.md).focus(); }, 30); }
    return row; };
  const drawRows = () => { if (d.groups) return drawStatement(); checkSum(); const t = d.entries.length || rowsOpen ? rowsTable() : h('p', { class: 'hint' }, 'Doklad zatiaľ nemá riadky denníka.');
    if (d.entries.length || rowsOpen) { t.id = 'pane-rows'; const W = { 'Dátum': 74, MD: 56, D: 56, Suma: 84, DPH: 56, '': 26, 'Str.': 46, PP: 64 }; [...t.tHead.rows[0].cells].forEach((c, i) => { const w = W[COLT[i]]; if (w) c.style.width = w + 'px'; }); if (rowsOpen) t.tBodies[0].append(newRow()); }
    return h('div', {}, h('div', { class: 'scroll-x' }, t), h('div', { class: 'bar rowbar' }, sumBox, h('span', { style: 'flex:1' }),
      rowsOpen && d.entries.length > 1 ? h('button', { class: 'sec', id: 'btn-delall', title: 'Zmaže všetky navrhnuté riadky; doklad ostane na spracovanie a riadky sa dajú vrátiť', onclick: delAll }, 'Vymazať návrh') : null), undoBar()); };
  let COLT = [];
  const rowsTable = (list = d.entries, extra) => { const cols = [{ k: 'date', t: 'Dátum', f: r => dsk(r.date) },
      { k: 'text', t: 'Text', f: r => cell(r, 'text', '100%') },
      { k: 'md', t: 'MD', cls: 'acct', f: r => cell(r, 'md', (d.entries || []).some(x => (x.md || '').length > 4 || (x.d || '').length > 4) || d.kind === 'BV' ? '76px' : '58px', 'dl-acct') }, { k: 'd', t: 'D', cls: 'acct', f: r => cell(r, 'd', (d.entries || []).some(x => (x.md || '').length > 4 || (x.d || '').length > 4) || d.kind === 'BV' ? '76px' : '58px', 'dl-acct') }, { k: 'amount', t: 'Suma', num: 1, f: r => cell(r, 'amount', '82px') },
      { k: 'vat_code', t: 'DPH', f: r => cell(r, 'vat_code', '58px', 'dl-vat') },
      rowsOpen ? { k: 'x', t: '', cls: 'x', f: r => h('span', { class: 'link', title: 'Zmazať riadok (Ctrl+Delete)', onclick: () => delRow(r) }, '×') } : null,
      d.entries.some(r => r.center || r.project) ? { k: 'center', t: 'Str.', f: r => [r.center, r.project].filter(Boolean).join(' / ') } : null,
      d.entries.some(r => r.pp) ? { k: 'pp', t: 'PP', num: 1, f: r => r.pp ? fmt(r.pp) : '' } : null].filter(Boolean);
      COLT = cols.map(c => c.t); return payRows(table(cols, list, { rowClass: r => (r.status === 'draft' && !d.groups ? 'draft' : '') + ' rw' }), list, extra); };
  const sized = t => { const W = { 'Dátum': 74, MD: 70, D: 70, Suma: 84, DPH: 40, '': 26, 'Str.': 46, PP: 64 }; [...t.tHead.rows[0].cells].forEach((c, i) => { const w = W[COLT[i]]; if (w) c.style.width = w + 'px'; }); t.classList.add('strows'); return h('div', { class: 'scroll-x' }, t); };
  /* Výpis v návrhu: skupiny s jedným schválením, páry na potvrdenie, zvyšok po jednom. Po poslednom schválenom riadku sa výpis zaúčtuje sám. */
  const approve = async (ids, mode, off) => { await Promise.all([...saving]); const bad = p.querySelector('input.cell.bad'); if (bad) { bad.focus(); return toast(bad.title, true); }
    const send = force => api('POST', C(`/documents/${id}/rows/approve`), { ids, mode, off: !!off, ...(force ? { force: true } : {}) }, false, seen());
    let r = await send(); if (r.needs_confirm) { if (!confirm(r.needs_confirm.split('\n').map(x => tr(x)).join('\n'))) return; r = await send(true); }
    nav(); if (r.posted) { toast(tx(`Všetky riadky sú schválené, výpis ${d.number} je zaúčtovaný`)); S.stOpen = null; await openDoc(id); if (S.view === 'doklady') vDoklady(); else go(S.view); return; }
    toast(off ? 'Schválenie zrušené' : tx(`Schválené riadky: ${r.approved}`)); S.stOne = mode === 'one' && !off; await restate(r); };
  const restate = async fresh => { const f = fresh || await api('GET', C('/documents/' + id)); if (S.docId !== id || !rowsBox.isConnected) return; d.entries = f.entries; d.groups = f.groups; d.bank = f.bank; d.ver = f.ver; Object.keys(pairBox).forEach(k => delete pairBox[k]);
    const y = p.querySelector('.pane-head').scrollTop; rowsBox.replaceChildren(drawRows()); p.querySelector('.pane-head').scrollTop = y; const row1 = S.stOne && rowsBox.querySelector('#st-singles [data-todo-acct]'), nx = row1 || rowsBox.querySelector('[data-todo]'); S.stOne = false; if (nx) { nx.focus({ preventScroll: !row1 }); if (nx.select) nx.select(); } };
  const drawStatement = () => { const G = d.groups, by = new Map(d.entries.map(r => [r.id, r])), can = canPost(), st = S.stOpen && S.stOpen.doc === id ? S.stOpen : (S.stOpen = { doc: id, open: new Set(), off: new Set(), edit: new Set() });
    const one = [...G.singles, ...G.pairs.filter(i => st.edit.has(i))].map(i => by.get(i)), pairs = G.pairs.filter(i => !st.edit.has(i)).map(i => by.get(i)), box = h('div', { id: 'statement', onkeydown: e => { if (e.key === 'Enter' && e.repeat) e.preventDefault(); } });       // podržaný Enter neschváli ďalšiu skupinu
    const people = G.groups.length + (pairs.length ? 1 : 0) + one.length, sect = (t, n, hint) => h('div', { class: 'sthead' }, h('b', {}, t), h('span', { class: 'tag' }, n), hint ? h('span', { class: 'hint' }, hint) : null);
    box.append(h('div', { class: 'bar stsum', id: 'st-sum' }, h('span', { class: 'tag' + (G.todo ? ' w' : ' ok') }, tx(`riadkov ${G.rows}, na rozhodnutie ${G.todo}`)), h('span', { class: 'hint' }, tx(`schválení ešte ${people}`)),
      d.bank ? h('span', { class: 'tag ' + (d.bank.ok ? 'ok' : 'bad'), title: d.bank.ok ? null : 'Podrobnosti sú nižšie na karte výpisu' }, d.bank.ok ? tx(`Stavy výpisu sedia s účtom ${d.bank.account}`) : tx(`Stavy výpisu NESEDIA s účtom ${d.bank.account}`)) : null));
    if (G.paypal && can) { const pp = async (mode, b) => { b.disabled = true; let r; try { r = await api('PUT', C('/paypal'), { mode, account: mode === 'account' ? G.paypal : null }); } catch (e) { b.disabled = false; return; } toast(r.paypal === '315' ? 'PayPal sa vedie ako brána na 315.110' : tx(`PayPal sa vedie ako vlastný účet ${r.paypal}`)); await loadLookups(); await restate(); };
      box.append(h('div', { class: 'warnbox', id: 'paypal-ask' }, 'Z účtu odišla platba cez PayPal. Platí firma aj zo zostatku na PayPale? Odpoveď sa uloží k firme, zmeniť sa dá v Nastaveniach pri bankových účtoch.',
        h('div', { class: 'bar', style: 'margin-top:6px' }, h('button', { class: 'mini', id: 'pp-own', onclick: e => pp('account', e.target) }, tx(`Áno, viesť ho ako účet ${G.paypal}`)), h('button', { class: 'sec mini', id: 'pp-gate', onclick: e => pp('gateway', e.target) }, 'Nie, je to len brána (315.110)')))); }
    if (G.groups.length) { box.append(sect('Skupiny', G.groups.length, 'Jedno schválenie za skupinu. Klik na názov ukáže riadky; riadok, ktorý do skupiny nepatrí, pred schválením odškrtni.'));
      box.append(h('table', { class: 'stgroups', id: 'st-groups' }, h('tbody', {}, G.groups.map(g => { const key = g.key, sel = () => g.ids.filter(i => !st.off.has(i)), wide = h('tr', { class: 'stopen' }), btn = h('button', { class: 'mini', 'data-group': key }), lab = () => { const n = sel().length; btn.disabled = !n; btn.textContent = g.new ? tx(`Potvrdiť nový účet ${g.account}`) : n === g.count ? tr('Schváliť skupinu') : tx(`Schváliť ${n} z ${g.count}`); };
        btn.onclick = async () => { if (g.new) { btn.disabled = true; let f; try { f = await api('POST', C(`/documents/${id}/rows/confirm-account`), { account: g.account }, false, seen()); } catch (e) { btn.disabled = false; return; } toast(tx(`Účet ${g.account} je potvrdený, skupina sa dá schváliť`)); await restate(f); const b = rowsBox.querySelector(`[data-group="${key}"]`); if (b) b.focus(); return; } approve(sel(), 'group'); };
        if (can) btn.dataset.todo = 1;
        const show = () => { const on = st.open.has(key); tg.textContent = (on ? '▾ ' : '▸ ') + tr(g.title); wide.replaceChildren(); if (on) wide.append(h('td', { colspan: 5 }, sized(rowsTable(g.ids.map(i => by.get(i)), r => h('label', { class: 'chk stchk' }, h('input', { type: 'checkbox', 'data-in': r.id, checked: !st.off.has(r.id), onchange: e => { e.target.checked ? st.off.delete(r.id) : st.off.add(r.id); lab(); } }), 'patrí do skupiny'))))); };
        const tg = h('button', { class: 'link-btn', onclick: () => { st.open.has(key) ? st.open.delete(key) : st.open.add(key); show(); } }); lab(); show();
        return [h('tr', {}, h('td', {}, tg, g.unclear ? h('span', { class: 'tag w', title: 'Po schválení ostanú na účte nevyjasnených platieb a počkajú na doklad' }, 'ostane na overenie') : null, h('div', { class: 'hint' }, tr(g.why))), h('td', { class: 'num nw' }, g.count), h('td', { class: 'num nw' }, (g.out ? '-' : '+') + fmt(g.sum)),
          h('td', {}, h('b', { class: 'acct' }, g.account), ' ', h('span', { class: 'hint' }, tr(g.account_name)), g.new ? h('div', {}, h('span', { class: 'tag w', title: 'Účet sa v tejto firme ešte nepoužil. Potvrď ho raz, potom sa skupina schvaľuje ako ostatné.' }, 'nový účet')) : null, g.warn ? h('div', { class: 'tag bad', style: 'white-space:normal' }, tr(g.warn)) : null), h('td', { class: 'num' }, can ? btn : null)), wide]; })))); }
    if (pairs.length) { const n = () => pairs.filter(r => !st.off.has(r.id)), b = h('button', { class: 'mini', id: 'btn-pairs', onclick: () => approve(n().map(r => r.id), 'pairs') }), lab = () => { b.disabled = !n().length; b.textContent = tx(`Potvrdiť označené páry (${n().length})`); }; if (can) b.dataset.todo = 1; lab();
      box.append(sect('Páry na potvrdenie', pairs.length, 'Vľavo platba z banky, vpravo doklad, ktorý podľa programu uhrádza. Čo nesedí, odškrtni.'));
      box.append(h('table', { class: 'stpairs', id: 'st-pairs' }, h('tbody', {}, pairs.map(r => { const out = r.md !== (d.meta.account || '221'), q = r.pair || {};
        return h('tr', {}, h('td', { style: 'width:24px' }, h('input', { type: 'checkbox', 'data-pair': r.id, 'aria-label': r.text, checked: !st.off.has(r.id), onchange: e => { e.target.checked ? st.off.delete(r.id) : st.off.add(r.id); lab(); } })), h('td', { class: 'nw' }, dsk(r.date)), h('td', {}, r.text), h('td', { class: 'num nw' }, (out ? '-' : '+') + fmt(r.amount)),
          h('td', {}, q.doc_id ? h('span', { class: 'link', onclick: () => sheetOver(q.doc_id) }, q.doc_number) : h('span', { class: 'acct' }, out ? r.md : r.d), ' ', r.partner || '', r.ref ? h('span', { class: 'hint' }, ` VS ${r.ref}`) : null, h('div', { class: 'hint' }, tr(r.bank_why || ''))), h('td', { style: 'width:60px' }, can ? h('button', { class: 'sec mini', 'data-edit': r.id, title: 'Presunie riadok medzi riadky po jednom, kde sa dá zmeniť účet, partner a VS', onclick: () => { st.edit.add(r.id); rowsBox.replaceChildren(drawRows()); } }, 'zmeniť') : null)); }))), h('div', { class: 'bar', style: 'margin:6px 0' }, can ? b : null)); }
    if (one.length) { box.append(sect('Po jednom', one.length, 'Vyber ponúknutý doklad, alebo napíš účet, partnera a VS a potvrď riadok. Riadok bez dokladu môže ostať na účte nevyjasnených platieb.'));
      const t = rowsTable(one, r => [['pair', 'check'].includes(r.bank_kind) || (r.bank_why && r.bank_why !== 'nespárované' && !['hand', 'card', 'cardback'].includes(r.bank_kind)) ? h('span', { class: 'hint' }, tr(r.bank_why || '')) : null, can ? h('button', { class: isUnclear(r) ? 'sec mini' : 'mini', 'data-ok': r.id, 'data-todo': 1, title: 'Enter = potvrdiť riadok a prejsť na ďalší', onclick: () => approve([r.id], 'one') }, isUnclear(r) ? 'nechať na overenie' : 'potvrdiť') : null]); t.id = 'pane-rows'; const own = d.meta.account || '221'; [...t.querySelectorAll('tr.rw:not(.sub)')].forEach((tr2, i) => { const a = tr2.querySelector(`[data-k=${one[i].md === own ? 'd' : 'md'}]`); if (a) a.dataset.todoAcct = 1; }); const w = sized(t); w.id = 'st-singles'; box.append(w); }
    if (G.done.length) { const w = h('div', {}); box.append(h('details', { class: 'stdone', id: 'st-done', open: st.open.has('done') || null, ontoggle: e => { if (e.target.open) { st.open.add('done'); if (!w.children.length) w.append(sized(rowsTable(G.done.map(i => by.get(i)), r => can && r.bank_ok !== 'program' ? h('button', { class: 'sec mini', 'data-undo': r.id, onclick: () => approve([r.id], 'one', true) }, 'zrušiť schválenie') : h('span', { class: 'hint' }, r.bank_ok === 'program' ? 'VS a suma sedia' : null)))); } else st.open.delete('done'); } },
      h('summary', {}, tx(`Hotové riadky (${G.done.length})`)), w)); }
    return box; };
  // zmena riadka v denníku vedľa otvoreného náhľadu: náhľad si riadky načíta znova, aby sa schvaľovalo to, čo ukazuje (príloha sa neprekresľuje)
  const rowsBox = h('div', {}, drawRows());
  S.paneRows = async docId => {
    if (docId !== id || S.docId !== id || !rowsBox.isConnected || saving.size || p.querySelector('input.cell.bad')) return;
    const f = await api('GET', C('/documents/' + id)); if (S.docId !== id || !rowsBox.isConnected) return;
    if (!f.entries.length !== !d.entries.length || f.status !== d.status) return openDoc(id);
    d.entries = f.entries; d.ver = f.ver; d.groups = f.groups; Object.keys(pairBox).forEach(k => delete pairBox[k]); rowsBox.replaceChildren(drawRows());
  };
  // doklad v schránke, pri ktorom čítanie našlo firmu ako dodávateľa (issued) alebo nevedelo určiť stranu (unsure): vystavená faktúra mimo programu
  const rd = (d.meta || {}).read || {}, outside = d.kind === 'FV' && !!m.external;
  const unsure = d.status === 'inbox' && !d.entries.length && !isClient() && rd.party && rd.party.role === 'unknown' && ['invoice', 'credit_note', 'receipt'].includes(rd.type);
  const asIssued = d.status === 'inbox' && !d.not_ours && !d.entries.length && !isClient() && ['FP', 'PD'].includes(d.kind) && d.file_name && (rd.issued ? ['invoice', 'credit_note'].includes(rd.type) : !rd.type || ['invoice', 'credit_note', 'other'].includes(rd.type));
  const headSum = h('div', { style: 'margin:8px 0' }, [d.partner, d.ext_number ? tx(`č. ${d.ext_number}`) : null, d.vs && d.vs !== d.ext_number ? `VS ${d.vs}` : null, d.date_tax ? tx(`dodanie ${dsk(d.date_tax)}`) : null,
    d.date_due ? tx(`splatnosť ${dsk(d.date_due)}`) : null, corrNo ? tx(`opravuje faktúru č. ${corrNo}`) : null, d.total ? `${fmt(d.total)} ${d.currency}` : null, d.vat_period ? tx(`odpočet DPH ${d.vat_period.slice(5)}/${d.vat_period.slice(0, 4)}`) : null].filter(Boolean).join(' · '));
  const order = S.docOrder || [], at = order.indexOf(id), visual = docVisual(d, id);
  // návrh znova: čo sa stalo, sa povie pri riadkoch (aj keď vyšlo to isté) a pôvodné riadky sa dajú vrátiť
  const propose = async e => { const b = e.currentTarget, old = d.entries.map(back); b.disabled = true; b.textContent = tx('Navrhuje sa…'); await Promise.all([...saving]);
    let r; try { r = await api('POST', C(`/documents/${id}/propose`), undefined, false, seen()); } catch (x) { b.disabled = false; b.textContent = tr(old.length ? 'Navrhnúť znova' : 'Navrhnúť predkontáciu'); return; }
    const q = r.proposal || {}, rules = /^pravidlá/.test(q.engine || '');
    if (q.same) undo(tx('Nový návrh vyšiel rovnako ako doterajšie riadky.') + ' ' + tx(rules ? 'Navrhli ho pravidlá a história partnera. Riadky oprav priamo tu, alebo ich vymaž a zapíš vlastné.' : 'Navrhol ho model. Riadky oprav priamo tu, alebo ich vymaž a zapíš vlastné.'), null);
    else if (old.length) { undo(tx(`Nový návrh nahradil riadky: predtým ${q.before}, teraz ${q.after}.`), async () => { const x = await api('GET', C('/documents/' + id)); d.ver = x.ver; await setRows(old); }); S.rowUndo.back = 'Vrátiť pôvodné riadky'; }
    else toast('Návrh je pripravený'); await reloadDoc(); };
  const recalcCar = async e => { const b = e.currentTarget, old = d.entries.map(back); b.disabled = true; await Promise.all([...saving]);
    try { await api('POST', C(`/documents/${id}/vehicle-rows`), { vehicle_id: d.car.recalc.vehicle_id }, false, seen()); } catch (err) { b.disabled = false; return; }
    undo(tx(`Riadky sú prepočítané podľa vozidla ${d.car.recalc.plate}.`), async () => { const now = await api('GET', C('/documents/' + id)); d.ver = now.ver; await setRows(old); }); S.rowUndo.back = 'Vrátiť pôvodné riadky'; await reloadDoc(); };
  p.append(h('div', { class: 'pane-bar bar' }, h('button', { class: 'sec', id: 'btn-back', title: 'Esc', onclick: closePane }, '← ' + tr('Zoznam')),
      h('h2', { style: 'margin:0' }, `${tr(S.L.kinds[d.kind] || d.kind)} ${d.number}`), confTag(d.ai_conf), h('span', { class: 'tag ' + st[1] }, st[0]), h('span', { style: 'flex:1' }),
      S.view === 'doklady' && order.length > 1 && at >= 0 ? h('span', { class: 'step' }, h('button', { class: 'sec', disabled: at < 1, title: 'Predchádzajúci doklad (Alt+šípka hore)', onclick: () => stepDoc(-1) }, '‹'), h('span', { class: 'hint' }, `${at + 1} / ${order.length}`), h('button', { class: 'sec', disabled: at >= order.length - 1, title: 'Ďalší doklad (Alt+šípka dole)', onclick: () => stepDoc(1) }, '›')) : null,
      isClient() ? null : h('button', { class: 'sec', id: 'btn-big', title: 'Prepne medzi dokladom cez celé okno a panelom vedľa obrazovky; voľba sa zapamätá', onclick: () => { const on = docBig(); S.small = false; localStorage[bigKey()] = on ? '0' : '1'; placePane(); } }, 'Veľký doklad'), h('button', { class: 'sec', onclick: closePane }, 'Zavrieť')),
    h('div', { class: 'pane-head' },
    h('div', { class: 'bar' },
      open && d.entries.length ? h('button', { onclick: async () => { if (document.activeElement && p.contains(document.activeElement)) document.activeElement.blur(); await Promise.all([...saving]);
        if (Date.now() - (p._declined || 0) < 1000) return toast('Zmena zrušená', true);      // nového partnera odmietol klikom na toto tlačidlo: doklad sa v tom istom kliknutí nezaúčtuje
        const bad = p.querySelector('input.cell.bad');
        if (bad) { toast(tx(`Doklad sa nezaúčtoval: oprava „${bad.value}“ sa neuložila - ${bad.title}`), true); bad.focus(); return; }
        if (payDoc) {       // platobný doklad: riadky, ktoré v saldokonte ostanú nepriradené, sa pred zaúčtovaním spočítajú
          const f = await api('GET', C('/documents/' + id)), nInc = f.entries.filter(e => e.pair && e.pair.state === 'incomplete').length;
          if (nInc && !confirm(tx(`Doklad ${d.number} má riadky na saldokontnom účte bez partnera alebo VS: ${nInc}. Zaúčtovať aj tak?`))) return;
        }
        act('/post'); }, id: 'btn-post', 'data-key': 'post', title: d.groups ? 'Zaúčtuje celý výpis naraz: jasné návrhy na navrhnuté účty, riadky bez účtu a nepotvrdené páry na účty nevyjasnených platieb' : null }, d.groups ? 'Zaúčtovať výpis' : 'Schváliť a zaúčtovať') : null,
      open && ['FP', 'FV'].includes(d.kind) && !gone ? h('button', { class: 'sec', id: 'btn-propose', title: 'Pravidlá, história partnera a model (ak ho má firma povolený) navrhnú riadky; doterajšie riadky návrhu nahradia a dajú sa vrátiť', onclick: propose }, d.entries.length ? 'Navrhnúť znova' : 'Navrhnúť predkontáciu') : null,
      d.status === 'inbox' && !d.entries.length && d.file_name && /\.(pdf|jpe?g|png|heic|heif|webp|tiff?)$/i.test(d.file_name) ? h('button', { class: d.meta && d.meta.read ? 'sec' : '', title: 'Prečíta súbor dokladu (model, ak ho má firma povolený, inak program z textu PDF), vyplní hlavičku a navrhne predkontáciu, alebo napíše, prečo sa doklad neúčtuje',
        onclick: async e => { e.target.disabled = true; e.target.textContent = tx('Číta sa…');
          try { const r = await api('POST', C(`/documents/${id}/read?wait=1`)); const o = (r.documents || [])[0];
            toast(!o ? (r.error ? tx('Čítanie zlyhalo: ') + tr(r.error) : 'Zo súboru sa nepodarilo nič prečítať - vyplň hlavičku ručne') : r.documents.length > 1 ? tx(`V súbore je viac dokladov: ${r.documents.length}`) : 'Doklad prečítaný', !o);
            await loadLookups(); nav(); if (S.view === 'doklady') vDoklady(); openDoc(o ? o.id : id); }
          catch (x) { openDoc(id); } } }, d.meta && d.meta.read ? 'Prečítať znova' : 'Prečítať doklad') : null,
      d.status === 'inbox' && !d.entries.length && d.meta && d.meta.read && d.meta.read.type === 'proforma' && !d.meta.read.issued && !isClient() ? h('button', { title: 'Otvorí formulár zálohovej faktúry prijatej s údajmi z prečítaného dokladu. Zálohová faktúra sa neúčtuje: je v saldokonte záväzkov a úhrada z výpisu sa na ňu spáruje podľa VS (314 / 221). Príloha prejde k nej.',
        onclick: () => { const r = d.meta.read, sup = Object.fromEntries(Object.entries(r.supplier || {}).filter(([k]) => k !== 'person')), sk = n => String(Math.round(n * 100) / 100).replace('.', ','), code = rate => { const cd = 'N' + Math.round(rate); return S.L.company.vat_payer && rate && S.L.vat_codes.some(x => x.code === cd) ? cd : ''; };
          const ls = (r.lines || []).length ? r.lines.map(l => ({ account: '314', base: sk(l.base), vat_code: code(l.rate) })) : d.total ? [{ account: '314', base: sk(d.total), vat_code: '' }] : [];
          closePane(); vPrijata('ZP', { from_doc: id, number: d.number, partner: sup.name || '', supplier: sup.name ? sup : null, ext: r.vs || r.number || '', di: d.date_issue, dd: r.date_due, lines: ls }); } }, 'Zaevidovať ako zálohovú faktúru') : null,
      unsure ? h('button', { id: 'btn-received', title: 'Program nevedel určiť, či faktúru firma vystavila alebo prijala. Týmto potvrdíš, že ju firma prijala od dodávateľa: prečíta sa znova ako prijatá faktúra a navrhne sa náklad.',
        onclick: async e => { e.target.disabled = true; e.target.textContent = tx('Číta sa…');
          try { const r = await api('POST', C(`/documents/${id}/read?wait=1&side=received`)); const o = (r.documents || [])[0]; toast(o ? 'Doklad prečítaný ako prijatá faktúra' : 'Zo súboru sa nepodarilo nič prečítať - vyplň hlavičku ručne', !o);
            await loadLookups(); nav(); if (S.view === 'doklady') vDoklady(); openDoc(o ? o.id : id); }
          catch (x) { openDoc(id); } } }, 'Je to prijatá faktúra') : null,
      asIssued ? h('button', { id: 'btn-issued', class: rd.issued || unsure ? '' : 'sec', title: 'Faktúra, ktorú firma vystavila mimo programu: otvorí formulár vystavenej faktúry s údajmi z prečítaného dokladu (odberateľ, číslo, dátumy, základy podľa sadzieb). Dostane poradové číslo z radu FVX, nie z radu faktúr programu, a neposiela sa cez poštára. Príloha prejde k nej.',
        onclick: () => { closePane(); vPrijata('FV', issuedPre(d, id)); } }, 'Zaevidovať ako vystavenú') : null,
      d.status === 'inbox' && !d.entries.length && d.total > 0 && !isClient() && !rd.issued && !['proforma', 'contract', 'bank_statement'].includes(((d.meta || {}).read || {}).type) ? h('button', { class: 'sec', title: 'Doklad na meno osoby z pracovnej cesty (hotel, cestovný lístok, parkovné) sa stane riadkom vyúčtovania pracovnej cesty a v schránke ostane ako vybavený bez účtovania',
        onclick: () => { S.tripPre = { doc_id: id, number: d.number, text: d.text || d.file_name || '', amount: d.total }; closePane(); go('cesty'); } }, 'Do cestovného vyúčtovania') : null,
      d.status === 'posted' && !gone ? h('button', { class: 'sec', onclick: () => act('/unpost') }, 'Vrátiť do návrhu') : null,
      d.status === 'settled' && !isClient() ? h('button', { class: 'sec', onclick: async () => { await api('POST', C(`/documents/${id}/unsettle`), undefined, false, seen()); toast('Doklad je späť v schránke'); nav(); if (S.view === 'doklady') await vDoklady(); openDocIf(id); } }, 'Vrátiť na spracovanie') : null,
      open && !isClient() && !['FV', 'ZV', 'BV'].includes(d.kind) && !d.entries.some(e => e.status === 'posted') ? h('button', { class: 'sec', title: 'Doklad, ktorý sa neúčtuje (zmluva, objednávka, doklad inej firmy, duplicita): ostane v evidencii s prílohou a dôvodom, ale nie medzi dokladmi na spracovanie', onclick: settle }, 'Vybaviť bez účtovania') : null,
      !['FV', 'ZV'].includes(d.kind) || outside ? h('button', { class: 'sec', id: 'btn-head', onclick: editHead, title: 'Partner, číslo dokladu, VS, dátumy a text' }, 'Upraviť hlavičku') : null,
      h('button', { class: 'sec', onclick: () => { S.jf = { doc_id: id, date_from: '', date_to: '' }; go('dennik'); } }, 'Upraviť riadky v denníku'),
      inv ? h('a', { href: `/api/v1${C('/documents/' + id + '/invoice.pdf')}`, target: '_blank' }, 'PDF') : null,
      inv ? h('a', { href: `/api/v1${C('/documents/' + id + '/invoice.pdf')}?lang=en`, target: '_blank', title: 'Faktúra s anglickými popismi' }, 'PDF EN') : null,
      d.kind === 'FV' && !outside ? h('a', { href: `/api/v1${C('/documents/' + id + '/peppol.xml')}`, target: '_blank' }, 'Peppol XML') : null,
      postarBox(d, id),
      inv && d.status !== 'posted' && inv.type !== 'advance' && !gone ? h('button', { class: 'sec', onclick: () => vFaktura(d.kind, d, true) }, 'Upraviť faktúru') : null,
      inv && !inv.type ? h('button', { class: 'sec', onclick: () => vFaktura(d.kind, d) }, 'Kópia') : null,
      inv && d.kind === 'FV' && d.status === 'posted' && (!inv.type || inv.type === 'final') ? h('button', { class: 'sec', onclick: () => vFaktura('FV', d, false, { corrects: { id, currency: d.currency || 'EUR', number: d.ext_number, date_tax: d.date_tax || d.date_issue } }) }, 'Opravná faktúra') : null,
      ['FP', 'ID', 'PD', 'MZ'].includes(d.kind) ? h('button', { class: 'sec', onclick: async () => { const k = await api('POST', C(`/documents/${id}/copy`)); toast('Kópia ' + k.number); nav(); if (S.view === 'doklady') vDoklady(); openDoc(k.id); } }, 'Kópia') : null,
      d.status !== 'posted' && !gone ? h('button', { class: 'danger', onclick: () => confirm('Zmazať doklad?') && act('', 'DELETE') }, 'Zmazať') : null),
    headSum,
    postarNo(d, 'warnbox'),
    outside ? h('div', { class: 'note', id: 'fv-outside' }, tx(`Faktúra vystavená mimo programu: jej číslo je ${d.ext_number || '(chýba)'}, ${d.number} je len poradové číslo v programe. Neposiela sa cez poštára a netlačí sa z nej PDF - jej podoba je v prílohe.`)) : null,
    gone ? h('div', { class: 'note' }, 'Faktúra je u odberateľa: v riadkoch sa dajú zmeniť len účty, všetko ostatné sa opravuje opravnou faktúrou (dobropisom).') : null,
    sett ? h('div', { class: 'note' }, h('b', {}, 'Vybavené bez účtovania: '), sett.reason, h('span', { class: 'hint' }, ` (${sett.by || ''} ${dsk((sett.at || '').slice(0, 10))})`)) : null,
    d.prior && !isClient() ? h('div', { class: 'warnbox' }, d.prior.text, ' ', d.prior.tax || null, d.prior.stale ? h('b', {}, ' ', d.prior.stale) : null) : null,
    payBox(d, reloadDoc), warnBoxes(d), h('div', { id: 'pane-clear' }), rowsBox, carBox(d, recalcCar), evidBox(d, reloadDoc), noteBox(d)),
    splitter(),
    h('div', { class: 'pane-body' },
    visual, h('div', { class: 'pane-more' },
    headTbl = h('table', {}, h('tbody', {}, [['Partner', d.partner], ['Číslo dokladu / VS', [d.ext_number, d.vs].filter(Boolean).join(' / ')],
      ['Vystavený / dodanie / splatnosť', [d.date_issue, d.date_tax, d.date_due].map(dsk).join(' / ')], ['Odpočet DPH v období', d.vat_period ? `${d.vat_period.slice(5)}/${d.vat_period.slice(0, 4)}` : ''], ['Suma', d.total ? fmt(d.total) + ' ' + d.currency : ''],
      ['Zdroj', d.source + (d.file_name ? ' - ' + d.file_name : '')], ['Text', d.text],
      ['Vytvoril', `${d.created_by || ''} ${dsk((d.created_at || '').slice(0, 10))}`], ['Riadky navrhol', [...new Set(d.entries.map(e => e.created_by).filter(Boolean))].join(', ')],
      ['Schválil a zaúčtoval', d.posted_by && d.status === 'posted' ? `${d.posted_by} ${dsk((d.posted_at || '').slice(0, 10))} ${(d.posted_at || '').slice(11, 16)}` : '']].filter(r => r[1]).map(r => h('tr', {}, h('th', { style: 'width:38%;position:static' }, r[0]), h('td', {}, r[1]))))),
    [['tax_rows', 'tax-rows'], ['fee_rows', 'fee-rows']].map(([k, idn]) => { const rs = m[k]; if (!rs || !rs.length) return null; const sum = fmt(rs.reduce((a, x) => a + (x.out ? x.amount : -x.amount), 0));
      return h('details', { class: 'card', id: idn, style: 'margin-top:8px' }, h('summary', {}, k === 'tax_rows' ? tx(`Rozpis dane z finančných transakcií: ${rs.length} pohybov, spolu ${sum}`) : tx(`Rozpis poplatkov platobných brán: ${rs.length} pohybov, spolu ${sum}`)),
        table([{ k: 'date', t: 'Dátum', f: r => dsk(r.date) }, { k: 'text', t: 'Text' }, { k: 'amount', t: 'Suma', num: 1, f: r => (r.out ? '-' : '+') + fmt(r.amount) }], rs)); }),
    d.bank ? h('div', { class: d.bank.ok ? 'card' : 'warnbox' }, h('b', {}, (d.bank.ok ? tx(`Stavy výpisu sedia s účtom ${d.bank.account}`) : tx(`Stavy výpisu NESEDIA s účtom ${d.bank.account}`)) + (d.bank.currency && d.bank.currency !== 'EUR' ? ` (${d.bank.currency})` : '')),
      d.bank.opening != null ? h('div', {}, tx(`Začiatočný stav: výpis ${fmt(d.bank.opening)}, účet pred výpisom ${fmt(d.bank.ledger_before)}`) + (d.bank.diff_opening ? tx(` - rozdiel ${fmt(d.bank.diff_opening)} (chýba alebo je navyše skorší výpis?)`) : '')) : null,
      d.bank.closing != null ? h('div', {}, tx(`Konečný stav: výpis ${fmt(d.bank.closing)}, účet po riadkoch výpisu ${fmt(d.bank.ledger_after)}`) + (d.bank.diff_closing ? tx(` - rozdiel ${fmt(d.bank.diff_closing)}`) : '')) : null) : null,
    inv ? h('div', { class: 'card', style: 'margin-top:8px;display:flex;gap:12px;align-items:center' },
      d.to_pay > 0 ? h('img', { src: `/api/v1${C('/documents/' + id + '/qr.svg')}?t=${d.to_pay}`, style: 'width:150px;height:auto', alt: 'QR kód PAY by square', onerror: e => { e.target.replaceWith(h('span', { class: 'hint' }, 'QR kód sa nedá vyrobiť - skontroluj IBAN firmy v Nastaveniach.')); } }) : null,
      h('div', {}, h('b', {}, `${d.to_pay < 0 ? tx('Na vrátenie') : tx('Na úhradu')} ${fmt(Math.abs(d.to_pay))} ${d.currency}`),
        inv.type === 'credit' ? h('div', { class: 'hint' }, `Opravná faktúra k faktúre ${inv.corrects.number}; rozdiel ide do r. 24 a 25 priznania za obdobie vyhotovenia (§ 25 ods. 3) a do KV oddielu C.1.`) :
        inv.type === 'advance' ? h('div', { class: 'hint' }, `Faktúra k prijatej platbe z ${dsk(inv.paid_on)} k zálohovej faktúre ${inv.zv_number}; daň 324/343, základ ide len do evidencie DPH.`, (inv.paid_on || d.date_tax || '') >= '2027-01-01' ? ' ' + tx('Tuzemskému odberateľovi je to od 1. 1. 2027 elektronická faktúra (§ 85o ods. 2 zákona o DPH): pošli ju cez doručovaciu službu do 15 dní od prijatia platby.') : '') : h('div', { class: 'hint' }, `QR kód na platbu, VS ${d.vs}, splatnosť ${dsk(d.date_due)}`),
        inv.type === 'final' ? h('div', { class: 'hint' }, `Vyúčtovanie zálohovej faktúry ${inv.advance.zv_number}: uhradené preddavkom ${fmt(inv.advance.cleared)}.`) : null,
        d.kind === 'ZV' ? h('div', {}, tx(`Uhradené: ${fmt(d.paid || 0)}`) + (d.status === 'posted' ? '' : ' (zatiaľ nevystavená)')) : null,
        d.kind === 'ZV' ? h('div', { class: 'hint' }, 'Zálohová faktúra sa neúčtuje. Platba z výpisu sa spáruje podľa VS na 221/324.') : null,
        d.kind === 'ZV' && d.linked && d.linked.length ? h('div', {}, 'Naviazané: ', d.linked.map(l => [h('span', { class: 'link', onclick: () => openDoc(l.id) }, `${l.type === 'advance' ? tx('k platbe') : tx('vyúčtovacia')} ${l.ext_number}`), ' '])) : null,
        d.kind === 'ZV' && d.status === 'posted' ? h('div', { class: 'bar', style: 'margin-top:8px' },
          S.L.company.vat_payer && d.paid > (d.linked || []).filter(l => l.type === 'advance').reduce((s, l) => s + l.total, 0) ? h('button', { class: 'sec', onclick: async () => { const k = await api('POST', C(`/documents/${id}/advance-invoice`)); toast('Faktúra k prijatej platbe ' + k.ext_number); nav(); if (S.view === 'doklady') vDoklady(); openDoc(k.id); } }, 'Faktúra k prijatej platbe') : null,
          !(d.linked || []).some(l => l.type === 'final') ? h('button', { class: 'sec', onclick: () => vFaktura('FV', d, false, { advance: { id, number: d.ext_number, paid: d.paid || 0 } }) }, 'Vyúčtovacia faktúra') : null) : null)) : null,
    d.kind === 'ZP' ? (() => { const dn = h('input', { placeholder: 'číslo dokladu dodávateľa', style: 'width:170px' }), done = (d.linked || []).filter(l => l.type === 'advance').reduce((s, l) => s + l.total, 0);
      return h('div', { class: 'card', style: 'margin-top:8px' }, h('b', {}, tx(`Na úhradu ${fmt(Math.max(0, d.total - d.paid))} ${d.currency}`)), tx(` (uhradené ${fmt(d.paid)} z ${fmt(d.total)})`),
        h('div', { class: 'hint' }, 'Prijatá zálohová faktúra sa neúčtuje. Je v saldokonte záväzkov na úhradu (aj do SEPA príkazu); platba z výpisu sa spáruje podľa VS na 314/221.'),
        d.linked && d.linked.length ? h('div', {}, 'Naviazané: ', d.linked.map(l => [h('span', { class: 'link', onclick: () => openDoc(l.id) }, `${l.type === 'advance' ? tx('doklad k platbe') : tx('vyúčtovacia')} ${l.ext_number}`), ' '])) : null,
        S.L.company.vat_payer && d.paid > done ? h('div', { class: 'bar', style: 'margin-top:8px' }, dn, h('button', { class: 'sec', onclick: async () => { const k = await api('POST', C(`/documents/${id}/received-payment-invoice`), { ext_number: dn.value }); toast('Daňový doklad k platbe ' + k.number); nav(); if (S.view === 'doklady') vDoklady(); openDoc(k.id); } }, 'Daňový doklad k platbe (343/314)')) : null,
        d.paid > 0 ? h('div', { class: 'hint' }, 'Vyúčtovaciu faktúru dodávateľa zaúčtuj bežne; v jej náhľade potom zvoľ Zúčtovať zálohu.') : null); })() : null,
    d.kind === 'FP' && d.advances && d.advances.length ? h('div', { class: 'card', style: 'margin-top:8px' }, h('b', {}, 'Zaplatené zálohy dodávateľa: '),
      d.advances.map(z => h('button', { class: 'sec', style: 'margin:4px', title: 'Zúčtuje 321/314 a opraví daň z dokladov k platbe 314/343', onclick: async () => { await api('POST', C(`/documents/${id}/settle-advance`), { zp_id: z.id }, false, seen()); toast('Záloha zúčtovaná'); await openDoc(id); if (S.view === 'dennik') vDennik(); } }, `Zúčtovať zálohu ${z.ext_number || z.number} (${fmt(z.paid)})`))) : null,
    d.kind === 'EK' && d.status !== 'posted' ? (() => {
      const regs = m.kind === 'detail' ? Object.keys(m.registers).filter(k => m.registers[k].count) : [''], box = {};
      return h('div', { class: 'card', style: 'margin-top:8px' }, h('b', {}, 'Platby kartou za mesiac (podľa výpisu z terminálu)'),
        h('div', { class: 'bar', style: 'margin-top:8px' }, regs.map(k => h('label', {}, k ? tx('pokladnica ') + k.slice(-4) : 'spolu', box[k] = h('input', { style: 'width:100px;text-align:right', value: (m.card || {})[k] ? String(m.card[k]).replace('.', ',') : '' }))),
          h('label', { title: 'Ak pokladničný systém eviduje dennú uzávierku ako Výber vrátane platieb kartou' }, box._f = h('input', { type: 'checkbox', checked: m.card_from === '261' }), 'výbery už obsahujú karty (z 261)'),
          h('label', { title: 'Účet 315 poskytovateľa terminálu, v každej firme rovnaký; výplaty z výpisu idú na ten istý účet' }, 'terminál', box._a = h('select', { id: 'ek-term' }, [h('option', { value: d.terminal.account }, d.terminal.account + ' ', tr(d.terminal.list.find(x => x.account === d.terminal.account).name)), ...d.terminal.list.filter(x => x.account !== d.terminal.account).map(x => h('option', { value: x.account }, x.account + ' ', tr(x.name)))])),
          h('button', { class: 'sec', onclick: async () => { await api('POST', C(`/documents/${id}/ekasa-card`), { ...Object.fromEntries(regs.map(k => [k, num(box[k].value)])), _from: box._f.checked ? '261' : 'cash', _account: box._a.value }, false, seen()); toast('Prepočítané'); await openDoc(id); if (S.view === 'dennik') vDennik(); } }, 'Preúčtovať na 315')),
        h('p', { class: 'hint' }, 'Export eKasa neobsahuje spôsob úhrady. Suma sa preúčtuje na účet terminálu z pokladnice, pri zaškrtnutí z účtu 261; pripísanie na účet ho potom uzavrie.'));
    })() : null,
    m.lines && !(visual && !m.read) ? [h('h3', {}, m.read ? 'Riadky prečítané z dokladu' : 'Štruktúrovaná faktúra (Peppol / UBL)'),
      table([{ k: 'name', t: 'Položka' }, { k: 'qty', t: 'Množ.', num: 1 }, { k: 'base', t: 'Základ', num: 1 }, { k: 'rate', t: '%', num: 1, f: r => r.rate }, { k: 'tax_category', t: 'Kat.' }], m.lines),
      h('p', { class: 'hint' }, `Dodávateľ: ${m.supplier?.name || ''} (${m.supplier?.ic_dph || m.supplier?.ico || ''}), IBAN ${m.iban || '-'}, spolu ${fmt(m.total)} ${m.currency}`)] : null)));
  placePane();
}
document.addEventListener('keydown', e => {
  const pane = $('#pane'), open = pane.classList.contains('open');
  if (e.ctrlKey && !e.altKey && e.key.toLowerCase() === 'k') { e.preventDefault(); firmFinder(); }
  // číslica podľa polohy klávesu (e.code): horný rad slovenskej klávesnice dáva +ľščťžýáí, nie číslice; numerický blok dáva číslicu v e.key
  else if (e.altKey && !e.ctrlKey && /^[1-9]$/.test(altDigit(e))) { e.preventDefault(); const k = NAV_KEYS[+altDigit(e) - 1]; if (viewsFor(myRole()).some(v => v[0] === k) && leaveMain()) go(k); }
  else if (e.altKey && !e.ctrlKey && altDigit(e) === '0' && S.L) { e.preventDefault(); if (leaveMain()) go('firmy'); }
  else if (e.ctrlKey && e.key === 'Enter' && !e.defaultPrevented) {      // formulár s kurzorom, inak schválenie otvoreného dokladu
    // návrh otvorený v bočnom paneli sa schvaľuje len z panela, zo zoznamu Doklady alebo keď kurzor nie je v žiadnom poli -
    // nie z poľa na inej obrazovke (filter denníka, dátum saldokonta), kde ho účtovník nevidí
    const inField = /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName || ''), paneOk = !inField || !!e.target.closest('#pane') || S.view === 'doklady';
    const b = keyButton(e.target, 'post') || (paneOk ? $('#btn-post') : null);
    if (b) { e.preventDefault(); const a = document.activeElement;
      if (a && a !== b && /^(INPUT|TEXTAREA)$/.test(a.tagName)) a.blur();      // rozpísané pole sa najprv potvrdí (dátum faktúry sa preberá až pri zmene poľa)
      if (b.isConnected) b.click(); if (a && a.isConnected && document.activeElement === document.body) a.focus(); } }
  else if (open && e.altKey && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) { e.preventDefault(); stepDoc(e.key === 'ArrowDown' ? 1 : -1); }
  else if (e.key === 'Insert' && !e.defaultPrevented && !e.ctrlKey && !e.altKey && !e.shiftKey && !open && $('#main details.enew, #main .ehead [data-new]')) { e.preventDefault(); enewOpen(); }      // evidencie: nový záznam
  else if (e.key === 'Escape' && !e.defaultPrevented) {
    const inField = /^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName);
    if (open && (pane.contains(e.target) || !inField)) return closePane();
    const b = keyButton(e.target, 'esc'); if (b) { e.preventDefault(); b.click(); }
  }
});

/* ------------------------------------------------------------------ doklady */
// Mzdy z MRP: po načítaní exportu povie, čo vzniklo, a upozornenia (chýbajúce odvody zamestnávateľa, nezvyčajný účet) ukáže v okne
function payrollDone(r) {
  const p = r.meta.payroll;
  toast(tx(`Mzdy ${p.label} z MRP: návrh dokladu ${r.number}, zamestnanci ${p.employees}, k výplate ${fmt(p.net)}`), p.warnings.length > 0);
  if (p.warnings.length) alert(tx(`Mzdy ${p.label} z MRP - skontroluj pred zaúčtovaním:`) + '\n\n' + p.warnings.map(w => '- ' + tr(w)).join('\n'));
}
async function upload(files, kind) {
  const bad = []; let taken = 0; S.docId = null;
  for (const f of files) {
    let r;      // odmietnutý súbor (duplicita, nečitateľný výpis) nesmie zastaviť ostatné - z mesačnej dávky by chýbalo všetko za ním
    try { r = await api('POST', C(`/inbox?filename=${encodeURIComponent(f.name)}&kind=${kind || 'FP'}`), await f.arrayBuffer(), true); }
    catch (e) { bad.push(`${f.name} - ${tr(e.message)}`); continue; }
    const st = r.stats, done = st && !st.rule && !st.unmatched && (r.rows || []).every(x => x.status === 'posted');
    if (r.archive) {        // zip, rar, 7z: každý súbor je vlastný doklad; čo sa nedalo prijať, vypíše sa s dôvodom
      toast(tx(`Archív ${r.archive}: prijaté súbory ${r.documents.length}`) + (r.skipped.length ? tx(`, neprijaté ${r.skipped.length}`) : ''), r.skipped.length > 0);
      if (r.skipped.length) alert(tx('Z archívu sa neprijali: ') + r.skipped.map(x => `${x.name} (${tr(x.reason)})`).join('; '));
      const last = r.documents.filter(x => x.id).pop(); if (last) S.docId = last.id; taken += r.documents.length; continue;
    }
    if (r.meta && r.meta.payroll) payrollDone(r); else
    toast(st ? tx(`Výpis načítaný: spárované ${st.paired + (st.advance || 0)}, splátky ${st.schedule}, podľa pravidiel ${st.rule}, nespárované ${st.unmatched}`) + (done ? tx(' - zaúčtovaný') : tx(' - čaká na schválenie')) + (r.bank && !r.bank.ok ? tx('; stavy výpisu nesedia s účtom - pozri doklad') : '') : tx(`Prijaté: ${f.name}`), !!(r.bank && !r.bank.ok));
    if (r.id || r.doc_id) { S.docId = r.id || r.doc_id; taken++; }
  }
  if (taken > 1) { S.docId = null; closePane(); }        // viac súborov: ukáže sa zoznam, posledný doklad by ho cez celé okno zakryl
  await loadLookups(); nav(); go('doklady'); if (S.docId) openDocIf(S.docId);
  if (bad.length) alert(tx(`Neprijaté súbory: ${bad.length} z ${files.length}`) + '\n\n' + bad.join('\n'));
}
// doklad zo schránky sa po prečítaní na pozadí môže zmeniť alebo zaniknúť (PDF výpis nahradí bankový výpis): náhľad sa otvorí, len ak doklad ešte je
async function openDocIf(id) {
  let r; try { r = await fetch('/api/v1' + C('/documents/' + id), { headers: hdrs(C(''))  }); } catch (e) { return; }
  if (r.ok) return openDoc(id);
  if (S.docId === id) { S.docId = null; closePane(); }
}
async function vDoklady() {
  const PEND = 'inbox,proposed', filt = S.dokF ?? PEND;      // '' = všetky doklady
  const [docs, od, pend, ip, mbox, bill] = await Promise.all([api('GET', C('/documents' + (filt ? '?status=' + filt : ''))), myRole() === 'readonly' ? {} : api('GET', C('/odoo')), filt === PEND ? null : api('GET', C('/documents?status=' + PEND)),
    myRole() === 'readonly' || isClient() ? {} : api('GET', C('/ipostar')), myRole() === 'readonly' || isClient() ? null : api('GET', C('/mailbox')), myRole() === 'readonly' || isClient() ? [] : api('GET', C('/billing'))]);
  const dsel = new Set(), nPend = (pend || docs).length, selectable = d => d.status !== 'posted' && d.rows;
  // čítanie dokladov (PDF, sken, fotka): doklad v schránke má stav čítania; kým sa niečo číta, zoznam sa sám obnoví
  const READ = { ask: ['otázka', 'w'], skip: ['neúčtuje sa', ''], error: ['neprečítané', 'bad'] }, nWait = docs.filter(d => d.waiting && !d.reading).length;
  const readAll = async () => { const r = await api('POST', C('/ai/read-inbox')); toast(r.queued.length ? tx(`Do čítania zaradené doklady: ${r.queued.length}`) : 'V schránke nie je čo čítať'); vDoklady(); };
  clearTimeout(S.readTimer);
  if (docs.some(d => d.reading)) S.readTimer = setTimeout(async function tick() {
    if (S.view !== 'doklady') return;
    let q; try { q = await (await fetch('/api/v1' + C('/ai/queue'), { headers: hdrs(C(''))  })).json(); } catch (e) { return; }
    if ((q.pending || []).length) { S.readTimer = setTimeout(tick, 2000); return; }
    nav(); vDoklady(); if (S.docId && $('#pane').children.length) openDocIf(S.docId);
  }, 2000);
  // fakturačné programy klienta (SuperFaktúra, KROS Fakturácia, Doklado): všetko naraz, výsledok jedným oznamom
  const pullBilling = async (btn, b) => {
    btn.disabled = true;
    try {
      const r = await api('POST', C(`/billing/${b.provider}/pull`)), seen = r.imported.filter(x => x.flags.length);
      toast(r.imported.length ? tx(`Prevzaté z ${b.name}: ${r.imported.length} nových dokladov do schránky`) : tx(`${b.name}: nič nové od ${dsk(r.since)} (dokladov v zozname ${r.listed})`), !!r.failed.length);
      const list = (head, rows) => rows.length ? head + '\n\n' + rows.slice(0, 15).join('\n') + (rows.length > 15 ? '\n...' : '') : null;
      const msg = [list(tx('Tieto doklady sa nepodarilo prevziať, pri ďalšom preberaní sa skúsia znova:'), r.failed.map(x => `${x.number}: ${tr(x.error)}`)),
        list(tx('Prevzaté doklady, ktoré treba pred schválením pozrieť:'), seen.map(x => `${x.number} (${x.ext_number}): ${x.flags.map(f => tr(f)).join('; ')}`)),
        list(tx('Klient tieto faktúry po prevzatí zmenil, v programe ostali v pôvodnej podobe:'), r.changed.map(x => x.number)),
        list(tx('Tieto faktúry už v programe boli a znova sa neprevzali:'), r.duplicate.map(x => x.ext_number))].filter(Boolean);
      if (msg.length) alert(msg.join('\n\n'));
    } finally { btn.disabled = false; }
    nav(); vDoklady();
  };
  // iPoštár: zoznam nových dokladov a potom jeden po druhom, aby dlhé preberanie nedržalo zápisy ostatných
  const pullPostar = async btn => {
    btn.disabled = true;
    try {
      const q = await api('GET', C('/ipostar/inbox')), n = { imported: 0, duplicate: [], foreign: [], unreadable: [], stored: [], nobody: [], failed: [], twin: [] };
      let down = 0, i = 0;       // chyba jedného dokladu nezastaví ostatné; koniec len pri chybe účtu (kľúč, kredit, počet požiadaviek) alebo keď služba trikrát za sebou neodpovedá
      for (; i < q.new.length && down < 3; i++) {
        btn.textContent = tx(`Preberám ${i + 1} z ${q.new.length}`);
        let r;
        try { r = await api('POST', C(`/ipostar/take/${encodeURIComponent(q.new[i])}`)); }
        catch (e) { if ([undefined, 401, 403, 429].includes(e.status) || (e.status === 400 && /iPoštár/.test(e.message))) throw e; r = { result: 'failed', id: q.new[i], error: e.message }; }
        down = r.unreachable ? down + 1 : 0;
        if (r.result === 'imported') { n.imported++; if ((r.flags || []).length) n.twin.push(`${r.number}: ${r.flags.map(f => tr(f)).join('; ')}`); }
        else if (r.result === 'duplicate') n.duplicate.push(r.number); else if (r.result === 'foreign') n.foreign.push(r.customer || '?');
        else if (r.result === 'unreadable') (r.number ? n.stored : n.unreadable).push(r.number || r.remote_id); else if (r.result === 'unknown_buyer') n.nobody.push(`${r.id} (${[r.supplier, r.customer].filter(Boolean).join(' - ')})`);
        else if (r.result === 'failed') n.failed.push(`${r.id}: ${tr(r.error)}`);
      }
      const rest = q.new.length - i, open = n.failed.length || n.nobody.length || rest;
      if (!open) await api('POST', C('/ipostar/pulled'), { listed: q.listed });
      toast(n.imported ? tx(`Prevzaté z iPoštár: ${n.imported} nových dokladov do schránky`) : open ? 'Z iPoštár sa niektoré doklady nepodarilo prevziať' : tx(`V iPoštár nie je nič nové (doručených dokladov od ${dsk(q.since)}: ${q.total})`), !!open);
      if (n.failed.length || rest) alert(tx(`Tieto doklady sa z iPoštár nepodarilo prevziať, ostávajú v zozname a pri ďalšom preberaní sa skúsia znova (${n.failed.length + rest}):`) + '\n\n' + n.failed.slice(0, 15).join('\n')
        + (rest ? '\n' + tx(`iPoštár neodpovedá, preberanie sa zastavilo - neskúšané doklady: ${rest}`) : ''));
      if (n.duplicate.length) alert(tx('Tieto faktúry už v programe boli (nahraté inou cestou) a znova sa neprevzali: ') + n.duplicate.join(', '));
      if (n.twin.length) alert(tx('Prevzaté doklady, ktoré treba pred schválením pozrieť:') + '\n\n' + n.twin.join('\n'));
      if (n.foreign.length) alert(tx(`Doklady adresované inej firme, ponechané u poštára bez zmeny: ${n.foreign.length} (${[...new Set(n.foreign)].slice(0, 10).join(', ')})`));
      if (n.nobody.length) alert(tx('Faktúry bez IČO, DIČ a IČ DPH odberateľa sa neprevzali, lebo kľúč iPoštár používa viac firiem a nedá sa overiť, komu patria:') + '\n\n' + n.nobody.join('\n'));
      if (n.unreadable.length) alert(tx(`Doklady, ktoré nie sú faktúrou v UBL a neprevzali sa: ${n.unreadable.length} (${n.unreadable.join(', ')}). Pozri ich v zákazníckej zóne iPoštár.`));
      if (n.stored.length) alert(tx(`Doručené doklady, ktoré nie sú faktúrou v UBL, sú v schránke ako súbor na ručné spracovanie: ${n.stored.join(', ')}`));
    } finally { await loadLookups(); nav(); vDoklady(); }
  };
  const pull = async () => {
    const r = await api('POST', C('/odoo/pull'));
    const blocked = !r.imported.length && r.can_receive === false;       // firma v Odoo ešte nie je registrovaná na príjem
    toast(r.imported.length ? tx(`Prevzaté z Odoo: ${r.imported.length} nových dokladov do schránky`) : tx(`V Odoo nie je nič nové (doručených faktúr spolu ${r.in_odoo})`)
      + (blocked ? tx(`. Firma v Odoo zatiaľ nemôže prijímať faktúry cez Peppol - stav: ${tr(r.peppol_state_text || 'neznámy')}. Kým stav nie je „odosielanie aj príjem“, odoslané faktúry jej neprídu.`) : ''), blocked);
    if (r.no_xml.length) alert(tx('Tieto faktúry sú v Odoo bez XML prílohy a neprevzali sa: ') + r.no_xml.join(', '));
    if ((r.duplicate || []).length) alert(tx('Tieto faktúry už v programe boli (nahraté inou cestou) a znova sa neprevzali: ') + r.duplicate.join(', '));
    await loadLookups(); nav(); vDoklady();
  };
  // Rozloženie: hore jedna lišta - filter, hľadanie, nahratie súborov, nový doklad - a hneď pod ňou zoznam. Súbory sa dajú pustiť kdekoľvek na obrazovku.
  const DROP = 'Pretiahni sem doklady: PDF alebo fotka (do schránky), Peppol/UBL XML (rozparsuje a navrhne predkontáciu), camt.053 XML (bankový výpis sa spáruje), export eKasa XLSX (sumárne obraty alebo evidované doklady po pokladniciach), export miezd z MRP map_pu*.dbf (návrh mzdového dokladu). ';
  const file = h('input', { type: 'file', multiple: true, style: 'display:none', onchange: e => upload(e.target.files) });
  const item = (t, fn) => h('button', { class: 'item', onclick: fn }, t);
  const menu = h('details', { class: 'menu', onkeydown: e => { if (e.key === 'Escape' && menu.open) { e.preventDefault(); e.stopPropagation(); menu.open = false; menu.firstChild.focus(); } } }, h('summary', {}, 'Nový doklad'),
    h('div', {}, item('Prijatá faktúra alebo dobropis', () => vPrijata('FP')), item('Zálohová faktúra prijatá (neúčtuje sa)', () => vPrijata('ZP')), item('Nová vystavená faktúra', () => vFaktura('FV')), item('Nová zálohová faktúra', () => vFaktura('ZV')), h('hr'),
      [['VPD', S.L.cash_names.VPD], ['PPD', S.L.cash_names.PPD], ['BV', 'Bankový výpis ručne'], ['ID', S.L.kinds.ID], ['MZ', S.L.kinds.MZ], ['PS', S.L.kinds.PS]].map(([k, t]) => item(t, () => vDoklad(k)))));
  // hľadanie: číslo, číslo faktúry, VS, partner, text, poznámka a suma (1574,40 aj 1 574,40 aj 1574.4)
  const flat = x => String(x).toLowerCase().replace(/[\u00a0\u202f]/g, ' ');
  const shown = () => { const q = flat((S.dokQ || '').trim()); return !q ? docs : docs.filter(d => { const t = d.total ? fmt(d.total) : ''; return flat([d.number, d.ext_number, d.vs, d.partner, d.text, d.ai_note, t, t.replace(/\s/g, ''), d.total || ''].join(' ')).includes(q); }); };
  const listBox = h('div'), selBar = h('div', { class: 'bar' }), count = h('span', { class: 'tag' });
  const approve = async () => { const ids = docs.filter(d => dsel.has(d.id) && selectable(d)).map(d => d.id); if (!ids.length) return;
    if (ids.length > 1 && !confirm(tx(`Schváliť a zaúčtovať vybrané doklady (${ids.length})?`))) return;
    const r = await api('POST', C('/documents-bulk/post'), { ids, vers: Object.fromEntries(docs.map(d => [d.id, d.ver])) }); toast(`Zaúčtované doklady: ${r.posted.length}` + (r.skipped.length ? tx(`; preskočené: ${r.skipped.map(x => `${x.number} (${tr(x.reason)})`).join(', ')}`) : ''), r.skipped.length > 0); nav(); vDoklady(); };
  // druhý riadok je len vtedy, keď je čo schvaľovať: tlačidlo bez výberu nič nespraví, viac dokladov naraz sa opýta raz
  const drawSel = () => { selBar.innerHTML = ''; selBar.style.display = canPost() && docs.some(selectable) ? '' : 'none'; if (selBar.style.display) return;
    selBar.append(h('button', { disabled: !dsel.size, onclick: approve }, tx(`Schváliť vybrané (${dsel.size})`)),
      h('button', { class: 'sec', onclick: () => { const all = shown().filter(selectable), on = all.some(d => !dsel.has(d.id)); all.forEach(d => on ? dsel.add(d.id) : dsel.delete(d.id)); drawList(); } }, 'Vybrať všetky návrhy')); };
  const COLS = [{ k: 'x', t: '', f: r => selectable(r) ? h('input', { type: 'checkbox', checked: dsel.has(r.id), tabindex: -1, onclick: e => { e.stopPropagation(); e.target.checked ? dsel.add(r.id) : dsel.delete(r.id); drawSel(); } }) : '' },
    { k: 'number', t: 'Doklad', cls: 'nw', f: r => h('span', { class: 'link' }, r.number) }, { k: 'kind', t: 'Druh', hc: 'po', f: r => h('span', { title: S.L.kinds[r.kind] || '' }, r.kind) }, { k: 'date_issue', t: 'Dátum', f: r => dsk(r.date_issue) },
      { k: 'partner', t: 'Partner' }, { k: 'ext_number', t: 'Číslo', hc: 'po' }, { k: 'total', t: 'Suma', num: 1, f: r => r.total ? fmt(r.total) : '' }, { k: 'source', t: 'Zdroj', hc: 'po' },
      { k: 'status', t: 'Stav', cls: 'nw', f: r => [h('span', { class: 'tag ' + (r.status === 'posted' ? 'ok' : r.status === 'proposed' ? 'w' : '') }, r.kind === 'ZV' && r.status === 'posted' ? 'vystavená' : r.kind === 'ZP' && r.status === 'posted' ? 'evidovaná' : { inbox: 'schránka', proposed: 'návrh', posted: 'zaúčtovaný', settled: 'bez účtovania' }[r.status]),
        r.status === 'settled' && r.settled ? h('span', { class: 'hint', style: 'margin-left:6px', title: r.settled }, r.settled.length > 46 ? r.settled.slice(0, 45) + '…' : r.settled) :
        r.reading ? h('span', { class: 'tag', style: 'margin-left:4px' }, 'číta sa') : r.status === 'inbox' && READ[r.read] ? h('span', { class: 'tag ' + READ[r.read][1], style: 'margin-left:4px' }, READ[r.read][0]) : null] },
      { k: 'ai_conf', t: 'Istota', num: 1, f: r => confTag(r.ai_conf) }, { k: 'who', t: 'Kto', cls: 'nw', hc: 'po', f: r => whoTag(r.created_by, r.posted_by, r.posted_at) },
      { k: 'ai_note', t: 'Poznámka', cls: 'clip', hc: 'po', f: r => h('span', { title: r.ai_note || r.text || '' }, r.ai_note || r.text || '') }];
  const drawList = () => {
    const rows = shown(); S.docOrder = rows.map(x => x.id); listBox.innerHTML = '';        // poradie pre Alt+šípky a pre „ďalší doklad“ po schválení
    count.textContent = rows.length === docs.length ? docs.length + tx(' dokladov') : tx(`${rows.length} z ${docs.length} dokladov`);
    if (!docs.length) { listBox.append(h('div', { class: 'drop' }, DROP, h('div', { style: 'margin-top:8px' }, h('button', { class: 'sec', onclick: () => file.click() }, 'Nahrať súbory')),
      mbox && mbox.configured && mbox.address ? h('div', { class: 'hint', style: 'margin-top:8px' }, tx('Doklady možno poslať aj e-mailom ako prílohy na adresu '), mailCopy(mbox.address)) : null)); return drawSel(); }
    const t = table(COLS, rows, { onRow: r => openDoc(r.id), rowClass: r => (r.status === 'proposed' ? 'pend ' : r.status === 'inbox' ? 'inbox ' : '') + (r.id === S.docId ? 'sel' : '') });
    t.id = 'dok';      // riadky z klávesnice: šípky = pohyb, Enter = náhľad, medzera = zaškrtnúť
    [...t.tBodies[0].rows].forEach((tr, i) => { tr.tabIndex = i ? -1 : 0; tr.dataset.doc = rows[i].id; });
    t.tBodies[0].addEventListener('keydown', e => { const tr = e.target; if (tr.tagName !== 'TR') return;
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { if (e.altKey) return; e.preventDefault(); const to = e.key === 'ArrowDown' ? tr.nextElementSibling : tr.previousElementSibling; if (to) to.focus(); }
      else if (e.key === 'Enter' && !e.ctrlKey) { e.preventDefault(); openDoc(+tr.dataset.doc); }
      else if (e.key === ' ') { e.preventDefault(); const cb = tr.querySelector('input[type=checkbox]'); if (cb) cb.click(); } });
    listBox.append(t); if (!rows.length) listBox.append(h('p', { class: 'hint' }, 'Hľadaniu nevyhovuje žiadny doklad.')); drawSel();
  };
  main(h('div', { class: 'bar' }, h('h2', { style: 'margin:0 8px 0 0' }, 'Doklady'),
      h('span', { class: 'seg' }, [[PEND, 'Na spracovanie', nPend], ['posted', 'Zaúčtované'], ['settled', 'Bez účtovania'], ['', 'Všetky']].map(([v, t, n]) => h('button', { class: filt === v ? 'on' : '', onclick: () => { S.dokF = v; vDoklady(); } }, t, n ? h('span', { class: 'n' }, n) : null))),
      h('input', { type: 'search', value: S.dokQ || '', placeholder: 'hľadať: číslo, partner, suma, text', style: 'width:230px', oninput: e => { S.dokQ = e.target.value; drawList(); } }), count, h('span', { style: 'flex:1' }),
      nWait && !isClient() ? h('button', { class: 'sec', title: 'Prečíta doklady v schránke, ktoré ešte nikto nečítal: model, ak ho má firma povolený, inak program z textu PDF', onclick: readAll }, tx(`Prečítať schránku (${nWait})`)) : null,
      file, h('button', { class: 'sec', title: DROP, onclick: () => file.click() }, 'Nahrať súbory'),
      od.odoo_company_id ? h('button', { class: 'sec', title: 'Faktúry doručené cez Peppol do Odoo sa prevezmú do schránky s návrhom predkontácie', onclick: pull }, 'Prevziať z Odoo') : null,
      ip.configured ? h('button', { class: 'sec', title: 'Faktúry doručené cez digitálneho poštára iPoštár sa prevezmú do schránky s návrhom predkontácie', onclick: e => pullPostar(e.currentTarget) }, 'Prevziať z iPoštár') : null,
      (bill || []).filter(b => b.configured).map(b => h('button', { class: 'sec', title: 'Nové faktúry z fakturačného programu klienta sa prevezmú do schránky s návrhom predkontácie', onclick: e => pullBilling(e.currentTarget, b) }, tx(`Prevziať z ${b.name}`))), menu),
    mailHeld(mbox, vDoklady), selBar, listBox);
  drawList();
  const m = $('#main');      // celá obrazovka prijíma pustené súbory (main() to pri ďalšej obrazovke zruší)
  m.ondragover = e => { if (![...e.dataTransfer.types].includes('Files')) return; e.preventDefault(); m.classList.add('dropping'); };
  m.ondragleave = e => { if (!m.contains(e.relatedTarget)) m.classList.remove('dropping'); };
  m.ondrop = e => { e.preventDefault(); m.classList.remove('dropping'); upload(e.dataTransfer.files); };
}

/* Faktúra s dodaním pred prvým rokom vedeným v programe (firma prevzatá k 1. 1.): dátum účtovania a obdobie DPH volí účtovník, polia sa
   ukážu, len keď taký deň dodania je. show(dodanie, vystavenie) obnoví zobrazenie, get(riadky majú kód DPH) vráti polia požiadavky, null = niečo chýba. */
const priorDate = iso => !!iso && !!S.L.company.books_from && iso < S.L.company.books_from;
function priorBox(book) {
  const first = S.L.company.books_from || '', P = {}; let on = false;
  P.date = dateIn(book && book.date); P.per = h('input', { value: book && book.vat_period ? `${book.vat_period.slice(5)}/${book.vat_period.slice(0, 4)}` : '', placeholder: 'MM/RRRR', style: 'width:90px' });
  const node = h('div', { class: 'note', style: 'display:none;margin:8px 0' }, h('b', {}, tx(`Dodanie pred prvým účtovným rokom vedeným v programe (${first.slice(0, 4)})`)),
    h('form', { class: 'f', style: 'margin:6px 0', onsubmit: e => e.preventDefault() }, h('label', {}, 'Dátum účtovania', P.date), S.L.company.vat_payer ? h('label', {}, 'Obdobie DPH', P.per) : null),
    h('span', { class: 'hint' }, 'Deň dodania ostáva na doklade, riadky idú do denníka, hlavnej knihy a saldokonta k dátumu účtovania. Účet (bežný rok alebo výsledok minulých rokov) zvoľ v riadkoch.'));
  return { node, show: (dt, di) => { on = priorDate(dt || di); node.style.display = on ? '' : 'none'; if (on && !P.date.value) P.date.iso = di && di > first ? di : first; },
    get: coded => { if (!on) return {}; const per = P.per.value.trim();
      if (!P.date.iso || P.date.iso < first) { P.date.focus(); toast(tx(`Dátum účtovania musí byť v roku, ktorý sa v programe vedie - najskôr ${dsk(first)}`), true); return null; }
      if (coded && S.L.company.vat_payer && !per) { P.per.focus(); toast('Zvoľ obdobie DPH (MM/RRRR)', true); return null; }
      return { book_date: P.date.iso, vat_period: per }; } };
}

/* ------------------------------------------------------------------ prijatá faktúra ručne (vlastná obrazovka s kostrou vystavenej faktúry) */
// Účet + základ + kód DPH po riadkoch; riadky DPH a 321 doplní server. Súčty pod riadkami počítajú rovnako ako server (ledger.invoice_entries):
// kód na vstupe pridá daň dodávateľovi, samozdanenie (strana rc) nie, pri REF platí zadaná suma dane.
// Údaje prečítaného dokladu zo schránky pre formulár vystavenej faktúry: odberateľ, číslo, dátumy a základy podľa sadzieb (účet 602, kód V + sadzba).
function issuedPre(d, id) {
  const r = (d.meta || {}).read || {}, payer = !!S.L.company.vat_payer, credit = r.type === 'credit_note';
  const who = r.issued ? r.customer : (r.party && r.party.other) || {}, cus = Object.fromEntries(Object.entries(who || {}).filter(([k, v]) => k !== 'person' && v));
  const sk = n => String(Math.round(n * 100) / 100).replace('.', ','), sign = n => credit ? -Math.abs(n) : n;
  const code = rate => { const cd = 'V' + Math.round(rate); return payer && rate && S.L.vat_codes.some(x => x.code === cd) ? cd : ''; };
  const top = Math.max(0, ...S.L.vat_codes.filter(x => /^V\d+$/.test(x.code)).map(x => x.rate));       // rozpis sa neprečítal: celá suma v základnej sadzbe, ako pri návrhu
  const ls = (r.lines || []).length ? r.lines.map(l => ({ account: '602', base: sk(sign(l.base)), vat_code: code(l.rate) }))
    : d.total ? [payer && top ? { account: '602', base: sk(sign(Math.abs(d.total) / (1 + top / 100))), vat_code: 'V' + top } : { account: '602', base: sk(sign(Math.abs(d.total))), vat_code: '' }] : [];
  return { from_doc: id, kind: 'FV', number: d.number, partner: cus.name || '', supplier: cus.name ? cus : null, ids: cus.name ? null : cus, ext: r.number || r.vs || '', vs: r.vs || '', di: d.date_issue, dt: d.date_tax, dd: r.date_due, corr: r.ref_number || '', lines: ls };
}

function vPrijata(kind, pre) {     // pre: údaje prečítaného dokladu zo schránky {from_doc, number, partner, supplier, ext, vs, di, dt, dd, corr, lines}
  paneAside();
  const rid = reqId(), c = S.L.company, payer = !!c.vat_payer, Q = pre ? {} : S.quick || {}, today = new Date().toISOString().slice(0, 10), F = {};
  const KEYS = ['account', 'base', ...(payer ? ['vat_code', 'vat'] : []), 'center', 'vehicle', 'text'], NUM = ['base', 'vat'];
  const HEAD = { account: 'Účet', base: 'Základ', vat_code: 'Kód DPH', vat: 'DPH (pri REF)', center: 'Stredisko', vehicle: 'Vozidlo (EČV)', text: 'Text' }, W = { account: 90, base: 110, vat_code: 90, vat: 110, center: 100, vehicle: 110 };
  const tb = h('tbody'), sumBox = h('div', { class: 'card', style: 'min-width:300px;margin:0' });
  const recalc = () => {
    const by = {}; let total = 0;
    [...tb.children].forEach(tr => { const g = k => { const i = tr.querySelector(`[data-k=${k}]`); return i ? i.value.trim() : ''; }, b = numSoft(g('base')); if (!b) return;
      const code = payer ? g('vat_code').toUpperCase() : '', vc = S.L.vat_codes.find(x => x.code === code), given = g('vat') ? Math.abs(numSoft(g('vat'))) : null;      // rozpísaný alebo neznámy kód: bez dane, pri uložení ho odmietne vatCanon
      const t = !vc || vc.side === 'none' ? 0 : (given != null ? given : vc.side === 'refund' ? 0 : Math.round(Math.abs(b) * vc.rate) / 100) * (b < 0 ? -1 : 1);
      const o = by[code] = by[code] || { b: 0, t: 0, rc: !!vc && vc.side === 'rc' }; o.b += b; o.t += t; total += b + (o.rc ? 0 : t); });
    sumBox.innerHTML = '';
    Object.entries(by).forEach(([code, o]) => sumBox.append(h('div', { class: 'tr' }, h('span', {}, tx(`${code || tx('bez DPH')} základ ${fmt(o.b)}`)), payer && code ? h('span', {}, o.rc ? tx(`samozdanenie ${fmt(o.t)}`) : tx(`DPH ${fmt(o.t)}`)) : null)));
    sumBox.append(h('div', { class: 'tr', style: 'font-size:15px;margin-top:4px' }, h('b', {}, total < 0 ? 'Dobropis spolu' : 'Spolu s DPH'), h('b', {}, fmt(Math.abs(total)) + ' EUR')));
  };
  const addLine = () => { const tr = h('tr', { class: 'new' }, KEYS.map(k => h('td', {}, h('input', { 'data-k': k, list: { account: 'dl-acct', vat_code: 'dl-vat', center: 'dl-center', vehicle: 'dl-vehicle' }[k], style: NUM.includes(k) ? 'text-align:right' : '', oninput: recalc,
      title: k === 'vat' ? 'Suma DPH: povinná pri kóde REF (zahraničná DPH na vrátenie), inak sa počíta zo sadzby' : null }))),
    h('td', {}, h('span', { class: 'link', title: 'Odstrániť riadok', onclick: () => { tr.remove(); if (!tb.children.length) addLine(); recalc(); } }, '×'))); tb.append(tr); };
  const fi = (k, t, type, val, cls) => h('label', { class: cls || '' }, t, F[k] = type === 'date' ? dateIn(val) : h('input', { value: val || '', list: k === 'partner' ? 'dl-partner' : null }));
  const save = async post => { if (save.busy) return; save.busy = true; try { await send(post); } finally { save.busy = false; } };
  const send = async post => {
    let ls;
    try {
      ls = [...tb.children].map(tr => Object.fromEntries([...tr.querySelectorAll('input')].map(i => { const k = i.dataset.k, v = i.value.trim();
        return [k, k === 'base' ? money(v) : k === 'vat' ? (v ? money(v) : null) : k === 'vat_code' ? vatCanon(v) : v]; })));
      // riadok so základom bez účtu (alebo naopak) sa nesmie potichu vynechať: súčet pod riadkami ho ráta, doklad by bol nižší
      const half = ls.findIndex(l => !l.account !== !l.base);
      if (half >= 0) { const l = ls[half], i = tb.children[half].querySelector(`[data-k=${l.account ? 'base' : 'account'}]`); i.focus();
        throw new InputError(tx(`Riadok ${half + 1}: ${l.account ? 'chýba základ' : 'chýba účet'} - doplň ho alebo riadok odstráň (×)`)); }
      ls = ls.filter(l => l.account && l.base);
    } catch (err) { if (!(err instanceof InputError)) throw err; return toast(err.message, true); }
    if (!ls.length) return toast('Aspoň jeden riadok s účtom a základom', true);
    if (!confirmNew({ partner: F.partner.value, center: ls.map(l => l.center) })) return;
    const bk = F.kind.value === 'ZP' ? {} : prior.get(ls.some(l => l.vat_code)); if (!bk) return;
    const yo = bk.book_date ? yearOk(bk.book_date) && { other_year: true } : yearOk(F.di.iso, F.dt.iso); if (!yo) return;
    const same = pre && pre.supplier && F.partner.value.trim() === pre.partner;      // nezmenený partner ide s IČO, IČ DPH a IBAN-om z dokladu
    const fpBody = { ...yo, ...bk, req_id: rid, from_doc: pre ? pre.from_doc : null, kind: F.kind.value, partner: same ? pre.supplier : pre && pre.ids && Object.keys(pre.ids).length && F.partner.value.trim() ? { name: F.partner.value.trim(), ...pre.ids } : F.partner.value, ext_number: F.ext.value, vs: pre && pre.vs && F.ext.value.trim() === pre.ext ? pre.vs : F.ext.value, date_issue: F.di.iso, date_tax: F.dt.iso || F.di.iso, date_due: F.dd.iso || null, text: ls[0].text, lines: ls, post, corrects: F.corr.value.trim() || null, country: F.country.value.trim() || null };
    let d = await api('POST', C('/documents'), fpBody);
    if (d.needs_confirm) { if (!confirm(d.needs_confirm.split('\n').map(x => tr(x)).join('\n'))) return; d = await api('POST', C('/documents'), { ...fpBody, force: true }); }      // tá istá faktúra dodávateľa už v dokladoch je
    toast(d.kind === 'ZP' ? tx('Zaevidovaná ') + d.number : post ? tx('Zaúčtované ') + d.number : tx('Uložené ako návrh ') + d.number);
    if (pre) { await loadLookups(); nav(); await vDoklady(); return openDoc(d.id); }      // doklad zo schránky je vybavený: späť na doklady, zálohová faktúra otvorená
    S.quick = { kind: F.kind.value, di: F.di.iso };      // formulár ostáva otvorený na ďalšiu faktúru s tým istým dátumom
    await loadLookups(); nav(); vPrijata();
  };
  const k0 = kind || Q.kind || 'FP', prior = priorBox(), out = !!pre && k0 === 'FV';       // out = vystavená faktúra zo schránky
  F.kind = h('select', { disabled: pre ? true : null }, [['FP', 'Prijatá faktúra alebo dobropis'], ['ZP', 'Zálohová faktúra prijatá (neúčtuje sa)'], ['FV', 'Vystavená faktúra']].map(([v, t]) => h('option', { value: v, selected: k0 === v }, t)));
  const lineHint = h('span', { class: 'hint', style: 'flex:1' });
  const hintNow = () => { lineHint.textContent = tx(F.kind.value === 'FV' ? 'Riadok = účet výnosu (602, 604), základ a kód DPH (V23, V19, V5, VPDP, VOSL, VEUS, VEUT, VEX); riadky dane a pohľadávky 311 doplní program. Záporný základ = dobropis.'
    : 'Riadok = účet nákladu alebo majetku, základ a kód DPH; riadky dane a záväzku 321 doplní program. Záporný základ = dobropis.'); };
  F.kind.addEventListener('change', hintNow); hintNow();
  main(h('div', { class: 'bar' }, h('h2', { style: 'margin:0;flex:1' }, out ? 'Vystavená faktúra zo schránky' : 'Prijatá faktúra ručne'), h('button', { class: 'sec', 'data-key': 'esc', onclick: e => leaveOk(e.target) && vDoklady() }, 'Späť na doklady')),
    h('form', { class: 'f', style: 'margin:8px 0', onsubmit: e => e.preventDefault() }, h('label', { class: 'w-l' }, 'Druh', F.kind), fi('partner', 'Partner', '', pre && pre.partner, 'w-l'), fi('ext', 'Číslo faktúry / VS', '', pre && pre.ext), fi('di', 'Vystavená', 'date', (pre && pre.di) || Q.di || today), fi('dt', 'Dodanie', 'date', pre && pre.dt), fi('dd', 'Splatnosť', 'date', pre && pre.dd),
      fi('corr', 'Opravuje faktúru č. (dobropis)', '', pre && pre.corr), payer && !out ? fi('country', 'Štát dodávateľa (pri kóde REF)') : (F.country = h('input', { type: 'hidden' }), null)),
    out ? h('p', { class: 'hint', id: 'fv-pre' }, tx(`Predvyplnené z prečítaného dokladu ${pre.number}. Skontroluj odberateľa, číslo faktúry, dátumy a rozpis podľa sadzieb. Faktúra dostane poradové číslo z radu FVX (nie z radu faktúr programu) a cez poštára sa neposiela; po uložení prejde príloha k nej a doklad zo schránky zanikne.`))
    : pre ? h('p', { class: 'hint' }, tx(`Predvyplnené z prečítaného dokladu ${pre.number}. Skontroluj VS, splatnosť a rozpis podľa sadzieb; po zaevidovaní prejde príloha k zálohovej faktúre a doklad zo schránky zanikne.`)) : null,
    h('table', { onkeydown: e => lineEnter(e, tb, addLine) }, h('thead', {}, h('tr', {}, KEYS.map(k => h('th', { class: NUM.includes(k) ? 'num' : '', style: W[k] ? `width:${W[k]}px` : '' }, HEAD[k])), h('th', { style: 'width:22px' }))), tb),
    h('div', { class: 'bar', style: 'margin-top:8px;align-items:flex-start' }, h('button', { class: 'sec', onclick: () => { addLine(); tb.lastChild.querySelector('input').focus(); } }, '+ riadok'),
      lineHint, sumBox),
    out ? h('div', { class: 'bar' }, h('button', { 'data-key': 'post', onclick: () => save(true) }, 'Zaúčtovať'), h('button', { class: 'sec', id: 'fv-draft', onclick: () => save(false) }, 'Uložiť ako návrh'), h('span', { class: 'hint' }, 'Ctrl+Enter = zaúčtovať, Esc = späť na doklady.'))
    : pre ? h('div', { class: 'bar' }, h('button', { 'data-key': 'post', onclick: () => save(true) }, 'Zaevidovať zálohovú faktúru'), h('span', { class: 'hint' }, 'Neúčtuje sa. Ctrl+Enter = zaevidovať, Esc = späť na doklady.'))
      : h('div', { class: 'bar' }, h('button', { 'data-key': 'post', onclick: () => save(true) }, 'Zaúčtovať'), h('button', { class: 'sec', onclick: () => save(false) }, 'Uložiť ako návrh'),
      h('span', { class: 'hint' }, 'Enter = ďalší riadok, Ctrl+Enter = zaúčtovať, Esc = späť. Po zaúčtovaní ostáva formulár otvorený na ďalšiu faktúru.')));
  const priorShow = () => prior.show(F.kind.value === 'ZP' ? '' : F.dt.iso || F.di.iso, F.di.iso); [F.dt, F.di, F.kind].forEach(x => x.addEventListener('change', priorShow)); $('#main form.f').after(prior.node); priorShow();
  addLine();
  ((pre && pre.lines) || []).forEach((ln, i) => { if (i) addLine(); Object.entries(ln).forEach(([k, v]) => { const el = tb.lastChild.querySelector(`[data-k=${k}]`); if (el && v != null) el.value = v; }); });
  recalc(); (pre ? F.ext : F.partner).focus();
}

/* ------------------------------------------------------------------ vystavená faktúra a zálohová faktúra */
function vFaktura(kind, src, edit, opts = {}) {
  paneAside();
  const rid = reqId(), c = S.L.company, payer = !!c.vat_payer, inv = (src && src.meta && src.meta.invoice) || {};
  const adv = opts.advance || (edit && inv.advance ? { id: inv.advance.zv_id, number: inv.advance.zv_number, paid: inv.advance.paid } : null);
  const cor = opts.corrects || (edit && inv.corrects ? { id: inv.corrects.id, number: inv.corrects.number, date_tax: inv.corrects.date_tax, date: inv.corrects.date } : null);
  const today = new Date().toISOString().slice(0, 10), plus = (d, n) => { const x = new Date(d); x.setDate(x.getDate() + n); return x.toISOString().slice(0, 10); };
  const v = { date_issue: edit ? src.date_issue : today, date_tax: edit ? src.date_tax : today, date_due: edit ? src.date_due : plus(today, c.due_days || 14) };
  const F = {}, title = kind === 'ZV' ? 'zálohová faktúra' : 'vystavená faktúra', kl = isClient(), hid = kl ? 'display:none' : null;
  // účet na úhradu: eurové bankové účty firmy; predvolený je účet z upravovanej faktúry, inak IBAN firmy
  const nrm = x => (x || '').replace(/\s/g, '').toUpperCase(), curOf = () => kind === 'FV' && F.cur ? (F.cur.value.trim().toUpperCase() || 'EUR') : 'EUR';
  const payBanks = () => (S.L.bank_accounts || []).filter(b => ['EUR', curOf()].includes(b.currency || 'EUR'));
  // predvolený účet: z upravovanej faktúry, pri cudzej mene účet v tej mene, inak IBAN firmy
  const payDefault = () => { const bs = payBanks(), fc = bs.find(b => curOf() !== 'EUR' && b.currency === curOf()); return [edit && inv.iban, fc && fc.iban, nrm(c.iban)].find(x => x && bs.some(b => b.iban === x)) || (bs[0] || {}).iban; };
  const payFill = () => { if (!F.iban) return; const bs = payBanks(), def = payDefault(); F.iban.innerHTML = ''; bs.forEach(b => F.iban.append(h('option', { value: b.iban, selected: b.iban === def }, `${b.iban.replace(/(.{4})/g, '$1 ').trim()}${(b.currency || 'EUR') !== 'EUR' ? ' ' + b.currency : ''}${b.name ? ' - ' + b.name : ''}`))); F.ibanBox.style.display = bs.length > 1 ? '' : 'none'; };
  const codes = S.L.vat_codes.filter(x => x.side === 'out');
  const tb = h('tbody'), sumBox = h('div', { class: 'card', style: 'min-width:300px' });
  const read = () => [...tb.children].map((tr, n) => { const g = k => tr.querySelector(`[data-k=${k}]`), qty = g('qty').value.trim() ? num(g('qty').value) : 1;
    if (!qty && (g('text').value.trim() || g('price').value.trim())) { g('qty').focus(); throw new InputError(tx(`Riadok ${n + 1}: množstvo nemôže byť 0`)); }
    return { text: g('text').value.trim(), qty: qty || 1, unit: g('unit').value.trim() || 'ks', price: num(g('price').value), vat_code: payer ? g('vat_code').value : null, account: g('account').value.trim() || '602', center: g('center').value.trim() || null }; }).filter(l => l.text || l.price);
  const recalc = () => {
    const by = {}; let base = 0, vat = 0;
    [...tb.children].forEach(tr => { const g = k => tr.querySelector(`[data-k=${k}]`), b = Math.round((g('qty').value.trim() ? numSoft(g('qty').value) : 1) * numSoft(g('price').value) * 100) / 100; tr.querySelector('.lt').textContent = b ? fmt(b) : ''; if (!b) return; const code = payer ? g('vat_code').value : ''; by[code] = (by[code] || 0) + b; });
    sumBox.innerHTML = '';
    Object.entries(by).forEach(([code, b]) => { const rate = (codes.find(x => x.code === code) || {}).rate || 0, t = Math.round(b * rate) / 100; base += b; vat += t;
      if (payer) sumBox.append(h('div', { class: 'tr' }, h('span', {}, tx(`${code} základ ${fmt(b)}`)), h('span', {}, tx(`DPH ${fmt(t)}`)))); });
    if (adv) sumBox.append(h('div', { class: 'tr' }, h('span', {}, 'Spolu'), h('span', {}, fmt(base + vat))), h('div', { class: 'tr' }, h('span', {}, `Uhradené preddavkom (${adv.number})`), h('span', {}, '-' + fmt(Math.min(adv.paid, base + vat)))));
    const due = base + vat - (adv ? Math.min(adv.paid, base + vat) : 0);
    sumBox.append(h('div', { class: 'tr', style: 'font-size:15px;margin-top:4px' }, h('b', {}, due < 0 ? 'Na vrátenie' : 'Na úhradu'), h('b', {}, fmt(Math.abs(due)) + ' ' + curOf())));
  };
  const addLine = (l = {}) => {
    const i = (k, val, w, extra = {}) => h('input', { 'data-k': k, value: val ?? '', style: `width:${w}`, oninput: recalc, ...extra });
    tb.append(h('tr', { class: 'new' }, h('td', kth('Popis'), i('text', l.text, '100%', { placeholder: 'popis dodávky' })), h('td', kth('Množstvo'), i('qty', l.qty != null ? String(l.qty).replace('.', ',') : '1', '60px', { style: 'width:60px;text-align:right' })),
      h('td', kth('MJ'), h('select', { 'data-k': 'unit', title: 'Merná jednotka' }, [...new Set([...(S.L.units || ['ks']), l.unit || 'ks'])].map(u => h('option', { value: u, selected: (l.unit || 'ks') === u }, u)))), h('td', kth('Cena za MJ'), i('price', l.price != null ? String(l.price).replace('.', ',') : '', '90px', { style: 'width:90px;text-align:right', placeholder: 'bez DPH' })),
      payer ? h('td', kth('DPH'), h('select', { 'data-k': 'vat_code', onchange: recalc, title: 'Kód DPH' }, codes.map(x => h('option', { value: x.code, selected: (l.vat_code || 'V23') === x.code, title: x.name }, `${x.code} - ${x.rate} %`)))) : null,
      h('td', { style: hid }, i('account', l.account || '602', '80px', { list: 'dl-acct' })), h('td', { style: hid }, i('center', l.center, '80px', { list: 'dl-center' })), h('td', { class: 'num lt', ...kth('Základ') }),
      h('td', {}, h('span', { class: 'link', title: 'Odstrániť riadok', onclick: e => { e.target.closest('tr').remove(); recalc(); } }, '×'))));
  };
  (inv.lines && inv.lines.length ? inv.lines : [{}]).forEach(l => addLine(opts.corrects ? { ...l, qty: -Math.abs(l.qty || 1) } : l));
  const save = async post => {
    if (save.busy) return;
    save.busy = true; try { await saveInv(post); } finally { save.busy = false; }
  };
  // karta nového odberateľa: ukáže sa, keď meno nie je v adresári
  const NP = {}, npIn = (k, t, w, val) => h('label', {}, t, NP[k] = h('input', { style: `width:${w}px`, value: val || '' }));
  const isNewP = () => { const p = F.partner.value.trim().toLowerCase(); return !!p && !S.L.partners.some(x => (x.name || '').toLowerCase() === p); };
  const npInfo = h('span', { class: 'hint' }), npOwn = {};
  const npBox = h('div', { class: 'card', style: 'display:none;margin:8px 0' }, h('b', {}, 'Nový odberateľ - údaje na faktúru'),
    h('form', { class: 'f', style: 'margin:8px 0 0', onsubmit: e => e.preventDefault() }, npIn('ico', 'IČO', 100), npIn('dic', 'DIČ', 110), npIn('ic_dph', 'IČ DPH', 130), npIn('street', 'Ulica a číslo', 220), npIn('zip', 'PSČ', 70), npIn('city', 'Obec', 150), npIn('country', 'Štát', 50, 'SK'),
      h('button', { class: 'sec', type: 'button', onclick: async () => { if (!NP.ico.value.trim()) return toast('Zadaj IČO', true); npInfo.textContent = tx('Hľadám v registroch...');
        let r; try { r = await api('GET', '/lookup/ico/' + encodeURIComponent(NP.ico.value.trim())); } catch (e) { npInfo.textContent = ''; return; } if (r.error) { npInfo.textContent = tr(r.error); return; }
        const gone = regFill(NP, r, npOwn); if (r.name) F.partner.value = r.name; npInfo.textContent = gone + regNote(r); einv(); } }, 'Načítať z registra podľa IČO'), npInfo));
  const npShow = () => { npBox.style.display = isNewP() ? '' : 'none'; einv(); };
  const prior = priorBox(edit && src.meta ? src.meta.book : null);
  // od 1. 1. 2027: tuzemské dodanie platiteľa zdaniteľnej osobe = povinná elektronická faktúra (§ 85o ods. 2 zákona o DPH)
  // oprava faktúry z dodania do 31. 12. 2026 sa riadi pravidlami pôvodnej faktúry (ods. 22); dodanie, kde sú všetky riadky oslobodené, povinnosť nemá (ods. 2)
  const einvBox = h('div', { class: 'warnbox', style: 'display:none' }, 'Dodanie od 1. 1. 2027 v tuzemsku zdaniteľnej osobe alebo právnickej osobe, ktorá nie je zdaniteľnou osobou: platiteľ DPH je povinný vyhotoviť elektronickú faktúru do 15 dní od dodania alebo od prijatia platby (§ 85o ods. 2, 3 a 6 zákona o DPH). Neplatí pre dodania oslobodené od dane a zjednodušené faktúry. Odberateľovi patrí Peppol XML cez doručovaciu službu (digitálny poštár), PDF je len kópia na čítanie. Za oneskorenie do 30. 6. 2027 daňový úrad pokutu neuloží (§ 85q ods. 2), povinnosť však platí od 1. 1. 2027.');
  const einvOld = h('div', { class: 'card', style: 'display:none;margin:8px 0' }, 'Oprava faktúry z dodania do 31. 12. 2026: opravný doklad možno vyhotoviť za rovnakých podmienok ako pôvodnú faktúru (§ 85o ods. 22 zákona o DPH). Ak bola pôvodná faktúra elektronická, musí byť elektronický aj opravný doklad.');
  const EINV_FREE = ['VOSL', 'VEX'], corDay = cor ? (cor.date_tax || cor.date || '') : '';
  const einv = () => { const nm = F.partner.value.trim().toLowerCase(), p = S.L.partners.find(x => (x.name || '').toLowerCase() === nm);
    const sk = ((p ? p.country : NP.country && NP.country.value.trim()) || 'SK').toUpperCase() === 'SK';
    const codes = [...tb.children].filter(r => r.querySelector('[data-k=text]').value.trim() || r.querySelector('[data-k=price]').value.trim()).map(r => (r.querySelector('[data-k=vat_code]') || {}).value || '');
    const free = codes.length > 0 && codes.every(c => EINV_FREE.includes(c.trim().toUpperCase()));
    const from27 = payer && kind === 'FV' && ((cor ? v.date_issue : v.date_tax || v.date_issue) || '') >= '2027-01-01' && sk, old = !!cor && !!corDay && corDay < '2027-01-01';      // opravná faktúra nemá pole Dodanie, platí deň vyhotovenia
    prior.show(kind === 'FV' ? (cor ? v.date_issue : v.date_tax || v.date_issue) : '', v.date_issue);
    einvBox.style.display = from27 && !old && !free ? '' : 'none'; einvOld.style.display = from27 && old ? '' : 'none'; };
  tb.addEventListener('input', einv); tb.addEventListener('change', einv);
  const saveInv = async post => {
    const body = { kind, partner: F.partner.value.trim(), ...v, order: F.order.value.trim(), note: F.note.value.trim(), lines: read(), post, advance_of: adv ? adv.id : null, corrects: cor ? cor.id : null, iban: F.iban && F.iban.value ? F.iban.value : (inv.iban || null), currency: curOf() };
    if (!body.partner) return toast('Chýba odberateľ', true);
    const free = [...tb.children].find(tr => tr.querySelector('[data-k=text]').value.trim() && !tr.querySelector('[data-k=price]').value.trim());
    if (post && free && !confirm(tx(`Riadok „${free.querySelector('[data-k=text]').value.trim()}“ nemá cenu, na faktúre bude 0,00. Vystaviť napriek tomu?`))) return free.querySelector('[data-k=price]').focus();
    if (isNewP()) {       // nový odberateľ: faktúra potrebuje jeho adresu a identifikačné údaje, klient ich neskôr sám doplniť nevie
      const np = Object.fromEntries(Object.entries(NP).map(([k, i]) => [k, i.value.trim()]).filter(([, x]) => x));
      if (post && !(np.street && np.city)) { NP.street.focus(); return toast('Nový odberateľ nemá adresu (ulica, mesto) - doplň ju, faktúra ju musí obsahovať. Návrh sa dá uložiť aj bez nej.', true); }
      body.partner = { name: body.partner, ...np };
    } else if (!confirmNew({ partner: body.partner })) return;
    if (!confirmNew({ center: body.lines.map(l => l.center) })) return;
    const bk = kl ? {} : prior.get(post); if (!bk) return;      // klient faktúru vystaví, dátum účtovania zvolí účtovník pri schválení
    const yo = bk.book_date ? yearOk(bk.book_date) && { other_year: true } : yearOk(v.date_issue, v.date_tax); if (!yo) return; Object.assign(body, yo, bk);
    const d = edit ? await api('PUT', C('/invoices/' + src.id), body, false, { ver: src.ver, reload: async () => vFaktura(kind, await api('GET', C('/documents/' + src.id)), true, opts) }) : await api('POST', C('/invoices'), { ...body, req_id: rid });
    if (kl) { toast(`${post ? tx('Vystavená') : tx('Uložená ako návrh')}: ${d.ext_number}`); await loadLookups(); return go('kfaktury'); }
    toast(`${d.status === 'posted' ? tx('Vystavená') : tx('Uložená ako návrh')}: ${d.ext_number}`); await loadLookups(); nav(); await vDoklady(); openDoc(d.id);      // filter zoznamu ostáva, faktúra sa otvorí v náhľade
  };
  main(h('div', { class: 'bar' }, h('h2', { style: 'margin:0;flex:1' }, (edit ? tx(`Úprava: ${title} ${src.ext_number}`) : cor ? `Opravná faktúra k faktúre ${cor.number}` : adv ? `Vyúčtovacia faktúra k zálohovej faktúre ${adv.number}` : tx(`Nová ${title}`)) + (src && !edit && !adv && !cor ? tx(` (kópia ${src.ext_number})`) : '')), h('button', { class: 'sec', 'data-key': 'esc', onclick: e => leaveOk(e.target) && (kl ? go('kfaktury') : vDoklady()) }, kl ? 'Späť na faktúry' : 'Späť na doklady')),
    cor && kl ? h('p', { class: 'hint' }, 'Uveď len rozdiely oproti pôvodnej faktúre: pri znížení záporné množstvo s pôvodnou cenou, pri zvýšení kladné. Riadky, ktoré sa nemenia, odstráň.') : cor ? h('p', { class: 'hint' }, 'Uveď len rozdiely oproti pôvodnej faktúre: pri znížení záporné množstvo s pôvodnou cenou, pri zvýšení kladné. Riadky, ktoré sa nemenia, odstráň. Rozdiel ide do priznania za obdobie vyhotovenia opravnej faktúry a v saldokonte sa páruje s pôvodnou faktúrou.') : null,
    adv && kl ? h('p', { class: 'hint' }, adv.paid ? tx(`Faktúra je na celú dodávku. Preddavok ${fmt(adv.paid)}, ktorý odberateľ uhradil k zálohovej faktúre ${adv.number}, sa na nej odpočíta.`) : tx(`K zálohovej faktúre ${adv.number} zatiaľ nie je prijatá platba, ktorú by účtovník schválil - faktúra bude na celú sumu bez odpočítania preddavku.`)) : adv ? h('p', { class: 'hint' }, `Faktúra sa zaúčtuje celá na 311. Prijatý preddavok ${fmt(adv.paid)} sa zúčtuje 324/311 a daň z faktúr k prijatej platbe sa odpočíta 343/324, takže do priznania za obdobie dodania ide len rozdiel.`) : null,
    kind === 'ZV' && kl ? h('p', { class: 'hint' }, 'Zálohová faktúra je výzva na úhradu, nie je daňovým dokladom.') : kind === 'ZV' ? h('p', { class: 'hint' }, 'Zálohová faktúra je výzva na úhradu, neúčtuje sa a nie je daňovým dokladom. Po prijatí platby vzniká daňová povinnosť dňom prijatia platby (§ 19 ods. 4 zákona o DPH) a faktúra sa vyhotovuje do 15 dní (§ 73).') : null,
    h('form', { class: 'f', style: 'margin:8px 0', onsubmit: e => e.preventDefault() },
      h('label', { class: 'w2' }, 'Odberateľ', F.partner = h('input', { list: 'dl-partner', value: (src && src.partner) || '', style: 'width:280px', placeholder: 'z adresára alebo nový' })),
      h('label', {}, 'Vystavená', dateBox(v.date_issue, x => { v.date_issue = x; einv(); })), kind === 'FV' && !cor ? h('label', {}, 'Dodanie', dateBox(v.date_tax, x => { v.date_tax = x; einv(); })) : null,
      h('label', {}, 'Splatnosť', dateBox(v.date_due, x => { v.date_due = x; })), h('label', {}, 'Objednávka', F.order = h('input', { value: inv.order || '', style: 'width:140px' })),
      kind === 'FV' && !adv ? h('label', {}, 'Mena', F.cur = h('input', { value: (edit && src.currency) || (cor && cor.currency) || 'EUR', style: 'width:60px', readonly: !!cor, title: 'Faktúra v cudzej mene: základ dane a daň sa prepočítajú na eurá kurzom ECB z dňa pred dodaním', oninput: () => { payFill(); recalc(); } })) : null,
      F.ibanBox = h('label', { class: 'w2' }, 'Účet na úhradu', F.iban = h('select', {}))),
    npBox, einvBox, einvOld, kl ? null : prior.node,
    h('table', { onkeydown: e => lineEnter(e, tb, addLine) }, h('thead', {}, h('tr', {}, ['Popis', 'Množstvo', 'MJ', 'Cena za MJ', payer ? 'DPH' : null, 'Účet výnosu', 'Stredisko', 'Základ', ''].filter(x => x != null).map(t => h('th', { style: ['Účet výnosu', 'Stredisko'].includes(t) ? hid : null }, t)))), tb),
    h('div', { class: 'bar', style: 'margin-top:8px;align-items:flex-start' }, h('button', { class: 'sec', onclick: () => { addLine(); } }, '+ riadok'),
      h('label', { style: 'flex:1' }, 'Poznámka na faktúre', F.note = h('input', { value: inv.note || '', style: 'width:100%' })), sumBox),
    h('div', { class: 'bar' }, h('button', { 'data-key': 'post', onclick: () => save(true) }, kind === 'ZV' || kl ? 'Vystaviť' : 'Vystaviť a zaúčtovať'), h('button', { class: 'sec', onclick: () => save(false) }, 'Uložiť ako návrh'), h('span', { class: 'hint' }, 'Enter = ďalší riadok, Ctrl+Enter = vystaviť, Esc = späť.'),
      kl ? h('span', { class: 'hint' }, 'Po vystavení dostane faktúra číslo z radu a PDF s QR kódom môžeš hneď poslať odberateľovi. Vystavená faktúra sa už nedá upraviť ani zmazať.') : h('span', { class: 'hint' }, `Číslo a variabilný symbol pridelí číselný rad. ${payer ? '' : tx('Firma nie je platiteľ DPH - faktúra je bez DPH. ')}PDF s QR kódom${kind === 'FV' ? tx(' a Peppol XML') : ''} sú po uložení v náhľade dokladu.`)));
  F.partner.addEventListener('input', npShow); F.partner.addEventListener('change', npShow); NP.country.addEventListener('input', einv); npShow();
  payFill(); recalc(); F.partner.focus();
}

/* ------------------------------------------------------------------ nový doklad ručne: pokladňa, banka, interný doklad, mzdy, počiatočné stavy */
// Rekapitulácia miezd od iného spracovateľa: pripravené riadky (text, MD, D); sumu doplní používateľ, riadok bez sumy sa nezapíše
const MZ_ROWS = [['Hrubé mzdy', '521', '331'], ['Poistné zamestnancov - Sociálna poisťovňa', '331', '336.1'], ['Poistné zamestnancov - zdravotné poistenie', '331', '336.2'],
  ['Preddavok na daň zo závislej činnosti', '331', '342'], ['Daňový bonus', '342', '331'], ['Poistné zamestnávateľa - Sociálna poisťovňa', '524', '336.1'],
  ['Poistné zamestnávateľa - zdravotné poistenie', '524', '336.2'], ['Zrážky zo mzdy (exekúcie, stravné, sporenie)', '331', '379']];
function vDoklad(mode) {
  paneAside();
  mode = S.newDocMode = mode || S.newDocMode || 'VPD';
  const rid = reqId(), c = S.L.company, payer = !!c.vat_payer, today = new Date().toISOString().slice(0, 10);
  const MODES = [['VPD', S.L.cash_names.VPD], ['PPD', S.L.cash_names.PPD], ['BV', 'Bankový výpis ručne'], ['ID', S.L.kinds.ID], ['MZ', S.L.kinds.MZ], ['PS', S.L.kinds.PS]];
  const cashlike = ['PPD', 'VPD', 'BV'].includes(mode), banks = S.L.bank_accounts || [], desks = S.L.cash_desks || [];
  // stĺpce riadkov: [kľúč, hlavička, šírka, našepkávač]
  const COLS = (cashlike
    ? [mode === 'BV' ? ['date', 'Dátum', 96] : null, ['text', 'Text'], ['account', 'Účet', 84, 'dl-acct'], mode !== 'VPD' ? ['in', 'Príjem', 100] : null, mode !== 'PPD' ? ['out', 'Výdaj', 100] : null,
      payer ? ['vat_code', 'Kód DPH', 78, 'dl-vat'] : null, ['vs', 'VS', 100], mode === 'BV' ? ['partner', 'Partner', 160, 'dl-partner'] : null, ['center', 'Stredisko', 78, 'dl-center']]
    : [['text', 'Text'], ['md', 'MD', 84, 'dl-acct'], ['d', 'D', 84, 'dl-acct'], ['amount', 'Suma', 100], ['partner', 'Partner', 160, 'dl-partner'], ['ref', 'VS', 100],
      payer ? ['vat_code', 'Kód DPH', 78, 'dl-vat'] : null, payer ? ['vat_part', 'Z/D', 44] : null, ['center', 'Stredisko', 78, 'dl-center']]).filter(Boolean);
  const NUM = ['in', 'out', 'amount'], F = {}, tb = h('tbody'), sum = h('span', { class: 'tag' });
  const cur = () => (((mode === 'BV' ? banks : desks).find(b => b.account === F.acct.value) || {}).currency || 'EUR');
  const recalc = () => {
    const tot = { in: 0, out: 0, amount: 0, md701: 0, d701: 0, net: 0 };
    [...tb.children].forEach(tr => { const g = k => { const i = tr.querySelector(`[data-k=${k}]`); return i ? i.value.trim() : ''; };
      NUM.forEach(k => { tot[k] += numSoft(g(k)); }); if (g('md').startsWith('701')) tot.md701 += numSoft(g('amount')); if (g('d').startsWith('701')) tot.d701 += numSoft(g('amount'));
      tot.net += (g('d').startsWith('331') ? numSoft(g('amount')) : 0) - (g('md').startsWith('331') ? numSoft(g('amount')) : 0); });
    const r2 = x => Math.round(x * 100) / 100;
    sum.textContent = cashlike ? [mode !== 'VPD' ? tx(`príjem ${fmt(tot.in)}`) : null, mode !== 'PPD' ? tx(`výdaj ${fmt(tot.out)}`) : null].filter(Boolean).join(', ') + ' ' + cur()
      : tx(`spolu ${fmt(tot.amount)}`) + (mode === 'MZ' ? tx(`; k výplate (účet 331) ${fmt(r2(tot.net))}`) : '') + (mode === 'PS' ? tx(`; účet 701: MD ${fmt(tot.md701)}, D ${fmt(tot.d701)}`) + (r2(tot.md701 - tot.d701) ? tx(` - nesedí o ${fmt(r2(tot.md701 - tot.d701))}`) : tx(' - sedí')) : '');
    sum.className = 'tag' + (mode === 'PS' && r2(tot.md701 - tot.d701) ? ' w' : '');
  };
  const addLine = (focus, preset = {}) => {
    const tr = h('tr', { class: 'new' }, COLS.map(([k, t, w, list]) => { const i = h('input', { 'data-k': k, placeholder: t, value: preset[k] || '', list: list || null, style: NUM.includes(k) ? 'text-align:right' : '', oninput: recalc }); if (k === 'date') maskDate(i); return h('td', {}, i); }),
      h('td', {}, h('span', { class: 'link', title: 'Odstrániť riadok', onclick: () => { tr.remove(); if (!tb.children.length) addLine(); recalc(); } }, '×')));
    tb.append(tr); if (focus) tr.querySelector('input').focus();
  };
  const read = () => [...tb.children].map(tr => { const o = {};
    tr.querySelectorAll('input').forEach(i => { const k = i.dataset.k, v = i.value.trim(); if (v === '') return;
      if (k === 'date') { o[k] = parseDate(v, c.year); if (!o[k]) throw new InputError(tx('Neplatný dátum')); }
      else o[k] = NUM.includes(k) ? money(v) : k === 'vat_code' ? vatCanon(v) : k === 'vat_part' ? v.toUpperCase() : v; });
    return o; }).filter(o => mode === 'MZ' ? o.amount : NUM.some(k => o[k]) || o.account || o.md || o.d);       // mzdy: pripravený riadok bez sumy sa nezapíše
  const save = async post => { if (save.busy) return; save.busy = true; try { await send(post); } finally { save.busy = false; } };
  const send = async post => {
    let lines; try { lines = read(); } catch (err) { return toast(err.message, true); }
    const date = F.date.iso, partner = F.partner.value.trim();
    if (!date) return toast('Neplatný dátum', true);
    if (!lines.length) return toast('Doklad nemá žiadny riadok so sumou', true);
    if (!cashlike && lines.some(l => !l.md || !l.d || !l.amount)) return toast('Každý riadok potrebuje MD, D a sumu', true);
    if (cashlike && lines.some(l => !l.account || !(l.in || l.out))) return toast('Každý riadok potrebuje účet a sumu', true);
    const yo = yearOk(date, ...lines.map(l => l.date)); if (!yo) return;
    // riadky, ktoré v saldokonte ostanú nepriradené: tá istá otázka ako pri schválení v náhľade dokladu (mzdy a počiatočné stavy ju nemajú)
    if (post && ['PPD', 'VPD', 'BV', 'ID'].includes(mode)) {
      const syn = l => cashlike ? [l.account] : [l.md, l.d], on = (l, re) => syn(l).some(x => re.test(x || ''));
      const NU = /^37[89]\.999$/, nU = lines.filter(l => on(l, NU)).length, nInc = lines.filter(l => on(l, /^(31[145]|32[145]|37[89])/) && !on(l, NU) && !((l.partner || partner) && (l.vs || l.ref))).length;
      if ((nU || nInc) && !confirm(tx(`Riadky bez párovania - na účtoch nevyjasnených platieb 378.999 a 379.999: ${nU}, na saldokontnom účte bez partnera alebo VS: ${nInc}. Zaúčtovať aj tak?`))) return;
    }
    for (const p of new Set([partner, ...lines.map(l => l.partner)].filter(Boolean))) if (!confirmNew({ partner: p })) return;
    if (!confirmNew({ center: lines.map(l => l.center) })) return;
    const head = { ...yo, req_id: rid, kind: cashlike ? (mode === 'BV' ? 'BV' : 'PD') : mode, partner: partner || null, ext_number: F.ext.value.trim() || null, date_issue: date, date_tax: date, text: F.text.value.trim() || (mode === 'MZ' ? tx(`Mzdy ${date.slice(5, 7)}/${date.slice(0, 4)}`) : lines[0].text) || null, post };
    const d = await apiAsk('POST', C('/documents'), cashlike ? { ...head, money: { account: F.acct.value.trim(), lines } } : { ...head, entries: lines.map(l => ({ ...l, date, partner: l.partner || partner || undefined })) });
    toast((post ? tx('Zaúčtované ') : tx('Uložené ako návrh ')) + d.number); S.newDocDate = date; if (mode !== 'BV') S.newDocDesk = F.acct.value; await loadLookups(); nav(); vDoklad(mode);
  };
  const prevMonthEnd = (() => { const x = new Date(); x.setDate(0); return `${x.getFullYear()}-${String(x.getMonth() + 1).padStart(2, '0')}-${String(x.getDate()).padStart(2, '0')}`; })();
  F.date = dateIn(mode === 'PS' ? `${c.year}-01-01` : mode === 'MZ' ? prevMonthEnd : S.newDocDate || today);      // počiatočné stavy sú k prvému dňu účtovného roka, mzdy k poslednému dňu mesiaca
  // mzdy z MRP: súbor map_pu*.dbf dá návrh dokladu, ktorý sa otvorí na kontrolu
  F.byEmp = h('input', { type: 'checkbox' });
  const mrp = async file => { if (!file) return;
    const r = await api('POST', C(`/import/mrp-payroll?filename=${encodeURIComponent(file.name)}&by_employee=${F.byEmp.checked ? 1 : 0}`), await file.arrayBuffer(), true);
    payrollDone(r); S.docId = r.id; await loadLookups(); nav(); go('doklady'); openDoc(r.id); };
  const mrpBox = mode !== 'MZ' ? null : h('div', { class: 'card bar', style: 'margin:8px 0' }, h('b', {}, 'Mzdy z MRP'),
    h('input', { type: 'file', accept: '.dbf', title: 'MRP Mzdy - Výstupy - Export do PÚ, súbor map_pu*.dbf za jeden mesiac', onchange: e => mrp(e.target.files[0]) }),
    h('label', { style: 'flex-direction:row;align-items:center;gap:4px' }, F.byEmp, 'riadok za každého zamestnanca'),
    h('span', { class: 'hint' }, 'Súbor map_pu*.dbf z MRP (Výstupy - Export do PÚ): vznikne návrh dokladu k poslednému dňu mesiaca s účtami podľa vzorových účtov v MRP.'));
  F.acct = mode === 'BV' && banks.length ? h('select', { onchange: recalc }, banks.map(b => h('option', { value: b.account }, `${b.account} - ${b.iban}${(b.currency || 'EUR') !== 'EUR' ? ' ' + b.currency : ''}`)))
    : mode !== 'BV' && desks.length > 1 ? h('select', { onchange: recalc }, desks.map(b => h('option', { value: b.account, selected: b.account === S.newDocDesk }, `${b.account}${(b.currency || 'EUR') !== 'EUR' ? ' ' + b.currency : ''}${b.name ? ' - ' + b.name : ''}`)))
    : h('input', { value: mode === 'BV' ? '221' : '211', list: 'dl-acct', style: 'width:90px' });
  F.partner = h('input', { list: 'dl-partner' }); F.ext = h('input', {}); F.text = h('input', {});
  const box = h('div', { onkeydown: e => {
    if (e.key === 'Enter' && !e.ctrlKey && e.target.closest('tbody') === tb) { e.preventDefault(); const row = e.target.closest('tr'), next = row.nextElementSibling;      // mzdy: Enter ide na to isté pole ďalšieho riadka (sumy pod sebou)
      if (next) (mode === 'MZ' && next.querySelector(`[data-k=${e.target.dataset.k}]`) || next.querySelector('input')).focus(); else addLine(true); }
  } },
    h('div', { class: 'bar' }, h('h2', { style: 'margin:0' }, 'Nový doklad'), h('select', { oninput: e => e.stopPropagation(), style: 'font-size:14px', onchange: e => { if (leaveOk(e.target)) vDoklad(e.target.value); else e.target.value = mode; } }, MODES.map(([k, t]) => h('option', { value: k, selected: k === mode }, t))),
      h('span', { style: 'flex:1' }), h('button', { class: 'sec', 'data-key': 'esc', onclick: e => leaveOk(e.target) && vDoklady() }, 'Späť na doklady')),
    h('p', { class: 'hint' }, cashlike ? (mode === 'BV' ? 'Výpis z banky, ktorá nedáva camt.053: riadok = pohyb na účte, peňažný účet 221 doplní program. Príjem: MD 221 / D účet, výdaj: MD účet / D 221. S VS sa riadok spáruje v saldokonte. Pri devízovom účte sú sumy v mene účtu.'
      : 'Suma je s DPH; s kódom DPH ju program rozdelí na základ a daň. Účet pokladnice 211 doplní program. Úhrada faktúry v hotovosti: účet 321 alebo 311 a VS faktúry. Číslo dostane doklad z radu PPD alebo VPD. Pri valutovej pokladnici sú sumy v jej mene.')
      : mode === 'MZ' ? 'Mzdy od iného spracovateľa: do pripravených riadkov doplň sumy z rekapitulácie miezd, riadok bez sumy sa nezapíše; účty a texty sa dajú prepísať a ďalšie riadky pridať. Účet 331 po zaúčtovaní ukazuje sumu k výplate.'
      : mode === 'PS' ? 'Každý počiatočný stav má protiúčet 701: majetok MD účet / D 701, záväzky a vlastné imanie MD 701 / D účet. Účet 701 musí vyjsť na nulu, inak súvaha nesedí.' : 'Riadky MD / D ako v denníku, pod jedným dokladom.'),
    mrpBox,
    h('form', { class: 'f', style: 'margin:8px 0', onsubmit: e => e.preventDefault() }, h('label', {}, 'Dátum', F.date), cashlike ? h('label', {}, mode === 'BV' ? 'Bankový účet' : 'Pokladnica', F.acct) : null,
      h('label', { class: 'w2' }, mode === 'PPD' ? 'Prijaté od' : mode === 'VPD' ? 'Vyplatené komu' : 'Partner', F.partner), h('label', {}, mode === 'BV' ? 'Číslo výpisu' : 'Vlastné číslo dokladu', F.ext), h('label', { class: 'w2' }, 'Text dokladu', F.text)),
    h('table', {}, h('thead', {}, h('tr', {}, COLS.map(([k, t, w]) => h('th', { style: w ? `width:${w}px` : '', class: NUM.includes(k) ? 'num' : '' }, t)), h('th', { style: 'width:22px' }))), tb),
    h('div', { class: 'bar', style: 'margin-top:8px' }, h('button', { class: 'sec', onclick: () => addLine(true) }, '+ riadok'), h('button', { 'data-key': 'post', onclick: () => save(true) }, 'Zaúčtovať'), h('button', { class: 'sec', onclick: () => save(false) }, 'Uložiť ako návrh'), sum,
      h('span', { class: 'hint' }, 'Enter = ďalší riadok, Ctrl+Enter = zaúčtovať, Esc = späť. Po zaúčtovaní ostáva formulár otvorený na ďalší doklad.')));
  main(box); if (mode === 'MZ') MZ_ROWS.forEach(([text, md, d]) => addLine(false, { text: tr(text), md, d })); else addLine();
  recalc(); tb.querySelector(mode === 'MZ' ? '[data-k=amount]' : 'input').focus();
}

/* ------------------------------------------------------------------ saldokonto, hlavná kniha */
async function download(method, path, body, filename) {
  const r = await fetch('/api/v1' + path, { method, headers: { 'content-type': 'application/json', ...hdrs(path) }, body: body ? JSON.stringify(body) : undefined });
  if (!r.ok) { let m = r.statusText; try { m = (await r.json()).detail || m; } catch (e) { } toast(m, true); throw new Error(m); }
  const named = /filename="([^"]+)"/.exec(r.headers.get('content-disposition') || '');
  const a = h('a', { href: URL.createObjectURL(await r.blob()), download: filename || (named ? named[1] : 'export') }); document.body.append(a); a.click(); a.remove();
  return decodeURIComponent(r.headers.get('x-skipped') || '');
}
// Účet firmy, z ktorého ide príkaz na úhradu (eurové bankové účty); voľba platí pre firmu, kým je otvorená. null = firma má jediný účet.
function payFromSel(redraw) {
  const eur = (S.L.bank_accounts || []).filter(b => (b.currency || 'EUR') === 'EUR'), own = (S.L.company.iban || '').replace(/\s/g, '').toUpperCase();
  if (eur.length < 2) return null;
  if (!eur.some(b => b.iban === S.payFrom)) S.payFrom = eur.some(b => b.iban === own) ? own : eur[0].iban;
  return h('label', {}, 'z účtu', h('select', { title: 'Účet firmy, z ktorého sa platí', onchange: e => { S.payFrom = e.target.value; if (redraw) redraw(); } },
    eur.map(b => h('option', { value: b.iban, selected: b.iban === S.payFrom }, `${b.iban.replace(/(.{4})/g, '$1 ').trim()}${b.name ? ' - ' + b.name : ''}`))));
}
const payFromQ = (sep = '&') => S.payFrom && (S.L.bank_accounts || []).length > 1 ? `${sep}from_iban=${S.payFrom}` : '';
async function vSaldo() {
  const side = S.saldoSide || 'R', today = new Date().toISOString().slice(0, 10), asOf = S.saldoAsOf || '';
  const every = await api('GET', C('/reports/open-items' + (asOf ? '?date_to=' + asOf : ''))), all = every.filter(x => !x.unclear), wait = every.filter(x => x.unclear);
  if (side === 'U') return vUnclear(every, all);
  const asIn = dateIn(asOf); asIn.addEventListener('change', () => { S.saldoAsOf = asIn.iso || ''; vSaldo(); });
  const pf = S.saldoPartner || '';
  const it = all.filter(x => x.side === side && (!pf || String(x.partner_id) === pf));
  const sgn = side === 'R' ? 1 : -1, tot = s => all.filter(x => x.side === s).reduce((a, x) => a + x.balance, 0);
  const sel = new Set(), key = r => JSON.stringify([r.account, r.partner_id, r.ref]);
  const payDate = dateIn(today);
  const sepa = h('button', { disabled: true, onclick: async () => {
    const items = it.filter(r => sel.has(key(r))).map(r => ({ account: r.account, partner_id: r.partner_id, ref: r.ref, iban: r._iban || r.pay_iban || null }));
    const fresh = r => (r._iban || r.pay_iban) === r.pay_iban ? r.iban_unknown : freshIban(S.L.partners.find(p => p.id === r.partner_id), r._iban);
    const unk = it.filter(r => sel.has(key(r)) && fresh(r));
    if (unk.length && !confirm(tx(`Neoverené účty: ${unk.map(r => `${r.partner} ${r._iban || r.pay_iban}`).join('; ')}. Účet je len z faktúry; nový alebo zmenený účet je častý znak podvodnej faktúry. Over ho u dodávateľa inak než podľa kontaktu z faktúry. Zaplatiť na tieto účty?`))) return;
    // účty príjemcov voči zoznamu účtov oznámených Finančnej správe (platiteľ ručí za daň pri platbe na iný účet); výsledok sa zapíše k príkazu
    let fs; try { fs = await api('POST', C('/export/sepa-check'), { items }); } catch (e) { return; }
    if (fs.not_listed.length && !confirm(tx(`Účty, ktoré dodávateľ neoznámil Finančnej správe (zoznam k ${dsk(fs.list_date)}): ${fs.not_listed.map(x => `${x.partner} ${x.iban}`).join('; ')}. Platba na iný než oznámený účet je dôvod ručenia za daň (§ 69 ods. 13 písm. c) zákona o DPH). Vytvoriť príkaz aj tak?`))) return;
    const skipped = await download('POST', C('/export/sepa.xml'), { date: payDate.iso, items, new_ok: unk.length > 0, from_iban: fromSel ? S.payFrom : null }, `prikaz_na_uhradu_${payDate.iso}.xml`);
    const fsNote = fs.loaded === false ? tx(' Účty príjemcov neboli overené voči zoznamu Finančnej správy: zoznam nie je načítaný (Nastavenia - Číselníky).') : fs.checked ? tx(` Účty overené voči zoznamu Finančnej správy k ${dsk(fs.list_date)}: ${fs.checked}.`) : '';
    toast(skipped ? tx('Príkaz vytvorený, vynechané: ') + skipped : tr('Príkaz na úhradu vytvorený') + fsNote, !!skipped || fs.loaded === false);
  } }, 'SEPA príkaz (0)');
  const sp4 = x => (x || '').replace(/(.{4})/g, '$1 ').trim();
  const fromSel = payFromSel();
  // účet príjemcu: účet z faktúry, inak hlavný účet partnera; pri viacerých účtoch výber
  const ibanCell = r => { if (side !== 'P') return ''; const opts = [...new Set([r.pay_iban, ...(r.ibans || [])].filter(Boolean))];
    if (!opts.length) return h('span', { class: 'tag w' }, r.partner_id ? 'chýba IBAN' : 'bez partnera');
    return [opts.length > 1 ? h('select', { style: 'max-width:230px', onchange: e => { r._iban = e.target.value; } }, opts.map(x => h('option', { value: x, selected: x === r.pay_iban }, sp4(x)))) : h('span', { class: 'acct' }, sp4(opts[0])),
      r.iban_unknown ? h('span', { class: 'tag bad', style: 'margin-left:8px', title: 'Účet je len z faktúry a nikto ho neoveril. Overíš ho pri doklade alebo na karte partnera.' }, 'neoverený účet') : r.iban_state === 'listed' ? h('span', { class: 'tag ok', style: 'margin-left:8px', title: 'Dodávateľ tento účet oznámil Finančnej správe' }, 'v zozname FS') : null,
      r.iban_fs === 'not_listed' ? h('span', { class: 'tag bad', style: 'margin-left:8px', title: 'Dodávateľ je platiteľ DPH a tento účet Finančnej správe neoznámil' }, 'účet nie je v zozname FS') : null]; };
  const upd = () => { const s = it.filter(r => sel.has(key(r))).reduce((a, r) => a - r.balance, 0); sepa.disabled = !sel.size; sepa.textContent = tx(`SEPA príkaz (${sel.size} položiek, ${fmt(s)})`); };
  const boxes = [];
  const chk = r => { if (side !== 'P' || r.balance >= 0) return ''; const b = h('input', { type: 'checkbox', onchange: e => { e.target.checked ? sel.add(key(r)) : sel.delete(key(r)); upd(); } }); b._r = r; boxes.push(b); return b; };
  const partners = [...new Map(all.filter(x => x.side === side && x.partner_id).map(x => [x.partner_id, x.partner])).entries()];
  const tab = (s, t) => h('button', { class: side === s ? 'on' : '', onclick: () => { S.saldoSide = s; S.saldoPartner = ''; vSaldo(); } }, t);
  main(ehead('Saldokonto', [h('span', { class: 'seg' }, tab('R', `Odberatelia - pohľadávky ${fmt(tot('R'))}`), tab('P', `Dodávatelia - záväzky ${fmt(-tot('P'))}`), tab('U', tx(`Na overenie (${wait.length})`))),
    h('label', {}, 'partner', h('select', { onchange: e => { S.saldoPartner = e.target.value; vSaldo(); } }, h('option', { value: '' }, 'všetci'), partners.map(([id, n]) => h('option', { value: id, selected: String(id) === pf }, n)))),
    h('label', { title: 'Stav saldokonta k zvolenému dňu (napr. 31. 12.); prázdne = dnešný stav' }, 'k dňu', asIn), asOf ? h('span', { class: 'link', onclick: () => { S.saldoAsOf = ''; vSaldo(); } }, 'dnes') : null],
    [h('a', { href: `/api/v1${C(`/export/saldo.xlsx?side=${side}${pf ? '&partner_id=' + pf : ''}${asOf ? '&date_to=' + asOf : ''}`)}` }, 'Export pre klienta (.xlsx)')]),
    side === 'P' ? h('div', { class: 'bar' }, h('button', { class: 'sec', onclick: () => { boxes.forEach(b => { const due = !b._r.date_due || b._r.date_due <= payDate.iso; b.checked = due; due ? sel.add(key(b._r)) : sel.delete(key(b._r)); }); upd(); } }, 'Označiť splatné k dátumu'),
      h('label', {}, 'dátum úhrady', payDate), fromSel, sepa, h('span', { class: 'hint' }, 'pain.001.001.09, VS len číslice. Platí sa na účet z faktúry, inak na hlavný účet partnera; položka bez IBAN-u sa vynechá.')) : null,
    elist([{ k: 'x', t: '', f: chk }, { k: 'account', t: 'Účet', cls: 'acct' }, { k: 'partner', t: 'Partner' }, ...(side === 'P' ? [{ k: 'iban', t: 'Účet príjemcu', f: ibanCell }] : []), { k: 'ref', t: 'VS / faktúra' }, { k: 'doc_number', t: 'Doklad', f: r => r.doc_id ? h('span', { class: 'link', onclick: e => { e.stopPropagation(); openDoc(r.doc_id); } }, r.doc_number || '?') : r.doc_number || '' }, { k: 'date', t: 'Dátum', f: r => dsk(r.date) },
      { k: 'date_due', t: 'Splatnosť', f: r => dsk(r.date_due) }, { k: 'billed', t: 'Predpis', num: 1 }, { k: 'paid', t: 'Uhradené', num: 1 }, { k: 'balance', t: 'Zostatok', num: 1, f: r => fmt(sgn * r.balance) },
      { k: 'overdue_days', t: 'Po splatnosti', num: 1, f: r => r.overdue_days > 0 ? h('span', { class: 'tag bad' }, r.overdue_days + tx(' dní')) : '' }], it,
      { onEnter: r => r.doc_id && openDoc(r.doc_id), foot: ['', '', 'Spolu', ...(side === 'P' ? [''] : []), '', '', '', '', it.reduce((a, r) => a + r.billed, 0), it.reduce((a, r) => a + r.paid, 0), it.reduce((a, r) => a + sgn * r.balance, 0), ''] }));
  $('#main').append(await ageingCard(side, asOf || today));
}

/* Nevyjasnené riadky z výpisov (378.999, 379.999): zoznam, značka a interný doklad, ktorý ich vyjasní. Riadok výpisu sa nemení. */
const isUnclear = r => (r.md === '378.999' || r.d === '379.999') && !r.clears_id;
const rowVs = r => isUnclear(r) ? r.bank_vs : r.ref;            // nevyjasnený riadok má vlastný symbol (doklad/poradie); VS je údaj banky
const clearRole = () => !isClient() && myRole() !== 'readonly';
const unclearTag = r => h('span', { class: 'tag bad', title: tx(`Platba z výpisu čaká na vyjasnenie, symbol ${r.ref}`) }, 'na overenie');
async function vUnclear(every, all) {
  const u = await api('GET', C('/unclear')), tot = s => all.filter(x => x.side === s).reduce((a, x) => a + x.balance, 0), sel = new Set(), boxes = [];
  const tab = (s, t) => h('button', { class: s === 'U' ? 'on' : '', onclick: () => { S.saldoSide = s; S.saldoPartner = ''; vSaldo(); } }, t);
  const f = S.unclearF || '', rows = u.rows.filter(r => f === 'out' ? r.out : f === 'in' ? !r.out : true), open = rows.filter(r => r.status === 'posted');
  const many = h('button', { disabled: true, id: 'btn-clear-sel', onclick: () => clearOpen([...sel], u) }, 'Vyjasniť vybrané (0)');
  const upd = () => { many.disabled = !sel.size; many.textContent = tx(`Vyjasniť vybrané (${sel.size})`); };
  const chk = r => { if (r.status !== 'posted' || !clearRole()) return ''; const b = h('input', { type: 'checkbox', 'aria-label': r.ref, onchange: e => { e.target.checked ? sel.add(r.id) : sel.delete(r.id); upd(); } }); b._r = r; boxes.push(b); return b; };
  const state = r => r.status !== 'posted' ? h('span', { class: 'link', title: 'Výpis ešte nie je zaúčtovaný: účet riadka sa mení priamo na výpise', onclick: () => openDoc(r.doc_id) }, 'v návrhu výpisu')
    : [r.proposal ? h('span', { class: 'link', title: 'Program našiel doklad k tejto platbe a pripravil interný doklad; otvor ho a schváľ', onclick: () => openDoc(r.proposal.doc_id) }, tx(`návrh ${r.proposal.number}`)) : null, ' ',
      clearRole() ? h('button', { class: 'sec mini', 'data-clear': r.id, onclick: () => clearOpen([r.id], u) }, 'Vyjasniť') : null];
  const seg = (k, t) => h('button', { class: f === k ? 'on' : '', onclick: () => { S.unclearF = k; vSaldo(); } }, t);
  const list = () => { const miss = u.rows.filter(r => r.out), text = tr('Chýbajúce doklady k platbám z účtu:') + '\n' + miss.map(r => `${dsk(r.date)}  ${fmt(r.left)} EUR  ${r.text || ''}`.trimEnd()).join('\n');
    const ta = h('textarea', { id: 'miss-list', rows: Math.min(14, miss.length + 2), style: 'width:100%', readonly: true }); ta.value = text;
    $('#clear-box').replaceChildren(h('div', { class: 'card' }, h('b', {}, 'Chýbajúce doklady - zoznam do e-mailu klientovi'), ta, h('div', { class: 'bar', style: 'margin-top:8px' },
      h('button', { onclick: async () => { ta.select(); try { await navigator.clipboard.writeText(ta.value); } catch (e) { document.execCommand('copy'); } toast('Skopírované'); } }, 'Kopírovať'), h('button', { class: 'sec', 'data-key': 'esc', onclick: () => $('#clear-box').replaceChildren() }, 'Zavrieť')))); ta.focus(); ta.select(); };
  main(ehead('Saldokonto', [h('span', { class: 'seg' }, tab('R', `Odberatelia - pohľadávky ${fmt(tot('R'))}`), tab('P', `Dodávatelia - záväzky ${fmt(-tot('P'))}`), tab('U', tx(`Na overenie (${every.filter(x => x.unclear).length})`)))],
      [u.rows.some(r => r.out) ? h('button', { class: 'sec', id: 'btn-miss', title: 'Dátum, suma a obchodník platieb bez dokladu ako text na skopírovanie', onclick: list }, 'Chýbajúce doklady (zoznam)') : null]),
    h('div', { class: 'bar' }, h('span', { class: 'seg' }, seg('', tx(`všetky ${u.rows.length}`)), seg('out', `peniaze odišli ${fmt(u.out)}`), seg('in', `peniaze prišli ${fmt(u.in)}`)),
      clearRole() && open.length > 1 ? [h('button', { class: 'sec', onclick: () => { const on = sel.size < open.length; boxes.forEach(b => { b.checked = on; on ? sel.add(b._r.id) : sel.delete(b._r.id); }); upd(); } }, 'Označiť všetky'), many] : null,
      h('span', { class: 'hint' }, 'Platby z výpisov, ku ktorým program nenašiel doklad: odišli na 378.999, prišli na 379.999. Vyjasní ich interný doklad, riadok výpisu ostane bez zmeny. Ku koncu roka musia byť oba účty prázdne.')),
    h('div', { id: 'clear-box' }),
    rows.length ? elist([{ k: 'x', t: '', w: 30, f: chk }, { k: 'date', t: 'Dátum', w: 92, f: r => dsk(r.date) }, { k: 'ref', t: 'Riadok', w: 126, f: r => h('span', { class: 'link', onclick: () => openDoc(r.doc_id) }, r.ref) }, { k: 'text', t: 'Text z výpisu' }, { k: 'bank_vs', t: 'VS', w: 100 },
      { k: 'left', t: 'Suma', num: 1, w: 110, f: r => (r.out ? '-' : '+') + fmt(r.left) }, { k: 's', t: '', w: 230, f: state }], rows, { onEnter: r => openDoc(r.doc_id) }) : h('p', { class: 'hint' }, 'Žiadna platba nečaká na vyjasnenie.'));
}
// karta Vyjasniť: pri každom riadku jedno pole, v ktorom sa vyberie položka saldokonta alebo účet; vznikne jeden interný doklad
async function clearOpen(ids, u) {
  const inPane = !(S.view === 'saldo' && S.saldoSide === 'U') || !$('#clear-box'), host = inPane ? $('#pane-clear') : $('#clear-box'); if (!host) return;
  u = u || await api('GET', C('/unclear'));
  const rows = u.rows.filter(r => ids.includes(r.id)); if (!rows.length) return toast('Riadok už je vyjasnený', true);
  const label = i => `${i.doc_number} · ${i.partner || ''} · VS ${i.ref} · ${fmt(i.balance)}`, maps = {}, NOTAX = tr('548 - náklad bez dokladu, nedaňový (PP)');
  for (const out of [true, false]) { const m = maps[out] = new Map(); u.items.filter(i => i.out === out).forEach(i => m.set(label(i), { account: i.account, partner_id: i.partner_id, ref: i.ref })); if (out) m.set(NOTAX, { account: '548', nontax: true }); }
  const lists = [true, false].map(out => h('datalist', { id: 'dl-clear-' + (out ? 'out' : 'in') }, [...maps[out].keys()].map(k => h('option', { value: k })), S.L.accounts.filter(a => !/^(211|221|343|378\.999|379\.999|70|71)/.test(a.number)).map(a => h('option', { value: `${a.number} - ${a.name}` }))));
  const F = new Map(), date = dateIn('');
  const field = r => { const i = h('input', { list: 'dl-clear-' + (r.out ? 'out' : 'in'), placeholder: 'položka alebo účet', 'data-clear-in': r.id, style: 'width:100%', onkeydown: e => { if (e.key === 'Enter' && !e.ctrlKey) { e.preventDefault(); const all = [...host.querySelectorAll('[data-clear-in]')], n = all[all.indexOf(e.target) + 1]; if (n) n.focus(); else save(); } } });
    if (r.candidates && r.candidates.length === 1 && r.candidates[0].same && r.candidates[0].signs.length) i.value = label(r.candidates[0]);
    F.set(r.id, i); return i; };
  const save = async () => { const picks = [];
    for (const r of rows) { const i = F.get(r.id), v = i.value.trim(), hit = maps[r.out].get(v), m = /^(\d{3}(?:\.[0-9A-Za-z]{1,10})?)(?=\s|$)/.exec(v);
      if (!hit && !m) { i.classList.add('bad'); i.focus(); return toast(v ? 'Vyber položku zo zoznamu alebo napíš číslo účtu' : 'Vyber položku alebo účet', true); }
      i.classList.remove('bad'); picks.push({ id: r.id, ...(hit || { account: m[1] }) }); }
    const body = { rows: picks, ...(date.value.trim() ? { date: date.iso } : {}) }; if (date.value.trim() && !date.iso) return toast('Neplatný dátum', true);
    let d = await api('POST', C('/unclear/clear'), body); if (d.needs_confirm) { if (!confirm(d.needs_confirm.split('\n').map(x => tr(x)).join('\n'))) return; d = await api('POST', C('/unclear/clear'), { ...body, force: true }); }
    toast(d.status === 'posted' ? tx(`Vyjasnené dokladom ${d.number}`) : tx(`Návrh vyjasnenia ${d.number} čaká na schválenie`)); nav(); host.replaceChildren();
    if (inPane && S.docId) await openDoc(S.docId); if (['saldo', 'dennik', 'doklady'].includes(S.view)) go(S.view); };
  const chips = r => (r.candidates || []).map(c => h('button', { class: 'sec mini', type: 'button', title: [label(c), ...c.signs.map(s => tr(s))].join(', '), onclick: () => { F.get(r.id).value = label(c); F.get(r.id).classList.remove('bad'); } }, `${c.doc_number} · ${fmt(c.balance)}`));
  host.replaceChildren(h('div', { class: 'card', id: 'clear-card' }, lists, h('div', { class: 'bar' }, h('b', {}, rows.length > 1 ? tx(`Vyjasniť riadky: ${rows.length}, jeden interný doklad`) : tx(`Vyjasniť riadok ${rows[0].ref}`)),
      rows.length > 1 ? h('label', {}, 'všetkým rovnaký účet', h('input', { list: 'dl-acct', style: 'width:90px', onchange: e => { const v = e.target.value.trim(); if (v) F.forEach(i => { i.value = v; i.classList.remove('bad'); }); } })) : null,
      h('label', { title: 'Prázdne = deň riadka banky; keď je to obdobie už zamknuté, prvý otvorený deň' }, 'účtovný dátum', date), h('span', { class: 'sp', style: 'flex:1' }),
      h('button', { 'data-key': 'post', id: 'btn-clear-save', onclick: save }, 'Vytvoriť interný doklad'), h('button', { class: 'sec', 'data-key': 'esc', onclick: () => host.replaceChildren() }, 'Zrušiť')),
    h('table', { class: 'clear' }, h('tbody', {}, rows.map(r => [h('tr', {}, h('td', { class: 'nw' }, dsk(r.date)), h('td', { style: 'width:80%' }, r.text || '', r.bank_vs ? h('span', { class: 'hint' }, ` VS ${r.bank_vs}`) : null), h('td', { class: 'num nw' }, (r.out ? '-' : '+') + fmt(r.left))),
      h('tr', { class: 'pick' }, h('td', { colspan: 3 }, field(r), h('div', { style: 'display:flex;gap:4px;flex-wrap:wrap;margin-top:3px' }, chips(r))))])))));
  const first = F.get(rows[0].id); first.focus(); first.select(); host.scrollIntoView({ block: 'nearest' });
}

/* ------------------------------------------------------------------ pokladničná kniha */
async function vPokladna(account) {
  const y = S.L.company.year, desks = S.L.cash_desks || [];
  if (!S.pk || S.pk.cid !== S.cid || S.pk.y !== y) S.pk = { cid: S.cid, y, account: '211', date_from: `${y}-01-01`, date_to: `${y}-12-31` };
  const f = S.pk; if (account) f.account = account;
  const q = `account=${encodeURIComponent(f.account)}&date_from=${f.date_from}&date_to=${f.date_to}`;
  const b = await api('GET', C('/reports/cash-book?' + q)), fc = b.currency !== 'EUR';
  main(ehead('Pokladničná kniha', [
      h('label', {}, 'pokladnica', h('select', { onchange: e => vPokladna(e.target.value) }, desks.map(d => h('option', { value: d.account, selected: d.account === f.account }, `${d.account}${(d.currency || 'EUR') !== 'EUR' ? ' ' + d.currency : ''}${d.name ? ' - ' + d.name : ''}`)))),
      h('label', {}, 'od', dateBox(f.date_from, v => { f.date_from = v; vPokladna(); })), h('label', {}, 'do', dateBox(f.date_to, v => { f.date_to = v; vPokladna(); })),
      h('span', { class: 'tag' }, tx(`konečný stav ${fmt(b.closing)} ${b.currency}`))], [h('a', { href: `/api/v1${C('/export/cash-book.xlsx?' + q)}` }, 'XLSX'),
      h('button', { class: 'sec', onclick: () => window.print() }, 'Tlač / PDF'), h('button', { title: 'Insert', 'data-new': 1, onclick: () => vDoklad('VPD') }, 'Nový pokladničný doklad')], ['Hlavná kniha', () => vHK()]),
    h('div', { class: 'printonly' }, tx(`${S.L.company.name} - pokladničná kniha, účet ${b.account}, ${dsk(b.date_from)} - ${dsk(b.date_to)}, mena ${b.currency}`)),
    b.negative.length ? h('div', { class: 'warnbox' }, tx(`Zostatok pokladnice je záporný v dňoch: ${b.negative.map(dsk).join(', ')} - chýba príjmový doklad alebo je výdaj zapísaný skôr, než bol príjem.`)) : null,
    elist([{ k: 'date', t: 'Dátum', f: r => dsk(r.date) }, { k: 'number', t: 'Doklad', f: r => r.doc_id ? h('span', { class: 'link', onclick: e => { e.stopPropagation(); openDoc(r.doc_id); } }, r.number) : '' }, { k: 'text', t: 'Text' }, { k: 'partner', t: 'Partner' },
      { k: 'in', t: 'Príjem', num: 1, f: r => r.in ? fmt(r.in) : '' }, { k: 'out', t: 'Výdaj', num: 1, f: r => r.out ? fmt(r.out) : '' }, { k: 'balance', t: 'Zostatok', num: 1, f: r => h('span', { class: r.balance < 0 ? 'tag bad' : '' }, fmt(r.balance)) },
      ...(fc ? [{ k: 'eur_in', t: 'Príjem EUR', num: 1, f: r => r.eur_in ? fmt(r.eur_in) : '' }, { k: 'eur_out', t: 'Výdaj EUR', num: 1, f: r => r.eur_out ? fmt(r.eur_out) : '' }] : [])],
      [{ text: tx('Začiatočný stav'), balance: b.opening }, ...b.rows], { onRow: r => r.doc_id && openDoc(r.doc_id), foot: ['', '', 'Obraty a konečný stav', '', b.total_in, b.total_out, b.closing, ...(fc ? ['', ''] : [])] }));
}

/* ------------------------------------------------------------------ partneri */
// Účty partnera voči zoznamu účtov, ktoré platitelia DPH oznámili Finančnej správe (app/fsiban.py). Len partner so slovenským IČ DPH.
function fsIbanBox(p) {
  const box = h('div', { id: 'fsibans', style: 'margin-top:10px' }), sp4 = x => x.replace(/(.{4})/g, '$1 ').trim();
  if (!/^\s*SK\s*\d/i.test(p.ic_dph || '')) return null;
  const draw = async () => { let r; try { r = await api('GET', C(`/partners/${p.id}/fs-ibans`)); } catch (e) { return; }
    if (!document.body.contains(box) || !r.applies) return;
    box.textContent = '';
    if (!r.state.loaded) return box.append(h('span', { class: 'hint' }, 'Zoznam účtov oznámených Finančnej správe nie je načítaný (Nastavenia - Číselníky), účty partnera sa neoverujú.'));
    const mine = Object.entries(r.ibans), TAG = { listed: ['v zozname FS', 'ok'], not_listed: ['nie je v zozname FS', 'bad'], no_accounts: ['partner nemá v zozname FS žiadny účet', 'w'] };
    box.append(h('div', {}, h('b', {}, tx(`Zoznam účtov oznámených Finančnej správe (stav k ${dsk(r.state.list_date)})`)),
      h('span', { class: 'hint', style: 'margin-left:8px' }, 'Platba platiteľa DPH na účet, ktorý dodávateľ neoznámil, je dôvod ručenia za daň (§ 69 ods. 13 písm. c) zákona o DPH).'),
      mine.length ? mine.map(([iban, st]) => h('div', { class: 'bar', style: 'margin:4px 0' }, h('span', { class: 'acct' }, sp4(iban)), h('span', { class: 'tag ' + (TAG[st] || ['', ''])[1] }, (TAG[st] || [st])[0]))) : h('div', { class: 'hint' }, 'Partner nemá v adresári žiadny účet.'),
      r.missing.length ? h('div', { style: 'margin-top:4px' }, h('span', { class: 'hint' }, 'V zozname má partner aj účty, ktoré v adresári nie sú: '),
        r.missing.slice(0, 12).map(iban => h('span', { class: 'bar', style: 'display:inline-flex;margin:2px 10px 2px 0;gap:6px' }, h('span', { class: 'acct' }, sp4(iban)),
          canPost() ? h('span', { class: 'link', 'data-fsadd': iban, title: 'Pridať účet zo zoznamu Finančnej správy k účtom partnera', onclick: async () => { try { await api('POST', C(`/partners/${p.id}/ibans`), { iban, note: tr('zo zoznamu Finančnej správy') }); } catch (e) { return; } toast('Účet partnera pridaný'); vPartneri(p.id); } }, 'pridať') : null)),
        r.missing.length > 12 ? h('span', { class: 'hint' }, tx(`a ďalšie: ${r.missing.length - 12}`)) : null) : null)); };
  setTimeout(draw, 0);
  return box;
}
async function vPartneri(editId) {
  await loadLookups();
  const q = (S.pq || '').toLowerCase();
  const list = S.L.partners.filter(p => !q || [p.name, p.ico, p.ic_dph, p.city].join(' ').toLowerCase().includes(q));
  const p = editId === 'new' ? {} : S.L.partners.find(x => x.id === editId);
  const F = {}, fi = (k, t, w) => h('label', { class: w ? 'w2' : '' }, t, F[k] = h('input', { value: p ? (p[k] ?? '') : '' }));
  const info = h('div', { class: 'hint' }), X = {}, own = { ...p };
  const viesTag = x => x.vies_valid == null ? (x.ic_dph ? h('span', { class: 'tag' }, 'neoverené') : '') : h('span', { class: 'tag ' + (x.vies_valid ? 'ok' : 'bad'), title: x.vies_name || '' }, (x.vies_valid ? 'platné ' : 'neplatné ') + dsk((x.vies_checked || '').slice(0, 10)));
  const fromRegister = async () => {
    if (!F.ico.value.trim()) return toast('Zadaj IČO', true);
    info.textContent = tx('Hľadám v registroch...');
    let r; try { r = await api('GET', '/lookup/ico/' + encodeURIComponent(F.ico.value.trim())); } catch (e) { info.textContent = ''; return; }
    if (r.error) { info.textContent = r.error; return; }
    info.textContent = regFill(F, r, own) + regNote(r);
  };
  const checkVies = async () => {
    const vat = F.ic_dph.value.trim(); if (!vat) return toast('Zadaj IČ DPH', true);
    info.textContent = 'Overujem vo VIES...';
    const stored = p && p.id && p.ic_dph === vat;
    const r = stored ? await api('POST', C(`/partners/${p.id}/vies`)) : await api('GET', '/lookup/vies/' + encodeURIComponent(vat));
    info.textContent = r.valid == null ? `VIES: nepodarilo sa overiť (${r.error})` : r.valid ? `VIES: IČ DPH ${r.vat} je platné${r.name ? ' - ' + r.name : ''}${r.address ? ', ' + r.address : ''}` : `VIES: IČ DPH ${r.vat} NIE JE platné`;
    if (r.valid && r.name && !F.name.value.trim()) F.name.value = r.name;
    if (stored) { await loadLookups(); }
  };
  const save = async () => {
    const d = {}; for (const k in F) d[k] = F[k].value.trim();
    if (!d.name) return toast('Chýba názov', true);
    let id = p.id;
    if (!id) {      // nový partner: keď už v adresári je (IČO, DIČ, IČ DPH, účet alebo názov), otvorí sa jeho karta a nič sa neprepíše
      const made = await api('POST', C('/partners'), { ...Object.fromEntries(Object.entries(d).filter(([, v]) => v)), only_new: true });
      if (made.exists) { toast(tx(`Partner ${made.name} už v adresári je - otvorená je jeho karta, nič sa nezmenilo`), true); await loadLookups(); return vPartneri(made.id); }
      id = made.id;
    }
    const pr = await api('PATCH', C('/partners/' + id), d, false, { ver: p.id ? p.ver : null, reload: () => vPartneri(id) }); toast('Partner uložený'); if (pr.warning) alert(tr(pr.warning)); vPartneri(id);
  };
  const verifyAll = async btn => {
    const todo = S.L.partners.filter(x => x.ic_dph); let n = 0, bad = [];
    for (const x of todo) { btn.textContent = tx(`Overujem ${++n}/${todo.length}...`); try { const r = await api('POST', C(`/partners/${x.id}/vies`)); if (r.valid === false) bad.push(x.name); } catch (e) { } }
    toast(bad.length ? tx('Neplatné IČ DPH: ') + bad.join(', ') : `Overených ${todo.length} partnerov, všetky IČ DPH platné alebo neoveriteľné`, bad.length > 0); vPartneri(editId);
  };
  main(ehead('Partneri', [h('input', { placeholder: 'hľadať názov, IČO, IČ DPH', value: S.pq || '', style: 'width:230px', onchange: e => { S.pq = e.target.value; vPartneri(editId); } }), h('span', { class: 'tag' }, list.length + tx(' partnerov'))],
      [h('button', { class: 'sec', onclick: e => verifyAll(e.target) }, 'Overiť všetky IČ DPH vo VIES'), h('button', { title: 'Insert', 'data-new': 1, onclick: () => vPartneri('new') }, 'Nový partner')]),
    p ? h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, p.id ? p.name : 'Nový partner'),
      h('form', { class: 'f fgrid', onsubmit: e => e.preventDefault() }, fi('ico', 'IČO'), fi('name', 'Názov', 2), fi('dic', 'DIČ'), fi('ic_dph', 'IČ DPH'), fi('street', 'Ulica a číslo', 2), fi('zip', 'PSČ'), fi('city', 'Obec'), fi('country', 'Štát (kód)'),
        fi('iban', 'IBAN', 2), fi('bic', 'BIC'), fi('email', 'E-mail'), fi('peppol_id', 'Peppol ID'), fi('note', 'Poznámka', 2)),
      h('div', { class: 'bar', style: 'margin-top:8px' }, h('button', { 'data-key': 'post', onclick: save }, 'Uložiť'), h('button', { class: 'sec', onclick: fromRegister }, 'Načítať z registra podľa IČO'), h('button', { class: 'sec', onclick: checkVies }, 'Overiť IČ DPH vo VIES'),
        p.id ? h('button', { class: 'sec', onclick: () => { S.jf = { partner_id: p.id, date_from: '', date_to: '' }; go('dennik'); } }, 'Pohyby v denníku') : null, h('button', { class: 'sec', 'data-key': 'esc', onclick: e => leaveOk(e.target) && vPartneri() }, 'Zavrieť')), info,
      p.id && p.iban_new && p.iban ? h('div', { class: 'warnbox', id: 'partner-iban-new', style: 'margin-top:8px' }, tx(`Účet ${spIban(p.iban)} je prevzatý z faktúry a nikto ho neoveril.`), ' ',
        canPost() ? h('button', { class: 'sec', id: 'btn-partner-iban-ok', onclick: async () => { try { await api('POST', C(`/partners/${p.id}/ibans`), { iban: p.iban }); } catch (e) { return; } toast('Účet dodávateľa je overený'); vPartneri(p.id); } }, 'Účet je overený') : null) : null,
      p.id ? h('div', { style: 'margin-top:12px' }, h('b', {}, 'Ďalšie bankové účty partnera'), h('span', { class: 'hint', style: 'margin-left:8px' }, 'Hlavný účet je v poli IBAN. Ďalšie účty sa použijú pri párovaní výpisov a dajú sa vybrať pri úhrade v saldokonte.'),
        (p.ibans || []).map(x => h('div', { class: 'bar', style: 'margin:4px 0' }, h('span', { class: 'acct' }, x.iban.replace(/(.{4})/g, '$1 ').trim()), x.bic ? h('span', { class: 'tag' }, document.createTextNode('BIC ' + x.bic)) : null, x.note ? h('span', { class: 'hint' }, document.createTextNode(x.note)) : null,
          h('span', { class: 'link', title: 'Odobrať účet partnera', onclick: async () => { await api('DELETE', C(`/partners/${p.id}/ibans/${x.id}`)); vPartneri(p.id); } }, '×'))),
        h('form', { class: 'bar', style: 'margin-top:4px', onsubmit: async e => { e.preventDefault(); try { await api('POST', C(`/partners/${p.id}/ibans`), { iban: X.iban.value, note: X.note.value, bic: X.bic.value }); } catch (x) { return; } toast('Účet partnera pridaný'); vPartneri(p.id); } },
          X.iban = h('input', { id: 'pib-iban', placeholder: 'IBAN', style: 'width:230px' }), X.bic = h('input', { id: 'pib-bic', placeholder: 'BIC', title: 'Nepovinné: pri slovenskom účte ho program pozná z kódu banky, pri zahraničnom ho vyplň', style: 'width:110px' }),
          X.note = h('input', { placeholder: 'poznámka (banka, mena)', style: 'width:170px' }), h('button', { class: 'sec', 'data-key': 'post' }, 'Pridať účet')),
        fsIbanBox(p)) : null) : null,
    list.length || S.pq ? elist([{ k: 'name', t: 'Názov', f: r => h('span', { class: 'link' }, r.name) }, { k: 'ico', t: 'IČO' }, { k: 'dic', t: 'DIČ' }, { k: 'ic_dph', t: 'IČ DPH' }, { k: 'vies', t: 'VIES', f: viesTag }, { k: 'country', t: 'Štát' }, { k: 'city', t: 'Obec' }, { k: 'iban', t: 'IBAN' }, { k: 'email', t: 'E-mail' }],
      list, { onRow: r => vPartneri(r.id), rowClass: r => r.id === editId ? 'sel' : '' }) : h('div', { class: 'empty' }, 'Zatiaľ žiadny partner. Prvého založíš tlačidlom Nový partner alebo klávesom Insert; partneri vznikajú aj sami z prečítaných dokladov.'));
  if (editId === 'new') { const f0 = $('#main .card form input'); if (f0) f0.focus(); }      // nový partner (tlačidlo alebo Insert): kurzor do prvého poľa, Esc potom kartu zavrie
}
/* Vyplní polia partnera tým, čo registre vrátili. Čo nevrátili, ostáva - okrem údajov iného subjektu, tie sa vymažú a veta o tom ide pred výsledok:
   IČ DPH, ktoré nepatrí k novému DIČ, a údaje, ktoré vo formulári stáli pri inom IČO (own = IČO a údaje, s ktorými sa formulár otvoril alebo naposledy načítal). */
function regFill(F, r, own) {
  const gone = [], norm = x => String(x || '').replace(/\s/g, '').toUpperCase(), other = !!own.ico && norm(own.ico).padStart(8, '0') !== norm(r.ico).padStart(8, '0');
  for (const [k, t] of [['name', 'Názov'], ['dic', 'DIČ'], ['ic_dph', 'IČ DPH'], ['street', 'Ulica a číslo'], ['zip', 'PSČ'], ['city', 'Obec'], ['country', 'Štát (kód)']]) {
    if (!F[k]) continue;
    const v = F[k].value.trim();
    if (r[k]) F[k].value = r[k];
    else if (v && ((k === 'ic_dph' && r.dic && norm(v) !== 'SK' + r.dic) || (other && v === String(own[k] || '')))) { F[k].value = ''; gone.push(`${tr(t)} ${v}`); }
  }
  for (const k of ['ico', 'dic', 'ic_dph', 'street', 'zip', 'city', 'country']) own[k] = k === 'ico' ? r.ico : F[k] ? F[k].value.trim() : own[k];
  return gone.length ? tx(`Vymazané, nepatrí k tomuto IČO: ${gone.join(', ')}. `) : '';
}
// Výsledok načítania partnera podľa IČO jednou vetou: čo sa našlo, odkiaľ, čo treba doplniť ručne.
function regNote(r) {
  const vat = r.vat === 'valid' ? tx(`IČ DPH ${r.ic_dph} potvrdil VIES (či ide o platiteľa alebo o registráciu podľa § 7 alebo § 7a, VIES nerozlišuje)`) : '';
  const who = (r.name || '') + (r.legal_form ? ', ' + tr(r.legal_form) : '');
  return [tx(`Načítané: ${who}`) + (r.dic ? tx(`, DIČ ${r.dic}`) : '') + (r.terminated ? tx(' - POZOR: subjekt zanikol ') + dsk(String(r.terminated).slice(0, 10)) : ''),
    vat, ...(r.notes || []).map(n => tr(n)), tx(`Zdroj: ${(r.sources || []).map(x => x === 'VIES' ? x : tx(x)).join(', ')}`)].filter(Boolean).join('. ') + '.';
}
// Vystavená faktúra a digitálny poštár: [značka so stavom, tlačidlá]. Náhľad účtovníka aj zoznam faktúr klienta (redraw = čo sa po akcii načíta znova).
function postarBox(d, id, redraw) {
  const p = d.ipostar;
  if (d.kind !== 'FV' || !p || (!p.on && !p.sent) || (p.draft && !p.sent)) return [];       // návrh sa neposiela; stav už odoslanej faktúry ostáva vidno, aj keď sa prepojenie zrušilo
  const seen = { ver: d.ver, reload: redraw || (() => openDoc(id)) }, s = p.sent, again = async f => { try { await f(); } finally { redraw ? redraw() : openDocIf(id); } };
  const send = () => again(async () => {
    const c = await api('POST', C(`/documents/${id}/ipostar`), { check: true }, false, seen);
    if (!confirm(tx(`Odoslať faktúru ${d.number} cez iPoštár odberateľovi ${c.name || d.partner || ''} (${c.recipient})? Odoslaná faktúra sa nedá vziať späť, opraviť ju možno len opravnou faktúrou.`)
      + (d.status === 'posted' ? '' : '\n\n' + tx('Účtovník faktúru ešte neskontroloval.')))) return;
    const r = await api('POST', C(`/documents/${id}/ipostar`), {}, false, seen);
    toast(r.duplicate ? 'Faktúru s týmto číslom už iPoštár má - neposlala sa znova, stav je pri doklade' : tx(`Faktúra ${d.number} odovzdaná poštárovi`));
  });
  // odpoveď služby sa stratila: účtovník, ktorý faktúru vidí v zákazníckej zóne poštára, ju označí ako odoslanú sám; označenie sa dá zrušiť
  const mark = () => again(async () => {
    const r = prompt(tx(`Označiť faktúru ${d.number} ako odoslanú cez iPoštár? Urob to, len keď ju vidíš medzi odoslanými v zákazníckej zóne iPoštár. Zamkne sa ako odoslaná a znova sa nepošle. Napíš dôvod:`), ''); if (r === null) return;
    if (r.trim().length < 3) return toast('Bez dôvodu sa faktúra neoznačí', true);
    const rid = prompt(tr('Označenie faktúry u poštára (nepovinné, zo zákazníckej zóny iPoštár):'), ''); if (rid === null) return;
    await api('POST', C(`/documents/${id}/ipostar/manual`), { reason: r.trim(), remote_id: rid.trim() }, false, seen); toast(tx(`Faktúra ${d.number} označená ako odoslaná`));
  });
  const unmark = () => { if (confirm(tx(`Zrušiť ručné označenie faktúry ${d.number}? Bude znova neodoslaná: dá sa zmeniť aj odoslať.`))) again(async () => { await api('DELETE', C(`/documents/${id}/ipostar/manual`), undefined, false, seen); toast('Označenie zrušené'); }); };
  const markBtn = p.unclear && canPost() ? h('button', { class: 'sec', title: 'Odosielanie sa skončilo bez jasnej odpovede. Ak je faktúra v zákazníckej zóne iPoštár medzi odoslanými, označ ju tu; opýta sa na dôvod.', onclick: mark }, 'Označiť ako odoslanú') : null;
  if (!s || s.status === 'FAILED') return [s ? h('span', { class: 'tag bad', title: s.error || '' }, tx(`iPoštár: ${tr(s.status_text)}`)) : null,
    markBtn,
    !p.on || p.draft ? null : h('button', { class: 'sec', title: 'Pošle faktúru ako Peppol XML odberateľovi cez digitálneho poštára iPoštár. Najprv overí, že odberateľ faktúry v sieti prijíma.', onclick: send }, s ? 'Odoslať znova cez iPoštár' : 'Odoslať cez iPoštár')];
  const when = (s.sent_at || '').replace('T', ' ');
  if (s.status === 'MANUAL') return [h('span', { class: 'tag w', title: [s.sent_by ? tx(`Označil ${s.sent_by} ${when}`) : when, s.note, s.remote_id ? tx(`u poštára ${s.remote_id}`) : null].filter(Boolean).join(' - ') }, tx(`iPoštár: ${tr(s.status_text)}`) + (s.sandbox ? tx(' (skúšobný účet)') : '')),
    canPost() ? h('button', { class: 'sec', onclick: unmark }, 'Zrušiť označenie') : null];
  return [h('span', { class: 'tag ' + (s.status === 'SENT' ? 'ok' : s.status === 'REJECTED' ? 'bad' : 'w'), title: (s.sent_by ? tx(`Odoslal ${s.sent_by} ${when}`) : when) + (s.error ? ' - ' + s.error : '') }, tx(`iPoštár: ${tr(s.status_text)}`) + (s.sandbox ? tx(' (skúšobný účet)') : '')),
    s.status === 'REJECTED' ? markBtn : null, s.status === 'REJECTED' && p.on && !p.draft ? h('button', { class: 'sec', title: 'Pošle opravenú faktúru. Kým sa od odmietnutia nezmenila, neodošle sa.', onclick: send }, 'Odoslať znova cez iPoštár') : null,
    s.final || !p.on ? null : h('button', { class: 'sec', title: 'Opýta sa poštára na aktuálny stav zásielky', onclick: () => again(() => api('POST', C(`/documents/${id}/ipostar/status`))) }, 'Zistiť stav')];
}
// Odmietnutie príjemcom je spor o faktúru, nie jej koniec: ukáže sa rada, nič sa nevynucuje
const postarNo = (d, cls) => { const s = d.ipostar && d.ipostar.sent; return s && s.status === 'REJECTED' ? h('div', { class: cls }, h('b', {}, 'Príjemca faktúru odmietol.'), ' ', s.error ? [tx(`Dôvod: ${s.error}`), ' '] : null,
  isClient() ? 'Ak je odmietnutie oprávnené, oprav ju opravnou faktúrou (dobropisom) alebo požiadaj účtovníka, aby ju zmenil. Ak s ním nesúhlasíš, faktúra platí ďalej - spoj sa s odberateľom.'
    : 'Ak je odmietnutie oprávnené, oprav ju opravnou faktúrou (dobropisom) alebo ju zmeň a odošli znova. Ak s ním nesúhlasíš, faktúra platí ďalej - spoj sa s odberateľom.') : null; };
const HK_ROWS = 3000;      // pohyby účtu: na obrazovke najviac toľko posledných zápisov, staršie sú v XLSX
async function vHK(acct) {
  const y = S.L.company.year, today = new Date().toISOString().slice(0, 10);
  if (!S.hk || S.hk.y !== y || S.hk.cid !== S.cid) S.hk = { y, cid: S.cid, date_from: `${y}-01-01`, date_to: today.startsWith(y + '-') ? today : `${y}-12-31`, prefix: '', t: false };
  const f = S.hk, q = `date_from=${f.date_from}&date_to=${f.date_to}`;
  const [tb, det, ts] = await Promise.all([api('GET', C('/reports/trial-balance?groups=1&' + q)), acct ? api('GET', C(`/reports/account/${acct}?limit=${HK_ROWS}&${q}`)) : null,
    f.t ? api('GET', C(`/reports/t-accounts?${q}&prefix=${encodeURIComponent(f.prefix)}`)) : null]);
  // účet s analytikami má súčtový riadok (total, do súčtu sa neráta) a zápisy bez analytiky riadok NNN.000 (bare)
  const rows = tb.rows.filter(r => r.account.startsWith(f.prefix)), sum = k => rows.reduce((s, r) => s + (r.total ? 0 : r[k]), 0);
  const side = (a, k) => { const r = a[k + '_rows'], ps = k === 'md' ? a.ps > 0 : a.ps < 0;
    return h('div', {}, ps ? h('div', { class: 'tr' }, h('span', {}, 'PS'), h('span', {}, fmt(Math.abs(a.ps)))) : null,
      r.slice(0, 40).map(x => h('div', { class: 'tr', title: `${x.doc || ''} ${x.text || ''}` }, h('span', {}, `${dsk(x.date).slice(0, 6)} ${x.counter}`), h('span', {}, fmt(x.amount)))),
      r.length > 40 ? h('div', { class: 'tr hint' }, h('span', {}, tx(`a ďalších ${r.length - 40}`)), h('span', {}, fmt(r.slice(40).reduce((s, x) => s + x.amount, 0)))) : null); };
  const tAcc = a => h('div', { class: 't' }, h('div', { class: 'thd link', onclick: () => vHK(a.account) }, h('b', {}, a.account), ' ', a.name, a.bare ? h('span', { class: 'hint' }, ' ' + tr('bez analytiky')) : null),
    h('div', { class: 'tb' }, side(a, 'md'), side(a, 'd')),
    h('div', { class: 'tb tf' }, h('div', {}, h('div', { class: 'tr' }, h('span', {}, 'obrat'), h('span', {}, fmt(a.md))), a.ks > 0 ? h('div', { class: 'tr' }, h('b', {}, 'KS'), h('b', {}, fmt(a.ks))) : null),
      h('div', {}, h('div', { class: 'tr' }, h('span', {}, 'obrat'), h('span', {}, fmt(a.d))), a.ks < 0 ? h('div', { class: 'tr' }, h('b', {}, 'KS'), h('b', {}, fmt(-a.ks))) : null)));
  main(h('div', { class: 'printonly' }, `${S.L.company.name} - hlavná kniha od ${dsk(f.date_from)} do ${dsk(f.date_to)}${acct ? tx(', účet ') + acct : ''}`),
    ehead('Hlavná kniha', [
      h('label', {}, 'od', dateBox(f.date_from, v => { f.date_from = v; vHK(acct); })), h('label', {}, 'stav k', dateBox(f.date_to, v => { f.date_to = v; vHK(acct); })),
      h('label', {}, 'účet', h('input', { value: f.prefix, placeholder: 'napr. 3', style: 'width:70px', onchange: e => { f.prefix = e.target.value.trim(); vHK(acct); } })),
      h('label', {}, h('input', { type: 'checkbox', checked: f.t, onchange: e => { f.t = e.target.checked; vHK(acct); } }), 'účty v tvare T'),
      h('span', { class: 'tag ' + (Math.abs(tb.check.sum_md - tb.check.sum_d) < 0.01 ? 'ok' : 'bad') }, `MD ${fmt(tb.check.sum_md)} = D ${fmt(tb.check.sum_d)}`)],
      [h('a', { href: `/api/v1${C('/export/hk.xlsx?' + q)}` }, 'Predvaha XLSX'), h('button', { class: 'sec', onclick: () => window.print() }, 'Tlač / PDF'),
      h('button', { class: 'sec', onclick: () => vPokladna() }, 'Pokladničná kniha')]),
    h('div', { class: det ? 'grid2' : '' },
      table([{ k: 'account', t: 'Účet', cls: 'acct', f: r => h('span', { class: 'link', title: r.total ? 'Súčet účtu so všetkými analytikami' : r.bare ? 'Zápisy na účte bez analytiky' : null }, r.account) },
        { k: 'name', t: 'Názov', f: r => r.bare ? [r.name, h('span', { class: 'hint' }, ' ' + tr('bez analytiky'))] : r.name }, { k: 'ps', t: 'PS', num: 1 }, { k: 'md', t: 'Obrat MD', num: 1 }, { k: 'd', t: 'Obrat D', num: 1 }, { k: 'ks', t: 'KS', num: 1 }],
        rows, { onRow: r => vHK(r.account), rowClass: r => (r.account === acct ? 'sel' : '') + (r.total ? ' grp' : r.account.includes('.') && rows.some(x => x.total && r.account.startsWith(x.account + '.')) ? ' ana' : ''), foot: ['', 'Spolu', sum('ps'), sum('md'), sum('d'), sum('ks')] }),
      det ? h('div', {}, h('div', { class: 'bar' }, h('h3', { style: 'margin:0;flex:1' }, tx(`Účet ${acct} ${acctName(acct) || acctName(acct.replace(/\.0+$/, ''))}`), /^\d{3}\.0+$/.test(acct) ? h('span', { class: 'hint', style: 'font-weight:400' }, ' ' + tr('bez analytiky')) : null),
        h('a', { href: `/api/v1${C(`/export/account.xlsx?account=${acct}&${q}`)}` }, 'Pohyby XLSX'), h('button', { class: 'sec', 'data-key': 'esc', onclick: () => vHK() }, 'Zavrieť')),
        table([{ k: 'date', t: 'Dátum', f: r => dsk(r.date) }, { k: 'doc_number', t: 'Doklad', f: r => r.doc_id ? h('span', { class: 'link', onclick: () => openDoc(r.doc_id) }, r.doc_number) : '' }, { k: 'text', t: 'Text' },
          { k: 'counter', t: 'Protiúčet', cls: 'acct' }, { k: 'turn_md', t: 'MD', num: 1, f: r => r.turn_md ? fmt(r.turn_md) : '' }, { k: 'turn_d', t: 'D', num: 1, f: r => r.turn_d ? fmt(r.turn_d) : '' }, { k: 'running', t: 'Zostatok', num: 1 }],
          [{ text: `Počiatočný stav k ${dsk(det.date_from)}`, running: det.ps }, det.count > det.rows.length ? { text: tx(`... ${det.count - det.rows.length} starších zápisov nie je zobrazených (všetky sú v súbore Pohyby XLSX); zostatok pred prvým zobrazeným`), running: det.carried } : null, ...det.rows].filter(Boolean), { foot: ['', '', 'Obraty a konečný stav', '', det.md, det.d, det.ks] })) : null),
    ts ? [h('h3', {}, 'Účty v tvare T'), h('div', { class: 'tgrid' }, ts.map(tAcc))] : null);
}

/* ------------------------------------------------------------------ DPH */
async function vDPH() {
  // predvolené je posledné skončené obdobie podľa toho, či je firma mesačný alebo štvrťročný platiteľ
  const quarterly = S.L.company.vat_period === 'Q', now = new Date(), prev = new Date(now.getFullYear(), now.getMonth() - (quarterly ? 3 : 1), 1);
  const def = quarterly ? `${prev.getFullYear()}-Q${Math.floor(prev.getMonth() / 3) + 1}` : `${prev.getFullYear()}-${String(prev.getMonth() + 1).padStart(2, '0')}`;
  if (S.vatPeriod && (S.vatPeriod.includes('Q') !== quarterly)) S.vatPeriod = null;
  const per = S.vatPeriod = S.vatPeriod || def;
  const [v, ck] = await Promise.all([api('GET', C('/vat/' + per)), api('GET', C('/checks/' + per))]);
  // kontrola obdobia pred podaním a zamknutím: nálezy s odkazom na doklad; rozbalená, keď je čo pozrieť
  const ckBox = h('details', { class: 'card', open: !ck.ok, style: 'margin:8px 0' }, h('summary', {}, h('b', {}, 'Kontrola obdobia'), ' ',
    h('span', { class: 'tag ' + (ck.ok ? 'ok' : 'w') }, ck.ok ? 'bez nálezov' : tx(`chyby: ${ck.errors}, na pozretie: ${ck.warnings}`))),
    ck.checks.map(c => h('div', { style: 'margin:4px 0' }, h('span', { class: 'tag ' + (c.level === 'ok' ? 'ok' : 'w'), style: 'display:inline-block;min-width:74px;text-align:center' }, c.level === 'err' ? 'chyba' : c.level === 'warn' ? 'pozrieť' : 'v poriadku'), ' ', c.text,
      c.items.length ? h('ul', { style: 'margin:4px 0 4px 96px;padding:0' }, c.items.map(i => h('li', {}, i.doc_id ? h('span', { class: 'link', onclick: () => openDoc(i.doc_id) }, i.label) : i.label)),
        c.count > c.items.length ? h('li', { class: 'hint' }, tx(`a ďalších ${c.count - c.items.length}`)) : null) : null)));
  // uzavretie obdobia DPH po podaní: zakáže len to, čo mení DPH; otvorenie ukáže rozdiel oproti podanému stavu
  const lk = v.lock;
  const closeVat = async () => {
    if (v.pending.length && !confirm(tx(`Obdobie má ${v.pending.length} nezaúčtovaných dokladov. Po uzavretí sa doklady s DPH do tohto obdobia už nezaúčtujú. Uzavrieť napriek tomu?`))) return;
    if (!ck.ok && !confirm(tx(`Kontrola obdobia má nálezy (chyby: ${ck.errors}, na pozretie: ${ck.warnings}). Uzavrieť napriek tomu?`))) return;
    const r = await api('POST', C(`/vat/${per}/close`), { seen: v.seen });
    if (r.needs_confirm) { if (!confirm(r.needs_confirm.split('\n').map(x => tr(x)).join('\n'))) return vDPH(); await api('POST', C(`/vat/${per}/close`), { force: true }); }
    toast('Obdobie DPH uzavreté'); await loadLookups(); vDPH(); };
  const reopenVat = async () => {
    if (!confirm(tx(`Otvoriť obdobie DPH ${v.label}? Otvoria sa aj všetky neskoršie uzavreté obdobia. Po oprave ich treba znova uzavrieť.`))) return;
    await api('POST', C(`/vat/${per}/reopen`)); toast('Obdobie DPH otvorené'); await loadLookups(); vDPH(); };
  const lockBox = !S.L.company.vat_payer ? null : h('div', { class: 'card bar', style: 'margin:8px 0' },
    lk.closed ? [h('span', { class: 'tag ok' }, 'obdobie DPH uzavreté'), lk.closed_at ? h('span', { class: 'hint' }, tx(`uzavrel ${lk.actor || ''} ${dsk(lk.closed_at.slice(0, 10))}`)) : null,
      h('button', { class: 'sec', title: 'Dodatočné alebo opravné priznanie: obdobie sa otvorí a ukáže rozdiel oproti podanému stavu', onclick: reopenVat }, 'Otvoriť obdobie')]
      : [h('span', { class: 'tag w' }, 'obdobie DPH otvorené'), h('button', { title: 'Po podaní priznania: doklady s DPH sa do obdobia už nedajú zaúčtovať ani meniť, banka, mzdy a doklady bez DPH áno', onclick: closeVat }, 'Uzavrieť obdobie DPH')],
    h('span', { class: 'hint' }, 'Uzavreté obdobie zakáže len zápisy, ktoré menia DPH. Neskoro doručená faktúra: v náhľade dokladu Upraviť hlavičku, Odpočet DPH v období.'));
  const addKV = lk.additional_kv ? h('button', { class: 'sec', onclick: () => download('GET', C(`/vat/${per}/kv.xml?kind=D`)) }, tx(`Dodatočný KV .xml (${lk.additional_kv})`)) : null;
  const addSV = lk.additional_sv ? h('button', { class: 'sec', onclick: () => download('GET', C(`/vat/${per}/sv.xml?kind=D`)) }, tx(`Dodatočný SV .xml (${lk.additional_sv})`)) : null;
  const diffBox = (lk.diff.length || addKV || addSV) ? h('div', { class: 'warnbox' },
    lk.diff.length ? [h('b', {}, tx(`Priznanie sa líši od stavu pri uzavretí ${dsk((lk.closed_at || '').slice(0, 10))}: `)),
      lk.diff.map(x => tx(`r. ${x.row.replace('r', '')}: ${fmt(x.filed)} -> ${fmt(x.now)}`)).join('; '), lk.closed ? '' : tx(' - rozdiel patrí do dodatočného priznania.')]
      : h('b', {}, 'Kontrolný alebo súhrnný výkaz sa líši od podaného stavu (priznanie nie): '),
    lk.additional && !lk.closed && lk.diff.length ? (() => { const td = new Date().toISOString().slice(0, 10), fd = h('input', { type: 'date', value: td, max: td, style: 'width:140px' }), st = h('input', { value: String(lk.additional.r36).replace('.', ','), style: 'width:90px;text-align:right', title: 'Riadok 37: suma na vysporiadanie so štátnym rozpočtom. Spravidla sa rovná riadku 36; iná je napríklad vtedy, keď pôvodný nadmerný odpočet nebol vrátený.' });
      return h('div', { class: 'bar', style: 'margin-top:6px' }, h('b', {}, 'Dodatočné priznanie: '), tx(`r. 36 (rozdiel) ${fmt(lk.additional.r36)}`), h('label', {}, 'r. 37 ', st), h('label', {}, 'deň zistenia ', fd),
        h('button', { class: 'sec', onclick: () => { let s; try { s = money(st.value); } catch (e) { st.focus(); return toast(e.message, true); } if (!fd.value) return toast('Zadaj deň zistenia a sumu do riadku 37', true); download('GET', C(`/vat/${per}/dph.xml`) + `?kind=D&found=${fd.value}&settle=${s}`); } }, 'Dodatočné DP DPH .xml'),
        addKV, addSV,
        lk.additional_kv == null ? h('span', { class: 'tag w', title: 'Stav uložený pri uzavretí nemá jednotlivé riadky kontrolného a súhrnného výkazu (obdobie uzavrela staršia verzia programu). Dodatočný KV a SV zostav vo formulári finančnej správy.' }, 'KV a SV ručne') : null,
        h('span', { class: 'hint' }, 'Priznanie: riadky 01 až 35 sú v plnej správnej výške a nahrádzajú posledné priznanie; lehota je do konca mesiaca nasledujúceho po zistení (§ 16 daňového poriadku). Kontrolný výkaz: len opravované riadky, pôvodný s kódom opravy 1 a správny s kódom 2. Súhrnný výkaz: len zmenené údaje, zaniknutý údaj s hodnotou 0. Po podaní obdobie znova uzavri.')); })()
      : h('div', { class: 'bar', style: 'margin-top:6px' }, addKV, addSV, (addKV || addSV) ? h('span', { class: 'hint' }, 'Dodatočný výkaz nesie len opravované riadky oproti poslednému podanému stavu. Po podaní obdobie otvor a znova uzavri, aby sa uložil nový stav.') : null)) : null;
  const q = per.includes('Q') ? per : `${per.slice(0, 4)}-Q${Math.floor((+per.slice(5, 7) - 1) / 3) + 1}`;
  const R = v.dph.rows, rows = Object.keys(R).filter(k => R[k]).map(k => ({ k, label: v.dph.labels[k] || '', v: R[k], n: (v.dph.detail[k] || []).length }));
  const x = (form, p, t) => h('a', { href: `/api/v1${C(`/vat/${p}/${form}.xml`)}`, style: 'margin-right:12px' }, t);
  const det = h('div');
  const kvT = (name, arr) => arr.length ? [h('h3', {}, `KV ${name} (${arr.length})`), table([{ k: 'ic_dph', t: 'IČ DPH' }, { k: 'partner', t: 'Partner' }, { k: 'f', t: 'Faktúra' }, { k: 'den', t: 'Dátum', f: r => dsk(r.den) }, { k: 'z', t: 'Základ', num: 1 }, { k: 'd', t: 'Daň', num: 1 }, { k: 's', t: '%', num: 1, f: r => r.s }], arr, { onRow: r => openDoc(r.doc_id) })] : null;
  const warns = [...v.dph.warnings, ...v.kv.warnings, ...v.sv.warnings, ...v.oss.warnings];
  // Pod exportmi a súhrnom sú tri záložky: prepínajú sa bez nového načítania, počet záznamov je v názve, tlač berie všetky
  const kvN = Object.values(v.kv.sections).reduce((n, x) => n + x.length, 0), DP = {};
  const DT = [['priznanie', tr('Priznanie')], ['kv', tx(`Kontrolný výkaz (${kvN})`)], ['sv', tx(`Súhrnný výkaz (${v.sv.records.length}) a OSS (${v.oss.rows.length})`)]];
  const dtab = DT.some(t => t[0] === S.tab.dph) ? S.tab.dph : 'priznanie';
  const dshow = k => { S.tab.dph = k; Object.entries(DP).forEach(([n, el]) => { el.hidden = n !== k; }); dseg.querySelectorAll('button').forEach(b => b.classList.toggle('on', b.dataset.tab === k)); };
  const dseg = h('div', { class: 'bar', id: 'dph-tabs' }, h('span', { class: 'seg' }, DT.map(([k, t]) => h('button', { 'data-tab': k, onclick: () => dshow(k) }, t))));
  main(h('div', { class: 'bar' }, h('h2', { style: 'margin:0' }, 'DPH'), h('label', {}, 'obdobie', quarterly ? [h('select', { onchange: e => { S.vatPeriod = `${per.slice(0, 4)}-Q${e.target.value}`; vDPH(); } }, [1, 2, 3, 4].map(n => h('option', { value: n, selected: per.endsWith('Q' + n) }, tx(`${['I', 'II', 'III', 'IV'][n - 1]}. štvrťrok`)))), h('input', { type: 'number', value: per.slice(0, 4), style: 'width:70px', onchange: e => { S.vatPeriod = `${e.target.value}-Q${per.slice(-1)}`; vDPH(); } })]
      : h('input', { type: 'month', value: per, onchange: e => { S.vatPeriod = e.target.value; vDPH(); } })),
    h('button', { class: 'sec', onclick: () => vRefund() }, 'Vrátenie DPH z EÚ'),
    v.dph.payment ? [payFromSel(vDPH), h('a', { href: `/api/v1${C(`/vat/${per}/payment.xml${payFromQ('?')}`)}`, style: 'margin-right:12px' }, 'Príkaz na úhradu SEPA .xml'), h('a', { href: `/api/v1${C(`/vat/${per}/payment.pdf`)}`, target: '_blank', style: 'margin-right:12px' }, 'Úhrada PDF s QR')] : null,
      h('a', { href: `/api/v1${C(`/vat/${per}/records.pdf`)}`, target: '_blank', style: 'margin-right:12px', title: 'Záznamy podľa § 70 zákona o DPH: doklady obdobia po oddieloch s rekapituláciou na riadky priznania - pre klienta a na uchovanie' }, 'Záznamy DPH PDF'), x('dph', per, 'DP DPH .xml'), x('kv', per, 'KV .xml'), x('sv', per, 'SV .xml'), x('oss', q, `OSS ${q} .xml`)),
    // neschválené doklady obdobia: kým sa neschvália, čísla nižšie ani XML ich neobsahujú
    v.pending.length ? h('div', { class: 'warnbox' }, tx(`Obdobie má ${v.pending.length} neschválených dokladov (${v.pending.slice(0, 8).map(d => d.number).join(', ')}${v.pending.length > 8 ? ', ...' : ''}) - priznanie, KV a SV ich zatiaľ neobsahujú. `),
      h('span', { class: 'link', onclick: () => { S.dokF = 'inbox,proposed'; go('doklady'); } }, 'Otvoriť doklady na spracovanie')) : null,
    warns.map(w => h('div', { class: 'warnbox' }, w)), lockBox, diffBox, ckBox,
    h('div', { class: 'card kpi' }, h('div', {}, h('b', {}, fmt(R.r17)), h('span', {}, 'daň celkom (r. 17)')), h('div', {}, h('b', {}, fmt(v.dph.deduction)), h('span', {}, 'odpočet celkom')),
      h('div', {}, h('b', {}, fmt(Math.abs(v.dph.result))), h('span', {}, v.dph.result >= 0 ? 'vlastná daňová povinnosť (r. 32)' : 'nadmerný odpočet (r. 33)')), h('div', {}, h('b', {}, dsk(v.dph.due)), h('span', {}, 'lehota / splatnosť'))),
    dseg,
    DP.priznanie = h('div', { class: 'grid2 dpane' }, h('div', {}, h('h3', { style: 'margin-top:0' }, 'Daňové priznanie - vyplnené riadky (klik = z čoho)'),
      table([{ k: 'k', t: 'Riadok', f: r => r.k.replace('r', '') }, { k: 'label', t: 'Obsah', raw: 1 }, { k: 'v', t: 'Suma', num: 1 }], rows, { onRow: r => { det.innerHTML = ''; det.append(h('h3', {}, tx(`Riadok ${r.k.replace('r', '')}`)), table([{ k: 'doc', t: 'Doklad' }, { k: 'partner', t: 'Partner' }, { k: 'code', t: 'Kód' }, { k: 'amount', t: 'Suma', num: 1 }], v.dph.detail[r.k] || [])); } }), det),
      h('div', {}, h('h3', { style: 'margin-top:0' }, 'Mail klientovi - údaje na úhradu'), h('div', { class: 'hint' }, tx(`Predmet: ${v.mail.subject}`) + (v.mail.to ? tx(`, komu: ${v.mail.to}`) : ' (e-mail firmy doplň v Nastaveniach)')), h('pre', {}, v.mail.body),
        h('a', { href: `mailto:${encodeURIComponent(v.mail.to)}?subject=${encodeURIComponent(v.mail.subject)}&body=${encodeURIComponent(v.mail.body)}`, style: 'margin-right:12px' }, 'Otvoriť v pošte'),
        h('button', { class: 'sec', onclick: () => navigator.clipboard.writeText(v.mail.body).then(() => toast('Skopírované')) }, 'Kopírovať'))),
    DP.kv = h('div', { class: 'dpane' }, kvN ? [
      v.kv.sections.D1.length ? h('p', { class: 'hint' }, `KV D1 (eKasa): suma obratov ${fmt(v.kv.d1_total.suma_obratov)}, základ ${fmt(v.kv.d1_total.z)}, daň ${fmt(v.kv.d1_total.d)}, znížené sadzby základ ${fmt(v.kv.d1_total.zzn)}, daň ${fmt(v.kv.d1_total.dzn)}`) : null,
      ['A1', 'A2', 'B1', 'B2', 'B3', 'C1', 'C2', 'D1', 'D2'].map(s => kvT(s, v.kv.sections[s]))] : h('div', { class: 'empty' }, 'Kontrolný výkaz je za toto obdobie prázdny.')),
    DP.sv = h('div', { class: 'grid2 dpane' }, h('div', {},
        h('h3', { style: 'margin-top:0' }, `Súhrnný výkaz (${v.sv.records.length})`), table([{ k: 'stat', t: 'Štát' }, { k: 'id', t: 'IČ DPH' }, { k: 'kod', t: 'Kód' }, { k: 'hodnota', t: 'Hodnota', num: 1 }], v.sv.records)),
      h('div', {},
        h('h3', { style: 'margin-top:0' }, tx(`OSS ${q} - spolu ${fmt(v.oss.total)}`)), table([{ k: 'country', t: 'Štát' }, { k: 'rate', t: 'Sadzba', num: 1, f: r => r.rate + ' %' }, { k: 'base', t: 'Základ', num: 1 }, { k: 'vat', t: 'Daň', num: 1 }], v.oss.rows))));
  dshow(dtab);
}

/* ------------------------------------------------------------------ vrátenie DPH z iných členských štátov */
async function vRefund() {
  const y = S.refY = S.refY || S.L.company.year;
  const r = await api('GET', C('/vat-refund?year=' + y));
  const go = async (m, path, body) => { await api(m, C(path), body); await vRefund(); };
  const state = x => x.skipped ? 'neuplatnené (v nákladoch)' : x.claim_id ? ((r.claims.find(c => c.id === x.claim_id) || {}).code || 'v žiadosti') : 'voľné';
  main(h('div', { class: 'bar' }, h('h2', { style: 'margin:0;flex:1' }, 'Vrátenie DPH z iných členských štátov'),
      h('label', {}, 'rok', h('input', { type: 'number', value: y, style: 'width:70px', onchange: e => { S.refY = +e.target.value; vRefund(); } })), h('button', { class: 'sec', 'data-key': 'esc', onclick: () => vDPH() }, 'Späť na DPH')),
    h('p', { class: 'hint' }, `Zahraničná DPH sa pri nákupe účtuje do nákladov riadkom s kódom REF (v ručnom doklade: základ, kód REF a suma DPH). Nárok sa účtuje najneskôr ku dňu závierky 378/648 na účet ${r.receivable}, vrátená suma 221/378, rozdiel 548/378 alebo 378/648 (usmernenie MF SR MF/014716/2006-721). Žiadosť sa podáva cez portál Finančnej správy do ${dsk(r.deadline)} (§ 55f ods. 1 zákona o DPH).`),
    r.warnings.map(w => h('div', { class: 'warnbox' }, w)),
    r.claims.length ? [h('h3', {}, 'Žiadosti'), table([{ k: 'code', t: 'Žiadosť' }, { k: 'country', t: 'Štát' }, { k: 'status_label', t: 'Stav', f: c => h('span', { class: 'tag ' + (c.status === 'refunded' ? 'ok' : c.status === 'rejected' ? 'bad' : 'w') }, c.status_label) },
      { k: 'claimed', t: 'Nárok', num: 1 }, { k: 'refunded', t: 'Vrátené', num: 1, f: c => c.refunded != null ? fmt(c.refunded) : '' }, { k: 'date_created', t: 'Zaúčtovaná', f: c => dsk(c.date_created) }, { k: 'date_filed', t: 'Podaná', f: c => dsk(c.date_filed) }, { k: 'date_closed', t: 'Uzavretá', f: c => dsk(c.date_closed) },
      { k: 'doc', t: 'Doklad', f: c => c.doc_id ? h('span', { class: 'link', onclick: () => openDoc(c.doc_id) }, c.doc) : '' },
      { k: 'a', t: '', f: c => { if (['refunded', 'rejected'].includes(c.status)) return ''; const amt = h('input', { placeholder: 'vrátená suma', style: 'width:100px;text-align:right' });
        return h('span', {}, c.status === 'prepared' ? [h('button', { class: 'sec', onclick: () => go('POST', `/vat-refund/claims/${c.id}/status`, { status: 'filed' }) }, 'Podaná'), ' ', h('button', { class: 'danger', onclick: () => confirm('Zrušiť žiadosť a zápis 378/648?') && go('DELETE', `/vat-refund/claims/${c.id}`) }, 'Zrušiť'), ' '] : null,
          amt, h('button', { class: 'sec', onclick: () => go('POST', `/vat-refund/claims/${c.id}/status`, { status: 'refunded', amount: num(amt.value) }) }, 'Vrátené'), ' ',
          h('button', { class: 'danger', onclick: () => confirm('Žiadosť bola zamietnutá? Celý nárok sa odúčtuje 548/378.') && go('POST', `/vat-refund/claims/${c.id}/status`, { status: 'rejected' }) }, 'Zamietnutá')); } }], r.claims)] : null,
    r.countries.length ? r.countries.map(c => [h('div', { class: 'bar', style: 'margin-top:16px' }, h('h3', { style: 'margin:0;flex:1' }, tx(`${c.country}: zahraničná DPH ${fmt(c.vat)}, v žiadostiach ${fmt(c.claimed)}, voľné ${fmt(c.open)}`) + (c.skipped ? tx(`, neuplatnené ${fmt(c.skipped)}`) : '')),
        c.open > 0 ? h('button', { onclick: () => go('POST', '/vat-refund/claims', { country: c.country, year: y }) }, `Zaúčtovať nárok ${fmt(c.open)} (378/648)`) : null),
      table([{ k: 'date', t: 'Dátum', f: x => dsk(x.date) }, { k: 'doc', t: 'Doklad', f: x => h('span', { class: 'link', onclick: () => openDoc(x.doc_id) }, x.doc) }, { k: 'partner', t: 'Dodávateľ' }, { k: 'ic_dph', t: 'IČ DPH' }, { k: 'invoice', t: 'Faktúra' },
        { k: 'base', t: 'Základ', num: 1 }, { k: 'vat', t: 'DPH', num: 1 }, { k: 's', t: 'Stav', f: state },
        { k: 'a', t: '', f: x => (x.claim_id || 0) > 0 ? '' : h('span', { class: 'link', onclick: () => go('POST', '/vat-refund/skip', { entry_ids: [x.entry_id], on: !x.skipped, year: y }) }, x.skipped ? 'vrátiť medzi voľné' : 'neuplatniť') }], c.rows)])
      : h('p', {}, `V roku ${y} nie je žiadny riadok s kódom REF.`));
}

/* ------------------------------------------------------------------ závierka, DPPO, priebežný výsledok */
async function vZavierka() {
  const dkey = `${S.cid}/${S.L.company.year}`;
  if (S.dppoKey !== dkey) { S.dppoKey = dkey; S.dppoIn = (await api('POST', C('/reports/dppo'), { stored: true })).inputs || {}; }      // vstupy kalkulácie uložené pri firme a roku
  const inp = S.dppoIn = S.dppoIn || {};
  const form = S.uzForm = S.uzForm || S.L.company.uz_form || 'MUJ';
  const fxo = await api('GET', C('/fx/open'));
  const FX = {};
  const [uz, tax, it0, cen, yc, kr] = await Promise.all([api('GET', C('/reports/statements?form=' + form)), api('POST', C('/reports/dppo'), inp), api('GET', C('/reports/interim')), api('GET', C('/reports/centers')), api('GET', C('/year-close')), api('GET', C('/client-report?lang=' + LANG))]);
  const it = kr.items.length && kr.interim ? kr.interim : it0;      // výhľad s doplnkami účtovníka zo správy pre klienta, ak nejaké sú
  const yr = S.L.company.year, prev = uz.prev;
  const st = (rows, labels, pr) => table([{ k: 'r', t: 'R.' }, { k: 'l', t: 'Položka', raw: 1 }, { k: 'v', t: String(yr), num: 1, f: r => fmt0(r.v) }, ...(pr ? [{ k: 'p', t: String(yr - 1), num: 1, f: r => r.p ? fmt0(r.p) : '' }] : [])],
    Object.keys(labels).filter(k => rows[k] || (pr && pr[k])).map(k => ({ r: k.replace('r', ''), l: labels[k], v: rows[k] || 0, p: pr ? pr[k] : 0 })), { rowClass: r => /^[A-Z]\.[IVX]+\.\d/.test(r.l) ? 'lvl' : /SPOLU|^VH|spolu/.test(r.l) ? 'sum' : '' });
  // Úč POD: riadky a texty z oficiálnej šablóny; zobrazujú sa len riadky s hodnotou
  const pod = (vals, lab, pr, assets) => table([{ k: 'm', t: 'Ozn.' }, { k: 'l', t: 'Položka', raw: 1 }, { k: 'n', t: 'R.' },
      ...(assets ? [{ k: 'b', t: 'Brutto', num: 1, f: r => fmt0(r.b) }, { k: 'k', t: 'Korekcia', num: 1, f: r => r.k ? fmt0(r.k) : '' }] : []), { k: 'v', t: assets ? 'Netto' : String(yr), num: 1, f: r => fmt0(r.v) },
      ...(pr ? [{ k: 'p', t: String(yr - 1), num: 1, f: r => r.p ? fmt0(r.p) : '' }] : [])],
    Object.keys(vals).map(n => { const v = vals[n], pv = pr ? pr[n] : null; return { n, m: lab[n].mark, l: lab[n].text, sum: lab[n].sum, b: assets ? v[0] : 0, k: assets ? v[1] : 0, v: assets ? v[2] : v, p: pv ? (assets ? pv[2] : pv) : 0 }; })
      .filter(r => r.v || r.b || r.p), { rowClass: r => r.sum ? 'sum' : '' });
  const di = (k, t, auto) => h('label', {}, t, h('input', { value: inp[k] ?? '', placeholder: auto != null ? fmt(auto) : '', title: 'Prázdne = hodnota z evidencie alebo denníka', style: 'width:110px', onchange: e => { inp[k] = e.target.value.trim() === '' ? null : num(e.target.value); vZavierka(); } }));
  const base = ['r100', 'r200', 'r300', 'r400', 'r410', 'r500', 'r550', 'r560', 'r600', 'r710', 'r800', 'r810', 'r830', 'r1050', 'r1010', 'r1100', 'r1101'];
  const dr = Object.keys(tax.rows).sort((a, b) => +a.slice(1) - +b.slice(1)).filter(k => tax.rows[k] || base.includes(k)).map(k => [k, tax.labels[k] || k]);
  const uo = S.uzOpt = S.uzOpt || {}, uq = () => new URLSearchParams({ form, typ: uo.typ || 'riadna', zostavena: uo.zostavena || '', schvalena: uo.schvalena || '', poznamky: uo.poznamky || '1' }).toString();
  const dx = S.dppoOpt = S.dppoOpt || {}, iq = () => 'inputs=' + encodeURIComponent(JSON.stringify({ ...inp, datum: dx.datum || '', pocet_priloh: dx.priloh || '' }));
  const rowSel = it => { const side = it.pp ? 'pp' : 'op'; return h('select', { style: 'max-width:300px' + (it.row_auto ? ';color:#a15c00' : ''), title: it.row_auto ? 'Návrh programu - výberom riadok potvrdíš' : 'Riadok priznania', onchange: async e => { await api('PATCH', C('/entries/' + it.id), { dppo_row: e.target.value }); vZavierka(); } },
    tax.row_codes.filter(r => r.side === side).map(r => h('option', { value: r.code, selected: r.code === it.row }, `${r.code.startsWith('A') ? tx('tab. A r. ') + r.code.slice(1) : 'r. ' + r.code} - ${r.text}`))); };
  const noteIn = it => h('input', { value: it.dppo_note || '', placeholder: '§, poznámka', style: 'width:150px', onchange: async e => { await api('PATCH', C('/entries/' + it.id), { dppo_note: e.target.value.trim() }); toast('Uložené'); } });
  const M = {}, T = {};
  const L = {}, lossAdd = async () => { await api('POST', C('/tax-losses'), { year: +L.y.value, amount: num(L.a.value), used_prior: num(L.u.value), note: L.n.value }, false, { seen: seenOf((tax.losses || []).find(l => l.year === +L.y.value), ['amount', 'used_prior']), reload: vZavierka }); vZavierka(); };
  const lossEdit = l => { L.y.value = l.year; L.a.value = l.amount; L.u.value = l.used_prior || ''; L.n.value = l.note || ''; L.u.focus(); };
  const X = {};
  // Karty: priebežný výsledok / výkazy / daň z príjmov / uzávierka roka v poradí, v akom sa robia; karta je v adrese
  const ZT = [['vysledok', 'Priebežný výsledok'], ['vykazy', 'Výkazy'], ['poznamky', 'Poznámky'], ['dan', 'Daň z príjmov'], ['uzavierka', 'Uzávierka roka']], ztab = ZT.some(t => t[0] === S.tab.zavierka) ? S.tab.zavierka : 'vysledok';
  // Poznámky: krátke poznámky pre mikro a malú účtovnú jednotku; ručne sa dopĺňa počet zamestnancov, pokračovanie v činnosti a voliteľné texty
  const yck = ztab === 'uzavierka' ? await api('GET', C('/year-close/checks')) : null;
  const nt = ztab === 'poznamky' ? await api('GET', C(`/notes?year=${yr}&form=${form}`)) : null, NA = {};
  const notesPart = () => {
    const first = ['employees', 'employees_prev', 'going_concern', 'gc_text', 'activity', 'prev_approved', 'legal_reason', 'group'];
    const fld = f => { const v = nt.answers[f.key];
      if (f.type === 'bool') return h('label', { class: 'chk w-full' }, NA[f.key] = h('input', { type: 'checkbox', checked: v !== false }), f.label);
      if (f.type === 'num') return h('label', { class: 'w-l' }, f.label, NA[f.key] = h('input', { value: String(v ?? '').replace('.', ','), style: 'text-align:right', inputmode: 'decimal' }));
      if (f.type === 'date') return h('label', { style: 'width:100%' }, f.label, NA[f.key] = dateIn(v || ''));
      return h('label', { class: 'w-full' }, f.label, NA[f.key] = h('textarea', { rows: 2 }, document.createTextNode(v || ''))); };
    const collect = () => Object.fromEntries(nt.fields.map(f => [f.key, f.type === 'bool' ? NA[f.key].checked : f.type === 'date' ? NA[f.key].iso : NA[f.key].value]));
    const saveN = async open => { const r = await api('PUT', C('/notes'), { year: yr, form, answers: collect() }, false, { ver: nt.ver, reload: vZavierka });
      if (open && r.missing.length) toast(tx('Do poznámok treba doplniť: ') + r.missing.map(x => tr(x)).join(', '), true);
      else { toast('Poznámky uložené'); if (open) window.open(withYear('/api/v1' + C(`/export/notes.pdf?year=${yr}&form=${form}`))); }
      vZavierka(); };
    const rest = nt.fields.filter(f => !first.includes(f.key));
    return h('div', { class: 'grid2' },
      h('div', {}, h('div', { class: 'card' }, h('h3', {}, 'Údaje, ktoré sa dopĺňajú ručne'),
        h('form', { class: 'f', onsubmit: e => e.preventDefault() }, nt.fields.filter(f => first.includes(f.key)).map(fld),
          h('details', { style: 'flex:1 1 100%', open: rest.some(f => nt.answers[f.key]) }, h('summary', { style: 'cursor:pointer;color:var(--acc)' }, 'Ďalšie body poznámok - vyplň len to, čo sa firmy týka'),
            h('div', { style: 'display:flex;flex-wrap:wrap;gap:8px 12px;margin-top:8px' }, rest.map(fld)))),
        h('div', { class: 'bar foot' }, h('button', { 'data-key': 'post', onclick: () => saveN(false) }, 'Uložiť'), h('button', { class: 'sec', onclick: () => saveN(true) }, 'Uložiť a otvoriť PDF'),
          h('span', { class: 'hint' }, 'Texty sa v ďalšom roku predvyplnia z tohto roka.')))),
      h('div', {}, h('h3', { style: 'margin-top:0' }, document.createTextNode(nt.label)),
        nt.missing.length ? h('div', { class: 'warnbox' }, tx('Do poznámok treba doplniť: ') + nt.missing.map(x => tr(x)).join(', ')) : null,
        h('div', { class: 'card' }, nt.sections.map(s => [h('h3', {}, document.createTextNode(`${s.art}  ${s.title}`)), s.items.map(i => h('p', { style: 'margin:4px 0' }, document.createTextNode((i.no ? i.no + ' ' : '') + i.text)))]),
          h('p', { class: 'hint' }, document.createTextNode(nt.closing))),
        h('p', { class: 'hint' }, 'Poznámky uvádzajú len body, pre ktoré má firma obsahovú náplň: názov a sídlo, počet zamestnancov, pokračovanie v činnosti, oceňovanie toho, čo firma naozaj má, odpisový plán z evidencie majetku, záväzky nad päť rokov a budúce nájomné zo zmlúv. Znenie je slovenské aj v anglickej verzii programu.')));
  };
  const PART = {
    poznamky: notesPart,
    vysledok: () => [
    h('div', { class: 'grid2' },
      h('div', {}, h('h3', { style: 'margin-top:0' }, 'Priebežný výsledok a odhad dane'), h('div', { class: 'card kpi' }, h('div', {}, h('b', {}, fmt0(it.vh)), h('span', {}, tx(`VH doteraz (do ${dsk(it.last_posted)})`))), h('div', {}, h('b', {}, fmt0(it.proj_vh)), h('span', {}, 'výhľad na celý rok')),
          h('div', {}, h('b', {}, fmt0(it.odhad_dane)), h('span', {}, tx(`odhad dane (${it.sadzba} %)`))), h('div', {}, h('b', {}, fmt0(it.known_future_costs)), h('span', {}, 'známe budúce náklady zo zmlúv'))),
        kr.items.length && kr.interim ? h('p', { class: 'hint', id: 'krep-added' }, tx(`Vo výhľade sú doplnky účtovníka zo správy pre klienta: výnosy ${fmt(it.extra_revenue)}, náklady ${fmt(it.extra_cost)}.`)) : null,
        h('pre', {}, it.mail), h('button', { class: 'sec', onclick: () => navigator.clipboard.writeText(it.mail).then(() => toast('Skopírované')) }, 'Kopírovať text mailu')),
      h('div', {}, h('h3', { style: 'margin-top:0' }, 'Strediská a zákazky'), table([{ k: 'code', t: 'Kód' }, { k: 'name', t: 'Názov' }, { k: 'vynosy', t: 'Výnosy', num: 1 }, { k: 'naklady', t: 'Náklady', num: 1 }, { k: 'vh', t: 'VH', num: 1 }], cen))), reportCard(kr, vZavierka), compareCard()],
    vykazy: () => [
    h('h3', {}, form === 'POD' ? 'Účtovná závierka - Úč POD' : 'Účtovná závierka - Úč MÚJ'),
    h('div', { class: 'card' }, h('div', { class: 'bar' },
      h('label', {}, 'závierka', h('select', { onchange: e => { uo.typ = e.target.value; } }, [['riadna', 'riadna'], ['mimoriadna', 'mimoriadna'], ['priebezna', 'priebežná']].map(([v, t]) => h('option', { value: v, selected: (uo.typ || 'riadna') === v }, t)))),
      h('label', {}, 'zostavená dňa', dateIn(uo.zostavena, d => { uo.zostavena = d; })),
      h('label', {}, 'schválená dňa', dateIn(uo.schvalena, d => { uo.schvalena = d; })),
      h('label', {}, h('input', { type: 'checkbox', checked: uo.poznamky !== '0', onchange: e => { uo.poznamky = e.target.checked ? '1' : '0'; } }), 'poznámky priložené'),
      h('button', { onclick: () => download('GET', C('/export/uz.xml?' + uq())) }, 'XML pre finančnú správu'),
      h('button', { class: 'sec', onclick: () => download('GET', C('/export/uz.pdf?' + uq())) }, 'PDF'),
      h('button', { class: 'sec', onclick: () => download('GET', C('/export/statements.xlsx?form=' + form)) }, 'XLSX')),
      h('p', { class: 'hint' }, `XML je podľa schémy finančnej správy (${form === 'POD' ? 'UZPOD' : 'UZMUJ'}) na načítanie do formulára účtovnej závierky; SK NACE, sídlo a zápis v registri sa berú z Nastavení. PDF je vyplnené tlačivo finančnej správy. Nevyplnený dátum zostavenia dostane v XML dnešný deň, v PDF ostane prázdny.`)),
    uz.diff ? h('div', { class: 'warnbox' }, `Súvaha nesedí o ${uz.diff} EUR - skontrolovať účty na opačnej strane a nezaradené účty.`) : null,
    (uz.warnings || []).map(w => h('div', { class: 'warnbox' }, w)),
    (uz.notes || []).map(n => h('p', { class: 'hint' }, n)),
    (uz.wrong_side || []).length ? h('div', { class: 'warnbox' }, tx('Účty so zostatkom na opačnej strane (do výkazu nevstúpili): ') + uz.wrong_side.map(x => `${x[0]} (${fmt(x[1])})`).join(', ')) : null,
    uz.unknown_accounts.length ? h('div', { class: 'warnbox' }, tx('Účty bez priradenia do výkazu: ') + uz.unknown_accounts.map(x => x[0]).join(', ')) : null,
    form === 'POD'
      ? [h('div', { class: 'grid2' }, h('div', {}, h('h3', { style: 'margin-top:0' }, 'Súvaha - strana aktív'), pod(uz.aktiva, uz.labels.A, prev && prev.aktiva, true)),
          h('div', {}, h('h3', { style: 'margin-top:0' }, 'Súvaha - strana pasív'), pod(uz.pasiva, uz.labels.P, prev && prev.pasiva))),
        h('h3', {}, 'Výkaz ziskov a strát'), pod(uz.vzas, uz.labels.V, prev && prev.vzas)]
      : h('div', { class: 'grid2' }, h('div', {}, h('h3', { style: 'margin-top:0' }, 'Súvaha (Úč MÚJ 1-01)'), st(uz.suvaha, uz.labels.suvaha, prev && prev.suvaha)), h('div', {}, h('h3', { style: 'margin-top:0' }, 'Výkaz ziskov a strát (Úč MÚJ 2-01)'), st(uz.vzas, uz.labels.vzas, prev && prev.vzas)))],
    dan: () => h('div', { class: 'grid2' },
      h('div', {}, h('h3', { style: 'margin-top:0' }, 'Kalkulácia DPPO'),
        h('div', { class: 'bar' }, di('strata_odpocet', 'odpočet straty', tax.loss_auto), di('preddavky', 'preddavky', tax.preddavky_dennik), di('r710', 'zápočet zahr. dane', tax.zahranicna_dan_dennik), di('zahr_prijmy', 'príjmy zo zahraničia (tab. E)', null), inp.zahr_prijmy != null ? di('zahr_dan', 'daň zaplatená v zahraničí', tax.zahranicna_dan_dennik) : null, di('r920', 'zápočet min. dane', tax.min_tax_cap ? Math.min(tax.min_tax_cap, tax.min_tax.reduce((a, m) => a + m.available, 0)) : null),
          h('label', { title: `Zdaniteľné príjmy do ${fmt0(tax.mikro_limit)} EUR; neplatí pri kontrolovaných transakciách závislých osôb, konkurze, likvidácii, splátkovom kalendári a kratšom období, napríklad v roku vzniku (§ 2 písm. w)` }, h('input', { type: 'checkbox', checked: tax.mikro, onchange: e => { inp.mikro = e.target.checked; vZavierka(); } }), 'mikrodaňovník'),
          tax.mikro_blocked ? h('span', { class: 'hint', style: 'margin-left:6px' }, tr('nie je predvolený: v tabuľke I je kontrolovaná transakcia závislých osôb (§ 2 písm. w) bod 1)')) : null,
          h('label', {}, h('input', { type: 'checkbox', checked: tax.no_min, onchange: e => { inp.bez_minimalnej_dane = e.target.checked; vZavierka(); } }), 'bez minimálnej dane (§ 46b ods. 7)')),
        table([{ k: 2, t: 'R.', f: r => r[0].slice(1) }, { k: 0, t: 'Položka', f: r => document.createTextNode(r[1]) }, { k: 1, t: 'EUR', num: 1, f: r => r[0] === 'r550' ? tax.rows[r[0]] + ' %' : fmt(tax.rows[r[0]]) }], dr, { rowClass: r => ['r400', 'r1050', 'r1100', 'r1101'].includes(r[0]) ? 'sum' : '' }),
        h('div', { class: 'bar', style: 'margin-top:8px' }, h('label', {}, 'dátum vyhlásenia', dateIn(dx.datum, d => { dx.datum = d; })), h('label', {}, 'počet príloh', h('input', { value: dx.priloh || '', style: 'width:50px', onchange: e => { dx.priloh = e.target.value.trim(); } })),
          h('button', { onclick: () => download('GET', C('/export/dppo.xml?' + iq())) }, 'DPPO XML pre eDane'), h('button', { class: 'sec', onclick: () => download('GET', C('/export/dppo-form.pdf?' + iq())) }, 'Tlačivo PDF'), h('button', { class: 'sec', onclick: () => download('GET', C('/export/dppo.pdf?' + iq())) }, 'Prehľad PDF'),
          h('span', { class: 'hint' }, tx(tax.form === 2026 ? 'XML a PDF sú vo vzore tlačiva 2026 (DPPOv26, MF/014309/2026-721).' : 'XML je vo vzore tlačiva 2025 (DPPOv25).') + (yr > 2026 ? ` Pre rok ${yr} over, či finančná správa nevydala nový vzor.` : ''))),
        tax.period.od.slice(5) !== '01-01' ? h('p', { class: 'hint' }, tx(`Prvé zdaňovacie obdobie sa začína dňom vzniku ${dsk(tax.period.od)}.`) + (tax.no_min ? ' ' + tx('Minimálna daň sa za rok vzniku neplatí (§ 46b ods. 7 písm. a); neplatí to pre právneho nástupcu.') : '')) : null,
        tax.form === 2026 ? h('p', { class: 'hint' }, 'Pred podaním načítaj XML do aplikácie eDane a spusti kontrolu. Schéma vzoru 2026 je z formulárového servera finančnej správy; v zozname schém pre tvorcov softvéru k 26. 12. 2026 ešte nebola.') : null,
        h('div', { class: 'bar', style: 'margin-top:8px' }, h('label', {}, 'predĺženie lehoty do', X.d = dateIn(`${yr + 1}-06-30`)), h('label', {}, X.f = h('input', { type: 'checkbox', onchange: e => { X.d.iso = `${yr + 1}-${e.target.checked ? '09' : '06'}-30`; } }), 'príjmy zo zahraničia'),
          h('button', { class: 'sec', onclick: () => download('GET', C(`/export/ozn493.xml?lehota=${X.d.iso}&zahranicie=${X.f.checked ? 1 : 0}`)) }, 'Oznámenie o predĺžení lehoty XML')),
        h('p', { class: 'hint' }, tx(`Preddavky sa berú z účtu ${tax.accounts.preddavky} a daň zaplatená v zahraničí z účtu ${tax.accounts.zahranicna_dan} (obraty roka); zápočet treba posúdiť podľa § 45 a zmluvy o zamedzení dvojitého zdanenia. `) + (tax.manual.length ? tx('Ručne prepísané: ') + tax.manual.join(', ') + '. ' : '') + tx(`Zaúčtovanie: ${tax.zauctovanie.md} / ${tax.zauctovanie.d} ${fmt(tax.zauctovanie.amount)}. Sadzby: `), tax.sources.filter(Boolean).map(s => [h('a', { href: s.source, target: '_blank' }, s.key), ' ']), ' (platnosť overiť pri každej novele).'),
        tax.items.length ? [h('h3', {}, 'Položky upravujúce základ dane'), h('div', { class: 'scroll-x' }, table([{ k: 'date', t: 'Dátum', f: r => dsk(r.date) }, { k: 'doc', t: 'Doklad' }, { k: 'text', t: 'Text' }, { k: 'pp', t: 'PP', num: 1 }, { k: 'op', t: 'OP', num: 1 }, { k: 'row', t: 'Riadok priznania', f: rowSel }, { k: 'dppo_note', t: 'Poznámka', f: noteIn }], tax.items)),
          h('p', { class: 'hint' }, 'Riadok priznania sa dá zadať aj v denníku (stĺpec R. DP). Oranžový je návrh programu podľa účtu; kým ho nepotvrdíš, počíta sa s ním.')] : null),
      h('div', {}, h('h3', { style: 'margin-top:0' }, 'Evidencia daňových strát (§ 30)'),
        h('p', { class: 'hint' }, tx(`Stratu možno odpočítať najviac v piatich bezprostredne nasledujúcich obdobiach, od najstaršej. Limit odpočtu v roku ${yr}: ${fmt(tax.loss_limit)} ${tax.mikro ? tx('(mikrodaňovník - do výšky základu dane)') : tx('na každú stratu samostatne (50 % základu dane), spolu najviac do základu dane')}.`) + (tax.loss_current ? ` Rok ${yr} končí daňovou stratou ${fmt(tax.loss_current)}.` : '')),
        tax.losses.length ? table([{ k: 'year', t: 'Rok straty' }, { k: 'amount', t: 'Strata', num: 1 }, { k: 'used_before', t: 'Uplatnené skôr', num: 1, f: l => h('span', { class: 'link', title: 'Upraviť stratu alebo už uplatnenú časť', onclick: () => lossEdit(l) }, fmt(l.used_before)) }, { k: 'available', t: tx(`K dispozícii ${yr}`), num: 1 }, { k: 'used_now', t: tx(`Odpočet ${yr}`), num: 1 }, { k: 'last_year', t: 'Posledný rok', f: l => l.expired ? h('span', { class: 'tag bad' }, tx(`${l.last_year} - prepadla`)) : l.last_year },
          { k: 'x', t: '', f: l => h('span', { class: 'link', title: 'Zmazať stratu z evidencie', onclick: async () => { if (confirm(`Zmazať stratu roka ${l.year} z evidencie?`)) { await api('DELETE', C('/tax-losses/' + l.year), undefined, false, { seen: seenOf(l, ['amount', 'used_prior']), reload: vZavierka }); vZavierka(); } } }, '×') }], tax.losses) : h('p', {}, 'V evidencii nie je žiadna strata.'),
        h('div', { class: 'bar', style: 'margin-top:8px' }, L.y = h('input', { placeholder: 'rok', style: 'width:60px' }), L.a = h('input', { placeholder: 'strata spolu', style: 'width:100px;text-align:right' }), L.u = h('input', { placeholder: 'z toho už uplatnené', title: 'Časť straty odpočítaná v priznaniach pred zápisom do tejto evidencie', style: 'width:140px;text-align:right' }), L.n = h('input', { placeholder: 'poznámka', style: 'width:160px' }), h('button', { class: 'sec', 'data-key': 'post', onclick: lossAdd }, 'Uložiť stratu minulých rokov')),
        h('p', { class: 'hint' }, 'Do tabuľky D priznania ide celá strata, odpočet v tomto roku a zostatok po odpočítaní všetkého, čo sa už uplatnilo. Klik na sumu v stĺpci Uplatnené skôr načíta riadok na úpravu.'),
        tax.tabE ? [h('h3', {}, 'Zápočet dane zaplatenej v zahraničí (tabuľka E)'), table([{ k: 'r', t: 'R.' }, { k: 't', t: 'Údaj' }, { k: 'v', t: 'Suma', num: 1 }],
          [['1', 'Základ dane z r. 400', tax.tabE.r01], ['2', 'Príjmy podliehajúce zdaneniu v zahraničí', tax.tabE.r02], ['3', 'Pomer r. 2 k r. 1 v %', tax.tabE.r03], ['4', 'Najviac možno započítať (r. 700 × r. 3)', tax.tabE.r04], ['8', 'Daň zaplatená v zahraničí', tax.tabE.r08], ['10', 'Daň uznaná na zápočet (na r. 710)', tax.tabE.r10]].map(([r, t, v]) => ({ r, t, v })))] : null,
        tax.form === 2026 ? [h('h3', {}, 'Zdaniteľné príjmy (tabuľka L)'),
          table([{ k: 't', t: 'Údaj' }, { k: 'v', t: 'Suma', num: 1 }, { k: 'r', t: 'R. priznania' }], [{ t: 'Zaúčtované výnosy', v: tax.vynosy, r: '' }, ...tax.tabL.map(x => ({ t: document.createTextNode(x.text), v: x.amount, r: x.row })), { t: 'Úhrn zdaniteľných príjmov (r. 560)', v: tax.prijmy, r: '' }]),
          h('p', { class: 'hint' }, 'Podľa tejto sumy sa určuje sadzba dane, minimálna daň a mikrodaňovník. Odpočítateľné položky na výnosových účtoch (napríklad dividendy) sa odpočítajú samy.'),
          h('div', { class: 'bar' }, di('uprava_prijmov', 'iná úprava príjmov (+/-)', null), h('label', {}, 'popis úpravy', h('input', { value: inp.uprava_prijmov_text || '', style: 'width:200px', onchange: e => { inp.uprava_prijmov_text = e.target.value.trim(); vZavierka(); } })))] : null,
        h('h3', {}, 'Transakcie závislých osôb (tabuľka I)'),
        h('p', { class: 'hint' }, tax.form === 2026 ? 'Sem patria významné transakcie s konateľom, spoločníkom a prepojenými firmami (§ 17 ods. 5: nad 10 000 EUR, úver alebo pôžička nad 50 000 EUR). Vplyv na základ dane: výnos kladne, náklad záporne. Kód štátu je trojmiestne číslo z číselníka tlačiva (Slovensko 703, Česko 203). Pri úvere a pôžičke sa zapisuje najvyššia suma počas roka a stav ku koncu.' : 'Riadky sa zapisujú ručne. Vplyv na r. 100: výnos kladne, náklad záporne. Kód štátu je trojmiestne číslo z číselníka tlačiva (Slovensko 703, Česko 203). Keď je tu aspoň jeden riadok, v priznaní sa označí prepojenie so závislými osobami.'),
        tax.form === 2026 ? h('label', { class: 'chk', style: 'display:block;margin:6px 0' }, h('input', { type: 'checkbox', id: 'small-kt', checked: tax.mensie_transakcie, onchange: e => { inp.mensie_transakcie = e.target.checked; vZavierka(); } }), ' firma mala len menšie transakcie so závislými osobami (napríklad malá pôžička od spoločníka)') : null,
        tax.tabI.length ? table([{ k: 'kind', t: 'Druh', f: r => `${r.kind} - ${r.kind_name}` }, { k: 'amount', t: tax.form === 2026 ? 'Vplyv na základ / najvyšší úver' : 'Vplyv na r. 100', num: 1 }, tax.form === 2026 ? { k: 'closing', t: 'Stav úveru', num: 1, f: r => r.loan ? fmt(r.closing) : '' } : null, { k: 'name', t: 'Závislá osoba', f: r => h('span', { class: 'link', title: 'Upraviť', onclick: () => { T.id = r.id; T.k.value = r.kind; T.a.value = r.amount; T.n.value = r.name; T.c.value = r.country || ''; if (T.z) { T.z.value = r.closing ?? ''; T.g.checked = !!r.agg; T.p.checked = !!r.perm_est; } T.a.focus(); } }, r.name) }, { k: 'country', t: 'Štát' },
          { k: 'x', t: '', f: r => h('span', { class: 'link', title: 'Zmazať riadok', onclick: async () => { await api('DELETE', C('/related-tx/' + r.id), undefined, false, { seen: seenOf(r, ['kind', 'amount', 'name', 'country']), reload: vZavierka }); vZavierka(); } }, '×') }].filter(Boolean), tax.tabI) : null,
        h('div', { class: 'bar', style: 'margin-top:8px' }, T.k = h('select', { style: 'width:230px' }, Object.entries(S.L.related_kinds || {}).sort().map(([k, v]) => h('option', { value: k }, `${k} - ${tr(v)}`))),
          T.a = h('input', { placeholder: tax.form === 2026 ? 'suma' : 'vplyv na r. 100', style: 'width:120px;text-align:right' }), tax.form === 2026 ? T.z = h('input', { placeholder: 'stav úveru k 31.12.', title: 'Len pri úvere a pôžičke', style: 'width:120px;text-align:right' }) : null, T.n = h('input', { placeholder: 'názov závislej osoby', style: 'width:200px' }), T.c = h('input', { placeholder: 'kód štátu', value: '703', style: 'width:70px' }), tax.form === 2026 ? [h('label', {}, T.g = h('input', { type: 'checkbox' }), 'skupina transakcií'), h('label', { title: 'Vzťah medzi zriaďovateľom a stálou prevádzkarňou (§ 2 písm. r)' }, T.p = h('input', { type: 'checkbox' }), 'stála prevádzkareň')] : null,
          h('button', { class: 'sec', 'data-key': 'post', onclick: async () => { await api('POST', C('/related-tx'), { id: T.id, kind: T.k.value, amount: num(T.a.value), name: T.n.value, country: T.c.value.trim(), ...(T.z ? { closing: num(T.z.value), agg: T.g.checked, perm_est: T.p.checked } : {}) }, false, T.id ? { seen: seenOf((tax.tabI || []).find(r => r.id === T.id), ['kind', 'amount', 'name', 'country']), reload: vZavierka } : undefined); toast('Uložené'); vZavierka(); } }, 'Uložiť riadok')),
        h('h3', {}, 'Evidencia minimálnej dane (§ 46b ods. 5, tabuľka K)'),
        h('p', { class: 'hint' }, tx(`Kladný rozdiel medzi minimálnou daňou a daňou sa dá započítať v troch bezprostredne nasledujúcich obdobiach, len na časť dane nad minimálnou daňou (v roku ${yr}: ${fmt(tax.min_tax_cap)}), od najstaršieho.`) + (tax.min_tax_current ? ` Rok ${yr} tvorí nový rozdiel ${fmt(tax.min_tax_current)}.` : '')),
        tax.min_tax.length ? table([{ k: 'year', t: 'Obdobie' }, { k: 'amount', t: 'Kladný rozdiel', num: 1 }, { k: 'used_before', t: 'Započítané skôr', num: 1, f: m => h('span', { class: 'link', title: 'Upraviť', onclick: () => { M.y.value = m.year; M.a.value = m.amount; M.u.value = m.used_prior || ''; M.a.focus(); } }, fmt(m.used_before)) },
          { k: 'available', t: tx(`K dispozícii ${yr}`), num: 1 }, { k: 'used_now', t: tx(`Zápočet ${yr}`), num: 1 }, { k: 'last_year', t: 'Posledný rok', f: m => m.expired ? h('span', { class: 'tag bad' }, tx(`${m.last_year} - prepadol`)) : m.last_year },
          { k: 'x', t: '', f: m => h('span', { class: 'link', title: 'Zmazať z evidencie', onclick: async () => { if (confirm(`Zmazať rozdiel roka ${m.year} z evidencie?`)) { await api('DELETE', C('/min-tax/' + m.year), undefined, false, { seen: seenOf(m, ['amount', 'used_prior']), reload: vZavierka }); vZavierka(); } } }, '×') }], tax.min_tax) : h('p', {}, 'V evidencii nie je žiadny rozdiel.'),
        h('div', { class: 'bar', style: 'margin-top:8px' }, M.y = h('input', { placeholder: 'rok', style: 'width:60px' }), M.a = h('input', { placeholder: 'kladný rozdiel', style: 'width:110px;text-align:right' }), M.u = h('input', { placeholder: 'z toho už započítané', style: 'width:140px;text-align:right' }),
          h('button', { class: 'sec', 'data-key': 'post', onclick: async () => { await api('POST', C('/min-tax'), { year: +M.y.value, amount: num(M.a.value), used_prior: num(M.u.value) }, false, { seen: seenOf((tax.min_tax || []).find(m => m.year === +M.y.value), ['amount', 'used_prior']), reload: vZavierka }); toast('Uložené'); vZavierka(); } }, 'Uložiť rozdiel')),
        h('div', { class: 'bar', style: 'margin-top:8px' }, h('button', { onclick: async () => { const r = await api('POST', C('/reports/dppo/record'), inp); toast([r.loss_recorded ? tx(`strata ${fmt(r.loss_recorded)}`) : `odpočet straty ${fmt(r.loss_used)}`, r.min_tax_recorded ? `nový rozdiel minimálnej dane ${fmt(r.min_tax_recorded)}` : `zápočet minimálnej dane ${fmt(r.min_tax_used)}`].join(', ')); vZavierka(); } }, `Zapísať rok ${yr} do evidencie`),
          h('span', { class: 'hint' }, 'Zapíše stratu roka a čerpanie starších strát, nový rozdiel minimálnej dane a jeho zápočet podľa kalkulácie; dá sa zopakovať.')))),
    uzavierka: () => [h('div', { class: 'card' },
        h('h3', {}, `Cudzia mena: precenenie k ${dsk(fxo.date)}`),
        h('p', { class: 'hint' }, 'Otvorené pohľadávky a záväzky v cudzej mene a zostatky devízových účtov sa ku dňu závierky prepočítajú kurzom ECB z toho dňa (§ 24 ods. 2 písm. b) zákona o účtovníctve), rozdiel ide na 563 alebo 663. Počas roka sa suma v mene prepočíta kurzom z predchádzajúceho dňa a pri úhrade sa kurzový rozdiel doúčtuje sám. Kurzy sa sťahujú z ECB; ručne zadaný kurz má prednosť.'),
        fxo.rows.length ? table([{ k: 'account', t: 'Účet', cls: 'acct' }, { k: 'ref', t: 'VS' }, { k: 'partner', t: 'Partner' }, { k: 'open_fc', t: 'V mene', num: 1, f: r => `${fmt(r.open_fc)} ${r.currency}` }, { k: 'open_eur', t: 'V účtovníctve EUR', num: 1 },
          { k: 'rate', t: 'Kurz', num: 1, f: r => r.rate ? `${r.rate} (${dsk(r.rate_date)})` : h('span', { class: 'tag bad' }, 'chýba') }, { k: 'new_eur', t: 'Po precenení', num: 1 }, { k: 'diff', t: 'Rozdiel', num: 1 }], fxo.rows) : h('p', {}, 'Žiadne otvorené položky v cudzej mene.'),
        h('div', { class: 'bar', style: 'margin-top:8px' }, fxo.posted ? h('span', { class: 'link', onclick: () => openDoc(fxo.posted.id) }, `precenenie zaúčtované: ${fxo.posted.number}`)
          : fxo.rows.length ? h('button', { onclick: async () => { const r = await api('POST', C('/fx/revalue?date=' + fxo.date)); toast(r.rows ? `Precenenie zaúčtované: zisk ${fmt(r.gain)}, strata ${fmt(r.loss)}` : 'Niet čo preceňovať'); vZavierka(); } }, 'Zaúčtovať precenenie') : null,
          h('span', { class: 'hint' }, 'ručný kurz:'), FX.d = dateIn(fxo.date), FX.c = h('input', { placeholder: 'mena', style: 'width:54px' }), FX.r = h('input', { placeholder: 'za 1 EUR', style: 'width:80px;text-align:right' }),
          h('button', { class: 'sec', 'data-key': 'post', onclick: async () => { await api('POST', '/fx/rates', { date: FX.d.iso, currency: FX.c.value.trim(), rate: num(FX.r.value) }); toast('Kurz uložený'); vZavierka(); } }, 'Uložiť kurz'))),
    // kontrola pred uzavretím roka: chyba uzavretie zastaví, upozornenie treba pozrieť; daň z príjmov sa dá doúčtovať tlačidlom
    reversalCard(yr),
    yc.closed ? null : h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, tx(`Kontrola pred uzavretím roka ${yr} `), h('span', { class: 'tag ' + (yck.ok ? 'ok' : yck.errors ? 'bad' : 'w') }, yck.ok ? 'bez nálezov' : tx(`chyby: ${yck.errors}, na pozretie: ${yck.warnings}`))),
      yck.checks.map(c => h('div', { style: 'margin:4px 0' }, h('span', { class: 'tag ' + (c.level === 'ok' ? 'ok' : c.level === 'err' ? 'bad' : 'w'), style: 'display:inline-block;min-width:74px;text-align:center' }, c.level === 'err' ? 'chyba' : c.level === 'warn' ? 'pozrieť' : 'v poriadku'), ' ', c.text,
        c.code === 'income_tax' && yck.income_tax && canPost() ? [' ', h('button', { class: 'sec', onclick: async () => { const d = await api('POST', C('/year-close/income-tax')); toast(tx(`Daň z príjmov zaúčtovaná: ${d.number}`)); vZavierka(); } }, tx(`Zaúčtovať 591 / 341 ${fmt(yck.income_tax)}`))] : null,
        c.items.length ? h('ul', { style: 'margin:4px 0 4px 96px;padding:0' }, c.items.map(i => h('li', {}, i.doc_id ? h('span', { class: 'link', onclick: () => openDoc(i.doc_id) }, i.label) : i.label)),
          c.count > c.items.length ? h('li', { class: 'hint' }, tx(`a ďalších ${c.count - c.items.length}`)) : null) : null))),
    h('div', { class: 'card' }, h('b', {}, `Ročná uzávierka ${yr}: `), yc.closed ? `uzavretý dokladom ${yc.uz_doc.number}, rok ${yr + 1} otvorený dokladom ${yc.ps_doc ? yc.ps_doc.number : '-'}. ` : `neuzavretý, výsledok hospodárenia ${fmt(yc.result)}${yc.drafts ? tx(`, doklady v návrhu: ${yc.drafts}`) : ''}. `,
      yc.closed ? ((S.L.company.locked_until || '') >= `${yr}-12-31` ? h('span', { class: 'tag' }, tx(`rok ${yr} zamknutý`))
        : h('button', { class: 'sec', onclick: async () => { await api('PATCH', C(''), { locked_until: `${yr}-12-31` }, false, { seen: { locked_until: S.L.company.locked_until || null }, reload: async () => { await loadLookups(); vZavierka(); } }); toast(tx(`Rok ${yr} zamknutý`)); await loadLookups(); vZavierka(); } }, tx(`Zamknúť rok ${yr}`))) : null,
      yc.closed ? h('button', { class: 'danger', onclick: async () => { if (!confirm(`Zrušiť uzávierku roka ${yr}? Uzávierkový doklad a počiatočné stavy ${yr + 1} sa zmažú.`)) return; await api('DELETE', C('/year-close')); toast('Uzávierka zrušená'); vZavierka(); } }, 'Zrušiť uzávierku')
        : h('button', { disabled: !!yck.errors, title: yck.errors ? 'Najprv treba odstrániť chyby z kontroly vyššie' : '', onclick: async () => { if (!confirm(tx(`Uzavrieť účtovné knihy ${yr} a otvoriť rok ${yr + 1}?`) + (yck.warnings ? tx(` Kontrola má upozornenia na pozretie: ${yck.warnings}.`) : ''))) return; const r = await api('POST', C('/year-close')); toast(`Rok ${yr} uzavretý, výsledok hospodárenia ${fmt(r.result)}`); vZavierka(); } }, `Uzavrieť rok ${yr} a otvoriť ${yr + 1}`),
      h('p', { class: 'hint' }, 'Uzávierkové zápisy cez 710 a 702 k 31.12., otvorenie cez 701 k 1.1., výsledok hospodárenia na 431. Daň z príjmov (591/341) treba zaúčtovať predtým. Hlavná kniha a výkazy uzávierkové zápisy nezahŕňajú; nový rok sa prepína v Nastaveniach.'))],
  };
  main(ehead(`Závierka a daň z príjmov ${yr}`, [tabBar('zavierka', ZT, ztab)], [
      h('label', {}, 'výkazy', h('select', { onchange: e => { S.uzForm = e.target.value; vZavierka(); } }, [['MUJ', 'mikro (Úč MÚJ)'], ['POD', 'malá a veľká ÚJ (Úč POD)']].map(([v, t]) => h('option', { value: v, selected: form === v }, t)))),
      h('a', { href: `/api/v1${C('/export/hk.xlsx')}` }, 'Hlavná kniha (.xlsx)')]),
    PART[ztab]());
}

/* ------------------------------------------------------------------ účtový rozvrh */
async function vRozvrh() {
  const f = S.rozvrh = S.rozvrh || { all: false, q: '', cls: '' };
  const rows = await api('GET', C('/accounts?all=' + (f.all ? 1 : 0)));
  const yr = S.L.company.year, pod = (S.L.company.uz_form || 'MUJ') === 'POD' || rows.some(r => r.pod_row);
  const q = f.q.trim().toLowerCase();
  const shown = rows.filter(r => (!f.cls || r.number[0] === f.cls) && (!q || r.number.startsWith(q) || r.name.toLowerCase().includes(q)));
  const save = async (r, patch, redraw) => { await api('PATCH', C('/accounts/' + r.number), patch, false, { seen: Object.fromEntries(Object.keys(patch).map(k => [k, r[k] ?? null])), reload: vRozvrh }); Object.assign(r, patch); toast('Uložené'); await loadLookups(); if (redraw) vRozvrh(); };
  const nameIn = r => h('input', { class: 'cell', value: r.name, style: 'width:100%' + (r.analytic ? '' : ';font-weight:600'), onchange: e => save(r, { name: e.target.value.trim() }) });
  const podSel = r => !r.pod_options.length ? h('span', { class: 'hint' }, r.pod_default) :
    h('select', { style: 'max-width:330px', title: 'Riadok súvahy alebo výkazu ziskov a strát Úč POD', onchange: e => save(r, { pod_row: e.target.value ? +e.target.value : null }) },
      h('option', { value: '', selected: !r.pod_row }, tx(`predvolené: ${r.pod_default}`)),
      r.pod_options.map(o => h('option', { value: o.n, selected: r.pod_row === o.n }, `${o.tab === 'A' ? tx('aktíva') : o.tab === 'P' ? tx('pasíva') : 'VZaS'} r. ${o.n} - ${o.text}`.slice(0, 110))));
  const act = r => r.analytic || r.custom
    ? (r.own_entries || (r.custom && r.entries) ? '' : h('span', { class: 'link', title: 'Zmazať účet bez zápisov', onclick: async () => { if (confirm(tx(`Zmazať účet ${r.number}?`))) { await api('DELETE', C('/accounts/' + r.number), undefined, false, { seen: { name: r.name }, reload: vRozvrh }); await loadLookups(); vRozvrh(); } } }, '×'))
    : (r.entries ? '' : h('label', { title: 'Zaradiť účet osnovy do rozvrhu, aj keď sa naň ešte neúčtovalo' }, h('input', { type: 'checkbox', checked: r.in_chart, onchange: e => save(r, { in_chart: e.target.checked }, true) }), 'v rozvrhu'));
  const N = {}, add = async () => { await api('POST', C('/accounts'), { number: N.n.value.trim(), name: N.t.value.trim() }); toast('Účet pridaný'); await loadLookups(); vRozvrh(); };
  const cols = [{ k: 'number', t: 'Účet', cls: 'acct', f: r => h('span', { style: r.analytic ? 'padding-left:14px' : 'font-weight:600' }, r.number) }, { k: 'name', t: 'Názov', f: nameIn }, { k: 'kind', t: 'Druh' },
    { k: 'ps', t: 'PS', num: 1, f: r => r.ps ? fmt(r.ps) : '' }, { k: 'md', t: 'MD', num: 1, f: r => r.md ? fmt(r.md) : '' }, { k: 'd', t: 'D', num: 1, f: r => r.d ? fmt(r.d) : '' }, { k: 'ks', t: 'KS', num: 1, f: r => r.ks ? fmt(r.ks) : '' },
    { k: 'entries', t: 'Zápisov', num: 1, f: r => r.entries || '' }, ...(pod ? [{ k: 'pod', t: 'Riadok Úč POD', f: podSel }] : []), { k: 'x', t: '', f: act }];
  main(ehead(`Účtový rozvrh ${yr}`, [
      h('label', {}, 'hľadať', h('input', { value: f.q, placeholder: 'číslo alebo názov', style: 'width:160px', onchange: e => { f.q = e.target.value; vRozvrh(); } })),
      h('label', {}, 'trieda', h('select', { onchange: e => { f.cls = e.target.value; vRozvrh(); } }, h('option', { value: '' }, 'všetky'), '01234567'.split('').map(c => h('option', { value: c, selected: f.cls === c }, c)))),
      h('label', {}, h('input', { type: 'checkbox', checked: f.all, onchange: e => { f.all = e.target.checked; vRozvrh(); } }), 'celá osnova')],
      [h('button', { class: 'sec', onclick: () => download('GET', C('/export/chart.xlsx')) }, 'XLSX'), h('button', { class: 'sec', onclick: () => window.print() }, 'Tlačiť')]),
    h('div', { class: 'printonly' }, `${S.L.company.name} - účtový rozvrh na účtovné obdobie ${yr}`),
    h('div', { class: 'bar' }, h('label', {}, 'nový účet', N.n = h('input', { placeholder: '311.100', style: 'width:90px' })), N.t = h('input', { placeholder: 'názov (analytika ho inak zdedí)', style: 'width:300px' }), h('button', { 'data-key': 'post', onclick: add }, 'Pridať'),
      h('span', { class: 'hint' }, `${shown.length} účtov. V rozvrhu je účet, na ktorom sa účtovalo, každá analytika a účet zaradený ručne; analytika vznikne aj sama pri prvom zápise v denníku.`)),
    table(cols, shown, { rowClass: r => r.member ? '' : 'offchart' }),
    pod ? h('p', { class: 'hint' }, 'Riadok Úč POD: bez výberu platí predvolené zaradenie. Riadok na analytike má prednosť pred syntetickým účtom, takže napr. 311.100 voči prepojeným osobám môže ísť do iného riadka ako zvyšok 311.') : null);
}

/* ------------------------------------------------------------------ pásma splatnosti, rozpustenie, porovnanie období */
// Saldokonto k dňu po partneroch a pásmach omeškania s odkazmi na inventúrne súpisy (PDF) účtov danej strany.
async function ageingCard(side, asOf) {
  const a = await api('GET', C(`/reports/ageing?side=${side}&date_to=${asOf}`)), accts = side === 'R' ? ['311', '314', '315', '378'] : ['321', '324', '325', '379'];
  const cols = [{ k: 'partner', t: 'Partner' }, ...a.bands.map(b => ({ k: b.key, t: b.label, num: 1, f: r => r[b.key] ? fmt(r[b.key]) : '' })), { k: 'total', t: 'Spolu', num: 1 }];
  return h('details', { class: 'card', style: 'margin-top:10px', open: S.saldoAge ? true : null, ontoggle: e => { S.saldoAge = e.target.open; } }, h('summary', {}, tx('Pásma splatnosti k ') + dsk(asOf) + ' · ' + fmt(a.total.total)),
    a.rows.length ? table(cols, [...a.rows, { partner: tr('Spolu'), ...a.total, _sum: 1 }]) : h('p', { class: 'hint' }, 'K tomuto dňu nie je žiadna otvorená položka.'),
    h('div', { class: 'bar', style: 'margin-top:8px' }, h('span', {}, 'Inventúrny súpis k tomuto dňu (PDF na podpis):'), accts.map(x => h('a', { href: `/api/v1${C(`/reports/inventory.pdf?account=${x}&date_to=${asOf}`)}`, target: '_blank', style: 'margin-right:10px' }, x))),
    h('p', { class: 'hint' }, 'Položka bez dátumu splatnosti sa počíta do pásma v lehote. Súpis porovná súčet položiek so zostatkom účtu v hlavnej knihe; technické zápisy uzávierky roka sa do saldokonta nepočítajú.'));
}

// Rozpustenie časového rozlíšenia a krátkodobých rezerv z minulého roka k 1. 1. otvoreného roka: náhľad riadkov a založenie návrhu dokladu.
function reversalCard(yr) {
  const box = h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, tx('Rozpustenie časového rozlíšenia a rezerv z roku ') + (yr - 1)));
  api('GET', C('/year-open/reversal')).then(r => {
    if (r.doc) return box.append(h('p', {}, tx('Doklad k 1. 1. je v programe: '), h('span', { class: 'link', onclick: () => openDocIf(r.doc.id) }, r.doc.number), ' ', h('span', { class: 'tag ' + (r.doc.status === 'posted' ? 'ok' : 'w') }, r.doc.status === 'posted' ? 'zaúčtovaný' : 'návrh')));
    if (!r.rows.length) return box.append(h('p', { class: 'hint' }, 'V minulom roku nie je na účtoch 381 až 385 a 323 nič, čo by sa k 1. 1. rozpúšťalo.'));
    box.append(table([{ k: 'md', t: 'MD', cls: 'acct' }, { k: 'd', t: 'D', cls: 'acct' }, { k: 'amount', t: 'Suma', num: 1 }, { k: 'text', t: 'Text' }], r.rows),
      h('div', { class: 'bar', style: 'margin-top:8px' }, canPost() ? h('button', { class: 'sec', onclick: async () => { const d = await api('POST', C('/year-open/reversal')); toast(tx('Návrh dokladu ') + d.number); await vZavierka(); openDocIf(d.id); } }, tx('Založiť návrh dokladu k 1. 1. ') + yr) : null,
        h('span', { class: 'hint' }, 'Každý riadok otáča zostatok dvojice účtov z minulého roka. V návrhu vymaž, čo sa rozpúšťať nemá (náklady budúcich období na viac rokov, nečerpaná rezerva), potom ho schváľ.')));
  }).catch(() => {});
  return box;
}

// Porovnanie dvoch období: náklady a výnosy po syntetických účtoch, rozdiel a zmena v percentách.
/* Správa pre klienta (bod 6, 25. 12. 2026): uvoľnenie výhľadu a odhadu dane na obrazovku klienta, doplnky účtovníka mimo účtovníctva, poznámka,
   PDF na dve strany a jeho odoslanie e-mailom majiteľom firmy alebo na e-mail firmy. Mení a posiela len účtovník a správca; nič nejde samo. */
function reportCard(kr, redraw) {
  const ro = !kr.can_send, items = kr.items.map(x => ({ ...x })), F = {}, KIND = { cost: 'náklad', revenue: 'výnos' };
  const put = async (body, msg) => { await api('PUT', C('/client-report'), body); toast(msg); redraw(); };
  const add = () => { const a = num(F.amount.value), t = F.text.value.trim();
    if (!a) { F.amount.focus(); return toast('Suma doplnku musí byť iná než nula', true); }
    if (!t) { F.text.focus(); return toast('Doplnok potrebuje text - klient ho uvidí v správe', true); }
    put({ items: [...items, { kind: F.kind.value, amount: a, text: t }] }, 'Doplnok pridaný'); };
  const pdf = lang => window.open(withYear(`/api/v1/c/${S.cid}/client/report.pdf?lang=${lang || LANG}`));
  F.rel = h('input', { type: 'checkbox', id: 'krep-rel', checked: kr.released, disabled: ro, onchange: e => put({ released: e.target.checked }, e.target.checked ? 'Výhľad a odhad dane klient odteraz vidí' : 'Výhľad a odhad dane klient nevidí') });
  F.kind = h('select', { id: 'krep-kind' }, Object.entries(KIND).map(([k, t]) => h('option', { value: k }, t)));
  F.amount = h('input', { id: 'krep-amount', style: 'width:110px;text-align:right', inputmode: 'decimal', placeholder: 'suma' });
  F.text = h('input', { id: 'krep-text', style: 'flex:1;min-width:220px', maxlength: 120, placeholder: 'napr. odmeny za december, ešte nezaúčtované', onkeydown: e => { if (e.key === 'Enter') { e.preventDefault(); add(); } } });
  F.note = h('textarea', { id: 'krep-note', rows: 3, style: 'width:100%', maxlength: 1500, disabled: ro, placeholder: 'Čo má klient ešte vedieť alebo urobiť do konca roka - vytlačí sa na druhej strane správy' }, document.createTextNode(kr.note || ''));
  // odoslanie e-mailom: príjemcovia, jazyk, predmet a text, ktoré možno prepísať
  const pick = new Set(kr.recipients.filter(r => r.owner).map(r => r.key)); if (!pick.size && kr.recipients.length) pick.add(kr.recipients[0].key);
  F.lang = h('select', { id: 'krep-lang', onchange: async e => { const d = await api('GET', C('/client-report?lang=' + e.target.value)); F.subject.value = d.subject; F.body.value = d.text; } },
    h('option', { value: 'sk', selected: LANG !== 'en' }, 'slovensky'), h('option', { value: 'en', selected: LANG === 'en' }, 'anglicky'));
  F.subject = h('input', { id: 'krep-subject', style: 'width:100%', maxlength: 200, value: kr.subject });
  F.body = h('textarea', { id: 'krep-body', rows: 11, style: 'width:100%' }, document.createTextNode(kr.text));
  const send = async () => {
    if (!pick.size) return toast('Vyber aspoň jedného príjemcu', true);
    const who = kr.recipients.filter(r => pick.has(r.key)).map(r => r.name).join(', ');
    if (!confirm(tx(`Poslať priebežný výsledok e-mailom? Príjemcovia: ${who}`))) return;
    const r = await api('POST', C('/client-report/send'), { to: [...pick], subject: F.subject.value, text: F.body.value, lang: F.lang.value });
    toast(tx(`Odoslané: ${r.sent}`) + (r.failed.length ? tx(`, neodoslané: ${r.failed.length}`) : ''), !!r.failed.length); redraw();
  };
  const mailBox = h('details', { id: 'krep-mail', class: 'card', style: 'margin:8px 0 0;background:var(--head)' }, h('summary', { style: 'cursor:pointer;font-weight:500' }, 'Poslať klientovi e-mailom'),
    !kr.mail ? h('p', { class: 'hint' }, 'Pošta z programu nie je nastavená. PDF si stiahni a pošli ho klientovi sám.')
      : !kr.mail_clients ? h('p', { class: 'hint', id: 'krep-off' }, 'E-maily klientom sú vypnuté, program klientovi nič nepošle. Zapína ich správca v Nastavenia - Kancelária - E-maily z programu.')
      : !kr.recipients.length ? h('p', { class: 'hint' }, 'Firma nemá majiteľa s e-mailovou adresou ani e-mail v Nastaveniach - nie je komu poslať.')
      : [h('div', { class: 'bar', style: 'margin:8px 0;flex-wrap:wrap' }, h('b', {}, 'Komu:'), kr.recipients.map(r => h('label', { class: 'chk' }, h('input', { type: 'checkbox', 'data-to': r.key, checked: pick.has(r.key), onchange: e => { e.target.checked ? pick.add(r.key) : pick.delete(r.key); } }),
            h('span', {}, document.createTextNode(`${r.name} (${r.email})`)), r.owner ? null : h('span', { class: 'hint', style: 'margin-left:4px' }, 'e-mail firmy'))),
          h('span', { style: 'flex:1' }), h('label', {}, 'jazyk správy ', F.lang)),
        h('label', { style: 'display:block' }, 'Predmet', F.subject), h('label', { style: 'display:block;margin-top:6px' }, 'Text', F.body),
        h('div', { class: 'bar', style: 'margin-top:8px' }, h('button', { id: 'krep-go', onclick: send }, 'Odoslať e-mail s PDF'), h('button', { class: 'sec', onclick: () => pdf(F.lang.value) }, 'Náhľad PDF'),
          h('span', { class: 'hint' }, 'Príloha je PDF na dve strany. Odpoveď klienta príde na tvoju adresu. Odoslanie ostane v histórii firmy.'))]);
  return h('div', { class: 'card', id: 'krep' }, h('h3', { style: 'margin-top:0' }, 'Správa pre klienta'),
    h('p', { class: 'hint' }, 'Klient vidí na svojom prehľade čísla doteraz. Výhľad do konca roka a odhad dane uvidí na obrazovke a v PDF až po uvoľnení - z rozpracovaného účtovníctva by zavádzali.'),
    h('label', { class: 'chk', style: 'display:flex;gap:6px;align-items:center;font-weight:500' }, F.rel, tx(`Výhľad a odhad dane za rok ${kr.year} ukázať klientovi`)),
    kr.updated_by ? h('div', { class: 'hint', id: 'krep-by' }, tx('Naposledy upravil: '), document.createTextNode(`${kr.updated_by}, ${dsk((kr.updated_at || '').slice(0, 10))}`)) : null,
    h('h4', { style: 'margin:12px 0 4px' }, 'Čo v účtovníctve ešte nie je'),
    items.length ? h('div', { id: 'krep-items' }, table([{ k: 'kind', t: 'Druh', f: r => KIND[r.kind] }, { k: 'text', t: 'Text', f: r => document.createTextNode(r.text) }, { k: 'amount', t: 'Suma', num: 1 },
      { k: 'x', t: '', f: r => ro ? '' : h('button', { class: 'sec', title: 'Odobrať doplnok', onclick: () => put({ items: items.filter(x => x !== r) }, 'Doplnok odobratý') }, '×') }], items)) : h('p', { class: 'hint' }, 'Žiadne doplnky: výhľad ide len zo zaúčtovaných dokladov.'),
    ro ? null : h('div', { class: 'bar', style: 'margin-top:6px;flex-wrap:wrap' }, F.kind, F.amount, F.text, h('button', { class: 'sec', id: 'krep-add', onclick: add }, 'Pridať doplnok')),
    h('p', { class: 'hint' }, 'Doplnok sa pripočíta k výhľadu a k odhadu dane a v správe má vlastný riadok. Do účtovníctva sa nezapisuje.'),
    h('h4', { style: 'margin:12px 0 4px' }, 'Poznámka pre klienta'), F.note,
    h('div', { class: 'bar', style: 'margin-top:8px;flex-wrap:wrap' }, ro ? null : h('button', { class: 'sec', id: 'krep-save', onclick: () => put({ note: F.note.value }, 'Poznámka uložená') }, 'Uložiť poznámku'),
      kr.ready ? h('button', { class: 'sec', id: 'krep-pdf', onclick: () => pdf() }, 'PDF pre klienta') : h('span', { class: 'hint' }, tx(`V roku ${kr.year} zatiaľ nie sú zaúčtované výnosy ani náklady - správu nie je z čoho pripraviť.`))),
    kr.ready && !ro ? mailBox : null,
    kr.sent.length ? h('div', { id: 'krep-sent', style: 'margin-top:8px' }, h('b', {}, 'Odoslané'), kr.sent.map(x => h('div', { class: 'hint' }, document.createTextNode(`${krTs(x.ts)} ${x.actor}: ${(x.to || []).join(', ')}`)))) : null);
}
const krTs = x => { const d = x ? new Date(String(x).replace(' ', 'T') + 'Z') : null, p2 = n => String(n).padStart(2, '0'); return !d || isNaN(d) ? (x || '') : `${p2(d.getDate())}.${p2(d.getMonth() + 1)}.${d.getFullYear()} ${p2(d.getHours())}:${p2(d.getMinutes())}`; };

/* Prácnosť firiem (Nastavenia - Kancelária, len správca; app/activity.py): za zvolený mesiac doklady zaúčtované v mesiaci
   podľa druhu, riadky denníka, uzavreté obdobia DPH a - kde je to zapnuté - minúty práce podľa používateľa. Čas počíta server z požiadaviek, ktoré
   dostáva; prehliadač o práci neoznamuje nič. Zapína sa po kanceláriách a len keď sú vyžadované podmienky používania s odsekom Čas práce na firme. */
function workloadCard(w, redraw) {
  if (!w) return null;
  const hm = m => m ? `${Math.floor(m / 60)}:${String(m % 60).padStart(2, '0')}` : '', login = S.me && S.me.mode === 'login', can = login && w.terms.ok;
  const flip = async (o, e) => {
    if (e.target.checked && !confirm(tx(`Zapnúť meranie času pre kanceláriu ${o.office}?`) + ' ' + tr('Počítajú sa minúty prihlásených ľudí kancelárie po firmách a mesiacoch, ako to opisujú podmienky používania v odseku Čas práce na firme.'))) { e.target.checked = false; return; }
    try { await api('PUT', '/workload', { office: o.office, on: e.target.checked }); toast(e.target.checked ? 'Meranie času je zapnuté' : 'Meranie času je vypnuté'); } catch (x) { /* chybu servera už ukázal api() */ }
    redraw(); };
  const offices = w.offices.length ? h('div', { id: 'work-offices', class: 'bar', style: 'flex-wrap:wrap;gap:6px 18px' }, h('b', {}, 'Merať čas pre kanceláriu:'),
    w.offices.map(o => { const box = h('span', { style: 'display:flex;gap:6px;align-items:center', 'data-office': o.office });
      const show = () => { box.innerHTML = ''; box.append(h('label', { class: 'chk', style: 'display:flex;gap:6px;align-items:center' },
          h('input', { type: 'checkbox', checked: o.on, disabled: !(can || o.on) || !login, onchange: e => flip(o, e) }), document.createTextNode(o.office), h('span', { class: 'hint' }, '(' + tx(`firiem: ${o.companies}`) + (o.on && o.since ? ', ' + tx(`meria sa od ${dsk(o.since)}`) : '') + ')')),
        h('button', { class: 'sec', style: 'padding:1px 8px', title: 'Nový názov alebo iný tvar názvu kancelárie pri všetkých jej firmách naraz.', onclick: edit }, 'Premenovať')); };
      const edit = () => { const inp = h('input', { value: o.office, style: 'width:230px', 'aria-label': 'nový názov kancelárie' });
        const go = async () => { const to = inp.value.trim(); if (!to || to === o.office) return show();
          let r; try { r = await api('PUT', '/offices', { from: o.office, to }); } catch (x) { return; }
          toast(tx(`Kancelária premenovaná pri ${r.changed} firmách`)); redraw(); };
        inp.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); go(); } else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); show(); } };
        box.innerHTML = ''; box.append(inp, h('button', { onclick: go }, 'Uložiť názov'), h('button', { class: 'sec', onclick: show }, 'Zrušiť')); inp.focus(); inp.select(); };
      show(); return box; }))
    : h('p', { class: 'hint', id: 'work-offices' }, 'Čas sa meria po účtovných kanceláriách. Žiadna firma zatiaľ nemá vyplnené pole Účtovná kancelária (Nastavenia - Firma).');
  const stop = !login ? 'V režime jedného používateľa sa čas nemeria.' : !w.terms.ok ? w.terms.reason : null;
  const cols = [{ k: 'name', t: 'Firma', f: r => document.createTextNode(r.name) }, { k: 'office', t: 'Kancelária', f: r => document.createTextNode(r.office) }, { k: 'minutes', t: 'Čas spolu', num: 1, f: r => hm(r.minutes) },
    ...w.users.map(u => ({ k: 'u' + u.id, t: document.createTextNode(u.id ? u.name : tr(u.name)), num: 1, f: r => hm(r.by_user[u.id] || 0) })),       // mená ľudí sa neprekladajú
    ...w.groups.map(g => ({ k: g.key, t: g.label, num: 1, f: r => r.docs[g.key] ? String(r.docs[g.key]) : '' })),
    { k: 'docs_total', t: 'Doklady spolu', num: 1, f: r => String(r.docs_total || '') }, { k: 'entries', t: 'Riadky denníka', num: 1, f: r => r.entries ? r.entries.toLocaleString('sk-SK') : '' },
    { k: 'vat', t: 'Obdobia DPH', num: 1, f: r => String(r.vat || '') }, { k: 'min_per_doc', t: 'Minút na doklad', num: 1, f: r => r.min_per_doc != null ? String(r.min_per_doc).replace('.', ',') : '' }];
  const t = w.total, foot = cols.map(c => c.k === 'name' ? tr('Spolu') : c.k === 'minutes' ? hm(t.minutes) : /^u\d+$/.test(c.k) ? hm(t.by_user[c.k.slice(1)] || 0) : w.groups.some(g => g.key === c.k) ? String(w.rows.reduce((n, r) => n + (r.docs[c.k] || 0), 0) || '')
    : c.k === 'docs_total' ? String(t.docs_total || '') : c.k === 'entries' ? (t.entries || 0).toLocaleString('sk-SK') : c.k === 'vat' ? String(t.vat || '') : '');
  const tb = w.rows.length ? table(cols, w.rows, {}) : null;
  if (tb) tb.querySelector('tbody').append(h('tr', { class: 'sum' }, foot.map((x, i) => h('td', { class: i > 1 ? 'num' : '' }, document.createTextNode(x)))));
  const who = h('select', { id: 'work-user' }, w.people.map(u => h('option', { value: u.id }, document.createTextNode(u.name))));
  return h('div', { class: 'card', id: 'workload' }, h('h3', { style: 'margin-top:0' }, 'Prácnosť firiem'),
    h('div', { class: 'bar' }, h('label', {}, 'mesiac', h('select', { id: 'work-month', onchange: e => { S.workMonth = e.target.value; redraw(); } }, w.months.map(m => h('option', { value: m, selected: m === w.month }, `${m.slice(5)}/${m.slice(0, 4)}`)))),
      h('span', { class: 'sp', style: 'flex:1' }), h('button', { class: 'sec', id: 'work-csv', onclick: () => download('GET', '/workload.csv?month=' + w.month) }, 'Stiahnuť CSV')),
    h('p', { class: 'hint' }, 'Objem práce (doklady zaúčtované v mesiaci, riadky denníka, uzavreté obdobia DPH) je z údajov programu a je tu vždy. Čas práce sa meria len pre kancelárie, kde je to zapnuté: program si pri prihlásenom účtovníkovi počíta minúty z požiadaviek, ktoré pri práci dostáva, a medzera dlhšia než 10 minút sa nepočíta. Ukladajú sa len minúty za používateľa, firmu a mesiac - žiadny deň ani hodina; klávesy, myš ani obrazovku program nesleduje. Klientov sa meranie netýka. Práca mimo programu (pošta, telefón, portál finančnej správy) v čase nie je.',
      ' ', tx(`Minúty sa mažú po ${w.keep_months} mesiacoch a spolu s firmou.`)),
    offices, stop ? h('div', { class: 'warnbox', id: 'work-stop' }, stop, w.offices.some(o => o.on) && login ? [' ', h('b', {}, 'Kým to tak je, nepočíta sa ani zapnutým kanceláriám.')] : null) : null,
    tb ? h('div', { style: 'overflow-x:auto' }, tb) : h('div', { class: 'empty' }, tx(`V mesiaci ${w.month.slice(5)}/${w.month.slice(0, 4)} nie je žiadna práca ani nameraný čas.`)),
    w.people.length ? h('div', { class: 'bar', id: 'work-export', style: 'margin-top:10px' }, h('label', {}, 'Údaje jedného používateľa (na jeho žiadosť)', who),
      h('button', { class: 'sec', id: 'work-user-csv', onclick: () => download('GET', `/workload/user/${who.value}.csv`) }, 'Stiahnuť jeho minúty (CSV)')) : null);
}

function compareCard() {
  const yr = S.L.company.year, today = new Date().toISOString().slice(0, 10), end = today.slice(0, 4) === String(yr) ? today : `${yr}-12-31`;
  const P = S.cmp = S.cmp || { a_from: `${yr}-01-01`, a_to: end, b_from: `${yr - 1}-01-01`, b_to: `${yr - 1}${end.slice(4)}` };
  const out = h('div', {}), F = {}, di = k => (F[k] = dateIn(P[k]));
  const run = async () => { Object.keys(F).forEach(k => { P[k] = F[k].iso; }); const r = await api('GET', C(`/reports/compare?a_from=${P.a_from}&a_to=${P.a_to}&b_from=${P.b_from}&b_to=${P.b_to}`));
    const pct = x => x.pct == null ? '' : (x.pct > 0 ? '+' : '') + String(x.pct).replace('.', ',') + ' %', sum = (t, s) => ({ account: '', name: tr(t), a: s.a, b: s.b, diff: s.diff, pct: Math.abs(s.b) >= 0.005 ? Math.round((s.a - s.b) / Math.abs(s.b) * 1000) / 10 : null, _sum: 1 });
    const cols = [{ k: 'account', t: 'Účet', cls: 'acct' }, { k: 'name', t: 'Názov', f: x => x._sum ? h('b', {}, x.name) : x.name }, { k: 'a', t: tx('Obdobie A'), num: 1 }, { k: 'b', t: tx('Obdobie B'), num: 1 }, { k: 'diff', t: 'Rozdiel', num: 1 }, { k: 'pct', t: 'Zmena', num: 1, f: pct }];
    const part = k => r.rows.filter(x => x.kind === k);
    out.innerHTML = ''; out.append(table(cols, [...part('revenue'), sum('Výnosy spolu', r.summary.revenue), ...part('cost'), sum('Náklady spolu', r.summary.cost), sum('Výsledok hospodárenia', r.summary.result)])); };
  const card = h('details', { class: 'card', style: 'margin-top:12px', ontoggle: e => { if (e.target.open && !out.childNodes.length) run(); } }, h('summary', {}, 'Porovnanie období'),
    h('div', { class: 'bar' }, h('label', {}, tx('obdobie A od'), di('a_from')), h('label', {}, 'do', di('a_to')), h('label', {}, tx('obdobie B od'), di('b_from')), h('label', {}, 'do', di('b_to')), h('button', { class: 'sec', onclick: run }, 'Porovnať')),
    out, h('p', { class: 'hint' }, 'Náklady a výnosy zo zaúčtovaných riadkov bez uzávierkových zápisov. Zmena je obdobie A oproti období B.'));
  return card;
}

/* ------------------------------------------------------------------ cestovné náhrady (app/travel.py) */
// Zoznam vyúčtovaní roka a formulár jedného vyúčtovania. Výpočet robí server (/trips/calc), obrazovka ho len kreslí po každej zmene.
async function vCesty(tid, pre) {
  const L = await api('GET', C('/trips')), yr = S.L.company.year, dtsk = v => v ? `${dsk(v.slice(0, 10))} ${v.slice(11, 16)}` : '';
  pre = pre || S.tripPre || null; S.tripPre = null;
  if (tid == null) {
    const st = L.rates.stravne[L.rates.stravne.length - 1], km = L.rates.km[L.rates.km.length - 1];
    const cols = [{ k: 'number', t: 'Číslo', f: r => h('span', { class: 'link' }, r.number) }, { k: 'person', t: 'Osoba' }, { k: 'place', t: 'Miesto a účel', f: r => [r.place, r.purpose].filter(Boolean).join(' - ') },
      { k: 'start', t: 'Začiatok', cls: 'nw', f: r => dtsk(r.start) }, { k: 'end', t: 'Koniec', cls: 'nw', f: r => dtsk(r.end) }, { k: 'total', t: 'Náhrady spolu', num: 1 }, { k: 'to_pay', t: 'Doplatok', num: 1 },
      { k: 'status', t: 'Stav', f: r => h('span', { class: 'tag ' + (r.status === 'posted' ? 'ok' : 'w') }, r.status === 'posted' ? tx('zaúčtované ') + (r.doc_number || '') : 'návrh') },
      pre ? { k: 'x', t: '', f: r => r.status === 'posted' ? '' : h('button', { class: 'sec', onclick: e => { e.stopPropagation(); vCesty(r.id, pre); } }, 'Pridať doklad sem') } : null].filter(Boolean);
    const sum = k => Math.round(L.rows.reduce((a, r) => a + (r[k] || 0), 0) * 100) / 100;
    return main(ehead(tx('Cestovné náhrady ') + yr, [], [h('button', { title: 'Insert', 'data-new': 1, onclick: () => vCesty(0, pre) }, pre ? 'Nové vyúčtovanie s týmto dokladom' : 'Nové vyúčtovanie')]),
      pre ? h('div', { class: 'note' }, h('b', {}, tx('Doklad zo schránky: ')), `${pre.number} - ${pre.text || ''} ${fmt(pre.amount)} EUR. `, 'Pridaj ho do návrhu vyúčtovania nižšie alebo založ nové vyúčtovanie. Doklad potom v schránke ostane ako vybavený bez účtovania.') : null,
      h('p', { class: 'hint' }, tx('Tuzemské stravné od ') + dsk(st.od) + `: ${fmt(st.a)} / ${fmt(st.b)} / ${fmt(st.c)} EUR (${tr(st.zdroj)}). ` + tx('Základná náhrada za km od ') + dsk(km.od) + `: ${String(km.osobne).replace('.', ',')} EUR (${tr(km.zdroj)}). ` + tr('Sumy sú v Nastavenia - Číselníky, parametre cestovne.stravne a cestovne.km; zahraničnú sadzbu stravného zadávaš pri ceste.')),
      L.rows.length ? elist(cols, L.rows, { onRow: r => vCesty(r.id), foot: ['', 'Spolu', '', '', '', sum('total'), sum('to_pay'), '', ...(pre ? [''] : [])] })
        : h('div', { class: 'empty' }, 'V tomto roku zatiaľ nie je žiadne vyúčtovanie pracovnej cesty. Prvé založíš tlačidlom Nové vyúčtovanie alebo klávesom Insert.'));
  }
  const today = new Date().toISOString().slice(0, 10), payer = !!S.L.company.vat_payer;
  const CT = S.tripCountries = S.tripCountries || await api('GET', C('/trip-countries'));
  const t = tid ? await api('GET', C('/trips/' + tid)) : { account: '333', items: [], meals: {}, car: {}, foreign: null, status: 'draft', start: `${today}T08:00`, end: `${today}T16:00`, advance: 0 };
  const ro = t.status === 'posted', F = {}, meals = { ...(t.meals || {}) }, fg = t.foreign || {}, car = t.car || {};
  const items = (t.items || []).map(i => ({ ...i }));
  if (pre && !ro && !items.some(i => i.doc_id === pre.doc_id)) items.push({ text: pre.text || pre.number, amount: pre.amount, doc_id: pre.doc_id });      // doklad zo schránky ako riadok: uloží sa s vyúčtovaním
  const res = h('div', {}), itemsBox = h('tbody');
  const inp = (k, lab, val, o = {}) => h('label', { class: o.cls || '', title: o.title || null }, lab, F[k] = h('input', { type: o.type || 'text', value: val ?? '', disabled: ro || null, style: o.w ? `width:${o.w}px` + (o.num ? ';text-align:right' : '') : (o.num ? 'text-align:right' : ''), placeholder: o.ph || '', oninput: () => later() }));
  const sk = v => v == null || v === '' ? '' : String(v).replace('.', ',');
  const collect = () => ({ person: F.person.value, account: F.account.value, purpose: F.purpose.value, place: F.place.value, start: F.start.value, end: F.end.value, advance: num(F.advance.value), meals,
    foreign: F.fon.checked ? { country: F.country.value, rate: num(F.rate.value), currency: F.currency.value.trim().toUpperCase() || 'EUR', fx: num(F.fx.value) || 1, out: F.out.value || null, back: F.back.value || null,
      pocket_pct: num(F.pocket.value) || 0, legs: [...legsBox.children].map(d => ({ from: d.querySelector('[data-k=from]').value || null, country: d.querySelector('[data-k=country]').value, rate: num(d.querySelector('[data-k=rate]').value),
        currency: d.querySelector('[data-k=currency]').value.trim().toUpperCase() || 'EUR', fx: num(d.querySelector('[data-k=fx]').value) || 1 })).filter(l => l.from && (l.rate || l.country)) } : null,
    extras: (() => { const x = { over_pct: num(F.over_pct.value) || 0, over_amount: num(F.over_amount.value) || 0, over_account: F.over_account.value.trim() || '528' }; if (F.flat.value.trim() !== '') x.flat = num(F.flat.value); return x.over_pct || x.over_amount || x.flat != null || x.over_account !== '528' ? x : null; })(),
    car: num(F.km.value) ? { km: num(F.km.value), cons: num(F.cons.value), price: num(F.price.value), kind: F.kind.value } : null,
    items: [...itemsBox.children].map(tr_ => ({ text: tr_.querySelector('[data-k=text]').value, amount: num(tr_.querySelector('[data-k=amount]').value), doc_id: +tr_.dataset.doc || null,
      vat_code: payer ? tr_.querySelector('[data-k=vat_code]').value.trim().toUpperCase() || null : null })).filter(i => i.amount) });
  const draw = c => {
    const row = (a, b) => h('div', { class: 'tr' }, h('span', {}, a), h('span', {}, b)), multi = Object.keys(c.abroad_by_currency || {}).length > 1;
    res.innerHTML = '';
    res.append(table([{ k: 'date', t: 'Deň', f: r => dsk(r.date) }, { k: 'hours_home', t: 'Hodín v SR', num: 1, f: r => fmt(r.hours_home) }, c.currency && F.fon.checked ? { k: 'hours_abroad', t: 'Hodín v zahraničí', num: 1, f: r => fmt(r.hours_abroad) } : null,
      { k: 'meals', t: 'Bezplatné jedlo', f: r => ['R', 'O', 'V'].map(m => h('label', { class: 'chk', style: 'margin-right:8px', title: { R: 'raňajky: stravné sa kráti o 25 %', O: 'obed: stravné sa kráti o 40 %', V: 'večera: stravné sa kráti o 35 %' }[m] },
        h('input', { type: 'checkbox', disabled: ro || null, checked: (r.meals || '').includes(m), onchange: e => { const cur = new Set((meals[r.date] || '').split('')); e.target.checked ? cur.add(m) : cur.delete(m); meals[r.date] = [...cur].join(''); recalc(); } }), { R: 'raňajky', O: 'obed', V: 'večera' }[m])) },
      { k: 'home', t: 'Stravné tuzemské', num: 1 }, F.fon.checked ? { k: 'abroad', t: tx('Stravné zahraničné ') + (multi ? '' : c.currency), num: 1, f: r => r.abroad ? fmt(r.abroad) + (multi ? ' ' + r.currency : '') : fmt(0) } : null,
      F.fon.checked && c.countries.length > 1 ? { k: 'country', t: 'Krajina dňa', f: r => document.createTextNode(r.country || '') } : null,
      c.pocket ? { k: 'pocket', t: 'Vreckové EUR', num: 1, f: r => r.pocket ? fmt(r.pocket) : '' } : null].filter(Boolean), c.days),
      h('div', { class: 'card', style: 'max-width:420px;margin:10px 0 0 auto' }, row(c.flat != null ? 'Stravné paušálne (§ 34)' : 'Stravné tuzemské', fmt(c.meal_home)), c.flat != null ? h('div', { class: 'hint' }, tx(`Výpočet podľa zákona po dňoch: ${fmt(c.statutory.meal_home + c.statutory.meal_abroad)} EUR`)) : null,
        c.meal_abroad ? row(tx('Stravné zahraničné') + (multi ? ' (' + Object.entries(c.abroad_by_currency).map(([k, v]) => `${fmt(v)} ${k}`).join(' + ') + ')' : c.currency !== 'EUR' ? ` (${fmt(c.meal_abroad_cur)} ${c.currency})` : ''), fmt(c.meal_abroad)) : null,
        c.pocket ? row(tx(`Vreckové ${sk(Math.min(c.pocket_pct, 40))} %`), fmt(c.pocket)) : null, c.over ? row(tx(`Nad rámec zákona (účet ${c.over_account})`), fmt(c.over)) : null,
        c.car.base ? row(tx('Základná náhrada: ') + `${Math.ceil(c.car.km)} km x ${sk(c.car.per_km)}`, fmt(c.car.base)) : null, c.car.fuel ? row('Pohonné látky', fmt(c.car.fuel)) : null, c.other ? row('Ostatné výdavky', fmt(c.other)) : null, c.vat ? row('z toho DPH na odpočet (343)', fmt(c.vat)) : null,
        h('div', { class: 'tr', style: 'font-size:15px;margin-top:4px' }, h('b', {}, 'Náhrady spolu'), h('b', {}, fmt(c.total) + ' EUR')), c.advance ? row('Preddavok', '-' + fmt(c.advance)) : null,
        c.advance ? h('div', { class: 'tr' }, h('b', {}, c.to_pay < 0 ? 'Osoba vráti' : 'Doplatok osobe'), h('b', {}, fmt(Math.abs(c.to_pay)) + ' EUR')) : null),
      c.taxable ? h('div', { class: 'warnbox', style: 'max-width:640px;margin:8px 0 0 auto' }, tx(`Zdaniteľný príjem osoby zo závislej činnosti: ${fmt(c.taxable)} EUR (vreckové a náhrady nad rámec zákona). Patrí do miezd za mesiac výplaty; program ho do miezd neprenáša.`)) : null);
  };
  let timer = null;
  const recalc = async () => { let r; try { r = await fetch('/api/v1' + C('/trips/calc'), { method: 'POST', headers: { 'content-type': 'application/json', ...hdrs(C('')) }, body: JSON.stringify(collect()) }); } catch (e) { return; }
    const j = await r.json(); if (r.ok) draw(j); else { res.innerHTML = ''; res.append(h('div', { class: 'warnbox' }, tr(String(j.detail || '')))); } };
  const later = () => { $('#main')._dirty = true; clearTimeout(timer); timer = setTimeout(recalc, 350); };
  const addItem = i => itemsBox.append(h('tr', { 'data-doc': i.doc_id || '' }, h('td', {}, h('input', { 'data-k': 'text', value: i.text || '', disabled: ro || null, style: 'width:100%', placeholder: 'ubytovanie, cestovný lístok, parkovné', oninput: later })),
    h('td', { style: 'width:120px' }, h('input', { 'data-k': 'amount', value: i.amount ? sk(i.amount) : '', disabled: ro || null, style: 'width:100%;text-align:right', oninput: later })),
    payer ? h('td', { style: 'width:90px' }, h('input', { 'data-k': 'vat_code', value: i.vat_code || '', list: 'dl-vat', disabled: ro || null, style: 'width:100%', oninput: later,
      title: 'Len keď je doklad faktúrou pre odpočet: blok z e-kasy do 400 eur alebo doklad do 100 eur (N5B, N19B, N23B), alebo faktúra s údajmi firmy. Suma riadka je s DPH.' })) : null,
    h('td', { style: 'width:120px' }, i.doc_id ? h('span', { class: 'link', onclick: () => openDocIf(i.doc_id) }, 'doklad') : ''),
    h('td', { style: 'width:22px' }, ro ? '' : h('span', { class: 'link', title: 'Odstrániť riadok (doklad zo schránky sa po uložení vráti na spracovanie)', onclick: e => { e.target.closest('tr').remove(); later(); } }, '×'))));
  const save = async () => { const body = collect(); const r = tid ? await api('PUT', C('/trips/' + tid), body, false, { ver: t.ver, reload: () => vCesty(tid) }) : await api('POST', C('/trips'), body); $('#main')._dirty = false; toast(tx('Uložené ') + r.number); nav(); return r; };
  const fonBox = h('div', { class: 'f', style: 'margin:6px 0' }), legsBox = h('div', { style: 'flex-basis:100%' }), ex = t.extras || {};
  const head = h('form', { class: 'f', style: 'margin:8px 0', onsubmit: e => e.preventDefault() }, inp('person', 'Osoba na ceste', t.person, { cls: 'w-l' }),
    inp('account', 'Účet záväzku', t.account, { w: 70, title: '333 zamestnanec, 365 alebo 379 spoločník a konateľ bez pracovného pomeru' }), inp('place', 'Miesto', t.place), inp('purpose', 'Účel cesty', t.purpose, { cls: 'w-l' }),
    inp('start', 'Začiatok cesty', t.start, { type: 'datetime-local' }), inp('end', 'Koniec cesty', t.end, { type: 'datetime-local' }), inp('advance', 'Poskytnutý preddavok', t.advance ? sk(t.advance) : '', { w: 110, num: 1 }),
    h('label', { class: 'chk' }, F.fon = h('input', { type: 'checkbox', checked: !!t.foreign, disabled: ro || null, onchange: () => { fonBox.style.display = F.fon.checked ? '' : 'none'; recalc(); } }), 'Zahraničná cesta'));
  fonBox.append(h('datalist', { id: 'dl-country' }, CT.krajiny.map(k => h('option', { value: k.krajina }, `${String(k.sadzba).replace('.', ',')} ${k.mena}`))),
    inp('country', 'Krajina', fg.country, { w: 150, title: tr(CT.zdroj) }), inp('rate', 'Základná sadzba stravného na deň', fg.rate ? sk(fg.rate) : '', { w: 90, num: 1, title: 'Opatrenie MF SR č. 401/2012 Z. z. - sadzba krajiny, v ktorej osoba strávila v dni najviac hodín' }),
    inp('currency', 'Mena', fg.currency || 'EUR', { w: 60 }), inp('fx', 'Kurz (jednotiek meny za 1 EUR)', fg.fx && fg.fx !== 1 ? sk(fg.fx) : '', { w: 90, num: 1 }),
    inp('out', 'Prechod hranice tam', fg.out || '', { type: 'datetime-local' }), inp('back', 'Prechod hranice späť', fg.back || '', { type: 'datetime-local' }));
  fonBox.append(inp('pocket', 'Vreckové % zo stravného', fg.pocket_pct ? sk(fg.pocket_pct) : '', { w: 70, num: 1, title: 'Vreckové pri zahraničnej ceste do 40 % stravného (§ 14 zákona č. 283/2002 Z. z.). Je zdaniteľným príjmom zamestnanca. Čo je nad 40 %, ide medzi náhrady nad rámec zákona.' }));
  fonBox.append(h('span', { class: 'hint' }, tx('Sadzba a mena sa doplnia podľa krajiny: ') + tr(CT.zdroj) + '.'));
  const addLeg = l => { const pick = e => { const k = CT.krajiny.find(x => x.krajina.toLowerCase() === e.target.value.trim().toLowerCase()), d = e.target.closest('div'); if (k) { d.querySelector('[data-k=rate]').value = sk(k.sadzba); d.querySelector('[data-k=currency]').value = k.mena; } later(); };
    const li = (k, lab, val, o = {}) => h('label', {}, lab, h('input', { 'data-k': k, type: o.type || 'text', value: val ?? '', disabled: ro || null, list: o.list || null, style: `width:${o.w || 150}px` + (o.num ? ';text-align:right' : ''), oninput: later, onchange: o.onchange || null }));
    legsBox.append(h('div', { class: 'f', style: 'margin:4px 0' }, li('from', 'Vstup do ďalšej krajiny', l.from || '', { type: 'datetime-local', w: 190 }), li('country', 'Krajina', l.country || '', { list: 'dl-country', onchange: pick }),
      li('rate', 'Sadzba', l.rate ? sk(l.rate) : '', { w: 80, num: 1 }), li('currency', 'Mena', l.currency || 'EUR', { w: 60 }), li('fx', 'Kurz', l.fx && l.fx !== 1 ? sk(l.fx) : '', { w: 80, num: 1 }),
      ro ? null : h('span', { class: 'link', title: 'Odstrániť krajinu', onclick: e => { e.target.closest('div').remove(); later(); } }, '×'))); };
  (fg.legs || []).forEach(addLeg);
  fonBox.append(legsBox, ro ? null : h('button', { class: 'sec', type: 'button', title: 'Cesta cez viac krajín: stravné dňa je v mene a výške krajiny, kde osoba v ten deň strávila najviac hodín, pri rovnosti výhodnejšie (§ 13 ods. 5)', onclick: () => addLeg({}) }, '+ ďalšia krajina'));
  F.country.setAttribute('list', 'dl-country');
  F.country.addEventListener('change', () => { const k = CT.krajiny.find(x => x.krajina.toLowerCase() === F.country.value.trim().toLowerCase()); if (k) { F.rate.value = sk(k.sadzba); F.currency.value = k.mena; recalc(); } });
  fonBox.style.display = t.foreign ? '' : 'none';
  F.kind = h('select', { disabled: ro || null, onchange: () => recalc() }, [['car', 'osobné vozidlo'], ['moto', 'dvojkolesové vozidlo, trojkolka, štvorkolka']].map(([v, l]) => h('option', { value: v, selected: car.kind === v }, l)));
  main(h('div', { class: 'bar' }, h('h2', { style: 'margin:0;flex:1' }, t.number ? tx('Vyúčtovanie pracovnej cesty ') + t.number : 'Nové vyúčtovanie pracovnej cesty'), h('span', { class: 'tag ' + (ro ? 'ok' : 'w') }, ro ? tx('zaúčtované ') + (t.doc_number || '') : 'návrh'),
      h('button', { class: 'sec', 'data-key': 'esc', onclick: e => leaveOk(e.target) && vCesty() }, 'Späť na zoznam')),
    pre && !ro ? h('div', { class: 'note' }, h('b', {}, tx('Doklad zo schránky: ')), `${pre.number} - ${pre.text || ''} ${fmt(pre.amount)} EUR. `, 'Je medzi výdavkami nižšie; po uložení ostane v schránke ako vybavený bez účtovania.') : null,
    head, fonBox,
    h('details', { style: 'margin:8px 0', open: !!(ex.over_pct || ex.over_amount || ex.flat != null) || null }, h('summary', { style: 'cursor:pointer' }, h('b', {}, 'Dohodnuté náhrady: vyššie stravné, iné náhrady, paušál')),
      h('div', { class: 'bar', style: 'margin:6px 0' }, inp('over_pct', 'Stravné vyššie o %', ex.over_pct ? sk(ex.over_pct) : '', { w: 70, num: 1, title: 'Vyššie stravné dohodnuté v zmluve alebo určené vnútorným predpisom (§ 9 zákona č. 283/2002 Z. z.). Časť nad zákonný nárok je zdaniteľným príjmom zamestnanca.' }),
        inp('over_amount', 'Iná náhrada nad rámec zákona EUR', ex.over_amount ? sk(ex.over_amount) : '', { w: 100, num: 1 }), inp('over_account', 'Účet', ex.over_account || '528', { w: 60, title: 'Účet nákladov pre náhrady nad rámec zákona' }),
        inp('flat', 'Paušálna suma stravného EUR (§ 34)', ex.flat != null ? sk(ex.flat) : '', { w: 110, num: 1, title: 'Paušálna suma určená zamestnávateľom z priemerných podmienok (§ 34). Nahrádza výpočet stravného po dňoch; výpočet podľa zákona ostáva viditeľný na porovnanie.' })),
      h('p', { class: 'hint' }, 'Náhrada do výšky zákonného nároku nie je predmetom dane (§ 5 ods. 5 písm. a) zákona o dani z príjmov). Vreckové a to, čo je nad zákonný nárok, je zdaniteľným príjmom zo závislej činnosti a patrí do miezd.')),
    h('div', { class: 'bar', style: 'margin:8px 0' }, h('b', {}, 'Vlastné vozidlo'), inp('km', 'km', car.km ? sk(car.km) : '', { w: 70, num: 1 }), inp('cons', 'spotreba l / 100 km', car.cons ? sk(car.cons) : '', { w: 70, num: 1, title: 'Spotreba podľa osvedčenia o evidencii (§ 7 ods. 6)' }),
      inp('price', 'cena pohonnej látky', car.price ? sk(car.price) : '', { w: 70, num: 1, title: 'Cena z dokladu o kúpe (§ 7 ods. 5)' }), h('label', {}, 'druh', F.kind)),
    h('table', {}, h('thead', {}, h('tr', {}, h('th', {}, 'Ostatné preukázané výdavky'), h('th', { class: 'num' }, payer ? 'Suma s DPH' : 'Suma EUR'), payer ? h('th', {}, 'Kód DPH') : null, h('th', {}, ''), h('th', {}))), itemsBox),
    ro ? null : h('div', { class: 'bar', style: 'margin-top:6px' }, h('button', { class: 'sec', onclick: () => { addItem({}); itemsBox.lastChild.querySelector('input').focus(); } }, '+ riadok')),
    h('h3', { style: 'margin:14px 0 6px' }, 'Výpočet'), res,
    h('div', { class: 'bar', style: 'margin-top:10px' },
      ro ? null : h('button', { class: canPost() ? 'sec' : '', onclick: async () => { const r = await save(); vCesty(r.id); } }, 'Uložiť návrh'),
      !ro && canPost() ? h('button', { 'data-key': 'post', onclick: async () => { const r = await save(); const p = await api('POST', C(`/trips/${r.id}/post`)); toast(tx('Zaúčtované ') + p.doc_number); vCesty(r.id); } }, 'Uložiť a zaúčtovať') : null,
      ro && canPost() ? h('button', { class: 'sec', onclick: async () => { await api('POST', C(`/trips/${tid}/unpost`), undefined, false, { ver: t.ver, reload: () => vCesty(tid) }); toast('Vrátené do návrhu'); vCesty(tid); } }, 'Vrátiť do návrhu') : null,
      ro && t.doc_id ? h('button', { class: 'sec', onclick: () => openDocIf(t.doc_id) }, 'Otvoriť doklad') : null,
      tid ? h('a', { href: `/api/v1${C('/trips/' + tid + '/statement.pdf')}`, target: '_blank', title: 'Vyúčtovanie na podpis podľa uloženého stavu' }, 'PDF na podpis') : null,
      tid && !ro ? h('button', { class: 'danger', onclick: async () => { if (!confirm(tr('Zmazať vyúčtovanie? Doklady zo schránky sa vrátia na spracovanie.'))) return; await api('DELETE', C('/trips/' + tid), undefined, false, { ver: t.ver, reload: () => vCesty(tid) }); nav(); vCesty(); } }, 'Zmazať') : null,
      h('span', { class: 'hint' }, 'Zaúčtuje sa interným dokladom ku dňu konca cesty: 512 / účet záväzku, preddavok účet záväzku / 335. DPH sa odpočíta len z výdavku, ktorý má v riadku kód DPH (512 základ, 343 daň); riadok bez kódu ide celý do nákladov.')));
  items.forEach(addItem); if (!ro && !items.length) addItem({});
  await recalc(); if (!ro && !tid) F.person.focus();
}

/* ------------------------------------------------------------------ majetok */
function assetForm(a = {}) {
  const F = {}, yr = S.L.company.year;
  const inp = (k, t, opt = {}) => h('label', { title: opt.title || '', class: opt.span ? 'w' + opt.span : null }, t, F[k] = h('input', { value: typeof a[k] === 'number' ? String(a[k]).replace('.', ',') : a[k] ?? opt.def ?? '', style: opt.num ? 'text-align:right' : '', list: opt.list || null, placeholder: opt.ph || '' }));
  const sel = (k, t, opts, def) => h('label', {}, t, F[k] = h('select', {}, opts.map(([v, l]) => h('option', { value: v, selected: String(a[k] ?? def) === String(v) }, l))));
  const dat = (k, t, title) => h('label', { title: title || '' }, t, F[k] = dateIn(a[k] || ''));
  const node = h('div', { class: 'fgrid' },
    inp('name', 'Názov', { span: 2 }), inp('inv_no', 'Inv. číslo', { ph: 'pridelí sa' }), inp('account', 'Účet', { def: '022', list: 'dl-synt' }), dat('date_in', 'Zaradené do užívania'),
    inp('cost', 'Obstarávacia cena', { num: 1 }), inp('acc_months', 'Účt. odpisovanie (mesiace)', { num: 1 }), sel('acc_start', 'Začiatok odpisovania', [['same', 'mesiac zaradenia'], ['next', 'nasledujúci mesiac']], 'same'),
    h('label', {}, 'Stredisko', F.center = h('input', { value: (S.L.centers.find(c => c.id === a.center_id) || {}).code || '', list: 'dl-center' })),
    h('div', { class: 'grp' }, 'Daňové odpisy'),
    sel('tax_group', 'Odpisová skupina', [['', 'podľa účtovníctva'], ...[0, 1, 2, 3, 4, 5, 6].map(g => [g, `${g} (${[2, 4, 6, 8, 12, 20, 40][g]} r.)`])], ''),
    sel('tax_method', 'Metóda', [['R', 'rovnomerne (§ 27)'], ['Z', 'zrýchlene (§ 28)']], 'R'),
    inp('tax_cost', 'Daňová vstupná cena', { num: 1, ph: 'ako účtovná', title: 'Vyplň, len ak sa líši od účtovnej obstarávacej ceny' }),
    inp('tax_share', 'Uznaný podiel %', { num: 1, def: 100, title: 'Napr. 80 pri paušále podľa § 19 ods. 2 písm. t)' }),
    h('div', { class: 'grp' }, 'Prevzatie z iného softvéru'),
    dat('takeover_date', 'Prvý deň odpisov v programe', `Od tohto dňa účtuje odpisy program - zvyčajne 01.01. prvého roka vedeného v programe (teraz 01.01.${yr}), nie deň kúpy. Prázdne = nový majetok.`),
    inp('acc_dep_before', 'Oprávky ku dňu predtým', { num: 1, title: 'Stav oprávok z pôvodného softvéru, zvyčajne k 31.12. predchádzajúceho roka' }), inp('tax_dep_before', 'Daňové odpisy už uplatnené', { num: 1, title: 'Súčet daňových odpisov z priznaní za roky pred prvým rokom v programe' }), inp('tax_years_before', 'Roky daň. odpisovania', { num: 1 }),
    inp('note', 'Poznámka', { span: 2 }));
  const collect = () => { const d = {};
    for (const k of ['name', 'inv_no', 'account', 'acc_start', 'tax_method', 'note']) d[k] = F[k].value.trim();
    for (const k of ['cost', 'acc_months', 'tax_cost', 'tax_share', 'acc_dep_before', 'tax_dep_before', 'tax_years_before']) d[k] = F[k].value.trim() === '' ? null : num(F[k].value);
    d.tax_group = F.tax_group.value === '' ? null : +F.tax_group.value; d.date_in = F.date_in.iso; d.takeover_date = F.takeover_date.iso || null;
    const c = S.L.centers.find(x => x.code === F.center.value.trim()); d.center_id = c ? c.id : null;
    if (d.tax_share == null) d.tax_share = 100; return d; };
  return { node, collect };
}
async function vMajetok(aid) {
  const yr = S.L.company.year;
  if (aid) return vMajetokKarta(aid);
  const L = await api('GET', C('/assets'));
  const today = new Date().toISOString().slice(0, 10), upto = dateIn(today < `${yr}-12-31` ? today : `${yr}-12-31`);
  const pre = S.assetPre; S.assetPre = null;        // z náhľadu faktúry: názov, cena a dátum predvyplnené, zvyšok karty rozhodne účtovník
  const form = assetForm(pre || {});
  const gone = r => r.disposal_date && r.disposal_date <= `${yr}-12-31`;
  const cols = [{ k: 'inv_no', t: 'Inv. č.' }, { k: 'name', t: 'Názov', f: r => h('span', { class: 'link' }, r.name) }, { k: 'account', t: 'Účet', cls: 'acct' }, { k: 'date_in', t: 'Zaradené', f: r => dsk(r.date_in) },
    { k: 'cost', t: 'Obst. cena', num: 1 }, { k: 'acc_year', t: tx(`Odpis ${yr}`), num: 1 }, { k: 'acc_dep', t: 'Oprávky', num: 1 }, { k: 'acc_zc', t: 'Zost. cena', num: 1 },
    { k: 'tax', t: 'Daňovo', f: r => r.kind === 'N' || r.tax_group == null ? 'ako účtovné' : tx(`sk. ${r.tax_group} ${r.tax_method === 'Z' ? tx('zrýchl.') : tx('rovnom.')}${r.tax_share < 100 ? `, ${r.tax_share} %` : ''}`) },
    { k: 'tax_year', t: tx(`Daň. odpis ${yr}`), num: 1 }, { k: 'tax_zc', t: 'Daň. zost. cena', num: 1, f: r => r.tax_zc == null ? '' : fmt(r.tax_zc) },
    { k: 'st', t: 'Stav', f: r => gone(r) ? h('span', { class: 'tag bad' }, tx(`vyradené ${dsk(r.disposal_date)}`)) : r.unposted ? h('span', { class: 'tag w' }, tx(`${r.unposted} mes. nezaúčt.`)) : r.takeover_date ? h('span', { class: 'hint' }, tx(`prevzaté ${dsk(r.takeover_date)}`)) : '' }];
  const tb = L.tab_b, T = L.totals;
  const postDue = async () => { const r = await api('POST', C('/assets/post-due'), { upto: upto.iso }); toast((r.documents ? `Zaúčtované odpisy: ${r.documents} dokladov` : 'Nič na zaúčtovanie') + (r.skipped.length ? `. Mesiace pred rokom ${yr} sa neúčtujú.` : ''), !!r.skipped.length); vMajetok(); };
  const create = async () => { const r = await api('POST', C('/assets'), form.collect()); if (pre && pre.doc_id) await api('POST', C('/links'), { obj: 'asset', obj_id: r.asset.id, doc_id: pre.doc_id }); toast('Majetok založený'); await loadLookups(); vMajetok(r.asset.id); };
  main(ehead(`Dlhodobý majetok ${yr}`, [], [h('label', {}, 'odpisy do', upto), h('button', { class: 'sec', onclick: postDue }, 'Zaúčtovať odpisy'), h('button', { title: 'Insert', onclick: enewOpen }, 'Nový majetok')]),
    h('p', { class: 'hint' }, 'Karta rozpíše účtovné odpisy po mesiacoch; účtujú sa tlačidlom hore, jeden doklad za mesiac (551 / oprávky). Zaradenie (napr. 022 / 042) sa účtuje v denníku.'),
    L.before_year.length ? h('div', { class: 'warnbox' }, tx(`Plán odpisov siaha pred rok ${yr}: `) + L.before_year.map(b => tx(`${b.inv_no} ${b.name} (${b.months} mes. od ${b.first.slice(5)}/${b.first.slice(0, 4)})`)).join(', ') +
      tx(`. Tieto mesiace program neúčtuje. Ak majetok odpisoval iný softvér, zadaj na karte prvý deň odpisov v programe 01.01.${yr} a oprávky k 31.12.${yr - 1}.`)) : null,
    enew('Nový majetok', [form.node, h('div', { class: 'bar' }, h('button', { 'data-key': 'post', onclick: create }, 'Založiť kartu'), h('button', { class: 'sec', 'data-key': 'esc' }, 'Zavrieť'))], !L.rows.length || !!pre),
    L.rows.length ? elist(cols, L.rows, { onRow: r => vMajetok(r.id), rowClass: r => gone(r) ? 'offchart' : '', foot: ['', 'Spolu (bez vyradeného)', '', '', T.cost, T.acc_year, T.acc_dep, T.acc_zc, '', T.tax_year, '', ''] })
      : h('div', { class: 'empty' }, 'Zatiaľ žiadny majetok. Prvú kartu založíš tlačidlom Nový majetok alebo klávesom Insert.'),
    tb.count ? h('p', { class: 'hint' }, tx(`Priznanie DPPO, tabuľka B (hmotný majetok): účtovné odpisy ${fmt(tb.r01)}, daňové odpisy zahrnuté do základu dane ${fmt(tb.r06)}. `) +
      (tb.r150 ? `Rozdiel ${fmt(tb.r150)} ide do r. 150 (pripočítateľná položka).` : tb.r250 ? `Rozdiel ${fmt(tb.r250)} ide do r. 250 (odpočítateľná položka).` : 'Bez rozdielu.') +
      (tb.unposted ? ` Pozor: ${tb.unposted} mesačných odpisov roka ${yr} ešte nie je zaúčtovaných.` : '')) : null);
}
async function vMajetokKarta(aid) {
  const c = await api('GET', C('/assets/' + aid)), a = c.asset, yr = S.L.company.year;
  const form = assetForm(a), D = {};
  const seen = { ver: a.ver, reload: () => vMajetok(aid) }, savePlan = async patch => { await api('PATCH', C('/assets/' + aid), patch, false, seen); vMajetok(aid); };
  const pause = t => h('input', { type: 'checkbox', checked: a.tax_pause.includes(t.year), disabled: t.note.startsWith('vyradenie'), title: 'Prerušiť odpisovanie v tomto roku (§ 22 ods. 9)',
    onchange: e => savePlan({ tax_pause: e.target.checked ? [...a.tax_pause, t.year] : a.tax_pause.filter(y => y !== t.year) }) });
  const manual = t => h('input', { value: a.tax_manual[t.year] ?? '', placeholder: fmt(t.would), style: 'width:90px;text-align:right', title: 'Ručný odpis za rok, napr. mikrodaňovník podľa § 26 ods. 12. Prázdne = výpočet.',
    onchange: e => { const m = { ...a.tax_manual }; if (e.target.value.trim() === '') delete m[t.year]; else m[t.year] = num(e.target.value); savePlan({ tax_manual: m }); } });
  const months = c.items.filter(i => i.period.startsWith(String(S.assetYear || yr)));
  main(h('div', { class: 'bar' }, h('span', { class: 'link', onclick: () => vMajetok() }, '← Majetok'), h('h2', { style: 'margin:0;flex:1' }, `${a.inv_no} ${a.name}`),
      a.disposal_date ? h('span', { class: 'tag bad' }, tx(`vyradené ${dsk(a.disposal_date)} (${a.disposal_kind})`)) : null),
    h('div', { class: 'card' }, form.node, h('div', { class: 'bar' }, h('button', { 'data-key': 'post', onclick: async () => { await api('PATCH', C('/assets/' + aid), form.collect(), false, seen); toast('Uložené'); vMajetok(aid); } }, 'Uložiť zmeny'),
      h('button', { class: 'danger', onclick: async () => { if (confirm('Zmazať kartu majetku?')) { await api('DELETE', C('/assets/' + aid), undefined, false, seen); vMajetok(); } } }, 'Zmazať kartu'),
      h('span', { class: 'hint' }, 'Zmena ceny alebo doby odpisovania prepočíta len nezaúčtované mesiace.'))),
    h('div', { class: 'grid2' },
      h('div', {}, h('h3', { style: 'margin-top:0' }, 'Účtovné odpisy'),
        a.takeover_date ? h('p', { class: 'hint' }, `Prevzaté k ${dsk(a.takeover_date)} s oprávkami ${fmt(a.acc_dep_before || 0)} - skoršie odpisy program neúčtuje.`) : null,
        table([{ k: 'year', t: 'Rok', f: r => h('span', { class: 'link', onclick: () => { S.assetYear = r.year; vMajetok(aid); } }, r.year) }, { k: 'months', t: 'Mesiacov', num: 1, f: r => r.months }, { k: 'amount', t: 'Odpis', num: 1 }, { k: 'posted', t: 'Zaúčtované', num: 1 }, { k: 'zc', t: 'Zost. cena', num: 1 }], c.acc_years),
        h('h3', {}, tx(`Mesiace ${S.assetYear || yr}`)),
        table([{ k: 'period', t: 'Mesiac', f: i => `${i.period.slice(5)}/${i.period.slice(0, 4)}` }, { k: 'amount', t: 'Odpis', num: 1 }, { k: 'doc', t: 'Doklad', f: i => i.doc_id ? h('span', { class: 'link', onclick: () => openDoc(i.doc_id) }, i.doc_number || 'doklad') : h('span', { class: 'hint' }, 'plán') }], months)),
      h('div', {}, h('h3', { style: 'margin-top:0' }, 'Daňové odpisy'),
        c.tax.length ? [table([{ k: 'year', t: 'Rok' }, { k: 'amount', t: 'Odpis', num: 1 }, { k: 'deductible', t: 'Uznaný', num: 1 }, { k: 'zc', t: 'Daň. zost. cena', num: 1 }, { k: 'note', t: '' }, { k: 'p', t: 'Prerušiť', f: pause }, { k: 'm', t: 'Ručne', f: manual }], c.tax, { rowClass: t => t.year === yr ? 'sum' : '' }),
          h('p', { class: 'hint' }, tx(`Vstupná cena ${fmt(a.tax_cost ?? a.cost)}`) + (a.takeover_date && a.tax_years_before != null ? `, pred prevzatím uplatnené ${fmt(a.tax_dep_before || 0)} za ${a.tax_years_before} r.` : '') + tx('. Daňové odpisy sa neúčtujú; rozdiel oproti účtovným ide do tabuľky B a r. 150 alebo 250 priznania.'))]
          : h('p', { class: 'hint' }, 'Daňový odpis sa rovná účtovnému (nehmotný majetok alebo bez odpisovej skupiny).'),
        h('h3', {}, 'Vyradenie'),
        a.disposal_date ? h('div', { class: 'bar' }, h('span', {}, tx(`Vyradené ${dsk(a.disposal_date)}.`)), a.disposal_doc ? h('span', { class: 'link', onclick: () => openDoc(a.disposal_doc) }, 'doklad vyradenia') : null,
            h('button', { class: 'sec', onclick: async () => { await api('DELETE', C(`/assets/${aid}/dispose`), undefined, false, seen); vMajetok(aid); } }, 'Zrušiť vyradenie'), h('span', { class: 'hint' }, 'Najprv treba zmazať doklad vyradenia.'))
          : h('div', { class: 'bar' }, h('label', {}, 'dátum', D.d = dateIn('')), h('label', {}, 'spôsob', D.k = h('select', {}, h('option', { value: 'predaj' }, 'predaj (ZC na 541)'), h('option', { value: 'likvidacia' }, 'likvidácia (ZC na 551)'))),
            h('label', { title: 'Len pri majetku, kde je zostatková cena daňovým výdavkom len do výšky príjmu z predaja (§ 22 ods. 12, napr. osobné auto)' }, D.p = h('input', { type: 'checkbox' }), 'pomerný daňový odpis'),
            h('button', { class: 'sec', onclick: async () => { if (!D.d.iso) return toast('Zadaj dátum vyradenia', true); const r = await api('POST', C(`/assets/${aid}/dispose`), { date: D.d.iso, kind: D.k.value, prorata: D.p.checked }, false, seen);
              toast(`Vyradené: účtovná ZC ${fmt(r.acc_zc)}` + (r.tax_zc != null ? tx(`, daňová ZC ${fmt(r.tax_zc)}`) : '')); vMajetok(aid); } }, 'Vyradiť')),
        h('p', { class: 'hint' }, 'Vyradenie doúčtuje odpisy do konca predchádzajúceho mesiaca a odúčtuje majetok. Rozdiel účtovnej a daňovej zostatkovej ceny do priznania program nedáva - zadaj ho ako položku PP/OP.'))));
  $('#main').append(await linkBox('asset', aid));
}

/* ------------------------------------------------------------------ vozidlá */
async function vVozidla() {
  const [rows, al] = await Promise.all([api('GET', C('/vehicles')), api('GET', C('/assets'))]);
  const yr = S.L.company.year, payer = !!S.L.company.vat_payer;
  const save = async (r, patch) => { await api('PATCH', C('/vehicles/' + r.id), patch, false, { ver: r.ver, reload: vVozidla }); toast('Uložené'); await loadLookups(); vVozidla(); };
  const pct = (r, k, opts) => h('select', { title: (opts.find(([v]) => v === +r[k]) || [, ''])[1], onchange: e => save(r, { [k]: +e.target.value }) }, opts.map(([v, t]) => h('option', { value: v, selected: +r[k] === v }, t)),
    opts.some(([v]) => v === +r[k]) ? null : h('option', { value: r[k], selected: true }, `${r[k]} %`));
  const VAT = [[100, '100 % - len podnikanie, s evidenciou jázd'], [50, '50 % - aj súkromne (§ 85n)'], [0, '0 % - bez odpočtu']];
  const TAX = [[100, '100 % - len podnikanie'], [80, '80 % - paušál'], [0, '0 %']];
  const N = {}, add = async () => { await api('POST', C('/vehicles'), { plate: N.p.value, name: N.n.value, vat_pct: +N.v.value, tax_pct: +N.t.value }); toast('Vozidlo pridané'); await loadLookups(); vVozidla(); };
  const cols = [{ k: 'plate', t: 'EČV', cls: 'acct', w: 80 }, { k: 'name', t: 'Vozidlo', f: r => h('input', { value: r.name || '', style: 'border-color:transparent;background:transparent', onchange: e => save(r, { name: e.target.value.trim() }) }) },
    ...(payer ? [{ k: 'vat_pct', t: 'Odpočet DPH', w: 134, f: r => pct(r, 'vat_pct', VAT) }] : []), { k: 'tax_pct', t: 'Daňovo uznané', w: 134, f: r => pct(r, 'tax_pct', TAX) },
    ...(payer ? [{ k: 'nd', t: 'Neodpočítaná DPH', w: 134, f: r => h('select', { onchange: e => save(r, { nd_vat_tax: +e.target.value }) }, h('option', { value: 0, selected: !r.nd_vat_tax }, 'nedaňová celá'), h('option', { value: 1, selected: !!r.nd_vat_tax }, 'daňová v uznanom podiele')) }] : []),
    { k: 'asset', t: 'Karta majetku', w: 170, f: r => h('select', { onchange: e => save(r, { asset_id: e.target.value ? +e.target.value : null }) }, h('option', { value: '' }, '- bez karty (nájom, cudzie vozidlo)'), al.rows.map(a => h('option', { value: a.id, selected: r.asset_id === a.id }, `${a.inv_no} ${a.name}`))) },
    { k: 'cost', t: tx(`Náklady ${yr}`), num: 1, w: 92 }, { k: 'pp', t: 'z toho nedaňové', num: 1, w: 108 }, ...(payer ? [{ k: 'vat_deducted', t: 'DPH odpočítaná', num: 1, w: 108 }] : []),
    { k: 'w', t: '', w: 200, cls: 'note', f: r => [r.warning ? h('span', { class: 'tag w', style: 'white-space:normal' }, r.warning) : null, r.docs ? null : h('span', { class: 'link', title: 'Zmazať vozidlo bez dokladov', onclick: async () => { if (confirm(`Zmazať vozidlo ${r.plate}?`)) { await api('DELETE', C('/vehicles/' + r.id), undefined, false, { ver: r.ver, reload: vVozidla }); await loadLookups(); vVozidla(); } } }, '×')] }];
  main(ehead(tx(`Vozidlá ${yr}`), [], [h('button', { title: 'Insert', onclick: enewOpen }, 'Nové vozidlo')]),
    h('p', { class: 'hint' }, tx('Režim sa použije pri zaúčtovaní: v denníku stačí jeden riadok nákladu (napr. 501 / 321, základ, kód DPH a stĺpec Vozidlo) a program doplní PP, odpočítanú aj neodpočítanú DPH. Rovnako pri riadku ručného dokladu s vozidlom a pri operatívnom lízingu. Riadok s vyplneným Z/D sa nedelí, vozidlo je na ňom len označenie. ') +
      (payer ? 'Základ ide do nákladov celý, odpočítaná DPH na 343 a neodpočítaná DPH do nákladov. Osobitná evidencia neodpočítanej DPH sa nevedie; kontrolný výkaz si daň z dokladu v plnej výške vezme z denníka (základ a sadzba riadka s vozidlom) a ako odpočet uvedie len odpočítanú časť. ' : '') +
      tx('Nedaňová časť nákladov sa zapíše ako PP: pohonné látky (účet 501) do tabuľky A r. 3, ostatné náklady vozidla do r. 15. Pri obstaraní na účet triedy 0 PP nevzniká a neodpočítaná DPH zvyšuje obstarávaciu cenu - daňovú vstupnú cenu a uznaný podiel odpisov nastav na karte majetku.')),
    enew('Nové vozidlo', [h('div', { class: 'fgrid' }, h('label', {}, 'EČV', N.p = h('input', { placeholder: 'BA123XY' })), h('label', { class: 'w2' }, 'Vozidlo', N.n = h('input', { placeholder: 'napr. Škoda Octavia' })),
        payer ? h('label', { class: 'w2' }, 'Odpočet DPH', N.v = h('select', {}, VAT.map(([v, t]) => h('option', { value: v, selected: v === 50 }, t)))) : (N.v = h('input', { type: 'hidden', value: 0 })),
        h('label', { class: 'w2' }, 'Daňovo uznané náklady', N.t = h('select', {}, TAX.map(([v, t]) => h('option', { value: v, selected: v === 80 }, t))))),
      h('div', { class: 'bar' }, h('button', { 'data-key': 'post', onclick: add }, 'Pridať vozidlo'), h('button', { class: 'sec', 'data-key': 'esc' }, 'Zavrieť'))], !rows.length),
    rows.length ? elist(cols, rows) : h('div', { class: 'empty' }, 'Zatiaľ žiadne vozidlo. Prvé pridáš tlačidlom Nové vozidlo alebo klávesom Insert.'),
    rows.length ? await dmvBox(rows, save) : null);
}

/* príkaz na úhradu ľubovoľnej dane: účet podľa druhu dane, VS podľa vyhlášky 378/2011, zrážková daň aj zo sumy po zrazení */
async function vPlatby() {
  const PT = [['dan', 'Platba dane'], ['dividendy', 'Dividendy']], ptab = S.tab.platby === 'dividendy' ? 'dividendy' : 'dan';
  const head = ehead('Platby daní', [tabBar('platby', PT, ptab)]);
  if (ptab === 'dividendy') return vDividendy(head);
  const P = S.platby = S.platby || { tax: 'zrazka', kind: '1700', period: 'M', value: new Date().getMonth() || 12, year: new Date().getMonth() ? new Date().getFullYear() : new Date().getFullYear() - 1, basis: 'tax', rate: 19, amount: '', due: '' };
  const KINDS = [['1700', '1700 - daň na úhradu'], ['1100', '1100 - preddavok na daň'], ['8100', '8100 - iná platba dane']];
  const PER = [['M', 'mesiac'], ['Q', 'štvrťrok'], ['P', 'polrok'], ['Y', 'rok - z priznania / hlásenia'], ['A', 'rok - preddavky trvalým príkazom'], ['N', 'bez obdobia']];
  const RATES = [[7, '7 % - podiely na zisku FO (§ 43 ods. 1 písm. a)'], [19, '19 % - licencie, autorské honoráre, úroky (písm. b)'], [35, '35 % - nespolupracujúci štát (písm. c)'], [13, '13 % - štátne dlhopisy (písm. d)']];
  const set = (k, num0) => e => { P[k] = num0 ? num(e.target.value) : e.target.value; vPlatby(); };
  const sel = (k, opts, n) => h('select', { onchange: set(k, n) }, opts.map(([v, t]) => h('option', { value: v, selected: String(P[k]) === String(v) }, t)));
  const q = () => Object.entries(P).filter(([, v]) => v !== '' && v != null).map(([k, v]) => `${k}=${encodeURIComponent(v)}`).join('&');
  let o = null, err = '';
  if (String(P.amount ?? '').trim()) { try { const r = await fetch('/api/v1' + C('/tax-payment?' + q()), { headers: hdrs(C('')) }); const j = await r.json(); if (r.ok) o = j; else err = j.detail; } catch (e) { err = String(e); } }
  const zr = P.tax === 'zrazka';
  main(head,
    h('p', { class: 'hint' }, 'Príkaz na úhradu dane pre klienta: účet správcu dane sa zloží z predčíslia dane a OÚD firmy, variabilný symbol z druhu platby a obdobia. Pri dani vyberanej zrážkou stačí zadať vyplatenú sumu a sadzbu, daň sa dopočíta. Do denníka sa nič nezapisuje.'),
    h('div', { class: 'card' }, h('form', { class: 'f fgrid', onsubmit: e => e.preventDefault() },
      h('label', { class: 'w2' }, 'Daň', sel('tax', (S.L.tax_accounts || []).map(a => [a.tax, `${a.prefix} - ${a.name}`]))),
      h('label', { class: 'w2' }, 'Druh platby', sel('kind', KINDS)), h('label', {}, 'Obdobie', sel('period', PER)),
      ['M', 'Q', 'P'].includes(P.period) ? h('label', {}, { M: 'Mesiac (1 - 12)', Q: 'Štvrťrok (1 - 4)', P: 'Polrok (1 - 2)' }[P.period], h('input', { value: P.value, style: 'width:60px', onchange: set('value', 1) })) : null,
      P.period !== 'N' ? h('label', {}, 'Rok', h('input', { value: P.year, style: 'width:70px', onchange: set('year', 1) })) : null,
      h('label', { class: 'w2' }, 'Suma je', sel('basis', [['tax', 'daň na úhradu'], ['net', 'vyplatená suma po zrazení dane (netto)'], ['gross', 'suma pred zrazením dane (brutto)']])),
      h('label', {}, 'Suma', h('input', { value: P.amount, style: 'width:110px;text-align:right', onchange: set('amount') })),
      P.basis !== 'tax' ? [h('label', { class: 'w2' }, 'Sadzba', sel('rate', [...RATES, ...(RATES.some(([v]) => v === +P.rate) ? [] : [[P.rate, `${P.rate} %`]])], 1)), h('label', {}, 'alebo iná %', h('input', { value: '', placeholder: 'napr. 10', onchange: set('rate', 1) }))] : null,
      h('label', { class: zr && P.period === 'M' ? 'w2' : null }, zr && P.period === 'M' ? tr('Splatnosť') + ' (' + tr(' prázdne = 15. deň nasledujúceho mesiaca').trim() + ')' : 'Splatnosť', dateIn(P.due, d => { P.due = d || ''; vPlatby(); })))),
    err ? h('div', { class: 'warnbox' }, err) : null,
    o ? [h('div', { class: 'card kpi' }, o.calc.gross != null ? [h('div', {}, h('b', {}, fmt(o.calc.gross)), h('span', {}, 'pred zrazením')), h('div', {}, h('b', {}, fmt(o.calc.net)), h('span', {}, 'po zrazení'))] : null,
        h('div', {}, h('b', {}, fmt(o.payment.suma)), h('span', {}, 'daň na úhradu')), h('div', {}, h('b', {}, o.payment.vs), h('span', {}, 'variabilný symbol')),
        h('div', {}, h('b', {}, dsk(o.payment.splatnost)), h('span', {}, 'splatnosť')), h('div', {}, h('b', { style: 'font-size:14px' }, o.payment.iban), h('span', {}, o.tax_name))),
      o.calc.note ? h('div', { class: 'warnbox' }, o.calc.note) : null,
      h('div', { class: 'bar' }, h('a', { class: 'plain', href: `/api/v1${C('/tax-payment.pdf?' + q())}`, target: '_blank' }, h('button', {}, 'Úhrada PDF s QR')),
        payFromSel(), h('button', { class: 'sec', onclick: () => download('GET', C('/tax-payment.xml?' + q() + payFromQ())) }, 'Príkaz SEPA .xml'))] : h('p', { class: 'hint' }, 'Zadaj sumu.'));
}

/* Dividendy: komu a koľko zo zisku ktorého roka -> daň vyberaná zrážkou, výplata, príkaz na úhradu dane a interný doklad
   431 alebo 428 / 364 a 364 / 342. Počíta server (sadzby sú v parametri dividendy.sadzby); klient uloží len návrh pre účtovníka. */
async function vDividendy(head) {
  const today = new Date().toISOString().slice(0, 10), kl = isClient();
  const D = S.div = S.div || { year: S.L.company.year - 1, decided: today, paid: today, rows: [{ name: '', kind: 'fo', amount: '', rate: '' }] };
  const out = h('div'), tb = h('tbody'), KIND = [['fo', 'fyzická osoba'], ['po', 'právnická osoba'], ['ns', 'nespolupracujúci štát']];
  const filled = r => r.name.trim() || String(r.amount).trim();
  const body = post => ({ profit_year: D.year, decided: D.decided, paid: D.paid, post: !!post, recipients: D.rows.filter(filled) });
  const kpi = (v, t, small) => h('div', {}, h('b', small ? { style: 'font-size:14px' } : {}, document.createTextNode(v)), h('span', {}, t));
  const save = async post => {
    if (save.busy) return; save.busy = true;
    try {
      for (const r of body().recipients) if (!confirmNew({ partner: r.name })) return;
      const d = await api('POST', C('/dividends'), body(post));
      toast(d.status === 'posted' ? tx(`Rozdelenie zisku zaúčtované: ${d.number}`) : kl ? 'Odoslané účtovníkovi na schválenie' : tx(`Uložené ako návrh ${d.number}`));
      S.div = null; await loadLookups(); nav();
      if (kl) vPlatby(); else { go('doklady'); openDoc(d.id); }
    } finally { save.busy = false; }
  };
  let seq = 0;
  const recalc = async () => {
    const my = ++seq, b = body();
    b.recipients = b.recipients.filter(r => r.name.trim() && String(r.amount).trim());      // rozpísaný riadok sa do priebežného výpočtu neberie; pri uložení ho skontroluje server
    if (!b.recipients.length) { out.innerHTML = ''; out.append(h('p', { class: 'hint' }, 'Zadaj príjemcu a jeho podiel na zisku pred zdanením.')); return; }
    let j, ok = false;
    try { const r = await fetch('/api/v1' + C('/dividends/calc'), { method: 'POST', headers: { 'content-type': 'application/json', ...hdrs(C('')) }, body: JSON.stringify(b) }); j = await r.json(); ok = r.ok; }
    catch (e) { j = { detail: String(e) }; }
    if (my !== seq) return;      // medzitým prišla novšia zmena
    out.innerHTML = '';
    if (!ok) return out.append(h('div', { class: 'warnbox' }, typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail)));
    const put = (...xs) => out.append(h('div', {}, xs));      // h() rozbalí polia a vynechá null; natívne append nie
    const q = j.payment_query ? Object.entries(j.payment_query).map(([k, v]) => `${k}=${encodeURIComponent(v)}`).join('&') : '', av = j.available;
    put(
      h('div', { class: 'card kpi' }, kpi(fmt(j.total), 'podiely pred zdanením'), kpi(fmt(j.tax), 'daň vyberaná zrážkou'), kpi(fmt(j.net), 'na výplatu príjemcom'),
        j.payment ? [kpi(dsk(j.payment.splatnost), 'daň odviesť do'), kpi(j.payment.vs, 'variabilný symbol'), kpi(j.payment.iban, 'účet správcu dane', 1)] : null),
      table([{ k: 'name', t: 'Príjemca', f: r => document.createTextNode(r.name) }, { k: 'kind_name', t: 'Druh príjemcu' }, { k: 'amount', t: 'Podiel pred zdanením', num: 1 },
        { k: 'rate', t: 'Sadzba', num: 1, f: r => h('span', { title: r.source }, `${String(r.rate).replace('.', ',')} %`) }, { k: 'source', t: 'Podľa', f: r => h('span', { class: 'hint' }, r.source) },
        { k: 'tax', t: 'Daň', num: 1 }, { k: 'net', t: 'Na výplatu', num: 1 }], j.rows, { foot: ['Spolu', '', j.total, '', '', j.tax, j.net] }),
      j.warnings.map(w => h('div', { class: 'warnbox' }, w)), j.order_error ? h('div', { class: 'warnbox' }, j.order_error) : null,
      j.notes.map(n => h('p', { class: 'hint' }, n)),
      av.unclosed_year ? null : h('p', { class: 'hint' }, tx(`Na účtoch je k ${dsk(av.date)} na rozdelenie ${fmt(av.total)}: účet 428 ${fmt(av.a428)}, účet 431 ${fmt(av.a431)}, strata na účte 429 ${fmt(av.a429)}.`)),
      h('div', { class: 'bar', style: 'margin-top:8px' },
        j.payment ? [h('a', { href: `/api/v1${C('/tax-payment.pdf?' + q)}`, target: '_blank' }, 'Úhrada dane PDF s QR'), payFromSel(), h('button', { class: 'sec', onclick: () => download('GET', C('/tax-payment.xml?' + q + payFromQ())) }, 'Príkaz SEPA .xml')] : null,
        h('button', { 'data-key': 'post', onclick: () => save(!kl) }, kl ? 'Odoslať účtovníkovi' : 'Zaúčtovať rozdelenie zisku'), kl ? null : h('button', { class: 'sec', onclick: () => save(false) }, 'Uložiť ako návrh')),
      kl ? null : h('details', { style: 'margin-top:8px' }, h('summary', { style: 'cursor:pointer' }, 'Návrh účtovania'),
        table([{ k: 'date', t: 'Dátum', f: e => dsk(e.date) }, { k: 'text', t: 'Text', f: e => document.createTextNode(e.text) }, { k: 'md', t: 'MD', cls: 'acct' }, { k: 'd', t: 'D', cls: 'acct' }, { k: 'amount', t: 'Suma', num: 1 }], j.entries),
        h('p', { class: 'hint' }, 'Výplatu príjemcom zaúčtuj z bankového výpisu na účet 364, odvod dane na účet 342.')));
  };
  const addRow = r => {
    if (!r) { r = { name: '', kind: 'fo', amount: '', rate: '' }; D.rows.push(r); }
    const row = h('tr', { class: 'new' },
      h('td', {}, h('input', { value: r.name, list: 'dl-partner', oninput: e => { r.name = e.target.value; }, onchange: recalc })),
      h('td', {}, h('select', { style: 'width:100%', onchange: e => { r.kind = e.target.value; recalc(); } }, KIND.map(([v, t]) => h('option', { value: v, selected: r.kind === v }, t)))),
      h('td', {}, h('input', { value: r.amount, style: 'text-align:right', oninput: e => { r.amount = e.target.value; }, onchange: recalc })),
      h('td', {}, h('input', { value: r.rate, style: 'text-align:right', placeholder: 'podľa roka zisku', title: 'Vyplň len pri inej sadzbe, napríklad podľa zmluvy o zamedzení dvojitého zdanenia', oninput: e => { r.rate = e.target.value; }, onchange: recalc })),
      h('td', {}, h('span', { class: 'link', title: 'Odstrániť riadok', onclick: () => { D.rows.splice(D.rows.indexOf(r), 1); row.remove(); if (!D.rows.length) addRow(); recalc(); } }, '×')));
    tb.append(row); return row;
  };
  D.rows.forEach(addRow);
  main(head,
    h('p', { class: 'hint' }, kl ? 'Zadaj, komu a koľko zo zisku sa vypláca. Program vypočíta daň, ktorú firma zrazí a odvedie, sumu na výplatu a pripraví príkaz na úhradu dane. Potom údaje odošli účtovníkovi.'
      : 'Podiely na zisku: daň vyberaná zrážkou podľa roka, za ktorý bol zisk vykázaný, výplata, príkaz na úhradu dane a interný doklad s rozdelením zisku. Klient - majiteľ má tú istú obrazovku a uloží len návrh.'),
    h('div', { class: 'card' },
      h('form', { class: 'f fgrid', onsubmit: e => e.preventDefault() },
        h('label', {}, 'Zisk za rok', h('input', { value: D.year, inputmode: 'numeric', onchange: e => { D.year = Math.round(num(e.target.value)); recalc(); } })),
        h('label', { title: 'Deň, keď valné zhromaždenie rozhodlo o rozdelení zisku' }, 'Deň rozhodnutia', dateIn(D.decided, d => { D.decided = d || today; recalc(); })),
        h('label', {}, 'Deň výplaty', dateIn(D.paid, d => { D.paid = d || today; recalc(); }))),
      h('table', { style: 'margin-top:8px', onkeydown: e => lineEnter(e, tb, () => addRow()) }, h('thead', {}, h('tr', {}, h('th', {}, 'Príjemca'), h('th', { style: 'width:200px' }, 'Druh príjemcu'),
        h('th', { class: 'num', style: 'width:160px' }, 'Podiel pred zdanením'), h('th', { class: 'num', style: 'width:150px' }, 'Iná sadzba %'), h('th', { style: 'width:22px' }))), tb),
      h('div', { class: 'bar', style: 'margin-top:8px' }, h('button', { class: 'sec', onclick: () => { addRow().querySelector('input').focus(); } }, '+ riadok'),
        h('span', { class: 'hint' }, 'Enter = ďalší riadok, Ctrl+Enter = uložiť. Sadzbu určí program podľa roka zisku a druhu príjemcu.'))),
    out, kl || !canPost() ? null : noticeCard());
  recalc(); tb.querySelector('input').focus();
}

/* Oznámenie o zrazení a odvedení dane vyberanej zrážkou (§ 43 ods. 11, OZN4311v26) zo zaúčtovaných dokladov rozdelenia zisku:
   súhrnné riadky, príjemcovia na samostatné strany A a B, ich osobné údaje (uložené pri partnerovi) a XML pre portál finančnej správy. */
function noticeCard() {
  const now = new Date(), prev = new Date(now.getFullYear(), now.getMonth() - 1, 1);
  const N = S.ozn = S.ozn || { per: `${prev.getFullYear()}-${String(prev.getMonth() + 1).padStart(2, '0')}`, remitted: '', other: '', correction: false, original: '' };
  const box = h('div'), card = h('details', { class: 'card', style: 'margin-top:10px', open: !!S.oznOpen, ontoggle: e => { S.oznOpen = e.target.open; if (e.target.open) load(); } },
    h('summary', { style: 'cursor:pointer' }, h('b', {}, 'Oznámenie o zrazení a odvedení dane (§ 43 ods. 11)')), box);
  const query = () => { const o = num(N.other); return `year=${N.per.slice(0, 4)}&month=${+N.per.slice(5, 7)}` + (N.remitted ? `&remitted=${N.remitted}` : '') + (o ? `&other_withheld=${o}&other_remitted=${o}` : '') + (N.correction ? `&correction=1${N.original ? '&original_date=' + N.original : ''}` : ''); };
  const MISS = { birth: 'rodné číslo alebo dátum narodenia', birth_date: 'dátum narodenia', street: 'ulica', city: 'obec', zip: 'PSČ', country_name: 'štát' };
  const FIELDS = [['first_name', 'Meno'], ['surname', 'Priezvisko'], ['birth_no', 'Rodné číslo'], ['birth_date', 'Dátum narodenia (bez rodného čísla)', 'date'], ['street', 'Ulica'], ['street_no', 'Súpisné/orientačné číslo'], ['zip', 'PSČ'], ['city', 'Obec'],
    ['country_code', 'Kód štátu'], ['country_name', 'Štát'], ['tax_id', 'Identifikačné číslo v zahraničí'], ['legal_name', 'Názov (právnická osoba)']];
  const edit = (it, host) => {
    const p = { ...it.person }, inp = {};
    host.innerHTML = '';
    host.append(h('div', { class: 'card', style: 'margin:6px 0;background:#fafaf6' }, h('b', {}, document.createTextNode(it.name)),
      h('form', { class: 'f', style: 'margin-top:6px', onsubmit: e => e.preventDefault() }, FIELDS.map(([k, t, type]) => h('label', {}, t, inp[k] = h('input', { value: p[k] || '', type: type || 'text' }))),
        h('label', {}, h('input', { type: 'checkbox', checked: !!p.resident, onchange: e => { p.resident = e.target.checked; } }), ' daňový rezident SR'),
        h('label', { title: 'Samostatná strana B: žiadam o vydanie potvrdenia o zaplatení dane z príjmu' }, h('input', { type: 'checkbox', checked: !!p.confirm, onchange: e => { p.confirm = e.target.checked; } }), ' žiadať potvrdenie o zaplatení dane')),
      h('div', { class: 'bar', style: 'margin-top:6px' }, h('button', { onclick: async () => { const body = { resident: !!p.resident, confirm: !!p.confirm }; FIELDS.forEach(([k]) => { body[k] = inp[k].value.trim(); });
        await api('PUT', C(`/partners/${it.partner_id}/person`), body); toast('Údaje príjemcu uložené'); load(); } }, 'Uložiť údaje príjemcu'), h('button', { class: 'sec', onclick: () => { host.innerHTML = ''; } }, 'Zavrieť'),
        h('span', { class: 'hint' }, 'Údaje sa ukladajú pri partnerovi a použijú sa aj pri ďalšom oznámení. Rodné číslo bez lomky.'))));
  };
  const load = async () => {
    let n; try { n = await api('GET', C('/withholding-notice?' + query())); } catch (e) { box.innerHTML = ''; return; }
    const host = h('div'), R = n.rows, rowName = { '01': 'r. 01 a 01a - rezident, strana A', '02': 'r. 02 - nerezident, strana B', '03': 'r. 03 - nespolupracujúci štát, strana B' };
    box.innerHTML = '';
    box.append(h('div', {},
      h('form', { class: 'f', style: 'margin-top:8px', onsubmit: e => e.preventDefault() },
        h('label', {}, 'Mesiac výplaty', h('input', { type: 'month', value: N.per, onchange: e => { if (e.target.value) { N.per = e.target.value; load(); } } })),
        h('label', { title: 'Prázdne = program hľadá v denníku zápis MD 342 / D 221 v sume zrazenej dane' }, 'Deň odvedenia dane', dateIn(N.remitted, d => { N.remitted = d || ''; load(); })),
        h('label', { title: 'Iná daň vyberaná zrážkou rezidentom v tom istom mesiaci, napríklad z autorských honorárov: ide len do riadku 01, zrazená aj odvedená' }, 'Iná zrazená daň do r. 01', h('input', { value: N.other, style: 'text-align:right;width:110px', onchange: e => { N.other = e.target.value; load(); } })),
        h('label', {}, h('input', { type: 'checkbox', checked: N.correction, onchange: e => { N.correction = e.target.checked; load(); } }), ' oprava podaného oznámenia'),
        N.correction ? h('label', {}, 'Pôvodné podané dňa', dateIn(N.original, d => { N.original = d || ''; load(); })) : null),
      table([{ k: 'r', t: 'Riadok' }, { k: 'w', t: 'Daň zrazená', num: 1 }, { k: 'p', t: 'Daň odvedená', num: 1 }],
        [['01', '01 rezidenti'], ['01a', '01a z toho podiely na zisku'], ['02', '02 nerezidenti'], ['03', '03 nespolupracujúce štáty'], ['04', '04 spolu']].map(([k, t]) => ({ r: t, w: R[k].withheld, p: R[k].remitted }))),
      n.items.length ? table([{ k: 'name', t: 'Príjemca', f: i => document.createTextNode(i.name) }, { k: 'row', t: 'Zaradenie', f: i => rowName[i.row] }, { k: 'base', t: 'Základ dane', num: 1 },
        { k: 'rate', t: 'Sadzba', num: 1, f: i => `${String(i.rate).replace('.', ',')} %` }, { k: 'tax', t: 'Daň', num: 1 }, { k: 'paid', t: 'Vyplatené', f: i => dsk(i.paid) }, { k: 'remitted', t: 'Odvedené', f: i => i.remitted ? dsk(i.remitted) : '' },
        { k: 'missing', t: 'Údaje príjemcu', f: i => [i.missing.length ? h('span', { class: 'tag w', title: i.missing.map(k => tr(MISS[k])).join(', ') }, 'chýbajú') : h('span', { class: 'tag ok' }, 'úplné'), ' ',
          i.partner_id ? h('span', { class: 'link', onclick: () => edit(i, host) }, 'upraviť') : null] }], n.items) : null,
      host, n.items.filter(i => i.missing.length).map(i => h('div', { class: 'warnbox' }, document.createTextNode(i.name + ': '), 'chýba', ' ', i.missing.map(k => tr(MISS[k])).join(', '))),
      n.warnings.map(w => h('div', { class: 'warnbox' }, w)),
      h('div', { class: 'bar', style: 'margin-top:8px' },
        h('button', { disabled: !n.items.length && !n.other.withheld, onclick: () => download('GET', C('/export/ozn4311.xml?' + query())) }, 'Oznámenie .xml'),
        h('span', { class: 'hint' }, tx(`Podáva sa do ${dsk(n.deadline)}, v tej istej lehote sa daň odvádza. XML načítaj do formulára OZN4311v26 na portáli finančnej správy a pred podaním skontroluj.`)))));
  };
  if (S.oznOpen) load();
  return card;
}

/* daň z motorových vozidiel: údaje z dokladu vozidla, výpočet po riadkoch III. oddielu, priznanie DMVv25 */
async function dmvBox(rows, save) {
  const yr = S.L.company.year;
  const t = await api('GET', C('/dmv' + (S.dmvPaid != null ? '?paid=' + S.dmvPaid : '')));
  const by = Object.fromEntries(t.rows.map(r => [r.plate, r]));
  const CATS = ['L1e', 'L2e', 'L3e', 'L4e', 'L5e', 'L6e', 'L7e', 'M1', 'M2', 'M3', 'N1', 'N2', 'N3', 'O1', 'O2', 'O3', 'O4'];
  const sel = (r, k, opts, w) => h('select', { style: w ? `width:${w}px` : null, onchange: e => save(r, { [k]: e.target.value }) }, opts.map(([v, x]) => h('option', { value: v, selected: (r[k] ?? '') === v || (!r[k] && v === opts[0][0]) }, x)));
  const inp = (r, k, ph, w) => h('input', { value: r[k] ?? '', placeholder: ph, title: ph, style: `width:${w || 56}px`, onchange: e => save(r, { [k]: e.target.value.trim().replace(',', '.') || null }) });
  const chk = (r, k, x) => h('label', { style: 'white-space:nowrap' }, h('input', { type: 'checkbox', checked: !!r[k], onchange: e => save(r, { [k]: e.target.checked ? 1 : 0 }) }), ' ' + x);
  const base = r => { const c = r.dmv_cat || '', el = r.dmv_fuel === 'el', small = c[0] === 'L' || c === 'M1';
    if (!c || c[0] === 'O') return '';
    if (el && (small || c === 'N1')) return inp(r, 'dmv_kw', 'kW');
    if (small) return inp(r, 'dmv_ccm', 'cm³');
    return [inp(r, 'dmv_weight', 't', 44), ' ', inp(r, 'dmv_axles', 'nápravy', 52), c === 'N3' ? [' ', sel(r, 'dmv_body', [['', 'karoséria'], ['BA', 'BA'], ['BB', 'BB'], ['BC', 'BC'], ['BD', 'BD']], 86)] : null,
      c === 'M3' || c === 'N3' ? [' ', chk(r, 'dmv_air', 'vzduch. pruženie')] : null]; };
  const adj = r => { const x = by[r.plate]; if (!x) return ''; if (x.exempt) return `oslobodené § 4 ods. 1 písm. ${x.exempt})`;
    return x.parts.map(p => tx(`${p.months} mes. × ${fmt(p.r19)}${p.pct ? ` (+${p.pct} %${x.eco ? ', −50 %' : ''}${x.combined ? tx(', kombi −50 %') : ''})` : (x.eco || x.combined ? ' (−50 %)' : '')}`)).join(' + '); };
  const cols = [{ k: 'plate', t: 'EČV', cls: 'acct' },
    { k: 'dmv_cat', t: 'Kategória', f: r => sel(r, 'dmv_cat', [['', '- nevyplnené'], ...CATS.map(c => [c, c])], 104) },
    { k: 'dmv_first_reg', t: 'Prvá evidencia', f: r => r.dmv_cat ? dateIn(r.dmv_first_reg, d => save(r, { dmv_first_reg: d || null })) : '' },
    { k: 'dmv_fuel', t: 'Pohon', f: r => r.dmv_cat && r.dmv_cat[0] !== 'O' ? sel(r, 'dmv_fuel', [['std', 'spaľovací'], ['el', 'len elektrina'], ['hyb', 'hybrid'], ['gas', 'CNG / LNG'], ['h2', 'vodík']], 104) : '' },
    { k: 'b', t: 'Základ dane', f: base },
    { k: 'dmv_pism', t: 'Daňovník § 3', f: r => r.dmv_cat ? sel(r, 'dmv_pism', [['a', 'a) držiteľ'], ['b', 'b) org. zložka'], ['c', 'c) držiteľ zanikol'], ['d', 'd) cudzie vozidlo'], ['e', 'e) zamestnávateľ']], 118) : '' },
    { k: 'dmv_from', t: 'Vznik', f: r => r.dmv_cat ? dateIn(r.dmv_from, d => save(r, { dmv_from: d || null })) : '' },
    { k: 'dmv_to', t: 'Zánik', f: r => r.dmv_cat ? dateIn(r.dmv_to, d => save(r, { dmv_to: d || null })) : '' },
    { k: 'o', t: 'Ostatné', f: r => r.dmv_cat ? [sel(r, 'dmv_exempt', [['', 'bez oslobodenia'], ['b', 'oslob. b) záchranné'], ['c', 'oslob. c) verejná doprava'], ['d', 'oslob. d) poľnohosp.']], 124), ['N', 'O'].includes(r.dmv_cat[0]) ? [' ', chk(r, 'dmv_combined', 'kombi')] : null] : '' },
    { k: 'r13', t: 'Sadzba', num: 1, f: r => by[r.plate] && by[r.plate].r13 != null ? fmt0(by[r.plate].r13) : '' },
    { k: 'adj', t: 'Výpočet', f: r => [adj(r), by[r.plate] && by[r.plate].warning ? h('span', { class: 'tag w' }, by[r.plate].warning) : null] },
    { k: 'r22', t: tx(`Daň ${yr}`), num: 1, f: r => by[r.plate] ? fmt(by[r.plate].r22) : '' }];
  const F = { typ: h('select', {}, h('option', { value: 'R' }, 'riadne'), h('option', { value: 'O' }, 'opravné')), datum: dateIn(new Date().toISOString().slice(0, 10)), vratit: h('input', { type: 'checkbox' }) };
  const paid = h('input', { value: fmt(t.r37), style: 'width:90px;text-align:right', title: `z denníka (MD ${t.accounts.own.join(', ') || t.accounts.zavazok} mínus začiatočný záväzok): ${fmt(t.journal_paid)}`, onchange: e => { S.dmvPaid = e.target.value.trim() === '' ? null : num(e.target.value); vVozidla(); } });
  const q = () => `year=${yr}` + (S.dmvPaid != null ? '&paid=' + S.dmvPaid : '');
  const n = t.next;
  return [h('h3', { style: 'margin:16px 0 8px' }, `Daň z motorových vozidiel ${yr}`),
    h('p', { class: 'hint' }, 'Údaje z osvedčenia o evidencii. Vozidlo bez kategórie do priznania nejde. Vznik a zánik sa vypĺňa len vtedy, keď nastal počas roka: daňová povinnosť vzniká prvým dňom a zaniká posledným dňom toho mesiaca. Zvýšenie sadzby sa počíta po mesiacoch od prvej evidencie, takže v roku môžu byť dve sadzby.'),
    table(cols, rows),
    t.warnings.map(w => h('div', { class: 'warnbox' }, w)),
    t.ended_before.length ? h('div', { class: 'warnbox' }, `Zánik k 31.12.${yr - 1} (§ 8 ods. 7): ${t.ended_before.join(', ')} - do priznania nejdú, podáva sa oznámenie o zániku daňovej povinnosti. `, h('span', { class: 'link', onclick: () => download('GET', C('/export/ozn87.xml?year=' + yr)) }, 'Oznámenie XML (OZN87)')) : null,
    h('div', { class: 'card kpi' }, h('div', {}, h('b', {}, t.r35), h('span', {}, 'vozidiel v priznaní (r. 35)')), h('div', {}, h('b', {}, fmt(t.r36)), h('span', {}, 'daň spolu (r. 36)')),
      h('div', {}, paid, h('span', {}, 'zaplatené preddavky (r. 37)')), h('div', {}, h('b', {}, fmt(t.r38 || -t.r39)), h('span', {}, t.r39 ? 'preplatok (r. 39)' : tx(`na úhradu do ${dsk(t.due)} (r. 38)`))),
      h('div', {}, h('b', {}, fmt(t.r40)), h('span', {}, `predpokladaná daň ${yr + 1} (r. 40), preddavky: ${n.frequency}`))),
    n.schedule.length ? [h('p', { class: 'hint' }, `Preddavky ${yr + 1}: ${fmt(n.advance)} ${n.frequency}, účet správcu dane ako pri úhrade dane, pre trvalý príkaz VS ${n.vs_trvaly_prikaz}.`),
      table([{ k: 'label', t: 'Preddavok' }, { k: 'amount', t: 'Suma', num: 1 }, { k: 'due', t: 'Splatnosť', f: r => dsk(r.due) }, { k: 'vs', t: 'VS' }], n.schedule)] : null,
    h('div', { class: 'bar' }, h('label', {}, 'priznanie', F.typ), h('label', {}, 'dátum vyhlásenia', F.datum), t.r39 ? h('label', {}, F.vratit, ' žiadam vrátiť preplatok') : null,
      h('button', { onclick: () => download('GET', C(`/export/dmv.xml?${q()}&typ=${F.typ.value}&datum=${F.datum.iso}&vratit=${F.vratit.checked ? 1 : 0}`)) }, 'DMV XML pre eDane'),
      t.posted ? h('span', { class: 'link', onclick: () => openDoc(t.posted.id) }, tx(`zaúčtované: ${t.posted.number}`))
        : h('button', { class: 'sec', onclick: async () => { const r = await api('POST', C('/dmv/post?year=' + yr)); toast('Daň zaúčtovaná 531 / 345'); await vVozidla(); openDoc(r.doc_id); } }, `Zaúčtovať daň k 31.12.${yr}`),
      t.payment ? [h('button', { class: 'sec', onclick: () => window.open(withYear('/api/v1' + C('/dmv/payment.pdf?' + q()))) }, 'Úhrada PDF s QR'), payFromSel(), h('button', { class: 'sec', onclick: () => download('GET', C('/dmv/payment.xml?' + q() + payFromQ())) }, 'Príkaz SEPA')] : null)];
}

/* ------------------------------------------------------------------ zmluvy a kalendáre */
async function vZmluvy(sid) {
  const today = new Date().toISOString().slice(0, 10);
  const asOf = S.asOf || today;
  const c = await api('GET', C('/schedules?as_of=' + asOf));
  const s = sid ? await api('GET', C('/schedules/' + sid)) : null;
  const T = c.total;
  const F = {}; const fi = (k, t, val, type) => h('label', {}, t, F[k] = type === 'date' ? dateIn(val) : h('input', { value: val ?? '', type: type || 'text', list: k === 'partner' ? 'dl-partner' : k === 'vehicle' ? 'dl-vehicle' : null }));
  F.kind = h('select', {}, Object.entries(S.L.schedule_kinds).map(([k, v]) => h('option', { value: k }, v)));
  const prevBox = h('div');
  const collect = () => ({ kind: F.kind.value, name: F.name.value, partner: F.partner.value, contract_no: F.cn.value, vs: F.vs.value, start_date: F.start.iso,
    params: { principal: num(F.principal.value), annual_rate: num(F.rate.value), n: +F.n.value, first_due: F.first.iso, down_payment: num(F.down.value) || undefined, residual: num(F.res.value) || undefined,
      monthly: num(F.principal.value), total: num(F.principal.value), vat_rate: num(F.vat.value) || undefined, vat_on_installments: num(F.vat.value) > 0, fee_upfront: num(F.fee.value) || undefined, cost_account: F.cost.value || undefined, vehicle: F.vehicle.value.trim() || undefined } });
  const preview = async () => { const it = await api('POST', C('/schedules/preview'), collect()); prevBox.innerHTML = ''; prevBox.append(h('p', { class: 'hint' }, `${it.length} splátok, spolu ${fmt(it.reduce((a, b) => a + b.total, 0))}, z toho úrok ${fmt(it.reduce((a, b) => a + b.interest, 0))}`), calTable(it.slice(0, 6)), it.length > 6 ? h('p', { class: 'hint' }, '...') : null); };
  const calTable = items => table([{ k: 'seq', t: '#', num: 1, f: r => r.seq }, { k: 'due_date', t: 'Splatnosť', f: r => dsk(r.due_date) }, { k: 'principal', t: 'Istina', num: 1 }, { k: 'interest', t: 'Úrok', num: 1 }, { k: 'fee', t: 'Nájomné/poplatok', num: 1 }, { k: 'vat', t: 'DPH', num: 1 }, { k: 'total', t: 'Splátka', num: 1 }, { k: 'balance_after', t: 'Zostatok', num: 1 },
    { k: 'doc_id', t: 'Predpis', f: r => r.doc_id > 0 ? h('span', { class: 'link', onclick: () => openDoc(r.doc_id) }, 'doklad') : '' }, { k: 'paid_entry_id', t: 'Úhrada', f: r => r.paid_entry_id ? 'z banky' : '' }], items, { rowClass: r => r.due_date <= asOf ? '' : 'future' });
  const saveNew = async () => { const d = collect(); if (!d.name) return toast('Chýba názov', true); const r = await api('POST', C('/schedules'), d); if (S.schedPre) { await api('POST', C('/links'), { obj: 'schedule', obj_id: r.id, doc_id: S.schedPre.doc_id }); S.schedPre = null; } toast(tx('Zmluva uložená') + (r.initial_doc_id ? tx(', úvodné zaúčtovanie čaká ako návrh') : '')); await loadLookups(); nav(); vZmluvy(r.id); };
  main(ehead('Zmluvy s kalendárom: úvery, lízingy, časové rozlíšenie', [], [
    h('label', {}, 'stav k', dateIn(asOf, d => { S.asOf = d; vZmluvy(sid); })),
    h('button', { class: 'sec', onclick: async () => { const r = await api('POST', C('/schedules/post-due?upto=' + asOf)); toast(`Zaúčtovaných predpisov: ${r.posted_documents}`); vZmluvy(sid); } }, `Zaúčtovať splatné do ${dsk(asOf)}`),
    h('button', { title: 'Insert', onclick: enewOpen }, 'Nová zmluva')]),
    h('p', { class: 'hint' }, 'Celý kalendár je uložený mimo denníka. Do denníka ide predpis splátky ku dňu splatnosti (úrok 562, nájomné 518, rozpúšťanie 381) a na konci roka alikvotný úrok. Budúce úroky a nájomné sa neúčtujú - vidno ich tu, v poznámkach a vo výhľade výsledku.'),
    enew('Nová zmluva', [
      h('div', { class: 'fgrid' }, h('label', {}, 'Druh', F.kind), (x => (x.classList.add('w2'), x))(fi('name', 'Názov')), (x => (x.classList.add('w2'), x))(fi('partner', 'Partner')), fi('cn', 'Číslo zmluvy'), fi('vs', 'VS splátok'), fi('start', 'Začiatok', today, 'date'),
        (x => (x.classList.add('w2'), x))(fi('principal', 'Istina / mesačné nájomné / suma na rozlíšenie')), fi('rate', 'Úrok % p. a.'), fi('n', 'Počet splátok', 36), fi('first', 'Prvá splátka', today, 'date'), fi('down', 'Akontácia / mimoriadna splátka'), fi('res', 'Zostatková hodnota'), fi('vat', 'DPH % na splátkach', ''), fi('fee', 'Poplatok vopred'), fi('cost', 'Nákladový účet', ''), fi('vehicle', 'Vozidlo (EČV) pri nájme auta', '')),
      h('div', { class: 'bar' }, h('button', { 'data-key': 'post', onclick: saveNew }, 'Uložiť zmluvu'), h('button', { class: 'sec', onclick: preview }, 'Náhľad kalendára'), h('button', { class: 'sec', 'data-key': 'esc' }, 'Zavrieť'),
        h('span', { class: 'hint' }, 'Presný kalendár od banky sa dá poslať cez API v poli items (dátum, istina, úrok, poplatok, DPH).')), prevBox], !c.rows.length || !!S.schedPre),
    c.rows.length ? h('div', { class: 'card kpi' }, h('div', {}, h('b', {}, fmt(T.do_1r)), h('span', {}, 'istina splatná do 1 roka')), h('div', {}, h('b', {}, fmt(T.od_1_do_5r)), h('span', {}, 'od 1 do 5 rokov')), h('div', {}, h('b', {}, fmt(T.nad_5r)), h('span', {}, 'nad 5 rokov')),
      h('div', {}, h('b', {}, fmt(T.buduce_uroky)), h('span', {}, 'budúce úroky (mimo účtovníctva)')), h('div', {}, h('b', {}, fmt(T.buduce_najomne)), h('span', {}, 'budúce nájomné z operatívneho lízingu')), h('div', {}, h('b', {}, fmt(T.cash_12m)), h('span', {}, 'úhrady v najbližších 12 mes.'))) : null,
    !c.rows.length ? h('div', { class: 'empty' }, 'Zatiaľ žiadna zmluva. Prvú založíš tlačidlom Nová zmluva alebo klávesom Insert.') : elist([{ k: 'name', t: 'Zmluva', f: r => h('span', { class: 'link' }, r.name) }, { k: 'kind_name', t: 'Druh' }, { k: 'partner', t: 'Partner' }, { k: 'remaining', t: 'Zostáva splátok', num: 1, f: r => r.remaining }, { k: 'next_due', t: 'Najbližšia', f: r => dsk(r.next_due) },
      { k: 'do_1r', t: 'Istina do 1 r.', num: 1 }, { k: 'od_1_do_5r', t: '1 - 5 r.', num: 1 }, { k: 'buduce_uroky', t: 'Budúce úroky', num: 1 }, { k: 'buduce_najomne', t: 'Budúce nájomné', num: 1 }], c.rows, { onRow: r => vZmluvy(r.id), rowClass: r => r.id === sid ? 'sel' : '' }),
    s ? [h('div', { class: 'bar', style: 'margin-top:16px' }, h('h3', { style: 'margin:0;flex:1' }, tx(`${s.name} - ${s.partner || ''} (zmluva ${s.contract_no || '-'}, VS ${s.vs || '-'})`)),
      ['loan', 'fin_lease'].includes(s.kind) ? h('button', { class: 'sec', onclick: async () => { const r = await api('POST', C(`/schedules/${sid}/year-end`)); r.doc_id ? (toast('Návrh alikvotného úroku vytvorený'), nav(), openDoc(r.doc_id)) : toast('Niet čo rozlišovať'); } }, `Alikvotný úrok k 31.12.${S.L.company.year} (návrh)`) : null,
      canPost() ? h('button', { class: 'sec', title: 'Predčasné splatenie, odstúpenie alebo chybný kalendár: nezaúčtované splátky po zvolenom dni sa odstránia, zmluva vypadne z predpisov a prehľadov. Zostatok záväzku treba doúčtovať ručne.',
        onclick: async () => { const d = prompt(tx('Deň ukončenia zmluvy (splátky po tomto dni sa z kalendára odstránia):'), dsk(today)); if (!d) return; const iso = parseDate(d, S.L.company.year); if (!iso) return toast('Neplatný dátum', true);
          const r = await api('POST', C(`/schedules/${sid}/end`), { date: iso }, false, { ver: s.ver, reload: () => vZmluvy(sid) }); toast(tx(`Zmluva ukončená, odstránené splátky: ${r.removed_items}`)); vZmluvy(); } }, 'Ukončiť zmluvu') : null,
      canPost() ? h('button', { class: 'sec', title: 'Len zmluva, z ktorej nie je nič zaúčtované (omyl, duplicita). Návrh úvodného zaúčtovania sa zmaže s ňou.',
        onclick: async () => { if (!confirm(tx(`Zmazať zmluvu ${s.name}?`))) return; await api('DELETE', C(`/schedules/${sid}`), undefined, false, { ver: s.ver, reload: () => vZmluvy(sid) }); toast('Zmluva zmazaná'); nav(); vZmluvy(); } }, 'Zmazať zmluvu') : null), calTable(s.items)] : null);
  if (sid) $('#main').append(await linkBox('schedule', sid));
  else if (S.schedPre) $('#main').prepend(h('div', { class: 'note' }, h('b', {}, tx('Doklad zo schránky: ')), S.schedPre.number + '. ', 'Nová zmluva, ktorú teraz uložíš, si tento doklad pripojí.'));
}

/* ------------------------------------------------------------------ nastavenia */
// Používatelia a prístupy (správca kancelárie): kto sa smie prihlásiť, kto je správca a akú rolu má pri tejto firme.
function usersCard(users) {
  if (!isAdmin()) return null;
  const U = {}, single = S.me && S.me.mode === 'single', roles = (S.me && S.me.roles) || {}, again = () => vNastavenia();
  const here = u => (u.companies.find(x => x.company_id === S.cid) || {}).role || '';
  const cols = [{ k: 'name', t: 'Meno', f: u => h('span', { class: u.active ? '' : 'hint', title: u.active ? null : 'Vypnutý používateľ sa neprihlási' }, u.name) }, { k: 'login', t: 'Prihlasovacie meno' },
    single ? null : { k: 'email', t: 'E-mail', f: u => h('input', { value: u.email || '', placeholder: 'bez e-mailu', style: 'width:170px', title: 'Na túto adresu chodí kód pri prihlásení z nového zariadenia a odkaz pri zabudnutom hesle. Bez adresy sa používateľ prihlasuje len heslom.',
      onchange: async e => { try { await api('PATCH', `/users/${u.id}`, { email: e.target.value }); toast('E-mail uložený'); } catch (x) { } again(); } }) },
    { k: 'admin', t: 'Správca', f: u => h('input', { type: 'checkbox', checked: !!u.admin, title: 'Správca vidí všetky firmy a spravuje používateľov, kľúče a zálohy', onchange: async e => { try { await api('PATCH', `/users/${u.id}`, { admin: e.target.checked }); } catch (x) { } again(); } }) },
    single ? null : { k: 'add_companies', t: 'Zakladá firmy', f: u => u.admin ? h('span', { class: 'hint' }, 'áno') : h('input', { type: 'checkbox', checked: !!u.add_companies, title: 'Používateľ smie založiť novú firmu. Pri nej je účtovníkom a okrem neho ju vidí len správca - nikomu ďalšiemu sa sama nepriradí.', onchange: async e => { try { await api('PATCH', `/users/${u.id}`, { add_companies: e.target.checked }); toast('Uložené'); } catch (x) { } again(); } }) },
    { k: 'role', t: 'Rola pri tejto firme', f: u => u.admin ? h('span', { class: 'hint' }, 'všetky firmy') : h('select', { onchange: async e => { await api('PUT', `/users/${u.id}/companies/${S.cid}`, { role: e.target.value || null }); toast('Prístup uložený'); again(); } },
      h('option', { value: '' }, 'bez prístupu'), Object.entries(roles).map(([k, t]) => h('option', { value: k, selected: here(u) === k }, t))) },
    { k: 'n', t: 'Firmy', f: u => u.admin ? '' : h('span', { title: u.companies.map(x => x.name).join(', ') }, u.companies.length) },
    { k: 'x', t: '', cls: 'nw', f: u => h('span', {}, h('button', { class: 'sec', onclick: async () => { const p = prompt(tx(`Nové heslo pre ${u.name} (aspoň 10 znakov). Používateľ bude odhlásený zo všetkých zariadení.`)); if (!p) return; await api('PATCH', `/users/${u.id}`, { password: p }); toast('Heslo zmenené'); } }, 'Heslo'),
      h('button', { class: 'sec', onclick: async () => { await api('PATCH', `/users/${u.id}`, { active: !u.active }); again(); } }, u.active ? 'Vypnúť' : 'Zapnúť'),
      h('button', { class: 'danger', onclick: async () => { if (!confirm(tx(`Zmazať používateľa ${u.name}? Jeho meno ostane pri dokladoch, ktoré zaúčtoval.`))) return; await api('DELETE', `/users/${u.id}`); if (users.length === 1) location.reload(); else again(); } }, 'Zmazať'),
      u.devices ? h('button', { class: 'sec', title: 'Zapamätané prehliadače, z ktorých sa používateľ prihlasuje bez kódu z e-mailu', onclick: async () => { if (!confirm(tx(`Zabudnúť zapamätané zariadenia používateľa ${u.name}? Pri najbližšom prihlásení dostane na e-mail nový kód.`))) return; await api('PATCH', `/users/${u.id}`, { forget_devices: true }); toast('Zariadenia zabudnuté'); again(); } }, tx(`Zariadenia: ${u.devices}`)) : null) }].filter(Boolean);
  const add = async () => {
    await api('POST', '/users', { name: U.name.value, login: U.login.value, password: U.pwd.value, admin: U.admin.checked, email: U.email.value });
    if (single) { alert(tr('Prihlasovanie je zapnuté. Prihlás sa menom a heslom, ktoré si práve zadal.')); location.reload(); } else again();
  };
  return h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Používatelia a prístupy'),
    single ? h('div', { class: 'warnbox' }, 'Prihlasovanie je vypnuté: program pustí každého, kto ho otvorí na tomto počítači. Založením prvého používateľa (bude správcom) sa prihlasovanie zapne - dnu sa potom dostane len ten, kto má meno a heslo, a každý vidí len firmy, ktoré má priradené.') : null,
    users.length ? table(cols, users) : null,
    h('div', { class: 'bar', style: 'margin-top:8px' }, U.name = h('input', { placeholder: 'meno a priezvisko' }), U.login = h('input', { placeholder: 'prihlasovacie meno', style: 'width:140px', autocomplete: 'off' }), U.email = h('input', { placeholder: 'e-mail', style: 'width:170px', autocomplete: 'off' }),
      U.pwd = h('input', { type: 'password', placeholder: 'heslo (aspoň 10 znakov)', autocomplete: 'new-password' }), h('label', { style: single ? 'display:none' : '' }, U.admin = h('input', { type: 'checkbox' }), ' správca'),
      h('button', { 'data-key': single ? null : 'post', onclick: add }, single ? 'Založiť správcu a zapnúť prihlasovanie' : 'Pridať používateľa')),      // zapnutie prihlasovania len kliknutím
    single ? null : h('label', { style: 'display:block;margin-top:8px' }, h('input', { type: 'checkbox', checked: !!S.L.company.client_books, onchange: async e => { await api('PATCH', C(''), { client_books: e.target.checked ? 1 : 0 }); await loadLookups(); toast('Uložené'); } }),
      ' Klient - majiteľ vidí pri tejto firme aj denník a hlavnú knihu (inak len svoje faktúry, doklady, úhrady a prehľad)'));
}

/* Účtovná kancelária firmy (app/offices.py): pole ponúka kancelárie, ktoré už firmy majú, aby mala každá jeden tvar názvu. Pri zapnutom prihlasovaní
   sa na ňu program pri zakladaní firmy pýta; neskôr ju mení len správca. */
const OFFICE_TITLE = 'Kancelária, ktorá má s klientom zmluvu a fakturuje mu - nie ten, kto účtovníctvo robí. Podľa nej sa sčítava čítanie dokladov modelom, počet firiem a zapína meranie času práce (Nastavenia - Kancelária).';
function officeList() {
  const dl = h('datalist', { id: 'dl-office' });
  if (!(S.me && S.me.mode === 'login') || isAdmin() || mayAddCompany())       // zoznam je pre toho, kto kanceláriu firme smie určiť; ostatní sa nepýtajú (pole majú len na čítanie)
    fetch('/api/v1/offices', { headers: hdrs('/offices') }).then(r => r.ok ? r.json() : []).then(list => list.forEach(o => dl.append(h('option', { value: o })))).catch(() => {});
  return dl;
}
const officeAsked = () => !!(S.me && S.me.mode === 'login');
function officeMissing(input) { if (!officeAsked() || input.value.trim()) return false; input.focus(); toast('Chýba účtovná kancelária, pre ktorú sa firma vedie', true); return true; }

// Prvé spustenie: vlastná firma alebo ukážková. Firma sa zapíše až tlačidlom; údaje z registrov sa načítajú len na požiadanie.
function welcomeScreen() {
  document.body.classList.add('login');
  const N = {}, now = new Date(), y = now.getMonth() < 6 ? now.getFullYear() - 1 : now.getFullYear();       // v prvom polroku sa spravidla uzatvára minulý rok
  const inp = (k, t, cls, extra = {}) => h('label', { class: cls || '' }, t, N[k] = h('input', { id: 'w-' + k, ...extra }));
  const vatShow = () => { N.icWrap.style.display = N.vat.value ? '' : 'none'; };
  const fetchIco = async () => { const ico = N.ico.value.replace(/\D/g, ''); if (ico.length !== 8) { N.ico.focus(); return toast('IČO má mať 8 číslic', true); }
    let r; try { r = await api('GET', '/lookup/ico/' + ico); } catch (e) { return; }
    if (r.error) return toast(r.error, true);
    const m = /^(.*?)\s+(\d\S*)$/.exec(r.street || '') || [null, r.street || '', ''];
    const put = (k, v) => { if (v) N[k].value = v; };
    put('name', r.name); put('dic', r.dic); put('street', m[1]); put('street_no', m[2]); put('zip', r.zip); put('city', r.city);
    if (r.founded && +r.founded.slice(0, 4) >= y) N.founded.iso = r.founded;
    if (r.ic_dph) { N.vat.value = 'M'; N.ic_dph.value = r.ic_dph; vatShow(); }
    toast('Údaje z registrov sú vo formulári - skontroluj ich'); };
  const save = async () => { if (!N.name.value.trim()) { N.name.focus(); return toast('Chýba názov firmy', true); }
    if (N.founded.value.trim() && !N.founded.iso) { N.founded.focus(); return toast('Neplatný dátum - zadaj DD.MM.RRRR', true); }
    const v = k => N[k].value.trim() || null, year = +N.year.value || y;
    let r; try { r = await api('POST', '/companies', { name: v('name'), ico: v('ico'), dic: v('dic'), ic_dph: N.vat.value ? v('ic_dph') : null, vat_payer: N.vat.value ? 1 : 0, vat_period: N.vat.value || 'M',
      street: v('street'), street_no: v('street_no'), zip: v('zip'), city: v('city'), year, founded: N.founded.iso || null }); } catch (e) { return; }
    document.body.classList.remove('login'); S.view = 'nastavenia'; S.tab.nastavenia = N.founded.iso && +N.founded.iso.slice(0, 4) === year ? 'firma' : 'obdobie'; location.hash = ''; rememberCid(r.id); await boot(); go('nastavenia', S.tab.nastavenia); };
  main(h('div', { style: 'max-width:760px;margin:40px auto' }, h('h2', { style: 'margin:0 0 4px' }, 'Vitaj'),
    h('p', { class: 'hint' }, 'Začni vlastnou firmou, alebo si najprv pozri ukážkovú s vymyslenými dokladmi. Obe môžu byť v programe naraz.'),
    h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Založiť moju firmu'),
      h('div', { class: 'fgrid' }, inp('ico', 'IČO', '', { inputmode: 'numeric' }), h('label', {}, tx('\u00a0'), h('button', { class: 'sec', id: 'w-lookup', onclick: fetchIco }, 'Načítať z registrov')), inp('name', 'Názov', 'w2'),
        inp('dic', 'DIČ', '', { inputmode: 'numeric' }), inp('street', 'Ulica'), inp('street_no', 'Číslo'), inp('zip', 'PSČ'), inp('city', 'Obec'),
        h('label', {}, 'DPH', N.vat = h('select', { id: 'w-vat', onchange: () => vatShow() }, [['', 'neplatiteľ'], ['M', 'platiteľ, mesačne'], ['Q', 'platiteľ, štvrťročne']].map(([k, t]) => h('option', { value: k }, t)))),
        N.icWrap = h('label', { style: 'display:none' }, 'IČ DPH', N.ic_dph = h('input', { id: 'w-ic_dph' })),
        inp('year', 'Účtovný rok', '', { value: y, inputmode: 'numeric' }), h('label', {}, 'Deň vzniku firmy', N.founded = dateIn(''))),
      h('p', { class: 'hint' }, 'Deň vzniku je dôležitý, ak firma vznikla v účtovnom roku: prvé obdobie sa začína týmto dňom a minimálna daň sa neplatí. Tlačidlo Načítať z registrov pošle IČO Štatistickému úradu, Registru účtovných závierok a VIES.'),
      h('div', { class: 'bar' }, h('button', { 'data-key': 'post', id: 'w-save', onclick: save }, 'Založiť firmu'))),
    h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Ukážková firma'), h('p', { class: 'hint' }, 'Vymyslená firma s faktúrami, bankou, majetkom a DPH. Dá sa kedykoľvek zmazať v Nastaveniach.'),
      h('button', { class: 'sec', id: 'w-demo', onclick: async () => { try { await api('POST', '/demo'); } catch (e) { return; } location.reload(); } }, 'Otvoriť ukážkovú firmu'))));
  N.ico.focus();
}

// Nová firma pre používateľa s právom zakladať firmy (Moje firmy a prvé prihlásenie bez firmy). Správca má tú istú kartu v Nastavenia - Kancelária.
function newCompanyCard(open) {
  const N = {}, y = new Date().getFullYear();
  const save = async () => { if (!N.name.value.trim()) { N.name.focus(); return toast('Chýba názov firmy', true); }
    if (officeMissing(N.office)) return;
    let r; try { r = await api('POST', '/companies', { name: N.name.value.trim(), ico: N.ico.value.trim() || null, ic_dph: N.ic.value.trim() || null, vat_payer: N.ic.value.trim() ? 1 : 0, year: +N.year.value || y, office: N.office.value.trim() || null }); } catch (e) { return; }
    S.view = 'nastavenia'; useCompany(r.id); };
  return enew('Nová firma', [h('div', { class: 'fgrid' }, h('label', { class: 'w3' }, 'Názov', N.name = h('input', {})), h('label', {}, 'IČO', N.ico = h('input', { inputmode: 'numeric' })),
      h('label', {}, 'IČ DPH', N.ic = h('input', { placeholder: 'prázdne = neplatiteľ' })), h('label', {}, 'Účtovný rok', N.year = h('input', { value: y, inputmode: 'numeric' })),
      h('label', { class: 'w2' }, 'Účtovná kancelária', N.office = h('input', { id: 'nc-office', list: 'dl-office', title: OFFICE_TITLE })), officeList()),
    h('p', { class: 'hint' }, 'Firmu, ktorú založíš, vidíš len ty a správca kancelárie. Ostatné údaje (adresa, DIČ, banka) doplníš po založení v Nastaveniach firmy.'),
    h('div', { class: 'bar' }, h('button', { 'data-key': 'post', onclick: save }, 'Založiť firmu'), open ? null : h('button', { class: 'sec', 'data-key': 'esc' }, 'Zavrieť'))], open);
}

/* ------------------------------------------------------------------ Moje firmy: prehľad naprieč firmami */
// Zmena vlastného hesla: doterajšie heslo, nové dvakrát. Ostatné zariadenia sa po zmene odhlásia.
function vHeslo() {
  closePane();
  const f = t => h('input', { type: 'password', autocomplete: t, style: 'width:260px' }), o = f('current-password'), n1 = f('new-password'), n2 = f('new-password');
  main(h('h3', {}, 'Zmena hesla'), h('form', { class: 'f', style: 'flex-direction:column;align-items:flex-start;gap:8px', onsubmit: async e => { e.preventDefault();
      if (n1.value !== n2.value) return toast('Nové heslo sa v oboch poliach nezhoduje', true);
      await api('POST', '/me/password', { old: o.value, new: n1.value }); toast('Heslo je zmenené, ostatné zariadenia sú odhlásené'); go(S.view || 'firmy'); } },
    h('label', {}, 'Doterajšie heslo', o), h('label', {}, 'Nové heslo (aspoň 10 znakov)', n1), h('label', {}, 'Nové heslo ešte raz', n2),
    h('div', { class: 'bar' }, h('button', { 'data-key': 'post' }, 'Zmeniť heslo'), h('button', { type: 'button', class: 'sec', onclick: () => go(S.view || 'firmy') }, 'Späť'))));
  o.focus();
}

// Jeden riadok za firmu, najprv tie, kde horí termín DPH, potom podľa počtu čakajúcich dokladov. Šípky = pohyb, Enter = otvoriť firmu na Dokladoch.
/* ------------------------------------------------------------------ doklady e-mailom (app/mailbox.py, automatizácia 8 a 9)
   Zadržaná správa: prišla na adresu firmy od odosielateľa, ktorý nie je jej používateľom ani v zozname firmy, alebo jej príloha čaká na heslo.
   Účtovník rozhodne tromi tlačidlami; kým nerozhodne, prílohy program nečíta. refresh = obrazovka, ktorá zoznam ukazuje (Doklady, Nastavenia). */
const MAIL_WHY = { sender: 'odosielateľ nie je v zozname firmy', unsigned: 'adresa odosielateľa môže byť sfalšovaná', password: 'príloha je chránená heslom', no_code: 'v adrese nie je kód firmy', unknown_code: 'kód v adrese nepatrí žiadnej firme', ico_twice: 'IČO z adresy majú dve firmy', no_files: 'bez príloh' };
const mailWhen = s => s ? `${dsk(s.slice(0, 10))} ${s.slice(11, 16)}` : '';
const mailFrom = m => h('span', {}, m.sender_name ? [document.createTextNode(m.sender_name), h('br')] : null, h('span', { class: m.sender_name ? 'hint' : '' }, document.createTextNode(m.sender || '')));
const mailFiles = m => (m.files || []).map(f => h('div', {}, document.createTextNode(f.name), (f.docs || []).map(d => h('span', { class: 'tag ok', style: 'margin-left:6px' }, document.createTextNode(d.number || ''))),
  f.error ? h('div', { class: 'hint', style: 'color:var(--bad)' }, tr(f.error)) : null));
const mailCopy = a => h('span', { class: 'link acct', title: 'Kopírovať adresu', onclick: () => navigator.clipboard.writeText(a).then(() => toast('Adresa skopírovaná')) }, document.createTextNode(a));
function mailHeld(box, refresh) {
  if (!box || !(box.held || []).length || !canPost()) return null;
  const act = async (m, path, body, msg) => { try { const r = await api('POST', C(`/mailbox/${m.id}/${path}`), body); if (r && r.state === 'held') return toast('Príloha je stále chránená heslom - doplň heslo k výpisom pri bankovom účte (Nastavenia - Banka a pokladnice)', true); } catch (e) { return; } toast(msg); refresh(); };
  return h('div', { class: 'card', id: 'mailheld' }, h('h3', { style: 'margin-top:0' }, tx(`E-maily, ktoré čakajú na rozhodnutie: ${box.held.length}`)),
    h('p', { class: 'hint' }, 'Správa prišla na adresu firmy od odosielateľa, ktorý nie je jej používateľom ani v zozname povolených adries, alebo jej príloha čaká na heslo. Kým nerozhodneš, jej prílohy program nečíta a v dokladoch nie sú.'),
    box.held.some(m => m.reason === 'unsigned') && h('p', { class: 'hint', id: 'mail-unsigned' }, 'Adresa môže byť sfalšovaná: odosielateľa program pozná, ale správa nemá platný podpis (DKIM) jeho domény. Ak si nie si istý, opýtaj sa ho, či ju poslal; až potom ju prevezmi.'),
    table([{ k: 'received', t: 'Prijaté', cls: 'nw', f: m => mailWhen(m.received) }, { k: 'sender', t: 'Odosielateľ', f: mailFrom }, { k: 'subject', t: 'Predmet', f: m => document.createTextNode(m.subject || '') },
      { k: 'files', t: 'Prílohy', f: mailFiles }, { k: 'why', t: 'Prečo čaká', f: m => h('span', { class: 'tag w' }, MAIL_WHY[m.reason] || m.reason || '') },
      { k: 'x', t: '', cls: 'nw', f: m => h('span', { class: 'bar', style: 'gap:6px' },
        m.reason === 'password' ? h('button', { 'data-mail': 'again', title: 'Po doplnení hesla k výpisom pri bankovom účte', onclick: () => act(m, 'release', {}, 'Správa prevzatá do dokladov') }, 'Prevziať znova')
          : m.reason === 'unsigned' ? h('button', { 'data-mail': 'once', title: 'Prevezme prílohy tejto správy; ďalšia nepodpísaná správa sa znova zadrží', onclick: () => act(m, 'release', {}, 'Správa prevzatá do dokladov') }, 'Prevziať správu')
          : [h('button', { 'data-mail': 'approve', title: 'Prevezme správu a pridá odosielateľa do zoznamu firmy: jeho ďalšie správy už prejdú samy', onclick: () => act(m, 'release', { add_sender: true }, 'Odosielateľ schválený, správa prevzatá do dokladov') }, 'Schváliť odosielateľa'),
            h('button', { class: 'sec', 'data-mail': 'once', title: 'Prevezme prílohy tejto správy; ďalšia správa od toho istého odosielateľa sa znova zadrží', onclick: () => act(m, 'release', {}, 'Správa prevzatá do dokladov') }, 'Len túto správu')],
        h('button', { class: 'sec', 'data-mail': 'discard', title: 'Do dokladov nepôjde nič. V poštovej schránke správa ostáva v priečinku Zadrzane.', onclick: () => { if (confirm(tx(`Zahodiť správu od ${m.sender}? Jej prílohy sa do dokladov nedostanú.`))) act(m, 'discard', undefined, 'Správa zahodená'); } }, 'Zahodiť')) }], box.held));
}
// Nezaradené správy (Moje firmy; správca všetky, účtovník tie, ktoré poslal sám): odosielateľ je z kancelárie, ale z adresy nie je jasná firma
function mailLoose(post, firms, refresh) {
  if (!post || !(post.unassigned || []).length) return null;
  const pick = m => m._c = h('select', { style: 'max-width:240px' }, h('option', { value: '' }, 'firma...'), firms.map(f => h('option', { value: f.id }, document.createTextNode(f.name + (f.ico ? ' ' + f.ico : '')))));
  const assign = async m => { if (!m._c.value) { m._c.focus(); return toast('Vyber firmu, ktorej správa patrí', true); } try { await api('POST', `/mailbox/${m.id}/assign`, { company_id: +m._c.value }); } catch (e) { return; } toast('Správa priradená firme a prevzatá do dokladov'); refresh(); };
  const drop = async m => { if (!confirm(tx(`Zahodiť správu od ${m.sender}? Jej prílohy sa do dokladov nedostanú.`))) return; try { await api('POST', `/mailbox/${m.id}/discard`); } catch (e) { return; } toast('Správa zahodená'); refresh(); };
  return h('div', { class: 'card', id: 'mailloose' }, h('h3', { style: 'margin-top:0' }, tx(`Nezaradené e-maily s dokladmi: ${post.unassigned.length}`)),
    h('p', { class: 'hint' }, 'Z adresy správy nie je jasné, ktorej firme patrí: chýba IČO pred zavináčom, je v ňom preklep, alebo to isté IČO majú dve firmy. Vyber firmu a prílohy pôjdu do jej dokladov.'),
    table([{ k: 'received', t: 'Prijaté', cls: 'nw', f: m => mailWhen(m.received) }, { k: 'sender', t: 'Odosielateľ', f: mailFrom }, { k: 'subject', t: 'Predmet', f: m => document.createTextNode(m.subject || '') },
      { k: 'files', t: 'Prílohy', f: mailFiles }, { k: 'why', t: 'Prečo čaká', f: m => h('span', { class: 'tag w' }, MAIL_WHY[m.reason] || m.reason || '') },
      { k: 'x', t: '', cls: 'nw', f: m => h('span', { class: 'bar', style: 'gap:6px' }, pick(m), h('button', { 'data-mail': 'assign', onclick: () => assign(m) }, 'Priradiť'), h('button', { class: 'sec', 'data-mail': 'discard', onclick: () => drop(m) }, 'Zahodiť')) }], post.unassigned));
}
// Karta firmy (Nastavenia - Integrácie): adresa firmy, kto smie posielať, zadržané a posledné správy
function mailCompanyCard(box, refresh) {
  if (!box) return null;
  const A = {}, edit = canPost();
  const add = async e => { e.preventDefault(); if (!A.addr.value.trim()) return A.addr.focus(); try { await api('POST', C('/mailbox/senders'), { address: A.addr.value, note: A.note.value }); } catch (x) { return; } toast('Adresa pridaná'); refresh(); };
  const RES = { taken: ['prevzatá', 'ok'], empty: ['bez príloh', ''], discarded: ['zahodená', ''] };
  return h('div', { class: 'card', id: 'mailco' }, h('h3', { style: 'margin-top:0' }, 'Doklady e-mailom'),
    !box.configured ? h('p', { class: 'hint' }, 'Príjem dokladov e-mailom nie je na serveri nastavený (Nastavenia - Kancelária, karta Príjem dokladov e-mailom).')
      : [h('div', { class: 'tr' }, h('span', {}, 'Adresa firmy na doklady'), h('b', { id: 'mailaddr' }, mailCopy(box.address))),
        h('p', { class: 'hint' }, 'Na túto adresu sa posielajú doklady ako prílohy: PDF, fotky, e-faktúry XML, výpisy camt.053 a archívy. Stačí aj kópia alebo skrytá kópia. Prílohy idú do schránky dokladov tak, akoby ich niekto nahral; výpis sa prijme len z bankového účtu firmy a vždy ako návrh. Odosielateľovi program neodpovedá.')],
    h('h4', { style: 'margin:12px 0 4px' }, 'Kto smie posielať'),
    h('p', { class: 'hint' }, (box.users || []).length ? [tx('Používatelia s prístupom k firme: '), document.createTextNode(box.users.join(', ')), tx('. Ďalšie adresy (dodávateľ, banka) pridaj sem; celá doména sa píše so zavináčom na začiatku (@banka.sk). Správa od inej adresy sa zadrží a čaká na rozhodnutie.')]
      : 'Adresy, z ktorých firma prijíma doklady bez zadržania (dodávateľ, banka); celá doména sa píše so zavináčom na začiatku (@banka.sk). Správa od inej adresy sa zadrží a čaká na rozhodnutie.'),
    (box.senders || []).length ? table([{ k: 'address', t: 'Adresa alebo doména', cls: 'acct', f: r => document.createTextNode(r.address) }, { k: 'note', t: 'Poznámka', f: r => r.note === 'schválené pri prevzatí správy' ? tr('schválené pri prevzatí správy') : document.createTextNode(r.note || '') }, { k: 'by', t: 'Pridal', f: r => document.createTextNode(r.by || '') },
      { k: 'x', t: '', f: r => !edit ? '' : h('span', { class: 'link', title: 'Odobrať adresu', onclick: async () => { if (!confirm(tx(`Odobrať adresu ${r.address}? Ďalšie správy z nej sa zadržia.`))) return; try { await api('DELETE', C('/mailbox/senders?address=' + encodeURIComponent(r.address))); } catch (e) { return; } refresh(); } }, '×') }], box.senders) : null,
    edit ? h('form', { class: 'bar', style: 'margin-top:8px', onsubmit: add }, A.addr = h('input', { id: 'mailsender', placeholder: 'adresa alebo @doména', style: 'width:230px' }), A.note = h('input', { placeholder: 'poznámka (kto to je)', style: 'width:200px' }), h('button', { 'data-key': 'post' }, 'Pridať adresu')) : null,
    mailHeld(box, refresh),
    (box.recent || []).length ? h('details', { style: 'margin-top:12px' }, h('summary', { style: 'cursor:pointer' }, tx(`Posledné správy (${box.recent.length})`)),
      table([{ k: 'received', t: 'Prijaté', cls: 'nw', f: m => mailWhen(m.received) }, { k: 'sender', t: 'Odosielateľ', f: mailFrom }, { k: 'subject', t: 'Predmet', f: m => document.createTextNode(m.subject || '') }, { k: 'files', t: 'Prílohy a doklady', f: mailFiles },
        { k: 'state', t: 'Výsledok', f: m => h('span', { class: 'tag ' + (RES[m.state] || ['', ''])[1], title: m.by && m.by !== 'program' ? tx(`rozhodol(a) ${m.by}`) : null }, (RES[m.state] || [m.state])[0]) }], box.recent)) : null);
}
// Karta kancelárie (Nastavenia - Kancelária, správca): stav schránky, beh hneď, nezaradené správy, miesto v schránke a čistenie na pokyn
function mailOfficeCard(post, refresh) {
  if (!post) return null;
  const R = post.result || {}, D = {}, spot = h('span', { class: 'hint', id: 'mailboxstat' }, post.configured ? 'zisťujem stav schránky...' : '');
  const run = async e => { e.target.disabled = true; let r; try { r = await api('POST', '/mailbox/fetch'); } catch (x) { return refresh(); }
    toast(tx(`Prevzaté správy: ${r.taken}, doklady: ${r.docs}, zadržané: ${r.held}, nezaradené: ${r.unassigned}, ignorované: ${r.ignored}`)); refresh(); };
  const clean = async () => { const n = +D.days.value; if (!(n >= 7)) { D.days.focus(); return toast('Najmenej 7 dní - novšie spracované správy v schránke ostávajú', true); }
    if (!confirm(tx(`Zmazať z poštovej schránky spracované správy staršie ako ${n} dní? Doklady v programe ostávajú; zadržaných a nezaradených správ sa to netýka. V schránke sa to nedá vrátiť.`))) return;
    let r; try { r = await api('POST', '/mailbox/clean', { days: n }); } catch (e) { return; } toast(tx(`Zmazané správy v schránke: ${r.deleted}`)); refresh(); };
  if (post.configured) setTimeout(async () => { let b; try { b = await (await fetch('/api/v1/mailbox/box', { headers: hdrs('/mailbox/box') })).json(); } catch (e) { return; }
    if (!document.body.contains(spot)) return;
    spot.textContent = b.error ? tx(`Schránka neodpovedá: ${b.error}`) : tx(`V schránke je spracovaných správ: ${b.processed}`) + (b.quota_kb ? tx(`, zaplnenie schránky ${Math.round(b.quota_used_kb / 1024)} z ${Math.round(b.quota_kb / 1024)} MB`) : ''); }, 0);
  return h('div', { class: 'card', id: 'mailoffice' }, h('h3', { style: 'margin-top:0' }, 'Príjem dokladov e-mailom'),
    !post.configured ? h('div', { class: 'warnbox' }, 'Schránka na príjem dokladov nie je nastavená. Nastavuje sa na serveri v súbore s prostredím (DENNIK_INBOX_HOST, DENNIK_INBOX_USER, DENNIK_INBOX_PASSWORD, DENNIK_INBOX_DOMAIN); heslo schránky sa do programu nezadáva. Postup je v deploy/README.md.')
      : [h('p', { class: 'hint' }, tx(`Schránka ${post.user} na serveri ${post.host}. Každá firma má adresu IČO@${post.domains[0]} (firma bez IČO f a číslo firmy); adresu firmy a zoznam povolených odosielateľov má firma v Nastavenia - Integrácie.`) + ' '
          + (post.every ? tx(`Program schránku preberá sám každých ${post.every} minút.`) : tr('Automatické preberanie je vypnuté (program nebeží v režime servera alebo je nastavené DENNIK_INBOX_EVERY=off); schránka sa preberá tlačidlom.'))),
        post.last ? h('div', { class: 'tr' }, h('span', {}, tx(`Posledný beh ${mailWhen(post.last)}: prevzaté ${R.taken || 0}, doklady ${R.docs || 0}, zadržané ${R.held || 0}, nezaradené ${R.unassigned || 0}, ignorované ${R.ignored || 0}, ostalo v schránke ${R.left || 0}`)),
          h('span', { class: 'tag ' + (post.error || (R.problems || []).length ? 'w' : 'ok') }, post.error || (R.problems || []).length ? 'pozri' : 'v poriadku')) : null,
        post.error ? h('div', { class: 'warnbox' }, tx(`Schránka neodpovedá: ${post.error}`)) : null,
        (R.problems || []).slice(0, 8).map(x => h('div', { class: 'hint' }, tr(x))),
        h('div', { class: 'tr' }, h('span', {}, tx(`Spolu v programe: prevzaté ${(post.counts.taken || 0) + (post.counts.empty || 0)}, zadržané ${post.counts.held || 0}, nezaradené ${post.counts.unassigned || 0}, zahodené ${post.counts.discarded || 0}`)), spot),
        h('div', { class: 'bar', style: 'margin-top:8px' }, h('button', { class: 'sec', id: 'mailfetch', disabled: post.running ? '' : null, onclick: run }, 'Prevziať teraz'),
          h('span', { style: 'flex:1' }), h('label', {}, 'spracované staršie ako (dni)', D.days = h('input', { id: 'maildays', value: 90, style: 'width:60px;text-align:right' })),
          h('button', { class: 'sec', id: 'mailclean', title: 'Program zo schránky sám nič nemaže. Toto zmaže len správy z priečinka Spracovane staršie ako zadaný počet dní.', onclick: clean }, 'Zmazať zo schránky')),
        h('p', { class: 'hint' }, 'Spracované správy program v schránke presúva do priečinka Spracovane, zadržané do Zadrzane, nezaradené do Nezaradene, ostatné do Ine. Nič z nich sám nemaže.')]);
}

/* ------------------------------------------------------------------ pravidlá návrhu predkontácie (Nastavenia - Pravidlá návrhu, app/rules.py)
   Vzor evidencií: nové pravidlo ako zbalená karta (Insert, Ctrl+Enter, Esc), zoznam so šípkami, Enter otvorí pravidlo na zmenu v tej istej karte.
   Pravidlá firmy mení účtovník, pravidlá kancelárie (všetky firmy) správca. */
function rulesTab(data, reload) {
  const raw = (el, title) => { el.title = title; return el; };          // bublina s údajom pravidla (neprekladá sa)
  const R = {}, edit = canPost(), admin = isAdmin(), co = S.L.company, centers = S.L.centers.filter(c => c.kind === 'stredisko');
  const num = v => v == null || v === '' ? '' : fmt(v), range = r => r.amount_from == null && r.amount_to == null ? '' : r.amount_from == null ? tx(`do ${num(r.amount_to)}`) : r.amount_to == null ? tx(`od ${num(r.amount_from)}`) : `${num(r.amount_from)} - ${num(r.amount_to)}`;
  const body = () => ({ scope: R.scope.value, kind: R.kind.value, name: R.name.value, pattern: R.pattern.value, partner: R.partner.value, partner_name: R.pname.value, amount_from: R.lo.value, amount_to: R.hi.value, account: R.account.value, vat_code: R.vat.value.trim().toUpperCase() || null,
    pp_pct: R.pp.value || 0, dppo_note: R.dppo.value, text: R.text.value, center_id: R.scope.value === 'company' && R.center.value ? +R.center.value : null, note: R.note.value, basis: R.basis.value, active: R.active.checked ? 1 : 0 });
  const save = async () => { if (!R.pattern.value.trim() && !R.partner.value.trim() && !R.pname.value.trim()) { R.pattern.focus(); return toast('Pravidlo potrebuje vzor (slová z textu dokladu) alebo partnera (IČO, IČ DPH alebo názov)', true); }
    if (!R.account.value.trim()) { R.account.focus(); return toast('Chýba účet pravidla', true); }
    try { await (R.id ? api('PUT', C('/rules/' + R.id), body()) : api('POST', C('/rules'), body())); } catch (e) { return; }
    toast(R.id ? 'Pravidlo zmenené' : 'Pravidlo pridané'); reload(); };
  const fill = r => { R.id = r ? r.id : null; R.scope.value = r && r.company_id == null ? 'office' : 'company'; R.scope.disabled = !!r || !admin; R.kind.value = (r && r.kind) || 'FP';
    for (const [k, f] of [['name', R.name], ['pattern', R.pattern], ['partner', R.partner], ['partner_name', R.pname], ['account', R.account], ['vat_code', R.vat], ['dppo_note', R.dppo], ['text', R.text], ['note', R.note], ['basis', R.basis]]) f.value = (r && r[k]) || '';
    R.lo.value = r && r.amount_from != null ? String(r.amount_from).replace('.', ',') : ''; R.hi.value = r && r.amount_to != null ? String(r.amount_to).replace('.', ',') : ''; R.pp.value = r && r.pp_pct ? r.pp_pct : '';
    R.center.value = (r && r.center_id) || ''; R.active.checked = !r || r.active === 1; scopeChanged();
    R.card.querySelector('summary').firstChild.textContent = tr(r ? 'Zmena pravidla' : 'Nové pravidlo'); R.del.style.display = r ? '' : 'none'; };
  const scopeChanged = () => { R.centerBox.style.display = R.scope.value === 'company' && centers.length ? '' : 'none'; };
  const open = r => { if (!edit || (r.company_id == null && !admin)) return; fill(r); R.card.open = true; R.name.focus(); R.name.select(); R.card.scrollIntoView({ block: 'nearest' }); };
  const del = async () => { const r = [...data.company, ...data.office].find(x => x.id === R.id); if (!r || !confirm(tx(`Zmazať pravidlo ${r.name || r.pattern || r.partner || r.partner_name}?`))) return;
    try { await api('DELETE', C('/rules/' + r.id)); } catch (e) { return; } toast('Pravidlo zmazané'); reload(); };
  const move = async (r, up, e) => { e.stopPropagation(); try { await api('POST', C(`/rules/${r.id}/move`), { up }); } catch (x) { return; } reload(); };
  const cols = (rows, may) => [{ k: 'n', t: '#', w: 34, f: r => String(rows.indexOf(r) + 1) }, { k: 'name', t: 'Pravidlo', w: 210, f: r => h('span', { class: r.active === 1 ? '' : 'hint' }, document.createTextNode(r.name || ''), r.active === 1 ? null : h('span', { class: 'tag', style: 'margin-left:6px' }, 'vypnuté'), r.kind === 'FV' ? h('span', { class: 'tag', style: 'margin-left:6px' }, 'vystavené') : null) },
    { k: 'pattern', t: 'Vzor alebo partner', cls: 'clip', f: r => raw(h('span', {}, [r.partner, r.partner_name].filter(Boolean).map(x => h('span', { class: 'tag', style: 'margin-right:6px' }, document.createTextNode(x))), document.createTextNode(r.pattern || '')), [r.pattern, r.partner, r.partner_name].filter(Boolean).join(' | ')) },
    { k: 'amount', t: 'Suma riadka', w: 110, f: range }, { k: 'account', t: 'Účet', cls: 'acct', w: 70 }, { k: 'vat_code', t: 'Kód DPH', w: 74, f: r => r.vat_code || h('span', { class: 'hint' }, 'z dokladu') },
    { k: 'pp_pct', t: 'Nedaňové', w: 76, f: r => r.pp_pct ? `${String(r.pp_pct).replace('.', ',')} %` : '' },
    { k: 'note', t: 'Poznámka do návrhu', cls: 'clip', f: r => raw(h('span', {}, document.createTextNode(r.note || ''), r.basis ? h('span', { class: 'hint' }, document.createTextNode((r.note ? ' · ' : '') + r.basis)) : null), [r.note, r.basis].filter(Boolean).join(' | ')) },
    { k: 'x', t: '', w: 64, f: r => !may ? '' : h('span', {}, h('span', { class: 'link', 'data-up': r.id, title: 'Posunúť vyššie: skúša sa skôr', onclick: e => move(r, true, e) }, '↑'), ' ', h('span', { class: 'link', 'data-down': r.id, title: 'Posunúť nižšie', onclick: e => move(r, false, e) }, '↓')) }];
  const split = rows => ({ t: rows.filter(r => (r.pattern || '').trim()), p: rows.filter(r => !(r.pattern || '').trim()) }), G = { co: split(data.company), of: split(data.office) };
  const list = (id, title, rows, may, empty) => h('div', { class: 'card', id }, h('h3', { style: 'margin-top:0' }, title), rows.length ? elist(cols(rows, may), rows, may ? { onRow: open } : {}) : h('p', { class: 'hint' }, empty));
  // skúška: ktoré pravidlo platí na text
  const T = {}, tryIt = async e => { e.preventDefault(); let r; try { r = await api('POST', C('/rules/try'), { kind: T.kind.value, text: T.text.value, ico: T.ico.value, amount: T.amount.value }); } catch (x) { return; }
    T.out.textContent = ''; T.out.append(r.rule ? h('span', {}, h('span', { class: 'tag ok' }, tx(`platí pravidlo ${r.rule.scope === 'firma' ? tr('firmy') : tr('kancelárie')}`)), ' ', document.createTextNode(`${r.rule.name || r.rule.pattern} `), h('b', { class: 'acct' }, r.rule.account),
      r.rule.vat_code ? ` ${r.rule.vat_code}` : '', r.rule.pp_pct ? tx(`, nedaňové ${r.rule.pp_pct} %`) : '') : h('span', { class: 'tag w' }, 'žiadne pravidlo nesedí - rozhodnú kľúčové slová programu alebo predvolený účet')); };
  R.card = enew('Nové pravidlo', [h('div', { class: 'fgrid' },
      h('label', { class: 'w2' }, 'Názov pravidla', R.name = h('input', { id: 'rule-name', placeholder: 'napr. Nájomné' })),
      h('label', {}, 'Rozsah', R.scope = h('select', { id: 'rule-scope', disabled: !admin, onchange: scopeChanged }, h('option', { value: 'company' }, tx(`firma ${co.name}`)), admin ? h('option', { value: 'office' }, 'kancelária - všetky firmy') : null)),
      h('label', {}, 'Doklad', R.kind = h('select', {}, h('option', { value: 'FP' }, 'prijatá faktúra a blok'), h('option', { value: 'FV' }, 'vystavená faktúra'))),
      h('label', { class: 'w3' }, 'Vzor: slová z textu, oddelené čiarkou', R.pattern = h('input', { id: 'rule-pattern', placeholder: 'nájom*, prenájom*', title: 'Stačí, aby sedelo jedno slovo. Bez ohľadu na diakritiku a veľkosť písmen; hviezdička je ľubovoľný koniec slova.' })),
      h('label', {}, 'Partner (IČO, IČ DPH)', R.partner = h('input', { id: 'rule-partner', title: 'Nepovinné. Pravidlo platí len pre doklady tohto partnera; s prázdnym vzorom pre všetky jeho riadky.' })),
      h('label', { class: 'w2' }, 'alebo slová z názvu partnera', R.pname = h('input', { id: 'rule-pname', placeholder: 'napr. OpenAI*, Slack Technologies', title: 'Pre partnera bez IČO a IČ DPH (najmä zo zahraničia). Zápis ako vzor: slová oddelené čiarkou, stačí jedno, hviezdička je ľubovoľný koniec slova.' })),
      h('label', {}, 'Suma riadka od', R.lo = h('input', { style: 'text-align:right' })), h('label', {}, 'Suma riadka do', R.hi = h('input', { id: 'rule-hi', style: 'text-align:right' })),
      h('label', {}, 'Účet', R.account = h('input', { id: 'rule-account', list: 'dl-acct', class: 'acct' })), h('label', {}, 'Kód DPH', R.vat = h('input', { id: 'rule-vat', list: 'dl-vat', placeholder: 'z dokladu', title: 'Prázdne = kód podľa dokladu a partnera. N0 = bez odpočtu, daň z dokladu ide do nákladu.' })),
      h('label', {}, 'Nedaňový podiel %', R.pp = h('input', { id: 'rule-pp', style: 'text-align:right', placeholder: '0' })), h('label', { class: 'w2' }, 'Dôvod nedaňového podielu', R.dppo = h('input', { placeholder: 'napr. § 21 ods. 1 písm. h) ZDP' })),
      h('label', { class: 'w2' }, 'Text riadka (prázdne = z dokladu)', R.text = h('input', {})),
      R.centerBox = h('label', {}, 'Stredisko', R.center = h('select', {}, h('option', { value: '' }, ''), centers.map(c => h('option', { value: c.id }, document.createTextNode(`${c.code} ${c.name || ''}`))))),
      h('label', { class: 'w3' }, 'Poznámka do návrhu', R.note = h('input', { placeholder: 'čo má účtovník pri schválení skontrolovať' })), h('label', { class: 'w2' }, 'Vychádza z', R.basis = h('input', { placeholder: 'predpis alebo zvyk kancelárie' })),
      h('label', { class: 'chk', style: 'flex-direction:row;align-items:center' }, R.active = h('input', { type: 'checkbox', checked: true }), 'pravidlo platí')),
    h('div', { class: 'bar' }, h('button', { 'data-key': 'post', onclick: save }, 'Uložiť pravidlo'), h('button', { class: 'sec', 'data-key': 'esc' }, 'Zavrieť'), h('span', { style: 'flex:1' }), R.del = h('button', { class: 'danger', style: 'display:none', onclick: del }, 'Zmazať pravidlo'))], false);
  R.card.addEventListener('toggle', () => { if (!R.card.open && R.id) fill(null); });        // zavretá karta zmeny sa vráti na nové pravidlo
  scopeChanged();
  return [h('div', { class: 'bar ehead' }, h('h3', { style: 'margin:0' }, 'Pravidlá návrhu predkontácie'), h('span', { class: 'sp' }), edit ? h('button', { title: 'Insert', onclick: () => { fill(null); enewOpen(); } }, 'Nové pravidlo') : null),
    h('p', { class: 'hint' }, 'Pravidlo hovorí, na aký účet, s akým kódom DPH a nedaňovým podielom navrhnúť riadok prijatého alebo vystaveného dokladu, keď jeho text obsahuje slovo zo vzoru alebo je od daného partnera. Poradie návrhu: najprv história partnera (ako sa naposledy účtoval), potom pravidlá so vzorom textu (firma, po nej kancelária), potom pravidlá len podľa partnera (firma, po nej kancelária), nakoniec kľúčové slová programu a predvolený účet. Text ide vždy pred partnerom: pokuta alebo občerstvenie na faktúre obvyklého dodávateľa nejde na jeho účet. V každom zozname platí prvé pravidlo, ktoré sedí, preto má užšie pravidlo stáť vyššie. Pravidlá dostane aj model, ak ho má firma povolený. Návrh vždy schvaľuje účtovník.'),
    h('form', { class: 'bar', id: 'rule-try', onsubmit: tryIt }, h('label', {}, 'skúška: text riadka', T.text = h('input', { style: 'width:300px', placeholder: 'napr. Nájomné za kanceláriu 12/2026' })), h('label', {}, 'partner', T.ico = h('input', { id: 'rule-try-partner', style: 'width:150px', placeholder: 'IČO, IČ DPH, názov' })), h('label', {}, 'suma', T.amount = h('input', { style: 'width:80px;text-align:right' })),
      T.kind = h('select', {}, h('option', { value: 'FP' }, 'prijatá'), h('option', { value: 'FV' }, 'vystavená')), h('button', { class: 'sec' }, 'Vyskúšať'), T.out = h('span', { id: 'rule-out' })),
    edit ? R.card : null,
    // štyri zoznamy v poradí, v akom sa skúšajú: text firma, text kancelária, partner firma, partner kancelária; zoznam len podľa partnera sa ukáže, keď v ňom niečo je
    list('rules-co', tx(`1. Pravidlá firmy ${co.name} podľa textu (${G.co.t.length})`), G.co.t, edit, 'Firma nemá vlastné pravidlá podľa textu; platia pravidlá kancelárie. Vlastné pravidlo pridaj, keď sa firma účtuje inak (analytika, stredisko, iný účet).'),
    list('rules-office', tx(`2. Pravidlá kancelárie podľa textu - všetky firmy (${G.of.t.length})`), G.of.t, edit && admin, 'Kancelária nemá žiadne pravidlá.'),
    G.co.p.length ? list('rules-co-p', tx(`3. Pravidlá firmy ${co.name} len podľa partnera (${G.co.p.length})`), G.co.p, edit, '') : null,
    G.of.p.length ? list('rules-office-p', tx(`4. Pravidlá kancelárie len podľa partnera - všetky firmy (${G.of.p.length})`), G.of.p, edit && admin, '') : null,
    admin ? null : h('p', { class: 'hint' }, 'Pravidlá kancelárie mení správca.')];
}

async function vFirmy() {
  const allRows = await api('GET', '/overview'), anyMine = allRows.some(r => r.mine) && allRows.some(r => !r.mine), onlyMine = anyMine && localStorage.firmyMine === '1';
  const rows = onlyMine ? allRows.filter(r => r.mine) : allRows, today = new Date(Date.now() - new Date().getTimezoneOffset() * 6e4).toISOString().slice(0, 10), days = d => Math.round((new Date(d) - new Date(today)) / 864e5);
  const login = S.me && S.me.mode === 'login', roles = (S.me && S.me.roles) || {}, client = r => ['owner', 'staff'].includes(r.role);
  // nezaradené e-maily s dokladmi: len ľuďom, ktorí pri niektorej firme účtujú (ostatným server odpovie 403, preto mimo api())
  const books = allRows.filter(r => ['admin', 'accountant'].includes(r.role));
  let post = null; if (books.length) try { const r = await fetch('/api/v1/mailbox', { headers: hdrs('/mailbox') }); if (r.ok) post = await r.json(); } catch (e) { }
  const urg = r => r.vat && r.vat.ended ? r.vat.due : '9999';
  rows.sort((a, b) => urg(a).localeCompare(urg(b)) || b.waiting - a.waiting || a.name.localeCompare(b.name, 'sk'));
  let at = Math.max(0, rows.findIndex(r => r.id === S.cid));
  const open = r => switchCompany(r.id, client(r) ? (r.role === 'owner' ? 'kprehlad' : 'kfaktury') : 'doklady'), d2 = x => x ? `${x.slice(8, 10)}.${x.slice(5, 7)}.${x.slice(2, 4)}` : '';
  const vatCell = r => { if (!r.vat) return client(r) ? '' : h('span', { class: 'hint' }, 'neplatiteľ'); const n = days(r.vat.due);
    const sent = r.vat.state === 'sent', flip = async e => { e.stopPropagation(); await api('PUT', `/c/${r.id}/vat/${r.vat.period}/state`, { state: sent ? null : 'sent' }); vFirmy(); };
    return h('span', {}, r.vat.label + ' ', !r.vat.ended ? h('span', { class: 'hint' }, 'beží') : h('span', { class: 'tag ' + (n < 0 ? 'bad' : n <= 7 ? 'w' : ''), title: 'Termín na podanie priznania a úhradu dane' }, tx(`do ${d2(r.vat.due)}`)),
      sent ? h('span', { class: 'tag ok', style: 'margin-left:4px;cursor:pointer', title: tx('Priznanie je odoslané klientovi na odsúhlasenie: ') + (r.vat.state_by || '') + '. ' + tr('Kliknutím stav zrušíš.'), onclick: flip }, tx('u klienta ') + d2(r.vat.state_at))
        : r.vat.ended ? h('span', { class: 'link', style: 'margin-left:6px', title: 'Označiť: priznanie je odoslané klientovi na odsúhlasenie', onclick: flip }, 'poslané klientovi?') : null); };
  const all = rows.every(client), cols = [{ k: 'name', t: 'Firma', f: r => h('span', {}, h('b', {}, r.name), r.ico ? h('span', { class: 'hint' }, ' ' + r.ico) : null,
      r.storage ? h('span', { class: 'tag ' + (r.storage.pct >= 100 ? 'bad' : 'w'), style: 'margin-left:6px', title: tx(`Prílohy firmy zaberajú ${r.storage.used_mb} z ${r.storage.quota_mb} MB. Po zaplnení sa ďalšie súbory neuložia.`) }, tx(`prílohy ${r.storage.pct} %`)) : null,
      r.rejected ? h('span', { class: 'tag bad', style: 'margin-left:6px', title: 'Faktúry odoslané cez iPoštár, ktoré príjemca odmietol. Oprav ich a odošli znova (Doklady).' }, tx(`odmietnuté faktúry: ${r.rejected}`)) : null,
      r.mail_held ? h('span', { class: 'tag w', style: 'margin-left:6px', title: 'E-maily s dokladmi od odosielateľa, ktorý nie je v zozname firmy, alebo s prílohou chránenou heslom. Rozhodnutie je na obrazovke Doklady.' }, tx(`e-maily na rozhodnutie: ${r.mail_held}`)) : null) },
    login ? { k: 'role', t: 'Rola', f: r => r.role === 'admin' ? 'správca' : roles[r.role] || r.role } : null,
    { k: 'waiting', t: all ? 'Čaká u účtovníka' : 'Čaká dokladov', f: r => r.waiting ? h('span', {}, h('span', { class: 'tag w' }, r.waiting), r.oldest ? h('span', { class: 'hint' }, tx(` od ${d2(r.oldest)}`)) : null) : '' },
    ...(all ? [] : [{ k: 'bank', t: 'Banka na overenie', f: r => r.bank_rows ? h('span', { class: 'link', title: 'Platby z výpisov, ku ktorým chýba doklad alebo účet (378.999 a 379.999), zaúčtované aj v návrhoch', onclick: e => { e.stopPropagation(); S.saldoSide = 'U'; switchCompany(r.id, 'saldo'); } }, h('span', { class: 'tag w' }, r.bank_rows), h('span', { class: 'hint' }, ' ' + fmt(r.bank_sum))) : '' },
      { k: 'last_posted', t: 'Posledný zápis', f: r => d2(r.last_posted) }, { k: 'vat', t: 'DPH', f: vatCell },
      { k: 'lock', t: 'Zámok', f: r => [r.locked_until ? h('span', { class: 'tag', title: 'Zamknuté obdobie: do tohto dňa sa neúčtuje nič' }, d2(r.locked_until)) : null, r.vat_locked_until ? h('span', { class: 'tag', title: 'Uzavreté obdobie DPH: do tohto dňa sa neúčtuje nič, čo mení DPH' }, 'DPH ' + d2(r.vat_locked_until)) : null] },
      { k: 'year', t: 'Rok', f: r => client(r) ? '' : h('span', {}, r.year + ' ', r.year_closed ? h('span', { class: 'tag ok' }, 'uzavretý') : null) }])].filter(Boolean);
  const box = h('div', { tabindex: 0, style: 'outline:none' }), mark = () => box.querySelectorAll('tbody tr').forEach((t, i) => t.classList.toggle('sel', i === at));
  box.append(table(cols, rows, { onRow: open }));
  box.onkeydown = e => { if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); at = Math.max(0, Math.min(rows.length - 1, at + (e.key === 'ArrowDown' ? 1 : -1))); mark(); const t = box.querySelectorAll('tbody tr')[at]; if (t) t.scrollIntoView({ block: 'nearest' }); }
    else if (e.key === 'Enter' && rows[at]) { e.preventDefault(); open(rows[at]); } };
  const canAdd = mayAddCompany();
  main(h('div', { class: 'bar' + (canAdd ? ' ehead' : '') }, h('h3', { style: 'margin:0' }, 'Moje firmy'),
      anyMine ? h('label', { class: 'chk', title: 'Len firmy, ktoré mám pridelené v Nastavenia - Používatelia' }, h('input', { type: 'checkbox', checked: onlyMine, onchange: e => { localStorage.firmyMine = e.target.checked ? '1' : ''; vFirmy(); } }), 'pridelené mne') : null,
      h('span', { class: 'hint' }, tx(`Firiem: ${rows.length}. Šípky = pohyb, Enter = otvoriť firmu. Ctrl+K hľadá firmu podľa názvu alebo IČO, Alt+0 vráti sem.`)),
      canAdd ? [h('span', { class: 'sp' }), h('button', { title: 'Insert', onclick: enewOpen }, 'Nová firma')] : null), canAdd ? newCompanyCard(false) : null, mailLoose(post, books, vFirmy), box);
  mark(); box.focus();
}

/* ------------------------------------------------------------------ klient: prehľad, faktúry, úhrady */
// Čísla bez účtov a strán MD/D. Prehľad počíta aj s dokladmi, ktoré účtovník ešte neschválil (s upozornením); prepínač ukáže len schválené.
/* Grafy prehľadu klienta (bod 6, 25. 12. 2026): SVG kreslené programom, bez knižnice. Farby z premenných vzhľadu: zelená = tento rok,
   sivá = predošlý rok (len keď je v programe), šrafovaná = výhľad do konca roka. Čísla pri stĺpcoch sú skrátené, presné sú v bubline. */
const kShort = v => { const a = Math.abs(v), p = v < 0 ? '-' : ''; const n = (x, d) => x.toLocaleString('sk-SK', { minimumFractionDigits: d, maximumFractionDigits: d });
  return a >= 1e6 ? `${p}${n(a / 1e6, 2)} mil.` : a >= 1e4 ? `${p}${n(a / 1e3, 0)} tis.` : a >= 1e3 ? `${p}${n(a / 1e3, 1)} tis.` : `${p}${n(a, 0)}`; };
const K_HATCH = '<defs><pattern id="khatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="6" height="6" fill="#e3efeb"/><line x1="0" y1="0" x2="0" y2="6" stroke="#0b5d4b" stroke-width="2.2"/></pattern></defs>';
const K_FILL = { now: '#0b5d4b', prev: '#b9c4c0', out: 'url(#khatch)', cost: '#8fa39c' };
const kEsc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const kSvg = (w, hh, body, label) => h('div', { class: 'kchart', role: 'img', 'aria-label': label, html: `<svg viewBox="0 0 ${w} ${hh}" xmlns="http://www.w3.org/2000/svg">${K_HATCH}${body}</svg>` });
// zvislé stĺpce: [{ label, value, kind: now|prev|out, title }]; nula je čiara, strata ide pod ňu
function kBars(items, label) {
  const W = 320, H = 170, top = 20, bot = 30, vals = items.map(x => x.value), mx = Math.max(0, ...vals), mn = Math.min(0, ...vals), rng = (mx - mn) || 1;
  const ph = H - top - bot, pad = 14, sc = (ph - (mx > 0 ? pad : 0) - (mn < 0 ? pad : 0)) / rng, y0 = top + (mx > 0 ? pad : 0) + mx * sc, slot = W / items.length, bw = Math.min(54, slot * 0.56);
  let o = `<line x1="4" x2="${W - 4}" y1="${y0.toFixed(1)}" y2="${y0.toFixed(1)}" stroke="#9aa6a2" stroke-width="1"/>`;
  items.forEach((it, i) => { const cx = slot * i + slot / 2, bh = Math.max(Math.abs(it.value) * sc, 1), x = cx - bw / 2, y = it.value >= 0 ? y0 - bh : y0;
    o += `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" rx="3" fill="${K_FILL[it.kind]}"${it.kind === 'out' ? ' stroke="#0b5d4b" stroke-width="1"' : ''}><title>${kEsc(it.title)}</title></rect>`;
    o += `<text x="${cx.toFixed(1)}" y="${(it.value >= 0 ? y - 5 : y + bh + 12).toFixed(1)}" text-anchor="middle" font-size="11" font-weight="600" fill="#17211e">${kEsc(kShort(it.value))}</text>`;
    it.label.split('\n').forEach((ln, j) => { o += `<text x="${cx.toFixed(1)}" y="${H - bot + 14 + j * 12}" text-anchor="middle" font-size="10.5" fill="#5b6663">${kEsc(ln)}</text>`; }); });
  return kSvg(W, H, o, label);
}
// mesiace: výnosy a náklady vedľa seba, predošlý rok ako čiarka nad mesiacom
function kMonths(c, label) {
  const W = 360, H = 190, top = 12, bot = 22, left = 38, right = 4, ph = H - top - bot, ms = c.months, pv = c.prev ? c.prev.months : null;
  const mx = Math.max(1, ...ms.map(m => Math.max(m.revenue, m.costs)), ...(pv ? pv.map(m => m.revenue) : [0])), slot = (W - left - right) / 12, bw = slot * 0.36, y = v => top + ph - Math.max(v, 0) / mx * ph;
  let o = '';
  [0.5, 1].forEach(f => { o += `<line x1="${left}" x2="${W - right}" y1="${y(mx * f).toFixed(1)}" y2="${y(mx * f).toFixed(1)}" stroke="#e3e8e5" stroke-width="1"/><text x="${left - 4}" y="${(y(mx * f) + 3.5).toFixed(1)}" text-anchor="end" font-size="9.5" fill="#5b6663">${kEsc(kShort(mx * f))}</text>`; });
  o += `<line x1="${left}" x2="${W - right}" y1="${(top + ph).toFixed(1)}" y2="${(top + ph).toFixed(1)}" stroke="#9aa6a2" stroke-width="1"/><text x="${left - 4}" y="${(top + ph + 3.5).toFixed(1)}" text-anchor="end" font-size="9.5" fill="#5b6663">0</text>`;
  ms.forEach((m, i) => { const x0 = left + slot * i + slot / 2, future = m.m > c.last_month;
    if (!future || m.revenue || m.costs) {
      o += `<rect x="${(x0 - bw - 0.5).toFixed(1)}" y="${y(m.revenue).toFixed(1)}" width="${bw.toFixed(1)}" height="${Math.max(top + ph - y(m.revenue), 0.8).toFixed(1)}" rx="1.5" fill="${K_FILL.now}"><title>${m.m}/${c.year}: ${tr('výnosy')} ${fmt(m.revenue)}</title></rect>`;
      o += `<rect x="${(x0 + 0.5).toFixed(1)}" y="${y(m.costs).toFixed(1)}" width="${bw.toFixed(1)}" height="${Math.max(top + ph - y(m.costs), 0.8).toFixed(1)}" rx="1.5" fill="${K_FILL.cost}"><title>${m.m}/${c.year}: ${tr('náklady')} ${fmt(m.costs)}</title></rect>`; }
    if (pv && pv[i].revenue) o += `<line x1="${(x0 - bw - 2).toFixed(1)}" x2="${(x0 + bw + 2).toFixed(1)}" y1="${y(pv[i].revenue).toFixed(1)}" y2="${y(pv[i].revenue).toFixed(1)}" stroke="#17211e" stroke-width="1.6" stroke-dasharray="3 2"><title>${m.m}/${c.prev.year}: ${tr('výnosy')} ${fmt(pv[i].revenue)}</title></line>`;
    o += `<text x="${x0.toFixed(1)}" y="${H - 7}" text-anchor="middle" font-size="10" fill="#5b6663">${m.m}</text>`; });
  return kSvg(W, H, o, label);
}
// vodorovné stĺpce nákladov: tento rok zelenou, predošlý sivou nad ním
function kCosts(groups, year, prevYear) {
  const rows = [...groups].sort((a, b) => b.amount - a.amount), W = 360, rh = prevYear ? 40 : 30, H = rows.length * rh + 4, lw = 0, mx = Math.max(1, ...rows.map(r => Math.max(r.amount, r.prev || 0))), pw = W - 96;
  let o = '';
  rows.forEach((r, i) => { const y = 2 + i * rh, wb = Math.max(r.amount, 0) / mx * pw;
    o += `<text x="0" y="${y + 11}" font-size="11.5" fill="#17211e">${kEsc(tr(r.label))}</text>`;
    o += `<rect x="${lw}" y="${y + 16}" width="${Math.max(wb, 1).toFixed(1)}" height="9" rx="2" fill="${K_FILL.now}"><title>${year}: ${fmt(r.amount)}</title></rect><text x="${(lw + wb + 6).toFixed(1)}" y="${y + 24.5}" font-size="10.5" font-weight="600" fill="#17211e">${kEsc(kShort(r.amount))}</text>`;
    if (prevYear && r.prev != null) { const wa = Math.max(r.prev, 0) / mx * pw; o += `<rect x="${lw}" y="${y + 27}" width="${Math.max(wa, 1).toFixed(1)}" height="6" rx="2" fill="${K_FILL.prev}"><title>${prevYear}: ${fmt(r.prev)}</title></rect><text x="${(lw + wa + 6).toFixed(1)}" y="${y + 33.5}" font-size="9.5" fill="#5b6663">${kEsc(kShort(r.prev))}</text>`; } });
  return kSvg(W, H, o, tr('Kam idú náklady'));
}
const kLegend = (...xs) => h('div', { class: 'klegend' }, xs.filter(Boolean).map(([kind, t]) => h('span', {}, h('i', { class: 'ksw ' + kind }), t)));

async function vKlientPrehlad() {
  const po = !!S.kPosted, q = po ? '?posted_only=1' : '', [s, c] = await Promise.all([api('GET', C('/client/summary' + q)), api('GET', C('/client/charts' + q))]), w = s.waiting, n = w.inbox + w.proposed;
  const tile = (v, t, sub, cls) => h('div', { class: 'ktile ' + (cls || '') }, h('div', { class: 'l' }, t), h('div', { class: 'v' }, v), sub ? h('div', { class: 'n' }, sub) : null);
  const list = (title, x, empty) => h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, title),
    x.top.length ? h('div', { class: 'klist' }, table([{ k: 'partner', t: 'Partner', cls: 'clip' }, { k: 'ref', t: 'Faktúra' }, { k: 'date_due', t: 'Splatnosť', f: r => [dsk(r.date_due), r.overdue_days ? h('span', { class: 'tag bad', style: 'margin-left:8px' }, tx(`po splatnosti ${r.overdue_days} d.`)) : null] }, { k: 'amount', t: 'Suma', num: 1 }], x.top)) : h('p', { class: 'hint' }, empty),
    x.count > x.top.length ? h('p', { class: 'hint' }, tx(`a ďalších ${x.count - x.top.length}`)) : null);
  const vo = s.vat && s.vat.open, vc = s.vat && s.vat.closed[0], ly = s.last_year, o = c.outlook, pv = c.prev, zs = v => tr(v >= 0 ? 'zisk' : 'strata'), near = v => fmt0(Math.round(v / 100) * 100);
  const cmp = (now, prev, out) => [pv ? { label: String(pv.year), value: prev, kind: 'prev', title: `${pv.year}: ${fmt(prev)}` } : null, { label: `${c.year}\n${tr('doteraz')}`, value: now, kind: 'now', title: `${c.year} ${tr('doteraz')}: ${fmt(now)}` },
    o ? { label: `${c.year}\n${tr('výhľad')}`, value: out, kind: 'out', title: `${c.year} ${tr('výhľad')}: ${fmt(out)}` } : null].filter(Boolean);
  const lead = !o ? null : h('p', { class: 'klead', id: 'klead' }, tx(`Pri doterajšom tempe skončí rok ${c.year} `), h('b', {}, o.result >= 0 ? tx(`ziskom približne ${near(o.result)} €`) : tx(`stratou približne ${near(-o.result)} €`)), tr(o.result >= 0 ? ' pred zdanením' : ''),
    pv ? tx(`, čo je o ${near(Math.abs(o.result - pv.result))} € ${tr(o.result >= pv.result ? 'lepšie' : 'horšie')} ako v roku ${pv.year}`) : '', '. ', o.tax != null ? tx(`Odhad dane z príjmov je ${near(o.tax)} €.`) : '');
  main(h('div', { class: 'bar khead' }, h('h2', { style: 'margin:0;flex:1' }, tx(`Prehľad ${s.year}`)), h('span', { class: 'hint' }, tx(`stav k ${dsk(s.as_of)}`)),
      h('label', { title: 'Zapnuté: čísla len z dokladov, ktoré účtovník už schválil. Vypnuté: aj z tých, ktoré ešte len navrhol.' }, h('input', { type: 'checkbox', checked: po, onchange: e => { S.kPosted = e.target.checked; vKlientPrehlad(); } }), ' len schválené doklady')),
    n ? h('div', { class: 'warnbox' }, po ? tx(`Doklady, ktoré čakajú u účtovníka a v týchto číslach ešte nie sú: ${n}.`) : [w.proposed ? tx(`V číslach sú aj doklady, ktoré účtovník ešte neschválil (${w.proposed}) - môžu sa zmeniť. `) : null, w.inbox ? tx(`Doklady, ktoré čakajú na spracovanie a v číslach ešte nie sú: ${w.inbox}.`) : null]) : null,
    h('div', { class: 'kgrid', id: 'ktiles' }, tile(fmt(s.bank + (s.cash || 0)), 'na účtoch a v pokladni', s.cash ? tx(`banka ${fmt(s.bank)}, pokladňa ${fmt(s.cash)}`) : tr('na bankových účtoch')),
      tile(fmt(s.receivables.total), 'dlhujú mi odberatelia', s.receivables.overdue ? h('span', { class: 'bad' }, tx(`z toho po splatnosti ${fmt(s.receivables.overdue)}`)) : tr('nič po splatnosti')),
      tile(fmt(s.payables.total), 'mám zaplatiť dodávateľom', s.payables.overdue ? h('span', { class: 'bad' }, tx(`z toho po splatnosti ${fmt(s.payables.overdue)}`)) : tr('nič po splatnosti')),
      tile(fmt(Math.abs(s.result)), s.result >= 0 ? 'zisk pred zdanením' : 'strata', tx(`výnosy ${fmt(s.revenue)}, náklady ${fmt(s.costs)}`), 'hl ' + (s.result >= 0 ? 'good' : 'badv'))),
    // začiatok roka: nový rok je ešte prázdny, zostatky a neuhradené faktúry idú ďalej a minulý rok ostáva vidno, kým ho účtovník neuzavrie
    s.empty ? h('p', { class: 'hint' }, tx(`V roku ${s.year} zatiaľ nie sú žiadne výnosy ani náklady. Zostatky a neuhradené faktúry z predošlých rokov sú v číslach ďalej.`)) : null,
    lead,
    o && o.added && o.added.length ? h('p', { class: 'hint', id: 'kadded' }, 'Vo výhľade je aj to, čo účtovník doplnil mimo účtovníctva: ', document.createTextNode(o.added.map(x => `${x.text} (${fmt(x.amount)})`).join(', ')), '.') : null,
    o ? h('div', { class: 'bar', style: 'margin:0 0 12px' }, h('a', { class: 'btn', id: 'kpdf', href: `/api/v1/c/${S.cid}/client/report.pdf?lang=${LANG}`, target: '_blank' }, 'Priebežný výsledok v PDF'), h('span', { class: 'hint' }, 'dve strany na vytlačenie alebo pre banku')) : null,
    s.empty ? null : h('div', { class: 'kcols', id: 'kcharts' },
      h('div', { class: 'card' }, h('h3', {}, 'Výnosy a náklady po mesiacoch'), kMonths(c, tr('Výnosy a náklady po mesiacoch')), kLegend(['now', tx(`výnosy ${c.year}`)], ['cost', tx(`náklady ${c.year}`)], pv ? ['line', tx(`výnosy ${pv.year}`)] : null)),
      h('div', { class: 'card' }, h('h3', {}, 'Kam idú náklady'), c.cost_groups.length ? kCosts(c.cost_groups, c.year, pv && pv.year) : h('p', { class: 'hint' }, 'Zatiaľ žiadne náklady.'), pv ? kLegend(['now', String(c.year)], ['prev', String(pv.year)]) : null),
      h('div', { class: 'card' }, h('h3', {}, 'Výnosy'), h('div', { class: 'hint' }, o ? 'Koľko firma utŕžila a koľko utŕži, ak vydrží doterajšie tempo' : 'Koľko firma utŕžila'), kBars(cmp(c.revenue, pv && pv.revenue, o && o.revenue), tr('Výnosy'))),
      h('div', { class: 'card' }, h('h3', {}, 'Výsledok pred zdanením'), h('div', { class: 'hint' }, 'Zisk je nad čiarou, strata pod čiarou'), kBars(cmp(c.result, pv && pv.result, o && o.result), tr('Výsledok pred zdanením')),
        kLegend(pv ? ['prev', String(pv.year)] : null, ['now', tr('doteraz')], o ? ['out', tr('výhľad do konca roka')] : null))),
    pv || s.empty ? null : h('p', { class: 'hint', id: 'knoprev' }, tx(`Porovnanie s rokom ${c.year - 1} tu nie je, lebo rok ${c.year - 1} nie je v programe.`)),
    c.released || s.empty ? null : h('p', { class: 'hint', id: 'knoout' }, 'Výhľad do konca roka a odhad dane z príjmov tu budú, keď ich účtovník pripraví.'),
    (s.vat || s.tax || ly) ? h('div', { class: 'kgrid', id: 'ktax' },
      vc ? tile(vc.payable ? fmt(vc.result) : vc.result < 0 ? fmt(-vc.result) : '0,00', tx(`DPH za ${vc.label}: `) + tr(vc.payable ? 'na úhradu' : vc.result < 0 ? 'nadmerný odpočet' : 'bez dane na úhradu'),
        vc.payable ? [tx(`splatné ${dsk(vc.due)} `), h('a', { href: `/api/v1/c/${S.cid}/vat/${vc.period}/payment.pdf`, target: '_blank' }, 'údaje na úhradu s QR')] : null) : null,
      vo ? tile(fmt(vo.result), tx(`DPH za ${vo.label}: odhad`), 'pripravuje sa zo schválených dokladov; platí sa až po uzavretí obdobia účtovníkom') : null,
      s.tax && s.tax.estimate != null ? tile(fmt(s.tax.estimate), tx(`odhad dane z príjmov za rok ${s.year}`), tx(`odhad zo schválených dokladov do ${dsk(s.tax.last_posted)} s výhľadom do konca roka`)) : null,
      ...(!ly ? [] : [tile(fmt(Math.abs(ly.result)), tx(ly.result >= 0 ? `zisk pred zdanením za rok ${ly.year}` : `strata za rok ${ly.year}`), [tx(`výnosy ${fmt(ly.revenue)}, náklady ${fmt(ly.costs)}`), h('div', {}, 'rok ešte nie je uzavretý, čísla sa môžu zmeniť')]),
      ly.tax != null ? tile(fmt(ly.tax), tx(`odhad dane z príjmov za rok ${ly.year}`), 'odhad zo schválených dokladov') : null])) : null,
    h('div', { class: 'kcols' }, list('Kto mi dlhuje', s.receivables, 'Nikto nič nedlhuje.'), list('Čo mám zaplatiť', s.payables, 'Nič na úhradu.')));
}

// zoznamy klienta ukazujú bežný rok a z predošlých to, čo ešte nie je uhradené alebo spracované; ostatné na požiadanie
const kOlder = redraw => h('label', { class: 'chk', title: 'Bez zaškrtnutia zoznam ukazuje doklady tohto roka a z predošlých rokov tie, ktoré ešte nie sú uhradené alebo spracované' },
  h('input', { type: 'checkbox', id: 'k-older', checked: !!S.kOlder, onchange: e => { S.kOlder = e.target.checked; redraw(); } }), 'aj vybavené z predošlých rokov');
const kDocs = () => api('GET', C('/documents' + (S.kOlder ? '?all=1' : '')));
/* Hľadanie v zoznamoch klienta (Faktúry, Dokumenty): číslo, partner, suma, VS, text a meno súboru, bez ohľadu na diakritiku a veľkosť písmen.
   Zoznam sa prekresľuje pri písaní bez nového čítania zo servera; keď v bežnom roku nič nesedí, ponúkne hľadanie aj vo vybavených z predošlých rokov. */
const kNorm = x => String(x ?? '').toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/[\u00a0\u202f]/g, ' ');
const kHit = (d, q) => { const t = d.total ? fmt(d.total) : ''; return kNorm([d.number, d.ext_number, d.vs, d.partner, d.text, d.file_name, t, t.replace(/\s/g, ''), d.total || ''].join(' ')).includes(q); };
function kSearch(key, docs, build, empty, redraw) {
  S.kq = S.kq || {};
  const box = h('div', { id: 'k-list' }), draw = () => { const q = kNorm((S.kq[key] || '').trim()), rows = q ? docs.filter(d => kHit(d, q)) : docs; box.innerHTML = '';
    box.append(rows.length ? build(rows) : !q ? h('p', { class: 'hint' }, empty) : h('p', { class: 'hint', id: 'k-none' }, 'Hľadaniu nevyhovuje žiadny doklad.',
      S.kOlder ? null : h('button', { class: 'sec', id: 'k-all', style: 'margin-left:8px', onclick: () => { S.kOlder = true; S.kqFocus = true; redraw(); } }, 'Hľadať aj vo vybavených z predošlých rokov'))); };
  const input = h('input', { type: 'search', id: 'k-q', value: S.kq[key] || '', placeholder: 'hľadať: číslo, partner, suma, text', style: 'width:230px', oninput: e => { S.kq[key] = e.target.value; draw(); } });
  draw(); if (S.kqFocus) { S.kqFocus = false; setTimeout(() => { input.focus(); }, 0); }
  return { box, input };
}
// faktúra, ktorá nevznikla v programe (prišla poštou, nahratím alebo z Peppolu): klient ju len vidí, nevystavuje ju, neupravuje ani nekopíruje
const kOutside = d => d.kind === 'FV' && !!(d.meta && d.meta.external);
const kInvState = d => kOutside(d) ? (d.status === 'posted' ? ['vystavená mimo programu', 'ok'] : ['vystavená mimo programu, spracúva účtovník', 'w'])
  : d.status === 'posted' ? ['vystavená', 'ok'] : d.meta && d.meta.invoice && d.meta.invoice.issued ? ['vystavená, čaká na schválenie', 'w'] : ['návrh', ''];
async function vKlientFaktury() {
  const docs = (await kDocs()).filter(d => ['FV', 'ZV'].includes(d.kind)), base = `/api/v1/c/${S.cid}/documents/`;
  const full = d => api('GET', C('/documents/' + d.id)), draft = d => kInvState(d)[0] === 'návrh';
  const issue = async d => {
    if (!confirm(tx(`Vystaviť faktúru pre ${d.partner}? Dostane číslo z radu a už sa nebude dať upraviť ani zmazať.`))) return;
    const f = await full(d), inv = f.meta.invoice;
    await api('PUT', C('/invoices/' + d.id), { kind: d.kind, partner_id: d.partner_id, date_issue: d.date_issue, date_tax: d.date_tax, date_due: d.date_due, text: d.text, lines: inv.lines, note: inv.note, order: inv.order, iban: inv.iban, currency: d.currency, issue: true }, false, { ver: d.ver, reload: vKlientFaktury });
    toast('Faktúra vystavená'); vKlientFaktury();
  };
  const del = async d => { if (!confirm(tx(`Zmazať návrh faktúry pre ${d.partner}?`))) return; await api('DELETE', C('/invoices/' + d.id), undefined, false, { ver: d.ver, reload: vKlientFaktury }); vKlientFaktury(); };
  const typ = d => { const t = d.meta && d.meta.invoice && d.meta.invoice.type; return d.kind === 'ZV' ? 'zálohová' : t === 'credit' ? 'opravná' : t === 'final' ? 'vyúčtovacia' : t === 'advance' ? 'k prijatej platbe' : 'faktúra'; };
  const plain = d => !kOutside(d) && !(d.meta && d.meta.invoice && d.meta.invoice.type), kind = d => kOutside(d) ? 'outside' : (d.meta && d.meta.invoice && d.meta.invoice.type) || '';
  // stav úhrady: z úhrad v banke vrátane tých, ktoré účtovník ešte neschválil
  const pay = d => d.settled_by ? h('span', { class: 'hint', style: 'margin-left:8px' }, tx(`vyúčtovaná faktúrou ${d.settled_by}`)) : d.pay_state === 'paid' ? h('span', { class: 'tag ok', style: 'margin-left:8px' }, 'uhradená')
    : d.pay_state === 'overdue' ? h('span', { class: 'tag bad', style: 'margin-left:8px' }, tx(`po splatnosti, zostáva ${fmt(d.balance)}`)) : d.pay_state === 'partial' ? h('span', { class: 'tag w', style: 'margin-left:8px' }, tx(`zostáva uhradiť ${fmt(d.balance)}`)) : null;
  // odoslanie cez digitálneho poštára: stav vidno pri faktúre, tlačidlá sú medzi ostatnými
  const pbox = d => postarBox(d, d.id, vKlientFaktury).filter(Boolean), isTag = x => x.classList.contains('tag'), sent = d => pbox(d).filter(isTag).map(x => h('div', { style: 'margin-top:4px' }, x));
  const ks = kSearch('kfaktury', docs, rows => table([{ k: 'ext_number', t: 'Číslo', f: d => draft(d) ? h('span', { class: 'hint' }, 'návrh') : d.ext_number }, { k: 'kind', t: 'Druh', f: typ }, { k: 'partner', t: 'Odberateľ' },
      { k: 'date_issue', t: 'Vystavená', f: d => dsk(d.date_issue) }, { k: 'date_due', t: 'Splatnosť', f: d => dsk(d.date_due) }, { k: 'total', t: 'Suma', num: 1, f: d => `${fmt(d.total)} ${d.currency || 'EUR'}` },
      { k: 'status', t: 'Stav', f: d => [h('span', { class: 'tag ' + kInvState(d)[1] }, kInvState(d)[0]), pay(d), sent(d), postarNo(d, 'warnbox')] },
      { k: 'x', t: '', cls: 'nw', f: d => kOutside(d) ? (d.file_name ? /\.(xml|docx|xlsx)$/i.test(d.file_name) ? [h('span', { class: 'link', onclick: () => sheetOver(d.id) }, 'zobraziť'), ' ', h('a', { href: base + d.id + '/file', target: '_blank' }, 'súbor')] : h('a', { href: base + d.id + '/file', target: '_blank' }, 'príloha') : '') : h('span', {}, h('a', { href: base + d.id + '/invoice.pdf', target: '_blank', style: 'margin-right:8px' }, 'PDF'),
        draft(d) ? [h('button', { onclick: () => issue(d) }, 'Vystaviť'), ' ', h('button', { class: 'sec', onclick: async () => vFaktura(d.kind, await full(d), true) }, 'Upraviť'), ' '] : null,
        plain(d) ? h('button', { class: 'sec', onclick: async () => vFaktura(d.kind, await full(d)) }, 'Kópia') : null,
        !draft(d) && d.kind === 'ZV' && !d.settled_by ? [' ', h('button', { class: 'sec', title: 'Faktúra za dodávku, na ktorej sa odpočíta uhradený preddavok', onclick: async () => vFaktura('FV', await full(d), false, { advance: { id: d.id, number: d.ext_number, paid: d.paid || 0 } }) }, 'Vyúčtovať')] : null,
        !draft(d) && d.kind === 'FV' && ['', 'final'].includes(kind(d)) ? [' ', h('button', { class: 'sec', title: 'Oprava vystavenej faktúry: zníženie, zvýšenie alebo storno', onclick: async () => vFaktura('FV', await full(d), false, { corrects: { id: d.id, currency: d.currency || 'EUR', number: d.ext_number, date_tax: d.date_tax || d.date_issue } }) }, 'Opravná faktúra')] : null,
        pbox(d).filter(x => !isTag(x)).map(x => [' ', x]),
        draft(d) ? [' ', h('button', { class: 'danger', onclick: () => del(d) }, 'Zmazať')] : null) }], rows), 'Zatiaľ tu nie je žiadna faktúra.', vKlientFaktury);
  main(h('div', { class: 'bar' }, h('h2', { style: 'margin:0;flex:1' }, 'Faktúry'), ks.input, kOlder(vKlientFaktury), h('button', { onclick: () => vFaktura('FV') }, 'Nová faktúra'), h('button', { class: 'sec', onclick: () => vFaktura('ZV') }, 'Nová zálohová faktúra')),
    ks.box);
}

async function vKlientUhrady() {
  const loc = t => new Date(t - new Date().getTimezoneOffset() * 6e4).toISOString().slice(0, 10);       // dnešok podľa miestneho času, nie UTC
  const p = await api('GET', C('/client/payments')), today = loc(Date.now()), soon = loc(Date.now() + 7 * 864e5);
  // predvybrané sú len schválené záväzky splatné do 7 dní; neschválené faktúry si klient označí sám
  const pick = new Set(p.payables.filter(x => x.approved && x.iban && x.iban_checked && x.date_due && x.date_due <= soon).map(x => x.key)), D = { date: today };
  const sumBox = h('b'), upd = () => { const xs = p.payables.filter(x => pick.has(x.key)); sumBox.textContent = tx(`Vybrané: ${xs.length}, spolu ${fmt(xs.reduce((a, x) => a + x.amount, 0))}`); };
  const send = async () => {
    if (!pick.size) return toast('Vyber aspoň jednu položku', true);
    const fresh = p.payables.filter(x => pick.has(x.key) && x.iban && !x.iban_checked);
    if (fresh.length && !confirm(tx(`Neoverené účty: ${fresh.map(x => `${x.partner} ${x.iban}`).join('; ')}. Účet je len z faktúry; nový alebo zmenený účet je častý znak podvodnej faktúry. Over ho u dodávateľa inak než podľa kontaktu z faktúry. Zaplatiť na tieto účty?`))) return;
    const sk = await download('POST', C('/client/sepa'), { keys: [...pick], date: D.date, new_ok: fresh.length > 0, from_iban: S.payFrom || null }, `uhrady-${D.date}.xml`);
    if (sk) alert(tx('Príkaz je stiahnutý. Vynechané položky: ') + sk); else toast('Príkaz SEPA stiahnutý - nahraj ho do internetbankingu');
  };
  const due = r => [dsk(r.date_due), r.overdue_days ? h('span', { class: 'tag bad', style: 'margin-left:8px' }, tx(`po splatnosti ${r.overdue_days} d.`)) : null];
  const iban = x => !x.iban ? h('span', { class: 'tag bad', title: 'Účet dodávateľa doplní účtovník' }, 'chýba účet') : [h('span', { class: 'acct' }, x.iban.replace(/(.{4})/g, '$1 ').trim()), x.iban_checked ? null : h('span', { class: 'tag w', style: 'margin-left:8px', title: 'Účet je len z faktúry a účtovník ho ešte neoveril - pred úhradou ho over u dodávateľa' }, 'neoverený účet'),
    x.iban_fs === false ? h('span', { class: 'tag bad', style: 'margin-left:8px', title: S.L.company.vat_payer ? 'Tento účet dodávateľ neoznámil Finančnej správe. Pri platbe naň môže firma ručiť za jeho DPH - pred úhradou sa poraď s účtovníkom.' : 'Tento účet dodávateľ neoznámil Finančnej správe - pred úhradou ho over u dodávateľa.' }, 'účet nie je v zozname FS') : null];
  main(h('h2', {}, 'Úhrady'),
    h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Čo mám zaplatiť'),
      p.payables.length ? [table([{ k: 'k', t: '', f: x => h('input', { type: 'checkbox', checked: pick.has(x.key), disabled: !x.iban, onchange: e => { e.target.checked ? pick.add(x.key) : pick.delete(x.key); upd(); } }) },
        { k: 'partner', t: 'Dodávateľ' }, { k: 'ref', t: 'Faktúra' }, { k: 'date_due', t: 'Splatnosť', f: due }, { k: 'amount', t: 'Suma', num: 1 }, { k: 'iban', t: 'Účet', f: iban },
        { k: 'approved', t: 'Stav', f: x => x.approved ? '' : h('span', { class: 'tag w', title: 'Faktúru účtovník ešte neskontroloval - suma a účet sú z dokladu' }, 'ešte neschválená účtovníkom') }], p.payables),
        h('div', { class: 'bar', style: 'margin-top:8px' }, sumBox, h('label', {}, 'deň úhrady', dateIn(D.date, d => { D.date = d || today; })), payFromSel(), h('button', { onclick: send }, 'Príkaz SEPA .xml'),
          h('span', { class: 'hint' }, 'Súbor nahraj do internetbankingu ako hromadný príkaz. Neschválené faktúry a neoverené účty nie sú predvybrané.')), h('p', { class: 'hint', id: 'bank-name' }, 'Ak banka pred potvrdením ukáže, že názov príjemcu nesedí s účtom, neplať a ozvi sa účtovníkovi.')] : h('p', { class: 'hint' }, 'Nič na úhradu.')),
    h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Dane'),
      p.vat.length ? table([{ k: 'label', t: 'DPH za obdobie' }, { k: 'result', t: 'Suma', num: 1, f: v => fmt(Math.abs(v.result)) }, { k: 'what', t: '', f: v => v.payable ? tx(`na úhradu do ${dsk(v.due)}`) : v.result < 0 ? 'nadmerný odpočet' : 'bez dane na úhradu' },
        { k: 'pdf', t: '', f: v => v.payable ? h('a', { href: `/api/v1/c/${S.cid}/vat/${v.period}/payment.pdf`, target: '_blank' }, 'údaje na úhradu s QR') : '' }], p.vat) : (S.L.company.vat_payer ? h('p', { class: 'hint' }, 'DPH na úhradu sa tu objaví, keď účtovník obdobie uzavrie.') : null),
      h('div', { class: 'bar', style: 'margin-top:8px' }, h('button', { class: 'sec', onclick: () => go('platby') }, 'Iná platba dane (napr. daň vyberaná zrážkou)'))),
    h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Kto mi dlhuje'),
      p.receivables.length ? table([{ k: 'partner', t: 'Odberateľ' }, { k: 'ref', t: 'Faktúra' }, { k: 'date_due', t: 'Splatnosť', f: due }, { k: 'amount', t: 'Suma', num: 1 },
        { k: 'approved', t: 'Stav', f: x => x.approved ? '' : h('span', { class: 'tag w' }, 'čaká na schválenie') }], p.receivables, { foot: ['', '', '', p.receivables.reduce((a, x) => a + x.amount, 0), ''] }) : h('p', { class: 'hint' }, 'Nikto nič nedlhuje.')));
  upd();
}

/* ------------------------------------------------------------------ klient: dokumenty a ich stav */
const KSTATE = { inbox: ['prijatý, čaká na spracovanie', 'w'], proposed: ['spracúva sa', 'w'], posted: ['zaúčtovaný', 'ok'], settled: ['neúčtuje sa', ''] };
async function vKlientDoklady() {
  const [docs, mbox] = await Promise.all([kDocs(), api('GET', C('/mailbox'))]), base = `/api/v1/c/${S.cid}/documents/`;
  const sendFiles = async e => {
    let n = 0; const bad = [];
    for (const f of e.target.files) { try { await api('POST', C(`/inbox?filename=${encodeURIComponent(f.name)}`), await f.arrayBuffer(), true); n++; } catch (x) { bad.push(`${f.name} - ${tr(x.message)}`); } }
    await vKlientDoklady();
    if (n) toast(tx(`Odoslané účtovníkovi: ${n}`));
    if (bad.length) $('#main').prepend(h('div', { class: 'warnbox' }, h('b', {}, tx(`Neodoslané súbory: ${bad.length}`)), bad.map(x => h('div', {}, x)))); };
  const up = h('input', { type: 'file', id: 'kfile', multiple: true, accept: '.pdf,.jpg,.jpeg,.png,.heic,.xml', onchange: sendFiles });
  // telefón: doklad sa odfotí priamo fotoaparátom (capture), výber súborov má vlastné veľké tlačidlo; na širokej obrazovke ostáva pole ako doteraz
  const ks = kSearch('kdoklady', docs, rows => kDocTable(rows, base), 'Zatiaľ tu nie je žiadny doklad.', vKlientDoklady);
  const phoneUp = h('div', { class: 'kup' }, h('label', { class: 'kbig' }, 'Odfotiť doklad', h('input', { type: 'file', id: 'kcam', accept: 'image/*', capture: 'environment', onchange: sendFiles })), h('label', { class: 'kbig sec', for: 'kfile' }, 'Vybrať súbory'));
  main(h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Dokumenty'), h('p', { class: 'hint' }, 'Nahraj prijaté faktúry, bloky a iné doklady - účtovník ich spracuje. Pri každom doklade vidíš, v akom je stave.'),
      mbox && mbox.address ? h('p', { id: 'kmail' }, tx('Doklady môžeš poslať aj e-mailom ako prílohy na adresu '), h('b', {}, mailCopy(mbox.address)), tx('. Túto adresu môžeš dať aj dodávateľom, aby ti faktúry posielali v kópii; prvú správu od nového odosielateľa účtovník schvaľuje.')) : null,
      phoneUp, h('div', { class: 'bar' }, up, h('span', { style: 'flex:1' }), ks.input, kOlder(vKlientDoklady))),
    ks.box);
}
const kDocTable = (rows, base) => table([{ k: 'date_issue', t: 'Dátum', f: d => dsk(d.date_issue || (d.created_at || '').slice(0, 10)) }, { k: 'num', t: 'Číslo', f: d => d.ext_number || d.number || '' }, { k: 'partner', t: 'Partner' }, { k: 'text', t: 'Text', cls: 'clip' },
      { k: 'total', t: 'Suma', num: 1, f: d => d.total ? `${fmt(d.total)} ${d.currency || 'EUR'}` : '' }, { k: 'date_due', t: 'Splatnosť', f: d => dsk(d.date_due) },
      { k: 'status', t: 'Stav', f: d => { const st = ['FV', 'ZV'].includes(d.kind) ? kInvState(d) : [(KSTATE[d.status] || [d.status])[0], (KSTATE[d.status] || ['', ''])[1]]; return [h('span', { class: 'tag ' + st[1] }, st[0]), d.status === 'settled' && d.settled ? h('span', { class: 'hint', style: 'margin-left:6px' }, d.settled) : null,
        postarBox(d, d.id).filter(x => x && x.classList.contains('tag')).map(x => h('div', { style: 'margin-top:4px' }, x)), postarNo(d, 'warnbox')]; } },
      { k: 'f', t: '', f: d => d.file_name ? /\.(xml|docx|xlsx)$/i.test(d.file_name) ? [h('span', { class: 'link', onclick: () => sheetOver(d.id) }, 'zobraziť'), ' ', h('a', { href: base + d.id + '/file', target: '_blank' }, 'súbor')] : h('a', { href: base + d.id + '/file', target: '_blank' }, 'príloha') : ['FV', 'ZV'].includes(d.kind) && !kOutside(d) ? h('a', { href: base + d.id + '/invoice.pdf', target: '_blank' }, 'PDF') : '' }], rows);

/* Denník pre klienta: len na čítanie, stĺpce dátum, doklad, text, účty, suma, partner, stredisko a zákazka -
   viac server klientovi ani nepošle (main.JOURNAL_CLIENT). Otvára sa na posledných zápisoch roka; filter platí hneď po opustení poľa alebo Enter.
   Stredisko a zákazka sa ukážu len vtedy, keď ich niektorý riadok má. Na faktúru a doklad s prílohou vedie odkaz, ostatné doklady klient neotvára. */
const KJ_ROWS = 300;
async function vKlientDennik() {
  const y = S.L.company.year, key = `${S.cid}/${y}`;
  if (!S.kj || S.kj.key !== key) S.kj = { key, date_from: `${y}-01-01`, date_to: `${y}-12-31`, account: '', q: '', drafts: false, n: KJ_ROWS };
  const f = S.kj, again = k => { f.n = KJ_ROWS; f.focus = k; vKlientDennik(); };
  const qs = new URLSearchParams(Object.fromEntries(Object.entries({ date_from: f.date_from, date_to: f.date_to, account: f.account.trim(), q: f.q.trim(), status: f.drafts ? '' : 'posted', tail: f.n }).filter(([, v]) => v !== '' && v != null)));
  const m = {}, rows = await api('GET', C('/journal?' + qs), undefined, false, m);
  const total = +m.h.get('x-total-count') || rows.length, turnover = +m.h.get('x-total-amount') || 0;
  const acct = a => h('span', { title: acctName(a) || acctName(String(a || '').slice(0, 3)) || null }, a || '');
  const doc = r => { const base = `/api/v1/c/${S.cid}/documents/${r.doc_id}/`;
    return !r.doc_id ? '' : r.has_pdf ? h('a', { href: base + 'invoice.pdf', target: '_blank', title: 'Otvoriť faktúru v PDF' }, r.doc_number)
      : r.has_file ? h('a', { href: base + 'file', target: '_blank', title: 'Otvoriť prílohu dokladu' }, r.doc_number) : r.doc_number || ''; };
  const any = k => rows.some(r => r[k]);
  const cols = [{ k: 'date', t: 'Dátum', f: r => dsk(r.date) }, { k: 'doc_number', t: 'Doklad', f: doc },
    { k: 'text', t: 'Text', f: r => [r.text || '', r.status !== 'posted' ? h('span', { class: 'tag w', style: 'margin-left:6px', title: 'Účtovník tento zápis ešte neschválil - môže sa zmeniť' }, 'návrh') : null] },
    { k: 'md', t: 'MD', cls: 'acct', f: r => acct(r.md) }, { k: 'd', t: 'D', cls: 'acct', f: r => acct(r.d) },
    { k: 'amount', t: 'Suma', num: 1, f: r => [fmt(r.amount), r.currency && r.currency !== 'EUR' && r.fc_amount ? h('div', { class: 'hint' }, `${fmt(r.fc_amount)} ${r.currency}`) : null] },
    { k: 'partner', t: 'Partner' }, any('center') ? { k: 'center', t: 'Stredisko' } : null, any('project') ? { k: 'project', t: 'Zákazka' } : null].filter(Boolean);
  const F = {};
  F.date_from = dateBox(f.date_from, v => { f.date_from = v || `${y}-01-01`; again('date_from'); }); F.date_to = dateBox(f.date_to, v => { f.date_to = v || `${y}-12-31`; again('date_to'); });
  F.account = h('input', { value: f.account, placeholder: 'napr. 311 alebo 5', style: 'width:120px', list: 'dl-acct', title: 'Číslo účtu alebo jeho začiatok: 311 = odberatelia, 5 = všetky náklady', onchange: e => { f.account = e.target.value; again('account'); } });
  F.q = h('input', { value: f.q, placeholder: 'text, doklad, partner', style: 'width:200px', onchange: e => { f.q = e.target.value; again('q'); } });
  const filtered = f.account.trim() || f.q.trim() || f.date_from !== `${y}-01-01` || f.date_to !== `${y}-12-31`;
  main(h('div', { class: 'bar jbar' }, h('h2', { style: 'margin:0 8px 0 0' }, tx(`Denník ${y}`)),
      h('label', {}, 'od', F.date_from), h('label', {}, 'do', F.date_to), h('label', {}, 'účet', F.account), h('label', {}, 'hľadať', F.q),
      filtered ? h('button', { class: 'sec', 'data-key': 'esc', onclick: () => { S.kj = null; vKlientDennik(); } }, 'Zrušiť filter') : null, h('span', { style: 'flex:1' }),
      h('label', { class: 'chk', title: 'Bez zaškrtnutia sú v denníku len zápisy, ktoré účtovník už schválil a zaúčtoval' }, h('input', { type: 'checkbox', checked: f.drafts, onchange: e => { f.drafts = e.target.checked; again(); } }), 'aj neschválené návrhy')),
    h('p', { class: 'hint' }, 'Denník je len na čítanie: ukazuje, ako účtovník zaúčtoval doklady firmy. Opravy robí účtovník - ak niečo nesedí, napíš mu číslo dokladu.'),
    total > rows.length ? h('div', { class: 'bar' }, h('span', { class: 'hint' }, tx(`Zobrazených je posledných ${rows.length} z ${total} zápisov.`)),
      h('button', { class: 'sec', onclick: () => { f.n += 1000; f.focus = null; vKlientDennik(); } }, 'Načítať starších 1000'), h('button', { class: 'sec', onclick: () => { f.n = total; f.focus = null; vKlientDennik(); } }, 'Zobraziť všetky')) : null,
    rows.length ? h('div', { id: 'kj' }, table(cols, rows, { rowClass: r => r.status !== 'posted' ? 'draft' : '', foot: cols.map((c, i) => i === 2 ? tx(`Spolu ${total} zápisov`) : c.k === 'amount' ? turnover : '') }))
      : h('p', { class: 'hint' }, filtered ? 'Filtru nevyhovuje žiadny zápis.' : tx(`V roku ${y} zatiaľ nie je nič zaúčtované.`)));
  const mEl = $('#main'), jb = mEl.querySelector('.jbar'); if (jb) mEl.style.setProperty('--jbar', jb.offsetHeight + 'px');      // hlavička tabuľky drží pod lištou filtra
  if (f.focus && F[f.focus]) { F[f.focus].focus(); F[f.focus].select && F[f.focus].select(); } else mEl.scrollTop = mEl.scrollHeight;      // denník sa otvára na posledných zápisoch
}

/* Hlavná kniha pre klienta (len na čítanie): majiteľ pri firme so zapnutým prepínačom client_books, na tých istých pravidlách ako denník klienta.
   Zoznam účtov so stavmi a obratmi za obdobie (len zápisy, ktoré účtovník už zaúčtoval); klik alebo Enter otvorí pohyby účtu s protiúčtom
   a priebežným zostatkom, Esc sa vráti na zoznam. Server klientovi pošle z riadka len to, čo v denníku (main.JOURNAL_CLIENT) a obraty riadka.
   Na faktúru a doklad s prílohou vedie odkaz ako v denníku. Nič sa nedá meniť, výstupy do súborov ostávajú v kancelárii. */
const KHK_ROWS = 300;
async function vKlientHK(acct) {
  const y = S.L.company.year, key = `${S.cid}/${y}`, today = new Date(Date.now() - new Date().getTimezoneOffset() * 6e4).toISOString().slice(0, 10);
  if (!S.khk || S.khk.key !== key) S.khk = { key, date_from: `${y}-01-01`, date_to: today.startsWith(y + '-') ? today : `${y}-12-31`, prefix: '', n: KHK_ROWS };
  const f = S.khk, q = `date_from=${f.date_from}&date_to=${f.date_to}`, again = k => { f.focus = k; vKlientHK(acct); };
  const dFrom = dateBox(f.date_from, v => { f.date_from = v || `${y}-01-01`; again('from'); }), dTo = dateBox(f.date_to, v => { f.date_to = v || `${y}-12-31`; again('to'); });
  const period = [h('label', {}, 'od', dFrom), h('label', {}, 'stav k', dTo)];
  const hint = h('p', { class: 'hint' }, 'Hlavná kniha je len na čítanie: stavy a obraty účtov zo zápisov, ktoré účtovník už zaúčtoval. Opravy robí účtovník - ak niečo nesedí, napíš mu číslo dokladu.');
  if (acct) {
    f.last = acct;
    const det = await api('GET', C(`/reports/account/${encodeURIComponent(acct)}?limit=${f.n}&${q}`));
    const name = acctName(acct) || acctName(acct.replace(/\.0+$/, '')) || acctName(acct.slice(0, 3)) || '';
    const doc = r => { const base = `/api/v1/c/${S.cid}/documents/${r.doc_id}/`;
      return !r.doc_id ? '' : r.has_pdf ? h('a', { href: base + 'invoice.pdf', target: '_blank', title: 'Otvoriť faktúru v PDF' }, r.doc_number)
        : r.has_file ? h('a', { href: base + 'file', target: '_blank', title: 'Otvoriť prílohu dokladu' }, r.doc_number) : r.doc_number || ''; };
    const anyP = det.rows.some(r => r.partner);
    const cols = [{ k: 'date', t: 'Dátum', f: r => r.date ? dsk(r.date) : '' }, { k: 'doc_number', t: 'Doklad', f: r => r.date ? doc(r) : '' }, { k: 'text', t: 'Text' },
      { k: 'counter', t: 'Protiúčet', cls: 'acct', f: r => r.counter ? h('span', { title: acctName(r.counter) || acctName(String(r.counter).slice(0, 3)) || null }, r.counter) : '' },
      { k: 'turn_md', t: 'MD', num: 1, f: r => r.turn_md ? fmt(r.turn_md) : '' }, { k: 'turn_d', t: 'D', num: 1, f: r => r.turn_d ? fmt(r.turn_d) : '' }, { k: 'running', t: 'Zostatok', num: 1 },
      anyP ? { k: 'partner', t: 'Partner' } : null].filter(Boolean);
    const head = [{ text: tx(`Počiatočný stav k ${dsk(det.date_from)}`), running: det.ps },
      det.count > det.rows.length ? { text: tx(`Zostatok pred prvým zobrazeným zápisom (starších zápisov: ${det.count - det.rows.length})`), running: det.carried } : null].filter(Boolean);
    main(ehead(tx(`Účet ${acct} ${name}`), period, [], ['Hlavná kniha', () => vKlientHK()]), hint,
      det.count > det.rows.length ? h('div', { class: 'bar' }, h('span', { class: 'hint' }, tx(`Zobrazených je posledných ${det.rows.length} z ${det.count} zápisov.`)),
        h('button', { class: 'sec', onclick: () => { f.n += 1000; f.focus = null; vKlientHK(acct); } }, 'Načítať starších 1000'), h('button', { class: 'sec', onclick: () => { f.n = det.count; f.focus = null; vKlientHK(acct); } }, 'Zobraziť všetky')) : null,
      h('div', { id: 'khk' }, table(cols, [...head, ...det.rows], { rowClass: r => r.date ? '' : 'grp', foot: cols.map(c => c.k === 'text' ? tx(`Obraty a konečný stav k ${dsk(det.date_to)}`) : c.k === 'turn_md' ? det.md : c.k === 'turn_d' ? det.d : c.k === 'running' ? det.ks : '') })));
    const mEl = $('#main'); if (f.focus === 'from') dFrom.focus(); else if (f.focus === 'to') dTo.focus(); else mEl.scrollTop = mEl.scrollHeight;      // účet sa otvára na posledných pohyboch
    f.focus = null; return;
  }
  f.n = KHK_ROWS;
  const tb = await api('GET', C('/reports/trial-balance?groups=1&' + q));
  const rows = tb.rows.filter(r => r.account.startsWith(f.prefix)), sum = k => rows.reduce((s, r) => s + (r.total ? 0 : r[k]), 0);
  const pre = h('input', { value: f.prefix, placeholder: 'napr. 3 alebo 311', style: 'width:120px', title: 'Číslo účtu alebo jeho začiatok: 3 = zúčtovacie vzťahy, 311 = odberatelia', onchange: e => { f.prefix = e.target.value.trim(); again('prefix'); } });
  const filtered = f.prefix || f.date_from !== `${y}-01-01`;
  const cols = [{ k: 'account', t: 'Účet', cls: 'acct', w: 90, f: r => h('span', { title: r.total ? 'Súčet účtu so všetkými analytikami' : r.bare ? 'Zápisy na účte bez analytiky' : null }, r.account) },
    { k: 'name', t: 'Názov', f: r => r.bare ? [r.name, h('span', { class: 'hint' }, ' ' + tr('bez analytiky'))] : r.name },
    { k: 'ps', t: 'Počiatočný stav', num: 1, w: 140 }, { k: 'md', t: 'Obrat MD', num: 1, w: 140 }, { k: 'd', t: 'Obrat D', num: 1, w: 140 }, { k: 'ks', t: 'Konečný stav', num: 1, w: 140 }];
  main(ehead(tx(`Hlavná kniha ${y}`), [...period, h('label', {}, 'účet', pre), filtered ? h('button', { class: 'sec', 'data-key': 'esc', onclick: () => { S.khk = null; vKlientHK(); } }, 'Zrušiť filter') : null], []), hint,
    rows.length ? h('div', { id: 'khk' }, elist(cols, rows, { onRow: r => vKlientHK(r.account), rowClass: r => r.total ? 'grp' : r.account.includes('.') && rows.some(x => x.total && r.account.startsWith(x.account + '.')) ? 'ana' : '',
        foot: ['', tx(`Spolu ${rows.filter(r => !r.total).length} účtov`), sum('ps'), sum('md'), sum('d'), sum('ks')] }))
      : h('div', { class: 'empty' }, filtered ? 'Filtru nevyhovuje žiadny účet.' : tx(`V roku ${y} zatiaľ nie je nič zaúčtované.`)));
  $('#main .ehead').addEventListener('keydown', e => { const r = $('#khk tbody tr.kb'); if (e.key === 'ArrowDown' && e.target.tagName === 'INPUT' && r) { e.preventDefault(); r.focus(); } });      // z filtra šípkou dole do zoznamu
  if (f.focus === 'prefix') { pre.focus(); pre.select(); } else if (f.focus === 'from') dFrom.focus(); else if (f.focus === 'to') dTo.focus(); else { const trs = [...document.querySelectorAll('#khk tbody tr.kb')], at = rows.findIndex(r => r.account === f.last), r0 = trs[at] || trs[0]; if (r0) { r0.focus(); r0.scrollIntoView({ block: 'nearest' }); } }      // po návrate z účtu ostáva kurzor na ňom
  f.focus = null;
}

async function vNastavenia() {
  const TABS = [['firma', 'Firma'], ['banka', 'Banka a pokladnice'], ['obdobie', 'Obdobie a číslovanie'], ['pravidla', 'Pravidlá návrhu'], ['integracie', 'Integrácie'], isAdmin() ? ['kancelaria', 'Kancelária'] : null, ['ciselniky', 'Číselníky'], ['historia', 'História zmien']].filter(Boolean);
  const tab = TABS.some(t => t[0] === S.tab.nastavenia) ? S.tab.nastavenia : 'firma', on = k => tab === k;
  const reSet = async () => { await loadLookups(); nav(); vNastavenia(); };      // „Načítať aktuálny stav“ po odmietnutej zmene (staleBox)
  // každá karta si načíta len svoje údaje
  const [jobs, params, keys, audit, series, od, banks, zal, users, mailInfo] = await Promise.all([isAdmin() && on('kancelaria') ? api('GET', '/jobs') : null, on('ciselniky') ? api('GET', '/params') : [], isAdmin() && on('integracie') ? api('GET', '/api-keys') : [], on('historia') ? api('GET', C('/audit?limit=300')) : [],
    on('obdobie') ? api('GET', C('/series')) : [], on('integracie') ? api('GET', C('/odoo')) : {}, on('banka') ? api('GET', C('/bank-accounts')) : [], isAdmin() && on('kancelaria') ? api('GET', '/backups') : null, isAdmin() && on('kancelaria') ? api('GET', '/users') : [], isAdmin() && on('kancelaria') && S.me && S.me.mode === 'login' ? api('GET', '/mail') : null]);
  const aiS = on('integracie') ? await api('GET', C('/ai')) : null;
  const fsList = on('ciselniky') ? await api('GET', '/fs-iban') : null, prov = on('ciselniky') || on('banka') ? await api('GET', C('/providers')) : null;
  const fsCard = () => !fsList ? null : h('div', { class: 'card', id: 'fslist' }, h('h3', { style: 'margin-top:0' }, 'Zoznam účtov platiteľov DPH (Finančná správa)'),
    h('p', { class: 'hint' }, 'Bankové účty, ktoré platitelia DPH oznámili Finančnej správe (§ 6 zákona o DPH). Program s ním porovná účet na prijatej faktúre slovenského platiteľa, účty partnera v adresári a účty v príkaze na úhradu, kde zapíše aj deň zoznamu. Sťahuje sa každú noc s nočnými úlohami; na počítači bez nich tlačidlom. Program si z neho drží len IČ DPH a čísla účtov.'),
    h('div', { class: 'tr' }, h('span', {}, fsList.loaded ? tx(`Stav k ${dsk(fsList.list_date)}: účty ${fsList.accounts}, platitelia ${fsList.payers}; stiahnuté ${(fsList.downloaded_at || '').replace('T', ' ').slice(0, 16)}`) : tr('Zoznam ešte nie je načítaný - účty sa neoverujú.')),
      h('span', { class: 'tag ' + (fsList.loaded ? 'ok' : 'w') }, fsList.loaded ? 'načítaný' : 'chýba')),
    canPost() ? h('div', { class: 'bar', style: 'margin-top:8px' }, h('button', { class: 'sec', id: 'fsupdate', onclick: async e => { e.target.disabled = true; e.target.textContent = tr('Sťahujem zoznam...'); let r; try { r = await api('POST', '/fs-iban/update'); } catch (x) { return vNastavenia(); }
      toast(r.note ? r.note : tx(`Zoznam načítaný: stav k ${dsk(r.list_date)}, účty ${r.accounts}`), !!r.note); vNastavenia(); } }, 'Aktualizovať zoznam')) : null);
  const [mbox, post, ruleData] = await Promise.all([on('integracie') && myRole() !== 'readonly' ? api('GET', C('/mailbox')) : null, isAdmin() && on('kancelaria') ? api('GET', '/mailbox') : null, on('pravidla') ? api('GET', C('/rules')) : null]);
  const loginMode = !!(S.me && S.me.mode === 'login'), yNow = new Date().getFullYear();
  const [termsInfo, usage, work] = isAdmin() && on('kancelaria') ? await Promise.all([loginMode ? api('GET', '/terms?cid=' + S.cid) : null, api('GET', '/ai/usage?year=' + (S.usageYear || yNow)), api('GET', '/workload' + (S.workMonth ? '?month=' + S.workMonth : ''))]) : [null, null, null];
  // Zmazanie celej firmy (len správca): najprv export, potom presný názov a potvrdenie. Bez klávesovej skratky - nedá sa vrátiť.
  const deleteCard = () => { if (!isAdmin()) return null; const D = {};
    const del = async () => { if (D.name.value.trim() !== c.name.trim()) { D.name.focus(); return toast('Na potvrdenie napíš presný názov firmy, ktorú mažeš', true); }
      if (!confirm(tx(`Zmazať firmu ${c.name} so všetkými dokladmi, prílohami a históriou zmien? Nedá sa to vrátiť inak než obnovou celej zálohy programu.`))) return;
      try { await api('DELETE', C(''), { name: D.name.value.trim() }); } catch (e) { return; }
      try { localStorage.removeItem('cid'); sessionStorage.removeItem('cid'); } catch (e) { }
      alert(tx(`Firma ${c.name} je zmazaná.`)); location.hash = ''; location.reload(); };
    return h('details', { class: 'card', id: 'delco', style: 'margin-top:12px' }, h('summary', { style: 'cursor:pointer;color:var(--bad)' }, 'Zmazanie firmy'),
      h('p', { class: 'hint' }, 'Zmaže všetky záznamy firmy (denník, doklady, partnerov, evidencie, históriu zmien), jej prílohy, prístupy používateľov k nej a kľúče. V programe ostane len zápis, kto a kedy firmu zmazal, jej názov a IČO a súčty čítania modelom. Najprv stiahni export firmy a odlož ho alebo odovzdaj klientovi; bez exportu z posledných 24 hodín program firmu nezmaže. Staršie zálohy celého programu firmu obsahujú, kým ich nenahradia novšie.'),
      h('div', { class: 'bar' }, h('button', { class: 'sec', onclick: () => download('GET', C('/export/company.zip')) }, '1. Stiahnuť export firmy'),
        h('label', {}, 'názov firmy na potvrdenie', D.name = h('input', { placeholder: c.name, style: 'width:280px', autocomplete: 'off' })),
        h('button', { class: 'danger', onclick: del }, '2. Zmazať firmu natrvalo'))); };
  // Podmienky používania: súbor (PDF), verzia, účinnosť a riadok prevádzkovateľa; pod tým, kto aktuálnu verziu potvrdil
  const termsCard = () => { if (!termsInfo) return null; const t = termsInfo, T = {}, eff = dateIn(t.effective);
    const saveT = async () => { if (t.active && T.version.value.trim() !== t.version && !confirm(tr('Zmena verzie si vypýta nové potvrdenie podmienok od všetkých používateľov. Pokračovať?'))) return;
      try { await api('PUT', '/terms', { version: T.version.value, effective: eff.iso || null, operator: T.op.value }); } catch (e) { return; }      // odmietnutie ukázal api()
      toast('Podmienky uložené'); S.me = await (await fetch('/api/v1/me')).json();
      if (S.me.terms && S.me.terms.needs) return termsScreen();          // nová verzia platí aj pre správcu: potvrdí ju hneď, inak by ho server ďalej nepustil
      vNastavenia(); };
    const pick = h('input', { type: 'file', accept: 'application/pdf,.pdf', style: 'display:none', onchange: async e => { const f = e.target.files[0]; if (!f) return;
      try { await api('POST', '/terms/file?filename=' + encodeURIComponent(f.name), await f.arrayBuffer(), true); } catch (x) { e.target.value = ''; return; }
      toast('Súbor podmienok nahratý'); vNastavenia(); } });
    return h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Podmienky používania'),
      h('p', { class: 'hint' }, 'Nahraj podmienky používania a ochranu údajov ako PDF a urči verziu. Prihlasovacia karta potom ukáže odkaz na ne a riadok prevádzkovateľa, každý používateľ ich raz potvrdí (pri novej verzii znova) a majiteľ firmy dostane nepovinné potvrdenie za firmu. Kým verzia alebo súbor chýba, nič sa nepotvrdzuje.'),
      t.active ? h('div', { class: 'note' }, tx(`Verzia ${t.version} platí: potvrdilo ${t.accepted} z ${t.users} používateľov, potvrdenie za firmu je pri ${t.companies_confirmed} firmách.`),
          t.missing.length ? h('span', { class: 'hint', title: t.missing.join(', ') }, tx(` Ešte nepotvrdili: ${t.missing.slice(0, 6).join(', ')}${t.missing.length > 6 ? ' ...' : ''}`)) : null)
        : h('div', { class: 'note' }, 'Podmienky nie sú nastavené: nič sa nepotvrdzuje a prihlasovacia karta odkaz nemá.'),
      h('div', { class: 'fgrid' }, h('label', {}, 'Verzia', T.version = h('input', { value: t.version || '', placeholder: 'napr. 1' })), h('label', {}, 'Účinná od', eff),
        h('label', { class: 'w3' }, 'Riadok prevádzkovateľa na prihlasovacej karte', T.op = h('input', { value: t.operator || '', placeholder: 'názov, sídlo, registračné číslo, e-mail' }))),
      h('div', { class: 'bar' }, h('button', { 'data-key': 'post', onclick: saveT }, 'Uložiť podmienky'), pick, h('button', { class: 'sec', onclick: () => pick.click() }, t.file ? 'Nahrať nový súbor (PDF)' : 'Nahrať súbor (PDF)'),
        t.file ? h('a', { href: '/api/v1/terms/file', target: '_blank', rel: 'noopener' }, document.createTextNode(t.file_name || 'podmienky.pdf')) : h('span', { class: 'hint' }, 'súbor zatiaľ nie je nahratý')),
      t.company.length ? h('p', { class: 'hint', style: 'margin-bottom:0' }, tx(`Potvrdenie za firmu ${c.name}: `) + t.company.map(r => `${r.name} - ` + tx(`verzia ${r.version}, `) + (r.yes ? tx(`potvrdené ${dsk(String(r.at).slice(0, 10))}`) : tr('nepotvrdené'))).join('; ')) : null); };
  // Čítanie dokladov modelom po firmách a kanceláriách za rok: sumy z cien uložených pri odoslaní, časť na vyúčtovanie odo dňa „Účtovať od“
  const usageCard = () => { if (!usage || !(loginMode || usage.total.calls || usage.bill_from)) return null; const u = usage, n4 = x => (x || 0).toLocaleString('sk-SK', { minimumFractionDigits: 2, maximumFractionDigits: 4 });
    const bf = dateIn(u.bill_from, async d => { await api('PUT', '/ai', { bill_from: d || '' }); toast('Uložené'); vNastavenia(); });
    return h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Čítanie dokladov: spotreba po firmách'),
      h('div', { class: 'bar' }, h('label', {}, 'rok', h('select', { onchange: e => { S.usageYear = +e.target.value; vNastavenia(); } }, u.years.map(y => h('option', { value: y, selected: y === u.year }, y)))),
        h('label', { title: 'Deň, odkedy sa čítanie účtuje kanceláriám (prechod servera na kľúč prevádzkovateľa). Staršie odoslania sú v sume, nie v časti na vyúčtovanie.' }, 'účtovať od', bf),
        h('span', { class: 'sp', style: 'flex:1' }), h('button', { class: 'sec', onclick: () => download('GET', '/ai/usage.csv?year=' + u.year) }, 'Stiahnuť CSV')),
      h('p', { class: 'hint' }, 'Suma je v mene cenníka (cena za milión tokenov v nastavení čítania) a počíta sa z ceny uloženej pri každom odoslaní, takže neskoršia zmena cenníka staršie sumy nemení.'
        + (u.total.unpriced ? tx(` Odoslaní bez uloženej ceny (staršie záznamy): ${u.total.unpriced} - v sume nie sú.`) : '')),
      u.rows.length ? table([{ k: 'office', t: 'Kancelária', f: r => document.createTextNode(r.office || '') }, { k: 'name', t: 'Firma', f: r => h('span', {}, document.createTextNode(r.name), r.deleted ? h('span', { class: 'tag', style: 'margin-left:6px' }, tx(`zmazaná ${dsk(r.deleted)}`)) : null) },
          { k: 'ico', t: 'IČO' }, { k: 'calls', t: 'Volania', num: 1, f: r => String(r.calls) }, { k: 'tok', t: 'Tokeny', num: 1, f: r => (r.tokens_in + r.tokens_out).toLocaleString('sk-SK') },
          { k: 'cost', t: 'Suma', num: 1, f: r => n4(r.cost) }, { k: 'billable', t: 'Na vyúčtovanie', num: 1, f: r => n4(r.billable) }], u.rows)
        : h('div', { class: 'empty' }, tx(`V roku ${u.year} sa modelu nič neodoslalo.`)),
      h('h4', { style: 'margin:12px 0 4px' }, tx(`Kancelárie k 31.12.${u.year}`)),
      table([{ k: 'office', t: 'Kancelária', f: o => o.office ? document.createTextNode(o.office) : h('span', { class: 'hint' }, 'bez kancelárie') }, { k: 'companies', t: 'Firiem', num: 1, f: o => String(o.companies) },
        { k: 'calls', t: 'Volania', num: 1, f: o => String(o.calls) }, { k: 'cost', t: 'Suma', num: 1, f: o => n4(o.cost) }, { k: 'billable', t: 'Na vyúčtovanie', num: 1, f: o => n4(o.billable) }], u.offices),
      h('p', { class: 'hint', style: 'margin-bottom:0' }, 'Kanceláriu firmy nastavíš v Nastavenia - Firma (pole Účtovná kancelária).')); };
  // zálohy celého programu (všetky firmy): priečinok, záloha hneď, stiahnutie, obnova; export len tejto firmy
  const Z = {}, when = b => `${dsk(b.created.slice(0, 10))} ${b.created.slice(11, 16)}`, mb = n => (n / 1048576).toLocaleString('sk-SK', { maximumFractionDigits: 1 }) + ' MB';
  const restore = async b => {
    if (!confirm(tx(`Obnoviť celý program zo zálohy z ${when(b)}? Všetky firmy sa vrátia do stavu tejto zálohy a zmeny po nej z programu zmiznú. Súčasný stav sa predtým sám zazálohuje ako záloha „pred obnovou“.`))) return;
    const r = await api('POST', `/backups/${b.name}/restore`, { confirm: b.name });
    alert(tx(`Obnovené zo zálohy ${r.restored}: firmy ${r.companies}, doklady ${r.documents}. Stav pred obnovou je v zálohe ${r.safety}.`)); location.reload();
  };
  // e-maily z programu: stav nastavenia, posledný pokus a skúšobná správa (nastavuje sa v prostredí servera, nie tu)
  const mailCard = () => !mailInfo ? null : h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'E-maily z programu'),
    mailInfo.configured ? h('p', { class: 'hint' }, tx(`Odosielateľ ${mailInfo.from}, server ${tr(mailInfo.via)}. Používateľ s e-mailom dostane pri prihlásení z nového zariadenia kód a nové heslo si vie vyžiadať sám.`))
      : h('div', { class: 'warnbox' }, 'Odosielanie e-mailov nie je nastavené, preto je vypnutý kód pre nové zariadenie aj zabudnuté heslo. Nastavuje sa na serveri v súbore s prostredím (DENNIK_SMTP_HOST, DENNIK_MAIL_FROM), postup je v deploy/README.md.'),
    mailInfo.last ? h('div', { class: 'tr' }, h('span', {}, tx(`Posledný e-mail: ${mailInfo.last.at.replace('T', ' ')}, adresát ${mailInfo.last.to}`)), h('span', { class: 'tag ' + (mailInfo.last.ok ? 'ok' : 'w') }, mailInfo.last.ok ? 'odoslaný' : 'chyba')) : null,
    mailInfo.last && mailInfo.last.error ? h('div', { class: 'warnbox' }, mailInfo.last.error) : null,
    mailInfo.configured ? h('div', { class: 'bar', style: 'margin-top:8px' }, h('button', { class: 'sec', onclick: async () => { try { const r = await api('POST', '/mail/test', {}); toast(tx(`Skúšobný e-mail odoslaný na ${r.to}`)); } finally { vNastavenia(); } } }, 'Poslať skúšobný e-mail'),
      h('span', { class: 'hint' }, 'Príde na tvoju adresu zo zoznamu používateľov.')) : null,
    // e-maily klientom: jediná správa, ktorú program posiela klientovi nevyžiadane, je Správa pre klienta - kým klienti o portáli nevedia, je vypnutá
    h('label', { class: 'chk', style: 'display:flex;gap:6px;align-items:center;margin-top:10px;font-weight:500' }, h('input', { type: 'checkbox', id: 'mail-clients', checked: mailInfo.clients.on, onchange: async e => {
      if (e.target.checked && !confirm('Povoliť e-maily klientom? Účtovník a správca potom môžu poslať klientovi Správu pre klienta (priebežný výsledok v PDF).')) { e.target.checked = false; return; }
      try { await api('PUT', '/mail', { clients: e.target.checked }); toast(e.target.checked ? 'E-maily klientom sú povolené' : 'E-maily klientom sú vypnuté'); } finally { vNastavenia(); } } }), 'E-maily klientom'),
    h('p', { class: 'hint', id: 'mail-clients-hint', style: 'margin:2px 0 0' }, 'Vypnuté: program klientovi nepošle nič, Správa pre klienta sa dá len stiahnuť. Zapni, až keď klienti o portáli vedia. Kód pri prihlásení a odkaz na nové heslo idú človeku, ktorý si ich sám vyžiadal, a tento prepínač sa ich netýka.',
      mailInfo.clients.at ? [' ', tx('Naposledy zmenil: '), document.createTextNode(`${mailInfo.clients.by || ''}, ${dsk(mailInfo.clients.at.slice(0, 10))}`)] : null));
  // Nočné úlohy: čo program robí sám (stav odoslaných faktúr, prevzatie doručených, kontroly obdobia, ranný súhrn) a ako dopadol posledný beh
  const jobLine = j => { const l = j.last, m = l && l.summary || {};
    const txt = !l ? tr('ešte nebežala') : l.error ? l.error
      : j.name === 'postar_status' ? tx(`overené faktúry: ${m.checked || 0}, odmietnuté: ${(m.rejected || []).length}, neodoslané: ${(m.failed || []).length}`)
      : j.name === 'postar_inbox' ? tx(`prevzaté doklady: ${m.imported || 0}, už v programe: ${m.duplicate || 0}`)
      : j.name === 'period_checks' ? tx(`firmy: ${m.companies || 0}, chyby kontrol: ${m.errors || 0}`)
      : j.name === 'month_start' ? tx(`návrhy: predpisy zo zmlúv ${m.schedule_docs || 0}, odpisy ${m.depreciation_docs || 0}`)
      : j.name === 'vies' ? tx(`overené čísla: ${m.checked || 0}, prestali platiť: ${(m.lost || []).length}, bez odpovede: ${m.unknown || 0}, odložené na ďalšiu noc: ${m.postponed || 0}`)
      : j.name === 'fs_iban' ? (m.note ? tr(m.note) : tx(`účty v zozname: ${m.accounts || 0}, stav k ${dsk(m.list_date)}`))
      : j.name === 'digest' ? (m.note ? tr(m.note) : tx(`odoslané súhrny: ${m.sent || 0}, bez noviniek: ${m.nothing_to_report || 0}`)) : '';
    const bad = l && (!l.ok || (m.problems || []).length);
    return h('tr', { 'data-job': j.name }, h('td', {}, tr(j.title)), h('td', {}, j.at ? (j.monthly ? tr('prvý beh v mesiaci') : j.at) : h('span', { class: 'hint' }, 'len ručne')),
      h('td', {}, l ? l.finished.replace('T', ' ').slice(0, 16) : ''), h('td', {}, l ? h('span', { class: 'tag ' + (bad ? 'w' : 'ok') }, bad ? 'pozri' : 'v poriadku') : ''),
      h('td', {}, txt, (m.problems || []).slice(0, 5).map(x => h('div', { class: 'hint' }, (x.company ? x.company + ': ' : '') + tr(x.text))), (m.problems || []).length > 5 ? h('div', { class: 'hint' }, tx(`a ďalšie: ${m.problems.length - 5}`)) : null)); };
  const jobsCard = () => !jobs ? null : h('div', { class: 'card', id: 'jobs' }, h('h3', { style: 'margin-top:0' }, 'Nočné úlohy'),
    h('p', { class: 'hint' }, jobs.times.night ? [tx(`Program ich spúšťa sám každý deň o ${jobs.times.night}.`), ' ', jobs.times.digest ? tx(`Ranný súhrn posiela o ${jobs.times.digest}.`) + ' ' : '', tr('Nič sa pri nich neúčtuje a z programu odíde len súhrn e-mailom ľuďom kancelárie.')].join('')
      : 'Automatické spúšťanie je vypnuté (program nebeží v režime servera alebo je nastavené DENNIK_JOBS=off). Úlohy sa dajú spustiť ručne.'),
    h('table', { class: 'grid' }, h('thead', {}, h('tr', {}, ['Úloha', 'Kedy', 'Posledný beh', 'Stav', 'Výsledok'].map(t => h('th', {}, t)))), h('tbody', {}, jobs.jobs.map(jobLine))),
    h('div', { class: 'bar', style: 'margin-top:8px' }, h('button', { class: 'sec', id: 'jobs-run', disabled: jobs.running ? '' : null, onclick: async e => { e.target.disabled = true; await api('POST', '/jobs/run', {}); toast('Nočné úlohy bežia'); jobsWait(); } }, 'Spustiť teraz'),
      mailInfo && mailInfo.configured ? h('button', { class: 'sec', id: 'jobs-digest', disabled: jobs.running ? '' : null, title: 'Pošle súhrn každému človeku kancelárie, ktorý má dnes čo vidieť. Nočné úlohy spusti predtým.',
        onclick: async e => { if (!confirm(tr('Poslať ranný súhrn teraz všetkým ľuďom kancelárie, ktorí majú čo vidieť?'))) return; e.target.disabled = true; await api('POST', '/jobs/run', { jobs: ['digest'] }); jobsWait(); } }, 'Poslať ranný súhrn') : null,
      jobs.running ? h('span', { class: 'hint', id: 'jobs-busy' }, tx(`beží: ${(jobs.jobs.find(j => j.name === jobs.running) || {}).title || jobs.running}`)) : null));
  const jobsWait = async () => { for (let i = 0; i < 300; i++) { await new Promise(r => setTimeout(r, 1000)); if (S.view !== 'nastavenia' || S.tab.nastavenia !== 'kancelaria') return;
    const r = await api('GET', '/jobs'); if (!r.running) return vNastavenia(); } };
  if (jobs && jobs.running) jobsWait();
  const zalCard = () => !isAdmin() ? null : h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Zálohy (celý program, všetky firmy)'),
    h('p', { class: 'hint' }, 'Záloha je jeden ZIP súbor s databázou a prílohami dokladov. Program ju robí sám raz denne, keď sa údaje zmenili, a pred každou obnovou. Ručné zálohy a zálohy pred obnovou program nemaže.'),
    zal.last ? h('div', { class: 'tr' }, h('span', {}, tx(`Posledná záloha: ${when(zal.last)} (${tr(zal.last.kind_text)})`)), h('span', { class: 'tag ' + (zal.age_hours > 48 ? 'w' : 'ok') }, zal.age_hours > 48 ? tx(`pred ${Math.floor(zal.age_hours / 24)} dňami`) : 'aktuálna'))
      : h('div', { class: 'warnbox' }, 'Zatiaľ nie je žiadna záloha.'),
    zal.inside_data ? h('div', { class: 'warnbox' }, tx(`Zálohy sú v priečinku údajov (${zal.dir}). Pri strate disku alebo profilu sa stratia spolu s údajmi - nastav priečinok inde, napríklad v OneDrive alebo na inom disku.`)) : null,
    h('form', { class: 'bar', style: 'margin-top:8px', onsubmit: async e => { e.preventDefault(); await api('PUT', '/backups/config', { dir: Z.dir.value, keep: +Z.keep.value || 30 }); toast('Nastavenie záloh uložené'); vNastavenia(); } },
      h('label', { style: 'flex:1' }, 'Priečinok záloh (celá cesta)', Z.dir = h('input', { value: zal.inside_data ? '' : zal.dir, placeholder: zal.dir })),
      h('label', {}, 'Automatických ponechať', Z.keep = h('input', { value: zal.keep, style: 'width:60px' })), h('button', { class: 'sec', 'data-key': 'post' }, 'Uložiť')),
    h('div', { class: 'bar', style: 'margin:8px 0' }, h('button', { onclick: async e => { e.target.disabled = true; try { const b = await api('POST', '/backups'); toast(tx(`Záloha hotová: ${b.name} (${mb(b.size)})`)); } finally { vNastavenia(); } } }, 'Zálohovať teraz'),
      h('button', { class: 'sec', title: 'ZIP len s touto firmou: jej záznamy, prílohy a zaúčtovaný denník v tvare pre Import denníka', onclick: () => download('GET', C('/export/company.zip')) }, 'Export tejto firmy')),
    zal.items.length ? table([{ k: 'created', t: 'Záloha', f: when }, { k: 'kind_text', t: 'Druh' }, { k: 'companies', t: 'Firmy', num: 1, f: b => String(b.companies ?? '') }, { k: 'documents', t: 'Doklady', num: 1, f: b => String(b.documents ?? '') }, { k: 'size', t: 'Veľkosť', num: 1, f: b => mb(b.size) },
      { k: 'x', t: '', f: b => b.damaged ? h('span', { class: 'tag w' }, 'poškodená') : h('span', {}, h('span', { class: 'link', onclick: () => download('GET', `/backups/${b.name}`) }, 'stiahnuť'), ' · ', h('span', { class: 'link', onclick: () => restore(b) }, 'obnoviť')) }], zal.items.slice(0, 8)) : null,
    zal.items.length > 8 ? h('p', { class: 'hint' }, tx(`Zobrazených je posledných 8 z ${zal.items.length} záloh; všetky sú v priečinku záloh.`)) : null);
  const B = {}, nextBank = () => { for (let i = banks.length ? 1 : 0; ; i++) { const a = i ? `221.${i}` : '221'; if (a !== (prov || {}).paypal && !banks.some(b => b.account === a)) return a; } };
  const bankCard = () => h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Bankové účty'),
    h('p', { class: 'hint' }, 'Každý bankový účet má vlastný účet hlavnej knihy (221 alebo analytiku 221.1, 221.2). Výpis camt.053 sa zaúčtuje na účet podľa svojho IBAN-u; výpis z IBAN-u, ktorý tu nie je, sa odmietne. Stavy z výpisu sa porovnajú so zostatkom toho účtu. Devízový účet má menu inú ako EUR: pohyby sa prepočítajú kurzom ECB z predchádzajúceho dňa a zostatok sa preceňuje pri závierke. Pri vystavenej faktúre sa dá vybrať, ktorý eurový účet sa na nej uvedie.'),
    table([{ k: 'iban', t: 'IBAN', cls: 'acct', f: r => r.iban.replace(/(.{4})/g, '$1 ').trim() }, { k: 'account', t: 'Účet', cls: 'acct' }, { k: 'currency', t: 'Mena', f: r => r.currency || 'EUR' }, { k: 'name', t: 'Názov', f: r => r.name || '' },
      { k: 'pw', t: 'Heslo k výpisom', f: r => !canPost() ? (r.has_statement_password ? h('span', { class: 'hint' }, 'nastavené') : '') : h('span', { class: 'link', 'data-pw': r.iban, title: 'Heslo, ktorým banka chráni PDF výpisy posielané e-mailom. Program ním výpis otvorí; uložené je čitateľne a vidí ho len ten, kto smie účtovať.',
        onclick: () => { B.iban.value = r.iban; B.acct.value = r.account; B.cur.value = r.currency || 'EUR'; B.name.value = r.name || ''; B.pw.value = r.statement_password || ''; B.pwOn = true; B.pw.focus(); B.pw.select(); } }, r.statement_password ? 'nastavené - zmeniť' : 'nastaviť') },
      { k: 'x', t: '', f: r => r.id ? h('span', { class: 'link', title: 'Odobrať bankový účet', onclick: async () => { if (!confirm(tx(`Odobrať bankový účet ${r.iban}? Zaúčtované riadky na účte ${r.account} ostanú.`))) return; await api('DELETE', C('/bank-accounts/' + r.id), undefined, false, { seen: seenOf(r, ['iban', 'account', 'currency', 'name']), reload: reSet }); vNastavenia(); } }, '×') : h('span', { class: 'hint' }, 'z IBAN-u firmy') }], banks),
    prov ? h('div', { class: 'bar', style: 'margin-top:8px', id: 'pp-set' }, h('b', {}, 'PayPal'), h('select', { onchange: async e => { const [mode, account] = e.target.value.split('|'); const r = await api('PUT', C('/paypal'), { mode, account }); toast(r.paypal === '315' ? 'PayPal sa vedie ako brána na 315.110' : tx(`PayPal sa vedie ako vlastný účet ${r.paypal}`)); await loadLookups(); vNastavenia(); } },
      prov.paypal ? null : h('option', { value: '', selected: true, disabled: true }, 'nerozhodnuté (ako brána 315.110)'), h('option', { value: 'gateway|', selected: prov.paypal === '315' }, 'len brána - 315.110'),
      h('option', { value: `account|${(prov.paypal || '').startsWith('221.') ? prov.paypal : prov.paypal_suggest}`, selected: (prov.paypal || '').startsWith('221.') }, tx(`vlastný účet, firma z neho aj platí - ${(prov.paypal || '').startsWith('221.') ? prov.paypal : prov.paypal_suggest}`))),
      h('span', { class: 'hint' }, 'Vlastný účet: prevody medzi bankou a PayPalom idú cez 261.')) : null,
    h('form', { class: 'bar', style: 'margin-top:8px', onsubmit: async e => { e.preventDefault(); const ib = B.iban.value.replace(/\s/g, '').toUpperCase(); await api('POST', C('/bank-accounts'), { iban: B.iban.value, account: B.acct.value, name: B.name.value, currency: B.cur.value, ...(B.pwOn ? { statement_password: B.pw.value } : {}) }, false, { seen: seenOf(banks.find(b => b.id && b.iban === ib), ['account', 'currency', 'name']), reload: reSet }); toast('Bankový účet uložený'); await loadLookups(); vNastavenia(); } },
      B.iban = h('input', { placeholder: 'IBAN', style: 'width:230px' }), B.acct = h('input', { value: nextBank(), title: 'Účet hlavnej knihy', style: 'width:70px' }), B.cur = h('input', { value: 'EUR', title: 'Mena účtu (devízový účet: USD, CZK...)', style: 'width:52px' }), B.name = h('input', { placeholder: 'názov (banka, mena)', style: 'width:150px' }),
      B.pw = h('input', { id: 'bankpw', placeholder: 'heslo k PDF výpisom', title: 'Nepovinné: heslo, ktorým banka chráni PDF výpisy posielané e-mailom', autocomplete: 'off', style: 'width:150px', oninput: () => { B.pwOn = true; } }), h('button', { 'data-key': 'post' }, 'Uložiť účet')));
  const K = {}, desks = S.L.cash_desks || [];
  const deskCard = () => h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Pokladnice'),
    h('p', { class: 'hint' }, 'Účet 211 v eurách je hlavná pokladnica. Ďalšia pokladnica má vlastnú analytiku (211.1); valutová pokladnica má menu inú ako EUR - pohyby sa prepočítajú kurzom ECB z predchádzajúceho dňa a zostatok sa preceňuje pri závierke. Pokladničná kniha je v Hlavnej knihe.'),
    table([{ k: 'account', t: 'Účet', cls: 'acct' }, { k: 'currency', t: 'Mena', f: r => r.currency || 'EUR' }, { k: 'name', t: 'Názov', f: r => r.name || '' },
      { k: 'x', t: '', f: r => r.id ? h('span', { class: 'link', title: 'Odobrať pokladnicu', onclick: async () => { if (!confirm(tx(`Odobrať pokladnicu ${r.account}? Zaúčtované riadky na účte ostanú.`))) return; await api('DELETE', C('/cash-desks/' + r.id), undefined, false, { seen: seenOf(r, ['account', 'currency', 'name']), reload: reSet }); await loadLookups(); vNastavenia(); } }, '×') : '' }], desks),
    h('form', { class: 'bar', style: 'margin-top:8px', onsubmit: async e => { e.preventDefault(); const ka = K.acct.value.trim().replace(/\.0*$/, ''); await api('POST', C('/cash-desks'), { account: K.acct.value, currency: K.cur.value, name: K.name.value }, false, { seen: seenOf(desks.find(d => d.id && d.account === ka), ['currency', 'name']), reload: reSet }); toast('Pokladnica uložená'); await loadLookups(); vNastavenia(); } },
      K.acct = h('input', { value: `211.${desks.length}`, title: 'Účet hlavnej knihy', style: 'width:70px' }), K.cur = h('input', { value: 'EUR', title: 'Mena pokladnice (valutová pokladnica: USD, CZK...)', style: 'width:52px' }), K.name = h('input', { placeholder: 'názov (prevádzka, mena)', style: 'width:170px' }), h('button', { 'data-key': 'post' }, 'Pridať pokladnicu')));
  // počiatočné stavy z predvahy iného programu: kontrola nanečisto, potom zápis (app/opening.py)
  const op = on('obdobie') && canPost() ? await api('GET', C('/opening')) : null;
  const openingCard = o => { if (!o || (o.earlier_entries && !o.prior)) return null; const yr = o.year, OP = {}, box = h('div');
    if (o.ps || o.prior) return h('div', { class: 'card', id: 'opening' }, h('h3', { style: 'margin-top:0' }, tx(`Počiatočné stavy ${yr}`)),
      h('p', { style: 'margin:0' }, o.ps ? h('span', { class: 'link', onclick: () => openDoc(o.ps.id) }, tx(`Zaúčtované dokladom ${o.ps.number}`)) : 'Doklad počiatočných stavov v programe nie je.', ' ',
        o.prior ? [tx(`Výkazy majú stĺpec minulého obdobia z predvahy (${o.prior} účtov). `), h('span', { class: 'link', onclick: async () => { if (!confirm(tx(`Zmazať stĺpec minulého obdobia ${yr - 1}? Doklady počiatočných stavov ostanú, mažú sa v Dokladoch.`))) return; await api('DELETE', C('/opening/prior')); vNastavenia(); } }, 'Zmazať stĺpec')] : 'Stĺpec minulého obdobia vo výkazoch chýba: vznikne z predvahy, keď sa doklad počiatočných stavov zmaže a predvaha sa načíta tu.'));
    const send = (raw, dry) => api('POST', C(`/opening?dry=${dry}`), raw, true);
    const show = (raw, r) => { box.innerHTML = '';
      box.append(h('div', { class: 'kpi', style: 'margin:8px 0' }, h('div', {}, h('b', {}, String(r.accounts)), h('span', {}, 'súvahových účtov')), h('div', {}, h('b', {}, fmt(r.assets)), h('span', {}, 'strana MD spolu')), h('div', {}, h('b', {}, fmt(r.result)), h('span', {}, tx(`výsledok ${yr - 1}, pôjde na 431`)))));
      if (r.error_count) box.append(h('div', { class: 'warnbox' }, tx(`Predvaha má chyby (${r.error_count}) - nič sa nezapíše, kým sa neopravia:`), h('ul', { style: 'margin:4px 0 0 18px;padding:0' }, r.errors.map(x => h('li', {}, tx(x))))));
      (r.warnings || []).forEach(w => box.append(h('div', { class: 'warnbox' }, tx(w))));
      box.append(h('details', {}, h('summary', {}, 'Načítané účty'), table([{ k: 'account', t: 'Účet', cls: 'acct' }, { k: 'amount', t: 'Zostatok (mínus = Dal)', num: 1 }, { k: 'partner', t: 'Partner', f: x => document.createTextNode(x.partner || '') }, { k: 'vs', t: 'VS', f: x => x.vs || '' }], r.rows)));
      if (!r.error_count) box.append(h('div', { class: 'bar', style: 'margin-top:8px' }, h('button', { id: 'op-post', onclick: async e => { e.target.disabled = true; try { await send(raw, 0); } catch (x) { e.target.disabled = false; return; } toast(tx(`Počiatočné stavy ${yr} zaúčtované`)); await loadLookups(); nav(); vNastavenia(); } }, 'Zaúčtovať počiatočné stavy'), h('span', { class: 'hint' }, 'Kontrola nič nezapísala.'))); };
    const check = async raw => { try { show(raw, await send(raw, 1)); } catch (e) { } };
    return h('div', { class: 'card', id: 'opening' }, h('h3', { style: 'margin-top:0' }, tx(`Počiatočné stavy ${yr} z predvahy ${yr - 1}`)),
      h('p', { class: 'hint' }, tx(`Ak firma účtovala ${yr - 1} v inom programe, vyexportuj z neho obratovú predvahu (hlavnú knihu) k 31.12.${yr - 1} pred uzavretím kníh, s účtami nákladov a výnosov. Zo súboru vzniknú počiatočné stavy aj stĺpec minulého obdobia vo výkazoch. Firma, ktorá vznikla v roku ${yr}, počiatočné stavy nemá.`)),
      h('p', { class: 'hint' }, 'Stĺpce: účet, názov, konečný stav MD, konečný stav DAL (alebo jeden zostatok, mínus = Dal). Pri neuhradených faktúrach na 311 a 321 pridaj partner, ico, vs, splatnost a každú faktúru daj na vlastný riadok. Súbor CSV alebo XLSX, alebo tabuľku skopíruj z Excelu sem:'),
      h('div', { class: 'bar' }, h('input', { type: 'file', id: 'op-file', accept: '.csv,.xlsx,.txt', onchange: async e => { const f = e.target.files[0]; if (f) await check(await f.arrayBuffer()); e.target.value = ''; } })),
      OP.t = h('textarea', { id: 'op-text', rows: 5, style: 'width:100%;margin-top:8px;font-family:monospace', placeholder: '221;Bankový účet;12500,00;0\n411;Základné imanie;0;5000,00' }),
      h('div', { class: 'bar', style: 'margin-top:8px' }, h('button', { class: 'sec', id: 'op-check', onclick: () => { if (!OP.t.value.trim()) return OP.t.focus(); check(new TextEncoder().encode(OP.t.value).buffer); } }, 'Skontrolovať')), box); };
  // import denníka: najprv kontrola nanečisto (nič sa nezapíše), až potom import
  const impBox = h('div');
  const impSend = async (file, dry) => api('POST', C(`/import/journal-csv?filename=${encodeURIComponent(file.name)}${dry ? '&dry=1' : ''}`), await file.arrayBuffer(), true);
  const impShow = (file, r) => {
    impBox.innerHTML = '';
    impBox.append(h('div', { class: 'kpi', style: 'margin:8px 0' }, h('div', {}, h('b', {}, String(r.rows)), h('span', {}, 'riadkov')), h('div', {}, h('b', {}, String(r.documents)), h('span', {}, 'dokladov')),
      r.kinds ? h('div', {}, h('b', {}, Object.entries(r.kinds).map(([k, n]) => `${k} ${n}`).join(', ')), h('span', {}, 'druhy dokladov')) : null, r.saldo ? h('div', {}, h('b', {}, String(r.saldo.items)), h('span', {}, 'riadkov saldokonta')) : null));
    if (r.error_count) impBox.append(h('div', { class: 'warnbox' }, tx(`Súbor má chyby (${r.error_count}) - nič sa nenaimportuje, kým sa neopravia:`), h('ul', { style: 'margin:4px 0 0 18px;padding:0' }, r.errors.map(x => h('li', {}, tx(x))))));
    (r.warnings || []).forEach(w => impBox.append(h('div', { class: 'warnbox' }, tx(w))));
    if (r.new_partner_count) impBox.append(h('p', { class: 'hint' }, tx(`Import založí nových partnerov (${r.new_partner_count}): `) + r.new_partners.join(', ') + (r.new_partner_count > r.new_partners.length ? ', ...' : '')));
    if (r.totals) impBox.append(h('details', {}, h('summary', {}, 'Obraty účtov v súbore - na porovnanie s predvahou z pôvodného softvéru'),
      table([{ k: 'account', t: 'Účet', cls: 'acct' }, { k: 'md', t: 'MD', num: 1 }, { k: 'd', t: 'D', num: 1 }], r.totals)));
    if (!r.error_count && !r.already) impBox.append(h('div', { class: 'bar', style: 'margin-top:8px' }, h('button', { onclick: async e => { e.target.disabled = true; try { const x = await impSend(file, false); toast(`Naimportované: ${x.entries} riadkov, ${x.documents} dokladov`); impBox.innerHTML = ''; await loadLookups(); nav(); } catch (err) { e.target.disabled = false; } } }, tx(`Importovať ${r.rows} riadkov`)),
      h('span', { class: 'hint' }, 'Kontrola nič nezapísala.')));
  };
  let LK;
  const ip = on('integracie') ? await api('GET', C('/ipostar')) : {}, IP = {};
  const postarCard = () => h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'iPoštár - digitálny poštár'),
    h('p', { class: 'hint' }, 'Vystavené faktúry odchádzajú odberateľom cez sieť Peppol a doručené faktúry sa preberajú do schránky. Kľúč (začína ipk_) si firma vygeneruje v zákazníckej zóne iPoštár; program ho uloží a už ho neukáže.'),
    ip.configured ? h('p', { style: 'margin:8px 0' }, 'Prepojené', ip.account ? [': ', h('b', {}, ip.account)] : '', ' ', h('span', { class: 'tag ' + (ip.sandbox ? 'w' : 'ok') }, ip.sandbox ? 'skúšobný účet - nič neodchádza do siete' : 'ostrý účet'),
      h('span', { class: 'hint' }, tx(` kľúč ${ip.key_hint}`) + (ip.last_pull ? tx(', naposledy prevzaté ') + ip.last_pull.replace('T', ' ') : ''))) : null,
    h('div', { class: 'bar', style: 'margin-top:8px' }, IP.key = h('input', { type: 'password', autocomplete: 'off', placeholder: ip.configured ? 'nový kľúč (prázdne = ostáva)' : 'API kľúč ipk_...', style: 'width:260px' }),
      h('button', { 'data-key': 'post', onclick: async () => { const r = await api('PUT', C('/ipostar'), { api_key: IP.key.value }); toast(tx(`Spojenie s iPoštár funguje${r.account ? ': ' + r.account : ''}`)); vNastavenia(); } }, 'Uložiť a overiť spojenie'),
      ip.configured ? h('button', { class: 'danger', onclick: async () => { if (!confirm('Zrušiť prepojenie na iPoštár? Prevzaté doklady a stavy odoslaných faktúr v programe ostanú.')) return; await api('DELETE', C('/ipostar')); toast('Prepojenie zrušené'); vNastavenia(); } }, 'Zrušiť prepojenie') : null));
  const bill = on('integracie') ? await api('GET', C('/billing')) : [], BL = {};
  const BHINT = { superfaktura: 'Klient nájde kľúč v SuperFaktúre: Nástroje - API. Prevezmú sa vystavené faktúry a dobropisy aj s PDF.', kros: 'Klient vytvorí token v KROS Fakturácii: Nastavenia firmy - API prepojenia. Prevezmú sa vystavené faktúry a dobropisy.', doklado: 'Klient vytvorí kľúč v Doklade: Prehľad účtu - API prepojenia. Prevezme sa pôvodný súbor. Doklado odpočíta klientovi jednotku za každý prečítaný doklad.' };
  const billCard = () => h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Fakturačný program klienta'),
    h('p', { class: 'hint' }, 'Faktúry, ktoré klient vystavuje inde, si program preberie sám do schránky. V programe klienta nič nemení a nič neschvaľuje.'),
    bill.map(b => { const f = BL[b.provider] = {}; return h('details', { open: b.configured, style: 'margin-top:8px' }, h('summary', {}, h('b', {}, b.name), ' ', b.configured ? h('span', { class: 'tag ok' }, 'prepojené') : null, b.configured && b.account ? h('span', { class: 'hint' }, ' ' + b.account + (b.last_pull ? tx(', naposledy prevzaté ') + b.last_pull.replace('T', ' ') : '')) : null),
      h('p', { class: 'hint', style: 'margin:6px 0' }, BHINT[b.provider]),
      h('div', { class: 'bar' }, b.provider === 'superfaktura' ? f.login = h('input', { value: b.login || '', placeholder: 'e-mail používateľa', style: 'width:190px' }) : null,
        f.key = h('input', { type: 'password', autocomplete: 'off', placeholder: b.configured ? 'nový kľúč (prázdne = ostáva)' : 'API kľúč', style: 'width:220px' }),
        b.provider === 'kros' ? null : h('label', {}, f.rec = h('input', { type: 'checkbox', checked: b.received }), ' ', 'aj prijaté doklady'),
        h('button', { class: 'sec', onclick: async () => { const r = await api('PUT', C('/billing/' + b.provider), { login: f.login && f.login.value, api_key: f.key.value, received: !!(f.rec && f.rec.checked) }); toast(tx(`${r.name}: spojenie funguje (${r.account})`)); vNastavenia(); } }, 'Uložiť a overiť spojenie'),
        b.configured ? h('button', { class: 'danger', onclick: async () => { if (!confirm(tx(`Zrušiť prepojenie na ${b.name}? Prevzaté doklady v programe ostanú.`))) return; await api('DELETE', C('/billing/' + b.provider)); toast('Prepojenie zrušené'); vNastavenia(); } }, 'Zrušiť prepojenie') : null)); }));
  const O = {}, oc = S.odooPick && S.odooPick.cid === S.cid ? S.odooPick.rows : null;
  const odooSave = async pick => {
    const r = await api('PUT', C('/odoo'), { url: O.url.value, db: O.db.value, api_key: O.key.value, odoo_company_id: pick || null });
    S.odooPick = r.matched ? null : { cid: S.cid, rows: r.companies };
    toast(r.matched ? tx(`Spojenie s Odoo funguje, firma: ${r.odoo_company}`) : 'Spojenie s Odoo funguje, vyber firmu v Odoo'); vNastavenia();
  };
  // Čítanie dokladov modelom: stroj nastavuje správca pre celý program, povolenie je pri každej firme zvlášť; pod tým záznam o odoslaniach
  const aiCard = () => { const e = aiS.engine, A = {}, admin = isAdmin(), z2 = n => String(n).padStart(2, '0');
    const localTime = x => { const d = new Date(String(x).replace(' ', 'T') + 'Z'); return isNaN(d) ? x : `${z2(d.getDate())}.${z2(d.getMonth() + 1)}. ${z2(d.getHours())}:${z2(d.getMinutes())}`; };
    const saveAi = async () => { await api('PUT', '/ai', { engine: A.engine.value, model: A.model.value, url: A.url.value, price_in: A.pin.value, price_out: A.pout.value, auto: A.auto.checked }); toast('Nastavenie čítania uložené'); vNastavenia(); };
    const state = e.engine === 'off' ? 'Model je vypnutý: doklady číta len program z textu PDF a nič neopúšťa počítač.' : e.ready
      ? (e.leaves ? tx(`Stroj je pripravený: ${e.model || e.engine}. Súbory dokladov firiem, ktoré to majú povolené, sa posielajú poskytovateľovi modelu.`) : tx(`Stroj je pripravený: ${e.model || e.engine}. Beží na tomto počítači alebo v miestnej sieti, doklady neopúšťajú kanceláriu.`))
      : tx('Stroj nie je pripravený: ') + tr(e.why || '');
    return h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Čítanie dokladov (PDF, skeny, fotky)'),
      h('p', { class: 'hint' }, 'Nahratý doklad sa prečíta, vyplní sa jeho hlavička a navrhne predkontácia; doklad, ktorý firme nepatrí alebo sa neúčtuje (zmluva, objednávka, faktúra na inú osobu), ostane v schránke s dôvodom. Bez modelu číta program len PDF s textovou vrstvou. Model dostane súbor dokladu, názov a identifikačné čísla firmy a pri návrhu predkontácie účtovú osnovu, kódy DPH a posledné účtovania toho istého partnera. Nedostane denník, zostatky, mzdy ani údaje iných firiem. Nič sa neúčtuje samo: výsledkom je vždy návrh.'),
      h('div', { class: e.engine !== 'off' && !e.ready ? 'warnbox' : 'note' }, state),
      h('label', { style: 'display:block;margin:8px 0' }, h('input', { type: 'checkbox', checked: aiS.ai_read, disabled: !canPost(), onchange: async x => { await api('PATCH', C(''), { ai_read: x.target.checked ? 1 : 0 }); await loadLookups(); toast(x.target.checked ? 'Čítanie modelom je pri tejto firme povolené' : 'Čítanie modelom je pri tejto firme vypnuté'); vNastavenia(); } }),
        tx(` Doklady firmy ${S.L.company.name} smie čítať model`)),
      admin ? h('details', { open: e.engine !== 'off' && !e.ready, onkeydown: x => { if (x.key === 'Enter' && x.ctrlKey) { x.preventDefault(); saveAi(); } } }, h('summary', { style: 'cursor:pointer;color:var(--acc)' }, 'Stroj a model (platí pre celý program)'),
        h('form', { class: 'f', style: 'margin-top:8px', onsubmit: x => x.preventDefault() },
          h('label', { class: 'w-l' }, 'Stroj', A.engine = h('select', {}, Object.entries(e.engines).map(([k, t]) => h('option', { value: k, selected: e.engine === k }, t)))),
          h('label', {}, 'Model', A.model = h('input', { value: e.model || '', placeholder: 'názov modelu' })),
          h('label', { class: 'w-l' }, 'Adresa rozhrania', A.url = h('input', { value: e.url || '', placeholder: e.url_effective || 'predvolená' })),
          h('label', { title: 'Na odhad nákladov v zázname nižšie' }, 'Cena vstupu / mil. tokenov', A.pin = h('input', { value: e.price_in ?? '', style: 'text-align:right' })),
          h('label', {}, 'Cena výstupu / mil. tokenov', A.pout = h('input', { value: e.price_out ?? '', style: 'text-align:right' })),
          h('label', { class: 'chk' }, A.auto = h('input', { type: 'checkbox', checked: e.auto !== false }), 'Čítať hneď po nahratí')),
        h('p', { class: 'hint' }, tx('Kľúč k modelu sa do programu nezadáva ani neukladá: nastav ho v systéme ako premennú prostredia DENNIK_AI_KEY a spusti program znova. Kľúč je teraz: ') + (e.key_present ? tx('nastavený') : tx('nenastavený')) + '.'),
        h('div', { class: 'bar' }, h('button', { 'data-key': 'post', onclick: saveAi }, 'Uložiť nastavenie čítania'),
          e.engine === 'off' ? null : h('button', { class: 'sec', title: 'Pošle modelu krátku otázku bez údajov firiem a ukáže, či kľúč, názov modelu a adresa fungujú', onclick: async x => { x.target.disabled = true;
            try { const r = await api('POST', '/ai/test'); toast(tx(`Spojenie funguje: ${r.model}, ${r.tokens_in + r.tokens_out} tokenov, ${r.ms} ms`)); } catch (er) { } x.target.disabled = false; } }, 'Vyskúšať spojenie'))) : null,
      aiS.rows.length ? h('details', { style: 'margin-top:8px' }, h('summary', { style: 'cursor:pointer;color:var(--acc)' }, tx(`Čo bolo odoslané modelu: ${aiS.total.calls} úspešných volaní, ${aiS.total.tokens_in + aiS.total.tokens_out} tokenov`) + (aiS.total.cost != null ? tx(`, odhad nákladov ${String(aiS.total.cost).replace('.', ',')}`) : '')),
        table([{ k: 'at', t: 'Kedy', cls: 'nw', f: r => localTime(r.at) }, { k: 'doc', t: 'Doklad', cls: 'nw' }, { k: 'purpose', t: 'Účel', f: r => ({ read: 'čítanie', propose: 'predkontácia' }[r.purpose] || r.purpose) },
          { k: 'model', t: 'Model', f: r => document.createTextNode(r.model || r.engine) }, { k: 'sent', t: 'Odoslané', f: r => document.createTextNode([...(r.sent.files || []).map(f => `${f.name} (${Math.round(f.bytes / 1024)} kB)`), tx(`text ${r.sent.text_chars} znakov`)].join(', ')) },
          { k: 'tokens', t: 'Tokeny', num: 1, f: r => r.tokens_in + r.tokens_out || '' }, { k: 'ok', t: 'Výsledok', f: r => r.ok ? 'v poriadku' : h('span', { class: 'tag bad', title: r.error || '' }, 'chyba') }, { k: 'actor', t: 'Kto', f: r => document.createTextNode(r.actor || '') }], aiS.rows.slice(0, 50))) : null); };
  const odooCard = () => h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Odoo - e-faktúry cez Peppol'),
    h('p', { class: 'hint' }, 'Odoo 19 s modulom Peppol robí prístupový bod firmy v sieti Peppol. Program si z neho preberá pôvodné XML doručených faktúr (Doklady - Prevziať z Odoo) a v Odoo nič nemení. API kľúč sa vytvára v Odoo v predvoľbách používateľa; uloží sa len v databáze programu v tomto počítači a späť sa nezobrazuje.'),
    h('form', { class: 'f', onsubmit: e => e.preventDefault() }, h('label', {}, 'Adresa Odoo', O.url = h('input', { value: od.url || 'http://localhost:8069' })), h('label', {}, 'Databáza', O.db = h('input', { value: od.db || '' })),
      h('label', {}, 'API kľúč', O.key = h('input', { type: 'password', autocomplete: 'off', placeholder: od.has_key ? 'uložený - prázdne pole ho ponechá' : 'vlož kľúč z Odoo' }))),
    od.configured ? h('p', { style: 'margin:8px 0 0' }, od.odoo_company ? h('span', {}, 'Firma v Odoo: ', h('b', {}, od.odoo_company), ' - Peppol: ', h('span', { class: 'tag ' + (od.peppol_state === 'receiver' ? 'ok' : 'w') }, od.peppol_state_text || 'nezistené'), od.last_pull ? tx(' - naposledy prevzaté ') + od.last_pull.replace('T', ' ') : '')
      : h('span', { class: 'warnbox' }, 'Firma v Odoo zatiaľ nie je vybraná - podľa DIČ ani IČ DPH sa nenašla jednoznačne.')) : null,
    oc ? h('div', { class: 'bar', style: 'margin-top:8px' }, h('label', {}, 'Firma v Odoo', O.pick = h('select', {}, oc.map(r => h('option', { value: r.id }, `${r.name}${r.peppol_endpoint ? ' (' + r.peppol_endpoint + ')' : ''}`)))), h('button', { 'data-key': 'post', onclick: () => odooSave(+O.pick.value) }, 'Vybrať firmu')) : null,
    h('div', { class: 'bar', style: 'margin-top:8px' }, h('button', { 'data-key': 'post', onclick: () => odooSave() }, 'Uložiť a overiť spojenie'),
      od.configured ? h('button', { class: 'danger', onclick: async () => { if (!confirm('Zrušiť prepojenie na Odoo? Prevzaté doklady v programe ostanú.')) return; await api('DELETE', C('/odoo')); S.odooPick = null; toast('Prepojenie zrušené'); vNastavenia(); } }, 'Zrušiť prepojenie') : null));
  const c = S.L.company, F = {};
  const fi = (k, t, cls, extra = {}) => h('label', { class: cls || '' }, t, F[k] = h('input', { value: c[k] ?? '', ...extra }));
  const fsel = (k, t, opts, cls) => { const cur = String(c[k] ?? ''); if (cur && !opts.some(o => o[0] === cur)) opts = [...opts, [cur, cur]];
    return h('label', { class: cls || '' }, t, F[k] = h('select', {}, opts.map(([v, l]) => h('option', { value: v, selected: cur === v }, l)))); };
  const fset = (title, ...kids) => h('fieldset', {}, h('legend', {}, title), kids);
  const kn = h('input', { placeholder: 'názov integrácie' }), kr = h('select', {}, h('option', { value: 'draft' }, 'draft - len vkladá a navrhuje'), h('option', { value: 'full' }, 'full - smie účtovať'));
  const N = {};
  const saveFirma = async () => { if (F.founded.value.trim() && !F.founded.iso) { F.founded.focus(); return toast('Neplatný dátum - zadaj DD.MM.RRRR', true); } const d = {}; for (const k in F) d[k] = k === 'vat_payer' ? (F[k].checked ? 1 : 0) : k === 'founded' ? F[k].iso || null : k === 'due_days' ? +F[k].value : F[k].value;
    const typed = (d.office || '').trim().replace(/\s+/g, ' ');
    const r = await api('PATCH', C(''), d, false, { ver: c.ver, reload: async () => { await loadLookups(); vNastavenia(); } });
    toast(typed && r && r.office && r.office !== typed ? tx(`Uložené. Kancelária je zapísaná ako ${r.office} - v tomto tvare ju už majú iné firmy.`) : 'Uložené'); await boot().catch(e => { if (!$('#fatal')) fatal(tx('Aplikácia sa nespustila: ') + (e && e.message || e)); }); };
  const nTax = (S.L.tax_accounts || []).filter(a => a.iban).length;
  // hodnota parametra: skrátená, po kliknutí celá a čitateľne rozpísaná
  const pval = r => { const short = r.value.length > 70 ? r.value.slice(0, 70) + '…' : r.value; if (short === r.value) return short;
    const el = h('span', { class: 'link', title: 'Zobraziť celú hodnotu', onclick: () => { let full = r.value; try { full = JSON.stringify(JSON.parse(r.value), null, 1); } catch (e) { } el.replaceWith(h('pre', { style: 'margin:0;max-height:260px;overflow:auto' }, document.createTextNode(full))); } }, document.createTextNode(short)); return el; };
  const AF = S.auditF = S.auditF || { who: '', obj: '' }, p2 = n => String(n).padStart(2, '0');
  // čas zmeny: databáza ho drží v UTC, zobrazuje sa v čase počítača
  const ats = x => { const d = x ? new Date(String(x).replace(' ', 'T') + 'Z') : null; return !d || isNaN(d) ? (x || '') : `${p2(d.getDate())}.${p2(d.getMonth() + 1)}.${d.getFullYear()} ${p2(d.getHours())}:${p2(d.getMinutes())}`; };
  const BODY = {
    firma: () => [h('div', { class: 'card' },
      h('form', { class: 'f', onsubmit: e => e.preventDefault() },
        fset('Identifikácia', fi('name', 'Názov', 'w2'), fi('ico', 'IČO', 'w-s'), fi('dic', 'DIČ', 'w-s'), fi('ic_dph', 'IČ DPH', 'w-s'), fi('legal_code', 'Kód právnej formy (112 = s. r. o.)'), h('label', { title: 'V roku vzniku sa ním začína prvé účtovné a zdaňovacie obdobie' }, 'Deň vzniku', F.founded = dateIn(c.founded)), fi('nace', 'SK NACE (napr. 62.02.0)'), fi('nace_text', 'Hlavná činnosť (text k SK NACE)', 'w-l'), fi('reg_text', 'Zápis v registri (text na faktúru)', 'w-full')),
        fset('Sídlo a kontakt', fi('street', 'Ulica', 'w-l'), fi('street_no', 'Číslo', 'w-xs'), fi('zip', 'PSČ', 'w-xs'), fi('city', 'Obec'), fi('phone', 'Telefón'), fi('email', 'E-mail', 'w-l'), fi('signer', 'Oprávnená osoba'),
          fi('office', 'Účtovná kancelária', '', { id: 'f-office', list: 'dl-office', disabled: loginMode && !isAdmin(), title: loginMode && !isAdmin() ? 'Účtovnú kanceláriu firmy mení len správca.' : OFFICE_TITLE }), officeList()),
        fset('Dane', h('label', { class: 'chk' }, F.vat_payer = h('input', { type: 'checkbox', checked: !!c.vat_payer }), 'Platiteľ DPH'), fsel('vat_period', 'Obdobie DPH', [['M', 'mesiac'], ['Q', 'štvrťrok']], 'w-s'), fi('du', 'Daňový úrad'),
          fi('oud', 'OÚD - základné číslo osobného účtu daňovníka (10 číslic)', 'w-l')),
        fset('Banka, fakturácia, závierka', fi('iban', 'IBAN firmy', 'w-l'), fi('bic', 'BIC (prázdne = podľa kódu banky)'), fi('due_days', 'Splatnosť faktúr (dni)', 'w-s'), fi('peppol_id', 'Peppol ID (schéma:hodnota)'),
          fsel('uz_form', 'Výkazy závierky', [['MUJ', 'mikro (Úč MÚJ)'], ['POD', 'Úč POD']]), fsel('uz_size', 'Veľkosť pri Úč POD', [['mala', 'malá'], ['velka', 'veľká']], 'w-s'))),
      h('div', { class: 'bar foot' }, h('button', { 'data-key': 'post', onclick: saveFirma }, 'Uložiť'), h('span', { class: 'hint' }, 'Účtovný rok a zámok sú na karte Obdobie a číslovanie, ďalšie bankové účty na karte Banka a pokladnice.')),
      h('details', { style: 'margin-top:12px' }, h('summary', { style: 'cursor:pointer' }, tx(`Účty správcu dane (${nTax})`)), h('p', { class: 'hint' }, 'Jeden OÚD, účet podľa druhu dane: predčíslie-OÚD/8180. IBAN-y sa skladajú samy a používajú sa v príkazoch na úhradu a QR kódoch.'),
        (S.L.tax_accounts || []).some(a => a.iban) ? table([{ k: 'name', t: 'Daň' }, { k: 'account', t: 'Číslo účtu' }, { k: 'iban', t: 'IBAN', f: a => h('span', { class: 'link', title: 'Kopírovať', onclick: () => navigator.clipboard.writeText(a.iban).then(() => toast('IBAN skopírovaný')) }, a.iban.replace(/(.{4})/g, '$1 ').trim()) }], S.L.tax_accounts)
            : h('div', { class: 'warnbox' }, 'Vyplň OÚD vo firemných údajoch - bez neho sa nedá vyrobiť príkaz na úhradu dane ani QR kód.'))), deleteCard()],
    banka: () => h('div', { class: 'grid2' }, h('div', {}, bankCard()), h('div', {}, deskCard())),
    obdobie: () => [openingCard(op), h('div', { class: 'grid2' },
      h('div', {}, h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Účtovný rok'),
        h('div', { class: 'bar' }, h('label', {}, ownYear() ? 'tvoj pracovný rok' : 'rok, v ktorom sa účtuje', h('select', { disabled: !canPost() && !ownYear(), onchange: async e => { await setYear(+e.target.value); } }, [c.year - 1, c.year, c.year + 1].map(y => h('option', { value: y, selected: y === c.year }, y)))),
          h('span', { class: 'hint' }, 'To isté prepnutie je stále vpravo hore v hlavičke.')),
        !ownYear() ? null : h('div', { class: 'bar', style: 'margin-top:8px' }, h('label', {}, 'rok firmy', h('select', { id: 'firm-year', disabled: !canPost(), onchange: async e => { await api('PATCH', C(''), { year: +e.target.value }); toast('Uložené'); await loadLookups(); nav(); vNastavenia(); } },
            [...new Set([c.company_year - 1, c.company_year, c.company_year + 1, c.year])].sort().map(y => h('option', { value: y, selected: y === c.company_year }, y)))),
          h('span', { class: 'hint' }, 'Pre kľúče API, kolegu bez zvoleného roka a ako prvý rok firmy bez počiatočných stavov. Klient má vždy kalendárny rok.'))),
        h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Zámok obdobia'),
          h('p', { class: 'hint' }, 'Riadky denníka s dátumom do tohto dňa vrátane sa nedajú pridať, meniť ani mazať - po uzávierke roka 31.12., počas roka napríklad po podaní priznania DPH. Zrušenie uzávierky vyžaduje najprv odomknúť.'),
          h('div', { class: 'bar' }, h('label', {}, 'zamknuté do', LK = dateIn(c.locked_until)), h('button', { 'data-key': 'post', onclick: async () => { if (LK.value.trim() && !LK.iso) return toast('Neplatný dátum - zadaj DD.MM.RRRR', true); await api('PATCH', C(''), { locked_until: LK.iso || null }, false, { seen: { locked_until: c.locked_until || null }, reload: reSet }); toast(LK.iso ? 'Obdobie zamknuté' : 'Odomknuté'); await loadLookups(); nav(); vNastavenia(); } }, 'Uložiť'),
            c.locked_until ? h('button', { class: 'sec', onclick: async () => { await api('PATCH', C(''), { locked_until: null }, false, { seen: { locked_until: c.locked_until || null }, reload: reSet }); toast('Odomknuté'); await loadLookups(); nav(); vNastavenia(); } }, 'Odomknúť') : null))),
      h('div', {}, h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Číselné rady dokladov'),
          h('p', { class: 'hint' }, 'Vzor: RRRR rok, RR rok dvojmiestne, MM mesiac dokladu, #### poradové číslo. Napr. FVRRRR-#### dá FV2027-0001, 27#### dá 270001. Rad bez roka pokračuje cez roky. Začiatok platí, kým rad nemá žiadny doklad.'),
          table([{ k: 'kind', t: 'Druh', cls: 'acct' }, { k: 'name', t: 'Doklad' }, { k: 'pattern', t: 'Vzor', f: r => r._p = h('input', { class: 'cell', value: r.pattern, style: 'width:130px' }) },
            { k: 'start', t: 'Začať od', f: r => r._s = h('input', { class: 'cell', value: r.start, style: 'width:60px;text-align:right' }) }, { k: 'next', t: 'Ďalšie číslo', cls: 'acct' }], series),
          h('div', { class: 'bar', style: 'margin-top:8px' }, h('button', { 'data-key': 'post', onclick: async () => { const d = {}; for (const r of series) if (r._p.value.trim() !== `${r.kind}RRRR-####` || +r._s.value > 1) d[r.kind] = { pattern: r._p.value.trim(), start: +r._s.value || 1 };
            await api('PATCH', C(''), { series: d }, false, { seen: { series: c.series || null }, reload: reSet }); toast('Číselné rady uložené'); vNastavenia(); } }, 'Uložiť rady')))))],
    pravidla: () => rulesTab(ruleData, vNastavenia),
    integracie: () => [aiCard(), mailCompanyCard(mbox, vNastavenia), h('div', { class: 'grid2' }, h('div', {}, postarCard(), billCard(), odooCard()), h('div', {}, !isAdmin() ? null : h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'API kľúče a integrácie'), h('p', { class: 'hint' }, 'Dokumentácia: ', h('a', { href: '/docs', target: '_blank' }, '/docs'), '. Príjem dokladov: POST /api/v1/c/{firma}/inbox (telo = súbor). Hlavička X-API-Key.'),
          table([{ k: 'name', t: 'Názov' }, { k: 'role', t: 'Rola' }, { k: 'key_hint', t: 'Kľúč' }, { k: 'created_at', t: 'Vytvorený' }], keys),
          h('div', { class: 'bar', style: 'margin-top:8px' }, kn, kr, h('button', { 'data-key': 'post', onclick: async () => { if (!kn.value) return; const r = await api('POST', '/api-keys', { name: kn.value, role: kr.value, company_id: S.cid }); prompt('Kľúč (zobrazí sa len raz):', r.key); vNastavenia(); } }, 'Vytvoriť kľúč'))))), h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Import denníka (CSV)'),
          h('p', { class: 'hint' }, 'Povinné stĺpce: datum;suma;md;dal a doklad (spája riadky do dokladu). Voliteľné: popis, druh (PS, ID, FP, FV, BV, PD, MZ), cislo (pôvodné číslo dokladu), partner, ico, vs, splatnost, kod_dph, zd, mena, suma_mena, pripocitatelna, odpocitatelna, paragraf. Pri prevzatí firmy daj každú neuhradenú faktúru na 311, 321, 314, 324 ako vlastný doklad s partnerom, VS a splatnosťou - úhrady z banky sa s ňou potom spárujú. Doklad s riadkom na 701 sú počiatočné stavy; riadky uzávierky na 702 a 710 sa vynechajú.'),
          h('input', { type: 'file', accept: '.csv', onchange: async e => { const file = e.target.files[0]; if (!file) return; impBox.innerHTML = ''; try { impShow(file, await impSend(file, true)); } catch (err) { } e.target.value = ''; } }), impBox)],
    kancelaria: () => [h('p', { class: 'hint' }, 'Táto karta platí pre celý program, nie len pre zvolenú firmu.'), usersCard(users), jobsCard(), mailOfficeCard(post, vNastavenia), termsCard(), usageCard(), workloadCard(work, vNastavenia), h('div', { class: 'grid2' }, h('div', {}, mailCard(), !isAdmin() ? null : h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Nová firma'), h('div', { class: 'bar' }, N.name = h('input', { placeholder: 'názov' }), N.ic = h('input', { placeholder: 'IČ DPH (prázdne = neplatiteľ)' }), N.year = h('input', { value: c.year, style: 'width:70px' }),
          N.office = h('input', { id: 'nf-office', placeholder: 'účtovná kancelária', list: 'dl-office-k', title: OFFICE_TITLE }), (() => { const dl = officeList(); dl.id = 'dl-office-k'; return dl; })(),
          h('button', { 'data-key': 'post', onclick: async () => { if (!N.name.value.trim()) { N.name.focus(); return toast('Chýba názov firmy', true); } if (officeMissing(N.office)) return;
            const r = await api('POST', '/companies', { name: N.name.value, ic_dph: N.ic.value || null, vat_payer: N.ic.value ? 1 : 0, year: +N.year.value, office: N.office.value.trim() || null }); useCompany(r.id); } }, 'Založiť'), h('button', { class: 'sec', onclick: async () => { const r = await api('POST', '/demo'); useCompany(r.id); } }, 'Ďalšia demo firma')))), h('div', {}, zalCard()))],
    ciselniky: () => [h('p', { class: 'hint' }, 'Číselníky sú spoločné pre všetky firmy.'), fsCard(), h('details', { class: 'card', id: 'prov-card' }, h('summary', {}, 'Platobné brány, terminály, kuriéri a trhoviská: účty 315'), h('p', { class: 'hint' }, 'Poskytovateľ má v každej firme to isté číslo účtu. Účet vo firme vznikne, až keď sa poskytovateľ prvýkrát objaví na výpise.'),
      table([{ k: 'account', t: 'Účet', cls: 'acct' }, { k: 'name', t: 'Poskytovateľ' }, { k: 'kind', t: 'Druh' }, { k: 'used', t: 'V tejto firme', f: r => r.used ? h('span', { class: 'tag ok' }, 'používa sa') : '' }], prov.rows)), h('div', { class: 'grid2' },
      h('div', {}, h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Daňové parametre so zdrojom'),
        table([{ k: 'key', t: 'Parameter' }, { k: 'valid_from', t: 'Od', f: r => dsk(r.valid_from) }, { k: 'value', t: 'Hodnota', f: pval }, { k: 'source', t: 'Zdroj', f: r => h('a', { href: r.source, target: '_blank', title: r.note }, 'odkaz') }], params))),
      h('div', {}, h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Kódy DPH a riadky priznania'),
        table([{ k: 'code', t: 'Kód' }, { k: 'name', t: 'Názov' }, { k: 'rows', t: 'Riadky DP', f: r => [r.base_row, r.tax_row, r.ded_row, r.ded_sub_row].filter(Boolean).join(', ').replace(/r/g, '') }, { k: 'kv', t: 'KV' }, { k: 'sv', t: 'SV' }, { k: 'verified', t: 'Overené', f: r => h('span', { class: 'tag ' + (r.verified ? 'ok' : 'w') }, r.verified ? 'áno' : 'overiť') }], S.L.vat_codes))))],
    historia: () => { const whos = [...new Set(audit.map(r => r.actor).filter(Boolean))].sort(), objs = [...new Set(audit.map(r => r.obj).filter(Boolean))].sort();
      const rows = audit.filter(r => (!AF.who || r.actor === AF.who) && (!AF.obj || r.obj === AF.obj));
      const pick = (k, t, list) => h('label', {}, t, h('select', { onchange: e => { AF[k] = e.target.value; vNastavenia(); } }, h('option', { value: '' }, 'všetko'), list.map(x => h('option', { value: x, selected: AF[k] === x }, document.createTextNode(x)))));
      return [h('div', { class: 'bar' }, pick('who', 'kto', whos), pick('obj', 'objekt', objs), h('span', { class: 'tag' }, tx(`${rows.length} z posledných ${audit.length} zmien`))),
        table([{ k: 'ts', t: 'Čas', cls: 'nw', f: r => ats(r.ts) }, { k: 'actor', t: 'Kto', cls: 'nw' }, { k: 'action', t: 'Akcia', cls: 'nw' }, { k: 'obj', t: 'Objekt', cls: 'nw', f: r => `${r.obj} #${r.obj_id ?? ''}` }, { k: 'detail', t: 'Detail', cls: 'clip wide', f: r => h('span', { title: r.detail || '' }, document.createTextNode(r.detail || '')) }], rows)]; },
  };
  main(h('div', { class: 'bar' }, h('h2', { style: 'margin:0 8px 0 0' }, 'Nastavenia'), tabBar('nastavenia', TABS, tab)), BODY[tab]());
}

window.addEventListener('hashchange', () => {          // Alt+šípka v histórii: obrazovka aj firma podľa adresy
  if (!S.L) return;
  const hs = hashState(), other = hs.cid && hs.cid !== S.cid, moved = hs.view && (hs.view !== S.view || (hs.tab || null) !== (S.tab[hs.view] || null));
  if ((other || moved) && !leaveMain(other)) { location.hash = `${S.cid}/${S.view}` + (S.tab[S.view] ? '/' + S.tab[S.view] : ''); return; }      // ostáva pri formulári: adresa sa vráti
  if (hs.cid && hs.cid !== S.cid && [...$('#company').options].some(o => +o.value === hs.cid)) switchCompany(hs.cid, hs.view);
  else if (hs.view && (hs.view !== S.view || (hs.tab || null) !== (S.tab[hs.view] || null))) go(hs.view, hs.tab);
});
boot();
