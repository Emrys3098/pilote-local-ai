"""Banc « création de jeux vidéo » 2D et 3D, testés dans un vrai navigateur.
   python3 banc.py --phases brut,methode [--taches plateforme_2d,course_3d] [--paralleles 2]"""
import argparse
import json
import sys
from pathlib import Path

ICI = Path(__file__).parent
sys.path.insert(0, str(ICI.parent / "commun"))
sys.path.insert(0, str(ICI))
from agent import campagne  # noqa: E402
from communjeu import EXTRA, jouer  # noqa: E402

SYSTEME = ("Tu es un développeur de jeux vidéo expert (gameplay, rendu Canvas 2D et three.js) qui travaille en "
           "autonomie dans un dossier de projet, avec des outils pour lire, écrire, exécuter et tester ton jeu dans un "
           "vrai navigateur. Réponds en français. Agis avec les outils plutôt que de décrire ce que tu ferais.")
TACHES = ["plateforme_2d", "shmup_2d", "course_3d", "labyrinthe_3d"]
JOUER = {"name": "jouer", "description": "Charge index.html dans Chromium et joue un scénario. actions = liste de "
         "{t:'touche',k,ms} (tenir une touche ms millisecondes), {t:'bas',k} / {t:'haut',k} (appuyer / relâcher), "
         "{t:'appui',k}, {t:'attendre',ms}, {t:'eval',js} (JavaScript dans la page ; sa valeur est rendue), "
         "{t:'capture',nom} (PNG dans _captures/, à regarder avec voir_image), {t:'fps',ms}. Noms de touches : "
         "'ArrowLeft', 'Space', 'Enter', 'KeyR'… Rend les valeurs et les erreurs de console.",
         "parameters": {"type": "object", "properties": {"actions": {"type": "array", "items": {"type": "object"}}},
                        "required": ["actions"]}}


def outils(projet):
    def executer(nom, a):
        if nom != "jouer":
            return None
        r = jouer(projet, a.get("actions") or [])
        return json.dumps(r, ensure_ascii=False)[:8000]
    return [JOUER], executer


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--phases", default="brut,methode")
    p.add_argument("--taches", default=",".join(TACHES))
    p.add_argument("--paralleles", type=int, default=2)
    p.add_argument("--effort", default="high")
    p.add_argument("--tours", type=int, default=100)
    a = p.parse_args()
    for phase in a.phases.split(","):
        systeme = SYSTEME + ("\n\n" + (ICI / "methode_jeux.md").read_text() if phase != "brut" else "")
        campagne(ICI, systeme, phase, a.taches.split(","), a.effort, a.tours, outils, extra_ro=EXTRA, paralleles=a.paralleles)


if __name__ == "__main__":
    main()
