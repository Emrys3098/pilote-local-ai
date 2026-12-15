"""Atelier TÉLÉPHONE (Android, Samsung Galaxy S24 / S24 Ultra) pour Pilote — appli web installable (PWA) + APK WebView.

Contrat d'un projet téléphone (dossier du projet) :
  app/            l'appli : index.html, *.css, js/*.js (modules ES), manifest.webmanifest, sw.js, icons/
  tests/          tests de la logique : `node --test tests/*.test.mjs` (modules de app/js importés tels quels)
  design/         maquette de l'outil Design (NN-*.png, maquette.html, DESIGN.md)
  dist/           APK produit par tel_apk

Fonctions utilisées par runner.py : maquette, apercu, verifier, icone, apk, critiquer, dernier_audit.
Aucun code de projet n'est écrit ici : seulement des outils de mesure, de rendu et d'empaquetage."""
import base64
import hashlib
import json
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ICI = Path(__file__).parent
SESSION = ICI / "telephone_session"
SESSION.mkdir(exist_ok=True)
CHROMIUM = next(iter(sorted((Path.home() / ".cache/ms-playwright").glob("chromium-*/chrome-linux*/chrome"))), None)
NODE_PW = Path.home() / "scripts/recopie/node_modules/playwright-core"
SDK = Path.home() / "Android/sdk"
BT = SDK / "build-tools/34.0.0"
AJ = SDK / "platforms/android-34/android.jar"
CLE = ICI / "telephone_debug.keystore"
JAVAC = next((str(j) for j in [Path("/usr/lib/jvm/temurin-17-jdk/bin/javac")] if j.exists()), "javac")   # le d8 34 plante sur le bytecode du javac 25
OLLAMA = "http://127.0.0.1:11434/api/chat"
CRITIQUE_MODELE = "gemma4:26b"

# Viewports CSS réels (Chrome Android, affichage par défaut FHD+) : S24 Ultra 384×832, S24 360×780.
APPAREILS = {
    "s24ultra": {"nom": "Samsung Galaxy S24 Ultra", "largeur": 384, "hauteur": 832, "dpr": 2.8125},
    "s24": {"nom": "Samsung Galaxy S24", "largeur": 360, "hauteur": 780, "dpr": 3.0},
}
UA = ("Mozilla/5.0 (Linux; Android 14; SM-S928B) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/130.0.0.0 Mobile Safari/537.36")


def _env() -> dict:
    return {"PATH": "/usr/bin:/bin:/usr/local/bin", "CHROMIUM": str(CHROMIUM), "HOME": str(Path.home())}


def _node(script: str, *args: str, timeout: int = 240) -> dict:
    js = SESSION / f"run-{hashlib.md5(script.encode()).hexdigest()[:8]}.js"
    js.write_text(script)
    r = subprocess.run(["node", str(js), str(NODE_PW), *args], capture_output=True, text=True, timeout=timeout, env=_env())
    lignes = [l for l in r.stdout.strip().splitlines() if l.startswith("{")]
    if r.returncode or not lignes:
        raise RuntimeError((r.stderr or r.stdout)[-1500:])
    return json.loads(lignes[-1])


# ───────────────────────────── Aperçu S24 (Chromium sans tête, tactile) ─────────────────────────────
APERCU_JS = r"""
const { chromium } = require(process.argv[2]);
const http = require('http'), fs = require('fs'), path = require('path');
const [, , , racine, sortie, vpJson, parcoursJson, ua] = process.argv;
const vp = JSON.parse(vpJson), parcours = JSON.parse(parcoursJson);
const MIME = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.mjs': 'text/javascript', '.css': 'text/css',
  '.json': 'application/json', '.webmanifest': 'application/manifest+json', '.png': 'image/png', '.svg': 'image/svg+xml',
  '.jpg': 'image/jpeg', '.woff2': 'font/woff2', '.ico': 'image/x-icon', '.txt': 'text/plain' };
const exterieur = [];
const srv = http.createServer((q, r) => {
  let f = decodeURIComponent(q.url.split('?')[0]); if (f.endsWith('/')) f += 'index.html';
  const p = path.join(racine, path.normalize(f));
  if (!p.startsWith(racine) || !fs.existsSync(p) || fs.statSync(p).isDirectory()) { r.writeHead(404); r.end('404'); return; }
  r.writeHead(200, { 'Content-Type': MIME[path.extname(p)] || 'application/octet-stream', 'Cache-Control': 'no-store' });
  fs.createReadStream(p).pipe(r);
});
const AUDIT = () => {
  const vw = innerWidth, vh = innerHeight, defauts = [], avert = [];
  const st = el => getComputedStyle(el);
  const vis = el => { const s = st(el); if (s.visibility === 'hidden' || s.display === 'none' || +s.opacity === 0) return false;
    const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0 && r.bottom > 0 && r.top < vh && r.right > -vw && r.left < 2 * vw; };
  const nom = el => { const t = (el.innerText || el.value || el.getAttribute('aria-label') || '').trim().replace(/\s+/g, ' ').slice(0, 32);
    return '<' + el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') + (el.classList.length ? '.' + [...el.classList].slice(0, 2).join('.') : '') + '> «' + t + '»'; };
  const de = document.documentElement;
  if (de.scrollWidth > vw + 1) defauts.push('la page déborde en LARGEUR (' + de.scrollWidth + ' px pour un écran de ' + vw + ' px) : défilement horizontal');
  const tous = [...document.body.querySelectorAll('*')].filter(vis).slice(0, 1500);
  const textes = tous.filter(el => [...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim()) && !el.closest('svg'));
  const ctl = tous.filter(el => el.matches('button,a[href],input,select,textarea,[role=button],[onclick],[data-action]'));
  const defileX = el => { for (let p = el.parentElement; p; p = p.parentElement) if (/auto|scroll/.test(st(p).overflowX)) return true; return false; };
  const boite = el => { const rg = document.createRange(); rg.selectNodeContents(el); const r = rg.getBoundingClientRect(); return r.width > 0 ? r : el.getBoundingClientRect(); };
  for (const el of textes) {
    const s = st(el);
    if (el.scrollWidth > el.clientWidth + 1 && (/hidden|clip/.test(s.overflowX) || s.textOverflow === 'ellipsis'))
      defauts.push('texte COUPÉ : ' + nom(el) + ' (' + el.scrollWidth + ' px de texte dans ' + el.clientWidth + ' px)');
    const r = boite(el);
    if ((r.right > vw + 1 || r.left < -1) && !defileX(el)) defauts.push('texte HORS ÉCRAN : ' + nom(el) + ' (x ' + Math.round(r.left) + '→' + Math.round(r.right) + ', écran ' + vw + ' px)');
    const fs = parseFloat(s.fontSize); if (fs < 12) avert.push('texte petit (' + fs + ' px) : ' + nom(el));
  }
  // ── VISIBILITÉ : contraste réel (WCAG) de chaque texte et de chaque trait de dessin sur son fond composé ──
  const rgba = c => { const m = String(c).match(/rgba?\(([^)]+)\)/); if (!m) return null; const v = m[1].split(/[ ,\/]+/).filter(Boolean).map(parseFloat); return [v[0], v[1], v[2], v.length > 3 ? v[3] : 1]; };
  const lum = ([r, g, b]) => { const f = v => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); }; return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b); };
  const ratio = (a, b) => { const x = lum(a), y = lum(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
  const mix = (fg, bg) => [0, 1, 2].map(i => fg[i] * fg[3] + bg[i] * (1 - fg[3]));
  const hex = c => '#' + c.slice(0, 3).map(v => Math.round(v).toString(16).padStart(2, '0')).join('');
  const fondDe = el => { const ch = []; for (let p = el; p; p = p.parentElement) ch.push(p); let bg = [255, 255, 255], incertain = false;
    for (const p of ch.reverse()) { const s = st(p); if (s.backgroundImage !== 'none' && !/^url/.test(s.backgroundImage) && p !== el) incertain = incertain || /gradient/.test(s.backgroundImage);
      const c = rgba(s.backgroundColor); if (c && c[3] > 0) { bg = mix(c, bg); if (c[3] >= 0.99) incertain = incertain && s.backgroundImage !== 'none'; } }
    return [bg, incertain]; };
  const opacite = el => { let o = 1; for (let p = el; p && p.nodeType === 1; p = p.parentElement) o *= +st(p).opacity; return o; };
  const deco = el => !!el.closest('[data-deco],[aria-hidden="true"]');
  const contraste = [];
  for (const el of textes) {
    if (deco(el)) continue;
    const s = st(el), c = rgba(s.color); if (!c) continue;
    const [bg, inc] = fondDe(el); const fg = mix([c[0], c[1], c[2], c[3] * opacite(el)], bg); const r = ratio(fg, bg);
    const fs = parseFloat(s.fontSize), grand = fs >= 24 || (fs >= 18.6 && +s.fontWeight >= 700); const seuil = grand ? 3 : 4.5;
    if (r < seuil) (inc ? avert : contraste).push('CONTRASTE insuffisant ' + r.toFixed(1) + ':1 (minimum ' + seuil + ':1) : ' + nom(el) + ' écrit en ' + hex(fg) + ' sur fond ' + hex(bg));
  }
  for (const g of [...document.querySelectorAll('svg *')].slice(0, 600)) {
    if (!/^(path|line|polyline|polygon|circle|ellipse|rect|text)$/.test(g.tagName) || deco(g)) continue;
    const b = g.getBoundingClientRect(); if (b.width + b.height < 4 || b.bottom < 0 || b.top > vh) continue;
    const s = st(g); if (s.visibility === 'hidden' || s.display === 'none') continue;
    const [bg] = fondDe(g.closest('svg').parentElement || document.body); const o = opacite(g);
    const cand = [];
    for (const [prop, op] of [['stroke', s.strokeOpacity], ['fill', s.fillOpacity]]) { const c = rgba(s[prop]); if (c && c[3] > 0 && !(prop === 'stroke' && parseFloat(s.strokeWidth) === 0)) cand.push([ratio(mix([c[0], c[1], c[2], c[3] * o * +op], bg), bg), mix([c[0], c[1], c[2], c[3] * o * +op], bg)]); }
    if (!cand.length) continue;
    const [r, fg] = cand.sort((a, b) => b[0] - a[0])[0];
    const seuil = g.tagName === 'text' ? 4.5 : 3;
    if (r < seuil) contraste.push('DESSIN peu visible ' + r.toFixed(1) + ':1 (minimum ' + seuil + ':1) : <' + g.tagName + (g.id ? '#' + g.id : '') + (g.getAttribute('class') ? '.' + g.getAttribute('class').split(' ')[0] : '') + '> en ' + hex(fg) + ' sur ' + hex(bg) + ' (décor voulu ? ajoute data-deco)');
  }
  defauts.push(...[...new Set(contraste)].slice(0, 8));
  const auCentre = (el, r) => { const x = Math.min(vw - 1, Math.max(0, (r.left + r.right) / 2)), y = Math.min(vh - 1, Math.max(0, (r.top + r.bottom) / 2));
    const h = document.elementFromPoint(x, y); return !!h && (h === el || el.contains(h) || h.contains(el)); };
  const items = [...new Set([...textes, ...ctl])].slice(0, 260).map(el => [el, textes.includes(el) && !ctl.includes(el) ? boite(el) : el.getBoundingClientRect()]);
  const vus = new Set();
  for (let i = 0; i < items.length; i++) for (let j = i + 1; j < items.length; j++) {
    const [a, ra] = items[i], [b, rb] = items[j];
    if (a.contains(b) || b.contains(a)) continue;
    const w = Math.min(ra.right, rb.right) - Math.max(ra.left, rb.left), h = Math.min(ra.bottom, rb.bottom) - Math.max(ra.top, rb.top);
    if (w <= 3 || h <= 3) continue;
    if (w * h < 0.15 * Math.min(ra.width * ra.height, rb.width * rb.height)) continue;
    if (!auCentre(a, ra) || !auCentre(b, rb)) continue;
    const k = nom(a) + nom(b); if (vus.has(k)) continue; vus.add(k);
    defauts.push('CHEVAUCHEMENT : ' + nom(a) + ' et ' + nom(b) + ' (' + Math.round(w) + '×' + Math.round(h) + ' px en commun)');
  }
  const controles = [];
  for (const el of ctl) {
    const r = el.getBoundingClientRect();
    if (r.bottom < 0 || r.top > vh) continue;
    if ((r.width < 40 || r.height < 40) && el.tagName !== 'A') avert.push('cible tactile petite (' + Math.round(r.width) + '×' + Math.round(r.height) + ' px, 48 conseillés) : ' + nom(el));
    if (controles.length < 40) controles.push(nom(el) + ' centre (' + Math.round((r.left + r.right) / 2) + ',' + Math.round((r.top + r.bottom) / 2) + ')');
  }
  const pleine = de.scrollHeight > vh + 2;
  return { defauts: defauts.slice(0, 14), avert: [...new Set(avert)].slice(0, 10), controles,
           texte: (document.body.innerText || '').replace(/\n{2,}/g, '\n').slice(0, 900), hauteur_page: de.scrollHeight, defile: pleine,
           fond: st(document.body).backgroundColor, retour: typeof window.retourAndroid === 'function' };
};
(async () => {
  await new Promise(ok => srv.listen(0, '127.0.0.1', ok));
  const base = 'http://127.0.0.1:' + srv.address().port + '/';
  const nav = await chromium.launch({ executablePath: process.env.CHROMIUM, headless: true, args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader'] });
  const ctx = await nav.newContext({ viewport: { width: vp.largeur, height: vp.hauteur }, deviceScaleFactor: 2, isMobile: true, hasTouch: true, userAgent: ua, locale: 'fr-FR' });
  const p = await ctx.newPage();
  const erreurs = [], journal = [];
  p.on('pageerror', e => erreurs.push('ERREUR JS : ' + String(e).slice(0, 300)));
  p.on('response', q => { if (q.status() >= 400 && !/favicon\.ico$/.test(q.url())) erreurs.push('fichier introuvable (' + q.status() + ') : ' + q.url().replace(base, 'app/')); });
  p.on('console', m => { const t = m.text().slice(0, 300); if (m.type() === 'error' && /Failed to load resource/.test(t)) return; if (m.type() === 'error') erreurs.push('console.error : ' + t); else if (journal.length < 30) journal.push(m.type() + ' : ' + t); });
  p.on('requestfailed', q => { if (!q.url().startsWith(base)) exterieur.push(q.url()); });
  p.on('request', q => { const u = q.url(); if (!u.startsWith(base) && !u.startsWith('data:') && !u.startsWith('blob:')) exterieur.push(u); });
  const res = { captures: [], etapes: [], erreurs, journal, exterieur };
  let n = 0;
  const capture = async (nomc) => {
    n++; const f = sortie + '-' + String(n).padStart(2, '0') + '-' + String(nomc || 'ecran').replace(/[^a-zA-Z0-9_-]+/g, '-').slice(0, 30) + '.png';
    await p.waitForTimeout(350);
    await p.screenshot({ path: f });
    const a = await p.evaluate(AUDIT);
    res.captures.push({ fichier: f, nom: nomc || 'ecran', ...a });
  };
  try { await p.goto(base + 'index.html', { waitUntil: 'load', timeout: 20000 }); } catch (e) { erreurs.push('chargement : ' + e); }
  await p.waitForTimeout(700);
  let capt = false;
  for (const [i, a] of parcours.entries()) {
    const lib = JSON.stringify(a).slice(0, 120);
    try {
      if (a.capture !== undefined) { await capture(a.capture); capt = true; }
      else if (a.toucher !== undefined) {
        const c = String(a.toucher);
        let loc = /^[#.\[]/.test(c) || /^[a-z]+[#.\[]/.test(c) ? p.locator(c) : p.getByText(c, { exact: true });
        if (!(await loc.count())) loc = p.getByRole('button', { name: c });
        if (!(await loc.count())) loc = p.getByText(c);
        const vis = loc.locator('visible=true');
        if (!(await vis.count())) throw new Error('rien de visible ne correspond à « ' + c + ' »');
        await vis.first().tap({ timeout: 4000 });
      }
      else if (a.x !== undefined) await p.touchscreen.tap(+a.x, +a.y);
      else if (a.saisir !== undefined) await p.locator(String(a.saisir)).first().fill(String(a.texte ?? ''));
      else if (a.touche !== undefined) await p.keyboard.press(String(a.touche));
      else if (a.retour) {
        const r = await p.evaluate(() => typeof window.retourAndroid === 'function' ? !!window.retourAndroid() : null);
        if (r === null) throw new Error('window.retourAndroid() n\'existe pas : le bouton/geste RETOUR d\'Android ne peut rien faire');
        if (r === false) res.etapes.push('↩ retour ' + i + ' : retourAndroid() = false → SORTIE DE L\'APPLI (elle se fermerait sur le téléphone)');
      }
      else if (a.defiler !== undefined) await p.mouse.wheel(0, +a.defiler);
      else if (a.glisser) { const [x1, y1, x2, y2] = a.glisser; await p.evaluate(([x1, y1, x2, y2]) => {
          const t = document.elementFromPoint(x1, y1) || document.body; const mk = (x, y) => new Touch({ identifier: 1, target: t, clientX: x, clientY: y });
          t.dispatchEvent(new TouchEvent('touchstart', { touches: [mk(x1, y1)], changedTouches: [mk(x1, y1)], bubbles: true }));
          t.dispatchEvent(new TouchEvent('touchmove', { touches: [mk(x2, y2)], changedTouches: [mk(x2, y2)], bubbles: true }));
          t.dispatchEvent(new TouchEvent('touchend', { touches: [], changedTouches: [mk(x2, y2)], bubbles: true })); }, [x1, y1, x2, y2]); }
      else if (a.attendre !== undefined) await p.waitForTimeout(Math.min(5000, +a.attendre));
      else if (a.recharger) { await p.reload({ waitUntil: 'load' }); await p.waitForTimeout(600); }
      else if (a.hors_ligne !== undefined) { await ctx.setOffline(!!a.hors_ligne); }
      else if (a.evaluer !== undefined) res.etapes.push('= ' + JSON.stringify(await p.evaluate(String(a.evaluer))).slice(0, 400));
      else throw new Error('action inconnue');
      if (a.capture === undefined) res.etapes.push('✓ ' + lib);
      await p.waitForTimeout(220);
    } catch (e) { res.etapes.push('✗ ' + lib + ' → ' + String(e.message || e).split('\n')[0].slice(0, 260)); }
  }
  if (!capt) await capture('fin');
  await nav.close(); srv.close();
  console.log(JSON.stringify(res));
})().catch(e => { console.log(JSON.stringify({ fatal: String(e) })); process.exit(0); });
"""


def _etat() -> dict:
    f = SESSION / "etat.json"
    try:
        return json.loads(f.read_text())
    except Exception:  # noqa: BLE001
        return {}


def dernier_audit() -> dict:
    return _etat().get("dernier_audit") or {}


def apercu(projet: Path, parcours, appareil: str = "s24ultra") -> str:
    """Ouvre app/index.html à la taille du téléphone, joue le parcours (liste d'actions), capture et MESURE chaque écran."""
    projet = Path(projet)
    app = projet / "app"
    if not (app / "index.html").is_file():
        return "Pas de app/index.html dans le projet : l'appli doit être dans app/ (index.html à la racine de app/)."
    if isinstance(parcours, str):
        try:
            parcours = json.loads(parcours or "[]")
        except ValueError as e:
            return f"parcours illisible ({e}) : donne une LISTE JSON d'actions, ex. [{{\"toucher\":\"Ohm\"}},{{\"capture\":\"ohm\"}}]"
    if isinstance(parcours, dict):
        parcours = [parcours]
    parcours = [a for a in (parcours or []) if isinstance(a, dict)][:60]
    vp = APPAREILS.get(appareil.replace(" ", "").lower(), APPAREILS["s24ultra"])
    d = SESSION / projet.name
    d.mkdir(exist_ok=True)
    for f in sorted(d.glob("*.png"))[:-200]:
        f.unlink(missing_ok=True)
    sortie = d / time.strftime("%H%M%S")
    try:
        res = _node(APERCU_JS, str(app.resolve()), str(sortie), json.dumps(vp), json.dumps(parcours), UA, timeout=300)
    except Exception as e:  # noqa: BLE001
        return f"Aperçu impossible : {e}"
    if res.get("fatal"):
        return f"Aperçu impossible : {res['fatal']}"
    lignes = [f"📱 APERÇU {vp['nom']} ({vp['largeur']}×{vp['hauteur']} px CSS, tactile)"]
    lignes += ["PARCOURS :"] + [f"  {e}" for e in res["etapes"]] if res["etapes"] else []
    tous_defauts = []
    for c in res["captures"]:
        lignes.append(f"\n── ÉCRAN « {c['nom']} » — capture {c['fichier']}")
        lignes.append("TEXTE VISIBLE : " + c["texte"].replace("\n", " | ")[:700])
        lignes.append(f"page {c['hauteur_page']} px de haut{' (défile verticalement)' if c['defile'] else ''}, fond {c['fond']}")
        if c["controles"]:
            lignes.append("TOUCHABLES : " + " ; ".join(c["controles"][:25]))
        if c["defauts"]:
            lignes.append("📐 CONTRÔLE MESURÉ — ❌ DÉFAUTS : " + " ; ".join(c["defauts"]))
            tous_defauts += c["defauts"]
        else:
            lignes.append("📐 CONTRÔLE MESURÉ — ✅ aucun chevauchement, texte coupé, débordement ni contraste insuffisant")
        if c["avert"]:
            lignes.append("⚠ à surveiller : " + " ; ".join(c["avert"]))
    if res["erreurs"]:
        lignes.append("\n🛑 ERREURS JS / CONSOLE (à corriger) : " + " ; ".join(dict.fromkeys(res["erreurs"]))[:1500])
    if res["exterieur"]:
        lignes.append("🛑 RESSOURCES EXTERNES demandées (interdit : l'appli doit marcher hors ligne) : " + ", ".join(dict.fromkeys(res["exterieur"]))[:600])
    if res["captures"] and not res["captures"][-1]["retour"]:
        lignes.append("🛑 window.retourAndroid n'existe pas : le RETOUR d'Android (geste/bouton) doit être géré (voir règles).")
    if res["journal"]:
        lignes.append("console : " + " | ".join(res["journal"][:8])[:600])
    dern = res["captures"][-1] if res["captures"] else {}
    if dern:
        try:
            import garmin  # noqa: PLC0415
            vue = garmin.voir(Path(dern["fichier"]), "Capture d'écran d'une appli de téléphone Android. Décris en 3 phrases ce qu'on "
                                                    "voit (écran, éléments, couleurs) et signale tout ce qui est laid, illisible, mal aligné, "
                                                    "trop serré ou cassé.")
            lignes.append(f"\n👁 CE QUE MONTRE LE DERNIER ÉCRAN (vision) : {vue}")
        except Exception:  # noqa: BLE001
            pass
    e = _etat()
    e["dernier_audit"] = {"t": time.time(), "mesure": True, "captures": [c["fichier"] for c in res["captures"]],
                          "capture": dern.get("fichier", ""), "defauts": tous_defauts + res["erreurs"][:3],
                          "erreurs_js": res["erreurs"][:5], "projet": projet.name}
    (SESSION / "etat.json").write_text(json.dumps(e))
    return "\n".join(lignes)


# ───────────────────────────── Vérification statique (PWA + règles Android) ─────────────────────────────
def _taille_png(p: Path) -> tuple[int, int]:
    b = p.read_bytes()[:24]
    return (int.from_bytes(b[16:20], "big"), int.from_bytes(b[20:24], "big")) if b[:8] == b"\x89PNG\r\n\x1a\n" else (0, 0)


def analyser(projet: Path) -> list[str]:
    """Problèmes BLOQUANTS (liste vide = OK)."""
    p = Path(projet)
    app = p / "app"
    pb = []
    if not (app / "index.html").is_file():
        return ["app/index.html manquant"]
    html = (app / "index.html").read_text(errors="replace")
    if 'name="viewport"' not in html:
        pb.append("index.html : <meta name=\"viewport\" content=\"width=device-width, initial-scale=1, viewport-fit=cover\"> manquant")
    mf = app / "manifest.webmanifest"
    if not mf.is_file():
        pb.append("app/manifest.webmanifest manquant (appli installable)")
    else:
        try:
            m = json.loads(mf.read_text())
            for k in ("name", "short_name", "start_url", "display", "theme_color", "background_color", "icons"):
                if not m.get(k):
                    pb.append(f"manifest.webmanifest : champ « {k} » manquant")
            tailles = set()
            for ic in m.get("icons", []):
                f = app / ic.get("src", "").lstrip("./")
                if not f.is_file():
                    pb.append(f"icône du manifeste introuvable : {ic.get('src')}")
                    continue
                w, h = _taille_png(f)
                if f"{w}x{h}" not in str(ic.get("sizes", "")):
                    pb.append(f"icône {ic.get('src')} : taille réelle {w}x{h} ≠ sizes « {ic.get('sizes')} »")
                tailles.add(w)
            if not {192, 512} <= tailles:
                pb.append("il faut des icônes 192x192 ET 512x512 (outil tel_icone)")
        except ValueError as e:
            pb.append(f"manifest.webmanifest illisible : {e}")
        if "manifest.webmanifest" not in html:
            pb.append('index.html : <link rel="manifest" href="manifest.webmanifest"> manquant')
    if not (app / "sw.js").is_file():
        pb.append("app/sw.js manquant (service worker : fonctionnement hors ligne)")
    elif "serviceWorker" not in "".join(f.read_text(errors="replace") for f in [app / "index.html", *app.rglob("*.js")]):
        pb.append("le service worker n'est jamais enregistré (navigator.serviceWorker.register)")
    code = ""
    for f in sorted(app.rglob("*")):
        if f.suffix in (".html", ".js", ".mjs", ".css") and f.is_file():
            t = f.read_text(errors="replace")
            code += t
            for u in re.findall(r"""(?:src|href|import\s[^'"]*from|import\(|url\()\s*=?\s*['"]?(https?://[^'")\s]+)""", t):
                if "w3.org" not in u:
                    pb.append(f"{f.relative_to(p)} : ressource EXTERNE {u[:80]} (interdit : tout doit être dans app/, hors ligne)")
            if f.suffix in (".js", ".mjs"):
                r = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True, timeout=30)
                if r.returncode and "Cannot use import statement" not in r.stderr:
                    r2 = subprocess.run(["node", "--input-type=module", "--check"], input=t, capture_output=True, text=True, timeout=30)
                    if r2.returncode:
                        pb.append(f"{f.relative_to(p)} : ERREUR DE SYNTAXE {r2.stderr.strip().splitlines()[-1][:200] if r2.stderr.strip() else ''}")
            if re.search(r"\beval\s*\(|new Function\s*\(", t):
                pb.append(f"{f.relative_to(p)} : eval / new Function interdit (calculs : analyseur maison)")
    if "retourAndroid" not in code:
        pb.append("window.retourAndroid manquant : le RETOUR Android doit revenir à l'écran précédent et renvoyer false à l'accueil (= quitter)")
    if not (p / "tests").is_dir() or not list((p / "tests").glob("*.test.*")):
        pb.append("aucun test : tests/*.test.mjs lancés par `node --test tests/*.test.mjs`")
    return pb


def verifier(projet: Path) -> str:
    pb = analyser(projet)
    fichiers = sorted(str(f.relative_to(projet)) for f in (Path(projet) / "tests").glob("*.test.*")) if (Path(projet) / "tests").is_dir() else []
    t = subprocess.run(["node", "--test", *fichiers], cwd=projet, capture_output=True, text=True, timeout=300) if fichiers else None
    res = ""
    if t is not None:
        ok = re.search(r"# pass (\d+)", t.stdout)
        ko = re.search(r"# fail (\d+)", t.stdout)
        res = f"\nTESTS node --test : {ok[1] if ok else '?'} réussis, {ko[1] if ko else '?'} échoués"
        if t.returncode:
            res += "\n" + "\n".join(l for l in t.stdout.splitlines() if "not ok" in l or "Error" in l or "expected" in l)[:2500]
            pb.append("des tests échouent")
    # 13/11 : images d'interface légères (< 100 Ko chacune) — avertissement, pas bloquant
    lourdes = [f for f in Path(projet).rglob("*") if f.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif")
               and f.is_file() and f.stat().st_size > 100 * 1024
               and not any(x in f.parts for x in ("node_modules", ".git", "design", "tests", ".pilote", "build", "apk"))]
    if lourdes:
        res += ("\n⚠️ IMAGES LOURDES (règle : < 100 Ko chacune, WebP ou PNG optimisé à la taille d'affichage) : "
                + ", ".join(f"{f.relative_to(projet)} ({f.stat().st_size // 1024} Ko)" for f in lourdes[:8]))
    if pb:
        return "❌ PROBLÈMES (bloquants pour terminer l'étape) :\n" + "\n".join(f"- {x}" for x in pb) + res
    return "✅ Appli conforme (installable, hors ligne, retour Android, pas de ressource externe)." + res


# ───────────────────────────── Icône ─────────────────────────────
RENDU_SVG_JS = r"""
const { chromium } = require(process.argv[2]);
(async () => {
  const [, , , svg, dossier] = process.argv;
  const nav = await chromium.launch({ executablePath: process.env.CHROMIUM, headless: true });
  const p = await nav.newPage({ viewport: { width: 512, height: 512 }, deviceScaleFactor: 1 });
  const src = require('fs').readFileSync(svg, 'utf8');
  const out = [];
  for (const [nom, t, marge, fond] of [['icon-512.png', 512, 0, ''], ['icon-192.png', 192, 0, ''], ['maskable-512.png', 512, 0.12, 'opaque'],
                                        ['apercu-noir.png', 192, 0, '#000'], ['apercu-blanc.png', 192, 0, '#fff']]) {
    await p.setViewportSize({ width: t, height: t });
    const pad = Math.round(t * marge);
    await p.setContent(`<html><body style="margin:0;background:${fond === '#000' || fond === '#fff' ? fond : 'transparent'}">
      <div id="f" style="width:${t}px;height:${t}px;box-sizing:border-box;padding:${pad}px;${fond === 'opaque' ? 'background:var(--bg,#111)' : ''}">${src}</div></body></html>`);
    await p.evaluate(() => { const s = document.querySelector('svg'); s.setAttribute('width', '100%'); s.setAttribute('height', '100%');
      const bg = s.getAttribute('data-fond'); if (bg) document.getElementById('f').style.setProperty('--bg', bg); });
    await p.screenshot({ path: dossier + '/' + nom, omitBackground: fond === '' });
    out.push(nom);
  }
  await nav.close(); console.log(JSON.stringify({ fichiers: out }));
})();
"""


def icone(projet: Path, svg: str) -> str:
    p = Path(projet)
    if not re.search(r"<svg\b", svg or "") or "</svg>" not in svg:
        return "svg invalide : il faut un document <svg viewBox=\"0 0 512 512\" …>…</svg> complet."
    d = p / "app/icons"
    d.mkdir(parents=True, exist_ok=True)
    (d / "icon.svg").write_text(svg)
    try:
        _node(RENDU_SVG_JS, str(d / "icon.svg"), str(d), timeout=120)
    except Exception as e:  # noqa: BLE001
        return f"Rendu impossible : {e}"
    ap = SESSION / f"{p.name}-icone.png"
    subprocess.run(["magick", str(d / "apercu-noir.png"), str(d / "apercu-blanc.png"), "+append", str(ap)], capture_output=True, timeout=60)
    for f in ("apercu-noir.png", "apercu-blanc.png"):
        (d / f).unlink(missing_ok=True)
    try:
        import garmin  # noqa: PLC0415
        vue = garmin.voir(ap, "Icône d'appli de téléphone, vue sur fond noir puis sur fond blanc. En 2 phrases : que représente-t-elle, "
                              "est-elle lisible et contrastée en petit sur les deux fonds, couleurs dominantes ?")
    except Exception:  # noqa: BLE001
        vue = "(vision indisponible)"
    return (f"✅ Icônes écrites : app/icons/icon-192.png, icon-512.png, maskable-512.png (+ icon.svg source). "
            f"Pour la version « maskable », mets l'attribut data-fond=\"#hex\" sur <svg> (fond plein du thème).\n"
            f"Déclare-les dans manifest.webmanifest (sizes \"192x192\", \"512x512\", et purpose \"maskable\" pour la 3e).\n"
            f"Aperçu : {ap}\n👁 VISION : {vue}\nRedessine si illisible ou hors thème.")


# ───────────────────────────── Maquette (outil Design) ─────────────────────────────
def consigne_maquette(demande: str, nom_appli: str) -> str:
    W, H = APPAREILS["s24ultra"]["largeur"], APPAREILS["s24ultra"]["hauteur"]
    return f"""Design de l'appli de TÉLÉPHONE ANDROID « {nom_appli} » pour Samsung Galaxy S24 Ultra (écran portrait {W}×{H} px CSS, OLED, tactile).

{demande}

CONTRAINTES DE FORMAT (impératives — la maquette sera reproduite en HTML/CSS dans l'appli) :
- Une seule page HTML autonome. CHAQUE écran de l'appli est un `<section class="ecran" data-nom="nom-court">` de EXACTEMENT {W}×{H} px,
  overflow:hidden. Place les écrans en grille, avec leur nom en légende HORS de la section.
- Montre TOUS les écrans et états importants : accueil / listes / saisie / résultat / erreur / aide / historique, dans leur état réel.
- Interface mobile moderne (Material 3 / One UI) : grandes cibles tactiles (≥ 48 px), barre du haut, contenu lisible à une main,
  pas de survol. Polices système (system-ui, Roboto) ou chiffres en police à chasse fixe. Aucune ressource externe (pas de CDN, pas de Google Fonts).
- Utilise des variables CSS (--couleur-*) pour TOUTE la palette et la typographie : elles seront reprises telles quelles dans l'appli.
- Pas de barre d'état ni de barre de navigation Android dessinées : seulement l'écran de l'appli.
Livre aussi, sous la grille, un court « guide de style » : couleurs (hex), tailles de police, rayons, espacements."""


def maquette(projet: Path, demande: str, nom_appli: str, continuer=lambda: True, journal=print) -> str:
    import garmin_design  # noqa: PLC0415
    p = Path(projet)
    refs = [str(x) for x in sorted((p / "design/reference").glob("*.png"))][:4] if (p / "design/reference").is_dir() else []
    job = garmin_design._appel("design_creer", demande=consigne_maquette(demande, nom_appli), moteur="fixe", titre=f"Téléphone — {nom_appli}",
                               references=refs)
    did = job.get("design")
    if not did:
        return f"Design impossible : {job}"
    journal(f"design {did} lancé")
    debut, etat = time.time(), {}
    while time.time() - debut < 2 * 3600:
        time.sleep(30)
        continuer()
        etat = garmin_design._appel("design_etat", design=did)
        if etat.get("etat") in ("termine", "erreur"):
            break
    if etat.get("etat") != "termine":
        return f"Design {did} non terminé ({etat.get('etat')}) : {etat.get('erreur') or 'délai dépassé'}"
    page = next((Path(f) for f in etat.get("fichiers", []) if f.endswith(".html")), None)
    if not page:
        return f"Design {did} terminé sans page HTML : {etat}"
    dest = p / "design"
    dest.mkdir(exist_ok=True)
    anciens = [f for f in dest.iterdir() if f.is_file() and (re.match(r"\d\d-.*\.png$", f.name) or f.name in ("maquette.html", "INDEX.json", "CHARTE.md"))]
    if anciens:
        arch = dest / "archives" / time.strftime("%Y%m%d-%H%M%S")
        arch.mkdir(parents=True)
        for f in anciens:
            shutil.move(str(f), arch / f.name)
    shutil.copy(page, dest / "maquette.html")
    charte = Path.home() / "scripts/creation_mcp/resultats" / f"design-{did}" / "DESIGN.md"   # 13/11 : charte partagée (jetons, contrastes mesurés, règles)
    if charte.is_file():
        shutil.copy(charte, dest / "CHARTE.md")
    try:
        res = _node(garmin_design.RENDU_JS, (dest / "maquette.html").resolve().as_uri(), str(dest), "x", timeout=240)
    except Exception as e:  # noqa: BLE001
        return f"Rendu des écrans impossible : {e}"
    W, H = APPAREILS["s24ultra"]["largeur"], APPAREILS["s24ultra"]["hauteur"]
    lignes = [f"✅ Maquette livrée (design {did}) : {len(res['ecrans'])} écran(s) dans design/ — page complète design/maquette.html "
              "(son CSS est directement réutilisable dans app/).", f"Lien pour l'utilisateur : {etat.get('page_url') or ''}"]
    for e in res["ecrans"]:
        ok = (e["largeur"], e["hauteur"]) == (W, H)
        lignes.append(f"  - {Path(e['fichier']).relative_to(p)} ({e['largeur']}×{e['hauteur']}{'' if ok or not e['largeur'] else ' ⚠️ pas à la taille du S24 Ultra'})")
    lignes.append("ENSUITE : lis design/maquette.html, écris design/DESIGN.md (palette en variables CSS, typographie, composants, "
                  "chaque écran) et REPRENDS son CSS dans app/ : l'appli doit ressembler à la maquette.")
    if (dest / "CHARTE.md").is_file():
        lignes.append("design/CHARTE.md = charte partagée de l'outil Design (jetons de couleur et de police, contrastes MESURÉS, règles "
                      "fixes) : ton DESIGN.md s'y réfère (ne recopie pas les jetons) ; couleurs et polices uniquement de la charte.")
    (dest / "INDEX.json").write_text(json.dumps({"design": did, "ecrans": res["ecrans"], "lien": etat.get("page_url")}, ensure_ascii=False, indent=1))
    return "\n".join(lignes)


def images_maquette(projet: Path) -> list[Path]:
    d = Path(projet) / "design"
    return sorted(d.glob("[0-9][0-9]-*.png")) if d.is_dir() else []


# ───────────────────────────── Second regard (Gemma 4) ─────────────────────────────
CRITIQUE = """Tu es directeur artistique et testeur d'applis mobiles Android, très exigeant.
On te montre {n} capture(s) d'une appli sur {ecran}{maquette}.
Contexte : {contexte}

Cherche TOUS les défauts visuels, même petits :
- texte qui en chevauche un autre, texte coupé ou tronqué (« … » inattendu), élément qui sort de l'écran ;
- éléments trop serrés, mauvais alignement, marges incohérentes, élément collé au bord ;
- texte trop petit, contraste insuffisant, cible tactile trop petite ;
- hiérarchie confuse, écran vide ou cassé, aspect « page web brute » non stylisée ;
{regle}
Réponds UNIQUEMENT en JSON : {{"defauts": [{{"capture": numéro, "grave": true|false, "description": "…"}}], "note": 0-10, "verdict": "OK"|"A_CORRIGER"}}
« grave » = un utilisateur le remarquerait ou serait gêné. verdict = "A_CORRIGER" s'il y a au moins un défaut grave."""


def critiquer(captures: list, projet: Path, contexte: str = "") -> dict:
    import garmin_audit  # noqa: PLC0415
    caps = [Path(c) for c in captures if c and Path(c).exists()][-4:]
    mq = images_maquette(projet)[:3]
    if not caps:
        return {"disponible": False, "raison": "aucune capture"}
    if garmin_audit._memoire_libre_go() < 22:
        return {"disponible": False, "raison": "mémoire insuffisante"}
    texte = CRITIQUE.format(n=len(caps), ecran="Samsung Galaxy S24 Ultra (portrait 384×832)",
                            maquette=f", suivies de {len(mq)} image(s) de la MAQUETTE validée (les dernières)" if mq else "",
                            contexte=contexte[:1500] or "(aucun)",
                            regle="- écart avec la maquette : couleurs, styles, positions, éléments manquants (les valeurs peuvent différer) ;" if mq else "")
    try:   # 13/11 : juge stable et strict, commun avec l'atelier Garmin (garmin_audit.appeler_juge)
        d = garmin_audit.appeler_juge(texte, [base64.b64encode(x.read_bytes()).decode() for x in caps + mq])
    except RuntimeError as e:
        return {"disponible": False, "raison": str(e)}
    if any(x.get("grave") for x in d["defauts"] if isinstance(x, dict)):
        d["verdict"] = "A_CORRIGER"
    d["disponible"] = True
    return d


def texte_critique(c: dict) -> str:
    if not c.get("disponible"):
        return f"(second regard indisponible : {c.get('raison', '?')})"
    l = [f"👁 SECOND REGARD (jury Gemma 4, accord {c.get('accord')}) : verdict {c.get('verdict')}, note {c.get('note')}/10"]
    for d in c.get("defauts", [])[:10]:
        l.append(f"- {'GRAVE ' if d.get('grave') else ''}capture {d.get('capture')} : {d.get('description')}")
    return "\n".join(l)


# ───────────────────────────── APK (WebView, sans Gradle) ─────────────────────────────
# Pas de classe anonyme ni interne : le d8 34 du poste plante sur celles compilées par le javac 25 (NullPointerException).
JAVA = r"""package %(pkg)s;
import android.app.Activity;
import android.graphics.Color;
import android.os.Bundle;
import android.view.Window;
import android.webkit.ValueCallback;
import android.webkit.WebSettings;
import android.webkit.WebView;
public class MainActivity extends Activity implements ValueCallback<String> {
  private WebView w;
  @Override protected void onCreate(Bundle b) {
    super.onCreate(b);
    requestWindowFeature(Window.FEATURE_NO_TITLE);
    getWindow().setStatusBarColor(Color.parseColor("%(couleur)s"));
    getWindow().setNavigationBarColor(Color.parseColor("%(couleur)s"));
    w = new WebView(this);
    w.setBackgroundColor(Color.parseColor("%(fond)s"));
    WebSettings s = w.getSettings();
    s.setJavaScriptEnabled(true); s.setDomStorageEnabled(true); s.setDatabaseEnabled(true);
    s.setAllowFileAccess(false); s.setTextZoom(100);
    w.setWebViewClient(new Client(this));
    setContentView(w);
    if (b != null) w.restoreState(b); else w.loadUrl("https://" + Client.HOTE + "/index.html");
  }
  @Override protected void onSaveInstanceState(Bundle o) { super.onSaveInstanceState(o); w.saveState(o); }
  @Override public void onBackPressed() {
    w.evaluateJavascript("(function(){try{return window.retourAndroid?!!window.retourAndroid():false}catch(e){return false}})()", this);
  }
  @Override public void onReceiveValue(String v) { if (!"true".equals(v)) finish(); }
}
"""

CLIENT = r"""package %(pkg)s;
import android.app.Activity;
import android.net.Uri;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import java.io.InputStream;
public class Client extends WebViewClient {
  static final String HOTE = "appassets.androidplatform.net";
  private final Activity a;
  Client(Activity a) { this.a = a; }
  static String mime(String p) {
    String e = p.substring(p.lastIndexOf('.') + 1).toLowerCase();
    if (e.equals("html")) return "text/html";
    if (e.equals("js") || e.equals("mjs")) return "text/javascript";
    if (e.equals("css")) return "text/css";
    if (e.equals("json") || e.equals("webmanifest")) return "application/json";
    if (e.equals("png")) return "image/png";
    if (e.equals("svg")) return "image/svg+xml";
    if (e.equals("woff2")) return "font/woff2";
    return "application/octet-stream";
  }
  @Override public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest r) {
    Uri u = r.getUrl();
    if (!HOTE.equals(u.getHost())) return null;
    String p = u.getPath();
    if (p == null || p.isEmpty() || p.equals("/")) p = "/index.html";
    try {
      InputStream in = a.getAssets().open("app" + p);
      return new WebResourceResponse(mime(p), "utf-8", in);
    } catch (Exception e) {
      return new WebResourceResponse("text/plain", "utf-8", 404, "Not found", null, null);
    }
  }
  @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) { return !HOTE.equals(r.getUrl().getHost()); }
}
"""

MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="%(pkg)s" android:versionCode="%(code)d" android:versionName="%(version)s">
  <uses-sdk android:minSdkVersion="26" android:targetSdkVersion="34"/>
  <application android:label="%(nom)s" android:icon="@mipmap/ic_launcher" android:allowBackup="true"
      android:theme="@android:style/Theme.DeviceDefault.NoActionBar" android:hardwareAccelerated="true">
    <activity android:name=".MainActivity" android:exported="true" android:screenOrientation="portrait"
        android:configChanges="orientation|screenSize|keyboardHidden|uiMode|density" android:windowSoftInputMode="adjustResize">
      <intent-filter><action android:name="android.intent.action.MAIN"/><category android:name="android.intent.category.LAUNCHER"/></intent-filter>
    </activity>
  </application>
</manifest>
"""


def apk(projet: Path, nom: str = "", paquet: str = "") -> str:
    p = Path(projet).resolve()
    pb = analyser(p)
    if pb:
        return "APK refusé tant que tel_verifier signale des problèmes :\n" + "\n".join(f"- {x}" for x in pb)
    try:
        m = json.loads((p / "app/manifest.webmanifest").read_text())
    except Exception:  # noqa: BLE001
        m = {}
    nom = (nom or m.get("short_name") or m.get("name") or p.name)[:30]
    pkg = paquet or "fr.local." + re.sub(r"[^a-z0-9]", "", p.name.lower())[:20]
    hexa = lambda c, d: c if re.fullmatch(r"#[0-9a-fA-F]{6}", c or "") else d  # noqa: E731
    couleur, fond = hexa(m.get("theme_color"), "#000000"), hexa(m.get("background_color"), "#000000")
    src = p / "app/icons/maskable-512.png"
    src = src if src.is_file() else p / "app/icons/icon-512.png"
    if not src.is_file():
        return "Pas d'icône app/icons/icon-512.png : lance tel_icone d'abord."
    w = SESSION / f"apk-{p.name}"
    shutil.rmtree(w, ignore_errors=True)
    (w / "classes").mkdir(parents=True)
    (w / "assets").mkdir()
    shutil.copytree(p / "app", w / "assets/app")
    for dens, t in (("mdpi", 48), ("hdpi", 72), ("xhdpi", 96), ("xxhdpi", 144), ("xxxhdpi", 192)):
        d = w / f"res/mipmap-{dens}"
        d.mkdir(parents=True)
        subprocess.run(["magick", str(src), "-resize", f"{t}x{t}", f"PNG32:{d / 'ic_launcher.png'}"], check=True, timeout=60)
    n = len(list((p / "dist").glob("*.apk"))) if (p / "dist").is_dir() else 0
    code = int(time.time() // 60) % 2_000_000_000
    (w / "AndroidManifest.xml").write_text(MANIFEST % {"pkg": pkg, "nom": nom.replace("&", "&amp;").replace('"', ""), "code": code, "version": f"1.{n}"})
    jd = w / "src" / pkg.replace(".", "/")
    jd.mkdir(parents=True)
    (jd / "MainActivity.java").write_text(JAVA % {"pkg": pkg, "couleur": couleur, "fond": fond})
    (jd / "Client.java").write_text(CLIENT % {"pkg": pkg})

    def run(*cmd, **kw):
        r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, timeout=300, cwd=w, **kw)
        if r.returncode:
            raise RuntimeError(f"{Path(str(cmd[0])).name} : {(r.stderr or r.stdout)[-800:]}")
        return r
    try:
        run(BT / "aapt2", "compile", "--dir", w / "res", "-o", w / "res.zip")
        run(BT / "aapt2", "link", "-o", w / "base.apk", "-I", AJ, "--manifest", w / "AndroidManifest.xml", "-A", w / "assets", w / "res.zip")
        run(JAVAC, "-source", "8", "-target", "8", "-bootclasspath", AJ, "-classpath", AJ, "-d", w / "classes", jd / "MainActivity.java", jd / "Client.java")
        run(BT / "d8", "--lib", AJ, "--min-api", "26", "--output", w, *sorted((w / "classes").rglob("*.class")))
        shutil.copy(w / "base.apk", w / "nonaligne.apk")
        run("zip", "-j", "-q", w / "nonaligne.apk", w / "classes.dex")
        run(BT / "zipalign", "-f", "4", w / "nonaligne.apk", w / "aligne.apk")
        if not CLE.exists():
            run("keytool", "-genkeypair", "-keystore", CLE, "-storepass", "android", "-keypass", "android", "-alias", "pilote",
                "-keyalg", "RSA", "-keysize", "2048", "-validity", "10000", "-dname", "CN=Pilote Qwen")
        (p / "dist").mkdir(exist_ok=True)
        fichier = p / "dist" / ((re.sub(r"[^A-Za-z0-9]", "", nom) or "appli") + ".apk")
        run(BT / "apksigner", "sign", "--ks", CLE, "--ks-pass", "pass:android", "--key-pass", "pass:android", "--out", fichier, w / "aligne.apk")
        run(BT / "apksigner", "verify", fichier)
    except Exception as e:  # noqa: BLE001
        return f"❌ Fabrication de l'APK impossible : {e}"
    return (f"✅ APK signé : {fichier.relative_to(p)} ({fichier.stat().st_size // 1024} Ko), paquet {pkg}, nom « {nom} ».\n"
            "Il embarque app/ tel quel (servi depuis https://appassets.androidplatform.net/) ; le RETOUR Android appelle "
            "window.retourAndroid() et ferme l'appli si elle renvoie false. Le stockage local (localStorage) fonctionne.")


def envoyer(projet: Path, message: str = "") -> str:
    """Envoie le dernier APK de dist/ au téléphone de l'administrateur : notification ntfy avec un lien de téléchargement privé
    (Tailscale + Wi-Fi local, jeton aléatoire, service « livraison » lancé à la demande pour 48 h)."""
    import secrets  # noqa: PLC0415
    apks = sorted((projet / "dist").glob("*.apk"), key=lambda f: f.stat().st_mtime)
    if not apks:
        return "❌ Aucun APK dans dist/ : fabrique-le d'abord avec tel_apk."
    apk_f = apks[-1]
    jeton = secrets.token_urlsafe(12)
    d = Path.home() / "livraisons" / jeton
    d.mkdir(parents=True)
    shutil.copy(apk_f, d / apk_f.name)
    if subprocess.run(["systemctl", "--user", "is-active", "--quiet", "livraison"]).returncode:
        subprocess.run(["systemd-run", "--user", "--unit=livraison", "--property=RuntimeMaxSec=172800",
                        "/usr/bin/python3", "-u", str(Path.home() / "scripts/livraison/serveur.py")], capture_output=True)
        time.sleep(2)
    # Vérifié en local (marche avec ou sans Tailscale), puis deux liens : HTTPS Tailscale (« tailscale serve »
    # /livraison → :9192 ; Android/Chrome préfèrent https) et http par le Wi-Fi local (25/11/2026).
    chemin = f"{jeton}/{apk_f.name}"
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:9192/{chemin}", timeout=10) as r:
            if len(r.read()) != apk_f.stat().st_size:
                return "❌ Le service « livraison » ne renvoie pas le fichier complet."
    except Exception as e:  # noqa: BLE001
        return f"❌ Service « livraison » injoignable ({e}) : arrêté ?"
    url_ts = f"https://your-machine.your-tailnet.ts.net/livraison/{chemin}"
    try:
        with urllib.request.urlopen(url_ts, timeout=6) as r:
            ts_ok = len(r.read()) == apk_f.stat().st_size
    except Exception:  # noqa: BLE001
        ts_ok = False
    ips_lan = [l.split()[3].split("/")[0] for l in subprocess.run(["ip", "-4", "-o", "addr", "show"], capture_output=True,
               text=True).stdout.splitlines() if l.split()[1] != "lo" and not l.split()[1].startswith(("tailscale", "podman", "veth", "docker"))]
    urls_lan = [f"http://{ip}:9192/{chemin}" for ip in ips_lan]
    url = url_ts if ts_ok else (urls_lan[0] if urls_lan else url_ts)
    lignes_lan = "".join(f"\n• Wi-Fi local : {u}" for u in urls_lan)
    corps = ((message.strip() + "\n\n") if message.strip() else "") + (
        f"{apk_f.name} ({apk_f.stat().st_size // 1024} Ko). Touche « Télécharger » sur le téléphone, "
        "puis ouvre le fichier et autorise l'installation depuis cette source. Lien valable 48 h.\n"
        f"• Tailscale : {url_ts}{'' if ts_ok else ' (Tailscale injoignable en ce moment)'}{lignes_lan}\n"
        "En Wi-Fi local, Chrome peut demander de « Conserver » le fichier (lien en http).")
    actions = [{"action": "view", "label": "📥 Télécharger (Tailscale)" if url == url_ts else "📥 Télécharger (Wi-Fi)", "url": url}]
    if url == url_ts and urls_lan:
        actions.append({"action": "view", "label": "📶 Par le Wi-Fi local", "url": urls_lan[0]})
    sys.path.insert(0, str(Path.home() / "scripts/ai_orchestrator"))
    import askuser_relay  # noqa: PLC0415
    askuser_relay._notify(askuser_relay.OWNER_ID, f"📲 {apk_f.stem} à installer", corps, actions, priority=4, click=url,
                          attach=url)
    return (f"✅ Notification ntfy envoyée à l'administrateur (fichier complet vérifié). Liens : {url_ts}"
            f"{'' if ts_ok else ' (Tailscale injoignable)'}" + "".join(f", {u}" for u in urls_lan) + ".")
