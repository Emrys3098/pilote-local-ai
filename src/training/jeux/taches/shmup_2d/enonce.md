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

# Shoot'em up vertical 2D

Un jeu de tir à défilement vertical (Canvas 2D) dans un univers de ton invention : fond étoilé ou décor qui
défile en parallaxe, vaisseau du joueur, plusieurs types d'ennemis aux trajectoires différentes, explosions
(particules), bonus, interface (score, vies, vague), écran de menu, de victoire et de défaite.

Commandes : flèches (ou ZQSD) déplacement dans les 8 directions, Espace (tenu) pour tirer, Entrée commencer,
P pause, R recommencer.

Règles (pixels, y vers le BAS, pas de 1/60 s, zone de jeu = tout le canvas 960 × 640) :
- le vaisseau reste entièrement dans l'écran ; vitesse 4 à 7 px/pas ;
- tir tenu : **6 tirs par seconde** exactement (un tir tous les 10 pas), compteur `tirsTires` ;
- tir qui touche un ennemi : −1 PV ; ennemi détruit : +100 points (+1000 pour le boss) ;
- collision vaisseau/ennemi ou vaisseau/tir ennemi : −1 vie puis invincibilité de 120 pas ; **3 vies** ; 0 → `"perdu"` ;
- bonus `"double"` ramassé : `tirDouble` vrai → chaque tir part en 2 projectiles ;
- **5 vagues** : une vague se termine quand tous ses ennemis sont détruits ou sortis de l'écran ; la suivante
  commence ensuite (`vague` passe de 1 à 5) ; la vague 5 contient un **boss** (`boss` {x, y, l, h, pv} avec 40 PV,
  `null` hors vague 5) ; boss détruit → `"gagne"`.

`window.__jeu` expose aussi : `score`, `vies`, `invincible`, `vaisseau` {x, y, l, h} (coin haut-gauche),
`tirs` [{x, y}], `tirsEnnemis` [{x, y}], `ennemis` [{x, y, l, h, pv}], `bonus` [{x, y, type}], `vague`,
`tirsTires`, `tirDouble`, `boss`, et pour les tests : `placer(x, y)` (vaisseau), `apparaitre(x, y, pv)`
(ajoute un ennemi immobile de pv PV à la vague en cours), `donnerBonus(type, x, y)` (fait apparaître un bonus)
et `nettoyer()` (retire tous les ennemis ordinaires et les tirs ennemis, sans points — jamais le boss).
