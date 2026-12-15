"""Manifeste compact et stable des outils « à la demande » (17/11/2026, étape B de l'enquête outils du chat).

Open WebUI 0.13 (recherche d'outils native) laisse hors de `tools` les outils hors socle et les liste dans un bloc
`<available_tools>` du message système : nom + 100 caractères de description par outil (≈ 9-16k jetons). On réécrit
ce bloc, de façon déterministe, en UNE ligne courte par serveur : rôle du serveur + noms abrégés. Qwen trouve la
famille, puis `search_tools` lui rend la définition exacte et `call_tool` l'exécute (rien ne change dans `tools`,
donc le préfixe mis en cache reste identique d'une conversation à l'autre).

La carte « nom d'outil → serveur » est construite à partir des connexions d'Open WebUI (webui.db, lecture seule) et
des openapi.json des serveurs ; elle est gardée sur disque (carte_outils.json) et rafraîchie en arrière-plan, jamais
pendant une requête. Un serveur momentanément injoignable garde ses anciennes entrées (manifeste stable).
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
import urllib.request
from pathlib import Path

log = logging.getLogger("outils_differes")

WEBUI_DB = "/home/user/data/open-webui/webui.db"
CARTE_FILE = Path(__file__).with_name("carte_outils.json")
RAFRAICHIR_S = 1800

MANIFESTE_RE = re.compile(r"<available_tools>\n(.*?)</available_tools>", re.DOTALL)
ENTREE_RE = re.compile(r"<tool>\n<name>(.*?)</name>\n<description>.*?</description>\n</tool>\n", re.DOTALL)

# Open WebUI ≥ 0.13.5 : « Deferred tools: » puis une ligne « - nom: description » par outil (13/12/2026 ; l'ancien
# motif ne reconnaissait plus rien depuis le 02/12 et le bloc brut partait en entier à Qwen).
LIGNE_RE = re.compile(r"^- ([\w.-]+)(?::.*)?$", re.MULTILINE)
LISTE_DEBUT = "Deferred tools:\n"

# Rôle de chaque serveur, en quelques mots (ce qui permet à Qwen de reconnaître la bonne famille).
ROLES = {
    "Projet": "fichiers et commandes du projet (le reste)",
    "Atelier de code": "code polyglotte + appli Garmin Connect IQ (montre : verifier, tests, simuler, installer)",
    "Atelier Rust": "Rust : vérifier/compiler un projet, doc des crates",
    "Pilote": "projets longs confiés au Pilote (lancer, lancer tout de suite hors créneau, consigne/correction en cours de route, profils, pause, reprise, films)",
    "Création": "images avancées, retouche locale, vidéo, musique, voix, transcription (écouter un son), lire/écouter une vidéo (regarder + entendre), doublage de vidéo, 3D, ateliers/calques, thèmes",
    "Vision": "décrire des images, dossiers d'images",
    "Navigateur": "vrai navigateur web piloté (Playwright : cliquer, remplir, capture)",
    "Blender": "scène 3D Blender (objets, matériaux, rendu, Poly Haven)",
    "PhotoCraft (retouche photo)": "logiciel PhotoCraft : retouche photo",
    "FilmCraft (montage vidéo)": "logiciel FilmCraft : montage vidéo",
    "Recopie fidèle": "cloner une appli à l'identique (pipette, comparer)",
    "Design": "maquettes/designs (créer, retoucher, charte, revue)",
    "Méta": "activer un serveur coupé SENSIBLE (Mails, MacBook, ADB, Atelier Pixel)",
    "Catalogue d'outils": "familles du catalogue",
    "Documentation": "documentation officielle locale",
    "Inspiration": "idées de ~100 000 projets GitHub (fonctionnalités, sans code) : s'inspirer AVANT de proposer/créer une appli, un jeu, un outil",
    "Savoirs": "archives HORS LIGNE : Wikipédia FR/EN, médical, sciences, Stack Overflow, droit, dictionnaire (marche sans internet)",
    "Reconnaissance": "reconnaître ce que l'admin a appris à Qwen sur une photo (navires, consoles, avions… : un DOMAINE par sujet) : domaines, grille de critères, consignes, fiches, images de référence, mesures",
    "CAO (impression 3D)": "modéliser une pièce À LA COTE en Python build123d (STEP/STL/3MF + mesures exactes), aperçu 4 vues, découpe pour l'Elegoo Centauri Carbon 2 de l'admin (temps, grammes de filament), importer/réparer un maillage sculpté (image→3D) et le FUSIONNER au centième avec des parties cotées (socle, aimant) pour l'imprimer",
    "Android (analyse)": "AUDIT a third-party game (admin + a guest user) : lire le vrai client téléchargé dans Waydroid (arborescence, lire, copier pour REA) et capturer le trafic réseau en résumé (hôtes/ports/TLS, mode invite)",
    "Android (jeu)": "jouer/consulter une appli DANS l'Android de Waydroid (a third-party game…) comme un joueur : allumer Android, ouvrir game, regarder l'écran, toucher, glisser, taper, éteindre",
    "Bibliothèque": "TÉLÉCHARGER de nouvelles données hors ligne (Wikipédia avec/sans images, Stack Exchange, études scientifiques…) : tailles, place sur les disques avant/après, proposition puis accord de l'admin ; INDEXER LES PHOTOS envoyées dans le chat en catégorie à part (photos_indexer, consignes de l'admin) ; catégories d'une famille à proposer au début d'un projet (collections_lister)",
}
INTEGRES = "Open WebUI (intégrés)"
ROLE_INTEGRES = "mémoire, notes, chats, connaissances, fichiers joints, skills, tâches, automatisations, agenda"
AUTRES = "Autres"
# Outils d'image intégrés d'OWUI : jamais proposés (ComfyUI plantait, voir orchestrator.OUTILS_IMAGE_INTEGRES).
EXCLUS = {"generate_image", "edit_image"}

ENTETE = (
    "<available_tools>\n"
    "Outils À LA DEMANDE : déjà actifs mais définitions non chargées. Noms abrégés, un serveur par ligne "
    "(le nom exact suit le motif entre crochets). Pour en utiliser un : search_tools avec des mots-clés ou le nom "
    "(renvoie sa définition et son nom exact), puis call_tool(calls=[{\"tool_name\": \"nom exact\", \"params\": \"{\\\"arg\\\": \\\"valeur\\\"}\"}]) ; plusieurs "
    "appels indépendants peuvent partir ensemble dans calls. "
    "N'appelle jamais un outil différé directement ; inutile d'activer quoi que ce soit. REA (rétro-ingénierie), "
    "les 13 logiciels Craft, la documentation et les réponses hors ligne passent par outils_chercher puis outils_appeler "
    "(déjà chargés). Ne dis jamais qu'une capacité manque sans avoir cherché.\n"
)

_lock = threading.Lock()
_carte: dict = {"serveurs": [], "outils": {}}   # serveurs: [{cle, nom, prefixe, motif}], outils: nom -> cle
_thread: threading.Thread | None = None


# ---------------------------------------------------------------------------------------------- carte des serveurs

def _charger_disque() -> None:
    global _carte
    try:
        d = json.loads(CARTE_FILE.read_text())
        if isinstance(d, dict) and "serveurs" in d and "outils" in d:
            with _lock:
                _carte = d
    except (OSError, ValueError):
        pass


def _connexions() -> tuple[list[dict], list[str]]:
    con = sqlite3.connect(f"file:{WEBUI_DB}?mode=ro", uri=True, timeout=5)
    try:
        cfg = dict(con.execute("SELECT key, value FROM config WHERE key IN "
                               "('tool_server.connections', 'models.default_metadata')").fetchall())
    finally:
        con.close()
    conns = json.loads(cfg.get("tool_server.connections") or "[]")
    toolids = (json.loads(cfg.get("models.default_metadata") or "{}") or {}).get("toolIds") or []
    return conns, toolids


def _operation_ids(conn: dict) -> list[str]:
    url = (conn.get("url") or "").replace("host.containers.internal", "127.0.0.1").rstrip("/")
    req = urllib.request.Request(url + "/" + (conn.get("path") or "openapi.json").lstrip("/"))
    if conn.get("key") and (conn.get("auth_type") or "bearer") == "bearer":
        req.add_header("Authorization", "Bearer " + conn["key"])
    with urllib.request.urlopen(req, timeout=8) as r:
        spec = json.load(r)
    ids = []
    for chemin in (spec.get("paths") or {}).values():
        for op in (chemin or {}).values():
            if isinstance(op, dict) and op.get("operationId"):
                ids.append(op["operationId"])
    return ids


def rafraichir() -> dict:
    """Reconstruit la carte depuis OWUI + serveurs. Garde les anciennes entrées d'un serveur injoignable."""
    global _carte
    conns, toolids = _connexions()
    with _lock:
        ancienne = json.loads(json.dumps(_carte))
    anciens_outils = ancienne.get("outils") or {}
    serveurs, outils = [], {}
    for i, c in enumerate(conns):
        info = c.get("info") or {}
        sid = info.get("id") or str(i)
        mcp = c.get("type") == "mcp"
        tid = f"server:mcp:{sid}" if mcp else f"server:{sid}"
        if not (c.get("config") or {}).get("enable") or tid not in toolids:
            continue
        nom = info.get("name") or sid
        cle = f"{i}:{nom}"
        serveurs.append({"cle": cle, "nom": nom, "prefixe": f"{sid}_",
                         "motif": f"{sid}_<nom>" if mcp else "tool_<nom>_post"})
        if mcp:
            continue   # noms MCP = « {id}_{outil} » : reconnus par leur préfixe
        try:
            for op in _operation_ids(c):
                outils.setdefault(op, cle)
        except Exception as e:  # noqa: BLE001
            log.warning("Carte des outils : %s injoignable (%s), anciennes entrées gardées", nom, e)
            for op, k in anciens_outils.items():
                if k == cle:
                    outils.setdefault(op, cle)
    carte = {"serveurs": serveurs, "outils": dict(sorted(outils.items())), "t": round(time.time())}
    if carte["serveurs"] != ancienne.get("serveurs") or carte["outils"] != ancienne.get("outils"):
        try:
            CARTE_FILE.write_text(json.dumps(carte, ensure_ascii=False, indent=1))
        except OSError:
            log.exception("Carte des outils : écriture impossible")
        log.info("Carte des outils mise à jour : %d serveurs, %d outils OpenAPI", len(serveurs), len(outils))
    with _lock:
        _carte = carte
    return carte


def demarrer() -> None:
    """Charge la carte du disque tout de suite, puis la rafraîchit en arrière-plan (jamais dans une requête)."""
    global _thread
    _charger_disque()
    if _thread and _thread.is_alive():
        return

    def boucle():
        time.sleep(5)
        while True:
            try:
                rafraichir()
            except Exception:  # noqa: BLE001
                log.exception("Carte des outils : rafraîchissement impossible")
            time.sleep(RAFRAICHIR_S)

    _thread = threading.Thread(target=boucle, name="carte-outils", daemon=True)
    _thread.start()


# ---------------------------------------------------------------------------------------------- manifeste compact

def _classer(nom: str, carte: dict) -> tuple[str | None, str]:
    """(clé du serveur ou None si intégré/inconnu, nom abrégé)."""
    outils = carte.get("outils") or {}
    serveurs = carte.get("serveurs") or []
    if nom in outils:
        return outils[nom], _abreger(nom)
    for s in serveurs:   # nom renommé par OWUI en cas de collision : « {id}_{nom} »
        p = s["prefixe"]
        if nom.startswith(p):
            reste = nom[len(p):]
            if s["motif"].endswith("_post"):
                if outils.get(reste) is not None:
                    return s["cle"], _abreger(reste)
            else:
                return s["cle"], reste
    if "_" not in nom or not nom.startswith("tool_"):
        return None, nom
    return AUTRES, _abreger(nom)


def _abreger(nom: str) -> str:
    if nom.startswith("tool_") and nom.endswith("_post"):
        return nom[5:-5]
    return nom


def compacter(texte: str, carte: dict | None = None) -> str:
    """Remplace le bloc <available_tools> d'OWUI par sa version compacte. Sortie déterministe : ne dépend que de
    l'ensemble des noms différés et de la carte (ordre des serveurs = ordre des connexions, noms triés)."""
    if not isinstance(texte, str) or "<available_tools>" not in texte:
        return texte
    m = MANIFESTE_RE.search(texte)
    if not m:
        return texte
    noms = ENTREE_RE.findall(m.group(1))
    if not noms and LISTE_DEBUT in m.group(1):
        noms = LIGNE_RE.findall(m.group(1).split(LISTE_DEBUT, 1)[1])
    if not noms:
        if not m.group(1).startswith("Outils À LA DEMANDE"):
            log.warning("Manifeste des outils : format d'Open WebUI non reconnu, laissé tel quel (%d car.)", len(m.group(1)))
        return texte
    if carte is None:
        with _lock:
            carte = _carte
    groupes: dict[str | None, set[str]] = {}
    for nom in noms:
        if nom in EXCLUS:
            continue
        cle, court = _classer(nom, carte)
        groupes.setdefault(cle, set()).add(court)
    lignes = []
    for s in carte.get("serveurs") or []:
        if s["cle"] in groupes:
            role = ROLES.get(s["nom"])
            tete = f"- {s['nom']}" + (f" — {role}" if role else "") + f" [{s['motif']}] : "
            lignes.append(tete + ", ".join(sorted(groupes.pop(s["cle"]))))
    if None in groupes:
        lignes.append(f"- {INTEGRES} — {ROLE_INTEGRES} [nom tel quel] : " + ", ".join(sorted(groupes.pop(None))))
    if AUTRES in groupes:
        lignes.append(f"- {AUTRES} [tool_<nom>_post] : " + ", ".join(sorted(groupes.pop(AUTRES))))
    for cle in sorted(k for k in groupes if k):   # serveur absent de la carte (ne devrait pas arriver)
        lignes.append(f"- {cle.split(':', 1)[-1]} [tool_<nom>_post] : " + ", ".join(sorted(groupes[cle])))
    bloc = ENTETE + "\n".join(lignes) + "\n</available_tools>"
    return texte[:m.start()] + bloc + texte[m.end():]


def compacter_messages(messages: list[dict]) -> list[dict]:
    """Applique compacter() au(x) message(s) système qui portent le manifeste (en place, renvoie la liste)."""
    for m in messages:
        if m.get("role") == "system" and isinstance(m.get("content"), str) and "<available_tools>" in m["content"]:
            try:
                m["content"] = compacter(m["content"])
            except Exception:  # noqa: BLE001
                log.exception("Manifeste des outils : compactage impossible, laissé tel quel")
    return messages
