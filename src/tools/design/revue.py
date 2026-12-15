"""Revue de design (13/11/2026) — le RELECTEUR de l'équipe, idée reprise de la vidéo « agent designer » (Fabs) :
  - il ne lit pas le code : il regarde l'appli RENDUE (captures bureau + téléphone) et la compare aux maquettes et au DESIGN.md ;
  - il décrit les écarts (élément, attendu, constaté, gravité) mais ne donne JAMAIS le code de la correction : le dev corrige ;
  - celui qui fabrique n'est pas celui qui note : le juge est Gemma 4 (autre modèle que Qwen), réglé pour être STABLE
    (température 0, graine fixe : la même capture reçoit la même note) ;
  - on ne croit que les vrais chiffres : contrastes, couleurs, polices, poids des images et débordements sont MESURÉS dans
    la page rendue, pas estimés ;
  - un juge qui ne peut pas lire refuse : réponse illisible → verdict INDÉTERMINÉ, jamais « validé ».
"""
from __future__ import annotations

import base64
import io
import json
import re
import subprocess
import time
import urllib.request
from pathlib import Path

import charte

OLLAMA = "http://127.0.0.1:11434/api/chat"
JUGE = "gemma4:26b"
# Réglages du juge, mesurés le 13/11 sur le banc « design contre lui-même / ancienne appli » :
#  - température 0 ou 0,1 + réflexion → Gemma 4 tourne en rond jusqu'à remplir son contexte (réponse vide) ;
#  - réflexion coupée → rapide mais ne distingue plus rien (4/10 partout) ;
#  - échantillonnage recommandé Gemma (1,0 / 0,95 / 64) + graine fixe → réponse IDENTIQUE au caractère près d'un passage
#    à l'autre (même entrée = même note) et pas de boucle.
OPTIONS_JUGE = {"num_ctx": 16384, "temperature": 1.0, "top_p": 0.95, "top_k": 64, "seed": 42, "num_predict": 7000}  # 16k comme avant : 32k chargeait trop la mémoire à côté d Halogen (incident du 13/11 19:01)
IMAGE_MAX_KO = 100
GENERIQUES = {"system-ui", "sans-serif", "serif", "monospace", "-apple-system", "blinkmacsystemfont", "segoe ui", "roboto",
              "arial", "helvetica", "helvetica neue", "ui-sans-serif", "ui-serif", "ui-monospace", "inherit", "initial",
              "times new roman", "georgia", "courier new", "noto sans", "liberation sans", "dejavu sans", "cantarell"}

CAPTURE_REVUE_JS = r"""
const { chromium } = require(process.argv[2]);
(async () => {
  const [, , , cible, sortie, attente] = process.argv;
  const nav = await chromium.launch({ executablePath: process.env.CHROMIUM, headless: true, args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader'] });
  const res = {};
  for (const [nom, vp, mobile] of [['bureau', { width: 1440, height: 900 }, false], ['telephone', { width: 390, height: 844 }, true]]) {
    const p = await nav.newPage({ viewport: vp, deviceScaleFactor: mobile ? 2 : 1, isMobile: mobile, hasTouch: mobile });
    const err = []; p.on('pageerror', e => err.push(String(e))); p.on('console', m => m.type() === 'error' && err.push(m.text()));
    try { await p.goto(cible, { waitUntil: 'load', timeout: 30000 }); } catch (e) { err.push(String(e)); }
    await p.waitForTimeout(+attente || 2000);
    await p.screenshot({ path: sortie + '-' + nom + '.png', fullPage: !mobile });
    const m = await p.evaluate(() => {
      const vis = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none' && +s.opacity > 0.05; };
      const fond = el => { for (let e = el; e; e = e.parentElement) { const s = getComputedStyle(e);
          if (s.backgroundImage && s.backgroundImage !== 'none') return { img: true };
          const v = (s.backgroundColor.match(/[\d.]+/g) || []).map(Number);
          if (v.length >= 3 && (v.length < 4 || v[3] > 0.6)) return { c: s.backgroundColor }; }
        return { c: 'rgb(255, 255, 255)' }; };
      const textes = []; const vus = new Set();
      const w = document.createTreeWalker(document.body || document.documentElement, NodeFilter.SHOW_TEXT);
      while (w.nextNode() && textes.length < 400) {
        const t = w.currentNode.textContent.trim(); const el = w.currentNode.parentElement;
        if (!t || !el || vus.has(el) || !vis(el) || ['SCRIPT', 'STYLE', 'NOSCRIPT'].includes(el.tagName)) continue;
        vus.add(el); const s = getComputedStyle(el); const f = fond(el);
        textes.push({ t: t.slice(0, 50), couleur: s.color, fond: f.c || null, fond_image: !!f.img,
          police: s.fontFamily.split(',')[0].replace(/["']/g, '').trim(), taille: parseFloat(s.fontSize), poids: +s.fontWeight || 400 });
      }
      const imgs = [...document.images].filter(vis).map(i => ({ src: i.currentSrc || i.src, nat: [i.naturalWidth, i.naturalHeight],
        aff: [Math.round(i.getBoundingClientRect().width), Math.round(i.getBoundingClientRect().height)] }));
      const res = performance.getEntriesByType('resource').filter(r => /\.(png|jpe?g|webp|gif|avif)(\?|$)/i.test(r.name))
        .map(r => ({ src: r.name, octets: r.decodedBodySize || r.transferSize || 0 }));
      return { textes, imgs, res, largeur_page: document.documentElement.scrollWidth, largeur_vue: window.innerWidth };
    }).catch(e => ({ erreur: String(e) }));
    res[nom] = { erreurs: err.slice(0, 10), mesures: m };
    await p.close();
  }
  await nav.close(); console.log(JSON.stringify(res));
})();
"""


def _rgb_hex(c: str | None) -> str | None:
    if not c:
        return None
    v = re.findall(r"[\d.]+", c)
    if len(v) < 3:
        return None
    return "#" + "".join(f"{min(255, round(float(x))):02x}" for x in v[:3])


def _dist(a: str, b: str) -> float:
    return sum((int(a[i:i + 2], 16) - int(b[i:i + 2], 16)) ** 2 for i in (1, 3, 5)) ** 0.5


def capturer(cible: str, sortie: Path, node_pw: Path, chromium: Path) -> dict:
    if not cible.startswith(("http://", "https://", "file://")):
        p = Path(cible).expanduser()
        if p.is_dir():
            p = next((c for c in [p / "index.html", p / "app/index.html", p / "public/index.html", *sorted(p.rglob("index.html"))]
                      if c.is_file() and "node_modules" not in c.parts), p / "index.html")
        cible = p.resolve().as_uri()
    js = sortie.parent / "capture_revue.js"
    js.write_text(CAPTURE_REVUE_JS)
    r = subprocess.run(["node", str(js), str(node_pw), cible, str(sortie), "2000"], capture_output=True, text=True,
                       timeout=240, env={"PATH": "/usr/bin:/bin:/usr/local/bin", "CHROMIUM": str(chromium), "HOME": str(Path.home())})
    if r.returncode:
        raise RuntimeError("capture de l'appli impossible : " + (r.stderr or r.stdout)[-400:])
    return json.loads(r.stdout.strip().splitlines()[-1])


def polices_charte(texte: str) -> set[str]:
    moteur, partagee = charte.separer(texte)
    out = {m.split(",")[0].strip().strip("'\"").lower() for m in re.findall(r"fontFamily:\s*\"?([^\"\n]+)", moteur)}
    out |= {m.split(",")[0].strip().strip("'\"").lower() for m in re.findall(r"(?:display|ui|body|heading|mono)\s*:\s*\"?([^\"\n]+)", moteur)}
    sec = charte.lire_sections(partagee).get("Typographie", "")
    out |= {p.lower() for p in re.findall(r"\*\*([^*]+)\*\*", sec)}
    m = re.search(r"Google Fonts : (.+)", sec)
    if m:
        out |= {x.strip().lower() for x in m[1].split(",")}
    return {p for p in out if p and p not in GENERIQUES}


def palette_charte(texte: str) -> set[str]:
    moteur, partagee = charte.separer(texte)
    pal = set(charte.jetons_couleur(moteur).values())
    if not pal:
        pal = {h for h in (charte._hex(c) for c in re.findall(r"`(#[0-9a-fA-F]{3,8}|rgba?\([^)]+\))`",
                                                               charte.lire_sections(partagee).get("Palette (jetons du code)", ""))) if h}
    return pal


def mesurer(cap: dict, texte_charte: str, dossier_appli: Path | None) -> list[dict]:
    """Écarts MESURÉS (chiffres) dans la page rendue."""
    ecarts = []
    pal = palette_charte(texte_charte)
    pol = polices_charte(texte_charte)
    for ecran in ("bureau", "telephone"):
        c = cap.get(ecran, {})
        m = c.get("mesures") or {}
        for e in c.get("erreurs", [])[:3]:
            ecarts.append({"ecran": ecran, "element": "console", "attendu": "aucune erreur", "constate": e[:200], "gravite": "grave", "mesure": True})
        if ecran == "telephone" and m.get("largeur_page", 0) > m.get("largeur_vue", 9999) + 2:
            ecarts.append({"ecran": ecran, "element": "page entière", "attendu": f"largeur {m['largeur_vue']} px (rien ne déborde)",
                           "constate": f"la page fait {m['largeur_page']} px : défilement horizontal", "gravite": "grave", "mesure": True})
        faibles = []
        couleurs: dict[str, int] = {}
        polices: dict[str, int] = {}
        for t in m.get("textes", []):
            hc, hf = _rgb_hex(t.get("couleur")), _rgb_hex(t.get("fond"))
            if hc:
                couleurs[hc] = couleurs.get(hc, 0) + 1
            if hf:
                couleurs[hf] = couleurs.get(hf, 0) + 1
            if t.get("police"):
                polices[t["police"]] = polices.get(t["police"], 0) + 1
            if hc and hf and not t.get("fond_image"):
                r = charte.contraste(hc, hf)
                grand = t.get("taille", 0) >= 24 or (t.get("taille", 0) >= 18.66 and t.get("poids", 400) >= 700)
                seuil = 3 if grand else 4.5
                if r < seuil:
                    faibles.append((r, t, hc, hf, seuil))
        faibles.sort(key=lambda x: x[0])
        for r, t, hc, hf, seuil in faibles[:5]:
            ecarts.append({"ecran": ecran, "element": f"texte « {t['t']} »", "attendu": f"contraste ≥ {seuil}:1",
                           "constate": f"{r}:1 ({hc} sur {hf}, {t.get('taille')} px)", "gravite": "grave" if r < 3 else "moyen",
                           "mesure": True, "_paire": [hc, hf]})
        if len(faibles) > 5:
            ecarts.append({"ecran": ecran, "element": "contrastes", "attendu": "textes lisibles",
                           "constate": f"{len(faibles)} textes sous le seuil au total", "gravite": "moyen", "mesure": True,
                           "_paires": sorted({f"{hc}/{hf}" for _, _, hc, hf, _ in faibles})})
        if pal:
            hors = sorted(((n, h) for h, n in couleurs.items() if min(_dist(h, p) for p in pal) > 28), reverse=True)
            if hors:
                ecarts.append({"ecran": ecran, "element": "couleurs", "attendu": "seulement la palette du DESIGN.md",
                               "constate": "hors palette : " + ", ".join(f"{h} ×{n}" for n, h in hors[:6]), "gravite": "moyen",
                               "mesure": True, "_valeurs": {h: n for n, h in hors}})
        if pol:
            hors_p = [(n, p) for p, n in polices.items() if p.lower() not in pol and p.lower() not in GENERIQUES]
            if hors_p:
                ecarts.append({"ecran": ecran, "element": "polices", "attendu": "polices de la charte : " + ", ".join(sorted(pol)),
                               "constate": "autres polices : " + ", ".join(f"{p} ×{n}" for n, p in sorted(hors_p, reverse=True)[:4]),
                               "gravite": "moyen", "mesure": True, "_valeurs": {p: n for n, p in hors_p}})
        for i in (m.get("res") or []):
            if i.get("octets", 0) > IMAGE_MAX_KO * 1024:
                ecarts.append({"ecran": ecran, "element": f"image {Path(i['src']).name}", "attendu": f"< {IMAGE_MAX_KO} Ko",
                               "constate": f"{i['octets'] // 1024} Ko", "gravite": "moyen", "mesure": True})
    if dossier_appli and dossier_appli.is_dir():   # fichier local : les tailles réseau sont nulles, on pèse sur le disque
        vus = {e["element"] for e in ecarts}
        for f in sorted(dossier_appli.rglob("*")):
            if f.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif") and f.is_file() and \
                    not any(x in f.parts for x in ("node_modules", ".git", "design", "references", "reference", "tests", ".pilote", "revues")) and \
                    not f.name.startswith(("apercu-", "source-", "appli-", "maquette-")) and \
                    f.stat().st_size > IMAGE_MAX_KO * 1024 and f"image {f.name}" not in vus:
                ecarts.append({"ecran": "fichiers", "element": f"image {f.relative_to(dossier_appli)}", "attendu": f"< {IMAGE_MAX_KO} Ko",
                               "constate": f"{f.stat().st_size // 1024} Ko", "gravite": "moyen", "mesure": True})
    # dédoublonnage (même constat sur les deux écrans)
    out, cles = [], set()
    for e in ecarts:
        k = (e["element"], e["constate"])
        if k not in cles:
            cles.add(k)
            out.append(e)
    return out


def separer_herites(appli: list[dict], maquette: list[dict]) -> tuple[list[dict], list[dict]]:
    """Un défaut déjà présent dans la MAQUETTE n'est pas une faute du dev : il est « hérité » (à corriger dans le design)."""
    paires = {tuple(e["_paire"]) for e in maquette if e.get("_paire")} | \
             {tuple(x.split("/")) for e in maquette for x in e.get("_paires", [])}
    vals = {}
    for e in maquette:
        if e.get("_valeurs"):
            vals.setdefault((e["ecran"], e["element"]), set()).update(e["_valeurs"])
    propres, herites = [], []
    for e in appli:
        if e.get("_paire") and tuple(e["_paire"]) in paires:
            herites.append(e)
        elif e.get("_paires") and all(tuple(x.split("/")) in paires for x in e["_paires"]):
            herites.append(e)
        elif e.get("_valeurs"):
            deja = vals.get((e["ecran"], e["element"]), set())
            reste = {k: n for k, n in e["_valeurs"].items() if k not in deja}
            if not reste:
                herites.append(e)
            else:
                if len(reste) < len(e["_valeurs"]):
                    herites.append({**e, "constate": "aussi dans la maquette : " + ", ".join(k for k in e["_valeurs"] if k in deja)})
                    e = {**e, "constate": e["constate"].split(" : ")[0] + " : " + ", ".join(f"{k} ×{n}" for k, n in
                                                                                          sorted(reste.items(), key=lambda kv: -kv[1])[:6]),
                         "_valeurs": reste}
                propres.append(e)
        else:
            propres.append(e)
    return propres, herites


def _image_juge(p: Path, largeur: int, hauteur_max: int) -> str:
    from PIL import Image
    im = Image.open(p).convert("RGB")
    if im.width > largeur:
        im = im.resize((largeur, round(im.height * largeur / im.width)))
    if im.height > hauteur_max:
        im = im.crop((0, 0, im.width, hauteur_max))
    b = io.BytesIO()
    im.save(b, "PNG")
    return base64.b64encode(b.getvalue()).decode()


CONSIGNE_JUGE = """Tu es le RELECTEUR DESIGN d'une équipe : un directeur artistique exigeant. Tu ne lis pas le code : tu compares
l'APPLI RENDUE à sa MAQUETTE validée et à la charte DESIGN.md.

Images, dans l'ordre :
 1. MAQUETTE — bureau      2. APPLI — bureau
 3. MAQUETTE — téléphone   4. APPLI — téléphone
(les longues pages sont coupées en bas ; les textes et valeurs peuvent différer : c'est la PRÉSENTATION qui doit correspondre)

Charte DESIGN.md (extrait) :
{charte}

Écarts déjà MESURÉS par l'outil (chiffres exacts, ne les recompte pas) :
{mesures}

Compare : couleurs et ambiance, typographie (familles, tailles, graisses, hiérarchie), espacements et alignements, formes
(arrondis, ombres), composants (boutons, cartes, champs, puces), images et illustrations, éléments manquants ou en trop,
version téléphone (ordre, lisibilité, rien de coupé).
RÈGLES :
- Un ÉCART est une DIFFÉRENCE entre l'image de l'APPLI et celle de la MAQUETTE. Ce qui est pareil dans les deux n'est JAMAIS
  un écart, même si tu le trouves discutable : mets ces critiques du design lui-même dans "remarques_design".
- Tu décris chaque écart (élément, attendu, constaté) mais tu ne donnes JAMAIS de code ni de correction : le dev corrige.
- « grave » = un utilisateur verrait tout de suite que ce n'est pas le design validé.

Réponds UNIQUEMENT en JSON :
{{"verdict": "VALIDE" | "A_CORRIGER", "note": 0-10,
  "ecarts": [{{"ecran": "bureau" | "telephone", "element": "…", "attendu": "…", "constate": "…", "gravite": "grave" | "moyen" | "mineur"}}],
  "conforme": ["ce qui correspond bien, en quelques mots"],
  "remarques_design": ["défauts présents AUSSI dans la maquette (à revoir dans le design, pas par le dev)"]}}
verdict = "A_CORRIGER" dès qu'il y a un écart grave."""


def memoire_libre_go() -> float:
    for l in Path("/proc/meminfo").read_text().splitlines():
        if l.startswith("MemAvailable:"):
            return int(l.split()[1]) / 1e6
    return 0.0


def juger(maquettes: list[Path], appli: list[Path], texte_charte: str, ecarts_mesures: list[dict]) -> dict:
    """Avis de Gemma 4. Fail-closed : réponse absente/illisible/incomplète → {"lisible": False}, jamais un « VALIDE » par défaut."""
    if memoire_libre_go() < 22:
        return {"lisible": False, "raison": f"mémoire insuffisante pour le juge ({memoire_libre_go():.0f} Go libres)"}
    ordre = [maquettes[0], appli[0], maquettes[1], appli[1]]
    images = [_image_juge(p, 1024 if i < 2 else 512, 1600 if i < 2 else 1100) for i, p in enumerate(ordre)]
    mes = "\n".join(f"- [{e['ecran']}] {e['element']} : attendu {e['attendu']} ; constaté {e['constate']}" for e in ecarts_mesures[:14]) or "(aucun)"
    texte = CONSIGNE_JUGE.format(charte=charte.resume_pour_consigne(texte_charte, 5000), mesures=mes)
    avis, erreurs, graine, votes = [], [], OPTIONS_JUGE["seed"], 2
    while len(avis) < votes and graine < OPTIONS_JUGE["seed"] + votes + 2:
        corps = json.dumps({"model": JUGE, "stream": False, "format": "json", "think": True, "keep_alive": "3m",
                            "options": {**OPTIONS_JUGE, "seed": graine},
                            "messages": [{"role": "user", "content": texte, "images": images}]}).encode()
        graine += 1
        try:
            req = urllib.request.Request(OLLAMA, data=corps, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=600) as r:
                rep = json.loads(r.read())
            if rep.get("done_reason") == "length":
                raise ValueError("le juge a tourné en rond jusqu'à la limite de longueur")
            d = json.loads(rep["message"].get("content", ""))
            if d.get("verdict") not in ("VALIDE", "A_CORRIGER") or not isinstance(d.get("ecarts"), list):
                raise ValueError(f"réponse incomplète du juge : {str(d)[:160]}")
            d["ecarts"] = [e for e in d["ecarts"] if isinstance(e, dict) and e.get("element")]
            avis.append(d)
        except Exception as e:  # noqa: BLE001
            erreurs.append(str(e)[:120])
        if len(avis) == 2 and votes == 2 and avis[0]["verdict"] != avis[1]["verdict"]:
            votes = 3                                          # désaccord : un 3e juré départage
    if not avis:
        return {"lisible": False, "raison": "le juge n'a pas pu rendre un avis lisible : " + "; ".join(erreurs)}
    n_valide = sum(a["verdict"] == "VALIDE" for a in avis)
    if n_valide >= 2 and n_valide * 2 > len(avis):
        majo = "VALIDE"
    elif len(avis) - n_valide >= 1 and (len(avis) - n_valide) * 2 >= len(avis):
        majo = "A_CORRIGER"
    else:                                                      # un seul « VALIDE » lisible : pas assez sûr
        return {"lisible": False, "raison": f"pas de majorité sûre ({n_valide} VALIDE sur {len(avis)} avis lisibles)"}
    d = dict(next(a for a in avis if a["verdict"] == majo))
    notes = [a.get("note") for a in avis if isinstance(a.get("note"), (int, float))]
    d.update(verdict=majo, lisible=True, accord=f"{sum(a['verdict'] == majo for a in avis)}/{len(avis)}", notes=notes,
             note=round(sum(notes) / len(notes), 1) if notes else d.get("note"))
    return d


def rapport(r: dict) -> str:
    v = {"VALIDE": "✅ VALIDÉ", "A_CORRIGER": "❌ À CORRIGER", "INDETERMINE": "⚠️ INDÉTERMINÉ (le juge n'a pas pu lire : rien n'est validé)"}[r["verdict"]]
    l = [f"# Revue de design — tour {r['tour']} — {v}", "",
         f"Design de référence `{r['design']}` · appli `{r['appli']}` · jury {JUGE} (2 avis, un 3e en cas de désaccord) · {r['duree_s']} s", ""]
    if r.get("note") is not None:
        l.append(f"Note du jury : {r['note']}/10 (jurés : {r.get('notes_jures')}, accord sur le verdict {r.get('accord')})\n")
    if r.get("raison_juge"):
        l.append(f"Juge : {r['raison_juge']}\n")
    for titre, cle in (("Écarts mesurés (chiffres)", "ecarts_mesures"), ("Écarts vus par le juge", "ecarts_juge")):
        if r.get(cle):
            l.append(f"## {titre}")
            for e in r[cle]:
                l.append(f"- **{e.get('gravite', '?').upper()}** [{e.get('ecran', '?')}] {e.get('element')} — attendu : {e.get('attendu')} ; "
                         f"constaté : {e.get('constate')}")
            l.append("")
    if r.get("herites_du_design"):
        l.append("## Défauts déjà présents dans la maquette (à corriger dans le DESIGN, pas par le dev)")
        for e in r["herites_du_design"]:
            l.append(f"- [{e.get('ecran')}] {e.get('element')} — {e.get('constate')}")
        l.append("")
    if r.get("remarques_design"):
        l.append("## Remarques du juge sur le design lui-même (non comptées contre le dev)")
        l += [f"- {x}" for x in r["remarques_design"][:8]]
        l.append("")
    if r.get("conforme"):
        l.append("## Conforme\n" + "\n".join(f"- {c}" for c in r["conforme"][:10]) + "\n")
    l.append("_Le relecteur décrit, il ne corrige pas : au dev de corriger, puis de relancer design_revue._")
    return "\n".join(l)


def faire_revue(rid: str, design_id: str, dossier_design: Path, appli: str, dossier_revue: Path, tour: int,
                node_pw: Path, chromium: Path, page_design: str = "design.html") -> dict:
    t0 = time.time()
    dossier_revue.mkdir(parents=True, exist_ok=True)
    texte_charte = (dossier_design / "DESIGN.md").read_text(errors="replace") if (dossier_design / "DESIGN.md").is_file() else ""
    maquettes = [dossier_design / "apercu-bureau.png", dossier_design / "apercu-telephone.png"]
    if not all(m.is_file() for m in maquettes):
        raise RuntimeError("maquettes du design introuvables (apercu-bureau.png / apercu-telephone.png)")
    cap = capturer(appli, dossier_revue / "appli", node_pw, chromium)
    captures = [dossier_revue / "appli-bureau.png", dossier_revue / "appli-telephone.png"]
    p = Path(appli).expanduser()
    mesures = mesurer(cap, texte_charte, p if p.is_dir() else (p.parent if p.is_file() else None))
    herites = []
    page = dossier_design / page_design
    cache = dossier_design / "revues" / "_maquette" / "mesures.json"
    if page.is_file():
        try:
            if not cache.is_file():
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_text(json.dumps(capturer(str(page), cache.parent / "maquette", node_pw, chromium)))
            mesures, herites = separer_herites(mesures, mesurer(json.loads(cache.read_text()), texte_charte, None))
        except Exception as e:  # noqa: BLE001 — sans mesure de la maquette, tout est compté à l'appli (plus strict)
            herites = [{"ecran": "-", "element": "maquette", "attendu": "mesurable", "constate": f"non mesurée : {e}"[:200],
                        "gravite": "mineur"}]
    avis = juger(maquettes, captures, texte_charte, mesures)
    graves_mes = [e for e in mesures if e["gravite"] == "grave"]
    if not avis.get("lisible"):
        verdict = "INDETERMINE"
    elif avis["verdict"] == "VALIDE" and not graves_mes and not any(e.get("gravite") == "grave" for e in avis["ecarts"]):
        verdict = "VALIDE"
    else:
        verdict = "A_CORRIGER"
    r = {"revue": rid, "design": design_id, "appli": appli, "tour": tour, "verdict": verdict, "note": avis.get("note"),
         "verdict_juge": avis.get("verdict"), "accord": avis.get("accord"), "notes_jures": avis.get("notes"),
         "ecarts_mesures": [{k: v for k, v in e.items() if not k.startswith("_")} for e in mesures],
         "herites_du_design": [{k: v for k, v in e.items() if not k.startswith("_")} for e in herites],
         "ecarts_juge": avis.get("ecarts", []), "conforme": avis.get("conforme", []),
         "remarques_design": avis.get("remarques_design", []),
         "raison_juge": avis.get("raison"), "captures": [str(c) for c in captures], "maquettes": [str(m) for m in maquettes],
         "duree_s": round(time.time() - t0)}
    (dossier_revue / "revue.json").write_text(json.dumps(r, ensure_ascii=False, indent=1))
    (dossier_revue / "revue.md").write_text(rapport(r))
    return r
