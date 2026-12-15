"""Banc « applis Garmin » (GPS, cartes, navigation), testées dans le vrai simulateur Connect IQ hors-ligne.
   python3 banc.py --phases brut,methode [--taches compteur_trajet,carte_trace]
Phase brut = outils garmin_* seuls ; phase methode = + la méthode du skill Atelier Garmin.
Le simulateur est partagé : une seule tâche à la fois."""
import argparse
import sys
from pathlib import Path

ICI = Path(__file__).parent
sys.path.insert(0, str(ICI.parent / "commun"))
sys.path.insert(0, str(ICI))
from agent import campagne  # noqa: E402
from commungarmin import outils  # noqa: E402

SYSTEME = ("Tu es un développeur expert d'applications pour montres Garmin (Connect IQ, Monkey C) qui travaille en "
           "autonomie dans un dossier de projet, avec des outils pour écrire, compiler, tester et faire tourner ton appli "
           "dans le simulateur de montre. Réponds en français. Agis avec les outils plutôt que de décrire ce que tu ferais. "
           "Le dossier du projet est le dossier courant de tous les outils garmin_*.")
TACHES = ["appli_tactile", "compteur_trajet", "retour_depart", "zone_alerte", "navigation_points", "carte_trace"]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--phases", default="brut,methode")
    p.add_argument("--taches", default=",".join(TACHES))
    p.add_argument("--effort", default="high")
    p.add_argument("--tours", type=int, default=120)
    a = p.parse_args()
    for phase in a.phases.split(","):
        systeme = SYSTEME + ("\n\n" + (ICI / "methode_garmin.md").read_text() if phase != "brut" else "")
        if phase == "specialiste":
            # 02/12/2026 : méthode + pack du spécialiste Garmin (candidat s'il n'est pas encore servi). Le pack ne
            # contient AUCUNE solution du banc (sources pack=false) : pas de fuite dans la mesure.
            sys.path.insert(0, "/home/user/scripts/specialistes")
            import specialistes as S
            r = S.registre().get("garmin") or {}
            f = r.get("pack_candidat") or r.get("pack")
            texte = S.pack("garmin", f) if f else None
            if not texte:
                sys.exit("Pas encore de pack Garmin (fabriquer.py tout garmin) : phase specialiste impossible.")
            print(f"Phase specialiste avec {f} ({len(texte)} caractères)", flush=True)
            systeme += "\n\n" + texte
        campagne(ICI, systeme, phase, [t for t in a.taches.split(",") if (ICI / "taches" / t / "noter.py").exists()],
                 a.effort, a.tours, outils, paralleles=1)


if __name__ == "__main__":
    main()
