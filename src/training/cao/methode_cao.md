# Méthode CAO (build123d) — pièces à la cote

1. **Lis toutes les cotes et écris-les en tête du script** (constantes nommées). Repère : respecte EXACTEMENT les
   intervalles x/y/z de l'énoncé (centré, posé sur Z = 0…). `Box(..., align=(Align.CENTER, Align.CENTER, Align.MIN))`
   pose une boîte centrée en X/Y sur Z = 0.
2. **Construis du simple au détaillé**, en mode builder : `with BuildPart() as p:` puis volumes de base, puis
   enlèvements (`mode=Mode.SUBTRACT`), puis congés/chanfreins EN DERNIER (`fillet(arêtes, radius=…)`).
   Sélection d'arêtes : `p.edges().filter_by(Axis.Z)` (arêtes verticales), `.filter_by_position(Axis.Z, a, b)`,
   `.group_by(Axis.Y)[0]`, `.sort_by(...)`. Vérifie le NOMBRE d'arêtes sélectionnées par un print.
3. Outils utiles : `Cylinder`, `Hole(radius)` (perçage vers −Z depuis le plan courant), `CounterSinkHole`,
   `CounterBoreHole`, `with Locations(...)`, `GridLocations(dx, dy, nx, ny)`, `Plane.XY.offset(z)`,
   `Location((x,y,z), (rx,ry,rz))` pour tourner un perçage, `BuildSketch` + `extrude`/`revolve`
   (profil dans `Plane.XZ` puis `revolve(axis=Axis.Z)` pour une pièce de révolution), `Polygon(*pts, align=None)`,
   `RegularPolygon(rayon_sommets, n, rotation=…)` (rayon aux SOMMETS : sur plats = 2 × r × cos 30° pour 6 côtés),
   `SlotCenterToCenter(entraxe, largeur)`. En cas de doute sur une signature : `help(Nom)` avec l'interpréteur.
4. **Vérifie par la MESURE, pas à l'œil** : dans le script, imprime `piece.bounding_box().size`, `piece.volume`,
   `len(piece.solids())`, `piece.is_valid`, et sonde les détails avec
   `piece.is_inside(Vector(x, y, z))` (True = matière) : centre d'un trou → False, juste au-delà de son rayon → True,
   etc. Pour chaque cote de l'énoncé, un point de part et d'autre de la limite. Calcule le volume attendu à la main
   quand c'est possible et compare.
5. Regarde ensuite `cao_apercu` (voir_image) pour attraper une erreur grossière (pièce retournée, élément absent).
6. Garde `piece.py` à jour (cao_modeliser le fait) et termine seulement quand toutes tes sondes passent.
