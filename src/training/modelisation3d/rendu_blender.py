"""Rend 4 vues (face, côté, dessus, 3/4) d'un modèle : blender -b --python rendu_blender.py -- fichier dossier"""
import math
import sys

import bpy
from mathutils import Vector

f, sortie = sys.argv[sys.argv.index("--") + 1:][:2]
bpy.ops.wm.read_factory_settings(use_empty=True)
ext = f.rsplit(".", 1)[-1].lower()
{"stl": lambda: bpy.ops.wm.stl_import(filepath=f), "glb": lambda: bpy.ops.import_scene.gltf(filepath=f),
 "gltf": lambda: bpy.ops.import_scene.gltf(filepath=f), "obj": lambda: bpy.ops.wm.obj_import(filepath=f)}[ext]()
sc = bpy.context.scene
objs = [o for o in sc.objects if o.type == "MESH"]
pts = [o.matrix_world @ Vector(c) for o in objs for c in o.bound_box]
mn = Vector([min(p[i] for p in pts) for i in range(3)])
mx = Vector([max(p[i] for p in pts) for i in range(3)])
centre, taille = (mn + mx) / 2, max((mx - mn).length, 1e-6)
sc.render.engine = "BLENDER_WORKBENCH"
sc.display.shading.light = "STUDIO"
sc.display.shading.color_type = "MATERIAL" if ext != "stl" else "SINGLE"
sc.display.shading.show_cavity = True
sc.render.resolution_x, sc.render.resolution_y = 640, 480
sc.world = bpy.data.worlds.new("w")
sc.world.color = (0.9, 0.9, 0.92)
cam = bpy.data.objects.new("cam", bpy.data.cameras.new("cam"))
sc.collection.objects.link(cam)
sc.camera = cam
cam.data.clip_end = taille * 20
for nom, d in [("face", (0, -1, 0.15)), ("cote", (1, 0, 0.15)), ("dessus", (0.01, -0.01, 1)), ("3-4", (1, -1, 0.7))]:
    d = Vector(d).normalized()
    cam.location = centre + d * taille * 1.6
    cam.rotation_euler = (centre - cam.location).to_track_quat("-Z", "Y").to_euler()
    sc.render.filepath = f"{sortie}/{nom}.png"
    bpy.ops.render.render(write_still=True)
