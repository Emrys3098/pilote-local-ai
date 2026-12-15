"""Registre des tests de Qwen : tous les bancs d'essai de la machine, rejouables à l'identique sur un autre
modèle (Qwen 4…) pour comparer avec la référence Qwen 3.8.

  python3 registre.py liste                                   # les bancs, leur commande, leur durée
  python3 registre.py instantane --etiquette qwen3.8         # note les résultats DÉJÀ présents (référence)
  python3 registre.py passer --etiquette qwen4 --modele <id> [--url http://…/v1/chat/completions] [--bancs a,b]
  python3 registre.py comparer                                # tableau de toutes les étiquettes → COMPARATIF.md

Règles d'équité d'un passage (fixées par `passer`) :
- QWEN_MODELE / QWEN_URL : le modèle évalué (les bancs lisent ces variables) ;
- REGISTRE_ETIQUETTE : chaque modèle écrit dans ses propres dossiers, la référence n'est jamais écrasée ;
- CARNET_GEL=1 : le carnet d'expérience n'est pas modifié pendant le passage (même aide pour tous les modèles ;
  l'état de référence est sauvegardé dans carnet-reference/).
"""
import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ICI = Path(__file__).resolve().parent
H = Path.home()
SCORES = ICI / "scores"
RUST = H / "scripts/rust_atelier/bench"
POLY = H / "scripts/atelier_code/exercices"
DURS = H / "workspace/projets/claude-exercices"
RECOPIE = H / "scripts/recopie"
PY_RECOPIE = str(RECOPIE / ".venv/bin/python")
RUST_TACHES = ["t1_lru", "t2_lexer", "t3_pool", "t4_async", "t5_eval", "t6_matrix", "t7_serde", "t8_iter",
               "t9_trie", "t10_proto", "t11_bus"]


def _suffixe(etiquette, reference):
    return "" if etiquette == reference else f"-{etiquette}"


# ─── extracteurs de score : (réussis, total, détail) à partir des fichiers produits par chaque banc ────────────

def score_rust(dossier):
    ok, n = 0, 0
    for t in RUST_TACHES:
        f = dossier / t / "resultat.json"
        n += 1
        if f.is_file():
            d = json.loads(f.read_text())
            ok += bool(d.get("compile_lib") and d.get("total") and d.get("ok") == d.get("total"))
    return {"reussis": ok, "total": n}


def score_poly(dossier):
    # les dossiers « langage_serieN » sont des archives d'anciennes séries : seul le dernier passage compte
    r = [json.loads(Path(f).read_text()) for f in glob.glob(str(dossier / "*/resultat.json"))
         if "_serie" not in Path(f).parent.name]
    echecs = sorted(d["langage"] for d in r if d["ok"] != d["total"])
    return {"reussis": len(r) - len(echecs), "total": len(r), "echecs": echecs}


def score_durs(dossier):
    p = {}
    for f in glob.glob(str(dossier / "*.json")):
        d = json.loads(Path(f).read_text())
        tid = Path(f).name.rsplit("--p", 1)[0]
        p.setdefault(tid, {})[d["phase"]] = d["ok"] == d["total"] and d["total"] > 0
    return {"reussis": sum(1 for v in p.values() if v.get(1)), "total": len(p),
            "aide_reussis": sum(1 for v in p.values() if any(v.values())),
            "note": "reussis = seul (phase 1) ; aide_reussis = seul ou après aide (phase 2)"}


def score_recopie(dossier):
    phases = {}
    for f in glob.glob(str(dossier / "*.json")):
        d = json.loads(Path(f).read_text())
        phases.setdefault(d["phase"], {})[d["app"]] = round(d["score"], 4)
    moy = {ph: round(sum(v.values()) / len(v), 4) for ph, v in phases.items() if v}
    return {"moyennes": moy, "par_app": phases}


# ─── les bancs ──────────────────────────────────────────────────────────────────────────────────────────────

def bancs(etiquette, reference="qwen3.8"):
    s = _suffixe(etiquette, reference)
    sortie_rust = lambda m: f"resultats/{m}" if not s else f"resultats/{m}{s}"  # noqa: E731
    return [
        {"id": "rust-brut", "nom": "Rust sans atelier (une seule réponse)",
         "mesure": "tâches dont la lib compile et passe tous les tests cachés", "duree": "≈ 1 h 30",
         "cwd": RUST, "cmd": [sys.executable, "bench.py", "--sortie", sortie_rust("brut")] + RUST_TACHES,
         "score": lambda: score_rust(RUST / sortie_rust("brut"))},
        {"id": "rust-atelier", "nom": "Rust avec l'atelier (compilation et tests en boucle)",
         "mesure": "idem, Qwen compile et teste lui-même", "duree": "≈ 2 h",
         "cwd": RUST, "cmd": [sys.executable, "agent.py", "--sortie", sortie_rust("atelier")] + RUST_TACHES,
         "score": lambda: score_rust(RUST / sortie_rust("atelier"))},
        {"id": "polyglotte", "nom": "Exercice de base dans chaque langage de l'atelier (61)",
         "mesure": "langages dont les 5 entrées cachées (ou le test spécial) passent", "duree": "≈ 6-8 h",
         "cwd": POLY, "cmd": [sys.executable, "exercices.py", "--effort", "medium", "--paralleles", "2"],
         "score": lambda: score_poly(POLY / f"resultats{s}")},
        {"id": "polyglotte-sans", "nom": "Exercice de base dans chaque langage, SANS atelier (61)",
         "mesure": "le modèle seul, une réponse : ni exécution, ni carnet, ni notes de langage", "duree": "≈ 2-3 h",
         "cwd": POLY, "cmd": [sys.executable, "exercices.py", "--effort", "medium", "--paralleles", "1"], "env": {"SANS_ATELIER": "1"},
         "score": lambda: score_poly(POLY / f"resultats-sans-atelier{s}")},
        {"id": "exercices-durs-sans", "nom": "96 exercices difficiles, SANS atelier",
         "mesure": "le modèle seul, une réponse, notée sur les mêmes tests cachés", "duree": "≈ 4-6 h",
         "cwd": DURS, "cmd": [sys.executable, "qwen_entrainement.py", "--phase", "1", "--paralleles", "1"], "env": {"SANS_ATELIER": "1"},
         "score": lambda: score_durs(DURS / f"qwen_resultats-sans-atelier{s}")},
        {"id": "exercices-durs", "nom": "96 exercices difficiles de la campagne Claude (32 langages)",
         "mesure": "seul, puis aidé (tests ratés + algorithme de référence)", "duree": "≈ 10-15 h",
         "cwd": DURS, "cmd": [sys.executable, "qwen_entrainement.py", "--phase", "12", "--paralleles", "2"],
         "score": lambda: score_durs(DURS / f"qwen_resultats{s}")},
        {"id": "recopie-aveugle", "nom": "Recopie fidèle de 6 applications sans code source (méthode REA)",
         "mesure": "fidélité moyenne (registre d'obligations + pixels), phases brut / méthode / méthode v2 (pipette) / aidé",
         "duree": "≈ 12-16 h", "cwd": RECOPIE,
         "cmd": [PY_RECOPIE, "-u", "banc/entrainement.py", "--aveugle", "--phases", "brut,methode,methode2,methode3,methode3b,methode4,methode4b,aide", "--paralleles", "2"],
         "score": lambda: score_recopie(RECOPIE / f"banc/resultats-aveugle{s}")},
        {"id": "recopie-complet", "nom": "Recopie fidèle de 6 applications avec styles et scripts relevés",
         "mesure": "fidélité moyenne, phases brut / méthode / aidé", "duree": "≈ 6-8 h", "cwd": RECOPIE,
         "cmd": [PY_RECOPIE, "-u", "banc/entrainement.py", "--phases", "brut,methode,aide", "--paralleles", "2"],
         "score": lambda: score_recopie(RECOPIE / f"banc/resultats{s}")},
    ]


# ─── détail par exercice : une ligne par (exercice, phase) pour le comparateur de l'interface ────────────────

EXERCICES = ICI / "exercices"   # exercices/<etiquette>.json : lignes détaillées d'un modèle
DURS_SRC = [DURS / "problemes.py", DURS / "nouveaux.py"]


def _titre_rust(t):
    f = RUST / "taches" / t / "enonce.md"
    if not f.is_file():
        f = RUST / "controle" / t / "enonce.md"
    try:
        return f.read_text().strip().splitlines()[0].lstrip("# ").strip()
    except (OSError, IndexError):
        return t


def _enonces_durs():
    """{clé: titre} lus dans problemes.py / nouveaux.py sans les exécuter."""
    import ast
    titres = {}
    for f in DURS_SRC:
        try:
            arbre = ast.parse(f.read_text())
        except (OSError, SyntaxError):
            continue
        for n in ast.walk(arbre):
            if isinstance(n, ast.Assign) and any(getattr(c, "id", "") in ("ENONCES", "NOUVEAUX_ENONCES") for c in n.targets) \
                    and isinstance(n.value, ast.Dict):
                for k, v in zip(n.value.keys, n.value.values):
                    if isinstance(k, ast.Constant) and isinstance(v, ast.Tuple) and v.elts and isinstance(v.elts[0], ast.Constant):
                        titres[k.value] = v.elts[0].value
    return titres


def _ligne(banc, famille, exercice, titre, type_, langage, phase, ordre, reussi, score, **reste):
    return {"banc": banc, "famille": famille, "exercice": exercice, "titre": titre, "type": type_, "langage": langage,
            "phase": phase, "ordre": ordre, "reussi": reussi, "score": score, **reste}


def collecte_rust(dossier, banc, phase, ordre):
    lignes = []
    for t in RUST_TACHES:
        f = dossier / t / "resultat.json"
        if not f.is_file():
            continue
        d = json.loads(f.read_text())
        ok = bool(d.get("compile_lib") and d.get("total") and d.get("ok") == d.get("total"))
        detail = f"tests {d.get('ok', 0)}/{d.get('total', 0)}" + ("" if d.get("compile_lib") else " — ne compile pas")
        if d.get("verifications"):
            detail += " — vérifications : " + " → ".join(d["verifications"])
        lignes.append(_ligne(banc, "Rust (11 tâches)", t, _titre_rust(t), "programmation", "rust", phase, ordre, ok,
                             (d.get("ok") or 0) / (d.get("total") or 1) if d.get("compile_lib") else 0.0,
                             detail=detail, duree_s=d.get("duree_s"), tours=d.get("tours"), clippy=d.get("clippy"),
                             journal=str(dossier / f"{t}.journal.md") if (dossier / f"{t}.journal.md").is_file() else str(dossier / t / "reponse.md")))
    return lignes


def collecte_poly(dossier, banc="polyglotte", phase="avec atelier", ordre=2):
    lignes = []
    for f in sorted(glob.glob(str(dossier / "*/resultat.json"))):
        if "_serie" in Path(f).parent.name:
            continue
        d = json.loads(Path(f).read_text())
        lignes.append(_ligne(banc, "Langages (exercice de base, 61)", d["langage"],
                             "statistiques sur des entiers" if d["total"] == 5 else "exercice propre au langage",
                             "programmation", d["langage"], phase, ordre, d["ok"] == d["total"], d["ok"] / (d["total"] or 1),
                             detail=d.get("details", "")[:600], duree_s=d.get("duree_s"), appels=d.get("appels_outil"),
                             journal=str(Path(f).parent / "journal.md")))
    return lignes


def collecte_durs(dossier, banc="exercices-durs", sans=False):
    titres, lignes = _enonces_durs(), []
    noms = ({1: "sans atelier", 2: "sans atelier, aidé"} if sans else
            {1: "avec atelier — seul", 2: "avec atelier — aidé (tests ratés + algorithme)", 3: "avec atelier — aidé, 2e reprise"})
    for f in sorted(glob.glob(str(dossier / "*.json"))):
        d = json.loads(Path(f).read_text())
        lignes.append(_ligne(banc, "Exercices difficiles (96)", f"{d['langage']}--{d['probleme']}",
                             titres.get(d["probleme"], d["probleme"]), "algorithmique", d["langage"],
                             noms.get(d["phase"], f"phase {d['phase']}"), d["phase"] + (0 if sans else 10), d["ok"] == d["total"] and d["total"] > 0,
                             d["ok"] / (d["total"] or 1), detail=str(d.get("details", ""))[:600], duree_s=d.get("duree_s"),
                             appels=d.get("appels_outil"), journal=f))
    return lignes


def collecte_recopie(dossier, banc, famille):
    noms = {"brut": ("avant entraînement (sans méthode)", 1), "methode": ("après entraînement (méthode REA)", 2),
            "aide": ("reprise aidée (écarts cachés fournis)", 3),
            "methode2": ("après entraînement v2 (méthode + pipette)", 4),
            "methode3": ("après entraînement v3 (états extrêmes + formes), 1re passe", 5),
            "methode3b": ("après entraînement v3, 2e passe", 6),
            "methode4": ("après entraînement v4 (croisements, champs, écart global), 1re passe", 7),
            "methode4b": ("après entraînement v4, 2e passe", 8)}
    lignes = []
    for f in sorted(glob.glob(str(dossier / "*.json"))):
        d = json.loads(Path(f).read_text())
        if d.get("invalide"):   # plantage du banc, pas une mesure du modèle
            continue
        nom, ordre = noms.get(d["phase"], (d["phase"], 9))
        lignes.append(_ligne(banc, famille, d["app"], d["app"], "recopie d'application", "html/css/js", nom, ordre,
                             d["score"] >= 0.95, d["score"], detail=d.get("rapport", "")[:1500], duree_s=round(d.get("duree_min", 0) * 60),
                             tours=d.get("tours"), appels=sum((d.get("appels") or {}).values()) or None,
                             journal=str(Path(f).with_suffix(".log"))))
    return lignes


def collecte_claude():
    """Claude Code (campagne du 28-29/10) sur les 96 mêmes exercices difficiles. Phase « seul » = 1re série
    (resultats_v1), comparable au « seul » de Qwen ; phase « après relances » = état final après les relances
    (resultats, dont passes « opus » ; sans aide ni algorithme fourni). Les tâches coupées par le quota ne comptent pas."""
    titres = _enonces_durs()
    cibles = {Path(f).name.rsplit("--p", 1)[0] for f in glob.glob(str(DURS / "qwen_resultats" / "*.json"))}

    def lire(serie):
        r = {}
        for f in glob.glob(str(DURS / serie / "*.json")):
            d = json.loads(Path(f).read_text())
            det = str(d.get("details", ""))
            if d["id"] in cibles and "QUOTA" not in det and "aucun fichier" not in det:
                r[d["id"]] = d
        return r
    v1, relances = lire("resultats_v1"), lire("resultats")
    final = {**v1, **relances}
    lignes = []
    for phase, ordre, jeu, trav in (("avec atelier — seul", 11, v1, "travail_v1"),
                                    ("avec atelier — après relance(s)", 12, final, None)):
        for tid in sorted(jeu):
            d = jeu[tid]
            j = DURS / (trav or ("travail" if tid in relances else "travail_v1")) / tid / "journal.md"
            lignes.append(_ligne("exercices-durs", "Exercices difficiles (96)", tid, titres.get(d["probleme"], d["probleme"]),
                                 "algorithmique", d["langage"], phase, ordre, d["ok"] == d["total"] and d["total"] > 0,
                                 d["ok"] / (d["total"] or 1), detail=det_or(d), duree_s=d.get("duree_s"),
                                 journal=str(j) if j.is_file() else ""))
    return lignes


def det_or(d):
    return str(d.get("details") or f"tests {d.get('ok')}/{d.get('total')}")[:600]


def collecter(etiquette, reference="qwen3.8"):
    """Toutes les lignes détaillées d'un modèle, à partir des dossiers de résultats de chaque banc."""
    if etiquette == "claude-code":
        return collecte_claude()
    s = _suffixe(etiquette, reference)
    sr = lambda m: RUST / (f"resultats/{m}{s}")  # noqa: E731
    return (collecte_rust(sr("brut"), "rust-brut", "sans atelier", 1)
            + collecte_rust(sr("atelier"), "rust-atelier", "avec atelier", 2)
            + collecte_poly(POLY / f"resultats-sans-atelier{s}", "polyglotte-sans", "sans atelier", 1)
            + collecte_poly(POLY / f"resultats{s}")
            + collecte_durs(DURS / f"qwen_resultats-sans-atelier{s}", "exercices-durs-sans", sans=True)
            + collecte_durs(DURS / f"qwen_resultats{s}")
            + collecte_recopie(RECOPIE / f"banc/resultats-aveugle{s}", "recopie-aveugle", "Recopie sans code source (6 applis)")
            + collecte_recopie(RECOPIE / f"banc/resultats{s}", "recopie-complet", "Recopie avec styles et scripts (6 applis)"))


def enregistrer_exercices(etiquette, reference="qwen3.8"):
    EXERCICES.mkdir(exist_ok=True)
    lignes = collecter(etiquette, reference)
    (EXERCICES / f"{etiquette}.json").write_text(json.dumps(lignes, ensure_ascii=False))
    return len(lignes)


def lister(_a):
    for b in bancs("qwen4"):
        print(f"- {b['id']:16s} {b['nom']} ({b['duree']})\n    mesure : {b['mesure']}\n    {' '.join(b['cmd'])}  [dans {b['cwd']}]")


def enregistrer(etiquette, modele, scores, notes=""):
    SCORES.mkdir(exist_ok=True)
    f = SCORES / f"{etiquette}.json"
    ancien = json.loads(f.read_text()) if f.is_file() else {"bancs": {}}
    ancien.update({"etiquette": etiquette, "modele": modele, "maj": time.strftime("%Y-%m-%d %H:%M")})
    if notes:
        ancien["notes"] = notes
    ancien["bancs"].update(scores)
    f.write_text(json.dumps(ancien, ensure_ascii=False, indent=1))
    return f


def instantane(a):
    scores = {}
    for b in bancs(a.etiquette, a.reference):
        try:
            scores[b["id"]] = {**b["score"](), "date_releve": time.strftime("%Y-%m-%d %H:%M")}
        except Exception as e:  # noqa: BLE001
            scores[b["id"]] = {"erreur": str(e)}
    print(json.dumps(scores, ensure_ascii=False, indent=1)[:4000])
    print("→", enregistrer(a.etiquette, a.modele, scores))
    print("→", enregistrer_exercices(a.etiquette, a.reference), "lignes détaillées")


def passer(a):
    if a.etiquette == a.reference:
        sys.exit("L'étiquette de référence ne se repasse pas (ses résultats seraient écrasés) : choisis-en une autre.")
    env = {**os.environ, "QWEN_MODELE": a.modele, "REGISTRE_ETIQUETTE": a.etiquette, "CARNET_GEL": "1"}
    if a.url:
        env["QWEN_URL"] = a.url
    choisis = a.bancs.split(",") if a.bancs else None
    journal = ICI / "journaux"
    journal.mkdir(exist_ok=True)
    for b in bancs(a.etiquette, a.reference):
        if choisis and b["id"] not in choisis:
            continue
        t0 = time.time()
        print(f"{time.strftime('%H:%M')} ▶ {b['id']} — {b['nom']}", flush=True)
        with open(journal / f"{a.etiquette}-{b['id']}.log", "w") as j:
            r = subprocess.run(b["cmd"], cwd=b["cwd"], env={**env, **b.get("env", {})}, stdout=j, stderr=subprocess.STDOUT)
        sc = {**b["score"](), "duree_min": round((time.time() - t0) / 60), "code_retour": r.returncode,
              "date_releve": time.strftime("%Y-%m-%d %H:%M")}
        enregistrer(a.etiquette, a.modele, {b["id"]: sc})
        enregistrer_exercices(a.etiquette, a.reference)   # le tableau de l'interface se remplit banc après banc
        print(f"{time.strftime('%H:%M')} ✔ {b['id']} : {json.dumps({k: v for k, v in sc.items() if k != 'par_app'}, ensure_ascii=False)}", flush=True)
    comparer(a)


def _resume(sc):
    if not sc or "erreur" in sc:
        return "—"
    if "moyennes" in sc:
        m = sc["moyennes"]
        return " / ".join(f"{ph} {m[ph]:.0%}" for ph in ("brut", "methode", "aide") if ph in m) or "—"
    t = f"{sc['reussis']}/{sc['total']}"
    if "aide_reussis" in sc:
        t += f" (aidé {sc['aide_reussis']}/{sc['total']})"
    return t


def comparer(_a=None):
    fichiers = sorted(SCORES.glob("*.json"))
    if not fichiers:
        sys.exit("Aucun score enregistré.")
    tous = [json.loads(f.read_text()) for f in fichiers]
    ids = [b["id"] for b in bancs("x")]
    noms = {b["id"]: b["nom"] for b in bancs("x")}
    lignes = ["# Comparatif des modèles sur le registre de tests", "",
              "| Banc | " + " | ".join(f"{t['etiquette']} ({t.get('modele', '?')})" for t in tous) + " |",
              "|---|" + "---|" * len(tous)]
    for i in ids:
        lignes.append(f"| {noms[i]} | " + " | ".join(_resume(t["bancs"].get(i)) for t in tous) + " |")
    notes = [f"- **{t['etiquette']}** : {t['notes']}" for t in tous if t.get("notes")]
    if notes:
        lignes += ["", "Notes :"] + notes
    texte = "\n".join(lignes) + "\n"
    (ICI / "COMPARATIF.md").write_text(texte)
    print(texte)


def main():
    p = argparse.ArgumentParser()
    sp = p.add_subparsers(dest="action", required=True)
    sp.add_parser("liste").set_defaults(f=lister)
    i = sp.add_parser("instantane"); i.set_defaults(f=instantane)
    i.add_argument("--etiquette", default="qwen3.8"); i.add_argument("--modele", default="halogen-qwen3.8-flash-next")
    i.add_argument("--reference", default="qwen3.8")
    q = sp.add_parser("passer"); q.set_defaults(f=passer)
    q.add_argument("--etiquette", required=True); q.add_argument("--modele", required=True)
    q.add_argument("--url", default=""); q.add_argument("--bancs", default="")
    q.add_argument("--reference", default="qwen3.8")
    sp.add_parser("comparer").set_defaults(f=comparer)
    a = p.parse_args()
    a.f(a)


if __name__ == "__main__":
    main()
