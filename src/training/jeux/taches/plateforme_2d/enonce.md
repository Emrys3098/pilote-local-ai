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

# Jeu de plateforme 2D

Un jeu de plateforme à défilement horizontal (Canvas 2D), dans un univers de ton choix (original).

Commandes : ← → (ou Q / D) pour marcher, Espace ou ↑ pour sauter, Entrée pour commencer depuis le menu,
P pour la pause, R pour recommencer la partie à tout moment (retour à l'état de début de partie, en jeu).

Règles et physique (unités : pixels du monde, y vers le BAS, pas de 1/60 s) :
- gravité ; on ne saute que depuis le sol (pas de double saut) ; on atterrit sur le DESSUS des plateformes ;
  sans touche, le joueur ralentit jusqu'à l'arrêt ; vitesse horizontale max 3 à 6 px/pas ;
- niveau d'au moins **2 400 px** de large avec caméra qui suit le joueur ; au moins 6 plateformes en plus du sol,
  des trous dans le sol, **8 pièces**, **2 ennemis** qui patrouillent (aller-retour), un **drapeau** au bout ;
- pièce touchée : +10 points ; ennemi touché de côté ou par dessous : −1 vie, puis invincibilité de 90 pas ;
  ennemi écrasé en tombant dessus (joueur en chute, ses pieds au-dessus du milieu de l'ennemi) : ennemi vaincu,
  +50 points, petit rebond ; chute sous le bas du niveau : −1 vie et retour au point de départ ;
- **3 vies** au départ ; 0 vie → `"perdu"` ; toucher le drapeau quand les 8 pièces sont prises → `"gagne"`
  (avant cela, le drapeau ne fait rien).

`window.__jeu` expose aussi : `score`, `vies`, `invincible` (pas restants), `joueur` {x, y, l, h, vx, vy, auSol}
(x, y = coin haut-gauche), `pieces` [{x, y, prise}], `ennemis` [{x, y, l, h, vivant}], `plateformes` [{x, y, l, h}]
(sol compris), `drapeau` {x, y, l, h}, `niveau` {largeur, hauteur}, `camera` {x}, `depart` {x, y} et
`placer(x, y)` (téléporte le joueur, vitesses à 0 — pour les tests).
