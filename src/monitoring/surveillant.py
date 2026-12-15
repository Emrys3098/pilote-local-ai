#!/usr/bin/env python3
"""Surveillant permanent de Qwen (pour le compte de Claude) : Qwen fait TOUT, ce script le regarde faire.

Toutes les 2 min :
  - services de Qwen (orchestrateur, Halogen, Pilote, ordonnanceur…) : alerte s'il en tombe un, et quand il revient ;
  - Pilote (journal pilote-runner) : étape terminée / échouée / blocage / renfort DeepSeek / erreur / projet fini ;
  - entraînements (campagne.log de la tâche en cours de l'ordonnanceur) : chaque résultat, chaque plantage ;
  - orchestrateur (chat) : erreurs Python (Traceback) ;
  - Qwen muet : une requête Halogen en cours depuis plus de 45 min ;
  - Plateau (films d'animation) : service anim-rendu (dès qu'il est activé), plans en échec dans la file de rendu,
    worker de rendu qui ne donne plus signe de vie.
Alertes ntfy (salon admin) groupées ; tout est aussi écrit dans incidents.md, que Claude lit en début de session.
Point de synthèse toutes les 4 h s'il s'est passé quelque chose."""
import json
import re
import subprocess
import time
import urllib.request
from pathlib import Path

ICI = Path(__file__).parent
ETAT = ICI / "etat.json"
INCIDENTS = ICI / "incidents.md"
NOTIF = Path.home() / "scripts/ai_orchestrator/notif_admin.sh"
FILE = Path.home() / "scripts/entrainement/file.json"
SERVICES = {"ai-orchestrator": "orchestrateur (chat)", "halogen-flash": "Halogen (moteur de Qwen)",
            "pilote-runner": "Pilote", "pilote-mcp": "Pilote (pont chat)", "entrainement-ordonnanceur": "ordonnanceur",
            "recopie-mcp": "outils de recopie"}
P_PILOTE = [(re.compile(r"\[(.+?)\] (E\d+) validée"), "✅", "{0} : {1} terminée"),
            (re.compile(r"\[(.+?)\] (E\d+) échouée|— (E\d+) échouée"), "⚠️", "{0} : étape échouée"),
            (re.compile(r"\[(.+?)\] signaler_blocage (.*)"), "🛑", "{0} : Qwen signale un blocage"),
            (re.compile(r"\[(.+?)\] .*DeepSeek.*renfort|\[(.+?)\] .*appel DeepSeek"), "🆘", "{0} : renfort DeepSeek"),
            (re.compile(r"\[(.+?)\] erreur inattendue"), "💥", "{0} : erreur inattendue du Pilote"),
            (re.compile(r"\[(.+?)\] .*[Tt]outes les étapes sont terminées"), "🏁", "{0} : projet terminé")]
FORT = {"⚠️", "🛑", "💥", "🏁", "🔴", "🟢"}
# Services surveillés seulement une fois ACTIVÉS (systemctl --user enable) : pas de fausse alerte avant leur mise en route.
FACULTATIFS = {"anim-rendu": "rendu des films d'animation (Plateau)"}
ANIM_FILE = Path.home() / "scripts/animation/file"


def lire(p, d):
    try:
        return json.loads(p.read_text())
    except Exception:  # noqa: BLE001
        return d


def notifier(titre, texte):
    subprocess.run([str(NOTIF), titre, texte[:3500]], capture_output=True, timeout=60)


DELAI_BAS_S = 300
COPIE_BANC = re.compile(r"rejeu|banc", re.I)


def arret_halogen_voulu() -> bool:
    """Halogen arrêté EXPRÈS : pause création (ComfyUI) ou relais DeepSeek / GPT-OSS chargé dans Ollama."""
    try:
        if json.load(urllib.request.urlopen("http://127.0.0.1:9090/creation/pause", timeout=5)).get("actif"):
            return True
        ps = json.load(urllib.request.urlopen("http://127.0.0.1:11434/api/ps", timeout=5))
        return any(re.search(r"deepseek|gpt-oss", m.get("name", ""), re.I) for m in ps.get("models", []))
    except Exception:  # noqa: BLE001
        return False


def noter(lignes):
    with open(INCIDENTS, "a") as f:
        for l in lignes:
            f.write(f"- {time.strftime('%Y-%m-%d %H:%M')} {l}\n")


def journal(unite, depuis):
    r = subprocess.run(["journalctl", "--user", "-u", unite, "--since", depuis, "--no-pager", "-o", "cat"],
                       capture_output=True, text=True, timeout=60)
    return r.stdout.splitlines()


def anim_rendu(e, evts, service_actif_suivi):
    """File de rendu Plateau : chaque plan en échec est signalé UNE fois (groupé par épisode) ; ntfy seulement si le
    worker n'a pas pu prévenir lui-même. Worker actif mais muet depuis 10 min → alerte (une fois, jusqu'au retour)."""
    # Clé = job + date de fin : un plan relancé qui échoue À NOUVEAU est resignalé. La liste ne garde que les échecs
    # encore présents (pas de croissance sans fin, et aucun ancien échec resignalé en boucle).
    vus = set(e.get("anim_echecs_vus", []))
    presents, nouveaux = [], {}
    for f in (ANIM_FILE / "jobs").glob("*.json"):
        if not re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{6}", f.stem):
            continue
        j = lire(f, {})
        if j.get("etat") != "echec":
            continue
        cle = f"{f.stem}@{j.get('fin')}"
        presents.append(cle)
        if cle not in vus:
            nouveaux.setdefault((j.get("projet"), j.get("episode")), []).append(j)
    e["anim_echecs_vus"] = sorted(presents)
    for (projet, ep), jobs in nouveaux.items():
        plans = ", ".join(str(j.get("plan")) for j in jobs[:8]) + ("…" if len(jobs) > 8 else "")
        icone = "🎞️" if all(j.get("notifie") for j in jobs) else "⚠️"
        evts.append((icone, f"Plateau {projet} : rendu en échec {ep} ({plans}) — {(jobs[0].get('erreur') or '')[:160]}"))
    w = lire(ANIM_FILE / "worker.json", {})
    muet = w.get("battement_t") and time.time() - float(w["battement_t"]) > 600 and w.get("etat") != "arret"
    actif = subprocess.run(["systemctl", "--user", "is-active", "--quiet", "anim-rendu"]).returncode == 0
    if muet and actif and service_actif_suivi:
        if not e.get("anim_muet_signale"):
            e["anim_muet_signale"] = True
            evts.append(("🛑", f"Plateau : le worker de rendu (anim-rendu) ne donne plus signe de vie depuis "
                               f"{int((time.time() - float(w['battement_t'])) / 60)} min"))
    else:
        e.pop("anim_muet_signale", None)


# 20/11/2026 : les questions que Qwen écrit dans ses fichiers (BIBLE, ETAT…) n'arrivaient jamais à l'admin.
Q_LIGNE = re.compile(r"question[s]? (?:pour|à) l['’ ]?(?:administrateur|admin|utilisateur)", re.I)


def questions_qwen(e):
    """Nouvelles lignes « Question pour l'administrateur » dans les .md des projets Pilote → ntfy dédié (une fois)."""
    import hashlib
    premier = "questions_vues" not in e
    vues = set(e.setdefault("questions_vues", []))
    nouvelles = []
    for pil in (Path.home() / "workspace/projets").glob("*/.pilote"):
        projet = pil.parent
        if COPIE_BANC.search(projet.name):
            continue
        fichiers = list(pil.glob("*.md")) + list((projet / "film").glob("*.md")) + list(projet.glob("*.md"))
        for f in fichiers:
            try:
                lignes = f.read_text(errors="replace").splitlines()
            except Exception:  # noqa: BLE001
                continue
            for l in lignes:
                if not Q_LIGNE.search(l):
                    continue
                txt = re.sub(r"\*\*|`", "", l).strip(" -*#")
                h = hashlib.sha1(f"{projet.name}|{txt}".encode()).hexdigest()[:16]
                if h in vues:
                    continue
                vues.add(h)
                if not premier:
                    nouvelles.append(f"{projet.name} ({f.relative_to(projet)}) : {txt[:900]}")
    e["questions_vues"] = sorted(vues)
    for q in nouvelles:
        noter([f"❓ {q[:300]}"])
        notifier("❓ Question de Qwen", q)


def tour(e):
    evts = []
    maintenant = time.strftime("%Y-%m-%d %H:%M:%S")
    depuis = e.get("depuis", time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 180)))
    # services
    # 13/11 (quota ntfy.sh de 250/jour épuisé : 116 ntfy « Halogen ARRÊTÉ / reparti » en 24 h, tous des arrêts VOULUS —
    # relais DeepSeek/GPT-OSS, pause création) : un arrêt voulu n'est plus signalé ; un service n'est signalé ARRÊTÉ
    # qu'après DELAI_BAS_S d'arrêt continu, et « reparti » seulement si son arrêt avait été signalé.
    bas, vu_bas = e.setdefault("bas", []), e.setdefault("vu_bas", {})
    suivis = dict(SERVICES)
    for u, nom in FACULTATIFS.items():
        if subprocess.run(["systemctl", "--user", "is-enabled", "--quiet", u]).returncode == 0:
            suivis[u] = nom
    for u, nom in suivis.items():
        actif = subprocess.run(["systemctl", "--user", "is-active", "--quiet", u]).returncode == 0
        if actif or (u == "halogen-flash" and arret_halogen_voulu()):
            vu_bas.pop(u, None)
            if actif and u in bas:
                bas.remove(u)
                evts.append(("🟢", f"{nom} ({u}) est reparti"))
        elif u not in bas:
            debut = vu_bas.setdefault(u, time.time())
            if time.time() - debut >= DELAI_BAS_S:
                bas.append(u)
                vu_bas.pop(u, None)
                evts.append(("🔴", f"{nom} ({u}) est ARRÊTÉ depuis {int((time.time() - debut) / 60)} min"))
    # Pilote : journal de chaque projet (ajout seulement)
    for jr in (Path.home() / "workspace/projets").glob("*/.pilote/JOURNAL.md"):
        projet = jr.parent.parent.name
        if COPIE_BANC.search(projet):   # copies jetables des bancs de Claude : pas de ntfy
            continue
        cle = str(jr)
        pos = e.setdefault("pos", {}).get(cle)
        taille = jr.stat().st_size
        if pos is None or taille < pos:
            e["pos"][cle] = taille
            continue
        with open(jr, errors="replace") as f:
            f.seek(pos)
            nouveau = f.read()
            e["pos"][cle] = f.tell()
        for l in nouveau.splitlines():
            t = re.sub(r"^- [\d-]+ [\d:]+ — ", "", l).strip()
            if not t:
                continue
            ic = ("🏁" if "Toutes les étapes sont terminées" in t else "💥" if "rreur inattendue" in t else
                  "⚠️" if "échouée" in t else "🛑" if re.search(r"bloqu|replanif", t, re.I) else
                  "🆘" if "DeepSeek" in t or "GPT-OSS" in t else "✅" if re.match(r"E\d+ terminée", t) else None)
            if ic:
                evts.append((ic, f"{projet} : {t[:220]}"))
    h502 = sum("Halogen HTTP 5" in l or "Halogen injoignable" in l for l in journal("pilote-runner", depuis))
    if h502 >= 3:
        evts.append(("⚠️", f"Halogen : {h502} coupures vues par le Pilote en 2 min"))
    # orchestrateur
    tb = sum("Traceback" in l for l in journal("ai-orchestrator", depuis))
    if tb:
        evts.append(("💥", f"orchestrateur : {tb} erreur(s) Python (journalctl --user -u ai-orchestrator)"))
    # entraînement en cours
    for j in lire(FILE, []):
        if j.get("statut") != "en_cours":
            continue
        log = Path(j["dossier"].replace("~", str(Path.home()))) / "campagne.log"
        if not log.exists():
            continue
        pos = e.setdefault("pos", {}).get(str(log), log.stat().st_size)
        if log.stat().st_size < pos:
            pos = 0
        with open(log, errors="replace") as f:
            f.seek(pos)
            nouveau = f.read()
            e["pos"][str(log)] = f.tell()
        for l in nouveau.splitlines():
            if re.search(r"\d+%\s+\(", l) or l.startswith("==="):
                evts.append(("📊", f"{j['id']} : " + re.sub(r", \{.*\}", "", l)[:180]))
            elif "Traceback" in l or "Error" in l:
                evts.append(("💥", f"{j['id']} : {l[:200]}"))
    # Qwen muet
    try:
        a = json.load(urllib.request.urlopen("http://127.0.0.1:9090/halogen/activite", timeout=10))
        if a.get("en_cours"):
            e.setdefault("occupe_depuis", time.time())
            if time.time() - e["occupe_depuis"] > 2700 and not e.get("muet_signale"):
                e["muet_signale"] = True
                evts.append(("⏳", "Halogen : une requête tourne depuis plus de 45 min"))
        else:
            e.pop("occupe_depuis", None)
            e.pop("muet_signale", None)
    except Exception:  # noqa: BLE001
        pass
    # Plateau : plans en échec (le worker a normalement déjà prévenu : alors seulement incidents.md + point de 4 h)
    try:
        anim_rendu(e, evts, "anim-rendu" in suivis)
    except Exception as x:  # noqa: BLE001
        print("surveillant (Plateau) :", x, flush=True)
    try:
        questions_qwen(e)
    except Exception as x:  # noqa: BLE001
        print("surveillant (questions) :", x, flush=True)
    # liens de livraison : valables 48 h
    import shutil
    for d in (Path.home() / "livraisons").glob("*"):
        if d.is_dir() and time.time() - d.stat().st_mtime > 48 * 3600:
            shutil.rmtree(d, ignore_errors=True)
    e["depuis"] = maintenant
    if evts:
        noter([f"{i} {t}" for i, t in evts])
        e.setdefault("depuis_point", []).extend(f"{i} {t}" for i, t in evts)
        forts = [f"{i} {t}" for i, t in evts if i in FORT]
        if forts:
            notifier("👁️ Surveillance de Qwen", "\n".join(forts))
    if time.time() - e.get("dernier_point", 0) > 4 * 3600:
        if e.get("depuis_point"):
            notifier("👁️ Point de surveillance (4 h)", "\n".join(e["depuis_point"][-25:]))
        e["depuis_point"], e["dernier_point"] = [], time.time()


def main():
    e = lire(ETAT, {})
    e.setdefault("dernier_point", time.time())
    noter(["👁️ surveillant démarré"])
    while True:
        try:
            tour(e)
        except Exception as x:  # noqa: BLE001
            print("surveillant :", x, flush=True)
        ETAT.write_text(json.dumps(e, ensure_ascii=False))
        time.sleep(120)


if __name__ == "__main__":
    main()
