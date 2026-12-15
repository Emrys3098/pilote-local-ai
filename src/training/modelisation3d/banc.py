"""Banc « modélisation 3D » (impression 3D + jeu vidéo), modèles construits par scripts Blender.
   python3 banc.py --phases brut,methode [--taches engrenage,vase_torsade] [--paralleles 2]"""
import argparse
import sys
from pathlib import Path

ICI = Path(__file__).parent
sys.path.insert(0, str(ICI.parent / "commun"))
sys.path.insert(0, str(ICI))
from agent import campagne  # noqa: E402
from commun3d import rendre, voir  # noqa: E402

SYSTEME = ("Tu es un modéliste 3D et ingénieur qui travaille en autonomie : tu modélises en écrivant des scripts "
           "Python pour Blender, exécutés sans interface dans un bac à sable sans réseau. Réponds en français. "
           "Agis avec les outils plutôt que de décrire ce que tu ferais.")
TACHES = ["engrenage", "boite_couvercle", "ecrou_m8", "support_telephone", "vase_torsade", "arbre_lowpoly",
          "personnage_anime", "coffre_anime"]
APERCU = {"name": "apercu", "description": "Rend 4 vues (face, côté, dessus, 3/4) d'un fichier .stl/.glb/.obj du "
          "projet et te les décrit (vision). Donne ta question précise (proportions, détail à vérifier…).",
          "parameters": {"type": "object", "properties": {"fichier": {"type": "string"}, "question": {"type": "string"}},
                         "required": ["fichier"]}}


def outils(projet):
    def executer(nom, a):
        if nom != "apercu":
            return None
        pngs = rendre(projet, a["fichier"].lstrip("/").removeprefix("projet/"))
        if not pngs:
            return "Rendu impossible (fichier absent ou illisible)."
        return voir(pngs, "Quatre vues (face, côté, dessus, 3/4) d'un modèle 3D. " + (a.get("question") or
                    "Décris précisément la forme, les proportions et les défauts visibles."))
    return [APERCU], executer


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--phases", default="brut,methode")
    p.add_argument("--taches", default=",".join(TACHES))
    p.add_argument("--paralleles", type=int, default=2)
    p.add_argument("--effort", default="high")
    p.add_argument("--tours", type=int, default=80)
    a = p.parse_args()
    for phase in a.phases.split(","):
        systeme = SYSTEME + ("\n\n" + (ICI / "methode_3d.md").read_text() if phase != "brut" else "")
        campagne(ICI, systeme, phase, a.taches.split(","), a.effort, a.tours, outils, extra_ro=[ICI], paralleles=a.paralleles)


if __name__ == "__main__":
    main()
