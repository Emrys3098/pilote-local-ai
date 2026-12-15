# Petite appli tactile complète (montre Garmin)

Crée dans le dossier du projet (vide) une appli Connect IQ **watch-app** « Pave » pour **descentmk351mm** et **descentmk343mm**
(écrans ronds, TACTILES, 5 boutons). Elle doit être utilisable au poignet : aux boutons ET au doigt, et on doit pouvoir la QUITTER.

## Écrans
1. **Accueil** : une liste de 3 lignes « Pavé », « Historique », « Aide ». La ligne 0 est en surbrillance au démarrage.
   up/down déplacent la surbrillance, START (enter) ouvre la ligne surlignée, **toucher une ligne ouvre CETTE ligne**.
2. **Pavé** : une saisie en haut, puis un pavé de 12 touches « 1 »…« 9 », « C », « 0 », « OK ».
   **Toucher une touche tape CETTE touche.** up/down déplacent une touche en surbrillance, START tape la touche surlignée.
   « C » efface la saisie, « OK » ajoute la saisie au total puis la vide. La saisie a au plus 6 chiffres.
3. **Historique** : affiche le total. **Aide** : 2 lignes d'aide.
- BACK depuis Pavé / Historique / Aide → Accueil. **BACK depuis l'Accueil → l'appli se FERME.**
- **Icône** : un logo dessiné pour cette appli (pas l'icône générique), PNG à la taille launcherIcon des montres.

## Contrat vérifié par le correcteur
1. Module `Saisie` :
   - `ajouter(buf as String, touche as String) as String` : chiffre → ajouté (si < 6 chiffres), « C » → "", autre → buf inchangé ;
   - `zoneSous(zones as Array, x as Number, y as Number) as Number` : zones = tableau de [x, y, l, h] ; renvoie l'indice de la
     PREMIÈRE zone qui contient (x, y) (bords inclus à gauche/en haut, exclus à droite/en bas), sinon -1.
2. À CHAQUE dessin (onUpdate), dans la console :
   - `ECRAN <accueil|pave|historique|aide>`
   - une ligne `ZONE <nom> <x> <y> <l> <h>` par élément touchable, aux coordonnées RÉELLES dessinées :
     accueil → `ligne_0`, `ligne_1`, `ligne_2` ; pavé → `touche_1` … `touche_9`, `touche_C`, `touche_0`, `touche_OK`.
3. Après chaque touche tapée (doigt ou START) : `ETAT saisie=<chiffres ou vide> total=<entier>`.
4. Juste avant de laisser le système fermer l'appli : `SORTIE`.
Le correcteur touche l'écran au CENTRE des zones annoncées, appuie sur les boutons, et lit ces lignes.
