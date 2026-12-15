"""Calibre le banc CAO : exécute chaque solution de référence (ref.py) comme le ferait cao_modeliser, mesure son
volume → attendu.json, puis vérifie que le correcteur donne 100 % à la référence. Usage : calibrer.py [tâches…]"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

ICI = Path(__file__).parent
sys.path.insert(0, str(ICI))
from commun_cao import CAO, PY, mesurer, noter_attendu  # noqa: E402

ids = sys.argv[1:] or sorted(p.name for p in (ICI / "taches").iterdir() if (p / "ref.py").exists())
for tid in ids:
    td = ICI / "taches" / tid
    projet = ICI / "travail" / "_calibrage" / tid
    shutil.rmtree(projet, ignore_errors=True)
    projet.mkdir(parents=True)
    code = (td / "ref.py").read_text()
    r = subprocess.run([str(PY), "-c", "import sys; sys.path.insert(0, sys.argv[1]); import cao_server as s; from pathlib import Path; "
                        "print(s.modeliser_dans(Path(sys.argv[2]), sys.argv[3], open(sys.argv[4]).read()))",
                        str(CAO), str(projet), tid, str(td / "ref.py")], capture_output=True, text=True, timeout=600)
    print(f"--- {tid}\n{r.stdout[-1500:]}{r.stderr[-1500:]}")
    att = json.loads((td / "attendu.json").read_text())
    m = mesurer(projet, {"pieces": {n: {"fichier": a["fichier"]} for n, a in att["pieces"].items()}})
    for n, a in att["pieces"].items():
        if m[n].get("ok"):
            a["volume"] = round(m[n]["volume"], 3)
    (td / "attendu.json").write_text(json.dumps(att, ensure_ascii=False, indent=1))
    note = noter_attendu(projet, td / "attendu.json")
    print(f"NOTE RÉFÉRENCE {tid} : {note['score']:.0%}")
    if note["score"] < 1:
        print("\n".join(l for l in note["rapport"].splitlines() if l.startswith("✘") or "points" in l))
