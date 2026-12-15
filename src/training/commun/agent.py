"""Moteur commun des bancs d'entraînement (agentique extrême, 3D, jeux vidéo).

Qwen (Halogen) travaille dans un dossier de projet avec des outils fichiers + une commande `executer` dans un bac à
sable bwrap (pas de réseau, seul le projet est inscriptible, /tmp privé). Chaque tâche :
  taches/<id>/enonce.md     consigne donnée à Qwen
  taches/<id>/fourni/       copié dans le projet au départ (squelette, tests visibles, données)
  taches/<id>/noter.py      noter(dossier) -> {"score": 0..1, "rapport": str}   (tests cachés : jamais copiés)
Résultats : <banc>/resultats/<phase>-<id>.json (+ .log du déroulé).
"""
import base64
import json
import os
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path

URL = os.environ.get("QWEN_URL", "http://127.0.0.1:8731/v1/chat/completions")
MODELE = os.environ.get("QWEN_MODELE", "halogen-qwen3.8-flash-next")
VISION_URL = os.environ.get("RECOPIE_VISION_URL", "http://127.0.0.1:8731/v1/chat/completions")
VISION_MODELE = os.environ.get("RECOPIE_VISION_MODELE", "halogen-qwen3.8-flash-next")
SUFFIXE = ("-" + os.environ["REGISTRE_ETIQUETTE"]) if os.environ.get("REGISTRE_ETIQUETTE") else ""
MAX_SORTIE = 12000


# ---------------------------------------------------------------- appels à Qwen

def _post(url, corps, delai):
    req = urllib.request.Request(url, json.dumps(corps).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=delai) as r:
        return json.load(r)


def appeler(messages, effort, outils, journal=None):
    corps = {"model": MODELE, "max_tokens": 32768, "temperature": 0.2, "messages": messages,
             "reasoning": {"effort": effort}, "tools": [{"type": "function", "function": d} for d in outils]}
    debut, essai = time.time(), 0
    while True:
        try:
            return _post(URL, corps, 3600)["choices"][0]["message"]
        except Exception as e:  # noqa: BLE001
            essai += 1
            # moteur absent (création d'image, redémarrage) : on attend son retour jusqu'à 3 h, ce n'est pas un échec
            absent = isinstance(e, (ConnectionError, TimeoutError)) or isinstance(getattr(e, "reason", None), OSError) \
                or getattr(e, "code", None) in (502, 503, 504) or any(m in str(e) for m in (
                    "Connection refused", "Connection reset", "Remote end closed", "timed out"))
            if (absent and time.time() - debut < 3 * 3600) or (not absent and essai < 3):
                if essai == 1 and journal:
                    journal.write(f"\n(moteur indisponible : {e} — attente)\n")
                time.sleep(30 if absent else 30 * essai)
                continue
            raise


def voir(pngs, consigne, delai=600):
    """Qwen-vision regarde une ou plusieurs images (rendus 3D, captures de jeu)."""
    contenu = [{"type": "text", "text": consigne}]
    for p in pngs:
        contenu.append({"type": "image_url", "image_url": {
            "url": "data:image/png;base64," + base64.b64encode(Path(p).read_bytes()).decode()}})
    try:
        r = _post(VISION_URL, {"model": VISION_MODELE, "max_tokens": 3000, "temperature": 0.1,
                               "reasoning": {"effort": "low"}, "messages": [{"role": "user", "content": contenu}]}, delai)
        return (r["choices"][0]["message"].get("content") or "").strip()
    except Exception as e:  # noqa: BLE001
        return f"(vision indisponible : {e})"


# ---------------------------------------------------------------- bac à sable

def bac_a_sable(projet, commande, delai=120, reseau=False, extra_ro=()):
    """Exécute `commande` (bash) dans le projet : système en lecture seule, projet inscriptible, pas de réseau."""
    projet = Path(projet).resolve()
    args = ["bwrap", "--die-with-parent", "--unshare-all", "--new-session",
            "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib", "/lib",
            "--symlink", "usr/lib64", "/lib64", "--symlink", "usr/sbin", "/sbin",
            "--ro-bind", "/etc", "/etc", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
            "--bind", str(projet), "/projet", "--chdir", "/projet",
            "--setenv", "HOME", "/tmp", "--setenv", "PATH", "/usr/local/bin:/usr/bin:/bin",
            "--setenv", "LANG", "C.UTF-8"]
    if reseau:
        args.insert(3, "--share-net")
    for p in extra_ro:
        args += ["--ro-bind", str(p), str(p)]
    try:
        r = subprocess.run(args + ["bash", "-c", commande], capture_output=True, text=True, timeout=delai)
        sortie, code = (r.stdout + r.stderr), r.returncode
    except subprocess.TimeoutExpired as e:
        sortie = ((e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")) + \
                 f"\n[délai de {delai} s dépassé : commande arrêtée]"
        code = -9
    if len(sortie) > MAX_SORTIE:
        sortie = sortie[:MAX_SORTIE // 2] + f"\n… ({len(sortie) - MAX_SORTIE} caractères coupés) …\n" + sortie[-MAX_SORTIE // 2:]
    return code, sortie


# ---------------------------------------------------------------- outils de base

OUTILS_BASE = [
    {"name": "lister", "description": "Liste les fichiers du projet (récursif, 300 max).",
     "parameters": {"type": "object", "properties": {"chemin": {"type": "string"}}}},
    {"name": "lire", "description": "Lit un fichier du projet (lignes numérotées). debut/fin optionnels (numéros de ligne).",
     "parameters": {"type": "object", "properties": {"chemin": {"type": "string"}, "debut": {"type": "integer"},
                                                     "fin": {"type": "integer"}}, "required": ["chemin"]}},
    {"name": "ecrire", "description": "Crée ou remplace entièrement un fichier du projet.",
     "parameters": {"type": "object", "properties": {"chemin": {"type": "string"}, "contenu": {"type": "string"}},
                    "required": ["chemin", "contenu"]}},
    {"name": "remplacer", "description": "Remplace un passage EXACT et unique d'un fichier par un autre.",
     "parameters": {"type": "object", "properties": {"chemin": {"type": "string"}, "ancien": {"type": "string"},
                                                     "nouveau": {"type": "string"}}, "required": ["chemin", "ancien", "nouveau"]}},
    {"name": "executer", "description": "Exécute une commande bash dans le projet (bac à sable sans réseau, dossier "
     "courant = /projet). delai en secondes (défaut 120, max 900).",
     "parameters": {"type": "object", "properties": {"commande": {"type": "string"}, "delai": {"type": "integer"}},
                    "required": ["commande"]}},
    {"name": "voir_image", "description": "Fait regarder une image PNG du projet (rendu, capture) par la vision : "
     "description et réponse à ta question.",
     "parameters": {"type": "object", "properties": {"chemin": {"type": "string"}, "question": {"type": "string"}},
                    "required": ["chemin"]}},
    {"name": "terminer", "description": "Déclare le travail fini (résumé honnête : ce qui marche, ce qui reste).",
     "parameters": {"type": "object", "properties": {"resume": {"type": "string"}}, "required": ["resume"]}},
]

TERMINER_BARRIERE = {"name": "terminer", "description": "Déclare le travail fini (résumé honnête : fichiers modifiés, preuves, "
     "« À signaler (non modifié) »). preuves = {\"chemin\": \"commande\"} : pour CHAQUE fichier modifié, une commande qui "
     "réussit avec ton changement et échoue sans lui (barrière de périmètre).",
     "parameters": {"type": "object", "properties": {"resume": {"type": "string"},
                                                     "preuves": {"type": "object", "additionalProperties": {"type": "string"}}},
                    "required": ["resume"]}}


def _dans(projet, chemin):
    p = (Path(projet) / (chemin or ".").lstrip("/").removeprefix("projet/")).resolve()
    if p != Path(projet).resolve() and Path(projet).resolve() not in p.parents:
        raise ValueError("chemin hors du projet")
    return p


ALIAS = {"content": "contenu", "path": "chemin", "file": "chemin", "file_path": "chemin", "filename": "chemin",
         "old": "ancien", "old_string": "ancien", "new": "nouveau", "new_string": "nouveau",
         "command": "commande", "cmd": "commande", "start": "debut", "end": "fin", "timeout": "delai",
         "summary": "resume", "question_image": "question"}


def outil_base(nom, a, projet, extra_ro=()):
    # Qwen écrit parfois les noms de paramètres en anglais : on les ramène aux noms attendus
    for k, v in ALIAS.items():
        if k in a and v not in a:
            a[v] = a.pop(k)
    if nom == "lister":
        racine = _dans(projet, a.get("chemin"))
        fichiers = sorted(str(f.relative_to(projet)) for f in racine.rglob("*")
                          if f.is_file() and "__pycache__" not in f.parts and "node_modules" not in f.parts)
        return "\n".join(fichiers[:300]) or "(vide)"
    if nom == "lire":
        lignes = _dans(projet, a["chemin"]).read_text(errors="replace").splitlines()
        d, f = max(1, int(a.get("debut") or 1)), int(a.get("fin") or len(lignes))
        f = min(f, d + 799)
        return "\n".join(f"{i:5d}  {l}" for i, l in enumerate(lignes[d - 1:f], d)) + \
            (f"\n… (fichier de {len(lignes)} lignes)" if f < len(lignes) else "")
    if nom == "ecrire":
        p = _dans(projet, a["chemin"])
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(a["contenu"])
        return f"écrit : {p.relative_to(projet)} ({len(a['contenu'])} caractères)"
    if nom == "remplacer":
        p = _dans(projet, a["chemin"])
        t = p.read_text()
        n = t.count(a["ancien"])
        if n != 1:
            return f"refusé : le passage apparaît {n} fois (il doit être unique et exact)"
        p.write_text(t.replace(a["ancien"], a["nouveau"]))
        return "remplacé"
    if nom == "executer":
        cmd = a.get("commande") or a.get("command") or a.get("cmd")   # Qwen écrit parfois le nom anglais
        if not cmd:
            return "refusé : paramètre manquant — appelle executer avec {\"commande\": \"<ta commande bash>\"}"
        code, sortie = bac_a_sable(projet, cmd, min(int(a.get("delai") or 120), 900), extra_ro=extra_ro)
        return f"[code {code}]\n{sortie}"
    if nom == "voir_image":
        return voir([_dans(projet, a["chemin"])], a.get("question") or "Décris précisément cette image.")
    return None


# ---------------------------------------------------------------- boucle d'agent

def alleger(messages, garder=6):
    for m in [m for m in messages if m["role"] == "tool"][:-garder]:
        if len(m["content"]) > 2000:
            m["content"] = m["content"][:1600] + "\n… (ancienne sortie raccourcie — relance l'outil si besoin)"


def agent(systeme, tache, projet, journal, effort="high", max_tours=100, outils_sup=(), executer_sup=None,
          extra_ro=(), barriere=False):
    """Fait travailler Qwen jusqu'à `terminer` ou épuisement des tours. Renvoie les statistiques.
    barriere=True : barrière de périmètre à `terminer` (cf. barriere.py) — le projet doit être un dépôt git."""
    outils = OUTILS_BASE + list(outils_sup)
    if barriere:
        import barriere as B
        outils = [o for o in outils if o["name"] != "terminer"] + [TERMINER_BARRIERE]
        tours_barriere = 0
        carte_rappelee = False

        def _exec_preuve(dossier, cmd, delai):
            return bac_a_sable(dossier, cmd, delai, extra_ro=extra_ro)
    messages = [{"role": "system", "content": systeme},
                {"role": "user", "content": tache + f"\n\nTu disposes de {max_tours} tours au plus."}]
    stats = {"appels": {}, "tours": 0, "resume": ""}
    for tour in range(max_tours):
        stats["tours"] = tour + 1
        restant = max_tours - tour
        if restant in (max_tours // 2, 15, 5, 2) and tour:
            messages.append({"role": "user", "content": f"Plus que {restant} tours." + (
                " Fais passer les tests, ne peaufine pas." if restant <= 15 else "")})
        alleger(messages)
        msg = appeler(messages, effort, outils, journal)
        appels = msg.get("tool_calls") or []
        messages.append({k: v for k, v in msg.items() if k in ("role", "content", "tool_calls") and v is not None})
        if msg.get("content"):
            journal.write(f"\n## tour {tour + 1} — Qwen\n{msg['content'][:3000]}\n")
        if not appels:
            texte = msg.get("content") or ""
            if tour < max_tours - 1 and ("<tool_call>" in texte or "<function=" in texte):
                messages.append({"role": "user", "content": "Ton dernier appel d'outil est tronqué (réponse trop longue). "
                                 "Recommence plus court : écris un gros fichier en plusieurs morceaux (ecrire puis remplacer)."})
                continue
            if tour < max_tours - 1:
                messages.append({"role": "user", "content": "Continue avec les outils ; appelle `terminer` quand tout est fini et testé."})
                continue
            break
        fini = False
        for a in appels:
            nom = a["function"]["name"]
            try:
                args = json.loads(a["function"].get("arguments") or "{}")
                if not isinstance(args, dict):
                    raise ValueError
            except ValueError:
                res = "Arguments JSON invalides."
                args = {}
            else:
                try:
                    if nom == "terminer" and barriere:
                        stats["resume"] = args.get("resume", "")[:4000]
                        a_prouver = B.fichiers_a_prouver(projet)
                        rappel_carte = B.controle_carte(projet) if not carte_rappelee else None
                        if rappel_carte and tour < max_tours - 1:
                            carte_rappelee = True
                            res = rappel_carte
                        elif a_prouver and not args.get("preuves") and tours_barriere == 0 and tour < max_tours - 1:
                            tours_barriere = 1
                            res = B.CONSIGNE + "\n".join(f"- {f}" for f, _ in a_prouver)
                        else:
                            tours_barriere += 1
                            gardes, annules = B.controler(projet, args.get("preuves"), _exec_preuve,
                                                          lambda m: journal.write(f"\n[{m}]\n"), demande=tache)
                            stats.setdefault("barriere", []).append({"gardes": gardes, "annules": annules})
                            if annules and tours_barriere < 3 and tour < max_tours - 1:
                                res = ("BARRIÈRE : changements ANNULÉS (non prouvés) :\n" +
                                       "\n".join(f"- {f} : {r}" for f, r in annules) +
                                       "\nIls sont revenus à l'original. Ne les refais pas sans preuve : mets-les dans "
                                       "« À signaler (non modifié) ». Vérifie que tes tests passent encore, puis rappelle "
                                       "`terminer` (resume complet + preuves des fichiers restants).")
                            else:
                                if annules:
                                    stats["resume"] += ("\n\n[BARRIÈRE] Annulé d'office (non prouvé) : " +
                                                        "; ".join(f"{f} ({r[:120]})" for f, r in annules))
                                res, fini = "Noté. Fin du travail.", True
                    elif nom == "terminer":
                        stats["resume"] = args.get("resume", "")[:4000]
                        res, fini = "Noté. Fin du travail.", True
                    else:
                        res = outil_base(nom, args, projet, extra_ro)
                        if res is None and executer_sup:
                            res = executer_sup(nom, args)
                        if res is None:
                            res = f"Outil inconnu : {nom}"
                except Exception as e:  # noqa: BLE001
                    res = f"Erreur : {type(e).__name__}: {e}"
            stats["appels"][nom] = stats["appels"].get(nom, 0) + 1
            court = {k: (v[:300] + "…" if isinstance(v, str) and len(v) > 300 else v) for k, v in args.items()}
            journal.write(f"\n### tour {tour + 1} — {nom} {json.dumps(court, ensure_ascii=False)[:800]}\n{str(res)[:2500]}\n")
            journal.flush()
            messages.append({"role": "tool", "tool_call_id": a.get("id", ""), "content": str(res)})
        if fini:
            break
    return stats


# ---------------------------------------------------------------- campagne

def campagne(banc_dir, systeme, phase, ids, effort, max_tours, outils_sup_fn=None, extra_ro=(), paralleles=1):
    """Joue les tâches `ids` d'un banc et écrit un résultat par tâche."""
    import importlib.util
    from concurrent.futures import ThreadPoolExecutor
    banc_dir = Path(banc_dir)
    travail, resultats = banc_dir / ("travail" + SUFFIXE) / phase, banc_dir / ("resultats" + SUFFIXE)
    resultats.mkdir(parents=True, exist_ok=True)
    # Reprise après un redémarrage (13/11/2026) : l'ordonnanceur relance l'entraînement interrompu avec
    # ENTRAINEMENT_REPRISE_DEPUIS = heure de son premier départ → les tâches déjà notées depuis sont gardées telles quelles.
    reprise_depuis = float(os.environ.get("ENTRAINEMENT_REPRISE_DEPUIS") or 0)

    def une(tid):
        deja = resultats / f"{phase}-{tid}.json"
        if reprise_depuis and deja.exists() and deja.stat().st_mtime >= reprise_depuis:
            res = json.loads(deja.read_text())
            print(f"{time.strftime('%d/%m %H:%M')} {phase} {tid:28s} {res['score']:.0%}  (déjà noté avant l'interruption : gardé)", flush=True)
            return res
        td = banc_dir / "taches" / tid
        projet = travail / tid
        shutil.rmtree(projet, ignore_errors=True)
        if (td / "fourni").is_dir():
            shutil.copytree(td / "fourni", projet)
        projet.mkdir(parents=True, exist_ok=True)
        t0 = time.time()
        with open(resultats / f"{phase}-{tid}.log", "w") as journal:
            try:
                sup, ex = outils_sup_fn(projet) if outils_sup_fn else ((), None)
                stats = agent(systeme, (td / "enonce.md").read_text(), projet, journal, effort, max_tours, sup, ex, extra_ro)
            except Exception as e:  # noqa: BLE001
                stats = {"erreur": f"{type(e).__name__}: {e}"[:500]}
            spec = importlib.util.spec_from_file_location(f"noter_{tid}", td / "noter.py")
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            try:
                note = mod.noter(projet)
            except Exception as e:  # noqa: BLE001
                note = {"score": 0.0, "rapport": f"Correcteur en erreur : {type(e).__name__}: {e}"}
            journal.write("\n\n# NOTE CACHÉE\n" + note["rapport"])
        res = {"tache": tid, "phase": phase, "score": round(note["score"], 4), "rapport": note["rapport"][:20000],
               "duree_min": round((time.time() - t0) / 60, 1), "modele": MODELE, **stats}
        (resultats / f"{phase}-{tid}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
        print(f"{time.strftime('%d/%m %H:%M')} {phase} {tid:28s} {res['score']:.0%}  ({res['duree_min']} min, "
              f"{stats.get('tours', '?')} tours, {stats.get('appels', {})})", flush=True)
        return res

    with ThreadPoolExecutor(paralleles) as ex:
        tous = list(ex.map(une, ids))
    print(f"=== {phase} : moyenne {sum(r['score'] for r in tous) / len(tous):.0%} — " +
          ", ".join(f"{r['tache']} {r['score']:.0%}" for r in tous), flush=True)
    return tous


# ---------------------------------------------------------------- notation par tests cachés

def tests_caches(projet, fichiers, commande, delai=900):
    """Copie le projet dans un dossier jetable, y ajoute les fichiers cachés {nom: contenu}, lance `commande` dans le
    bac à sable. La commande doit imprimer en DERNIÈRE ligne un JSON {"reussis": n, "total": m, "details": [...]}."""
    import tempfile
    with tempfile.TemporaryDirectory(prefix="note-") as tmp:
        copie = Path(tmp) / "p"
        shutil.copytree(projet, copie, ignore=shutil.ignore_patterns("__pycache__", "node_modules", ".git"))
        for nom, contenu in fichiers.items():
            (copie / nom).parent.mkdir(parents=True, exist_ok=True)
            (copie / nom).write_bytes(contenu if isinstance(contenu, bytes) else contenu.encode())
        code, sortie = bac_a_sable(copie, commande, delai)
    for ligne in reversed(sortie.strip().splitlines()):
        try:
            r = json.loads(ligne)
            if isinstance(r, dict) and "total" in r:
                score = r["reussis"] / max(1, r["total"])
                rapport = f"{r['reussis']}/{r['total']} tests cachés réussis\n" + "\n".join(map(str, r.get("details", [])[:60]))
                return {"score": score, "rapport": rapport}
        except ValueError:
            continue
    return {"score": 0.0, "rapport": f"Les tests cachés n'ont pas pu tourner (code {code}) :\n{sortie[-3000:]}"}
