"""Aides des correcteurs 3D : mesures et rendus Blender dans le bac à sable, jugement par la vision."""
import json
import re
import shutil
import sys
from pathlib import Path

ICI = Path(__file__).parent
sys.path.insert(0, str(ICI.parent / "commun"))
from agent import bac_a_sable, voir  # noqa: E402,F401


def mesurer(projet, fichier, **requete):
    projet = Path(projet)
    if not (projet / fichier).is_file():
        return None
    (projet / "_req.json").write_text(json.dumps({"fichier": f"/projet/{fichier}", **requete}))
    code, sortie = bac_a_sable(projet, f"blender -b --factory-startup --python {ICI}/mesure_blender.py -- "
                               "/projet/_req.json /projet/_mesure.json", 600, extra_ro=[ICI])
    try:
        return json.loads((projet / "_mesure.json").read_text())
    except (OSError, ValueError):
        raise RuntimeError("mesure impossible : " + sortie[-1500:])
    finally:
        for f in ("_req.json", "_mesure.json"):
            (projet / f).unlink(missing_ok=True)


def rendre(projet, fichier):
    projet = Path(projet)
    d = projet / "_rendus_note"
    shutil.rmtree(d, ignore_errors=True)
    bac_a_sable(projet, f"blender -b --factory-startup --python {ICI}/rendu_blender.py -- /projet/{fichier} "
                "/projet/_rendus_note", 600, extra_ro=[ICI])
    return sorted(d.glob("*.png"))


def juger(pngs, description):
    """Note de 0 à 10 par la vision : le modèle ressemble-t-il à ce qui est demandé ?"""
    if not pngs:
        return 0.0, "aucun rendu"
    rep = voir(pngs, "Voici 4 vues (face, côté, dessus, 3/4) d'un modèle 3D. On a demandé : " + description +
               "\nDécris ce que tu vois, puis juge honnêtement la ressemblance avec la demande et la qualité "
               "(forme reconnaissable, proportions, détails demandés présents). Termine par une ligne exacte "
               "« NOTE : x/10 ».")
    m = re.findall(r"NOTE\s*:\s*(\d+(?:[.,]\d+)?)\s*/\s*10", rep)
    return (min(10.0, float(m[-1].replace(",", "."))) / 10 if m else 0.0), rep


class Bilan:
    """Liste de contrôles pondérés → score et rapport."""
    def __init__(self):
        self.lignes, self.pts, self.tot = [], 0.0, 0.0

    def ok(self, cond, texte, poids=1.0):
        self.tot += poids
        self.pts += poids if cond else 0
        self.lignes.append(("✔ " if cond else "✘ ") + texte)
        return cond

    def part(self, frac, texte, poids=1.0):
        self.tot += poids
        self.pts += poids * frac
        self.lignes.append(f"{'✔' if frac >= .999 else '≈' if frac > 0 else '✘'} {texte} ({frac:.0%})")

    def resultat(self, extra=""):
        return {"score": self.pts / self.tot if self.tot else 0.0,
                "rapport": f"{self.pts:.1f}/{self.tot:.1f} points\n" + "\n".join(self.lignes) + ("\n" + extra if extra else "")}
