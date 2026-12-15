"""📡 Pilote en direct (05/12/2026) — ce que fait Pilote, au fil de l'eau, pour la page « Pilote en direct ».

Le runner appelle ces fonctions ; ici on tient l'état et on l'écrit (au plus ~1 fois par seconde, écriture atomique)
dans ~/data/pilote_direct/<projet>.json. L'orchestrateur sert la page qui relit ce fichier. Rien ici ne doit jamais
faire échouer une étape : toutes les fonctions avalent leurs erreurs.

Langue : la réflexion de Qwen est AMORCÉE dans la langue du propriétaire du projet (FR par défaut, EN si son compte
est réglé en anglais dans 🌐) — une consigne écrite ne suffit pas, l'amorce marche (mesuré le 05/12).
"""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
import time
from pathlib import Path

DOSSIER = Path.home() / "data/pilote_direct"
LANGUES = Path.home() / "scripts/ai_orchestrator/i18n/langues.json"
WEBUI_DB = Path.home() / "data/open-webui/webui.db"
AMORCES = {"fr": "Réflexion (en français) :\n", "en": "Reasoning (in English):\n"}
ACTIF = os.environ.get("PILOTE_DIRECT", "1") == "1"
LANGUE_ACTIVE = os.environ.get("PILOTE_REFLEXION_LANGUE", "1") == "1"
MAX_FIL = 80             # événements gardés (réflexions terminées, actions, notes)
MAX_REFLEXION = 12000    # caractères gardés par réflexion terminée (la fin, la plus utile)
INTERVALLE = 0.8         # s entre deux écritures pendant le flux

_verrou = threading.Lock()
_etat: dict = {}
_dernier_ecrit = 0.0
_fil_principal: int | None = None   # seul le fil de l'étape écrit le flux (pas les rédacteurs de la répartition)


def _mien() -> bool:
    return _fil_principal is None or threading.get_ident() == _fil_principal


def _ecrire(force: bool = False) -> None:
    global _dernier_ecrit
    if not ACTIF or not _etat.get("projet") or "pytest" in __import__("sys").modules:   # jamais pendant les tests
        return
    now = time.time()
    if not force and now - _dernier_ecrit < INTERVALLE:
        return
    _dernier_ecrit = now
    try:
        DOSSIER.mkdir(parents=True, exist_ok=True)
        _etat["maj"] = now
        f = DOSSIER / f"{_etat['projet']}.json"
        fd, tmp = tempfile.mkstemp(dir=DOSSIER, prefix=".tmp-")
        with os.fdopen(fd, "w") as h:
            json.dump(_etat, h, ensure_ascii=False)
        os.replace(tmp, f)
    except Exception:  # noqa: BLE001
        pass


def _ajouter(evt: dict) -> None:
    fil = _etat.setdefault("fil", [])
    fil.append({"t": time.time(), **evt})
    del fil[:-MAX_FIL]


def langue(status: dict | None) -> str:
    """Langue du propriétaire du projet : compte de suivi (suivi_uid) → e-mail → réglage 🌐 ; sinon réglage machine."""
    try:
        prefs = json.loads(LANGUES.read_text())
    except Exception:  # noqa: BLE001
        prefs = {}
    defaut = prefs.get("", "fr")
    uid = (status or {}).get("suivi_uid")
    if uid:
        try:
            db = sqlite3.connect(f"file:{WEBUI_DB}?mode=ro", uri=True, timeout=5)
            row = db.execute("select email from user where id=?", (uid,)).fetchone()
            db.close()
            if row:
                return prefs.get(row[0].lower(), defaut)
        except Exception:  # noqa: BLE001
            pass
    return defaut if defaut in AMORCES else "fr"


def amorce(lang: str) -> str | None:
    return AMORCES.get(lang) if LANGUE_ACTIVE else None


def debut_etape(projet: str, sid: str, titre: str, status: dict | None, avancement: str = "") -> None:
    global _fil_principal
    _fil_principal = threading.get_ident()
    with _verrou:
        try:   # le fil continue d'une étape à l'autre (copié AVANT de vider l'état)
            ancien_fil = list((json.loads((DOSSIER / f"{projet}.json").read_text()) if _etat.get("projet") != projet
                               else _etat).get("fil") or [])
        except Exception:  # noqa: BLE001
            ancien_fil = []
        _etat.clear()
        _etat.update(projet=projet, uid=(status or {}).get("suivi_uid"), langue=langue(status), etape=sid, titre=titre,
                     avancement=avancement, debut_etape=time.time(), tour=0, tours_max=0, niveau="", phase="démarrage",
                     en_cours={"reflexion": "", "reponse": ""}, fil=ancien_fil[-MAX_FIL:], fini=False)
        _ajouter({"type": "etape", "texte": f"{sid} — {titre}"})
        _ecrire(force=True)


def tour(n: int, n_max: int, niveau: str, essai: int = 0) -> None:
    with _verrou:
        _etat.update(tour=n, tours_max=n_max, niveau=niveau, essai=essai)
        _ecrire()


def debut_reponse() -> None:
    if not _mien():
        return
    with _verrou:
        _etat["phase"] = "réflexion"
        _etat["en_cours"] = {"reflexion": "", "reponse": "", "debut": time.time()}
        _ecrire(force=True)


def flux(reflexion: str = "", reponse: str = "") -> None:
    if not (reflexion or reponse) or not _mien():
        return
    with _verrou:
        c = _etat.setdefault("en_cours", {"reflexion": "", "reponse": ""})
        if reflexion:
            c["reflexion"] = (c.get("reflexion") or "") + reflexion
        if reponse:
            c["reponse"] = (c.get("reponse") or "") + reponse
            _etat["phase"] = "écriture"
        _ecrire()


def fin_reponse(outils: list[str] | None = None) -> None:
    if not _mien():
        return
    with _verrou:
        c = _etat.get("en_cours") or {}
        r = (c.get("reflexion") or "").strip()
        if r:
            _ajouter({"type": "reflexion", "tour": _etat.get("tour"), "texte": r[-MAX_REFLEXION:],
                      "coupe": len(r) > MAX_REFLEXION, "duree": round(time.time() - (c.get("debut") or time.time()))})
        rep = (c.get("reponse") or "").strip()
        if rep:
            _ajouter({"type": "message", "texte": rep[-4000:]})
        _etat["en_cours"] = {"reflexion": "", "reponse": ""}
        _etat["phase"] = "actions" if outils else "attente"
        if outils:
            _etat["outils_annonces"] = outils
        _ecrire(force=True)


def action(texte: str) -> None:
    with _verrou:
        _ajouter({"type": "action", "texte": texte[:300]})
        _ecrire()


def note(texte: str) -> None:
    with _verrou:
        _ajouter({"type": "note", "texte": texte[:1500]})
        _ecrire(force=True)


def fin_etape(resultat: str) -> None:
    with _verrou:
        if not _etat.get("projet"):
            return
        _ajouter({"type": "fin", "texte": resultat[:300]})
        _etat.update(phase="entre deux étapes", fini=True, en_cours={"reflexion": "", "reponse": ""})
        _ecrire(force=True)
