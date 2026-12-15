"""Délégation de Pilote (demande de l'admin, 13/11/2026) : Qwen se dédouble pour LIRE en parallèle.

`deleguer` lance jusqu'à MAX_SOUS_AGENTS Qwen à contexte neuf, EN MÊME TEMPS (Halogen a 4 places : on en laisse une
aux conversations). Chacun a une mission précise (ex. une tranche de lignes d'un long document, un fichier, une
recherche), ne peut QUE lire (disque verrouillé en lecture seule par bwrap : la règle de périmètre ne peut pas être
violée), et rend une CONCLUSION courte au Qwen principal, qui garde ainsi un contexte léger.
"""
import concurrent.futures as CF
import json
import subprocess
import time
import bac_a_sable

MAX_SOUS_AGENTS = 3
TOURS_MAX = 12
EFFORT = "low"
CONCLUSION_MAX = 6000
OUTILS_PERMIS = ("lire_fichier", "lister", "executer")

SYSTEME = """Tu es un SOUS-AGENT de lecture du Pilote. Un autre Qwen (le principal) t'a confié UNE mission précise.
- LECTURE SEULE : le disque est verrouillé, tu ne peux rien modifier. Tu peux lire (lire_fichier, lister) et lancer des
  commandes qui n'écrivent rien (grep -n, sed -n, node -e qui lit une donnée…).
- Va droit au but : lis par GROS morceaux (lire_fichier avec nb_lignes jusqu'à 2000 ; la sortie est coupée à 12 000
  caractères : reprends là où elle s'arrête), pas de lecture inutile hors de ta mission.
- Quand tu as la réponse, réponds SANS appeler d'outil : ta CONCLUSION, courte (40 lignes au plus), factuelle, au format
  demandé par la mission, avec les chemin:ligne exacts et les extraits de code EXACTS utiles (copiés, pas résumés).
  Dis clairement ce qui est introuvable ou incertain. Pas de préambule, pas de politesse.
- Tu as au plus %d tours.""" % TOURS_MAX


def _executer_ro(dossier, commande: str, delai: int = 120) -> str:
    """Commande dans un bac à sable où TOUT le disque est en lecture seule (/tmp vide et jetable)."""
    try:
        p = subprocess.run(["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
                            *bac_a_sable.masques_lecture(dossier),   # 13/11 : clés, ~/scripts, /proc des autres masqués
                            "--chdir", str(dossier), "--die-with-parent", "bash", "-lc", commande],
                           capture_output=True, text=True, timeout=max(5, min(int(delai or 120), 300)))
        return f"code de sortie : {p.returncode}\n--- stdout ---\n{p.stdout}\n--- stderr ---\n{p.stderr}"
    except subprocess.TimeoutExpired:
        return "DÉLAI DÉPASSÉ, commande interrompue."


def _un_agent(i, mission, dossier, appeler, lire, outils, clip, log):
    t0, tours = time.time(), 0
    msgs = [{"role": "system", "content": SYSTEME}, {"role": "user", "content": f"Projet : {dossier}\nMISSION : {mission}"}]
    for tours in range(1, TOURS_MAX + 1):
        if tours == TOURS_MAX - 1:
            msgs.append({"role": "user", "content": "Plus que 2 tours : donne ta CONCLUSION maintenant, sans outil."})
        rep = appeler(msgs, EFFORT, outils)
        calls = rep.get("tool_calls") or []
        if not calls:
            return i, (rep.get("content") or "").strip() or "(conclusion vide)", tours, time.time() - t0
        msgs.append({"role": "assistant", "content": rep.get("content") or "", "tool_calls": calls})
        for tc in calls:
            fn = tc["function"]["name"]
            try:
                args = json.loads(tc["function"].get("arguments") or "{}")
                if fn == "executer":
                    out = clip(_executer_ro(dossier, args.get("commande") or args.get("command") or "",
                                            args.get("delai_s") or 120))
                elif fn in OUTILS_PERMIS:
                    out = lire(fn, args)
                else:
                    out = "Outil indisponible : un sous-agent ne fait que LIRE. Donne ta conclusion."
            except Exception as e:  # noqa: BLE001
                out = f"Erreur : {e}"
            log(f"sous-agent {i} : {fn} {str(tc['function'].get('arguments'))[:110]} -> {out[:80]!r}")
            msgs.append({"role": "tool", "tool_call_id": tc.get("id"), "content": out})
    msgs.append({"role": "user", "content": "Tours épuisés : écris ta CONCLUSION maintenant, sans appeler d'outil."})
    rep = appeler(msgs, EFFORT, outils)
    return i, (rep.get("content") or "").strip() or "(aucune conclusion)", tours + 1, time.time() - t0


def lancer(taches, dossier, appeler, lire, outils, clip, log=lambda m: None) -> str:
    """taches : liste de missions (str ou {"mission": str}). appeler(messages, effort, outils) -> message Halogen ;
    lire(fn, args) -> sortie de lire_fichier/lister ; clip(texte) -> texte coupé."""
    if isinstance(taches, str):
        try:
            taches = json.loads(taches)
        except ValueError:
            taches = [taches]
    missions = [str(t.get("mission") or t) if isinstance(t, dict) else str(t) for t in (taches or []) if t]
    if not missions:
        return "Refusé : `taches` doit contenir 1 à %d missions précises." % MAX_SOUS_AGENTS
    refusees = missions[MAX_SOUS_AGENTS:]
    missions = missions[:MAX_SOUS_AGENTS]
    t0 = time.time()
    log(f"délégation : {len(missions)} sous-agent(s) en parallèle")
    with CF.ThreadPoolExecutor(len(missions)) as ex:
        res = sorted(ex.map(lambda im: _un_agent(im[0], im[1], dossier, appeler, lire, outils, clip, log),
                            enumerate(missions, 1)))
    duree = time.time() - t0
    log(f"délégation finie en {duree:.0f} s")
    parties = [f"🧑‍🤝‍🧑 DÉLÉGATION — {len(missions)} sous-agent(s) en parallèle, {duree:.0f} s au total. "
               "Ce sont leurs CONCLUSIONS (à vérifier par un test si tu t'appuies dessus pour modifier du code)."]
    for i, conclusion, tours, d in res:
        parties.append(f"── Sous-agent {i} ({d:.0f} s, {tours} tours) — mission : {missions[i - 1][:200]}\n"
                       f"{conclusion[:CONCLUSION_MAX]}")
    if refusees:
        parties.append(f"(non lancées, {MAX_SOUS_AGENTS} au plus : {' | '.join(m[:80] for m in refusees)})")
    return "\n\n".join(parties)


OUTIL = {"type": "function", "function": {"name": "deleguer", "description": (
    "Lance jusqu'à 3 sous-agents Qwen EN PARALLÈLE (contexte neuf, LECTURE SEULE) ; chacun rend sa conclusion courte. "
    "Pour une lecture LARGE dont tu n'as besoin que du résultat : un long document découpé en tranches de lignes, "
    "plusieurs fichiers à examiner, « où est utilisé X ? ». Pas pour le code que tu vas modifier : lis-le toi-même."),
    "parameters": {"type": "object", "properties": {"taches": {"type": "array", "items": {"type": "string"},
        "description": "1 à 3 missions PRÉCISES et indépendantes, avec le format de réponse attendu. Ex. « lis "
                       "data/sorts.json lignes 1 à 900 et donne, pour chaque sort qui COMMENCE dans cette tranche : "
                       "nom | pa | porteeMin | porteeMax »"}}, "required": ["taches"]}}}

REGLE = (
    "- DÉLÉGATION : `deleguer` lance jusqu'à 3 sous-agents Qwen EN PARALLÈLE, en lecture seule, chacun avec une mission "
    "précise et indépendante (un fichier, une tranche de lignes d'un long document, une recherche) ; ils ne te rendent "
    "que leur conclusion (chemin:ligne + extraits exacts). Utilise-le pour une lecture LARGE dont seul le résultat "
    "compte ; ne délègue PAS la lecture du code que tu vas modifier (lis-le toi-même) ni les tests.\n")
