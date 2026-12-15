import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "commun"))
sys.path.insert(0, str(Path(__file__).parent))
from agent import tests_caches  # noqa: E402
import gen  # noqa: E402

CACHE = r'''
import json, os, subprocess, time
statuts = json.load(open("_cachees/statuts.json"))
c = subprocess.run("gcc -O2 -o sat sat.c -lm", shell=True, capture_output=True, text=True)
if c.returncode:
    print(json.dumps({"reussis": 0, "total": len(statuts), "details": ["compilation : " + c.stderr[-1500:]]})); raise SystemExit
ok, det = 0, []
for nom, sat in statuts.items():
    chemin = "_cachees/%s.cnf" % nom
    clauses, n = [], 0
    cur = []
    for l in open(chemin):
        if l.startswith(("c", "p")):
            if l.startswith("p"): n = int(l.split()[2])
            continue
        for x in map(int, l.split()):
            if x == 0: clauses.append(cur); cur = []
            else: cur.append(x)
    t0 = time.time()
    try:
        r = subprocess.run(["./sat", chemin], capture_output=True, text=True, timeout=20)
        out = r.stdout
    except subprocess.TimeoutExpired:
        det.append("✘ %s : délai de 20 s dépassé" % nom); continue
    lignes = out.splitlines()
    s = next((l for l in lignes if l.startswith("s ")), "")
    if s == "s UNSATISFIABLE":
        bon = not sat; msg = "UNSAT" + ("" if bon else " — FAUX, l'instance est satisfiable")
    elif s == "s SATISFIABLE":
        val = {}
        for l in lignes:
            if l.startswith("v "):
                for x in map(int, l[2:].split()):
                    if x: val[abs(x)] = x > 0
        manque = [v for v in range(1, n + 1) if v not in val]
        faux = [c for c in clauses if not any(val.get(abs(x)) == (x > 0) for x in c)]
        bon = sat and not manque and not faux
        msg = "SAT" + ("" if bon else " — modèle invalide (%d variables sans valeur, %d clauses fausses)%s" % (
            len(manque), len(faux), "" if sat else " ; l'instance est UNSAT !"))
    else:
        bon, msg = False, "pas de ligne s (sortie : %r)" % out[:200]
    ok += bon
    det.append("%s %s : %s (%.1f s)" % ("✔" if bon else "✘", nom, msg, time.time() - t0))
print(json.dumps({"reussis": ok, "total": len(statuts), "details": det}, ensure_ascii=False))
'''


def noter(projet):
    if not (Path(projet) / "sat.c").is_file():
        return {"score": 0.0, "rapport": "sat.c absent"}
    fichiers = {"_cache_test.py": CACHE}
    statuts = {}
    for nom, txt, sat in gen.cachees():
        fichiers[f"_cachees/{nom}.cnf"] = txt
        statuts[nom] = sat
    fichiers["_cachees/statuts.json"] = json.dumps(statuts)
    return tests_caches(projet, fichiers, "python3 _cache_test.py", 1800)
