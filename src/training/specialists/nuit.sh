#!/bin/bash
# Nuit du 02→03/12/2026 : auto-entraînement Garmin + mesures v1 / v2. Journal : ~/data/specialistes/garmin/auto/nuit.log
cd /home/user/scripts/specialistes
PY=/home/user/scripts/ai_orchestrator/.venv/bin/python
echo "== début $(date +%H:%M)"
$PY -u autoentrainement.py --jusqua 04:15 > /home/user/data/specialistes/garmin/auto/entrainement.log 2>&1 &
ENT=$!
# Mesures de référence avec le pack v1 (base d'exemples v1 : elle ne change qu'au réassemblage)
$PY -u ab_test.py brut --jeu cache --essai 1
$PY -u ab_test.py pack_exemples --jeu cache --essai 1 --pack pack-v1.md
$PY -u ab_test.py pack_exemples --essai 2 --pack pack-v1.md
wait $ENT
echo "== entraînement fini $(date +%H:%M)"
$PY -u fabriquer.py pack garmin
V2=$($PY -c "import specialistes as S;print(S.registre()['garmin']['pack_candidat'])")
echo "== candidat $V2"
$PY -u ab_test.py pack_exemples --essai 3 --pack $V2
$PY -u ab_test.py pack_exemples --jeu cache --essai 3 --pack $V2
$PY - <<'PY' > /home/user/workspace/_ab_specialiste/BILAN-nuit.txt
import json
from pathlib import Path
B = Path("/home/user/workspace/_ab_specialiste")
def r(n):
    f = B / n
    if not f.exists(): return "absent"
    d = json.loads(f.read_text())
    return f"{sum(v['ok'] for v in d.values())}/{len(d)} compilent, {sum(v['erreurs'] for v in d.values())} erreurs, {sum(v['duree_s'] for v in d.values())//60} min"
print("JEU PUBLIC (12 applis de la veille)")
for lib, n in [("brut", "resultats-brut-1.json"), ("v1 essai 1", "resultats-pack_exemples-1.json"),
               ("v1 essai 2", "resultats-pack_exemples-2.json"), ("v2", "resultats-pack_exemples-3.json")]:
    print(f"  {lib:12s} {r(n)}")
print("JEU CACHÉ (12 applis jamais vues)")
for lib, n in [("brut", "resultats-brut-1-cache.json"), ("v1", "resultats-pack_exemples-1-cache.json"),
               ("v2", "resultats-pack_exemples-3-cache.json")]:
    print(f"  {lib:12s} {r(n)}")
j = [json.loads(l) for l in Path("/home/user/data/specialistes/garmin/auto/journal.jsonl").read_text().splitlines()]
print(f"AUTO-ENTRAÎNEMENT : {len(j)} exercices, {sum(x['ok'] for x in j)} réussis, "
      f"{sum(bool(x['premier_jet_ok']) for x in j)} justes du premier jet, {sum(len(x.get('corrections') or []) for x in j)} corrections")
PY
cat /home/user/workspace/_ab_specialiste/BILAN-nuit.txt
/home/user/scripts/ai_orchestrator/notif_admin.sh "🌙 Nuit du spécialiste Garmin terminée : $(head -c 900 /home/user/workspace/_ab_specialiste/BILAN-nuit.txt)" || true
echo "== fin $(date +%H:%M)"
