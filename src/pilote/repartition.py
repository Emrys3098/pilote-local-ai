"""Répartition de l'écriture (demande de l'admin, 13/11/2026) : 2 Qwen écrivent EN PARALLÈLE.

Banc du 13/11 : Halogen écrit 63 jetons/s pour 1 Qwen, 103 au total pour 2 (×1,6), rien de plus à 3 ; sur 2 fichiers de
tests à écrire : 5,9 min seul → 3,8 min à deux (×1,57), 16/16 tests verts dans les deux cas.

Usage typique (forme d'E106) : le Qwen principal fait le CŒUR du changement, lance la suite ; les échecs tombent dans
plusieurs fichiers INDÉPENDANTS → `repartir` en confie les lots à 2 rédacteurs. Garde-fous :
- chaque rédacteur n'écrit QUE dans les fichiers de son lot (refus sinon) — les lots ne se recouvrent pas ;
- ses commandes tournent dans un bac à sable où tout le disque est en LECTURE SEULE (il peut lancer les tests, pas
  écrire par la bande avec sed -i / python) ;
- il rend un compte rendu court ; le principal relance ensuite TOUTE la suite.
"""
import concurrent.futures as CF
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

import guide_decision as GD
import bac_a_sable

# 13/11 (rejeu 5) : un rédacteur a passé ses 25 tours à lire/calculer sans écrire → même garde que le principal, en
# plus serré (tours comptés) ; il reçoit le changement déjà fait ; à court de tours, il rend ce qu'il a trouvé.
RAPPEL_1, RAPPEL_2, REFUS = 5, 9, 12

MAX_REDACTEURS = 2
TOURS_MAX = 25

SYSTEME = """Tu es un RÉDACTEUR du Pilote. Le Qwen principal te confie UN LOT de fichiers à écrire ou
à mettre à jour, pendant qu'un autre rédacteur traite un autre lot EN MÊME TEMPS.
- Tu ne peux écrire QUE dans les fichiers de ton lot (ecrire_fichier / remplacer_lignes / remplacer_dans_fichier). Ne
  retape jamais un texte existant : pour modifier, remplacer_lignes avec les numéros vus (grep -n). Tout autre fichier est
  refusé : s'il te semble devoir changer, dis-le dans ton compte rendu (le principal décidera).
- `executer` tourne en LECTURE SEULE : il sert à lire (grep -n, sed -n) et à lancer les tests de ton lot.
- Le changement déjà fait par le principal t'est donné ci-dessous (diff) : NE le redécouvre PAS en relisant le code.
- Méthode : lance D'ABORD le(s) test(s) de ton lot (Pilote résume chaque échec : fichier:ligne, attendu/obtenu), une
  phrase de cause, change le minimum, relance. Une valeur à choisir (case, nombre) se CALCULE en UNE commande, puis tu
  l'ÉCRIS aussitôt. Au-delà de quelques lectures sans écrire, Pilote te rappelle à l'ordre puis refuse les lectures.
- Fichier NOUVEAU (absent du disque) : ne lance pas son test avant de l'avoir écrit. Lis juste le module testé (ses
  exports, en une commande grep -n "^export") et UN test voisin pour le style, puis ÉCRIS le fichier entier d'un coup,
  lance-le (node --test <fichier>) et corrige jusqu'au vert.
- Quand ton lot est fait (ses tests passent), réponds SANS outil : « FINI » + 3 lignes max (ce qui a changé, ce qui
  reste ou ce qui t'a semblé à signaler). Si c'est impossible, « BLOQUÉ » + la raison précise.
Tu as au plus %d tours.""" % TOURS_MAX


def _executer_ro(dossier, commande: str, delai: int = 300) -> str:
    """Disque en lecture seule ; seul un petit dossier jetable reçoit le rapport brut des tests (→ ÉCHECS CIBLÉS)."""
    tmp = tempfile.mkdtemp(prefix="redacteur-")
    env = {"NODE_OPTIONS": "--test-reporter=tap --test-reporter-destination=stdout --test-reporter=tap "
                           "--test-reporter-destination=/tmp/pilote-tap/r.tap"}
    try:
        p = subprocess.run(["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
                            *bac_a_sable.masques_lecture(dossier),   # 13/11 : clés, ~/scripts, /proc des autres masqués
                            "--bind", tmp, "/tmp/pilote-tap", "--chdir", str(dossier), "--die-with-parent",
                            *sum((["--setenv", k, v] for k, v in env.items()), []), "bash", "-lc", commande],
                           capture_output=True, text=True, timeout=max(5, min(int(delai or 300), 600)))
        tap = Path(tmp) / "r.tap"
        brut = tap.read_text(errors="replace") if tap.exists() else ""
        cible = GD.echecs_cibles(brut, dossier) if "not ok" in brut else ""
        return f"{cible}code de sortie : {p.returncode}\n--- stdout ---\n{p.stdout}\n--- stderr ---\n{p.stderr}"
    except subprocess.TimeoutExpired:
        return "DÉLAI DÉPASSÉ, commande interrompue."
    finally:
        subprocess.run(["rm", "-rf", tmp])


def changement_fait(dossier, exclus, limite: int = 9000) -> str:
    """Le diff du principal (hors fichiers des lots) + les nouveaux fichiers et leurs exports, pour les rédacteurs."""
    g = lambda *a: subprocess.run(["git", "-C", str(dossier), *a], capture_output=True, text=True).stdout
    autres = [l[3:].strip('"') for l in g("status", "--porcelain", "-uall").splitlines()
              if not l[3:].startswith(".pilote") and l[3:].strip('"') not in exclus]
    modifies = [f for f in autres if (Path(dossier) / f).exists() and g("ls-files", f).strip()]
    nouveaux = [f for f in autres if f not in modifies and (Path(dossier) / f).is_file()]
    diff = g("diff", "HEAD", "-U2", "--", *modifies) if modifies else ""
    exp = ""
    for f in nouveaux[:5]:
        lignes = [f"{n}: {l}" for n, l in enumerate((Path(dossier) / f).read_text(errors="replace").splitlines(), 1)
                  if l.startswith("export")]
        exp += f"\n# NOUVEAU {f} (exports) :\n" + "\n".join(lignes[:30])
    txt = (diff[:limite] + ("\n[… diff coupé]" if len(diff) > limite else "")) + exp
    return f"\nCHANGEMENT DÉJÀ FAIT PAR LE PRINCIPAL :\n{txt}" if txt.strip() else ""


def _norm(chemin: str) -> str:
    c = str(chemin or "").strip()
    for pre in ("./", "/projet/"):
        if c.startswith(pre):
            c = c[len(pre):]
    return c


def _redacteur(i, lot, dossier, appeler, outil, outils, clip, tour_reussi, effort, log, contexte=""):
    t0, fichiers = time.time(), {_norm(f) for f in lot["fichiers"]}
    msgs = [{"role": "system", "content": SYSTEME},
            {"role": "user", "content": f"Projet : {dossier}\nTON LOT (seuls fichiers modifiables) : "
                                        f"{', '.join(sorted(fichiers))}\nCONSIGNE : {lot['consigne']}{contexte}"}]
    ok_prec, ecrits, lectures = False, set(), 0
    for tours in range(1, TOURS_MAX + 1):
        if tours == TOURS_MAX - 1:
            msgs.append({"role": "user", "content": "Plus que 2 tours : termine (FINI ou BLOQUÉ), sans outil."})
        rep = appeler(msgs, "low" if ok_prec and msgs[-1]["role"] == "tool" else effort, outils)
        calls = rep.get("tool_calls") or []
        if not calls:
            return i, (rep.get("content") or "").strip() or "(compte rendu vide)", tours, time.time() - t0, ecrits
        msgs.append({"role": "assistant", "content": rep.get("content") or "", "tool_calls": calls})
        sorties = []
        for tc in calls:
            fn = tc["function"]["name"]
            try:
                args = json.loads(tc["function"].get("arguments") or "{}")
                chemin = _norm(args.get("chemin") or args.get("path") or "")
                genre = GD.classer(fn, args)
                if genre == "lecture" and lectures >= REFUS:
                    out = (f"REFUSÉ (guide de décision) : {lectures} lectures sans rien écrire. Écris MAINTENANT ce que "
                           "tu as trouvé dans ton lot (remplacer_lignes), ou lance son test. Les lectures "
                           "reviennent après ta prochaine écriture ou ton prochain test.")
                elif fn in ("ecrire_fichier", "remplacer_dans_fichier", "remplacer_lignes"):   # remplacer_lignes : 16/11/2026
                    if chemin not in fichiers:
                        out = (f"Refusé : {chemin} n'est pas dans ton lot ({', '.join(sorted(fichiers))}). "
                               "Signale-le dans ton compte rendu.")
                    else:
                        out = outil(fn, args)
                        if out.startswith(("Modifié", "Écrit")):
                            ecrits.add(chemin)
                elif fn == "executer":
                    out = clip(_executer_ro(dossier, args.get("commande") or args.get("command") or "",
                                            args.get("delai_s") or 300))
                elif fn in ("lire_fichier", "lister"):
                    out = outil(fn, args)
                else:
                    out = "Outil indisponible pour un rédacteur."
            except Exception as e:  # noqa: BLE001
                out = f"Erreur : {e}"
            log(f"rédacteur {i} : {fn} {str(tc['function'].get('arguments'))[:100]} -> {out[:70]!r}")
            msgs.append({"role": "tool", "tool_call_id": tc.get("id"), "content": out})
            sorties.append((fn, out))
            if not out.startswith("REFUSÉ"):
                lectures = lectures + 1 if genre == "lecture" else (0 if genre in ("ecriture", "test") else lectures)
        ok_prec = tour_reussi(sorties)
        if lectures in (RAPPEL_1, RAPPEL_2):
            msgs.append({"role": "user", "content": f"🧭 Guide de décision : {lectures} lectures sans écrire. Écris "
                         f"maintenant (à {REFUS}, les lectures seront refusées)."})
    # à court de tours : il REND ce qu'il a trouvé (valeurs calculées, endroits) au lieu de rien
    msgs.append({"role": "user", "content": "Tours épuisés. Sans outil, rends ton compte rendu : « BLOQUÉ » puis TOUT "
                 "ce que tu as trouvé d'utile (valeurs calculées, chemin:ligne, ce qu'il faut écrire et où), pour que "
                 "le principal finisse sans refaire ta recherche."})
    rep = appeler(msgs, "low", outils)
    return i, (rep.get("content") or "").strip() or "BLOQUÉ : tours épuisés sans compte rendu.", TOURS_MAX + 1, \
        time.time() - t0, ecrits


def lancer(lots, dossier, appeler, outil, outils, clip, tour_reussi, effort="medium", log=lambda m: None) -> str:
    """lots : [{"fichiers": [...], "consigne": "..."}] (2 au plus, fichiers DISTINCTS d'un lot à l'autre)."""
    if isinstance(lots, str):
        try:
            lots = json.loads(lots)
        except ValueError:
            return "Refusé : `lots` doit être une liste d'objets {fichiers: [...], consigne: \"...\"}."
    lots = [l for l in (lots or []) if isinstance(l, dict) and l.get("fichiers") and l.get("consigne")]
    if not lots:
        return "Refusé : il faut 1 ou 2 lots {fichiers: [chemins], consigne: \"cause + ce qu'il faut changer\"}."
    if len(lots) > MAX_REDACTEURS:
        return f"Refusé : {MAX_REDACTEURS} lots au plus (au-delà, Halogen n'écrit pas plus vite). Regroupe les fichiers."
    vus = {}
    for n, l in enumerate(lots, 1):
        if isinstance(l["fichiers"], str):
            l["fichiers"] = [l["fichiers"]]
        for f in map(_norm, l["fichiers"]):
            if f in vus:
                return f"Refusé : {f} est dans le lot {vus[f]} ET le lot {n}. Un fichier = un seul lot."
            vus[f] = n
    t0 = time.time()
    contexte = changement_fait(dossier, set(vus))
    log(f"répartition : {len(lots)} rédacteur(s) en parallèle (changement transmis : {len(contexte)} car.)")
    with CF.ThreadPoolExecutor(len(lots)) as ex:
        res = sorted(ex.map(lambda il: _redacteur(il[0], il[1], dossier, appeler, outil, outils, clip, tour_reussi, effort, log, contexte),
                            enumerate(lots, 1)), key=lambda r: r[0])
    duree = time.time() - t0
    log(f"répartition finie en {duree:.0f} s")
    parties = [f"✍️ RÉPARTITION — {len(lots)} rédacteur(s) en parallèle, {duree:.0f} s. Relance maintenant TOUTE la suite "
               "de tests (les lots ont pu interagir) et vérifie les fichiers modifiés."]
    for i, cr, tours, d, ecrits in res:
        parties.append(f"── Rédacteur {i} ({d:.0f} s, {tours} tours) — lot : {', '.join(lots[i - 1]['fichiers'])}\n"
                       f"Fichiers modifiés : {', '.join(sorted(ecrits)) or 'aucun'}\n{cr[:3000]}")
    return "\n\n".join(parties)


# ── Décision de PILOTE (admin, 13/11/2026) : Qwen ne choisit JAMAIS de répartir, il n'a pas l'outil. ──────────────────
# Bancs du 13/11 : sur du CODE (E106, E107), 2 rédacteurs à contexte neuf PERDENT (15 min 42 s contre 10 min 30 s seul :
# ~4 min de démarrage, ils redécouvrent le projet). Ça ne peut payer que pour un GROS volume de texte à écrire depuis des
# sources existantes, sans lien entre elles (traduction, conversion) : chaque rédacteur n'a que sa source à lire.
# Pilote répartit donc seul, au début de l'étape (1er essai), quand elle (1) traduit/convertit, (2) apparie au moins
# 2 sources texte EXISTANTES à des cibles NEUVES, (3) pèse au moins SEUIL_MIN minutes d'écriture pour un Qwen seul.
SEUIL_MIN = float(os.environ.get("PILOTE_REPARTITION_SEUIL_MIN", 10))
DEBIT_SEUL, CAR_PAR_JETON = 76, 3.5      # jetons écrits/s par 1 Qwen (bancs du 13/11) ; caractères par jeton
_CHEMIN = re.compile(r"`([^`\n]+?)`")
_VERBE = re.compile(r"tradui|traduction|translat|version anglaise|en anglais|convertir|convertis|conversion|transpos", re.I)
_LANGUE = re.compile(r"(?<![a-z])(fr|en|es|de|it|french|english|francais|français|anglais)(?![a-z])", re.I)


def _cle(chemin: str) -> str:
    """guide.fr.md / guide_EN.md / fr/guide.md → « guide » (nom sans extension ni marque de langue)."""
    return _LANGUE.sub("", Path(chemin).name.split(".")[0]).strip("-_. ").lower()


def _texte(p: Path) -> bool:
    try:
        p.read_text(encoding="utf-8")
        return True
    except (OSError, UnicodeDecodeError):
        return False


def _paires(mission: str, dossier) -> list:
    d, vus = Path(dossier), []
    for c in map(_norm, _CHEMIN.findall(mission or "")):
        if ("/" in c or "." in c) and " " not in c and c not in vus:
            vus.append(c)
    neufs = [c for c in vus if not (d / c).exists()]
    dossiers_src = [c for c in vus if (d / c).is_dir()]
    dossiers_neufs = [c for c in neufs if not Path(c).suffix]
    if len(dossiers_src) == 1 and len(dossiers_neufs) == 1:   # « traduis `docs/fr/` dans `docs/en/` »
        racine = d / dossiers_src[0]
        return [(str(Path(dossiers_src[0]) / f.relative_to(racine)), str(Path(dossiers_neufs[0]) / f.relative_to(racine)))
                for f in sorted(racine.rglob("*")) if f.is_file()]
    par_cle = {}
    for s in (c for c in vus if (d / c).is_file()):
        par_cle.setdefault(_cle(s), []).append(s)
    paires = []
    for c in (c for c in neufs if Path(c).suffix):
        cands = par_cle.get(_cle(c)) or []
        if len(cands) == 1 and cands[0] not in (p[0] for p in paires):
            paires.append((cands[0], c))
    return paires


def decider(mission: str, dossier):
    """(lots, raison) : lots = None si Pilote ne répartit pas cette étape."""
    if not _VERBE.search(mission or ""):
        return None, "ni traduction ni conversion"
    d = Path(dossier)
    paires = [(s, c) for s, c in _paires(mission, dossier) if _texte(d / s)]
    if len(paires) < 2:
        return None, f"{len(paires)} paire source → cible neuve (il en faut 2)"
    taille = {s: (d / s).stat().st_size for s, _ in paires}
    minutes = sum(taille.values()) / CAR_PAR_JETON / DEBIT_SEUL / 60
    if minutes < SEUIL_MIN:
        return None, f"{len(paires)} paires, ≈ {minutes:.1f} min d'écriture pour un Qwen seul (< {SEUIL_MIN:g})"
    lots, poids = [[], []], [0, 0]
    for s, c in sorted(paires, key=lambda p: -taille[p[0]]):
        k = poids.index(min(poids))
        lots[k].append((s, c))
        poids[k] += taille[s]

    def consigne(lot):
        return ("Pilote a réparti cette étape entre 2 rédacteurs qui travaillent EN MÊME TEMPS. TA PART : "
                + " ; ".join(f"`{s}` → `{c}`" for s, c in lot)
                + ". Fais pour ces fichiers EXACTEMENT ce que demande l'étape ci-dessous, EN ENTIER (aucun résumé, aucune "
                "coupe), un fichier après l'autre : lis la source par gros morceaux (lire_fichier), écris la cible d'un "
                "coup (ecrire_fichier), passe au suivant. Source de plus de 60 000 caractères : écris la cible en "
                "plusieurs fois (ecrire_fichier pour le début, terminé par la ligne <!-- SUITE -->, puis "
                "remplacer_dans_fichier qui remplace <!-- SUITE --> par la partie suivante, et ainsi de suite ; retire "
                "le repère à la fin). Ne touche à rien d'autre.\nÉTAPE :\n" + mission[:4000])
    return ([{"fichiers": [c for _, c in l], "consigne": consigne(l)} for l in lots if l],
            f"{len(paires)} paires, ≈ {minutes:.0f} min d'écriture pour un Qwen seul (≥ {SEUIL_MIN:g}) → 2 rédacteurs")
