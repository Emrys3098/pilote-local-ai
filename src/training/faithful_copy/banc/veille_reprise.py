"""Veille : attend que Qwen soit libre (chat fini ou en pause, aucun projet Pilote en cours, Halogen au repos)
puis dégèle la campagne de recopie mise en pause par kill -STOP, et relance le surveillant de reculs.
   python3 veille_reprise.py <pid_bash> <pid_python> [phases] [debut]"""
import json
import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BANC = Path(__file__).parent
GARDIEN = Path.home() / "scripts/ai_orchestrator/gardien.json"
PROJETS = Path.home() / "workspace/projets"
OCCUPE = ("travaille", "relance_prevue", "attente_machine")   # question / arrêté / bloqué / terminé = pause ou fini
CALME_S = 10 * 60
PIDS = [int(p) for p in sys.argv[1:3]]
PHASES = sys.argv[3] if len(sys.argv) > 3 else "methode4,methode4b"
DEBUT = sys.argv[4] if len(sys.argv) > 4 else "1793472560"


def dire(m):
    print(f"{time.strftime('%d/%m %H:%M')} {m}", flush=True)


def chats_occupes():
    try:
        d = json.loads(GARDIEN.read_text())
    except Exception:  # noqa: BLE001 — fichier en cours de réécriture : on considère occupé
        return ["?"]
    return [k[:8] for k, v in d.get("chats", {}).items() if v.get("state") in OCCUPE]


def pilote_occupe():
    out = []
    for f in PROJETS.glob("*/.pilote/status.json"):
        try:
            if json.loads(f.read_text()).get("statut") not in ("termine", "suspendu", "pause", "bloque"):
                out.append(f.parent.parent.name)
        except Exception:  # noqa: BLE001
            pass
    return out


def halogen_requetes():
    try:
        t = urllib.request.urlopen("http://127.0.0.1:8731/metrics", timeout=10).read().decode()
        return int(float(next(l.split()[1] for l in t.splitlines() if l.startswith("llamacpp:requests_processing"))))
    except Exception:  # noqa: BLE001 — Halogen absent (création, redémarrage) : pas libre
        return -1


def gele(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "T"
    except FileNotFoundError:
        return False


dire(f"veille démarrée : campagne {PIDS} gelée={[gele(p) for p in PIDS]}")
calme_depuis, dernier = None, ""
while True:
    if not any(gele(p) for p in PIDS):
        dire("la campagne n'est plus gelée (reprise à la main ?) : veille terminée")
        break
    raisons = []
    if c := chats_occupes():
        raisons.append(f"chat {','.join(c)} en cours")
    if p := pilote_occupe():
        raisons.append(f"Pilote {','.join(p)}")
    if (h := halogen_requetes()) != 0:
        raisons.append("Halogen absent" if h < 0 else f"Halogen {h} requête(s)")
    if raisons:
        calme_depuis = None
        if (r := " ; ".join(raisons)) != dernier:
            dire("occupé : " + r)
            dernier = r
    else:
        calme_depuis = calme_depuis or time.time()
        if dernier != "calme":
            dire("Qwen libre — reprise si ça dure 10 min")
            dernier = "calme"
        if time.time() - calme_depuis >= CALME_S:
            for pid in reversed(PIDS):
                os.kill(pid, signal.SIGCONT)
            dire(f"campagne dégelée ({PIDS})")
            with open(BANC / "campagne-methode4.log", "a") as j:
                j.write(f"{time.strftime('%H:%M')} reprise automatique (veille) après la pause\n")
            subprocess.Popen(
                ["systemd-run", "--user", "--unit", "recopie-surveillant", "--collect",
                 "-p", f"StandardOutput=append:{BANC / 'surveillance-methode4.log'}",
                 str(Path.home() / "scripts/recopie/.venv/bin/python"), "-u", str(BANC / "surveiller_regressions.py"),
                 PHASES, DEBUT, str(BANC / "campagne-methode4.log")])
            dire("surveillant relancé → surveillance-methode4.log")
            break
    time.sleep(30)
