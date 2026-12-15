# Moteur d'expressions régulières rapide, écrit à la main

Écris `moteur.py` (Python 3, bibliothèque standard, **sans** le module `re` ni aucun autre moteur d'expressions) :

```python
def chercher(motif: str, texte: str) -> tuple[int, int, tuple] | None
```

Même résultat que `re.search(motif, texte)` de Python : `(début, fin, groupes)` où `groupes` est le tuple des
groupes capturants (`None` pour un groupe non participant), ou `None` s'il n'y a pas de correspondance.
Il faut reproduire la sémantique de Python **à l'identique** (backtracking : priorité à gauche dans l'alternance,
quantificateurs gourmands / paresseux, valeur d'un groupe = sa DERNIÈRE capture).

Syntaxe à gérer : caractères littéraux et échappés (`\.`, `\\`, `\(`…), `.` (tout sauf `\n`), classes `[abc]`,
`[a-z0-9_]`, `[^…]`, `\d \D \w \W \s \S` (au sens ASCII + Unicode comme Python pour `str`), ancres `^ $ \b \B`
(`$` accepte aussi juste avant un `\n` final, comme Python), quantificateurs `* + ? {m} {m,} {m,n} {,n}` et leurs
versions paresseuses (`*?` etc.), groupes `( … )`, `(?: … )`, alternance `|`.
Un motif invalide (parenthèse non fermée, quantificateur sans rien avant, classe non fermée…) lève `ValueError`.

**Performance (obligatoire)** : les motifs pathologiques qui font exploser un moteur naïf — par exemple
`(a|aa)*c` ou `(a*)*b` sur 30 000 « a » — doivent répondre en moins de 2 s, de même que des recherches sur des
textes de 200 000 caractères. Il faut donc une vraie technique (simulation d'automate à la Pike/Thompson avec
priorités pour garder la sémantique de Python, mémoïsation…), pas un retour arrière exponentiel.

`tests_visibles.py` donne des exemples ; des centaines de cas cachés (générés au hasard et comparés à `re`, plus
les cas pathologiques chronométrés) noteront ton travail.
