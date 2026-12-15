#!/usr/bin/env python3
"""Chronométreur DISCRET d'un projet Pilote (Qwen n'en sait rien) : mesure chaque étape et envoie des comptes rendus ntfy.

Sert de banc de comparaison entre modèles (ex. Qwen 3.8 contre Qwen 4) : mêmes OBJECTIF/PLAN, mêmes outils.
Usage : chrono.py <projet> [etiquette]   (tourne jusqu'à la fin du projet ; point toutes les 30 min + à chaque fin d'étape)
Mesures : ~/scripts/entrainement/telephone/mesures/<projet>-<etiquette>.json"""
import json
import re
import subprocess
import sys
import time
from pathlib import Path

PROJET = sys.argv[1]
ETIQ = sys.argv[2] if len(sys.argv) > 2 else "qwen3.8"
D = Path.home() / "workspace/projets" / PROJET
SORTIE = Path.home() / "scripts/entrainement/telephone/mesures"
SORTIE.mkdir(parents=True, exist_ok=True)
FICHIER = SORTIE / f"{PROJET}-{ETIQ}.json"
NOTIF = Path.home() / "scripts/ai_orchestrator/notif_admin.sh"
LIGNE = re.compile(r"^(\w+\.? \d+ [\d:]+) .*?INFO \[" + re.escape(PROJET) + r"\] (.*)$")


def notifier(titre: str, texte: str) -> None:
    subprocess.run([str(NOTIF), titre, texte], capture_output=True, timeout=60)


def journal_systeme(depuis: str) -> list[str]:
    r = subprocess.run(["journalctl", "--user", "-u", "pilote-runner", "--since", depuis, "--no-pager", "-o", "short-iso"],
                       capture_output=True, text=True, timeout=60)
    return r.stdout.splitlines()


def mesurer(debut_iso: str) -> dict:
    etapes: dict[str, dict] = {}
    cour = None
    for l in journal_systeme(debut_iso):
        m = re.search(r"^(\S+) .*INFO \[" + re.escape(PROJET) + r"\] (.*)$", l)
        if not m:
            continue
        t, msg = m[1], m[2]
        d = re.match(r"début de (E\d+) \(essai (\d+)", msg)
        if d:
            cour = d[1]
            e = etapes.setdefault(cour, {"debut": t, "essais": 0, "outils": 0, "ecritures": 0, "apercus": 0, "verifs": 0,
                                         "refus": 0, "deepseek": 0, "relèves": 0, "par_outil": {}})
            e["essais"] = max(e["essais"], int(d[2]))
            continue
        if not cour:
            continue
        e = etapes[cour]
        e["derniere"] = t
        o = re.match(r"(\w+) \{", msg)
        if o:
            e["outils"] += 1
            e["par_outil"][o[1]] = e["par_outil"].get(o[1], 0) + 1
            e["ecritures"] += o[1] in ("ecrire_fichier", "remplacer_dans_fichier", "remplacer_lignes")   # 16/11/2026
            e["apercus"] += o[1] == "tel_apercu"
            e["verifs"] += o[1] == "tel_verifier"
        if "terminer_etape refusé" in msg:
            e["refus"] += 1
        if "DeepSeek" in msg or "deepseek" in msg:
            e["deepseek"] += 1
        if "niveau" in msg.lower() or "sursis" in msg or "+15 tours" in msg:
            e["relèves"] += 1
    jr = (D / ".pilote/JOURNAL.md").read_text(errors="replace") if (D / ".pilote/JOURNAL.md").exists() else ""
    for sid, e in etapes.items():
        f = re.search(rf"^- (\d{{4}}-\d\d-\d\d \d\d:\d\d) — {sid} terminée", jr, re.M)
        e["terminee"] = f[1] if f else None
        e["echecs"] = len(re.findall(rf"— {sid} échouée", jr))
    return etapes


def iso(t: str) -> float:
    return time.mktime(time.strptime(t[:19], "%Y-%m-%dT%H:%M:%S"))


def resume(etapes: dict, t0: float) -> tuple[str, int]:
    plan = (D / ".pilote/PLAN.md").read_text(errors="replace")
    faites = len(re.findall(r"^- \[x\]", plan, re.M))
    total = len(re.findall(r"^- \[[ x!]\]", plan, re.M))
    lignes = []
    for sid, e in etapes.items():
        fin = e.get("derniere") or e["debut"]
        mn = (iso(fin) - iso(e["debut"])) / 60
        etat = "✅" if e.get("terminee") else "⏳"
        lignes.append(f"{etat} {sid} {mn:.0f} min · {e['outils']} actions ({e['ecritures']} écr., {e['apercus']} aperçus) · "
                      f"essai {e['essais']}{' · refus ' + str(e['refus']) if e['refus'] else ''}"
                      f"{' · DeepSeek ' + str(e['deepseek']) if e['deepseek'] else ''}")
    total_min = (time.time() - t0) / 60
    tete = f"{faites}/{total} étapes · {total_min:.0f} min écoulées"
    if faites:
        tete += f" · {total_min / faites:.0f} min/étape · fin estimée dans ~{(total - faites) * total_min / faites:.0f} min"
    return tete + "\n" + "\n".join(lignes[-6:]), faites


def main() -> None:
    t0 = time.time()
    debut_iso = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t0 - 120))
    st = json.loads((D / ".pilote/status.json").read_text())
    if st.get("cree"):
        debut_iso = st["cree"]
        t0 = time.mktime(time.strptime(st["cree"], "%Y-%m-%d %H:%M:%S"))
    vues, dernier_point = set(), time.time()
    while True:
        try:
            etapes = mesurer(debut_iso)
            st = json.loads((D / ".pilote/status.json").read_text())
            FICHIER.write_text(json.dumps({"projet": PROJET, "modele": ETIQ, "debut": debut_iso, "statut": st.get("statut"),
                                           "maj": time.strftime("%Y-%m-%d %H:%M:%S"), "etapes": etapes}, ensure_ascii=False, indent=1))
            texte, faites = resume(etapes, t0)
            nouvelles = [s for s, e in etapes.items() if e.get("terminee") and s not in vues]
            fini = st.get("statut") == "termine"
            if nouvelles or time.time() - dernier_point > int(__import__("os").environ.get("CHRONO_POINT_S", "1800")) or fini:
                # 16/11/2026 : titre = nom du projet suivi (il était figé sur « VoltCalc Android »).
                titre = (f"🏁 {PROJET} TERMINÉ" if fini else
                         f"⏱️ {PROJET} · {', '.join(nouvelles)} ✅" if nouvelles else f"⏱️ {PROJET} · point")
                notifier(titre, texte)
                vues.update(nouvelles)
                dernier_point = time.time()
            if fini:
                return
        except Exception as e:  # noqa: BLE001
            print("chrono :", e, flush=True)
        time.sleep(60)


if __name__ == "__main__":
    main()
