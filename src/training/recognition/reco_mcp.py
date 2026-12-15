"""Serveur MCP « Reconnaissance » (25/11/2026) : Qwen apprend à reconnaître CE QUE L'ADMIN VEUT (navires, consoles,
avions, objets…) sur une photo — même partielle, floue, en noir et blanc ou infrarouge — en suivant la méthode que
l'admin lui enseigne pour chaque DOMAINE. Pont mcpo :8027 (unité reco-mcp). Données : ~/data/reconnaissance.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from collections import Counter
from pathlib import Path

from mcp.server.mcpserver import MCPServer

import base as B
import taches as TA

mcp = MCPServer("reconnaissance")
UPLOADS = Path("/home/user/data/open-webui/uploads")
EXT_IMG = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}

METHODE = """MÉTHODE GÉNÉRALE (valable pour tout domaine ; la méthode propre au domaine, écrite par l'admin, passe avant) :
1. reco_grille(domaine) : relis la description, la méthode, les critères et les consignes de l'admin.
2. Regarde la photo et remplis les critères VISIBLES (« inconnu » sinon, n'invente jamais), d'abord ceux qui
   réduisent le plus les choix (le « groupe » : pays, fabricant… selon le domaine).
3. Si l'objet est vu de côté ou de trois-quarts : relève en pixels ses extrémités et ses éléments repères →
   reco_mesurer → proportions (et taille réelle si distance/focale connues).
4. reco_identifier(domaine, observations, image, ratios, longueur_m) : classement des fiches, identifiants connus,
   photos de référence les plus ressemblantes.
5. Réponds avec le POURQUOI (ce qui concorde / contredit) et une confiance honnête ; 2-3 alternatives si c'est
   serré. Si l'admin te corrige : reco_corriger.
APPRENDRE UN NOUVEAU SUJET : reco_domaine (créer), puis l'admin t'explique quoi regarder → reco_critere /
reco_consigne / reco_domaine(methode=…) ; ensuite fiches (reco_fiche), images (reco_telecharger,
reco_images_ajouter), reco_indexer_images, reco_annoter_lot, reco_consolider."""


def _image(src: str) -> Path:
    if not src:
        raise FileNotFoundError("aucune image")
    p = Path(src).expanduser()
    if p.is_file():
        return p
    if src in ("derniere", "dernière", "last"):
        hits = sorted((f for f in UPLOADS.iterdir() if f.suffix.lower() in EXT_IMG), key=lambda f: f.stat().st_mtime, reverse=True)
    else:
        hits = sorted(UPLOADS.glob("*" + Path(src).name), key=lambda f: f.stat().st_mtime, reverse=True)
    if not hits:
        raise FileNotFoundError(f"image introuvable : {src!r} (chemin, nom du fichier envoyé dans le chat, ou « derniere »)")
    return hits[0]


def _json(x) -> str:
    return json.dumps(x, ensure_ascii=False, indent=1)


def _dom(domaine: str) -> B.Domaine:
    return B.Domaine(domaine)


def _garde(fn):
    """Erreurs lisibles pour Qwen (domaine inconnu, image introuvable…) au lieu d'une trace Python."""
    import functools

    @functools.wraps(fn)
    def f(*a, **k):
        try:
            return fn(*a, **k)
        except (LookupError, FileNotFoundError, ValueError) as e:
            return f"⚠️ {e}"
    return f


# ── domaines ─────────────────────────────────────────────────────────────────────────────────────────────────────────
@mcp.tool()
def reco_domaines() -> str:
    """Liste les DOMAINES de reconnaissance (sujets que l'admin t'a appris : navires, consoles, avions…) avec leur
    description et leur contenu, et les modèles de grille disponibles pour en créer un nouveau."""
    out = []
    for n in B.domaines():
        D = B.Domaine(n)
        g = D.grille()
        with D.db() as c:
            nf = c.execute("select count(*) from fiches").fetchone()[0]
            ni = c.execute("select count(*) from images where exclue=0").fetchone()[0]
        out.append(f"- {n} : {g.get('description') or '(sans description)'} — {len(g['criteres'])} critères, "
                   f"{len(g['consignes'])} consignes, {nf} fiches, {ni} images")
    mods = B.modeles()
    return ("DOMAINES :\n" + ("\n".join(out) or "(aucun)") + "\n\nMODÈLES DE GRILLE (pour reco_domaine(modele=…)) :\n"
            + ("\n".join(f"- {k} : {v}" for k, v in mods.items()) or "(aucun)") + "\n\n" + METHODE)


@mcp.tool()
@_garde
def reco_domaine(nom: str, description: str = "", methode: str = "", modele: str = "") -> str:
    """CRÉE un domaine de reconnaissance (n'importe quel sujet : « navires », « consoles », « avions », « montres »…)
    ou MODIFIE sa description / sa méthode. description : ce qu'on reconnaît et ce qu'on veut savoir (ex. « consoles
    de jeu : fabricant, modèle, révision »). methode : la façon de raisonner que l'admin t'enseigne pour CE domaine
    (dans quel ordre regarder, ce qui prime). modele : partir d'une grille modèle (reco_domaines) — sinon grille vide,
    à remplir avec l'admin (reco_critere). Ne crée un domaine que si l'admin le demande."""
    existe = B.cle(nom) in B.domaines()
    D = B.Domaine(nom) if existe else B.Domaine.creer(nom, description, modele, methode)
    if existe and (description or methode):
        D.modifier_infos(description, methode)
    g = D.grille()
    return (f"Domaine « {D.nom} » {'mis à jour' if existe else 'créé'} : {g.get('description') or '(sans description)'} — "
            f"{len(g['criteres'])} critères.\nMéthode : {g.get('methode') or '(aucune : demande à l admin comment raisonner)'}")


# ── ce que l'admin enseigne ──────────────────────────────────────────────────────────────────────────────────────────
@mcp.tool()
@_garde
def reco_grille(domaine: str, famille: str = "") -> str:
    """Grille d'un domaine : description, méthode de l'admin, CRITÈRES à observer (valeurs permises, poids, à quoi ils
    servent) et CONSIGNES de l'admin. À lire AVANT d'identifier ou d'annoter. famille : filtre optionnel."""
    D = _dom(domaine)
    g = D.grille()
    out = [f"DOMAINE « {D.nom} » : {g.get('description') or '(sans description)'}",
           "MÉTHODE DE L'ADMIN : " + (g.get("methode") or "(aucune)"), "", METHODE, "",
           "CRITÈRES (id — nom [type, poids, sert à] : valeurs) :"]
    for c in g["criteres"]:
        if famille and B.norm(famille) not in B.norm(c.get("famille", "")):
            continue
        v = " | ".join(c.get("valeurs") or []) or c.get("question", "")
        out.append(f"- [{c.get('famille', '')}] {c['id']} — {c.get('nom', c['id'])} [{c['type']}, poids {c['poids']}, "
                   f"{c.get('sert_a', '')}] : {v}" + (f"\n    consigne : {c['consigne']}" if c.get("consigne") else ""))
    if not g["criteres"]:
        out.append("(aucun critère : demande à l'admin ce qu'il faut regarder, puis reco_critere)")
    out += ["", "CONSIGNES DE L'ADMIN :"] + ([f"#{c['id']} [{c.get('famille') or 'général'}] {c['texte']} ({c['par']}, {c['quand']})"
                                            for c in g["consignes"]] or ["(aucune pour l'instant)"])
    return "\n".join(out)


@mcp.tool()
@_garde
def reco_critere(domaine: str, id: str, nom: str = "", famille: str = "", question: str = "", type: str = "",
                 valeurs: list[str] | None = None, sert_a: str = "", poids: int = 0, consigne: str = "",
                 supprimer: bool = False) -> str:
    """Ajoute / modifie un CRITÈRE d'observation d'un domaine quand l'admin explique quoi regarder (ex. consoles :
    « forme du logo », « nombre de ports manette » ; navires : « position du matricule »). id court (ex. ports_manette) ;
    type : choix | choix_multiple | texte | nombre | identifiant (texte lu qui désigne UN objet précis : matricule,
    numéro de série, immatriculation, nom peint…) ; valeurs : liste des valeurs permises ; poids 1 (indice) à 3 (très
    discriminant) ; sert_a : ce qu'il aide à trouver (groupe, catégorie, fiche, exemplaire) ; consigne : comment
    l'observer. supprimer=True pour le retirer."""
    c = _dom(domaine).modifier_critere(id, {"nom": nom, "famille": famille, "question": question, "type": type,
                                            "valeurs": valeurs, "sert_a": sert_a, "poids": poids or None,
                                            "consigne": consigne}, supprimer)
    return "Critère supprimé." if c is None else "Critère enregistré :\n" + _json(c)


@mcp.tool()
@_garde
def reco_consigne(domaine: str, texte: str = "", famille: str = "", critere: str = "", par: str = "admin",
                  retirer_id: int = 0) -> str:
    """Enregistre une CONSIGNE de l'admin pour un domaine, mot pour mot ou fidèlement résumée (ex. « matricule blanc
    ombré de noir à l'avant : … », « boutons colorés en losange : … »). Relue à chaque identification et donnée à
    chaque annotation. par : « admin » s'il l'a dite, « Qwen » si c'est ta déduction (à faire confirmer).
    retirer_id : numéro d'une consigne à supprimer."""
    D = _dom(domaine)
    if retirer_id:
        return "Consigne retirée." if D.retirer_consigne(retirer_id) else "Consigne introuvable."
    if not texte.strip():
        return "Texte vide."
    return "Consigne enregistrée :\n" + _json(D.ajouter_consigne(texte, famille, critere, par))


# ── fiches ───────────────────────────────────────────────────────────────────────────────────────────────────────────
@mcp.tool()
@_garde
def reco_fiche(domaine: str, nom: str, groupe: str = "", categorie: str = "", criteres: dict | None = None,
               dimensions: dict | None = None, silhouette: dict | None = None, exemplaires: list[dict] | None = None,
               sources: str = "", notes: str = "", par: str = "Qwen") -> str:
    """Crée ou complète une FICHE = une chose à reconnaître dans le domaine (classe de navire, modèle de console,
    type d'avion…). Fusion avec l'existant.
    groupe : ce qui réduit d'abord les choix (pays, fabricant, marque…) ; categorie : sous-type (frégate, console de
    salon / portable…).
    criteres : {id_critère: valeur ou liste} selon reco_grille.
    dimensions : {"longueur_m": …, "largeur_m": …, "hauteur_m": …, autres…}.
    silhouette : proportions (mêmes noms que reco_mesurer) : positions 0 = début, 1 = fin, ex. {"position_canon": 0.12,
      "hauteur_sur_longueur": 0.27}.
    exemplaires : objets précis connus [{"nom": "Aquitaine", "identifiant": "D 650"}, {"nom": "…", "identifiant": "n° série…"}].
    sources : d'où viennent les infos (Savoirs/Wikipédia hors ligne, admin…). Fiche « à valider » tant que l'admin
    ne l'a pas validée (par="admin" seulement s'il l'a dictée)."""
    return "Fiche enregistrée :\n" + _json(_dom(domaine).enregistrer_fiche(
        nom, groupe, categorie, criteres, dimensions, silhouette, exemplaires, sources, notes, par))


@mcp.tool()
@_garde
def reco_fiche_voir(domaine: str, fiche: str) -> str:
    """Fiche complète (critères, dimensions, proportions, exemplaires/identifiants, nombre d'images)."""
    f = _dom(domaine).fiche(fiche)
    return _json(f) if f else "Fiche introuvable (reco_fiches pour la liste)."


@mcp.tool()
@_garde
def reco_fiches(domaine: str, groupe: str = "", categorie: str = "") -> str:
    """Liste des fiches d'un domaine (filtres optionnels) avec statut et nombre d'images de référence."""
    fs = _dom(domaine).fiches(groupe, categorie)
    return "\n".join(f"- {f['nom']} ({f['groupe']}, {f['categorie']}) — {f['statut']}, {f['n']} images [{f['fiche']}]"
                     for f in fs) or "Aucune fiche."


@mcp.tool()
@_garde
def reco_fiche_valider(domaine: str, fiche: str) -> str:
    """Marque une fiche comme validée — UNIQUEMENT quand l'admin dit qu'elle est juste."""
    return "Fiche validée." if _dom(domaine).valider_fiche(fiche) else "Fiche introuvable."


# ── identification ───────────────────────────────────────────────────────────────────────────────────────────────────
def _ressemblances(D: B.Domaine, image: str, k: int = 40) -> list[dict]:
    if not list(D.index.glob("lot-*.npz")):
        return []
    r = subprocess.run([TA.PY_TORCH, "-I", str(B.ICI / "empreintes_images.py"), "-", "chercher", D.nom, str(_image(image)),
                        str(k), ""], capture_output=True, text=True, timeout=300, cwd=B.ICI)
    lignes = [l for l in r.stdout.splitlines() if l.startswith("[")]
    return json.loads(lignes[-1]) if lignes else []


@mcp.tool()
@_garde
def reco_identifier(domaine: str, observations: dict, image: str = "", longueur_m: float = 0,
                    ratios: dict | None = None, groupe: str = "", nombre: int = 6) -> str:
    """IDENTIFIE ce qu'il y a sur une photo dans un domaine : compare tes observations (critères de reco_grille :
    {id: valeur}) à toutes les fiches, cherche les identifiants lus (matricule, n° de série…) parmi les exemplaires
    connus, compare proportions (reco_mesurer) et taille, et, si image est donnée (chemin, nom du fichier envoyé dans
    le chat ou « derniere »), trouve les photos de référence les plus ressemblantes (même en N&B / infrarouge).
    groupe : à donner seulement s'il est CERTAIN. Lis d'abord reco_grille."""
    D = _dom(domaine)
    res = D.scorer(observations, longueur_m, ratios, groupe)
    sim = []
    if image:
        try:
            sim = _ressemblances(D, image, 40)
        except Exception as e:  # noqa: BLE001
            sim = [{"erreur": str(e)[:200]}]
    par_fiche: dict[str, list] = {}
    for s in sim:
        if "fiche" in s:
            par_fiche.setdefault(s["fiche"], []).append(s)
    for r in res:
        v = par_fiche.get(r["fiche"], [])
        r["ressemblance_max"] = v[0]["ressemblance"] if v else None
        r["photos_proches"] = [x["chemin"] for x in v[:3]]
    nombre = max(1, min(int(nombre), 15))
    out = {"domaine": D.nom, "candidats": [{k: v for k, v in r.items() if v not in ([], None)} for r in res[:nombre]]}
    vus = {r["fiche"] for r in res[:nombre]}
    autres = [{"fiche": f, "ressemblance": v[0]["ressemblance"], "photo": v[0]["chemin"], "exemplaire": v[0].get("exemplaire")}
              for f, v in par_fiche.items() if f not in vus][:5]
    if autres:
        out["visuellement_proches_mais_moins_bien_notes"] = autres
    if sim and "erreur" in sim[0]:
        out["ressemblance_indisponible"] = sim[0]["erreur"]
    elif image and not sim:
        out["ressemblance_indisponible"] = "pas encore d'empreintes d'images (reco_indexer_images)"
    if not res:
        out["note"] = "Aucune fiche dans ce domaine : il faut d'abord créer des fiches (reco_fiche)."
    return _json(out)


@mcp.tool()
def reco_mesurer(points: dict, angle_vue_deg: float = 0, distance_m: float = 0, focale_mm: float = 0,
                 capteur_mm: float = 0, largeur_image_px: float = 0, longueur_connue_m: float = 0) -> str:
    """TRIGONOMÉTRIE d'un objet sur une photo (tout domaine). points (pixels) : debut_x, fin_x (les deux extrémités dans
    la longueur — proue_x/poupe_x acceptés), base_y (bas, sol, flottaison), sommet_y (point le plus haut), et
    <repère>_x / <repère>_y pour des éléments (canon_x, mat_x, logo_x, bouton_x…). angle_vue_deg : 0 = vu de côté,
    ~30-45 = trois-quarts (corrige L·cos(angle)). Renvoie des proportions indépendantes de la distance (0 = début,
    1 = fin) à passer à reco_identifier(ratios=…). Avec distance_m + focale_mm + capteur_mm + largeur_image_px :
    taille réelle estimée. longueur_connue_m : échelle si un objet de taille connue est à côté."""
    try:
        return _json(B.mesurer(points, angle_vue_deg, distance_m, focale_mm, capteur_mm, largeur_image_px, longueur_connue_m))
    except ValueError as e:
        return f"Mesure impossible : {e}"


# ── images de référence ──────────────────────────────────────────────────────────────────────────────────────────────
def _inserer(D: B.Domaine, chemin: Path, fiche: str, exemplaire: str, angle: str, conditions: str, source: str,
             licence: str) -> int:
    with D.db() as c:
        return c.execute("insert or ignore into images (chemin, fiche, exemplaire, angle, conditions, source, licence, auteur,"
                         " annotations, annote_par, ajoute) values (?,?,?,?,?,?,?,?,?,?,?)",
                         (str(chemin), fiche, exemplaire, angle, conditions, source, licence, "", "{}", "", B.maintenant())).rowcount


@mcp.tool()
@_garde
def reco_images_ajouter(domaine: str, source: str, fiche: str, exemplaire: str = "", angle: str = "",
                        conditions: str = "") -> str:
    """Ajoute des images de référence LOCALES (un fichier, un dossier entier, ou une image envoyée dans le chat) à une
    fiche du domaine (créée si besoin). Copiées dans la base ; l'original n'est pas touché."""
    D = _dom(domaine)
    k = B.cle(fiche)
    if not D.fiche(k):
        D.enregistrer_fiche(fiche)
    src = Path(source).expanduser()
    fichiers = [f for f in src.rglob("*") if f.suffix.lower() in EXT_IMG] if src.is_dir() else [_image(source)]
    dossier = D.images / k
    dossier.mkdir(parents=True, exist_ok=True)
    n = 0
    for f in fichiers:
        if B.place_libre_go(D.dossier) < B.RESERVE_GO:
            return f"{n} images ajoutées puis arrêt : place libre < {B.RESERVE_GO:.0f} Go."
        dst = dossier / f"local-{B.cle(f.stem)[:70]}{f.suffix.lower()}"
        if not dst.exists():
            shutil.copy2(f, dst)
        n += _inserer(D, dst, k, exemplaire, angle, conditions, str(f), "local")
    return f"{n} images ajoutées à {D.nom}/{k} ({len(fichiers) - n} déjà présentes). Pense à reco_indexer_images."


@mcp.tool()
def reco_chercher_categories(requete: str) -> str:
    """Cherche le nom EXACT de catégories Wikimedia Commons (en anglais, ex. « Aquitaine class frigate »,
    « PlayStation 2 », « Boeing 737 ») avec leur nombre de fichiers et de sous-catégories (souvent une par objet
    précis). À utiliser avant reco_telecharger."""
    import telecharger_commons as TC
    return _json(TC.chercher_categories(requete))


@mcp.tool()
@_garde
def reco_telecharger(domaine: str, fiche: str, categorie_commons: str, max_images: int = 300, profondeur: int = 2) -> str:
    """Télécharge en arrière-plan des images de référence LIBRES depuis Wikimedia Commons pour une fiche d'un domaine.
    categorie_commons : nom exact (reco_chercher_categories) ; les sous-catégories donnent les exemplaires.
    Images réduites à 1280 px ; arrêt automatique sous la réserve de place disque. Suivi : reco_etat."""
    D = _dom(domaine)
    if not D.fiche(fiche):
        D.enregistrer_fiche(fiche)
    t = TA.lancer("telechargement", "telecharger_commons.py",
                  [D.nom, fiche, categorie_commons, str(max(1, min(int(max_images), 5000))), str(max(0, min(int(profondeur), 3)))],
                  domaine=D.nom, fiche=B.cle(fiche))
    return f"Téléchargement lancé : tâche {t['id']}."


@mcp.tool()
@_garde
def reco_annoter(domaine: str, image: str, observations: dict, angle: str = "", conditions: str = "") -> str:
    """Enregistre TES observations (critères de reco_grille) sur une image de référence (chemin dans la base ou id)."""
    D = _dom(domaine)
    with D.db() as c:
        r = c.execute("select id from images where id=? or chemin=?", (image if str(image).isdigit() else -1, image)).fetchone()
        if not r:
            return "Image inconnue de la base (reco_images_ajouter d'abord)."
        exclue = 1 if B.norm(observations.get("pertinente", "oui")).startswith("non") else 0
        c.execute("update images set annotations=?, annote_par='Qwen', angle=coalesce(nullif(?,''),angle), "
                  "conditions=coalesce(nullif(?,''),conditions), exclue=? where id=?",
                  (json.dumps(observations, ensure_ascii=False), angle, conditions, exclue, r[0]))
    return "Annotation enregistrée."


@mcp.tool()
@_garde
def reco_annoter_lot(domaine: str, fiche: str = "*", par_fiche: int = 20) -> str:
    """Lance en arrière-plan l'annotation automatique (ta vision) de par_fiche images NON annotées d'une fiche (ou de
    toutes : « * ») selon la grille, la méthode et les consignes du domaine ; écarte les images hors sujet. ≈ 20 s
    par image ; pause quand quelqu'un utilise l'IA. Ensuite reco_consolider."""
    D = _dom(domaine)
    t = TA.lancer("annotation", "annoter_images.py", [D.nom, fiche, str(max(1, min(int(par_fiche), 500)))],
                  domaine=D.nom, fiche=fiche)
    return f"Annotation lancée : tâche {t['id']}."


@mcp.tool()
@_garde
def reco_consolider(domaine: str, fiche: str, appliquer: bool = False, seuil: float = 0.6) -> str:
    """Résume les annotations des images d'une fiche : pour chaque critère, les valeurs vues et leur fréquence — c'est
    ce qui permet de RETENIR l'essentiel. appliquer=True ajoute à la fiche les valeurs vues sur au moins `seuil`
    (60 %) des images où le critère était visible (fiche « à valider »)."""
    D = _dom(domaine)
    k = B.cle(fiche)
    with D.db() as c:
        ann = [json.loads(r[0] or "{}") for r in c.execute(
            "select annotations from images where fiche=? and annote_par!='' and exclue=0", (k,))]
    if not ann:
        return "Aucune image annotée pour cette fiche."
    stats, propose = {}, {}
    for cid, d in D.criteres().items():
        vus, n_vis = Counter(), 0
        for a in ann:
            v = a.get(cid)
            vals = [x for x in (v if isinstance(v, list) else [v]) if x not in (None, "") and B.norm(x) not in B.INCONNU]
            if vals:
                n_vis += 1
                vus.update(str(x) for x in vals)
        if n_vis:
            stats[cid] = {"visible_sur": n_vis, "valeurs": dict(vus.most_common(5))}
            garde = [v for v, n in vus.items() if n / n_vis >= seuil]
            if garde and d.get("type") in ("choix", "choix_multiple") and n_vis >= 3:
                propose[cid] = garde
    out = {"images_annotees": len(ann), "criteres": stats, "proposition_pour_la_fiche": propose}
    if appliquer and propose:
        f = D.fiche(k)
        D.enregistrer_fiche(f["nom"] if f else fiche, criteres=propose, sources="consolidation des annotations d'images")
        out["applique"] = True
    return _json(out)


@mcp.tool()
@_garde
def reco_corriger(domaine: str, observations: dict, bonne_fiche: str, explication: str = "", image: str = "",
                  propose: str = "") -> str:
    """Quand l'admin te CORRIGE : garde la trace (observations, ta proposition, la bonne fiche, son explication).
    L'explication devient une consigne du domaine et, si image est donnée, la photo rejoint les références de la
    bonne fiche."""
    D = _dom(domaine)
    with D.db() as c:
        c.execute("insert into corrections (quand, image, observations, propose, bonne_fiche, explication) values (?,?,?,?,?,?)",
                  (B.maintenant(), image, json.dumps(observations, ensure_ascii=False), propose, bonne_fiche, explication))
    msg = ["Correction enregistrée."]
    if explication.strip():
        D.ajouter_consigne(f"{explication.strip()} (correction : {propose or '?'} → {bonne_fiche})", "correction", "", "admin")
        msg.append("Explication ajoutée aux consignes.")
    if image:
        msg.append(reco_images_ajouter(D.nom, str(_image(image)), bonne_fiche, conditions="photo corrigée par l'admin"))
    return " ".join(msg)


# ── indexation / état ────────────────────────────────────────────────────────────────────────────────────────────────
@mcp.tool()
@_garde
def reco_indexer_images(domaine: str) -> str:
    """Calcule en arrière-plan les empreintes visuelles des images pas encore traitées d'un domaine (recherche par
    ressemblance). ≈ 50-60 images/s ; pause quand quelqu'un utilise l'IA ou hors du créneau de l'indexation
    (écran 🕘 Travaux)."""
    D = _dom(domaine)
    if [t for t in TA.en_cours("empreintes") if t.get("domaine") == D.nom]:
        return "Une indexation de ce domaine est déjà en cours (reco_etat)."
    t = TA.lancer("empreintes", "empreintes_images.py", ["indexer", D.nom], python=TA.PY_TORCH, domaine=D.nom)
    return f"Indexation des images lancée : tâche {t['id']}."


@mcp.tool()
@_garde
def reco_etat(domaine: str = "") -> str:
    """État : pour chaque domaine (ou un seul) fiches, exemplaires, images (annotées, indexées), corrections ; place
    disque ; tâches en cours."""
    import empreintes_images as EI
    out = {"donnees": str(B.DONNEES), "place_libre_go": round(B.place_libre_go(), 1), "reserve_go": B.RESERVE_GO,
           "domaines": {}}
    for n in ([B.cle(domaine)] if domaine else B.domaines()):
        D = B.Domaine(n)
        with D.db() as c:
            q = lambda s: c.execute(s).fetchone()[0]  # noqa: E731
            st = {"fiches": q("select count(*) from fiches"), "fiches_validees": q("select count(*) from fiches where statut='validée'"),
                  "exemplaires": q("select count(*) from exemplaires"), "images": q("select count(*) from images where exclue=0"),
                  "images_exclues": q("select count(*) from images where exclue=1"),
                  "images_annotees": q("select count(*) from images where annote_par!=''"),
                  "corrections": q("select count(*) from corrections")}
        ids, _ = EI.charger_index(D)
        g = D.grille()
        st.update(images_indexees=int(len(ids)), criteres=len(g["criteres"]), consignes=len(g["consignes"]),
                  taille_images_go=round(sum(f.stat().st_size for f in D.images.rglob("*") if f.is_file()) / 1e9, 2))
        out["domaines"][n] = st
    out["taches"] = [{k: t.get(k) for k in ("id", "type", "domaine", "etat", "avance", "total", "message", "maj")}
                     for t in TA.toutes(8)]
    return _json(out)


if __name__ == "__main__":
    mcp.run()
