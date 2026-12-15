"""Mesure de pièces STEP DANS le bac à sable (venv CAO) pour le correcteur du banc CAO — 05/12/2026.
Entrée /projet/_req.json : {"pieces": {nom: {"fichier": "x.step", "points": [[x,y,z],...],
                                              "anneaux": [{"r":..,"z":..,"n":720}]}}}
Sortie /projet/_mesure.json : par pièce dims, min, volume, valide, solides, rayons des cylindres,
dedans[] (bool par point), anneaux[] = {"fraction": part de matière, "transitions": changements}."""
import json
import math
import sys
import traceback

from build123d import GeomType, Vector, import_step

req = json.load(open(sys.argv[1]))
out = {}
for nom, q in req["pieces"].items():
    try:
        s = import_step("/projet/" + q["fichier"])
        bb = s.bounding_box()
        rayons = sorted({round(f.radius, 3) for f in s.faces().filter_by(GeomType.CYLINDER)})
        def dedans(x, y, z):
            return bool(s.is_inside(Vector(x, y, z), tolerance=1e-4))
        anneaux = []
        for a in q.get("anneaux", []):
            n = a.get("n", 720)
            v = [dedans(a["r"] * math.cos(2 * math.pi * i / n), a["r"] * math.sin(2 * math.pi * i / n), a["z"]) for i in range(n)]
            anneaux.append({"fraction": sum(v) / n, "transitions": sum(v[i] != v[i - 1] for i in range(n))})
        out[nom] = {"ok": True, "dims": [bb.size.X, bb.size.Y, bb.size.Z], "min": [bb.min.X, bb.min.Y, bb.min.Z],
                    "max": [bb.max.X, bb.max.Y, bb.max.Z], "volume": s.volume, "valide": bool(s.is_valid),
                    "solides": len(s.solids()), "rayons": rayons,
                    "dedans": [dedans(*p[:3]) for p in q.get("points", [])], "anneaux": anneaux}
    except Exception:  # noqa: BLE001
        out[nom] = {"ok": False, "erreur": traceback.format_exc()[-1500:]}
json.dump(out, open(sys.argv[2], "w"))
