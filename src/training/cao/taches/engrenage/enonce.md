Tu modélises des pièces **à imprimer en 3D** (Elegoo Centauri Carbon 2, FDM, buse 0,4) en Python avec
**build123d** (CAO, noyau OpenCascade). Outils :
- `cao_modeliser` : tu donnes le script complet (`from build123d import *`) qui définit `piece` (ou `pieces` = {nom: pièce}
  pour plusieurs morceaux). Il est exécuté en bac à sable, enregistré dans `piece.py`, et produit `<nom>.step`, `.stl`,
  `.3mf` dans le projet avec les mesures (dimensions, volume, validité, étanchéité). Le script peut faire des `print()`.
- `cao_apercu` : produit une image 4 vues (`*_apercu.png`) à regarder avec `voir_image`.
- `executer` : bash dans le projet ; l'interpréteur Python qui a build123d est
  `/home/user/scripts/cao_mcp/.venv/bin/python3` (doc : `help(...)`, sources dans son site-packages).
Unités : millimètres. Le repère, les cotes et les noms de fichiers de l'énoncé sont **impératifs** : la pièce est
vérifiée par des mesures exactes. Chaque pièce est un **seul solide**, posée sur **Z = 0** (son point le plus bas).

# Engrenage droit à développante
Fichier : `piece.step`. Roue dentée droite, **module 1,5**, **18 dents**, angle de pression **20°**, profil en
**développante de cercle**, sans déport : diamètre primitif 27, diamètre de tête 30, diamètre de pied 23,25
(creux = 1,25 × module). Épaisseur 8 mm (z de 0 à 8), axe Z centré sur l'origine. Une dent est centrée sur
l'axe +X. Alésage pour arbre en D : cercle Ø 8 avec un méplat à x = +3,5 (la matière remplit la partie x > 3,5 du
cercle). Arrondis de pied facultatifs.
