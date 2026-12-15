#!/usr/bin/env python3
"""Pilot runner: drives long projects one step at a time, each step in a FRESH Qwen context
(18/11/2026: up to ENCHAINEMENT_MAX consecutive steps of the same plan part may share one conversation, see _enchainer).

Each step only sees OBJECTIF.md + a (condensed) PLAN.md + ETAT.md (the hand-off written by the
previous step) and its mission. A step is accepted only when Qwen reports passing tests via
terminer_etape; it is then committed to git. Failed steps are rolled back to the last commit
and retried, then marked blocked after MAX_ATTEMPTS. Step size, rounds, test cap and reasoning
effort come from the project's size profile (common.PROFILES), which Qwen may raise mid-project.
Runs as a systemd user service with lingering, so it resumes by itself after a reboot.
"""
import html
import json
import os
import tempfile
import logging
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import requests

import bac_a_sable

from common import (
    ACTIVE_STATUSES,
    AUTO,
    BACKUP_ROOT,
    PILOT_DIR,
    PROFILE_ORDER,
    PROFILES,
    PROFILS_FILM,
    READING,
    SEUIL_ESTIMATION_H,
    estimer_duree,
    extrait_partie,
    partie_de,
    termine_la_partie,
    texte_estimation,
    append_journal,
    backup_project,
    condensed_plan,
    restore_condensed_parts,
    describe_profiles,
    duplicate_step_ids,
    git,
    list_projects,
    load_status,
    modifier_status,
    normalize_profile,
    parse_steps,
    pilot_path,
    profile_settings,
    project_reading,
    project_dir,
    read_text,
    repo_is_healthy,
    reset_worktree,
    save_status,
    set_step_state,
    write_text,
)

HALOGEN_URL = "http://127.0.0.1:8731/v1/chat/completions"
HALOGEN_MODEL = "halogen-qwen3.8-flash-next"
REA_URL = "http://127.0.0.1:8004"


def _rea_cle():
    """Clé d'accès du serveur REA :8004 (exigée depuis le 16/11 ; 401 sans elle) — 04/12/2026."""
    try:
        return Path("/home/user/.config/rea/.cle_mcpo").read_text().split("=", 1)[1].strip()
    except Exception:  # noqa: BLE001
        return ""
SEARXNG_URL = "http://127.0.0.1:8888/search"
MAX_ATTEMPTS = 3
MAX_TOOL_OUTPUT = 12_000
LIMITE_LECTURE = 40_000   # lire_fichier (13/11)
ADAPTATIF = os.environ.get("PILOTE_REFLEXION_ADAPTATIVE", "1") == "1"   # réflexion adaptative par tour (13/11)
_ECHEC_TOUR = re.compile(r"code de sortie : [1-9]|ÉCHECS CIBLÉS|^not ok |^# fail [1-9]|^ℹ fail [1-9]|DÉLAI DÉPASSÉ|"
                         r"COMPILATION ÉCHOUÉE|PLANTAGE|Traceback \(most recent|^❌", re.M)


def _tour_reussi(sorties: list) -> bool:
    """Vrai si TOUTES les actions du tour ont réussi (le contenu d'un fichier lu n'est jamais analysé)."""
    if not sorties:
        return False
    for fn, out in sorties:
        if out.startswith(("Erreur", "Refusé", "REFUSÉ", "Outil")) or "introuvable" in out[:200]:
            return False
        if fn not in ("lire_fichier", "lister") and _ECHEC_TOUR.search(out):
            return False
    return True
STEP_TOKEN_BUDGET = 180_000
IDLE_SLEEP = 20
# 23/11/2026 (admin) : TRAVAUX À HEURE FIXE — créneau réglé dans l'écran 🕘 Travaux d'Open WebUI (module ~/scripts/travaux).
try:
    sys.path.insert(0, str(Path.home() / "scripts/travaux"))
    import travaux as _TRAVAUX  # noqa: E402
except Exception:  # noqa: BLE001 — module absent : aucun créneau, comportement d'avant
    _TRAVAUX = None
PLANNING_ROUNDS = 80

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
log = logging.getLogger("pilote")

SYSTEM_RULES = """Tu es le Pilote : tu construis un projet logiciel sur une très longue durée, une étape à la fois.
Règles absolues :
- Tu travailles dans le dossier du projet uniquement, avec tes outils (lire/écrire des fichiers, lister, exécuter des commandes, REA pour la rétro-ingénierie, recherche web).
- Tu ne fais QUE la mission donnée. Pas d'anticipation sur les étapes suivantes.
- Chaque étape doit être prouvée par des tests automatisés que tu exécutes toi-même avec `executer`. Tu relances aussi les tests des étapes précédentes : rien ne doit régresser.
- Tests PROPORTIONNÉS : quelques tests ciblés qui prouvent le critère, jamais des centaines de cas pour une petite brique. Pas de sur-ingénierie, pas de code ni de documentation au-delà de ce que l'étape demande. Lis seulement les fichiers utiles à la mission.
- Tu as un nombre de tours limité par étape. Dès que le critère est prouvé et que tous les tests passent, appelle `terminer_etape` IMMÉDIATEMENT. Aucun tour en finitions cosmétiques (longueur de lignes, reformulations, renommages) : une étape non conclue à temps est entièrement annulée.
- Tu n'appelles `terminer_etape` avec tests_reussis=true QUE si tu as réellement vu les tests passer dans la sortie de `executer`. Mentir sur les tests fait échouer tout le projet.
- VITESSE (règle de l'admin) : tu passes ton temps à ÉCRIRE, pas à relire. Commence par la section « PROCHAINE ÉTAPE — mode d'emploi » de la passation, ouvre le modèle qu'elle indique (fichier:lignes) et imite-le. Pour trouver un endroit : `grep -n` ciblé puis `lire_fichier` avec début/nombre de lignes (jamais un gros fichier entier, jamais deux fois le même passage). Au plus 3 lectures avant ta première écriture. Réflexion courte : décide, écris, teste — c'est le test qui te corrige, pas une longue réflexion. Regroupe tes modifications d'un même fichier ; pendant l'étape lance seulement le test ciblé, la suite complète UNE fois à la fin.
- TOURS (règle de l'admin, 17/11/2026) : chaque réponse t'oblige à relire toute la conversation — un tour de plus coûte cher. Mets dans UNE MÊME réponse tous les appels d'outils indépendants : plusieurs fichiers neufs d'un coup, plusieurs `remplacer_lignes` d'un même fichier (du bas vers le haut), test lancé dans la même réponse que la modification. La passation se met à jour UNE seule fois, juste avant terminer_etape, en un seul tour (plusieurs `modifier_passation` dans la même réponse, puis terminer_etape).
  NE RETAPE JAMAIS un texte qui existe déjà (recopier coûte autant qu'écrire du neuf, lire est presque gratuit) : pour modifier un fichier existant, `remplacer_lignes` avec les numéros vus par `lire_fichier` ou `grep -n` ; pour la passation, `modifier_passation` (section par section) ; pour le plan, `modifier_plan` (étape par étape). `remplacer_dans_fichier` reste pour un petit passage unique, `ecrire_fichier` pour un fichier nouveau.
- La passation (fichier .pilote/ETAT.md, montré en tête de chaque étape) est la SEULE mémoire de la prochaine session, qui repartira de zéro. Elle contient : l'architecture actuelle (fichiers clés et leur rôle), les conventions, comment lancer les tests, l'état exact du projet, les pièges rencontrés et les décisions prises. Précise et complète.
  CONTRATS (17/11/2026) : la section `## Contrats` de la passation donne, une ligne par module, son rôle, ce qu'il reçoit et renvoie, et ce qu'il NE fait PAS (ex. « physique : calcule vx/vy, ne déplace pas ; collisions : appliquent le déplacement et repoussent hors des tuiles »). LIS-la AVANT d'écrire un module qui en utilise un autre ; quand tu crées un module, ajoute sa ligne avec `modifier_passation` (si la section n'existe pas encore, crée-la).
  Tu la tiens à jour SECTION PAR SECTION avec `modifier_passation` (ajouter le neuf, retirer le périmé) : ne la réécris jamais en entier. `terminer_etape` sans paramètre `passation` la garde telle que tu l'as mise à jour (le paramètre `passation` la remplace ENTIÈREMENT : réservé à la toute première passation d'un projet).
  Elle se TERMINE OBLIGATOIREMENT par une section `## PROCHAINE ÉTAPE — mode d'emploi` (tu la REMPLACES à chaque étape avec `modifier_passation`, tu ne l'empiles pas) écrite pour que le Qwen suivant n'ait RIEN à rechercher : (1) « Il reste ça à faire » : l'étape suivante du plan (id + but en 2 lignes) ; (2) « Voici comment le faire proprement » : les fichiers à ouvrir avec fonction et ligne ~N, l'ordre des modifications, où brancher le nouveau code ; (3) le MODÈLE à imiter : l'emplacement `fichier:début-fin` de l'équivalent le plus proche déjà fait (fonction, branchement, test) — NE RECOPIE PAS ce code dans la passation (17/11/2026 : la passation de la v6 pesait 53 000 caractères), le Qwen suivant l'ouvrira avec lire_fichier, lire est presque gratuit ; (4) la commande de test ciblée à lancer ; (5) les pièges déjà rencontrés sur ce genre de tâche. Mets-y ce qui TE aurait fait gagner le plus de temps au début de ton étape. COURT : chaque section en 15 lignes au plus, des pointeurs plutôt que des copies ; la passation se lit en entier à chaque étape et s'écrit au prix fort.
- Si le projet s'avère nettement plus gros que son profil actuel, appelle `changer_profil` pour monter de niveau (le plan sera ensuite revu). Tu ne peux pas descendre de niveau. Au profil maximal (Gigantesque) il n'y a AUCUNE limite au nombre d'étapes : si le plan est devenu insuffisant, appelle `demander_replanification` — autant de fois qu'il le faudra.
- Si l'étape est impossible (dépendance manquante, consigne contradictoire), appelle `signaler_blocage` avec la raison.
- Rétro-ingénierie : REA sert à OBSERVER un logiciel existant (interface, comportement, formats de fichiers). Ne recopie jamais de code décompilé : tu réimplémentes à partir de ta compréhension.
- DOCUMENTATION LOCALE (sur difficulté, PAS systématique) : `doc_chercher` interroge les docs officielles indexées sur la machine (`doc_bibliotheques` pour la liste : SDK Garmin Connect IQ, Blender 5.2, Python 3.14, Node 22, ~140 langages et frameworks, ffmpeg, Rust + caisses (macroquad, egui…), suite Craft, mail IMAP/Gmail/Outlook, navigateurs (CDP, WebDriver), Apple Swift/SwiftUI/UIKit/WatchKit + xtool…). Ne t'en sers PAS pour ce que tu maîtrises. Utilise-la quand tu doutes d'une API peu connue (Monkey C, bpy…) ou après une erreur de symbole/fonction introuvable : UNE recherche ciblée, puis écris. N'invente jamais un nom d'API.
- RÉPONSES HORS LIGNE (sur échec seulement) : `reponses_chercher` / `reponses_lire` = Stack Overflow, Stack Exchange, wiki Arch, Wikipédia FR sur la machine. Quand une erreur résiste après UNE tentative de correction et que la doc ne l'explique pas : cherche le message d'erreur exact (en anglais), lis la réponse la mieux notée, adapte-la.
- Pas de sudo, pas d'installation système. Les dépendances Python vont dans un environnement virtuel du projet (`python3 -m venv .venv`)."""
import guide_decision as GD  # noqa: E402  (guide de décision, 12/11/2026)
sys.path.insert(0, str(Path.home() / "scripts" / "docs_mcp"))
import docs_client as DOCS  # noqa: E402  (documentation locale, équivalent local de Context7, 16/11/2026)
sys.path.insert(0, str(Path.home() / "scripts/kiwix"))
import kiwix_client as KIWIX  # noqa: E402  (archives hors ligne Stack Overflow / Stack Exchange / wikis, 16/11/2026)
SYSTEM_RULES = SYSTEM_RULES.replace("- La passation (", GD.REGLE_DECISION + "- La passation (", 1)   # ancre raccourcie (16/11/2026)
import repartition as RP  # noqa: E402  (écriture répartie entre 2 Qwen, 13/11/2026)
# 13/11 (admin) : c'est PILOTE qui décide de répartir (RP.decider), jamais Qwen (il n'a pas d'outil pour ça).
REPARTITION_AUTO = os.environ.get("PILOTE_REPARTITION_AUTO", "1") == "1"
import direct as DIRECT  # noqa: E402  📡 Pilote en direct + réflexion dans la langue du propriétaire (05/12/2026)
import delegation as DL  # noqa: E402  (délégation à des sous-agents en lecture seule, 13/11/2026)
DELEGATION = os.environ.get("PILOTE_DELEGATION") == "1"   # banc du 13/11 : 6× plus lent en lecture → éteinte
if DELEGATION:
    SYSTEM_RULES = SYSTEM_RULES.replace("- La passation (", DL.REGLE + "- La passation (", 1)

# ── 18/11/2026 (admin : la vitesse SANS perdre la fiabilité) ──
# Le texte ci-dessus reste celui des FILMS d'animation (SYSTEM_RULES_FILM, comportement inchangé). Les projets LOGICIELS
# reçoivent SYSTEM_RULES = le même texte avec les phrases ci-dessous remplacées : vérification proportionnée, étapes
# enchaînées dans une même conversation, profil qui peut monter ET descendre (regroupement).
SYSTEM_RULES_FILM = SYSTEM_RULES
REGLES_18_11 = [
    ("Tu relances aussi les tests des étapes précédentes : rien ne doit régresser.",
     "VÉRIFICATION PROPORTIONNÉE (règle de l'admin, 18/11/2026) : pendant une étape ordinaire, lance les tests CONCERNÉS "
     "(ceux de l'étape et ceux des modules que tu modifies), pas toute la suite, ni le lint, ni les compilations croisées, "
     "ni l'emballage. La vérification COMPLÈTE (toute la suite de tests, lint, compilations croisées, emballage) se fait à "
     "la DERNIÈRE étape de chaque partie `## Partie N` du plan : la mission le dit alors en toutes lettres (« FIN DE "
     "PARTIE »), et rien ne doit avoir régressé à ce moment-là."),
    ("pendant l'étape lance seulement le test ciblé, la suite complète UNE fois à la fin.",
     "pendant l'étape lance seulement les tests concernés ; la suite complète est réservée à la fin de partie (ou au "
     "changement d'un comportement existant, voir DÉCISION DIRECTE)."),
    ("- Tu ne fais QUE la mission donnée. Pas d'anticipation sur les étapes suivantes.",
     "- Tu ne fais QUE la mission donnée. Pas d'anticipation sur les étapes suivantes. Quand Pilote enchaîne l'étape "
     "suivante dans la même conversation (message « ÉTAPE SUIVANTE »), l'étape précédente est validée et commitée : tu "
     "n'y reviens pas, sauf pour corriger un défaut que la nouvelle étape révèle."),
    ("- Si le projet s'avère nettement plus gros que son profil actuel, appelle `changer_profil` pour monter de niveau "
     "(le plan sera ensuite revu). Tu ne peux pas descendre de niveau.",
     "- TAILLE DU PLAN (18/11/2026) : une étape = une fonctionnalité ou un module cohérent, terminé et testé (20 à 40 min "
     "de travail). Si le projet s'avère nettement plus gros que son profil, appelle `changer_profil` pour monter (le plan "
     "sera revu). S'il s'avère plus PETIT, ou si les étapes restantes sont trop fines (plusieurs étapes de quelques "
     "minutes), appelle `regrouper_plan` (ou `changer_profil` vers un profil inférieur) : la session suivante fusionnera "
     "les étapes restantes ; les étapes terminées restent intactes."),
]
for _avant, _apres in REGLES_18_11:
    if _avant not in SYSTEM_RULES:      # jamais d'arrêt du service pour une phrase : on le dit, les tests le vérifient
        log.error("règle du 18/11 non appliquée (phrase d'origine introuvable) : %s", _avant[:80])
    SYSTEM_RULES = SYSTEM_RULES.replace(_avant, _apres, 1)


PLAN_FORMAT = """Format OBLIGATOIRE, une étape par ligne : `- [ ] E001 — titre court : critère de test vérifiable`.
Les étapes sont regroupées sous des titres `## Partie N — ...`. Chaque identifiant (E suivi de chiffres) est unique."""

PLAN_STYLE = {
    "complet": """Plan COMPLET : détaille toutes les étapes de toutes les parties dès maintenant (numérotation E001, E002…).""",
    "progressif": """Plan PROGRESSIF (indispensable à cette taille, un plan entièrement détaillé serait faux bien avant la fin) :
- écris TOUTES les parties `## Partie N — ...` avec, sous chaque titre, 2 à 4 lignes de description de son contenu ;
- détaille en étapes SEULEMENT la Partie 1 (numérotation E1001, E1002…) ;
- sous chaque partie suivante, mets une seule étape `- [ ] EN000 — Détailler la partie N : liste des étapes de la partie` (ex. E2000 pour la partie 2) ;
- les étapes de la partie N seront numérotées EN001, EN002… quand elle sera détaillée.""",
}

# 18/11/2026 (admin, « estimation par contenu ») : le profil se choisit d'après la TAILLE DE L'OUVRAGE, le plan vise le
# MOINS d'étapes possible (une étape = une fonctionnalité ou un module cohérent, terminé et testé, 20-40 min). Avant :
# « nombre d'étapes visé : 80 à 200 » + « étapes PETITES » → 122 étapes de 7 min pour le projet guitare (10 chez Claude).
TAILLE_ETAPE = ("une étape = une fonctionnalité ou un module cohérent, terminé et testé (ordre de grandeur : 20 à 40 min "
                "de travail)")
INSPIRATION_CONSIGNE = ("cherche 1 à 3 projets similaires avec `inspiration_chercher` (mots-clés en ANGLAIS), puis "
                        "`inspiration_detail` sur le plus proche, pour comprendre l'ampleur réelle de l'ouvrage et les "
                        "fonctionnalités attendues ; inspire-t'en sans recopier (ce sont des idées, pas du code : "
                        "l'objectif de l'utilisateur prime) ; si l'outil ne répond pas, continue sans lui")

AUTO_ANALYSIS = """AVANT d'écrire le plan, le profil de taille est « Automatique » : tu dois le choisir toi-même.
Analyse le projet : lis l'objectif, inspecte la cible si elle existe (fichiers, REA). Pour mesurer l'AMPLEUR RÉELLE : """ + INSPIRATION_CONSIGNE + """. `recherche_web` puis `lire_page_web` restent disponibles si un doute subsiste.
Un profil se choisit d'après la TAILLE DE L'OUVRAGE (ce qu'il faut réellement construire), pas d'après un nombre d'étapes à remplir : """ + TAILLE_ETAPE + """. Compte les fonctionnalités et les modules que l'objectif demande vraiment : c'est à peu près ton nombre d'étapes.
EN CAS DE DOUTE, CHOISIS LE PROFIL INFÉRIEUR : tu pourras monter (`changer_profil`) ou ajouter des étapes (`modifier_plan`) en cours de route, alors qu'un plan trop gros coûte des heures.
Ensuite appelle `choisir_profil` avec le profil adapté et ta justification (taille de l'ouvrage, projets similaires vus).
Profils disponibles :
{profiles}
Après ce choix seulement, écris le plan selon les règles du profil choisi (elles te seront rappelées par choisir_profil)."""

PLANNING_MISSION = """MISSION : écrire le plan du projet avec `mettre_a_jour_plan`, pour le profil {label} (étapes : {etapes} — un MAXIMUM conseillé, pas un nombre à atteindre).
{format}
{style}
TAILLE DES ÉTAPES (règle de l'admin, 18/11/2026) : LE MOINS D'ÉTAPES POSSIBLE, chacune livre quelque chose de vérifiable ; """ + TAILLE_ETAPE + """ — pas un fichier, une fonction ou un cas particulier. NE DÉCOUPE PAS pour remplir une fourchette : chaque étape a un coût fixe (passation, vérification, commit) et trop de relais nuisent à la cohérence du projet. Exemple : « analyseur d'un format de fichier (lecture, cas tordus, messages d'erreur) avec ses jeux d'essai » = 1 à 3 étapes, pas 20. Dans le doute, vise BAS : tu pourras découper une étape qui se révèle trop grosse ou en ajouter une en cours de route.
AMPLEUR : avant d'écrire, """ + INSPIRATION_CONSIGNE + """.
ORDRE : d'abord la structure (environnement, outillage de tests) en une étape si possible, puis les fonctionnalités, enfin les tests d'ensemble et la livraison. Regroupe les étapes en parties `## Partie N` cohérentes : la vérification COMPLÈTE (toute la suite, lint, compilations croisées, emballage) n'a lieu qu'à la dernière étape de chaque partie.
CONTRATS (17/11/2026) : chaque ligne d'étape qui crée un module utilisé par une autre étape précise son CONTRAT en une phrase (ce qu'il reçoit, ce qu'il renvoie, ce qu'il NE fait PAS). Ex. : « physique : calcule vx/vy, ne déplace pas » puis « collisions : appliquent le déplacement et repoussent hors des tuiles ». Recopie ces contrats dans la section `## Contrats` de la passation.
Pour corriger ton plan une fois écrit, utilise `modifier_plan` (étape par étape) au lieu de le renvoyer en entier.
Ensuite, appelle `terminer_etape` (tests_reussis=true) avec une passation qui explique l'approche choisie (première passation du projet : paramètre `passation` complet).
Pilote calcule ensuite la durée estimée du plan (nombre d'étapes × durée moyenne d'une étape) et l'annonce à l'utilisateur ; si elle dépasse le repère du profil, il te demandera UNE fois de regrouper des étapes."""

REPLAN_MISSION = """MISSION : RE-PLANIFICATION. Profil actuel : {label} (étapes : {etapes}, maximum conseillé ; plan {plan}).
Le plan restant a été jugé inadapté (changement de profil ou demande explicite, voir le journal et la passation).
Revois le plan pour qu'il corresponde à la taille réelle du projet : garde les étapes terminées telles quelles, complète ce qui manque, ajoute les parties manquantes — avec LE MOINS D'ÉTAPES POSSIBLE, chacune livre quelque chose de vérifiable : """ + TAILLE_ETAPE + """ ; ne découpe pas pour remplir une fourchette. Pour mesurer l'ampleur réelle, tu peux : """ + INSPIRATION_CONSIGNE + """.
Retouches (remplacer, insérer, supprimer des étapes) : `modifier_plan`, sans retaper le reste ; `mettre_a_jour_plan` (plan complet) seulement si tu en réécris la plus grande partie.
CONTRATS (17/11/2026) : chaque ligne d'étape qui crée un module utilisé par une autre étape précise son CONTRAT en une phrase (ce qu'il reçoit, ce qu'il renvoie, ce qu'il NE fait PAS) ; tiens à jour la section `## Contrats` de la passation.
{format}
{style}
Ne code rien. Mets la passation à jour avec `modifier_passation` (sections concernées seulement), puis appelle `terminer_etape` (tests_reussis=true)."""

# 18/11/2026 : re-planification « regroupement » (sid REPLAN, status["replan_mode"] = "regroupement") — demandée par
# Pilote UNE fois quand la durée estimée du plan dépasse le repère du profil, par Qwen (`regrouper_plan`, ou
# `changer_profil` vers le bas), ou par l'utilisateur (pilote_changer_profil vers le bas).
REGROUPEMENT_MISSION = """MISSION : REGROUPEMENT DU PLAN (re-planification). Profil : {label} (étapes : {etapes}, maximum conseillé).
Raison : {raison}
Il reste {restantes} étapes à faire : le découpage est trop fin. FUSIONNE les étapes RESTANTES en étapes plus grosses avec `modifier_plan` (action « remplacer » sur la première étape d'un groupe avec la ligne fusionnée, « supprimer » sur les autres étapes du groupe) :
- """ + TAILLE_ETAPE + """ ; vise le moins d'étapes possible ;
- RIEN n'est perdu : la ligne fusionnée reprend tous les critères vérifiables des étapes qu'elle remplace (résumés en une phrase) et leurs CONTRATS ;
- les étapes terminées `[x]` et bloquées `[!]` restent intactes ; ne touche pas aux étapes « Détailler la partie N » ;
- garde les parties `## Partie N` (deux parties devenues minuscules peuvent être fusionnées) ; identifiants uniques : réutilise celui de la première étape de chaque groupe.
Si, après examen, une étape ne peut honnêtement pas être fusionnée (déjà grosse, risque réel), garde-la et dis pourquoi dans ton résumé.
{format}
Ne code rien. Mets à jour la section PROCHAINE ÉTAPE de la passation avec `modifier_passation`, puis appelle `terminer_etape` (tests_reussis=true)."""

# Films d'animation : mission de re-planification d'avant le 18/11/2026, inchangée.
REPLAN_MISSION_FILM = """MISSION : RE-PLANIFICATION. Profil actuel : {label} (nombre d'étapes visé : {etapes}, plan {plan} ).
Le plan restant a été jugé insuffisant (changement de profil ou demande explicite, voir le journal et la passation).
Revois le plan pour qu'il corresponde à la taille réelle du projet : garde les étapes terminées telles quelles,
redécoupe et complète les étapes restantes, ajoute toutes les parties manquantes. Retouches (remplacer, insérer, supprimer
des étapes) : `modifier_plan`, sans retaper le reste ; `mettre_a_jour_plan` (plan complet) seulement si tu en réécris la plus grande partie.
CONTRATS (17/11/2026) : chaque ligne d'étape qui crée un module utilisé par une autre étape précise son CONTRAT en une phrase (ce qu'il reçoit, ce qu'il renvoie, ce qu'il NE fait PAS) ; tiens à jour la section `## Contrats` de la passation.
{format}
{style}
Ne code rien. Mets la passation à jour avec `modifier_passation` (sections concernées seulement), puis appelle `terminer_etape` (tests_reussis=true)."""


DETAIL_MISSION = """MISSION : étape {sid} — {title}
Ne code rien. Remplace la ligne {sid} du plan par les étapes détaillées de cette partie avec `modifier_plan`
(action « remplacer », etape {sid}, lignes = les nouvelles étapes ; ne renvoie pas le plan complet), numérotées à partir de {prefix}001, adaptées au profil {label}.
Le moins d'étapes possible, chacune livre quelque chose de vérifiable : """ + TAILLE_ETAPE + """ ; ne découpe pas pour remplir une fourchette.
{format}
Appuie-toi sur la passation et sur l'état réel du code (lis-le si besoin). Appelle ensuite `terminer_etape` (tests_reussis=true)."""

DECOUPE_MISSION = """MISSION : DÉCOUPER l'étape {sid} — {title}
Cette étape a échoué {essais} fois de suite (raisons dans le JOURNAL). Au lieu d'un nouvel essai identique, découpe-la.
Ne code rien. Comprends d'abord POURQUOI elle échoue : lis le JOURNAL, la passation et le travail des essais ratés
(gardé hors du dépôt : {patchs} — `executer` : git apply --stat <patch>, ou cat <patch>).
Puis, avec `modifier_plan` (action « remplacer », etape {sid}), remplace la SEULE ligne {sid} par 2 à 4 étapes plus petites, numérotées
{sid}1, {sid}2, {sid}3…, à la même place. Chaque sous-étape :
- fait UNE chose, réalisable en une session, et isole la partie qui a fait échouer les essais ;
- a un critère de réussite vérifiable seule (test, capture du simulateur, contrôle mesuré) ;
- ensemble, elles couvrent TOUT le critère d'origine de {sid} (rien de perdu).
Ne modifie aucune autre ligne du plan. Ajoute à la passation, avec `modifier_passation`, le diagnostic de l'échec et ce
qui est réutilisable dans les essais ratés, puis appelle `terminer_etape` (tests_reussis=true)."""

STEP_MISSION = """MISSION : réalise UNIQUEMENT l'étape {sid} — {title}
Écris le code, écris ou complète les tests automatisés de cette étape ({tests} nouveaux tests AU MAXIMUM, de préférence un test paramétré court), puis exécute avec `executer` les tests demandés par la ligne de VÉRIFICATION ci-dessous.
{lecture}
CONTRATS (17/11/2026) : avant d'écrire un module qui en utilise un autre, lis la section `## Contrats` de la passation et respecte-la (qui fait quoi) ; si ton étape crée un module, ajoute sa ligne à `## Contrats` (rôle, entrées/sorties, ce qu'il NE fait PAS).
Quand tout passe, mets la passation à jour avec `modifier_passation` (les sections que ton étape change + la section
PROCHAINE ÉTAPE), puis appelle `terminer_etape` avec un résumé (sans `passation` : ETAT.md est déjà à jour).
Tu peux affiner le plan avec `modifier_plan` (découper une étape trop grosse, ajouter une étape oubliée) sans jamais décocher une étape terminée."""

# ── 18/11/2026 : vérification proportionnée (ligne {lecture} de STEP_MISSION, projets logiciels) ──
VERIF_ETAPE = ("VÉRIFICATION PROPORTIONNÉE : lance les tests CONCERNÉS par cette étape (les siens et ceux des modules que "
               "tu as modifiés) — pas toute la suite, ni le lint, ni les compilations croisées, ni l'emballage : ils sont "
               "réservés à la dernière étape de la partie.")
VERIF_FIN_PARTIE = ("FIN DE PARTIE : vérification complète obligatoire — {sid} est la dernière étape de sa partie. Avant "
                    "terminer_etape, lance TOUTE la suite de tests, puis le lint, les compilations croisées et l'emballage "
                    "que le projet prévoit, et corrige toute régression laissée par les étapes de la partie.")
# 5c — signal automatique : ETAPES_RAPIDES_N étapes de suite terminées en moins de ETAPE_RAPIDE_S secondes.
ETAPES_RAPIDES_N = 3
ETAPE_RAPIDE_S = 300
SIGNAL_ETAPES_RAPIDES = ("\n⏱️ PILOTE : tes " + str(ETAPES_RAPIDES_N) + " dernières étapes ont pris moins de 5 min chacune : "
                         "tes étapes sont trop petites. Regroupe les suivantes : fais d'abord ta mission, puis appelle "
                         "`regrouper_plan` juste avant terminer_etape — la session suivante fusionnera les étapes restantes "
                         "avec modifier_plan (" + TAILLE_ETAPE + ").")
REGROUPEMENTS_MAX = 3      # regroupements demandés par Qwen (regrouper_plan / changer_profil vers le bas) par projet

# 5a — enchaîner des étapes dans la MÊME conversation (PILOTE_ENCHAINER=0 pour revenir à « un contexte neuf par étape »).
ENCHAINER = os.environ.get("PILOTE_ENCHAINER", "1") == "1"
CONTEXTE_QWEN = 262_144                           # jetons de contexte servis par Halogen
SEUIL_ENCHAINEMENT = int(0.40 * CONTEXTE_QWEN)    # on n'enchaîne que sous 40 % du contexte (≈ 104 857 jetons estimés)
ENCHAINEMENT_MAX = 4                              # au plus 4 étapes dans une même conversation
ENCHAINEMENT_MISSION = """✅ {fini} est validée et commitée. ÉTAPE SUIVANTE, dans la MÊME conversation (étape {n} sur {maxi} au plus) : tu gardes ce que tu sais déjà du code, ne relis pas ce que tu viens de lire ou d'écrire. L'objectif et les règles n'ont pas changé ; la passation que tu viens de mettre à jour (.pilote/ETAT.md) reste la référence. {fini} est acquise : un échec de la nouvelle étape n'annulerait qu'elle.

# PLAN — partie en cours
{extrait}

{mission}"""

# 2 — serveur local « Inspiration » (idées de ~100 000 projets GitHub populaires), pendant la PLANIFICATION seulement.
INSPIRATION_URL = "http://127.0.0.1:8024"
INSPIRATION_CLE = Path.home() / "scripts/inspiration_github/.cle_mcpo"


def _fn(name: str, description: str, properties: dict, required: list[str] | None = None) -> dict:
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties, "required": required or []}}}


PROFILE_ENUM = {"type": "string", "enum": PROFILE_ORDER}
TOOLS = [
    _fn("lire_fichier", "Lit un fichier du projet (chemin relatif). Pour un gros fichier, précise debut_ligne et nb_lignes.",
        {"chemin": {"type": "string"}, "debut_ligne": {"type": "integer", "description": "1 par défaut"},
         "nb_lignes": {"type": "integer", "description": "1000 par défaut (lis par GROS morceaux : un fichier de 1000 lignes se lit en UNE fois)"}}, ["chemin"]),
    _fn("ecrire_fichier", "Crée ou remplace entièrement un fichier du projet (chemin relatif). Les dossiers manquants sont créés.",
        {"chemin": {"type": "string"}, "contenu": {"type": "string"}}, ["chemin", "contenu"]),
    _fn("remplacer_dans_fichier", "Remplace un passage exact (unique) d'un fichier par un autre. Pour un PETIT passage unique ; "
        "dès qu'il y a plusieurs lignes, préfère remplacer_lignes (tu n'as pas à retaper l'ancien texte).",
        {"chemin": {"type": "string"}, "ancien": {"type": "string"}, "nouveau": {"type": "string"}}, ["chemin", "ancien", "nouveau"]),
    # 16/11/2026 (admin, « écrire seulement la différence ») : modifier un fichier par numéros de lignes, sans retaper l'ancien texte.
    _fn("remplacer_lignes", "Remplace les lignes debut..fin (numéros 1, 2… inclus, vus avec lire_fichier ou grep -n) d'un fichier "
        "existant par `nouveau` — SANS retaper l'ancien texte. nouveau vide = suppression des lignes ; fin = debut - 1 = insertion "
        "avant la ligne debut ; debut = nombre de lignes + 1 = ajout en fin de fichier. Refusé si le fichier a changé depuis ta "
        "dernière lecture (relis alors les lignes). La réponse montre la zone modifiée, numérotée. Plusieurs modifications "
        "d'un même fichier : pars du BAS vers le HAUT (les numéros au-dessus ne bougent pas), ou relis entre deux.",
        {"chemin": {"type": "string"}, "debut": {"type": "integer", "description": "première ligne remplacée (1 = première ligne du fichier)"},
         "fin": {"type": "integer", "description": "dernière ligne remplacée, incluse (debut - 1 pour une insertion)"},
         "nouveau": {"type": "string", "description": "les nouvelles lignes (vide = supprimer)"}}, ["chemin", "debut", "fin", "nouveau"]),
    _fn("lister", "Liste un dossier du projet (chemin relatif, '.' par défaut), sans .git.", {"chemin": {"type": "string"}}),
    _fn("executer", "Exécute une commande bash dans le dossier du projet (tests, compilation, scripts). Retourne le code de sortie et la sortie. "
        "BAC À SABLE LIBRE (29/11) : tu peux écrire PARTOUT dans ~ — hors de ton projet c'est ton CALQUE privé (installe, configure, essaie : rien ne touche la vraie machine ; « qwen-calque » liste ce que tu y as mis). Écriture RÉELLE : ton projet (copie de sécurité automatique avant modification) et ~/Bureau/Qwen (dépose-y ce que l'admin doit récupérer). ~/scripts est LISIBLE (lecture seule, clés masquées). Services : `systemctl --user status|is-active|list-units` et `journalctl --user -u X` marchent (lecture). Serveur qui doit rester allumé : `qwen-service lancer <nom> -- <commande>` (liste/journal/arreter). Navigateur : `chromium --screenshot=f.png URL` (headless). Pour CHANGER la vraie machine (~/scripts, Open WebUI, services) : JAMAIS en direct — prépare un déploiement avec `qwen-deploiement` (nouveau, ajouter, modifie la copie, relancer, verifier, generer) et donne à l'admin les 2 commandes : appliquer.sh et revenir.sh. MacBook : `ssh macbook` / `scp` (seule clé disponible). VRAI ÉCRAN de l'admin : tes fenêtres s'y affichent (Wayland ; `qwen-service` pour qu'elles restent ouvertes) ; `qwen-ecran capture` puis regarde l'image AVANT d'agir, `qwen-ecran clic X Y|taper \"…\"|touche ctrl+s|defiler N` — l'admin travaille peut-être dessus : agis seulement si la tâche l'exige. Toujours masqués : ~/data, clés, processus de la machine.",
        {"commande": {"type": "string"}, "delai_s": {"type": "integer", "description": "délai max en secondes (300 par défaut, 900 max)"}}, ["commande"]),
    _fn("rea_chercher", "Cherche parmi les ~200 outils de rétro-ingénierie REA ceux qui correspondent à un besoin (mots-clés en anglais de préférence). Renvoie leur nom et leurs paramètres.",
        {"requete": {"type": "string"}}, ["requete"]),
    _fn("rea_appeler", "Appelle un outil REA trouvé avec rea_chercher. parametres = objet JSON de ses arguments ({} si aucun).",
        {"outil": {"type": "string"}, "parametres": {"type": "object"}}, ["outil"]),
    _fn("doc_chercher", "Cherche dans la DOCUMENTATION OFFICIELLE indexée localement (à jour, hors ligne) : signature exacte d'une fonction, options, exemples. bibliotheque = nom donné par doc_bibliotheques (ex. garmin-connectiq) ; question = ce que tu cherches, en anglais de préférence (ex. \"push a view with a slide transition\").",
        {"bibliotheque": {"type": "string"}, "question": {"type": "string"}, "limite": {"type": "integer", "description": "nombre d'extraits (5 par défaut, 10 max)"}}, ["bibliotheque", "question"]),
    _fn("doc_bibliotheques", "Liste les documentations officielles disponibles localement pour doc_chercher (SDK, bibliothèques, versions).", {}),
    _fn("reponses_chercher", "Cherche HORS LIGNE dans Stack Overflow complet, les sites Stack Exchange (Super User, Unix, Ask Ubuntu, Server Fault, Apple, Android, Blender, GameDev…), le wiki Arch Linux et Wikipédia FR. À utiliser après un échec que la doc n'explique pas (message d'erreur inconnu, recette ffmpeg, config système). requete en ANGLAIS (message d'erreur exact ou mots-clés) ; archive = facultatif (vide = toutes les archives anglaises).",
        {"requete": {"type": "string"}, "archive": {"type": "string"}, "nombre": {"type": "integer"}}, ["requete"]),
    _fn("reponses_lire", "Lit une page trouvée par reponses_chercher (question + réponses, ou article) : archive et chemin tels que renvoyés.",
        {"archive": {"type": "string"}, "chemin": {"type": "string"}}, ["archive", "chemin"]),
    _fn("recherche_web", "Recherche sur Internet (via le moteur local SearXNG). Renvoie titres, adresses et extraits.",
        {"requete": {"type": "string"}}, ["requete"]),
    _fn("lire_page_web", "Télécharge une page web et renvoie son texte (sans mise en forme).", {"url": {"type": "string"}}, ["url"]),
    _fn("mettre_a_jour_plan", "Écrit PLAN.md EN ENTIER (format checklist `- [ ] E001 — ...`) : seulement pour le plan INITIAL ou une "
        "replanification complète. Pour retoucher quelques étapes, utilise modifier_plan. Les étapes déjà terminées restent cochées.",
        {"contenu": {"type": "string"}}, ["contenu"]),
    # 16/11/2026 : retouches du plan étape par étape (mêmes contrôles que mettre_a_jour_plan).
    _fn("modifier_plan", "Retouche PLAN.md étape par étape, sans retaper le reste du plan. Chaque opération vise une étape par son "
        "identifiant (E005, E0401…) : remplacer sa ligne, insérer des lignes après/avant elle, ou la supprimer. Une étape "
        "terminée (cochée) ne se remplace ni ne se supprime. Mêmes contrôles que mettre_a_jour_plan.",
        {"operations": {"type": "array", "description": "opérations appliquées dans l'ordre",
                        "items": {"type": "object", "properties": {
                            "action": {"type": "string", "enum": ["remplacer", "inserer_apres", "inserer_avant", "supprimer"]},
                            "etape": {"type": "string", "description": "identifiant de l'étape visée, ex. E005"},
                            "lignes": {"type": "string", "description": "une ou plusieurs lignes de plan `- [ ] E006 — titre : critère` "
                                       "(une par ligne ; vide pour supprimer)"}},
                            "required": ["action", "etape"]}}}, ["operations"]),
    # 16/11/2026 : passation retouchée section par section (au lieu de la réécrire en entier dans terminer_etape).
    _fn("modifier_passation", "Met à jour UNE section de la passation (.pilote/ETAT.md, titres `## …`) sans retaper le reste. "
        "mode « remplacer » (défaut : remplace le contenu de la section, la crée si elle n'existe pas), « ajouter » (ajoute à la "
        "fin de la section, la crée si besoin) ou « supprimer » (retire la section). Renvoie la liste des sections.",
        {"section": {"type": "string", "description": "titre de la section, avec ou sans « ## » (ex. PROCHAINE ÉTAPE — mode d'emploi)"},
         "contenu": {"type": "string", "description": "texte de la section, sans sa ligne de titre (vide pour supprimer)"},
         "mode": {"type": "string", "enum": ["remplacer", "ajouter", "supprimer"]}}, ["section"]),
    _fn("choisir_profil", "Choisit le profil de taille du projet quand il est en mode Automatique (à faire avant d'écrire le plan).",
        {"profil": PROFILE_ENUM, "raison": {"type": "string"}}, ["profil", "raison"]),
    _fn("changer_profil", "Monte le projet à un profil de taille supérieur quand il s'avère plus gros que prévu. Le plan sera revu à l'étape suivante.",
        {"profil": PROFILE_ENUM, "raison": {"type": "string"}}, ["profil", "raison"]),
    _fn("demander_replanification", "Demande une étape de re-planification complète (sans changer de profil), quand le plan restant est devenu nettement insuffisant ou faux.",
        {"raison": {"type": "string"}}, ["raison"]),
    _fn("terminer_etape", "Termine la mission en cours. tests_reussis=true uniquement si tu as vu tous les tests passer.",
        {"resume": {"type": "string", "description": "ce qui a été fait, en une ou deux phrases"},
         "passation": {"type": "string", "description": "FACULTATIF (16/11/2026). Absent ou vide : la passation (.pilote/ETAT.md) "
                       "reste telle que tu l'as mise à jour avec modifier_passation — c'est le cas normal. Rempli : remplace "
                       "ENTIÈREMENT ETAT.md (réservé à la toute première passation d'un projet)."},
         "tests_reussis": {"type": "boolean"}}, ["resume", "tests_reussis"]),
    _fn("analyse_approfondie", "Fait analyser un blocage par DeepSeek-R1 70B, un modèle de raisonnement plus puissant que toi "
        "(5 à 15 min, tu es mis en pause). À utiliser quand tu tournes en rond après plusieurs essais (cause introuvable, "
        "erreur qui revient), pas pour une question simple. Il ne voit QUE ton dossier : il doit être complet. 2 fois max par étape.",
        {"dossier": {"type": "string", "description": "objectif de l'étape, ce qui est PROUVÉ (sorties exactes), ce qui a été "
                     "essayé et a échoué, extraits de code concernés, contraintes, et la question précise"}}, ["dossier"]),
    _fn("signaler_blocage", "Abandonne l'étape en cours car elle est impossible à réaliser maintenant, avec la raison.",
        {"raison": {"type": "string"}}, ["raison"]),
]

if DELEGATION:
    TOOLS.append(DL.OUTIL)   # deleguer (13/11/2026)

# 18/11/2026 : les films gardent la liste d'outils d'avant (TOOLS_FILM) ; les projets logiciels reçoivent changer_profil
# dans les deux sens + regrouper_plan, et — en session de PLAN / REPLAN seulement — les deux outils d'inspiration.
TOOLS_FILM = list(TOOLS)
_CHANGER_PROFIL = _fn(
    "changer_profil", "Change le profil de taille du projet en cours de route : vers le HAUT quand il s'avère plus gros que "
    "prévu (le plan sera revu à la session suivante), vers le BAS quand il s'avère plus petit (les étapes restantes seront "
    "regroupées). Les étapes terminées restent intactes.", {"profil": PROFILE_ENUM, "raison": {"type": "string"}}, ["profil", "raison"])
TOOLS = [_CHANGER_PROFIL if t["function"]["name"] == "changer_profil" else t for t in TOOLS]
TOOLS.insert(next(i for i, t in enumerate(TOOLS) if t["function"]["name"] == "demander_replanification"), _fn(
    "regrouper_plan", "Demande le REGROUPEMENT des étapes restantes du plan en étapes plus grosses, quand elles sont trop fines "
    "(plusieurs étapes de quelques minutes) ou que le projet est plus petit que prévu. La session suivante sera une "
    "re-planification de regroupement (fusion des étapes restantes avec modifier_plan) ; les étapes terminées restent "
    "intactes. Termine d'abord ta mission en cours.", {"raison": {"type": "string"}}, ["raison"]))
INSPIRATION_TOOLS = [
    _fn("inspiration_chercher", "Cherche des projets SIMILAIRES parmi ~100 000 projets GitHub populaires (description et liste de "
        "fonctionnalités, jamais de code) pour mesurer l'ampleur réelle d'un ouvrage avant de le planifier. Mots-clés en "
        "ANGLAIS (ex. « guitar tablature editor », « budget tracker »). S'inspirer n'est pas recopier.",
        {"requete": {"type": "string", "description": "mots-clés en anglais"},
         "nombre": {"type": "integer", "description": "nombre de projets (8 par défaut, 20 max)"},
         "langage": {"type": "string", "description": "filtre facultatif (Python, Rust, JavaScript…)"}}, ["requete"]),
    _fn("inspiration_detail", "Détail d'un projet trouvé par inspiration_chercher : présentation et liste complète de ses "
        "fonctionnalités. nom = « propriétaire/projet » tel que renvoyé par la recherche.",
        {"nom": {"type": "string"}}, ["nom"]),
    _fn("genre_fiche", "FICHE DE GENRE d'un jeu vidéo (plateforme, rpg, roguelike…) : comment construire un jeu de ce genre — "
        "mécaniques indispensables, CHIFFRES mesurés sur de vrais jeux (saut, tailles, vitesses), règles des niveaux, pièges, "
        "liste de vérification. À lire AVANT de planifier un jeu.", {"genre": {"type": "string"}}, ["genre"]),
]

ARG_ALIASES = {
    "command": "commande", "cmd": "commande", "path": "chemin", "file": "chemin", "filename": "chemin",
    "fichier": "chemin", "content": "contenu", "text": "contenu", "old": "ancien", "old_str": "ancien",
    "new": "nouveau", "new_str": "nouveau", "query": "requete", "tool": "outil", "params": "parametres",
    "arguments": "parametres", "timeout": "delai_s", "summary": "resume", "handoff": "passation",
    "tasks": "taches", "tests_passed": "tests_reussis", "reason": "raison", "plan": "contenu", "profile": "profil",
}
FN_ALIASES = {
    "read_file": "lire_fichier", "write_file": "ecrire_fichier", "edit_file": "remplacer_dans_fichier",
    "replace_in_file": "remplacer_dans_fichier", "list": "lister", "list_dir": "lister",
    "list_directory": "lister", "run": "executer", "bash": "executer", "execute": "executer",
    "run_command": "executer", "update_plan": "mettre_a_jour_plan", "finish_step": "terminer_etape",
    "search_docs": "doc_chercher", "list_libraries": "doc_bibliotheques", "web_search": "recherche_web", "search_web": "recherche_web", "fetch_url": "lire_page_web",
    "read_url": "lire_page_web", "set_profile": "choisir_profil", "change_profile": "changer_profil",
    "request_replan": "demander_replanification", "replan": "demander_replanification",
    # 18/11/2026 : regroupement du plan, inspiration
    "regroup_plan": "regrouper_plan", "merge_steps": "regrouper_plan", "regrouper_etapes": "regrouper_plan",
    "regrouper": "regrouper_plan", "inspiration_search": "inspiration_chercher", "inspiration_details": "inspiration_detail",
    # 16/11/2026 : outils « écrire seulement la différence »
    "replace_lines": "remplacer_lignes", "edit_lines": "remplacer_lignes", "modifier_lignes": "remplacer_lignes",
    "update_handoff": "modifier_passation", "edit_handoff": "modifier_passation", "update_passation": "modifier_passation",
    "mettre_a_jour_passation": "modifier_passation", "edit_plan": "modifier_plan", "modify_plan": "modifier_plan",
    "patch_plan": "modifier_plan",
}


# ── Atelier Garmin (Connect IQ) : outils réservés aux projets qui contiennent un manifest.xml ──
GARMIN_DIR = Path.home() / "scripts/atelier_code"
GARMIN_METHODE = Path.home() / "scripts/entrainement/garmin/methode_garmin.md"
if str(GARMIN_DIR) not in sys.path:
    sys.path.insert(0, str(GARMIN_DIR))

# ── 17/11/2026 : Atelier pixel (outils pixel_*) : projets de jeu / sprites / pixel art, jamais les films ──
PIXEL_DIR = Path.home() / "scripts/atelier_pixel"
if str(PIXEL_DIR) not in sys.path:
    sys.path.append(str(PIXEL_DIR))      # en fin de chemin : ne masque aucun module de Pilote
try:
    import pilote_pixel as PX
    if os.environ.get("PILOTE_PIXEL", "1") == "0":   # 17/11/2026 : interrupteur (courses de comparaison sans l'atelier)
        PX = None
        log.info("atelier pixel désactivé (PILOTE_PIXEL=0)")
except Exception as _e:  # noqa: BLE001
    PX = None
    log.warning("atelier pixel indisponible : %s", _e)
if PX:
    FN_ALIASES.update(PX.ALIASES)
# ── 06/12/2026 : Atelier CAO (outils cao_*) : impression 3D, pièces cotées build123d + sculptures déléguées à l'IA 3D ──
CAO_DIR = Path.home() / "scripts/cao_mcp"
if str(CAO_DIR) not in sys.path:
    sys.path.append(str(CAO_DIR))
try:
    import pilote_cao as CAO
except Exception as _e:  # noqa: BLE001
    CAO = None
    log.warning("atelier CAO indisponible : %s", _e)
if CAO:
    FN_ALIASES.update(CAO.ALIASES)
try:   # 17/11/2026 : règle de capture des jeux / pages web (jeu_apercu)
    import jeu_web as JW
except Exception as _e:  # noqa: BLE001
    JW = None
    log.warning("aperçu des jeux web indisponible : %s", _e)
JEU_TOOLS = [
    _fn("jeu_apercu", "Ouvre index.html dans Chromium (1024×640), joue tes actions et te MONTRE les captures (+ erreurs JS, "
        "fichiers manquants). actions = liste JSON : {\"touche\":\"Enter\"}, {\"maintenir\":\"ArrowRight\",\"ms\":1200}, "
        "{\"attendre\":500}, {\"clic\":[x,y]}, {\"capture\":\"nom\"} (4 captures au plus ; sans capture : une à la fin). "
        # 19/11/2026 : touches simultanées, saut direct à un niveau, JavaScript (V12 : 25 min perdues faute de ces actions)
        "Aussi : {\"maintenir\":[\"ArrowRight\",\"Space\"],\"ms\":600} (plusieurs touches À LA FOIS), {\"niveau\":2} (lance "
        "directement le niveau n, 0 = premier, via window.__mesure.demarrer), {\"js\":\"expression\"} (évalue du JavaScript).",
        {"actions": {"type": "string", "description": "liste JSON d'actions, ex. [{\"touche\":\"Enter\"},{\"attendre\":800},{\"capture\":\"debut\"}]"}},
        ["actions"]),
]
JEU_RULES = """
- RÈGLE DE CAPTURE (admin, 17/11/2026) : un jeu ou une page web se VOIT, les tests ne suffisent pas. Dès qu'une étape touche
  l'affichage (index.html, CSS, rendu, sprites, fonds, caméra, HUD, écrans, boucle de jeu), lance `jeu_apercu` AVANT
  terminer_etape : démarre la partie, avance un peu, capture. REGARDE vraiment : héros visible et à la bonne taille face aux
  ennemis et aux tuiles (sprites de tailles cohérentes, mets à l'échelle si besoin), fond qui couvre tout l'écran, niveau
  posé au bon endroit, rien de noir ou de vide, textes lisibles. Corrige, puis refais UNE capture. terminer_etape est
  REFUSÉ si l'affichage a changé depuis ta dernière capture ou si elle montre une erreur JS / un fichier manquant.
- PREUVES (19/11/2026) : une capture prouve l'AFFICHAGE (pas d'erreur JS, héros, décor, HUD, écrans) — UNE capture propre
  par écran suffit. Un COMPORTEMENT (ennemi écrasé, pièce ramassée, bonus, mort, score) se prouve par un test node sur
  la logique pure, JAMAIS en cherchant à photographier l'instant ; n'ajoute aucun code de démonstration pour une capture.
  Pour montrer un autre niveau : action {"niveau": n} de jeu_apercu ; courir en sautant : {"maintenir": ["ArrowRight","Space"]}."""
# 18/11/2026 — jeux de PLATEFORME : mesure de jouabilité (admin : « le perso ne saute pas assez haut »)
try:
    import jeu_mesure as JM
except Exception as _e:  # noqa: BLE001
    JM = None
    log.warning("mesure des jeux de plateforme indisponible : %s", _e)
PLATEFORME_TOOLS = [
    _fn("jeu_mesurer", "JOUE le vrai jeu (clavier) et MESURE : hauteur et longueur du saut, saut variable, vitesse, taille "
        "du héros à l'écran, plein écran ; puis vérifie que CHAQUE niveau se finit avec une marge (sans saut « parfait ») "
        "et demande de vrais sauts. Exige le contrat window.__mesure. Verdict ✅/❌ chiffré.", {}, []),
]
PLATEFORME_TOOLS.append(next(t for t in INSPIRATION_TOOLS if t["function"]["name"] == "genre_fiche"))
PLATEFORME_RULES = """
- JEU DE PLATEFORME (admin, 18/11/2026) — contrat de MESURE obligatoire dans le jeu (src/main.js ou équivalent) :
    window.__mesure = { tuile: 16, vue: () => ({largeur, hauteur}) /* monde visible, px */, niveaux: 4,
      demarrer: (n) => {/* lance DIRECTEMENT le niveau n (0 = premier), en jeu, sans écran titre */},
      heros: () => ({x, y, largeur, hauteur, auSol}) /* px du monde, y vers le bas, coin haut-gauche */,
      grille: () => ({largeur, hauteur, solide: (cx, cy) => bool, traversable: (cx, cy) => bool /* plateformes
        traversables par dessous, facultatif */, danger: (cx, cy) => bool /* piques, facultatif */,
        depart: {cx, cy}, arrivee: {cx, cy}}) /* en tuiles */,
      touches: {saut: 'Space', droite: 'ArrowRight', gauche: 'ArrowLeft'} };
  `jeu_mesurer` joue le jeu avec ce contrat. Cibles : saut ≥ 3,5 tuiles (minimum 3), petit saut ≤ 70 % du grand
  (hauteur variable), saut en courant ≥ 4 tuiles, héros ≈ 1/10 à 1/16 de la hauteur visible, 16 à 30 tuiles visibles
  en largeur, jeu qui REMPLIT la fenêtre. Niveaux : obstacles ≤ 80 % du saut (jamais de saut « parfait »), au moins
  3 vrais sauts (montée ≥ 2 tuiles ou trou ≥ 2 tuiles) par niveau.
  RÈGLE : si la mesure échoue, corrige la PHYSIQUE (impulsion v0 = √(2·g·h), gravité, vitesse) ou l'affichage —
  ne rabote JAMAIS les niveaux pour faire passer la mesure. En FIN DE PARTIE, dès que le jeu expose window.__mesure
  (et dans tous les cas à la DERNIÈRE étape du projet), terminer_etape est REFUSÉ tant que le jeu n'est pas mesuré ✅.
  Un code inchangé depuis une mesure ✅ n'a pas à être re-mesuré (Pilote le sait) ; mesure quand le jeu est jouable avec
  ses vrais niveaux, pas avant (19/11/2026)."""
# 19/11/2026 (course V12 : plan en 4 parties pour 5 étapes, une étape « tout le gameplay » de 15 fonctionnalités, critère
# « capture d'un écrasement ») — ajouté à la mission PLAN / REPLAN d'un jeu.
JEU_PLAN_CONSIGNE = """
PLAN D'UN JEU (règles de l'admin, 19/11/2026) :
- ÉTAPES ÉQUILIBRÉES : pas d'étape fourre-tout. Une étape qui énumère plus de 6 fonctionnalités de jeu (ennemis, blocs, bonus, tir, vies, score, HUD…) se coupe en deux étapes de taille voisine ; l'étape « squelette » ne contient pas que des fichiers vides.
- PARTIES : 1 à 3 parties pour un plan de 6 étapes ou moins — jamais une partie par étape (chaque fin de partie déclenche la vérification complète et la mesure).
- CRITÈRES : un COMPORTEMENT (ennemi écrasé, pièce ramassée, bonus, mort, score, chrono) a pour critère un test node sur la logique pure ; `jeu_apercu` ne sert de critère que pour l'AFFICHAGE (le jeu se lance sans erreur JS, écran titre, niveau en jeu, HUD). N'écris JAMAIS « capture de tel événement ».
- MESURE : `jeu_mesurer` ✅ n'est un critère qu'à partir de l'étape où le jeu est jouable avec ses vrais niveaux (jamais à l'étape squelette), puis à la dernière étape.
- BEAUTÉ : l'étape qui écrit le rendu porte les critères visuels (fond avec décor en parallaxe — jamais un fond uni —, tuiles raccordées, sprites d'un seul pack à la même échelle, HUD lisible) : un jury jugera les captures à la dernière étape, autant réussir le rendu du premier coup.
- DERNIÈRE ÉTAPE : vérification complète et finitions seulement (aucune fonctionnalité nouvelle)."""
JEU_DERNIERE_ETAPE = """
DERNIÈRE ÉTAPE D'UN JEU (19/11/2026) — un jury jugera la BEAUTÉ des captures à terminer_etape. Ordre de travail :
1. D'ABORD le visuel : `jeu_apercu` (titre, en jeu, un autre niveau avec {"niveau": 1}). Corrige tout de suite ce qu'un joueur trouverait moche : fond uni ou sans décor (il faut un décor en parallaxe), tuiles mal raccordées, sprites de styles ou d'échelles différents, formes brutes, HUD illisible.
2. ENSUITE la vérification complète (toute la suite de tests, erreurs console).
3. À LA FIN, une fois le code figé : UNE mesure `jeu_mesurer`, puis la passation et terminer_etape. Ne retouche ni la physique ni les niveaux pour un défaut visuel."""
_RE_PLATEFORME = re.compile(r"jeux? (?:de |à )plates?-?formes?|platformer|platform game|jeu de plateau-?plateforme", re.I)


# 18/11/2026 — JEUX DE RÉFÉRENCE : code de vrais jeux open source par genre (serveur Inspiration :8024, lecture seule)
JEUX_REF_PAR_ETAPE = 6     # consultations par étape (hors plan) : comprendre une technique, pas explorer
_RE_JEU = re.compile(r"\bjeux?[ -]vid[ée]o|\bjeux? (?:de|d'|à) (?:plates?-?formes?|r[ôo]le|combat|course|tir|cartes|"
                     r"stratégie|strat[ée]gie|survie|gestion|aventure|réflexion|reflexion|puzzle|monstres?|arcade|rythme|sport)|"
                     r"\bvideo ?games?\b|\bgame\b|platformer|roguelike|\brpg\b|metroidvania|shoot.?em.?up|tower defense|"
                     r"\bjouable\b|\bniveaux?\b.{0,40}\b(?:ennemis?|boss)\b", re.I)
_RE_POKEMON = re.compile(r"pok[ée]mon", re.I)
JEUX_REF_TOOLS = [
    _fn("jeux_reference_chercher", "Cherche dans le CODE de vrais jeux open source (par genre : plateforme, collecte-monstres…) "
        "COMMENT ils font une chose précise (« coyote », « jump buffer », « camera deadzone », « patrol », « catch rate »). "
        "Mots-clés EN ANGLAIS (noms de variables). Extraits avec jeu, licence, fichier:ligne. COMPRENDRE, PAS RECOPIER.",
        {"recherche": {"type": "string"}, "genre": {"type": "string", "description": "plateforme, collecte-monstres… (facultatif)"},
         "nombre": {"type": "integer"}}, ["recherche"]),
    _fn("jeux_reference_lire", "Lit un fichier d'un jeu de référence trouvé par jeux_reference_chercher (jeu = « proprio/nom », "
        "fichier = chemin affiché, 300 lignes max). Comprendre, pas recopier.",
        {"jeu": {"type": "string"}, "fichier": {"type": "string"}, "debut": {"type": "integer"},
         "nb_lignes": {"type": "integer"}}, ["jeu", "fichier"]),
    _fn("jeux_reference_liste", "Liste les jeux de référence d'un genre (les plus étoilés d'abord, langage, licence, description).",
        {"genre": {"type": "string"}, "recherche": {"type": "string"}}, ["genre"]),
]
JEUX_REF_RULES = """
- JEUX DE RÉFÉRENCE (admin, 18/11/2026) : `genre_fiche(genre)` donne les règles et CHIFFRES du genre (à lire au plan).
  `jeux_reference_chercher` / `_lire` / `_liste` montrent comment de VRAIS jeux font une chose précise (coyote, caméra,
  IA d'ennemi…) : 6 consultations par étape au plus, ciblées. COMPRENDRE, PAS RECOPIER : reprends l'idée et les chiffres,
  écris ton propre code (licences GPL). Pokémon : seulement si l'objectif le demande."""


_S = {"type": "string"}
GARMIN_TOOLS = [
    _fn("garmin_verifier", "Pièges connus + VRAIE compilation monkeyc du projet. Erreurs avec fichier:ligne et conseils. À relancer après chaque modification jusqu'à ✅.",
        {"appareil": {"type": "string", "description": "id de montre (vide = première du manifeste)"}}),
    _fn("garmin_tests", "Compile et lance les tests (:test) de source/*.mc dans le simulateur (Float 32 bits réel). C'est LA commande de tests d'un projet Garmin.",
        {"appareil": _S}),
    _fn("garmin_simuler", "Compile et lance l'appli dans le simulateur de montre : capture d'écran décrite + console.", {"appareil": _S}),
    _fn("garmin_action", "Agit dans le simulateur : action = bouton (cible enter/esc/up/down/menu…), maintenir, toucher (x,y), balayer "
        "(haut/bas/gauche/droite), gps (« lat,lon », « lat,lon;lat,lon;… », « simulation », « stop »), attendre (secondes), capture. "
        "repeter = N répète la même action N fois d'un coup (ex. 6 × bouton down pour descendre dans une liste) : un seul tour, "
        "seul le dernier écran est décrit. Ne pas répéter un toucher dont tu veux vérifier chaque effet.",
        {"action": _S, "cible": _S, "x": {"type": "integer"}, "y": {"type": "integer"}, "secondes": {"type": "number"}, "question": _S,
         "repeter": {"type": "integer"}}, ["action"]),
    _fn("garmin_appareils", "Montres installées (écran, tactile, boutons).", {"recherche": _S}),
    _fn("garmin_doc", "Documentation Connect IQ hors-ligne (API, langage, exemples officiels).", {"recherche": _S, "page": _S}),
    _fn("garmin_pieges", "Carnet COMPLET des pièges Monkey C déjà rencontrés (un seul appel suffit).", {}),
    _fn("garmin_noter_piege", "Note une règle apprise (motif_code = regex détectée automatiquement ensuite).",
        {"titre": _S, "mauvais": _S, "correct": _S, "motif_code": _S, "motif_erreur": _S}, ["titre", "mauvais", "correct"]),
    _fn("garmin_maquette", "PHASE DESIGN : fait dessiner par l'outil Design (Open CoDesign) la maquette de TOUS les écrans de l'appli "
        "à la taille exacte de la montre, rendus en PNG dans design/. Long (10 à 60 min) : un seul appel par étape de design. "
        "demande = description complète de l'appli, de chaque écran et de l'ambiance voulue.",
        {"demande": _S}, ["demande"]),
    _fn("garmin_critique", "Second regard : un AUTRE modèle de vision (Gemma 4) juge les dernières captures du simulateur "
        "(et les compare à la maquette design/ si elle existe). Utile avant terminer_etape sur une étape d'interface.",
        {"contexte": {"type": "string", "description": "ce que les écrans sont censés montrer"}}),
    _fn("garmin_icone", "Crée la VRAIE icône de lancement (liste d'applis de la montre) à la taille exigée : svg = dessin SVG "
        "complet que tu écris (motif simple et GROS, 2-3 couleurs du THÈME de l'appli, fond transparent ou rond). "
        "Renvoie la description par la vision : redessine si illisible ou hors thème.",
        {"svg": _S}, ["svg"]),
]
GARMIN_RULES = """
PROJET GARMIN (Connect IQ / Monkey C) — tu as l'atelier Garmin hors-ligne (outils garmin_*) :
- Les tests se lancent avec `garmin_tests` (PAS avec executer) et la compilation avec `garmin_verifier`. Ils comptent comme exécution des tests.
- Une étape d'interface n'est prouvée que par `garmin_simuler` + `garmin_action` et la lecture de « CE QUE MONTRE L'ÉCRAN ».
- Ne réécris jamais manifest.xml / monkey.jungle sans raison ; consulte `garmin_doc` pour toute API dont tu n'es pas sûr.
- CONTRÔLE VISUEL AUTOMATIQUE : chaque garmin_simuler / garmin_action renvoie un « 📐 CONTRÔLE DE MISE EN PAGE » MESURÉ
  (boîte réelle de chaque texte dessiné : chevauchements, texte coupé par le bord rond). terminer_etape est REFUSÉ tant
  qu'un écran vu pendant l'étape a un défaut, ou si tu as modifié l'affichage sans le revoir au simulateur ; un second
  modèle de vision (Gemma 4) juge aussi les écrans modifiés. « La valeur est juste » ne suffit JAMAIS : l'écran doit être PROPRE.
  Règles de mise en page : écart entre deux lignes ≥ dc.getFontHeight(police) ; sur écran rond, largeur utile à la
  hauteur y = 2·√(r²−(y−r)²) ; rien dans les 40 px du haut et du bas sauf centré et court.
- DESIGN : si design/ contient une maquette (PNG + DESIGN.md), l'affichage DOIT la reproduire (couleurs, polices,
  positions, hiérarchie) ; le second regard compare tes captures à la maquette.
- PLANIFICATION d'une appli qui a des écrans : la Partie 1 est TOUJOURS « Design » : (a) garmin_maquette avec une demande
  complète (tous les écrans, l'ambiance) ; (b) écrire design/DESIGN.md (pour chaque écran : éléments, police FONT_*,
  couleur hex, position, hauteur de ligne) en regardant les PNG ; (c) garmin_icone : l'icône de l'appli dans le même
  thème (jamais l'icône vide du modèle). Les étapes d'interface suivantes citent l'écran de la maquette qu'elles reproduisent.
- ÉCRAN TACTILE (garmin_appareils dit « tactile ») : chaque élément touchable doit réagir au TOUCHER, pas seulement aux
  boutons. Pendant onUpdate, enregistre la zone [x, y, l, h, index] de chaque ligne/touche ; onTap(evt) agit sur la zone
  touchée. Un toucher arrive D'ABORD dans onSelect : onSelect ne doit agir que si onKeyPressed a vu KEY_ENTER, sinon
  renvoyer false (→ onTap). TEST OBLIGATOIRE après ta dernière modification : garmin_action("toucher", x, y) sur un
  élément qui N'EST PAS en surbrillance, jusqu'à « 🖐 TEST TACTILE VALIDÉ » (sinon l'installation sur la montre est refusée).
"""


# ── Atelier TÉLÉPHONE (Android : Samsung Galaxy S24) : appli web installable + APK, projets avec status["telephone"] ──
TEL_METHODE = Path.home() / "scripts/entrainement/telephone/methode_telephone.md"
TEL_TOOLS = [
    _fn("tel_apercu", "Ouvre app/index.html dans Chromium à la taille EXACTE du téléphone (S24 Ultra 384×832, tactile), joue un "
        "parcours et renvoie pour chaque capture : texte visible, éléments touchables (avec leur centre), CONTRÔLE MESURÉ de mise en "
        "page (chevauchements, texte coupé, débordement), erreurs JS, et une description par la vision du dernier écran. "
        "parcours = liste JSON d'actions jouées dans l'ordre : {\"toucher\":\"texte visible\" ou \"#selecteur\"}, {\"x\":120,\"y\":400}, "
        "{\"saisir\":\"#champ\",\"texte\":\"12\"}, {\"retour\":true} (geste RETOUR Android), {\"capture\":\"nom\"}, {\"attendre\":500}, "
        "{\"defiler\":600}, {\"glisser\":[x1,y1,x2,y2]}, {\"recharger\":true}, {\"hors_ligne\":true}, {\"evaluer\":\"expression JS\"}. "
        "Sans capture dans le parcours, une capture est prise à la fin. appareil = s24ultra (défaut) ou s24 (360×780).",
        {"parcours": _S, "appareil": _S}),
    _fn("tel_verifier", "Contrôle BLOQUANT de l'appli : installable (manifest, icônes 192/512), service worker, retour Android, aucune "
        "ressource externe, syntaxe JS, pas d'eval, + lance TOUS les tests (node --test). À relancer jusqu'à ✅. Compte comme exécution des tests.", {}),
    _fn("tel_maquette", "PHASE DESIGN : fait dessiner par l'outil Design (équivalent de Claude Design) la maquette de TOUS les écrans à la "
        "taille du S24 Ultra, rendus en PNG dans design/ + design/maquette.html dont le CSS est réutilisable. Long (10 à 40 min) : "
        "un seul appel par étape. demande = description complète de l'appli, de chaque écran et de l'ambiance.", {"demande": _S}, ["demande"]),
    _fn("tel_icone", "Crée les icônes de l'appli (192, 512, maskable) dans app/icons/ depuis un SVG complet que tu écris "
        "(viewBox 0 0 512 512, motif simple et gros, couleurs du thème ; data-fond=\"#hex\" sur <svg> pour le fond de la version maskable).",
        {"svg": _S}, ["svg"]),
    _fn("tel_critique", "Second regard : Gemma 4 juge les dernières captures de tel_apercu (et les compare à la maquette design/).",
        {"contexte": _S}),
    _fn("tel_apk", "Fabrique l'APK Android signé (dist/<Nom>.apk) qui embarque app/ dans une WebView plein écran (retour Android → "
        "window.retourAndroid()). Refusé tant que tel_verifier n'est pas ✅.", {"nom": _S}),
    _fn("tel_envoyer", "LIVRAISON : envoie le dernier APK de dist/ sur le téléphone de l'utilisateur par notification ntfy, avec un "
        "bouton « Télécharger » (lien privé Tailscale, 48 h). message = quelques lignes pour l'utilisateur (ce que fait l'appli, "
        "comment l'installer). Le résultat dit si le lien a été vérifié.", {"message": _S}),
]
TEL_RULES = """
PROJET TÉLÉPHONE ANDROID (Samsung Galaxy S24 / S24 Ultra) — appli web installable (PWA) + APK, outils tel_* :
- L'appli est dans app/ : index.html, CSS, js/*.js en MODULES ES, manifest.webmanifest, sw.js, icons/. AUCUNE ressource externe
  (pas de CDN, pas de Google Fonts) : tout doit marcher hors ligne. Pas d'eval / new Function.
- Logique pure (calculs, formats, unités, historique) dans des modules SANS accès au DOM, testés par `node --test tests/*.test.mjs`
  (tests/*.test.mjs importent ../app/js/xxx.js). tel_verifier lance ces tests et compte comme exécution des tests.
- Une étape d'interface n'est prouvée que par tel_apercu (parcours tactile réel + capture). terminer_etape est REFUSÉ si tu as modifié
  app/ (html/css/js) sans tel_apercu ensuite, si le CONTRÔLE MESURÉ a trouvé un défaut, s'il y a une erreur JS, ou si tel_verifier ❌.
- RETOUR ANDROID : window.retourAndroid() est appelée par le geste/bouton retour. Elle revient à l'écran précédent et renvoie true ;
  à l'ACCUEIL elle renvoie false (l'appli se ferme). Le retour n'est JAMAIS une validation. Vérifie-le dans tel_apercu avec {"retour":true}.
- TACTILE : chaque élément est un vrai <button> (ou role=button) de 48 px de haut minimum ; un toucher agit sur l'élément touché,
  jamais sur « l'élément sélectionné ». Pas de survol (hover) nécessaire. Le clavier système ne doit pas cacher le champ actif.
- MISE EN PAGE : largeur 360 à 384 px, rien ne déborde en largeur, aucun texte tronqué (« … » interdit sur un libellé), unités et
  préfixes SI lisibles (écrire « mΩ », « MΩ », « µF » : jamais « mohm »). Zone tactile principale dans la moitié basse (pouce).
- DESIGN : si design/ contient une maquette, l'appli DOIT la reproduire (reprends le CSS de design/maquette.html : variables, composants).
  design/CHARTE.md (charte partagée livrée par l'outil Design) est la source de vérité : couleurs et polices UNIQUEMENT de la charte.
- IMAGES : chaque image de l'appli < 100 Ko (WebP ou PNG optimisé à la taille d'affichage). Logo et icône SANS texte dessiné : le
  nom de l'appli s'écrit en code (HTML/CSS).
- service worker : enregistré dans un try/catch (dans l'APK il n'est pas disponible : l'appli doit marcher sans).
- Stockage : localStorage (historique, profils), lu au démarrage, avec valeurs par défaut si vide ou illisible.
"""


# ── FILMS D'ANIMATION 3D (moteur Plateau, ~/scripts/animation — 14/11/2026) : projets avec status["animation"] ──
# Qwen écrit des fiches JSON (film/…) ; le moteur construit, anime, cadre, rend ; Qwen VOIT les rendus (images injectées).
# Étapes mécaniques faites par Pilote sans Qwen : « VALIDATION : … » (humaine, ntfy), « RENDU : <ep> », « MONTAGE : <ep> ».
ANIM_DIR = Path.home() / "scripts/animation"
ANIM_METHODE = ANIM_DIR / "methode_animation.md"
ANIM_CARNET = ANIM_DIR / "carnet.md"
JETONS_IMAGE = 1500            # coût estimé d'une image injectée (≤ 1280 px) dans le contexte de Qwen
INJECTIONS_GARDEES = 2         # seules les 2 dernières injections d'images restent entières (contrat §13.2)
MAX_IMAGES_TOUR = 6
PLAFOND_ARCHITECTE = int(os.environ.get("PILOTE_PLAFOND_ARCHITECTE", 6000))   # réflexion par réponse de l'architecte
STATUTS_ATTENTE = ("attente_validation", "attente_rendu")
FICHIERS_PILOTE_ANIM = ("film/verrous.json", "film/validations.json")
ANIM_TOOLS = [
    _fn("anim_catalogue", "Catalogue des briques du moteur 3D (formes, matériaux, expressions, squelettes, actions, mobilier, "
        "accessoires, décors, cadrages, mouvements de caméra, éclairages, sons, transitions) avec paramètres et défauts. "
        "Sans catégorie : la liste des catégories. Consulte-le AVANT d'écrire une fiche : un nom hors catalogue est une erreur.",
        {"categorie": _S, "recherche": {"type": "string", "description": "mot à chercher (ex. « saut », « sapin »)"}}),
    _fn("anim_etat", "Vue d'ensemble du film : actifs (construit / à jour / verrouillé), voix et musique, épisodes et plans "
        "(analyse / aperçu / rendu final à jour ?), file de rendu, validations de l'utilisateur.", {}),
    _fn("anim_verifier", "Contrôle complet et déterministe : fiches (formats), continuité entre plans (positions, objets tenus, "
        "heure, décor), grammaire du cinéma (180°, 30°, sens de l'écran, durées), cadrage mesuré. Les ERREURS sont bloquantes. "
        "Sans episode : tout le film.", {"episode": {"type": "string", "description": "ex. ep01 (facultatif)"}}),
    _fn("anim_construire", "Construit en 3D l'actif décrit par sa fiche (film/personnages|decors|accessoires/<id>.json) et te "
        "MONTRE sa fiche image (personnage : vues + expressions, avec la référence ; décor : plan annoté + vues). Obligatoire "
        "après chaque modification d'une fiche d'actif. Réutilise le cache si la fiche n'a pas changé.",
        {"type": {"type": "string", "enum": ["personnage", "decor", "accessoire", "modele"]}, "id": _S,
         "force": {"type": "boolean", "description": "reconstruire même si le cache est à jour (rarement utile)"}}, ["type", "id"]),
    _fn("anim_regarder", "Te MONTRE une image du projet (PNG/JPG), la planche d'une vidéo (MP4) ou une image précise de la vidéo "
        "(temps_s), ou la forme d'onde d'un son. Chemin relatif au projet (ex. film/references/x.png, rendus/…).",
        {"chemin": _S, "temps_s": {"type": "number", "description": "pour une vidéo : l'instant à montrer, en secondes"}}, ["chemin"]),
    _fn("anim_analyser_plan", "Analyse un plan SANS le rendre (rapide) : minutage réel de chaque action, état de fin (positions, "
        "caps, objets tenus = départ du plan suivant), caméra, mesures (visibilité, coupe, masquage, taille à l'écran, sens) "
        "et problèmes (collisions, caméra dans un mur…).", {"episode": _S, "plan": _S}, ["episode", "plan"]),
    _fn("anim_apercu_plan", "Rend l'APERÇU d'un plan (basse résolution, de quelques dizaines de secondes à quelques minutes) et te "
        "MONTRE sa planche (images clés dans l'ordre) + les problèmes mesurés. Obligatoire après chaque modification d'un plan "
        "(ou d'un plan qui le précède) : regarde la planche et corrige ce qui ne va pas.",
        {"episode": _S, "plan": _S, "force": {"type": "boolean"}}, ["episode", "plan"]),
    _fn("anim_apercu_episode", "Animatique de l'épisode : aperçus de tous les plans (réutilisés s'ils sont à jour) montés avec "
        "cartons et son provisoire ; te MONTRE la planche de l'épisode + le rapport complet (continuité, grammaire, cadrage). "
        "Long (plusieurs minutes).", {"episode": _S}, ["episode"]),
    _fn("anim_voix", "Voix d'un personnage (film/son/identite.json) : action=construire (banque de vocalises : « Oh », « Ohhh », "
        "« Waaah », rires, bips — jamais de mots), lister (clips disponibles et durées), demo (forme d'onde de la démo).",
        {"voix": _S, "action": {"type": "string", "enum": ["construire", "lister", "demo"]}}, ["voix"]),
    _fn("anim_musique", "Compose un thème musical de film/son/identite.json (ACE-Step, LONG : plusieurs minutes). Un seul appel "
        "par thème ; réutilisé tant que sa description ne change pas.", {"theme": _S}, ["theme"]),
    _fn("anim_generer_image", "Génère l'IMAGE DE RÉFÉRENCE d'un modèle 3D (IA, ~1 min) : film/references/<id>.png, que tu vois ensuite. "
        "prompt_anglais décrit UN sujet en anglais (le moteur ajoute : vue complète, fond clair uni, sans ombre portée). "
        "Prérequis de anim_modele_3d.", {"id": _S, "prompt_anglais": _S, "graine": {"type": "integer", "description": "0 = au hasard"}},
        ["id", "prompt_anglais"]),
    _fn("anim_modele_3d", "Génère par IA le modèle 3D (film/modeles/<id>/source.glb) de la fiche film/modeles/<id>.json à partir de son "
        "image de référence (LONG : plusieurs minutes, Qwen est mis en pause puis relancé). Pour un objet ou un humain trop détaillé "
        "pour les formes du catalogue ; un humain est une statue (pas d'articulations). Ensuite : "
        "anim_construire(modele, <id>) puis regarde la planche.", {"id": _S}, ["id"]),
    _fn("anim_noter_lecon", "Ajoute une leçon au carnet des films (relu à CHAQUE étape de tous les films) : un piège rencontré et "
        "la règle qui l'évite, avec un exemple concret.", {"titre": _S, "regle": _S}, ["titre", "regle"]),
]
ANIM_NOMS = {t["function"]["name"] for t in ANIM_TOOLS}
# outils qui lancent Blender (construction, analyse, aperçu, animatique) ou un modèle lourd (voix, musique)
ANIM_BLENDER = ("anim_construire", "anim_analyser_plan", "anim_apercu_plan", "anim_apercu_episode", "anim_voix", "anim_musique")
ANIM_VERIFIANTS = ("anim_verifier", "anim_analyser_plan", "anim_apercu_plan", "anim_apercu_episode", "anim_construire")
LIBELLES_ANIM = {"anim_catalogue": "consulte le catalogue", "anim_etat": "fait le point du film", "anim_verifier": "vérifie",
                 "anim_construire": "construit", "anim_regarder": "regarde", "anim_analyser_plan": "analyse le plan",
                 "anim_apercu_plan": "rend l'aperçu de", "anim_apercu_episode": "monte l'animatique de",
                 "anim_voix": "travaille la voix", "anim_musique": "compose", "anim_noter_lecon": "note une leçon",
                 "anim_generer_image": "génère l'image de", "anim_modele_3d": "génère le modèle 3D de"}
ANIM_ALIASES = {"ep": "episode", "episode_id": "episode", "épisode": "episode", "p": "plan", "plan_id": "plan", "shot": "plan",
                "category": "categorie", "catégorie": "categorie", "search": "recherche", "query": "recherche",
                "requete": "recherche", "path": "chemin", "file": "chemin", "fichier": "chemin", "image": "chemin",
                "video": "chemin", "time": "temps_s", "t": "temps_s", "temps": "temps_s", "title": "titre", "rule": "regle",
                "règle": "regle", "lecon": "regle", "voice": "voix", "theme_id": "theme", "thème": "theme", "kind": "type",
                "asset_type": "type", "type_actif": "type", "identifiant": "id", "nom": "id", "name": "id"}

# Textes de REPLI (les vrais sont dans ~/scripts/animation/pilote/textes.py, relu à chaque étape).
_ANIM_RULES_REPLI = """
PROJET FILM D'ANIMATION 3D (moteur Plateau, Blender) — outils anim_* :
- Ici, « le code » = les FICHES JSON de film/ (projet.json, personnages/, decors/, accessoires/, son/identite.json,
  episodes/<ep>/episode.json, episodes/<ep>/plans/<p>.json). Le moteur construit, anime, éclaire, cadre et rend : tu ne
  codes rien, tu écris des fiches au format exact (anim_catalogue pour les noms permis).
- « Les tests » = anim_verifier (formats, continuité, grammaire, cadrage), anim_analyser_plan, anim_construire et
  anim_apercu_plan (images MONTRÉES). Pas de pytest ni d'executer pour ça.
- RÈGLE D'OR : chaque plan est COHÉRENT avec le précédent : même personnage (actif verrouillé), décor respecté à la lettre,
  chronologie logique. Un plan « suite » ne redonne JAMAIS de positions : le moteur reprend l'état de fin du précédent.
- Tu VOIS les images : après chaque modification, regarde la planche montrée et critique-la sans complaisance (personnage
  identique ? décor ? action lisible ? cadrage ?). Un défaut vu se corrige avant terminer_etape.
- terminer_etape est REFUSÉ si : une fiche modifiée ne passe pas le contrôle ; un actif modifié n'a pas été reconstruit
  (anim_construire) ; un plan modifié (ou dont le départ a changé) n'a pas d'aperçu à jour, sans erreur, MONTRÉ après la
  modification ; un episode.json modifié a des erreurs anim_verifier.
- Aucune parole : les personnages s'expriment par vocalises (« Oh », « Ohhh », « Waaah », rires, bips) et par leur visage.
- film/verrous.json et film/validations.json sont gérés par Pilote (validations de l'utilisateur) : n'y touche jamais.
- Les étapes « VALIDATION : … », « RENDU : … » et « MONTAGE : … » sont faites par Pilote lui-même, pas par toi.
- Une leçon utile pour les prochains films → anim_noter_lecon.
"""
_GABARIT_PLAN_REPLI = """## Partie 1 — Fondations
- [ ] E1001 — Fiche du personnage principal : anim_construire montre une fiche fidèle à la référence
- [ ] E1002 — VALIDATION : personnage <id>
- [ ] E1003 — Fiche du décor principal : plan annoté et vues propres
- [ ] E1004 — VALIDATION : decor <id>
- [ ] E1005 — Fiches des accessoires : fiches propres
- [ ] E1006 — VALIDATION : accessoires
- [ ] E1007 — Banque de vocalises : anim_voix construire
- [ ] E1008 — VALIDATION : voix <id>
- [ ] E1009 — Thème musical : anim_musique
- [ ] E1010 — VALIDATION : musique <theme>
## Partie 2 — Épisode 1 « … » (puis une partie par épisode)
- [ ] E2000 — Détailler la partie 2 : étapes de l'épisode ep01"""
_ARCHITECTE_MISSION_REPLI = """MISSION : tu es l'ARCHITECTE du film (réflexion maximale). Ne lance aucun rendu long.
1. Lis l'objectif, REGARDE les références (anim_regarder sur film/references/…), consulte anim_catalogue.
2. Écris film/projet.json, film/BIBLE.md (univers, personnages et caractère, lieux et leur plan, règles de continuité, ton,
   gags récurrents, liste des épisodes avec synopsis) et film/son/identite.json (voix sans paroles, thème, ambiances).
3. Écris le plan avec mettre_a_jour_plan selon ce gabarit (une partie par épisode, détaillée plus tard) :
{gabarit}
{format}
Puis terminer_etape (tests_reussis=true) avec une passation qui résume la bible et tes décisions."""
_DETAIL_EPISODE_MISSION_REPLI = """MISSION : étape {sid} — {title}
Tu es l'ARCHITECTE. Ne rends rien. Remplace la ligne {sid} du plan (modifier_plan, action « remplacer ») par les étapes de
l'épisode, numérotées à partir de {prefix}001, dans cet ordre : scénario + découpage (episode.json + découpage plan par
plan dans la BIBLE) → « REVUE D'ARCHITECTE : scénario de <ep> » → mise en scène par lots de 2 à 3 plans (une étape par lot :
fiches + aperçus regardés) → animatique (anim_apercu_episode sans erreur) → « REVUE D'ARCHITECTE : animatique de <ep> » →
« RENDU : <ep> » → « MONTAGE : <ep> » → « REVUE D'ARCHITECTE : épisode <ep> final » → « VALIDATION : episode <ep> ».
{format}
Puis terminer_etape (tests_reussis=true)."""
_REVUE_ARCHITECTE_MISSION_REPLI = """MISSION : étape {sid} — {title}
Tu es l'ARCHITECTE du film (réflexion maximale) : tu relis et tu juges, tu ne fabriques pas.
Relis film/BIBLE.md et le plan, lance anim_etat et anim_verifier, REGARDE les planches (anim_regarder). Juge sans
complaisance : cohérence de chaque plan avec le précédent (personnage identique, décor respecté, objets, heure), chronologie
logique, lisibilité de l'histoire, rythme, émotion (le personnage est-il attachant, expressif, drôle ?).
- Tout est bon : terminer_etape (tests_reussis=true) avec ton verdict motivé.
- Sinon : avec modifier_plan (action « inserer_apres »), ajoute juste après {sid} des étapes de correction PRÉCISES ({sid}1, {sid}2… : quel plan,
  quel défaut, quelle correction attendue) puis une nouvelle « REVUE D'ARCHITECTE : vérifier les corrections », et
  terminer_etape (tests_reussis=true) en résumant les défauts trouvés."""
_ANIM_STEP_MISSION_REPLI = """MISSION : réalise UNIQUEMENT l'étape {sid} — {title}
Écris ou corrige les fiches JSON concernées (format exact : anim_catalogue et les exemples de la méthode), puis prouve le
résultat avec les outils : anim_construire pour un actif, anim_analyser_plan puis anim_apercu_plan pour un plan,
anim_verifier pour un épisode. REGARDE chaque image montrée et corrige jusqu'à ce qu'elle soit irréprochable (cohérence
avec le plan précédent d'abord). Quand tout est propre, mets la passation à jour avec modifier_passation (fiches écrites,
décisions de mise en scène, état de fin du dernier plan, pièges rencontrés : sections concernées seulement), puis appelle
terminer_etape (tests_reussis=true) avec un résumé.
Tu peux affiner le plan avec modifier_plan (découper une étape trop grosse) sans jamais décocher une étape terminée."""


def _animation(name: str) -> bool:
    return bool(load_status(name).get("animation"))


def _plateau_outils(recharger: bool = False):
    """plateau.outils (paquet ~/scripts/animation/plateau). recharger=True (début d'étape) relit TOUS les modules plateau.*
    déjà chargés : une correction du moteur sert dès l'étape suivante, sans relancer pilote-runner."""
    import importlib  # noqa: PLC0415
    if str(ANIM_DIR) not in sys.path:
        sys.path.append(str(ANIM_DIR))
    if recharger:
        for nom in sorted((n for n in list(sys.modules) if n == "plateau" or n.startswith("plateau.")), key=len):
            mod = sys.modules.get(nom)
            fichier = getattr(mod, "__file__", None) or ""
            if not fichier.startswith(str(ANIM_DIR) + "/"):
                continue        # seulement les vrais modules du moteur (jamais un module de remplacement)
            try:
                importlib.reload(mod)
            except Exception as e:  # noqa: BLE001
                log.warning("rechargement de %s impossible : %s", nom, e)
    return importlib.import_module("plateau.outils")


def _anim_textes():
    """~/scripts/animation/pilote/textes.py (règles et missions des films), relu à chaque étape ; None si absent/cassé."""
    import importlib.util  # noqa: PLC0415
    chemin = ANIM_DIR / "pilote" / "textes.py"
    if not chemin.exists():
        return None
    try:
        spec = importlib.util.spec_from_file_location("plateau_textes_pilote", chemin)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    except Exception as e:  # noqa: BLE001
        log.warning("textes des films illisibles (%s) : textes de repli", e)
        return None


def _anim_texte(nom: str) -> str:
    v = getattr(_anim_textes(), nom, None)
    return v if isinstance(v, str) and v.strip() else globals()[f"_{nom}_REPLI"]


def _anim_complement(nom: str, repli: str) -> str:
    """Texte facultatif de textes.py (ETAPE_ANIM_MISSION, COMPLEMENT_…), sinon le repli donné."""
    v = getattr(_anim_textes(), nom, None)
    return v if isinstance(v, str) and v.strip() else repli


def _anim_formater(texte: str, **valeurs) -> str:
    """str.format si le texte est écrit pour (accolades doublées), sinon remplace seulement les {nom} connus : les
    exemples JSON de la méthode gardent leurs accolades."""
    try:
        return texte.format(**valeurs)
    except (KeyError, ValueError, IndexError, AttributeError):
        return re.sub(r"\{(\w+)\}", lambda m: str(valeurs[m[1]]) if m[1] in valeurs else m[0], texte)


def _anim_regles() -> str:
    morceaux = [SYSTEM_RULES_FILM, _anim_texte("ANIM_RULES")]     # films : règles d'avant le 18/11/2026
    if ANIM_METHODE.exists():
        morceaux.append("# MÉTHODE DES FILMS D'ANIMATION (à appliquer à chaque étape)\n" + ANIM_METHODE.read_text(encoding="utf-8"))
    if ANIM_CARNET.exists():
        carnet = ANIM_CARNET.read_text(encoding="utf-8")
        if len(carnet) > 14_000:
            carnet = "[… leçons plus anciennes omises …]\n" + carnet[-14_000:]
        morceaux.append("# CARNET DES LEÇONS (pièges déjà rencontrés sur les films)\n" + carnet)
    return "\n\n".join(morceaux)


def _anim_est_revue(titre: str) -> bool:
    """« REVUE D'ARCHITECTE : … » (aussi « Revue de l'architecte », gras/backticks tolérés)."""
    import unicodedata  # noqa: PLC0415
    t = unicodedata.normalize("NFKD", titre or "").encode("ascii", "ignore").decode().lower()
    return bool(re.match(r"^\W*revue\s+d(?:e\s+l)?\W*architecte\b", t))


def _anim_args(args) -> dict:
    if not isinstance(args, dict):
        return {}
    out = {}
    for k, v in args.items():
        out.setdefault(ANIM_ALIASES.get(k, k), v)
    return out


def _anim_tool(name: str, fn: str, args: dict, ctx: dict) -> str:
    if fn not in ANIM_NOMS:
        return f"Outil inconnu : {fn}"
    f = getattr(_plateau_outils(), fn)
    if fn in ANIM_VERIFIANTS:
        ctx["last_exec"] = ctx["seq"]
        ctx["lectures_suite"] = 0          # une vérification du moteur vaut un lancement de tests (guide de décision)
    if fn in ANIM_BLENDER:
        with _temoin(name, fn):        # I4 : Blender (ou le modèle de musique) tourne → le worker de rendu reste gelé
            res = f(project_dir(name), args, ctx)
    else:
        res = f(project_dir(name), args, ctx)
    texte = str(res.get("texte", "")) if isinstance(res, dict) else str(res)
    images = [str(x) for x in (res.get("images") or [])][:4] if isinstance(res, dict) else []
    if images:
        ctx.setdefault("images_tour", []).append({"outil": fn, "images": images})
        ctx["anim_derniere_image"], ctx["anim_derniere_image_t"] = images[0], time.time()
        texte += ("\n\n🖼️ " + ("1 image jointe" if len(images) == 1 else f"{len(images)} images jointes") +
                  " juste après les résultats de ce tour : " + ", ".join(Path(x).name for x in images))
    return _clip(texte)


def _texte_contenu(contenu) -> str:
    """Contenu d'un message (texte, ou liste de parties texte/image) → texte seul."""
    if isinstance(contenu, str) or contenu is None:
        return contenu or ""
    morceaux = []
    for p in contenu:
        if isinstance(p, dict) and p.get("type") == "text":
            morceaux.append(p.get("text", ""))
        elif isinstance(p, dict) and p.get("type") == "image_url":
            morceaux.append("[image]")
    return "\n".join(morceaux)


def _parties_images(chemins: list[str]) -> tuple[list[dict], list[str]]:
    """(parties image_url data-URI, légendes) ; une image illisible est signalée, jamais bloquante."""
    parties, legendes = [], []
    for c in chemins:
        try:
            uri = _plateau_outils().data_uri(c)
        except Exception as e:  # noqa: BLE001
            legendes.append(f"(image illisible : {Path(c).name} — {e})")
            continue
        parties.append({"type": "image_url", "image_url": {"url": uri}})
        legendes.append(f"{len(parties)}. {Path(c).name}")
    return parties, legendes


def _outil_revoir(ctx: dict) -> str:
    """17/11/2026 (atelier pixel) : l'outil qui permet de revoir une image retirée — pixel_voir hors film."""
    return "pixel_voir" if ctx.get("pixel") else "anim_regarder"


# 19/11/2026 — hors films : on ne retire les vieilles images que par lots. 6 puis 12 (audit du 19/11) : un retrait
# réécrit un vieux message, donc Halogen relit TOUTE la conversation (30 à 50 s à 60-90 k jetons), alors que garder une
# capture ne coûte rien (640 jetons servis par le cache ; l'écriture ne ralentit pas avec le contexte : 72-75 jetons/s
# de 10 k à 100 k). Sur 6 courses : 145 retraits à l'ancienne, 25 par lots de 6, 10 par lots de 12.
INJECTIONS_LOT_JEU = int(os.environ.get("PILOTE_LOT_IMAGES_JEU", "12"))


def _retirer_vieilles_images(ctx: dict) -> None:
    inj = ctx.setdefault("injections", [])
    # 19/11/2026 (V12, base vitesse.db) : retirer une vieille image RÉÉCRIT un message ancien, donc Halogen relit tout ce
    # qui suit — 65 réponses à moins de 70 % de cache, 22,8 min de relecture (V11 : 4,4 min), presque toutes juste
    # après une capture. Dès qu'une étape utilise jeu_apercu (ctx["lot_images"]), le retrait se fait par
    # lots : une relecture par lot d'injections d'images au lieu d'une par capture. Films : inchangé (§13.2).
    if ctx.get("lot_images") and len(inj) <= INJECTIONS_LOT_JEU:
        return
    for vieux in inj[:-INJECTIONS_GARDEES]:
        if isinstance(vieux.get("content"), list):
            vieux["content"] = (_texte_contenu(vieux["content"]).replace("[image]", "").rstrip() +
                                f"\n[image retirée du contexte pour l'alléger — {_outil_revoir(ctx)} pour la revoir]")
    ctx["injections"] = inj[-INJECTIONS_GARDEES:]


def _injecter_images(messages: list[dict], ctx: dict) -> None:
    """Après TOUS les résultats d'outils du tour : UN message utilisateur avec les images montrées par les outils (et les
    rappels du guide de décision). Seules les 2 dernières injections restent entières."""
    lots = ctx.pop("images_tour", [])
    rappels = ctx.pop("rappels_guide", [])
    choisies, vues = [], set()
    for lot in lots:
        for im in lot["images"]:
            if im not in vues:
                vues.add(im)
                choisies.append((lot["outil"], im))
    laissees = choisies[MAX_IMAGES_TOUR:]
    choisies = choisies[:MAX_IMAGES_TOUR]
    parties, legendes = _parties_images([im for _, im in choisies])
    texte = "\n".join(rappels) + ("\n\n" if rappels else "")
    # 17/11/2026 (atelier pixel) : phrase neutre seulement si TOUS les lots viennent d'outils pixel_* ; films inchangés.
    tout_pixel = bool(lots) and all(str(lot.get("outil", "")).startswith(("pixel_", "jeu_")) for lot in lots)
    if legendes:
        outils = ", ".join(dict.fromkeys(o for o, _ in choisies))
        if tout_pixel:
            if all(o == "jeu_apercu" for o, _ in choisies):   # 17/11/2026 : captures du jeu
                texte += (f"🖼️ CAPTURES DU JEU ({outils}) — regarde-les VRAIMENT : héros visible et à la bonne taille, fond "
                          "qui couvre l'écran, niveau bien placé, rien de noir ou de vide :\n" + "\n".join(legendes))
            else:
                texte += (f"🖼️ IMAGES MONTRÉES par {outils} — regarde-les VRAIMENT et corrige ce qui ne va pas (silhouette, "
                          "couleurs, pixels isolés, lisibilité à taille réelle) :\n" + "\n".join(legendes))
        else:
            texte += (f"🖼️ IMAGES MONTRÉES par {outils} — regarde-les VRAIMENT avant d'agir (cohérence avec le plan précédent, "
                      "personnage identique, décor, cadrage, lisibilité) :\n" + "\n".join(legendes))
    if laissees:
        revoir = _outil_revoir(ctx) if tout_pixel else "anim_regarder"
        texte += f"\n({len(laissees)} autre(s) image(s) non jointe(s) : {', '.join(Path(i).name for _, i in laissees)} — {revoir})"
    if not parties:
        if texte.strip():
            messages.append({"role": "user", "content": texte.strip()})
        return
    msg = {"role": "user", "content": [{"type": "text", "text": texte.strip()}] + parties}
    messages.append(msg)
    ctx.setdefault("injections", []).append(msg)
    _retirer_vieilles_images(ctx)


def _anim_rel(name: str, chemin: str) -> str:
    try:
        return str((project_dir(name) / (chemin or "")).resolve().relative_to(project_dir(name).resolve()))
    except (ValueError, OSError):
        return ""


def _anim_modifies(name: str) -> list[str]:
    """Fichiers modifiés ou ajoutés depuis le dernier commit (= depuis le début de l'étape)."""
    a = git(name, "-c", "core.quotePath=false", "diff", "--name-only", "HEAD").stdout.splitlines()
    b = git(name, "-c", "core.quotePath=false", "ls-files", "--others", "--exclude-standard").stdout.splitlines()
    return sorted({x.strip() for x in a + b if x.strip()})


def _anim_barriere(name: str, ctx: dict, resume: str) -> str:
    """Barrière de terminer_etape d'un projet animation (§13.4) : '' si l'étape peut être validée, sinon les motifs."""
    try:
        modifies = _anim_modifies(name)
        if "film/validations.json" in modifies and _anim_reponse_legitime(name):
            modifies.remove("film/validations.json")    # l'utilisateur a répondu pendant l'étape (pas Qwen)
        motifs = _plateau_outils().controle_fin_etape(project_dir(name), ctx, modifies, ctx.get("titre", ""))
    except Exception as e:  # noqa: BLE001  (un contrôle qui ne peut pas contrôler refuse)
        log.exception("[%s] barrière animation", name)
        return (f"le contrôle de fin d'étape n'a pas pu s'exécuter ({type(e).__name__}: {e}). Ce n'est pas forcément ta "
                "faute : réessaie terminer_etape une fois ; si ça persiste, signaler_blocage avec ce message.")
    if not motifs:
        return ""
    return "\n" + "\n".join(f"- {m}" for m in motifs[:12]) + (f"\n- … et {len(motifs) - 12} autre(s)" if len(motifs) > 12 else "")


def _anim_commit(name: str, message: str, *chemins: str) -> None:
    if chemins:
        git(name, "add", "--", *chemins)
    else:
        git(name, "add", "-A")
    rc = git(name, "-c", "user.name=Pilote Qwen", "-c", "user.email=pilote@localhost", "commit", "-q", "-m", message,
             *(["--", *chemins] if chemins else []))
    if rc.returncode and "nothing" not in (rc.stdout + rc.stderr) and "rien" not in (rc.stdout + rc.stderr):
        log.error("[%s] commit « %s » échoué : %s", name, message[:80], (rc.stderr or rc.stdout)[:300])


def _anim_avant_reset(name: str) -> None:
    """À faire AVANT reset_worktree (début de chaque étape) :
    1. rendus/ doit être ignoré par git, sinon `git clean -fd` effacerait des heures de rendu ;
    2. une réponse de validation écrite pendant l'attente (film/validations.json, suivi par git) est committée,
       sinon le retour au dernier commit l'effacerait."""
    d = project_dir(name)
    gi = d / ".gitignore"
    texte = read_text(gi)
    manque = [ligne for ligne, motif in (("rendus/", r"(?m)^/?rendus/?\s*$"), ("*.lock", r"(?m)^\*\.lock\s*$"))
              if not re.search(motif, texte)]
    if manque:   # rendus/ : des heures de calcul ; *.lock : verrous fcntl de validations.json / verrous.json
        write_text(gi, texte.rstrip("\n") + ("\n" if texte.strip() else "") + "\n".join(manque) + "\n")
        append_journal(name, f".gitignore complété ({', '.join(manque)}) : rendus protégés.")
        if "rendus/" in manque and git(name, "ls-files", "rendus").stdout.strip():
            git(name, "rm", "-r", "-q", "--cached", "rendus")          # les fichiers restent sur le disque
            git(name, "add", "--", ".gitignore", ".pilote/JOURNAL.md")
            git(name, "-c", "user.name=Pilote Qwen", "-c", "user.email=pilote@localhost", "commit", "-q", "-m",
                "rendus/ sorti de git (fichiers lourds, jamais effacés par Pilote)")   # l'index seul, rien d'autre
        else:
            _anim_commit(name, f".gitignore : {', '.join(manque)} (protection des rendus et des verrous)", ".gitignore", ".pilote/JOURNAL.md")
    if (d / "film/validations.json").exists() and git(name, "status", "--porcelain", "--", "film/validations.json").stdout.strip():
        # 14/11 (B1) : validations.json fait foi — une réponse de l'utilisateur est gardée même si status.json l'a perdue
        if load_status(name).get("validation_reponse") or _anim_reponse_legitime(name):
            _anim_commit(name, "Réponse de l'utilisateur à une validation", "film/validations.json")


_CHAMPS_REPONSE = ("decision", "remarque", "repondu_le", "auto")     # auto : acceptation automatique (16/11/2026)


def _anim_reponse_legitime(name: str) -> bool:
    """Vrai si film/validations.json ne diffère du dernier commit QUE par des réponses de l'utilisateur
    (decision / remarque / repondu_le d'une demande encore sans réponse dans le commit) — ce qu'écrit
    plateau.validations.repondre. Toute autre modification (ajout, suppression, réécriture) : False."""
    try:
        avant = json.loads(git(name, "show", "HEAD:film/validations.json").stdout or "[]")
        apres = json.loads(read_text(project_dir(name) / "film/validations.json") or "[]")
    except ValueError:
        return False
    if not isinstance(avant, list) or not isinstance(apres, list) or len(avant) != len(apres) or avant == apres:
        return False
    for a, b in zip(avant, apres):
        if a == b:
            continue
        if not (isinstance(a, dict) and isinstance(b, dict)):
            return False
        if a.get("decision") is not None:
            # 16/11/2026 : seule exception — la réponse tardive (« refaire ») à une demande acceptée automatiquement
            if a.get("auto") and "reponse_tardive" not in a and isinstance(b.get("reponse_tardive"), dict) and \
                    {k: v for k, v in b.items() if k != "reponse_tardive"} == a:
                continue
            return False
        if {k: v for k, v in a.items() if k not in _CHAMPS_REPONSE} != {k: v for k, v in b.items() if k not in _CHAMPS_REPONSE}:
            return False
    return True


def _anim_inserer_avant(name: str, sid: str, titre: str) -> str:
    """Insère « - [ ] <sid>k — titre » juste avant l'étape sid (contourne la garde de _update_plan : c'est Pilote qui
    insère) ; renvoie le nouvel identifiant."""
    chemin = pilot_path(name, "PLAN.md")
    plan = read_text(chemin)
    ids = {s for _, s, _ in parse_steps(plan)}
    k = 1
    while f"{sid}{k}" in ids:
        k += 1
    nouv = f"{sid}{k}"
    m = re.search(rf"^([ \t]*)- \[[ x!]\] {re.escape(sid)}\b.*$", plan, re.M)
    if not m:
        raise ValueError(f"étape {sid} introuvable dans le plan")
    ligne = f"{m.group(1)}- [ ] {nouv} — {' '.join(str(titre).split())}\n"
    write_text(chemin, plan[:m.start()] + ligne + plan[m.start():])
    return nouv


def _anim_titre(name: str, sid: str) -> str:
    return next((t for _, s, t in parse_steps(read_text(pilot_path(name, "PLAN.md"))) if s == sid), "")


def _anim_cocher(name: str, sid: str) -> None:
    chemin = pilot_path(name, "PLAN.md")
    write_text(chemin, set_step_state(read_text(chemin), sid, "x"))


def _anim_image_suivi(status: dict, chemin) -> str:
    try:
        import suivi_chat  # noqa: PLC0415
        md = suivi_chat.image(status, str(chemin)) if chemin else ""
        return f"\n\n{md}" if md else ""
    except Exception:  # noqa: BLE001
        return ""


def _anim_decision(v) -> str | None:
    t = str(v or "").strip().lower()
    if t in ("ok", "oui", "valide", "validé", "valider", "✅", "true", "accepte", "accepté"):
        return "ok"
    if t in ("refaire", "non", "corriger", "a_refaire", "à refaire", "↩️", "✏️", "false", "refuse", "refusé"):
        return "refaire"
    return None


def _anim_suivi(name: str, texte: str) -> None:
    """Note de suivi d'un film SANS écraser status.json : poste sur une copie, puis ne réécrit (sous verrou) que la
    file des notes en attente (une réponse de validation arrivée entre-temps reste intacte — B1, 14/11)."""
    st = load_status(name)
    avant = json.dumps(st.get("suivi_en_attente"), ensure_ascii=False, sort_keys=True)
    _suivi(name, st, texte)
    if json.dumps(st.get("suivi_en_attente"), ensure_ascii=False, sort_keys=True) != avant:
        modifier_status(name, lambda s: s.__setitem__("suivi_en_attente", st.get("suivi_en_attente") or []))


def _anim_notifier_admin(name: str, titre: str, msg: str, cle: str | None = None) -> bool:
    """ntfy à l'administrateur (plateau.notifier.panne, avec son anti-rafale ; notif_admin.sh seulement si le notifier
    est indisponible ou plante). True si envoyé."""
    try:
        notif = _plateau_outils()._m_ou_none("notifier")
        if notif is not None and hasattr(notif, "panne"):
            kw = {"projet": project_dir(name)}
            if cle:
                kw["cle"] = cle
            return bool(_plateau_outils()._appeler(notif.panne, titre, msg, **kw))
    except Exception as e:  # noqa: BLE001
        log.warning("[%s] notifier.panne : %s — repli notif_admin.sh", name, e)
    try:
        r = subprocess.run(["bash", str(Path.home() / "scripts/ai_orchestrator/notif_admin.sh"), titre, msg[:300]],
                           timeout=30, capture_output=True)
        return r.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def _anim_inserer_apres(name: str, sid: str, titre: str) -> str:
    """16/11/2026 : insère « - [ ] <sid>k — titre » juste APRÈS l'étape sid (même règle de nommage que
    _anim_inserer_avant) ; renvoie le nouvel identifiant."""
    chemin = pilot_path(name, "PLAN.md")
    plan = read_text(chemin)
    ids = {s for _, s, _ in parse_steps(plan)}
    k = 1
    while f"{sid}{k}" in ids:
        k += 1
    nouv = f"{sid}{k}"
    m = re.search(rf"^([ \t]*)- \[[ x!]\] {re.escape(sid)}\b.*$\n?", plan, re.M)
    if not m:
        raise ValueError(f"étape {sid} introuvable dans le plan")
    fin = m.end()
    ligne = ("" if m.group(0).endswith("\n") else "\n") + f"{m.group(1)}- [ ] {nouv} — {' '.join(str(titre).split())}\n"
    write_text(chemin, plan[:fin] + ligne + plan[fin:])
    return nouv


def _anim_reponse_tardive(name: str, vid: str, remarque: str, entree: dict, att: dict) -> None:
    """16/11/2026 (§7.5 bis) : « refaire » arrivé APRÈS l'acceptation automatique d'une image. On n'annule rien de ce
    qui est construit : une étape « Refaire l'image <id> puis le modèle <id> (remarque : …) » est insérée après l'étape
    en cours (nouvelle version ; la validation BLOQUANTE du modèle reste à venir). Si l'étape en cours est justement la
    validation de ce modèle (ou de cette image), la reprise passe AVANT elle et la demande sera refaite ensuite."""
    outils = _plateau_outils()
    cible = str(entree.get("cible") or att.get("cible") or "").strip() or "?"
    plan_steps = parse_steps(read_text(pilot_path(name, "PLAN.md")))
    sid_auto = att.get("sid") if att.get("vid") == vid else None
    if sid_auto and any(s == sid_auto and st == " " for st, s, _ in plan_steps):
        _anim_cocher(name, sid_auto)        # l'acceptation automatique n'avait pas encore été prise en compte
        plan_steps = parse_steps(read_text(pilot_path(name, "PLAN.md")))
    todo = [(s, t) for st, s, t in plan_steps if st == " "]
    titre = f"Refaire l'image {cible} puis le modèle {cible} (remarque : {remarque or 'aucune précision'})"
    avant_val = None
    if todo:
        meca = outils.analyser_titre(todo[0][1]) or {}
        if meca.get("genre") == "validation" and meca.get("type") in ("modele", "image") and cible in (meca.get("ids") or []):
            avant_val = todo[0][0]
    if avant_val:
        nouv = _anim_inserer_avant(name, avant_val, titre)
        ou = f"avant {avant_val} (validation redemandée ensuite sur la nouvelle version)"
    elif todo:
        nouv = _anim_inserer_apres(name, todo[0][0], titre)
        ou = f"après l'étape en cours {todo[0][0]}"
    else:
        dernier = plan_steps[-1][1] if plan_steps else None
        if not dernier:
            raise ValueError("plan vide : impossible d'insérer l'étape de reprise")
        nouv = _anim_inserer_apres(name, dernier, titre)
        ou = "en fin de plan"
    # correction 2 (16/11/2026) : la reprise modifie la fiche du modèle (peut-être VERROUILLÉ) → la barrière exige une
    # « VALIDATION : modele <id> » à venir ; on l'insère juste après la reprise s'il n'y en a pas déjà une
    val_nouv = None
    if not outils._validation_a_venir(project_dir(name), "modele", cible, _anim_titre(name, nouv)):
        val_nouv = _anim_inserer_apres(name, nouv, f"VALIDATION : modele {cible}")
    # correction 3 : toute demande de validation du modèle encore ouverte montre l'ANCIEN modèle → remplacée (un ✅
    # dessus est refusé) ; la validation sera redemandée sur la nouvelle version
    remplacees = outils.remplacer_validations(project_dir(name), "modele", cible,
                                              f"remplacée : l'image est à refaire (réponse tardive à {vid})")
    append_journal(name, f"↩️ Réponse tardive à {vid} ({entree.get('sujet') or 'image ' + cible}, acceptée automatiquement "
                         f"plus tôt) : à refaire — « {remarque} » → étape {nouv} insérée {ou}"
                         + (f", puis {val_nouv} (validation du modèle)" if val_nouv else "")
                         + (f" ; demande(s) {', '.join(remplacees)} remplacée(s)" if remplacees else "")
                         + ". Rien de déjà construit n'est effacé.")
    try:        # 16/11/2026 (revue finale) : prise en compte notée dans validations.json (relue si status.json la perd)
        outils.marquer_tardive_traitee(project_dir(name), vid)
    except Exception as e:  # noqa: BLE001
        log.warning("[%s] réponse tardive %s non marquée traitée : %s", name, vid, e)
    _anim_commit(name, f"{vid} : réponse tardive « refaire » → {nouv}" + (f" + {val_nouv}" if val_nouv else ""))

    def consommer(s: dict) -> None:
        vr = s.get("validation_reponse")
        vr = (vr[-1] if vr else {}) if isinstance(vr, list) else vr
        if not isinstance(vr, dict) or (vr.get("vid") or vr.get("id") or vid) == vid:
            s.pop("validation_reponse", None)
        en_att = s.get("validation_en_attente") or {}
        if en_att.get("sid") and (en_att["sid"] in (sid_auto, avant_val) or en_att.get("vid") in remplacees):
            s.pop("validation_en_attente", None)
        if s.get("statut") in STATUTS_ATTENTE + ("en_cours",):
            s["statut"] = "en_cours"
    modifier_status(name, consommer, consommer_reponse=True)
    _anim_suivi(name, f"↩️ **Réponse tardive** ({vid}) : l'image « {cible} » est à refaire\n\n> {remarque or '(sans remarque)'}"
                      f"\n\nQwen refait l'image puis le modèle ({nouv}) ; le modèle sera de nouveau soumis à votre validation.")


def _anim_reponse_validation(name: str, status: dict) -> None:
    """Réponse de l'utilisateur (status.validation_reponse, posée par la page web ou pilote_valider) :
    ✅ → étape cochée + actifs verrouillés + commit ; ↩️ → « Corriger … selon la remarque » inséré juste avant la
    validation, qui sera redemandée ensuite."""
    outils = _plateau_outils()
    d = project_dir(name)
    rep = status.get("validation_reponse")
    rep = (rep[-1] if rep else {}) if isinstance(rep, list) else rep
    rep = rep if isinstance(rep, dict) else {"decision": rep}
    att = status.get("validation_en_attente") or {}
    vid = rep.get("vid") or rep.get("id") or att.get("vid")
    decision = _anim_decision(rep.get("decision"))
    remarque = " ".join(str(rep.get("remarque") or "").split())[:1500]
    entree = outils.entree_validation(d, vid) if vid else None
    if vid and (rep.get("tardive") or ((entree or {}).get("auto") and decision == "refaire")):
        _anim_reponse_tardive(name, vid, remarque, entree or {}, att)      # 16/11/2026 : « refaire » après l'auto-ok
        return
    if vid and (rep.get("auto") or (entree or {}).get("auto")) and att.get("vid") and att.get("vid") != vid:
        # 16/11/2026 (correction 1) : acceptation AUTOMATIQUE d'une demande qui n'est pas celle qu'on attend (demande
        # orpheline) → consommée et ignorée : jamais déduire l'étape depuis l'attente (on verrouillerait un autre actif)
        append_journal(name, f"Acceptation automatique de {vid} ignorée : Pilote attend {att.get('vid')} "
                             f"({att.get('sujet') or att.get('type')}) — aucune étape cochée, rien de verrouillé.")
        _anim_commit(name, f"{vid} : acceptation automatique orpheline ignorée")

        def ignorer(s: dict) -> None:
            vr = s.get("validation_reponse")
            vr = (vr[-1] if vr else {}) if isinstance(vr, list) else vr
            if not isinstance(vr, dict) or (vr.get("vid") or vr.get("id")) == vid:
                s.pop("validation_reponse", None)
            if s.get("validation_en_attente") and s.get("statut") == "en_cours":
                s["statut"] = "attente_validation"       # on attend toujours la vraie réponse
                s["etape"] = None
        modifier_status(name, ignorer, consommer_reponse=True)
        return
    if decision is None and entree:
        decision = _anim_decision(entree.get("decision"))
        remarque = remarque or " ".join(str(entree.get("remarque") or "").split())[:1500]
    sid = att.get("sid") if att.get("vid") == vid else None
    typ = att.get("type") if att.get("vid") == vid else ((entree or {}).get("type") or att.get("type"))
    if not sid and typ:
        for st, s, t in parse_steps(read_text(pilot_path(name, "PLAN.md"))):
            meca = outils.analyser_titre(t) if st == " " else None
            if meca and meca.get("genre") == "validation" and meca.get("type") == typ:
                sid = s
                break

    def consommer(s: dict, statut: str | None = "en_cours", garder_attente: bool = False) -> None:
        vr = s.get("validation_reponse")
        vr = (vr[-1] if vr else {}) if isinstance(vr, list) else vr
        if not isinstance(vr, dict) or (vr.get("vid") or vr.get("id") or vid) == vid:
            s.pop("validation_reponse", None)      # (une réponse à une AUTRE validation, arrivée entre-temps, reste)
        if not garder_attente and (s.get("validation_en_attente") or {}).get("sid") == sid:
            s.pop("validation_en_attente", None)
        if statut and s.get("statut") in STATUTS_ATTENTE + ("en_cours",):
            s["statut"] = statut
            if statut == "bloque":
                s["etape"] = None

    if decision is None or not sid:
        append_journal(name, f"Réponse de validation ignorée (illisible ou sans étape VALIDATION en cours) : {json.dumps(rep, ensure_ascii=False)[:300]}")
        _anim_commit(name, "Réponse de validation ignorée", ".pilote/JOURNAL.md")
        modifier_status(name, lambda s: consommer(s, statut=None, garder_attente=True), consommer_reponse=True)
        return
    outils.repondre_validation(d, vid, decision, remarque)        # (re)écrit la réponse si le retour au commit l'a effacée
    sujet = att.get("sujet") or (entree or {}).get("sujet") or _anim_titre(name, sid)
    statut_final = "en_cours"
    if decision == "ok":
        actifs = att.get("actifs") if att.get("vid") == vid else None
        if actifs is None:   # demande perdue (status remis à zéro…) : on verrouille ce que désigne le titre de l'étape
            meca = outils.analyser_titre(_anim_titre(name, sid)) or {}
            actifs = outils.elements_a_verrouiller(d, typ, meca.get("ids") or [])
        fichiers = (outils.entree_validation(d, vid) or entree or {}).get("fichiers")
        try:
            lignes = outils._appeler(outils.verrouiller_actifs, d, actifs or [], vid, fichiers=fichiers)
        except Exception as e:  # noqa: BLE001
            genre = type(e).__name__
            if genre == "CleChangee":
                # B3 : la version montrée n'est plus l'actuelle → jamais verrouiller une version non vue : on redemande
                append_journal(name, f"{sid} : ✅ reçu pour {sujet} ({vid}) MAIS la version a changé depuis la demande ({e}) "
                                     "→ rien n'est verrouillé, la validation est redemandée sur la version actuelle.")
                _anim_commit(name, f"{sid} : {vid} périmée (version changée depuis la demande), validation redemandée")
                _anim_suivi(name, f"🔁 **{sujet}** : votre ✅ ({vid}) portait sur une version qui a changé depuis ({e}). "
                                  "Rien n'est verrouillé : la validation va être redemandée sur la version actuelle.")
                modifier_status(name, lambda s: consommer(s), consommer_reponse=True)
                return
            if genre == "VerrouApresRendu":
                append_journal(name, f"{sid} : ⛔ verrou REFUSÉ pour {sujet} ({vid}) : {e} — projet suspendu, décision de "
                                     "l'administrateur.")
                _anim_commit(name, f"{sid} : verrou refusé ({vid}) — actif déjà utilisé par un épisode rendu", ".pilote/JOURNAL.md")
                _anim_suivi(name, f"⛔ **Verrou refusé** ({vid}, {sujet}) : {e}\n\nProjet suspendu : à l'administrateur de "
                                  "décider (créer une variante versionnée de l'actif, ou re-rendre les épisodes déjà faits).")
                modifier_status(name, lambda s: consommer(s, statut="bloque", garder_attente=True), consommer_reponse=True)
                _anim_notifier_admin(name, f"⛔ Film {name} : verrou refusé", f"{sujet} ({vid}) : {e}"[:600],
                                     cle=f"verrou-{name}-{vid}")
                return
            raise
        _anim_cocher(name, sid)
        if (outils.entree_validation(d, vid) or entree or {}).get("auto"):     # 16/11/2026 : délai écoulé (image)
            append_journal(name, f"{sid} : ⏱️ {sujet} acceptée automatiquement ({vid}) : pas de réponse dans le délai.")
            _anim_commit(name, f"{sid} : {sujet} acceptée automatiquement ({vid}, délai écoulé)")
            texte = (f"⏱️ **Acceptée automatiquement** (pas de réponse dans le délai) : {sujet} ({vid}). Qwen continue ; "
                     "un « à refaire » tardif reste possible depuis la page de validation.")
            modifier_status(name, lambda s: consommer(s, statut=statut_final), consommer_reponse=True)
            _anim_suivi(name, texte)
            return
        append_journal(name, f"{sid} : ✅ {sujet} VALIDÉ par l'utilisateur ({vid})" + (f" — {'; '.join(lignes)}" if lignes else "")
                       + (f" — remarque : « {remarque} »" if remarque else ""))
        _anim_commit(name, f"{sid} : {sujet} validé par l'utilisateur ({vid})")
        texte = f"✅ **Validé par l'utilisateur** : {sujet} ({vid})" + ("\n\n🔒 " + " · ".join(lignes) if lignes else "")
    else:
        cible = att.get("cible") or (entree or {}).get("cible") or ""
        quoi = f"{typ or ''} {cible}".strip() or sujet
        consigne = (f"Corriger {quoi} selon la remarque de l'utilisateur : « {remarque} »" if remarque else
                    f"Revoir {quoi} : l'utilisateur demande de refaire sans préciser — compare à la référence et à la bible, "
                    "corrige tout ce qui s'en écarte et améliore nettement le rendu")
        nouv = _anim_inserer_avant(name, sid, consigne)
        append_journal(name, f"{sid} : ↩️ {sujet} À REFAIRE selon l'utilisateur ({vid}) : « {remarque} » → étape {nouv} insérée, "
                             "la validation sera redemandée ensuite.")
        _anim_commit(name, f"{sid} : {sujet} à refaire ({vid}) → {nouv}")
        texte = f"↩️ **À refaire** selon l'utilisateur : {sujet} ({vid})\n\n> {remarque or '(sans remarque)'}\n\nQwen corrige ({nouv}) puis la validation sera redemandée."
    modifier_status(name, lambda s: consommer(s, statut=statut_final), consommer_reponse=True)
    _anim_suivi(name, texte)


def _anim_decision_enregistree(name: str, vid: str | None) -> dict | None:
    """validations.json fait foi (B1) : la réponse déjà enregistrée pour cette demande, ou None."""
    if not vid:
        return None
    e = _plateau_outils().entree_validation(project_dir(name), vid)
    if isinstance(e, dict) and _anim_decision(e.get("decision")):
        return {"vid": vid, "decision": _anim_decision(e.get("decision")), "remarque": e.get("remarque") or "",
                "t": e.get("repondu_le") or time.strftime("%Y-%m-%d %H:%M:%S"), "source": "validations.json"}
    return None


def _anim_validation(name: str, status: dict, sid: str, meca: dict) -> None:
    outils = _plateau_outils()
    d = project_dir(name)
    att = status.get("validation_en_attente") or {}
    if att.get("sid") == sid and not status.get("validation_reponse"):
        rep = _anim_decision_enregistree(name, att.get("vid"))
        if rep:     # l'utilisateur a répondu mais status.json l'a perdu : validations.json fait foi
            append_journal(name, f"{sid} : réponse « {rep['decision']} » à {att.get('vid')} retrouvée dans film/validations.json.")
            _anim_reponse_validation(name, modifier_status(name, lambda s: s.__setitem__("validation_reponse", rep)))
            return
        modifier_status(name, lambda s: s.update(statut="attente_validation", etape=None))
        append_journal(name, f"{sid} : toujours en attente de la réponse de l'utilisateur à {att.get('vid')} ({att.get('sujet')}).")
        _anim_commit(name, f"{sid} : toujours en attente de {att.get('vid')}", ".pilote/JOURNAL.md")
        return
    typ, ids = meca["type"], meca["ids"]
    prep = outils.preparer_validation(d, typ, ids)
    if prep.get("inserer"):
        nouv = [_anim_inserer_avant(name, sid, t) for t in prep["inserer"]]
        append_journal(name, f"{sid} : {prep.get('raison_inserer') or 'rien à montrer encore'} → étapes insérées avant : "
                       + " ; ".join(prep["inserer"]))
        _anim_commit(name, f"{sid} : étapes {', '.join(nouv)} insérées avant la validation")
        return
    if prep.get("rien_a_valider"):
        # 16/11/2026 (revue finale I1) : déjà validé à la version actuelle (modèle 3D, enveloppes) → étape cochée
        _anim_cocher(name, sid)
        append_journal(name, f"{sid} : rien à redemander à l'utilisateur — {prep['rien_a_valider']} → étape cochée.")
        _anim_commit(name, f"{sid} : déjà validé ({str(prep['rien_a_valider'])[:120]})")
        return
    if not prep.get("ok"):
        consigne = prep.get("correction") or f"Préparer {typ} {' '.join(ids)} pour la validation de l'utilisateur"
        nouv = _anim_inserer_avant(name, sid, consigne)
        append_journal(name, f"{sid} : validation impossible pour l'instant ({consigne}) → étape {nouv} insérée pour Qwen.")
        _anim_commit(name, f"{sid} : validation impossible pour l'instant → {nouv}")
        _anim_suivi(name, f"🛠️ **{sid} — validation reportée** : {consigne} (étape {nouv} pour Qwen).")
        return
    entree = outils.creer_validation(d, typ, prep["cible"], prep["sujet"], prep["fichiers"], prep["question"])

    def attendre(s: dict) -> None:
        s.update(statut="attente_validation", etape=None)
        s["validation_en_attente"] = {"vid": entree["id"], "sid": sid, "type": typ, "cible": prep["cible"], "ids": ids,
                                      "actifs": prep.get("actifs") or [], "sujet": prep["sujet"],
                                      "demande_le": time.strftime("%Y-%m-%d %H:%M:%S")}

    # B1 (14/11) : l'attente est écrite AVANT la notification — un ✅ tapé aussitôt trouve le bon status et n'est
    # plus écrasé ensuite (toutes les écritures suivantes sont des lecture-modification-écriture sous verrou).
    modifier_status(name, attendre)
    envoye, detail = outils.notifier_validation(name, d, entree, prep.get("image"))
    append_journal(name, f"{sid} : validation {entree['id']} demandée à l'utilisateur ({prep['sujet']}) — "
                         + ("notification envoyée" if envoye else f"NOTIFICATION NON ENVOYÉE ({detail})") + " ; projet en attente.")
    _anim_commit(name, f"{sid} : validation {entree['id']} demandée ({prep['sujet']})")
    page = outils.url_validation(d, entree["id"])
    _anim_suivi(name, f"🙋 **Validation demandée** ({entree['id']}) : {prep['sujet']}\n\n{prep['question']}\n\n"
                + (f"[Page de validation]({page}) · " if page else "")
                + f"ou ici : `pilote_valider('{name}', 'ok')` / `pilote_valider('{name}', 'refaire', 'ta remarque')`."
                + ("" if envoye else f"\n\n⚠️ Notification téléphone non envoyée ({detail}).")
                + _anim_image_suivi(load_status(name), prep.get("image")))


# ── B4 (14/11) : retours en arrière comptés par épisode — au 2e retour pour la même raison, le film est suspendu ──
RETOURS_MAX = 1      # nombre de retours (insertions automatiques) permis par épisode et par raison


def _anim_retour(name: str, ep: str, raison: str) -> int:
    """Compte un retour en arrière (insertion d'étapes) pour (épisode, raison) ; renvoie le total, celui-ci compris."""
    cle = f"{ep}:{raison}"

    def f(s: dict) -> None:
        r = s.setdefault("anim_retours", {})
        r[cle] = int(r.get(cle) or 0) + 1
    return int(modifier_status(name, f)["anim_retours"][cle])


def _anim_retours_raz(name: str, ep: str, *raisons: str) -> None:
    st = load_status(name)
    cles = [k for k in (st.get("anim_retours") or {}) if k.split(":", 1)[0] == ep and (not raisons or k.split(":", 1)[1] in raisons)]
    if cles:
        def f(s: dict) -> None:
            for k in cles:
                (s.get("anim_retours") or {}).pop(k, None)
        modifier_status(name, f)


def _anim_bloquer(name: str, sid: str, ep: str, raison: str, detail: str) -> None:
    """Même retour en arrière une 2e fois : pas de nouvelle insertion (boucle infinie), film suspendu + admin prévenu."""
    msg = (f"{sid} : {raison} de {ep} pour la 2e fois ({detail[:400]}) — pas de nouvelle insertion automatique (boucle "
           "évitée) : projet suspendu, décision de l'administrateur.")
    append_journal(name, f"⛔ {msg}")
    _anim_commit(name, f"{sid} : {ep} — {raison} répété, projet suspendu", ".pilote/JOURNAL.md")
    modifier_status(name, lambda s: s.update(statut="bloque", etape=None))
    _anim_suivi(name, f"⛔ **Projet suspendu** — {msg}")
    _anim_notifier_admin(name, f"⛔ Film {name} suspendu ({ep})", msg[:600], cle=f"boucle-{name}-{ep}-{raison}")


def _anim_rendu(name: str, status: dict, sid: str, ep: str) -> None:
    outils = _plateau_outils()
    d = project_dir(name)
    pr = outils.prerequis_rendu(d, ep)
    if pr["a_faire"] or pr["validations"]:
        detail = " ; ".join(pr["a_faire"] + [f"validation {t} {' '.join(i)}" for t, i in pr["validations"]])
        if _anim_retour(name, ep, "prerequis_rendu") > RETOURS_MAX:
            _anim_bloquer(name, sid, ep, "prérequis du rendu manquants", detail)
            return
        nouv = []
        if pr["a_faire"]:
            nouv.append(_anim_inserer_avant(name, sid, f"Préparer le rendu de {ep} : " + " ; ".join(pr["a_faire"])))
        for typ, ids in pr["validations"]:
            nouv.append(_anim_inserer_avant(name, sid, f"VALIDATION : {typ} {' '.join(ids)}"))
        append_journal(name, f"{sid} : rendu de {ep} pas encore possible ({detail}) → étapes {', '.join(nouv)} insérées.")
        _anim_commit(name, f"{sid} : prérequis du rendu de {ep} manquants → {', '.join(nouv)}")
        _anim_suivi(name, f"🛠️ **{sid} — rendu de {ep} reporté** : {detail[:600]}")
        return
    r = outils.lancer_rendu(d, ep)
    _anim_retours_raz(name, ep, "prerequis_rendu")
    _anim_cocher(name, sid)
    reste = (r.get("etat") or {}).get("restant_estime_s")
    append_journal(name, f"{sid} : rendu final de {ep} lancé en fond ({len(r['jobs'])} plan(s) en file).")
    _anim_commit(name, f"{sid} : rendu final de {ep} mis en file ({len(r['jobs'])} plan(s))")
    _anim_suivi(name, f"🎞️ **Rendu final de {ep} lancé** en arrière-plan : {len(r['jobs'])} plan(s) en file"
                + (f", ≈ {int(reste // 60)} min de calcul" if isinstance(reste, (int, float)) and reste else "")
                + ". Le rendu est GELÉ pendant que Qwen génère (jamais Blender et Halogen en même temps) : il avance "
                  "quand Pilote attend.")


def _anim_montage(name: str, status: dict, sid: str, ep: str) -> None:
    outils = _plateau_outils()
    d = project_dir(name)
    e = outils.etat_rendu(d, ep)
    if not e["rendu"]:
        actifs_file = e["en_cours"] + e["en_attente"]
        if e["echecs"] and not actifs_file:
            # jamais de relance automatique d'un plan en échec (2 essais faits par le worker) : Qwen répare d'abord
            echecs = ', '.join(e['plans_echec']) or str(e['echecs'])
            if _anim_retour(name, ep, "echec_rendu") > RETOURS_MAX:
                _anim_bloquer(name, sid, ep, "rendu en échec", f"plan(s) en échec : {echecs}")
                return
            n1 = _anim_inserer_avant(name, sid, f"Réparer le rendu de {ep} : plan(s) en échec dans la file de rendu "
                                                f"({echecs}) — anim_etat, refaire leurs "
                                                "aperçus et corriger ce qui casse")
            n2 = _anim_inserer_avant(name, sid, f"RENDU : {ep}")
            append_journal(name, f"{sid} : {e['echecs']} plan(s) de {ep} en échec de rendu → étapes {n1} (Qwen) et {n2} insérées.")
            _anim_commit(name, f"{sid} : rendu de {ep} en échec → {n1}, {n2}")
            _anim_suivi(name, f"⚠️ **Rendu de {ep} en échec** ({echecs}) : Qwen répare ({n1}), puis le rendu sera relancé.")
            return
        if e["a_rendre"] and not e["echecs"]:   # plans jamais mis en file (RENDU sauté, file vidée…) : on les y met
            outils.lancer_rendu(d, ep)
            e = outils.etat_rendu(d, ep)
            if not e["rendu"] and not (e["en_cours"] + e["en_attente"]):
                if _anim_retour(name, ep, "rien_en_file") > RETOURS_MAX:
                    _anim_bloquer(name, sid, ep, "aucun rendu possible en file", f"{e['a_rendre']} plan(s) hors file")
                    return
                nouv = _anim_inserer_avant(name, sid, f"RENDU : {ep}")
                append_journal(name, f"{sid} : rien n'est rendu ni en file pour {ep} → étape {nouv} « RENDU : {ep} » insérée.")
                _anim_commit(name, f"{sid} : aucun rendu possible en file pour {ep} → {nouv}")
                return
        if not e["rendu"]:
            def attendre(s: dict) -> None:
                s.update(statut="attente_rendu", etape=None)
                s["attente_rendu"] = {"episode": ep, "sid": sid, "depuis": time.strftime("%Y-%m-%d %H:%M:%S")}
            modifier_status(name, attendre)
            reste = e.get("restant_estime_s")
            append_journal(name, f"{sid} : montage de {ep} en attente du rendu final ({e['termines']}/{e['total']} plans rendus).")
            _anim_commit(name, f"{sid} : en attente du rendu final de {ep}", ".pilote/JOURNAL.md")
            _anim_suivi(name, f"⏳ **{ep} : rendu final en cours** — {e['termines']}/{e['total']} plans"
                        + (f", reste ≈ {int(reste // 60)} min" if isinstance(reste, (int, float)) and reste else "")
                        + ". Le montage se fera dès la fin.")
            return
    res = outils.monter_episode(d, ep)
    if not res.get("ok"):
        if _anim_retour(name, ep, "montage") > RETOURS_MAX:
            _anim_bloquer(name, sid, ep, "montage échoué", str(res.get("erreur", "?")))
            return
        nouv = _anim_inserer_avant(name, sid, f"Réparer le montage de {ep} : {str(res.get('erreur', '?'))[:400]}")
        append_journal(name, f"{sid} : montage de {ep} ÉCHOUÉ ({str(res.get('erreur'))[:300]}) → étape {nouv} insérée.")
        _anim_commit(name, f"{sid} : montage de {ep} échoué → {nouv}")
        _anim_suivi(name, f"⚠️ **Montage de {ep} échoué** : {str(res.get('erreur'))[:400]} — Qwen répare ({nouv}).")
        return
    _anim_cocher(name, sid)
    video = outils._rel(d, res.get("video")) if res.get("video") else "?"
    append_journal(name, f"{sid} : épisode {ep} MONTÉ → {video}")
    _anim_commit(name, f"{sid} : {ep} monté")
    _anim_retours_raz(name, ep)
    modifier_status(name, lambda s: s.pop("attente_rendu", None))
    _anim_suivi(name, f"🎬 **Épisode {ep} monté** : `{video}` (page du film : /animation/p/{name})"
                + _anim_image_suivi(load_status(name), res.get("planche")))


def _anim_panne(name: str, quoi: str, e: Exception) -> None:
    """Étape mécanique impossible à cause de l'OUTIL (pas de Qwen) : projet suspendu proprement, l'admin est prévenu."""
    log.exception("[%s] étape automatique %s impossible", name, quoi)
    msg = f"{quoi} impossible : {type(e).__name__}: {e}"[:500]
    append_journal(name, f"⛔ {msg} — problème de l'outil Plateau (pas de Qwen) : projet suspendu, à reprendre après réparation.")
    _anim_commit(name, "Projet suspendu : panne de l'outil Plateau", ".pilote/JOURNAL.md")
    modifier_status(name, lambda s: s.update(statut="bloque", etape=None))
    _anim_suivi(name, f"⛔ **Projet suspendu** — {msg}. C'est l'outil Plateau qui est en cause, pas Qwen.")
    try:
        if _plateau_outils().notifier_panne(project_dir(name), f"film {name} suspendu", msg):
            return
    except Exception:  # noqa: BLE001
        pass
    try:
        subprocess.run(["bash", str(Path.home() / "scripts/ai_orchestrator/notif_admin.sh"), f"⛔ Film {name} suspendu", msg[:300]],
                       timeout=30)
    except Exception:  # noqa: BLE001
        pass


def _anim_avant_mission(name: str) -> bool:
    """Après le retour au dernier commit, avant de choisir une mission pour Qwen : traite une réponse de validation, puis
    exécute l'étape suivante si elle est mécanique (VALIDATION / RENDU / MONTAGE). True = ce passage est consommé."""
    status = load_status(name)
    quoi = "réponse de validation"
    try:
        with _temoin(name, "étape mécanique"):      # I4 : construction / verrou peuvent lancer Blender
            if status.get("validation_reponse"):
                _anim_reponse_validation(name, status)
                status = load_status(name)
            elif status.get("statut") in ("en_cours", "attente_validation"):
                # 16/11/2026 (revue finale) : réponse tardive enregistrée dans validations.json mais perdue par
                # status.json (réécrit, ou écrasée par un ✅ arrivé juste après) → validations.json fait foi
                tard = _plateau_outils().tardives_non_traitees(project_dir(name))
                if tard:
                    append_journal(name, f"Réponse tardive à {tard[0]['vid']} retrouvée dans film/validations.json.")
                    _anim_reponse_validation(name, modifier_status(name, lambda s: s.__setitem__("validation_reponse", tard[0])))
                    status = load_status(name)
            if status.get("statut") != "en_cours" or status.get("replanifier") or status.get("decouper"):
                return status.get("statut") not in ACTIVE_STATUSES
            todo = [(s, t) for st, s, t in parse_steps(read_text(pilot_path(name, "PLAN.md"))) if st == " "]
            if not todo:
                return False
            sid, titre = todo[0]
            meca = _plateau_outils().analyser_titre(titre)
            if not meca:
                return False
            quoi = f"{sid} ({titre[:80]})"
            log.info("[%s] étape mécanique %s : %s", name, sid, meca)
            if meca["genre"] == "validation":
                _anim_validation(name, status, sid, meca)
            elif meca["genre"] == "rendu":
                _anim_rendu(name, status, sid, meca["episode"])
            else:
                _anim_montage(name, status, sid, meca["episode"])
            return True
    except Exception as e:  # noqa: BLE001
        reset_worktree(name)
        _anim_panne(name, quoi, e)
        return True


_ANIM_REVEIL_T = 0.0
SURVEILLANCE_RENDU = Path(__file__).with_name("surveillance_rendu.json")   # état du contrôle « rendu qui n'avance pas »
WORKER_SILENCE_S = 600          # worker de rendu muet (battement) depuis 10 min alors que des jobs attendent
RENDU_IMMOBILE_S = 2 * 3600     # aucun progrès du rendu d'un épisode depuis 2 h (gelé ou bloqué)


def _anim_surveiller_rendu(n: str, etats: dict, maintenant: float) -> list[tuple[str, str, str]]:
    """Un épisode a des jobs en attente / en cours : alerte (une seule par épisode et par cause) si le worker est muet
    depuis > 10 min, ou si le rendu n'a pas progressé depuis > 2 h (gelé pendant que Qwen génère, bloqué…).
    etats : état persistant {projet: {ep: {"signature", "depuis", "notifie": [causes]}}} (modifié sur place).
    Renvoie [(ep, cause, message)] des NOUVELLES alertes."""
    sf = _plateau_outils().surveillance_file(project_dir(n))
    eps, w = sf.get("episodes") or {}, sf.get("worker") or {}
    mem = etats.setdefault(n, {})
    for ep in list(mem):
        if ep not in eps:
            del mem[ep]              # plus rien en file pour cet épisode : on oublie (une prochaine fois réarme)
    alertes = []
    for ep, e in eps.items():
        x = mem.setdefault(ep, {"signature": e.get("signature"), "depuis": maintenant, "notifie": []})
        if x.get("signature") != e.get("signature"):
            x["signature"], x["depuis"] = e.get("signature"), maintenant
        causes = {}
        age = w.get("battement_age_s")
        age = float(age) if isinstance(age, (int, float)) else float("inf")
        if age > WORKER_SILENCE_S:
            causes["worker_muet"] = (f"le worker de rendu (anim-rendu) ne donne plus signe de vie depuis "
                                     + (f"{int(age // 60)} min" if age != float("inf") else "toujours (worker.json absent)")
                                     + f" alors que {ep} a {e.get('en_attente', 0)} plan(s) en attente et "
                                       f"{e.get('en_cours', 0)} en cours : service arrêté ou planté ?")
        immobile = maintenant - float(x.get("depuis") or maintenant)
        if immobile > RENDU_IMMOBILE_S:
            pourquoi = ("rendu gelé : Qwen génère, le rendu n'avance que quand Pilote attend" if w.get("etat") == "gele"
                        else f"état du worker : {w.get('etat') or '?'}")
            causes["immobile"] = (f"le rendu de {ep} n'a pas progressé depuis {int(immobile // 3600)} h "
                                  f"{int(immobile % 3600 // 60)} min ({pourquoi}) — {e.get('en_attente', 0)} plan(s) en "
                                  f"attente, {e.get('en_cours', 0)} en cours.")
        for cause, msg in causes.items():
            if cause not in x["notifie"]:
                x["notifie"].append(cause)
                alertes.append((ep, cause, msg))
    if not mem:
        etats.pop(n, None)
    return alertes


def _anim_reveil() -> None:
    """Toutes les 2 min : un film en attente de rendu dont la file est finie (ou en échec, ou vide) repasse en cours ;
    un film en attente de validation qui a reçu sa réponse aussi (status OU film/validations.json, qui fait foi) ;
    et le rendu de chaque film est surveillé (worker muet, rendu immobile → admin prévenu)."""
    global _ANIM_REVEIL_T
    if time.time() - _ANIM_REVEIL_T < 120:
        return
    _ANIM_REVEIL_T = time.time()
    try:
        etats = json.loads(read_text(SURVEILLANCE_RENDU, "{}") or "{}")
    except ValueError:
        etats = {}
    etats_avant = json.dumps(etats, sort_keys=True)
    for n in list_projects():
        try:
            st = load_status(n)
            if not st.get("animation"):
                continue
            try:
                for ep, cause, msg in _anim_surveiller_rendu(n, etats, time.time()):
                    append_journal(n, f"⚠️ Rendu de {ep} : {msg}")
                    log.warning("[%s] rendu %s : %s", n, ep, msg)
                    _anim_notifier_admin(n, f"⚠️ Film {n} : rendu de {ep} " + ("sans worker" if cause == "worker_muet" else "immobile"),
                                         msg, cle=f"rendu-{n}-{ep}-{cause}")
            except Exception as e:  # noqa: BLE001
                log.warning("[%s] surveillance du rendu : %s", n, e)
            if st.get("statut") == "attente_validation":
                # 16/11/2026 (§7.5 bis) : validations à délai (image) échues → acceptées automatiquement AVANT de chercher
                # les réponses (validations.repondre pose la réponse et remet le projet en cours)
                try:
                    expirees = _plateau_outils().expirer_validations(project_dir(n))
                except Exception as e:  # noqa: BLE001
                    expirees = []
                    log.warning("[%s] expiration des validations : %s", n, e)
                if expirees:
                    append_journal(n, f"⏱️ Validation(s) {', '.join(expirees)} sans réponse dans le délai : acceptée(s) "
                                      "automatiquement.")
                    log.info("[%s] validations acceptées automatiquement : %s", n, expirees)
                    st = load_status(n)
            if st.get("statut") not in STATUTS_ATTENTE:
                continue
            reveil = ""
            if st["statut"] == "attente_validation" and st.get("validation_reponse"):
                reveil = "réponse de validation reçue"
            elif st["statut"] == "attente_validation":
                rep = _anim_decision_enregistree(n, (st.get("validation_en_attente") or {}).get("vid"))
                if rep:      # B1 : réponse dans validations.json mais perdue dans status.json → validations.json fait foi
                    modifier_status(n, lambda s: s.setdefault("validation_reponse", rep))
                    reveil = f"réponse « {rep['decision']} » à {rep['vid']} retrouvée dans film/validations.json"
                else:        # 16/11/2026 (revue finale) : idem pour une réponse tardive perdue par status.json
                    tard = _plateau_outils().tardives_non_traitees(project_dir(n))
                    if tard:
                        modifier_status(n, lambda s: s.setdefault("validation_reponse", tard[0]))
                        reveil = f"réponse tardive à {tard[0]['vid']} retrouvée dans film/validations.json"
            elif st["statut"] == "attente_rendu":
                ep = (st.get("attente_rendu") or {}).get("episode")
                if not ep:
                    reveil = "attente de rendu sans épisode"
                else:
                    e = _plateau_outils().etat_rendu(project_dir(n), ep)
                    if e["rendu"]:
                        reveil = f"rendu de {ep} terminé"
                    elif not e["en_cours"] and not e["en_attente"]:
                        reveil = f"file de rendu de {ep} arrêtée ({e['echecs']} échec(s), {e['a_rendre']} plan(s) hors file)"
            if reveil:
                fait = []

                def reprendre(s: dict) -> None:
                    if s.get("statut") in STATUTS_ATTENTE:
                        s["statut"] = "en_cours"
                        fait.append(1)
                modifier_status(n, reprendre)
                if fait:
                    append_journal(n, f"Reprise automatique : {reveil}.")
                    log.info("[%s] reprise automatique : %s", n, reveil)
        except Exception as e:  # noqa: BLE001
            log.warning("[%s] réveil animation : %s", n, e)
    if json.dumps(etats, sort_keys=True) != etats_avant:
        try:
            write_text(SURVEILLANCE_RENDU, json.dumps(etats, ensure_ascii=False, indent=2))
        except OSError as e:
            log.warning("surveillance du rendu non enregistrée : %s", e)


def _telephone(name: str) -> bool:
    return bool(load_status(name).get("telephone"))


def _app_t(name: str) -> float:
    """Dernière modification de l'interface de l'appli téléphone (app/ hors icônes)."""
    app = project_dir(name) / "app"
    ts = [p.stat().st_mtime for p in app.rglob("*") if p.is_file() and p.suffix in (".html", ".css", ".js", ".mjs")] if app.is_dir() else []
    return max(ts, default=0.0)


def _tel_tool(name: str, fn: str, args: dict, ctx: dict) -> str:
    import telephone  # noqa: PLC0415
    d = project_dir(name)
    if fn == "tel_apercu":
        ctx["last_exec"] = ctx["seq"]
        out = telephone.apercu(d, args.get("parcours", "[]"), args.get("appareil", "") or "s24ultra")
        a = telephone.dernier_audit()
        if a and a.get("t", 0) > ctx.get("t_debut", 0) and a.get("projet") == d.name:
            ctx.setdefault("tel_audits", []).append({"seq": ctx["seq"], **a})
            ctx["tel_audits"] = ctx["tel_audits"][-40:]
        return _clip(out)
    if fn == "tel_verifier":
        ctx["last_exec"] = ctx["seq"]
        return _clip(telephone.verifier(d))
    if fn == "tel_maquette":
        res = telephone.maquette(d, args.get("demande", ""), name, continuer=lambda: _check_still_active(name),
                                 journal=lambda t: log.info("[%s] %s", name, t))
        ctx["maquette"] = ctx["seq"]
        return res
    if fn == "tel_icone":
        return telephone.icone(d, args.get("svg", ""))
    if fn == "tel_critique":
        return _tel_critique(name, ctx, args.get("contexte", ""))[1]
    if fn == "tel_apk":
        return telephone.apk(d, args.get("nom", ""))
    if fn == "tel_envoyer":
        return telephone.envoyer(d, args.get("message", ""))
    return f"Outil inconnu : {fn}"


def _trace_juge(name: str, ctx: dict, c: dict) -> None:
    """13/11 : un juge qui n'a pas pu lire ne vaut pas validation — l'étape passe (le juge ne doit pas bloquer Pilote
    quand la mémoire manque), mais c'est ÉCRIT dans le journal du projet pour que l'humain le sache."""
    if not c.get("disponible") and c.get("raison") and "Aucune capture" not in c.get("raison", ""):
        append_journal(name, f"{ctx.get('sid') or 'étape'} : ⚠️ second regard (Gemma 4) indisponible — {c['raison'][:200]} ; "
                             "l'affichage n'a PAS été validé par le juge.")


def _tel_critique(name: str, ctx: dict, contexte: str) -> tuple[dict, str]:
    import telephone  # noqa: PLC0415
    t = _app_t(name)
    caps = [c for a in ctx.get("tel_audits", []) if a.get("t", 0) >= t for c in a.get("captures", [])]
    caps = list(dict.fromkeys(caps))[-4:]
    if not caps:
        return {"disponible": False}, "Aucune capture récente : lance tel_apercu d'abord."
    c = telephone.critiquer(caps, project_dir(name), contexte or read_text(pilot_path(name, "OBJECTIF.md"))[:1500])
    ctx["derniere_critique"] = c
    return c, telephone.texte_critique(c)


def _tel_barriere(name: str, ctx: dict, resume: str) -> str:
    """'' si l'étape d'un projet téléphone peut être validée, sinon le motif du refus."""
    import telephone  # noqa: PLC0415
    d = project_dir(name)
    if not (d / "app/index.html").exists():
        return ""
    pb = telephone.analyser(d)
    if pb:
        ctx["refus_tel"] = ctx.get("refus_tel", 0) + 1
        if ctx["refus_tel"] <= 2:
            return "tel_verifier signale encore :\n" + "\n".join(f"- {x}" for x in pb[:10]) + "\nCorrige, relance tel_verifier jusqu'à ✅."
        append_journal(name, f"{ctx['sid']} : terminée avec {len(pb)} problème(s) tel_verifier après 2 refus : " + "; ".join(x[:80] for x in pb[:4]))
    t = _app_t(name)
    modifie = t > ctx.get("t_debut", 0)
    apres = [a for a in ctx.get("tel_audits", []) if a.get("t", 0) >= t]
    if modifie and not apres:
        return ("tu as modifié l'interface (app/) sans la revoir. Lance tel_apercu avec un parcours qui visite CHAQUE écran touché "
                "par cette étape (captures nommées), y compris un {\"retour\":true}.")
    mauvais = [a for a in apres if a.get("defauts")]
    if mauvais:
        a = mauvais[-1]
        return ("le CONTRÔLE MESURÉ (ou la console) a trouvé des défauts sur un écran vu depuis ta dernière modification : "
                + " ; ".join(a["defauts"][:6]) + ". Corrige, puis relance tel_apercu sur ces écrans.")
    if modifie and ctx.get("refus_critique", 0) < 2:
        c, texte = _tel_critique(name, ctx, resume)
        _trace_juge(name, ctx, c)
        if c.get("disponible") and c.get("verdict") == "A_CORRIGER":
            ctx["refus_critique"] = ctx.get("refus_critique", 0) + 1
            return "le SECOND REGARD (Gemma 4) juge l'affichage à corriger :\n" + texte + "\nCorrige les défauts GRAVES, refais tel_apercu, puis rappelle terminer_etape."
    return ""


def _fiche_ecran(name: str) -> str:
    """Fiche de la montre visée (taille, forme, polices) : évite de chercher ces chiffres dans la doc à chaque étape."""
    try:
        import garmin_design  # noqa: PLC0415
        m = re.search(r'product id="([^"]+)"', read_text(project_dir(name) / "manifest.xml"))
        g = garmin_design.gabarit(m[1])
    except Exception:  # noqa: BLE001
        return ""
    pol = ", ".join(f"{k} {v} px" for k, v in g["polices"].items())
    return (f"\n\nFICHE ÉCRAN ({m[1]}) : {g['largeur']}×{g['hauteur']} {'ROND (r = ' + str(g['largeur'] // 2) + ')' if g['forme'] == 'round' else g['forme']}, "
            f"{'tactile' if g['tactile'] else 'boutons'}. Polices (taille nominale) : {pol}. La hauteur de ligne RÉELLE est plus grande "
            "(≈ 1,25 × la taille) : utilise toujours dc.getFontHeight(police). Dc : fillRoundedRectangle / drawRoundedRectangle "
            "(PAS fillRoundRect), fillRectangle, fillCircle, drawArc, drawLine, setPenWidth, getTextWidthInPixels(texte, police), "
            "setColor(avant, Graphics.COLOR_TRANSPARENT) pour écrire sur un fond déjà peint.\n")


def _garmin(name: str) -> bool:
    return (project_dir(name) / "manifest.xml").exists() or bool(load_status(name).get("garmin"))


def _garmin_tool(name: str, fn: str, args: dict, ctx: dict) -> str:
    if str(GARMIN_DIR) not in sys.path:
        sys.path.insert(0, str(GARMIN_DIR))
    import garmin  # noqa: PLC0415
    d, dev = str(project_dir(name)), args.get("appareil", "")
    if fn in ("garmin_verifier", "garmin_tests", "garmin_simuler"):
        ctx["last_exec"] = ctx["seq"]
    if fn in ("garmin_simuler", "garmin_action"):
        if fn == "garmin_simuler":
            out = garmin.simuler(d, dev)
        else:
            try:
                n = max(1, min(int(args.get("repeter", 1) or 1), 15))
            except (TypeError, ValueError):
                n = 1
            for i in range(n):
                out = garmin.action(args.get("action", ""), args.get("cible", ""), int(args.get("x", -1)), int(args.get("y", -1)),
                                    float(args.get("secondes", 1.0)), args.get("question", "") if i == n - 1 else "")
                if out.startswith(("⛔", "Le simulateur n'est pas")) or "ÉCRAN VIDE" in out or "PLANTAGE" in out:
                    out = f"(arrêt à la répétition {i + 1}/{n})\n" + out
                    break
            else:
                if n > 1:
                    out = f"(action répétée {n} fois ; écran après la dernière :)\n" + out
        a = garmin.dernier_audit()
        if a and a.get("t", 0) > ctx.get("t_debut", 0):
            ctx.setdefault("audits", []).append({"seq": ctx["seq"], **a})
            ctx["audits"] = ctx["audits"][-40:]
        return _clip(out)
    if fn == "garmin_maquette":
        import garmin_design  # noqa: PLC0415
        m = re.search(r'product id="([^"]+)"', read_text(project_dir(name) / "manifest.xml"))
        res = garmin_design.maquette(project_dir(name), args.get("demande", ""), m[1] if m else "descentmk351mm", name,
                                     continuer=lambda: _check_still_active(name), journal=lambda t: log.info("[%s] %s", name, t))
        ctx["maquette"] = ctx["seq"]
        return res
    if fn == "garmin_critique":
        return _critique(name, ctx, args.get("contexte", ""))[1]
    if fn == "garmin_verifier":
        import garmin_finitions  # noqa: PLC0415
        return _clip(garmin.verifier(d, dev)[0] + garmin_finitions.texte_controles(project_dir(name)))
    if fn == "garmin_icone":
        import garmin_finitions  # noqa: PLC0415
        return garmin_finitions.icone(d, args.get("svg", ""))
    if fn == "garmin_tests":
        return _clip(garmin.tests(d, dev))
    if fn == "garmin_simuler":
        return _clip(garmin.simuler(d, dev))
    if fn == "garmin_action":
        return _clip(garmin.action(args.get("action", ""), args.get("cible", ""), int(args.get("x", -1)), int(args.get("y", -1)),
                                   float(args.get("secondes", 1.0)), args.get("question", "")))
    if fn == "garmin_appareils":
        return _clip(garmin.appareils(args.get("recherche", "")))
    if fn == "garmin_doc":
        return _clip(garmin.doc(args.get("recherche", ""), args.get("page", "")))
    if fn == "garmin_pieges":
        return _clip(garmin.texte_pieges(""), 30_000)
    return garmin.noter_piege(args.get("titre", ""), args.get("mauvais", ""), args.get("correct", ""),
                              args.get("motif_code", ""), args.get("motif_erreur", ""))


# 17/11/2026 : atelier pixel (conception, décisions 5 et 8) — jamais pour un film.
def _pixel(name: str) -> bool:
    if PX is None or _animation(name):
        return False
    return PX.actif(read_text(pilot_path(name, "OBJECTIF.md")), read_text(pilot_path(name, "PLAN.md")),
                    pilot_path(name, "atelier_pixel.json"))


def _cao(name: str) -> bool:
    """06/12/2026 : projet d'impression 3D (status["cao"] ou objectif qui parle d'impression 3D / CAO / STL)."""
    if CAO is None or _animation(name):
        return False
    return CAO.actif(read_text(pilot_path(name, "OBJECTIF.md")), read_text(pilot_path(name, "PLAN.md")), load_status(name))


def _cao_tool(name: str, fn: str, args: dict, ctx: dict) -> str:
    fn = CAO.ALIASES.get(fn, fn)
    if fn in ("cao_modeliser", "cao_fusionner", "cao_importer", "cao_decouper"):
        ctx["last_exec"] = ctx["seq"]          # une mesure exacte de la pièce vaut un lancement de tests
    if fn == "cao_sculpter":
        with _temoin(name, fn):            # image→3D lourde : comme les modèles 3D des films
            res = CAO.executer(project_dir(name), fn, args if isinstance(args, dict) else {})
    else:
        res = CAO.executer(project_dir(name), fn, args if isinstance(args, dict) else {})
    texte = str(res.get("texte", ""))
    if fn in CAO.PROGRES and texte.startswith(("Pièce", "Importé", "Fusion")) and "⚠" not in texte:
        texte = "✅ " + texte
    images = [str(x) for x in (res.get("images") or [])][:4]
    if images:
        ctx.setdefault("images_tour", []).append({"outil": fn, "images": images})
        texte += ("\n\n🖼️ " + ("1 image jointe" if len(images) == 1 else f"{len(images)} images jointes") +
                  " juste après les résultats de ce tour : " + ", ".join(Path(x).name for x in images))
    return _clip(texte)


def _jeu(name: str) -> bool:
    """18/11/2026 : projet de JEU (jeu web, ou l'objectif parle de jeu) — hors film."""
    if _animation(name):
        return False
    return _jeu_web(name) or bool(_RE_JEU.search(read_text(pilot_path(name, "OBJECTIF.md"))))


def _pokemon_autorise(name: str) -> bool:
    """18/11/2026 (admin) : le code Pokémon (étude privée) seulement si l'OBJECTIF le demande explicitement."""
    return bool(_RE_POKEMON.search(read_text(pilot_path(name, "OBJECTIF.md"))))


def _plateforme(name: str) -> bool:
    """18/11/2026 : jeu web de PLATEFORME (objectif ou plan le disent, ou .pilote/genre contient « plateforme »)."""
    if JM is None or not _jeu_web(name):
        return False
    g = pilot_path(name, "genre")
    if g.exists():
        return "plateforme" in g.read_text().lower()
    return bool(_RE_PLATEFORME.search(read_text(pilot_path(name, "OBJECTIF.md")) + read_text(pilot_path(name, "PLAN.md"))))


BEAUTE_CONSIGNE = """Tu es directeur artistique de jeux vidéo 2D en pixel art, très exigeant.
On te montre {n} capture(s) d'un jeu web en cours de finition. Contexte : {contexte}

Cherche les défauts qui rendent le jeu MOCHE ou amateur (pas la jouabilité) :
- tuiles mal découpées : morceaux de tileset incohérents, cases vides ou grille visible, bords qui ne se raccordent pas ;
- fond uni ou vide, fond qui ne couvre pas tout l'écran, bandes noires, absence de décor / de parallaxe ;
- sprites de styles ou d'échelles incohérents entre eux (héros minuscule à côté d'un ennemi géant…) ;
- formes brutes (rectangles, planches unies, cercles) à la place de vrais sprites ;
- héros peu lisible, HUD illisible ou qui chevauche le jeu, écran titre bâclé.
Réponds UNIQUEMENT en JSON : {{"defauts": [{{"capture": numéro, "grave": true|false, "description": "…"}}], "note": 0-10, "verdict": "OK"|"A_CORRIGER"}}
« grave » = un joueur trouverait ça moche ou cassé au premier coup d'œil. verdict = "A_CORRIGER" s'il y a au moins un défaut grave ou si la note est < 6.
Note : 3 = amateur, 6 = correct, 8 = soigné, 10 = professionnel."""
BEAUTE_REFUS_MAX = 2


def _juge_qwen_vision(texte: str, images_b64: list[str]) -> dict:
    """Second regard par Qwen (vision Halogen) dans une conversation neuve, sans réflexion, réponse JSON stricte."""
    contenu = [{"type": "text", "text": texte}] + [
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b}"}} for b in images_b64]
    r = requests.post(HALOGEN_URL, json={"model": HALOGEN_MODEL, "messages": [{"role": "user", "content": contenu}],
                                         "temperature": 0, "max_tokens": 1500, "reasoning_effort": "low",
                                         "response_format": {"type": "json_object"}}, timeout=600)
    r.raise_for_status()
    d = json.loads(r.json()["choices"][0]["message"]["content"])
    if d.get("verdict") not in ("OK", "A_CORRIGER") or not isinstance(d.get("defauts"), list):
        raise ValueError(f"avis incomplet : {str(d)[:120]}")
    return d


def _beaute_barriere(name: str, ctx: dict) -> str:
    """18/11/2026 (leçon V11 : jouable mais moche) : DERNIÈRE étape d'un jeu web → jury Gemma 4 sur les dernières
    captures. '' = accepté (ou juge indisponible : noté au journal, jamais bloquant)."""
    plan = read_text(pilot_path(name, "PLAN.md"))
    if any(st == " " and s != ctx.get("sid") for st, s, _ in parse_steps(plan)):
        return ""                                   # seulement la dernière étape du projet
    t = JW.derniere_modif_visuelle(project_dir(name))
    caps = [i for a in ctx.get("jeu_apercus", []) if a["t"] >= t for i in a.get("images", [])]
    caps = list(dict.fromkeys(caps))[-4:]
    if not caps:
        return ("DERNIÈRE ÉTAPE d'un jeu : fais une capture finale avec jeu_apercu (écran titre, en jeu, un 2e niveau) "
                "pour le contrôle de beauté, puis terminer_etape.")
    import base64  # noqa: PLC0415
    texte = BEAUTE_CONSIGNE.format(n=len(caps), contexte=read_text(pilot_path(name, "OBJECTIF.md"))[:1200])
    b64 = [base64.b64encode(Path(c).read_bytes()).decode() for c in caps]
    d, juge = None, "Gemma 4"
    try:
        import garmin_audit  # noqa: PLC0415
        if garmin_audit._memoire_libre_go() >= 22:
            d = garmin_audit.appeler_juge(texte, b64)
    except Exception as e:  # noqa: BLE001
        log.info("[%s] beauté : Gemma indisponible (%s)", name, str(e)[:120])
    if d is None:   # 18/11/2026 : mémoire trop juste pour Gemma → Qwen-vision, conversation NEUVE (il ne sait pas que c'est son jeu)
        juge = "Qwen-vision, regard neuf"
        try:
            d = _juge_qwen_vision(texte, b64)
        except Exception as e:  # noqa: BLE001
            append_journal(name, f"{ctx.get('sid')} : ⚠️ contrôle de beauté indisponible (Gemma et Qwen-vision) — {str(e)[:150]}.")
            return ""
    graves = [x for x in d.get("defauts", []) if isinstance(x, dict) and x.get("grave")]
    note = d.get("note")
    append_journal(name, f"{ctx.get('sid')} : contrôle de beauté ({juge}, accord {d.get('accord', '1/1')}) : "
                         f"{d.get('verdict')}, note {note}/10, {len(graves)} défaut(s) grave(s).")
    # 18/11/2026 : calibré sur 2 cas connus (V11 Qwen 3/10 → refus ; course Claude 6/10 avec 1 défaut discutable → accepté)
    if isinstance(note, (int, float)) and note >= 6 and len(graves) <= 1:
        return ""
    if not isinstance(note, (int, float)) and d.get("verdict") == "OK" and not graves:
        return ""
    lignes = [f"- {'GRAVE ' if x.get('grave') else ''}capture {x.get('capture')} : {x.get('description')}"
              for x in d.get("defauts", [])[:8] if isinstance(x, dict)]
    return (f"contrôle de BEAUTÉ ({juge}, note {note}/10) : le jeu fait amateur.\n" + "\n".join(lignes) +
            "\nCorrige le visuel (fiche du genre, planche quadrillée, un seul pack de sprites cohérent), refais une "
            "capture jeu_apercu, puis terminer_etape.")


MESURES_ETAT = Path.home() / ".local/state/pilote/mesures"    # 19/11/2026 : dernière mesure ✅ par projet (hors dépôt)


def _mesure_etat(name: str) -> Path:
    return MESURES_ETAT / f"{name}.json"


def _mesurable(name: str) -> bool:
    """19/11/2026 : le jeu expose-t-il déjà le contrat window.__mesure (dans son code, hors tests) ?"""
    for f in project_dir(name).rglob("*"):
        rel = f.relative_to(project_dir(name)).parts
        if (f.is_file() and f.suffix.lower() in (".js", ".mjs", ".html") and rel[0] not in JM.HORS_JEU
                and "__mesure" in f.read_text(encoding="utf-8", errors="replace")):
            return True
    return False


def _derniere_etape(name: str, sid: str) -> bool:
    """Vrai si sid est la dernière étape à faire du projet."""
    return not any(st == " " and s != sid for st, s, _ in parse_steps(read_text(pilot_path(name, "PLAN.md"))))


def _plateforme_barriere(name: str, ctx: dict) -> str:
    """Motif de refus en FIN DE PARTIE : pas de jeu_mesurer ✅ depuis la dernière modification du code.
    19/11/2026 (course V12) : (1) à E001 la barrière exigeait une mesure ✅ d'un jeu qui n'existait pas encore → Qwen
    a construit niveaux et rendu jetables en avance : elle ne s'applique plus qu'à un jeu MESURABLE (contrat __mesure
    présent), sauf à la dernière étape du projet où elle reste absolue ; (2) un code identique à celui de la dernière
    mesure ✅ (empreinte) est accepté sans re-mesure — plus de mesure redemandée pour rien au début d'une étape."""
    if not termine_la_partie(read_text(pilot_path(name, "PLAN.md")), ctx.get("sid", "")):
        return ""
    if not _derniere_etape(name, ctx.get("sid", "")) and not _mesurable(name):
        return ""
    if JM.deja_conforme(project_dir(name), _mesure_etat(name)):
        return ""
    t = JW.derniere_modif_visuelle(project_dir(name))
    for p in project_dir(name).rglob("*.js"):
        if ".git" not in p.parts and "node_modules" not in p.parts and "tests" not in p.parts:
            t = max(t, p.stat().st_mtime)
    apres = [m for m in ctx.get("jeu_mesures", []) if m["t"] >= t]
    if not apres:
        return ("FIN DE PARTIE d'un jeu de plateforme : lance `jeu_mesurer` (après ta dernière modification) et obtiens ✅ "
                "avant terminer_etape.")
    if not apres[-1]["ok"]:
        return ("ta dernière mesure est ❌ :\n" + "\n".join(f"- {x}" for x in apres[-1]["problemes"][:8]) +
                "\nCorrige la physique / l'affichage (jamais en rabotant les niveaux), relance jeu_mesurer, puis terminer_etape.")
    return ""


def _jeu_web(name: str) -> bool:
    """17/11/2026 : règle de capture — jeu / page web (index.html à la racine, ou atelier pixel), jamais film ni téléphone."""
    if JW is None or _animation(name) or _telephone(name):
        return False
    return JW.actif(project_dir(name)) or _pixel(name)


def _jeu_barriere(name: str, ctx: dict) -> str:
    """Motif de refus de terminer_etape (vide = accepté) : affichage modifié sans capture ensuite, ou capture en erreur."""
    t = JW.derniere_modif_visuelle(project_dir(name))
    if t <= ctx.get("t_debut", 0) or not JW.actif(project_dir(name)):
        return ""
    apres = [a for a in ctx.get("jeu_apercus", []) if a["t"] >= t]
    if not apres:
        return ("tu as modifié l'affichage (index.html / CSS / rendu / sprites…) sans le REGARDER depuis. Lance jeu_apercu "
                "(démarre la partie, avance, capture), regarde, corrige si besoin, puis rappelle terminer_etape.")
    if apres[-1]["erreurs"]:
        return ("ta dernière capture montre des erreurs : " + " ; ".join(apres[-1]["erreurs"][:5]) +
                ". Corrige, refais jeu_apercu, puis rappelle terminer_etape.")
    return ""


def _pixel_planches(name: str) -> bool:
    # 17/11/2026 (correction 1) : autorisation HORS du projet (~/.local/state/pilote/planches/<nom>.json) — Qwen ne peut
    # pas se l'accorder avec executer ; .pilote/atelier_pixel.json ne fait qu'activer l'atelier.
    return bool(PX) and PX.planches_permises(PX.fichier_planches(name))


# 17/11/2026 (correction 1) : outils pixel dont un « ✅ » est un progrès (comme anim_* ✅).
PIXEL_PROGRES = ("pixel_dessiner", "pixel_retoucher", "pixel_copier", "pixel_animer", "pixel_decouper",
                 "pixel_generer_planche")


def _progres_pixel(fn: str, out: str) -> bool:
    return FN_ALIASES.get(fn, fn) in PIXEL_PROGRES and isinstance(out, str) and out.startswith("✅")


def _pixel_tool(name: str, fn: str, args: dict, ctx: dict) -> str:
    if fn == "pixel_planche_etat":
        return ("Refusé : pixel_planche_etat sert seulement dans le chat. Dans Pilote, pixel_generer_planche attend la fin "
                "de la planche tout seul.")
    import atelier  # noqa: PLC0415
    espace = atelier.Espace(racine=project_dir(name), nom=name, mode="pilote", planches=_pixel_planches(name))
    t_avant = time.time() - 1
    res = atelier.executer(fn, args, espace)
    texte = str(res.get("texte", ""))
    images = [str(x) for x in (res.get("images") or [])][:4]
    if fn == "pixel_copier":   # 18/11/2026 : planche QUADRILLÉE de chaque tileset copié (leçon de la course Claude)
        try:
            import planche_grille as PG  # noqa: PLC0415
            for png in sorted(project_dir(name).rglob("*.png")):
                if ".git" in png.parts or png.stat().st_mtime < t_avant or not PG.est_tileset(png):
                    continue
                out = PG.planche(png, name)
                if out and len(images) < 4:
                    images.append(str(out))
                    texte += "\n" + PG.texte(png, out)
        except Exception as e:  # noqa: BLE001
            log.warning("[%s] planche quadrillée impossible : %s", name, e)
    if images:   # contrat de la tâche 11 : images montrées au tour suivant, rappel « pixel_voir »
        ctx["pixel"] = True
        ctx.setdefault("images_tour", []).append({"outil": fn, "images": images})
        texte += ("\n\n🖼️ " + ("1 image jointe" if len(images) == 1 else f"{len(images)} images jointes") +
                  " juste après les résultats de ce tour : " + ", ".join(Path(x).name for x in images))
    return _clip(texte)


def _captures_recentes(ctx: dict, depuis: int) -> list[str]:
    vues, out = set(), []
    for a in reversed(ctx.get("audits", [])):
        if a["seq"] > depuis and a.get("capture") and a["capture"] not in vues:
            vues.add(a["capture"])
            out.append(a["capture"])
    return list(reversed(out[:4]))


def _critique(name: str, ctx: dict, contexte: str) -> tuple[dict, str]:
    import garmin_audit  # noqa: PLC0415
    import garmin_design  # noqa: PLC0415
    code_t = _code_t(name)
    caps = [a["capture"] for a in ctx.get("audits", []) if a.get("t", 0) >= code_t and a.get("capture")]
    caps = list(dict.fromkeys(caps))[-4:] or _captures_recentes(ctx, ctx.get("ui_write", -1))
    if not caps:
        return {"disponible": False}, "Aucune capture récente : lance garmin_simuler / garmin_action d'abord."
    c = garmin_audit.critiquer([Path(x) for x in caps], garmin_design.images_maquette(project_dir(name)),
                               contexte or read_text(pilot_path(name, "OBJECTIF.md"))[:1500])
    ctx["derniere_critique"] = c
    return c, garmin_audit.texte_critique(c)


def _code_t(name: str) -> float:
    """Dernière modification du code de l'appli (hors tests), quel que soit l'outil utilisé (même un script via executer)."""
    src = project_dir(name) / "source"
    ts = [p.stat().st_mtime for p in src.rglob("*.mc") if "test" not in p.name.lower()] if src.is_dir() else []
    return max(ts, default=0.0)


def _capture_vide(chemin) -> bool:
    """Écran gris/noir uni (simulateur mort ou figé) : quelques centaines d'octets, 1 ou 2 couleurs."""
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


def _controle_visuel(name: str, ctx: dict, resume: str) -> str:
    """Barrière de terminer_etape pour un projet Garmin : '' si l'étape peut être validée, sinon le motif du refus.
    Seuls comptent les écrans vus APRÈS la dernière modification du code : un défaut sur une capture plus ancienne
    a pu être corrigé depuis."""
    code_t = _code_t(name)
    modifie = code_t > ctx.get("t_debut", 0)
    ui = ctx.get("ui_write", -1)
    apres = [a for a in ctx.get("audits", []) if a.get("t", 0) >= code_t]
    if modifie and not apres:
        return ("tu as modifié du code d'AFFICHAGE (drawText / onUpdate / couleurs) sans le revoir dans le simulateur. "
                "Lance garmin_simuler et parcours avec garmin_action CHAQUE écran touché par cette étape.")
    vides = [a for a in apres if _capture_vide(a.get("capture"))]
    if apres and len(vides) * 2 >= len(apres):
        return (f"{len(vides)} des {len(apres)} captures prises depuis ta dernière modification sont des écrans VIDES "
                f"(ex. {Path(vides[-1].get('capture') or '?').name}) : le simulateur était mort ou figé, tu n'as donc RIEN vérifié. "
                "Relance garmin_simuler, attends que l'appli s'affiche, et refais le parcours : une capture vide ne prouve rien.")
    fautifs = {}
    for a in apres:
        if a.get("mesure"):
            fautifs[a.get("capture")] = a   # garde le dernier contrôle de chaque capture
    mauvais = [a for a in fautifs.values() if a.get("defauts")]
    if mauvais:
        a = mauvais[-1]
        return ("le CONTRÔLE MESURÉ de mise en page a trouvé des défauts visibles sur "
                f"{len(mauvais)} écran(s) vu(s) pendant cette étape — une étape ne se valide pas avec un écran cassé. "
                f"Dernier : {Path(a['capture']).name} → " + " ; ".join(a["defauts"][:6]) +
                (f" (capture annotée : {a['annotee']})" if a.get("annotee") else "") +
                ". Corrige le code d'affichage, relance garmin_simuler, revisite ces écrans.")
    if (modifie or ui >= 0) and ctx.get("refus_critique", 0) < 2:
        c, texte = _critique(name, ctx, resume)
        _trace_juge(name, ctx, c)
        if c.get("disponible") and c.get("verdict") == "A_CORRIGER":
            ctx["refus_critique"] = ctx.get("refus_critique", 0) + 1
            return ("le SECOND REGARD (autre modèle de vision) juge l'affichage à corriger :\n" + texte +
                    "\nCorrige les défauts GRAVES, revisite les écrans au simulateur, puis rappelle terminer_etape.")
    return ""


TOURS_APRES_REFUS = 8      # 19/11/2026 : un refus de terminer_etape laisse toujours au moins 8 tours pour corriger


def _garantir_tours(ctx: dict, motif: str, n: int = TOURS_APRES_REFUS) -> None:
    """19/11/2026 (course V12, E005) : le contrôle de mesure a refusé terminer_etape au DERNIER tour (réserve de tours
    bonus épuisée) → « aucune conclusion », 34 min de travail annulées sans que Qwen ait pu réagir. Un refus de
    barrière garantit désormais n tours restants (dans la limite de TOURS_PLAFOND_ABSOLU) et son motif est gardé pour
    le journal et l'essai suivant."""
    ctx["dernier_refus"] = motif[:300]
    if "tour" not in ctx or "max_rounds" not in ctx:
        return
    restants = ctx["max_rounds"] + ctx.get("bonus_tours", 0) - ctx["tour"] - 1
    plafond = TOURS_PLAFOND_ABSOLU + 2 * n - ctx["max_rounds"] - ctx.get("bonus_tours", 0)
    if restants < n and plafond > 0:
        ctx["bonus_tours"] = ctx.get("bonus_tours", 0) + min(n - restants, plafond)


class StepEnd(Exception):
    def __init__(self, outcome: str, resume: str = "", passation: str = ""):
        super().__init__(outcome)
        # 16/11/2026 : « passation »: null envoyé par Qwen faisait planter _fin_decoupe (.strip() sur None)
        self.outcome, self.resume, self.passation = outcome, resume or "", passation or ""


class StepAborted(Exception):
    """Project paused/stopped by the user mid-step."""


def _clip(text: str, limit: int = MAX_TOOL_OUTPUT) -> str:
    if len(text) <= limit:
        return text
    head, tail = limit * 6 // 10, limit * 3 // 10
    return f"{text[:head]}\n\n[... {len(text) - head - tail} caractères omis ...]\n\n{text[-tail:]}"


def _safe_path(name: str, rel: str, writing: bool = False) -> Path:
    root = project_dir(name).resolve()
    p = (root / (rel or ".")).resolve()
    if p != root and root not in p.parents:
        raise ValueError(f"chemin hors du projet refusé : {rel}")
    parts = p.relative_to(root).parts
    if parts and parts[0] == ".git":
        raise ValueError("accès direct à .git refusé")
    if writing and parts and parts[0] == PILOT_DIR:
        raise ValueError(f"{PILOT_DIR}/ est géré par le pilote : utilise modifier_plan / mettre_a_jour_plan (PLAN.md) "
                         "ou modifier_passation (ETAT.md)")
    return p


_rea_ops: list[dict] | None = None


def _resolve_refs(node, components, seen=frozenset()):
    if isinstance(node, list):
        return [_resolve_refs(x, components, seen) for x in node]
    if not isinstance(node, dict):
        return node
    ref = node.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
        key = ref.rsplit("/", 1)[-1]
        if key in seen or key not in components:
            return {"type": "object"}
        return _resolve_refs({**components[key], **{k: v for k, v in node.items() if k != "$ref"}},
                             components, seen | {key})
    return {k: _resolve_refs(v, components, seen) for k, v in node.items() if k != "title"}


def _rea_catalog() -> list[dict]:
    global _rea_ops
    if _rea_ops is None:
        spec = requests.get(f"{REA_URL}/openapi.json", timeout=20).json()
        comps = spec.get("components", {}).get("schemas", {})
        ops = []
        for path, methods in spec["paths"].items():
            for method, op in methods.items():
                schema = op.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema", {})
                ops.append({"nom": path.strip("/"), "path": path, "method": method,
                            "description": (op.get("description") or op.get("summary") or "")[:400],
                            "parametres": _resolve_refs(schema, comps)})
        _rea_ops = ops
    return _rea_ops


def _rea_search(query: str) -> str:
    words = set(re.findall(r"[a-z0-9]+", query.lower()))
    scored = []
    for op in _rea_catalog():
        name_words = set(op["nom"].split("_"))
        hay = set(re.findall(r"[a-z0-9]+", op["description"].lower()))
        score = 3 * len(words & name_words) + len(words & hay) + (5 if op["nom"] in query.lower() else 0)
        if score:
            scored.append((score, op))
    scored.sort(key=lambda x: -x[0])
    found = [{k: op[k] for k in ("nom", "description", "parametres")} for _, op in scored[:5]]
    return json.dumps(found, ensure_ascii=False) if found else "Aucun outil REA ne correspond, essaie d'autres mots-clés (en anglais)."


def _rea_call(tool: str, params: dict) -> str:
    tool = tool.removeprefix("tool_").removesuffix("_post").strip("/")
    op = next((o for o in _rea_catalog() if o["nom"] == tool), None)
    if op is None:
        return f"Outil REA inconnu : {tool}. Utilise rea_chercher."
    r = requests.request(op["method"], f"{REA_URL}{op['path']}", json=params or {}, timeout=900,
                         headers={"Authorization": f"Bearer {_rea_cle()}"})
    return r.text


def _web_search(query: str) -> str:
    r = requests.get(SEARXNG_URL, params={"q": query, "format": "json"}, timeout=30)
    results = r.json().get("results", [])[:8]
    if not results:
        return "Aucun résultat."
    return "\n\n".join(f"{x.get('title', '')}\n{x.get('url', '')}\n{(x.get('content') or '')[:400]}" for x in results)


def _read_web_page(url: str) -> str:
    if not url.startswith(("http://", "https://")):
        return "Adresse invalide (http:// ou https:// attendu)."
    r = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0 (Pilote local)"})
    text = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", r.text)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    return _clip(re.sub(r"\s+", " ", text).strip(), 10_000)


def _run_command(name: str, command: str, delay: int, ctx: dict | None = None) -> str:   # ctx : 17/11/2026
    delay = max(5, min(int(delay or 300), 900))
    try:
        # 12/11 : copie BRUTE du rapport node:test dans un fichier, même si Qwen filtre la sortie (| grep | head) :
        # Pilote en tire les « 🎯 ÉCHECS CIBLÉS » (fichier:ligne, attendu/obtenu) que le filtre aurait cachés.
        # 13/11 : la commande tourne dans le bac à sable (bac_a_sable.py). Son /tmp = /tmp/pilote-bac/<projet> côté machine.
        if _BAC_PANNE:
            return f"Refusé : le bac à sable du terminal ne tient pas ({_BAC_PANNE}). Commande non lancée ; signale le blocage."
        tap_dedans = f"/tmp/pilote-{name}.tap"
        node_opts = (os.environ.get("NODE_OPTIONS", "") + " --test-reporter=tap "
                     f"--test-reporter-destination=stdout --test-reporter=tap --test-reporter-destination={tap_dedans}").strip()
        try:
            ligne, tmp_bac = bac_a_sable.commande(name, project_dir(name), command, {"NODE_OPTIONS": node_opts})
        except Exception as e:   # un contrôle qui ne comprend pas refuse : jamais d'exécution sans bac à sable
            log.error("[%s] bac à sable impossible : %s", name, e)
            return f"Refusé : bac à sable impossible ({e}). Commande non lancée."
        tap = tmp_bac / f"pilote-{name}.tap"
        tap.unlink(missing_ok=True)
        p = subprocess.run(ligne, cwd=project_dir(name), capture_output=True, text=True, timeout=delay)
        brut = tap.read_text(errors="replace") if tap.exists() else ""
        # 17/11/2026 : ctx → GD garde le dernier nombre d'échecs de l'étape (consigne « les tests sont-ils faux ? »)
        cible = (GD.echecs_cibles(brut, project_dir(name), ctx=ctx) if "not ok" in brut else
                 GD.echecs_cibles(f"{p.stdout}\n{p.stderr}", project_dir(name), ctx=ctx) if p.returncode else "")
        memoire = ""
        if p.returncode in (137, 143, -9, -15):   # 21/11/2026 : arrêtée par le plafond mémoire du bac à sable
            # 14/12/2026 : message explicite (plafond FIXE, découper) + compteur par étape + ntfy à l'admin dès le 2e —
            # Qwen avait tourné 18 h en tuant des pytest « fantômes » sans comprendre que le mur ne bougerait pas.
            n_oom = _compter_oom(name) if ctx is not None else 0
            memoire = (f"⛔ COMMANDE ARRÊTÉE : elle a dépassé le plafond mémoire du bac à sable "
                       f"({bac_a_sable.PLAFOND_MEMOIRE} de RAM + {bac_a_sable.PLAFOND_SWAP} de swap). Ce plafond est FIXE "
                       "(il protège Halogen) : relancer la même commande, ou tuer d'autres processus, n'y changera rien. "
                       "Réduis la mémoire de la commande : corrige l'erreur (image géante, échelle fausse, boucle) OU "
                       "DÉCOUPE le travail (ex. tests lancés fichier par fichier / dossier par dossier au lieu de toute "
                       "la suite d'un coup).\n")
            if n_oom >= 3:
                memoire += (f"C'est la {n_oom}e commande tuée sur cette étape : si tu ne peux pas découper, "
                            "appelle signaler_blocage avec la raison.\n")
            if n_oom == 2:
                _alerte_admin(f"⚠️ Pilote : {name} heurte le plafond mémoire",
                              f"2 commandes tuées pour mémoire sur l'étape en cours ({command[:120]}).")
        return _clip(f"{memoire}{cible}code de sortie : {p.returncode}\n--- stdout ---\n{p.stdout}\n--- stderr ---\n{p.stderr}")
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        return _clip(f"DÉLAI DÉPASSÉ ({delay}s), commande interrompue.\n{out}")


def _update_plan(name: str, content: str, ctx: dict) -> str:
    old_plan = read_text(pilot_path(name, "PLAN.md"))
    content, restored = restore_condensed_parts(content, old_plan)
    if not parse_steps(content):
        return "Refusé : aucune étape au format `- [ ] E001 — ...` trouvée."
    dups = duplicate_step_ids(content)
    if dups:
        return f"Refusé : identifiants d'étape en double ({', '.join(sorted(set(dups))[:10])}). Chaque identifiant doit être unique."
    old_steps = parse_steps(old_plan)
    new_ids = {sid for _, sid, _ in parse_steps(content)}
    old_done = {sid for state, sid, _ in old_steps if state == "x"}
    missing = old_done - new_ids
    if missing:
        return f"Refusé : le nouveau plan supprime des étapes déjà terminées ({', '.join(sorted(missing)[:10])}). Garde-les."
    # Hors (re)planification, un affinage ne doit pas faire disparaître une partie du travail restant.
    lost = [sid for state, sid, _ in old_steps if state != "x" and sid not in new_ids and sid != ctx.get("sid")]
    todo_old = sum(1 for state, _, _ in old_steps if state != "x")
    if not ctx["planning"] and lost:   # une étape restante (ajoutée par l'utilisateur, souvent) ne disparaît JAMAIS en douce
        return (f"Refusé : ce plan supprime ou renumérote des étapes restantes ({', '.join(lost[:8])}). "
                "Tu peux AJOUTER des étapes ou découper TON étape en cours, mais garde chaque autre étape non terminée "
                "avec son identifiant et son sens (lis .pilote/PLAN.md pour le plan complet). "
                "Si une étape te semble vraiment inutile, dis-le dans la passation : l'utilisateur décidera.")
    if not ctx["planning"] and len(lost) > max(3, todo_old // 10):
        return (f"Refusé : ce plan ferait disparaître {len(lost)} étapes restantes ({', '.join(lost[:8])}…). "
                "Garde toutes les étapes non terminées (la vue du plan qu'on te montre est condensée : lis "
                ".pilote/PLAN.md pour le plan complet). Pour réduire vraiment le plan, appelle demander_replanification.")
    for sid in old_done:
        content = set_step_state(content, sid, "x")
    write_text(pilot_path(name, "PLAN.md"), content)
    steps = parse_steps(content)
    todo = sum(1 for s, _, _ in steps if s == " ")
    note = f" (parties condensées restaurées depuis le plan complet : {', '.join(restored)})" if restored else ""
    return f"Plan enregistré : {len(steps)} étapes, dont {todo} à faire.{note}"


# ── 16/11/2026 (admin) : « Qwen n'écrit que la différence » (conceptions/2026-11-16-ecrire-seulement-la-difference.md) ──
# Speedtest Pic & Plume : ~224 000 jetons générés pour ~60 000 utiles, surtout à RETAPER du texte existant (passation
# complète à chaque étape, plan complet, ancien passage de remplacer_dans_fichier). Lire est presque gratuit, recopier
# coûte autant qu'écrire : ces trois outils ne demandent que la différence.
_ACTIONS_PLAN = {"remplacer": "remplacer", "replace": "remplacer", "remplace": "remplacer",
                 "inserer_apres": "inserer_apres", "insérer_après": "inserer_apres", "insert_after": "inserer_apres",
                 "inserer_avant": "inserer_avant", "insérer_avant": "inserer_avant", "insert_before": "inserer_avant",
                 "supprimer": "supprimer", "delete": "supprimer", "remove": "supprimer", "supprime": "supprimer"}
_CLES_OP_PLAN = {"op": "action", "type": "action", "step": "etape", "étape": "etape", "id": "etape", "sid": "etape",
                 "lines": "lignes", "ligne": "lignes", "contenu": "lignes", "content": "lignes", "texte": "lignes"}


def _lignes_plan(v) -> list[str]:
    """« lignes » d'une opération de modifier_plan : texte (une ligne par étape) ou liste ; lignes vides de bord retirées."""
    if v is None:
        return []
    if isinstance(v, list):
        v = "\n".join(str(x) for x in v)
    lignes = str(v).splitlines()
    while lignes and not lignes[0].strip():
        lignes.pop(0)
    while lignes and not lignes[-1].strip():
        lignes.pop()
    return lignes


def _modifier_plan(name: str, operations, ctx: dict) -> str:
    """modifier_plan : applique les opérations sur PLAN.md puis passe par _update_plan (EXACTEMENT les mêmes contrôles
    que mettre_a_jour_plan). Tout ou rien : une opération refusée → aucune modification enregistrée."""
    rien = " Aucune modification enregistrée."
    if isinstance(operations, str):
        try:
            operations = json.loads(operations)
        except ValueError:
            return "Refusé : operations doit être une liste d'objets {action, etape, lignes}." + rien
    if isinstance(operations, dict):
        operations = [operations]
    if not isinstance(operations, list) or not operations:
        return "Refusé : aucune opération (operations = liste d'objets {action, etape, lignes})." + rien
    plan = read_text(pilot_path(name, "PLAN.md"))
    if not parse_steps(plan):
        return "Refusé : il n'y a pas encore de plan. Écris le plan initial avec mettre_a_jour_plan."
    lignes, faits = plan.splitlines(), []
    for i, op in enumerate(operations, 1):
        if not isinstance(op, dict):
            return f"Refusé (opération {i}) : chaque opération est un objet {{action, etape, lignes}}." + rien
        op = {_CLES_OP_PLAN.get(k, k): v for k, v in op.items()}
        action = _ACTIONS_PLAN.get(str(op.get("action") or "").strip().lower().replace(" ", "_").replace("-", "_"))
        if not action:
            return (f"Refusé (opération {i}) : action « {op.get('action')} » inconnue (remplacer, inserer_apres, "
                    "inserer_avant, supprimer)." + rien)
        sid = str(op.get("etape") or "").strip().upper()
        idx = next((j for j, l in enumerate(lignes) if (s := parse_steps(l)) and s[0][1] == sid), None)
        if idx is None:
            return f"Refusé (opération {i}) : l'étape « {sid or '(vide)'} » n'existe pas dans le plan (lis .pilote/PLAN.md)." + rien
        etat = parse_steps(lignes[idx])[0][0]
        nouvelles = _lignes_plan(op.get("lignes"))
        if action in ("remplacer", "supprimer") and etat == "x":
            return (f"Refusé (opération {i}) : {sid} est terminée (cochée) : une étape terminée ne se remplace ni ne se "
                    "supprime. Pour ajouter du travail, insère une nouvelle étape après elle." + rien)
        if action != "supprimer" and not nouvelles:
            return (f"Refusé (opération {i}) : « lignes » est vide pour « {action} » (pour retirer une étape : action "
                    "supprimer)." + rien)
        if action == "remplacer":
            lignes[idx:idx + 1] = nouvelles
        elif action == "supprimer":
            del lignes[idx]
        elif action == "inserer_apres":
            lignes[idx + 1:idx + 1] = nouvelles
        else:
            lignes[idx:idx] = nouvelles
        faits.append(f"{action} {sid}" + (f" ({len(nouvelles)} ligne(s))" if nouvelles else ""))
    res = _update_plan(name, "\n".join(lignes) + "\n", ctx)
    if res.startswith("Refusé"):
        return res + rien
    return f"{res} Opérations appliquées : {', '.join(faits)}."


_TITRE_SECTION = re.compile(r"^##(?!#)\s+(.*?)\s*$")


def _cle_section(titre: str) -> str:
    """Comparaison des titres : « ## » facultatif, casse, espaces de bord et ACCENTS ignorés (correction 1, 16/11/2026)."""
    import unicodedata  # noqa: PLC0415
    t = str(titre or "").strip()
    t = t[2:] if t.startswith("##") and not t.startswith("###") else t
    t = "".join(c for c in unicodedata.normalize("NFKD", t) if not unicodedata.combining(c))
    return " ".join(t.split()).casefold()


def _sections_passation(texte: str) -> tuple[list[str], list[list]]:
    """(préambule, [[titre, lignes du corps], …]) ; un « ## » dans un bloc de code ``` n'est pas un titre."""
    pre, secs, bloc = [], [], False
    for l in texte.splitlines():
        if l.lstrip().startswith(("```", "~~~")):
            bloc = not bloc
        m = None if bloc else _TITRE_SECTION.match(l)
        if m:
            secs.append([m.group(1), []])
        else:
            (secs[-1][1] if secs else pre).append(l)
    return pre, secs


def _sans_vides_de_fin(lignes: list[str]) -> list[str]:
    lignes = list(lignes)
    while lignes and not lignes[-1].strip():
        lignes.pop()
    return lignes


LIMITE_SECTION = int(os.environ.get("PILOTE_LIMITE_SECTION", "1500"))   # 17/11/2026 : repère de taille d'une section de passation


def _modifier_passation(name: str, section: str, contenu, mode: str) -> str:
    """modifier_passation : retouche UNE section `## …` de .pilote/ETAT.md (remplacer / ajouter / supprimer)."""
    mode = {"": "remplacer", "replace": "remplacer", "remplace": "remplacer", "ajout": "ajouter", "append": "ajouter",
            "add": "ajouter", "ajoute": "ajouter", "delete": "supprimer", "remove": "supprimer", "supprime": "supprimer",
            "suppression": "supprimer"}.get(str(mode or "").strip().lower(), str(mode or "").strip().lower())
    if mode not in ("remplacer", "ajouter", "supprimer"):
        return f"Refusé : mode « {mode} » inconnu (remplacer, ajouter ou supprimer)."
    cle = _cle_section(section)
    if not cle:
        return "Refusé : section vide. Donne le titre de la section (ex. « PROCHAINE ÉTAPE — mode d'emploi »)."
    if mode != "supprimer" and contenu is None:
        return "Refusé : contenu manquant (pour retirer la section : mode « supprimer »)."
    chemin = pilot_path(name, "ETAT.md")
    pre, secs = _sections_passation(read_text(chemin) if chemin.exists() else "")
    trouve = next((s for s in secs if _cle_section(s[0]) == cle), None)
    if trouve is None:   # correction 1 : un PRÉFIXE suffit s'il désigne une seule section (« PROCHAINE ÉTAPE »)
        candidates = [s for s in secs if _cle_section(s[0]).startswith(cle)]
        if len(candidates) > 1:
            return (f"Refusé : « {section} » correspond à plusieurs sections : "
                    + " ; ".join(f"« {s[0]} »" for s in candidates) + ". Donne le titre complet.")
        trouve = candidates[0] if candidates else None
    corps = str(contenu or "").strip("\n").splitlines()
    if corps and _TITRE_SECTION.match(corps[0]) and _cle_section(corps[0]) in (cle, _cle_section(trouve[0]) if trouve else cle):
        corps = corps[1:]                              # titre recopié en tête du contenu : on ne le double pas
    titre = trouve[0] if trouve else str(section).strip().lstrip("#").strip()
    if mode == "supprimer":
        if not trouve:
            verbe = "introuvable : rien à supprimer"
        else:
            secs.remove(trouve)
            verbe = "supprimée"
    elif trouve:
        trouve[1] = corps if mode == "remplacer" else _sans_vides_de_fin(trouve[1]) + corps
        verbe = "remplacée" if mode == "remplacer" else "complétée"
    else:
        # la section PROCHAINE ÉTAPE reste la DERNIÈRE (règle de la passation) : une nouvelle section se place avant elle
        pos = len(secs) - 1 if secs and _cle_section(secs[-1][0]).startswith("prochaine etape") else len(secs)
        secs.insert(pos, [titre, corps])
        verbe = "créée"
    if verbe.startswith("introuvable"):
        liste = "\n".join(f"- {s[0]}" for s in secs) or "(aucune section)"
        return f"Section « {titre} » introuvable : rien à supprimer. Sections de la passation :\n{liste}"
    morceaux = ["\n".join(_sans_vides_de_fin(pre))] if _sans_vides_de_fin(pre) else []
    morceaux += ["\n".join([f"## {t}", *_sans_vides_de_fin(c)]) for t, c in secs]
    write_text(chemin, "\n\n".join(morceaux).strip("\n") + "\n")
    liste = "\n".join(f"- {t} ({len([l for l in c if l.strip()])} lignes)" for t, c in secs) or "(aucune section)"
    msg = f"Passation mise à jour : section « {titre} » {verbe}. Sections de .pilote/ETAT.md :\n{liste}"
    taille = len(str(contenu or ""))
    if taille > LIMITE_SECTION:   # 17/11/2026 : accepté (déjà écrit), mais signalé pour les suivantes
        msg += (f"\n⚠️ Section longue ({taille} caractères, repère : {LIMITE_SECTION}). Les prochaines fois : 15 lignes au plus, "
                "des pointeurs `fichier:lignes` au lieu de recopier du code ou du texte.")
    return msg


# Correction 1 (16/11/2026) : texte provisoire écrit par common.create_project dans ETAT.md
_TEXTE_PROVISOIRE = ("Projet pas encore commencé", "Projet d'animation pas encore commencé")


def _passation_oubliee(name: str, ctx: dict) -> str:
    """terminer_etape (ok) sans passation : refus UNE fois par étape si la passation n'a visiblement pas été tenue —
    en planification, ETAT.md sans aucune section `##` ; hors planification, ETAT.md identique au dernier commit."""
    if ctx.get("refus_passation"):
        return ""
    etat = read_text(pilot_path(name, "ETAT.md")) if pilot_path(name, "ETAT.md").exists() else ""
    if ctx.get("planning"):
        oubli = not _sections_passation(etat)[1]
    else:
        r = git(name, "show", "HEAD:.pilote/ETAT.md")
        oubli = r.returncode == 0 and r.stdout == etat
    if not oubli:
        return ""
    ctx["refus_passation"] = True
    return ("Refusé (passation) : la passation (.pilote/ETAT.md) n'a pas été mise à jour pendant cette mission, or c'est la "
            "SEULE mémoire de la prochaine session. Mets-la à jour avec modifier_passation (sections concernées + "
            "« PROCHAINE ÉTAPE — mode d'emploi »), ou fournis le paramètre passation s'il s'agit de la toute première "
            "passation du projet, puis rappelle terminer_etape. (Si elle est vraiment déjà à jour, rappelle simplement "
            "terminer_etape : ce refus n'a lieu qu'une fois.)")


def _retirer_texte_provisoire(name: str) -> None:
    """Fin de planification : le texte provisoire de common.py, resté en tête d'ETAT.md hors section, est retiré."""
    chemin = pilot_path(name, "ETAT.md")
    if not chemin.exists():
        return
    texte = read_text(chemin)
    pre, secs = _sections_passation(texte)
    if not any(l.strip().startswith(_TEXTE_PROVISOIRE) for l in pre):
        return
    pre = [l for l in pre if not l.strip().startswith(_TEXTE_PROVISOIRE)]
    morceaux = ["\n".join(_sans_vides_de_fin(pre)).strip("\n")] if "".join(pre).strip() else []
    morceaux += ["\n".join([f"## {t}", *_sans_vides_de_fin(c)]) for t, c in secs]
    write_text(chemin, ("\n\n".join(morceaux).strip("\n") + "\n") if morceaux else "")


def _empreinte(p: Path) -> str:
    import hashlib  # noqa: PLC0415
    return hashlib.sha1(p.read_bytes()).hexdigest()


def _noter_vu(ctx: dict, p: Path) -> None:
    """Mémorise le contenu « vu » par Qwen (lecture ou écriture) : remplacer_lignes refuse si le fichier a changé depuis."""
    try:
        ctx.setdefault("empreintes", {})[str(p)] = _empreinte(p)
    except OSError:
        pass


def _arg_entier(args: dict, *cles: str):
    for k in cles:
        if args.get(k) not in (None, ""):
            return int(args[k])
    return None


EXTRAIT_MAX = 40   # remplacer_lignes : au-delà, l'extrait montre le début et la fin de la zone


def _remplacer_lignes(name: str, args: dict, ctx: dict) -> str:
    chemin = args["chemin"]
    p = _safe_path(name, chemin, writing=True)
    if not p.is_file():
        return f"Refusé : {chemin} n'existe pas (pour créer un fichier : ecrire_fichier)."
    if "nouveau" in args:
        nouveau = args["nouveau"]
    elif "contenu" in args:
        nouveau = args["contenu"]
    else:
        raise KeyError("nouveau")
    if nouveau is None:   # correction 1 (16/11/2026) : null n'est pas une suppression implicite
        return "Refusé : nouveau manquant ; donne une chaîne vide pour supprimer les lignes."
    try:
        debut = _arg_entier(args, "debut", "debut_ligne", "ligne_debut", "start", "start_line", "de")
        fin = _arg_entier(args, "fin", "fin_ligne", "ligne_fin", "end", "end_line", "a")
    except (TypeError, ValueError):
        return "Refusé : debut et fin doivent être des numéros de ligne entiers."
    if debut is None:
        raise KeyError("debut")
    if fin is None:
        raise KeyError("fin")
    data = p.read_bytes()
    vu = (ctx.get("empreintes") or {}).get(str(p))
    if vu and vu != _empreinte(p):
        return ("Refusé : le fichier a changé depuis ta dernière lecture (commande, script…) : relis les lignes concernées "
                "(lire_fichier ou grep -n) avant de les remplacer.")
    texte = data.decode("utf-8")
    lignes = texte.splitlines(keepends=True)     # même découpage que lire_fichier : mêmes numéros
    n = len(lignes)
    if not (1 <= debut <= n + 1) or not (debut - 1 <= fin <= n):
        return (f"Refusé : lignes {debut}-{fin} hors du fichier ({n} lignes). debut va de 1 à {n + 1} (n + 1 = ajout en "
                f"fin), fin de debut - 1 (insertion) à {n}.")
    nl = "\r\n" if "\r\n" in texte else "\n"
    nouv = str(nouveau or "").splitlines(keepends=True)
    if nouv and not nouv[-1].endswith(("\n", "\r")):
        nouv[-1] += nl
    sans_fin = n > 0 and not lignes[-1].endswith(("\n", "\r"))   # fichier sans retour à la ligne final : on le garde ainsi
    if sans_fin and nouv and fin == n:
        if debut == n + 1:
            lignes[-1] += nl
        nouv[-1] = nouv[-1].rstrip("\r\n")
    resultat = lignes[:debut - 1] + nouv + lignes[fin:]
    p.write_bytes("".join(resultat).encode("utf-8"))
    _noter_vu(ctx, p)
    ctx["last_write"] = ctx["seq"]
    _note_ui(ctx, chemin, str(nouveau or ""))
    ancien_nb, nouv_nb = fin - debut + 1, len(nouv)
    decalage = nouv_nb - ancien_nb
    if ancien_nb == 0:
        quoi = f"{nouv_nb} ligne(s) insérée(s) " + ("en fin de fichier" if debut == n + 1 else f"avant l'ancienne ligne {debut}")
    elif nouv_nb == 0:
        quoi = f"lignes {debut}-{fin} supprimées ({ancien_nb} ligne(s))"
    else:
        quoi = f"lignes {debut}-{fin} remplacées ({ancien_nb} → {nouv_nb} lignes)"
    if fin >= n:
        decal = ""
    elif decalage:
        decal = (f" Les lignes suivantes sont décalées de {decalage:+d} (l'ancienne ligne {fin + 1} est maintenant la "
                 f"ligne {fin + 1 + decalage}) : pour une autre modification APRÈS la ligne {fin}, ajoute {decalage:+d} "
                 f"aux numéros que tu avais vus (les lignes au-dessus de {debut} ne bougent pas).")
    else:
        decal = " Numéros des lignes suivantes inchangés."
    finales = "".join(resultat).splitlines()
    a, b = max(1, debut - 2), min(len(finales), debut + max(nouv_nb, 1) - 1 + 2)
    numeros = list(range(a, b + 1))
    if len(numeros) > EXTRAIT_MAX:
        numeros = numeros[:EXTRAIT_MAX // 2] + [None] + numeros[-EXTRAIT_MAX // 2:]
    extrait = "\n".join(f"      [… {b - a + 1 - EXTRAIT_MAX} lignes …]" if i is None else f"{i:5}| {finales[i - 1][:500]}"
                        for i in numeros)
    return (f"Modifié : {chemin} — {quoi}.{decal} Le fichier a maintenant {len(finales)} lignes.\n"
            + (extrait or "(fichier vide)"))


def _profile_rules(key: str, film: bool = False) -> str:
    p = PROFILES[key]
    if film:   # films d'animation : texte et fourchettes d'avant le 18/11/2026
        return (f"Profil {p['label']} : nombre d'étapes visé : {PROFILS_FILM[key]['etapes']}, plan {p['plan']}.\n"
                f"{PLAN_FORMAT}\n{PLAN_STYLE[p['plan']]}")
    return (f"Profil {p['label']} : {p['ouvrage']}. Étapes : {p['etapes']} — un MAXIMUM conseillé, pas un nombre à "
            f"atteindre ; plan {p['plan']}.\n"
            f"LE MOINS D'ÉTAPES POSSIBLE, chacune livre quelque chose de vérifiable : {TAILLE_ETAPE}. Ne découpe pas pour "
            "remplir une fourchette ; dans le doute vise bas, tu pourras ajouter ou découper des étapes en cours de route.\n"
            f"{PLAN_FORMAT}\n{PLAN_STYLE[p['plan']]}")


def _inspiration(outil: str, charge: dict) -> str:
    """Appelle le serveur local « Inspiration » (pont mcpo :8024). La clé est lue AU MOMENT de l'appel et n'est jamais
    écrite dans un journal. Serveur muet ou en erreur → message clair : la planification continue sans lui."""
    panne = ("Serveur d'inspiration indisponible ({}) : continue SANS lui — estime l'ampleur d'après l'objectif "
             "(recherche_web si besoin) et écris le plan.")
    try:
        ligne = next((l for l in INSPIRATION_CLE.read_text(encoding="utf-8").splitlines() if l.strip()), "")
        cle = ligne.split("=", 1)[1].strip() if "=" in ligne else ligne.strip()
    except OSError:
        cle = ""
    if not cle:
        return panne.format("clé d'accès illisible")
    try:
        r = requests.post(f"{INSPIRATION_URL}/{outil}", json=charge, headers={"Authorization": f"Bearer {cle}"},
                          timeout=60 if outil.startswith("jeux_reference") else 20)
    except requests.RequestException as e:
        return panne.format(type(e).__name__)       # jamais str(e) ni la requête : rien de sensible dans les journaux
    if r.status_code != 200:
        return panne.format(f"HTTP {r.status_code}")
    try:
        data = r.json()
    except ValueError:
        data = r.text
    return _clip(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False))


def _demander_regroupement(status: dict, raison: str) -> None:
    """La prochaine session sera une re-planification « regroupement » (fusion des étapes restantes)."""
    status["replanifier"] = True
    status["replan_mode"] = "regroupement"
    status["replan_raison"] = str(raison or "").strip()[:600] or "étapes restantes trop fines"


def _set_profile(name: str, ctx: dict, value: str, reason: str, initial: bool) -> str:
    try:
        key = normalize_profile(value)
    except ValueError as e:
        return f"Refusé : {e}"
    if key == "automatique":
        return "Refusé : choisis un profil précis."
    status = load_status(name)
    current = status.get("profil") or "projet"
    film = bool(status.get("animation"))
    descente = False
    if not initial and current != AUTO and PROFILE_ORDER.index(key) <= PROFILE_ORDER.index(current):
        if film:   # films : comportement d'avant le 18/11/2026
            return (f"Refusé : le profil actuel est {PROFILES[current]['label']}. Tu peux seulement monter "
                    f"(seul l'utilisateur peut descendre).")
        if key == current:
            return (f"Refusé : le profil est déjà {PROFILES[current]['label']}. Pour regrouper les étapes restantes sans "
                    "changer de profil, appelle regrouper_plan.")
        # 18/11/2026 (admin) : Qwen peut DESCENDRE de profil → les étapes restantes seront regroupées.
        if not ctx["planning"] and status.get("regroupements", 0) >= REGROUPEMENTS_MAX:
            return (f"Refusé : le plan a déjà été regroupé {REGROUPEMENTS_MAX} fois dans ce projet. Continue avec le plan "
                    "actuel ; si une étape est inutile, dis-le dans la passation : l'utilisateur décidera.")
        descente = True
    status["profil"] = key
    # During planning the plan being written follows the new profile directly; otherwise replan next step.
    status["replanifier"] = not ctx["planning"]
    if not ctx["planning"]:
        status.pop("replan_mode", None)
        status.pop("replan_raison", None)
    if descente and not ctx["planning"]:
        _demander_regroupement(status, f"profil descendu de {PROFILES[current]['label']} à {PROFILES[key]['label']} par Qwen : {reason}")
        status["regroupements"] = status.get("regroupements", 0) + 1
    save_status(name, status)
    ctx["profile"] = key
    old = "Automatique" if current == AUTO else PROFILES.get(current, PROFILES["projet"])["label"]
    append_journal(name, f"Profil : {old} → {PROFILES[key]['label']} (choisi par Qwen) : {reason}")
    nxt = ("Écris maintenant le plan selon ces règles." if ctx["planning"] else
           "Les étapes restantes seront regroupées à la session suivante ; termine d'abord ta mission en cours." if descente else
           "Le plan sera revu à l'étape suivante ; termine d'abord ta mission en cours.")
    return f"Profil enregistré : {PROFILES[key]['label']}.\n{_profile_rules(key, film)}\n{nxt}"


def _reading_gap(name: str, ctx: dict) -> str:
    rule = READING[project_reading(load_status(name))]["exige"]
    last_write, last_exec, last_diff = ctx.get("last_write", -1), ctx.get("last_exec", -1), ctx.get("last_diff", -1)
    if last_exec < 0:
        return "tu n'as lancé aucun test pendant cette étape."
    if rule in ("tests_apres_modif", "tests_et_diff_apres_modif") and last_exec < last_write:
        if ctx.get("verif_proportionnee"):   # 18/11/2026 : étape ordinaire d'un projet logiciel (pas une fin de partie)
            return "tu as modifié des fichiers APRÈS ton dernier lancement de tests : relance les tests concernés par cette étape."
        return "tu as modifié des fichiers APRÈS ton dernier lancement de tests : relance la suite complète."
    if rule == "tests_et_diff_apres_modif" and last_diff < last_write:
        return "tu n'as pas relu le diff (`git diff`) depuis ta dernière modification."
    return ""


UI_RE = re.compile(r"drawText|onUpdate|fillRectangle|fillRoundedRectangle|drawLine|drawArc|fillCircle|setColor|"
                   r"getFontHeight|FONT_|TEXT_JUSTIFY|\bdc\b")


def _note_ui(ctx: dict, chemin: str, texte: str) -> None:
    if chemin.endswith(".mc") and "test" not in Path(chemin).name.lower() and UI_RE.search(texte):
        ctx["ui_write"] = ctx["seq"]


def _normalize_args(args: dict) -> dict:
    out = {}
    for k, v in args.items():
        k2 = ARG_ALIASES.get(k, k)
        if k2 not in ("ancien", "nouveau", "chemin", "contenu"):   # noms déformés vus chez Qwen : "newouveau", "nouvea", "old_str"…
            kl = k2.lower()
            if kl.startswith(("nouv", "newo", "new_", "repl")) or kl in ("new", "nouveau_texte"):
                k2 = "nouveau"
            elif kl.startswith(("anc", "old", "orig", "sear")):
                k2 = "ancien"
        out.setdefault(k2, v)
    return out


def execute_tool(name: str, fn: str, args: dict, ctx: dict | None = None) -> str:
    ctx = ctx or {"planning": False, "profile": "projet", "seq": 0}
    fn = FN_ALIASES.get(fn, fn)
    args = _anim_args(args) if fn.startswith("anim_") else _normalize_args(args)   # « plan » est un vrai paramètre des outils anim
    try:
        return _indice_doc(fn, _execute_tool(name, fn, args, ctx))
    except KeyError as e:
        return f"Erreur : paramètre obligatoire manquant {e} pour {fn}. Respecte les noms de paramètres de l'outil."


_SYMBOLE_INCONNU = re.compile(r"(Undefined symbol|Cannot find symbol|Could not find symbol|Cannot resolve|has no member|"
                             r"is not a member|AttributeError: .{0,80}(bpy|mathutils)|unknown (function|method|module))", re.I)


def _indice_doc(fn: str, resultat: str) -> str:
    """16/11/2026 : quand une compilation/un test révèle un symbole d'API inconnu, Pilote rappelle la doc locale."""
    if (fn == "executer" or fn.startswith("garmin_")) and isinstance(resultat, str) and _SYMBOLE_INCONNU.search(resultat):
        return resultat + ("\n\n📚 PILOTE : un symbole d'API est introuvable. Ne devine pas son nom : vérifie la signature exacte "
                           "avec doc_chercher (doc_bibliotheques pour la liste, ex. garmin-connectiq).")
    return resultat


def _execute_tool(name: str, fn: str, args: dict, ctx: dict) -> str:
    if fn.startswith("anim_"):
        if not _animation(name):
            return "Outil animation indisponible : ce projet n'est pas un film d'animation."
        return _anim_tool(name, fn, args, ctx)
    if (fn in ("ecrire_fichier", "remplacer_dans_fichier", "remplacer_lignes")   # remplacer_lignes : 16/11/2026
            and _anim_rel(name, args.get("chemin", "")) in FICHIERS_PILOTE_ANIM
            and _animation(name)):
        return ("Refusé : film/verrous.json et film/validations.json sont gérés par Pilote (validations de l'utilisateur et "
                "verrous des actifs). Tu n'y touches jamais : une validation se demande par une étape « VALIDATION : … ».")
    if fn.startswith("tel_"):
        if not _telephone(name):
            return "Outil téléphone indisponible : ce projet n'est pas une appli de téléphone."
        return _tel_tool(name, fn, args, ctx)
    if fn == "jeu_mesurer":   # 18/11/2026 : jouabilité des jeux de plateforme
        if not _plateforme(name):
            return "Outil indisponible : ce projet n'est pas un jeu web de plateforme."
        ctx["last_exec"] = ctx["seq"]
        v = JM.mesurer(project_dir(name), _mesure_etat(name))     # 19/11/2026 : verdict stable (empreinte + référence)
        ctx.setdefault("jeu_mesures", []).append({"t": time.time(), "ok": v["ok"], "problemes": v["problemes"]})
        if not v["ok"]:   # 19/11/2026 : 3 mesures ❌ d'affilée → rappel de méthode (V12 : 8 mesures en 8 min à E002)
            ctx["mesures_ko"] = ctx.get("mesures_ko", 0) + 1
            if ctx["mesures_ko"] in (3, 6):
                v["texte"] += (f"\n\n🔁 {ctx['mesures_ko']} mesures ❌ d'affilée. Ne relance pas la mesure après chaque "
                               "retouche : lis la CARTE du blocage, corrige TOUS les endroits du même genre dans tous les "
                               "niveaux (même défaut = même correction), vérifie par un test node sur les données des "
                               "niveaux, PUIS mesure une fois.")
        else:
            ctx["mesures_ko"] = 0
        log.info("[%s] jeu_mesurer : %s", name, v["texte"][:300].replace("\n", " | "))
        return _clip(v["texte"])
    if fn == "jeu_apercu":   # 17/11/2026 : règle de capture
        if not _jeu_web(name):
            return "Outil indisponible : pas d'index.html à la racine du projet (ou projet film/téléphone)."
        ctx["last_exec"] = ctx["seq"]
        res = JW.apercu(project_dir(name), name, args.get("actions", "[]"))
        ctx.setdefault("jeu_apercus", []).append({"t": res.get("t", time.time()), "erreurs": res.get("erreurs", []),
                                                  "images": res.get("images", [])})
        texte = res["texte"]
        if res["images"]:
            ctx["lot_images"] = True      # 19/11/2026 : retrait des vieilles images par lots (voir _retirer_vieilles_images)
            ctx.setdefault("images_tour", []).append({"outil": fn, "images": res["images"]})
            texte += ("\n\n🖼️ " + ("1 image jointe" if len(res["images"]) == 1 else f"{len(res['images'])} images jointes") +
                      " juste après les résultats de ce tour.")
        return _clip(texte)
    if fn.startswith("pixel_"):   # 17/11/2026 : atelier pixel
        if not _pixel(name):
            return "Outil pixel indisponible : ce projet n'a pas l'atelier pixel (jeu, sprite, pixel art)."
        return _pixel_tool(name, fn, args, ctx)
    if fn.startswith("cao_"):   # 06/12/2026 : atelier CAO
        if not _cao(name):
            return "Outil CAO indisponible : ce projet n'est pas un projet d'impression 3D."
        return _cao_tool(name, fn, args, ctx)
    if fn.startswith("garmin_"):
        if not _garmin(name):
            return "Outil Garmin indisponible : ce projet n'est pas une appli Connect IQ."
        return _garmin_tool(name, fn, args, ctx)
    if fn == "deleguer":
        outils = [t for t in TOOLS if t["function"]["name"] in DL.OUTILS_PERMIS]
        return DL.lancer(args.get("taches"), project_dir(name), call_qwen,
                         lambda f, a: execute_tool(name, f, a, {"planning": True, "profile": ctx.get("profile", "projet"), "seq": 0}),
                         outils, _clip, lambda m: log.info("[%s] %s", name, m))
    if fn == "lire_fichier":
        p = _safe_path(name, args["chemin"])
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        start = max(1, int(args.get("debut_ligne") or 1))
        count = max(1, int(args.get("nb_lignes") or 1000))
        # 13/11 : lecture en GROS morceaux (40 000 caractères) coupée sur une ligne entière, jamais au milieu (l'ancien
        # _clip à 12 000 gardait le début et la fin et OMETTAIT le milieu → relectures) ; la suite est indiquée.
        body, n = [], 0
        for i, l in enumerate(lines[start - 1:start - 1 + count]):
            ligne = f"{start + i:5}| {l}"
            if body and n + len(ligne) > LIMITE_LECTURE:
                break
            body.append(ligne[:LIMITE_LECTURE])
            n += len(ligne) + 1
        fin = start + len(body) - 1
        suite = (f"\n[… limite de lecture atteinte : suite avec debut_ligne={fin + 1}]"
                 if fin < min(len(lines), start - 1 + count) else "")
        _noter_vu(ctx, p)   # 16/11/2026 : contenu vu, pour remplacer_lignes
        return f"{args['chemin']} — lignes {start}-{fin} sur {len(lines)}\n" + "\n".join(body) + suite
    if fn == "ecrire_fichier":
        p = _safe_path(name, args["chemin"], writing=True)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(args["contenu"], encoding="utf-8")
        _noter_vu(ctx, p)
        ctx["last_write"] = ctx["seq"]
        _note_ui(ctx, args["chemin"], args["contenu"])
        return f"Écrit : {args['chemin']} ({len(args['contenu'])} caractères)."
    if fn == "remplacer_dans_fichier":
        p = _safe_path(name, args["chemin"], writing=True)
        text = p.read_text(encoding="utf-8")
        n = text.count(args["ancien"])
        if n != 1:
            return f"Refusé : le passage apparaît {n} fois (il doit être unique). Relis le fichier."
        p.write_text(text.replace(args["ancien"], args["nouveau"]), encoding="utf-8")
        _noter_vu(ctx, p)
        ctx["last_write"] = ctx["seq"]
        _note_ui(ctx, args["chemin"], args["ancien"] + "\n" + args["nouveau"])
        return f"Modifié : {args['chemin']}."
    if fn == "remplacer_lignes":   # 16/11/2026 : par numéros de lignes, sans retaper l'ancien texte
        return _remplacer_lignes(name, args, ctx)
    if fn == "lister":
        p = _safe_path(name, args.get("chemin") or ".")
        entries = sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name))
        return "\n".join(f"{'[DIR] ' if e.is_dir() else ''}{e.name}" for e in entries if e.name != ".git") or "(vide)"
    if fn == "executer":
        ctx["last_exec"] = ctx["seq"]
        if "git diff" in args["commande"]:
            ctx["last_diff"] = ctx["seq"]
        return _run_command(name, args["commande"], args.get("delai_s"), ctx)
    if fn == "rea_chercher":
        return _clip(_rea_search(args["requete"]))
    if fn == "rea_appeler":
        params = args.get("parametres") or {}
        if isinstance(params, str):
            params = json.loads(params or "{}")
        return _clip(_rea_call(args["outil"], params))
    if fn == "doc_chercher":   # 16/11/2026 : documentation locale (docs-mcp-server, ~/scripts/docs_mcp)
        return _clip(DOCS.chercher(args["bibliotheque"], args["question"], limite=args.get("limite") or 5))
    if fn == "doc_bibliotheques":
        return _clip(DOCS.bibliotheques())
    if fn in ("reponses_chercher", "reponses_lire"):   # 16/11/2026 : kiwix-serve :8095 (~/scripts/kiwix)
        try:
            if fn == "reponses_chercher":
                return _clip(json.dumps(KIWIX.chercher(args["requete"], args.get("archive") or "", int(args.get("nombre") or 8)), ensure_ascii=False))
            return _clip(KIWIX.lire(args["archive"], args["chemin"]))
        except Exception as e:  # noqa: BLE001
            return f"Archives hors ligne indisponibles ({type(e).__name__}) : continue sans."
    if fn == "recherche_web":
        return _clip(_web_search(args["requete"]))
    if fn == "lire_page_web":
        return _read_web_page(args["url"])
    if fn == "mettre_a_jour_plan":
        if ctx["planning"] and load_status(name).get("profil") == AUTO:
            return "Refusé : choisis d'abord le profil du projet avec choisir_profil."
        return _update_plan(name, args["contenu"], ctx)
    if fn == "modifier_plan":      # 16/11/2026
        if ctx["planning"] and load_status(name).get("profil") == AUTO:
            return "Refusé : choisis d'abord le profil du projet avec choisir_profil."
        return _modifier_plan(name, args.get("operations", args.get("contenu")), ctx)
    if fn == "modifier_passation":   # 16/11/2026
        return _modifier_passation(name, args.get("section") or args.get("titre") or args.get("title") or "",
                                   args.get("contenu"), args.get("mode"))
    if fn == "choisir_profil":
        return _set_profile(name, ctx, args["profil"], args.get("raison", ""), initial=ctx["planning"])
    if fn == "changer_profil":
        return _set_profile(name, ctx, args["profil"], args.get("raison", ""), initial=False)
    if fn == "terminer_etape":
        if ctx["planning"] and load_status(name).get("profil") == AUTO:
            return "Refusé : le profil est encore « Automatique ». Appelle choisir_profil puis écris le plan."
        outcome = "ok" if args.get("tests_reussis") is True else "echec"
        anim = _animation(name)
        # 19/11/2026 (V12 : 1er essai de PLAN perdu, 2 min 20, « plan absent ou mal formé ») : sans plan enregistré,
        # terminer_etape est refusé (2 fois au plus) au lieu de faire échouer tout l'essai.
        if (outcome == "ok" and ctx.get("sid") == "PLAN" and not anim and ctx.get("refus_plan", 0) < 2
                and not parse_steps(read_text(pilot_path(name, "PLAN.md")))):
            ctx["refus_plan"] = ctx.get("refus_plan", 0) + 1
            return ("Refusé : aucun plan n'est enregistré. Le plan ne s'écrit ni dans le résumé ni dans la passation : "
                    "appelle `mettre_a_jour_plan` avec le plan complet (" + PLAN_FORMAT.splitlines()[0] + "), vérifie sa "
                    "réponse « Plan enregistré », puis rappelle terminer_etape.")
        if outcome == "ok" and anim:   # films : la barrière Plateau remplace le niveau de lecture (fiches, actifs, aperçus montrés)
            motif = _anim_barriere(name, ctx, args.get("resume", ""))
            if motif:
                log.info("[%s] terminer_etape refusé (animation) : %s", name, motif[:300].replace("\n", " "))
                ctx["refus_anim"] = ctx.get("refus_anim", 0) + 1
                if ctx.get("bonus_tours", 0) < 30:
                    ctx["bonus_tours"] = ctx.get("bonus_tours", 0) + 10
                    motif += "\n(10 tours supplémentaires accordés pour corriger)"
                if ctx["refus_anim"] in (2, 4):
                    _escalader(name, ctx, f"fin d'étape refusée {ctx['refus_anim']} fois (animation)")
                return "Refusé (contrôle de fin d'étape du film) :" + motif
        if outcome == "ok" and not ctx["planning"]:
            missing = "" if anim else _reading_gap(name, ctx)
            if missing:
                return f"Refusé (niveau de lecture {READING[project_reading(load_status(name))]['label'].lower()}) : {missing} Fais-le, puis rappelle terminer_etape."
            if _jeu_web(name):   # 17/11/2026 : règle de capture (2 refus au plus, puis noté au journal)
                motif = _jeu_barriere(name, ctx)
                if motif:
                    ctx["refus_jeu"] = ctx.get("refus_jeu", 0) + 1
                    if ctx["refus_jeu"] <= 2:
                        log.info("[%s] terminer_etape refusé (capture) : %s", name, motif[:200])
                        if ctx.get("bonus_tours", 0) < 30:
                            ctx["bonus_tours"] = ctx.get("bonus_tours", 0) + 5
                        _garantir_tours(ctx, "règle de capture : " + motif)
                        return "Refusé (règle de capture) : " + motif
                    append_journal(name, f"{ctx['sid']} : terminée sans capture valable après 2 refus ({motif[:120]})")
            if _plateforme(name):   # 18/11/2026 : mesure de jouabilité en fin de partie (3 refus, puis alerte admin)
                motif = _plateforme_barriere(name, ctx)
                if motif:
                    ctx["refus_mesure"] = ctx.get("refus_mesure", 0) + 1
                    if ctx["refus_mesure"] <= 3:
                        log.info("[%s] terminer_etape refusé (mesure plateforme) : %s", name, motif[:200].replace("\n", " "))
                        if ctx.get("bonus_tours", 0) < 40:
                            ctx["bonus_tours"] = ctx.get("bonus_tours", 0) + 10
                            motif += "\n(10 tours supplémentaires accordés)"
                        _garantir_tours(ctx, "jouabilité : " + motif)
                        return "Refusé (jouabilité) : " + motif
                    append_journal(name, f"⚠️ {ctx['sid']} : terminée SANS mesure de jouabilité valable après 3 refus ({motif[:200]})")
                    _escalader(name, ctx, "jeu de plateforme non conforme à la mesure après 3 refus")
            if _jeu_web(name) and _jeu(name) and ctx.get("refus_beaute", 0) < BEAUTE_REFUS_MAX:   # 18/11/2026 : beauté (2 refus max)
                motif = _beaute_barriere(name, ctx)
                if motif:
                    ctx["refus_beaute"] = ctx.get("refus_beaute", 0) + 1
                    log.info("[%s] terminer_etape refusé (beauté) : %s", name, motif[:200].replace("\n", " "))
                    if ctx.get("bonus_tours", 0) < 50:
                        ctx["bonus_tours"] = ctx.get("bonus_tours", 0) + 15
                        motif += "\n(15 tours supplémentaires accordés)"
                    if ctx["refus_beaute"] >= BEAUTE_REFUS_MAX:
                        motif += "\n(dernier refus de beauté : la prochaine fois l'étape sera acceptée et le défaut noté)"
                    _garantir_tours(ctx, "beauté : " + motif, 12)
                    return "Refusé (beauté) : " + motif
            if _telephone(name):
                motif = _tel_barriere(name, ctx, args.get("resume", ""))
                if motif:
                    log.info("[%s] terminer_etape refusé (téléphone) : %s", name, motif[:200])
                    if ctx.get("bonus_tours", 0) < 30:
                        ctx["bonus_tours"] = ctx.get("bonus_tours", 0) + 10
                        motif += " (10 tours supplémentaires accordés)"
                    ctx["refus_visuel"] = ctx.get("refus_visuel", 0) + 1
                    if ctx["refus_visuel"] >= 3:
                        _escalader(name, ctx, "fin d'étape refusée 3 fois (téléphone)")
                    return "Refusé : " + motif
                c = ctx.get("derniere_critique") or {}
                if c.get("disponible"):
                    args["resume"] = args.get("resume", "") + f" [second regard Gemma : {c.get('verdict')}, note {c.get('note')}/10]"
            if _garmin(name):
                try:
                    import garmin  # noqa: PLC0415
                    restes = garmin.analyser(project_dir(name))[0]
                except Exception:  # noqa: BLE001
                    restes = []
                if restes:
                    ctx["refus_pieges"] = ctx.get("refus_pieges", 0) + 1
                    liste = "\n".join(f"- {r['fichier']}:{r['ligne']} {r['message']} → {r.get('conseil', '')[:300]}" for r in restes[:8])
                    if ctx["refus_pieges"] <= 2:
                        if ctx.get("bonus_tours", 0) < 30:
                            ctx["bonus_tours"] = ctx.get("bonus_tours", 0) + 10
                        log.info("[%s] terminer_etape refusé (%d problème(s) garmin_verifier)", name, len(restes))
                        return ("Refusé : garmin_verifier signale encore " + str(len(restes)) + " problème(s). Une compilation réussie "
                                "ne suffit PAS : chaque PIÈGE CONNU est une erreur à corriger, même hors de ton étape (10 tours accordés).\n" + liste)
                    append_journal(name, f"{ctx['sid']} : terminée avec {len(restes)} problème(s) garmin_verifier non corrigé(s) après 2 refus : "
                                         + "; ".join(r["message"][:80] for r in restes[:4]))
                motif = _controle_visuel(name, ctx, args.get("resume", ""))
                if motif:
                    log.info("[%s] terminer_etape refusé (contrôle visuel) : %s", name, motif[:200])
                    if ctx.get("bonus_tours", 0) < 30:   # un refus en fin d'étape ne doit pas faire perdre tout l'essai
                        ctx["bonus_tours"] = ctx.get("bonus_tours", 0) + 15
                        motif += " (15 tours supplémentaires accordés pour corriger)"
                    ctx["refus_visuel"] = ctx.get("refus_visuel", 0) + 1
                    if ctx["refus_visuel"] >= 2:
                        _escalader(name, ctx, "contrôle visuel refusé 2 fois")
                    return "Refusé (contrôle visuel) : " + motif
                c = ctx.get("derniere_critique") or {}
                if c.get("disponible"):
                    args["resume"] = args.get("resume", "") + f" [second regard Gemma : {c.get('verdict')}, note {c.get('note')}/10]"
        if outcome == "ok" and not str(args.get("passation") or "").strip():
            motif = _passation_oubliee(name, ctx)
            if motif:
                return motif
        raise StepEnd(outcome, args.get("resume", ""), args.get("passation", ""))
    if fn == "signaler_blocage":
        raise StepEnd("bloque", args.get("raison", ""))
    if fn == "analyse_approfondie":
        if ctx.get("deepseek", 0) >= 3:
            return "Refusé : DeepSeek a déjà été consulté plusieurs fois pour cette étape. Applique ses analyses ou signale le blocage."
        dossier = args.get("dossier", "")
        if len(dossier) < 400:
            return "Refusé : dossier trop court. Mets l'objectif, les sorties EXACTES des erreurs, ce qui a été essayé, le code concerné et la question."
        return "ANALYSE DE DEEPSEEK-R1 (vérifie-la contre les faits) :\n\n" + _deepseek(name, ctx, dossier, "demandé par Qwen")
    if fn in ("jeux_reference_chercher", "jeux_reference_lire", "jeux_reference_liste"):   # 18/11/2026
        if not _jeu(name):
            return "Outil indisponible : ce projet n'est pas un jeu."
        if not ctx.get("planning"):
            ctx["jeux_ref_n"] = ctx.get("jeux_ref_n", 0) + 1
            if ctx["jeux_ref_n"] > JEUX_REF_PAR_ETAPE:
                return (f"Refusé : {JEUX_REF_PAR_ETAPE} consultations des jeux de référence par étape au plus. Tu as de quoi "
                        "faire : écris ton code.")
        charge = {k: args[k] for k in ("recherche", "genre", "nombre", "jeu", "fichier", "debut", "nb_lignes") if args.get(k) not in (None, "")}
        if fn == "jeux_reference_liste":
            charge = {"genre": str(args.get("genre") or ""), "recherche": str(args.get("recherche") or "")}
        charge["pokemon"] = bool(args.get("pokemon")) and _pokemon_autorise(name) and fn != "jeux_reference_liste"
        if fn == "jeux_reference_liste":
            charge.pop("pokemon")
        return _clip(_inspiration(fn, charge))
    if fn == "genre_fiche":   # 18/11/2026 : fiche de genre (plan ET étapes d'un jeu) — locale d'abord, serveur sinon
        g = str(args.get("genre") or args.get("nom") or "")
        f = Path.home() / "data/jeux_reference/fiches" / (re.sub(r"[^a-z0-9-]", "", g.lower().replace(" ", "-")) + ".md")
        if f.is_file():
            return _clip(f.read_text(), 40_000)   # lue une fois, en entier (12 000 coupaient formules et niveaux)
        return _inspiration(fn, {"genre": g})
    if fn in ("inspiration_chercher", "inspiration_detail"):   # 18/11/2026 : serveur local « Inspiration »
        if not ctx.get("planning"):
            return ("Refusé : l'inspiration sert à ESTIMER et planifier (sessions de plan et de re-planification), pas "
                    "pendant une étape. Fais ta mission.")
        if fn == "inspiration_chercher":
            charge = {"requete": str(args.get("requete") or ""), "nombre": max(1, min(int(args.get("nombre") or 8), 20))}
            if args.get("langage"):
                charge["langage"] = str(args["langage"])
            return _inspiration(fn, charge)
        return _inspiration(fn, {"nom": str(args.get("nom") or args.get("name") or args.get("projet") or "")})
    if fn == "regrouper_plan":   # 18/11/2026 : Qwen peut demander le regroupement des étapes restantes
        status = load_status(name)
        if status.get("animation"):
            return "Refusé : le plan d'un film ne se regroupe pas (gabarit par épisode)."
        if ctx.get("planning"):
            return "Tu es déjà en session de planification : regroupe directement les étapes avec modifier_plan."
        if status.get("regroupements", 0) >= REGROUPEMENTS_MAX:
            return (f"Refusé : le plan a déjà été regroupé {REGROUPEMENTS_MAX} fois dans ce projet. Continue avec le plan "
                    "actuel ; si une étape est inutile, dis-le dans la passation : l'utilisateur décidera.")
        _demander_regroupement(status, f"demandé par Qwen : {args.get('raison', '')}")
        status["regroupements"] = status.get("regroupements", 0) + 1
        save_status(name, status)
        append_journal(name, f"Regroupement du plan demandé par Qwen : {args.get('raison', '')}")
        return ("Regroupement enregistré : la session suivante fusionnera les étapes restantes (les étapes terminées "
                "restent intactes). Termine d'abord ta mission en cours.")
    if fn == "demander_replanification":
        status = load_status(name)
        status["replanifier"] = True
        status.pop("replan_mode", None)
        status.pop("replan_raison", None)
        save_status(name, status)
        append_journal(name, f"Re-planification demandée par Qwen : {args.get('raison', '')}")
        return "Re-planification enregistrée : elle aura lieu juste après ta mission en cours. Termine d'abord ta mission."
    return f"Outil inconnu : {fn}"


def _estimate_tokens(messages: list[dict]) -> int:
    """≈ 4 caractères par jeton ; une image injectée compte JETONS_IMAGE (son base64 ne compte pas : 14/11)."""
    total = 0
    for m in messages:
        c = m.get("content")
        if isinstance(c, list):
            total += len(json.dumps({k: v for k, v in m.items() if k != "content"}, ensure_ascii=False)) // 4
            for part in c:
                if isinstance(part, dict) and part.get("type") == "image_url":
                    total += JETONS_IMAGE
                else:
                    total += len(json.dumps(part, ensure_ascii=False)) // 4
        else:
            total += len(json.dumps(m, ensure_ascii=False)) // 4
    return total


def _shrink_history(messages: list[dict]) -> None:
    """Within one step, blank out the oldest tool outputs once the step context grows too large."""
    for m in messages:
        if _estimate_tokens(messages) <= STEP_TOKEN_BUDGET:
            return
        if m.get("role") == "tool" and len(m.get("content", "")) > 400:
            m["content"] = m["content"][:300] + "\n[sortie ancienne effacée pour garder le contexte léger]"


# Plafond de réflexion par réponse (demande de l'admin, 12/11/2026) : Qwen passait ~90 % de son temps à réfléchir
# (médiane 1 770 jetons, 10 % des réponses > 7 300). Halogen coupe la réflexion au plafond (`reasoning_closed_by:
# max_thinking_tokens`) et Qwen doit agir. Réglable par niveau via PILOTE_PLAFOND_<NIVEAU> (ex. PILOTE_PLAFOND_XHIGH=4000).
PLAFOND_REFLEXION = {n: int(os.environ.get(f"PILOTE_PLAFOND_{n.upper()}", v))
                     for n, v in {"low": 400, "medium": 1000, "high": 1500, "xhigh": 2000}.items()}
# 17/11/2026 : plafond d'un tour « léger » (tout a réussi au tour précédent, niveau déjà au plus bas) — PILOTE_PLAFOND_LEGER
PLAFOND_LEGER = int(os.environ.get("PILOTE_PLAFOND_LEGER", "120"))   # 17/11/2026 : 200 → 120 (v7 : 26 min, qualité tenue)


QWEN_ACTIF = Path(__file__).with_name("qwen_actif.json")   # lu par ~/scripts/animation/plateau/file_rendu.py
_PROJET_COURANT = ""            # projet de l'étape en cours (écrit dans le témoin : qui fait geler le rendu ?)
_TEMOIN_RAFRAICHI_S = 300       # le worker ignore un témoin de plus de 40 min : on le rafraîchit pendant les longs travaux


class _temoin:
    """Témoin qwen_actif.json pendant un travail lourd du runner (appel à Halogen, ou outil anim_* qui lance Blender :
    I4, 14/11) : le worker anim-rendu gèle son Blender tant qu'il existe — jamais 2 Blender + Halogen en même temps.
    Contient le projet, le pid et la raison ; rafraîchi toutes les 5 min ; retiré à la fin (imbrication tolérée)."""
    _profondeur = 0

    def __init__(self, projet: str | None = None, quoi: str = "qwen"):
        self.projet, self.quoi = projet if projet is not None else _PROJET_COURANT, quoi
        self.fin = threading.Event()

    def _ecrire(self) -> None:
        try:
            QWEN_ACTIF.write_text(json.dumps({"t": time.time(), "pid": os.getpid(), "projet": self.projet, "quoi": self.quoi},
                                             ensure_ascii=False))
        except OSError:
            pass

    def _rafraichir(self) -> None:
        while not self.fin.wait(_TEMOIN_RAFRAICHI_S):
            self._ecrire()

    def __enter__(self):
        type(self)._profondeur += 1
        self._ecrire()
        threading.Thread(target=self._rafraichir, daemon=True, name="temoin-qwen").start()
        return self

    def __exit__(self, *exc):
        self.fin.set()
        type(self)._profondeur -= 1
        if type(self)._profondeur <= 0:
            type(self)._profondeur = 0
            QWEN_ACTIF.unlink(missing_ok=True)
        return False


def _temoin_orphelin() -> str:
    """Au démarrage (b) : un témoin laissé par un runner tué (coupure, SIGKILL) gèlerait le rendu jusqu'à 40 min.
    Retiré sauf s'il appartient à un AUTRE runner vivant. Renvoie ce qui a été fait ('' si rien)."""
    if not QWEN_ACTIF.exists():
        return ""
    try:
        pid = int(json.loads(QWEN_ACTIF.read_text() or "{}").get("pid") or 0)
    except (ValueError, OSError, AttributeError):
        pid = 0
    if pid and pid != os.getpid():
        try:
            if "runner.py" in Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="ignore"):
                return ""
        except OSError:
            pass
    QWEN_ACTIF.unlink(missing_ok=True)
    return f"témoin qwen_actif.json orphelin retiré (pid {pid or '?'})"


_VITESSE = None   # module ~/scripts/ai_orchestrator/vitesse.py, chargé au premier appel (False s'il est introuvable)


def _vitesse_noter(data: dict, duree_s: float) -> None:
    """⚡ Vitesse des IA (16/11) : enregistre les compteurs de Halogen de cette réponse. Ne lève jamais."""
    global _VITESSE
    if "pytest" in sys.modules:   # suites de tests de Pilote (réponses simulées) : jamais dans les vraies mesures
        return
    try:
        if _VITESSE is None:
            import importlib.util
            spec = importlib.util.spec_from_file_location("vitesse", Path.home() / "scripts/ai_orchestrator/vitesse.py")
            _VITESSE = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(_VITESSE)
            _VITESSE.initialiser()   # crée la base si l'orchestrateur ne l'a pas encore fait
        if _VITESSE:
            _VITESSE.enregistrer(_VITESSE.depuis_halogen(data, duree_s, compte=f"pilote:{_PROJET_COURANT or '?'}"))
    except Exception:  # noqa: BLE001
        _VITESSE = _VITESSE or False
        log.debug("Mesure de vitesse impossible", exc_info=True)


# ── 19/11/2026 — audit d'optimisation (conceptions/2026-11-19-audit-optimisation.md) ────────────────────────────────
# NIVEAU RENDU STABLE. Le gabarit de conversation de Qwen écrit la phrase du niveau de réflexion TOUT EN TÊTE du prompt
# (« Reasoning effort is set to low… », rien pour medium, « …xhigh… »). Changer de niveau d'un tour à l'autre (réflexion
# adaptative) changeait donc le début du prompt, et Halogen — dont le cache ne reprend que depuis des points sauvegardés —
# relisait toute la conversation : 23,1 min des 33,1 min de lecture de la V12, 9,2 % du temps de Qwen sur 10 courses.
# Désormais (hors films) le niveau ENVOYÉ reste celui de l'étape ; le niveau du tour ne règle plus que le PLAFOND de
# réflexion (reasoning.max_tokens), qui n'est pas écrit dans le prompt. PILOTE_RENDU_STABLE=0 : ancien comportement.
RENDU_STABLE = os.environ.get("PILOTE_RENDU_STABLE", "1") == "1"
# LONGUEUR D'UNE RÉPONSE. 4 réponses sur 4 787 ont tourné en boucle jusqu'aux 32 768 jetons (272 à 541 s chacune, 23 min) ;
# la plus longue réponse utile jamais vue fait 10 487 jetons (9 333 avec les plafonds de réflexion habituels). Étapes de
# réalisation hors films : 16 384 (la boucle coûte
# moitié moins, et chaque conversation réserve moitié moins de place dans le pool KV d'Halogen). Plans et films : 32 768.
MAX_TOKENS_DEFAUT = 32768
MAX_TOKENS_ETAPE = int(os.environ.get("PILOTE_MAX_TOKENS_ETAPE", "16384"))
_MAX_TOKENS_COURANT = MAX_TOKENS_DEFAUT      # réglé par run_step pour l'étape en cours
REPONSE_COUPEE_GARDE = 1500                   # caractères gardés d'une réponse coupée sans appel d'outil
RELANCE_COUPEE = ("Ta réponse a atteint la limite de longueur SANS appel d'outil (texte trop long ou répété) : elle a été "
                  "coupée et n'a servi à rien. N'écris pas de long texte : agis avec tes outils. Un gros fichier s'écrit en "
                  "plusieurs fois (ecrire_fichier pour le début, puis remplacer_lignes pour ajouter la suite). Termine par "
                  "terminer_etape ou signaler_blocage.")
GROSSE_RELECTURE = 8000                       # jetons LUS par une réponse en cours d'étape au-delà desquels on le note
_LECTURE = {"reponses": 0, "prompt": 0, "relus": 0, "s": 0.0, "grosses": 0, "grosses_s": 0.0}


def _lecture_raz() -> None:
    _LECTURE.update(reponses=0, prompt=0, relus=0, s=0.0, grosses=0, grosses_s=0.0)


def _noter_lecture(data: dict) -> None:
    """Compte ce que Halogen a dû RELIRE pour cette réponse (timings : prompt_n = jetons relus, cache_n = servis par le
    cache). Le bilan de l'étape est écrit au journal : c'est la mesure directe d'un cache qui casse. Ne lève jamais."""
    try:
        t = data.get("timings") or {}
        relus, cache = int(t.get("prompt_n") or 0), int(t.get("cache_n") or 0)
        s = float(t.get("prompt_ms") or 0) / 1000
        _LECTURE["reponses"] += 1
        _LECTURE["prompt"] += relus + cache
        _LECTURE["relus"] += relus
        _LECTURE["s"] += s
        if relus >= GROSSE_RELECTURE and _LECTURE["reponses"] > 1:     # la 1re réponse d'une étape lit forcément tout
            _LECTURE["grosses"] += 1
            _LECTURE["grosses_s"] += s
            # cache cassé (message ancien réécrit, niveau changé) OU très grosse sortie d'outil : le préfixe commun le dit
            log.info("[%s] grosse lecture : %d jetons lus sur %d (%.0f s)%s", _PROJET_COURANT or "?", relus, relus + cache, s,
                     f" — préfixe commun {t['prefix_n']}" if t.get("prefix_n") is not None else "")
    except Exception:  # noqa: BLE001
        pass


def _bilan_lecture() -> str:
    L = _LECTURE
    if not L["reponses"]:
        return ""
    part = 100 * (L["prompt"] - L["relus"]) / L["prompt"] if L["prompt"] else 0
    return (f"cache : {part:.1f} % des jetons de prompt servis par le cache, {L['relus']} lus en {L['s']:.0f} s sur "
            f"{L['reponses']} réponses, dont {L['grosses']} grosse(s) lecture(s) en cours d'étape ({L['grosses_s']:.0f} s)")


def _appel_rendu_stable(rendu: str):
    """Appel à Qwen dont le niveau ÉCRIT dans le prompt reste `rendu` : le niveau demandé ne règle que le plafond de
    réflexion (rédacteurs de la répartition : ils alternaient « low » et le niveau de l'étape à chaque tour)."""
    def appeler(messages, niveau, tools=None, plafond=None):
        return call_qwen(messages, rendu, tools, plafond or PLAFOND_REFLEXION.get(niveau))
    return appeler


_LANGUE_COURANTE = "fr"     # langue de la réflexion : celle du propriétaire du projet (réglée par _mener_etape)


def _lire_flux(r) -> dict:
    """05/12/2026 : lit le flux SSE de Halogen, le relaie à la page 📡 Pilote en direct, et rend la MÊME forme que la
    réponse sans flux ({choices: [{message, finish_reason}], timings}) pour le reste du runner."""
    contenu, reflexion, fin, timings, appels, usage, modele = [], [], None, {}, {}, {}, None
    DIRECT.debut_reponse()
    with r:
        for ligne in r.iter_lines(decode_unicode=True):
            if not ligne or not ligne.startswith("data:"):
                continue
            brut = ligne[5:].strip()
            if brut == "[DONE]":
                break
            try:
                d = json.loads(brut)
            except ValueError:
                continue
            if d.get("timings"):
                timings = d["timings"]
            if d.get("usage"):
                usage = d["usage"]
            modele = d.get("model") or modele
            for ch in d.get("choices") or []:
                fin = ch.get("finish_reason") or fin
                delta = ch.get("delta") or {}
                rc, c = delta.get("reasoning_content") or "", delta.get("content") or ""
                if rc:
                    reflexion.append(rc)
                if c:
                    contenu.append(c)
                if rc or c:
                    DIRECT.flux(rc, c)
                for t in delta.get("tool_calls") or []:
                    x = appels.setdefault(t.get("index", 0), {"id": None, "type": "function", "function": {"name": "", "arguments": ""}})
                    x["id"] = t.get("id") or x["id"]
                    f = t.get("function") or {}
                    x["function"]["name"] += f.get("name") or ""
                    x["function"]["arguments"] += f.get("arguments") or ""
    message = {"role": "assistant", "content": "".join(contenu) or None, "reasoning_content": "".join(reflexion) or None}
    if appels:
        message["tool_calls"] = [appels[k] for k in sorted(appels)]
    DIRECT.fin_reponse([a["function"]["name"] for a in message.get("tool_calls") or []])
    return {"choices": [{"message": message, "finish_reason": fin}], "timings": timings, "usage": usage, "model": modele}


def call_qwen(messages: list[dict], effort: str, tools: list[dict] | None = None, plafond: int | None = None) -> dict:
    """Waits as long as needed for Halogen (e.g. while it boots after a power cut).
    plafond : réflexion max par réponse (sinon celui du niveau) — l'architecte d'un film a le sien (PILOTE_PLAFOND_ARCHITECTE).
    19/11/2026 : la réponse porte « _fin » (finish_reason de Halogen : « length » = coupée à la limite de longueur)."""
    waited = 0
    while True:
        try:
            # 14/11 : témoin « Qwen génère pour Pilote » — la file de rendu Plateau (anim-rendu) gèle Blender tant
            # qu'il existe (Blender + Halogen en même temps → compactage mémoire → Halogen figé, incident du 14/11 03:05).
            t_envoi = time.monotonic()     # ⚡ Vitesse des IA (16/11) : durée de l'appel, pour la mesure
            payload = {"model": HALOGEN_MODEL, "messages": messages, "tools": tools or TOOLS,
                       "max_tokens": _MAX_TOKENS_COURANT, "reasoning": {"effort": effort, "max_tokens": plafond or PLAFOND_REFLEXION.get(effort, 3000)}}
            # 05/12/2026 : réflexion AMORCÉE dans la langue du propriétaire du projet (sinon Qwen réfléchit souvent en
            # anglais) et réponse reçue en FLUX pour la page 📡 Pilote en direct. PILOTE_DIRECT=0 / PILOTE_REFLEXION_LANGUE=0.
            am = DIRECT.amorce(_LANGUE_COURANTE) if effort != "none" else None
            if am and messages and messages[-1].get("role") != "assistant":
                payload.update(messages=[*messages, {"role": "assistant", "content": "<think>\n" + am}],
                               continue_final_message=True, add_generation_prompt=False)
            with _temoin(quoi="qwen"):     # témoin : {"t", "pid", "projet", "quoi"} (le projet : 14/11)
                if DIRECT.ACTIF:
                    payload.update(stream=True, stream_options={"include_usage": True})
                    r = requests.post(HALOGEN_URL, json=payload, timeout=1800, stream=True)
                    data = _lire_flux(r) if r.status_code == 200 else None
                else:
                    r = requests.post(HALOGEN_URL, json=payload, timeout=1800)
                    data = r.json() if r.status_code == 200 else None
            if data is not None:
                _vitesse_noter(data, time.monotonic() - t_envoi)
                _noter_lecture(data)
                reponse = data["choices"][0]["message"]
                if isinstance(reponse, dict):
                    reponse["_fin"] = data["choices"][0].get("finish_reason")
                return reponse
            log.warning("Halogen HTTP %s : %s", r.status_code, r.text[:300])
            if r.status_code == 400:
                raise RuntimeError(f"Halogen a refusé la requête : {r.text[:500]}")
        except requests.RequestException as e:
            if waited % 600 == 0:
                log.warning("Halogen injoignable (%s), attente…", e)
        time.sleep(30)
        waited += 30


def _estimation_etape(name: str, st: dict) -> float:
    """Durée probable de la PROCHAINE étape (s) : 3e quartile des 40 dernières étapes réussies du projet (prudent),
    30 min sans historique ; 2 min pour une étape mécanique (validation, rendu mis en file, montage)."""
    todo = [t for state, _s, t in parse_steps(read_text(pilot_path(name, "PLAN.md"))) if state == " "]
    if todo and todo[0].upper().startswith(("VALIDATION", "RENDU", "MONTAGE")):
        return 120.0
    d = sorted(st.get("durees_etapes") or [])
    if not d:
        return 1800.0
    return float(d[min(len(d) - 1, int(len(d) * 0.75))])


def _creneau_bloque(name: str) -> bool:
    """23/11/2026 : hors créneau, ou pas assez de temps pour finir la prochaine étape avant la fin → on ne la lance pas
    (anticiper l'échec) ; le projet reste « en cours » et attend (creneau_attente) sans compter comme utilisateur de l'IA."""
    if _TRAVAUX is None:
        return False
    try:
        st = load_status(name)
        est = _estimation_etape(name, st)
        ok, raison = _TRAVAUX.peut_commencer(est, cle=f"pilote:{name}")  # 25/11 : règle « Quand ? » du projet
    except Exception as e:  # noqa: BLE001 — réglage illisible : on ne bloque pas
        log.warning("créneau illisible : %s", e)
        return False
    if not ok:
        if not st.get("creneau_attente") or st.get("creneau_raison") != raison:
            modifier_status(name, lambda s: s.update(creneau_attente=True, creneau_raison=raison))
            append_journal(name, f"⏸️ Créneau de travail : prochaine étape pas lancée — {raison}.")
            log.info("[%s] créneau : %s", name, raison)
        return True
    if st.get("creneau_attente"):
        modifier_status(name, lambda s: (s.pop("creneau_attente", None), s.pop("creneau_raison", None)))
        append_journal(name, f"▶️ Créneau de travail ouvert : reprise ({raison}).")
    return False


# ───────── 14/12/2026 (admin : « il ne faut plus jamais que ce bug arrive ») — CHIEN DE GARDE PAR ÉTAPE ─────────
# a third-party game-data a tourné ~2 jours sur E33005 (suite pytest tuée par le plafond mémoire, puis DROP DATABASE figés par
# un autovacuum bloqué) sans que personne ne soit prévenu : les compteurs de tours repartaient de zéro à chaque
# redémarrage du runner. Ici le temps ACTIF passé sur une même étape est cumulé dans status.json (« garde_etape ») : il
# SURVIT aux redémarrages, et les trous (pause, créneau fermé, runner arrêté) ne comptent pas. Quelle que soit la cause :
#   - au-delà de ETAPE_ALERTE_S → ntfy à l'admin (une fois) ;
#   - au-delà de ETAPE_PAUSE_S  → projet mis en PAUSE + ntfy. À la reprise par l'admin, le budget repart de zéro.
ETAPE_ALERTE_S = int(float(os.environ.get("PILOTE_ETAPE_ALERTE_H", 3)) * 3600)
ETAPE_PAUSE_S = int(float(os.environ.get("PILOTE_ETAPE_PAUSE_H", 6)) * 3600)
_GARDE_TROU_MAX_S = 1800   # une commande dure 15 min au plus : un trou plus long = pause / redémarrage, non compté


def _alerte_admin(titre: str, msg: str) -> None:
    try:
        subprocess.run(["bash", str(Path.home() / "scripts/ai_orchestrator/notif_admin.sh"), titre, msg[:300]],
                       timeout=30, capture_output=True)
    except Exception as e:  # noqa: BLE001
        log.warning("alerte admin non envoyée (%s) : %s", titre, e)


def _garde_etape(name: str, st: dict) -> None:
    """Cumule le temps actif de l'étape en cours ; alerte puis met en pause si elle s'éternise (lève StepAborted)."""
    sid = st.get("etape")
    if not sid:
        return
    maintenant = time.time()
    g = dict(st.get("garde_etape") or {})
    if g.get("sid") != sid:
        g = {"sid": sid, "actif_s": 0.0, "tick": maintenant, "oom": 0}
    elif g.get("pause_auto"):   # l'admin a repris après une pause du chien de garde : nouveau budget pour l'étape
        g = {"sid": sid, "actif_s": 0.0, "tick": maintenant, "oom": 0, "repris": True}
        append_journal(name, f"🐕 {sid} reprise par l'administrateur après la pause du chien de garde : nouveau délai.")
    else:
        trou = max(0.0, maintenant - float(g.get("tick", maintenant)))
        g["actif_s"] = float(g.get("actif_s", 0.0)) + (trou if trou <= _GARDE_TROU_MAX_S else 0.0)
        g["tick"] = maintenant
    heures = g["actif_s"] / 3600
    pauser = g["actif_s"] >= ETAPE_PAUSE_S
    alerter = not pauser and g["actif_s"] >= ETAPE_ALERTE_S and not g.get("alerte")
    if pauser:
        g["pause_auto"] = True
    if alerter:
        g["alerte"] = True

    def maj(s: dict) -> None:
        s["garde_etape"] = g
        if pauser:
            s["statut"] = "pause"
    modifier_status(name, maj)
    if alerter:
        msg = (f"{name} : l'étape {sid} tourne depuis {heures:.1f} h de travail effectif sans se terminer "
               f"(pause automatique à {ETAPE_PAUSE_S / 3600:.0f} h). Regarde le journal du projet : impasse probable.")
        append_journal(name, f"🐕 Chien de garde : {sid} dure depuis {heures:.1f} h — administrateur prévenu.")
        _alerte_admin(f"⚠️ Pilote : {name} s'éternise sur {sid}", msg)
        try:
            _suivi(name, load_status(name), f"🐕 **Chien de garde** : {msg}")
        except Exception:  # noqa: BLE001
            log.debug("suivi du chien de garde non écrit", exc_info=True)
    if pauser:
        msg = (f"{name} mis en PAUSE : l'étape {sid} a dépassé {ETAPE_PAUSE_S / 3600:.0f} h de travail effectif. "
               "Rien n'est perdu (travail gardé). Corrige la cause puis reprends le projet.")
        append_journal(name, f"🐕 Chien de garde : {sid} dépasse {ETAPE_PAUSE_S / 3600:.0f} h → projet mis en pause, administrateur prévenu.")
        log.warning("[%s] chien de garde : %s après %.1f h → pause", name, sid, heures)
        _alerte_admin(f"⛔ Pilote en pause : {name} bloqué sur {sid}", msg)
        try:
            _suivi(name, load_status(name), f"⛔ **Chien de garde** : {msg}")
        except Exception:  # noqa: BLE001
            log.debug("suivi du chien de garde non écrit", exc_info=True)
        raise StepAborted()


def _compter_oom(name: str) -> int:
    """Nombre de commandes tuées par le plafond mémoire sur l'étape en cours (chien de garde)."""
    compte = [0]

    def maj(s: dict) -> None:
        g = s.setdefault("garde_etape", {})
        if g.get("sid") != s.get("etape"):
            g.clear()
            g.update(sid=s.get("etape"), actif_s=0.0, tick=time.time(), oom=0)
        g["oom"] = int(g.get("oom", 0)) + 1
        compte[0] = g["oom"]
    try:
        modifier_status(name, maj)
    except Exception:  # noqa: BLE001
        log.debug("compteur OOM non écrit", exc_info=True)
    return compte[0]


def _check_still_active(name: str) -> None:
    st = load_status(name)
    if st.get("statut") not in ACTIVE_STATUSES:
        raise StepAborted()
    try:
        _garde_etape(name, st)
    except StepAborted:
        raise
    except Exception:  # noqa: BLE001 — le chien de garde ne doit jamais casser une étape
        log.warning("[%s] chien de garde en échec", name, exc_info=True)
    if st.get("interrompre"):
        # 02/12/2026 : consigne urgente depuis le chat (pilote_consigne tout_de_suite=true) → l'étape s'arrête, son
        # travail est gardé (proposé à la reprise) et la boucle re-planifie aussitôt (replanifier=True déjà posé)
        raison = st.get("interrompre")
        modifier_status(name, lambda s: s.pop("interrompre", None))
        append_journal(name, f"⏹️ Étape interrompue : {raison} → re-planification immédiate.")
        raise StepAborted()
    if _TRAVAUX is not None and not _TRAVAUX.dans_creneau(cle=f"pilote:{name}"):
        # 23/11/2026 : fin du créneau → l'étape s'arrête ; son travail est gardé (patch) et réappliqué au créneau suivant
        modifier_status(name, lambda s: s.update(creneau_attente=True, creneau_raison="fin du créneau"))
        append_journal(name, "⏸️ Fin du créneau de travail : étape interrompue, travail en cours gardé (repris au prochain créneau).")
        raise StepAborted()


def _choose_mission(name: str, status: dict, plan: str) -> tuple[str, str, str, int] | None:
    """(step id, mission text, reasoning effort, max rounds), or None when the project is finished."""
    key = status.get("profil") or "projet"
    anim = bool(status.get("animation"))
    p = profile_settings(key, animation=anim)     # films : fourchettes et tours d'avant le 18/11/2026
    if status["statut"] == "planification":
        if anim:   # film : l'ARCHITECTE écrit projet.json, BIBLE.md, son/identite.json et le plan au gabarit (14/11)
            mission = _anim_formater(_anim_texte("ARCHITECTE_MISSION"), label=p["label"], etapes=p["etapes"], format=PLAN_FORMAT,
                                     style=PLAN_STYLE[p["plan"]], gabarit=_anim_texte("GABARIT_PLAN"), nom=name,
                                     profils=describe_profiles(animation=True))
            if key == AUTO:
                mission = ("Le profil du film est « Automatique » : appelle d'abord choisir_profil (1 à 3 épisodes d'1 min : moyen ; "
                           "une saison de 5 à 15 épisodes : gros ; un long métrage : très gros ou plus).\n\n" + mission)
            return "PLAN", mission, "xhigh", PLANNING_ROUNDS
        if key == AUTO:
            mission = AUTO_ANALYSIS.format(profiles=describe_profiles())
        else:
            mission = PLANNING_MISSION.format(label=p["label"], etapes=p["etapes"], format=PLAN_FORMAT, style=PLAN_STYLE[p["plan"]])
        return "PLAN", mission, "high", PLANNING_ROUNDS
    if status.get("replanifier"):
        if not anim and status.get("replan_mode") == "regroupement":   # 18/11/2026 : fusion des étapes restantes
            restantes = sum(1 for state, _, _ in parse_steps(plan) if state == " ")
            mission = REGROUPEMENT_MISSION.format(label=p["label"], etapes=p["etapes"], restantes=restantes, format=PLAN_FORMAT,
                                                  raison=status.get("replan_raison") or "étapes restantes trop fines")
            return "REPLAN", mission, "high", PLANNING_ROUNDS
        mission = (REPLAN_MISSION_FILM if anim else REPLAN_MISSION).format(
            label=p["label"], etapes=p["etapes"], plan=p["plan"], format=PLAN_FORMAT, style=PLAN_STYLE[p["plan"]])
        if anim:
            mission += "\n" + _anim_complement("COMPLEMENT_REPLANIFICATION",
                                               "FILM : garde le gabarit des films (une partie par épisode ; étapes VALIDATION, "
                                               "RENDU, MONTAGE et REVUE D'ARCHITECTE intactes) :\n" + _anim_texte("GABARIT_PLAN"))
        return "REPLAN", mission, "high", PLANNING_ROUNDS
    todo = [(sid, title) for state, sid, title in parse_steps(plan) if state == " "]
    if not todo:
        return None
    dec = status.get("decouper")
    if dec and any(s == dec for s, _ in todo):
        titre = next(t for s, t in todo if s == dec)
        patchs = ", ".join(str(x) for x in sorted((TENTATIVES / name).glob(f"{dec}-essai*.patch"))) or "aucun"
        mission = DECOUPE_MISSION.format(sid=dec, title=titre, essais=status.get("essais", 0), patchs=patchs)
        if anim:
            mission += "\n" + _anim_complement("COMPLEMENT_DECOUPE", "FILM : découpe par plan (une sous-étape = un plan ou "
                                               "un actif), jamais en étapes VALIDATION, RENDU ou MONTAGE.")
        return "DECOUPE", mission, "xhigh", PLANNING_ROUNDS
    sid, title = todo[0]
    if title.lower().startswith(("détailler la partie", "detailler la partie")):
        prefix = sid[:-3] if sid.endswith("000") else sid
        if anim:
            mission = _anim_formater(_anim_texte("DETAIL_EPISODE_MISSION"), sid=sid, title=title, titre=title, prefix=prefix,
                                     label=p["label"], format=PLAN_FORMAT, gabarit=_anim_texte("GABARIT_PLAN"))
            return sid, mission, "high", PLANNING_ROUNDS
        mission = DETAIL_MISSION.format(sid=sid, title=title, prefix=prefix, label=p["label"], format=PLAN_FORMAT)
        return sid, mission, "high", PLANNING_ROUNDS
    if anim:
        if _anim_est_revue(title):
            return sid, _anim_formater(_anim_texte("REVUE_ARCHITECTE_MISSION"), sid=sid, title=title, titre=title,
                                       label=p["label"], format=PLAN_FORMAT), "xhigh", p["tours"]
        etape = _anim_complement("ETAPE_ANIM_MISSION", _ANIM_STEP_MISSION_REPLI)
        return sid, _anim_formater(etape, sid=sid, title=title, titre=title, label=p["label"], tests=p["tests"],
                                   lecture=""), p["reflexion"], p["tours"]
    # 18/11/2026 : vérification proportionnée — complète seulement à la dernière étape de la partie.
    niveau = READING[project_reading(status)]
    if termine_la_partie(plan, sid):
        reading = VERIF_FIN_PARTIE.format(sid=sid) + "\n" + niveau["consigne"]
    else:
        reading = VERIF_ETAPE + "\n" + niveau.get("consigne_etape", niveau["consigne"])
    mission = STEP_MISSION.format(sid=sid, title=title, tests=p["tests"], lecture=reading)
    if status.get("etapes_rapides", 0) >= ETAPES_RAPIDES_N and len(todo) > ETAPES_RAPIDES_N:
        mission += SIGNAL_ETAPES_RAPIDES
    if len(todo) == 1 and _jeu_web(name) and _jeu(name):     # 19/11/2026 : dernière étape d'un jeu — le visuel d'abord
        mission += "\n" + JEU_DERNIERE_ETAPE
    return sid, mission, p["reflexion"], p["tours"]


def _etape_ordinaire(name: str, status: dict, sid: str, titre: str) -> bool:
    """Étape de RÉALISATION d'un projet logiciel « simple » : ni film, ni plan / re-plan / découpe / détail d'une partie,
    ni projet à contrôles d'écran propres (Garmin, téléphone). Seules ces étapes s'enchaînent dans une même conversation."""
    if status.get("animation") or sid in ("PLAN", "REPLAN", "DECOUPE"):
        return False
    if titre.lower().startswith(("détailler la partie", "detailler la partie")):
        return False
    return not (_garmin(name) or _telephone(name))


def _clore_appels(messages: list[dict], texte: str) -> None:
    """Avant de poursuivre une conversation après terminer_etape : chaque appel d'outil du dernier message de Qwen doit
    avoir sa réponse (terminer_etape lève StepEnd avant qu'elle soit ajoutée ; les appels qui le suivaient ne sont pas exécutés)."""
    dernier = next((i for i in range(len(messages) - 1, -1, -1) if messages[i].get("role") == "assistant"), None)
    if dernier is None:
        return
    repondus = {m.get("tool_call_id") for m in messages[dernier + 1:] if m.get("role") == "tool"}
    for tc in messages[dernier].get("tool_calls") or []:
        if tc.get("id") in repondus:
            continue
        fin = FN_ALIASES.get(tc["function"]["name"], tc["function"]["name"]) == "terminer_etape"
        messages.append({"role": "tool", "tool_call_id": tc.get("id"),
                         "content": texte if fin else "Non exécuté : l'étape était déjà terminée."})


def _enchainer(name: str, sid_fini: str, ctx: dict, messages: list[dict], enchainees: int) -> tuple[str, int, dict] | None:
    """18/11/2026 (admin) — après une étape VALIDÉE ET COMMITÉE, poursuit la MÊME conversation avec l'étape suivante
    (mission allégée : la nouvelle mission + l'extrait du plan de la partie) au lieu de repartir d'un contexte neuf.
    Renvoie (étape, tours, contexte d'étape NEUF) ou None → retour au fonctionnement « un contexte neuf par étape ».
    Conditions (toutes) : ENCHAINER ; étape ordinaire ; commit réellement fait et dossier propre ; projet toujours en
    cours, sans re-planification ni découpe en attente ; étape suivante ordinaire, dans la MÊME partie, pas une
    sous-étape d'une étape ratée, pas confiée aux rédacteurs ; conversation < SEUIL_ENCHAINEMENT jetons ; moins de
    ENCHAINEMENT_MAX étapes déjà dans la conversation ; aucun autre projet actif (l'alternance entre projets est gardée).
    Chaque étape garde son commit, son chrono, ses essais, sa relève de niveau et son annulation : un échec de l'étape
    enchaînée n'annule qu'elle (finish_step revient au commit de la précédente) et son nouvel essai repart d'un contexte neuf."""
    if not ENCHAINER or not ctx.get("enchainable") or enchainees >= ENCHAINEMENT_MAX:
        return None
    status = load_status(name)
    if (status.get("statut") != "en_cours" or status.get("replanifier") or status.get("decouper") or status.get("essais")
            or status.get("etape")):
        return None
    sale = [l for l in git(name, "status", "--porcelain").stdout.splitlines() if not l.rstrip().endswith(".pilote/JOURNAL.md")]
    if sale or not git(name, "log", "-1", "--format=%s").stdout.startswith(f"{sid_fini} :"):
        log.warning("[%s] pas d'enchaînement après %s : commit absent ou dossier non propre", name, sid_fini)
        return None
    if any(n != name and load_status(n).get("statut") in ACTIVE_STATUSES for n in list_projects()):
        return None
    jetons = _estimate_tokens(messages)
    if jetons >= SEUIL_ENCHAINEMENT:
        log.info("[%s] pas d'enchaînement après %s : conversation ≈ %d jetons (seuil %d)", name, sid_fini, jetons, SEUIL_ENCHAINEMENT)
        return None
    plan = read_text(pilot_path(name, "PLAN.md"))
    chosen = _choose_mission(name, status, plan)
    if chosen is None:
        return None        # projet terminé : la prochaine run_step le constate et le clôt
    sid, mission, effort, max_rounds = chosen
    titre = next((t for _, s, t in parse_steps(plan) if s == sid), "")
    if not _etape_ordinaire(name, status, sid, titre) or (status.get("sous_etapes") or {}).get(sid):
        return None
    if partie_de(plan, sid) is None or partie_de(plan, sid) != partie_de(plan, sid_fini):
        return None        # fin de partie : la partie suivante commence dans un contexte neuf
    if REPARTITION_AUTO and RP.decider(mission, project_dir(name))[0]:
        return None        # étape que Pilote confie à 2 rédacteurs : elle démarre normalement
    if status.get("reflexion_base"):
        effort = status["reflexion_base"]
    plancher = status.get("reflexion_plancher")
    if plancher and _niveau(plancher) > _niveau(effort):
        effort = plancher
    nouveau = {"planning": False, "profile": status.get("profil") or "projet", "seq": 0, "sid": sid, "t_debut": time.time(),
               "effort": effort, "essai": 0, "titre": titre, "architecte": False, "enchainable": True,
               "enchainee": enchainees + 1, "verif_proportionnee": not termine_la_partie(plan, sid),
               "empreintes": dict(ctx.get("empreintes") or {})}     # fichiers déjà vus : remplacer_lignes reste permis
    _clore_appels(messages, f"{sid_fini} validée et commitée.")
    messages.append({"role": "user", "content": ENCHAINEMENT_MISSION.format(
        fini=sid_fini, n=enchainees + 1, maxi=ENCHAINEMENT_MAX, extrait=extrait_partie(plan, sid), mission=mission)})
    status["etape"] = sid
    status.pop("interrompre", None)          # 02/12/2026 : une consigne urgente arrivée entre deux étapes ne coupe pas la suivante
    if SIGNAL_ETAPES_RAPIDES in mission:
        status["etapes_rapides"] = 0        # signal donné : il ne reviendra qu'après une nouvelle série
    save_status(name, status)
    log.info("[%s] début de %s (essai 1, profil %s, réflexion %s) — enchaînée dans la même conversation (%d/%d, ≈ %d jetons)",
             name, sid, nouveau["profile"], effort, enchainees + 1, ENCHAINEMENT_MAX, jetons)
    return sid, max_rounds, nouveau


def run_step(name: str) -> None:
    global _PROJET_COURANT, _MAX_TOKENS_COURANT
    _PROJET_COURANT = name
    _MAX_TOKENS_COURANT = MAX_TOKENS_DEFAUT      # 19/11/2026 : réglé plus bas pour une étape de réalisation hors film
    healthy, detail = repo_is_healthy(name)
    if not healthy:
        status = load_status(name)
        status["statut"] = "bloque"
        save_status(name, status)
        latest = sorted((BACKUP_ROOT / name).glob("*.bundle"))
        hint = f" Sauvegarde la plus récente : {latest[-1]}" if latest else " Aucune sauvegarde disponible."
        append_journal(name, f"Dépôt git endommagé (coupure de courant ?), projet suspendu : {detail}.{hint}")
        log.error("[%s] dépôt git endommagé : %s", name, detail)
        return
    anim = _animation(name)
    if anim:   # film : protéger rendus/ et la réponse de validation AVANT le retour au dernier commit
        try:
            _anim_avant_reset(name)
        except Exception as e:  # noqa: BLE001
            _anim_panne(name, "préparation de l'étape", e)
            return
    # Start every step from the last validated commit, even after a crash or power cut mid-step.
    reset_worktree(name)
    if anim:
        try:
            _plateau_outils(recharger=True)     # moteur relu : une correction de Plateau sert dès cette étape
        except Exception as e:  # noqa: BLE001
            _anim_panne(name, "chargement du moteur Plateau", e)
            return
        if _anim_avant_mission(name):           # réponse de validation, étape VALIDATION / RENDU / MONTAGE
            return
    status = load_status(name)
    plan = read_text(pilot_path(name, "PLAN.md"))
    chosen = _choose_mission(name, status, plan)
    if chosen is None:
        status["statut"] = "termine"
        _suivi(name, status, "🏁 **Pilote — toutes les étapes sont terminées.**")
        save_status(name, status)
        append_journal(name, "Toutes les étapes sont terminées.")
        backup_project(name, force=True)
        return
    sid, mission, effort, max_rounds = chosen
    essai = status.get("essais", 0)
    precedent = TENTATIVES / name / f"{sid}-essai{essai}.patch"
    # 19/11/2026 : (1) le travail gardé à une mise en PAUSE est proposé comme celui d'un essai raté ; (2) quand l'essai
    # s'est arrêté sans erreur de fond (limite de tours, pause), Pilote RÉAPPLIQUE lui-même le travail — en V12 Qwen a
    # passé ~4 min 30 à retrouver, appliquer et relire son patch ; (3) après un point d'étape, le code est déjà commité.
    motif_echec = str(status.get("echec_motif") or "")
    pause = TENTATIVES / name / f"{sid}-pause.patch"
    gardes = [x for x in ([precedent] if essai else []) + [pause] if x.exists()]
    sur_pause = False
    auto = TENTATIVES / name / f"{sid}-auto.patch"
    repris_auto = False
    if auto.exists() and not any(g.stat().st_mtime > auto.stat().st_mtime for g in gardes):
        ok = (git(name, "apply", "--check", str(auto)).returncode == 0
              and git(name, "apply", "--whitespace=nowarn", str(auto)).returncode == 0)
        repris_auto = True
        quand = time.strftime("%H:%M", time.localtime(auto.stat().st_mtime))
        if ok:
            log.info("[%s] %s : sauvegarde automatique de %s réappliquée", name, sid, quand)
            append_journal(name, f"{sid} : reprise après interruption — sauvegarde automatique de {quand} réappliquée.")
            mission += ("\n\nREPRISE APRÈS INTERRUPTION (coupure de courant, redémarrage ou pause) : ton travail en cours sur cette "
                        f"étape avait été SAUVEGARDÉ automatiquement à {quand} et Pilote l'a DÉJÀ RÉAPPLIQUÉ dans le dossier "
                        "(`git status --short` pour la liste). Ne refais rien et ne relis pas tout : vérifie où tu en étais "
                        "(tests / aperçus), termine UNIQUEMENT ce qui manque, puis passation et terminer_etape.")
        else:
            mission += (f"\n\nREPRISE APRÈS INTERRUPTION : ton travail en cours avait été sauvegardé à {quand} dans {auto} "
                        f"mais il ne s'applique plus tel quel. Regarde-le (`executer` : git apply --stat {auto}) et "
                        "reprends-en ce qui sert au lieu de tout refaire.")
    if gardes and not status.get("animation"):
        precedent = max(gardes, key=lambda x: x.stat().st_mtime)
        sur_pause = precedent == pause
    if repris_auto:
        pass                     # 22/11/2026 : la sauvegarde automatique (la plus récente) est déjà réappliquée
    elif (status.get("points_etape") or {}).get(sid) and not gardes:
        mission += ("\n\nPOINT D'ÉTAPE : ton essai précédent a atteint la limite de tours ; son code est DÉJÀ dans le dépôt "
                    "(commit « point d'étape », tests verts à ce moment-là) — `git show --stat HEAD` pour la liste. Ne "
                    "refais rien et ne relis pas tout : compare le critère de l'étape à ce qui existe, complète SEULEMENT "
                    "ce qui manque, puis passation et terminer_etape.")
    elif gardes and not status.get("animation") and (sur_pause or motif_echec.startswith("aucune conclusion")):
        ok = (git(name, "apply", "--check", str(precedent)).returncode == 0
              and git(name, "apply", "--whitespace=nowarn", str(precedent)).returncode == 0)
        if ok:
            log.info("[%s] %s : travail de l'essai précédent réappliqué par Pilote (%s)", name, sid, precedent.name)
            mission += ("\n\nTON ESSAI PRÉCÉDENT s'est arrêté (" + ("projet mis en pause" if sur_pause else motif_echec[:400]) +
                        ") mais son travail est GARDÉ et Pilote l'a DÉJÀ RÉAPPLIQUÉ dans le dossier (`git status --short` "
                        "pour la liste). Ne refais rien et ne relis pas tout : lance d'abord les tests de l'étape, traite "
                        "UNIQUEMENT ce qui a empêché de conclure, puis passation et terminer_etape.")
        else:
            mission += (f"\n\nTON ESSAI PRÉCÉDENT a été arrêté mais son travail est GARDÉ : {precedent} (il ne s'applique "
                        f"plus tel quel). Regarde-le (`executer` : git apply --stat {precedent}) et reprends-en ce qui sert.")
    elif gardes:
        mission += (f"\n\nTON ESSAI PRÉCÉDENT a été annulé mais son travail est GARDÉ : {precedent} "
                    f"(raison de l'échec dans le JOURNAL). Regarde-le d'abord (`executer` : git apply --stat {precedent}). "
                    f"S'il était sur la bonne voie, applique-le (`git apply {precedent}`) et finis-le au lieu de tout refaire ; "
                    "sinon, repars de zéro en évitant la même impasse.")
    mere = (status.get("sous_etapes") or {}).get(sid)
    if mere and not essai:
        patchs = sorted((TENTATIVES / name).glob(f"{mere}-essai*.patch"))
        if patchs:
            mission += (f"\n\n{sid} vient du découpage de {mere}, qui avait échoué. Le travail de ses essais est gardé : "
                        + ", ".join(str(x) for x in patchs) + ". Reprends-en ce qui sert à CETTE sous-étape (git apply --stat / "
                        "lecture du patch) au lieu de tout réécrire ; ne fais que cette sous-étape.")
    titre = next((t for _, s, t in parse_steps(plan) if s == sid), "")
    architecte = anim and (sid == "PLAN" or _anim_est_revue(titre))   # film : l'architecte garde sa réflexion maximale
    if not sid.startswith(("PLAN", "REPLAN", "DECOUPE")):
        if status.get("reflexion_base") and not architecte:   # réglage du projet (ex. « low » : réfléchir le moins possible, relève si galère)
            effort = status["reflexion_base"]
        plancher = status.get("reflexion_plancher")
        if plancher and _niveau(plancher) > _niveau(effort):
            effort = plancher
        if essai:   # nouvel essai après un échec : un cran de plus par échec, et plus de tours
            # 19/11/2026 : pas de cran en plus quand l'essai a seulement manqué de tours (V12 : essais 2 en réflexion
            # maximale, 600 à 700 jetons de réflexion par réponse contre 160 en V11, sans gain) ; la relève en cours
            # d'étape reste là pour les vrais blocages. Films : inchangé.
            if anim or not motif_echec.startswith("aucune conclusion"):
                effort = _monter(effort, essai)
            max_rounds += 20 * essai
    ctx = {"planning": sid in ("PLAN", "REPLAN", "DECOUPE"), "profile": status.get("profil") or "projet", "seq": 0, "sid": sid,
           "t_debut": time.time(), "effort": effort, "essai": essai, "titre": titre, "architecte": architecte}
    # 18/11/2026 : étape ordinaire d'un projet logiciel → enchaînable ; vérification proportionnée hors fin de partie
    ctx["enchainable"] = _etape_ordinaire(name, status, sid, titre)
    if not anim and not ctx["planning"]:          # 19/11/2026 : réponse plus courte pour une étape (voir MAX_TOKENS_ETAPE)
        _MAX_TOKENS_COURANT = MAX_TOKENS_ETAPE
    _lecture_raz()
    ctx["verif_proportionnee"] = (not anim and not ctx["planning"] and sid.startswith("E")
                                  and not termine_la_partie(plan, sid))

    status["etape"] = sid
    status.pop("interrompre", None)          # 02/12/2026 : une consigne urgente arrivée entre deux étapes ne coupe pas la suivante
    if SIGNAL_ETAPES_RAPIDES in mission:
        status["etapes_rapides"] = 0        # signal donné : il ne reviendra qu'après une nouvelle série
    save_status(name, status)
    log.info("[%s] début de %s (essai %d, profil %s, réflexion %s)", name, sid, status.get("essais", 0) + 1, ctx["profile"], effort)
    if REPARTITION_AUTO and not ctx["planning"] and not essai and not anim:
        lots, raison = RP.decider(mission, project_dir(name))
        if lots:   # décision de PILOTE : 2 rédacteurs font le gros de l'étape, Qwen vérifie et finit ensuite
            log.info("[%s] répartition décidée par Pilote : %s", name, raison)
            outils_r = [t for t in TOOLS if t["function"]["name"] in
                        ("lire_fichier", "lister", "executer", "ecrire_fichier", "remplacer_dans_fichier", "remplacer_lignes")]
            compte_rendu = RP.lancer(lots, project_dir(name), _appel_rendu_stable(effort) if RENDU_STABLE else call_qwen,
                                     lambda f, a: execute_tool(name, f, a, ctx),
                                     outils_r, _clip, _tour_reussi, effort, lambda m: log.info("[%s] %s", name, m))
            mission += ("\n\n✍️ PILOTE a confié cette étape à 2 rédacteurs qui ont écrit EN MÊME TEMPS (" + raison +
                        "). Leur compte rendu :\n" + compte_rendu + "\n\nTON TRAVAIL : VÉRIFIE chaque fichier écrit "
                        "(complet, fidèle, format respecté — compare au moins les titres et le nombre de lignes avec la "
                        "source, par des COMMANDES : wc -l, grep -c '^#'…), complète ou corrige ce qui manque, lance la "
                        "suite de tests existante s'il y en a une, puis termine l'étape. Ne crée AUCUN fichier que l'étape "
                        "ne demande pas (pas de test ni de script de vérification : banc E108, 13/11).")
    garmin_proj = _garmin(name)
    tools = TOOLS + GARMIN_TOOLS if garmin_proj else TOOLS
    regles = SYSTEM_RULES
    if _telephone(name):
        tools = tools + TEL_TOOLS
        regles += "\n" + TEL_RULES + "\n" + (TEL_METHODE.read_text() if TEL_METHODE.exists() else "")
    if garmin_proj:
        regles += "\n" + GARMIN_RULES + "\n" + (GARMIN_METHODE.read_text() if GARMIN_METHODE.exists() else "")
        regles += _fiche_ecran(name)
    etat_film = ""
    if anim:   # film : outils anim_* (REA inutile), règles + méthode + carnet des leçons, état du film en tête
        tools = [t for t in TOOLS_FILM if t["function"]["name"] not in ("rea_chercher", "rea_appeler")] + ANIM_TOOLS
        regles = _anim_regles()
        etat_film = f"# ÉTAT DU FILM (au début de l'étape)\n{_plateau_outils().resume_etat(project_dir(name))}\n\n"
    if not anim and _cao(name):     # 06/12/2026 : atelier CAO (impression 3D)
        tools = tools + CAO.OUTILS
        regles += "\n" + CAO.REGLES
    if not anim and _pixel(name):   # 17/11/2026 : atelier pixel (jeu, sprites, pixel art)
        tools = tools + PX.OUTILS
        regles += "\n" + PX.REGLES
    if _jeu_web(name):   # 17/11/2026 : règle de capture
        tools = tools + JEU_TOOLS
        regles += "\n" + JEU_RULES
        if _plateforme(name):   # 18/11/2026 : mesure de jouabilité des jeux de plateforme
            tools = tools + PLATEFORME_TOOLS
            regles += "\n" + PLATEFORME_RULES
    if sid in ("PLAN", "REPLAN") and not anim:   # 18/11/2026 : projets GitHub similaires pour estimer l'ampleur
        tools = tools + INSPIRATION_TOOLS
        if _jeu(name):                           # 19/11/2026 : étapes équilibrées, preuves, parties
            mission += "\n" + JEU_PLAN_CONSIGNE
    if not anim and _jeu(name):   # 18/11/2026 : fiche de genre + code de vrais jeux (plan ET étapes)
        noms = {t["function"]["name"] for t in tools}
        jr = [t for t in JEUX_REF_TOOLS if t["function"]["name"] not in noms]
        if _pokemon_autorise(name):
            import copy  # noqa: PLC0415
            jr = copy.deepcopy(jr)
            for t in jr:
                if t["function"]["name"] in ("jeux_reference_chercher", "jeux_reference_lire"):
                    t["function"]["parameters"]["properties"]["pokemon"] = {
                        "type": "boolean", "description": "true = code des jeux Pokémon officiels (ÉTUDE seulement, demandé par l'objectif)"}
        fiche = [t for t in INSPIRATION_TOOLS if t["function"]["name"] == "genre_fiche" and "genre_fiche" not in noms]
        tools = tools + jr + fiche
        regles += "\n" + JEUX_REF_RULES
    messages = [
        {"role": "system", "content": regles},
        {"role": "user", "content": (
            f"# OBJECTIF\n{read_text(pilot_path(name, 'OBJECTIF.md'))}\n\n"
            f"# PLAN\n{condensed_plan(plan, sid) if plan else '(pas encore de plan)'}\n\n"
            f"# PASSATION (laissée par la session précédente)\n{read_text(pilot_path(name, 'ETAT.md'))}\n\n"
            f"{etat_film}{mission}")},
    ]
    if architecte and sid != "PLAN":   # revue : la dernière planche de l'épisode cité est montrée d'office
        try:
            parties, legendes = _parties_images(_plateau_outils().images_revue(project_dir(name), titre))
        except Exception as e:  # noqa: BLE001
            parties, legendes = [], []
            log.warning("[%s] planches de revue indisponibles : %s", name, e)
        if parties:
            messages[1]["content"] = [{"type": "text", "text": messages[1]["content"] + "\n\n🖼️ Dernière(s) planche(s) de "
                                       "l'épisode, montrée(s) d'office : " + ", ".join(legendes)}] + parties
            ctx["injections"] = [messages[1]]
    # 18/11/2026 : la conversation d'une étape est menée par _mener_etape ; après une étape validée et commitée,
    # _enchainer peut poursuivre la MÊME conversation avec l'étape suivante (sinon : retour à main(), contexte neuf).
    enchainees = 1
    while True:
        end = _mener_etape(name, sid, ctx, messages, tools, max_rounds)
        if end is not None or not anim:
            (TENTATIVES / name / f"{sid}-auto.patch").unlink(missing_ok=True)
        if end is None:        # projet mis en pause ou arrêté pendant l'étape
            DIRECT.fin_etape(f"{sid} : projet mis en pause ou arrêté pendant l'étape")
            return
        if ADAPTATIF and not ctx["planning"]:
            log.info("[%s] réflexion adaptative : %d tours légers, %d tours appuyés (après échec) sur %d", name, ctx.get("tours_legers", 0), ctx.get("tours_appuyes", 0), ctx.get("tours_total", 0))
        if _bilan_lecture():                      # 19/11/2026 : mesure directe du cache d'Halogen sur cette étape
            log.info("[%s] %s — %s", name, sid, _bilan_lecture())
        _lecture_raz()
        valide = finish_step(name, sid, end, ctx)
        DIRECT.fin_etape(f"{sid} : {'✅ étape validée' if valide else '❌ étape non validée (' + str(getattr(end, 'outcome', '') or '') + ')'}")
        suite = _enchainer(name, sid, ctx, messages, enchainees) if valide else None
        if suite is None:
            return
        sid, max_rounds, ctx = suite
        enchainees += 1


def _mener_etape(name: str, sid: str, ctx: dict, messages: list[dict], tools: list[dict], max_rounds: int):
    """La conversation d'UNE étape (boucle des tours, sortie telle quelle de run_step le 18/11/2026) : renvoie le StepEnd
    de l'étape (terminer_etape, signaler_blocage, ou « echec » faute de conclusion), ou None si le projet a été mis en
    pause / arrêté (modifications annulées). `messages` peut déjà contenir les étapes précédentes de la conversation."""
    end = StepEnd("echec", f"aucune conclusion après {max_rounds} tours")
    nudges = 0
    film = _animation(name)
    global _LANGUE_COURANTE
    try:   # 05/12/2026 : 📡 Pilote en direct
        st_direct = load_status(name)
        _LANGUE_COURANTE = DIRECT.langue(st_direct)
        DIRECT.debut_etape(name, sid, ctx.get("titre") or "", st_direct, _avancement(name))
    except Exception:  # noqa: BLE001
        log.debug("Pilote en direct : début d'étape non noté", exc_info=True)      # 19/11/2026 : les ajouts du 19/11 (sur-place, travail gardé à la pause) ne visent pas les films
    try:
        round_no = -1
        while round_no + 1 < max_rounds + ctx.get("bonus_tours", 0):
            round_no += 1
            ctx["tour"], ctx["max_rounds"] = round_no, max_rounds      # 19/11/2026 : lus par _garantir_tours
            if not ctx["planning"] and SAUVEGARDE_AUTO_S > 0:          # 22/11/2026 : sauvegarde automatique
                maintenant = time.time()
                if maintenant - ctx.setdefault("auto_t", maintenant) >= SAUVEGARDE_AUTO_S:
                    ctx["auto_t"] = maintenant
                    if _garder_tentative(name, sid, 0, "auto"):
                        log.info("[%s] %s : travail en cours sauvegardé (tour %d)", name, sid, round_no)
            remaining = max_rounds + ctx.get("bonus_tours", 0) - round_no
            # 13/11 (rejeu 5 : essai raté au plafond de 80 tours alors qu'il avançait) : le plafond suit le PROGRÈS —
            # tant qu'il a écrit ou réussi un test dans les 10 derniers tours, +10 tours, jusqu'à TOURS_PLAFOND_ABSOLU.
            if (not ctx["planning"] and remaining <= 3 and round_no - ctx.get("dernier_progres", -99) <= 10
                    and max_rounds + ctx.get("bonus_tours", 0) + 10 <= TOURS_PLAFOND_ABSOLU):
                ctx["bonus_tours"] = ctx.get("bonus_tours", 0) + 10
                remaining += 10
                log.info("[%s] %d tours, progrès au tour %s : +10 tours (plafond selon le progrès)", name, round_no,
                         ctx["dernier_progres"])
            if remaining in (15, 5, 1) and round_no:
                messages.append({"role": "user", "content": (
                    f"Il te reste {remaining} tour(s) pour cette étape. Si le critère est atteint et que tous les "
                    "tests passent, appelle terminer_etape MAINTENANT. Sinon, va à l'essentiel ; si c'est "
                    "impossible, appelle signaler_blocage.")})
            _check_still_active(name)
            _shrink_history(messages)
            # 12/11 (admin) : la relève ne se déclenche plus au simple compte de tours (30 tours = 5-10 min depuis Halogen
            # 0.20.3) : il faut un VRAI blocage — aucun progrès (écriture, test réussi) depuis 10 tours ET au moins
            # RELEVE_MIN_S écoulées. Tant qu'il avance : pas de relève ; à 10 tours de la fin, +10 tours (2 fois max).
            seuil, signal = int(0.6 * max_rounds), False
            if not ctx["planning"] and round_no >= seuil and round_no and "tour_signal" not in ctx:
                avance = round_no - ctx.get("dernier_progres", -99) <= 10
                trop_tot = time.time() - ctx["t_debut"] < RELEVE_MIN_S
                if (avance or trop_tot) and remaining > 10:
                    if not ctx.get("releve_differee"):
                        ctx["releve_differee"] = True
                        log.info("[%s] %d tours : relève différée (%s)", name, round_no,
                                 "il avance" if avance else f"{int((time.time() - ctx['t_debut']) / 60)} min seulement")
                elif avance and ctx.get("sursis_releve", 0) < 2:
                    ctx["sursis_releve"] = ctx.get("sursis_releve", 0) + 1
                    ctx["bonus_tours"] = ctx.get("bonus_tours", 0) + 10
                    log.info("[%s] %d tours mais progrès au tour %s : +10 tours sans relève", name, round_no, ctx["dernier_progres"])
                else:
                    ctx["tour_signal"], signal = round_no, True
            if signal:
                if (_niveau(ctx["effort"]) >= len(NIVEAUX) - 1 and round_no - ctx.get("dernier_progres", -99) <= 10
                        and not ctx.get("sursis")):
                    # déjà au maximum mais il AVANCE (modif, compilation ou tests réussis récemment) : pas d'arrêt de
                    # Halogen pour DeepSeek, juste des tours en plus ; DeepSeek reste là pour les vrais blocages.
                    ctx["sursis"] = True
                    ctx["bonus_tours"] = ctx.get("bonus_tours", 0) + 15
                    log.info("[%s] %d tours mais progrès au tour %s : +15 tours sans DeepSeek", name, round_no, ctx["dernier_progres"])
                else:
                    _escalader(name, ctx, f"{round_no} tours sans conclure", messages)
            if (not ctx["planning"] and ctx.get("sursis") and round_no == ctx.get("tour_signal", -99) + 15
                    and round_no - ctx.get("dernier_progres", -99) > 10):
                _escalader(name, ctx, f"{round_no} tours sans conclure", messages)
            if time.time() - ctx.get("retente_t", 0) > 60:   # notes retenues pendant que Qwen répondait dans la conversation
                ctx["retente_t"] = time.time()
                st_att = load_status(name)
                if st_att.get("suivi_en_attente"):
                    _suivi(name, st_att, "")
                    save_status(name, st_att)
            if not ctx["planning"] and time.time() - ctx.setdefault("point_t", time.time()) >= POINT_S:
                _point(name, ctx, round_no, max_rounds)
                ctx["point_t"] = time.time()
            if ctx.get("deepseek_attente"):
                raison = ctx.pop("deepseek_attente")
                analyse = _deepseek(name, ctx, _dossier_auto(messages, raison), raison)
                ctx["bonus_tours"] = ctx.get("bonus_tours", 0) + 15
                messages.append({"role": "user", "content": (
                    f"🧠 Tu tournais en rond ({raison}) alors que ta réflexion était déjà au maximum : DeepSeek-R1, un modèle "
                    f"de raisonnement plus puissant, a analysé ta session. Son analyse :\n\n{analyse}\n\n"
                    "Vérifie-la contre les faits (elle peut se tromper), applique ce qui est juste, et continue. 15 tours de plus.")})
            # 13/11 (admin) : réflexion ADAPTATIVE — un cran plus bas après un tour où tout a réussi (lecture, écriture,
            # tests verts) ; niveau plein après un échec, au 1er tour, ou quand Pilote vient d'écrire (rappel, relève…).
            effort_tour = ctx["effort"]
            plafond_tour = PLAFOND_ARCHITECTE if ctx.get("architecte") else None
            adapte = (ADAPTATIF and not ctx["planning"] and not ctx.get("architecte")
                      and messages[-1].get("role") == "tool")
            if adapte and ctx.get("tour_ok"):
                if _niveau(ctx["effort"]) > 0:
                    effort_tour = NIVEAUX[_niveau(ctx["effort"]) - 1]
                else:   # 17/11/2026 (admin : « moins réfléchir ») : déjà au plus bas → plafond LÉGER après un tour réussi
                    plafond_tour = PLAFOND_LEGER
                ctx["tours_legers"] = ctx.get("tours_legers", 0) + 1
            elif adapte and ctx.get("tour_ok") is False:
                # 17/11/2026 (admin : « réfléchir mieux ») : juste après un échec, un cran AU-DESSUS pour ce tour seulement
                effort_tour = _monter(ctx["effort"])
                ctx["tours_appuyes"] = ctx.get("tours_appuyes", 0) + 1
            ctx["tours_total"] = ctx.get("tours_total", 0) + 1
            # 19/11/2026 (audit) — NIVEAU RENDU STABLE (voir RENDU_STABLE) : le niveau du tour ne change que le plafond de
            # réflexion ; le niveau écrit en tête du prompt reste celui de l'étape (il ne bouge qu'à une relève).
            effort_envoye = effort_tour
            if RENDU_STABLE and not film and effort_tour != ctx["effort"] and ctx["effort"] != "none":   # « none » = sans réflexion
                plafond_tour = plafond_tour or PLAFOND_REFLEXION.get(effort_tour)
                effort_envoye = ctx["effort"]
            DIRECT.tour(round_no + 1, max_rounds + ctx.get("bonus_tours", 0), NOM_NIVEAU.get(effort_tour, effort_tour), ctx.get("essai", 0))
            reply = call_qwen(messages, effort_envoye, tools, plafond_tour)
            calls = reply.get("tool_calls") or []
            contenu = reply.get("content") or ""
            coupee = reply.get("_fin") == "length" and not calls and not film
            if coupee:   # 19/11/2026 : réponse emballée (V10 : 32 343 jetons de texte restés dans la conversation)
                log.warning("[%s] réponse coupée à la limite de longueur sans appel d'outil (%d caractères) : début gardé",
                            name, len(contenu))
                contenu = contenu[:REPONSE_COUPEE_GARDE] + "\n[… réponse coupée par Pilote : limite de longueur atteinte sans appel d'outil]"
            messages.append({"role": "assistant", "content": contenu, "tool_calls": calls} if calls
                            else {"role": "assistant", "content": contenu})
            if not calls:
                nudges += 1
                if nudges > 3:
                    break
                messages.append({"role": "user", "content": RELANCE_COUPEE if coupee else
                                 "Continue avec tes outils. Termine par terminer_etape ou signaler_blocage."})
                continue
            for tc in calls:
                fn = tc["function"]["name"]
                ctx["seq"] += 1
                try:
                    args = json.loads(tc["function"].get("arguments") or "{}")
                    refus = GD.garde(ctx, fn, args if isinstance(args, dict) else {})
                    out = refus or execute_tool(name, fn, args, ctx)
                    rappel = None if refus else GD.apres(ctx, fn, args if isinstance(args, dict) else {})
                    # 19/11/2026 : sur-place (même zone réécrite, captures en série) → rappel, et plus de « progrès »
                    ctx.pop("sur_place", None)
                    tourne = (None if refus or film or ctx["planning"] or out.startswith(("Refusé", "Erreur")) else
                              GD.sur_place(ctx, fn, args if isinstance(args, dict) else {}))
                    if not refus and not ctx.get("sur_place") and GD.classer(fn, args if isinstance(args, dict) else {}) == "ecriture":
                        ctx["dernier_progres"] = round_no   # une écriture (même par sed -i) est un progrès
                    if rappel:
                        ctx.setdefault("rappels_guide", []).append(rappel)
                    if tourne:
                        ctx.setdefault("rappels_guide", []).append(tourne)
                        log.info("[%s] sur-place signalé : %s", name, tourne[:110])
                except StepEnd:
                    raise
                except Exception as e:  # noqa: BLE001
                    out = f"Erreur : {e}"
                log.info("[%s] %s %s -> %s", name, fn, str(tc["function"].get("arguments"))[:120], out[:120].replace("\n", " "))
                try:
                    _note_action(ctx, fn, args if isinstance(args, dict) else {}, out)
                except Exception:  # noqa: BLE001
                    pass
                messages.append({"role": "tool", "tool_call_id": tc.get("id"), "content": out})
                ctx.setdefault("sorties_tour", []).append((fn, out))
                if ((out.startswith(("Modifié", "Écrit")) and not ctx.get("sur_place")) or "COMPILATION RÉUSSIE" in out
                        or "TOUS LES TESTS PASSENT" in out or "TEST TACTILE VALIDÉ" in out or out.startswith("✅ Appli conforme")):
                    ctx["dernier_progres"] = round_no
                if fn == "executer" and isinstance(args, dict) and GD.classer(fn, args) == "test":
                    # 19/11/2026 : dernière commande de tests de l'étape et son résultat (point d'étape à la limite de tours)
                    ctx["dernier_test"] = {"commande": str(args.get("commande") or args.get("command") or ""),
                                           "ok": _tour_reussi([(fn, out)]), "tour": round_no}
                if fn in ("garmin_verifier", "garmin_tests", "garmin_simuler", "tel_verifier"):
                    rate = (out.startswith("❌ PROBLÈMES") or "COMPILATION ÉCHOUÉE" in out or "PLANTAGE" in out or out.startswith("Erreur")
                            or bool(re.search(r"[1-9]\d* échec\(s\)|code de sortie : [1-9]", out)))
                    ctx["echecs_suite"] = ctx.get("echecs_suite", 0) + 1 if rate else 0
                    if ctx["echecs_suite"] in (3, 6, 9):   # 20/11 : 3e palier → DeepSeek si déjà au maximum
                        _escalader(name, ctx, f"{ctx['echecs_suite']} échecs d'affilée (compilation / tests)", messages)
                if fn.startswith("anim_") and out.startswith("✅"):
                    ctx["dernier_progres"] = round_no          # film : construction / aperçu / vérification réussis
                if _progres_pixel(fn, out):
                    ctx["dernier_progres"] = round_no          # 17/11/2026 : atelier pixel (dessin, copie, animation…)
                if fn.startswith("cao_") and out.startswith("✅"):
                    ctx["dernier_progres"] = round_no          # 06/12/2026 : atelier CAO (pièce modélisée / assemblée)
                if fn in ANIM_VERIFIANTS:
                    rate = out.startswith(("❌", "Erreur"))
                    ctx["echecs_anim"] = ctx.get("echecs_anim", 0) + 1 if rate else 0
                    if ctx["echecs_anim"] in (4, 8, 12):   # 20/11 : 3e palier → DeepSeek si déjà au maximum
                        _escalader(name, ctx, f"{ctx['echecs_anim']} échecs d'affilée (aperçus / vérifications du film)", messages)
            ctx["tour_ok"] = _tour_reussi(ctx.pop("sorties_tour", []))
            if ctx.get("images_tour"):     # film : UN message avec les images montrées par les outils (+ rappels du guide)
                _injecter_images(messages, ctx)
            elif ctx.get("rappels_guide"):   # après TOUS les résultats d'outils du tour (ordre des messages respecté)
                messages.append({"role": "user", "content": "\n".join(ctx.pop("rappels_guide"))})
        else:
            # 19/11/2026 : le vrai nombre de tours (bonus compris) et le dernier refus de terminer_etape, pour le journal
            # et pour l'essai suivant (V12 : « aucune conclusion après 50 tours » alors qu'il y en avait eu 105).
            motif = f"aucune conclusion après {round_no + 1} tours"
            if ctx.get("dernier_refus"):
                motif += f" (dernier refus de terminer_etape — {ctx['dernier_refus']})"
            end = StepEnd("echec", motif)
    except StepEnd as e:
        end = e
    except StepAborted:
        # 19/11/2026 (V12 : 20 min de l'essai 2 de E005 perdues à la mise en pause) : le travail en cours est GARDÉ
        # hors du dépôt et proposé à la reprise, comme celui d'un essai raté. Films : comportement inchangé.
        # 22/11/2026 : film → gardé comme sauvegarde automatique (réappliquée à la reprise) au lieu d'être annulé
        garde = "" if ctx["planning"] else _garder_tentative(name, sid, 0, "auto" if film else "pause")
        reset_worktree(name)
        append_journal(name, f"{sid} interrompue (projet mis en pause ou arrêté), " +
                       (f"travail en cours gardé dans {garde} (proposé à la reprise)." if garde else "modifications annulées."))
        return None
    return end


# ── Relève de niveau : quand le Pilote galère, il réfléchit plus fort (Halogen : low < medium < xhigh) ──
NIVEAUX = ["low", "medium", "xhigh"]
NOM_NIVEAU = {"low": "faible", "medium": "moyenne", "xhigh": "maximale"}


def _niveau(e: str) -> int:
    e = {"high": "xhigh", "max": "xhigh", "minimal": "low", "none": "low"}.get(e, e)
    return NIVEAUX.index(e) if e in NIVEAUX else 0


def _monter(e: str, n: int = 1) -> str:
    return NIVEAUX[min(len(NIVEAUX) - 1, _niveau(e) + n)]


ORCH_DEEPSEEK = "http://127.0.0.1:9090/pilote/deepseek"


def _deepseek(name: str, ctx: dict, dossier: str, raison: str) -> str:
    """Analyse par DeepSeek-R1 (via l'orchestrateur : pause de Halogen, DeepSeek, relance)."""
    ctx["deepseek"] = ctx.get("deepseek", 0) + 1
    log.info("[%s] DeepSeek-R1 appelé (%s, %d caractères)", name, raison, len(dossier))
    append_journal(name, f"{ctx['sid']} : DeepSeek-R1 appelé en renfort ({raison}).")
    _suivi(name, load_status(name), f"🧠 **DeepSeek-R1 appelé en renfort** sur {ctx['sid']} ({raison}). Qwen est en pause "
           "pendant l'analyse (5 à 15 min).")
    try:
        r = requests.post(ORCH_DEEPSEEK, json={"dossier": dossier, "projet": name}, timeout=3600)
        d = r.json()
    except Exception as e:  # noqa: BLE001
        return f"Analyse DeepSeek indisponible ({e}). Continue seul."
    if "analyse" not in d:
        return f"Analyse DeepSeek indisponible : {d.get('erreur')}. Continue seul."
    texte = re.sub(r"<think>.*?</think>", "", d["analyse"], flags=re.S).strip()
    _suivi(name, load_status(name), f"🧠 **Analyse DeepSeek reçue** pour {ctx['sid']} : Qwen reprend avec ses conclusions.")
    return texte[-14_000:]


def _dossier_auto(messages: list[dict], raison: str) -> str:
    """Dossier pour DeepSeek construit à partir de la session en cours (mission + dernières actions)."""
    def court(t, n):
        t = t if isinstance(t, str) else _texte_contenu(t) if isinstance(t, list) else json.dumps(t, ensure_ascii=False)
        return t if len(t) <= n else t[: n // 2] + "\n[…]\n" + t[-n // 2:]
    parts = ["# Mission de l'étape (objectif, plan, passation)", court(messages[1]["content"], 14_000) if len(messages) > 1 else ""]
    parts.append("# Dernières actions de Qwen et leurs résultats (les plus récentes en dernier)")
    for m in messages[2:][-24:]:
        if m["role"] == "assistant":
            appels = "; ".join(f"{c['function']['name']}({court(c['function'].get('arguments') or '', 1500)})" for c in m.get("tool_calls") or [])
            parts.append(f"## Qwen : {court(m.get('content') or '', 1500)} {('→ appels : ' + appels) if appels else ''}")
        elif m["role"] == "tool":
            parts.append("### Résultat : " + court(m.get("content") or "", 2500))
        else:
            parts.append("## Consigne : " + court(m.get("content") or "", 1500))
    parts.append(f"# Question\nQwen (modèle plus léger) n'avance plus sur cette étape : {raison}. Diagnostique la CAUSE réelle à "
                 "partir des sorties exactes ci-dessus, dis ce qu'il fait de travers, et donne un plan d'action précis "
                 "(étapes numérotées, code corrigé quand c'est possible). Sois concret et vérifiable.")
    return "\n\n".join(parts)


def _escalader(name: str, ctx: dict, raison: str, messages: list | None = None) -> None:
    """Monte la réflexion d'un cran pour la fin de l'étape (une fois par signal). Déjà au maximum → DeepSeek-R1."""
    if raison in ctx.setdefault("escalades", []):
        return
    if _niveau(ctx["effort"]) >= len(NIVEAUX) - 1:
        if not ctx.get("deepseek_auto"):
            ctx["escalades"].append(raison)
            ctx["deepseek_auto"] = True
            ctx["deepseek_attente"] = raison   # lancé au tour suivant (il faut l'historique pour le dossier)
        return
    avant = ctx["effort"]
    ctx["effort"] = _monter(avant)
    ctx["escalades"].append(raison)
    ctx["bonus_tours"] = ctx.get("bonus_tours", 0) + 10
    log.info("[%s] relève de niveau : réflexion %s → %s (%s)", name, avant, ctx["effort"], raison)
    append_journal(name, f"{ctx['sid']} : réflexion montée de {NOM_NIVEAU[_monter(avant, 0)]} à {NOM_NIVEAU[ctx['effort']]} ({raison}).")
    if messages is not None:
        messages.append({"role": "user", "content": (
            f"⚙️ Tu sembles bloqué ({raison}). Ta réflexion passe au niveau {NOM_NIVEAU[ctx['effort']]} et tu as 10 tours de plus. "
            "Prends du recul : relis l'erreur exacte, vérifie tes hypothèses (doc, carnet), change d'approche si la "
            "précédente a échoué deux fois.")})
    _suivi(name, load_status(name), f"⚙️ **Relève de niveau** sur {ctx['sid']} : réflexion {NOM_NIVEAU[_monter(avant, 0)]} → "
           f"**{NOM_NIVEAU[ctx['effort']]}** ({raison}).")


def _plancher(name: str, status: dict, galere: bool) -> None:
    """Mémoire de difficulté du projet : 2 étapes difficiles sur les 3 dernières → plancher de réflexion relevé ;
    3 étapes faciles d'affilée → redescend d'un cran (jamais sous le niveau du profil)."""
    h = (status.get("difficultes") or [])[-2:] + [bool(galere)]
    status["difficultes"] = h
    base = status.get("reflexion_base") or profile_settings(status.get("profil") or "projet")["reflexion"]
    p = status.get("reflexion_plancher") or base
    # 12/11 (admin) : le plancher DURABLE ne dépasse plus « moyenne » ; la réflexion maximale reste réservée à la relève
    # ponctuelle d'une étape coincée (Qwen restait sinon en maximale pour tout le projet, sans gain de réussite).
    if sum(h) >= 2 and _niveau(p) < _niveau("medium"):
        status["reflexion_plancher"] = _monter(p)
        status["difficultes"] = []
        append_journal(name, f"Projet difficile en ce moment : réflexion minimale relevée à {NOM_NIVEAU[status['reflexion_plancher']]}.")
        _suivi(name, status, f"⚙️ **Relève de niveau durable** : plusieurs étapes difficiles d'affilée, la réflexion minimale du projet "
               f"passe à **{NOM_NIVEAU[status['reflexion_plancher']]}**.")
    elif len(h) == 3 and not any(h) and _niveau(p) > _niveau(base):
        status["reflexion_plancher"] = NIVEAUX[_niveau(p) - 1]
        status["difficultes"] = []
        append_journal(name, f"Trois étapes faciles d'affilée : réflexion minimale redescendue à {NOM_NIVEAU[status['reflexion_plancher']]}.")


TOURS_PLAFOND_ABSOLU = int(os.environ.get("PILOTE_TOURS_PLAFOND", 160))   # 13/11
RELEVE_MIN_S = int(os.environ.get("PILOTE_RELEVE_MIN_S", 1200))   # relève : au moins 20 min dans l'étape (12/11)
POINT_S = 600   # point d'avancement dans la conversation de suivi toutes les 10 min pendant une étape
LIBELLES = {"deleguer": "délègue la lecture à des sous-agents", "lire_fichier": "lit", "ecrire_fichier": "écrit", "remplacer_dans_fichier": "modifie", "executer": "exécute",
            "remplacer_lignes": "modifie", "jeu_apercu": "regarde le jeu", "modifier_passation": "met à jour la passation", "modifier_plan": "retouche le plan",   # 16/11/2026
            "garmin_verifier": "compile", "garmin_tests": "lance les tests", "garmin_simuler": "lance le simulateur",
            "garmin_action": "manipule l'écran", "garmin_doc": "consulte la doc", "garmin_critique": "fait juger l'écran",
            "analyse_approfondie": "consulte DeepSeek", **LIBELLES_ANIM,
            **(PX.LIBELLES if PX else {}), **(CAO.LIBELLES if CAO else {})}   # 17/11/2026 : atelier pixel


def _note_action(ctx: dict, fn: str, args: dict, out: str) -> None:
    if fn.startswith("pixel_"):   # 17/11/2026 (correction 1) : suivi de l'atelier pixel
        fn = FN_ALIASES.get(fn, fn)
        ids = args.get("ids")
        cible = (args.get("nom") or args.get("id") or args.get("sujet") or args.get("image") or args.get("requete")
                 or args.get("query") or args.get("chemin") or (",".join(map(str, ids)) if isinstance(ids, list) else ids) or "")
        res = " ✅" if out.startswith("✅") else (" ❌" if out.startswith(("❌", "Erreur", "Refusé", "Outil pixel")) else "")
        ctx.setdefault("fait", []).append(f"{LIBELLES.get(fn, fn)} {str(cible)[:60]}".strip() + res)
        return
    if fn.startswith("anim_"):
        cible = "/".join(str(args[k]) for k in ("type", "id", "episode", "plan", "voix", "theme", "categorie", "chemin", "titre")
                         if args.get(k))
        res = " ✅" if out.startswith("✅") else (" ❌" if out.startswith(("❌", "Erreur", "Refusé")) else "")
        ctx.setdefault("fait", []).append(f"{LIBELLES.get(fn, fn)} {cible}".strip() + res)
        return
    cible = (args.get("chemin") or args.get("path") or (args.get("commande") or args.get("command") or "")[:60]
             or args.get("action") or str(args.get("section") or "")[:60])
    res = ""
    if fn in ("garmin_tests",):
        m = re.search(r"\((\d+) réussi\(s\), (\d+) échec", out)
        res = f" → {m[1]} réussis, {m[2]} échecs" if m else ""
    elif fn in ("garmin_verifier", "garmin_simuler"):
        res = " → compile ✅" if "COMPILATION RÉUSSIE" in out else (" → compilation ❌" if "ÉCHOUÉE" in out else "")
    ctx.setdefault("fait", []).append(f"{LIBELLES.get(fn, fn)} {cible}".strip() + res)
    DIRECT.action(ctx["fait"][-1])


def _point(name: str, ctx: dict, round_no: int, max_rounds: int) -> None:
    """Point d'avancement périodique : ce que fait le Pilote, sans attendre la fin de l'étape."""
    import suivi_chat  # noqa: PLC0415
    status = load_status(name)
    fait = ctx.get("fait", [])[ctx.get("fait_vu", 0):]
    ctx["fait_vu"] = len(ctx.get("fait", []))
    lignes = [f"⏳ **{ctx['sid']} en cours** — essai {ctx.get('essai', 0) + 1}, tour {round_no}/{max_rounds + ctx.get('bonus_tours', 0)}, "
              f"réflexion {NOM_NIVEAU.get(_monter(ctx['effort'], 0), ctx['effort'])}, depuis {int((time.time() - ctx['t_debut']) / 60)} min."]
    if fait:
        uniques = list(dict.fromkeys(fait))
        lignes.append("Ces 10 dernières minutes : " + " · ".join(uniques[-8:]) + (f" (+{len(uniques) - 8} autres)" if len(uniques) > 8 else ""))
    else:
        lignes.append("Ces 10 dernières minutes : il réfléchit (aucune action terminée).")
    a = (ctx.get("audits") or [None])[-1]
    if a and a.get("t", 0) > ctx.get("point_t", 0) - POINT_S:
        etat = "✅ écran propre" if not a.get("defauts") else f"❌ {len(a['defauts'])} défaut(s) : " + " ; ".join(a["defauts"][:3])
        lignes.append(f"Dernier contrôle de l'écran : {etat}")
        img = suivi_chat.image(status, a.get("annotee") or a.get("capture"))
        if img:
            lignes.append(img)
    planche = ctx.get("anim_derniere_image")    # film : la dernière planche que Qwen a regardée
    if planche and ctx.get("anim_derniere_image_t", 0) > ctx.get("point_t", 0):
        img = suivi_chat.image(status, planche)
        if img:
            lignes.append(f"Dernière image regardée par Qwen ({Path(planche).name}) :\n\n{img}")
    _suivi(name, status, "\n\n".join(lignes))
    save_status(name, status)


def _avancement(name: str) -> str:
    steps = parse_steps(read_text(pilot_path(name, "PLAN.md")))
    return f"{sum(1 for st, _, _ in steps if st == 'x')}/{len(steps)} étapes"


def _suivi(name: str, status: dict, texte: str) -> None:
    """Note dans la conversation de suivi (sinon elle reste figée pendant que le Pilote avance)."""
    try:
        import suivi_chat  # noqa: PLC0415
        if texte:
            DIRECT.note(texte)   # 05/12/2026 : 📡 Pilote en direct
        suivi_chat.poster(status, f"{texte}\n\n*{time.strftime('%H:%M')} · projet {name}*")
    except Exception as e:  # noqa: BLE001
        log.warning("[%s] note de suivi impossible : %s", name, e)


TENTATIVES = Path(__file__).with_name("tentatives")


def _garder_tentative(name: str, sid: str, essai: int, suffixe: str = "") -> str:
    """Avant d'annuler un essai raté, garde son travail (patch git, fichiers nouveaux compris) HORS du dépôt :
    l'essai suivant pourra le reprendre au lieu de tout refaire. suffixe (19/11/2026) : « pause » → <sid>-pause.patch."""
    try:
        git(name, "add", "-A", "-N", ".")          # rend visibles les fichiers nouveaux dans le diff
        exclus = [":(exclude).pilote"] + [f":(exclude){f}" for f in FICHIERS_PILOTE_ANIM]
        patch = git(name, "diff", "HEAD", "--binary", "--", ".", *exclus).stdout
        if not patch.strip():
            return ""
        d = TENTATIVES / name
        d.mkdir(parents=True, exist_ok=True)
        p = d / (f"{sid}-{suffixe}.patch" if suffixe else f"{sid}-essai{essai}.patch")
        # 22/11/2026 : écriture ATOMIQUE (une coupure de courant pendant l'écriture ne laisse jamais un patch tronqué)
        tmp = p.with_name(p.name + ".tmp")
        with open(tmp, "w") as f:
            f.write(patch if patch.endswith("\n") else patch + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
        return str(p)
    except Exception as e:  # noqa: BLE001
        log.warning("[%s] travail de l'essai non gardé : %s", name, e)
        return ""


# 22/11/2026 (admin : « en cas de coupure de courant, pas 1 h 15 de perdu ») : pendant une étape, le travail en cours est
# sauvegardé HORS du dépôt toutes les SAUVEGARDE_AUTO_S secondes (<sid>-auto.patch) et réappliqué au redémarrage.
SAUVEGARDE_AUTO_S = int(os.environ.get("PILOTE_SAUVEGARDE_AUTO_S", 600))


POINTS_ETAPE_MAX = 2       # points d'étape par étape ; au-delà, l'échec suit le chemin habituel (essais, découpage)


def _point_d_etape(name: str, sid: str, status: dict, end: StepEnd, ctx: dict | None) -> bool:
    """19/11/2026 (course V12) — limite de tours atteinte SANS conclusion, mais le travail est sain : au lieu de
    l'annuler (E003 : 90 tours, 24 tests verts, capture propre, à 2 tours de conclure → 18 min rejouées), Pilote le
    COMMITE comme « point d'étape » ; l'étape reste à faire et reprend dans un contexte neuf, code en place, sans compter
    un essai raté ni relever la réflexion. Conditions (toutes) : projet logiciel, étape de réalisation, arrêt par la
    limite de tours, des fichiers modifiés, la dernière commande de tests de l'étape RELANCÉE par Pilote réussit, la
    dernière capture du jeu est sans erreur et la dernière mesure de jouabilité n'est pas ❌ ; POINTS_ETAPE_MAX par étape."""
    ctx = ctx or {}
    if (end.outcome != "echec" or not end.resume.startswith("aucune conclusion") or status.get("animation")
            or ctx.get("planning") or not sid.startswith("E")):
        return False
    faits = (status.get("points_etape") or {}).get(sid, 0)
    test = ctx.get("dernier_test") or {}
    if faits >= POINTS_ETAPE_MAX or not test.get("commande"):
        return False
    if (ctx.get("jeu_apercus") and ctx["jeu_apercus"][-1].get("erreurs")) or (
            ctx.get("jeu_mesures") and not ctx["jeu_mesures"][-1].get("ok")):
        return False
    if not [l for l in git(name, "status", "--porcelain").stdout.splitlines() if not l.rstrip().endswith(".pilote/JOURNAL.md")]:
        return False
    try:
        sortie = _run_command(name, test["commande"], 300, {})
    except Exception as e:  # noqa: BLE001
        log.warning("[%s] point d'étape : tests non relancés (%s)", name, e)
        return False
    if not _tour_reussi([("executer", sortie)]):
        log.info("[%s] %s : pas de point d'étape (tests en échec à la limite de tours)", name, sid)
        return False
    append_journal(name, f"{sid} : limite de tours atteinte ({end.resume[:200]}) — travail GARDÉ dans le dépôt (point "
                         f"d'étape {faits + 1}/{POINTS_ETAPE_MAX}, tests verts) ; l'étape continue dans un contexte neuf.")
    git(name, "add", "-A")
    rc = git(name, "-c", "user.name=Pilote Qwen", "-c", "user.email=pilote@localhost", "commit", "-q", "-m",
             f"{sid} : point d'étape {faits + 1} (limite de tours, tests verts) — étape NON terminée")
    if rc.returncode:
        log.error("[%s] point d'étape non commité : %s", name, (rc.stderr or rc.stdout)[:300])
        return False
    for vieux in (TENTATIVES / name).glob(f"{sid}-*.patch"):       # ces essais sont maintenant dans le dépôt
        vieux.rename(vieux.with_suffix(".patch.integre"))
    status["points_etape"] = {**(status.get("points_etape") or {}), sid: faits + 1}
    status["echec_motif"] = end.resume[:300]
    status["etape"] = None
    _suivi(name, status, f"⏱️ **{sid} : limite de tours atteinte, travail gardé** (point d'étape commité, tests verts) — "
                         "Qwen reprend l'étape dans un contexte neuf, sans rien refaire.")
    save_status(name, status)
    log.info("[%s] %s : point d'étape commité (limite de tours, tests verts)", name, sid)
    return True


def _fin_decoupe(name: str, status: dict, end: StepEnd) -> None:
    """Fin de la mission DECOUPE : valide le nouveau plan, ou retombe sur un dernier essai normal de l'étape."""
    plan_path = pilot_path(name, "PLAN.md")
    mere = status.pop("decouper", None)
    steps = parse_steps(read_text(plan_path))
    ids = {s for _, s, _ in steps}
    nouvelles = [s for st, s, _ in steps if st == " " and s.startswith(mere or "\0") and s != mere]
    avant = git(name, "show", "HEAD:.pilote/PLAN.md").stdout
    perdues = [s for st, s, _ in parse_steps(avant) if s != mere and s not in ids]
    if end.outcome == "ok" and mere and mere not in ids and 2 <= len(nouvelles) <= 6 and not perdues:
        status["sous_etapes"] = {**(status.get("sous_etapes") or {}), **{s: mere for s in nouvelles}}
        status.update(essais=0, etape=None)
        if end.passation.strip():
            write_text(pilot_path(name, "ETAT.md"), end.passation.strip() + "\n")
        append_journal(name, f"{mere} découpée en {len(nouvelles)} sous-étapes ({', '.join(nouvelles)}) : {end.resume}")
        git(name, "add", "-A")
        git(name, "commit", "-q", "-m", f"{mere} : découpée en {', '.join(nouvelles)}")
        _suivi(name, status, f"✂️ **{mere} découpée** en {len(nouvelles)} petites étapes ({', '.join(nouvelles)}) après 2 essais ratés — {end.resume[:500]}")
        log.info("[%s] %s découpée en %s", name, mere, nouvelles)
    else:
        reset_worktree(name)
        motif = end.resume or end.outcome
        if end.outcome == "ok":
            motif = (f"le découpage a fait disparaître d'autres étapes ({', '.join(perdues[:6])})" if perdues else
                     f"plan non conforme (il faut remplacer {mere} par 2 à 6 étapes {mere}1, {mere}2…)")
        append_journal(name, f"Découpage de {mere} raté ({motif[:300]}) : dernier essai normal de l'étape.")
        status["decoupe_ratee"] = mere
        status["etape"] = None
        log.info("[%s] découpage de %s raté : %s", name, mere, motif[:200])
    save_status(name, status)


def _annoncer_estimation(name: str, status: dict, quand: str) -> dict:
    """18/11/2026 — « Estimation : N étapes ≈ X h » : journal + section `## Estimation` de la passation + status.json
    (pilote_etat l'affiche). Appelée AVANT le commit de fin d'étape, pour que journal et passation partent avec lui."""
    est = estimer_duree(read_text(pilot_path(name, "PLAN.md")), status)
    texte = texte_estimation(est)
    status["estimation"] = {**est, "texte": texte, "quand": quand, "calculee": time.strftime("%Y-%m-%d %H:%M:%S")}
    append_journal(name, f"{texte} — {quand}.")
    try:
        _modifier_passation(name, "Estimation", f"{texte}\n(calculée par Pilote — {quand}, {time.strftime('%d/%m %H:%M')} ; "
                            "réactualisée à chaque fin de partie)", "remplacer")
    except Exception as e:  # noqa: BLE001
        log.warning("[%s] estimation non inscrite dans la passation : %s", name, e)
    return est


def _mesurer_etape(status: dict, sid: str, ctx: dict | None, reussie: bool) -> None:
    """Chrono d'une étape de réalisation, essais ratés compris (status["temps_etape"] cumule les essais) : à la réussite,
    la durée rejoint status["durees_etapes"] (40 dernières, en secondes : base de l'estimation) et le compteur d'étapes
    rapides (signal « tes étapes sont trop petites ») est tenu."""
    t0 = (ctx or {}).get("t_debut")
    if not t0 or not sid.startswith("E"):
        return
    cumul = status.get("temps_etape") or {}
    duree = (cumul.get("s", 0) if cumul.get("sid") == sid else 0) + max(0.0, time.time() - t0)
    if not reussie:
        status["temps_etape"] = {"sid": sid, "s": round(duree)}
        return
    status.pop("temps_etape", None)
    if str((ctx or {}).get("titre") or "").lower().startswith(("détailler la partie", "detailler la partie")):
        return
    status["durees_etapes"] = ((status.get("durees_etapes") or []) + [round(duree)])[-40:]
    status["etapes_rapides"] = status.get("etapes_rapides", 0) + 1 if duree < ETAPE_RAPIDE_S else 0


def finish_step(name: str, sid: str, end: StepEnd, ctx: dict | None = None) -> bool:
    """Renvoie True si l'étape est validée (plan coché, commit fait) — condition pour enchaîner la suivante."""
    status = load_status(name)
    plan_path = pilot_path(name, "PLAN.md")
    if sid == "DECOUPE":
        _fin_decoupe(name, status, end)
        return False
    planning = sid in ("PLAN", "REPLAN")
    logiciel = not status.get("animation")
    if end.outcome == "ok" and planning and not parse_steps(read_text(plan_path)):
        end = StepEnd("echec", "plan absent ou mal formé")
    if end.outcome == "ok":
        fin_partie = logiciel and not planning and termine_la_partie(read_text(plan_path), sid)
        if not planning:
            write_text(plan_path, set_step_state(read_text(plan_path), sid, "x"))
            # 05/12/2026 — garde anti-boucle : si l'étape reste « [ ] » après avoir été cochée, c'est
            # que son id est présent en double dans le plan (une re-planification l'a réutilisé). Le
            # sélecteur la re-servirait sans fin. On met le projet en pause et on prévient l'admin au
            # lieu de boucler (incident a third-party game-data du 04/12 : 85 re-services de E1001).
            if any(st == " " and s0 == sid for st, s0, _ in parse_steps(read_text(plan_path))):
                status["statut"] = "bloque"
                status["etape"] = None
                dups = ", ".join(sorted(set(duplicate_step_ids(read_text(plan_path))))) or sid
                msg = (f"L'étape {sid} a été cochée mais reste « [ ] » : identifiant(s) en double dans le plan "
                       f"({dups}). Projet mis en pause pour éviter une boucle. Corrige les ids dupliqués "
                       f"(un id unique par étape) puis relance, ou passe le projet en « termine ».")
                append_journal(name, f"{sid} : {msg}")
                _anim_notifier_admin(name, f"⛔ Pilote {name} en pause (id en double)", msg, cle=f"dup-{name}")
                save_status(name, status)
                return False
        if (end.passation or "").strip():   # 16/11/2026 : passation facultative ; absente = ETAT.md tel que modifié (modifier_passation)
            write_text(pilot_path(name, "ETAT.md"), end.passation.strip() + "\n")
        if planning:   # correction 1 (16/11/2026) : « Projet pas encore commencé… » ne survit pas au plan
            _retirer_texte_provisoire(name)
        append_journal(name, f"{sid} terminée : {end.resume}")
        # 18/11/2026 : durée estimée annoncée (après le plan, après une re-planification, à chaque fin de partie)
        annonce = ""
        if logiciel:
            if not planning:
                _mesurer_etape(status, sid, ctx, True)
            regroupement = sid == "REPLAN" and status.get("replan_mode") == "regroupement"
            if regroupement:
                avant = sum(1 for st, _, _ in parse_steps(git(name, "show", "HEAD:.pilote/PLAN.md").stdout) if st == " ")
                apres = sum(1 for st, _, _ in parse_steps(read_text(plan_path)) if st == " ")
                append_journal(name, f"Regroupement du plan : {avant} → {apres} étapes restantes.")
            if planning or fin_partie:
                quand = ("après l'écriture du plan" if sid == "PLAN" else "après le regroupement du plan" if regroupement
                         else "après la re-planification" if sid == "REPLAN" else f"fin de partie ({sid})")
                est = _annoncer_estimation(name, status, quand)
                annonce = f"\n\n⏱️ {status['estimation']['texte']}"
                seuil = SEUIL_ESTIMATION_H.get(status.get("profil") or "")
                if sid == "PLAN" and seuil and est["heures"] > seuil and not status.get("regroupement_demande"):
                    # UNE seule fois par projet (regroupement_demande reste vrai) : jamais de boucle plan ↔ regroupement
                    status["regroupement_demande"] = True
                    _demander_regroupement(status, f"le plan compte {est['etapes']} étapes ≈ {est['heures']:g} h, au-delà du "
                                           f"repère de {seuil:g} h du profil {PROFILES[status['profil']]['label']}")
                    append_journal(name, f"Durée estimée au-dessus du repère du profil ({seuil:g} h) : Qwen est renvoyé UNE "
                                         "fois regrouper ses étapes avant de démarrer.")
                    annonce += f" — au-dessus du repère du profil ({seuil:g} h) : regroupement des étapes demandé à Qwen."
        git(name, "add", "-A")
        rc = git(name, "-c", "user.name=Pilote Qwen", "-c", "user.email=pilote@localhost",   # identité fixe (12/11)
                 "commit", "-q", "-m", f"{sid} : {end.resume[:200]}")
        if rc.returncode:
            log.error("[%s] COMMIT ÉCHOUÉ pour %s : %s", name, sid, (rc.stderr or rc.stdout)[:300])
        if not planning:
            _plancher(name, status, bool((ctx or {}).get("essai") or (ctx or {}).get("escalades")))
        status.update(essais=0, etape=None)
        status.pop("echec_motif", None)
        image = _anim_image_suivi(status, (ctx or {}).get("anim_derniere_image")) if status.get("animation") else ""
        _suivi(name, status, f"🧭 **{sid} terminée** ({_avancement(name)}) — {end.resume}{image}{annonce}")
        if sid == "PLAN":
            status["statut"] = "en_cours"
        if sid == "REPLAN":
            status["replanifier"] = False
            status.pop("replan_mode", None)
            status.pop("replan_raison", None)
        save_status(name, status)
        backup_project(name, force=planning)
        log.info("[%s] %s validée et commitée", name, sid)
        return rc.returncode == 0

    if logiciel and not planning:
        _mesurer_etape(status, sid, ctx, False)
        if _point_d_etape(name, sid, status, end, ctx):     # 19/11/2026 : limite de tours, travail sain → gardé, pas annulé
            return False

    tentative = _garder_tentative(name, sid, status.get("essais", 0) + 1)
    plan_essai = read_text(plan_path)          # un affinage du plan fait pendant l'essai (étape découpée…) survit à l'annulation
    reset_worktree(name)
    if plan_essai and not planning and plan_essai != read_text(plan_path) and parse_steps(plan_essai):
        for s0 in {s for st, s, _ in parse_steps(read_text(plan_path)) if st == "x"}:
            plan_essai = set_step_state(plan_essai, s0, "x")
        write_text(plan_path, plan_essai)
        git(name, "add", ".pilote/PLAN.md")
        git(name, "commit", "-q", "-m", f"{sid} : plan affiné pendant un essai raté (gardé)")
        if sid not in {s for st, s, _ in parse_steps(plan_essai) if st == " "}:   # Qwen a lui-même découpé l'étape
            status.update(essais=0, etape=None)
            append_journal(name, f"{sid} échouée mais déjà redécoupée par Qwen dans le plan : on passe aux nouvelles étapes.")
            _suivi(name, status, f"✂️ **{sid} redécoupée** dans le plan pendant l'essai — on enchaîne sur les nouvelles étapes.")
            save_status(name, status)
            return False
    if logiciel and sid == "REPLAN" and status.get("replan_mode") == "regroupement":
        # 18/11/2026 : un regroupement qui n'aboutit pas n'est JAMAIS bloquant ni retenté : le plan actuel reste valable.
        for cle in ("replan_mode", "replan_raison"):
            status.pop(cle, None)
        status.update(replanifier=False, essais=0, etape=None)
        append_journal(name, f"Regroupement du plan non abouti ({(end.resume or end.outcome)[:300]}) : on continue avec le plan actuel.")
        save_status(name, status)
        log.info("[%s] regroupement non abouti : plan actuel gardé", name)
        return False
    status["essais"] = status.get("essais", 0) + 1
    reason = end.resume or end.outcome
    status["echec_motif"] = reason[:300]       # 19/11/2026 : lu par run_step (réapplication du travail, réflexion)
    titre = next((t for st, s, t in parse_steps(read_text(plan_path)) if s == sid), "")
    if (not planning and end.outcome != "bloque" and status["essais"] == MAX_ATTEMPTS - 1
            and sid not in (status.get("sous_etapes") or {}) and status.get("decoupe_ratee") != sid
            and not titre.lower().startswith(("détailler la partie", "detailler la partie"))):
        status["decouper"] = sid
        append_journal(name, f"{sid} échouée (essai {status['essais']}/{MAX_ATTEMPTS}), code gardé dans {tentative or '(rien)'} : {reason} → découpage en sous-étapes.")
        _suivi(name, status, f"⚠️ **{sid} non validée** (essai {status['essais']}/{MAX_ATTEMPTS}) — {reason[:400]}\n\n"
                             "✂️ Au lieu d'un 3ᵉ essai identique, Qwen va **découper l'étape en petites étapes**.")
        status["etape"] = None
        save_status(name, status)
        log.info("[%s] %s : %s → découpage", name, sid, end.outcome)
        return False
    if end.outcome == "bloque" or status["essais"] >= MAX_ATTEMPTS:
        if planning:
            status["statut"] = "bloque"
            append_journal(name, f"{'Planification' if sid == 'PLAN' else 'Re-planification'} impossible : {reason}")
        else:
            write_text(plan_path, set_step_state(read_text(plan_path), sid, "!"))
            append_journal(name, f"{sid} BLOQUÉE après {status['essais']} essai(s) : {reason}")
            git(name, "add", "-A")
            git(name, "commit", "-q", "-m", f"{sid} : bloquée")
        status["essais"] = 0
    else:
        # 19/11/2026 : « code annulé » inquiétait à tort — le travail est gardé et repris à l'essai suivant
        append_journal(name, f"{sid} échouée (essai {status['essais']}/{MAX_ATTEMPTS}), " +
                       (f"travail gardé dans {tentative} et repris à l'essai suivant" if tentative and not planning
                        else "code annulé") + f" : {reason}")
    _suivi(name, status, f"⚠️ **{sid} non validée** (essai {status['essais'] or MAX_ATTEMPTS}/{MAX_ATTEMPTS}) — {reason[:600]}")
    status["etape"] = None
    save_status(name, status)
    log.info("[%s] %s : %s", name, sid, end.outcome)
    return False


_BAC_PANNE = ""


def main() -> None:
    global _BAC_PANNE
    log.info("Pilote démarré, dossier des projets : %s", project_dir("x").parent)
    try:
        _BAC_PANNE = bac_a_sable.verifier()
    except Exception as e:
        _BAC_PANNE = f"auto-contrôle impossible : {e}"
    if _BAC_PANNE:
        log.error("BAC À SABLE EN PANNE → executer refusé : %s", _BAC_PANNE)
        subprocess.run(["bash", str(Path.home() / "scripts/ai_orchestrator/notif_admin.sh"), "🔒 Pilote : bac à sable en panne",
                        f"executer est refusé tant que le verrou ne tient pas : {_BAC_PANNE}"[:300]], timeout=30)
    else:
        log.info("Bac à sable admin libre vérifié (calque, ~/scripts en lecture, clés et processus masqués, systemctl en lecture)")
    orphelin = _temoin_orphelin()
    if orphelin:
        log.warning("%s", orphelin)
    for n in list_projects():
        st = load_status(n)
        if st.get("statut") in ACTIVE_STATUSES and st.get("etape"):
            append_journal(n, f"Reprise après redémarrage du pilote : {st['etape']} recommencée depuis le dernier commit.")
    while True:
        _anim_reveil()   # films en attente de rendu / de validation : reprise quand c'est prêt (toutes les 2 min)
        active = [n for n in list_projects() if load_status(n).get("statut") in ACTIVE_STATUSES]
        if not active:
            time.sleep(IDLE_SLEEP)
            continue
        name = min(active, key=lambda n: load_status(n).get("mis_a_jour", ""))
        if _creneau_bloque(name):
            time.sleep(60)
            continue
        try:
            run_step(name)
        except Exception:  # noqa: BLE001
            log.exception("[%s] erreur inattendue", name)
            append_journal(name, "Erreur inattendue du pilote (voir journal système), nouvel essai dans 60 s.")
            time.sleep(60)


if __name__ == "__main__":
    main()
