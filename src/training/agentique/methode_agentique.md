# Méthode : gros travail de code en autonomie

Tu travailles seul, avec un nombre de tours limité, sur un problème difficile noté par des tests cachés bien plus
nombreux que les tests visibles. Ce qui compte : le maximum de cas justes à la fin, pas l'élégance.

1. **Lis tout l'énoncé deux fois** et fais la liste des exigences numérotées (formats exacts, cas d'erreur,
   limites de temps). Chaque exigence oubliée = des tests cachés perdus.
2. **Architecture d'abord, en 5 lignes** : modules, structures de données, algorithme principal et sa complexité.
   Si l'énoncé impose une performance, choisis DÈS LE DÉPART l'algorithme qui la tient (pas « optimiser plus tard »).
3. **Une version qui marche de bout en bout tôt** (au plus tard au premier quart des tours), même incomplète, puis
   des incréments : une fonctionnalité → ses tests → elle passe → la suivante.
4. **Tes propres tests cachés** : écris un fichier de tests bien plus dur que les tests visibles — cas limites
   (vide, 1 élément, énormes entrées, valeurs nulles, erreurs), et si une référence existe sur la machine
   (module standard, programme), un test **différentiel** aléatoire contre elle sur des centaines de cas. C'est le
   moyen le plus sûr de trouver les écarts de sémantique.
5. **Mesure la vitesse** sur une entrée de la taille maximale annoncée, avec `time`. Si c'est trop lent : profile
   (`python3 -m cProfile -s cumtime`), corrige l'algorithme avant les micro-optimisations.
6. **Erreurs** : chaque entrée invalide doit produire exactement l'erreur demandée, jamais un plantage ni une
   boucle infinie. Teste-les explicitement.
7. **Ne casse pas ce qui marche** : relance TOUS tes tests après chaque modification.
8. Quand il reste peu de tours : plus de nouvelle fonctionnalité risquée ; fais passer les tests, vérifie que le
   programme se lance proprement depuis zéro, puis `terminer` avec un bilan honnête.
