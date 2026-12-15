"""Boucle agentique de Qwen dans le chat, calquée sur celle de Claude Code (16/11/2026).

Claude Code : 01 demande → 02 comprend (CLAUDE.md) → 03 agit (outils) → 04 vérifie (lit le résultat)
→ 05 décide (continuer ou livrer). Chez Anthropic, c'est le MODÈLE qui pilote la boucle ; le harnais
ne fait que deux choses autour : charger les consignes du projet, et (en option) un « Stop hook » qui
peut refuser la fin d'un tour en renvoyant une raison au modèle.

Ce module ajoute exactement ces deux pièces, rien de plus :
  - injecter_consignes_projet() : étape 02. Dès qu'un chemin d'un projet apparaît dans la conversation,
    le QWEN.md (ou AGENTS.md) le plus proche est joint UNE fois, au message où le chemin apparaît —
    comme Claude Code charge le CLAUDE.md d'un sous-dossier quand il y lit un fichier. Injection
    déterministe : le préfixe reste identique d'une requête à l'autre (cache Halogen préservé).
  - raison_de_continuer() : étape 05, le « Stop hook ». Qwen annonce une réussite sans l'avoir vérifiée
    → on lui renvoie la raison, une seule fois par message de l'utilisateur (comme stop_hook_active).
"""
from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path

log = logging.getLogger("orchestrator.boucle")

RACINE = Path("/home/user")
FICHIERS_CONSIGNES = ("QWEN.md", "AGENTS.md")
MAX_CONSIGNES = 6000           # caractères par fichier joint
MAX_FICHIERS = 3               # projets différents joints dans une même conversation
MARQUE_CONSIGNES = "[CONSIGNES DU PROJET"
MARQUE_CONTROLE = "🔎 Contrôle de fin"
JOURNAL = Path(__file__).with_name("boucle_qwen.jsonl")

CHEMIN_RE = re.compile(r"(/home/user/[^\s\"'`<>|;,)\]}]+)")

# ---------------------------------------------------------------- étape 02 : comprendre


def _consignes_pour(chemin: str) -> Path | None:
    """QWEN.md / AGENTS.md le plus proche en remontant depuis `chemin` (sans dépasser /home/user)."""
    try:
        p = Path(chemin)
        d = p if p.is_dir() else p.parent
        while d != RACINE and RACINE in d.parents:
            for nom in FICHIERS_CONSIGNES:
                f = d / nom
                if f.is_file():
                    return f
            d = d.parent
    except OSError:
        pass
    return None


def _textes_avec_chemins(m: dict) -> str:
    morceaux = []
    c = m.get("content")
    if isinstance(c, str):
        morceaux.append(c)
    elif isinstance(c, list):
        morceaux += [x.get("text", "") for x in c if isinstance(x, dict)]
    for tc in m.get("tool_calls") or []:
        morceaux.append(str((tc.get("function") or {}).get("arguments") or ""))
    return "\n".join(morceaux)


def _ajouter(m: dict, texte: str) -> dict:
    m = dict(m)
    c = m.get("content")
    if isinstance(c, list):
        m["content"] = list(c) + [{"type": "text", "text": texte}]
    else:
        m["content"] = (c or "") + texte
    return m


def injecter_consignes_projet(messages: list[dict]) -> list[dict]:
    """Joint chaque QWEN.md/AGENTS.md trouvé au message (utilisateur ou résultat d'outil) où son projet
    apparaît pour la première fois. Un appel d'outil d'assistant portant le chemin → joint au résultat."""
    try:
        deja: set[Path] = set()
        cible_par_index: dict[int, list[Path]] = {}
        id_vers_index = {m.get("tool_call_id"): i for i, m in enumerate(messages) if m.get("role") == "tool"}
        for i, m in enumerate(messages):
            if m.get("role") not in ("user", "assistant", "tool"):
                continue
            for chemin in CHEMIN_RE.findall(_textes_avec_chemins(m)):
                f = _consignes_pour(chemin.rstrip(".:"))
                if not f or f in deja or len(deja) >= MAX_FICHIERS:
                    continue
                deja.add(f)
                if m.get("role") == "assistant":
                    ids = [tc.get("id") for tc in m.get("tool_calls") or []]
                    j = next((id_vers_index[x] for x in ids if x in id_vers_index), None)
                    if j is None:
                        deja.discard(f)   # résultat pas encore là : on joindra au prochain tour
                        continue
                else:
                    j = i
                cible_par_index.setdefault(j, []).append(f)
        if not cible_par_index:
            return messages
        sortie = list(messages)
        for j, fichiers in cible_par_index.items():
            if MARQUE_CONSIGNES in _textes_avec_chemins(sortie[j]):
                continue
            for f in fichiers:
                try:
                    texte = f.read_text(encoding="utf-8", errors="replace")[:MAX_CONSIGNES]
                except OSError:
                    continue
                sortie[j] = _ajouter(sortie[j], f"\n\n{MARQUE_CONSIGNES} {f.parent} — lu automatiquement depuis {f.name}, "
                                                f"à respecter pour tout travail dans ce dossier]\n{texte}\n[FIN DES CONSIGNES]")
        return sortie
    except Exception:  # noqa: BLE001
        log.exception("Injection des consignes de projet impossible")
        return messages

# ---------------------------------------------------------------- étape 05 : décider (Stop hook)


# Outils qui CHANGENT quelque chose (fichier, appli, appareil) — après eux, une vérification est due.
MODIFIE_RE = re.compile(
    r"ecrire|write|modifier|retoucher|remplacer|effacer|nouveau_projet|push_file|install|"
    r"creer_theme|harmoniser|fusionner", re.I)
# Outils qui PROUVENT quelque chose (exécuter, tester, compiler, regarder le résultat).
VERIFIE_RE = re.compile(
    r"verifier|tests?$|tests_|executer|execut|run_|simuler|garmin_action|comparer|screenshot|capture|"
    r"describe_image|logcat|revue|inspecter|planche|etat|shell|mac_exec|launch_app|commande|projet_sortie", re.I)
# La réponse finale annonce une réussite…
REUSSITE_RE = re.compile(
    r"\b(c'est (?:fait|corrigé|réglé|bon)|corrigée?s?|réglée?s?|résolue?s?|termin[ée]e?s?|"
    r"fonctionne(?:nt)? (?:maintenant|correctement|parfaitement)|tout (?:fonctionne|marche|passe)|"
    r"(?:il|ça|cela) marche|compile sans erreur|les tests passent|0 erreur)\b|✅", re.I)
# …ou affirme avoir testé.
PRETEND_TESTE_RE = re.compile(r"\b(j'ai (?:testé|vérifié|compilé|lancé|exécuté)|testé et (?:validé|vérifié)|vérifié :)", re.I)
# Qwen reconnaît lui-même que ce n'est pas vérifié : honnête, on le laisse livrer.
AVOUE_RE = re.compile(r"non (?:vérifié|testé)|pas (?:encore )?(?:pu )?(?:vérifi|test)|sans (?:avoir )?(?:pu )?(?:vérifi|test)|à vérifier|je n'ai pas pu", re.I)


def _depuis_dernier_user(messages: list[dict]) -> list[dict]:
    debut = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=-1)
    return messages[debut + 1:]


def raison_de_continuer(messages: list[dict], texte_final: str) -> str | None:
    """None = Qwen peut livrer. Sinon, la raison renvoyée à Qwen pour qu'il continue la boucle."""
    try:
        tour = _depuis_dernier_user(messages)
        if any(MARQUE_CONTROLE in _textes_avec_chemins(m) for m in tour if m.get("role") == "assistant"):
            return None                       # déjà relancé une fois pour ce message (stop_hook_active)
        appels = [((tc.get("function") or {}).get("name") or "")
                  for m in tour if m.get("role") == "assistant" for tc in (m.get("tool_calls") or [])]
        if not appels:
            return None                       # simple discussion : pas une tâche outillée
        texte = texte_final or ""
        if AVOUE_RE.search(texte):
            return None
        # un outil qui exécute (shell, mac_exec…) modifie ET prouve : il compte comme vérification
        dernier_modif = max((i for i, n in enumerate(appels) if MODIFIE_RE.search(n) and not VERIFIE_RE.search(n)),
                            default=-1)
        verif_apres = any(VERIFIE_RE.search(n) for n in appels[dernier_modif + 1:]) if dernier_modif >= 0 else False
        verif_tout = any(VERIFIE_RE.search(n) for n in appels)
        raison = None
        if PRETEND_TESTE_RE.search(texte) and not verif_tout:
            raison = ("tu écris avoir testé ou vérifié, mais aucun outil d'exécution, de test ou de contrôle "
                      "n'a été appelé depuis la demande")
        elif dernier_modif >= 0 and not verif_apres and REUSSITE_RE.search(texte):
            raison = (f"tu annonces une réussite, mais rien n'a été exécuté ni contrôlé depuis ta dernière "
                      f"modification ({appels[dernier_modif]})")
        if not raison:
            return None
        _journal({"raison": raison, "appels": appels[-12:], "extrait": texte[-300:]})
        return (f"[{MARQUE_CONTROLE} — note système, pas un message de l'utilisateur] Avant de livrer : {raison}. "
                "Comme le ferait un développeur rigoureux, VÉRIFIE maintenant avec l'outil adapté (exécuter, "
                "tester, compiler, regarder le résultat), puis donne la réponse finale avec la preuve (sortie "
                "réelle). Si la vérification est impossible ici, dis-le clairement au lieu d'affirmer que ça marche. "
                "Ne t'excuse pas et ne répète pas ta réponse précédente : continue simplement le travail.")
    except Exception:  # noqa: BLE001
        log.exception("Contrôle de fin impossible")
        return None


def _journal(e: dict) -> None:
    try:
        e["t"] = time.strftime("%Y-%m-%d %H:%M:%S")
        with JOURNAL.open("a", encoding="utf-8") as f:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")
    except OSError:
        pass
