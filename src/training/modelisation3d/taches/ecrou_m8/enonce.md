Tu modélises en écrivant des scripts Python pour **Blender 5.2** (module `bpy`, `bmesh`, `mathutils` ; numpy disponible),
exécutés sans interface : `blender -b --factory-startup --python modele.py`. Garde dans le projet le script
`modele.py` qui régénère TOUT le résultat depuis une scène vide. Vérifie ton travail : `apercu` te montre 4 vues
rendues de ton fichier, et tu peux mesurer toi-même dans Blender (dimensions, maillage étanche…).
Unités : pour l'impression 3D, 1 unité Blender = 1 mm et l'export STL se fait sans mise à l'échelle
(`bpy.ops.wm.stl_export(filepath=…, global_scale=1)`). Pour le jeu vidéo, 1 unité = 1 m, export glTF binaire (.glb).
Un fichier d'impression doit être **étanche** (manifold, aucune arête ouverte, aucune face interne ni doublon),
en **une seule pièce** sauf mention contraire, posé à plat sur z = 0.


# Écrou M8 fileté à imprimer
`ecrou.stl` : écrou hexagonal **M8 × 1,25** (pas à droite) : **13 mm sur plats** (plats perpendiculaires à l'axe X :
largeur en X = 13 mm), épaisseur **6,5 mm**, axe Z, centre (0, 0), face inférieure sur z = 0.
Le **filetage intérieur est modélisé** (hélice réelle, profil métrique ISO à 60°) : diamètre nominal 8 mm,
diamètre intérieur (sommets du filet de l'écrou) D1 = 6,647 mm. Chanfreins de 0,5 mm aux deux faces : facultatifs.
