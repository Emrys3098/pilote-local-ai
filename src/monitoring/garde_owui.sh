#!/bin/bash
# Garde d'Open WebUI (13/11/2026) — lancé chaque minute par garde-owui.timer.
# Vérifie que le chat répond ET qu'il joint l'orchestrateur (host.containers.internal:9090) depuis son conteneur.
# Après 2 échecs de suite, relance open-webui — en attendant que Qwen ait fini sa réponse, sauf si la panne dure
# depuis plus de 5 min (le chat est alors de toute façon inutilisable). Au plus une relance toutes les 5 min.
# Contexte : le 13/11, après une coupure de courant, la machine a démarré avant la box Wi-Fi ; Open WebUI ne joignait
# plus l'orchestrateur → aucun modèle dans le chat jusqu'à une relance manuelle.
set -u
ETAT=/home/user/scripts/surveillance/garde_owui.etat
INC=/home/user/scripts/surveillance/incidents.md
now=$(date +%s)
{ read -r echecs depuis derniere_relance < "$ETAT"; } 2>/dev/null || { echecs=0; depuis=0; derniere_relance=0; }

ok=1; raison=""
if ! systemctl --user is-active -q open-webui; then
  exit 0   # arrêté ou en cours de démarrage : systemd s'en charge (Restart=always)
fi
code=$(curl -s -m 8 -o /dev/null -w "%{http_code}" http://127.0.0.1:3000/health 2>/dev/null)
if [ "$code" != "200" ]; then
  # Open WebUI met ~20 s à démarrer : on ne juge qu'après 90 s de fonctionnement
  debut=$(systemctl --user show open-webui -p ActiveEnterTimestampMonotonic --value)
  age=$(( ($(cut -d. -f1 /proc/uptime) * 1000000 - debut) / 1000000 ))
  [ "$age" -lt 90 ] && exit 0
  ok=0; raison="le chat ne répond pas (code $code)"
elif ! podman exec open-webui python3 -c "
import socket; s=socket.create_connection(('host.containers.internal', 9090), timeout=5); s.close()" >/dev/null 2>&1; then
  ok=0; raison="le chat ne joint plus l'orchestrateur"
fi

if [ $ok = 1 ]; then
  [ "$echecs" != 0 ] && logger -t garde-owui "rétabli"
  echo "0 0 $derniere_relance" > "$ETAT"; exit 0
fi

echecs=$((echecs + 1)); [ "$depuis" = 0 ] && depuis=$now
logger -t garde-owui "échec $echecs : $raison"
echo "$echecs $depuis $derniere_relance" > "$ETAT"
[ $echecs -lt 2 ] && exit 0
[ $((now - derniere_relance)) -lt 300 ] && exit 0
qwen=$(curl -s -m 5 http://127.0.0.1:9090/halogen/activite | python3 -c "import json,sys;print(json.load(sys.stdin).get('en_cours',0))" 2>/dev/null || echo 0)
if [ "${qwen:-0}" != 0 ] && [ $((now - depuis)) -lt 300 ]; then
  logger -t garde-owui "Qwen répond encore : relance différée"; exit 0
fi
logger -t garde-owui "relance d'open-webui ($raison)"
echo "- $(date '+%Y-%m-%d %H:%M') 🛠️ garde-owui : $raison depuis $(( (now - depuis) / 60 )) min → open-webui relancé automatiquement" >> "$INC"
systemctl --user restart open-webui
echo "0 0 $now" > "$ETAT"
timeout 30 bash /home/user/scripts/ai_orchestrator/notif_admin.sh "🛠️ Chat relancé" "Open WebUI : $raison. Relancé automatiquement par le garde." >/dev/null 2>&1 || true
