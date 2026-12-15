"""Tâches de fond de la reco navale (téléchargement, empreintes, annotation) : lancées par systemd-run (survivent aux
redémarrages des services), état dans $RECO_DONNEES/taches/<id>.json."""
from __future__ import annotations

import json
import subprocess
import sys
import time
import uuid
from pathlib import Path

import base as B

PY_OUTILS = "/home/user/scripts/atelier_pixel/.venv/bin/python"     # mcp, numpy, PIL
PY_TORCH = "/home/user/ComfyUI/.venv/bin/python"                    # torch ROCm + transformers (empreintes)


def ecrire(tid: str, **champs) -> dict:
    f = B.TACHES / f"{tid}.json"
    d = json.loads(f.read_text()) if f.exists() else {"id": tid, "debut": B.maintenant()}
    d.update(champs, maj=B.maintenant())
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1))
    tmp.replace(f)
    return d


def lire(tid: str) -> dict | None:
    f = B.TACHES / f"{tid}.json"
    return json.loads(f.read_text()) if f.exists() else None


def toutes(n: int = 15) -> list[dict]:
    fs = sorted(B.TACHES.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:n]
    return [json.loads(f.read_text()) for f in fs]


def en_cours(type_: str) -> list[dict]:
    return [t for t in toutes(50) if t.get("type") == type_ and t.get("etat") in ("en attente", "en cours", "pause")]


def lancer(type_: str, script: str, args: list[str], python: str = PY_OUTILS, **infos) -> dict:
    tid = f"{type_}-{time.strftime('%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"
    ecrire(tid, type=type_, etat="en attente", **infos)
    subprocess.run(["systemd-run", "--user", "--collect", "--quiet", f"--unit=reco-{tid}", "-p", "Nice=12",
                    f"--working-directory={B.ICI}", f"--setenv=RECO_DONNEES={B.DONNEES}",
                    python, "-I", str(B.ICI / script), tid, *args], check=True)
    return lire(tid)


def ia_occupee() -> list[str]:
    """Même règle que la file d'indexation de l'écran 🕘 Travaux : on s'efface dès que quelqu'un utilise l'IA."""
    sys.path.insert(0, "/home/user/scripts/travaux")
    try:
        import travaux as T
        occ = T.occupation()
        if not T.dans_creneau(cle="indexation"):
            occ = occ + ["hors du créneau (règle « Quand ? » de l'indexation)"]
        return occ
    except Exception:  # noqa: BLE001
        return []
