"""Tests de l'injection d'images généralisée (17/11/2026, atelier pixel, tâche 11).

Les textes envoyés à Qwen pour les FILMS doivent rester identiques au caractère près ; les outils pixel_* reçoivent
une phrase neutre et le rappel « pixel_voir pour la revoir ». Aucune vraie image : _parties_images est simulé.

  cd ~/scripts/pilote && uv run --with pytest --python ~/scripts/pilote/.venv/bin/python pytest -q tests/test_images_generalisees.py
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

PILOTE = Path(__file__).resolve().parent.parent
if str(PILOTE) not in sys.path:
    sys.path.insert(0, str(PILOTE))

_spec = importlib.util.spec_from_file_location("runner_images_generalisees", PILOTE / "runner.py")
R = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(R)

FILM = ("🖼️ IMAGES MONTRÉES par anim_apercu_plan — regarde-les VRAIMENT avant d'agir (cohérence avec le plan précédent, "
        "personnage identique, décor, cadrage, lisibilité) :\n1. a.png")
PIXEL = ("🖼️ IMAGES MONTRÉES par pixel_dessiner — regarde-les VRAIMENT et corrige ce qui ne va pas (silhouette, couleurs, "
         "pixels isolés, lisibilité à taille réelle) :\n1. a.png")


@pytest.fixture(autouse=True)
def parties_factices(monkeypatch):
    def faux(chemins):
        return ([{"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}} for _ in chemins],
                [f"{k}. {Path(c).name}" for k, c in enumerate(chemins, 1)])
    monkeypatch.setattr(R, "_parties_images", faux)


def _trois_injections(outil: str, ctx: dict) -> list[dict]:
    msgs = []
    for k in range(3):
        ctx["images_tour"] = [{"outil": outil, "images": [f"/x/i{k}.png"]}]
        R._injecter_images(msgs, ctx)
    return msgs


def test_outil_revoir():
    assert R._outil_revoir({}) == "anim_regarder"
    assert R._outil_revoir({"pixel": True}) == "pixel_voir"


def test_texte_film_identique():
    msgs, ctx = [], {"images_tour": [{"outil": "anim_apercu_plan", "images": ["/x/a.png"]}]}
    R._injecter_images(msgs, ctx)
    assert msgs[-1]["content"][0]["text"] == FILM


def test_texte_film_images_laissees_identique():
    msgs = []
    ims = [f"/x/i{k}.png" for k in range(R.MAX_IMAGES_TOUR + 2)]
    R._injecter_images(msgs, {"images_tour": [{"outil": "anim_regarder", "images": ims}]})
    texte = msgs[-1]["content"][0]["text"]
    attendu = f"\n(2 autre(s) image(s) non jointe(s) : {', '.join(Path(i).name for i in ims[-2:])} — anim_regarder)"
    assert texte.endswith(attendu) and "cohérence avec le plan précédent" in texte


def test_texte_mixte_film_et_pixel_garde_le_texte_des_films():
    msgs = []
    R._injecter_images(msgs, {"images_tour": [{"outil": "anim_regarder", "images": ["/x/a.png"]},
                                             {"outil": "pixel_voir", "images": ["/x/b.png"]}]})
    assert "cohérence avec le plan précédent" in msgs[-1]["content"][0]["text"]


def test_rappel_film_identique():
    ctx = {}
    msgs = _trois_injections("anim_regarder", ctx)
    assert isinstance(msgs[0]["content"], str)
    assert msgs[0]["content"].endswith("\n[image retirée du contexte pour l'alléger — anim_regarder pour la revoir]")
    assert all(isinstance(m["content"], list) for m in msgs[1:])


def test_texte_pixel_neutre():
    msgs, ctx = [], {"pixel": True, "images_tour": [{"outil": "pixel_dessiner", "images": ["/x/a.png"]}]}
    R._injecter_images(msgs, ctx)
    texte = msgs[-1]["content"][0]["text"]
    assert texte == PIXEL
    assert "corrige ce qui ne va pas" in texte and "plan précédent" not in texte


def test_texte_pixel_images_laissees():
    msgs = []
    ims = [f"/x/i{k}.png" for k in range(R.MAX_IMAGES_TOUR + 1)]
    R._injecter_images(msgs, {"pixel": True, "images_tour": [{"outil": "pixel_voir", "images": ims}]})
    assert msgs[-1]["content"][0]["text"].endswith(f"non jointe(s) : {Path(ims[-1]).name} — pixel_voir)")


def test_rappel_pixel():
    ctx = {"pixel": True}
    msgs = _trois_injections("pixel_voir", ctx)
    assert msgs[0]["content"].endswith("\n[image retirée du contexte pour l'alléger — pixel_voir pour la revoir]")
