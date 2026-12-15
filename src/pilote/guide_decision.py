"""Guide de décision de Pilote (demande de l'admin, 12/11/2026) : aider Qwen à aller DIRECTEMENT au bon endroit.

Constat (étape E106 de roublard-ldv) : ~45 actions de lecture (grep, sed, lecture de tests) avant la 1re écriture,
puis des essais au hasard. La règle écrite « ≤ 3 lectures avant d'écrire » était ignorée : il faut un système.

Trois mécanismes :
1. ÉCHECS CIBLÉS — après un lancement de tests, Pilote résume chaque échec (test, fichier:ligne de l'assertion, la
   ligne de code elle-même, attendu/obtenu) en tête de la sortie : Qwen va droit à la ligne, sans relire le test.
2. GARDE DE LECTURE — un compteur d'actions de pure lecture d'affilée (sans écriture ni test) : rappel à 6, rappel
   ferme à 12, puis lecture REFUSÉE à partir de 16 jusqu'à la prochaine écriture ou au prochain lancement de tests.
3. MÉTHODE (dans les règles du système) : changement minimal → suite complète une fois → la liste des échecs EST la
   liste des endroits à traiter ; une phrase de cause par échec ; calculer une valeur au lieu de l'essayer.
"""
import json
import re
from pathlib import Path

RAPPEL_1, RAPPEL_2, REFUS = 6, 12, 16
SANS_GARDE = ("PLAN", "REPLAN", "DECOUPE")     # missions où lire sans écrire est le travail lui-même

_TEST = re.compile(r"node\s+--test|npm\s+(run\s+)?test|vitest|pytest|jest|cargo\s+test|go\s+test|\btsc\b|monkeyc|"
                   r"verifier-documentation|playwright\s+test")
_ECRIT = re.compile(r"sed\s+-i|\bgit\s+(apply|checkout|restore|mv|rm)\b|\btee\b|\bpatch\b|\bmv\s|\bcp\s|\brm\s|"
                    r"\bmkdir\b|npm\s+(install|i)\b|open\([^)]*['\"][wa]['\"]|write_text|writeFileSync|"
                    r"(?<![0-9&>])>{1,2}\s*(?!/dev/null|&)[\w./~$-]")


def classer(fn: str, args: dict) -> str:
    """« ecriture », « test » ou « lecture » (le reste des outils : « autre », jamais compté)."""
    if fn in ("ecrire_fichier", "remplacer_dans_fichier", "remplacer_lignes", "repartir"):   # remplacer_lignes : 16/11/2026
        return "ecriture"
    if fn in ("lire_fichier", "lister", "deleguer"):   # une délégation compte pour UNE lecture
        return "lecture"
    if fn == "executer":
        c = str(args.get("commande") or args.get("command") or "")   # Pilote : clé « command »
        if _TEST.search(c):
            return "test"
        if _ECRIT.search(c):
            return "ecriture"
        return "lecture"
    if fn.endswith(("_tests", "_verifier")):
        return "test"
    return "autre"


_FICHIER_TEST = re.compile(r"(^|/)tests?/|\.(test|spec)\.[cm]?[jt]sx?$|(^|/)test_[^/]+\.py$")


def _modifie_test_existant(fn: str, args: dict) -> bool:
    """Modification d'un test EXISTANT (remplacer_dans_fichier / remplacer_lignes, ou sed -i sur un fichier de test)."""
    if fn in ("remplacer_dans_fichier", "remplacer_lignes"):
        return bool(_FICHIER_TEST.search(str(args.get("chemin") or args.get("path") or "")))
    if fn == "executer":
        c = str(args.get("commande") or args.get("command") or "")
        return bool(re.search(r"sed\s+-i", c)) and any(_FICHIER_TEST.search(m) for m in c.split())
    return False


def _test_deja_lance(ctx: dict, args: dict) -> bool:
    """Ce test-là a été lancé depuis le changement de code (ex. node --test tests/40-*) : son échec est connu."""
    chemin = str(args.get("chemin") or args.get("path") or args.get("commande") or args.get("command") or "")
    noms = {m.group(0) for m in re.finditer(r"[\w-]+\.(?:test|spec)\.[cm]?[jt]sx?|test_[\w-]+\.py", chemin)}
    prefixes = {re.match(r"(\d+-)", n).group(1) for n in noms if re.match(r"\d+-", n)}
    vus = " ".join(ctx.get("tests_vus", []))
    return bool(noms) and any(n in vus for n in noms) or any(f"tests/{p}" in vus for p in prefixes)


def garde(ctx: dict, fn: str, args: dict):
    """Avant d'exécuter : renvoie un message de REFUS si Qwen lit encore après REFUS lectures d'affilée, ou s'il adapte
    un test existant à l'aveugle (sans avoir lancé la suite depuis son changement de code), sinon None."""
    if ctx.get("sid") in SANS_GARDE:
        return None
    # 13/11 (rejeu 6) : Qwen adaptait les tests AVANT de lancer la suite (il devinait lesquels casseraient). La suite
    # doit le dire : c'est la liste exacte, sans toucher un test qui passe encore (périmètre), et elle permet à Pilote
    # de proposer la répartition entre 2 rédacteurs.
    if ctx.get("code_modifie_sans_suite") and _modifie_test_existant(fn, args) and not _test_deja_lance(ctx, args):
        ctx["refus_test_aveugle"] = ctx.get("refus_test_aveugle", 0) + 1
        return ("REFUSÉ (guide de décision) : tu modifies un test EXISTANT sans avoir lancé la suite depuis ton changement "
                "de code. Lance d'abord la suite complète : elle te donnera la liste EXACTE des tests à adapter (🎯 ÉCHECS "
                "CIBLÉS), et Pilote te proposera de les répartir entre 2 rédacteurs. Un test qui passe encore ne se "
                "touche pas.")
    if classer(fn, args) != "lecture":
        return None
    if ctx.get("lectures_suite", 0) >= REFUS:
        ctx["refus_lecture"] = ctx.get("refus_lecture", 0) + 1
        return ("REFUSÉ (guide de décision) : tu as fait %d lectures d'affilée sans rien écrire ni tester. Tu en sais "
                "assez. Fais MAINTENANT le changement minimal (remplacer_lignes / remplacer_dans_fichier) OU lance les "
                "tests : ce sont eux qui te diront précisément ce qui reste à faire (Pilote te résume chaque échec). "
                "Les lectures redeviennent possibles après ta prochaine écriture ou ton prochain lancement de tests."
                % ctx["lectures_suite"])
    return None


# ── 19/11/2026 — SUR-PLACE (course V12, étape E003) ─────────────────────────────────────────────────────────────────
# Qwen a réécrit ~25 fois les 5 mêmes lignes de main.js (« mode démo touche T ») et pris 15 captures pour PROUVER PAR
# UNE IMAGE qu'un ennemi était écrasé : 26 min, réflexion au maximum, et chaque réécriture comptait comme un « progrès »
# (donc des tours en plus, jamais de rappel). Une capture prouve l'AFFICHAGE ; un comportement se prouve par un test.
# Ici : compteur de réécritures d'une même zone et compteur de captures de l'étape → UN rappel à chaque seuil ; à partir
# du seuil, la réécriture ne compte plus comme un progrès (ctx["sur_place"], lu par le runner).
SEUIL_ZONE = 4               # même zone d'un même fichier réécrite 4 fois dans l'étape
SEUILS_CAPTURES = (6, 10)    # captures jeu_apercu dans l'étape
ZONE_LIGNES = 12             # deux remplacements à moins de 12 lignes d'écart = la même zone
PREUVES = ("Une capture prouve l'AFFICHAGE (le jeu se lance sans erreur, héros, décor, HUD, écrans) ; un COMPORTEMENT "
           "(ennemi écrasé, pièce ramassée, bonus, mort, score, chrono) se prouve par un test node sur la logique pure "
           "(état avant → fonction → état après), jamais en essayant de photographier l'instant")


# 19/11/2026 (audit d'optimisation) — même fichier réécrit par des SCRIPTS (V12/E003, 21:50-21:58 : 25 commandes
# `python3 - <<EOF` qui retouchaient les grilles de niveaux.js par expressions régulières puis relançaient les tests,
# 5 plantages, lignes de largeurs différentes ; réglé d'un coup par un ecrire_fichier à la 8e minute).
SEUIL_SCRIPT = 5             # même fichier visé par 5 scripts d'écriture dans l'étape
_SCRIPT_ECRIT = re.compile(r"open\([^)]*['\"][wa]\+?['\"]|write_text\(|writeFileSync\(|\bsed\s+-i|\bperl\s+-p?i")
_FICHIER_CITE = re.compile(r"[\w./-]+\.(?:m?js|jsx|tsx?|json|html?|css|py|mc|xml|txt)\b")


def _sur_place_script(ctx: dict, args: dict):
    c = str(args.get("commande") or args.get("command") or "")
    if not _SCRIPT_ECRIT.search(c):
        return None
    noms = {Path(m).name for m in _FICHIER_CITE.findall(c) if not _FICHIER_TEST.search(m) and not m.startswith("/tmp")}
    d = ctx.setdefault("scripts_fichiers", {})
    pire, n = "", 0
    for nom in noms:
        d[nom] = d.get(nom, 0) + 1
        if d[nom] > n:
            pire, n = nom, d[nom]
    if n < SEUIL_SCRIPT:
        return None
    ctx["sur_place"] = True
    if n == SEUIL_SCRIPT or n % (2 * SEUIL_SCRIPT) == 0:
        return (f"🔁 Sur-place : {n} scripts ont réécrit {pire} dans cette étape. Retoucher un fichier par script "
                "(expression régulière, heredoc python, sed) se fait à l'AVEUGLE. Fais plutôt : (1) `lire_fichier` avec "
                "début et nombre de lignes pour voir les lignes exactes ; (2) `remplacer_lignes` avec des lignes ENTIÈRES "
                "(une grille de niveau : toutes les lignes de la même largeur), ou `ecrire_fichier` si tout le fichier "
                "change ; (3) le test UNE fois. Une position ou une valeur se CALCULE d'abord par une commande qui LIT "
                "la donnée (node -e), sans rien écrire. Ces scripts ne comptent plus comme un progrès pour la limite de "
                "tours.")
    return None


def sur_place(ctx: dict, fn: str, args: dict):
    """Rappel (ou None) quand Qwen tourne en rond ; pose ctx["sur_place"] = True si l'action n'est PAS un progrès."""
    if fn == "executer":
        return _sur_place_script(ctx, args)
    if fn == "jeu_apercu":
        n = ctx["captures_etape"] = ctx.get("captures_etape", 0) + 1
        if n in SEUILS_CAPTURES:
            return (f"📸 Sur-place : {n} captures dans cette étape. {PREUVES}. Si l'affichage est bon sur ta dernière "
                    "capture sans erreur JS, n'en refais pas : écris (ou relance) le test du comportement, retire tout "
                    "code ajouté seulement pour la capture (mode démo, touche spéciale), mets la passation à jour et "
                    "appelle terminer_etape." + (" DERNIER rappel." if n == SEUILS_CAPTURES[-1] else ""))
        return None
    if fn not in ("remplacer_lignes", "remplacer_dans_fichier"):
        return None
    chemin = str(args.get("chemin") or args.get("path") or "")
    if not chemin or _FICHIER_TEST.search(chemin):
        return None
    if fn == "remplacer_lignes":
        try:
            debut = int(args.get("debut") or args.get("debut_ligne") or args.get("start") or 0)
        except (TypeError, ValueError):
            return None
        zones = ctx.setdefault("zones_reecrites", {}).setdefault(chemin, [])     # [[ligne de référence, nombre], …]
        z = next((x for x in zones if abs(x[0] - debut) <= ZONE_LIGNES), None)
        if z is None:
            zones.append([debut, 1])
            return None
        z[1] += 1
        n, ou = z[1], f"vers la ligne {z[0]}"
    else:
        cle = chemin + "\0" + str(args.get("ancien") or "")[:80]
        d = ctx.setdefault("passages_reecrits", {})
        n = d[cle] = d.get(cle, 0) + 1
        ou = "le même passage"
    if n < SEUIL_ZONE:
        return None
    ctx["sur_place"] = True
    if n == SEUIL_ZONE or n % (2 * SEUIL_ZONE) == 0:
        return (f"🔁 Sur-place : {n} réécritures de {chemin} ({ou}) dans cette étape. Arrête d'ajuster à l'essai : écris "
                f"en UNE phrase ce que tu cherches à obtenir. {PREUVES}. Si c'est pour une capture : retire ce code de "
                "démonstration et prouve le comportement par un test. Sinon CALCULE la valeur (node -e) au lieu de "
                "l'essayer. Ces réécritures ne comptent plus comme un progrès pour la limite de tours.")
    return None


def apres(ctx: dict, fn: str, args: dict):
    """Après l'action : met le compteur à jour ; renvoie un rappel à donner à Qwen (ou None)."""
    if ctx.get("sid") in SANS_GARDE:
        return None
    k = classer(fn, args)
    if k == "test" and re.search(r"npm\s+(run\s+)?test|node\s+--test\s*(\$|\||;|&|$|['\"]?tests/?\*)",
                                 str(args.get("commande") or args.get("command") or "")):
        ctx["code_modifie_sans_suite"] = False          # la suite complète vient de tourner
    if k == "test":
        ctx.setdefault("tests_vus", []).append(str(args.get("commande") or args.get("command") or ""))
    if k == "ecriture" and fn != "repartir":
        chemin = str(args.get("chemin") or args.get("path") or "")
        if chemin and not _FICHIER_TEST.search(chemin) and not chemin.endswith(".md"):
            ctx["code_modifie_sans_suite"] = True        # code (pas un test, pas un document) modifié
            ctx["tests_vus"] = []
    if k in ("ecriture", "test"):
        ctx["lectures_suite"] = 0
        return None
    if k != "lecture":
        return None
    n = ctx["lectures_suite"] = ctx.get("lectures_suite", 0) + 1
    if n == RAPPEL_1:
        return ("🧭 Guide de décision : %d lectures d'affilée. Arrête d'explorer : écris ta cause en UNE phrase, fais le "
                "changement minimal à la source, puis lance la suite — la liste des échecs sera la liste exacte des "
                "endroits à traiter." % n)
    if n == RAPPEL_2:
        return ("🧭 Guide de décision : %d lectures sans écrire. À %d, les lectures seront refusées jusqu'à ta prochaine "
                "écriture ou ton prochain test. Écris maintenant." % (n, REFUS))
    return None


# ── 1. Échecs ciblés ──────────────────────────────────────────────────────────────────────────────────────────────
def _ligne_source(projet: Path, chemin: str, n: int) -> str:
    try:
        p = Path(chemin)
        if not p.is_absolute():
            p = projet / p
        lignes = p.read_text(encoding="utf-8", errors="replace").splitlines()
        return lignes[n - 1].strip()[:200] if 0 < n <= len(lignes) else ""
    except OSError:
        return ""


# 17/11/2026 (conception « contrats et tests », B) : course v4 de Pic & Plume, étape collisions = 12 lancements en échec,
# la moitié à cause des valeurs ATTENDUES calculées de tête. À ≥ 3 échecs, ou quand le nombre d'échecs remonte après une
# correction, Pilote demande de vérifier l'attendu (et le contrat entre modules) AVANT de toucher au code.
SEUIL_TESTS_FAUX = 3
CONSIGNE_TESTS_FAUX = (
    "🧪 LES TESTS SONT-ILS FAUX ? Avant de toucher au code : pour 1 test, calcule à la main la valeur attendue sur le "
    "plus petit exemple ; si c'est l'attendu qui est faux, corrige le TEST. Vérifie aussi le contrat (## Contrats de la "
    "passation) entre les modules en jeu.\n")


def echecs_cibles(sortie: str, projet, suggerer: bool = False, ctx: dict | None = None) -> str:
    """Résumé des échecs d'une sortie de tests (node:test / TAP, pytest). Chaîne vide s'il n'y en a pas.
    ctx (17/11/2026) : contexte de l'étape ; on y garde le dernier nombre d'échecs vu (« echecs_dernier_nombre ») pour
    repérer un nombre qui REMONTE après une correction."""
    projet = Path(projet).resolve()
    items, fichiers = [], {}
    # node --test (TAP) : blocs « not ok N - nom » + YAML (location, error, expected, actual, stack)
    for m in re.finditer(r"^\s*not ok \d+ - (.+?)\n(.*?)(?=^\s*(?:not ok|ok) \d+ |^# |\Z)", sortie, re.M | re.S):
        nom, bloc = m.group(1).strip(), m.group(2)
        if "failureType: 'subtestsFailed'" in bloc:
            continue                                   # le parent d'un sous-test : le sous-test suffit
        loc = re.search(r"location: '([^']+?):(\d+):\d+'", bloc)
        # la ligne exacte de l'assertion est dans la pile : premier cadre qui pointe dans le projet (hors node_modules)
        pile = [(f, int(l)) for f, l in re.findall(r"file://(/[^:\s)]+):(\d+):\d+", bloc)
                if str(projet) in f and "node_modules" not in f]
        cible = pile[0] if pile else ((loc.group(1), int(loc.group(2))) if loc else None)
        err = re.search(r"error: \|?-?\s*\n?\s*(.+)", bloc)
        att = re.search(r"^\s*expected: (.+)$", bloc, re.M)
        obt = re.search(r"^\s*actual: (.+)$", bloc, re.M)
        lignes = [f"✗ {nom}"]
        if cible:
            rel = cible[0].replace(str(projet) + "/", "")
            fichiers[rel] = fichiers.get(rel, 0) + 1
            lignes.append(f"   où : {rel}:{cible[1]}   →   {_ligne_source(projet, cible[0], cible[1])}")
        if err:
            lignes.append(f"   erreur : {err.group(1).strip()[:200]}")
        if att or obt:
            lignes.append(f"   attendu : {(att.group(1) if att else '?').strip()[:120]}   |   obtenu : "
                          f"{(obt.group(1) if obt else '?').strip()[:120]}")
        items.append("\n".join(lignes))
    # pytest : « FAILED chemin::test - message »
    for f, t, msg in re.findall(r"^FAILED ([^:\s]+)::(\S+)(?: - (.*))?$", sortie, re.M):
        items.append(f"✗ {t}\n   où : {f}\n   erreur : {(msg or '').strip()[:200]}")
    if not items:
        return ""
    precedent = ctx.get("echecs_dernier_nombre") if ctx is not None else None
    if ctx is not None:
        ctx["echecs_dernier_nombre"] = len(items)   # 17/11/2026
    tests_faux = len(items) >= SEUIL_TESTS_FAUX or (precedent is not None and len(items) > precedent)
    tete = (f"🎯 ÉCHECS CIBLÉS ({len(items)}) — traite-les UN PAR UN : une phrase de cause, puis corrige CET endroit, "
            "relance CE test seul. Ancienne règle encodée dans le test → adapte son scénario/attendu (sans changer ce "
            "qu'il vérifie) ; sinon c'est une régression → corrige le code. Une valeur à choisir (case, nombre) : "
            "CALCULE-la par une commande, ne l'essaie pas.\n")
    if tests_faux:
        tete += CONSIGNE_TESTS_FAUX
    corps = "\n".join(items[:15])
    if len(items) > 15:
        corps += f"\n… et {len(items) - 15} autre(s) : relance après avoir traité ceux-ci."
    return tete + corps + "\n" + _suggestion(fichiers, suggerer) + "─" * 60 + "\n"


def _suggestion(fichiers: dict, suggerer: bool) -> str:
    """13/11 : la règle seule ne suffit pas (rejeu 4 : `repartir` jamais utilisé) → Pilote PROPOSE les lots tout prêts
    quand les échecs tombent dans au moins 3 fichiers différents."""
    if not suggerer or len(fichiers) < 3:
        return ""
    lots = [[], []]
    poids = [0, 0]
    for f, n in sorted(fichiers.items(), key=lambda x: -x[1]):
        k = poids.index(min(poids))
        lots[k].append(f)
        poids[k] += n
    return ("✍️ PILOTE : ces échecs sont dans %d fichiers différents. Si le cœur du changement est fait, `repartir` les "
            "corrige à 2 EN PARALLÈLE (≈ ×1,6). Lots équilibrés proposés : lot 1 = %s ; lot 2 = %s. Pour chaque lot, "
            "consigne = la cause en une phrase + les échecs ci-dessus qui le concernent. Puis relance toute la suite.\n"
            % (len(fichiers), json.dumps(lots[0], ensure_ascii=False), json.dumps(lots[1], ensure_ascii=False)))


REGLE_DECISION = (
    "- DÉCISION DIRECTE (guide de décision de Pilote) : (1) pour changer une règle ou un comportement, fais le "
    "changement MINIMAL à la source, puis lance la suite complète UNE fois — la liste des échecs EST la liste exacte des "
    "endroits à traiter : ne cherche pas à la deviner en lisant le code ; (2) Pilote résume chaque échec en tête de la "
    "sortie (« 🎯 ÉCHECS CIBLÉS » : test, fichier:ligne, la ligne elle-même, attendu/obtenu) : va droit à cette ligne ; "
    "(3) écris la cause en une phrase avant de modifier ; (4) une valeur à choisir (case, coordonnée, nombre) se "
    "CALCULE par une commande (ex. `node -e` qui lit la donnée), elle ne s'essaie pas ; (5) au-delà de quelques lectures "
    "d'affilée sans écrire ni tester, Pilote te rappelle à l'ordre puis refuse les lectures jusqu'à ta prochaine "
    "écriture ou ton prochain test.\n")
