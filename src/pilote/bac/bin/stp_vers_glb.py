#!/home/user/workspace/outils_cao/.venv/bin/python
"""Convertit un ou plusieurs fichiers STEP (CAO, ex. bibliothèque 3D KiCad) en GLB avec leurs couleurs, lisibles par
Blender (bpy.ops.import_scene.gltf). OpenCascade (paquet cadquery-ocp) dans ~/workspace/outils_cao/.venv.

Usage : stp_vers_glb.py <fichier.step | dossier> <dossier_sortie> [--finesse 0.05]
  --finesse : écart maximal de maillage en mm (défaut 0,05 mm : fin, adapté aux gros plans d'une prise).
Unités : le GLB est en MÈTRES (les STEP KiCad sont en mm) ; repère glTF (Y vers le haut) — Blender remet Z en haut.
"""
import sys
from pathlib import Path

from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.IFSelect import IFSelect_RetDone
from OCP.Message import Message_ProgressRange
from OCP.RWGltf import RWGltf_CafWriter
from OCP.RWMesh import RWMesh_CoordinateSystem
from OCP.STEPCAFControl import STEPCAFControl_Reader
from OCP.OCP.collections import IndexedDataMap_TCollection_AsciiString_TCollection_AsciiString as _Infos
from OCP.TCollection import TCollection_AsciiString, TCollection_ExtendedString
from OCP.OCP.collections import Sequence_TDF_Label as TDF_LabelSequence
from OCP.TDocStd import TDocStd_Document
from OCP.XCAFDoc import XCAFDoc_DocumentTool


def convertir(src: Path, dst: Path, finesse_mm: float = 0.05) -> str:
    doc = TDocStd_Document(TCollection_ExtendedString("doc"))
    lecteur = STEPCAFControl_Reader()
    lecteur.SetColorMode(True)
    lecteur.SetNameMode(True)
    if lecteur.ReadFile(str(src)) != IFSelect_RetDone:
        return "lecture impossible"
    lecteur.Transfer(doc)
    outil = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    libres = TDF_LabelSequence()
    outil.GetFreeShapes(libres)
    for i in range(1, libres.Length() + 1):
        forme = outil.GetShape_s(libres.Value(i))
        BRepMesh_IncrementalMesh(forme, finesse_mm, False, 0.3, True)
    ecrivain = RWGltf_CafWriter(TCollection_AsciiString(str(dst)), True)   # True = .glb binaire
    cs = ecrivain.ChangeCoordinateSystemConverter()
    cs.SetInputLengthUnit(0.001)                                           # mm → m
    cs.SetInputCoordinateSystem(RWMesh_CoordinateSystem.RWMesh_CoordinateSystem_Zup)
    ok = ecrivain.Perform(doc, _Infos(), Message_ProgressRange())
    return "ok" if ok else "écriture impossible"


if __name__ == "__main__":
    a = [x for x in sys.argv[1:] if not x.startswith("--")]
    finesse = 0.05
    if "--finesse" in sys.argv:
        finesse = float(sys.argv[sys.argv.index("--finesse") + 1])
        a = [x for x in a if x != str(finesse) and x != sys.argv[sys.argv.index("--finesse") + 1]]
    if len(a) != 2:
        print(__doc__)
        sys.exit(1)
    src, sortie = Path(a[0]), Path(a[1])
    sortie.mkdir(parents=True, exist_ok=True)
    fichiers = sorted(src.rglob("*.step")) + sorted(src.rglob("*.stp")) if src.is_dir() else [src]
    n_ok = 0
    for f in fichiers:
        dst = sortie / (f.stem + ".glb")
        if dst.exists() and dst.stat().st_mtime > f.stat().st_mtime:
            n_ok += 1
            continue
        try:
            r = convertir(f, dst, finesse)
        except Exception as e:  # noqa: BLE001 — un fichier raté ne bloque pas les autres
            r = f"erreur {type(e).__name__} : {e}"
        if r == "ok":
            n_ok += 1
        else:
            print(f"✗ {f.name} : {r}")
    print(f"{n_ok}/{len(fichiers)} convertis dans {sortie}")
