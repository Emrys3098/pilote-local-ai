# Moteur SQL en mémoire, écrit à la main

Écris `minisql.py` (Python 3, bibliothèque standard, **sans** `sqlite3` ni autre moteur de base de données) :
`python3 minisql.py < script.sql` exécute les instructions (séparées par `;`) et affiche le résultat de chaque SELECT.

À gérer :
- `CREATE TABLE t (col TYPE, …)` avec les types INTEGER, REAL, TEXT ; `INSERT INTO t [(cols)] VALUES (…), (…)` ;
  `DROP TABLE t` ; `DELETE FROM t [WHERE …]` ; `UPDATE t SET c = expr, … [WHERE …]`.
- `SELECT [DISTINCT] exprs | * | t.* FROM t [AS a] [ [INNER|LEFT] JOIN u [AS b] ON cond ]* [WHERE …]
  [GROUP BY exprs [HAVING …]] [ORDER BY expr [ASC|DESC], …] [LIMIT n [OFFSET m]]` ; alias de colonnes `AS`.
- Expressions : + - * / % (division entière entre entiers, comme SQLite), comparaisons = != <> < <= > >=,
  AND OR NOT, `IS [NOT] NULL`, `[NOT] IN (liste)`, `[NOT] BETWEEN a AND b`, `[NOT] LIKE` (% et _, insensible à
  la casse ASCII), `||` (concaténation), parenthèses, littéraux 'texte' (avec '' pour une apostrophe), nombres, NULL.
- Fonctions : COUNT(*), COUNT(expr), COUNT(DISTINCT expr), SUM, AVG, MIN, MAX, ABS, LENGTH, UPPER, LOWER, COALESCE,
  ROUND(x[, n]). Comme SQLite, UPPER/LOWER ne changent que les lettres ASCII et LENGTH compte des caractères.
- Sémantique **exactement celle de SQLite** : logique à trois valeurs avec NULL, NULL en premier en tri croissant,
  SUM d'un ensemble vide = NULL, AVG toujours réel, comparaison entier/réel, tri stable des égalités non garanti
  (les tests ne dépendent pas de l'ordre quand ORDER BY ne le fixe pas complètement).

Format de sortie de chaque SELECT : une ligne par rangée, valeurs séparées par `|`, NULL affiché `NULL`,
réels affichés avec `repr()` de Python (2.5, 3.0, 0.1), puis une ligne vide après chaque résultat.
Une erreur (table inconnue, colonne inconnue, syntaxe) affiche une ligne commençant par `ERREUR` et continue.

`exemple.sql` + `exemple.attendu` sont fournis. Des dizaines de requêtes cachées, comparées à SQLite, te noteront.
