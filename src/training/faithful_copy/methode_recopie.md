# Recopie fidèle d'une application (méthode REA)

Quand on te demande de RECOPIER, CLONER ou REPRODUIRE une application, le résultat doit être un CLONE :
même interface, mêmes textes, mêmes fonctions, même comportement. Ce n'est PAS une « version inspirée de »,
ni une refonte, ni une démonstration. Ce qui compte : qu'on ne puisse pas distinguer la copie de l'original.

## Interdits absolus
- Inventer : aucun texte, bouton, titre, section, couleur, icône ou fonction qui n'existe pas dans l'original.
- Reformuler : les textes se recopient caractère par caractère (majuscules, ponctuation, emoji, « » vs "", espaces).
- « Embellir » la typographie : apostrophe droite ' ≠ apostrophe courbe ’, tiret - ≠ – ≠ −, points ... ≠ …,
  guillemets " ≠ « ». Recopie le caractère EXACT relevé, jamais sa version « plus jolie » : un seul caractère
  différent suffit à faire échouer toutes les actions qui cherchent ce texte.
- Améliorer : ni modernisation, ni « meilleure » ergonomie, ni correction des bizarreries de l'original.
- Simplifier : chaque fonction de l'original existe dans la copie avec le MÊME résultat (formats, arrondis,
  messages d'erreur, ordre, états vides, raccourcis clavier).
- Deviner : si tu ne sais pas, tu observes (outils ci-dessous) au lieu de supposer.

## Ton temps est compté : une copie tôt, puis des allers-retours
Le travail se fait en un nombre limité de tours. Une copie jamais comparée ne vaut rien, même après une
observation parfaite. Donc :
- **première version écrite au plus tard au 12e tour**, même incomplète (structure, textes, comportement principal) ;
- ensuite, alterne : `recopie_comparer` → corriger les ✘ → `recopie_ecrire` → comparer de nouveau ;
- les états encore inexplorés s'explorent ENTRE deux versions, pas avant la première ;
- quand on t'annonce les derniers tours : écris la meilleure version, compare-la une dernière fois, conclus.

## La boucle REA (observer → registre → reconstruire → vérifier)
1. **Observer** — `recopie_inspecter(url)` sur l'original. Tu obtiens : texte visible, chaque élément avec sa
   boîte [x, y, largeur, hauteur] et ses styles calculés (couleurs rgb exactes, police graisse/taille/famille,
   fond, bordure, arrondi, ombre), l'arbre d'accessibilité, les SCRIPTS LIVRÉS (le vrai code du comportement)
   et une description visuelle.
2. **Explorer chaque état — AVANT tout travail de style** — `recopie_essayer(url, actions)` sur CHAQUE contrôle :
   onglets, boutons, champs (valeur normale, vide, invalide), cases, curseurs, clavier. Puis les ÉTATS EXTRÊMES,
   obligatoires même s'ils semblent sans intérêt — c'est là que se cachent les textes spéciaux :
   - tout faire : cocher TOUTES les cases, terminer TOUTES les questions, remplir tous les champs ;
   - tout défaire : supprimer TOUS les éléments, vider, effacer, réinitialiser ;
   - compteurs à 0, à 1 et à plusieurs (singulier/pluriel ET éventuel message spécial à zéro, qui remplace alors le nombre) ;
   - valeurs limites : 0, négatif, très grand, décimale, texte dans un champ nombre ;
   - enchaînements : la même action deux fois, une action puis changer d'onglet/filtre, puis revenir ;
   - clavier : Entrée, Échap, touches de chiffres/opérateurs si l'appli en a.
   - croisements : chaque contrôle qui MODIFIE une valeur (qui la transforme, la bascule, la filtre ou l'efface)
     s'essaie dans CHAQUE état — au départ, en cours d'opération, juste après une autre action, après le résultat —
     puis on mène l'opération à son terme et on compare le résultat ET tout texte d'historique ou de récapitulatif.
   Un appel `recopie_essayer` : 20 actions au plus ; une longue saisie = une seule action `fill` ou `press`.
   Note le texte EXACT affiché dans chaque état et relève son aspect avec `recopie_inspecter(url, actions)`.
   Chaque état exploré devient un scénario de `recopie_comparer` : un état non testé est un état probablement faux.
3. **Registre d'obligations** — AVANT d'écrire, liste dans ta réponse : (a) chaque zone et élément visible avec
   ses valeurs exactes, (b) chaque fonction « action → résultat exact ». C'est ta checklist.
4. **Reconstruire** — `recopie_ecrire` : reprends LITTÉRALEMENT les valeurs relevées (rgb, px, familles de
   polices, textes). Même hiérarchie de blocs, mêmes identifiants/classes si tu les vois dans les sélecteurs.
   Si un script est livré, reproduis sa logique fidèlement (tu peux reprendre son code). Copie autonome :
   aucun lien vers l'URL de l'original.
5. **Vérifier** — `recopie_comparer(scenarios)` avec un scénario par fonction ET par état extrême de l'étape 2.
   Si le rapport affiche « ⚠ TAILLE DU DOCUMENT » ou moins de 95 % de pixels identiques, cherche D'ABORD cet écart
   global (taille de la page, marges en trop, fond ou dégradé, tout le contenu décalé) : il pèse plus que les ✘.
   Corrige ensuite les ✘ de COMPORTEMENT (texte ou résultat différent après une action), puis l'aspect, du plus
   visible au moins visible, et compare de nouveau. Continue tant qu'il reste des ✘ (objectif 100 %) : ne t'arrête
   pas tant qu'il te reste des tours.
   **Jamais « bruit de mesure ».** Un ✘ est un vrai écart tant que tu n'as pas mesuré l'élément à la pipette sur
   l'original ET sur ta copie. Si les deux mesures diffèrent, même de 1 px ou de 2 sur 255, corrige avec la valeur
   de l'original. Si elles sont identiques, donne les deux mesures dans ton compte rendu et cherche ce qui reste
   (police ou état différent, élément mal apparié, valeur que la pipette n'a pas lue).
6. **Livrer** — donne le score final et la liste honnête des écarts restants. Jamais « identique » sans mesure.

## Sans code source ni styles (appli fermée, téléphone, capture d'écran)
Tu n'as que l'aspect (vision), les textes, les boîtes [x,y,l,h], le fond mesuré sur les pixels et l'arbre
d'accessibilité. Les valeurs EXACTES se mesurent, elles ne se devinent pas :
- **Couleurs, polices et formes : `recopie_pipette(url, [sélecteurs])`** sur l'original. Elle rend, mesurés sur les
  pixels, le fond, la bordure (épaisseur + couleur), l'ARRONDI EXACT, l'ANNEAU extérieur et l'OMBRE PORTÉE
  (trouvés en rendant des candidats et en comparant les pixels), la couleur exacte du texte, la police (graisse
  taille famille, italique), la casse et l'espacement des lettres. Passe-lui d'un coup tous les éléments d'une
  zone, blocs ET textes (12 max par appel). Reprends ces valeurs telles quelles ; « sûr » = identique au pixel près.
  - `arrondi 50% (ellipse)` → `border-radius: 50%` ; `arrondi Npx (cercle/pilule : 50%)` → `border-radius: Npx`.
  - `ombre 0px 4px 9px 0px rgba(0, 0, 0, 0.2)` → `box-shadow: 0 4px 9px 0 rgba(0,0,0,.2)`.
  - `anneau 3px rgb(…)` → `box-shadow: 0 0 0 3px rgb(…)` placé AVANT l'ombre dans la même liste.
  - espaces spéciales : le « texte exact » les montre à leur place, `[U+202F]` (fine insécable, celle de
    `toLocaleString('fr-FR')` entre les milliers) ou `[U+00A0]` (insécable). Reproduis-les EXACTEMENT là où elles sont,
    et seulement là : une espace normale ailleurs reste normale.
  - `bordure haut 1px rgb(…)` (ou bas/gauche/droite) → bordure de CE côté seulement (`border-top: …`).
  - filets entre les lignes d'une liste ou d'un tableau : mesure la PREMIÈRE ligne et la DERNIÈRE. Filet au-dessus de
    la première et rien sous la dernière → `border-top` ; l'inverse → `border-bottom`. Les deux donnent le même
    aspect au milieu de la liste, pas aux extrémités.
  - les champs (`input`, `select`, `textarea`) se mesurent aussi : leur police vient de la valeur affichée.
- La famille rendue est souvent un générique (`sans-serif`, `serif`, `monospace`) : écris-la ainsi, ne choisis pas
  une police « qui ressemble » (Arial, Helvetica…) — elle ne s'affiche pas pareil.
- `fond(pixels)` dans le relevé = la couleur de fond exacte de chaque bloc : reprends-la.
- Les boîtes sont des MESURES : place chaque élément à ces coordonnées et à ces tailles exactes.
- Les textes restent exacts au caractère près (la pipette dit si l'affichage est en majuscules par le style).
- Le comportement se découvre en ESSAYANT chaque contrôle (y compris saisies vides et invalides) : la copie doit
  produire exactement les mêmes textes après chaque action.
- Quand `recopie_comparer` dit « couleur/police différente » sur un élément : pipette sur ce même élément de
  l'original ET de ta copie, puis corrige la différence. Ne retouche pas au hasard.

## Pièges fréquents
- Un outil qui t'aide sur l'apparence ne doit pas te faire oublier le comportement : sur une copie, une fonction
  fausse coûte plus cher que dix couleurs à 1 près. Explore les états extrêmes AVANT la pipette.
- Ne fixe pas une police si l'original ne le fait pas : boutons/champs gardent la police du navigateur
  (ex. « 400 13.3333px Arial »). Le body a une marge par défaut de 8px si l'original ne la retire pas.
- Les textes générés par JavaScript (compteurs, résultats, listes) apparaissent dans le relevé : génère-les
  pareil, avec le même format de nombre (virgule/point, décimales, espaces, symbole €).
- Un élément caché au chargement (hidden, display:none) existe quand même : trouve-le dans le script ou en
  jouant les actions qui l'affichent.
- Respecte positions et tailles : écart > 8px = ✘. Vérifie largeur des conteneurs, marges, gap, padding.
- Les sélecteurs du relevé (#id, .classe) disent comment l'original est structuré : réutilise-les.
