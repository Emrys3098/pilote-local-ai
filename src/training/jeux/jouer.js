// Joue un scénario dans un jeu web (Chromium sans tête) et rend un JSON des résultats.
//   node jouer.js <dossier_du_jeu> <scenario.json> <dossier_captures>
// Actions : {t:"touche",k,ms} maintient une touche ; {t:"appui",k} ; {t:"bas",k} / {t:"haut",k} ; {t:"attendre",ms} ; {t:"eval",js} ;
//           {t:"capture",nom} ; {t:"clic",x,y} ; {t:"fps",ms} (images d'animation comptées sur ms)
const http = require("http"), fs = require("fs"), path = require("path");
const { chromium } = require(process.env.PLAYWRIGHT_CORE || "playwright-core");
const [racine, scenarioFichier, captures] = process.argv.slice(2);
const TYPES = { ".html": "text/html", ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css",
  ".png": "image/png", ".jpg": "image/jpeg", ".svg": "image/svg+xml", ".json": "application/json", ".wav": "audio/wav",
  ".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".glb": "model/gltf-binary" };
const serveur = http.createServer((req, res) => {
  let p = decodeURIComponent(req.url.split("?")[0]);
  if (p === "/favicon.ico") { res.writeHead(204); return res.end(); }
  if (p.endsWith("/")) p += "index.html";
  const f = path.join(racine, path.normalize(p).replace(/^(\.\.[\/\\])+/, ""));
  fs.readFile(f, (err, d) => {
    if (err) { res.writeHead(404); return res.end("absent"); }
    res.writeHead(200, { "Content-Type": TYPES[path.extname(f)] || "application/octet-stream" }); res.end(d);
  });
});
(async () => {
  await new Promise((r) => serveur.listen(0, "127.0.0.1", r));
  const url = `http://127.0.0.1:${serveur.address().port}/index.html`;
  const scenario = JSON.parse(fs.readFileSync(scenarioFichier, "utf8"));
  const nav = await chromium.launch({ executablePath: process.env.CHROMIUM, headless: true,
    args: ["--no-sandbox", "--disable-dev-shm-usage", "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
           "--ignore-gpu-blocklist", "--autoplay-policy=no-user-gesture-required"] });
  const page = await nav.newPage({ viewport: { width: 960, height: 640 } });
  const erreurs = [];
  page.on("pageerror", (e) => erreurs.push("exception : " + String(e.message || e).slice(0, 300)));
  page.on("console", (m) => { if (m.type() === "error") erreurs.push("console : " + m.text().slice(0, 300)); });
  const res = [];
  try {
    await page.goto(url, { waitUntil: "load", timeout: 20000 });
    await page.waitForTimeout(scenario.attente_initiale ?? 500);
    for (const a of scenario.actions) {
      const r = { t: a.t };
      try {
        if (a.t === "touche") { await page.keyboard.down(a.k); await page.waitForTimeout(a.ms ?? 300); await page.keyboard.up(a.k); }
        else if (a.t === "appui") await page.keyboard.press(a.k);
        else if (a.t === "bas") await page.keyboard.down(a.k);
        else if (a.t === "haut") await page.keyboard.up(a.k);
        else if (a.t === "attendre") await page.waitForTimeout(a.ms);
        else if (a.t === "eval") r.v = await page.evaluate(`(async () => { ${a.js.includes("return") ? a.js : "return (" + a.js + ")"} })()`);
        else if (a.t === "clic") await page.mouse.click(a.x, a.y);
        else if (a.t === "capture") { const f = path.join(captures, a.nom || "capture.png"); await page.screenshot({ path: f }); r.v = f; }
        else if (a.t === "fps") r.v = await page.evaluate((ms) => new Promise((ok) => { let n = 0; const t0 = performance.now();
          const f = () => { n++; if (performance.now() - t0 < ms) requestAnimationFrame(f); else ok(n * 1000 / ms); }; requestAnimationFrame(f); }), a.ms || 1000);
      } catch (e) { r.erreur = String(e.message || e).slice(0, 300); }
      res.push(r);
    }
  } catch (e) { erreurs.push("chargement : " + String(e.message || e).slice(0, 300)); }
  await nav.close(); serveur.close();
  process.stdout.write("\n" + JSON.stringify({ erreurs, resultats: res }) + "\n");
})();
