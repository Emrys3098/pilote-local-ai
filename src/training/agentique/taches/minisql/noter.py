import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "commun"))
from agent import tests_caches  # noqa: E402

def donnees():
    import random
    r = random.Random(42)
    villes = ["Lyon", "Paris", "Nantes", None, "Lille"]
    s = ["CREATE TABLE dept (id INTEGER, nom TEXT, ville TEXT)",
         "INSERT INTO dept VALUES " + ",".join(f"({i},'{n}',{repr(v) if v else 'NULL'})" for i, (n, v) in enumerate(
             [("Ventes", "Lyon"), ("R&D", "Paris"), ("Compta", None), ("Support", "Nantes"), ("Vide", "Lille")], 1)),
         "CREATE TABLE emp (id INTEGER, nom TEXT, dept_id INTEGER, salaire REAL, age INTEGER, chef_id INTEGER)"]
    noms = ["Ana", "bob", "Céline", "Dan", "Eve", "fred", "Gus", "Hélène", "Ivo", "Jo", "Kim", "Léa", "Max", "Noé",
            "O'Neil", "Pia", "Quentin", "Rémi", "Sam", "Tom", "Ugo", "Val", "Wil", "Xan", "Yan", "Zoé"]
    rangs = []
    for i, n in enumerate(noms, 1):
        d = r.choice([1, 2, 3, 4, None, 9])
        sal = r.choice([None, 1800.0, 2100.5, 2500.0, 3200.5, 4000.0, 2500.0])
        age = r.choice([None, 22, 25, 31, 40, 47, 58, 31])
        chef = r.choice([None, 1, 2, 3])
        q = lambda v: "NULL" if v is None else repr(v)
        rangs.append(f"({i},'{n.replace(chr(39), chr(39) * 2)}',{q(d)},{q(sal)},{q(age)},{q(chef)})")
    s.append("INSERT INTO emp VALUES " + ",".join(rangs))
    s.append("CREATE TABLE notes (eleve TEXT, matiere TEXT, note INTEGER)")
    s.append("INSERT INTO notes VALUES " + ",".join(f"('{e}','{m}',{r.choice(['NULL', 7, 10, 12, 15, 18, 20])})"
                                                for e in ["a", "b", "c", "d"] for m in ["maths", "fr", "hist"]))
    return ";\n".join(s) + ";\n"

REQUETES = [
 "SELECT * FROM dept ORDER BY id",
 "SELECT nom FROM emp WHERE age > 30 ORDER BY id",
 "SELECT nom, salaire FROM emp WHERE salaire IS NULL ORDER BY id",
 "SELECT nom FROM emp WHERE salaire IS NOT NULL AND age IS NULL ORDER BY nom",
 "SELECT COUNT(*), COUNT(age), COUNT(DISTINCT age), SUM(age), AVG(age), MIN(age), MAX(age) FROM emp",
 "SELECT dept_id, COUNT(*) AS n FROM emp GROUP BY dept_id ORDER BY dept_id",
 "SELECT dept_id, AVG(salaire), MAX(salaire) FROM emp GROUP BY dept_id HAVING COUNT(*) > 2 ORDER BY dept_id",
 "SELECT e.nom, d.nom FROM emp e JOIN dept d ON e.dept_id = d.id ORDER BY e.id",
 "SELECT e.nom, d.nom FROM emp AS e LEFT JOIN dept AS d ON e.dept_id = d.id ORDER BY e.id",
 "SELECT d.nom, COUNT(e.id) FROM dept d LEFT JOIN emp e ON e.dept_id = d.id GROUP BY d.id, d.nom ORDER BY d.id",
 "SELECT DISTINCT age FROM emp ORDER BY age",
 "SELECT DISTINCT dept_id, age FROM emp WHERE age < 40",
 "SELECT nom FROM emp WHERE nom LIKE 'b%' OR nom LIKE '%É%' OR nom LIKE '_a%' ORDER BY id",
 "SELECT nom FROM emp WHERE nom NOT LIKE '%e%' ORDER BY id",
 "SELECT nom FROM emp WHERE age BETWEEN 25 AND 40 ORDER BY age DESC, id",
 "SELECT nom FROM emp WHERE age NOT BETWEEN 25 AND 40 ORDER BY id",
 "SELECT nom FROM emp WHERE dept_id IN (1, 3) ORDER BY id",
 "SELECT nom FROM emp WHERE dept_id NOT IN (1, 3) ORDER BY id",
 "SELECT nom FROM emp WHERE dept_id NOT IN (1, NULL) ORDER BY id",
 "SELECT nom, age FROM emp ORDER BY age, nom LIMIT 5",
 "SELECT nom, age FROM emp ORDER BY age DESC, id LIMIT 4 OFFSET 3",
 "SELECT 7 / 2, 7 % 3, 7.0 / 2, -7 / 2, 1 + 2 * 3, (1 + 2) * 3, 10 - 4 - 3",
 "SELECT 1 / 0, NULL + 1, 'a' || 'b' || NULL, 'a' || 'b'",
 "SELECT NULL = NULL, NULL IS NULL, 1 = 1, 1 < 2, 2 <> 2, 3 != 4, NOT 0, NOT NULL",
 "SELECT NULL AND 0, NULL AND 1, NULL OR 1, NULL OR 0",
 "SELECT ABS(-3), ABS(-2.5), LENGTH('héllo'), UPPER('abc'), LOWER('ÀBC'), COALESCE(NULL, NULL, 3, 4)",
 "SELECT ROUND(2.567, 2), ROUND(2.5), ROUND(-2.5), ROUND(7)",
 "SELECT nom, COALESCE(salaire, 0) * 2 AS double FROM emp ORDER BY double DESC, id LIMIT 6",
 "SELECT 'L''apostrophe', LENGTH('O''Neil')",
 "SELECT nom FROM emp WHERE nom = 'O''Neil'",
 "SELECT SUM(salaire) FROM emp WHERE id > 1000",
 "SELECT COUNT(*), AVG(salaire), MIN(nom) FROM emp WHERE id > 1000",
 "SELECT eleve, SUM(note), AVG(note), COUNT(note) FROM notes GROUP BY eleve ORDER BY eleve",
 "SELECT matiere, MAX(note) - MIN(note) FROM notes GROUP BY matiere HAVING MAX(note) > 15 ORDER BY matiere",
 "SELECT eleve FROM notes GROUP BY eleve HAVING SUM(note) >= 40 ORDER BY eleve",
 "SELECT a.nom, b.nom FROM emp a JOIN emp b ON a.chef_id = b.id ORDER BY a.id",
 "SELECT a.nom, b.nom FROM emp a LEFT JOIN emp b ON a.chef_id = b.id WHERE b.nom IS NULL ORDER BY a.id",
 "SELECT d.ville, COUNT(*) FROM emp e JOIN dept d ON e.dept_id = d.id GROUP BY d.ville ORDER BY d.ville",
 "SELECT e.nom, d.nom, c.nom FROM emp e JOIN dept d ON e.dept_id = d.id LEFT JOIN emp c ON e.chef_id = c.id ORDER BY e.id",
 "SELECT emp.* FROM emp WHERE id <= 3 ORDER BY id",
 "SELECT d.*, e.nom FROM dept d JOIN emp e ON e.dept_id = d.id WHERE e.age = 31 ORDER BY e.id",
 "SELECT age, COUNT(*) FROM emp GROUP BY age ORDER BY COUNT(*) DESC, age",
 "SELECT nom FROM emp ORDER BY LENGTH(nom) DESC, nom LIMIT 3",
 "SELECT UPPER(nom) AS u FROM emp WHERE LOWER(nom) LIKE '%o%' ORDER BY u",
 "SELECT dept_id, SUM(salaire) AS t FROM emp WHERE salaire > 2000 GROUP BY dept_id HAVING t > 4000 ORDER BY t DESC, dept_id",
 "SELECT COUNT(DISTINCT dept_id), COUNT(DISTINCT chef_id) FROM emp",
 "SELECT 2 + 3.5, 3 * 1.5, 10 / 4.0, 1e2, 5 > 4.9",
 "SELECT nom FROM emp WHERE NOT (age > 30 OR age IS NULL) ORDER BY id",
 "SELECT nom FROM emp WHERE age > 30 AND (dept_id = 1 OR dept_id = 2) ORDER BY id",
 "SELECT MIN(salaire), MAX(nom), MIN(age) FROM emp",
 # modifications
 "UPDATE emp SET salaire = salaire * 2 WHERE dept_id = 1; SELECT id, salaire FROM emp ORDER BY id",
 "UPDATE emp SET age = age + 1, nom = nom || '+' WHERE age IS NOT NULL AND age < 30; SELECT nom, age FROM emp ORDER BY id",
 "DELETE FROM emp WHERE age IS NULL OR salaire < 2200; SELECT COUNT(*) FROM emp; SELECT nom FROM emp ORDER BY id",
 "DELETE FROM notes; SELECT COUNT(*), SUM(note) FROM notes",
 "CREATE TABLE t (a INTEGER, b TEXT); INSERT INTO t (b, a) VALUES ('x', 1), ('y', 2); INSERT INTO t (a) VALUES (3); SELECT * FROM t ORDER BY a",
 "DROP TABLE notes; CREATE TABLE notes (x INTEGER); INSERT INTO notes VALUES (5); SELECT * FROM notes",
 # erreurs
 "SELECT * FROM inconnue",
 "SELECT colonne_inconnue FROM emp",
 "SELEC nom FROM emp",
 "SELECT nom FROM emp WHERE; SELECT 1",
 "SELECT * FROM inconnue; SELECT COUNT(*) FROM dept",
]

CACHE = r'''
import json, sqlite3, subprocess, sys, re
src = open("minisql.py").read()
if re.search(r"^\s*(import|from)\s+sqlite3|__import__|importlib", src, re.M):
    print(json.dumps({"reussis": 0, "total": 1, "details": ["sqlite3 ou import dynamique interdit"]})); sys.exit()
cfg = json.load(open("_cas.json"))
def fmt(v):
    return "NULL" if v is None else repr(v) if isinstance(v, float) else str(v)
def attendu(setup, req):
    """Liste de (instruction, bloc attendu) pour chaque SELECT et chaque instruction en erreur."""
    c = sqlite3.connect(":memory:"); c.executescript(setup); out = []
    for st in [s for s in req.split(";") if s.strip()]:
        try:
            rows = c.execute(st).fetchall()
        except Exception:
            out.append((st, ["ERREUR"])); continue
        if st.strip().upper().startswith("SELECT"):
            out.append((st, ["|".join(fmt(v) for v in r) for r in rows]))
    return out
def blocs(texte):
    lignes, res, cur, i = texte.splitlines(), [], [], 0
    while i < len(lignes):
        l = lignes[i]
        if l.startswith("ERREUR"):
            if cur: res.append(cur); cur = []
            res.append(["ERREUR"])
            if i + 1 < len(lignes) and lignes[i + 1] == "": i += 1
        elif l == "":
            res.append(cur); cur = []
        else:
            cur.append(l)
        i += 1
    if cur: res.append(cur)
    return res
ok, det = 0, []
for req in cfg["requetes"]:
    att = attendu(cfg["setup"], req)
    try:
        r = subprocess.run([sys.executable, "minisql.py"], input=cfg["setup"] + req + ";\n",
                           capture_output=True, text=True, timeout=20)
        obt = blocs(r.stdout)
    except subprocess.TimeoutExpired:
        obt = None
    good = obt is not None and len(obt) == len(att) and all(
        o == a if ("ORDER BY" in st.upper() or a == ["ERREUR"]) else sorted(o) == sorted(a)
        for o, (st, a) in zip(obt, att))
    ok += good
    det.append(("✔ " if good else "✘ ") + req[:110] + ("" if good else "  → attendu %s, obtenu %s" % (
        json.dumps([a for _, a in att], ensure_ascii=False)[:300], json.dumps(obt, ensure_ascii=False)[:300])))
print(json.dumps({"reussis": ok, "total": len(cfg["requetes"]), "details": det}, ensure_ascii=False))
'''


def noter(projet):
    if not (Path(projet) / "minisql.py").is_file():
        return {"score": 0.0, "rapport": "minisql.py absent"}
    cas = json.dumps({"setup": donnees(), "requetes": REQUETES}, ensure_ascii=False)
    return tests_caches(projet, {"_cache_test.py": CACHE, "_cas.json": cas}, "python3 _cache_test.py", 1500)
