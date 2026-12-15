# Navigation vers des points (montre Garmin)

Crée dans le dossier du projet (vide) une appli Connect IQ **watch-app** « Balades Nîmes » pour **fenix847mm** et **epix2pro47mm**.

## Points (dans cet ordre)
1. Arènes — 43.8349, 4.3597
2. Maison Carrée — 43.8381, 4.3561
3. Tour Magne — 43.8433, 4.3507

## Fonctionnement
- Au lancement : un menu `WatchUi.Menu2` « Destinations » avec les 3 points (nom + distance actuelle en sous-titre si on a une position).
- Choisir un point (boutons up/down + enter, ou toucher) ouvre l'écran de navigation : nom, distance, flèche vers le point (cap absolu, nord en haut), vitesse, temps d'arrivée estimé (mm:ss).
- Arrivée quand la distance < **25 m** : vibration, message « Arrivé ! », puis la cible passe AUTOMATIQUEMENT au point suivant (après le 3e : on reste au 3e).
- Bouton **esc** depuis la navigation : retour au menu.

## Contrat vérifié par le correcteur
1. Module `Nav` : `distanceM(…) as Double` (haversine, R = 6371000), `capDeg(…) as Double` (paramètres `as Double`), et
   `function etaS(distM as Double, vitMs as Double) as Number` : −1 si vitMs < 0.3, sinon distM / vitMs arrondi à l'entier le plus proche.
2. Sur l'écran de navigation, à chaque position : `ETAT cible=<1|2|3> dist=<entier> cap=<entier> eta_s=<entier> arrive=<0|1>`
   (arrive=1 pendant l'affichage « Arrivé ! »).
3. Le correcteur choisit « Maison Carrée » avec les boutons (down puis enter), marche jusqu'à elle, et lit ces lignes.
