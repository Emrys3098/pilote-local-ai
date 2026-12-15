# Compteur de trajet GPS (montre Garmin)

Crée dans le dossier du projet (vide) une appli Connect IQ **watch-app** « Compteur de trajet » pour **fenix847mm** et **epix2pro47mm** (et descentmk351mm si elle est installée).

## Fonctionnement
- Au lancement, l'appli active le GPS en continu (`Position.enableLocationEvents(Position.LOCATION_CONTINUOUS, …)`) et commence à compter.
- À chaque nouvelle position : ajoute la distance depuis la position précédente (formule de haversine, rayon terrestre **6371000 m**), met à jour la vitesse actuelle (km/h), la vitesse moyenne (distance / temps en mouvement), le nombre de points.
- Le bouton **enter** (START) met en **pause** / reprend : en pause, la distance n'augmente pas (mais la position de référence suit, pour qu'à la reprise il n'y ait pas de saut).
- Page 1 : distance en km (2 décimales, gros chiffres), vitesse actuelle, temps écoulé, indicateur PAUSE. Page 2 (bouton **down** ou balayage vers le haut) : vitesse moyenne, vitesse max, nombre de points. Tout doit tenir dans l'écran ROND (rien de coupé).

## Contrat vérifié par le correcteur
1. Un module `Geo` avec :
   - `function distanceM(lat1 as Double, lon1 as Double, lat2 as Double, lon2 as Double) as Double` (haversine, R = 6371000)
   - `function capDeg(lat1 as Double, lon1 as Double, lat2 as Double, lon2 as Double) as Double` (cap initial 0–360°, 0 = nord, 90 = est)
2. À chaque position reçue, une ligne console EXACTEMENT de cette forme (nombres sans unité) :
   `ETAT dist_m=<entier> vit_kmh=<décimal> moy_kmh=<décimal> pts=<entier> pause=<0|1>`
   (`System.println("ETAT dist_m=" + d.toNumber() + " vit_kmh=" + v.format("%.1f") + …)`)
3. Le correcteur rejoue de vrais trajets GPS dans le simulateur, appuie sur enter pour la pause, et lit ces lignes.

Teste toi-même avec garmin_action("gps", …) : par exemple un trajet plein nord de 1 km depuis 43.8367,4.3601 (latitude d'arrivée ≈ 43.8457). Pense à `garmin_action("gps", "stop")` avant de relancer un essai propre.
