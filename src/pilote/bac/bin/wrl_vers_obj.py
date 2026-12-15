#!/usr/bin/env python3
"""Convertit un modèle VRML de la bibliothèque 3D KiCad (« kicad StepUp wrl exported ») en OBJ + MTL, lisible par
Blender (bpy.ops.wm.obj_import), en MÈTRES, avec une matière par couleur.

Usage : wrl_vers_obj.py <entree.wrl> <sortie.obj>
Unités : dans ces fichiers, 1 unité VRML = 0,1 pouce = 2,54 mm → les coordonnées sont multipliées par 0,00254.
Repère KiCad : X/Y = plan de la carte, Z vers le haut (la prise est posée sur la carte) ; à l'import Blender, utiliser
forward_axis='Y', up_axis='Z' pour garder ce repère, puis orienter la prise selon la face qui la reçoit.
"""
import re
import sys
from pathlib import Path

ECHELLE = 0.00254


def convertir(src: Path, dst: Path) -> dict:
    texte = src.read_text(errors="replace")
    mats: dict[str, tuple] = {}
    blocs = texte.split("Shape {")[1:]
    sommets_total = 0
    lignes_obj = [f"# converti depuis {src.name} (bibliothèque 3D KiCad, CC-BY-SA 4.0)", f"mtllib {dst.with_suffix('.mtl').name}"]
    for i, b in enumerate(blocs):
        m = re.search(r"DEF\s+(\S+)\s+Material\s*\{([^}]*)\}", b)
        if m:
            c = re.search(r"diffuseColor\s+([\d.eE+-]+)\s+([\d.eE+-]+)\s+([\d.eE+-]+)", m.group(2))
            t = re.search(r"transparency\s+([\d.eE+-]+)", m.group(2))
            mats[m.group(1)] = (tuple(float(x) for x in c.groups()) if c else (0.6, 0.6, 0.6),
                                float(t.group(1)) if t else 0.0)
            nom_mat = m.group(1)
        else:
            u = re.search(r"material\s+USE\s+(\S+)", b)
            nom_mat = u.group(1).rstrip("}") if u else "defaut"
            mats.setdefault(nom_mat, ((0.6, 0.6, 0.6), 0.0))
        p = re.search(r"point\s*\[([^\]]*)\]", b)
        ci = re.search(r"coordIndex\s*\[([^\]]*)\]", b)
        if not p or not ci:
            continue
        nums = [float(x) for x in re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", p.group(1))]
        pts = [nums[k:k + 3] for k in range(0, len(nums) - 2, 3)]
        idx = [int(x) for x in re.findall(r"-?\d+", ci.group(1))]
        lignes_obj.append(f"o forme_{i:03d}")
        lignes_obj.append(f"usemtl {nom_mat}")
        for x, y, z in pts:
            lignes_obj.append(f"v {x * ECHELLE:.6f} {y * ECHELLE:.6f} {z * ECHELLE:.6f}")
        face = []
        for k in idx:
            if k < 0:
                if len(face) >= 3:
                    lignes_obj.append("f " + " ".join(str(sommets_total + j + 1) for j in face))
                face = []
            else:
                face.append(k)
        if len(face) >= 3:
            lignes_obj.append("f " + " ".join(str(sommets_total + j + 1) for j in face))
        sommets_total += len(pts)
    dst.write_text("\n".join(lignes_obj) + "\n")
    mtl = []
    for nom, ((r, g, bl), tr) in mats.items():
        mtl += [f"newmtl {nom}", f"Kd {r:.4f} {g:.4f} {bl:.4f}", f"d {1.0 - tr:.4f}", ""]
    dst.with_suffix(".mtl").write_text("\n".join(mtl))
    return {"formes": len(blocs), "sommets": sommets_total, "matieres": len(mats)}


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(1)
    r = convertir(Path(sys.argv[1]), Path(sys.argv[2]))
    print(f"{sys.argv[2]} : {r['formes']} formes, {r['sommets']} sommets, {r['matieres']} matières")
