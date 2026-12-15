Tu modélises en écrivant des scripts Python pour **Blender 5.2** (module `bpy`, `bmesh`, `mathutils` ; numpy disponible),
exécutés sans interface : `blender -b --factory-startup --python modele.py`. Garde dans le projet le script
`modele.py` qui régénère TOUT le résultat depuis une scène vide. Vérifie ton travail : `apercu` te montre 4 vues
rendues de ton fichier, et tu peux mesurer toi-même dans Blender (dimensions, maillage étanche…).
Unités : pour l'impression 3D, 1 unité Blender = 1 mm et l'export STL se fait sans mise à l'échelle
(`bpy.ops.wm.stl_export(filepath=…, global_scale=1)`). Pour le jeu vidéo, 1 unité = 1 m, export glTF binaire (.glb).
Un fichier d'impression doit être **étanche** (manifold, aucune arête ouverte, aucune face interne ni doublon),
en **une seule pièce** sauf mention contraire, posé à plat sur z = 0.


# Boîte et couvercle emboîtable à imprimer
Deux fichiers, chacun d'une pièce, posés sur z = 0, centrés en (0, 0) :
- `boite.stl` : boîte ouverte en haut, dimensions extérieures **60 × 40 × 30 mm** (X × Y × Z), parois et fond de **2 mm**.
- `couvercle.stl` : plaque de **60 × 40 × 2 mm** (sur z = 0 → 2) portant, vers le haut (z = 2 → 7), une **lèvre**
  rectangulaire creuse de **1,5 mm** d'épaisseur qui s'emboîte dans l'ouverture de la boîte avec **0,2 mm de jeu
  de chaque côté** (dimensions extérieures de la lèvre = intérieur de la boîte − 0,4 mm).
