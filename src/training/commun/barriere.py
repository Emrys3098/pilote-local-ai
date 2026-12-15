"""Barrière de périmètre (consigne de l'admin, 10/11/2026) : Qwen ne modifie JAMAIS du code sans que l'utilisateur le sache.

À `terminer`, chaque fichier modifié du projet (dépôt git, référence = HEAD) doit être justifié par une PREUVE EXÉCUTÉE :
une commande qui ÉCHOUE quand on retire ce changement-là et RÉUSSIT avec lui. Sinon le changement est annulé d'office
et doit être remonté dans « À signaler ».

Exemptés : `.carte/` (la carte de l'appli), les NOUVEAUX fichiers de test, et les fichiers de test existants où Qwen n'a
fait qu'AJOUTER des lignes (nouveaux cas de test).
Les preuves tournent sur une COPIE jetable du projet (aucun effet de bord possible sur le vrai dossier).
"""
import shutil
import subprocess
import tempfile
from pathlib import Path

EST_TEST = (".test.ts", ".test.tsx", ".spec.ts", ".spec.tsx", ".test.js", ".spec.js", "_test.py", "_test.go")


def _git(projet, *args):
    return subprocess.run(["git", "-C", str(projet), *args], capture_output=True, text=True).stdout


def _est_test(f):
    return f.endswith(EST_TEST) or Path(f).name.startswith("test_")


def est_carte(f):
    return f in ("CARTE.md", ".carte") or f.startswith((".carte/", "carte/"))


def fichiers_a_prouver(projet):
    """[(chemin, etat)] avec etat 'M' (modifié/supprimé) ou 'N' (nouveau), hors exemptions."""
    sortie = []
    for l in _git(projet, "status", "--porcelain", "-uall", "--no-renames").split("\n"):
        if not l.strip():
            continue
        code, f = l[:2], l[3:].strip().strip('"')
        if est_carte(f) or f == "node_modules" or f.startswith("node_modules/"):
            continue
        nouveau = code.strip() in ("??", "A")
        if _est_test(f):
            if nouveau:
                continue
            d = _git(projet, "diff", "-U0", "HEAD", "--", f).split("\n")
            if not any(x.startswith("-") and not x.startswith("---") for x in d):
                continue      # test existant : seulement des ajouts → permis
        sortie.append((f, "N" if nouveau else "M"))
    return sortie


def _annuler(projet, f, etat):
    p = Path(projet) / f
    if etat == "N":
        p.unlink(missing_ok=True)
    else:
        subprocess.run(["git", "-C", str(projet), "checkout", "HEAD", "--", f], capture_output=True)


def _copie(projet):
    tmp = Path(tempfile.mkdtemp(prefix="barriere-"))
    c = tmp / "p"
    # copie instantanée (reflink btrfs) si possible, sinon copie classique ; jamais node_modules ni .git
    r = subprocess.run(["cp", "-a", "--reflink=always", str(projet), str(c)], capture_output=True)
    if r.returncode == 0:
        for x in ("node_modules", ".git"):
            q = c / x
            if q.is_symlink() or q.is_file():
                q.unlink()
            elif q.is_dir():
                shutil.rmtree(q)
    else:
        shutil.rmtree(c, ignore_errors=True)
        shutil.copytree(projet, c, symlinks=True, ignore=shutil.ignore_patterns("node_modules", ".git"))
    nm = Path(projet) / "node_modules"
    if nm.exists():
        (c / "node_modules").symlink_to(nm.resolve())
    return tmp, c


def _norm(t):
    import re
    return re.sub(r"[\s«»\"'’`.,;:!?()]+", " ", str(t).lower()).strip()


def verifier_preuve(projet, f, etat, commande, executer, delai=600, demande=""):
    """executer(dossier, commande, delai) -> (code, sortie). Renvoie (ok, explication)."""
    if not commande or not str(commande).strip():
        return False, "aucune preuve fournie"
    c = str(commande).strip()
    if c.lower().startswith("demande:") or c.lower().startswith("demande :"):
        cit = _norm(c.split(":", 1)[1])
        if len(cit.split()) >= 2 and cit in _norm(demande):
            return True, f"justifié par la demande (« {c.split(':', 1)[1].strip()[:80]} ») — non prouvé par un test"
        return False, "citation absente de la demande (il faut ses MOTS EXACTS, au moins 2)"
    # preuve auto-référente (ex. `grep … LE_FICHIER`) : elle ne prouve rien sur le comportement → refusée
    if not _est_test(f) and (f in c or Path(f).name in c):
        return False, ("preuve auto-référente : la commande lit le fichier lui-même au lieu de tester un comportement "
                       "(une doc ou un fichier non demandé → « À signaler », pas à modifier)")
    tmp, c = _copie(projet)
    try:
        code_avec, s_avec = executer(c, commande, delai)
        if code_avec != 0:
            return False, f"la preuve ÉCHOUE même AVEC ton changement (code {code_avec}) : {s_avec[-300:]}"
        _annuler_dans_copie(projet, c, f, etat)
        code_sans, s_sans = executer(c, commande, delai)
        if code_sans == 0:
            return False, ("la preuve RÉUSSIT aussi SANS ce changement : il n'est donc pas nécessaire à la demande "
                           "(→ à signaler, pas à modifier)")
        return True, f"prouvé (sans : code {code_sans}, avec : code 0)"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _annuler_dans_copie(projet, c, f, etat):
    cible = c / f
    if etat == "N":
        cible.unlink(missing_ok=True)
    else:
        orig = subprocess.run(["git", "-C", str(projet), "show", f"HEAD:{f}"], capture_output=True)
        if orig.returncode == 0:
            cible.write_bytes(orig.stdout)
        else:
            cible.unlink(missing_ok=True)


def controler(projet, preuves, executer, log=lambda m: None, demande=""):
    """Contrôle tous les fichiers. Annule ceux qui ne sont pas prouvés.
    Renvoie (gardes [(f, explication)], annules [(f, raison)])."""
    preuves = preuves if isinstance(preuves, dict) else {}
    gardes, annules = [], []
    for f, etat in fichiers_a_prouver(projet):
        cmd = preuves.get(f) or preuves.get("/projet/" + f) or preuves.get("./" + f)
        ok, expl = verifier_preuve(projet, f, etat, cmd, executer, demande=demande)
        log(f"barrière {f} : {'GARDÉ' if ok else 'ANNULÉ'} — {expl}")
        if ok:
            gardes.append((f, expl))
        else:
            _annuler(projet, f, etat)
            annules.append((f, expl))
    return gardes, annules


CONSIGNE = (
    "BARRIÈRE DE PÉRIMÈTRE — avant de finir, chaque fichier que tu as modifié doit être PROUVÉ nécessaire. "
    "Rappelle `terminer` avec `resume` ET `preuves` = {\"chemin/du/fichier\": \"commande\"} pour CHAQUE fichier listé "
    "ci-dessous. La commande (lancée sur une copie, dossier courant = racine du projet) doit RÉUSSIR (code 0) avec ton "
    "changement et ÉCHOUER si on retire le changement de CE fichier — typiquement un test ciblé, ex. "
    "`npx vitest run --configLoader runner src/chemin/mon.test.ts`. Un fichier sans preuve valable sera ANNULÉ d'office. "
    "Si un changement n'est pas indispensable à la demande, annule-le toi-même (`git checkout -- <fichier>`) et mets-le "
    "dans « À signaler (non modifié) ».\nFichiers à prouver :\n")


def controle_carte(projet):
    """Rappel si la carte risque d'être fausse : fichiers créés/supprimés/renommés sans mise à jour de la carte,
    ou chemins cités par la carte qui n'existent plus. Renvoie un message ou None."""
    import re
    projet = Path(projet)
    entree = projet / "CARTE.md"
    if not entree.exists():
        return None
    st = [l for l in _git(projet, "status", "--porcelain", "-uall", "--no-renames").split("\n") if l.strip()]
    structure = [l[3:].strip('"') for l in st if l[:2].strip() in ("??", "A", "D")
                 and not est_carte(l[3:].strip('"')) and not _est_test(l[3:].strip('"'))
                 and not l[3:].startswith("node_modules")]
    carte_touchee = any(est_carte(l[3:].strip('"')) for l in st)
    msgs = []
    if structure and not carte_touchee:
        msgs.append("Tu as créé/supprimé des fichiers sans mettre la carte à jour : " + ", ".join(structure[:10]))
    textes = [entree.read_text(errors="ignore")] + [p.read_text(errors="ignore") for p in (projet / "carte").rglob("*.md")] \
        if (projet / "carte").is_dir() else [entree.read_text(errors="ignore")]
    manquants = sorted({c for t in textes for c in re.findall(r"`([\w./@-]+/[\w.@-]+\.\w+)`", t)
                        if not (projet / c).exists()})
    if manquants:
        msgs.append("La carte cite des chemins qui n'existent pas : " + ", ".join(manquants[:15]))
    return ("CARTE À METTRE À JOUR (§ A Entretien) — " + " ; ".join(msgs) +
            ". Corrige la carte (court, ciblé), puis rappelle `terminer`.") if msgs else None
