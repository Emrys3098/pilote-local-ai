import math
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from commun3d import mesurer, rendre, juger, Bilan  # noqa: E402


def noter(p):
    b = Bilan()
    pts = [(z, t) for z in (2, 15, 37, 60, 88, 111, 135, 148) for t in [k * math.pi / 12 for k in range(24)]]
    m = mesurer(p, "vase.stl", rayons=[[[120 * math.cos(t), 120 * math.sin(t), z], [-math.cos(t), -math.sin(t), 0]] for z, t in pts])
    if not m:
        return {"score": 0.0, "rapport": "vase.stl absent"}
    o, g = m["objets"][0], m["global"]
    b.ok(o["aretes_non_manifold"] == 0 and o["ilots"] == 1, f"solide étanche d'une pièce ({o['aretes_non_manifold']} arêtes ouvertes)", 2)
    b.ok(abs(g["min"][2]) < 0.05 and abs(g["max"][2] - 150) < 0.2, f"hauteur 150 sur z=0 ({g['max'][2]:.2f})")
    b.ok(o["triangles"] <= 300000, f"{o['triangles']} triangles ≤ 300 000")
    ecarts = []
    for (z, t), r in zip(pts, m["rayons"]):
        att = (35 + 8 * math.sin(2 * math.pi * z / 60)) * (1 + 0.06 * math.cos(8 * t + 2 * math.pi * z / 150))
        ecarts.append(abs((120 - r[0]) - att) if r else 99)
    bons = sum(e <= 0.4 for e in ecarts) / len(ecarts)
    b.part(bons, f"surface conforme à ±0,4 mm ({sum(e <= 0.4 for e in ecarts)}/{len(ecarts)} points, écart max {max(ecarts):.2f})", 8)
    b.ok(o["volume"] is not None and o["volume"] > 300000, f"solide plein (volume {o['volume'] or 0:.0f} mm³)")
    n, txt = juger(rendre(p, "vase.stl"), "un vase torsadé à 8 lobes en spirale, ventre ondulé")
    b.part(n, "jugement visuel", 2)
    return b.resultat("VISION : " + txt[-1200:])
