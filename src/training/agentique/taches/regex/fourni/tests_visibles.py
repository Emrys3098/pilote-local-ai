import re, time
from moteur import chercher

def ref(m, t):
    r = re.search(m, t)
    return None if r is None else (r.start(), r.end(), r.groups())

for m, t in [("a+b", "xxaaab"), ("(a|ab)(c|bcd)(d*)", "abcd"), ("(a*?)(a+)", "aaa"), (r"\bmot\b", "un mot ici"),
             (r"(\d+)-(\d+)?", "tel 12-"), ("^$", ""), ("x$", "x\n"), ("[^a-c]+", "abcdef"), ("(a)|b", "b")]:
    assert chercher(m, t) == ref(m, t), (m, t, chercher(m, t), ref(m, t))
t0 = time.time(); assert chercher("(a|aa)*c", "a" * 30000) is None; assert time.time() - t0 < 2, "trop lent"
try:
    chercher("(ab", "ab"); raise SystemExit("motif invalide accepté")
except ValueError:
    pass
print("tests visibles OK")
