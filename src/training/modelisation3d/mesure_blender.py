"""Mesures objectives d'un modèle 3D, lancées DANS Blender :
   blender -b --factory-startup --python mesure_blender.py -- requete.json sortie.json
requete = {"fichier": "x.stl|x.glb|x.obj", "rayons": [[[ox,oy,oz],[dx,dy,dz]], …], "pose": {"action": nom, "images": [..],
           "os": [noms]}}
Unités : celles du fichier (STL = mm attendus ; GLB = mètres)."""
import json
import math
import sys

import bmesh
import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree

args = sys.argv[sys.argv.index("--") + 1:]
req = json.load(open(args[0]))
bpy.ops.wm.read_factory_settings(use_empty=True)
f = req["fichier"]
ext = f.rsplit(".", 1)[-1].lower()
if ext == "stl":
    bpy.ops.wm.stl_import(filepath=f)
elif ext in ("glb", "gltf"):
    bpy.ops.import_scene.gltf(filepath=f)
elif ext == "obj":
    bpy.ops.wm.obj_import(filepath=f)
else:
    raise SystemExit("format inconnu " + ext)
scene = bpy.context.scene
res = {"objets": [], "armatures": [], "actions": []}
# l'import glTF crée des formes d'affichage pour les os (sphères cachées) : ce ne sont pas des maillages du modèle
formes = {pb.custom_shape for o in scene.objects if o.type == "ARMATURE" for pb in o.pose.bones if pb.custom_shape}
maillages = [o for o in scene.objects if o.type == "MESH" and o not in formes]
dg = bpy.context.evaluated_depsgraph_get()
tout = bmesh.new()
for o in maillages:
    bm = bmesh.new()
    bm.from_object(o, dg)
    bm.transform(o.matrix_world)
    bmesh.ops.triangulate(bm, faces=bm.faces[:])
    nm = [e for e in bm.edges if not e.is_manifold]
    # îlots (coques séparées)
    vus, ilots = set(), 0
    for v in bm.verts:
        if v.index in vus:
            continue
        ilots += 1
        pile = [v]
        while pile:
            x = pile.pop()
            if x.index in vus:
                continue
            vus.add(x.index)
            pile.extend(e.other_vert(x) for e in x.link_edges)
    co = [v.co for v in bm.verts] or [Vector()]
    res["objets"].append({
        "nom": o.name, "triangles": len(bm.faces), "sommets": len(bm.verts),
        "aretes_non_manifold": len(nm), "ilots": ilots,
        "volume": abs(bm.calc_volume(signed=True)) if not nm else None,
        "min": [min(c[i] for c in co) for i in range(3)], "max": [max(c[i] for c in co) for i in range(3)],
        "materiaux": [s.material.name for s in o.material_slots if s.material],
        "uv": [u.name for u in o.data.uv_layers], "origine": list(o.matrix_world.translation),
        "parent": o.parent.name if o.parent else None,
        "groupes_sommets": [g.name for g in o.vertex_groups],
        "sommets_sans_poids": sum(1 for v in o.data.vertices if not any(g.weight > 0 for g in v.groups)),
    })
    m = bm.copy()
    tout_bm = m
    tmp = bpy.data.meshes.new("t")
    tout_bm.to_mesh(tmp)
    tout.from_mesh(tmp)
    m.free()
    bm.free()
tout.verts.ensure_lookup_table()
if tout.verts:
    co = [v.co for v in tout.verts]
    res["global"] = {"min": [min(c[i] for c in co) for i in range(3)], "max": [max(c[i] for c in co) for i in range(3)],
                     "triangles": sum(o["triangles"] for o in res["objets"])}
    arbre = BVHTree.FromBMesh(tout)
    impacts = []
    for o_, d_ in req.get("rayons", []):
        o_, d_ = Vector(o_), Vector(d_).normalized()
        liste, depart = [], o_
        for _ in range(64):   # tous les impacts le long du rayon
            loc, nor, idx, dist = arbre.ray_cast(depart, d_)
            if loc is None:
                break
            liste.append(round((loc - o_).length, 4))
            depart = loc + d_ * 1e-4
        impacts.append(liste)
    res["rayons"] = impacts
for a in [o for o in scene.objects if o.type == "ARMATURE"]:
    res["armatures"].append({"nom": a.name, "os": [b.name for b in a.data.bones],
                             "parents": {b.name: (b.parent.name if b.parent else None) for b in a.data.bones}})
for act in bpy.data.actions:
    res["actions"].append({"nom": act.name, "debut": act.frame_range[0], "fin": act.frame_range[1]})
# pose : angle de chaque os demandé à chaque image d'une action (rotation par rapport au repos, degrés)
if req.get("pose") and res["armatures"]:
    a = next(o for o in scene.objects if o.type == "ARMATURE")
    p = req["pose"]
    act = bpy.data.actions.get(p["action"]) or next((x for x in bpy.data.actions if p["action"].lower() in x.name.lower()), None)
    angles, vecteurs = {}, {}
    if act:
        a.animation_data_create()
        a.animation_data.action = act
        try:
            if hasattr(a.animation_data, "action_slot") and act.slots:
                a.animation_data.action_slot = act.slots[0]
        except Exception:  # noqa: BLE001
            pass
        for img in p["images"]:
            scene.frame_set(int(img))
            for n in p["os"]:
                pb = a.pose.bones.get(n)
                if pb:
                    q = pb.matrix_basis.to_quaternion()
                    angles.setdefault(n, []).append(round(math.degrees(2 * math.acos(min(1, abs(q.w)))), 2))
                    # vecteur rotation (axe × angle, degrés) : garde le signe, pour juger les oppositions
                    if q.w < 0:
                        q = -q
                    ax, an = q.to_axis_angle()
                    vecteurs.setdefault(n, []).append([round(math.degrees(an) * c, 2) for c in ax])
    res["pose"] = {"action": act.name if act else None, "angles": angles, "vecteurs": vecteurs}
# objets animés (non armature) : position/rotation d'un objet à des images données
if req.get("objet_anime"):
    oa = req["objet_anime"]
    ob = scene.objects.get(oa["objet"]) or next((o for o in scene.objects if oa["objet"].lower() in o.name.lower()), None)
    suivi = []
    if ob:
        act = bpy.data.actions.get(oa.get("action", "")) or next((x for x in bpy.data.actions if oa.get("action", "").lower() in x.name.lower()), None)
        if act and ob.animation_data is None:
            ob.animation_data_create()
        if act:
            ob.animation_data.action = act
            try:
                if hasattr(ob.animation_data, "action_slot") and act.slots:
                    ob.animation_data.action_slot = act.slots[0]
            except Exception:  # noqa: BLE001
                pass
        for img in oa["images"]:
            scene.frame_set(int(img))
            e = ob.matrix_world.to_euler()
            suivi.append({"image": img, "pos": [round(x, 4) for x in ob.matrix_world.translation],
                          "rot_deg": [round(math.degrees(x), 2) for x in e]})
    res["objet_anime"] = {"objet": ob.name if ob else None, "suivi": suivi}
json.dump(res, open(args[1], "w"), indent=1)
