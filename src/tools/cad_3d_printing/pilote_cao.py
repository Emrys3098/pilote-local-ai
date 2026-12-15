"""Atelier CAO dans Pilote (06/12/2026) — outils cao_* pour les projets d'impression 3D (Elegoo Centauri Carbon 2).
Qwen modélise À LA COTE en build123d ; ce qui se SCULPTE (cavalier d'échecs, figurine…) est délégué à l'IA image→3D de
Création (image de référence puis TRELLIS/Pixal3D), réparé, puis FUSIONNÉ avec des parties cotées (socle, aimant).
Les pièces vivent dans <projet>/cao/<nom>/ (STEP/STL/3MF, piece.py, aperçu). Les fonctions réelles sont celles de
~/scripts/cao_mcp/cao_server.py, appelées avec le venv CAO (le venv de Pilote n'a pas build123d)."""
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ICI = Path(__file__).resolve().parent
PY = ICI / ".venv" / "bin" / "python3"
ANIM = Path.home() / "scripts" / "animation"
SUFFIXE_IMAGE = (", single subject, full view, plain light background, no cast shadow, centered, "
                 "sculpture for 3D printing, solid chunky shapes, no thin protruding parts")

_S = {"type": "string"}


def _fn(nom, desc, props, requis=()):
    return {"type": "function", "function": {"name": nom, "description": desc, "parameters": {
        "type": "object", "properties": props, "required": list(requis)}}}


OUTILS = [
    _fn("cao_modeliser", "Modélise une pièce À LA COTE (mm) : script Python build123d COMPLET (`from build123d import *`) qui "
        "définit `piece` (ou `pieces` = {nom: pièce}). Exécuté en bac à sable → cao/<nom>/ : piece.py, .step, .stl, .3mf + "
        "mesures exactes (dimensions, volume, masse, validité, étanchéité, plateau 256³) et l'APERÇU 4 vues t'est MONTRÉ. "
        "Le script peut faire des print() de vérification (piece.is_inside(Vector(x,y,z)), bounding_box()…).",
        {"nom": _S, "code": _S, "matiere": {"type": "string", "description": "PLA (défaut), PETG, ABS, ASA, TPU…"}},
        ["nom", "code"]),
    _fn("cao_regarder", "Te MONTRE l'aperçu 4 vues (perspective, face, côté, dessus, échelle) d'une pièce cao/<nom>.",
        {"nom": _S, "piece": {"type": "string", "description": "morceau précis si la pièce en a plusieurs"}}, ["nom"]),
    _fn("cao_generer_image", "SCULPTURE, étape 1 : fait générer par l'IA d'images l'image de référence d'une forme SCULPTÉE "
        "(cavalier, figurine, tête…) → cao/references/<id>.png, qui t'est MONTRÉE. prompt_anglais décrit UN sujet (le moteur "
        "ajoute : vue complète, fond uni, formes massives imprimables). ~1 min. Vérifie l'image avant cao_sculpter.",
        {"id": _S, "prompt_anglais": _S, "graine": {"type": "integer", "description": "0 = au hasard"}}, ["id", "prompt_anglais"]),
    _fn("cao_sculpter", "SCULPTURE, étape 2 : l'IA image→3D (TRELLIS.2/Pixal3D, locale) transforme cao/references/<id>.png "
        "en maillage 3D → cao/sculptures/<id>.glb. LONG (plusieurs minutes, Qwen mis en pause puis relancé). Ensuite : "
        "cao_importer pour le rendre imprimable.",
        {"id": _S, "moteur": {"type": "string", "description": "pixal3d (défaut) ou trellis2"}}, ["id"]),
    _fn("cao_importer", "SCULPTURE, étape 3 : rend un maillage sculpté IMPRIMABLE → pièce cao/<nom> : réparation (trous, "
        "faces inversées, géométrie ouverte ; sinon remaillage étanche par voxels de 1/finesse), réduction des triangles, "
        "rotation (« x90 », « y-90 z45 »), mise à l'échelle (l'axe `axe` mesurera taille_mm), base coupée à plat "
        "(couper_base_mm), centrage, pose à Z=0, ÉPAISSEUR MINIMALE mesurée (alerte < 0,8 mm). L'aperçu t'est MONTRÉ.",
        {"nom": _S, "source": {"type": "string", "description": "chemin dans le projet, ex. cao/sculptures/cavalier.glb"},
         "taille_mm": {"type": "number"}, "axe": {"type": "string", "description": "x|y|z (défaut z)"},
         "rotation": _S, "couper_base_mm": {"type": "number"},
         "finesse": {"type": "integer", "description": "100-800, défaut 400"}}, ["nom", "source"]),
    _fn("cao_fusionner", "Assemble au centième une pièce HYBRIDE : elements = liste ordonnée de {\"piece\": nom d'une pièce cao/, "
        "\"operation\": \"union\"|\"soustraire\"|\"intersection\" (le 1er = base), \"decalage\": [x,y,z] mm, \"rotation_z\": degrés}. "
        "Ex. cavalier : socle coté (cao_modeliser) + union tête sculptée (cao_importer) décalée sur le socle − logement "
        "d'aimant. Booléens exacts, résultat étanche → cao/<nom>, aperçu MONTRÉ, mesures et épaisseur minimale.",
        {"nom": _S, "elements": {"type": "array", "items": {"type": "object"}}}, ["nom", "elements"]),
    _fn("cao_decouper", "Découpe une pièce pour l'Elegoo Centauri Carbon 2 (profils officiels, buse 0,4) → G-code dans "
        "cao/<nom>/decoupe/, temps d'impression, grammes de filament, couches. N'envoie RIEN à l'imprimante. "
        "qualite : 0.12mm Fine | 0.16mm Optimal | 0.20mm Standard | 0.20mm Strength | 0.24mm Draft.",
        {"nom": _S, "qualite": _S, "filament": _S, "remplissage_pct": {"type": "integer"}, "supports": {"type": "boolean"}},
        ["nom"]),
    _fn("cao_pieces", "Liste les pièces du projet (cao/) avec dimensions et fichiers.", {}),
]
NOMS = {o["function"]["name"] for o in OUTILS}
ALIASES = {"modeliser": "cao_modeliser", "cao_apercu": "cao_regarder", "cao_importer_maillage": "cao_importer"}
LIBELLES = {"cao_modeliser": "modélise", "cao_regarder": "regarde la pièce", "cao_generer_image": "dessine la référence de",
            "cao_sculpter": "sculpte en 3D", "cao_importer": "rend imprimable", "cao_fusionner": "assemble",
            "cao_decouper": "découpe pour l'imprimante", "cao_pieces": "liste les pièces"}
PROGRES = ("cao_modeliser", "cao_importer", "cao_fusionner", "cao_sculpter", "cao_generer_image")

REGLES = """
PROJET D'IMPRESSION 3D (CAO) — imprimante de l'utilisateur : Elegoo Centauri Carbon 2 (FDM, buse 0,4, plateau 256×256×256).
- Les pièces vivent dans cao/<nom>/ et se créent UNIQUEMENT avec les outils cao_* (pas avec ecrire_fichier/executer).
- PIÈCE COTÉE (géométrique, mécanique, de révolution : plateau, pion, tour, fou, roi, dame, socle, boîtier…) → cao_modeliser
  en build123d, À LA COTE. Une pièce de révolution = profil 2D dans Plane.XZ puis revolve(axis=Axis.Z).
- FORME SCULPTÉE (organique : tête de cheval, visage, animal, figurine) → tu NE la modélises PAS en code : délègue à l'IA 3D
  (cao_generer_image → regarde l'image → cao_sculpter → cao_importer), puis cao_fusionner avec les parties cotées
  (socle commun, logement d'aimant, tenon). La sculpture apporte la forme ; les cotes viennent TOUJOURS de build123d.
- Défauts des IA 3D à corriger systématiquement : maillage ouvert (cao_importer le ferme), échelle (taille_mm), orientation
  (rotation), base non plane (couper_base_mm puis socle coté), détails trop fins (< 0,8 mm signalé : agrandir, prompt « chunky »,
  ou nouvelle image) — on corrige localement, on ne régénère pas en boucle (2 essais d'image au plus par sculpture).
- Imprimabilité FDM : parois ≥ 1,2 mm, jeux d'emboîtement 0,2-0,3 mm par côté, trous +0,2 mm, surplombs ≤ 45° sans support,
  pièce posée à plat sur Z=0, un seul corps (sauf assemblage voulu).
- VÉRIFIE PAR LA MESURE : chaque cote de l'objectif est vérifiée par un print() dans le script (bounding_box, is_inside,
  volume) ; l'aperçu MONTRÉ sert à attraper les erreurs grossières. Une série (ex. 8 pions) partage les MÊMES constantes.
- Preuve d'une étape : cao_modeliser/cao_fusionner sans ⚠ + aperçu regardé ; pour une pièce finie, cao_decouper (temps, filament).
"""


def actif(objectif: str, plan: str, status: dict) -> bool:
    if status.get("cao"):
        return True
    return bool(re.search(r"impression 3d|imprimer en 3d|imprim\w* 3d|\bCAO\b|\bSTL\b|build123d|Centauri", objectif or "", re.I))


def _appel(projet: Path, fonction: str, *args, delai: int = 1800) -> str:
    racine = Path(projet) / "cao"
    racine.mkdir(parents=True, exist_ok=True)
    r = subprocess.run([str(PY), "-c", "import sys, json; sys.path.insert(0, sys.argv[1]); import cao_server as s; "
                        "print(getattr(s, sys.argv[2])(*json.loads(sys.argv[3])))",
                        str(ICI), fonction, json.dumps(list(args))],
                       capture_output=True, text=True, timeout=delai,
                       env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "CAO_RACINE": str(racine),
                            "LANG": "C.UTF-8"})
    out = r.stdout.strip()
    if r.returncode:
        out += "\nErreur : " + r.stderr.strip()[-1500:]
    return out.replace(str(racine) + "/", "cao/")


def _apercu(projet: Path, nom: str, piece: str = "") -> list[str]:
    _appel(projet, "cao_apercu", nom, piece)
    pngs = sorted((Path(projet) / "cao" / nom).glob("*_apercu.png"), key=lambda p: p.stat().st_mtime, reverse=True)
    return [str(pngs[0])] if pngs else []


def _ident(x) -> str:
    x = str(x or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_\-]{0,63}", x):
        raise ValueError("nom/id invalide : lettres, chiffres, - et _ (ex. « cavalier-blanc »)")
    return x


def _creation():
    if str(ANIM) not in sys.path:
        sys.path.insert(0, str(ANIM))
    from plateau import creation  # noqa: PLC0415  (client Création : urllib seul)
    return creation


def executer(projet: Path, fn: str, args: dict) -> dict:
    """→ {"texte": str, "images": [chemins à MONTRER]}"""
    fn = ALIASES.get(fn, fn)
    projet = Path(projet)
    try:
        if fn == "cao_modeliser":
            nom = _ident(args.get("nom"))
            code = args.get("code") or ""
            if not code.strip():
                return {"texte": "Refusé : `code` vide (script build123d complet).", "images": []}
            t = _appel(projet, "cao_modeliser", nom, code, args.get("matiere") or "PLA")
            imgs = _apercu(projet, nom) if t.startswith("Pièce") else []
            return {"texte": t, "images": imgs}
        if fn == "cao_regarder":
            nom = _ident(args.get("nom"))
            imgs = _apercu(projet, nom, args.get("piece") or "")
            return {"texte": "Aperçu de " + nom if imgs else f"Pas de pièce cao/{nom} (ou pas de STL).", "images": imgs}
        if fn == "cao_pieces":
            return {"texte": _appel(projet, "cao_pieces"), "images": []}
        if fn == "cao_decouper":
            nom = _ident(args.get("nom"))
            return {"texte": _appel(projet, "cao_decouper", nom, "", args.get("qualite") or "0.20mm Standard",
                                    args.get("filament") or "Elegoo PLA @ECC2", int(args.get("remplissage_pct") or 15),
                                    bool(args.get("supports"))), "images": []}
        if fn == "cao_importer":
            nom = _ident(args.get("nom"))
            src = (projet / str(args.get("source") or "")).resolve()
            if projet.resolve() not in src.parents or not src.is_file():
                return {"texte": f"Source introuvable dans le projet : {args.get('source')}", "images": []}
            t = _appel(projet, "cao_importer_maillage", str(src), nom, float(args.get("taille_mm") or 0),
                       args.get("axe") or "z", args.get("rotation") or "", float(args.get("couper_base_mm") or 0),
                       int(args.get("finesse") or 400))
            return {"texte": t, "images": _apercu(projet, nom) if t.startswith("Importé") else []}
        if fn == "cao_fusionner":
            nom = _ident(args.get("nom"))
            el = args.get("elements")
            if isinstance(el, str):
                el = json.loads(el)
            t = _appel(projet, "cao_fusionner", nom, el)
            return {"texte": t, "images": _apercu(projet, nom) if t.startswith("Fusion") else []}
        if fn == "cao_generer_image":
            ident = _ident(args.get("id"))
            prompt = str(args.get("prompt_anglais") or "").strip()
            if not prompt:
                return {"texte": "prompt_anglais manquant.", "images": []}
            c = _creation()
            jid = c.soumettre("generer_image", {"prompt_anglais": prompt.rstrip(" ,.") + SUFFIXE_IMAGE, "modele": "qwen-image",
                                                "largeur": 1024, "hauteur": 1024, "graine": int(args.get("graine") or 0),
                                                "nombre": 1})
            job = c.attendre(jid)
            if job.get("etat") != "termine":
                return {"texte": "Génération d'image échouée : " + c.message_echec(job), "images": []}
            imgs = c.fichiers(job, ".png") or c.fichiers(job, ".jpg") or c.fichiers(job, ".webp")
            refs = projet / "cao" / "references"
            refs.mkdir(parents=True, exist_ok=True)
            dest = refs / f"{ident}.png"
            from PIL import Image  # noqa: PLC0415
            Image.open(imgs[0]).convert("RGB").save(dest, "PNG")
            return {"texte": f"✅ Image de référence cao/references/{ident}.png (travail {jid}). Regarde-la : sujet unique, "
                             "entier, formes massives sans parties fines. Si elle convient : cao_sculpter.", "images": [str(dest)]}
        if fn == "cao_sculpter":
            ident = _ident(args.get("id"))
            image = projet / "cao" / "references" / f"{ident}.png"
            if not image.is_file():
                return {"texte": f"cao/references/{ident}.png absente : cao_generer_image d'abord.", "images": []}
            c = _creation()
            t0 = time.time()
            jid = c.soumettre("image_vers_3d", {"image": str(image.resolve()), "moteur": args.get("moteur") or "pixal3d",
                                                "retirer_fond": True, "texture": 1024, "faces": 300000, "graine": 0})
            job = c.attendre(jid)
            if job.get("etat") != "termine":
                return {"texte": "Sculpture 3D échouée : " + c.message_echec(job), "images": []}
            glbs = c.fichiers(job, ".glb")
            dest = projet / "cao" / "sculptures" / f"{ident}.glb"
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(glbs[0], dest)
            ok = c.attendre_qwen()
            return {"texte": f"✅ Sculpture 3D cao/sculptures/{ident}.glb ({(time.time() - t0) / 60:.1f} min, travail {jid}). "
                             f"Ensuite : cao_importer(nom, source=\"cao/sculptures/{ident}.glb\", taille_mm…)."
                             + ("" if ok else "\n⚠️ Halogen tarde à revenir après la génération."), "images": []}
        return {"texte": f"Outil inconnu : {fn}", "images": []}
    except subprocess.TimeoutExpired:
        return {"texte": f"{fn} : délai dépassé.", "images": []}
    except Exception as e:  # noqa: BLE001
        return {"texte": f"{fn} : erreur {type(e).__name__}: {e}", "images": []}
