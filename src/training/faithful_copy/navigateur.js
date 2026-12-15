// Pilote Chromium pour la recopie d'applications : se branche en CDP sur le navigateur lancé par recopie.py
// (le même que celui qu'observe REA), joue des actions (même vocabulaire que capture_browser_scenario de REA)
// et relève ce qui est visible : textes, champs, positions et styles calculés.
//   echo '{"cdp":"http://127.0.0.1:9333","url":"http://…","actions":[…],"png":"/chemin.png"}' | node navigateur.js
const { chromium } = require("playwright-core");

function lireEntree() {
  return new Promise((ok) => {
    let t = "";
    process.stdin.on("data", (d) => (t += d));
    process.stdin.on("end", () => ok(JSON.parse(t)));
  });
}

// exécuté dans la page : éléments visibles porteurs de sens (texte propre, champs, images, blocs colorés)
function releverPage() {
  // arrondi tel qu'il est DESSINÉ : % convertis, rayons réduits quand ils dépassent le côté (10px sur 16px de haut = 8px)
  function arrondiRendu(cs, w, h) {
    const coins = ["TopLeft", "TopRight", "BottomRight", "BottomLeft"].map((c) => {
      const v = cs[`border${c}Radius`].split(" ");
      const px = (t, d) => (t.endsWith("%") ? (parseFloat(t) * d) / 100 : parseFloat(t) || 0);
      return [px(v[0], w), px(v[1] ?? v[0], h)];
    });
    const [tl, tr, br, bl] = coins;
    const f = Math.min(1, w / (tl[0] + tr[0] || 1), w / (bl[0] + br[0] || 1), h / (tl[1] + bl[1] || 1), h / (tr[1] + br[1] || 1));
    // arrondi au maximum que permet la taille : sa valeur dépend de la taille (déjà contrôlée), seule la forme compte
    const plein = coins.every(([x, y]) => x * f >= w / 2 - 0.5 || y * f >= h / 2 - 0.5);
    if (plein) return coins.every(([x, y]) => Math.abs(x - y) < 0.5) ? "pilule (au maximum)" : "ellipse (50%)";
    const r = (n) => +(Math.round(n * f * 2) / 2).toFixed(1) + "px";
    const tous = coins.map(([x, y]) => (r(x) === r(y) ? r(x) : `${r(x)} / ${r(y)}`));
    return tous.every((t) => t === tous[0]) ? tous[0] : tous.join(", ");
  }
  // couleur telle qu'elle est VUE : transparence et opacité (de l'élément et de ses parents) mélangées au fond dessous
  // (« #fdf6e3 à 85 % » et la couleur mélangée donnent les mêmes pixels : on compare ce qui se voit)
  const rgba = (c) => (c.match(/[\d.]+/g) || [0, 0, 0]).map(Number).concat([1]).slice(0, 4);
  function vue(el, c, estFond) {
    let [r, g, b, a] = rgba(c);
    for (let n = el; n && n.nodeType === 1; n = n.parentElement) a *= parseFloat(getComputedStyle(n).opacity);
    if (a >= 0.999) return c;
    let dessous = [255, 255, 255];
    for (let n = estFond ? el.parentElement : el; n && n.nodeType === 1; n = n.parentElement) {
      const f = getComputedStyle(n).backgroundColor;
      if (n !== el || !estFond) if (!transparent(f) && rgba(f)[3] > 0.99) { dessous = rgba(f); break; }
    }
    const m = (x, y) => Math.round(x * a + y * (1 - a));
    return `rgb(${m(r, dessous[0])}, ${m(g, dessous[1])}, ${m(b, dessous[2])})`;
  }
  const vus = [];
  const transparent = (c) => !c || c === "transparent" || c === "rgba(0, 0, 0, 0)";
  const court = (s, n) => (s.length > n ? s.slice(0, n) + "…" : s);
  const selecteur = (el) => {
    if (el.id) return "#" + el.id;
    let s = el.tagName.toLowerCase();
    const cl = [...el.classList].slice(0, 2);
    if (cl.length) s += "." + cl.join(".");
    const p = el.parentElement;
    if (p && p !== document.body) {
      const freres = [...p.children].filter((f) => f.tagName === el.tagName);
      if (freres.length > 1) s += `:nth-of-type(${freres.indexOf(el) + 1})`;
      return selecteur(p) + " > " + s;
    }
    return s;
  };
  // police réellement rendue : la 1re famille installée de la pile (une famille absente est sautée par le
  // navigateur), ramenée au générique quand elle s'y confond — c'est ce que l'œil voit, pas le nom déclaré
  const ctx = document.createElement("canvas").getContext("2d");
  const largeur = (f) => { ctx.font = `100px ${f}`; return ctx.measureText("mmmWWiil@#Qg 0123 éÀ").width; };
  const generiques = ["sans-serif", "serif", "monospace", "cursive", "fantasy", "system-ui"];
  const empreinte = (f) => ["400", "700"].map((w) => { ctx.font = `${w} 100px ${f}`; return ctx.measureText("mmmWWiil@#Qg 0123 éÀ").width.toFixed(2); }).join("/");
  const refs = Object.fromEntries(["sans-serif", "serif", "monospace"].map((g) => [empreinte(g), g]));
  const cache = {};
  const rendue = (pile) => {
    if (pile in cache) return cache[pile];
    let res = "serif";
    for (const brut of pile.split(",")) {
      const f = brut.trim().replace(/^["']|["']$/g, "");
      if (generiques.includes(f.toLowerCase())) { res = f.toLowerCase(); break; }
      const q = `"${f}"`;
      if (largeur(`${q}, monospace`) !== largeur("monospace") || largeur(`${q}, serif`) !== largeur("serif")) { res = f; break; }
    }
    res = refs[empreinte(generiques.includes(res) ? res : `"${res}"`)] || res;   // system-ui, Arial… ≡ sans-serif ici
    return (cache[pile] = res);
  };
  for (const el of document.body.querySelectorAll("*")) {
    if (["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE"].includes(el.tagName)) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) continue;
    const cs = getComputedStyle(el);
    if (cs.visibility === "hidden" || cs.display === "none" || +cs.opacity === 0) continue;
    const texte = [...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join(" ").replace(/[ \t\n\r\f]+/g, " ").trim();
    const champ = ["INPUT", "TEXTAREA", "SELECT", "BUTTON"].includes(el.tagName);
    const bloc = !transparent(cs.backgroundColor) || cs.borderStyle !== "none" && parseFloat(cs.borderWidth) > 0 || cs.boxShadow !== "none";
    if (!texte && !champ && el.tagName !== "IMG" && el.tagName !== "SVG" && el.tagName !== "CANVAS" && !bloc) continue;
    const e = {
      sel: selecteur(el), tag: el.tagName.toLowerCase(),
      box: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)],
    };
    if (texte) e.texte = court(texte, 120);
    if (champ) {
      if (el.type && el.tagName === "INPUT") e.type = el.type;
      if (el.value !== undefined && el.tagName !== "BUTTON") e.valeur = court(String(el.value), 60);
      if (el.placeholder) e.placeholder = el.placeholder;
      if (el.tagName === "SELECT") e.options = [...el.options].map((o) => o.text).slice(0, 20);
      if (el.checked) e.coche = true;
      if (el.disabled) e.desactive = true;
    }
    if (el.tagName === "IMG") e.src = court(el.getAttribute("src") || "", 80);
    const st = { couleur: vue(el, cs.color), police: `${cs.fontWeight} ${cs.fontSize} ${rendue(cs.fontFamily)}` };
    e.police_declaree = cs.fontFamily;
    if (!transparent(cs.backgroundColor)) st.fond = vue(el, cs.backgroundColor, true);
    if (cs.backgroundImage !== "none") st.fond_image = court(cs.backgroundImage, 80);
    if (cs.borderStyle !== "none" && parseFloat(cs.borderWidth) > 0) st.bordure = `${cs.borderWidth} ${cs.borderStyle} ${cs.borderColor}`;
    if (parseFloat(cs.borderRadius) > 0) st.arrondi = arrondiRendu(cs, el.offsetWidth, el.offsetHeight);
    if (cs.boxShadow !== "none") st.ombre = court(cs.boxShadow, 60);
    if (cs.textAlign !== "start" && cs.textAlign !== "left") st.align = cs.textAlign;
    if (cs.textTransform !== "none") st.casse = cs.textTransform;
    if (cs.textDecorationLine !== "none") st.deco = cs.textDecorationLine;
    if (cs.cursor === "pointer") st.curseur = "pointer";
    e.style = st;
    vus.push(e);
    if (vus.length >= 400) break;
  }
  const b = getComputedStyle(document.body);
  return {
    titre: document.title, url: location.href,
    page: { fond: b.backgroundColor, police: b.fontFamily, police_rendue: rendue(b.fontFamily), largeur: document.documentElement.scrollWidth, hauteur: document.documentElement.scrollHeight },
    texte_visible: document.body.innerText.slice(0, 6000),
    elements: vus,
  };
}

// éléments désignés par le modèle (CSS, text=…, :text-is(), ou texte exact) : boîte et texte propre
async function trouver(page, cibles) {
  const res = [];
  for (const c of cibles) {
    let loc = null, n = 0;
    try { loc = page.locator(c); n = await loc.count(); } catch { n = 0; }
    if (!n) { loc = page.getByText(c, { exact: true }); n = await loc.count().catch(() => 0); }
    const vus = [];
    for (let i = 0; i < Math.min(n, 4); i++) {
      const e = await loc.nth(i).evaluate((el) => {
        const r = el.getBoundingClientRect();
        const propre = [...el.childNodes].filter((x) => x.nodeType === 3).map((x) => x.textContent).join(" ").replace(/[ \t\n\r\f]+/g, " ").trim();
        let texte = propre || (el.children.length === 0 ? (el.innerText || "").trim() : "");
        const B = (q) => [Math.round(q.x), Math.round(q.y), Math.round(q.width), Math.round(q.height)];
        const sortie = { tag: el.tagName.toLowerCase(), box: B(r) };
        // champs : le texte affiché (option choisie, valeur ou, à défaut, l'indication grisée)
        if (el.tagName === "SELECT") {
          texte = el.selectedIndex >= 0 ? el.options[el.selectedIndex].text.trim() : "";
          sortie.box_texte = B({ x: r.x, y: r.y, width: Math.max(4, r.width - 24), height: r.height });   // sans la flèche
        }
        else if (["INPUT", "TEXTAREA"].includes(el.tagName) && !["checkbox", "radio", "range", "color", "file"].includes(el.type)) {
          texte = (el.value || "").trim();
          if (!texte && el.placeholder) { texte = el.placeholder; sortie.indication = true; }
        } else if (propre && el.children.length) {
          // texte mêlé à des enfants (libellé + <small>…) : la boîte de SES propres mots seulement
          const rg = document.createRange(), noeuds = [...el.childNodes].filter((x) => x.nodeType === 3 && x.textContent.trim());
          rg.setStartBefore(noeuds[0]); rg.setEndAfter(noeuds[noeuds.length - 1]);
          const rects = [...rg.getClientRects()].filter((q) => q.width > 0);
          if (rects.length === 1) sortie.box_texte = B(rects[0]);
        }
        sortie.texte = texte.slice(0, 120);
        return sortie;
      }).catch(() => null);
      if (e && e.box[2] >= 1 && e.box[3] >= 1) vus.push({ demande: c, ...e, nombre: n });
    }
    res.push(...(vus.length ? vus : [{ demande: c }]));
  }
  return res;
}

async function jouer(page, a) {
  const loc = () => page.locator(a.locator || a.selecteur).first();
  const opt = { timeout: a.timeout_ms || 5000 };
  switch (a.action) {
    case "goto": return page.goto(a.destination, { ...opt, waitUntil: "load" });
    case "click": return loc().click({ ...opt, clickCount: a.click_count || 1 });
    case "dblclick": return loc().dblclick(opt);
    case "hover": return loc().hover(opt);
    case "fill": return loc().fill(String(a.value ?? ""), opt);
    case "press": return a.locator || a.selecteur ? loc().press(a.key, opt) : page.keyboard.press(a.key);
    case "select_option": return loc().selectOption(a.value, opt);
    case "check": return loc().check(opt);
    case "uncheck": return loc().uncheck(opt);
    case "wait_for": return loc().waitFor({ ...opt, state: a.state || "visible" });
    case "wait_for_timeout": return page.waitForTimeout(Math.min(a.duration_ms || 500, 15000));
    default: throw new Error(`action inconnue : ${a.action} (connues : goto click dblclick hover fill press select_option check uncheck wait_for wait_for_timeout)`);
  }
}

(async () => {
  const q = await lireEntree();
  const nav = await chromium.connectOverCDP(q.cdp);
  const ctx = nav.contexts()[0];
  const page = ctx.pages().find((p) => p.url() === q.url_page) || (await ctx.newPage());
  await page.setViewportSize({ width: q.largeur || 1280, height: q.hauteur || 800 });
  const sortie = { etapes: [] };
  try {
    if (q.url) await page.goto(q.url, { waitUntil: "load", timeout: 15000 });
    await page.waitForTimeout(q.attente_ms ?? 300);
    for (const a of q.actions || []) {
      const etape = { action: a };
      try {
        await jouer(page, a);
        await page.waitForTimeout(a.pause_ms ?? 150);
        etape.ok = true;
      } catch (err) {
        etape.ok = false;
        etape.erreur = String(err.message || err).split("\n")[0].slice(0, 300);
      }
      if (q.texte_par_etape) etape.texte_visible = (await page.evaluate(() => document.body.innerText)).slice(0, 1500);
      sortie.etapes.push(etape);
    }
    Object.assign(sortie, await page.evaluate(releverPage));
    if (q.cibles) sortie.cibles = await trouver(page, q.cibles);
    if (q.png) await page.screenshot({ path: q.png, fullPage: !!q.page_entiere, omitBackground: !!q.transparent });
  } catch (err) {
    sortie.erreur = String(err.message || err).split("\n")[0];
  }
  sortie.target_id = await (async () => {
    try {
      const s = await ctx.newCDPSession(page);
      const info = await s.send("Target.getTargetInfo");
      await s.detach();
      return info.targetInfo.targetId;
    } catch { return null; }
  })();
  // on se détache sans fermer le navigateur : il appartient à recopie.py
  await nav.close().catch(() => {});
  // sortir seulement quand tout est écrit (sinon un gros relevé est coupé à 64 Ko dans le tube)
  process.stdout.write(JSON.stringify(sortie), () => process.exit(0));
})();
