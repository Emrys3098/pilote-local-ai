import math
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from commun3d import mesurer, rendre, juger, Bilan  # noqa: E402


def noter(p):
    b = Bilan()
    m0 = mesurer(p, "support.stl")
    if not m0:
        return {"score": 0.0, "rapport": "support.stl absent"}
    o, g = m0["objets"][0], m0["global"]
    b.ok(o["aretes_non_manifold"] == 0 and o["ilots"] == 1, f"étanche d'une pièce ({o['aretes_non_manifold']} arêtes ouvertes, {o['ilots']} îlots)", 2)
    d = [g["max"][i] - g["min"][i] for i in range(3)]
    b.ok(abs(d[0] - 80) < 0.3 and abs(g["min"][1]) < 0.3 and abs(g["max"][1] - 70) < 0.5, f"semelle 80×70 (X {d[0]:.1f}, Y {g['min'][1]:.1f}→{g['max'][1]:.1f})", 2)
    b.ok(abs(g["min"][2]) < 0.05 and abs(g["max"][2] - 100) < 0.5, f"posé sur z=0, haut à 100 (z max {g['max'][2]:.1f})")
    # dossier : face avant (vers -Y) mesurée par rayons horizontaux venant de -Y à x=20 (hors passe-câble)
    zs = [30, 50, 70, 90]
    m = mesurer(p, "support.stl", rayons=[[[20, -50, z], [0, 1, 0]] for z in zs] + [[[20, -50, 10], [0, 1, 0]],
                [[0, 30, 50], [0, 0, -1]]] + [[[0, -50, 3], [0, 1, 0]]])
    r = m["rayons"]
    ys = [(-50 + x[0]) if x else None for x in r[:4]]
    if all(y is not None for y in ys):
        # pente : dz/dy
        a = math.degrees(math.atan2(zs[-1] - zs[0], ys[-1] - ys[0]))
        b.ok(abs(a - 65) < 2, f"dossier à 65° (mesuré {a:.1f}°)", 3)
    else:
        b.ok(False, "dossier introuvable par les rayons horizontaux", 3)
    imp = [(-50 + x) for x in r[4]]
    # à z=10 : butée (2 impacts) puis fente vide puis dossier
    if len(imp) >= 3:
        fente = imp[2] - imp[1]
        b.ok(abs(imp[1] - imp[0] - 4) < 0.3, f"butée de 4 mm (mesuré {imp[1] - imp[0]:.2f})")
        b.ok(abs(fente - 12) < 0.4, f"fente de 12 mm à z=10 (mesuré {fente:.2f})", 3)
    else:
        b.ok(False, f"butée/fente introuvables à z=10 (impacts {imp[:4]})", 4)
    # passe-câble : un rayon vertical en x=0 au milieu de la fente traverse la semelle sans rien toucher
    if len(imp) >= 3:
        yf = (imp[1] + imp[2]) / 2
        m2 = mesurer(p, "support.stl", rayons=[[[0, yf, 50], [0, 0, -1]], [[3, yf, 50], [0, 0, -1]], [[6, yf, 50], [0, 0, -1]]])
        r2 = m2["rayons"]
        b.ok(not r2[0] and not r2[1] and r2[2], f"passe-câble Ø10 traversant (impacts x=0:{r2[0][:2]}, x=3:{r2[1][:2]}, x=6:{r2[2][:2]})", 2)
    n, txt = juger(rendre(p, "support.stl"), "un support de téléphone de bureau : semelle, dossier incliné, butée avant formant une fente, trou passe-câble")
    b.part(n, "jugement visuel", 2)
    return b.resultat("VISION : " + txt[-1200:])
