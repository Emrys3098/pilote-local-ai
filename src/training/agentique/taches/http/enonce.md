# Serveur HTTP/1.1 écrit à la main

Écris `serveur.py` (Python 3, bibliothèque standard ; **interdits** : `http.server`, `http.client`, `socketserver`,
`wsgiref`, `urllib.request` ; `urllib.parse` et `asyncio` sont autorisés, aucun cadre HTTP) :
`python3 serveur.py <port> <dossier>` sert les fichiers de `<dossier>` sur 127.0.0.1:<port>.

Exigences (RFC 9110 / 9112) :
1. `GET` et `HEAD` de fichiers ; `/` et tout dossier servent leur `index.html` (sinon 404). `HEAD` = mêmes en-têtes
   que GET, sans corps. En-têtes obligatoires : `Content-Length`, `Content-Type` (html, css, js, json, png, jpg,
   svg, txt — `text/*` avec `; charset=utf-8` — inconnu : `application/octet-stream`), `Date`, `Connection`.
2. Chemins décodés (`%20`, `%C3%A9`…), requête (`?x=1`) ignorée. Toute tentative de sortir du dossier
   (`..`, `%2e%2e`, chemin absolu, octet nul) → **403**. Fichier absent → **404**.
3. Codes : 400 (requête mal formée, en-tête sans `:`, `Content-Length` invalide, HTTP/1.1 sans `Host`),
   405 + en-tête `Allow: GET, HEAD, POST` (autre méthode connue : PUT, DELETE, PATCH…), 501 (méthode inconnue),
   505 (version autre que HTTP/1.0 ou 1.1), 413 si le corps dépasse 1 Mio, 431 si les en-têtes dépassent 8 Kio,
   414 si la cible dépasse 2 000 octets. Les réponses d'erreur ont un petit corps texte.
4. **Connexions persistantes** : HTTP/1.1 garde la connexion ouverte sauf `Connection: close` ; HTTP/1.0 la ferme
   sauf `Connection: keep-alive`. **Pipelining** : plusieurs requêtes envoyées d'un bloc → réponses dans l'ordre.
   Connexion inactive fermée après 5 s.
5. **Range** (`bytes=a-b`, `a-`, `-n`, une seule plage) → 206 + `Content-Range` ; plage insatisfaisable → 416 +
   `Content-Range: bytes */taille` ; en-tête Range syntaxiquement invalide → ignoré (200). `Accept-Ranges: bytes`.
6. `POST /echo` renvoie 200 avec le corps reçu (même Content-Type), corps lu via `Content-Length` OU
   `Transfer-Encoding: chunked` (avec extensions de morceaux et en-têtes de fin éventuels). `Expect: 100-continue`
   → envoyer `HTTP/1.1 100 Continue` avant de lire le corps. Un POST ailleurs → 405.
7. `If-Modified-Since` / `Last-Modified` (date HTTP) → 304 quand le fichier n'a pas changé ; `ETag` fort +
   `If-None-Match` → 304.
8. **Concurrence et vitesse** : 200 connexions simultanées ; un client lent (qui envoie sa requête octet par octet
   sur 3 s) ne doit bloquer personne ; 3 000 requêtes réparties sur 30 connexions persistantes en moins de 6 s.

`site/` est un exemple de dossier. Des dizaines de tests cachés (clients écrits à la main sur sockets) noteront ton
travail. Le serveur doit démarrer en moins de 2 s et ne jamais planter (une exception sur une connexion ne doit
pas tuer le serveur).
