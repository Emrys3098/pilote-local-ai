"""Tests « contrats entre modules » et « les tests sont-ils faux ? » (17/11/2026, conception
conceptions/2026-11-17-contrats-et-tests.md).

  cd ~/scripts/pilote && uv run --with pytest --python ~/scripts/pilote/.venv/bin/python pytest -q tests/test_contrats_tests.py
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

PILOTE = Path(__file__).resolve().parent.parent
if str(PILOTE) not in sys.path:
    sys.path.insert(0, str(PILOTE))

_spec = importlib.util.spec_from_file_location("runner_contrats", PILOTE / "runner.py")
R = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(R)
import guide_decision as GD  # noqa: E402


# ── A. Contrats entre modules ────────────────────────────────────────────────────────────────────────────────────
def test_regle_passation_parle_des_contrats():
    assert "## Contrats" in R.SYSTEM_RULES
    assert "AVANT d'écrire un module qui en utilise un autre" in R.SYSTEM_RULES
    assert "NE fait PAS" in R.SYSTEM_RULES


def test_missions_plan_et_replan_demandent_un_contrat_par_module():
    for m in (R.PLANNING_MISSION, R.REPLAN_MISSION):
        assert "CONTRAT en une phrase" in m
        assert "NE fait PAS" in m
        assert "## Contrats" in m
    assert "physique : calcule vx/vy, ne déplace pas" in R.PLANNING_MISSION


def test_mission_etape_lit_et_complete_les_contrats():
    m = R.STEP_MISSION.format(sid="E003", title="Collisions", tests=3, lecture="")
    assert "lis la section `## Contrats`" in m
    assert "ajoute sa ligne à `## Contrats`" in m


def test_missions_formatables():
    p = dict(label="Moyen", etapes=20, format=R.PLAN_FORMAT, style=R.PLAN_STYLE["complet"], plan="complet")
    R.PLANNING_MISSION.format(**p)
    R.REPLAN_MISSION.format(**p)


# ── B. Les tests sont-ils faux ? ─────────────────────────────────────────────────────────────────────────────────
def _pytest(n: int) -> str:
    return "\n".join(f"FAILED tests/test_x.py::test_{i} - assert 1 == 2" for i in range(n)) + "\n"


def test_consigne_absente_sous_le_seuil(tmp_path):
    for n in (1, 2):
        sortie = GD.echecs_cibles(_pytest(n), tmp_path, ctx={})
        assert "ÉCHECS CIBLÉS" in sortie
        assert "LES TESTS SONT-ILS FAUX" not in sortie


def test_consigne_presente_a_trois_echecs(tmp_path):
    sortie = GD.echecs_cibles(_pytest(3), tmp_path, ctx={})
    assert "LES TESTS SONT-ILS FAUX" in sortie
    assert "calcule à la main la valeur attendue" in sortie
    assert "## Contrats" in sortie
    assert "LES TESTS SONT-ILS FAUX" in GD.echecs_cibles(_pytest(3), tmp_path)   # sans ctx aussi


def test_consigne_quand_le_nombre_remonte(tmp_path):
    ctx: dict = {}
    assert "LES TESTS SONT-ILS FAUX" not in GD.echecs_cibles(_pytest(1), tmp_path, ctx=ctx)
    assert ctx["echecs_dernier_nombre"] == 1
    assert "LES TESTS SONT-ILS FAUX" in GD.echecs_cibles(_pytest(2), tmp_path, ctx=ctx)    # 1 → 2 : remonte
    assert "LES TESTS SONT-ILS FAUX" not in GD.echecs_cibles(_pytest(2), tmp_path, ctx=ctx)  # 2 → 2 : stable
    assert "LES TESTS SONT-ILS FAUX" not in GD.echecs_cibles(_pytest(1), tmp_path, ctx=ctx)  # 2 → 1 : baisse


def test_aucun_echec_pas_de_consigne(tmp_path):
    assert GD.echecs_cibles("tout passe\n", tmp_path, ctx={}) == ""


def test_run_command_transmet_le_ctx():
    import inspect
    assert "ctx" in inspect.signature(R._run_command).parameters
