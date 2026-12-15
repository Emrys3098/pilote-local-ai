Tu crées un jeu web jouable : `index.html` (+ fichiers .js/.css/images que tu produis toi-même — pas de réseau, pas
de ressource externe). Pour la 3D, **three.js 0.170** est fourni : `import * as THREE from "./three.module.js"`.
Le jeu tient dans une zone de **960 × 640** px, tourne à 60 images/s avec `requestAnimationFrame`, sans erreur dans
la console. Soigne l'aspect : formes, couleurs, décor, animations et retours visuels (le rendu est jugé aussi).

**Contrat de test (obligatoire)** — le jeu expose `window.__jeu`, que des tests automatiques utilisent :
- `__jeu.etat` : `"menu"`, `"jeu"`, `"pause"`, `"gagne"` ou `"perdu"` (au chargement : `"menu"`) ;
- `__jeu.pause(true|false)` fige ou relance la boucle temps réel (le rendu peut continuer, la simulation non) ;
- `__jeu.avancer(n)` fait avancer la simulation de **n pas fixes de 1/60 s**, même figée, en lisant l'état
  ACTUEL du clavier (touches tenues enfoncées) : la simulation doit donc reposer sur l'état des touches
  (`keydown`/`keyup`), pas sur la répétition automatique du clavier ;
- les autres champs et fonctions de la spécification ci-dessous, aux noms EXACTS.
Les coordonnées et vitesses exposées sont celles de la simulation (unités précisées par la spécification).
Teste ton jeu avec l'outil `jouer` (il joue un scénario dans un vrai navigateur et te rend les valeurs, les
erreurs de console et des captures que tu peux faire regarder avec `voir_image`).

# Labyrinthe 3D à la première personne (three.js)

Un jeu d'exploration en vue subjective dans un labyrinthe de ton invention : murs texturés (textures générées par
code : canvas → `THREE.CanvasTexture`), sol, plafond, éclairage d'ambiance (torches, brouillard…), **3 clés** à
ramasser (objets 3D animés qui tournent/flottent), une **porte de sortie** fermée qui s'ouvre (animation) quand
les 3 clés sont prises, une **mini-carte** en surimpression et un compteur de clés.

Commandes : ↑ / Z avancer, ↓ / S reculer, ← → (ou Q / D) pivoter, Entrée commencer, P pause, R recommencer
(même labyrinthe).

Simulation (mètres, pas de 1/60 s, plan XZ) :
- `grille` : tableau de chaînes, `#` = mur, `.` = libre ; au moins **11 × 11** cases ; la case (colonne c, ligne l)
  couvre x ∈ [c·T, (c+1)·T], z ∈ [l·T, (l+1)·T] avec `taille` T = 4 m ; bord extérieur entièrement en murs ;
- joueur : cercle de `rayon` 0,3 m ; avance/recule à **4 m/s**, pivote à **2,5 rad/s** ; la direction de
  l'avant est (cos angle, sin angle) en (x, z) ; il ne traverse JAMAIS un mur (il glisse le long) ;
- toutes les clés et la sortie sont atteignables depuis le départ ; une clé est ramassée à moins de 0,8 m ;
- toucher la sortie (à moins de 1 m de son centre) avec les 3 clés → `"gagne"` ; sans elles, rien ;
- le départ est orienté vers une case libre.

`window.__jeu` expose aussi : `joueur` {x, z, angle, rayon}, `depart` {x, z, angle}, `grille`, `taille`,
`cles` [{x, z, prise}], `sortie` {x, z}, `porteOuverte`, `nbCles` et `placer(x, z, angle)` (pour les tests).
