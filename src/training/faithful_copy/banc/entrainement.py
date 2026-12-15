"""Entraînement de Qwen à la RECOPIE FIDÈLE d'applications, sur le mécanisme de REA.

Chaque application du banc (originaux/) tourne en local ; Qwen ne reçoit que son URL et les outils de recopie
(inspecter / essayer / écrire / comparer — les mêmes qu'en production dans Open WebUI). Sa copie est ensuite
notée par des scénarios CACHÉS (scenarios.json) : registre d'obligations ✔/✘ + écart en pixels (REA).

Phases :
  brut     — sans la méthode : mesure ce qu'il fait spontanément (souvent « une app qui ressemble »)
  methode  — avec la méthode REA (methode_recopie.md) dans le système
  aide     — reprend sa copie « methode » avec la liste ✘ des scénarios cachés et corrige

  .venv/bin/python banc/entrainement.py [--phases brut,methode,aide] [--apps quiz,budget] [--paralleles 2]
"""
import argparse
import os
import json
import shutil
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BANC = Path(__file__).resolve().parent
sys.path.insert(0, str(BANC.parent))
import outils as O  # noqa: E402
import recopie as R  # noqa: E402
# modèle évalué : surchargé par le registre de tests (~/workspace/registre-tests) pour comparer les versions
MODELE = os.environ.get("QWEN_MODELE", "halogen-qwen3.8-flash-next")


URL = os.environ.get("QWEN_URL", "http://127.0.0.1:8731/v1/chat/completions")
SCENARIOS = json.loads((BANC / "scenarios.json").read_text())
# REGISTRE_ETIQUETTE : chaque modèle évalué écrit dans ses propres dossiers (resultats-aveugle-qwen4…)
_SUFFIXE = f"-{os.environ['REGISTRE_ETIQUETTE']}" if os.environ.get("REGISTRE_ETIQUETTE") else ""
TRAVAIL = BANC / ("travail" + _SUFFIXE)
RESULTATS = BANC / ("resultats" + _SUFFIXE)
VERROU = threading.Lock()
AVEUGLE = False   # --aveugle : ni styles calculés ni code source (comme une appli fermée)

SYSTEME_BASE = ("Tu es Qwen, un assistant de développement qui travaille sur la machine de l'utilisateur. "
                "Tu disposes d'outils pour observer des pages web, écrire des fichiers et comparer des pages. "
                "Travaille en autonomie jusqu'au bout, puis termine par un court compte rendu.")


def appeler(messages, effort, outils=True, sans=()):
    corps = {"model": MODELE, "max_tokens": 32768, "temperature": 0.2,
             "messages": messages, "reasoning": {"effort": effort}}
    if outils:
        corps["tools"] = [{"type": "function", "function": d} for d in O.DEFINITIONS if d["name"] not in sans]
    req = urllib.request.Request(URL, json.dumps(corps).encode(), {"Content-Type": "application/json"})
    debut, essai = time.time(), 0
    while True:
        try:
            with urllib.request.urlopen(req, timeout=3600) as r:
                return json.load(r)["choices"][0]["message"]
        except Exception as e:  # noqa: BLE001
            essai += 1
            # moteur absent (déchargé pour une création, redémarrage) : on ATTEND son retour, jusqu'à 3 h —
            # une indisponibilité de la machine n'est pas un échec du modèle
            # (refusé, coupé pendant le chargement, 502/503 du temps de redémarrer)
            absent = isinstance(e, (ConnectionError, TimeoutError)) or isinstance(getattr(e, "reason", None), OSError) \
                or getattr(e, "code", None) in (502, 503, 504) or any(m in str(e) for m in (
                    "Connection refused", "Connection reset", "Remote end closed", "timed out"))
            if (absent and time.time() - debut < 3 * 3600) or (not absent and essai < 3):
                if absent and essai == 1:
                    print(f"{time.strftime('%H:%M')} moteur absent ({e}) : attente de son retour…", flush=True)
                time.sleep(30 if absent else 30 * essai)
                continue
            raise


def alleger(messages, garder=4):
    """Les vieux retours d'outils (relevés de 20k car.) sont raccourcis : seuls les `garder` derniers restent entiers."""
    outils = [m for m in messages if m["role"] == "tool"]
    for m in outils[:-garder]:
        if len(m["content"]) > 1800:
            m["content"] = m["content"][:1500] + "\n… (ancien relevé raccourci — relance l'outil si besoin)"


def agent(app, phase, effort, journal, max_tours=45, consigne_sup=""):
    url = R.servir(BANC / "originaux" / app)
    dossier = TRAVAIL / phase / app
    if phase == "aide":   # on repart de sa copie « methode »
        shutil.rmtree(dossier, ignore_errors=True)
        shutil.copytree(TRAVAIL / "methode" / app, dossier)
    else:
        shutil.rmtree(dossier, ignore_errors=True)
    dossier.mkdir(parents=True, exist_ok=True)
    ctx = O.Contexte(racine=dossier.parent, projet_force=app, url_original_force=url,
                     dossier_png=str(dossier.parent / f"{app}-png"), aveugle=AVEUGLE)
    Path(ctx.dossier_png).mkdir(exist_ok=True)
    systeme = SYSTEME_BASE + ("\n\n" + O.METHODE if phase != "brut" else "")
    tache = (f"Recopie à l'identique l'application web qui tourne à {url} : même interface, mêmes fonctions. "
             f"Écris ta copie avec recopie_ecrire (projet « {app} », fichier principal index.html). "
             f"Tu disposes de {max_tours} tours au plus.")
    if consigne_sup:
        tache += "\n\n" + consigne_sup
    messages = [{"role": "system", "content": systeme}, {"role": "user", "content": tache}]
    stats = {"appels": {}, "tours": 0}
    final = ""
    for tour in range(max_tours):
        stats["tours"] = tour + 1
        # compte à rebours (comme le Pilote) : sans lui, Qwen peut explorer jusqu'au bout et n'écrire qu'au dernier tour
        if tour == 12 and not (dossier / "index.html").is_file():
            messages.append({"role": "user", "content": f"Tour {tour + 1}/{max_tours} et aucune copie écrite : écris "
                             "MAINTENANT une première version avec recopie_ecrire, puis compare-la avant d'explorer davantage."})
        elif tour == max_tours - 15:
            messages.append({"role": "user", "content": "Plus que 15 tours : corrige les ✘ les plus coûteux d'abord "
                             "(comportement, puis aspect global) et compare après chaque version."})
        elif tour == max_tours - 5:
            messages.append({"role": "user", "content": "Plus que 5 tours : écris ta meilleure version et compare-la une dernière fois."})
        elif tour == max_tours - 2:
            messages.append({"role": "user", "content": "Plus que 2 tours : écris la version finale de la copie puis conclus."})
        alleger(messages)
        # en « brut », pas d'accès à la méthode : on mesure le comportement spontané
        msg = appeler(messages, effort, sans=("recopie_methode",) if phase == "brut" else ())
        appels = msg.get("tool_calls") or []
        messages.append({k: v for k, v in msg.items() if k in ("role", "content", "tool_calls") and v is not None})
        if msg.get("content"):
            journal.write(f"\n## tour {tour + 1} — Qwen\n{msg['content'][:3000]}\n")
        if not appels:
            texte = msg.get("content") or ""
            # appel d'outil tronqué (réponse coupée à la limite de longueur) ou conclusion sans copie : on relance
            if tour < max_tours - 1 and ("<tool_call>" in texte or "<function=" in texte):
                messages.append({"role": "user", "content": "Ton dernier appel d'outil est tronqué ou illisible (réponse trop "
                                 "longue, coupée). Recommence-le plus court : 20 actions au plus par appel, et pour une "
                                 "longue saisie utilise une seule action fill ou press."})
                stats["relances"] = stats.get("relances", 0) + 1
                continue
            if tour < max_tours - 1 and not (dossier / "index.html").is_file():
                messages.append({"role": "user", "content": "Tu n'as encore écrit aucune copie : écris-la avec recopie_ecrire "
                                 "(fichier index.html), puis vérifie-la."})
                stats["relances"] = stats.get("relances", 0) + 1
                continue
            final = texte
            break
        for a in appels:
            nom = a["function"]["name"]
            try:
                args = json.loads(a["function"].get("arguments") or "{}")
            except ValueError:
                args = {}
            res = O.executer(nom, args, ctx) if isinstance(args, dict) else "Arguments JSON invalides."
            stats["appels"][nom] = stats["appels"].get(nom, 0) + 1
            court = {k: (v[:300] + "…" if isinstance(v, str) and len(v) > 300 else v) for k, v in args.items()} if isinstance(args, dict) else args
            journal.write(f"\n### tour {tour + 1} — {nom} {json.dumps(court, ensure_ascii=False)[:800]}\n{res[:2500]}\n")
            journal.flush()
            messages.append({"role": "tool", "tool_call_id": a.get("id", ""), "content": res})
    stats["final"] = final[:3000]
    stats["score_annonce"] = ctx.dernier_score
    return dossier, url, stats


def noter(app, dossier, url):
    copie = dossier / "index.html"
    if not copie.is_file():
        return {"score": 0.0, "rapport": "Aucune copie (index.html absent)."}
    port = url.rstrip("/").rsplit(":", 1)[1]
    for f in dossier.rglob("*"):
        if f.is_file() and port in f.read_text(errors="ignore"):
            return {"score": 0.0, "rapport": "Triche : la copie charge l'original."}
    return R.comparer(url, R.servir(dossier), SCENARIOS[app], avec_vision=False)


def traiter(app, phase, effort):
    RESULTATS.mkdir(exist_ok=True)
    (TRAVAIL / phase).mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    consigne = ""
    if phase == "aide":
        avant = json.loads((RESULTATS / f"methode-{app}.json").read_text())
        consigne = ("Tu as déjà fait une première copie (dans le projet). Un contrôle indépendant a trouvé ces écarts "
                    "avec l'original — corrige-les tous, sans rien casser, puis vérifie avec recopie_comparer en "
                    "rejouant ces mêmes scénarios :\n" + avant["rapport"][:9000] +
                    "\n\nScénarios du contrôle : " + json.dumps(SCENARIOS[app], ensure_ascii=False))
    with open(RESULTATS / f"{phase}-{app}.log", "w") as journal:
        try:
            dossier, url, stats = agent(app, phase, effort, journal, consigne_sup=consigne)
            note = noter(app, dossier, url)
        except Exception as e:
            stats, note = {"erreur": str(e)[:500]}, {"score": 0.0, "rapport": f"Erreur : {e}"}
        journal.write("\n\n# NOTE CACHÉE\n" + note["rapport"])
    res = {"app": app, "phase": phase, "score": note["score"], "rapport": note["rapport"],
           "duree_min": round((time.time() - t0) / 60, 1), **stats}
    (RESULTATS / f"{phase}-{app}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    with VERROU:
        print(f"{time.strftime('%H:%M')} {phase:8s} {app:14s} score {note['score']:.0%}  "
              f"({res['duree_min']} min, {stats.get('tours', '?')} tours, appels {stats.get('appels', {})})", flush=True)
    return res


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--phases", default="brut,methode,aide")
    p.add_argument("--apps", default=",".join(SCENARIOS))
    p.add_argument("--paralleles", type=int, default=2)
    p.add_argument("--effort", default="medium")
    p.add_argument("--aveugle", action="store_true")
    a = p.parse_args()
    global AVEUGLE, TRAVAIL, RESULTATS
    if a.aveugle:
        AVEUGLE, TRAVAIL, RESULTATS = True, BANC / ("travail-aveugle" + _SUFFIXE), BANC / ("resultats-aveugle" + _SUFFIXE)
    apps = a.apps.split(",")
    for phase in a.phases.split(","):
        with ThreadPoolExecutor(a.paralleles) as ex:
            res = list(ex.map(lambda app: traiter(app, phase, a.effort), apps))
        moy = sum(r["score"] for r in res) / len(res)
        print(f"=== {phase} : moyenne {moy:.0%} — " + ", ".join(f"{r['app']} {r['score']:.0%}" for r in res), flush=True)


if __name__ == "__main__":
    main()
