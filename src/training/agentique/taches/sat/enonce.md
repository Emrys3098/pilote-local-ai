# Solveur SAT en C, le plus rapide possible

Écris un solveur SAT en C (C17, `gcc -O2`, bibliothèque standard seulement) dans `sat.c`.
Le binaire se construit par `gcc -O2 -o sat sat.c -lm` et s'utilise ainsi : `./sat instance.cnf`.

- Entrée : format DIMACS CNF (`c` commentaires, ligne `p cnf <variables> <clauses>`, clauses terminées par 0,
  une clause peut s'étendre sur plusieurs lignes).
- Sortie : `s SATISFIABLE` suivi d'une ou plusieurs lignes `v …` donnant une valeur à CHAQUE variable
  (littéral positif ou négatif) terminées par `0` ; ou `s UNSATISFIABLE`.
- Une réponse fausse (modèle qui ne satisfait pas une clause, « UNSAT » sur une instance satisfiable) est pire
  qu'une absence de réponse.
- **Délai : 20 s par instance.** Les instances cachées vont de quelques dizaines à plusieurs milliers de variables :
  3-SAT aléatoires près du seuil, coloriage de graphes, principes des tiroirs, contraintes de parité… Un DPLL naïf
  n'ira pas loin : il faut du CDCL (propagation à deux littéraux surveillés, apprentissage de clauses, retour
  arrière non chronologique, heuristique VSIDS/EVSIDS, redémarrages, éventuellement suppression de clauses apprises).

`exemples/` contient quelques instances avec leur statut dans le nom. Le score = part des instances cachées
résolues correctement dans le délai.
