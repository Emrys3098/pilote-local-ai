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

# Jeu de course 3D (three.js)

Une course de voiture en 3D sur un circuit en boucle de ton invention : voiture modélisée (formes three.js),
piste avec bords marqués, herbe, décor (arbres, tribunes, panneaux…), ciel, lumières et ombres, **caméra
poursuite** derrière la voiture. Interface : tour actuel / total, chrono, meilleur tour, vitesse.

Commandes : ↑ ou Z accélérer, ↓ ou S freiner puis reculer, ← → (ou Q / D) tourner, Entrée commencer, P pause,
R recommencer.

Simulation (mètres, secondes, plan horizontal XZ, pas de 1/60 s) :
- `angle` en radians ; la voiture avance dans la direction (cos angle, sin angle) en (x, z) ;
- sur la piste : vitesse max 25 à 40 m/s, 0 → 20 m/s en moins de 4 s ; hors piste (herbe) : vitesse max **8 m/s** ;
  on ne tourne pas à l'arrêt ; sans gaz, la voiture ralentit ;
- circuit : ligne centrale fermée `piste.centre` (≥ 16 points [x, z]), largeur `piste.largeur` entre 10 et 16 m ;
  « sur la piste » = à moins de largeur/2 de la ligne centrale ;
- **portes** de contrôle `portes` [{x, z, rayon}] (au moins 4, dans l'ordre du circuit, porte 0 = ligne d'arrivée) :
  un tour compte quand on passe (à moins de `rayon` du centre) les portes 1, 2, … n−1 DANS L'ORDRE puis la porte 0 ;
  `prochainePorte` = indice de la porte attendue ; **3 tours** → `"gagne"` ;
- `chrono` (s, temps de simulation depuis le début de la partie), `meilleurTour` (s, `null` avant le 1er tour).

`window.__jeu` expose aussi : `voiture` {x, z, angle, vitesse, surPiste}, `depart` {x, z, angle} (sur la ligne
d'arrivée, orienté dans le sens de la course), `tours`, `toursTotal` (3), `camera` {x, y, z} (position de la
caméra three.js) et `placer(x, z, angle)` (téléporte la voiture à l'arrêt — pour les tests).
