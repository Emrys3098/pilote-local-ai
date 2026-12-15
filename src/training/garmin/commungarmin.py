"""Outils Garmin pour le banc + correcteur commun (compilation, tests cachés, scénario GPS dans le simulateur).

Contrat des tâches : l'appli écrit dans la console (System.println) des lignes « ETAT cle=valeur cle=valeur … »
que le correcteur lit pendant un scénario rejoué dans le simulateur (trajet GPS, boutons)."""
import json
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path.home() / "scripts/atelier_code"))
import garmin  # noqa: E402

ICI = Path(__file__).parent


def _p(nom, desc, props, req=()):
    return {"name": nom, "description": desc,
            "parameters": {"type": "object", "properties": props, "required": list(req)}}


S = {"type": "string"}
OUTILS = [
    _p("garmin_nouveau_projet", "Crée le projet Connect IQ correct (manifest, jungle, ressources, App, Tests.mc) dans le "
       "dossier du projet (qui doit être vide) et le compile.", {"nom": S, "type_app": S, "appareils": S}, ["nom"]),
    _p("garmin_verifier", "Pièges connus + vraie compilation monkeyc. Erreurs avec fichier:ligne et conseils.", {"appareil": S}),
    _p("garmin_tests", "Lance les tests (:test) dans le simulateur.", {"appareil": S}),
    _p("garmin_simuler", "Compile et lance l'appli dans le simulateur : capture + vision + console.", {"appareil": S}),
    _p("garmin_action", "Agit dans le simulateur : action = bouton (cible enter/esc/up/down/menu…), maintenir, toucher "
       "(x,y), balayer (haut/bas/gauche/droite), gps (cible « lat,lon » fixe, « lat,lon;lat,lon;… » trajet avec "
       "secondes entre points, « simulation », « stop »), attendre (secondes), capture. Renvoie capture + vision + console.",
       {"action": S, "cible": S, "x": {"type": "integer"}, "y": {"type": "integer"}, "secondes": {"type": "number"},
        "question": S}, ["action"]),
    _p("garmin_appareils", "Montres installées (écran, tactile, boutons) et non téléchargées.", {"recherche": S}),
    _p("garmin_doc", "Doc Connect IQ hors-ligne (API, langage, exemples officiels).", {"recherche": S, "page": S}),
    _p("garmin_pieges", "Carnet de pièges Monkey C (erreurs déjà commises).", {"recherche": S}),
    _p("garmin_noter_piege", "Note une règle apprise (motif_code = regex détectée automatiquement ensuite).",
       {"titre": S, "mauvais": S, "correct": S, "motif_code": S, "motif_erreur": S}, ["titre", "mauvais", "correct"]),
]


def outils(projet):
    d = str(projet)

    def executer(nom, a):
        if nom == "garmin_nouveau_projet":
            return garmin.nouveau_projet(d, a.get("nom", "App"), a.get("type_app") or "watch-app", a.get("appareils", ""))
        if nom == "garmin_verifier":
            return garmin.verifier(d, a.get("appareil", ""))[0]
        if nom == "garmin_tests":
            return garmin.tests(d, a.get("appareil", ""))
        if nom == "garmin_simuler":
            return garmin.simuler(d, a.get("appareil", ""))
        if nom == "garmin_action":
            return garmin.action(a.get("action", ""), a.get("cible", ""), int(a.get("x", -1)), int(a.get("y", -1)),
                                 float(a.get("secondes", 1.0)), a.get("question", ""))
        if nom == "garmin_appareils":
            return garmin.appareils(a.get("recherche", ""))
        if nom == "garmin_doc":
            return garmin.doc(a.get("recherche", ""), a.get("page", ""))
        if nom == "garmin_pieges":
            return garmin.texte_pieges(a.get("recherche", ""))
        if nom == "garmin_noter_piege":
            return garmin.noter_piege(a.get("titre", ""), a.get("mauvais", ""), a.get("correct", ""),
                                      a.get("motif_code", ""), a.get("motif_erreur", ""))
        return None
    return OUTILS, executer


# ───────────────────────── correcteur ─────────────────────────

def etats(console: str) -> list[dict]:
    """Lignes « ETAT a=1 b=2.5 c=texte » → [{'a': 1.0, 'b': 2.5, 'c': 'texte'}, …]."""
    out = []
    for l in console.splitlines():
        m = re.search(r"\bETAT\b(.*)", l)
        if not m:
            continue
        d = {}
        for k, v in re.findall(r"(\w+)=(\S+)", m[1]):
            try:
                d[k] = float(v)
            except ValueError:
                d[k] = v
        out.append(d)
    return out


def _console_complete() -> str:
    f = garmin.SESSION / "console.log"
    return f.read_text(errors="replace") if f.exists() else ""


def noter(projet, appareils: list[str], tests_mc: str, scenario, poids=(0.3, 0.3, 0.3, 0.1),
          question_vision: str = "", type_app: str = "watch-app") -> dict:
    """Note un projet : compilation sur chaque appareil, tests cachés, scénario (fonction), vision finale."""
    rapport, notes = [], {}
    with tempfile.TemporaryDirectory(prefix="note-", dir=ICI) as tmp:
        copie = Path(tmp) / "app"
        shutil.copytree(projet, copie, ignore=shutil.ignore_patterns("bin", "captures", "__pycache__"))
        # 1. compilation
        ok = 0
        for dev in appareils:
            r = garmin.verifier(str(copie), dev)[1]
            ok += bool(r.get("ok"))
            rapport.append(f"compilation {dev} : {'OK' if r.get('ok') else 'ÉCHEC ' + json.dumps(r.get('erreurs', [])[:3], ensure_ascii=False)[:400]}")
        notes["compilation"] = ok / len(appareils)
        if not ok:
            return {"score": 0.0, "rapport": "\n".join(rapport) + "\nAucune compilation : note 0."}
        # 2. tests cachés (ne comptent que les fonctions testCache*)
        (copie / "source" / "ZTestsCaches.mc").write_text(tests_mc)
        sortie = garmin.tests(str(copie), appareils[0])
        res = dict(re.findall(r"^(testCache\w+)\s+(PASS|FAIL|ERROR)", sortie, re.M))
        total = len(re.findall(r"\(:test\)\s*function\s+testCache", tests_mc))
        notes["tests"] = sum(v == "PASS" for v in res.values()) / max(1, total)
        rapport.append(f"tests cachés : {sum(v == 'PASS' for v in res.values())}/{total} {res}" +
                       ("" if res else "\n" + sortie[:1500]))
        (copie / "source" / "ZTestsCaches.mc").unlink()
        # 3. scénario dans le simulateur
        if not garmin.sim_demarrer():
            garmin.gps("stop", 1)      # aucune relecture GPS en cours au lancement
        lancement = garmin.simuler(str(copie), appareils[0])
        if "▶️" not in lancement:
            notes["scenario"] = 0.0
            rapport.append("lancement simulateur impossible :\n" + lancement[-800:])
        else:
            try:
                s, txt = scenario(garmin, _console_complete)
            except Exception as e:  # noqa: BLE001
                s, txt = 0.0, f"scénario en erreur : {type(e).__name__}: {e}"
            notes["scenario"] = s
            rapport.append("scénario : " + txt)
            if "PLANTAGE" in _console_complete() or re.search(r"Unhandled Exception|Error: ", _console_complete()):
                notes["scenario"] *= 0.5
                rapport.append("plantage vu dans la console : scénario ×0.5\n" + _console_complete()[-600:])
        # 4. vision finale
        if question_vision and notes.get("scenario", 0) > 0:
            c = garmin.capture(None)
            v = garmin.voir(c["ecran"], question_vision + " Réponds par OUI ou NON en premier mot, puis justifie en une phrase.") \
                if c.get("ecran") else "NON"
            notes["vision"] = 1.0 if v.strip().upper().startswith("OUI") else 0.0
            rapport.append(f"vision : {v[:300]}")
        else:
            notes["vision"] = 0.0
    score = sum(p * notes.get(k, 0) for p, k in zip(poids, ("compilation", "tests", "scenario", "vision")))
    return {"score": score, "rapport": f"détail {json.dumps({k: round(v, 2) for k, v in notes.items()})}\n" + "\n".join(rapport)}


def proche(x, cible, tol):
    return isinstance(x, float) and abs(x - cible) <= tol
