"""Suit une campagne de recopie : à chaque application notée, compare à la meilleure note précédente
(phases sans aide) et écrit une ligne RECUL / PROGRES / EGAL. Fin : ligne FIN.
   python surveiller_regressions.py methode3,methode3b"""
import json
import sys
import time
from pathlib import Path

RES = Path(__file__).parent / "resultats-aveugle"
SUIVIES = sys.argv[1].split(",")
AVANT = ["brut", "methode", "methode2", "methode3", "methode3b", "methode4", "methode4b", "methode5", "methode5b"]
ETAT = Path(__file__).parent / ".surveillance-signales"
deja = set(ETAT.read_text().split()) if ETAT.is_file() else set()
vus = set()


def note(ph, app):
    f = RES / f"{ph}-{app}.json"
    if not f.is_file():
        return None
    d = json.loads(f.read_text())
    return None if d.get("invalide") else d["score"]


debut = float(sys.argv[2]) if len(sys.argv) > 2 else time.time()
JOURNAL = Path(sys.argv[3]) if len(sys.argv) > 3 else None   # journal de campagne relu par sondage (pas d'inotify)
lu = JOURNAL.stat().st_size if JOURNAL and JOURNAL.is_file() else 0
while True:
    for ph in SUIVIES:
        for f in sorted(RES.glob(f"{ph}-*.json")):
            if f.stat().st_mtime < debut or f in vus:
                continue
            vus.add(f)
            app = f.stem[len(ph) + 1:]
            s = json.loads(f.read_text())["score"]
            prec = [(note(p, app), p) for p in AVANT[:AVANT.index(ph)]]
            prec = [x for x in prec if x[0] is not None]
            best, pb = max(prec) if prec else (0, "-")
            dernier = prec[-1] if prec else (0, "-")
            etat = "RECUL" if s < best - 0.005 else ("PROGRES" if s > best + 0.005 else "EGAL")
            if f.name in deja:
                continue
            deja.add(f.name); ETAT.write_text("\n".join(sorted(deja)))
            print(f"{etat} {ph} {app} {s:.0%} (meilleur avant {best:.0%} en {pb}, précédent {dernier[0]:.0%} en {dernier[1]})", flush=True)
    if JOURNAL and JOURNAL.is_file() and JOURNAL.stat().st_size > lu:
        with open(JOURNAL, errors="replace") as j:
            j.seek(lu)
            for ligne in j.read().splitlines():
                if any(m in ligne for m in ("Traceback", "Error", "===", "erreur")):
                    print(ligne[:300], flush=True)
            lu = j.tell()
    if len(vus) >= 6 * len(SUIVIES):
        print("FIN", flush=True)
        break
    time.sleep(30)
