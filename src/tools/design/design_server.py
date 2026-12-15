#!/usr/bin/env python3
"""Serveur MCP « Design » : Qwen redessine une application (ou crée un design) avec l'un de deux ateliers libres,
qu'il choisit selon la demande :
  - « fixe »  → Open CoDesign (~/apps/design/open-codesign) : refonte complète d'une appli, écrans, charte, sans animation
                 (ou effets légers de survol) ; moteur appelé en script (apps/cli/src/qwen_design.ts) ;
  - « anime » → Open Design (~/apps/design/open-design, service 127.0.0.1:7456) : animations CSS/GSAP, en-têtes animés,
                 vidéo MP4 (HyperFrames) ; lancé par son API REST (agent OpenCode).
Les deux appellent Qwen directement (Halogen, http://127.0.0.1:8731/v1) : aucune clé, aucun service en ligne.

Chaque design est une création ordinaire (creation_mcp/jobs/<id>.json, type « design ») : captures PNG (bureau + téléphone)
+ page HTML interactive. Le gardien la suit comme les images (relance auto de Qwen, ntfy avec l'aperçu, page téléphone).
"""
import json
import queue
import re
import shutil
import subprocess
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

import requests
from mcp.server.mcpserver import MCPServer

import charte
import revue

ORCH_PUBLIC = "http://localhost:9090"
QWEN_BASE = "http://127.0.0.1:8731/v1"
QWEN_MODELE = "halogen-qwen3.8-flash-next"
OD = "http://127.0.0.1:7456"
CODESIGN = Path.home() / "apps/design/open-codesign"
JOBS = Path.home() / "scripts/creation_mcp/jobs"
RESULTATS = Path.home() / "scripts/creation_mcp/resultats"
ESPACES = Path.home() / "workspace/designs"
ACTIF = Path(__file__).with_name("actif.json")      # lu par l'ordonnanceur des entraînements (Qwen occupé)
CHROMIUM = next(iter(sorted((Path.home() / ".cache/ms-playwright").glob("chromium-*/chrome-linux*/chrome"))), None)
NODE_PW = Path.home() / "scripts/recopie/node_modules/playwright-core"
DUREE_MAX_S = 2 * 3600

ESPACES.mkdir(parents=True, exist_ok=True)
mcp = MCPServer("design")
FILE: "queue.Queue[str]" = queue.Queue()

MOTS_ANIME = re.compile(r"anim|transition|mouvement|motion|gsap|vid[ée]o|mp4|parallax|défil|scroll.?trigger|effet|"
                        r"rebond|bounce|fondu|glisse|micro.?interaction|lottie|boucle|loop", re.I)


# ───────────────────────────── Travaux (même format que l'outil Création) ─────────────────────────────
def _sauver(job: dict) -> None:
    t = JOBS / (job["id"] + ".json.tmp")
    t.write_text(json.dumps(job, ensure_ascii=False, indent=1))
    t.replace(JOBS / (job["id"] + ".json"))


def _charger(jid: str) -> dict | None:
    p = JOBS / (Path(jid.partition("#")[0]).name + ".json")
    return json.loads(p.read_text()) if p.exists() else None


def _actif(n: int) -> None:
    ACTIF.write_text(json.dumps({"en_cours": n, "maj": time.time()}))


def _lien(jid: str) -> str:
    return f"{ORCH_PUBLIC}/creation/voir/{jid}"


# ───────────────────────────── Captures (Chromium sans tête) ─────────────────────────────
CAPTURE_JS = r"""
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
"""


def _capturer(cible: str, sortie: Path, attente_ms: int = 1500) -> dict:
    """Capture bureau (page entière) + téléphone d'une URL ou d'un fichier HTML → <sortie>-bureau.png / -telephone.png."""
    if not cible.startswith(("http://", "https://", "file://")):
        cible = Path(cible).resolve().as_uri()
    js = Path(__file__).with_name("capture.js")
    js.write_text(CAPTURE_JS)
    r = subprocess.run(["node", str(js), str(NODE_PW), cible, str(sortie), str(attente_ms)], capture_output=True, text=True,
                       timeout=180, env={"PATH": "/usr/bin:/bin:/usr/local/bin", "CHROMIUM": str(CHROMIUM), "HOME": str(Path.home())})
    if r.returncode:
        raise RuntimeError("capture impossible : " + (r.stderr or r.stdout)[-400:])
    return json.loads(r.stdout.strip().splitlines()[-1])


def _lire_source(source: str, dossier: Path) -> tuple[list[Path], str]:
    """Appli existante à redessiner : captures + extrait de son code (dossier) ou de son texte (URL)."""
    if not source:
        return [], ""
    p = Path(source).expanduser()
    entree = source
    extrait = ""
    if p.is_dir():
        cands = [p / "index.html", *sorted(p.rglob("index.html"))]
        entree = str(next((c for c in cands if c.is_file()), ""))
        morceaux = []
        for f in sorted(p.rglob("*")):
            if f.is_file() and f.suffix.lower() in (".html", ".css", ".js", ".jsx", ".tsx", ".vue", ".svelte") and \
                    not any(x in f.parts for x in ("node_modules", "dist", "build", ".git")) and f.stat().st_size < 150_000:
                morceaux.append(f"--- {f.relative_to(p)} ---\n{f.read_text(errors='replace')[:12000]}")
            if sum(map(len, morceaux)) > 60_000:
                break
        extrait = "\n\n".join(morceaux)
    elif p.is_file():
        entree = str(p)
        extrait = p.read_text(errors="replace")[:60_000]
    images = []
    if entree:
        rel = _capturer(entree, dossier / "source", 2000)
        images = [dossier / "source-bureau.png", dossier / "source-telephone.png"]
        if not extrait:
            extrait = rel["bureau"]["texte"]
    return [i for i in images if i.is_file()], extrait


# ───────────────────────────── Les deux moteurs ─────────────────────────────
def _consigne(job: dict, extrait: str) -> str:
    base = job["demande"]
    if job.get("source"):
        base += ("\n\nAPPLICATION EXISTANTE À REDESSINER (captures jointes : source-bureau.png et source-telephone.png). "
                 "Redessine TOUTE l'application : garde chaque écran, chaque fonction, chaque texte et chaque donnée ; "
                 "change l'apparence (charte, typographie, couleurs, espacements, composants, hiérarchie) comme demandé. "
                 "Elle doit rester utilisable (boutons et champs qui marchent) et s'adapter au téléphone.")
        if extrait:
            base += "\n\nCode / contenu de l'application actuelle (extrait) :\n" + extrait[:40_000]
    if job["moteur"] == "fixe" and not job.get("animations_legeres"):
        base += "\n\nPas d'animation : seulement des transitions de survol très discrètes si utiles."
    ch = job.get("charte_texte") or _charte_parent(job)
    if ch:
        base += ("\n\nCHARTE À RESPECTER (DESIGN.md partagé par toute l'équipe : jetons, typographie, personnages, règles). "
                 "Garde-la sauf ce que la demande change explicitement ; tiens DESIGN.md à jour dans l'espace :\n"
                 + charte.resume_pour_consigne(ch))
    base += ("\n\nRègles fixes : logo et icônes SANS texte dans les images (le nom est du texte HTML dans la police de la "
             "charte) ; un personnage ou une mascotte se dessine toujours d'après son image de référence ; images d'interface "
             "légères (< 100 Ko chacune).")
    return base


def _charte_parent(job: dict) -> str:
    if not job.get("parent_design"):
        return ""
    f = RESULTATS / f"design-{job['parent_design']}" / "DESIGN.md"
    return f.read_text(errors="replace") if f.is_file() else ""


def _ecrire_charte(job: dict, espace: Path, sortie: Path, page_nom: str, journal) -> None:
    """DESIGN.md partagé : charte du moteur + sections de l'équipe (gardées d'une version à l'autre) + relevés chiffrés."""
    try:
        ancien = _charte_parent(job) or job.get("charte_texte") or ""
        texte = charte.generer(job, espace, sortie, page_nom, ancien)
        (sortie / "DESIGN.md").write_text(texte)
        (espace / "DESIGN.md").write_text(texte)    # le moteur la relira à la prochaine retouche
        job["charte"] = str(sortie / "DESIGN.md")
    except Exception as e:  # noqa: BLE001 — la charte ne doit jamais faire échouer un design livré
        journal(f"DESIGN.md non écrit : {e}")


def _moteur_fixe(job: dict, espace: Path, images: list[Path], extrait: str, journal) -> Path:
    ch = job.get("charte_texte") or ""
    if ch and not (espace / "DESIGN.md").exists() and ch.lstrip().startswith("---"):
        (espace / "DESIGN.md").write_text(ch)       # format Google design.md : le moteur la prend comme « baton »
    tache = {"workspace": str(espace), "prompt": _consigne(job, extrait), "history": job.get("historique", []),
             "baseUrl": QWEN_BASE, "model": QWEN_MODELE, "images": [str(i) for i in images]}
    (espace / ".qwen").mkdir(exist_ok=True)
    (espace / ".qwen/tache.json").write_text(json.dumps(tache, ensure_ascii=False))
    p = subprocess.Popen(["node", "--import", "tsx", "--import", "./apps/cli/src/qwen_raw.mjs", "apps/cli/src/qwen_design.ts", str(espace / ".qwen/tache.json")],
                         cwd=CODESIGN, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         env={"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(Path.home()), "CHROMIUM": str(CHROMIUM)})
    debut = time.time()
    for ligne in p.stdout:
        journal(ligne.rstrip())
        if time.time() - debut > DUREE_MAX_S:
            p.kill()
            raise RuntimeError("design trop long (2 h) : arrêté")
    p.wait()
    res = json.loads((espace / ".qwen/resultat.json").read_text())
    if not res.get("ok") or not res.get("html"):
        raise RuntimeError(res.get("erreur") or "aucun design produit")
    job["message_moteur"] = (res.get("message") or "")[:3000]
    return Path(res["html"])


def _od(methode: str, chemin: str, **kw):
    r = requests.request(methode, OD + chemin, timeout=60, **kw)
    r.raise_for_status()
    return r.json() if r.content else {}


def _moteur_anime(job: dict, espace: Path, images: list[Path], extrait: str, journal) -> Path:
    try:
        requests.get(OD + "/api/health", timeout=10).raise_for_status()
    except requests.RequestException:
        raise RuntimeError("Open Design ne répond pas (service open-design, port 7456)")
    projet = job.get("projet_od") or ("qwen-" + job["id"])
    if not job.get("projet_od"):
        _od("POST", "/api/projects", json={"id": projet, "name": (job.get("titre") or job["demande"])[:60]})
        job["projet_od"] = projet
    consigne = _consigne(job, extrait)
    if images:   # l'agent travaille dans le dossier du projet : les captures y sont copiées
        racine = Path(_od("GET", f"/api/projects/{projet}").get("resolvedDir") or espace)
        (racine / "references").mkdir(parents=True, exist_ok=True)
        for i in images:
            shutil.copy2(i, racine / "references" / i.name)
        consigne += "\n\nCaptures de l'application actuelle : " + ", ".join(f"references/{i.name}" for i in images) + " (lis-les avant de commencer)."
    if job.get("video"):
        consigne += "\n\nLivre aussi une vidéo MP4 de présentation animée (HyperFrames)."
    run = _od("POST", "/api/runs", json={
        "projectId": projet, "clientRequestId": str(uuid.uuid4()), "message": consigne, "agentId": "byok-opencode",
        "model": QWEN_MODELE, "byokProvider": {"protocol": "openai", "apiKey": "", "requiresApiKey": False,
                                               "baseUrl": QWEN_BASE, "model": QWEN_MODELE}})
    rid = run["runId"]
    journal(f"run Open Design {rid}")
    debut = time.time()
    while True:
        time.sleep(15)
        e = _od("GET", f"/api/runs/{rid}")
        if e.get("status") in ("succeeded", "failed", "canceled"):
            # stratégie Open Design : un run de plan enchaîne tout seul sur un run de production → on suit la chaîne
            suivant = ((e.get("strategyTask") or {}).get("display") or {}).get("currentRunId")
            if e["status"] == "succeeded" and suivant and suivant != rid:
                rid = suivant
                journal(f"run Open Design suivant {rid}")
                continue
            break
        if time.time() - debut > DUREE_MAX_S:
            requests.post(f"{OD}/api/runs/{rid}/cancel", timeout=20)
            raise RuntimeError("design animé trop long (2 h) : arrêté")
    if e["status"] != "succeeded":
        raise RuntimeError(f"Open Design : {e.get('errorCode') or e['status']} {e.get('error') or ''}".strip())
    pages = [p for p in (e.get("artifactPaths") or []) if str(p).lower().endswith((".html", ".htm"))]
    entree = e.get("deliverableEntryFile") or (min(pages, key=lambda p: (Path(p).name != "index.html", len(p))) if pages else "index.html")
    dossier = Path(_od("GET", f"/api/projects/{projet}").get("resolvedDir") or "")
    if not dossier.is_dir():
        raise RuntimeError("dossier du projet Open Design introuvable")
    for f in dossier.rglob("*"):   # copie locale : la visionneuse ne sert que les résultats de Création
        if f.is_file() and ".git" not in f.parts:
            d = espace / f.relative_to(dossier)
            d.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, d)
    job["message_moteur"] = (e.get("summary") or "")[:3000]
    return espace / entree


def _travailler(jid: str) -> None:
    job = _charger(jid)
    espace = ESPACES / jid
    sortie = RESULTATS / f"design-{jid}"
    sortie.mkdir(parents=True, exist_ok=True)
    if job.get("parent_design"):   # retouche : on repart des fichiers du design précédent
        shutil.copytree(ESPACES / job["parent_design"], espace, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns(".qwen", "source-*.png"))
    espace.mkdir(parents=True, exist_ok=True)
    log = open(sortie / "journal.txt", "a")
    journal = lambda m: (log.write(m + "\n"), log.flush())   # noqa: E731
    job.update(etat="en_cours", debut=time.time())
    _sauver(job)
    try:
        images, extrait = _lire_source(job.get("source") or "", sortie)
        images += [Path(i) for i in job.get("references", []) if Path(i).is_file()]
        html = (_moteur_anime if job["moteur"] == "anime" else _moteur_fixe)(job, espace, images, extrait, journal)
        page = sortie / "design.html"
        shutil.copy2(html, page)
        if html.parent != espace / ".qwen":   # Open Design : la page s'appuie sur ses fichiers voisins
            shutil.copytree(html.parent, sortie / "site", dirs_exist_ok=True)
            page = sortie / "site" / html.name
        cap = _capturer(str(html), sortie / "apercu", 2500 if job["moteur"] == "anime" else 1500)
        _ecrire_charte(job, espace, sortie, str(page.relative_to(sortie)), journal)
        fichiers = [sortie / "apercu-bureau.png", sortie / "apercu-telephone.png", page]
        fichiers += sorted(espace.rglob("*.mp4"))[:3]
        job.update(etat="termine", fin=time.time(), fichiers=[str(f) for f in fichiers if f.is_file()],
                   page=str(page.relative_to(sortie)), page_url=f"{ORCH_PUBLIC}/creation/design/{jid}/{page.relative_to(sortie)}",
                   erreurs_rendu=cap["bureau"]["erreurs"] + cap["telephone"]["erreurs"], espace=str(espace))
    except Exception as e:  # noqa: BLE001
        job.update(etat="erreur", fin=time.time(), erreur=str(e)[:1500])
    finally:
        log.close()
    _sauver(job)


def _ouvrier() -> None:
    while True:
        jid = FILE.get()
        _actif(1 + FILE.qsize())
        try:
            _travailler(jid)
        finally:
            _actif(FILE.qsize())


threading.Thread(target=_ouvrier, daemon=True).start()
for _p in sorted(JOBS.glob("*.json")):   # reprise après redémarrage : les designs interrompus repartent
    try:
        _j = json.loads(_p.read_text())
    except ValueError:
        continue
    if _j.get("type") == "design" and _j.get("etat") in ("en_attente", "en_cours"):
        _j["etat"] = "en_attente"
        _sauver(_j)
        FILE.put(_j["id"])
_actif(FILE.qsize())


def _nouveau(**meta) -> dict:
    jid = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    job = {"id": jid, "type": "design", "etat": "en_attente", "cree": time.time(), "fichiers": [], "position": FILE.qsize(), **meta}
    job["modele"] = {"fixe": "Open CoDesign + Qwen", "anime": "Open Design (animé) + Qwen"}[job["moteur"]]
    job["prompt"] = job["prompt_fr"] = job["demande"][:600]
    _sauver(job)
    FILE.put(jid)
    return job


def _choisir(moteur: str, texte: str, video: bool) -> str:
    if moteur in ("fixe", "anime"):
        return moteur
    return "anime" if video or MOTS_ANIME.search(texte) else "fixe"


# ───────────────────────────── Outils ─────────────────────────────
@mcp.tool()
def design_creer(demande: str, moteur: str = "auto", source: str = "", references: list[str] | None = None,
                 video: bool = False, titre: str = "", charte: str = "") -> str:
    """Crée ou REDESSINE le design complet d'une application / page / site (maquette web interactive + captures
    bureau et téléphone). Tourne en arrière-plan (10 à 60 min) : rends le lien à l'utilisateur et attends le résultat.

    moteur — CHOISIS selon la demande :
      "fixe"  : refonte / design SANS animation (ou survols discrets) → Open CoDesign. Le cas par défaut.
      "anime" : animations voulues (transitions, apparitions, en-tête animé, micro-interactions, parallaxe,
                présentation animée, vidéo MP4) → Open Design.
      "auto"  : décide d'après les mots de la demande.
    source — appli existante à redessiner : dossier du projet (ex. ~/workspace/monappli), fichier .html ou URL.
             L'outil en prend des captures et lit son code pour garder chaque écran, fonction et texte.
    references — images d'inspiration (chemins locaux, ex. une capture envoyée par l'utilisateur).
    video — true pour obtenir aussi une vidéo MP4 de présentation (moteur « anime » imposé).
    charte — DESIGN.md à respecter : chemin d'un fichier DESIGN.md (ex. celui d'un projet) ou id d'un design précédent.
             Ses personnages, règles et jetons sont repris ; la nouvelle charte garde ses sections écrites.
    demande — en français, précise : style voulu, ambiance, couleurs, public, écrans, ce qui doit changer ou rester.
    Chaque design livre un DESIGN.md (charte partagée : jetons, contrastes mesurés, personnages, règles) — lis-le avec
    design_charte et donne-le au dev ; vérifie ensuite l'appli codée avec design_revue."""
    m = "anime" if video else _choisir(moteur, demande, video)
    texte_charte, source_charte = "", ""
    if charte:
        f = Path(charte).expanduser()
        if not f.is_file():
            f = RESULTATS / f"design-{Path(charte.partition('#')[0]).name}" / "DESIGN.md"
        if not f.is_file():
            return json.dumps({"erreur": f"charte introuvable : {charte} (chemin d'un DESIGN.md ou id de design)"}, ensure_ascii=False)
        texte_charte, source_charte = f.read_text(errors="replace")[:40_000], str(f)
    job = _nouveau(demande=demande, moteur=m, source=source, references=references or [], video=video, titre=titre,
                   charte_texte=texte_charte, charte_source=source_charte)
    return json.dumps({"design": job["id"], "moteur": m, "lien": _lien(job["id"]), "position": job["position"],
                       "consigne": "Donne ce lien à l'utilisateur. Quand le design est fini, regarde les captures "
                                   "(apercu-bureau.png, apercu-telephone.png), vérifie qu'il répond à TOUTE la demande, "
                                   "puis corrige avec design_retoucher si besoin. Le DESIGN.md livré (design_charte) est "
                                   "la référence du dev ; design_revue compare ensuite l'appli codée à ce design."},
                      ensure_ascii=False)


@mcp.tool()
def design_retoucher(design: str, consigne: str, moteur: str = "") -> str:
    """Retouche un design existant (id rendu par design_creer) : « agrandis le titre », « passe en thème sombre »,
    « ajoute une animation d'apparition aux cartes »… Repart des fichiers du design et crée une nouvelle version.
    moteur vide = le même ; mets "anime" pour ajouter des animations à un design fixe."""
    p = _charger(design)
    if not p or p.get("type") != "design":
        return json.dumps({"erreur": "design inconnu"}, ensure_ascii=False)
    m = moteur if moteur in ("fixe", "anime") else p["moteur"]
    hist = p.get("historique", []) + [{"role": "user", "content": p["demande"]},
                                      {"role": "assistant", "content": p.get("message_moteur") or "Design livré."}]
    job = _nouveau(demande=consigne, moteur=m, parent=design, parent_design=p["id"], historique=hist[-8:],
                   projet_od=p.get("projet_od") if m == "anime" else None, titre=p.get("titre", ""),
                   references=p.get("references", []), video=p.get("video", False))
    return json.dumps({"design": job["id"], "moteur": m, "lien": _lien(job["id"]), "version_de": design}, ensure_ascii=False)


@mcp.tool()
def design_etat(design: str) -> str:
    """État d'un design : en_attente / en_cours / termine / erreur, fichiers produits (captures, page HTML, vidéo),
    erreurs de rendu (console) à corriger, dossier des sources."""
    j = _charger(design)
    if not j:
        return json.dumps({"erreur": "design inconnu"}, ensure_ascii=False)
    return json.dumps({k: j.get(k) for k in ("id", "etat", "moteur", "demande", "fichiers", "erreurs_rendu", "erreur",
                                              "espace", "message_moteur", "parent", "page_url", "charte")} | {"lien": _lien(j["id"])},
                      ensure_ascii=False)


# ───────────────────────────── Charte partagée et revue de design (13/11/2026) ─────────────────────────────
def _charte_de(jid: str) -> tuple[dict | None, Path]:
    j = _charger(jid)
    return j, RESULTATS / f"design-{Path(jid.partition('#')[0]).name}" / "DESIGN.md"


@mcp.tool()
def design_charte(design: str, section: str = "", contenu: str = "", ajouter: bool = False) -> str:
    """DESIGN.md d'un design = la CHARTE PARTAGÉE (source de vérité visuelle que le dev et le relecteur lisent avant de
    travailler) : jetons du moteur (couleurs, typographie, formes), contrastes mesurés, personnages et images de
    référence, règles fixes, historique des versions.
    Sans « section » : renvoie la charte complète et son chemin (à donner au dev / à copier dans le projet).
    section + contenu : remplace cette section écrite (ou l'ajoute à la fin si ajouter=true) — ex. « Personnages et images
    de référence » (nom, fiche, chemin de l'image de référence de chaque personnage), « Règles fixes », « Direction
    artistique », ou une nouvelle section. Les sections *mesurées* (palette, contrastes…) se changent en retouchant le
    design (design_retoucher), jamais à la main."""
    j, f = _charte_de(design)
    if not j or j.get("type") != "design":
        return json.dumps({"erreur": "design inconnu"}, ensure_ascii=False)
    if j.get("etat") != "termine":
        return json.dumps({"erreur": f"design pas encore terminé (état {j.get('etat')})"}, ensure_ascii=False)
    if not f.is_file():   # design d'avant le 13/11 : on écrit sa charte maintenant
        espace = Path(j.get("espace") or ESPACES / j["id"])
        _ecrire_charte(j, espace, f.parent, j.get("page") or "design.html", lambda m: None)
        _sauver(j)
    texte = f.read_text(errors="replace")
    if section:
        try:
            texte = charte.modifier_section(texte, section, contenu, ajouter)
        except ValueError as e:
            return json.dumps({"erreur": str(e)}, ensure_ascii=False)
        f.write_text(texte)
        espace = Path(j.get("espace") or ESPACES / j["id"])
        if espace.is_dir():
            (espace / "DESIGN.md").write_text(texte)
    return json.dumps({"design": j["id"], "chemin": str(f), "charte": texte[:30_000],
                       "consigne": "Le dev reproduit cette charte ; une nouvelle couleur ou police passe d'abord par elle."},
                      ensure_ascii=False)


REVUES: dict[str, dict] = {}
_VERROU_REVUE = threading.Lock()     # un seul juge à la fois (Gemma 4 occupe ~18 Go)


def _resume_revue(r: dict) -> dict:
    base = f"{ORCH_PUBLIC}/creation/design/{r['design']}/revues/{r['revue']}"
    ecarts = r["ecarts_mesures"] + r["ecarts_juge"]
    return {"revue": r["revue"], "tour": r["tour"], "verdict": r["verdict"], "note": r.get("note"),
            "ecarts": [{k: e.get(k) for k in ("gravite", "ecran", "element", "attendu", "constate")} for e in ecarts][:24],
            "nb_ecarts": {"grave": sum(e.get("gravite") == "grave" for e in ecarts),
                          "moyen": sum(e.get("gravite") == "moyen" for e in ecarts),
                          "mineur": sum(e.get("gravite") == "mineur" for e in ecarts)},
            "conforme": r.get("conforme", [])[:8], "raison_juge": r.get("raison_juge"), "accord_jury": r.get("accord"),
            "herites_du_design": r.get("herites_du_design", [])[:8], "remarques_design": r.get("remarques_design", [])[:6],
            "captures_appli": [f"{base}/appli-bureau.png", f"{base}/appli-telephone.png"], "rapport": f"{base}/revue.md",
            "duree_s": r.get("duree_s"),
            "consigne": {"VALIDE": "Design respecté : tu peux le dire à l'utilisateur (avec le tour et la note).",
                         "A_CORRIGER": "Transmets ces écarts au dev TELS QUELS (élément, attendu, constaté) : le relecteur ne "
                                       "corrige pas. Une fois corrigé, relance design_revue (tour suivant) jusqu'à VALIDE.",
                         "INDETERMINE": "Le juge n'a pas pu lire : RIEN n'est validé. Relance design_revue plus tard ; ne "
                                        "conclus jamais « c'est conforme » sans verdict VALIDE."}[r["verdict"]]}


def _lancer_revue(rid: str, design_id: str, appli: str, tour: int, dossier: Path) -> None:
    with _VERROU_REVUE:
        REVUES[rid] = {"etat": "en_cours", "debut": time.time()}
        try:
            r = revue.faire_revue(rid, design_id, RESULTATS / f"design-{design_id}", appli, dossier, tour, NODE_PW, CHROMIUM)
            REVUES[rid] = {"etat": "termine", "resultat": r}
        except Exception as e:  # noqa: BLE001
            REVUES[rid] = {"etat": "erreur", "erreur": str(e)[:800]}


@mcp.tool()
def design_revue(design: str = "", appli: str = "", revue_id: str = "") -> str:
    """REVUE DE DESIGN — le relecteur de l'équipe : compare l'appli CODÉE (rendue, captures bureau + téléphone) à son
    design validé (maquettes + DESIGN.md). Le juge est un AUTRE modèle (Gemma 4, réglé pour noter pareil deux fois de
    suite) ; contrastes, couleurs et polices hors charte, images > 100 Ko, débordement téléphone et erreurs console sont
    MESURÉS. Renvoie verdict VALIDE / A_CORRIGER / INDETERMINE + écarts (élément, attendu, constaté, gravité).
    Le relecteur DÉCRIT, il ne corrige pas : transmets les écarts au dev, qui corrige, puis relance (tour 2, 3…).
    design — id du design de référence ; appli — URL de l'appli lancée, dossier du projet ou fichier .html.
    revue_id — pour relire le résultat d'une revue encore en cours (≈ 1 à 4 min)."""
    if revue_id:
        e = REVUES.get(revue_id)
        if not e:
            jid = revue_id.rsplit("-r", 1)[0]
            f = RESULTATS / f"design-{jid}" / "revues" / revue_id / "revue.json"
            if f.is_file():
                return json.dumps(_resume_revue(json.loads(f.read_text())), ensure_ascii=False)
            return json.dumps({"erreur": "revue inconnue"}, ensure_ascii=False)
        if e["etat"] == "termine":
            return json.dumps(_resume_revue(e["resultat"]), ensure_ascii=False)
        if e["etat"] == "erreur":
            return json.dumps({"revue": revue_id, "etat": "erreur", "erreur": e["erreur"]}, ensure_ascii=False)
        return json.dumps({"revue": revue_id, "etat": "en_cours", "depuis_s": round(time.time() - e.get("debut", time.time())),
                           "consigne": "Rappelle design_revue(revue_id=…) dans une minute."}, ensure_ascii=False)
    j = _charger(design) if design else None
    if not j or j.get("type") != "design" or j.get("etat") != "termine":
        return json.dumps({"erreur": "design inconnu ou pas terminé : donne l'id d'un design livré"}, ensure_ascii=False)
    if not appli:
        return json.dumps({"erreur": "appli manquante : URL de l'appli lancée, dossier du projet ou fichier .html"}, ensure_ascii=False)
    if not (RESULTATS / f"design-{j['id']}" / "DESIGN.md").is_file():
        design_charte(j["id"])        # écrit la charte d'un ancien design
    racine = RESULTATS / f"design-{j['id']}" / "revues"
    racine.mkdir(parents=True, exist_ok=True)
    precedentes = [json.loads(f.read_text()) for f in racine.glob("*/revue.json")]
    tour = 1 + sum(1 for r in precedentes if r.get("appli") == appli)
    rid = f"{j['id']}-r{len(list(racine.iterdir())) + 1}"
    REVUES[rid] = {"etat": "en_attente", "debut": time.time()}
    t = threading.Thread(target=_lancer_revue, args=(rid, j["id"], appli, tour, racine / rid), daemon=True)
    t.start()
    t.join(timeout=100)
    return design_revue(revue_id=rid)


if __name__ == "__main__":
    mcp.run()
