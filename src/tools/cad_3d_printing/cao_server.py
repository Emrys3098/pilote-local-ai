#!/usr/bin/env python3
"""Serveur MCP « CAO (impression 3D) » — 05/12/2026.

Qwen modélise des pièces À LA COTE pour l'imprimante de l'admin, une Elegoo Centauri Carbon 2 (FDM, buse 0,4,
plateau 256×256×256 mm) :
  - cao_modeliser : code Python build123d (noyau OpenCascade, comme FreeCAD), exécuté en bac à sable bwrap
    (sans réseau, seul le dossier de la pièce inscriptible) → STEP + STL + 3MF + mesures exactes ;
  - cao_apercu : image 4 vues (sans Blender : jamais de Blender à côté de Qwen) ;
  - cao_decouper : découpe ElegooSlicer (profils officiels CC2 aplatis) → G-code, temps, grammes de filament ;
  - cao_importer_maillage : maillage venu d'ailleurs (image→3D de Création, STL téléchargé…) → réparé,
    mis à l'échelle en mm, posé sur le plateau ;
  - cao_pieces : liste des pièces.
Pièces dans ~/data/cao/pieces/<nom>/. Interrupteur : ~/.cao-coupe (présent = outil coupé).
"""
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from mcp.server.mcpserver import MCPServer

ICI = Path(__file__).resolve().parent
RACINE = Path.home() / "data" / "cao"
PIECES = Path(os.environ["CAO_RACINE"]) if os.environ.get("CAO_RACINE") else RACINE / "pieces"   # Pilote : <projet>/cao
PROFILS = RACINE / "profils_ecc2"
SLICER = Path.home() / "Applications" / "ElegooSlicer" / "squashfs-root" / "AppRun"
COUPE = Path.home() / ".cao-coupe"
PLATEAU = (256.0, 256.0, 256.0)
DENSITES = {"PLA": 1.24, "PETG": 1.27, "ABS": 1.04, "ASA": 1.07, "TPU": 1.21, "PA": 1.14, "PC": 1.20}
SOURCES_PERMISES = [Path.home() / "data", Path.home() / "ComfyUI" / "output", Path.home() / "workspace",
                    Path.home() / "Téléchargements", Path.home() / "Downloads"]

mcp = MCPServer("cao")


def _verifier_coupe():
    if COUPE.exists():
        raise RuntimeError("L'outil CAO est coupé par l'admin.")


def _dossier(nom: str, creer: bool = False) -> Path:
    nom = nom.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_\-]{0,63}", nom):
        raise ValueError("Nom de pièce invalide : lettres, chiffres, - et _ seulement (64 max), ex. « support-tel-v2 ».")
    d = PIECES / nom
    if creer:
        d.mkdir(parents=True, exist_ok=True)
    elif not d.is_dir():
        raise FileNotFoundError(f"Pièce « {nom} » inconnue. Voir cao_pieces.")
    return d


def _bwrap(dossier: Path, delai: int = 180):
    args = ["bwrap", "--die-with-parent", "--unshare-all", "--new-session",
            "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib", "/lib",
            "--symlink", "usr/lib64", "/lib64", "--symlink", "usr/sbin", "/sbin",
            "--ro-bind", "/etc", "/etc", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
            "--ro-bind", str(ICI), str(ICI),
            "--bind", str(dossier), "/piece", "--chdir", "/piece",
            "--setenv", "HOME", "/tmp", "--setenv", "LANG", "C.UTF-8", "--setenv", "MPLBACKEND", "Agg",
            str(ICI / ".venv" / "bin" / "python3"), "-I", str(ICI / "executer_piece.py")]
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=delai)
        return r.returncode, (r.stdout + r.stderr)[-6000:]
    except subprocess.TimeoutExpired:
        return -9, f"[délai de {delai} s dépassé : modèle trop lourd ou boucle infinie]"


def _controle_maillage(stl: Path) -> dict:
    import trimesh
    m = trimesh.load_mesh(stl, force="mesh")
    return {"etanche": bool(m.is_watertight), "triangles": int(len(m.faces)),
            "normales_coherentes": bool(m.is_winding_consistent)}


def _plateau(dim) -> str:
    x, y, z = sorted(dim[:2], reverse=True) + [dim[2]]
    if x <= PLATEAU[0] and y <= PLATEAU[1] and z <= PLATEAU[2]:
        return "tient sur le plateau (256×256×256)"
    return "NE TIENT PAS sur le plateau 256×256×256 : couper la pièce ou la réorienter"


@mcp.tool()
def cao_modeliser(nom: str, code: str, matiere: str = "PLA") -> str:
    """Modélise une pièce À LA COTE (mm) avec build123d (CAO Python, noyau OpenCascade comme FreeCAD).
    `code` = script Python complet (`from build123d import *`) qui définit `piece` (ou `pieces` = {nom: pièce}
    pour plusieurs morceaux). Unités : millimètres. Le script peut faire des print() de vérification.
    Produit <nom>.step (rouvrable dans FreeCAD), .stl et .3mf, et rend les mesures exactes : dimensions,
    volume, masse estimée, validité, étanchéité du maillage, passage sur le plateau de la Centauri Carbon 2.
    Rappels impression FDM (buse 0,4) : parois ≥ 1,2 mm, trous +0,2 à 0,3 mm de jeu, emboîtement 0,2-0,4 mm,
    surplombs ≤ 45° sans support, pièce posée à plat sur Z=0. Relancer avec le même nom remplace la pièce."""
    _verifier_coupe()
    return modeliser_dans(_dossier(nom, creer=True), nom, code, matiere)


def modeliser_dans(d: Path, nom: str, code: str, matiere: str = "PLA") -> str:
    """Cœur de cao_modeliser sur un dossier quelconque (réutilisé par le banc d'entraînement CAO)."""
    for f in d.glob("*"):
        if f.suffix in (".step", ".stl", ".3mf", ".png", ".gcode") or f.name == "mesures.json":
            f.unlink()
    (d / "piece.py").write_text(code)
    t0 = time.time()
    code_retour, sortie = _bwrap(d)
    duree = time.time() - t0
    try:
        res = json.loads((d / "mesures.json").read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return f"ÉCHEC ({duree:.0f} s) — sortie :\n{sortie}"
    if not res.get("ok"):
        return f"ÉCHEC du script ({duree:.0f} s) :\n{res.get('erreur', '')}\nSortie :\n{sortie[-2000:]}"
    dens = DENSITES.get(matiere.upper(), 1.24)
    lignes = [f"Pièce « {nom} » modélisée en {duree:.0f} s — fichiers dans {d}"]
    for p, m in res["pieces"].items():
        try:
            m.update(_controle_maillage(d / f"{p}.stl"))
        except Exception as e:  # noqa: BLE001
            m["etanche"] = f"contrôle impossible : {e}"
        m["masse_pleine_g"] = round(m["volume_cm3"] * dens, 1)
        dx, dy, dz = m["dimensions_mm"]
        alertes = []
        if not m["valide"]:
            alertes.append("solide INVALIDE (faces qui se croisent ?)")
        if m.get("etanche") is False:
            alertes.append("maillage NON étanche")
        if m["solides"] != 1:
            alertes.append(f"{m['solides']} solides séparés (voulu ?)")
        if abs(m["min_mm"][2]) > 0.01:
            alertes.append(f"bas de la pièce à Z={m['min_mm'][2]} (la poser à Z=0)")
        lignes.append(f"- {p} : {dx} × {dy} × {dz} mm ; volume {m['volume_cm3']} cm³ ; masse si 100 % pleine "
                      f"{m['masse_pleine_g']} g ({matiere}) ; {m['solides']} solide(s) ; {_plateau(m['dimensions_mm'])}"
                      + (" ; ⚠ " + " ; ".join(alertes) if alertes else " ; contrôles OK"))
    (d / "mesures.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    if sortie.strip():
        lignes.append("Sortie du script :\n" + sortie.strip()[-3000:])
    lignes.append("Ensuite : cao_apercu pour REGARDER la pièce, cao_decouper pour le temps et le filament.")
    return "\n".join(lignes)


@mcp.tool()
def cao_apercu(nom: str, piece: str = "") -> str:
    """Image PNG 4 vues (perspective, face, côté, dessus) avec les cotes d'encombrement, à regarder
    avec l'outil de lecture d'image. `piece` = morceau précis si la pièce en a plusieurs."""
    _verifier_coupe()
    return apercu_dans(_dossier(nom), nom, piece)


def apercu_dans(d: Path, nom: str, piece: str = "") -> str:
    stls = [d / f"{piece}.stl"] if piece else sorted(d.glob("*.stl"))
    if not stls or not stls[0].exists():
        return "Aucun STL : lancer d'abord cao_modeliser (ou cao_importer_maillage)."
    import trimesh
    from rendu import planche
    m = trimesh.util.concatenate([trimesh.load_mesh(s, force="mesh") for s in stls])
    dim = m.extents
    png = d / ((piece or nom) + "_apercu.png")
    planche(m, f"{nom} — {dim[0]:.2f} × {dim[1]:.2f} × {dim[2]:.2f} mm (X × Y × Z)", png)
    return f"Aperçu : {png} (4 vues, cotes d'encombrement {dim[0]:.2f} × {dim[1]:.2f} × {dim[2]:.2f} mm)."


def _profil(dossier: str, motif: str) -> Path:
    fichiers = sorted((PROFILS / dossier).glob("*.json"))
    choix = [f for f in fichiers if motif.lower() in f.stem.lower()]
    if not choix:
        raise ValueError(f"Aucun profil « {motif} ». Disponibles : " + " | ".join(f.stem for f in fichiers))
    return choix[0]


@mcp.tool()
def cao_decouper(nom: str, piece: str = "", qualite: str = "0.20mm Standard", filament: str = "Elegoo PLA @ECC2",
                 remplissage_pct: int = 15, supports: bool = False) -> str:
    """Découpe la pièce pour l'Elegoo Centauri Carbon 2 (profils officiels ElegooSlicer, buse 0,4) → G-code,
    temps d'impression, filament (g et m), nombre de couches. `qualite` : 0.12mm Fine | 0.16mm Optimal |
    0.20mm Standard | 0.20mm Strength | 0.24mm Draft | 0.28mm Extra Draft. `filament` : ex. « Elegoo PLA @ECC2 »,
    « Elegoo PETG PRO @ECC2 » (liste complète si le nom est faux). N'ENVOIE RIEN à l'imprimante."""
    _verifier_coupe()
    d = _dossier(nom)
    stl = d / f"{piece}.stl" if piece else next(iter(sorted(d.glob("*.stl"))), None)
    if not stl or not stl.exists():
        return "Aucun STL : lancer d'abord cao_modeliser."
    if not SLICER.exists():
        return "ElegooSlicer n'est pas installé (~/Applications/ElegooSlicer)."
    machine = _profil("machine", "Carbon 2 0.4")
    proc = json.loads(_profil("process", qualite).read_text())
    fil = _profil("filament", filament)
    proc["sparse_infill_density"] = f"{max(0, min(100, int(remplissage_pct)))}%"
    proc["enable_support"] = "1" if supports else "0"
    sortie_d = d / "decoupe"
    shutil.rmtree(sortie_d, ignore_errors=True)
    sortie_d.mkdir()
    proc_f = sortie_d / "process.json"
    proc_f.write_text(json.dumps(proc, ensure_ascii=False))
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", LIBGL_ALWAYS_SOFTWARE="1")
    t0 = time.time()
    try:
        r = subprocess.run([str(SLICER), "--slice", "0", "--load-settings", f"{machine};{proc_f}",
                            "--load-filaments", str(fil), "--arrange", "1", "--outputdir", str(sortie_d), str(stl)],
                           capture_output=True, text=True, timeout=900, env=env)
        journal = (r.stdout + r.stderr)[-2500:]
    except subprocess.TimeoutExpired:
        return "Découpe arrêtée : plus de 15 min."
    gcodes = list(sortie_d.glob("*.gcode"))
    if not gcodes:
        if "WebKitGTK" in journal:
            return ("ElegooSlicer ne démarre pas : il manque une bibliothèque système. L'admin doit lancer "
                    "« sudo dnf install webkit2gtk4.1 ».")
        return f"Découpe impossible (code {r.returncode}) :\n{journal}"
    g = gcodes[0]
    infos = {}
    with open(g, errors="replace") as fh:
        for ligne in fh:
            if ligne.startswith(";") and "=" in ligne:
                k, v = ligne[1:].split("=", 1)
                infos[k.strip()] = v.strip()
    def cherche(*motifs):
        for k, v in infos.items():
            if all(m in k for m in motifs):
                return v
        return "?"
    return (f"Découpe OK en {time.time() - t0:.0f} s — {g}\n"
            f"Qualité {qualite}, filament {fil.stem}, remplissage {proc['sparse_infill_density']}, "
            f"supports {'oui' if supports else 'non'}\n"
            f"Temps d'impression estimé : {cherche('estimated printing time')}\n"
            f"Filament : {cherche('filament used [g]')} g, {cherche('filament used [mm]')} mm\n"
            f"Couches : {cherche('total layer')}")


def _epaisseur(m, n=1500) -> dict:
    """Épaisseur locale de matière : depuis n points de la surface, rayon vers l'intérieur (−normale) jusqu'à la
    face opposée. Repère les parois/détails trop fins pour une buse de 0,4 (< 0,8 mm = 2 passages)."""
    import numpy as np
    pts, faces = m.sample(n, return_index=True)
    dirs = -m.face_normals[faces]
    orig = pts + dirs * 1e-3
    loc, idx_ray, _ = m.ray.intersects_location(orig, dirs, multiple_hits=False)
    if not len(idx_ray):
        return {}
    e = np.full(n, np.nan)
    e[idx_ray] = np.linalg.norm(loc - orig[idx_ray], axis=1)
    e = e[~np.isnan(e)]
    return {"min": float(e.min()), "p5": float(np.percentile(e, 5)), "sous_0_8": float((e < 0.8).mean())}


def _rapport_epaisseur(m) -> str:
    try:
        ep = _epaisseur(m)
    except Exception as e:  # noqa: BLE001
        return f"épaisseur : mesure impossible ({e})"
    if not ep:
        return "épaisseur : mesure impossible"
    t = f"épaisseur mini {ep['min']:.2f} mm, 5 % des points sous {ep['p5']:.2f} mm"
    if ep["sous_0_8"] > 0.01:
        t += (f" ; ⚠ {ep['sous_0_8']:.0%} de la surface fait moins de 0,8 mm (2 passages de buse 0,4) : "
              "détails fragiles ou perdus → agrandir la pièce ou épaissir")
    return t


def _vers_trimesh(mf):
    import trimesh
    out = mf.to_mesh()
    return trimesh.Trimesh(out.vert_properties[:, :3], out.tri_verts)


def _vers_manifold(m):
    import manifold3d
    import numpy as np
    return manifold3d.Manifold(manifold3d.Mesh(vert_properties=np.asarray(m.vertices, dtype=np.float32),
                                               tri_verts=np.asarray(m.faces, dtype=np.uint32)))


@mcp.tool()
def cao_importer_maillage(chemin: str, nom: str, taille_mm: float = 0, axe: str = "z", rotation: str = "",
                          couper_base_mm: float = 0, finesse: int = 400, max_triangles: int = 300000) -> str:
    """Importe un maillage SCULPTÉ venu d'ailleurs (.glb/.gltf/.obj/.stl/.ply : image→3D de Création, modèle
    téléchargé…) et corrige les défauts classiques des IA 3D pour l'impression : trous, faces inversées, géométrie
    ouverte (réparation, sinon remaillage étanche par voxels de 1/`finesse` de la taille, lissé), maillage trop
    dense (réduit à `max_triangles`), mauvaise orientation (`rotation` ex. « x90 », « y-90 z45 »), mauvaise échelle
    (l'axe `axe` mesurera `taille_mm`, 0 = garder), base non plane (`couper_base_mm` : coupe à plat les N premiers mm
    pour une assise nette sur le plateau). Centre en X/Y sur l'origine, pose à Z=0, mesure l'épaisseur minimale.
    Sources permises : ~/data, ~/ComfyUI/output, ~/workspace, Téléchargements. Pour les formes organiques ;
    les parties cotées (socle, logement d'aimant, emboîtement) se font avec cao_modeliser puis cao_fusionner."""
    _verifier_coupe()
    import numpy as np
    import trimesh
    src = Path(chemin).expanduser().resolve()
    if not any(src.is_relative_to(p) for p in SOURCES_PERMISES):
        return "Source refusée : le fichier doit être dans ~/data, ~/ComfyUI/output, ~/workspace ou Téléchargements."
    if not src.is_file():
        return f"Fichier introuvable : {src}"
    d = _dossier(nom, creer=True)
    m = trimesh.load(src, force="mesh")
    avant = {"etanche": bool(m.is_watertight), "triangles": int(len(m.faces))}
    for r in rotation.lower().split():
        ang = float(r[1:])
        axe_r = {"x": [1, 0, 0], "y": [0, 1, 0], "z": [0, 0, 1]}[r[0]]
        m.apply_transform(trimesh.transformations.rotation_matrix(np.radians(ang), axe_r))
    m.merge_vertices()
    m.update_faces(m.nondegenerate_faces())
    m.update_faces(m.unique_faces())
    m.remove_unreferenced_vertices()
    trimesh.repair.fix_normals(m)
    trimesh.repair.fill_holes(m)
    if not m.is_watertight:
        try:
            m2 = _vers_trimesh(_vers_manifold(m))
            if len(m2.faces):
                m = m2
        except Exception:  # noqa: BLE001
            pass
    remaille = False
    if not m.is_watertight:
        pas = float(m.extents.max()) / max(100, min(800, int(finesse)))
        vox = m.voxelized(pas).fill()
        m = vox.marching_cubes
        m.apply_transform(vox.transform)
        trimesh.smoothing.filter_taubin(m, iterations=10)
        trimesh.repair.fix_normals(m)
        remaille = True
    allege = ""
    if len(m.faces) > max_triangles:
        m2 = m.simplify_quadric_decimation(face_count=int(max_triangles))
        m2.merge_vertices()
        trimesh.repair.fix_normals(m2)
        if not m2.is_watertight:
            trimesh.repair.fill_holes(m2)
        if m2.is_watertight or not m.is_watertight:
            m = m2
        else:
            allege = f" (réduction à {max_triangles} triangles abandonnée : elle rouvrait le maillage)"
    if taille_mm and taille_mm > 0:
        k = "xyz".index(axe.lower()[0])
        m.apply_scale(taille_mm / m.extents[k])
    lo, hi = m.bounds
    m.apply_translation([-(lo[0] + hi[0]) / 2, -(lo[1] + hi[1]) / 2, -lo[2]])
    coupe = ""
    if couper_base_mm and couper_base_mm > 0 and m.is_watertight:
        h = float(m.extents[2])
        boite = trimesh.creation.box(extents=[1e4, 1e4, h * 2], transform=trimesh.transformations.translation_matrix(
            [0, 0, couper_base_mm + h]))
        m = _vers_trimesh(_vers_manifold(m) ^ _vers_manifold(boite))
        m.apply_translation([0, 0, -m.bounds[0][2]])
        aire = float(sum(m.area_faces[(m.face_normals[:, 2] < -0.999) & (m.triangles_center[:, 2] < 1e-3)]))
        coupe = f"\nBase coupée à plat ({couper_base_mm} mm retirés) : surface d'appui {aire:.0f} mm²"
    stl = d / f"{nom}.stl"
    m.export(stl)
    dim = [round(float(v), 2) for v in m.extents]
    vol = round(float(m.volume) / 1000, 2) if m.is_watertight else "?"
    return (f"Importé : {stl}\nAvant : {avant['triangles']} triangles, étanche={avant['etanche']} ; après : "
            f"{len(m.faces)} triangles, étanche={bool(m.is_watertight)}"
            + (f" (remaillé par voxels 1/{finesse} : détails plus fins lissés)" if remaille else "") + allege
            + f"\nDimensions : {dim[0]} × {dim[1]} × {dim[2]} mm ; volume {vol} cm³ ; {_plateau(dim)}"
            + coupe + "\n" + _rapport_epaisseur(m)
            + ("" if m.is_watertight else "\n⚠ Toujours NON étanche : régénérer le modèle."))


@mcp.tool()
def cao_fusionner(nom: str, elements: list[dict]) -> str:
    """Assemble une pièce HYBRIDE au centième : sculpture importée + parties cotées. `elements` = liste dans l'ordre,
    chaque élément {"piece": nom de pièce existante, "fichier": "x.stl" (facultatif, sinon son premier STL),
    "operation": "union" | "soustraire" | "intersection" (le premier élément est la base), "decalage": [x, y, z] mm,
    "rotation_z": degrés}. Ex. cavalier : base = tête sculptée importée posée sur Z=0, union avec le socle
    cylindrique de cao_modeliser, puis soustraire le logement d'aimant. Résultat étanche par construction
    (booléens exacts manifold3d) dans la pièce `nom`, avec mesures et épaisseur minimale."""
    _verifier_coupe()
    import numpy as np
    import trimesh
    if not elements:
        return "Aucun élément."
    d = _dossier(nom, creer=True)
    res = None
    journal = []
    for i, e in enumerate(elements):
        src = _dossier(e["piece"])
        f = src / e["fichier"] if e.get("fichier") else next(iter(sorted(src.glob("*.stl"))), None)
        if not f or not f.exists():
            return f"Élément {i + 1} : aucun STL dans la pièce « {e['piece']} »."
        m = trimesh.load_mesh(f, force="mesh")
        if not m.is_watertight:
            return f"Élément {i + 1} ({f.name}) NON étanche : le réparer d'abord (cao_importer_maillage)."
        if e.get("rotation_z"):
            m.apply_transform(trimesh.transformations.rotation_matrix(np.radians(float(e["rotation_z"])), [0, 0, 1]))
        if e.get("decalage"):
            m.apply_translation([float(v) for v in e["decalage"]])
        mf = _vers_manifold(m)
        op = (e.get("operation") or "union").lower()
        if res is None:
            res = mf
        elif op.startswith("sous"):
            res = res - mf
        elif op.startswith("inter"):
            res = res ^ mf
        else:
            res = res + mf
        journal.append(f"{i + 1}. {op if i else 'base'} {e['piece']}/{f.name}")
    m = _vers_trimesh(res)
    if not len(m.faces):
        return "Résultat vide (les éléments ne se touchent pas ou tout a été soustrait)."
    m.apply_translation([0, 0, -m.bounds[0][2]])
    stl = d / f"{nom}.stl"
    m.export(stl)
    dim = [round(float(v), 2) for v in m.extents]
    corps = len(m.split(only_watertight=False))
    return (f"Fusion : {stl}\n" + "\n".join(journal) +
            f"\nDimensions : {dim[0]} × {dim[1]} × {dim[2]} mm ; volume {m.volume / 1000:.2f} cm³ ; "
            f"étanche={bool(m.is_watertight)} ; {corps} corps" + (" ⚠ (morceaux séparés : éléments mal placés ?)" if corps > 1 else "")
            + f" ; {_plateau(dim)}\n" + _rapport_epaisseur(m))


@mcp.tool()
def cao_pieces() -> str:
    """Liste les pièces déjà modélisées ou importées, avec leurs fichiers et leurs dimensions."""
    if not PIECES.exists():
        return "Aucune pièce."
    lignes = []
    for d in sorted(PIECES.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if not d.is_dir():
            continue
        fichiers = sorted(f.name for f in d.iterdir() if f.is_file() and f.suffix in (".step", ".stl", ".3mf", ".png"))
        dims = ""
        try:
            res = json.loads((d / "mesures.json").read_text())
            dims = " ; ".join(f"{p} {m['dimensions_mm']}" for p, m in res.get("pieces", {}).items())
        except Exception:  # noqa: BLE001
            pass
        lignes.append(f"- {d.name} ({time.strftime('%d/%m %H:%M', time.localtime(d.stat().st_mtime))}) "
                      f"{dims} : {', '.join(fichiers)}")
    return "\n".join(lignes) or "Aucune pièce."


if __name__ == "__main__":
    mcp.run()
