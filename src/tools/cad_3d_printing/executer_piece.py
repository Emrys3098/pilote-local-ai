"""Exécuté DANS le bac à sable bwrap (sans réseau, seul /piece inscriptible) — 05/12/2026.
Lance /piece/piece.py (code build123d écrit par Qwen), qui doit définir `piece` (une pièce)
ou `pieces` (dict nom -> pièce, pour un assemblage imprimé en plusieurs morceaux).
Exporte STEP + STL (+ 3MF) et écrit /piece/mesures.json."""
import json
import runpy
import sys
import traceback

from build123d import Compound, Mesher, export_step, export_stl

sortie = {"ok": False}
try:
    ns = runpy.run_path("/piece/piece.py", run_name="__main__")
    pieces = ns.get("pieces")
    if pieces is None:
        if "piece" not in ns:
            raise NameError("Le code doit définir une variable `piece` (ou `pieces` = {nom: pièce}).")
        pieces = {"piece": ns["piece"]}
    mesures = {}
    for nom, p in pieces.items():
        if isinstance(p, (list, tuple)):
            p = Compound(children=list(p))
        bb = p.bounding_box()
        solides = p.solids()
        mesures[nom] = {
            "dimensions_mm": [round(bb.size.X, 3), round(bb.size.Y, 3), round(bb.size.Z, 3)],
            "min_mm": [round(bb.min.X, 3), round(bb.min.Y, 3), round(bb.min.Z, 3)],
            "volume_cm3": round(p.volume / 1000, 3),
            "surface_cm2": round(p.area / 100, 3),
            "solides": len(solides),
            "valide": bool(p.is_valid),
        }
        export_step(p, f"/piece/{nom}.step")
        export_stl(p, f"/piece/{nom}.stl", tolerance=0.01, angular_tolerance=0.1)
        try:
            m = Mesher()
            m.add_shape(p, linear_deflection=0.01, angular_deflection=0.1)
            m.write(f"/piece/{nom}.3mf")
        except Exception:  # noqa: BLE001 — le 3MF est un bonus
            pass
    sortie = {"ok": True, "pieces": mesures}
except Exception:  # noqa: BLE001
    tb = traceback.format_exc()
    sortie = {"ok": False, "erreur": tb[-4000:]}
json.dump(sortie, open("/piece/mesures.json", "w"), ensure_ascii=False, indent=1)
sys.exit(0 if sortie["ok"] else 1)
