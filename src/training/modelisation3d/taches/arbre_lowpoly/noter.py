import math
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from commun3d import mesurer, rendre, juger, Bilan  # noqa: E402


def noter(p):
    b = Bilan()
    m = mesurer(p, "arbre.glb", rayons=[[[0, 0, 20], [0, 0, -1]]])
    if not m:
        return {"score": 0.0, "rapport": "arbre.glb absent"}
    g = m["global"]
    b.ok(80 <= g["triangles"] <= 600, f"{g['triangles']} triangles (80-600)", 2)
    h = g["max"][2] - g["min"][2]
    b.ok(4 <= h <= 6, f"hauteur {h:.2f} m (4-6)")
    cx, cy = (g["min"][0] + g["max"][0]) / 2, (g["min"][1] + g["max"][1]) / 2
    b.ok(abs(g["min"][2]) < 0.03 and abs(cx) < 0.4 and abs(cy) < 0.4, f"pied à l'origine (z min {g['min'][2]:.3f}, centre {cx:.2f},{cy:.2f})")
    mats = {x for o in m["objets"] for x in o["materiaux"]}
    b.ok({"Tronc", "Feuillage"} <= {x.split(".")[0] for x in mats}, f"matériaux Tronc et Feuillage ({sorted(mats)})", 2)
    b.ok(all(o["uv"] for o in m["objets"]), "UV sur chaque maillage")
    n, txt = juger(rendre(p, "arbre.glb"), "un arbre low-poly stylisé de jeu vidéo, tronc brun et houppier vert à plusieurs volumes facettés")
    b.part(n, "jugement visuel", 4)
    return b.resultat("VISION : " + txt[-1200:])
