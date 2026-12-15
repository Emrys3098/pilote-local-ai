"""Benchmark de dév IA : le registre de tests (~/workspace/registre-tests) vu depuis l'interface.

- donnees()  : bancs, scores par modèle, lignes détaillées par exercice (pour le comparateur)
- journal()  : le journal d'un exercice (raisonnement, appels d'outils, réponse)
- passer()   : fait passer des bancs à un autre modèle (admin) — les résultats s'ajoutent tout seuls au tableau
- etat()     : passages en cours
"""
import importlib.util
import json
import os
import re
import subprocess
import time
from pathlib import Path

REGISTRE = Path.home() / "workspace" / "registre-tests"
ENCOURS = REGISTRE / "encours.json"
HALOGEN_URL = "http://127.0.0.1:8731/v1/chat/completions"
HALOGEN_MODELE = "halogen-qwen3.8-flash-next"
OLLAMA_URL = "http://127.0.0.1:11434/v1/chat/completions"
RACINES_JOURNAUX = [Path.home() / "scripts", Path.home() / "workspace"]


def _registre():
    spec = importlib.util.spec_from_file_location("registre", REGISTRE / "registre.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _lire(f, defaut):
    try:
        return json.loads(Path(f).read_text())
    except (OSError, ValueError):
        return defaut


def _vivant(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def etat():
    passages = [p for p in _lire(ENCOURS, []) if _vivant(p.get("pid", 0))]
    for p in passages:
        try:
            p["dernieres_lignes"] = Path(p["journal"]).read_text()[-1500:]
        except OSError:
            p["dernieres_lignes"] = ""
    # campagnes lancées hors interface (ex. entraînement de recopie) : signalées pour expliquer la lenteur
    autres = subprocess.run(["pgrep", "-af", "entrainement[.]py|exercices[.]py|bench[.]py|agent[.]py"],
                            capture_output=True, text=True).stdout.strip().splitlines()
    autres = [a.split(" ", 1)[1][:160] for a in autres if "registre.py" not in a and " -c " not in a]
    return {"passages": passages, "autres_campagnes": autres}


def donnees():
    R = _registre()
    bancs = [{k: b[k] for k in ("id", "nom", "mesure", "duree")} for b in R.bancs("x")]
    modeles = []
    for f in sorted((REGISTRE / "scores").glob("*.json")):
        s = _lire(f, {})
        etiq = s.get("etiquette", f.stem)
        try:   # relu en direct dans les dossiers des bancs : une campagne en cours apparaît au fil de l'eau
            lignes = R.collecter(etiq)
        except Exception:  # noqa: BLE001 — à défaut, le dernier instantané
            lignes = _lire(REGISTRE / "exercices" / f"{etiq}.json", [])
        modeles.append({**s, "lignes": lignes})
    return {"bancs": bancs, "modeles": modeles, "etat": etat(), "maj": time.strftime("%Y-%m-%d %H:%M")}


def journal(body):
    chemin = Path(str(body.get("journal", ""))).resolve()
    if not any(str(chemin).startswith(str(r)) for r in RACINES_JOURNAUX) or not chemin.is_file():
        raise ValueError("Journal introuvable.")
    texte = chemin.read_text(errors="replace")
    return {"chemin": str(chemin), "taille": len(texte),
            "texte": texte if len(texte) <= 60000 else texte[:30000] + "\n\n… (milieu coupé) …\n\n" + texte[-30000:]}


def _etiquette(tag):
    e = re.sub(r"[^a-z0-9.]+", "-", (tag or "").lower()).strip("-")
    return e or f"qwen3.8-{time.strftime('%Y%m%d')}"


def passer(user, body):
    if user.get("role") != "admin":
        raise PermissionError("Seul l'administrateur peut lancer un passage de tests.")
    tag = str(body.get("tag", ""))
    etiquette = _etiquette(body.get("etiquette") or tag)
    if etiquette == "qwen3.8":
        raise ValueError("« qwen3.8 » est la référence : choisis une autre étiquette pour ne pas l'écraser.")
    bancs = [b for b in body.get("bancs", []) if re.fullmatch(r"[a-z0-9-]+", str(b))]
    if not bancs:
        raise ValueError("Choisis au moins un banc.")
    if any(p["etiquette"] == etiquette for p in etat()["passages"]):
        raise ValueError(f"Un passage « {etiquette} » est déjà en cours.")
    url, modele = (HALOGEN_URL, HALOGEN_MODELE) if not tag else (OLLAMA_URL, tag)
    (REGISTRE / "journaux").mkdir(exist_ok=True)
    jf = REGISTRE / "journaux" / f"{etiquette}-passage-{time.strftime('%Y%m%d-%H%M')}.log"
    with open(jf, "w") as j:
        proc = subprocess.Popen(["/usr/bin/python3", "-u", str(REGISTRE / "registre.py"),
                                 "passer", "--etiquette", etiquette, "--modele", modele, "--url", url, "--bancs", ",".join(bancs)],
                                cwd=REGISTRE, stdout=j, stderr=subprocess.STDOUT, start_new_session=True)
    passages = [p for p in _lire(ENCOURS, []) if _vivant(p.get("pid", 0))]
    passages.append({"pid": proc.pid, "etiquette": etiquette, "modele": modele, "bancs": bancs, "par": user.get("name", ""),
                     "debut": time.strftime("%Y-%m-%d %H:%M"), "journal": str(jf)})
    ENCOURS.write_text(json.dumps(passages, ensure_ascii=False, indent=1))
    return {"ok": True, "etiquette": etiquette, "modele": modele, "pid": proc.pid}
