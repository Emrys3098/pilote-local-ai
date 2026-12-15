"""Aide des correcteurs de jeux : chaque test = une page neuve + une suite d'actions ; la DERNIÈRE action est un
eval qui renvoie [réussi, détail]."""
import sys
from pathlib import Path

ICI = Path(__file__).parent
sys.path.insert(0, str(ICI))
sys.path.insert(0, str(ICI.parent / "modelisation3d"))
from communjeu import jouer, voir  # noqa: E402
from commun3d import Bilan  # noqa: E402

DEMARRER = [{"t": "appui", "k": "Enter"}, {"t": "attendre", "ms": 200}]


def ev(js):
    return {"t": "eval", "js": js}


def noter_jeu(projet, tests, description, poids_vision=4, fps_min=50):
    b = Bilan()
    if not (Path(projet) / "index.html").is_file():
        return {"score": 0.0, "rapport": "index.html absent"}
    erreurs = set()
    for nom, actions, poids in tests:
        r = jouer(projet, actions)
        erreurs.update(r["erreurs"])
        der = r["resultats"][-1] if r["resultats"] else {}
        v = der.get("v")
        if isinstance(v, list) and len(v) == 2:
            b.ok(bool(v[0]), f"{nom} — {v[1]}", poids)
        else:
            b.ok(False, f"{nom} — test non exécutable ({der.get('erreur') or (r['erreurs'][:1] or ['?'])[0]})", poids)
    r = jouer(projet, DEMARRER + [{"t": "attendre", "ms": 1500}, {"t": "fps", "ms": 2000},
                                  {"t": "capture", "nom": "note1.png"}, {"t": "touche", "k": "ArrowRight", "ms": 1200},
                                  {"t": "capture", "nom": "note2.png"}])
    erreurs.update(r["erreurs"])
    fps = next((x.get("v") for x in r["resultats"] if x["t"] == "fps"), 0) or 0
    b.ok(fps >= fps_min, f"fluidité {fps:.0f} images/s (≥ {fps_min})", 2)
    b.ok(not erreurs, f"aucune erreur de console ({sorted(erreurs)[:3]})", 2)
    pngs = [Path(projet) / "_captures" / n for n in ("note1.png", "note2.png")]
    pngs = [p for p in pngs if p.is_file()]
    txt = voir(pngs, "Deux captures d'un jeu vidéo en cours de partie. Demande : " + description + "\nDécris ce que tu "
               "vois, puis juge honnêtement la qualité visuelle et la lisibilité (décor, personnages, interface, "
               "finition) et l'adéquation à la demande. Termine par une ligne exacte « NOTE : x/10 ».") if pngs else ""
    import re
    m = re.findall(r"NOTE\s*:\s*(\d+(?:[.,]\d+)?)\s*/\s*10", txt)
    b.part(min(10.0, float(m[-1].replace(",", "."))) / 10 if m else 0.0, "jugement visuel", poids_vision)
    return b.resultat("VISION : " + txt[-1200:])
