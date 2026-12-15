Tu modélises en écrivant des scripts Python pour **Blender 5.2** (module `bpy`, `bmesh`, `mathutils` ; numpy disponible),
exécutés sans interface : `blender -b --factory-startup --python modele.py`. Garde dans le projet le script
`modele.py` qui régénère TOUT le résultat depuis une scène vide. Vérifie ton travail : `apercu` te montre 4 vues
rendues de ton fichier, et tu peux mesurer toi-même dans Blender (dimensions, maillage étanche…).
Unités : pour l'impression 3D, 1 unité Blender = 1 mm et l'export STL se fait sans mise à l'échelle
(`bpy.ops.wm.stl_export(filepath=…, global_scale=1)`). Pour le jeu vidéo, 1 unité = 1 m, export glTF binaire (.glb).
Un fichier d'impression doit être **étanche** (manifold, aucune arête ouverte, aucune face interne ni doublon),
en **une seule pièce** sauf mention contraire, posé à plat sur z = 0.


# Engrenage droit à imprimer
`engrenage.stl` : roue dentée droite, **module 2, 24 dents**, angle de pression 20°, profil en **développante
de cercle**, épaisseur **8 mm**, alésage central **Ø 8 mm** traversant. Axe de la roue = axe Z, centre en (0, 0),
face inférieure sur z = 0. Diamètre de tête = m·(z+2) = 52 mm, diamètre de pied = m·(z−2,5) = 43 mm.
