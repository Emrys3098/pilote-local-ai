"""Tests des cinq changements du 18/11/2026 (« la vitesse sans perdre la fiabilité ») :
1. estimation par contenu (profils, missions) — films inchangés ; 2. outils d'inspiration pendant la planification ;
3. durée estimée annoncée + renvoi unique au regroupement ; 4. vérification proportionnée (complète en fin de partie) ;
5. étapes enchaînées dans la même conversation, regroupement / descente de profil, signal « étapes trop petites ».

Projet logiciel JETABLE dans une racine temporaire (common.PROJECTS_ROOT monkeypatché : rien n'est créé dans
~/workspace/projets), Qwen SIMULÉ (call_qwen remplacé : Halogen n'est jamais appelé), vraies opérations git, terminal
(`executer`) remplacé par une doublure, notes de suivi et sauvegardes neutralisées.

  cd ~/scripts/pilote && uv run --no-project --with pytest --python ~/scripts/pilote/.venv/bin/python pytest -q tests/test_estimation_enchainement.py
"""
from __future__ import annotations

import importlib.util
import itertools
import json
import logging
import subprocess
import sys
import types
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest

PILOTE = Path(__file__).resolve().parent.parent
if str(PILOTE) not in sys.path:
    sys.path.insert(0, str(PILOTE))

import common  # noqa: E402

_spec = importlib.util.spec_from_file_location("runner_estimation", PILOTE / "runner.py")
R = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(R)

AVANT_RUNNER = PILOTE / "runner.py.bak-20261118-avant-estimation"
AVANT_COMMON = PILOTE / "common.py.bak-20261118-avant-estimation"
GUITARE = Path.home() / "workspace/archives/guitare-tab-qwen-20261118/.pilote/PLAN.md"

NOM = "estim-t"
PLAN = """# Plan
## Partie 1 — Base
- [x] E001 — Squelette : tests verts
- [ ] E002 — Addition : test addition
- [ ] E003 — Soustraction : test soustraction
## Partie 2 — Suite
- [ ] E004 — Affichage : test affichage
- [ ] E005 — Livraison : paquet construit
"""
ETAT = "## Architecture\n- calc.py : les opérations\n\n## PROCHAINE ÉTAPE — mode d'emploi\nFaire E002.\n"
_cpt = itertools.count(1)


# ── outils de test ───────────────────────────────────────────────────────────────────────────────────────────────────
def appel(nom: str, **args) -> dict:
    return {"id": f"appel{next(_cpt)}", "type": "function", "function": {"name": nom, "arguments": json.dumps(args, ensure_ascii=False)}}


def tour(*appels) -> dict:
    return {"content": "", "tool_calls": list(appels)}


class FauxQwen:
    """Rejoue une liste de tours et garde une COPIE des messages reçus à chaque appel."""

    def __init__(self, tours):
        self.tours, self.appels = list(tours), []

    def __call__(self, messages, effort, tools=None, plafond=None):
        self.appels.append({"outils": [t["function"]["name"] for t in tools or []], "nb": len(messages),
                            "messages": json.loads(json.dumps(messages)), "effort": effort})
        if not self.tours:
            return tour(appel("signaler_blocage", raison="script du test épuisé"))
        return self.tours.pop(0)


def etape_reussie(n: int) -> list[dict]:
    """Deux tours d'une étape qui réussit : écrire un fichier + lancer un test, puis passation + terminer_etape."""
    return [tour(appel("ecrire_fichier", chemin=f"f{n}.py", contenu=f"x = {n}\n"), appel("executer", commande="pytest -q tests/test_x.py")),
            tour(appel("modifier_passation", section="PROCHAINE ÉTAPE — mode d'emploi", contenu=f"Après le fichier {n}."),
                 appel("terminer_etape", resume=f"fichier {n} écrit", tests_reussis=True))]


def _git(d: Path, *a) -> str:
    return subprocess.run(["git", *a], cwd=d, capture_output=True, text=True, check=True).stdout


def _projet(tmp_path, monkeypatch, plan: str = PLAN, profil: str = "petit") -> Path:
    projets = tmp_path / "projets"
    projets.mkdir(exist_ok=True)
    monkeypatch.setattr(common, "PROJECTS_ROOT", projets)
    monkeypatch.setattr(common, "BACKUP_ROOT", projets / ".sauvegardes")
    monkeypatch.setattr(R, "BACKUP_ROOT", projets / ".sauvegardes")
    monkeypatch.setattr(R, "TENTATIVES", tmp_path / "tentatives")
    monkeypatch.setattr(R, "_suivi", lambda *a, **k: None)
    monkeypatch.setattr(R, "backup_project", lambda *a, **k: None)
    monkeypatch.setattr(R, "_run_command", lambda name, command, delay, ctx=None: "code de sortie : 0\n--- stdout ---\n1 passed\n--- stderr ---\n")
    monkeypatch.setattr(R, "ENCHAINER", True)
    common.create_project(NOM, "Une calculatrice.", profil)
    d = common.project_dir(NOM)
    common.write_text(d / ".pilote/PLAN.md", plan)
    common.write_text(d / ".pilote/ETAT.md", ETAT)
    _git(d, "config", "user.name", "Pilote Qwen")
    _git(d, "config", "user.email", "pilote@localhost")
    _git(d, "add", "-A")
    _git(d, "commit", "-q", "-m", "départ")
    st = common.load_status(NOM)
    st.update(statut="en_cours", profil=profil)
    common.save_status(NOM, st)
    return d


@pytest.fixture
def projet(tmp_path, monkeypatch):
    return _projet(tmp_path, monkeypatch)


def plan(d: Path) -> str:
    return (d / ".pilote/PLAN.md").read_text(encoding="utf-8")


def journal(d: Path) -> str:
    return (d / ".pilote/JOURNAL.md").read_text(encoding="utf-8")


def faites(d: Path) -> list[str]:
    return [s for st, s, _ in common.parse_steps(plan(d)) if st == "x"]


def sujets(d: Path) -> list[str]:
    return _git(d, "log", "--format=%s").splitlines()


def ctx(sid="E002", planning=False) -> dict:
    return {"planning": planning, "profile": "petit", "seq": 1, "sid": sid}


def _charger(chemin: Path, nom: str):
    spec = importlib.util.spec_from_file_location(nom, chemin, loader=SourceFileLoader(nom, str(chemin)))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


# ══ 1. ESTIMATION PAR CONTENU ════════════════════════════════════════════════════════════════════════════════════════
def test_profils_nouvelles_fourchettes_et_champs_gardes():
    attendu = {"mini": "1 à 5", "petit": "5 à 12", "projet": "12 à 25", "moyen": "25 à 50", "gros": "50 à 100",
               "tres_gros": "100 à 200", "enorme": "200 à 400"}
    assert list(common.PROFILES) == ["mini", "petit", "projet", "moyen", "gros", "tres_gros", "enorme", "gigantesque"]
    for k, v in attendu.items():
        assert common.PROFILES[k]["etapes"] == v
    assert common.PROFILES["gigantesque"]["etapes"].startswith("400") and "sans limite" in common.PROFILES["gigantesque"]["etapes"]
    for p in common.PROFILES.values():
        assert {"label", "etapes", "tours", "tests", "reflexion", "lecture", "plan", "ouvrage"} <= set(p)
    assert [p["plan"] for p in common.PROFILES.values()] == ["complet"] * 4 + ["progressif"] * 4
    tours = [p["tours"] for p in common.PROFILES.values()]
    assert tours == sorted(tours) and tours[0] >= 50                       # étapes plus grosses : plus de tours
    d = common.describe_profiles()
    assert "maximum conseillé" in d and "80 à 200" not in d and "profil INFÉRIEUR" in d and "pas un quota" in d


def test_missions_de_plan_sans_quota_ni_petites_etapes():
    for texte in (R.PLANNING_MISSION, R.REPLAN_MISSION, R.AUTO_ANALYSIS, R.DETAIL_MISSION, R._profile_rules("moyen")):
        assert "étapes PETITES" not in texte and "nombre d'étapes visé" not in texte
    for texte in (R.PLANNING_MISSION, R.REPLAN_MISSION, R._profile_rules("moyen")):
        assert "LE MOINS D'ÉTAPES POSSIBLE" in texte and "chacune livre quelque chose de vérifiable" in texte
        assert "pour remplir une fourchette" in texte and "fonctionnalité ou un module cohérent" in texte
    assert "MAXIMUM conseillé" in R.PLANNING_MISSION and "MAXIMUM conseillé" in R._profile_rules("petit")
    assert "CHOISIS LE PROFIL INFÉRIEUR" in R.AUTO_ANALYSIS and "tu pourras monter" in R.AUTO_ANALYSIS
    assert "ajouter des étapes" in R.AUTO_ANALYSIS and "TAILLE DE L'OUVRAGE" in R.AUTO_ANALYSIS
    # les clés de format n'ont pas changé (l'ancien runner des tests d'animation formate les mêmes textes)
    R.PLANNING_MISSION.format(label="L", etapes="E", format="F", style="S")
    R.REPLAN_MISSION.format(label="L", etapes="E", plan="P", format="F", style="S")
    R.AUTO_ANALYSIS.format(profiles="P")
    R.REGROUPEMENT_MISSION.format(label="L", etapes="E", raison="R", restantes=3, format="F")


def test_choose_mission_plan_cite_la_nouvelle_fourchette(projet):
    sid, mission, effort, tours = R._choose_mission(NOM, {"statut": "planification", "profil": "moyen"}, "")
    assert (sid, effort, tours) == ("PLAN", "high", R.PLANNING_ROUNDS) and "25 à 50" in mission and "80 à 200" not in mission
    auto = R._choose_mission(NOM, {"statut": "planification", "profil": "automatique"}, "")[1]
    assert "1 à 5" in auto and "5 à 12" in auto and "CHOISIS LE PROFIL INFÉRIEUR" in auto and "{" not in auto
    replan = R._choose_mission(NOM, {"statut": "en_cours", "profil": "projet", "replanifier": True}, PLAN)
    assert replan[0] == "REPLAN" and "12 à 25" in replan[1] and "LE MOINS D'ÉTAPES POSSIBLE" in replan[1]


def test_regles_systeme_logiciel_modifiees_films_intacts():
    for avant, apres in R.REGLES_18_11:
        assert avant in R.SYSTEM_RULES_FILM and apres in R.SYSTEM_RULES and apres not in R.SYSTEM_RULES_FILM
    assert "Tu ne peux pas descendre de niveau" not in R.SYSTEM_RULES and "regrouper_plan" in R.SYSTEM_RULES
    assert "VÉRIFICATION PROPORTIONNÉE" in R.SYSTEM_RULES and "FIN DE PARTIE" in R.SYSTEM_RULES


def test_films_inchanges_par_rapport_a_la_sauvegarde(projet):
    if not (AVANT_RUNNER.exists() and AVANT_COMMON.exists()):
        pytest.skip("sauvegardes d'avant le 18/11 absentes")
    A = _charger(AVANT_RUNNER, "runner_avant_estimation")
    ancien_common = types.ModuleType("common_avant_estimation")
    exec(compile(AVANT_COMMON.read_text(encoding="utf-8"), str(AVANT_COMMON), "exec"), ancien_common.__dict__)  # noqa: S102
    assert R.SYSTEM_RULES_FILM == A.SYSTEM_RULES                             # règles système des films
    assert R.REPLAN_MISSION_FILM == A.REPLAN_MISSION                         # re-planification des films
    assert json.dumps(R.TOOLS_FILM, ensure_ascii=False) == json.dumps(A.TOOLS, ensure_ascii=False)   # outils des films
    assert common.describe_profiles(animation=True) == ancien_common.describe_profiles()
    for k, p in ancien_common.PROFILES.items():                               # fourchettes, tours et autres réglages
        film = common.profile_settings(k, animation=True)
        assert all(film[c] == p[c] for c in p), k
        ancien = (f"Profil {p['label']} : nombre d'étapes visé : {p['etapes']}, plan {p['plan']}.\n"
                  f"{A.PLAN_FORMAT}\n{A.PLAN_STYLE[p['plan']]}")
        assert R._profile_rules(k, film=True) == ancien
    # missions d'un film : fourchette et tours d'avant, aucune phrase du 18/11
    st = {"statut": "planification", "profil": "moyen", "animation": True}
    mission = R._choose_mission(NOM, st, "")[1]
    assert "80 à 200" in mission and "25 à 50" not in mission and "inspiration_chercher" not in mission
    en_cours = {"statut": "en_cours", "profil": "moyen", "animation": True}
    sid, mission, _, tours = R._choose_mission(NOM, en_cours, PLAN)
    assert sid == "E002" and tours == 60 and "VÉRIFICATION PROPORTIONNÉE" not in mission and "FIN DE PARTIE" not in mission
    replan = R._choose_mission(NOM, {**en_cours, "replanifier": True, "replan_mode": "regroupement"}, PLAN)[1]
    assert replan.startswith(A.REPLAN_MISSION.format(label="Moyen projet", etapes="80 à 200", plan="complet", format=A.PLAN_FORMAT,
                                                     style=A.PLAN_STYLE["complet"]))


def test_film_ne_descend_pas_de_profil_et_ne_regroupe_pas(projet):
    st = common.load_status(NOM)
    st.update(animation=True, profil="moyen")
    common.save_status(NOM, st)
    out = R._set_profile(NOM, ctx(), "petit", "plus petit", initial=False)
    assert out.startswith("Refusé") and "seulement monter" in out and common.load_status(NOM)["profil"] == "moyen"
    assert R._execute_tool(NOM, "regrouper_plan", {"raison": "x"}, ctx()).startswith("Refusé")
    assert not common.load_status(NOM).get("replanifier")


# ══ 2. INSPIRATION ═══════════════════════════════════════════════════════════════════════════════════════════════════
def test_inspiration_outils_declares_et_reserves_a_la_planification(projet):
    jsonschema = pytest.importorskip("jsonschema")
    noms = {t["function"]["name"] for t in R.TOOLS}
    assert not {"inspiration_chercher", "inspiration_detail"} & noms          # jamais dans les outils d'une étape
    for t in R.INSPIRATION_TOOLS:
        jsonschema.Draft202012Validator.check_schema(t["function"]["parameters"])
    for fn in ("inspiration_chercher", "inspiration_detail"):
        assert R.execute_tool(NOM, fn, {"requete": "calculator", "nom": "a/b"}, ctx()).startswith("Refusé")
    for texte in (R.PLANNING_MISSION, R.REPLAN_MISSION, R.AUTO_ANALYSIS):
        assert "inspiration_chercher" in texte and "1 à 3 projets similaires" in texte and "sans recopier" in texte
        assert "continue sans lui" in texte


def test_inspiration_appel_avec_la_cle_jamais_journalisee(projet, tmp_path, monkeypatch, caplog):
    cle = tmp_path / ".cle_mcpo"
    cle.write_text("INSPIRATION_CLE=secret-de-test-123\n", encoding="utf-8")
    monkeypatch.setattr(R, "INSPIRATION_CLE", cle)
    vus = []

    class Rep:
        status_code = 200

        @staticmethod
        def json():
            return "1. proprio/projet — ★123 · Rust\n   un éditeur de tablatures"

    def faux_post(url, json=None, headers=None, timeout=None):
        vus.append((url, json, headers))
        return Rep()
    monkeypatch.setattr(R.requests, "post", faux_post)
    with caplog.at_level(logging.DEBUG):
        out = R.execute_tool(NOM, "inspiration_chercher", {"requete": "guitar tab", "nombre": 99}, ctx("PLAN", planning=True))
        det = R.execute_tool(NOM, "inspiration_detail", {"nom": "proprio/projet"}, ctx("REPLAN", planning=True))
    assert "proprio/projet" in out and "proprio/projet" in det
    assert vus[0] == ("http://127.0.0.1:8024/inspiration_chercher", {"requete": "guitar tab", "nombre": 20},
                      {"Authorization": "Bearer secret-de-test-123"})
    assert vus[1][0].endswith("/inspiration_detail") and vus[1][1] == {"nom": "proprio/projet"}
    assert "secret-de-test-123" not in out + det + caplog.text


def test_inspiration_serveur_muet_message_clair_et_le_plan_continue(projet, tmp_path, monkeypatch):
    cle = tmp_path / ".cle_mcpo"
    cle.write_text("INSPIRATION_CLE=secret-de-test-456\n", encoding="utf-8")
    monkeypatch.setattr(R, "INSPIRATION_CLE", cle)
    monkeypatch.setattr(R, "INSPIRATION_URL", "http://127.0.0.1:9")            # port fermé : connexion refusée
    out = R.execute_tool(NOM, "inspiration_chercher", {"requete": "guitar tab"}, ctx("PLAN", planning=True))
    assert out.startswith("Serveur d'inspiration indisponible") and "continue SANS lui" in out and "secret" not in out

    class Rep500:
        status_code = 500
        text = "erreur"
    monkeypatch.setattr(R.requests, "post", lambda *a, **k: Rep500())
    assert "HTTP 500" in R.execute_tool(NOM, "inspiration_detail", {"nom": "a/b"}, ctx("PLAN", planning=True))
    monkeypatch.setattr(R, "INSPIRATION_CLE", tmp_path / "absente")
    assert "clé d'accès illisible" in R.execute_tool(NOM, "inspiration_chercher", {"requete": "x"}, ctx("PLAN", planning=True))


def test_inspiration_proposee_a_qwen_en_session_de_plan_seulement(tmp_path, monkeypatch):
    d = _projet(tmp_path, monkeypatch)
    st = common.load_status(NOM)
    st.update(statut="planification")
    common.save_status(NOM, st)
    monkeypatch.setattr(R, "_inspiration", lambda outil, charge: "Serveur d'inspiration indisponible (test) : continue SANS lui.")
    q = FauxQwen([tour(appel("inspiration_chercher", requete="calculator")),
                  tour(appel("mettre_a_jour_plan", contenu=PLAN.replace("[x] E001", "[ ] E001"))),
                  tour(appel("terminer_etape", resume="plan écrit", passation="## Approche\nPython.", tests_reussis=True)),
                  *etape_reussie(1)])
    monkeypatch.setattr(R, "call_qwen", q)
    R.run_step(NOM)                                                           # PLAN : le serveur muet n'empêche rien
    assert common.load_status(NOM)["statut"] == "en_cours" and "E005" in plan(d)
    assert {"inspiration_chercher", "inspiration_detail"} <= set(q.appels[0]["outils"])
    n = len(q.appels)
    monkeypatch.setattr(R, "ENCHAINER", False)
    R.run_step(NOM)                                                           # étape E001 : plus d'outil d'inspiration
    assert "inspiration_chercher" not in q.appels[n]["outils"] and "regrouper_plan" in q.appels[n]["outils"]


# ══ 3. DURÉE ESTIMÉE ═════════════════════════════════════════════════════════════════════════════════════════════════
def test_estimer_duree_defaut_puis_moyenne_mesuree():
    est = common.estimer_duree(PLAN, {})
    assert (est["etapes"], est["mesuree"], est["min_par_etape"], est["minutes"]) == (4, False, common.DUREE_ETAPE_DEFAUT_MIN, 80)
    assert common.texte_estimation(est).startswith("Estimation : 4 étapes ≈ 1,3 h (20 min par étape, valeur par défaut")
    assert common.estimer_duree(PLAN, {"durees_etapes": [600, 600]})["mesuree"] is False       # 2 mesures : pas assez
    est = common.estimer_duree(PLAN, {"durees_etapes": [1200, 1800, 2400]})                     # moyenne 30 min
    assert (est["mesuree"], est["min_par_etape"], est["heures"]) == (True, 30.0, 2.0)
    assert "Estimation : 4 étapes ≈ 2 h (30 min par étape, moyenne mesurée sur 3 étapes du projet)" == common.texte_estimation(est)
    progressif = "## Partie 1\n- [ ] E1001 — a : b\n## Partie 2\n- [ ] E2000 — Détailler la partie 2 : étapes\n"
    est = common.estimer_duree(progressif, {})
    assert (est["etapes"], est["parties_a_detailler"]) == (1, 1) and "1 partie(s) pas encore détaillée(s)" in common.texte_estimation(est)
    assert "≈ 20 min" in common.texte_estimation(est)


def test_seuils_par_profil_coherents_avec_les_fourchettes():
    s = common.SEUIL_ESTIMATION_H
    assert set(s) == set(common.PROFILES) and s["gigantesque"] is None
    valeurs = [s[k] for k in common.PROFILE_ORDER[:-1]]
    assert valeurs == sorted(valeurs) and (s["petit"], s["projet"], s["moyen"]) == (4, 8, 16)
    for k in common.PROFILE_ORDER[:-1]:      # un plan au haut de sa fourchette n'est PAS renvoyé ; nettement au-dessus, si
        haut = int(common.PROFILES[k]["etapes"].split(" à ")[1])
        assert (haut - 2) * common.DUREE_ETAPE_DEFAUT_MIN / 60 <= s[k] < (haut + 2) * common.DUREE_ETAPE_DEFAUT_MIN / 60, k


def test_estimation_annoncee_apres_le_plan(projet):
    R.finish_step(NOM, "PLAN", R.StepEnd("ok", "plan écrit", "## Approche\nPython."), ctx("PLAN", planning=True))
    st = common.load_status(NOM)
    assert st["statut"] == "en_cours" and not st.get("replanifier")           # 4 étapes ≈ 1,3 h < repère « petit » (4 h)
    assert st["estimation"]["etapes"] == 4 and st["estimation"]["texte"].startswith("Estimation : 4 étapes ≈ 1,3 h")
    assert "Estimation : 4 étapes ≈ 1,3 h" in journal(projet) and "après l'écriture du plan" in journal(projet)
    etat = (projet / ".pilote/ETAT.md").read_text(encoding="utf-8")
    assert "## Estimation\nEstimation : 4 étapes ≈ 1,3 h" in etat and etat.startswith("## Approche")
    assert _git(projet, "status", "--porcelain").strip() == ""                # journal et passation partis avec le commit
    assert "Estimation" in _git(projet, "show", "HEAD:.pilote/ETAT.md")


def _gros_plan(n: int) -> str:
    return "## Partie 1 — Tout\n" + "".join(f"- [ ] E{i:03d} — brique {i} : test {i}\n" for i in range(1, n + 1))


def test_estimation_au_dessus_du_repere_un_seul_renvoi_au_regroupement(tmp_path, monkeypatch):
    d = _projet(tmp_path, monkeypatch, plan=_gros_plan(30))                    # petit : 30 × 20 min = 10 h > 4 h
    R.finish_step(NOM, "PLAN", R.StepEnd("ok", "plan écrit", "## Approche\nPython."), ctx("PLAN", planning=True))
    st = common.load_status(NOM)
    assert st["replanifier"] and st["replan_mode"] == "regroupement" and st["regroupement_demande"] is True
    assert "30 étapes ≈ 10 h" in st["replan_raison"] and "repère de 4 h" in st["replan_raison"] and "UNE fois" in journal(d)
    sid, mission, effort, tours = R._choose_mission(NOM, st, plan(d))
    assert (sid, effort, tours) == ("REPLAN", "high", R.PLANNING_ROUNDS)
    assert mission.startswith("MISSION : REGROUPEMENT DU PLAN") and "Il reste 30 étapes" in mission
    assert "modifier_plan" in mission and "RIEN n'est perdu" in mission
    # Qwen regroupe (session de planification : les suppressions d'étapes restantes sont permises)
    c = ctx("REPLAN", planning=True)
    ops = ([{"action": "remplacer", "etape": "E001", "lignes": "- [ ] E001 — briques 1 à 15 : tests 1 à 15"}]
           + [{"action": "supprimer", "etape": f"E{i:03d}"} for i in range(2, 16)]
           + [{"action": "remplacer", "etape": "E016", "lignes": "- [ ] E016 — briques 16 à 30 : tests 16 à 30"}]
           + [{"action": "supprimer", "etape": f"E{i:03d}"} for i in range(17, 31)])
    assert R.execute_tool(NOM, "modifier_plan", {"operations": ops}, c).startswith("Plan enregistré : 2 étapes")
    R.finish_step(NOM, "REPLAN", R.StepEnd("ok", "regroupé"), c)
    st = common.load_status(NOM)
    assert not st["replanifier"] and "replan_mode" not in st and "replan_raison" not in st and st["regroupement_demande"] is True
    assert "Regroupement du plan : 30 → 2 étapes restantes." in journal(d) and "après le regroupement du plan" in journal(d)
    assert st["estimation"]["etapes"] == 2
    # pas de boucle : même si un plan redevenait trop long, Pilote ne renvoie plus jamais regrouper de lui-même
    common.write_text(d / ".pilote/PLAN.md", _gros_plan(40))
    R.finish_step(NOM, "PLAN", R.StepEnd("ok", "plan récrit"), ctx("PLAN", planning=True))
    assert not common.load_status(NOM).get("replanifier")
    assert R._choose_mission(NOM, common.load_status(NOM), plan(d))[0] == "E001"


def test_regroupement_rate_jamais_bloquant(tmp_path, monkeypatch):
    d = _projet(tmp_path, monkeypatch, plan=_gros_plan(30))
    R.finish_step(NOM, "PLAN", R.StepEnd("ok", "plan écrit", "## Approche\nPython."), ctx("PLAN", planning=True))
    R.finish_step(NOM, "REPLAN", R.StepEnd("echec", "aucune conclusion après 80 tours"), ctx("REPLAN", planning=True))
    st = common.load_status(NOM)
    assert st["statut"] == "en_cours" and not st["replanifier"] and "replan_mode" not in st and st["essais"] == 0
    assert "Regroupement du plan non abouti" in journal(d) and len(common.parse_steps(plan(d))) == 30
    assert R._choose_mission(NOM, st, plan(d))[0] == "E001"                    # le projet continue avec son plan


def test_estimation_reactualisee_en_fin_de_partie_avec_la_moyenne_mesuree(projet):
    st = common.load_status(NOM)
    st["durees_etapes"] = [1200, 1200]
    common.save_status(NOM, st)
    for sid in ("E002", "E003"):
        c = {**ctx(sid), "t_debut": R.time.time() - 1200, "titre": "x"}
        R.execute_tool(NOM, "modifier_passation", {"section": "Pièges", "contenu": f"- {sid}"}, c)
        assert R.finish_step(NOM, sid, R.StepEnd("ok", f"{sid} faite"), c) is True
        if sid == "E002":
            assert "Estimation" not in journal(projet)                        # E002 ne termine pas la partie
    j = journal(projet)
    assert "Estimation : 2 étapes ≈ 40 min (20 min par étape, moyenne mesurée sur 4 étapes du projet) — fin de partie (E003)." in j
    assert len(common.load_status(NOM)["durees_etapes"]) == 4
    assert "## Estimation\nEstimation : 2 étapes" in (projet / ".pilote/ETAT.md").read_text(encoding="utf-8")


def test_chrono_d_etape_cumule_les_essais_rates(projet):
    c = {**ctx("E002"), "t_debut": R.time.time() - 400, "titre": "Addition"}
    assert R.finish_step(NOM, "E002", R.StepEnd("echec", "tests rouges"), c) is False
    st = common.load_status(NOM)
    assert st["temps_etape"]["sid"] == "E002" and 395 <= st["temps_etape"]["s"] <= 420 and st["essais"] == 1
    c = {**ctx("E002"), "t_debut": R.time.time() - 100, "titre": "Addition"}
    R.execute_tool(NOM, "modifier_passation", {"section": "Pièges", "contenu": "- neuf"}, c)
    assert R.finish_step(NOM, "E002", R.StepEnd("ok", "faite"), c) is True
    st = common.load_status(NOM)
    assert 495 <= st["durees_etapes"][-1] <= 530 and "temps_etape" not in st and st["etapes_rapides"] == 0   # 500 s ≥ 5 min


# ══ 4. VÉRIFICATION PROPORTIONNÉE ════════════════════════════════════════════════════════════════════════════════════
def test_parties_et_fin_de_partie():
    assert [t for t, _ in common.parties_du_plan(PLAN)] == ["## Partie 1 — Base", "## Partie 2 — Suite"]
    assert common.partie_de(PLAN, "E003") == 0 and common.partie_de(PLAN, "E004") == 1 and common.partie_de(PLAN, "E999") is None
    assert not common.termine_la_partie(PLAN, "E002") and not common.termine_la_partie(PLAN, "E004")
    assert common.termine_la_partie(PLAN.replace("[ ] E002", "[x] E002"), "E003") and common.termine_la_partie(PLAN.replace("[ ] E004", "[x] E004"), "E005")
    assert common.termine_la_partie(PLAN.replace("[ ] E003", "[!] E003"), "E002")       # une étape bloquée ne compte pas
    sans_titre = "- [ ] E001 — a : b\n- [ ] E002 — c : d\n"
    assert not common.termine_la_partie(sans_titre, "E001")                 # plan sans titre de partie = une seule partie
    assert common.termine_la_partie(sans_titre.replace("[ ] E001", "[x] E001"), "E002")
    assert common.extrait_partie(PLAN, "E004") == "## Partie 2 — Suite\n- [ ] E004 — Affichage : test affichage\n- [ ] E005 — Livraison : paquet construit"


def test_mission_etape_ordinaire_tests_concernes_fin_de_partie_verification_complete(projet):
    st = {"statut": "en_cours", "profil": "projet"}
    sid, mission, _, _ = R._choose_mission(NOM, st, PLAN)
    assert sid == "E002" and "VÉRIFICATION PROPORTIONNÉE" in mission and "tests CONCERNÉS" in mission
    assert "FIN DE PARTIE" not in mission and "TOUS les tests du projet" not in mission and "suite complète" not in mission
    sid, mission, _, _ = R._choose_mission(NOM, st, PLAN.replace("[ ] E002", "[x] E002"))
    assert sid == "E003" and "VÉRIFICATION PROPORTIONNÉE" not in mission
    assert "FIN DE PARTIE : vérification complète obligatoire — E003 est la dernière étape de sa partie" in mission
    assert "TOUTE la suite de tests" in mission and "compilations croisées" in mission and "relance la suite complète" in mission
    for niveau in common.READING.values():                                    # chaque niveau a ses deux consignes
        assert "suite complète" not in niveau["consigne_etape"] and "concernés" in niveau["consigne_etape"]


def test_controle_du_niveau_de_lecture_toujours_applique(projet):
    c = {**ctx("E002"), "verif_proportionnee": True}
    out = R.execute_tool(NOM, "terminer_etape", {"resume": "fait", "tests_reussis": True}, c)
    assert out.startswith("Refusé (niveau de lecture") and "aucun test" in out             # léger : au moins un test lancé
    st = common.load_status(NOM)
    st["lecture"] = "normal"
    common.save_status(NOM, st)
    c.update(seq=5, last_exec=2, last_write=4)
    out = R.execute_tool(NOM, "terminer_etape", {"resume": "fait", "tests_reussis": True}, c)
    assert out.startswith("Refusé (niveau de lecture normale)") and "relance les tests concernés" in out
    c["verif_proportionnee"] = False                                          # fin de partie : la suite complète
    assert "relance la suite complète" in R.execute_tool(NOM, "terminer_etape", {"resume": "fait", "tests_reussis": True}, c)


# ══ 5a. ENCHAÎNEMENT ═════════════════════════════════════════════════════════════════════════════════════════════════
def _conversation_valide(messages: list[dict]) -> None:
    """Chaque appel d'outil de Qwen a sa réponse avant le message suivant qui n'est pas une réponse d'outil."""
    for i, m in enumerate(messages):
        if m["role"] != "assistant" or not m.get("tool_calls"):
            continue
        attendus = {tc["id"] for tc in m["tool_calls"]}
        j = i + 1
        while j < len(messages) and messages[j]["role"] == "tool":
            attendus.discard(messages[j]["tool_call_id"])
            j += 1
        assert not attendus, f"appels sans réponse au message {i} : {attendus}"


def test_enchainement_reussi_meme_conversation_puis_arret_en_fin_de_partie(projet, monkeypatch):
    q = FauxQwen([*etape_reussie(2), *etape_reussie(3), *etape_reussie(4)])
    monkeypatch.setattr(R, "call_qwen", q)
    R.run_step(NOM)
    assert faites(projet) == ["E001", "E002", "E003"]                         # E004 est dans une autre partie : contexte neuf
    assert sujets(projet)[:2] == ["E003 : fichier 3 écrit", "E002 : fichier 2 écrit"]       # un commit par étape
    assert len(q.appels) == 4 and [a["nb"] for a in q.appels] == sorted(a["nb"] for a in q.appels)
    dernier = q.appels[3]["messages"]
    assert dernier[0] == q.appels[0]["messages"][0] and dernier[1] == q.appels[0]["messages"][1]   # même conversation (préfixe)
    relais = [m["content"] for m in dernier if m["role"] == "user" and "ÉTAPE SUIVANTE" in str(m["content"])]
    assert len(relais) == 1 and relais[0].startswith("✅ E002 est validée et commitée.")
    assert "# OBJECTIF" not in relais[0] and "# PASSATION" not in relais[0]    # mission allégée
    assert "## Partie 1 — Base" in relais[0] and "E004" not in relais[0] and "- [x] E002" in relais[0]
    assert "MISSION : réalise UNIQUEMENT l'étape E003" in relais[0] and "FIN DE PARTIE" in relais[0]
    assert "FIN DE PARTIE" not in dernier[1]["content"] and "VÉRIFICATION PROPORTIONNÉE" in dernier[1]["content"]
    _conversation_valide(dernier)
    assert any(m["role"] == "tool" and m["content"] == "E002 validée et commitée." for m in dernier)
    st = common.load_status(NOM)
    assert len(st["durees_etapes"]) == 2 and st["etape"] is None and st["essais"] == 0     # chrono par étape
    assert "E002 terminée" in journal(projet) and "E003 terminée" in journal(projet) and "fin de partie (E003)" in journal(projet)
    n = len(q.appels)
    R.run_step(NOM)                                                           # E004 : conversation NEUVE
    assert len(q.appels[n]["messages"]) == 2 and "MISSION : réalise UNIQUEMENT l'étape E004" in q.appels[n]["messages"][1]["content"]
    assert "ÉTAPE SUIVANTE" not in q.appels[n]["messages"][1]["content"] and "# PASSATION" in q.appels[n]["messages"][1]["content"]


def test_enchainement_echec_n_annule_que_l_etape_en_cours(projet, monkeypatch):
    q = FauxQwen([*etape_reussie(2),
                  tour(appel("ecrire_fichier", chemin="f3.py", contenu="cassé\n"), appel("executer", commande="pytest -q")),
                  tour(appel("terminer_etape", resume="les tests de la soustraction échouent", tests_reussis=False)),
                  *etape_reussie(3)])
    monkeypatch.setattr(R, "call_qwen", q)
    R.run_step(NOM)
    assert faites(projet) == ["E001", "E002"] and sujets(projet)[0] == "E002 : fichier 2 écrit"
    assert (projet / "f2.py").exists() and not (projet / "f3.py").exists()    # E002 acquise, travail de E003 annulé
    st = common.load_status(NOM)
    assert st["essais"] == 1 and st["statut"] == "en_cours" and st["temps_etape"]["sid"] == "E003"
    assert "E003 échouée (essai 1/3)" in journal(projet)
    patch = R.TENTATIVES / NOM / "E003-essai1.patch"
    assert patch.exists() and "f3.py" in patch.read_text() and "f2.py" not in patch.read_text()   # seul E003 dans le patch
    n = len(q.appels)
    R.run_step(NOM)                                                           # nouvel essai de E003 : contexte NEUF
    assert len(q.appels[n]["messages"]) == 2 and "TON ESSAI PRÉCÉDENT" in q.appels[n]["messages"][1]["content"]
    assert faites(projet) == ["E001", "E002", "E003"] and common.load_status(NOM)["essais"] == 0


def test_enchainement_seuil_de_contexte(projet, monkeypatch):
    assert R.SEUIL_ENCHAINEMENT == int(0.40 * 262_144) and R.ENCHAINEMENT_MAX == 4 and R.CONTEXTE_QWEN == 262_144
    monkeypatch.setattr(R, "SEUIL_ENCHAINEMENT", 50)                           # la conversation dépasse déjà 50 jetons
    q = FauxQwen([*etape_reussie(2), *etape_reussie(3)])
    monkeypatch.setattr(R, "call_qwen", q)
    R.run_step(NOM)
    assert faites(projet) == ["E001", "E002"] and len(q.appels) == 2
    R.run_step(NOM)
    assert faites(projet) == ["E001", "E002", "E003"] and len(q.appels[2]["messages"]) == 2      # contexte neuf


def test_enchainement_au_plus_quatre_etapes_par_conversation(tmp_path, monkeypatch):
    d = _projet(tmp_path, monkeypatch, plan=_gros_plan(7))
    q = FauxQwen([t for i in range(1, 8) for t in etape_reussie(i)])
    monkeypatch.setattr(R, "call_qwen", q)
    R.run_step(NOM)
    assert faites(d) == ["E001", "E002", "E003", "E004"] and len(q.appels) == 8
    R.run_step(NOM)
    assert faites(d) == [f"E00{i}" for i in range(1, 8)]                       # les 3 suivantes (E007 termine la partie)
    assert len(q.appels[8]["messages"]) == 2


def test_enchainement_desactivable_et_alternance_entre_projets(projet, tmp_path, monkeypatch):
    q = FauxQwen([*etape_reussie(2), *etape_reussie(3)])
    monkeypatch.setattr(R, "call_qwen", q)
    monkeypatch.setattr(R, "ENCHAINER", False)
    R.run_step(NOM)
    assert faites(projet) == ["E001", "E002"]
    monkeypatch.setattr(R, "ENCHAINER", True)
    common.create_project("autre-t", "Un autre projet actif.", "mini")        # statut « planification » = actif
    R.run_step(NOM)                                                           # E003 puis rien : un autre projet attend
    common.write_text(projet / ".pilote/PLAN.md", plan(projet))
    assert faites(projet) == ["E001", "E002", "E003"]
    assert R._enchainer(NOM, "E003", {"enchainable": True}, [], 1) is None


def test_enchainement_refuse_sans_commit_ou_si_replanification(projet, monkeypatch):
    c = {**ctx("E002"), "enchainable": True, "t_debut": R.time.time(), "titre": "Addition"}
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    assert R._enchainer(NOM, "E002", c, list(msgs), 1) is None                 # dernier commit ≠ « E002 : … »
    R.execute_tool(NOM, "modifier_passation", {"section": "Pièges", "contenu": "- neuf"}, c)
    assert R.finish_step(NOM, "E002", R.StepEnd("ok", "faite"), c) is True
    (projet / "reste.txt").write_text("non commité\n")
    assert R._enchainer(NOM, "E002", c, list(msgs), 1) is None                 # dossier non propre
    (projet / "reste.txt").unlink()
    assert R._enchainer(NOM, "E002", {**c, "enchainable": False}, list(msgs), 1) is None
    st = common.load_status(NOM)
    common.save_status(NOM, {**st, "replanifier": True})
    assert R._enchainer(NOM, "E002", c, list(msgs), 1) is None                 # re-planification en attente
    common.save_status(NOM, {**st, "statut": "pause"})
    assert R._enchainer(NOM, "E002", c, list(msgs), 1) is None                 # projet mis en pause
    common.save_status(NOM, st)
    m = list(msgs)
    sid, tours, nouveau = R._enchainer(NOM, "E002", c, m, 1)
    assert sid == "E003" and tours == common.PROFILES["petit"]["tours"] and nouveau["sid"] == "E003"
    assert nouveau["seq"] == 0 and "last_exec" not in nouveau and nouveau["essai"] == 0   # contrôles d'étape remis à zéro
    assert nouveau["verif_proportionnee"] is False and common.load_status(NOM)["etape"] == "E003"
    assert m[-1]["role"] == "user" and "ÉTAPE SUIVANTE" in m[-1]["content"]


def test_etape_ordinaire_seulement(projet):
    st = {"statut": "en_cours", "profil": "petit"}
    assert R._etape_ordinaire(NOM, st, "E002", "Addition : test")
    assert not R._etape_ordinaire(NOM, st, "PLAN", "") and not R._etape_ordinaire(NOM, st, "DECOUPE", "")
    assert not R._etape_ordinaire(NOM, st, "E2000", "Détailler la partie 2 : étapes")
    assert not R._etape_ordinaire(NOM, {**st, "animation": True}, "E002", "Addition : test")


# ══ 5b. REGROUPER / DESCENDRE DE PROFIL ══════════════════════════════════════════════════════════════════════════════
def test_regrouper_plan_declenche_une_replanification_de_regroupement(projet):
    noms = [t["function"]["name"] for t in R.TOOLS]
    assert "regrouper_plan" in noms and R.FN_ALIASES["regroup_plan"] == "regrouper_plan"
    out = R.execute_tool(NOM, "regrouper_plan", {"raison": "étapes de 3 minutes"}, ctx())
    assert out.startswith("Regroupement enregistré")
    st = common.load_status(NOM)
    assert st["replanifier"] and st["replan_mode"] == "regroupement" and "étapes de 3 minutes" in st["replan_raison"]
    sid, mission, _, _ = R._choose_mission(NOM, st, PLAN)
    assert sid == "REPLAN" and mission.startswith("MISSION : REGROUPEMENT DU PLAN") and "Il reste 4 étapes" in mission
    # hors planification, modifier_plan refuse toujours de supprimer une étape restante ; en regroupement il le permet
    ops = {"operations": [{"action": "remplacer", "etape": "E002", "lignes": "- [ ] E002 — Addition et soustraction : tests des deux"},
                          {"action": "supprimer", "etape": "E003"}]}
    assert R.execute_tool(NOM, "modifier_plan", ops, ctx()).startswith("Refusé")
    assert R.execute_tool(NOM, "modifier_plan", ops, ctx("REPLAN", planning=True)).startswith("Plan enregistré : 4 étapes")
    assert "[x] E001" in plan(projet) and "E003" not in plan(projet)          # étapes faites intactes
    assert R.execute_tool(NOM, "regrouper_plan", {"raison": "x"}, ctx("REPLAN", planning=True)).startswith("Tu es déjà")


def test_regroupements_limites_par_projet(projet):
    for _ in range(R.REGROUPEMENTS_MAX):
        assert R.execute_tool(NOM, "regrouper_plan", {"raison": "x"}, ctx()).startswith("Regroupement enregistré")
    assert R.execute_tool(NOM, "regrouper_plan", {"raison": "x"}, ctx()).startswith("Refusé")
    assert R.execute_tool(NOM, "changer_profil", {"profil": "mini", "raison": "x"}, ctx()).startswith("Refusé")


def test_changer_profil_vers_le_bas_regroupe_vers_le_haut_replanifie(projet):
    st = common.load_status(NOM)
    st["profil"] = "moyen"
    common.save_status(NOM, st)
    out = R.execute_tool(NOM, "changer_profil", {"profil": "petit", "raison": "bien plus simple que prévu"}, ctx())
    assert out.startswith("Profil enregistré : Petit projet") and "regroupées" in out and "5 à 12" in out
    st = common.load_status(NOM)
    assert st["profil"] == "petit" and st["replanifier"] and st["replan_mode"] == "regroupement"
    assert "Moyen projet → Petit projet" in journal(projet)
    assert R.execute_tool(NOM, "changer_profil", {"profil": "petit", "raison": "x"}, ctx()).startswith("Refusé : le profil est déjà")
    out = R.execute_tool(NOM, "changer_profil", {"profil": "projet", "raison": "finalement plus gros"}, ctx())
    st = common.load_status(NOM)
    assert out.startswith("Profil enregistré : Projet") and st["replanifier"] and "replan_mode" not in st
    assert R._choose_mission(NOM, st, PLAN)[1].startswith("MISSION : RE-PLANIFICATION.")
    R.execute_tool(NOM, "regrouper_plan", {"raison": "x"}, ctx())             # une demande explicite annule le mode regroupement
    R.execute_tool(NOM, "demander_replanification", {"raison": "plan faux"}, ctx())
    assert "replan_mode" not in common.load_status(NOM)


def test_regrouper_plan_pendant_une_etape_empeche_l_enchainement(projet, monkeypatch):
    q = FauxQwen([tour(appel("ecrire_fichier", chemin="f2.py", contenu="x = 2\n"), appel("executer", commande="pytest -q")),
                  tour(appel("regrouper_plan", raison="étapes trop fines"),
                       appel("modifier_passation", section="Pièges", contenu="- regrouper"),
                       appel("terminer_etape", resume="fichier 2 écrit", tests_reussis=True)),
                  tour(appel("modifier_plan", operations=[{"action": "remplacer", "etape": "E004", "lignes": "- [ ] E004 — Affichage et livraison : paquet construit"},
                                                          {"action": "supprimer", "etape": "E005"}])),
                  tour(appel("modifier_passation", section="PROCHAINE ÉTAPE — mode d'emploi", contenu="Faire E003."),
                       appel("terminer_etape", resume="étapes regroupées", tests_reussis=True))])
    monkeypatch.setattr(R, "call_qwen", q)
    R.run_step(NOM)
    assert faites(projet) == ["E001", "E002"] and len(q.appels) == 2          # pas d'enchaînement : regroupement d'abord
    R.run_step(NOM)                                                           # session REPLAN « regroupement », contexte neuf
    assert "MISSION : REGROUPEMENT DU PLAN" in q.appels[2]["messages"][1]["content"]
    assert "inspiration_chercher" in q.appels[2]["outils"]
    st = common.load_status(NOM)
    assert not st["replanifier"] and "replan_mode" not in st and "E005" not in plan(projet)
    assert "Regroupement du plan : 3 → 2 étapes restantes." in journal(projet)


def test_pilote_changer_profil_du_chat_vers_le_bas_regroupe(projet):
    PM = pytest.importorskip("pilote_mcp")
    st = common.load_status(NOM)
    st["profil"] = "moyen"
    common.save_status(NOM, st)
    PM.pilote_changer_profil(NOM, "petit")
    st = common.load_status(NOM)
    assert st["replanifier"] and st["replan_mode"] == "regroupement" and "utilisateur" in st["replan_raison"]
    PM.pilote_changer_profil(NOM, "gros")
    st = common.load_status(NOM)
    assert st["replanifier"] and "replan_mode" not in st
    st["estimation"] = {"texte": "Estimation : 4 étapes ≈ 1 h (…)", "calculee": "2026-11-18 13:00:00"}
    common.save_status(NOM, st)
    assert "Estimation : 4 étapes ≈ 1 h" in PM.pilote_etat(NOM)
    assert "maximum conseillé" in PM.pilote_profils()


# ══ 5c. SIGNAL « ÉTAPES TROP PETITES » ═══════════════════════════════════════════════════════════════════════════════
def test_signal_apres_trois_etapes_de_moins_de_cinq_minutes(tmp_path, monkeypatch):
    d = _projet(tmp_path, monkeypatch, plan=_gros_plan(9))
    st = common.load_status(NOM)
    assert R.SIGNAL_ETAPES_RAPIDES not in R._choose_mission(NOM, st, plan(d))[1]
    for i, sid in enumerate(("E001", "E002", "E003"), 1):                     # trois étapes de 2 min
        c = {**ctx(sid), "t_debut": R.time.time() - 120, "titre": "brique"}
        R.execute_tool(NOM, "modifier_passation", {"section": "Pièges", "contenu": f"- {sid}"}, c)
        R.finish_step(NOM, sid, R.StepEnd("ok", "faite"), c)
        assert common.load_status(NOM)["etapes_rapides"] == i
    st = common.load_status(NOM)
    mission = R._choose_mission(NOM, st, plan(d))[1]
    assert R.SIGNAL_ETAPES_RAPIDES in mission and "tes étapes sont trop petites" in mission and "regrouper_plan" in mission
    assert "modifier_plan" in R.SIGNAL_ETAPES_RAPIDES and "moins de 5 min" in R.SIGNAL_ETAPES_RAPIDES
    # le signal est donné une fois par série : le début de l'étape remet le compteur à zéro
    q = FauxQwen([*etape_reussie(4)])
    monkeypatch.setattr(R, "call_qwen", q)
    monkeypatch.setattr(R, "ENCHAINER", False)
    R.run_step(NOM)
    assert "tes étapes sont trop petites" in q.appels[0]["messages"][1]["content"]
    st = common.load_status(NOM)
    assert st["etapes_rapides"] == 1                                          # remis à 0 puis E004 (rapide) = 1
    assert R.SIGNAL_ETAPES_RAPIDES not in R._choose_mission(NOM, st, plan(d))[1]
    # une étape lente casse la série ; trop peu d'étapes restantes : pas de signal
    c = {**ctx("E005"), "t_debut": R.time.time() - 900, "titre": "brique"}
    R.execute_tool(NOM, "modifier_passation", {"section": "Pièges", "contenu": "- E005"}, c)
    R.finish_step(NOM, "E005", R.StepEnd("ok", "faite"), c)
    assert common.load_status(NOM)["etapes_rapides"] == 0
    assert R.SIGNAL_ETAPES_RAPIDES not in R._choose_mission(NOM, {"statut": "en_cours", "profil": "petit", "etapes_rapides": 5},
                                                              _gros_plan(3))[1]


# ══ ESSAI À SEC : le plan archivé du projet guitare ══════════════════════════════════════════════════════════════════
def test_essai_a_sec_plan_guitare_archive():
    if not GUITARE.exists():
        pytest.skip("archive du projet guitare absente")
    p = GUITARE.read_text(encoding="utf-8")
    restantes = sum(1 for st, _, _ in common.parse_steps(p) if st == " ")
    est = common.estimer_duree(p, {})
    assert len(common.parse_steps(p)) == 122 and len(common.parties_du_plan(p)) == 10 and est["etapes"] == restantes == 91
    # l'ancien plan dépasse le repère de tous les profils « complets » : le nouveau système l'aurait renvoyé au regroupement
    assert est["heures"] > common.SEUIL_ESTIMATION_H["moyen"] > common.SEUIL_ESTIMATION_H["projet"]
    complet = common.estimer_duree(p.replace("- [x] ", "- [ ] "), {})
    assert complet["etapes"] == 122 and complet["heures"] == 40.7
    # un plan regroupé (1 à 3 étapes par partie de l'ancien plan : 13 à 19 étapes) tient sous le repère du profil « Projet »
    regroupe = "".join(f"## Partie {i}\n- [ ] E{i}01 — a : b\n- [ ] E{i}02 — c : d\n" for i in range(8))
    assert common.estimer_duree(regroupe, {})["heures"] == 5.3 < common.SEUIL_ESTIMATION_H["projet"]
