import math
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from commun3d import mesurer, rendre, juger, Bilan  # noqa: E402


def noter(p):
    b = Bilan()
    zs = [0.4 + i * 0.025 for i in range(int(5.7 / 0.025))]
    angles = [0, 90, 180, 270]
    rayons = [[[0, 0, z], [math.cos(math.radians(a)), math.sin(math.radians(a)), 0]] for a in angles for z in zs]
    m = mesurer(p, "ecrou.stl", rayons=rayons)
    if not m:
        return {"score": 0.0, "rapport": "ecrou.stl absent"}
    o, g = m["objets"][0], m["global"]
    b.ok(o["aretes_non_manifold"] == 0 and o["ilots"] == 1, f"étanche d'une pièce ({o['aretes_non_manifold']} arêtes ouvertes)", 2)
    d = [g["max"][i] - g["min"][i] for i in range(3)]
    b.ok(abs(d[0] - 13) < 0.1 and abs(d[1] - 15.011) < 0.15, f"hexagone 13 sur plats (X {d[0]:.2f}, Y {d[1]:.2f} attendu 15,01)", 2)
    b.ok(abs(d[2] - 6.5) < 0.1 and abs(g["min"][2]) < 0.05, f"épaisseur 6,5 sur z=0 ({d[2]:.2f})")
    prof = {a: [r[0] if r else 9 for r in m["rayons"][i * len(zs):(i + 1) * len(zs)]] for i, a in enumerate(angles)}
    tous = [x for v in prof.values() for x in v if x < 9]
    if not tous:
        b.ok(False, "aucun filet mesuré (trou absent ?)", 8)
        return b.resultat()
    b.ok(abs(min(tous) - 3.3235) < 0.15, f"sommets du filet r=3,32 (mesuré {min(tous):.3f})", 2)
    b.ok(abs(max(tous) - 4.0) < 0.2, f"fond du filet r≈4,0 (mesuré {max(tous):.3f})", 2)
    # période : autocorrélation du profil à 0°
    v = prof[0]; mu = sum(v) / len(v); c = [x - mu for x in v]
    def corr(k):
        return sum(c[i] * c[i + k] for i in range(len(c) - k)) / max(1e-9, sum(x * x for x in c))
    ks = range(20, 80)
    kbest = max(ks, key=corr)
    per = kbest * 0.025
    b.ok(abs(per - 1.25) < 0.08 and corr(kbest) > 0.5, f"pas de 1,25 mm (période mesurée {per:.3f}, corrélation {corr(kbest):.2f})", 3)
    # sens : à +90°, le profil est décalé de +p/4 en z (pas à droite)
    w = prof[90]; c2 = [x - mu for x in w]
    def decal(k):
        return sum(c[i] * c2[i + k] for i in range(len(c) - k))
    kd = max(range(0, 50), key=decal) * 0.025
    b.ok(abs(kd - 0.3125) < 0.09 or abs(kd - 0.3125 - 1.25) < 0.09, f"filet à droite (décalage à +90° : {kd:.3f} mm, attendu 0,31)", 3)
    n, txt = juger(rendre(p, "ecrou.stl"), "un écrou hexagonal M8 avec un filetage intérieur hélicoïdal visible")
    b.part(n, "jugement visuel", 1)
    return b.resultat("VISION : " + txt[-1200:])
