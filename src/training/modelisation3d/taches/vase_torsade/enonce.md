Tu modélises en écrivant des scripts Python pour **Blender 5.2** (module `bpy`, `bmesh`, `mathutils` ; numpy disponible),
exécutés sans interface : `blender -b --factory-startup --python modele.py`. Garde dans le projet le script
`modele.py` qui régénère TOUT le résultat depuis une scène vide. Vérifie ton travail : `apercu` te montre 4 vues
rendues de ton fichier, et tu peux mesurer toi-même dans Blender (dimensions, maillage étanche…).
Unités : pour l'impression 3D, 1 unité Blender = 1 mm et l'export STL se fait sans mise à l'échelle
(`bpy.ops.wm.stl_export(filepath=…, global_scale=1)`). Pour le jeu vidéo, 1 unité = 1 m, export glTF binaire (.glb).
Un fichier d'impression doit être **étanche** (manifold, aucune arête ouverte, aucune face interne ni doublon),
en **une seule pièce** sauf mention contraire, posé à plat sur z = 0.


# Vase torsadé à imprimer (mode vase)
`vase.stl` : un **solide plein** (le trancheur le videra en mode vase), fond plat sur z = 0, hauteur **150 mm**, axe Z.
Sa surface latérale suit exactement, en coordonnées cylindriques (r, θ, z), mm et radians :

    r(θ, z) = (35 + 8·sin(2π·z/60)) · (1 + 0,06·cos(8θ + 2π·z/150))

(8 lobes qui tournent d'un tour complet sur la hauteur). Dessus plat à z = 150. Précision exigée : ±0,4 mm
partout ; maximum 300 000 triangles.
