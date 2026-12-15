"""Tests de l'audit d'optimisation du 19/11/2026 (conceptions/2026-11-19-audit-optimisation.md).

1. NIVEAU RENDU STABLE : le niveau de réflexion écrit en tête du prompt ne change plus d'un tour à l'autre (seul le
   plafond de réflexion suit le tour) — sinon Halogen relit toute la conversation ; films et interrupteur inchangés.
2. RELÈVE : mécanisme inchangé (un test de garde) ; une relève change le niveau envoyé une seule fois.
3. LONGUEUR DES RÉPONSES : 16 384 jetons pour une étape de réalisation (32 768 pour un plan), réponse coupée sans appel
   d'outil → début gardé seulement + consigne.
4. MESURE des relectures au journal. 5. SUR-PLACE par scripts. 6. Images des jeux retirées par lots de 12.

Projets JETABLES dans une racine temporaire, Qwen SIMULÉ (Halogen n'est jamais appelé).

  cd ~/scripts/pilote && uv run --with pytest --with requests --with pillow python -m pytest -q tests/test_optim_audit.py
"""
from __future__ import annotations

import importlib.util
import itertools
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

PILOTE = Path(__file__).resolve().parent.parent
if str(PILOTE) not in sys.path:
    sys.path.insert(0, str(PILOTE))

import common  # noqa: E402
import guide_decision as GD  # noqa: E402

_spec = importlib.util.spec_from_file_location("runner_optim", PILOTE / "runner.py")
R = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(R)

NOM = "optim-t"
PLAN = """# Plan
## Partie 1 — Logique
- [ ] E001 — Physique : tests de saut verts
- [ ] E002 — Niveaux : jeu jouable
"""
_cpt = itertools.count(1)
OK = "code de sortie : 0\n--- stdout ---\n# pass 3\n# fail 0\n--- stderr ---\n"
KO = "code de sortie : 1\n--- stdout ---\n# pass 2\n# fail 1\n--- stderr ---\n"


def appel(nom: str, **args) -> dict:
    return {"id": f"o{next(_cpt)}", "type": "function", "function": {"name": nom, "arguments": json.dumps(args, ensure_ascii=False)}}


def tour(*appels) -> dict:
    return {"content": "", "tool_calls": list(appels)}


class FauxQwen:
    """Qwen simulé : note le niveau ENVOYÉ et le plafond de réflexion de chaque appel."""

    def __init__(self, tours, defaut=None):
        self.tours, self.appels, self.defaut = list(tours), [], defaut

    def __call__(self, messages, effort, tools=None, plafond=None):
        self.appels.append({"effort": effort, "plafond": plafond, "dernier": messages[-1].get("role")})
        if not self.tours:
            return self.defaut() if self.defaut else tour(appel("signaler_blocage", raison="script du test épuisé"))
        return self.tours.pop(0)


@pytest.fixture
def projet(tmp_path, monkeypatch):
    projets = tmp_path / "projets"
    projets.mkdir()
    monkeypatch.setattr(common, "PROJECTS_ROOT", projets)
    monkeypatch.setattr(common, "BACKUP_ROOT", projets / ".sauvegardes")
    monkeypatch.setattr(R, "BACKUP_ROOT", projets / ".sauvegardes")
    monkeypatch.setattr(R, "TENTATIVES", tmp_path / "tentatives")
    monkeypatch.setattr(R, "QWEN_ACTIF", tmp_path / "qwen_actif.json")       # jamais le vrai témoin (il gèle le rendu)
    monkeypatch.setattr(R, "_suivi", lambda *a, **k: None)
    monkeypatch.setattr(R, "backup_project", lambda *a, **k: None)
    monkeypatch.setattr(R, "_pixel", lambda name: False)
    monkeypatch.setattr(R, "REPARTITION_AUTO", False)
    monkeypatch.setattr(R, "_run_command", lambda name, command, delay, ctx=None: KO if "rouge" in command else OK)
    common.create_project(NOM, "Un outil en ligne de commande.", "mini")
    d = common.project_dir(NOM)
    common.write_text(d / ".pilote/PLAN.md", PLAN)
    common.write_text(d / "src/a.js", "export const A = 1;\n")
    for a in (["config", "user.name", "Pilote Qwen"], ["config", "user.email", "pilote@localhost"], ["add", "-A"],
              ["commit", "-q", "-m", "départ"]):
        subprocess.run(["git", *a], cwd=d, capture_output=True, text=True, check=True)
    st = common.load_status(NOM)
    st.update(statut="en_cours", profil="mini")
    common.save_status(NOM, st)
    return d


def ctx(effort="low", **k) -> dict:
    return {"planning": False, "profile": "mini", "seq": 0, "sid": "E001", "t_debut": time.time(), "effort": effort, **k}


def depart():
    return [{"role": "system", "content": "s"}, {"role": "user", "content": "mission"}]


ECRIT = lambda i: appel("ecrire_fichier", chemin=f"src/n{i}.js", contenu=f"export const V = {i};\n")   # noqa: E731
TEST_VERT = appel("executer", commande="node --test tests/")
TEST_ROUGE = appel("executer", commande="node --test tests/rouge")


# ══ 1. NIVEAU RENDU STABLE ═══════════════════════════════════════════════════════════════════════════════════════════
def test_gabarit_le_niveau_est_ecrit_en_tete_du_prompt():
    """Le fait à l'origine du correctif : la phrase du niveau précède les outils et les règles dans le gabarit de Qwen."""
    gabarit = Path.home() / "models/halogen/tokenizer/chat_template.jinja"
    if not gabarit.exists():
        pytest.skip("gabarit de Qwen absent de cette machine")
    t = gabarit.read_text(encoding="utf-8")
    assert t.index("Reasoning effort is set to low") < t.index("# Tools")
    assert t.index("reasoning_instructions + '\\n\\n'") < t.index("# Tools")


def test_base_low_un_seul_niveau_envoye_le_plafond_suit_le_tour(projet, monkeypatch):
    """Base « low » : tour réussi → plafond léger ; tour raté → plafond du cran au-dessus ; le niveau ENVOYÉ reste low."""
    q = FauxQwen([tour(ECRIT(1), TEST_VERT),            # 1er tour : niveau de l'étape
                  tour(ECRIT(2), TEST_ROUGE),           # après un tour réussi → léger
                  tour(ECRIT(3), TEST_VERT),            # après un échec → plafond « medium », niveau envoyé inchangé
                  tour(appel("signaler_blocage", raison="fin du test"))])
    monkeypatch.setattr(R, "call_qwen", q)
    R._mener_etape(NOM, "E001", ctx("low"), depart(), R.TOOLS, 30)
    assert [a["effort"] for a in q.appels] == ["low"] * 4
    assert [a["plafond"] for a in q.appels] == [None, R.PLAFOND_LEGER, R.PLAFOND_REFLEXION["medium"], R.PLAFOND_LEGER]


def test_base_medium_un_seul_niveau_envoye(projet, monkeypatch):
    """Base « medium » (après relève, plancher) : c'était le cas le plus cher de la V12 — low/medium/xhigh en alternance."""
    q = FauxQwen([tour(ECRIT(1), TEST_VERT), tour(ECRIT(2), TEST_ROUGE), tour(ECRIT(3), TEST_VERT),
                  tour(appel("signaler_blocage", raison="fin du test"))])
    monkeypatch.setattr(R, "call_qwen", q)
    R._mener_etape(NOM, "E001", ctx("medium"), depart(), R.TOOLS, 30)
    assert [a["effort"] for a in q.appels] == ["medium"] * 4
    assert [a["plafond"] for a in q.appels] == [None, R.PLAFOND_REFLEXION["low"], R.PLAFOND_REFLEXION["xhigh"],
                                                R.PLAFOND_REFLEXION["low"]]


def test_interrupteur_ancien_comportement(projet, monkeypatch):
    monkeypatch.setattr(R, "RENDU_STABLE", False)
    q = FauxQwen([tour(ECRIT(1), TEST_VERT), tour(ECRIT(2), TEST_ROUGE), tour(ECRIT(3), TEST_VERT),
                  tour(appel("signaler_blocage", raison="fin du test"))])
    monkeypatch.setattr(R, "call_qwen", q)
    R._mener_etape(NOM, "E001", ctx("medium"), depart(), R.TOOLS, 30)
    assert [a["effort"] for a in q.appels] == ["medium", "low", "xhigh", "low"]
    assert [a["plafond"] for a in q.appels] == [None] * 4


def test_projet_sans_reflexion_inchange(projet, monkeypatch):
    """Réglage de projet « none » (réflexion coupée) : après un échec Qwen doit pouvoir réfléchir → ancien comportement."""
    q = FauxQwen([tour(ECRIT(1), TEST_ROUGE), tour(appel("signaler_blocage", raison="fin du test"))])
    monkeypatch.setattr(R, "call_qwen", q)
    R._mener_etape(NOM, "E001", ctx("none"), depart(), R.TOOLS, 30)
    assert [(a["effort"], a["plafond"]) for a in q.appels] == [("none", None), ("medium", None)]


def test_films_inchanges(projet, monkeypatch):
    """Un film garde l'ancien comportement : le niveau envoyé suit le tour, aucun plafond ajouté."""
    monkeypatch.setattr(R, "_animation", lambda name: True)
    q = FauxQwen([tour(ECRIT(1), TEST_VERT), tour(ECRIT(2), TEST_ROUGE), tour(ECRIT(3), TEST_VERT),
                  tour(appel("signaler_blocage", raison="fin du test"))])
    monkeypatch.setattr(R, "call_qwen", q)
    R._mener_etape(NOM, "E001", ctx("medium"), depart(), R.TOOLS, 30)
    assert [a["effort"] for a in q.appels] == ["medium", "low", "xhigh", "low"]
    assert [a["plafond"] for a in q.appels] == [None] * 4


def test_la_releve_change_le_niveau_envoye_une_seule_fois(projet, monkeypatch):
    """Une relève (vrai blocage) change le niveau de l'étape : le niveau envoyé suit, puis reste stable."""
    monkeypatch.setattr(R, "RELEVE_MIN_S", 0)
    q = FauxQwen([tour(appel("lister", chemin="."))] * 8 + [tour(appel("signaler_blocage", raison="fin du test"))])
    monkeypatch.setattr(R, "call_qwen", q)
    c = ctx("low")
    R._mener_etape(NOM, "E001", c, depart(), R.TOOLS, 10)        # seuil de relève : 6 tours, aucun progrès
    efforts = [a["effort"] for a in q.appels]
    assert c["effort"] == "medium" and efforts[:6] == ["low"] * 6 and set(efforts[6:]) == {"medium"}
    assert sum(1 for x, y in zip(efforts, efforts[1:]) if x != y) == 1     # un seul changement de prompt


def test_redacteurs_niveau_rendu_stable(monkeypatch):
    vus = []
    monkeypatch.setattr(R, "call_qwen", lambda m, e, t=None, p=None: vus.append((e, p)) or {"content": ""})
    appeler = R._appel_rendu_stable("medium")
    appeler([], "low", None)             # tour réussi d'un rédacteur : il demandait « low »
    appeler([], "medium", None)
    assert vus == [("medium", R.PLAFOND_REFLEXION["low"]), ("medium", R.PLAFOND_REFLEXION["medium"])]


# ══ 2. RELÈVE (mécanisme inchangé) ═══════════════════════════════════════════════════════════════════════════════════
def _releves(monkeypatch):
    vues = []
    monkeypatch.setattr(R, "_escalader", lambda name, c, raison, messages=None: vues.append(raison))
    monkeypatch.setattr(R, "RELEVE_MIN_S", 0)
    return vues


def test_releve_des_qu_il_n_avance_plus(projet, monkeypatch):
    """Mécanisme de relève NON modifié par l'audit (garde-fou) : sans écriture ni test réussi depuis 10 tours → relève."""
    vues = _releves(monkeypatch)
    q = FauxQwen([tour(ECRIT(i), TEST_VERT) for i in range(22)] + [tour(appel("lister", chemin="."))] * 14)
    monkeypatch.setattr(R, "call_qwen", q)
    R._mener_etape(NOM, "E001", ctx("low"), depart(), R.TOOLS, 10)
    assert len(vues) == 1 and vues[0].endswith("tours sans conclure")


# ══ 3. LONGUEUR DES RÉPONSES ═════════════════════════════════════════════════════════════════════════════════════════
class _Reponse:
    status_code = 200

    def __init__(self, fin="stop"):
        self.fin = fin

    def json(self):
        return {"choices": [{"message": {"role": "assistant", "content": "ok"}, "finish_reason": self.fin}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 5},
                "timings": {"prompt_n": 20, "cache_n": 80, "prompt_ms": 12.0, "predicted_ms": 50.0}}


def test_call_qwen_longueur_et_fin_de_reponse(tmp_path, monkeypatch):
    envois = []
    monkeypatch.setattr(R, "QWEN_ACTIF", tmp_path / "qwen_actif.json")
    monkeypatch.setattr(R.DIRECT, "ACTIF", False)        # 05/12/2026 : chemin sans flux (le flux a son propre test)
    monkeypatch.setattr(R.requests, "post", lambda url, json=None, timeout=None, **kw: envois.append(json) or _Reponse("length"))
    monkeypatch.setattr(R, "_MAX_TOKENS_COURANT", R.MAX_TOKENS_ETAPE)
    rep = R.call_qwen([{"role": "user", "content": "x"}], "low", [], 120)
    assert rep["_fin"] == "length" and rep["content"] == "ok"
    assert envois[0]["max_tokens"] == R.MAX_TOKENS_ETAPE == 16384
    assert envois[0]["reasoning"] == {"effort": "low", "max_tokens": 120}
    assert not (tmp_path / "qwen_actif.json").exists()                     # témoin retiré après l'appel


def test_run_step_regle_la_longueur_selon_l_etape(projet, monkeypatch):
    monkeypatch.setattr(R, "call_qwen", FauxQwen([]))                       # signale un blocage tout de suite
    R.run_step(NOM)
    assert R._MAX_TOKENS_COURANT == R.MAX_TOKENS_ETAPE                      # E001 : étape de réalisation
    st = common.load_status(NOM)
    st.update(statut="planification", essais=0, etape=None)
    common.save_status(NOM, st)
    monkeypatch.setattr(R, "call_qwen", FauxQwen([]))
    R.run_step(NOM)
    assert R._MAX_TOKENS_COURANT == R.MAX_TOKENS_DEFAUT == 32768            # PLAN : un grand plan tient en une réponse


def test_rejeu_v10_reponse_emballee_coupee(projet, monkeypatch):
    """V10 17:47 : 32 343 jetons de texte en boucle, sans appel d'outil, restés dans la conversation jusqu'à la fin."""
    boucle = {"content": "Je vérifie le niveau. " * 4000, "_fin": "length"}
    q = FauxQwen([boucle, tour(appel("signaler_blocage", raison="fin du test"))])
    monkeypatch.setattr(R, "call_qwen", q)
    messages = depart()
    R._mener_etape(NOM, "E001", ctx("low"), messages, R.TOOLS, 30)
    garde = next(m for m in messages if m["role"] == "assistant")
    assert len(garde["content"]) < R.REPONSE_COUPEE_GARDE + 200 and "réponse coupée par Pilote" in garde["content"]
    assert messages[3] == {"role": "user", "content": R.RELANCE_COUPEE}


def test_reponse_normale_sans_outil_inchangee(projet, monkeypatch):
    q = FauxQwen([{"content": "Je réfléchis.", "_fin": "stop"}, tour(appel("signaler_blocage", raison="fin du test"))])
    monkeypatch.setattr(R, "call_qwen", q)
    messages = depart()
    R._mener_etape(NOM, "E001", ctx("low"), messages, R.TOOLS, 30)
    assert messages[2] == {"role": "assistant", "content": "Je réfléchis."}
    assert messages[3]["content"].startswith("Continue avec tes outils")


# ══ 4. MESURE DES RELECTURES ═════════════════════════════════════════════════════════════════════════════════════════
def test_bilan_des_relectures():
    R._lecture_raz()
    assert R._bilan_lecture() == ""
    R._noter_lecture({"timings": {"prompt_n": 14000, "cache_n": 0, "prompt_ms": 7800.0}})          # 1re réponse : tout lire
    R._noter_lecture({"timings": {"prompt_n": 500, "cache_n": 14500, "prompt_ms": 400.0}})         # suite normale
    R._noter_lecture({"timings": {"prompt_n": 44408, "cache_n": 19904, "prompt_ms": 24400.0, "prefix_n": 19950}})
    R._noter_lecture({"pas": "de timings"})
    L = R._LECTURE
    assert (L["reponses"], L["relus"], L["grosses"]) == (4, 58908, 1) and round(L["grosses_s"]) == 24
    assert "1 grosse(s) lecture(s) en cours d'étape (24 s)" in R._bilan_lecture() and "36.9 %" in R._bilan_lecture()
    R._lecture_raz()
    assert R._LECTURE["reponses"] == 0 and R._LECTURE["s"] == 0.0


# ══ 5. SUR-PLACE PAR SCRIPTS ═════════════════════════════════════════════════════════════════════════════════════════
SCRIPT = ("cd src && python3 - <<'EOF'\nimport re\nsrc = open('niveaux.js').read()\nsrc = re.sub(r'#  #', '#??#', src)\n"
          "open('niveaux.js', 'w').write(src)\nEOF\nnode --test ../tests/niveaux.test.js")


def test_rejeu_v12_e003_scripts_a_l_aveugle_sur_niveaux_js():
    c = {}
    rappels = [GD.sur_place(c, "executer", {"command": SCRIPT}) for _ in range(GD.SEUIL_SCRIPT)]
    assert rappels[:-1] == [None] * (GD.SEUIL_SCRIPT - 1)
    assert "scripts ont réécrit niveaux.js" in rappels[-1] and "remplacer_lignes" in rappels[-1]
    assert c["sur_place"] is True and c["scripts_fichiers"] == {"niveaux.js": GD.SEUIL_SCRIPT}
    assert GD.sur_place(c, "executer", {"command": SCRIPT}) is None                      # un seul rappel au seuil


def test_scripts_de_lecture_et_tests_ne_comptent_pas():
    c = {}
    for _ in range(12):
        assert GD.sur_place(c, "executer", {"command": "node -e \"console.log(require('./src/niveaux.js'))\""}) is None
        assert GD.sur_place(c, "executer", {"command": "node --test tests/niveaux.test.js"}) is None
        assert GD.sur_place(c, "executer", {"command": "sed -i 's/a/b/' tests/niveaux.test.js"}) is None   # fichier de test
    assert "sur_place" not in c and not c.get("scripts_fichiers")


# ══ 6. IMAGES DES JEUX ═══════════════════════════════════════════════════════════════════════════════════════════════
def test_lot_d_images_des_jeux_et_films_inchanges():
    assert R.INJECTIONS_LOT_JEU == 12 and R.INJECTIONS_GARDEES == 2
    img = lambda i: {"role": "user", "content": [{"type": "text", "text": f"capture {i}"},   # noqa: E731
                                                 {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}]}
    jeu, film = {"lot_images": True, "injections": []}, {"injections": []}
    mj, mf = [], []
    for i in range(12):
        mj.append(img(i)); jeu["injections"].append(mj[-1]); R._retirer_vieilles_images(jeu)
        mf.append(img(i)); film["injections"].append(mf[-1]); R._retirer_vieilles_images(film)
    assert all(isinstance(m["content"], list) for m in mj)                              # jeu : rien de réécrit en 12 captures
    assert [isinstance(m["content"], list) for m in mf] == [False] * 10 + [True] * 2    # film : 2 dernières seulement


class _Flux:
    """Réponse en flux SSE simulée (05/12/2026 : 📡 Pilote en direct)."""
    status_code = 200

    def __init__(self, lignes):
        self.lignes = lignes

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def iter_lines(self, decode_unicode=True):
        import json as J
        for d in self.lignes:
            yield "data: " + (d if isinstance(d, str) else J.dumps(d))
            yield ""


def test_call_qwen_flux_amorce_et_meme_forme(tmp_path, monkeypatch):
    envois = []
    ch = lambda delta, fin=None: {"model": "m", "choices": [{"index": 0, "delta": delta, "finish_reason": fin}]}
    lignes = [ch({"reasoning_content": "Je lis "}), ch({"reasoning_content": "le fichier."}), ch({"content": "OK"}),
              ch({"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "lire_fichier", "arguments": '{"chemin"'}}]}),
              ch({"tool_calls": [{"index": 0, "function": {"arguments": ': "a.txt"}'}}]}, "tool_calls"),
              "pas du json", {"choices": [], "usage": {"completion_tokens": 9}, "timings": {"prompt_n": 5, "cache_n": 2}}, "[DONE]"]
    monkeypatch.setattr(R, "QWEN_ACTIF", tmp_path / "qwen_actif.json")
    monkeypatch.setattr(R.DIRECT, "ACTIF", True)
    monkeypatch.setattr(R, "_LANGUE_COURANTE", "en")
    monkeypatch.setattr(R.requests, "post", lambda url, json=None, timeout=None, **kw: envois.append((json, kw)) or _Flux(lignes))
    rep = R.call_qwen([{"role": "user", "content": "x"}], "low", [], 120)
    assert rep["content"] == "OK" and rep["reasoning_content"] == "Je lis le fichier." and rep["_fin"] == "tool_calls"
    assert rep["tool_calls"] == [{"id": "c1", "type": "function", "function": {"name": "lire_fichier", "arguments": '{"chemin": "a.txt"}'}}]
    envoi, kw = envois[0]
    assert kw.get("stream") is True and envoi["stream"] is True and envoi["continue_final_message"] is True
    assert envoi["messages"][-1] == {"role": "assistant", "content": "<think>\n" + R.DIRECT.AMORCES["en"]}
    assert len(envoi["messages"]) == 2                                      # la conversation d'origine n'est pas modifiée
    R.call_qwen([{"role": "user", "content": "x"}], "none", [], 120)      # sans réflexion : pas d'amorce
    assert envois[1][0]["messages"][-1]["role"] == "user"
