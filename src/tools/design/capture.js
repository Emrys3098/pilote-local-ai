
const { chromium } = require(process.argv[2]);
(async () => {
  const [, , , cible, sortie, attente] = process.argv;
  const nav = await chromium.launch({ executablePath: process.env.CHROMIUM, headless: true, args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader'] });
  const res = {};
  for (const [nom, vp, mobile] of [['bureau', { width: 1440, height: 900 }, false], ['telephone', { width: 390, height: 844 }, true]]) {
    const p = await nav.newPage({ viewport: vp, deviceScaleFactor: mobile ? 2 : 1, isMobile: mobile, hasTouch: mobile });
    const err = []; p.on('pageerror', e => err.push(String(e))); p.on('console', m => m.type() === 'error' && err.push(m.text()));
    try { await p.goto(cible, { waitUntil: 'load', timeout: 30000 }); } catch (e) { err.push(String(e)); }
    await p.waitForTimeout(+attente || 1500);
    await p.screenshot({ path: sortie + '-' + nom + '.png', fullPage: !mobile });
    res[nom] = { erreurs: err.slice(0, 10), texte: (await p.evaluate(() => document.body ? document.body.innerText.slice(0, 3000) : '').catch(() => '')) };
    await p.close();
  }
  await nav.close(); console.log(JSON.stringify(res));
})();
