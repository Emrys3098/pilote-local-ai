"""Tests « Qwen n'écrit que la différence » (16/11/2026) : modifier_passation, terminer_etape sans passation,
modifier_plan et remplacer_lignes.

Projet logiciel JETABLE dans une racine de projets temporaire (common.PROJECTS_ROOT monkeypatché : rien n'est créé
dans ~/workspace/projets), vraies opérations git, notes de suivi et sauvegardes neutralisées.

  cd ~/scripts/pilote && uv run --with pytest --python ~/scripts/pilote/.venv/bin/python pytest -q tests/test_ecrire_difference.py
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

PILOTE = Path(__file__).resolve().parent.parent
if str(PILOTE) not in sys.path:
    sys.path.insert(0, str(PILOTE))

import common  # noqa: E402

_spec = importlib.util.spec_from_file_location("runner_difference", PILOTE / "runner.py")
R = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(R)
import guide_decision as GD  # noqa: E402

NOM = "diff-t"
PLAN = """# Plan
## Partie 1 — Base
- [x] E001 — Squelette : tests verts
- [ ] E002 — Addition : test addition
- [ ] E003 — Soustraction : test soustraction
## Partie 2 — Suite
- [ ] E004 — Affichage : test affichage
"""
ETAT = """Préambule de la passation.

## Architecture
- calc.py : les opérations

## Pièges
- rien pour l'instant

## PROCHAINE ÉTAPE — mode d'emploi
Faire E002.
```python
## ceci est un commentaire de code, pas une section
def ajouter(a, b):
    return a + b
```
"""


def _git(d: Path, *a) -> str:
    return subprocess.run(["git", *a], cwd=d, capture_output=True, text=True, check=True).stdout


@pytest.fixture
def projet(tmp_path, monkeypatch):
    projets = tmp_path / "projets"
    projets.mkdir()
    monkeypatch.setattr(common, "PROJECTS_ROOT", projets)
    monkeypatch.setattr(common, "BACKUP_ROOT", projets / ".sauvegardes")
    monkeypatch.setattr(R, "BACKUP_ROOT", projets / ".sauvegardes")
    monkeypatch.setattr(R, "TENTATIVES", tmp_path / "tentatives")
    monkeypatch.setattr(R, "_suivi", lambda *a, **k: None)
    monkeypatch.setattr(R, "backup_project", lambda *a, **k: None)
    monkeypatch.setattr(R, "_plancher", lambda *a, **k: None)
    common.create_project(NOM, "Une calculatrice.", "petit")
    d = common.project_dir(NOM)
    common.write_text(d / ".pilote/PLAN.md", PLAN)
    common.write_text(d / ".pilote/ETAT.md", ETAT)
    (d / "calc.py").write_text("".join(f"ligne {i}\n" for i in range(1, 11)), encoding="utf-8")
    _git(d, "config", "user.name", "Pilote Qwen")
    _git(d, "config", "user.email", "pilote@localhost")
    _git(d, "add", "-A")
    _git(d, "commit", "-q", "-m", "départ")
    st = common.load_status(NOM)
    st.update(statut="en_cours", profil="petit")
    common.save_status(NOM, st)
    return d


def ctx(sid="E002", planning=False) -> dict:
    return {"planning": planning, "profile": "petit", "seq": 1, "sid": sid}


def etat(d: Path) -> str:
    return (d / ".pilote/ETAT.md").read_text(encoding="utf-8")


def plan(d: Path) -> str:
    return (d / ".pilote/PLAN.md").read_text(encoding="utf-8")


def calc(d: Path) -> list[str]:
    return (d / "calc.py").read_text(encoding="utf-8").splitlines()


# ══ Schémas des outils ═══════════════════════════════════════════════════════════════════════════════════════════════
def test_schemas_des_nouveaux_outils_valides():
    jsonschema = pytest.importorskip("jsonschema")
    noms = {t["function"]["name"]: t for t in R.TOOLS}
    for nom in ("remplacer_lignes", "modifier_plan", "modifier_passation", "terminer_etape", "mettre_a_jour_plan"):
        t = noms[nom]
        json.loads(json.dumps(t))                                       # sérialisable tel quel pour Halogen
        jsonschema.Draft202012Validator.check_schema(t["function"]["parameters"])
        assert set(t["function"]["parameters"]["required"]) <= set(t["function"]["parameters"]["properties"])
    assert "passation" not in noms["terminer_etape"]["function"]["parameters"]["required"]
    v = jsonschema.Draft202012Validator(noms["modifier_plan"]["function"]["parameters"])
    v.validate({"operations": [{"action": "remplacer", "etape": "E002", "lignes": "- [ ] E002 — x : y"}]})
    assert not v.is_valid({"operations": [{"action": "renommer", "etape": "E002"}]})


def test_alias_classement_et_textes():
    assert R.FN_ALIASES["replace_lines"] == "remplacer_lignes" and R.FN_ALIASES["edit_lines"] == "remplacer_lignes"
    assert R.FN_ALIASES["update_handoff"] == "modifier_passation" and R.FN_ALIASES["edit_plan"] == "modifier_plan"
    assert GD.classer("remplacer_lignes", {"chemin": "calc.py"}) == "ecriture"
    assert GD._modifie_test_existant("remplacer_lignes", {"chemin": "tests/test_calc.py"})
    assert not GD._modifie_test_existant("remplacer_lignes", {"chemin": "calc.py"})
    assert "remplacer_lignes" in R.LIBELLES and "modifier_passation" in R.LIBELLES and "modifier_plan" in R.LIBELLES
    for texte in (R.SYSTEM_RULES, R.STEP_MISSION):
        assert "modifier_passation" in texte and "modifier_plan" in texte
    assert "remplacer_lignes" in R.SYSTEM_RULES
    assert R.SYSTEM_RULES.count(GD.REGLE_DECISION) == 1               # l'ancre « - La passation ( » fonctionne toujours
    for m in (R.DETAIL_MISSION, R.DECOUPE_MISSION, R.REPLAN_MISSION):
        assert "modifier_plan" in m
    import delegation as DL
    assert "remplacer_lignes" not in DL.OUTILS_PERMIS and not any(n.startswith("modifier_") for n in DL.OUTILS_PERMIS)


# ══ A. modifier_passation + terminer_etape ═══════════════════════════════════════════════════════════════════════════
def test_passation_remplacer_section_existante_titre_avec_ou_sans_dieses(projet):
    out = R.execute_tool(NOM, "modifier_passation", {"section": "## pièges ", "contenu": "- piège A\n- piège B"}, ctx())
    assert out.startswith("Passation mise à jour") and "remplacée" in out and "Pièges (2 lignes)" in out
    t = etat(projet)
    assert "## Pièges\n- piège A\n- piège B" in t and "rien pour l'instant" not in t
    assert t.startswith("Préambule de la passation.") and "- calc.py : les opérations" in t
    out = R.execute_tool(NOM, "modifier_passation", {"section": "ARCHITECTURE", "contenu": "## Architecture\n- calc.py + ui.py"}, ctx())
    t = etat(projet)
    assert "remplacée" in out and t.count("## Architecture") == 1 and "- calc.py + ui.py" in t   # titre recopié non doublé


def test_passation_ajouter_et_creation(projet):
    R.execute_tool(NOM, "modifier_passation", {"section": "Pièges", "contenu": "- nouveau piège", "mode": "ajouter"}, ctx())
    t = etat(projet)
    assert "## Pièges\n- rien pour l'instant\n- nouveau piège" in t
    out = R.execute_tool(NOM, "modifier_passation", {"section": "Décisions", "contenu": "- on garde Python", "mode": "ajouter"}, ctx())
    assert "créée" in out
    out = R.execute_tool(NOM, "modifier_passation", {"section": "## Tests", "contenu": "pytest -q"}, ctx())
    assert "créée" in out
    t = etat(projet)
    # les nouvelles sections passent AVANT la section PROCHAINE ÉTAPE, qui reste la dernière
    assert t.index("## Décisions") < t.index("## Tests") < t.index("## PROCHAINE ÉTAPE")
    assert t.rstrip().endswith("```")


def test_passation_supprimer_et_bloc_de_code(projet):
    out = R.execute_tool(NOM, "modifier_passation", {"section": "Pièges", "mode": "supprimer"}, ctx())
    assert "supprimée" in out and "## Pièges" not in etat(projet)
    out = R.execute_tool(NOM, "modifier_passation", {"section": "Inexistante", "mode": "supprimer"}, ctx())
    assert "introuvable" in out
    # un « ## » dans un bloc de code n'est pas une section : la section PROCHAINE ÉTAPE se remplace en entier
    R.execute_tool(NOM, "modifier_passation", {"section": "PROCHAINE ÉTAPE — mode d'emploi", "contenu": "Faire E003."}, ctx())
    t = etat(projet)
    assert "ceci est un commentaire" not in t and t.rstrip().endswith("## PROCHAINE ÉTAPE — mode d'emploi\nFaire E003.")


def test_passation_creation_du_fichier_et_refus(projet):
    (projet / ".pilote/ETAT.md").unlink()
    out = R.execute_tool(NOM, "modifier_passation", {"section": "Architecture", "contenu": "x"}, ctx())
    assert "créée" in out and etat(projet) == "## Architecture\nx\n"
    assert R.execute_tool(NOM, "modifier_passation", {"section": "A", "contenu": "x", "mode": "fusionner"}, ctx()).startswith("Refusé")
    assert R.execute_tool(NOM, "modifier_passation", {"section": "  ", "contenu": "x"}, ctx()).startswith("Refusé")
    assert R.execute_tool(NOM, "update_handoff", {"section": "B", "content": "y"}, ctx()).startswith("Passation mise à jour")


def test_ecriture_directe_dans_pilote_refusee_avec_le_bon_conseil(projet):
    with pytest.raises(ValueError, match="modifier_passation"):
        R.execute_tool(NOM, "ecrire_fichier", {"chemin": ".pilote/ETAT.md", "contenu": "x"}, ctx())


def test_terminer_etape_sans_passation_garde_etat(projet):
    R.execute_tool(NOM, "modifier_passation", {"section": "Pièges", "contenu": "- retouché pendant l'étape"}, ctx())
    avant = etat(projet)
    with pytest.raises(R.StepEnd) as e:
        R.execute_tool(NOM, "terminer_etape", {"resume": "fait", "tests_reussis": True}, {**ctx(), "last_write": 1, "last_exec": 2, "last_diff": 2})
    assert e.value.passation == ""
    R.finish_step(NOM, "E002", e.value, ctx())
    assert etat(projet) == avant and "- [x] E002" in plan(projet)
    assert _git(projet, "status", "--porcelain").strip() == ""              # ETAT.md retouché est bien commité
    assert "retouché pendant l'étape" in _git(projet, "show", "HEAD:.pilote/ETAT.md")


def test_terminer_etape_avec_passation_remplace_etat(projet):
    R.finish_step(NOM, "E002", R.StepEnd("ok", "fait", "  Passation complète neuve.  \n"), ctx())
    assert etat(projet) == "Passation complète neuve.\n"


def test_etape_ratee_annule_les_retouches_de_passation(projet):
    R.execute_tool(NOM, "modifier_passation", {"section": "Pièges", "contenu": "- retouche à annuler"}, ctx())
    R.finish_step(NOM, "E002", R.StepEnd("echec", "raté"), ctx())
    assert etat(projet) == ETAT


# ══ B. modifier_plan ═════════════════════════════════════════════════════════════════════════════════════════════════
def test_plan_les_quatre_actions(projet):
    ops = [{"action": "remplacer", "etape": "E002", "lignes": "- [ ] E0021 — Addition entiers : test\n- [ ] E0022 — Addition décimaux : test"},
           {"action": "inserer_apres", "etape": "E003", "lignes": "- [ ] E0031 — Multiplication : test"},
           {"action": "inserer_avant", "etape": "E004", "lignes": ["- [ ] E0039 — Division : test"]}]
    out = R.execute_tool(NOM, "modifier_plan", {"operations": ops}, ctx())
    assert out.startswith("Plan enregistré"), out
    ids = [s for _, s, _ in common.parse_steps(plan(projet))]
    assert ids == ["E001", "E0021", "E0022", "E003", "E0031", "E0039", "E004"]
    assert "- [x] E001 — Squelette" in plan(projet) and plan(projet).startswith("# Plan\n## Partie 1 — Base")
    out = R.execute_tool(NOM, "modifier_plan", {"operations": [{"action": "supprimer", "etape": "E0031"}]}, ctx("E0031"))
    assert out.startswith("Plan enregistré"), out
    assert "E0031" not in plan(projet)


def test_plan_operations_en_texte_json_et_alias(projet):
    ops = json.dumps([{"op": "insert_after", "step": "e002", "lines": "- [ ] E0025 — Bonus : test"}])
    out = R.execute_tool(NOM, "edit_plan", {"operations": ops}, ctx())
    assert out.startswith("Plan enregistré"), out
    assert "E0025" in plan(projet)


def test_plan_refus_etape_cochee_inconnue_et_controles_communs(projet):
    for op in ({"action": "remplacer", "etape": "E001", "lignes": "- [ ] E001 — Autre : test"},
               {"action": "supprimer", "etape": "E001"}):
        out = R.execute_tool(NOM, "modifier_plan", {"operations": [op]}, ctx())
        assert out.startswith("Refusé") and "terminée" in out
    out = R.execute_tool(NOM, "modifier_plan", {"operations": [{"action": "supprimer", "etape": "E999"}]}, ctx())
    assert out.startswith("Refusé") and "E999" in out
    # mêmes contrôles que mettre_a_jour_plan : étape restante supprimée hors planification, doublon d'identifiant
    out = R.execute_tool(NOM, "modifier_plan", {"operations": [{"action": "supprimer", "etape": "E004"}]}, ctx("E002"))
    assert out.startswith("Refusé") and "E004" in out
    out = R.execute_tool(NOM, "modifier_plan", {"operations": [{"action": "inserer_apres", "etape": "E002",
                                                                "lignes": "- [ ] E003 — Doublon : test"}]}, ctx())
    assert out.startswith("Refusé") and "double" in out
    # tout ou rien : une 2e opération refusée n'enregistre pas la 1re
    out = R.execute_tool(NOM, "modifier_plan", {"operations": [
        {"action": "inserer_apres", "etape": "E002", "lignes": "- [ ] E0026 — Ok : test"},
        {"action": "supprimer", "etape": "E001"}]}, ctx())
    assert out.startswith("Refusé") and "E0026" not in plan(projet)
    assert plan(projet) == PLAN
    out = R.execute_tool(NOM, "modifier_plan", {"operations": [{"action": "remplacer", "etape": "E002", "lignes": ""}]}, ctx())
    assert out.startswith("Refusé")


def test_plan_etapes_cochees_conservees(projet):
    # une ligne de remplacement qui « décocherait » E001 par doublon est refusée ; E001 reste cochée après retouche
    R.execute_tool(NOM, "modifier_plan", {"operations": [{"action": "inserer_avant", "etape": "E001",
                                                          "lignes": "- [ ] E0005 — Préparation : test"}]}, ctx())
    assert "- [x] E001" in plan(projet) and "- [ ] E0005" in plan(projet)


# ══ C. remplacer_lignes ══════════════════════════════════════════════════════════════════════════════════════════════
def test_lignes_remplacement_sans_lecture_prealable(projet):
    out = R.execute_tool(NOM, "remplacer_lignes", {"chemin": "calc.py", "debut": 3, "fin": 4, "nouveau": "trois\nquatre\nquatre bis"}, ctx())
    assert out.startswith("Modifié : calc.py") and "(2 → 3 lignes)" in out and "décalées de +1" in out
    assert "    1| ligne 1" in out and "    5| quatre bis" in out and "    7| ligne 6" in out   # 2 lignes de contexte
    assert calc(projet)[:6] == ["ligne 1", "ligne 2", "trois", "quatre", "quatre bis", "ligne 5"] and len(calc(projet)) == 11


def test_lignes_suppression_insertion_ajout_en_fin(projet):
    c = ctx()
    out = R.execute_tool(NOM, "remplacer_lignes", {"chemin": "calc.py", "debut": 2, "fin": 3, "nouveau": ""}, c)
    assert "supprimées" in out and calc(projet)[:2] == ["ligne 1", "ligne 4"]
    out = R.execute_tool(NOM, "remplacer_lignes", {"chemin": "calc.py", "debut": 1, "fin": 0, "nouveau": "# en-tête"}, c)
    assert "insérée" in out and calc(projet)[:2] == ["# en-tête", "ligne 1"]
    n = len(calc(projet))
    out = R.execute_tool(NOM, "remplacer_lignes", {"chemin": "calc.py", "debut": n + 1, "fin": n, "nouveau": "fin\n"}, c)
    assert "en fin de fichier" in out and calc(projet)[-2:] == ["ligne 10", "fin"]
    assert (projet / "calc.py").read_text().endswith("fin\n")
    assert c["last_write"] == c["seq"]


def test_lignes_fichier_sans_retour_final(projet):
    (projet / "b.txt").write_text("a\nb", encoding="utf-8")
    R.execute_tool(NOM, "remplacer_lignes", {"chemin": "b.txt", "debut": 3, "fin": 2, "nouveau": "c"}, ctx())
    assert (projet / "b.txt").read_text() == "a\nb\nc"
    R.execute_tool(NOM, "remplacer_lignes", {"chemin": "b.txt", "debut": 2, "fin": 2, "nouveau": "B"}, ctx())
    assert (projet / "b.txt").read_text() == "a\nB\nc"


def test_lignes_refus_si_fichier_change_depuis_la_lecture(projet):
    c = ctx()
    R.execute_tool(NOM, "lire_fichier", {"chemin": "calc.py", "debut_ligne": 1, "nb_lignes": 3}, c)
    (projet / "calc.py").write_text("changé par sed\n" + (projet / "calc.py").read_text(), encoding="utf-8")
    out = R.execute_tool(NOM, "remplacer_lignes", {"chemin": "calc.py", "debut": 1, "fin": 1, "nouveau": "x"}, c)
    assert out.startswith("Refusé") and "a changé depuis ta dernière lecture" in out
    assert calc(projet)[0] == "changé par sed"
    R.execute_tool(NOM, "lire_fichier", {"chemin": "calc.py"}, c)          # relu : accepté
    assert R.execute_tool(NOM, "remplacer_lignes", {"chemin": "calc.py", "debut": 1, "fin": 1, "nouveau": "x"}, c).startswith("Modifié")
    # ses propres écritures mettent l'empreinte à jour : deux remplacements d'affilée passent
    assert R.execute_tool(NOM, "remplacer_lignes", {"chemin": "calc.py", "debut": 2, "fin": 2, "nouveau": "y"}, c).startswith("Modifié")
    R.execute_tool(NOM, "remplacer_dans_fichier", {"chemin": "calc.py", "ancien": "ligne 9", "nouveau": "neuf"}, c)
    assert R.execute_tool(NOM, "remplacer_lignes", {"chemin": "calc.py", "debut": 3, "fin": 3, "nouveau": "z"}, c).startswith("Modifié")


def test_lignes_refus_hors_projet_pilote_bornes_et_fichier_absent(projet):
    for chemin in ("../ailleurs.txt", ".pilote/ETAT.md", ".pilote/PLAN.md", ".git/config"):
        with pytest.raises(ValueError):   # _safe_path lève ; run_step le rend à Qwen en « Erreur : … »
            R.execute_tool(NOM, "remplacer_lignes", {"chemin": chemin, "debut": 1, "fin": 1, "nouveau": "x"}, ctx())
    assert etat(projet) == ETAT
    assert R.execute_tool(NOM, "remplacer_lignes", {"chemin": "calc.py", "debut": 12, "fin": 12, "nouveau": "x"}, ctx()).startswith("Refusé")
    assert R.execute_tool(NOM, "remplacer_lignes", {"chemin": "calc.py", "debut": 5, "fin": 3, "nouveau": "x"}, ctx()).startswith("Refusé")
    assert R.execute_tool(NOM, "remplacer_lignes", {"chemin": "absent.py", "debut": 1, "fin": 0, "nouveau": "x"}, ctx()).startswith("Refusé")
    assert "manquant" in R.execute_tool(NOM, "remplacer_lignes", {"chemin": "calc.py", "debut": 1, "fin": 1}, ctx())
    assert R.execute_tool(NOM, "replace_lines", {"path": "calc.py", "start": 1, "end": 1, "new": "alias"}, ctx()).startswith("Modifié")
    assert calc(projet)[0] == "alias"


def test_lignes_extrait_limite_pour_une_grosse_zone(projet):
    gros = "\n".join(f"n{i}" for i in range(100))
    out = R.execute_tool(NOM, "remplacer_lignes", {"chemin": "calc.py", "debut": 1, "fin": 10, "nouveau": gros}, ctx())
    assert "lignes …]" in out and out.count("\n") < 50


# ══ Correction 1 (16/11/2026) ════════════════════════════════════════════════════════════════════════════════════════
def test_c1_stepend_passation_null_ne_plante_pas(projet):
    e = R.StepEnd("ok", None, None)
    assert e.passation == "" and e.resume == ""
    with pytest.raises(R.StepEnd) as exc:
        R.execute_tool(NOM, "terminer_etape", {"resume": "x", "passation": None, "tests_reussis": False}, ctx())
    assert exc.value.passation == ""
    st = common.load_status(NOM)
    st["decouper"] = "E002"
    R._fin_decoupe(NOM, st, R.StepEnd("ok", "découpe", None))          # plantait (None.strip())


def test_c1_titre_sans_accents_et_prefixe(projet):
    out = R.execute_tool(NOM, "modifier_passation", {"section": "PIEGES", "contenu": "- sans accent"}, ctx())
    assert "remplacée" in out and "## Pièges\n- sans accent" in etat(projet)
    out = R.execute_tool(NOM, "modifier_passation", {"section": "PROCHAINE ÉTAPE", "contenu": "Faire E003."}, ctx())
    assert "remplacée" in out and "« PROCHAINE ÉTAPE — mode d'emploi »" in out
    assert etat(projet).count("## PROCHAINE") == 1 and etat(projet).rstrip().endswith("Faire E003.")
    out = R.execute_tool(NOM, "modifier_passation", {"section": "prochaine etape", "contenu": "Faire E004."}, ctx())
    assert "remplacée" in out and etat(projet).rstrip().endswith("Faire E004.")
    R.execute_tool(NOM, "modifier_passation", {"section": "Architecture réseau", "contenu": "x"}, ctx())
    out = R.execute_tool(NOM, "modifier_passation", {"section": "Archi", "contenu": "y"}, ctx())
    assert out.startswith("Refusé") and "Architecture réseau" in out and "« Architecture »" in out
    assert R.execute_tool(NOM, "modifier_passation", {"section": "Architecture", "contenu": "z"}, ctx()).startswith("Passation")


def test_c1_remplacer_lignes_description_decalage_et_null(projet):
    desc = next(t for t in R.TOOLS if t["function"]["name"] == "remplacer_lignes")["function"]["description"]
    assert "du BAS vers le HAUT" in desc
    out = R.execute_tool(NOM, "remplacer_lignes", {"chemin": "calc.py", "debut": 2, "fin": 2, "nouveau": "a\nb\nc"}, ctx())
    assert "ajoute +2 aux numéros" in out and "APRÈS la ligne 2" in out
    out = R.execute_tool(NOM, "remplacer_lignes", {"chemin": "calc.py", "debut": 1, "fin": 1, "nouveau": None}, ctx())
    assert out.startswith("Refusé") and "chaîne vide pour supprimer" in out and calc(projet)[0] == "ligne 1"


def _terminer(c: dict, **args):
    c.update(last_write=1, last_exec=2, last_diff=2)                     # même ctx : le refus unique y est noté
    return R.execute_tool(NOM, "terminer_etape", {"resume": "fait", "tests_reussis": True, **args}, c)


def test_c1_terminer_sans_passation_refuse_une_fois_si_jamais_mise_a_jour(projet):
    c = ctx()
    out = _terminer(c)
    assert out.startswith("Refusé (passation)") and "modifier_passation" in out
    with pytest.raises(R.StepEnd):                                       # 2e appel identique : accepté
        _terminer(c)
    c2 = ctx()                                                           # passation mise à jour : accepté d'emblée
    R.execute_tool(NOM, "modifier_passation", {"section": "Pièges", "contenu": "- neuf"}, c2)
    with pytest.raises(R.StepEnd):
        _terminer(c2)
    with pytest.raises(R.StepEnd):                                       # passation fournie : accepté
        _terminer(ctx(), passation="Complète.")


def test_c1_planification_sans_section_refusee_une_fois_puis_texte_provisoire_retire(projet):
    common.write_text(projet / ".pilote/ETAT.md", "Projet pas encore commencé. Première mission : écrire le plan.\n")
    c = ctx("PLAN", planning=True)
    assert _terminer(c).startswith("Refusé (passation)")
    R.execute_tool(NOM, "modifier_passation", {"section": "Approche", "contenu": "Python, pytest."}, c)
    with pytest.raises(R.StepEnd) as e:
        _terminer(c)
    R.finish_step(NOM, "PLAN", e.value, c)
    # 18/11/2026 : après le plan, Pilote ajoute sa section « ## Estimation » (durée estimée annoncée) à la passation
    assert etat(projet).startswith("## Approche\nPython, pytest.\n") and "Projet pas encore commencé" not in etat(projet)
    assert etat(projet).split("\n## ")[1:] and all(s.startswith("Estimation\n") for s in etat(projet).split("\n## ")[1:])
    # section déjà présente en planification : pas de refus
    with pytest.raises(R.StepEnd):
        _terminer(ctx("REPLAN", planning=True))
