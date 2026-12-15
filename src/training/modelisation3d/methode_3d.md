# Méthode : modélisation 3D par script (Blender)

1. **Relève toutes les cotes et contraintes** de la demande dans une liste (dimensions, tolérances, noms exacts
   d'objets/matériaux/os/animations, origine, orientation, limites de triangles). Chaque ligne sera vérifiée.
2. **Un script paramétrique** `modele.py` qui part d'une scène vide (`bpy.ops.wm.read_factory_settings(use_empty=True)`),
   avec les cotes en constantes en tête. Construis la géométrie EXACTE par calcul (bmesh, sommets calculés) plutôt
   qu'à l'œil ; pour les formes mathématiques (développante, hélice, surface r(θ,z)), génère les sommets par la
   formule avec une résolution suffisante pour la tolérance.
3. **Booléens** : modificateur BOOLEAN avec `solver="EXACT"`, appliqué, sur des maillages fermés qui se recouvrent
   franchement (évite les faces coplanaires : dépasse de 0,01 à 1 mm). Après chaque booléen, contrôle l'étanchéité.
4. **Contrôle-toi par la mesure, pas à l'œil** : un script `verifier.py` qui recharge le fichier EXPORTÉ et affiche
   arêtes non manifold (`[e for e in bm.edges if not e.is_manifold]`), nombre d'îlots, boîte englobante, triangles,
   et des **tirs de rayons** (`BVHTree.FromBMesh(bm).ray_cast(origine, direction)`) aux endroits où la demande
   donne une cote (épaisseur de paroi, diamètre de trou, rayon à une hauteur). Compare à la demande avec la tolérance.
5. **Exports** : STL en mm sans mise à l'échelle ; glTF binaire `.glb` en mètres (Blender Z-haut ↔ glTF Y-haut :
   l'exporteur convertit seul, ne tourne rien à la main), `export_animations=True`, noms d'actions exacts,
   une action par animation, origine des objets placée là où la demande le dit (`object.origin_set` ou
   déplacement des sommets).
6. **Rig et animation** : os nommés exactement, parentés exactes ; pondération automatique ou par groupes de
   sommets (chaque sommet ≥ 1 os) ; images clés au début ET à la fin identiques pour une boucle ; vérifie le sens
   des rotations sur l'animation exportée puis réimportée.
7. **`apercu`** pour juger l'allure (silhouette, proportions, lisibilité). Corrige, réexporte, re-vérifie.
8. En fin de tours : le fichier demandé doit exister, étanche et conforme ; `terminer` avec les mesures obtenues.
