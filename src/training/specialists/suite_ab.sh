#!/bin/bash
# Enchaîne sans internet : attend la fin de la fabrication et du test A, puis lance B et C, puis le bilan.
cd /home/user/scripts/specialistes
while systemctl --user is-active -q specialiste-garmin-fab || systemctl --user is-active -q ab-brut-1; do sleep 60; done
/usr/bin/python3 -u ab_test.py pack --essai 1
/usr/bin/python3 -u ab_test.py pack_exemples --essai 1
/usr/bin/python3 - <<'PY' > /home/user/workspace/_ab_specialiste/BILAN.txt
import json
from pathlib import Path
B = Path("/home/user/workspace/_ab_specialiste")
rs = {c: json.loads((B / f"resultats-{c}-1.json").read_text()) for c in ("brut", "pack", "pack_exemples") if (B / f"resultats-{c}-1.json").exists()}
taches = sorted({t for r in rs.values() for t in r})
print("tâche".ljust(22) + "".join(c.ljust(18) for c in rs))
for t in taches:
    print(t.ljust(22) + "".join((("OK " if r[t]["ok"] else "x  ") + f"{r[t]['erreurs']} err {r[t]['duree_s']}s").ljust(18) if t in r else "-".ljust(18) for r in rs.values()))
for c, r in rs.items():
    print(f"{c}: {sum(v['ok'] for v in r.values())}/{len(r)} compilent, {sum(v['erreurs'] for v in r.values())} erreurs, {sum(v['duree_s'] for v in r.values())//60} min")
PY
/home/user/scripts/ai_orchestrator/notif_admin.sh "🧠 Test A/B spécialiste Garmin terminé : $(tail -3 /home/user/workspace/_ab_specialiste/BILAN.txt | tr '\n' ' ')" || true
