# Retour au point de départ (montre Garmin)

Crée dans le dossier du projet (vide) une appli Connect IQ **watch-app** « Retour départ » pour **fenix847mm** et **epix2pro47mm**.

## Fonctionnement
- GPS continu dès le lancement. Le PREMIER point reçu devient le point de départ.
- Affiche en permanence : une grande **flèche** (dessinée avec `dc.fillPolygon`) qui pointe vers le départ **par rapport au sens de marche**, la distance au départ (m ou km selon la valeur), et le cap absolu vers le départ.
- Sens de marche (`cap_route`) : cap entre les deux dernières positions distantes d'au moins 3 m (garde la dernière valeur sinon).
- Flèche relative = (cap_depart − cap_route + 360) mod 360 : 0 = tout droit, 90 = à droite, 180 = derrière.
- Le bouton **enter** redéfinit le départ sur la position actuelle.
- Rien ne doit être coupé par l'écran rond.

## Contrat vérifié par le correcteur
1. Module `Nav` : `distanceM(lat1, lon1, lat2, lon2) as Double` (haversine, R = 6371000) et `capDeg(lat1, lon1, lat2, lon2) as Double` (0–360, 0 = nord, 90 = est) — paramètres `as Double`.
2. Module `Nav` : `function flecheDeg(capDepart as Double, capRoute as Double) as Double` (résultat dans [0, 360)).
3. À chaque position : `ETAT dist_depart=<entier> cap_depart=<entier> cap_route=<entier> fleche=<entier>`
4. Le correcteur rejoue un trajet (nord puis est), appuie sur enter, et lit ces lignes.
