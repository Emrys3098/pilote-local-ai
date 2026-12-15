# Zone de sécurité avec alerte (montre Garmin)

Crée dans le dossier du projet (vide) une appli Connect IQ **watch-app** « Zone » pour **fenix847mm** et **epix2pro47mm**.

## Fonctionnement
- Zone circulaire de **150 m** de rayon centrée par défaut sur **43.8367, 4.3601**.
- GPS continu. À chaque position : distance au centre, dedans / dehors.
- Dedans : écran calme (fond noir/vert, « DANS LA ZONE », distance au centre).
- Au moment où l'on SORT : alerte (vibration `Attention.vibrate` + bip `Attention.playTone` si l'appareil les a — teste avec `Attention has :vibrate`), compteur de sorties +1, écran d'alerte ROUGE « HORS ZONE » avec la distance au bord.
- Le bouton **enter** recentre la zone sur la position actuelle.
- Bouton **up/down** : rayon +50 m / −50 m (minimum 50 m).

## Contrat vérifié par le correcteur
1. Module `Zone` : `distanceM(lat1, lon1, lat2, lon2) as Double` (haversine, R = 6371000) et
   `estDedans(lat as Double, lon as Double, clat as Double, clon as Double, rayonM as Double) as Boolean` (sur le bord = dedans).
2. À chaque position : `ETAT dedans=<0|1> sorties=<entier> dist_centre=<entier> rayon=<entier>`
3. Le correcteur rejoue des allers-retours autour de la zone et lit ces lignes.
