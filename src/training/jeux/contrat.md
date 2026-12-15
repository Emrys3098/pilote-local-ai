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
