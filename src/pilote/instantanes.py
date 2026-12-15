"""Instantanés automatiques du code de Qwen (29/11/2026, demande admin : « s'il modifie son propre code, il doit faire
une copie pour pouvoir revenir en arrière »).

Avant qu'un projet soit modifié (écriture, modification, commande), une copie COMPLÈTE est prise dans
~/sauvegardes-qwen/projets/<nom>/<horodatage>/ — copie btrfs « reflink » : instantanée, ne coûte de la place que
pour ce qui change ensuite. Au plus une toutes les 10 min par projet, 30 gardées.
Revenir (depuis la console) :  bash ~/sauvegardes-qwen/projets/<nom>/restaurer.sh [horodatage]
(l'état actuel est lui-même mis de côté avant : la restauration s'annule de la même façon).
"""
from __future__ import annotations

import datetime
import shutil
import subprocess
import time
from pathlib import Path

RACINE = Path.home() / "sauvegardes-qwen" / "projets"
ECART_S = 600
GARDER = 30
RESTAURER = r'''#!/bin/bash
# Remet le projet « __NOM__ » dans l'état d'un instantané (le plus récent par défaut). À lancer depuis la console.
#   bash restaurer.sh            → liste + restaure le dernier
#   bash restaurer.sh 20261129-1630xx
set -e
ICI="$(dirname "$(readlink -f "$0")")"; PROJET="__DOSSIER__"
ls -1 "$ICI" | grep -E '^[0-9]{8}-[0-9]{6}$' | tail -10 | sed 's/^/  instantané : /'
H="${1:-$(ls -1 "$ICI" | grep -E '^[0-9]{8}-[0-9]{6}$' | tail -1)}"
[ -d "$ICI/$H" ] || { echo "instantané introuvable : $H"; exit 1; }
read -r -p "Remettre $PROJET dans l'état du $H ? [o/N] " r; [ "$r" = "o" ] || exit 0
A="$ICI/$(date +%Y%m%d-%H%M%S)"; mv "$PROJET" "$A"          # l'état actuel est gardé (restauration réversible)
cp -a --reflink=auto "$ICI/$H" "$PROJET"
echo "✅ $PROJET remis à l'état du $H (l'état d'avant la restauration est dans $A)"
'''
_dernier: dict[str, float] = {}


def prendre(dossier: Path, nom: str | None = None, force: bool = False) -> str:
    """Prend un instantané si le dernier date de plus de 10 min. Renvoie son chemin ('' si rien n'a été fait)."""
    dossier = Path(dossier).resolve()
    nom = nom or dossier.name
    if not dossier.is_dir() or (not force and time.time() - _dernier.get(nom, 0) < ECART_S):
        return ""
    d = RACINE / nom
    d.mkdir(parents=True, exist_ok=True)
    horo = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    cible = d / horo
    r = subprocess.run(["cp", "-a", "--reflink=auto", str(dossier), str(cible)], capture_output=True, text=True, timeout=600)
    if r.returncode:
        return ""
    _dernier[nom] = time.time()
    s = d / "restaurer.sh"
    s.write_text(RESTAURER.replace("__NOM__", nom).replace("__DOSSIER__", str(dossier)))
    s.chmod(0o755)
    anciens = sorted(p for p in d.iterdir() if p.is_dir() and p.name[:8].isdigit())
    for p in anciens[:-GARDER]:
        shutil.rmtree(p, ignore_errors=True)
    return str(cible)
