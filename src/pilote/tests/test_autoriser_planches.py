"""Tests de pilote_autoriser_planches (17/11/2026, atelier pixel, tâche 13).

Racine de projets temporaire (common.PROJECTS_ROOT monkeypatché), notification simulée (aucun ntfy envoyé).

  cd ~/scripts/pilote && uv run --with pytest --python ~/scripts/pilote/.venv/bin/python pytest -q tests/test_autoriser_planches.py
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

PILOTE = Path(__file__).resolve().parent.parent
if str(PILOTE) not in sys.path:
    sys.path.insert(0, str(PILOTE))

import common  # noqa: E402
import pilote_mcp as PM  # noqa: E402

NOM, NOM_FILM = "planches-t", "planches-film-t"


@pytest.fixture
def notifs(monkeypatch):
    # subprocess.run est partagé (git de common) : seule la notification est interceptée, le reste passe au vrai run.
    appels, vrai_run = [], subprocess.run

    def faux_run(cmd, *a, **k):
        if isinstance(cmd, list) and str(cmd[0]).endswith("notif_admin.sh"):
            appels.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return vrai_run(cmd, *a, **k)
    monkeypatch.setattr(PM.subprocess, "run", faux_run)
    return appels


@pytest.fixture
def projets(tmp_path, monkeypatch, notifs):
    racine = tmp_path / "projets"
    racine.mkdir()
    monkeypatch.setattr(common, "PROJECTS_ROOT", racine)
    monkeypatch.setattr(PM, "PLANCHES_DIR", tmp_path / "etat" / "planches")   # 17/11/2026 (correction 1)
    common.create_project(NOM, "Une calculatrice.", "petit")
    common.create_project(NOM_FILM, "Un film.", "petit")
    st = common.load_status(NOM_FILM)
    st["animation"] = True
    common.save_status(NOM_FILM, st)
    return racine


def _autorisation(nom: str) -> Path:
    return PM.PLANCHES_DIR / f"{nom}.json"


def _activation(nom: str) -> Path:
    return common.pilot_path(nom, "atelier_pixel.json")


def test_oui(projets, notifs):
    avant = common.pilot_path(NOM, "status.json").read_bytes()
    out = PM.pilote_autoriser_planches(NOM, True)
    d = json.loads(_autorisation(NOM).read_text(encoding="utf-8"))
    assert d["planches"] is True and d["par"] == "chat (admin)" and len(d["le"]) == 16
    act = json.loads(_activation(NOM).read_text(encoding="utf-8"))
    assert act["actif"] is True and "planches" not in act                   # activation seulement, hors autorisation
    assert common.project_dir(NOM) not in _autorisation(NOM).parents
    assert out.startswith("✅") and "autorisées" in out
    assert common.pilot_path(NOM, "status.json").read_bytes() == avant
    assert "planches pixel" in common.pilot_path(NOM, "JOURNAL.md").read_text(encoding="utf-8")
    assert notifs and notifs[0][1:] == ["Pilote — planches pixel", f"{NOM} : autorisées"]
    assert notifs[0][0].endswith("ai_orchestrator/notif_admin.sh")


def test_non(projets, notifs):
    avant = common.pilot_path(NOM, "status.json").read_bytes()
    out = PM.pilote_autoriser_planches(NOM, False)
    assert json.loads(_autorisation(NOM).read_text(encoding="utf-8"))["planches"] is False
    assert "refusées" in out and notifs[0][2] == f"{NOM} : refusées"
    assert common.pilot_path(NOM, "status.json").read_bytes() == avant


def test_film_refuse(projets, notifs):
    out = PM.pilote_autoriser_planches(NOM_FILM, True)
    assert out.startswith("Refusé") and not _autorisation(NOM_FILM).exists() and not notifs
    assert not _activation(NOM_FILM).exists()


def test_inconnu(projets, notifs):
    out = PM.pilote_autoriser_planches("nexiste-pas", True)
    assert "introuvable" in out and NOM in out and not notifs


def test_notification_en_echec_ignoree(projets, monkeypatch):
    vrai_run = PM.subprocess.run

    def casse(cmd, *a, **k):
        if isinstance(cmd, list) and str(cmd[0]).endswith("notif_admin.sh"):
            raise OSError("ntfy injoignable")
        return vrai_run(cmd, *a, **k)
    monkeypatch.setattr(PM.subprocess, "run", casse)
    assert PM.pilote_autoriser_planches(NOM, True).startswith("✅")
    assert json.loads(_autorisation(NOM).read_text(encoding="utf-8"))["planches"] is True


# 17/11/2026 (correction 1)
@pytest.mark.parametrize("nom", ["../evil", "Majuscules", "", "a b", "x" * 80])
def test_nom_invalide(projets, notifs, nom):
    out = PM.pilote_autoriser_planches(nom, True)
    assert "introuvable" in out and NOM in out and not notifs


def test_meme_chemin_que_l_atelier():
    sys.path.append(str(Path.home() / "scripts/atelier_pixel"))
    import pilote_pixel  # noqa: PLC0415
    assert PM.PLANCHES_DIR == pilote_pixel.DOSSIER_PLANCHES
    assert pilote_pixel.fichier_planches("x") == PM.PLANCHES_DIR / "x.json"
