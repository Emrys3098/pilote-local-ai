"""Ordonnanceur des entraînements de Qwen.

Règles (demande de l'utilisateur, 01/11/2026) :
  - l'IA ne sert à l'entraînement qu'en semaine (lundi → vendredi, hors jours fériés français) de 7 h à 16 h ;
  - l'utilisateur passe avant : dès qu'un chat travaille (gardien), qu'une réponse est en cours via l'orchestrateur
    ou qu'un projet Pilote tourne, l'entraînement est gelé ; il repart après 10 min de calme ;
  - pas de garde thermique (choix de l'utilisateur : 95-99 °C est le régime normal, le processeur se bride seul à 100 °C).
Gel = SIGSTOP sur tout le groupe de processus du travail (banc, Chromium…), reprise = SIGCONT.

   python3 ordonnanceur.py                      boucle (service entrainement-ordonnanceur)
   python3 ordonnanceur.py ajouter <id> <dossier> <commande…>
   python3 ordonnanceur.py etat | pause | reprendre | retirer <id>
"""
import datetime as dt
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ICI = Path(__file__).parent
FILE = ICI / "file.json"
ETAT = ICI / "etat.json"
MANUEL = ICI / "pause_manuelle"
DEROGATION = ICI / "hors_creneau_autorise"   # demande de l'admin (05/12) : entraîner hors créneau jusqu'à file vide
JOURNAUX = ICI / "journaux"
GARDIEN = Path.home() / "scripts/ai_orchestrator/gardien.json"
PROJETS = Path.home() / "workspace/projets"
SUIVI = ICI / "suivi.json"
NOTIF = Path.home() / "scripts/ai_orchestrator/notif_admin.sh"
HEURES = (7, 16)
CALME_S = 10 * 60


def dire(m):
    print(f"{time.strftime('%d/%m %H:%M')} {m}", flush=True)


def notifier(titre, message):
    """ntfy au salon de l'administrateur (demande du 03/11 : chaque étape et chaque réussite des entraînements)."""
    try:
        subprocess.Popen([str(NOTIF), titre, message[:900]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as e:
        dire(f"notification impossible : {e}")


# Lignes des journaux de campagne qui méritent une notification : note d'un exercice, bilan d'une phase, erreur
LIGNE_NOTEE = re.compile(r"^(PROGRES|EGAL|RECUL)\b|^===|\b\d+%\s+\(|Traceback|Correcteur en erreur")


def journaux_suivis(j):
    if j.get("suivi"):
        return [Path(os.path.expanduser(f)) for f in j["suivi"]]
    m = re.search(r">>\s*(\S+)", j["commande"])
    return [Path(os.path.expanduser(j["dossier"])) / m.group(1)] if m else [JOURNAUX / f"{j['id']}.log"]


def suivre(j, depart=False):
    """Notifie les nouvelles lignes notables des journaux du travail ; au lancement, on part de la fin actuelle."""
    pos = lire(SUIVI, {})
    for f in journaux_suivis(j):
        k = str(f)
        taille = f.stat().st_size if f.is_file() else 0
        if depart or k not in pos or taille < pos[k]:
            pos[k] = taille if depart or k not in pos else 0
            continue
        if taille == pos[k]:
            continue
        with open(f, errors="replace") as fh:
            fh.seek(pos[k])
            bloc = fh.read()
            pos[k] = fh.tell()
        for ligne in bloc.splitlines():
            ligne = ligne.strip()
            if not LIGNE_NOTEE.search(ligne):
                continue
            ligne = re.sub(r",?\s*\{'[^}]*\}", "", ligne)       # le détail des appels d'outils est trop long pour un téléphone
            titre = ("📉 Recul" if ligne.startswith("RECUL") else "📊 Bilan" if ligne.startswith("===")
                     else "⚠️ Erreur" if "Traceback" in ligne or "erreur" in ligne else "✅ Exercice noté")
            notifier(f"{titre} — {j['id']}", ligne)
    ecrire(SUIVI, pos)


def lire(p, defaut):
    try:
        return json.loads(p.read_text())
    except (OSError, json.JSONDecodeError):
        return defaut


def ecrire(p, d):
    t = p.with_suffix(".tmp")
    t.write_text(json.dumps(d, ensure_ascii=False, indent=1))
    os.replace(t, p)


def paques(a):
    b, c = divmod(a, 100)
    h = (19 * (a % 19) + b - b // 4 - (8 * b + 13) // 25 + 15) % 30
    l = (32 + 2 * (b % 4) + 2 * (c // 4) - h - c % 4) % 7
    m = (a % 19 + 11 * h + 22 * l) // 451
    mois, jour = divmod(h + l - 7 * m + 114, 31)
    return dt.date(a, mois, jour + 1)


def ferie(d):
    p = paques(d.year)
    mobiles = {p + dt.timedelta(days=n) for n in (1, 39, 50)}   # lundi de Pâques, Ascension, lundi de Pentecôte
    return (d.month, d.day) in {(1, 1), (5, 1), (5, 8), (7, 14), (8, 15), (11, 1), (11, 11), (12, 25)} or d in mobiles


def dans_creneau(t=None):
    t = t or dt.datetime.now()
    return t.weekday() < 5 and not ferie(t.date()) and HEURES[0] <= t.hour < HEURES[1]


def prochain_creneau():
    t = dt.datetime.now().replace(minute=0, second=0, microsecond=0)
    for _ in range(24 * 15):
        t += dt.timedelta(hours=1)
        if dans_creneau(t):
            return ("lundi", "mardi", "mercredi", "jeudi", "vendredi")[t.weekday()] + t.strftime(" %d/%m %H:%M")
    return "?"


def utilisateur_occupe():
    """Raisons pour lesquelles Qwen sert à quelqu'un d'autre que l'entraînement (liste vide = libre)."""
    r = [f"chat {k[:8]}" for k, v in lire(GARDIEN, {}).get("chats", {}).items()
         if v.get("state") in ("travaille", "relance_prevue", "attente_machine")]
    try:
        a = json.load(urllib.request.urlopen("http://127.0.0.1:9090/halogen/activite", timeout=10))
        if a.get("en_cours"):
            r.append(f"{a['en_cours']} réponse(s) en cours")
    except Exception:  # noqa: BLE001 — orchestrateur absent : on s'en remet au gardien
        pass
    d = lire(Path.home() / "scripts/design_mcp/actif.json", {})
    if d.get("en_cours") and time.time() - d.get("maj", 0) < 3 * 3600:
        r.append(f"{d['en_cours']} design(s) en cours")
    for f in PROJETS.glob("*/.pilote/status.json"):
        if lire(f, {}).get("statut") not in ("termine", "suspendu", "pause", "bloque", "arrete", None):
            r.append(f"Pilote {f.parent.parent.name}")
    return r


def temp_cpu():
    try:
        return float(json.load(urllib.request.urlopen("http://127.0.0.1:9191/api/load", timeout=10))["temps"]["cpu"])
    except Exception:  # noqa: BLE001
        return None


def vivant(pid):
    try:
        os.kill(pid, 0)
        st = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
        return st != "Z"
    except (OSError, IndexError):
        return False


def signaler(pgid, sig):
    try:
        os.killpg(pgid, sig)
    except ProcessLookupError:
        pass


def boucle():
    JOURNAUX.mkdir(exist_ok=True)
    dire("ordonnanceur démarré")
    calme_depuis = time.time() - CALME_S        # au démarrage, on suppose le calme (re-vérifié tout de suite)
    enfants = {}
    while True:
        file = lire(FILE, [])
        courant = next((j for j in file if j["statut"] in ("en_cours", "gele")), None)
        # --- conditions ---
        occupe = utilisateur_occupe()
        if occupe:
            calme_depuis = None
        elif calme_depuis is None:
            calme_depuis = time.time()
        t = temp_cpu()   # relevée pour l'état seulement
        raisons = []
        if MANUEL.exists():
            raisons.append("pause manuelle")
        if not dans_creneau() and not DEROGATION.exists():
            raisons.append(f"hors créneau (prochain : {prochain_creneau()})")
        if occupe:
            raisons.append("Qwen utilisé : " + ", ".join(occupe))
        elif calme_depuis and time.time() - calme_depuis < CALME_S:
            raisons.append(f"calme depuis {int((time.time() - calme_depuis) // 60)} min (10 requises)")
        autorise = not raisons
        # --- travail en cours ---
        if courant:
            pid = courant["pid"]
            fini = pid in enfants and enfants[pid].poll() is not None or pid not in enfants and not vivant(pid)
            if fini and pid not in enfants and courant.get("reprises", 0) < 3:
                # Lancé par un ordonnanceur précédent et disparu : redémarrage de la machine (coupure de courant…) ou
                # du service. On ne sait pas s'il avait fini → on le remet en file ; à la relance, les bancs sautent
                # les tâches déjà notées depuis son début (ENTRAINEMENT_REPRISE_DEPUIS, voir commun/agent.py).
                # Avant le 13/11, il était noté « fini » à tort (garmin-v1-suite coupé à 13 h 38 par une coupure).
                if not courant.get("reprise_depuis"):
                    try:
                        courant["reprise_depuis"] = time.mktime(time.strptime(courant["debut"], "%Y-%m-%d %H:%M"))
                    except (KeyError, ValueError):
                        courant["reprise_depuis"] = time.time()
                courant.update(statut="en_attente", reprises=courant.get("reprises", 0) + 1,
                               interrompu=time.strftime("%Y-%m-%d %H:%M"))
                dire(f"{courant['id']} interrompu (redémarrage ?) : remis en file, reprise n° {courant['reprises']}")
                notifier(f"🔁 Entraînement interrompu — {courant['id']}",
                         "Il a été coupé par un redémarrage. Il reprendra au prochain créneau, sans refaire les tâches déjà notées.")
                courant = None
                fini = False
            if fini:
                code = enfants.pop(pid).returncode if pid in enfants else None
                signaler(courant["pgid"], signal.SIGCONT)    # rien ne doit rester gelé derrière lui
                courant.update(statut="fini" if code in (0, None) else "echec", code=code,
                               fin=time.strftime("%Y-%m-%d %H:%M"))
                dire(f"{courant['id']} terminé (code {code})")
                suivre(courant)
                suite = next((j["id"] for j in file if j["statut"] == "en_attente"), None)
                if not suite and DEROGATION.exists():
                    DEROGATION.unlink()          # file vide : retour au créneau semaine 7 h-16 h
                notifier(f"🏁 Entraînement terminé — {courant['id']}" if courant["statut"] == "fini" else f"❌ Entraînement en échec — {courant['id']}",
                         f"Fin {courant['fin']} (code {code})." + (f" Suivant : {suite}." if suite else " Plus rien dans la file : tous les entraînements sont faits."))
                courant = None
            elif autorise and courant["statut"] == "gele":
                signaler(courant["pgid"], signal.SIGCONT)
                courant["statut"] = "en_cours"
                dire(f"{courant['id']} repris")
                notifier(f"▶️ Entraînement repris — {courant['id']}", "Qwen est libre depuis 10 min : l'entraînement continue.")
            elif not autorise and courant["statut"] == "en_cours":
                signaler(courant["pgid"], signal.SIGSTOP)
                courant["statut"] = "gele"
                dire(f"{courant['id']} gelé : {' ; '.join(raisons)}")
                notifier(f"⏸️ Entraînement en pause — {courant['id']}", "Raison : " + " ; ".join(raisons))
        if not courant and autorise:
            suivant = next((j for j in file if j["statut"] == "en_attente"), None)
            if suivant:
                log = open(JOURNAUX / f"{suivant['id']}.log", "a")
                env = dict(os.environ)
                if suivant.get("reprise_depuis"):
                    env["ENTRAINEMENT_REPRISE_DEPUIS"] = str(suivant["reprise_depuis"])
                p = subprocess.Popen(suivant["commande"], shell=True, cwd=os.path.expanduser(suivant["dossier"]),
                                     stdout=log, stderr=subprocess.STDOUT, start_new_session=True, env=env)
                enfants[p.pid] = p
                suivant.update(statut="en_cours", pid=p.pid, pgid=p.pid, debut=time.strftime("%Y-%m-%d %H:%M"))
                dire(f"{suivant['id']} lancé (pid {p.pid})")
                suivre(suivant, depart=True)
                notifier(f"🚀 Entraînement lancé — {suivant['id']}", "Je te notifie chaque exercice noté, chaque bilan, chaque pause et la fin.")
        if courant:
            suivre(courant)
        # la file a pu être modifiée par la ligne de commande pendant le tour : on ne recopie que nos travaux
        maj = {j["id"]: j for j in file if j["statut"] not in ("en_attente",) or j.get("interrompu")}
        ecrire(FILE, [maj.get(j["id"], j) for j in lire(FILE, [])])
        ecrire(ETAT, {"maj": time.strftime("%Y-%m-%d %H:%M:%S"), "autorise": autorise, "raisons": raisons,
                      "temp_cpu": t, "courant": courant and courant["id"]})
        time.sleep(30)


def main():
    a = sys.argv[1:]
    if not a:
        return boucle()
    file = lire(FILE, [])
    if a[0] == "ajouter":
        jid, dossier, cmd = a[1], a[2], " ".join(a[3:])
        if any(j["id"] == jid for j in file):
            sys.exit(f"{jid} existe déjà")
        file.append({"id": jid, "dossier": dossier, "commande": cmd, "statut": "en_attente",
                     "ajoute": time.strftime("%Y-%m-%d %H:%M")})
        ecrire(FILE, file)
    elif a[0] == "retirer":
        ecrire(FILE, [j for j in file if not (j["id"] == a[1] and j["statut"] == "en_attente")])
    elif a[0] == "pause":
        MANUEL.touch()
    elif a[0] == "reprendre":
        MANUEL.unlink(missing_ok=True)
    e = lire(ETAT, {})
    print(json.dumps(e, ensure_ascii=False, indent=1))
    for j in lire(FILE, []):
        print(f"  {j['statut']:10s} {j['id']:28s} {j.get('debut', '')} → {j.get('fin', '')}")


if __name__ == "__main__":
    main()
