"""Tests des corrections du 19/11/2026 (« des contrôles qui coûtent peu ») — suite de la course V12 (> 2 h 30) :
1. mesure de jouabilité STABLE (référence, empreinte, reprise) ; 2. barrière de mesure seulement sur un jeu mesurable,
jamais redemandée pour un code inchangé ; 3. un refus de terminer_etape laisse toujours des tours ; 4. limite de tours :
point d'étape commité (travail sain) ou travail réappliqué par Pilote, jamais jeté ; 5. sur-place (même zone réécrite,
captures en série) ; 6. plan sans plan enregistré = refus ; 7. travail gardé à la pause ; 8. jeu_apercu : touches
simultanées, niveau direct, JavaScript ; 9. images retirées par lots ; 10. consignes de plan des jeux.

Projets JETABLES dans une racine temporaire, Qwen SIMULÉ (Halogen n'est jamais appelé), vraies opérations git.

  cd ~/scripts/pilote && uv run --with pytest --with requests --with pillow python -m pytest -q tests/test_vitesse_controles.py
"""
from __future__ import annotations

import importlib.util
import itertools
import json
import subprocess
import sys
from pathlib import Path

import pytest

PILOTE = Path(__file__).resolve().parent.parent
if str(PILOTE) not in sys.path:
    sys.path.insert(0, str(PILOTE))

import common  # noqa: E402
import guide_decision as GD  # noqa: E402
import jeu_mesure as JM  # noqa: E402
import jeu_web  # noqa: E402

_spec = importlib.util.spec_from_file_location("runner_vitesse", PILOTE / "runner.py")
R = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(R)

NOM = "plume-t"
OBJECTIF = "Un jeu de plateforme 2D en HTML/JS pur, avec un renard."
PLAN = """# Plan
## Partie 1 — Logique
- [ ] E001 — Physique : tests de saut verts
## Partie 2 — Jeu
- [ ] E002 — Niveaux et rendu : jeu jouable
- [ ] E003 — Finitions : vérification complète
"""
ETAT = "## Architecture\n- src/physique.js\n\n## PROCHAINE ÉTAPE — mode d'emploi\nFaire E001.\n"
_cpt = itertools.count(1)


# ── outils de test ───────────────────────────────────────────────────────────────────────────────────────────────────
def appel(nom: str, **args) -> dict:
    return {"id": f"a{next(_cpt)}", "type": "function", "function": {"name": nom, "arguments": json.dumps(args, ensure_ascii=False)}}


def tour(*appels) -> dict:
    return {"content": "", "tool_calls": list(appels)}


class FauxQwen:
    def __init__(self, tours, defaut=None):
        self.tours, self.appels, self.defaut = list(tours), [], defaut

    def __call__(self, messages, effort, tools=None, plafond=None):
        self.appels.append({"messages": json.loads(json.dumps(messages)), "effort": effort})
        if not self.tours:
            return self.defaut() if self.defaut else tour(appel("signaler_blocage", raison="script du test épuisé"))
        return self.tours.pop(0)


def _git(d: Path, *a) -> str:
    return subprocess.run(["git", *a], cwd=d, capture_output=True, text=True, check=True).stdout


TESTS_OK = "code de sortie : 0\n--- stdout ---\n# pass 3\n# fail 0\n--- stderr ---\n"
TESTS_KO = "code de sortie : 1\n--- stdout ---\n# pass 2\n# fail 1\n--- stderr ---\n"


@pytest.fixture
def projet(tmp_path, monkeypatch):
    projets = tmp_path / "projets"
    projets.mkdir()
    monkeypatch.setattr(common, "PROJECTS_ROOT", projets)
    monkeypatch.setattr(common, "BACKUP_ROOT", projets / ".sauvegardes")
    monkeypatch.setattr(R, "BACKUP_ROOT", projets / ".sauvegardes")
    monkeypatch.setattr(R, "TENTATIVES", tmp_path / "tentatives")
    monkeypatch.setattr(R, "MESURES_ETAT", tmp_path / "mesures")
    monkeypatch.setattr(R, "_suivi", lambda *a, **k: None)
    monkeypatch.setattr(R, "backup_project", lambda *a, **k: None)
    monkeypatch.setattr(R, "_pixel", lambda name: False)
    monkeypatch.setattr(R, "REPARTITION_AUTO", False)
    monkeypatch.setattr(R, "_run_command", lambda name, command, delay, ctx=None: TESTS_OK)
    common.create_project(NOM, OBJECTIF, "mini")
    d = common.project_dir(NOM)
    common.write_text(d / ".pilote/PLAN.md", PLAN)
    common.write_text(d / ".pilote/ETAT.md", ETAT)
    common.write_text(d / "index.html", "<canvas></canvas><script type=module src=src/main.js></script>\n")
    common.write_text(d / "src/physique.js", "export const G = 1000;\n")
    _git(d, "config", "user.name", "Pilote Qwen")
    _git(d, "config", "user.email", "pilote@localhost")
    _git(d, "add", "-A")
    _git(d, "commit", "-q", "-m", "départ")
    st = common.load_status(NOM)
    st.update(statut="en_cours", profil="mini")
    common.save_status(NOM, st)
    return d


def plan(d):
    return (d / ".pilote/PLAN.md").read_text(encoding="utf-8")


def journal(d):
    return (d / ".pilote/JOURNAL.md").read_text(encoding="utf-8")


def faites(d):
    return [s for st, s, _ in common.parse_steps(plan(d)) if st == "x"]


def cocher(d, *sids):
    p = plan(d)
    for s in sids:
        p = common.set_step_state(p, s, "x")
    common.write_text(d / ".pilote/PLAN.md", p)
    _git(d, "add", "-A")
    _git(d, "commit", "-q", "-m", "étapes faites")


def ctx(sid="E001", **k) -> dict:
    return {"planning": False, "profile": "mini", "seq": 5, "sid": sid, "t_debut": 0.0, "last_exec": 4, "last_write": 3,
            "effort": "low", **k}


def sans_releve(monkeypatch, plafond=None):
    """Pas de relève de réflexion ni de DeepSeek dans ces tests ; plafond absolu de tours réglable."""
    monkeypatch.setattr(R, "_escalader", lambda *a, **k: None)
    if plafond is not None:
        monkeypatch.setattr(R, "TOURS_PLAFOND_ABSOLU", plafond)


PASSATION = appel("modifier_passation", section="PROCHAINE ÉTAPE — mode d'emploi", contenu="Suite.")


# ══ 1. MESURE STABLE ═════════════════════════════════════════════════════════════════════════════════════════════════
# Donnée RÉELLE : mesure brute du jeu de la V12 au commit E004 (4 niveaux), prise le 19/11/2026 avec la sonde.
V12 = json.loads((Path(__file__).parent / "donnees/mesure_v12_e004.json").read_text())


def mesure(en_lair=0.63, vitesse=None, saut=1.0, vue=None, grilles=None):
    m = json.loads(json.dumps(V12))
    m["saut"] = {"hauteur": V12["saut"]["hauteur"] * saut, "enLair": en_lair, "decolle": True}
    if vitesse:
        m["vitesse"] = vitesse
    if vue:
        m["vue"] = vue
    if grilles is not None:
        m["grilles"] = grilles
    return m


def test_rejeu_v12_22h48_meme_code_mesure_qui_bascule():
    """V12 : 22:46 ✅ (0,63 s en l'air) ; 22:48, code inchangé, ❌ sur les niveaux 1, 3 et 4 (0,59 s lu)."""
    bon, bruite = mesure(0.63), mesure(0.59)
    assert JM.verdict(bon)["ok"]
    v = JM.verdict(bruite)                                                     # l'ancien comportement, rejoué
    assert not v["ok"] and v["chiffres"]["niveaux"] == ["❌", "✅ 6 sauts", "❌", "❌"]
    assert any("LIMITE" in x for x in v["problemes"])
    v = JM.verdict(bruite, reference=bon)                                      # le nouveau : même jeu que la référence ✅
    assert v["ok"] and "bruit de mesure" in v["chiffres"]["note"] and v["chiffres"]["niveaux"] == ["✅ 6 sauts"] * 4
    # un jeu DIFFÉRENT n'est jamais sauvé par la référence
    moins = json.loads(json.dumps(V12["grilles"]))
    moins[0]["lignes"][0] = "#" + moins[0]["lignes"][0][1:]
    assert not JM.verdict(mesure(0.59, grilles=moins), reference=bon)["ok"]    # niveaux retouchés
    assert not JM.verdict(mesure(0.50), reference=bon)["ok"]                   # temps en l'air vraiment différent (> 10 %)
    assert not JM.verdict(mesure(0.59, vitesse=110.0), reference=bon)["ok"]    # vitesse changée
    assert not JM.verdict(mesure(0.59, saut=0.9), reference=bon)["ok"]         # saut changé


def test_un_vrai_defaut_reste_refuse_malgre_la_reference():
    petit = mesure(0.59, vue={"largeur": 400, "hauteur": 600})                 # héros devenu trop petit à l'écran
    v = JM.verdict(petit, reference=mesure(0.63))
    assert not v["ok"] and any("trop petit" in x for x in v["problemes"])


def test_sonde_trois_sauts_mediane():
    js = (PILOTE / "jeu_mesurer.cjs").read_text()
    assert "for (let i = 0; i < 3; i++)" in js and "mediane(res.sauts.map(s => s.enLair))" in js
    assert V12["sauts"][0]["enLair"] < 0.60 < V12["saut"]["enLair"]            # 1er saut court (0,58 s), médiane 0,63 s


def test_empreinte_ignore_tests_et_pilote(tmp_path):
    (tmp_path / "src").mkdir(); (tmp_path / "tests").mkdir(); (tmp_path / ".pilote").mkdir()
    (tmp_path / "index.html").write_text("a")
    (tmp_path / "src/main.js").write_text("b")
    e = JM.empreinte(tmp_path)
    (tmp_path / "tests/x.test.js").write_text("t")
    (tmp_path / ".pilote/ETAT.md").write_text("p")
    (tmp_path / "NOTES.md").write_text("n")
    assert JM.empreinte(tmp_path) == e                                         # tests, passation, notes : même jeu
    (tmp_path / "src/main.js").write_text("c")
    assert JM.empreinte(tmp_path) != e


def test_mesurer_reprend_un_code_inchange(tmp_path):
    jeu = tmp_path / "jeu"
    (jeu / "src").mkdir(parents=True)
    (jeu / "index.html").write_text("a")
    (jeu / "src/main.js").write_text("b")
    etat = tmp_path / "etat" / "jeu.json"
    lus = iter([mesure(0.63), mesure(0.59), mesure(0.59)])
    appels = []

    def sonde(d):
        appels.append(1)
        return next(lus)

    v1 = JM.mesurer(jeu, etat, sonder=sonde)
    assert v1["ok"] and len(appels) == 1 and etat.is_file() and JM.deja_conforme(jeu, etat)
    v2 = JM.mesurer(jeu, etat, sonder=sonde)
    assert v2["ok"] and v2["repris"] and len(appels) == 1 and "INCHANGÉ" in v2["texte"]     # pas de nouvelle mesure
    (jeu / "src/rendu.js").write_text("// décor en parallaxe")                 # retouche visuelle : le code change
    assert not JM.deja_conforme(jeu, etat)
    v3 = JM.mesurer(jeu, etat, sonder=sonde)                                   # re-mesure bruitée (0,59 s) du même jeu
    assert len(appels) == 2 and v3["ok"] and JM.deja_conforme(jeu, etat)       # … qui ne bascule plus à ❌
    assert not JM.mesurer(jeu, None, sonder=sonde)["ok"]                       # sans état : l'ancien comportement


def test_mesure_ko_non_gardee(tmp_path):
    jeu = tmp_path / "jeu"
    jeu.mkdir()
    (jeu / "index.html").write_text("a")
    etat = tmp_path / "e.json"
    v = JM.mesurer(jeu, etat, sonder=lambda d: {"erreurs": ["contrat de mesure incomplet : window.__mesure absent"]})
    assert not v["ok"] and not etat.exists() and not JM.deja_conforme(jeu, etat)


# ══ 2. BARRIÈRE DE MESURE ════════════════════════════════════════════════════════════════════════════════════════════
def test_barriere_mesure_seulement_si_jeu_mesurable(projet):
    assert R._plateforme(NOM)
    c = ctx("E001")
    assert common.termine_la_partie(plan(projet), "E001")
    assert R._plateforme_barriere(NOM, c) == ""                                # E001 : pas de contrat → pas d'exigence
    common.write_text(projet / "tests/mesure.test.js", "window.__mesure")      # un test n'est pas le jeu
    assert R._plateforme_barriere(NOM, c) == ""
    common.write_text(projet / "src/main.js", "window.__mesure = {};\n")
    assert "jeu_mesurer" in R._plateforme_barriere(NOM, c)                     # jeu mesurable : barrière active
    c["jeu_mesures"] = [{"t": 4e9, "ok": False, "problemes": ["saut trop bas"]}]
    assert "saut trop bas" in R._plateforme_barriere(NOM, c)
    c["jeu_mesures"].append({"t": 4e9, "ok": True, "problemes": []})
    assert R._plateforme_barriere(NOM, c) == ""


def test_barriere_mesure_absolue_a_la_derniere_etape(projet):
    cocher(projet, "E001", "E002")
    assert R._derniere_etape(NOM, "E003") and not R._mesurable(NOM)
    assert "jeu_mesurer" in R._plateforme_barriere(NOM, ctx("E003"))           # dernière étape : jamais sans mesure


def test_barriere_mesure_accepte_un_code_deja_mesure(projet, monkeypatch):
    common.write_text(projet / "src/main.js", "window.__mesure = {};\n")
    monkeypatch.setattr(JM, "_sonder", lambda d: mesure(0.63))
    c = ctx("E001")
    assert R.execute_tool(NOM, "jeu_mesurer", {}, c).startswith("📏 jeu_mesurer — ✅")
    neuf = ctx("E001")                                                         # étape suivante : contexte d'étape NEUF
    assert R._plateforme_barriere(NOM, neuf) == ""                             # code inchangé : rien à re-mesurer
    monkeypatch.setattr(JM, "_sonder", lambda d: (_ for _ in ()).throw(AssertionError("sonde relancée")))
    assert "INCHANGÉ" in R.execute_tool(NOM, "jeu_mesurer", {}, neuf)
    common.write_text(projet / "src/main.js", "window.__mesure = {}; // retouche\n")
    # 19/11/2026 (audit) : test instable 1 fois sur 5 — l'heure d'un fichier vient de l'horloge grossière du noyau et
    # pouvait précéder de quelques ms celle de la mesure prise juste avant ; en vrai, des secondes les séparent.
    import os, time
    os.utime(projet / "src/main.js", (time.time() + 2, time.time() + 2))
    assert "jeu_mesurer" in R._plateforme_barriere(NOM, neuf)                  # le jeu a changé : mesure redemandée


def test_trois_mesures_ko_rappel_de_methode(projet, monkeypatch):
    monkeypatch.setattr(JM, "_sonder", lambda d: {"erreurs": ["contrat de mesure incomplet"]})
    c = ctx("E002")
    sorties = [R.execute_tool(NOM, "jeu_mesurer", {}, c) for _ in range(3)]
    assert "mesures ❌ d'affilée" not in sorties[1] and "3 mesures ❌ d'affilée" in sorties[2]


# ══ 3. REJEU À SEC — V12 E001 : fin de partie d'une étape « physique seule » ═════════════════════════════════════════
def test_rejeu_v12_e001_terminee_sans_mesure_forcee(projet, monkeypatch):
    q = FauxQwen([tour(appel("ecrire_fichier", chemin="src/collisions.js", contenu="export const C = 1;\n"),
                       appel("executer", commande="node --test tests/")),
                  tour(PASSATION, appel("terminer_etape", resume="physique et collisions testées", tests_reussis=True))])
    monkeypatch.setattr(R, "call_qwen", q)
    R.run_step(NOM)
    assert faites(projet) == ["E001"] and len(q.appels) == 2                   # V12 : refus « jouabilité » + 4 min 30 de plus
    assert "Refusé" not in json.dumps(q.appels[-1]["messages"], ensure_ascii=False)


# ══ 4. UN REFUS LAISSE TOUJOURS DES TOURS ════════════════════════════════════════════════════════════════════════════
def test_garantir_tours():
    c = {"tour": 49, "max_rounds": 50, "bonus_tours": 0}
    R._garantir_tours(c, "jouabilité : mesure ❌")
    assert c["max_rounds"] + c["bonus_tours"] - c["tour"] - 1 >= R.TOURS_APRES_REFUS and c["dernier_refus"].startswith("jouabilité")
    large = {"tour": 10, "max_rounds": 50, "bonus_tours": 0}
    R._garantir_tours(large, "x")
    assert large["bonus_tours"] == 0                                           # assez de tours : rien d'ajouté
    plafond = {"tour": 175, "max_rounds": 50, "bonus_tours": 126}
    R._garantir_tours(plafond, "x")
    assert plafond["max_rounds"] + plafond["bonus_tours"] <= R.TOURS_PLAFOND_ABSOLU + 2 * R.TOURS_APRES_REFUS


def test_rejeu_v12_e005_refus_de_mesure_au_dernier_tour(projet, monkeypatch):
    """V12, 23:21 : terminer_etape refusé (mesure) au dernier tour, réserve de tours épuisée → essai annulé (34 min)."""
    cocher(projet, "E001", "E002")
    common.write_text(projet / "src/main.js", "window.__mesure = {};\n")
    _git(projet, "add", "-A"); _git(projet, "commit", "-q", "-m", "jeu")
    monkeypatch.setattr(JM, "_sonder", lambda d: mesure(0.63))
    monkeypatch.setattr(R, "_beaute_barriere", lambda name, c: "")
    q = FauxQwen([tour(appel("ecrire_fichier", chemin="src/physique.js", contenu="export const G = 1001;\n"),
                       appel("executer", commande="node --test tests/")),
                  tour(PASSATION, appel("terminer_etape", resume="fini", tests_reussis=True)),     # dernier tour : refusé
                  tour(appel("jeu_mesurer")),
                  tour(appel("terminer_etape", resume="fini et mesuré", tests_reussis=True))])
    monkeypatch.setattr(R, "call_qwen", q)
    sans_releve(monkeypatch, plafond=2)
    import time
    c = ctx("E003", seq=0, bonus_tours=40, sursis_releve=2, tour_signal=0,     # réserves de tours bonus déjà épuisées
            t_debut=time.time() + 5)                                           # (affichage non modifié pendant l'étape)
    c.pop("last_exec"); c.pop("last_write")
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "mission"}]
    end = R._mener_etape(NOM, "E003", c, messages, R.TOOLS + R.JEU_TOOLS + R.PLATEFORME_TOOLS, -38)   # 2 tours en tout
    assert end.outcome == "ok" and end.resume == "fini et mesuré", "\n".join(str(m.get("content"))[:300] for m in messages[2:] if m["role"] != "assistant")
    assert any("Refusé (jouabilité)" in str(m.get("content")) for m in messages)


def test_motif_de_fin_avec_nombre_reel_de_tours_et_dernier_refus(projet, monkeypatch):
    q = FauxQwen([tour(appel("lister", chemin="."))] * 3)
    monkeypatch.setattr(R, "call_qwen", q)
    sans_releve(monkeypatch)
    c = ctx("E001", dernier_refus="jouabilité : ta dernière mesure est ❌")
    end = R._mener_etape(NOM, "E001", c, [{"role": "system", "content": "s"}, {"role": "user", "content": "m"}], R.TOOLS, 3)
    assert end.outcome == "echec" and end.resume.startswith("aucune conclusion après 3 tours")
    assert "dernier refus de terminer_etape — jouabilité" in end.resume


# ══ 5. LIMITE DE TOURS : LE TRAVAIL N'EST JAMAIS JETÉ ════════════════════════════════════════════════════════════════
def _etape_sans_conclusion(monkeypatch, n=3, marque="m"):
    """E001 : n tours d'écriture + tests, jamais de terminer_etape (limite de tours ramenée à n)."""
    q = FauxQwen([tour(appel("ecrire_fichier", chemin=f"src/{marque}{i}.js", contenu=f"export const V = {i};\n"),
                       appel("executer", commande="node --test tests/")) for i in range(n)],
                 defaut=lambda: tour(appel("lister", chemin=".")))                  # puis il tourne sans conclure
    monkeypatch.setattr(R, "call_qwen", q)
    sans_releve(monkeypatch, plafond=n)
    vrai = R._choose_mission
    monkeypatch.setattr(R, "_choose_mission", lambda *a: (lambda r: r and (r[0], r[1], r[2], n))(vrai(*a)))
    return q


def test_rejeu_v12_e003_limite_de_tours_tests_verts_point_d_etape(projet, monkeypatch):
    """V12, 22:07 : 90 tours, 24 tests verts, capture propre → « code annulé ». Maintenant : commité, étape continue."""
    q = _etape_sans_conclusion(monkeypatch)
    R.run_step(NOM)
    st = common.load_status(NOM)
    assert faites(projet) == [] and st["essais"] == 0 and st["points_etape"] == {"E001": 1}
    assert all((projet / f"src/m{i}.js").exists() for i in range(3))            # le travail est RESTÉ en place
    assert _git(projet, "log", "-1", "--format=%s").startswith("E001 : point d'étape 1")
    assert _git(projet, "status", "--porcelain").strip() in ("", "M .pilote/JOURNAL.md")
    assert "travail GARDÉ dans le dépôt" in journal(projet) and "code annulé" not in journal(projet)
    effort1 = q.appels[0]["effort"]
    q.tours = [tour(appel("executer", commande="node --test tests/")),
               tour(PASSATION, appel("terminer_etape", resume="fini", tests_reussis=True))]
    n = len(q.appels)
    R.run_step(NOM)                                                            # reprise : contexte neuf, code en place
    m = q.appels[n]["messages"]
    assert len(m) == 2 and "POINT D'ÉTAPE" in m[1]["content"] and "TON ESSAI PRÉCÉDENT" not in m[1]["content"]
    assert q.appels[n]["effort"] == effort1                                    # réflexion NON relevée
    assert faites(projet) == ["E001"] and (projet / "src/m2.js").exists()


def test_points_d_etape_limites_par_etape(projet, monkeypatch):
    for k in range(R.POINTS_ETAPE_MAX):
        _etape_sans_conclusion(monkeypatch, marque=f"k{k}_")                    # du travail neuf à chaque fois
        R.run_step(NOM)
    assert common.load_status(NOM)["points_etape"] == {"E001": R.POINTS_ETAPE_MAX} and common.load_status(NOM)["essais"] == 0
    _etape_sans_conclusion(monkeypatch, marque="z")
    R.run_step(NOM)
    assert common.load_status(NOM)["essais"] == 1                              # au-delà : essai raté ordinaire


def test_limite_de_tours_tests_rouges_travail_reapplique_par_pilote(projet, monkeypatch):
    q = _etape_sans_conclusion(monkeypatch)
    monkeypatch.setattr(R, "_run_command", lambda name, command, delay, ctx=None: TESTS_KO)
    R.run_step(NOM)
    st = common.load_status(NOM)
    assert st["essais"] == 1 and "points_etape" not in st and st["echec_motif"].startswith("aucune conclusion après ")
    assert not (projet / "src/m0.js").exists()                                 # tests rouges : pas de commit, retour au propre
    patch = R.TENTATIVES / NOM / "E001-essai1.patch"
    assert patch.exists() and "travail gardé dans" in journal(projet) and "code annulé" not in journal(projet)
    vus = {}

    def qwen(messages, effort, tools=None, plafond=None):
        vus.setdefault("m0", (projet / "src/m0.js").exists())                  # au 1er tour du nouvel essai
        vus.setdefault("mission", messages[1]["content"])
        vus.setdefault("effort", effort)
        return tour(appel("signaler_blocage", raison="fin du test"))

    monkeypatch.setattr(R, "call_qwen", qwen)
    R.run_step(NOM)
    assert vus["m0"] and "DÉJÀ RÉAPPLIQUÉ" in vus["mission"] and "TON ESSAI PRÉCÉDENT" in vus["mission"]
    assert vus["effort"] == q.appels[0]["effort"]                              # limite de tours : pas de cran de réflexion


def test_echec_declare_garde_l_ancien_chemin(projet, monkeypatch):
    """Un essai que Qwen déclare raté (tests_reussis=false) : patch proposé, pas réappliqué d'office, réflexion relevée."""
    q = FauxQwen([tour(appel("ecrire_fichier", chemin="src/m0.js", contenu="cassé\n"), appel("executer", commande="node --test tests/")),
                  tour(appel("terminer_etape", resume="les tests échouent", tests_reussis=False))])
    monkeypatch.setattr(R, "call_qwen", q)
    R.run_step(NOM)
    assert common.load_status(NOM)["essais"] == 1 and "points_etape" not in common.load_status(NOM)
    vus = {}

    def qwen(messages, effort, tools=None, plafond=None):
        vus.update(m0=(projet / "src/m0.js").exists(), mission=messages[1]["content"], effort=effort)
        return tour(appel("signaler_blocage", raison="fin du test"))

    monkeypatch.setattr(R, "call_qwen", qwen)
    R.run_step(NOM)
    assert not vus["m0"] and "applique-le" in vus["mission"] and "DÉJÀ RÉAPPLIQUÉ" not in vus["mission"]
    assert R._niveau(vus["effort"]) > R._niveau(q.appels[0]["effort"])


def test_pas_de_point_d_etape_si_capture_en_erreur_ou_mesure_ko(projet):
    common.write_text(projet / "src/m.js", "x")
    fin = R.StepEnd("echec", "aucune conclusion après 90 tours")
    test = {"commande": "node --test tests/", "ok": True}
    st = common.load_status(NOM)
    assert not R._point_d_etape(NOM, "E001", st, fin, ctx(dernier_test=test, jeu_mesures=[{"t": 1, "ok": False, "problemes": []}]))
    assert not R._point_d_etape(NOM, "E001", st, fin, ctx(dernier_test=test, jeu_apercus=[{"t": 1, "erreurs": ["erreur JS"], "images": []}]))
    assert not R._point_d_etape(NOM, "E001", st, fin, ctx())                     # aucun test lancé dans l'étape
    assert not R._point_d_etape(NOM, "E001", st, R.StepEnd("echec", "les tests échouent"), ctx(dernier_test=test))
    assert not R._point_d_etape(NOM, "PLAN", st, fin, ctx("PLAN", dernier_test=test, planning=True))
    assert not R._point_d_etape(NOM, "E001", {**st, "animation": True}, fin, ctx(dernier_test=test))
    assert R._point_d_etape(NOM, "E001", st, fin, ctx(dernier_test=test))


# ══ 6. SUR-PLACE ═════════════════════════════════════════════════════════════════════════════════════════════════════
def test_sur_place_meme_zone_reecrite():
    c = {"sid": "E003"}
    a = {"chemin": "src/main.js", "debut": 68, "fin": 72, "nouveau": "x"}
    assert [GD.sur_place(c, "remplacer_lignes", a) for _ in range(3)] == [None, None, None] and not c.get("sur_place")
    r = GD.sur_place(c, "remplacer_lignes", {**a, "debut": 70})                # 4e réécriture de la même zone
    assert r and "Sur-place" in r and "test node" in r and c["sur_place"] is True
    c.pop("sur_place")
    assert GD.sur_place(c, "remplacer_lignes", {**a, "debut": 300}) is None and not c.get("sur_place")   # autre zone
    assert GD.sur_place(c, "remplacer_lignes", {"chemin": "src/rendu.js", "debut": 68, "nouveau": "x"}) is None
    assert GD.sur_place(c, "remplacer_lignes", a) is None and c["sur_place"] is True   # 5e : plus un progrès, sans rappel
    t = {"sid": "E003"}
    for _ in range(6):                                                         # les tests se corrigent autant qu'il faut
        assert GD.sur_place(t, "remplacer_lignes", {"chemin": "tests/jeu.test.js", "debut": 5}) is None


def test_sur_place_captures_en_serie():
    c = {"sid": "E003"}
    r = [GD.sur_place(c, "jeu_apercu", {}) for _ in range(10)]
    assert [bool(x) for x in r] == [False] * 5 + [True] + [False] * 3 + [True]
    assert "AFFICHAGE" in r[5] and "DERNIER rappel" in r[9]


def test_rejeu_v12_e003_demo_touche_t_ne_compte_plus_comme_progres(projet, monkeypatch):
    """V12, 22:18 → 22:38 : les 5 mêmes lignes de main.js réécrites ~25 fois, chaque fois comptée comme un progrès."""
    common.write_text(projet / "src/main.js", "\n".join(f"// ligne {i}" for i in range(1, 100)) + "\n")
    _git(projet, "add", "-A"); _git(projet, "commit", "-q", "-m", "main")
    q = FauxQwen([tour(appel("remplacer_lignes", chemin="src/main.js", debut=68, fin=72, nouveau=f"// démo essai {i}\n" * 5))
                  for i in range(7)])
    monkeypatch.setattr(R, "call_qwen", q)
    sans_releve(monkeypatch, plafond=7)
    c = ctx("E002", seq=0)
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "m"}]
    R._mener_etape(NOM, "E002", c, messages, R.TOOLS, 7)
    assert c["dernier_progres"] == 2                                           # 3 premières réécritures seulement
    rappels = [m["content"] for m in messages if m["role"] == "user" and "Sur-place" in str(m["content"])]
    assert len(rappels) == 1 and "ne comptent plus comme un progrès" in rappels[0]


# ══ 7. PLAN SANS PLAN ENREGISTRÉ ═════════════════════════════════════════════════════════════════════════════════════
def test_rejeu_v12_plan_sans_mettre_a_jour_plan(projet):
    common.write_text(projet / ".pilote/PLAN.md", "")
    c = {"planning": True, "profile": "mini", "seq": 1, "sid": "PLAN"}
    a = {"resume": "plan écrit", "tests_reussis": True, "passation": "## État\n- plan\n"}
    for _ in range(2):
        r = R.execute_tool(NOM, "terminer_etape", dict(a), c)
        assert r.startswith("Refusé : aucun plan n'est enregistré") and "mettre_a_jour_plan" in r
    with pytest.raises(R.StepEnd):                                             # jamais de boucle : le 3e appel passe
        R.execute_tool(NOM, "terminer_etape", dict(a), c)
    common.write_text(projet / ".pilote/PLAN.md", PLAN)
    with pytest.raises(R.StepEnd):
        R.execute_tool(NOM, "terminer_etape", dict(a), {**c, "refus_plan": 0})


# ══ 8. PAUSE : TRAVAIL GARDÉ ═════════════════════════════════════════════════════════════════════════════════════════
def test_rejeu_v12_pause_travail_garde_puis_reapplique(projet, monkeypatch):
    """V12, 23:41 : mise en pause pendant l'essai 2 de E005 → « modifications annulées » (20 min perdues)."""
    def qwen(messages, effort, tools=None, plafond=None):
        st = common.load_status(NOM)
        common.save_status(NOM, {**st, "statut": "pause"})                      # l'admin met en pause pendant le tour
        return tour(appel("ecrire_fichier", chemin="src/decor.js", contenu="export const D = 1;\n"))

    monkeypatch.setattr(R, "call_qwen", qwen)
    R.run_step(NOM)
    patch = R.TENTATIVES / NOM / "E001-pause.patch"
    assert patch.exists() and "decor.js" in patch.read_text() and not (projet / "src/decor.js").exists()
    assert "travail en cours gardé" in journal(projet) and "modifications annulées" not in journal(projet)
    st = common.load_status(NOM)
    common.save_status(NOM, {**st, "statut": "en_cours"})
    vus = {}

    def reprise(messages, effort, tools=None, plafond=None):
        vus.update(decor=(projet / "src/decor.js").exists(), mission=messages[1]["content"])
        return tour(appel("signaler_blocage", raison="fin du test"))

    monkeypatch.setattr(R, "call_qwen", reprise)
    R.run_step(NOM)
    assert vus["decor"] and "DÉJÀ RÉAPPLIQUÉ" in vus["mission"] and "mis en pause" in vus["mission"]


# ══ 9. jeu_apercu : TOUCHES SIMULTANÉES, NIVEAU DIRECT, JAVASCRIPT ═══════════════════════════════════════════════════
PAGE = """<body style='margin:0;background:#f00'><script>
const tenues = new Set(); let max = 0;
addEventListener('keydown', e => { tenues.add(e.code); max = Math.max(max, tenues.size); });
addEventListener('keyup', e => tenues.delete(e.code));
window.__mesure = { demarrer: n => { window.niveau = n; } };
window.bilan = () => { document.body.style.background = (max >= 2 && window.niveau === 2) ? '#00ff00' : '#0000ff'; };
</script></body>"""


def test_jeu_apercu_touches_simultanees_niveau_et_js(tmp_path):
    from PIL import Image
    (tmp_path / "index.html").write_text(PAGE)
    actions = [{"maintenir": ["ArrowRight", "Space"], "ms": 150}, {"niveau": 2}, {"js": "window.bilan()"}, {"attendre": 100},
               {"capture": "bilan"}]
    r = jeu_web.apercu(tmp_path, "test-pytest-v13", json.dumps(actions))
    assert not r["erreurs"] and len(r["images"]) == 1
    assert Image.open(r["images"][0]).convert("RGB").getpixel((50, 50)) == (0, 255, 0)     # 2 touches à la fois + niveau 2
    r = jeu_web.apercu(tmp_path, "test-pytest-v13", '[{"maintenir": "ArrowRight", "ms": 100}, "attendre", {"capture": "a"}]')
    assert len(r["images"]) == 1 and any("chaque action est un objet" in e for e in r["erreurs"])   # ancien format gardé
    desc = R.JEU_TOOLS[0]["function"]["description"]
    assert '"niveau"' in desc and "À LA FOIS" in desc and '"js"' in desc


# ══ 10. IMAGES RETIRÉES PAR LOTS (hors films) ════════════════════════════════════════════════════════════════════════
def _injection(i):
    return {"role": "user", "content": [{"type": "text", "text": f"capture {i}"},
                                        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]}


def test_images_retirees_par_lots_pour_les_jeux():
    c = {"lot_images": True, "injections": []}
    msgs = []
    for i in range(R.INJECTIONS_LOT_JEU):
        msgs.append(_injection(i)); c["injections"].append(msgs[-1])
        R._retirer_vieilles_images(c)
    assert all(isinstance(m["content"], list) for m in msgs)                   # un lot entier : aucun message réécrit
    n = R.INJECTIONS_LOT_JEU                                                   # 19/11/2026 (audit) : lot de 12, test générique
    msgs.append(_injection(n)); c["injections"].append(msgs[-1])
    R._retirer_vieilles_images(c)
    assert [isinstance(m["content"], list) for m in msgs] == [False] * (n - 1) + [True] * 2   # un seul retrait groupé
    assert len(c["injections"]) == R.INJECTIONS_GARDEES


def test_images_des_films_inchangees():
    c = {"injections": []}
    msgs = []
    for i in range(4):
        msgs.append(_injection(i)); c["injections"].append(msgs[-1])
        R._retirer_vieilles_images(c)
    assert [isinstance(m["content"], list) for m in msgs] == [False, False, True, True] and R.INJECTIONS_GARDEES == 2


# ══ 11. CONSIGNES DES JEUX ═══════════════════════════════════════════════════════════════════════════════════════════
def test_mission_de_plan_d_un_jeu(projet, monkeypatch):
    st = common.load_status(NOM)
    common.save_status(NOM, {**st, "statut": "planification"})
    common.write_text(projet / ".pilote/PLAN.md", "")
    vus = {}

    def qwen(messages, effort, tools=None, plafond=None):
        vus["mission"] = messages[1]["content"]
        return tour(appel("signaler_blocage", raison="fin du test"))

    monkeypatch.setattr(R, "call_qwen", qwen)
    R.run_step(NOM)
    for mot in ("ÉTAPES ÉQUILIBRÉES", "1 à 3 parties", "test node sur la logique pure", "capture de tel événement", "jamais un fond uni"):
        assert mot in vus["mission"], mot
    assert "PREUVES (19/11/2026)" in R.JEU_RULES and "dès que le jeu expose window.__mesure" in R.PLATEFORME_RULES


def test_derniere_etape_d_un_jeu_le_visuel_d_abord(projet):
    st = common.load_status(NOM)
    assert "DERNIÈRE ÉTAPE D'UN JEU" not in R._choose_mission(NOM, st, plan(projet))[1]
    cocher(projet, "E001", "E002")
    sid, mission, _, _ = R._choose_mission(NOM, st, plan(projet))
    assert sid == "E003" and "DERNIÈRE ÉTAPE D'UN JEU" in mission and "D'ABORD le visuel" in mission and "UNE mesure" in mission


def test_projet_non_jeu_sans_consignes_de_jeu(tmp_path, monkeypatch):
    projets = tmp_path / "projets"
    projets.mkdir()
    monkeypatch.setattr(common, "PROJECTS_ROOT", projets)
    common.create_project("calc-t", "Une calculatrice en ligne de commande.", "mini")
    d = common.project_dir("calc-t")
    common.write_text(d / ".pilote/PLAN.md", "# Plan\n## Partie 1\n- [ ] E001 — Addition : test\n")
    st = {**common.load_status("calc-t"), "statut": "en_cours"}
    assert not R._jeu("calc-t") and "DERNIÈRE ÉTAPE D'UN JEU" not in R._choose_mission("calc-t", st, plan(d))[1]
