#!/bin/bash
# Lance une campagne de recopie aveugle + son surveillant de reculs (prévu pour la file de l'ordonnanceur).
#   bash lancer_campagne.sh methode5,methode5b
set -u
PHASES=$1; NOM=${PHASES%%,*}
cd ~/scripts/recopie
.venv/bin/python -u banc/surveiller_regressions.py "$PHASES" "$(date +%s)" "banc/campagne-$NOM.log" >> "banc/surveillance-$NOM.log" 2>&1 &
S=$!
for p in ${PHASES//,/ }; do
  .venv/bin/python -u banc/entrainement.py --aveugle --phases "$p" --paralleles 2 >> "banc/campagne-$NOM.log" 2>&1
done
sleep 60; kill $S 2>/dev/null
