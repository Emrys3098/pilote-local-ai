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

# Plaque percée avec fraisurages et lumière
Fichier : `piece.step`. Plaque 100 × 60 × 3 mm (x de −50 à 50, y de −30 à 30, z de 0 à 3), 4 coins verticaux
arrondis (rayon 6).
- **4 trous fraisés** pour vis M4 tête fraisée : perçage Ø 4,5 traversant, **fraisure à 90°** de Ø 8,5 sur la face
  du dessus (z = 3), centres en (±42, ±22).
- **Lumière oblongue** traversante au centre : longueur hors-tout 40 mm selon X, largeur 10 mm, extrémités en
  demi-cercles (rayon 5).
