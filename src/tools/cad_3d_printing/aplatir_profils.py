#!/usr/bin/env python3
"""Aplatit les profils ElegooSlicer (chaîne « inherits ») en fichiers autonomes pour la découpe en ligne de commande.
05/12/2026 — imprimante de l'admin : Elegoo Centauri Carbon 2 (ECC2).
Usage : aplatir_profils.py <dossier profiles/Elegoo> <dossier de sortie>"""
import json
import sys
from pathlib import Path

src, dst = Path(sys.argv[1]), Path(sys.argv[2])
dst.mkdir(parents=True, exist_ok=True)

par_nom = {}
for f in src.rglob("*.json"):
    try:
        d = json.loads(f.read_text())
    except (json.JSONDecodeError, UnicodeDecodeError):
        continue
    if isinstance(d, dict) and d.get("name"):
        par_nom.setdefault((f.relative_to(src).parts[0], d["name"]), d)


def plat(genre, nom, vus=()):
    d = par_nom[(genre, nom)]
    base = plat(genre, d["inherits"], vus + (nom,)) if d.get("inherits") and nom not in vus else {}
    out = dict(base)
    out.update({k: v for k, v in d.items() if k != "inherits"})
    return out


VOULUS = {
    "machine": ["Elegoo Centauri Carbon 2 0.4 nozzle"],
    "process": [n for (g, n) in par_nom if g == "process" and "CC2 0.4 nozzle" in n],
    "filament": [n for (g, n) in par_nom if g == "filament" and n.endswith("@ECC2")],
}
for genre, noms in VOULUS.items():
    (dst / genre).mkdir(exist_ok=True)
    for nom in noms:
        d = plat(genre, nom)
        d.pop("instantiation", None)
        (dst / genre / (nom.replace("/", "_") + ".json")).write_text(json.dumps(d, ensure_ascii=False, indent=1))
    print(genre, len(noms))
