"""Prehliadačová kontrola programu: server na dočasných údajoch (DENNIK_DATA), demo firma s dokladmi, Chrome 1366x768.
Premenné: BT_APP (priečinok projektu, predvolene tento), BT_PORT, BT_SHOTS (snímky, predvolene dočasný priečinok), BT_LOG.
Nikdy nepracuje s údajmi používateľa: každé spustenie si zakladá vlastný dočasný DENNIK_DATA."""
import io, os, subprocess, sys, time, tempfile, json, pathlib, urllib.request, urllib.error
from playwright.sync_api import sync_playwright
APP = os.environ.get('BT_APP', str(pathlib.Path(__file__).resolve().parents[2])); PORT = int(os.environ.get('BT_PORT', '8791')); BASE = f'http://127.0.0.1:{PORT}'
SHOTS = pathlib.Path(os.environ.get('BT_SHOTS', os.path.join(tempfile.gettempdir(), 'dennik-bt-shots'))); SHOTS.mkdir(parents=True, exist_ok=True); LOG = os.environ.get('BT_LOG', os.path.join(tempfile.gettempdir(), f'dennik-bt-server-{PORT}.log'))

def req(method, path, body=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    r = urllib.request.Request(BASE + '/api/v1' + path, data=data, method=method, headers={'Content-Type': 'application/octet-stream' if raw is not None else 'application/json'})
    try:
        with urllib.request.urlopen(r) as f: t = f.read()
    except urllib.error.HTTPError as e:
        body = e.read(); raise urllib.error.HTTPError(e.url, e.code, f'{method} {path}: ' + body.decode('utf8', 'replace')[:400], e.headers, io.BytesIO(body)) from None
    return json.loads(t) if t[:1] in (b'{', b'[') else t

def start(data=None):
    data = data or tempfile.mkdtemp(prefix='dennik-bt-')
    env = dict(os.environ, DENNIK_DATA=data, DENNIK_PORT=str(PORT), DENNIK_BACKUP='off'); env.pop('DENNIK_SINGLE_USER', None)
    env.setdefault('DENNIK_REGISTERS', 'off')       # čítanie dokladov a nočné overenie IČ DPH sa pri skúškach nepýtajú verejných registrov
    p = subprocess.Popen([sys.executable, 'run.py', '--no-browser'], cwd=APP, env=env, stdout=subprocess.DEVNULL, stderr=open(LOG, 'w'))
    for _ in range(60):
        try: urllib.request.urlopen(BASE + '/static/index.html', timeout=1); break
        except Exception: time.sleep(0.25)
    else: raise SystemExit('server did not start: ' + open(LOG).read()[-800:])
    return p, data

def seed():
    cs = req('GET', '/companies'); cid = cs[0]['id'] if cs else req('POST', '/demo', {})['id']
    for f in ('peppol_faktura_prijata.xml', 'vypis_camt053_2026-11.xml'):
        try: req('POST', f'/c/{cid}/inbox?filename={f}&kind=FP', raw=open(f'{APP}/sample/{f}', 'rb').read())
        except Exception as e: print('seed', f, e)
    pdf = b'%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj 2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj 3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 200]>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF'
    for n in ('faktura-telekom.pdf', 'blocek-phm.pdf'):
        try: req('POST', f'/c/{cid}/inbox?filename={n}&kind=FP', raw=pdf)
        except Exception as e: print('seed', n, e)
    return cid

def wait_js(page, expr, timeout=30000):
    """Čaká, kým výraz platí. page.wait_for_function používa v stránke eval, ktorý Content-Security-Policy programu nedovolí."""
    for _ in range(timeout // 200):
        if page.evaluate(f'!!({expr})'): return
        page.wait_for_timeout(200)
    raise TimeoutError(expr)

class Browser:
    def __init__(self, lang='sk', width=1366, height=768):
        self.pw = sync_playwright().start(); self.b = self.pw.chromium.launch(channel='chrome', headless=True, args=['--no-sandbox'])
        self.ctx = self.b.new_context(viewport={'width': width, 'height': height}, locale='sk-SK'); self.lang = lang
        self.ctx.add_init_script(f"try{{localStorage.lang='{lang}'}}catch(e){{}}")
        self.page = self.ctx.new_page(); self.errors = []; self.dialogs = []
        self.page.on('console', lambda m: self.errors.append(m.text) if m.type == 'error' else None)
        self.page.on('pageerror', lambda e: self.errors.append('PAGEERROR ' + str(e)))
        self.accept = True
        def dlg(d):
            self.dialogs.append(d.message); (d.accept(d.default_value) if d.type == 'prompt' else d.accept()) if self.accept else d.dismiss()
        self.page.on('dialog', dlg)
    def open(self, cid, view):
        self.page.goto(f'{BASE}/#{cid}/{view}'); self.page.reload(); self.page.wait_for_selector('#main > *'); self.page.wait_for_timeout(350)
    def go(self, view):
        self.page.evaluate(f"go('{view}')"); self.page.wait_for_timeout(450)
    def shot(self, name, full=False):
        p = SHOTS / f'{name}_{self.lang}.png'
        if full:      # main sa posúva vo vlastnom ráme: na snímku celej obrazovky ho treba rozvinúť (cez vlastnosti štýlu, vložený <style> by pravidlá CSP zahodili)
            self.page.evaluate("(() => { const set = (q, o) => document.querySelectorAll(q).forEach(e => { e.dataset.fullshot = e.getAttribute('style') || ''; for (const k in o) e.style.setProperty(k, o[k], 'important'); });"
                               " set('html,body', { height: 'auto', display: 'block' }); set('#wrap', { display: 'block' }); set('main', { overflow: 'visible' }); })()")
        self.page.screenshot(path=str(p), full_page=full)
        if full: self.page.evaluate("document.querySelectorAll('[data-fullshot]').forEach(e => { e.dataset.fullshot ? e.setAttribute('style', e.dataset.fullshot) : e.removeAttribute('style'); delete e.dataset.fullshot; })")
        return str(p)
    def overflow(self):
        return self.page.evaluate("({page: document.documentElement.scrollWidth - innerWidth, main: $('#main').scrollWidth - $('#main').clientWidth})")
    def miss(self):
        return self.page.evaluate("[...window.I18N_MISS]")
    def close(self):
        self.b.close(); self.pw.stop()
