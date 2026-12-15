// 18/11/2026 — Pilote : MESURE d'un jeu de plateforme web (demande admin : « le perso ne saute pas assez haut »).
// node jeu_mesurer.cjs <url> → JSON sur la dernière ligne de stdout.
// Le jeu DOIT exposer window.__mesure (contrat décrit dans la fiche de genre « plateforme ») :
//   tuile: 16                                  taille d'une tuile, en pixels du monde
//   vue(): {largeur, hauteur}                  zone du monde visible à l'écran, en pixels du monde
//   niveaux: 4                                 nombre de niveaux
//   demarrer(n)                                lance DIRECTEMENT le niveau n (0 = premier), en jeu, sans écran titre
//   heros(): {x, y, largeur, hauteur, auSol}   pixels du monde, y vers le BAS, (x, y) = coin haut-gauche
//   grille(): {largeur, hauteur, solide(cx,cy), traversable?(cx,cy), danger?(cx,cy), depart:{cx,cy}, arrivee:{cx,cy}}
//   touches?: {saut:'Space', droite:'ArrowRight', gauche:'ArrowLeft'}
// La sonde JOUE le vrai jeu (clavier réel) : hauteur de saut, petit saut, vitesse, temps en l'air, taille à l'écran.
const { chromium } = require('/home/user/scripts/playwright-mcp/node_modules/playwright');
const [url] = process.argv.slice(2);

(async () => {
  const res = { erreurs: [], contrat: false };
  const b = await chromium.launch();
  const pg = await b.newPage({ viewport: { width: 1280, height: 720 } });
  pg.on('pageerror', e => res.erreurs.push('erreur JS : ' + String(e).slice(0, 300)));
  try {
    await pg.goto(url, { waitUntil: 'load', timeout: 15000 });
    await pg.waitForTimeout(1000);
    const c = await pg.evaluate(() => {
      const m = window.__mesure;
      if (!m) return { ok: false, manque: ['window.__mesure absent'] };
      const manque = ['tuile', 'vue', 'niveaux', 'demarrer', 'heros', 'grille'].filter(k => m[k] === undefined);
      return { ok: !manque.length, manque, touches: m.touches || {} };
    });
    if (!c.ok) { res.erreurs.push('contrat de mesure incomplet : ' + c.manque.join(', ')); throw 0; }
    res.contrat = true;
    const T = Object.assign({ saut: 'Space', droite: 'ArrowRight', gauche: 'ArrowLeft' }, c.touches);
    res.touches = T;

    // enregistreur : échantillonne heros() à chaque image
    const debutEnreg = () => pg.evaluate(() => {
      window.__ech = []; window.__enreg = true;
      const t0 = performance.now();
      const pas = () => { if (!window.__enreg) return;
        try { const h = window.__mesure.heros(); window.__ech.push({ t: performance.now() - t0, x: h.x, y: h.y, s: !!h.auSol }); } catch (e) {}
        requestAnimationFrame(pas); };
      requestAnimationFrame(pas);
    });
    const finEnreg = () => pg.evaluate(() => { window.__enreg = false; return window.__ech; });
    const demarrer = async (n) => {
      await pg.evaluate(n => window.__mesure.demarrer(n), n);
      for (let i = 0; i < 40; i++) {   // attendre que le héros soit posé (2 s max)
        await pg.waitForTimeout(50);
        if (await pg.evaluate(() => { try { return !!window.__mesure.heros().auSol; } catch (e) { return false; } })) break;
      }
      await pg.waitForTimeout(150);
    };
    const saut = async (tenu) => {
      await debutEnreg();
      await pg.waitForTimeout(100);
      await pg.keyboard.down(T.saut); await pg.waitForTimeout(tenu); await pg.keyboard.up(T.saut);
      await pg.waitForTimeout(1800);
      const e = await finEnreg();
      if (!e.length) return null;
      const y0 = e[0].y;
      const iDep = e.findIndex(p => !p.s);
      const iAtt = iDep < 0 ? -1 : e.findIndex((p, i) => i > iDep && p.s);
      return { hauteur: y0 - Math.min(...e.map(p => p.y)), enLair: iDep >= 0 && iAtt > 0 ? (e[iAtt].t - e[iDep].t) / 1000 : null,
               decolle: iDep >= 0 };
    };

    const info = await pg.evaluate(() => ({ tuile: window.__mesure.tuile, vue: window.__mesure.vue(),
                                            niveaux: window.__mesure.niveaux }));
    Object.assign(res, info);

    // 1. saut complet (touche tenue) et petit saut (touche tapée)
    await demarrer(0);
    const h0 = await pg.evaluate(() => window.__mesure.heros());
    res.heros = { largeur: h0.largeur, hauteur: h0.hauteur };
    // 19/11/2026 (course V12) : UN seul saut donnait un temps en l'air de 0,59 à 0,63 s pour le même jeu (image sautée
    // par le navigateur) et le verdict des niveaux basculait ✅/❌ sans que le code change. On saute 3 fois et on
    // garde la MÉDIANE (hauteur et temps en l'air) ; les 3 mesures brutes restent dans res.sauts.
    const mediane = (v) => { const t = v.filter(x => x != null).sort((x, y) => x - y); return t.length ? t[(t.length - 1) >> 1] : null; };
    res.sauts = [];
    for (let i = 0; i < 3; i++) {
      if (i) await demarrer(0);
      const s = await saut(700);
      if (s) res.sauts.push(s);
      if (s && !s.decolle) break;      // ne décolle pas : inutile d'insister
    }
    res.saut = res.sauts.length ? { hauteur: mediane(res.sauts.map(s => s.hauteur)), enLair: mediane(res.sauts.map(s => s.enLair)),
                                    decolle: res.sauts.some(s => s.decolle) } : null;
    await demarrer(0);
    res.petit_saut = await saut(60);

    // 2. vitesse de course (droite tenue 1,6 s)
    await demarrer(0);
    await debutEnreg();
    await pg.keyboard.down(T.droite); await pg.waitForTimeout(1600); await pg.keyboard.up(T.droite);
    const e = await finEnreg();
    let vmax = 0;
    for (let i = 0; i < e.length; i++) {
      const j = e.findIndex((p, k) => k > i && p.t - e[i].t >= 250);
      if (j > 0) vmax = Math.max(vmax, (e[j].x - e[i].x) / ((e[j].t - e[i].t) / 1000));
    }
    res.vitesse = vmax;

    // 3. affichage : place du jeu dans la fenêtre
    res.affichage = await pg.evaluate(() => {
      const cs = [...document.querySelectorAll('canvas')].map(c => c.getBoundingClientRect())
        .sort((a, b) => b.width * b.height - a.width * a.height);
      const r = cs[0];
      return r ? { largeur: r.width, hauteur: r.height, fenetre_l: innerWidth, fenetre_h: innerHeight } : null;
    });

    // 4. grilles de tous les niveaux (# solide, = traversable par dessous, ^ danger, . vide)
    res.grilles = [];
    for (let n = 0; n < Math.min(+info.niveaux || 1, 12); n++) {
      await demarrer(n);
      res.grilles.push(await pg.evaluate(() => {
        const g = window.__mesure.grille();
        const lignes = [];
        for (let y = 0; y < g.hauteur; y++) {
          let l = '';
          for (let x = 0; x < g.largeur; x++) {
            l += g.solide(x, y) ? '#' : (g.traversable && g.traversable(x, y)) ? '=' : (g.danger && g.danger(x, y)) ? '^' : '.';
          }
          lignes.push(l);
        }
        return { lignes, depart: g.depart, arrivee: g.arrivee };
      }));
    }
  } catch (e) {
    if (e !== 0) res.erreurs.push('mesure : ' + String(e && e.message || e).slice(0, 300));
  }
  await b.close();
  console.log(JSON.stringify(res));
})().catch(e => console.log(JSON.stringify({ erreurs: ['navigateur : ' + e.message] })));
