"""Banc « CAO » (05/12/2026) : pièces mécaniques À LA COTE en build123d, pour l'Elegoo Centauri Carbon 2 de l'admin.
Notation 100 % par mesures exactes du STEP (encombrement, volume, points matière/vide, rayons, dents) — sans vision.
   python3 banc.py --phases brut,methode [--taches equerre,plaque] [--paralleles 2]"""
import argparse
import subprocess
import sys
from pathlib import Path

ICI = Path(__file__).parent
sys.path.insert(0, str(ICI.parent / "commun"))
sys.path.insert(0, str(ICI))
from agent import campagne  # noqa: E402
from commun_cao import CAO, PY  # noqa: E402

SYSTEME = ("Tu es un ingénieur en conception mécanique qui travaille en autonomie : tu modélises des pièces à imprimer "
           "en 3D en écrivant du Python build123d, exécuté dans un bac à sable sans réseau. Réponds en français. "
           "Agis avec les outils plutôt que de décrire ce que tu ferais.")
TACHES = ["equerre", "entretoise", "reduction", "plaque", "boitier", "engrenage"]
OUTILS = [
    {"name": "cao_modeliser", "description": "Exécute ton script build123d complet (définit `piece` ou `pieces`), "
     "l'enregistre dans piece.py, produit les .step/.stl/.3mf dans le projet et rend les mesures (dimensions, volume, "
     "validité, étanchéité) + tes print().",
     "parameters": {"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"]}},
    {"name": "cao_apercu", "description": "Image 4 vues (perspective, face, côté, dessus) avec échelle de la pièce "
     "modélisée → fichier *_apercu.png du projet, à regarder avec voir_image.",
     "parameters": {"type": "object", "properties": {"piece": {"type": "string", "description": "morceau précis (facultatif)"}}}},
]


def _cao(fonction, projet, *args):
    r = subprocess.run([str(PY), "-c", "import sys, json; sys.path.insert(0, sys.argv[1]); import cao_server as s; "
                        "from pathlib import Path; a = json.loads(sys.argv[4]); "
                        "print(getattr(s, sys.argv[2])(Path(sys.argv[3]), *a))",
                        str(CAO), fonction, str(projet), __import__("json").dumps(list(args))],
                       capture_output=True, text=True, timeout=900)
    return (r.stdout + (r.stderr[-1500:] if r.returncode else "")).strip()


def outils(projet):
    def executer(nom, a):
        if nom == "cao_modeliser":
            code = a.get("code") or a.get("contenu") or ""
            if not code.strip():
                return "refusé : paramètre `code` vide."
            tmp = projet / "_code_soumis.py"
            tmp.write_text(code)
            try:
                return _cao("modeliser_dans", projet, "piece", code).replace(str(projet), "/projet")
            finally:
                tmp.unlink(missing_ok=True)
        if nom == "cao_apercu":
            return _cao("apercu_dans", projet, "piece", a.get("piece") or "").replace(str(projet) + "/", "")
        return None
    return OUTILS, executer


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--phases", default="brut,methode")
    p.add_argument("--taches", default=",".join(TACHES))
    p.add_argument("--paralleles", type=int, default=2)
    p.add_argument("--effort", default="high")
    p.add_argument("--tours", type=int, default=60)
    a = p.parse_args()
    for phase in a.phases.split(","):
        systeme = SYSTEME + ("\n\n" + (ICI / "methode_cao.md").read_text() if phase != "brut" else "")
        # le bac à sable de `executer` ne voit QUE le venv CAO (jamais les références ni les correcteurs du banc)
        campagne(ICI, systeme, phase, a.taches.split(","), a.effort, a.tours, outils,
                 extra_ro=[CAO / ".venv"], paralleles=a.paralleles)


if __name__ == "__main__":
    main()
