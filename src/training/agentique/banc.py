"""Banc « codage agentique extrême » : 5 gros problèmes notés par tests cachés.
   python3 banc.py --phases brut,methode [--taches inflate,sat] [--paralleles 2]"""
import argparse
import sys
from pathlib import Path

ICI = Path(__file__).parent
sys.path.insert(0, str(ICI.parent / "commun"))
from agent import campagne  # noqa: E402

SYSTEME = ("Tu es un ingénieur logiciel expert qui travaille en autonomie dans un dossier de projet, avec des outils "
           "pour lire, écrire et exécuter (bac à sable sans réseau). Réponds en français. Agis avec les outils plutôt "
           "que de décrire ce que tu ferais.")
TACHES = ["inflate", "minisql", "regex", "sat", "http"]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--phases", default="brut,methode")
    p.add_argument("--taches", default=",".join(TACHES))
    p.add_argument("--paralleles", type=int, default=2)
    p.add_argument("--effort", default="high")
    p.add_argument("--tours", type=int, default=120)
    a = p.parse_args()
    for phase in a.phases.split(","):
        systeme = SYSTEME + ("\n\n" + (ICI / "methode_agentique.md").read_text() if phase != "brut" else "")
        campagne(ICI, systeme, phase, a.taches.split(","), a.effort, a.tours, paralleles=a.paralleles)


if __name__ == "__main__":
    main()
