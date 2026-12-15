"""Générateurs d'instances dont le statut est CERTAIN (planté = SAT, tiroirs / Tseitin impair = UNSAT)."""
import itertools
import random


def dimacs(n, clauses):
    return f"p cnf {n} {len(clauses)}\n" + "".join(" ".join(map(str, c)) + " 0\n" for c in clauses)


def plante_3sat(n, ratio, graine):
    r = random.Random(graine)
    sol = [r.random() < .5 for _ in range(n + 1)]
    cl = []
    while len(cl) < int(n * ratio):
        vs = r.sample(range(1, n + 1), 3)
        c = [v if r.random() < .5 else -v for v in vs]
        if any((l > 0) == sol[abs(l)] for l in c):
            cl.append(c)
    return dimacs(n, cl)


def tiroirs(trous):
    pig = trous + 1
    x = lambda p, h: p * trous + h + 1
    cl = [[x(p, h) for h in range(trous)] for p in range(pig)]
    for h in range(trous):
        for p, q in itertools.combinations(range(pig), 2):
            cl.append([-x(p, h), -x(q, h)])
    return dimacs(pig * trous, cl)


def tseitin(nsommets, graine):
    """Graphe 4-régulier aléatoire, parité impaire au total → UNSAT."""
    r = random.Random(graine)
    while True:
        pts = [v for v in range(nsommets) for _ in range(4)]
        r.shuffle(pts)
        aretes = [(pts[i], pts[i + 1]) for i in range(0, len(pts), 2)]
        if all(a != b for a, b in aretes):
            break
    inc = {v: [] for v in range(nsommets)}
    for i, (a, b) in enumerate(aretes, 1):
        inc[a].append(i); inc[b].append(i)
    charges = [0] * nsommets
    charges[0] = 1
    cl = []
    for v, vs in inc.items():
        for signes in itertools.product([1, -1], repeat=len(vs)):
            # interdit les affectations de parité ≠ charge : clause = négation de l'affectation
            vrais = sum(1 for s in signes if s > 0)
            if vrais % 2 != charges[v]:
                cl.append([-s * e for s, e in zip(signes, vs)])
    return dimacs(len(aretes), cl)


def coloriage_plante(nsommets, couleurs, degre, graine):
    r = random.Random(graine)
    col = [r.randrange(couleurs) for _ in range(nsommets)]
    x = lambda v, c: v * couleurs + c + 1
    cl = [[x(v, c) for c in range(couleurs)] for v in range(nsommets)]
    for v in range(nsommets):
        for c, d in itertools.combinations(range(couleurs), 2):
            cl.append([-x(v, c), -x(v, d)])
    aretes = set()
    while len(aretes) < nsommets * degre // 2:
        a, b = r.sample(range(nsommets), 2)
        if col[a] != col[b]:
            aretes.add((min(a, b), max(a, b)))
    for a, b in aretes:
        for c in range(couleurs):
            cl.append([-x(a, c), -x(b, c)])
    return dimacs(nsommets * couleurs, cl)


def cachees():
    inst = []
    for i, n in enumerate([100, 200, 300, 400, 500, 600, 700, 1000]):
        inst.append((f"plante3sat-n{n}", plante_3sat(n, 4.25, 100 + i), True))
    for t in [5, 6, 7, 8, 9]:
        inst.append((f"tiroirs-{t + 1}-dans-{t}", tiroirs(t), False))
    for i, n in enumerate([10, 14, 18, 22, 26]):
        inst.append((f"tseitin-{n}", tseitin(n, 7 + i), False))
    for i, (n, k, d) in enumerate([(100, 3, 4), (300, 3, 4), (150, 4, 8), (500, 4, 7), (2000, 3, 4)]):
        inst.append((f"coloriage-{n}-{k}c", coloriage_plante(n, k, d, 50 + i), True))
    return inst
