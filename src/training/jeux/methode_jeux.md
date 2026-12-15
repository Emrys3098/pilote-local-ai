# Méthode : créer un jeu vidéo complet en autonomie

1. **Spécification → liste de contrôle** : relève chaque règle chiffrée (vitesses, cadences, nombres, états,
   noms EXACTS de `window.__jeu`). Le contrat de test est la priorité n° 1 : un champ mal nommé = tests perdus.
2. **Architecture** : séparer la SIMULATION (fonction `pas()` déterministe à pas fixe de 1/60 s, qui lit l'état
   des touches) du RENDU (dessin seulement). La boucle `requestAnimationFrame` appelle `pas()` (sauf en pause) puis
   le rendu ; `__jeu.avancer(n)` appelle `pas()` n fois. Toutes les grandeurs exposées sont celles de la simulation.
3. **Version jouable minimale tôt** (formes simples), testée avec `jouer` : chaque règle vérifiée par un scénario
   (`bas`/`haut` d'une touche autour d'un `eval` qui appelle `__jeu.avancer(n)` puis lit les valeurs).
   Écris tes scénarios comme des tests : valeur attendue, tolérance.
4. **Puis la finition visuelle** : décor, palette cohérente, animations, particules, interface lisible, écrans de
   menu/victoire/défaite. Regarde tes captures avec `voir_image` et corrige ce qui est laid ou illisible.
   Ne casse pas la simulation en embellissant : relance tes scénarios après chaque modification.
5. **Robustesse** : aucune erreur de console ; pas de dépendance au réseau ; R recommence vraiment tout ;
   les cas limites (bords d'écran, collisions rapides, plusieurs touches) sont traités.
6. Fin des tours : relance tous tes scénarios, vérifie 60 images/s, puis `terminer` avec le bilan.
