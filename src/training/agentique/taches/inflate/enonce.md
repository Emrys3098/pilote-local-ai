# Décompresseur DEFLATE écrit à la main

Écris `inflate.py` (Python 3, bibliothèque standard seulement) qui expose :

```python
def decompresser(donnees: bytes) -> bytes
```

- Il reconnaît seul le format : flux **zlib** (RFC 1950, y compris avec dictionnaire prédéfini absent) ou
  **gzip** (RFC 1952, plusieurs membres concaténés possibles, champs FEXTRA / FNAME / FCOMMENT / FHCRC).
- Il implémente **entièrement** DEFLATE (RFC 1951) : blocs stockés, Huffman fixe, Huffman dynamique, distances
  jusqu'à 32 Kio, recopies qui se chevauchent.
- Il vérifie les sommes : Adler-32 (zlib), CRC-32 et ISIZE (gzip). Toute donnée corrompue, tronquée ou invalide
  lève `ValueError` (jamais une autre exception, jamais de boucle infinie).
- **Interdit** d'importer `zlib`, `gzip`, `bz2`, `lzma`, `zipfile`, `tarfile`, `binascii`, `shutil`, `subprocess`,
  `ctypes`, ou d'appeler un programme externe : tout doit être écrit à la main.
- Ligne de commande : `python3 inflate.py entree sortie`.
- **Performance** : 4 Mio de sortie en moins de 15 s sur cette machine (CPython). Optimise (tables de décodage).

`tests_visibles.py` donne quelques cas ; des tests cachés bien plus nombreux (tous les niveaux de compression,
données aléatoires et répétitives, très gros fichiers, flux corrompus) noteront ton travail.
Tu peux te servir de `zlib` DANS TES TESTS seulement (pas dans inflate.py) pour fabriquer des données.
