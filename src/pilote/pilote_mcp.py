#!/usr/bin/env python3
"""MCP tool server for the chat: create and manage long-running pilot projects.

The actual work is done by runner.py (pilote-runner.service); these tools only create projects
and flip their status/profile, so disabling this tool server in the 🧰 panel just hides it from Qwen.
"""
import glob
import importlib
import importlib.util
import json
import re
import subprocess   # 17/11/2026 : notification de l'admin (planches pixel)
import sys
import time
import unicodedata
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from common import (
    ANIMATION_ROOT,
    AUTO,
    PROFILE_ORDER,
    PROFILES,
    READING,
    STATUS_LABELS,
    WAITING_STATUSES,
    append_journal,
    create_project,
    describe_profiles,
    git,
    modifier_status,
    list_projects,
    load_status,
    normalize_profile,
    normalize_reading,
    parse_steps,
    pilot_path,
    project_reading,
    project_dir,
    read_text,
    save_status,
    write_text,
)

mcp = MCPServer("pilote")

LABELS = STATUS_LABELS   # statuts → libellés (dont attente_validation et attente_rendu des films d'animation)
WEB = "http://localhost:9090"
CREATION_JOBS = Path("/home/user/scripts/creation_mcp/jobs")
UPLOADS = Path("/home/user/data/open-webui/uploads")
DECISIONS = {"ok": "ok", "oui": "ok", "valide": "ok", "valider": "ok", "validee": "ok", "d_accord": "ok",
             "daccord": "ok", "parfait": "ok", "accepte": "ok", "approuve": "ok", "yes": "ok",
             "refaire": "refaire", "a_refaire": "refaire", "non": "refaire", "corriger": "refaire",
             "a_corriger": "refaire", "refuse": "refaire", "refuser": "refaire", "modifier": "refaire", "no": "refaire"}


def _profile_label(key: str | None) -> str:
    if key == AUTO:
        return "Automatique (Qwen choisit pendant la planification)"
    return PROFILES.get(key or "projet", PROFILES["projet"])["label"]


def _progress(name: str) -> str:
    steps = parse_steps(read_text(pilot_path(name, "PLAN.md")))
    done = sum(1 for s, _, _ in steps if s == "x")
    blocked = sum(1 for s, _, _ in steps if s == "!")
    return f"{done}/{len(steps)} étapes terminées" + (f", {blocked} bloquée(s)" if blocked else "")


# ── 02/12/2026 : « Quand ? » du projet (écran 🕘 Travaux) réglable par Qwen, état d'attente dit clairement ──
QUAND_MODES = {"tout_de_suite": "libre", "maintenant": "libre", "libre": "libre", "immediat": "libre",
               "creneau": "creneau", "créneau": "creneau", "nuit": "creneau", "heure": "heure", "a_heure": "heure"}


def _travaux():
    spec = importlib.util.spec_from_file_location("travaux_pilote", Path.home() / "scripts/travaux/travaux.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _marque_quand(nom: str, quand: str, heure: str = "") -> tuple[str, str]:
    """(marque lue par le gardien de l'orchestrateur — appliquée SEULEMENT pour un administrateur —, texte) ou ('', erreur)."""
    mode = QUAND_MODES.get(str(quand or "").strip().lower().replace(" ", "_").replace("-", "_"))
    if not mode:
        return "", "« quand » inconnu : tout_de_suite, creneau ou heure (avec heure='HH:MM' ou 'AAAA-MM-JJTHH:MM')."
    h = str(heure or "").strip()
    if mode == "heure":
        if not re.fullmatch(r"\d{1,2}:\d{2}|\d{4}-\d{2}-\d{2}T\d{1,2}:\d{2}", h):
            return "", "heure manquante ou illisible : 'HH:MM' (prochaine occurrence) ou 'AAAA-MM-JJTHH:MM'."
    else:
        h = ""
    return (f"[[PILOTE_QUAND nom={nom} mode={mode}" + (f" heure={h}" if h else "") + "]]",
            {"libre": "tout de suite, à toute heure", "creneau": "dans le créneau de travail de l'écran 🕘 Travaux",
             "heure": f"à partir de {h}"}[mode])


def _attente(nom: str, st: dict) -> str:
    """Ce qui empêche (ou pas) le projet de travailler MAINTENANT : créneau, règle « Quand ? »."""
    if st.get("statut") not in ("planification", "en_cours"):
        return ""
    try:
        ok, raison = _travaux().peut_commencer(1800, cle=f"pilote:{nom}")
    except Exception:  # noqa: BLE001
        return ""
    if st.get("creneau_attente") or not ok:
        r = st.get("creneau_raison") or raison
        return (f"\n⏸️ EN ATTENTE — le travail NE TOURNE PAS en ce moment : {r}. Ne dis pas « c'est lancé » ; "
                f"pour le démarrer tout de suite (si l'utilisateur le veut) : pilote_quand('{nom}', 'tout_de_suite').")
    return f"\n▶️ Peut travailler maintenant ({raison})."


def _set(name: str, new: str, allowed_from: tuple[str, ...]) -> str:
    st = load_status(name)
    if not st:
        return f"Projet « {name} » introuvable. Projets : {', '.join(list_projects()) or 'aucun'}."
    if st.get("statut") not in allowed_from:
        return f"Impossible : le projet « {name} » est {LABELS.get(st.get('statut'), st.get('statut'))}."
    st["statut"] = new
    save_status(name, st)
    append_journal(name, f"Statut changé en « {LABELS[new]} » depuis le chat.")
    return f"Projet « {name} » : {LABELS[new]}."


@mcp.tool()
def pilote_nouveau_projet(nom: str, objectif: str, profil: str = "automatique", lecture: str = "", quand: str = "",
                          heure: str = "") -> str:
    """Lance un projet LONG mené en autonomie par le Pilote, étape par étape, chaque étape dans
    un contexte neuf avec un fichier de passation, des tests obligatoires et un commit git par
    étape réussie. Le projet reprend tout seul après un redémarrage ou une coupure de courant.
    À utiliser quand l'utilisateur demande un projet de longue haleine.
    Pour un FILM D'ANIMATION (personnages récurrents, épisodes, série, court ou long métrage),
    utilise pilote_nouveau_film à la place.
    Pour un objet à IMPRIMER EN 3D (pièces, jeu d'échecs, boîtier, figurines…), écris « à imprimer en 3D » dans
    l'objectif : l'atelier CAO s'active (pièces cotées en build123d, formes sculptées déléguées à l'IA image→3D puis
    assemblées sur des parties cotées, découpe pour l'Elegoo Centauri Carbon 2).
    nom : identifiant court en minuscules (ex: 'bloc-notes').
    objectif : description très détaillée de ce qu'il faut construire, contraintes, langage, critères de réussite.
    profil : taille de l'OUVRAGE à construire (pas un quota d'étapes : une étape = une fonctionnalité ou un
    module cohérent, terminé et testé), qui règle aussi la réflexion et les tests :
    mini, petit, projet, moyen, gros, tres_gros, enorme, gigantesque, ou automatique (par défaut :
    Qwen analyse la cible, regarde des projets GitHub similaires et choisit — le profil inférieur en cas de
    doute). Utilise pilote_profils pour le détail. Après l'écriture du plan, Pilote annonce une durée estimée
    (pilote_etat la donne).
    lecture : facultatif, combien Qwen se relit et se re-teste à chaque étape : legere, normale,
    approfondie, maximale (par défaut : celle du profil).
    quand : facultatif — « tout_de_suite » (démarre maintenant, même hors du créneau de travail de l'écran 🕘 Travaux),
    « creneau » (défaut : attend le créneau), « heure » (avec heure='HH:MM'). Mets « tout_de_suite » quand l'utilisateur
    dit « lance-le maintenant », ou quand il est absent et que le travail doit avancer sans attendre. Seul un compte
    administrateur peut changer le créneau.
    ATTENTION : cet outil CRÉE un projet. Pour VOIR les projets, utilise pilote_lister_projets. Après la création,
    vérifie avec pilote_etat s'il travaille VRAIMENT ou s'il attend le créneau, et dis-le tel quel à l'utilisateur."""
    # 25/11/2026 : Qwen avait créé « placeholder », « x », « y », « z » en voulant juste lister les projets
    obj = " ".join(str(objectif or "").split())
    if len(obj) < 40 or obj.lower() == str(nom or "").strip().lower():
        return ("Refusé : objectif trop court pour un vrai projet (au moins une phrase complète : quoi construire, "
                "critères de réussite). Si tu voulais seulement voir les projets existants : pilote_lister_projets.")
    try:
        d = create_project(nom, objectif, profil, lecture or None)
    except ValueError as e:
        return f"Refusé : {e}"
    marque, quand_txt = _marque_quand(nom, quand, heure) if quand else ("", "")
    st = load_status(nom)
    return (f"[[PILOTE_CREE nom={nom}]] {marque} Projet « {nom} » créé dans {d} (profil : {_profile_label(st.get('profil'))}). "
            f"Le Pilote commence par écrire le plan, puis réalise les étapes une par une en arrière-plan."
            + (f" « Quand ? » demandé : {quand_txt} (appliqué si tu parles à l'administrateur)." if marque else
               (f" (quand ignoré : {quand_txt})" if quand else _attente(nom, st)))
            + f" Suivi : pilote_etat('{nom}').")


# ── Films d'animation 3D (moteur Plateau, 14/11/2026) ────────────────────────────────────────────────────────────
def _plateau_module(nom: str):
    """plateau.<nom> importé à la demande ; None s'il manque ou ne s'importe pas (les autres outils restent utilisables)."""
    if str(ANIMATION_ROOT) not in sys.path:
        sys.path.insert(0, str(ANIMATION_ROOT))
    try:
        return importlib.import_module(f"plateau.{nom}")
    except Exception:  # noqa: BLE001
        return None


def _plier(texte: str) -> str:
    t = unicodedata.normalize("NFKD", texte or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "_", t).strip("_")


def _resoudre_reference(ref: str) -> str:
    """Référence donnée dans le chat → chemin réel : chemin (ou ~/…), id de création (« id », « id#2 » = 2e image),
    ou nom d'une image envoyée dans le chat. Le contenu (vraie image) est vérifié ensuite par create_project."""
    s = str(ref or "").strip()
    p = Path(s).expanduser()
    if s and p.is_file():
        return str(p)
    jid, _, rang = s.partition("#")
    if jid and "/" not in jid and (CREATION_JOBS / f"{jid}.json").is_file():
        try:
            job = json.loads((CREATION_JOBS / f"{jid}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            job = {}
        fichiers = [f for f in (job.get("fichiers") or []) if isinstance(f, str) and Path(f).is_file()]
        if fichiers:
            i = int(rang) - 1 if rang.isdigit() else 0
            return fichiers[min(max(i, 0), len(fichiers) - 1)]
    if s and "/" not in s and UPLOADS.is_dir():
        hits = sorted(UPLOADS.glob("*" + glob.escape(s)), key=lambda x: x.stat().st_mtime, reverse=True)
        if hits:
            return str(hits[0])
    raise ValueError(f"référence « {s} » introuvable (chemin de fichier, id de création ou nom d'une image envoyée "
                     "dans le chat — images_recentes de l'outil Création donne les chemins)")


def _validations(d: Path) -> list:
    ch = _plateau_module("chemins")
    f = ch.validations(d) if ch else d / "film" / "validations.json"
    try:
        v = json.loads(Path(f).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return v if isinstance(v, list) else []


def _validation_en_attente(d: Path) -> dict | None:
    """Demande de validation sans réponse la plus récente (celle que le runner attend) : plateau.validations.en_attente,
    sinon lecture directe de film/validations.json (decision encore nulle)."""
    val = _plateau_module("validations")
    en_attente = getattr(val, "en_attente", None) if val else None
    if callable(en_attente):
        try:
            liste = [v for v in en_attente(d) if isinstance(v, dict) and v.get("id")]
            return liste[-1] if liste else None
        except Exception:  # noqa: BLE001
            pass
    for v in reversed(_validations(d)):
        if isinstance(v, dict) and v.get("id") and v.get("decision") is None and not v.get("repondu_le"):
            return v
    return None


def _decision(texte: str) -> str | None:
    t = _plier(texte)
    if t in DECISIONS:
        return DECISIONS[t]
    if any(c in (texte or "") for c in "✅👍"):
        return "ok"
    if any(c in (texte or "") for c in "✏↩❌👎"):
        return "refaire"
    return None


def _duree_txt(s) -> str:
    try:
        s = int(float(s))
    except (TypeError, ValueError):
        return "?"
    return f"{s // 3600} h {s % 3600 // 60:02d}" if s >= 3600 else f"{max(1, s // 60)} min"


def _etat_film(nom: str) -> str:
    """Lignes propres à un film d'animation pour pilote_etat : contenu, validation en attente, avancement des rendus."""
    d = project_dir(nom)
    lignes = [f"Film d'animation 3D (moteur Plateau) — page de suivi : {WEB}/animation/p/{nom}"]
    ch = _plateau_module("chemins")
    episodes = []
    if ch:
        try:
            persos = ch.lister_fiches(d, "personnage")
            decors = ch.lister_fiches(d, "decor")
            accs = ch.lister_fiches(d, "accessoire")
            episodes = ch.lister_episodes(d)
            lignes.append(f"Contenu : {len(persos)} personnage(s) {', '.join(persos)}".rstrip() +
                          f" ; {len(decors)} décor(s) {', '.join(decors)}".rstrip() +
                          f" ; {len(accs)} accessoire(s) ; {len(episodes)} épisode(s) {', '.join(episodes)}".rstrip())
        except Exception:  # noqa: BLE001
            pass
    v = _validation_en_attente(d)
    if v:
        lignes.append(f"⏳ VALIDATION EN ATTENTE : {v.get('sujet') or v['id']} (demandée le {v.get('demande_le', '?')}). "
                      f"Page : {WEB}/animation/v/{nom}/{v['id']} — ou, quand l'utilisateur a décidé : "
                      f"pilote_valider('{nom}', 'ok') / pilote_valider('{nom}', 'refaire', '<sa remarque>').")
    fr = _plateau_module("file_rendu")
    etat_episode = getattr(fr, "etat_episode", None) if fr else None
    if callable(etat_episode):
        for ep in episodes:
            try:
                e = etat_episode(d, ep)
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(e, dict) or not e.get("total"):
                continue
            ligne = f"Rendu {ep} : {e.get('termines', 0)}/{e['total']} plans rendus"
            if e.get("en_cours"):
                ligne += f", {e['en_cours']} en cours"
            if e.get("echecs"):
                ligne += f", {e['echecs']} en échec"
            if e.get("restant_estime_s") and e.get("termines", 0) < e["total"]:
                ligne += f", reste environ {_duree_txt(e['restant_estime_s'])}"
            lignes.append(ligne)
    return "\n".join(lignes)


@mcp.tool()
def pilote_nouveau_film(nom: str, objectif: str, references: list[str] = [], profil: str = "moyen") -> str:  # noqa: B006
    """Lance un FILM D'ANIMATION 3D mené en autonomie par le Pilote avec le moteur Plateau (Blender) : personnages,
    décors et accessoires sont de VRAIS modèles 3D construits une fois, validés par l'utilisateur puis VERROUILLÉS et
    réutilisés à l'identique dans chaque plan ; l'état du monde (positions, objets, heure) est chaîné d'un plan au
    suivant ; animation, lumière, caméra, rendu, vocalises, bruitages, musique et montage sont faits par le moteur.
    C'est LA méthode pour tout film à personnages récurrents (épisodes, série, court ou long métrage) : jamais de
    vidéo IA plan par plan (le personnage et le décor y changent d'un plan à l'autre).
    nom : identifiant court en minuscules (ex. 'aventures-de-bip').
    objectif : description TRÈS détaillée : univers et ton, chaque personnage (aspect, taille, caractère, mimiques),
    lieux, thème, nombre et durée des épisodes, public, envies précises de l'utilisateur et ce qu'il ne veut pas.
    Pas de dialogues : les personnages s'expriment par leur visage et des vocalises (« Oh », « Ohhh », « Wouhou »,
    rires, bips).
    references : images de référence (personnage, décor, ambiance) : chemins de fichiers, ids de création
    (« id » ou « id#2 ») ou noms d'images envoyées dans le chat (images_recentes de l'outil Création les donne).
    profil : taille du projet (mini, petit, projet, moyen, gros, tres_gros, enorme, gigantesque) ; « moyen » par
    défaut = une saison d'environ 5 à 12 épisodes d'1 min.
    Ensuite : l'architecte écrit la bible et le plan ; l'utilisateur reçoit une demande de validation (notification
    + page web) pour le personnage, le décor, les accessoires, la voix, la musique, puis pour chaque épisode."""
    try:
        cle = normalize_profile(profil or "moyen")
    except ValueError as e:
        return f"Refusé : {e}"
    note = ""
    if cle == AUTO:
        cle, note = "moyen", " (« automatique » n'existe pas pour un film : profil Moyen, modifiable avec pilote_changer_profil)"
    refs, erreurs = [], []
    for r in ([references] if isinstance(references, str) else (references or [])):
        if not str(r or "").strip():
            continue
        try:
            refs.append(_resoudre_reference(r))
        except ValueError as e:
            erreurs.append(str(e))
    if erreurs:
        return "Refusé : " + " ; ".join(erreurs)
    try:
        d = create_project(nom, objectif, cle, None, type_projet="animation", references=refs)
    except ValueError as e:
        return f"Refusé : {e}"
    ch = _plateau_module("chemins")
    dossier_refs = ch.dossier_references(d) if ch else d / "film" / "references"
    copiees = [p.name for p in sorted(dossier_refs.glob("*")) if p.name != ".gitkeep"]
    return (f"[[PILOTE_CREE nom={nom}]] 🎬 Film « {nom} » créé dans {d} (projet d'animation 3D, profil {_profile_label(cle)}{note}). "
            f"Références copiées dans film/references/ : {', '.join(copiees) or 'aucune'}.\n"
            "Le Pilote commence maintenant, en arrière-plan : l'ARCHITECTE regarde les références et écrit la bible du film "
            "(univers, personnages, plan de la maison, chronologie de la saison), l'identité sonore et le plan de production. "
            "Puis viennent les fondations, chacune soumise à l'utilisateur (notification sur le téléphone + page de "
            "validation) : personnage, décor, accessoires, voix, musique — une fois validé, un élément est verrouillé et "
            "réutilisé à l'identique dans tout le film. Ensuite chaque épisode : scénario, mise en scène plan par plan avec "
            "aperçus, animatique, rendu final en arrière-plan, montage, et validation de l'épisode par l'utilisateur.\n"
            "Temps réalistes : environ une journée de travail autonome pour les fondations (plus le temps des validations), "
            "puis pour chaque épisode d'1 min 6 à 12 h de mise en scène et de contrôles + 1 h 30 à 3 h de rendu en fond "
            "(mis en pause quand l'utilisateur parle à Qwen).\n"
            f"Suivi : pilote_etat('{nom}') ou la page {WEB}/animation/p/{nom}. "
            f"Décision de l'utilisateur sur une validation : pilote_valider('{nom}', 'ok' ou 'refaire', remarque).")


@mcp.tool()
def pilote_valider(nom: str, decision: str, remarque: str = "") -> str:
    """Transmet la décision de l'UTILISATEUR sur la validation en attente d'un film d'animation (personnage, décor,
    accessoires, voix, musique ou épisode). decision : « ok » (validé : Pilote coche l'étape et VERROUILLE l'actif,
    réutilisé ensuite à l'identique dans tous les plans) ou « refaire » (Pilote fait corriger selon la remarque puis
    redemande la validation). remarque : obligatoire pour « refaire » — ce qu'il faut changer, avec les mots de
    l'utilisateur.
    UNIQUEMENT quand l'utilisateur a donné SA décision explicite dans la conversation (« c'est bon », « valide »,
    « refais les oreilles plus pointues »…) : ne valide JAMAIS de ta propre initiative, même si le résultat te semble
    réussi. pilote_etat montre la validation en attente et son lien."""
    st = load_status(nom)
    if not st:
        return f"Projet « {nom} » introuvable. Projets : {', '.join(list_projects()) or 'aucun'}."
    if not st.get("animation"):
        return f"Le projet « {nom} » n'est pas un film d'animation : il n'a pas de validation à donner."
    dec = _decision(decision)
    if dec is None:
        return "Refusé : la décision est « ok » (validé) ou « refaire » (à corriger, avec la remarque de l'utilisateur)."
    remarque = " ".join((remarque or "").split())
    if dec == "refaire" and len(remarque) < 5:
        return ("Refusé : pour « refaire », donne la remarque de l'utilisateur (ce qu'il faut changer, précisément) : "
                "elle devient la consigne de correction.")
    d = project_dir(nom)
    v = _validation_en_attente(d)
    if not v:
        return f"Aucune validation en attente pour « {nom} » (statut : {LABELS.get(st.get('statut'), st.get('statut'))})."
    sujet = v.get("sujet") or v["id"]
    page = f"{WEB}/animation/v/{nom}/{v['id']}"
    val = _plateau_module("validations")
    repondre = getattr(val, "repondre", None) if val else None
    if not callable(repondre):
        return f"❌ Le module de validation de Plateau est indisponible : l'utilisateur peut répondre sur la page {page}"
    try:
        r = repondre(d, v["id"], dec, remarque)
    except Exception as e:  # noqa: BLE001
        return f"❌ Décision non enregistrée ({type(e).__name__} : {e}). L'utilisateur peut répondre sur la page {page}"
    if isinstance(r, dict) and r.get("ok") is False:
        return f"❌ Décision non enregistrée : {r.get('erreur') or r}. L'utilisateur peut répondre sur la page {page}"
    # repondre() (fonction commune web / chat) écrit validations.json PUIS status.json : validation_reponse
    # {"vid", "decision", "remarque", "t"} et statut en_cours s'il attendait. On n'y touche pas ici.
    if isinstance(r, dict) and r.get("deja_repondu"):
        return f"Cette décision (« {dec} ») était déjà enregistrée pour {sujet} : rien de plus à faire."
    append_journal(nom, f"Validation {v['id']} ({sujet}) : « {dec} » donnée depuis le chat"
                   + (f" — remarque : « {remarque} »" if remarque else "") + ".")
    if dec == "ok":
        return (f"✅ {sujet} : VALIDÉ. Pilote coche l'étape, verrouille ce qui a été validé (réutilisé à l'identique "
                f"dans tout le film) et reprend le travail.")
    return (f"↩️ {sujet} : à refaire — « {remarque} ». Pilote ajoute une étape de correction avec cette remarque, "
            "puis redemandera la validation.")


NOTIF_ADMIN = Path.home() / "scripts/ai_orchestrator/notif_admin.sh"
# 17/11/2026 (correction 1) : autorisation des planches HORS du projet (Qwen ne peut pas l'écrire avec executer) ;
# même chemin que pilote_pixel.fichier_planches. .pilote/atelier_pixel.json ne fait qu'ACTIVER l'atelier.
PLANCHES_DIR = Path.home() / ".local/state/pilote/planches"


@mcp.tool()
def pilote_autoriser_planches(nom: str, oui: bool) -> str:
    """Autorise (oui=true) ou refuse (oui=false) la génération de planches de sprites par IA (pixel_generer_planche)
    pour un projet Pilote. UNIQUEMENT sur demande explicite de l'administrateur dans la conversation ; active aussi
    l'atelier pixel sur un projet existant (même avec oui=false). Jamais pour un film d'animation."""
    # 17/11/2026 : atelier pixel (conception, décisions 5 et 8) — status.json intact.
    try:
        st = load_status(nom)
    except ValueError:      # 17/11/2026 (correction 1) : nom invalide → message clair, jamais de trace
        st = {}
    if not st:
        return f"Projet « {nom} » introuvable. Projets : {', '.join(list_projects()) or 'aucun'}."
    if st.get("animation"):
        return f"Refusé : « {nom} » est un film d'animation, l'atelier pixel ne le concerne pas."
    if isinstance(oui, str):
        oui = _plier(oui) in ("oui", "true", "vrai", "1", "yes", "o")
    oui = bool(oui)
    le = time.strftime("%Y-%m-%d %H:%M")
    write_text(PLANCHES_DIR / f"{nom}.json",
               json.dumps({"planches": oui, "par": "chat (admin)", "le": le}, ensure_ascii=False, indent=1) + "\n")
    write_text(pilot_path(nom, "atelier_pixel.json"),     # activation seulement (jamais une autorisation)
               json.dumps({"actif": True, "par": "chat (admin)", "le": le}, ensure_ascii=False, indent=1) + "\n")
    mot = "autorisées" if oui else "refusées"
    append_journal(nom, f"Atelier pixel : planches pixel {mot} depuis le chat (admin).")
    try:
        subprocess.run([str(NOTIF_ADMIN), "Pilote — planches pixel", f"{nom} : {mot}"], capture_output=True, timeout=30,
                       check=False)
    except Exception:  # noqa: BLE001  (échec de notification ignoré)
        pass
    if oui:
        return (f"✅ Planches pixel autorisées pour « {nom} » : Qwen peut utiliser pixel_generer_planche (il est mis en "
                "pause pendant la génération). L'atelier pixel est actif sur ce projet.")
    return (f"✅ Planches pixel refusées pour « {nom} » : l'atelier pixel reste actif (bibliothèque et dessin), "
            "sans génération par IA.")


MARQUE_BASCULE = "[[PILOTE_BASCULE]]"


@mcp.tool()
def pilote_basculer(raison: str, quand: str = "") -> str:
    """Confie TOUT DE SUITE le travail de CETTE conversation au Pilote, sans demander à l'utilisateur :
    c'est toi qui décides quand c'est nécessaire. Fais-le dès que le travail devient un vrai projet long
    (beaucoup de fichiers à écrire, de nombreuses étapes de code et de tests, plusieurs heures de travail),
    ou quand la conversation devient trop lourde (compactages, réponses très lentes, tu perds le fil).
    Le Pilote rédige lui-même l'objectif d'après la conversation, copie le dossier de travail, puis avance
    étape par étape dans un contexte neuf ; une nouvelle conversation « 🧭 Pilote — nom » sert au suivi.
    raison : en une phrase, pourquoi tu bascules (montrée à l'utilisateur).
    Après l'appel : termine ta réponse en une ou deux phrases (ce qui est confié, où suivre) — cette
    conversation-ci s'arrête. Réservé au compte administrateur. Si cette conversation a DÉJÀ confié un projet au Pilote,
    la nouvelle demande est ajoutée à ce projet (re-planifié) ; préfère alors pilote_consigne si le projet est connu.
    quand : facultatif, « tout_de_suite » pour démarrer sans attendre le créneau de travail (l'utilisateur dit « maintenant »,
    ou il est absent et le travail doit avancer), « creneau » sinon. L'administrateur reçoit une notification sur son
    téléphone quand le projet est créé (ou si la bascule échoue)."""
    q = QUAND_MODES.get(str(quand or "").strip().lower().replace(" ", "_").replace("-", "_"))
    q = f" [[QUAND {q}]]" if q in ("libre", "creneau") else ""
    return (f"{MARQUE_BASCULE}{q} Bascule vers le Pilote demandée ({raison.strip()[:200]}). Elle démarre dans quelques "
            "secondes : arrêt de ce tour, rédaction de l'objectif, création du projet, nouvelle conversation de suivi "
            "« 🧭 Pilote — … ». Termine ta réponse MAINTENANT en une ou deux phrases, sans appeler d'autre outil. "
            "Si l'utilisateur n'est pas l'administrateur, la bascule est refusée : dis-le-lui.")


@mcp.tool()
def pilote_quand(nom: str, quand: str = "tout_de_suite", heure: str = "") -> str:
    """Règle QUAND un projet du Pilote a le droit de travailler (la règle « Quand ? » de l'écran 🕘 Travaux) :
    « tout_de_suite » = démarre maintenant et tourne à toute heure, même hors du créneau de travail ;
    « creneau » = suit le créneau de travail (réglage par défaut, souvent la nuit) ; « heure » = à partir de heure='HH:MM'
    (ou 'AAAA-MM-JJTHH:MM'). À utiliser quand l'utilisateur dit « lance-le maintenant / tout de suite », ou quand il est
    absent et qu'un projet qu'il a demandé doit avancer sans lui. Seul un compte ADMINISTRATEUR peut le changer.
    Le réglage s'applique dans les secondes qui suivent : vérifie ensuite avec pilote_etat."""
    st = load_status(nom)
    if not st:
        return f"Projet « {nom} » introuvable (pilote_lister_projets)."
    marque, txt = _marque_quand(nom, quand, heure)
    if not marque:
        return f"Refusé : {txt}"
    append_journal(nom, f"🕘 « Quand ? » demandé depuis le chat : {txt}.")
    return (f"{marque} Réglage « Quand ? » de « {nom} » demandé : {txt}. Il est appliqué à ton prochain appel si "
            "l'utilisateur est l'administrateur (sinon ignoré). Vérifie avec pilote_etat avant de l'annoncer.")


@mcp.tool()
def pilote_profils() -> str:
    """Décrit les profils de taille de projet du Pilote (taille de l'ouvrage, nombre d'étapes maximum conseillé,
    réglages). Pour un film d'animation, les fourchettes d'étapes sont celles de pilote_nouveau_film."""
    return describe_profiles()


@mcp.tool()
def pilote_changer_profil(nom: str, profil: str) -> str:
    """Change le profil de taille d'un projet (vers le haut ou vers le bas), à la demande de
    l'utilisateur. Le plan est revu automatiquement à l'étape suivante pour correspondre à la
    nouvelle taille."""
    st = load_status(nom)
    if not st:
        return f"Projet « {nom} » introuvable."
    try:
        key = normalize_profile(profil)
    except ValueError as e:
        return f"Refusé : {e}"
    if key == AUTO and st.get("statut") != "planification":
        return "Refusé : « Automatique » n'est possible qu'avant la planification. Choisis un profil précis."
    old = st.get("profil")
    st["profil"] = key
    st["replanifier"] = st.get("statut") != "planification" and key != old
    # 18/11/2026 : profil DESCENDU sur un projet logiciel → la re-planification est un REGROUPEMENT des étapes restantes
    st.pop("replan_mode", None)
    st.pop("replan_raison", None)
    if (st["replanifier"] and not st.get("animation") and old in PROFILE_ORDER and key in PROFILE_ORDER
            and PROFILE_ORDER.index(key) < PROFILE_ORDER.index(old)):
        st["replan_mode"] = "regroupement"
        st["replan_raison"] = f"profil descendu de {_profile_label(old)} à {_profile_label(key)} par l'utilisateur"
    save_status(nom, st)
    append_journal(nom, f"Profil : {_profile_label(old)} → {_profile_label(key)} (changé depuis le chat).")
    suite = " Le plan sera revu à l'étape suivante." if st["replanifier"] else ""
    return f"Projet « {nom} » : profil {_profile_label(key)}.{suite}"


@mcp.tool()
def pilote_changer_lecture(nom: str, lecture: str) -> str:
    """Change le niveau de lecture d'un projet : combien de fois Qwen se relit et se re-teste à
    chaque étape (legere, normale, approfondie, maximale). Ce n'est pas son niveau de réflexion.
    'profil' remet le niveau par défaut du profil."""
    st = load_status(nom)
    if not st:
        return f"Projet « {nom} » introuvable."
    if lecture.strip().lower() in ("profil", "defaut", "défaut", ""):
        st["lecture"] = None
    else:
        try:
            st["lecture"] = normalize_reading(lecture)
        except ValueError as e:
            return f"Refusé : {e}"
    save_status(nom, st)
    label = READING[project_reading(st)]["label"]
    append_journal(nom, f"Niveau de lecture : {label} (changé depuis le chat).")
    return f"Projet « {nom} » : lecture {label.lower()}, appliquée à partir de la prochaine étape."


@mcp.tool()
def pilote_lister_projets() -> str:
    """Liste les projets du Pilote avec leur statut, leur profil et leur avancement."""
    names = list_projects()
    if not names:
        return "Aucun projet."
    lines = []
    for n in names:
        st = load_status(n)
        film = "🎬 film d'animation, " if st.get("animation") else ""
        att = " — ⏸️ EN ATTENTE du créneau" if st.get("creneau_attente") and st.get("statut") in ("planification", "en_cours") else ""
        lines.append(f"- {n} : {film}{LABELS.get(st.get('statut'), st.get('statut'))}{att}, {_profile_label(st.get('profil'))}, {_progress(n)}")
    return "\n".join(lines)


@mcp.tool()
def pilote_etat(nom: str) -> str:
    """Donne l'état détaillé d'un projet du Pilote : statut, profil, avancement, étape en cours,
    et les dernières lignes de son journal. Pour un film d'animation : contenu du film, validation
    en attente (avec son lien) et avancement des rendus."""
    st = load_status(nom)
    if not st:
        return f"Projet « {nom} » introuvable."
    journal = read_text(pilot_path(nom, "JOURNAL.md")).strip().splitlines()[-12:]
    current = st.get("etape") or "aucune (entre deux étapes)"
    film = ""
    if st.get("animation"):
        try:
            film = "\n" + _etat_film(nom)
        except Exception as e:  # noqa: BLE001
            film = f"\nFilm d'animation : état détaillé indisponible ({type(e).__name__} : {e})"
    return (f"Projet « {nom} » ({project_dir(nom)})\nStatut : {LABELS.get(st.get('statut'), st.get('statut'))}\n"
            f"Profil : {_profile_label(st.get('profil'))}" + (" — re-planification prévue" if st.get("replanifier") else "") +
            f"\nLecture : {READING[project_reading(st)]['label']}" + ("" if st.get("lecture") else " (celle du profil)") +
            f"\nAvancement : {_progress(nom)}"
            + (f"\n{st['estimation']['texte']} — reste à faire, calculée le {st['estimation'].get('calculee', '?')}"
               if isinstance(st.get("estimation"), dict) and st["estimation"].get("texte") else "") +
            f"\nÉtape en cours : {current} (essai {st.get('essais', 0) + 1})\n"
            f"Dernière mise à jour : {st.get('mis_a_jour')}{film}{_attente(nom, st)}\n\nJournal récent :\n" + "\n".join(journal))


@mcp.tool()
def pilote_consigne(nom: str, consigne: str, reprendre: bool = False, tout_de_suite: bool = False) -> str:
    """Transmet une NOUVELLE CONSIGNE de l'utilisateur à un projet du Pilote DÉJÀ LANCÉ (code ou film) : changer
    l'histoire, ajouter une fonction, corriger un défaut vu, ajouter une partie (ex. « refais ep10 avec le modèle
    EVO-X3 », « ajoute un mode sombre », « le dessus doit être plat, pas creux »).
    Pilote l'écrit dans l'OBJECTIF du projet (gardé pour toujours, avec la date) et dans le journal, puis fait
    RE-PLANIFIER les étapes restantes JUSTE APRÈS l'étape en cours (jamais interrompue) : seules les étapes concernées
    sont modifiées, insérées ou supprimées ; rien de ce qui est fait n'est refait de zéro.
    nom : identifiant du projet (pilote_lister_projets). consigne : la demande de l'utilisateur, avec SES mots, complète
    et précise (ce qui change, ce qui doit rester, ce qui compte comme réussi) — reformule-la d'abord en une phrase et
    fais-la confirmer si elle est ambiguë. reprendre : true pour relancer un projet en pause, bloqué, arrêté ou terminé
    après avoir enregistré la consigne (sinon son statut ne change pas : une pause reste une pause).
    tout_de_suite : true quand la consigne doit être prise en compte IMMÉDIATEMENT (l'étape en cours part dans une
    mauvaise direction, l'utilisateur corrige le Pilote en cours de route) : l'étape en cours s'arrête dans la minute,
    son travail est gardé de côté, et le plan est revu aussitôt. Par défaut (false) l'étape en cours se termine d'abord.
    C'est l'outil à utiliser depuis la conversation d'origine quand l'utilisateur ajoute des éléments ou corrige le
    travail confié au Pilote."""
    st = load_status(nom)
    if not st:
        return f"Projet « {nom} » introuvable (pilote_lister_projets)."
    texte = " ".join(str(consigne or "").split()) if "\n" not in str(consigne) else str(consigne).strip()
    if len(texte) < 8:
        return "Refusé : consigne vide ou trop courte — écris ce qui doit changer, avec les mots de l'utilisateur."
    quand = time.strftime("%d/%m/%Y %H:%M")
    obj = pilot_path(nom, "OBJECTIF.md")
    write_text(obj, read_text(obj).rstrip() + f"\n\n## Consigne de l'utilisateur du {quand}\n{texte}\n"
               "RÈGLE : ne modifier QUE ce que cette consigne demande ; garder tout le reste (fait, validé, verrouillé) tel quel.\n")
    append_journal(nom, f"📝 CONSIGNE DE L'UTILISATEUR ({quand}) : {texte[:600]} → re-planification des étapes restantes "
                        "après l'étape en cours (seules les étapes concernées changent).")
    try:
        git(nom, "add", ".pilote/OBJECTIF.md", ".pilote/JOURNAL.md")
        git(nom, "commit", "-q", "-m", f"Consigne de l'utilisateur du {quand}")
    except Exception:  # noqa: BLE001 — le texte est écrit ; le commit sera repris par la prochaine étape
        pass
    relance = {"pause", "bloque", "arrete", "termine"}

    def maj(s):
        s["replanifier"] = True
        if tout_de_suite and s.get("etape") and s.get("statut") in ("en_cours", "planification"):
            s["interrompre"] = f"consigne urgente du {quand}"
        s["replan_raison"] = f"consigne de l'utilisateur du {quand} : {texte[:400]}"
        if reprendre and s.get("statut") in relance:
            s["statut"] = "en_cours" if read_text(pilot_path(nom, "PLAN.md")) else "planification"
            s["etape"] = None
            s["essais"] = 0
    st = modifier_status(nom, maj) if st.get("animation") else (maj(st), save_status(nom, st), st)[2]
    etat = LABELS.get(st.get("statut"), st.get("statut"))
    suite = ("L'étape en cours s'arrête dans la minute (travail gardé de côté) et le plan est revu aussitôt."
             if st.get("interrompre") else
             "Le plan sera revu juste après l'étape en cours." if st.get("statut") in ("en_cours", "planification")
             else f"Le projet est « {etat} » : le plan sera revu dès sa reprise"
                  + ("" if reprendre else " (pilote_reprendre, ou pilote_consigne avec reprendre=true)") + ".")
    return (f"📝 Consigne enregistrée pour « {nom} » (objectif + journal, {quand}). {suite} "
            f"Suivi : pilote_etat('{nom}')" + (f" ou {WEB}/animation/p/{nom}" if st.get("animation") else "") + ".")


@mcp.tool()
def pilote_pause(nom: str) -> str:
    """Met un projet en pause (l'étape en cours est interrompue et annulée proprement)."""
    return _set(nom, "pause", ("planification", "en_cours") + WAITING_STATUSES)


@mcp.tool()
def pilote_reprendre(nom: str) -> str:
    """Reprend un projet en pause, bloqué ou arrêté."""
    st = load_status(nom)
    target = "en_cours" if read_text(pilot_path(nom, "PLAN.md")) else "planification"
    return _set(nom, target, ("pause", "arrete", "bloque")) if st else f"Projet « {nom} » introuvable."


@mcp.tool()
def pilote_arreter(nom: str) -> str:
    """Arrête définitivement un projet (le code et l'historique git restent sur le disque)."""
    return _set(nom, "arrete", ("planification", "en_cours", "pause", "bloque") + WAITING_STATUSES)


if __name__ == "__main__":
    mcp.run()
