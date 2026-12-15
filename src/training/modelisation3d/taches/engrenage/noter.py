import math
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from commun3d import mesurer, rendre, juger, Bilan  # noqa: E402


def noter(p):
    b = Bilan()
    m = mesurer(p, "engrenage.stl", rayons=[[[60 * math.cos(a), 60 * math.sin(a), 4], [-math.cos(a), -math.sin(a), 0]]
                                            for a in [i * math.pi / 360 for i in range(720)]] +
                                           [[[0, 0, 4], [math.cos(a), math.sin(a), 0]] for a in [i * math.pi / 8 for i in range(16)]])
    if not m:
        return {"score": 0.0, "rapport": "engrenage.stl absent"}
    o = m["objets"][0]; g = m["global"]
    b.ok(o["aretes_non_manifold"] == 0, f"étanche ({o['aretes_non_manifold']} arêtes ouvertes)", 2)
    b.ok(len(m["objets"]) == 1 and o["ilots"] == 1, f"une seule pièce ({o['ilots']} îlots)")
    b.ok(abs(g["min"][2]) < 0.05 and abs(g["max"][2] - 8) < 0.1, f"épaisseur 8 mm sur z=0 (z {g['min'][2]:.2f}→{g['max'][2]:.2f})")
    rext = [60 - r[0] for r in m["rayons"][:720] if r]
    b.ok(len(rext) == 720 and abs(max(rext) - 26) < 0.15, f"rayon de tête 26 mm (mesuré {max(rext, default=0):.2f})", 2)
    b.ok(rext and abs(min(rext) - 21.5) < 0.3, f"rayon de pied 21,5 mm (mesuré {min(rext, default=0):.2f})", 2)
    if rext:
        seuil = (max(rext) + min(rext)) / 2
        haut = [r > seuil for r in rext]
        dents = sum(1 for i in range(len(haut)) if haut[i] and not haut[i - 1])
        b.ok(dents == 24, f"24 dents (comptées {dents})", 3)
        # largeur de dent au cercle primitif (r=24) : arc = π·m/2 = 3,14 mm → 7,5° ; on mesure la part angulaire > 24
        part = sum(1 for r in rext if r > 24) / len(rext)
        b.ok(abs(part - 0.5) < 0.06, f"dent ≈ creux au primitif (part pleine {part:.0%}, attendu ≈50 %)", 2)
        # développante : le flanc s'élargit vers le pied → part pleine à r=22,5 > part à r=25
        p1 = sum(1 for r in rext if r > 22.5) / len(rext); p2 = sum(1 for r in rext if r > 25) / len(rext)
        b.ok(p1 - p2 > 0.25, f"flancs en développante (plein {p1:.0%} à r=22,5 contre {p2:.0%} à r=25)", 2)
    alesage = [r[0] for r in m["rayons"][720:] if r]
    b.ok(len(alesage) == 16 and all(abs(a - 4) < 0.12 for a in alesage), f"alésage Ø8 (rayons {sorted(alesage)[:1]}…{sorted(alesage)[-1:]})", 2)
    n, txt = juger(rendre(p, "engrenage.stl"), "un engrenage droit de 24 dents en développante avec un alésage central")
    b.part(n, "jugement visuel", 2)
    return b.resultat("VISION : " + txt[-1500:])
