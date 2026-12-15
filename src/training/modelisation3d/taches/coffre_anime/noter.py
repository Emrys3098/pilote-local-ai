import math
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from commun3d import mesurer, rendre, juger, Bilan  # noqa: E402


def noter(p):
    b = Bilan()
    m = mesurer(p, "coffre.glb", objet_anime={"objet": "Couvercle", "action": "ouvrir", "images": [1, 8, 15, 22, 30]})
    if not m:
        return {"score": 0.0, "rapport": "coffre.glb absent"}
    g = m["global"]
    noms = {o["nom"].split(".")[0]: o for o in m["objets"]}
    b.ok("Caisse" in noms and "Couvercle" in noms, f"objets Caisse et Couvercle ({sorted(noms)})", 2)
    b.ok(g["triangles"] <= 3000 and abs(g["min"][2]) < 0.03, f"{g['triangles']} triangles, posé sur z={g['min'][2]:.3f}")
    larg = g["max"][0] - g["min"][0]
    b.ok(0.8 <= larg <= 1.25, f"largeur {larg:.2f} m")
    mats = {x for o in m["objets"] for x in o["materiaux"]}
    b.ok(len(mats) >= 3, f"{len(mats)} matériaux")
    s = (m.get("objet_anime") or {}).get("suivi", [])
    if "Caisse" in noms and s:
        c = noms["Caisse"]
        o0 = s[0]["pos"]
        b.ok(abs(o0[1] - c["max"][1]) < 0.04 and abs(o0[2] - c["max"][2]) < 0.04 and abs(o0[0]) < 0.04,
             f"origine du couvercle sur la charnière ({o0} ; caisse y max {c['max'][1]:.3f}, z max {c['max'][2]:.3f})", 3)
        fixe = all(max(abs(a - b_) for a, b_ in zip(x["pos"], o0)) < 0.005 for x in s)
        b.ok(fixe, "l'origine ne bouge pas pendant l'ouverture", 2)
        rx = [x["rot_deg"][0] for x in s]
        amp = abs(rx[-1] - rx[0])
        b.ok(abs(amp - 110) < 3, f"rotation X de 110° (de {rx[0]}° à {rx[-1]}°)", 3)
        mono = all((rx[i + 1] - rx[i]) * (rx[-1] - rx[0]) >= 0 for i in range(len(rx) - 1))
        b.ok(mono, "ouverture progressive", 1)
        # l'avant se soulève : rotation négative autour de X pour une charnière à l'arrière, face avant vers -Y
        b.ok(rx[-1] - rx[0] < 0, f"sens : l'avant se soulève (rotation {rx[-1] - rx[0]:+.0f}° autour de X)", 2)
    else:
        b.ok(False, f"animation « ouvrir » du couvercle introuvable ({[a['nom'] for a in m['actions']]})", 11)
    n, txt = juger(rendre(p, "coffre.glb"), "un coffre au trésor en bois low-poly avec ferrures métalliques et un couvercle bombé")
    b.part(n, "jugement visuel", 3)
    return b.resultat("VISION : " + txt[-1200:])
