"""Shared project layout, size profiles, durability and backups for the pilot runner and its MCP tool server."""
import contextlib
import fcntl
import json
import os
import re
import threading
import shutil
import subprocess
import time
import unicodedata
from pathlib import Path

PROJECTS_ROOT = Path("/home/user/workspace/projets")
BACKUP_ROOT = PROJECTS_ROOT / ".sauvegardes"
PILOT_DIR = ".pilote"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,48}$")
STEP_RE = re.compile(r"^\s*- \[( |x|!)\] (E\d+)\b\s*[—:-]?\s*(.*)$", re.MULTILINE)
PART_RE = re.compile(r"^## .*$", re.MULTILINE)

ACTIVE_STATUSES = ("planification", "en_cours")
# Projets d'animation (Plateau, 14/11/2026) : statuts d'ATTENTE, non actifs (le runner ne lance aucune étape).
# attente_validation : une étape « VALIDATION : … » attend la décision de l'utilisateur (ntfy, page web, pilote_valider) ;
# attente_rendu : « MONTAGE : <ep> » attend la fin des rendus (le worker anim-rendu remet le projet en_cours).
WAITING_STATUSES = ("attente_validation", "attente_rendu")
STATUS_LABELS = {"planification": "planification du plan", "en_cours": "en cours", "pause": "en pause",
                 "arrete": "arrêté", "termine": "terminé", "bloque": "bloqué",
                 "attente_validation": "en attente de la validation de l'utilisateur",
                 "attente_rendu": "en attente de la fin des rendus"}
PROJECT_TYPES = ("logiciel", "animation")
ANIMATION_ROOT = Path("/home/user/scripts/animation")     # moteur Plateau (paquet plateau, méthode, carnet)
REFERENCES_MAX = 20
REFERENCE_MAX_BYTES = 50 * 1024 * 1024
BACKUP_EVERY_S = 6 * 3600
BACKUPS_KEPT = 20

# Size profiles, smallest to largest. "progressif" plans only detail a part when it is reached.
# "reflexion" = Halogen reasoning effort; "lecture" = how much Qwen re-reads and re-tests its own work.
# 18/11/2026 (admin, « estimation par contenu ») : un profil se définit par la TAILLE DE L'OUVRAGE ("ouvrage"), plus par un
# quota d'étapes. Une étape = une fonctionnalité ou un module cohérent, terminé et testé (≈ 20-40 min de Qwen).
# "etapes" est un MAXIMUM conseillé (jamais un minimum à remplir) : le projet guitare du 18/11 (profil Moyen « 80 à 200 »)
# avait été découpé en 122 étapes de ~7 min là où 10 suffisaient.
# "tours" : +20 partout (étapes 3 à 5 fois plus grosses ; une étape de ~20 min mesurée le 13/11 = 70-85 tours) — le
# compte à rebours « il te reste 15 tours » pousserait sinon Qwen à bâcler ; le plafond selon le progrès (+10 tant qu'il
# avance, jusqu'à TOURS_PLAFOND_ABSOLU) reste le vrai garde-fou.
PROFILES = {
    "mini":        {"label": "Mini projet",        "etapes": "1 à 5",     "tours": 50,  "tests": 8,  "reflexion": "low",    "lecture": "leger",      "plan": "complet",
                    "ouvrage": "un script ou un utilitaire à une seule fonction (1 à 3 fichiers)"},
    "petit":       {"label": "Petit projet",       "etapes": "5 à 12",    "tours": 60,  "tests": 10, "reflexion": "low",    "lecture": "leger",      "plan": "complet",
                    "ouvrage": "un outil ou une petite application complète : quelques fonctionnalités, une poignée de modules, un seul écran ou une ligne de commande"},
    "projet":      {"label": "Projet",             "etapes": "12 à 25",   "tours": 70,  "tests": 12, "reflexion": "medium", "lecture": "normal",     "plan": "complet",
                    "ouvrage": "une application complète d'un seul domaine : une à deux dizaines de modules (cœur, interface, import/export, emballage)"},
    "moyen":       {"label": "Moyen projet",       "etapes": "25 à 50",   "tours": 80,  "tests": 15, "reflexion": "medium", "lecture": "normal",     "plan": "complet",
                    "ouvrage": "une application riche à plusieurs sous-systèmes qui interagissent (éditeur + moteur + formats + greffons…)"},
    "gros":        {"label": "Gros projet",        "etapes": "50 à 100",  "tours": 90,  "tests": 15, "reflexion": "medium", "lecture": "approfondi", "plan": "progressif",
                    "ouvrage": "un logiciel professionnel complet d'un domaine (des dizaines de milliers de lignes)"},
    "tres_gros":   {"label": "Très gros projet",   "etapes": "100 à 200", "tours": 100, "tests": 20, "reflexion": "high",   "lecture": "approfondi", "plan": "progressif",
                    "ouvrage": "une suite ou une plate-forme : plusieurs applications ou services qui partagent un socle"},
    "enorme":      {"label": "Énorme projet",      "etapes": "200 à 400", "tours": 110, "tests": 20, "reflexion": "high",   "lecture": "maximal",    "plan": "progressif",
                    "ouvrage": "un logiciel de l'envergure d'un environnement de développement ou d'un moteur de jeu complet"},
    "gigantesque": {"label": "Gigantesque projet", "etapes": "400 et plus, sans limite", "tours": 120, "tests": 25, "reflexion": "high", "lecture": "maximal", "plan": "progressif",
                    "ouvrage": "un logiciel de l'échelle de Photoshop ou Premiere"},
}
# Films d'animation (moteur Plateau) : comportement FIGÉ tel qu'avant le 18/11/2026 — leurs étapes (un plan, un actif, une
# validation, un rendu) ne sont pas des « fonctionnalités » ; ils gardent leurs fourchettes et leurs tours.
PROFILS_FILM = {
    "mini":        {"etapes": "3 à 10",     "tours": 30},
    "petit":       {"etapes": "10 à 30",    "tours": 40},
    "projet":      {"etapes": "30 à 80",    "tours": 50},
    "moyen":       {"etapes": "80 à 200",   "tours": 60},
    "gros":        {"etapes": "200 à 400",  "tours": 70},
    "tres_gros":   {"etapes": "400 à 700",  "tours": 80},
    "enorme":      {"etapes": "700 à 1000", "tours": 90},
    "gigantesque": {"etapes": "1000 et plus, sans limite", "tours": 100},
}
AUTO = "automatique"
PROFILE_ORDER = list(PROFILES)

# 18/11/2026 — durée estimée annoncée (projets logiciels). DUREE_ETAPE_DEFAUT_MIN sert tant que le projet n'a pas
# ESTIMATION_MIN_MESURES étapes mesurées. Calibrage (JOURNAL.md des projets existants, écart entre deux « terminée ») :
# étapes minuscules = médiane 2-9 min (pic-et-plume 3, guitare 7, calculatrice 9) ; étapes « une fonctionnalité » avec
# contrôles d'écran = médiane 28-40 min (roublard-ldv 28, voltcalc-android 40). Une étape nouvelle manière regroupe
# plusieurs étapes minuscules : 20 min = le BAS de l'ordre de grandeur visé (20-40 min) — sous-estimation assumée
# (préférence de l'admin), corrigée par la moyenne MESURÉE du projet dès la 3e étape terminée.
DUREE_ETAPE_DEFAUT_MIN = 20
ESTIMATION_MIN_MESURES = 3
# Au-delà de ce nombre d'heures estimées, le plan est renvoyé UNE fois à Qwen pour regrouper ses étapes. Repère = haut
# de la fourchette du profil × 20 min (mini 6, petit 12, projet 24, moyen 48, gros 99… étapes au plus sans renvoi). None = pas de repère.
SEUIL_ESTIMATION_H = {"mini": 2, "petit": 4, "projet": 8, "moyen": 16, "gros": 33, "tres_gros": 66, "enorme": 133,
                      "gigantesque": None}

# Verification depth. The runner enforces "exige" before accepting terminer_etape.
READING = {
    # "consigne" = vérification COMPLÈTE (fin de partie, et films) ; "consigne_etape" = vérification proportionnée d'une
    # étape ordinaire (18/11/2026). "exige" est contrôlé par le runner à terminer_etape dans les deux cas.
    "leger": {"label": "Légère", "exige": "tests_lances",
              "consigne": "Lecture LÉGÈRE : exécute les tests de l'étape et la suite complète une fois avant de conclure. Pas de relecture systématique du code.",
              "consigne_etape": "Lecture LÉGÈRE : exécute les tests concernés par cette étape une fois avant de conclure. Pas de relecture systématique du code."},
    "normal": {"label": "Normale", "exige": "tests_apres_modif",
               "consigne": "Lecture NORMALE : après ta DERNIÈRE modification de fichier, relance la suite complète des tests ; relis une fois les fichiers modifiés.",
               "consigne_etape": "Lecture NORMALE : après ta DERNIÈRE modification de fichier, relance les tests concernés par cette étape ; relis une fois les fichiers modifiés."},
    "approfondi": {"label": "Approfondie", "exige": "tests_et_diff_apres_modif",
                   "consigne": "Lecture APPROFONDIE : après ta dernière modification, relis le diff complet (`git diff` via executer), relance la suite complète des tests, et vérifie le critère de bout en bout en lançant réellement le programme sur un cas concret.",
                   "consigne_etape": "Lecture APPROFONDIE : après ta dernière modification, relis le diff complet (`git diff` via executer), relance les tests concernés par cette étape, et vérifie le critère de bout en bout en lançant réellement le programme sur un cas concret."},
    "maximal": {"label": "Maximale", "exige": "tests_et_diff_apres_modif",
                "consigne": "Lecture MAXIMALE : en plus de la lecture approfondie, ajoute des tests de cas limites, relis le diff (`git diff`) en cherchant activement les régressions et les incohérences avec le reste du code, et relance la suite complète après chaque correction.",
                "consigne_etape": "Lecture MAXIMALE : en plus de la lecture approfondie, ajoute des tests de cas limites, relis le diff (`git diff`) en cherchant activement les régressions et les incohérences avec le reste du code, et relance les tests concernés après chaque correction."},
}
READING_ORDER = list(READING)


def normalize_reading(value: str) -> str:
    v = _fold(value or "")
    for key, r in READING.items():
        if v in (key, _fold(r["label"])) or v.startswith(key[:4]):
            return key
    raise ValueError(f"niveau de lecture inconnu : « {value} ». Niveaux : {', '.join(r['label'] for r in READING.values())}")


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z]+", "_", text).strip("_")


def normalize_profile(value: str) -> str:
    """Accept 'gros', 'Gros projet', 'très gros', 'Énorme projet', 'auto'... → canonical key."""
    v = _fold(value or AUTO).removesuffix("_projet")
    if v in ("auto", "automatique", ""):
        return AUTO
    if v in PROFILES:
        return v
    for key, p in PROFILES.items():
        if _fold(p["label"]).removesuffix("_projet") == v:
            return key
    raise ValueError(f"profil inconnu : « {value} ». Profils : {', '.join(p['label'] for p in PROFILES.values())}, Automatique")


def profile_settings(key: str, animation: bool = False) -> dict:
    # Before Qwen has chosen (automatique), plan with mid-size settings.
    k = key if key in PROFILES else "projet"
    return {**PROFILES[k], **PROFILS_FILM[k]} if animation else PROFILES[k]


def describe_profiles(animation: bool = False) -> str:
    if animation:   # films : texte d'avant le 18/11/2026, inchangé
        lines = [f"- {p['label']} ({k}) : étapes {PROFILS_FILM[k]['etapes']}, {PROFILS_FILM[k]['tours']} tours/étape, {p['tests']} tests max/étape, "
                 f"réflexion {p['reflexion']}, lecture {READING[p['lecture']]['label'].lower()}, plan {p['plan']}"
                 for k, p in PROFILES.items()]
        return "\n".join(lines + ["- Automatique : Qwen analyse le projet (et cherche sur Internet si besoin) puis choisit le profil.",
                                  "Le niveau de lecture (légère, normale, approfondie, maximale) peut être réglé à part."])
    lines = [f"- {p['label']} ({k}) : {p['ouvrage']} — étapes : {p['etapes']} (maximum conseillé), {p['tours']} tours/étape, "
             f"{p['tests']} tests max/étape, réflexion {p['reflexion']}, lecture {READING[p['lecture']]['label'].lower()}, plan {p['plan']}"
             for k, p in PROFILES.items()]
    return "\n".join(lines + [
        "Une étape = une fonctionnalité ou un module cohérent, terminé et testé (environ 20 à 40 min de travail). Le nombre "
        "d'étapes est un MAXIMUM conseillé, pas un quota à remplir.",
        "- Automatique : Qwen analyse le projet (projets GitHub similaires, Internet si besoin) puis choisit le profil ; "
        "en cas de doute, le profil INFÉRIEUR (il peut monter ou ajouter des étapes en cours de route).",
        "Le niveau de lecture (légère, normale, approfondie, maximale) peut être réglé à part."])


# ── 18/11/2026 : parties du plan (`## Partie N`), fin de partie, durée estimée ──
def parties_du_plan(plan: str) -> list[tuple[str, list[tuple[str, str, str]]]]:
    """[(titre de la partie, [(état, id, titre)…])…] dans l'ordre du fichier. Les étapes placées avant le premier titre
    `## …` (ou un plan sans aucun titre) forment une partie au titre vide."""
    headers = list(PART_RE.finditer(plan))
    out = []
    avant = parse_steps(plan[:headers[0].start()] if headers else plan)
    if avant:
        out.append(("", avant))
    for i, h in enumerate(headers):
        corps = plan[h.end():headers[i + 1].start() if i + 1 < len(headers) else len(plan)]
        out.append((h.group(0).strip(), parse_steps(corps)))
    return out


def partie_de(plan: str, sid: str) -> int | None:
    """Indice (dans parties_du_plan) de la partie qui contient l'étape sid, ou None."""
    for i, (_, etapes) in enumerate(parties_du_plan(plan)):
        if any(s == sid for _, s, _ in etapes):
            return i
    return None


def termine_la_partie(plan: str, sid: str) -> bool:
    """Vrai si sid est la DERNIÈRE étape à faire de sa partie (plus aucune autre étape `[ ]` dans la même partie)."""
    i = partie_de(plan, sid)
    if i is None:
        return False
    return not any(st == " " and s != sid for st, s, _ in parties_du_plan(plan)[i][1])


def extrait_partie(plan: str, sid: str) -> str:
    """Titre + étapes de la partie de sid (pour une mission enchaînée : pas besoin de renvoyer tout le plan)."""
    i = partie_de(plan, sid)
    if i is None:
        return ""
    titre, etapes = parties_du_plan(plan)[i]
    return "\n".join(([titre] if titre else []) + [f"- [{st}] {s} — {t}" for st, s, t in etapes])


def _est_detail(titre: str) -> bool:
    return titre.lower().startswith(("détailler la partie", "detailler la partie"))


def estimer_duree(plan: str, status: dict) -> dict:
    """Durée estimée du travail RESTANT : étapes à faire × durée moyenne d'une étape — moyenne mesurée sur les étapes
    terminées du projet (status["durees_etapes"], en secondes) dès ESTIMATION_MIN_MESURES mesures, sinon
    DUREE_ETAPE_DEFAUT_MIN. Les étapes « Détailler la partie N » (plan progressif) sont comptées à part : leur contenu
    n'est pas encore connu."""
    a_faire = [(s, t) for st, s, t in parse_steps(plan) if st == " "]
    a_detailler = sum(1 for _, t in a_faire if _est_detail(t))
    n = len(a_faire) - a_detailler
    durees = [d for d in (status.get("durees_etapes") or []) if isinstance(d, (int, float)) and d > 0]
    mesuree = len(durees) >= ESTIMATION_MIN_MESURES
    minutes = (sum(durees) / len(durees) / 60) if mesuree else float(DUREE_ETAPE_DEFAUT_MIN)
    return {"etapes": n, "parties_a_detailler": a_detailler, "min_par_etape": round(minutes, 1),
            "minutes": round(n * minutes), "heures": round(n * minutes / 60, 1), "mesuree": mesuree, "mesures": len(durees)}


def texte_estimation(est: dict) -> str:
    """« Estimation : N étapes ≈ X h (…) » — la même phrase dans le journal, la passation et pilote_etat."""
    h = est["heures"]
    duree = f"{h:g} h".replace(".", ",") if est["minutes"] >= 60 else f"{est['minutes']} min"
    source = (f"moyenne mesurée sur {est['mesures']} étapes du projet" if est["mesuree"]
              else "valeur par défaut, pas encore assez d'étapes mesurées")
    reste = (f" ; {est['parties_a_detailler']} partie(s) pas encore détaillée(s), non comptée(s)"
             if est["parties_a_detailler"] else "")
    par_etape = f"{est['min_par_etape']:g}".replace(".", ",")
    return f"Estimation : {est['etapes']} étapes ≈ {duree} ({par_etape} min par étape, {source}{reste})"


def project_reading(status: dict) -> str:
    """Explicit per-project reading level, else the profile's default."""
    return status.get("lecture") or profile_settings(status.get("profil") or "projet")["lecture"]


def project_dir(name: str) -> Path:
    if not NAME_RE.match(name):
        raise ValueError("nom de projet invalide (minuscules, chiffres, - et _ uniquement)")
    return PROJECTS_ROOT / name


def pilot_path(name: str, filename: str) -> Path:
    return project_dir(name) / PILOT_DIR / filename


def read_text(path: Path, default: str = "") -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return default


def write_text(path: Path, content: str) -> None:
    """Atomic and fsync'd: a power cut leaves either the old or the new file, never a torn one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    dir_fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def load_status(name: str) -> dict:
    return json.loads(read_text(pilot_path(name, "status.json"), "{}") or "{}")


_VERROUS_TENUS = threading.local()


@contextlib.contextmanager
def verrou_status(name: str):
    """Verrou fcntl exclusif de .pilote/status.json (fichier status.json.lock) : le MÊME que
    plateau.validations._maj_status (réponse de l'utilisateur à une validation). Réentrant dans un même fil."""
    tenus = getattr(_VERROUS_TENUS, "noms", None)
    if tenus is None:
        tenus = _VERROUS_TENUS.noms = {}
    if tenus.get(name):
        tenus[name] += 1
        try:
            yield
        finally:
            tenus[name] -= 1
        return
    chemin = pilot_path(name, "status.json")
    chemin.parent.mkdir(parents=True, exist_ok=True)
    with open(str(chemin) + ".lock", "a+") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        tenus[name] = 1
        try:
            yield
        finally:
            tenus[name] = 0
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def _ecrire_status(name: str, status: dict, consommer_reponse: bool) -> None:
    """Écriture sous verrou. Films (14/11, B1) : une réponse de validation (validation_reponse) écrite par
    l'utilisateur entre la lecture et l'écriture de ce status n'est JAMAIS écrasée — sauf consommer_reponse=True
    (le runner vient de la traiter)."""
    if not consommer_reponse and "validation_reponse" not in status:
        try:
            disque = json.loads(read_text(pilot_path(name, "status.json"), "{}") or "{}")
        except ValueError:
            disque = {}
        vr = disque.get("validation_reponse") if isinstance(disque, dict) else None
        if vr:
            status["validation_reponse"] = vr
            if status.get("statut") == "attente_validation":
                status["statut"] = "en_cours"
    status["mis_a_jour"] = time.strftime("%Y-%m-%d %H:%M:%S")
    write_text(pilot_path(name, "status.json"), json.dumps(status, ensure_ascii=False, indent=2))


def save_status(name: str, status: dict, consommer_reponse: bool = False) -> None:
    """Films d'animation : écriture sous le verrou partagé avec plateau.validations (voir _ecrire_status).
    Projets logiciels : écriture simple, comme avant (aucun fichier .lock créé dans le projet)."""
    if not status.get("animation"):
        status["mis_a_jour"] = time.strftime("%Y-%m-%d %H:%M:%S")
        write_text(pilot_path(name, "status.json"), json.dumps(status, ensure_ascii=False, indent=2))
        return
    with verrou_status(name):
        _ecrire_status(name, status, consommer_reponse)


def modifier_status(name: str, modif, consommer_reponse: bool = False) -> dict:
    """Lecture-modification-écriture ATOMIQUE de status.json sous le verrou partagé (films) : modif(status) modifie
    le dict relu sur le disque (jamais une copie périmée). Renvoie le status écrit."""
    if not load_status(name).get("animation"):      # projets logiciels : pas de verrou (comportement d'avant)
        status = load_status(name)
        modif(status)
        save_status(name, status)
        return status
    with verrou_status(name):
        status = load_status(name)
        modif(status)
        _ecrire_status(name, status, consommer_reponse)
        return status


def list_projects() -> list[str]:
    if not PROJECTS_ROOT.exists():
        return []
    return sorted(p.name for p in PROJECTS_ROOT.iterdir() if (p / PILOT_DIR / "status.json").exists())


def parse_steps(plan: str) -> list[tuple[str, str, str]]:
    """(state, id, title) for each checklist step, in file order; state is ' ', 'x' or '!'."""
    return [(m.group(1), m.group(2), m.group(3).strip()) for m in STEP_RE.finditer(plan)]


def duplicate_step_ids(plan: str) -> list[str]:
    seen, dups = set(), []
    for _, sid, _ in parse_steps(plan):
        if sid in seen:
            dups.append(sid)
        seen.add(sid)
    return dups


def set_step_state(plan: str, step_id: str, state: str) -> str:
    # 05/12/2026 : coche d'abord l'occurrence encore OUVERTE « [ ] » de cet id. Sans ça, si le plan
    # porte deux fois le même id (ex. une re-planification qui réutilise E1001), count=1 modifiait la
    # PREMIÈRE ligne — souvent déjà « [x] » — et l'étape réellement en cours restait « [ ] » : le
    # sélecteur la re-servait indéfiniment (boucle a third-party game-data du 04/12).
    ouverte = rf"^(\s*- \[)[ ](\] {re.escape(step_id)}\b)"
    if re.search(ouverte, plan, flags=re.MULTILINE):
        return re.sub(ouverte, rf"\g<1>{state}\g<2>", plan, count=1, flags=re.MULTILINE)
    return re.sub(
        rf"^(\s*- \[)[ x!](\] {re.escape(step_id)}\b)", rf"\g<1>{state}\g<2>", plan, count=1, flags=re.MULTILINE
    )


def condensed_plan(plan: str, current_id: str | None, full_limit: int = 12000) -> str:
    """Whole plan when small; otherwise a progress summary per part plus the current part in full."""
    if len(plan) <= full_limit:
        return plan
    headers = list(PART_RE.finditer(plan))
    if not headers:
        return plan[:full_limit] + "\n[... plan tronqué ...]"
    preamble = plan[:headers[0].start()].strip()
    out = [preamble] if preamble else []
    for i, h in enumerate(headers):
        body = plan[h.start():headers[i + 1].start() if i + 1 < len(headers) else len(plan)]
        steps = parse_steps(body)
        if current_id and any(sid == current_id for _, sid, _ in steps):
            out.append(body.rstrip())
        else:
            done = sum(1 for s, _, _ in steps if s == "x")
            blocked = sum(1 for s, _, _ in steps if s == "!")
            out.append(f"{h.group(0)}  [{done}/{len(steps)} terminées" + (f", {blocked} bloquées" if blocked else "") + "]")
    return "\n\n".join(out) + "\n\n(Vue condensée : seule la partie en cours est détaillée. Lis .pilote/PLAN.md si besoin.)"


CONDENSED_NOTE_RE = re.compile(r"\n*\(Vue condensée : [^)]*\)\s*$")
PART_SUMMARY_RE = re.compile(r"\s*\[\d+/\d+ terminées[^\]]*\]\s*$")


def restore_condensed_parts(new_plan: str, old_plan: str) -> tuple[str, list[str]]:
    """Qwen sometimes rewrites the plan from its condensed view: parts reduced to their header (with the
    `[n/m terminées]` summary) would silently lose all their steps. Put the old steps back in those parts."""
    new_plan = CONDENSED_NOTE_RE.sub("\n", new_plan)
    old_headers = list(PART_RE.finditer(old_plan))
    old_bodies = {}
    for i, h in enumerate(old_headers):
        end = old_headers[i + 1].start() if i + 1 < len(old_headers) else len(old_plan)
        old_bodies[PART_SUMMARY_RE.sub("", h.group(0)).strip()] = old_plan[h.end():end].strip("\n")
    headers = list(PART_RE.finditer(new_plan))
    out, pos, restored = [], 0, []
    for i, h in enumerate(headers):
        end = headers[i + 1].start() if i + 1 < len(headers) else len(new_plan)
        key = PART_SUMMARY_RE.sub("", h.group(0)).strip()
        body = new_plan[h.end():end]
        out.append(new_plan[pos:h.start()])
        if PART_SUMMARY_RE.search(h.group(0)) and not parse_steps(body) and parse_steps(old_bodies.get(key, "")):
            out.append(f"{key}\n{old_bodies[key]}\n\n")
            restored.append(key.lstrip("# ").strip())
        else:
            out.append(new_plan[h.start():end])
        pos = end
    out.append(new_plan[pos:])
    return "".join(out), restored


def append_journal(name: str, line: str) -> None:
    path = pilot_path(name, "JOURNAL.md")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(f"- {time.strftime('%Y-%m-%d %H:%M')} — {line}\n")
        f.flush()
        os.fsync(f.fileno())


def git(name: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=project_dir(name), capture_output=True, text=True, timeout=300)


def reset_worktree(name: str) -> None:
    """Back to the last commit, but keep JOURNAL.md: it is tracked, yet must never lose lines."""
    journal = read_text(pilot_path(name, "JOURNAL.md"))
    git(name, "reset", "-q", "--hard", "HEAD")
    git(name, "clean", "-q", "-fd")
    if journal:
        write_text(pilot_path(name, "JOURNAL.md"), journal)


def repo_is_healthy(name: str) -> tuple[bool, str]:
    head = git(name, "rev-parse", "--verify", "HEAD")
    if head.returncode != 0:
        return False, head.stderr.strip()
    fsck = git(name, "fsck", "--connectivity-only", "--no-dangling")
    return fsck.returncode == 0, fsck.stderr.strip()[:500]


def backup_project(name: str, force: bool = False) -> Path | None:
    """git bundle of every branch, at most every BACKUP_EVERY_S, keeping the BACKUPS_KEPT newest."""
    d = BACKUP_ROOT / name
    d.mkdir(parents=True, exist_ok=True)
    existing = sorted(d.glob("*.bundle"))
    if existing and not force and time.time() - existing[-1].stat().st_mtime < BACKUP_EVERY_S:
        return None
    target = d / f"{time.strftime('%Y%m%d-%H%M%S')}.bundle"
    if git(name, "bundle", "create", str(target), "--all").returncode != 0:
        target.unlink(missing_ok=True)
        return None
    for old in sorted(d.glob("*.bundle"))[:-BACKUPS_KEPT]:
        old.unlink(missing_ok=True)
    return target


def is_animation(name: str) -> bool:
    """Projet d'animation 3D (moteur Plateau) : status.json contient "animation": true."""
    return bool(load_status(name).get("animation"))


def status_label(statut: str | None) -> str:
    return STATUS_LABELS.get(statut or "", statut or "inconnu")


def _image_kind(path: Path) -> str | None:
    """Extension canonique d'une image PNG / JPEG / WebP reconnue à sa SIGNATURE (jamais à son nom) : une référence
    ne peut pas faire entrer dans un projet un fichier qui n'est pas une image (clé, texte…)."""
    try:
        with open(path, "rb") as f:
            head = f.read(16)
    except OSError:
        return None
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    return None


def check_references(references) -> list[Path]:
    """Images de référence d'un film : chemins (str ou Path) → fichiers vérifiés, sans doublon.
    ValueError (avec TOUS les problèmes) si un chemin manque, n'est pas une image PNG/JPEG/WebP ou est trop gros."""
    if references is None:
        return []
    if isinstance(references, (str, Path)):
        references = [references]
    out, problems, seen = [], [], set()
    for ref in references:
        if ref is None or not str(ref).strip():
            continue
        p = Path(os.path.expanduser(str(ref).strip()))
        if not p.is_file():
            problems.append(f"« {ref} » introuvable")
            continue
        real = p.resolve()
        if real in seen:
            continue
        if real.stat().st_size > REFERENCE_MAX_BYTES:
            problems.append(f"« {ref} » trop gros (plus de {REFERENCE_MAX_BYTES // (1024 * 1024)} Mo)")
            continue
        if not _image_kind(real):
            problems.append(f"« {ref} » n'est pas une image PNG, JPEG ou WebP")
            continue
        seen.add(real)
        out.append(real)
    if len(out) > REFERENCES_MAX:
        problems.append(f"{len(out)} images de référence : {REFERENCES_MAX} au plus")
    if problems:
        raise ValueError("références refusées : " + " ; ".join(problems))
    return out


def _plateau_chemins():
    """plateau.chemins (moteur d'animation), importé seulement quand on crée un film : un souci dans Plateau ne doit
    jamais empêcher les projets logiciels de tourner."""
    import sys  # noqa: PLC0415
    if str(ANIMATION_ROOT) not in sys.path:
        sys.path.insert(0, str(ANIMATION_ROOT))
    try:
        from plateau import chemins  # noqa: PLC0415
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"moteur d'animation Plateau indisponible ({type(e).__name__} : {e})") from e
    return chemins


def _film_title(name: str) -> str:
    t = re.sub(r"[-_]+", " ", name).strip()
    return t[:1].upper() + t[1:] if t else name


def _create_film_skeleton(ch, d: Path, name: str, references: list[Path]) -> list[str]:
    """Squelette film/ d'un projet d'animation (contrat Plateau §4, §13.1) : dossiers des fiches, projet.json minimal
    (l'architecte le complète), références copiées dans film/references/. Renvoie les chemins relatifs des références.
    `ch` = module plateau.chemins (aucun chemin du film n'est recomposé à la main)."""
    dossiers = [ch.dossier_references(d), ch.dossier_fiches(d, "personnage"), ch.dossier_fiches(d, "decor"),
                ch.dossier_fiches(d, "accessoire"), ch.dossier_son_film(d), ch.dossier_episodes(d)]
    for sub in dossiers:
        sub.mkdir(parents=True, exist_ok=True)
    rels, used = [], set()
    for src in references:
        base = re.sub(r"[^a-z0-9_]+", "_", unicodedata.normalize("NFKD", src.stem).encode("ascii", "ignore").decode().lower())
        base, ext, n = base.strip("_") or "reference", _image_kind(src), 1
        target = ch.dossier_references(d) / f"{base}{ext}"
        while target.name in used or target.exists():
            n += 1
            target = ch.dossier_references(d) / f"{base}_{n}{ext}"
        used.add(target.name)
        shutil.copyfile(src, target)
        rels.append(target.relative_to(d).as_posix())
    for sub in dossiers:   # git ne garde pas les dossiers vides, et chaque étape commence par `git clean -fd`
        if not any(sub.iterdir()):
            (sub / ".gitkeep").touch()
    ch.ecrire_json(ch.fichier_projet(d), {"titre": _film_title(name), "references": rels})
    return rels


def create_project(name: str, objective: str, profile: str = AUTO, reading: str | None = None,
                   type_projet: str = "logiciel", references=None) -> Path:
    """Crée un projet Pilote. type_projet="animation" (film en 3D avec le moteur Plateau) : status["animation"] = true,
    squelette film/ avec projet.json minimal, rendus/ ignoré par git, images de `references` copiées dans film/references/."""
    profile = normalize_profile(profile)
    reading = normalize_reading(reading) if reading else None
    if type_projet not in PROJECT_TYPES:
        raise ValueError(f"type de projet inconnu : « {type_projet} » (types : {', '.join(PROJECT_TYPES)})")
    animation = type_projet == "animation"
    d = project_dir(name)
    if (d / PILOT_DIR / "status.json").exists():
        raise ValueError(f"le projet « {name} » existe déjà")
    if references and not animation:
        raise ValueError("les images de référence sont réservées aux projets d'animation")
    refs = check_references(references) if animation else []   # tout est vérifié AVANT d'écrire quoi que ce soit
    ch = _plateau_chemins() if animation else None
    d.mkdir(parents=True, exist_ok=True)
    write_text(d / PILOT_DIR / "OBJECTIF.md", objective.strip() + "\n")
    write_text(d / PILOT_DIR / "ETAT.md", (
        "Projet d'animation pas encore commencé. Première mission : l'ARCHITECTE regarde les références "
        "(film/references/), écrit film/projet.json, film/BIBLE.md, film/son/identite.json, puis le plan.\n")
        if animation else "Projet pas encore commencé. Première mission : écrire le plan.\n")
    # status.json must survive `git reset --hard` after a failed step, so it is never tracked.
    gitignore = d / ".gitignore"
    if not gitignore.exists():
        write_text(gitignore, f"{PILOT_DIR}/status.json\n.venv/\n__pycache__/\n*.pyc\n.pytest_cache/\nnode_modules/\n"
                   + ("rendus/\n" if animation else ""))
    elif animation and "rendus/" not in read_text(gitignore).split():
        write_text(gitignore, read_text(gitignore).rstrip("\n") + "\nrendus/\n")
    rels = _create_film_skeleton(ch, d, name, refs) if animation else []
    label = "Automatique" if profile == AUTO else PROFILES[profile]["label"]
    append_journal(name, f"Projet d'animation créé (profil : {label}, {len(rels)} image(s) de référence dans film/references/)."
                   if animation else f"Projet créé (profil : {label}).")
    if not (d / ".git").exists():
        git(name, "init", "-q")
        git(name, "config", "user.name", "Pilote Qwen")
        git(name, "config", "user.email", "pilote@localhost")
    status = {"statut": "planification", "etape": None, "essais": 0, "profil": profile, "lecture": reading,
              "replanifier": False, "cree": time.strftime("%Y-%m-%d %H:%M:%S")}
    if animation:
        status["animation"] = True
    save_status(name, status)
    git(name, "add", "-A")
    git(name, "commit", "-q", "-m", "Création du projet d'animation" if animation else "Création du projet")
    return d
