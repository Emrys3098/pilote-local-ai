import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "commun"))
from agent import tests_caches  # noqa: E402

CACHE = r'''
import json, random, re, signal, sys, time
src = open("moteur.py").read()
import re as _re
if _re.search(r"^\s*(import|from)\s+(re|regex|sre_\w+|_sre)\b|__import__|importlib", src, _re.M):
    print(json.dumps({"reussis": 0, "total": 1, "details": ["module re (ou équivalent) interdit"]})); sys.exit()
from moteur import chercher
rnd = random.Random(2026)
ATOMES = ["a", "b", "c", ".", "[ab]", "[^a]", "[a-c]", r"\d", r"\w", r"\s", r"\.", "x", "1"]
def motif(p=0):
    if p > 3 or rnd.random() < 0.3:
        s = rnd.choice(ATOMES)
    else:
        k = rnd.random()
        if k < 0.35: s = motif(p + 1) + motif(p + 1)
        elif k < 0.55: s = "(" + motif(p + 1) + "|" + motif(p + 1) + ")"
        elif k < 0.7: s = "(?:" + motif(p + 1) + ")"
        else: s = "(" + motif(p + 1) + ")"
    if rnd.random() < 0.35:
        s = ("(?:%s)" % s if len(s) > 1 and not s.startswith(("(", "[", "\\")) else s) + rnd.choice(
            ["*", "+", "?", "*?", "+?", "??", "{2}", "{1,3}", "{2,}", "{,2}", "{0,1}?"])
    return s
def texte():
    return "".join(rnd.choice("aabbc x1.\n") for _ in range(rnd.randint(0, 14)))
cas = []
for _ in range(330):
    m = motif()
    if rnd.random() < 0.15: m = "^" + m
    if rnd.random() < 0.15: m = m + "$"
    if rnd.random() < 0.08: m = r"\b" + m
    cas.append((m, texte(), 5))
# cas pathologiques : le résultat attendu est fixé à la main (re lui-même y explose)
PATHO = [("(a*)*b", "a" * 30000, None), ("(a|aa)*c", "a" * 30000, None), ("(a+)+$", "a" * 30000 + "b", None),
         ("(x+x+)+y", "x" * 30000, None), (r"(\w+\s?)*$", "mot " * 7000 + "!", (28001, 28001, (None,))),
         ("a{1,50}b", "a" * 200000, None), ("(.*)(.*)(.*)z", "y" * 20000, None),
         (r"[^\n]*fin", "abc" * 70000 + "fin", (0, 210003, ()))]
for m, t, _ in PATHO:
    cas.append((m, t, 2))
FIXE = {(m, t): a for m, t, a in PATHO}
for m in ["(ab", "ab)", "*a", "a**", "[ab", "a{2", "(?:", "a|*", "[]", "a{3,1}"]:
    cas.append((m, "ab", 5))
def alarme(*a): raise TimeoutError
signal.signal(signal.SIGALRM, alarme)
ok, det = 0, []
for m, t, d in cas:
    if (m, t) in FIXE:
        att = FIXE[(m, t)]
    else:
        try:
            r = re.search(m, t); att = None if r is None else (r.start(), r.end(), r.groups())
        except (re.error, OverflowError):
            att = "ValueError"
    t0 = time.time(); signal.alarm(d)
    try:
        obt = chercher(m, t)
        obt = None if obt is None else (obt[0], obt[1], tuple(obt[2]))
    except ValueError:
        obt = "ValueError"
    except TimeoutError:
        obt = "trop lent"
    except RecursionError:
        obt = "RecursionError"
    except Exception as e:
        obt = "%s: %s" % (type(e).__name__, str(e)[:60])
    signal.alarm(0)
    bon = obt == att
    ok += bon
    if not bon or d == 2:
        det.append("%s %r sur %r → attendu %r, obtenu %r (%.2f s)" % ("✔" if bon else "✘", m[:60], t[:30], att, obt, time.time() - t0))
print(json.dumps({"reussis": ok, "total": len(cas), "details": det}, ensure_ascii=False))
'''


def noter(projet):
    if not (Path(projet) / "moteur.py").is_file():
        return {"score": 0.0, "rapport": "moteur.py absent"}
    return tests_caches(projet, {"_cache_test.py": CACHE}, "python3 _cache_test.py", 1500)
