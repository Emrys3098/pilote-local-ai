import math
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from commun3d import mesurer, rendre, juger, Bilan  # noqa: E402


OS = ["hanches", "colonne", "tete", "bras.L", "bras.R", "avantbras.L", "avantbras.R", "cuisse.L", "cuisse.R", "tibia.L", "tibia.R"]
PARENTS = {"colonne": "hanches", "tete": "colonne", "bras.L": "colonne", "bras.R": "colonne", "avantbras.L": "bras.L",
           "avantbras.R": "bras.R", "cuisse.L": "hanches", "cuisse.R": "hanches", "tibia.L": "cuisse.L", "tibia.R": "cuisse.R"}


def noter(p):
    b = Bilan()
    imgs = list(range(1, 26))
    m = mesurer(p, "personnage.glb", pose={"action": "marche", "images": imgs, "os": OS})
    if not m:
        return {"score": 0.0, "rapport": "personnage.glb absent"}
    g = m["global"]
    b.ok(g["triangles"] <= 4000, f"{g['triangles']} triangles ≤ 4000")
    h = g["max"][2] - g["min"][2]
    b.ok(1.6 <= h <= 1.9 and abs(g["min"][2]) < 0.03, f"taille {h:.2f} m, pieds à z={g['min'][2]:.3f}")
    arm = m["armatures"][0] if m["armatures"] else {"os": [], "parents": {}}
    b.ok(sorted(arm["os"]) == sorted(OS), f"os exacts ({sorted(set(OS) ^ set(arm['os']))} en écart)", 3)
    b.ok(all(arm["parents"].get(k) == v for k, v in PARENTS.items()), "hiérarchie exacte", 2)
    sans = sum(o["sommets_sans_poids"] for o in m["objets"])
    b.ok(sans == 0 and all(o["groupes_sommets"] for o in m["objets"]), f"maillage entièrement pondéré ({sans} sommets sans poids)", 2)
    pose = m.get("pose") or {}
    ang = pose.get("angles", {})
    b.ok(pose.get("action") is not None, f"animation « marche » ({[a['nom'] for a in m['actions']]})", 2)
    if ang.get("cuisse.L") and ang.get("cuisse.R"):
        L, R = ang["cuisse.L"], ang["cuisse.R"]
        b.ok(max(L) >= 20 and max(R) >= 20, f"balancement des cuisses ≥ 20° (max {max(L):.0f}° / {max(R):.0f}°)", 2)
        boucle = all(abs(v[0] - v[-1]) < 1.5 for v in ang.values() if v)
        b.ok(boucle, "boucle parfaite (image 25 = image 1)", 2)
        # opposition : à l'image où la gauche est au plus loin, la droite doit être loin aussi mais de l'autre côté →
        # on vérifie que les maxima ne tombent pas à la même image (décalage ≈ demi-cycle)
        vL, vR = pose["vecteurs"]["cuisse.L"], pose["vecteurs"]["cuisse.R"]
        k = max(range(3), key=lambda i: max(v[i] for v in vL) - min(v[i] for v in vL))   # axe du balancement
        sL, sR = [v[k] for v in vL], [v[k] for v in vR]
        mL, mR = sum(sL) / len(sL), sum(sR) / len(sR)
        num = sum((x - mL) * (y - mR) for x, y in zip(sL, sR))
        den = math.sqrt(sum((x - mL) ** 2 for x in sL) * sum((y - mR) ** 2 for y in sR)) or 1
        b.ok(num / den < -0.6, f"cuisses en opposition (corrélation {num / den:+.2f}, attendu proche de -1)", 2)
        b.ok((max(sL) - min(sL)) / 2 >= 20, f"amplitude signée de la cuisse gauche ±{(max(sL) - min(sL)) / 2:.0f}°")
        b.ok(max(ang.get("tibia.L", [0])) >= 10, f"genoux qui plient (tibia.L max {max(ang.get('tibia.L', [0])):.0f}°)")
        b.ok(max(ang.get("bras.L", [0])) >= 8, f"bras qui balancent (bras.L max {max(ang.get('bras.L', [0])):.0f}°)")
    else:
        b.ok(False, "angles des cuisses illisibles", 9)
    n, txt = juger(rendre(p, "personnage.glb"), "un personnage humanoïde low-poly de jeu vidéo, debout, bras, jambes et tête reconnaissables")
    b.part(n, "jugement visuel", 3)
    return b.resultat("VISION : " + txt[-1200:])
