Tu modélises en écrivant des scripts Python pour **Blender 5.2** (module `bpy`, `bmesh`, `mathutils` ; numpy disponible),
exécutés sans interface : `blender -b --factory-startup --python modele.py`. Garde dans le projet le script
`modele.py` qui régénère TOUT le résultat depuis une scène vide. Vérifie ton travail : `apercu` te montre 4 vues
rendues de ton fichier, et tu peux mesurer toi-même dans Blender (dimensions, maillage étanche…).
Unités : pour l'impression 3D, 1 unité Blender = 1 mm et l'export STL se fait sans mise à l'échelle
(`bpy.ops.wm.stl_export(filepath=…, global_scale=1)`). Pour le jeu vidéo, 1 unité = 1 m, export glTF binaire (.glb).
Un fichier d'impression doit être **étanche** (manifold, aucune arête ouverte, aucune face interne ni doublon),
en **une seule pièce** sauf mention contraire, posé à plat sur z = 0.


# Coffre au trésor animé pour un jeu
`coffre.glb` : un coffre low-poly (≤ 3 000 triangles), face avant vers −Y, posé sur z = 0, largeur (X) 0,8 à 1,2 m,
composé d'au moins deux objets nommés exactement **`Caisse`** et **`Couvercle`**. L'**origine de `Couvercle` est sur
l'axe de la charnière** : arête arrière haute de la caisse (y = y max de la caisse, z = z max de la caisse, x = 0).
Animation **`ouvrir`** sur `Couvercle`, images 1 → 30 : rotation autour de l'axe X de 0° à **110°**, l'avant du
couvercle se soulevant, sans que l'origine du couvercle ne bouge. Au moins 3 matériaux (bois, métal des
ferrures, intérieur).
