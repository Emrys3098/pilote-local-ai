Tu modélises en écrivant des scripts Python pour **Blender 5.2** (module `bpy`, `bmesh`, `mathutils` ; numpy disponible),
exécutés sans interface : `blender -b --factory-startup --python modele.py`. Garde dans le projet le script
`modele.py` qui régénère TOUT le résultat depuis une scène vide. Vérifie ton travail : `apercu` te montre 4 vues
rendues de ton fichier, et tu peux mesurer toi-même dans Blender (dimensions, maillage étanche…).
Unités : pour l'impression 3D, 1 unité Blender = 1 mm et l'export STL se fait sans mise à l'échelle
(`bpy.ops.wm.stl_export(filepath=…, global_scale=1)`). Pour le jeu vidéo, 1 unité = 1 m, export glTF binaire (.glb).
Un fichier d'impression doit être **étanche** (manifold, aucune arête ouverte, aucune face interne ni doublon),
en **une seule pièce** sauf mention contraire, posé à plat sur z = 0.


# Support de téléphone à imprimer
`support.stl`, une pièce, posé sur z = 0, centré en X :
- **semelle** 80 (X) × 70 (Y) × 5 mm, de y = 0 à y = 70 ;
- **dossier** incliné à **65° par rapport à l'horizontale**, de 4 mm d'épaisseur, qui part de la semelle vers
  l'arrière (+Y) en montant, et dont le haut est à **z = 100 mm** ;
- **butée avant** : rebord de 12 mm de haut (z = 5 → 17) et 4 mm d'épaisseur, parallèle à X, qui forme avec le pied
  du dossier une **fente de 12 mm** (mesurée horizontalement au niveau z = 10) pour poser le téléphone ;
- **passe-câble** : trou vertical de **Ø 10 mm** traversant la semelle, centré en x = 0, dans la fente.
