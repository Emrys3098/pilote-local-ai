// 17/11/2026 — Pilote : aperçu d'un jeu web (règle de capture). node jeu_apercu.cjs <url> <dossier_sortie> <actions_json>
// actions : [{"touche":"Enter"}, {"maintenir":"ArrowRight","ms":1200}, {"attendre":500}, {"clic":[x,y]}, {"capture":"nom"}]
//           19/11/2026 : {"maintenir":["ArrowRight","Space"],"ms":600} (touches simultanées), {"niveau":2}, {"js":"…"}
const { chromium } = require('/home/user/scripts/playwright-mcp/node_modules/playwright');
const [url, out, brut] = process.argv.slice(2);
(async () => {
  const res = { captures: [], erreurs: [] };
  let actions = [];
  try { actions = JSON.parse(brut || '[]'); if (!Array.isArray(actions)) throw new Error('liste attendue'); }
  catch (e) { res.erreurs.push('actions illisibles : ' + e.message); }
  const b = await chromium.launch();
  const pg = await b.newPage({ viewport: { width: 1024, height: 640 } });
  pg.on('pageerror', e => res.erreurs.push('erreur JS : ' + String(e).slice(0, 300)));
  pg.on('console', m => { if (m.type() === 'error') res.erreurs.push('console : ' + m.text().slice(0, 300)); });
  pg.on('requestfailed', r => res.erreurs.push('fichier non chargé : ' + r.url().replace(/^https?:\/\/[^/]+/, '')));
  pg.on('response', r => { if (r.status() >= 400) res.erreurs.push(`fichier introuvable (${r.status()}) : ` + r.url().replace(/^https?:\/\/[^/]+/, '')); });
  await pg.goto(url, { waitUntil: 'load', timeout: 15000 }).catch(e => res.erreurs.push('chargement : ' + e.message));
  await pg.waitForTimeout(800);
  let n = 0;
  const capture = async (nom) => {
    n += 1; const f = `${out}/${String(n).padStart(2, '0')}-${String(nom || 'capture').replace(/[^a-zA-Z0-9_-]/g, '_').slice(0, 40)}.png`;
    await pg.screenshot({ path: f }); res.captures.push(f);
  };
  for (const a of actions.slice(0, 40)) {
    try {
      // 19/11/2026 (course V12 : ~25 min perdues à tenter de capturer un écrasement, puis les niveaux 2-4) :
      //  - {"maintenir": ["ArrowRight","Space"], "ms": 600} tient PLUSIEURS touches à la fois (courir + sauter) ;
      //  - {"niveau": 2} lance directement le niveau n (0 = premier) par le contrat window.__mesure.demarrer(n) ;
      //  - {"js": "expression"} évalue du JavaScript dans la page (préparer une situation à montrer).
      if (a === null || typeof a !== 'object' || Array.isArray(a)) throw new Error('chaque action est un objet, ex. {"attendre":500}');
      if (a.touche) await pg.keyboard.press(String(a.touche));
      else if (a.maintenir || a.appuyer) {
        const touches = [].concat(a.maintenir || a.appuyer).map(String).slice(0, 4);
        for (const t of touches) await pg.keyboard.down(t);
        await pg.waitForTimeout(Math.min(+a.ms || 500, 5000));
        for (const t of touches.reverse()) await pg.keyboard.up(t);
      }
      else if ('niveau' in a) {
        const r = await pg.evaluate(n => { const m = window.__mesure; if (!m || !m.demarrer) return 'window.__mesure.demarrer absent'; m.demarrer(n); return ''; }, +a.niveau);
        if (r) throw new Error(r);
        await pg.waitForTimeout(400);
      }
      else if (typeof a.js === 'string') await pg.evaluate(a.js.slice(0, 2000));
      else if (a.attendre) await pg.waitForTimeout(Math.min(+a.attendre, 5000));
      else if (a.clic) await pg.mouse.click(+a.clic[0], +a.clic[1]);
      else if ('capture' in a) await capture(a.capture);
      if (res.captures.length >= 4) break;
    } catch (e) { res.erreurs.push('action ' + JSON.stringify(a) + ' : ' + e.message); }
  }
  if (!res.captures.length) await capture('fin');
  await b.close();
  console.log(JSON.stringify(res));
})().catch(e => { console.log(JSON.stringify({ captures: [], erreurs: ['navigateur : ' + e.message] })); });
