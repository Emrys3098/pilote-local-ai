import math
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from commun3d import mesurer, rendre, juger, Bilan  # noqa: E402


def noter(p):
    b = Bilan()
    m = mesurer(p, "boite.stl", rayons=[[[0, 0, 50], [0, 0, -1]], [[0, 0, 15], [1, 0, 0]], [[0, 0, 15], [0, 1, 0]],
                                        [[0, 0, 15], [-1, 0, 0]], [[0, 0, 15], [0, -1, 0]]])
    if not m:
        return {"score": 0.0, "rapport": "boite.stl absent"}
    o = m["objets"][0]; g = m["global"]
    b.ok(o["aretes_non_manifold"] == 0 and o["ilots"] == 1, f"boîte étanche d'une pièce ({o['aretes_non_manifold']} arêtes ouvertes, {o['ilots']} îlots)", 2)
    d = [g["max"][i] - g["min"][i] for i in range(3)]
    b.ok(all(abs(x - y) < 0.2 for x, y in zip(d, (60, 40, 30))), f"boîte 60×40×30 (mesuré {d[0]:.2f}×{d[1]:.2f}×{d[2]:.2f})", 2)
    b.ok(abs(g["min"][2]) < 0.05 and abs((g["min"][0] + g["max"][0]) / 2) < 0.1, "posée sur z=0, centrée")
    r = m["rayons"]
    b.ok(r[0] and abs(50 - r[0][0] - 2) < 0.1, f"ouverte en haut, fond de 2 mm (premier impact à z={50 - r[0][0] if r[0] else '∅'})", 2)
    inter = [x[0] if x else 0 for x in r[1:]]
    b.ok(all(abs(a - e) < 0.1 for a, e in zip(inter, (28, 18, 28, 18))), f"parois de 2 mm (demi-intérieurs {inter})", 2)
    c = mesurer(p, "couvercle.stl", rayons=[[[50, 0, 4.5], [-1, 0, 0]], [[0, 50, 4.5], [0, -1, 0]], [[0, 0, 20], [0, 0, -1]]])
    if not c:
        b.ok(False, "couvercle.stl absent", 6)
        return b.resultat()
    o, g = c["objets"][0], c["global"]
    b.ok(o["aretes_non_manifold"] == 0 and o["ilots"] == 1, "couvercle étanche d'une pièce", 2)
    d = [g["max"][i] - g["min"][i] for i in range(3)]
    b.ok(abs(d[0] - 60) < 0.2 and abs(d[1] - 40) < 0.2 and abs(d[2] - 7) < 0.2, f"couvercle 60×40×7 hors tout ({d[0]:.2f}×{d[1]:.2f}×{d[2]:.2f})")
    rx, ry, rz = c["rayons"]
    lx = 50 - rx[0] if rx else 0; ly = 50 - ry[0] if ry else 0
    b.ok(abs(lx - 27.8) < 0.05 and abs(ly - 17.8) < 0.05, f"lèvre extérieure 55,6 × 35,6 (jeu 0,2) — mesuré {2 * lx:.2f} × {2 * ly:.2f}", 4)
    ep = (rx[1] - rx[0]) if len(rx) > 1 else 0
    b.ok(abs(ep - 1.5) < 0.05, f"lèvre de 1,5 mm (mesuré {ep:.2f})", 2)
    b.ok(rz and abs(20 - rz[0] - 2) < 0.05, f"lèvre creuse : intérieur au niveau de la plaque (impact z={20 - rz[0] if rz else '∅'})")
    n, txt = juger(rendre(p, "boite.stl") + rendre(p, "couvercle.stl")[:2], "une boîte rectangulaire ouverte et son couvercle à lèvre")
    b.part(n, "jugement visuel", 2)
    return b.resultat("VISION : " + txt[-1200:])
