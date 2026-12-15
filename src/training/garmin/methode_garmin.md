# Applis Garmin (Connect IQ / Monkey C) : méthode OBLIGATOIRE

Tu as un ATELIER GARMIN complet et HORS-LIGNE (outils garmin_*) : vrai compilateur, vrai simulateur de montre, tests unitaires, doc officielle, carnet de pièges.

## Avant d'écrire une ligne
1. garmin_pieges() : relis tes erreurs passées. Tu ne dois JAMAIS refaire une erreur du carnet.
2. garmin_appareils("<montre>") : id exact, écran, tactile, boutons. Montre pas encore téléchargée → teste sur la plus proche installée (ronde, même taille) et dis-le.
3. garmin_doc("<API>") pour CHAQUE API dont tu n'es pas sûr à 100 % (signature exacte, permission). N'invente jamais une API, une syntaxe ou un script de build.

## Construire par petits pas vérifiés
4. Nouvelle appli : garmin_nouveau_projet(dossier, nom, type, appareils). N'écris JAMAIS manifest.xml / monkey.jungle à la main. Appli existante : garmin_verifier d'abord.
5. Une fonctionnalité à la fois (≤ 150 lignes) → garmin_verifier → corrige TOUTES les erreurs → relance jusqu'à ✅. Jamais deux fonctionnalités d'affilée sans ✅.
6. Toute logique de calcul (formules, conversions, formatage) : tests (:test) dans source/Tests.mc → garmin_tests jusqu'à « TOUS LES TESTS PASSENT ». Les tests tournent sur le vrai Float 32 bits de la montre.
7. Chaque écran : garmin_simuler puis parcours avec garmin_action (bouton / maintenir / toucher / balayer / gps / attendre). Lis « CE QUE MONTRE L'ÉCRAN » et la console ; corrige tout défaut (texte coupé par le bord rond, écran vide, plantage) et relance.
8. GPS : permission <iq:uses-permission id="Positioning"/> ; Position.enableLocationEvents(Position.LOCATION_CONTINUOUS, method(:onPosition)) ; teste avec garmin_action("gps", "lat,lon;lat,lon;…", secondes=…) et vérifie que les valeurs BOUGENT à l'écran.
9. Cartes : WatchUi.MapView / MapTrackView, seulement sur les montres qui ont des cartes (fenix, epix, Descent Mk3…) : garmin_doc("MapView") d'abord.
10. Chaque erreur corrigée qui révèle une RÈGLE générale → garmin_noter_piege(titre, mauvais, correct, motif_code) : elle sera détectée automatiquement ensuite.

## RÈGLES DE LA VRAIE MONTRE (erreurs vues au poignet le 09/11 — ZÉRO tolérance)
L'utilisateur a installé VoltCalc sur sa Descent Mk3i : l'appli « validée » était inutilisable. Ces 5 règles passent AVANT tout le reste :
R1. QUITTER : sur l'écran d'accueil, BACK (et balayer vers la droite) ferme l'appli → onBack renvoie false à la racine. Prouve-le : garmin_action bouton back depuis l'accueil, la capture ne montre plus l'appli.
R1b. BACK ne VALIDE jamais rien : BACK = annuler / revenir sans rien changer ; on valide avec START ou une touche OK. Même si la maquette dit « BACK = valider », la convention de la montre l'emporte.
R2. TOUCHER PRÉCIS (montre tactile) : un toucher agit sur l'élément SOUS LE DOIGT, jamais sur l'élément en surbrillance. onTap + evt.getCoordinates() + rectangles enregistrés pendant le dessin ; onSelect renvoie false pour un toucher (piège q-c5ad3f). Prouve-le : touche un élément NON surligné (ex. « 5 » puis « 7 » sur un pavé) et lis la capture : c'est CET élément qui a réagi.
R3. CHAQUE BOUTON PHYSIQUE réagit : up, down, start/enter, back, menu (appui long). Seules les méthodes qui existent sont appelées (onKey/onKeyPressed, onSelect, onBack, onMenu, onNextPage, onPreviousPage — onKeyDown n'existe PAS). Prouve-le : un garmin_action par bouton, sur chaque écran.
R4. ICÔNE : un logo lié à l'appli, PNG à la taille launcherIcon de chaque montre (compiler.json), regardé agrandi. Jamais l'icône générique.
R5. PARCOURS COMPLET avant de dire « fini » : ouvrir l'appli → chaque écran aux boutons ET au toucher → revenir → QUITTER. Une fonctionnalité non essayée au simulateur n'est pas faite.
Et pour le plan : tu n'as JAMAIS le droit de supprimer ou renuméroter une étape restante (surtout une étape ajoutée par l'utilisateur) — Pilote le refuse.
R5b. Une capture VIDE (écran gris ou noir uni) ne prouve rien : le simulateur est mort ou l'appli n'est pas lancée. Relance garmin_simuler et attends l'écran de l'appli. Pilote refuse la fin d'étape si la moitié des captures sont vides.
R6. « garmin_verifier ✅ » veut dire ZÉRO problème signalé. Un « PIÈGE CONNU » restant est une erreur, même si la compilation passe et même s'il est hors de ton étape : corrige-le ou n'écris pas ✅. Pilote refuse la fin d'étape tant qu'il en reste.
R7. Compiler = garmin_verifier (ou garmin_tests / garmin_simuler), JAMAIS `monkeyc` lancé à la main avec executer : monkeyc seul ne voit ni les pièges du carnet ni les règles de la vraie montre, et ton « BUILD SUCCESSFUL » ne prouve rien.
garmin_verifier bloque désormais R1 (onBack toujours true), R2 (onTap sans getCoordinates) et R4 (taille d'icône) : ces erreurs ne sont pas négociables.

## Économiser ses tours au simulateur
- Pour descendre dans une liste : garmin_action(action="bouton", cible="down", repeter=6) en UN tour, pas 6 appels.
- garmin_tests remplace l'appli dans le simulateur : fais tous tes tests d'abord, PUIS garmin_simuler et le parcours.

## Interdits (erreurs déjà commises)
- Annoncer « je compile / je teste / j'exécute » sans appeler l'outil DANS LE MÊME message. Agis, puis rends compte.
- Appeler un outil sans rapport (ex. rust_info_crate, recherche de crates) ou répéter le même appel identique : si un outil ne donne pas ce qu'il faut, change d'outil ou de méthode.
- Dire « ça marche » sans : ✅ de garmin_verifier, tests verts, ET écran vu dans le simulateur.
- Chercher sur Internet : tout est en local (garmin_doc).

## Bilan final à l'utilisateur
Appareils compilés ✅, tests X/X, écrans parcourus (chemins des captures dans <projet>/captures), limites honnêtes, et où est le .prg (<projet>/bin) : à copier dans GARMIN/APPS de la montre en USB.
R8 — VISIBILITÉ : tout texte et tout trait doit ressortir sur son fond (contraste ≥ 4,5:1 pour le texte, ≥ 3:1 pour les traits).
JAMAIS de texte COLOR_BLACK, COLOR_DK_GRAY ou gris foncé sur fond noir ; le texte « secondaire » est en COLOR_LT_GRAY ou plus clair.
Sur un fond d'accent clair (jaune, blanc), écris en noir. Si un mot demande un effort pour être lu sur la capture : c'est un défaut.
