Tu modélises en écrivant des scripts Python pour **Blender 5.2** (module `bpy`, `bmesh`, `mathutils` ; numpy disponible),
exécutés sans interface : `blender -b --factory-startup --python modele.py`. Garde dans le projet le script
`modele.py` qui régénère TOUT le résultat depuis une scène vide. Vérifie ton travail : `apercu` te montre 4 vues
rendues de ton fichier, et tu peux mesurer toi-même dans Blender (dimensions, maillage étanche…).
Unités : pour l'impression 3D, 1 unité Blender = 1 mm et l'export STL se fait sans mise à l'échelle
(`bpy.ops.wm.stl_export(filepath=…, global_scale=1)`). Pour le jeu vidéo, 1 unité = 1 m, export glTF binaire (.glb).
Un fichier d'impression doit être **étanche** (manifold, aucune arête ouverte, aucune face interne ni doublon),
en **une seule pièce** sauf mention contraire, posé à plat sur z = 0.


# Arbre low-poly pour un jeu vidéo
`arbre.glb` : un arbre stylisé « low-poly » prêt pour un moteur de jeu : **entre 80 et 600 triangles** au total,
hauteur **4 à 6 m**, pied du tronc à l'origine (base sur z = 0 dans Blender, centrée en x = y = 0), deux matériaux
nommés exactement **`Tronc`** (brun) et **`Feuillage`** (vert), UV dépliées sur chaque maillage, normales
cohérentes (aucune face retournée), facettes plates (ombrage « flat »), silhouette lisible de loin (houppier
fait de plusieurs volumes, pas une simple sphère).
