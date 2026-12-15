Tu modélises en écrivant des scripts Python pour **Blender 5.2** (module `bpy`, `bmesh`, `mathutils` ; numpy disponible),
exécutés sans interface : `blender -b --factory-startup --python modele.py`. Garde dans le projet le script
`modele.py` qui régénère TOUT le résultat depuis une scène vide. Vérifie ton travail : `apercu` te montre 4 vues
rendues de ton fichier, et tu peux mesurer toi-même dans Blender (dimensions, maillage étanche…).
Unités : pour l'impression 3D, 1 unité Blender = 1 mm et l'export STL se fait sans mise à l'échelle
(`bpy.ops.wm.stl_export(filepath=…, global_scale=1)`). Pour le jeu vidéo, 1 unité = 1 m, export glTF binaire (.glb).
Un fichier d'impression doit être **étanche** (manifold, aucune arête ouverte, aucune face interne ni doublon),
en **une seule pièce** sauf mention contraire, posé à plat sur z = 0.


# Personnage de jeu riggé et animé
`personnage.glb` : un personnage humanoïde low-poly (≤ 4 000 triangles), debout, face vers −Y, pieds sur z = 0,
taille 1,6 à 1,9 m. Squelette (armature) avec **exactement ces os** (noms exacts) et cette hiérarchie :
`hanches` (racine) → `colonne` → `tete` ; `colonne` → `bras.L`, `bras.R` ; `bras.L` → `avantbras.L` ;
`bras.R` → `avantbras.R` ; `hanches` → `cuisse.L`, `cuisse.R` ; `cuisse.L` → `tibia.L` ; `cuisse.R` → `tibia.R`.
Le maillage est **entièrement pondéré** (chaque sommet influencé par au moins un os).
Une animation nommée **`marche`** de l'image 1 à 25 en **boucle parfaite** (pose de l'image 25 = image 1) :
les cuisses balancent d'au moins **±20°** en **opposition** (quand la gauche avance, la droite recule), les bras
balancent en opposition des jambes, les genoux (tibias) plient.
