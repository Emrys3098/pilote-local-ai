"""Tests du câblage de l'atelier pixel dans le runner (17/11/2026, tâche 12).

Projets JETABLES dans une racine temporaire (common.PROJECTS_ROOT monkeypatché : rien dans ~/workspace/projets),
aperçus de l'atelier redirigés vers tmp_path. atelier.executer est simulé, sauf pour un vrai pixel_dessiner (rendu
local, aucune génération). Aucun appel à Halogen, Création ni Ollama.

  cd ~/scripts/pilote && uv run --with pytest --python ~/scripts/pilote/.venv/bin/python pytest -q tests/test_atelier_pixel_runner.py
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

PILOTE = Path(__file__).resolve().parent.parent
if str(PILOTE) not in sys.path:
    sys.path.insert(0, str(PILOTE))

import common  # noqa: E402

_spec = importlib.util.spec_from_file_location("runner_atelier_pixel", PILOTE / "runner.py")
R = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(R)
PX = R.PX
import atelier  # noqa: E402  (ajouté à sys.path par le runner)
import rendu  # noqa: E402

NOM, NOM_FILM, NOM_CALC = "pixel-jeu-t", "pixel-film-t", "pixel-calc-t"


@pytest.fixture
def racine(tmp_path, monkeypatch):
    projets = tmp_path / "projets"
    projets.mkdir()
    monkeypatch.setattr(common, "PROJECTS_ROOT", projets)
    monkeypatch.setattr(common, "BACKUP_ROOT", projets / ".sauvegardes")
    monkeypatch.setattr(R, "BACKUP_ROOT", projets / ".sauvegardes")
    monkeypatch.setattr(rendu, "APERCUS", tmp_path / "apercus")
    monkeypatch.setattr(PX, "DOSSIER_PLANCHES", tmp_path / "etat" / "planches")   # 17/11/2026 (correction 1)
    return projets


def _creer(nom: str, objectif: str, **status) -> Path:
    common.create_project(nom, objectif, "petit")
    if status:
        st = common.load_status(nom)
        st.update(status)
        common.save_status(nom, st)
    return common.project_dir(nom)


@pytest.fixture
def projet_jeu(racine):
    return _creer(NOM, "Créer un jeu de plateformes en canvas.")


@pytest.fixture
def projet_film(racine):
    return _creer(NOM_FILM, "Un film avec des personnages animés et un jeu de lumière.", animation=True)


@pytest.fixture
def projet_calc(racine):
    return _creer(NOM_CALC, "Une calculatrice.")


@pytest.fixture
def executer_simule(monkeypatch):
    appels = []

    def faux(fn, args, espace):
        appels.append((fn, args, espace))
        return {"texte": f"✅ {fn} simulé", "images": []}
    monkeypatch.setattr(atelier, "executer", faux)
    return appels


def ctx() -> dict:
    return {"planning": False, "profile": "petit", "seq": 1, "sid": "E001"}


def test_module_charge():
    assert PX is not None and R.PIXEL_DIR == Path.home() / "scripts/atelier_pixel"
    assert str(R.PIXEL_DIR) in sys.path


def test_outils_pixel_pour_un_jeu(projet_jeu):
    assert R._pixel(NOM)


def test_pas_d_outils_pixel_pour_un_film(projet_film):
    assert not R._pixel(NOM_FILM)


def test_pas_d_outils_pixel_pour_une_calculatrice(projet_calc):
    assert not R._pixel(NOM_CALC)


def test_autorisation_active_l_atelier(projet_calc):
    common.write_text(common.pilot_path(NOM_CALC, "atelier_pixel.json"), '{"planches": false}')
    assert R._pixel(NOM_CALC)


def test_outil_refuse_hors_atelier(projet_calc, executer_simule):
    out = R.execute_tool(NOM_CALC, "pixel_chercher", {"requete": "x"}, ctx())
    assert out.startswith("Outil pixel indisponible")
    assert not executer_simule


def test_outil_refuse_dans_un_film(projet_film, executer_simule):
    assert R.execute_tool(NOM_FILM, "pixel_dessiner", {"nom": "a"}, ctx()).startswith("Outil pixel indisponible")


def test_planche_etat_refusee_dans_pilote(projet_jeu, executer_simule):
    out = R.execute_tool(NOM, "pixel_planche_etat", {"numero": "1"}, ctx())
    assert "chat" in out and not executer_simule


def test_espace_construit(projet_jeu, executer_simule):
    out = R.execute_tool(NOM, "pixel_chercher", {"query": "slime"}, ctx())
    assert out == "✅ pixel_chercher simulé"
    fn, args, esp = executer_simule[0]
    assert fn == "pixel_chercher" and args == {"requete": "slime"}       # query → requete par _normalize_args
    assert esp.racine == common.project_dir(NOM) and esp.nom == NOM and esp.mode == "pilote" and esp.planches is False


def test_planches_permises_transmises(projet_jeu, executer_simule):
    common.write_text(PX.fichier_planches(NOM), json.dumps({"planches": True}))
    R.execute_tool(NOM, "pixel_generer_planche", {"sujet": "forest animals"}, ctx())
    assert executer_simule[0][2].planches is True


def test_images_limitees_et_annoncees(projet_jeu, monkeypatch):
    ims = [f"/x/a{k}.png" for k in range(6)]
    monkeypatch.setattr(atelier, "executer", lambda fn, a, e: {"texte": "✅ vu", "images": ims})
    c = ctx()
    out = R.execute_tool(NOM, "pixel_voir", {"id": "x"}, c)
    assert c["pixel"] is True and c["images_tour"] == [{"outil": "pixel_voir", "images": ims[:4]}]
    assert "🖼️ 4 images jointes juste après les résultats de ce tour : a0.png, a1.png, a2.png, a3.png" in out


def test_dessiner_injecte_image(projet_jeu):
    c = ctx()
    out = R.execute_tool(NOM, "pixel_dessiner", {"nom": "pic", "grille": ["oo"], "palette": {"o": "#ffffff"}}, c)
    assert out.startswith("✅") and c["pixel"] and c["images_tour"][0]["outil"] == "pixel_dessiner"
    assert "1 image jointe" in out
    assert Path(c["images_tour"][0]["images"][0]).is_file()
    assert (projet_jeu / ".pixel/dessins/pic.json").is_file()


def test_huit_outils_pilote():
    assert {t["function"]["name"] for t in PX.OUTILS} == set(atelier.NOMS) - {"pixel_planche_etat"}


def test_planche_refusee_par_defaut(projet_jeu):
    assert "pilote_autoriser_planches" in R.execute_tool(NOM, "pixel_generer_planche", {"sujet": "x"}, ctx())


def test_alias_anglais(projet_jeu, executer_simule):
    assert R.FN_ALIASES["pixel_draw"] == "pixel_dessiner"
    R.execute_tool(NOM, "pixel_draw", {"nom": "a", "grille": ["o"], "palette": {"o": "#000000"}}, ctx())
    assert executer_simule[0][0] == "pixel_dessiner"


def test_libelles():
    assert R.LIBELLES["pixel_dessiner"] == PX.LIBELLES["pixel_dessiner"]
    assert R.LIBELLES["lire_fichier"] == "lit"


# ══ 17/11/2026 : correction 1 ═══════════════════════════════════════════════════════════════════════════════════════
def test_autorisation_dans_le_projet_ignoree(projet_jeu, executer_simule):
    """Qwen peut écrire .pilote/atelier_pixel.json avec executer : cela n'autorise JAMAIS les planches."""
    common.write_text(common.pilot_path(NOM, "atelier_pixel.json"), json.dumps({"planches": True}))
    assert not R._pixel_planches(NOM)
    R.execute_tool(NOM, "pixel_generer_planche", {"sujet": "x"}, ctx())
    assert executer_simule[-1][2].planches is False
    assert common.project_dir(NOM) not in PX.fichier_planches(NOM).parents


def test_planche_refusee_meme_avec_fichier_dans_le_projet(projet_jeu):
    common.write_text(common.pilot_path(NOM, "atelier_pixel.json"), json.dumps({"planches": True}))
    assert "pilote_autoriser_planches" in R.execute_tool(NOM, "pixel_generer_planche", {"sujet": "x"}, ctx())


@pytest.mark.parametrize("fn", ["pixel_dessiner", "pixel_retoucher", "pixel_copier", "pixel_animer", "pixel_decouper",
                                "pixel_generer_planche", "pixel_draw", "pixel_edit"])
def test_progres_pixel(fn):
    assert R._progres_pixel(fn, "✅ fait")
    assert not R._progres_pixel(fn, "❌ grille invalide")


@pytest.mark.parametrize("fn", ["pixel_voir", "pixel_chercher", "lire_fichier"])
def test_pas_de_progres_pour_les_lectures(fn):
    assert not R._progres_pixel(fn, "✅ vu")


def test_progres_dans_la_boucle():
    """La boucle d'étape appelle bien _progres_pixel et pose dernier_progres (vérification du source)."""
    import inspect  # noqa: PLC0415
    # 18/11/2026 : la boucle des tours d'une étape est sortie de run_step dans _mener_etape (enchaînement d'étapes)
    boucle = getattr(R, "_mener_etape", None) or getattr(R, "run_step", None)
    src = inspect.getsource(boucle) if boucle else Path(R.__file__).read_text(encoding="utf-8")
    assert 'if _progres_pixel(fn, out):\n                    ctx["dernier_progres"] = round_no' in src


def test_note_action_pixel():
    c = {}
    R._note_action(c, "pixel_dessiner", {"nom": "pic"}, "✅ Dessin « pic » enregistré")
    R._note_action(c, "pixel_draw", {"nom": "plume"}, "❌ ligne 2, colonne 3")
    R._note_action(c, "pixel_copier", {"ids": ["kenney/a", "kenney/b"]}, "✅ 2 sprite(s)")
    R._note_action(c, "pixel_chercher", {"requete": "slime"}, "✅ 3 résultat(s)")
    assert c["fait"] == ["dessine pic ✅", "dessine plume ❌", "copie des sprites kenney/a,kenney/b ✅",
                         "cherche un sprite slime ✅"]
