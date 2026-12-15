"""📡 Pilote en direct (05/12/2026) — routes lues par le panneau pilote_direct_ui.js.

Le runner de Pilote écrit ~/data/pilote_direct/<projet>.json (pilote/direct.py) pendant qu'il travaille : étape,
tour, réflexion de Qwen en train de s'écrire, actions, notes. Ici on le sert, avec l'avancement tiré de status.json.

Qui voit quoi : tout compte connecté voit les projets Pilote en cours (lecture seule ; demande de l'admin du 05/12 :
« les utilisateurs ne peuvent absolument pas suivre les projets pilote »), SAUF les projets rendus privés (bouton 🔒 du
panneau, admin ou propriétaire ; liste dans ~/data/pilote_direct/prives.json, à part de status.json que le runner
réécrit) : un projet privé n'est visible — même son nom — que par l'admin et son propriétaire.
PILOTE_DIRECT_ADMIN_SEUL=1 → tous les projets deviennent privés.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from fastapi.concurrency import run_in_threadpool

router = APIRouter()
identifier = None            # branché par orchestrator.py (_browser_user)
DOSSIER = Path.home() / "data/pilote_direct"
PROJETS = Path.home() / "workspace/projets"
RECENT_S = 6 * 3600          # un projet reste listé 6 h après sa dernière activité
EN_DIRECT_S = 120            # « en direct » si le fichier a bougé depuis moins de 2 min
# Phrase qu'Halogen AJOUTE (en anglais) quand la réflexion atteint son plafond : ce n'est pas Qwen, on la retire.
CLOTURE_HALOGEN = re.compile(r"\s*Considering the limited time by the user, I have to give the solution based on the "
                             r"thinking directly now\.?\s*")
PRIVES = DOSSIER / "prives.json"
LIGNE_PLAN = re.compile(r"^\s*- \[( |x|!)\] E\d+\b", re.M)     # même règle que common.STEP_RE de Pilote


def _nettoyer(t: str) -> str:
    return CLOTURE_HALOGEN.sub("\n", t or "").strip()


def _plan(projet: str) -> tuple[int, int, str]:
    try:
        texte = (PROJETS / projet / ".pilote/PLAN.md").read_text()
    except OSError:
        return 0, 0, ""
    etats = LIGNE_PLAN.findall(texte)
    try:
        statut = json.loads((PROJETS / projet / ".pilote/status.json").read_text()).get("statut") or ""
    except (OSError, ValueError):
        statut = ""
    return sum(1 for e in etats if e == "x"), len(etats), statut


def _prives() -> set[str]:
    try:
        return set(json.loads(PRIVES.read_text()))
    except (OSError, ValueError):
        return set()


def _uid_projet(projet: str, d: dict | None = None) -> str | None:
    if d and d.get("uid"):
        return d["uid"]
    try:
        return json.loads((PROJETS / projet / ".pilote/status.json").read_text()).get("suivi_uid")
    except (OSError, ValueError):
        return None


def _peut_cacher(projet: str, user: dict, d: dict | None = None) -> bool:
    uid = _uid_projet(projet, d)
    return user.get("role") == "admin" or bool(uid and uid == user.get("id"))


def _visible(projet: str, d: dict, user: dict, prives: set[str]) -> bool:
    if os.environ.get("PILOTE_DIRECT_ADMIN_SEUL") != "1" and projet not in prives:
        return True
    return _peut_cacher(projet, user, d)


@router.get("/pilote/direct/etat")
def pilote_direct_etat(request: Request, projet: str = "", complet: int = 0):
    try:
        user = identifier(request) if identifier else None
    except PermissionError as e:
        return JSONResponse({"erreur": str(e)}, status_code=401)
    if not user:
        return JSONResponse({"erreur": "Non connecté."}, status_code=401)
    now, out, prives = time.time(), [], _prives()
    for f in sorted(DOSSIER.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True) if DOSSIER.exists() else []:
        if f.name.startswith(".") or f == PRIVES or now - f.stat().st_mtime > RECENT_S or (projet and f.stem != projet):
            continue
        try:
            d = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if not _visible(f.stem, d, user, prives):
            continue
        faites, total, statut = _plan(f.stem)
        item = {"projet": f.stem, "statut": statut, "prive": f.stem in prives,
                "peut_cacher": _peut_cacher(f.stem, user, d), "etapes_faites": faites, "etapes_total": total,
                "en_direct": now - f.stat().st_mtime < EN_DIRECT_S and not d.get("fini"),
                **{k: d.get(k) for k in ("etape", "titre", "tour", "tours_max", "niveau", "essai", "phase", "langue",
                                         "debut_etape", "maj", "fini")}}
        c = d.get("en_cours") or {}
        item["en_cours"] = {"reflexion": _nettoyer(c.get("reflexion"))[-9000:], "reponse": (c.get("reponse") or "")[-3000:],
                            "debut": c.get("debut")}
        fil = d.get("fil") or []
        if not complet:
            fil = fil[-40:]
        item["fil"] = [{**e, "texte": _nettoyer(e.get("texte")) if e.get("type") == "reflexion" else e.get("texte")}
                       for e in fil]
        out.append(item)
    return JSONResponse({"projets": out, "t": now}, headers={"Cache-Control": "no-store"})


@router.post("/pilote/direct/prive")
async def pilote_direct_prive(request: Request):
    """{projet, prive: bool} — rend un projet privé (caché aux autres comptes) ou à nouveau visible. Admin ou propriétaire."""
    try:
        user = await run_in_threadpool(identifier, request) if identifier else None
    except PermissionError as e:
        return JSONResponse({"erreur": str(e)}, status_code=401)
    if not user:
        return JSONResponse({"erreur": "Non connecté."}, status_code=401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    projet = str(body.get("projet") or "")
    if not re.fullmatch(r"[\w.-]{1,120}", projet) or not (PROJETS / projet).is_dir():
        return JSONResponse({"erreur": "Projet inconnu."}, status_code=404)
    try:
        d = json.loads((DOSSIER / f"{projet}.json").read_text())
    except (OSError, ValueError):
        d = None
    if not _peut_cacher(projet, user, d):
        return JSONResponse({"erreur": "Seuls l'administrateur et le propriétaire du projet peuvent le cacher."}, status_code=403)
    prives = _prives()
    (prives.add if body.get("prive") else prives.discard)(projet)
    DOSSIER.mkdir(parents=True, exist_ok=True)
    tmp = PRIVES.with_suffix(".tmp")
    tmp.write_text(json.dumps(sorted(prives), ensure_ascii=False, indent=1))
    os.replace(tmp, PRIVES)
    return JSONResponse({"ok": True, "projet": projet, "prive": projet in prives})
