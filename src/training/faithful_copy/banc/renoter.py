"""Renote les copies finales d'une campagne avec le correcteur actuel (garde l'ancienne note à côté).
   python renoter.py resultats-aveugle travail-aveugle"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import recopie as R  # noqa: E402
from entrainement import SCENARIOS, BANC  # noqa: E402

CORRECTEUR = "appariement texte d abord (2026-11-01)"
res, trav = BANC / sys.argv[1], BANC / sys.argv[2]
for f in sorted(res.glob("*-*.json")):
    d = json.loads(f.read_text())
    dossier = trav / d["phase"] / d["app"]
    if not (dossier / "index.html").is_file():
        print(f.name, "pas de copie", dossier)
        continue
    n = R.comparer(R.servir(BANC / "originaux" / d["app"]), R.servir(dossier), SCENARIOS[d["app"]], avec_vision=False)
    d.setdefault("score_ancien_correcteur", d["score"])
    d.setdefault("historique", []).append({"correcteur": d.get("correcteur", "d'origine"), "score": d["score"]})
    d["score"], d["rapport"] = n["score"], n["rapport"]
    d["correcteur"] = CORRECTEUR
    f.write_text(json.dumps(d, ensure_ascii=False, indent=1))
    print(f"{f.stem:24} {d['score_ancien_correcteur']:.0%} → {d['score']:.0%}")
