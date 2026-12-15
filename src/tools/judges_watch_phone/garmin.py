"""Atelier Garmin de Qwen : projets Connect IQ (Monkey C) sur disque, vérifiés, testés et regardés tourner.

Tout fonctionne HORS-LIGNE : compilation monkeyc locale (bwrap, sans réseau), simulateur Connect IQ
dans un conteneur podman sans réseau (Xvfb, image localhost/garmin-sim:1), doc et exemples du SDK
indexés localement, carnet de pièges qui grandit à chaque erreur corrigée.
"""
import base64, hashlib, html.parser, json, re, shutil, subprocess, time, uuid
from pathlib import Path

import polyglotte
import garmin_audit

RACINE = Path(__file__).parent
SDK = polyglotte.SDK
CLE = polyglotte.CLE_GARMIN
GARMIN = Path.home() / ".Garmin" / "ConnectIQ"
DEVICES = GARMIN / "Devices"
WORKSPACE = Path.home() / "workspace"
RACINES = [WORKSPACE, Path.home() / "scripts/entrainement/garmin"]   # banc d'entraînement Garmin
PIEGES = RACINE / "garmin_pieges.json"
DOC_INDEX = RACINE / "garmin_doc_index.json"
SESSION = RACINE / "garmin_session"          # monté en /w dans le conteneur simulateur
SIM_IMAGE = "localhost/garmin-sim:1"
SIM_NOM = "garmin-sim"
DECALAGE = (1, 26)       # position de l'image de la montre dans la fenêtre du simulateur (Xvfb sans gestionnaire)
INACTIVITE_S = 1800      # le simulateur s'arrête seul après 30 min sans action
TYPES = {"watch-app", "watchface", "datafield", "widget", "audio-content-provider-app", "glance"}
RESERVES = {"and", "as", "break", "case", "catch", "class", "const", "continue", "default", "do", "else", "enum",
            "extends", "false", "finally", "for", "function", "has", "hidden", "if", "import", "instanceof",
            "interface", "me", "module", "native", "new", "null", "or", "private", "protected", "public", "return",
            "self", "static", "switch", "throw", "true", "try", "typedef", "using", "var", "while", "NaN"}


# ───────────────────────── chemins ─────────────────────────

def projet(dossier: str) -> Path:
    p = Path(dossier).expanduser()
    if not p.is_absolute():
        p = WORKSPACE / p
    p = p.resolve()
    if not any(str(p).startswith(str(r.resolve()) + "/") for r in RACINES):
        raise ValueError(f"Le projet doit être dans {WORKSPACE} (reçu : {dossier}).")
    return p


def _rel(p: Path, base: Path) -> str:
    try:
        return str(Path(p).resolve().relative_to(base))
    except ValueError:
        return str(p)


# ───────────────────────── appareils ─────────────────────────

def _json(p: Path) -> dict:
    try:
        return json.loads(p.read_text())
    except Exception:  # noqa: BLE001
        return {}


def infos_appareil(dev: str) -> dict:
    d = DEVICES / dev
    if not d.is_dir():
        return {}
    c, s = _json(d / "compiler.json"), _json(d / "simulator.json")
    disp = s.get("display", {})
    r = c.get("resolution", {})
    return {"id": dev, "nom": c.get("displayName", dev), "ecran": f"{r.get('width')}x{r.get('height')}",
            "forme": disp.get("shape") or c.get("deviceFamily", ""), "tactile": bool(disp.get("isTouch")),
            "boutons": sorted({k["id"] + (" (maintenir)" if k.get("isHold") else "") for k in s.get("keys", [])}),
            "api_max": max((p.get("connectIQVersion", "") for p in c.get("partNumbers", [])), default="")}


def _secours() -> str:
    """Appareil installé le plus proche d'une montre récente ronde (pour tester quand la vraie n'est pas là)."""
    for d in ("vivoactive6", "vivoactive5", "vivoactive4"):
        if (DEVICES / d / "compiler.json").exists():
            return d
    return installes()[0] if installes() else "vivoactive5"


def installes() -> list[str]:
    return sorted(p.name for p in DEVICES.iterdir() if (p / "compiler.json").exists()) if DEVICES.is_dir() else []


def connus_non_installes() -> list[str]:
    cfg = GARMIN / "sdkmanager-config.ini"
    ids = re.findall(r"^([a-z0-9_]+)-first-seen=", cfg.read_text(), re.M) if cfg.exists() else []
    return sorted(set(ids) - set(installes()))


ALIAS = {"mk3i": "descentmk3", "mk3": "descentmk3", "descent mk3": "descentmk3", "mk2": "descentmk2",
         "fenix 8": "fenix8", "fenix 7": "fenix7", "epix pro": "epix2pro", "forerunner": "fr"}


def appareils(recherche: str = "") -> str:
    q = recherche.lower().strip()
    for a, v in ALIAS.items():
        if a in q:
            q = v
    lignes = ["Appareils INSTALLÉS (compilables et simulables hors-ligne) :"]
    for dev in installes():
        i = infos_appareil(dev)
        if q and q not in json.dumps(i).lower():
            continue
        lignes.append(f"✅ {dev} — {i['nom']} · écran {i['ecran']} {i['forme']} · "
                      f"{'tactile' if i['tactile'] else 'boutons seuls'} · boutons : {', '.join(i['boutons'])}")
    manq = [d for d in connus_non_installes() if not q or q in d]
    if manq:
        lignes.append("\nConnus du SDK mais NON téléchargés (impossible à compiler/simuler tant qu'ils ne sont pas "
                      "installés — l'UTILISATEUR doit les télécharger une fois avec le SDK Manager, réseau requis : "
                      "bash ~/scripts/garmin-sdk-manager-gui.sh) :")
        lignes.append("❌ " + ", ".join(manq[:80]))
    return "\n".join(lignes)


# ───────────────────────── carnet de pièges ─────────────────────────

def pieges() -> list[dict]:
    return _json(PIEGES).get("pieges", []) if PIEGES.exists() else []


def noter_piege(titre: str, mauvais: str, correct: str, motif_code: str = "", motif_erreur: str = "",
                fichiers: str = ".mc") -> str:
    for m in (motif_code, motif_erreur):
        if m:
            try:
                re.compile(m)
            except re.error as e:
                return f"Expression régulière invalide ({m}) : {e}. Rien n'a été noté."
    if motif_code:   # un motif qui signale aussi le code CORRECT bloquerait du bon code à chaque vérification
        for l in correct.splitlines():
            if re.search(motif_code, _sans_chaines(l)) or re.search(motif_code, l):
                return (f"Refusé : ton motif_code « {motif_code} » détecte AUSSI l'exemple correct (« {l.strip()[:120]} »). "
                        "Il signalerait du bon code et bloquerait la simulation. Écris un motif qui ne vise QUE la forme "
                        "fautive, ou laisse motif_code vide si la règle n'est pas détectable par une regex.")
    import os
    if os.environ.get("CARNET_GEL"):
        return "Carnet gelé pour ce passage de banc (CARNET_GEL) : piège non enregistré, mais continue d'appliquer la règle."
    data = _json(PIEGES) if PIEGES.exists() else {"pieges": []}
    for p in data["pieges"]:
        if p["titre"].lower() == titre.lower() or (motif_code and p.get("motif_code") == motif_code):
            p.update({"mauvais": mauvais, "correct": correct, "motif_erreur": motif_erreur or p.get("motif_erreur", ""),
                      "motif_code": motif_code or p.get("motif_code", ""), "maj": time.strftime("%Y-%m-%d %H:%M")})
            break
    else:
        data["pieges"].append({"id": f"q-{uuid.uuid4().hex[:6]}", "titre": titre, "mauvais": mauvais,
                               "correct": correct, "motif_code": motif_code, "motif_erreur": motif_erreur,
                               "fichiers": fichiers, "source": "Qwen", "cree": time.strftime("%Y-%m-%d %H:%M")})
    PIEGES.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    return (f"Piège noté ({len(data['pieges'])} au carnet). "
            + ("Il sera détecté AUTOMATIQUEMENT dans le code à chaque garmin_verifier." if motif_code else
               "Ajoute un motif_code (regex sur une ligne de .mc) pour qu'il soit détecté avant compilation."))


def texte_pieges(recherche: str = "") -> str:
    """Renvoie TOUT le carnet en une fois (les entrées qui correspondent à `recherche` en premier) :
    inutile de l'interroger mot par mot (boucle observée le 07/11 : 31 appels d'affilée)."""
    q = recherche.lower().strip()
    tous = pieges()
    tri = sorted(tous, key=lambda p: 0 if q and q in json.dumps(p, ensure_ascii=False).lower() else 1)
    out = [f"CARNET COMPLET ({len(tous)} pièges) — tu as TOUT ci-dessous, ne rappelle pas cet outil : passe à l'action "
           "(garmin_verifier / écrire le code). Les pièges avec motif sont détectés automatiquement par garmin_verifier."]
    for p in tri:
        out.append(f"• {p['titre']}\n   ✗ {p['mauvais']}\n   ✓ {p['correct']}")
    return "\n".join(out)


# ───────────────────────── vérification statique ─────────────────────────

def _sans_chaines(ligne: str) -> str:
    ligne = re.sub(r'"(\\.|[^"\\])*"', '""', ligne)
    ligne = re.sub(r"'(\\.|[^'\\])'", "''", ligne)
    return ligne.split("//", 1)[0]


def _jungle(p: Path) -> dict:
    vals = {}
    j = p / "monkey.jungle"
    if j.exists():
        for l in j.read_text().splitlines():
            m = re.match(r"\s*([\w.]+)\s*=\s*(.*?)\s*$", l.split("#", 1)[0])
            if m:
                vals[m[1]] = m[2]
    return vals


def analyser(p: Path) -> tuple[list[dict], dict]:
    """Repère les erreurs de structure et les pièges connus AVANT compilation."""
    err, info = [], {}

    def e(fichier, ligne, msg, conseil=""):
        err.append({"fichier": fichier, "ligne": ligne, "message": msg, "conseil": conseil})

    jungle = p / "monkey.jungle"
    if not jungle.exists():
        e("monkey.jungle", 0, "monkey.jungle absent.", "Crée-le : project.manifest = manifest.xml (une ligne suffit).")
    else:
        txt = jungle.read_text()
        j = _jungle(p)
        if "project.manifest" not in j:
            e("monkey.jungle", 1, "Pas de ligne `project.manifest = …`.",
              "Syntaxe d'un .jungle : `cle = valeur` (PAS de `const`, pas de point-virgule). "
              "Ex. : project.manifest = manifest.xml")
        if re.search(r"^\s*(const|var|let)\s", txt, re.M):
            e("monkey.jungle", 1, "Mot-clé de programmation dans le .jungle.", "Un .jungle n'est pas du code : `cle = valeur`.")
    man_nom = _jungle(p).get("project.manifest", "manifest.xml")
    man = p / man_nom
    res_dirs = [p / r.strip() for r in _jungle(p).get("base.resourcePath", "resources").split(";") if r.strip()]
    if not man.exists():
        e(man_nom, 0, "manifest.xml introuvable.", "Le manifeste va à la RACINE du projet (pas dans resources/).")
        egares = [x for x in p.rglob("manifest.xml") if "bin" not in x.parts]
        if egares:
            e(man_nom, 0, f"Un manifeste existe ailleurs : {', '.join(_rel(x, p) for x in egares)}.",
              "Déplace-le à la racine du projet et mets « project.manifest = manifest.xml » dans monkey.jungle.")
            man = egares[0]
    if not man.exists():
        m = ""
    elif any(str(man.resolve()).startswith(str(r.resolve()) + "/") for r in res_dirs):
        e(_rel(man, p), 0, "Le manifeste est DANS le dossier des ressources : le compilateur le lit comme une ressource "
          "(« Déclaration de l'élément iq:manifest introuvable »).", "Mets manifest.xml à la racine du projet.")
    if man.exists():
        m = man.read_text()
    typ = re.search(r'\btype="([^"]+)"', m)
    if typ and typ[1] not in TYPES:
        e("manifest.xml", 0, f"type=\"{typ[1]}\" inconnu.", f"Types valides : {', '.join(sorted(TYPES))} (ex. watch-app avec tiret).")
    if "content-labels" in m:
        e("manifest.xml", 0, "Balise iq:content-labels refusée par le schéma.",
          "Dans iq:application, seulement : iq:products, iq:permissions, iq:languages, iq:barrels (dans cet ordre).")
    ic = re.search(r'launcherIcon="([^"]*)"', m)
    if ic and not re.fullmatch(r"@Drawables\.\w+", ic[1]):
        e("manifest.xml", 0, f"launcherIcon=\"{ic[1]}\" invalide.", "Forme exacte : launcherIcon=\"@Drawables.LauncherIcon\" (D majuscule).")
    prods = re.findall(r'<iq:product\s+id="([^"]+)"', m)
    info["produits"] = prods
    manquants = [x for x in prods if not (DEVICES / x / "compiler.json").exists()]
    if manquants:
        info["produits_non_installes"] = manquants
    # ressources déclarées
    drawables, strings = set(), set()
    for r in res_dirs:
        for f in r.rglob("*.xml") if r.is_dir() else []:
            t = f.read_text(errors="replace")
            if t.lstrip().startswith("<vector") or "schemas.android.com" in t:
                e(_rel(f, p), 1, "Fichier de ressource au format ANDROID (vector drawable) : inconnu de Connect IQ.",
                  "Icône = image PNG + <drawables><bitmap id=\"LauncherIcon\" filename=\"icon.png\"/></drawables>.")
            for bid, fn in re.findall(r'<bitmap\s+id="(\w+)"\s+filename="([^"]+)"', t):
                drawables.add(bid)
                if not (f.parent / fn).exists():
                    e(_rel(f, p), 0, f"Image {fn} déclarée mais absente.", "")
            drawables.update(re.findall(r'<drawable-list\s+id="(\w+)"', t))
            strings.update(re.findall(r'<string\s+id="(\w+)"', t))
    if ic and ic[1].startswith("@Drawables.") and ic[1].split(".", 1)[1] not in drawables:
        e("manifest.xml", 0, f"L'icône {ic[1]} n'est déclarée dans aucun drawables.xml.",
          "resources/drawables/drawables.xml : <drawables><bitmap id=\"LauncherIcon\" filename=\"icon.png\"/></drawables> + le PNG à côté.")
    for s in re.findall(r"@Strings\.(\w+)", m):
        if s not in strings:
            e("manifest.xml", 0, f"@Strings.{s} n'existe pas.", "resources/strings/strings.xml : <strings><string id=\"AppName\">Nom</string></strings>")
    # sources
    src_dirs = [p / s.strip() for s in _jungle(p).get("base.sourcePath", "source").split(";") if s.strip()]
    mcs = [f for d in src_dirs if d.is_dir() for f in d.rglob("*.mc")]
    if not mcs:
        e("source/", 0, "Aucun fichier .mc dans le dossier source.", "")
    regles = [(x, re.compile(x["motif_code"])) for x in pieges() if x.get("motif_code")]
    for f in mcs:
        for n, brut in enumerate(f.read_text(errors="replace").splitlines(), 1):
            l = _sans_chaines(brut)
            for nom in re.findall(r"\b(?:var|const)\s+(\w+)", l) + re.findall(r"\bfunction\s+(\w+)", l):
                if nom in RESERVES:
                    e(_rel(f, p), n, f"« {nom} » est un MOT RÉSERVÉ de Monkey C, interdit comme nom.",
                      f"Renomme (ex. {nom}_ ou un nom parlant).")
            for x, rx in regles:
                if rx.search(l):
                    e(_rel(f, p), n, f"PIÈGE CONNU : {x['titre']}", f"✗ {x['mauvais']}  →  ✓ {x['correct']}")
            for kind, ident in re.findall(r"Rez\.(Strings|Drawables)\.(\w+)", l):
                if (kind == "Strings" and ident not in strings) or (kind == "Drawables" and ident not in drawables):
                    e(_rel(f, p), n, f"Rez.{kind}.{ident} n'est déclaré dans aucune ressource.", "")
    info["sources"] = len(mcs)
    tout = "\n".join(f.read_text(errors="replace") for f in mcs)
    perms = set(re.findall(r'<iq:uses-permission\s+id="(\w+)"', m))
    for api, perm in (("Position.enableLocationEvents", "Positioning"), ("Position.getInfo", "Positioning"),
                      ("Communications.", "Communications"), ("SensorHistory.", "SensorHistory"),
                      ("Sensor.", "Sensor"), ("UserProfile.", "UserProfile"), ("ActivityRecording.", "FitContributor" if False else "Fit")):
        if api in tout and perm not in perms and m:
            e("manifest.xml", 0, f"Le code utilise {api} mais le manifeste n'a pas la permission {perm}.",
              f"Dans <iq:permissions> : <iq:uses-permission id=\"{perm}\"/>")
    _regles_montre(p, m, res_dirs, ic, prods, mcs, e)
    return err, info


def _taille_png(f: Path) -> tuple[int, int] | None:
    try:
        b = f.read_bytes()[:24]
        return (int.from_bytes(b[16:20], "big"), int.from_bytes(b[20:24], "big")) if b[:8] == b"\x89PNG\r\n\x1a\n" else None
    except OSError:
        return None


def _corps_fonction(src: str, nom: str) -> list[str]:
    """Corps (texte) de chaque `function nom(` du source, par comptage d'accolades."""
    out = []
    for mt in re.finditer(rf"\bfunction\s+{nom}\s*\(", src):
        i = src.find("{", mt.end())
        if i < 0:
            continue
        n, j = 0, i
        while j < len(src):
            n += src[j] == "{"
            n -= src[j] == "}"
            if n == 0:
                break
            j += 1
        out.append(src[i:j + 1])
    return out


def _regles_montre(p, m, res_dirs, ic, prods, mcs, e) -> None:
    """Erreurs vues sur la VRAIE montre (VoltCalc, 09/11) : désormais bloquantes dans garmin_verifier."""
    # 1. icône du lanceur à la taille exacte de chaque montre
    if ic and ic[1].startswith("@Drawables."):
        bid = ic[1].split(".", 1)[1]
        fichiers = []
        for r in res_dirs:
            for f in (r.rglob("*.xml") if r.is_dir() else []):
                for b_id, fn in re.findall(r'<bitmap\s+id="(\w+)"\s+filename="([^"]+)"', f.read_text(errors="replace")):
                    if b_id == bid and (f.parent / fn).exists():
                        fichiers.append(f.parent / fn)
        perso = {d.name.split("-", 1)[1] for d in p.glob("resources-*") if d.is_dir()}
        for dev in prods:
            cj = DEVICES / dev / "compiler.json"
            if not cj.exists() or dev in perso or not fichiers:
                continue
            li = json.loads(cj.read_text()).get("launcherIcon") or {}
            att = (li.get("width"), li.get("height"))
            t = _taille_png(fichiers[0])
            if att[0] and t and t != att:
                e(_rel(fichiers[0], p), 0, f"Icône de l'appli {t[0]}×{t[1]} px, mais {dev} attend {att[0]}×{att[1]} (compiler.json → launcherIcon).",
                  "Dessine l'icône À CETTE TAILLE (pas d'agrandissement flou). Montres de tailles différentes : une icône par taille "
                  "dans resources-<appareil>/drawables/ (même id LauncherIcon).")
    # 2. on doit toujours pouvoir QUITTER l'appli
    for f in mcs:
        src = _sans_commentaires(f.read_text(errors="replace"))
        for corps in _corps_fonction(src, "onBack"):
            if not re.search(r"return\s+false|popView|System\.exit|return\s+\w+\s*\(", corps):
                e(_rel(f, p), 0, "onBack renvoie TOUJOURS true : l'appli ne peut jamais être quittée (sur la vraie montre il a fallu la redémarrer).",
                  "Sur l'écran d'accueil (racine), onBack doit renvoyer false (le système ferme l'appli) ; "
                  "ailleurs, remonter d'un niveau et renvoyer true. Vérifie au simulateur : BACK depuis l'accueil → appli fermée.")
    # 3. un toucher doit agir à l'ENDROIT touché
    tout = "\n".join(_sans_commentaires(f.read_text(errors="replace")) for f in mcs)
    for corps in _corps_fonction(tout, "onTap"):
        if "getCoordinates" not in corps and not re.search(r"\b\w+\s*\(\s*\w+\s*\)", corps.replace("onTap", "")):
            e("source/", 0, "onTap n'utilise pas l'endroit touché (getCoordinates) : toucher « 5 » ou « 7 » activerait l'élément en surbrillance.",
              "var xy = evt.getCoordinates(); puis chercher la touche / la ligne dont le rectangle (calculé au dessin) contient xy.")


def _sans_commentaires(src: str) -> str:
    return re.sub(r"//[^\n]*", "", src)


# ───────────────────────── compilation ─────────────────────────

def _cible(p: Path, appareil: str, info: dict) -> tuple[str, str]:
    if appareil:
        if not (DEVICES / appareil / "compiler.json").exists():
            return "", f"Appareil « {appareil} » non installé. Voir garmin_appareils."
        return appareil, ""
    for x in info.get("produits", []):
        if (DEVICES / x / "compiler.json").exists():
            return x, ""
    return "", ("Aucun des produits du manifeste n'est installé dans le SDK "
                f"({', '.join(info.get('produits', [])) or 'aucun produit'}). Ajoute un appareil installé "
                "(garmin_appareils) au manifeste pour tester, et demande à l'utilisateur de télécharger l'appareil réel.")


def _rafraichir_sdk():
    """La liste des montres a changé : monkeyc doit réécrire bin/default.jungle du SDK, ce qu'il ne peut pas faire
    dans le bac à sable (SDK en lecture seule). On le fait hors bac à sable sur un projet modèle connu."""
    import os
    m = RACINE / "garmin_rafraichir"
    env = dict(os.environ, JAVA_HOME="/usr/lib/jvm/temurin-17-jdk",
               PATH="/usr/lib/jvm/temurin-17-jdk/bin:" + os.environ.get("PATH", ""))
    subprocess.run([str(SDK / "bin/monkeyc"), "-f", str(m / "monkey.jungle"), "-d", re.findall(r'product id="([^"]+)"', (m / "manifest.xml").read_text())[0], "-o",
                    str(SESSION / "rafraichir.prg"), "-y", str(CLE)], cwd=m, env=env, capture_output=True, timeout=300)


def compiler(p: Path, appareil: str, tests: bool = False, extra: tuple = ()) -> dict:
    sortie = (SESSION if tests else p / "bin")
    sortie.mkdir(parents=True, exist_ok=True)
    prg = sortie / ("tests.prg" if tests else f"{p.name}.prg")
    if prg.exists():
        prg.unlink()
    cmd = [str(SDK / "bin/monkeyc"), "-f", str(p / "monkey.jungle"), "-d", appareil, "-o", str(prg), "-y", str(CLE), "-w", *extra]
    if tests:
        cmd.append("--unit-test")
    rc, out, errs, depasse, duree = polyglotte._bwrap(cmd, p, 300) if not tests else _bwrap2(cmd, p, prg.parent)
    brut = (out + "\n" + errs)
    if "default.jungle" in brut and re.search(r"lecture seule|read-only", brut, re.I):
        _rafraichir_sdk()
        rc, out, errs, depasse, duree = polyglotte._bwrap(cmd, p, 300) if not tests else _bwrap2(cmd, p, prg.parent)
        brut = (out + "\n" + errs)
    erreurs, avert = [], []
    for l in brut.splitlines():
        m = re.match(r"(ERROR|WARNING): (?:[\w-]+: )?(.+?):(\d+)(?:,(\d+))?: (.*)", l)
        if m:
            f = Path(m[2])
            rel = _rel(f, p)
            ligne = ""
            try:
                ligne = (f if f.is_absolute() else p / f).read_text(errors="replace").splitlines()[int(m[3]) - 1].strip()
            except Exception:  # noqa: BLE001
                pass
            item = {"fichier": rel, "ligne": int(m[3]), "message": m[5], "code": ligne[:200]}
            for x in pieges():
                if x.get("motif_erreur") and re.search(x["motif_erreur"], m[5] + " " + ligne):
                    item["conseil"] = f"PIÈGE CONNU « {x['titre']} » : ✗ {x['mauvais']} → ✓ {x['correct']}"
                    break
            (erreurs if m[1] == "ERROR" else avert).append(item)
        elif l.startswith("ERROR:"):
            erreurs.append({"fichier": "", "ligne": 0, "message": l[6:].strip(), "code": ""})
    # dédoublonne (le compilateur répète certaines erreurs avec chemin absolu)
    vus, uniq = set(), []
    for x in erreurs:
        k = (x["fichier"], x["ligne"], x["message"])
        if k not in vus:
            vus.add(k); uniq.append(x)
    ok = rc == 0 and prg.exists() and not depasse
    return {"ok": ok, "prg": str(prg) if ok else "", "erreurs": uniq, "avertissements": avert[:15],
            "duree_s": round(duree, 1), "brut": "" if ok or uniq else polyglotte._couper(brut)[-3000:]}


def _bwrap2(cmd, p, sortie):
    """Comme polyglotte._bwrap mais avec un 2e dossier inscriptible (sortie des tests)."""
    full_cmd = list(cmd)
    garmin = Path.home() / ".Garmin"
    masques = []
    for s in polyglotte.SECRETS:
        q = Path.home() / s
        if q.is_dir():
            masques += ["--tmpfs", str(q)]
        elif q.exists():
            masques += ["--ro-bind", "/dev/null", str(q)]
    full = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp", *masques,
            "--ro-bind", str(garmin), str(garmin), "--bind", str(p), str(p), "--bind", str(sortie), str(sortie),
            "--unsetenv", "DISPLAY", "--setenv", "JAVA_TOOL_OPTIONS", "-Djava.awt.headless=true",
            "--unshare-net", "--unshare-pid", "--die-with-parent", "--chdir", str(p), *full_cmd]
    t0 = time.time()
    try:
        r = subprocess.run(full, capture_output=True, text=True, timeout=300)
        return r.returncode, r.stdout, r.stderr, False, time.time() - t0
    except subprocess.TimeoutExpired:
        return -1, "", "délai dépassé", True, 300


def rapport_compilation(r: dict, appareil: str, statiques: list[dict] | None = None) -> str:
    lignes = []
    if statiques:
        lignes.append(f"❌ {len(statiques)} problème(s) repéré(s) AVANT compilation (structure / pièges connus) :")
        groupes = {}
        for x in statiques:
            groupes.setdefault((x["message"], x.get("conseil", "")), []).append(f"{x['fichier']}:{x['ligne']}")
        for (msg, conseil), lieux in list(groupes.items())[:40]:
            ou = ", ".join(lieux[:12]) + (f" … (+{len(lieux) - 12})" if len(lieux) > 12 else "")
            lignes.append(f"  [{ou}] {msg}" + (f"\n     ↳ {conseil}" if conseil else ""))
    if r is None:
        return "\n".join(lignes)
    if r["ok"]:
        lignes.append(f"✅ COMPILATION RÉUSSIE pour {appareil} ({r['duree_s']} s) → {r['prg']}")
    elif r.get("prg") and not r["erreurs"]:
        lignes.append(f"⚠️ Le compilateur produit bien {r['prg']}, mais les problèmes ci-dessus restent à corriger "
                      "(ils casseront la compilation sur d'autres appareils ou à l'exécution).")
    else:
        lignes.append(f"❌ COMPILATION ÉCHOUÉE pour {appareil} : {len(r['erreurs'])} erreur(s).")
        for x in r["erreurs"][:40]:
            lignes.append(f"  {x['fichier']}:{x['ligne']} — {x['message']}" + (f"\n     code : {x['code']}" if x["code"] else "")
                          + (f"\n     ↳ {x['conseil']}" if x.get("conseil") else ""))
        if len(r["erreurs"]) > 40:
            lignes.append(f"  … et {len(r['erreurs']) - 40} autres.")
        if r.get("brut"):
            lignes.append("Sortie brute :\n" + r["brut"])
        lignes.append("Corrige TOUTES ces erreurs, relance garmin_verifier jusqu'à ✅. Si une erreur t'a appris une règle "
                      "générale de Monkey C, note-la avec garmin_noter_piege (avec motif_code) pour ne plus jamais la refaire. "
                      "En cas de doute sur une API : garmin_doc.")
    if r.get("avertissements"):
        lignes.append(f"⚠️ {len(r['avertissements'])} avertissement(s) :")
        for x in r["avertissements"][:10]:
            lignes.append(f"  {x['fichier']}:{x['ligne']} — {x['message']}")
    return "\n".join(lignes)


def verifier(dossier: str, appareil: str = "") -> tuple[str, dict]:
    p = projet(dossier)
    if not p.is_dir():
        return f"Dossier introuvable : {p}", {"ok": False}
    statiques, info = analyser(p)
    dev, pb = _cible(p, appareil, info)
    entete = f"Projet {p} · {info.get('sources', 0)} fichier(s) .mc"
    if info.get("produits_non_installes"):
        entete += (f"\n⚠️ Produits du manifeste non installés (non testables ici) : {', '.join(info['produits_non_installes'])}")
    if not dev:
        return entete + "\n" + rapport_compilation(None, "", statiques) + "\n❌ " + pb, {"ok": False}
    bloquant = [x for x in statiques if x["fichier"] in ("monkey.jungle", "manifest.xml") or "manifeste" in x["message"]]
    if bloquant and not (p / "monkey.jungle").exists():
        return entete + "\n" + rapport_compilation(None, dev, statiques), {"ok": False}
    r = compiler(p, dev)
    r["compile_ok"] = r["ok"]          # la VRAIE compilation (le .prg existe)
    r["ok"] = r["ok"] and not statiques
    r["appareil"] = dev
    return entete + "\n" + rapport_compilation(r, dev, statiques), r


# ───────────────────────── nouveau projet ─────────────────────────

GABARITS = {
    "watch-app": '''import Toybox.Application;
import Toybox.Graphics;
import Toybox.Lang;
import Toybox.WatchUi;

class {NOM}App extends Application.AppBase {
    function initialize() {
        AppBase.initialize();
    }

    function getInitialView() as [Views] or [Views, InputDelegates] {
        return [new {NOM}View(), new {NOM}Delegate()];
    }
}

class {NOM}View extends WatchUi.View {
    function initialize() {
        View.initialize();
    }

    function onUpdate(dc as Graphics.Dc) as Void {
        dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_BLACK);
        dc.clear();
        dc.drawText(dc.getWidth() / 2, dc.getHeight() / 2, Graphics.FONT_MEDIUM, "{NOM}",
                    Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
    }
}

class {NOM}Delegate extends WatchUi.BehaviorDelegate {
    function initialize() {
        BehaviorDelegate.initialize();
    }

    function onSelect() as Boolean {
        WatchUi.requestUpdate();
        return true;
    }
}
''',
    "watchface": '''import Toybox.Application;
import Toybox.Graphics;
import Toybox.Lang;
import Toybox.System;
import Toybox.WatchUi;

class {NOM}App extends Application.AppBase {
    function initialize() {
        AppBase.initialize();
    }

    function getInitialView() as [Views] or [Views, InputDelegates] {
        return [new {NOM}View()];
    }
}

class {NOM}View extends WatchUi.WatchFace {
    function initialize() {
        WatchFace.initialize();
    }

    function onUpdate(dc as Graphics.Dc) as Void {
        var t = System.getClockTime();
        dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_BLACK);
        dc.clear();
        dc.drawText(dc.getWidth() / 2, dc.getHeight() / 2, Graphics.FONT_NUMBER_HOT,
                    t.hour.format("%02d") + ":" + t.min.format("%02d"),
                    Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
    }
}
''',
    "datafield": '''import Toybox.Activity;
import Toybox.Application;
import Toybox.Lang;
import Toybox.WatchUi;

class {NOM}App extends Application.AppBase {
    function initialize() {
        AppBase.initialize();
    }

    function getInitialView() as [Views] or [Views, InputDelegates] {
        return [new {NOM}Field()];
    }
}

class {NOM}Field extends WatchUi.SimpleDataField {
    function initialize() {
        SimpleDataField.initialize();
        label = "{NOM}";
    }

    function compute(info as Activity.Info) as Numeric or Duration or String or Null {
        return info.currentHeartRate;
    }
}
''',
}
TEST_GABARIT = '''import Toybox.Lang;
import Toybox.Test;

// Tests unitaires : lancés par garmin_tests (monkeyc --unit-test + simulateur).
// Chaque fonction (:test) reçoit un Logger et renvoie true si le test réussit.
(:test)
function testExemple(logger as Logger) as Boolean {
    var a = 2 + 2;
    logger.debug("2 + 2 = " + a);
    Test.assertEqual(4, a);
    return true;
}
'''


def nouveau_projet(dossier: str, nom: str, type_app: str = "watch-app", appareils: str = "") -> str:
    p = projet(dossier)
    if p.exists() and any(p.iterdir()):
        return f"{p} existe déjà et n'est pas vide : choisis un autre dossier (ou corrige le projet existant avec garmin_verifier)."
    if type_app not in GABARITS:
        return f"type_app : {', '.join(GABARITS)}"
    nom_id = re.sub(r"\W", "", nom.title().replace(" ", "")) or "MonApp"
    if nom_id[0].isdigit():
        nom_id = "App" + nom_id
    devs = [a.strip() for a in appareils.split(",") if a.strip()] or ["vivoactive5"]
    inst = [d for d in devs if (DEVICES / d / "compiler.json").exists()]
    if not inst:
        devs.append(_secours())
    (p / "source").mkdir(parents=True)
    (p / "resources/strings").mkdir(parents=True)
    (p / "resources/drawables").mkdir(parents=True)
    (p / "source" / f"{nom_id}App.mc").write_text(GABARITS[type_app].replace("{NOM}", nom_id))
    (p / "source" / "Tests.mc").write_text(TEST_GABARIT)
    shutil.copy(RACINE / "modele_garmin/resources/drawables/icon.png", p / "resources/drawables/icon.png")
    (p / "resources/drawables/drawables.xml").write_text(
        '<drawables>\n  <bitmap id="LauncherIcon" filename="icon.png"/>\n</drawables>\n')
    (p / "resources/strings/strings.xml").write_text(
        f'<strings>\n  <string id="AppName">{nom}</string>\n</strings>\n')
    (p / "monkey.jungle").write_text("project.manifest = manifest.xml\n")
    produits = "\n".join(f'      <iq:product id="{d}"/>' for d in dict.fromkeys(devs))
    (p / "manifest.xml").write_text(f'''<?xml version="1.0"?>
<iq:manifest version="3" xmlns:iq="http://www.garmin.com/xml/connectiq">
  <iq:application id="{uuid.uuid4().hex}" type="{type_app}" name="@Strings.AppName"
                  entry="{nom_id}App" launcherIcon="@Drawables.LauncherIcon" minApiLevel="3.2.0">
    <iq:products>
{produits}
    </iq:products>
    <iq:permissions/>
    <iq:languages>
      <iq:language>fre</iq:language>
    </iq:languages>
    <iq:barrels/>
  </iq:application>
</iq:manifest>
''')
    rapport, r = verifier(str(p))
    return (f"Projet créé : {p}\n  manifest.xml (racine), monkey.jungle, source/{nom_id}App.mc, source/Tests.mc, "
            f"resources/strings/strings.xml, resources/drawables/(drawables.xml, icon.png)\n"
            + ("" if inst else f"⚠️ {', '.join(devs[:-1])} non installé(s) : {devs[-1]} ajouté pour pouvoir tester ici.\n")
            + rapport)


# ───────────────────────── simulateur ─────────────────────────

DEMARRER_SH = r'''#!/bin/bash
# Lancé dans le conteneur garmin-sim : écran virtuel + simulateur Connect IQ + arrêt après inactivité.
export DISPLAY=:77 LIBGL_ALWAYS_SOFTWARE=1 WEBKIT_DISABLE_COMPOSITING_MODE=1 GDK_BACKEND=x11
Xvfb :77 -screen 0 1100x980x24 >/w/xvfb.log 2>&1 &
sleep 1.5
/home/user/.Garmin/ConnectIQ/Sdks/current/bin/simulator >/w/simulateur.log 2>&1 &
touch /w/derniere_action
while sleep 30; do
  if [ $(( $(date +%s) - $(stat -c %Y /w/derniere_action) )) -gt __INACTIVITE__ ]; then exit 0; fi
  pgrep -f ConnectIQ/Sdks/current/bin/simulator >/dev/null || exit 1
done
'''


def _podman(*args, timeout=60) -> subprocess.CompletedProcess:
    return subprocess.run(["podman", *args], capture_output=True, text=True, timeout=timeout)


def _exec(cmd: str, timeout=60) -> subprocess.CompletedProcess:
    (SESSION / "derniere_action").touch()
    return _podman("exec", "-e", "DISPLAY=:77", SIM_NOM, "bash", "-c", cmd, timeout=timeout)


def _sim_actif() -> bool:
    """Vrai seulement si le conteneur tourne VRAIMENT : podman peut le croire « running » alors que son processus
    a été tué (manque de mémoire) — chaque exec échoue alors avec « container is not running » (08/11/2026)."""
    r = _podman("container", "inspect", "-f", "{{.State.Running}} {{.State.Pid}}", SIM_NOM)
    if r.returncode != 0:
        return False
    etat, _, pid = r.stdout.strip().partition(" ")
    return etat == "true" and pid.isdigit() and int(pid) > 0 and Path(f"/proc/{pid}").exists()


def sim_demarrer() -> str:
    if _sim_actif():
        return ""
    SESSION.mkdir(exist_ok=True)
    s = SESSION / "demarrer.sh"
    s.write_text(DEMARRER_SH.replace("__INACTIVITE__", str(INACTIVITE_S)))
    s.chmod(0o755)
    _podman("rm", "-f", "-t", "0", SIM_NOM)
    r = _podman("run", "-d", "--rm", "--name", SIM_NOM, "--network=none", "--userns=keep-id",
                "--security-opt", "label=disable", "--memory=6g", "--pids-limit=1024",
                "-e", "HOME=/home/user", "-v", f"{Path.home()}/.Garmin:/home/user/.Garmin:O",
                "-v", f"{SESSION}:/w", SIM_IMAGE, "/w/demarrer.sh")
    if r.returncode != 0:
        return f"Impossible de démarrer le simulateur : {r.stderr[-800:]}"
    if (SESSION / "etat.json").exists():   # simulateur neuf : plus aucune appli chargée tant que garmin_simuler n'est pas relancé
        e = _etat()
        e["appli_remplacee"] = True
        (SESSION / "etat.json").write_text(json.dumps(e))
    for _ in range(40):
        time.sleep(1)
        w = _exec("xdotool search --name 'CIQ Simulator' 2>/dev/null | head -1")
        if w.stdout.strip():
            time.sleep(2)
            return ""
    return "Le simulateur n'a pas ouvert sa fenêtre en 40 s. Journal : " + (SESSION / "simulateur.log").read_text(errors="replace")[-800:]


def _etat() -> dict:
    return _json(SESSION / "etat.json") if (SESSION / "etat.json").exists() else {}


def _md5_fichier(f: Path) -> str:
    try:
        return hashlib.md5(Path(f).read_bytes()).hexdigest()
    except OSError:
        return ""


def _console_brute() -> str:
    """Nouvelles lignes de console SANS filtrer les repères AUDIT_* (à lire avant _console_nouvelle)."""
    log = SESSION / "console.log"
    if not log.exists():
        return ""
    t = log.read_text(errors="replace")
    vu = _etat().get("console_vue", 0)
    return t[vu:] if vu <= len(t) else t


def empreinte_sources(p: Path) -> str:
    """Empreinte du code et des ressources : change dès qu'on modifie l'appli."""
    h = hashlib.md5()
    for f in sorted(list(p.rglob("*.mc")) + list(p.rglob("*.xml")) + list(p.rglob("*.jungle"))):
        r = f.relative_to(p).parts
        if any(x in r for x in ("bin", "captures", "audit", ".pilote", "design", ".git", "drawables")):
            continue
        h.update(str(f.relative_to(p)).encode()); h.update(f.read_bytes())
    return h.hexdigest()


FICHIER_TEST_TACTILE = ".garmin_test_tactile.json"


def _ecran_change(avant: str, apres: str, seuil: float = 0.01) -> bool:
    """Vrai si plus de 1 % des pixels ont VRAIMENT changé (tolérance 8 % de couleur : bruit de capture ignoré)."""
    if not (avant and apres and Path(avant).exists() and Path(apres).exists()):
        return False
    r = subprocess.run(["magick", "compare", "-metric", "AE", "-fuzz", "8%", avant, apres, "null:"],
                       capture_output=True, text=True, timeout=60)
    try:
        diff = float((r.stderr or r.stdout).split()[0])
        larg = subprocess.run(["magick", "identify", "-format", "%w %h", apres], capture_output=True, text=True, timeout=30).stdout.split()
        return diff > seuil * int(larg[0]) * int(larg[1])
    except (ValueError, IndexError):
        return False


def _noter_test_tactile(p: Path | None, dev: str, x: int, y: int, avant: str, apres: str, brut: str, console: str) -> str:
    """Un toucher RÉUSSI = arrivé dans onTap (repère de la copie instrumentée) + écran changé + pas de plantage.
    Enregistré avec l'empreinte du code : garmin_installer_montre l'exige pour une montre tactile."""
    if p is None:
        return ""
    recu = "AUDIT_TAP" in brut
    change = _ecran_change(avant, apres)
    plante = bool(_plantage(console))
    if recu and change and not plante:
        (p / FICHIER_TEST_TACTILE).write_text(json.dumps({"t": time.time(), "appareil": dev, "x": x, "y": y,
                                                          "empreinte": empreinte_sources(p)}))
        return "🖐 TEST TACTILE VALIDÉ : le toucher est arrivé dans onTap et l'écran a changé (enregistré pour l'installation)."
    raisons = []
    if not recu:
        raisons.append("onTap n'a PAS été appelé (onSelect a-t-il renvoyé true ? onTap existe-t-il ?)")
    if not change:
        raisons.append("l'écran n'a pas changé")
    if plante:
        raisons.append("l'appli a planté")
    return ("🖐 TEST TACTILE NON VALIDÉ : " + " ; ".join(raisons) + ". Touche un élément qui N'EST PAS en surbrillance "
            "et vérifie qu'il s'ouvre ; ce test est obligatoire avant l'installation sur la montre.")


def _console_nouvelle() -> str:
    log = SESSION / "console.log"
    if not log.exists():
        return ""
    t = log.read_text(errors="replace")
    e = _etat()
    vu = e.get("console_vue", 0)
    e["console_vue"] = len(t)
    (SESSION / "etat.json").write_text(json.dumps(e))
    neuf = t[vu:] if vu <= len(t) else t
    return polyglotte._couper(garmin_audit.sans_audit(neuf).strip())


def capture(projet_dir: Path | None = None, etiquette: str = "") -> dict:
    e = _etat()
    dev = e.get("appareil")
    i = _json(DEVICES / dev / "simulator.json") if dev else {}
    loc = i.get("display", {}).get("location", {})
    _exec("import -window root /w/plein.png", timeout=30)
    x, y = DECALAGE
    out = {}
    if loc:
        _exec(f"convert /w/plein.png -crop {loc['width']}x{loc['height']}+{loc['x'] + x}+{loc['y'] + y} +repage /w/ecran.png", timeout=30)
        out["ecran"] = SESSION / "ecran.png"
    nom = time.strftime("%H%M%S") + (f"-{re.sub(r'[^a-z0-9]+', '-', etiquette.lower())[:30]}" if etiquette else "")
    if projet_dir and out.get("ecran"):
        dest = projet_dir / "captures"
        dest.mkdir(exist_ok=True)
        shutil.copy(out["ecran"], dest / f"{nom}.png")
        out["copie"] = dest / f"{nom}.png"
    return out


HALOGEN = "http://127.0.0.1:8731/v1/chat/completions"
QUESTION_VUE = ("Ceci est l'écran d'une montre Garmin dans le simulateur. Décris précisément et sobrement ce qu'il affiche : "
                "tout le texte lisible mot pour mot, la disposition, les couleurs, et SIGNALE tout défaut visible "
                "(écran vide ou noir, texte coupé par le bord rond, chevauchements, texte trop petit, message d'erreur, "
                "icône de plantage). Réponds en 8 lignes maximum, sans juger l'utilité de l'appli.")


def voir(image: Path, question: str = "") -> str:
    """Fait décrire la capture par la vision locale : le résultat de l'outil contient ce que montre l'écran."""
    try:
        import urllib.request
        b64 = base64.b64encode(Path(image).read_bytes()).decode()
        corps = json.dumps({
            "model": "halogen-qwen3.8-flash-next", "max_tokens": 450,
            "messages": [{"role": "user", "content": [{"type": "text", "text": question or QUESTION_VUE},
                                                      {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}}]}]}).encode()
        req = urllib.request.Request(HALOGEN, data=corps, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=150) as r:
            return json.loads(r.read())["choices"][0]["message"]["content"].strip()
    except Exception as e:  # noqa: BLE001
        return f"(vision indisponible : {e} — utilise describe_image sur la capture)"


def _controle(c: dict, dev: str) -> str:
    """Contrôle mesuré de la mise en page de l'image affichée ; mémorisé dans etat.json (dernier_audit)."""
    log = SESSION / "console.log"
    console = log.read_text(errors="replace") if log.exists() else ""
    rond = _json(DEVICES / dev / "simulator.json").get("display", {}).get("shape", "round") == "round"
    res = garmin_audit.controler(console, rond)
    image = None
    if res["defauts"] and c.get("copie"):
        image = garmin_audit.annoter(c["ecran"], res, Path(str(c["copie"])).with_name(Path(str(c["copie"])).stem + "-controle.png"))
    e = _etat()
    e["dernier_audit"] = {"t": time.time(), "mesure": res["mesure"], "capture": str(c.get("copie") or c.get("ecran") or ""),
                          "annotee": str(image or ""), "defauts": [d["texte"] for d in res["defauts"]]}
    (SESSION / "etat.json").write_text(json.dumps(e))
    return garmin_audit.rapport(res, image)


def dernier_audit() -> dict:
    return _etat().get("dernier_audit") or {}


def _attendre_stable(max_s=12):
    """Attend que l'affichage ne change plus (chargement de l'appli)."""
    prec = None
    for _ in range(max_s * 2):
        time.sleep(0.5)
        r = _exec("import -window root -depth 8 rgb:- 2>/dev/null | md5sum", timeout=30)
        h = r.stdout.split()[0] if r.stdout else None
        if h and h == prec:
            return
        prec = h


def _plantage(console: str) -> str:
    if re.search(r"(Unhandled Exception|Error: |Out Of Memory|Stack:|Watchdog Tripped|System Error|Invalid Value)", console):
        return ("\n🛑 PLANTAGE / ERREUR À L'EXÉCUTION détectée dans la console ci-dessus : l'appli N'EST PAS fonctionnelle. "
                "Lis la pile (fichier:ligne), corrige, relance garmin_simuler.")
    return ""


def simuler(dossier: str, appareil: str = "") -> str:
    p = projet(dossier)
    rapport, r = verifier(dossier, appareil)
    if not r.get("compile_ok"):
        return rapport + "\n\n⛔ Simulation impossible tant que la compilation n'est pas propre."
    if not r.get("ok"):   # compile, mais le carnet signale des pièges : on simule quand même (le carnet peut se tromper)
        rapport += ("\n\nℹ️ La compilation a RÉUSSI : simulation lancée malgré les pièges signalés ci-dessus. "
                    "Vérifie-les ; si un piège signale du code correct, ne le « corrige » pas.")
    err = sim_demarrer()
    if err:
        return rapport + "\n" + err
    dev = r["appareil"]
    prg, note_audit = r["prg"], ""
    try:   # copie instrumentée : mesure de chaque texte dessiné (le vrai projet n'est pas touché)
        ap, nt, nu = garmin_audit.preparer(p, SESSION / "audit" / p.name)
        ra = compiler(ap, dev) if nt and nu else {"ok": False}
        if not ra.get("ok") and nt and nu:
            ra = compiler(ap, dev, extra=("-l", "0"))
        if ra.get("ok"):
            prg = ra["prg"]
        else:
            note_audit = "\n(contrôle de mise en page indisponible pour ce projet : " + \
                         ("aucun drawText/onUpdate" if not (nt and nu) else "copie instrumentée non compilable") + ")"
    except Exception as e:  # noqa: BLE001
        note_audit = f"\n(contrôle de mise en page indisponible : {e})"
    shutil.copy(prg, SESSION / "app.prg")
    (SESSION / "console.log").write_text("")
    (SESSION / "etat.json").write_text(json.dumps({"appareil": dev, "projet": str(p), "console_vue": 0}))
    _exec("pkill -f 'monkeydo|com.garmin.monkeybrains.monkeydo' ; true")
    _exec(f"cd /w && nohup /home/user/.Garmin/ConnectIQ/Sdks/current/bin/monkeydo /w/app.prg {dev} "
          f">/w/console.log 2>&1 &", timeout=30)
    nom = infos_appareil(dev).get("nom", dev)
    for _ in range(40):
        time.sleep(1)
        if nom in _exec("xdotool search --name 'CIQ Simulator' getwindowname %@ 2>/dev/null").stdout:
            break
    time.sleep(2)
    try:   # 1er clic dans la fenêtre du simulateur = simple prise de focus : on le fait HORS de l'écran de la montre
        _sj = _json(DEVICES / dev / "simulator.json")
        _dl = _sj.get("display", {}).get("location", {})
        _exec(f"xdotool mousemove {_dl['x'] + DECALAGE[0] + _dl['width'] // 2} {max(2, _dl['y'] + DECALAGE[1] - 12)} click 1")
    except Exception:  # noqa: BLE001
        pass
    _attendre_stable()
    c = capture(p, "lancement")
    controle = _controle(c, dev) + note_audit
    console = _console_nouvelle()
    i = infos_appareil(dev)
    return (rapport + f"\n\n▶️ Appli lancée dans le simulateur ({i.get('nom', dev)}, écran {i.get('ecran')} "
            f"{'tactile' if i.get('tactile') else ''}, boutons : {', '.join(i.get('boutons', []))}).\n"
            f"Capture de l'écran : {c.get('copie') or c.get('ecran')}\n"
            f"👁 CE QUE MONTRE L'ÉCRAN (vision) : {voir(c['ecran']) if c.get('ecran') else '(pas de capture)'}\n"
            f"{controle}\n"
            f"Console (System.println, erreurs) :\n{console or '(vide)'}{_plantage(console)}\n"
            "Ensuite, parcours l'appli avec garmin_action (bouton, toucher, balayer) et vérifie chaque écran.")


PANNEAU_TAILLE = "489x393"     # Simulation > Activity Data
REL_LECTURE, REL_SOURCE, REL_CHARGER = (31, 335), (387, 28), (315, 80)


def _fenetres_panneau() -> list[str]:
    r = _exec("for w in $(xdotool search --name '' 2>/dev/null); do "
              "g=$(xdotool getwindowgeometry $w 2>/dev/null | grep -o '[0-9]*x[0-9]*'); "
              f"[ \"$g\" = \"{PANNEAU_TAILLE}\" ] && echo $w; done; true")
    return r.stdout.split()


def _panneau() -> tuple[str, int, int]:
    """Affiche le panneau « Activity Data » et renvoie (fenêtre, x, y)."""
    ws = _fenetres_panneau()
    if ws:
        _exec(f"xdotool windowmap {ws[0]}; sleep 0.6")
    else:
        _exec("xdotool mousemove 150 12 click 1; sleep 0.8; xdotool mousemove 179 62 click 1; sleep 1.2")
        ws = _fenetres_panneau()
        if not ws:
            return "", 0, 0
    g = _exec(f"xdotool getwindowgeometry {ws[0]}").stdout
    m = re.search(r"Position: (-?\d+),(-?\d+)", g)
    return ws[0], int(m[1]), int(m[2])


def _lecture_en_cours(px: int, py: int) -> bool:
    """Le bouton ▶/⏸ : au centre, le triangle ▶ est sombre, l'espace entre les barres ⏸ est clair."""
    x, y = px + REL_LECTURE[0], py + REL_LECTURE[1]
    r = _exec(f"import -window root -crop 1x1+{x}+{y} -depth 8 txt:- | tail -1")
    m = re.search(r"\((\d+),(\d+),(\d+)", r.stdout)
    return bool(m) and sum(map(int, m.groups())) > 300


def _clic(x, y, pause=0.6):
    _exec(f"xdotool mousemove {x} {y} click 1; sleep {pause}")


def _ecrire_gpx(points: list[tuple[float, float]], intervalle: float) -> Path:
    """Trajet interpolé toutes les secondes (déplacement fluide) ; un seul point = position fixe 10 min."""
    import datetime, math
    t = datetime.datetime(2026, 1, 1, 10, 0, 0)
    pts = []
    if len(points) == 1:
        pts = [(points[0][0], points[0][1], t + datetime.timedelta(seconds=k * 5)) for k in range(120)]
    else:
        k = 0
        for (a1, o1), (a2, o2) in zip(points, points[1:]):
            n = max(1, int(round(intervalle)))
            for i in range(n):
                f = i / n
                pts.append((a1 + (a2 - a1) * f, o1 + (o2 - o1) * f, t + datetime.timedelta(seconds=k)))
                k += 1
        pts.append((points[-1][0], points[-1][1], t + datetime.timedelta(seconds=k)))
    g = ('<?xml version="1.0"?>\n<gpx version="1.1" creator="atelier-garmin" xmlns="http://www.topografix.com/GPX/1/1">'
         '<trk><name>trajet</name><trkseg>' + "".join(
             f'<trkpt lat="{la:.7f}" lon="{lo:.7f}"><ele>50</ele><time>{d:%Y-%m-%dT%H:%M:%SZ}</time></trkpt>'
             for la, lo, d in pts) + "</trkseg></trk></gpx>\n")
    f = SESSION / "trajet.gpx"
    f.write_text(g)
    return f


def gps(cible: str, intervalle: float) -> tuple[str, str]:
    """Renvoie (description, erreur)."""
    w, px, py = _panneau()
    if not w:
        return "", "Impossible d'ouvrir le panneau Simulation > Activity Data du simulateur."
    if _lecture_en_cours(px, py):
        _clic(px + REL_LECTURE[0], py + REL_LECTURE[1])
    c = cible.strip()
    if c.lower() in ("stop", "arret", "arrêt", "pause"):
        _exec(f"xdotool windowunmap {w}")
        return "GPS simulé mis en pause", ""
    if c.lower() in ("simulation", "auto", "aleatoire", "aléatoire"):
        _clic(px + REL_SOURCE[0], py + REL_SOURCE[1], 0.8)
        _clic(px + REL_SOURCE[0] - 12, py + REL_SOURCE[1] + 58, 0.8)   # 3e choix (liste centrée sur le choix actuel)
        desc = "données simulées automatiques (trajet généré par le simulateur)"
    else:
        if c.lower().endswith((".gpx", ".fit")):
            src = projet(c) if not c.startswith(str(SESSION)) else Path(c)
            if not src.exists():
                return "", f"Fichier introuvable : {src}"
            f = SESSION / ("trace" + src.suffix.lower())
            shutil.copy(src, f)
            desc = f"relecture du fichier {src.name}"
        else:
            points = []
            for morceau in c.split(";"):
                m = re.match(r"\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$", morceau)
                if not m or not (-90 <= float(m[1]) <= 90 and -180 <= float(m[2]) <= 180):
                    _exec(f"xdotool windowunmap {w}")
                    return "", ("gps : cible = « lat,lon » (position fixe), « lat,lon;lat,lon;… » (trajet, `secondes` = "
                                "durée entre deux points), un fichier .gpx/.fit du projet, « simulation » ou « stop ».")
                points.append((float(m[1]), float(m[2])))
            if len(points) > 500:
                return "", "gps : 500 points maximum."
            f = _ecrire_gpx(points, intervalle)
            desc = (f"position fixe {points[0][0]},{points[0][1]}" if len(points) == 1 else
                    f"trajet de {len(points)} points ({int(intervalle * (len(points) - 1))} s), départ {points[0][0]},{points[0][1]}")
        _clic(px + REL_SOURCE[0], py + REL_SOURCE[1], 0.8)
        _clic(px + REL_SOURCE[0] - 12, py + REL_SOURCE[1] - 58, 0.8)   # 1er choix « FIT/GPX Playable File »
        _clic(px + REL_CHARGER[0], py + REL_CHARGER[1], 1.5)
        d = _exec("xdotool search --name 'Open FIT or GPX' | head -1").stdout.strip()
        if not d:
            _exec(f"xdotool windowunmap {w}")
            return "", "La boîte d'ouverture de fichier du simulateur ne s'est pas ouverte."
        _exec(f"xdotool windowfocus --sync {d} key ctrl+l; sleep 0.4; xdotool type --delay 5 '/w/{f.name}'; "
              "xdotool key Return; sleep 1.5")
    _clic(px + REL_LECTURE[0], py + REL_LECTURE[1], 0.5)
    _exec(f"xdotool windowunmap {w}")
    return desc, ""


def _ecran_vide(chemin) -> bool:
    try:
        f = Path(chemin or "")
        if not f.is_file():
            return False
        if f.stat().st_size < 2000:
            return True
        r = subprocess.run(["magick", "identify", "-format", "%k", str(f)], capture_output=True, text=True, timeout=20)
        return r.stdout.strip().isdigit() and int(r.stdout.strip()) <= 3
    except Exception:  # noqa: BLE001
        return False


def action(action: str, cible: str = "", x: int = -1, y: int = -1, secondes: float = 1.0, question: str = "") -> str:
    if not _sim_actif():
        return "Le simulateur n'est pas lancé (ou a été arrêté) : appelle d'abord garmin_simuler(dossier)."
    if _etat().get("appli_remplacee"):
        return ("⛔ garmin_tests a remplacé ton appli dans le simulateur : l'écran serait vide. "
                "Relance garmin_simuler(dossier), puis refais cette action.")
    e = _etat()
    dev = e.get("appareil", "")
    s = _json(DEVICES / dev / "simulator.json")
    ox, oy = DECALAGE
    disp = s.get("display", {}).get("location", {})
    a = action.lower().strip()
    if a in ("bouton", "maintenir"):
        cles = [k for k in s.get("keys", []) if k["id"] == cible.lower() or k.get("behavior", "").lower() == cible.lower()]
        if a == "bouton":
            cles = [k for k in cles if not k.get("isHold")] or cles
        else:
            cles = [k for k in cles if k.get("isHold")] or cles
        if not cles:
            dispo = ", ".join(sorted({k["id"] + "→" + k.get("behavior", "") + (" (maintenir)" if k.get("isHold") else "") for k in s.get("keys", [])}))
            return f"Bouton « {cible} » inconnu sur {dev}. Boutons : {dispo}"
        k = cles[0]
        l = k["location"]
        cx, cy = l["x"] + l["width"] // 2 + ox, l["y"] + l["height"] // 2 + oy
        if a == "maintenir" or k.get("isHold"):
            _exec(f"xdotool mousemove {cx} {cy} mousedown 1 && sleep {max(1.5, secondes)} && xdotool mouseup 1")
        else:
            _exec(f"xdotool mousemove {cx} {cy} click 1")
        desc = f"bouton {k['id']} ({k.get('behavior', '')}{', maintenu' if a == 'maintenir' or k.get('isHold') else ''})"
    elif a == "toucher":
        if not s.get("display", {}).get("isTouch"):
            return f"{dev} n'est pas tactile : utilise les boutons."
        if not (0 <= x < disp["width"] and 0 <= y < disp["height"]):
            return f"Coordonnées hors écran : l'écran fait {disp['width']}x{disp['height']} (0,0 = coin haut-gauche)."
        avant = ""
        if capture(None, "").get("ecran"):          # état EXACT juste avant le toucher
            avant = str(SESSION / "ecran-avant-toucher.png")
            shutil.copy(SESSION / "ecran.png", avant)
        _exec(f"xdotool mousemove {disp['x'] + ox + x} {disp['y'] + oy + y} click 1")
        desc = f"toucher ({x},{y})"
    elif a == "balayer":
        cxm, cym = disp["x"] + ox + disp["width"] // 2, disp["y"] + oy + disp["height"] // 2
        d = {"haut": (0, -1), "bas": (0, 1), "gauche": (-1, 0), "droite": (1, 0)}.get(cible.lower())
        if not d:
            return "balayer : cible = haut, bas, gauche ou droite (sens du mouvement du doigt)."
        dist = int(min(disp["width"], disp["height"]) * 0.35)
        x0, y0 = cxm - d[0] * dist, cym - d[1] * dist
        pas = " ".join(f"mousemove {x0 + d[0] * dist * 2 * i // 6} {y0 + d[1] * dist * 2 * i // 6} sleep 0.02" for i in range(1, 7))
        _exec(f"xdotool mousemove {x0} {y0} mousedown 1 sleep 0.02 {pas} mouseup 1")
        desc = f"balayage vers {cible}"
    elif a == "gps":
        desc, err = gps(cible, secondes if secondes != 1.0 else 5.0)
        if err:
            return err
        time.sleep(2.5)
    elif a == "attendre":
        time.sleep(min(max(secondes, 0.5), 30))
        desc = f"attente {secondes} s"
    elif a in ("capture", "regarder"):
        desc = "capture"
    else:
        return "action : bouton, maintenir, toucher, balayer, attendre, capture."
    time.sleep(0.8)
    _attendre_stable(5)
    p = Path(e["projet"]) if e.get("projet") else None
    c = capture(p, desc)
    controle = _controle(c, dev)
    brut = _console_brute()
    console = _console_nouvelle()
    if a == "toucher":
        controle += "\n" + _noter_test_tactile(p, dev, x, y, avant, str(SESSION / "ecran.png"), brut, console)
    if _ecran_vide(c.get("ecran")):
        controle = ("🛑 ÉCRAN VIDE : la capture est unie (gris/noir) — le simulateur est mort, figé ou l'appli n'est pas lancée. "
                    "Cette capture ne prouve RIEN. Relance garmin_simuler et attends que l'appli s'affiche avant de continuer.\n" + controle)
    return (f"✔ {desc} sur {dev}.\nCapture : {c.get('copie') or c.get('ecran')}\n"
            f"👁 CE QUE MONTRE L'ÉCRAN (vision) : {voir(c['ecran'], question) if c.get('ecran') else '(pas de capture)'}\n"
            f"{controle}\n"
            f"Console (nouvelles lignes) :\n{console or '(rien de neuf)'}{_plantage(console)}")


def tests(dossier: str, appareil: str = "") -> str:
    p = projet(dossier)
    statiques, info = analyser(p)
    dev, pb = _cible(p, appareil, info)
    if not dev:
        return "❌ " + pb
    SESSION.mkdir(exist_ok=True)
    r = compiler(p, dev, tests=True)
    if not r["ok"]:
        return rapport_compilation(r, dev, statiques) + "\n⛔ Les tests ne peuvent pas tourner tant que ça ne compile pas."
    err = sim_demarrer()
    if err:
        return err
    _exec("pkill -f 'monkeydo|com.garmin.monkeybrains.monkeydo' ; true")
    res = _exec(f"cd /w && timeout 150 /home/user/.Garmin/ConnectIQ/Sdks/current/bin/monkeydo /w/tests.prg {dev} -t 2>&1", timeout=180)
    out = res.stdout + res.stderr
    lignes = [l for l in out.splitlines() if l.strip()]
    bilan = re.search(r"passed=(\d+), failed=(\d+), errors=(\d+)", out)
    passe, echec = (int(bilan[1]), int(bilan[2]) + int(bilan[3])) if bilan else (0, 0)
    if passe == 0 and echec == 0:
        return ("⚠️ Aucun résultat de test lu. Y a-t-il des fonctions (:test) ? (ex. source/Tests.mc avec "
                "`(:test) function testX(logger as Logger) as Boolean { … return true; }`)\nSortie :\n" + polyglotte._couper(out))
    tete = "✅ TOUS LES TESTS PASSENT" if echec == 0 else f"❌ {echec} TEST(S) EN ÉCHEC"
    e = _etat()
    e["appli_remplacee"] = True        # les tests ont pris la place de l'appli dans le simulateur
    (SESSION / "etat.json").write_text(json.dumps(e))
    return (f"{tete} ({passe} réussi(s), {echec} échec(s)) sur {dev}.\n" + polyglotte._couper("\n".join(lignes)) +
            "\n\nℹ️ Les tests ont REMPLACÉ ton appli dans le simulateur : relance garmin_simuler avant tout garmin_action.")


# ───────────────────────── documentation hors-ligne ─────────────────────────

class _Texte(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts, self.titre, self._skip, self._h = [], "", 0, None

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "nav"):
            self._skip += 1
        if tag in ("h1", "h2", "h3", "h4"):
            self._h = tag
            self.parts.append("\n\n§§" + tag + " ")
        elif tag in ("p", "div", "li", "tr", "pre", "br", "dt", "dd"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "nav"):
            self._skip = max(0, self._skip - 1)
        if tag == self._h:
            self._h = None
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def construire_index() -> int:
    morceaux = []
    for f in (SDK / "doc").rglob("*.html"):
        t = _Texte()
        try:
            t.feed(f.read_text(errors="replace"))
        except Exception:  # noqa: BLE001
            continue
        txt = re.sub(r"[ \t]+", " ", "".join(t.parts))
        txt = re.sub(r"\n\s*\n+", "\n", txt)
        page = str(f.relative_to(SDK / "doc"))
        for bloc in re.split(r"\n§§h[1-4] ", "\n" + txt):
            bloc = bloc.strip()
            if len(bloc) < 40:
                continue
            titre = bloc.split("\n", 1)[0][:120]
            for i in range(0, len(bloc), 3500):
                morceaux.append({"page": page, "titre": titre, "texte": bloc[i:i + 3500]})
    for f in (SDK / "samples").rglob("*"):
        if f.suffix in (".mc", ".xml", ".jungle") and f.is_file():
            morceaux.append({"page": "samples/" + str(f.relative_to(SDK / "samples")), "titre": "Exemple officiel : " + f.name,
                             "texte": f.read_text(errors="replace")[:6000]})
    DOC_INDEX.write_text(json.dumps(morceaux, ensure_ascii=False))
    return len(morceaux)


_INDEX = None


def doc(recherche: str = "", page: str = "", n: int = 5) -> str:
    global _INDEX
    if _INDEX is None:
        if not DOC_INDEX.exists():
            construire_index()
        _INDEX = json.loads(DOC_INDEX.read_text())
    if page:
        blocs = [m for m in _INDEX if m["page"] == page or m["page"].endswith(page)]
        if not blocs:
            return f"Page « {page} » introuvable."
        return polyglotte._couper("\n\n".join(f"## {m['titre']}\n{m['texte']}" for m in blocs))[:12000]
    mots = [m for m in re.findall(r"[\w.]+", recherche.lower()) if len(m) > 1]
    if not mots:
        return "Donne des mots-clés (ex. « Menu2 addItem », « Storage setValue », « onKey », « Lang.format »)."
    notes = []
    for m in _INDEX:
        t, ti, pg = m["texte"].lower(), m["titre"].lower(), m["page"].lower()
        s = sum(t.count(w) + 8 * ti.count(w) + 6 * pg.count(w) for w in mots)
        s *= sum(1 for w in mots if w in t or w in ti or w in pg)
        if s:
            notes.append((s, m))
    notes.sort(key=lambda z: -z[0])
    out = []
    for s, m in notes[:max(1, min(n, 10))]:
        t = m["texte"]
        k = min((t.lower().find(w) for w in mots if w in t.lower()), default=0)
        debut = max(0, k - 400)
        out.append(f"### {m['page']} — {m['titre']}\n{t[debut:debut + 1800]}")
    return ("\n\n".join(out) + "\n\n(Page entière : garmin_doc(page=\"<chemin>\").)") if out else "Rien trouvé."
