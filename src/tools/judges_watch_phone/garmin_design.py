"""Phase DESIGN d'une appli Garmin : maquette de chaque écran par l'outil Design (Open CoDesign + Qwen),
puis rendu de chaque écran en PNG à la taille exacte de la montre, dans <projet>/design/.

Ces images deviennent la RÉFÉRENCE : les étapes d'interface doivent les reproduire, et le second regard
(Gemma 4) compare les captures du simulateur à la maquette."""
import json
import re
import shutil
import subprocess
import time
from pathlib import Path

import requests

DESIGN_URL = "http://127.0.0.1:8019"
CLE_FICHIER = Path.home() / "scripts/design_mcp/.cle_mcpo"
DEVICES = Path.home() / ".Garmin/ConnectIQ/Devices"
NODE_PW = Path.home() / "scripts/recopie/node_modules/playwright-core"
CHROMIUM = next(iter(sorted((Path.home() / ".cache/ms-playwright").glob("chromium-*/chrome-linux*/chrome"))), None)
DUREE_MAX_S = 100 * 60

RENDU_JS = r"""
const { chromium } = require(process.argv[2]);
(async () => {
  const [, , , cible, dossier, taille] = process.argv;
  const nav = await chromium.launch({ executablePath: process.env.CHROMIUM, headless: true, args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader'] });
  const p = await nav.newPage({ viewport: { width: 1600, height: 1200 }, deviceScaleFactor: 1 });
  const err = []; p.on('pageerror', e => err.push(String(e)));
  await p.goto(cible, { waitUntil: 'load', timeout: 60000 });
  await p.waitForTimeout(2500);
  const ecrans = await p.$$('.ecran, [data-ecran]');
  const sortie = [];
  let i = 0;
  for (const e of ecrans) {
    i++;
    const nom = ((await e.getAttribute('data-nom')) || (await e.getAttribute('data-ecran')) || ('ecran' + i)).toLowerCase().replace(/[^a-z0-9]+/g, '-').slice(0, 40);
    const f = dossier + '/' + String(i).padStart(2, '0') + '-' + nom + '.png';
    await e.scrollIntoViewIfNeeded();
    const bb = await e.boundingBox();
    await e.screenshot({ path: f });
    sortie.push({ fichier: f, nom, largeur: bb ? Math.round(bb.width) : 0, hauteur: bb ? Math.round(bb.height) : 0 });
  }
  if (!sortie.length) { const f = dossier + '/00-page.png'; await p.screenshot({ path: f, fullPage: true }); sortie.push({ fichier: f, nom: 'page', largeur: 0, hauteur: 0 }); }
  await nav.close(); console.log(JSON.stringify({ ecrans: sortie, erreurs: err.slice(0, 5) }));
})();
"""


def _cle() -> str:
    for l in CLE_FICHIER.read_text().splitlines():
        if l.startswith("DESIGN_CLE="):
            return l.split("=", 1)[1].strip()
    raise RuntimeError("clé de l'outil Design introuvable")


def _appel(outil: str, **kw) -> dict:
    r = requests.post(f"{DESIGN_URL}/{outil}", json=kw, headers={"Authorization": f"Bearer {_cle()}"}, timeout=60)
    r.raise_for_status()
    d = r.json()
    return json.loads(d) if isinstance(d, str) else d


def gabarit(appareil: str) -> dict:
    s = json.loads((DEVICES / appareil / "simulator.json").read_text())
    disp = s.get("display", {})
    loc = disp.get("location", {})
    polices = {}
    for fs in s.get("fonts", [])[:1]:
        for f in fs.get("fonts", []):
            m = re.search(r"_(\d+)B?$", f["filename"])
            if m and not f["name"].startswith(("system", "glance", "simExt")):
                polices["FONT_" + re.sub(r"([a-z])([A-Z])", r"\1_\2", f["name"]).upper()] = int(m[1])
    return {"largeur": loc.get("width", 454), "hauteur": loc.get("height", 454), "forme": disp.get("shape", "round"),
            "tactile": bool(disp.get("isTouch")), "polices": polices}


def consigne(demande: str, appareil: str, nom_appli: str) -> str:
    g = gabarit(appareil)
    W, H = g["largeur"], g["hauteur"]
    rond = g["forme"] == "round"
    pol = ", ".join(f"{k} = {v}px" for k, v in g["polices"].items())
    return f"""Design de l'appli de MONTRE GARMIN « {nom_appli} » ({appareil}, écran {'ROND' if rond else 'rectangulaire'} {W}×{H} px, AMOLED, {'tactile + ' if g['tactile'] else ''}5 boutons).

{demande}

CONTRAINTES DE FORMAT (impératives — la maquette sera reproduite pixel près en Monkey C) :
- Une seule page HTML. CHAQUE écran de l'appli est un élément `<section class="ecran" data-nom="nom-court">` de EXACTEMENT {W}×{H} px,
  {'border-radius:50%; ' if rond else ''}overflow:hidden; fond noir #000. Place les écrans en grille, avec leur nom en légende HORS de la section.
- Montre TOUS les écrans et états importants : accueil / menus / listes (avec un élément sélectionné) / saisie / résultat / erreur / aide.
- Polices : uniquement Roboto (sans-serif condensé pour les grands chiffres). Tailles AUTORISÉES seulement : {pol}.
  Le texte le plus petit lisible au poignet = {min(g['polices'].values()) if g['polices'] else 21}px.
- Primitives seulement : texte, rectangles (arrondis ou non), cercles, arcs, lignes, aplats de couleur. Pas de dégradé, pas d'ombre,
  pas de flou, pas d'image, pas d'emoji. Couleurs franches à fort contraste sur noir.
- {'ZONE SÛRE : tout texte doit tenir dans le cercle ; la largeur utilisable à la hauteur y vaut 2·√(r²−(y−r)²) (r = ' + str(W // 2) + ' px) : rien près des bords en haut et en bas.' if rond else 'Marges de 8 px minimum.'}
- Interligne : chaque ligne de texte occupe au moins la hauteur de sa police + 4 px. Aucun chevauchement. Au plus 5 lignes de liste visibles.
- Pas de barre d'état, pas d'heure, pas de cadran : seulement l'écran de l'appli.
Livre aussi, sous la grille, un court « guide de style » texte : couleurs (hex), taille de police de chaque type d'élément, hauteur de ligne, marges."""


def maquette(projet: Path, demande: str, appareil: str, nom_appli: str, continuer=lambda: True, journal=print) -> str:
    """Bloquant : lance le design, attend la fin, rend chaque écran en PNG dans projet/design/. Renvoie le compte rendu."""
    job = _appel("design_creer", demande=consigne(demande, appareil, nom_appli), moteur="fixe", titre=f"Garmin — {nom_appli}")
    did = job.get("design")
    if not did:
        return f"Design impossible : {job}"
    journal(f"design {did} lancé")
    debut = time.time()
    etat = {}
    while time.time() - debut < DUREE_MAX_S:
        time.sleep(30)
        continuer()
        etat = _appel("design_etat", design=did)
        if etat.get("etat") in ("termine", "erreur"):
            break
    if etat.get("etat") != "termine":
        return f"Design {did} non terminé ({etat.get('etat')}) : {etat.get('erreur') or 'délai dépassé'}"
    page = next((Path(f) for f in etat.get("fichiers", []) if f.endswith(".html")), None)
    if not page:
        return f"Design {did} terminé sans page HTML : {etat}"
    dest = projet / "design"
    dest.mkdir(exist_ok=True)
    # Ne JAMAIS effacer design/ : il contient la maquette précédente, DESIGN.md et les références de l'utilisateur.
    # L'ancienne maquette (écrans NN-*.png, maquette.html, INDEX.json) est rangée dans design/archives/<date>/.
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
    js = dest.parent / ".rendu_design.js"
    js.write_text(RENDU_JS)
    try:
        r = subprocess.run(["node", str(js), str(NODE_PW), (dest / "maquette.html").resolve().as_uri(), str(dest), "x"],
                           capture_output=True, text=True, timeout=240,
                           env={"PATH": "/usr/bin:/bin:/usr/local/bin", "CHROMIUM": str(CHROMIUM), "HOME": str(Path.home())})
    finally:
        js.unlink(missing_ok=True)
    if r.returncode:
        return f"Rendu des écrans impossible : {(r.stderr or r.stdout)[-600:]}"
    res = json.loads(r.stdout.strip().splitlines()[-1])
    g = gabarit(appareil)
    lignes = [f"✅ Maquette livrée (design {did}) : {len(res['ecrans'])} écran(s) dans design/ — page complète design/maquette.html.",
              f"Lien de la maquette pour l'utilisateur : {etat.get('page_url') or ''}"]
    for e in res["ecrans"]:
        taille_ok = (e["largeur"], e["hauteur"]) == (g["largeur"], g["hauteur"])
        lignes.append(f"  - {Path(e['fichier']).relative_to(projet)} ({e['largeur']}×{e['hauteur']}{'' if taille_ok or not e['largeur'] else ' ⚠️ PAS à la taille de la montre'})")
    if res["ecrans"] and res["ecrans"][0]["nom"] == "page":
        lignes.append("⚠️ Aucun élément .ecran trouvé : la maquette n'est qu'une page entière. Retouche-la si besoin.")
    lignes.append("ENSUITE : regarde chaque image (lire la maquette = les fichiers PNG), écris design/DESIGN.md : pour CHAQUE écran, "
                  "la liste des éléments avec police (nom Graphics.FONT_*), couleur hex, x/y ou règle de placement, hauteur de ligne. "
                  "Les étapes d'interface reproduiront ces maquettes et seront comparées à elles.")
    if (dest / "CHARTE.md").is_file():
        lignes.append("design/CHARTE.md = charte partagée de l'outil Design (jetons de couleur et de police, contrastes MESURÉS, règles "
                      "fixes) : ton DESIGN.md s'y réfère (ne recopie pas les jetons) ; couleurs et polices uniquement de la charte.")
    (dest / "INDEX.json").write_text(json.dumps({"design": did, "ecrans": res["ecrans"], "lien": etat.get("page_url")}, ensure_ascii=False, indent=1))
    return "\n".join(lignes)


def images_maquette(projet: Path) -> list[Path]:
    d = projet / "design"
    return sorted(p for p in d.glob("[0-9][0-9]-*.png")) if d.is_dir() else []
